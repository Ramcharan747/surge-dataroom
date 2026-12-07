"""Rescans of stored originals when ClamAV's signatures or our YARA rules change.

Every version's gate record says which signature version (ClamAV's daily number) and which rule set
scanned it (file_gate.sig_version, rules_version, migration 055). Every minute the worker's chores
(worker.chores) ask gate_rescan_due() for current versions scanned with older ones, at most once per
`rescan_min_hours` (app_settings, default 24) for each version, and queue a low-priority `scan` job with
{"rescan": "update"} for each, in the existing scan pool (no new pool, so the 3,072 MB worker budget is
unchanged). The job decrypts the stored original, streams it to clamd, and has the document service read
it with the YARA rules (job kind "yara", in its check pool, in the sandboxed child). A new find holds the
file at once for everyone (gate_rescanned_v2) and emails the room's admins; a clean result only records
the versions.

yara_local() is the part that runs in the sandboxed child.
"""
from __future__ import annotations

import time
import zipfile
from pathlib import Path

OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def yara_local(src: Path, policy: dict | None = None) -> dict:
    """The second engine over a stored original and everything unpacked from it, as at upload. Returns
    {"hits": [...], "version": ..., "ms": ...}; never raises for what it finds (the worker decides)."""
    from . import active, yarascan
    from .pipeline import Blocked
    from .scanpolicy import Policy
    pol = Policy.from_json(policy)
    if not yarascan.available():
        return {"hits": [], "version": yarascan.engine_version(), "ms": 0, "skipped": True}
    deadline = time.monotonic() + max(5, pol.time_budget - 10)
    sc = yarascan.Scanner(pol.waive, pol.decode_mb << 20, deadline)
    sc.match_file(src)
    with src.open("rb") as f:
        head = f.read(1024)
    try:
        if b"%PDF-" in head:
            import pikepdf
            try:
                with pikepdf.open(src) as pdf:
                    active.inspect_pdf(pdf, pol, sc)
            except (pikepdf.PdfError, RecursionError):
                pass
        elif head.startswith(b"PK\x03\x04"):
            fam = "odf" if _is_odf(src) else "ooxml"
            active.inspect_office(src, "", fam, pol, sc, deadline)
        elif head.startswith(OLE):
            found = {"vba": False, "xlm": False, "macro_modules": 0, "autoexec": [], "suspicious": [], "olevba": None}
            active._olevba(src, found, sc)
        elif head.startswith(b"{\\rt"):
            active.inspect_office(src, "rtf", "rtf", pol, sc, deadline)
    except Blocked as b:
        if b.code == "link":                       # a remote template found now: held like at upload
            return {"hits": [{"rule": b.rule or "remote link", "code": "link", "where": "relationships",
                              "description": str(b)[:200]}], "version": yarascan.engine_version(), "ms": sc.ms()}
        # a limit: the file passed these limits at upload; nothing new to say about it here
    return {"hits": sc.hits, "version": yarascan.engine_version(), "rules": yarascan.rules_version(), "ms": sc.ms(),
            "skipped": sc.skipped}


def _is_odf(src: Path) -> bool:
    try:
        with zipfile.ZipFile(src) as z:
            return "mimetype" in z.namelist()
    except (zipfile.BadZipFile, OSError):
        return False
