"""Staff roles and room access (db/migrations/011_roles.sql, dataroom/settings_api.py).

Every rule is proved twice: through the API as people use it, with the message they read, and at
the database connected as the API's own role, so a hand-made request or an API bug could not get
round it. Tests run in order and build on each other."""
import io
import os
import re
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from dataroom.api import create_app
from dataroom.config import Settings
from dataroom.mailer import MemoryMailer

OWNER, APP = os.environ.get("VDR_OWNER_DSN"), os.environ.get("VDR_APP_DSN")
pytestmark = pytest.mark.skipif(not (OWNER and APP), reason="set VDR_OWNER_DSN and VDR_APP_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
HDR = {"x-requested-with": "dataroom"}
SURGE = "00000000-0000-4000-a000-000000000001"
DENIED = psycopg.errors.InsufficientPrivilege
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


def refused(c, sql, args=(), match=None):
    """The statement is refused outright; the transaction is rolled back so the next one can run."""
    with pytest.raises(DENIED) as e:
        c.execute(sql, args)
    c.rollback()
    if match:
        assert match in str(e.value), str(e.value)


@pytest.fixture(scope="module")
def ctx(tmp_path_factory):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        before = [m for m in MIGRATIONS if m.name < "011"]
        for m in before:
            c.execute(m.read_text())
        # the state on the day roles arrive: an Admin and a Member, two rooms, outside people, questions
        c.execute("set search_path = vdr, public")
        c.execute("insert into org (id, name, domain) values (%s, 'Surge Private Equity', 'surge.example')", (SURGE,))
        c.execute("""insert into account (email, name, org_id, is_staff, role) values
                     ('rita@surge.example', 'Rita Admin', %(s)s, true, 'admin'), ('mo@surge.example', 'Mo Member', %(s)s, true, 'member')""", {"s": SURGE})
        c.execute("insert into org (name, domain) values ('Northgate', 'northgate.example'), ('Harbor', 'harbor.example')")
        c.execute("""insert into account (email, name, org_id) values
                     ('jane@northgate.example', 'Jane Okafor', (select id from org where domain = 'northgate.example')),
                     ('omar@harbor.example', 'Omar Haddad', (select id from org where domain = 'harbor.example'))""")
        for name, by, who in (("Cedar", "rita", "jane@northgate.example"), ("Atlas", "mo", "omar@harbor.example")):
            r = c.execute("insert into room (name, kind, created_by) values (%s, 'deal', (select id from account where email = %s)) returning id",
                          (f"Project {name}", f"{by}@surge.example")).fetchone()[0]
            f = c.execute("insert into folder (room_id, name) values (%s, 'Financials') returning id", (r,)).fetchone()[0]
            g = c.execute("insert into room_group (room_id, name, access_ends_at) values (%s, 'Lenders', now() + interval '30 days') returning id", (r,)).fetchone()[0]
            a = c.execute("select id from account where email = %s", (who,)).fetchone()[0]
            c.execute("insert into membership (group_id, account_id, status, terms_accepted_at) values (%s, %s, 'active', now())", (g, a))
            c.execute("insert into folder_perm (folder_id, group_id, level) values (%s, %s, 'view')", (f, g))
            fl = c.execute("""insert into file (room_id, folder_id, name, kind, status, pages, storage_key, uploaded_by)
                              values (%s, %s, 'Model.pdf', 'pdf', 'unpublished', 3, 'k', (select id from account where email = 'rita@surge.example')) returning id""", (r, f)).fetchone()[0]
            c.execute("""insert into file_version (file_id, version, storage_key, wrapped_key, aad, pages, bytes, created_by)
                         values (%s, 1, 'k', '\\x00', 'k', 3, 10, (select id from account where email = 'rita@surge.example'))
                         on conflict do nothing""", (fl,))
            t = c.execute("insert into thread (room_id, visibility, vis_org_id, created_by) values (%s, 'org', (select org_id from account where id = %s), %s) returning id", (r, a, a)).fetchone()[0]
            c.execute("insert into comment (thread_id, author_id, body) values (%s, %s, 'What is the churn by year?')", (t, a))
            S[name] = SimpleNamespace(room=str(r), folder=str(f), group=str(g), file=str(fl), thread=str(t))
        for m in MIGRATIONS[len(before):]:
            c.execute(m.read_text())
    tmp = tmp_path_factory.mktemp("roles")
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False, config_ttl=0)
    mailer = MemoryMailer()
    app = create_app(settings, mailer)
    yield SimpleNamespace(app=app, mailer=mailer, client=lambda: TestClient(app, headers=HDR))
    app.state.db.close()


