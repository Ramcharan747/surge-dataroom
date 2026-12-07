"""Settings, staff roles and room rules (db/migrations/007_settings.sql, dataroom/settings_api.py).

The rules that matter are proved twice: through the API as people would use it, and at the
database itself connected as the API's own role, so an API bug could not undo them.
Tests run in order and build on each other."""
import os
import re
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient

from dataroom.api import create_app
from dataroom.config import Settings
from dataroom.mailer import MemoryMailer

OWNER, APP = os.environ.get("VDR_OWNER_DSN"), os.environ.get("VDR_APP_DSN")
pytestmark = pytest.mark.skipif(not (OWNER and APP), reason="set VDR_OWNER_DSN and VDR_APP_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
HDR = {"x-requested-with": "dataroom"}
SURGE = "00000000-0000-4000-a000-000000000001"
S = {}


def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


def acc(email):
    return str(owner("select id from account where email = %s", (email,))[0][0])


@contextmanager
def as_user(email):
    """A connection exactly like the API's, acting as one person."""
    with psycopg.connect(APP) as c:
        c.execute("set search_path = vdr, public")
        c.execute("select set_config('vdr.account_id', %s, false)", (acc(email),))
        c.commit()                                     # so a rollback after a refused statement keeps who is asking
        yield c


@pytest.fixture(scope="module")
def ctx(tmp_path_factory):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        before = [m for m in MIGRATIONS if m.name < "007"]
        for m in before:
            c.execute(m.read_text())
        # staff and an outside person who existed before roles did
        c.execute("set search_path = vdr, public")
        c.execute("insert into org (id, name, domain) values (%s, 'Surge Private Equity', 'surge.example')", (SURGE,))
        c.execute("insert into account (email, name, org_id, is_staff) values ('rita@surge.example', 'Rita Admin', %s, true)", (SURGE,))
        c.execute("insert into org (name, domain) values ('Northgate', 'northgate.example')")
        c.execute("""insert into account (email, name, org_id) values
                     ('jane@northgate.example', 'Jane Okafor', (select id from org where domain = 'northgate.example')),
                     ('marcus@northgate.example', 'Marcus Lee', (select id from org where domain = 'northgate.example'))""")
        for m in MIGRATIONS[len(before):]:
            c.execute(m.read_text())
    tmp = tmp_path_factory.mktemp("settings")
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False, config_ttl=0)
    mailer = MemoryMailer()
    app = create_app(settings, mailer)
    x = SimpleNamespace(app=app, mailer=mailer, client=lambda: TestClient(app, headers=HDR))
    yield x
    app.state.db.close()


def sign_in(ctx, email):
    c = ctx.client()
    n = len(ctx.mailer.sent)
    assert c.post("/api/auth/start", json={"email": email}).json() == {"sent": True}
    assert len(ctx.mailer.sent) == n + 1, f"no code was sent to {email}"
    assert c.post("/api/auth/verify", json={"email": email, "code": re.search(r"\b(\d{6})\b", ctx.mailer.sent[-1][2]).group(1)}).status_code == 200
    return c


# ---------------------------------------------------------------- the Surge team
def test_staff_from_before_roles_became_admins(ctx):
    assert owner("select role from account where email = 'rita@surge.example'") == [("admin",)]
    assert owner("select role from account where email = 'jane@northgate.example'") == [(None,)]
    rita = S["rita"] = sign_in(ctx, "rita@surge.example")
    me = rita.get("/api/me").json()
    assert me["account"]["role"] == "admin" and me["config"]["idle_minutes"] == 15 and me["config"]["session_hours"] == 12


