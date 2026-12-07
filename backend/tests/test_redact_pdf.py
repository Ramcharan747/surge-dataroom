"""True redaction of PDFs (redact_pdf, pdfobjects) and its gate (verify), on a hostile corpus built here.

Every file is generated in the test, nothing large is committed. Each case redacts a secret and then proves,
beyond the engine's own verification, that the secret is gone: PDFium's text of every page, qpdf's fully
decompressed copy of the file (an outside program), and every string object. Cases that need LibreOffice or
Collabora's own office build skip when those are not installed.
"""
from __future__ import annotations

import ctypes
import glob
import io
import re
import shutil
import subprocess
import zlib
from pathlib import Path

import numpy as np
import pikepdf
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
import pytest
from PIL import Image, ImageDraw
from pikepdf import Name

from dataroom import pdfobjects as po
from dataroom import redact, redact_pdf, verify
from dataroom.redact_pdf import PageRect

SECRET = "Falcon"


# ------------------------------------------------------------------------------------------------ builders
def new_pdf():
    return pikepdf.Pdf.new()


def helv(pdf, base="Helvetica"):
    return pdf.make_indirect(pikepdf.Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name("/" + base),
                                                Encoding=Name.WinAnsiEncoding))


def add_page(pdf, content: bytes, resources=None, box=(0, 0, 612, 792), **extra):
    d = pikepdf.Dictionary(Type=Name.Page, MediaBox=list(box), Resources=resources or pikepdf.Dictionary(),
                           Contents=pdf.make_stream(content))
    for k, v in extra.items():
        d[Name("/" + k)] = v
    pdf.pages.append(pikepdf.Page(d))
    return pdf.pages[-1]


def save(pdf) -> bytes:
    buf = io.BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def text_pdf(lines, size=12, x=72, top=720, lead=20, font="Helvetica", pages=1, extra_content=b"") -> bytes:
    pdf = new_pdf()
    f = helv(pdf, font)
    for p in range(pages):
        body = "".join(f"1 0 0 1 {x} {top - k * lead} Tm ({ln}) Tj " for k, ln in enumerate(lines))
        add_page(pdf, f"BT /F1 {size} Tf {body}ET\n".encode() + extra_content,
                 pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=f)))
    return save(pdf)


def find_rects(pdf: bytes, text: str, page=None):
    """The viewer's boxes for every place `text` appears (as the Redact panel makes them)."""
    return [b for b in redact.find(pdf, text) if page is None or b.page == page]


def ttf(name="DejaVuSans.ttf"):
    for p in glob.glob(f"/usr/share/fonts/**/{name}", recursive=True) + \
             glob.glob(f"/opt/collaboraoffice/share/fonts/**/{name}", recursive=True):
        return p
    pytest.skip(f"{name} not installed")


# ------------------------------------------------------------------------------------------- proving gone
def pdfium_text(pdf: bytes) -> list[str]:
    doc = pdfium.PdfDocument(pdf)
    try:
        out = []
        for i in range(len(doc)):
            tp = doc[i].get_textpage()
            out.append(tp.get_text_range())
            tp.close()
        return out
    finally:
        doc.close()


def qpdf_bytes(pdf: bytes, tmp: Path) -> bytes:
    """The whole file decompressed by qpdf (an outside program), every stream and object in the clear."""
    if not shutil.which("qpdf"):
        pytest.skip("qpdf not installed")
    a, b = tmp / "in.pdf", tmp / "qdf.pdf"
    a.write_bytes(pdf)
    subprocess.run(["qpdf", "--qdf", "--object-streams=disable", "--stream-data=uncompress", "--decode-level=all",
                    str(a), str(b)], check=False, capture_output=True, timeout=60)
    return b.read_bytes()


def assert_gone(pdf: bytes, secrets, tmp: Path):
    norm = [po.normalise(s) for s in secrets]
    for i, t in enumerate(pdfium_text(pdf)):
        for s in norm:
            assert s not in po.normalise(t), f"{s!r} still in PDFium's text of page {i + 1}"
    raw = qpdf_bytes(pdf, tmp).lower()
    for s in secrets:
        for form in (s.lower().encode("latin-1"), s.lower().encode("utf-16-be")):
            assert form not in raw, f"{s!r} still in the file's bytes"
    with pikepdf.open(io.BytesIO(pdf)) as p:
        for obj in p.objects:
            for v in _strings(obj):
                for s in norm:
                    assert s not in po.normalise(v), f"{s!r} still in a string object"
    if shutil.which("mutool"):          # MuPDF as a third reader, when installed (never in the product)
        out = subprocess.run(["mutool", "draw", "-F", "txt", "-o", "-", "-"], input=pdf, capture_output=True,
                             timeout=60).stdout.decode("utf-8", "replace")
        for s in norm:
            assert s not in po.normalise(out)


def _strings(o, depth=0):
    if depth > 30:
        return
    if isinstance(o, pikepdf.String):
        yield str(o)
    elif isinstance(o, pikepdf.Array):
        for v in o:
            if not (isinstance(v, pikepdf.Object) and v.is_indirect):
                yield from _strings(v, depth + 1)
    elif isinstance(o, (pikepdf.Dictionary, pikepdf.Stream)):
        for k, v in o.items():
            if not (isinstance(v, pikepdf.Object) and v.is_indirect) and k not in ("/BaseFont", "/FontName"):
                yield from _strings(v, depth + 1)


def redacted(src: bytes, marks, tmp: Path, secrets=(SECRET,), strings=(), modes=("native", "wide")):
    res = redact_pdf.apply(src, marks, strings)
    rep = res.report
    assert rep["verify"]["ok"], rep["verify"]["failures"]
    assert len(pdfium_text(res.pdf)) == len(pdfium_text(src))
    for p in {getattr(m, "page") for m in marks}:
        assert rep["pages"][p]["mode"] in modes, (p, rep["pages"][p])
    assert_gone(res.pdf, secrets, tmp)
    return res


_OPEN: list = []


def page_images(pdf: bytes, page=0):
    """The page's XObjects; the document stays open for the rest of the test run so they can be read."""
    p = pikepdf.open(io.BytesIO(pdf))
    _OPEN.append(p)
    return {str(k): v for k, v in (p.pages[page].obj.Resources.get("/XObject") or {}).items()}


