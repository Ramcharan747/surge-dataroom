"""Page text for search, for redaction "find text" on scans, and for finding where a leaked picture came from.

Every version of every file is read once, page by page, in the worker (never in the API):

- A page whose PDF already carries real text keeps it. That is nearly every page: digital PDFs, and
  Word, Excel, PowerPoint, text and CSV through the PDF made from them.
- A page with no text, or with text that is clearly not the words on the page, is sent to OCR. The
  rules are in `needs_ocr()`: almost no characters on a page that has ink, mostly unreadable
  characters, or a page that is mostly a picture with little text on it.
- OCR runs in the document service (dataroom/convert.py: own user, no network), never here. The
  pages that need it are copied into a small PDF, ten at a time, and OCRmyPDF adds a text layer on
  Tesseract. The pages come back, go through the same checks as an upload, and replace their
  originals in a copy of the version: the "text source". The version itself is never changed, so
  what people see is drawn from the original exactly as before; the text source is only read for
  search, for redaction "find text" and for tracing.

What is kept per page (doc_chunk, migration 025):
  body     the page's text, for full-text search (tsvector) and trigram matching
  words    each word, normalised (lower case letters and digits only), in reading order
  boxes    x, y, w, h of each word as fractions of the page as shown (rotation and crop applied),
           from the top left: the units the viewer draws redaction boxes in
  aspect   shown height over shown width, so a box can be put in page-width units (y * aspect)
  source   'file' (the PDF's own text), 'ocr', or 'none' (a blank page)

`ocr_pdf()` is the one function that does OCR. Tests replace it with a double that adds a known text
layer, so nothing else here needs Tesseract.
"""
from __future__ import annotations

import re
import tempfile
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np
import pikepdf
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from . import convert, pipeline
from .redact import _to_view

BATCH = 10                     # pages per OCR job, so a long scan never holds the service for long
OCR_SECONDS_PER_PAGE = 45      # what the worker waits per page in a batch, on top of a minute for the queue
MAX_BODY = 200_000             # characters of one page kept for search (a page of 6 pt text is about 15,000)
MAX_WORDS = 20_000             # words with positions kept per page

# needs_ocr thresholds (see the function)
FEW_CHARS = 25                 # fewer letters and digits than this is "no text" (a Bates stamp alone is about 12)
INK = 0.0005                   # share of the page that is dark at 36 dpi; below it the page is blank (one line of type is above it)
GARBAGE = 0.3                  # share of unreadable characters above which the text is not the words on the page
PICTURE = 0.6                  # share of the page covered by pictures ...
PICTURE_CHARS = 200            # ... with fewer characters than this: a scan with a stamp or a header on it

_UNREADABLE = re.compile(r"[�￾￿-\x00-\x08\x0b\x0c\x0e-\x1f]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f￾￿]")
_NORM = re.compile(r"[^0-9a-z]+")


def norm_word(w: str) -> str:
    """A word as it is indexed and matched: lower case, letters and digits only ("4,250.00" -> "425000",
    "EBITDA," -> "ebitda"). Leak words read by OCR are normalised the same way before matching."""
    return _NORM.sub("", unicodedata.normalize("NFKD", w).encode("ascii", "ignore").decode().lower())


def clean_text(t: str) -> str:
    """Text as it is stored: ligatures and full-width forms folded (NFKC), control characters gone.
    The control characters \\x02 and \\x03 mark matches in snippets, so they must never be in the text."""
    t = _CONTROL.sub(" ", unicodedata.normalize("NFKC", t))
    return re.sub(r"[ \t ]+", " ", t.replace("\r\n", "\n").replace("\r", "\n")).strip()[:MAX_BODY]


@dataclass
class PageText:
    page: int
    body: str = ""
    words: list[str] = field(default_factory=list)
    boxes: list[float] = field(default_factory=list)       # 4 per word
    aspect: float = 1.0
    source: str = "file"                                   # file | ocr | none
    reason: str = ""                                       # why OCR was needed: no text | unreadable | picture
    ocr_missing: bool = False                              # needed OCR and did not get it


