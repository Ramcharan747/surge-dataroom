"""Uploads in the background, end to end through the API and the worker's stages.

The upload request only stores the bytes, in parts that can be sent again after a dropped
connection. The scan, the checks and the pages are jobs. People outside Surge never see a file
before it is Ready, never see a held file, and, while the scan_hold setting is on, never see a file
the virus scanner has not read. Tests run in order and build on each other.
"""
import io
import os
import re
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest

pytest.importorskip("trustmark")
from fastapi.testclient import TestClient  # noqa: E402

from dataroom import convert, jobs, worker  # noqa: E402
from dataroom.api import create_app  # noqa: E402
from dataroom.config import Settings  # noqa: E402
from dataroom.crypto import Master  # noqa: E402
from dataroom.mailer import MemoryMailer  # noqa: E402
from fake_clamd import EICAR  # noqa: E402
from test_pipeline import make_pdf  # noqa: E402
from uploads import done, settle  # noqa: E402

OWNER, APP, WORKER = (os.environ.get(k) for k in ("VDR_OWNER_DSN", "VDR_APP_DSN", "VDR_WORKER_DSN"))
pytestmark = pytest.mark.skipif(not (OWNER and APP and WORKER), reason="set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
HDR = {"x-requested-with": "dataroom"}
PART = 64 * 1024
S = {}


def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


@pytest.fixture(scope="module")
def ctx(tmp_path_factory, services):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
    owner("insert into org (id, name, domain) values ('00000000-0000-4000-a000-000000000001', 'Surge Private Equity', 'surge.example')")
    owner("insert into account (email, name, org_id, is_staff, role) values ('jim@surge.example', 'Jim Bennett', '00000000-0000-4000-a000-000000000001', true, 'admin')")
    tmp = tmp_path_factory.mktemp("uploads")
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False,
                        convert_dir=str(services["spool"]), part_size=PART, max_upload=4 * 1024 * 1024)
    mailer = MemoryMailer()
    app = create_app(settings, mailer)
    yield SimpleNamespace(app=app, mailer=mailer, tmp=tmp, settings=settings, clamd=services["clamd"],
                          client=lambda: TestClient(app, headers=HDR))
    app.state.db.close()


def sign_in(ctx, email):
    c = ctx.client()
    c.post("/api/auth/start", json={"email": email})
    code = re.search(r"\b(\d{6})\b", [m for m in ctx.mailer.sent if m[0] == email][-1][2]).group(1)
    assert c.post("/api/auth/verify", json={"email": email, "code": code}).status_code == 200
    return c


def step(ctx, kinds=worker.STAGE_KINDS + worker.AFTER_PAGES_ORDER, spool=None) -> bool:
    """One job, as one worker of the pools would take it."""
    s = ctx.settings
    return worker.run_once(WORKER, ctx.app.state.store, Master(s.master_key), s.mark_key, kinds=kinds,
                           spool=spool or Path(s.convert_dir), clamd=s.clamd_socket, mailer=ctx.mailer)


def stage(ctx, upload_id) -> str:
    return owner("select stage from upload where id = %s", (upload_id,))[0][0]


def seen_by(client, fid) -> dict | None:
    return next((f for f in client.get(f"/api/rooms/{S['room']}").json()["files"] if f["id"] == fid), None)


def audit(action, fid):
    return [r[0] for r in owner("select detail from audit where action = %s and detail->>'file' = %s order by id", (action, fid))]


def test_setup(ctx):
    jim = S["jim"] = sign_in(ctx, "jim@surge.example")
    S["room"] = jim.post("/api/rooms", json={"name": "Project Birch", "kind": "deal"}).json()["id"]
    r = jim.get(f"/api/rooms/{S['room']}").json()
    S["fin"] = next(f["id"] for f in r["folders"] if f["name"] == "Financials")
    g = jim.post(f"/api/rooms/{S['room']}/groups", json={"name": "Lenders", "days": 30, "requires_terms": False}).json()["id"]
    jim.put(f"/api/folders/{S['fin']}/perms/{g}", json={"level": "view"})
    jim.post(f"/api/groups/{g}/members", json={"email": "jane@northgate.example"})
    jane = S["jane"] = sign_in(ctx, "jane@northgate.example")
    jane.post(f"/api/groups/{g}/accept-terms")