# --------------------------------------------------------------------------------------------------- text
def test_plain_text_word_goes_and_the_rest_stays_text(tmp_path):
    src = text_pdf([f"Project {SECRET} is the buyer of record", "line two stays as it was", "The end"])
    res = redacted(src, find_rects(src, SECRET), tmp_path)
    t = pdfium_text(res.pdf)[0]
    assert "line two stays as it was" in t and "Project" in t and "is the buyer of record" in t
    st = res.report["pages"][1]["stats"]
    assert st["glyphs_removed"] == len(SECRET) and st["text_ops_split"] == 1
    # the black box covers the word, and was grown only to cover glyphs taken whole
    drawn = res.report["pages"][1]["drawn"][0]
    assert drawn[2] - drawn[0] < 60


def test_untouched_pages_and_other_occurrences(tmp_path):
    src = text_pdf([f"{SECRET} here", "and nothing else"], pages=3)
    marks = find_rects(src, SECRET, page=2)
    res = redact_pdf.apply(src, marks)
    assert res.report["verify"]["ok"]
    texts = pdfium_text(res.pdf)
    assert SECRET in texts[0] and SECRET in texts[2] and SECRET not in texts[1]
    warn = res.report["still_visible_elsewhere"]
    assert warn and warn[0]["text"] == SECRET and warn[0]["unmarked"] == 2
    with pikepdf.open(io.BytesIO(src)) as a, pikepdf.open(io.BytesIO(res.pdf)) as b:
        for i in (0, 2):
            assert pikepdf.unparse_content_stream(pikepdf.parse_content_stream(a.pages[i])) == \
                pikepdf.unparse_content_stream(pikepdf.parse_content_stream(b.pages[i]))


def test_a_mark_grazing_the_ascenders_of_the_line_below_leaves_that_line(tmp_path):
    """Tight leading: the mark reaches 0.6 pt into the tops of the next line's tall letters. They stay, as text
    and as pixels, and the page is still done natively."""
    src = text_pdf([f"the {SECRET} deal", "hhhhhhhhhhhhhhhhhhhhhhhhhh tall letters"], lead=12)
    r = _rects(src, SECRET)[1][0]
    res = redacted(src, [PageRect(1, r[0], 716.0, r[2], r[3])], tmp_path)
    t = pdfium_text(res.pdf)[0]
    assert "hhhhhhhhhhhhhhhhhhhhhhhhhh tall letters" in t
    assert res.report["pages"][1]["mode"] == "native"


def test_tj_arrays_spacing_and_scaling(tmp_path):
    pdf = new_pdf()
    f = helv(pdf, "Times-Roman")
    body = (b"BT /F1 11 Tf 0.4 Tc 2 Tw 92 Tz 14 TL 72 700 Td [(Net revenue for ) -120 (Fal) 30 (con) "
            b"-80 ( grew to 48.7 million)] TJ T* (second line with) Tj 3 0.2 (" + SECRET.encode() +
            b' quoted) " ET')
    add_page(pdf, body, pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=f)))
    src = save(pdf)
    marks = find_rects(src, SECRET)
    assert len(marks) == 2
    res = redacted(src, marks, tmp_path)
    t = pdfium_text(res.pdf)[0]
    assert "grew to 48.7 million" in t and "quoted" in t


def _type0_pdf(lines, font_path) -> bytes:
    """Text in an embedded TrueType font as Type 0 / Identity-H, written by PDFium itself."""
    doc = pdfium.PdfDocument.new()
    page = doc.new_page(612, 792)
    data = Path(font_path).read_bytes()
    buf = (ctypes.c_uint8 * len(data)).from_buffer_copy(data)
    font = pdfium_c.FPDFText_LoadFont(doc.raw, buf, len(data), pdfium_c.FPDF_FONT_TRUETYPE, 1)
    for i, ln in enumerate(lines):
        o = pdfium_c.FPDFPageObj_CreateTextObj(doc.raw, font, ctypes.c_float(11))
        s = (ln + "\x00").encode("utf-16-le")
        pdfium_c.FPDFText_SetText(o, ctypes.cast(ctypes.create_string_buffer(s), ctypes.POINTER(ctypes.c_ushort)))
        pdfium_c.FPDFPageObj_Transform(o, 1, 0, 0, 1, 72, 700 - i * 16)
        pdfium_c.FPDFPage_InsertObject(page.raw, o)
    pdfium_c.FPDFPage_GenerateContent(page.raw)
    out = io.BytesIO()
    doc.save(out)
    page.close()
    doc.close()
    return out.getvalue()


def test_type0_identity_font(tmp_path):
    src = _type0_pdf([f"Buyer: {SECRET} Partners LLC", "Price 48.7 million"], ttf())
    with pikepdf.open(io.BytesIO(src)) as p:
        fonts = p.pages[0].obj.Resources.Font
        assert any(str(f.get("/Subtype")) == "/Type0" for f in fonts.values())
    res = redacted(src, find_rects(src, SECRET), tmp_path)
    assert "Partners LLC" in pdfium_text(res.pdf)[0]


def test_text_inside_nested_forms_shared_by_two_pages(tmp_path):
    pdf = new_pdf()
    f = helv(pdf)
    inner = pdf.make_stream(f"BT /F1 12 Tf 10 10 Td (Inner {SECRET} words) Tj ET".encode())
    inner.Type, inner.Subtype, inner.BBox = Name.XObject, Name.Form, [0, 0, 300, 40]
    inner.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=f))
    outer = pdf.make_stream(b"q 1 0 0 1 20 30 cm /In Do Q BT /F1 12 Tf 0 0 Td (outer line) Tj ET")
    outer.Type, outer.Subtype, outer.BBox = Name.XObject, Name.Form, [0, 0, 400, 100]
    outer.Matrix = [1, 0, 0, 1, 50, 0]
    outer.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=f), XObject=pikepdf.Dictionary(In=inner))
    res_ = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=f), XObject=pikepdf.Dictionary(Out=outer))
    for _ in range(2):
        add_page(pdf, b"q 1 0 0 1 22 600 cm /Out Do Q BT /F1 12 Tf 72 400 Td (page text) Tj ET", res_)
    src = save(pdf)
    marks = find_rects(src, SECRET, page=1)
    assert marks
    res = redact_pdf.apply(src, marks)
    assert res.report["verify"]["ok"], res.report["verify"]["failures"]
    assert res.report["pages"][1]["mode"] == "native"
    assert res.report["pages"][1]["stats"]["forms_rewritten"] == 2
    t = pdfium_text(res.pdf)
    assert SECRET not in t[0] and "Inner" in t[0] and "outer line" in t[0]
    assert SECRET in t[1]                    # the other page keeps its own copy of the forms


