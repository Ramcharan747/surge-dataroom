"""Reading page text, deciding which pages need OCR, the OCR step in the document service, search
snippets, and matching a leak's words to a page. No database; OCR itself is replaced by a double
(ocr_double) except in the one test that runs the real OCRmyPDF and Tesseract when they are installed."""
import json
import os
import shutil
import threading
import time
from pathlib import Path

import numpy as np
import pikepdf
import pypdfium2 as pdfium
import pytest
from PIL import Image, ImageDraw, ImageFont

from dataroom import convert, redact, search, textindex
from test_pipeline import make_pdf

# What the double "reads" on every page it is given: one word per slot, each placed on its own, so a
# word whose place has been blacked out (a redaction) is not read, as a real OCR engine would not.
OCR_WORDS = ["Escrow", "amount", "2,750,000", "held", "by", "Meridian", "Trust"]


def ocr_double(src: Path, tmp: Path) -> Path:
    """Stands in for textindex.ocr_pdf: the same pages with an invisible text layer of OCR_WORDS at
    known places (y = 400 pt from the bottom, word k at x = 60 + 75 k), skipping any word whose
    place is dark on the page."""
    out = tmp / f"ocr-{src.stem}.pdf"
    doc = pdfium.PdfDocument(str(src))
    dark = []
    for n in range(len(doc)):
        img = np.asarray(doc[n].render(scale=1).to_pil().convert("L"))
        H = img.shape[0]
        dark.append([float((img[H - 412:H - 398, 60 + 75 * k:60 + 75 * k + 40] < 60).mean()) > 0.6 for k in range(len(OCR_WORDS))])
    doc.close()
    with pikepdf.open(src) as pdf:
        font = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica))
        for n, page in enumerate(pdf.pages):
            name = page.add_resource(font, pikepdf.Name.Font)
            ops = "".join(f"BT 3 Tr {name} 12 Tf 1 0 0 1 {60 + 75 * k} 400 Tm ({w}) Tj ET "
                          for k, w in enumerate(OCR_WORDS) if not dark[n][k])
            page.contents_add(pdf.make_stream(ops.encode()), prepend=False)
        pdf.save(out)
    return out


def scan_pdf(path: Path, pages: int = 1, digital_after: int = 0) -> Path:
    """A scanned-looking PDF: each page only a picture (lines of grey 'ink', no text layer), then
    `digital_after` ordinary text pages."""
    pdf = pikepdf.Pdf.new()
    for _ in range(pages):
        im = Image.new("L", (1275, 1650), 255)
        d = ImageDraw.Draw(im)
        for k in range(8):
            d.rectangle([150, 150 + 60 * k, 1100, 170 + 60 * k], fill=40)      # stands in for lines of type, above the OCR words
        x = pikepdf.Stream(pdf, im.tobytes())
        x.Type, x.Subtype, x.Width, x.Height = pikepdf.Name.XObject, pikepdf.Name.Image, im.width, im.height
        x.ColorSpace, x.BitsPerComponent = pikepdf.Name.DeviceGray, 8
        pdf.pages.append(pikepdf.Page(pikepdf.Dictionary(
            Type=pikepdf.Name.Page, MediaBox=[0, 0, 612, 792], Resources=pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im0=x)),
            Contents=pdf.make_stream(b"q 612 0 0 792 0 0 cm /Im0 Do Q"))))
    if digital_after:
        with pikepdf.open(make_pdf(path.with_suffix(".digital.pdf"), pages=digital_after)) as d:
            for p in d.pages:
                pdf.pages.append(p)
            pdf.save(path)
    else:
        pdf.save(path)
    return path


# ------------------------------------------------------------------ which pages need OCR
def test_digital_pages_keep_their_own_text_and_scans_are_sent_to_ocr(tmp_path):
    pages = textindex.read_pdf(scan_pdf(tmp_path / "mixed.pdf", pages=1, digital_after=2))
    assert [p.reason for p in pages] == ["no text", "", ""]
    assert pages[1].source == "file" and "Page 1: line 1" in pages[1].body
    words = pages[1].words
    assert words[:4] == ["page", "1", "line", "1"] and len(pages[1].boxes) == 4 * len(words)
    x, y, w, h = pages[1].boxes[:4]
    assert 0.11 < x < 0.13 and 0.08 < y < 0.13 and 0 < w < 0.1 and 0.01 < h < 0.04      # "Page" at 72 pt from the left, baseline 92 pt from the top
    assert pages[1].aspect == pytest.approx(792 / 612, abs=1e-4)


