"""How far a folder grant reaches (029_share_reach.sql, 13 Nov 2026, Ram: "as in Notion").

Sharing a file: "This file", "Files in {folder}" (that folder's files, not the folders inside it) or
"Everything in {folder}" (the folder, every folder inside it, and anything added later). Sharing a
folder: "{folder} and everything inside" or "Only files in {folder}". The same reach applies to firm
grants (Share and the Access grid) and to share links to a folder. Every rule is checked through the
API and again at the database, connected as the API's own role. Tests run in order and build on each other.
"""
import os
import re
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest

pytest.importorskip("trustmark")
from fastapi.testclient import TestClient  # noqa: E402

from dataroom import worker  # noqa: E402
from dataroom.api import create_app  # noqa: E402
from dataroom.config import Settings  # noqa: E402
from dataroom.crypto import Master  # noqa: E402
from dataroom.mailer import MemoryMailer  # noqa: E402
from test_pipeline import make_pdf  # noqa: E402
from uploads import done  # noqa: E402

OWNER, APP, WORKER = (os.environ.get(k) for k in ("VDR_OWNER_DSN", "VDR_APP_DSN", "VDR_WORKER_DSN"))
pytestmark = pytest.mark.skipif(not (OWNER and APP and WORKER), reason="set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
HDR = {"x-requested-with": "dataroom"}
S = {}


def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


def number(m: Path) -> int:
    return int(m.name.split("_")[0])


# ------------------------------------------------------------------ the migration changes nothing that exists
def test_existing_grants_are_unchanged_by_the_migration():
    """Build a room with every kind of folder and file entry on the schema before 029, read every
    person's level and Edit on every folder and file, apply 029 (and anything after it), read again."""
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            if number(m) < 29:
                c.execute(m.read_text())
    ids = {}

    def new(key, sql, args=()):
        ids[key] = str(owner(sql + " returning id", args)[0][0])
        return ids[key]

    new("surge", "insert into org (name, domain) values ('Surge Private Equity', 'surge.example')")
    new("north", "insert into org (name, domain) values ('Northgate', 'northgate.example')")
    new("harbor", "insert into org (name, domain) values ('Harbor', 'harbor.example')")
    new("jim", "insert into account (email, name, org_id, is_staff) values ('jim@surge.example', 'Jim', %s, true)", (ids["surge"],))
    for k, org in (("a1", "north"), ("a2", "north"), ("b1", "harbor"), ("b2", "harbor")):
        new(k, "insert into account (email, name, org_id) values (%s, %s, %s)", (f"{k}@{org}.example", k.upper(), ids[org]))
    room = new("room", "insert into room (name, kind) values ('Birch', 'deal')")
    for g in ("A", "B"):
        new(g, "insert into room_group (room_id, name, access_ends_at) values (%s, %s, now() + interval '30 days')", (room, g))
    for k, g in (("a1", "A"), ("a2", "A"), ("b1", "B"), ("b2", "B")):
        owner("insert into membership (group_id, account_id, status, terms_accepted_at) values (%s, %s, 'active', now())", (ids[g], ids[k]))
    tree = [("X", None), ("S", "X"), ("T", "S"), ("Y", None), ("U", "Y"), ("Z", None)]
    for name, parent in tree:
        new(name, "insert into folder (room_id, name, parent_id) values (%s, %s, %s)", (room, name, ids.get(parent)))
    perms = [("X", "A", "view", False, None), ("S", "A", None, False, None), ("T", "A", "view", True, None),
             ("Y", "B", "upload", False, None), ("U", "B", "view", False, "now() - interval '1 day'"), ("Z", "B", "view", True, None)]
    for fo, g, level, edit, ends in perms:
        owner(f"insert into folder_perm (folder_id, group_id, level, can_edit, ends_at) values (%s, %s, %s, %s, {ends or 'null'})",
              (ids[fo], ids[g], level, edit))
    for fo, acc, level, edit in (("S", "a2", "view", True), ("Y", "a1", "view", False), ("X", "b1", "view", False), ("Z", "b2", None, False)):
        owner("insert into folder_person_perm (folder_id, account_id, level, can_edit) values (%s, %s, %s, %s)", (ids[fo], ids[acc], level, edit))
    for name, _ in tree:
        new("f" + name, "insert into file (room_id, folder_id, name, kind, status, uploaded_by) values (%s, %s, %s, 'pdf', 'published', %s)",
            (room, ids[name], name + ".pdf", ids["jim"]))
    owner("insert into file_perm (file_id, account_id, level, hidden) values (%s, %s, null, true)", (ids["fX"], ids["a1"]))
    owner("insert into file_perm (file_id, group_id, level, can_edit) values (%s, %s, 'view', true)", (ids["fS"], ids["B"]))

    def snapshot():
        out = {}
        for k in ("a1", "a2", "b1", "b2"):
            for name, _ in tree:
                out[(k, name)] = owner("""select folder_level_core(%(fo)s, %(a)s, groups_of(%(a)s)), folder_edit_core(%(fo)s, %(a)s, groups_of(%(a)s)),
                                                 file_level_core(%(fi)s, %(a)s, groups_of(%(a)s)), file_edit_core(%(fi)s, %(a)s, groups_of(%(a)s))""",
                                       {"fo": ids[name], "fi": ids["f" + name], "a": ids[k]})[0]
        for g in ("A", "B"):
            for name, _ in tree:
                out[(g, name)] = owner("""select folder_level_core(%(fo)s, null, array[%(g)s]::uuid[]), folder_edit_core(%(fo)s, null, array[%(g)s]::uuid[]),
                                                 (select c.id from folder_chain(%(fo)s) c join folder_perm p on p.folder_id = c.id
                                                   where p.group_id = %(g)s and (p.ends_at is null or p.ends_at > now()) order by c.depth limit 1)""",
                                       {"fo": ids[name], "g": ids[g]})[0]
        return out

    before = snapshot()
    assert before[("a1", "T")][:2] == ("view", True) and before[("a1", "S")][0] is None and before[("a2", "S")][:2] == ("view", True)
    with psycopg.connect(OWNER, autocommit=True) as c:
        for m in MIGRATIONS:
            if number(m) >= 29:
                c.execute(m.read_text())
    assert snapshot() == before
    assert owner("select count(*) from folder_perm where not subfolders")[0][0] == 0
    assert owner("select count(*) from folder_person_perm where not subfolders")[0][0] == 0


# ------------------------------------------------------------------ the room
@pytest.fixture(scope="module")
def ctx(tmp_path_factory, services):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
    owner("insert into org (id, name, domain) values ('00000000-0000-4000-a000-000000000001', 'Surge Private Equity', 'surge.example')")
    for email, name, role in [("jim@surge.example", "Jim Bennett", "admin"), ("amy@surge.example", "Amy Chen", "member"),
                              ("rita@surge.example", "Rita Ortiz", "read_only")]:
        owner("insert into account (email, name, org_id, is_staff, role) values (%s, %s, '00000000-0000-4000-a000-000000000001', true, %s)", (email, name, role))
    tmp = tmp_path_factory.mktemp("reach")
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False, public_url="https://rooms.surgepe.example",
                        convert_dir=str(services["spool"]))
    mailer = MemoryMailer()
    app = create_app(settings, mailer)
    yield SimpleNamespace(app=app, mailer=mailer, settings=settings, tmp=tmp, client=lambda: TestClient(app, headers=HDR))
    app.state.db.close()