def test_admin_adds_staff_and_every_change_is_logged(ctx):
    rita = S["rita"]
    assert rita.post("/api/team", json={"email": "mo@surge.example", "name": "Mo Member", "role": "member"}).status_code == 200
    assert rita.post("/api/team", json={"email": "ana@surge.example", "name": "Ana Second", "role": "admin"}).status_code == 200
    r = rita.post("/api/team", json={"email": "mo@surge.example", "name": "Again", "role": "member"})
    assert r.status_code == 400 and "already on the Surge team" in r.json()["detail"]
    r = rita.post("/api/team", json={"email": "jane@northgate.example", "name": "Jane", "role": "member"})
    assert r.status_code == 400 and "outside person" in r.json()["detail"]        # an outside account never turns into staff
    assert rita.post("/api/team", json={"email": "nope", "name": "X", "role": "member"}).status_code == 400
    assert rita.post("/api/team", json={"email": "x@surge.example", "name": "X", "role": "owner"}).status_code == 400
    team = {p["email"]: p for p in rita.get("/api/team").json()["people"]}
    assert (team["mo@surge.example"]["role"], team["ana@surge.example"]["role"]) == ("member", "admin")
    assert team["rita@surge.example"]["last_signin_at"] is not None and team["mo@surge.example"]["last_signin_at"] is None
    S["mo"] = sign_in(ctx, "mo@surge.example")
    assert S["mo"].get("/api/rooms").status_code == 200                             # a Member runs rooms
    log = [a for (a,) in owner("select action from audit where action like 'staff.%%' order by id")]
    assert log == ["staff.added", "staff.added"]


def test_a_member_cannot_add_staff_or_change_the_team(ctx):
    mo = S["mo"]
    assert mo.get("/api/team").json()["can_edit"] is False                          # Members can see the team
    assert mo.post("/api/team", json={"email": "evil@surge.example", "name": "Evil", "role": "admin"}).status_code == 403
    assert mo.patch(f"/api/team/{acc('mo@surge.example')}", json={"role": "admin"}).status_code == 403
    assert mo.patch(f"/api/team/{acc('rita@surge.example')}", json={"status": "disabled"}).status_code == 403
    # and at the database, as the API's own role: no way round the functions
    with as_user("mo@surge.example") as c:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("select staff_add('evil@surge.example', 'Evil', 'admin')")
        c.rollback()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):    # row-level security refuses a staff row
            c.execute("insert into account (email, name, org_id, is_staff, role) values ('evil@surge.example', 'Evil', %s, true, 'admin')", (SURGE,))
        c.rollback()
        assert c.execute("update account set role = 'admin' where email = 'mo@surge.example'").rowcount == 0
        assert c.execute("update account set status = 'disabled' where email = 'rita@surge.example'").rowcount == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):    # nor can an outside person be turned into staff
            c.execute("update account set is_staff = true where email = 'jane@northgate.example'")
        c.rollback()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("select staff_set_role(%s, 'admin')", (acc("mo@surge.example"),))
        c.rollback()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("insert into session (token_hash, account_id, expires_at) values ('x', %s, now() + interval '1 day')", (acc("mo@surge.example"),))
        c.rollback()
    assert owner("select role, status from account where email in ('mo@surge.example', 'rita@surge.example') order by email") == [("member", "active"), ("admin", "active")]
    assert owner("select count(*) from account where email = 'evil@surge.example'") == [(0,)]


def test_even_an_admin_changes_staff_only_through_the_logged_functions(ctx):
    with as_user("rita@surge.example") as c:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("insert into account (email, name, org_id, is_staff) values ('quiet@surge.example', 'Quiet', %s, true)", (SURGE,))
        c.rollback()
        assert c.execute("update account set role = 'member' where email = 'ana@surge.example'").rowcount == 0
        # outside people can still be added by any staff member, which is how invitations work
        c.execute("insert into account (email, name, org_id) values ('new@northgate.example', 'New', (select id from org where domain = 'northgate.example'))")
        assert c.execute("select role from account where email = 'new@northgate.example'").fetchone() == (None,)
        c.rollback()


def test_admins_cannot_lock_themselves_out(ctx):
    rita = S["rita"]
    me = acc("rita@surge.example")
    r = rita.patch(f"/api/team/{me}", json={"status": "disabled"})
    assert r.status_code == 400 and "your own account" in r.json()["detail"]
    r = rita.patch(f"/api/team/{me}", json={"role": "member"})
    assert r.status_code == 400 and "your own role" in r.json()["detail"]


