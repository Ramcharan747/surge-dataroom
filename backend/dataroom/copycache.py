"""Marked copies as a capped cache (Package L, migration 059).

A person's marked copy (copies/<copy>/: the pages with the robust layer, 5 to 7 s a page to build) is
something we build for them, so it is a cache (Ram, 23 Nov 2026): only originals, the text index and
small records last. The copy's row (its code, person and version) is the record and stays for good;
its pages may go.

- Cap: VDR_COPY_CACHE_GB (default 20) over the pages of every copy still held. Over it, the least
  recently used person's copy goes first (last visit, else when it was given), as long as it was not
  used within VDR_COPY_IDLE (default 1 day). A file's spare goes only after every idle person's copy
  (it makes the next first opening instant); the next person to open that file is given the spare's row
  and waits for it to be built, page 1 first. Never branch copies (renditions.py), nor a copy someone's
  next version is being carried from. With spares in the cap, what lasts per page of an original is the
  original itself and its text, not a 550 KB picture of it (docs/CAPACITY.md).
- Rebuilt on demand: the row says 'evicted'. The next page asked for gets "preparing" (202) and queues
  the build at the priority of someone waiting (copy_rebuild); the copy is built again from nothing with
  the same code, page 1 first, exactly as for a first opening.
- Retired spares: a spare retired before anyone was given it (an older version) has its pages deleted
  at once; the row stays.

What an eviction costs a leak trace: the robust layer names the person from any copy, rebuilt or not.
The dot code (for crops of 77 px and up) is read against the page as it was sent, rebuilt from its
recipe and checked against the logged pixel hash. A copy carried from an earlier version (a redaction,
an edit) is not rebuilt pixel for pixel by marking from nothing, so for visits before the eviction the
hash no longer matches and the dot code is not trusted for them; the robust layer still names the person
(the same fallback as after a library upgrade, DECISIONS "Sharp pages on any screen"). The trace answer
says which copies were evicted and queues their rebuild.
"""
from __future__ import annotations

import os

GB = 1024 ** 3
CAP = int(float(os.environ.get("VDR_COPY_CACHE_GB", "20")) * GB)
IDLE = os.environ.get("VDR_COPY_IDLE", "1 day")


def prefix(copy_id) -> str:
    return f"copies/{copy_id}"


def usage(c, store) -> int:
    """Bytes the copies hold now. A copy whose size was never recorded (built before 059) is measured once."""
    total = 0
    for cid, size in c.execute("""select id, bytes from vdr.marked_copy
                                  where evicted_at is null and status in ('ready', 'building', 'queued')""").fetchall():
        if size is None:
            size = store.size(prefix(cid))
            c.execute("update vdr.marked_copy set bytes = %s where id = %s and bytes is null", (size, cid))
        total += int(size)
    return total


def retired_spares(c, store) -> int:
    """Delete the pages of spares retired before anyone was given one. Returns how many."""
    n = 0
    for (cid,) in c.execute("select * from vdr.copy_retired_unshown(200)").fetchall():
        store.delete_prefix(prefix(cid))
        c.execute("select vdr.copy_files_gone(%s)", (cid,))
        n += 1
    return n


def enforce(c, store, cap: int | None = None, idle: str | None = None) -> list[str]:
    """Evict least recently used copies until within the cap. Returns the ids evicted."""
    cap = CAP if cap is None else cap
    gone: list[str] = []
    total = usage(c, store)
    if total <= cap:
        return gone
    idle = idle or IDLE
    for cid, size, _used in c.execute("select * from vdr.copy_evictable(%s::interval, 1000)", (idle,)).fetchall():
        if total <= cap:
            break
        if c.execute("select vdr.copy_evict(%s, %s::interval)", (cid, idle)).fetchone()[0]:
            store.delete_prefix(prefix(cid))            # after the row says evicted: a reader then gets "preparing" and asks for the rebuild
            gone.append(str(cid))
            total -= int(size or 0)
    return gone