def test_parts_resume_after_a_dropped_connection(ctx):
    jim, jane = S["jim"], S["jane"]
    data = make_pdf(ctx.tmp / "big.pdf", pages=40).read_bytes()
    data += b"\n%" + b"x" * (2 * PART + 100 - len(data) - 2) if len(data) < 2 * PART + 100 else b""
    assert len(data) > 2 * PART
    too_big = jim.post(f"/api/folders/{S['fin']}/uploads", json={"name": "huge.pdf", "bytes": 5 * 1024 * 1024})
    assert too_big.status_code == 413 and "larger than 4 MB" in too_big.json()["detail"]
    assert jim.post(f"/api/folders/{S['fin']}/uploads", json={"name": "x.exe", "bytes": 10}).status_code == 400   # refused before any part
    up = jim.post(f"/api/folders/{S['fin']}/uploads", json={"name": "Model book.pdf", "bytes": len(data), "publish": True}).json()
    S["big"], S["big_up"], S["big_bytes"] = up["id"], up["upload_id"], data
    assert (up["part_size"], up["parts"], up["stage"]) == (PART, 3, "uploading")
    # the row is there at once, greyed for staff; nobody outside sees it
    row = seen_by(jim, up["id"])
    assert row["status"] == "checking" and row["upload"]["stage"] == "uploading"
    assert seen_by(jane, up["id"]) is None
    parts = [data[i:i + PART] for i in range(0, len(data), PART)]
    put = lambda n, b: jim.put(f"/api/uploads/{up['upload_id']}/parts/{n}", content=b)   # noqa: E731
    assert put(0, parts[0]).status_code == 200
    assert put(2, parts[2]).status_code == 200
    # ... the connection drops here. Completing now is refused; the page asks what arrived
    r = jim.post(f"/api/uploads/{up['upload_id']}/complete")
    assert r.status_code == 409 and "Some parts are missing" in r.json()["detail"]
    got = jim.get(f"/api/uploads/{up['upload_id']}").json()
    assert got["received"] == [0, 2] and got["stage"] == "uploading"
    assert put(1, parts[1][:-1]).status_code == 400                          # a short part is refused
    assert put(1, parts[1] + b"x" * PART).status_code in (400, 413)          # and a long one
    assert put(0, parts[0]).status_code == 200                               # sending one again replaces it
    assert put(1, parts[1]).status_code == 200
    assert jane.put(f"/api/uploads/{up['upload_id']}/parts/1", content=parts[1]).status_code == 404   # only the uploader
    r = jim.post(f"/api/uploads/{up['upload_id']}/complete").json()
    assert r["stage"] == "scanning" and r["received"] == []                 # parts are out of the uploader's reach once sent
    assert put(1, parts[1]).status_code == 409                               # complete: no more parts
    assert jim.post(f"/api/uploads/{up['upload_id']}/complete").json()["stage"] == "scanning"   # asking again is harmless
    assert seen_by(jane, up["id"]) is None
    assert audit("file.upload_received", up["id"])[0]["bytes"] == len(data)


def test_stages_run_in_order_and_outside_people_wait_for_ready(ctx):
    jim, jane, uid = S["jim"], S["jane"], S["big_up"]
    seen = [stage(ctx, uid)]
    while step(ctx):
        if (now := stage(ctx, uid)) != seen[-1]:       # (after Ready the version's search reading is an index job of its own)
            seen.append(now)
        assert seen_by(jane, S["big"]) is None or seen[-1] == "ready"       # never before Ready
    assert seen == ["scanning", "checking", "ready"]                          # a PDF has no pages to make
    u = jim.get(f"/api/uploads/{uid}").json()
    assert u["file_status"] == "published" and u["pages"] == 40 and u["version"] == 1
    assert u["report"]["scan"]["status"] == "clean"
    row = seen_by(jane, S["big"])
    assert row is not None and row["my_level"] == "view"
    # staff download the file exactly as it was sent
    assert jim.get(f"/api/files/{S['big']}/download").content == S["big_bytes"]
    assert owner("select count(*) from upload_part where upload_id = %s", (uid,)) == [(0,)]      # parts dropped
    assert not any((Path(ctx.settings.store_dir) / "uploads" / uid).glob("*"))
    gate = audit("file.gate", S["big"])
    assert gate and gate[0]["scan"] == "clean"


