#!/usr/bin/env python3
"""Decide which 新字 must not be replaced by their 旧字.

This puts numbers on the "新字 -> considerable overlapping" step of source/flow_chart.svg.
A 新字 is left alone when both of these hold:

  1. It is a separate character. 大漢和辞典 gives it a meaning of its own and does not call it
     俗字 of, or 同じ as, its replacement. (通ず and 略字 are fine: those are loans and abbreviations.)
  2. The overlap is considerable. The separate character makes up at least
       KANJI_SHARE % of the compounds listed for it in six Japanese kanji dictionaries, or
       TEXT_SHARE  % of its occurrences in texts printed in the old orthography.

A compound counts as belonging to the separate character when 大漢和, whose headwords are in 正字,
files it under the 新字 and not under the replacement (欠伸, but 缺席).

Characters that are not 新字 are outside this rule. The ones kept anyway are the "manual" rows
of exceptions.tsv.

  python3 overlap.py DAIKANWA.zip TEXT_DIR

  DAIKANWA.zip  大漢和辞典 (本文) as a Yomitan dictionary
  TEXT_DIR      青空文庫 works in 旧字旧仮名, as UTF-8 .txt files with their original annotations

Neither is part of this repository. Writes scores.tsv, and exits with status 1 if the rule
disagrees with the "rule" rows of exceptions.tsv. Needs only the standard library.
"""
import collections, glob, json, os, re, sys, unicodedata, zipfile
from multiprocessing import Pool

KANJI_SHARE, TEXT_SHARE = 5, 1
MIN_WORDS, MIN_OCCURRENCES = 3, 10          # ignore shares that rest on almost nothing
KANJI_DICTIONARIES = ["新字源", "漢字源", "漢辞海", "新漢語林", "漢検", "字通"]

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SAME = re.compile("に同じ|と同じ|の俗字|の譌字|の或體|の古字|の本字")
POINTER = re.compile(SAME.pattern + "|の略字|の古文|の誤")
PARTICLES = set("はがをにもとへやのよ")


def nfkc(c): return unicodedata.normalize("NFKC", c)
def is_kanji(c): return "\u3400" <= c <= "\u9fff" or c in "々〆" or c >= "\U00020000"
def in_jis_x_0208(c): return len(c.encode("euc_jp", "ignore")) == 2


# ---- the pairs ----

def read_pairs():
    """All replacements, including the exceptions that seiji.tsv no longer lists; and which are 新字."""
    pairs, shinji = {}, set()
    for line in open(os.path.join(ROOT, "seiji.tsv"), encoding="utf-8").read().split("\n")[1:]:
        f = line.replace("*", "").split("\t")
        if len(f) > 2 and f[1]:
            pairs[f[0]] = f[1]
            if f[2] == "○": shinji.add(f[0])
    exceptions = {}
    for line in open(os.path.join(HERE, "exceptions.tsv"), encoding="utf-8").read().split("\n")[1:]:
        f = line.split("\t")
        if len(f) > 2:
            exceptions[f[0]] = f[2]; pairs[f[0]] = f[1]
            if f[2] == "rule": shinji.add(f[0])
    # compatibility ideographs are the same character in another shape
    pairs = {x: y for x, y in pairs.items() if nfkc(y) != x and nfkc(x) != y}
    return pairs, shinji & set(pairs), exceptions


# ---- 大漢和辞典 ----

def flatten(node):
    if isinstance(node, str): return node
    if isinstance(node, list): return "".join(map(flatten, node))
    if node.get("tag") == "br": return "\n"
    cls = (node.get("data") or {}).get("class", "")
    if cls.startswith("kt"): return ""                                  # 返り点
    text = flatten(node.get("content", ""))
    if "lbl" in cls.split(): text = "[" + text + "]"
    return "\n" + text if node.get("tag") == "div" else text


def read_bank(args):
    path, name = args
    entries, words = [], []
    for e in json.loads(zipfile.ZipFile(path).read(name)):
        if "親字" in e[2]: entries.append((e[0], flatten(e[5][0]["content"]).strip()))
        else: words.append(e[0])
    return entries, words


def read_daikanwa(path, pool):
    entries, words = collections.defaultdict(list), set()
    names = [n for n in zipfile.ZipFile(path).namelist() if "term_bank" in n]
    for es, ws in pool.imap(read_bank, [(path, n) for n in names]):
        for c, t in es: entries[c].append(t)
        words.update(ws)
    return entries, words


def numbers(entries, c):
    return {m[1] for t in entries.get(c, []) for m in [re.match(r"【.*?】(\d+)", t)] if m}


def says_same(entries, a, b):
    """Does the entry for a call it the same character as b?"""
    nums = [re.compile(r"(?<!\d)" + n + r"(?!\d)") for n in numbers(entries, b)]
    for t in entries.get(a, []):
        for line in t.split("\n"):
            if line.startswith("〔"): continue                          # quotations
            for s in line.split("。"):
                if (b in s or nfkc(b) in s or any(n.search(s) for n in nums)) and SAME.search(s): return True
                if re.search("或は.*" + re.escape(b) + ".*に作る", s): return True
    return False


def own_meaning(entries, c):
    """Is there a definition that does more than point at another character?"""
    for t in entries.get(c, []):
        for line in t.split("\n"):
            if line.startswith(("〔", "[", "【", "vol", "參考", "解字", "名乘")): continue
            if len(re.findall("[ぁ-ん]", line)) >= 2 and not POINTER.search(line): return True
    return False


# ---- texts in the old orthography ----

