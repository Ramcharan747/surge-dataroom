"""Spreadsheets drawn as sheets, and the trace their drawing carries.

A spreadsheet is shown as a grid of picture tiles drawn here from its layout (sheetlayout.py).
No cell text is ever sent to the browser. Three things are on every tile:

1. The sheet itself: fills, gridlines, borders, text in a metric-compatible font.
2. The weave. Every cell's text has a secret starting position within its pixel, sideways, and
   every row's text has one up and down. These come from the server secret and the file version
   and are the same for every reader (the pad). Each reader then has one yes/no choice per cell
   and one per row, from HMAC(secret, their view code); a yes moves that text half a device pixel
   further, wrapping within the pixel. Nothing else differs between readers: no value, font,
   colour, fill, border, width or height. One copy on its own shows text at every possible
   sub-pixel position whether a choice was yes or no, so it cannot be read without the secret.
3. Today's visible line and dot code (mark.py), laid on a lattice that runs across tiles.

Reading a leak (measure, score) is non-blind and list-based. The neutral sheet (every choice half
way) is drawn again, the leak is laid on it, and each choice is measured from the leak alone. A
person's score adds +w or -w per choice. For a person who did not make the leak those signs are
coin flips, so P(score >= z) <= exp(-z*z/2) whatever the damage (Hoeffding). A person is named
only at Z_NAME. Measured in research/fable/REPORT.md and tests/test_sheet.py.

Finding which workbook and sheet a leak shows (vote) uses the numbers read from it (ocr.py, run in
the document service) and the index of numbers kept for every sheet (db/migrations/018_sheets.sql).
"""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from . import mark

TILE = 560                    # device px. 8 x 70, so mark's 70 px dot tile continues unbroken from tile to tile
ZOOMS = (50, 75, 100, 125, 150, 200)      # per cent, the steps the viewer offers
RATIOS = (1, 2, 3)            # device pixels per CSS pixel
HALF = 0.5                    # device px a "yes" moves text
PAD_X, PAD_Y = 4.0, 3.0       # CSS px between text and the cell edge
GRID = (226, 226, 226)
Z_NAME = 7.0                  # exp(-49/2) = 2.3e-11 per person tried
RECIPE = 2                    # bump when the way a tile is built changes. 2: Ram's column rules (fit_columns, Geom.place)
MIN_SHRINK = 0.6              # words are drawn no smaller than this share of their size; numbers have no floor
WIDEN_TIMES, WIDEN_PX = 1.5, 80.0     # a column is widened to at most 1.5 times its width and at most 80 CSS px more
WIDEN_SLACK = 2.0             # CSS px added to a widened column so the text also fits at the other zooms
BLOCK = 256                   # rows whose pad and choices are derived together
MAX_SEARCH_PIXELS = 60_000_000    # a whole sheet larger than this is not searched without the number vote
MIN_DIGITS = 4                # numbers shorter than this are not indexed (years and small counts repeat everywhere)

_FONT_DIRS = [Path(p) for p in ("/usr/share/fonts/truetype/liberation", "/usr/share/fonts/truetype/crosextra",
                                "/usr/share/fonts/truetype/dejavu", "/System/Library/Fonts/Supplemental")]
# family -> files for (regular, bold, italic, bold italic). Liberation, Carlito and Caladea have the
# same widths as Arial / Times New Roman / Courier New, Calibri and Cambria. The last entries are
# only found on a developer's Mac.
_FACES = {
    "sans": [("LiberationSans-Regular.ttf", "LiberationSans-Bold.ttf", "LiberationSans-Italic.ttf", "LiberationSans-BoldItalic.ttf"),
             ("Arial.ttf", "Arial Bold.ttf", "Arial Italic.ttf", "Arial Bold Italic.ttf")],
    "narrow": [("LiberationSansNarrow-Regular.ttf", "LiberationSansNarrow-Bold.ttf", "LiberationSansNarrow-Italic.ttf", "LiberationSansNarrow-BoldItalic.ttf"),
               ("Arial Narrow.ttf", "Arial Narrow Bold.ttf", "Arial Narrow Italic.ttf", "Arial Narrow Bold Italic.ttf")],
    "serif": [("LiberationSerif-Regular.ttf", "LiberationSerif-Bold.ttf", "LiberationSerif-Italic.ttf", "LiberationSerif-BoldItalic.ttf"),
              ("Times New Roman.ttf", "Times New Roman Bold.ttf", "Times New Roman Italic.ttf", "Times New Roman Bold Italic.ttf")],
    "mono": [("LiberationMono-Regular.ttf", "LiberationMono-Bold.ttf", "LiberationMono-Italic.ttf", "LiberationMono-BoldItalic.ttf"),
             ("Courier New.ttf", "Courier New Bold.ttf", "Courier New Italic.ttf", "Courier New Bold Italic.ttf")],
    "calibri": [("Carlito-Regular.ttf", "Carlito-Bold.ttf", "Carlito-Italic.ttf", "Carlito-BoldItalic.ttf")],
    "cambria": [("Caladea-Regular.ttf", "Caladea-Bold.ttf", "Caladea-Italic.ttf", "Caladea-BoldItalic.ttf")],
}


def family_of(name: str) -> str:
    n = (name or "").lower()
    if "calibri" in n or "carlito" in n or "aptos" in n or "segoe" in n or "tahoma" in n or "verdana" in n:
        return "calibri"
    if "cambria" in n or "caladea" in n:
        return "cambria"
    if "narrow" in n:
        return "narrow"
    if "courier" in n or "mono" in n or "consolas" in n:
        return "mono"
    if "times" in n or "serif" in n and "sans" not in n or "georgia" in n or "garamond" in n or "book" in n or "palatino" in n:
        return "serif"
    return "sans"


@lru_cache(maxsize=None)
def _face(family: str, bold: bool, italic: bool) -> str | None:
    k = (2 if italic else 0) + (1 if bold else 0)
    for fam in (family, "sans"):
        for files in _FACES[fam]:
            for d in _FONT_DIRS:
                if (d / files[k]).exists():
                    return str(d / files[k])
    for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",):
        if Path(p).exists():
            return p
    return None


@lru_cache(maxsize=512)
def _font(path: str | None, size: float):
    return ImageFont.truetype(path, size) if path else ImageFont.load_default(size=size)


@lru_cache(maxsize=30_000)
def text_mask(text: str, path: str | None, size: float) -> tuple[np.ndarray, int]:
    """(coverage 0..255 of one line of text, rows from its top to the baseline). Drawn once per string."""
    f = _font(path, round(size * 4) / 4)
    asc, desc = f.getmetrics()
    w = int(np.ceil(f.getlength(text))) + 2
    im = Image.new("L", (max(w, 1), asc + desc + 1), 0)
    ImageDraw.Draw(im).text((1, asc), text, fill=255, font=f, anchor="ls")
    a = np.asarray(im, np.uint8)
    a.setflags(write=False)
    return a, asc