def code_for(ctx, email):
    return re.search(r"\b(\d{6})\b", [m for m in ctx.mailer.sent if m[0] == email][-1][2]).group(1)


def sign_in(ctx, email):
    c = ctx.client()
    c.post("/api/auth/start", json={"email": email})
    assert c.post("/api/auth/verify", json={"email": email, "code": code_for(ctx, email)}).status_code == 200
    return c


def accept_terms(c):
    for inv in c.get("/api/me").json()["invitations"]:
        assert c.post(f"/api/groups/{inv['group_id']}/accept-terms").status_code == 200


def run_worker(ctx):
    while worker.run_once(WORKER, ctx.app.state.store, Master(ctx.settings.master_key), ctx.settings.mark_key):
        pass


def acc_id(email):
    return str(owner("select id from account where email = %s", (email,))[0][0])


def room_of(client):
    r = client.get(f"/api/rooms/{S['room']}")
    return r.json() if r.status_code == 200 else {"folders": [], "files": []}


def files_of(client):
    return {f["name"] for f in room_of(client)["files"]}


def folders_of(client):
    return {f["name"] for f in room_of(client)["folders"]}


def add_file(ctx, folder, name):
    jim = S["jim"]
    up = done(jim, jim.post(f"/api/folders/{S[folder]}/files", files={"file": (name, make_pdf(ctx.tmp / name, pages=1).read_bytes(), "application/pdf")}))
    S[name] = up["id"]
    assert jim.post(f"/api/files/{S[name]}/publish").status_code == 200
    return up["id"]


