"""Holds, end to end through the API and the worker (docs/SCANNER.md, items 1, 5, 7, 8): what the sender and
staff see of a held file, an admin's release (a reason, logged), a rescan after the rules change holding a
stored file, and the alert when the virus signatures are old. Tests run in order and build on each other."""
import os
import re
import time
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest

pytest.importorskip("trustmark")
pytest.importorskip("yara", reason="the second engine needs yara-python (backend/requirements-scan.txt)")
pytest.importorskip("oletools", reason="the macro engine needs oletools (backend/requirements-scan.txt)")
from fastapi.testclient import TestClient  # noqa: E402

from dataroom import jobs, worker  # noqa: E402
from dataroom.api import create_app  # noqa: E402
from dataroom.config import Settings  # noqa: E402
from dataroom.crypto import Master  # noqa: E402
from dataroom.mailer import MemoryMailer  # noqa: E402
from fake_clamd import EICAR  # noqa: E402
from test_pipeline import make_pdf  # noqa: E402
from uploads import settle  # noqa: E402

import hostile as H  # noqa: E402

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
    owner("""insert into account (email, name, org_id, is_staff, role) values
             ('jim@surge.example', 'Jim Bennett', '00000000-0000-4000-a000-000000000001', true, 'admin'),
             ('mo@surge.example', 'Mo Member', '00000000-0000-4000-a000-000000000001', true, 'member')""")
    tmp = tmp_path_factory.mktemp("scanner")
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False,
                        convert_dir=str(services["spool"]), part_size=PART, max_upload=8 * 1024 * 1024)
    mailer = MemoryMailer()
    app = create_app(settings, mailer)
    yield SimpleNamespace(app=app, mailer=mailer, tmp=tmp, settings=settings, clamd=services["clamd"], spool=services["spool"],
                          client=lambda: TestClient(app, headers=HDR))
    app.state.db.close()
    services["clamd"].sig_date = None


def sign_in(ctx, email):
    c = ctx.client()
    c.post("/api/auth/start", json={"email": email})
    code = re.search(r"\b(\d{6})\b", [m for m in ctx.mailer.sent if m[0] == email][-1][2]).group(1)
    assert c.post("/api/auth/verify", json={"email": email, "code": code}).status_code == 200
    return c


def wctx(ctx):
    s = ctx.settings
    return worker.Context(WORKER, ctx.app.state.store, Master(s.master_key), s.mark_key, spool=ctx.spool, clamd=s.clamd_socket,
                          mailer=ctx.mailer)


def send(client, folder, path: Path, name: str, mime: str | None = None) -> dict:
    data = path.read_bytes()
    up = client.post(f"/api/folders/{folder}/uploads", json={"name": name, "bytes": len(data), "mime": mime}).json()
    for n in range(up["parts"]):
        client.put(f"/api/uploads/{up['upload_id']}/parts/{n}", content=data[n * PART:(n + 1) * PART])
    client.post(f"/api/uploads/{up['upload_id']}/complete")
    return up


def audit(action, fid):
    return [r[0] for r in owner("select detail from audit where action = %s and detail->>'file' = %s order by id", (action, fid))]


def mine(client, fid):
    return next((f for f in client.get(f"/api/rooms/{S['room']}").json()["files"] if f["id"] == fid), None)


def test_setup(ctx):
    jim = S["jim"] = sign_in(ctx, "jim@surge.example")
    S["mo"] = sign_in(ctx, "mo@surge.example")
    S["room"] = jim.post("/api/rooms", json={"name": "Project Cedar", "kind": "deal"}).json()["id"]
    r = jim.get(f"/api/rooms/{S['room']}").json()
    S["fin"] = next(f["id"] for f in r["folders"] if f["name"] == "Financials")
    g = jim.post(f"/api/rooms/{S['room']}/groups", json={"name": "Seller", "days": 30, "requires_terms": False}).json()["id"]
    assert jim.put(f"/api/folders/{S['fin']}/perms/{g}", json={"level": "upload"}).status_code == 200
    jim.post(f"/api/groups/{g}/members", json={"email": "cfo@willow.example"})
    cfo = S["cfo"] = sign_in(ctx, "cfo@willow.example")
    for inv in cfo.get("/api/me").json()["invitations"]:
        cfo.post(f"/api/groups/{inv['group_id']}/accept-terms")
    assert ctx.client().get("/api/scanner").status_code in (401, 403, 404)
    st = jim.get("/api/scanner").json()
    assert st["rules"] and st["yara"].startswith("YARA 4.5.4") and st["settings"]["sig_max_age_hours"] == 48


