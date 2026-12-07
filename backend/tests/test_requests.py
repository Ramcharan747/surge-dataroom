"""Due-diligence request lists (db/migrations/026_requests.sql, dataroom/requests_api.py).

Two bidders (Northgate, two people; Harbor Ridge, one) each have their own list in one room. Every
access rule is checked through the API, as people use it, and again at the database connected as the
API's own role, so a hand-made request could not get round it. Tests run in order and build on each other.
"""
import io
import os
import re
import shutil
import zipfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient

from dataroom import reqimport, settings_api, xlsxout
from dataroom.api import create_app
from dataroom.config import Settings
from dataroom.mailer import MemoryMailer

OWNER, APP = os.environ.get("VDR_OWNER_DSN"), os.environ.get("VDR_APP_DSN")
pytestmark = pytest.mark.skipif(not (OWNER and APP), reason="set VDR_OWNER_DSN and VDR_APP_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
HDR = {"x-requested-with": "dataroom"}
SURGE = "00000000-0000-4000-a000-000000000001"
DENIED = psycopg.errors.InsufficientPrivilege
# The EICAR test string, put together at run time so this source file is not itself flagged
# by mail and file-sharing virus scanners (the bytes are the same 68 as the published file).
EICAR = rb"X5O!P%@AP[4\PZX54(P^)7CC)7}$" + b"EICAR" + rb"-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
S = {}


def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


def one(sql, args=()):
    return owner(sql, args)[0][0]


def acc(email):
    return str(one("select id from account where email = %s", (email,)))


@contextmanager
def as_user(email):
    """A connection exactly like the API's, acting as one person."""
    with psycopg.connect(APP) as c:
        c.execute("set search_path = vdr, public")
        c.execute("select set_config('vdr.account_id', %s, false)", (acc(email),))
        c.commit()
        yield c


def refused(c, sql, args=()):
    with pytest.raises(DENIED):
        c.execute(sql, args)
    c.rollback()


@pytest.fixture(scope="module")
def ctx(tmp_path_factory):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
    owner("insert into org (id, name, domain) values (%s, 'Surge Private Equity', 'surge.example')", (SURGE,))
    owner("""insert into account (email, name, org_id, is_staff, role) values
             ('jim@surge.example', 'Jim Bennett', %(s)s, true, 'admin'), ('mo@surge.example', 'Mo Patel', %(s)s, true, 'member'),
             ('rita@surge.example', 'Rita Reader', %(s)s, true, 'read_only'), ('sam@surge.example', 'Sam Scoped', %(s)s, true, 'member')""", {"s": SURGE})
    owner("update account set all_rooms = false where email = 'sam@surge.example'")
    tmp = tmp_path_factory.mktemp("requests")
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False, config_ttl=0)
    mailer = MemoryMailer()
    app = create_app(settings, mailer)
    yield SimpleNamespace(app=app, mailer=mailer, settings=settings, tmp=tmp, client=lambda: TestClient(app, headers=HDR))
    app.state.db.close()


def sign_in(ctx, email):
    c = ctx.client()
    c.post("/api/auth/start", json={"email": email})
    code = re.search(r"\b(\d{6})\b", [m for m in ctx.mailer.sent if m[0] == email][-1][2]).group(1)
    assert c.post("/api/auth/verify", json={"email": email, "code": code}).status_code == 200
    return c


def says(r, status, text=""):
    assert r.status_code == status, (r.status_code, r.text)
    if text:
        assert text in r.json()["detail"], r.json()["detail"]


def mails_to(ctx, since):
    return [(to, subject, body) for to, subject, body in ctx.mailer.sent[since:]]


def lst(client, room=None):
    r = client.get(f"/api/rooms/{room or S['room']}/request-list")
    assert r.status_code == 200, r.text
    return r.json()


def by_title(client):
    return {q["title"]: q for q in lst(client)["requests"]}


