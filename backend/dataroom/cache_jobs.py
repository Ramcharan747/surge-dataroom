"""The cache sweep: one job, queued by the worker's minute chores at most every SWEEP_EVERY seconds, that
keeps the regenerable caches within their caps (Package L):

- marked copies: retired spares' pages deleted, then least recently used copies evicted (copycache.py);
- redactions on main: least recently read derived versions dropped once proved identical (derive.py);
- branch renditions: already capped by renditions.py after each build (rcache.py), also run here.

A job of its own (pool "cache", one worker) because proving a redaction means making it again (a second
or two each), which must not hold up the supervisor's loop or an upload."""
from __future__ import annotations

import os
import time

from . import worker
from .jobs import Pool

SWEEP_EVERY = int(os.environ.get("VDR_CACHE_SWEEP_SECONDS", "600"))


def sweep(c, ctx, job) -> None:
    from . import copycache, derive, rcache
    t = time.perf_counter()
    spares = copycache.retired_spares(c, ctx.store)
    copies = copycache.enforce(c, ctx.store)
    store = ctx.store if isinstance(ctx.store, derive.Rebuilding) else derive.Rebuilding(
        ctx.store, lambda: __import__("psycopg").connect(ctx.dsn, autocommit=True), ctx.master, ctx.spool)
    versions = derive.enforce(c, store)
    renditions = rcache.enforce(c, ctx.store)
    print(f"cache sweep: {spares} retired spares cleared, {len(copies)} copies evicted, {len(versions)} redaction versions dropped, "
          f"{len(renditions)} renditions evicted in {time.perf_counter() - t:.1f} s", flush=True)


def queue_due(c) -> None:
    """From the minute chores: one sweep at a time, at most every SWEEP_EVERY seconds."""
    c.execute("""insert into job (kind, payload, priority) select 'cache_sweep', '{}', 200
                 where not exists (select 1 from job where kind = 'cache_sweep'
                                   and (status in ('queued', 'running') or created_at > now() - make_interval(secs => %s)))""",
              (SWEEP_EVERY,))


worker.register_kind("cache_sweep", sweep, pool="cache", new_pool=Pool((), 0, 1, 700, scale=True), lease="30 minutes")