def _type3_pdf(words) -> bytes:
    """A Type 3 font whose glyphs are little filled boxes, named by letter (as matplotlib writes them)."""
    pdf = new_pdf()
    letters = sorted({c for w in words for c in w if c != " "})
    procs = pikepdf.Dictionary()
    for c in letters + ["space"]:
        procs[Name("/" + c)] = pdf.make_stream(b"600 0 50 0 550 700 d1 50 0 500 700 re f" if c != "space"
                                               else b"300 0 d0")
    # each letter at its own code, so a reader that takes the code for the character reads the word too
    codes = {c: ord(c) for c in letters}
    codes[" "] = 32
    diffs = [32, Name.space]
    for c in letters:
        diffs += [ord(c), Name("/" + c)]
    last = max(codes.values())
    widths = [300 if c == 32 else 600 if c in codes.values() else 0 for c in range(32, last + 1)]
    font = pdf.make_indirect(pikepdf.Dictionary(
        Type=Name.Font, Subtype=Name.Type3, FontBBox=[0, 0, 600, 700], FontMatrix=[0.001, 0, 0, 0.001, 0, 0],
        CharProcs=procs, Encoding=pikepdf.Dictionary(Type=Name.Encoding, Differences=diffs), FirstChar=32,
        LastChar=last, Widths=widths, Resources=pikepdf.Dictionary()))
    body = b"".join(b"BT /T3 14 Tf 72 %d Td <%s> Tj ET\n" % (700 - 24 * i, bytes(codes[c] for c in w).hex().encode())
                    for i, w in enumerate(words))
    add_page(pdf, body, pikepdf.Dictionary(Font=pikepdf.Dictionary(T3=font)))
    return save(pdf)


def test_type3_font(tmp_path):
    src = _type3_pdf([f"the {SECRET} memo", "kept line"])
    assert SECRET in pdfium_text(src)[0]
    res = redacted(src, find_rects(src, SECRET), tmp_path)
    t = pdfium_text(res.pdf)[0]
    assert "memo" in t and "kept line" in t


def test_rotated_and_turned_text(tmp_path):
    pdf = new_pdf()
    f = helv(pdf)
    body = (b"BT /F1 12 Tf 0.866 0.5 -0.5 0.866 150 300 Tm (thirty degrees " + SECRET.encode() + b" here) Tj ET\n"
            b"BT /F1 12 Tf 0 1 -1 0 500 200 Tm (ninety degrees " + SECRET.encode() + b" here) Tj ET\n"
            b"BT /F1 12 Tf 72 700 Td (upright text stays) Tj ET")
    add_page(pdf, body, pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=f)))
    src = save(pdf)
    marks = find_rects(src, SECRET)
    assert len(marks) >= 2
    res = redacted(src, marks, tmp_path)
    t = pdfium_text(res.pdf)[0]
    assert "upright text stays" in t and "ninety" in t


def test_rotated_page_boxes_as_the_viewer_gives_them(tmp_path):
    src = text_pdf([f"turned page with {SECRET} on it", "second line"])
    with pikepdf.open(io.BytesIO(src)) as p:
        p.pages[0].rotate(90, relative=False)
        buf = io.BytesIO()
        p.save(buf)
        src = buf.getvalue()
    marks = find_rects(src, SECRET)
    assert marks[0].h > marks[0].w                     # shown turned: the word runs down the page
    res = redacted(src, marks, tmp_path)
    assert "second line" in pdfium_text(res.pdf)[0]


def test_text_drawn_as_paths_is_cut_at_the_box(tmp_path):
    """Letters drawn as curves (a PDF with text converted to outlines): geometry under the box is removed,
    not just covered, and the page stays native."""
    pdf = new_pdf()
    parts = []
    for i in range(12):                                   # a row of 'o'-like rings: outer and inner circle
        cx, cy, r = 80 + i * 22, 500, 9
        for rr, rev in ((r, False), (r * 0.55, True)):
            k = 0.5523 * rr
            pts = [(cx + rr, cy), (cx + rr, cy + k, cx + k, cy + rr, cx, cy + rr), (cx - k, cy + rr, cx - rr, cy + k, cx - rr, cy),
                   (cx - rr, cy - k, cx - k, cy - rr, cx, cy - rr), (cx + k, cy - rr, cx + rr, cy - k, cx + rr, cy)]
            if rev:
                pts = [(cx + rr, cy), (cx + rr, cy - k, cx + k, cy - rr, cx, cy - rr), (cx - k, cy - rr, cx - rr, cy - k, cx - rr, cy),
                       (cx - rr, cy + k, cx - k, cy + rr, cx, cy + rr), (cx + k, cy + rr, cx + rr, cy + k, cx + rr, cy)]
            parts.append("%.3f %.3f m " % pts[0] + " ".join("%.3f %.3f %.3f %.3f %.3f %.3f c" % p for p in pts[1:]) + " h")
    add_page(pdf, (" ".join(parts) + " f").encode())
    src = save(pdf)
    box = PageRect(1, 150, 480, 230, 520)                  # over parts of several rings
    res = redact_pdf.apply(src, [box])
    assert res.report["verify"]["ok"], res.report["verify"]["failures"]
    assert res.report["pages"][1]["mode"] == "native"
    assert res.report["pages"][1]["stats"].get("paths_cut") == 1
    assert not _points_inside(res.pdf, (box.x0, box.y0, box.x1, box.y1))


def _points_inside(pdf: bytes, r, eps=0.01):
    """Path points of the page's own content (not our black boxes) strictly inside r."""
    with pikepdf.open(io.BytesIO(pdf)) as p:
        ins = pikepdf.parse_content_stream(p.pages[0])
    depth, pts = 0, []
    for i in ins:
        if isinstance(i, pikepdf.ContentStreamInlineImage):
            continue
        op = str(i.operator)
        if op == "q":
            depth += 1
        elif op == "Q":
            depth -= 1
            if depth == 0:
                break                                       # the rest is our black boxes
        elif op in ("m", "l", "c", "re"):
            v = [float(x) for x in i.operands]
            pts += [(v[k], v[k + 1]) for k in range(0, len(v) - (2 if op == "re" else 0), 2)]
    return [p for p in pts if r[0] + eps < p[0] < r[2] - eps and r[1] + eps < p[1] < r[3] - eps]