def test_office_files_go_through_preparing_pages_and_the_index_hook(ctx):
    jim = S["jim"]
    from test_gate import tracked_docx
    calls = []

    def index(ctx_, up, pdf):
        calls.append((up["name"], pdf.read_bytes()[:5]))
        return {"words": 7}

    worker.register_stage("index", index)
    try:
        r = jim.post(f"/api/folders/{S['fin']}/files", files={"file": ("Memo.docx", tracked_docx(ctx.tmp / "memo.docx").read_bytes(),
                                                                     "application/octet-stream")}).json()
        assert r["status"] == "checking" and r["stage"] == "scanning"         # the request returned before any check
        seen = [stage(ctx, r["upload_id"])]
        while step(ctx):
            if (now := stage(ctx, r["upload_id"])) != seen[-1]:   # (as above: the search reading after Ready)
                seen.append(now)
    finally:
        worker.unregister_stage("index")
    if seen[-1] == "failed":
        pytest.skip("LibreOffice is not installed: the document service cannot make pages here")
    assert seen == ["scanning", "checking", "preparing", "indexing", "ready"]
    assert calls == [("Memo.docx", b"%PDF-")]
    u = jim.get(f"/api/uploads/{r['upload_id']}").json()
    assert "Author" in u["report"]["scrubbed"] and any("tracked change" in f for f in u["report"]["flags"])
    assert owner("select result->'stages'->'index' from upload where id = %s", (r["upload_id"],))[0][0] == {"words": 7}
    S["memo"] = r["id"]
    # staff see what was taken out and what is still in the file on its details; outside people get none of it
    chk = jim.get(f"/api/rooms/{S['room']}").json()["checks"][r["id"]]
    assert "Author" in chk["scrubbed"] and chk["flags"] and chk["scan_now"] == "clean"
    assert "checks" not in S["jane"].get(f"/api/rooms/{S['room']}").json()


def test_a_held_file_is_never_shown_outside_and_staff_see_the_reason(ctx):
    jim, jane = S["jim"], S["jane"]
    up = jim.post(f"/api/folders/{S['fin']}/uploads", json={"name": "Notes.txt", "bytes": len(EICAR) + 6, "publish": True}).json()
    jim.put(f"/api/uploads/{up['upload_id']}/parts/0", content=b"hello " + EICAR)
    jim.post(f"/api/uploads/{up['upload_id']}/complete")
    settle(ctx.app)
    u = jim.get(f"/api/uploads/{up['upload_id']}").json()
    assert (u["stage"], u["reason"]) == ("held", "Virus found (Eicar-Signature)")
    row = seen_by(jim, up["id"])
    assert row["status"] == "blocked" and row["block_reason"] == "Virus found (Eicar-Signature)"
    assert seen_by(jane, up["id"]) is None
    assert jane.post(f"/api/files/{up['id']}/open").status_code in (403, 404)
    # never converted, nothing of it kept
    assert owner("select count(*) from file_version where file_id = %s", (up["id"],)) == [(0,)]
    assert not [p for p in (Path(ctx.settings.store_dir) / "files" / up["id"]).rglob("*") if p.is_file()]
    held = audit("file.gate", up["id"])
    assert held[-1]["decision"] == "held" and held[-1]["reason"] == "Virus found (Eicar-Signature)"
    # Delete still works for staff
    assert jim.delete(f"/api/files/{up['id']}").status_code == 200