def sign_in(ctx, email):
    c = ctx.client()
    n = len(ctx.mailer.sent)
    c.post("/api/auth/start", json={"email": email})
    assert len(ctx.mailer.sent) == n + 1, f"no code was sent to {email}"
    assert c.post("/api/auth/verify", json={"email": email, "code": re.search(r"\b(\d{6})\b", ctx.mailer.sent[-1][2]).group(1)}).status_code == 200
    return c


def says(r, status, text):
    assert r.status_code == status, (r.status_code, r.text)
    assert text in r.json()["detail"], r.json()["detail"]


# ---------------------------------------------------------------- day one
def test_the_migration_changes_nothing_anyone_can_do(ctx):
    assert owner("select email, role, all_rooms from account where is_staff order by email") == [
        ("mo@surge.example", "member", True), ("rita@surge.example", "admin", True)]
    roles = dict(owner("select id, perms from staff_role"))
    every = one("select grantable_perms()")
    assert roles["admin"] == every and roles["deal_lead"] == every and roles["member"] == every   # what a Member could do before, exactly
    assert "rooms.close" not in every                                 # only Admins close rooms; no role can be given it
    assert roles["read_only"] == ["oversight.activity"]
    assert "files.create" in every and "files.upload" in every and "files.edit" in every    # three separate permissions
    # the people who made rooms are on them, so limiting them later does not take their rooms away
    assert owner("select r.name, a.email from room_staff s join room r on r.id = s.room_id join account a on a.id = s.account_id order by r.name") == [
        ("Project Atlas", "mo@surge.example"), ("Project Cedar", "rita@surge.example")]
    S["rita"], S["mo"] = sign_in(ctx, "rita@surge.example"), sign_in(ctx, "mo@surge.example")
    me = S["mo"].get("/api/me").json()["account"]
    assert (me["role"], me["role_name"], me["all_rooms"]) == ("member", "Member", True)
    assert "team.manage" not in me["perms"] and "team.manage" in S["rita"].get("/api/me").json()["account"]["perms"]
    assert len(S["mo"].get("/api/rooms").json()) == 2


def test_an_admin_adds_people_with_a_role_and_rooms(ctx):
    rita = S["rita"]
    for email, name, role in (("dee@surge.example", "Dee Lead", "deal_lead"), ("rob@surge.example", "Rob Reader", "read_only")):
        assert rita.post("/api/team", json={"email": email, "name": name, "role": role}).status_code == 200
    says(rita.post("/api/team", json={"email": "sid@surge.example", "name": "Sid", "role": "member", "all_rooms": False, "rooms": []}), 400, "Pick at least one room")
    assert rita.post("/api/team", json={"email": "sid@surge.example", "name": "Sid Scoped", "role": "member", "all_rooms": False,
                                        "rooms": [S["Cedar"].room]}).status_code == 200
    says(rita.post("/api/team", json={"email": "x@surge.example", "name": "X", "role": "owner"}), 400, "Pick a role")
    team = {p["email"]: p for p in rita.get("/api/team").json()["people"]}
    assert (team["sid@surge.example"]["all_rooms"], team["sid@surge.example"]["rooms"], team["sid@surge.example"]["room_ids"]) == (False, 1, [S["Cedar"].room])
    assert team["dee@surge.example"]["role_name"] == "Deal lead"
    assert S["mo"].get("/api/team").json()["people"][0]["room_ids"] is None          # which rooms: Admins only
    added = one("select detail from audit where action = 'staff.added' and detail->>'email' = 'sid@surge.example'")
    assert (added["role_name"], added["all_rooms"], added["rooms"]) == ("Member", False, ["Project Cedar"])
    for k in ("dee", "rob", "sid"):
        S[k] = sign_in(ctx, f"{k}@surge.example")


