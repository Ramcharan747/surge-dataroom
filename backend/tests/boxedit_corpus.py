"""PDFs for the box edit engine's tests (package S), built here with pikepdf and fontTools; nothing is committed.

    corpus()        named documents of the kinds the data room holds: base-14 text (ReportLab-like), embedded
                    TrueType subsets (LibreOffice-like, Carlito / Liberation), justified, right-aligned and
                    centred paragraphs, a bold word mid-paragraph, a hyphenated paragraph, a two-column page,
                    a table with ruled cells and filled header, a paragraph over a picture
    hostile()       a Type 3 font, a font with no widths, a broken embedded font program, text in a form XObject,
                    turned text, clipping text, text with Tc / Tw / Tz spacing

Fonts come from the system's open fonts (Liberation, Carlito, Caladea, DejaVu); a test skips when they are missing.
"""
from __future__ import annotations

import glob
import io
import os
import zlib

import pikepdf
import pytest
from pikepdf import Name

FONT_DIRS = [d for d in os.environ.get("VDR_FONT_DIRS", "/usr/share/fonts").split(":") if d]

LOREM = ("The Company designs and installs commercial landscaping for office parks, hospitals and schools across the "
         "metro area. Revenue grew to 48.7 million in fiscal 2025, up twelve percent, as two new branches opened and "
         "the largest maintenance contract was renewed on improved terms. Margins held steady despite higher labour "
         "costs, and management expects the same next year.")
SHORT = "Customer concentration remains the main risk: the top five accounts are 41% of revenue."


def font_path(name: str) -> str:
    for d in FONT_DIRS:
        for p in glob.glob(f"{d}/**/{name}", recursive=True):
            return p
    pytest.skip(f"{name} not installed")


class TT:
    """A TrueType font embedded whole as a simple WinAnsi font (what many producers do)."""

    def __init__(self, pdf: pikepdf.Pdf, path: str, tag: str = "ABCDEF", base: str | None = None, flags: int = 32):
        from fontTools.ttLib import TTFont
        self.f = TTFont(path)
        self.upem = self.f["head"].unitsPerEm
        cmap = self.f.getBestCmap()
        hm = self.f["hmtx"]
        self.w = {}
        widths = []
        for code in range(32, 256):
            ch = bytes([code]).decode("cp1252", "replace")
            g = cmap.get(ord(ch))
            w = hm[g][0] * 1000.0 / self.upem if g else 0.0
            self.w[ch] = w
            widths.append(round(w, 2))
        ps = base or self.f["name"].getDebugName(6)
        data = open(path, "rb").read()
        hhea = self.f["hhea"]
        desc = pdf.make_indirect(pikepdf.Dictionary(
            Type=Name.FontDescriptor, FontName=Name(f"/{tag}+{ps}"), Flags=flags, FontBBox=[-500, -300, 1500, 1000],
            ItalicAngle=0, Ascent=round(hhea.ascent * 1000 / self.upem), Descent=round(hhea.descent * 1000 / self.upem),
            CapHeight=700, StemV=80, FontFile2=pdf.make_stream(data)))
        self.obj = pdf.make_indirect(pikepdf.Dictionary(
            Type=Name.Font, Subtype=Name.TrueType, BaseFont=Name(f"/{tag}+{ps}"), FirstChar=32, LastChar=255,
            Widths=widths, Encoding=Name.WinAnsiEncoding, FontDescriptor=desc))

    def width(self, s: str, size: float) -> float:
        return sum(self.w.get(ch, 500) for ch in s) * size / 1000.0


class Helv:
    def __init__(self, pdf: pikepdf.Pdf, base: str = "Helvetica"):
        from dataroom import pdfobjects as po
        self.obj = pdf.make_indirect(pikepdf.Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name("/" + base),
                                                        Encoding=Name.WinAnsiEncoding))
        self.font = po.Font(self.obj)

    def width(self, s: str, size: float) -> float:
        return sum(self.font.width(bytes([b])) for b in s.encode("cp1252")) * size


def esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def wrap(font, text: str, size: float, width: float) -> list[str]:
    lines, cur = [], ""
    for w in text.split():
        t = (cur + " " + w).strip()
        if cur and font.width(t, size) > width:
            lines.append(cur)
            cur = w
        else:
            cur = t
    if cur:
        lines.append(cur)
    return lines


def para(font, name: str, text: str, x: float, top: float, width: float, size: float = 11, lead: float | None = None,
         align: str = "left", color=(0, 0, 0)) -> str:
    """Content stream text of one paragraph, greedy-wrapped, one Tm and Tj per line (Tw for justified)."""
    lead = lead or size * 1.25
    out = [f"BT /{name} {size} Tf {' '.join(str(c) for c in color)} rg"]
    lines = wrap(font, text, size, width)
    for k, ln in enumerate(lines):
        w = font.width(ln, size)
        xx, tw = x, 0.0
        if align == "right":
            xx = x + width - w
        elif align == "center":
            xx = x + (width - w) / 2
        elif align == "justify" and k < len(lines) - 1 and ln.count(" "):
            tw = (width - w) / ln.count(" ")
        out.append(f"{tw:.4f} Tw 1 0 0 1 {xx:.3f} {top - k * lead:.3f} Tm ({esc(ln)}) Tj")
    out.append("0 Tw ET")
    return "\n".join(out) + "\n"


def page(pdf: pikepdf.Pdf, content: str | bytes, fonts: dict, box=(0, 0, 612, 792), xobjects: dict | None = None, **extra):
    res = pikepdf.Dictionary(Font=pikepdf.Dictionary({"/" + k: v for k, v in fonts.items()}))
    if xobjects:
        res.XObject = pikepdf.Dictionary({"/" + k: v for k, v in xobjects.items()})
    d = pikepdf.Dictionary(Type=Name.Page, MediaBox=list(box), Resources=res,
                           Contents=pdf.make_stream(content.encode("latin-1") if isinstance(content, str) else content))
    for k, v in extra.items():
        d[Name("/" + k)] = v
    pdf.pages.append(pikepdf.Page(d))


def save(pdf: pikepdf.Pdf) -> bytes:
    b = io.BytesIO()
    pdf.save(b)
    return b.getvalue()


# --------------------------------------------------------------------------------------------- documents
def memo_helvetica() -> bytes:
    """Base-14 Helvetica, not embedded (ReportLab-like): a heading, two paragraphs, a short line."""
    pdf = pikepdf.Pdf.new()
    h, hb = Helv(pdf), Helv(pdf, "Helvetica-Bold")
    c = "BT /F2 16 Tf 72 720 Td (Project Cedar: overview) Tj ET\n"
    c += para(h, "F1", LOREM, 72, 690, 460, 10.5)
    c += para(h, "F1", SHORT + " " + SHORT, 72, 600, 460, 10.5)
    c += "BT /F1 10.5 Tf 72 540 Td (Prepared for discussion only.) Tj ET\n"
    page(pdf, c, {"F1": h.obj, "F2": hb.obj})
    return save(pdf)


def report_carlito() -> bytes:
    """Embedded TrueType (Carlito, Caladea): justified, right, centred, and a bold word inside a line."""
    pdf = pikepdf.Pdf.new()
    reg, bold = TT(pdf, font_path("Carlito-Regular.ttf")), TT(pdf, font_path("Carlito-Bold.ttf"), "GHIJKL")
    serif = TT(pdf, font_path("Caladea-Regular.ttf"), "MNOPQR", flags=34)
    c = "BT /B 18 Tf 0.1 0.2 0.5 rg 72 730 Td (Annual review 2025) Tj ET\n"
    c += para(reg, "R", LOREM, 72, 700, 300, 11, align="justify")
    c += para(serif, "S", SHORT, 400, 700, 140, 10, align="right")
    c += para(reg, "R", "Centred caption under the chart", 72, 560, 460, 9, align="center")
    # one line, three runs: a bold word in the middle
    c += ("BT /R 11 Tf 72 520 Td (The buyer is ) Tj ET BT /B 11 Tf "
          f"{72 + reg.width('The buyer is ', 11):.3f} 520 Td (Osprey Partners) Tj ET BT /R 11 Tf "
          f"{72 + reg.width('The buyer is ', 11) + bold.width('Osprey Partners', 11):.3f} 520 Td ( and the price is fixed.) Tj ET\n")
    page(pdf, c, {"R": reg.obj, "B": bold.obj, "S": serif.obj})
    return save(pdf)


