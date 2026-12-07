"""Package Y: time and stored size of the one-time analysis per page, and the worker's peak memory, on the
live room's documents (demo and test files only on 16 Nov 2026; label the numbers as demo).

Read only: the version list is read in a read-only transaction, each version is decrypted in memory with the
product's own code, analysed with analysis.analyse_pdf (exactly what the `analyse` job does, minus the
database writes), and only numbers are printed. Nothing decrypted is written to disk except the one
temporary file copies.page_prints needs, inside a private temporary directory that is deleted at once.

    sudo nice -n 19 ionice -c3 /srv/dataroom/backend/.venv/bin/python -I scripts/measure_analysis.py /tmp/vdr-analysis/backend > out.json
"""
import hashlib
import json
import os
import resource
import statistics
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else "/srv/dataroom/backend")
from dataroom import analysis, worker  # noqa: E402,F401 - worker: what an analyse worker process has imported
from dataroom.crypto import Master, decrypt_bytes, encrypt_bytes  # noqa: E402
from dataroom.storage import LocalStore  # noqa: E402

idle_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
env = {}
for line in Path("/srv/dataroom/.env").read_text().splitlines():
    if "=" in line and not line.lstrip().startswith("#"):
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
master = Master(bytes.fromhex(env["VDR_MASTER_KEY"]))
store = LocalStore(env.get("VDR_STORE_DIR", "/srv/dataroom/var/store"))
SQL = r"""set default_transaction_read_only = on;
select v.file_id, v.version, v.pages, v.storage_key, encode(v.wrapped_key, 'hex'), v.aad
from vdr.file_version v order by v.file_id, v.version;"""
rows = subprocess.run(["sudo", "-u", "postgres", "psql", "-p", "5433", "-d", "dataroom", "-At", "-F", "\x1f", "-c", SQL],
                      capture_output=True, text=True, check=True, cwd="/tmp").stdout

seen, pages, docs, fonts_total = set(), [], 0, 0
shared_pages = 0
records_seen: set = set()
doc_times: list = []
font_sizes: list = []
for line in rows.splitlines():
    parts = line.split("\x1f")
    if len(parts) != 6:
        continue
    fid, ver, npages, key, wrapped, aad = parts
    try:
        pdf = decrypt_bytes(store.get(key), master, bytes.fromhex(wrapped), aad)
    except Exception:                       # blob gone (a removed file)
        continue
    sha = hashlib.sha256(pdf).digest()
    if sha in seen:                         # the same bytes again: the job would share the analysis, no work
        continue
    seen.add(sha)
    docs += 1
    t = time.perf_counter()
    prints = analysis.doc_prints(pdf)
    t_prints = (time.perf_counter() - t) / max(1, len(prints))
    todo = []
    for n, h in enumerate(prints, 1):
        if h in records_seen:
            shared_pages += 1
        else:
            records_seen.add(h)
            todo.append(n)
    times: dict = {}
    real = analysis.analyse_page

    def timed(doc, n, h, fonts_out, need_font):
        t0 = time.perf_counter()
        r = real(doc, n, h, fonts_out, need_font)
        times[n] = time.perf_counter() - t0
        return r
    analysis.analyse_page = timed
    t = time.perf_counter()
    recs, fonts = analysis.analyse_pdf(pdf, todo, prints) if todo else ({}, {})
    whole = time.perf_counter() - t
    analysis.analyse_page = real
    fonts_total += len(fonts)
    font_bytes = sum(len(analysis.pack(f)) for f in fonts.values())
    doc_times.append((len(todo), whole + t_prints * len(prints)))
    for n, rec in recs.items():
        packed = analysis.pack(rec)
        _, blob = encrypt_bytes(packed, master, "measure")
        pages.append({"t": times[n] + t_prints, "packed": len(packed), "stored": len(blob), "json": len(json.dumps(rec, separators=(",", ":"))),
                      "scan": bool(rec["text"]["reason"]), "chars": len(rec["layout"]["chars"]), "table": rec["tables"]["flag"],
                      "blocks": len(rec["blocks"]), "fonts": len(rec["fonts"])})
    if fonts:
        font_sizes.extend(len(analysis.pack(f)) for f in fonts.values())

peak_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


def summary(xs):
    xs = sorted(xs)
    if not xs:
        return None
    return {"n": len(xs), "median": statistics.median(xs), "p90": xs[int(0.9 * (len(xs) - 1))], "max": xs[-1], "sum": sum(xs)}


digital = [p for p in pages if not p["scan"]]
scans = [p for p in pages if p["scan"]]
out = {
    "label": "demo: live room's demo and test documents, 16 Nov 2026",
    "distinct_documents": docs, "pages_analysed": len(pages), "pages_shared_by_fingerprint": shared_pages,
    "fonts_fingerprinted": fonts_total,
    "seconds_per_page": {"all": summary([p["t"] for p in pages]), "digital": summary([p["t"] for p in digital]),
                         "scan_before_ocr": summary([p["t"] for p in scans])},
    "stored_bytes_per_page": {"all": summary([p["stored"] for p in pages]), "digital": summary([p["stored"] for p in digital]),
                              "scan_before_ocr": summary([p["stored"] for p in scans])},
    "json_bytes_per_page": summary([p["json"] for p in pages]),
    "font_record_bytes": summary(font_sizes),
    "whole_document_seconds_per_page": summary([t / n for n, t in doc_times if n]),
    "table_flagged_pages": sum(p["table"] for p in pages),
    "peak_rss_mb": round(peak_kb / 1024, 1), "rss_after_imports_mb": round(idle_kb / 1024, 1),
}
print(json.dumps(out, indent=1))