def test_a_held_new_version_leaves_the_current_one_in_place(ctx):
    jim, jane = S["jim"], S["jane"]
    bad = done(jim, jim.post(f"/api/files/{S['big']}/versions", files={"file": ("v2.pdf", b"%PDF-1.4\n" + EICAR, "application/pdf")}))
    assert bad["stage"] == "held" and bad["status"] == "published"
    assert seen_by(jane, S["big"])["version"] == 1
    assert audit("file.version_held", S["big"])


def test_scanner_down_fails_closed_for_outside_people_only(ctx):
    jim, jane = S["jim"], S["jane"]
    ctx.clamd.stop()
    try:
        pdf = make_pdf(ctx.tmp / "lease.pdf").read_bytes()
        up = jim.post(f"/api/folders/{S['fin']}/uploads", json={"name": "Lease.pdf", "bytes": len(pdf), "publish": True}).json()
        jim.put(f"/api/uploads/{up['upload_id']}/parts/0", content=pdf)
        jim.post(f"/api/uploads/{up['upload_id']}/complete")
        settle(ctx.app)
        u = jim.get(f"/api/uploads/{up['upload_id']}").json()
        assert u["stage"] == "ready" and u["file_status"] == "published" and u["report"]["scan"]["status"] == "not_scanned"
        S["lease"] = fid = up["id"]
        row = seen_by(jim, fid)
        assert row["scan_hold"] is True and row["status"] == "published"      # staff see it, and why it is held outside
        assert seen_by(jane, fid) is None                                      # outside: not until a scan passes
        assert jane.post(f"/api/files/{fid}/open").status_code in (403, 404)
        assert owner("select scan from file_gate where file_id = %s", (fid,)) == [("not_scanned",)]
        # the one setting: an admin may let unscanned files through
        assert jim.patch("/api/settings", json={"scan_hold": False}).status_code == 200
        assert seen_by(jane, fid) is not None and seen_by(jim, fid)["scan_hold"] is False
        assert jim.patch("/api/settings", json={"scan_hold": True}).status_code == 200
        assert seen_by(jane, fid) is None
        # no rescans are queued while the scanner is still down
        worker.chores(worker.Context(WORKER, ctx.app.state.store, Master(ctx.settings.master_key), ctx.settings.mark_key,
                                     clamd=ctx.settings.clamd_socket))
        assert owner("select count(*) from job where kind = 'scan' and file_id = %s and status = 'queued'", (fid,)) == [(0,)]
    finally:
        ctx.clamd.start()
    worker.chores(worker.Context(WORKER, ctx.app.state.store, Master(ctx.settings.master_key), ctx.settings.mark_key,
                                 clamd=ctx.settings.clamd_socket))
    assert owner("select priority from job where kind = 'scan' and file_id = %s and status = 'queued'", (fid,)) == [(jobs.BACKFILL,)]
    assert step(ctx, kinds=("scan",))
    assert owner("select scan from file_gate where file_id = %s", (fid,)) == [("clean",)]
    assert seen_by(jane, fid) is not None
    assert audit("file.scan_passed", fid)


