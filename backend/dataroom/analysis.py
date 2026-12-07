"""One-time document analysis (plan section 16, Package Y): each original is read once, and the result is
kept and reused by every reader.

An original never changes, so anything worked out from it is true for good. Each version's PDF is
analysed once by a worker (job kind `analyse`, dataroom/analysis_jobs.py), and kept:

- per document: a row in `analysis`, addressed by the sha256 of the PDF's bytes and ANALYSER. Two
  files or versions with the same bytes share it.
- per page: one encrypted record in the store, addressed by the page's drawing fingerprint
  (copies.page_prints) and ANALYSER (`analysis_record`). Two versions that share a page share its
  record, so a redaction of page 3 makes one new record, not forty.
- per font program: the font matcher's inputs (`analysis_font`), once per font, whichever file has it.
- `analysis_version` says which analysis each version uses.

What a page record holds (JSON, zlib, encrypted with the master key under its own storage key):

  v, hash        ANALYSER and the page's drawing fingerprint
  size           [width, height] in points, as shown (crop and rotation applied); rotation
  layout         redact.text_layout(pdf, n): {"text", "chars": [[x, y, w, h, line, gap], ...]}, tight boxes
  text           textindex.read_pdf(pdf, [n]) for that page: body, words, boxes, aspect, reason (needs_ocr), source
  redline        the page's part of redline._words: tokens [text, line on the page, [x0, y0, x1, y1]],
                 lines [[first, end]], seen (characters with boxes)
  blocks         paragraphs and single lines from the page's text objects (Phase 0 M4's block map, pdfedit.py's
                 rules), in reading order (XY cut): bbox in points and as fractions of the shown page, size,
                 font, pitch, lines with the operator index of each run (`tidx`) and their text
  regions        image and vector regions (fractions of the shown page), text objects, text inside form
                 XObjects and rotated runs (both left out of the block map)
  fonts          every font used on the page: key, name, embedded, flags, weight, italic angle, sizes, chars;
                 runs name fonts by their index here. The matcher's inputs are in analysis_font, by key.
  tables         ruled-table candidate (ruling lines), unruled candidate (aligned columns), flag, and
                 `structure`, null until a table model fills it (see "Heavy models" below)
  fp             content (copies.page_prints) and pixels (sha256 of the page drawn at copies.WIDTH)
  ocr            for pages textindex.needs_ocr sends to OCR: {"state": "waiting"} until the product's own OCR
                 (the `ocr` job's text source, file_text.ocr_*) has the page, then "done" with the loose
                 layout (redact.text_layout(source, n, loose=True)), the text, and the engine
  missing        parts not made yet (table_structure on flagged pages)

OCR is not run here: it is the product's OCR, done once by the `ocr` job, read from its text source.
When it arrives later (file_text.ocr_pages changes), migration 046 queues this analysis again, and only
the waiting pages are filled in.

Heavy models (Docling layout, TableFormer) are not installed (they need about 2.3 GB of disk and 1.2 GB
resident; Ram's call). The record is shaped for them: a page whose `tables.flag` is set lists
"table_structure" in `missing`; a later kind in one long-lived worker fills `tables.structure` for those
pages only and drops it from `missing`, under the same ANALYSER.

Readers (not switched over in this package; see docs/DECISIONS.md, "One-time document analysis"):
lookup() as the caller (staff of the room, or the worker), then layout(), page_text(), redline_doc(),
record(). Each gives the very shape today's reader computes, or None while there is no analysis.

    python -m dataroom.analysis backfill      queue every version not analysed under ANALYSER (low priority)
    python -m dataroom.analysis prune         delete results nothing points at any more
"""
from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import math
import os
import secrets
import sys
import tempfile
import threading
import time
import zlib
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np
import pypdfium2 as pdfium
import pypdfium2.raw as R

from . import redline, textindex
from .crypto import decrypt_bytes, encrypt_bytes
from .redact import _to_view

# Bump when what a record holds, or how any part of it is worked out, changes. A new number re-runs every
# version as a backfill (lowest priority, newest and most opened first); the old results stay readable
# until the new ones exist, and prune() deletes them once nothing points at them.
ANALYSER = 1

MAX_CHARS = 50000          # as redact.text_layout
MAX_REGIONS = 400          # image or vector regions kept per page (their count is always kept)
RENEW_EVERY = 20           # pages between lease renewals

# ------------------------------------------------------------------------------ the record, per page


def _layout(page, tp, loose: bool, max_chars: int = MAX_CHARS) -> dict:
    """redact._layout on an already open page and text page (the same code, so the same answer)."""
    crop, rot = page.get_cropbox(), page.get_rotation()
    text: list[str] = []
    boxes: list[list[float]] = []
    gap, line = True, 0
    prev: list[float] | None = None
    for i in range(min(tp.count_chars(), max_chars)):
        ch = tp.get_text_range(i, 1)
        if not ch or ch.isspace() or ch in "\x00￾﻿":
            gap = True
            if ch in ("\n", "\r") and prev is not None:
                prev = None
                line += 1
            continue
        l, b, r, t = tp.get_charbox(i, loose=loose)
        if r <= l or t <= b:
            continue
        x, y, w, h = _to_view((l, b, r, t), crop, rot)
        if prev is not None and abs((y + h / 2) - (prev[1] + prev[3] / 2)) > max(h, prev[3]) * 0.6:
            line += 1
            gap = True
        boxes.append([round(x, 5), round(y, 5), round(w, 5), round(h, 5), line, 1 if gap else 0])
        text.append(ch[0])
        prev, gap = [x, y, w, h], False
    return {"text": "".join(text), "chars": boxes}


def _text(page, tp, check: bool = True) -> dict:
    """textindex.read_pdf's PageText for one open page, as a dict."""
    raw, words, boxes = textindex.page_words(page, tp)
    body = textindex.clean_text(raw)
    return {"body": body, "words": words, "boxes": boxes, "aspect": textindex.shown_aspect(page),
            "reason": textindex.needs_ocr(page, raw) if check else "", "source": "file" if body else "none"}