def hyphenated_liberation() -> bytes:
    pdf = pikepdf.Pdf.new()
    f = TT(pdf, font_path("LiberationSerif-Regular.ttf"), "STUVWX", flags=34)
    lines = ["The board approved the recom-", "mendation of the committee and asked", "for a second review in March."]
    c = "BT /T 12 Tf\n" + "".join(f"1 0 0 1 72 {700 - 15 * k} Tm ({esc(t)}) Tj\n" for k, t in enumerate(lines)) + "ET\n"
    page(pdf, c, {"T": f.obj})
    return save(pdf)


def two_columns_and_table() -> bytes:
    pdf = pikepdf.Pdf.new()
    f = TT(pdf, font_path("LiberationSans-Regular.ttf"), "AAAAAA")
    c = para(f, "L", LOREM, 72, 720, 220, 9.5)
    c += para(f, "L", LOREM[::-1].swapcase()[:200].replace(".", ""), 320, 720, 220, 9.5)
    # a table: filled header, ruled cells, one number per cell
    c += "q 0.85 0.9 0.95 rg 72 480 468 20 re f Q q 0.5 w 0 0 0 RG\n"
    for k in range(4):
        c += f"72 {480 - 20 * k} m 540 {480 - 20 * k} l S\n"
    for x in (72, 228, 384, 540):
        c += f"{x} 420 m {x} 500 l S\n"
    c += "Q\n"
    cells = [["Item", "FY2024", "FY2025"], ["Revenue", "43.5", "48.7"], ["EBITDA", "8.1", "9.3"]]
    for r, row in enumerate(cells):
        for k, t in enumerate(row):
            x = 78 + 156 * k
            c += f"BT /L 10 Tf 1 0 0 1 {x} {486 - 20 * r} Tm ({t}) Tj ET\n"
    page(pdf, c, {"L": f.obj})
    return save(pdf)


