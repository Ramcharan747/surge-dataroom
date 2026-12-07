"""Scan time and clamd's memory on sample files, against the real ClamAV daemon.

Each file is streamed to clamd with INSTREAM (dataroom/scan.py, as the worker does) three times.
clamd keeps a cache of files it found clean (by hash), so only the first scan of a file reads it:
"ms" is that first scan, "ms_cached" the median of the other two. clamd's resident memory is
read from /proc every 20 ms while the scans run, so the peak is clamd's own, not ours.

    cd backend && .venv/bin/python ../scripts/measure_clamd.py [socket] [extra files...]

Writes nothing outside a temporary folder, which it removes.
"""
from __future__ import annotations

import json
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parents[1] / "backend"
sys.path[:0] = [str(HERE), str(HERE / "tests")]


def clamd_pid() -> int:
    return int(subprocess.run(["pgrep", "-xo", "clamd"], capture_output=True, text=True, check=True).stdout.split()[0])


def rss_mb(pid: int) -> float:
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) / 1024
    return 0.0


def measure(path: Path, sock: str, pid: int) -> dict:
    from dataroom import scan
    times, peak, stop = [], [0.0], threading.Event()

    def watch():
        while not stop.is_set():
            peak[0] = max(peak[0], rss_mb(pid))
            stop.wait(0.02)

    before = rss_mb(pid)
    t = threading.Thread(target=watch)
    t.start()
    try:
        for _ in range(3):
            r = scan.scan_file(path, sock)
            times.append(r.ms)
    finally:
        stop.set()
        t.join()
    return {"bytes": path.stat().st_size, "status": r.status, "signature": r.signature, "ms": times[0], "ms_cached": statistics.median(times[1:]),
            "ms_all": times, "clamd_rss_before_mb": round(before), "clamd_rss_peak_mb": round(peak[0]),
            "clamd_rss_after_mb": round(rss_mb(pid))}


def make_noise(path: Path, mb: int) -> Path:
    block = os.urandom(1024 * 1024)
    with path.open("wb") as f:
        for _ in range(mb):
            f.write(block)
    return path


def main() -> None:
    import samples
    from fake_clamd import EICAR
    from test_gate import hidden_xlsx, hostile_pdf, tracked_docx
    from test_pipeline import make_pdf
    from dataroom import scan

    sock = sys.argv[1] if len(sys.argv) > 1 else "/run/clamav/clamd.ctl"
    extra = [Path(p) for p in sys.argv[2:]]
    pid = clamd_pid()
    out = {"engine": scan.version(sock), "clamd_pid": pid, "clamd_rss_idle_mb": round(rss_mb(pid)), "files": {}}
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        files = {
            "EICAR in a text file": work / "eicar.txt",
            "pdf, 3 pages": make_pdf(work / "p3.pdf", pages=3),
            "pdf, 100 pages": make_pdf(work / "p100.pdf", pages=100),
            "pdf, 500 pages": make_pdf(work / "p500.pdf", pages=500),
            "pdf with scripts, attachment, XMP, photo": hostile_pdf(work / "hostile.pdf"),
            "docx with tracked changes and comments": tracked_docx(work / "tracked.docx"),
            "xlsx with hidden sheet and rows": hidden_xlsx(work / "hidden.xlsx"),
        }
        files["EICAR in a text file"].write_bytes(EICAR + b"\n")
        try:
            office = samples.office_samples(work / "office")
            for k in ("docx", "xlsx", "pptx"):
                if k in office:
                    files[f"{k} (LibreOffice sample)"] = office[k]
        except Exception as e:  # noqa: BLE001 - LibreOffice missing: measure the rest
            out["office_samples"] = f"skipped: {e}"
        for name, p in samples.image_samples(work / "img").items():
            files[f"image {name}"] = p
        for mb in (1, 10, 50, 200):
            files[f"random bytes, {mb} MB"] = make_noise(work / f"noise{mb}.bin", mb)
        for p in extra:
            files[f"{p.name} ({p.stat().st_size // (1024 * 1024)} MB)"] = p
        for name, p in files.items():
            out["files"][name] = measure(p, sock, pid)
            print(f"{name:45} {out['files'][name]['status']:9} {out['files'][name]['ms']:>7} ms  "
                  f"clamd {out['files'][name]['clamd_rss_before_mb']} -> peak {out['files'][name]['clamd_rss_peak_mb']} MB", flush=True)
    out["clamd_rss_end_mb"] = round(rss_mb(pid))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
