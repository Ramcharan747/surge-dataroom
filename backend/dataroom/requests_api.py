"""Due-diligence request lists: a bidder's list of document requests, worked through by Surge and
answered by linking files in the room (db/migrations/026_requests.sql).

Who sees and changes what is decided by the database; this file turns HTTP into those statements,
writes every change to the room's activity, sends the emails (to the bidder when a request is
submitted, to the owner when one is assigned or reopened), reads imported lists through the virus
scan and the document service, and writes the .xlsx export and template.
"""
from __future__ import annotations

import re
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Response, UploadFile
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from . import convert, pipeline, reqimport, xlsxout

# The words people read. Kept here and in frontend/src/Requests.tsx only, so a rename is one edit each.
STATUS = {"open": "Open", "in_progress": "In progress", "submitted": "Submitted", "completed": "Completed", "na": "Not applicable"}
PRIORITY = {"high": "High", "normal": "Normal", "low": "Low"}
SECTIONS = ["Financial", "Legal", "Commercial", "Tax", "HR", "IT", "Operations", "Environmental", "Insurance", "Real estate",
            "Intellectual property"]
IMPORT_TYPES = {"xlsx", "xlsm", "xls", "ods", "csv", "tsv"}
IMPORT_MAX = 10 * 1024 * 1024          # a request list is a few hundred rows; 10 MB is generous
MAX_IMPORT_ROWS = 2_000
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
MSG = "Your role cannot manage requests"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class RequestIn(BaseModel):
    org_id: str | None = None                     # staff: whose list; outside people always add to their own firm's
    section: str | None = Field(None, max_length=80)
    subsection: str | None = Field(None, max_length=80)
    ref: str | None = Field(None, max_length=40)
    title: str = Field(min_length=1, max_length=500)
    detail: str | None = Field(None, max_length=10000)
    priority: str = "normal"
    mandatory: bool = False
    due_on: date | None = None
    owner_id: str | None = None                   # staff only


class RequestPatch(BaseModel):
    """Only the fields sent change; a field sent as null is cleared."""
    section: str | None = Field(None, max_length=80)     # moving to another section gives the next number there
    subsection: str | None = Field(None, max_length=80)
    ref: str | None = Field(None, max_length=40)
    title: str | None = Field(None, min_length=1, max_length=500)
    detail: str | None = Field(None, max_length=10000)
    priority: str | None = None
    mandatory: bool | None = None
    status: str | None = None
    na_reason: str | None = Field(None, max_length=1000)
    owner_id: str | None = None
    due_on: date | None = None
    notify: bool = True                           # Submitted emails the bidder's people


class BulkPatch(RequestPatch):
    ids: list[str] = Field(min_length=1, max_length=2000)


class LinkIn(BaseModel):
    file_ids: list[str] = Field(min_length=1, max_length=200)
    submit: bool = False                          # also mark the request Submitted
    notify: bool = True


class CommentIn(BaseModel):
    body: str = Field(min_length=1, max_length=10000)
    internal: bool = False                        # staff: a note only Surge sees


class RespondIn(BaseModel):
    accept: bool
    note: str | None = Field(None, max_length=10000)


class TwinIn(BaseModel):
    other_id: str


class ImportRow(BaseModel):
    ref: str | None = Field(None, max_length=40)
    section: str | None = Field(None, max_length=80)
    subsection: str | None = Field(None, max_length=80)
    title: str = Field(min_length=1, max_length=500)
    detail: str | None = Field(None, max_length=10000)
    priority: str = "normal"
    mandatory: bool = False
    due_on: date | None = None


class ImportIn(BaseModel):
    org_id: str
    name: str | None = Field(None, max_length=200)      # the file the rows came from, for the activity line
    rows: list[ImportRow] = Field(min_length=1, max_length=MAX_IMPORT_ROWS)


COLUMNS = ("subsection", "ref", "title", "detail", "priority", "mandatory", "status", "na_reason", "owner_id", "due_on")   # plain columns a patch may set


def _clean(v):
    return (v.strip() or None) if isinstance(v, str) else v


def _iso(v):
    return v.isoformat() if isinstance(v, (date, datetime)) else (str(v) if v is not None else None)