def test_links_and_compare_wait_for_the_scan_like_everything_else(ctx):
    """Share links (019) and version compare (022) after the merge: a link to a file held for its
    scan shows nothing until the scan passes, and a version the scanner has not passed is never
    compared (024)."""
    jim = S["jim"]
    legal = next(f["id"] for f in jim.get(f"/api/rooms/{S['room']}").json()["folders"] if f["name"] == "Legal")
    v1 = make_pdf(ctx.tmp / "spa1.pdf", pages=2).read_bytes()
    fid = done(jim, jim.post(f"/api/folders/{legal}/files", files={"file": ("SPA.pdf", v1, "application/pdf")}))["id"]
    assert jim.post(f"/api/files/{fid}/publish").status_code == 200
    token = jim.post("/api/links", json={"file_id": fid}).json()["url"].split("#/l/")[1]
    ctx.clamd.stop()
    try:
        v2 = make_pdf(ctx.tmp / "spa2.pdf", pages=3).read_bytes()
        up = done(jim, jim.post(f"/api/files/{fid}/versions", files={"file": ("SPA v2.pdf", v2, "application/pdf")}))
        assert up["stage"] == "ready" and up["version"] == 2
        assert owner("select scan from file_gate where file_id = %s and version = 2", (fid,)) == [("not_scanned",)]
        # someone new comes through the link while the current version waits for its scan: nothing
        owner("delete from link_attempt")
        lee = ctx.client()
        assert lee.post(f"/api/l/{token}/start", json={"email": "lee@harbor.example"}).status_code == 200
        code = re.search(r"\b(\d{6})\b", [m for m in ctx.mailer.sent if m[0] == "lee@harbor.example"][-1][2]).group(1)
        assert lee.post(f"/api/l/{token}/verify", json={"email": "lee@harbor.example", "code": code}).status_code == 200
        for inv in lee.get("/api/me").json()["invitations"]:
            lee.post(f"/api/groups/{inv['group_id']}/accept-terms")
        assert seen_by(lee, fid) is None
        assert lee.post(f"/api/files/{fid}/open").status_code in (403, 404)
        # staff cannot compare a version the scanner has not passed; the list leaves it out
        assert [v["version"] for v in jim.get(f"/api/files/{fid}/compare").json()["versions"]] == [1]
        r = jim.post(f"/api/files/{fid}/compare", json={"old": 1, "new": 2})
        assert r.status_code == 409 and "has not passed the virus scan" in r.json()["detail"]
    finally:
        ctx.clamd.start()
    worker.chores(worker.Context(WORKER, ctx.app.state.store, Master(ctx.settings.master_key), ctx.settings.mark_key,
                                 clamd=ctx.settings.clamd_socket))
    while step(ctx, kinds=("scan",)):
        pass
    assert owner("select scan from file_gate where file_id = %s and version = 2", (fid,)) == [("clean",)]
    row = seen_by(lee, fid)
    assert row is not None and row["version"] == 2                      # the link works once the scan passes
    assert [v["version"] for v in jim.get(f"/api/files/{fid}/compare").json()["versions"]] == [2, 1]
    assert jim.post(f"/api/files/{fid}/compare", json={"old": 1, "new": 2}).status_code == 200


def test_spreadsheets_get_their_sheet_after_the_checks_and_never_when_held(ctx):
    """The sheet view (018) after the merge: the layout is made in Preparing pages, from bytes
    that passed the scan and the checks, and recorded with the version at Ready. A held workbook
    never gets one."""
    jim = S["jim"]
    csv = b"Year,Revenue,EBITDA\n2024,1200000,240000\n2025,1450000,310000\n"
    up = jim.post(f"/api/folders/{S['fin']}/uploads", json={"name": "Model.csv", "bytes": len(csv)}).json()
    jim.put(f"/api/uploads/{up['upload_id']}/parts/0", content=csv)
    jim.post(f"/api/uploads/{up['upload_id']}/complete")
    seen = []
    while step(ctx):
        seen.append(stage(ctx, up["upload_id"]))
        if seen[-1] != "ready":
            assert owner("select count(*) from sheet_layout where file_id = %s", (up["id"],)) == [(0,)]   # nothing before Ready
    assert seen[:2] == ["checking", "preparing"] and seen[-1] == "ready"
    assert owner("select version, sheets from sheet_layout where file_id = %s", (up["id"],)) == [(1, 1)]
    assert not any((Path(ctx.settings.store_dir) / "uploads" / up["upload_id"]).glob("*"))       # the kept layout moved with the version
    # a workbook with EICAR stored inside is held at the scan: no pages, no layout, no tiles
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("xl/readme.txt", EICAR, compress_type=zipfile.ZIP_STORED)
    bad = buf.getvalue()
    up = jim.post(f"/api/folders/{S['fin']}/uploads", json={"name": "Bad.xlsx", "bytes": len(bad)}).json()
    jim.put(f"/api/uploads/{up['upload_id']}/parts/0", content=bad)
    jim.post(f"/api/uploads/{up['upload_id']}/complete")
    settle(ctx.app)
    assert stage(ctx, up["upload_id"]) == "held"
    assert owner("select count(*) from sheet_layout where file_id = %s", (up["id"],)) == [(0,)]
    assert owner("select count(*) from job where payload->>'upload' = %s and kind = 'convert'", (up["upload_id"],)) == [(0,)]