# ------------------------------------------------------------------------------------------------- vector
def test_table_fills_and_rules_are_cut_not_fallen_back(tmp_path):
    pdf = new_pdf()
    f = helv(pdf)
    cells = []
    for r in range(4):
        for c in range(3):
            x, y = 72 + c * 150, 600 - r * 30
            cells.append(f"{0.85 if (r + c) % 2 else 0.95} g {x} {y} 150 30 re f")
    rules = " ".join(f"{72} {600 - r * 30} m {522} {600 - r * 30} l" for r in range(-1, 5))
    texts = " ".join(f"BT /F1 10 Tf {80 + c * 150} {610 - r * 30} Td (cell {r}{c} " +
                     (SECRET if (r, c) == (1, 1) else "value") + ") Tj ET" for r in range(4) for c in range(3))
    body = (" ".join(cells) + f" 0 g 0.8 w {rules} S {texts}").encode()
    add_page(pdf, body, pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=f)))
    src = save(pdf)
    marks = find_rects(src, SECRET) + [PageRect(1, 200, 560, 260, 640)]   # across a cell edge and two rules
    res = redacted(src, marks, tmp_path)
    st = res.report["pages"][1]["stats"]
    assert st["paths_cut"] >= 2
    assert not _points_inside(res.pdf, (200, 560, 260, 640))


def test_dashed_line_or_mesh_under_a_box_falls_back_to_a_picture_page(tmp_path):
    pdf = new_pdf()
    f = helv(pdf)
    body = (b"[4 2] 0 d 1 w 72 500 m 500 500 l S BT /F1 12 Tf 72 505 Td (dashed " + SECRET.encode() +
            b" line) Tj ET BT /F1 12 Tf 72 300 Td (searchable words elsewhere) Tj ET")
    add_page(pdf, body, pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=f)))
    src = save(pdf)
    marks = find_rects(src, SECRET) + [PageRect(1, 150, 495, 200, 520)]
    res = redacted(src, marks, tmp_path, modes=("fallback",))
    rep = res.report["pages"][1]
    assert "dashed" in rep["refused"]
    assert "searchable words elsewhere" in pdfium_text(res.pdf)[0]       # the invisible text layer
    assert rep["picture_bytes"] < 60_000                                  # grey page at 300 dpi, PNG-predicted
    assert res.report["fallback_pages"] == 1 and res.report["native_pages"] == 0


# ------------------------------------------------------------------------------------------------- images
def _noise(w, h, mode="RGB", seed=1):
    rng = np.random.default_rng(seed)
    base = np.linspace(0, 255, w)[None, :] * np.ones((h, 1))
    a = (base + rng.normal(0, 20, (h, w))).clip(0, 255).astype(np.uint8)
    if mode == "RGB":
        a = np.stack([a, a[::-1], 255 - a], axis=2)
    return Image.fromarray(a, mode)


def _pdf_with_image(make, at=(100, 400, 300, 200)):
    pdf = new_pdf()
    img = make(pdf)
    x, y, w, h = at
    add_page(pdf, f"q {w} 0 0 {h} {x} {y} cm /Im1 Do Q".encode(),
             pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im1=pdf.make_indirect(img))))
    return save(pdf)


def _jpeg(pdf, mode="RGB", w=400, h=300):
    im = _noise(w, h, mode)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=75)
    s = pikepdf.Stream(pdf, buf.getvalue())
    s.Type, s.Subtype, s.Width, s.Height, s.BitsPerComponent = Name.XObject, Name.Image, w, h, 8
    s.ColorSpace = Name.DeviceRGB if mode == "RGB" else Name.DeviceGray
    s.Filter = Name.DCTDecode
    return s


def _box_pixels(new_img: Image.Image, at, box):
    """The image's pixels under a page box."""
    x, y, w, h = at
    W, H = new_img.size
    x0, x1 = int((box[0] - x) / w * W), int((box[2] - x) / w * W)
    y0, y1 = int((y + h - box[3]) / h * H), int((y + h - box[1]) / h * H)
    return np.asarray(new_img)[y0:y1, x0:x1]


def test_jpeg_partly_under_a_box_stays_jpeg_and_is_painted(tmp_path):
    at = (100, 400, 300, 200)
    src = _pdf_with_image(_jpeg, at)
    box = (180, 450, 260, 520)
    res = redact_pdf.apply(src, [PageRect(1, *box)])
    assert res.report["verify"]["ok"], res.report["verify"]["failures"]
    imgs = page_images(res.pdf)
    assert len(imgs) == 1
    (name, new), = imgs.items()
    assert str(new.Filter) == "/DCTDecode"
    with pikepdf.open(io.BytesIO(src)) as p:
        old_len = len(p.pages[0].obj.Resources.XObject.Im1.read_raw_bytes())
    assert len(new.read_raw_bytes()) < 1.3 * old_len           # same tables: no lossless bloat
    px = _box_pixels(pikepdf.PdfImage(new).as_pil_image(), at, box)
    assert px.max() < 40                                          # what was under the box is gone
    # the black box grew to whole JPEG blocks
    d = res.report["pages"][1]["drawn"][0]
    assert d[0] <= box[0] and d[2] >= box[2]


def test_flate_images_keep_their_depth_and_soft_mask(tmp_path):
    def gray_with_smask(pdf):
        im = _noise(200, 100, "L")
        s = pikepdf.Stream(pdf, zlib.compress(im.tobytes()))
        s.Type, s.Subtype, s.Width, s.Height, s.BitsPerComponent = Name.XObject, Name.Image, 200, 100, 8
        s.ColorSpace, s.Filter = Name.DeviceGray, Name.FlateDecode
        m = pikepdf.Stream(pdf, zlib.compress(bytes([255]) * 20000))
        m.Type, m.Subtype, m.Width, m.Height, m.BitsPerComponent = Name.XObject, Name.Image, 200, 100, 8
        m.ColorSpace, m.Filter = Name.DeviceGray, Name.FlateDecode
        s.SMask = pdf.make_indirect(m)
        return s

    def bilevel(pdf):
        a = (np.asarray(_noise(160, 80, "L")) > 128)
        s = pikepdf.Stream(pdf, zlib.compress(np.packbits(a, axis=1).tobytes()))
        s.Type, s.Subtype, s.Width, s.Height, s.BitsPerComponent = Name.XObject, Name.Image, 160, 80, 1
        s.ColorSpace, s.Filter = Name.DeviceGray, Name.FlateDecode
        return s

    for make, bpc in ((gray_with_smask, 8), (bilevel, 1)):
        src = _pdf_with_image(make)
        res = redact_pdf.apply(src, [PageRect(1, 150, 450, 250, 520)])
        assert res.report["verify"]["ok"], res.report["verify"]["failures"]
        (_, new), = page_images(res.pdf).items()
        assert int(new.BitsPerComponent) == bpc and str(new.Filter) == "/FlateDecode"
        if bpc == 8:
            assert "/SMask" in new