# ---------------------------------------------------------------- each role, through the API
def test_each_role_is_refused_with_a_plain_reason(ctx):
    rob, mo, dee, C = S["rob"], S["mo"], S["dee"], S["Cedar"]
    says(rob.post("/api/rooms", json={"name": "Nope", "kind": "deal"}), 403, "Your role cannot create rooms")
    says(rob.post(f"/api/rooms/{C.room}/folders", json={"name": "Nope"}), 403, "Your role cannot upload")
    says(rob.post(f"/api/files/{C.file}/publish"), 403, "Your role cannot publish or unpublish files")
    says(rob.delete(f"/api/files/{C.file}"), 403, "Your role cannot delete files")
    says(rob.patch(f"/api/files/{C.file}", json={"name": "Renamed.pdf"}), 403, "Your role cannot upload")
    says(rob.post(f"/api/rooms/{C.room}/groups", json={"name": "Nope", "days": 30}), 403, "Your role cannot invite people")
    says(rob.post(f"/api/groups/{C.group}/members", json={"email": "new@firm.example"}), 403, "Your role cannot invite people")
    says(rob.put(f"/api/folders/{C.folder}/perms/{C.group}", json={"level": None}), 403, "Your role cannot change who can see what")
    says(rob.patch(f"/api/rooms/{C.room}", json={"name": "Renamed"}), 403, "Your role cannot change room settings")
    says(rob.patch(f"/api/groups/{C.group}", json={"access_ends_on": "2027-01-01"}), 403, "Your role cannot change who can see what")
    says(rob.post(f"/api/rooms/{C.room}/threads", json={"body": "Note", "visibility": "internal"}), 403, "Your role cannot answer or assign questions")
    says(rob.post(f"/api/threads/{C.thread}/resolve"), 403, "Your role cannot answer or assign questions")
    says(rob.post(f"/api/files/{C.file}/redact/find", json={"text": "Acme"}), 403, "Your role cannot redact files")
    says(rob.get(f"/api/files/{C.file}/edit"), 403, "Your role cannot edit files")
    png = io.BytesIO(); Image.new("RGB", (8, 8)).save(png, "PNG")
    says(rob.post(f"/api/files/{C.file}/trace", files={"image": ("leak.png", png.getvalue(), "image/png")}), 403, "Your role cannot trace a leak")
    assert rob.get(f"/api/rooms/{C.room}").status_code == 200                          # but they see the room, its files,
    assert rob.get(f"/api/rooms/{C.room}/people").status_code == 200                   # its people and questions,
    assert rob.get(f"/api/rooms/{C.room}/activity").status_code == 200                 # and its activity
    assert rob.get(f"/api/rooms/{C.room}").json()["can"] == ["oversight.activity"]
    # closing is for Admins only; a Member and a Deal lead do everything else
    says(mo.patch(f"/api/rooms/{C.room}", json={"closed": True}), 403, "Only an Admin can close or reopen a room")
    assert mo.patch(f"/api/rooms/{C.room}", json={"stage": "Live"}).status_code == 200
    settings = mo.get(f"/api/rooms/{C.room}/settings").json()["room"]
    assert (settings["can_close"], settings["can_edit"]) == (False, True)
    says(dee.patch(f"/api/rooms/{C.room}", json={"closed": True}), 403, "Only an Admin can close or reopen a room")
    assert dee.get(f"/api/rooms/{C.room}/settings").json()["room"]["can_close"] is False
    assert S["rita"].patch(f"/api/rooms/{C.room}", json={"closed": True}).status_code == 200
    assert S["rita"].patch(f"/api/rooms/{C.room}", json={"closed": False}).status_code == 200
    # nobody but an Admin touches the team or app settings
    for who in (mo, dee):
        says(who.patch(f"/api/team/{acc('rob@surge.example')}", json={"role": "admin"}), 403, "Only an admin")
        says(who.patch("/api/settings", json={"idle_minutes": 30}), 403, "Only an admin")