def as_app(email):
    """A connection as the API's own role, signed in as this person (row-level security applies)."""
    c = psycopg.connect(APP)
    c.execute("set search_path = vdr, public")
    c.execute("select set_config('vdr.account_id', %s, false)", (acc_id(email),))
    return c


def db_view(email):
    """What the database itself lets this person list, and which files it lets them open."""
    with as_app(email) as c:
        folders = {r[0] for r in c.execute("select name from folder")}
        files = {r[0] for r in c.execute("select name from file")}
        opens = {}
        for name in ("CIM.pdf", "Pack.pdf", "Sep.pdf"):
            try:
                with c.transaction():
                    c.execute("select * from open_document(%s)", (S[name],))
                opens[name] = True
            except psycopg.errors.InsufficientPrivilege:
                opens[name] = False
        c.rollback()                              # leave no visit behind
    return folders, files, opens


def test_setup(ctx):
    jim = S["jim"] = sign_in(ctx, "jim@surge.example")
    S["amy"] = sign_in(ctx, "amy@surge.example")
    S["rita"] = sign_in(ctx, "rita@surge.example")
    S["room"] = jim.post("/api/rooms", json={"name": "Project Birch", "kind": "deal"}).json()["id"]
    S["fin"] = {f["name"]: f["id"] for f in jim.get(f"/api/rooms/{S['room']}").json()["folders"]}["Financials"]
    S["mon"] = jim.post(f"/api/rooms/{S['room']}/folders", json={"name": "Monthly", "parent_id": S["fin"]}).json()["id"]
    S["y25"] = jim.post(f"/api/rooms/{S['room']}/folders", json={"name": "2025", "parent_id": S["mon"]}).json()["id"]
    S["Lenders"] = jim.post(f"/api/rooms/{S['room']}/groups", json={"name": "Lenders", "days": 30}).json()["id"]
    jim.post(f"/api/groups/{S['Lenders']}/members", json={"email": "jane@northgate.example"})
    S["jane"] = sign_in(ctx, "jane@northgate.example")
    accept_terms(S["jane"])
    add_file(ctx, "fin", "CIM.pdf")
    add_file(ctx, "mon", "Pack.pdf")
    add_file(ctx, "y25", "Sep.pdf")
    run_worker(ctx)
    assert files_of(S["jane"]) == set()


