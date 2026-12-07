"""Redactions on main as add-ons to the version they were made from (Package L, migration 059).

A redaction still makes a new version: its own number, row, boxes (redaction_box), copies and history,
so nothing that reads versions changes and a leak of it is traced as before. What changes is that its
PDF is a cache entry, not a lasting blob:

    version N's PDF = clean( redact.apply( version N-1's PDF, version N's boxes ) )

Both steps are deterministic (redact.apply and the clean step save without a random /ID), so the PDF can
be dropped from the store and made again, byte for byte. file_version.plain_sha256 holds the SHA-256 of
the exact bytes; a rebuild that does not match it is refused, never served.

- Rebuilding: `Rebuilding` wraps the store. A read of a derived version's key that is no longer there
  makes it again (the version before is read the same way, so a chain is walked back as far as it has
  to go), checks the SHA-256, encrypts it again under the row's own data key and puts it back. Callers
  see an ordinary read, a little slower.
- Dropping: `enforce` (the cache_sweep job, cache_jobs.py) drops the least recently read derived
  versions while their bytes are over VDR_REDACTION_CACHE_MB, and only after making each one again in
  memory and finding it identical. The file's current version, versions read within VDR_REDACTION_IDLE
  and versions with work queued on them are never dropped (059 derived_evictable).
- Existing redactions: `adopt` proves each one can be made again from the version before and its boxes,
  and marks only those (python -m dataroom.derive adopt). One that was saved with a random /ID (every
  redaction before this change) cannot be matched byte for byte, so it stays a lasting blob, as before.

What is guaranteed as before: the text under a box is gone from the PDF (the page is a picture), from
everything served and from the text index, which is read from that PDF; old versions stay traceable
(their rows, copies and visits are untouched, and their PDF comes back identical when a trace reads it);
"Download original" stays Surge only (the routes are unchanged).
"""
from __future__ import annotations

import hashlib
import os
import tempfile
import threading
import time
from pathlib import Path

from .crypto import Master, decrypt_bytes, encrypt_again

MB = 1024 * 1024
CAP = int(os.environ.get("VDR_REDACTION_CACHE_MB", "2048")) * MB
IDLE = os.environ.get("VDR_REDACTION_IDLE", "1 day")


def recipe() -> str:
    """Our steps and the libraries that decide the bytes. A version is dropped only under the recipe it was
    proved with; a library upgrade changes this string, and enforce stops dropping until it is proved again."""
    import PIL
    import pikepdf
    import pypdfium2
    pdfium = getattr(pypdfium2, "PDFIUM_INFO", None) or getattr(pypdfium2, "V_PDFIUM", "?")
    return f"redact-1 pikepdf={pikepdf.__version__} qpdf={pikepdf.__libqpdf_version__} pdfium={pdfium} pillow={PIL.__version__}"


class Mismatch(Exception):
    """A rebuild did not give the bytes the version was made with."""


def make(parent: bytes, boxes: list, name: str, spool: Path | None) -> bytes:
    """One redaction made again: the version before, its boxes, then the same clean step a redaction goes
    through (the scan is left out: the result is proved against bytes that were scanned when first made)."""
    from . import pipeline, redact
    with tempfile.TemporaryDirectory() as tmp:
        src, out = Path(tmp) / "before.pdf", Path(tmp) / "redacted.pdf"
        src.write_bytes(parent)
        redact.apply(src, [redact.Box(int(p), float(x), float(y), float(w), float(h)) for p, x, y, w, h in boxes], out)
        work = Path(tmp) / "work"
        work.mkdir()
        _, clean = pipeline.process(out, name, work, spool, scan=False)
        return clean.read_bytes()