def add(client, title, org, **kw):
    r = client.post(f"/api/rooms/{S['room']}/request-list", json={"title": title, "org_id": org, **kw})
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------------ setup
def test_setup_room_bidders_and_files(ctx):
    jim = S["jim"] = sign_in(ctx, "jim@surge.example")
    S["room"] = jim.post("/api/rooms", json={"name": "Project Willow", "kind": "deal"}).json()["id"]
    S["other_room"] = jim.post("/api/rooms", json={"name": "Project Harbor", "kind": "deal"}).json()["id"]
    r = jim.get(f"/api/rooms/{S['room']}").json()
    S["f"] = {f["name"]: f["id"] for f in r["folders"]}
    for g in ("Northgate", "Harbor Ridge"):
        S[g] = jim.post(f"/api/rooms/{S['room']}/groups", json={"name": g, "days": 30}).json()["id"]
        jim.put(f"/api/folders/{S['f']['Financials']}/perms/{S[g]}", json={"level": "view"})
    people = [("jane@northgate.example", "Northgate", "Jane Okafor"), ("nick@northgate.example", "Northgate", "Nick Hale"),
              ("priya@harborridge.example", "Harbor Ridge", "Priya Raman")]
    for email, g, name in people:
        assert jim.post(f"/api/groups/{S[g]}/members", json={"email": email, "name": name}).status_code == 200
    for email, _, _ in people:
        k = email.split("@")[0]
        S[k] = sign_in(ctx, email)
        for inv in S[k].get("/api/me").json()["invitations"]:
            S[k].post(f"/api/groups/{inv['group_id']}/accept-terms")
    S["northgate"] = str(one("select org_id from account where email = 'jane@northgate.example'"))
    S["harbor"] = str(one("select org_id from account where email = 'priya@harborridge.example'"))
    for k in ("mo", "rita", "sam"):
        S[k] = sign_in(ctx, f"{k}@surge.example")
    # files: one both bidders can open, one in a folder nobody outside has, a draft, and one held for its virus scan
    jim_id = acc("jim@surge.example")
    def file(name, folder, status):
        return str(one("""insert into file (room_id, folder_id, name, kind, status, pages, uploaded_by, published_at)
                          values (%s, %s, %s, 'pdf', %s, 3, %s, case when %s = 'published' then now() end) returning id""",
                       (S["room"], S["f"][folder], name, status, jim_id, status)))
    S["QoE"] = file("QoE report.pdf", "Financials", "published")
    S["Contracts"] = file("Customer contracts.pdf", "Legal", "published")
    S["Draft"] = file("Draft model.pdf", "Financials", "unpublished")
    S["Scan"] = file("Signed lease.pdf", "Financials", "published")
    owner("""insert into file_version (file_id, version, storage_key, wrapped_key, aad, pages, bytes, created_by)
             values (%s, 1, 'k', '\\x00', 'k', 3, 10, %s)""", (S["Scan"], jim_id))      # its gate row starts "not scanned": held
    assert one("select file_scan_held(%s)", (S["Scan"],)) is True
    names = {f["name"] for f in S["jane"].get(f"/api/rooms/{S['room']}").json()["files"]}
    assert names == {"QoE report.pdf"}


# ------------------------------------------------------------------ the permission
def test_manage_requests_is_in_the_catalogue_and_roles_get_it_on_deploy(ctx):
    every = one("select grantable_perms()")
    assert every.index("requests.manage") == every.index("questions.answer") + 1
    roles = dict(owner("select id, perms from staff_role where builtin"))
    assert roles["admin"] == every and roles["deal_lead"] == every and roles["member"] == every
    assert "requests.manage" not in roles["read_only"]
    assert settings_api.PERMS == every                       # the Roles API offers exactly what the database allows (share.edit too)
    assert "requests.manage" in S["mo"].get(f"/api/rooms/{S['room']}").json()["can"]
    r = S["jim"].post("/api/roles", json={"name": "Request desk", "perms": ["requests.manage", "share.edit"]})
    assert r.status_code == 200, r.text


# ------------------------------------------------------------------ lists, numbers, sections
def test_staff_add_requests_numbered_by_section_per_bidder(ctx):
    jim = S["jim"]
    mo = acc("mo@surge.example")
    a = add(jim, "Audited accounts FY2023 to FY2025", S["northgate"], section="Financial", priority="high", mandatory=True,
            due_on="2026-11-01", owner_id=mo, detail="With notes")
    b = add(jim, "Monthly management accounts", S["northgate"], section="financial")      # same section, any case
    c = add(jim, "Customer contracts over $100k", S["northgate"], section="Legal")
    d = add(jim, "Audited accounts, last three years", S["harbor"], section="Financial")
    e = add(jim, "Org chart", S["northgate"])                                            # no section: General
    assert (a["number"], b["number"], c["number"], d["number"], e["number"]) == ("1.1", "1.2", "2.1", "1.1", "3.1")
    S["q"] = {"audit": a["id"], "mgmt": b["id"], "contracts": c["id"], "h_audit": d["id"], "org": e["id"]}
    got = by_title(jim)
    assert got["Org chart"]["section"] == "General"
    assert got["Audited accounts FY2023 to FY2025"]["owner"] == "Mo Patel" and got["Audited accounts FY2023 to FY2025"]["mandatory"] is True
    # the owner was told; nobody else
    assert any(m[0] == "mo@surge.example" and "1.1" in m[1] for m in ctx.mailer.sent)
    says(jim.post(f"/api/rooms/{S['room']}/request-list", json={"title": "x"}), 400, "Pick the bidder")
    says(jim.post(f"/api/rooms/{S['room']}/request-list", json={"title": "x", "org_id": SURGE}), 400, "nobody in this room")
    says(jim.post(f"/api/rooms/{S['room']}/request-list", json={"title": "x", "org_id": S["northgate"], "owner_id": acc("rita@surge.example")}),
         400, "cannot manage requests")


