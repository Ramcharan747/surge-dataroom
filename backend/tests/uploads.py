"""Helpers for tests that upload: run the background stages, and read an upload's outcome the way
the one-request upload answered before uploads moved to the background (020)."""
from __future__ import annotations

import os
from pathlib import Path

from dataroom import worker
from dataroom.crypto import Master

STAGES = ("scan", "check", "convert", "ocr", "index")


def settle(app, kinds=STAGES) -> int:
    """Run queued stage jobs until there are none. Returns how many ran."""
    s = app.state.settings
    n = 0
    while worker.run_once(os.environ["VDR_WORKER_DSN"], app.state.store, Master(s.master_key), s.mark_key, kinds=kinds,
                          spool=Path(s.convert_dir) if s.convert_dir else None, clamd=s.clamd_socket, mailer=app.state.mailer):
        n += 1
    return n


def done(client, resp) -> dict:
    """Wait for an upload's stages and answer like the old one-request upload did."""
    r = resp.json() if hasattr(resp, "json") else resp
    if "upload_id" not in r:
        return r
    settle(client.app)
    u = client.get(f"/api/uploads/{r['upload_id']}").json()
    rep = u.get("report") or {}
    return {"id": r["id"], "folder_id": r.get("folder_id"), "upload_id": r["upload_id"], "stage": u["stage"],
            "status": u["file_status"], "reason": u["reason"], "pages": u["pages"], "version": u["version"],
            "removed": rep.get("removed", []), "kind": rep.get("kind"), "converted": rep.get("converted"),
            "notes": rep.get("notes", []), "scrubbed": rep.get("scrubbed", []), "flags": rep.get("flags", [])}