def test_a_threat_is_held_quietly_and_kept_for_release(ctx):
    jim, cfo = S["jim"], S["cfo"]
    up = send(cfo, S["fin"], H.docm(ctx.tmp / "a.docm"), "Board memo.docm")
    settle(ctx.app)
    S["docm"], S["docm_up"] = up["id"], up["upload_id"]
    # the sender sees only that it is being checked: no reason, no engine
    u = cfo.get(f"/api/uploads/{up['upload_id']}").json()
    assert (u["stage"], u["reason"], u["file_status"], u["block_reason"]) == ("checking", None, "checking", None) and "hold" not in u
    row = mine(cfo, up["id"])
    assert row is None or (row["status"] == "checking" and row["block_reason"] is None and row["upload"]["reason"] is None)
    assert [x["stage"] for x in cfo.get(f"/api/uploads?ids={up['upload_id']}").json()] == ["checking"]
    # staff see the reason, the engine and that an admin can release it
    u = jim.get(f"/api/uploads/{up['upload_id']}").json()
    assert u["stage"] == "held" and u["hold"]["code"] == "macro" and u["hold"]["releasable"] is True
    row = mine(jim, up["id"])
    assert row["status"] == "blocked" and row["hold"]["engine_name"] and "macro" in row["block_reason"]
    g = audit("file.gate", up["id"])[-1]
    assert g["decision"] == "held" and g["code"] == "macro" and g["releasable"] is True and g["engine"]
    # the bytes are kept, encrypted, as the upload's parts; nothing converted is
    assert owner("select count(*) from upload_part where upload_id = %s", (up["upload_id"],))[0][0] >= 1
    assert owner("select count(*) from file_version where file_id = %s", (up["id"],)) == [(0,)]


def test_only_an_admin_releases_with_a_reason_and_every_other_check_still_runs(ctx):
    jim, mo, cfo = S["jim"], S["mo"], S["cfo"]
    fid = S["docm"]
    assert mo.post(f"/api/files/{fid}/release", json={"reason": "Looks fine to me"}).status_code == 403
    assert cfo.post(f"/api/files/{fid}/release", json={"reason": "Looks fine to me"}).status_code in (403, 404)
    assert jim.post(f"/api/files/{fid}/release", json={"reason": "ok"}).status_code == 422
    r = jim.post(f"/api/files/{fid}/release", json={"reason": "Seller's own macro, confirmed by phone with the CFO"})
    assert r.status_code == 200 and r.json()["stage"] == "checking"
    rel = audit("file.released", fid)
    assert rel and rel[-1]["reason"].startswith("Seller's own macro") and rel[-1]["code"] == "macro"
    settle(ctx.app)
    u = jim.get(f"/api/uploads/{S['docm_up']}").json()
    assert u["stage"] == "ready" and any("Macros (VBA)" in s for s in u["report"]["scrubbed"])
    assert owner("select waived from file_gate where file_id = %s", (fid,)) == [([],)]
    assert owner("select (result->'waive') from upload where id = %s", (S["docm_up"],))[0][0] == ["macro"]
    # releasing again is refused
    assert jim.post(f"/api/files/{fid}/release", json={"reason": "again please"}).status_code == 409


