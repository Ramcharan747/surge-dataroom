"""Recording what the upload gate found for a version made in a request (an edit, a redaction).
Uploads record theirs in the worker (dataroom/worker.py, finish)."""
from __future__ import annotations

import secrets

from psycopg.types.json import Jsonb

from . import yarascan
from .crypto import encrypt_bytes


def record_gate(c, store, master, file_id: str, version: int, report) -> None:
    """The scan result, what was removed and flagged, and the Office copy without hidden details
    for outside editors when the check made one, and which engines read it with which versions
    (gate_record_v2, 055). Once per version."""
    out = {}
    if report.outside is not None and report.outside.exists():
        key = f"files/{file_id}/outside/{secrets.token_hex(8)}.{report.kind}"
        wrapped, blob = encrypt_bytes(report.outside.read_bytes(), master, key)
        store.put(key, blob)
        out = {"key": key, "wrapped": wrapped, "bytes": report.outside.stat().st_size}
    scan = report.scan or {}
    engines = list(getattr(report, "engines", None) or [])
    yara_ran = any(r.get("key") == "yara" and r.get("outcome") in ("passed", "incomplete") for r in engines)
    c.execute("select gate_record_v2(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
              (file_id, version, "clean" if scan.get("status") == "clean" else "not_scanned", scan.get("engine"), scan.get("ms"),
               Jsonb(report.scrubbed), Jsonb(report.flags), out.get("key"), out.get("wrapped"), out.get("key"), out.get("bytes"),
               Jsonb(engines), scan.get("sig_version"), yarascan.rules_version() if yara_ran else None))