def test_without_oversight_the_engagement_numbers_are_withheld(ctx):
    rita, C = S["rita"], S["Cedar"]
    nosy = rita.post("/api/roles", json={"name": "Coordinator", "perms": ["people.invite", "questions.answer"]}).json()["id"]
    assert rita.post("/api/team", json={"email": "cal@surge.example", "name": "Cal Coordinator", "role": nosy}).status_code == 200
    cal = S["cal"] = sign_in(ctx, "cal@surge.example")
    says(cal.get(f"/api/rooms/{C.room}/activity"), 403, "Your role cannot see activity")
    says(cal.get(f"/api/rooms/{C.room}/flags"), 403, "Your role cannot see activity")
    says(cal.get(f"/api/files/{C.file}/reading"), 403, "Your role cannot see activity")
    assert {p["documents_opened"] for p in cal.get(f"/api/rooms/{C.room}/people").json()} == {None}
    assert {f["documents_opened"] for f in cal.get(f"/api/rooms/{C.room}/firms").json()} == {None}
    with as_user("cal@surge.example") as c:                                             # and the rows themselves are closed to them
        assert c.execute("select count(*) from audit where room_id = %s", (C.room,)).fetchone()[0] == 0
        assert c.execute("select count(*) from view_session").fetchone()[0] == 0


# ---------------------------------------------------------------- rooms per person
def test_someone_limited_to_rooms_sees_only_those_everywhere(ctx):
    sid, C, A = S["sid"], S["Cedar"], S["Atlas"]
    assert [r["name"] for r in sid.get("/api/rooms").json()] == ["Project Cedar"]
    for path in (f"/api/rooms/{A.room}", f"/api/rooms/{A.room}/people", f"/api/rooms/{A.room}/firms", f"/api/rooms/{A.room}/settings",
                 f"/api/rooms/{A.room}/team", f"/api/files/{A.file}/versions", f"/api/files/{A.file}/share"):
        assert sid.get(path).status_code == 404, path                                   # as if the room did not exist
    assert sid.get(f"/api/rooms/{A.room}/threads").json() == []
    assert {t["room"] for t in sid.get("/api/inbox").json()} == {"Project Cedar"}
    says(sid.patch(f"/api/rooms/{A.room}", json={"name": "Mine now"}), 404, "Not found")
    assert sid.post(f"/api/files/{A.file}/publish").status_code == 404
    assert sid.post(f"/api/groups/{A.group}/members", json={"email": "x@firm.example"}).status_code == 404
    assert sid.get("/api/me").json()["account"]["all_rooms"] is False


def test_someone_limited_to_rooms_is_refused_in_the_database(ctx):
    A, C = S["Atlas"], S["Cedar"]
    with as_user("sid@surge.example") as c:
        q = lambda sql: c.execute(sql, {"r": A.room} if "%(r)s" in sql else None).fetchone()[0]
        assert q("select count(*) from room where id = %(r)s") == 0
        assert q("select count(*) from folder where room_id = %(r)s") == 0
        assert q("select count(*) from file where room_id = %(r)s") == 0
        assert q("select count(*) from room_group where room_id = %(r)s") == 0
        assert q("select count(*) from membership m join room_group g on g.id = m.group_id where g.room_id = %(r)s") == 0
        assert q("select count(*) from thread where room_id = %(r)s") == 0
        assert q("select count(*) from audit where room_id = %(r)s") == 0
        assert q("select count(*) from account where email = 'omar@harbor.example'") == 0        # nor who is in it
        assert q("select count(*) from org where domain = 'harbor.example'") == 0
        assert q("select count(*) from account where email = 'jane@northgate.example'") == 1     # their own room's people they see
        assert q("select room_last_activity(%(r)s) is null") is True
        assert c.execute("update room set name = 'Mine' where id = %s", (A.room,)).rowcount == 0
        assert c.execute("update file set name = 'x.pdf' where id = %s", (A.file,)).rowcount == 0
        assert c.execute("update membership set status = 'paused' where group_id = %s", (A.group,)).rowcount == 0
        refused(c, "insert into folder (room_id, name) values (%s, 'Mine')", (A.room,))
        refused(c, "insert into room_group (room_id, name, access_ends_at) values (%s, 'Mine', now())", (A.room,))
        refused(c, "insert into thread (room_id, created_by) values (%s, me())", (A.room,))
        refused(c, "select publish_file(%s, true)", (A.file,))
        refused(c, "select * from open_document(%s)", (A.file,))
        refused(c, "select terms_ask_again(%s)", (A.room,))
        refused(c, "select invite_member(%s, 'x@firm.example', 'X', 'Firm')", (A.group,))
        # and their own room works as for anyone with their role
        assert c.execute("update file set name = 'Model v2.pdf' where id = %s", (C.file,)).rowcount == 1
        c.rollback()