def test_numbers_are_never_reused(ctx):
    jim = S["jim"]
    tmp = add(jim, "Temporary", S["northgate"], section="Financial")
    assert tmp["number"] == "1.3"
    assert jim.delete(f"/api/dd-requests/{tmp['id']}").status_code == 200
    assert add(jim, "Bank statements", S["northgate"], section="Financial")["number"] == "1.4"
    # moving to another section gives the next number there; the old one is retired
    moved = add(jim, "Leases", S["northgate"], section="Financial")
    assert moved["number"] == "1.5"
    assert jim.patch(f"/api/dd-requests/{moved['id']}", json={"section": "Legal"}).json()["changed"]
    assert by_title(jim)["Leases"]["number"] == "2.2"
    assert add(jim, "Insurance policies", S["northgate"], section="Financial")["number"] == "1.6"
    log = owner("select detail from audit where action = 'request.changed' and detail->>'request' = %s", (moved["id"],))[0][0]
    assert log["changes"]["number"] == ["1.5", "2.2"] and log["changes"]["section"] == ["Financial", "Legal"]


# ------------------------------------------------------------------ who sees what
def test_a_bidder_sees_only_its_own_list(ctx):
    jane, priya = S["jane"], S["priya"]
    mine = lst(jane)
    assert {q["org"] for q in mine["requests"]} == {"Northgate"}
    assert all(q["owner"] is None and q["owner_id"] is None and q["same_as"] is None for q in mine["requests"])
    assert "firms" not in mine and "team" not in mine and mine["can_add"] is False
    assert {q["title"] for q in lst(priya)["requests"]} == {"Audited accounts, last three years"}
    assert {s["name"] for s in lst(priya)["sections"]} == {"Financial"}          # Northgate's sections are not hers
    says(priya.get(f"/api/dd-requests/{S['q']['audit']}"), 404)
    says(priya.post(f"/api/dd-requests/{S['q']['audit']}/comments", json={"body": "hello"}), 404)
    # at the database, as the API's own role
    with as_user("priya@harborridge.example") as c:
        assert c.execute("select count(*) from dd_request where org_id = %s", (S["northgate"],)).fetchone()[0] == 0
        assert c.execute("select count(*) from dd_section where org_id = %s", (S["northgate"],)).fetchone()[0] == 0
        assert c.execute("select count(*) from dd_request").fetchone()[0] == 1
        assert c.execute("update dd_request set status = 'completed' where id = %s returning id", (S["q"]["h_audit"],)).fetchone() is None
        c.rollback()
        assert c.execute("delete from dd_request returning id").fetchall() == []
        c.rollback()
    # someone outside the room, and staff not on it, see nothing
    says(S["sam"].get(f"/api/rooms/{S['room']}/request-list"), 404)
    with as_user("sam@surge.example") as c:
        assert c.execute("select count(*) from dd_request").fetchone()[0] == 0


def test_linked_files_never_grant_access(ctx):
    jim = S["jim"]
    r = jim.post(f"/api/dd-requests/{S['q']['audit']}/files", json={"file_ids": [S["QoE"], S["Contracts"], S["Draft"], S["Scan"]]})
    assert r.json()["linked"] == 4
    staff_view = {f["name"]: f for f in by_title(jim)["Audited accounts FY2023 to FY2025"]["files"]}
    assert staff_view["QoE report.pdf"]["reach"] == 2                  # both Northgate people can open it
    assert staff_view["Customer contracts.pdf"]["reach"] == 0          # "not shared with Northgate yet"
    assert staff_view["Draft model.pdf"]["reach"] == 0 and staff_view["Signed lease.pdf"]["reach"] == 0
    jane_view = by_title(S["jane"])["Audited accounts FY2023 to FY2025"]["files"]
    assert [f["name"] for f in jane_view] == ["QoE report.pdf"]
    assert set(jane_view[0]) == {"id", "name", "kind", "pages"}        # no folder, no reach, no status
    with as_user("jane@northgate.example") as c:
        assert c.execute("select count(*) from dd_request_file").fetchone()[0] == 1
        for f in ("Contracts", "Draft", "Scan"):
            assert c.execute("select can_view_file(%s)", (S[f],)).fetchone()[0] is False
        refused(c, "insert into dd_request_file (request_id, file_id, linked_by) values (%s, %s, me())", (S["q"]["audit"], S["Contracts"]))
    assert S["jane"].post(f"/api/files/{S['Contracts']}/open").status_code in (403, 404)
    # a file from another room cannot be linked, and an unknown one is not found
    folder = jim.get(f"/api/rooms/{S['other_room']}").json()["folders"][0]["id"]
    elsewhere = str(one("""insert into file (room_id, folder_id, name, kind, status, uploaded_by) values (%s, %s, 'Other.pdf', 'pdf', 'published', %s)
                           returning id""", (S["other_room"], folder, acc("jim@surge.example"))))
    says(jim.post(f"/api/dd-requests/{S['q']['audit']}/files", json={"file_ids": [elsewhere]}), 400, "not in this room")
    says(jim.post(f"/api/dd-requests/{S['q']['audit']}/files", json={"file_ids": ["00000000-0000-4000-a000-0000000000ff"]}), 404)


