"""Marked copies: building a spare ahead of time, serving a page from it, and tracing a leak.

A copy is one person's version of a document. Its base pages carry the robust layer (slow,
built ahead). When a page is served, the fast layers are added on top: the visible line with
the person's email, and the dot code. Both layers carry the same view code.
"""
from __future__ import annotations

import fcntl
import hashlib
import io
import os
import tempfile
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

import cv2
import numpy as np
import pypdfium2 as pdfium
from PIL import Image, ImageCms

from . import mark, robust
from .crypto import Master, decrypt_bytes, encrypt_bytes
from .pipeline import MAX_PIXELS, render_one, render_pdf
from .storage import LocalStore

WIDTH = 1224                                    # US Letter at 144 dpi: the width every copy's robust layer is built at


def _key(copy_id: str, page: int) -> str:
    return f"copies/{copy_id}/{page:04d}.bin"


def _pack(base: np.ndarray, master: Master, aad: str) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(base).save(buf, "WEBP", lossless=True, method=1, quality=0, exact=True)   # lossless: the dot code needs exact pixels; 0.02-0.06 s against 0.13-0.17 s at method 4
    wrapped, blob = encrypt_bytes(buf.getvalue(), master, aad)
    return len(wrapped).to_bytes(2, "big") + wrapped + blob


def build_copy(clean_pdf: Path, copy_id: str, code: str, mark_key: bytes, master: Master, store: LocalStore,
               on_page: Callable[[int], None] | None = None) -> int:
    """Render every page, add the robust layer, encrypt and store. Returns the page count.
    on_page is called after each page so readers can start before the last page is done."""
    n = 0
    for n, page in enumerate(render_pdf(clean_pdf, WIDTH), 1):
        store.put(_key(copy_id, n), _pack(robust.embed(page, code, mark_key), master, f"{copy_id}/{n}"))
        if on_page:
            on_page(n)
    return n


def carry_copy(old_pdf: Path, new_pdf: Path, copy_id: str, code: str, mark_key: bytes, master: Master, store: LocalStore,
               on_page: Callable[[int], None] | None = None, source_id: str | None = None) -> int:
    """Bring a copy of the previous version up to the new one (a redaction, an edit): each page's
    clean render is compared with the previous version's, and only tiles that changed are marked again
    (robust.embed). Same result as build_copy with this code. Returns the page count.

    `source_id` is the copy of the previous version to start from; by default `copy_id` itself (a spare
    carried in place, 035, whose unchanged pages are not even stored again). With another copy (a
    person's own copy carried to a new row, 037) the code must be the source's: an unchanged page is
    the source's stored page sealed again under the new copy (no drawing, no decoding), and a changed
    page is marked from the source's base.

    A page whose drawing is made of exactly the same objects in both versions (same_pages: a redaction
    copies every page it does not redraw object for object) is not drawn at all: its stored base stands.
    Before, every untouched page was drawn twice and compared, about 0.2 to 0.4 s each, and the redacted
    page waited for all the pages before it."""
    src = source_id or copy_id
    in_place = src == copy_id
    same = same_pages(old_pdf, new_pdf)
    old_doc, new_doc = pdfium.PdfDocument(str(old_pdf)), pdfium.PdfDocument(str(new_pdf))
    try:
        count = len(new_doc)
        for n in range(1, count + 1):
            stored = n <= len(old_doc) and store.exists(_key(src, n))
            if n in same and stored:
                if not in_place:
                    _reseal(store, master, src, copy_id, n)
                if on_page:
                    on_page(n)
                continue
            page = render_one(new_doc, n - 1, WIDTH)
            prev = render_one(old_doc, n - 1, WIDTH) if n <= len(old_doc) else None
            old = None
            if prev is not None and prev.shape == page.shape and stored:
                if np.array_equal(prev, page):
                    old = page                       # nothing changed on this page: its stored base stands
                else:
                    old = load_base(store, master, src, n)
            if old is page:
                if not in_place:
                    _reseal(store, master, src, copy_id, n)
            else:
                store.put(_key(copy_id, n), _pack(robust.embed(page, code, mark_key, base=old, before=prev if old is not None else None),
                                                  master, f"{copy_id}/{n}"))
            if on_page:
                on_page(n)
        return count
    finally:
        old_doc.close()
        new_doc.close()


def _reseal(store: LocalStore, master: Master, src: str, dst: str, page: int) -> None:
    """One copy's stored page, unchanged, as another copy's: opened and sealed again under the new copy's
    own key and binding (the stored WebP itself is not decoded). Milliseconds a page."""
    raw = store.get(_key(src, page))
    k = int.from_bytes(raw[:2], "big")
    data = decrypt_bytes(raw[2 + k:], master, raw[2:2 + k], f"{src}/{page}")
    wrapped, blob = encrypt_bytes(data, master, f"{dst}/{page}")
    store.put(_key(dst, page), len(wrapped).to_bytes(2, "big") + wrapped + blob)