def test_blank_page_is_not_sent_to_ocr(tmp_path):
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    pdf.save(tmp_path / "blank.pdf")
    [p] = textindex.read_pdf(tmp_path / "blank.pdf")
    assert (p.reason, p.source) == ("", "none")


def test_unreadable_text_and_a_scan_with_a_typed_stamp_are_sent_to_ocr(tmp_path):
    assert textindex.needs_ocr(None, "  ab��" * 10) == "unreadable"
    # a scanned page with a typed Bates number on top: some text, but the page is a picture
    src = scan_pdf(tmp_path / "s.pdf")
    with pikepdf.open(src) as pdf:
        font = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica))
        page = pdf.pages[0]
        name = page.add_resource(font, pikepdf.Name.Font)
        page.contents_add(pdf.make_stream(f"BT {name} 9 Tf 500 20 Td (SURGE-CEDAR-000123 CONFIDENTIAL) Tj ET".encode()), prepend=False)
        pdf.save(tmp_path / "stamped.pdf")
    [p] = textindex.read_pdf(tmp_path / "stamped.pdf")
    assert p.reason == "picture"


def test_ocr_pages_replace_only_their_own_pages_in_the_text_source(tmp_path):
    src = scan_pdf(tmp_path / "mixed.pdf", pages=2, digital_after=1)
    original = src.read_bytes()
    res = textindex.read_version(src, ocr_double)
    assert res.ocr_pages == [1, 2] and res.ocr_missing == [] and res.error is None
    assert src.read_bytes() == original                                         # the version itself is never changed
    assert [p.source for p in res.pages] == ["ocr", "ocr", "file"]
    assert "Meridian" in res.pages[0].body and "meridian" in res.pages[0].words
    assert "Page 1: line 1" in res.pages[2].body
    with pikepdf.open(res.source_pdf) as a, pikepdf.open(src) as b:
        assert len(a.pages) == len(b.pages) == 3
    # redaction "find text" on the text source finds the OCR'd word, with a box over where it sits
    hits = redact.find(res.source_pdf, "meridian", loose_pages={1, 2})
    assert {h.page for h in hits} == {1, 2}
    h = hits[0]
    assert h.x == pytest.approx((60 + 75 * 5) / 612, abs=0.01) and h.y == pytest.approx((792 - 412) / 792, abs=0.02)


def test_when_ocr_is_missing_digital_pages_are_still_read_and_scans_wait(tmp_path):
    src = scan_pdf(tmp_path / "mixed.pdf", pages=1, digital_after=1)

    def missing(_src, _tmp):
        raise convert.ConvertError("OCR is not installed on this server (Tesseract is missing).")
    res = textindex.read_version(src, missing)
    assert res.ocr_pages == [] and res.ocr_missing == [1] and "not installed" in res.error and res.source_pdf is None
    assert res.pages[0].ocr_missing and res.pages[1].source == "file"
    assert textindex.read_version(src, None).ocr_missing == [1]


def test_ocr_that_changes_the_page_size_is_refused(tmp_path):
    src = scan_pdf(tmp_path / "s.pdf")

    def shrinks(s, tmp):
        out = ocr_double(s, tmp)
        with pikepdf.open(out, allow_overwriting_input=True) as p:
            p.pages[0].mediabox = [0, 0, 300, 300]
            p.save(out)
        return out
    res = textindex.read_version(src, shrinks)
    assert res.ocr_missing == [1] and "size" in res.error


