"""The job queue and its worker pools.

One queue, in Postgres (the `job` table): a job is claimed with FOR UPDATE SKIP LOCKED, so any
number of workers can take jobs without clashing, and workers sleep on LISTEN vdr_jobs, so a new
job starts within milliseconds instead of on the next poll. Why Postgres and not Redis: the queue
row is written in the same transaction as the stage it belongs to (an upload is never "scanning"
without a scan job, and a job never survives the upload it is for); it is durable and backed up
with everything else; it needs no new service, no extra memory and no second place where the
truth lives. Our rate is tens of jobs a minute, far below what SKIP LOCKED handles. Redis may still
earn its place for the shared page cache, rate limits and progress events (not decided here).

Each kind of work has its own pool, sized in POOLS below (the one place), overridable with
VDR_POOLS="marks=2,ocr=0:6". A pool always keeps `workers` processes; pools marked `scale` grow
with the length of their queue, up to `max`, while the memory budget allows (VDR_RAM_BUDGET, in MB,
counted with each pool's measured cost per worker), and shrink again when idle.

Each worker is its own process in its own cgroup with memory.max set to its pool's cap, when the
service is given its cgroup (systemd Delegate=yes, deploy/dataroom-worker.service). One big file
can then kill only its own worker, never another pool or the API. Without a delegated cgroup (tests,
a laptop) the workers run uncapped inside the unit's own MemoryMax.

Kinds added by other modules (dataroom/*_jobs.py, worker.register_kind) join a pool here or bring
their own; all_pools() is POOLS plus those, and it is what the supervisor runs.

Priorities: a job someone is waiting on (an upload: 10) goes before a spare copy (100), which goes
before a backfill or a rescan (200).
"""
from __future__ import annotations

import multiprocessing as mp
import os
import signal
import sys
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path

URGENT, NORMAL, BACKFILL = 10, 100, 200


@dataclass(frozen=True)
class Pool:
    kinds: tuple[str, ...]
    workers: int          # always running
    max: int              # never more than this
    mem_mb: int           # cap per worker; measured peak plus headroom (docs/DECISIONS.md, "Job pools")
    scale: bool = False   # grow with the queue, shrink when idle


# The one place pool sizes are set. mem_mb is the measured peak plus headroom, from
# scripts/measure_jobs.py on the dev server, 13 Nov 2026 (docs/DECISIONS.md, "Job pools"):
#   worker process, idle 84 MB; streaming a 200 MB file to the scanner 76 MB, 0.5 CPU s;
#   marks 790 MB peak, 20 to 26 CPU s a page with PyTorch on every core; capped at 3 threads a worker
#   and 2 workers since 15 Nov (robust._model), ~5 to 7 s a page with rendering.
# The sandboxed check (122 MB) and LibreOffice (216 MB, 1.5 s a file) run in dataroom-convert, not here.
POOLS: dict[str, Pool] = {
    "scan":    Pool(("scan",), 1, 4, 160, scale=True),       # streams the file to clamd; clamd's own memory is its own unit's
    "check":   Pool(("check",), 2, 4, 160, scale=True),      # hands the file to the sandbox and stores what comes back
    "convert": Pool(("convert",), 1, 2, 160),                # the same; LibreOffice's memory is in dataroom-convert
    "marks":   Pool(("mark_copy",), 1, 2, 1000, scale=True), # renders pages and the invisible mark (PyTorch); 2 x 3 threads fills CPUQuota=300%
    "ocr":     Pool(("ocr",), 0, 4, 900, scale=True),        # registered by the OCR branch; cost not measured here (a guess)
    "index":   Pool(("index",), 0, 2, 512, scale=True),      # registered by the search branch; cost not measured here (a guess)
    "icons":   Pool(("org_icon",), 0, 1, 160, scale=True),   # firm website icons (orgicon.py): network, then the sandbox decodes; one at a time
}
IDLE_EXIT = 60           # seconds an extra worker waits for work before it leaves
TICK = 1.0               # how often the supervisor looks at the queue