def test_role_changes_take_effect_at_once(ctx):
    rita, mo = S["rita"], S["mo"]
    assert rita.patch(f"/api/team/{acc('mo@surge.example')}", json={"role": "admin"}).status_code == 200
    assert mo.get("/api/team").json()["can_edit"] is True
    assert rita.patch(f"/api/team/{acc('mo@surge.example')}", json={"role": "member"}).status_code == 200
    assert mo.get("/api/team").json()["can_edit"] is False
    assert mo.patch("/api/settings", json={"idle_minutes": 30}).status_code == 403


def test_disabling_someone_ends_their_sessions_at_once(ctx):
    rita, mo = S["rita"], S["mo"]
    mo2 = sign_in(ctx, "mo@surge.example")                                   # signed in on a second device too
    assert rita.patch(f"/api/team/{acc('mo@surge.example')}", json={"status": "disabled"}).status_code == 200
    assert mo.get("/api/me").status_code == 401 and mo2.get("/api/rooms").status_code == 401
    n = len(ctx.mailer.sent)
    assert ctx.client().post("/api/auth/start", json={"email": "mo@surge.example"}).json() == {"sent": True}
    assert len(ctx.mailer.sent) == n                                         # no code goes to a disabled account
    assert owner("select count(*) from session where account_id = %s and revoked_at is null", (acc("mo@surge.example"),)) == [(0,)]
    team = {p["email"]: p for p in rita.get("/api/team").json()["people"]}
    assert team["mo@surge.example"]["status"] == "disabled" and team["mo@surge.example"]["live_sessions"] == 0
    assert rita.patch(f"/api/team/{acc('mo@surge.example')}", json={"status": "active"}).status_code == 200
    assert mo.get("/api/me").status_code == 401                              # re-enabling does not revive old sessions
    S["mo"] = sign_in(ctx, "mo@surge.example")
    detail = owner("select detail from audit where action = 'staff.disabled'")[0][0]
    assert detail["email"] == "mo@surge.example" and detail["sessions_ended"] == 2


# ---------------------------------------------------------------- app settings
def test_only_admins_change_app_settings_and_the_database_holds_the_bounds(ctx):
    rita, mo = S["rita"], S["mo"]
    got = mo.get("/api/settings").json()
    assert got["can_edit"] is False and got["values"]["page_rate"] == 40 and got["bounds"]["idle_minutes"] == {"min": 5, "max": 120}
    assert mo.patch("/api/settings", json={"page_rate": 100}).status_code == 403
    with as_user("mo@surge.example") as c:                                   # row-level security: a Member's update touches nothing
        assert c.execute("update app_settings set page_rate = 100").rowcount == 0
    with as_user("rita@surge.example") as c:
        with pytest.raises(psycopg.errors.CheckViolation):
            c.execute("update app_settings set idle_minutes = 1440")
        c.rollback()
    with as_user("jane@northgate.example") as c:
        assert c.execute("select * from app_settings").fetchall() == []      # outside people cannot read settings
    for bad in [{"idle_minutes": 2}, {"idle_minutes": "15"}, {"session_hours": 48}, {"page_rate": 5000}, {"flag_shared_login": "yes"},
                {"default_terms": "short"}, {"deal_folders": []}, {"deal_folders": ["A", "a"]}, {"bogus": 1},
                {"deal_folders": ["A", "B"], "deal_upload_folder": "C"}]:
        r = rita.patch("/api/settings", json=bad)
        assert r.status_code == 400, bad
    assert rita.patch("/api/settings", json={"page_rate": 60, "flag_throttled": 2}).status_code == 200
    v = mo.get("/api/settings").json()["values"]
    assert (v["page_rate"], v["flag_throttled"], v["updated_by_name"]) == (60, 2, "Rita Admin")
    change = owner("select detail from audit where action = 'settings.changed' order by id desc limit 1")[0][0]
    assert change == {"page_rate": {"from": 40, "to": 60}, "flag_throttled": {"from": 3, "to": 2}}
    hist = rita.get("/api/settings/history").json()
    assert hist[0]["action"] == "settings.changed" and hist[0]["actor"] == "Rita Admin"