def test_what_cannot_be_released(ctx):
    jim, cfo = S["jim"], S["cfo"]
    bad = ctx.tmp / "v.txt"
    bad.write_bytes(b"notes " + EICAR)
    up = send(cfo, S["fin"], bad, "notes.txt")
    settle(ctx.app)
    assert jim.get(f"/api/uploads/{up['upload_id']}").json()["hold"]["releasable"] is False
    assert jim.post(f"/api/files/{up['id']}/release", json={"reason": "I am sure it is fine"}).status_code == 409
    assert owner("select count(*) from upload_part where upload_id = %s", (up["upload_id"],)) == [(0,)]


def test_what_the_sender_can_fix_is_told(ctx):
    cfo = S["cfo"]
    up = send(cfo, S["fin"], H.renamed_exe(ctx.tmp / "x.pdf"), "invoice.pdf")
    settle(ctx.app)
    u = cfo.get(f"/api/uploads/{up['upload_id']}").json()
    assert u["stage"] == "held" and u["reason"] and "hold" not in u
    # the type the browser declared must agree with the content
    pdf = make_pdf(ctx.tmp / "ok.pdf")
    up = send(cfo, S["fin"], pdf, "Lease.pdf", mime="image/png")
    settle(ctx.app)
    u = cfo.get(f"/api/uploads/{up['upload_id']}").json()
    assert u["stage"] == "held" and "image/png" in u["reason"]
    up = send(cfo, S["fin"], pdf, "Lease 2.pdf", mime="application/pdf")
    settle(ctx.app)
    assert cfo.get(f"/api/uploads/{up['upload_id']}").json()["stage"] == "ready"


def test_password_protected_files_follow_the_setting(ctx):
    jim, cfo = S["jim"], S["cfo"]
    up = send(cfo, S["fin"], H.encrypted_pdf(ctx.tmp / "e.pdf"), "Locked.pdf")
    settle(ctx.app)
    assert cfo.get(f"/api/uploads/{up['upload_id']}").json()["stage"] == "checking"          # default: hold quietly
    assert jim.get(f"/api/uploads/{up['upload_id']}").json()["hold"]["code"] == "encrypted"
    assert jim.patch("/api/settings", json={"encrypted_policy": "maybe"}).status_code == 400
    assert S["mo"].patch("/api/settings", json={"encrypted_policy": "refuse"}).status_code == 403
    assert jim.patch("/api/settings", json={"encrypted_policy": "refuse"}).status_code == 200
    up = send(cfo, S["fin"], H.encrypted_docx(ctx.tmp / "e.docx", ctx.tmp), "Locked.docx")
    settle(ctx.app)
    u = cfo.get(f"/api/uploads/{up['upload_id']}").json()
    assert u["stage"] == "held" and "assword" in u["reason"]                                 # refused, with the reason
    assert jim.patch("/api/settings", json={"encrypted_policy": "hold"}).status_code == 200


def test_a_rule_update_rescans_stored_files_and_a_new_find_holds_them(ctx):
    jim = S["jim"]
    pdf = make_pdf(ctx.tmp / "rent.pdf")
    up = send(jim, S["fin"], pdf, "Rent roll.pdf")
    settle(ctx.app)
    fid = S["rent"] = up["id"]
    gate = owner("select scan, sig_version, rules_version, rescanned_at is not null, jsonb_array_length(engines) from file_gate where file_id = %s", (fid,))[0]
    assert gate[0] == "clean" and gate[1] == 27820 and gate[2] and gate[3] and gate[4] >= 4
    # nothing is due while the versions match
    worker.chores(wctx(ctx))
    assert owner("select count(*) from job where file_id = %s and kind = 'scan' and status = 'queued'", (fid,)) == [(0,)]
    # the stored original now holds what a newer rule set finds (stands in for a rule added after the upload)
    k, aad = owner("select storage_key, aad from file_original where file_id = %s", (fid,))[0]
    shell = H.webshell_txt(ctx.tmp / "shell.txt")
    wrapped = worker.put_encrypted(wctx(ctx), shell, k, aad)
    # originals are frozen (038); only here, on the test database, the trigger is stepped around to plant one
    owner("alter table file_original disable trigger file_original_frozen")
    try:
        owner("update file_original set wrapped_key = %s where file_id = %s", (wrapped, fid))
    finally:
        owner("alter table file_original enable trigger file_original_frozen")
    owner("update file_gate set rules_version = '2000.01.01-0', rescanned_at = null where file_id = %s", (fid,))
    before = len(ctx.mailer.sent)
    worker.chores(wctx(ctx))
    assert owner("select priority, payload->>'rescan' from job where file_id = %s and kind = 'scan' and status = 'queued'", (fid,)) \
        == [(jobs.BACKFILL, "update")]
    settle(ctx.app, kinds=("scan",))
    f = owner("select status, hold->>'code', hold->>'engine', (hold->>'rescan')::boolean, hold->>'prev_status' from file where id = %s", (fid,))[0]
    assert f == ("blocked", "yara", "yara", True, "unpublished")
    assert audit("file.blocked", fid)[-1]["rescan"] is True
    assert any(m[0] == "jim@surge.example" and "held by a later scan" in m[1] for m in ctx.mailer.sent[before:])
    assert not any(m[0] == "mo@surge.example" for m in ctx.mailer.sent[before:])       # admins only
    assert mine(jim, fid)["hold"]["rescan"] is True