# ------------------------------------------------------------------ from a file: the three scopes
def test_files_in_a_folder_from_a_file_by_email(ctx):
    jim = S["jim"]
    r = jim.post(f"/api/files/{S['CIM.pdf']}/share/email", json={"email": "olga@harbor.example", "scope": "folder_only"})
    assert r.status_code == 200, r.text
    S["olga"] = sign_in(ctx, "olga@harbor.example")
    accept_terms(S["olga"])
    assert files_of(S["olga"]) == {"CIM.pdf"} and folders_of(S["olga"]) == {"Financials"}
    assert S["olga"].post(f"/api/files/{S['CIM.pdf']}/open").status_code == 200
    for name in ("Pack.pdf", "Sep.pdf"):
        assert S["olga"].post(f"/api/files/{S[name]}/open").status_code in (403, 404)
    assert owner("select subfolders from folder_person_perm where folder_id = %s and account_id = %s", (S["fin"], acc_id("olga@harbor.example")))[0][0] is False
    mail = [m for m in ctx.mailer.sent if m[0] == "olga@harbor.example" and "shared" in m[1]][-1]
    assert "the files in Financials" in mail[1]
    a = owner("select detail from audit where action = 'access.person' and detail->>'email' = 'olga@harbor.example'")[-1][0]
    assert a["scope"] == "folder_only" and a["subfolders"] is False and a["folder"] == "Financials"


def test_everything_in_a_folder_from_a_file_by_email(ctx):
    r = S["jim"].post(f"/api/files/{S['CIM.pdf']}/share/email", json={"email": "pete@keel.example", "scope": "folder"})
    assert r.status_code == 200, r.text
    S["pete"] = sign_in(ctx, "pete@keel.example")
    accept_terms(S["pete"])
    assert files_of(S["pete"]) == {"CIM.pdf", "Pack.pdf", "Sep.pdf"} and folders_of(S["pete"]) == {"Financials", "Monthly", "2025"}
    for name in ("CIM.pdf", "Pack.pdf", "Sep.pdf"):
        assert S["pete"].post(f"/api/files/{S[name]}/open").status_code == 200
    a = owner("select detail from audit where action = 'access.person' and detail->>'email' = 'pete@keel.example'")[-1][0]
    assert a["scope"] == "folder" and a["subfolders"] is True


def test_the_database_decides_the_reach(ctx):
    folders, files, opens = db_view("olga@harbor.example")
    assert folders == {"Financials"} and files == {"CIM.pdf"}
    assert opens == {"CIM.pdf": True, "Pack.pdf": False, "Sep.pdf": False}
    folders, files, opens = db_view("pete@keel.example")
    assert folders == {"Financials", "Monthly", "2025"} and files == {"CIM.pdf", "Pack.pdf", "Sep.pdf"} and all(opens.values())
    with as_app("olga@harbor.example") as c:
        assert c.execute("select can_view(%s), can_view(%s), can_view(%s)", (S["fin"], S["mon"], S["y25"])).fetchone() == (True, False, False)
        assert c.execute("select my_level(%s), my_level(%s)", (S["fin"], S["mon"])).fetchone() == ("view", None)


def test_files_added_later(ctx):
    add_file(ctx, "fin", "Addendum.pdf")          # in the folder itself: covered either way
    add_file(ctx, "mon", "October.pdf")           # in a folder inside it: only "everything"
    S["board"] = S["jim"].post(f"/api/rooms/{S['room']}/folders", json={"name": "Board", "parent_id": S["fin"]}).json()["id"]
    add_file(ctx, "board", "Minutes.pdf")         # in a folder made later inside it: only "everything"
    run_worker(ctx)
    assert files_of(S["olga"]) == {"CIM.pdf", "Addendum.pdf"} and folders_of(S["olga"]) == {"Financials"}
    assert S["olga"].post(f"/api/files/{S['Addendum.pdf']}/open").status_code == 200
    for name in ("October.pdf", "Minutes.pdf"):
        assert S["olga"].post(f"/api/files/{S[name]}/open").status_code in (403, 404)
    assert files_of(S["pete"]) == {"CIM.pdf", "Addendum.pdf", "Pack.pdf", "Sep.pdf", "October.pdf", "Minutes.pdf"}
    assert "Board" in folders_of(S["pete"])
    with as_app("olga@harbor.example") as c:
        assert {r[0] for r in c.execute("select name from file")} == {"CIM.pdf", "Addendum.pdf"}
        assert c.execute("select count(*) from folder where id = %s", (S["board"],)).fetchone()[0] == 0