# ------------------------------------------------------------------ the document service
def test_ocr_jobs_have_their_own_pool_in_the_document_service(tmp_path):
    for name, kind in (("a", "ocr"), ("b", "office"), ("c", "check"), ("d", "image"), ("e", "ocr"), ("g", "numbers")):
        (tmp_path / name).mkdir()
        (tmp_path / name / "ready").write_text(json.dumps({"ext": "pdf", "kind": kind}))
        time.sleep(0.01)
    (tmp_path / "f").mkdir()
    (tmp_path / "f" / "ready").write_text("not json")          # unreadable: the convert pool takes it and fails it with a reason
    assert convert.claim(tmp_path, "ocr").name == "a"
    assert convert.claim(tmp_path, "check").name == "c"
    assert convert.claim(tmp_path, "check").name == "g"                 # a leaked picture is read in the fast pool
    assert convert.claim(tmp_path, "convert").name == "b"
    assert convert.claim(tmp_path, "convert").name == "d"
    assert convert.claim(tmp_path, "convert").name == "f"
    assert convert.claim(tmp_path, "convert") is None and convert.claim(tmp_path, "check") is None
    assert convert.claim(tmp_path, None).name == "e"


def test_one_reading_of_a_leaked_picture_gives_numbers_and_words():
    """ocr.py reads a leak once; the same TSV gives the numbers (spreadsheets) and the words with
    their boxes (pages), both in pixels of the picture as it was uploaded."""
    from dataroom import ocr
    head = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
    rows = ["5\t1\t1\t1\t1\t1\t20\t40\t60\t20\t95\tEBITDA", "5\t1\t1\t1\t1\t2\t100\t40\t80\t20\t91\t4,250,000",
            "4\t1\t1\t1\t1\t0\t20\t40\t160\t20\t-1\t", "5\t1\t1\t1\t1\t3\t200\t40\t10\t20\t30\t "]
    tsv = "\n".join([head] + rows)
    assert ocr.parse_tsv(tsv, 2.0) == [("4250000", (100 + 80 - 1) / 2, 25.0)]
    assert ocr.parse_words(tsv, 2.0) == [("EBITDA", 10.0, 20.0, 30.0, 10.0), ("4,250,000", 50.0, 20.0, 40.0, 10.0)]


def test_ocr_job_without_ocr_installed_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(convert, "OCR_PATH", str(tmp_path / "nothing"))
    job = tmp_path / "job"
    job.mkdir()
    shutil.copyfile(scan_pdf(tmp_path / "s.pdf"), job / "input.pdf")
    (job / "taken").write_text(json.dumps({"ext": "pdf", "kind": "ocr"}))
    convert.run_job(job, tmp_path)
    assert (job / "done").exists() and "OCR is not installed" in (job / "error.txt").read_text()


@pytest.mark.skipif(convert.ocr_missing() is not None, reason="OCRmyPDF and Tesseract are not installed")
def test_real_ocr_through_the_document_service(tmp_path, monkeypatch):
    """The real thing, where it is installed: a page of type drawn as a picture comes back with its words."""
    monkeypatch.setattr(convert, "clean_profile", lambda base: base)        # OCR does not use LibreOffice
    im = Image.new("L", (2550, 3300), 255)
    font = ImageFont.load_default(size=48)
    ImageDraw.Draw(im).text((300, 400), "Purchase price 41,250,000 payable at closing", font=font, fill=0)
    pdf = pikepdf.Pdf.new()
    x = pikepdf.Stream(pdf, im.tobytes())
    x.Type, x.Subtype, x.Width, x.Height = pikepdf.Name.XObject, pikepdf.Name.Image, im.width, im.height
    x.ColorSpace, x.BitsPerComponent = pikepdf.Name.DeviceGray, 8
    pdf.pages.append(pikepdf.Page(pikepdf.Dictionary(Type=pikepdf.Name.Page, MediaBox=[0, 0, 612, 792],
                                                     Resources=pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im0=x)),
                                                     Contents=pdf.make_stream(b"q 612 0 0 792 0 0 cm /Im0 Do Q"))))
    pdf.save(tmp_path / "scan.pdf")
    spool, stop = tmp_path / "spool", threading.Event()
    threading.Thread(target=convert.serve, args=(spool, 1, stop), daemon=True).start()
    try:
        for _ in range(100):
            if (spool / ".alive").exists():
                break
            time.sleep(0.1)
        res = textindex.read_version(tmp_path / "scan.pdf", lambda s, t: textindex.ocr_pdf(s, t, spool))
    finally:
        stop.set()
    assert res.ocr_pages == [1], res.error
    assert "41250000" in res.pages[0].words and "closing" in res.pages[0].words


