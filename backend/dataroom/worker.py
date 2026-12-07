"""Background jobs: uploads through their stages, marked copies, rescans.

An upload is stored as encrypted parts by the API, which returns at once. Then, one job per stage:

    scan      the bytes go to clamd over its socket. Found something: held, never opened.
              Scanner down: not_scanned, and the file goes on (outside people wait for a rescan).
    check     the document service checks the file (type, structure, active content, hidden
              details). A PDF comes back clean and is done; anything else goes on to convert.
    convert   the document service turns it into a clean PDF ("Preparing pages").
    ocr, index  any stage other code registered with register_stage(), in that order (none is
              registered: see "page text" below).
    finish    the file's first or next version is recorded, as the person who uploaded it, through
              the same database functions the API uses; then publish and notify if staff asked.

A hold (the file's fault) is final: staff see "Held: reason" and can delete it. A failure (the
service was down, a crash three times) is "failed" with one plain line, and staff can retry.

Page text, for search and Trace a leak, is read after Ready, from the version itself: recording a
version queues an `index` job (migration 025's trigger), which reads each page's own text at once;
pages without text then get an `ocr` job, which has them OCR'd in the document service. A held file
never gets a version, so it is never read; a version not scanned yet waits until a rescan passes.

    python -m dataroom.worker              run the job pools (dataroom/jobs.py)
    python -m dataroom.worker backfill     queue every current version that has not been read yet
    python -m dataroom.worker backfill --retry-ocr
                                           also queue versions with pages still waiting for OCR
    python -m dataroom.worker icons        queue every firm whose website icon is due (orgicon.py)
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import psycopg
from psycopg.types.json import Jsonb

from . import orgicon, textindex
from .copies import build_copy, carry_copy
from .crypto import Master, decrypt_bytes, decrypt_stream, encrypt_bytes, encrypt_stream
from . import storage
from .storage import LocalStore

LEASE = "5 minutes"     # a running job that has not reported for this long lost its worker (a restart, a crash)
TRIES = 3
STAGE_KINDS = ("scan", "check", "convert")

# After-pages stages other code adds (the OCR and search branches). Each runs as its own job kind,
# in this order, after the PDF is made and before the version is recorded.
#   handler(ctx, upload: dict, pdf: Path) -> dict | None   (what it returns is kept in upload.result)
_AFTER_PAGES: dict[str, Callable] = {}
AFTER_PAGES_ORDER = ("ocr", "index")
STAGE_OF = {"ocr": "ocr", "index": "indexing"}


def register_stage(kind: str, handler: Callable) -> None:
    """Add an after-pages stage. `kind` is "ocr" or "index"."""
    if kind not in AFTER_PAGES_ORDER:
        raise ValueError(f"unknown stage {kind}")
    _AFTER_PAGES[kind] = handler


def unregister_stage(kind: str) -> None:
    _AFTER_PAGES.pop(kind, None)


# Job kinds other modules add (Package A, dataroom/seams.py): build_rendition, rebase_branch, analyse,
# make_delta, block_map ... A module named *_jobs.py calls register_kind at import; every worker and the
# pool supervisor import those modules (load_kinds), so the kind gets its pool and is dispatched here
# without this file changing. The built-in kinds above keep their own dispatch in run_once.
@dataclass(frozen=True)
class Job:
    id: int
    kind: str
    file_id: str | None
    payload: dict
    attempts: int
    priority: int


@dataclass(frozen=True)
class Kind:
    kind: str
    handler: Callable           # handler(c, ctx: Context, job: Job) -> None; raise Fail for "not the file's fault, do not retry"
    pool: str                   # the pool that runs it: an existing one in jobs.POOLS, or the one given as new_pool
    new_pool: object = None     # jobs.Pool for a pool of its own (its kinds are filled in from the registrations)
    lease: str = LEASE          # how long a running job may go without reporting before it is put back
    on_failed: Callable | None = None   # on_failed(c, job, message) once it has failed for good


_KINDS: dict[str, Kind] = {}
BUILT_IN = frozenset({*STAGE_KINDS, *AFTER_PAGES_ORDER, "mark_copy", "org_icon"})
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_LEASE = re.compile(r"^[1-9][0-9]{0,3} (seconds|minutes|hours)$")


def register_kind(kind: str, handler: Callable, pool: str, new_pool=None, lease: str = LEASE,
                  on_failed: Callable | None = None) -> Kind:
    """Add a job kind. Only from a module named *_jobs, so every worker process finds it (load_kinds)."""
    mod = getattr(handler, "__module__", "") or ""
    if not mod.rsplit(".", 1)[-1].endswith("_jobs"):
        raise ValueError(f"job kinds are registered from a module named *_jobs, not {mod}")
    if not _NAME.match(kind) or kind in BUILT_IN:
        raise ValueError(f"bad or built-in job kind {kind!r}")
    if not _NAME.match(pool) or not _LEASE.match(lease):
        raise ValueError(f"bad pool name or lease for {kind!r}")
    if new_pool is not None and not all(isinstance(getattr(new_pool, f, None), t) for f, t in
                                        (("workers", int), ("max", int), ("mem_mb", int), ("scale", bool))):
        raise ValueError(f"new_pool for {kind!r} is not a jobs.Pool")
    old = _KINDS.get(kind)
    if old is not None and old.handler is not handler:
        raise ValueError(f"job kind {kind!r} is already registered by {old.handler.__module__}")
    _KINDS[kind] = Kind(kind, handler, pool, new_pool, lease, on_failed)
    return _KINDS[kind]


def unregister_kind(kind: str) -> None:
    """Tests only."""
    _KINDS.pop(kind, None)


def registered_kinds() -> dict[str, Kind]:
    return dict(_KINDS)


def load_kinds() -> list[str]:
    """Import every dataroom/*_jobs.py module (which registers its kinds). Safe to call again."""
    from . import seams
    return seams.discover("_jobs")


@dataclass
class Context:
    dsn: str
    store: LocalStore
    master: Master
    mark_key: bytes
    spool: Path | None = None
    clamd: str | None = None
    mailer: object | None = None
    extra: dict = field(default_factory=dict)

    @classmethod
    def from_env(cls) -> "Context":
        from .mailer import mailer_from_env
        store_dir = os.environ.get("VDR_STORE_DIR", "/srv/dataroom/var/store")
        spool = os.environ.get("VDR_CONVERT_DIR")
        master = Master.from_env()
        # VDR_MAIL_MODE: log (the default, the log file as before) or smtp (the outbox, dataroom/mailer.py)
        from . import derive
        dsn = os.environ["VDR_WORKER_DSN"]
        store = derive.wrap(storage.from_env(store_dir), dsn, master, Path(spool) if spool else None)   # dropped redaction versions are made again (059)
        return cls(dsn, store, master, bytes.fromhex(os.environ["VDR_MARK_KEY"]),
                   Path(spool) if spool else None, os.environ.get("VDR_CLAMD_SOCKET"),
                   mailer_from_env(os.environ["VDR_WORKER_DSN"], master, os.environ.get("VDR_MAIL_LOG", store_dir + "/../mail.log")))


class Fail(Exception):
    """A stage could not run (not the file's fault). The message is shown; staff can retry."""


def recover(c: psycopg.Connection) -> None:
    """Put back jobs whose worker stopped mid-job. A marked copy keeps the pages already built;
    after three tries a job is failed (and an upload with it, so staff can retry)."""
    # registered kinds may have their own lease; names and leases are checked in register_kind
    own = "".join(f" when '{k.kind}' then interval '{k.lease}'" for k in _KINDS.values() if k.lease != LEASE)
    stale = c.execute(f"""with stale as (
                    update job set status = case when attempts >= {TRIES} then 'failed' else 'queued' end,
                                   error = case when attempts >= {TRIES} then 'worker stopped three times' end
                    where status = 'running'
                      and locked_at < now() - case kind when 'ocr' then interval '{TEXT_LEASE}'{own} else interval '{LEASE}' end
                    returning id, status, kind, file_id, payload, attempts, priority)
                  select id, status, kind, file_id, payload, attempts, priority from stale""").fetchall()
    for job_id, status, kind, file_id, payload, attempts, priority in stale:
        if kind in _KINDS:
            if status == "failed" and _KINDS[kind].on_failed:
                _KINDS[kind].on_failed(c, Job(job_id, kind, str(file_id) if file_id else None, payload, attempts, priority),
                                       "worker stopped three times")
        elif kind in ("index", "ocr") and status == "failed" and payload.get("version") is not None:
            text_failed(c, file_id, int(payload["version"]), "worker stopped three times while reading")
        elif kind == "mark_copy":
            c.execute("update marked_copy set status = %s where id = %s and status = 'building'",
                      ("failed" if status == "failed" else "queued", payload.get("copy")))
        elif status == "failed" and payload.get("upload"):
            c.execute("update upload set stage = 'failed', reason = %s, stage_at = now() where id = %s and stage not in ('ready', 'held', 'cancelled')",
                      ("The file could not be prepared. Staff can try again.", payload["upload"]))


def run_once(dsn: str, store: LocalStore, master: Master, mark_key: bytes, kinds: tuple[str, ...] | None = None,
             ctx: Context | None = None, spool: Path | None = None, clamd: str | None = None, mailer=None) -> bool:
    """Take one queued job (of the given kinds) and do it. Returns False when there was nothing to do."""
    ctx = ctx or Context(dsn, store, master, mark_key, spool, clamd, mailer)
    kinds = kinds or ("scan", "check", "convert", *AFTER_PAGES_ORDER, "mark_copy")     # org_icon only in its own pool (jobs.py)
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        recover(c)
        job = c.execute(
            """update job set status = 'running', attempts = attempts + 1, locked_at = now()
               where id = (select id from job where status = 'queued' and kind = any(%s)
                           order by priority, id for update skip locked limit 1)
               returning id, kind, file_id, payload, attempts, priority""", (list(kinds),)).fetchone()
        if not job:
            return False
        job_id, kind, file_id, payload, attempts, priority = job
        if kind == "mark_copy":
            mark_copy(c, ctx, job_id, file_id, payload["copy"], payload.get("from"), payload.get("source"))
            return True
        if kind in _KINDS:
            run_kind(c, ctx, _KINDS[kind], Job(job_id, kind, str(file_id) if file_id else None, payload, attempts, priority))
            return True
        try:
            if kind == "scan" and payload.get("rescan"):
                rescan(c, ctx, str(file_id), int(payload["version"]), update=payload.get("rescan") == "update")
            elif kind in ("index", "ocr") and payload.get("version") is not None:
                read_text(c, ctx, job_id, kind, str(file_id), int(payload["version"]), priority)
            elif kind == "org_icon" and payload.get("org"):
                orgicon.run_job(c, ctx, str(payload["org"]))
            elif payload.get("upload"):
                stage_job(c, ctx, kind, str(payload["upload"]), priority)
            c.execute("update job set status = 'done' where id = %s", (job_id,))
        except Exception as e:  # noqa: BLE001 - a job is retried, then failed with the reason; the worker goes on
            msg = f"{type(e).__name__}: {e}"[:500]
            again = attempts < TRIES and not isinstance(e, Fail)
            c.execute("update job set status = %s, error = %s where id = %s", ("queued" if again else "failed", msg, job_id))
            if not again and payload.get("upload"):
                reason = str(e) if isinstance(e, Fail) else "The file could not be prepared. Staff can try again."
                fail(c, str(payload["upload"]), reason)
            elif kind in ("index", "ocr") and payload.get("version") is not None:
                if again:
                    c.execute("update file_text set status = 'queued', error = %s, updated_at = now() where file_id = %s and version = %s and rendition_id is null",
                              (msg, file_id, int(payload["version"])))
                else:
                    text_failed(c, file_id, int(payload["version"]), msg)
        return True


def run_kind(c, ctx: Context, k: Kind, job: Job) -> None:
    """One job of a registered kind: done, or retried up to TRIES times, or failed with the reason."""
    try:
        k.handler(c, ctx, job)
        c.execute("update job set status = 'done' where id = %s", (job.id,))
    except Exception as e:  # noqa: BLE001 - as for the built-in kinds: retried, then failed with the reason; the worker goes on
        msg = f"{type(e).__name__}: {e}"[:500]
        again = job.attempts < TRIES and not isinstance(e, Fail)
        c.execute("update job set status = %s, error = %s where id = %s", ("queued" if again else "failed", msg, job.id))
        if not again and k.on_failed:
            k.on_failed(c, job, str(e) if isinstance(e, Fail) else msg)


# ---------------------------------------------------------------------------------- uploads
def _upload(c, upload_id: str) -> dict | None:
    cur = c.execute("select * from upload where id = %s", (upload_id,))
    row = cur.fetchone()
    return dict(zip([d.name for d in cur.description], row)) if row else None


def _stage(c, upload_id: str, stage: str, result: dict | None = None) -> None:
    if result is None:
        c.execute("update upload set stage = %s, stage_at = now() where id = %s", (stage, upload_id))
    else:
        c.execute("update upload set stage = %s, stage_at = now(), result = %s where id = %s", (stage, Jsonb(result), upload_id))


def _queue(c, kind: str, up: dict, priority: int) -> None:
    c.execute("insert into job (kind, file_id, payload, priority) values (%s, %s, %s, %s)",
              (kind, up["file_id"], Jsonb({"upload": str(up["id"])}), priority))


def assemble(c, ctx: Context, up: dict, dst: Path) -> str:
    """The upload's bytes, in order, from its encrypted parts. Returns their sha256."""
    h = hashlib.sha256()
    with dst.open("wb") as out:
        for n, wrapped in c.execute("select n, wrapped_key from upload_part where upload_id = %s order by n", (up["id"],)).fetchall():
            key = f"uploads/{up['id']}/{n}"
            with ctx.store.open(key) as f:
                for chunk in decrypt_stream(f, ctx.master, bytes(wrapped), key):
                    h.update(chunk)
                    out.write(chunk)
    if dst.stat().st_size != up["bytes"]:
        raise Fail("The upload is not complete. Send the file again.")
    return h.hexdigest()


def put_encrypted(ctx: Context, src: Path, key: str, aad: str) -> bytes:
    """Encrypt a file into the store without holding it in memory. Returns the wrapped key."""
    with tempfile.NamedTemporaryFile(dir=src.parent, delete=False) as tmp:
        with src.open("rb") as f:
            wrapped = encrypt_stream(f, tmp, ctx.master, aad)
    try:
        ctx.store.put_path(key, tmp.name)
    finally:
        os.unlink(tmp.name)
    return wrapped


def get_decrypted(ctx: Context, key: str, wrapped: bytes, aad: str, dst: Path) -> Path:
    with ctx.store.open(key) as f, dst.open("wb") as out:
        for chunk in decrypt_stream(f, ctx.master, bytes(wrapped), aad):
            out.write(chunk)
    return dst


def stage_job(c, ctx: Context, kind: str, upload_id: str, priority: int) -> None:
    from . import pipeline, scan
    up = _upload(c, upload_id)
    if up is None or up["stage"] in ("ready", "held", "cancelled", "failed"):
        return
    res = dict(up["result"] or {})
    with tempfile.TemporaryDirectory(prefix="vdr-job-") as tmp:
        work = Path(tmp)
        try:
            if kind == "scan":
                src = work / "upload"
                res["sha256"] = assemble(c, ctx, up, src)
                r = scan.scan_file(src, ctx.clamd, max_age_hours=scan_settings(c)["sig_max_age_hours"])
                res["scan"] = r.as_json()
                if r.status == "infected":
                    raise pipeline.Blocked(pipeline.held_reason(r.signature or "unknown"), code=pipeline.hold_code(r.signature or ""),
                                           rule=r.signature)
                _stage(c, upload_id, "checking", res)
                _queue(c, "check", up, priority)
            elif kind == "check":
                src = work / "upload"
                assemble(c, ctx, up, src)
                rep, out = pipeline.check_stage(src, up["name"], work, ctx.spool, policy=_policy(res),
                                                mime=up.get("declared_mime"))
                res["report"] = {**rep.as_json(), "pages": rep.pages}
                res["family"] = out["family"]
                fid = str(up["file_id"])
                okey = f"files/{fid}/original/{secrets.token_hex(8)}.{rep.kind}"
                res["original"] = {"key": okey, "wrapped": put_encrypted(ctx, src, okey, okey).hex(), "bytes": src.stat().st_size}
                if rep.outside is not None:
                    xkey = f"files/{fid}/outside/{secrets.token_hex(8)}.{rep.kind}"
                    res["outside"] = {"key": xkey, "wrapped": put_encrypted(ctx, rep.outside, xkey, xkey).hex(),
                                      "bytes": rep.outside.stat().st_size}
                if out["family"] == "pdf":
                    store_pdf(ctx, up, work / "clean.pdf", res)
                    _stage(c, upload_id, "preparing", res)
                    after_pages(c, ctx, up, res, priority, work / "clean.pdf", start=None)
                else:
                    if out.get("feed"):
                        fkey = f"uploads/{upload_id}/feed"
                        res["feed"] = {"key": fkey, "wrapped": put_encrypted(ctx, work / out["feed"], fkey, fkey).hex()}
                    _stage(c, upload_id, "preparing", res)
                    _queue(c, "convert", up, priority)
            elif kind == "convert":
                if res.get("feed"):
                    src = get_decrypted(ctx, res["feed"]["key"], bytes.fromhex(res["feed"]["wrapped"]), res["feed"]["key"], work / "feed")
                else:
                    src = work / "upload"
                    assemble(c, ctx, up, src)
                rep = pipeline.Report(res["report"]["kind"], res["sha256"], notes=res["report"]["notes"],
                                      scrubbed=res["report"]["scrubbed"], flags=res["report"]["flags"],
                                      engines=res["report"].get("engines", []))
                pdf = pipeline.convert_stage(rep, {"family": res["family"], "feed": None}, src, up["name"], work, ctx.spool,
                                             policy=_policy(res))
                res["report"] = {**rep.as_json(), "pages": rep.pages}
                store_pdf(ctx, up, pdf, res)
                sheet_stage(ctx, up, res, src, work)
                after_pages(c, ctx, up, res, priority, pdf, start=None)
            elif kind in AFTER_PAGES_ORDER:
                pdf = get_decrypted(ctx, res["pdf"]["key"], bytes.fromhex(res["pdf"]["wrapped"]), res["pdf"]["aad"], work / "clean.pdf")
                handler = _AFTER_PAGES.get(kind)
                if handler is not None:
                    got = handler(ctx, up, pdf)
                    if got:
                        res.setdefault("stages", {})[kind] = got
                after_pages(c, ctx, up, res, priority, pdf, start=kind)
        except pipeline.ServiceDown as b:
            raise Fail(str(b)) from None
        except pipeline.Blocked as b:
            hold(c, ctx, up, str(b), res, b.info())


def scan_settings(c) -> dict:
    """Surge's scanner settings (Settings, Security; migration 055)."""
    row = c.execute("select sig_max_age_hours, encrypted_policy, rescan_min_hours from scan_settings()").fetchone()
    return {"sig_max_age_hours": row[0], "encrypted_policy": row[1], "rescan_min_hours": row[2]}


def _policy(res: dict):
    """The limits from the server's settings, and the holds an admin released for this upload."""
    from .scanpolicy import Policy
    pol = Policy.from_env()
    pol.waive = [str(w) for w in (res.get("waive") or [])][:20]
    return pol


def engine_rows(res: dict) -> tuple[list[dict], int | None, str | None]:
    """The report's engine lines with ClamAV first, the signature version and the rule set that read it."""
    from . import pipeline, yarascan
    rows = [pipeline.clamav_row(res.get("scan"))] + list((res.get("report") or {}).get("engines") or [])
    yara_ran = any(r.get("key") == "yara" and r.get("outcome") in ("passed", "incomplete") for r in rows)
    return rows, (res.get("scan") or {}).get("sig_version"), yarascan.rules_version() if yara_ran else None


def sheet_stage(ctx: Context, up: dict, res: dict, src: Path, work: Path) -> None:
    """Preparing pages, for a spreadsheet: its layout for the sheet viewer (sheet_api.py), read from
    the same checked bytes the pages were made from (a CSV after it was made UTF-8). It runs only
    after the scan and the checks, so a held file never gets a layout or tiles. Kept with the upload
    until Ready, when finish() records it with the version. A workbook that cannot be read cell by
    cell is still shown as pages; the report says so."""
    from . import sheet_api
    rep = res["report"]
    if not rep.get("converted") or rep["kind"] not in sheet_api.SHEET_KINDS:
        return
    built = sheet_api.build_layout(src, rep["kind"], up["name"], work, ctx.spool)
    notes = rep.setdefault("notes", [])
    if built is None:
        notes.append("Shown as pages, not as a sheet: the workbook is too large or could not be read cell by cell")
        return
    if notes and notes[0].startswith("Turned into pages from a"):
        notes[0] = f"Shown as a spreadsheet, read from the {rep.get('label') or rep['kind']}"
    wider = sum(len(sh["widened"]) for sh in built[1]["sheets"])
    if wider:
        notes.append(f"{wider} narrow {'column is' if wider == 1 else 'columns are'} drawn a little wider so nothing in "
                     f"{'it' if wider == 1 else 'them'} is cut off")
    raw = work / "sheets.json"
    raw.write_bytes(built[0])
    key = f"uploads/{up['id']}/sheets.json"
    res["sheet"] = {"key": key, "wrapped": put_encrypted(ctx, raw, key, key).hex()}


def store_pdf(ctx: Context, up: dict, pdf: Path, res: dict) -> None:
    """The clean PDF, encrypted where the version will point. A first version is bound to the file
    id (as file_checked records it), a later one to its own key (as add_version records it)."""
    fid = str(up["file_id"])
    if up["kind"] == "file":
        key, aad = f"files/{fid}/clean.pdf", fid
    else:
        key = f"files/{fid}/{secrets.token_hex(8)}.pdf"
        aad = key
    res["pdf"] = {"key": key, "aad": aad, "wrapped": put_encrypted(ctx, pdf, key, aad).hex(), "bytes": pdf.stat().st_size}


def after_pages(c, ctx: Context, up: dict, res: dict, priority: int, pdf: Path, start: str | None) -> None:
    """Queue the next registered after-pages stage, or finish."""
    order = list(AFTER_PAGES_ORDER)
    rest = order[order.index(start) + 1:] if start else order
    for kind in rest:
        if kind in _AFTER_PAGES:
            _stage(c, str(up["id"]), STAGE_OF[kind], res)
            _queue(c, kind, up, priority)
            return
    finish(c, ctx, up, res)


def _as(c, account_id) -> None:
    c.execute("select set_config('vdr.account_id', %s, true)", (str(account_id),))


def finish(c, ctx: Context, up: dict, res: dict) -> None:
    """Record the version as the person who uploaded it, then publish and tell people if asked."""
    fid, rep = str(up["file_id"]), res["report"]
    pdf, orig = res["pdf"], res["original"]
    scan_ = res.get("scan") or {}
    out = res.get("outside") or {}
    report = Jsonb({**{k: v for k, v in rep.items() if k != "pages"}, "scan": {k: scan_.get(k) for k in ("status", "engine", "ms")}})
    sha = bytes.fromhex(res["sha256"])
    if gone(c, ctx, up, res):
        return
    with c.transaction():
        _as(c, up["account_id"])
        if up["kind"] == "file":
            c.execute("select file_checked(%s, true, %s, %s, %s, %s, %s, null, %s)",
                      (fid, rep["pages"], up["bytes"], sha, pdf["key"], bytes.fromhex(pdf["wrapped"]), report))
            v = 1
        else:
            v = c.execute("select add_version(%s, %s, %s, %s, %s, %s, %s, %s, 'upload', %s)",
                          (fid, rep["pages"], up["bytes"], sha, pdf["key"], bytes.fromhex(pdf["wrapped"]), pdf["aad"], report,
                           up["note"] or None)).fetchone()[0]
        c.execute("select set_original(%s, %s, %s, %s, %s, %s, %s, %s)",
                  (fid, v, rep["kind"], orig["key"], bytes.fromhex(orig["wrapped"]), orig["key"], orig["bytes"], sha))
        if res.get("sheet"):
            from . import sheet_api
            with tempfile.TemporaryDirectory(prefix="vdr-job-") as tmp:
                raw = get_decrypted(ctx, res["sheet"]["key"], bytes.fromhex(res["sheet"]["wrapped"]), res["sheet"]["key"],
                                    Path(tmp) / "sheets.json").read_bytes()
            sheet_api.keep_layout(c, ctx.store, ctx.master, fid, v, (raw, json.loads(raw)))
        rows, sig, rules = engine_rows(res)
        c.execute("select gate_record_v2(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                  (fid, v, "clean" if scan_.get("status") == "clean" else "not_scanned", scan_.get("engine"), scan_.get("ms"),
                   Jsonb(rep.get("scrubbed", [])), Jsonb(rep.get("flags", [])), out.get("key"),
                   bytes.fromhex(out["wrapped"]) if out else None, out.get("key"), out.get("bytes"), Jsonb(rows), sig, rules))
        if up["then_publish"]:
            c.execute("select publish_file(%s, true)", (fid,))
        c.execute("update upload set stage = 'ready', version = %s, result = %s, stage_at = now(), finished_at = now() where id = %s",
                  (v, Jsonb(res), up["id"]))
    drop_parts(c, ctx, up)
    tell(c, ctx, up, fid)


def tell(c, ctx: Context, up: dict, fid: str) -> None:
    """Upload alerts staff set on the folder or room, and, if asked, the people outside Surge who can
    open the file now. Sent as the uploader, the same emails the API sends."""
    if ctx.mailer is None:
        return
    with c.transaction():
        _as(c, up["account_id"])
        alerts = c.execute("select to_email, person_name, person_org, person_email, file_name, room_name from alerts_due(%s, 'upload')", (fid,)).fetchall()
        people, f = [], None
        if up["then_notify"]:
            f = c.execute("select f.name, f.status, r.name from file f join room r on r.id = f.room_id where f.id = %s", (fid,)).fetchone()
            if f and f[1] == "published":
                # only people whose line on the file is main: someone on a branch is not told main changed (043)
                people = [(p[0], p[1]) for p in c.execute(
                    """select email, name from file_people(%s) p where member_status = 'active'
                       and level in ('view', 'download_marked', 'download_original')
                       and p.account_id = any(file_on_main(%s, array(select account_id from file_people(%s))))""", (fid, fid, fid)).fetchall()]
            sender = c.execute("select name from account where id = %s", (up["account_id"],)).fetchone()[0]
            c.execute("select log('file.notified', %s, %s)", (up["room_id"], Jsonb({"file": fid, "name": up["name"], "people": len(people), "when": "ready"})))
    for to, pname, porg, pemail, fname, rname in alerts:
        ctx.mailer.send(to, f"{pname} uploaded {fname}",
                        f"{pname} ({porg}, {pemail}) uploaded {fname} in {rname}.\n\n"
                        "You asked to be told about this. You get at most one email per person every 12 hours for each alert. "
                        "Turn it off where you switched it on.")
    note = (up["notify_note"] or "").strip()
    for email, _ in people:
        ctx.mailer.send(email, f"{f[0]} is ready in {f[2]}",
                        (f"{note}\n\n" if note else "") +
                        f"{sender} at Surge Private Equity has added or updated {f[0]} in {f[2]}.\n\n"
                        "Sign in to the data room to open it. No file is ever attached to an email.")


def gone(c, ctx: Context, up: dict, res: dict) -> bool:
    """The file was deleted while its upload was being prepared: stop, keep nothing."""
    st = c.execute("select status from file where id = %s", (up["file_id"],)).fetchone()
    if st is not None and st[0] != "removed":
        return False
    c.execute("update upload set stage = 'cancelled', finished_at = now(), stage_at = now() where id = %s", (up["id"],))
    drop_parts(c, ctx, up)
    for k in ("original", "outside", "pdf", "feed"):
        if res.get(k):
            ctx.store.delete(res[k]["key"])
    return True


def hold(c, ctx: Context, up: dict, reason: str, res: dict, info: dict | None = None) -> None:
    """The file failed a check: never converted, never shown. Staff see the reason and the engine that held
    it in Activity and on the file, and Delete it; an admin can release a hold that allows it (a YARA rule,
    a hidden program, a macro dropper, a remote link: scanpolicy.HOLDS), with a reason, and then it goes
    through the checks again with that one hold waived. People outside Surge see only "being checked",
    unless the hold is one they can fix (a wrong type, a damaged file, too many pages).

    The bytes of a releasable hold stay as the encrypted upload parts (deleted with the file, or after 30
    days: chores); nothing converted or cleaned is ever kept for a held file."""
    from .scanpolicy import hold_info
    fid = str(up["file_id"])
    if gone(c, ctx, up, res):
        return
    info = dict(info or hold_info("damaged"))
    if info.get("code") == "encrypted" and scan_settings(c)["encrypted_policy"] == "refuse":
        info["tell"] = True                    # Surge chose to tell the sender to send it without a password
    scan_ = res.get("scan") or {}
    rows, _, _ = engine_rows(res)
    res["held_by"] = info
    detail = {"file": fid, "name": up["name"], "reason": reason, "upload": str(up["id"]), "decision": "held",
              "scan": scan_.get("status"), "engine": info.get("engine_name") or scan_.get("engine"), "code": info.get("code"),
              "rule": info.get("rule"), "releasable": info.get("releasable")}
    with c.transaction():
        _as(c, up["account_id"])
        if up["kind"] == "file":
            c.execute("select file_checked(%s, false, null, %s, null, null, null, %s, %s)",
                      (fid, up["bytes"], reason, Jsonb({"scan": {k: scan_.get(k) for k in ("status", "engine", "ms")},
                                                        "engines": rows, "held_by": info})))
        else:
            c.execute("select log('file.version_held', %s, %s)", (up["room_id"], Jsonb(detail)))
        c.execute("select log('file.gate', %s, %s)", (up["room_id"], Jsonb(detail)))
        c.execute("update upload set stage = 'held', reason = %s, result = %s, hold = %s, stage_at = now(), finished_at = now() where id = %s",
                  (reason, Jsonb(res), Jsonb(info), up["id"]))
    if not info.get("releasable"):
        drop_parts(c, ctx, up)
    for k in ("original", "outside", "pdf", "feed"):           # nothing converted or cleaned of a held file is kept
        if res.get(k):
            ctx.store.delete(res[k]["key"])


def fail(c, upload_id: str, reason: str) -> None:
    c.execute("""update upload set stage = 'failed', reason = %s, stage_at = now()
                 where id = %s and stage not in ('ready', 'held', 'cancelled')""", (reason[:300], upload_id))
    up = _upload(c, upload_id)
    if up:
        with c.transaction():
            _as(c, up["account_id"])
            c.execute("select log('file.upload_failed', %s, %s)", (up["room_id"], Jsonb({"file": str(up["file_id"]), "name": up["name"],
                                                                                         "reason": reason, "upload": upload_id})))


def drop_parts(c, ctx: Context, up: dict) -> None:
    ctx.store.delete_prefix(f"uploads/{up['id']}")
    c.execute("delete from upload_part where upload_id = %s", (up["id"],))


# ---------------------------------------------------------------------------------- rescans
def rescan(c, ctx: Context, file_id: str, version: int, update: bool = False) -> None:
    """Read a stored version again: the original as uploaded if kept, else the checked PDF.

    Without `update`: a version the scanner could not read when it arrived (gate_unscanned); clean, and
    outside people can open it. With `update` (docs/SCANNER.md, item 7): a version read with older ClamAV
    signatures or older YARA rules than now (gate_rescan_due); ClamAV reads it, then the document service
    reads it with the rules, sandboxed. A find holds the whole file at once (gate_rescanned_v2) and the
    room's admins are emailed; nothing found records the versions that read it."""
    from . import convert, pipeline, scan, yarascan
    from .scanpolicy import Policy, hold_info
    row = c.execute("""select coalesce(o.storage_key, v.storage_key), coalesce(o.wrapped_key, v.wrapped_key), coalesce(o.aad, v.aad)
                       from file_version v left join file_original o on o.file_id = v.file_id and o.version = v.version
                       where v.file_id = %s and v.version = %s""", (file_id, version)).fetchone()
    if row is None:
        return
    sets = scan_settings(c)
    hits, rules, ms = [], None, 0
    with tempfile.TemporaryDirectory(prefix="vdr-rescan-") as tmp:
        src = get_decrypted(ctx, row[0], bytes(row[1]), row[2], Path(tmp) / "file")
        r = scan.scan_file(src, ctx.clamd, max_age_hours=sets["sig_max_age_hours"])
        if update and r.status != "infected":
            try:
                got = convert.submit_yara(src, Path(tmp), ctx.spool, policy=Policy.from_env().as_json())
            except convert.ServiceDown as e:
                raise Fail(str(e)) from None           # tried again later; the file stays as it is meanwhile
            except convert.ConvertError:
                got = {}                               # could not be read now; it passed when it arrived
            hits, ms = got.get("hits") or [], int(got.get("ms") or 0)
            if not got.get("skipped") and got.get("rules"):
                rules = got["rules"]
    if r.status == "infected":
        info = hold_info(pipeline.hold_code(r.signature or ""), r.signature)
        reason, engine = pipeline.held_reason(r.signature or "unknown"), r.engine
    elif hits:
        b = pipeline._yara_hold(hits)
        info, reason, engine = b.info(), str(b), yarascan.engine_version()
    elif r.status == "clean":
        c.execute("select gate_rescanned_v2(%s, %s, 'clean', %s, %s, %s, %s, null, null)",
                  (file_id, version, r.engine, r.ms + ms, r.sig_version, rules))
        return
    else:
        return                                         # not scanned (scanner down, old signatures): asked again later
    got = c.execute("select gate_rescanned_v2(%s, %s, 'held', %s, %s, %s, %s, %s, %s)",
                    (file_id, version, engine, r.ms + ms, r.sig_version, rules, reason, Jsonb(info))).fetchone()[0]
    if got == "held":
        alert_admins(c, ctx, file_id, f"A file was held by a later scan: {reason}")


def alert_admins(c, ctx: Context, file_id: str | None, line: str) -> None:
    """Email Surge's active admins (the people who can release or delete a held file)."""
    if ctx.mailer is None:
        return
    where = ""
    if file_id:
        f = c.execute("select f.name, r.name from file f join room r on r.id = f.room_id where f.id = %s", (file_id,)).fetchone()
        if f:
            where = f"\n\nFile: {f[0]}\nRoom: {f[1]}\n\nPeople outside Surge cannot open it. Open the room's Activity to release or delete it."
    for (email,) in c.execute("select email from account where role = 'admin' and status = 'active'").fetchall():
        ctx.mailer.send(email, "Data room: " + line[:120], line + where)


def signature_watch(c, ctx: Context, engine: str | None) -> None:
    """Keep staff told how fresh ClamAV's signatures are (Settings shows it), and email the admins at most
    every 12 hours while they are older than the setting: files then wait as "not scanned"."""
    from . import scan
    number, age = scan.signatures(engine)
    limit = scan_settings(c)["sig_max_age_hours"]
    old = c.execute("select value from scanner_state where key = 'signatures'").fetchone()
    old = old[0] if old else {}
    stale = age is not None and age > limit
    alerted = old.get("alerted_at")
    due = stale and (not alerted or c.execute("select %s::timestamptz < now() - interval '12 hours'", (alerted,)).fetchone()[0])
    value = {"engine": engine, "version": number, "age_hours": age, "limit_hours": limit, "stale": stale,
             "alerted_at": (c.execute("select now()::text").fetchone()[0] if due else alerted) if stale else None}
    c.execute("""insert into scanner_state (key, value, updated_at) values ('signatures', %s, now())
                 on conflict (key) do update set value = excluded.value, updated_at = now()""", (Jsonb(value),))
    if due:
        line = f"Virus signatures are {age} hours old (the limit is {limit})"
        c.execute("select log('scanner.signatures_old', null, %s)", (Jsonb({"engine": engine, "age_hours": age, "limit_hours": limit}),))
        alert_admins(c, ctx, None, line + ". New uploads wait as not scanned until freshclam updates them. See docs/FRESHCLAM.md.")


def chores(ctx: Context) -> None:
    """Every minute: queue rescans when the scanner is up (versions never scanned, then versions read with
    older signatures or rules, both at backfill priority in the scan pool), keep an eye on the signatures'
    age, drop uploads abandoned for a day and the kept bytes of holds nobody released, queue the firm icons
    that are due (orgicon.py) and the outbox messages due for another try (mail_jobs.py)."""
    from . import jobs, scan, yarascan
    with psycopg.connect(ctx.dsn, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        if scan.available(ctx.clamd):
            for fid, v in c.execute("select file_id, version from gate_unscanned(50)").fetchall():
                c.execute("insert into job (kind, file_id, payload, priority) values ('scan', %s, %s, %s)",
                          (fid, Jsonb({"rescan": True, "version": v}), jobs.BACKFILL))
            engine = scan.version(ctx.clamd)
            signature_watch(c, ctx, engine)
            number, age = scan.signatures(engine)
            if age is not None and age <= scan_settings(c)["sig_max_age_hours"] and yarascan.available():
                for fid, v in c.execute("select file_id, version from gate_rescan_due(20, %s, %s, %s)",
                                        (number, yarascan.rules_version(), scan_settings(c)["rescan_min_hours"])).fetchall():
                    c.execute("insert into job (kind, file_id, payload, priority) values ('scan', %s, %s, %s)",
                              (fid, Jsonb({"rescan": "update", "version": v}), jobs.BACKFILL))
        for (uid,) in c.execute("""update upload set stage = 'cancelled', finished_at = now()
                                   where stage = 'uploading' and stage_at < now() - interval '1 day' returning id""").fetchall():
            ctx.store.delete_prefix(f"uploads/{uid}")
            c.execute("delete from upload_part where upload_id = %s", (uid,))
            c.execute("update file set status = 'removed' where id = (select file_id from upload where id = %s and kind = 'file') and status = 'checking'", (uid,))
        # a releasable hold keeps its encrypted parts (hold()); not once the file is deleted, nor after 30 days
        for (uid,) in c.execute("""select u.id from upload u join file f on f.id = u.file_id
                                   where u.stage = 'held' and exists (select 1 from upload_part p where p.upload_id = u.id)
                                     and (f.status = 'removed' or u.finished_at < now() - interval '30 days') limit 50""").fetchall():
            ctx.store.delete_prefix(f"uploads/{uid}")
            c.execute("delete from upload_part where upload_id = %s", (uid,))
        if orgicon.enabled():
            orgicon.queue_due(c)
        c.execute("select mail_requeue_due()")       # outbox messages whose next try has come (054, mail_jobs.py)
        from . import cache_jobs
        cache_jobs.queue_due(c)                      # the regenerable caches kept within their caps (059, cache_jobs.py)


# ---------------------------------------------------------------------------------- marked copies
def mark_copy(c, ctx: Context, job_id: int, file_id, copy_id: str, from_version: int | None = None,
              source: str | None = None) -> None:
    """Build one marked copy. With `from_version`, the copy is carried forward from that version: only
    what changed is marked again (copies.carry_copy). Without `source` it is a spare carried in place
    (add_version, 035); with `source` it is a new row for a person, carried from their own ready copy of
    that version, same code (037). If that copy is no longer ready, the copy is marked from nothing."""
    try:
        row = c.execute("update marked_copy set status = 'building' where id = %s and status = 'queued' returning code, version, rendition_id",
                        (copy_id,)).fetchone()
        if row is None:                      # retired because a newer version replaced it
            c.execute("update job set status = 'cancelled' where id = %s", (job_id,))
            return
        code, version, rendition = row
        if rendition is not None:
            # A copy of a branch's rendition is made by Package F's rendition_copy job from the rendition as F
            # stores it (042), never here: marking it from the version's own PDF would put main's pages in it.
            raise RuntimeError("a copy of a rendition is made by rendition_copy, not mark_copy")
        # each copy is built from the version it belongs to, even if the file has moved on since
        storage_key, wrapped, aad = c.execute("select storage_key, wrapped_key, aad from file_version where file_id = %s and version = %s",
                                              (file_id, version)).fetchone()
        prev = c.execute("select storage_key, wrapped_key, aad from file_version where file_id = %s and version = %s",
                         (file_id, from_version)).fetchone() if from_version is not None else None
        if source is not None and prev is not None and c.execute(
                "select 1 from marked_copy where id = %s and status = 'ready' and code = %s and version = %s",
                (source, code, from_version)).fetchone() is None:
            prev = None                      # nothing usable to carry from: marked from nothing, as before 037
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "clean.pdf"
            pdf.write_bytes(decrypt_bytes(ctx.store.get(storage_key), ctx.master, bytes(wrapped), aad))
            if prev is not None:
                old = Path(tmp) / "before.pdf"
                old.write_bytes(decrypt_bytes(ctx.store.get(prev[0]), ctx.master, bytes(prev[1]), prev[2]))
                carry_copy(old, pdf, str(copy_id), code, ctx.mark_key, ctx.master, ctx.store,
                           on_page=lambda n: progress(c, job_id, copy_id, n), source_id=str(source) if source else None)
            else:
                build_copy(pdf, str(copy_id), code, ctx.mark_key, ctx.master, ctx.store,
                           on_page=lambda n: progress(c, job_id, copy_id, n))
        # its size, for the copy cache's cap (copycache.py); a copy built again after an eviction holds pages again
        c.execute("""update marked_copy set status = 'ready', ready_at = now(), bytes = %s, evicted_at = null, fresh = %s
                     where id = %s and status = 'building'""", (ctx.store.size(f"copies/{copy_id}"), prev is None, copy_id))
        c.execute("update job set status = 'done' where id = %s", (job_id,))
    except Exception as e:  # noqa: BLE001  the job is marked failed with the reason; the worker keeps going
        c.execute("update marked_copy set status = 'failed' where id = %s", (copy_id,))
        c.execute("update job set status = 'failed', error = %s where id = %s", (f"{type(e).__name__}: {e}"[:500], job_id))


def progress(c: psycopg.Connection, job_id: int, copy_id: str, n: int) -> None:
    """A page is ready: readers can have it, and the job's lease is renewed. A rebuild after a
    restart never lowers the count, so pages already read stay readable."""
    c.execute("update marked_copy set pages_done = greatest(pages_done, %s) where id = %s", (n, copy_id))
    c.execute("update job set locked_at = now() where id = %s", (job_id,))


# ------------------------------------------------------------------------- page text and OCR
# Read after Ready, never as an upload stage: a 100-page scan takes minutes of OCR, and nobody should
# wait that long for Ready; and versions made outside an upload (a redaction, an edit, a restore) are
# read the same way. `index` reads each page's own text at once (pool "index"); pages without any
# get an `ocr` job (pool "ocr"), which has them OCR'd in the document service and reads them again.
TEXT_LEASE = "20 minutes"     # an ocr job renews it after every batch of ten pages; one batch may wait for the OCR pool
OCR_ENGINE = "OCRmyPDF and Tesseract (eng)"
_NO_OCR = object()


def default_ocr(spool: Path | None):
    return lambda src, tmp: textindex.ocr_pdf(src, tmp, spool)


def ocr_for(ctx: Context):
    """The OCR to use: a test's double (ctx.extra["ocr"], None for none), else the document service,
    unless VDR_OCR=0."""
    got = ctx.extra.get("ocr", _NO_OCR)
    if got is not _NO_OCR:
        return got
    return None if os.environ.get("VDR_OCR", "1") == "0" else default_ocr(ctx.spool)


def read_text(c: psycopg.Connection, ctx: Context, job_id: int, kind: str, file_id: str, version: int, priority: int) -> None:
    """One `index` or `ocr` job. An index job that leaves pages without text queues the ocr job."""
    ocr = ocr_for(ctx) if kind == "ocr" else None
    engine = ctx.extra.get("engine", OCR_ENGINE) if ocr else None
    res = index_version(c, ctx.store, ctx.master, file_id, version, ocr, engine,
                        renew=lambda: c.execute("update job set locked_at = now() where id = %s", (job_id,)))
    if kind == "index" and res is not None and res.ocr_missing and ocr_for(ctx) is not None:
        c.execute("""insert into job (kind, file_id, payload, priority) select 'ocr', %s, %s, %s
                     where not exists (select 1 from job where kind = 'ocr' and file_id = %s and status in ('queued', 'running')
                                       and (payload->>'version')::int = %s)""",
                  (file_id, Jsonb({"version": version}), priority, file_id, version))


def text_failed(c: psycopg.Connection, file_id, version, msg: str) -> None:
    c.execute("update file_text set status = 'failed', error = %s, updated_at = now() where file_id = %s and version = %s and rendition_id is null",
              (msg[:500], file_id, version))


def run_text_once(dsn: str, store: LocalStore, master: Master, ocr=None, engine: str | None = None) -> bool:
    """One index or ocr job, with this OCR (a test's double, or None for none). For tests and scripts;
    the service runs these jobs in its "index" and "ocr" pools."""
    ctx = Context(dsn, store, master, b"", extra={"ocr": ocr, "engine": engine})
    return run_once(dsn, store, master, b"", kinds=("index", "ocr"), ctx=ctx)


def _text_status(c: psycopg.Connection, file_id: str, version: int, status: str) -> None:
    """Main's file_text row for a version (rendition_id null) set to status, made if missing. Names no key in
    ON CONFLICT, so it works on either side of migration 039 (which replaced the primary key)."""
    c.execute("insert into file_text (file_id, version, status) values (%s, %s, %s) on conflict do nothing", (file_id, version, status))
    c.execute("""update file_text set status = %s, updated_at = now()
                 where file_id = %s and version = %s and rendition_id is null""", (status, file_id, version))


def index_version(c: psycopg.Connection, store: LocalStore, master: Master, file_id: str, version: int, ocr, engine, renew):
    """Read one version's pages and store them. Returns what was read, or None when it was not read:
    not the current version any more, or not passed by the virus scan (it is queued again when it is)."""
    row = c.execute("""select fv.storage_key, fv.wrapped_key, fv.aad, f.version as current, f.status, g.scan
                       from file_version fv join file f on f.id = fv.file_id
                       left join file_gate g on g.file_id = fv.file_id and g.version = fv.version
                       where fv.file_id = %s and fv.version = %s""",
                    (file_id, version)).fetchone()
    if row is None:
        return None
    key, wrapped, aad, current, status, scan = row
    if scan is not None and scan != "clean":
        # never read bytes the scanner has not passed; 025's trigger queues it again when a rescan does
        _text_status(c, file_id, version, 'waiting')
        return None
    if status == "blocked":
        return None
    if current != version or status == "removed":
        # a newer version came before this one was read; only the current version is ever searched
        _text_status(c, file_id, version, 'superseded')
        return None
    _text_status(c, file_id, version, 'reading')
    with tempfile.TemporaryDirectory() as tmp:
        clean = Path(tmp) / "clean.pdf"
        clean.write_bytes(decrypt_bytes(store.get(key), master, bytes(wrapped), aad))
        res = textindex.read_version(clean, ocr, renew, engine)
        okey = owrapped = None
        if res.source_pdf is not None:
            okey = f"files/{file_id}/text/v{version}-{secrets.token_hex(6)}.pdf"
            owrapped, blob = encrypt_bytes(res.source_pdf.read_bytes(), master, okey)
            store.put(okey, blob)
    with c.transaction():
        if c.execute("select version from file where id = %s for share", (file_id,)).fetchone()[0] != version:
            c.execute("""update file_text set status = 'superseded', updated_at = now()
                         where file_id = %s and version = %s and rendition_id is null""", (file_id, version))
            return None
        # main's older versions are never searched again (a branch's rows, rendition_id set, are its own)
        c.execute("delete from doc_chunk where file_id = %s and rendition_id is null", (file_id,))
        with c.cursor() as cur:
            cur.executemany("""insert into doc_chunk (file_id, version, page, source, ocr_reason, body, words, boxes, aspect)
                               values (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                            [(file_id, version, p.page, p.source, p.reason or None, p.body, p.words, p.boxes, p.aspect) for p in res.pages])
        c.execute("""update file_text set status = %s, pages = %s, ocr_pages = %s, ocr_missing = %s, ocr_storage_key = %s,
                            ocr_wrapped_key = %s, ocr_aad = %s, ocr_engine = %s, error = %s, seconds = %s, updated_at = now()
                     where file_id = %s and version = %s and rendition_id is null""",
                  ("partial" if res.ocr_missing else "ready", len(res.pages), res.ocr_pages, res.ocr_missing, okey, owrapped, okey,
                   res.engine, res.error, res.seconds, file_id, version))
    return res


def backfill(dsn: str, retry_ocr: bool = False) -> int:
    """Queue the current version of every file not read yet (and, with retry_ocr, every one with pages
    still waiting for OCR). Safe to run twice: a version already queued or being read is skipped.
    Versions the virus scan has not passed are skipped; they are queued when it does."""
    from .jobs import BACKFILL
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        n = c.execute("""with todo as (
                           select f.id, f.version from file f join file_version fv on fv.file_id = f.id and fv.version = f.version
                           left join file_text t on t.file_id = f.id and t.version = f.version
                           left join file_gate g on g.file_id = f.id and g.version = f.version
                           where f.status not in ('removed', 'blocked', 'checking')
                             and (g.file_id is null or g.scan = 'clean')       -- never bytes the scanner has not passed
                             and (t.file_id is null or t.status in ('waiting', 'queued', 'reading', 'failed')
                                  or (%s and t.status = 'partial' and cardinality(t.ocr_missing) > 0))
                             and not exists (select 1 from job j where j.kind in ('index', 'ocr') and j.file_id = f.id
                                             and j.status in ('queued', 'running') and (j.payload->>'version')::int = f.version)),
                         marked as (
                           insert into file_text (file_id, version) select id, version from todo on conflict do nothing),
                         requeued as (                                -- main's row (rendition_id null) already there
                           update file_text t set status = 'queued', updated_at = now() from todo
                           where t.file_id = todo.id and t.version = todo.version and t.rendition_id is null)
                         insert into job (kind, file_id, payload, priority)
                         select 'index', id, jsonb_build_object('version', version), %s from todo""",
                      (retry_ocr, BACKFILL)).rowcount
    return n


def main() -> None:
    """Run the job pools (dataroom/jobs.py), or `backfill` (see the top of this file)."""
    if len(sys.argv) > 1 and sys.argv[1] == "backfill":
        print(f"queued {backfill(os.environ['VDR_WORKER_DSN'], '--retry-ocr' in sys.argv)} versions to read")
        return
    if len(sys.argv) > 1 and sys.argv[1] == "icons":
        with psycopg.connect(os.environ["VDR_WORKER_DSN"], autocommit=True) as c:
            c.execute("set search_path = vdr, public")
            print(f"queued {orgicon.queue_due(c, 1_000_000)} firm icons to fetch")
        return
    from . import jobs
    jobs.main()


def _json(x) -> str:                          # pragma: no cover - debugging aid
    return json.dumps(x, default=str)


if __name__ == "__main__":
    main()