def test_internal_notes_never_reach_the_bidder(ctx):
    jim, jane = S["jim"], S["jane"]
    assert jim.post(f"/api/dd-requests/{S['q']['audit']}/comments", json={"body": "Waiting on the auditors' letter", "internal": True}).status_code == 200
    assert jim.post(f"/api/dd-requests/{S['q']['audit']}/comments", json={"body": "FY2025 follows next week"}).status_code == 200
    assert jane.post(f"/api/dd-requests/{S['q']['audit']}/comments", json={"body": "Please include the management letter"}).status_code == 200
    says(jane.post(f"/api/dd-requests/{S['q']['audit']}/comments", json={"body": "secret", "internal": True}), 403)
    seen = [m["body"] for m in jane.get(f"/api/dd-requests/{S['q']['audit']}").json()["thread"]]
    assert seen == ["FY2025 follows next week", "Please include the management letter"]
    staff = jim.get(f"/api/dd-requests/{S['q']['audit']}").json()
    assert [m["body"] for m in staff["thread"]][0] == "Waiting on the auditors' letter"
    assert (staff["thread"][2]["author"], staff["thread"][2]["org"], staff["thread"][2]["staff"]) == ("Jane Okafor", "Northgate", False)
    assert by_title(jim)["Audited accounts FY2023 to FY2025"]["unread"] is True       # Jane wrote after Jim last looked
    jim.post(f"/api/dd-requests/{S['q']['audit']}/read")
    assert by_title(jim)["Audited accounts FY2023 to FY2025"]["unread"] is False
    with as_user("jane@northgate.example") as c:
        assert c.execute("select count(*) from dd_request_comment where internal").fetchone()[0] == 0
        refused(c, "insert into dd_request_comment (request_id, author_id, body, internal) values (%s, me(), 'x', true)", (S["q"]["audit"],))
        refused(c, "insert into dd_request_comment (request_id, author_id, body) values (%s, me(), 'x')", (S["q"]["h_audit"],))


# ------------------------------------------------------------------ the workflow
def test_submitting_emails_the_bidders_people_only(ctx):
    jim = S["jim"]
    n = len(ctx.mailer.sent)
    r = jim.post(f"/api/dd-requests/{S['q']['audit']}/files", json={"file_ids": [S["QoE"]], "submit": True})
    assert r.status_code == 200 and r.json()["emails"] == 2
    sent = mails_to(ctx, n)
    assert sorted(m[0] for m in sent) == ["jane@northgate.example", "nick@northgate.example"]
    assert all("1.1" in m[1] and "QoE" not in m[2] for m in sent)            # names the request, never a file
    q = by_title(jim)["Audited accounts FY2023 to FY2025"]
    assert q["status"] == "submitted" and q["submitted_at"]
    # several at once: one email per person, not one per request
    n = len(ctx.mailer.sent)
    r = jim.patch(f"/api/rooms/{S['room']}/request-list", json={"ids": [S["q"]["mgmt"], S["q"]["contracts"]], "status": "submitted"})
    assert r.json()["changed"] == 2
    sent = mails_to(ctx, n)
    assert sorted(m[0] for m in sent) == ["jane@northgate.example", "nick@northgate.example"] and "2 of your requests" in sent[0][1]
    # notify off sends nothing
    n = len(ctx.mailer.sent)
    jim.patch(f"/api/dd-requests/{S['q']['org']}", json={"status": "submitted", "notify": False})
    assert mails_to(ctx, n) == []