@lru_cache(maxsize=30_000)
def _ink(text: str, path: str | None, size: float) -> tuple[int, int, int, int] | None:
    """First and last column, first and last row of a text mask that carry any ink, or None for blank text."""
    m, _ = text_mask(text, path, size)
    cols, rows = np.flatnonzero(m.any(0)), np.flatnonzero(m.any(1))
    return (int(cols[0]), int(cols[-1]), int(rows[0]), int(rows[-1])) if len(cols) else None


_NUMBER = re.compile(r"[\s$€£¥(+\-−]*\d[\d,.\s:/\-]*(?:[eE][+\-]?\d+)?[)%x]?\s*")


def is_number(text: str) -> bool:
    """A number, date, time, percentage or amount as a sheet shows it: never cut, never shown as ###."""
    return bool(_NUMBER.fullmatch(text))


def _rgb(c: str | None, default=(255, 255, 255)) -> tuple:
    return tuple(int(c[i:i + 2], 16) for i in (1, 3, 5)) if c else default


# ---------------------------------------------------------------------------- pad and choices
def _block(key: bytes, what: bytes, block: int, ncols: int, sixteenths: bool):
    seed = int.from_bytes(hmac.new(key, what + b"|" + str(block).encode(), hashlib.sha256).digest()[:16], "big")
    g = np.random.Generator(np.random.Philox(seed))
    hi = 16 if sixteenths else 2
    return g.integers(0, hi, (BLOCK, ncols)).astype(np.float32), g.integers(0, hi, BLOCK).astype(np.float32)


class Pad:
    """The secret starting position of every cell's text (sideways) and every row's text (down),
    in sixteenths of a device pixel. One per file version, sheet and scale; the same for everyone."""

    def __init__(self, key: bytes, file_key: str, sheet_no: int, scale_pct: int, ncols: int):
        self.key, self.what, self.ncols = key, f"sheet-pad|{file_key}|{sheet_no}|{scale_pct}".encode(), ncols
        self._blocks: dict = {}

    def row(self, r: int):
        b = r // BLOCK
        blk = self._blocks.get(b)                    # read once: another request may clear the dict meanwhile
        if blk is None:
            if len(self._blocks) > 64:
                self._blocks.clear()
            x, y = _block(self.key, self.what, b, self.ncols, True)
            blk = self._blocks[b] = (x / 16, y / 16)
        return blk[0][r % BLOCK], float(blk[1][r % BLOCK])


class Choices:
    """One reader's yes/no per cell and per row on one sheet, from HMAC(secret, view code)."""

    def __init__(self, key: bytes, code: str, sheet_no: int, ncols: int):
        self.key, self.what, self.ncols = key, f"sheet-bits|{code}|{sheet_no}".encode(), ncols
        self._blocks: dict = {}

    def row(self, r: int):
        b = r // BLOCK
        blk = self._blocks.get(b)
        if blk is None:
            if len(self._blocks) > 64:
                self._blocks.clear()
            blk = self._blocks[b] = _block(self.key, self.what, b, self.ncols, False)
        return blk[0][r % BLOCK], float(blk[1][r % BLOCK])


class Flat:
    """Every choice the same (0 or 1), for the neutral sheet and for measuring."""

    def __init__(self, nx: float, ny: float, ncols: int):
        self.x, self.y = np.full(ncols, nx, np.float32), float(ny)

    def row(self, r: int):
        return self.x, self.y


