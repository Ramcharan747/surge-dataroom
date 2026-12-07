"""Regression tests for the security review of 23 Nov 2026 (SECURITY-REVIEW-2026-11-23.md in the briefs).
Each test reproduces one finding: it fails on main as of ebb1143 and passes with the fix. Needs the
Collabora service on this machine for the Word file, like test_outside_office.py."""
import os
import re
import uuid
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient

from dataroom import editing
from dataroom.api import create_app
from dataroom.config import Settings
from dataroom import mailer as mailer_mod
from dataroom.mailer import LogMailer, MemoryMailer
from test_editing import _office_up

OWNER, APP = os.environ.get("VDR_OWNER_DSN"), os.environ.get("VDR_APP_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
HDR = {"x-requested-with": "dataroom"}
LOOP = ("127.0.0.1", 50000)                  # the Office service's address as the API sees it
S: dict = {}
db_needed = pytest.mark.skipif(not (OWNER and APP), reason="set VDR_OWNER_DSN and VDR_APP_DSN")


def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


# ------------------------------------------------------------------ no database needed
def test_dev_codes_are_refused_on_a_reachable_server(monkeypatch):
    """Finding C1: VDR_DEV_CODES=1 answers /api/auth/start with the code, so anyone can sign in as anyone."""
    base = {"VDR_APP_DSN": "postgresql://x", "VDR_MASTER_KEY": "00" * 32, "VDR_MARK_KEY": "00" * 32, "VDR_DEV_CODES": "1"}
    for k in ("VDR_COOKIE_SECURE", "VDR_PUBLIC_URL"):
        monkeypatch.delenv(k, raising=False)
    for k, v in base.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(ValueError):
        Settings.from_env()                                   # cookie_secure defaults to on
    monkeypatch.setenv("VDR_COOKIE_SECURE", "0")
    monkeypatch.setenv("VDR_PUBLIC_URL", "https://dataroom.surgepe.com")
    with pytest.raises(ValueError):
        Settings.from_env()
    monkeypatch.delenv("VDR_PUBLIC_URL")
    assert Settings.from_env().dev_codes is True              # a dev server on plain http with no public address


def test_mail_headers_carry_no_line_breaks(tmp_path):
    """Finding M: a name or file name with CR/LF would start a new header (Bcc:) or forge a log entry."""
    evil = "Jane\r\nBcc: attacker@evil.example\n opened Q3.pdf"
    assert "\n" not in mailer_mod.header_safe(evil) and "\r" not in mailer_mod.header_safe(evil)
    m = MemoryMailer()
    m.send("jim@surge.example\r\nBcc: x@evil.example", evil, "body\nkept")
    to, subject, body = m.sent[0]
    assert "\n" not in to + subject and body == "body\nkept"
    log = LogMailer(tmp_path / "mail.log")
    log.send("jim@surge.example", evil, "b")
    lines = (tmp_path / "mail.log").read_text().splitlines()
    assert not any(line.startswith("Bcc:") for line in lines)


def test_outside_editor_cannot_send_export_print_or_copy_past_the_filter():
    """Finding M: the outside editor's message filter was a regex anchored on one exact spelling."""
    for msg in (" downloadas name=x.pdf id=export format=pdf", "uno  .uno:Print", "uno .uno:PrintDefault",
                "uno .uno:ExportDirectToPDF", "UNO .uno:ExportToPDF", "\tsaveas url=x", "uno .uno:SendMailDocAsPDF"):
        assert editing.guest_up(msg) is False, msg
    for msg in ("uno .uno:Bold", "key type=input char=97 key=0", "mouse type=buttondown x=1 y=2 count=1 buttons=1 modifier=0"):
        assert editing.guest_up(msg) is True, msg


def test_office_proxy_paths_cannot_be_walked_to_blocked_endpoints():
    """Finding M: browser/x/../../cool/convert-to passed the block list and was forwarded as written."""
    for p in ("browser/x/../../cool/convert-to/pdf", "browser/x/%2e%2e/%2e%2e/cool/convert-to", "COOL/convert-to/pdf",
              "cool//convert-to", "browser//dist/admin/admin.html", "browser\\..\\cool", "./cool/convert-to", "/cool/convert-to",
              "Browser/abc/admin/x", "hosting/capabilities", "cool/getMetrics"):
        assert editing.unsafe_office_path(p), p
    for p in ("browser/febe91b271/bundle.js", "browser/febe91b271/cool.html",
              "cool/http://127.0.0.1:8800/wopi/guest/0b6f1f3e-2b8f-4c47-9a35-4a3b0a2b1c11?access_token=abc_-x&access_token_ttl=0/ws"):
        assert not editing.unsafe_office_path(p), p


# ------------------------------------------------------------------ against the test database
@pytest.fixture(scope="module")
def ctx(tmp_path_factory):
    if not (OWNER and APP):
        pytest.skip("set VDR_OWNER_DSN and VDR_APP_DSN")
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
    owner("insert into org (id, name, domain) values ('00000000-0000-4000-a000-000000000001', 'Surge Private Equity', 'surge.example')")
    owner("insert into account (email, name, org_id, is_staff) values ('jim@surge.example', 'Jim Bennett', '00000000-0000-4000-a000-000000000001', true)")
    tmp = tmp_path_factory.mktemp("secreview")
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False)
    mailer = MemoryMailer()
    app = create_app(settings, mailer)
    yield SimpleNamespace(app=app, mailer=mailer, client=lambda client=LOOP: TestClient(app, headers=HDR, client=client))
    app.state.db.close()