def test_sign_in_settings_are_used_by_the_running_api(ctx):
    rita = S["rita"]
    assert rita.patch("/api/settings", json={"code_minutes": 20, "session_hours": 2, "idle_minutes": 5}).status_code == 200
    c = ctx.client()
    c.post("/api/auth/start", json={"email": "rita@surge.example"})
    assert "It works for 20 minutes" in ctx.mailer.sent[-1][2]
    left = owner("select extract(epoch from expires_at - created_at) from login_code where email = 'rita@surge.example'")[0][0]
    assert 19 * 60 < left <= 20 * 60
    code = re.search(r"\b(\d{6})\b", ctx.mailer.sent[-1][2]).group(1)
    r = c.post("/api/auth/verify", json={"email": "rita@surge.example", "code": code})
    assert "Max-Age=7200" in r.headers["set-cookie"]
    hours = owner("select extract(epoch from expires_at - created_at) / 3600 from session order by created_at desc limit 1")[0][0]
    assert round(hours) == 2
    owner("update session set last_seen_at = now() - interval '6 minutes' where account_id = %s", (acc("mo@surge.example"),))
    assert S["mo"].get("/api/me").status_code == 401                         # 5 minutes idle now ends a session
    assert owner("select count(*) from session where account_id = %s and revoked_at is null", (acc("mo@surge.example"),)) == [(0,)]   # for good
    S["mo"] = sign_in(ctx, "mo@surge.example")
    assert rita.patch("/api/settings", json={"code_minutes": 10, "session_hours": 12, "idle_minutes": 15}).status_code == 200


def test_new_rooms_use_the_folder_template_and_default_access(ctx):
    rita, mo = S["rita"], S["mo"]
    assert rita.patch("/api/settings", json={"deal_folders": ["Teaser", " CIM ", "Buyer uploads"], "deal_upload_folder": "Buyer uploads",
                                             "default_access_days": 45}).status_code == 200
    assert mo.get("/api/me").json()["config"]["deal_folders"] == ["Teaser", "CIM", "Buyer uploads"]
    rid = S["room"] = mo.post("/api/rooms", json={"name": "Project Cedar", "kind": "deal"}).json()["id"]
    r = mo.get(f"/api/rooms/{rid}").json()
    assert [(f["name"], f["is_inbox"]) for f in r["folders"]] == [("Teaser", False), ("CIM", False), ("Buyer uploads", True)]
    assert r["access_days"] == 45
    S["folders"] = {f["name"]: f["id"] for f in r["folders"]}
    g = S["lenders"] = mo.post(f"/api/rooms/{rid}/groups", json={"name": "Lenders"}).json()["id"]
    assert mo.patch(f"/api/groups/{g}", json={"can_ask": True}).status_code == 200            # a new group cannot ask until allowed
    assert owner("select round(extract(epoch from access_ends_at - now()) / 86400) from room_group where id = %s", (g,)) == [(45,)]
    assert mo.patch(f"/api/rooms/{rid}", json={"default_access_days": 10}).status_code == 200    # this room's own default
    g2 = mo.post(f"/api/rooms/{rid}/groups", json={"name": "Seller"}).json()["id"]
    assert owner("select round(extract(epoch from access_ends_at - now()) / 86400) from room_group where id = %s", (g2,)) == [(10,)]
    g3 = mo.post(f"/api/rooms/{rid}/groups", json={"name": "Advisers", "days": 90}).json()["id"]
    assert owner("select round(extract(epoch from access_ends_at - now()) / 86400) from room_group where id = %s", (g3,)) == [(90,)]
    inv = mo.post("/api/rooms", json={"name": "Fund III LPs", "kind": "investor"}).json()["id"]
    assert [f["name"] for f in mo.get(f"/api/rooms/{inv}").json()["folders"]] == ["Quarterly reports"]