def test_fax_and_stencil_and_jpx_images(tmp_path):
    def fax(pdf):
        im = Image.fromarray(((np.asarray(_noise(240, 120, "L")) > 100) * 255).astype(np.uint8)).convert("1")
        buf = io.BytesIO()
        im.save(buf, "TIFF", compression="group4")
        t = Image.open(io.BytesIO(buf.getvalue()))
        off, cnt = t.tag_v2[273][0], t.tag_v2[279][0]
        photometric = t.tag_v2.get(262, 0)
        s = pikepdf.Stream(pdf, buf.getvalue()[off:off + cnt])
        s.Type, s.Subtype, s.Width, s.Height, s.BitsPerComponent = Name.XObject, Name.Image, 240, 120, 1
        s.ColorSpace, s.Filter = Name.DeviceGray, Name.CCITTFaxDecode
        s.DecodeParms = pikepdf.Dictionary(K=-1, Columns=240, Rows=120, BlackIs1=photometric == 1)
        return s

    def stencil(pdf):
        a = (np.asarray(_noise(160, 80, "L")) > 128)
        s = pikepdf.Stream(pdf, zlib.compress(np.packbits(a, axis=1).tobytes()))
        s.Type, s.Subtype, s.Width, s.Height = Name.XObject, Name.Image, 160, 80
        s.ImageMask, s.Filter = True, Name.FlateDecode
        return s

    def jpx(pdf):
        im = _noise(200, 100, "RGB")
        buf = io.BytesIO()
        im.save(buf, "JPEG2000", irreversible=True, quality_mode="rates", quality_layers=[20])
        s = pikepdf.Stream(pdf, buf.getvalue())
        s.Type, s.Subtype, s.Width, s.Height = Name.XObject, Name.Image, 200, 100
        s.ColorSpace, s.Filter, s.BitsPerComponent = Name.DeviceRGB, Name.JPXDecode, 8
        return s

    def fax_black_is_1(pdf):
        s = fax(pdf)
        s.DecodeParms.BlackIs1 = not bool(s.DecodeParms.BlackIs1)
        return s

    for make in (fax, fax_black_is_1, stencil, jpx):
        src = _pdf_with_image(make)
        res = redact_pdf.apply(src, [PageRect(1, 150, 450, 250, 520)])
        assert res.report["verify"]["ok"], (make.__name__, res.report["verify"]["failures"])
        assert res.report["pages"][1]["mode"] in ("native", "wide"), (make.__name__, res.report["pages"][1])


def test_inline_images_partly_and_fully_under_boxes(tmp_path):
    pdf = new_pdf()
    data = bytes(range(0, 256, 4))[:64] * 1
    body = (b"q 100 0 0 100 100 400 cm BI /W 8 /H 8 /CS /G /BPC 8 ID " + data + b" EI Q\n"
            b"q 50 0 0 50 300 400 cm BI /W 8 /H 8 /CS /G /BPC 8 ID " + data + b" EI Q\n")
    add_page(pdf, body)
    src = save(pdf)
    res = redact_pdf.apply(src, [PageRect(1, 150, 380, 220, 520), PageRect(1, 290, 390, 360, 460)])
    assert res.report["verify"]["ok"], res.report["verify"]["failures"]
    st = res.report["pages"][1]["stats"]
    assert st["inline_images_painted"] == 1 and st["inline_images_removed"] == 1


def test_scanned_page_with_an_ocr_layer(tmp_path):
    """A scan (one JPEG over the page) with an invisible OCR text layer, as OCRmyPDF makes them."""
    W, H = 1275, 1650                                             # 150 dpi letter
    im = Image.new("L", (W, H), 245)
    d = ImageDraw.Draw(im)
    try:
        from PIL import ImageFont
        fnt = ImageFont.truetype(ttf(), 36)
    except Exception:  # noqa: BLE001
        fnt = None
    words = [("Purchase", 150, 300), ("price", 380, 300), (SECRET, 540, 300), ("Holdings", 720, 300)]
    for w, x, y in words:
        d.text((x, y), w, fill=20, font=fnt)
    noise = np.random.default_rng(3).normal(0, 6, (H, W))
    im = Image.fromarray((np.asarray(im) + noise).clip(0, 255).astype(np.uint8))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=75)
    pdf = new_pdf()
    s = pikepdf.Stream(pdf, buf.getvalue())
    s.Type, s.Subtype, s.Width, s.Height, s.BitsPerComponent = Name.XObject, Name.Image, W, H, 8
    s.ColorSpace, s.Filter = Name.DeviceGray, Name.DCTDecode
    f = helv(pdf)
    ocr = b"".join(b"BT 3 Tr /F1 17 Tf 1 0 0 1 %.2f %.2f Tm (%s) Tj ET\n" % (x * 72 / 150, 792 - (y + 30) * 72 / 150, w.encode())
                   for w, x, y in words)
    add_page(pdf, b"q 612 0 0 792 0 0 cm /Scan Do Q\n" + ocr,
             pikepdf.Dictionary(XObject=pikepdf.Dictionary(Scan=pdf.make_indirect(s)), Font=pikepdf.Dictionary(F1=f)))
    src = save(pdf)
    res = redacted(src, find_rects(src, SECRET), tmp_path)
    assert len(res.pdf) < 1.3 * len(src)                          # not the 4.8x of lossless re-encoding
    st = res.report["pages"][1]["stats"]
    assert st["images_painted"] == 1 and st["glyphs_removed"] == len(SECRET)
    assert "Holdings" in pdfium_text(res.pdf)[0]