# ------------------------------------------------------------------ firm grants, the Access grid, overrides
def test_a_firm_given_files_only_and_the_subfolder_override(ctx):
    jim, jane = S["jim"], S["jane"]
    assert jim.put(f"/api/folders/{S['fin']}/perms/{S['Lenders']}", json={"level": "view", "subfolders": False}).status_code == 200
    assert files_of(jane) == {"CIM.pdf", "Addendum.pdf"} and folders_of(jane) == {"Financials"}
    room = jim.get(f"/api/rooms/{S['room']}").json()
    assert {"folder_id": S["fin"], "group_id": S["Lenders"], "level": "view", "subfolders": False} in room["perms"]
    eff = {(e["folder_id"], e["group_id"]): e for e in room["effective"]}
    assert eff[(S["fin"], S["Lenders"])]["level"] == "view"
    assert eff[(S["mon"], S["Lenders"])]["level"] is None and eff[(S["mon"], S["Lenders"])]["inherit"] is None
    a = owner("select detail from audit where action = 'access.changed' order by at desc limit 1")[0][0]
    assert a["subfolders"] is False and a["level"] == "view"

    # a level change from the grid keeps the reach; No access always reaches down
    jim.put(f"/api/folders/{S['fin']}/perms/{S['Lenders']}", json={"level": "edit"})
    assert owner("select can_edit, subfolders from folder_perm where folder_id = %s and group_id = %s", (S["fin"], S["Lenders"]))[0] == (True, False)
    jim.put(f"/api/folders/{S['fin']}/perms/{S['Lenders']}", json={"level": "view"})

    # an entry on a folder inside still opens it: 2025 for the firm, and the files in it
    jim.put(f"/api/folders/{S['y25']}/perms/{S['Lenders']}", json={"level": "view"})
    assert files_of(jane) == {"CIM.pdf", "Addendum.pdf", "Sep.pdf"} and "Pack.pdf" not in files_of(jane)
    assert {f["name"]: f["parent_id"] for f in room_of(jane)["folders"]}["2025"] is None    # at the top: Monthly's name never shows
    folders, files, opens = db_view("jane@northgate.example")
    assert files == {"CIM.pdf", "Addendum.pdf", "Sep.pdf"} and opens == {"CIM.pdf": True, "Pack.pdf": False, "Sep.pdf": True}
    jim.put(f"/api/folders/{S['y25']}/perms/{S['Lenders']}", json={"level": None})

    # "everything" with No access on a folder inside: the override still wins
    jim.put(f"/api/folders/{S['fin']}/perms/{S['Lenders']}", json={"level": "view", "subfolders": True})
    assert {"Pack.pdf", "Sep.pdf", "October.pdf"} <= files_of(jane)
    jim.put(f"/api/folders/{S['mon']}/perms/{S['Lenders']}", json={"level": "none"})
    assert files_of(jane) == {"CIM.pdf", "Addendum.pdf", "Minutes.pdf"}
    eff = {(e["folder_id"], e["group_id"]): e for e in jim.get(f"/api/rooms/{S['room']}").json()["effective"]}
    assert eff[(S["mon"], S["Lenders"])]["inherit"] == "view"                       # what "Same as Financials" gives back
    share = jim.get(f"/api/folders/{S['mon']}/share").json()
    assert [g["name"] for g in share["removed_here"]] == ["Lenders"]
    # the same No access under a files-only grant is not "removed here": nothing came from above
    jim.put(f"/api/folders/{S['fin']}/perms/{S['Lenders']}", json={"level": "view", "subfolders": False})
    assert jim.get(f"/api/folders/{S['mon']}/share").json()["removed_here"] == []
    jim.put(f"/api/folders/{S['mon']}/perms/{S['Lenders']}", json={"level": None})
    assert files_of(jane) == {"CIM.pdf", "Addendum.pdf"}