def all_pools() -> dict[str, Pool]:
    """POOLS plus the kinds other modules registered (worker.register_kind, from dataroom/*_jobs.py):
    a kind joins the pool it names, or the new pool it brings. The one place pool sizes are set stays
    POOLS for the built-in pools and the registration for a new one."""
    from . import worker
    worker.load_kinds()
    pools = dict(POOLS)
    for k in sorted(worker.registered_kinds().values(), key=lambda k: k.kind):
        if k.pool in POOLS and k.new_pool is not None:
            raise ValueError(f"job kind {k.kind}: pool {k.pool} already exists, so it cannot bring its own")
        if k.pool in pools:
            p = pools[k.pool]
            pools[k.pool] = p if k.kind in p.kinds else replace(p, kinds=p.kinds + (k.kind,))
        elif k.new_pool is not None:
            # By its fields, not its class: under `python -m dataroom.jobs` (the worker unit) this file runs as
            # __main__, a second copy whose Pool is another class than the dataroom.jobs.Pool a *_jobs module
            # imports. isinstance failed there and crash-looped the live worker (16 Nov, make_delta).
            pools[k.pool] = Pool(kinds=(k.kind,), **{f: getattr(k.new_pool, f) for f in ("workers", "max", "mem_mb", "scale")})
        else:
            raise ValueError(f"job kind {k.kind}: no pool {k.pool} and no new_pool given")
    return pools


def pools_from_env(base: dict[str, Pool] | None = None) -> dict[str, Pool]:
    """VDR_POOLS="marks=2,ocr=0:6": workers, or workers:max, per pool."""
    pools = dict(base or POOLS)
    for item in filter(None, (os.environ.get("VDR_POOLS") or "").split(",")):
        name, _, val = item.partition("=")
        if name.strip() in pools and val:
            lo, _, hi = val.partition(":")
            p = pools[name.strip()]
            pools[name.strip()] = replace(p, workers=int(lo), max=max(int(hi or p.max), int(lo)))
    return pools


def ram_budget() -> int:
    """MB the workers together may use. Default: a third of this machine's memory."""
    if os.environ.get("VDR_RAM_BUDGET"):
        return int(os.environ["VDR_RAM_BUDGET"])
    try:
        total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // (1024 * 1024)
    except (ValueError, OSError):
        total = 4096
    return total // 3