def page_prints(path: Path) -> list[str]:
    """A fingerprint of everything each page is drawn from: its own dictionary (contents, resources,
    annotations, boxes, rotation, group), what it inherits from the page tree, and the document's
    optional content settings, followed through every object they reach, stream data included.
    Object numbers are left out, so the same page saved in another file gets the same fingerprint.
    Equal fingerprints mean PDFium is handed the very same drawing, so it draws the same pixels."""
    import pikepdf

    def digest(obj, h, done: dict, path: list) -> None:
        og = obj.objgen if isinstance(obj, pikepdf.Object) and obj.is_indirect else None
        if og is not None:
            if og in path:                                   # a loop back up (an annotation's /P to its page)
                h.update(b"^%d" % (len(path) - path.index(og)))
                return
            if og in done:
                h.update(done[og])
                return
            path.append(og)
            sub = hashlib.sha256()
            _value(obj, sub, done, path)
            path.pop()
            done[og] = sub.digest()
            h.update(done[og])
            return
        _value(obj, h, done, path)

    def _value(obj, h, done, path) -> None:
        if isinstance(obj, pikepdf.Stream):
            h.update(b"S")
            _dict(obj.stream_dict, h, done, path, skip=("/Length",))
            raw = obj.read_raw_bytes()
            h.update(len(raw).to_bytes(8, "big"))
            h.update(raw)
        elif isinstance(obj, pikepdf.Dictionary):
            h.update(b"D")
            _dict(obj, h, done, path)
        elif isinstance(obj, pikepdf.Array):
            h.update(b"A%d" % len(obj))
            for x in obj:
                digest(x, h, done, path)
        else:
            h.update(b"V" + type(obj).__name__.encode() + b":" + repr(obj).encode() + b";")

    def _dict(d, h, done, path, skip=()) -> None:
        for k in sorted(d.keys()):
            if k in skip or k == "/Parent":
                continue
            h.update(k.encode() + b"=")
            digest(d[k], h, done, path)

    out = []
    with pikepdf.open(path) as pdf:
        done: dict = {}
        doc = hashlib.sha256()
        for k in ("/OCProperties", "/AcroForm"):
            if k in pdf.Root:
                doc.update(k.encode())
                digest(pdf.Root[k], doc, done, [])
        for page in pdf.pages:
            h = hashlib.sha256(doc.digest())
            o = page.obj
            for k in ("/Resources", "/MediaBox", "/CropBox", "/Rotate"):    # inherited from the page tree when not on the page
                if k not in o:
                    node = o.get("/Parent")
                    while node is not None and k not in node:
                        node = node.get("/Parent")
                    if node is not None:
                        h.update(b"inherited" + k.encode())
                        digest(node[k], h, done, [])
            digest(o, h, done, [])
            out.append(h.hexdigest())
    return out


def same_pages(old_pdf: Path, new_pdf: Path) -> set[int]:
    """Pages (from 1) drawn from exactly the same objects in both files. Empty if either cannot be read."""
    try:
        a, b = page_prints(old_pdf), page_prints(new_pdf)
    except Exception:  # noqa: BLE001 - then every page is drawn and compared, as before
        return set()
    return {n for n, (x, y) in enumerate(zip(a, b), 1) if x == y}


class BaseMissing(Exception):
    """A copy's page is not in the store: the copy was evicted (copycache.py) or is being built again.
    The API answers "preparing" (202) and asks for the rebuild (059 copy_rebuild)."""

    def __init__(self, copy_id: str):
        super().__init__(f"copy {copy_id} has no stored pages")
        self.copy_id = copy_id


def load_base(store: LocalStore, master: Master, copy_id: str, page: int) -> np.ndarray:
    try:
        raw = store.get(_key(copy_id, page))
    except FileNotFoundError:
        raise BaseMissing(copy_id) from None
    k = int.from_bytes(raw[:2], "big")
    data = decrypt_bytes(raw[2 + k:], master, raw[2:2 + k], f"{copy_id}/{page}")
    return np.asarray(Image.open(io.BytesIO(data)).convert("RGB"))


THUMB_W = 176                                   # shown at 88 px; about a seventh of the page width, too small to read