def _redline(page, tp) -> dict:
    """The page's part of redline._words (the same loop), with lines numbered from 0 on this page."""
    crop, rot = page.get_cropbox(), page.get_rotation()
    toks: list[list] = []
    lines: list[list[int]] = []
    word: list[tuple[str, tuple]] = []
    line_start, seen, prev = 0, 0, None

    def flush():
        nonlocal word
        if word:
            raw = "".join(c for c, _ in word)
            for m in redline.TOKEN.finditer(raw):
                bs = [b for _, b in word[m.start():m.end()]]
                toks.append([redline._norm(raw[m.start():m.end()]), len(lines),
                             [round(min(b[0] for b in bs), 6), round(min(b[1] for b in bs), 6),
                              round(max(b[2] for b in bs), 6), round(max(b[3] for b in bs), 6)]])
            word = []

    def new_line():
        nonlocal line_start
        flush()
        if len(toks) > line_start:
            lines.append([line_start, len(toks)])
        line_start = len(toks)

    for i in range(tp.count_chars()):
        u = R.FPDFText_GetUnicode(tp.raw, i)
        ch = chr(u) if 0 < u < 0x110000 else ""
        if ch in ("\r", "\n"):
            new_line()
            prev = None
            continue
        if not ch or ch.isspace() or u in (0xFFFE, 0xFEFF):
            flush()
            continue
        if u in (0x02, 0xAD):
            ch = "­"
        l, b, r, t = tp.get_charbox(i, loose=True)
        if r <= l or t <= b:
            continue
        x, y, w, h = _to_view((l, b, r, t), crop, rot)
        if prev is not None and abs((y + h / 2) - (prev[1] + prev[3] / 2)) > max(h, prev[3]) * 0.6:
            new_line()
        seen += 1
        word.append((ch, (x, y, x + w, y + h)))
        prev = (x, y, w, h)
    new_line()
    return {"toks": toks, "lines": lines, "seen": seen}


# ---- block map (Phase 0 M4, spike/m4/pdfblocks.py, made product code) ---------------------------------
SHORT = 0.75          # a line narrower than this share of the column's widest line ends its paragraph
GAP_EM = 1.6          # a horizontal gap wider than this many font sizes ends a line (next column or cell)


@dataclass
class _Run:
    tidx: int
    l: float
    b: float
    r: float
    t: float
    font: int           # index into the page's font list
    size: float
    matrix: tuple
    text: str
    mode: int

    @property
    def rotated(self) -> bool:
        a, b, c, d = self.matrix[:4]
        return abs(b) > 1e-3 or abs(c) > 1e-3 or a < 0 or d < 0

    @property
    def baseline(self) -> float:
        return self.matrix[5]


@dataclass
class _Line:
    runs: list

    @property
    def l(self): return min(r.l for r in self.runs)
    @property
    def r(self): return max(r.r for r in self.runs)
    @property
    def b(self): return min(r.b for r in self.runs)
    @property
    def t(self): return max(r.t for r in self.runs)

    @property
    def baseline(self):
        return Counter(round(r.baseline, 1) for r in self.runs).most_common(1)[0][0]

    @property
    def key(self):
        c = Counter()
        for r in self.runs:
            c[(r.font, round(r.size, 1))] += len(r.text.strip())
        return c.most_common(1)[0][0]

    @property
    def size(self): return self.key[1]

    @property
    def text(self) -> str:
        out, prev = "", None
        for r in self.runs:
            if prev is not None and r.l - prev.r > 0.15 * r.size and not out.endswith(" ") and not r.text.startswith(" "):
                out += " "
            out += r.text
            prev = r
        return out


@dataclass
class _Block:
    lines: list = field(default_factory=list)

    @property
    def runs(self): return [r for ln in self.lines for r in ln.runs]

    @property
    def bbox(self):
        rs = self.runs
        return (min(r.l for r in rs), min(r.b for r in rs), max(r.r for r in rs), max(r.t for r in rs))

    @property
    def pitch(self):
        if len(self.lines) < 2:
            return None
        return (self.lines[0].baseline - self.lines[-1].baseline) / (len(self.lines) - 1)


def _font_name(fh) -> str:
    n = R.FPDFFont_GetBaseFontName(fh, None, 0)
    if n <= 0:
        return ""
    buf = ctypes.create_string_buffer(n)
    R.FPDFFont_GetBaseFontName(fh, buf, n)
    return buf.value.decode("utf-8", "replace")