def test_a_limited_role_is_refused_in_the_database(ctx):
    C = S["Cedar"]
    with as_user("rob@surge.example") as c:                                             # Read only
        assert c.execute("select count(*) from room").fetchone()[0] == 2                # sees every room
        assert c.execute("update room set name = 'x' where id = %s", (C.room,)).rowcount == 0
        assert c.execute("update file set status = 'published' where id = %s", (C.file,)).rowcount == 0
        assert c.execute("delete from folder_perm where folder_id = %s", (C.folder,)).rowcount == 0
        assert c.execute("update membership set status = 'removed' where group_id = %s", (C.group,)).rowcount == 0
        assert c.execute("update room_group set access_ends_at = now() where id = %s", (C.group,)).rowcount == 0
        refused(c, "insert into folder (room_id, name) values (%s, 'x')", (C.room,))
        refused(c, "insert into file (room_id, folder_id, name, kind, uploaded_by) values (%s, %s, 'x.pdf', 'pdf', me())", (C.room, C.folder))
        refused(c, "insert into folder_perm (folder_id, group_id, level) values (%s, %s, 'upload')", (C.folder, C.group))
        refused(c, "insert into thread (room_id, created_by) values (%s, me())", (C.room,))
        refused(c, "insert into comment (thread_id, author_id, body) values (%s, me(), 'x')", (C.thread,))
        refused(c, "select publish_file(%s, true)", (C.file,), "Your role cannot publish")
        refused(c, "select create_room('x', 'deal')", (), "Your role cannot create rooms")
        refused(c, "select create_document(%s, %s, 'x.md', 'md', 1)", (C.room, C.folder), "Your role cannot create new files")
        refused(c, "select terms_ask_again(%s)", (C.room,), "Your role cannot change room settings")
        refused(c, "select invite_member(%s, 'x@firm.example', 'X', 'Firm')", (C.group,), "Your role cannot invite")
    with as_user("mo@surge.example") as c:                                              # Member: everything but closing
        refused(c, "update room set closed_at = now() where id = %s", (C.room,), "Only an Admin can close or reopen a room")
        refused(c, "update file set status = 'published' where id = %s", (C.file,), "Your role cannot publish or unpublish files")
        refused(c, "update room set created_by = me() where id = %s", (C.room,), "not allowed")
        assert c.execute("update room set stage = 'On hold' where id = %s", (C.room,)).rowcount == 1
        c.rollback()


def test_creating_new_files_is_its_own_permission(ctx):
    rita, C = S["rita"], S["Cedar"]
    writer = rita.post("/api/roles", json={"name": "Writer", "perms": ["files.create"]}).json()["id"]
    assert rita.post("/api/team", json={"email": "wes@surge.example", "name": "Wes Writer", "role": writer}).status_code == 200
    wes = sign_in(ctx, "wes@surge.example")
    says(wes.post(f"/api/folders/{C.folder}/files", files={"file": ("a.pdf", b"%PDF-1.4", "application/pdf")}), 403, "Your role cannot upload")
    with as_user("wes@surge.example") as c:
        refused(c, "insert into file (room_id, folder_id, name, kind, uploaded_by) values (%s, %s, 'x.pdf', 'pdf', me())", (C.room, C.folder))
        f = c.execute("select create_document(%s, %s, 'Notes.md', 'md', 1)", (C.room, C.folder)).fetchone()[0]
        assert c.execute("select status, uploaded_by = me() from file where id = %s", (f,)).fetchone() == ("checking", True)
        refused(c, "select create_document(%s, %s, 'x.md', 'md', 1)", (C.room, S["Atlas"].folder))    # a folder of another room
        c.rollback()
    with as_user("mo@surge.example") as c:                                              # Members create, as before
        assert c.execute("select create_document(%s, %s, 'Notes.md', 'md', 1)", (C.room, C.folder)).fetchone()[0]
        c.rollback()
    says(S["rob"].post(f"/api/rooms/{C.room}/documents", json={"folder_id": C.folder, "name": "x", "kind": "md"}), 403, "Your role cannot create new files")