def _service(tmp_path, monkeypatch):
    monkeypatch.setattr(convert, "clean_profile", lambda base: base)        # OCR does not use LibreOffice
    spool, stop = tmp_path / "spool", threading.Event()
    threading.Thread(target=convert.serve, args=(spool, 1, stop), daemon=True).start()
    for _ in range(100):
        if (spool / ".alive").exists():
            break
        time.sleep(0.1)
    return spool, stop


def _image_page(pdf, im: Image.Image, media, rotate=0, crop=None):
    x = pikepdf.Stream(pdf, im.tobytes())
    x.Type, x.Subtype, x.Width, x.Height = pikepdf.Name.XObject, pikepdf.Name.Image, im.width, im.height
    x.ColorSpace, x.BitsPerComponent = pikepdf.Name.DeviceGray, 8
    w, h = media
    page = pikepdf.Dictionary(Type=pikepdf.Name.Page, MediaBox=[0, 0, w, h], Resources=pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im0=x)),
                              Contents=pdf.make_stream(f"q {w} 0 0 {h} 0 0 cm /Im0 Do Q".encode()))
    if rotate:
        page.Rotate = rotate
    if crop:
        page.CropBox = crop
    pdf.pages.append(pikepdf.Page(page))


@pytest.mark.skipif(convert.ocr_missing() is not None, reason="OCRmyPDF and Tesseract are not installed")
@pytest.mark.parametrize("shape", ["plain", "cropped", "rotated"])
def test_real_ocr_boxes_cover_the_ink_of_the_word_as_shown(tmp_path, monkeypatch, shape):
    """With the installed OCRmyPDF and Tesseract: a scanned page, plain, with a CropBox, or stored
    sideways with /Rotate 90. The OCR copy keeps the page as shown, and redaction's Find on it gives a
    box that covers every dark pixel of the word on the original page (what a redaction must remove)."""
    W, H = 2550, 3300                                     # Letter at 300 dpi, as shown
    shown = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(shown)
    font = ImageFont.load_default(size=56)
    d.text((420, 700), "The escrow is held by", font=font, fill=0)
    d.text((1400, 1500), "Meridian", font=font, fill=0)                    # alone, so its ink is easy to find
    d.text((420, 2300), "Purchase price 41,250,000 payable at closing", font=font, fill=0)
    pdf = pikepdf.Pdf.new()
    if shape == "rotated":                                # stored sideways, shown upright
        _image_page(pdf, shown.rotate(90, expand=True), (792, 612), rotate=90)
    elif shape == "cropped":                              # a wider sheet, of which the Letter part is shown
        sheet = Image.new("L", (W + 300, H + 300), 255)
        sheet.paste(shown, (150, 150))
        _image_page(pdf, sheet, (612 + 72, 792 + 72), crop=[36, 36, 648, 828])
    else:
        _image_page(pdf, shown, (612, 792))
    src = tmp_path / "scan.pdf"
    pdf.save(src)
    spool, stop = _service(tmp_path, monkeypatch)
    try:
        res = textindex.read_version(src, lambda s, t: textindex.ocr_pdf(s, t, spool))
    finally:
        stop.set()
    assert res.ocr_pages == [1], res.error
    assert "meridian" in res.pages[0].words and "41250000" in res.pages[0].words
    boxes = redact.find(res.source_pdf, "Meridian", loose_pages={1})
    assert len(boxes) == 1
    b = boxes[0].clamp()
    doc = pdfium.PdfDocument(str(src))                    # the original page, drawn as people see it
    img = np.asarray(doc[0].render(scale=150 / 72).to_pil().convert("L"))
    doc.close()
    h, w = img.shape
    assert abs(w / h - 8.5 / 11) < 0.01
    ys, xs = np.nonzero(img[int(h * 0.40):int(h * 0.50), int(w * 0.45):int(w * 0.85)] < 128)
    ys, xs = ys + int(h * 0.40), xs + int(w * 0.45)
    assert len(xs) > 200
    inside = (xs >= b.x * w - 1) & (xs <= (b.x + b.w) * w + 1) & (ys >= b.y * h - 1) & (ys <= (b.y + b.h) * h + 1)
    assert inside.all(), f"{(~inside).sum()} of {len(xs)} dark pixels of the word are outside the box {b}"
    assert b.w < 0.25 and b.h < 0.05                      # and the box is about the word, not the page


