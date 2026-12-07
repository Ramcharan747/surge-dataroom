"""The upload scanner's routes and what people see of a hold (docs/SCANNER.md, items 8 and 9).

    POST /api/files/{id}/release   an admin releases a held file, with a reason (audited as file.released)
    GET  /api/scanner              staff: how fresh the virus signatures are, the engines and the settings

What a hold shows:
    staff            the reason, the engine that held it, and whether an admin can release it
    the sender       "Being checked", unless the hold is one they can fix (a wrong type, a damaged file,
                     too many pages, or a password when Surge chose to refuse those): then the plain reason.
                     A threat is never explained to the person who sent it.
"""
from __future__ import annotations

import psycopg
from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

CHECKING = "checking"


class ReleaseIn(BaseModel):
    reason: str = Field(min_length=4, max_length=500)


def _tells(hold) -> bool:
    return bool(isinstance(hold, dict) and hold.get("tell"))


def mask_upload(u: dict, is_staff: bool) -> dict:
    """An upload row as its viewer may see it. Rows without a hold (made before 055, or a failure) are
    shown as before, except that an outsider never reads a held reason without a hold that tells."""
    hold = u.pop("hold", None)
    if is_staff:
        if hold is not None:
            u["hold"] = hold
        return u
    if u.get("stage") == "held" and not _tells(hold):
        u["stage"], u["reason"] = CHECKING, None
        if u.get("file_status") == "blocked":
            u["file_status"], u["block_reason"] = CHECKING, None
    return u


def mask_file(f: dict, is_staff: bool) -> dict:
    """A file in a room listing. Staff see the hold; someone outside Surge sees a held file as being checked."""
    hold = f.pop("hold", None)
    up = f.get("upload") or None
    up_hold = up.pop("hold", None) if isinstance(up, dict) else None
    if is_staff:
        if hold is not None or up_hold is not None:
            f["hold"] = hold or up_hold
        return f
    if f.get("status") == "blocked" and not _tells(hold or up_hold):
        f["status"], f["block_reason"] = CHECKING, None
    if isinstance(up, dict) and up.get("stage") == "held" and not _tells(up_hold):
        up["stage"], up["reason"] = CHECKING, None
    return f


def mount(app: FastAPI, db, user, one) -> None:
    @app.post("/api/files/{file_id}/release")
    def file_release(file_id: str, body: ReleaseIn, uid: str = Depends(user)):
        """Release a held file: an admin only, with a reason, logged. A hold at upload goes back through every
        check with that one hold waived; a hold from a later rescan puts the file back as it was."""
        with db.tx(uid) as c:
            if not c.execute("select is_admin() as ok").fetchone()["ok"]:
                raise HTTPException(403, "Only an admin can release a held file")
            f = one(c, "select id, status, hold from file where id = %s", (file_id,))
            up = c.execute("""select id from upload where file_id = %s and stage = 'held' order by created_at desc limit 1""",
                           (file_id,)).fetchone()
            try:
                with c.transaction():
                    if f["hold"] is not None and f["status"] == "blocked":
                        prev = c.execute("select file_release(%s, %s) as st", (file_id, body.reason)).fetchone()["st"]
                        return {"status": prev, "stage": "ready"}
                    if up is None:
                        raise HTTPException(409, "This file is not held")
                    st = c.execute("select upload_release(%s, %s) as st", (up["id"], body.reason)).fetchone()["st"]
                    return {"status": "checking", "stage": st, "upload_id": str(up["id"])}
            except psycopg.errors.InvalidParameterValue as e:
                raise HTTPException(409, e.diag.message_primary) from None
            except psycopg.errors.InsufficientPrivilege:
                raise HTTPException(403, "Only an admin can release a held file") from None

    @app.get("/api/scanner")
    def scanner(uid: str = Depends(user)):
        """Staff: the signatures' age at the worker's last look, the engines' versions and the scanner settings."""
        from . import yarascan
        with db.tx(uid) as c:
            if not c.execute("select is_staff() as ok").fetchone()["ok"]:
                raise HTTPException(404, "Not found")
            sig = c.execute("select scanner_status() as s").fetchone()["s"] or {}
            sets = c.execute("select * from scan_settings()").fetchone()
        try:
            from oletools import olevba
            ole = f"oletools {olevba.__version__}"
        except ImportError:
            ole = None
        return {"signatures": sig, "rules": yarascan.rules_version(), "yara": yarascan.engine_version() if yarascan.available() else None,
                "olevba": ole, "settings": sets}