def thumbnail(store: LocalStore, master: Master, copy_id: str, page: int, width: int = THUMB_W) -> bytes:
    img = Image.fromarray(load_base(store, master, copy_id, page))
    img = img.resize((width, round(img.height * width / img.width)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "WEBP", quality=70, method=4)
    return buf.getvalue()


def _thumb_key(copy_id: str, version: int, page: int) -> str:
    return f"copies/{copy_id}/thumbs/v{version}/{page:04d}.bin"


def page_thumb(store: LocalStore, master: Master, copy_id: str, version: int, page: int) -> bytes:
    """The page rail's picture of one page of a copy, made once per copy, version and page and kept
    encrypted beside the copy (and for a while in memory), as file_card is. It carries nothing of the
    visit (no visible mark, no time), so it is the same for every visit of this person to this version.
    Decoding the stored page, resizing and encoding took 25 to 90 ms a page on every request before;
    from memory or the store it is under 1 ms (measured on the live server, 16 Nov 2026)."""
    key = _thumb_key(copy_id, version, page)

    def make():
        if store.exists(key):
            try:
                return _open(store.get(key), master, key)
            except Exception:                    # unreadable (a changed key, a torn write): make it again
                pass
        data = thumbnail(store, master, copy_id, page)
        store.put(key, _seal(data, master, key))
        return data
    return _thumbs.get(("thumb", copy_id, version, page), make)


CARD_W = 240                                    # the grid view's card; body text at this width is a grey blur


def file_card(store: LocalStore, master: Master, file_id: str, version: int, copy_id: str, rendition: str | None = None) -> bytes:
    """The first page of a file for the grid view, made once per version (and per branch rendition: a
    branch's card is drawn from a copy of its own rendition and kept apart from main's) and kept encrypted."""
    key = f"thumbs/{file_id}/v{version}.bin" if rendition is None else f"thumbs/{file_id}/r{rendition}.bin"
    if store.exists(key):
        return _open(store.get(key), master, key)
    data = thumbnail(store, master, copy_id, 1, CARD_W)
    store.put(key, _seal(data, master, key))
    return data


def _seal(data: bytes, master: Master, aad: str) -> bytes:
    wrapped, blob = encrypt_bytes(data, master, aad)
    return len(wrapped).to_bytes(2, "big") + wrapped + blob


def _open(raw: bytes, master: Master, aad: str) -> bytes:
    k = int.from_bytes(raw[:2], "big")
    return decrypt_bytes(raw[2 + k:], master, raw[2:2 + k], aad)


def _decode(data: bytes) -> np.ndarray:
    return np.asarray(Image.open(io.BytesIO(data)).convert("RGB"))


def decode(data: bytes) -> np.ndarray:
    """A served page as the browser draws it."""
    return _decode(data)


def serve_page(store: LocalStore, master: Master, copy_id: str, page: int, code: str, mark_key: bytes, label: str) -> np.ndarray:
    """The image one person is shown: their copy's base page plus the visible line and dot code."""
    return mark.mark_page(load_base(store, master, copy_id, page), code, mark_key, label)


# ------------------------------------------------------------------ pages at the screen's own resolution
# A page stretched from 1224 px onto a 1920 px wide Retina column is soft, and a screenshot of it is
# no longer pixel for pixel what we sent. So the viewer asks for the page at exactly the number of
# screen pixels it will cover, and gets it in full-width strips as they scroll into view.
#
# - Widths come from a ladder (every 64 px), so readers share clean renders and the viewer lays the
#   page out at exactly that many device pixels; nothing is resampled.
# - The slow robust layer is never rebuilt: it stays in the person's 1224 px copy, and what it added
#   is scaled up onto the sharp render. TrustMark itself works at 256 px and scales its change to
#   the image, so this is how the layer is meant to be applied. Reading stays at 1224.
# - What was sent is not stored. It is fully decided by (file version, page, width, copy, code,
#   label), so that recipe is logged with a hash of the pixels and the page is rebuilt when a leak
#   is traced. If a library upgrade ever changes a render, the hash stops matching and the dot code
#   is not trusted for that visit; the robust layer still names the person.
STEP, MIN_W, MAX_W = 64, 768, 4864              # 4864 px across a Letter page is about 570 dpi
STRIP_H = 1024                                  # rows per strip
PRINT_W = 1728                                  # downloads: 203 dpi on Letter
RECIPE = 1                                      # bump when the way a sent page is built changes


def on_ladder(w: int) -> bool:
    return MIN_W <= w <= MAX_W and w % STEP == 0


def strips(h: int) -> list[tuple[int, int]]:
    """Row ranges of a page h px tall. A last strip under 64 rows is joined to the one above."""
    ys = list(range(0, h, STRIP_H)) + [h]
    if len(ys) > 2 and ys[-1] - ys[-2] < 64:
        del ys[-2]
    return list(zip(ys[:-1], ys[1:]))


class _Shared:
    """Arrays the API's processes share for a short while, in memory (/dev/shm), so a page whose four
    strips land on two different API processes is built once, not once per process (it cost 0.3 to
    1.5 s of CPU each time). One builder per key across processes (a file lock); the others wait and
    read what it wrote. Files live TTL seconds and the whole is held under CAP bytes. The directory is
    the service's own (mode 700); the arrays are what the API holds in memory anyway."""
    TTL = 120

    def __init__(self, root: str, cap: int):
        self.root, self.cap, self.ok, self.last_sweep = Path(root), cap, False, 0.0
        if cap <= 0:
            return
        try:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.ok = os.access(self.root, os.W_OK)
        except OSError:
            self.ok = False

    def get(self, key, make):
        h = hashlib.sha256(repr(key).encode()).hexdigest()[:40]
        path, lock = self.root / f"{h}.npy", self.root / f"{h}.lock"
        try:
            fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
        except OSError:
            return make()
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                if path.exists() and time.time() - path.stat().st_mtime < self.TTL:
                    return np.load(path, allow_pickle=False)
            except (OSError, ValueError):
                pass
            value = make()
            if isinstance(value, np.ndarray) and value.dtype != object:
                try:
                    tmp = tempfile.NamedTemporaryFile(dir=self.root, suffix=".part", delete=False)
                    with tmp:
                        np.save(tmp, value, allow_pickle=False)
                    os.replace(tmp.name, path)
                except OSError:
                    pass
            return value
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
            self.sweep()

    def sweep(self):
        """Drop old files, then the oldest until under the cap. At most once every 10 s."""
        now = time.time()
        if now - self.last_sweep < 10:
            return
        self.last_sweep = now
        try:
            files = []
            for f in self.root.iterdir():
                try:
                    st = f.stat()
                except OSError:
                    continue
                if now - st.st_mtime > self.TTL * (2 if f.suffix == ".lock" else 1):
                    f.unlink(missing_ok=True)
                elif f.suffix == ".npy":
                    files.append((st.st_mtime, st.st_size, f))
            total = sum(x[1] for x in files)
            for _, size, f in sorted(files):
                if total <= self.cap:
                    break
                f.unlink(missing_ok=True)
                total -= size
        except OSError:
            pass


class _Cache:
    """A few large arrays, newest kept, bounded by bytes. One maker per key at a time, so the four
    strips of a page asked for together build the page once; with `shared`, once across the API's
    processes too."""

    def __init__(self, cap: int, shared: _Shared | None = None):
        self.cap, self.items, self.size = cap, OrderedDict(), 0
        self.lock, self.making = threading.Lock(), {}
        self.shared = shared if shared is not None and shared.ok else None

    def get(self, key, make):
        with self.lock:
            if key in self.items:
                self.items.move_to_end(key)
                return self.items[key]
            gate = self.making.setdefault(key, threading.Lock())
        with gate:
            with self.lock:
                if key in self.items:
                    return self.items[key]
            value = self.shared.get(key, make) if self.shared is not None else make()
            with self.lock:
                self.items[key] = value
                self.size += _nbytes(value)
                while self.size > self.cap and len(self.items) > 1:
                    _, old = self.items.popitem(last=False)
                    self.size -= _nbytes(old)
                self.making.pop(key, None)
            return value

    def clear(self):
        with self.lock:
            self.items.clear()
            self.size = 0


def _nbytes(v) -> int:
    return v.nbytes if isinstance(v, np.ndarray) else len(v)


_cache = _Cache(int(os.environ.get("VDR_PAGE_CACHE_MB", "300")) * 1024 * 1024,      # per API process
                _Shared(os.environ.get("VDR_SHARED_CACHE", ""), int(os.environ.get("VDR_SHARED_CACHE_MB", "400")) * 1024 * 1024)
                if os.environ.get("VDR_SHARED_CACHE") else None)                        # across them (deploy: /dev/shm/dataroom-pages)
_thumbs = _Cache(int(os.environ.get("VDR_THUMB_CACHE_MB", "16")) * 1024 * 1024)   # page rail pictures, about 5 KB each
_pdfium = threading.Lock()                      # PDFium is not safe to call from two threads at once
# Pages being composed at once in one API process (Package L). A page at 2560 px holds a few hundred MB of
# arrays while it is built and CPU is the limit anyway, so more at once only adds memory: the load test sent
# the API's 40 threads into 3.3 GB per process and the OOM killer at 50 readers on 2 cores. Others wait here.
_builds = threading.BoundedSemaphore(max(1, int(os.environ.get("VDR_PAGE_BUILDS", "2"))))
PAGE_WAIT = float(os.environ.get("VDR_PAGE_WAIT", "8"))      # seconds a viewer's page waits for a turn before "slow down"


class Busy(Exception):
    """Every page build slot of this process stayed taken for PAGE_WAIT seconds: the viewer is told to slow
    down (429, Retry-After) and asks again, instead of holding one of the API's threads, so signing in and
    opening a room are not queued behind page drawing (load test, Package L)."""


_encodes = threading.BoundedSemaphore(max(1, int(os.environ.get("VDR_PAGE_BUILDS", "2"))))    # strips being encoded: the same reason


def render_page(pdf: bytes, page: int, width: int) -> np.ndarray:
    """One page of a clean PDF, exactly `width` px wide; the same pixels pipeline.render_pdf gives."""
    with _pdfium:
        doc = pdfium.PdfDocument(pdf)
        try:
            pg = doc[page - 1]
            pw, ph = pg.get_size()
            scale = width / pw
            if width * ph * scale > MAX_PIXELS:
                raise ValueError(f"Page {page} is too large to draw at {width} px")
            img = pg.render(scale=scale, rev_byteorder=True).to_numpy()
            pg.close()
            return np.ascontiguousarray(img[..., :3])
        finally:
            doc.close()


def clean_render(pdf_key: str, pdf: Callable[[], bytes], page: int, width: int) -> np.ndarray:
    """A clean page at one width, kept in memory for a while and shared by everyone reading that
    version. Never written anywhere. `pdf` is only called when the page is not in memory."""
    return _cache.get(("clean", pdf_key, page, width), lambda: render_page(pdf(), page, width))


def compose(clean: np.ndarray, clean_base: np.ndarray, base: np.ndarray, code: str, mark_key: bytes, label: str,
            dots: bool = True) -> np.ndarray:
    """The page one person is sent at the width of `clean`.

    clean       the page drawn sharp at the width asked for
    clean_base  the same page at 1224, as it was when the copy was built
    base        the person's copy of it (1224, with the robust layer)
    With dots=False the dot code is left out: that is what a crop's dots are read against."""
    page = _robust_page(clean, clean_base, base)
    lined = mark.visible_line(page, code, mark_key, label, scale=page.shape[1] / WIDTH)
    return mark.apply_layer(lined, mark.dot_layer(page, code, mark_key)) if dots else lined


def sent_page(store: LocalStore, master: Master, copy_id: str, session_id: str, page: int, width: int, code: str, mark_key: bytes,
              label: str, pdf_key: str, pdf: Callable[[], bytes], keep: bool = True, shed: bool = False) -> np.ndarray:
    """The whole page as this visit is sent it at `width`. Kept in memory briefly so its strips, and a
    page reopened a moment later, do not build it again. With `shed` (the viewer's page requests), raises
    Busy when no build slot frees within PAGE_WAIT; without it (printing) it waits its turn."""
    def make():
        if not _builds.acquire(timeout=PAGE_WAIT if shed else None):
            raise Busy()
        try:
            img = compose(clean_render(pdf_key, pdf, page, width), clean_render(pdf_key, pdf, page, WIDTH),
                          load_base(store, master, copy_id, page), code, mark_key, label)
        finally:
            _builds.release()
        img.setflags(write=False)
        return img
    return _cache.get(("sent", session_id, page, width, label), make) if keep else make()


def pixel_hash(a: np.ndarray) -> str:
    """A fingerprint of pixels, not of a file: it does not change with the PNG library."""
    return hashlib.sha256(np.ascontiguousarray(a).tobytes()).hexdigest()


def png(a: np.ndarray) -> bytes:
    """Lossless and quick. Level 1 costs a quarter of the CPU of lossless WebP for about 1.7 times the bytes."""
    buf = io.BytesIO()
    with _encodes:
        Image.fromarray(a).save(buf, "PNG", compress_level=1)
    return buf.getvalue()


def webp(a: np.ndarray) -> bytes:
    """What page strips are sent as. Lossless (every pixel exact, so the marks and the leak trace are
    untouched), method 1 at the lowest effort. Measured 15 Nov 2026 on the live server, per strip:
    1280 px wide 149 ms and 540 KB, against PNG level 1 at 63 ms and 871 KB; 2560 px 324 ms and 805 KB
    against 106 ms and 1243 KB. (Method 0 was slower and larger: 290 to 440 ms.) On a slow link the
    bytes are the wait; on a fast one it is about even."""
    buf = io.BytesIO()
    with _encodes:
        Image.fromarray(a).save(buf, "WEBP", lossless=True, method=1, quality=0, exact=True)
    return buf.getvalue()


@dataclass
class Sent:
    """One logged sending of a page at a width other than 1224: enough to build it again."""
    width: int
    label: str
    hashes: dict                                # strip number (or "page") -> pixel hash of what was sent
    recipe: int = RECIPE


class Ref:
    """A page as one visit was sent it, less its dots, built only if tracing gets as far as needing it."""

    def __init__(self, width: int, build: Callable[[], np.ndarray | None]):
        self.width, self._build, self._made, self._value = width, build, False, None

    def get(self) -> np.ndarray | None:
        if not self._made:
            self._value, self._made = self._build(), True
        return self._value


def rebuilt_reference(clean: np.ndarray, clean_base: np.ndarray, base: np.ndarray, code: str, mark_key: bytes, sent: Sent) -> np.ndarray | None:
    """What a crop's dots are read against, for a page sent at any width: the page built again from
    its recipe. None when the rebuilt page is not, pixel for pixel, what the log says was sent."""
    if sent.recipe != RECIPE:
        return None
    page = _robust_page(clean, clean_base, base)
    ref = mark.visible_line(page, code, mark_key, sent.label, scale=page.shape[1] / WIDTH)
    whole = mark.apply_layer(ref, mark.dot_layer(page, code, mark_key))
    bounds = strips(whole.shape[0])
    for k, digest in sent.hashes.items():
        if k == "page":
            part = whole
        elif str(k).isdigit() and int(k) < len(bounds):
            part = whole[bounds[int(k)][0]:bounds[int(k)][1]]
        else:
            return None
        if pixel_hash(part) != digest:
            return None
    return ref


def _robust_page(clean: np.ndarray, clean_base: np.ndarray, base: np.ndarray) -> np.ndarray:
    h, w = clean.shape[:2]
    added = cv2.resize(base.astype(np.int16) - clean_base.astype(np.int16), (w, h), interpolation=cv2.INTER_CUBIC)
    return np.clip(clean.astype(np.int16) + added, 0, 255).astype(np.uint8)


def as_srgb(im: Image.Image) -> np.ndarray:
    """An uploaded image as plain sRGB pixels. A Mac screenshot is tagged with the screen's colour
    space (Display P3); its numbers are converted back so they compare with the pages we sent."""
    icc = im.info.get("icc_profile")
    if icc:
        try:
            im = ImageCms.profileToProfile(im.convert("RGB"), ImageCms.ImageCmsProfile(io.BytesIO(icc)),
                                           ImageCms.createProfile("sRGB"), outputMode="RGB")
        except (ImageCms.PyCMSError, OSError):
            pass                                         # an unreadable profile: use the numbers as they are
    return np.asarray(im.convert("RGB"))


def _features(img: np.ndarray):
    sift = cv2.SIFT_create(nfeatures=6000)
    return sift.detectAndCompute(cv2.cvtColor(img, cv2.COLOR_RGB2GRAY), None)


def _fit_scale(leak_features, page_features) -> np.ndarray | None:
    """A leak-to-page placement from SIFT matches, when the page has enough distinct content for
    the matches to agree (a whole-window screenshot with the app around the page, say)."""
    k1, d1 = leak_features
    k2, d2 = page_features
    if d1 is None or d2 is None or len(k1) < 8 or len(k2) < 8:
        return None
    pairs = cv2.BFMatcher().knnMatch(d1, d2, k=2)
    good = [a for a, b in (p for p in pairs if len(p) == 2) if a.distance < 0.75 * b.distance]
    if len(good) < 20:
        return None
    src = np.float32([k1[g.queryIdx].pt for g in good])
    dst = np.float32([k2[g.trainIdx].pt for g in good])
    m, inl = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=2.0, maxIters=5000, confidence=0.999)
    if m is None or inl is None or int(inl.sum()) < 20 or not 1 / 8 < float(np.hypot(m[0, 0], m[1, 0])) < 8:
        return None
    return m