@pytest.mark.skipif(convert.ocr_missing() is not None, reason="OCRmyPDF and Tesseract are not installed")
def test_real_ocr_reads_a_poor_scan(tmp_path, monkeypatch):
    """150 dpi, skewed, speckled and faded: still read well enough to be found."""
    rng = np.random.default_rng(3)
    im = Image.new("L", (1275, 1650), 255)
    d = ImageDraw.Draw(im)
    font = ImageFont.load_default(size=30)
    for k, line in enumerate(["Lease of the Elm Street depot", "Annual rent 186,500 payable quarterly",
                              "Term ends 30 June 2031 with one renewal", "Landlord Meridian Property Trust"]):
        d.text((150, 200 + 70 * k), line, font=font, fill=0)
    im = im.rotate(1.5, resample=Image.BILINEAR, fillcolor=255)
    a = 60 + np.asarray(im).astype(np.float32) * (200 - 60) / 255 + rng.normal(0, 12, (1650, 1275))
    im = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))
    pdf = pikepdf.Pdf.new()
    _image_page(pdf, im, (612, 792))
    pdf.save(tmp_path / "poor.pdf")
    spool, stop = _service(tmp_path, monkeypatch)
    try:
        res = textindex.read_version(tmp_path / "poor.pdf", lambda s, t: textindex.ocr_pdf(s, t, spool))
    finally:
        stop.set()
    assert res.ocr_pages == [1], res.error
    words = set(res.pages[0].words)
    assert {"meridian", "rent", "quarterly", "depot"} <= words and "186500" in words


# ------------------------------------------------------------------ snippets
def test_query_terms_and_snippets():
    assert search.terms('"net revenue" 2024 -draft OR ebitda') == ["net revenue", "2024", "ebitda"]
    assert search.segments("the \x02revenue\x03 grew") == [["the ", False], ["revenue", True], [" grew", False]]
    body = "Intro. " + "word " * 60 + "The purchase price is 41,250,000 payable at closing. " + "tail " * 60
    seg = search.snippet(body, "41,250")
    assert ["41,250", True] in seg and seg[0] == ["… ", False] and seg[-1] == [" …", False]
    assert sum(len(t) for t, _ in seg) < 260
    close = search.snippet("Total rcvenue for the year", "revenue", fuzzy=True)
    assert ["rcvenue", True] in close


# ------------------------------------------------------------------ leaks
def test_vote_finds_the_page_and_where_the_leak_sits_on_it():
    rng = np.random.default_rng(1)
    # a page of 300 words on a grid
    words = [f"w{k % 97}" for k in range(300)]
    boxes = []
    for k in range(300):
        boxes += [0.1 + 0.08 * (k % 10), 0.05 + 0.03 * (k // 10), 0.06, 0.012]
    aspect = 792 / 612
    # the leak: rows 10 to 17 at 1100 px per page width, shifted, 30 % of words not read, a little jitter
    s, ox, oy = 1100.0, -80.0, -400.0
    leak = []
    for k in range(100, 180):
        if rng.random() < 0.3:
            continue
        x, y, w, h = boxes[4 * k:4 * k + 4]
        cx, cy = (x + w / 2) * s + ox, (y + h / 2) * aspect * s + oy
        leak.append((words[k], cx + rng.normal(0, 1.5), cy + rng.normal(0, 1.5)))
    agree, matched, (scale, dx, dy) = textindex.vote_page(leak, words, boxes, aspect, rng)
    assert agree >= 40 and scale == pytest.approx(1 / s, rel=0.01)
    assert dx == pytest.approx(-ox / s, abs=0.003) and dy == pytest.approx(-oy / s, abs=0.003)
    # the same words scattered at random agree on far less
    shuffled = [(w, rng.uniform(0, 900), rng.uniform(0, 900)) for w, _, _ in leak]
    assert textindex.vote_page(shuffled, words, boxes, aspect, rng)[0] < 10


def test_word_normalisation_matches_numbers_however_they_are_written():
    assert textindex.norm_word("4,250,000.") == textindex.norm_word("4250000") == "4250000"
    assert textindex.norm_word("(12,345)") == "12345"
    assert textindex.norm_word("EBITDA,") == "ebitda"
    assert textindex.norm_word("ﬁnance") == "finance"
    assert textindex.clean_text("a\x02b\x03c ﬁ") == "a b c fi"