def test_a_failed_stage_says_so_in_one_line_and_staff_can_retry(ctx):
    jim, jane = S["jim"], S["jane"]
    pdf = make_pdf(ctx.tmp / "terms.pdf").read_bytes()
    up = jim.post(f"/api/folders/{S['fin']}/uploads", json={"name": "Terms.pdf", "bytes": len(pdf), "publish": True, "notify": True,
                                                             "notify_note": "Updated terms"}).json()
    jim.put(f"/api/uploads/{up['upload_id']}/parts/0", content=pdf)
    jim.post(f"/api/uploads/{up['upload_id']}/complete")
    dead = ctx.tmp / "dead-spool"
    dead.mkdir(exist_ok=True)
    while step(ctx, spool=dead):                                               # the document service is down
        pass
    u = jim.get(f"/api/uploads/{up['upload_id']}").json()
    assert u["stage"] == "failed" and "document service is not running" in u["reason"] and "\n" not in u["reason"]
    assert seen_by(jane, up["id"]) is None
    assert audit("file.upload_failed", up["id"])
    assert jane.post(f"/api/uploads/{up['upload_id']}/retry").status_code in (403, 404)
    sent = len(ctx.mailer.sent)
    r = jim.post(f"/api/uploads/{up['upload_id']}/retry")
    assert r.status_code == 200 and r.json()["stage"] == "scanning"
    assert jim.post(f"/api/uploads/{up['upload_id']}/retry").status_code == 409            # only a failed one
    settle(ctx.app)
    u = jim.get(f"/api/uploads/{up['upload_id']}").json()
    assert u["stage"] == "ready" and u["file_status"] == "published"
    assert seen_by(jane, up["id"]) is not None
    # people outside were told only now that it is ready
    told = [m for m in ctx.mailer.sent[sent:] if m[0] == "jane@northgate.example"]
    assert len(told) == 1 and "Terms.pdf is ready" in told[0][1] and "Updated terms" in told[0][2]
    assert audit("file.upload_retried", up["id"])


def test_staff_choose_to_publish_and_notify_while_it_is_on_its_way(ctx):
    jim, jane = S["jim"], S["jane"]
    pdf = make_pdf(ctx.tmp / "kpis.pdf").read_bytes()
    up = jim.post(f"/api/folders/{S['fin']}/uploads", json={"name": "KPIs.pdf", "bytes": len(pdf)}).json()
    jim.put(f"/api/uploads/{up['upload_id']}/parts/0", content=pdf)
    jim.post(f"/api/uploads/{up['upload_id']}/complete")
    assert jane.patch(f"/api/uploads/{up['upload_id']}", json={"publish": True}).status_code == 403
    r = jim.patch(f"/api/uploads/{up['upload_id']}", json={"publish": True, "notify": True})
    assert r.status_code == 200 and (r.json()["then_publish"], r.json()["then_notify"]) == (True, True)
    rows = jim.get(f"/api/uploads?ids={up['upload_id']}").json()
    assert rows[0]["then_publish"] and rows[0]["stage"] == "scanning"
    sent = len(ctx.mailer.sent)
    settle(ctx.app)
    assert seen_by(jane, up["id"]) is not None
    assert [m[0] for m in ctx.mailer.sent[sent:]] == ["jane@northgate.example"]
    assert jim.patch(f"/api/uploads/{up['upload_id']}", json={"publish": False}).status_code == 409   # finished: too late


def test_the_uploader_can_stop_an_upload_that_is_still_sending(ctx):
    jim, jane = S["jim"], S["jane"]
    up = jim.post(f"/api/folders/{S['fin']}/uploads", json={"name": "Half.pdf", "bytes": 2 * PART}).json()
    jim.put(f"/api/uploads/{up['upload_id']}/parts/0", content=b"%" * PART)
    assert jane.delete(f"/api/uploads/{up['upload_id']}").status_code == 404
    assert jim.delete(f"/api/uploads/{up['upload_id']}").status_code == 200
    assert seen_by(jim, up["id"]) is None and stage(ctx, up["upload_id"]) == "cancelled"
    assert not (Path(ctx.settings.store_dir) / "uploads" / up["upload_id"]).exists() or not any((Path(ctx.settings.store_dir) / "uploads" / up["upload_id"]).iterdir())
    assert jim.delete(f"/api/uploads/{up['upload_id']}").status_code == 409


