"""Settings: the Surge team, app-wide settings, your own account, and per-room rules.

Who may change what is decided in the database (db/migrations/007_settings.sql and 011_roles.sql):
staff accounts, roles and room access change only through functions that check the caller is an
active Admin, app settings only by an Admin under row-level security, room settings by the role's
permissions, and every change is written to the audit log there. This file
validates input so people get a plain message, and keeps a short-lived copy of the settings the
API itself needs on every request.
"""
from __future__ import annotations

import re
import threading
import time
from datetime import date, timedelta

from fastapi import Depends, FastAPI, HTTPException, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
STAGES = ["Setting up", "Live", "On hold", "Wrapping up"]
TZ = "America/Chicago"                   # a date picked in settings ends at midnight in Dallas, where Surge works

# Same bounds as the CHECK constraints in 007_settings.sql; the database refuses anything outside them anyway.
BOUNDS = {
    "idle_minutes": (5, 120, "Sign out after idle"),
    "session_hours": (1, 24, "Longest session"),
    "code_minutes": (5, 30, "Sign-in code expiry"),
    "page_rate": (10, 200, "Page fetch limit"),
    "flag_throttled": (1, 50, "Slowed-down threshold"),
    "flag_unseen_pages": (3, 500, "Pages fetched but not seen"),
    "default_access_days": (1, 730, "Default access length"),
    "email_lock_hours": (0, 720, "Locked email address"),          # 0: until an admin unlocks it (053)
    "ip_ban_hours": (1, 720, "Banned network address"),
    "device_ban_hours": (1, 720, "Banned device"),
    "sig_max_age_hours": (1, 720, "Oldest virus signatures allowed"),     # 055: older, and new files wait as not scanned
    "rescan_min_hours": (1, 720, "Rescan stored files at most every"),     # 055: after a signature or rule update
}
CHOICES = {"encrypted_policy": ("hold", "refuse")}      # 055: a password-protected file is held quietly, or refused with the reason
SWITCHES = {"flag_outside_viewer", "flag_shared_login", "scan_hold"}
FOLDERS = {"deal_folders": "deal_upload_folder", "investor_folders": "investor_upload_folder", "portfolio_folders": "portfolio_upload_folder"}


class AppConfig:
    """The few settings the API needs on every request, read again after `ttl` seconds or after a change here.

    Callers often ask from inside a transaction, so reading again takes a second connection from the same
    pool. Only the first read ever makes others wait. After that, one thread reads again and the others
    keep the values they have: when every other thread waited for that one while holding its connection,
    a busy process had none left for it, and every request stalled until the pool's 30 s timeout, again and
    again (load test, Package L: 100 people opening a file at once)."""

    def __init__(self, db, ttl: float):
        self.db, self.ttl, self._at, self._v, self._lock = db, ttl, 0.0, None, threading.Lock()

    def _read(self) -> None:
        with self.db.tx() as c:
            self._v = dict(c.execute("select * from app_config()").fetchone())
        self._at = time.monotonic()

    def get(self) -> dict:
        v = self._v
        if v is not None and time.monotonic() - self._at <= self.ttl:
            return v
        if v is None:                                    # nothing read yet: everyone waits for the first read
            with self._lock:
                if self._v is None:
                    self._read()
                return self._v
        if self._lock.acquire(blocking=False):           # stale: one thread reads again, nobody waits for it
            try:
                if time.monotonic() - self._at > self.ttl:
                    self._read()
            finally:
                self._lock.release()
        return self._v

    def clear(self) -> None:
        """After a change here (outside any transaction): the next request reads again and sees it. Waits for a
        read under way, which may have read the values from before the change."""
        with self._lock:
            self._at = float("-inf")


# The permissions a role can hold, in the order Settings shows them (grantable_perms() in 011_roles.sql).
PERMS = ["rooms.create", "rooms.settings",
         "files.upload", "files.create", "files.publish", "files.delete", "files.redact", "files.see_through", "files.edit", "files.share",
         "branches.manage", "branches.approve",
         "people.invite", "people.access", "share.edit", "questions.answer", "requests.manage", "oversight.activity", "oversight.trace"]


class StaffIn(BaseModel):
    email: str
    name: str = Field(min_length=1, max_length=120)
    role: str = "member"
    all_rooms: bool = True
    rooms: list[str] = Field(default_factory=list, max_length=500)


class StaffPatch(BaseModel):
    role: str | None = None
    status: str | None = None
    all_rooms: bool | None = None
    rooms: list[str] | None = Field(None, max_length=500)


class RoleIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    perms: list[str] = Field(default_factory=list, max_length=40)


class RolePatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=60)
    perms: list[str] | None = Field(None, max_length=40)


class NameIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class RoomPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    kind: str | None = None
    stage: str | None = None
    portal_deal_id: str | None = Field(None, max_length=40)
    terms: str | None = Field(None, max_length=20000)            # null: use the default terms
    qa_enabled: bool | None = None
    qa_firm_shared: bool | None = None
    outside_compare: bool | None = None                           # outside people may compare versions they could open (022)
    outside_requests: bool | None = None                          # outside people may add requests to their firm's list (026)
    default_access_days: int | None = Field(None, ge=1, le=730)  # null: use the app default
    closed: bool | None = None                                    # true closes now, false reopens
    close_on: date | None = None                                  # close by itself at the end of this day


class GroupPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    access_ends_on: date | None = None
    requires_terms: bool | None = None
    can_ask: bool | None = None       # comment on pages and ask questions (012)
    sees_firm: bool | None = None     # see colleagues' questions and comments (012)


def _clean_folders(v) -> list[str]:
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise HTTPException(400, "Folders must be a list of names")
    names = [x.strip() for x in v if x.strip()]
    if not 1 <= len(names) <= 40:
        raise HTTPException(400, "A template needs between 1 and 40 folders")
    if any(len(n) > 120 for n in names):
        raise HTTPException(400, "A folder name can be at most 120 characters")
    if len({n.lower() for n in names}) != len(names):
        raise HTTPException(400, "Two folders have the same name")
    return names


def _perms(v: list[str]) -> list[str]:
    if set(v) - set(PERMS):
        raise HTTPException(400, "Unknown permission")
    return [p for p in PERMS if p in v]