# ---------------------------------------------------------------- managing roles
def test_roles_are_managed_by_admins_only_and_every_change_is_logged(ctx):
    rita, mo = S["rita"], S["mo"]
    r = rita.post("/api/roles", json={"name": "Analyst", "perms": ["files.upload", "questions.answer"]})
    assert r.status_code == 200
    rid = r.json()["id"]
    says(rita.post("/api/roles", json={"name": "analyst", "perms": []}), 400, "There is already a role called analyst")
    says(rita.post("/api/roles", json={"name": "Boss", "perms": ["team.manage"]}), 400, "Unknown permission")    # never grantable
    assert rita.patch(f"/api/roles/{rid}", json={"name": "Analysts", "perms": ["files.upload", "files.publish"]}).status_code == 200
    changed = one("select detail from audit where action = 'role.changed' order by id desc limit 1")
    assert changed["from"] == {"name": "Analyst", "perms": ["files.upload", "questions.answer"]}
    assert changed["to"] == {"name": "Analysts", "perms": ["files.upload", "files.publish"]}
    for builtin in ("admin", "deal_lead", "member", "read_only"):
        says(rita.patch(f"/api/roles/{builtin}", json={"perms": []}), 400, "Built-in roles cannot be changed")
        says(rita.delete(f"/api/roles/{builtin}"), 400, "Built-in roles cannot be deleted")
    says(mo.post("/api/roles", json={"name": "Mine", "perms": []}), 403, "Only an admin can change roles")
    says(mo.patch(f"/api/roles/{rid}", json={"perms": GRANT_ALL}), 403, "Only an admin can change roles")
    says(mo.delete(f"/api/roles/{rid}"), 403, "Only an admin can change roles")
    with as_user("mo@surge.example") as c:                                              # no way round the functions
        refused(c, "select role_create('Mine', '{}')", (), "Only an admin")
        refused(c, "insert into staff_role (name, perms) values ('Mine', '{}')")
        refused(c, "update staff_role set perms = grantable_perms() where id = 'member'")
        assert c.execute("update account set role = 'admin' where id = me()").rowcount == 0   # staff rows are not theirs to edit
        c.rollback()
    assert one("select role from account where email = 'mo@surge.example'") == "member"
    # a role somebody holds cannot be deleted
    assert rita.patch(f"/api/team/{acc('sid@surge.example')}", json={"role": rid}).status_code == 200
    says(rita.delete(f"/api/roles/{rid}"), 400, "1 person holds this role")
    assert rita.patch(f"/api/team/{acc('sid@surge.example')}", json={"role": "member"}).status_code == 200
    assert rita.delete(f"/api/roles/{rid}").status_code == 200
    assert one("select detail->>'name' from audit where action = 'role.deleted'") == "Analysts"
    moved = one("select detail from audit where action = 'staff.role_changed' and detail->>'to' = 'member' order by id desc limit 1")
    assert (moved["from_name"], moved["to_name"]) == ("Analysts", "Member")


GRANT_ALL = ["rooms.create", "rooms.settings", "files.upload", "files.create", "files.publish", "files.delete", "files.redact",
             "files.edit", "files.share", "people.invite", "people.access", "questions.answer", "oversight.activity", "oversight.trace"]


