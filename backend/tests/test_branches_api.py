"""Package I, the branch API (dataroom/branches_api.py, migrations 048 and 049; contract docs/BRANCH_API.md),
driven over HTTP as the screens drive it.

People: Jim (Surge, Deal lead: every permission), Kim (Surge, Deal lead, the second person for follow main),
Rosa (Surge, a role that manages branches only, working only in Willow), Ruth (Surge, Read only), Ada
(Surge, Admin, for the hard remove); Dana (Northgate) and Priya and Marcus (Halcyon), all in Willow's
Bidders group. Harbor is a second room Rosa does not work in.

What is shown: outside people get nothing from any route; another room is 404; a role without the
permission is 403 with the reason; the tree (a child waits for its parent and is drawn on its version);
who is on which line (a person set apart from their firm, a firm moved); freeze and end date; follow main
needs a second person and never the asker; edits need no approval; publish waits for the build; View as
is the staff member's own visit and copy, nothing of any recipient; the version history records every
change (and only adds), with restore, undo and names, restore and undo making a draft; see-through is
for the permission's holders only and every look is in the history; and the layer hash agrees with
Package F's formula."""
import hashlib
import json
import os
import re
import uuid
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient

OWNER, APP, WORKER = (os.environ.get(k) for k in ("VDR_OWNER_DSN", "VDR_APP_DSN", "VDR_WORKER_DSN"))
pytestmark = pytest.mark.skipif(not (OWNER and APP and WORKER), reason="set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
HDR = {"x-requested-with": "dataroom"}
S: dict = {}
LINE1 = [0.05, 0.08, 0.8, 0.05]          # a box over line 1 of a test page (make_pdf: 16 pt lines from y = 700)


def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


def worker(sql, args=()):
    with psycopg.connect(WORKER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


def count(sql, args=()):
    return owner(sql, args)[0][0]


@pytest.fixture(scope="module")
def ctx(tmp_path_factory, services):
    from dataroom.api import create_app
    from dataroom.config import Settings
    from dataroom.mailer import MemoryMailer
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
    S.clear()
    surge = owner("insert into org (name, domain) values ('Surge Private Equity', 'surge.example') returning id")[0][0]
    for o in ("Northgate", "Halcyon"):
        S["o_" + o.lower()] = str(owner("insert into org (name, domain) values (%s, %s) returning id", (o, o.lower() + ".example"))[0][0])
    owner("insert into staff_role (id, name, perms) values ('brancher', 'Brancher', array['branches.manage'])")
    for n, role, everywhere in [("jim", "deal_lead", True), ("kim", "deal_lead", True), ("rosa", "brancher", False),
                                ("ruth", "read_only", True), ("ada", "admin", True)]:
        S["id_" + n] = str(owner("""insert into account (email, name, org_id, is_staff, role, all_rooms)
                                    values (%s, %s, %s, true, %s, %s) returning id""",
                                 (f"{n}@surge.example", n.capitalize(), surge, role, everywhere))[0][0])
    tmp = tmp_path_factory.mktemp("branches-api")
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False, convert_dir=str(services["spool"]))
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


def upload(ctx, client, folder, name, data):
    from uploads import settle
    r = client.post(f"/api/folders/{folder}/files", files={"file": (name, data, "application/pdf")}).json()
    settle(ctx.app)
    assert client.get(f"/api/uploads/{r['upload_id']}").json()["stage"] == "ready"
    assert client.post(f"/api/files/{r['id']}/publish").status_code == 200
    return r["id"]


def build(state, clean=True):
    """What Package F's builder does for a draft: a rendition of exactly its recipe (planted here)."""
    fid, base, layers = owner("select file_id, base_version, layers from branch_state where id = %s", (state,))[0]
    rid = str(uuid.uuid4())
    owner("""insert into rendition (id, file_id, base_version, content_key, layers, engine, status, pages, verify_report,
                                    blob_key, blob_wrapped, blob_aad, blob_at, ready_at)
             values (%s, %s, %s, %s, %s, 'test-engine', 'ready', 3, %s, %s, '\\x01', 'aad', now(), now())""",
          (rid, fid, base, os.urandom(32), layers, psycopg.types.json.Jsonb({"clean": clean}), f"renditions/{rid}.pdf"))
    worker("update branch_state set rendition_id = %s where id = %s", (rid, state))
    return rid


def built_and_published(client, state):
    build(state)
    r = client.post(f"/api/branch-states/{state}/publish")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "live"
    return r.json()


def history(client, branch):
    r = client.get(f"/api/branches/{branch}/history")
    assert r.status_code == 200, r.text
    return r.json()["entries"]


def refused(r, status, reason, detail=None):
    assert r.status_code == status, r.text
    assert r.json()["reason"] == reason, r.text
    if detail:
        assert detail in r.json()["detail"], r.text


# ======================================================================================= setup
def test_setup(ctx):
    from test_pipeline import make_pdf
    for n in ("jim", "kim", "rosa", "ruth", "ada"):
        S[n] = sign_in(ctx, f"{n}@surge.example")
    jim = S["jim"]
    S["room"] = jim.post("/api/rooms", json={"name": "Willow", "kind": "deal"}).json()["id"]
    S["fin"] = {x["name"]: x["id"] for x in jim.get(f"/api/rooms/{S['room']}").json()["folders"]}["Financials"]
    g = jim.post(f"/api/rooms/{S['room']}/groups", json={"name": "Bidders", "days": 30}).json()["id"]
    jim.put(f"/api/folders/{S['fin']}/perms/{g}", json={"level": "view"})
    for email in ("dana@northgate.example", "priya@halcyon.example", "marcus@halcyon.example"):
        jim.post(f"/api/groups/{g}/members", json={"email": email})
    owner("update account set org_id = %s where email = 'dana@northgate.example'", (S["o_northgate"],))
    owner("update account set org_id = %s where email in ('priya@halcyon.example', 'marcus@halcyon.example')", (S["o_halcyon"],))
    for n, email in (("dana", "dana@northgate.example"), ("priya", "priya@halcyon.example"), ("marcus", "marcus@halcyon.example")):
        S[n] = sign_in(ctx, email)
        for inv in S[n].get("/api/me").json()["invitations"]:
            S[n].post(f"/api/groups/{inv['group_id']}/accept-terms")
        S["id_" + n] = str(owner("select id from account where email = %s", (email,))[0][0])
    owner("insert into room_staff (room_id, account_id) values (%s, %s)", (S["room"], S["id_rosa"]))
    S["cim"] = upload(ctx, jim, S["fin"], "CIM.pdf", make_pdf(ctx.tmp / "cim.pdf", pages=3).read_bytes())
    harbor = jim.post("/api/rooms", json={"name": "Harbor", "kind": "deal"}).json()["id"]
    hfin = {x["name"]: x["id"] for x in jim.get(f"/api/rooms/{harbor}").json()["folders"]}["Financials"]
    S["hcim"] = upload(ctx, jim, hfin, "Harbor CIM.pdf", make_pdf(ctx.tmp / "hcim.pdf", pages=2).read_bytes())
    body = jim.get(f"/api/files/{S['cim']}/branches").json()
    assert body["branches"] == [] and body["main"]["people"] == 3


# ======================================================================================= permissions
def test_the_see_through_permission_and_who_holds_it():
    every = owner("select grantable_perms()")[0][0]
    assert every.index("files.see_through") == every.index("files.redact") + 1 and "branches.see_through" not in every
    roles = dict(owner("select id, perms from staff_role"))
    for r in ("admin", "deal_lead", "member"):                          # roles that can redact got it from 050
        assert "files.see_through" in roles[r]
    assert "files.see_through" not in roles["read_only"] and "files.see_through" not in roles["brancher"]
    from dataroom import api, settings_api
    assert settings_api.PERMS == every
    assert api.PERM_MSG["files.see_through"] == "Your role cannot see through redactions"


def test_outside_people_get_nothing_another_room_is_not_found_and_roles_are_checked(ctx):
    cim, hcim = S["cim"], S["hcim"]
    for who in ("dana", "priya"):
        assert S[who].get(f"/api/files/{cim}/branches").status_code == 403
        assert S[who].post(f"/api/files/{cim}/branches", json={"name": "x"}).status_code == 403
        assert S[who].get(f"/api/rooms/{S['room']}/lines").status_code == 403
    refused(S["rosa"].get(f"/api/files/{hcim}/branches"), 404, "not_found")             # not her room
    refused(S["rosa"].post(f"/api/files/{hcim}/branches", json={"name": "x"}), 404, "not_found")
    assert S["ruth"].get(f"/api/files/{cim}/branches").status_code == 200              # reading: work in the room
    refused(S["ruth"].post(f"/api/files/{cim}/branches", json={"name": "Ruth's"}), 403, "forbidden", "cannot manage branches")
    refused(S["jim"].get(f"/api/branches/{uuid.uuid4()}"), 404, "not_found")
    refused(S["jim"].get("/api/branches/not-a-uuid"), 404, "not_found")
    assert ctx.client().get(f"/api/files/{cim}/branches").status_code == 401


# ======================================================================================= making branches
def test_a_branch_for_a_firm_with_a_redaction_is_a_draft_until_built_and_published():
    rosa = S["rosa"]
    r = rosa.post(f"/api/files/{S['cim']}/branches", json={
        "audience": [{"org_id": S["o_northgate"]}], "reason": "Round 1",
        "layer": {"name": "Customer terms", "reason": "Customer data", "marks": [{"page": 1, "box": LINE1}]}})
    assert r.status_code == 201, r.text
    b, d = r.json()["branch"], r.json()["draft"]
    S["fs"], S["fs_d1"] = b["id"], d["id"]
    assert b["name"] == "Northgate"                                           # named after who it is for
    assert b["firms"] == [{"org_id": S["o_northgate"], "name": "Northgate"}]
    assert b["state"] == "being_prepared" and b["live"] is None
    assert d["status"] == "draft" and d["blockers"] == ["preparing"] and not d["publishable"]
    refused(rosa.post(f"/api/branch-states/{d['id']}/publish"), 409, "preparing")
    # the layer is anchored on the base version's words, and the mark keeps where it was drawn
    payload = owner("select l.payload from file_layer l join branch_layer bl on bl.layer_id = l.id where bl.branch_id = %s", (S["fs"],))[0][0]
    (m,) = payload["marks"]
    assert m["anchor"]["kind"] == "text" and "line 1" in m["anchor"]["quote"] and m["boxes"][0][0] == 1
    live = built_and_published(rosa, d["id"])
    assert live["published"]["by"]["name"] == "Rosa"
    b = rosa.get(f"/api/branches/{S['fs']}").json()
    assert b["state"] == "up_to_date" and b["live"]["id"] == d["id"]
    rosa.patch(f"/api/branches/{S['fs']}", json={"name": "Financial sponsors"})


def test_edits_need_no_approval_and_there_is_no_approval_route():
    st = S["jim"].get(f"/api/branch-states/{S['fs_d1']}").json()
    assert "needs_approval" not in st["blockers"] and st["status"] == "live"
    for path in (f"/api/branch-edits/{uuid.uuid4()}/approve", f"/api/branch-edits/{uuid.uuid4()}/send-back"):
        assert S["jim"].post(path).status_code in (404, 405)
    assert S["jim"].put(f"/api/branches/{S['fs']}/layers/{uuid.uuid4()}", json={"on": False}).status_code in (404, 405)
    b = S["jim"].get(f"/api/branches/{S['fs']}").json()
    assert "edit_to_approve" not in b["flags"]


def test_the_tree_a_child_waits_for_its_parent_and_is_drawn_on_its_version():
    jim = S["jim"]
    sb = jim.post(f"/api/files/{S['cim']}/branches", json={"name": "Strategic buyers", "audience": [{"org_id": S["o_halcyon"]}]})
    assert sb.status_code == 201
    S["sb"] = sb.json()["branch"]["id"]
    # Priya set apart from her firm onto a child of Strategic buyers, before the parent has anything live
    r = jim.post(f"/api/files/{S['cim']}/branches", json={"name": "Priya", "starts_from": S["sb"], "audience": [{"account_id": S["id_priya"]}],
                                                          "layer": {"marks": [{"page": 2, "box": LINE1}]}})
    refused(r, 409, "parent", "nothing live yet")
    assert not [b for b in jim.get(f"/api/files/{S['cim']}/branches").json()["branches"] if b["name"] == "Priya"]   # all or nothing
    d = jim.post(f"/api/branches/{S['sb']}/draft")
    assert d.status_code == 201, d.text
    built_and_published(jim, d.json()["id"])
    r = jim.post(f"/api/files/{S['cim']}/branches", json={"name": "Priya", "starts_from": S["sb"], "audience": [{"account_id": S["id_priya"]}],
                                                          "layer": {"marks": [{"page": 2, "box": LINE1}]}})
    assert r.status_code == 201, r.text
    S["pb"] = r.json()["branch"]["id"]
    assert r.json()["branch"]["parent_id"] == S["sb"] and r.json()["branch"]["depth"] == 2   # a root is 1
    built_and_published(jim, r.json()["draft"]["id"])
    tree = [b["name"] for b in jim.get(f"/api/files/{S['cim']}/branches").json()["branches"]]
    assert tree == ["Financial sponsors", "Strategic buyers", "Priya"]                  # each root, then its children
    detail = jim.get(f"/api/branches/{S['pb']}").json()
    assert detail["parent"]["name"] == "Strategic buyers"


def test_who_is_on_which_line_and_a_person_set_apart_from_their_firm():
    lines = S["jim"].get(f"/api/files/{S['cim']}/lines").json()
    by = {p["name"]: p for p in lines["people"]}
    assert by["Priya"]["line"]["name"] == "Priya" and by["Priya"]["set_apart"] and by["Priya"]["via"] == "person"
    assert by["Marcus"]["line"]["name"] == "Strategic buyers" and by["Marcus"]["via"] == "firm"
    assert by["Dana"]["line"]["name"] == "Financial sponsors"
    firms = {f["name"]: f for f in lines["firms"]}
    assert firms["Halcyon"]["line"]["name"] == "Strategic buyers" and firms["Halcyon"]["mixed"]
    # Marcus moved to main on his own; the firm stays
    r = S["rosa"].put(f"/api/files/{S['cim']}/lines", json={"account_id": S["id_marcus"], "line": None})
    assert r.status_code == 200, r.text
    by = {p["name"]: p for p in r.json()["people"]}
    assert by["Marcus"]["line"]["id"] is None and by["Marcus"]["set_apart"]
    # back with the firm: his own entry goes, he is not set apart
    r = S["rosa"].put(f"/api/files/{S['cim']}/lines", json={"account_id": S["id_marcus"], "clear": True})
    by = {p["name"]: p for p in r.json()["people"]}
    assert by["Marcus"]["line"]["name"] == "Strategic buyers" and not by["Marcus"]["set_apart"]
    refused(S["ruth"].put(f"/api/files/{S['cim']}/lines", json={"account_id": S["id_marcus"], "line": None}), 403, "forbidden")
    grid = S["jim"].get(f"/api/rooms/{S['room']}/lines?by=person").json()
    cells = {col["name"]: cell for col, cell in zip(grid["columns"], grid["rows"][0]["cells"])}
    assert cells["Dana"]["label"] == "Financial sponsors" and cells["Priya"]["label"] == "Priya"


def test_freeze_and_end_date():
    rosa = S["rosa"]
    assert rosa.put(f"/api/branches/{S['fs']}/freeze", json={"on": True}).json()["state"] == "frozen"
    refused(rosa.post(f"/api/branches/{S['fs']}/layers", json={"marks": [{"page": 2, "box": LINE1}]}), 409, "frozen")
    assert rosa.put(f"/api/branches/{S['fs']}/freeze", json={"on": False}).json()["state"] == "up_to_date"
    b = rosa.put(f"/api/branches/{S['fs']}/end", json={"at": "2020-01-01T00:00:00Z"}).json()
    assert b["state"] == "ended" and b["ends_at"].startswith("2020-01-01")
    refused(rosa.post(f"/api/branches/{S['fs']}/draft"), 409, "ended")
    assert rosa.put(f"/api/branches/{S['fs']}/end", json={"at": None}).json()["state"] == "up_to_date"


def test_follow_main_needs_a_second_person_and_never_the_one_who_asked():
    rosa, jim, kim = S["rosa"], S["jim"], S["kim"]
    f = rosa.put(f"/api/branches/{S['sb']}/follow", json={"on": True, "ask": S["id_kim"]})
    assert f.status_code == 200 and not f.json()["on"] and f.json()["asked"]["of"]["name"] == "Kim"
    refused(rosa.post(f"/api/branches/{S['sb']}/follow/approve"), 403, "forbidden", "cannot approve")   # her role
    assert jim.get(f"/api/branches/{S['sb']}").json()["follow"]["you_can_approve"]
    assert jim.post(f"/api/branches/{S['sb']}/follow/decline").json()["asked"] is None
    jim.put(f"/api/branches/{S['sb']}/follow", json={"on": True, "ask": S["id_kim"]})
    refused(jim.post(f"/api/branches/{S['sb']}/follow/approve"), 403, "forbidden")                    # his own request
    assert kim.post(f"/api/branches/{S['sb']}/follow/approve").json()["on"]
    assert rosa.put(f"/api/branches/{S['sb']}/follow", json={"on": False}).json()["on"] is False      # off at once


# ======================================================================================= View as
def test_view_as_is_the_staff_members_own_visit_and_copy_and_nothing_of_any_recipient():
    before = {t: count(f"select count(*) from {t} where account_id <> %s", (S["id_jim"],)) for t in ("view_session", "marked_copy")}
    links = count("select count(*) from share_link")
    r = S["jim"].post(f"/api/files/{S['cim']}/view-as", json={"branch_id": S["fs"]})
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["audience_label"] == "Northgate" and v["branch"]["name"] == "Financial sponsors" and v["state"]["seq"] == 1
    sess = owner("select account_id, branch_state_id, rendition_id, copy_id from view_session where id = %s", (v["session_id"],))[0]
    assert str(sess[0]) == S["id_jim"] and sess[1] is None and str(sess[2]) == v["rendition_id"]
    assert str(owner("select account_id from marked_copy where id = %s", (v["copy_id"],))[0][0]) == S["id_jim"]
    after = {t: count(f"select count(*) from {t} where account_id <> %s", (S["id_jim"],)) for t in ("view_session", "marked_copy")}
    assert after == before and count("select count(*) from share_link") == links
    assert count("select count(*) from audit where action = 'branch.viewed_as'") >= 1
    again = S["jim"].post(f"/api/files/{S['cim']}/view-as", json={"branch_id": S["fs"]}).json()
    assert again["copy_id"] == v["copy_id"] and again["reused"]                         # one copy per staff member and rendition
    for who in ("dana", "priya"):
        assert S[who].post(f"/api/files/{S['cim']}/view-as", json={"branch_id": S["fs"]}).status_code == 403
    refused(S["jim"].post(f"/api/files/{S['cim']}/view-as", json={"branch_id": S["sb"], "state_id": S["fs_d1"]}), 404, "not_found")


# ======================================================================================= history
def test_every_change_is_an_entry_in_the_branchs_history():
    es = history(S["jim"], S["fs"])
    kinds = [e["kind"] for e in reversed(es)]
    assert kinds[:4] == ["created", "audience_added", "layer_added", "published"]
    assert {"renamed", "frozen", "unfrozen", "end_set"} <= set(kinds)
    added = next(e for e in es if e["kind"] == "layer_added")
    assert added["what"] == "Rosa added 1 redaction on page 1" and added["layer"]["pages"] == [1]
    assert next(e for e in es if e["kind"] == "audience_added")["what"] == "Rosa added Northgate"
    assert next(e for e in es if e["kind"] == "published")["what"] == "Rosa published State 1"
    assert [e["seq"] for e in es] == sorted((e["seq"] for e in es), reverse=True)
    assert S["ruth"].get(f"/api/branches/{S['fs']}/history").status_code == 200       # any staff in the room
    assert S["dana"].get(f"/api/branches/{S['fs']}/history").status_code == 403
    with pytest.raises(psycopg.Error):
        owner("delete from branch_entry where id = %s", (es[0]["id"],))
    with pytest.raises(psycopg.Error):
        owner("update branch_entry set kind = 'removed' where id = %s", (es[0]["id"],))
    # main's version history never shows a branch
    assert count("select count(*) from file_version where file_id = %s", (S["cim"],)) == 1


def test_undo_one_change_restore_a_version_and_name_it_each_a_new_entry_and_a_draft():
    rosa = S["rosa"]
    r = rosa.post(f"/api/branches/{S['fs']}/layers", json={"name": "Margins", "marks": [{"page": 2, "box": LINE1}, {"page": 3, "box": LINE1}]})
    assert r.status_code == 201, r.text
    built_and_published(rosa, r.json()["draft"]["id"])
    margins = r.json()["layer"]["id"]
    es = history(rosa, S["fs"])
    add = next(e for e in es if e["kind"] == "layer_added" and e["layer"]["id"] == margins)
    assert add["what"] == "Rosa added 2 redactions on pages 2, 3" and add["can_undo"] and add["can_restore"]
    n = len(es)
    # undo: that layer comes out, as a draft; the live state is untouched until Publish
    u = rosa.post(f"/api/branch-history/{add['id']}/undo")
    assert u.status_code == 200, u.text
    assert u.json()["entry"]["kind"] == "undone" and u.json()["entry"]["ref"]["id"] == add["id"]
    assert u.json()["entry"]["what"] == 'Rosa undid "Margins"'
    d = u.json()["draft"]
    assert margins not in [str(x) for x in owner("select layers from branch_state where id = %s", (d["id"],))[0][0]]
    live = owner("select layers from branch_state where branch_id = %s and status = 'live'", (S["fs"],))[0][0]
    assert margins in [str(x) for x in live]
    refused(rosa.post(f"/api/branch-history/{add['id']}/undo"), 409, "state", "already undone")
    es = history(rosa, S["fs"])
    assert len(es) == n + 1 and not next(e for e in es if e["id"] == add["id"])["can_undo"]
    # restore to right after Margins was added: it is back, as one entry and a new draft
    rs = rosa.post(f"/api/branch-history/{add['id']}/restore")
    assert rs.status_code == 200, rs.text
    assert rs.json()["entry"]["kind"] == "restored" and rs.json()["draft"]["status"] == "draft"
    lays = [str(x) for x in owner("select layers from branch_state where id = %s", (rs.json()["draft"]["id"],))[0][0]]
    assert margins in lays and len(history(rosa, S["fs"])) == n + 2
    refused(rosa.post(f"/api/branch-history/{es[-1]['id']}/undo"), 409, "state", "restore an earlier version")   # 'created'
    # names
    nm = rosa.put(f"/api/branch-history/{add['id']}/name", json={"name": "Sent to Northgate"})
    assert nm.status_code == 200 and nm.json()["name"] == "Sent to Northgate" and nm.json()["named"]["by"]["name"] == "Rosa"
    named = rosa.get(f"/api/branches/{S['fs']}/history?named=1").json()["entries"]
    assert [e["id"] for e in named] == [add["id"]]
    assert rosa.put(f"/api/branch-history/{add['id']}/name", json={"name": None}).json()["name"] is None
    # who may
    refused(S["ruth"].post(f"/api/branch-history/{add['id']}/restore"), 403, "forbidden")
    refused(S["ruth"].put(f"/api/branch-history/{add['id']}/name", json={"name": "x"}), 403, "forbidden")
    assert S["dana"].post(f"/api/branch-history/{add['id']}/undo").status_code == 403
    rosa.post(f"/api/branch-states/{rs.json()['draft']['id']}/discard")


def test_a_history_preview_needs_the_builder_and_is_the_staff_members_own_visit():
    es = history(S["jim"], S["fs"])
    pub = next(e for e in es if e["kind"] == "published")
    r = S["jim"].post(f"/api/branch-history/{pub['id']}/view")
    try:
        import dataroom.renditions  # noqa: F401  Package F
        has_f = True
    except ImportError:
        has_f = False
    if not has_f:
        refused(r, 409, "unavailable")
    else:
        assert r.status_code in (200, 202), r.text
    assert S["dana"].post(f"/api/branch-history/{pub['id']}/view").status_code == 403


def test_show_changes_says_who_made_each_mark():
    live = owner("select id from branch_state where branch_id = %s and status = 'live'", (S["fs"],))[0][0]
    ms = S["jim"].get(f"/api/branch-states/{live}/marks").json()["marks"]
    assert ms and all(m["by"]["name"] == "Rosa" and m["entry_id"] for m in ms)
    first = next(m for m in ms if m["boxes"][0][0] == 1)
    assert first["status"] == "placed"
    assert all(m["words"] is None for m in S["rosa"].get(f"/api/branch-states/{live}/marks").json()["marks"])   # no files.see_through
    ch = S["jim"].get(f"/api/branches/{S['fs']}/changes").json()["people"]
    assert [p["by"]["name"] for p in ch] == ["Rosa"] and ch[0]["tone"] == 0 and {b[0] for b in ch[0]["boxes"]} == {1, 2, 3}
    first_entry = next(e for e in history(S["jim"], S["fs"]) if e["kind"] == "created")
    assert S["jim"].get(f"/api/branches/{S['fs']}/changes?entry={first_entry['id']}").json()["people"] == []
    assert S["dana"].get(f"/api/branches/{S['fs']}/changes").status_code == 403


# ======================================================================================= see-through
def test_see_through_is_for_holders_only_and_every_look_is_an_audit_line_not_a_history_entry():
    live = str(owner("select id from branch_state where branch_id = %s and status = 'live'", (S["fs"],))[0][0])
    looks = count("select count(*) from audit where action = 'branch.see_through'")
    r = S["jim"].post(f"/api/branch-states/{live}/see-through", json={"page": 1})
    assert r.status_code == 200, r.text
    (m,) = r.json()["marks"]
    assert "line 1" in m["words"] and m["boxes"][0][0] == 1
    assert count("select count(*) from audit where action = 'branch.see_through'") == looks + 1
    # the screens' See through reads 2.5: words, who and when, for holders; one audit line per read
    ms = S["jim"].get(f"/api/branch-states/{live}/marks").json()["marks"]
    on1 = next(x for x in ms if x["boxes"][0][0] == 1)
    assert "line 1" in on1["words"] and on1["by"]["name"] == "Rosa" and on1["at"]
    assert count("select count(*) from audit where action = 'branch.see_through'") == looks + 2
    assert not [e for e in history(S["jim"], S["fs"]) if e["kind"] == "looked_through"]
    refused(S["rosa"].post(f"/api/branch-states/{live}/see-through", json={"page": 1}), 403, "forbidden", "cannot see through redactions")
    refused(S["ruth"].post(f"/api/branch-states/{live}/see-through", json={"page": 1}), 403, "forbidden")
    assert S["dana"].post(f"/api/branch-states/{live}/see-through", json={"page": 1}).status_code == 403
    assert S["dana"].get(f"/api/branch-states/{live}/marks").status_code == 403
    refused(S["jim"].post(f"/api/branch-states/{live}/see-through", json={"page": 9}), 400, "invalid")
    assert count("select count(*) from audit where action = 'branch.see_through'") == looks + 2
    # the words of marks are only in a holder's lists
    rosa_layers = S["rosa"].get(f"/api/branches/{S['fs']}").json()["layers"]
    assert all(m["words"] is None for l in rosa_layers for m in l["marks"])
    jim_layers = S["jim"].get(f"/api/branches/{S['fs']}").json()["layers"]
    assert any(m["words"] and "line 1" in m["words"] for l in jim_layers for m in l["marks"])
    assert S["jim"].get(f"/api/branches/{S['fs']}").json()["can"]["see_through"]
    assert not S["rosa"].get(f"/api/branches/{S['fs']}").json()["can"]["see_through"]


# ======================================================================================= the branch screens' timeline
def test_the_timeline_is_the_history_in_the_branch_panels_shape():
    tl = S["jim"].get(f"/api/branches/{S['fs']}/timeline")
    assert tl.status_code == 200, tl.text
    es = tl.json()["entries"]
    assert [e["seq"] for e in es] == sorted((e["seq"] for e in es), reverse=True)
    first = next(e for e in es if e["event"] == "layer_added" and e["page"] == 1)
    assert first["kind"] == "marks" and first["text"] == "redacted 1 item on page 1" and first["by"]["name"] == "Rosa"
    assert first["rects"] and first["rects"][0][0] == 1 and first["state_id"]
    aud = next(e for e in es if e["event"] == "audience_added")
    assert aud["kind"] == "audience" and aud["text"] == "added Northgate to the audience"
    live = [e for e in es if e["live"]]
    assert len(live) == 1 and live[0]["kind"] in ("published", "updated")
    live_state = owner("select id from branch_state where branch_id = %s and status = 'live'", (S["fs"],))[0][0]
    assert live[0]["state_id"] == str(live_state)
    # entries after the live one that change the marks are not shown to the audience yet
    undone = next(e for e in es if e["event"] == "undone")
    assert undone["kind"] == "undone" and undone["text"].startswith("undid") and undone["draft"]
    assert all(k in e for e in es for k in ("id", "at", "by", "kind", "text", "name", "live", "draft", "state_id", "rects", "can_undo", "can_restore"))
    # the states list the panel shows visits from is also in /history
    assert S["jim"].get(f"/api/branches/{S['fs']}/history").json()["states"]
    # the panel's own paths: /branch-entries/{id}/...
    nm = S["rosa"].put(f"/api/branch-entries/{first['id']}/name", json={"name": "First cut"})
    assert nm.status_code == 200 and nm.json()["name"] == "First cut"
    assert next(e for e in S["jim"].get(f"/api/branches/{S['fs']}/timeline").json()["entries"] if e["id"] == first["id"])["name"] == "First cut"
    rs = S["rosa"].post(f"/api/branch-entries/{first['id']}/restore")
    assert rs.status_code == 200 and rs.json()["entry"]["kind"] == "restored" and rs.json()["draft"]
    top = S["jim"].get(f"/api/branches/{S['fs']}/timeline").json()["entries"][0]
    assert top["kind"] == "restored" and top["text"] == "restored \u201cFirst cut\u201d" and top["draft"]
    refused(S["ruth"].post(f"/api/branch-entries/{first['id']}/undo"), 403, "forbidden")
    S["rosa"].post(f"/api/branch-states/{rs.json()['draft']['id']}/discard")
    r = S["jim"].post(f"/api/files/{S['cim']}/view-as", json={"branch_id": S["fs"], "entry_id": first["id"]})
    try:
        import dataroom.renditions  # noqa: F401
    except ImportError:
        refused(r, 409, "unavailable")
    refused(S["jim"].post(f"/api/files/{S['cim']}/view-as", json={"branch_id": S["sb"], "entry_id": first["id"]}), 404, "not_found")


def test_who_sees_what_exports_as_a_spreadsheet():
    r = S["jim"].get(f"/api/rooms/{S['room']}/lines.xlsx?by=firm")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/vnd.openxmlformats") and r.content[:2] == b"PK"
    import io
    import zipfile
    z = zipfile.ZipFile(io.BytesIO(r.content))
    xml = "".join(z.read(n).decode() for n in z.namelist() if n.endswith(".xml"))
    assert "CIM.pdf" in xml and "Northgate" in xml and "Financial sponsors" in xml
    assert S["dana"].get(f"/api/rooms/{S['room']}/lines.xlsx").status_code == 403


# ======================================================================================= remove
def test_remove_holds_nobody_back_and_only_an_admin_deletes_for_good():
    jim, ada = S["jim"], S["ada"]
    b = jim.post(f"/api/files/{S['cim']}/branches", json={"name": "Scratch"}).json()["branch"]["id"]
    assert jim.delete(f"/api/branches/{b}").json()["state"] == "removed"
    assert b not in [x["id"] for x in jim.get(f"/api/files/{S['cim']}/branches").json()["branches"]]
    assert b in [x["id"] for x in jim.get(f"/api/files/{S['cim']}/branches?removed=1").json()["branches"]]
    refused(jim.delete(f"/api/branches/{b}?purge=1"), 403, "forbidden")
    assert ada.delete(f"/api/branches/{b}?purge=1").json() == {"ok": True}
    assert count("select count(*) from branch_entry where branch_id = %s", (b,)) == 0


# ======================================================================================= Package F's hash
def test_the_layer_hash_agrees_with_package_fs_formula():
    from dataroom.branches_api import layer_hash
    payload = {"v": 1, "marks": [{"id": "m1", "anchor": {"kind": "text", "quote": "38 percent"}, "reason": "Customer data"}]}
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    assert layer_hash("redaction_set", payload) == hashlib.sha256(b"vdr-layer/1\0redaction_set\0" + body.encode()).digest()
    stored = owner("select content_hash, payload from file_layer where branch_id = %s limit 1", (S["fs"],))[0]
    assert bytes(stored[0]) == layer_hash("redaction_set", stored[1])


# ======================================================================================= main's versions
def test_main_see_through_versions_with_who_how_when_and_restore_adds_a_version():
    jim = S["jim"]
    r = jim.post(f"/api/files/{S['cim']}/redact", json={"boxes": [{"page": 1, "x": LINE1[0], "y": LINE1[1], "w": LINE1[2], "h": LINE1[3],
                                                                    "reason": "manual"}], "version": 1})
    assert r.status_code == 200, r.text
    assert r.json()["version"] == 2
    vs = jim.get(f"/api/files/{S['cim']}/versions").json()
    assert [v["version"] for v in vs] == [2, 1]
    assert vs[0]["source"] == "redaction" and vs[0]["by"] == "Jim" and vs[0]["boxes"][0][0] == 1 and vs[0]["created_at"]
    assert vs[1]["source"] == "upload" and vs[1]["boxes"] == [] and vs[1]["restored_from"] is None
    # See through on main: the words the redaction took out, who and when; files.see_through only
    looks = count("select count(*) from audit where action = 'file.see_through'")
    st = jim.get(f"/api/files/{S['cim']}/see-through")
    assert st.status_code == 200, st.text
    (m,) = st.json()["marks"]
    assert "line 1" in m["words"] and m["by"]["name"] == "Jim" and m["at"] and m["boxes"][0][0] == 1
    assert count("select count(*) from audit where action = 'file.see_through'") == looks + 1
    refused(S["rosa"].get(f"/api/files/{S['cim']}/see-through"), 403, "forbidden", "cannot see through redactions")
    assert S["dana"].get(f"/api/files/{S['cim']}/see-through").status_code == 403
    # restore v1: a new version 3, the same stored file, nothing deleted
    keys = owner("select version, storage_key from file_version where file_id = %s order by version", (S["cim"],))
    refused(S["ruth"].post(f"/api/files/{S['cim']}/versions/1/restore"), 403, "forbidden")
    refused(S["rosa"].post(f"/api/files/{S['cim']}/versions/1/restore"), 403, "forbidden", "cannot upload")   # manages branches only
    rs = S["kim"].post(f"/api/files/{S['cim']}/versions/1/restore")
    assert rs.status_code == 200, rs.text
    assert rs.json() == {"version": 3, "restored_from": 1}
    after = owner("select version, storage_key, source, restored_from from file_version where file_id = %s order by version", (S["cim"],))
    assert [(v, k) for v, k, _, _ in after[:2]] == keys and after[2][1] == keys[0][1] and after[2][2:] == ("restore", 1)
    assert owner("select scan from file_gate where file_id = %s and version = 3", (S["cim"],)) == owner(
        "select scan from file_gate where file_id = %s and version = 1", (S["cim"],))
    vs = jim.get(f"/api/files/{S['cim']}/versions").json()
    assert vs[0]["version"] == 3 and vs[0]["source"] == "restore" and vs[0]["restored_from"] == 1 and vs[0]["by"] == "Kim"
    refused(S["kim"].post(f"/api/files/{S['cim']}/versions/3/restore"), 409, "state", "already the current version")
    refused(S["kim"].post(f"/api/files/{S['cim']}/versions/9/restore"), 404, "not_found")
    assert S["dana"].post(f"/api/files/{S['cim']}/versions/1/restore").status_code == 403
    assert count("select count(*) from audit where action = 'file.version_restored'") == 1
    # after restoring an upload, main has no applied redactions to see through
    assert jim.get(f"/api/files/{S['cim']}/see-through").json()["marks"] == []