# ---------------------------------------------------------------- room settings
def test_room_terms_reach_the_invitation_and_can_be_asked_again(ctx):
    mo, rid = S["mo"], S["room"]
    assert mo.put(f"/api/folders/{S['folders']['CIM']}/perms/{S['lenders']}", json={"level": "view"}).status_code == 200
    for e in ["jane@northgate.example", "marcus@northgate.example"]:
        assert mo.post(f"/api/groups/{S['lenders']}/members", json={"email": e}).status_code == 200
    jane = S["jane"] = sign_in(ctx, "jane@northgate.example")
    inv = jane.get("/api/me").json()["invitations"]
    assert inv[0]["terms"].startswith("Everything in this data room is confidential")     # the default text
    own = "Cedar terms.\nDo not contact Cedar's staff.\nAccess ends when Surge says."
    assert mo.patch(f"/api/rooms/{rid}", json={"terms": "too short"}).status_code == 400
    assert mo.patch(f"/api/rooms/{rid}", json={"terms": own}).status_code == 200
    assert jane.get("/api/me").json()["invitations"][0]["terms"] == own
    for who in ["jane", "marcus"]:
        c = S.get(who) or sign_in(ctx, f"{who}@northgate.example")
        S[who] = c
        assert c.post(f"/api/groups/{S['lenders']}/accept-terms").status_code == 200
    assert owner("select detail->>'terms_md5' from audit where action = 'terms.accepted' limit 1")[0][0] == __import__("hashlib").md5(own.encode()).hexdigest()
    assert jane.get(f"/api/rooms/{rid}").status_code == 200
    assert mo.post(f"/api/rooms/{rid}/terms/ask-again").json() == {"people": 2}
    assert jane.get(f"/api/rooms/{rid}").status_code == 404                          # no way in until she accepts again
    assert [i["room_name"] for i in jane.get("/api/me").json()["invitations"]] == ["Project Cedar"]
    for who in ["jane", "marcus"]:
        assert S[who].post(f"/api/groups/{S['lenders']}/accept-terms").status_code == 200
    assert jane.get(f"/api/rooms/{rid}").status_code == 200
    assert mo.patch(f"/api/rooms/{rid}", json={"terms": None}).status_code == 200           # back to the default
    assert mo.get(f"/api/rooms/{rid}/settings").json()["room"]["terms"] is None


def test_general_settings_and_groups(ctx):
    mo, rid, jane = S["mo"], S["room"], S["jane"]
    assert mo.patch(f"/api/rooms/{rid}", json={"name": "Project Cedar II", "kind": "investor", "stage": "Live", "portal_deal_id": " DL-1 "}).status_code == 200
    r = mo.get(f"/api/rooms/{rid}/settings").json()["room"]
    assert (r["name"], r["kind"], r["stage"], r["portal_deal_id"]) == ("Project Cedar II", "investor", "Live", "DL-1")
    assert mo.patch(f"/api/rooms/{rid}", json={"kind": "fund"}).status_code == 400
    assert jane.patch(f"/api/rooms/{rid}", json={"name": "Mine"}).status_code == 403
    g = S["lenders"]
    assert mo.patch(f"/api/groups/{g}", json={"name": "Senior lenders", "access_ends_on": "2027-03-31"}).status_code == 200
    grp = next(x for x in mo.get(f"/api/rooms/{rid}/settings").json()["groups"] if x["id"] == g)
    assert (grp["name"], grp["access_ends_on"], grp["accepted"]) == ("Senior lenders", "2027-03-31", 2)
    assert mo.patch(f"/api/groups/{g}", json={"access_ends_on": "2020-01-01"}).status_code == 200      # ends the group's access now
    assert jane.get(f"/api/rooms/{rid}").status_code == 404
    assert mo.patch(f"/api/groups/{g}", json={"access_ends_on": "2099-01-01"}).status_code == 400
    assert mo.patch(f"/api/groups/{g}", json={"access_ends_on": "2027-03-31", "requires_terms": False}).status_code == 200
    assert jane.get(f"/api/rooms/{rid}").status_code == 200
    assert jane.patch(f"/api/groups/{g}", json={"requires_terms": True}).status_code == 403
    acts = [a for (a,) in owner("select action from audit where room_id = %s order by id", (rid,))]
    assert {"room.changed", "group.changed", "terms.ask_again"} <= set(acts)


