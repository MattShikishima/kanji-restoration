#!/usr/bin/env python3
"""Build I.Ming Seiji S Mono, the fixed-width version of the font, for programs that only accept
fixed-width Japanese fonts (many visual novels).

  python3 make_mono.py I.MingSeijiS.ttf WIDTHS.ttf OUTPUT.ttf

WIDTHS.ttf is a version that still has its GSUB table (I.MingSeiji 1.0 or I.Ming), used only to
look up which glyphs are the half-width, full-width and vertical forms. Needs fontTools.

Every character becomes half an em or one em wide, following Shift-JIS: one byte is half-width, two
bytes full-width. The font's own half-width and full-width glyphs are used where it has them;
Greek, Cyrillic and other leftovers are centred in their cell. Nothing else is redrawn. The line
height is set to exactly one em, like other fixed-width Japanese fonts.

The forms for vertical text (、。っ and so on) are connected again through a GSUB table that holds
only the "vert" feature. Without it, punctuation and small kana stay where horizontal text has them.
"""
import copy, sys, unicodedata
from fontTools import subset
from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
from fontTools.ttLib import TTFont

HALF, FULL = 1024, 2048
NAMES = {0x409: ("I.Ming Seiji S Mono", "I.Ming Seiji S"), 0x404: ("一點明體正字S 等寬", "一點明體正字S"),
         0x411: ("一点明朝正字S 等幅", "一点明朝正字S"), 0x804: ("一点明体正字S 等宽", "一点明体正字S"),
         0: ("I.Ming Seiji S Mono", "I.Ming Seiji S")}


def sjis_bytes(c):
    try: return len(chr(c).encode("cp932"))
    except UnicodeEncodeError:
        try: return len(chr(c).encode("shift_jis"))
        except UnicodeEncodeError: return 0


def forms(font, tag):
    table, found = font["GSUB"].table, {}
    for record in table.FeatureList.FeatureRecord:
        if record.FeatureTag == tag:
            for i in record.Feature.LookupListIndex:
                for sub in table.LookupList.Lookup[i].SubTable:
                    found.update(getattr(getattr(sub, "ExtSubTable", sub), "mapping", {}) or {})
    return found


def main():
    if len(sys.argv) != 4: sys.exit(__doc__)
    font, widths = TTFont(sys.argv[1]), TTFont(sys.argv[2], lazy=True)
    glyf, hmtx, cmap = font["glyf"], font["hmtx"], font.getBestCmap()
    source = widths.getBestCmap()
    form = {HALF: forms(widths, "hwid"), FULL: forms(widths, "fwid")}

    new = {}
    for c, name in cmap.items():
        width = hmtx[name][0]
        if width == 0: continue                                         # combining marks
        n = sjis_bytes(c)
        letter = unicodedata.category(chr(c))[0] == "L" and unicodedata.name(chr(c), "").startswith("LATIN")
        cell = HALF if n == 1 else FULL if n == 2 else width if width in (HALF, FULL) else HALF if letter or width < HALF else FULL
        if width == cell and n != 1: continue
        if width > 2 * FULL - 1: new[c] = None; continue                # two- and three-em dashes
        ready = form[cell].get(source.get(c))
        if ready in glyf.glyphs and hmtx[ready][0] == cell: new[c] = ready; continue
        if width == cell: continue
        g = copy.deepcopy(glyf[name]); g.expand(glyf)
        assert not g.isComposite(), name
        if g.numberOfContours:
            g.removeHinting()
            ink = g.xMax - g.xMin; k = min(1, cell / width, (cell - 40) / ink if ink > cell - 40 else 1)
            g.coordinates.scale((k, 1)); g.coordinates.translate(((cell - width * k) / 2, 0))
            g.coordinates.toInt(); g.recalcBounds(glyf)
        added = f"mono{c:04X}"
        glyf[added] = g; hmtx[added] = (cell, g.xMin if g.numberOfContours else 0); new[c] = added
    if 0x2211 not in cmap: new[0x2211] = new.get(0x3A3, cmap[0x3A3])     # ∑, the only cp932 character missing
    font.setGlyphOrder(glyf.glyphOrder)

    for t in font["cmap"].tables:
        for code in set(t.cmap) | ({0x2211} if t.platformID != 1 else set()):
            c = ord(bytes([code]).decode("mac_roman")) if t.platformID == 1 else code
            if c in new:
                if new[c]: t.cmap[code] = new[c]
                else: t.cmap.pop(code, None)

    vertical, best = {}, font.getBestCmap()
    for old, form_ in forms(widths, "vert").items():
        for c in (c for c, name in source.items() if name == old and c in best):
            base = best[c]
            if hmtx[base][0] != FULL or base == form_: continue             # half-width or combining
            if form_ not in glyf.glyphs:
                g = copy.deepcopy(widths["glyf"][form_]); g.expand(widths["glyf"]); assert not g.isComposite(), form_
                g.removeHinting(); glyf[form_] = g; hmtx[form_] = widths["hmtx"][form_]
            assert hmtx[form_][0] == FULL and vertical.setdefault(base, form_) == form_, form_
    font.setGlyphOrder(glyf.glyphOrder)
    systems = "".join(f"languagesystem {s} dflt;\n" for s in ("DFLT", "hani", "kana", "latn"))
    rules = "".join(f"  sub \\{a} by \\{b};\n" for a, b in vertical.items())
    addOpenTypeFeaturesFromString(font, f"{systems}feature vert {{\n{rules}}} vert;\n", tables=["GSUB"])

    for r in font["name"].names:
        full, old = NAMES[r.langID]; s = r.toUnicode()
        if r.nameID in (1, 4): r.string = s.replace(old, full)
        elif r.nameID in (3, 6): r.string = s.replace("I.MingSeijiS", "I.MingSeijiSMono")

    options = subset.Options(name_IDs=["*"], name_languages=["*"], name_legacy=True, legacy_cmap=True, glyph_names=False,
                             notdef_outline=True, hinting=True, recalc_bounds=True, drop_tables=["DSIG"], layout_features=["vert"])
    s = subset.Subsetter(options); s.populate(unicodes=font.getBestCmap()); s.subset(font)     # drop unreachable glyphs

    os2, hhea, post = font["OS/2"], font["hhea"], font["post"]
    os2.panose.bFamilyType, os2.panose.bSerifStyle, os2.panose.bWeight, os2.panose.bProportion = 2, 2, 5, 9
    os2.xAvgCharWidth = HALF; post.isFixedPitch = 1
    os2.usWinAscent, os2.usWinDescent = os2.sTypoAscender, -os2.sTypoDescender
    font.save(sys.argv[3])


if __name__ == "__main__": main()