def test_the_bidder_accepts_or_reopens_a_submitted_request(ctx):
    jane, nick, priya = S["jane"], S["nick"], S["priya"]
    assert jane.post(f"/api/dd-requests/{S['q']['audit']}/respond", json={"accept": True}).json()["status"] == "completed"
    q = by_title(S["jim"])["Audited accounts FY2023 to FY2025"]
    assert q["status"] == "completed" and q["completed_at"]
    says(jane.post(f"/api/dd-requests/{S['q']['audit']}/respond", json={"accept": False, "note": "x"}), 400, "Only a submitted request")
    says(nick.post(f"/api/dd-requests/{S['q']['mgmt']}/respond", json={"accept": False}), 400, "Say what is still missing")
    S["jim"].patch(f"/api/dd-requests/{S['q']['mgmt']}", json={"owner_id": acc("mo@surge.example")})
    n = len(ctx.mailer.sent)
    assert nick.post(f"/api/dd-requests/{S['q']['mgmt']}/respond", json={"accept": False, "note": "March is missing"}).json()["status"] == "open"
    q = by_title(S["jim"])["Monthly management accounts"]
    assert q["status"] == "open" and q["reopened"] == 1
    assert [m[0] for m in mails_to(ctx, n)] == ["mo@surge.example"] and "March is missing" in mails_to(ctx, n)[0][2]
    assert S["jim"].get(f"/api/dd-requests/{S['q']['mgmt']}").json()["thread"][-1]["body"] == "March is missing"
    says(priya.post(f"/api/dd-requests/{S['q']['contracts']}/respond", json={"accept": True}), 404)
    says(S["jim"].post(f"/api/dd-requests/{S['q']['contracts']}/respond", json={"accept": True}), 403)
    with as_user("priya@harborridge.example") as c:
        refused(c, "select dd_request_respond(%s, true, null)", (S["q"]["contracts"],))
    with as_user("jane@northgate.example") as c:                  # the only door; a direct update changes nothing
        assert c.execute("update dd_request set status = 'completed' where id = %s returning id", (S["q"]["contracts"],)).fetchone() is None
    acts = [a[0] for a in owner("select action from audit where room_id = %s and action in ('request.accepted', 'request.reopened') order by id", (S["room"],))]
    assert acts == ["request.accepted", "request.reopened"]


def test_not_applicable_needs_a_reason(ctx):
    jim = S["jim"]
    says(jim.patch(f"/api/dd-requests/{S['q']['org']}", json={"status": "na"}), 400, "Say why")
    assert jim.patch(f"/api/dd-requests/{S['q']['org']}", json={"status": "na", "na_reason": "No org chart exists; see 3.1 notes"}).status_code == 200
    q = by_title(S["jane"])["Org chart"]
    assert q["status"] == "na" and q["na_reason"].startswith("No org chart")
    jim.patch(f"/api/dd-requests/{S['q']['org']}", json={"status": "open"})
    q = by_title(jim)["Org chart"]
    assert q["na_reason"] is None and q["reopened"] == 1
    with pytest.raises(psycopg.errors.CheckViolation):
        owner("update dd_request set status = 'na', na_reason = ' ' where id = %s", (S["q"]["org"],))


def test_read_only_staff_see_but_change_nothing(ctx):
    rita = S["rita"]
    assert len(lst(rita)["requests"]) >= 5 and lst(rita)["can_manage"] is False
    says(rita.post(f"/api/rooms/{S['room']}/request-list", json={"title": "x", "org_id": S["northgate"]}), 403, "Your role cannot manage requests")
    says(rita.patch(f"/api/dd-requests/{S['q']['org']}", json={"status": "completed"}), 403, "Your role cannot manage requests")
    says(rita.post(f"/api/dd-requests/{S['q']['org']}/comments", json={"body": "x"}), 403)
    says(rita.post(f"/api/dd-requests/{S['q']['org']}/files", json={"file_ids": [S["QoE"]]}), 403)
    says(rita.delete(f"/api/dd-requests/{S['q']['org']}"), 403)
    says(rita.patch(f"/api/rooms/{S['room']}", json={"outside_requests": True}), 403)
    with as_user("rita@surge.example") as c:
        assert c.execute("update dd_request set status = 'completed' returning id").fetchall() == []
        c.rollback()
        refused(c, "insert into dd_request_comment (request_id, author_id, body) values (%s, me(), 'x')", (S["q"]["org"],))
        refused(c, "select dd_section_for(%s, %s, 'New')", (S["room"], S["northgate"]))
        assert c.execute("update room set outside_requests = true where id = %s returning id", (S["room"],)).fetchall() == []