def gaiji(m):
    s = m[0]
    u = re.search(r"U\+([0-9A-Fa-f]{4,5})", s)
    if u: return chr(int(u[1], 16))
    j = re.search(r"(\d)-(\d{1,2})-(\d{1,2})", s)
    if j:
        plane, row, cell = map(int, j.groups())
        try: return ((b"" if plane == 1 else b"\x8f") + bytes([row + 0xA0, cell + 0xA0])).decode("euc_jis_2004")
        except (UnicodeDecodeError, ValueError): pass
    return "〓"


def read_texts(args):
    """Count (character, previous, next) for the characters of interest."""
    files, wanted = args
    n = collections.Counter()
    for f in files:
        t = open(f, encoding="utf-8", errors="replace").read()
        parts = re.split(r"\n-{20,}\n", t)
        t = "\n".join(parts[2:]) if len(parts) >= 3 else t.split("\n\n", 1)[-1]
        end = t.rfind("\n底本：")
        if end >= 0: t = t[:end]
        t = re.sub(r"※［＃[^］\n]*］", gaiji, t)
        t = "\n" + re.sub(r"［＃[^］\n]*］|《[^》\n]*》|｜", "", t) + "\n"
        for i, c in enumerate(t):
            if c in wanted: n[c, t[i - 1], t[i + 1]] += 1
    return n


# ---- scoring ----

def main():
    if len(sys.argv) != 3: sys.exit(__doc__)
    pairs, shinji, exceptions = read_pairs()
    texts = sorted(glob.glob(os.path.join(sys.argv[2], "*.txt")))
    if not texts: sys.exit("no .txt files in " + sys.argv[2])
    wanted = shinji | {c for x in shinji for c in pairs[x]}
    contexts = collections.defaultdict(list)
    with Pool(min(6, os.cpu_count() or 1)) as pool:
        entries, dk_words = read_daikanwa(sys.argv[1], pool)
        total = collections.Counter()
        for n in pool.imap_unordered(read_texts, [(texts[i::24], wanted) for i in range(24)]): total.update(n)
    for (c, a, b), k in total.items(): contexts[c].append((a, b, k))

    lists = {os.path.basename(p): p for p in glob.glob(os.path.join(ROOT, "source/jukugo/*.tsv"))}
    def words(keys):
        for name, p in lists.items():
            if any(k in name for k in keys):
                for line in open(p, encoding="utf-8"):
                    for w in re.split("[・／]", re.sub(r"[（(【［].*?[）)】］]", "", line.rstrip("\n"))):
                        if len(w) > 1: yield w
    def index(ws):
        ix = collections.defaultdict(set)
        for w in ws:
            for c in set(w) & wanted: ix[c].add(w)
        return ix
    modern = index(set(words(KANJI_DICTIONARIES)))
    old = index(dk_words | set(words(["大漢和"])))
    single = {x: y for x, y in pairs.items() if len(y) == 1}
    def normal(w, keep=""): return "".join(c if c == keep else nfkc(single.get(c, c)) for c in w)

    rows = []
    for x in sorted(shinji):
        ys = pairs[x]
        under_y = {normal(w) for y in ys for w in old[y] | old[nfkc(y)]}
        own = {h for h in (normal(w, x) for w in old[x] if len(w) > 1) if not any(h.replace(x, nfkc(y)) in under_y for y in ys)}
        kept = sorted((w for w in modern[x] if normal(w, x) in own), key=lambda w: (len(w), w))
        kanji = 100 * len(kept) / len(modern[x]) if len(kept) >= MIN_WORDS else 0

        def filed(w): return len(w) == 2 and w in dk_words and not any(w.replace(x, y) in dk_words for y in ys)
        in_words = sum(k for a, b, k in contexts[x] if filed(a + x) or filed(x + b))
        def alone(c): return sum(k for a, b, k in contexts[c] if not is_kanji(a) and b in PARTICLES)
        ax, ay = alone(x), sum(map(alone, ys))                         # 余は, 予が: a word by itself
        used = in_words + (ax if ax >= 3 * ay else 0)
        seen = sum(k for c in x + ys for _, _, k in contexts[c])
        # a 旧字 outside JIS X 0208 was often typed as the 新字, so those counts mean nothing
        text = 100 * used / seen if used >= MIN_OCCURRENCES and all(map(in_jis_x_0208, ys)) else 0

        separate = own_meaning(entries, x) and not any(says_same(entries, x, y) or says_same(entries, y, x) for y in ys)
        keep = separate and (kanji >= KANJI_SHARE or text >= TEXT_SHARE)
        rows.append((not keep, -max(kanji / KANJI_SHARE, text / TEXT_SHARE), x, ys, separate, len(kept), len(modern[x]), kanji, text, "、".join(kept[:8])))

    rows.sort()
    with open(os.path.join(HERE, "scores.tsv"), "w", encoding="utf-8") as f:
        f.write("新字\t旧字\tleft alone\tseparate character\tseparate compounds\tall compounds\tkanji dictionaries %\told texts %\texamples\n")
        for r in rows:
            f.write(f"{r[2]}\t{r[3]}\t{'' if r[0] else '○'}\t{'○' if r[4] else ''}\t{r[5]}\t{r[6]}\t{r[7]:.1f}\t{r[8]:.1f}\t{r[9]}\n")
    result, listed = {r[2] for r in rows if not r[0]}, {x for x, basis in exceptions.items() if basis == "rule"}
    print(len(rows), "新字; left alone:", "".join(r[2] for r in rows if not r[0]))
    if result != listed: sys.exit(f"exceptions.tsv disagrees: rule only {sorted(result - listed)}, listed only {sorted(listed - result)}")


if __name__ == "__main__": main()