# ------------------------------------------------------------------------------------ office-made PDFs
_FODT = """<?xml version="1.0" encoding="UTF-8"?>
<office:document xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"
 xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0" xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"
 xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0"
 office:version="1.3" office:mimetype="application/vnd.oasis.opendocument.text">
 <office:font-face-decls>
  <style:font-face style:name="Carlito" svg:font-family="Carlito" xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0"/>
  <style:font-face style:name="Liberation Serif" svg:font-family="'Liberation Serif'" xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0"/>
 </office:font-face-decls>
 <office:automatic-styles>
  <style:style style:name="P1" style:family="paragraph"><style:text-properties style:font-name="Carlito" fo:font-size="11pt"/></style:style>
  <style:style style:name="P2" style:family="paragraph"><style:paragraph-properties fo:text-align="justify"/><style:text-properties style:font-name="Liberation Serif" fo:font-size="10.5pt"/></style:style>
  <style:style style:name="C1" style:family="table-cell"><style:table-cell-properties fo:background-color="#dde5f0" fo:border="0.5pt solid #000000"/></style:style>
 </office:automatic-styles>
 <office:body><office:text>
  <text:p text:style-name="P1">Confidential Information Memorandum for Project {s}</text:p>
  <text:p text:style-name="P2">The Company, known internally as {s} Holdings, grew net revenue to 48.7 million in fiscal 2025 as it added two branches and renewed its largest contract on improved terms. Margins held steady despite higher labour costs across the region, and the board expects the same next year.</text:p>
  <table:table table:name="T1"><table:table-column table:number-columns-repeated="3"/>
   <table:table-row><table:table-cell table:style-name="C1"><text:p text:style-name="P1">Buyer</text:p></table:table-cell><table:table-cell table:style-name="C1"><text:p text:style-name="P1">{s} Partners</text:p></table:table-cell><table:table-cell table:style-name="C1"><text:p text:style-name="P1">48.7</text:p></table:table-cell></table:table-row>
   <table:table-row><table:table-cell table:style-name="C1"><text:p text:style-name="P1">Seller</text:p></table:table-cell><table:table-cell table:style-name="C1"><text:p text:style-name="P1">Osprey Ltd</text:p></table:table-cell><table:table-cell table:style-name="C1"><text:p text:style-name="P1">12.1</text:p></table:table-cell></table:table-row>
  </table:table>
  <text:p text:style-name="P2">Ligatures: office efficiency affirms the figures. Final paragraph without the name.</text:p>
 </office:text></office:body></office:document>
"""


def _office_pdf(tmp: Path, soffice: str) -> bytes:
    if not Path(soffice).exists() and not shutil.which(soffice):
        pytest.skip(f"{soffice} not installed")
    src = tmp / "doc.fodt"
    src.write_text(_FODT.replace("{s}", SECRET))
    prof = tmp / "profile"
    r = subprocess.run([soffice, "--headless", "--norestore", f"-env:UserInstallation=file://{prof}",
                        "--convert-to", "pdf", "--outdir", str(tmp), str(src)], capture_output=True, timeout=180)
    out = tmp / "doc.pdf"
    if not out.exists():
        pytest.skip(f"{soffice} could not convert: {r.stderr[-200:]!r}")
    return out.read_bytes()


@pytest.mark.parametrize("soffice", ["soffice", "/opt/collaboraoffice/program/soffice"], ids=["libreoffice", "collabora"])
def test_office_made_pdfs(tmp_path, soffice):
    src = _office_pdf(tmp_path, soffice)
    assert pdfium_text(src)[0].count(SECRET) == 3
    res = redacted(src, find_rects(src, SECRET), tmp_path)
    t = pdfium_text(res.pdf)[0]
    assert "Osprey Ltd" in t and "48.7" in t and "Partners" in t


# ------------------------------------------------------------------------- annotations, fields, structure
def _appearance(pdf, f, text, w=200, h=20):
    ap = pdf.make_stream(f"BT /F1 10 Tf 2 5 Td ({text}) Tj ET".encode())
    ap.Type, ap.Subtype, ap.BBox = Name.XObject, Name.Form, [0, 0, w, h]
    ap.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=f))
    return ap


def test_annotations_and_form_fields_carrying_the_text(tmp_path):
    pdf = new_pdf()
    f = helv(pdf)
    page = add_page(pdf, f"BT /F1 12 Tf 72 700 Td (The buyer is {SECRET} today) Tj ET".encode(),
                    pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=f)))
    link = pdf.make_indirect(pikepdf.Dictionary(Type=Name.Annot, Subtype=Name.Link, Rect=[150, 695, 230, 715],
                                                A=pikepdf.Dictionary(S=Name.URI, URI="https://example.com/x")))
    note = pdf.make_indirect(pikepdf.Dictionary(Type=Name.Annot, Subtype=Name.Text, Rect=[400, 400, 420, 420],
                                                Contents=f"ask {SECRET} about it"))
    free = pdf.make_indirect(pikepdf.Dictionary(Type=Name.Annot, Subtype=Name.FreeText, Rect=[72, 300, 272, 320],
                                                Contents=f"{SECRET} note", DA="/F1 10 Tf 0 g",
                                                AP=pikepdf.Dictionary(N=_appearance(pdf, f, f"{SECRET} note"))))
    field = pdf.make_indirect(pikepdf.Dictionary(Type=Name.Annot, Subtype=Name.Widget, FT=Name.Tx, T="buyer",
                                                 V=f"{SECRET} Partners", Rect=[72, 200, 272, 220],
                                                 AP=pikepdf.Dictionary(N=_appearance(pdf, f, f"{SECRET} Partners"))))
    other = pdf.make_indirect(pikepdf.Dictionary(Type=Name.Annot, Subtype=Name.Widget, FT=Name.Tx, T="city",
                                                 V="Dallas", Rect=[72, 150, 272, 170],
                                                 AP=pikepdf.Dictionary(N=_appearance(pdf, f, "Dallas"))))
    page.obj.Annots = pikepdf.Array([link, note, free, field, other])
    pdf.Root.AcroForm = pikepdf.Dictionary(Fields=pikepdf.Array([field, other]),
                                           DR=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=f)),
                                           XFA=pdf.make_stream(f"<xdp><buyer>{SECRET}</buyer></xdp>".encode()))
    src = save(pdf)
    res = redacted(src, find_rects(src, SECRET), tmp_path)
    ann = res.report["doc"]["annotations"]
    assert ann["under_box"] == 1 and ann["holding_text"] == 3 and ann["fields"] >= 1
    with pikepdf.open(io.BytesIO(res.pdf)) as p:
        left = list(p.pages[0].obj.get("/Annots", []))
        assert len(left) == 1 and str(left[0].T) == "city"
        assert [str(x.T) for x in p.Root.AcroForm.Fields] == ["city"] and "/XFA" not in p.Root.AcroForm