def test_a_role_change_applies_at_once(ctx):
    rita, dee, C = S["rita"], S["dee"], S["Cedar"]
    assert rita.patch(f"/api/team/{acc('dee@surge.example')}", json={"role": "read_only"}).status_code == 200
    says(dee.patch(f"/api/rooms/{C.room}", json={"stage": "Live"}), 403, "Your role cannot")      # same session, next click
    assert rita.patch(f"/api/team/{acc('dee@surge.example')}", json={"role": "deal_lead"}).status_code == 200
    # a custom role's change reaches everyone holding it at once too
    coord = one("select id from staff_role where name = 'Coordinator'")
    says(S["cal"].get(f"/api/rooms/{C.room}/activity"), 403, "Your role cannot see activity")
    assert rita.patch(f"/api/roles/{coord}", json={"perms": ["people.invite", "questions.answer", "oversight.activity"]}).status_code == 200
    assert S["cal"].get(f"/api/rooms/{C.room}/activity").status_code == 200


def test_the_admin_guards_from_before_still_hold(ctx):
    rita, me = S["rita"], acc("rita@surge.example")
    says(rita.patch(f"/api/team/{me}", json={"role": "member"}), 400, "You cannot change your own role")
    says(rita.patch(f"/api/team/{me}", json={"status": "disabled"}), 400, "You cannot disable your own account")
    says(rita.patch(f"/api/team/{me}", json={"all_rooms": False, "rooms": [S["Cedar"].room]}), 400, "Admins always have every room")
    assert one("select count(*) from account where is_staff and role = 'admin' and status = 'active'") == 1


# ---------------------------------------------------------------- who works in which room
def test_admins_add_and_remove_teammates_on_a_room(ctx):
    rita, sid, A, C = S["rita"], S["sid"], S["Atlas"], S["Cedar"]
    sid_id = acc("sid@surge.example")
    t = rita.get(f"/api/rooms/{A.room}/team").json()
    assert sid_id in {p["id"] for p in t["others"]} and sid_id not in {p["id"] for p in t["people"]}
    assert rita.put(f"/api/rooms/{A.room}/team/{sid_id}").status_code == 200
    assert sorted(r["name"] for r in sid.get("/api/rooms").json()) == ["Project Atlas", "Project Cedar"]
    assert sid.get(f"/api/rooms/{A.room}").status_code == 200
    log = owner("select room_id, detail->>'email' from audit where action = 'room.staff_added'")
    assert log == [(psycopg_uuid(A.room), "sid@surge.example")]                         # logged in that room
    hist = [h["action"] for h in rita.get("/api/settings/history").json()]
    assert "room.staff_added" in hist                                                   # and in Settings' history
    assert rita.delete(f"/api/rooms/{A.room}/team/{sid_id}").status_code == 200
    assert sid.get(f"/api/rooms/{A.room}").status_code == 404                           # gone on the next click
    says(rita.delete(f"/api/rooms/{C.room}/team/{sid_id}"), 400, "This is their only room")
    says(S["mo"].put(f"/api/rooms/{A.room}/team/{sid_id}"), 403, "Only an admin")
    with as_user("mo@surge.example") as c:
        refused(c, "insert into room_staff (room_id, account_id) values (%s, %s)", (A.room, sid_id))
        refused(c, "select room_staff_add(%s, %s)", (A.room, sid_id), "Only an admin")
        assert c.execute("update account set all_rooms = true where id = %s", (sid_id,)).rowcount == 0
        c.rollback()
    assert one("select all_rooms from account where id = %s", (sid_id,)) is False
    # from the person's panel: all rooms and back, with the old and new rooms logged by name
    assert rita.patch(f"/api/team/{sid_id}", json={"all_rooms": True}).status_code == 200
    assert len(sid.get("/api/rooms").json()) == 2
    assert rita.patch(f"/api/team/{sid_id}", json={"all_rooms": False, "rooms": [A.room]}).status_code == 200
    assert [r["name"] for r in sid.get("/api/rooms").json()] == ["Project Atlas"]
    d = one("select detail from audit where action = 'staff.rooms_changed' order by id desc limit 1")
    assert d["from"] == {"all_rooms": True, "rooms": ["Project Cedar"]} and d["to"] == {"all_rooms": False, "rooms": ["Project Atlas"]}
    says(rita.patch(f"/api/team/{sid_id}", json={"all_rooms": False, "rooms": []}), 400, "Pick at least one room")
    assert rita.patch(f"/api/team/{sid_id}", json={"all_rooms": False, "rooms": [C.room]}).status_code == 200


def psycopg_uuid(s):
    import uuid
    return uuid.UUID(s)