def register(app: FastAPI, db, cfg: AppConfig, user, one, staff_only, need, cookie: str, sha) -> None:

    def admin_only(c):
        if not c.execute("select is_admin() as ok").fetchone()["ok"]:
            raise HTTPException(403, "Only an admin can change this")

    def current(request: Request) -> bytes:
        return sha(request.cookies.get(cookie, "").encode())

    # ------------------------------------------------------------------ app settings
    @app.get("/api/settings")
    def settings_get(uid: str = Depends(user)):
        with db.tx(uid) as c:
            staff_only(c)
            row = one(c, "select s.*, a.name as updated_by_name from app_settings s left join account a on a.id = s.updated_by")
            return {"values": row, "can_edit": c.execute("select is_admin() as ok").fetchone()["ok"],
                    "bounds": {k: {"min": lo, "max": hi} for k, (lo, hi, _) in BOUNDS.items()}}

    @app.patch("/api/settings")
    def settings_set(body: dict, uid: str = Depends(user)):
        known = set(BOUNDS) | SWITCHES | set(FOLDERS) | set(FOLDERS.values()) | set(CHOICES) | {"default_terms"}
        if not body or set(body) - known:
            raise HTTPException(400, "Unknown setting")
        fields = {}
        for k, v in body.items():
            if k in BOUNDS:
                lo, hi, label = BOUNDS[k]
                if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
                    raise HTTPException(400, f"{label} must be a whole number from {lo} to {hi}")
            elif k in SWITCHES and not isinstance(v, bool):
                raise HTTPException(400, "Must be on or off")
            elif k in CHOICES and v not in CHOICES[k]:
                raise HTTPException(400, "Pick one of: " + ", ".join(CHOICES[k]))
            elif k in FOLDERS:
                v = _clean_folders(v)
            elif k in FOLDERS.values():
                if v is not None and not isinstance(v, str):
                    raise HTTPException(400, "Pick one of the folders, or none")
                v = (v or "").strip() or None
            elif k == "default_terms":
                v = v.strip() if isinstance(v, str) else ""
                if not 20 <= len(v) <= 20000:
                    raise HTTPException(400, "The terms must be between 20 and 20,000 characters")
            fields[k] = v
        with db.tx(uid) as c:
            admin_only(c)
            cur = one(c, "select * from app_settings")
            for lst, inbox in FOLDERS.items():
                names, box = fields.get(lst, cur[lst]), fields.get(inbox, cur[inbox])
                if box is not None and box not in names:
                    raise HTTPException(400, "The folder for outside uploads must be one of the folders")
            sets = ", ".join(f"{k} = %({k})s" for k in fields)   # column names come from the lists above, never from the request
            if not c.execute(f"update app_settings set {sets} returning id", fields).fetchone():
                raise HTTPException(403, "Only an admin can change this")
        cfg.clear()
        return {"ok": True}

    @app.get("/api/settings/history")
    def settings_history(uid: str = Depends(user)):
        """Changes to the team, roles, the settings and accounts: everything in the audit log that is not
        about one room, and who on the team was added to or taken off a room."""
        with db.tx(uid) as c:
            staff_only(c)
            return c.execute("""select au.id, au.at, au.action, au.detail, a.name as actor, r.name as room
                                from audit au left join account a on a.id = au.actor_id left join room r on r.id = au.room_id
                                where (au.room_id is null and au.action <> 'signin') or au.action in ('room.staff_added', 'room.staff_removed')
                                order by au.id desc limit 200""").fetchall()

    # ------------------------------------------------------------------ the Surge team
    def roles_of(c) -> list[dict]:
        return c.execute("""select r.id, r.name, r.perms, r.builtin, r.updated_at,
                                   (select count(*) from account a where a.role = r.id and a.is_staff and a.status = 'active') as people
                            from staff_role r order by r.builtin desc, r.position, lower(r.name)""").fetchall()

    @app.get("/api/team")
    def team(uid: str = Depends(user)):
        with db.tx(uid) as c:
            staff_only(c)
            admin = c.execute("select is_admin() as ok").fetchone()["ok"]
            out = {"people": c.execute("select * from staff_list()").fetchall(), "roles": roles_of(c), "can_edit": admin, "me": uid}
            if admin:                            # the room picker in a person's panel
                out["rooms"] = c.execute("select id, name, kind, closed_at from room order by lower(name)").fetchall()
            return out

    @app.post("/api/team")
    def team_add(body: StaffIn, uid: str = Depends(user)):
        email = body.email.strip().lower()
        if not EMAIL.match(email):
            raise HTTPException(400, "That does not look like an email address")
        with db.tx(uid) as c:
            return {"id": c.execute("select staff_add(%s, %s, %s, %s, %s::uuid[]) as id",
                                    (email, body.name.strip(), body.role, body.all_rooms, body.rooms)).fetchone()["id"]}

    @app.patch("/api/team/{aid}")
    def team_change(aid: str, body: StaffPatch, request: Request, uid: str = Depends(user)):
        if body.role is None and body.status is None and body.all_rooms is None:
            raise HTTPException(400, "Nothing to change")
        with db.tx(uid) as c:                    # each function checks the caller is an Admin and logs old and new
            if body.role is not None:
                # a role change needs a right emailed code within 10 minutes (Package Z, security_api.need_fresh)
                if not c.execute("select not is_admin() or session_fresh(%s, 10) as ok", (current(request),)).fetchone()["ok"]:
                    raise HTTPException(428, "Confirm it is you with a fresh code")
                c.execute("select staff_set_role(%s, %s)", (aid, body.role))
            if body.status is not None:
                c.execute("select staff_set_status(%s, %s)", (aid, body.status))
            if body.all_rooms is not None:
                c.execute("select staff_set_rooms(%s, %s, %s::uuid[])", (aid, body.all_rooms, None if body.all_rooms else (body.rooms or [])))
        return {"ok": True}

    # ------------------------------------------------------------------ roles
    @app.get("/api/roles")
    def roles(uid: str = Depends(user)):
        with db.tx(uid) as c:
            staff_only(c)
            return {"roles": roles_of(c), "perms": PERMS, "can_edit": c.execute("select is_admin() as ok").fetchone()["ok"]}

    @app.post("/api/roles")
    def role_create(body: RoleIn, uid: str = Depends(user)):
        with db.tx(uid) as c:
            return {"id": c.execute("select role_create(%s, %s) as id", (body.name.strip(), _perms(body.perms))).fetchone()["id"]}

    @app.patch("/api/roles/{role_id}")
    def role_update(role_id: str, body: RolePatch, uid: str = Depends(user)):
        with db.tx(uid) as c:
            r = one(c, "select name, perms from staff_role where id = %s", (role_id,))
            name = body.name.strip() if body.name is not None else r["name"]
            perms = _perms(body.perms) if body.perms is not None else r["perms"]
            c.execute("select role_update(%s, %s, %s)", (role_id, name, perms))
        return {"ok": True}

    @app.delete("/api/roles/{role_id}")
    def role_delete(role_id: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            c.execute("select role_delete(%s)", (role_id,))
        return {"ok": True}

    # ------------------------------------------------------------------ who on the team works in a room
    @app.get("/api/rooms/{rid}/team")
    def room_team(rid: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            need(c, None, rid)
            people = c.execute("select t.*, acct_can(t.id, 'questions.answer') as can_answer from room_team(%s) t", (rid,)).fetchall()
            admin = c.execute("select is_admin() as ok").fetchone()["ok"]
            out = {"people": people, "can_edit": admin}
            if admin:                            # who could be added: scoped teammates not yet in this room
                inside = {str(p["id"]) for p in people}
                out["others"] = [p for p in c.execute("select id, name, email, role_name, status from staff_list() where status = 'active'").fetchall()
                                 if str(p["id"]) not in inside]
            return out

    @app.put("/api/rooms/{rid}/team/{aid}")
    def room_team_add(rid: str, aid: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            c.execute("select room_staff_add(%s, %s)", (rid, aid))
        return {"ok": True}

    @app.delete("/api/rooms/{rid}/team/{aid}")
    def room_team_remove(rid: str, aid: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            c.execute("select room_staff_remove(%s, %s)", (rid, aid))
        return {"ok": True}

    # ------------------------------------------------------------------ your own account
    @app.get("/api/account")
    def account(request: Request, uid: str = Depends(user)):
        with db.tx(uid) as c:
            acc = one(c, """select a.name, a.email, a.role, r.name as role_name, o.name as org
                            from account a join org o on o.id = a.org_id left join staff_role r on r.id = a.role where a.id = me()""")
            sessions = c.execute("select * from my_sessions(%s)", (current(request),)).fetchall()
        from .signin import place
        for x in sessions:                       # a rough place when a GeoIP file is set up (signin.place), else none
            x["place"] = place(str(x["ip"])) if x["ip"] else ""
        return {**acc, "sessions": sessions}

    @app.patch("/api/account")
    def account_rename(body: NameIn, uid: str = Depends(user)):
        with db.tx(uid) as c:
            c.execute("select set_my_name(%s)", (body.name,))
        return {"ok": True}

    @app.post("/api/account/end-other-sessions")
    def end_others(request: Request, uid: str = Depends(user)):
        with db.tx(uid) as c:
            return {"ended": c.execute("select end_my_other_sessions(%s) as n", (current(request),)).fetchone()["n"]}

    # ------------------------------------------------------------------ room settings
    @app.get("/api/rooms/{rid}/settings")
    def room_settings(rid: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            need(c, None, rid)
            r = one(c, f"""select id, name, kind, stage, portal_deal_id, terms, qa_enabled, qa_firm_shared, outside_compare, outside_requests, default_access_days, closed_at,
                                  (closed_at is not null and closed_at <= now()) as is_closed,
                                  (closed_at at time zone '{TZ}')::date as close_on
                           from room where id = %s""", (rid,))
            s = one(c, "select default_terms, default_access_days from app_settings")
            groups = c.execute(f"""select g.id, g.name, g.access_ends_at, (g.access_ends_at at time zone '{TZ}')::date as access_ends_on, g.requires_terms,
                                          count(m.id) filter (where m.status <> 'removed') as people,
                                          count(m.id) filter (where m.status = 'active' and m.terms_accepted_at is not null) as accepted,
                                          count(m.id) filter (where m.status <> 'removed' and m.access_ends_at is not null) as own_dates
                                   from room_group g left join membership m on m.group_id = g.id
                                   where g.room_id = %s group by g.id order by g.name""", (rid,)).fetchall()
            outside = c.execute("""select count(distinct m.account_id) as n from membership m join room_group g on g.id = m.group_id
                                   where g.room_id = %s and m.status = 'active'""", (rid,)).fetchone()["n"]
            perms = set(c.execute("select my_perms() as p").fetchone()["p"])
            r["can_close"] = "rooms.close" in perms
            r["can_edit"] = "rooms.settings" in perms
            r["can_groups"] = "people.invite" in perms
            r["can_dates"] = "people.access" in perms
            return {"room": r, "default_terms": s["default_terms"], "default_access_days": s["default_access_days"],
                    "groups": groups, "stages": STAGES, "outside_people": outside}

    @app.patch("/api/rooms/{rid}")
    def room_update(rid: str, body: RoomPatch, uid: str = Depends(user)):
        given = body.model_dump(exclude_unset=True)
        nullable = {"portal_deal_id", "terms", "default_access_days"}
        fields = {k: v for k, v in given.items() if k not in ("closed", "close_on") and (v is not None or k in nullable)}
        if "portal_deal_id" in fields:
            fields["portal_deal_id"] = (fields["portal_deal_id"] or "").strip() or None
        if "terms" in fields:
            fields["terms"] = (fields["terms"] or "").strip() or None
            if fields["terms"] is not None and len(fields["terms"]) < 20:
                raise HTTPException(400, "The terms must be at least 20 characters, or use the default terms")
        if "stage" in fields and fields["stage"] not in STAGES:
            raise HTTPException(400, "Unknown stage")
        if "kind" in fields and fields["kind"] not in ("deal", "investor"):
            raise HTTPException(400, "Type must be deal or investor")
        if body.qa_firm_shared:          # kept in the database for later; not offered (migration 010)
            raise HTTPException(400, "Outside people cannot see their colleagues' questions")
        if body.closed is not None and body.close_on is not None:
            raise HTTPException(400, "Close now or on a date, not both")
        if body.close_on is not None and not date.today() < body.close_on <= date.today() + timedelta(days=730):
            raise HTTPException(400, "Pick a date after today and within two years, or close the room now")
        with db.tx(uid) as c:
            need(c, None, rid)                   # checked before the row lock, which the database only grants to someone who may change the room
            if fields:
                need(c, "rooms.settings")
            if body.closed is not None or body.close_on is not None:
                need(c, "rooms.close")
            before = one(c, "select name, closed_at, terms from room where id = %s for update", (rid,))
            for k, v in fields.items():          # column names come from the model, never from the request
                c.execute(f"update room set {k} = %s where id = %s", (v, rid))
            if fields:
                note = {k: v for k, v in fields.items() if k != "terms"}
                if "terms" in fields:
                    note["terms"] = "room's own text" if fields["terms"] else "default text"
                c.execute("select log('room.changed', %s, %s)", (rid, Jsonb(note)))
            if body.closed is True:
                c.execute("update room set closed_at = now() where id = %s", (rid,))
                c.execute("select log('room.closed', %s, %s)", (rid, Jsonb({"name": before["name"]})))
            elif body.closed is False:
                c.execute("update room set closed_at = null where id = %s", (rid,))
                c.execute("select log('room.reopened', %s, %s)", (rid, Jsonb({"name": before["name"]})))
            elif body.close_on is not None:
                c.execute(f"update room set closed_at = ((%s::date + 1)::timestamp at time zone '{TZ}') - interval '1 second' where id = %s", (body.close_on, rid))
                c.execute("select log('room.close_scheduled', %s, %s)", (rid, Jsonb({"name": before["name"], "on": body.close_on.isoformat()})))
        return {"ok": True}

    @app.post("/api/rooms/{rid}/terms/ask-again")
    def terms_ask_again(rid: str, uid: str = Depends(user)):
        """Everyone who accepted the terms in this room must accept them again before they can open anything."""
        with db.tx(uid) as c:
            need(c, "rooms.settings", rid)
            return {"people": c.execute("select terms_ask_again(%s) as n", (rid,)).fetchone()["n"]}

    @app.patch("/api/groups/{gid}")
    def group_update(gid: str, body: GroupPatch, uid: str = Depends(user)):
        given = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
        if not given:
            raise HTTPException(400, "Nothing to change")
        if "access_ends_on" in given and given["access_ends_on"] > date.today() + timedelta(days=730):
            raise HTTPException(400, "Access can run at most two years from today")
        with db.tx(uid) as c:
            staff_only(c)
            need(c, None, one(c, "select room_id from room_group where id = %s", (gid,))["room_id"])
            if "name" in given or "requires_terms" in given:
                need(c, "people.invite")
            if "access_ends_on" in given or "can_ask" in given or "sees_firm" in given:
                need(c, "people.access")
            g = one(c, "select room_id, name from room_group where id = %s for update", (gid,))
            if "name" in given:
                c.execute("update room_group set name = %s where id = %s", (given["name"].strip(), gid))
            if "requires_terms" in given:
                c.execute("update room_group set requires_terms = %s where id = %s", (given["requires_terms"], gid))
            for k in ("can_ask", "sees_firm"):     # the group's extras, set with its access (012_outside_office.sql)
                if k in given:
                    c.execute(f"update room_group set {k} = %s where id = %s", (given[k], gid))
            if "access_ends_on" in given:
                c.execute(f"update room_group set access_ends_at = ((%s::date + 1)::timestamp at time zone '{TZ}') - interval '1 second' where id = %s",
                          (given["access_ends_on"], gid))
            c.execute("select log('group.changed', %s, %s)", (g["room_id"], Jsonb({"group": g["name"], **{k: str(v) if isinstance(v, date) else v for k, v in given.items()}})))
        return {"ok": True}