def sign_in(ctx, email, client=LOOP):
    c = ctx.client(client)
    c.post("/api/auth/start", json={"email": email})
    code = re.search(r"\b(\d{6})\b", ctx.mailer.sent[-1][2]).group(1)
    assert c.post("/api/auth/verify", json={"email": email, "code": code}).status_code == 200
    return c


@db_needed
def test_setup(ctx):
    jim = S["jim"] = sign_in(ctx, "jim@surge.example")
    S["room"] = room = jim.post("/api/rooms", json={"name": "Project Alder", "kind": "deal"}).json()["id"]
    S["fin"] = next(f["id"] for f in jim.get(f"/api/rooms/{room}").json()["folders"] if f["name"] == "Financials")
    S["g"] = g = jim.post(f"/api/rooms/{room}/groups", json={"name": "Northgate", "days": 30, "requires_terms": False}).json()["id"]
    jim.post(f"/api/groups/{g}/members", json={"email": "jane@northgate.example"})
    # jane signs in from outside the server (a browser): the test client's address is not loopback
    S["jane"] = sign_in(ctx, "jane@northgate.example", client=("203.0.113.7", 40000))
    S["jane"].post(f"/api/groups/{g}/accept-terms")
    fid = S["docx"] = jim.post(f"/api/rooms/{room}/documents", json={"folder_id": S["fin"], "name": "Term sheet", "kind": "docx"}).json()["id"]
    if _office_up():
        tok = jim.post(f"/api/files/{fid}/edit/office").json()["access_token"]
        S["words"] = editing.convert(b"Indicative terms: $41.2M enterprise value\n", "txt", "docx")
        w = ctx.client()
        assert w.post(f"/wopi/files/{fid}?access_token={tok}", headers={"X-WOPI-Override": "LOCK", "X-WOPI-Lock": "l"}).status_code == 200
        assert w.post(f"/wopi/files/{fid}/contents?access_token={tok}", content=S["words"], headers={"X-WOPI-Lock": "l"}).status_code == 200
        assert jim.post(f"/api/files/{fid}/edit/commit", json={"note": "Terms"}).json()["version"] == 2
    assert jim.post(f"/api/files/{fid}/publish").status_code == 200
    assert jim.put(f"/api/folders/{S['fin']}/perms/{g}", json={"level": "edit"}).status_code == 200