def over_picture() -> bytes:
    """A paragraph set on a coloured photo-like picture: cover must sample the picture, in place must not touch it."""
    pdf = pikepdf.Pdf.new()
    f = TT(pdf, font_path("LiberationSans-Bold.ttf"), "BBBBBB")
    import numpy as np
    w, h = 200, 100
    yy, xx = np.mgrid[0:h, 0:w]
    img = np.stack([(xx * 255 // w), (yy * 255 // h), np.full_like(xx, 140)], axis=2).astype("uint8")
    im = pdf.make_stream(zlib.compress(img.tobytes()), Type=Name.XObject, Subtype=Name.Image, Width=w, Height=h,
                         ColorSpace=Name.DeviceRGB, BitsPerComponent=8, Filter=Name.FlateDecode)
    c = "q 400 0 0 200 100 400 cm /Im Do Q\n" + para(f, "F", "White text on a picture stays legible", 120, 560, 360, 14, color=(1, 1, 1))
    page(pdf, c, {"F": f.obj}, xobjects={"Im": im})
    return save(pdf)


def corpus() -> dict[str, bytes]:
    return {"memo_helvetica": memo_helvetica(), "report_carlito": report_carlito(),
            "hyphenated": hyphenated_liberation(), "columns_table": two_columns_and_table(),
            "over_picture": over_picture()}


# ------------------------------------------------------------------------------------------------ hostile
def type3() -> bytes:
    pdf = pikepdf.Pdf.new()
    letters = sorted(set("the secret memo kept line".replace(" ", "")))
    procs = pikepdf.Dictionary()
    for ch in letters + ["space"]:
        procs[Name("/" + ch)] = pdf.make_stream(b"600 0 50 0 550 700 d1 50 0 500 700 re f" if ch != "space" else b"300 0 d0")
    diffs = [32, Name.space]
    for ch in letters:
        diffs += [ord(ch), Name("/" + ch)]
    last = max(ord(ch) for ch in letters)
    widths = [300 if c == 32 else 600 if chr(c) in letters else 0 for c in range(32, last + 1)]
    font = pdf.make_indirect(pikepdf.Dictionary(
        Type=Name.Font, Subtype=Name.Type3, FontBBox=[0, 0, 600, 700], FontMatrix=[0.001, 0, 0, 0.001, 0, 0],
        CharProcs=procs, Encoding=pikepdf.Dictionary(Type=Name.Encoding, Differences=diffs), FirstChar=32,
        LastChar=last, Widths=widths, Resources=pikepdf.Dictionary()))
    h = Helv(pdf)
    c = "BT /T3 14 Tf 72 700 Td (the secret memo) Tj ET\nBT /H 12 Tf 72 650 Td (A normal line under it.) Tj ET\n"
    page(pdf, c, {"T3": font, "H": h.obj})
    return save(pdf)


def no_widths() -> bytes:
    """A TrueType font dictionary with no Widths and a name nobody knows."""
    pdf = pikepdf.Pdf.new()
    f = pdf.make_indirect(pikepdf.Dictionary(Type=Name.Font, Subtype=Name.TrueType, BaseFont=Name("/QQQQQQ+Zorblax-Book"),
                                             Encoding=Name.WinAnsiEncoding))
    h = Helv(pdf)
    c = "BT /Z 12 Tf 72 700 Td (Mystery font text here) Tj ET\nBT /H 12 Tf 72 650 Td (Helvetica line stays.) Tj ET\n"
    page(pdf, c, {"Z": f, "H": h.obj})
    return save(pdf)


def broken_program() -> bytes:
    """An embedded font program that is garbage: PDFium falls back, the matcher must not crash."""
    pdf = pikepdf.Pdf.new()
    reg = TT(pdf, font_path("LiberationSans-Regular.ttf"), "CCCCCC")
    reg.obj.FontDescriptor.FontFile2 = pdf.make_stream(os.urandom(4000))
    c = para(reg, "G", SHORT, 72, 700, 460, 11)
    page(pdf, c, {"G": reg.obj})
    return save(pdf)


def form_rotated_clipping_spacing() -> bytes:
    pdf = pikepdf.Pdf.new()
    h = Helv(pdf)
    form = pdf.make_stream(b"BT /H 12 Tf 10 10 Td (Inside a form) Tj ET")
    form.Type, form.Subtype, form.BBox = Name.XObject, Name.Form, [0, 0, 300, 40]
    form.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(H=h.obj))
    c = ("q 1 0 0 1 72 600 cm /Fm Do Q\n"
         "BT /H 12 Tf 0 1 -1 0 500 300 Tm (Turned ninety degrees) Tj ET\n"
         "BT /H 12 Tf 7 Tr 72 500 Td (Clipping text) Tj 0 Tr ET\n"
         "BT /H 12 Tf 2 Tc 3 Tw 90 Tz 72 700 Td (Spaced out words here) Tj ET\n"
         "BT /H 12 Tf 0 Tc 0 Tw 100 Tz 72 450 Td (Plain line at the end.) Tj ET\n")
    page(pdf, c, {"H": h.obj}, xobjects={"Fm": form})
    return save(pdf)


def hostile() -> dict[str, bytes]:
    return {"type3": type3(), "no_widths": no_widths(), "broken_program": broken_program(),
            "form_rotated_clipping_spacing": form_rotated_clipping_spacing()}