def test_releasing_a_rescan_hold_puts_the_file_back_and_the_finding_stays_waived(ctx):
    jim = S["jim"]
    fid = S["rent"]
    assert jim.post(f"/api/files/{fid}/release", json={"reason": "Our own test text, not code"}).status_code == 200
    assert owner("select status, hold from file where id = %s", (fid,)) == [("unpublished", None)]
    assert owner("select waived from file_gate where file_id = %s", (fid,))[0][0] == ["yara:PHP_Webshell"]
    owner("update file_gate set rules_version = '2000.01.01-0', rescanned_at = null where file_id = %s", (fid,))
    worker.chores(wctx(ctx))
    settle(ctx.app, kinds=("scan",))
    assert owner("select status from file where id = %s", (fid,)) == [("unpublished",)]


def test_old_signatures_alert_admins_once_and_new_files_wait_unscanned(ctx):
    jim = S["jim"]
    ctx.clamd.sig_date = time.time() - 60 * 3600
    try:
        before = len(ctx.mailer.sent)
        worker.chores(wctx(ctx))
        worker.chores(wctx(ctx))
        got = [m for m in ctx.mailer.sent[before:] if "signatures" in m[1]]
        assert [m[0] for m in got] == ["jim@surge.example"]                  # once, admins only
        st = jim.get("/api/scanner").json()["signatures"]
        assert st["stale"] is True and st["age_hours"] == 60 and st["limit_hours"] == 48
        assert owner("select count(*) from audit where action = 'scanner.signatures_old'")[0][0] == 1
        up = send(jim, S["fin"], make_pdf(ctx.tmp / "late.pdf"), "Late.pdf")
        settle(ctx.app)
        rep = jim.get(f"/api/uploads/{up['upload_id']}").json()["report"]
        assert rep["scan"]["status"] == "not_scanned"
        # an admin can allow older signatures
        assert jim.patch("/api/settings", json={"sig_max_age_hours": 72}).status_code == 200
        worker.chores(wctx(ctx))
        assert jim.get("/api/scanner").json()["signatures"]["stale"] is False
        assert jim.patch("/api/settings", json={"sig_max_age_hours": 0}).status_code == 400
        assert jim.patch("/api/settings", json={"sig_max_age_hours": 48}).status_code == 200
    finally:
        ctx.clamd.sig_date = None


def test_held_parts_are_dropped_once_the_file_is_deleted(ctx):
    jim = S["jim"]
    up = send(S["cfo"], S["fin"], H.exe_in_docx(ctx.tmp / "x.docx"), "Appendix.docx")
    settle(ctx.app)
    assert owner("select count(*) from upload_part where upload_id = %s", (up["upload_id"],))[0][0] >= 1
    assert jim.delete(f"/api/files/{up['id']}").status_code == 200
    worker.chores(wctx(ctx))
    assert owner("select count(*) from upload_part where upload_id = %s", (up["upload_id"],)) == [(0,)]
