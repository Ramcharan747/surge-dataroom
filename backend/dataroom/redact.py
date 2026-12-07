"""Redaction: remove areas of pages for good, not cover them.

A redacted page is re-drawn as a picture with black boxes burned in, and the original page
(its text, fonts, images, links and annotations) is not copied into the new file at all.
Pages without boxes are copied unchanged, so they keep their text. The document outline and
metadata are dropped from a redacted file, because they can repeat redacted words.

Boxes are fractions of the page as it is shown (rotation applied): x, y from the top left,
w, h, all between 0 and 1. The viewer and the text search both use this form.
"""
from __future__ import annotations

import io
import functools
from dataclasses import dataclass
from pathlib import Path

import pikepdf
import pypdfium2 as pdfium
from PIL import ImageDraw

from .copies import _pdfium

DPI = 200            # redacted pages stay sharp enough to read small print and tables
PAD = 0.002          # a little margin round each box, so the edges of glyphs go too



def _doc(pdf: "Path | bytes") -> pdfium.PdfDocument:
    """A file on disk, or a file already in memory (warm.plain)."""
    return pdfium.PdfDocument(pdf if isinstance(pdf, (bytes, bytearray)) else str(pdf))


def _one_at_a_time(fn):
    """PDFium is not safe to call from two threads at once, and the API serves page images (copies.py)
    from other threads of the same process: share its lock. Two at once crashed a test instance with
    "double free or corruption" when the Redact panel read a page's text while pages were drawn."""
    @functools.wraps(fn)
    def run(*a, **k):
        with _pdfium:
            return fn(*a, **k)
    return run

@dataclass
class Box:
    page: int        # 1-based
    x: float
    y: float
    w: float
    h: float

    def clamp(self) -> "Box":
        x0, y0 = max(0.0, self.x - PAD), max(0.0, self.y - PAD)
        x1, y1 = min(1.0, self.x + self.w + PAD), min(1.0, self.y + self.h + PAD)
        return Box(self.page, x0, y0, max(0.0, x1 - x0), max(0.0, y1 - y0))


