"""Package E, the schema for branches (migrations 039 to 041), proved at the database as the API's own role.

Four people act: Jim (Surge, Deal lead: manages and approves branches), Rosa (Surge, a custom role that
manages branches but cannot approve, working only in Willow), Dana (Northgate, whose firm is on the
"Financial sponsors" branch) and Priya (Halcyon, whose firm is on "Strategic buyers" and who is set apart
onto her own child branch). Around them: Marcus (Halcyon, Priya's colleague, who stays on the firm's
line), Tom (Willow Mech, on a line only through room groups, the one a clash holds), Omar (in no group),
and Ada (Admin, for the hard remove).

What is shown: who reads what (each person's rendition, and that outside people read nothing about
branches); a change is held while unpublished; a clash holds a person rather than falling back; null
never falls to main; a child inherits its parent's live layers and can only add; follow main needs a
second person's approval; freeze and end date; edits need the room switch and a reason (no second person since 050); a branch
is never a version of main; hard remove is Admin only. Plus the key changes of 039 (a person's main and
branch copies side by side, branch rows of file_text, doc_chunk and sheet_layout) and that 039 to 041
apply under a live session."""
import os
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import psycopg
import pytest

OWNER, APP, WORKER = (os.environ.get(k) for k in ("VDR_OWNER_DSN", "VDR_APP_DSN", "VDR_WORKER_DSN"))
pytestmark = pytest.mark.skipif(not (OWNER and APP and WORKER), reason="set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
NEW = [m for m in MIGRATIONS if "039_" <= m.name < "042_"]
MAIN = "00000000-0000-0000-0000-000000000000"
ID: dict = {}
S: dict = {}


def uid(n):
    return ID.setdefault(n, f"00000000-0000-4000-a000-{len(ID) + 1:012d}")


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


@contextmanager
def as_user(name):
    """One API request as vdr_app with the caller's identity set; committed when it succeeds."""
    with psycopg.connect(APP) as c:
        c.execute("set search_path = vdr, public")
        if name:
            c.execute("select set_config('vdr.account_id', %s, true)", (uid(name),))
        yield c
        c.commit()


def q(name, sql, args=()):
    with as_user(name) as c:
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


def one(name, sql, args=()):
    rows = q(name, sql, args)
    return rows[0][0] if rows else None


def refused(name, sql, args=(), match=""):
    with pytest.raises(psycopg.Error) as e:
        q(name, sql, args)
    assert match in str(e.value), str(e.value)
    return e.value


def rendition_of(name, f="cim"):
    r = one(name, "select my_rendition(%s)", (uid(f),))
    return None if r is None else str(r)


def layer(branch, kind="redaction_set", base=2, ord_=10, f="cim", by="jim"):
    lid = str(uuid.uuid4())
    owner("""insert into file_layer (id, file_id, base_version, branch_id, kind, ord, payload, content_hash, created_by)
             values (%s, %s, %s, %s, %s, %s, '{}', %s, %s)""", (lid, uid(f), base, branch, kind, ord_, os.urandom(16), uid(by)))
    return lid


def build(state, clean=True, ready=True):
    """What Package F will do for a draft: a rendition of exactly its recipe, filled in by the worker."""
    fid, base, layers = owner("select file_id, base_version, layers from branch_state where id = %s", (state,))[0]
    rid = str(uuid.uuid4())
    owner("""insert into rendition (id, file_id, base_version, content_key, layers, engine, status, pages, verify_report,
                                    blob_key, blob_wrapped, blob_aad, blob_at, ready_at)
             values (%s, %s, %s, %s, %s, 'test-engine', %s, 3, %s, %s, '\\x01', 'aad', now(), now())""",
          (rid, fid, base, os.urandom(32), layers, "ready" if ready else "building",
           psycopg.types.json.Jsonb({"clean": clean}), f"renditions/{rid}.pdf"))
    worker("update branch_state set rendition_id = %s where id = %s", (rid, state))
    return rid


def draft_and_publish(who, branch, **kw):
    st = str(one(who, "select branch_draft(%s)", (branch,)))
    rid = build(st, **kw)
    q(who, "select branch_publish(%s)", (st,))
    return st, rid


# =============================================================================== the room, the people, the file
def seed():
    """Willow: CIM (published, v1 and v2, current v2), QoE (unpublished). Harbor: Rosa does not work there."""
    for o in ["surge", "northgate", "halcyon", "willowmech", "other"]:
        owner("insert into org (id, name, domain) values (%s, %s, %s)", (uid("o_" + o), o.capitalize(), o + ".example"))
    owner("""insert into staff_role (id, name, perms)
             values ('analyst', 'Analyst', array(select p from unnest(array['files.redact', 'branches.manage']) p where p = any(grantable_perms())))
             on conflict do nothing""")
    for n, o, staff, role, everywhere in [("jim", "surge", True, "deal_lead", True), ("rosa", "surge", True, "analyst", False),
                                          ("ada", "surge", True, "admin", True), ("dana", "northgate", False, None, True),
                                          ("priya", "halcyon", False, None, True), ("marcus", "halcyon", False, None, True),
                                          ("tom", "willowmech", False, None, True), ("omar", "other", False, None, True)]:
        owner("insert into account (id, email, name, org_id, is_staff, role, all_rooms) values (%s, %s, %s, %s, %s, %s, %s)",
              (uid(n), f"{n}@{o}.example", n.capitalize(), uid("o_" + o), staff, role, everywhere))
    for r in ["willow", "harbor"]:
        owner("insert into room (id, name, kind, created_by) values (%s, %s, 'deal', %s)", (uid("r_" + r), r, uid("jim")))
    owner("insert into room_staff (room_id, account_id) values (%s, %s)", (uid("r_willow"), uid("rosa")))
    for g, r, members in [("bidders", "willow", ["dana", "priya", "marcus", "tom"]), ("lenders", "willow", ["dana"]),
                          ("h_bidders", "harbor", ["dana"])]:
        owner("insert into room_group (id, room_id, name, access_ends_at, requires_terms) values (%s, %s, %s, now() + interval '30 days', false)",
              (uid("g_" + g), uid("r_" + r), g))
        for m in members:
            owner("insert into membership (group_id, account_id, status) values (%s, %s, 'active')", (uid("g_" + g), uid(m)))
    for fo, r, groups in [("fin", "willow", ["bidders", "lenders"]), ("h_fin", "harbor", ["h_bidders"])]:
        owner("insert into folder (id, room_id, name) values (%s, %s, %s)", (uid("f_" + fo), uid("r_" + r), fo))
        for g in groups:
            owner("insert into folder_perm values (%s, %s, 'view')", (uid("f_" + fo), uid("g_" + g)))
    for name, fo, r, st, v in [("cim", "fin", "willow", "published", 2), ("qoe", "fin", "willow", "unpublished", 1),
                               ("hcim", "h_fin", "harbor", "published", 1)]:
        owner("""insert into file (id, room_id, folder_id, name, kind, status, uploaded_by, storage_key, wrapped_key, pages, version)
                 values (%s, %s, %s, %s, 'pdf', %s, %s, %s, '\\x00', 3, %s)""",
              (uid(name), uid("r_" + r), uid("f_" + fo), name, st, uid("jim"), f"files/{name}/v{v}.pdf", v))
        for x in range(1, v + 1):
            owner("""insert into file_version (file_id, version, storage_key, wrapped_key, aad, pages, bytes)
                     values (%s, %s, %s, '\\x00', 'a', 3, 0) on conflict (file_id, version) do nothing""",
                  (uid(name), x, f"files/{name}/v{x}.pdf"))
    owner("update file_gate set scan = 'clean'")            # 039's queue_text: main's file_text rows, queued


@pytest.fixture(scope="module", autouse=True)
def database(services):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
    ID.clear()
    seed()
    yield


# =============================================================================== permissions and the room switch
def test_the_permissions_and_who_holds_them():
    every = owner("select grantable_perms()")[0][0]
    assert every.index("branches.manage") == every.index("files.share") + 1 and every.index("branches.approve") == every.index("files.share") + 2
    roles = dict(owner("select id, perms from staff_role where builtin"))
    assert roles["admin"] == every and roles["deal_lead"] == every and roles["member"] == every   # nothing anyone can do today changes
    assert "branches.manage" not in roles["read_only"] and "branches.approve" not in roles["read_only"]
    from dataroom import settings_api
    assert settings_api.PERMS == every
    assert one("jim", "select can_in_room('branches.approve', %s)", (uid("r_willow"),))
    assert one("rosa", "select can_in_room('branches.manage', %s)", (uid("r_willow"),))
    assert not one("rosa", "select can_in_room('branches.approve', %s)", (uid("r_willow"),))


def test_edited_branches_are_off_until_someone_who_may_change_room_settings_switches_them_on():
    assert owner("select branch_edits from room where id = %s", (uid("r_willow"),)) == [(False,)]
    q("rosa", "update room set branch_edits = true where id = %s", (uid("r_willow"),))       # her role cannot change room settings
    assert owner("select branch_edits from room where id = %s", (uid("r_willow"),)) == [(False,)]
    q("jim", "update room set branch_edits = true where id = %s", (uid("r_willow"),))
    assert owner("select branch_edits from room where id = %s", (uid("r_willow"),)) == [(True,)]
    q("jim", "update room set branch_edits = false where id = %s", (uid("r_willow"),))


# =============================================================================== who reads what
def test_making_the_lines():
    """Northgate (Dana) on Financial sponsors; Halcyon (Priya, Marcus) on Strategic buyers; Priya set apart
    onto her own branch under Strategic buyers. Rosa manages; only staff may."""
    S["fs"] = str(one("rosa", "select branch_create(%s, 'Financial sponsors', null, 'Round 1')", (uid("cim"),)))
    S["sb"] = str(one("jim", "select branch_create(%s, 'Strategic buyers')", (uid("cim"),)))
    S["priya_b"] = str(one("rosa", "select branch_create(%s, 'Priya', %s, 'Halcyon asked for the plant split')", (uid("cim"), S["sb"])))
    for who in ("dana", "omar"):
        refused(who, "select branch_create(%s, 'mine')", (uid("cim"),), "not found")
    refused("rosa", "select branch_create(%s, 'elsewhere')", (uid("hcim"),), "not found")          # not her room
    q("rosa", "select branch_audience_add(%s, %s, firm => %s)", (uid("cim"), S["fs"], uid("o_northgate")))
    q("rosa", "select branch_audience_add(%s, %s, firm => %s)", (uid("cim"), S["sb"], uid("o_halcyon")))
    q("rosa", "select branch_audience_add(%s, %s, who => %s)", (uid("cim"), S["priya_b"], uid("priya")))
    refused("rosa", "select branch_audience_add(%s, %s, who => %s)", (uid("cim"), S["fs"], uid("jim")), "always see main")
    refused("rosa", "select branch_audience_add(%s, %s, firm => %s)", (uid("cim"), S["fs"], uid("o_surge")), "always see main")
    refused("rosa", "select branch_audience_add(%s, %s, who => %s)", (uid("cim"), S["fs"], uid("priya")), "Priya is already on a line")
    refused("rosa", "select branch_audience_add(%s, %s, firm => %s)", (uid("cim"), S["fs"], uid("o_halcyon")), "Halcyon is already on a line")
    refused("rosa", "select branch_audience_add(%s, %s, grp => %s)", (uid("cim"), S["fs"], uid("g_h_bidders")), "not in this room")
    S["l_round1"] = layer(S["fs"])
    S["l_cust"] = layer(S["sb"], ord_=10)
    S["l_marg"] = layer(S["sb"], ord_=20)
    S["l_plant"] = layer(S["priya_b"])
    q("rosa", "select branch_layer_add(%s, %s)", (S["fs"], S["l_round1"]))
    q("jim", "select branch_layer_add(%s, %s)", (S["sb"], S["l_cust"]))
    q("jim", "select branch_layer_add(%s, %s)", (S["sb"], S["l_marg"]))
    q("rosa", "select branch_layer_add(%s, %s)", (S["priya_b"], S["l_plant"]))
    refused("rosa", "select branch_layer_add(%s, %s)", (S["fs"], S["l_cust"]), "not this branch's")


def test_nothing_is_served_from_a_branch_before_it_is_published():
    """On a line with nothing live: being prepared (null), never main."""
    for who in ("dana", "priya", "marcus"):
        assert rendition_of(who) is None
    assert rendition_of("tom") == MAIN                  # on no line
    refused("rosa", "select branch_draft(%s)", (S["priya_b"],), "nothing live yet")         # a child waits for its parent


def test_who_reads_what():
    S["fs_1"], S["r_fs_1"] = draft_and_publish("rosa", S["fs"])
    S["sb_1"], S["r_sb_1"] = draft_and_publish("jim", S["sb"])
    S["pb_1"], S["r_pb_1"] = draft_and_publish("rosa", S["priya_b"])
    assert rendition_of("jim") == MAIN and rendition_of("rosa") == MAIN                     # staff: main
    assert rendition_of("dana") == S["r_fs_1"]                                             # her firm's line
    assert rendition_of("marcus") == S["r_sb_1"]                                           # his firm's line
    assert rendition_of("priya") == S["r_pb_1"]                                            # set apart onto her own
    assert rendition_of("tom") == MAIN                                                     # no line
    assert rendition_of("omar") is None                                                    # may not see the file
    assert rendition_of("dana", "qoe") is None                                             # unpublished
    assert rendition_of(None) is None                                                      # signed out
    # the bytes: each reader gets their own rendition's blob, and nobody else's, main included
    assert q("dana", "select storage_key, ready from rendition_blob(%s, %s)", (uid("cim"), S["r_fs_1"])) == [(f"renditions/{S['r_fs_1']}.pdf", True)]
    for r in (MAIN, S["r_sb_1"], S["r_pb_1"]):
        assert q("dana", "select * from rendition_blob(%s, %s)", (uid("cim"), r)) == []
    assert q("tom", "select storage_key from rendition_blob(%s, %s)", (uid("cim"), MAIN)) == [("files/cim/v2.pdf",)]
    assert q("tom", "select * from rendition_blob(%s, %s)", (uid("cim"), S["r_fs_1"])) == []
    # staff see every line and who is on it; branch_line says what someone gets
    assert q("jim", "select level, branch_id::text, held, rendition_id::text from branch_line(%s, %s)", (uid("cim"), uid("priya"))) == [
        (1, S["priya_b"], False, S["r_pb_1"])]
    assert q("rosa", "select level, branch_id::text from branch_line(%s, %s)", (uid("cim"), uid("marcus"))) == [(2, S["sb"])]
    assert q("jim", "select level, branch_id, held, rendition_id::text from branch_line(%s, %s)", (uid("cim"), uid("tom"))) == [(None, None, False, MAIN)]


TABLES = ("branch", "branch_audience", "branch_layer", "branch_edit", "branch_state")


def test_outside_people_read_nothing_about_branches_and_staff_only_their_rooms():
    hb = str(one("jim", "select branch_create(%s, 'Harbor line')", (uid("hcim"),)))
    for t in TABLES:
        for who in ("dana", "priya", "marcus", "tom", "omar"):
            assert q(who, f"select count(*) from {t}") == [(0,)], (who, t)
    assert one("jim", "select count(*) from branch") == 4
    assert one("rosa", "select count(*) from branch where id = %s", (hb,)) == 0                    # Harbor is not her room
    assert one("rosa", "select count(*) from branch") == 3
    assert one("rosa", "select count(*) from branch_state") == 3
    for who in ("dana", "priya"):
        assert q(who, "select * from branch_line(%s, %s)", (uid("cim"), uid(who))) == []
        assert q(who, "select * from branch_held(%s)", (uid("cim"),)) == []
        refused(who, "select branch_publish(%s)", (S["fs_1"],), "not found")
        refused(who, "select branch_audience_add(%s, null, who => %s)", (uid("cim"), uid(who)), "not found")
    for t in TABLES:                                                                         # nobody writes directly
        refused("jim", f"delete from {t}")
    refused("jim", "update branch set follow_main = true")
    refused("jim", "insert into branch (file_id, name, created_by) values (%s, 'x', %s)", (uid("cim"), uid("jim")))
    q("jim", "select branch_remove(%s)", (hb,))


# =============================================================================== held while unpublished
def test_a_change_is_held_until_it_is_published():
    q("rosa", "select branch_layer_switch(%s, %s, false)", (S["fs"], S["l_round1"]))         # unredact Round 1
    st = str(one("rosa", "select branch_draft(%s)", (S["fs"],)))
    assert rendition_of("dana") == S["r_fs_1"]                                              # still the live one
    refused("rosa", "select branch_publish(%s)", (st,), "still being prepared")             # not built
    rid = build(st, clean=False)
    refused("rosa", "select branch_publish(%s)", (st,), "found something")                  # not verified clean
    assert rendition_of("dana") == S["r_fs_1"]
    owner("update rendition set verify_report = '{\"clean\": true}' where id = %s", (rid,))
    worker("update branch_state set carry_report = '{\"lost\": 1}' where id = %s", (st,))
    refused("rosa", "select branch_publish(%s)", (st,), "placed again")                     # a lost mark
    worker("update branch_state set carry_report = '{\"lost\": 0, \"ambiguous\": 0}' where id = %s", (st,))
    q("rosa", "select branch_publish(%s)", (st,))
    assert rendition_of("dana") == rid
    # history: the first state stopped being live when the second started; a live state's recipe and
    # rendition never change, and neither the API nor the worker can make a state live
    rows = owner("select seq, status, published_at is not null, superseded_at is not null, layers from branch_state where branch_id = %s order by seq", (S["fs"],))
    assert rows == [(1, "superseded", True, True, [uuid.UUID(S["l_round1"])]), (2, "live", True, False, [])]
    with pytest.raises(psycopg.Error, match="never changes"):
        worker("update branch_state set rendition_id = %s where id = %s", (S["r_fs_1"], st))
    with pytest.raises(psycopg.Error, match="only ever superseded"):
        worker("update branch_state set status = 'live' where id = (select id from branch_state where branch_id = %s and seq = 1)", (S["fs"],))
    with pytest.raises(psycopg.Error, match="only a draft"):
        worker("insert into branch_state (branch_id, file_id, seq, base_version, status) values (%s, %s, 9, 2, 'live')", (S["fs"], uid("cim")))
    refused("rosa", "select branch_publish(%s)", (st,), "Only a draft")
    q("rosa", "select branch_layer_switch(%s, %s, true)", (S["fs"], S["l_round1"]))         # back on: Round 1 redacted again
    d = str(one("rosa", "select branch_draft(%s)", (S["fs"],)))
    with pytest.raises(psycopg.Error, match="only publishing"):
        worker("update branch_state set status = 'live' where id = %s", (d,))
    rid = build(d)
    q("rosa", "select branch_publish(%s)", (d,))
    S["fs_3"], S["r_fs_3"] = d, rid
    assert rendition_of("dana") == S["r_fs_3"]


# =============================================================================== a clash holds
def test_a_clash_holds_the_person_and_never_falls_back():
    """Tom is on lines only through groups. Bidders on Strategic buyers is fine; lenders on Financial
    sponsors is fine (Tom is not a lender); then Tom joins lenders and is held: served nothing, listed for
    staff, and the branches involved cannot publish until someone sets him apart."""
    e_bid = str(one("rosa", "select branch_audience_add(%s, %s, grp => %s)", (uid("cim"), S["sb"], uid("g_bidders"))))
    assert rendition_of("tom") == S["r_sb_1"]
    assert rendition_of("dana") == S["r_fs_3"] and rendition_of("priya") == S["r_pb_1"]       # a firm or person entry beats a group
    e_lend = str(one("rosa", "select branch_audience_add(%s, %s, grp => %s)", (uid("cim"), S["fs"], uid("g_lenders"))))
    owner("insert into membership (group_id, account_id, status) values (%s, %s, 'active')", (uid("g_lenders"), uid("tom")))
    assert rendition_of("tom") is None                                                     # held: not main, not either line
    assert q("tom", "select * from rendition_blob(%s, %s)", (uid("cim"), MAIN)) == []
    assert q("jim", "select name from branch_held(%s)", (uid("cim"),)) == [("Tom",)]
    assert q("jim", "select held, rendition_id from branch_line(%s, %s)", (uid("cim"), uid("tom"))) == [(True, None)]
    st = str(one("rosa", "select branch_draft(%s)", (S["sb"],)))
    build(st)
    refused("rosa", "select branch_publish(%s)", (st,), "Tom would be on two lines")
    # the same clash made by staff is refused when added, with the name
    q("rosa", "select branch_audience_remove(%s)", (e_lend,))
    assert rendition_of("tom") == S["r_sb_1"]
    refused("rosa", "select branch_audience_add(%s, %s, grp => %s)", (uid("cim"), S["fs"], uid("g_lenders")), "put Tom on two lines")
    # set apart: a person entry onto main beats both groups
    q("rosa", "select branch_audience_add(%s, %s, grp => %s)", (uid("cim"), S["sb"], uid("g_lenders")))     # same line: no clash
    e_tom = str(one("rosa", "select branch_audience_add(%s, null, who => %s)", (uid("cim"), uid("tom"))))
    assert rendition_of("tom") == MAIN
    q("rosa", "select branch_audience_remove(%s)", (e_tom,))
    q("rosa", "select branch_publish(%s)", (st,))
    S["r_sb_2"] = one("jim", "select rendition_id::text from branch_state where id = %s", (st,))
    assert rendition_of("tom") == S["r_sb_2"] and rendition_of("marcus") == S["r_sb_2"]
    owner("delete from membership where group_id = %s and account_id = %s", (uid("g_lenders"), uid("tom")))
    S["e_bid"] = e_bid


# =============================================================================== null never falls to main
def test_null_never_falls_to_main():
    """Every way to be served nothing ends in null, and null matches no row, main's included."""
    nb = str(one("rosa", "select branch_create(%s, 'Omar later')", (uid("cim"),)))
    e = str(one("rosa", "select branch_audience_add(%s, %s, firm => %s)", (uid("cim"), nb, uid("o_willowmech"))))
    assert rendition_of("tom") is None                                                     # his firm's line has nothing live
    with as_user("tom") as c:
        assert c.execute("select coalesce(null::uuid, main_rendition()) = my_rendition(%s)", (uid("cim"),)).fetchone()[0] is None
        assert c.execute("select * from rendition_blob(%s, null)", (uid("cim"),)).fetchall() == []
        assert c.execute("select * from rendition_blob(%s, main_rendition())", (uid("cim"),)).fetchall() == []
    q("rosa", "select branch_audience_remove(%s)", (e,))
    q("rosa", "select branch_remove(%s)", (nb,))
    # a removed branch serves nothing to the people still on it; it is never main
    gone = str(one("rosa", "select branch_create(%s, 'Gone')", (uid("cim"),)))
    e = str(one("rosa", "select branch_audience_add(%s, %s, firm => %s)", (uid("cim"), gone, uid("o_willowmech"))))
    draft_and_publish("rosa", gone)
    assert rendition_of("tom") not in (None, MAIN)
    q("rosa", "select branch_remove(%s)", (gone,))
    assert rendition_of("tom") is None
    q("rosa", "select branch_audience_remove(%s)", (e,))
    assert rendition_of("tom") == S["r_sb_2"]                                              # back to his group's line, by a person's choice


# =============================================================================== children
def test_a_child_inherits_its_parents_live_layers_and_can_only_add():
    pb = owner("select layers from branch_state where id = %s", (S["pb_1"],))[0][0]
    assert [str(x) for x in pb] == [S["l_cust"], S["l_marg"], S["l_plant"]]                # parent's, then its own
    assert owner("select parent_state_id::text from branch_state where id = %s", (S["pb_1"],)) == [(S["sb_1"],)]
    refused("rosa", "select branch_layer_switch(%s, %s, false)", (S["priya_b"], S["l_cust"]), "inherited ones")
    refused("rosa", "select branch_layer_add(%s, %s)", (S["priya_b"], S["l_cust"]), "not this branch's")
    # the parent has published since (state 2): the child keeps serving its own live state, its old
    # draft cannot go live, and a new draft is made from the parent's new state
    assert rendition_of("priya") == S["r_pb_1"]
    stale = str(one("rosa", "select branch_draft(%s)", (S["priya_b"],)))
    assert owner("select parent_state_id::text from branch_state where id = %s", (stale,)) == [(one("jim", "select id::text from branch_state where branch_id = %s and status = 'live'", (S["sb"],)),)]
    build(stale)
    l_more = layer(S["sb"], ord_=30)
    q("jim", "select branch_layer_add(%s, %s)", (S["sb"], l_more))
    draft_and_publish("jim", S["sb"])                                                      # the parent moves on again
    refused("rosa", "select branch_publish(%s)", (stale,), "branch above changed")
    assert rendition_of("priya") == S["r_pb_1"]
    st, rid = draft_and_publish("rosa", S["priya_b"])
    assert [str(x) for x in owner("select layers from branch_state where id = %s", (st,))[0][0]] == [S["l_cust"], S["l_marg"], l_more, S["l_plant"]]
    assert rendition_of("priya") == rid
    # at most 4 deep, and a parent is a branch of the same file
    b3 = str(one("rosa", "select branch_create(%s, 'Three', %s)", (uid("cim"), S["priya_b"])))
    b4 = str(one("rosa", "select branch_create(%s, 'Four', %s)", (uid("cim"), b3)))
    refused("rosa", "select branch_create(%s, 'Five', %s)", (uid("cim"), b4), "at most 4 deep")
    refused("jim", "select branch_create(%s, 'Elsewhere', %s)", (uid("hcim"), S["sb"]), "same file")
    with pytest.raises(psycopg.Error, match="keeps its file and its parent"):
        owner("update branch set parent_id = %s where id = %s", (b4, S["sb"]))             # no cycle can ever form
    q("rosa", "select branch_remove(%s)", (b3,))


# =============================================================================== follow main
def test_follow_main_needs_a_second_persons_approval():
    q("rosa", "select branch_follow(%s, true, %s)", (S["fs"], uid("jim")))
    assert owner("select follow_main, follow_requested_by::text, follow_asked_of::text from branch where id = %s", (S["fs"],)) == [(False, uid("rosa"), uid("jim"))]
    refused("rosa", "select branch_follow_approve(%s)", (S["fs"],), "cannot approve")      # no permission (and her own request)
    q("jim", "select branch_follow_approve(%s)", (S["fs"],))
    assert owner("select follow_main, follow_approved_by::text from branch where id = %s", (S["fs"],)) == [(True, uid("jim"))]
    q("rosa", "select branch_follow(%s, false)", (S["fs"],))                              # off: at once, no approval
    assert owner("select follow_main, follow_requested_by from branch where id = %s", (S["fs"],)) == [(False, None)]
    # Jim asks: he cannot approve his own request, Rosa cannot approve at all
    q("jim", "select branch_follow(%s, true)", (S["sb"],))
    refused("jim", "select branch_follow_approve(%s)", (S["sb"],), "your own request")
    refused("rosa", "select branch_follow_approve(%s)", (S["sb"],), "cannot approve")
    refused("rosa", "select branch_follow(%s, true, %s)", (S["fs"], uid("rosa")), "Ask someone else")
    refused("jim", "select branch_follow_approve(%s)", (S["fs"],), "Nobody asked")
    assert owner("select follow_main from branch where id = %s", (S["sb"],)) == [(False,)]
    # asked at share time
    nb = str(one("rosa", "select branch_create(%s, 'Late bidders', null, null, true)", (uid("cim"),)))
    assert owner("select follow_main, follow_requested_by::text from branch where id = %s", (nb,)) == [(False, uid("rosa"))]
    q("jim", "select branch_follow_approve(%s)", (nb,))
    assert owner("select follow_main from branch where id = %s", (nb,)) == [(True,)]
    with pytest.raises(psycopg.Error, match="violates check constraint"):                               # even the owner cannot set it without an approver
        owner("update branch set follow_main = true, follow_approved_by = null, follow_approved_at = null where id = %s", (S["sb"],))
    q("jim", "select branch_follow(%s, false)", (S["sb"],))
    q("rosa", "select branch_remove(%s)", (nb,))


# =============================================================================== freeze and end date
def test_freeze_keeps_serving_and_refuses_changes():
    q("rosa", "select branch_freeze(%s, true)", (S["fs"],))
    assert rendition_of("dana") == S["r_fs_3"]
    for sql, args in [("select branch_draft(%s)", (S["fs"],)), ("select branch_layer_switch(%s, %s, false)", (S["fs"], S["l_round1"])),
                      ("select branch_follow(%s, true)", (S["fs"],)), ("select branch_layer_add(%s, %s)", (S["fs"], layer(S["fs"], ord_=40)))]:
        refused("rosa", sql, args, "frozen")
    q("rosa", "select branch_freeze(%s, false)", (S["fs"],))
    st = str(one("rosa", "select branch_draft(%s)", (S["fs"],)))
    q("rosa", "select branch_freeze(%s, true)", (S["fs"],))
    build(st)
    refused("rosa", "select branch_publish(%s)", (st,), "frozen")                         # a draft made before the freeze waits
    q("rosa", "select branch_freeze(%s, false)", (S["fs"],))


def test_an_ended_branch_serves_nothing_children_included_and_keeps_its_history():
    q("jim", "select branch_set_end(%s, now() + interval '10 days')", (S["sb"],))
    assert rendition_of("marcus") not in (None, MAIN)
    q("jim", "select branch_set_end(%s, now() - interval '1 second')", (S["sb"],))
    assert rendition_of("marcus") is None and rendition_of("priya") is None               # its child ends with it
    refused("jim", "select branch_draft(%s)", (S["sb"],), "has ended")
    assert one("jim", "select count(*) from branch_state where branch_id in (%s, %s) and published_at is not null", (S["sb"], S["priya_b"])) >= 4
    q("jim", "select branch_set_end(%s, null)", (S["sb"],))
    assert rendition_of("marcus") not in (None, MAIN) and rendition_of("priya") not in (None, MAIN)


# =============================================================================== edits
def test_an_edit_needs_the_room_switch_and_a_reason_and_no_second_person():
    """Ram, 16 Nov: "No, history is enough". Migration 050 took the approval out; the room switch stays."""
    edit = layer(S["sb"], kind="office_delta", ord_=1)
    refused("rosa", "select branch_layer_add(%s, %s)", (S["sb"], edit), "needs a reason")
    refused("rosa", "select branch_edit_request(%s, %s, 'one-off costs by plant')", (S["sb"], edit), "switched off in this room")
    q("jim", "update room set branch_edits = true where id = %s", (uid("r_willow"),))
    one("rosa", "select branch_edit_request(%s, %s, 'one-off costs by plant')", (S["sb"], edit))
    st = str(one("rosa", "select branch_draft(%s)", (S["sb"],)))
    assert owner("select status from branch_state where id = %s", (st,)) == [("draft",)]
    build(st)
    live = rendition_of("marcus")
    q("jim", "update room set branch_edits = false where id = %s", (uid("r_willow"),))
    refused("rosa", "select branch_publish(%s)", (st,), "switched off in this room")
    assert rendition_of("marcus") == live
    q("jim", "update room set branch_edits = true where id = %s", (uid("r_willow"),))
    q("rosa", "select branch_publish(%s)", (st,))                                         # no second person
    assert rendition_of("marcus") != live
    assert not owner("select to_regprocedure('vdr.branch_edit_approve(uuid)') is not null")[0][0]
    assert not owner("select to_regprocedure('vdr.branch_edit_send_back(uuid, text)') is not null")[0][0]
    # an edit made on another version cannot be drafted onto this one
    old = layer(S["sb"], kind="office_delta", base=1, ord_=3)
    q("rosa", "select branch_edit_request(%s, %s, 'old')", (S["sb"], old))
    refused("rosa", "select branch_draft(%s)", (S["sb"],), "made on v1")
    q("rosa", "select branch_layer_switch(%s, %s, false)", (S["sb"], old))
    q("jim", "update room set branch_edits = false where id = %s", (uid("r_willow"),))


# =============================================================================== never a version of main
def test_a_branch_is_never_a_version_of_main():
    assert owner("select version from file where id = %s", (uid("cim"),)) == [(2,)]
    assert owner("select count(*) from file_version where file_id = %s", (uid("cim"),)) == [(2,)]
    assert owner("select count(*) from branch_state where file_id = %s and published_at is not null", (uid("cim"),))[0][0] >= 8


# =============================================================================== the audit log and hard remove
def test_every_change_is_logged_and_hard_remove_is_admin_only():
    acts = {a for (a,) in owner("select distinct action from audit where action like 'branch.%%'")}
    assert {"branch.created", "branch.audience_added", "branch.audience_removed", "branch.layer_added", "branch.layer_off",
            "branch.layer_on", "branch.draft", "branch.published", "branch.follow_asked", "branch.follow_on", "branch.follow_off",
            "branch.frozen", "branch.unfrozen", "branch.end_set", "branch.edit_requested", "branch.removed"} <= acts
    assert not {"branch.edit_approved", "branch.edit_sent_back"} & acts                     # no edit approval since 050
    tmp = str(one("rosa", "select branch_create(%s, 'Temporary')", (uid("cim"),)))
    e = str(one("rosa", "select branch_audience_add(%s, %s, firm => %s)", (uid("cim"), tmp, uid("o_willowmech"))))
    st, _ = draft_and_publish("rosa", tmp)
    owner("""insert into view_session (code, account_id, file_id, branch_state_id) values ('zzzz0001', %s, %s, %s)""", (uid("tom"), uid("cim"), st))
    refused("ada", "select branch_purge(%s)", (tmp,), "Remove the branch first")
    q("rosa", "select branch_audience_remove(%s)", (e,))
    q("rosa", "select branch_remove(%s)", (tmp,))
    refused("rosa", "select branch_purge(%s)", (tmp,), "Only an Admin")
    refused("jim", "select branch_purge(%s)", (tmp,), "Only an Admin")                    # a Deal lead neither
    q("ada", "select branch_purge(%s)", (tmp,))
    assert owner("select count(*) from branch where id = %s", (tmp,)) == [(0,)]
    assert owner("select branch_state_id from view_session where code = 'zzzz0001'") == [(None,)]   # the visit stays
    was = owner("select detail->'was'->'branches'->0->>'name' from audit where action = 'branch.purged'")
    assert was == [("Temporary",)]
    assert owner("select audit_verify()") == [(0,)]


# =============================================================================== 039: keys per rendition
def test_a_person_holds_a_main_copy_and_a_branch_copy_of_one_version():
    f, r = uid("cim"), S["r_fs_3"]
    first = owner("insert into marked_copy (file_id, version, code, account_id) values (%s, 2, 'k0000001', %s) returning id", (f, uid("jim")))[0][0]
    owner("""insert into marked_copy (file_id, version, code, account_id, rendition_id, carried_from)
             values (%s, 2, 'k0000001', %s, %s, %s)""", (f, uid("jim"), r, first))           # view as: same code, carried across
    for sql, args in [("insert into marked_copy (file_id, version, code, account_id) values (%s, 2, 'k0000002', %s)", (f, uid("jim"))),
                      ("insert into marked_copy (file_id, version, code, account_id, rendition_id) values (%s, 2, 'k0000003', %s, %s)", (f, uid("jim"), r)),
                      ("insert into marked_copy (file_id, version, code, rendition_id) values (%s, 1, 'k0000001', %s)", (f, r))]:
        with pytest.raises(psycopg.errors.UniqueViolation):
            owner(sql, args)
    with pytest.raises(psycopg.Error, match="carried copy keeps"):                         # same version, same rendition
        owner("insert into marked_copy (file_id, version, code, account_id, carried_from) values (%s, 2, 'k0000001', %s, %s)", (f, uid("jim"), first))
    owner("insert into marked_copy (file_id, version, code) values (%s, 2, 'k0000004'), (%s, 2, 'k0000005')", (f, f))   # spares stay many
    owner("delete from marked_copy where code like 'k%%'")


def test_branch_rows_of_text_chunks_and_sheets_sit_beside_mains():
    f, r = uid("cim"), S["r_fs_3"]
    assert owner("select status from file_text where file_id = %s and version = 2", (f,)) == [("queued",)]   # 039's queue_text
    owner("insert into file_text (file_id, version, rendition_id) values (%s, 2, %s)", (f, r))
    worker("insert into doc_chunk (file_id, version, page, source) values (%s, 2, 1, 'file')", (f,))
    worker("insert into doc_chunk (file_id, version, page, source, rendition_id) values (%s, 2, 1, 'file', %s)", (f, r))
    owner("insert into sheet_layout (file_id, version, storage_key, wrapped_key, aad, sheets) values (%s, 2, 'k', '\\x00', 'a', 1)", (f,))
    owner("insert into sheet_layout (file_id, version, storage_key, wrapped_key, aad, sheets, rendition_id) values (%s, 2, 'k', '\\x00', 'a', 1, %s)", (f, r))
    owner("insert into sheet_number (file_id, version, sheet_no, row_no, col_no, digits, rendition_id) values (%s, 2, 1, 1, 1, '42', %s)", (f, r))
    for sql, args in [("insert into file_text (file_id, version) values (%s, 2)", (f,)),
                      ("insert into file_text (file_id, version, rendition_id) values (%s, 2, %s)", (f, r)),
                      ("insert into doc_chunk (file_id, version, page, source) values (%s, 2, 1, 'file')", (f,)),
                      ("insert into doc_chunk (file_id, version, page, source, rendition_id) values (%s, 2, 1, 'file', %s)", (f, r)),
                      ("insert into sheet_layout (file_id, version, storage_key, wrapped_key, aad, sheets) values (%s, 2, 'k', '\\x00', 'a', 1)", (f,))]:
        with pytest.raises(psycopg.errors.UniqueViolation):
            (worker if "doc_chunk" in sql else owner)(sql, args)
    # the worker's statements name no key and touch main's row only
    from dataroom import worker as w
    with psycopg.connect(WORKER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        w._text_status(c, f, 2, "reading")
        w._text_status(c, f, 1, "superseded")
    assert owner("select version, rendition_id is null, status from file_text where file_id = %s order by 1, 2", (f,)) == [
        (1, True, "superseded"), (2, False, "queued"), (2, True, "reading")]
    owner("delete from sheet_number where file_id = %s", (f,))
    owner("delete from sheet_layout where file_id = %s", (f,))
    worker("delete from doc_chunk where file_id = %s", (f,))
    owner("delete from file_text where file_id = %s and rendition_id is not null", (f,))
    assert w.backfill(WORKER) >= 0                                                         # the backfill's statement still runs


# =============================================================================== what it costs
def test_what_my_rendition_costs():
    """Resolved once per open (into view_session.rendition_id, Package G), never per page. Measured here
    for a person on a branch (Priya, a person entry and a child under a parent) and on no branch (Tom)."""
    took = {}
    with psycopg.connect(APP) as c:
        c.add_notice_handler(lambda d: took.update([d.message_primary.split("=")]))
        c.execute("set search_path = vdr, public")
        for who in ("priya", "tom", "dana"):
            c.execute("select set_config('vdr.account_id', %s, false)", (uid(who),))
            for fn in ("my_rendition", "can_view_file"):
                c.execute(f"""do $$ declare t timestamptz := clock_timestamp(); x text;
                              begin for i in 1..2000 loop x := vdr.{fn}('{uid("cim")}'::uuid)::text; end loop;
                                    raise notice '{who}.{fn}=%', extract(epoch from clock_timestamp() - t) * 1e6 / 2000; end $$""")
    us = {k: float(v) for k, v in took.items()}
    print("\n" + ", ".join(f"{k} {v:.0f} us" for k, v in sorted(us.items())))
    for who in ("priya", "tom", "dana"):
        assert us[f"{who}.my_rendition"] < us[f"{who}.can_view_file"] + 1500


# =============================================================================== 039 to 041 apply under live work
def test_new_migrations_apply_while_a_session_is_using_the_copy_functions():
    """The live API keeps pooled connections whose plpgsql has cached marked_copy's row type. 039 changes
    marked_copy's keys and 040 adds a column to view_session; the same connection must go on working,
    and no migration may wait long for its locks. Rows are planted first so the index builds have work."""
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            if m.name < "039_":
                c.execute(m.read_text())
    seed()
    worker("""insert into doc_chunk (file_id, version, page, source, body)
             select %s, 2, p, 'file', 'page ' || p from generate_series(1, 5000) p""", (uid("cim"),))
    owner("""insert into marked_copy (file_id, version, code, status)
             select %s, 1, lpad(to_hex(p), 8, '0'), 'ready' from generate_series(1, 2000) p""", (uid("cim"),))

    def visit(c, who):
        with c.transaction():
            c.execute("select set_config('vdr.account_id', %s, true)", (uid(who),))
            sid = c.execute("select session_id from open_document(%s, '203.0.113.9', 'test')", (uid("cim"),)).fetchone()[0]
            assert c.execute("select * from session_copy(%s)", (sid,)).fetchone() is not None

    with psycopg.connect(APP) as live:
        live.execute("set search_path = vdr, public")
        live.commit()
        visit(live, "dana")
        took = {}
        for m in NEW:
            t = time.perf_counter()
            with psycopg.connect(OWNER) as mig:              # as scripts/migrate.sh: one transaction per file
                mig.execute(m.read_text())
                mig.commit()
            took[m.name] = time.perf_counter() - t
        print("\n" + ", ".join(f"{k} applied in {v * 1000:.0f} ms" for k, v in took.items()))
        assert all(v < 3 for v in took.values())
        visit(live, "dana")
        visit(live, "priya")
    assert owner("select count(*), count(rendition_id) from marked_copy where account_id is not null") == [(2, 0)]
    assert worker("select count(*) from doc_chunk")[0][0] == 5000