def test_metadata_outline_names_labels_structure_and_attachments(tmp_path):
    pdf = new_pdf()
    f = helv(pdf)
    page = add_page(pdf, b"BT /F1 12 Tf 72 700 Td (Summary of " + SECRET.encode() + b") Tj ET "
                         b"/Span <</ActualText (" + SECRET.encode() + b" again)>> BDC BT /F1 12 Tf 72 600 Td (xx) Tj ET EMC",
                    pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=f)))
    pdf.docinfo["/Title"] = f"{SECRET} CIM"
    with pdf.open_metadata(set_pikepdf_as_editor=False) as m:
        m["dc:title"] = f"{SECRET} CIM"
    with pdf.open_outline() as ol:
        ol.root.append(pikepdf.OutlineItem(f"{SECRET} terms", 0))
    dest = pikepdf.Array([page.obj, Name.XYZ, 0, 792, 0])
    pdf.Root.Names = pikepdf.Dictionary(Dests=pikepdf.Dictionary(Names=pikepdf.Array([f"{SECRET}-terms", dest])))
    pdf.Root.Dests = pikepdf.Dictionary({"/" + SECRET + "Terms": dest})
    pdf.Root.PageLabels = pikepdf.Dictionary(Nums=pikepdf.Array([0, pikepdf.Dictionary(S=Name.D, P=f"{SECRET}-")]))
    pdf.Root.PieceInfo = pikepdf.Dictionary(App=pikepdf.Dictionary(Private=f"{SECRET} source"))
    pdf.Root.StructTreeRoot = pikepdf.Dictionary(Type=Name.StructTreeRoot,
                                                 K=pikepdf.Dictionary(S=Name.P, ActualText=f"{SECRET} words"))
    thumb = pikepdf.Stream(pdf, b"\x00" * 30)
    thumb.Width, thumb.Height, thumb.BitsPerComponent, thumb.ColorSpace = 10, 3, 8, Name.DeviceGray
    page.obj.Thumb = pdf.make_indirect(thumb)
    pdf.attachments["memo.txt"] = f"{SECRET} attachment".encode()
    src = save(pdf)
    res = redacted(src, find_rects(src, SECRET), tmp_path)
    assert res.report["verify"]["doc"]["clean"]
    # PDFium reads the span as its replacement text, so the search marked the drawn "xx" as well
    with pikepdf.open(io.BytesIO(res.pdf)) as p:
        assert b"/ActualText" not in p.pages[0].obj.Contents.read_bytes()


def _flat_file(src: bytes) -> bytes:
    """The same document saved with a classic cross-reference table, so a revision can be appended by hand."""
    with pikepdf.open(io.BytesIO(src)) as p:
        buf = io.BytesIO()
        p.save(buf, object_stream_mode=pikepdf.ObjectStreamMode.disable, compress_streams=False,
               stream_decode_level=pikepdf.StreamDecodeLevel.generalized)
        return buf.getvalue()


def _append_revision(base: bytes, num: int | None, obj_body: bytes) -> bytes:
    """An incremental update: object `num` (a new object when None) replaced by `obj_body`."""
    with pikepdf.open(io.BytesIO(base)) as p:
        root = p.Root.objgen[0]
        size = int(p.trailer.Size)
    if num is None:
        num, size = size, size + 1
    obj = b"%d 0 obj\n" % num + obj_body + b"\nendobj\n"
    start = len(base)
    prev = int(re.findall(rb"startxref\s+(\d+)", base)[-1])
    xref = b"xref\n0 1\n0000000000 65535 f \n%d 1\n%010d 00000 n \n" % (num, start)
    trailer = b"trailer\n<< /Size %d /Root %d 0 R /Prev %d >>\nstartxref\n%d\n%%%%EOF\n" % (
        size, root, prev, start + len(obj))
    return base + obj + xref + trailer


def test_incremental_update_leftovers_are_not_carried(tmp_path):
    pdf = new_pdf()
    f = helv(pdf)
    add_page(pdf, b"BT /F1 12 Tf 72 700 Td (old revision said Osprey Bidco) Tj ET",
             pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=f)))
    base = _flat_file(save(pdf))
    with pikepdf.open(io.BytesIO(base)) as p:
        cid = p.pages[0].obj.Contents.objgen[0]
    body = f"BT /F1 12 Tf 72 700 Td (new revision says {SECRET} Bidco) Tj ET".encode()
    src = _append_revision(base, cid, b"<< /Length %d >>\nstream\n" % len(body) + body + b"\nendstream")
    assert SECRET in pdfium_text(src)[0] and b"Osprey" in src
    res = redacted(src, find_rects(src, SECRET), tmp_path, secrets=(SECRET, "Osprey"))
    assert res.pdf.count(b"startxref") == 1


def test_hidden_layer_content_is_dropped(tmp_path):
    pdf = new_pdf()
    f = helv(pdf)
    ocg = pdf.make_indirect(pikepdf.Dictionary(Type=Name.OCG, Name="notes"))
    pdf.Root.OCProperties = pikepdf.Dictionary(OCGs=[ocg], D=pikepdf.Dictionary(OFF=[ocg]))
    add_page(pdf, b"BT /F1 12 Tf 72 700 Td (visible " + SECRET.encode() + b" word) Tj ET "
                  b"/OC /oc1 BDC BT /F1 12 Tf 72 500 Td (hidden layer names Osprey) Tj ET EMC",
             pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=f), Properties=pikepdf.Dictionary(oc1=ocg)))
    src = save(pdf)
    res = redacted(src, find_rects(src, SECRET), tmp_path, secrets=(SECRET, "Osprey"))
    assert res.report["pages"][1]["stats"]["hidden_removed"] >= 1


# ------------------------------------------------------------------------------------- the engine itself
def test_same_input_same_bytes(tmp_path):
    src = text_pdf([f"one {SECRET} two", "three"])
    marks = find_rects(src, SECRET)
    assert redact_pdf.apply(src, marks).pdf == redact_pdf.apply(src, marks).pdf


def test_a_box_off_the_document_is_refused():
    src = text_pdf(["x"])
    with pytest.raises(ValueError):
        redact_pdf.apply(src, [PageRect(2, 0, 0, 10, 10)])