def _to_view(rect: tuple[float, float, float, float], crop: tuple[float, float, float, float], rotation: int) -> tuple[float, float, float, float]:
    """A rectangle in PDF page space (points, origin bottom left) to fractions of the shown page."""
    l, b, r, t = rect
    cl, cb, cr, ct = crop
    w, h = cr - cl, ct - cb
    # fractions in the unrotated page, origin top left
    x0, x1 = (l - cl) / w, (r - cl) / w
    y0, y1 = (ct - t) / h, (ct - b) / h
    for _ in range((rotation // 90) % 4):          # each quarter turn clockwise: (x, y) -> (1 - y, x)
        x0, y0, x1, y1 = 1 - y1, x0, 1 - y0, x1
    return x0, y0, x1 - x0, y1 - y0


def _loose_rects(tp, index: int, count: int) -> list[tuple[float, float, float, float]]:
    """The rectangles of a run of characters from their full font height, one per line.
    An OCR text layer's tight boxes sit below the tops of capitals and ascenders (measured: up to
    10 px at 300 dpi short of the ink), which a redaction must not leave showing."""
    lines: list[list[float]] = []
    for i in range(index, index + count):
        l, b, r, t = tp.get_charbox(i, loose=True)
        if r <= l or t <= b:
            continue
        cur = lines[-1] if lines else None
        if cur is not None and b < cur[3] and t > cur[1] and l >= cur[0] - (t - b):
            cur[0], cur[1], cur[2], cur[3] = min(cur[0], l), min(cur[1], b), max(cur[2], r), max(cur[3], t)
        else:
            lines.append([l, b, r, t])
    return [tuple(x) for x in lines]


@_one_at_a_time
def find(pdf: Path | bytes, text: str, max_hits: int = 2000, loose_pages: set[int] | frozenset = frozenset()) -> list[Box]:
    """Every place the text appears, as boxes. Case is ignored. A scanned page has no text to find until
    OCR has given it one; pass the OCR'd copy (textindex) and its OCR'd pages as `loose_pages`, whose
    boxes are then taken from the full font height so they cover the ink."""
    text = text.strip()
    if not text:
        return []
    out: list[Box] = []
    doc = _doc(pdf)
    try:
        for n in range(len(doc)):
            page = doc[n]
            tp = page.get_textpage()
            crop, rot = page.get_cropbox(), page.get_rotation()
            search = tp.search(text, match_case=False, match_whole_word=False)
            while (hit := search.get_next()) is not None:
                index, count = hit
                rects = (_loose_rects(tp, index, count) if n + 1 in loose_pages
                         else [tp.get_rect(k) for k in range(tp.count_rects(index, count))])
                for rect in rects:
                    x, y, w, h = _to_view(rect, crop, rot)
                    out.append(Box(n + 1, x, y, w, h))
                    if len(out) >= max_hits:
                        return out
            search.close()
            tp.close()
            page.close()
    finally:
        doc.close()
    return out


@_one_at_a_time
def text_layout(pdf: Path | bytes, page_no: int, max_chars: int = 50000, loose: bool = False) -> dict:
    """Every visible character on one page, in reading order, so the viewer can select text the way
    a text editor does. Spaces and line breaks are not listed; instead each character says whether a
    space came before it (`gap`) and which line it is on. Boxes are fractions of the shown page.
    Scanned pages have no characters until OCR has given them some: pass the OCR'd copy (textindex)
    with `loose`, so each box is the full font height and a selection covers the ink."""
    doc = _doc(pdf)
    try:
        if not 1 <= page_no <= len(doc):
            raise ValueError("No such page")
        return _layout(doc, page_no, max_chars, loose)
    finally:
        doc.close()


def text_layouts(pdf: bytes, pages, loose_pages: set[int] | frozenset = frozenset(), skip=lambda n: False, max_chars: int = 50000):
    """text_layout for several pages, opening the file once (a warm-up works out a whole document's).
    PDFium's lock is taken for each page, not for the whole run, so pages being drawn meanwhile wait at
    most one page. Yields (page number, layout); pages the file does not have, or `skip` says are done, are left out."""
    with _pdfium:
        doc = _doc(pdf)
    try:
        for n in pages:
            if skip(n):
                continue
            with _pdfium:
                if not 1 <= n <= len(doc):
                    break
                lay = _layout(doc, n, max_chars, n in loose_pages)
            yield n, lay
    finally:
        with _pdfium:
            doc.close()


def _layout(doc: pdfium.PdfDocument, page_no: int, max_chars: int, loose: bool) -> dict:
    """One page's layout, with the PDFium lock already held."""
    page = doc[page_no - 1]
    tp = page.get_textpage()
    crop, rot = page.get_cropbox(), page.get_rotation()
    text: list[str] = []
    boxes: list[list[float]] = []
    gap, line = True, 0
    prev: list[float] | None = None
    for i in range(min(tp.count_chars(), max_chars)):
        ch = tp.get_text_range(i, 1)
        if not ch or ch.isspace() or ch in "\x00\ufffe\ufeff":
            gap = True
            if ch in ("\n", "\r") and prev is not None:
                prev = None                   # a hard break: the next character starts a new line
                line += 1
            continue
        l, b, r, t = tp.get_charbox(i, loose=loose)
        if r <= l or t <= b:
            continue
        x, y, w, h = _to_view((l, b, r, t), crop, rot)
        if prev is not None and abs((y + h / 2) - (prev[1] + prev[3] / 2)) > max(h, prev[3]) * 0.6:
            line += 1                          # moved to another line without a break character
            gap = True
        boxes.append([round(x, 5), round(y, 5), round(w, 5), round(h, 5), line, 1 if gap else 0])
        text.append(ch[0])
        prev, gap = [x, y, w, h], False
    tp.close()
    page.close()
    return {"text": "".join(text), "chars": boxes}


@_one_at_a_time
def same_size(pdf: pikepdf.Pdf, picture: pikepdf.Page, original: pikepdf.Page) -> None:
    """Give the picture page exactly the original page's size. The picture's own size is its pixels
    over DPI, rounded, so it could come out a pixel larger when drawn; then every tile of the page
    moved and a copy carried to the new version had to mark the whole page again (copies.carry_copy).
    Only for a plain page (no rotation, no crop box): there the picture covers exactly the media box."""
    o = original.obj
    if int(o.get("/Rotate", 0)) % 360 or ("/CropBox" in o and list(o.CropBox) != list(o.MediaBox)):
        return
    images = list(picture.get_images(recursive=False).keys())   # only names this page can Do itself
    if len(images) != 1:
        return
    x0, y0, x1, y1 = (float(v) for v in original.mediabox)
    picture.obj.MediaBox = pikepdf.Array([x0, y0, x1, y1])
    picture.obj.Contents = pdf.make_stream(
        f"q {x1 - x0:.4f} 0 0 {y1 - y0:.4f} {x0:.4f} {y0:.4f} cm {images[0]} Do Q".encode())


def apply(src: Path, boxes: list[Box], dst: Path) -> list[int]:
    """Write a copy of src with the boxes removed. Returns the redacted page numbers."""
    by_page: dict[int, list[Box]] = {}
    for b in boxes:
        b = b.clamp()
        if b.w > 0 and b.h > 0:
            by_page.setdefault(b.page, []).append(b)
    with _pdfium:                             # other threads draw pages meanwhile (copies.py): every PDFium call takes the lock
        doc = pdfium.PdfDocument(str(src))
    pictures: list[pikepdf.Pdf] = []          # pages copied from another file must stay open until saving
    try:
        with pikepdf.open(src) as pdf:
            if any(p < 1 or p > len(pdf.pages) for p in by_page):
                raise ValueError("a box is on a page the document does not have")
            out = pikepdf.new()
            for n, page in enumerate(pdf.pages, 1):
                if n not in by_page:
                    out.pages.append(page)
                    continue
                with _pdfium:
                    pg = doc[n - 1]
                    img = pg.render(scale=DPI / 72).to_pil().convert("RGB")
                    pg.close()
                draw = ImageDraw.Draw(img)
                W, H = img.size
                for b in by_page[n]:
                    draw.rectangle([b.x * W, b.y * H, (b.x + b.w) * W, (b.y + b.h) * H], fill=(0, 0, 0))
                buf = io.BytesIO()
                img.save(buf, "PDF", resolution=DPI, quality=92)   # a page that is only this picture
                pictures.append(pikepdf.open(io.BytesIO(buf.getvalue())))
                same_size(pictures[-1], pictures[-1].pages[0], page)
                out.pages.append(pictures[-1].pages[0])
            out.save(dst, deterministic_id=True)      # same input, same bytes: a redaction is made again on demand (derive.py)
    finally:
        for p in pictures:
            p.close()
        with _pdfium:
            doc.close()
    return sorted(by_page)
