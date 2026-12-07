"""Your devices, the re-check for risky actions, and the Admins' list of locks and bans (Package Z).

Sign-in itself (codes, counting, locks and bans) is in api.py; the rules are in the database
(db/migrations/053_signin_protection.sql). Every route here acts as the signed-in person.

Re-check: a risky action (a role change, unlocking or lifting a ban; later changing an email address and
downloading a whole folder) needs a right emailed code within the last 10 minutes. A sign-in counts. Without
one the route answers 428 with signin.RECHECK; the app then asks for a code (POST /api/auth/recheck/start and
/verify) and repeats the request. need_fresh() is the one check, for routes that add risky actions later.
"""
from __future__ import annotations

import secrets

from fastapi import Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from . import seams, signin
from .mailer import code_mail, unlocked_mail


class CodeIn(BaseModel):
    code: str = Field(max_length=20)


def need_fresh(x: seams.Ctx, c, request: Request) -> None:
    """428 unless this session typed a right emailed code within the last FRESH_MINUTES."""
    tok = request.cookies.get(x.cookie, "")
    if not c.execute("select session_fresh(%s, %s) as ok", (x.sha(tok.encode()), signin.FRESH_MINUTES)).fetchone()["ok"]:
        raise HTTPException(428, signin.RECHECK)


@seams.routes
def mount(x: seams.Ctx) -> None:
    app, db, settings, mailer = x.app, x.db, x.settings, x.mailer

    def current(request: Request) -> bytes:
        return x.sha(request.cookies.get(x.cookie, "").encode())

    # ------------------------------------------------------------------ re-check
    @app.post("/api/auth/recheck/start")
    def recheck_start(request: Request, uid: str = Depends(x.user)):
        code = f"{secrets.randbelow(10 ** 6):06d}"
        with db.tx(uid) as c:
            email = c.execute("select my_email() as e").fetchone()["e"]
            stored = c.execute("select auth_start(%s, %s) as ok", (email, x.sha(email.encode(), code.encode(), settings.mark_key))).fetchone()["ok"]
        if not stored:
            raise HTTPException(429, "Several codes were sent to your address already. Wait a few minutes and try again.")
        m = code_mail(code, x.cfg.get()["code_minutes"])
        mailer.send(email, m.subject, m.text, m.html, m.kind, m.priority)
        return {"sent": True, "email": email, **({"dev_code": code} if settings.dev_codes else {})}

    @app.post("/api/auth/recheck/verify")
    def recheck_verify(body: CodeIn, request: Request, uid: str = Depends(x.user)):
        with db.tx(uid) as c:
            email = c.execute("select my_email() as e").fetchone()["e"]
            ok = c.execute("select recheck_verify(%s, %s) as ok",
                           (x.sha(email.encode(), body.code.strip().encode(), settings.mark_key), current(request))).fetchone()["ok"]
            st = None if ok else c.execute(
                "select signin_failed(%s, %s, %s, %s, 'wrong', %s::inet[]) as st",
                (email, x.ip(request), signin.device_key(settings.mark_key, getattr(request.state, "device", None)),
                 request.headers.get("user-agent", "")[:300], signin.never_ban())).fetchone()["st"]
        if st == "locked":
            raise HTTPException(signin.REFUSED_STATUS, signin.REFUSED)
        if not ok:
            raise HTTPException(401, "That code is wrong or has expired")
        return {"ok": True}

    # ------------------------------------------------------------------ your devices
    @app.post("/api/account/sessions/{sid}/end")
    def end_one(sid: str, request: Request, uid: str = Depends(x.user)):
        with db.tx(uid) as c:
            mine = c.execute("select id from my_sessions(%s) where current", (current(request),)).fetchone()
            if mine and str(mine["id"]) == sid:
                raise HTTPException(400, "Use Sign out for this device")
            if not c.execute("select end_my_session(%s) as ok", (sid,)).fetchone()["ok"]:
                raise HTTPException(404, "That device is already signed out")
        return {"ok": True}

    @app.post("/api/account/sign-out-everywhere")
    def everywhere(response: Response, uid: str = Depends(x.user)):
        with db.tx(uid) as c:
            n = c.execute("select end_all_my_sessions() as n").fetchone()["n"]
        response.delete_cookie(x.cookie, path="/")
        return {"ended": n}

    # ------------------------------------------------------------------ locks and bans (Settings, Security and sign-in)
    @app.get("/api/settings/signin-blocks")
    def blocks(uid: str = Depends(x.user)):
        with db.tx(uid) as c:
            x.staff_only(c)
            rows = c.execute("select * from signin_blocks()").fetchall()
            admin = c.execute("select is_admin() as ok").fetchone()["ok"]
        for r in rows:
            r["device"] = signin.browser(r.pop("device_agent")) if r["kind"] == "device" else None
            r["place"] = signin.place(str(r["device_ip"])) if r.get("device_ip") else ""
        return {"blocks": rows, "can_lift": admin}

    @app.post("/api/settings/signin-blocks/{bid}/lift")
    def lift(bid: int, request: Request, uid: str = Depends(x.user)):
        with db.tx(uid) as c:
            if not c.execute("select is_admin() as ok").fetchone()["ok"]:
                raise HTTPException(403, "Only an admin can unlock sign-in")
            need_fresh(x, c, request)
            r = c.execute("select * from signin_lift(%s)", (bid,)).fetchone()
            by = c.execute("select name from account where id = me()").fetchone()["name"]
        if r and r["notify"]:
            m = unlocked_mail(r["notify"], by)
            mailer.send(r["notify"], m.subject, m.text, m.html, m.kind, m.priority)
        return {"ok": True, "kind": r["kind"] if r else None}
