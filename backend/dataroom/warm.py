"""Work prepared the moment someone shows they are about to redact or edit (Ram, 16 Nov 2026: "we know
they will do it, so we prepare it").

Opening Redact or pointing at Edit calls a warm-up route that does, ahead of time, the parts of the real
action that do not depend on what the person is about to change: the current version decrypted, and for
redaction every page's text layout (for Find and for selecting text). The real action then takes them
from here instead of doing them while the person waits.

What is kept, and for how long:
- Decrypted files, keyed by their storage key. A storage key belongs to exactly one version, so a newer
  version can never be answered from an older entry. The key is only ever looked up after the caller has
  read the version's row as the person (row-level security) and checked their permission exactly as the
  real action does, so nothing here widens access.
- Text layouts of pages, keyed by the same storage key, page and mode.
- Each entry lives TTL seconds after it was last used (VDR_WARM_TTL, 300 by default); the whole is held
  under VDR_WARM_MB (256) per API process. With VDR_WARM_SHARED (asgi.py sets /dev/shm/dataroom-warm)
  the two API processes share entries through memory, so a warm-up that landed on one process helps a
  save that lands on the other. That directory is the service's own (mode 700) and holds what the API
  holds in memory anyway, like copies._Shared beside it.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from collections import OrderedDict
from typing import Callable

import numpy as np

TTL = float(os.environ.get("VDR_WARM_TTL", "300"))


class Cache:
    """Bytes by key, newest kept, bounded by bytes, each entry expiring TTL seconds after its last use.
    One maker per key at a time, so a warm-up and the action it prepares for never decrypt twice."""

    def __init__(self, cap: int, ttl: float = TTL, shared_root: str | None = None, shared_cap: int = 0):
        self.cap, self.ttl = cap, ttl
        self.items: OrderedDict = OrderedDict()          # key -> [expires, bytes]
        self.size, self.lock, self.making = 0, threading.Lock(), {}
        self.shared = None
        if shared_root and shared_cap > 0:
            from .copies import _Shared
            sh = _Shared(shared_root, shared_cap)
            sh.TTL = ttl
            self.shared = sh if sh.ok else None

    def _expire(self, now: float) -> None:
        for k in [k for k, (exp, _) in self.items.items() if exp <= now]:
            self.size -= len(self.items.pop(k)[1])

    def peek(self, key) -> bytes | None:
        """The entry if it is here and fresh (this process only); never makes it."""
        now = time.monotonic()
        with self.lock:
            hit = self.items.get(key)
            if hit is None or hit[0] <= now:
                return None
            hit[0] = now + self.ttl
            self.items.move_to_end(key)
            return hit[1]

    def get(self, key, make: Callable[[], bytes]) -> bytes:
        hit = self.peek(key)
        if hit is not None:
            return hit
        with self.lock:
            gate = self.making.setdefault(key, threading.Lock())
        with gate:
            hit = self.peek(key)
            if hit is not None:
                return hit
            if self.shared is not None:
                arr = self.shared.get(("warm",) + tuple(key) if isinstance(key, tuple) else ("warm", key),
                                      lambda: np.frombuffer(make(), dtype=np.uint8))
                value = arr.tobytes()
            else:
                value = make()
            self.put(key, value)
            with self.lock:
                self.making.pop(key, None)
            return value

    def put(self, key, value: bytes) -> None:
        now = time.monotonic()
        with self.lock:
            self._expire(now)
            old = self.items.pop(key, None)
            if old is not None:
                self.size -= len(old[1])
            if len(value) > self.cap:
                return
            self.items[key] = [now + self.ttl, value]
            self.size += len(value)
            while self.size > self.cap and self.items:
                _, (_, v) = self.items.popitem(last=False)
                self.size -= len(v)

    def clear(self) -> None:
        with self.lock:
            self.items.clear()
            self.size = 0


cache = Cache(int(os.environ.get("VDR_WARM_MB", "256")) * 1024 * 1024,
              shared_root=os.environ.get("VDR_WARM_SHARED") or None,
              shared_cap=int(os.environ.get("VDR_WARM_SHARED_MB", "512")) * 1024 * 1024)


def _plain_key(storage_key: str, wrapped: bytes) -> tuple:
    # The wrapped key is new random bytes every time a file is encrypted, so an entry can never stand for
    # other bytes, even where a storage key is written again (an editor's working copy keeps its key).
    return ("plain", storage_key, hashlib.sha256(bytes(wrapped)).hexdigest()[:32])


def plain(store, master, storage_key: str, wrapped: bytes, aad: str) -> bytes:
    """A stored file, decrypted: from memory when it was prepared, else decrypted now and kept."""
    from .crypto import decrypt_bytes
    return cache.get(_plain_key(storage_key, wrapped), lambda: decrypt_bytes(store.get(storage_key), master, bytes(wrapped), aad))


def sealed(store, master, key: str) -> bytes:
    """A file stored with its wrapped key in front of it (an editable drawing, a thumbnail), decrypted
    through the same cache. The blob is read to find its wrapped key; only the decrypting is saved."""
    from .crypto import decrypt_bytes
    raw = store.get(key)
    k = int.from_bytes(raw[:2], "big")
    return cache.get(_plain_key(key, raw[2:2 + k]), lambda: decrypt_bytes(raw[2 + k:], master, raw[2:2 + k], key))


def keep_plain(storage_key: str, wrapped: bytes, data: bytes) -> None:
    """A file just written (a new version): kept decrypted, so the first pages drawn from it do not decrypt it again."""
    cache.put(_plain_key(storage_key, wrapped), data)


def _layout_key(source: tuple, page: int, loose: bool) -> tuple:
    return ("layout",) + _plain_key(source[0], source[1])[1:] + (page, loose)


def layout(source: tuple, page: int, loose: bool, make: Callable[[], dict]) -> dict:
    """One page's text layout (redact.text_layout) of the file stored as source (storage key, wrapped key), kept as JSON."""
    return json.loads(cache.get(_layout_key(source, page, loose), lambda: json.dumps(make(), separators=(",", ":")).encode()))


def has_layout(source: tuple, page: int, loose: bool) -> bool:
    return cache.peek(_layout_key(source, page, loose)) is not None


# Warm-ups run in the background, one per key at a time, in a small pool, so a hover that
# repeats or several tabs never pile work up on the API.
_running: set = set()
_rlock = threading.Lock()
_slots = threading.BoundedSemaphore(int(os.environ.get("VDR_WARM_THREADS", "2")))


def background(key, fn: Callable[[], None]) -> bool:
    """Run fn in a thread unless the same warm-up is already running. Returns whether it started."""
    with _rlock:
        if key in _running:
            return False
        _running.add(key)

    def run():
        try:
            with _slots:
                fn()
        except Exception:  # noqa: BLE001 - a warm-up that fails only means the real action does the work itself
            pass
        finally:
            with _rlock:
                _running.discard(key)
    threading.Thread(target=run, daemon=True, name="warm").start()
    return True