def test_outside_people_add_only_when_the_room_allows(ctx):
    jane, jim = S["jane"], S["jim"]
    says(jane.post(f"/api/rooms/{S['room']}/request-list", json={"title": "Pension schemes"}), 403, "not turned on")
    with as_user("jane@northgate.example") as c:
        refused(c, "select dd_section_for(%s, %s, 'HR')", (S["room"], S["northgate"]))
    assert jim.patch(f"/api/rooms/{S['room']}", json={"outside_requests": True}).status_code == 200
    assert {"outside_requests": True}.items() <= owner("select detail from audit where action = 'room.changed' order by id desc limit 1")[0][0].items()
    r = jane.post(f"/api/rooms/{S['room']}/request-list",
                  json={"title": "Pension schemes", "section": "HR", "priority": "high", "org_id": S["harbor"], "owner_id": acc("mo@surge.example")})
    assert r.status_code == 200, r.text
    q = by_title(jim)["Pension schemes"]
    assert (q["org"], q["status"], q["owner"], q["source"], q["priority"], q["number"]) == ("Northgate", "open", None, "outside", "high", "4.1")
    assert "Pension schemes" not in by_title(S["priya"])
    assert by_title(S["nick"])["Pension schemes"]["created_by_name"] == "Northgate"
    assert by_title(jane)["Pension schemes"]["created_by_name"] == "You"
    with as_user("jane@northgate.example") as c:              # even by hand: her own firm, Open, no owner
        sec = c.execute("select dd_section_for(%s, %s, 'HR')", (S["room"], S["northgate"])).fetchone()[0]
        c.execute("""insert into dd_request (room_id, org_id, section_id, item_no, title, status, owner_id, created_by)
                     values (%s, %s, %s, 0, 'Bonus plans', 'completed', %s, me())""", (S["room"], S["northgate"], sec, acc("mo@surge.example")))
        c.commit()
        assert c.execute("select status, owner_id, source from dd_request where title = 'Bonus plans'").fetchone() == ("open", None, "outside")
        harbor_sec = one("select id from dd_section where org_id = %s and no = 1", (S["harbor"],))
        refused(c, "insert into dd_request (room_id, org_id, section_id, item_no, title, created_by) values (%s, %s, %s, 0, 'x', me())",
                (S["room"], S["harbor"], harbor_sec))
        refused(c, "select dd_section_for(%s, %s, 'HR')", (S["room"], S["harbor"]))
    jim.patch(f"/api/rooms/{S['room']}", json={"outside_requests": False})


def test_same_as_links_requests_across_bidders_for_staff_only(ctx):
    jim = S["jim"]
    says(jim.post(f"/api/dd-requests/{S['q']['audit']}/same-as", json={"other_id": S["q"]["mgmt"]}), 400, "different bidders")
    assert jim.post(f"/api/dd-requests/{S['q']['audit']}/same-as", json={"other_id": S["q"]["h_audit"]}).status_code == 200
    got = by_title(jim)
    assert [t["org"] for t in got["Audited accounts FY2023 to FY2025"]["same_as"]] == ["Harborridge"]
    assert [t["number"] for t in got["Audited accounts, last three years"]["same_as"]] == ["1.1"]
    assert by_title(S["priya"])["Audited accounts, last three years"]["same_as"] is None
    with as_user("priya@harborridge.example") as c:
        assert c.execute("select count(*) from dd_request_twin").fetchone()[0] == 0
    assert jim.delete(f"/api/dd-requests/{S['q']['h_audit']}/same-as").status_code == 200
    assert owner("select count(*) from dd_request_twin")[0][0] == 0           # a group of one is no group
    jim.post(f"/api/dd-requests/{S['q']['audit']}/same-as", json={"other_id": S["q"]["h_audit"]})


def test_similar_earlier_requests(ctx):
    got = S["jim"].get(f"/api/rooms/{S['room']}/request-list/similar", params={"q": "Audited accounts"}).json()["similar"]
    titles = {s["title"]: s for s in got}
    assert {"Audited accounts, last three years", "Audited accounts FY2023 to FY2025"} <= set(titles) and "Org chart" not in titles
    assert [f["name"] for f in titles["Audited accounts FY2023 to FY2025"]["files"]] == ["Customer contracts.pdf", "Draft model.pdf", "QoE report.pdf", "Signed lease.pdf"]
    says(S["jane"].get(f"/api/rooms/{S['room']}/request-list/similar", params={"q": "Audited accounts"}), 403)


def test_bulk_owner_and_due_date(ctx):
    jim, mo = S["jim"], acc("mo@surge.example")
    n = len(ctx.mailer.sent)
    ids = [S["q"]["contracts"], S["q"]["org"]]
    r = jim.patch(f"/api/rooms/{S['room']}/request-list", json={"ids": ids, "owner_id": mo, "due_on": "2026-12-01"})
    assert r.json()["changed"] == 2
    assert [m[0] for m in mails_to(ctx, n)] == ["mo@surge.example"]            # one email for both
    assert {by_title(jim)[t]["due_on"] for t in ("Customer contracts over $100k", "Org chart")} == {"2026-12-01"}
    says(jim.patch(f"/api/rooms/{S['room']}/request-list", json={"ids": [S["q"]["contracts"]]}), 400, "Nothing to change")
    other = add(jim, "Not here", S["northgate"])
    r = jim.patch(f"/api/rooms/{S['other_room']}/request-list", json={"ids": [other["id"]], "priority": "low"})
    says(r, 404)


