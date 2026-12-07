"""Peak memory and CPU time of each job kind, per file or per page, on sample files.

Each measurement runs in a fresh process and is read back with wait4(), so the numbers include
everything that process started and waited for (LibreOffice, the sandbox child). The virus scan
is measured against tests/fake_clamd.py: that is the cost of streaming a file over clamd's socket,
not of ClamAV itself (see docs/DECISIONS.md, "Job pools", for ClamAV's own published figures).

    cd backend && .venv/bin/python ../scripts/measure_jobs.py [outdir]

Writes nothing outside a temporary folder (or outdir), which it removes.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parents[1] / "backend"
sys.path[:0] = [str(HERE), str(HERE / "tests")]
PY = sys.executable


def run(code: str, *args: str, env: dict | None = None) -> dict:
    """Run `code` in a fresh Python, wait for it, return its wall time, peak memory and CPU time."""
    t = time.monotonic()
    p = subprocess.Popen([PY, "-c", code, *args], cwd=HERE, env={**os.environ, **(env or {})},
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    _, status, ru = os.wait4(p.pid, 0)
    out = p.stdout.read().decode().strip()
    err = p.stderr.read().decode().strip()
    if status != 0:
        raise RuntimeError(f"measurement failed: {err[-800:]}")
    return {"wall_s": round(time.monotonic() - t, 2), "peak_mb": round(ru.ru_maxrss / 1024), "cpu_s": round(ru.ru_utime + ru.ru_stime, 2),
            "out": out}


def baseline() -> dict:
    """A worker process that has imported what it needs and done nothing."""
    return run("import psycopg, dataroom.worker, dataroom.pipeline, dataroom.scan, dataroom.crypto")


def make_big(path: Path, mb: int) -> Path:
    block = os.urandom(1024 * 1024)
    with path.open("wb") as f:
        for _ in range(mb):
            f.write(block)
    return path


def main() -> None:
    from fake_clamd import FakeClamd
    import samples
    from test_pipeline import make_pdf
    from test_gate import hostile_pdf, tracked_docx

    work = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="vdr-measure-"))
    work.mkdir(parents=True, exist_ok=True)
    res: dict = {"baseline": baseline()}
    try:
        # ---- scan: the worker streams the file to clamd
        clamd = FakeClamd(work / "clamd.ctl", stream_max=300 * 1024 * 1024).start()
        res["scan"] = {}
        for mb in (1, 10, 50, 200):
            f = make_big(work / f"r{mb}.bin", mb)
            r = run("import sys; from dataroom import scan; r = scan.scan_file(sys.argv[1], sys.argv[2]); print(r.status, r.ms)", str(f), str(clamd.path))
            res["scan"][f"{mb} MB"] = r
            f.unlink()
        clamd.stop()

        # ---- the worker's own bookkeeping: put the parts together and encrypt a copy, streaming
        res["encrypt"] = {}
        for mb in (10, 200):
            f = make_big(work / f"e{mb}.bin", mb)
            r = run("import sys, os; from pathlib import Path; from dataroom.crypto import Master, encrypt_stream\n"
                    "m = Master(os.urandom(32))\n"
                    "with open(sys.argv[1], 'rb') as a, open(sys.argv[1] + '.enc', 'wb') as b: encrypt_stream(a, b, m, 'k')", str(f))
            res["encrypt"][f"{mb} MB"] = r
            f.unlink(); Path(str(f) + ".enc").unlink(missing_ok=True)

        # ---- check: the sandbox child reads and cleans the file
        files: dict[str, Path] = {
            "pdf, 3 pages": make_pdf(work / "p3.pdf", pages=3),
            "pdf, 100 pages": make_pdf(work / "p100.pdf", pages=100),
            "pdf, 500 pages": make_pdf(work / "p500.pdf", pages=500),
            "pdf with scripts, attachment, XMP, photo": hostile_pdf(work / "hostile.pdf"),
            "docx with tracked changes": tracked_docx(work / "tracked.docx"),
        }
        imgs = samples.image_samples(work / "img")
        files["jpg photo"] = imgs["jpg"]
        have_lo = shutil.which("soffice") is not None
        if have_lo:
            office = samples.office_samples(work / "office")
            for k in ("docx", "xlsx", "pptx"):
                files[f"{k} sample"] = office[k]
        res["check"] = {}
        for label, f in files.items():
            out = work / ("chk-" + f.name)
            out.mkdir()
            r = run("import sys; from dataroom.sandbox import main; sys.exit(main(sys.argv[1:]))", "check", str(f), f.name, str(out), "0")
            res["check"][label] = {**r, "bytes": f.stat().st_size}
            shutil.rmtree(out)

        # ---- convert: LibreOffice (or the image decoder), then the clean step, as the service runs them
        res["convert"] = {}
        if have_lo:
            from dataroom import convert
            tmpl = convert.clean_profile(work)
            for k in ("docx", "xlsx", "pptx"):
                job = work / f"cv-{k}"
                job.mkdir()
                shutil.copyfile(office[k], job / f"input.{k}")
                r = run("import sys; from pathlib import Path; from dataroom import convert\n"
                        "job = Path(sys.argv[1]); out = convert.office_to_pdf(job, job / ('input.' + sys.argv[2]), sys.argv[2], Path(sys.argv[3]))\n"
                        "print(out.stat().st_size)", str(job), k, str(tmpl))
                res["convert"][k] = r
                shutil.rmtree(job)
        job = work / "cv-img"
        job.mkdir()
        r = run("import sys; from dataroom.convert import image_to_pdf; print(image_to_pdf(sys.argv[1], sys.argv[2]))", str(imgs["jpg"]), str(job / "o.pdf"))
        res["convert"]["jpg"] = r
        shutil.rmtree(job)

        # ---- marks: render every page and add the invisible mark, per page
        res["marks"] = {}
        for pages in (1, 10, 30):
            pdf = make_pdf(work / f"m{pages}.pdf", pages=pages)
            store = work / f"store{pages}"
            r = run("import sys, os; from pathlib import Path; from dataroom.copies import build_copy; from dataroom.crypto import Master\n"
                    "from dataroom.storage import LocalStore; from dataroom import mark\n"
                    "n = build_copy(Path(sys.argv[1]), 'c1', mark.new_code(), b'k' * 32, Master(os.urandom(32)), LocalStore(sys.argv[2])); print(n)",
                    str(pdf), str(store))
            res["marks"][f"{pages} pages"] = {**r, "cpu_s_per_page": round(r["cpu_s"] / pages, 2)}
            shutil.rmtree(store, ignore_errors=True)
    finally:
        if len(sys.argv) <= 1:
            shutil.rmtree(work, ignore_errors=True)
    for v in res.values():
        if isinstance(v, dict):
            for x in v.values():
                if isinstance(x, dict):
                    x.pop("out", None)
    res.get("baseline", {}).pop("out", None)
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