@dataclass
class Result:
    pages: list[PageText]
    source_pdf: Path | None          # the text source, when any page came from OCR
    ocr_pages: list[int]
    ocr_missing: list[int]
    error: str | None
    engine: str | None
    seconds: float


def page_words(page, tp) -> tuple[str, list[str], list[float]]:
    """The page's text, and each word with its box as fractions of the shown page."""
    crop, rot = page.get_cropbox(), page.get_rotation()
    n = tp.count_chars()
    text = tp.get_text_range() if n else ""
    aligned = len(text) == n                       # one UTF-16 unit per character; otherwise read them one by one
    words: list[str] = []
    boxes: list[float] = []
    cur: list[str] = []
    box: list[float] | None = None

    def flush():
        nonlocal cur, box
        if cur and box:
            w = norm_word("".join(cur))
            if w and len(words) < MAX_WORDS:
                x, y, bw, bh = _to_view(tuple(box), crop, rot)
                words.append(w)
                boxes.extend((round(x, 5), round(y, 5), round(bw, 5), round(bh, 5)))
        cur, box = [], None

    for i in range(n):
        ch = text[i] if aligned else tp.get_text_range(i, 1)
        if not ch or ch.isspace() or _UNREADABLE.match(ch) or not (ch.isalnum() or ch in "-.,/%$()'&:"):
            flush()
            continue
        l, b, r, t = tp.get_charbox(i, loose=True)
        if r <= l or t <= b:
            continue
        if box is not None and (l > box[2] + 0.6 * (t - b) or b > box[3] or t < box[1]):
            flush()                                # a gap or a new line without a space character
        cur.append(ch)
        box = [l, b, r, t] if box is None else [min(box[0], l), min(box[1], b), max(box[2], r), max(box[3], t)]
    flush()
    return (text if aligned else "".join(tp.get_text_range(i, 1) for i in range(n))), words, boxes


def shown_aspect(page) -> float:
    l, b, r, t = page.get_cropbox()
    w, h = r - l, t - b
    if page.get_rotation() % 180:
        w, h = h, w
    return round(h / w, 5) if w > 0 else 1.0


def needs_ocr(page, text: str) -> str:
    """Why a page should be read by OCR, or "" if its own text will do.

    no text     fewer than 25 letters and digits on a page that has ink on it (a scan; a scan with only
                a stamped page number counts too). A blank page is left alone.
    unreadable  more than 30 % of its characters are replacement or private-use characters: the font
                has no map back to letters, so the text is not the words on the page.
    picture     pictures cover more than 60 % of the page and it has fewer than 200 characters: a
                scan with a typed header or footer added on top."""
    chars = [c for c in text if not c.isspace()]
    good = sum(1 for c in chars if c.isalnum())
    bad = sum(1 for c in chars if _UNREADABLE.match(c))
    if chars and bad / len(chars) > GARBAGE:
        return "unreadable"
    if good < FEW_CHARS:
        return "no text" if ink(page) >= INK else ""
    if len(chars) < PICTURE_CHARS and picture_cover(page) >= PICTURE:
        return "picture"
    return ""


def ink(page) -> float:
    """Share of the page that is dark, drawn small (36 dpi)."""
    img = np.asarray(page.render(scale=0.5, grayscale=True).to_numpy())
    if img.ndim == 3:
        img = img[..., 0]
    return float((img < 200).mean()) if img.size else 0.0


def picture_cover(page) -> float:
    """Share of the page covered by pictures (their bounding boxes, capped at the page)."""
    pl, pb, pr, pt = page.get_cropbox()
    area = max(1.0, (pr - pl) * (pt - pb))
    mask = np.zeros((64, 64), bool)
    for obj in page.get_objects(filter=(pdfium_c.FPDF_PAGEOBJ_IMAGE,), max_depth=3):
        l, b, r, t = obj.get_bounds()
        x0, x1 = (np.clip([(l - pl) / (pr - pl), (r - pl) / (pr - pl)], 0, 1) * 64).astype(int)
        y0, y1 = (np.clip([(b - pb) / (pt - pb), (t - pb) / (pt - pb)], 0, 1) * 64).astype(int)
        mask[y0:y1, x0:x1] = True
    return float(mask.mean()) if area else 0.0


