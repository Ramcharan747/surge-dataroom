"""Sample the stress instance every 2 s into a CSV (Package L). Read-only: /proc and catalog counts.

    monitor.py OUT.csv STORE_DIR api=PID worker=PID convert=PID ...

For each named group: the RSS of the process and all its children (MB) and its CPU use (% of one core).
Also MemAvailable, the store's size, and the job queue by kind and status, and marked copies made so far.
Stops when the file OUT.csv.stop appears. Writes a guard file OUT.csv.low when MemAvailable falls under
1 GB, which run.sh watches to end the scenario early.
"""
from __future__ import annotations

import csv
import os
import sys
import time
from pathlib import Path

import psycopg

OUT, STORE = Path(sys.argv[1]), Path(sys.argv[2])
GROUPS = dict(a.split("=", 1) for a in sys.argv[3:])
TICK = os.sysconf("SC_CLK_TCK")
DSN = os.environ["VDR_OWNER_DSN"]


def children() -> dict[int, list[int]]:
    kids: dict[int, list[int]] = {}
    for p in Path("/proc").iterdir():
        if p.name.isdigit():
            try:
                ppid = int((p / "stat").read_text().rsplit(")", 1)[1].split()[1])
            except (OSError, IndexError, ValueError):
                continue
            kids.setdefault(ppid, []).append(int(p.name))
    return kids


def tree(pid: int, kids) -> list[int]:
    out, todo = [], [pid]
    while todo:
        p = todo.pop()
        out.append(p)
        todo.extend(kids.get(p, []))
    return out


def rss_cpu(pids) -> tuple[float, int]:
    rss, ticks = 0, 0
    for p in pids:
        try:
            st = Path(f"/proc/{p}/stat").read_text().rsplit(")", 1)[1].split()
            ticks += int(st[11]) + int(st[12])
            for line in Path(f"/proc/{p}/status").read_text().splitlines():
                if line.startswith("VmRSS:"):
                    rss += int(line.split()[1])
        except (OSError, IndexError, ValueError):
            pass
    return rss / 1024, ticks


def pg_pids() -> list[int]:
    """Postgres backends serving the test database (their title names it): its CPU is not in the API's."""
    out = []
    for p in Path("/proc").iterdir():
        if p.name.isdigit():
            try:
                if b"dataroom_test" in (p / "cmdline").read_bytes() and (p / "comm").read_text().startswith("postgres"):
                    out.append(int(p.name))
            except OSError:
                pass
    return out


def mem_available() -> float:
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) / 1024
    return 0.0


def store_mb() -> float:
    total = 0
    for root, _, files in os.walk(STORE):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total / 2 ** 20


def main() -> None:
    kinds = ["mark_copy", "index", "scan", "check", "convert", "ocr", "cache_sweep"]
    cols = ["t", "mem_available_mb", "store_mb"] + [f"{g}_{m}" for g in GROUPS for m in ("rss_mb", "cpu_pct")] + \
           [f"q_{k}" for k in kinds] + [f"run_{k}" for k in kinds] + ["copies_ready", "copies_queued", "pages_marked", "pg_cpu_pct", "pg_backends"]
    prev: dict[str, int] = {}
    pg_prev: dict[int, int] = {}
    t0 = last = time.monotonic()
    c = psycopg.connect(DSN, autocommit=True)
    with OUT.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        n = 0
        while not Path(str(OUT) + ".stop").exists():
            kids = children()
            now = time.monotonic()
            row = [round(now - t0, 1), round(mem_available()), round(store_mb(), 1) if n % 5 == 0 else ""]
            for g, pid in GROUPS.items():
                rss, ticks = rss_cpu(tree(int(pid), kids))
                cpu = 100 * (ticks - prev.get(g, ticks)) / TICK / max(now - last, 1e-3)
                prev[g] = ticks
                row += [round(rss), round(cpu)]
            q = dict(((k, s), n) for k, s, n in c.execute(
                "select kind, status, count(*) from vdr.job where status in ('queued', 'running') group by 1, 2").fetchall())
            row += [q.get((k, "queued"), 0) for k in kinds] + [q.get((k, "running"), 0) for k in kinds]
            row += list(c.execute("""select count(*) filter (where status = 'ready'), count(*) filter (where status in ('queued', 'building')),
                                            coalesce(sum(pages_done), 0) from vdr.marked_copy""").fetchone())
            pids, pg_ticks = pg_pids(), 0
            for p in pids:
                _, t = rss_cpu([p])
                pg_ticks += t - pg_prev.get(p, t)
                pg_prev[p] = t
            row += [round(100 * pg_ticks / TICK / max(now - last, 1e-3)), len(pids)]
            w.writerow(row)
            f.flush()
            if row[1] < 1024:
                Path(str(OUT) + ".low").write_text(str(row[1]))
            last = now
            n += 1
            time.sleep(2)


if __name__ == "__main__":
    main()