def register(app: FastAPI, settings, db, mailer, user, one, need, spool: Path | None) -> None:

    def is_staff(c) -> bool:
        return bool(c.execute("select is_staff() as ok").fetchone()["ok"])

    def need_manage(c, room_id) -> None:
        row = c.execute("select is_staff() as staff, can_room(%s) as here, can_in_room('requests.manage', %s) as ok",
                        (room_id, room_id)).fetchone()
        if not row["staff"]:
            raise HTTPException(403, "Not allowed")
        if not row["here"]:
            raise HTTPException(404, "Not found")
        if not row["ok"]:
            raise HTTPException(403, MSG)

    def room_seen(c, rid: str) -> dict:
        """The room, if the caller can see it at all (staff who work in it, or outside people in it)."""
        if not UUID_RE.match(rid or ""):
            raise HTTPException(404, "Not found")
        return one(c, "select id, name, outside_requests from room where id = %s", (rid,))

    def check_value(field: str, v) -> None:
        if field == "priority" and v not in PRIORITY:
            raise HTTPException(400, "Priority must be High, Normal or Low")
        if field == "status" and v not in STATUS:
            raise HTTPException(400, "Unknown status")
        if field == "title" and not (v or "").strip():
            raise HTTPException(400, "A request needs a title")
        if field == "owner_id" and v is not None and not UUID_RE.match(v):
            raise HTTPException(400, "Unknown person")

    LIST_SQL = """
        select q.id, q.room_id, s.no || '.' || q.item_no as number, s.no as section_no, q.item_no, s.id as section_id, s.name as section,
               q.subsection, q.ref, q.title, q.detail, q.priority, q.mandatory, q.status, q.na_reason, q.due_on, q.org_id,
               o.name as org, q.created_at, q.updated_at, q.status_at, q.submitted_at, q.completed_at, q.reopened, q.source, q.created_by, q.owner_id,
               (select a.name from account a where a.id = q.owner_id) as owner,
               (select a.name from account a where a.id = q.created_by) as created_by_name,
               is_staff_account(q.created_by) as by_surge,
               coalesce((select json_agg(json_build_object('id', f.id, 'name', f.name, 'kind', f.kind, 'folder_id', f.folder_id, 'pages', f.pages,
                                                           'status', f.status, 'reach', case when %(staff)s then dd_file_reach(f.id, q.org_id) end)
                                         order by l.linked_at, f.name)
                         from dd_request_file l join file f on f.id = l.file_id
                         where l.request_id = q.id and f.status not in ('removed', 'blocked')), '[]') as files,
               case when %(staff)s then coalesce((select json_agg(json_build_object('id', t2.request_id, 'number', s2.no || '.' || q2.item_no,
                                                                                    'org', o2.name, 'status', q2.status) order by o2.name)
                                                  from dd_request_twin t1 join dd_request_twin t2 on t2.twin = t1.twin and t2.request_id <> t1.request_id
                                                  join dd_request q2 on q2.id = t2.request_id join dd_section s2 on s2.id = q2.section_id
                                                  join org o2 on o2.id = q2.org_id
                                                  where t1.request_id = q.id), '[]') end as same_as,
               (select count(*) from dd_request_comment m where m.request_id = q.id)::int as comments,
               (select max(m.created_at) from dd_request_comment m where m.request_id = q.id and m.author_id <> me()) as last_other_at,
               (select r.read_at from dd_request_read r where r.request_id = q.id and r.account_id = me()) as read_at
        from dd_request q join dd_section s on s.id = q.section_id join org o on o.id = q.org_id
        where {where}
        order by o.name, s.no, q.item_no"""

    def shape(rows: list[dict], staff: bool, me: str) -> list[dict]:
        for r in rows:
            r["unread"] = bool(r["last_other_at"] and (not r["read_at"] or r["last_other_at"] > r["read_at"]))
            if not staff:                        # who owns it inside Surge is Surge's business; folders a person cannot see stay unnamed
                r["owner_id"] = r["owner"] = r["same_as"] = None
                r["created_by_name"] = "You" if str(r["created_by"]) == me else "Surge" if r["by_surge"] else r["org"]
                for f in r["files"]:
                    for k in ("folder_id", "reach", "status"):
                        f.pop(k, None)
            r.pop("created_by", None)
        return rows

    def fetch(c, where: str, args: dict, staff: bool, uid: str) -> list[dict]:
        return shape(c.execute(LIST_SQL.format(where=where), {**args, "staff": staff}).fetchall(), staff, uid)

    def label(q) -> str:
        return f"{q['number']} {q['title'][:150]}"

    # ------------------------------------------------------------------ the list
    @app.get("/api/rooms/{rid}/request-list")
    def request_list(rid: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            room = room_seen(c, rid)
            staff = is_staff(c)
            if staff:
                need(c, None, rid)
            reqs = fetch(c, "q.room_id = %(r)s", {"r": rid}, staff, uid)
            sections = c.execute("select id, org_id, no, name from dd_section where room_id = %s order by org_id, no", (rid,)).fetchall()
            out = {"requests": reqs, "sections": sections, "statuses": STATUS, "priorities": PRIORITY,
                   "suggested": sorted(set(SECTIONS) | {s["name"] for s in sections}, key=str.lower), "me_id": uid}
            if staff:
                out["can_manage"] = bool(c.execute("select can_in_room('requests.manage', %s) as ok", (rid,)).fetchone()["ok"])
                out["firms"] = c.execute("""select distinct o.id, o.name from membership m join room_group g on g.id = m.group_id
                                            join account a on a.id = m.account_id join org o on o.id = a.org_id
                                            where g.room_id = %s and m.status <> 'removed' and not a.is_staff order by o.name""", (rid,)).fetchall()
                out["team"] = c.execute("""select t.id, t.name from room_team(%s) t
                                           where t.status <> 'disabled' and acct_can(t.id, 'requests.manage') order by t.name""", (rid,)).fetchall()
                out["outside_add"] = room["outside_requests"]
            else:
                out["can_add"] = bool(room["outside_requests"])
                out["my_org"] = c.execute("select id, name from org where id = my_org()").fetchone()
            return out

    @app.get("/api/dd-requests/{qid}")
    def request_one(qid: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            if not UUID_RE.match(qid):
                raise HTTPException(404, "Not found")
            staff = is_staff(c)
            rows = fetch(c, "q.id = %(q)s", {"q": qid}, staff, uid)
            if not rows:
                raise HTTPException(404, "Not found")
            r = rows[0]
            r["thread"] = c.execute("""select id, body, internal, created_at as at, author_name as author, author_org as org,
                                              coalesce(author_staff, false) as staff, author_id = me() as mine
                                       from dd_request_comment where request_id = %s order by created_at""", (qid,)).fetchall()
            if staff:                            # what happened to it, from the room's activity
                r["history"] = c.execute("""select au.id, au.at, au.action, au.detail, a.name as actor, (a.is_staff is not true) as outside
                                            from audit au left join account a on a.id = au.actor_id
                                            where au.room_id = %s and au.action like 'request.%%' and au.detail->>'request' = %s
                                            order by au.id desc limit 100""", (r["room_id"], qid)).fetchall()
            return r

    @app.post("/api/dd-requests/{qid}/read")
    def request_read(qid: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            one(c, "select id from dd_request where id = %s", (qid,))
            c.execute("""insert into dd_request_read (request_id, account_id) values (%s, me())
                         on conflict (account_id, request_id) do update set read_at = now()""", (qid,))
        return {"ok": True}

    @app.get("/api/rooms/{rid}/request-list/similar")
    def request_similar(rid: str, q: str, org_id: str | None = None, uid: str = Depends(user)):
        """Earlier requests with a title like this one, in rooms the person works in, with what answered them.
        Staff only: the point is reusing Surge's answers, which span bidders."""
        text = (q or "").strip()
        with db.tx(uid) as c:
            room_seen(c, rid)
            need(c, None, rid)
            if len(text) < 4:
                return {"similar": []}
            return {"similar": c.execute("""
                select r.id, s.no || '.' || r.item_no as number, r.title, r.status, o.name as org, rm.name as room, r.room_id,
                       round(similarity(r.title, %(q)s)::numeric, 2) as score,
                       coalesce((select json_agg(json_build_object('id', f.id, 'name', f.name) order by f.name)
                                 from dd_request_file l join file f on f.id = l.file_id
                                 where l.request_id = r.id and f.status not in ('removed', 'blocked') and f.room_id = %(r)s), '[]') as files
                from dd_request r join dd_section s on s.id = r.section_id join org o on o.id = r.org_id join room rm on rm.id = r.room_id
                where r.title %% %(q)s and similarity(r.title, %(q)s) >= 0.35 and (%(o)s::uuid is null or r.org_id <> %(o)s::uuid or r.room_id <> %(r)s)
                order by (r.room_id = %(r)s) desc, similarity(r.title, %(q)s) desc, r.created_at desc limit 6""",
                {"q": text[:500], "r": rid, "o": org_id if org_id and UUID_RE.match(org_id) else None}).fetchall()}

    # ------------------------------------------------------------------ adding
    def insert(c, rid: str, org: str, body, source: str, staff: bool, sections: dict | None = None) -> dict:
        key = (body.section or "").strip().lower() or "general"
        if sections is not None and key in sections:
            sid = sections[key]
        else:
            sid = c.execute("select dd_section_for(%s, %s, %s) as id", (rid, org, body.section)).fetchone()["id"]
            if sections is not None:
                sections[key] = sid
        return c.execute("""insert into dd_request (room_id, org_id, section_id, item_no, subsection, ref, title, detail, priority, mandatory,
                                                    due_on, owner_id, source, created_by)
                            values (%s, %s, %s, 0, %s, %s, %s, %s, %s, %s, %s, %s, %s, me())
                            returning id, item_no, (select no from dd_section where id = section_id) as section_no""",
                         (rid, org, sid, _clean(body.subsection), _clean(body.ref), body.title.strip(), _clean(body.detail), body.priority,
                          bool(body.mandatory), body.due_on, getattr(body, "owner_id", None) if staff else None, source)).fetchone()

    @app.post("/api/rooms/{rid}/request-list")
    def request_add(rid: str, body: RequestIn, uid: str = Depends(user)):
        check_value("title", body.title)
        check_value("priority", body.priority)
        check_value("owner_id", body.owner_id)
        mails = []
        with db.tx(uid) as c:
            room = room_seen(c, rid)
            staff = is_staff(c)
            if staff:
                need_manage(c, rid)
                if not body.org_id or not UUID_RE.match(body.org_id):
                    raise HTTPException(400, "Pick the bidder whose list this is")
                org = body.org_id
            else:
                if not room["outside_requests"]:
                    raise HTTPException(403, "Surge has not turned on adding requests in this room")
                org = str(c.execute("select my_org() as o").fetchone()["o"])
            row = insert(c, rid, org, body, "staff" if staff else "outside", staff)
            number = f"{row['section_no']}.{row['item_no']}"
            name = c.execute("select name from org where id = %s", (org,)).fetchone()
            c.execute("select log('request.added', %s, %s)", (rid, Jsonb({"request": str(row["id"]), "no": number, "title": body.title.strip()[:200],
                                                                          "org": org, "org_name": name["name"] if name else None})))
            if staff and body.owner_id and body.owner_id != uid:
                mails = assigned(c, [{"id": row["id"], "number": number, "title": body.title.strip(), "room_id": rid}])
        send(mails)
        return {"id": row["id"], "number": number}

    # ------------------------------------------------------------------ emails
    def room_name(c, rid) -> str:
        return c.execute("select name from room where id = %s", (rid,)).fetchone()["name"]

    def submitted_mails(c, done: list[dict]) -> list[tuple[str, str, str]]:
        """One email per person at the bidder, listing what was submitted in this action. Built inside the
        transaction (the database decides who), sent after it commits."""
        per: dict[str, dict] = {}
        for q in done:
            people = c.execute("select * from dd_request_people(%s)", (q["id"],)).fetchall()
            for p in people:
                per.setdefault(p["email"], {"room": room_name(c, q["room_id"]), "items": []})["items"].append(q)
            c.execute("select log('request.submitted_sent', %s, %s)", (q["room_id"], Jsonb({"request": str(q["id"]), "no": q["number"], "people": len(people)})))
        mails = []
        for email, e in per.items():
            items = e["items"]
            if len(items) == 1:
                subject = f"Request {items[0]['number']} has an answer in {e['room']}"
                lines = f"Surge Private Equity has answered your request:\n\n{label(items[0])}\n\n"
            else:
                subject = f"{len(items)} of your requests have answers in {e['room']}"
                lines = "Surge Private Equity has answered these requests:\n\n" + "\n".join(label(q) for q in items[:20]) + \
                        (f"\nand {len(items) - 20} more" if len(items) > 20 else "") + "\n\n"
            mails.append((email, subject, lines + "Sign in to the data room to see the answer, then accept it or reopen it with a note. "
                                                  "No file is ever attached to an email."))
        return mails

    def assigned(c, items: list[dict]) -> list[tuple[str, str, str]]:
        """Tell an owner what was given to them (one email per owner per action)."""
        per: dict[str, dict] = {}
        for q in items:
            o = c.execute("select * from dd_request_owner(%s)", (q["id"],)).fetchone()
            if o:
                per.setdefault(o["email"], {"room": room_name(c, q["room_id"]), "items": []})["items"].append(q)
        out = []
        for email, e in per.items():
            items = e["items"]
            subject = (f"You own request {items[0]['number']} in {e['room']}" if len(items) == 1
                       else f"You own {len(items)} more requests in {e['room']}")
            out.append((email, subject, "\n".join(label(q) for q in items[:30]) + "\n\nOpen the room's Requests tab to answer."))
        return out

    def reopened_mails(c, q: dict, by: str, note: str | None) -> list[tuple[str, str, str]]:
        o = c.execute("select * from dd_request_owner(%s)", (q["id"],)).fetchone()
        if not o:
            return []
        return [(o["email"], f"{by} reopened request {q['number']} in {room_name(c, q['room_id'])}",
                 f"{label(q)}\n\n" + (f"Their note: {note.strip()[:2000]}\n\n" if note and note.strip() else "") + "Open the room's Requests tab to answer.")]

    def send(mails):
        for m in mails:
            mailer.send(*m)

    # ------------------------------------------------------------------ changing
    def change(c, qid: str, fields: dict, me: str) -> tuple[dict, dict] | None:
        """Apply some fields to one request and log what changed. Returns (before, after), or None if nothing changed."""
        if not UUID_RE.match(qid):
            raise HTTPException(404, "Not found")
        need_manage(c, one(c, "select room_id from dd_request where id = %s", (qid,))["room_id"])   # first: FOR UPDATE hides rows a reader cannot change
        before = one(c, """select q.*, s.name as section, s.no || '.' || q.item_no as number, o.name as org_name
                           from dd_request q join dd_section s on s.id = q.section_id join org o on o.id = q.org_id
                           where q.id = %s for update of q""", (qid,))
        if fields.get("status") == "na" and not (fields.get("na_reason") or (before["status"] == "na" and before["na_reason"] and "na_reason" not in fields)):
            raise HTTPException(400, "Say why the request does not apply")
        sets = {k: v for k, v in fields.items() if k in COLUMNS and _iso(before[k]) != _iso(v)}
        if "section" in fields and (fields["section"] or "General").strip().lower() != before["section"].lower():
            sets["section_id"] = c.execute("select dd_section_for(%s, %s, %s) as id", (before["room_id"], before["org_id"], fields["section"])).fetchone()["id"]
        if not sets:
            return None
        cols = ", ".join(f"{k} = %({k})s" for k in sets)          # names come from COLUMNS, never from the request
        c.execute(f"update dd_request set {cols} where id = %(id)s", {**sets, "id": qid})
        after = one(c, """select q.*, s.name as section, s.no || '.' || q.item_no as number, o.name as org_name
                          from dd_request q join dd_section s on s.id = q.section_id join org o on o.id = q.org_id where q.id = %s""", (qid,))
        diff = {}
        for k in [*COLUMNS, "section", "number"]:
            if _iso(before[k]) != _iso(after[k]):
                diff[k] = [_iso(before[k]), _iso(after[k])]
        if "owner_id" in diff:
            names = {str(r["id"]): r["name"] for r in c.execute("select id, name from account where id = any(%s::uuid[])",
                                                                  ([x for x in diff["owner_id"] if x],)).fetchall()}
            diff["owner"] = [names.get(diff["owner_id"][0]), names.get(diff["owner_id"][1])]
        if "detail" in diff:                     # long text is not copied into the log, only that it changed
            diff["detail"] = [None, None]
        reopen = after["status"] == "open" and before["status"] in ("submitted", "completed", "na")
        if diff:
            c.execute("select log(%s, %s, %s)", ("request.reopened" if reopen else "request.changed", before["room_id"], Jsonb({
                "request": qid, "no": after["number"], "title": after["title"][:200], "org": str(before["org_id"]), "org_name": before["org_name"],
                "changes": diff})))
        return before, after

    def fields_of(body: RequestPatch) -> dict:
        fields = {k: (_clean(getattr(body, k)) if k != "due_on" else getattr(body, k)) for k in body.model_fields_set
                  if k in COLUMNS or k == "section"}
        for k, v in fields.items():
            if v is not None or k in ("priority", "status", "title", "mandatory"):
                if k != "mandatory":
                    check_value(k, v)
        if "mandatory" in fields and fields["mandatory"] is None:
            fields.pop("mandatory")
        return fields

    def after_change(c, results: list, body: RequestPatch, uid: str) -> list:
        mails = []
        subm = [dict(a, id=a["id"]) for b, a in results if a["status"] == "submitted" and b["status"] != "submitted"]
        if subm and body.notify:
            mails += submitted_mails(c, subm)
        owned = [a for b, a in results if a["owner_id"] and a["owner_id"] != b["owner_id"] and str(a["owner_id"]) != uid]
        if owned:
            mails += assigned(c, owned)
        me = c.execute("select name from account where id = me()").fetchone()["name"]
        for b, a in results:
            if a["status"] == "open" and b["status"] in ("submitted", "completed") and a["owner_id"] and str(a["owner_id"]) != uid:
                mails += reopened_mails(c, a, me, None)
        return mails

    @app.patch("/api/dd-requests/{qid}")
    def request_patch(qid: str, body: RequestPatch, uid: str = Depends(user)):
        fields = fields_of(body)
        mails = []
        with db.tx(uid) as c:
            if not is_staff(c):
                raise HTTPException(403, "Not allowed")
            got = change(c, qid, fields, uid) if fields else None
            if got:
                mails = after_change(c, [got], body, uid)
        send(mails)
        return {"ok": True, "changed": bool(got), "emails": len(mails)}

    @app.patch("/api/rooms/{rid}/request-list")
    def request_bulk(rid: str, body: BulkPatch, uid: str = Depends(user)):
        """The same change to many requests at once (status, owner, priority, due date, section)."""
        fields = fields_of(body)
        for k in ("title", "detail", "ref"):
            fields.pop(k, None)
        if not fields:
            raise HTTPException(400, "Nothing to change")
        changed = []
        with db.tx(uid) as c:
            room_seen(c, rid)
            need_manage(c, rid)
            for qid in dict.fromkeys(body.ids):
                if not UUID_RE.match(qid) or str(one(c, "select room_id from dd_request where id = %s", (qid,))["room_id"]) != rid:
                    raise HTTPException(404, "Not found")
                got = change(c, qid, fields, uid)
                if got:
                    changed.append(got)
            mails = after_change(c, changed, body, uid)
        send(mails)
        return {"ok": True, "changed": len(changed), "emails": len(mails)}

    @app.delete("/api/dd-requests/{qid}")
    def request_delete(qid: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            if not is_staff(c):
                raise HTTPException(403, "Not allowed")
            q = one(c, """select q.room_id, s.no || '.' || q.item_no as number, q.title, q.org_id, o.name as org_name
                          from dd_request q join dd_section s on s.id = q.section_id join org o on o.id = q.org_id where q.id = %s""", (qid,))
            need_manage(c, q["room_id"])
            c.execute("delete from dd_request where id = %s", (qid,))
            c.execute("select log('request.removed', %s, %s)", (q["room_id"], Jsonb({"request": qid, "no": q["number"], "title": q["title"][:200],
                                                                                   "org": str(q["org_id"]), "org_name": q["org_name"]})))
        return {"ok": True}

    # ------------------------------------------------------------------ the bidder's side: accept or reopen
    @app.post("/api/dd-requests/{qid}/respond")
    def request_respond(qid: str, body: RespondIn, uid: str = Depends(user)):
        mails = []
        with db.tx(uid) as c:
            if is_staff(c):
                raise HTTPException(403, "Surge marks requests Completed from the status menu")
            q = one(c, """select q.id, q.room_id, s.no || '.' || q.item_no as number, q.title from dd_request q
                          join dd_section s on s.id = q.section_id where q.id = %s""", (qid,))
            status = c.execute("select dd_request_respond(%s, %s, %s) as s", (qid, body.accept, body.note)).fetchone()["s"]
            if not body.accept:
                me = c.execute("select a.name, o.name as org from account a join org o on o.id = a.org_id where a.id = me()").fetchone()
                mails = reopened_mails(c, q, f"{me['name']} ({me['org']})", body.note)
        send(mails)
        return {"ok": True, "status": status}

    # ------------------------------------------------------------------ files that answer it
    @app.post("/api/dd-requests/{qid}/files")
    def request_link(qid: str, body: LinkIn, uid: str = Depends(user)):
        mails = []
        with db.tx(uid) as c:
            if not is_staff(c):
                raise HTTPException(403, "Not allowed")
            q = one(c, """select q.room_id, s.no || '.' || q.item_no as number, q.title from dd_request q
                          join dd_section s on s.id = q.section_id where q.id = %s""", (qid,))
            need_manage(c, q["room_id"])
            added = 0
            for fid in dict.fromkeys(body.file_ids):
                if not UUID_RE.match(fid):
                    raise HTTPException(404, "Not found")
                f = one(c, "select id, name, room_id, status from file where id = %s", (fid,))
                if str(f["room_id"]) != str(q["room_id"]) or f["status"] in ("removed", "blocked"):
                    raise HTTPException(400, "That file is not in this room")
                if c.execute("insert into dd_request_file (request_id, file_id, linked_by) values (%s, %s, me()) on conflict do nothing returning file_id",
                             (qid, fid)).fetchone():
                    added += 1
                    c.execute("select log('request.file_linked', %s, %s)", (q["room_id"], Jsonb({"request": qid, "no": q["number"], "title": q["title"][:200],
                                                                                              "file": fid, "name": f["name"]})))
            got = change(c, qid, {"status": "submitted"}, uid) if body.submit else None
            if got:
                mails = after_change(c, [got], RequestPatch(notify=body.notify), uid)
        send(mails)
        return {"ok": True, "linked": added, "emails": len(mails)}

    @app.delete("/api/dd-requests/{qid}/files/{fid}")
    def request_unlink(qid: str, fid: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            if not is_staff(c):
                raise HTTPException(403, "Not allowed")
            q = one(c, """select q.room_id, s.no || '.' || q.item_no as number, q.title from dd_request q
                          join dd_section s on s.id = q.section_id where q.id = %s""", (qid,))
            need_manage(c, q["room_id"])
            gone = c.execute("delete from dd_request_file where request_id = %s and file_id = %s returning file_id", (qid, fid)).fetchone()
            if gone:
                name = c.execute("select name from file where id = %s", (fid,)).fetchone()
                c.execute("select log('request.file_unlinked', %s, %s)", (q["room_id"], Jsonb({"request": qid, "no": q["number"], "title": q["title"][:200],
                                                                                           "file": fid, "name": name["name"] if name else None})))
        return {"ok": True}

    # ------------------------------------------------------------------ "same as" on other bidders' lists
    @app.post("/api/dd-requests/{qid}/same-as")
    def request_twin(qid: str, body: TwinIn, uid: str = Depends(user)):
        with db.tx(uid) as c:
            if not is_staff(c):
                raise HTTPException(403, "Not allowed")
            if not UUID_RE.match(body.other_id) or body.other_id == qid:
                raise HTTPException(400, "Pick another request")
            a = one(c, "select q.room_id, q.org_id, s.no || '.' || q.item_no as number from dd_request q join dd_section s on s.id = q.section_id where q.id = %s", (qid,))
            b = one(c, "select q.room_id, q.org_id, s.no || '.' || q.item_no as number, o.name as org from dd_request q join dd_section s on s.id = q.section_id join org o on o.id = q.org_id where q.id = %s", (body.other_id,))
            need_manage(c, a["room_id"])
            if a["room_id"] != b["room_id"]:
                raise HTTPException(400, "Both requests must be in this room")
            if a["org_id"] == b["org_id"]:
                raise HTTPException(400, "Same as links requests on different bidders' lists")
            keys = [r["twin"] for r in c.execute("select twin from dd_request_twin where request_id in (%s, %s)", (qid, body.other_id)).fetchall()]
            key = keys[0] if keys else c.execute("select gen_random_uuid() as k").fetchone()["k"]
            for other in keys[1:]:               # two groups become one
                c.execute("update dd_request_twin set twin = %s where twin = %s", (key, other))
            for r in (qid, body.other_id):
                c.execute("""insert into dd_request_twin (request_id, twin, linked_by) values (%s, %s, me())
                             on conflict (request_id) do update set twin = excluded.twin""", (r, key))
            c.execute("select log('request.same_as', %s, %s)", (a["room_id"], Jsonb({"request": qid, "no": a["number"], "other": body.other_id,
                                                                                    "other_no": b["number"], "other_org": b["org"]})))
        return {"ok": True}

    @app.delete("/api/dd-requests/{qid}/same-as")
    def request_untwin(qid: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            if not is_staff(c):
                raise HTTPException(403, "Not allowed")
            a = one(c, "select q.room_id, s.no || '.' || q.item_no as number from dd_request q join dd_section s on s.id = q.section_id where q.id = %s", (qid,))
            need_manage(c, a["room_id"])
            t = c.execute("delete from dd_request_twin where request_id = %s returning twin", (qid,)).fetchone()
            if t:                                # a group of one is no group
                c.execute("delete from dd_request_twin where twin = %s and (select count(*) from dd_request_twin where twin = %s) = 1", (t["twin"], t["twin"]))
                c.execute("select log('request.same_as_removed', %s, %s)", (a["room_id"], Jsonb({"request": qid, "no": a["number"]})))
        return {"ok": True}

    # ------------------------------------------------------------------ the conversation
    @app.post("/api/dd-requests/{qid}/comments")
    def request_comment(qid: str, body: CommentIn, uid: str = Depends(user)):
        if not body.body.strip():
            raise HTTPException(400, "Write something first")
        with db.tx(uid) as c:
            q = one(c, "select q.room_id, s.no || '.' || q.item_no as number from dd_request q join dd_section s on s.id = q.section_id where q.id = %s", (qid,))
            if is_staff(c):
                need_manage(c, q["room_id"])
            elif body.internal:
                raise HTTPException(403, "Not allowed")
            c.execute("insert into dd_request_comment (request_id, author_id, body, internal) values (%s, me(), %s, %s)", (qid, body.body.strip(), body.internal))
            c.execute("""insert into dd_request_read (request_id, account_id) values (%s, me())
                         on conflict (account_id, request_id) do update set read_at = now()""", (qid,))
            c.execute("select log('request.commented', %s, %s)", (q["room_id"], Jsonb({"request": qid, "no": q["number"], "internal": body.internal})))
        return {"ok": True}

    # ------------------------------------------------------------------ import
    @app.post("/api/rooms/{rid}/request-list/import")
    def request_import_read(rid: str, file: UploadFile, uid: str = Depends(user)):
        """Read a bidder's list for the import screen. Nothing is stored: the bytes are scanned, checked
        and read in the document service, and the rows come back with a guess of which column is which."""
        name = (file.filename or "list").strip()[:200]
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if ext not in IMPORT_TYPES:
            raise HTTPException(400, "Import an Excel, OpenDocument or CSV file (.xlsx, .xls, .ods, .csv)")
        raw = file.file.read(IMPORT_MAX + 1)
        if len(raw) > IMPORT_MAX:
            raise HTTPException(413, "The list is larger than 10 MB")
        if not raw:
            raise HTTPException(400, "The file is empty")
        with db.tx(uid) as c:
            room_seen(c, rid)
            need_manage(c, rid)
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / f"list.{ext}"
            src.write_bytes(raw)
            try:
                scanned = pipeline.scan_stage(src, settings.clamd_socket)     # nothing reads the bytes before the virus scan
            except pipeline.Blocked as b:
                with db.tx(uid) as c:
                    c.execute("select log('request.import_held', %s, %s)", (rid, Jsonb({"name": name, "reason": str(b)})))
                raise HTTPException(400, f"Not imported: {b}") from None
            if scanned.status != "clean":            # fail closed: an unscanned list is not opened at all
                raise HTTPException(503, "The virus scan is not answering, so the list cannot be read yet. Try again in a few minutes.")
            work = Path(tmp) / "check"
            work.mkdir()
            try:
                _, res = pipeline.check_stage(src, name, work, spool)
            except pipeline.ServiceDown as e:
                raise HTTPException(503, str(e)) from None
            except pipeline.Blocked as b:
                raise HTTPException(400, f"Not imported: {b}") from None
            kind = res["kind"]
            if kind not in IMPORT_TYPES:
                raise HTTPException(400, "Import an Excel, OpenDocument or CSV file (.xlsx, .xls, .ods, .csv)")
            feed = src
            if res.get("feed"):                   # a CSV made UTF-8 by the check; LibreOffice reads by extension
                feed = (work / res["feed"]).rename(work / f"list.{kind}")
            try:
                table = convert.read_table(feed, kind, Path(tmp), spool)
            except convert.ServiceDown as e:
                raise HTTPException(503, str(e)) from None
            except convert.ConvertError as e:
                raise HTTPException(400, f"The list could not be read. {e}") from None
            try:
                sheets = reqimport.load(table.read_bytes())
            except reqimport.Unreadable as e:
                raise HTTPException(400, str(e)) from None
        if not sheets:
            raise HTTPException(400, "The file has no rows in it")
        return {"name": name, "sheets": sheets, "guess": reqimport.guess(sheets), "fields": list(reqimport.FIELDS)}

    @app.post("/api/rooms/{rid}/request-list/import/rows")
    def request_import(rid: str, body: ImportIn, uid: str = Depends(user)):
        for r in body.rows:
            check_value("priority", r.priority)
            if not r.title.strip():
                raise HTTPException(400, "Every request needs a title")
        if not UUID_RE.match(body.org_id):
            raise HTTPException(400, "Pick the bidder whose list this is")
        with db.tx(uid) as c:
            room_seen(c, rid)
            need_manage(c, rid)
            sections: dict = {}
            rows = [insert(c, rid, body.org_id, r, "import", True, sections) for r in body.rows]
            org = c.execute("select name from org where id = %s", (body.org_id,)).fetchone()
            c.execute("select log('request.imported', %s, %s)", (rid, Jsonb({"org": body.org_id, "org_name": org["name"] if org else None,
                                                                             "count": len(rows), "sections": len(sections), "name": body.name})))
        return {"ok": True, "added": len(rows), "sections": len(sections)}

    TEMPLATE_HEAD = ["Number", "Section", "Subsection", "Request", "Description", "Priority", "Mandatory", "Due"]

    @app.get("/api/request-list/template")
    def request_template(uid: str = Depends(user)):
        """A blank list in the columns the import reads by name, with two example rows."""
        rows = [["1.1", "Financial", "Audit", "Audited financial statements, last three years", "Including notes and auditor's letters",
                 "High", "Yes", "2027-01-15"],
                ["2.1", "Legal", "", "Customer contracts over $100k", "With all amendments", "Normal", "", ""]]
        data = xlsxout.workbook("Requests", TEMPLATE_HEAD, rows, [8, 16, 14, 48, 40, 9, 10, 11])
        return Response(data, media_type=XLSX, headers={"Content-Disposition": 'attachment; filename="Request list template.xlsx"'})

    # ------------------------------------------------------------------ export
    @app.get("/api/rooms/{rid}/request-list/export")
    def request_export(rid: str, org_id: str | None = None, uid: str = Depends(user)):
        """The list as .xlsx with every field and status. Outside people get their own firm's list, with only
        the files they can open; staff get one bidder's list or every bidder's, one sheet each."""
        with db.tx(uid) as c:
            room = room_seen(c, rid)
            staff = is_staff(c)
            if staff:
                need(c, None, rid)
            where, args = "q.room_id = %(r)s", {"r": rid}
            if org_id:
                if not UUID_RE.match(org_id):
                    raise HTTPException(404, "Not found")
                where += " and q.org_id = %(o)s"
                args["o"] = org_id
            rows = fetch(c, where, args, staff, uid)
            if not staff:
                firm = c.execute("select name from org where id = my_org()").fetchone()["name"]
            else:
                # a firm staff cannot see (or none at all) is Not found, not a 500 on a missing row
                o = c.execute("select name from org where id = %s", (org_id,)).fetchone() if org_id else None
                if org_id and not o:
                    raise HTTPException(404, "Not found")
                firm = o["name"] if o else None
            c.execute("select log('request.exported', %s, %s)", (rid, Jsonb({"org": org_id, "org_name": firm, "count": len(rows)})))
        header = ["Number", "Section", "Subsection", "Request", "Description", "Priority", "Mandatory", "Status", "Reason not applicable",
                  "Due", "Submitted", "Completed", "Files"] + (["Owner"] if staff else []) + ["Bidder's ref", "Added", "Added by"]
        widths = [8, 16, 14, 48, 40, 9, 10, 14, 28, 11, 11, 11, 44] + ([18] if staff else []) + [10, 11, 18]

        def line(r):
            return [r["number"], r["section"], r["subsection"], r["title"], r["detail"], PRIORITY.get(r["priority"]),
                    "Yes" if r["mandatory"] else None, STATUS.get(r["status"]), r["na_reason"], _iso(r["due_on"]),
                    r["submitted_at"].date().isoformat() if r["submitted_at"] else None,
                    r["completed_at"].date().isoformat() if r["completed_at"] else None,
                    "\n".join(f["name"] for f in r["files"])] + ([r["owner"]] if staff else []) + [
                    r["ref"], r["created_at"].date().isoformat(), r["created_by_name"]]
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        bidders: dict[str, list] = {}
        for r in rows:
            bidders.setdefault(r["org"], []).append(r)
        if firm and firm not in bidders:
            bidders[firm] = []
        sheets = [(name, f"{room['name']}: requests from {name}, {stamp}", header, [line(r) for r in rs], widths)
                  for name, rs in sorted(bidders.items(), key=lambda kv: kv[0].lower())] or \
                 [("Requests", f"{room['name']}: requests, {stamp}", header, [], widths)]
        data = xlsxout.workbook_many(sheets, f"{room['name']} requests")
        fname = re.sub(r"[^A-Za-z0-9 ._()-]", "_", f"{room['name']} requests{' ' + firm if firm else ''} {stamp}.xlsx")[:150]
        return Response(data, media_type=XLSX, headers={"Content-Disposition": f'attachment; filename="{fname}"'})