def test_a_person_override_inside_a_files_only_grant(ctx):
    jim = S["jim"]
    olga = acc_id("olga@harbor.example")
    assert jim.put(f"/api/folders/{S['mon']}/people/{olga}", json={"level": "view"}).status_code == 200
    assert files_of(S["olga"]) == {"CIM.pdf", "Addendum.pdf", "Pack.pdf", "October.pdf", "Sep.pdf"}   # Monthly and what is inside it
    jim.put(f"/api/folders/{S['mon']}/people/{olga}", json={"level": "view", "subfolders": False})
    assert files_of(S["olga"]) == {"CIM.pdf", "Addendum.pdf", "Pack.pdf", "October.pdf"}
    a = owner("select detail from audit where action = 'access.person' order by at desc limit 1")[0][0]
    assert a["subfolders"] is False
    jim.put(f"/api/folders/{S['mon']}/people/{olga}", json={"level": None})
    assert files_of(S["olga"]) == {"CIM.pdf", "Addendum.pdf"}


def test_share_payloads_show_the_reach(ctx):
    jim = S["jim"]
    share = jim.get(f"/api/files/{S['CIM.pdf']}/share").json()
    lenders = next(g for g in share["groups"] if g["id"] == S["Lenders"])
    assert lenders["from_folder"] == "Financials" and lenders["from_subfolders"] is False
    by = {p["email"]: p for p in share["folder_people"]}
    assert by["olga@harbor.example"]["from_subfolders"] is False and by["olga@harbor.example"]["from_folder"] == "Financials"
    assert by["pete@keel.example"]["from_subfolders"] is True
    # a file in a folder inside: neither the firm nor Olga reaches it; Pete does, from Financials
    share = jim.get(f"/api/files/{S['Pack.pdf']}/share").json()
    assert next(g for g in share["groups"] if g["id"] == S["Lenders"])["level"] is None
    assert {p["email"] for p in share["folder_people"]} == {"pete@keel.example"}
    fshare = jim.get(f"/api/folders/{S['fin']}/share").json()
    row = next(g for g in fshare["groups"] if g["id"] == S["Lenders"])
    assert row["subfolders"] is False and row["from"] is None
    people = {p["email"]: p for p in fshare["people"]}
    assert people["olga@harbor.example"]["subfolders"] is False and people["pete@keel.example"]["subfolders"] is True
    # inside, the files-only grants are simply not there
    mshare = jim.get(f"/api/folders/{S['mon']}/share").json()
    assert all(g["id"] != S["Lenders"] for g in mshare["groups"])
    assert {p["email"] for p in mshare["people"]} == {"pete@keel.example"}


def test_folder_share_by_email_files_only(ctx):
    r = S["jim"].post(f"/api/folders/{S['mon']}/share/email", json={"email": "ann@delta.example", "subfolders": False})
    assert r.status_code == 200, r.text
    S["ann"] = sign_in(ctx, "ann@delta.example")
    accept_terms(S["ann"])
    assert files_of(S["ann"]) == {"Pack.pdf", "October.pdf"} and folders_of(S["ann"]) == {"Monthly"}
    assert S["ann"].post(f"/api/files/{S['Sep.pdf']}/open").status_code in (403, 404)
    mail = [m for m in ctx.mailer.sent if m[0] == "ann@delta.example" and "shared" in m[1]][-1]
    assert "the files in Monthly" in mail[1]


