"""Leak-tracing mark for rendered page images.

Every page image a person is served carries two layers:

1. A faint visible line (their email, the view code, the time), tiled across the page.
2. A dot code in the blue channel only: the 40-bit view code plus 24 check bits, in a
   10 x 10 cell tile that repeats every 70 px. Any crop bigger than one tile holds a full copy.

The check bits are an HMAC with a server secret, so a code cannot be forged and a misread
is reported as unreadable instead of naming the wrong person.

Reading is non-blind: we hold the clean render, find where the leaked crop sits on it,
subtract, and read what is left. Grey changes (the visible line, mild compression) cancel
out because the dots only ever move the blue channel.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from functools import lru_cache

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

B32 = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
P, N, DELTA = 7, 10, 10  # cell pitch in px, cells per tile side, blue-channel step


def new_code() -> str:
    return "".join(secrets.choice(B32) for _ in range(8))


def _bits(code: str, key: bytes) -> list[int]:
    out = [(B32.index(ch) >> k) & 1 for ch in code for k in range(4, -1, -1)]
    mac = hmac.new(key, code.encode(), hashlib.sha256).digest()[:3]
    return out + [(b >> k) & 1 for b in mac for k in range(7, -1, -1)]


def tile(code: str, key: bytes) -> np.ndarray:
    """10 x 10 cells: row 0 and column 0 are solid (alignment), an 8 x 8 block carries the
    64 bits, and the last row and column are inverted copies so no other line is ever solid."""
    t = np.zeros((N, N), np.uint8)
    t[0, :] = 1
    t[:, 0] = 1
    t[1:9, 1:9] = np.array(_bits(code, key), np.uint8).reshape(8, 8)
    t[1:9, 9] = 1 - t[1:9, 1]
    t[9, 1:9] = 1 - t[1, 1:9]
    t[9, 9] = 0
    return t


def _dot_mask(h: int, w: int, code: str, key: bytes) -> np.ndarray:
    """True where a dot sits: a 2 x 2 px square at (3 + 7c, 3 + 7r) for every cell that is on."""
    rows, cols = max(0, (h - 5) // P + 1), max(0, (w - 5) // P + 1)
    cells = np.tile(tile(code, key), (rows // N + 1, cols // N + 1))[:rows, :cols].astype(bool)
    m = np.zeros((h, w), bool)
    ys, xs = 3 + P * np.arange(rows), 3 + P * np.arange(cols)
    for dy in (0, 1):
        for dx in (0, 1):
            m[np.ix_(ys + dy, xs + dx)] |= cells
    return m


def _text_mask(h: int, w: int, label: str, size: int = 15, scale: float = 1.0) -> np.ndarray:
    """Coverage 0..1 of the tiled, slanted visible line plus a fine line along top and bottom.
    `scale` is the page width over 1224: on a page sent at twice the pixels the line is drawn twice
    as large, so it stays the same size on the screen. At 1.0 this is the mask every 1224 px page
    has always carried."""
    k = lambda v: v if scale == 1.0 else max(1, round(v * scale))          # noqa: E731
    font = ImageFont.load_default(size=size if scale == 1.0 else round(size * scale * 2) / 2)
    side = int(np.hypot(h, w)) + k(80)
    im = Image.new("L", (side, side), 0)
    d = ImageDraw.Draw(im)
    step = int(d.textlength(label, font=font)) + k(80)
    for row, y in enumerate(range(0, side, k(96))):
        for x in range(-(row % 3) * step // 3, side, step):
            d.text((x, y), label, fill=255, font=font)
    im = im.rotate(19.5, resample=Image.BICUBIC)
    top, left = (side - h) // 2, (side - w) // 2
    m = np.asarray(im, np.float32)[top:top + h, left:left + w] / 255.0
    edge = Image.new("L", (w, h), 0)
    de, small = ImageDraw.Draw(edge), ImageFont.load_default(size=10 if scale == 1.0 else round(10 * scale * 2) / 2)
    line = (label + "   ") * (w // max(40, int(de.textlength(label + "   ", font=small))) + 2)
    de.text((k(8), k(3)), line, fill=255, font=small)
    de.text((k(8), h - k(14)), line, fill=255, font=small)
    return np.maximum(m, np.asarray(edge, np.float32) / 255.0 * 4.0)  # edge lines are drawn stronger


@lru_cache(maxsize=6)
def _line_step(h: int, w: int, label: str, opacity: float, scale: float) -> np.ndarray:
    """How far the visible line moves each pixel, 0..89 of 255. Drawing and turning the label is
    three quarters of the cost of marking a page and depends only on the label and the page size,
    so it is made once per visit and size and kept (measured 13 Nov: 1.16 s a page down to 0.18 s
    at 2448 px, same pixels)."""
    step = np.rint(np.clip(_text_mask(h, w, label, scale=scale) * opacity, 0, 0.35) * 255.0).astype(np.uint8)
    step.setflags(write=False)
    return step


def visible_line(page: np.ndarray, code: str, key: bytes, label: str, opacity: float = 0.05, scale: float = 1.0) -> np.ndarray:
    """The page with the visible line only. Shift each pixel a little darker on light areas and
    lighter on dark ones, by the same amount on all three channels. It reads on any background and
    stays a pure grey change, which is what lets the reader tell it apart from the blue-only dots.
    The line skips dot pixels, so the two layers never interact."""
    h, w = page.shape[:2]
    step = _line_step(h, w, label, float(opacity), float(scale)).astype(np.int16)
    light = page.sum(axis=2, dtype=np.uint16) > 381                     # mean above 127
    delta = np.where(light, -step, step)
    delta[_dot_mask(h, w, code, key)] = 0
    return np.clip(page.astype(np.int16) + delta[..., None], 0, 255).astype(np.uint8)


def dot_layer(page: np.ndarray, code: str, key: bytes) -> np.ndarray:
    """The dot code as a change to add: blue channel only, down on light pixels and up on dark
    ones. The direction is decided from the clean page, which the reader also holds.
    Returned as uint8 with 128 meaning no change, so it can travel as an image."""
    h, w = page.shape[:2]
    m = _dot_mask(h, w, code, key)
    out = np.full((h, w, 3), 128, np.uint8)
    out[..., 2][m] = np.where(page[..., 2][m] >= 128, 128 - DELTA, 128 + DELTA)
    return out


def apply_layer(img: np.ndarray, layer: np.ndarray) -> np.ndarray:
    """What the viewer does in the browser: add the dot layer to the decoded page."""
    return np.clip(img.astype(np.int16) + layer.astype(np.int16) - 128, 0, 255).astype(np.uint8)


def mark_page(page: np.ndarray, code: str, key: bytes, label: str, opacity: float = 0.05, scale: float = 1.0) -> np.ndarray:
    """page: H x W x 3 uint8, the clean render. Returns the image to serve to one viewer.
    The dots keep their 7 px pitch at every page width (finer on a sharper screen, and the smallest
    readable crop stays 77 screen pixels); only the visible line grows with `scale`."""
    return apply_layer(visible_line(page, code, key, label, opacity, scale), dot_layer(page, code, key))


@dataclass
class Reading:
    code: str | None
    ok: bool
    reason: str = ""
    copies: int = 0
    cells: int = 0
    agreement: float = 0.0
    page: int | None = None
    at: tuple[int, int] | None = None
    match: float = 0.0


def read_aligned(leak: np.ndarray, clean: np.ndarray, key: bytes) -> Reading:
    """leak and clean are the same region, pixel for pixel. Returns the code if the check bits pass."""
    d = np.abs(leak.astype(np.int16) - clean.astype(np.int16))
    metric = d[..., 2] - np.maximum(d[..., 0], d[..., 1])      # blue-only change; grey change cancels
    on = metric > DELTA * 0.45
    h, w = on.shape
    if h < P * N or w < P * N:
        return Reading(None, False, "smaller than one copy of the code (70 x 70 px)")
    best, by, bx = -1, 0, 0
    for oy in range(P):
        for ox in range(P):
            s = int(on[oy::P, ox::P].sum())
            if s > best:
                best, by, bx = s, oy, ox
    if best < 20:
        return Reading(None, False, "no dots found")
    g = on[by::P, bx::P]
    rows, cols = np.flatnonzero(g.any(axis=1)), np.flatnonzero(g.any(axis=0))
    g = g[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]           # drop background beyond the page edge
    if g.shape[0] < N or g.shape[1] < N:
        return Reading(None, False, "smaller than one copy of the code (70 x 70 px)")
    ones, total = np.zeros((N, N)), np.zeros((N, N))
    for r in range(N):
        for c in range(N):
            cell = g[r::N, c::N]
            ones[r, c], total[r, c] = cell.sum(), cell.size
    maj = (ones * 2 > total).astype(np.uint8)
    agreement = float((np.maximum(ones, total - ones) / total).mean())
    r0, c0 = np.flatnonzero(maj.all(axis=1)), np.flatnonzero(maj.all(axis=0))
    if len(r0) != 1 or len(c0) != 1:
        return Reading(None, False, "dots could not be aligned", cells=int(g.size), agreement=agreement)
    t = np.roll(maj, (-int(r0[0]), -int(c0[0])), axis=(0, 1))
    bits = t[1:9, 1:9].reshape(-1).tolist()
    code = "".join(B32[int("".join(map(str, bits[k:k + 5])), 2)] for k in range(0, 40, 5))
    ok = _bits(code, key)[40:] == bits[40:]
    return Reading(code if ok else None, ok, "" if ok else "check bits do not match",
                   copies=(g.shape[0] // N) * (g.shape[1] // N), cells=int(g.size), agreement=agreement)


def locate(leak: np.ndarray, page: np.ndarray) -> tuple[int, int, float]:
    """Where a same-scale crop sits on a clean page: (x, y, score 0..1). A crop that runs past the
    page edge is handled by padding the page."""
    lh, lw = leak.shape[:2]
    pad_y, pad_x = lh // 2, lw // 2
    big = cv2.copyMakeBorder(cv2.cvtColor(page, cv2.COLOR_RGB2GRAY), pad_y, pad_y, pad_x, pad_x, cv2.BORDER_CONSTANT, value=255)
    res = cv2.matchTemplate(big.astype(np.float32), cv2.cvtColor(leak, cv2.COLOR_RGB2GRAY).astype(np.float32), cv2.TM_SQDIFF)
    lo, _, at, _ = cv2.minMaxLoc(res)
    return at[0] - pad_x, at[1] - pad_y, 1.0 - float(np.sqrt(lo / (lh * lw))) / 255.0


def trace(leak: np.ndarray, pages: list[np.ndarray], key: bytes) -> Reading:
    """Find which clean page a leaked crop came from, line it up, and read the code."""
    found = []
    for n, page in enumerate(pages, 1):
        lh, lw = leak.shape[:2]
        if lh > page.shape[0] * 1.5 or lw > page.shape[1] * 1.5:
            continue
        found.append((n, *locate(leak, page)))
    if not found:
        return Reading(None, False, "crop is larger than any page")
    found.sort(key=lambda f: -f[3])
    n, x, y, score = found[0]
    # A crop of blank paper matches every page equally. The code still reads; the page is just unknown.
    ambiguous = len(found) > 1 and found[0][3] - found[1][3] < 5e-4
    page, (lh, lw) = pages[n - 1], leak.shape[:2]
    canvas = np.full((lh, lw, 3), 255, np.uint8)                 # parts of the crop beyond the page compare to white
    x0, y0, x1, y1 = max(0, x), max(0, y), min(page.shape[1], x + lw), min(page.shape[0], y + lh)
    if x1 <= x0 or y1 <= y0:
        return Reading(None, False, "crop does not overlap a page", page=n, match=score)
    canvas[y0 - y:y1 - y, x0 - x:x1 - x] = page[y0:y1, x0:x1]
    inside = np.zeros((lh, lw), bool)
    inside[y0 - y:y1 - y, x0 - x:x1 - x] = True
    r = read_aligned(np.where(inside[..., None], leak, canvas), canvas, key)
    r.page, r.at, r.match = (None if ambiguous else n), (None if ambiguous else (x, y)), score
    return r
