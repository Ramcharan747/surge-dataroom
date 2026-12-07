"""The data room API.

Every request runs as the signed-in person inside one database transaction; what they can
see or change is decided by the database's own rules (db/migrations), not by this file.
This file's job is to translate HTTP into those calls, run the file checks, and serve pages.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import mimetypes
import io
import ipaddress
import json
import re
import secrets
import tempfile
import threading
import time
import uuid
import zlib
from urllib.parse import quote
from datetime import datetime, timezone
from collections import OrderedDict
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import numpy as np
import pikepdf
import psycopg
from fastapi import Depends, FastAPI, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool
from PIL import Image
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from . import convert, copies, editing, gate, lines, orgicon, pipeline, redact, redline, requests_api, scanner_api, search as text_search, seams, settings_api, sheet_api, signin, suggest, textindex, warm
from .mailer import code_mail, invitation_mail, locked_mail, new_device_mail
from .config import Settings

# The web app manifest (frontend/public/manifest.webmanifest) is not in every system's MIME table.
mimetypes.add_type("application/manifest+json", ".webmanifest")
from .crypto import Master, decrypt_bytes, encrypt_bytes
from .db import Database
from . import derive, storage

COOKIE = "vdr_s"
MAX_JSON = 4 << 20                 # bytes in a JSON request body (guard); the largest real ones (5000 boxes or marks) are under 1 MB
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
LEVELS = {"upload", "view", "edit", "download_marked", "download_original"}     # edit is stored as view + can_edit (012)
SHARED_FOLDER = "shared"         # stands in for folders an outside person cannot see (see room())
# What a staff person is told when their role does not allow something (db/migrations/011_roles.sql).
PERM_MSG = {
    "rooms.create": "Your role cannot create rooms",
    "rooms.settings": "Your role cannot change room settings",
    "rooms.close": "Only an Admin can close or reopen a room",
    "files.upload": "Your role cannot upload, rename or move files",
    "files.create": "Your role cannot create new files",
    "files.publish": "Your role cannot publish or unpublish files",
    "files.delete": "Your role cannot delete files",
    "files.redact": "Your role cannot redact files",
    "files.edit": "Your role cannot edit files",
    "files.share": "Your role cannot change who a file is shared with",
    "branches.manage": "Your role cannot manage branches",
    "branches.approve": "Your role cannot approve branch changes",
    "files.see_through": "Your role cannot see through redactions",
    "people.invite": "Your role cannot invite people or manage groups",
    "people.access": "Your role cannot change who can see what",
    "questions.answer": "Your role cannot answer or assign questions",
    "requests.manage": "Your role cannot manage requests",
    "oversight.activity": "Your role cannot see activity or reading time",
    "oversight.trace": "Your role cannot trace a leak",
}
OWN_MESSAGES = ("Your role ", "Only an admin", "Only an Admin", "You cannot ")


def own_message(exc: Exception, fallback: str) -> str:
    """A database refusal's message, only when one of our functions raised it on purpose (RAISE in PL/pgSQL, whose
    message is written for people); Postgres' own messages (bad interval, out of range ...) are never echoed
    (security review L3, 23 Nov 2026)."""
    diag = getattr(exc, "diag", None)
    msg = (getattr(diag, "message_primary", None) or "").split("\n")[0].strip()
    ctx = getattr(diag, "context", None) or ""
    return msg if msg and " at RAISE" in ctx.split("\n")[0] else fallback


# Share links (db/migrations/019_share_links.sql). Every refusal says the same thing, so a link never
# tells anyone whether it existed, was used by someone else, ended or was turned off.
LINK_RE = re.compile(r"^[A-Za-z0-9_-]{32}$")
LINK_GONE = "This link is not available. Ask the person who sent it for a new one."
# Anyone can get an address at these, so a link "for anyone at" one of them is a public link.
FREE_MAIL = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "msn.com", "yahoo.com", "ymail.com", "icloud.com",
             "me.com", "mac.com", "aol.com", "proton.me", "protonmail.com", "pm.me", "gmx.com", "gmx.net", "gmx.de", "web.de", "mail.com",
             "zoho.com", "yandex.com", "yandex.ru", "qq.com", "163.com", "126.com", "hey.com", "fastmail.com", "tutanota.com", "rediffmail.com"}
DOMAIN_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*\.[a-z]{2,}$")


UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


class EmailIn(BaseModel):
    email: str


class VerifyIn(BaseModel):
    email: str
    code: str


class RoomIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: str = "deal"
    portal_deal_id: str | None = None


class BoxIn(BaseModel):
    page: int = Field(ge=1, le=5000)
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    w: float = Field(gt=0, le=1)
    h: float = Field(gt=0, le=1)


REASONS = {k for k, _, _ in suggest.KINDS} | {"manual", "find"}
HEX64 = r"^[0-9a-f]{64}$"


class RedactBoxIn(BoxIn):
    reason: str = Field("manual", pattern=r"^[a-z]{2,12}$")      # a suggestion kind, or manual / find
    th: str | None = Field(None, pattern=HEX64)                  # keyed hash of the text it covers (from Suggest)


class RedactIn(BaseModel):
    boxes: list[RedactBoxIn] = Field(min_length=1, max_length=5000)
    note: str | None = Field(None, max_length=300)
    version: int | None = Field(None, ge=1)                       # the version the boxes were drawn on; refused if it is no longer current
    open: bool = False                                            # also open the new version for the person (the viewer's next request), in the same round trip
    widths: list[int] = Field(default_factory=list, max_length=2)  # the widths the viewer draws pages at, so the redacted pages are drawn at them at once


class TermIn(BaseModel):
    term: str = Field(min_length=2, max_length=200)


class RejectOne(BaseModel):
    key: str = Field(pattern=HEX64)
    kind: str = Field(pattern=r"^[a-z]{2,12}$")
    page: int = Field(ge=1, le=5000)


class RejectIn(BaseModel):
    reject: list[RejectOne] = Field(default_factory=list, max_length=5000)
    restore: list[str] = Field(default_factory=list, max_length=5000)


class FindIn(BaseModel):
    text: str = Field(min_length=2, max_length=200)


class NameIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class GroupIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    days: int | None = Field(None, ge=1, le=730)     # none: the room's default, else the app default
    requires_terms: bool = True


class PermIn(BaseModel):
    level: str | None = None            # null: same as the folder above (or, on a person, as their firm); "none": no access
    ends_at: datetime | None = None     # this entry stops counting after this (the folder above decides again)
    # How far it reaches (029): true, the folder and every folder inside it; false, only the files directly
    # in it. Not sent: a new entry reaches down, an existing one keeps its reach. No access always reaches down.
    subfolders: bool | None = None


class AccessRequestIn(BaseModel):
    file_id: str | None = None
    folder_id: str | None = None
    want: str = "view"                  # "view": the whole folder (or a file they cannot see); "edit": Edit on a file they can view
    note: str | None = Field(None, max_length=1000)


class DecideIn(BaseModel):
    approve: str | None = None          # "view" or "edit": the level given
    decline: bool = False
    message: str | None = Field(None, max_length=1000)


class FolderIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    parent_id: str | None = None


class FolderPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    parent_id: str | None = None        # "" puts it at the top
    after_id: str | None = None         # place it after this folder of the same parent; "" puts it first
    downloads: bool | None = None       # sent as null: as the folder above


class AlertIn(BaseModel):
    room_id: str
    folder_id: str | None = None
    on_open: bool = False
    on_download: bool = False
    on_upload: bool = False


class StarIn(BaseModel):
    file_id: str | None = None
    folder_id: str | None = None
    on: bool = True


class UploadIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    bytes: int = Field(ge=0)
    note: str | None = Field(None, max_length=300)
    publish: bool = False            # staff: publish as soon as it is ready
    notify: bool = False             # staff: email people outside Surge as soon as it is ready
    notify_note: str | None = Field(None, max_length=2000)
    duplicate_of: str | None = Field(None, pattern=r"^[0-9a-f-]{36}$")   # kept although the same as this file (logged)
    mime: str | None = Field(None, max_length=200)   # the type the browser declared; checked against the content (scanpolicy.mime_ok)


class TwinIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    folder_id: str = Field(max_length=40)
    sha256: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")      # of the file as it will be sent; none if the browser could not


class TwinsIn(BaseModel):
    items: list[TwinIn] = Field(max_length=2000)


class WhenReadyIn(BaseModel):
    publish: bool = False
    notify: bool = False
    notify_note: str | None = Field(None, max_length=2000)


class NotifyIn(BaseModel):
    note: str | None = Field(None, max_length=2000)


class ShareEmailIn(BaseModel):
    email: str
    name: str | None = Field(None, max_length=120)
    message: str | None = Field(None, max_length=2000)
    level: str = "view"
    ends_at: datetime | None = None
    scope: str = "file"                 # from a file: "file" this file only; "folder_only" the files in its folder; "folder" everything in its folder
    subfolders: bool = True             # from a folder: false gives only the files directly in it (029)


class MePatch(BaseModel):
    time_zone: str | None = Field(None, max_length=64)
    suggest_redactions: bool | None = None      # staff only: run redaction suggestions when Redact opens


class MemberIn(BaseModel):
    email: str
    name: str | None = None


class MemberPatch(BaseModel):
    status: str | None = None
    extend_days: int | None = Field(None, ge=1, le=730)


class SeenIn(BaseModel):
    seconds: int = Field(ge=1, le=60)


class ThreadIn(BaseModel):
    body: str = Field(min_length=1, max_length=10000)
    file_id: str | None = None
    page_no: int | None = Field(None, ge=1, le=100000)        # a page number; a huge one was a 500 from the database
    visibility: str = "internal"            # staff choose; outside people always post to their own firm
    vis_org_id: str | None = None
    vis_group_id: str | None = None


class FilePatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    folder_id: str | None = None


class BodyIn(BaseModel):
    body: str = Field(min_length=1, max_length=10000)


class OpenIn(BaseModel):
    version: int | None = Field(default=None, ge=1, le=100000)   # an earlier main version (staff, Version history)


class CompareIn(BaseModel):
    old: int = Field(ge=1, le=100000)       # the earlier version
    new: int = Field(ge=1, le=100000)       # the later one


class AssignIn(BaseModel):
    account_id: str | None = None            # None takes the owner off


FILE_LEVELS = {"view", "edit", "download_marked", "download_original"}     # upload is a folder idea


class ShareEntryIn(BaseModel):
    level: str | None = None            # null with hidden = true hides the file from them
    hidden: bool = False
    ends_at: datetime | None = None


class LinkIn(BaseModel):
    file_id: str | None = None
    folder_id: str | None = None
    audience: str = "one"               # "one": the first person through it claims it; "domain": anyone with an email at domain
    domain: str | None = Field(None, max_length=200)
    level: str = "view"                 # "view" or "edit"; downloads follow the folder and file as for anyone
    ends_at: datetime | None = None
    subfolders: bool = True             # a folder link: false gives only the files directly in it (029)


class LinkPatch(BaseModel):
    off: bool | None = None             # true turns it off, false turns it back on
    ends_at: datetime | None = None     # sent as null: no end date
    level: str | None = None            # "view" or "edit"
    domain: str | None = Field(None, max_length=200)   # "anyone at" links only
    subfolders: bool | None = None      # folder links only


class LinkVerifyIn(BaseModel):
    email: str
    code: str = Field(max_length=20)


class ShareSettingsIn(BaseModel):
    restricted: bool | None = None
    access_ends_at: datetime | None = None
    notify_on_open: bool | None = None
    questions: bool | None = None


def _ip(request: Request) -> str | None:
    """The caller's address if it is a real one. Stored for the audit trail only."""
    try:
        return str(ipaddress.ip_address(request.client.host)) if request.client else None
    except ValueError:
        return None


def disposition(name: str) -> str:
    """An attachment header that survives any file name."""
    plain = re.sub(r'[^A-Za-z0-9 ._()-]', "_", name)[:150] or "file"
    return f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(name[:150])}"


def _sha(*parts: bytes) -> bytes:
    return hashlib.sha256(b"|".join(parts)).digest()