@db_needed
@pytest.mark.skipif(not _office_up(), reason="the Collabora service is not running here")
def test_an_outside_editors_token_does_not_fetch_the_raw_file_from_a_browser(ctx):
    """Finding H1: the outside editor is handed a WOPI token; /wopi/ answered anyone holding it with the
    unmarked original (and took any bytes as their draft), bypassing DisableExport, print and copy."""
    jane = S["jane"]
    v = jane.post(f"/api/files/{S['docx']}/open").json()
    g = jane.post(f"/api/sessions/{v['session_id']}/office").json()
    S["guest"] = g
    tid, tok = g["id"], g["access_token"]
    browser = ctx.client(("203.0.113.7", 40000))
    assert browser.get(f"/wopi/guest/{tid}/contents?access_token={tok}").status_code == 404
    assert browser.post(f"/wopi/guest/{tid}/contents?access_token={tok}", content=b"PK junk").status_code == 404
    assert browser.get(f"/wopi/guest/{tid}?access_token={tok}").status_code == 404
    # through a web proxy on this machine: loopback address, but the proxy's header says where it came from
    proxied = ctx.client(LOOP)
    assert proxied.get(f"/wopi/guest/{tid}/contents?access_token={tok}", headers={"X-Forwarded-For": "203.0.113.7"}).status_code == 404
    # the Office service itself still works
    assert ctx.client(LOOP).get(f"/wopi/guest/{tid}/contents?access_token={tok}").status_code == 200


@db_needed
@pytest.mark.skipif(not _office_up(), reason="the Collabora service is not running here")
def test_an_office_token_stops_when_the_person_is_put_on_a_branch(ctx):
    """Finding M2: office_token_check did not re-check the person's line, so main's original kept coming
    for the token's 8 hours after staff put the editor on a redacted branch."""
    g = S["guest"]
    w = ctx.client(LOOP)
    assert w.get(f"/wopi/guest/{g['id']}/contents?access_token={g['access_token']}").status_code == 200
    jim_id = owner("select id from account where email = 'jim@surge.example'")[0][0]
    jane_id = owner("select id from account where email = 'jane@northgate.example'")[0][0]
    b = owner("insert into branch (file_id, name, created_by) values (%s, 'Sponsors', %s) returning id", (S["docx"], jim_id))[0][0]
    owner("insert into branch_audience (file_id, branch_id, account_id, added_by) values (%s, %s, %s, %s)", (S["docx"], b, jane_id, jim_id))
    try:
        assert owner("select lined from file where id = %s", (S["docx"],))[0][0] is True
        assert w.get(f"/wopi/guest/{g['id']}/contents?access_token={g['access_token']}").status_code == 401
    finally:
        owner("delete from branch_audience where file_id = %s", (S["docx"],))
        owner("delete from branch where id = %s", (b,))


@db_needed
def test_trace_is_refused_before_the_picture_is_opened(ctx):
    """Finding M: a bidder's upload to /api/files/{id}/trace was decoded by PIL in the API before any check."""
    r = S["jane"].post(f"/api/files/{uuid.uuid4()}/trace", files={"image": ("x.png", b"not an image at all", "image/png")})
    assert r.status_code == 403, r.text