def target_size(pool: Pool, demand: int, running: int, used_mb: int, budget_mb: int) -> int:
    """How many workers a pool should have now. `demand` is jobs queued plus jobs being worked on.
    Never below `workers`, never above `max`; an extra worker only when the budget has room for its
    whole cap. Extra workers leave by themselves when idle, so this never asks for fewer."""
    if not pool.scale:
        return pool.workers
    want = min(pool.max, max(pool.workers, demand))
    if want <= running:
        return running
    room = max(0, (budget_mb - used_mb) // max(pool.mem_mb, 1))
    return max(pool.workers, min(want, running + room))


# ------------------------------------------------------------------------------- cgroups
class Cgroups:
    """Per-worker memory caps through the service's own delegated cgroup (cgroup v2)."""

    def __init__(self):
        self.root: Path | None = None
        if os.environ.get("VDR_CGROUPS") == "0":          # tests that start the real supervisor outside the unit
            return
        try:
            line = Path("/proc/self/cgroup").read_text().strip().splitlines()[0]
            here = Path("/sys/fs/cgroup") / line.split("::", 1)[1].lstrip("/")
            if line.startswith("0::") and os.access(here / "cgroup.procs", os.W_OK) and os.access(here, os.W_OK):
                # cgroup v2 forbids processes in a cgroup whose children have controllers: move ourselves to a leaf.
                sup = here / "supervisor"
                sup.mkdir(exist_ok=True)
                (sup / "cgroup.procs").write_text(str(os.getpid()))
                (here / "cgroup.subtree_control").write_text("+memory +cpu")
                self.root = here
        except (OSError, IndexError):
            self.root = None

    def place(self, pid: int, name: str, mem_mb: int) -> bool:
        if self.root is None:
            return False
        try:
            cg = self.root / name
            cg.mkdir(exist_ok=True)
            (cg / "memory.max").write_text(str(mem_mb * 1024 * 1024))
            (cg / "memory.swap.max").write_text("0") if (cg / "memory.swap.max").exists() else None
            (cg / "cgroup.procs").write_text(str(pid))
            return True
        except OSError:
            return False

    def remove(self, name: str) -> None:
        if self.root is not None:
            try:
                (self.root / name).rmdir()
            except OSError:
                pass


# ------------------------------------------------------------------------------- workers
def _worker_main(pool_name: str, kinds: tuple[str, ...], permanent: bool) -> None:
    """One worker process: take jobs of its pool's kinds until stopped, or, if it is an extra
    worker, until it has been idle for IDLE_EXIT seconds."""
    os.environ.setdefault("OMP_WAIT_POLICY", "PASSIVE")   # idle OpenMP threads sleep instead of burning the CPU quota
    import psycopg

    from . import worker
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    worker.load_kinds()                  # a spawned process starts empty: register the *_jobs kinds again
    ctx = worker.Context.from_env()
    if "mark_copy" in kinds:             # load the mark model now (~5 s), not while someone waits for their first page
        try:
            from . import robust
            robust._model()
        except Exception as e:  # noqa: BLE001 - the job itself reports a missing model properly
            print(f"marks: model not preloaded: {e}", file=sys.stderr, flush=True)
    listen = psycopg.connect(ctx.dsn, autocommit=True)
    listen.execute("listen vdr_jobs")
    idle_since = time.monotonic()
    while True:
        if worker.run_once(ctx.dsn, ctx.store, ctx.master, ctx.mark_key, kinds=kinds, ctx=ctx):
            idle_since = time.monotonic()
            continue
        if not permanent and time.monotonic() - idle_since > IDLE_EXIT:
            return
        for _ in listen.notifies(timeout=2.0, stop_after=1):
            pass


def queue_counts(dsn: str) -> dict[str, int]:
    """Jobs queued or being worked on, per kind."""
    import psycopg
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        return dict(c.execute("select kind, count(*) from job where status in ('queued', 'running') group by kind").fetchall())


def supervise(pools: dict[str, Pool] | None = None, only: list[str] | None = None, stop: "threading.Event | None" = None) -> None:
    """Keep each pool at the size its queue and the memory budget call for. Stops on SIGTERM, or when
    `stop` is set (tests run it in a thread)."""
    from . import worker
    pools = pools_from_env(pools if pools is not None else all_pools())
    if only:
        pools = {k: v for k, v in pools.items() if k in only}
    budget, cg = ram_budget(), Cgroups()
    ctx = worker.Context.from_env()
    procs: dict[str, list[tuple[mp.Process, str]]] = {k: [] for k in pools}
    spawn = mp.get_context("spawn")
    seq = 0
    stopping = False

    def on_signal(*_):
        nonlocal stopping
        stopping = True
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, on_signal)
        signal.signal(signal.SIGINT, on_signal)
    print(f"job pools: {', '.join(f'{k} {p.workers}..{p.max} x {p.mem_mb} MB' for k, p in pools.items())}; "
          f"budget {budget} MB; per-worker cgroups {'on' if cg.root else 'off'}", flush=True)
    last_chores = 0.0
    while not stopping and not (stop is not None and stop.is_set()):
        for name in pools:
            alive = []
            for p, cgname in procs[name]:
                if p.is_alive():
                    alive.append((p, cgname))
                else:
                    p.join(0)
                    cg.remove(cgname)
            procs[name] = alive
        try:
            queued = queue_counts(ctx.dsn)
        except Exception as e:  # noqa: BLE001 - the database being away for a moment stops nothing
            print(f"supervisor: {e}", file=sys.stderr, flush=True)
            queued = {}
        used = sum(pools[n].mem_mb * len(procs[n]) for n in pools)
        for name, pool in pools.items():
            running = len(procs[name])
            want = target_size(pool, sum(queued.get(k, 0) for k in pool.kinds), running, used, budget)
            for i in range(running, want):
                seq += 1
                p = spawn.Process(target=_worker_main, args=(name, pool.kinds, i < pool.workers), daemon=False)
                p.start()
                cgname = f"{name}-{seq}"
                cg.place(p.pid, cgname, pool.mem_mb)
                procs[name].append((p, cgname))
                used += pool.mem_mb
        if time.monotonic() - last_chores > 60:
            last_chores = time.monotonic()
            try:
                worker.chores(ctx)
            except Exception as e:  # noqa: BLE001
                print(f"chores: {e}", file=sys.stderr, flush=True)
        if stop is not None:
            stop.wait(TICK)
        else:
            time.sleep(TICK)
    for name in procs:
        for p, _ in procs[name]:
            p.terminate()
    for name in procs:
        for p, cgname in procs[name]:
            p.join(10)
            cg.remove(cgname)


def main() -> None:
    supervise(only=[a for a in sys.argv[1:] if not a.startswith("-")] or None)


if __name__ == "__main__":     # pragma: no cover
    # Run the one dataroom.jobs module, not this __main__ copy of it: the *_jobs modules import
    # dataroom.jobs, so its Pool, POOLS and _worker_main are the ones everything else sees.
    from dataroom import jobs as _jobs
    _jobs.main()