# ------------------------------------------------------------------ the API's refusals
def test_scopes_and_refusals(ctx):
    jim, rita, amy = S["jim"], S["rita"], S["amy"]
    r = jim.post(f"/api/files/{S['CIM.pdf']}/share/email", json={"email": "x@zeta.example", "scope": "everything"})
    assert r.status_code == 400 and r.json()["detail"] == "Unknown scope"
    for scope in ("file", "folder_only", "folder"):
        assert rita.post(f"/api/files/{S['CIM.pdf']}/share/email", json={"email": "x@zeta.example", "scope": scope}).status_code == 403
    # a role that may share single files but not change who can see what: files only needs the same as everything
    owner("insert into staff_role (id, name, perms) values ('file_sharer', 'Shares files', array['files.share', 'people.invite'])")
    owner("update account set role = 'file_sharer' where email = 'amy@surge.example'")
    try:
        assert amy.post(f"/api/files/{S['CIM.pdf']}/share/email", json={"email": "y@zeta.example", "scope": "file"}).status_code == 200
        for scope in ("folder_only", "folder"):
            r = amy.post(f"/api/files/{S['CIM.pdf']}/share/email", json={"email": "z@zeta.example", "scope": scope})
            assert r.status_code == 403, (scope, r.text)
        r = amy.put(f"/api/folders/{S['fin']}/perms/{S['Lenders']}", json={"level": "view", "subfolders": True})
        assert r.status_code == 403
        r = amy.post(f"/api/folders/{S['fin']}/share/email", json={"email": "z@zeta.example", "subfolders": False})
        assert r.status_code == 403
    finally:
        owner("update account set role = 'member' where email = 'amy@surge.example'")
    # the database refuses the same to that role, connected as the API's own role
    owner("update account set role = 'file_sharer' where email = 'amy@surge.example'")
    try:
        with as_app("amy@surge.example") as c:
            assert c.execute("update folder_perm set subfolders = true where folder_id = %s and group_id = %s returning 1", (S["fin"], S["Lenders"])).fetchall() == []
            assert c.execute("update folder_person_perm set subfolders = true where folder_id = %s returning 1", (S["fin"],)).fetchall() == []
    finally:
        owner("update account set role = 'member' where email = 'amy@surge.example'")
    # outside people cannot touch the reach at all
    with as_app("jane@northgate.example") as c:
        assert c.execute("update folder_perm set subfolders = true returning 1").fetchall() == []
        assert c.execute("update folder_person_perm set subfolders = true returning 1").fetchall() == []
    assert owner("select subfolders from folder_perm where folder_id = %s and group_id = %s", (S["fin"], S["Lenders"]))[0][0] is False


# ------------------------------------------------------------------ share links to a folder
def test_a_files_only_link_to_a_folder(ctx):
    jim = S["jim"]
    r = jim.post("/api/links", json={"file_id": S["CIM.pdf"], "subfolders": False})
    assert r.status_code == 400
    r = jim.post("/api/links", json={"folder_id": S["fin"], "audience": "domain", "domain": "quay.example", "subfolders": False})
    assert r.status_code == 200, r.text
    S["link"], token = r.json()["id"], r.json()["url"].split("#/l/")[1]
    owner("delete from link_attempt")
    c = ctx.client()
    c.post(f"/api/l/{token}/start", json={"email": "lee@quay.example"})
    assert c.post(f"/api/l/{token}/verify", json={"email": "lee@quay.example", "code": code_for(ctx, "lee@quay.example")}).status_code == 200
    accept_terms(c)
    S["lee"] = c
    assert files_of(c) == {"CIM.pdf", "Addendum.pdf"}
    links = jim.get(f"/api/links?folder_id={S['fin']}").json()["links"]
    assert links[0]["subfolders"] is False
    assert owner("select subfolders from folder_person_perm where link_id = %s", (S["link"],))[0][0] is False
    created = owner("select detail from audit where action = 'link.created' and detail->>'link' = %s", (S["link"],))[0][0]
    assert created["subfolders"] is False
    # widening the link moves what it gave
    assert jim.patch(f"/api/links/{S['link']}", json={"subfolders": True}).status_code == 200
    assert {"Pack.pdf", "Sep.pdf", "Minutes.pdf"} <= files_of(c)
    ch = owner("select detail from audit where action = 'link.changed' and detail->>'link' = %s", (S["link"],))[-1][0]
    assert ch["changes"]["subfolders"] == {"from": False, "to": True, "people": 1} and ch["changed_by"] == "Jim Bennett"
    assert jim.patch(f"/api/links/{S['link']}", json={"subfolders": False}).status_code == 200
    assert files_of(c) == {"CIM.pdf", "Addendum.pdf"}
    # off and back on: the entry comes back with the link's reach
    jim.patch(f"/api/links/{S['link']}", json={"off": True})
    assert files_of(c) == set()
    jim.patch(f"/api/links/{S['link']}", json={"off": False})
    assert files_of(c) == {"CIM.pdf", "Addendum.pdf"}
    # a file link has no reach to change
    fl = jim.post("/api/links", json={"file_id": S["CIM.pdf"]}).json()["id"]
    assert jim.patch(f"/api/links/{fl}", json={"subfolders": False}).status_code == 400
    # Read only staff cannot change a link's reach
    assert S["rita"].patch(f"/api/links/{S['link']}", json={"subfolders": True}).status_code == 403