def read_pdf(pdf: Path, pages: list[int] | None = None, check: bool = True) -> list[PageText]:
    """Text, words and boxes of each page (1-based numbers; all pages when None). With `check`,
    each page also says whether it needs OCR."""
    out = []
    doc = pdfium.PdfDocument(str(pdf))
    try:
        for n in pages or range(1, len(doc) + 1):
            page = doc[n - 1]
            tp = page.get_textpage()
            try:
                raw, words, boxes = page_words(page, tp)
                p = PageText(n, clean_text(raw), words, boxes, shown_aspect(page))
                p.reason = needs_ocr(page, raw) if check else ""
                if not p.body:
                    p.source = "none"
                out.append(p)
            finally:
                tp.close()
                page.close()
    finally:
        doc.close()
    return out


# ------------------------------------------------------------------------------------- OCR
def ocr_pdf(src: Path, workdir: Path, spool: Path | None = None) -> Path:
    """Add a text layer to every page of `src` and return the new PDF. The only function that does
    OCR: it hands the file to the document service (convert.py, kind "ocr"), which runs OCRmyPDF on
    Tesseract with no network. Raises convert.ConvertError with a plain reason if it cannot."""
    with pikepdf.open(src) as p:
        n = len(p.pages)
    return convert._submit(src, "pdf", "ocr", "out.pdf", workdir / "ocr.pdf", spool, 60 + OCR_SECONDS_PER_PAGE * n, "")


OcrFn = Callable[[Path, Path], Path]


def shown_size(page) -> tuple[float, float]:
    l, b, r, t = (float(v) for v in page.cropbox)
    w, h = r - l, t - b
    if int(page.obj.get("/Rotate", 0)) % 180:
        w, h = h, w
    return w, h


def restore_crop(orig, got) -> None:
    """OCRmyPDF 15 returns a page that had a CropBox as its whole sheet (same MediaBox, same drawing,
    CropBox gone). Put the original CropBox back, so the page is shown as before; anything else that
    changed the size is refused by the caller."""
    def box(b):
        return [float(v) for v in b]
    def same(a, b):
        return all(abs(x - y) <= 1 for x, y in zip(box(a), box(b)))
    if same(orig.cropbox, orig.mediabox) or not same(got.cropbox, got.mediabox):
        return                                   # no crop to lose, or the OCR copy kept one
    if same(orig.mediabox, got.mediabox):
        got.obj.CropBox = pikepdf.Array(box(orig.cropbox))


def run_ocr(clean: Path, need: list[int], tmp: Path, ocr: OcrFn, renew: Callable[[], None]) -> tuple[Path, list[int], str | None]:
    """OCR the pages in `need`, ten at a time, and build the text source: a copy of `clean` with
    those pages replaced by their OCR'd copies. Returns (text source, pages done, error or None).
    A batch that fails leaves its pages as they were and the rest carry on."""
    done: list[int] = []
    error = None
    src = pikepdf.open(clean)
    keep = []                                    # OCR'd batches stay open until the text source is saved
    try:
        for k in range(0, len(need), BATCH):
            part = need[k:k + BATCH]
            batch = tmp / f"batch{k}.pdf"
            with pikepdf.new() as b:
                for n in part:
                    b.pages.append(src.pages[n - 1])
                b.save(batch)
            try:
                made = ocr(batch, tmp)
                checked = tmp / f"batch{k}.checked.pdf"
                pipeline.clean_pdf(made, checked)          # what comes back from the service is not trusted either
                got = pikepdf.open(checked)
                keep.append(got)
                if len(got.pages) != len(part):
                    raise ValueError("OCR returned a different number of pages")
                for j, n in enumerate(part):
                    restore_crop(src.pages[n - 1], got.pages[j])
                    a, b2 = shown_size(src.pages[n - 1]), shown_size(got.pages[j])
                    if abs(a[0] - b2[0]) > 1 or abs(a[1] - b2[1]) > 1:
                        raise ValueError(f"OCR changed the size of page {n}")
                for j, n in enumerate(part):
                    src.pages[n - 1] = got.pages[j]
                done += part
            except (convert.ConvertError, ValueError, pipeline.Blocked, pikepdf.PdfError) as e:
                error = str(e)[:300]
                if isinstance(e, convert.ConvertError) and ("not running" in str(e) or "not installed" in str(e)):
                    break                                  # nothing will work this time; the pages wait for a later run
            renew()
        out = tmp / "text-source.pdf"
        src.save(out)
        return out, done, error
    finally:
        src.close()
        for g in keep:
            g.close()