# ------------------------------------------------------------------ import and export
def _csv(rows):
    return ("\r\n".join(",".join(f'"{c}"' for c in r) for r in rows)).encode()


@pytest.mark.skipif(not shutil.which("soffice"), reason="LibreOffice is not installed")
def test_import_reads_a_list_in_the_document_service(ctx):
    jim = S["jim"]
    data = _csv([["Our DRL", "", "", "", "", ""], ["", "", "", "", "", ""],
                 ["Ref", "Category", "Request", "Description", "Priority", "Due date"],
                 ["A.1", "Financial", "Trial balance FY2025", "Monthly", "High", "2026-12-15"],
                 ["A.2", "Financial", "Debt schedule", "", "", ""],
                 ["B.1", "Commercial", "Top 20 customers by revenue", "", "Low", ""]])
    r = jim.post(f"/api/rooms/{S['room']}/request-list/import", files={"file": ("drl.csv", data, "text/csv")})
    assert r.status_code == 200, r.text
    got = r.json()
    g = got["guess"]
    assert g["header"] == 2 and g["map"] == {"ref": 0, "section": 1, "title": 2, "detail": 3, "priority": 4, "due_on": 5}
    assert got["sheets"][0]["rows"][3][2] == "Trial balance FY2025"
    # an .xlsx (our own template, read back by LibreOffice)
    tpl = jim.get("/api/request-list/template")
    assert tpl.status_code == 200 and tpl.headers["content-type"].startswith("application/vnd.openxmlformats")
    r = jim.post(f"/api/rooms/{S['room']}/request-list/import", files={"file": ("template.xlsx", tpl.content, "application/octet-stream")})
    assert r.status_code == 200, r.text
    g = r.json()["guess"]
    assert g["map"] == {"ref": 0, "section": 1, "subsection": 2, "title": 3, "detail": 4, "priority": 5, "mandatory": 6, "due_on": 7}
    assert r.json()["sheets"][g["sheet"]]["rows"][1][7] == "2027-01-15"
    # outside people and read-only staff cannot import
    says(S["jane"].post(f"/api/rooms/{S['room']}/request-list/import", files={"file": ("drl.csv", data, "text/csv")}), 403)
    says(S["rita"].post(f"/api/rooms/{S['room']}/request-list/import", files={"file": ("drl.csv", data, "text/csv")}), 403, "manage requests")
    says(jim.post(f"/api/rooms/{S['room']}/request-list/import", files={"file": ("drl.pdf", b"%PDF-1.4", "application/pdf")}), 400, "Import an Excel")


def test_an_infected_list_is_held_and_never_opened(ctx, services):
    jim = S["jim"]
    before = services["clamd"].scans
    r = jim.post(f"/api/rooms/{S['room']}/request-list/import", files={"file": ("drl.csv", EICAR + b"\r\nx,y", "text/csv")})
    says(r, 400, "Not imported: Virus found")
    assert services["clamd"].scans == before + 1
    assert owner("select count(*) from audit where action = 'request.import_held'")[0][0] == 1
    # the scanner down: nothing is opened (fails closed)
    old = ctx.settings.clamd_socket
    ctx.settings.clamd_socket = str(ctx.tmp / "no-clamd.ctl")
    try:
        says(jim.post(f"/api/rooms/{S['room']}/request-list/import", files={"file": ("drl.csv", _csv([["Request"], ["x"]]), "text/csv")}),
             503, "virus scan is not answering")
    finally:
        ctx.settings.clamd_socket = old


