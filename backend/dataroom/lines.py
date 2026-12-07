"""Package G's one door onto Package F's rendition reader (docs/DECISIONS.md, "Leak paths").

A branch visit's PDF is never read from `rendition.blob_*` here: F stores a rendition as a page set or a
patch against its original, and only F's `renditions.read` puts it together (and checks the caller again
through `rendition_parts`). Everything in G that needs the PDF of a branch visit (sharper strips, find in
document, downloads, trace) calls `read` below and nothing else of F's.

Until F is merged there is no reader, and a branch visit's PDF is always "being prepared" (202), never
main's. `READER` lets the tests stand in for F with the same signature."""
from __future__ import annotations

from typing import Callable


class Pending(Exception):
    """Still being built (or F is not deployed yet): answer 202, never other bytes."""


class Unavailable(Exception):
    """Not the caller's, or it cannot be built: answer 404."""


READER: Callable | None = None         # tests only: a stand-in for renditions.read


def _f():
    try:
        from . import renditions
    except ImportError:                 # Package F not merged yet
        return None
    return renditions


def read(db, uid: str, file_id, rendition_id, version: int, *, store, master) -> bytes:
    if READER is not None:
        return READER(db, uid, str(file_id), str(rendition_id), version, store=store, master=master)
    f = _f()
    if f is None:
        raise Pending("being prepared")
    try:
        return f.read(db, uid, str(file_id), str(rendition_id), version, store=store, master=master)
    except f.Pending as e:
        raise Pending(str(e)) from None
    except f.Unavailable as e:
        raise Unavailable(str(e)) from None


def cache_key(content_key: bytes) -> str:
    """The key G's derived caches (clean renders of pages) use for a rendition: its content, never its
    branch, so two branches with the same marks share them (F's rule)."""
    return f"rendition/{bytes(content_key).hex()}"