# ---------------------------------------------------------------------------- geometry
class Geom:
    """One sheet of a layout at one scale (device pixels per CSS pixel): where every line falls."""

    def __init__(self, sheet: dict, scale: float):
        self.sheet, self.scale = sheet, float(scale)
        cols = np.array(sheet["cols"], np.float64)
        rows = np.array(sheet["rows"], np.float64)
        cols[[c for c in sheet.get("hidden_cols", []) if c < len(cols)]] = 0
        rows[[r for r in sheet.get("hidden_rows", []) if r < len(rows)]] = 0
        # floor(v + 0.5), not rint: the viewer lays out its headers with the same sum in JavaScript, whose
        # Math.round goes up on a half where numpy's rint goes to the even number
        self.X = np.concatenate([[0], np.floor(np.cumsum(cols) * scale + 0.5)]).astype(np.int64)
        self.Y = np.concatenate([[0], np.floor(np.cumsum(rows) * scale + 0.5)]).astype(np.int64)
        self.nrows, self.ncols = len(rows), len(cols)
        self.W, self.H = int(self.X[-1]), int(self.Y[-1])
        self.styles = sheet["styles"]
        self.by_row: dict[int, list] = {}
        for r, c, st, text in sheet["cells"]:
            if r < self.nrows and c < self.ncols:
                self.by_row.setdefault(r, []).append((c, st, text))
        for v in self.by_row.values():
            v.sort()
        self.merge = {(m[0], m[1]): (m[2], m[3]) for m in sheet.get("merges", [])}
        self.covered = {(m[0] + i, m[1] + j) for m in sheet.get("merges", []) for i in range(m[2]) for j in range(m[3]) if i or j} \
            if sum(m[2] * m[3] for m in sheet.get("merges", [])) < 2_000_000 else set()
        self._taken: dict[int, set] = {}

    def rect(self, r: int, c: int) -> tuple[int, int, int, int]:
        """x0, y0, x1, y1 of a cell (its merged area if it starts one), line pixels at the right and bottom included."""
        rs, cs = self.merge.get((r, c), (1, 1))
        return int(self.X[c]), int(self.Y[r]), int(self.X[min(c + cs, self.ncols)]), int(self.Y[min(r + rs, self.nrows)])

    def rows_in(self, y0: int, y1: int) -> range:
        return range(max(0, int(np.searchsorted(self.Y, y0, "right")) - 1), min(self.nrows, int(np.searchsorted(self.Y, y1, "left"))))

    def cols_in(self, x0: int, x1: int) -> range:
        return range(max(0, int(np.searchsorted(self.X, x0, "right")) - 1), min(self.ncols, int(np.searchsorted(self.X, x1, "left"))))

    def text_place(self, r: int, c: int, st: dict, text: str):
        """Where a cell's text goes before pad and choice: a list of (mask, x, y) per line, and the
        box its ink stays in. See place()."""
        placed, box, _, _ = self.place(r, c, st, text)
        return placed, box

    def _free(self, r: int, cc: int, c: int) -> bool:
        """Can text from cell c of row r run on over cell cc? Only if cc shows nothing and is not merged."""
        taken = self._taken.get(r)
        if taken is None:
            taken = self._taken[r] = {k for k, _, t in self.by_row.get(r, ()) if t}
        return (cc == c or cc not in taken) and (r, cc) not in self.covered and (r, cc) not in self.merge

    def place(self, r: int, c: int, st: dict, text: str):
        """Where a cell's text goes before pad and choice, by Ram's rules:

        1. At its own size inside its cell, if it fits.
        2. Otherwise one line of text runs on over empty cells, as in a spreadsheet: left-aligned to
           the right, right-aligned to the left, centred both ways.
        3. Otherwise it is drawn smaller until it fits (Excel's "shrink to fit"). Numbers have no
           lower limit. Words stop at MIN_SHRINK of their size and then end at the last whole
           character that fits, followed by an ellipsis.

        Columns that need it were already widened once, when the layout was stored (fit_columns).
        Nothing here depends on the pad or a reader's choices, and the ink, moved by up to one
        device pixel either way, always stays inside the cell's padding less one device pixel: the
        box returned. Text is never cut through a character.

        Returns (list of (mask, x, y) per line, box (x0, y0, x1, y1) with x1 and y1 exclusive,
        how: "fit" | "overflow" | "shrink" | "cut", device px the text lacks to sit in its own cell
        at its own size)."""
        s = self.scale
        x0, y0, x1, y1 = self.rect(r, c)
        x1, y1 = x1 - 1, y1 - 1                                 # the gridline pixels are not the cell's: inside is [x0, x1) x [y0, y1)
        path = _face(family_of(st["font"]), st["bold"], st["italic"])
        size = st["size"] * 96 / 72 * s
        padx, pady = max(1, round(PAD_X * s)), max(1, round(PAD_Y * s))
        inset = max(1, padx - 1)                                # the move may use one device px of the padding, never more
        wrap = st.get("wrap") and x1 - x0 > 4 * padx
        single = "\n" not in text and not wrap and (r, c) not in self.merge
        align = st["align"]

        def lines_at(sz):
            ls = text.split("\n")
            if wrap:
                ls = [w for ln in ls for w in _wrap(ln, path, sz, max(1, x1 - x0 - 2 * padx))]
            return [ln for ln in ls if ln]

        def natural_x(m):
            tw = m.shape[1] - 2
            return {"right": x1 - padx - tw - 1, "center": (x0 + x1 - tw) // 2 - 1}.get(align, x0 + padx - 1)

        def put(ls, sz, bx0, bx1):
            """Positions of every line inside [bx0, bx1) x [y0, y1), or None and how many times too big it is."""
            ms = [(text_mask(ln, path, sz), _ink(ln, path, sz)) for ln in ls]
            lo, hi = bx0 + inset, bx1 - 1 - inset                # ink, moved, may cover columns lo..hi
            over = 1.0
            for (m, _), ink in ms:
                if ink is not None and ink[1] + 1 - ink[0] > hi - lo:
                    over = max(over, (ink[1] + 2 - ink[0]) / max(1, hi - lo + 1))
            lh = ms[0][0][0].shape[0]
            total = lh * len(ms)
            first = min((i * lh + k[2] for i, (_, k) in enumerate(ms) if k), default=0)
            last = max((i * lh + k[3] for i, (_, k) in enumerate(ms) if k), default=0)
            if last + 1 - first > y1 - 1 - y0:
                over = max(over, (last + 2 - first) / max(1, y1 - y0))
            if over > 1.0:
                return None, over
            top = {"top": y0 + pady, "middle": (y0 + y1 - total) // 2}.get(st.get("valign"), y1 - pady - total + max(1, round(2 * s)))
            top = min(max(top, y0 - first), y1 - 2 - last)
            out = []
            for i, ((m, _), ink) in enumerate(ms):
                tx = natural_x(m)
                if ink is not None:
                    tx = min(max(tx, lo - ink[0]), hi - ink[1] - 1)
                out.append((m, tx, top + i * lh))
            return out, 1.0

        ls = lines_at(size)
        if not ls or all(_ink(ln, path, size) is None for ln in ls):
            return [], (x0, y0, x1, y1), "fit", 0
        placed, over = put(ls, size, x0, x1)
        lack = 0
        if placed is None:
            inks = [k for k in (_ink(ln, path, size) for ln in ls) if k]
            lack = max(0, max(k[1] + 2 - k[0] for k in inks) - (x1 - x0 - 2 * inset))
        if placed is not None:
            return placed, (x0, y0, x1, y1), "fit", 0

        # 2. one line runs on over empty neighbours. If they run out first, it is drawn smaller in all of them.
        sbx0, sbx1 = x0, x1
        if single:
            m, ink = text_mask(ls[0], path, size)[0], _ink(ls[0], path, size)
            tx = natural_x(m)
            if align == "left":
                tx = max(tx, x0 + inset - ink[0])
            elif align == "right":
                tx = min(tx, x1 - 1 - inset - ink[1] - 1)
            # li..ri: the cells the text may cover, its own included. Left-aligned text grows only to the
            # right, right-aligned only to the left, centred both ways.
            li = ri = c
            right_ok = lambda: ri + 1 < self.ncols and self._free(r, ri + 1, c)        # noqa: E731
            left_ok = lambda: li - 1 >= 0 and self._free(r, li - 1, c)                 # noqa: E731
            while align != "right" and tx + ink[1] + 1 > int(self.X[ri + 1]) - 2 - inset and right_ok():
                ri += 1
            while align != "left" and tx + ink[0] < int(self.X[li]) + inset and left_ok():
                li -= 1
            bx0, bx1 = int(self.X[li]), int(self.X[ri + 1]) - 1
            if tx + ink[0] >= bx0 + inset and tx + ink[1] + 1 <= bx1 - 1 - inset:
                got, _ = put(ls, size, bx0, bx1)
                if got is not None:
                    return got, (bx0, y0, bx1, y1), "overflow", lack
            while align != "right" and right_ok():                  # not enough room: every empty neighbour, to draw it smaller in
                ri += 1
            while align != "left" and left_ok():
                li -= 1
            sbx0, sbx1 = int(self.X[li]), int(self.X[ri + 1]) - 1
            over = put(ls, size, sbx0, sbx1)[1]

        # 3. smaller until it fits
        number = is_number(text)
        f = 1.0
        for _ in range(40):
            f = min(f - 0.01, f / over * 0.995)
            if f <= 0.05 or (not number and f < MIN_SHRINK):
                break
            sz = size * f
            placed, over = put(lines_at(sz), sz, sbx0, sbx1)
            if placed is not None:
                return placed, (sbx0, y0, sbx1, y1), "shrink", lack
        if number:
            # A cell a twentieth of its number's width (a column a few pixels wide): the smallest size, in the cell
            sz = size * 0.05
            m = text_mask(text.replace("\n", " "), path, sz)[0]
            return [(m, natural_x(m), (y0 + y1 - m.shape[0]) // 2)], (x0, y0, x1, y1), "shrink", lack
        # words at the smallest size: whole lines that fit, each ending at the last whole character that fits
        sz = size * MIN_SHRINK
        keep = []
        for ln in lines_at(sz):
            cut = ln
            if put([cut], sz, sbx0, sbx1)[0] is None:
                lo_, hi_ = 0, len(ln)
                while lo_ < hi_:                          # the longest start of the line that fits with an ellipsis
                    mid = (lo_ + hi_ + 1) // 2
                    if put([ln[:mid].rstrip() + "…"], sz, sbx0, sbx1)[0] is not None:
                        lo_ = mid
                    else:
                        hi_ = mid - 1
                cut = (ln[:lo_].rstrip() + "…") if lo_ else ""
            if not cut or put(keep + [cut], sz, sbx0, sbx1)[0] is None:
                break
            keep.append(cut)
        placed = put(keep, sz, sbx0, sbx1)[0] if keep else []
        return placed or [], (sbx0, y0, sbx1, y1), "cut", lack


@lru_cache(maxsize=20_000)
def _wrap(line: str, path: str | None, size: float, width: int) -> tuple:
    f = _font(path, round(size * 4) / 4)
    out, cur = [], ""
    for word in line.split(" "):
        trial = (cur + " " + word) if cur else word
        if cur and f.getlength(trial) > width:
            out.append(cur)
            cur = word
        else:
            cur = trial
        while len(cur) > 1 and f.getlength(cur) > width:      # a word wider than the cell breaks between characters, as in Excel
            k = len(cur) - 1
            while k > 1 and f.getlength(cur[:k]) > width:
                k -= 1
            out.append(cur[:k])
            cur = cur[k:]
    out.append(cur)
    return tuple(out[:40])


def _shift(mask: np.ndarray, fx: float, fy: float) -> np.ndarray:
    """Coverage moved right and down by a fraction of a pixel (one pixel wider and taller), 0..1.
    This, not the font engine's own sub-pixel placement, is how text is placed: the reader of a
    leak must reproduce the very same pixels."""
    a = np.pad(mask, ((0, 1), (0, 1))).astype(np.float32) / 255.0
    if fx == 0 and fy == 0:
        return a
    return cv2.warpAffine(a, np.float32([[1, 0, fx], [0, 1, fy]]), a.shape[::-1], flags=cv2.INTER_LINEAR)


def draw(g: Geom, region: tuple[int, int, int, int], pad: Pad | None, choice, text: bool = True) -> np.ndarray:
    """The part of the sheet inside region (x0, y0, x1, y1, device px) as float32 RGB.
    `choice` gives each row's yes/no values (Choices, or Flat); `pad` the secret starting positions."""
    x0, y0, x1, y1 = region
    out = np.full((y1 - y0, x1 - x0, 3), 255.0, np.float32)
    rows, cols = g.rows_in(y0, y1), g.cols_in(x0, x1)

    def clip(a, b, c, d):
        return max(a, x0) - x0, max(b, y0) - y0, min(c, x1) - x0, min(d, y1) - y0

    for c in cols:                                   # gridlines sit on the last pixel of each column and row
        x = int(g.X[c + 1]) - 1
        if x0 <= x < x1 and g.X[c + 1] > g.X[c]:
            out[:max(0, min(y1, g.H) - y0), x - x0] = GRID
    for r in rows:
        y = int(g.Y[r + 1]) - 1
        if y0 <= y < y1 and g.Y[r + 1] > g.Y[r]:
            out[y - y0, :max(0, min(x1, g.W) - x0)] = GRID
    if g.W < x1:
        out[:, max(0, g.W - x0):] = 255.0
    if g.H < y1:
        out[max(0, g.H - y0):, :] = 255.0

    # cells to draw: those of the rows in view, plus merged cells that start above or left of it
    todo = []
    for r in rows:
        if g.Y[r + 1] == g.Y[r]:
            continue
        for c, st, t in g.by_row.get(r, ()):
            if (r, c) not in g.covered and g.X[min(c + 1, g.ncols)] > g.X[c]:
                todo.append((r, c, st, t))
    for (mr, mc), (rs, cs) in g.merge.items():
        if (mr not in rows) and mr < rows.stop and mr + rs > rows.start and g.X[mc] < x1 and g.X[min(mc + cs, g.ncols)] > x0:
            hit = next(((c, st, t) for c, st, t in g.by_row.get(mr, ()) if c == mc), None)
            if hit:
                todo.append((mr, mc, hit[1], hit[2]))

    for r, c, sti, t in todo:                        # fills cover the gridlines they sit on, as in a spreadsheet
        st = g.styles[sti]
        merged = (r, c) in g.merge
        if st["fill"] or merged:
            a, b, cc, d = clip(*g.rect(r, c))
            if cc > a and d > b:
                if st["fill"]:
                    out[b:d, a:cc] = _rgb(st["fill"])
                else:                                # a merged cell without a fill: only its inner lines go
                    out[b:d - 1, a:cc - 1] = 255.0
    for r, c, sti, t in todo:
        st = g.styles[sti]
        if any(st["borders"]):
            bx0, by0, bx1, by1 = g.rect(r, c)
            for side, bd in zip("trbl", st["borders"]):
                if not bd:
                    continue
                w = max(1, round(bd[0] * g.scale * 0.75))
                box = {"t": (bx0 - 1, by0 - 1 - (w - 1) // 2, bx1, by0 + w // 2), "b": (bx0 - 1, by1 - 1 - (w - 1) // 2, bx1, by1 + w // 2),
                       "l": (bx0 - 1 - (w - 1) // 2, by0 - 1, bx0 + w // 2, by1), "r": (bx1 - 1 - (w - 1) // 2, by0 - 1, bx1 + w // 2, by1)}[side]
                a, b, cc, d = clip(*box)
                if cc > a and d > b:
                    out[b:d, a:cc] = _rgb(bd[1], (0, 0, 0))
    if not text:
        return out
    for r, c, sti, t in todo:
        if not t:
            continue
        st = g.styles[sti]
        # Text can run on past its cell, but never further than its own length; a glyph is at most
        # about one em wide. Cells further from the region than that are not even measured.
        reach = int(len(t) * st["size"] * 96 / 72 * g.scale) + 8
        rx0, _, rx1, _ = g.rect(r, c)
        if rx1 + reach <= x0 or rx0 - reach >= x1:
            continue
        placed, (kx0, ky0, kx1, ky1) = g.text_place(r, c, st, t)
        if not placed or kx1 <= x0 or kx0 >= x1:
            continue
        nx, ny = choice.row(r)
        sx, sy = float(nx[c]) * HALF, ny * HALF
        if pad is not None:
            px_, py_ = pad.row(r)
            sx, sy = (float(px_[c]) + sx) % 1.0, (py_ + sy) % 1.0
        colour = np.asarray(_rgb(st["color"], (0, 0, 0)), np.float32)
        for m, tx, ty in placed:
            a_ = _shift(m, sx, sy)
            th, tw = a_.shape
            a, b, cc, d = clip(max(tx, kx0), max(ty, ky0), min(tx + tw, kx1), min(ty + th, ky1))
            if cc <= a or d <= b:
                continue
            al = a_[b + y0 - ty:d + y0 - ty, a + x0 - tx:cc + x0 - tx, None]
            out[b:d, a:cc] = out[b:d, a:cc] * (1 - al) + colour * al
    return out


def to_u8(a: np.ndarray) -> np.ndarray:
    return np.clip(np.rint(a), 0, 255).astype(np.uint8)


def neutral(g: Geom, region, pad: Pad | None) -> np.ndarray:
    """The sheet with every choice half way: the mean of the all-no and the all-yes drawing."""
    return (draw(g, region, pad, Flat(0, 0, g.ncols)) + draw(g, region, pad, Flat(1, 1, g.ncols))) / 2


# ---------------------------------------------------------------------------- the visible line, across tiles
_ANGLE = 19.5


@lru_cache(maxsize=16)
def _stamp(label: str, scale: float):
    f = ImageFont.load_default(size=round(15 * scale * 2) / 2)
    w = int(ImageDraw.Draw(Image.new("L", (1, 1))).textlength(label, font=f)) + 4
    h = int(round(22 * scale))
    im = Image.new("L", (w, h), 0)
    ImageDraw.Draw(im).text((2, 2), label, fill=255, font=f)
    rot = im.rotate(_ANGLE, resample=Image.BICUBIC, expand=True)
    return np.asarray(rot, np.float32) / 255.0, w, h


def line_step(region, label: str, scale: float, opacity: float = 0.05) -> np.ndarray:
    """How far the visible line moves each pixel of a region of the sheet (0..89 of 255). The same
    slanted, repeating line as mark.py draws on a page, but placed on one lattice for the whole
    sheet, so it runs unbroken from tile to tile."""
    x0, y0, x1, y1 = region
    stamp, tw, th = _stamp(label, scale)
    sh, sw = stamp.shape
    k = lambda v: max(1, round(v * scale))                                 # noqa: E731
    step, pitch = tw + k(80), k(96)
    ca, sa = np.cos(np.radians(_ANGLE)), np.sin(np.radians(_ANGLE))
    out = np.zeros((y1 - y0, x1 - x0), np.float32)
    # a label whose centre in the turned frame is (u, v) has its centre on the sheet at (ca*u + sa*v, -sa*u + ca*v)
    corners = [(x, y) for x in (x0 - sw, x1 + sw) for y in (y0 - sh, y1 + sh)]
    us, vs = [ca * x - sa * y for x, y in corners], [sa * x + ca * y for x, y in corners]
    for i in range(int(np.floor(min(vs) / pitch)) - 1, int(np.ceil(max(vs) / pitch)) + 2):
        off = -(i % 3) * step / 3
        for j in range(int(np.floor((min(us) - off) / step)) - 1, int(np.ceil((max(us) - off) / step)) + 2):
            u, v = j * step + off + tw / 2, i * pitch + th / 2
            cx, cy = ca * u + sa * v, -sa * u + ca * v
            px_, py_ = int(round(cx - sw / 2)), int(round(cy - sh / 2))
            a, b, c, d = max(px_, x0), max(py_, y0), min(px_ + sw, x1), min(py_ + sh, y1)
            if c > a and d > b:
                np.maximum(out[b - y0:d - y0, a - x0:c - x0], stamp[b - py_:d - py_, a - px_:c - px_], out=out[b - y0:d - y0, a - x0:c - x0])
    return np.rint(np.clip(out * opacity, 0, 0.35) * 255.0).astype(np.uint8)


def tile(g: Geom, tx: int, ty: int, pad: Pad, choice: Choices, code: str, key: bytes, label: str, ratio: int) -> np.ndarray:
    """One tile as one reader is sent it: the woven sheet, the visible line, the dot code."""
    region = (tx * TILE, ty * TILE, min((tx + 1) * TILE, g.W), min((ty + 1) * TILE, g.H))
    if region[2] <= region[0] or region[3] <= region[1]:
        raise IndexError("no such tile")
    page = to_u8(draw(g, region, pad, choice))
    step = line_step(region, label, float(ratio)).astype(np.int16)
    light = page.sum(axis=2, dtype=np.uint16) > 381
    delta = np.where(light, -step, step)
    delta[mark._dot_mask(page.shape[0], page.shape[1], code, key)] = 0
    lined = np.clip(page.astype(np.int16) + delta[..., None], 0, 255).astype(np.uint8)
    return mark.apply_layer(lined, mark.dot_layer(page, code, key))


def fit_columns(layout: dict) -> dict:
    """Ram's column rule, applied once when a layout is stored (sheet_api.build_layout), so every
    tile and every trace later draws the same widths.

    Widths stay as in the file. A column is widened only for a cell whose text does not fit at its
    own size: a word that cannot run on over empty neighbours, or any number (a number is widened
    first, as Excel would show ### instead). It is widened just enough, plus WIDEN_SLACK for the
    other zooms, and to at most WIDEN_TIMES its width and WIDEN_PX more. What still does not fit
    runs on or is drawn smaller (Geom.place). Recorded per sheet:

        "widened": [[column, width in the file, width drawn], ...]
        "shrunk":  [[row, column], ...]   cells drawn smaller or cut at 100 % zoom after widening
    """
    for s in layout["sheets"]:
        s["widened"], s["shrunk"] = [], []
        if s.get("hidden"):
            continue
        g = Geom(s, 1.0)
        want: dict[int, float] = {}
        tight: list[tuple[int, int, int, str]] = []
        for r, cells in g.by_row.items():
            if g.Y[r + 1] == g.Y[r]:
                continue
            for c, sti, t in cells:
                if not t.strip() or (r, c) in g.covered or g.X[c + 1] == g.X[c]:
                    continue
                st = g.styles[sti]
                # most cells are far from their edges: a quick bound on the width before drawing anything
                size = st["size"] * 96 / 72
                if "\n" not in t and not st.get("wrap") and (r, c) not in g.merge:
                    adv = _font(_face(family_of(st["font"]), st["bold"], st["italic"]), round(size * 4) / 4).getlength(t)
                    if adv + 0.2 * size + 2 * PAD_X + 4 <= g.X[c + 1] - g.X[c] - 1:
                        continue
                _, _, how, lack = g.place(r, c, st, t)
                if how == "fit":
                    continue
                tight.append((r, c, sti, t))
                if lack > 0 and (how != "overflow" or is_number(t)) and (r, c) not in g.merge and not st.get("wrap") and "\n" not in t:
                    want[c] = max(want.get(c, 0.0), float(lack))
        for c in sorted(want):
            was = float(s["cols"][c])
            new = round(min(was + want[c] + WIDEN_SLACK, was * WIDEN_TIMES, was + WIDEN_PX), 2)
            if new > was:
                s["cols"][c] = new
                s["widened"].append([c, was, new])
        if tight:
            g = Geom(s, 1.0) if s["widened"] else g
            s["shrunk"] = [[r, c] for r, c, sti, t in tight if g.place(r, c, g.styles[sti], t)[2] in ("shrink", "cut")][:20_000]
    return layout


def tiles_of(g: Geom) -> tuple[int, int]:
    return max(1, -(-g.W // TILE)), max(1, -(-g.H // TILE))


def meta(layout: dict) -> list[dict]:
    """What the viewer needs to lay out scrolling and headers: names and sizes. No cell text."""
    out = []
    for i, s in enumerate(layout["sheets"]):
        if s.get("hidden"):
            continue
        cols, rows = list(s["cols"]), list(s["rows"])
        for c in s.get("hidden_cols", []):
            if c < len(cols):
                cols[c] = 0
        for r in s.get("hidden_rows", []):
            if r < len(rows):
                rows[r] = 0
        out.append({"no": i + 1, "name": s["name"], "cols": cols, "rows": rows, "freeze": s.get("freeze", [0, 0])})
    return out


# ---------------------------------------------------------------------------- the number index
def digits(t: str) -> str:
    return re.sub(r"\D", "", t)


def numbers(layout: dict) -> list[tuple[int, int, int, str]]:
    """(sheet number from 1, row, column, digits) of every number shown with MIN_DIGITS or more
    digits. This is all the index holds: enough to find which sheet a leak shows, no more."""
    out = []
    for i, s in enumerate(layout["sheets"]):
        if s.get("hidden"):
            continue
        hr, hc = set(s.get("hidden_rows", [])), set(s.get("hidden_cols", []))
        for r, c, _, text in s["cells"]:
            if r in hr or c in hc or "\n" in text or not re.fullmatch(r"[\s$€£(+-]*\d[\d,.\s]*[)%x]?\s*", text):
                continue
            d = digits(text)
            if MIN_DIGITS <= len(d) <= 18:
                out.append((i + 1, r, c, d))
    return out


# ---------------------------------------------------------------------------- reading a leak
@dataclass
class Evidence:
    """What one leak says about every choice it shows. A yes adds q/2 to a person's score, a no takes q/2 away."""
    ok: bool
    reason: str = ""
    at: tuple = (0, 0)
    rows: tuple = (0, 0)
    cols: tuple = (0, 0)
    blur: float = 0.0
    qx: np.ndarray | None = None        # rows x cols
    qy: np.ndarray | None = None        # rows
    choices: int = 0


def _gray(a: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(to_u8(a), cv2.COLOR_RGB2GRAY).astype(np.float32)


def _blur(a, s):
    return a if s <= 0 else cv2.GaussianBlur(a, (0, 0), s)


def _fit(L, R):
    """The leak with its brightness and contrast matched to the reference, per colour. Uses only the
    mean and spread, so it does not care that things sit a fraction of a pixel off."""
    gain = np.maximum(L.std((0, 1)) / np.maximum(R.std((0, 1)), 1e-3), 0.2)
    return (L - L.mean((0, 1))) / gain + R.mean((0, 1))


def _weigh(q: np.ndarray, energy: np.ndarray) -> np.ndarray:
    """Raw readings to the weight each choice gets in the score. On a clean copy 2q/energy is +1 or
    -1; on a damaged one it is +a or -a plus noise. Both are estimated from the second and fourth
    moments, and each choice counts by its log-likelihood ratio, clipped. Worked out from the leak
    alone, never from a person's choices."""
    w = np.zeros(q.shape, np.float32)
    ok = energy > 0
    if ok.sum() < 4:
        return w
    u = 2 * q[ok] / energy[ok]
    med = float(np.median(np.abs(u)))
    if med <= 0:
        return w
    u = np.clip(u / med, -4, 4)
    m2, m4 = float((u ** 2).mean()), float((u ** 4).mean())
    a = max(0.0, (3 * m2 * m2 - m4) / 2) ** 0.25
    var = max(m2 - a * a, 1e-3)
    if ok.sum() < 8:
        a, var = 1.0, 1.0
    w[ok] = np.clip(max(a / var, 0.15) * u, -6, 6)
    return w


def measure(leak: np.ndarray, g: Geom, pad: Pad | None, at: tuple[int, int]) -> Evidence:
    """Measure every choice a leak shows. The leak must already be at the sheet's scale, with its
    top left corner at `at` to within a pixel. Nothing here looks at any person's choices."""
    lh, lw = leak.shape[:2]
    L = leak.astype(np.float32)
    tries = []
    for oy in (-1, 0, 1):
        for ox in (-1, 0, 1):
            x, y = at[0] + ox, at[1] + oy
            if x < 0 or y < 0 or x + lw > g.W or y + lh > g.H:
                continue
            R = neutral(g, (x, y, x + lw, y + lh), pad)
            tries.append((float(((_fit(L, R) - R) ** 2).mean()), x, y, R))
    if not tries:
        return Evidence(False, "the picture runs past the sheet")
    _, x, y, R0 = min(tries, key=lambda t: t[0])
    reg = (x, y, x + lw, y + lh)

    def edges(a):
        m = a.mean(-1)
        return float(np.abs(np.diff(m, axis=0)).mean() + np.abs(np.diff(m, axis=1)).mean())

    best = None
    for s in (0, 0.4, 0.7, 1.0, 1.3, 1.6, 2.0, 2.5):
        Rb = _blur(R0, s)
        Ls = _fit(L, Rb)
        err = abs(edges(Ls) - edges(Rb))
        if best is None or err < best[0]:
            best = (err, s, Ls - Rb)
    _, s, D = best
    Dm = _blur(D, s)                                   # matched filter: the same as blurring every template

    rows, cols = g.rows_in(y, y + lh), g.cols_in(x, x + lw)
    base = draw(g, reg, pad, Flat(0, 0, g.ncols))
    step_x = draw(g, reg, pad, Flat(1, 0, g.ncols)) - base
    step_y = draw(g, reg, pad, Flat(0, 1, g.ncols)) - base
    Px, Py = (Dm * step_x).sum(-1), (Dm * step_y).sum(-1)
    Ex, Ey = (step_x ** 2).sum(-1), (step_y ** 2).sum(-1)
    qx, ex = np.zeros((len(rows), len(cols)), np.float32), np.zeros((len(rows), len(cols)), np.float32)
    qy, ey = np.zeros(len(rows), np.float32), np.zeros(len(rows), np.float32)
    for i, r in enumerate(rows):
        b, d = max(0, int(g.Y[r]) - y), min(lh, int(g.Y[r + 1]) - y)
        if d <= b:
            continue
        qy[i], ey[i] = Py[b:d].sum(), Ey[b:d].sum()
        for j, c in enumerate(cols):
            a, cc = max(0, int(g.X[c]) - x), min(lw, int(g.X[c + 1]) - x)
            if cc > a:
                qx[i, j], ex[i, j] = Px[b:d, a:cc].sum(), Ex[b:d, a:cc].sum()
    wx, wy = _weigh(qx, ex), _weigh(qy, ey)
    return Evidence(True, at=(x, y), rows=(rows.start, rows.stop), cols=(cols.start, cols.stop), blur=s, qx=wx, qy=wy,
                    choices=int((wx != 0).sum() + (wy != 0).sum()))


def score(ev: Evidence, people: list) -> np.ndarray:
    """z for each person (Choices). For anyone who did not make the leak, P(z >= t) <= exp(-t*t/2)."""
    (r0, r1), (c0, c1) = ev.rows, ev.cols
    total = np.zeros(len(people))
    norm = float(np.sqrt((ev.qx.astype(np.float64) ** 2).sum() + (ev.qy.astype(np.float64) ** 2).sum()))
    if norm <= 0:
        return total
    for k, p in enumerate(people):
        t = 0.0
        for i, r in enumerate(range(r0, r1)):
            nx, ny = p.row(r)
            t += float(((nx[c0:c1] - 0.5) * ev.qx[i]).sum()) + (ny - 0.5) * float(ev.qy[i])
        total[k] = t / (norm / 2)
    return total


def place_by_search(leak: np.ndarray, g: Geom, pad: Pad | None, min_match: float = 0.5) -> tuple[int, int, float] | None:
    """Where a same-scale leak sits on a sheet, by sliding it over the whole neutral drawing. Only
    for sheets small enough to draw whole; look-alike regions can fool it, in which case the score
    that follows names nobody."""
    lh, lw = leak.shape[:2]
    if g.W * g.H > MAX_SEARCH_PIXELS or lh > g.H or lw > g.W:
        return None
    whole = _gray(neutral(g, (0, 0, g.W, g.H), pad))
    res = cv2.matchTemplate(whole, _gray(leak), cv2.TM_CCOEFF_NORMED)
    _, hi, _, (x, y) = cv2.minMaxLoc(res)
    return (x, y, float(hi)) if hi >= min_match else None


def refine(leak: np.ndarray, g: Geom, pad: Pad | None, rel: float, dx: float, dy: float, win: int = 8):
    """Bring the leak to the sheet's scale (trying scales close to `rel`, sheet px per leak px) and
    slide it within `win` px of the voted place (dx, dy). Look-alike rows elsewhere are never in
    the search. Returns (x, y, match, leak at sheet scale) or None."""
    best = None
    h, w = leak.shape[:2]
    for sc in rel * (1 + np.linspace(-0.012, 0.012, 13)):
        size = (max(8, round(w * sc)), max(8, round(h * sc)))
        L = leak if abs(sc - 1) < 0.002 else cv2.resize(leak, size, interpolation=cv2.INTER_CUBIC if sc > 1 else cv2.INTER_AREA)
        x0, y0 = round(dx) - win, round(dy) - win
        xa, ya = max(0, x0), max(0, y0)
        xb, yb = min(g.W, x0 + L.shape[1] + 2 * win), min(g.H, y0 + L.shape[0] + 2 * win)
        if xb - xa < L.shape[1] or yb - ya < L.shape[0]:
            continue
        area = _gray(neutral(g, (xa, ya, xb, yb), pad))
        res = cv2.matchTemplate(area, _gray(L), cv2.TM_CCOEFF_NORMED)
        _, hi, _, (px_, py_) = cv2.minMaxLoc(res)
        if best is None or hi > best[2]:
            best = (xa + px_, ya + py_, float(hi), L)
    return best


# ---------------------------------------------------------------------------- reading numbers, and the vote
# The numbers in a leak are read by Tesseract in the sandboxed document service, never in the API:
# ocr.py (the reader and its settings) and convert.read_numbers (the job). This file only votes on them.


def cell_point(g1: Geom, r: int, c: int) -> tuple[float, float] | None:
    """Right edge and middle of a cell's text on the sheet at scale 1 (CSS px)."""
    hit = next(((st, t) for cc, st, t in g1.by_row.get(r, ()) if cc == c), None)
    if not hit or not hit[1]:
        return None
    placed, _ = g1.text_place(r, c, g1.styles[hit[0]], hit[1])
    if not placed:
        return None
    m, x, y = placed[0]
    return float(x + m.shape[1] - 1), float(y + m.shape[0] / 2)


@dataclass
class Vote:
    sheet: object                 # whatever key the hits were grouped by
    scale: float                  # CSS px of the sheet per leak px
    dx: float
    dy: float
    agree: int
    runner_up: int


def vote(words, hits: dict, min_agree: int = 5, seed: int = 0, consider: int = 10) -> Vote | None:
    """Which sheet do the numbers in a leak agree on, and where?

    words  [(digits, x, y)] read from the leak
    hits   {sheet key: [(digits, x, y)]} cell points at scale 1 for every indexed number that
           matches one of the words, grouped by sheet
    Two matches on one sheet fix a scale and a position; the matches that agree with it are
    counted. A sheet wins only with min_agree agreeing numbers and twice the runner-up."""
    by_digits: dict = {}
    for d, x, y in words:
        by_digits.setdefault(d, []).append((x, y))
    rng = np.random.default_rng(seed)
    scored = []
    ranked = sorted(hits.items(), key=lambda kv: -len(kv[1]))[:consider]
    for key, cells in ranked:
        h = np.array([(lx, ly, cx, cy) for d, cx, cy in cells for lx, ly in by_digits.get(d, ())], np.float64)
        if len(h) < 2:
            scored.append((len(h), key, None))
            continue
        best = (0, None)
        for _ in range(min(300, len(h) * (len(h) - 1))):
            i, j = rng.choice(len(h), 2, replace=False)
            dl, ds = np.hypot(*(h[i, :2] - h[j, :2])), np.hypot(*(h[i, 2:] - h[j, 2:]))
            if dl < 30 or ds < 15:
                continue
            s = ds / dl
            if not 0.1 < s < 4.0:
                continue
            t = h[i, 2:] - s * h[i, :2]
            ok = np.abs(h[:, :2] * s + t - h[:, 2:]).max(1) < 6 * max(1.0, s)
            n = len({(round(a), round(b)) for a, b in h[ok, 2:]})          # distinct cells, not repeats of one
            if n > best[0]:
                A = np.zeros((2 * int(ok.sum()), 3))
                A[0::2, 0], A[0::2, 1], A[1::2, 0], A[1::2, 2] = h[ok, 0], 1, h[ok, 1], 1
                best = (n, np.linalg.lstsq(A, h[ok, 2:].reshape(-1), rcond=None)[0])
        scored.append((best[0], key, best[1]))
    scored.sort(key=lambda v: -v[0])
    if not scored or scored[0][2] is None:
        return None
    n, key, (s, dx, dy) = scored[0]
    second = scored[1][0] if len(scored) > 1 else 0
    if n < min_agree or n < 2 * second:
        return None
    return Vote(key, float(s), float(dx), float(dy), int(n), int(second))


def nearest_scale(s: float) -> float | None:
    """The scale the viewer draws at that is closest to s, if within 4%."""
    all_ = sorted({z * r / 100 for z in ZOOMS for r in RATIOS})
    best = min(all_, key=lambda v: abs(v - s))
    return best if abs(best - s) / best < 0.04 else None


def scales() -> list[float]:
    return sorted({z * r / 100 for z in ZOOMS for r in RATIOS})


@dataclass
class Reading:
    """The answer of a sheet trace."""
    ok: bool
    code: str | None = None
    reason: str = ""
    z: float = 0.0
    runner_up: float = 0.0
    sheet_no: int | None = None
    at: tuple | None = None
    scale: float | None = None
    choices: int = 0
    how: str = ""
    tried: list = field(default_factory=list)


def name(ev: Evidence, key: bytes, codes: list[str], sheet_no: int, ncols: int) -> tuple[str | None, float, float]:
    """(code named or None, best z, next best z) among the codes of people who opened the file."""
    if not ev.ok or not codes:
        return None, 0.0, 0.0
    z = score(ev, [Choices(key, c, sheet_no, ncols) for c in codes])
    order = np.argsort(-z)
    best = float(z[order[0]])
    second = float(z[order[1]]) if len(z) > 1 else 0.0
    return (codes[int(order[0])] if best >= Z_NAME else None), best, second


_HEX = re.compile(r"#[0-9a-f]{6}")


def load(data: bytes) -> dict:
    """Parse a stored layout and check every field. The layout was written by the document service,
    which opens files strangers chose, so the API trusts none of it: wrong types, sizes out of
    range or anything unexpected is an error, and the file is then shown as pages."""
    layout = json.loads(data)
    if not isinstance(layout, dict) or layout.get("v") != 1 or not isinstance(layout.get("sheets"), list) or not 1 <= len(layout["sheets"]) <= 60:
        raise ValueError("unknown sheet layout")
    total = 0

    def num(v, lo, hi):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            raise ValueError("bad number in sheet layout")
        return v

    def colour(v):
        if v is not None and not (isinstance(v, str) and _HEX.fullmatch(v)):
            raise ValueError("bad colour in sheet layout")
        return v

    out = []
    for s in layout["sheets"]:
        cols, rows = [float(num(v, 0, 4000)) for v in s["cols"]], [float(num(v, 0, 4000)) for v in s["rows"]]
        if not 1 <= len(cols) <= 1000 or not 1 <= len(rows) <= 60_000:
            raise ValueError("sheet too large")
        styles = []
        for st in s["styles"]:
            borders = [None if b is None else [int(num(b[0], 1, 3)), colour(b[1])] for b in st["borders"]]
            if len(borders) != 4 or st["align"] not in ("left", "right", "center") or st["valign"] not in ("top", "middle", "bottom"):
                raise ValueError("bad style in sheet layout")
            styles.append({"font": str(st["font"])[:60], "size": float(num(st["size"], 1, 200)), "bold": st["bold"] is True,
                           "italic": st["italic"] is True, "color": colour(st["color"]) or "#000000", "fill": colour(st["fill"]),
                           "align": st["align"], "valign": st["valign"], "wrap": st["wrap"] is True, "borders": borders})
        cells = []
        for r, c, sti, text in s["cells"]:
            if not (isinstance(text, str) and len(text) <= 2000):
                raise ValueError("bad cell in sheet layout")
            cells.append([int(num(r, 0, len(rows) - 1)), int(num(c, 0, len(cols) - 1)), int(num(sti, 0, len(styles) - 1)), text])
        total += len(cells)
        if total > 1_500_000:
            raise ValueError("sheet too large")
        merges = [[int(num(m[0], 0, len(rows) - 1)), int(num(m[1], 0, len(cols) - 1)), int(num(m[2], 1, 60_000)), int(num(m[3], 1, 1000))]
                  for m in s.get("merges", [])][:20_000]
        widened = [[int(num(w[0], 0, len(cols) - 1)), float(num(w[1], 0, 4000)), float(num(w[2], 0, 4000))] for w in s.get("widened", [])][:1000]
        shrunk = [[int(num(x[0], 0, len(rows) - 1)), int(num(x[1], 0, len(cols) - 1))] for x in s.get("shrunk", [])][:20_000]
        out.append({"name": str(s["name"])[:100], "hidden": s.get("hidden") is True, "cols": cols, "rows": rows,
                    "hidden_cols": [int(num(c, 0, 999)) for c in s.get("hidden_cols", [])], "hidden_rows": [int(num(r, 0, 59_999)) for r in s.get("hidden_rows", [])],
                    "merges": merges, "freeze": [int(num(s.get("freeze", [0, 0])[0], 0, 200)), int(num(s.get("freeze", [0, 0])[1], 0, 50))],
                    "styles": styles, "cells": cells, "widened": widened, "shrunk": shrunk})
    return {"v": 1, "sheets": out}


def png(a: np.ndarray) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(a).save(buf, "PNG", compress_level=1)
    return buf.getvalue()