def test_qa_rules_are_enforced_by_the_database(ctx):
    mo, rid, jane, marcus = S["mo"], S["room"], S["jane"], S["marcus"]
    assert jane.post(f"/api/rooms/{rid}/threads", json={"body": "Jane asks about churn"}).status_code == 200
    assert mo.post(f"/api/rooms/{rid}/threads", json={"body": "Surge to Northgate", "visibility": "org",
                                                      "vis_org_id": owner("select id from org where domain = 'northgate.example'")[0][0].__str__()}).status_code == 200
    bodies = lambda c: {t["comments"][0]["body"] for t in c.get(f"/api/rooms/{rid}/threads").json()}
    assert bodies(marcus) == {"Surge to Northgate"}                                       # only Jane sees her question; Surge's message reaches the firm
    assert mo.patch(f"/api/rooms/{rid}", json={"qa_firm_shared": True}).status_code == 400   # not offered (migration 010)
    with pytest.raises(psycopg.errors.CheckViolation):
        owner("update room set qa_firm_shared = true where id = %s", (rid,))
    assert bodies(jane) == {"Jane asks about churn", "Surge to Northgate"}
    jt = next(t["id"] for t in jane.get(f"/api/rooms/{rid}/threads").json() if t["comments"][0]["body"] == "Jane asks about churn")
    assert marcus.post(f"/api/threads/{jt}/comments", json={"body": "me too"}).status_code == 404
    with as_user("marcus@northgate.example") as c:
        assert c.execute("select count(*) from thread where id = %s", (jt,)).fetchone() == (0,)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("insert into comment (thread_id, author_id, body) values (%s, me(), 'sneak')", (jt,))
        c.rollback()
    assert mo.patch(f"/api/rooms/{rid}", json={"qa_enabled": False}).status_code == 200
    r = jane.post(f"/api/rooms/{rid}/threads", json={"body": "One more"})
    assert r.status_code == 403 and "turned off questions" in r.json()["detail"]
    assert jane.post(f"/api/threads/{jt}/comments", json={"body": "follow up"}).status_code == 403
    assert len(bodies(jane)) == 2                                                          # what is there stays readable
    assert jane.get(f"/api/rooms/{rid}").json()["room"]["qa_enabled"] is False
    with as_user("jane@northgate.example") as c:
        org = c.execute("select my_org()").fetchone()[0]
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("insert into thread (room_id, visibility, vis_org_id, created_by) values (%s, 'org', %s, me())", (rid, org))
        c.rollback()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("insert into comment (thread_id, author_id, body) values (%s, me(), 'sneak')", (jt,))
        c.rollback()
    assert mo.post(f"/api/threads/{jt}/comments", json={"body": "Surge can still answer"}).status_code == 200
    assert mo.patch(f"/api/rooms/{rid}", json={"qa_enabled": True}).status_code == 200
    assert jane.post(f"/api/threads/{jt}/comments", json={"body": "thanks"}).status_code == 200


def test_closing_a_room_shuts_out_everyone_outside_at_once(ctx):
    mo, rita, rid, jane = S["mo"], S["rita"], S["room"], S["jane"]
    r = mo.patch(f"/api/rooms/{rid}", json={"closed": True})                             # a Member cannot close a room
    assert r.status_code == 403 and "Only an Admin can close or reopen a room" in r.json()["detail"]
    assert mo.patch(f"/api/rooms/{rid}", json={"close_on": "2027-06-30"}).status_code == 403
    assert mo.get(f"/api/rooms/{rid}/settings").json()["room"]["can_close"] is False
    with as_user("mo@surge.example") as c:                                               # nor straight in the database
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("update room set closed_at = now() where id = %s", (rid,))
        c.rollback()
    assert len(jane.get("/api/rooms").json()) == 1
    assert rita.patch(f"/api/rooms/{rid}", json={"closed": True}).status_code == 200
    assert jane.get("/api/rooms").json() == [] and jane.get(f"/api/rooms/{rid}").status_code == 404
    assert jane.get(f"/api/rooms/{rid}/threads").json() == []
    with as_user("jane@northgate.example") as c:
        assert c.execute("select count(*) from folder").fetchone() == (0,) and c.execute("select count(*) from room").fetchone() == (0,)
    assert mo.get(f"/api/rooms/{rid}/settings").json()["room"]["is_closed"] is True
    assert mo.get(f"/api/rooms/{rid}").status_code == 200                                 # staff still have it
    assert rita.patch(f"/api/rooms/{rid}", json={"closed": False}).status_code == 200
    assert jane.get(f"/api/rooms/{rid}").status_code == 200
    # closing on a date: open until then, shut after
    assert rita.patch(f"/api/rooms/{rid}", json={"close_on": "2020-01-01"}).status_code == 400
    assert rita.patch(f"/api/rooms/{rid}", json={"close_on": "2027-06-30"}).status_code == 200
    s = mo.get(f"/api/rooms/{rid}/settings").json()["room"]
    assert (s["is_closed"], s["close_on"]) == (False, "2027-06-30") and jane.get(f"/api/rooms/{rid}").status_code == 200
    owner("update room set closed_at = now() - interval '1 minute' where id = %s", (rid,))   # the date arrives
    assert jane.get(f"/api/rooms/{rid}").status_code == 404 and jane.get("/api/me").json()["invitations"] == []
    assert rita.patch(f"/api/rooms/{rid}", json={"closed": False}).status_code == 200
    acts = [a for (a,) in owner("select action from audit where room_id = %s and action like 'room.%%' order by id", (rid,))]
    assert acts[-4:] == ["room.closed", "room.reopened", "room.close_scheduled", "room.reopened"]