def test_import_rows_number_in_order_and_are_logged(ctx):
    jim = S["jim"]
    rows = [{"ref": "A.1", "section": "Financial", "title": "Trial balance FY2025", "priority": "high", "due_on": "2026-12-15", "mandatory": True},
            {"ref": "A.2", "section": "Financial", "title": "Debt schedule"},
            {"ref": "B.1", "section": "Commercial", "subsection": "Customers", "title": "Top 20 customers by revenue", "priority": "low"}]
    r = jim.post(f"/api/rooms/{S['room']}/request-list/import/rows", json={"org_id": S["harbor"], "name": "drl.csv", "rows": rows})
    assert r.json() == {"ok": True, "added": 3, "sections": 2}
    got = {q["title"]: q for q in lst(S["priya"])["requests"]}
    assert (got["Trial balance FY2025"]["number"], got["Debt schedule"]["number"], got["Top 20 customers by revenue"]["number"]) == ("1.2", "1.3", "2.1")
    assert got["Trial balance FY2025"]["ref"] == "A.1" and got["Top 20 customers by revenue"]["subsection"] == "Customers"
    assert all(q["source"] == "import" for q in got.values() if q["title"] != "Audited accounts, last three years")
    log = owner("select detail from audit where action = 'request.imported'")[0][0]
    assert (log["count"], log["sections"], log["org_name"]) == (3, 2, "Harborridge")
    says(S["mo"].post(f"/api/rooms/{S['room']}/request-list/import/rows", json={"org_id": S["harbor"], "rows": [{"title": "x", "priority": "urgent"}]}),
         400, "Priority")
    says(S["priya"].post(f"/api/rooms/{S['room']}/request-list/import/rows", json={"org_id": S["harbor"], "rows": [{"title": "x"}]}), 403)


def _sheets(data):
    z = zipfile.ZipFile(io.BytesIO(data))
    names = re.findall(r'<sheet name="([^"]+)"', z.read("xl/workbook.xml").decode())
    return names, [z.read(f"xl/worksheets/sheet{i}.xml").decode() for i in range(1, len(names) + 1)]


def test_export_one_sheet_per_bidder_and_only_what_each_may_see(ctx):
    r = S["jim"].get(f"/api/rooms/{S['room']}/request-list/export")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    names, sheets = _sheets(r.content)
    assert names == ["Harborridge", "Northgate"]
    assert "Customer contracts.pdf" in sheets[1] and "Mo Patel" in sheets[1] and "Completed" in sheets[1] and "Owner" in sheets[1]
    r = S["jane"].get(f"/api/rooms/{S['room']}/request-list/export")
    names, sheets = _sheets(r.content)
    assert names == ["Northgate"]
    assert "QoE report.pdf" in sheets[0] and "Customer contracts.pdf" not in sheets[0] and "Mo Patel" not in sheets[0]
    assert "Owner" not in sheets[0] and "Harbor" not in sheets[0] and "Waiting on the auditors" not in sheets[0]
    # a cell that looks like a formula stays text
    data = xlsxout.workbook("x", ["a"], [["=HYPERLINK(\"http://x\")"]], [10])
    assert 't="inlineStr"' in zipfile.ZipFile(io.BytesIO(data)).read("xl/worksheets/sheet1.xml").decode()
    assert owner("select count(*) from audit where action = 'request.exported'")[0][0] == 2


def test_every_change_is_in_the_room_activity(ctx):
    acts = {a[0] for a in owner("select action from audit where room_id = %s and action like 'request.%%'", (S["room"],))}
    assert {"request.added", "request.changed", "request.removed", "request.file_linked", "request.commented", "request.submitted_sent",
            "request.accepted", "request.reopened", "request.same_as", "request.same_as_removed", "request.imported", "request.exported",
            "request.import_held"} <= acts
    unlink = S["jim"].delete(f"/api/dd-requests/{S['q']['audit']}/files/{S['Draft']}")
    assert unlink.status_code == 200
    assert owner("select detail->>'name' from audit where action = 'request.file_unlinked'")[0][0] == "Draft model.pdf"
    hist = S["jim"].get(f"/api/dd-requests/{S['q']['audit']}").json()["history"]
    assert {h["action"] for h in hist} >= {"request.added", "request.file_linked", "request.accepted"}
    assert "history" not in S["jane"].get(f"/api/dd-requests/{S['q']['audit']}").json()
    # the activity log is staff-only, as before
    says(S["jane"].get(f"/api/rooms/{S['room']}/activity"), 403)


def test_reqimport_guess_without_a_header_and_with_section_rows():
    sheets = reqimport.load(b'{"v":1,"sheets":[{"name":"S","rows":[["Copy of the articles of association"],["Shareholder register"]]}]}')
    assert reqimport.guess(sheets) == {"sheet": 0, "header": None, "map": {"title": 0}}
    sheets = reqimport.load(b'{"v":1,"sheets":[{"name":"Hidden","hidden":true,"rows":[["Request"],["a"]]},'
                            b'{"name":"DRL","rows":[["No.","Description"],["1","Articles"],["2","Register"]]}]}')
    g = reqimport.guess(sheets)
    assert g["sheet"] == 1 and g["map"] == {"ref": 0, "title": 1}             # "Description" alone is the request
    with pytest.raises(reqimport.Unreadable):
        reqimport.load(b"not json")
    bad = reqimport.load(b'{"sheets":[{"name":5,"rows":[[1,"x",null],"no"]}]}')
    assert bad == [{"name": "Sheet", "hidden": False, "truncated": False, "rows": [["", "x", ""]]}]