class Rebuilding:
    """A store whose reads of a dropped derived version make it again. Everything else passes through."""

    def __init__(self, inner, connect, master: Master, spool: Path | None):
        self.inner, self._connect, self.master, self.spool = inner, connect, master, spool
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()
        self.rebuilds = 0

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def _recipe_row(self, key: str):
        with self._connect() as c:
            return c.execute("select * from vdr.derived_recipe(%s)", (key,)).fetchone()

    def _lock(self, key: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(key, threading.Lock())

    def get(self, key: str) -> bytes:
        try:
            return self.inner.get(key)
        except FileNotFoundError:
            return self._rebuild(key)

    def open(self, key: str):
        try:
            return self.inner.open(key)
        except FileNotFoundError:
            self._rebuild(key)
            return self.inner.open(key)

    def exists(self, key: str) -> bool:
        return self.inner.exists(key) or (key.startswith("files/") and self._recipe_row(key) is not None)

    def plain(self, key: str) -> bytes:
        """A derived version's clean PDF, made again if it was dropped (not stored back)."""
        row = self._recipe_row(key)
        if row is None:
            raise FileNotFoundError(key)
        return self._plain(row)

    def _plain(self, row) -> bytes:
        (file_id, version, derived_from, rcp, sha, wrapped, aad, pkey, pwrapped, paad, boxes) = _cols(row)
        parent = decrypt_bytes(self.get(pkey), self.master, bytes(pwrapped), paad)      # the version before, made again in turn if dropped
        data = make(parent, boxes, "redacted.pdf", self.spool)
        if hashlib.sha256(data).digest() != bytes(sha):
            raise Mismatch(f"version {version} of {file_id} made again does not match its SHA-256 (recipe {rcp!r}, now {recipe()!r})")
        return data

    def _rebuild(self, key: str) -> bytes:
        if not key.startswith("files/"):                  # only versions are ever derived
            raise FileNotFoundError(key)
        with self._lock(key):
            try:
                return self.inner.get(key)                    # another thread made it meanwhile
            except FileNotFoundError:
                pass
            row = self._recipe_row(key)
            if row is None:
                raise FileNotFoundError(key)
            t = time.perf_counter()
            data = self._plain(row)
            (file_id, version, *_rest) = _cols(row)
            blob = encrypt_again(data, self.master, bytes(row[5]), row[6])
            self.inner.put(key, blob)
            with self._connect() as c:
                c.execute("select vdr.derived_touch(%s)", (key,))         # held again (evicted_at cleared)
            self.rebuilds += 1
            print(f"derive: made version {version} of {file_id} again in {time.perf_counter() - t:.2f} s", flush=True)
            return blob


def _cols(row):
    if isinstance(row, dict):
        return (row["file_id"], row["version"], row["derived_from"], row["recipe"], row["plain_sha256"], row["wrapped_key"], row["aad"],
                row["parent_key"], row["parent_wrapped"], row["parent_aad"], row["boxes"])
    return tuple(row)


def wrap(store, dsn: str, master: Master, spool: Path | None):
    """The store with rebuilding reads, connecting with `dsn` (the API's or the worker's role)."""
    import psycopg

    def connect():
        return psycopg.connect(dsn, autocommit=True)
    return Rebuilding(store, connect, master, spool)


def adopt_new(c, file_id: str, version: int, parent: int, data: bytes) -> None:
    """A redaction just made (redact_apply, in its transaction): record how to make it again."""
    c.execute("select vdr.derived_adopt(%s, %s, %s, %s, %s)", (file_id, version, parent, recipe(), hashlib.sha256(data).digest()))


def usage(c) -> int:
    return int(c.execute("""select coalesce(sum(bytes), 0) from vdr.file_version
                            where derived_from is not null and evicted_at is null""").fetchone()[0])


def enforce(c, store: Rebuilding, cap: int | None = None, idle: str | None = None, out=print) -> list[tuple[str, int]]:
    """Drop least recently read derived versions until their bytes are within `cap`. Each is made again in
    memory first and dropped only when identical. Returns (file, version) of what went."""
    cap = CAP if cap is None else cap
    gone: list[tuple[str, int]] = []
    total = usage(c)
    if total <= cap:
        return gone
    now = recipe()
    for file_id, version, key, size, rcp in c.execute("select * from vdr.derived_evictable(%s::interval)", (idle or IDLE,)).fetchall():
        if total <= cap:
            break
        if rcp != now:
            continue                                   # proved under other libraries: kept until proved again (adopt)
        row = store._recipe_row(key)
        try:
            stored = decrypt_bytes(store.inner.get(key), store.master, bytes(row[5]), row[6])
            again = store._plain(row)
        except Exception as e:  # noqa: BLE001 - anything wrong: keep it
            out(f"derive: kept version {version} of {file_id}: {type(e).__name__}: {e}")
            continue
        if again != stored or hashlib.sha256(stored).digest() != bytes(row[4]):
            out(f"derive: kept version {version} of {file_id}: made again it differs")
            continue
        c.execute("select vdr.derived_mark(%s, %s, true)", (file_id, version))
        store.inner.delete(key)
        gone.append((str(file_id), version))
        total -= int(size or 0)
    return gone


def adopt(c, store: Rebuilding, out=print) -> dict:
    """Existing redaction versions: mark those that can be made again byte for byte (needs the owner's or
    the worker's role). Returns counts."""
    n = {"adopted": 0, "kept": 0}
    rows = c.execute("""select v.file_id, v.version, v.storage_key, v.wrapped_key, v.aad, p.storage_key, p.wrapped_key, p.aad
                        from vdr.file_version v join vdr.file_version p on p.file_id = v.file_id and p.version = v.version - 1
                        where v.source = 'redaction' and v.derived_from is null order by v.file_id, v.version""").fetchall()
    for file_id, version, key, wrapped, aad, pkey, pwrapped, paad in rows:
        boxes = c.execute("select page, x, y, w, h from redaction_box where file_id = %s and version = %s order by id",
                          (file_id, version)).fetchall()
        try:
            stored = decrypt_bytes(store.get(key), store.master, bytes(wrapped), aad)
            parent = decrypt_bytes(store.get(pkey), store.master, bytes(pwrapped), paad)
            again = make(parent, [tuple(b) for b in boxes], "redacted.pdf", store.spool) if boxes else None
        except Exception as e:  # noqa: BLE001
            out(f"kept {file_id} v{version}: {type(e).__name__}: {e}")
            n["kept"] += 1
            continue
        if again is not None and again == stored:
            c.execute("select vdr.derived_adopt(%s, %s, %s, %s, %s)", (file_id, version, version - 1, recipe(), hashlib.sha256(stored).digest()))
            n["adopted"] += 1
        else:
            n["kept"] += 1
            out(f"kept {file_id} v{version}: made again it is not the same bytes" if boxes else f"kept {file_id} v{version}: no boxes recorded")
    return n


def main() -> None:     # pragma: no cover - operator commands
    import sys

    import psycopg

    from . import storage
    if sys.argv[1:2] not in (["adopt"], ["sweep"]):
        print(__doc__)
        return
    # adopt reads every redaction's boxes (the schema owner's role); sweep runs as the worker does
    dsn = os.environ["VDR_OWNER_DSN" if sys.argv[1] == "adopt" else "VDR_WORKER_DSN"]
    spool = Path(os.environ["VDR_CONVERT_DIR"]) if os.environ.get("VDR_CONVERT_DIR") else None
    store = wrap(storage.from_env(), dsn, Master.from_env(), spool)
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        print(adopt(c, store) if sys.argv[1] == "adopt" else enforce(c, store))


if __name__ == "__main__":
    main()