def _match(small: np.ndarray, page: np.ndarray) -> tuple[int, int, float]:
    """Best position of a same-scale grey image on a grey page (padded with paper), by correlation."""
    lh, lw = small.shape
    big = cv2.copyMakeBorder(page, lh // 2, lh // 2, lw // 2, lw // 2, cv2.BORDER_CONSTANT, value=255)
    res = cv2.matchTemplate(big.astype(np.float32), small.astype(np.float32), cv2.TM_CCOEFF_NORMED)
    _, hi, _, at = cv2.minMaxLoc(res)
    return at[0] - lw // 2, at[1] - lh // 2, float(hi)


def _search_scale(leak_g: np.ndarray, page_g: np.ndarray) -> tuple[float, float] | None:
    """The scale (page px per leak px) at which the whole leak best matches the page.

    A block of text only correlates with the page at its true size, and at that size it pins
    down one place even where single lines repeat. Coarse on a quarter-size page, then finer."""
    def best(scales, f):
        pg = cv2.resize(page_g, None, fx=1 / f, fy=1 / f, interpolation=cv2.INTER_AREA) if f > 1 else page_g
        out = []
        for sc in scales:
            size = (round(leak_g.shape[1] * sc / f), round(leak_g.shape[0] * sc / f))
            if min(size) < 16 or size[0] > pg.shape[1] * 1.5 or size[1] > pg.shape[0] * 1.5:
                continue
            small = cv2.resize(leak_g, size, interpolation=cv2.INTER_AREA)
            if small.std() < 2:                            # blank paper says nothing about scale
                continue
            out.append((_match(small, pg)[2], sc))
        return sorted(out, reverse=True)
    coarse = best(np.geomspace(1 / 5, 4, 56), 4)[:3]
    fine = [r for _, sc in coarse for r in best(sc * np.geomspace(0.94, 1.06, 9), 2)]
    if not fine:
        return None
    score, sc = max(fine)
    return sc, score


def _refine(leak_g: np.ndarray, page_g: np.ndarray, m: np.ndarray) -> np.ndarray:
    """Sub-pixel fit of a leak-to-page placement, so 2 px dots land on their cells."""
    h, w = page_g.shape
    corners = cv2.transform(np.float32([[[0, 0]], [[leak_g.shape[1], 0]], [[0, leak_g.shape[0]]], [[leak_g.shape[1], leak_g.shape[0]]]]), m)[:, 0]
    x0, y0 = [int(max(0, np.floor(v))) for v in corners.min(axis=0)]
    x1, y1 = [int(min(lim, np.ceil(v))) for v, lim in zip(corners.max(axis=0), (w, h))]
    if x1 - x0 < 40 or y1 - y0 < 40:
        return m
    inv = cv2.invertAffineTransform(m)                      # page -> leak
    warp = np.float32(np.hstack([inv[:, :2], (inv[:, :2] @ np.float32([x0, y0]) + inv[:, 2])[:, None]]))
    try:
        _, warp = cv2.findTransformECC(page_g[y0:y1, x0:x1].astype(np.float32), leak_g.astype(np.float32), warp,
                                       cv2.MOTION_AFFINE, (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 100, 1e-6), None, 5)
    except cv2.error:
        return m
    local = cv2.invertAffineTransform(warp)                 # leak -> page, relative to (x0, y0)
    local[:, 2] += (x0, y0)
    return local


def place(leak: np.ndarray, page: np.ndarray, leak_features, page_features=None) -> tuple[np.ndarray, float] | None:
    """Where a leaked image sits on a clean page, at any scale: (leak -> page matrix, match 0..1).

    A real screenshot is never at the scale the page was sent: a Retina screen doubles it, the
    viewer fits the page to the window, and people zoom. The scale is searched by matching the
    whole leak against the page; SIFT points give a second placement for screenshots that show
    the app around the page. Each is fitted to a fraction of a pixel and scored on the page."""
    leak_g, page_g = cv2.cvtColor(leak, cv2.COLOR_RGB2GRAY), cv2.cvtColor(page, cv2.COLOR_RGB2GRAY)
    starts = []
    found = _search_scale(leak_g, page_g)
    if found:
        sc, _ = found
        size = (round(leak.shape[1] * sc), round(leak.shape[0] * sc))
        x, y, _ = _match(cv2.resize(leak_g, size, interpolation=cv2.INTER_AREA if sc < 1 else cv2.INTER_CUBIC), page_g)
        starts.append(np.float32([[size[0] / leak.shape[1], 0, x], [0, size[1] / leak.shape[0], y]]))
    fitted = _fit_scale(leak_features, page_features or _features(page))
    if fitted is not None:
        starts.append(np.float32(fitted))
    best = None
    for m in starts:
        m = _refine(leak_g, page_g, m)
        placed, inside = _warp(leak, m, page.shape[:2])
        if inside.sum() < 24 * 24:
            continue
        a, b = cv2.cvtColor(placed, cv2.COLOR_RGB2GRAY)[inside].astype(np.float32), page_g[inside].astype(np.float32)
        score = float(np.corrcoef(a, b)[0, 1]) if a.std() > 1 and b.std() > 1 else 0.0
        if best is None or score > best[1]:
            best = (m, score)
    return best


def trace_leak(leak: np.ndarray, clean_pages: list[np.ndarray], mark_key: bytes,
               candidates: Callable[[int], Iterable[tuple[str, np.ndarray]]]) -> mark.Reading:
    """Name the copy a leaked image came from.

    1. Find which clean page it is, where it sits and at what scale. A real screenshot is scaled
       (Retina, fit to window, zoom); a pixel-exact crop is placed by plain template matching.
    2. Robust layer: put the leak back, at the page's own scale, onto the clean page and read
       the tiles. This survives JPEG, resizing and photos.
    3. Dot code: read against each visit's page as it was sent; only the right copy passes the
       check bits.

    candidates(page_no) yields (code, page as sent less its dots) for every visit of the document.
    The page is an array, or a Ref that builds it when asked; it may be at any width (see compose).
    The robust layer is always read on the 1224 page, whatever width the leak was shown at.
    """
    feats = _features(leak)
    found = []
    for n, p in enumerate(clean_pages, 1):
        placed = place(leak, p, feats)
        if placed is not None:
            found.append((n, *placed))
        elif leak.shape[0] <= p.shape[0] * 1.5 and leak.shape[1] <= p.shape[1] * 1.5:
            x, y, score = mark.locate(leak, p)            # too small or plain for points: same scale only
            found.append((n, np.float32([[1, 0, x], [0, 1, y]]), score))
    if not found:
        return mark.Reading(None, False, "image is larger than any page")
    # Pages that share a layout match almost equally well, so the best few placements are each
    # tried. A wrong placement cannot produce a code: the check bits fail.
    found.sort(key=lambda f: -f[2])
    first = None
    for n, m, score in found[:3]:
        r = _read_at(leak, clean_pages[n - 1], n, m, score, mark_key, candidates)
        if r.ok:
            return r                                       # the person is the same whichever placement reads
        first = first or r
    return first


def _warp(leak: np.ndarray, m: np.ndarray, shape: tuple[int, int]) -> tuple[np.ndarray, np.ndarray]:
    """The leak drawn onto a page-sized canvas, and where it covers (resampled edges left out)."""
    (h, w), (lh, lw) = shape, leak.shape[:2]
    shrink = float(np.hypot(m[0, 0], m[1, 0])) < 1
    placed = cv2.warpAffine(leak, m, (w, h), flags=cv2.INTER_AREA if shrink else cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    inside = cv2.warpAffine(np.full((lh, lw), 255, np.uint8), m, (w, h), flags=cv2.INTER_NEAREST)
    return placed, cv2.erode(inside, np.ones((5, 5), np.uint8)) > 0


def _replace(leak: np.ndarray, ref: np.ndarray, m: np.ndarray) -> np.ndarray:
    """A placement found on the clean page, found again on one visit's page as sent, at the same scale."""
    sx, sy = float(np.hypot(m[0, 0], m[1, 0])), float(np.hypot(m[0, 1], m[1, 1]))
    size = (max(1, round(leak.shape[1] * sx)), max(1, round(leak.shape[0] * sy)))
    small = cv2.resize(leak, size, interpolation=cv2.INTER_AREA if sx < 1 else cv2.INTER_CUBIC)
    x, y, _ = mark.locate(small, ref)
    start = np.float32([[size[0] / leak.shape[1], 0, x], [0, size[1] / leak.shape[0], y]])
    return _refine(cv2.cvtColor(leak, cv2.COLOR_RGB2GRAY), cv2.cvtColor(ref, cv2.COLOR_RGB2GRAY), start)


def _same_scale(m: np.ndarray) -> bool:
    return abs(m[0, 0] - 1) < 0.01 and abs(m[1, 1] - 1) < 0.01 and abs(m[0, 1]) < 0.005 and abs(m[1, 0]) < 0.005


def _read_at(leak, page, n, m, score, mark_key, candidates) -> mark.Reading:
    lh, lw = leak.shape[:2]
    h, w = page.shape[:2]
    exact = _same_scale(m)
    if exact:
        # A pixel-exact crop: place it on whole pixels so no dot is blurred by resampling.
        x, y = int(round(float(m[0, 2]))), int(round(float(m[1, 2])))
        x0, y0, x1, y1 = max(0, x), max(0, y), min(w, x + lw), min(h, y + lh)
        if x1 <= x0 or y1 <= y0:
            return mark.Reading(None, False, "image does not overlap a page", page=n, match=score)
        placed, inside = page.copy(), np.zeros((h, w), bool)
        placed[y0:y1, x0:x1], inside[y0:y1, x0:x1] = leak[y0 - y:y1 - y, x0 - x:x1 - x], True
        at = (x, y)
    else:
        placed, inside = _warp(leak, m, (h, w))
        if not inside.any():
            return mark.Reading(None, False, "image does not overlap a page", page=n, match=score)
        at = (int(round(float(m[0, 2]))), int(round(float(m[1, 2]))))

    whole = page.copy()
    whole[inside] = placed[inside]
    code, agree, total = robust.read(whole, mark_key)
    if code:
        return mark.Reading(code, True, "robust layer", copies=agree, cells=total, agreement=agree / total, page=n, at=at, match=score)

    # Dot code. Each candidate is one visit's page as it was sent, less its dots: at 1224 for visits
    # before pages were sent at the screen's resolution, at the logged width since. The leak's scale
    # on the 1224 page says which width it was shown at one to one, so that one is tried first.
    sx = float(np.hypot(m[0, 0], m[1, 0]))
    cands = list(candidates(n))
    cands.sort(key=lambda c: abs(np.log(max(1e-6, sx * (c[1].width if isinstance(c[1], Ref) else c[1].shape[1]) / w))))
    again: dict[tuple[str, int], np.ndarray] = {}
    for cand, ref in cands:
        if isinstance(ref, Ref):
            ref = ref.get()
            if ref is None:                                # could not be rebuilt as it was sent
                continue
        rh, rw = ref.shape[:2]
        k = rw / w
        mk = (m * k).astype(np.float32)                    # leak -> this reference
        tries = []
        if _same_scale(mk):
            tries.append("exact")
        else:
            tries.append("scaled")
            if lh <= rh and lw <= rw and k != 1:           # a small crop is placed less surely on the 1224 page than on its own
                tries.append("exact")
        for how in tries:
            if how == "exact":
                # Against the clean page, lines that repeat (table rows, boilerplate) can match almost
                # as well; against the page as sent, only the true place matches, apart from the dots.
                cx, cy, _ = mark.locate(leak, ref)
                ax0, ay0, ax1, ay1 = max(0, cx), max(0, cy), min(rw, cx + lw), min(rh, cy + lh)
                if ax1 <= ax0 or ay1 <= ay0:
                    continue
                r = mark.read_aligned(leak[ay0 - cy:ay1 - cy, ax0 - cx:ax1 - cx], ref[ay0:ay1, ax0:ax1], mark_key)
                at = (round(cx / k), round(cy / k))
            else:
                # Placed again on the page as sent: its visible name line differs at every spot, so a
                # block of repeated lines cannot settle one repeat away from where it really is.
                if (cand, rw) not in again:                # every visit of one copy at one width sits the same way
                    again[(cand, rw)] = _replace(leak, ref, mk)
                mr = again[(cand, rw)]
                pr, ir = _warp(leak, mr, (rh, rw))
                if not ir.any():
                    continue
                ys2, xs2 = np.nonzero(ir)
                by0, by1, bx0, bx1 = ys2.min(), ys2.max() + 1, xs2.min(), xs2.max() + 1
                r = mark.read_aligned(pr[by0:by1, bx0:bx1], ref[by0:by1, bx0:bx1], mark_key)
                at = (int(round(float(mr[0, 2]) / k)), int(round(float(mr[1, 2]) / k)))
            if r.ok and r.code == cand:
                r.reason, r.page, r.at, r.match = "dot code", n, at, score
                return r
    return mark.Reading(None, False, "neither layer could be read", page=n, at=at, match=score)