def test_a_limited_person_keeps_the_rooms_they_create(ctx):
    sid = S["sid"]
    r = sid.post("/api/rooms", json={"name": "Project Juniper", "kind": "deal"})
    assert r.status_code == 200
    assert sorted(x["name"] for x in sid.get("/api/rooms").json()) == ["Project Cedar", "Project Juniper"]
    team = [p["name"] for p in sid.get(f"/api/rooms/{r.json()['id']}/team").json()["people"]]
    assert team[0] == "Sid Scoped" and "Rita Admin" in team                                # added to it; Admins are always on a room
    assert S["mo"].get(f"/api/rooms/{r.json()['id']}").status_code == 200              # all-rooms people see it at once


def test_the_surge_team_is_never_an_outside_member(ctx):
    rita, C = S["rita"], S["Cedar"]
    says(rita.post(f"/api/groups/{C.group}/members", json={"email": "sid@surge.example"}), 400, "on the Surge team")
    with as_user("rita@surge.example") as c:
        with pytest.raises(psycopg.errors.InvalidParameterValue):
            c.execute("insert into membership (group_id, account_id) values (%s, %s)", (C.group, acc("sid@surge.example")))
        c.rollback()
    # a staff account slipped into a group by the owner gets nothing from it: rooms come from the role and room list only
    owner("insert into membership (group_id, account_id, status, terms_accepted_at) values (%s, %s, 'active', now())", (S["Atlas"].group, acc("wes@surge.example")))
    owner("update account set all_rooms = false where email = 'wes@surge.example'")
    with as_user("wes@surge.example") as c:
        assert c.execute("select count(*) from room").fetchone()[0] == 0
        assert c.execute("select count(*) from file where room_id = %s", (S["Atlas"].room,)).fetchone()[0] == 0


def test_a_question_owner_must_be_able_to_answer_it(ctx):
    rita, C, A = S["rita"], S["Cedar"], S["Atlas"]
    says(rita.post(f"/api/threads/{C.thread}/assign", json={"account_id": acc("rob@surge.example")}), 400, "cannot answer questions in this room")
    says(rita.post(f"/api/threads/{A.thread}/assign", json={"account_id": acc("sid@surge.example")}), 400, "cannot answer questions in this room")
    assert rita.post(f"/api/threads/{C.thread}/assign", json={"account_id": acc("sid@surge.example")}).status_code == 200
    team = {p["email"]: p["can_answer"] for p in rita.get(f"/api/rooms/{C.room}/team").json()["people"]}
    assert team["sid@surge.example"] is True and team["rob@surge.example"] is False


def test_an_editor_token_stops_when_editing_is_taken_away(ctx):
    C, mo = S["Cedar"], acc("mo@surge.example")
    owner("insert into session (token_hash, account_id, expires_at) values ('\\x01', %s, now() + interval '1 hour')", (mo,))
    owner("insert into edit_token (token_hash, account_id, file_id, session_hash, origin, expires_at) values ('\\x02', %s, %s, '\\x01', 'http://x', now() + interval '1 hour')", (mo, C.file))
    check = lambda: len(owner("select * from edit_token_check('\\x02', %s)", (C.file,)))
    assert check() == 1
    assert S["rita"].patch(f"/api/team/{mo}", json={"role": "read_only"}).status_code == 200
    assert check() == 0                                                                 # the open editor cannot save any more
    assert S["rita"].patch(f"/api/team/{mo}", json={"role": "member", "all_rooms": False, "rooms": [S["Atlas"].room]}).status_code == 200
    assert check() == 0                                                                 # nor once the room is taken away
    assert S["rita"].patch(f"/api/team/{mo}", json={"all_rooms": True}).status_code == 200
    assert check() == 1


def test_the_audit_log_is_still_intact(ctx):
    actions = {a for (a,) in owner("select distinct action from audit")}
    assert {"staff.added", "staff.role_changed", "staff.rooms_changed", "role.created", "role.changed", "role.deleted",
            "room.staff_added", "room.staff_removed", "room.created", "room.closed", "room.reopened"} <= actions
    assert owner("select audit_verify()") == [(0,)]