def read_version(clean: Path, ocr: OcrFn | None = None, renew: Callable[[], None] = lambda: None,
                 engine: str | None = None) -> Result:
    """Read every page of one version: its own text, and OCR for the pages that need it."""
    started = time.monotonic()
    pages = read_pdf(clean)
    need = [p.page for p in pages if p.reason]
    source, done, error = None, [], None
    if need and ocr is not None:
        tmp = Path(tempfile.mkdtemp(dir=clean.parent))
        source, done, error = run_ocr(clean, need, tmp, ocr, renew)
        if done:
            for o in read_pdf(source, done, check=False):
                p = pages[o.page - 1]
                if len(o.body) >= len(p.body):              # OCR read the whole page, stamps included
                    p.body, p.words, p.boxes, p.aspect = o.body, o.words, o.boxes, o.aspect
                    p.source = "ocr" if o.body else "none"
        else:
            source = None
    elif need:
        error = "OCR is not set up"
    missing = [n for n in need if n not in done]
    for n in missing:
        pages[n - 1].ocr_missing = True
    return Result(pages, source, done, missing, error, engine if done else None, time.monotonic() - started)


# ------------------------------------------------------------------------------------- leaks
# The words of a leaked picture are read in the document service (ocr.py, job "numbers"), never in
# the API; find_pages gets them as plain (text, x, y, w, h).
LEAK_AGREE = 4                 # words that must sit where the page has them before a page is worth tracing
TRACE_FILES = 2                # files traced in full per picture when the document is not picked (each takes seconds)


@dataclass
class Candidate:
    file_id: str
    version: int
    page: int
    name: str
    agree: int                   # distinct words that sit where the transform puts them
    matched: int                 # distinct words of the leak found on the page at all
    scale: float                 # page widths per leak pixel
    dx: float                    # where the leak's top left corner falls on the page, in page widths
    dy: float


def vote_page(leak: list[tuple[str, float, float]], words: list[str], boxes: list[float], aspect: float,
              rng: np.random.Generator, tol: float = 0.008) -> tuple[int, int, tuple[float, float, float] | None]:
    """How well a leak's words agree with one page. Like the sheet vote (sheet.vote): two matched words
    fix a scale and a position; the matched words that land within `tol` page widths of where that
    puts them are counted, each word once. Returns (agree, matched, (scale, dx, dy))."""
    at: dict[str, list[tuple[float, float]]] = {}
    for k, w in enumerate(words):
        x, y, bw, bh = boxes[4 * k:4 * k + 4]
        at.setdefault(w, []).append((x + bw / 2, (y + bh / 2) * aspect))     # page-width units, isotropic
    pairs = [(lx, ly, px, py, w) for w, lx, ly in leak for px, py in at.get(w, ())]
    matched = len({p[4] for p in pairs})
    if len(pairs) < 2:
        return matched, matched, None
    h = np.array([p[:4] for p in pairs], np.float64)
    names = [p[4] for p in pairs]
    best: tuple[int, tuple | None] = (1, None)
    tries = min(400, len(h) * (len(h) - 1))
    for _ in range(tries):
        i, j = rng.choice(len(h), 2, replace=False)
        dl, dp = np.hypot(*(h[i, :2] - h[j, :2])), np.hypot(*(h[i, 2:] - h[j, 2:]))
        if dl < 8 or dp < 0.01:
            continue
        s = dp / dl
        t = h[i, 2:] - s * h[i, :2]
        ok = np.abs(h[:, :2] * s + t - h[:, 2:]).max(1) < tol
        n = len({names[q] for q in np.nonzero(ok)[0]})
        if n > best[0]:
            A = np.zeros((2 * int(ok.sum()), 3))
            A[0::2, 0], A[0::2, 1], A[1::2, 0], A[1::2, 2] = h[ok, 0], 1, h[ok, 1], 1
            best = (n, tuple(float(v) for v in np.linalg.lstsq(A, h[ok, 2:].reshape(-1), rcond=None)[0]))
    return best[0], matched, best[1]


