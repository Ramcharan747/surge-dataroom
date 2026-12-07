"""Editing files in the browser. Surge staff only; outside people never reach any of this.

Three editors, chosen by what the current version was made from (docs/research/editing.md):

    Word, Excel, PowerPoint, OpenDocument, CSV  ->  Collabora Online (CODE), a separate service on
                                                    127.0.0.1:9980, reached by the browser through
                                                    /office/ on our own origin and by us over WOPI
    Markdown, text                              ->  editors in our own page (TipTap, CodeMirror)
    PDF                                         ->  Collabora too, as a drawing in which every line of text
                                                    can be changed (convert.pdf_to_drawing); the pdf.js
                                                    editor stays for filling in and signing

Whatever the editor, "Save as new version" ends in commit(): the PDF readers see is made from the
edited file, checked like any upload, and added through add_version(), so marked copies are
rebuilt and outside readers see "Updated". The edited file itself is kept encrypted next to that
version in file_original (db/migrations/009_editing.sql).

The Office editor also saves by itself every few minutes. Those saves land in one private
working copy per file (edit_draft); nobody outside Surge ever sees them, and they become a
version only when someone presses "Save as new version".
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import ipaddress
import html
import os
import re
import secrets
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, quote, unquote, urlencode, urlsplit

import httpx
import psycopg
from fastapi import Depends, FastAPI, Form, HTTPException, Request, Response, UploadFile, WebSocket
from fastapi.responses import JSONResponse, StreamingResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from . import convert as docservice, gate, pipeline, sheet_api, warm
from .crypto import decrypt_bytes, encrypt_bytes

OFFICE = {"docx", "xlsx", "pptx", "doc", "xls", "ppt", "odt", "ods", "odp", "odg", "rtf", "csv"}
TEXT = {"md": "markdown", "markdown": "markdown", "txt": "text"}
NEW_KINDS = {"docx", "xlsx", "pptx", "md", "txt"}
MAX_TEXT = 5 * 1024 * 1024
TOKEN_MINUTES = 8 * 60
LOCK_MINUTES = 30
# Collabora endpoints the browser has no business reaching through us, even signed in as staff.
BLOCKED = re.compile(r"^(cool/(convert-to|extract-|render-search|getMetrics|adminws)|browser/[^/]+/admin|browser/dist/admin|hosting/)", re.I)


def unsafe_office_path(path: str) -> bool:
    """A /office/ path the proxy refuses: a blocked Collabora endpoint, or one that could become one once
    a server normalises it (dot segments, empty segments, back slashes, encoded characters, case). Paths
    under cool/ carry the document's WOPI address (with its own "//") after the first segment, so only
    their first two segments are held to the strict form."""
    if not path or path.startswith("/") or "\\" in path or "\x00" in path:
        return True
    parts = path.split("/")
    if any(seg in (".", "..") for seg in parts):
        return True
    head = parts[:2] if parts[0].lower() == "cool" else parts
    empty = (len(parts) < 2 or parts[1] == "") if parts[0].lower() == "cool" else any(seg == "" for seg in parts[:-1])
    if empty or any("%" in seg for seg in head):
        return True
    return bool(BLOCKED.match(path))
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers", "transfer-encoding", "upgrade", "host"}
# Surge's look for the Office editor: navy, sky, slate, the system font.
CSS_VARS = ";".join([
    "--co-primary-element=#00a3ff", "--co-primary-element-light=#e5f6ff", "--co-primary-text=#ffffff",
    "--co-color-main-text=#091b43", "--co-text-accent=#091b43", "--co-color-text-maxcontrast=#8f99b1",
    "--co-body-bg=#ffffff", "--co-color-main-background=#ffffff", "--co-background-dark=#f3f5f9",
    "--co-border-radius=4px", "--co-font=-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif",
])
# The stock PDF.js viewer (Mozilla, Apache-2.0) is the PDF editor. It is static files from the web app,
# shown in a frame of our own page, so it may be framed by us (not by anyone else) and may compile its
# WebAssembly image decoders. It reads the PDF from /api/files/{id}/edit/source, which is staff only.
PDF_VIEWER = "/vendor/pdfjs-"
PDF_VIEWER_HEADERS = {
    "X-Frame-Options": "SAMEORIGIN", "Cache-Control": "private, max-age=86400",
    "Content-Security-Policy": "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; img-src 'self' blob: data:; "
                               "style-src 'self' 'unsafe-inline'; font-src 'self' data:; frame-ancestors 'self'",
}

# Ram (12 Nov): only what is needed to write. One toolbar, no menu bar, ruler, status bar or sidebar;
# spreadsheets keep their status bar for sums, presentations their slide list. Nothing is remembered between visits.
UI_DEFAULTS = ("UIMode=compact;SavedUIState=false;TextSidebar=false;SpreadsheetSidebar=false;PresentationSidebar=false;"
               "DrawingSidebar=false;TextRuler=false;TextStatusbar=false;SpreadsheetStatusbar=true;PresentationStatusbar=false")


def office_url() -> str:
    """Where Collabora listens, including its service root. Only this machine can reach it."""
    return os.environ.get("VDR_OFFICE_URL", "http://127.0.0.1:9980/office").rstrip("/")


# ------------------------------------------------------------------ one HTTP client to Collabora, kept open
# Measured 16 Nov (package B): a new httpx client per request (the proxy made one for each of the editor's ~40
# files, conversions one per call) builds its TLS settings every time and opens a new connection; on this server
# that was most of the proxy's own time for the editor page. One client per event loop (the API's worker has one;
# tests make several), and one for the threads that convert. Collabora is on 127.0.0.1, plain HTTP.
_TIMEOUT = httpx.Timeout(120, connect=5)
_LIMITS = httpx.Limits(max_connections=64, max_keepalive_connections=16, keepalive_expiry=60)
_async_clients: dict[int, tuple[asyncio.AbstractEventLoop, httpx.AsyncClient]] = {}
_sync_client: httpx.Client | None = None
_client_lock = threading.Lock()


def office_client() -> httpx.AsyncClient:
    """The shared async client for the running event loop (the proxy to the editor's page and files)."""
    loop = asyncio.get_running_loop()
    hit = _async_clients.get(id(loop))
    if hit and hit[0] is loop:
        return hit[1]
    for k, (lp, _) in list(_async_clients.items()):       # clients of loops that have ended (tests) are dropped
        if lp.is_closed():
            _async_clients.pop(k, None)
    client = httpx.AsyncClient(base_url=office_url(), timeout=_TIMEOUT, limits=_LIMITS, trust_env=False)
    _async_clients[id(loop)] = (loop, client)
    return client


def office_sync() -> httpx.Client:
    """The shared client for conversions and discovery (called from threads; httpx.Client is thread-safe)."""
    global _sync_client
    if _sync_client is None:
        with _client_lock:
            if _sync_client is None:
                _sync_client = httpx.Client(timeout=_TIMEOUT, limits=_LIMITS, trust_env=False)
    return _sync_client


class Timing:
    """Server-Timing for one request: each step's wall time in ms, in the order taken (plan section 10).
    Names only, never values from the request."""

    def __init__(self):
        self.t = time.perf_counter()
        self.steps: list[tuple[str, float]] = []

    def step(self, name: str) -> None:
        now = time.perf_counter()
        self.steps.append((name, (now - self.t) * 1000))
        self.t = now

    def header(self) -> str:
        return ", ".join(f"{k};dur={v:.1f}" for k, v in self.steps)

    def put(self, response: Response) -> Response:
        if self.steps:
            response.headers["Server-Timing"] = self.header()
        return response


_FORWARDED = ("x-forwarded-for", "forwarded", "x-real-ip", "x-forwarded-host", "x-forwarded-proto")


def wopi_caller(request) -> bool:
    """Whether a /wopi/ request comes from the Office service on this machine: a loopback address and
    no proxy headers. A request that came through the public web proxy carries X-Forwarded-For (the
    proxy must set it), or arrives with the client's own address. Measured 23 Nov 2026: coolwsd
    26.04 sends no forwarding headers on its WOPI calls (User-Agent, Authorization, X-WOPI-Proof,
    X-WOPI-TimeStamp, X-COOL-WOPI-ServerId, Host, Date only)."""
    host = request.client.host if request.client else ""
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = False
    return loopback and not any(h in request.headers for h in _FORWARDED)


def wopi_base() -> str:
    """How Collabora reaches this API (server to server, never through the browser)."""
    return os.environ.get("VDR_WOPI_BASE", "http://127.0.0.1:8800").rstrip("/")


_POPUPS = re.compile(r'(data-(?:auto-show-welcome|auto-show-feedback|enable-welcome-message)\s*=\s*)"true"')


def quiet_page(html: str) -> str:
    """Collabora runs without its home-mode limits (10 documents, 20 connections). In that mode its
    page asks to show a welcome screen and feedback requests, and its config cannot turn them off, so
    the page is changed on its way to the browser. Internal use only; Collabora's files are untouched."""
    return _POPUPS.sub(r'\1"false"', html)


def ext_of(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def editor_for(kind: str | None) -> str | None:
    if kind in OFFICE or kind == "pdf":
        return "office"
    return TEXT.get(kind or "")


def _hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def _ts(d: datetime) -> str:
    """WOPI timestamps: one format everywhere, because Collabora compares them as text."""
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


# ------------------------------------------------------------------ what an outside editor's browser may send and receive
# Outside readers never reach the Office service: they read the marked copy in the viewer, like every other file
# (013_office_editors_only.sql). An outside editor needs the document's words to edit them, so only the ways out are
# cut: download, print, export and the clipboard. Comments live in the data room's own panel, so the comments saved
# inside a Word file are neither shown nor added to here.
STAFF_SRC = re.compile(r"/wopi/files/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\?access_token=([A-Za-z0-9_-]+)")
WATCH_EVERY = 15.0          # seconds between checks of an open editor's access


def ws_same_origin(headers) -> bool:
    """The websocket was opened by a page of this host (Origin's host is the Host header)."""
    origin, host = headers.get("origin") or "", headers.get("host") or ""
    return bool(origin) and bool(host) and urlsplit(origin).netloc == host and urlsplit(origin).scheme in ("http", "https")


GUEST_SRC = re.compile(r"/wopi/guest/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})")
# Matched on the message's first line with its whitespace collapsed and case ignored (Collabora splits commands on any
# run of spaces), so " downloadas", "uno  .uno:Print" or ".uno:ExportDirectToPDF" are caught too (security review, 23 Nov).
EDITOR_ASK = re.compile(r"^(downloadas|saveas|exportas|print\w*|getclipboard|requestcomment|"
                        r"uno \.uno:(Print\w*|Export\w*|DownloadAs\w*|SaveAs\w*|SendMail\w*|SendOutline\w*|\w*Annotation\w*|\w*Comment\w*)|"
                        r"commandvalues command=\.uno:ViewAnnotations\w*)\b", re.I)
_SPACES = re.compile(r"\s+")


def _head(msg: str | bytes) -> str:
    """The message's first line as text (binary frames start with a text header, then the picture)."""
    raw = msg[:4096] if isinstance(msg, bytes) else msg[:4096].encode()
    return raw.split(b"\n", 1)[0].decode("utf-8", "replace")


def guest_down(msg: str | bytes) -> str | bytes | None:
    """One message from the Office service to an outside editor's browser, or None to drop it."""
    head = _head(msg)
    if head.startswith(("comment:", "downloadas:", "exportas:", "saveas:", "clipboardcontent:")):
        return None
    if isinstance(msg, str) and head.startswith("commandvalues:") and '".uno:ViewAnnotations' in msg[:200]:
        return None
    return msg


def guest_up(msg: str | bytes) -> bool:
    """Whether a message from an outside editor's browser goes on to the Office service."""
    return not EDITOR_ASK.match(_SPACES.sub(" ", _head(msg)).strip())


# ------------------------------------------------------------------ conversions (Collabora's own engine)
def convert(data: bytes, src_kind: str, to: str, timeout: float = 180) -> bytes:
    """Convert with the same LibreOffice core the editor uses, so the PDF matches what was edited.
    Runs inside Collabora's sandbox (its own user, chroot, capped memory), never in this process."""
    try:
        r = office_sync().post(f"{office_url()}/cool/convert-to/{to}", files={"data": (f"document.{src_kind}", data)}, timeout=timeout)
    except httpx.HTTPError:
        raise pipeline.Blocked("The document service is not answering. Try again in a minute.") from None
    if r.status_code != 200 or not r.content:
        raise pipeline.Blocked(f"The document service could not convert this {src_kind.upper()} file.")
    return r.content


def markdown_html(src: str) -> str:
    """Markdown to a small, safe HTML page for the PDF. Raw HTML in the Markdown is limited to the
    colour and size spans the editor writes; everything else is stripped."""
    import nh3
    from markdown_it import MarkdownIt

    body = MarkdownIt("commonmark", {"html": True, "linkify": False}).enable(["table", "strikethrough"]).render(src)
    body = nh3.clean(body, tags={"h1", "h2", "h3", "h4", "h5", "h6", "p", "br", "hr", "strong", "b", "em", "i", "u", "s", "del",
                                 "ul", "ol", "li", "blockquote", "pre", "code", "a", "span", "mark", "table", "thead", "tbody",
                                 "tr", "th", "td", "sub", "sup"},
                     attributes={"span": {"style"}, "mark": {"style"}, "a": {"href"}, "ol": {"start"}, "code": {"class"},
                                 "th": {"align"}, "td": {"align"}},
                     filter_style_properties={"color", "background-color", "font-size"}, url_schemes={"http", "https", "mailto"},
                     link_rel=None)
    return ("<!doctype html><html><head><meta charset='utf-8'><style>"
            "body{font-family:'Liberation Sans',Arial,sans-serif;font-size:11pt;color:#091b43;line-height:1.45}"
            "h1{font-size:20pt}h2{font-size:15pt}h3{font-size:13pt}pre,code{font-family:'Liberation Mono',monospace;font-size:9.5pt}"
            "pre{background:#f3f5f9;padding:6pt}blockquote{color:#4a5675;margin-left:12pt}table{border-collapse:collapse}"
            "td,th{border:1px solid #c9cfdc;padding:3pt 6pt}a{color:#0070b8}"
            f"</style></head><body>{body}</body></html>")


def to_pdf(data: bytes, kind: str) -> bytes:
    if kind == "pdf":
        return data
    if kind in ("md", "markdown"):
        return convert(markdown_html(data.decode("utf-8", "replace")).encode(), "html", "pdf")
    return convert(data, kind, "pdf")


def blank(kind: str) -> bytes:
    """A new empty document. LibreOffice opens an empty file as a new document of the type its
    name says, so a zero-byte .pptx comes back as a real, empty presentation."""
    if kind in ("md", "txt"):
        return b""
    return convert(b"", kind, kind, timeout=60)


# ------------------------------------------------------------------ Collabora discovery
_discovery: dict[str, str] = {}
_discovery_at = 0.0


def action_path(ext: str) -> str:
    """The editor page for a file type, as a path on our own origin (/office/browser/<hash>/cool.html?)."""
    global _discovery_at
    if not _discovery or time.time() - _discovery_at > 3600:
        try:
            xml = office_sync().get(f"{office_url()}/hosting/discovery", timeout=10).text
        except httpx.HTTPError:
            raise HTTPException(503, "The editor is not running. Ask whoever looks after the server to start it.") from None
        found = {}
        for app in ET.fromstring(xml).iter("app"):
            for a in app.iter("action"):
                if a.get("name") in ("edit", "view") and a.get("ext") and (a.get("name") == "edit" or a.get("ext") not in found):
                    found[a.get("ext")] = urlsplit(a.get("urlsrc")).path
        _discovery.clear()
        _discovery.update(found)
        _discovery_at = time.time()
    if ext not in _discovery:
        raise HTTPException(400, f"The editor cannot open .{ext} files")
    return _discovery[ext]


class CommitIn(BaseModel):
    note: str | None = Field(None, max_length=300)


class NewDocIn(BaseModel):
    folder_id: str
    name: str = Field(min_length=1, max_length=200)
    kind: str


def mount(app: FastAPI, settings, db, store, master, user, staff_only, need, one) -> None:
    """Add the editing routes to the API. Called from api.create_app before the web app catch-all."""

    # -------------------------------------------------------------- what the current version is
    def current(c, file_id: str) -> dict:
        """The current version, its original if one was kept, and which editor opens it."""
        f = one(c, """select f.id, f.room_id, f.name, f.kind as file_kind, f.status, f.version, fv.storage_key, fv.wrapped_key, fv.aad,
                             fv.created_at as version_at, fo.kind as orig_kind, fo.storage_key as orig_key, fo.wrapped_key as orig_wrapped,
                             fo.aad as orig_aad, fo.bytes as orig_bytes
                      from file f join file_version fv on fv.file_id = f.id and fv.version = f.version
                      left join file_original fo on fo.file_id = f.id and fo.version = f.version
                      where f.id = %s and f.status not in ('removed', 'blocked', 'checking')""", (file_id,))
        if f["orig_kind"] == "pdf":       # an uploaded PDF as it came (020): editors open its checked copy instead
            f["orig_kind"] = f["orig_key"] = None
        f["kind"] = f["orig_kind"] or "pdf"
        f["editor"] = editor_for(f["kind"])
        f["edit_kind"] = "odg" if f["kind"] == "pdf" else f["kind"]     # a PDF is edited as a drawing
        return f

    spool = Path(settings.convert_dir) if settings.convert_dir else None

    def drawing_key(f: dict) -> str:
        # "p": paragraphs merged (13 Nov). Drawings made before, one box per line, are made again.
        return f"files/{f['id']}/drawing/v{f['version']}p.odg"

    def drawing_bytes(f: dict) -> bytes:
        """The PDF of the current version as an editable drawing, made once per version and kept encrypted."""
        key = drawing_key(f)
        if store.exists(key):
            return warm.sealed(store, master, key)
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "source.pdf"
            src.write_bytes(original_bytes(f))
            try:
                data = docservice.pdf_to_drawing(src, Path(tmp), spool).read_bytes()
            except docservice.ConvertError as e:
                raise HTTPException(503, f"This PDF could not be opened for editing: {e}") from None
        wrapped, blob = encrypt_bytes(data, master, key)
        store.put(key, len(wrapped).to_bytes(2, "big") + wrapped + blob)
        warm.keep_plain(key, wrapped, data)
        return data

    def office_source(f: dict) -> bytes:
        return drawing_bytes(f) if f["kind"] == "pdf" else original_bytes(f)

    def original_bytes(f: dict) -> bytes:
        """Decrypted through warm.py: prepared by the warm-up when the pointer went to Edit."""
        if f["orig_key"]:
            return warm.plain(store, master, f["orig_key"], f["orig_wrapped"], f["orig_aad"])
        return warm.plain(store, master, f["storage_key"], f["wrapped_key"], f["aad"])

    def draft_bytes(d: dict) -> bytes:
        return warm.plain(store, master, d["storage_key"], d["wrapped_key"], d["aad"])

    def draft_of(c, f: dict) -> dict | None:
        d = c.execute("""select d.*, a.name as by from edit_draft d left join account a on a.id = d.updated_by
                         where d.file_id = %s""", (f["id"],)).fetchone()
        return d if d and d["base_version"] == f["version"] else None      # a draft of an older version is stale

    def commit(uid: str, file_id: str, data: bytes, kind: str, note: str | None, expect_version: int | None = None, guest: bool = False) -> dict:
        """Make the edited file the new current version: build its PDF, check it like any upload,
        store both encrypted and add the version in one transaction."""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "edited.pdf"
            edited = Path(tmp) / f"source.{kind}"            # as saved by the editor (src below is its PDF)
            edited.write_bytes(data)
            try:
                # the edited file itself is scanned before anything reads it (020); its pages again below
                first = pipeline.scan_stage(edited, settings.clamd_socket)
                office_check = None
                if kind in OFFICE and kind in pipeline.TYPES:   # the edited Office file itself: hidden details out of the copy
                    # outside editors get. A PDF is edited as a drawing (.odg), which is not an upload type; its pages are checked below.
                    # It runs while the PDF is made and checked: the two do not depend on each other (0.3 to 0.6 s saved).
                    work = Path(tmp) / "office"
                    work.mkdir()
                    (work / f"edited.{kind}").write_bytes(data)
                    pool = ThreadPoolExecutor(1)
                    office_check = pool.submit(pipeline.check_stage, work / f"edited.{kind}", f"edited.{kind}", work, spool)
                    pool.shutdown(wait=False)
                try:
                    src.write_bytes(to_pdf(data, kind))
                    report, clean = pipeline.process(src, "edited.pdf", Path(tmp), spool, drop_notes=kind in OFFICE,
                                                     clamd=settings.clamd_socket)
                except BaseException:
                    if office_check is not None:
                        office_check.exception()      # let it finish before tmp goes; the PDF's reason is the one given
                    raise
                office = office_check.result()[0] if office_check is not None else None
                if first.status != "clean":
                    report.scan = first.as_json()
                if office is not None:
                    report.scrubbed = [x for x in report.scrubbed + office.scrubbed if x]
                    report.flags, report.outside, report.kind = office.flags, office.outside, kind
            except pipeline.Blocked as b:
                raise HTTPException(400, f"Not saved: {b}") from None
            tag = secrets.token_hex(8)
            pdf_key = f"files/{file_id}/{tag}.pdf"
            wrapped, blob = encrypt_bytes(clean.read_bytes(), master, pdf_key)
            store.put(pdf_key, blob)
            layout = None
            if kind in sheet_api.SHEET_KINDS:              # an edited spreadsheet is drawn as a sheet again (sheet_api.py), once scanned and checked
                layout = sheet_api.build_layout(edited, kind, f"edited.{kind}", Path(tmp), spool)
            orig = None
            if kind != "pdf":
                okey = f"files/{file_id}/{tag}.{kind}"
                owrapped, oblob = encrypt_bytes(data, master, okey)
                store.put(okey, oblob)
                orig = (okey, owrapped)
            with db.tx(uid) as c:
                if not guest:
                    staff_only(c)
                # add_version locks the file row itself (a role may edit without being allowed to lock the row
                # directly), so a newer version shows up as a number other than the one expected and this is undone
                v = c.execute("select add_version(%s, %s, %s, %s, %s, %s, %s, %s, 'edit', %s) as v",
                              (file_id, report.pages, len(data), bytes.fromhex(report.sha256), pdf_key, wrapped, pdf_key,
                               Jsonb({**report.as_json(), "edited": kind}),
                               (note or "").strip() or None)).fetchone()["v"]
                if expect_version is not None and v != expect_version + 1:
                    raise HTTPException(409, "Someone added a newer version while you were editing. Your changes were not saved over it.")
                gate.record_gate(c, store, master, file_id, v, report)
                if orig:
                    c.execute("select set_original(%s, %s, %s, %s, %s, %s, %s, %s)",
                              (file_id, v, kind, orig[0], orig[1], orig[0], len(data), hashlib.sha256(data).digest()))
                sheet_api.keep_layout(c, store, master, file_id, v, layout)
                c.execute("delete from guest_draft where file_id = %s and account_id = me()" if guest else "delete from edit_draft where file_id = %s", (file_id,))
        return {"version": v, "pages": report.pages}

    # -------------------------------------------------------------- staff routes (signed-in, cookie)
    @app.get("/api/files/{file_id}/edit")
    def edit_info(file_id: str, uid: str = Depends(user)):
        """Which editor opens this file, and whether an unsaved Office working copy is waiting."""
        with db.tx(uid) as c:
            staff_only(c)
            f = current(c, file_id)
            need(c, "files.edit", f["room_id"])
            d = draft_of(c, f)
        reason = None
        if not f["editor"]:
            reason = f".{f['kind']} files cannot be edited here."
        frame = None
        if f["editor"] == "office":
            try:
                frame = frame_src(file_id, f["edit_kind"])        # the page posts its editor frame here (office_proxy, vdr_open)
            except HTTPException:
                frame = None                                      # the editor is not running: the tab says so when it opens
        return {"editor": f["editor"], "kind": f["kind"], "name": f["name"], "version": f["version"], "room_id": f["room_id"], "reason": reason,
                "sign": f["kind"] == "pdf", "frame": frame,
                "draft": {"by": d["by"], "at": d["updated_at"]} if d else None}

    @app.post("/api/files/{file_id}/edit/warm")
    def edit_warm(file_id: str, uid: str = Depends(user)):
        """The pointer is on Edit: prepare, in the background, the file the editor will ask for (warm.py):
        the working copy or the current version decrypted, and for a PDF its editable drawing, which takes a
        few seconds the first time a version is opened. Checked exactly as opening the editor is (staff with
        Edit in the file's room). Answers nothing the person could not already ask for."""
        with db.tx(uid) as c:
            staff_only(c)
            f = current(c, file_id)
            need(c, "files.edit", f["room_id"])
            d = draft_of(c, f) if f["editor"] == "office" else None
        if not f["editor"]:
            return {"ok": True}

        def prepare():
            if d:
                draft_bytes(d)
            elif f["editor"] == "office":
                office_source(f)
            else:
                original_bytes(f)
        warm.background(("edit", file_id, f["version"], d["updated_at"].isoformat() if d else ""), prepare)
        return {"ok": True}

    @app.get("/api/files/{file_id}/edit/source")
    def edit_source(file_id: str, uid: str = Depends(user)):
        """The file an in-page editor works on (Markdown, text or PDF). Staff only, never cached."""
        with db.tx(uid) as c:
            staff_only(c)
            f = current(c, file_id)
            need(c, "files.edit", f["room_id"])
        if f["editor"] not in ("markdown", "text") and f["kind"] != "pdf":
            raise HTTPException(400, "This file opens in the Office editor")
        data = original_bytes(f)
        media = "application/pdf" if f["kind"] == "pdf" else "text/plain; charset=utf-8"
        return Response(data, media_type=media, headers={"X-Version": str(f["version"])})

    @app.post("/api/files/{file_id}/edit/save")
    def edit_save(file_id: str, content: UploadFile, note: str = Form("", max_length=300), base_version: int = Form(...),
                  uid: str = Depends(user)):
        """Save what an in-page editor produced as a new version."""
        with db.tx(uid) as c:
            staff_only(c)
            f = current(c, file_id)
            need(c, "files.edit", f["room_id"])
        if f["editor"] not in ("markdown", "text") and f["kind"] != "pdf":
            raise HTTPException(400, "This file opens in the Office editor")
        limit = settings.max_upload if f["kind"] == "pdf" else MAX_TEXT
        data = content.file.read(limit + 1)
        if len(data) > limit:
            raise HTTPException(413, "That is too large to save")
        if f["kind"] != "pdf":
            try:
                data.decode("utf-8")
            except UnicodeDecodeError:
                raise HTTPException(400, "The text is not valid UTF-8") from None
        return commit(uid, file_id, data, f["kind"], note, expect_version=base_version)

    def grant_office(uid: str, file_id: str, session_cookie: str, origin: str, t: Timing) -> tuple[dict, str, datetime]:
        """A new editor token for this staff session and file, after the same checks as every edit. One
        transaction, except the first opening of a PDF's version, whose drawing is made between the two."""
        token = secrets.token_urlsafe(32)

        def make(c) -> datetime:
            return c.execute("select edit_grant(%s, %s, %s, %s, %s) as e",
                             (file_id, _hash(session_cookie), _hash(token), origin, TOKEN_MINUTES)).fetchone()["e"]
        with db.tx(uid) as c:
            staff_only(c)
            f = current(c, file_id)
            need(c, "files.edit", f["room_id"])
            if f["editor"] != "office":
                raise HTTPException(400, "This file does not open in the Office editor")
            draw = f["kind"] == "pdf" and not draft_of(c, f)
            ends = None if draw else make(c)
        t.step("grant")
        if draw:
            drawing_bytes(f)                 # first opening of this version: a few seconds, then kept
            t.step("drawing")
            with db.tx(uid) as c:
                ends = make(c)
            t.step("grant2")
        return f, token, ends

    def frame_src(file_id: str, edit_kind: str) -> str:
        """The editor page for a file, without a token: where the browser posts its form."""
        return f"{action_path(edit_kind)}?WOPISrc={quote(f'{wopi_base()}/wopi/files/{file_id}', safe='')}&lang=en-GB"

    @app.post("/api/files/{file_id}/edit/office")
    def edit_office(file_id: str, request: Request, response: Response, uid: str = Depends(user)):
        """A short-lived token for the Office editor, tied to this staff session. (The editor in our own page
        no longer needs it: it posts its frame with vdr_open and the token is made with the page, see office_proxy.)"""
        t = Timing()
        host = request.headers.get("host", "")
        origin = request.headers.get("origin") or f"{request.url.scheme}://{host}"
        if urlsplit(origin).netloc != host:
            raise HTTPException(400, "Open the editor from the data room itself")
        f, token, ends = grant_office(uid, file_id, request.cookies.get("vdr_s", ""), origin, t)
        action = frame_src(file_id, f["edit_kind"])
        t.step("discovery")
        t.put(response)
        return {"action": action, "access_token": token, "access_token_ttl": int(ends.timestamp() * 1000),
                "ui_defaults": UI_DEFAULTS, "css_variables": CSS_VARS}

    @app.post("/api/files/{file_id}/edit/commit")
    def edit_commit(file_id: str, body: CommitIn, uid: str = Depends(user)):
        """Turn the Office editor's working copy into a new version."""
        with db.tx(uid) as c:
            staff_only(c)
            f = current(c, file_id)
            need(c, "files.edit", f["room_id"])
            d = draft_of(c, f)
            if not d:
                raise HTTPException(400, "There are no changes to save")
        return commit(uid, file_id, draft_bytes(d), d["kind"], body.note, expect_version=d["base_version"])

    @app.delete("/api/files/{file_id}/edit/draft")
    def edit_discard(file_id: str, uid: str = Depends(user)):
        with db.tx(uid) as c:
            staff_only(c)
            need(c, "files.edit", one(c, "select room_id from file where id = %s", (file_id,))["room_id"])
            c.execute("delete from edit_draft where file_id = %s", (file_id,))
            c.execute("insert into edit_discard (file_id) values (%s) on conflict (file_id) do update set at = now()", (file_id,))
        return {"ok": True}

    @app.post("/api/rooms/{rid}/documents")
    def new_document(rid: str, body: NewDocIn, uid: str = Depends(user)):
        """A new, empty document in a folder, ready to edit. Unpublished until someone publishes it."""
        kind = body.kind.lower()
        if kind not in NEW_KINDS:
            raise HTTPException(400, "Choose Word, Excel, PowerPoint, Markdown or text")
        name = Path(body.name.strip()).name
        name = name if ext_of(name) == kind else f"{name}.{kind}"
        with db.tx(uid) as c:
            need(c, "files.create", rid)        # creating files is its own permission (011_roles.sql), apart from uploading and editing
            one(c, "select 1 as ok from folder where id = %s and room_id = %s", (body.folder_id, rid))
        try:
            data = blank(kind)
            pdf = to_pdf(data if kind not in ("md", "txt") else b" ", kind)
        except pipeline.Blocked as b:
            raise HTTPException(503, str(b)) from None
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "new.pdf"
            src.write_bytes(pdf)
            try:
                report, clean = pipeline.process(src, "new.pdf", Path(tmp), spool, clamd=settings.clamd_socket)
            except pipeline.Blocked as b:
                raise HTTPException(503, str(b)) from None
            with db.tx(uid) as c:
                file_id = str(c.execute("select create_document(%s, %s, %s, %s, %s) as id",
                                        (rid, body.folder_id, name, kind, len(data))).fetchone()["id"])
            pdf_key, okey = f"files/{file_id}/clean.pdf", f"files/{file_id}/original.{kind}"
            wrapped, blob = encrypt_bytes(clean.read_bytes(), master, file_id)       # first version: bound to the file id, like uploads
            store.put(pdf_key, blob)
            owrapped, oblob = encrypt_bytes(data, master, okey)
            store.put(okey, oblob)
            with db.tx(uid) as c:
                c.execute("select file_checked(%s, true, %s, %s, %s, %s, %s, null, %s)",
                          (file_id, report.pages, len(data), bytes.fromhex(report.sha256), pdf_key, wrapped, Jsonb({"created": kind})))
                c.execute("select set_original(%s, 1, %s, %s, %s, %s, %s, %s)",
                          (file_id, kind, okey, owrapped, okey, len(data), hashlib.sha256(data).digest()))
                gate.record_gate(c, store, master, file_id, 1, report)
        return {"id": file_id, "name": name, "kind": kind}

    # -------------------------------------------------------------- WOPI (Collabora calls these, server to server)
    def wopi_auth(file_id: str, token: str | None) -> dict:
        if not token:
            raise HTTPException(401, "No access token")
        with db.tx() as c:
            row = c.execute("select * from edit_token_check(%s, %s)", (_hash(token), file_id)).fetchone()
        if not row or not row["account_id"]:
            raise HTTPException(401, "The access token is not valid")
        return row

    def last_modified(f: dict, d: dict | None) -> str:
        return _ts(d["updated_at"] if d else f["version_at"])

    def wopi_name(f: dict) -> str:
        k = f["edit_kind"]
        if f["kind"] == "pdf" and ext_of(f["name"]) == "pdf":
            return f"{f['name'][:-4]}.{k}"
        return f["name"] if ext_of(f["name"]) == k else f"{f['name']}.{k}"

    @app.get("/wopi/files/{file_id}")
    def check_file_info(file_id: str, response: Response, access_token: str | None = None):
        tm = Timing()
        t = wopi_auth(file_id, access_token)
        tm.step("auth")
        uid = str(t["account_id"])
        with db.tx(uid) as c:
            f = current(c, file_id)
            d = draft_of(c, f)
            me = c.execute("select name from account where id = me()").fetchone()
        tm.step("db")
        if f["editor"] != "office":
            raise HTTPException(404, "Not found")
        size = d["bytes"] if d else (len(drawing_bytes(f)) if f["kind"] == "pdf" else f["orig_bytes"])
        tm.step("size")
        tm.put(response)
        return {
            "BaseFileName": wopi_name(f), "OwnerId": str(f["room_id"]), "UserId": uid, "UserFriendlyName": me["name"],
            "Size": size, "Version": f"{f['version']}-{last_modified(f, d)}",
            "LastModifiedTime": last_modified(f, d),
            "UserCanWrite": True, "UserCanNotWriteRelative": True, "UserCanRename": False, "SupportsRename": False,
            "SupportsLocks": True, "SupportsGetLock": True, "SupportsUpdate": True, "SupportsExtendedLockLength": True,
            "PostMessageOrigin": t["origin"],
            # Our own bar does saving and closing; the file never leaves the server from here.
            "HideSaveOption": True, "HidePrintOption": True, "HideExportOption": True, "DisablePrint": True, "DisableExport": True,
            "EnableShare": False, "EnableInsertRemoteImage": False, "EnableInsertRemoteFile": False, "EnableRemoteLinkPicker": False,
            "EnableRemoteAIContent": False, "IsAdminUser": False, "IsAnonymousUser": False, "EnableOwnerTermination": False,
            "DisableInactiveMessages": True, "UserExtraInfo": {}, "IsUserLocked": False,
        }

    @app.get("/wopi/files/{file_id}/contents")
    def get_file(file_id: str, access_token: str | None = None):
        tm = Timing()
        t = wopi_auth(file_id, access_token)
        tm.step("auth")
        with db.tx(str(t["account_id"])) as c:
            f = current(c, file_id)
            d = draft_of(c, f)
        tm.step("db")
        if f["editor"] != "office":
            raise HTTPException(404, "Not found")
        data = draft_bytes(d) if d else office_source(f)
        tm.step("read")          # decrypted, or taken from warm.py when the pointer on Edit prepared it
        return tm.put(Response(data, media_type="application/octet-stream", headers={"X-WOPI-ItemVersion": f"{f['version']}-{last_modified(f, d)}"}))

    def lock_of(c, file_id: str) -> str | None:
        r = c.execute("select lock_id from edit_lock where file_id = %s and expires_at > now()", (file_id,)).fetchone()
        return r["lock_id"] if r else None

    def conflict(current_lock: str | None, reason: str) -> Response:
        return Response(status_code=409, headers={"X-WOPI-Lock": current_lock or "", "X-WOPI-LockFailureReason": reason})

    @app.post("/wopi/files/{file_id}/contents")
    async def put_file(file_id: str, request: Request, access_token: str | None = None):
        tm = Timing()
        t = await run_in_threadpool(wopi_auth, file_id, access_token)
        tm.step("auth")
        uid = str(t["account_id"])
        data = await request.body()
        tm.step("body")
        if len(data) > settings.max_upload:
            return Response(status_code=413)
        lock = request.headers.get("x-wopi-lock")
        stamp = request.headers.get("x-cool-wopi-timestamp")

        def save():
            with db.tx(uid) as c:
                f = current(c, file_id)
                if f["editor"] != "office":
                    return Response(status_code=404)
                held = lock_of(c, file_id)
                if held and held != lock:
                    return conflict(held, "Locked by another editor")
                gone = c.execute("select at from edit_discard where file_id = %s", (file_id,)).fetchone()
                if gone and gone["at"] > t["created_at"]:
                    # These changes were discarded while this editor was open; do not bring them back.
                    return JSONResponse({"LastModifiedTime": _ts(datetime.now(timezone.utc))})
                d = draft_of(c, f)
                if stamp and stamp != last_modified(f, d):
                    # The file changed underneath the editor (a new version was added); Collabora asks the person what to do.
                    return JSONResponse({"COOLStatusCode": 1010}, status_code=409)
                key = f"drafts/{file_id}/current.{f['edit_kind']}"
                wrapped, blob = encrypt_bytes(data, master, key)
                store.put(key, blob)
                row = c.execute("""insert into edit_draft (file_id, base_version, kind, storage_key, wrapped_key, aad, bytes, updated_by)
                                   values (%s, %s, %s, %s, %s, %s, %s, me())
                                   on conflict (file_id) do update set base_version = excluded.base_version, kind = excluded.kind,
                                     storage_key = excluded.storage_key, wrapped_key = excluded.wrapped_key, aad = excluded.aad,
                                     bytes = excluded.bytes, updated_by = excluded.updated_by, updated_at = clock_timestamp()
                                   returning updated_at""", (file_id, f["version"], f["edit_kind"], key, wrapped, key, len(data))).fetchone()
                return JSONResponse({"LastModifiedTime": _ts(row["updated_at"])})
        out = await run_in_threadpool(save)
        tm.step("save")
        return tm.put(out)

    @app.post("/wopi/files/{file_id}")
    def wopi_lock(file_id: str, request: Request, access_token: str | None = None):
        tm = Timing()
        t = wopi_auth(file_id, access_token)
        tm.step("auth")
        out = lock_op(file_id, request, t)
        tm.step("lock")
        return tm.put(out)

    def lock_op(file_id: str, request: Request, t: dict) -> Response:
        op = request.headers.get("x-wopi-override", "").upper()
        lock, old = request.headers.get("x-wopi-lock", ""), request.headers.get("x-wopi-oldlock")
        if op in ("PUT_RELATIVE", "RENAME_FILE", "DELETE", "PUT_USER_INFO"):
            return Response(status_code=501)
        with db.tx(str(t["account_id"])) as c:
            current(c, file_id)                                     # the file must still be editable
            held = lock_of(c, file_id)
            if op == "GET_LOCK":
                return Response(status_code=200, headers={"X-WOPI-Lock": held or ""})
            if not lock:
                return conflict(held, "No lock given")
            if op == "LOCK" and old is not None:                   # unlock-and-relock
                op, expected = "LOCK", old
            else:
                expected = lock
            if op in ("LOCK", "REFRESH_LOCK"):
                if held and held != expected and held != lock:
                    return conflict(held, "Locked by another editor")
                if op == "REFRESH_LOCK" and held is None:
                    return conflict(None, "Not locked")
                c.execute("""insert into edit_lock (file_id, lock_id, expires_at) values (%s, %s, now() + make_interval(mins => %s))
                             on conflict (file_id) do update set lock_id = excluded.lock_id, expires_at = excluded.expires_at""",
                          (file_id, lock, LOCK_MINUTES))
                return Response(status_code=200)
            if op == "UNLOCK":
                if held != lock:
                    return conflict(held, "Lock does not match")
                c.execute("delete from edit_lock where file_id = %s", (file_id,))
                return Response(status_code=200)
        return Response(status_code=501)

    # -------------------------------------------------------------- outside people (012_outside_office.sql)
    # An outside person given Edit edits a Word, Excel or PowerPoint file here (readers use the viewer, 013). Each
    # opening is its own document in the Office service (its WOPI address carries the token's id), so nobody shares a
    # session. The pages carry their email and code, painted in by the service; print, download and the clipboard are off.
    def guest_auth(tid: str, token: str | None) -> dict:
        if not token:
            raise HTTPException(401, "No access token")
        with db.tx() as c:
            row = c.execute("select * from office_token_check(%s, %s)", (tid, _hash(token))).fetchone()
        if not row:
            raise HTTPException(401, "The access token is not valid")
        return row

    def guest_source(tid: str, token: str) -> tuple[dict, dict | None]:
        with db.tx() as c:
            f = c.execute("select * from office_source(%s, %s)", (tid, _hash(token))).fetchone()
            d = c.execute("select * from guest_draft_get(%s, %s)", (tid, _hash(token))).fetchone()
        if not f:
            raise HTTPException(404, "Not found")
        return f, d

    def guest_modified(f: dict, d: dict | None) -> str:
        return _ts(d["updated_at"] if d else f["version_at"])

    @app.post("/api/sessions/{sid}/office")
    def office_open(sid: str, request: Request, uid: str = Depends(user)):
        """The Office viewer for one visit (POST /api/files/{id}/open started it). Outside people only."""
        host = request.headers.get("host", "")
        origin = request.headers.get("origin") or f"{request.url.scheme}://{host}"
        if urlsplit(origin).netloc != host:
            raise HTTPException(400, "Open the document from the data room itself")
        token = secrets.token_urlsafe(32)
        with db.tx(uid) as c:
            fid = one(c, "select file_id from view_session where id = %s and account_id = me()", (sid,))["file_id"]
            kind = c.execute("select file_office_kind(%s) as k", (fid,)).fetchone()["k"]
            if not kind:
                raise HTTPException(400, "This file is not a Word, Excel or PowerPoint file")
            if not c.execute("select my_file_can_edit(%s) as e", (fid,)).fetchone()["e"]:
                raise HTTPException(403, "You can read this file in the viewer")
            g = c.execute("select * from office_view_grant(%s, %s, %s, %s, %s)",
                          (sid, _hash(request.cookies.get("vdr_s", "")), _hash(token), origin, TOKEN_MINUTES)).fetchone()
        wopi_src = f"{wopi_base()}/wopi/guest/{g['id']}"
        return {"id": str(g["id"]), "mode": "edit",
                "action": f"{action_path(kind)}?WOPISrc={quote(wopi_src, safe='')}&lang=en-GB",
                "access_token": token, "access_token_ttl": int(g["expires_at"].timestamp() * 1000),
                "ui_defaults": UI_DEFAULTS, "css_variables": CSS_VARS}

    @app.get("/api/office/{tid}")
    def office_status(tid: str, uid: str = Depends(user)):
        """Whether an outside editor's opening still holds Edit (the page checks; taking Edit away reopens the viewer)."""
        with db.tx(uid) as c:
            t = c.execute("select account_id from office_token_check(%s)", (tid,)).fetchone()
        if not t or str(t["account_id"]) != uid:
            raise HTTPException(404, "This document is no longer open for editing")
        return {"mode": "edit"}

    @app.post("/api/office/{tid}/commit")
    def office_commit(tid: str, body: CommitIn, uid: str = Depends(user)):
        """An outside editor's Save as new version: their working copy becomes the file's next version."""
        with db.tx(uid) as c:
            t = c.execute("select * from office_token_check(%s)", (tid,)).fetchone()
            if not t or str(t["account_id"]) != uid or t["mode"] != "guest_edit":
                raise HTTPException(403, "You can no longer edit this file")
            d = c.execute("""select d.* from guest_draft d join file f on f.id = d.file_id and f.version = d.base_version
                             where d.file_id = %s and d.account_id = me()""", (t["file_id"],)).fetchone()
            if not d:
                raise HTTPException(400, "There are no changes to save")
        data = decrypt_bytes(store.get(d["storage_key"]), master, bytes(d["wrapped_key"]), d["aad"])
        return commit(uid, str(t["file_id"]), data, d["kind"], body.note, expect_version=d["base_version"], guest=True)

    @app.get("/wopi/guest/{tid}")
    def guest_file_info(tid: str, access_token: str | None = None):
        t = guest_auth(tid, access_token)
        f, d = guest_source(tid, access_token)
        edit = t["mode"] == "guest_edit"
        d = d if edit else None
        return {
            "BaseFileName": wopi_name({**f, "edit_kind": f["kind"]}), "OwnerId": str(f["room_id"]), "UserId": str(t["account_id"]),
            "UserFriendlyName": t["name"], "Size": d["bytes"] if d else f["bytes"], "Version": f"{f['version']}-{guest_modified(f, d)}",
            "LastModifiedTime": guest_modified(f, d),
            "UserCanWrite": edit, "ReadOnly": not edit, "UserCanNotWriteRelative": True, "UserCanRename": False, "SupportsRename": False,
            "SupportsLocks": False, "SupportsGetLock": False, "SupportsUpdate": edit, "PostMessageOrigin": t["origin"],
            # Their name and code in every picture of a page, and nothing that takes the file or its words out.
            # Collabora draws the mark once per 256 px tile, so a long line is cut at the tile edge: email and code
            # only (the time is in the token and the log).
            "WatermarkText": "  ·  ".join(t["label"].split("  ·  ")[:2]), "DisableCopy": True, "DisablePrint": True, "DisableExport": True,
            "HideSaveOption": True, "HidePrintOption": True, "HideExportOption": True, "HideUserList": "true",
            "EnableShare": False, "EnableInsertRemoteImage": False, "EnableInsertRemoteFile": False, "EnableRemoteLinkPicker": False,
            "EnableRemoteAIContent": False, "IsAdminUser": False, "IsAnonymousUser": False, "EnableOwnerTermination": False,
            "DisableInactiveMessages": True, "UserExtraInfo": {}, "IsUserLocked": False, "UserCanOnlyComment": False,
        }

    @app.get("/wopi/guest/{tid}/contents")
    def guest_get_file(tid: str, access_token: str | None = None):
        t = guest_auth(tid, access_token)
        f, d = guest_source(tid, access_token)
        d = d if t["mode"] == "guest_edit" else None
        src = d or f
        data = decrypt_bytes(store.get(src["storage_key"]), master, bytes(src["wrapped_key"]), src["aad"])
        return Response(data, media_type="application/octet-stream", headers={"X-WOPI-ItemVersion": f"{f['version']}-{guest_modified(f, d)}"})

    @app.post("/wopi/guest/{tid}/contents")
    async def guest_put_file(tid: str, request: Request, access_token: str | None = None):
        t = await run_in_threadpool(guest_auth, tid, access_token)
        if t["mode"] != "guest_edit":
            return Response(status_code=401)
        data = await request.body()
        if len(data) > settings.max_upload:
            return Response(status_code=413)
        stamp = request.headers.get("x-cool-wopi-timestamp")

        def save():
            f, d = guest_source(tid, access_token)
            if stamp and stamp != guest_modified(f, d):
                return JSONResponse({"COOLStatusCode": 1010}, status_code=409)      # a new version came in underneath
            key = f"drafts/{f['file_id']}/guest-{t['account_id']}.{f['kind']}"
            wrapped, blob = encrypt_bytes(data, master, key)
            store.put(key, blob)
            with db.tx() as c:
                at = c.execute("select guest_draft_put(%s, %s, %s, %s, %s, %s, %s, %s) as at",
                               (tid, _hash(access_token), f["version"], f["kind"], key, wrapped, key, len(data))).fetchone()["at"]
            return JSONResponse({"LastModifiedTime": _ts(at)})
        return await run_in_threadpool(save)

    @app.post("/wopi/guest/{tid}")
    def guest_wopi_other(tid: str, access_token: str | None = None):
        guest_auth(tid, access_token)
        return Response(status_code=501)                 # no locks, renames or saving elsewhere: one person, one copy

    # -------------------------------------------------------------- /office/ on our own origin
    # The browser only ever talks to us. Every request needs a signed-in staff session whose role may edit, so outside
    # people cannot load even the editor's static files, and the converter is never exposed.
    def cookie_account(token: str | None) -> tuple[str | None, bool]:
        """Who this browser is signed in as, and whether they are Surge staff whose role may edit."""
        if not token:
            return None, False
        with db.tx() as c:
            row = c.execute("select session_account(%s, make_interval(mins => %s)) as id", (_hash(token), app.state.config.get()["idle_minutes"])).fetchone()
        if not row or not row["id"]:
            return None, False
        with db.tx(str(row["id"])) as c:
            return str(row["id"]), bool(c.execute("select is_staff() and can('files.edit') as ok").fetchone()["ok"])     # editing is a role permission (011_roles.sql)

    def staff_cookie(token: str | None) -> bool:
        return cookie_account(token)[1]

    _seen: dict[bytes, tuple[float, bool]] = {}
    _seen_lock = threading.Lock()
    SEEN_FOR = 5.0                      # seconds

    def staff_cookie_recent(token: str | None) -> bool:
        """staff_cookie for the editor's static files: one opening pulls in about 40 of them at once, and
        each asked the database twice. A yes is kept for SEEN_FOR seconds per sign-in; a no is never kept.
        The editor's page, its WOPI calls and its websocket still check every time (staff_cookie)."""
        if not token:
            return False
        h, now = _hash(token), time.monotonic()
        with _seen_lock:
            hit = _seen.get(h)
            if hit and hit[0] > now:
                return True
        ok = staff_cookie(token)
        if ok:
            with _seen_lock:
                if len(_seen) > 1000:
                    _seen.clear()
                _seen[h] = (now + SEEN_FOR, True)
        return ok

    def guest_cookie(token: str | None, tid: str | None = None) -> bool:
        """An outside person with an Office opening from this very sign-in (that one, when tid is given)."""
        acc, staff = cookie_account(token)
        if not acc or staff:
            return False
        with db.tx() as c:
            return bool(c.execute("select office_session_ok(%s, %s) as ok", (_hash(token), tid)).fetchone()["ok"])

    def token_mode(tid: str, acc: str | None) -> dict | None:
        """The opening still holds Edit, asked as its own person (058: no token hash, no identity, no answer)."""
        if not acc:
            return None
        with db.tx(acc) as c:
            return c.execute("select mode from office_token_check(%s)", (tid,)).fetchone()

    def staff_still(token: str | None, path: str, query: str) -> bool:
        """A staff editor's connection: still signed in with Edit, and the WOPI token it opened with still good."""
        if not staff_cookie(token):
            return False
        m = STAFF_SRC.search(unquote(unquote(path + "?" + query)))
        if not m:
            return True
        with db.tx() as c:
            return bool(c.execute("select account_id from edit_token_check(%s, %s)", (_hash(m.group(2)), m.group(1))).fetchone())

    def wopi_target(path: str, query: str) -> tuple[str, str | None]:
        """Which document an Office page or connection is for: ('staff', None) or ('guest', token id)."""
        m = GUEST_SRC.search(unquote(unquote(path + "?" + query)))
        return ("guest", m.group(1)) if m else ("staff", None)

    def frame_error(status: int, message: str) -> Response:
        """What the editor frame shows when it cannot open; OfficeEditor.tsx reads the message from the meta tag."""
        msg = html.escape(message, quote=True)
        return Response(f'<!doctype html><meta charset="utf-8"><meta name="vdr-error" content="{msg}"><title>Editor</title><p>{msg}</p>',
                        status_code=status, media_type="text/html", headers={"Cache-Control": "no-store"})

    def opening_file(request: Request) -> str | None:
        """The staff file an editor page is posted for (its WOPISrc), or None when it names anything else."""
        src = parse_qs(request.url.query).get("WOPISrc", [""])[0]
        m = re.fullmatch(re.escape(wopi_base()) + r"/wopi/files/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", src)
        return m.group(1) if m else None

    @app.api_route("/office/{path:path}", methods=["GET", "POST", "HEAD"], include_in_schema=False)
    async def office_proxy(path: str, request: Request):
        t = Timing()
        token = request.cookies.get("vdr_s")
        if unsafe_office_path(path):
            return Response("Not found", status_code=404)
        static = path.startswith("browser/") and not path.endswith(".html")
        page = path.endswith("/cool.html")
        body = await request.body() if request.method == "POST" else None
        form = dict(parse_qsl(body.decode("latin-1"))) if page and body else {}
        if page and request.method == "POST" and form.get("vdr_open") == "1" and "access_token" not in form:
            # The editor in our own page posts its frame straight here, as soon as the pointer is on Edit: the token is made
            # with the page, so opening the editor costs one round trip less (16 Nov, package B). Same checks as
            # POST /api/files/{id}/edit/office, plus: a form post carries no custom header, so the browser must say it
            # comes from our own page. Our pages send Referrer-Policy: no-referrer, so Chromium sends "Origin: null" on
            # a form post; Sec-Fetch-Site (Chromium, Firefox, Safari 16.4+) says same-origin. Without it the Origin decides.
            host = request.headers.get("host", "")
            site, sent = request.headers.get("sec-fetch-site"), request.headers.get("origin") or ""
            if not (site == "same-origin" if site else urlsplit(sent).netloc == host):
                return frame_error(403, "Open the editor from the data room itself")
            # The origin Collabora posts its messages to. "Origin: null" names none, and behind a proxy that ends TLS
            # the scheme seen here can be http, so the page says its own (location.origin); only the host must match.
            origin = next((o for o in (form.get("vdr_origin", ""), sent) if urlsplit(o).scheme in ("http", "https") and urlsplit(o).netloc == host),
                          f"{request.url.scheme}://{host}")
            fid = opening_file(request)
            acc, ok = await run_in_threadpool(cookie_account, token)
            if not ok or not fid:
                return frame_error(404, "Not found")
            t.step("auth")
            try:
                _, tok, ends = await run_in_threadpool(grant_office, acc, fid, token, origin, t)
            except HTTPException as e:
                return frame_error(e.status_code, str(e.detail))
            except psycopg.errors.InsufficientPrivilege:
                return frame_error(403, "You cannot edit this file")
            body = urlencode({"access_token": tok, "access_token_ttl": str(int(ends.timestamp() * 1000)), "ui_defaults": UI_DEFAULTS,
                              "css_variables": CSS_VARS, "theme": "dark" if form.get("theme") == "dark" else "light"}).encode()
        else:
            if not await run_in_threadpool(staff_cookie_recent if static else staff_cookie, token):
                # An outside editor gets the editor's page and its static files, nothing else: no clipboard, downloads or media.
                if not (path.startswith("browser/") and await run_in_threadpool(guest_cookie, token)):
                    return Response("Not found", status_code=404)
            t.step("auth")
        skip = HOP | {"cookie", "content-length"}
        headers = {k: v for k, v in request.headers.items() if k.lower() not in skip and not (page and k.lower() == "accept-encoding")}
        headers["host"] = request.headers.get("host", "")
        client = office_client()
        req = client.build_request(request.method, "/" + path, params=request.url.query or None, headers=headers, content=body)
        try:
            r = await client.send(req, stream=True)
        except httpx.HTTPError:
            if page:                                # the frame names the reason (OfficeEditor.tsx reads it)
                return frame_error(503, "The editor is not running. Ask whoever looks after the server to start it.")
            return Response("The editor is not running", status_code=503)
        t.step("office")
        out = {k: v for k, v in r.headers.items() if k.lower() not in HOP and k.lower() != "set-cookie"}
        if page and r.status_code == 200:          # the editor's own page: switch off its welcome and feedback pop-ups
            try:
                text = quiet_page((await r.aread()).decode())
            finally:
                await r.aclose()
            out.pop("content-length", None)
            data = text.encode()
            # Never kept by us or the browser: the page carries this opening's token.
            out["cache-control"] = "no-store"
            if "gzip" in request.headers.get("accept-encoding", ""):
                data = gzip.compress(data, 6)       # 11.7 KB -> 3.9 KB on 26.04
                out.update({"content-encoding": "gzip", "vary": "Accept-Encoding"})
            t.step("page")
            return t.put(Response(data, status_code=200, headers=out))
        if not static:
            out["Server-Timing"] = t.header()
        return StreamingResponse(r.aiter_raw(), status_code=r.status_code, headers=out, background=BackgroundTask(r.aclose))

    @app.websocket("/office/{path:path}")
    async def office_ws(ws: WebSocket, path: str):
        import websockets

        token = ws.cookies.get("vdr_s")
        # A browser always says which page opened a websocket, and the cookie rides along from any site: only our own
        # page may open the editor's connection (security review L12).
        if not ws_same_origin(ws.headers):
            await ws.close(code=1008)
            return
        kind, tid = wopi_target(path, ws.url.query)
        acc, staff = await run_in_threadpool(cookie_account, token)
        allowed = await run_in_threadpool(guest_cookie, token, tid) if kind == "guest" else staff
        if unsafe_office_path(path) or not allowed:
            await ws.close(code=1008)
            return
        url = office_url().replace("http://", "ws://", 1) + "/" + path + (f"?{ws.url.query}" if ws.url.query else "")
        fwd = {k: v for k, v in ws.headers.items() if k.lower() in ("origin", "user-agent", "accept-language")}
        try:
            upstream = await websockets.connect(url, additional_headers=fwd, max_size=None, ping_interval=None, open_timeout=10)
        except Exception:
            await ws.close(code=1011)
            return
        await ws.accept()

        async def down():
            async for msg in upstream:
                if kind == "guest":
                    msg = guest_down(msg)
                    if msg is None:
                        continue
                await (ws.send_bytes(msg) if isinstance(msg, bytes) else ws.send_text(msg))

        async def up():
            while True:
                m = await ws.receive()
                if m["type"] == "websocket.disconnect":
                    return
                data = m["bytes"] if m.get("bytes") is not None else m.get("text", "")
                if kind == "guest" and not guest_up(data):
                    continue
                await upstream.send(data)

        async def watch():
            # Access taken away, the person paused, or their sign-in ended: the document closes within seconds. Staff too:
            # their sign-in, their role's Edit and the file's editing token are checked again (security review L12).
            while True:
                await asyncio.sleep(WATCH_EVERY)
                if kind == "guest":
                    if not await run_in_threadpool(token_mode, tid, acc):
                        return
                elif not await run_in_threadpool(staff_still, token, path, ws.url.query):
                    return

        tasks = [asyncio.create_task(down()), asyncio.create_task(up()), asyncio.create_task(watch())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for x in tasks:
                x.cancel()
            await upstream.close()
            try:
                await ws.close()
            except RuntimeError:
                pass
