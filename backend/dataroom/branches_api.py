"""The branch API (Package I of the content editing and branches plan; contract in docs/BRANCH_API.md).

Staff only, mounted through the seam (`@seams.routes`). Every change is one of the database functions of
migrations 041 and 048 (which check the permission, freeze, end date and clashes again and write the
audit log and the branch's history); this module adds the plain messages, one call per screen action, the shapes the branch
screens draw (Packages H and J), and the anchors of marks drawn on a page.

What a branch serves changes only when a state is published. Who is on which line changes at once.
Nothing here is ever sent to anyone outside Surge, and View as makes the staff member's own visit and
copy, never a recipient's.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid as _uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any

import psycopg
from fastapi import Depends, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from . import seams

MAIN = "00000000-0000-0000-0000-000000000000"
OPEN = ("draft", "needs_approval", "needs_update")
MAX_MARKS = 2000


# ============================================================================ Package F, through one seam
def layer_hash(kind: str, payload: dict) -> bytes:
    """file_layer.content_hash, exactly as renditions.layer_hash (Package F) makes it; the builder
    recomputes it and refuses a layer whose hash differs. Uses F's function when it is there, so the two
    can never drift once F is merged; the copy below is the same formula (tested to agree)."""
    try:
        from .renditions import layer_hash as f_hash          # Package F
    except ImportError:
        f_hash = None
    if f_hash is not None:
        return f_hash(kind, payload)
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(b"vdr-layer/1\0" + kind.encode() + b"\0" + body.encode()).digest()


def rendition_engine() -> str | None:
    """The builder's engine string (Package F), or None when F is not installed here."""
    try:
        from .renditions import ENGINE                        # Package F
    except ImportError:
        return None
    return ENGINE


def ensure_rendition(c, file_id: str, version: int, layers: list[str], prio: int = 10) -> str | None:
    """The rendition of one recipe (a version plus layers in order), made once and cached by Package F
    (content addressed). None when F's builder is not installed here."""
    engine = rendition_engine()
    if engine is None or not _val(c, "select to_regprocedure('vdr.rendition_ensure(uuid, integer, uuid[], text, integer)') is not null as ok"):
        return None
    return str(_val(c, "select rendition_ensure(%s, %s, %s::uuid[], %s, %s) as r", (file_id, version, layers, engine, prio)))


# ================================================================================================ errors
class Refused(Exception):
    def __init__(self, status: int, detail: str, reason: str):
        super().__init__(detail)
        self.status, self.detail, self.reason = status, detail, reason


_STATE_REASONS = (("branch above", "parent"), ("frozen", "frozen"), ("has ended", "ended"), ("was removed", "removed"),
                  ("being prepared", "preparing"), ("placed again", "needs_update"),
                  ("Edited branches are switched off", "edits_off"), ("two lines", "clash"),
                  ("nothing live yet", "parent"))


def _refusal(e: psycopg.Error) -> Refused | None:
    code = e.sqlstate or ""
    msg = (e.diag.message_primary or str(e)).split("\n")[0].strip()
    # our functions' messages (RAISE in PL/pgSQL); Postgres' own are never echoed (security review L3)
    own = msg[:1].isupper() and " at RAISE" in ((e.diag.context or "").split("\n")[0])
    if code == "42704" or code == "22P02":
        return Refused(404, "Not found", "not_found")
    if code == "42501":
        return Refused(403, msg if own and msg != "Not allowed" else "Not allowed", "forbidden")
    if code == "23505":
        return Refused(409, msg if own else "That conflicts with what is already there", "clash")
    if code == "55000":
        if "branch above" in msg and ("ended" in msg or "removed" in msg):
            return Refused(409, msg, "parent")
        for needle, reason in _STATE_REASONS:
            if needle in msg:
                return Refused(409, msg, reason)
        return Refused(409, msg, "state")
    if code in ("22023", "23514", "23503", "22007", "22008", "22001", "23502"):
        return Refused(400, msg if own else "That value is outside what is allowed", "invalid")
    return None


@contextmanager
def refusals():
    """Around a transaction: a refusal from the database becomes the contract's error (after the
    transaction has rolled back)."""
    try:
        yield
    except psycopg.Error as e:
        r = _refusal(e)
        if r is None:
            raise
        raise r from None


def _id(v: Any) -> str:
    try:
        return str(_uuid.UUID(str(v)))
    except (ValueError, TypeError, AttributeError):
        raise Refused(404, "Not found", "not_found") from None


def _bad(msg: str) -> Refused:
    return Refused(400, msg, "invalid")


# ============================================================================================ request bodies
class Who(BaseModel):
    account_id: str | None = None
    org_id: str | None = None
    group_id: str | None = None