def test_urgent_jobs_go_before_backfill(ctx):
    owner("insert into job (kind, payload, priority) values ('index', '{\"probe\": 1}', %s)", (jobs.BACKFILL,))
    owner("insert into job (kind, payload, priority) values ('index', '{\"probe\": 2}', %s)", (jobs.URGENT,))
    with psycopg.connect(WORKER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        first = c.execute("""select payload->>'probe' from job where status = 'queued' and kind = 'index'
                             order by priority, id for update skip locked limit 1""").fetchone()[0]
    assert first == "2"
    owner("delete from job where payload ? 'probe'")


def test_pool_sizes_follow_the_queue_and_the_memory_budget():
    p = jobs.Pool(("ocr",), 0, 4, 900, scale=True)
    assert jobs.target_size(p, demand=0, running=0, used_mb=0, budget_mb=4000) == 0
    assert jobs.target_size(p, demand=10, running=0, used_mb=0, budget_mb=4000) == 4            # up to max
    assert jobs.target_size(p, demand=10, running=0, used_mb=2500, budget_mb=4000) == 1         # the budget allows one
    assert jobs.target_size(p, demand=10, running=2, used_mb=3900, budget_mb=4000) == 2         # never fewer than running
    assert jobs.target_size(p, demand=1, running=3, used_mb=0, budget_mb=4000) == 3             # extra ones leave when idle
    fixed = jobs.Pool(("convert",), 1, 2, 160)
    assert jobs.target_size(fixed, demand=50, running=1, used_mb=0, budget_mb=99999) == 1
    os.environ["VDR_POOLS"] = "marks=2,ocr=0:6,nope=3"
    try:
        pools = jobs.pools_from_env()
        assert (pools["marks"].workers, pools["ocr"].max, "nope" in pools) == (2, 6, False)
    finally:
        del os.environ["VDR_POOLS"]
    os.environ["VDR_RAM_BUDGET"] = "1234"
    try:
        assert jobs.ram_budget() == 1234
    finally:
        del os.environ["VDR_RAM_BUDGET"]


def test_the_supervisor_runs_pools_as_separate_processes(ctx, tmp_path):
    """Two pools, real processes, taking real jobs from the queue, then stopping cleanly."""
    pdf = make_pdf(ctx.tmp / "pool.pdf").read_bytes()
    up = S["jim"].post(f"/api/folders/{S['fin']}/uploads", json={"name": "Pool.pdf", "bytes": len(pdf)}).json()
    S["jim"].put(f"/api/uploads/{up['upload_id']}/parts/0", content=pdf)
    S["jim"].post(f"/api/uploads/{up['upload_id']}/complete")
    env = {"VDR_WORKER_DSN": WORKER, "VDR_STORE_DIR": ctx.settings.store_dir, "VDR_MASTER_KEY": ctx.settings.master_key.hex(),
           "VDR_MARK_KEY": ctx.settings.mark_key.hex(), "VDR_CONVERT_DIR": ctx.settings.convert_dir,
           "VDR_CLAMD_SOCKET": os.environ["VDR_CLAMD_SOCKET"], "VDR_MAIL_LOG": str(tmp_path / "mail.log")}
    old = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    stop = threading.Event()
    t = threading.Thread(target=lambda: _supervise_until(stop), daemon=True)
    try:
        t.start()
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and stage(ctx, up["upload_id"]) != "ready":
            time.sleep(0.3)
        assert stage(ctx, up["upload_id"]) == "ready"
    finally:
        stop.set()
        t.join(30)
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _supervise_until(stop: threading.Event):
    jobs.supervise({k: v for k, v in jobs.POOLS.items() if k in ("scan", "check")}, stop=stop)