def create_app(settings: Settings, mailer) -> FastAPI:
    app = FastAPI(title="Surge data room", docs_url=None, redoc_url=None, openapi_url=None)
    db, master = Database(settings.app_dsn), Master(settings.master_key)
    spool = Path(settings.convert_dir) if settings.convert_dir else None
    # local disk or an S3-compatible bucket (storage.from_env); a redaction version dropped from it is made again on read (derive.py, 059)
    store = derive.wrap(storage.from_env(settings.store_dir), settings.app_dsn, master, spool)
    app.state.db, app.state.mailer, app.state.store, app.state.settings = db, mailer, store, settings
    cfg = app.state.config = settings_api.AppConfig(db, settings.config_ttl)     # idle time, session length, page rate: set in Settings

    # ------------------------------------------------------------------ plumbing
    # index.html sets the saved appearance in one inline script before the first paint; the policy
    # allows exactly that script by its hash and no other inline script.
    inline = ""
    if settings.frontend_dir and Path(settings.frontend_dir, "index.html").exists():
        page = Path(settings.frontend_dir, "index.html").read_text()
        inline = "".join(f" 'sha256-{base64.b64encode(hashlib.sha256(m.encode()).digest()).decode()}'"
                         for m in re.findall(r"<script>(.*?)</script>", page, re.S))
    csp = (f"default-src 'self'; script-src 'self'{inline}; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; "
           "frame-ancestors 'none'")

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # A page on another site can make a browser send our cookie, but it cannot add this header.
        # /wopi/ is called by the editor service with its own short-lived token; /office/ is that service's
        # page, loaded by a form post and checked against the staff session (dataroom/editing.py).
        editor_path = request.url.path.startswith(("/office/", "/wopi/"))
        # Bodies are capped before anything reads them: JSON at MAX_JSON (the largest real one, 5000 redaction boxes, is
        # about 600 KB), everything else at the upload limit plus room for the form around it (security review, 23 Nov).
        try:
            size = int(request.headers.get("content-length") or 0)
        except ValueError:
            return JSONResponse({"detail": "Bad request"}, status_code=400)
        json_body = (request.headers.get("content-type") or "").startswith("application/json")
        if size > (MAX_JSON if json_body else settings.max_upload + (1 << 20)):
            return JSONResponse({"detail": "That request is too large"}, status_code=413)
        if request.url.path.startswith("/wopi/") and not editing.wopi_caller(request):
            # WOPI is for the Office service on this machine only. A token in a browser's hands (an outside
            # editor gets one) must not fetch the raw file or overwrite a draft (security review, 23 Nov 2026).
            return JSONResponse({"detail": "Not found"}, status_code=404)
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-requested-with") != "dataroom" and not editor_path:
            return JSONResponse({"detail": "Missing request header"}, status_code=403)
        # The device cookie (Package Z, signin.py): a signed id set on the first visit, so wrong sign-in codes
        # can be counted per browser. Not on built files (they are cached for a year) or the editor's paths.
        fresh_device = None
        request.state.device = signin.device_id(settings.mark_key, request.cookies.get(signin.DEVICE_COOKIE))
        if request.state.device is None and not request.url.path.startswith(("/assets/", "/fonts/", "/office/", "/wopi/")):
            fresh_device = signin.new_device_cookie(settings.mark_key)
            request.state.device = fresh_device.split(".")[0]
        response = await call_next(request)
        if fresh_device:
            response.set_cookie(signin.DEVICE_COOKIE, fresh_device, httponly=True, secure=settings.cookie_secure, samesite="lax",
                                max_age=signin.DEVICE_DAYS * 86400, path="/")
        if request.url.path.startswith("/office/"):      # the editor sets its own frame and content rules
            response.headers.update({"Cache-Control": response.headers.get("cache-control", "no-store"), "X-Content-Type-Options": "nosniff"})
            return response
        # Built files carry a hash of their contents in the name (fonts carry their version), so browsers keep them for a year; the
        # page itself is checked on every visit; everything else, data above all, is never stored.
        path = request.url.path
        # Firm icons (orgicon.py) set their own caching (versioned, with ETag) and a stricter policy: keep them.
        own = {k: response.headers[k] for k in ("cache-control", "content-security-policy")
               if orgicon.PATH_RE.match(path) and k in response.headers}
        cache = ("public, max-age=31536000, immutable" if path.startswith(("/assets/", "/fonts/")) and response.status_code == 200
                 else "no-cache" if not path.startswith("/api/") and response.status_code == 200 else "no-store")
        response.headers.update({
            "Cache-Control": cache, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
            "X-Frame-Options": "DENY",
            "Content-Security-Policy": csp})
        response.headers.update(own)
        if request.url.path.startswith(editing.PDF_VIEWER):     # the stock PDF.js editor runs in a frame of our own page
            response.headers.update(editing.PDF_VIEWER_HEADERS)
        return response

    @app.exception_handler(psycopg.errors.InsufficientPrivilege)
    async def forbidden(_, exc):
        # The database's own refusals name the reason ("Your role cannot publish or unpublish files");
        # row-level security and anything else stays a plain "Not allowed".
        msg = str(exc).split("\n")[0]
        return JSONResponse({"detail": msg if msg.startswith(OWN_MESSAGES) else "Not allowed"}, status_code=403)

    @app.exception_handler(copies.BaseMissing)
    def copy_missing(_, exc):
        # a copy whose pages were evicted (copycache.py, 059) or are being made again: built again with the same
        # code at the priority of someone waiting; the viewer asks again, as for a copy still being prepared
        with db.tx() as c:
            c.execute("select copy_rebuild(%s)", (exc.copy_id,))
        return JSONResponse({"status": "preparing", "pages_done": 0}, status_code=202)

    @app.exception_handler(copies.Busy)
    def page_busy(_, exc):
        # every page build slot of this process stayed taken (copies.PAGE_WAIT): the viewer waits and asks again,
        # as for its page rate, instead of a request holding one of the API's threads
        return JSONResponse({"status": "slow down"}, status_code=429, headers={"Retry-After": "2"})

    @app.exception_handler(psycopg.errors.InvalidTextRepresentation)
    async def bad_id(_, __):
        return JSONResponse({"detail": "Not found"}, status_code=404)

    @app.exception_handler(psycopg.errors.IntegrityError)
    async def conflict(_, __):
        return JSONResponse({"detail": "That conflicts with what is already there"}, status_code=409)

    @app.exception_handler(psycopg.errors.CheckViolation)
    async def out_of_range(_, __):
        return JSONResponse({"detail": "That value is outside what is allowed"}, status_code=400)

    @app.exception_handler(psycopg.errors.InvalidParameterValue)
    async def invalid(_, exc):
        return JSONResponse({"detail": own_message(exc, "That value is not allowed")}, status_code=400)

    def user(request: Request) -> str:
        token = request.cookies.get(COOKIE)
        if token:
            idle = cfg.get()["idle_minutes"]         # before the transaction: reading settings may need a connection of its own
            with db.tx() as c:
                row = c.execute("select session_account(%s, make_interval(mins => %s)) as id",
                                (_sha(token.encode()), idle)).fetchone()
            if row and row["id"]:
                return str(row["id"])
        raise HTTPException(401, "Sign in to continue")

    def one(c, sql, args=()):
        row = c.execute(sql, args).fetchone()
        if row is None:
            raise HTTPException(404, "Not found")
        return row

    def need_version(c, file_id: str, version: int) -> None:
        """Staff reading an earlier version: one from before a redaction of main needs files.see_through (M11)."""
        if not c.execute("select can_read_version(%s, %s) as ok", (file_id, version)).fetchone()["ok"]:
            raise HTTPException(403, "This version is from before a redaction. Your role cannot see through redactions.")

    def staff_only(c):
        if not c.execute("select is_staff() as ok").fetchone()["ok"]:
            raise HTTPException(403, "Not allowed")

    def need(c, perm: str | None = None, room=None) -> None:
        """Staff only. With a room: someone who can work in it; anyone else gets 404, as if it did not
        exist. With a permission: someone whose role has it; anyone else gets 403 with the reason.
        The database checks the same again (db/migrations/011_roles.sql); this is for a plain message."""
        row = c.execute("""select is_staff() as staff, (%(r)s::uuid is null or can_room(%(r)s::uuid)) as here,
                                  (%(p)s::text is null or can(%(p)s::text)) as ok""", {"r": room, "p": perm}).fetchone()
        if not row["staff"]:
            raise HTTPException(403, "Not allowed")
        if not row["here"]:
            raise HTTPException(404, "Not found")
        if not row["ok"]:
            raise HTTPException(403, PERM_MSG[perm])

    def can(c, perm: str) -> bool:
        return bool(c.execute("select can(%s) as ok", (perm,)).fetchone()["ok"])

    def need_on(c, perm: str | None, table: str, key: str) -> None:
        """need() for a file, folder, group or thread: someone outside Surge is told no before anything is looked up."""
        staff_only(c)
        need(c, perm, room_of(c, table, key))

    def room_of(c, table: str, key: str) -> str:
        """The room a file, folder, group or thread belongs to; 404 if the caller cannot see it."""
        return one(c, f"select room_id from {table} where id = %s", (key,))["room_id"]   # table names come from this file only

    sheets = sheet_api.mount(app, settings, db, store, master, cfg, user, one, staff_only, need, _ip)   # spreadsheets drawn as sheets
    scanner_api.mount(app, db, user, one)          # releasing held files, the scanner's state (docs/SCANNER.md)

    # ------------------------------------------------------------------ sign-in
    # Package Z (db/migrations/053_signin_protection.sql): every sign-in try is counted per address and per
    # device; the sixth in a row locks the address and bans the network and the device. Everything refused
    # gets the same answer (signin.REFUSED), whichever rule it was.
    def dev_key(request: Request) -> bytes | None:
        return signin.device_key(settings.mark_key, getattr(request.state, "device", None))

    def agent(request: Request) -> str:
        return request.headers.get("user-agent", "")[:300]

    def refused() -> HTTPException:
        return HTTPException(signin.REFUSED_STATUS, signin.REFUSED)

    def signin_failed(c, email: str | None, request: Request, kind: str) -> str:
        return c.execute("select signin_failed(%s, %s, %s, %s, %s, %s::inet[]) as st",
                         (email, _ip(request), dev_key(request), agent(request), kind, signin.never_ban())).fetchone()["st"]

    def tell_locked(email: str | None, request: Request) -> None:
        """The locked person (if invited) and every active Admin get an email. Never which rule hit, to the person."""
        with db.tx() as c:
            who = c.execute("select * from signin_lock_notify(%s)", (email,)).fetchall()
        dev = signin.browser(agent(request))
        for w in who:
            m = locked_mail(email or "an address that has no access", signin.when(), dev, w["is_admin"], w["lock_hours"])
            mailer.send(w["email"], m.subject, m.text, m.html, m.kind, m.priority)

    def signin_count(email: str | None, request: Request, stored: bool) -> bool:
        """Count one code request; True when it locked (the database then also dropped the code it stored)."""
        with db.tx() as c:
            st = signin_failed(c, email, request, "request" if stored else "unknown")
        if st == "locked":
            tell_locked(email, request)
            return True
        return False

    def is_blocked(email: str | None, request: Request) -> bool:
        with db.tx() as c:
            return bool(c.execute("select signin_blocked(%s, %s, %s) as b", (email, _ip(request), dev_key(request))).fetchone()["b"])

    def arrived(token: str, request: Response | Request, old: str | None) -> None:
        """After a right code: the new session gets its device; the browser's old session, if any, ends (a fresh
        session id at every sign-in); a browser new to the account gets the new-device email."""
        with db.tx() as c:
            if old:
                c.execute("select session_end(%s)", (_sha(old.encode()),))
            d = c.execute("select * from signin_done(%s, %s, %s, %s)", (_sha(token.encode()), dev_key(request), agent(request), _ip(request))).fetchone()
        if d and d["new_device"]:
            m = new_device_mail(signin.browser(agent(request)), signin.place(_ip(request)), signin.when(),
                                f"{settings.public_url}/#/account" if settings.public_url else None)
            mailer.send(d["email"], m.subject, m.text, m.html, m.kind, m.priority)

    @app.post("/api/auth/start")
    def auth_start(body: EmailIn, request: Request):
        email = body.email.strip().lower()
        if EMAIL.match(email):
            if is_blocked(email, request):
                raise refused()
            code = f"{secrets.randbelow(10 ** 6):06d}"
            with db.tx() as c:
                stored = c.execute("select auth_start(%s, %s) as ok", (email, _sha(email.encode(), code.encode(), settings.mark_key))).fetchone()["ok"]
            if signin_count(email, request, stored):
                raise refused()
            if stored:
                m = code_mail(code, cfg.get()["code_minutes"])
                mailer.send(email, m.subject, m.text, m.html, m.kind, m.priority)
                if settings.dev_codes:
                    return {"sent": True, "dev_code": code}
        # Same answer whether or not the address is known, so nobody can test who has access.
        return {"sent": True}

    @app.post("/api/auth/verify")
    def auth_verify(body: VerifyIn, request: Request, response: Response):
        email, token = body.email.strip().lower(), secrets.token_urlsafe(32)
        if is_blocked(email, request):
            raise refused()
        with db.tx() as c:
            acc = c.execute("select auth_verify(%s, %s, %s, %s, %s) as id",
                            (email, _sha(email.encode(), body.code.strip().encode(), settings.mark_key), _sha(token.encode()),
                             _ip(request), agent(request))).fetchone()["id"]
            st = signin_failed(c, email, request, "wrong") if not acc else None
        if st == "locked":
            tell_locked(email, request)
            raise refused()
        if not acc:
            raise HTTPException(401, "That code is wrong or has expired")
        arrived(token, request, request.cookies.get(COOKIE))
        response.set_cookie(COOKIE, token, httponly=True, secure=settings.cookie_secure, samesite="lax", max_age=cfg.get()["session_hours"] * 3600, path="/")
        return {"ok": True}

    @app.post("/api/auth/signout")
    def signout(request: Request, response: Response):
        if request.cookies.get(COOKIE):
            with db.tx() as c:
                c.execute("select session_end(%s)", (_sha(request.cookies[COOKIE].encode()),))
        response.delete_cookie(COOKIE, path="/")
        return {"ok": True}

    @app.get("/api/me")
    def me(uid: str = Depends(user)):
        with db.tx(uid) as c:
            acc = one(c, """select a.id, a.name, a.email, a.is_staff, a.role, r.name as role_name, a.is_staff and (a.role = 'admin' or a.all_rooms) as all_rooms,
                                   my_perms() as perms, o.name as org, a.time_zone, a.is_staff and a.suggest_redactions as suggest_redactions
                            from account a join org o on o.id = a.org_id left join staff_role r on r.id = a.role where a.id = me()""")
            conf = {k: cfg.get()[k] for k in ("idle_minutes", "session_hours")}
            if acc["is_staff"]:                  # what the New room and Invite dialogs offer
                conf.update(one(c, "select deal_folders, investor_folders, portfolio_folders, default_access_days from app_settings"))
            return {"account": acc, "config": conf, "invitations": c.execute("select * from my_invitations()").fetchall()}

    @app.patch("/api/me")
    def me_update(body: MePatch, uid: str = Depends(user)):
        fields = body.model_fields_set
        tz = (body.time_zone or "").strip()
        if tz:
            try:
                ZoneInfo(tz)
            except (ZoneInfoNotFoundError, ValueError):
                raise HTTPException(400, "Unknown time zone") from None
        with db.tx(uid) as c:
            if "time_zone" in fields or not fields:
                c.execute("select set_my_time_zone(%s)", (tz,))
            if body.suggest_redactions is not None:
                if not c.execute("select is_staff() as ok").fetchone()["ok"]:
                    raise HTTPException(403, "Only the Surge team has redaction suggestions")
                c.execute("select set_my_suggest_redactions(%s)", (body.suggest_redactions,))
        return {"ok": True}

    @app.post("/api/groups/{gid}/accept-terms")
    def accept_terms(gid: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            c.execute("select accept_terms(%s)", (gid,))
        return {"ok": True}

    # ------------------------------------------------------------------ rooms
    @app.get("/api/rooms")
    def rooms(uid: str = Depends(user)):
        with db.tx(uid) as c:
            if not c.execute("select is_staff() as ok").fetchone()["ok"]:
                return c.execute("""select r.id, r.name, r.kind, r.stage, r.closed_at,
                                           (select count(*) from file f where f.room_id = r.id and f.status <> 'removed') as files
                                    from room r order by r.created_at""").fetchall()
            # Staff get one row per room with what they need to run it, like a CRM index.
            return c.execute("""
                with m as (select g.room_id, m.status, m.terms_accepted_at, a.org_id,
                                  coalesce(m.access_ends_at, g.access_ends_at) as ends
                           from membership m join room_group g on g.id = m.group_id join account a on a.id = m.account_id
                           where m.status <> 'removed')
                select r.id, r.name, r.kind, r.stage, r.closed_at, r.portal_deal_id, r.created_at, cb.name as owner,
                       (select count(*) from file f where f.room_id = r.id and f.status <> 'removed') as files,
                       (select count(*) from file f where f.room_id = r.id and f.status = 'published') as published,
                       (select count(*) from file f where f.room_id = r.id and f.status = 'review') as to_review,
                       (select count(*) from room_group g where g.room_id = r.id) as groups,
                       (select count(*) from m where m.room_id = r.id) as people,
                       (select count(*) from m where m.room_id = r.id and m.status = 'active' and m.terms_accepted_at is not null) as people_in,
                       (select count(distinct m.org_id) from m where m.room_id = r.id) as firms,
                       (select count(*) from m where m.room_id = r.id and m.status = 'active' and m.ends between now() and now() + interval '7 days') as ending_soon,
                       (select count(*) from thread t where t.room_id = r.id and t.resolved_at is null
                           and not coalesce((select c.author_staff from comment c where c.thread_id = t.id order by c.created_at desc limit 1), true)) as waiting,
                       room_last_activity(r.id) as last_activity
                from room r left join account cb on cb.id = r.created_by order by r.created_at""").fetchall()

    @app.get("/api/rooms/{rid}/firms")
    def firms(rid: str, uid: str = Depends(user)):
        """One row per outside firm in the room: how many people, which groups, how engaged. No reading time."""
        with db.tx(uid) as c:
            need(c, None, rid)
            # the room's visits are counted once, grouped by firm (it was once per firm, which grew with every visit)
            rows = c.execute("""
                with seen as (select a2.org_id, count(distinct vs.file_id) as documents_opened, max(vs.started_at) as last_seen
                              from view_session vs join file f on f.id = vs.file_id join account a2 on a2.id = vs.account_id
                              where f.room_id = %(r)s group by a2.org_id),
                     open as (select t.vis_org_id as org_id, count(*) as n from thread t
                              where t.room_id = %(r)s and t.resolved_at is null and t.vis_org_id is not null group by t.vis_org_id),
                     firm as (select o.id, o.name, count(distinct m.account_id) as people,
                                     count(distinct m.account_id) filter (where m.status = 'active' and m.terms_accepted_at is not null) as people_in,
                                     array_agg(distinct g.name) as groups
                              from membership m join room_group g on g.id = m.group_id join account a on a.id = m.account_id join org o on o.id = a.org_id
                              where g.room_id = %(r)s and m.status <> 'removed' group by o.id, o.name)
                select firm.*, coalesce(seen.documents_opened, 0) as documents_opened, seen.last_seen, coalesce(open.n, 0) as open_threads
                from firm left join seen on seen.org_id = firm.id left join open on open.org_id = firm.id
                order by seen.last_seen desc nulls last, firm.name""", {"r": rid}).fetchall()
            if not can(c, "oversight.activity"):     # who opened what is oversight; without it the counts would read as "nothing opened"
                for x in rows:
                    x["documents_opened"] = x["last_seen"] = None
            return rows

    @app.get("/api/rooms/{rid}/flags")
    def flags(rid: str, uid: str = Depends(user)):
        """Visits whose page fetches look unusual: a script, a shared login, pages pulled outside the viewer."""
        with db.tx(uid) as c:
            need(c, "oversight.activity", rid)
            return c.execute("select * from access_flags(%s)", (rid,)).fetchall()

    @app.get("/api/inbox")
    def inbox(uid: str = Depends(user)):
        """Every open thread, in every room the caller works in, whose last word is from outside Surge."""
        with db.tx(uid) as c:
            need(c)
            return c.execute("""
                select t.id, t.room_id, r.name as room, t.file_id, f.name as file, t.page_no, t.visibility,
                       lc.author_name as author, lc.author_org as org, lc.body, lc.created_at as at,
                       (select count(*) from comment c where c.thread_id = t.id) as comments,
                       t.assignee_id, (select a.name from account a where a.id = t.assignee_id) as assignee
                from thread t join room r on r.id = t.room_id left join file f on f.id = t.file_id
                join lateral (select * from comment c where c.thread_id = t.id order by c.created_at desc limit 1) lc on true
                where t.resolved_at is null and not lc.author_staff
                order by lc.created_at limit 300""").fetchall()

    @app.post("/api/rooms")
    def room_create(body: RoomIn, uid: str = Depends(user)):
        if body.kind not in ("deal", "investor", "portfolio"):
            raise HTTPException(400, "kind must be deal, investor or portfolio")
        with db.tx(uid) as c:
            need(c, "rooms.create")
            # folders from the template set in Settings; the creator is added to the room (011_roles.sql)
            rid = c.execute("select create_room(%s, %s, %s) as id", (body.name, body.kind, body.portal_deal_id)).fetchone()["id"]
        return {"id": rid}

    @app.get("/api/rooms/{rid}")
    def room(rid: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            r = one(c, """select r.id, r.name, r.kind, r.stage, r.portal_deal_id, r.closed_at, r.created_at, a.name as created_by_name,
                                  r.qa_enabled, r.qa_firm_shared, r.default_access_days, (r.terms is not null) as own_terms, r.outside_compare, r.outside_requests
                           from room r left join account a on a.id = r.created_by where r.id = %s""", (rid,))
            is_staff = c.execute("select is_staff() as ok").fetchone()["ok"]
            if not is_staff:                       # the portal's deal id and who at Surge made the room are staff matters (L6)
                r.pop("portal_deal_id", None)
                r.pop("created_by_name", None)
            folders = c.execute("""select f.id, f.name, f.is_inbox, f.parent_id, f.position, my_level(f.id) as my_level, can_upload(f.id) as can_upload,
                                          folder_downloads(f.id) as downloads,
                                          exists (select 1 from star s where s.account_id = me() and s.folder_id = f.id) as starred
                                   from folder f where f.room_id = %s and f.removed_at is null order by f.position, f.name""", (rid,)).fetchall()
            files = c.execute("""select f.id, f.folder_id, f.name, f.kind, f.status, f.version, f.updated_at, f.pages, f.bytes, f.created_at, f.published_at, f.block_reason,
                                        (f.uploaded_by = me()) as mine, my_file_level(f.id) as my_level, file_questions_on(f.id) as questions,
                                        my_file_can_edit(f.id) as my_edit, my_file_can_download(f.id) as can_download,
                                        exists (select 1 from star s where s.account_id = me() and s.file_id = f.id) as starred,
                                        (select jsonb_build_object('id', u.id, 'stage', u.stage, 'reason', u.reason, 'kind', u.kind, 'at', u.stage_at, 'name', u.name, 'hold', u.hold)
                                         from upload u where u.file_id = f.id order by u.created_at desc limit 1) as upload,
                                        case when is_staff() then file_scan_held(f.id) end as scan_hold,
                                        case when is_staff() then encode(f.sha256, 'hex') end as sha256,
                                        case when is_staff() then (select a.name from account a where a.id = f.uploaded_by) end as added_by,
                                        case when is_staff() then (select a.name from file_version v join account a on a.id = v.created_by
                                                                   where v.file_id = f.id and v.version = f.version) end as modified_by,
                                        f.lined, f.hold
                                 from file f where f.room_id = %s and f.status <> 'removed' order by f.created_at""", (rid,)).fetchall()
            files = [scanner_api.mask_file(f, is_staff) for f in files]
            lined = [str(f["id"]) for f in files if f.pop("lined")]
            if lined and not is_staff:
                # someone on a branch is shown their own line's version, pages, size and date, never main's;
                # someone held sees the file as being prepared (043 my_lines)
                theirs = {str(x["file_id"]): x for x in c.execute("select * from my_lines(%s::uuid[])", (lined,))}
                for f in files:
                    x = theirs.get(str(f["id"]))
                    if x is not None:
                        f.update(version=x["version"], pages=x["pages"], bytes=x["bytes"], updated_at=x["updated_at"],
                                 preparing=x["rendition_id"] is None)
            if not is_staff:
                # A subfolder whose parent this person cannot see sits at the top for them, so the
                # parent's name is never revealed.
                ids = {str(f["id"]) for f in folders}
                for f in folders:
                    if f["parent_id"] is not None and str(f["parent_id"]) not in ids:
                        f["parent_id"] = None
                # A file shared on its own whose folder this person cannot see is listed under
                # "Shared with you", so the folder's name is never revealed.
                seen = {str(f["id"]) for f in folders}
                lone = [f for f in files if str(f["folder_id"]) not in seen]
                for f in lone:
                    # The id alone, so they can ask for the whole folder; the name stays hidden.
                    f["home_folder_id"] = f["folder_id"]
                    f["folder_id"] = SHARED_FOLDER
                if lone:
                    folders.append({"id": SHARED_FOLDER, "name": "Shared with you", "is_inbox": False, "my_level": "view", "can_upload": False,
                                    "parent_id": None, "position": 10**6, "downloads": False, "starred": False})
            else:
                share = {str(x["id"]): x for x in c.execute("""
                    select f.id,
                           exists (select 1 from file_perm p where p.file_id = f.id)
                             or coalesce(s.restricted or s.access_ends_at is not null or s.notify_on_open or not s.questions, false) as own,
                           coalesce((select json_agg(json_build_object('id', g.id, 'level', case when file_group_can_edit(f.id, g.id) then 'edit' else l.level::text end) order by g.name)
                                     from room_group g cross join lateral (select file_group_level(f.id, g.id) as level) l
                                     where g.room_id = f.room_id and l.level is not null), '[]') as groups,
                           (select count(*) from file_perm p where p.file_id = f.id and p.account_id is not null and not p.hidden) as people,
                           (select count(*) from file_perm p where p.file_id = f.id and p.hidden) as hidden,
                           (select count(*) from share_link l where l.file_id = f.id and l.off_at is null and (l.ends_at is null or l.ends_at > now())) as links,
                           coalesce(s.restricted, false) as restricted, s.access_ends_at, coalesce(s.notify_on_open, false) as notify_on_open,
                           coalesce(s.questions, true) as questions
                    from file f left join file_setting s on s.file_id = f.id
                    where f.room_id = %s and f.status <> 'removed'""", (rid,))}
                for f in files:
                    f["sharing"] = share.get(str(f["id"]))
            # what each folder holds that this person can see: folders inside it plus files
            count: dict = {}
            for x in folders:
                if x.get("parent_id") is not None:
                    count[str(x["parent_id"])] = count.get(str(x["parent_id"]), 0) + 1
            for x in files:
                count[str(x["folder_id"])] = count.get(str(x["folder_id"]), 0) + 1
            for x in folders:
                x["item_count"] = count.get(str(x["id"]), 0)
            out = {"room": r, "is_staff": is_staff, "folders": folders, "files": files}
            # the Requests tab: how many requests this person can see, and how many wait on them
            # (staff: overdue and not yet answered; outside people: answered and waiting to be accepted)
            out["request_counts"] = c.execute("""select count(*)::int as total,
                (count(*) filter (where case when is_staff() then status in ('open', 'in_progress') and due_on < current_date
                                             else status = 'submitted' end))::int as waiting
                from dd_request where room_id = %s""", (rid,)).fetchone()
            if not is_staff:
                out["my_requests"] = c.execute("""select id, file_id, folder_id, want, created_at from access_request
                                                  where account_id = me() and room_id = %s and status = 'open'""", (rid,)).fetchall()
                out["can_ask"] = c.execute("select qa_open(%s) and my_group_can_ask(%s) as ok", (rid, rid)).fetchone()["ok"]
                out["access_ends_at"] = c.execute("""select min(coalesce(m.access_ends_at, g.access_ends_at)) as d from membership m
                    join room_group g on g.id = m.group_id where m.account_id = me() and g.room_id = %s""", (rid,)).fetchone()["d"]
            if is_staff:                         # who-sees-what is staff-only knowledge
                out["can"] = c.execute("select my_perms() as p").fetchone()["p"]     # what this person's role allows here
                out["is_admin"] = c.execute("select is_admin() as ok").fetchone()["ok"]     # releasing a held file (scanner_api)
                out["rules"] = {k: cfg.get()[k] for k in ("idle_minutes", "page_rate")}     # what the Protection section states
                # Trace a leak offers "Any spreadsheet in this room" only when the document service can read numbers
                out["number_reader"] = bool(convert.capabilities(spool).get("numbers"))
                out["access_days"] = c.execute("select coalesce(%s, default_access_days) as d from app_settings", (r["default_access_days"],)).fetchone()["d"]
                out["groups"] = c.execute("""select g.id, g.name, g.access_ends_at, g.requires_terms, g.can_ask, g.sees_firm,
                                                    (select count(*) from membership m where m.group_id = g.id and m.status <> 'removed') as people
                                             from room_group g where g.room_id = %s order by g.name""", (rid,)).fetchall()
                # what is set on each folder (level "none" is an explicit No access), and what each firm ends up with
                out["perms"] = c.execute("""select p.folder_id, p.group_id, case when p.can_edit then 'edit' else coalesce(p.level::text, 'none') end as level,
                                                 p.subfolders
                                          from folder_perm p join folder f on f.id = p.folder_id where f.room_id = %s and f.removed_at is null""", (rid,)).fetchall()
                # inherit: what the folder would get with no entry of its own (what "Same as {parent}" gives)
                out["effective"] = c.execute("""select f.id as folder_id, g.id as group_id, folder_group_level(f.id, g.id) as level,
                                                     case when f.parent_id is not null then folder_group_level_in(f.parent_id, g.id) end as inherit
                                              from folder f join room_group g on g.room_id = f.room_id
                                              where f.room_id = %s and f.removed_at is null""", (rid,)).fetchall()
                out["person_perms"] = c.execute("""select p.folder_id, p.account_id, case when p.can_edit then 'edit' else coalesce(p.level::text, 'none') end as level,
                                                        p.subfolders
                                                 from folder_person_perm p join folder f on f.id = p.folder_id where f.room_id = %s and f.removed_at is null""", (rid,)).fetchall()
                out["downloads_set"] = {str(x["id"]): x["downloads"] for x in c.execute(
                    "select id, downloads from folder where room_id = %s and removed_at is null and downloads is not null", (rid,))}
                out["alerts"] = c.execute("select folder_id, on_open, on_download, on_upload from alert where room_id = %s and account_id = me()", (rid,)).fetchall()
                out["orgs"] = c.execute("""select distinct o.id, o.name from membership m join room_group g on g.id = m.group_id
                                           join account a on a.id = m.account_id join org o on o.id = a.org_id
                                           where g.room_id = %s and m.status <> 'removed' order by o.name""", (rid,)).fetchall()
                out["checks"] = {str(x["id"]): x["r"] for x in c.execute(
                    """select f.id, f.check_report || coalesce(jsonb_build_object('scan_now', g.scan, 'scanned_at', g.scanned_at,
                                                                         'engines_now', g.engines, 'rules_version', g.rules_version,
                                                                         'sig_version', g.sig_version, 'rescanned_at', g.rescanned_at), '{}') as r
                       from file f left join file_gate g on g.file_id = f.id and g.version = f.version
                       where f.room_id = %s and f.check_report is not null""", (rid,))}
                out["open_requests"] = c.execute("""select id, file_id, folder_id, want from access_request
                                                    where room_id = %s and status = 'open' order by created_at""", (rid,)).fetchall()
            return out

    @app.post("/api/rooms/{rid}/folders")
    def folder_create(rid: str, body: FolderIn, uid: str = Depends(user)):
        name = body.name.strip()
        if not name:
            raise HTTPException(400, "Enter a name")
        with db.tx(uid) as c:
            need(c, "files.upload", rid)
            if body.parent_id:
                one(c, "select 1 as ok from folder where id = %s and room_id = %s and removed_at is null", (body.parent_id, rid))
            # at the end of its parent; the tree's own rules (same room, no loops) are in 015_folders_any_depth.sql
            fid = c.execute("""insert into folder (room_id, parent_id, name, position)
                               values (%s, %s, %s, (select coalesce(max(position), 0) + 1 from folder where room_id = %s and parent_id is not distinct from %s))
                               returning id""", (rid, body.parent_id or None, name, rid, body.parent_id or None)).fetchone()["id"]
            c.execute("select log('folder.created', %s, %s)", (rid, Jsonb({"folder": str(fid), "name": name, "parent": body.parent_id})))
        return {"id": fid}                       # a new top folder has no outside access; a subfolder has its parent's

    @app.patch("/api/folders/{fid}")
    def folder_update(fid: str, body: FolderPatch, uid: str = Depends(user)):
        sent = body.model_dump(exclude_unset=True)
        with db.tx(uid) as c:
            staff_only(c)
            f = one(c, "select room_id, name, parent_id from folder where id = %s and removed_at is null", (fid,))
            if {"name", "parent_id", "after_id"} & sent.keys():
                need(c, "files.upload", f["room_id"])
            if "downloads" in sent:              # who may take files away is an access decision
                need(c, "people.access", f["room_id"])
                c.execute("update folder set downloads = %s where id = %s", (body.downloads, fid))
            if body.name is not None:
                if not body.name.strip():
                    raise HTTPException(400, "Enter a name")
                c.execute("update folder set name = %s where id = %s", (body.name.strip(), fid))
            parent = f["parent_id"]
            if "parent_id" in sent:
                parent = body.parent_id or None
                c.execute("update folder set parent_id = %s where id = %s", (parent, fid))
            if "parent_id" in sent or "after_id" in sent:
                # number the folder's new siblings again, with it after after_id (or last when only the parent changed)
                sibs = [str(x["id"]) for x in c.execute("""select id from folder where room_id = %s and parent_id is not distinct from %s
                                                           and removed_at is null and id <> %s order by position, name""", (f["room_id"], parent, fid))]
                if "after_id" in sent:
                    if body.after_id and body.after_id not in sibs:
                        raise HTTPException(400, "That folder is not beside this one")
                    sibs.insert(sibs.index(body.after_id) + 1 if body.after_id else 0, fid)
                else:
                    sibs.append(fid)
                for k, x in enumerate(sibs):
                    c.execute("update folder set position = %s where id = %s", (k, x))
            c.execute("select log('folder.changed', %s, %s)", (f["room_id"], Jsonb({"folder": fid, "name": f["name"], **sent})))
        return {"ok": True}

    @app.delete("/api/folders/{fid}")
    def folder_remove(fid: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            staff_only(c)
            f = one(c, "select room_id, name from folder where id = %s and removed_at is null", (fid,))
            need(c, "files.delete", f["room_id"])
            if c.execute("""select exists (select 1 from file where folder_id = %(f)s and status <> 'removed')
                                or exists (select 1 from folder where parent_id = %(f)s and removed_at is null) as busy""", {"f": fid}).fetchone()["busy"]:
                raise HTTPException(409, "Only an empty folder can be deleted. Move or remove what is in it first.")
            c.execute("update folder set removed_at = now() where id = %s", (fid,))
            c.execute("select log('folder.removed', %s, %s)", (f["room_id"], Jsonb({"folder": fid, "name": f["name"]})))
        return {"ok": True}

    @app.put("/api/folders/{fid}/perms/{gid}")
    def perm_set(fid: str, gid: str, body: PermIn, uid: str = Depends(user)):
        if body.level is not None and body.level not in LEVELS | {"none"}:
            raise HTTPException(400, "Unknown level")
        with db.tx(uid) as c:
            staff_only(c)
            f = one(c, "select room_id, name, parent_id from folder where id = %s and removed_at is null", (fid,))
            need(c, "people.access", f["room_id"])
            one(c, "select 1 as ok from room_group where id = %s and room_id = %s", (gid, f["room_id"]))
            # on a top folder there is nothing above to follow, so No access is simply no entry
            if body.level is None or (body.level == "none" and f["parent_id"] is None):
                c.execute("delete from folder_perm where folder_id = %s and group_id = %s", (fid, gid))
            else:
                edit = body.level == "edit"
                level = None if body.level == "none" else "view" if edit else body.level
                reach = True if body.level == "none" else body.subfolders
                c.execute("""insert into folder_perm (folder_id, group_id, level, can_edit, ends_at, subfolders) values (%s, %s, %s, %s, %s, coalesce(%s, true))
                             on conflict (folder_id, group_id) do update set level = excluded.level, can_edit = excluded.can_edit, ends_at = excluded.ends_at,
                                                                            subfolders = coalesce(%s, folder_perm.subfolders)""",
                          (fid, gid, level, edit, body.ends_at, reach, reach))
            sub = c.execute("select subfolders from folder_perm where folder_id = %s and group_id = %s", (fid, gid)).fetchone()
            c.execute("select log('access.changed', %s, %s)", (f["room_id"], Jsonb({"folder": f["name"], "group": gid, "level": body.level,
                                                                                  **({"subfolders": sub["subfolders"]} if sub else {})})))
        return {"ok": True}

    @app.get("/api/folders/{fid}/people")
    def folder_people(fid: str, uid: str = Depends(user)):
        """Everyone in the room's firms and what each has on this folder. Staff only."""
        with db.tx(uid) as c:
            staff_only(c)
            f = one(c, "select room_id from folder where id = %s and removed_at is null", (fid,))
            need(c, None, f["room_id"])
            return c.execute("select * from folder_people(%s)", (fid,)).fetchall()

    @app.put("/api/folders/{fid}/people/{aid}")
    def person_perm_set(fid: str, aid: str, body: PermIn, uid: str = Depends(user)):
        """Set one person apart from their firm on a folder (and the folders under it). null: same as the firm."""
        if body.level is not None and body.level not in {"view", "edit", "none"}:
            raise HTTPException(400, "Unknown level")
        with db.tx(uid) as c:
            staff_only(c)
            f = one(c, "select room_id, name from folder where id = %s and removed_at is null", (fid,))
            need(c, "people.access", f["room_id"])
            a = one(c, "select name, email from account where id = %s", (aid,))
            if body.level is None:
                c.execute("delete from folder_person_perm where folder_id = %s and account_id = %s", (fid, aid))
            else:
                edit = body.level == "edit"
                reach = True if body.level == "none" else body.subfolders
                c.execute("""insert into folder_person_perm (folder_id, account_id, level, can_edit, set_by, ends_at, subfolders) values (%s, %s, %s, %s, me(), %s, coalesce(%s, true))
                             on conflict (folder_id, account_id) do update set level = excluded.level, can_edit = excluded.can_edit,
                                                                              set_by = excluded.set_by, set_at = now(), ends_at = excluded.ends_at, link_id = null,
                                                                              subfolders = coalesce(%s, folder_person_perm.subfolders)""",
                          (fid, aid, None if body.level == "none" else "view", edit, body.ends_at, reach, reach))
            sub = c.execute("select subfolders from folder_person_perm where folder_id = %s and account_id = %s", (fid, aid)).fetchone()
            c.execute("select log('access.person', %s, %s)", (f["room_id"], Jsonb({"folder": f["name"], "person": a["name"], "email": a["email"],
                                                                                  "level": body.level, **({"subfolders": sub["subfolders"]} if sub else {})})))
        return {"ok": True}

    @app.put("/api/alerts")
    def alert_set(body: AlertIn, uid: str = Depends(user)):
        """Email me when someone outside Surge opens, downloads or uploads, in a folder or the whole room."""
        with db.tx(uid) as c:
            staff_only(c)
            need(c, None, body.room_id)
            if not (body.on_open or body.on_download or body.on_upload):
                c.execute("delete from alert where room_id = %s and folder_id is not distinct from %s and account_id = me()",
                          (body.room_id, body.folder_id))
            else:
                c.execute("""insert into alert (room_id, folder_id, account_id, on_open, on_download, on_upload) values (%s, %s, me(), %s, %s, %s)
                             on conflict (room_id, folder_id, account_id) do update
                             set on_open = excluded.on_open, on_download = excluded.on_download, on_upload = excluded.on_upload""",
                          (body.room_id, body.folder_id, body.on_open, body.on_download, body.on_upload))
        return {"ok": True}

    def send_alerts(c, file_id: str, kind: str) -> None:
        verb = {"open": "opened", "download": "downloaded", "upload": "uploaded"}[kind]
        for n in c.execute("select * from alerts_due(%s, %s)", (file_id, kind)).fetchall():
            mailer.send(n["to_email"], f"{n['person_name']} {verb} {n['file_name']}",
                        f"{n['person_name']} ({n['person_org']}, {n['person_email']}) {verb} {n['file_name']} in {n['room_name']}.\n\n"
                        "You asked to be told about this. You get at most one email per person every 12 hours for each alert. "
                        "Turn it off where you switched it on.")

    # ------------------------------------------------------------------ stars, home, search
    @app.put("/api/stars")
    def star_set(body: StarIn, uid: str = Depends(user)):
        if bool(body.file_id) == bool(body.folder_id):
            raise HTTPException(400, "Star a file or a folder")
        col, target = ("file_id", body.file_id) if body.file_id else ("folder_id", body.folder_id)
        with db.tx(uid) as c:
            if body.on:
                try:
                    with c.transaction():
                        c.execute(f"insert into star (account_id, {col}) values (me(), %s) on conflict do nothing", (target,))
                except psycopg.errors.InsufficientPrivilege:
                    raise HTTPException(404, "Not found") from None
            else:
                c.execute(f"delete from star where account_id = me() and {col} = %s", (target,))
        return {"ok": True}

    def folder_paths(c, room_ids) -> dict:
        """Each visible folder's path (names from the top), for search results and Home."""
        rows = c.execute("select id, parent_id, name from folder where room_id = any(%s) and removed_at is null", (list(room_ids),)).fetchall()
        by = {str(r["id"]): r for r in rows}
        def path(fid):
            out, seen = [], set()
            while fid and fid in by and fid not in seen:
                seen.add(fid)
                out.append(by[fid]["name"])
                fid = str(by[fid]["parent_id"]) if by[fid]["parent_id"] else None
            return list(reversed(out))
        return {k: path(k) for k in by}

    @app.get("/api/home")
    def home(uid: str = Depends(user)):
        """The caller's recent files and starred files and folders, only those they can still open."""
        with db.tx(uid) as c:
            recent = c.execute("""select f.id, f.name, f.kind, f.room_id, r.name as room, f.folder_id, x.at
                                  from my_recent_files(30) x join file f on f.id = x.file_id join room r on r.id = f.room_id
                                  where f.status = 'published' or is_staff()
                                  order by x.at desc limit 8""").fetchall()
            stars = c.execute("""select coalesce(f.id, fo.id) as id, coalesce(f.name, fo.name) as name, case when f.id is null then 'folder' else f.kind end as kind,
                                        coalesce(f.room_id, fo.room_id) as room_id, r.name as room, coalesce(f.folder_id, fo.parent_id) as folder_id,
                                        (f.id is null) as is_folder, s.at
                                 from star s left join file f on f.id = s.file_id and f.status <> 'removed'
                                 left join folder fo on fo.id = s.folder_id and fo.removed_at is null
                                 join room r on r.id = coalesce(f.room_id, fo.room_id)
                                 where s.account_id = me() and (f.id is not null or fo.id is not null)
                                 order by s.at desc limit 50""").fetchall()
            paths = folder_paths(c, {str(x["room_id"]) for x in recent + stars})
        for x in recent + stars:
            x["path"] = paths.get(str(x["folder_id"]), []) if x["folder_id"] else []
        return {"recent": recent, "starred": stars}

    @app.get("/api/search")
    def search(q: str = "", room_id: str | None = None, uid: str = Depends(user)):
        """File and folder names, and the pages inside files, in every room the caller can see, or in one
        room. The database decides what they see; for pages, see dataroom/search.py."""
        q = q.strip()[:200]
        if len(q) < 2:
            return {"rooms": []}
        if room_id and not UUID_RE.match(room_id):
            raise HTTPException(404, "Not found")
        like = text_search.like(q)
        with db.tx(uid) as c:
            folders = c.execute("""select f.id, f.name, f.room_id, f.parent_id from folder f join room r on r.id = f.room_id
                                   where f.removed_at is null and r.closed_at is null and f.name ilike %s
                                     and (%s::uuid is null or f.room_id = %s::uuid) order by f.name limit 50""", (like, room_id, room_id)).fetchall()
            files = c.execute("""select f.id, f.name, f.kind, f.room_id, f.folder_id from file f join room r on r.id = f.room_id
                                 where f.status <> 'removed' and r.closed_at is null and f.name ilike %s
                                   and (f.status = 'published' or is_staff()) and (%s::uuid is null or f.room_id = %s::uuid)
                                 order by f.name limit 100""", (like, room_id, room_id)).fetchall()
        pages, close = page_hits(uid, q, room_id)
        with db.tx(uid) as c:
            rooms = {str(r["id"]): r["name"] for r in c.execute("select id, name from room where id = any(%s)",
                                                                ([x["room_id"] for x in folders + files + pages],))}
            paths = folder_paths(c, rooms.keys())
        out: dict = {}
        blank = lambda: {"folders": [], "files": [], "pages": []}   # noqa: E731
        for f in folders:
            out.setdefault(str(f["room_id"]), blank())["folders"].append(
                {"id": f["id"], "name": f["name"], "path": paths.get(str(f["parent_id"]), []) if f["parent_id"] else []})
        for f in files:
            # a file shared on its own, in a folder the person cannot see, shows no folder path
            out.setdefault(str(f["room_id"]), blank())["files"].append(
                {"id": f["id"], "name": f["name"], "kind": f["kind"], "folder_id": f["folder_id"] if str(f["folder_id"]) in paths else None,
                 "path": paths.get(str(f["folder_id"]), [])})
        for h in pages:
            out.setdefault(str(h["room_id"]), blank())["pages"].append(
                {"id": h["id"], "name": h["name"], "kind": h["kind"], "folder_id": h["folder_id"] if str(h["folder_id"]) in paths else None,
                 "path": paths.get(str(h["folder_id"]), []), "page": h["page"], "ocr": h["source"] == "ocr",
                 "snippet": h["snippet"], "more": h["file_pages"] - h["shown"]})
        return {"rooms": [{"id": k, "name": rooms.get(k, ""), **v} for k, v in sorted(out.items(), key=lambda kv: rooms.get(kv[0], "").lower())],
                "terms": text_search.terms(q), "close": close}

    def page_hits(uid: str, q: str, room_id: str | None) -> tuple[list[dict], bool]:
        """Pages whose text matches, best first, at most three per file. Close matches (pg_trgm) are
        tried only when nothing matches exactly. Runs in its own transaction because the plan settings
        below hold until it ends: they keep every plan on the path that starts from the files the
        caller can see (dataroom/search.py)."""
        args = {"q": q, "like": text_search.like(q), "room": room_id, "opts": text_search.HEADLINE,
                "per_file": text_search.PER_FILE, "limit": text_search.LIMIT, "close": text_search.CLOSE}
        close = False
        with db.tx(uid) as c:
            for setting in text_search.PLAN:
                c.execute(setting)
            rows = c.execute(text_search.exact(q), args).fetchall()
            if not rows and " " not in q and not q.startswith('"'):
                rows, close = c.execute(text_search.FUZZY, args).fetchall(), True
        shown: dict = {}
        for r in rows:
            shown[r["id"]] = shown.get(r["id"], 0) + 1
            r["snippet"] = (text_search.segments(r["headline"]) if r["headline"] and text_search.MARK in r["headline"]
                            else text_search.snippet(r["body"] or r["headline"] or "", q, fuzzy=close))
            r.pop("body"), r.pop("headline")
        for r in rows:
            r["shown"] = shown[r["id"]]
        return rows, close

    # ------------------------------------------------------------------ people
    @app.post("/api/rooms/{rid}/groups")
    def group_create(rid: str, body: GroupIn, uid: str = Depends(user)):
        with db.tx(uid) as c:
            need(c, "people.invite", rid)
            days = body.days or one(c, "select coalesce(r.default_access_days, s.default_access_days) as d from room r, app_settings s where r.id = %s", (rid,))["d"]
            gid = c.execute("insert into room_group (room_id, name, access_ends_at, requires_terms) values (%s, %s, now() + make_interval(days => %s), %s) returning id",
                            (rid, body.name, days, body.requires_terms)).fetchone()["id"]
        return {"id": gid}

    @app.post("/api/groups/{gid}/members")
    def member_invite(gid: str, body: MemberIn, uid: str = Depends(user)):
        email = body.email.strip().lower()
        if not EMAIL.match(email):
            raise HTTPException(400, "That does not look like an email address")
        domain, local = email.split("@")[1], email.split("@")[0]
        name = (body.name or "").strip() or " ".join(w.capitalize() for w in re.split(r"[._-]+", local) if w) or local
        with db.tx(uid) as c:
            staff_only(c)
            g = one(c, "select g.name, g.room_id, r.name as room from room_group g join room r on r.id = g.room_id where g.id = %s", (gid,))
            need(c, "people.invite", g["room_id"])
            # finds or makes their firm and account in the database, so a person limited to some rooms
            # never sees who else is in other rooms; a Surge address is refused there
            mid = c.execute("select invite_member(%s, %s, %s, %s) as id", (gid, email, name[:120], domain.split(".")[0].capitalize())).fetchone()["id"]
        m = invitation_mail(g["room"], f"Surge Private Equity has given you access to documents for {g['room']}.\n\nSign in with this email address to open the data room. "
                            "We send you a code each time; there is no password. No file is ever attached to an email.", settings.public_url)
        mailer.send(email, m.subject, m.text, m.html, m.kind, m.priority)
        return {"id": mid}

    @app.patch("/api/memberships/{mid}")
    def member_update(mid: str, body: MemberPatch, uid: str = Depends(user)):
        if body.status not in (None, "active", "paused", "removed"):
            raise HTTPException(400, "status must be active, paused or removed")
        with db.tx(uid) as c:
            staff_only(c)
            m = one(c, """select m.id, m.status, a.email, g.room_id, coalesce(m.access_ends_at, g.access_ends_at) as ends
                          from membership m join account a on a.id = m.account_id join room_group g on g.id = m.group_id where m.id = %s""", (mid,))
            need(c, "people.access", m["room_id"])
            if body.status:
                # resuming someone who never accepted the terms puts them back to invited, not active
                c.execute("update membership set status = case when %s = 'active' and terms_accepted_at is null then 'invited' else %s::member_status end where id = %s",
                          (body.status, body.status, mid))
            if body.extend_days:
                c.execute("update membership set access_ends_at = greatest(%s, now()) + make_interval(days => %s) where id = %s", (m["ends"], body.extend_days, mid))
            c.execute("select log('member.changed', %s, %s)", (m["room_id"], Jsonb({"email": m["email"], **body.model_dump(exclude_none=True)})))
        return {"ok": True}

    @app.get("/api/rooms/{rid}/people")
    def people(rid: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            need(c, None, rid)
            rows = c.execute("""
                select m.id, a.name, a.email, o.name as org, g.id as group_id, g.name as "group", m.status,
                       m.invited_at, m.terms_accepted_at, coalesce(m.access_ends_at, g.access_ends_at) as access_ends_at,
                       (select max(vs.started_at) from view_session vs join file f on f.id = vs.file_id where vs.account_id = a.id and f.room_id = g.room_id) as last_opened,
                       (select count(distinct vs.file_id) from view_session vs join file f on f.id = vs.file_id where vs.account_id = a.id and f.room_id = g.room_id) as documents_opened
                from membership m join account a on a.id = m.account_id join org o on o.id = a.org_id join room_group g on g.id = m.group_id
                where g.room_id = %s and m.status <> 'removed' order by g.name, o.name, a.name""", (rid,)).fetchall()
            if not can(c, "oversight.activity"):
                for x in rows:
                    x["last_opened"] = x["documents_opened"] = None
            return rows

    # ------------------------------------------------------------------ uploads and publishing
    def receive(file: UploadFile, tmp: str) -> tuple[Path, int]:
        src, size = Path(tmp) / "upload", 0
        with src.open("wb") as out:
            while chunk := file.file.read(1 << 20):
                size += len(chunk)
                if size > settings.max_upload:
                    raise HTTPException(413, "The file is larger than 200 MB")
                out.write(chunk)
        return src, size

    def current_pdf(c, file_id: str, tmp: str) -> tuple[Path, dict]:
        """Decrypt the current version of a file into tmp. Staff only, checked by the caller."""
        f = one(c, """select f.id, f.room_id, f.name, f.version, fv.storage_key, fv.wrapped_key, fv.aad
                      from file f join file_version fv on fv.file_id = f.id and fv.version = f.version
                      where f.id = %s and f.status not in ('removed', 'blocked', 'checking')""", (file_id,))
        path = Path(tmp) / "current.pdf"
        path.write_bytes(warm.plain(store, master, f["storage_key"], f["wrapped_key"], f["aad"]))     # prepared by a warm-up when there was one
        return path, f

    def check_report(report: pipeline.Report) -> Jsonb:
        return Jsonb(report.as_json())

    def record_gate(c, file_id: str, version: int, report: pipeline.Report) -> None:
        gate.record_gate(c, store, master, file_id, version, report)

    def sheet_layout(src: Path, report: pipeline.Report, name: str, tmp: str):
        """For a spreadsheet: its layout from the document service, for the sheet viewer (sheet_api.py).
        The same bytes the PDF was made from are read (a CSV after it was made UTF-8). A spreadsheet
        that cannot be read this way is still shown as pages; the report says so."""
        if not report.converted or report.kind not in sheet_api.SHEET_KINDS:
            return None
        feed = Path(tmp) / "text.utf8" if pipeline.family_of(report.kind) == "text" else src
        built = sheet_api.build_layout(feed, report.kind, name, Path(tmp), spool)
        if built is None:
            report.notes.append("Shown as pages, not as a sheet: the workbook is too large or could not be read cell by cell")
        else:
            if report.notes and report.notes[0].startswith("Turned into pages from a"):
                report.notes[0] = f"Shown as a spreadsheet, read from the {pipeline.label_of(report.kind)}"
            wider = sum(len(s["widened"]) for s in built[1]["sheets"])
            if wider:
                report.notes.append(f"{wider} narrow {'column is' if wider == 1 else 'columns are'} drawn a little wider so nothing in {'it' if wider == 1 else 'them'} is cut off")
        return built

    def new_version(uid: str, file_id: str, src: Path, name: str, tmp: str, source: str, note: str, after=None, made: dict | None = None,
                    timing: dict | None = None) -> dict:
        """Check a file made here (a redaction) like any upload, store it encrypted and make it the
        current version. Uploads do not come here: they go through the background stages.
        `made` gets the new storage key and the clean bytes, for the caller to prepare pages from."""
        try:
            report, clean = pipeline.process(src, name, Path(tmp), spool, clamd=settings.clamd_socket, timing=timing)
        except pipeline.Blocked as b:
            raise HTTPException(400, f"The new version was not added: {b}") from None
        t = time.perf_counter()
        key = f"files/{file_id}/{secrets.token_hex(8)}.pdf"
        data = clean.read_bytes()
        wrapped, blob = encrypt_bytes(data, master, key)      # bound to its own storage key
        store.put(key, blob)
        if timing is not None:
            timing["store"] = time.perf_counter() - t
        t = time.perf_counter()
        if made is not None:
            made.update(key=key, wrapped=wrapped, data=data)
        with db.tx(uid) as c:
            v = c.execute("select add_version(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) as v",
                          (file_id, report.pages, src.stat().st_size, bytes.fromhex(report.sha256), key, wrapped, key,
                           check_report(report), source, note or None)).fetchone()["v"]
            record_gate(c, file_id, v, report)
            if after is not None:
                after(c, v)                  # in the same transaction: a redaction's audit rows (redact_apply)
        if timing is not None:
            timing["db"] = time.perf_counter() - t
        return {"version": v, "pages": report.pages, "kind": report.kind, "converted": report.converted}

    # ---- uploads: stored in parts and returned at once; the checks run as background jobs (dataroom/worker.py)
    PART = settings.part_size

    def refuse_by_name(name: str) -> None:
        """A type we never accept is refused before a single part is sent."""
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if ext in pipeline.ARCHIVE_EXT:
            raise HTTPException(400, pipeline.ARCHIVE_REFUSED)
        if ext not in pipeline.TYPES:
            raise HTTPException(400, pipeline.REFUSED.get(ext) or f".{ext or '?'} files are not accepted. {pipeline.ACCEPTED_HINT}")

    def parts_of(size: int) -> int:
        return max(1, -(-size // PART))

    def declared_mime(body: "UploadIn | None", mime: str | None) -> str | None:
        got = (body.mime if body else mime) or ""
        return got.strip()[:200] or None

    def begin_file(uid: str, fid: str, name: str, size: int, body: "UploadIn | None" = None, mime: str | None = None) -> dict:
        if not 0 < size <= settings.max_upload:
            raise HTTPException(413, f"The file is larger than {settings.max_upload // (1024 * 1024)} MB" if size else "The file is empty")
        refuse_by_name(name)
        with db.tx(uid) as c:               # the database decides whether this person may add to this folder
            folder = one(c, "select room_id from folder where id = %s and removed_at is null", (fid,))
            staff = c.execute("select is_staff() as ok").fetchone()["ok"]
            if staff:
                need(c, "files.upload", folder["room_id"])
                if body and body.publish:
                    need(c, "files.publish", folder["room_id"])
                if body and body.notify:
                    need(c, "files.share", folder["room_id"])
            fid = str(c.execute("select upload_target(%s) as id", (fid,)).fetchone()["id"])    # a portfolio company's month folder
            file_id = str(c.execute("insert into file (room_id, folder_id, name, kind, bytes, uploaded_by) values (%s, %s, %s, %s, %s, me()) returning id",
                                    (folder["room_id"], fid, name, name.rsplit(".", 1)[-1].lower()[:10], size)).fetchone()["id"])
            if body and body.duplicate_of:
                # kept although the same file is in the room: recorded only when the uploader can see that file
                same = c.execute("select id from file where id = %s and room_id = %s and status <> 'removed'",
                                 (body.duplicate_of, folder["room_id"])).fetchone()
                if same:
                    c.execute("select log('file.duplicate_kept', %s, %s)",
                              (folder["room_id"], Jsonb({"file": file_id, "name": name, "same_as": str(same["id"])})))
            up = c.execute("""insert into upload (file_id, room_id, account_id, kind, name, bytes, part_size, parts, then_publish, then_notify, notify_note,
                                                  declared_mime)
                              values (%s, %s, me(), 'file', %s, %s, %s, %s, %s, %s, %s, %s) returning id""",
                           (file_id, folder["room_id"], name, size, PART, parts_of(size), bool(staff and body and body.publish),
                            bool(staff and body and body.notify), (body.notify_note or None) if staff and body else None,
                            declared_mime(body, mime))).fetchone()["id"]
        return {"upload_id": str(up), "id": file_id, "folder_id": fid, "part_size": PART, "parts": parts_of(size), "stage": "uploading"}

    def begin_version(uid: str, file_id: str, name: str, size: int, note: str = "", body: "UploadIn | None" = None,
                      mime: str | None = None) -> dict:
        if not 0 < size <= settings.max_upload:
            raise HTTPException(413, f"The file is larger than {settings.max_upload // (1024 * 1024)} MB" if size else "The file is empty")
        refuse_by_name(name)
        with db.tx(uid) as c:
            staff_only(c)
            f = one(c, "select room_id from file where id = %s and status not in ('removed', 'blocked', 'checking')", (file_id,))
            need(c, "files.upload", f["room_id"])
            if body and body.notify:
                need(c, "files.share", f["room_id"])
            up = c.execute("""insert into upload (file_id, room_id, account_id, kind, name, bytes, part_size, parts, note, then_notify, notify_note,
                                                  declared_mime)
                              values (%s, %s, me(), 'version', %s, %s, %s, %s, %s, %s, %s, %s) returning id""",
                           (file_id, f["room_id"], name, size, PART, parts_of(size), (note or "").strip()[:300] or None,
                            bool(body and body.notify), (body.notify_note or None) if body else None,
                            declared_mime(body, mime))).fetchone()["id"]
        return {"upload_id": str(up), "id": file_id, "part_size": PART, "parts": parts_of(size), "stage": "uploading"}

    def put_part(uid: str, upload_id: str, n: int, data: bytes) -> dict:
        with db.tx(uid) as c:
            up = c.execute("select id, bytes, parts, part_size, stage from upload where id = %s and account_id = me()", (upload_id,)).fetchone()
            if not up:
                raise HTTPException(404, "Not found")
            # the stored id, never the path as typed: an upper-case or brace-form id would put the part under a
            # key the assembler never reads, and bind its encryption to that spelling
            upload_id = str(up["id"])
            if up["stage"] != "uploading":
                raise HTTPException(409, "This upload is already complete")
            if not 0 <= n < up["parts"]:
                raise HTTPException(400, "There is no such part")
            want = up["part_size"] if n < up["parts"] - 1 else up["bytes"] - up["part_size"] * (up["parts"] - 1)
            if len(data) != want:
                raise HTTPException(400, f"Part {n} should be {want} bytes")
            key = f"uploads/{upload_id}/{n}"
            wrapped, blob = encrypt_bytes(data, master, key)
            store.put(key, blob)
            c.execute("""insert into upload_part (upload_id, n, bytes, wrapped_key) values (%s, %s, %s, %s)
                         on conflict (upload_id, n) do update set bytes = excluded.bytes, wrapped_key = excluded.wrapped_key, received_at = now()""",
                      (upload_id, n, len(data), wrapped))
        return {"ok": True}

    def complete(uid: str, upload_id: str) -> str:
        with db.tx(uid) as c:
            try:
                with c.transaction():
                    return c.execute("select upload_complete(%s) as st", (upload_id,)).fetchone()["st"]
            except psycopg.errors.InvalidParameterValue as e:
                raise HTTPException(409, own_message(e, "That cannot be done now")) from None
            except psycopg.errors.InsufficientPrivilege:
                raise HTTPException(404, "Not found") from None

    def upload_state(c, upload_id: str) -> dict:
        u = one(c, """select u.id, u.file_id, u.kind, u.name, u.bytes, u.parts, u.part_size, u.stage, u.reason, u.version,
                             u.created_at, u.stage_at, u.finished_at, u.then_publish, u.then_notify,
                             (select coalesce(array_agg(p.n order by p.n), '{}') from upload_part p where p.upload_id = u.id) as received,
                             f.status as file_status, f.block_reason, f.pages, f.version as file_version,
                             case when u.stage = 'ready' then f.check_report end as report, u.hold, is_staff() as staff
                      from upload u left join file f on f.id = u.file_id where u.id = %s""", (upload_id,))
        u["received"] = list(u["received"] or [])
        return scanner_api.mask_upload(u, bool(u.pop("staff")))

    def whole(uid: str, file: UploadFile, tmp: str, begin) -> dict:
        """The one-request upload (scripts, older pages): the same parts and background stages as the
        chunked upload, sent from here. Returns as soon as the bytes are stored."""
        src, size = receive(file, tmp)
        info = begin(size)
        with src.open("rb") as f:
            for n in range(info["parts"]):
                put_part(uid, info["upload_id"], n, f.read(info["part_size"]))
        stage = complete(uid, info["upload_id"])
        return {**info, "status": "checking", "stage": stage}

    @app.post("/api/folders/{fid}/uploads")
    def upload_begin(fid: str, body: "UploadIn", uid: str = Depends(user)):
        """Start an upload: the file appears at once (greyed until ready), parts follow."""
        return begin_file(uid, fid, Path(body.name).name[:200] or "file", body.bytes, body)

    @app.post("/api/files/{file_id}/uploads")
    def upload_version_begin(file_id: str, body: "UploadIn", uid: str = Depends(user)):
        """Start uploading a new version. Readers keep the current one until the new one is ready."""
        return begin_version(uid, file_id, Path(body.name).name[:200] or "file", body.bytes, body.note or "", body)

    @app.put("/api/uploads/{upload_id}/parts/{n}")
    async def upload_part(upload_id: str, n: int, request: Request, uid: str = Depends(user)):
        """One part, at most the part size. Sending a part again replaces it (resume after a dropped connection)."""
        data, cap = bytearray(), PART + 1
        async for chunk in request.stream():
            data += chunk
            if len(data) > cap:
                raise HTTPException(413, "The part is too large")
        return await run_in_threadpool(put_part, uid, upload_id, n, bytes(data))

    @app.post("/api/uploads/{upload_id}/complete")
    def upload_done(upload_id: str, uid: str = Depends(user)):
        """Every part is in: the checks start in the background. Returns at once."""
        stage = complete(uid, upload_id)
        with db.tx(uid) as c:
            return upload_state(c, upload_id) | {"stage": stage}

    @app.get("/api/uploads/{upload_id}")
    def upload_get(upload_id: str, uid: str = Depends(user)):
        """Where an upload is: which parts arrived (to resume), and its stage."""
        with db.tx(uid) as c:
            return upload_state(c, upload_id)

    @app.get("/api/uploads")
    def uploads_get(ids: str = "", uid: str = Depends(user)):
        """Several uploads at once, for the uploads panel."""
        wanted = [x for x in ids.split(",") if re.fullmatch(r"[0-9a-f-]{36}", x)][:100]
        with db.tx(uid) as c:
            rows = c.execute("""select u.id, u.file_id, u.room_id, u.kind, u.name, u.bytes, u.stage, u.reason, u.version, u.stage_at,
                                       u.then_publish, u.then_notify,
                                       (select count(*) from upload_part p where p.upload_id = u.id) as received, u.hold
                                from upload u where u.id = any(%s::uuid[])""", (wanted,)).fetchall()
            staff = bool(c.execute("select is_staff() as ok").fetchone()["ok"])
            return [scanner_api.mask_upload(r, staff) for r in rows]

    # ---- duplicates: the same file, or the same name in the folder, already in the room
    def free_name(name: str, taken: set[str]) -> str:
        """The name with " (1)", " (2)" ... before its extension, as Drive and Windows do, not taken yet."""
        if name.lower() not in taken:
            return name
        stem, ext = (name.rsplit(".", 1)[0], "." + name.rsplit(".", 1)[1]) if "." in name.strip(".") else (name, "")
        n = 1
        while f"{stem} ({n}){ext}".lower() in taken:
            n += 1
        return f"{stem} ({n}){ext}"[:200]

    @app.post("/api/rooms/{rid}/uploads/check")
    def upload_check(rid: str, body: TwinsIn, uid: str = Depends(user)):
        """Before an upload: which of these files are already in the room byte for byte (by the sha256 of
        the file as sent, which is what file.sha256 holds), and which have the same name in the folder
        they go to. Read as the person asking: row-level security decides which files exist for them, so
        a file they cannot see is never named, counted or hinted at, and the free name for "keep both"
        is worked out from the names they can see. Never blocks anything: the page asks the person."""
        with db.tx(uid) as c:
            folders = {str(r["id"]) for r in c.execute("select id from folder where room_id = %s and removed_at is null", (rid,)).fetchall()}
            if not folders:
                raise HTTPException(404, "Not found")
            shas = sorted({i.sha256 for i in body.items if i.sha256})
            # file.sha256 is main's current version as sent. Someone outside Surge whose line on a file is not
            # main (a branch, or held) must never learn whether their upload equals it: that would confirm
            # what their branch hides. Such a file is left out of the comparison for them (043).
            same = c.execute("""select id, name, folder_id, encode(sha256, 'hex') as sha from file
                                where room_id = %s and sha256 = any(%s) and status not in ('removed', 'blocked', 'checking')
                                  and (not lined or is_staff() or (my_line(id)).rendition_id = main_rendition())
                                order by coalesce(updated_at, created_at) desc""",
                             (rid, [bytes.fromhex(x) for x in shas])).fetchall() if shas else []
            targets = sorted({i.folder_id for i in body.items if i.folder_id in folders})
            here = c.execute("""select id, name, folder_id, status from file where folder_id = any(%s::uuid[]) and status <> 'removed'
                                order by created_at""", (targets,)).fetchall() if targets else []
            paths = folder_paths(c, [rid])
        by_sha: dict[str, list] = {}
        for f in same:
            by_sha.setdefault(f["sha"], []).append(f)
        names: dict[str, dict[str, dict]] = {}
        for f in here:
            names.setdefault(str(f["folder_id"]), {}).setdefault(f["name"].lower(), f)
        path = lambda f: " / ".join(paths.get(str(f["folder_id"]), []) + [f["name"]])     # noqa: E731 - visible folders only
        out = []
        for i in body.items:
            in_folder = names.get(i.folder_id, {}) if i.folder_id in folders else {}
            twin = in_folder.get(i.name.lower())
            # the closest first: the same name in the same folder, then the same folder, then the newest elsewhere
            near = sorted(by_sha.get(i.sha256 or "", []), key=lambda f: (str(f["folder_id"]) != i.folder_id or f["name"].lower() != i.name.lower(),
                                                                          str(f["folder_id"]) != i.folder_id))
            out.append({
                "same": [{"id": f["id"], "name": f["name"], "path": path(f), "folder_id": f["folder_id"]} for f in near[:5]],
                "same_name": {"id": twin["id"], "name": twin["name"], "can_version": twin["status"] not in ("checking", "blocked")} if twin else None,
                "free_name": free_name(i.name, set(in_folder)),
            })
        return {"items": out}

    @app.patch("/api/uploads/{upload_id}")
    def upload_when_ready(upload_id: str, body: "WhenReadyIn", uid: str = Depends(user)):
        """Staff: publish, and tell people outside Surge, as soon as this upload is ready."""
        with db.tx(uid) as c:
            try:
                with c.transaction():
                    c.execute("select upload_when_ready(%s, %s, %s, %s)", (upload_id, body.publish, body.notify, body.notify_note))
            except psycopg.errors.InvalidParameterValue as e:
                raise HTTPException(409, own_message(e, "That cannot be done now")) from None
            except psycopg.errors.InsufficientPrivilege:
                raise HTTPException(403, "Your role cannot do this") from None
            return upload_state(c, upload_id)

    @app.delete("/api/uploads/{upload_id}")
    def upload_cancel(upload_id: str, uid: str = Depends(user)):
        """The uploader stops an upload that is still sending. A new file goes with it."""
        with db.tx(uid) as c:
            try:
                with c.transaction():
                    c.execute("select upload_cancel(%s)", (upload_id,))
            except psycopg.errors.InvalidParameterValue as e:
                raise HTTPException(409, own_message(e, "That cannot be done now")) from None
            except psycopg.errors.InsufficientPrivilege:
                raise HTTPException(404, "Not found") from None
        store.delete_prefix(f"uploads/{uuid.UUID(upload_id)}")
        return {"ok": True}

    @app.post("/api/uploads/{upload_id}/retry")
    def upload_retry(upload_id: str, uid: str = Depends(user)):
        """Run a failed upload's stages again. Staff who can upload in that room."""
        with db.tx(uid) as c:
            staff_only(c)
            try:
                with c.transaction():
                    c.execute("select upload_retry(%s)", (upload_id,))
            except psycopg.errors.InvalidParameterValue as e:
                raise HTTPException(409, own_message(e, "That cannot be done now")) from None
            except psycopg.errors.InsufficientPrivilege:
                raise HTTPException(403, PERM_MSG["files.upload"]) from None
            return upload_state(c, upload_id)

    @app.post("/api/folders/{fid}/files")
    def upload(fid: str, file: UploadFile, uid: str = Depends(user)):
        name = Path(file.filename or "file").name[:200]
        with tempfile.TemporaryDirectory() as tmp:
            return whole(uid, file, tmp, lambda size: begin_file(uid, fid, name, size, mime=file.content_type))

    @app.patch("/api/files/{file_id}")
    def file_update(file_id: str, body: FilePatch, uid: str = Depends(user)):
        """Rename a file, or move it to another folder of the same room (how an upload is accepted)."""
        with db.tx(uid) as c:
            staff_only(c)
            f = one(c, "select room_id, name, status from file where id = %s", (file_id,))
            need(c, "files.upload", f["room_id"])
            if body.name:
                c.execute("update file set name = %s where id = %s", (body.name, file_id))
            if body.folder_id:
                one(c, "select 1 as ok from folder where id = %s and room_id = %s", (body.folder_id, f["room_id"]))
                # a moved file is never public in its new folder until someone publishes it there
                c.execute("update file set folder_id = %s, status = case when status in ('review', 'published') then 'unpublished' else status end where id = %s",
                          (body.folder_id, file_id))
            c.execute("select log('file.changed', %s, %s)", (f["room_id"], Jsonb({"file": file_id, "name": f["name"], **body.model_dump(exclude_none=True)})))
        return {"ok": True}

    @app.delete("/api/files/{file_id}")
    def file_remove(file_id: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            staff_only(c)
            need_on(c, "files.delete", "file", file_id)
            f = one(c, "update file set status = 'removed' where id = %s returning room_id, name", (file_id,))
            c.execute("select log('file.removed', %s, %s)", (f["room_id"], Jsonb({"file": file_id, "name": f["name"]})))
        return {"ok": True}

    @app.post("/api/files/{file_id}/versions")
    def version_upload(file_id: str, file: UploadFile, note: str = Form("", max_length=300), uid: str = Depends(user)):
        """Replace a file with a new upload. Comments, access and history stay with the file. The new
        version goes through the same background stages and becomes current only when it is ready."""
        name = Path(file.filename or "file").name[:200]
        with tempfile.TemporaryDirectory() as tmp:
            return whole(uid, file, tmp, lambda size: begin_version(uid, file_id, name, size, note, mime=file.content_type))

    @app.get("/api/files/{file_id}/versions")
    def versions(file_id: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            need_on(c, None, "file", file_id)
            # who, how (source, restored_from) and when; a redaction's boxes ([page, x, y, w, h]) for staff, so
            # main's Version history can outline what each redaction changed (branch screens, Package J)
            return c.execute("""select fv.version, fv.pages, fv.bytes, fv.source, fv.note, fv.created_at, a.name as by, fv.created_by as by_id,
                                       fv.restored_from,
                                       (select count(*) from marked_copy m where m.file_id = fv.file_id and m.version = fv.version and m.account_id is not null) as copies_given,
                                       coalesce((select json_agg(json_build_array(r.page, r.x, r.y, r.w, r.h) order by r.id) from redaction_box r
                                                 where r.file_id = fv.file_id and r.version = fv.version), '[]'::json) as boxes
                                from file_version fv left join account a on a.id = fv.created_by
                                where fv.file_id = %s order by fv.version desc""", (file_id,)).fetchall()

    def text_source(c, file_id: str) -> dict:
        """The current version and the PDF to look for words in: its text source (its scanned pages with an
        OCR text layer, migration 025) when it has one, else the version itself. Staff only, checked by the
        caller. Also says how far reading the version has got, so the viewer can explain a scan with no words yet."""
        f = one(c, """select f.id, f.room_id, f.name, f.version, f.pages, fv.storage_key, fv.wrapped_key, fv.aad
                      from file f join file_version fv on fv.file_id = f.id and fv.version = f.version
                      where f.id = %s and f.status not in ('removed', 'blocked', 'checking')""", (file_id,))
        t = c.execute("""select status, ocr_pages, ocr_missing, ocr_storage_key, ocr_wrapped_key, ocr_aad
                         from file_text where file_id = %s and version = %s and rendition_id is null""", (file_id, f["version"])).fetchone()
        f["text"] = {"status": t["status"] if t else "queued", "ocr_pages": t["ocr_pages"] if t else [],
                     "waiting": t["ocr_missing"] if t else []}
        f["src"] = ((t["ocr_storage_key"], t["ocr_wrapped_key"], t["ocr_aad"]) if t and t["ocr_storage_key"]
                    else (f["storage_key"], f["wrapped_key"], f["aad"]))
        return f

    def text_bytes(f: dict) -> bytes:
        return warm.plain(store, master, *f["src"])

    @app.post("/api/files/{file_id}/redact/find")
    def redact_find(file_id: str, body: FindIn, uid: str = Depends(user)):
        """Where a word or phrase appears in the current version, as boxes to redact. Scanned pages are
        searched in their OCR text, with boxes from the full font height so they cover the ink."""
        with db.tx(uid) as c:
            staff_only(c)
            need_on(c, "files.redact", "file", file_id)
            f = text_source(c, file_id)
        hits = redact.find(text_bytes(f), body.text, loose_pages=set(f["text"]["ocr_pages"]))
        return {"boxes": [vars(b) for b in hits], "pages": sorted({b.page for b in hits}), "text": f["text"]}

    @app.get("/api/files/{file_id}/redact/text/{n}")
    def redact_text(file_id: str, n: int, uid: str = Depends(user)):
        """Where each character sits on one page of the current version, for selecting text to redact.
        Kept for a while once worked out (warm.layout), and worked out ahead when Redact opens."""
        with db.tx(uid) as c:
            staff_only(c)
            need_on(c, "files.redact", "file", file_id)
            f = text_source(c, file_id)
        loose = n in f["text"]["ocr_pages"]
        try:
            return warm.layout(f["src"], n, loose, lambda: redact.text_layout(text_bytes(f), n, loose=loose))
        except ValueError:
            raise HTTPException(404, "Not found") from None

    WARM_LAYOUT_PAGES = 60          # text layouts worked out ahead when Redact opens; later pages are worked out when shown

    @app.post("/api/files/{file_id}/redact/warm")
    def redact_warm(file_id: str, uid: str = Depends(user)):
        """Redact was opened, or is about to be (the pointer is on the button). Prepares, in the background,
        what Find, selecting text and Apply will need: the current version decrypted and the text layout of
        its pages (warm.py). Checked exactly as those routes are: staff with Redact in the file's room.
        Answers only the version number, which the viewer already has."""
        with db.tx(uid) as c:
            staff_only(c)
            need_on(c, "files.redact", "file", file_id)
            f = text_source(c, file_id)
        ocr = set(f["text"]["ocr_pages"])

        def prepare():
            warm.plain(store, master, f["storage_key"], f["wrapped_key"], f["aad"])
            src = text_bytes(f)
            pages = min(f["pages"] or 0, WARM_LAYOUT_PAGES)
            for n, lay in redact.text_layouts(src, range(1, pages + 1), ocr, skip=lambda n: warm.has_layout(f["src"], n, n in ocr)):
                warm.layout(f["src"], n, n in ocr, lambda lay=lay: lay)
        warm.background(("redact", f["src"][0]), prepare)
        return {"ok": True, "version": f["version"]}

    def prepare_pages(key: str, data: bytes, pages: list[int], widths: list[int]) -> None:
        """A version just made: its clean renders of the pages that changed, at the widths the viewer
        draws at and at the copies' width, so the first look at them only has to add the person's marks."""
        def run():
            for n in pages[:6]:
                for w in widths:
                    copies.clean_render(key, lambda: data, n, w)
        warm.background(("pages", key), run)

    PREPARING = {"status": "preparing", "session_id": None, "copy_status": "preparing", "pages_done": 0, "pages": None}

    def open_visit(uid: str, file_id: str, request: Request) -> dict | JSONResponse:
        """Start a visit. Gives the person their marked copy (see db/migrations/002_copies.sql), of what
        they are served: main, or their branch's rendition (042). Someone held, or whose branch has nothing
        built yet, gets 202 "preparing" and no visit: never main in its place."""
        with db.tx(uid) as c:
            row = one(c, "select * from open_document(%s, %s, %s)",
                      (file_id, _ip(request), request.headers.get("user-agent", "")[:300]))
            if row["session_id"] is None:
                return JSONResponse(PREPARING, status_code=202)
            if row["copy_status"] == "evicted":     # their copy left the cache (copycache.py): built again, page 1 first
                row = {**row, "copy_status": c.execute("select copy_rebuild(%s) as s", (row["copy_id"],)).fetchone()["s"]}
            # a file with lines may be served from a rendition: its page count is the visit's (session_copy);
            # any other file is main for everyone, so the file's own count, as before (no extra access check)
            pages = c.execute("select case when lined then (select s.pages from session_copy(%s) s) else pages end as pages from file where id = %s",
                              (row["session_id"], file_id)).fetchone()
            notice = c.execute("select * from open_notice_due(%s)", (row["session_id"],)).fetchone()
            # outside people given Edit edit Word, Excel and PowerPoint in the Office editor; everyone else reads the
            # marked copy here, like any other file (013_office_editors_only.sql)
            office = c.execute("select case when not is_staff() and my_file_can_edit(%s) then file_office_kind(%s) end as k",
                               (file_id, file_id)).fetchone()["k"]
            as_sheet = c.execute("select 1 from session_sheet(%s)", (row["session_id"],)).fetchone() is not None
        with db.tx(uid) as c:                    # folder and room alerts ("email me when someone opens a file")
            send_alerts(c, file_id, "open")
        if notice:                               # "notify me when someone opens it" (the file's Share settings)
            mailer.send(notice["notify_email"], f"{notice['person_name']} opened {notice['file_name']}",
                        f"{notice['person_name']} ({notice['person_org']}, {notice['person_email']}) opened {notice['file_name']} "
                        f"in {notice['room_name']}.\n\nYou asked to be told when someone outside Surge opens this file. "
                        "You get at most one email per person per file every 12 hours. Turn it off in the file's Share settings.")
        # "sheet": the viewer draws this file as a spreadsheet from tiles (sheet_api.py) instead of pages
        # page_rate: the viewer fetches pages ahead of the reader only within this limit (record_fetch), so never into a 429
        return {**row, "pages": pages["pages"] if pages else None, "office": office, "sheet": as_sheet, "page_rate": cfg.get()["page_rate"]}

    @app.post("/api/files/{file_id}/redact")
    def redact_apply(file_id: str, body: RedactIn, request: Request, response: Response, uid: str = Depends(user)):
        """Make a new version with the boxes removed for good. The old version stays stored for Surge only,
        because copies already given out were made from them. Each box's reason (a suggestion's category,
        or manual) and a keyed hash of what it covered are kept for Surge's audit (redaction_box), and the
        activity log gets one entry with the count per reason. Never the text itself.

        With `open`, the new version is also opened for the person (as POST /open does), which the viewer
        would ask for next anyway; with `widths`, the redacted pages are drawn at those widths at once.
        The steps' times go back in Server-Timing."""
        bad = sorted({b.reason for b in body.boxes} - REASONS)
        if bad:
            raise HTTPException(400, f"Unknown reason {bad[0]}")
        timing: dict[str, float] = {}
        t = time.perf_counter()
        with tempfile.TemporaryDirectory() as tmp:
            with db.tx(uid) as c:
                staff_only(c)
                need_on(c, "files.redact", "file", file_id)
                pdf, f = current_pdf(c, file_id, tmp)
            if body.version is not None and body.version != f["version"]:
                raise HTTPException(409, "This document has a newer version than the one you marked. Open it again and redo the redaction there.")
            timing["read"], t = time.perf_counter() - t, time.perf_counter()
            out = Path(tmp) / "redacted.pdf"
            try:
                pages = redact.apply(pdf, [redact.Box(b.page, b.x, b.y, b.w, b.h) for b in body.boxes], out)
            except ValueError as e:
                raise HTTPException(400, str(e)) from None
            timing["apply"] = time.perf_counter() - t
            note = (body.note or "").strip() or f"Redacted {len(body.boxes)} {'area' if len(body.boxes) == 1 else 'areas'} on {'page' if len(pages) == 1 else 'pages'} {', '.join(map(str, pages))}"
            reasons: dict[str, int] = {}
            for b in body.boxes:
                reasons[b.reason] = reasons.get(b.reason, 0) + 1

            def audit(c, v):
                with c.cursor() as cur:
                    cur.executemany("""insert into redaction_box (file_id, version, page, x, y, w, h, reason, text_hash)
                                       values (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                                    [(file_id, v, b.page, b.x, b.y, b.w, b.h, b.reason, bytes.fromhex(b.th) if b.th else None) for b in body.boxes])
                c.execute("select log('file.redacted', %s, %s)", (f["room_id"], Jsonb({"file": file_id, "name": f["name"], "version": v,
                                                                                         "areas": len(body.boxes), "pages": pages, "reasons": reasons})))
                # an add-on to the version it was made from (059, derive.py): this PDF can be dropped and made again,
                # byte for byte, from that version and these boxes, once the cache sweep has proved it
                derive.adopt_new(c, file_id, v, f["version"], made["data"])
            made: dict = {}
            res = new_version(uid, file_id, out, Path(f["name"]).stem + ".pdf", tmp, "redaction", note, after=audit, made=made, timing=timing)   # a redaction is always a PDF, whatever the file started as
        warm.keep_plain(made["key"], made["wrapped"], made["data"])
        prepare_pages(made["key"], made["data"], pages, list(dict.fromkeys([w for w in body.widths if copies.on_ladder(w)] + [copies.WIDTH])))   # in the viewer's order: the width it shows first
        result = {**res, "redacted_pages": pages}
        if body.open:
            t = time.perf_counter()
            result["visit"] = open_visit(uid, file_id, request)
            timing["open"] = time.perf_counter() - t
        response.headers["Server-Timing"] = ", ".join(f"{k};dur={v * 1000:.0f}" for k, v in timing.items())
        return result

    # ---- redaction suggestions (dataroom/suggest.py, db/migrations/030_redaction_suggestions.sql)
    def hkey(*parts) -> bytes:
        """A keyed hash, so a stored rejection or audit row never holds the text it is about, and a short
        or guessable text (a 9-digit number) cannot be found by hashing guesses without the server's key."""
        return hmac.new(settings.mark_key, "\x1f".join(map(str, ("vdr-redact",) + parts)).encode(), hashlib.sha256).digest()

    @app.post("/api/files/{file_id}/redact/suggest")
    def redact_suggest(file_id: str, uid: str = Depends(user)):
        """Suggested boxes for the current version, from its stored page text and word positions. Staff who
        can redact in the room only. Nothing is stored or changed: the viewer shows them, and only boxes the
        person accepts are ever sent to Apply."""
        started = time.perf_counter()
        with db.tx(uid) as c:
            staff_only(c)
            need_on(c, "files.redact", "file", file_id)
            f = one(c, "select id, room_id, version from file where id = %s and status not in ('removed', 'blocked', 'checking')", (file_id,))
            t = c.execute("select status, ocr_pages, ocr_missing from file_text where file_id = %s and version = %s and rendition_id is null",
                          (file_id, f["version"])).fetchone()
            rows = c.execute("""select page, body, words, boxes, aspect, source from doc_chunk
                                where file_id = %s and version = %s and rendition_id is null order by page""", (file_id, f["version"])).fetchall()
            terms = [r["term"] for r in c.execute("select term from redact_term where room_id = %s order by added_at", (f["room_id"],))]
            # the room's outside people: their full names are names wherever they appear
            people = [r["name"] for r in c.execute("""select distinct a.name from membership m join account a on a.id = m.account_id
                                                      join room_group g on g.id = m.group_id
                                                      where g.room_id = %s and m.status <> 'removed' and not a.is_staff""", (f["room_id"],))
                      if r["name"] and len(r["name"].split()) >= 2 and "@" not in r["name"]]
            rejected = {bytes(r["key"]) for r in c.execute("select key from redact_rejection where file_id = %s", (file_id,))}
        read = time.perf_counter()
        pages = [suggest.Page(r["page"], r["body"], list(r["words"]), [float(v) for v in r["boxes"]], float(r["aspect"]), r["source"]) for r in rows]
        found = suggest.suggest(pages, terms, people)
        items = []
        for sg in found:
            j = sg.as_json()
            key = hkey("reject", sg.kind, sg.page, sg.norm)
            j.update(key=key.hex(), th=hkey("text", sg.norm).hex(), rejected=key in rejected)
            items.append(j)
        status = t["status"] if t else "queued"
        return {"version": f["version"], "items": items, "terms": terms,
                "kinds": [{"kind": k, "label": label, "group": g, "validated": k in suggest.VALIDATED} for k, label, g in suggest.KINDS],
                "text": {"status": status, "ocr_pages": t["ocr_pages"] if t else [], "waiting": t["ocr_missing"] if t else [],
                         "read": len(rows)},
                "seconds": {"database": round(read - started, 3), "detect": round(time.perf_counter() - read, 3)}}

    @app.post("/api/files/{file_id}/redact/rejections")
    def redact_reject(file_id: str, body: RejectIn, uid: str = Depends(user)):
        """Remember suggestions rejected on this file (by keyed hash, never the text), or forget them again (undo, Show rejected)."""
        with db.tx(uid) as c:
            staff_only(c)
            need_on(c, "files.redact", "file", file_id)
            with c.cursor() as cur:
                if body.reject:
                    cur.executemany("""insert into redact_rejection (file_id, key, kind, page) values (%s, %s, %s, %s)
                                       on conflict (file_id, key) do nothing""",
                                    [(file_id, bytes.fromhex(r.key), r.kind, r.page) for r in body.reject])
                if body.restore:
                    cur.execute("delete from redact_rejection where file_id = %s and key = any(%s)", (file_id, [bytes.fromhex(k) for k in body.restore]))
        return {"ok": True}

    @app.get("/api/rooms/{rid}/redact/terms")
    def redact_terms(rid: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            need(c, "files.redact", rid)
            return c.execute("""select t.id, t.term, a.name as added_by, t.added_at from redact_term t left join account a on a.id = t.added_by
                                where t.room_id = %s order by t.added_at""", (rid,)).fetchall()

    @app.post("/api/rooms/{rid}/redact/terms")
    def redact_term_add(rid: str, body: TermIn, uid: str = Depends(user)):
        """A word or phrase of the room's own (a target's real name, a customer, a codename), suggested in every file
        of the room. The activity log says a term was added, not which."""
        term = " ".join(body.term.split())
        if len(term) < 2:
            raise HTTPException(400, "A term needs at least two characters")
        with db.tx(uid) as c:
            need(c, "files.redact", rid)
            row = c.execute("""insert into redact_term (room_id, term) values (%s, %s)
                               on conflict (room_id, lower(term)) do nothing returning id""", (rid, term)).fetchone()
            if row:
                c.execute("select log('redact.term_added', %s, '{}'::jsonb)", (rid,))
            else:
                row = one(c, "select id from redact_term where room_id = %s and lower(term) = lower(%s)", (rid, term))
        return {"id": row["id"], "term": term}

    @app.delete("/api/rooms/{rid}/redact/terms/{tid}")
    def redact_term_remove(rid: str, tid: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            need(c, "files.redact", rid)
            one(c, "delete from redact_term where id = %s and room_id = %s returning id", (tid, rid))
            c.execute("select log('redact.term_removed', %s, '{}'::jsonb)", (rid,))
        return {"ok": True}

    @app.get("/api/groups/{gid}/preview")
    def group_preview(gid: str, uid: str = Depends(user)):
        """Exactly which folders and files one group can see right now. Staff only."""
        with db.tx(uid) as c:
            staff_only(c)
            g = one(c, "select id, name, room_id, access_ends_at from room_group where id = %s", (gid,))
            need(c, None, g["room_id"])
            folders = c.execute("""select f.id, f.name, f.parent_id, l.level from folder f cross join lateral (select folder_group_level(f.id, %s) as level) l
                                   where f.room_id = %s and f.removed_at is null and l.level is not null order by f.position, f.name""", (gid, g["room_id"])).fetchall()
            known = {str(f["id"]) for f in folders}
            for f in folders:                    # as they see it: a subfolder of a folder they cannot see sits at the top
                if f["parent_id"] is not None and str(f["parent_id"]) not in known:
                    f["parent_id"] = None
            # files go by each file's own sharing, not only by folder: hidden and restricted files drop out, files added on their own appear
            files = c.execute("""select fi.id, fi.folder_id, fi.name, fi.kind, fi.pages, fi.bytes, fi.version, fi.updated_at,
                                        case when file_group_can_edit(fi.id, %(g)s) then 'edit' else file_group_level(fi.id, %(g)s)::text end as level
                                 from file fi where fi.room_id = %(r)s and fi.status = 'published' and file_group_level(fi.id, %(g)s) >= 'view'
                                 order by fi.created_at""", {"r": g["room_id"], "g": gid}).fetchall()
            known = {str(f["id"]) for f in folders}
            for f in files:
                if str(f["folder_id"]) not in known:
                    f["folder_id"] = SHARED_FOLDER
            if any(f["folder_id"] == SHARED_FOLDER for f in files):
                folders.append({"id": SHARED_FOLDER, "name": "Shared with you", "level": "view"})
            hidden = c.execute("""select (select count(*) from folder f where f.room_id = %(r)s and f.removed_at is null and folder_group_level(f.id, %(g)s) is null) as folders,
                                         (select count(*) from file fi where fi.room_id = %(r)s and fi.status in ('unpublished', 'review', 'checking')) as unpublished,
                                         (select count(*) from thread t where t.room_id = %(r)s and t.visibility = 'internal') as internal_notes""",
                               {"r": g["room_id"], "g": gid}).fetchone()
            count: dict = {}
            for x in folders:
                if x.get("parent_id") is not None:
                    count[str(x["parent_id"])] = count.get(str(x["parent_id"]), 0) + 1
            for x in files:
                count[str(x["folder_id"])] = count.get(str(x["folder_id"]), 0) + 1
            for x in folders:
                x["item_count"] = count.get(str(x["id"]), 0)
            c.execute("select log('room.viewed_as', %s, %s)", (g["room_id"], Jsonb({"group": gid, "name": g["name"]})))
            return {"group": g, "folders": folders, "files": files, "hidden": hidden}

    @app.post("/api/groups/{gid}/preview/exit")
    def group_preview_exit(gid: str, uid: str = Depends(user)):
        """Leaving "View as": recorded, like entering."""
        with db.tx(uid) as c:
            staff_only(c)
            g = one(c, "select name, room_id from room_group where id = %s", (gid,))
            need(c, None, g["room_id"])
            c.execute("select log('room.viewed_as_ended', %s, %s)", (g["room_id"], Jsonb({"group": gid, "name": g["name"]})))
        return {"ok": True}

    @app.post("/api/files/{file_id}/publish")
    def publish(file_id: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            need_on(c, "files.publish", "file", file_id)
            return {"status": c.execute("select publish_file(%s, true) as st", (file_id,)).fetchone()["st"]}

    @app.post("/api/files/{file_id}/unpublish")
    def unpublish(file_id: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            need_on(c, "files.publish", "file", file_id)
            return {"status": c.execute("select publish_file(%s, false) as st", (file_id,)).fetchone()["st"]}

    @app.post("/api/files/{file_id}/open")
    def open_file(file_id: str, request: Request, body: OpenIn | None = None, uid: str = Depends(user)):
        """Start a visit. Gives the person their marked copy (see db/migrations/002_copies.sql).
        With {version}: Surge reads an earlier main version (Version history, package J); see open_version."""
        if body is not None and body.version is not None:
            return open_version(uid, file_id, body.version, request)
        return open_visit(uid, file_id, request)

    def open_version(uid: str, file_id: str, version: int, request: Request) -> dict:
        """An earlier version of the file, for Surge, on the staff member's own marked copy of it. No migration:
        the visit is the earlier side of a comparison with the current version (open_compare, 022), which
        already gives a marked copy of any version, logs it ("file.compared") and checks the scan (024). Its
        pages come from /api/version-sessions, drawn as the viewer's pages are, without the changes."""
        with db.tx(uid) as c:
            staff_only(c)
            f = one(c, "select f.id, f.room_id, f.version, f.kind from file f where f.id = %s and f.status <> 'removed'", (file_id,))
            need(c, None, f["room_id"])
        if version == f["version"]:
            return open_visit(uid, file_id, request)
        if version < 1 or version > f["version"]:
            raise HTTPException(404, "That version does not exist")
        if (f["kind"] or "").lower() in sheet_api.SHEET_KINDS:
            raise HTTPException(422, "Earlier versions of a spreadsheet cannot be shown here yet")
        with db.tx(uid) as c:
            need_version(c, file_id, version)
            srcs = c.execute("select * from compare_sources(%s, %s, %s)", (file_id, version, f["version"])).fetchall()
            if len(srcs) != 2:
                waiting = c.execute("select versions_not_scanned(%s, %s) as v", (file_id, [version])).fetchone()["v"]
                raise HTTPException(409 if waiting else 404, f"Version {version} has not passed the virus scan yet" if waiting else "That version does not exist")
            rows = c.execute("select * from open_compare(%s, %s, %s, %s, %s, %s)",
                             (file_id, version, f["version"], redline.RECIPE, _ip(request), request.headers.get("user-agent", "")[:300])).fetchall()
        old = next(r for r in rows if r["side"] == "old")
        return {"session_id": old["session_id"], "code": old["code"], "copy_status": old["copy_status"], "pages_done": old["pages_done"],
                "pages": old["pages"], "version": version, "current_version": f["version"], "base": "/api/version-sessions",
                "office": None, "sheet": False, "page_rate": cfg.get()["page_rate"]}

    # ------------------------------------------------------------------ per-file sharing (staff)
    # The rules live in the database (db/migrations/008_file_sharing.sql); these endpoints only
    # record what staff chose and read back who has access as a result.
    @app.get("/api/files/{file_id}/share")
    def share_get(file_id: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            staff_only(c)
            f = one(c, """select f.id, f.name, f.status, f.room_id, f.folder_id, fo.name as folder from file f join folder fo on fo.id = f.folder_id
                          where f.id = %s and f.status <> 'removed'""", (file_id,))
            need(c, None, f["room_id"])
            st = c.execute("""select s.restricted, s.access_ends_at, s.notify_on_open, s.questions, a.name as notify_name, a.id = me() as notify_me
                              from file_setting s left join account a on a.id = s.notify_account_id where s.file_id = %s""", (file_id,)).fetchone()
            groups = c.execute("""select g.id, g.name, g.access_ends_at,
                                         (select count(*) from membership m where m.group_id = g.id and m.status <> 'removed') as people,
                                         (select case when l in ('view', 'edit') then 'view' end from folder_group_level(%(fo)s, g.id) l) as folder_level,
                                         case when file_group_can_edit(%(f)s, g.id) then 'edit' else file_group_level(%(f)s, g.id)::text end as level,
                                         (folder_group_level(%(fo)s, g.id) = 'edit') as folder_edit,
                                         folder_group_source(%(fo)s, g.id) as from_folder_id,
                                         (select x.name from folder x where x.id = folder_group_source(%(fo)s, g.id)) as from_folder,
                                         (select p.subfolders from folder_perm p where p.folder_id = folder_group_source(%(fo)s, g.id) and p.group_id = g.id) as from_subfolders
                                  from room_group g where g.room_id = %(r)s order by g.name""",
                               {"f": file_id, "fo": f["folder_id"], "r": f["room_id"]}).fetchall()
            entries = c.execute("""select p.id, p.group_id, p.account_id, case when p.can_edit then 'edit' else p.level::text end as level, p.hidden, p.ends_at, p.created_at, p.link_id,
                                          coalesce(g.name, a.name) as name, a.email, o.name as org
                                   from file_perm p left join room_group g on g.id = p.group_id
                                   left join account a on a.id = p.account_id left join org o on o.id = a.org_id
                                   where p.file_id = %s order by p.group_id is null, coalesce(g.name, a.name)""", (file_id,)).fetchall()
            people = c.execute("select * from file_people(%s)", (file_id,)).fetchall()
            # people given the file's folder (or a folder above it) by name, with how far that reaches (029)
            folder_people = c.execute("""select a.id as account_id, a.name, a.email, o.name as org, x.id as from_folder_id, x.name as from_folder,
                                                case when p.can_edit then 'edit' else p.level::text end as level, p.subfolders as from_subfolders, p.ends_at, p.link_id
                                         from (select distinct pp.account_id, folder_person_source(%(fo)s, pp.account_id) as id
                                               from folder_person_perm pp join folder y on y.id = pp.folder_id where y.room_id = %(r)s) s
                                         join folder_person_perm p on p.folder_id = s.id and p.account_id = s.account_id
                                         join folder x on x.id = s.id join account a on a.id = s.account_id left join org o on o.id = a.org_id
                                         where p.level is not null and coalesce(%(restricted)s, false) = false order by a.name""",
                                      {"fo": f["folder_id"], "r": f["room_id"], "restricted": st["restricted"] if st else False}).fetchall()
        return {"file": f, "settings": st or {"restricted": False, "access_ends_at": None, "notify_on_open": False, "questions": True,
                                              "notify_name": None, "notify_me": False},
                "groups": groups, "entries": entries, "people": people, "folder_people": folder_people}

    @app.patch("/api/files/{file_id}/share")
    def share_settings(file_id: str, body: ShareSettingsIn, uid: str = Depends(user)):
        # access_ends_at may be sent as null to clear it; the switches are only changed when sent
        fields = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None or k == "access_ends_at"}
        with db.tx(uid) as c:
            staff_only(c)
            f = one(c, "select room_id, name from file where id = %s and status <> 'removed'", (file_id,))
            need(c, "files.share", f["room_id"])
            c.execute("insert into file_setting (file_id, updated_by) values (%s, me()) on conflict (file_id) do nothing", (file_id,))
            for k, v in fields.items():          # column names come from the model, never from the request
                if k in ("restricted", "questions", "access_ends_at"):
                    c.execute(f"update file_setting set {k} = %s, updated_by = me(), updated_at = now() where file_id = %s", (v, file_id))
                elif k == "notify_on_open":     # the person who switches it on is the one told
                    c.execute("""update file_setting set notify_on_open = %s, notify_account_id = case when %s then me() end,
                                 updated_by = me(), updated_at = now() where file_id = %s""", (v, v, file_id))
            c.execute("select log('access.file_settings', %s, %s)", (f["room_id"], Jsonb({"file": file_id, "name": f["name"],
                      **{k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in fields.items()}})))
        return {"ok": True}

    def share_target(c, file_id: str, kind: str, target: str) -> tuple[dict, dict, str]:
        if kind not in ("groups", "people"):
            raise HTTPException(404, "Not found")
        f = one(c, "select room_id, name from file where id = %s and status <> 'removed'", (file_id,))
        need(c, "files.share", f["room_id"])
        if kind == "groups":
            t = one(c, "select id, name, null as email from room_group where id = %s and room_id = %s", (target, f["room_id"]))
        else:   # only someone already in this room: being added to a file never skips the invitation and the terms
            t = one(c, """select a.id, a.name, a.email from account a where a.id = %s and exists (
                            select 1 from membership m join room_group g on g.id = m.group_id
                            where m.account_id = a.id and g.room_id = %s and m.status <> 'removed')""", (target, f["room_id"]))
        return f, t, "group_id" if kind == "groups" else "account_id"

    @app.put("/api/files/{file_id}/share/{kind}/{target}")
    def share_put(file_id: str, kind: str, target: str, body: ShareEntryIn, uid: str = Depends(user)):
        if body.hidden == (body.level is not None):
            raise HTTPException(400, "Give a level, or hide the file, not both")
        if body.level is not None and body.level not in FILE_LEVELS:
            raise HTTPException(400, "Unknown level")
        with db.tx(uid) as c:
            staff_only(c)
            f, t, col = share_target(c, file_id, kind, target)
            edit = body.level == "edit"
            c.execute(f"""insert into file_perm (file_id, {col}, level, can_edit, hidden, ends_at, created_by) values (%s, %s, %s, %s, %s, %s, me())
                          on conflict (file_id, {col}) where {col} is not null
                          do update set level = excluded.level, can_edit = excluded.can_edit, hidden = excluded.hidden, ends_at = excluded.ends_at, link_id = null""",
                      (file_id, target, "view" if edit else body.level, edit, body.hidden, body.ends_at))
            c.execute("select log('access.file', %s, %s)", (f["room_id"], Jsonb({
                "file": file_id, "name": f["name"], "target": t["name"], "email": t["email"], "kind": kind[:-1] if kind == "groups" else "person",
                "level": body.level, "hidden": body.hidden, "ends_at": body.ends_at.isoformat() if body.ends_at else None})))
        return {"ok": True}

    @app.delete("/api/files/{file_id}/share/{kind}/{target}")
    def share_delete(file_id: str, kind: str, target: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            staff_only(c)
            f, t, col = share_target(c, file_id, kind, target)
            one(c, f"delete from file_perm where file_id = %s and {col} = %s returning id", (file_id, target))
            c.execute("select log('access.file', %s, %s)", (f["room_id"], Jsonb({
                "file": file_id, "name": f["name"], "target": t["name"], "email": t["email"], "kind": kind[:-1] if kind == "groups" else "person",
                "removed": True})))
        return {"ok": True}

    # ------------------------------------------------------------------ share with a new email, notify people
    def invite_by_email(c, room_id: str, body: ShareEmailIn) -> tuple[str, str, str, str]:
        """Find or invite someone by email for one item. They join a group named after their firm; a new
        group has no folder access, so only what is shared with them is open. They must sign in like
        anyone else; there are no anonymous links."""
        if body.level not in ("view", "edit"):
            raise HTTPException(400, "Unknown level")
        email = body.email.strip().lower()
        if not EMAIL.match(email):
            raise HTTPException(400, "That does not look like an email address")
        domain, local = email.split("@")[1], email.split("@")[0]
        name = (body.name or "").strip() or " ".join(w.capitalize() for w in re.split(r"[._-]+", local) if w) or local
        need(c, "people.invite", room_id)
        # The firm is the person's own (their account's) or the one their email domain belongs to; a personal
        # address (gmail.com ...) says nothing about a firm, so such a person is a firm of their own (057).
        personal = domain in FREE_MAIL
        org = c.execute("""select o.id, o.name from account a join org o on o.id = a.org_id where a.email = %s
                           union all select id, name from org where domain = %s and not %s limit 1""", (email, domain, personal)).fetchone()
        firm = org["name"] if org else (name if personal else domain.split(".")[0].capitalize())
        # A group is reused only for this very person or for people of the same firm, never because its name
        # happens to match: acme.io must not land in the group of acme.com (security review, 23 Nov 2026).
        g = c.execute("""select g.id from room_group g where g.room_id = %s and (
                           exists (select 1 from membership m join account a on a.id = m.account_id
                                   where m.group_id = g.id and a.email = %s and m.status <> 'removed')
                           or (%s::uuid is not null and not g.for_links and exists (select 1 from membership m join account a on a.id = m.account_id
                                   where m.group_id = g.id and a.org_id = %s::uuid and m.status <> 'removed')))
                         order by exists (select 1 from membership m join account a on a.id = m.account_id
                                          where m.group_id = g.id and a.email = %s) desc, g.name limit 1""",
                      (room_id, email, org["id"] if org else None, org["id"] if org else None, email)).fetchone()
        if g:
            gid = g["id"]
        else:                                # a new group starts with no folder access, so only this item is shared
            days = one(c, "select coalesce(r.default_access_days, s.default_access_days) as d from room r, app_settings s where r.id = %s", (room_id,))["d"]
            taken = {r["name"].lower() for r in c.execute("select name from room_group where room_id = %s", (room_id,)).fetchall()}
            gname = next(n for n in [firm[:120], f"{firm} ({domain})"[:120]] + [f"{firm} ({domain}) {i}"[:120] for i in range(2, 1000)]
                         if n.lower() not in taken)
            gid = c.execute("insert into room_group (room_id, name, access_ends_at, requires_terms) values (%s, %s, now() + make_interval(days => %s), true) returning id",
                            (room_id, gname, days)).fetchone()["id"]
        c.execute("select invite_member(%s, %s, %s, %s)", (gid, email, name[:120], firm))
        aid = one(c, "select id from account where email = %s", (email,))["id"]
        return str(aid), str(gid), email, name

    def grant_folder_person(c, folder_id: str, aid: str, level: str, ends_at, subfolders: bool = True) -> None:
        c.execute("""insert into folder_person_perm (folder_id, account_id, level, can_edit, set_by, ends_at, subfolders) values (%s, %s, 'view', %s, me(), %s, %s)
                     on conflict (folder_id, account_id) do update set level = excluded.level, can_edit = excluded.can_edit,
                                                                      set_by = excluded.set_by, set_at = now(), ends_at = excluded.ends_at, link_id = null,
                                                                      subfolders = excluded.subfolders""",
                  (folder_id, aid, level == "edit", ends_at, subfolders))

    def grant_file_person(c, file_id: str, aid: str, level: str, ends_at) -> None:
        c.execute("""insert into file_perm (file_id, account_id, level, can_edit, hidden, ends_at, created_by) values (%s, %s, 'view', %s, false, %s, me())
                     on conflict (file_id, account_id) where account_id is not null
                     do update set level = excluded.level, can_edit = excluded.can_edit, hidden = false, ends_at = excluded.ends_at, link_id = null""",
                  (file_id, aid, level == "edit", ends_at))

    def shared_mail(email: str, what: str, room: str, note: str) -> None:
        mailer.send(email, f"{what} has been shared with you",
                    (f"{note}\n\n" if note else "") +
                    f"Surge Private Equity has shared {what} ({room}) with you.\n\n"
                    "Sign in with this email address to open it in the data room. No file is ever attached to an email.")

    @app.post("/api/files/{file_id}/share/email")
    def share_email(file_id: str, body: ShareEmailIn, uid: str = Depends(user)):
        """Invite someone to this file, to the files in its folder (scope "folder_only"), or to everything in
        its folder (scope "folder": the folders inside it too, and anything added later)."""
        if body.scope not in ("file", "folder_only", "folder"):
            raise HTTPException(400, "Unknown scope")
        with db.tx(uid) as c:
            staff_only(c)
            f = one(c, """select f.room_id, f.name, f.folder_id, fo.name as folder, r.name as room from file f join room r on r.id = f.room_id
                          join folder fo on fo.id = f.folder_id where f.id = %s and f.status <> 'removed'""", (file_id,))
            need(c, "files.share" if body.scope == "file" else "people.access", f["room_id"])
            aid, gid, email, name = invite_by_email(c, f["room_id"], body)
            if body.scope == "file":
                grant_file_person(c, file_id, aid, body.level, body.ends_at)
            else:
                grant_folder_person(c, f["folder_id"], aid, body.level, body.ends_at, body.scope == "folder")
            c.execute("select log('access.file', %s, %s)" if body.scope == "file" else "select log('access.person', %s, %s)", (f["room_id"], Jsonb({
                "file": file_id, "name": f["name"] if body.scope == "file" else None, "folder": f["folder"] if body.scope != "file" else None,
                "target": name, "email": email, "kind": "person", "level": body.level, "scope": body.scope,
                **({"subfolders": body.scope == "folder"} if body.scope != "file" else {}),
                "invited": True, "ends_at": body.ends_at.isoformat() if body.ends_at else None})))
        what = f["name"] if body.scope == "file" else f"the files in {f['folder']}" if body.scope == "folder_only" else f"the folder {f['folder']}"
        shared_mail(email, what, f["room"], (body.message or "").strip())
        return {"account_id": aid, "group_id": gid}

    @app.post("/api/folders/{fid}/share/email")
    def folder_share_email(fid: str, body: ShareEmailIn, uid: str = Depends(user)):
        """Invite someone to everything in a folder (and the folders inside it, and what is added later), or with
        subfolders false to the files directly in it."""
        with db.tx(uid) as c:
            staff_only(c)
            fo = one(c, "select f.room_id, f.name, r.name as room from folder f join room r on r.id = f.room_id where f.id = %s and f.removed_at is null", (fid,))
            need(c, "people.access", fo["room_id"])
            aid, gid, email, name = invite_by_email(c, fo["room_id"], body)
            grant_folder_person(c, fid, aid, body.level, body.ends_at, body.subfolders)
            c.execute("select log('access.person', %s, %s)", (fo["room_id"], Jsonb({"folder": fo["name"], "person": name, "email": email,
                      "level": body.level, "subfolders": body.subfolders, "invited": True, "ends_at": body.ends_at.isoformat() if body.ends_at else None})))
        shared_mail(email, f"the folder {fo['name']}" if body.subfolders else f"the files in {fo['name']}", fo["room"], (body.message or "").strip())
        return {"account_id": aid, "group_id": gid}

    # ------------------------------------------------------------------ asking for access (Notion-style)
    def request_rows(c, where: str, args: tuple) -> list:
        return c.execute(f"""select r.id, r.file_id, r.folder_id, r.want, r.note, r.status, r.granted, r.message, r.created_at, r.decided_at,
                                    a.id as account_id, a.name, a.email, o.name as org, d.name as decided_by,
                                    coalesce(fi.name, fo.name) as item_name
                             from access_request r join account a on a.id = r.account_id left join org o on o.id = a.org_id
                             left join account d on d.id = r.decided_by left join file fi on fi.id = r.file_id left join folder fo on fo.id = r.folder_id
                             where {where}""", args).fetchall()

    @app.post("/api/access-requests")
    def access_request_new(body: AccessRequestIn, uid: str = Depends(user)):
        """Ask Surge for a folder, a file, or Edit on a file. The answer is the same whether or not the
        item exists or the person may ask, so a request never tells them anything."""
        if body.want not in ("view", "edit") or (body.file_id is None) == (body.folder_id is None):
            raise HTTPException(400, "Ask for one file or one folder")
        for x in (body.file_id, body.folder_id):
            if x is not None and not UUID_RE.match(x):
                return {"ok": True}
        with db.tx(uid) as c:
            if c.execute("select is_staff() as s").fetchone()["s"]:
                raise HTTPException(400, "Surge staff do not need to ask")
            r = c.execute("select * from request_access(%s, %s, %s, %s)", (body.file_id, body.folder_id, body.want, body.note or "")).fetchone()
        if r and r["notify_email"]:
            what = "to edit " + r["item_name"] if body.want == "edit" else "for " + r["item_name"]
            note = (body.note or "").strip()
            mailer.send(r["notify_email"], f"{r['person_name']} asked {what}",
                        f"{r['person_name']} ({r['person_org'] or 'no firm'}) asked {what} in {r['room_name']}."
                        + (f"\n\nTheir note: \"{note}\"" if note else "")
                        + "\n\nOpen Share on it in the data room to approve or decline. They are emailed either way.")
        return {"ok": True}

    @app.get("/api/access-requests")
    def access_requests(file_id: str | None = None, folder_id: str | None = None, uid: str = Depends(user)):
        """Open requests for one item, and the last five answered. Staff only."""
        if (file_id is None) == (folder_id is None):
            raise HTTPException(400, "Give one file or one folder")
        with db.tx(uid) as c:
            staff_only(c)
            col, item = ("file_id", file_id) if file_id else ("folder_id", folder_id)
            rid = one(c, f"select room_id from {'file' if file_id else 'folder'} where id = %s", (item,))["room_id"]
            need(c, None, rid)
            return {"open": request_rows(c, f"r.{col} = %s and r.status = 'open' order by r.created_at", (item,)),
                    "earlier": request_rows(c, f"r.{col} = %s and r.status <> 'open' order by r.decided_at desc limit 5", (item,))}

    @app.put("/api/access-requests/{req_id}")
    def access_request_decide(req_id: str, body: DecideIn, uid: str = Depends(user)):
        """Approve with a level (given on that item to that person), or decline. Either way they are emailed."""
        if body.decline == (body.approve is not None) or (body.approve is not None and body.approve not in ("view", "edit")):
            raise HTTPException(400, "Approve with a level, or decline")
        with db.tx(uid) as c:
            staff_only(c)
            r = one(c, """select r.*, a.email, a.name, coalesce(fi.name, fo.name) as item_name, rm.name as room_name
                          from access_request r join account a on a.id = r.account_id join room rm on rm.id = r.room_id
                          left join file fi on fi.id = r.file_id left join folder fo on fo.id = r.folder_id where r.id = %s""", (req_id,))
            need(c, "people.access" if r["folder_id"] else "files.share", r["room_id"])
            if r["status"] != "open":
                raise HTTPException(409, "This request has already been answered")
            if body.approve:
                if r["folder_id"]:
                    grant_folder_person(c, str(r["folder_id"]), str(r["account_id"]), body.approve, None)
                else:
                    grant_file_person(c, str(r["file_id"]), str(r["account_id"]), body.approve, None)
            c.execute("""update access_request set status = %s, granted = %s, message = %s, decided_by = me(), decided_at = now() where id = %s""",
                      ("approved" if body.approve else "declined", body.approve, (body.message or "").strip() or None, req_id))
            sender = one(c, "select name from account where id = me()")["name"]
            c.execute("select log(%s, %s, %s)", ("access.approved" if body.approve else "access.declined", r["room_id"],
                      Jsonb({"request": req_id, "person": r["name"], "email": r["email"], "item": r["item_name"], "level": body.approve})))
        msg = (body.message or "").strip()
        if body.approve:
            level = "edit" if body.approve == "edit" else "view"
            mailer.send(r["email"], f"You can now {level} {r['item_name']}",
                        (f"{msg}\n\n" if msg else "") + f"{sender} at Surge Private Equity approved your request in {r['room_name']}. "
                        f"You can now {level} {r['item_name']}.\n\nSign in to the data room to open it. No file is ever attached to an email.")
        else:
            mailer.send(r["email"], f"Your request for {r['item_name']}",
                        (f"{msg}\n\n" if msg else "") + f"{sender} at Surge Private Equity has not opened {r['item_name']} to you for now.")
        return {"ok": True}

    # ------------------------------------------------------------------ share links (Notion-style), 019_share_links.sql
    # A link is stored only as the hash of its token. The token is derived from the link's id with a
    # server key, so staff can copy a link again while the database alone gives nobody a working link.
    def link_token(link_id: str) -> str:
        return base64.urlsafe_b64encode(hmac.new(settings.mark_key, b"vdr share link|" + str(link_id).encode(), hashlib.sha256).digest()[:24]).decode()

    def link_hash(token: str) -> bytes:
        return _sha(b"share link", token.encode())

    def link_url(request: Request, link_id: str) -> str:
        # One setting decides every link (VDR_PUBLIC_URL); without it, the origin this request came in on.
        base = settings.public_url or str(request.base_url).rstrip("/")
        return f"{base}/#/l/{link_token(link_id)}"       # after the #, so the token never reaches a server log

    def maybe_user(request: Request) -> str | None:
        try:
            return user(request)
        except HTTPException:
            return None

    def link_gate(request: Request, token: str) -> None:
        """Every link request counts against its network address (30 in 15 minutes), wrong tokens included."""
        with db.tx() as c:
            ok = c.execute("select link_attempt_ok(%s) as ok", (_ip(request),)).fetchone()["ok"]
        if not ok:
            raise HTTPException(429, "Too many tries from this network. Wait a few minutes and try again.")
        if not LINK_RE.match(token):
            raise HTTPException(404, LINK_GONE)

    def link_item(c, file_id: str | None, folder_id: str | None) -> tuple[str, str, str]:
        """(column, id, room) of a link's file or folder, and the permission sharing it needs, checked."""
        if (file_id is None) == (folder_id is None):
            raise HTTPException(400, "Give one file or one folder")
        staff_only(c)
        if file_id:
            f = one(c, "select room_id, status from file where id = %s and status <> 'removed'", (file_id,))
            need(c, "files.share", f["room_id"])
            if f["status"] in ("blocked", "checking"):
                raise HTTPException(400, "This file did not pass the checks, so it cannot be shared")
            return "file_id", file_id, str(f["room_id"])
        f = one(c, "select room_id from folder where id = %s and removed_at is null", (folder_id,))
        need(c, "people.access", f["room_id"])
        return "folder_id", folder_id, str(f["room_id"])

    def link_domain(raw: str | None) -> str:
        domain = (raw or "").strip().lower().lstrip("@")
        if not DOMAIN_RE.match(domain):
            raise HTTPException(400, "Enter a domain such as northgate.com")
        if domain in FREE_MAIL:
            raise HTTPException(400, f"Anyone can get an address at {domain}. Use a firm's own domain, or a link for one person.")
        return domain

    @app.get("/api/links")
    def links(request: Request, file_id: str | None = None, folder_id: str | None = None, uid: str = Depends(user)):
        """The links of one file or folder, newest first, with who came through each and when. Staff only."""
        if (file_id is None) == (folder_id is None):
            raise HTTPException(400, "Give one file or one folder")
        with db.tx(uid) as c:
            staff_only(c)
            item = file_id or folder_id
            rid = one(c, f"select room_id from {'file' if file_id else 'folder'} where id = %s", (item,))["room_id"]
            need(c, None, rid)
            may_share = can(c, "files.share" if file_id else "people.access")
            col = "file_id" if file_id else "folder_id"
            rows = c.execute(f"""
                select l.id, l.audience, l.domain, l.level, l.ends_at, l.subfolders, l.source, l.created_at, l.off_at, l.claimed_at,
                       l.created_by as created_by_id, cb.name as created_by, cb.email as created_by_email,
                       ob.name as off_by, eb.name as edited_by, l.edited_at, ca.name as claimed_name, ca.email as claimed_email, link_works(l.id) as works,
                       coalesce((select json_agg(json_build_object('account_id', u.account_id, 'name', a.name, 'email', a.email, 'org', o.name,
                                   'first_at', u.first_at, 'last_at', u.last_at, 'uses', u.uses, 'granted', u.granted, 'removed_at', u.removed_at,
                                   'has_entry', exists (select 1 from file_perm p where p.link_id = l.id and p.account_id = u.account_id)
                                             or exists (select 1 from folder_person_perm p where p.link_id = l.id and p.account_id = u.account_id))
                                   order by u.first_at)
                                 from share_link_use u left join account a on a.id = u.account_id left join org o on o.id = a.org_id
                                 where u.link_id = l.id), '[]') as people
                from share_link l left join account cb on cb.id = l.created_by left join account ob on ob.id = l.off_by
                left join account ca on ca.id = l.claimed_by left join account eb on eb.id = l.edited_by
                where l.{col} = %s order by (l.off_at is not null), l.created_at desc""", (item,)).fetchall()
        for r in rows:            # the link itself only to someone who may share this item
            r["url"] = link_url(request, str(r["id"])) if may_share and r["off_at"] is None else None
        return {"links": rows, "can_share": may_share}

    @app.post("/api/links")
    def link_create(body: LinkIn, request: Request, uid: str = Depends(user)):
        """Make a link to one file or folder. Only someone who may share that item by hand can, and the
        link gives no more than they could: View only or Edit on that one item, until its end date."""
        if body.audience not in ("one", "domain"):
            raise HTTPException(400, "A link is for one person or for one domain")
        if body.level not in ("view", "edit"):
            raise HTTPException(400, "Unknown level")
        domain = link_domain(body.domain) if body.audience == "domain" else None
        if body.ends_at is not None and body.ends_at <= datetime.now(body.ends_at.tzinfo):
            raise HTTPException(400, "Pick an end date in the future")
        if body.file_id and not body.subfolders:
            raise HTTPException(400, "A link to a file has no folders inside it")
        lid = str(uuid.uuid4())
        with db.tx(uid) as c:
            col, item, rid = link_item(c, body.file_id, body.folder_id)
            c.execute(f"""insert into share_link (id, room_id, {col}, token_hash, audience, domain, level, ends_at, subfolders, source, created_by)
                          values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, me())""",
                      (lid, rid, item, link_hash(link_token(lid)), body.audience, domain, body.level, body.ends_at, body.subfolders,
                       "file_share" if body.file_id else "folder_share"))       # logged by the database (link.created)
        return {"id": lid, "url": link_url(request, lid)}

    @app.patch("/api/links/{lid}")
    def link_update(lid: str, body: LinkPatch, uid: str = Depends(user)):
        """Edit a link: its level, end date or (for "anyone at") domain; turn it off, or back on. The
        entries it gave move with it, except those staff changed by hand; turning off takes them away
        and turning back on restores those staff did not remove meanwhile. The database checks the
        editor may share this item and logs who changed what, from what to what (link.changed, .off, .on)."""
        sent = body.model_dump(exclude_unset=True)
        if "level" in sent and body.level not in ("view", "edit"):
            raise HTTPException(400, "Unknown level")
        if "off" in sent and body.off is None:
            raise HTTPException(400, "Say whether the link is off")
        if "subfolders" in sent and body.subfolders is None:
            raise HTTPException(400, "Say whether the link reaches the folders inside")
        with db.tx(uid) as c:
            staff_only(c)
            l = one(c, "select room_id, file_id, audience, domain, off_at from share_link where id = %s", (lid,))
            need(c, "files.share" if l["file_id"] else "people.access", l["room_id"])
            sets: dict = {}
            if "domain" in sent:
                if l["audience"] != "domain":
                    raise HTTPException(400, "A link for one person has no domain")
                sets["domain"] = link_domain(body.domain)
            if "level" in sent:
                sets["level"] = body.level
            if "subfolders" in sent:
                if l["file_id"]:
                    raise HTTPException(400, "A link to a file has no folders inside it")
                sets["subfolders"] = body.subfolders
            if "ends_at" in sent:
                sets["ends_at"] = body.ends_at
            if "off" in sent:
                sets["off_at"] = datetime.now(timezone.utc) if body.off else None    # the database stamps the time and who
                sets["off_by"] = None
            if sets:
                c.execute("update share_link set " + ", ".join(f"{k} = %s" for k in sets) + " where id = %s", (*sets.values(), lid))
        return {"ok": True}

    # Coming through a link, for people outside Surge. Before sign-in nothing is said about the file,
    # the folder, the room or who the link is for.
    def link_arrived(uid: str, r: dict) -> dict:
        """Where the link leads, and the room's invitation (with its terms) if it is still to be accepted."""
        with db.tx(uid) as c:
            inv = c.execute("select * from my_invitations() i where group_room(i.group_id) = %s", (r["room_id"],)).fetchone()
        return {"room_id": r["room_id"], "file_id": r["file_id"], "folder_id": r["folder_id"], "invitation": inv}

    @app.get("/api/l/{token}")
    def link_open(token: str, request: Request):
        link_gate(request, token)
        uid = maybe_user(request)
        with db.tx(uid) as c:
            if not c.execute("select link_peek(%s) as ok", (link_hash(token),)).fetchone()["ok"]:
                raise HTTPException(404, LINK_GONE)
            who = c.execute("select email, is_staff as staff from account where id = me()").fetchone() if uid else None
        return {"live": True, "signed_in": who}

    @app.post("/api/l/{token}/start")
    def link_start(token: str, body: EmailIn, request: Request):
        """Send a sign-in code to an address the link works for. A first-time outside person needs no account yet."""
        link_gate(request, token)
        email = body.email.strip().lower()
        if not EMAIL.match(email):
            raise HTTPException(400, "That does not look like an email address")
        if is_blocked(email, request):
            raise refused()
        code = f"{secrets.randbelow(10 ** 6):06d}"
        with db.tx() as c:
            st = c.execute("select link_start(%s, %s, %s) as st", (link_hash(token), email, _sha(email.encode(), code.encode(), settings.mark_key))).fetchone()["st"]
        if signin_count(email, request, st == "ok"):
            raise refused()
        if st == "limited":
            raise HTTPException(429, "Several codes were sent to this address already. Wait a few minutes and try again.")
        if st != "ok":
            raise HTTPException(404, LINK_GONE)
        m = code_mail(code, cfg.get()["code_minutes"], link=True)
        mailer.send(email, m.subject, m.text, m.html, m.kind, m.priority)
        return {"sent": True, **({"dev_code": code} if settings.dev_codes else {})}

    @app.post("/api/l/{token}/verify")
    def link_verify(token: str, body: LinkVerifyIn, request: Request, response: Response):
        """The code: signs the person in (making their account the first time) and gives what the link gives."""
        link_gate(request, token)
        email, session = body.email.strip().lower(), secrets.token_urlsafe(32)
        if not EMAIL.match(email):
            raise HTTPException(400, "That does not look like an email address")
        domain, local = email.split("@")[1], email.split("@")[0]
        name = " ".join(w.capitalize() for w in re.split(r"[._-]+", local) if w) or local
        if is_blocked(email, request):
            raise refused()
        with db.tx() as c:
            r = c.execute("select * from link_verify(%s, %s, %s, %s, %s, %s, %s, %s)",
                          (link_hash(token), email, _sha(email.encode(), body.code.strip().encode(), settings.mark_key), _sha(session.encode()),
                           name[:120], domain.split(".")[0].capitalize(), _ip(request), request.headers.get("user-agent", "")[:300])).fetchone()
            st = signin_failed(c, email, request, "wrong") if r["status"] == "code" else None
        if st == "locked":
            tell_locked(email, request)
            raise refused()
        if r["status"] == "code":
            raise HTTPException(401, "That code is wrong or has expired")
        if r["status"] != "ok":
            raise HTTPException(404, LINK_GONE)
        arrived(session, request, request.cookies.get(COOKIE))
        response.set_cookie(COOKIE, session, httponly=True, secure=settings.cookie_secure, samesite="lax", max_age=cfg.get()["session_hours"] * 3600, path="/")
        return link_arrived(str(r["account_id"]), r)

    @app.post("/api/l/{token}/claim")
    def link_claim(token: str, request: Request):
        """Someone already signed in opens a link."""
        link_gate(request, token)
        uid = user(request)
        with db.tx(uid) as c:
            r = c.execute("select * from link_claim(%s)", (link_hash(token),)).fetchone()
        if r["status"] == "staff":
            raise HTTPException(409, "You are signed in as Surge staff. Links are for people outside Surge; open it in a private window to see what they see.")
        if r["status"] != "ok":
            raise HTTPException(404, LINK_GONE)
        return link_arrived(uid, r)

    # ------------------------------------------------------------------ who can open a folder, and from where
    @app.get("/api/folders/{fid}/share")
    def folder_share(fid: str, uid: str = Depends(user)):
        """The Share dialog of a folder: each firm and each person set apart, with where their access comes from,
        and the firms that had access from above but are set to No access here. Staff only."""
        with db.tx(uid) as c:
            staff_only(c)
            fo = one(c, "select id, name, room_id, parent_id from folder where id = %s and removed_at is null", (fid,))
            need(c, None, fo["room_id"])
            names = {str(x["id"]): x["name"] for x in c.execute("select id, name from folder where room_id = %s", (fo["room_id"],))}
            groups = c.execute("""select g.id, g.name, g.access_ends_at,
                                         (select count(*) from membership m where m.group_id = g.id and m.status <> 'removed') as people,
                                         folder_group_level(%(f)s, g.id) as level, folder_group_source(%(f)s, g.id) as source,
                                         p.ends_at, p.subfolders, (p.folder_id is not null and p.level is null) as none_here,
                                         case when %(parent)s::uuid is not null then folder_group_level_in(%(parent)s::uuid, g.id) end as above_level,
                                         case when %(parent)s::uuid is not null then folder_group_source_in(%(parent)s::uuid, g.id) end as above_source
                                  from room_group g left join folder_perm p on p.folder_id = %(f)s and p.group_id = g.id
                                  where g.room_id = %(r)s order by g.name""", {"f": fid, "r": fo["room_id"], "parent": fo["parent_id"]}).fetchall()
            people = c.execute("""select a.id, a.name, a.email, o.name as org, s.id as source,
                                         case when p.can_edit then 'edit' else coalesce(p.level::text, 'none') end as level, p.ends_at, p.link_id, p.subfolders
                                  from (select distinct pp.account_id, folder_person_source(%(f)s, pp.account_id) as id
                                        from folder_person_perm pp join folder x on x.id = pp.folder_id where x.room_id = %(r)s) s
                                  join folder_person_perm p on p.folder_id = s.id and p.account_id = s.account_id
                                  join account a on a.id = s.account_id left join org o on o.id = a.org_id order by a.name""", {"f": fid, "r": fo["room_id"]}).fetchall()
        def src(x):
            return None if x is None or str(x) == fid else {"kind": "folder", "id": x, "name": names.get(str(x), "")}
        rows, removed = [], []
        for g in groups:
            if g["none_here"] and g["above_level"]:
                removed.append({"id": g["id"], "name": g["name"], "people": g["people"], "above_level": g["above_level"],
                                "above_from": src(g["above_source"]) or {"kind": "folder", "id": fo["parent_id"], "name": names.get(str(fo["parent_id"]), "")}})
            elif g["level"]:
                here = str(g["source"]) == fid
                rows.append({"id": g["id"], "name": g["name"], "people": g["people"], "level": g["level"], "from": src(g["source"]),
                             "ends_at": g["ends_at"] if here else None, "subfolders": g["subfolders"] if here else True, "group_ends_at": g["access_ends_at"]})
        return {"folder": {"id": fo["id"], "name": fo["name"], "parent_id": fo["parent_id"]},
                "groups": rows, "people": [{**p, "from": src(p["source"]), "source": None} for p in people], "removed_here": removed}

    def notify_list(c, file_id: str) -> tuple[dict, list]:
        f = one(c, "select f.room_id, f.name, f.status, r.name as room from file f join room r on r.id = f.room_id where f.id = %s and f.status <> 'removed'", (file_id,))
        need(c, "files.share", f["room_id"])
        if f["status"] != "published":
            return f, []
        people = [p for p in c.execute("select * from file_people(%s)", (file_id,)).fetchall()
                  if p["member_status"] == "active" and p["level"] in ("view", "download_marked", "download_original")]
        # someone on a branch (or held) is told only when their own line changes, never that main did (043)
        on_main = {str(x) for x in c.execute("select file_on_main(%s, %s::uuid[]) as w", (file_id, [str(p["account_id"]) for p in people])).fetchone()["w"]}
        people = [p for p in people if str(p["account_id"]) in on_main]
        return f, [{"account_id": p["account_id"], "name": p["name"], "email": p["email"], "org": p["org"]} for p in people]

    @app.get("/api/files/{file_id}/notify")
    def notify_who(file_id: str, uid: str = Depends(user)):
        """Who "Notify people" would email: everyone outside Surge who can open the file now."""
        with db.tx(uid) as c:
            staff_only(c)
            return {"people": notify_list(c, file_id)[1]}

    @app.post("/api/files/{file_id}/notify")
    def notify_send(file_id: str, body: NotifyIn, uid: str = Depends(user)):
        """One email per person naming the file, with a note if given. The file is never attached."""
        with db.tx(uid) as c:
            staff_only(c)
            f, people = notify_list(c, file_id)
            if not people:
                raise HTTPException(409, "Nobody outside Surge can open this file yet")
            sender = one(c, "select name from account where id = me()")["name"]
            c.execute("select log('file.notified', %s, %s)", (f["room_id"], Jsonb({"file": file_id, "name": f["name"], "people": len(people)})))
        note = (body.note or "").strip()
        for p in people:
            mailer.send(p["email"], f"{f['name']} is ready in {f['room']}",
                        (f"{note}\n\n" if note else "") +
                        f"{sender} at Surge Private Equity has added or updated {f['name']} in {f['room']}.\n\n"
                        "Sign in to the data room to open it. No file is ever attached to an email.")
        return {"sent": len(people)}

    # ------------------------------------------------------------------ downloads
    def pages_pdf(images: list) -> bytes:
        """A PDF of page images, stored losslessly (Flate), so the dots and marks survive exactly.
        Each page is 8.5 inches wide whatever its pixel width."""
        pdf = pikepdf.new()
        for im in images:
            h, w = im.shape[:2]
            xobj = pikepdf.Stream(pdf, zlib.compress(np.ascontiguousarray(im).tobytes(), 6), Type=pikepdf.Name.XObject, Subtype=pikepdf.Name.Image,
                                  Width=w, Height=h, ColorSpace=pikepdf.Name.DeviceRGB, BitsPerComponent=8, Filter=pikepdf.Name.FlateDecode)
            pw, ph = 612.0, h * 612.0 / w
            page = pdf.add_blank_page(page_size=(pw, ph))
            page.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im0=xobj))
            page.Contents = pikepdf.Stream(pdf, f"q {pw:.2f} 0 0 {ph:.2f} 0 0 cm /Im0 Do Q".encode())
        out = io.BytesIO()
        pdf.save(out)
        return out.getvalue()

    @app.get("/api/files/{file_id}/download")
    def download(file_id: str, request: Request, session: str | None = None, uid: str = Depends(user)):
        """Staff: the file as uploaded. Outside people, where downloads are on: a PDF of their own marked
        copy, every page exactly as the viewer shows it (same mark, same dots, traceable the same way)."""
        # A download opens a visit, is logged and sends alerts: a link on another site (the Lax cookie rides along on a
        # top-level visit) must not make one in someone's name. Our page fetches it with the header (security review L1).
        h = request.headers
        if h.get("x-requested-with") != "dataroom" and h.get("sec-fetch-site") != "same-origin":
            raise HTTPException(403, "Download the file from the data room itself")
        with db.tx(uid) as c:
            if not c.execute("select my_file_can_download(%s) as ok", (file_id,)).fetchone()["ok"]:
                raise HTTPException(404, "Not found")
            staff = c.execute("select is_staff() as ok").fetchone()["ok"]
            if staff:
                f = one(c, """select f.name, fv.storage_key, fv.wrapped_key, fv.aad, fo.kind as orig_kind, fo.storage_key as orig_key,
                                     fo.wrapped_key as orig_wrapped, fo.aad as orig_aad
                              from file f join file_version fv on fv.file_id = f.id and fv.version = f.version
                              left join file_original fo on fo.file_id = f.id and fo.version = f.version
                              where f.id = %s and f.status not in ('removed', 'blocked', 'checking')""", (file_id,))
                c.execute("select file_downloaded(%s)", (file_id,))
            elif not session:                    # a download is a visit: it gets a marked copy like any opening
                opened = one(c, "select * from open_document(%s, %s, %s)",
                             (file_id, _ip(request), request.headers.get("user-agent", "")[:300]))
                if opened["session_id"] is None:     # held, or their line is being prepared: nothing, never main
                    return JSONResponse({"status": "preparing", "session": None}, status_code=202)
                session = str(opened["session_id"])
        if staff:
            if f["orig_key"]:
                data = decrypt_bytes(store.get(f["orig_key"]), master, bytes(f["orig_wrapped"]), f["orig_aad"])
                stem, ext = f["name"].rsplit(".", 1)[0] if "." in f["name"] else f["name"], f["orig_kind"]
            else:
                data = decrypt_bytes(store.get(f["storage_key"]), master, bytes(f["wrapped_key"]), f["aad"])
                stem, ext = f["name"].rsplit(".", 1)[0] if f["name"].lower().endswith(".pdf") else f["name"], "pdf"
            return Response(data, media_type=mimetypes.guess_type(f"x.{ext}")[0] or "application/octet-stream",
                            headers={"Content-Disposition": disposition(f"{stem}.{ext}"), "Cache-Control": "no-store"})
        with db.tx(uid) as c:
            sc = one(c, "select * from session_copy(%s)", (session,))
            if str(sc["file_id"]) != file_id:
                raise HTTPException(404, "Not found")
            name = one(c, "select name from file where id = %s", (file_id,))["name"]
        if sc["copy_version"] != sc["file_version"]:
            return JSONResponse({"status": "updated"}, status_code=409)
        if sc["pages_done"] < (sc["pages"] or 0):
            return JSONResponse({"status": "preparing", "session": session, "pages_done": sc["pages_done"], "pages": sc["pages"]}, status_code=202)
        code = sc["code"]
        label = f"{sc['email']}  ·  {code[:4]}-{code[4:]}  ·  {sc['started_at']:%d %b %Y %H:%M} UTC"
        # Every page at print resolution (copies.PRINT_W, about 200 dpi), built like a page on screen and
        # logged the same way, so a crop of the download is traced like a crop of a screenshot.
        with db.tx(uid) as c:
            src = one(c, "select * from session_source(%s)", (session,))
        pdf = visit_pdf(uid, session, src)
        waiting = JSONResponse({"status": "preparing", "session": session, "pages_done": sc["pages_done"], "pages": sc["pages"]}, status_code=202)
        if pdf is None:
            return waiting
        images, sent = [], []
        for n in range(1, (sc["pages"] or 0) + 1):
            try:
                img = copies.sent_page(store, master, str(sc["copy_id"]), session, n, copies.PRINT_W, code, settings.mark_key, label,
                                       pdf[0], pdf[1], keep=False)
            except lines.Pending:                # a branch's rendition being built: wait, never main (042)
                return waiting
            except lines.Unavailable:
                raise HTTPException(404, "Not found") from None
            images.append(img)
            sent.append((session, n, copies.PRINT_W, img.shape[0], "page", copies.pixel_hash(img), label, copies.RECIPE))
        data = pages_pdf(images)
        with db.tx(uid) as c:
            for row in sent:
                c.execute("select record_sent(%s, %s, %s, %s, %s, %s, %s, %s)", row)
            c.execute("select file_downloaded(%s)", (file_id,))
            send_alerts(c, file_id, "download")
        stem = name.rsplit(".", 1)[0] if "." in name else name
        return Response(data, media_type="application/pdf",
                        headers={"Content-Disposition": disposition(f"{stem} (marked).pdf"), "Cache-Control": "no-store"})

    # ------------------------------------------------------------------ viewing
    PREP_WAIT = 2.5                              # seconds a page request waits for its copy to reach it
    _prep_waiters = threading.BoundedSemaphore(8)  # per API process; the rest are answered "preparing" at once

    def source_pdf(src: dict):
        """The clean PDF a visit reads, decrypted only when a page of it is not already in memory."""
        return lambda: warm.plain(store, master, src["storage_key"], src["wrapped_key"], src["aad"])

    def visit_pdf(uid: str, sid: str, src: dict):
        """(cache key, loader) of the PDF a visit reads: main's version from session_source, or for a branch
        visit (session_source gives a row of nulls) its rendition through Package F's reader (lines.read),
        keyed on the rendition's content. The loader runs only when a page is not already drawn, and raises
        lines.Pending (answer 202) or lines.Unavailable (404); it never falls back to main. None when the
        visit's line moved since session_copy was read."""
        if src["storage_key"] is not None:
            return src["storage_key"], source_pdf(src)
        with db.tx(uid) as c:
            ln = c.execute("select * from session_line(%s)", (sid,)).fetchone()
        if ln is None:
            return None
        return lines.cache_key(ln["content_key"]), lambda: lines.read(db, uid, ln["file_id"], ln["rendition_id"], ln["version"],
                                                                     store=store, master=master)

    @app.get("/api/sessions/{sid}/pages/{n}")
    def page(sid: str, n: int, request: Request, w: int | None = None, s: int = 0, uid: str = Depends(user)):
        """One page of a visit, marked to the person.

        With `w` (a width on the ladder, copies.on_ladder) and `s` (strip number): one full-width
        strip of the page drawn at exactly w pixels, as PNG. The viewer asks for the width the page
        covers on the screen in device pixels, so text is sharp and a screenshot is pixel-exact.
        Without `w`: the whole page at 1224 as one lossless WebP (logged as a recipe like any page; nothing kept).

        With the header `x-prefetch: 1` the viewer is fetching the page ahead of the reader. It is
        counted against the page rate and recorded as sent (record_sent) like any other, but not as
        opened (page_view): the viewer says so through /shown when it actually draws the page."""
        if w is not None and (not copies.on_ladder(w) or s < 0):
            raise HTTPException(400, "Not a page size this server draws")
        h = request.headers
        waited, deadline, asked = False, None, False
        try:
            while True:
                with db.tx(uid) as c:
                    sc = one(c, "select * from session_copy(%s)", (sid,))       # nothing comes back once access is withdrawn
                    if sc["copy_status"] == "evicted" and not asked:
                        # a copy evicted from the cache (copycache.py, 059) is built again, page 1 first; any other copy is left as it is
                        c.execute("select copy_rebuild(%s)", (sc["copy_id"],))
                        asked = True
                if sc["copy_version"] != sc["file_version"]:   # the file moved on; the viewer offers the new version
                    return JSONResponse({"status": "updated", "updated_at": sc["updated_at"].isoformat() if sc["updated_at"] else None}, status_code=409)
                if n < 1 or n > (sc["pages"] or 0):
                    raise HTTPException(404, "Not found")
                if sc["pages_done"] >= n:
                    break
                # Their copy is still being prepared (a new version, a first opening). A page someone is looking at
                # waits here for a moment and goes out the moment it is ready, instead of the viewer asking again
                # 1.5 s later. Pages fetched ahead never wait, and only a few requests per process wait at once.
                if deadline is None and h.get("x-prefetch") != "1" and _prep_waiters.acquire(blocking=False):
                    waited, deadline = True, time.monotonic() + PREP_WAIT
                if deadline is None or time.monotonic() >= deadline:
                    return JSONResponse({"status": "preparing", "pages_done": sc["pages_done"]}, status_code=202,
                                        headers={"X-Waited": "1"} if waited else None)
                time.sleep(0.05)
        finally:
            if waited:
                _prep_waiters.release()
        from_viewer = h.get("x-requested-with") == "dataroom" and h.get("sec-fetch-site", "same-origin") == "same-origin"
        ahead = h.get("x-prefetch") == "1"
        with db.tx(uid) as c:
            allowed = c.execute("select record_fetch(%s, %s, %s, %s, %s, %s, %s, %s) as ok",
                                (sid, n, _ip(request), h.get("user-agent", ""), from_viewer, cfg.get()["page_rate"], w, s if w else None)).fetchone()["ok"]
            src = one(c, "select * from session_source(%s)", (sid,)) if allowed and w else None
        if not allowed:                          # faster than anyone reads; the viewer waits and asks again
            return JSONResponse({"status": "slow down"}, status_code=429, headers={"Retry-After": "2"})
        pdf = visit_pdf(uid, sid, src) if src is not None else None
        if src is not None and pdf is None:      # their line moved a moment ago: the next request is told "updated"
            return JSONResponse({"status": "preparing", "pages_done": sc["pages_done"]}, status_code=202)
        code = sc["code"]
        label = f"{sc['email']}  ·  {code[:4]}-{code[4:]}  ·  {sc['started_at']:%d %b %Y %H:%M} UTC"
        if w is None:
            # Without a width (visits opened before 13 Nov 2026, and nothing the viewer sends now): the whole page at
            # 1224, built like any page and logged as a recipe and pixel hash (page_sent), never kept as an image.
            with db.tx(uid) as c:
                src = one(c, "select * from session_source(%s)", (sid,))
            pdf = visit_pdf(uid, sid, src)
            if pdf is None:
                return JSONResponse({"status": "preparing", "pages_done": sc["pages_done"]}, status_code=202)
            try:
                img = copies.sent_page(store, master, str(sc["copy_id"]), sid, n, copies.WIDTH, code, settings.mark_key, label, pdf[0], pdf[1], shed=True)
            except lines.Pending:
                return JSONResponse({"status": "preparing", "pages_done": sc["pages_done"]}, status_code=202)
            except lines.Unavailable:
                raise HTTPException(404, "Not found") from None
            with db.tx(uid) as c:
                c.execute("select record_sent(%s, %s, %s, %s, %s, %s, %s, %s)",
                          (sid, n, copies.WIDTH, img.shape[0], "page", copies.pixel_hash(img), label, copies.RECIPE))
                if not ahead:
                    c.execute("insert into page_view (session_id, page_no, seconds) values (%s, %s, 0) on conflict do nothing", (sid, n))
            return Response(copies.webp(img), media_type="image/webp")
        try:
            img = copies.sent_page(store, master, str(sc["copy_id"]), sid, n, w, code, settings.mark_key, label, pdf[0], pdf[1], shed=True)
        except ValueError:
            raise HTTPException(400, "This page is too large to draw at that size") from None
        except lines.Pending:                    # a branch's rendition being built (or evicted and rebuilt): wait, never main (042)
            return JSONResponse({"status": "preparing", "pages_done": sc["pages_done"]}, status_code=202)
        except lines.Unavailable:
            raise HTTPException(404, "Not found") from None
        bounds = copies.strips(img.shape[0])
        if s >= len(bounds):
            raise HTTPException(404, "Not found")
        part = img[bounds[s][0]:bounds[s][1]]
        with db.tx(uid) as c:
            c.execute("select record_sent(%s, %s, %s, %s, %s, %s, %s, %s)", (sid, n, w, img.shape[0], str(s), copies.pixel_hash(part), label, copies.RECIPE))
            if not ahead:
                c.execute("insert into page_view (session_id, page_no, seconds) values (%s, %s, 0) on conflict do nothing", (sid, n))
        return Response(copies.webp(part), media_type="image/webp",
                        headers={"X-Page-Height": str(img.shape[0]), "X-Strips": str(len(bounds)), "X-Strip-Height": str(copies.STRIP_H)})

    @app.post("/api/sessions/{sid}/pages/{n}/shown")
    def shown(sid: str, n: int, uid: str = Depends(user)):
        """A page fetched ahead (x-prefetch) has been drawn in the viewer: from now on it counts as
        opened, as it would had it been fetched at this moment."""
        with db.tx(uid) as c:
            sc = one(c, "select * from session_copy(%s)", (sid,))
            if n < 1 or n > (sc["pages"] or 0):
                raise HTTPException(404, "Not found")
            c.execute("insert into page_view (session_id, page_no, seconds) values (%s, %s, 0) on conflict do nothing", (sid, n))
        return {"ok": True}

    @app.get("/api/sessions/{sid}/find")
    def session_find(sid: str, q: str = "", uid: str = Depends(user)):
        """Where the words of a search sit on the pages of a visit, to mark them in the viewer. Anyone
        reading the document may ask: the boxes say nothing the pages do not already show."""
        ts = text_search.terms(q.strip()[:200])
        with db.tx(uid) as c:
            sc = one(c, "select * from session_copy(%s)", (sid,))       # nothing once access is withdrawn
            src = one(c, "select * from session_text_source(%s)", (sid,))
        if sc["copy_version"] != sc["file_version"]:
            return JSONResponse({"status": "updated"}, status_code=409)
        pages: dict[str, list] = {}
        if ts:
            got = visit_pdf(uid, sid, src)       # a branch visit: its rendition through F's reader, never main's text (042)
            if got is None:
                return JSONResponse({"status": "preparing"}, status_code=202)
            try:
                pdf = got[1]()
            except lines.Pending:
                return JSONResponse({"status": "preparing"}, status_code=202)
            except lines.Unavailable:
                raise HTTPException(404, "Not found") from None
            for t in ts:
                for b in redact.find(pdf, t, max_hits=500, loose_pages=set(src["ocr_pages"] or [])):
                    pages.setdefault(str(b.page), []).append([round(b.x, 5), round(b.y, 5), round(b.w, 5), round(b.h, 5)])
        return {"terms": ts, "pages": pages, "total": sum(len(v) for v in pages.values())}

    # ------------------------------------------------------------------ comparing versions (redline)
    # Two versions side by side with what changed marked on the pages (dataroom/redline.py). Each side
    # is a visit on the person's own marked copy of that version, drawn and logged exactly like the
    # viewer's pages, so a screenshot of a comparison is traced like any other. Who may compare is
    # decided by the database (db/migrations/022_compare.sql). The browser gets positions, not words.
    SHEET_MESSAGE = ("Spreadsheets cannot be compared yet. They are shown as sheets, "
                     "and comparing them cell by cell is not built.")

    def scan_message(version: int) -> str:
        return (f"Version {version} is a scanned document, so its words cannot be compared yet. "
                "Comparing scans needs text recognition, which is being built.")

    @app.get("/api/files/{file_id}/compare")
    def compare_versions(file_id: str, uid: str = Depends(user)):
        """The versions the caller may compare, newest first, and whether the room allows outside people to."""
        with db.tx(uid) as c:
            f = one(c, """select f.id, f.room_id, f.kind, r.outside_compare,
                                 case when not f.lined or is_staff() or (my_line(f.id)).rendition_id = main_rendition() then f.version end as version
                          from file f join room r on r.id = f.room_id where f.id = %s""", (file_id,))
            staff = c.execute("select is_staff() as ok").fetchone()["ok"]
            if staff:
                need(c, None, f["room_id"])
            # someone on a branch compares nothing of main's and is never told main's version number (042)
            vs = c.execute("select * from comparable_versions(%s)", (file_id,)).fetchall()
        # "sheet": a spreadsheet is shown as a sheet, which is not compared yet (the browser says so)
        return {"versions": vs, "current": f["version"], "room_allows": bool(staff or f["outside_compare"]),
                "sheet": (f["kind"] or "").lower() in sheet_api.SHEET_KINDS}

    @app.post("/api/files/{file_id}/compare")
    def compare_open(file_id: str, body: CompareIn, request: Request, uid: str = Depends(user)):
        """Start comparing two versions: finds the differences (once per pair of versions) and opens
        one visit per side on the caller's own marked copies."""
        if body.old >= body.new:
            raise HTTPException(400, "Pick an earlier and a later version")
        with db.tx(uid) as c:
            f = one(c, "select f.id, f.room_id, f.kind, r.outside_compare from file f join room r on r.id = f.room_id where f.id = %s", (file_id,))
            staff = c.execute("select is_staff() as ok").fetchone()["ok"]
            if staff:
                need(c, None, f["room_id"])
                need_version(c, file_id, body.old)
            if (f["kind"] or "").lower() in sheet_api.SHEET_KINDS:
                raise HTTPException(422, SHEET_MESSAGE)
            srcs = c.execute("select * from compare_sources(%s, %s, %s)", (file_id, body.old, body.new)).fetchall()
            waiting = c.execute("select versions_not_scanned(%s, %s) as v", (file_id, [body.old, body.new])).fetchone()["v"] if staff else []
        if len(srcs) != 2:
            if waiting:                         # 024: never a version the virus scanner has not passed
                raise HTTPException(409, f"Version {waiting[0]} has not passed the virus scan yet, so it cannot be compared. "
                                         "It can be once the scan is done.")
            if staff:
                raise HTTPException(404, "That version does not exist")
            raise HTTPException(403, "Comparing versions is not turned on in this room" if not f["outside_compare"]
                                else "You can compare the current version and earlier versions you have opened")
        old, new = srcs
        try:
            result = redline.get_result(store, master, file_id, body.old, body.new, source_pdf(old), source_pdf(new))
        except redline.NoText as e:
            raise HTTPException(422, scan_message(body.old if str(e) == "old" else body.new)) from None
        with db.tx(uid) as c:
            rows = c.execute("select * from open_compare(%s, %s, %s, %s, %s, %s)",
                             (file_id, body.old, body.new, redline.RECIPE, _ip(request), request.headers.get("user-agent", "")[:300])).fetchall()
        sides = {r["side"]: {k: r[k] for k in ("session_id", "code", "copy_status", "pages_done", "pages")} for r in rows}
        return {"compare_id": rows[0]["compare_id"], "old_version": body.old, "new_version": body.new, **sides, **redline.public(result)}

    @app.get("/api/compare/sessions/{sid}/pages/{n}")
    def compare_page(sid: str, n: int, request: Request, w: int, s: int = 0, uid: str = Depends(user)):
        """One strip of a page of one side of a comparison, drawn at w device pixels, as PNG. Built and
        logged exactly as the viewer's pages (see page()), with the changes drawn in before the marks."""
        if not copies.on_ladder(w) or s < 0:
            raise HTTPException(400, "Not a page size this server draws")
        with db.tx(uid) as c:
            sc = one(c, "select * from compare_copy(%s)", (sid,))       # nothing comes back once either version is out of reach
            other = c.execute("select * from compare_sources(%s, %s, %s)", (sc["file_id"], sc["old_version"], sc["new_version"])).fetchall()
        if sc["recipe"] != redline.RECIPE or len(other) != 2:  # the way changes are drawn has moved on; the page opens it again
            return JSONResponse({"status": "updated"}, status_code=409)
        if n < 1 or n > (sc["pages"] or 0):
            raise HTTPException(404, "Not found")
        if sc["pages_done"] < n:
            return JSONResponse({"status": "preparing", "pages_done": sc["pages_done"]}, status_code=202)
        h = request.headers
        from_viewer = h.get("x-requested-with") == "dataroom" and h.get("sec-fetch-site", "same-origin") == "same-origin"
        with db.tx(uid) as c:
            allowed = c.execute("select record_fetch(%s, %s, %s, %s, %s, %s, %s, %s) as ok",
                                (sid, n, _ip(request), h.get("user-agent", ""), from_viewer, cfg.get()["page_rate"], w, s)).fetchone()["ok"]
        if not allowed:
            return JSONResponse({"status": "slow down"}, status_code=429, headers={"Retry-After": "2"})
        try:
            result = redline.get_result(store, master, str(sc["file_id"]), sc["old_version"], sc["new_version"], source_pdf(other[0]), source_pdf(other[1]))
        except redline.NoText:
            raise HTTPException(422, scan_message(sc["version"])) from None
        code = sc["code"]
        label = f"{sc['email']}  ·  {code[:4]}-{code[4:]}  ·  {sc['started_at']:%d %b %Y %H:%M} UTC"
        try:
            img = redline.sent_page(store, master, str(sc["copy_id"]), sid, n, w, code, settings.mark_key, label,
                                    sc["storage_key"], source_pdf(sc), result, sc["side"])
        except ValueError:
            raise HTTPException(400, "This page is too large to draw at that size") from None
        bounds = copies.strips(img.shape[0])
        if s >= len(bounds):
            raise HTTPException(404, "Not found")
        part = img[bounds[s][0]:bounds[s][1]]
        with db.tx(uid) as c:
            c.execute("select record_sent(%s, %s, %s, %s, %s, %s, %s, %s)", (sid, n, w, img.shape[0], str(s), copies.pixel_hash(part), label, copies.RECIPE))
            c.execute("insert into page_view (session_id, page_no, seconds) values (%s, %s, 0) on conflict do nothing", (sid, n))
        return Response(copies.webp(part), media_type="image/webp",
                        headers={"X-Page-Height": str(img.shape[0]), "X-Strips": str(len(bounds)), "X-Strip-Height": str(copies.STRIP_H)})

    @app.get("/api/version-sessions/{sid}/pages/{n}")
    def version_page(sid: str, n: int, request: Request, w: int, s: int = 0, uid: str = Depends(user)):
        """One strip of a page of an earlier version opened from Version history (open_version): built, marked
        and logged as the viewer's pages are, on the compare visit's own marked copy, with no changes drawn."""
        if not copies.on_ladder(w) or s < 0:
            raise HTTPException(400, "Not a page size this server draws")
        with db.tx(uid) as c:
            sc = one(c, "select * from compare_copy(%s)", (sid,))
        if sc["side"] != "old":
            raise HTTPException(404, "Not found")
        if n < 1 or n > (sc["pages"] or 0):
            raise HTTPException(404, "Not found")
        if sc["pages_done"] < n:
            return JSONResponse({"status": "preparing", "pages_done": sc["pages_done"]}, status_code=202)
        h = request.headers
        from_viewer = h.get("x-requested-with") == "dataroom" and h.get("sec-fetch-site", "same-origin") == "same-origin"
        with db.tx(uid) as c:
            allowed = c.execute("select record_fetch(%s, %s, %s, %s, %s, %s, %s, %s) as ok",
                                (sid, n, _ip(request), h.get("user-agent", ""), from_viewer, cfg.get()["page_rate"], w, s)).fetchone()["ok"]
        if not allowed:
            return JSONResponse({"status": "slow down"}, status_code=429, headers={"Retry-After": "2"})
        code = sc["code"]
        label = f"{sc['email']}  ·  {code[:4]}-{code[4:]}  ·  {sc['started_at']:%d %b %Y %H:%M} UTC"
        try:
            img = copies.sent_page(store, master, str(sc["copy_id"]), sid, n, w, code, settings.mark_key, label, sc["storage_key"], source_pdf(sc), shed=True)
        except ValueError:
            raise HTTPException(400, "This page is too large to draw at that size") from None
        bounds = copies.strips(img.shape[0])
        if s >= len(bounds):
            raise HTTPException(404, "Not found")
        part = img[bounds[s][0]:bounds[s][1]]
        with db.tx(uid) as c:
            c.execute("select record_sent(%s, %s, %s, %s, %s, %s, %s, %s)", (sid, n, w, img.shape[0], str(s), copies.pixel_hash(part), label, copies.RECIPE))
            c.execute("insert into page_view (session_id, page_no, seconds) values (%s, %s, 0) on conflict do nothing", (sid, n))
        return Response(copies.webp(part), media_type="image/webp",
                        headers={"X-Page-Height": str(img.shape[0]), "X-Strips": str(len(bounds)), "X-Strip-Height": str(copies.STRIP_H)})

    @app.get("/api/files/{file_id}/thumb")
    def file_thumb(file_id: str, uid: str = Depends(user)):
        """The first page for the grid view, drawn from the clean page at CARD_W (body text is a grey blur), so it
        names nobody; it was the first viewer's marked copy, shown to everyone (security review L15). 202 while
        there is nothing to draw yet; the page shows the file-type icon until then."""
        with db.tx(uid) as c:
            t = c.execute("select * from file_card_source(%s)", (file_id,)).fetchone()
        if not t:
            return JSONResponse({"status": "preparing"}, status_code=202)
        r = t["rendition_id"]                  # 042: the card of what the caller is served; main's when null
        key = f"thumbs/{file_id}/v{t['version']}.clean.bin" if r is None else f"thumbs/{file_id}/r{r}.clean.bin"
        if store.exists(key):
            data = copies._open(store.get(key), master, key)
        else:
            if r is None:
                src = lambda: warm.plain(store, master, t["storage_key"], bytes(t["wrapped_key"]), t["aad"])    # noqa: E731
                pdf_key = t["storage_key"]
            else:
                src = lambda: lines.read(db, uid, file_id, r, t["version"], store=store, master=master)  # noqa: E731
                pdf_key = f"rendition-card/{r}"
            try:
                img = copies.clean_render(pdf_key, src, 1, copies.CARD_W)
            except (lines.Pending, lines.Unavailable):
                return JSONResponse({"status": "preparing"}, status_code=202)
            buf = io.BytesIO()
            Image.fromarray(img).save(buf, "WEBP", quality=70, method=4)
            data = buf.getvalue()
            store.put(key, copies._seal(data, master, key))
        return Response(data, media_type="image/webp",
                        headers={"Cache-Control": "private, max-age=86400", "ETag": f'"{file_id}-{t["version"]}{"-" + str(r) if r else ""}"'})

    @app.get("/api/sessions/{sid}/thumbs/{n}")
    def thumb(sid: str, n: int, uid: str = Depends(user)):
        """A small picture of one page for the page rail. At this size the text cannot be read, so it is
        not counted against the page rate and carries no visible mark."""
        with db.tx(uid) as c:
            sc = one(c, "select * from session_copy(%s)", (sid,))
        if sc["copy_version"] != sc["file_version"]:
            return JSONResponse({"status": "updated"}, status_code=409)
        if n < 1 or n > (sc["pages"] or 0):
            raise HTTPException(404, "Not found")
        if sc["pages_done"] < n:
            if sc["copy_status"] == "evicted":     # evicted from the cache (copycache.py): built again, page 1 first
                with db.tx(uid) as c:
                    c.execute("select copy_rebuild(%s)", (sc["copy_id"],))
            return JSONResponse({"status": "preparing"}, status_code=202)
        return Response(copies.page_thumb(store, master, str(sc["copy_id"]), sc["copy_version"], n), media_type="image/webp",
                        headers={"Cache-Control": "private, max-age=3600"})

    @app.post("/api/sessions/{sid}/pages/{n}/seen")
    def seen(sid: str, n: int, body: SeenIn, uid: str = Depends(user)):
        with db.tx(uid) as c:
            # 058: outside people only add reading records, through page_seen (a page the visit has, seconds only grow)
            c.execute("select page_seen(%s, %s, %s)", (sid, n, body.seconds))
        return {"ok": True}

    @app.get("/api/files/{file_id}/reading")
    def reading(file_id: str, uid: str = Depends(user)):
        """Who read which pages, or which sheets of a workbook, and for how long. One row per person and
        page (page_no) or per person and sheet (sheet_no, its name, and how many sheets the workbook shows).
        Fetched only when a staff member asks for it."""
        with db.tx(uid) as c:
            need_on(c, "oversight.activity", "file", file_id)
            return c.execute("""select a.name, a.email, o.name as org, pv.page_no, null::int as sheet_no, null::text as sheet, null::int as sheets,
                                       sum(pv.seconds)::int as seconds, max(vs.started_at) as last_visit
                                from page_view pv join view_session vs on vs.id = pv.session_id join account a on a.id = vs.account_id join org o on o.id = a.org_id
                                where vs.file_id = %(f)s group by a.id, a.name, a.email, o.name, pv.page_no
                                union all
                                select a.name, a.email, o.name, null, sv.sheet_no, coalesce(sl.names[sv.sheet_no], 'Sheet ' || sv.sheet_no),
                                       cardinality(array_remove(sl.names, null)), sum(sv.seconds)::int, max(vs.started_at)
                                from sheet_view sv join view_session vs on vs.id = sv.session_id join marked_copy m on m.id = vs.copy_id
                                join account a on a.id = vs.account_id join org o on o.id = a.org_id
                                left join sheet_layout sl on sl.file_id = vs.file_id and sl.version = m.version
                                                         and sl.rendition_id is not distinct from m.rendition_id
                                where vs.file_id = %(f)s group by a.id, a.name, a.email, o.name, sv.sheet_no, sl.names
                                order by 1, 4 nulls last, 5""", {"f": file_id}).fetchall()

    # ------------------------------------------------------------------ comments
    @app.get("/api/rooms/{rid}/threads")
    def threads(rid: str, file_id: str | None = None, uid: str = Depends(user)):
        with db.tx(uid) as c:
            staff = c.execute("select is_staff() as ok").fetchone()["ok"]
            rows = c.execute("""
                select t.id, t.file_id, t.page_no, t.visibility, t.vis_org_id, t.vis_group_id, t.created_at, t.resolved_at, t.assignee_id,
                       (select o.name from org o where o.id = t.vis_org_id) as vis_org, (select g.name from room_group g where g.id = t.vis_group_id) as vis_group,
                       (select a.name from account a where a.id = t.assignee_id) as assignee,
                       (select r.read_at from thread_read r where r.thread_id = t.id and r.account_id = me()) as read_at,
                       (select json_agg(json_build_object('id', c.id, 'author', c.author_name, 'org', c.author_org, 'staff', c.author_staff,
                                                          'mine', c.author_id = me(), 'body', c.body, 'at', c.created_at) order by c.created_at)
                          from comment c where c.thread_id = t.id) as comments
                from thread t where t.room_id = %s and (%s::uuid is null or t.file_id = %s::uuid) order by t.created_at desc""", (rid, file_id, file_id)).fetchall()
            if not staff:                        # who owns an answer inside Surge is Surge's business
                for r in rows:
                    r["assignee_id"] = r["assignee"] = None
            return rows

    @app.post("/api/threads/{tid}/read")
    def thread_read(tid: str, uid: str = Depends(user)):
        """Mark a thread read up to now for the person signed in. Policies limit it to threads they can see."""
        with db.tx(uid) as c:
            one(c, "select id from thread where id = %s", (tid,))
            c.execute("""insert into thread_read (thread_id, account_id) values (%s, me())
                         on conflict (account_id, thread_id) do update set read_at = now()""", (tid,))
        return {"ok": True}

    @app.post("/api/threads/{tid}/assign")
    def thread_assign(tid: str, body: AssignIn, uid: str = Depends(user)):
        with db.tx(uid) as c:
            staff_only(c)
            need_on(c, "questions.answer", "thread", tid)
            t = one(c, "update thread set assignee_id = %s where id = %s returning room_id", (body.account_id, tid))
            c.execute("select log('thread.assigned', %s, %s)", (t["room_id"], Jsonb({"thread": tid, "to": body.account_id})))
        return {"ok": True}

    @app.post("/api/threads/{tid}/reopen")
    def thread_reopen(tid: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            staff_only(c)
            need_on(c, "questions.answer", "thread", tid)
            one(c, "update thread set resolved_at = null where id = %s returning id", (tid,))
        return {"ok": True}

    @app.post("/api/rooms/{rid}/threads")
    def thread_create(rid: str, body: ThreadIn, uid: str = Depends(user)):
        with db.tx(uid) as c:
            if c.execute("select is_staff() as ok").fetchone()["ok"]:
                need(c, "questions.answer", rid)
                if body.visibility not in ("internal", "org", "group", "all"):
                    raise HTTPException(400, "Unknown visibility")
                vis, org, grp = body.visibility, body.vis_org_id if body.visibility == "org" else None, body.vis_group_id if body.visibility == "group" else None
            else:                                # outside people always write to Surge and their own firm, whatever they send
                if not c.execute("select qa_open(%s) as ok", (rid,)).fetchone()["ok"]:
                    raise HTTPException(403, "Surge has turned off questions in this room")
                vis, org, grp = "org", c.execute("select my_org() as id").fetchone()["id"], None
            tid = c.execute("insert into thread (room_id, file_id, page_no, visibility, vis_org_id, vis_group_id, created_by) values (%s, %s, %s, %s, %s, %s, me()) returning id",
                            (rid, body.file_id, body.page_no, vis, org, grp)).fetchone()["id"]
            c.execute("insert into comment (thread_id, author_id, body) values (%s, me(), %s)", (tid, body.body))
            c.execute("insert into thread_read (thread_id, account_id) values (%s, me())", (tid,))
            c.execute("select log('comment.added', %s, %s)", (rid, Jsonb({"thread": str(tid), "visibility": vis})))
        return {"id": tid, "visibility": vis}

    @app.post("/api/threads/{tid}/comments")
    def comment_add(tid: str, body: BodyIn, uid: str = Depends(user)):
        with db.tx(uid) as c:
            t = one(c, "select room_id, visibility from thread where id = %s", (tid,))
            if c.execute("select is_staff() as ok").fetchone()["ok"]:
                need(c, "questions.answer", t["room_id"])
            elif not c.execute("select qa_open(%s) as ok", (t["room_id"],)).fetchone()["ok"]:
                raise HTTPException(403, "Surge has turned off questions in this room")
            c.execute("insert into comment (thread_id, author_id, body) values (%s, me(), %s)", (tid, body.body))
            c.execute("""insert into thread_read (thread_id, account_id) values (%s, me())
                         on conflict (account_id, thread_id) do update set read_at = now()""", (tid,))
            c.execute("select log('comment.added', %s, %s)", (t["room_id"], Jsonb({"thread": tid, "visibility": t["visibility"]})))
        return {"ok": True}

    @app.post("/api/threads/{tid}/resolve")
    def thread_resolve(tid: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            staff_only(c)
            need_on(c, "questions.answer", "thread", tid)
            one(c, "update thread set resolved_at = coalesce(resolved_at, now()) where id = %s returning id", (tid,))
        return {"ok": True}

    # ------------------------------------------------------------------ activity and tracing (staff)
    @app.get("/api/rooms/{rid}/activity")
    def activity(rid: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            need(c, "oversight.activity", rid)
            return c.execute("""select au.id, au.at, au.action, au.detail, a.name as actor, a.email as actor_email, o.name as actor_org
                                from audit au left join account a on a.id = au.actor_id left join org o on o.id = a.org_id where au.room_id = %s order by au.id desc limit 300""", (rid,)).fetchall()

    # A branch rendition's PDF as F's reader gave it to a trace, by content (042). At most TRACED are kept; one
    # that was let go while a trace still reads it is read again through the reader that first gave it (it was
    # cleared whole at 8 entries, and clean_pdf then failed with a KeyError: a 500 with more than 8 renditions).
    TRACED = 8
    _traced: "OrderedDict[str, bytes]" = OrderedDict()
    _traced_src: "OrderedDict[str, Callable[[], bytes]]" = OrderedDict()
    _traced_lock = threading.Lock()

    def traced_put(key: str, read: Callable[[], bytes]) -> None:
        with _traced_lock:
            if key in _traced:
                _traced.move_to_end(key)
                _traced_src[key] = read
                return
        data = read()
        with _traced_lock:
            _traced[key], _traced_src[key] = data, read
            _traced_src.move_to_end(key)
            while len(_traced) > TRACED:
                _traced.popitem(last=False)
            while len(_traced_src) > 32 * TRACED:
                _traced_src.popitem(last=False)

    def traced_get(key: str) -> bytes:
        with _traced_lock:
            data, read = _traced.get(key), _traced_src.get(key)
        if data is not None:
            return data
        if read is None:
            raise HTTPException(409, "This render is being prepared again. Try the trace again in a minute.")
        data = read()
        with _traced_lock:
            _traced[key] = data
            while len(_traced) > TRACED:
                _traced.popitem(last=False)
        return data

    app.state.traced = (traced_put, traced_get)          # for tests

    @lru_cache(maxsize=4)
    def clean_pdf(file_id: str, version: int, storage_key: str, wrapped: bytes, aad: str) -> bytes:
        if storage_key.startswith("rendition/"):
            return traced_get(storage_key)
        return decrypt_bytes(store.get(storage_key), master, wrapped, aad)

    @lru_cache(maxsize=4)
    def clean_pages(file_id: str, version: int, storage_key: str, wrapped: bytes, aad: str):
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "clean.pdf"
            pdf.write_bytes(clean_pdf(file_id, version, storage_key, wrapped, aad))
            return list(pipeline.render_pdf(pdf, copies.WIDTH))

    def leak_image(image: UploadFile):
        raw = image.file.read(30 * 1024 * 1024 + 1)
        if len(raw) > 30 * 1024 * 1024:
            raise HTTPException(413, "The image is larger than 30 MB")
        try:
            return copies.as_srgb(Image.open(io.BytesIO(raw)))
        except Exception:
            raise HTTPException(400, "That file is not an image") from None

    @app.post("/api/files/{file_id}/trace")
    def trace(file_id: str, image: UploadFile, uid: str = Depends(user)):
        # Who may trace is settled before the picture is opened: an image decoder is no place for a bidder's
        # upload (security review, 23 Nov 2026). trace_file checks the same again.
        with db.tx(uid) as c:
            staff_only(c)
            f = one(c, "select room_id from file where id = %s and storage_key is not null", (file_id,))
            need(c, "oversight.trace", f["room_id"])
        return trace_file(file_id, leak_image(image), uid)

    @app.post("/api/rooms/{rid}/trace/find")
    def trace_find(rid: str, image: UploadFile, uid: str = Depends(user)):
        """Trace a leaked picture in one room without saying which document it is from."""
        if not UUID_RE.match(rid):
            raise HTTPException(404, "Not found")
        raw = read_leak(image)
        with db.tx(uid) as c:
            staff_only(c)
            need(c, "oversight.trace", rid)
            name = c.execute("select name from room where id = %s", (rid,)).fetchone()
        return find_in(raw, [(rid, name["name"] if name else "")], uid)

    @app.post("/api/trace/find")
    def trace_find_all(image: UploadFile, uid: str = Depends(user)):
        """Trace a leaked picture across every open room this person may trace in (13 Nov, Ram: the room
        should not matter). The picture is read once; each room is then tried as in the one-room route."""
        raw = read_leak(image)
        with db.tx(uid) as c:
            staff_only(c)
            rows = c.execute("select id::text as id, name from room where closed_at is null "
                             "and can_in_room('oversight.trace', id) order by created_at desc").fetchall()
        if not rows:
            raise HTTPException(403, "Your role cannot trace leaks in any room")
        return find_in(raw, [(r["id"], r["name"]) for r in rows], uid)

    def read_leak(image: UploadFile) -> bytes:
        raw = image.file.read(30 * 1024 * 1024 + 1)
        if len(raw) > 30 * 1024 * 1024:
            raise HTTPException(413, "The image is larger than 30 MB")
        return raw

    def find_in(raw: bytes, rooms: list, uid: str) -> dict:
        """The picture is opened and read once in the sandboxed document service (ocr.py, job "numbers"),
        never here: back come its pixels, its numbers and its words with their boxes, as JSON. Then
        both lookups run on that, room by room: the words against the pages (textindex.find_pages), and
        the numbers against the spreadsheets (sheet_api.trace_sheets). Whichever names a reader wins;
        failing that, whichever placed the picture with more confidence is reported. `rooms` are
        (id, name) pairs the caller has already checked Trace a leak for."""
        blank = {"found": False, "method": None, "page": None, "code": None, "version": None, "latest_version": None,
                 "person": None, "unassigned_copy": False, "file": None, "sheet": None, "read": None, "words": None, "room": None}
        if not convert.capabilities(spool).get("numbers"):
            return {**blank, "reason": "Reading a picture needs Tesseract in the document service, which is not installed on this server. "
                                       "Pick the document instead."}
        try:
            with tempfile.TemporaryDirectory() as tmp:
                leak, numbers, words = convert.read_picture(raw, Path(tmp), spool)
        except convert.NotAPicture:
            raise HTTPException(400, "That file is not an image") from None
        except convert.ConvertError as e:
            return {**blank, "reason": str(e)}
        names = dict(rooms)
        # pages: the files whose pages hold the picture's words where it shows them, best first across rooms
        cands = []
        if words:
            with db.tx(uid) as c:
                for rid, _ in rooms:
                    cands += [(rid, k) for k in textindex.find_pages(c, words, rid) if k.agree >= textindex.LEAK_AGREE]
            cands.sort(key=lambda t: -t[1].agree)
        paged = None
        for fid in list(dict.fromkeys(k.file_id for _, k in cands))[:textindex.TRACE_FILES]:
            rid, k = next((r, k) for r, k in cands if k.file_id == fid)
            got = trace_file(fid, leak, uid, numbers=numbers)
            got.update(file={"id": fid, "name": k.name}, words=k.agree, read=len(words), room={"id": rid, "name": names[rid]})
            if got["found"] or got.get("unassigned_copy"):
                return got
            if paged is None:
                got["page"] = got.get("page") or k.page
                got["reason"] = f"The picture is page {got['page']} of {k.name}, but no code could be read from it."
                paged = got
        # spreadsheets: the sheets whose numbers the picture's numbers agree on
        sheeted = None
        for rid, rname in rooms:
            with db.tx(uid) as c:
                need(c, "oversight.trace", rid)
                res = sheets["trace_sheets"](c, leak, rid, None, words=numbers)
                if res is None:
                    continue
                res["read"], res["room"] = len(numbers), {"id": rid, "name": rname}
                if res["found"] or res.get("unassigned_copy"):
                    c.execute("select log('leak.traced', %s, %s)", (rid, Jsonb({"file": res["file"]["id"] if res.get("file") else None,
                                                                                "found": res["found"], "code": res["code"], "sheet": True})))
                    return res
                if res.get("file") and sheeted is None:
                    sheeted = res
        # neither named anyone: the page match when its words agree, else the sheet placed by its numbers
        out = paged or sheeted or {**blank, "read": len(words),
                                   "reason": "Nothing matches the words or numbers in the picture. Pick the document to try it directly."}
        if out is not paged:
            rid = out["room"]["id"] if out.get("room") else rooms[0][0]
            with db.tx(uid) as c:
                c.execute("select log('leak.traced', %s, %s)", (rid, Jsonb({"file": out["file"]["id"] if out.get("file") else None,
                                                                            "found": False, "code": None})))
        return out

    def trace_file(file_id: str, leak, uid: str, numbers: list | None = None) -> dict:
        """Trace a leaked picture (plain pixels) against one file. `numbers` are the numbers already
        read from it in the document service, if any (else a spreadsheet's are read when needed)."""
        evicted: set[str] = set()                # copies whose pages left the cache (copycache.py), queued to be built again
        with db.tx(uid) as c:
            staff_only(c)
            f = one(c, "select id, room_id from file where id = %s and storage_key is not null", (file_id,))
            need(c, "oversight.trace", f["room_id"])
            vers = c.execute("""select version, storage_key, wrapped_key, aad, null::uuid as rendition from file_version
                                where file_id = %s order by version desc""", (file_id,)).fetchall()
            # 042: a copy of a branch's rendition was marked on that rendition's pages, so its leak is traced
            # against them. A rendition whose cached blob was evicted is queued to be built again (as any reader
            # of it would) and tried on the next trace; it is never traced against main's pages instead.
            rends = c.execute("""select r.id as rendition, r.base_version as version, r.content_key
                                 from rendition r where r.file_id = %s
                                   and exists (select 1 from marked_copy m where m.rendition_id = r.id and m.status in ('ready', 'building'))
                                 order by r.base_version desc, r.created_at desc""", (file_id,)).fetchall()
            cps = c.execute("""select m.id, m.code, m.version, m.rendition_id, m.pages_done, m.status, a.name, a.email, o.name as org,
                                      coalesce((select array_agg(vs.id::text) from view_session vs where vs.copy_id = m.id), '{}') as visits
                               from marked_copy m left join account a on a.id = m.account_id left join org o on o.id = a.org_id
                               where m.file_id = %s and m.status in ('ready', 'building', 'evicted', 'queued')""", (file_id,)).fetchall()
            # evicted (copycache.py) and queued again: the copy's pages are gone or on their way back, but its code still names
            # the person when the robust layer reads it

            sent = c.execute("""select vs.copy_id, ps.page_no, ps.width, ps.label, ps.recipe, ps.hashes,
                                       cv.old_version, cv.new_version, cv.recipe as compare_recipe
                                from page_sent ps join view_session vs on vs.id = ps.session_id
                                left join compare_visit cv on cv.id = vs.compare_id where vs.file_id = %s""", (file_id,)).fetchall()
            # A spreadsheet is read as a sheet first (sheet_api.py). If that names nobody, the pages
            # made from it are tried below exactly as for any other file.
            as_sheet = sheets["trace_sheets"](c, leak, str(f["room_id"]), file_id, words=numbers)
            if as_sheet and as_sheet["found"]:
                c.execute("select log('leak.traced', %s, %s)", (f["room_id"], Jsonb({"file": file_id, "found": True, "code": as_sheet["code"], "sheet": True})))
                return as_sheet
        # 042: a copy of a branch's rendition was marked on that rendition's pages, so its leak is traced against
        # them, read through Package F's reader. One still being built (or evicted: the read queues its rebuild)
        # is tried on the next trace; it is never traced against main's pages instead.
        for r_ in rends:
            key = lines.cache_key(r_["content_key"])
            try:
                traced_put(key, lambda r_=r_: lines.read(db, uid, file_id, r_["rendition"], r_["version"], store=store, master=master))
            except (lines.Pending, lines.Unavailable):
                continue
            vers.append({"version": r_["version"], "storage_key": key, "wrapped_key": b"", "aad": "", "rendition": r_["rendition"]})
        # A copy's page sent with the same label at the same width is the same picture whichever visit
        # asked for it; their strip hashes are checked together. A page of a comparison is another
        # picture (its changes are drawn in), so it is kept apart, by the pair of versions compared.
        recipes: dict = {}
        for row in sent:
            cmp = (row["old_version"], row["new_version"], row["compare_recipe"]) if row["old_version"] is not None else None
            key = (str(row["copy_id"]), row["page_no"], row["width"], row["label"], row["recipe"], cmp)
            recipes.setdefault(key, {}).update(row["hashes"])
        by_version = {v["version"]: v for v in vers}

        def compared(cmp, side_version: int, n: int, width: int, sent: copies.Sent, base, code: str):
            """A comparison page as it was sent, less its dots; None if it cannot be rebuilt exactly."""
            old_v, new_v, recipe = cmp
            if recipe != redline.RECIPE or old_v not in by_version or new_v not in by_version:
                return None
            o, nw, v = by_version[old_v], by_version[new_v], by_version[side_version]
            pdf_of = lambda x: (lambda: clean_pdf(file_id, x["version"], x["storage_key"], bytes(x["wrapped_key"]), x["aad"]))   # noqa: E731
            try:
                result = redline.get_result(store, master, file_id, old_v, new_v, pdf_of(o), pdf_of(nw))
            except redline.NoText:
                return None
            pages = clean_pages(file_id, v["version"], v["storage_key"], bytes(v["wrapped_key"]), v["aad"])
            return redline.rebuilt_reference(copies.clean_render(v["storage_key"], pdf_of(v), n, width), pages[n - 1], base(), code,
                                             settings.mark_key, sent, result, "old" if side_version == old_v else "new", n)

        def candidates_for(v):
            version, pages = v["version"], clean_pages(file_id, v["version"], v["storage_key"], bytes(v["wrapped_key"]), v["aad"])
            pdf = lambda: clean_pdf(file_id, v["version"], v["storage_key"], bytes(v["wrapped_key"]), v["aad"])    # noqa: E731

            def candidates(n):
                """Each visit's page exactly as it was sent, less its dots; the dots of a crop are read against that.
                Built only if the robust layer could not be read."""
                for cp in cps:
                    if cp["version"] != version or cp["rendition_id"] != v["rendition"] or not cp["visits"]:
                        continue
                    cid, code = str(cp["id"]), cp["code"]
                    if cp["status"] == "evicted" or (cp["pages_done"] >= n and not store.exists(copies._key(cid, n))):
                        # evicted from the copy cache (copycache.py): its rebuild is queued and the dot code of this copy is
                        # read on the next trace; the robust layer, read before any of this, needs no copy
                        if cid not in evicted:
                            evicted.add(cid)
                            with db.tx() as c2:
                                c2.execute("select copy_rebuild(%s)", (cid,))
                        continue
                    if cp["pages_done"] < n:
                        continue
                    base = lru_cache(maxsize=1)(lambda cid=cid: copies.load_base(store, master, cid, n))
                    for (rcid, rn, width, label, recipe, cmp), hashes in recipes.items():
                        if rcid == cid and rn == n and cmp is not None:
                            yield code, copies.Ref(width, lambda width=width, label=label, recipe=recipe, hashes=hashes, base=base, code=code, cmp=cmp:
                                                   compared(cmp, version, n, width, copies.Sent(width, label, hashes, recipe), base, code))
                        elif rcid == cid and rn == n:
                            yield code, copies.Ref(width, lambda width=width, label=label, recipe=recipe, hashes=hashes, base=base, code=code:
                                                   copies.rebuilt_reference(copies.clean_render(v["storage_key"], pdf, n, width), pages[n - 1], base(), code,
                                                                            settings.mark_key, copies.Sent(width, label, hashes, recipe)))
            return candidates

        # Newest version first; a leak of an older version is still traced against that version's pages.
        # Then each branch rendition that has copies, against its own pages.
        r, found_in, found_r = None, None, None
        for v in vers:
            got = copies.trace_leak(leak, clean_pages(file_id, v["version"], v["storage_key"], bytes(v["wrapped_key"]), v["aad"]),
                                    settings.mark_key, candidates_for(v))
            r = r or got
            if got.ok:
                r, found_in, found_r = got, v["version"], v["rendition"]
                break
        # Since 037 one person's code sits on one row per version of the file (their copy carried forward);
        # every such row is the same person. The row of the version (and rendition) the leak was read in is reported.
        who = next((cp for cp in sorted(cps, key=lambda cp: (cp["version"] != found_in, cp["rendition_id"] != found_r)) if cp["code"] == r.code),
                   None) if r.ok else None
        line = None
        with db.tx(uid) as c:
            if who and who["rendition_id"]:      # the person, the branch and the state they were served (plan 8.5)
                line = c.execute("""select b.id, b.name, bs.seq as state from view_session vs join branch_state bs on bs.id = vs.branch_state_id
                                    join branch b on b.id = bs.branch_id where vs.copy_id = %s order by vs.started_at desc limit 1""",
                                 (who["id"],)).fetchone()
            c.execute("select log('leak.traced', %s, %s)", (f["room_id"], Jsonb({"file": file_id, "found": bool(who), "code": r.code,
                                                                                   "branch": str(line["id"]) if line else None})))
        main_versions = [v["version"] for v in vers if v["rendition"] is None]
        return {"found": bool(who and who["email"]), "method": r.reason if r.ok else None, "reason": None if r.ok else r.reason, "page": r.page, "code": r.code,
                "version": who["version"] if who else found_in, "latest_version": main_versions[0] if main_versions else None,
                "person": {"name": who["name"], "email": who["email"], "org": who["org"]} if who and who["email"] else None,
                "unassigned_copy": bool(who and not who["email"]),
                "evicted_copies": len(evicted),       # their dot code is read on a trace after the rebuild (the robust layer needed none)
                "branch": {"id": str(line["id"]), "name": line["name"], "state": line["state"]} if line else None}

    settings_api.register(app, db, cfg, user, one, staff_only, need, COOKIE, _sha)
    editing.mount(app, settings, db, store, master, user, staff_only, need, one)     # editing in the browser, staff with files.edit
    requests_api.register(app, settings, db, mailer, user, one, need, spool)        # due-diligence request lists (026)
    orgicon.register(app, db, user)                                                 # each firm's website icon (028)
    # Every *_api module that registered with seams.routes (dataroom/seams.py): new modules mount
    # here without a line in this file. After every route above, before the catch-all below.
    app.state.mounted = seams.mount_all(seams.Ctx(
        app=app, settings=settings, db=db, store=store, master=master, cfg=cfg, mailer=mailer, spool=spool,
        user=user, one=one, staff_only=staff_only, need=need, need_on=need_on, can=can, room_of=room_of,
        ip=_ip, cookie=COOKIE, sha=_sha))

    # ------------------------------------------------------------------ the web app itself
    if settings.frontend_dir and Path(settings.frontend_dir, "index.html").exists():
        root = Path(settings.frontend_dir).resolve()

        @app.get("/{path:path}", include_in_schema=False)
        def frontend(path: str, request: Request):
            if path.startswith(("api/", "office/", "wopi/")):
                raise HTTPException(404, "Not found")
            target = (root / path).resolve()
            target = target if path and target.is_file() and root in target.parents else root / "index.html"
            # The build leaves a gzip copy beside each text file (scripts/deploy.sh): about a third of the bytes.
            gz = target.with_name(target.name + ".gz")
            if "gzip" in request.headers.get("accept-encoding", "") and gz.is_file():
                return FileResponse(gz, media_type=mimetypes.guess_type(target.name)[0] or "application/octet-stream",
                                    headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"})
            return FileResponse(target)

    return app
