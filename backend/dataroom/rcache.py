"""The rendition cache: a cap, what may be evicted and in which order, and freezing (plan sections 3, 3.2
and 15.3; Package F).

A rendition's blob is a cache entry (renditions.py); its recipe and record stay for good (038). The cache
holds at most CAP bytes (VDR_RENDITION_CACHE_MB, 10240 by default: the plan's 10 GB). When a build takes
it over, the least recently read entries go first (rendition.used_at, set by rendition_parts at most once
a minute, else blob_at), except entries that are protected:

  frozen        kept for good (an engine being retired: what was served is rebuilt once under the old
                engine and frozen, freeze_served; or a file whose renditions must never be rebuilt,
                the plan's first "space for speed" step in 15.4)
  main's        a rendition of main-line layers only (every layer's branch is null) on the file's
                current version: what everyone outside Surge may be served now
  open visit    a visit served this rendition started within VISIT (VDR_RENDITION_VISIT, 2 hours):
                sharper strips, find and tracing read it
  being used    a copy of it still queued or being built, or a job that will read it (queued or running)
  unopened      a person's copy of it made within UNOPENED (7 days) that they have not opened yet

An evicted entry is rebuilt on its next read (rendition_parts queues the build at priority 10; the reader
waits) and gives the same bytes (renditions.build proves the sha256 against the record before storing).
A page at normal size never waits on this: pages are served from the person's marked copy.
"""
from __future__ import annotations

import os

MB = 1024 * 1024
CAP = int(os.environ.get("VDR_RENDITION_CACHE_MB", "10240")) * MB
VISIT = os.environ.get("VDR_RENDITION_VISIT", "2 hours")
UNOPENED = os.environ.get("VDR_RENDITION_UNOPENED", "7 days")

# One predicate (rendition_protected, 044, security definer: the worker cannot read visits), used both to
# choose what to evict and to refuse evicting it. `r` is the rendition row.
PROTECTED = f"vdr.rendition_protected(r.id, '{VISIT}'::interval, '{UNOPENED}'::interval)"


def usage(c) -> int:
    """Bytes the cache holds now."""
    return int(c.execute("select coalesce(sum(blob_bytes), 0) from rendition where blob_key is not null").fetchone()[0])


def protected(c, rendition_id: str) -> bool:
    return bool(c.execute(f"select {PROTECTED} from rendition r where r.id = %s", (rendition_id,)).fetchone()[0])


def evict(c, store, rendition_id: str, force: bool = False) -> bool:
    """Drop one rendition's cached blob (its record stays). Refused when it is protected, unless `force`
    (tests, and an operator freeing space by hand; never frozen ones). Returns whether it was evicted."""
    with c.transaction():
        c.execute("select pg_advisory_xact_lock(hashtext('rendition' || %s))", (str(rendition_id),))
        row = c.execute(f"select r.blob_key, r.frozen, {PROTECTED} from rendition r where r.id = %s for update",
                        (rendition_id,)).fetchone()
        if row is None or row[0] is None or row[1] or (row[2] and not force):
            return False
        key = row[0]
        c.execute("""update rendition set blob_key = null, blob_wrapped = null, blob_aad = null, blob_at = null, blob_bytes = null
                     where id = %s""", (rendition_id,))
    store.delete(key)                       # after the commit: a reader that already had the key retries (renditions.read)
    return True


def enforce(c, store, cap: int | None = None) -> list[str]:
    """Evict least recently used, unprotected entries until the cache is within `cap`. Returns what went."""
    cap = CAP if cap is None else cap
    gone: list[str] = []
    total = usage(c)
    if total <= cap:
        return gone
    for rid, size in c.execute(f"""select r.id::text, r.blob_bytes from rendition r
                                   where r.blob_key is not null and not {PROTECTED}
                                   order by coalesce(r.used_at, r.blob_at), r.id limit 1000""").fetchall():
        if total <= cap:
            break
        if evict(c, store, rid):
            gone.append(rid)
            total -= int(size or 0)
    return gone


def freeze(c, rendition_id: str, on: bool = True) -> None:
    """Keep (or stop keeping) one rendition's blob for good."""
    c.execute("update rendition set frozen = %s where id = %s", (on, rendition_id))


def freeze_served(c, engine: str) -> list[str]:
    """Before an engine is retired (plan section 3): every rendition built under it that anyone was served
    is frozen and, when not cached, queued to be built again under that same engine, by a worker still
    running it. Returns the ids. Run with the old code, before the new engine is deployed."""
    return [str(r[0]) for r in c.execute("select vdr.rendition_freeze_served(%s)", (engine,)).fetchall()]