class LayerIn(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    reason: str | None = Field(default=None, max_length=2000)
    marks: list[dict] = Field(default_factory=list)
    draft: bool = True
    base_version: int | None = None


class CreateIn(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    starts_from: str | None = None
    reason: str | None = Field(default=None, max_length=2000)
    audience: list[Who] = Field(default_factory=list)
    follow: bool = False
    ask: str | None = None
    layer: LayerIn | None = None


class RenameIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class LineIn(Who):
    line: str | None = None
    clear: bool = False


class UpdateIn(BaseModel):
    base_version: int | None = None


class ResolveIn(BaseModel):
    marks: list[dict]


class ViewAsIn(BaseModel):
    branch_id: str
    state_id: str | None = None
    entry_id: str | None = None          # the branch as it was right after a history entry (5.3)


class NameIn(BaseModel):
    name: str | None = Field(default=None, max_length=120)


class NoteIn(BaseModel):
    note: str | None = Field(default=None, max_length=300)


class PageIn(BaseModel):
    page: int


class FollowIn(BaseModel):
    on: bool
    ask: str | None = None


class OnIn(BaseModel):
    on: bool


class EndIn(BaseModel):
    at: datetime | None = None


# ================================================================================================ helpers
def _rows(c, sql, args=()) -> list[dict]:
    return c.execute(sql, args).fetchall()


def _row(c, sql, args=()) -> dict | None:
    return c.execute(sql, args).fetchone()


def _val(c, sql, args=()):
    r = c.execute(sql, args).fetchone()
    return None if r is None else next(iter(r.values()))


def _iso(t) -> str | None:
    return t.isoformat() if t else None


def _staff(c) -> None:
    if not _val(c, "select is_staff() as ok"):
        raise Refused(403, "Not allowed", "forbidden")


PERM_MSG = {"files.upload": "Your role cannot upload files",
            "branches.manage": "Your role cannot manage branches", "branches.approve": "Your role cannot approve branch changes",
            "files.see_through": "Your role cannot see through redactions",
            "rooms.settings": "Your role cannot change room settings"}


def _need(c, room, perm: str | None = None) -> None:
    """Staff who work in the room (else 404), holding perm (else 403 with the reason)."""
    r = _row(c, "select can_room(%(r)s) as here, (%(p)s::text is null or can_in_room(%(p)s::text, %(r)s)) as ok",
             {"r": room, "p": perm})
    if not r["here"]:
        raise Refused(404, "Not found", "not_found")
    if not r["ok"]:
        raise Refused(403, PERM_MSG[perm], "forbidden")


def _file(c, file_id: str) -> dict:
    _staff(c)
    f = _row(c, """select f.id, f.name, f.room_id, f.folder_id, f.version, f.status,
                          coalesce((to_jsonb(f)->>'lined')::boolean, false) as lined
                   from file f where f.id = %s and f.status <> 'removed'""", (_id(file_id),))
    if f is None:
        raise Refused(404, "Not found", "not_found")
    _need(c, f["room_id"])
    return f


def _branch_file(c, branch_id: str) -> tuple[dict, dict]:
    _staff(c)
    b = _row(c, "select id, file_id from branch where id = %s", (_id(branch_id),))
    if b is None:
        raise Refused(404, "Not found", "not_found")
    return b, _file(c, str(b["file_id"]))


def _state_file(c, state_id: str) -> tuple[dict, dict]:
    _staff(c)
    s = _row(c, "select id, branch_id, file_id, status, base_version from branch_state where id = %s", (_id(state_id),))
    if s is None:
        raise Refused(404, "Not found", "not_found")
    return s, _file(c, str(s["file_id"]))


def _person(names: dict, aid) -> dict | None:
    if aid is None:
        return None
    return {"id": str(aid), "name": names.get(str(aid))}


def _names(c, ids) -> dict:
    ids = sorted({str(i) for i in ids if i})
    if not ids:
        return {}
    return {str(r["id"]): r["name"] for r in _rows(c, "select id, name from account where id = any(%s::uuid[])", (ids,))}


# ================================================================================================= marks
def _mark_view(m: dict, words: bool = False) -> dict:
    """A mark as staff screens list it. The words under it (a text mark's quote, a rule's term) only for
    staff who hold files.see_through (Ram, 16 Nov)."""
    a = m.get("anchor") or {}
    kind = a.get("kind")
    boxes = m.get("boxes") or []
    page = boxes[0][0] if boxes else a.get("page")
    return {"id": str(m.get("id")), "kind": kind, "words": a.get("quote") if kind == "text" and words else None,
            "term": (a.get("term") or a.get("pattern")) if kind == "rule" and words else None,
            "page": page, "reason": m.get("reason")}


class _Base:
    """A version's original, its text and its pixels, made only when a mark needs them (staff only)."""

    def __init__(self, x: seams.Ctx, c, file_id: str, version: int):
        fv = _row(c, "select storage_key, wrapped_key, aad, pages from file_version where file_id = %s and version = %s", (file_id, version))
        if fv is None:
            raise _bad(f"There is no version {version}")
        self.x, self.fv, self.version = x, fv, version
        self.pages = int(fv["pages"] or 0)
        self._pdf = None
        self._text = None
        self._grey: dict = {}

    @property
    def pdf(self) -> bytes:
        if self._pdf is None:
            from . import warm
            self._pdf = warm.plain(self.x.store, self.x.master, self.fv["storage_key"], bytes(self.fv["wrapped_key"]), self.fv["aad"])
        return self._pdf

    def text(self):
        if self._text is None:
            from . import anchors, redact, warm
            src = (self.fv["storage_key"], bytes(self.fv["wrapped_key"]))
            pdf = self.pdf
            self._text = anchors.Text([(n, warm.layout(src, n, False, lambda n=n: redact.text_layout(pdf, n)))
                                       for n in range(1, self.pages + 1)])
        return self._text

    def region(self, page: int, rect):
        from . import copies
        if not 1 <= page <= self.pages:
            return None
        g = self._grey.get(page)
        if g is None:
            g = copies.render_page(self.pdf, page, copies.WIDTH).mean(axis=2).round().astype("uint8")
            self._grey[page] = g
        h, w = g.shape
        x, y, rw, rh = rect
        x0, y0 = int(round(x * w)), int(round(y * h))
        x1, y1 = max(x0 + 1, int(round((x + rw) * w))), max(y0 + 1, int(round((y + rh) * h)))
        import numpy as np
        cut = np.ascontiguousarray(g[y0:y1, x0:x1])
        return cut.shape[1], cut.shape[0], cut.tobytes()

    def resolve(self, anchor: dict):
        from . import anchors
        kind = anchor.get("kind")
        try:
            if kind in ("text", "rule"):
                return anchors.resolve(anchor, text=self.text())
            if kind == "area":
                return anchors.resolve(anchor, pages=range(1, self.pages + 1), region=self.region)
        except ValueError as e:
            return anchors.Resolution("lost", f"unreadable: {e}"[:120])
        return anchors.Resolution("lost", f"not_in_pdf_{kind}")


def _box(v, pages: int) -> list[float]:
    if not (isinstance(v, (list, tuple)) and len(v) == 4 and all(isinstance(n, (int, float)) for n in v)):
        raise _bad("A box is [x, y, w, h], fractions of the page")
    x, y, w, h = (float(n) for n in v)
    if not (0 <= x <= 1 and 0 <= y <= 1 and 0 < w <= 1 and 0 < h <= 1 and x + w <= 1.0001 and y + h <= 1.0001):
        raise _bad("A box is [x, y, w, h], fractions of the page")
    return [round(x, 6), round(y, 6), round(w, 6), round(h, 6)]


def _page(v, pages: int) -> int:
    if not isinstance(v, int) or isinstance(v, bool) or not 1 <= v <= max(pages, 1):
        raise _bad(f"A page is 1 to {pages}")
    return v


def _new_id() -> str:
    return "m" + _uuid.uuid4().hex[:12]


def _reason(m: dict, default: str | None) -> str | None:
    r = m.get("reason", default)
    if r is not None and (not isinstance(r, str) or len(r) > 200):
        raise _bad("A mark's reason is up to 200 characters")
    return r


def make_marks(base: _Base, marks: list, default_reason: str | None) -> list[dict]:
    """Marks as the builder reads them (payload version 1, docs/DECISIONS.md "Rendition builder"), from
    what the screens send: a box on the page (anchors made here from the base version's words, else its
    pixels), a rule, or an anchor made elsewhere."""
    from . import anchors
    if not isinstance(marks, list) or not marks:
        raise _bad("Mark something first")
    if len(marks) > MAX_MARKS:
        raise _bad(f"At most {MAX_MARKS} marks at a time")
    out: list[dict] = []
    for m in marks:
        if not isinstance(m, dict):
            raise _bad("A mark is a box on a page, a rule or an anchor")
        reason = _reason(m, default_reason)
        if "box" in m or "page" in m:
            page, box = _page(m.get("page"), base.pages), _box(m.get("box"), base.pages)
            made = anchors.anchors_in_box(base.text(), page, box)
            if not made:
                tmp = {"rect": box, "margin": 0.01}
                gray = base.region(page, anchors.area_region(tmp))
                if gray is None:
                    raise _bad(f"A page is 1 to {base.pages}")
                made = [anchors.area_anchor(page, box, gray)]
            for a in made:
                out.append({"id": _new_id(), "anchor": a, "boxes": [[page, *box]], "reason": reason})
        elif "rule" in m:
            r = m["rule"]
            if not isinstance(r, dict):
                raise _bad("A rule is {\"term\": ...} or {\"pattern\": ...}")
            try:
                a = anchors.rule_anchor(r.get("term"), pattern=r.get("pattern"), case=bool(r.get("case", False)),
                                        whole_word=bool(r.get("whole_word", True)))
            except (ValueError, re.error) as e:
                raise _bad(f"That rule cannot be used: {e}") from None
            out.append({"id": _new_id(), "anchor": a, "reason": reason})
        elif "anchor" in m:
            a = m["anchor"]
            if not isinstance(a, dict) or a.get("kind") not in ("text", "area", "rule", "cells"):
                raise _bad("An anchor is a text, area, rule or cells anchor")
            mk = {"id": str(m.get("id") or _new_id())[:40], "anchor": a, "reason": reason}
            if m.get("boxes") is not None:
                bx = m["boxes"]
                if not isinstance(bx, list) or not bx:
                    raise _bad("boxes is a list of [page, x, y, w, h]")
                mk["boxes"] = [[_page(b[0], base.pages), *_box(list(b[1:]), base.pages)] for b in bx
                               if isinstance(b, (list, tuple)) and len(b) == 5] or None
                if mk["boxes"] is None:
                    raise _bad("boxes is a list of [page, x, y, w, h]")
            out.append(mk)
        else:
            raise _bad("A mark is a box on a page, a rule or an anchor")
    ids = [m["id"] for m in out]
    if len(set(ids)) != len(ids):
        raise _bad("Two marks have the same id")
    return out


# ============================================================================================ the file's lines
class FileView:
    """Everything the branch screens show about one file's branches, read in a fixed number of queries."""

    def __init__(self, c, f: dict, removed: bool = False):
        self.c, self.f = c, f
        fid, room = str(f["id"]), f["room_id"]
        self.now = _val(c, "select now() as t")
        self.branches = {str(b["id"]): b for b in _rows(c, "select * from branch where file_id = %s order by created_at, id", (fid,))}
        self.states = _rows(c, """select id, branch_id, seq, status, base_version, layers, rendition_id, carry_report, parent_state_id,
                                         created_by, created_at, published_by, published_at, superseded_at
                                  from branch_state where file_id = %s and status in ('live', 'draft', 'needs_approval', 'needs_update')""", (fid,))
        self.live = {str(s["branch_id"]): s for s in self.states if s["status"] == "live"}
        self.open = {str(s["branch_id"]): s for s in self.states if s["status"] in OPEN}
        rids = [str(s["rendition_id"]) for s in self.states if s["rendition_id"]]
        self.rends = {str(r["id"]): r for r in _rows(c, """select id, status, pages, base_version, verify_report, blob_key is not null as cached
                                                         from rendition where id = any(%s::uuid[])""", (rids,))} if rids else {}
        self.builds = {str(r["state_id"]): r for r in _rows(c, "select * from branch_builds(%s)", (fid,))}
        self.entries = _rows(c, """select ba.id, ba.branch_id, ba.account_id, ba.org_id, ba.group_id, ba.added_by, ba.added_at,
                                          coalesce(a.name, o.name, g.name) as name, ao.name as person_org,
                                          case when ba.org_id is not null then (select count(*) from account x where x.org_id = ba.org_id and not x.is_staff)
                                               when ba.group_id is not null then (select count(*) from membership m where m.group_id = ba.group_id and m.status <> 'removed')
                                          end as people
                                   from branch_audience ba left join account a on a.id = ba.account_id left join org ao on ao.id = a.org_id
                                   left join org o on o.id = ba.org_id left join room_group g on g.id = ba.group_id
                                   where ba.file_id = %s and ba.removed_at is null order by ba.added_at""", (fid,))
        self.layers = {str(l["id"]): l for l in _rows(c, """select id, base_version, branch_id, kind, ord, payload, enabled, created_by, created_at
                                                          from file_layer where file_id = %s""", (fid,))}
        self.own = _rows(c, """select bl.branch_id, bl.layer_id, bl.enabled, bl.name, bl.reason, bl.added_by, bl.added_at, bl.changed_by, bl.changed_at,
                                      l.ord, l.created_at
                               from branch_layer bl join file_layer l on l.id = bl.layer_id
                               where l.file_id = %s order by l.ord, l.created_at""", (fid,))
        self.edits = _rows(c, """select e.* from branch_edit e join branch b on b.id = e.branch_id where b.file_id = %s order by e.requested_at""", (fid,))
        self.held = _rows(c, "select h.account_id, h.name, h.lines, o.name as org_name from branch_held(%s) h join account a on a.id = h.account_id "
                             "left join org o on o.id = a.org_id", (fid,))
        self.lines = _rows(c, "select * from branch_room_lines(%s, %s)", (room, fid))
        p = _row(c, """select can_in_room('branches.manage', %(r)s) as manage, can_in_room('branches.approve', %(r)s) as approve,
                              can_in_room('files.see_through', %(r)s) as see_through,
                              exists (select 1 from account where id = me() and is_staff and status = 'active' and role = 'admin') as purge,
                              (select branch_edits from room where id = %(r)s) as edits_on, me() as me""", {"r": room})
        self.can = {k: bool(p[k]) for k in ("manage", "approve", "purge", "edits_on", "see_through")}
        self.me = str(p["me"])
        ids = [b[k] for b in self.branches.values() for k in ("created_by", "frozen_by", "removed_by", "follow_requested_by",
                                                                  "follow_asked_of", "follow_approved_by")]
        ids += [s[k] for s in self.states for k in ("created_by", "published_by")]
        ids += [e["added_by"] for e in self.entries] + [o[k] for o in self.own for k in ("added_by", "changed_by")]
        ids += [e[k] for e in self.edits for k in ("requested_by", "approved_by", "sent_back_by")]
        self.names = _names(c, ids)
        if not removed:
            self.shown = [b for b in self.branches.values() if b["removed_at"] is None]
        else:
            self.shown = list(self.branches.values())

    # ---------------------------------------------------------------- the tree
    def chain(self, bid: str) -> list[dict]:
        """The branch and every branch above it, root first."""
        out, b = [], self.branches.get(bid)
        while b is not None:
            out.insert(0, b)
            b = self.branches.get(str(b["parent_id"])) if b["parent_id"] else None
        return out

    def children(self, bid: str) -> list[str]:
        return [k for k, b in self.branches.items() if str(b["parent_id"]) == bid and b["removed_at"] is None]

    def tree_order(self) -> list[dict]:
        shown = {str(b["id"]) for b in self.shown}
        out: list[dict] = []

        def walk(parent):
            for k, b in self.branches.items():
                if (str(b["parent_id"]) if b["parent_id"] else None) == parent and k in shown:
                    out.append(b)
                    walk(k)
        walk(None)
        return out

    # ---------------------------------------------------------------- people
    def people_on(self, bid: str | None) -> list[dict]:
        out = []
        for r in self.lines:
            if not r["sees"] or r["held"]:
                continue
            if (str(r["branch_id"]) if r["branch_id"] else None) != bid:
                continue
            out.append({"account_id": str(r["account_id"]), "name": r["name"], "email": r["email"],
                        "org_id": str(r["org_id"]) if r["org_id"] else None, "org_name": r["org_name"],
                        "via": {1: "person", 2: "firm", 3: "group"}.get(r["level"])})
        return out

    @staticmethod
    def firms(people: list[dict]) -> list[dict]:
        seen: dict = {}
        for p in people:
            if p["org_id"] and p["org_id"] not in seen:
                seen[p["org_id"]] = {"org_id": p["org_id"], "name": p["org_name"]}
        return list(seen.values())

    def entry(self, e: dict) -> dict:
        kind = "person" if e["account_id"] else "firm" if e["org_id"] else "group"
        n = e["people"]
        detail = e["person_org"] if kind == "person" else f"{n} {'person' if n == 1 else 'people'}"
        return {"id": str(e["id"]), "branch_id": str(e["branch_id"]) if e["branch_id"] else None, "kind": kind,
                "account_id": str(e["account_id"]) if e["account_id"] else None, "org_id": str(e["org_id"]) if e["org_id"] else None,
                "group_id": str(e["group_id"]) if e["group_id"] else None, "name": e["name"], "detail": detail,
                "added": {"at": _iso(e["added_at"]), "by": _person(self.names, e["added_by"])}}

    # ---------------------------------------------------------------- states
    def build_of(self, s: dict) -> tuple[str, str | None]:
        if s["status"] == "needs_update":
            return "held", None
        if s["rendition_id"]:
            r = self.rends.get(str(s["rendition_id"]))
            if r is None:
                return "queued", None
            if r["status"] == "failed":
                return "failed", (r["verify_report"] or {}).get("reason")
            if r["status"] == "ready" and not (r["verify_report"] or {}).get("clean", False):
                return "failed", (r["verify_report"] or {}).get("reason") or "The check of this draft found something"
            return r["status"], None
        j = self.builds.get(str(s["id"]))
        if j is None or j["status"] in ("done", "cancelled"):
            return ("none" if s["status"] in OPEN else "ready"), None
        return {"queued": "queued", "running": "building", "failed": "failed"}[j["status"]], j["error"]

    def ended(self, bid: str) -> bool:
        return any(b["expires_at"] is not None and b["expires_at"] <= self.now for b in self.chain(bid))

    def blockers(self, s: dict, flags: list[str]) -> list[str]:
        if s["status"] not in OPEN:
            return []
        out = [f for f in ("removed", "ended", "frozen") if f in flags]
        cr = s["carry_report"] or {}
        if s["status"] == "needs_update" or int(cr.get("lost") or 0) or int(cr.get("ambiguous") or 0):
            out.append("needs_update")
        if self.build_of(s)[0] != "ready":
            out.append("preparing")
        content = [l for l in s["layers"] if self.layers.get(str(l), {}).get("kind") not in (None, "redaction_set")]
        if content and not self.can["edits_on"]:
            out.append("edits_off")
        b = self.branches[str(s["branch_id"])]
        if b["parent_id"]:
            pl = self.live.get(str(b["parent_id"]))
            if pl is None or s["parent_state_id"] != pl["id"] or self.ended(str(b["parent_id"])):
                out.append("parent")
        if "held" in flags:
            out.append("clash")
        return out

    def carry(self, s: dict) -> dict | None:
        cr = s["carry_report"]
        if not cr:
            return None
        cr = dict(cr)
        lines = []
        names = {str(o["layer_id"]): o for o in self.own}
        for line in cr.get("marks") or []:
            line = dict(line)
            lay = self.layers.get(str(line.get("layer")))
            mk = next((m for m in ((lay or {}).get("payload") or {}).get("marks", []) if str(m.get("id")) == str(line.get("mark"))), None)
            if mk is not None:
                v = _mark_view(mk, self.can["see_through"])
                line.update(words=v["words"] or v["term"], reason=v["reason"])
            bl = names.get(str(line.get("layer")))
            line["layer_name"] = bl["name"] if bl else None
            lines.append(line)
        cr["marks"] = lines
        return cr

    def state(self, s: dict, flags: list[str] | None = None, with_layers: bool = False) -> dict:
        build, why = self.build_of(s)
        bl = self.blockers(s, flags if flags is not None else self.flags(str(s["branch_id"])))
        out = {"id": str(s["id"]), "seq": s["seq"], "label": f"State {s['seq']}",
               "status": "draft" if s["status"] == "needs_approval" else s["status"],
               "base_version": s["base_version"], "build": build, "build_reason": why,
               "rendition_id": str(s["rendition_id"]) if s["rendition_id"] else None,
               "carry": self.carry(s), "publishable": s["status"] in OPEN and not bl, "blockers": bl,
               "created": {"at": _iso(s["created_at"]), "by": _person(self.names, s["created_by"])},
               "published": ({"at": _iso(s["published_at"]), "by": _person(self.names, s["published_by"])} if s["published_at"] else None),
               "superseded_at": _iso(s["superseded_at"])}
        if with_layers:
            out["layers"] = self.state_layers(s)
        return out

    def state_layers(self, s: dict) -> list[dict]:
        own = {str(o["layer_id"]): o for o in self.own}
        out = []
        for lid in s["layers"]:
            l = self.layers.get(str(lid), {})
            o = own.get(str(lid))
            src = str(l.get("branch_id")) if l.get("branch_id") else None
            out.append({"id": str(lid), "name": o["name"] if o else None, "kind": l.get("kind"),
                        "from": ({"id": src, "name": self.branches[src]["name"]}
                                 if src and src != str(s["branch_id"]) and src in self.branches else None)})
        return out

    # ---------------------------------------------------------------- flags
    def flags(self, bid: str) -> list[str]:
        b = self.branches[bid]
        V = self.f["version"]
        live, draft = self.live.get(bid), self.open.get(bid)
        base = live["base_version"] if live else draft["base_version"] if draft else None
        out = []
        if b["removed_at"] is not None or any(x["removed_at"] is not None for x in self.chain(bid)):
            out.append("removed")
        if self.ended(bid):
            out.append("ended")
        if b["frozen_at"] is not None:
            out.append("frozen")
        if any(bid in {str(x) for x in h["lines"]} for h in self.held):
            out.append("held")
        if live is None:
            out.append("being_prepared")
        if draft is not None and (draft["status"] == "needs_update"):
            out.append("needs_update")
        if b["follow_requested_by"] and not b["follow_main"]:
            out.append("waits_for_approval")
        behind = live is not None and live["base_version"] < V
        if behind and b["parent_id"]:
            pl = self.live.get(str(b["parent_id"]))
            if pl is None or pl["base_version"] < V:
                out.append("waits_for_parent")
        if behind and "waits_for_parent" not in out:
            out.append("main_ahead")
        if draft is not None and draft["status"] != "needs_update":
            out.append("draft")
        if not out:
            out.append("up_to_date")
        return out

    def label(self, bid: str, state: str) -> str:
        b = self.branches[bid]
        if state == "waits_for_approval":
            who = self.names.get(str(b["follow_asked_of"])) if b["follow_asked_of"] else None
            return f"Waits for {who or 'approval'}"
        if state == "waits_for_parent":
            return f"Waits for {self.branches[str(b['parent_id'])]['name']}"
        if state == "main_ahead":
            return f"Main is {self.f['version'] - self.live[bid]['base_version']} ahead"
        return {"removed": "Removed", "ended": "Ended", "frozen": "Frozen", "held": "Held", "being_prepared": "Being prepared",
                "needs_update": "Marks to place again",
                "draft": "Not shown to the audience yet", "up_to_date": "Up to date"}[state]

    def follow(self, b: dict) -> dict:
        n = self.names
        return {"on": bool(b["follow_main"]),
                "asked": ({"by": _person(n, b["follow_requested_by"]), "at": _iso(b["follow_requested_at"]),
                           "of": _person(n, b["follow_asked_of"])} if b["follow_requested_by"] and not b["follow_main"] else None),
                "approved": ({"by": _person(n, b["follow_approved_by"]), "at": _iso(b["follow_approved_at"])} if b["follow_main"] else None),
                "you_can_approve": bool(self.can["approve"] and b["follow_requested_by"] and not b["follow_main"]
                                        and str(b["follow_requested_by"]) != self.me)}

    def own_of(self, bid: str) -> list[dict]:
        return [o for o in self.own if str(o["branch_id"]) == bid]

    def counts(self, bid: str, people: int) -> dict:
        layers = marks = rules = edits = 0
        for o in self.own_of(bid):
            l = self.layers[str(o["layer_id"])]
            if not (o["enabled"] and l["enabled"]):
                continue
            if l["kind"] != "redaction_set":
                edits += 1
                continue
            layers += 1
            for m in (l["payload"] or {}).get("marks", []):
                if (m.get("anchor") or {}).get("kind") == "rule":
                    rules += 1
                else:
                    marks += 1
        return {"layers": layers, "marks": marks, "rules": rules, "edits": edits, "people": people}

    def summary(self, b: dict) -> dict:
        bid = str(b["id"])
        fl = self.flags(bid)
        state = fl[0]
        live, draft = self.live.get(bid), self.open.get(bid)
        base = live["base_version"] if live else draft["base_version"] if draft else None
        people = self.people_on(bid)
        n = self.names
        return {
            "id": bid, "name": b["name"], "parent_id": str(b["parent_id"]) if b["parent_id"] else None, "depth": b["depth"],
            "reason": b["reason"], "children": self.children(bid), "base_version": base,
            "behind": max(0, self.f["version"] - base) if base else 0,
            "state": state, "state_label": self.label(bid, state), "flags": fl,
            "can_update": bool("main_ahead" in fl and self.can["manage"] and not {"frozen", "ended", "removed"} & set(fl)),
            "waits_for": ({"id": str(b["parent_id"]), "name": self.branches[str(b["parent_id"])]["name"]}
                          if "waits_for_parent" in fl else None),
            "live": self.state(live, fl) if live else None,
            "draft": self.state(draft, fl) if draft else None,
            "audience": [self.entry(e) for e in self.entries if str(e["branch_id"]) == bid],
            "people": people, "firms": self.firms(people),
            "counts": self.counts(bid, len(people)),
            "follow": self.follow(b),
            "frozen": {"at": _iso(b["frozen_at"]), "by": _person(n, b["frozen_by"])} if b["frozen_at"] else None,
            "ends_at": _iso(b["expires_at"]),
            "removed": {"at": _iso(b["removed_at"]), "by": _person(n, b["removed_by"])} if b["removed_at"] else None,
            "created": {"at": _iso(b["created_at"]), "by": _person(n, b["created_by"])},
        }

    def layer(self, o: dict, from_branch: dict | None, on: bool) -> dict:
        l = self.layers[str(o["layer_id"])]
        marks = [_mark_view(m, self.can["see_through"]) for m in (l["payload"] or {}).get("marks", [])]
        return {"id": str(l["id"]), "name": o["name"], "reason": o["reason"], "kind": l["kind"], "base_version": l["base_version"],
                "on": on, "from": {"id": str(from_branch["id"]), "name": from_branch["name"]} if from_branch else None,
                "marks": marks, "rule_count": sum(1 for m in marks if m["kind"] == "rule"),
                "mark_count": sum(1 for m in marks if m["kind"] != "rule"),
                "added": {"at": _iso(o["added_at"]), "by": _person(self.names, o["added_by"])},
                "switched": {"at": _iso(o["changed_at"]), "by": _person(self.names, o["changed_by"])} if o["changed_at"] else None}

    def detail(self, b: dict) -> dict:
        bid = str(b["id"])
        out = self.summary(b)
        out["parent"] = ({"id": str(b["parent_id"]), "name": self.branches[str(b["parent_id"])]["name"]} if b["parent_id"] else None)
        layers, rules = [], []
        for anc in self.chain(bid):
            aid = str(anc["id"])
            inherited = aid != bid
            live = self.live.get(aid)
            for o in self.own_of(aid):
                l = self.layers[str(o["layer_id"])]
                on = (o["layer_id"] in (live["layers"] if live else [])) if inherited and live else bool(o["enabled"] and l["enabled"])
                view = self.layer(o, anc if inherited else None, on)
                layers.append(view)
                if on:
                    for m in view["marks"]:
                        if m["kind"] == "rule":
                            rules.append({"layer_id": view["id"], "mark_id": m["id"], "term": m["term"], "found": None,
                                          "from": view["from"]})
        out["layers"] = layers
        out["rules"] = rules
        n = self.names
        on = {str(o["layer_id"]): bool(o["enabled"]) for o in self.own_of(bid)}
        out["edits"] = [{"id": str(e["id"]), "layer_id": str(e["layer_id"]), "what": None, "reason": e["reason"],
                         "requested": {"at": _iso(e["requested_at"]), "by": _person(n, e["requested_by"])},
                         "on": on.get(str(e["layer_id"]), False)}
                        for e in self.edits if str(e["branch_id"]) == bid]
        out["can"] = {k: self.can[k] for k in ("manage", "approve", "purge", "see_through")}
        return out


# ========================================================================================== marks placed
def placed_marks(c, base: _Base, layer_ids: list, base_version: int, only_page: int | None = None) -> list[dict]:
    """Where each redaction mark of a recipe lands on base_version: drawn on that version, as drawn; else
    resolved from its anchor (Package C). With the layer it belongs to and the raw mark."""
    ls = {str(l["id"]): l for l in _rows(c, "select id, kind, base_version, payload from file_layer where id = any(%s::uuid[])",
                                         ([str(l) for l in layer_ids],))}
    out = []
    for lid in layer_ids:
        l = ls.get(str(lid))
        if l is None or l["kind"] != "redaction_set":
            continue
        for m in (l["payload"] or {}).get("marks", []):
            a, drawn = m.get("anchor") or {}, m.get("boxes")
            was = [list(b) for b in drawn] if drawn else None
            if only_page is not None and drawn and l["base_version"] == base_version and all(b[0] != only_page for b in drawn):
                continue
            if drawn and l["base_version"] == base_version and a.get("kind") != "rule":
                out.append({"layer_id": str(lid), "mark_id": str(m.get("id")), "status": "placed", "boxes": was, "was": None, "mark": m})
                continue
            res = base.resolve(a)
            boxes = [[p["page"], *b] for p in res.places for b in p.get("boxes", [])] if res.status == "placed" else []
            out.append({"layer_id": str(lid), "mark_id": str(m.get("id")),
                        "status": res.status if res.status in ("placed", "ambiguous") else "lost",
                        "boxes": boxes, "was": was if l["base_version"] != base_version else None, "mark": m})
    return out


def words_under(base: _Base, page: int, boxes: list) -> str:
    """The words of base's text under the boxes on that page (what a redaction hides)."""
    from . import anchors
    text = base.text()
    found: list[str] = []
    for b in boxes:
        if b[0] != page:
            continue
        for a in anchors.anchors_in_box(text, page, b[1:5]):
            q = a.get("quote")
            if q and q not in found:
                found.append(q)
    return " ".join(found)


# =============================================================================================== history
ENTRY_COLS = """e.id, e.branch_id, e.file_id, e.seq, e.kind, e.by_id, e.at, e.layer_id, e.ref_entry, e.detail, e.own_layers,
                e.inherited, e.base_version, e.name, e.named_by, e.named_at"""


def _pages_of(payload: dict | None) -> list[int]:
    pages = set()
    for m in (payload or {}).get("marks", []):
        for b in m.get("boxes") or []:
            pages.add(int(b[0]))
        pg = (m.get("anchor") or {}).get("page")
        if not m.get("boxes") and isinstance(pg, int):
            pages.add(pg)
    return sorted(pages)


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _pages_text(pages: list[int]) -> str:
    if not pages:
        return ""
    return f" on page {pages[0]}" if len(pages) == 1 else " on pages " + ", ".join(str(p) for p in pages)


def _when(t) -> str:
    return t.strftime("%-d %b, %H:%M") if t else ""


class History:
    """A branch's history entries, shaped for the history list (contract section 5)."""

    def __init__(self, c, branch: dict, can_manage: bool):
        self.c, self.b, self.manage = c, branch, can_manage
        self.cur = {str(r["layer_id"]): bool(r["enabled"]) for r in
                    _rows(c, "select layer_id, enabled from branch_layer where branch_id = %s", (branch["id"],))}
        self.newest = _val(c, "select max(seq) as s from branch_entry where branch_id = %s", (branch["id"],)) or 0

    def load(self, entries: list[dict]) -> list[dict]:
        c = self.c
        lids = {str(e["layer_id"]) for e in entries if e["layer_id"]}
        self.layers = {str(l["id"]): l for l in _rows(c, """select l.id, l.kind, l.payload, bl.name from file_layer l
                                                          left join branch_layer bl on bl.layer_id = l.id and bl.branch_id = %s
                                                          where l.id = any(%s::uuid[])""", (self.b["id"], list(lids)))} if lids else {}
        refs = {str(e["ref_entry"]) for e in entries if e["ref_entry"]}
        self.refs = {str(r["id"]): r for r in _rows(c, "select id, seq, at, name from branch_entry where id = any(%s::uuid[])",
                                                    (list(refs),))} if refs else {}
        ids = [e["by_id"] for e in entries] + [e["named_by"] for e in entries]
        ids += [e["detail"].get(k) for e in entries for k in ("account", "asked_of", "requested_by") if isinstance(e["detail"], dict)]
        self.names = _names(c, ids)
        return [self.view(e) for e in entries]

    def what(self, e: dict, who: str) -> str:
        d, k = e["detail"] or {}, e["kind"]
        lay = self.layers.get(str(e["layer_id"])) if e["layer_id"] else None
        lname = (lay or {}).get("name") or d.get("name")
        if k == "created":
            return f"{who} made this branch"
        if k == "renamed":
            return f"{who} renamed it to {d.get('new')}"
        if k == "layer_added":
            n = int(d.get("marks") or 0)
            return f"{who} added {_plural(n, 'redaction')}{_pages_text(_pages_of((lay or {}).get('payload')))}"
        if k == "edit_added":
            return f"{who} added an edit"
        if k == "layer_on":
            return f"{who} brought back {lname or 'a change'}"
        if k == "layer_off":
            return f"{who} took out {lname or 'a change'}"
        if k == "audience_added":
            return f"{who} added {d.get('name')}"
        if k == "audience_removed":
            return f"{who} took {d.get('name')} off this branch"
        if k == "published":
            return "Follow main went live" if e["by_id"] is None else f"{who} published State {d.get('seq')}"
        if k == "frozen":
            return f"{who} froze this branch"
        if k == "unfrozen":
            return f"{who} unfroze this branch"
        if k == "end_set":
            return f"{who} cleared the end date" if not d.get("new") else f"{who} set it to end on {str(d.get('new'))[:10]}"
        if k == "follow_asked":
            return f"{who} asked {self.names.get(str(d.get('asked_of'))) or 'an approver'} to let it follow main"
        if k == "follow_on":
            return f"{who} approved follow main"
        if k == "follow_off":
            return f"{who} stopped following main"
        if k == "removed":
            return f"{who} removed this branch"
        if k == "restored":
            ref = self.refs.get(str(e["ref_entry"])) if e["ref_entry"] else None
            to = (ref or {}).get("name") or f"the version of {_when((ref or {}).get('at'))}" if ref else f"version {d.get('to_seq')}"
            return f"{who} restored {to}"
        if k == "undone":
            return f"{who} undid {chr(34) + lname + chr(34) if lname else 'change ' + str(d.get('seq'))}"
        if k == "looked_through":
            return f"{who} looked through {_plural(int(d.get('marks') or 0), 'redaction')} on page {d.get('page')}"
        return f"{who}: {k}"

    def view(self, e: dict) -> dict:
        n = self.names
        who = n.get(str(e["by_id"])) if e["by_id"] else "Surge"
        lay = self.layers.get(str(e["layer_id"])) if e["layer_id"] else None
        b = self.b
        live_ok = b["removed_at"] is None and b["frozen_at"] is None
        undo_kinds = ("layer_added", "edit_added", "layer_on", "layer_off")
        left = self.cur.get(str(e["layer_id"])) if e["layer_id"] else None
        ref = self.refs.get(str(e["ref_entry"])) if e["ref_entry"] else None
        return {"id": str(e["id"]), "seq": e["seq"], "kind": e["kind"], "at": _iso(e["at"]), "by": _person(n, e["by_id"]),
                "what": self.what(e, who or "Someone"),
                "layer": ({"id": str(e["layer_id"]), "name": lay.get("name"),
                           "marks": len((lay.get("payload") or {}).get("marks", [])), "pages": _pages_of(lay.get("payload"))}
                          if lay else None),
                "ref": {"id": str(ref["id"]), "seq": ref["seq"]} if ref else None,
                "detail": e["detail"], "base_version": e["base_version"],
                "name": e["name"], "named": {"at": _iso(e["named_at"]), "by": _person(n, e["named_by"])} if e["named_by"] else None,
                "can_preview": bool(e["own_layers"] or e["inherited"]),
                "can_restore": bool(self.manage and live_ok and e["seq"] < self.newest),
                "can_undo": bool(self.manage and live_ok and e["kind"] in undo_kinds and e["layer_id"] is not None
                                 and left is not None and left == (e["kind"] != "layer_off"))}


# What Package J's history list calls each kind of entry (branchApi.ts HistoryEntry.kind).
J_KIND = {"created": "created", "renamed": "created", "layer_added": "marks", "edit_added": "edit", "layer_on": "marks",
          "layer_off": "unmarks", "audience_added": "audience", "audience_removed": "audience", "published": "published",
          "frozen": "frozen", "unfrozen": "frozen", "end_set": "frozen", "follow_asked": "follow", "follow_on": "follow",
          "follow_off": "follow", "removed": "frozen", "restored": "restored", "undone": "undone"}
CONTENT = ("layer_added", "edit_added", "layer_on", "layer_off", "restored", "undone")


def _drawn(payload: dict | None) -> list[list]:
    """Where a layer's marks were drawn, as [page, x, y, w, h] (rules have no place of their own)."""
    out = []
    for m in (payload or {}).get("marks", []):
        for b in m.get("boxes") or []:
            out.append(list(b))
    return out


class Timeline(History):
    """The same entries in the shape of Package J's history list (Google Sheets style): a short sentence
    without the name (the list puts the name first), where the change sits, whether the audience sees it,
    and the state to preview it with."""

    def entries(self, rows: list[dict]) -> list[dict]:
        c, bid = self.c, self.b["id"]
        base = self.load(rows)
        states = _rows(c, """select id, status, base_version, layers, rendition_id, created_at from branch_state
                             where branch_id = %s order by seq desc""", (bid,))
        live = next((s for s in states if s["status"] == "live"), None)
        live_seq = None
        if live:
            live_seq = _val(c, """select max(seq) as s from branch_entry where branch_id = %s and kind = 'published'
                                  and detail->>'state' = %s""", (bid, str(live["id"])))
        edits = {str(r["layer_id"]): str(r["id"]) for r in _rows(c, "select id, layer_id from branch_edit where branch_id = %s", (bid,))}
        out = []
        for e, v in zip(rows, base):
            if e["kind"] == "looked_through":
                continue
            recipe = [str(x) for x in (e["inherited"] or [])] + [str(x) for x in (e["own_layers"] or [])]
            st = next((s for s in states if s["base_version"] == e["base_version"] and [str(x) for x in s["layers"]] == recipe
                       and s["status"] != "discarded"), None) or \
                 next((s for s in states if s["base_version"] == e["base_version"] and [str(x) for x in s["layers"]] == recipe), None)
            lay = self.layers.get(str(e["layer_id"])) if e["layer_id"] else None
            rects = _drawn((lay or {}).get("payload")) if e["kind"] in CONTENT else []
            kind = J_KIND.get(e["kind"], "created")
            d = e["detail"] or {}
            if e["kind"] == "published" and e["by_id"] is not None:
                prev = _val(c, """select (detail->>'base_version')::int as v from branch_entry where branch_id = %s and kind = 'published'
                                  and seq < %s order by seq desc limit 1""", (bid, e["seq"]))
                if prev is not None and d.get("base_version") is not None and int(d["base_version"]) != prev:
                    kind = "updated"
            out.append({"id": v["id"], "seq": v["seq"], "at": v["at"], "by": v["by"], "kind": kind, "event": e["kind"],
                        "text": self.short(e, kind), "page": rects[0][0] if rects else None, "name": v["name"], "named": v["named"],
                        "live": live_seq is not None and e["seq"] == live_seq,
                        "draft": e["kind"] in CONTENT and (live_seq is None or e["seq"] > live_seq),
                        "state_id": str(st["id"]) if st else None, "rects": rects,
                        "base_version": e["base_version"], "layer": v["layer"], "ref": v["ref"],
                        "can_undo": v["can_undo"], "can_restore": v["can_restore"], "can_preview": v["can_preview"],
                        "edit": edits.get(str(e["layer_id"])) if e["kind"] == "edit_added" and e["layer_id"] else None})
        return out

    def short(self, e: dict, kind: str) -> str:
        d, k = e["detail"] or {}, e["kind"]
        lay = self.layers.get(str(e["layer_id"])) if e["layer_id"] else None
        n = len(((lay or {}).get("payload") or {}).get("marks", [])) if lay else int(d.get("marks") or 0)
        pages = _pages_of((lay or {}).get("payload"))
        if k == "created":
            return "made this branch"
        if k == "renamed":
            return f"renamed it {d.get('new')}"
        if k == "layer_added":
            return f"redacted {_plural(n, 'item')}{_pages_text(pages)}"
        if k == "edit_added":
            return "edited the document"
        if k == "layer_on":
            return f"brought back {_plural(n, 'redaction')}{_pages_text(pages)}"
        if k == "layer_off":
            return f"took out {_plural(n, 'redaction')}{_pages_text(pages)}"
        if k == "audience_added":
            return f"added {d.get('name')} to the audience"
        if k == "audience_removed":
            return f"took {d.get('name')} off the audience"
        if k == "published":
            if e["by_id"] is None:
                return f"followed main to v{d.get('base_version')}"
            return f"moved it to v{d.get('base_version')} and published it" if kind == "updated" else "published it to the audience"
        if k == "frozen":
            return "froze it"
        if k == "unfrozen":
            return "unfroze it"
        if k == "end_set":
            return f"set it to end on {str(d.get('new'))[:10]}" if d.get("new") else "cleared its end date"
        if k == "follow_asked":
            return f"asked {self.names.get(str(d.get('asked_of'))) or 'an approver'} to let it follow main"
        if k == "follow_on":
            return "approved Follow main"
        if k == "follow_off":
            return "stopped following main"
        if k == "removed":
            return "deleted this branch"
        if k == "restored":
            ref = self.refs.get(str(e["ref_entry"])) if e["ref_entry"] else None
            if ref and ref.get("name"):
                return f"restored \u201c{ref['name']}\u201d"
            return f"restored the version of {_when(ref['at'])}" if ref else "restored an earlier version"
        if k == "undone":
            what = {"layer_added": f"redacted {_plural(n, 'item')}{_pages_text(pages)}", "edit_added": "an edit",
                    "layer_on": "bringing back redactions", "layer_off": "taking out redactions"}.get(d.get("kind"), "a change")
            return f"undid \u201c{what}\u201d" if d.get("kind") == "layer_added" else f"undid {what}"
        return k


def _approvers(c, room) -> list[dict]:
    return [{"id": str(r["id"]), "name": r["name"]} for r in _rows(c, """
        select a.id, a.name from account a
        where a.is_staff and a.status = 'active' and a.id <> me() and acct_can(a.id, 'branches.approve') and acct_can_room(a.id, %s)
        order by a.name""", (room,))]


def _audience_label(v: FileView, bid: str) -> str:
    people = v.people_on(bid)
    if not people:
        return "Nobody yet"
    firms = v.firms(people)
    if len(firms) == 1:
        whole = _val(v.c, "select count(*) from account where org_id = %s and not is_staff", (firms[0]["org_id"],))
        return firms[0]["name"] if whole == len(people) else ", ".join(p["name"] for p in people)
    return ", ".join(f["name"] for f in firms) or ", ".join(p["name"] for p in people)


# =============================================================================================== writing
def _layer_base(v: FileView, bid: str) -> int:
    """The version a new layer of a branch is drawn on: its open draft's, else its live state's, else main's
    current; a child: its parent's live base. Same rule as branch_layer_base (048)."""
    b = v.branches[bid]
    if b["parent_id"]:
        pl = v.live.get(str(b["parent_id"]))
        if pl is None:
            raise Refused(409, "The branch above has nothing live yet", "parent")
        return pl["base_version"]
    if bid in v.open:
        return v.open[bid]["base_version"]
    if bid in v.live:
        return v.live[bid]["base_version"]
    return v.f["version"]


def _redraft(c, v: FileView, bid: str) -> str:
    """A new draft of the branch as it is now, on the base it is being worked on."""
    b = v.branches[bid]
    base = None
    if not b["parent_id"]:
        s = v.open.get(bid) or v.live.get(bid)
        base = s["base_version"] if s else None
    return str(_val(c, "select branch_draft(%s, %s) as s", (bid, base)))


def _put_line(c, fid: str, who: Who, line: str | None, clear: bool = False) -> None:
    """One person, firm or group onto a line of the file (null: main), moving them if they already have an
    entry. A person whose line would then be what their firm or group gives them anyway is not set apart."""
    keys = [(k, getattr(who, k)) for k in ("account_id", "org_id", "group_id") if getattr(who, k)]
    if len(keys) != 1:
        raise _bad("Name one person, firm or group")
    col, val = keys[0][0], _id(keys[0][1])
    line = _id(line) if line else None
    cur = _row(c, f"select id, branch_id from branch_audience where file_id = %s and {col} = %s and removed_at is null", (fid, val))
    if clear:
        if cur:
            c.execute("select branch_audience_remove(%s)", (cur["id"],))
        return
    if cur and (str(cur["branch_id"]) if cur["branch_id"] else None) == line:
        return
    if cur:
        c.execute("select branch_audience_remove(%s)", (cur["id"],))
    if col == "account_id":
        below = _row(c, "select level, branch_id, held from branch_line(%s, %s)", (fid, val))
        if below and not below["held"] and (str(below["branch_id"]) if below["branch_id"] else None) == line:
            return
    arg = {"account_id": "who", "org_id": "firm", "group_id": "grp"}[col]
    c.execute(f"select branch_audience_add(%s, %s, {arg} => %s)", (fid, line, val))


def _who_name(c, who: Who) -> str | None:
    if who.account_id:
        return _val(c, "select name from account where id = %s", (_id(who.account_id),))
    if who.org_id:
        return _val(c, "select name from org where id = %s", (_id(who.org_id),))
    if who.group_id:
        return _val(c, "select name from room_group where id = %s", (_id(who.group_id),))
    return None


def _new_layer(x, c, v: FileView, bid: str, body: LayerIn) -> str:
    base = _layer_base(v, bid)
    if body.base_version is not None and body.base_version != base:
        raise Refused(409, f"This branch is being worked on v{base}; mark that version", "state")
    marks = make_marks(_Base(x, c, str(v.f["id"]), base), body.marks, body.reason)
    payload = {"v": 1, "marks": marks}
    return str(_val(c, "select branch_layer_create(%s, %s, %s, %s, %s, %s) as l",
                    (bid, json.dumps(payload), layer_hash("redaction_set", payload), (body.name or "").strip() or None, body.reason, base)))


# ================================================================================================= routes
@seams.routes
def mount(x: seams.Ctx) -> None:
    app, db = x.app, x.db

    @app.exception_handler(Refused)
    async def refused(_, e: Refused):
        return JSONResponse({"detail": e.detail, "reason": e.reason}, status_code=e.status)

    def view(c, file_id: str, removed: bool = False) -> FileView:
        return FileView(c, _file(c, file_id), removed)

    # ------------------------------------------------------------------------- reading
    @app.get("/api/files/{file_id}/branches")
    def file_branches(file_id: str, removed: int = 0, uid: str = Depends(x.user)):
        with refusals(), db.tx(uid) as c:
            v = view(c, file_id, bool(removed))
            main_people = v.people_on(None)
            return {"file": {k: (str(v.f[k]) if k in ("id", "room_id") else v.f[k]) for k in ("id", "name", "room_id", "version", "status", "lined")},
                    "main": {"version": v.f["version"], "people": len(main_people), "firms": v.firms(main_people),
                             "people_list": [{"account_id": p["account_id"], "name": p["name"], "org_name": p["org_name"]} for p in main_people]},
                    "branches": [v.summary(b) for b in v.tree_order()],
                    "held": [{"account_id": str(h["account_id"]), "name": h["name"], "org_name": h["org_name"],
                              "lines": [{"id": None if str(l) == MAIN else str(l),
                                         "name": "Main" if str(l) == MAIN else v.branches.get(str(l), {}).get("name")} for l in h["lines"]]}
                             for h in v.held],
                    "can": v.can, "approvers": _approvers(c, v.f["room_id"])}

    @app.get("/api/branches/{branch_id}")
    def branch_detail(branch_id: str, uid: str = Depends(x.user)):
        with refusals(), db.tx(uid) as c:
            b, f = _branch_file(c, branch_id)
            v = FileView(c, f, True)
            return v.detail(v.branches[str(b["id"])])

    @app.get("/api/branches/{branch_id}/states")
    def branch_states(branch_id: str, all: int = 0, uid: str = Depends(x.user)):
        with refusals(), db.tx(uid) as c:
            b, f = _branch_file(c, branch_id)
            return {"states": _states(c, b, f, bool(all))}

    def _states(c, b: dict, f: dict, all: bool) -> list[dict]:
        """What each audience was served: every state (2.3), newest first, with its visits."""
        v = FileView(c, f, True)
        sts = _rows(c, f"""select id, branch_id, seq, status, base_version, layers, rendition_id, carry_report, parent_state_id,
                                 created_by, created_at, published_by, published_at, superseded_at
                          from branch_state where branch_id = %s {'' if all else "and status <> 'discarded'"} order by seq desc""", (b["id"],))
        v.names.update(_names(c, [s[k] for s in sts for k in ("created_by", "published_by")]))
        rids = [str(s["rendition_id"]) for s in sts if s["rendition_id"] and str(s["rendition_id"]) not in v.rends]
        if rids:
            v.rends.update({str(r["id"]): r for r in _rows(c, """select id, status, pages, base_version, verify_report, blob_key is not null as cached
                                                               from rendition where id = any(%s::uuid[])""", (rids,))})
        visits: dict = {}
        for r in _rows(c, """select vs.branch_state_id, vs.account_id, a.name, o.name as org_name, count(*) as visits, max(vs.started_at) as last_at
                             from view_session vs join account a on a.id = vs.account_id left join org o on o.id = a.org_id
                             where vs.branch_state_id = any(%s::uuid[]) group by 1, 2, 3, 4 order by 3""", ([str(s["id"]) for s in sts],)):
            visits.setdefault(str(r["branch_state_id"]), []).append(
                {"account_id": str(r["account_id"]), "name": r["name"], "org_name": r["org_name"], "visits": r["visits"], "last_at": _iso(r["last_at"])})
        fl = v.flags(str(b["id"]))
        out = []
        for s in sts:
            d = v.state(s, fl, with_layers=True)
            d["visits"] = visits.get(str(s["id"]), [])
            out.append(d)
        return out

    @app.get("/api/branch-states/{state_id}")
    def state_get(state_id: str, uid: str = Depends(x.user)):
        with refusals(), db.tx(uid) as c:
            s, f = _state_file(c, state_id)
            return _state_now(c, f, str(s["id"]))

    def _state_now(c, f: dict, sid: str) -> dict:
        v = FileView(c, f, True)
        s = _row(c, """select id, branch_id, seq, status, base_version, layers, rendition_id, carry_report, parent_state_id,
                              created_by, created_at, published_by, published_at, superseded_at from branch_state where id = %s""", (sid,))
        v.names.update(_names(c, [s["created_by"], s["published_by"]]))
        if s["rendition_id"] and str(s["rendition_id"]) not in v.rends:
            v.rends.update({str(r["id"]): r for r in _rows(c, """select id, status, pages, base_version, verify_report, blob_key is not null as cached
                                                               from rendition where id = %s""", (s["rendition_id"],))})
        return v.state(s, with_layers=True)

    @app.get("/api/branch-states/{state_id}/marks")
    def state_marks(state_id: str, uid: str = Depends(x.user)):
        with refusals(), db.tx(uid) as c:
            s, f = _state_file(c, state_id)
            st = _row(c, "select layers, base_version from branch_state where id = %s", (s["id"],))
            base = _Base(x, c, str(f["id"]), st["base_version"])
            placed = placed_marks(c, base, list(st["layers"]), st["base_version"])
            made = {str(r["layer_id"]): r for r in _rows(c, """select distinct on (layer_id) layer_id, id, by_id, at from branch_entry
                                                             where layer_id = any(%s::uuid[]) and kind in ('layer_added', 'edit_added')
                                                             order by layer_id, seq""", ([str(l) for l in st["layers"]],))}
            names = _names(c, [r["by_id"] for r in made.values()])
            see = bool(_val(c, "select can_in_room('files.see_through', %s) as ok", (f["room_id"],)))
            out = []
            for p in placed:
                e = made.get(p["layer_id"])
                words = None
                if see and p["status"] == "placed" and p["boxes"]:
                    words = " ".join(w for w in (words_under(base, pg, p["boxes"]) for pg in sorted({b[0] for b in p["boxes"]})) if w) or None
                out.append({k: p[k] for k in ("layer_id", "mark_id", "status", "boxes", "was")} |
                           {"entry_id": str(e["id"]) if e else None, "by": _person(names, e["by_id"]) if e else None,
                            "at": _iso(e["at"]) if e else None, "words": words, "reason": p["mark"].get("reason")})
            shown = sum(1 for m in out if m["words"])
            if shown:                                          # the words under redactions went out: one audit line
                c.execute("select branch_see_through(%s, null, %s)", (s["id"], shown))
            return {"state_id": str(s["id"]), "base_version": st["base_version"], "resolved": True, "marks": out}

    @app.get("/api/files/{file_id}/see-through")
    def file_see_through(file_id: str, uid: str = Depends(x.user)):
        """See through on main: each redaction applied to main (redaction_box) since main's last upload, with the
        words it covered (read from the version it was made from), who applied it and when. files.see_through only."""
        with refusals(), db.tx(uid) as c:
            f = _file(c, file_id)
            _need(c, f["room_id"], "files.see_through")
            since = _val(c, """select coalesce(max(version), 0) as v from file_version
                               where file_id = %s and version <= %s and source not in ('redaction')""", (f["id"], f["version"]))
            boxes = _rows(c, """select r.id, r.version, r.page, r.x, r.y, r.w, r.h, r.reason, r.applied_by, r.applied_at
                                from redaction_box r where r.file_id = %s and r.version > %s and r.version <= %s
                                order by r.version, r.id""", (f["id"], since, f["version"]))
            names = _names(c, [b["applied_by"] for b in boxes])
            bases: dict = {}
            out = []
            for b in boxes:
                box = [b["page"], float(b["x"]), float(b["y"]), float(b["w"]), float(b["h"])]
                src = bases.get(b["version"] - 1)
                if src is None and b["version"] > 1:
                    src = bases[b["version"] - 1] = _Base(x, c, str(f["id"]), b["version"] - 1)
                words = words_under(src, b["page"], [box]) if src is not None else ""
                out.append({"id": str(b["id"]), "status": "placed", "boxes": [box], "words": words or None, "reason": b["reason"],
                            "version": b["version"], "by": _person(names, b["applied_by"]), "at": _iso(b["applied_at"])})
            if out:
                c.execute("select file_see_through(%s, %s)", (f["id"], sum(1 for m in out if m["words"])))
            return {"file_id": str(f["id"]), "version": f["version"], "marks": out}

    @app.post("/api/files/{file_id}/versions/{version}/restore")
    def version_restore(file_id: str, version: int, body: NoteIn | None = None, uid: str = Depends(x.user)):
        """Main's version history: version `version` becomes current again as a new version. Nothing is
        deleted; copies already given out stay as they were. files.upload."""
        with refusals(), db.tx(uid) as c:
            f = _file(c, file_id)
            _need(c, f["room_id"], "files.upload")
            n = _val(c, "select file_restore_version(%s, %s, %s) as v", (f["id"], version, body.note if body else None))
        return {"version": n, "restored_from": version}

    @app.post("/api/branch-states/{state_id}/see-through")
    def see_through(state_id: str, body: PageIn, uid: str = Depends(x.user)):
        with refusals(), db.tx(uid) as c:
            s, f = _state_file(c, state_id)
            _need(c, f["room_id"], "files.see_through")
            st = _row(c, "select layers, base_version from branch_state where id = %s", (s["id"],))
            base = _Base(x, c, str(f["id"]), st["base_version"])
            page = _page(body.page, base.pages)
            out = []
            for p in placed_marks(c, base, list(st["layers"]), st["base_version"], only_page=page):
                boxes = [b for b in p["boxes"] if b[0] == page]
                if p["status"] != "placed" or not boxes:
                    continue
                out.append({"layer_id": p["layer_id"], "mark_id": p["mark_id"], "boxes": boxes,
                            "words": words_under(base, page, boxes) or None, "reason": p["mark"].get("reason")})
            if out:                                            # a look that showed nothing is not a look through
                c.execute("select branch_see_through(%s, %s, %s)", (s["id"], page, len(out)))
            return {"state_id": str(s["id"]), "page": page, "base_version": st["base_version"], "marks": out}

    @app.get("/api/files/{file_id}/lines")
    def file_lines(file_id: str, uid: str = Depends(x.user)):
        with refusals(), db.tx(uid) as c:
            v = view(c, file_id, True)
            people, firms = [], {}
            org_entry = {str(e["org_id"]): e for e in v.entries if e["org_id"]}
            for r in v.lines:
                if not r["sees"]:
                    continue
                bid = str(r["branch_id"]) if r["branch_id"] else None
                via = {1: "person", 2: "firm", 3: "group"}.get(r["level"])
                fe = org_entry.get(str(r["org_id"]))
                firm_line = (str(fe["branch_id"]) if fe and fe["branch_id"] else None) if fe else None
                serving = "held" if r["held"] else "main" if bid is None else "branch" if r["served"] else "preparing"
                people.append({"account_id": str(r["account_id"]), "name": r["name"], "email": r["email"],
                               "org_id": str(r["org_id"]) if r["org_id"] else None, "org_name": r["org_name"],
                               "line": {"id": bid, "name": v.branches[bid]["name"] if bid else "Main"},
                               "via": via, "set_apart": bool(via == "person" and fe is not None and firm_line != bid),
                               "held": bool(r["held"]), "serving": serving})
                if r["org_id"]:
                    fm = firms.setdefault(str(r["org_id"]), {"org_id": str(r["org_id"]), "name": r["org_name"], "lines": set(), "people": 0})
                    fm["lines"].add(bid)
                    fm["people"] += 1
            out_firms = []
            for k, fm in firms.items():
                fe = org_entry.get(k)
                if fe:
                    lid = str(fe["branch_id"]) if fe["branch_id"] else None
                elif len(fm["lines"]) == 1:
                    lid = next(iter(fm["lines"]))
                else:
                    lid = None
                out_firms.append({"org_id": k, "name": fm["name"], "line": {"id": lid, "name": v.branches[lid]["name"] if lid else "Main"},
                                  "mixed": len(fm["lines"]) > 1, "people": fm["people"]})
            return {"file_id": str(v.f["id"]), "version": v.f["version"], "people": people, "firms": out_firms,
                    "entries": [v.entry(e) for e in v.entries]}

    @app.get("/api/rooms/{room_id}/lines")
    def room_lines(room_id: str, by: str = "firm", folder: str | None = None, uid: str = Depends(x.user)):
        if by not in ("firm", "person"):
            raise _bad("by is firm or person")
        with refusals(), db.tx(uid) as c:
            _staff(c)
            rid = _id(room_id)
            _need(c, rid)
            files = _rows(c, """select id, name, folder_id, version from file where room_id = %s and status not in ('removed', 'blocked', 'checking')
                                and (%s::uuid is null or folder_id = %s::uuid) order by name""",
                          (rid, _id(folder) if folder else None, _id(folder) if folder else None))
            rows = _rows(c, "select * from branch_room_lines(%s)", (rid,))
            bnames = {str(b["id"]): b["name"] for b in _rows(c, "select b.id, b.name from branch b join file f on f.id = b.file_id where f.room_id = %s", (rid,))}
        cols: dict = {}
        per: dict = {}
        for r in rows:
            key = str(r["org_id"]) if by == "firm" and r["org_id"] else str(r["account_id"])
            name = r["org_name"] if by == "firm" and r["org_id"] else r["name"]
            col = cols.setdefault(key, {"id": key, "name": name, "people": set()})
            col["people"].add(str(r["account_id"]))
            bid = str(r["branch_id"]) if r["branch_id"] else None
            kind = ("none" if not r["sees"] else "held" if r["held"] else "main" if bid is None else "branch" if r["served"] else "preparing")
            per.setdefault((str(r["file_id"]), key), []).append(
                {"account_id": str(r["account_id"]), "name": r["name"], "kind": kind,
                 "line": ({"id": bid, "name": bnames.get(bid) if bid else "Main"} if kind != "none" else None)})
        order = ["held", "preparing", "branch", "main", "none"]
        labels = {"main": "Main", "none": "No access", "preparing": "Being prepared", "held": "Held"}
        out_rows = []
        for f in files:
            cells = []
            for key in cols:
                ps = per.get((str(f["id"]), key), [])
                kinds = {p["kind"] for p in ps}
                lines = {(p["kind"], (p["line"] or {}).get("id")) for p in ps if p["kind"] != "none"}
                if not ps or kinds == {"none"}:
                    kind, bid = "none", None
                else:
                    from collections import Counter
                    common = Counter((p["kind"], (p["line"] or {}).get("id")) for p in ps if p["kind"] != "none").most_common()
                    common.sort(key=lambda kv: (-kv[1], order.index(kv[0][0])))
                    kind, bid = common[0][0]
                    if "held" in kinds:
                        kind, bid = "held", None
                cells.append({"kind": kind, "label": bnames.get(bid) if kind == "branch" else labels[kind],
                              "branch_id": bid if kind == "branch" else None,
                              "extra": max(0, len(lines) - 1) if by == "firm" else 0, "people": ps})
            out_rows.append({"file_id": str(f["id"]), "name": f["name"], "folder_id": str(f["folder_id"]), "version": f["version"], "cells": cells})
        return {"room_id": room_id, "by": by,
                "columns": [{"id": k, "name": col["name"], "people": len(col["people"])} for k, col in cols.items()],
                "rows": out_rows}

    @app.get("/api/rooms/{room_id}/lines.xlsx")
    def room_lines_xlsx(room_id: str, by: str = "firm", folder: str | None = None, uid: str = Depends(x.user)):
        """Who sees what as a spreadsheet: one row per file, one column per firm (or person), each cell the line
        they see it on (Main, a branch's name, Being prepared, Held, No access), with how many other lines a
        firm's people are on."""
        from . import xlsxout
        g = room_lines(room_id, by, folder, uid)
        with refusals(), db.tx(uid) as c:
            room = _row(c, "select name from room where id = %s", (_id(room_id),))
            folders = {str(r["id"]): r["name"] for r in _rows(c, "select id, name from folder where room_id = %s", (_id(room_id),))}
        head = ["File", "Folder", "Version"] + [col["name"] for col in g["columns"]]

        def cell(cl):
            extra = f" (+{cl['extra']} more)" if cl.get("extra") else ""
            return f"{cl['label']}{extra}"
        rows = [[r["name"], folders.get(r["folder_id"], ""), r["version"]] + [cell(cl) for cl in r["cells"]] for r in g["rows"]]
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        data = xlsxout.workbook("Who sees what", head, rows, [36, 20, 8] + [22] * len(g["columns"]),
                                f"{room['name'] if room else 'Room'}: who sees what, by {by}, {stamp}")
        fname = re.sub(r"[^A-Za-z0-9 ._()-]", "_", f"{room['name'] if room else 'Room'} who sees what {stamp}.xlsx")[:150]
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{fname}"'})

    # ------------------------------------------------------------------------- changing
    @app.post("/api/files/{file_id}/branches", status_code=201)
    def branch_new(file_id: str, body: CreateIn, uid: str = Depends(x.user)):
        with refusals(), db.tx(uid) as c:
            f = _file(c, file_id)
            _need(c, f["room_id"], "branches.manage")
            name = (body.name or "").strip()
            if not name:
                names = [n for n in (_who_name(c, w) for w in body.audience) if n]
                name = ", ".join(names)[:120].strip()
            if not name:
                raise _bad("Name the branch, or choose who it is for")
            parent = _id(body.starts_from) if body.starts_from else None
            bid = str(_val(c, "select branch_create(%s, %s, %s, %s, %s, %s) as b",
                           (str(f["id"]), name, parent, body.reason, body.follow, _id(body.ask) if body.ask else None)))
            for w in body.audience:
                _put_line(c, str(f["id"]), w, bid)
            draft = None
            if body.layer is not None and body.layer.marks:
                v = FileView(c, f)
                _new_layer(x, c, v, bid, body.layer)
                if body.layer.draft:
                    draft = _redraft(c, FileView(c, f), bid)
            v = FileView(c, f, True)
            st = next((s for s in v.states if str(s["id"]) == draft), None) if draft else None
            return {"branch": v.summary(v.branches[bid]), "draft": v.state(st) if st else None}

    @app.patch("/api/branches/{branch_id}")
    def branch_rename(branch_id: str, body: RenameIn, uid: str = Depends(x.user)):
        with refusals(), db.tx(uid) as c:
            b, f = _branch_file(c, branch_id)
            _need(c, f["room_id"], "branches.manage")
            c.execute("select branch_rename(%s, %s)", (b["id"], body.name.strip()))
            v = FileView(c, f, True)
            return v.summary(v.branches[str(b["id"])])

    @app.put("/api/files/{file_id}/lines")
    def lines_put(file_id: str, body: LineIn, uid: str = Depends(x.user)):
        with refusals(), db.tx(uid) as c:
            f = _file(c, file_id)
            _need(c, f["room_id"], "branches.manage")
            _put_line(c, str(f["id"]), body, body.line, body.clear)
        return file_lines(file_id, uid)

    @app.delete("/api/audience/{entry_id}")
    def audience_remove(entry_id: str, uid: str = Depends(x.user)):
        with refusals(), db.tx(uid) as c:
            _staff(c)
            e = _row(c, "select id, file_id from branch_audience where id = %s and removed_at is null", (_id(entry_id),))
            if e is None:
                raise Refused(404, "Not found", "not_found")
            f = _file(c, str(e["file_id"]))
            _need(c, f["room_id"], "branches.manage")
            c.execute("select branch_audience_remove(%s)", (e["id"],))
            return {"ok": True}

    @app.post("/api/branches/{branch_id}/layers", status_code=201)
    def layer_new(branch_id: str, body: LayerIn, uid: str = Depends(x.user)):
        with refusals(), db.tx(uid) as c:
            b, f = _branch_file(c, branch_id)
            _need(c, f["room_id"], "branches.manage")
            v = FileView(c, f)
            bid = str(b["id"])
            lid = _new_layer(x, c, v, bid, body)
            draft = _redraft(c, FileView(c, f), bid) if body.draft else None
            v = FileView(c, f, True)
            o = next(o for o in v.own if str(o["layer_id"]) == lid)
            st = next((s for s in v.states if str(s["id"]) == draft), None)
            return {"layer": v.layer(o, None, True), "draft": v.state(st) if st else None}

    @app.post("/api/branches/{branch_id}/update", status_code=201)
    def branch_update(branch_id: str, body: UpdateIn | None = None, uid: str = Depends(x.user)):
        with refusals(), db.tx(uid) as c:
            b, f = _branch_file(c, branch_id)
            _need(c, f["room_id"], "branches.manage")
            v = FileView(c, f)
            bid = str(b["id"])
            target = (body.base_version if body and body.base_version else None) or f["version"]
            br = v.branches[bid]
            if br["parent_id"]:
                pl = v.live.get(str(br["parent_id"]))
                pname = v.branches[str(br["parent_id"])]["name"]
                if pl is None or pl["base_version"] != target:
                    raise Refused(409, f"Update {pname} first; children update after their parent", "parent")
                sid = str(_val(c, "select branch_draft(%s, null) as s", (bid,)))
            else:
                sid = str(_val(c, "select branch_draft(%s, %s) as s", (bid, target)))
        with refusals(), db.tx(uid) as c:
            return _state_now(c, f, sid)

    @app.post("/api/branch-states/{state_id}/resolve", status_code=201)
    def state_resolve(state_id: str, body: ResolveIn, uid: str = Depends(x.user)):
        with refusals(), db.tx(uid) as c:
            s, f = _state_file(c, state_id)
            _need(c, f["room_id"], "branches.manage")
            if s["status"] not in OPEN:
                raise Refused(409, "Only a draft's marks can be placed again", "state")
            v = FileView(c, f)
            bid = str(s["branch_id"])
            own = {str(o["layer_id"]): o for o in v.own_of(bid)}
            wanted: dict = {}
            for m in body.marks:
                if not isinstance(m, dict) or "layer_id" not in m or "mark_id" not in m:
                    raise _bad("Each is {layer_id, mark_id, place | drop}")
                lid = _id(m["layer_id"])
                if lid not in own:
                    lay = v.layers.get(lid)
                    if lay and lay["branch_id"] and str(lay["branch_id"]) in v.branches:
                        raise Refused(409, f"Update {v.branches[str(lay['branch_id'])]['name']} first", "parent")
                    raise Refused(404, "Not found", "not_found")
                if not m.get("drop") and not isinstance(m.get("place"), dict):
                    raise _bad("Each is {layer_id, mark_id, place | drop}")
                wanted.setdefault(lid, {})[str(m["mark_id"])] = m
            base = _Base(x, c, str(f["id"]), s["base_version"])
            for lid, by_mark in wanted.items():
                lay = v.layers[lid]
                marks = (lay["payload"] or {}).get("marks", [])
                known = {str(m.get("id")) for m in marks}
                if set(by_mark) - known:
                    raise Refused(404, "Not found", "not_found")
                new: list[dict] = []
                for m in marks:
                    w = by_mark.get(str(m.get("id")))
                    if w and w.get("drop"):
                        continue
                    if w:
                        new += make_marks(base, [{**w["place"], "reason": m.get("reason")}], m.get("reason"))
                        continue
                    keep = {"id": str(m.get("id")), "anchor": m.get("anchor"), "reason": m.get("reason")}
                    if m.get("boxes") and lay["base_version"] == s["base_version"]:
                        keep["boxes"] = m["boxes"]
                    new.append(keep)
                c.execute("select branch_layer_switch(%s, %s, false)", (bid, lid))
                if new:
                    payload = {"v": 1, "marks": new}
                    c.execute("select branch_layer_create(%s, %s, %s, %s, %s, %s)",
                              (bid, json.dumps(payload), layer_hash("redaction_set", payload), own[lid]["name"], own[lid]["reason"],
                               s["base_version"]))
            b = v.branches[bid]
            sid = str(_val(c, "select branch_draft(%s, %s) as s", (bid, None if b["parent_id"] else s["base_version"])))
        with refusals(), db.tx(uid) as c:
            return _state_now(c, f, sid)

    @app.post("/api/branches/{branch_id}/draft", status_code=201)
    def branch_draft_new(branch_id: str, uid: str = Depends(x.user)):
        with refusals(), db.tx(uid) as c:
            b, f = _branch_file(c, branch_id)
            _need(c, f["room_id"], "branches.manage")
            sid = _redraft(c, FileView(c, f), str(b["id"]))
        with refusals(), db.tx(uid) as c:
            return _state_now(c, f, sid)

    @app.post("/api/branch-states/{state_id}/publish")
    def state_publish(state_id: str, uid: str = Depends(x.user)):
        with refusals(), db.tx(uid) as c:
            s, f = _state_file(c, state_id)
            _need(c, f["room_id"], "branches.manage")
            c.execute("select branch_publish(%s)", (s["id"],))
        with refusals(), db.tx(uid) as c:
            return _state_now(c, f, str(s["id"]))

    @app.post("/api/branch-states/{state_id}/discard")
    def state_discard(state_id: str, uid: str = Depends(x.user)):
        with refusals(), db.tx(uid) as c:
            s, f = _state_file(c, state_id)
            _need(c, f["room_id"], "branches.manage")
            c.execute("select branch_state_discard(%s)", (s["id"],))
            return {"ok": True}

    def _opened(uid: str, f: dict, bid: str, r: dict, entry: dict | None = None):
        """The answer of View as and of a history preview, once branch_view_as gave a visit."""
        if r["session_id"] is None:
            return JSONResponse({"status": "preparing", "session_id": None}, status_code=202)
        with refusals(), db.tx(uid) as c:
            v = FileView(c, f, True)
            st = _row(c, "select id, seq, status, published_at from branch_state where id = %s", (r["state_id"],)) if r["state_id"] else None
            rn = _row(c, "select pages, base_version from rendition where id = %s", (r["rendition_id"],))
            people = v.people_on(bid)
            firms = ", ".join(fm["name"] for fm in v.firms(people))
            label = _audience_label(v, bid)
            parts = [f"On v{rn['base_version']}"]
            if firms and firms != label:
                parts.append(firms)
            if people:
                parts.append(f"{len(people)} {'person' if len(people) == 1 else 'people'}")
            out = {"session_id": str(r["session_id"]), "copy_id": str(r["copy_id"]), "code": r["code"], "copy_status": r["copy_status"],
                   "pages_done": r["pages_done"], "reused": r["reused"], "rendition_id": str(r["rendition_id"]),
                   "version": rn["base_version"], "pages": rn["pages"],
                   "branch": {"id": bid, "name": v.branches[bid]["name"]},
                   "state": ({"id": str(st["id"]), "seq": st["seq"], "label": f"State {st['seq']}", "status": st["status"],
                              "published_at": _iso(st["published_at"])} if st else None),
                   "audience_label": label, "detail": " · ".join(parts)}
            if entry is not None:
                out["entry"] = {"id": str(entry["id"]), "seq": entry["seq"], "name": entry["name"]}
            return out

    @app.post("/api/files/{file_id}/view-as")
    def view_as(file_id: str, body: ViewAsIn, request: Request, uid: str = Depends(x.user)):
        if body.entry_id:
            with refusals(), db.tx(uid) as c:
                e = _row(c, "select branch_id, file_id from branch_entry where id = %s", (_id(body.entry_id),))
                if e is None or str(e["branch_id"]) != _id(body.branch_id) or str(e["file_id"]) != _id(file_id):
                    raise Refused(404, "Not found", "not_found")
            return _preview(body.entry_id, request, uid)
        with refusals(), db.tx(uid) as c:
            f = _file(c, file_id)
            r = _row(c, "select * from branch_view_as(%s, %s, %s, %s, %s)",
                     (str(f["id"]), _id(body.branch_id), _id(body.state_id) if body.state_id else None, x.ip(request),
                      (request.headers.get("user-agent") or "")[:500]))
        return _opened(uid, f, _id(body.branch_id), r)

    # ------------------------------------------------------------------------- version history (section 5)
    def _entry_file(c, entry_id: str) -> tuple[dict, dict, dict]:
        _staff(c)
        e = _row(c, f"select {ENTRY_COLS} from branch_entry e where e.id = %s", (_id(entry_id),))
        if e is None:
            raise Refused(404, "Not found", "not_found")
        f = _file(c, str(e["file_id"]))
        b = _row(c, "select * from branch where id = %s", (e["branch_id"],))
        return e, b, f

    @app.get("/api/branches/{branch_id}/history")
    def branch_history(branch_id: str, named: int = 0, before: int | None = None, limit: int = 100, uid: str = Depends(x.user)):
        limit = max(1, min(int(limit), 500))
        with refusals(), db.tx(uid) as c:
            b0, f = _branch_file(c, branch_id)
            b = _row(c, "select * from branch where id = %s", (b0["id"],))
            manage = bool(_val(c, "select can_in_room('branches.manage', %s) as ok", (f["room_id"],)))
            rows = _rows(c, f"""select {ENTRY_COLS} from branch_entry e where e.branch_id = %s
                                and (%s::int is null or e.seq < %s::int) and (not %s or e.name is not null)
                                order by e.seq desc limit %s""", (b["id"], before, before, bool(named), limit + 1))
            h = History(c, b, manage)
            entries = h.load(rows[:limit])
            v = FileView(c, f, True)
            d = v.open.get(str(b["id"]))
            draft = {"id": str(d["id"]), "status": "draft" if d["status"] == "needs_approval" else d["status"],
                     "build": v.build_of(d)[0]} if d else None
            return {"branch": {"id": str(b["id"]), "name": b["name"]}, "entries": entries, "more": len(rows) > limit, "draft": draft,
                    "states": _states(c, b, f, False)}     # what each audience was served (2.3), for the visits under each

    @app.get("/api/branches/{branch_id}/timeline")
    def branch_timeline(branch_id: str, named: int = 0, before: int | None = None, limit: int = 200, uid: str = Depends(x.user)):
        """The history in the shape of the branch panel's list (Package J), newest first."""
        limit = max(1, min(int(limit), 500))
        with refusals(), db.tx(uid) as c:
            b0, f = _branch_file(c, branch_id)
            b = _row(c, "select * from branch where id = %s", (b0["id"],))
            manage = bool(_val(c, "select can_in_room('branches.manage', %s) as ok", (f["room_id"],)))
            rows = _rows(c, f"""select {ENTRY_COLS} from branch_entry e where e.branch_id = %s and e.kind <> 'looked_through'
                                and (%s::int is null or e.seq < %s::int) and (not %s or e.name is not null)
                                order by e.seq desc limit %s""", (b["id"], before, before, bool(named), limit + 1))
            return {"branch": {"id": str(b["id"]), "name": b["name"]}, "entries": Timeline(c, b, manage).entries(rows[:limit]),
                    "more": len(rows) > limit}

    @app.get("/api/branches/{branch_id}/changes")
    def branch_changes(branch_id: str, entry: str | None = None, uid: str = Depends(x.user)):
        """Show changes: every redaction of the branch as it was right after `entry` (default: now), grouped by
        the person who made it, each person with a tone (an index for the colour) and where their marks are."""
        with refusals(), db.tx(uid) as c:
            b, f = _branch_file(c, branch_id)
            if entry:
                e = _row(c, f"select {ENTRY_COLS} from branch_entry e where e.id = %s and e.branch_id = %s", (_id(entry), b["id"]))
            else:
                e = _row(c, f"select {ENTRY_COLS} from branch_entry e where e.branch_id = %s order by e.seq desc limit 1", (b["id"],))
            if e is None:
                if entry:
                    raise Refused(404, "Not found", "not_found")
                return {"entry_id": None, "base_version": None, "people": []}
            layers = [str(l) for l in (e["inherited"] or [])] + [str(l) for l in (e["own_layers"] or [])]
            made = {str(r["layer_id"]): r for r in _rows(c, """select distinct on (layer_id) layer_id, by_id, at from branch_entry
                                                             where layer_id = any(%s::uuid[]) and kind in ('layer_added', 'edit_added')
                                                             order by layer_id, seq""", (layers,))}
            base = _Base(x, c, str(f["id"]), e["base_version"])
            people: dict = {}
            for p in placed_marks(c, base, layers, e["base_version"]):
                if p["status"] != "placed" or not p["boxes"]:
                    continue
                m = made.get(p["layer_id"])
                key = str(m["by_id"]) if m and m["by_id"] else None
                g = people.setdefault(key, {"by_id": key, "boxes": [], "at": None})
                g["boxes"] += p["boxes"]
                if m and (g["at"] is None or m["at"] > g["at"]):
                    g["at"] = m["at"]
            names = _names(c, [k for k in people if k])
            out = [{"by": _person(names, k) or {"id": None, "name": "Surge"}, "tone": i, "boxes": g["boxes"], "last_at": _iso(g["at"])}
                   for i, (k, g) in enumerate(people.items())]
            return {"entry_id": str(e["id"]), "base_version": e["base_version"], "people": out}

    def _history_answer(c, f: dict, b: dict, eid: str) -> dict:
        manage = bool(_val(c, "select can_in_room('branches.manage', %s) as ok", (f["room_id"],)))
        b = _row(c, "select * from branch where id = %s", (b["id"],))
        h = History(c, b, manage)
        return h.load(_rows(c, f"select {ENTRY_COLS} from branch_entry e where e.id = %s", (eid,)))[0]

    def _history_change(entry_id: str, uid: str, fn: str):
        with refusals(), db.tx(uid) as c:
            e, b, f = _entry_file(c, entry_id)
            _need(c, f["room_id"], "branches.manage")
            new = str(_val(c, f"select {fn}(%s) as e", (e["id"],)))
            bid = str(b["id"])
            v = FileView(c, f)
            if fn == "branch_restore" and not b["parent_id"]:
                sid = str(_val(c, "select branch_draft(%s, %s) as s", (bid, e["base_version"])))
            else:
                sid = _redraft(c, v, bid)
            v = FileView(c, f, True)
            st = next((s for s in v.states if str(s["id"]) == sid), None)
            return {"entry": _history_answer(c, f, b, new), "branch": v.summary(v.branches[bid]),
                    "draft": v.state(st) if st else None}

    @app.post("/api/branch-entries/{entry_id}/restore")
    @app.post("/api/branch-history/{entry_id}/restore")
    def history_restore(entry_id: str, uid: str = Depends(x.user)):
        return _history_change(entry_id, uid, "branch_restore")

    @app.post("/api/branch-entries/{entry_id}/undo")
    @app.post("/api/branch-history/{entry_id}/undo")
    def history_undo(entry_id: str, uid: str = Depends(x.user)):
        return _history_change(entry_id, uid, "branch_undo")

    @app.put("/api/branch-entries/{entry_id}/name")
    @app.put("/api/branch-history/{entry_id}/name")
    def history_name(entry_id: str, body: NameIn, uid: str = Depends(x.user)):
        with refusals(), db.tx(uid) as c:
            e, b, f = _entry_file(c, entry_id)
            _need(c, f["room_id"], "branches.manage")
            c.execute("select branch_entry_name(%s, %s)", (e["id"], body.name))
            return _history_answer(c, f, b, str(e["id"]))

    @app.post("/api/branch-entries/{entry_id}/view")
    @app.post("/api/branch-history/{entry_id}/view")
    def history_view(entry_id: str, request: Request, uid: str = Depends(x.user)):
        return _preview(entry_id, request, uid)

    def _preview(entry_id: str, request: Request, uid: str):
        with refusals(), db.tx(uid) as c:
            e, b, f = _entry_file(c, entry_id)
            layers = [str(l) for l in (e["inherited"] or [])] + [str(l) for l in (e["own_layers"] or [])]
            rid = ensure_rendition(c, str(f["id"]), e["base_version"], layers)
            if rid is None:
                raise Refused(409, "Earlier versions cannot be shown here yet", "unavailable")
            r = _row(c, "select * from branch_view_as(%s, %s, null, %s, %s, %s)",
                     (str(f["id"]), str(b["id"]), x.ip(request), (request.headers.get("user-agent") or "")[:500], rid))
        return _opened(uid, f, str(b["id"]), r, e)

    def _branch_change(branch_id: str, uid: str, perm: str, sql: str, args: tuple, out: str = "summary"):
        with refusals(), db.tx(uid) as c:
            b, f = _branch_file(c, branch_id)
            _need(c, f["room_id"], perm)
            c.execute(sql, (b["id"], *args))
            v = FileView(c, f, True)
            br = v.branches[str(b["id"])]
            return v.follow(br) if out == "follow" else v.summary(br)

    @app.put("/api/branches/{branch_id}/follow")
    def follow_set(branch_id: str, body: FollowIn, uid: str = Depends(x.user)):
        return _branch_change(branch_id, uid, "branches.manage", "select branch_follow(%s, %s, %s)",
                              (body.on, _id(body.ask) if body.ask and body.on else None), "follow")

    @app.post("/api/branches/{branch_id}/follow/approve")
    def follow_approve(branch_id: str, uid: str = Depends(x.user)):
        return _branch_change(branch_id, uid, "branches.approve", "select branch_follow_approve(%s)", (), "follow")

    @app.post("/api/branches/{branch_id}/follow/decline")
    def follow_decline(branch_id: str, uid: str = Depends(x.user)):
        return _branch_change(branch_id, uid, "branches.approve", "select branch_follow_decline(%s)", (), "follow")

    @app.put("/api/branches/{branch_id}/freeze")
    def freeze(branch_id: str, body: OnIn, uid: str = Depends(x.user)):
        return _branch_change(branch_id, uid, "branches.manage", "select branch_freeze(%s, %s)", (body.on,))

    @app.put("/api/branches/{branch_id}/end")
    def end(branch_id: str, body: EndIn, uid: str = Depends(x.user)):
        at = body.at
        if at is not None and at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        return _branch_change(branch_id, uid, "branches.manage", "select branch_set_end(%s, %s)", (at,))

    @app.delete("/api/branches/{branch_id}")
    def remove(branch_id: str, purge: int = 0, uid: str = Depends(x.user)):
        if not purge:
            return _branch_change(branch_id, uid, "branches.manage", "select branch_remove(%s)", ())
        with refusals(), db.tx(uid) as c:
            b, f = _branch_file(c, branch_id)
            c.execute("select branch_purge(%s)", (b["id"],))
            return {"ok": True}

    @app.put("/api/rooms/{room_id}/branch-edits")
    def room_edits(room_id: str, body: OnIn, uid: str = Depends(x.user)):
        with refusals(), db.tx(uid) as c:
            _staff(c)
            rid = _id(room_id)
            _need(c, rid, "rooms.settings")
            r = _row(c, "update room set branch_edits = %s where id = %s returning branch_edits", (body.on, rid))
            if r is None:
                raise Refused(403, PERM_MSG["rooms.settings"], "forbidden")
            c.execute("select log('room.branch_edits', %s, %s)", (rid, json.dumps({"on": body.on})))
            return {"on": r["branch_edits"]}