def test_a_link_for_everything_is_not_skipped_by_a_files_only_grant(ctx):
    """Jane's firm has Financials for its files only. An "everything" link to Financials still gives her the
    folders inside: having the folder's files is not having as much as the link gives."""
    jim, jane = S["jim"], S["jane"]
    assert files_of(jane) == {"CIM.pdf", "Addendum.pdf"}
    r = jim.post("/api/links", json={"folder_id": S["fin"], "audience": "domain", "domain": "northgate.example"})
    lid, token = r.json()["id"], r.json()["url"].split("#/l/")[1]
    owner("delete from link_attempt")
    r = jane.post(f"/api/l/{token}/claim")
    assert r.status_code == 200, r.text
    assert {"Pack.pdf", "Sep.pdf", "Minutes.pdf"} <= files_of(jane)
    assert owner("select granted from share_link_use where link_id = %s", (lid,))[0][0] is True
    # Pete already has everything in Financials: a files-only link gives him nothing new
    r = jim.post("/api/links", json={"folder_id": S["fin"], "audience": "domain", "domain": "keel.example", "subfolders": False})
    lid2, token2 = r.json()["id"], r.json()["url"].split("#/l/")[1]
    owner("delete from link_attempt")
    assert S["pete"].post(f"/api/l/{token2}/claim").status_code == 200
    assert owner("select granted from share_link_use where link_id = %s", (lid2,))[0][0] is False


# ------------------------------------------------------------------ portfolio company uploads
def test_a_portfolio_company_given_its_upload_folder_for_files_only(ctx):
    jim = S["jim"]
    room = jim.post("/api/rooms", json={"name": "Keel Co", "kind": "portfolio"}).json()["id"]
    inbox = next(f["id"] for f in jim.get(f"/api/rooms/{room}").json()["folders"] if f["name"] == "Reports to Surge")
    g = jim.post(f"/api/rooms/{room}/groups", json={"name": "Keel", "days": 30}).json()["id"]
    jim.post(f"/api/groups/{g}/members", json={"email": "cfo@keelco.example"})
    cfo = sign_in(ctx, "cfo@keelco.example")
    accept_terms(cfo)
    jim.put(f"/api/folders/{inbox}/perms/{g}", json={"level": "upload", "subfolders": False})
    with as_app("cfo@keelco.example") as c:
        assert str(c.execute("select upload_target(%s)", (inbox,)).fetchone()[0]) == inbox      # no month folder it could not upload to
        c.rollback()
    jim.put(f"/api/folders/{inbox}/perms/{g}", json={"level": "upload", "subfolders": True})
    with as_app("cfo@keelco.example") as c:
        sub = str(c.execute("select upload_target(%s)", (inbox,)).fetchone()[0])
        assert sub != inbox and c.execute("select can_upload(%s)", (sub,)).fetchone()[0] is True
        c.rollback()