def test_named_strings_are_scanned_everywhere(tmp_path):
    src = text_pdf([f"see {SECRET}", "end"])
    with pikepdf.open(io.BytesIO(src)) as p:
        p.docinfo["/Subject"] = "Osprey and friends"
        buf = io.BytesIO()
        p.save(buf)
    res = redact_pdf.apply(buf.getvalue(), find_rects(buf.getvalue(), SECRET), strings=["Osprey"])
    assert res.report["verify"]["ok"]
    assert res.report["targets"] >= 2                 # the marked word and the named string
    assert_gone(res.pdf, ["Osprey", SECRET], tmp_path)


# ----------------------------------------------------------------------------------- the gate says no
def _cover_only(src: bytes, rects) -> bytes:
    """A fake redaction: black boxes drawn over the text, nothing removed."""
    with pikepdf.open(io.BytesIO(src)) as p:
        page = p.pages[0]
        page.contents_add(p.make_stream(b"q 0 g " + b" ".join(b"%f %f %f %f re" % (r[0], r[1], r[2] - r[0], r[3] - r[1])
                                                               for r in rects) + b" f Q"))
        buf = io.BytesIO()
        p.save(buf)
        return buf.getvalue()


def _rects(src, text):
    doc = pdfium.PdfDocument(src)
    try:
        return redact_pdf._user_rects(doc, find_rects(src, text))
    finally:
        doc.close()


def test_verify_rejects_a_cover_only_redaction():
    src = text_pdf([f"the {SECRET} deal", "other"])
    rects = _rects(src, SECRET)
    out = _cover_only(src, rects[1])
    rep = verify.check(src, out, rects, rects, [po.normalise(SECRET)])
    assert not rep["ok"]
    assert rep["pages"][1]["pdfium_under"] == len(SECRET) and rep["pages"][1]["own_under"] == len(SECRET)
    assert rep["doc"]["strings_found"]
    with pytest.raises(verify.NotVerified):
        verify.require(rep)


def test_verify_rejects_moved_text_a_white_box_and_a_second_revision():
    src = text_pdf([f"the {SECRET} deal", "other words here"])
    rects = _rects(src, SECRET)
    good = redact_pdf.apply(src, find_rects(src, SECRET))
    drawn = {1: good.report["pages"][1]["drawn"]}
    tg = [po.normalise(SECRET)]
    assert verify.check(src, good.pdf, rects, drawn, tg)["ok"]
    with pikepdf.open(io.BytesIO(good.pdf)) as p:      # kept text moved by 3 pt
        c = p.pages[0].obj.Contents.read_bytes().replace(b"72 700 Tm", b"75 700 Tm", 1)
        p.pages[0].obj.Contents = p.make_stream(c)
        buf = io.BytesIO()
        p.save(buf)
    rep = verify.check(src, buf.getvalue(), rects, drawn, tg)
    assert not rep["ok"] and not rep["pages"][1]["pixels"]
    with pikepdf.open(io.BytesIO(good.pdf)) as p:      # the box drawn white
        c = p.pages[0].obj.Contents.read_bytes().replace(b"q 0 g 0 G", b"q 1 g 1 G")
        p.pages[0].obj.Contents = p.make_stream(c)
        buf = io.BytesIO()
        p.save(buf)
    rep = verify.check(src, buf.getvalue(), rects, drawn, tg)
    assert not rep["ok"] and not rep["pages"][1]["black"]
    second = _append_revision(_flat_file(good.pdf), None, b"<< /Note (later) >>")
    assert pdfium.PdfDocument(second) is not None
    rep = verify.check(src, second, rects, drawn, tg)
    assert not rep["ok"] and not rep["doc"]["revision"]


def test_verify_ignores_font_names_and_finds_hex_text(tmp_path):
    """A target that is only a font's name is not a leak; the same word in a hex string in a Type 0 font is."""
    pdf = new_pdf()
    f = pdf.make_indirect(pikepdf.Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name("/Helvetica"),
                                             Encoding=Name.WinAnsiEncoding))
    desc = pdf.make_indirect(pikepdf.Dictionary(Type=Name.FontDescriptor, FontName=Name("/ABCDEF+FalconSans"),
                                                Flags=32, FontBBox=[0, 0, 1000, 1000], ItalicAngle=0, Ascent=800,
                                                Descent=-200, CapHeight=700, StemV=80))
    f2 = pdf.make_indirect(pikepdf.Dictionary(Type=Name.Font, Subtype=Name.TrueType, BaseFont=Name("/ABCDEF+FalconSans"),
                                              FirstChar=32, LastChar=126, Widths=[500] * 95, FontDescriptor=desc,
                                              Encoding=Name.WinAnsiEncoding))
    add_page(pdf, b"BT /F1 12 Tf 72 700 Td (plain words only) Tj ET BT /F2 1 Tf 72 100 Td ( ) Tj ET",
             pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=f, F2=f2)))
    src = save(pdf)
    rep = verify.check(src, src, {}, {}, [po.normalise(SECRET)])
    assert rep["doc"]["strings_found"] == [], rep["doc"]["strings_found"]
    hexsrc = _type0_pdf([f"hex {SECRET} text"], ttf())
    assert f"{SECRET}".encode() not in hexsrc and SECRET.encode("utf-16-be") not in hexsrc
    rep = verify.check(hexsrc, hexsrc, {}, {}, [po.normalise(SECRET)])
    assert any("our reading" in h for h in rep["doc"]["strings_found"])


def test_own_reader_agrees_with_pdfium_on_glyph_places():
    """Our reading of positions (standard 14 widths, TJ, Tc/Tw/Tz, Type 0) matches PDFium's to within 0.5 pt."""
    for src in (text_pdf(["Average widths: WAVE iiii 0123 ,.;"], font="Times-Bold"), _type0_pdf(["Wide WAVE iiii"], ttf())):
        with pikepdf.open(io.BytesIO(src)) as p:
            gl = [g for g in po.read_page(p, p.pages[0]).glyphs if g.text.strip()]
        doc = pdfium.PdfDocument(src)
        chars = [c for c in verify.page_chars(doc, 0) if c[1] is not None]
        doc.close()
        assert len(gl) == len(chars)
        for g, c in zip(gl, chars):
            assert g.text == c[0]
            assert abs(po.bbox(g.quad)[0] - c[2][0]) < 0.5, (g.text, po.bbox(g.quad), c)