def _obj_text(obj, tp) -> str:
    n = R.FPDFTextObj_GetText(obj, tp, None, 0)
    if n <= 2:
        return ""
    buf = (ctypes.c_ushort * (n // 2))()
    R.FPDFTextObj_GetText(obj, tp, buf, n)
    return bytes(buf).decode("utf-16-le", "replace").rstrip("\x00")


def _bounds(obj):
    l, b, r, t = (ctypes.c_float() for _ in range(4))
    R.FPDFPageObj_GetBounds(obj, l, b, r, t)
    return l.value, b.value, r.value, t.value


def _form_text(obj, depth=0) -> int:
    n = 0
    for i in range(R.FPDFFormObj_CountObjects(obj)):
        o = R.FPDFFormObj_GetObject(obj, i)
        t = R.FPDFPageObj_GetType(o)
        if t == R.FPDF_PAGEOBJ_TEXT:
            n += 1
        elif t == R.FPDF_PAGEOBJ_FORM and depth < 6:
            n += _form_text(o, depth + 1)
    return n


def _font_data(fh) -> bytes:
    n = ctypes.c_size_t()
    if not R.FPDFFont_GetFontData(fh, None, 0, n) or n.value == 0:
        return b""
    buf = (ctypes.c_uint8 * n.value)()
    if not R.FPDFFont_GetFontData(fh, buf, n.value, n):
        return b""
    return bytes(buf)[:n.value]


def font_key(name: str, embedded: bool, data: bytes) -> str:
    """A font's address: its program's bytes when embedded (the same subset in two files is one font),
    else its name (the viewer draws a stand-in, so only the name says anything)."""
    h = hashlib.sha256(b"E\x00" + data) if embedded and data else hashlib.sha256(b"N\x00" + name.encode())
    return h.hexdigest()[:32]


def _lines(runs: list) -> list:
    upright = [r for r in runs if not r.rotated and r.text.strip()]
    upright.sort(key=lambda r: (-round(r.baseline / max(r.size * 0.25, 0.5)), r.l))
    rows: list[list] = []
    for r in upright:
        for row in rows:
            if abs(row[0].baseline - r.baseline) < 0.25 * max(r.size, row[0].size):
                row.append(r)
                break
        else:
            rows.append([r])
    out = []
    for row in rows:
        row.sort(key=lambda r: r.l)
        cur = [row[0]]
        for r in row[1:]:
            if r.l - cur[-1].r > GAP_EM * max(r.size, cur[-1].size):
                out.append(_Line(cur))
                cur = [r]
            else:
                cur.append(r)
        out.append(_Line(cur))
    return out


def _fits(blk: _Block, ln: _Line) -> bool:
    last = blk.lines[-1]
    if ln.key != last.key:
        return False
    if abs(ln.l - last.l) > 0.15 * ln.size and not (len(blk.lines) == 1 and abs(ln.l - last.l) < 3 * ln.size):
        return False
    dy = last.baseline - ln.baseline
    if not 0 < dy < 1.6 * ln.size:
        return False
    return len(blk.lines) < 2 or abs(dy - blk.pitch) < 0.05 * ln.size + 0.3


def _blocks(lines: list) -> list:
    lines = sorted(lines, key=lambda ln: (-ln.baseline, ln.l))
    full: dict[tuple, float] = {}
    for ln in lines:
        k = (round(ln.l), ln.key)
        full[k] = max(full.get(k, 0), ln.r - ln.l)
    open_: list[_Block] = []
    done: list[_Block] = []
    for ln in lines:
        target = None
        for blk in open_:
            if _fits(blk, ln):
                prev = blk.lines[-1]
                widest = max(full.get((round(prev.l), prev.key), 0), *(x.r - x.l for x in blk.lines))
                if prev.r - prev.l < SHORT * widest:
                    continue
                target = blk
                break
        if target:
            target.lines.append(ln)
        else:
            nb = _Block([ln])
            open_.append(nb)
            done.append(nb)
        open_ = [b for b in open_ if b.lines[-1].baseline - ln.baseline < 3 * ln.size]
    return done


def reading_order(boxes: list[tuple[float, float, float, float]]) -> list[int]:
    """Indexes of boxes (l, b, r, t in points, y up) in reading order, by recursive XY cut: split at the
    widest horizontal gap that runs across all of them (top part first), else at the widest vertical gap
    (left part first), else top to bottom, left to right."""
    def cut(ix: list[int]) -> list[int]:
        if len(ix) <= 1:
            return ix
        for axis in ("y", "x"):
            if axis == "y":
                spans = sorted(((boxes[i][1], boxes[i][3]) for i in ix), key=lambda s: -s[1])
                edge, best = spans[0][0], None
                for lo, hi in spans[1:]:
                    if hi < edge and (best is None or edge - hi > best[0]):
                        best = (edge - hi, (hi + edge) / 2)
                    edge = min(edge, lo)
                if best:
                    at = best[1]
                    top = [i for i in ix if boxes[i][1] >= at]
                    return cut(top) + cut([i for i in ix if boxes[i][1] < at])
            else:
                spans = sorted((boxes[i][0], boxes[i][2]) for i in ix)
                edge, best = spans[0][1], None
                for lo, hi in spans[1:]:
                    if lo > edge and (best is None or lo - edge > best[0]):
                        best = (lo - edge, (lo + edge) / 2)
                    edge = max(edge, hi)
                if best:
                    at = best[1]
                    left = [i for i in ix if boxes[i][2] <= at]
                    return cut(left) + cut([i for i in ix if boxes[i][2] > at])
        return sorted(ix, key=lambda i: (-round(boxes[i][3], 1), boxes[i][0]))
    return cut(list(range(len(boxes))))


# ---- fonts: the M4 matcher's inputs (spike/m4/pdffonts.py) --------------------------------------------
FP_CHARS = ("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
            ".,:;!?-()&%$/'\"@#*+=")
_G, _D = 64, 16        # raster of the em box, and the descriptor grid


def _raster(contours: list, upem: float) -> np.ndarray:
    from PIL import Image, ImageDraw
    s = _G / (1.25 * upem)
    acc = np.zeros((_G, _G), dtype=bool)
    for cnt in contours:
        if len(cnt) < 3:
            continue
        img = Image.new("1", (_G, _G), 0)
        ImageDraw.Draw(img).polygon([(x * s, _G - (y + 0.25 * upem) * s) for x, y in cnt], fill=1)
        acc ^= np.asarray(img, dtype=bool)
    a = acc.astype(np.float32).reshape(_D, _G // _D, _D, _G // _D).mean(axis=(1, 3))
    cols = a.sum(axis=0)
    if cols.sum():
        cx = (cols * np.arange(_D)).sum() / cols.sum()
        a = np.roll(a, int(round(_D / 2 - 0.5 - cx)), axis=1)
    return a


def font_fingerprint(fh) -> dict:
    """For each character of FP_CHARS the embedded font draws: its advance width per 1000 em and its
    outline at 64 px reduced to 16 x 16 (as levels 0 to 16, which is exactly what the M4 matcher's float
    grid holds). Through PDFium, so the PDF side and the library side share one rasteriser."""
    chars, widths, shapes = [], [], []
    for ch in FP_CHARS:
        w = ctypes.c_float()
        if not R.FPDFFont_GetGlyphWidth(fh, ord(ch), ctypes.c_float(1000.0), w):
            continue
        path = R.FPDFFont_GetGlyphPath(fh, ord(ch), ctypes.c_float(1000.0))
        if not path:
            continue
        contours, cur, pend = [], [], []
        for k in range(R.FPDFGlyphPath_CountGlyphSegments(path)):
            seg = R.FPDFGlyphPath_GetGlyphPathSegment(path, k)
            x, y = ctypes.c_float(), ctypes.c_float()
            R.FPDFPathSegment_GetPoint(seg, x, y)
            t = R.FPDFPathSegment_GetType(seg)
            p = (x.value, y.value)
            if t == R.FPDF_SEGMENT_MOVETO:
                if cur:
                    contours.append(cur)
                cur = [p]
            elif t == R.FPDF_SEGMENT_BEZIERTO:
                pend.append(p)
                if len(pend) == 3:
                    p0 = cur[-1] if cur else p
                    for j in range(1, 7):
                        tt = j / 6
                        q = [p0, *pend]
                        while len(q) > 1:
                            q = [((1 - tt) * a[0] + tt * b[0], (1 - tt) * a[1] + tt * b[1]) for a, b in zip(q, q[1:])]
                        cur.append(q[0])
                    pend = []
            else:
                cur.append(p)
            if R.FPDFPathSegment_GetClose(seg) and cur:
                contours.append(cur)
                cur = []
        if cur:
            contours.append(cur)
        if not contours:
            continue
        chars.append(ch)
        widths.append(round(float(w.value), 2))
        shapes.append(np.rint(_raster(contours, 1.0) * 16).astype(np.uint8))
    return {"chars": "".join(chars), "widths": widths,
            "shapes": base64.b64encode(np.stack(shapes).tobytes() if shapes else b"").decode(), "grid": _D}


def shapes_of(fp: dict) -> np.ndarray:
    """The fingerprint's shapes as the M4 matcher takes them: float32 [len(chars), 16, 16], 0 to 1."""
    raw = np.frombuffer(base64.b64decode(fp["shapes"]), np.uint8)
    return raw.reshape(len(fp["chars"]), fp["grid"], fp["grid"]).astype(np.float32) / 16


# ---- regions, tables, fingerprints ------------------------------------------------------------------
def _view(rect, crop, rot) -> list[float]:
    return [round(v, 4) for v in _to_view(rect, crop, rot)]


def _rules(o, h: list, v: list, most: int = 2000) -> None:
    """The straight horizontal and vertical segments of a path (a rectangle's four sides, each line of a
    grid drawn as one path), in page space. A path with any curve is a drawing, not rules."""
    n = R.FPDFPath_CountSegments(o)
    if n <= 1 or n > most:
        return
    m = R.FS_MATRIX()
    R.FPDFPageObj_GetMatrix(o, m)
    pts, segs = [], []
    start = None
    for k in range(n):
        seg = R.FPDFPath_GetPathSegment(o, k)
        x, y = ctypes.c_float(), ctypes.c_float()
        R.FPDFPathSegment_GetPoint(seg, x, y)
        p = (m.a * x.value + m.c * y.value + m.e, m.b * x.value + m.d * y.value + m.f)
        t = R.FPDFPathSegment_GetType(seg)
        if t == R.FPDF_SEGMENT_BEZIERTO:
            return
        if t == R.FPDF_SEGMENT_MOVETO:
            start = p
        elif pts:
            segs.append((pts[-1], p))
        pts.append(p)
        if R.FPDFPathSegment_GetClose(seg) and start is not None and start != p:
            segs.append((p, start))
    for (x0, y0), (x1, y1) in segs:
        if abs(y1 - y0) < 0.5 and abs(x1 - x0) > 10:
            h.append((min(x0, x1), max(x0, x1), y0))
        elif abs(x1 - x0) < 0.5 and abs(y1 - y0) > 10:
            v.append((min(y0, y1), max(y0, y1), x0))


def _clusters(vals) -> list[float]:
    """Values within 2 pt of each other taken as one (a cell's fill edge and its rule a hair apart)."""
    out: list[float] = []
    for v in sorted(vals):
        if not out or v - out[-1] > 2:
            out.append(v)
    return out


def _ruled(h: list, v: list) -> dict | None:
    """A grid of rules: horizontal and vertical rules (or the edges of cell rectangles) that cross at three
    or more places across and down. Rules that never cross (a statement's underlines, a header bar, a box
    round a paragraph) are not a grid."""
    if not h or not v:
        return None
    H = np.array(h[:3000], np.float32)
    V = np.array(v[:3000], np.float32)
    tol = 2.0
    hit = ((V[None, :, 2] >= H[:, None, 0] - tol) & (V[None, :, 2] <= H[:, None, 1] + tol)
           & (H[:, None, 2] >= V[None, :, 0] - tol) & (H[:, None, 2] <= V[None, :, 1] + tol))
    hi, vi = np.nonzero(hit)
    if len(hi) < 9:
        return None
    ys, xs = _clusters(H[hi, 2].tolist()), _clusters(V[vi, 2].tolist())
    if len(ys) >= 3 and len(xs) >= 3:
        return {"rows": len(ys) - 1, "cols": len(xs) - 1, "ys": [round(y, 1) for y in ys[:200]], "xs": [round(x, 1) for x in xs[:200]]}
    return None


def _unruled(lines: list) -> dict | None:
    """Rows of three or more cells (a line cut at wide gaps) whose cells start or end at the same places:
    a table drawn without lines. Flags the page for a table model; it does not read the table."""
    rows: dict[float, list] = {}
    for ln in lines:
        rows.setdefault(round(ln.baseline, 0), []).append(ln)
    multi = [sorted(r, key=lambda x: x.l) for r in rows.values() if len(r) >= 3]
    if len(multi) < 3:
        return None
    edges = Counter()
    for r in multi:
        for e in {round(c.l / 3) for c in r} | {-1 - round(c.r / 3) for c in r}:
            edges[e] += 1
    cols = sum(1 for n in edges.values() if n >= 3)
    return {"rows": len(multi), "cols": cols} if cols >= 3 else None


def _pixels(page) -> str:
    w = page.get_size()[0]
    a = np.asarray(page.render(scale=_width() / w).to_pil().convert("RGB"))
    return hashlib.sha256(a.tobytes()).hexdigest()


def _width() -> int:
    from .copies import WIDTH
    return WIDTH


def analyse_page(doc, n: int, page_hash: str, fonts_out: dict, need_font: Callable[[str], bool]) -> dict:
    """The record of page n (1-based) of an open PDFium document. New fonts' matcher inputs go into
    fonts_out (key -> fingerprint) when need_font(key) says nobody has them yet."""
    page = doc[n - 1]
    tp = page.get_textpage()
    try:
        crop, rot = page.get_cropbox(), page.get_rotation()
        cw, ch = crop[2] - crop[0], crop[3] - crop[1]
        rec: dict = {"v": ANALYSER, "hash": page_hash, "size": [round(ch, 2), round(cw, 2)] if rot % 180 else [round(cw, 2), round(ch, 2)],
                     "rotation": rot}
        rec["layout"] = _layout(page, tp, loose=False)
        rec["text"] = _text(page, tp)
        rec["redline"] = _redline(page, tp)

        # page objects: text runs, images, paths
        runs: list[_Run] = []
        fonts: list[dict] = []
        font_ix: dict[int, int] = {}
        images, paths, h_rules, v_rules = [], [], [], []
        n_images = n_paths = in_forms = 0
        tidx = 0
        for i in range(R.FPDFPage_CountObjects(page.raw)):
            o = R.FPDFPage_GetObject(page.raw, i)
            t = R.FPDFPageObj_GetType(o)
            if t == R.FPDF_PAGEOBJ_FORM:
                in_forms += _form_text(o)
                for j in range(R.FPDFFormObj_CountObjects(o)):          # pictures and drawings inside it still count as regions
                    s = R.FPDFFormObj_GetObject(o, j)
                    st = R.FPDFPageObj_GetType(s)
                    if st == R.FPDF_PAGEOBJ_IMAGE:
                        n_images += 1
                        len(images) < MAX_REGIONS and images.append(_view(_bounds(s), crop, rot))
                    elif st == R.FPDF_PAGEOBJ_PATH:
                        n_paths += 1
                        len(paths) < MAX_REGIONS and paths.append(_view(_bounds(s), crop, rot))
                continue
            if t == R.FPDF_PAGEOBJ_IMAGE:
                n_images += 1
                len(images) < MAX_REGIONS and images.append(_view(_bounds(o), crop, rot))
                continue
            if t == R.FPDF_PAGEOBJ_PATH:
                n_paths += 1
                l, b, r, tt = _bounds(o)
                len(paths) < MAX_REGIONS and paths.append(_view((l, b, r, tt), crop, rot))
                if (tt - b) < 2 and (r - l) > 10:            # a hairline drawn as a thin filled box
                    h_rules.append((l, r, (b + tt) / 2))
                elif (r - l) < 2 and (tt - b) > 10:
                    v_rules.append((b, tt, (l + r) / 2))
                else:
                    _rules(o, h_rules, v_rules)
                continue
            if t != R.FPDF_PAGEOBJ_TEXT:
                continue
            fh = R.FPDFTextObj_GetFont(o)
            addr = ctypes.cast(fh, ctypes.c_void_p).value or 0
            if addr not in font_ix:
                name = _font_name(fh)
                embedded = bool(R.FPDFFont_GetIsEmbedded(fh))
                key = font_key(name, embedded, _font_data(fh) if embedded else b"")
                angle = ctypes.c_int()
                R.FPDFFont_GetItalicAngle(fh, angle)
                font_ix[addr] = len(fonts)
                fonts.append({"key": key, "name": name, "embedded": embedded, "flags": int(R.FPDFFont_GetFlags(fh)),
                              "weight": int(R.FPDFFont_GetWeight(fh)), "italic": int(angle.value), "sizes": [], "chars": 0})
                if embedded and key not in fonts_out and need_font(key):
                    fonts_out[key] = {"name": name, **font_fingerprint(fh)}
            fs = ctypes.c_float()
            R.FPDFTextObj_GetFontSize(o, fs)
            m = R.FS_MATRIX()
            R.FPDFPageObj_GetMatrix(o, m)
            mx = (m.a, m.b, m.c, m.d, m.e, m.f)
            l, b, r, tt = _bounds(o)
            txt = _obj_text(o, tp.raw)
            f = fonts[font_ix[addr]]
            size = fs.value * (math.hypot(mx[2], mx[3]) or 1.0)
            if round(size, 1) not in f["sizes"]:
                f["sizes"].append(round(size, 1))
            f["chars"] += len(txt.strip())
            runs.append(_Run(tidx, l, b, r, tt, font_ix[addr], size, mx, txt, int(R.FPDFTextObj_GetTextRenderMode(o))))
            tidx += 1
        for f in fonts:
            f["sizes"].sort()
        rec["fonts"] = fonts

        lines = _lines(runs)
        blocks = _blocks(lines)
        order = reading_order([b.bbox for b in blocks])
        out = []
        for k in order:
            blk = blocks[k]
            l, b, r, tt = blk.bbox
            key = blk.lines[0].key
            out.append({"bbox": [round(l, 2), round(b, 2), round(r, 2), round(tt, 2)], "view": _view((l, b, r, tt), crop, rot),
                        "font": key[0], "size": key[1], "pitch": round(blk.pitch, 2) if blk.pitch else None,
                        "lines": [{"runs": [x.tidx for x in ln.runs], "baseline": round(ln.baseline, 2),
                                   "l": round(ln.l, 2), "r": round(ln.r, 2), "text": ln.text} for ln in blk.lines]})
        rec["blocks"] = out
        rec["regions"] = {"image": images, "path": paths, "images": n_images, "paths": n_paths, "text_objects": tidx,
                          "text_in_forms": in_forms, "rotated_runs": sum(1 for r in runs if r.rotated and r.text.strip())}
        ruled, unruled = _ruled(h_rules, v_rules), _unruled(lines)
        flag = bool(ruled or unruled)
        rec["tables"] = {"ruled": ruled, "unruled": unruled, "flag": flag, "structure": None}
        rec["fp"] = {"content": page_hash, "pixels": _pixels(page)}
        rec["ocr"] = {"state": "waiting"} if rec["text"]["reason"] else None
        rec["missing"] = ["table_structure"] if flag else []
        return rec
    finally:
        tp.close()
        page.close()


def ocr_part(src_doc, n: int, engine: str | None) -> dict:
    """What the product's OCR read on page n, from its text source (textindex.run_ocr's copy of the version
    with OCR'd pages swapped in): the loose layout redact.text_layout(source, n, loose=True) gives, and the
    text textindex.read_pdf(source, [n], check=False) gives."""
    page = src_doc[n - 1]
    tp = page.get_textpage()
    try:
        return {"state": "done", "engine": engine, "layout": _layout(page, tp, loose=True), "text": _text(page, tp, check=False)}
    finally:
        tp.close()
        page.close()


def doc_prints(pdf: bytes) -> list[str]:
    """Each page's drawing fingerprint (copies.page_prints). A file pikepdf cannot parse (PDFium may still
    open it) gets fingerprints of its own bytes and page number, so its pages are never shared."""
    from .copies import page_prints
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "a.pdf"
        p.write_bytes(pdf)
        try:
            return page_prints(p)
        except Exception:  # noqa: BLE001 - only sharing is lost
            n = len(pdfium.PdfDocument(pdf))
            d = hashlib.sha256(pdf).hexdigest()
            return [hashlib.sha256(f"{d}:{k}".encode()).hexdigest() for k in range(1, n + 1)]


def analyse_pdf(pdf: bytes, pages: list[int] | None = None, prints: list[str] | None = None, ocr_source: bytes | None = None,
                ocr_pages=frozenset(), engine: str | None = None, need_font: Callable[[str], bool] = lambda k: True,
                renew: Callable[[], None] = lambda: None) -> tuple[dict[int, dict], dict[str, dict]]:
    """Records of the given pages (all when None), and the matcher inputs of fonts nobody has yet.
    Pages in ocr_pages take their OCR part from ocr_source."""
    from .copies import _pdfium
    prints = prints if prints is not None else doc_prints(pdf)
    recs: dict[int, dict] = {}
    fonts: dict[str, dict] = {}
    with _pdfium:                         # PDFium is not safe from two threads at once (copies.py)
        doc = pdfium.PdfDocument(pdf)
        src = pdfium.PdfDocument(ocr_source) if ocr_source is not None and ocr_pages else None
        try:
            for k, n in enumerate(pages or range(1, len(doc) + 1)):
                rec = analyse_page(doc, n, prints[n - 1], fonts, need_font)
                if rec["ocr"] is not None and src is not None and n in ocr_pages and n <= len(src):
                    rec["ocr"] = ocr_part(src, n, engine)
                recs[n] = rec
                if k % RENEW_EVERY == RENEW_EVERY - 1:
                    renew()
        finally:
            if src is not None:
                src.close()
            doc.close()
    return recs, fonts


def pack(rec: dict) -> bytes:
    return zlib.compress(json.dumps(rec, separators=(",", ":"), ensure_ascii=False).encode(), 6)


def unpack(data: bytes) -> dict:
    return json.loads(zlib.decompress(data))


# ------------------------------------------------------------------------------- readers
@dataclass
class Found:
    """The analysis a version uses: the newest analyser with a ready result (old results stay readable
    until a newer one exists). pages: page -> (storage key, wrapped key, aad, ocr state)."""
    analysis_id: int
    analyser: int
    pages: dict


def _tuples(cur) -> list[tuple]:
    return [tuple(r.values()) if isinstance(r, dict) else tuple(r) for r in cur.fetchall()]


def lookup(c, file_id: str, version: int) -> Found | None:
    """As the caller, in their transaction: staff who work in the file's room, or the worker. Anyone else,
    and a version not analysed yet, get None (the reader then works it out itself, as today)."""
    rows = _tuples(c.execute("""select analysis_id, analyser, page, storage_key, wrapped_key, aad, ocr
                                from analysis_of(%s::uuid, %s)""", (file_id, version)))
    if not rows:
        return None
    return Found(rows[0][0], rows[0][1], {r[2]: (r[3], bytes(r[4]), r[5], r[6]) for r in rows})


class _Records:
    """Decrypted records by storage key. A key is never written twice (a rewrite gets a new key), so an
    entry can never stand for other bytes."""

    def __init__(self, cap: int = 256):
        self.cap, self.items, self.lock = cap, OrderedDict(), threading.Lock()

    def get(self, key: str, make: Callable[[], dict]) -> dict:
        with self.lock:
            if key in self.items:
                self.items.move_to_end(key)
                return self.items[key]
        value = make()
        with self.lock:
            self.items[key] = value
            while len(self.items) > self.cap:
                self.items.popitem(last=False)
        return value


_records = _Records()


def record(store, master, found: Found | None, n: int) -> dict | None:
    """Page n's whole record, or None (no analysis, or no such page)."""
    if found is None or n not in found.pages:
        return None
    key, wrapped, aad, _ = found.pages[n]
    try:
        return _records.get(key, lambda: unpack(decrypt_bytes(store.get(key), master, wrapped, aad)))
    except FileNotFoundError:          # rewritten (OCR filled in) or pruned since the lookup: the reader falls back
        return None


def layout(store, master, found: Found | None, n: int, loose: bool = False) -> dict | None:
    """What redact.text_layout gives for page n: of the version itself (loose False), or of its OCR text
    source with full-height boxes (loose True, the pages in file_text.ocr_pages). None when it is not
    here: no analysis, or the page's OCR not read yet."""
    rec = record(store, master, found, n)
    if rec is None:
        return None
    if not loose:
        return rec["layout"]
    ocr = rec.get("ocr")
    return ocr["layout"] if ocr and ocr.get("state") == "done" else None


def page_text(store, master, found: Found | None, n: int) -> textindex.PageText | None:
    """textindex.read_version's PageText for page n, OCR included the way it merges it."""
    rec = record(store, master, found, n)
    return None if rec is None else text_of(rec, n)


def text_of(rec: dict, n: int) -> textindex.PageText:
    t = rec["text"]
    p = textindex.PageText(n, t["body"], list(t["words"]), list(t["boxes"]), t["aspect"], t["source"], t["reason"])
    ocr = rec.get("ocr")
    if t["reason"]:
        if ocr and ocr.get("state") == "done":
            o = ocr["text"]
            if len(o["body"]) >= len(p.body):              # OCR read the whole page, stamps included (read_version's rule)
                p.body, p.words, p.boxes, p.aspect = o["body"], list(o["words"]), list(o["boxes"]), o["aspect"]
                p.source = "ocr" if o["body"] else "none"
        else:
            p.ocr_missing = True
    return p


def redline_doc(store, master, found: Found | None) -> "redline.Doc | None":
    """redline._words(pdf) for the whole version, from its pages' records."""
    if found is None or not found.pages:
        return None
    recs = [record(store, master, found, n) for n in range(1, max(found.pages) + 1)]
    return None if any(r is None for r in recs) else redline_of(recs)


def redline_of(recs: list[dict]) -> "redline.Doc":
    """Pages' redline parts joined into the document redline compares (hyphens joined across lines and pages)."""
    toks: list = []
    lines: list = []
    empty: list = []
    for n, rec in enumerate(recs, 1):
        rl = rec["redline"]
        base_t, base_l = len(toks), len(lines)
        for text, line, rect in rl["toks"]:
            toks.append(redline.Tok(text, n, base_l + line, [[n, *rect]]))
        lines += [(base_t + a, base_t + b) for a, b in rl["lines"]]
        if rl["seen"] < redline.MIN_CHARS:
            empty.append(n)
    redline._join_hyphens(toks, lines)
    return redline.Doc(toks, lines, len(recs), empty)


# ------------------------------------------------------------------------------- the store side
@dataclass
class Done:
    """What one run did: status ('ready', 'waiting', 'gone', 'blocked'), the analysis id, pages whose
    record this run made, pages whose record already existed (shared), pages whose OCR it filled in,
    bytes of records made, seconds."""
    status: str
    analysis_id: int | None = None
    made: int = 0
    shared: int = 0
    ocr_filled: int = 0
    bytes: int = 0
    seconds: float = 0.0


def request(c, file_id: str, version: int, priority: int | None = None) -> str:
    """Ask for the analysis of a version: 'ready' when it exists under ANALYSER (nothing is queued), else
    'queued' (one job per version at a time). As the caller: staff of the room, or the worker."""
    from .jobs import NORMAL
    row = _tuples(c.execute("select analysis_request(%s::uuid, %s, %s, %s)", (file_id, version, ANALYSER, priority or NORMAL)))
    return row[0][0]


def _put(store, master, prefix: str, data: bytes) -> tuple[str, bytes, int]:
    key = f"{prefix}-{secrets.token_hex(6)}"
    wrapped, blob = encrypt_bytes(data, master, key)
    store.put(key, blob)
    return key, wrapped, len(blob)


def _rec_prefix(h: str) -> str:
    return f"analysis/v{ANALYSER}/{h[:2]}/{h}"


def _ocr_source(c, store, master, file_id: str, version: int):
    """The product's OCR for this version: (text source bytes or None, pages it OCR'd, engine)."""
    row = c.execute("""select ocr_storage_key, ocr_wrapped_key, ocr_aad, coalesce(ocr_pages, '{}'), ocr_engine from file_text
                       where file_id = %s and version = %s and rendition_id is null""", (file_id, version)).fetchone()
    if row is None or not row[0] or not row[3]:
        return None, frozenset(), None
    return (lambda: decrypt_bytes(store.get(row[0]), master, bytes(row[1]), row[2])), frozenset(row[3]), row[4]


def _fill_ocr(c, store, master, analysis_id: int, analyser: int, src_get, ocr_pages, engine) -> tuple[int, int]:
    """Records of this analysis still waiting for OCR whose page the text source now has: filled in, each
    under a new storage key (the old blob is deleted once the row points at the new one)."""
    if src_get is None:
        return 0, 0
    # one per record: identical pages (the same drawing) share a record, and OCR reads the same drawing the same way
    todo = c.execute("""select distinct on (r.page_hash) p.page, r.page_hash, r.storage_key, r.wrapped_key, r.aad from analysis_page p
                        join analysis_record r on r.page_hash = p.page_hash and r.analyser = p.analyser
                        where p.analysis_id = %s and r.ocr = 'waiting' and p.page = any(%s) order by r.page_hash, p.page""",
                     (analysis_id, sorted(ocr_pages))).fetchall()
    if not todo:
        return 0, 0
    from .copies import _pdfium
    filled = size = 0
    src_bytes = src_get()
    with _pdfium:
        src = pdfium.PdfDocument(src_bytes)
    try:
        for page, h, key, wrapped, aad in todo:
            rec = unpack(decrypt_bytes(store.get(key), master, bytes(wrapped), aad))
            with _pdfium:
                if page > len(src):
                    continue
                rec["ocr"] = ocr_part(src, page, engine)
            data = pack(rec)
            nkey, nwrapped, n = _put(store, master, f"analysis/v{analyser}/{bytes(h).hex()[:2]}/{bytes(h).hex()}", data)
            hit = c.execute("""update analysis_record set storage_key = %s, wrapped_key = %s, aad = %s, bytes = %s, ocr = 'done', updated_at = now()
                               where page_hash = %s and analyser = %s and storage_key = %s and ocr = 'waiting'""",
                            (nkey, nwrapped, nkey, n, h, analyser, key)).rowcount
            store.delete(key if hit else nkey)
            filled += bool(hit)
            size += n if hit else 0
    finally:
        with _pdfium:
            src.close()
    return filled, size


def analyse_version(c, store, master, file_id: str, version: int, renew: Callable[[], None] = lambda: None) -> Done:
    """Analyse one version (the `analyse` job), on the worker's autocommit connection. Does no page work
    when the version's analysis already exists under ANALYSER; makes records only for pages no other
    analysis has; fills in OCR that has arrived since."""
    started = time.monotonic()
    row = c.execute("""select fv.storage_key, fv.wrapped_key, fv.aad, f.status, g.scan
                       from file_version fv join file f on f.id = fv.file_id
                       left join file_gate g on g.file_id = fv.file_id and g.version = fv.version
                       where fv.file_id = %s and fv.version = %s""", (file_id, version)).fetchone()
    if row is None:
        return Done("gone")
    key, wrapped, aad, status, scan = row
    if scan is not None and scan != "clean":
        return Done("waiting")              # never bytes the scanner has not passed; 046 queues it again when it does
    if status == "blocked":
        return Done("blocked")
    src_get, ocr_pages, engine = _ocr_source(c, store, master, file_id, version)

    have = c.execute("""select a.id from analysis_version av join analysis a on a.id = av.analysis_id
                        where av.file_id = %s and av.version = %s and a.analyser = %s and a.status = 'ready'""",
                     (file_id, version, ANALYSER)).fetchone()
    if have is not None:                    # the second request: nothing to analyse, only OCR that arrived since
        filled, size = _fill_ocr(c, store, master, have[0], ANALYSER, src_get, ocr_pages, engine)
        return Done("ready", have[0], ocr_filled=filled, bytes=size, seconds=time.monotonic() - started)

    pdf = decrypt_bytes(store.get(key), master, bytes(wrapped), aad)
    sha = hashlib.sha256(pdf).digest()
    lock = int.from_bytes(sha[:8], "big", signed=True)
    c.execute("select pg_advisory_lock(%s)", (lock,))          # one analysis of the same bytes at a time
    made_keys: list[str] = []
    aid = None
    try:
        a = c.execute("select id, status from analysis where doc_sha256 = %s and analyser = %s", (sha, ANALYSER)).fetchone()
        if a is not None and a[1] == "ready":                    # the same bytes elsewhere: shared, no page work
            with c.transaction():
                c.execute("insert into analysis_version (file_id, version, analysis_id) values (%s, %s, %s) on conflict do nothing",
                          (file_id, version, a[0]))
            filled, size = _fill_ocr(c, store, master, a[0], ANALYSER, src_get, ocr_pages, engine)
            pages = c.execute("select pages from analysis where id = %s", (a[0],)).fetchone()[0]
            return Done("ready", a[0], shared=pages or 0, ocr_filled=filled, bytes=size, seconds=time.monotonic() - started)
        if a is None:
            aid = c.execute("insert into analysis (doc_sha256, analyser) values (%s, %s) returning id", (sha, ANALYSER)).fetchone()[0]
        else:                                                    # a run that stopped (we hold the lock, so nobody else is on it)
            aid = a[0]
            c.execute("update analysis set status = 'running', error = null where id = %s", (aid,))
        prints = doc_prints(pdf)
        have_recs = {bytes(h).hex() for (h,) in c.execute(
            "select page_hash from analysis_record where analyser = %s and page_hash = any(%s)",
            (ANALYSER, [bytes.fromhex(p) for p in set(prints)])).fetchall()}
        todo, first = [], set()
        for n, h in enumerate(prints, 1):
            if h not in have_recs and h not in first:
                first.add(h)
                todo.append(n)
        ocr_src = src_get() if src_get is not None and ocr_pages & set(todo) else None

        def need_font(k: str) -> bool:
            return c.execute("select 1 from analysis_font where font_key = %s and analyser = %s",
                             (bytes.fromhex(k), ANALYSER)).fetchone() is None
        recs, fonts = analyse_pdf(pdf, todo, prints, ocr_src, ocr_pages, engine, need_font, renew) if todo else ({}, {})
        size = 0
        rows = []
        for n, rec in recs.items():
            data = pack(rec)
            k, w, nb = _put(store, master, _rec_prefix(prints[n - 1]), data)
            made_keys.append(k)
            size += nb
            rows.append((bytes.fromhex(prints[n - 1]), ANALYSER, k, w, k, nb, rec["ocr"]["state"] if rec["ocr"] else "none",
                         rec["text"]["reason"] or None, rec["tables"]["flag"], rec["missing"]))
        font_rows = []
        for fk, fp in fonts.items():
            k, w, nb = _put(store, master, f"analysis/v{ANALYSER}/fonts/{fk}", pack(fp))
            made_keys.append(k)
            font_rows.append((bytes.fromhex(fk), ANALYSER, fp["name"], k, w, k, nb))
        with c.transaction():
            lost = []
            with c.cursor() as cur:
                for r in rows:                                   # a record another run made meanwhile wins; ours is dropped
                    if cur.execute("""insert into analysis_record (page_hash, analyser, storage_key, wrapped_key, aad, bytes, ocr, scan, table_flag, missing)
                                      values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) on conflict do nothing""", r).rowcount == 0:
                        lost.append(r[2])
                for r in font_rows:
                    if cur.execute("""insert into analysis_font (font_key, analyser, name, storage_key, wrapped_key, aad, bytes)
                                      values (%s, %s, %s, %s, %s, %s, %s) on conflict do nothing""", r).rowcount == 0:
                        lost.append(r[3])
                cur.executemany("insert into analysis_page (analysis_id, page, page_hash, analyser) values (%s, %s, %s, %s) on conflict do nothing",
                                [(aid, n, bytes.fromhex(h), ANALYSER) for n, h in enumerate(prints, 1)])
            c.execute("""update analysis set status = 'ready', pages = %s, pages_made = %s, bytes = %s, seconds = %s, done_at = now()
                         where id = %s""", (len(prints), len(rows) - len(lost), size, time.monotonic() - started, aid))
            c.execute("insert into analysis_version (file_id, version, analysis_id) values (%s, %s, %s) on conflict do nothing",
                      (file_id, version, aid))
        for k in lost:
            store.delete(k)
        made_keys = []
        filled, fsize = _fill_ocr(c, store, master, aid, ANALYSER, src_get, ocr_pages, engine)
        return Done("ready", aid, made=len(rows) - len(lost), shared=len(prints) - len(rows), ocr_filled=filled,
                    bytes=size + fsize, seconds=time.monotonic() - started)
    except BaseException as e:
        for k in made_keys:                                      # nothing points at them
            store.delete(k)
        if aid is not None:
            c.execute("update analysis set status = 'failed', error = %s where id = %s and status = 'running'",
                      (f"{type(e).__name__}: {e}"[:500], aid))
        raise
    finally:
        c.execute("select pg_advisory_unlock(%s)", (lock,))


def backfill(dsn: str, priority: int | None = None) -> int:
    """Queue every version that has no ready analysis under ANALYSER, at backfill priority, newest and
    most opened files first (people's own copies made in the last 30 days: the worker cannot read visits) (the queue takes equal priorities in order). Safe to run twice: versions
    already queued are skipped; versions the scanner has not passed are skipped (046 queues them when
    it does). Old results stay readable meanwhile (lookup takes the newest ready analyser)."""
    import psycopg
    from .jobs import BACKFILL
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        return c.execute("""
            insert into job (kind, file_id, payload, priority)
            select 'analyse', t.file_id, jsonb_build_object('version', t.version), %s from (
              select fv.file_id, fv.version, fv.created_at,
                     (select count(*) from marked_copy m where m.file_id = fv.file_id and m.account_id is not null
                        and m.created_at > now() - interval '30 days') as opens
              from file_version fv join file f on f.id = fv.file_id
              left join file_gate g on g.file_id = fv.file_id and g.version = fv.version
              where f.status not in ('removed', 'blocked')
                and (g.file_id is null or g.scan = 'clean')
                and not exists (select 1 from analysis_version av join analysis a on a.id = av.analysis_id
                                where av.file_id = fv.file_id and av.version = fv.version and a.analyser = %s and a.status = 'ready')
                and not exists (select 1 from job j where j.kind = 'analyse' and j.file_id = fv.file_id and j.status = 'queued'
                                and (j.payload->>'version')::int = fv.version)) t
            order by t.created_at desc, t.opens desc""", (priority or BACKFILL, ANALYSER)).rowcount


def prune(c, store) -> dict:
    """Delete results nothing points at: an analysis every one of whose versions has a newer ready one (or
    that no version uses any more), unless pinned (analysis_pin: a frozen rendition, a saved PDF edit, a
    resolved mark naming the analysis it used); then records and fonts no analysis uses, with their blobs."""
    with c.transaction():
        gone = c.execute("""delete from analysis a
                            where a.status <> 'running'
                              and not exists (select 1 from analysis_pin p where p.analysis_id = a.id)
                              and not exists (select 1 from analysis_version av where av.analysis_id = a.id
                                              and not exists (select 1 from analysis_version av2 join analysis b on b.id = av2.analysis_id
                                                              where av2.file_id = av.file_id and av2.version = av.version
                                                                and b.analyser > a.analyser and b.status = 'ready'))
                            returning id""").fetchall()
        recs = c.execute("""delete from analysis_record r where not exists
                              (select 1 from analysis_page p where p.page_hash = r.page_hash and p.analyser = r.analyser)
                            returning storage_key""").fetchall()
        fonts = c.execute("""delete from analysis_font f where not exists (select 1 from analysis_record r where r.analyser = f.analyser)
                             returning storage_key""").fetchall()
    for (k,) in recs + fonts:
        store.delete(k)
    return {"analyses": len(gone), "records": len(recs), "fonts": len(fonts)}


def main() -> None:     # pragma: no cover - operator commands
    if sys.argv[1:2] == ["backfill"]:
        print(f"queued {backfill(os.environ['VDR_WORKER_DSN'])} versions to analyse")
    elif sys.argv[1:2] == ["prune"]:
        import psycopg
        from . import storage
        with psycopg.connect(os.environ["VDR_WORKER_DSN"], autocommit=True) as c:
            c.execute("set search_path = vdr, public")
            print(prune(c, storage.from_env()))
    else:
        print(__doc__)


if __name__ == "__main__":     # pragma: no cover
    main()
