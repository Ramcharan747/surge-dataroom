"""Second watermark layer: survives JPEG, resizing and photo-like distortion.

Uses Adobe's TrustMark (MIT). The page is cut into tiles of about 306 x 264 px and each tile
carries the whole payload, so a leak needs only one or two tiles to be read.

Payload is 61 bits: the 40-bit view code plus 21 check bits (HMAC with our secret), on top of
TrustMark's own error correction. A tile whose check bits fail is ignored, so noise is never
turned into a name.

This layer is slow (about 2 s per page on CPU), so it is built ahead of time into a spare copy
of each document. The fast layers in mark.py are added on top when a page is served.
"""
from __future__ import annotations

import hashlib
import hmac
from functools import lru_cache

import numpy as np
from PIL import Image

from .mark import B32

TILE_W, TILE_H, CHECK_BITS = 306, 264, 21


@lru_cache(maxsize=1)
def _model():
    # Threads per worker: the worker service has a CPU quota (CPUQuota=300%) and up to two mark
    # workers (jobs.POOLS). PyTorch's default of one thread per core (6) oversubscribed that quota so badly that a
    # page took ~100 s instead of ~4 s (measured 15 Nov 2026). VDR_MARK_THREADS overrides.
    import os
    import torch
    torch.set_num_threads(int(os.environ.get("VDR_MARK_THREADS", "3")))
    try:
        torch.set_num_interop_threads(1)
    except RuntimeError:
        pass
    from trustmark import TrustMark
    tm = TrustMark(verbose=False, model_type="P", encoding_type=TrustMark.Encoding.BCH_5, loadRemover=False)   # the remover is never used
    assert tm.schemaCapacity() == 40 + CHECK_BITS
    return tm


def _payload(code: str, key: bytes) -> str:
    bits = "".join(format(B32.index(ch), "05b") for ch in code)
    mac = int.from_bytes(hmac.new(key, b"robust:" + code.encode(), hashlib.sha256).digest()[:3], "big")
    return bits + format(mac >> (24 - CHECK_BITS), f"0{CHECK_BITS}b")


def _code_of(payload: str, key: bytes) -> str | None:
    if len(payload) < 40 + CHECK_BITS or set(payload) - {"0", "1"}:
        return None
    code = "".join(B32[int(payload[k:k + 5], 2)] for k in range(0, 40, 5))
    return code if hmac.compare_digest(_payload(code, key), payload[:40 + CHECK_BITS]) else None


def tiles(h: int, w: int) -> list[tuple[int, int, int, int]]:
    cols, rows = max(1, round(w / TILE_W)), max(1, round(h / TILE_H))
    xs = [round(w * k / cols) for k in range(cols + 1)]
    ys = [round(h * k / rows) for k in range(rows + 1)]
    return [(xs[i], ys[j], xs[i + 1], ys[j + 1]) for j in range(rows) for i in range(cols)]


# A tile counts as changed for real (a redaction box, an edited line) when more than CHANGED_SHARE of its
# pixels moved by more than CHANGED_LEVEL; then it is marked again from nothing. A tile that only shifted a
# little (a redacted page is redrawn as a picture, which moves every edge by a few levels) keeps the mark
# it had: the mark is a pattern added to the page, so it is added again to the new pixels. Measured
# 15 Nov 2026: reads exactly as well as marking the whole page, as is, after JPEG 70 and 50 and at 0.6 scale.
CHANGED_LEVEL, CHANGED_SHARE = 48, 0.02


def embed(page: np.ndarray, code: str, key: bytes, base: np.ndarray | None = None, before: np.ndarray | None = None) -> np.ndarray:
    """page: clean H x W x 3 uint8 render. Returns the base image for one person's copy.

    With `base` (this copy's base image of the previous version's page) and `before` (that page's
    clean render): a tile whose pixels did not change is taken from `base` as it is; one that changed
    only a little gets base's mark added to its new pixels; only a tile that really changed is marked
    from nothing. A redaction or edit marks a few tiles, not 24."""
    tm, payload = _model(), _payload(code, key)
    reuse = base is not None and before is not None and base.shape == page.shape == before.shape
    out = base.copy() if reuse else page.copy()
    for x0, y0, x1, y1 in tiles(*page.shape[:2]):
        new = page[y0:y1, x0:x1]
        if reuse:
            old = before[y0:y1, x0:x1]
            if np.array_equal(new, old):
                continue
            moved = np.abs(new.astype(np.int16) - old.astype(np.int16))
            if (moved.max(axis=2) > CHANGED_LEVEL).mean() <= CHANGED_SHARE:
                mark = base[y0:y1, x0:x1].astype(np.int16) - old.astype(np.int16)
                out[y0:y1, x0:x1] = np.clip(new.astype(np.int16) + mark, 0, 255).astype(np.uint8)
                continue
        marked = tm.encode(Image.fromarray(new), payload, MODE="binary").convert("RGB")
        out[y0:y1, x0:x1] = np.asarray(marked.resize((x1 - x0, y1 - y0)) if marked.size != (x1 - x0, y1 - y0) else marked)
    return out


def read(image: np.ndarray, key: bytes) -> tuple[str | None, int, int]:
    """image: a full page, already lined up with the clean page (same size). Returns
    (code or None, tiles that agreed, tiles in the page)."""
    tm, votes, boxes = _model(), {}, tiles(*image.shape[:2])
    for x0, y0, x1, y1 in boxes:
        secret, present, _ = tm.decode(Image.fromarray(image[y0:y1, x0:x1]), MODE="binary")
        code = _code_of(secret, key) if present else None
        if code:
            votes[code] = votes.get(code, 0) + 1
    if not votes:
        return None, 0, len(boxes)
    best = max(votes, key=votes.get)
    return best, votes[best], len(boxes)