def find_pages(c, words_with_boxes: list[tuple[str, float, float, float, float]], room_id: str,
               limit: int = 10, consider: int = 40, seed: int = 0) -> list[Candidate]:
    """Which pages in a room a leaked picture most likely shows, best first.

    words_with_boxes  (text, x, y, w, h) of each word read from the leak, in the leak's own pixels
                      (Tesseract's TSV gives exactly this); the text is normalised here
    room_id           the room to look in; every file type, every current version

    Staff with Trace a leak in that room only (`oversight.trace`); anyone else gets PermissionError.
    It runs as the caller inside their transaction `c`, so row-level security on doc_chunk decides
    what is read, as for search. Pages are first ranked by how many distinct leak words they hold
    (rare words count more), then the best `consider` are voted on with positions. A candidate's
    transform maps leak pixels to page widths: page_x = scale * leak_x + dx, page_y = scale * leak_y + dy
    (page_y in page widths too; divide by the page's aspect for a fraction of its height)."""
    ok = c.execute("select is_staff() and can_in_room('oversight.trace', %s::uuid) as ok", (room_id,)).fetchone()
    if not (ok["ok"] if isinstance(ok, dict) else ok[0]):
        raise PermissionError("Your role cannot trace a leak")
    leak = [(norm_word(t), x + w / 2, y + h / 2) for t, x, y, w, h in words_with_boxes]
    leak = [(w, x, y) for w, x, y in leak if len(w) >= 2]
    vocab = sorted({w for w, _, _ in leak})
    if len(vocab) < 2:
        return []
    rows = c.execute("""
        with vis as materialized (
          select f.id, f.version, f.name from file f
          where f.room_id = %(room)s::uuid and f.status not in ('removed', 'blocked', 'checking'))
        select v.id::text as file_id, v.version, v.name, d.page, d.words, d.boxes, d.aspect
        from vis v join doc_chunk d on d.file_id = v.id and d.version = v.version and d.rendition_id is null
        where d.words && %(vocab)s::text[]""", {"room": room_id, "vocab": vocab}).fetchall()
    rows = [r if isinstance(r, dict) else dict(zip(("file_id", "version", "name", "page", "words", "boxes", "aspect"), r)) for r in rows]
    if not rows:
        return []
    # rarer words say more: weight each by how few pages hold it
    df: dict[str, int] = {}
    for r in rows:
        for w in set(r["words"]) & set(vocab):
            df[w] = df.get(w, 0) + 1
    def pre(r):
        return sum(1.0 / df[w] for w in set(r["words"]) & set(vocab))
    rows.sort(key=lambda r: -pre(r))
    rng = np.random.default_rng(seed)
    out = []
    for r in rows[:consider]:
        agree, matched, tr = vote_page(leak, r["words"], [float(v) for v in r["boxes"]], float(r["aspect"]), rng)
        if tr is None:
            continue
        out.append(Candidate(r["file_id"], r["version"], r["page"], r["name"], agree, matched, *tr))
    out.sort(key=lambda k: (-k.agree, -k.matched))
    return out[:limit]