@db_needed
def test_sharing_with_a_new_address_never_joins_a_group_by_its_name(ctx):
    """Finding H2: sharing one file with mallory@northgate.io put her in the group "Northgate" of
    northgate.example (its name matched her domain's first label), with all that group can see."""
    jim = S["jim"]
    r = jim.post(f"/api/files/{S['docx']}/share/email", json={"email": "mallory@northgate.io", "level": "view"})
    assert r.status_code == 200, r.text
    groups = owner("""select g.name from membership m join account a on a.id = m.account_id join room_group g on g.id = m.group_id
                      where a.email = 'mallory@northgate.io'""")
    assert groups and all(n != "Northgate" for (n,) in groups), groups
    # a second person of jane's own firm still joins jane's group
    assert jim.post(f"/api/files/{S['docx']}/share/email", json={"email": "john@northgate.example", "level": "view"}).status_code == 200
    assert owner("""select g.id from membership m join account a on a.id = m.account_id join room_group g on g.id = m.group_id
                    where a.email = 'john@northgate.example'""")[0][0] == uuid.UUID(S["g"])


@db_needed
def test_people_on_personal_addresses_are_not_one_firm(ctx):
    """Finding H3: every gmail.com person shared one firm (org by domain), so one LP read another's firm
    threads and request lists."""
    jim = S["jim"]
    g1 = jim.post(f"/api/rooms/{S['room']}/groups", json={"name": "LP one", "days": 30, "requires_terms": False}).json()["id"]
    g2 = jim.post(f"/api/rooms/{S['room']}/groups", json={"name": "LP two", "days": 30, "requires_terms": False}).json()["id"]
    jim.post(f"/api/groups/{g1}/members", json={"email": "ann.lp@gmail.com"})
    jim.post(f"/api/groups/{g2}/members", json={"email": "bob.lp@gmail.com"})
    orgs = owner("select email, org_id from account where email in ('ann.lp@gmail.com', 'bob.lp@gmail.com')")
    assert len({o for _, o in orgs}) == 2, orgs
    owner("update room set qa_enabled = true where id = %s", (S["room"],))
    owner("update room_group set can_ask = true where id in (%s, %s)", (g1, g2))
    ann, bob = sign_in(ctx, "ann.lp@gmail.com"), sign_in(ctx, "bob.lp@gmail.com")
    for c, g in ((ann, g1), (bob, g2)):
        c.post(f"/api/groups/{g}/accept-terms")
    r = ann.post(f"/api/rooms/{S['room']}/threads", json={"body": "What is my capital account balance?"})
    assert r.status_code in (200, 201), r.text
    assert "capital account" in ann.get(f"/api/rooms/{S['room']}/threads").text
    assert "capital account" not in bob.get(f"/api/rooms/{S['room']}/threads").text


@db_needed
def test_someone_removed_from_the_room_does_not_get_back_in_through_a_link(ctx):
    """Finding M: link_refusal refused 'paused' members but not 'removed' ones."""
    jim = S["jim"]
    pete = sign_in_new(ctx, jim, "pete@northgate.example")
    mid = owner("""select m.id from membership m join account a on a.id = m.account_id where a.email = 'pete@northgate.example'""")[0][0]
    assert jim.patch(f"/api/memberships/{mid}", json={"status": "removed"}).status_code == 200
    link = jim.post("/api/links", json={"folder_id": S["fin"], "audience": "domain", "domain": "northgate.example", "level": "view"}).json()
    token = link["url"].split("#/l/")[1]
    assert pete.post(f"/api/l/{token}/claim").status_code == 404


def sign_in_new(ctx, jim, email):
    jim.post(f"/api/groups/{S['g']}/members", json={"email": email})
    c = sign_in(ctx, email)
    c.post(f"/api/groups/{S['g']}/accept-terms")
    return c


@db_needed
def test_oversized_bodies_are_refused_before_they_are_read(ctx):
    """Finding L: a 30 MB JSON body was read and matched against the email pattern (no body limit anywhere)."""
    from dataroom.api import MAX_JSON
    c = ctx.client(("203.0.113.9", 40000))
    big = b'{"email":"' + b"a" * (MAX_JSON + 10) + b'"}'
    assert c.post("/api/auth/start", content=big, headers={"content-type": "application/json"}).status_code == 413
    assert c.post("/api/auth/start", json={"email": "nobody@example.org"}).status_code == 200
