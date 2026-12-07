"""Tables from a stress run's results directory (Package L): per scenario, locust's p50/p95/p99 and errors per
request, and the monitor's peaks.   summarize.py RESULTS_DIR > summary.md"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

R = Path(sys.argv[1])
ORDER = ["read1", "read50", "read200", "read500", "mix", "drop", "upload"]


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


for name in ORDER:
    stats = R / f"{name}_stats.csv"
    if not stats.exists():
        continue
    print(f"\n### {name}\n")
    print("| Request | Count | Errors | p50 ms | p95 ms | p99 ms | max ms | per s |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|")
    for r in csv.DictReader(stats.open()):
        label = r["Name"] or "all"
        print(f"| {label} | {r['Request Count']} | {r['Failure Count']} | {r['50%']} | {r['95%']} | {r['99%']} | "
              f"{round(float(r['Max Response Time']))} | {float(r['Requests/s']):.2f} |")
    mon = R / f"{name}-monitor.csv"
    if mon.exists():
        rows = list(csv.DictReader(mon.open()))
        def peak(col, f=max):
            vals = [num(x[col]) for x in rows if num(x[col]) is not None and num(x[col]) >= 0]
            return round(f(vals)) if vals else None
        cpu = [num(x["api_cpu_pct"]) for x in rows if num(x["api_cpu_pct"]) is not None and 0 <= num(x["api_cpu_pct"]) < 1000]
        print(f"\nMonitor ({len(rows)} samples, 2 s): API RSS peak {peak('api_rss_mb')} MB, API CPU mean "
              f"{round(sum(cpu) / len(cpu)) if cpu else None}% peak {peak('api_cpu_pct')}% (of one core; 200% is all its cores), "
              f"worker RSS peak {peak('worker_rss_mb')} MB, worker CPU peak {peak('worker_cpu_pct')}%, convert RSS peak "
              f"{peak('convert_rss_mb')} MB, Postgres (test database) CPU peak {peak('pg_cpu_pct') if 'pg_cpu_pct' in rows[0] else 'n/a'}%, server MemAvailable low {peak('mem_available_mb', min)} MB, store peak "
              f"{peak('store_mb')} MB, mark_copy queue peak {peak('q_mark_copy')}, copies ready {rows[0]['copies_ready']} to "
              f"{rows[-1]['copies_ready']}, pages marked {rows[0]['pages_marked']} to {rows[-1]['pages_marked']} in {rows[-1]['t']} s.")
    exc = R / f"{name}_exceptions.csv"
    fails = R / f"{name}_failures.csv"
    if fails.exists():
        fr = list(csv.DictReader(fails.open()))
        if fr:
            print("\nErrors: " + "; ".join(f"{x['Name']} {x['Error'][:80]} x{x['Occurrences']}" for x in fr[:8]))