def test_flag_thresholds_come_from_settings(ctx):
    rid, mo = S["room"], S["mo"]
    fid = owner("""insert into file (room_id, folder_id, name, kind, status, uploaded_by) values (%s, %s, 'cim.pdf', 'pdf', 'published', %s) returning id""",
                (rid, S["folders"]["CIM"], acc("mo@surge.example")))[0][0]
    sid = owner("insert into view_session (code, account_id, file_id) values ('AAAA0000', %s, %s) returning id", (acc("jane@northgate.example"), fid))[0][0]
    owner("insert into page_fetch (session_id, page_no, from_viewer, throttled) values (%s, 1, true, true), (%s, 2, true, true)", (sid, sid))
    assert [f["reasons"] for f in mo.get(f"/api/rooms/{rid}/flags").json()] == [["fetched pages faster than anyone reads"]]   # threshold is 2 now
    assert S["rita"].patch("/api/settings", json={"flag_throttled": 3}).status_code == 200
    assert mo.get(f"/api/rooms/{rid}/flags").json() == []
    owner("insert into page_fetch (session_id, page_no, ip, from_viewer) values (%s, 3, '10.0.0.1', false), (%s, 4, '10.0.0.2', false)", (sid, sid))
    assert set(mo.get(f"/api/rooms/{rid}/flags").json()[0]["reasons"]) == {"pages fetched from outside the viewer", "one visit used from several addresses"}
    assert S["rita"].patch("/api/settings", json={"flag_outside_viewer": False, "flag_shared_login": False}).status_code == 200
    assert mo.get(f"/api/rooms/{rid}/flags").json() == []
    assert S["rita"].patch("/api/settings", json={"flag_outside_viewer": True, "flag_shared_login": True}).status_code == 200


# ---------------------------------------------------------------- your account
def test_your_name_and_signing_out_other_sessions(ctx):
    mo = S["mo"]
    other = sign_in(ctx, "mo@surge.example")
    assert len(mo.get("/api/account").json()["sessions"]) == 2
    assert mo.patch("/api/account", json={"name": "Mo Renamed"}).status_code == 200
    assert mo.get("/api/me").json()["account"]["name"] == "Mo Renamed"
    assert mo.post("/api/account/end-other-sessions").json() == {"ended": 1}
    assert other.get("/api/me").status_code == 401 and mo.get("/api/me").status_code == 200
    s = mo.get("/api/account").json()["sessions"]
    assert len(s) == 1 and s[0]["current"] is True


def test_the_audit_log_is_still_intact(ctx):
    actions = {a for (a,) in owner("select distinct action from audit")}
    assert {"staff.added", "staff.role_changed", "staff.disabled", "staff.enabled", "settings.changed", "room.closed",
            "room.reopened", "group.changed", "account.renamed", "account.sessions_ended", "terms.ask_again"} <= actions
    assert owner("select audit_verify()") == [(0,)]
