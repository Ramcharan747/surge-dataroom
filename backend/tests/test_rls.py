"""Proves the access rules at the database itself, connected as the API's own role.

If any of these fail, an API bug could expose another deal's files. They run against a
throwaway database (VDR_OWNER_DSN / VDR_APP_DSN), never against real data.
"""
import os
from contextlib import contextmanager
from pathlib import Path

import psycopg
import pytest

OWNER, APP = os.environ.get("VDR_OWNER_DSN"), os.environ.get("VDR_APP_DSN")
pytestmark = pytest.mark.skipif(not (OWNER and APP), reason="set VDR_OWNER_DSN and VDR_APP_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
ID = {}


def uid(n):  # stable, readable ids: uid("jane") is the same every run
    return ID.setdefault(n, f"00000000-0000-4000-8000-{len(ID) + 1:012d}")


@pytest.fixture(scope="module", autouse=True)
def database():
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
        c.execute("set search_path = vdr, public")
        for o in ["surge", "northgate", "harbor_ridge", "tessellate", "willow_mech", "other"]:
            c.execute("insert into org (id, name, domain) values (%s, %s, %s)", (uid("o_" + o), o, o + ".example"))
        people = [("jim", "surge", True), ("jane", "northgate", False), ("marcus", "northgate", False),
                  ("priya", "harbor_ridge", False), ("daniel", "tessellate", False), ("tom", "willow_mech", False),
                  ("owen", "other", False), ("stranger", "other", False)]
        for n, o, staff in people:
            c.execute("insert into account (id, email, name, org_id, is_staff) values (%s, %s, %s, %s, %s)",
                      (uid(n), f"{n}@{o}.example", n, uid("o_" + o), staff))
        for r in ["willow", "harbor"]:
            c.execute("insert into room (id, name, kind) values (%s, %s, 'deal')", (uid("r_" + r), r))
        groups = [("lenders", "willow", ["jane", "marcus", "priya"]), ("coinv", "willow", ["daniel"]),
                  ("seller", "willow", ["tom"]), ("h_lenders", "harbor", ["owen"])]
        for g, r, members in groups:
            c.execute("insert into room_group (id, room_id, name, access_ends_at, can_ask) values (%s, %s, %s, now() + interval '30 days', true)",
                      (uid("g_" + g), uid("r_" + r), g))
            for m in members:
                c.execute("insert into membership (group_id, account_id, status, terms_accepted_at) values (%s, %s, 'active', now())",
                          (uid("g_" + g), uid(m)))
        for f, r, inbox in [("fin", "willow", False), ("legal", "willow", False), ("hr", "willow", False),
                            ("inbox", "willow", True), ("h_fin", "harbor", False)]:
            c.execute("insert into folder (id, room_id, name, is_inbox) values (%s, %s, %s, %s)", (uid("f_" + f), uid("r_" + r), f, inbox))
        for f, g, lvl in [("fin", "lenders", "view"), ("fin", "coinv", "download_marked"), ("legal", "lenders", "view"),
                          ("inbox", "seller", "upload"), ("h_fin", "h_lenders", "view")]:
            c.execute("insert into folder_perm values (%s, %s, %s)", (uid("f_" + f), uid("g_" + g), lvl))
        for name, fo, r, st in [("cim", "fin", "willow", "published"), ("qoe", "fin", "willow", "unpublished"),
                                ("nda", "legal", "willow", "published"), ("census", "hr", "willow", "published"),
                                ("h_cim", "h_fin", "harbor", "published")]:
            c.execute("insert into file (id, room_id, folder_id, name, kind, status, uploaded_by) values (%s, %s, %s, %s, 'pdf', %s, %s)",
                      (uid("x_" + name), uid("r_" + r), uid("f_" + fo), name, st, uid("jim")))
        threads = [("t_internal", "cim", "internal", None, None), ("t_ng", "cim", "org", "northgate", None),
                   ("t_tp", "cim", "org", "tessellate", None), ("t_group", None, "group", None, "lenders"),
                   ("t_all_hr", "census", "all", None, None)]
        for t, f, vis, o, g in threads:
            c.execute("insert into thread (id, room_id, file_id, visibility, vis_org_id, vis_group_id, created_by) values (%s,%s,%s,%s,%s,%s,%s)",
                      (uid(t), uid("r_willow"), f and uid("x_" + f), vis, o and uid("o_" + o), g and uid("g_" + g), uid("jim")))
            c.execute("insert into comment (thread_id, author_id, body) values (%s, %s, %s)", (uid(t), uid("jim"), t))
    yield


@contextmanager
def as_user(name=None):
    """One API request: a transaction as vdr_app with the caller's identity set. Always rolled back."""
    with psycopg.connect(APP) as c:
        c.execute("set search_path = vdr, public")
        if name:
            c.execute("select set_config('vdr.account_id', %s, true)", (uid(name),))
        yield c
        c.rollback()


def names(c, table, col="name"):
    return {r[0] for r in c.execute(f"select {col} from {table}")}


def thread_names(c):
    return {r[0] for r in c.execute("select body from comment")}


def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        return c.execute(sql, args)


def test_api_role_cannot_bypass_the_rules():
    with as_user() as c:
        sup, byp = c.execute("select rolsuper, rolbypassrls from pg_roles where rolname = current_user").fetchone()
        owned = c.execute("select count(*) from pg_tables where schemaname = 'vdr' and tableowner = current_user").fetchone()[0]
    assert (sup, byp, owned) == (False, False, 0)


def test_no_identity_sees_nothing():
    with as_user() as c:
        for t in ["org", "account", "room", "room_group", "membership", "folder", "folder_perm", "file",
                  "view_session", "thread", "comment", "audit"]:
            assert c.execute(f"select count(*) from {t}").fetchone()[0] == 0, t


def test_someone_with_no_membership_sees_nothing():
    with as_user("stranger") as c:
        assert names(c, "room") == set() and names(c, "file") == set() and names(c, "folder") == set()


def test_lender_sees_only_published_files_in_shared_folders():
    with as_user("jane") as c:
        assert names(c, "room") == {"willow"}
        assert names(c, "folder") == {"fin", "legal"}          # hr and inbox do not exist for her
        assert names(c, "file") == {"cim", "nda"}              # not qoe (unpublished), census (hr), h_cim (other room)


def test_outside_people_never_see_each_other():
    with as_user("jane") as c:
        assert names(c, "account") == {"jane"}
        assert names(c, "org") == {"northgate"}
        assert names(c, "room_group") == {"lenders"}
        assert c.execute("select count(*) from membership").fetchone()[0] == 1
        assert c.execute("select count(*) from folder_perm").fetchone()[0] == 0


def test_other_room_is_invisible_even_by_id():
    with as_user("jane") as c:
        assert c.execute("select count(*) from file where id = %s", (uid("x_h_cim"),)).fetchone()[0] == 0
        assert c.execute("select count(*) from room where id = %s", (uid("r_harbor"),)).fetchone()[0] == 0
    with as_user("owen") as c:
        assert names(c, "file") == {"h_cim"}


def test_levels():
    with as_user("daniel") as c:
        assert names(c, "file") == {"cim"}
        assert c.execute("select my_level(%s)", (uid("f_fin"),)).fetchone()[0] == "download_marked"
    with as_user("jane") as c:
        assert c.execute("select my_level(%s)", (uid("f_fin"),)).fetchone()[0] == "view"
        assert c.execute("select my_level(%s)", (uid("f_hr"),)).fetchone()[0] is None


def test_upload_only_person_can_add_but_not_browse():
    with as_user("tom") as c:
        assert names(c, "folder") == {"inbox"} and names(c, "file") == set()
        c.execute("insert into file (room_id, folder_id, name, kind, uploaded_by) values (%s, %s, 'ar_aging', 'xlsx', %s)",
                  (uid("r_willow"), uid("f_inbox"), uid("tom")))
        assert names(c, "file") == {"ar_aging"}                 # sees his own upload only
    for folder, status, who in [("fin", "checking", "tom"), ("inbox", "published", "tom"), ("inbox", "checking", "jane")]:
        with as_user("tom") as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("insert into file (room_id, folder_id, name, kind, status, uploaded_by) values (%s, %s, 'x', 'pdf', %s, %s)",
                      (uid("r_willow"), uid("f_" + folder), status, uid(who)))


def test_outside_people_cannot_change_anything_they_were_not_given():
    with as_user("jane") as c:
        assert c.execute("update file set status = 'published' where name = 'qoe'").rowcount == 0
        assert c.execute("update file set name = 'hacked'").rowcount == 0
        assert c.execute("delete from file").rowcount == 0
        assert c.execute("update membership set access_ends_at = now() + interval '10 years'").rowcount == 0
        assert c.execute("update room_group set access_ends_at = now() + interval '10 years'").rowcount == 0
    for sql in ["insert into folder_perm values (%(hr)s, %(g)s, 'view')",
                "insert into membership (group_id, account_id, status) values (%(coinv)s, %(me)s, 'active')",
                "insert into room (name, kind) values ('mine', 'deal')"]:
        with as_user("jane") as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute(sql, {"hr": uid("f_hr"), "g": uid("g_lenders"), "coinv": uid("g_coinv"), "me": uid("jane")})


def test_comments_are_only_seen_by_whoever_they_were_shared_with():
    with as_user("jane") as c:
        assert thread_names(c) == {"t_ng", "t_group"}          # her firm's thread and the group's; never internal
    with as_user("priya") as c:
        assert thread_names(c) == {"t_group"}                   # same group, different firm: not Northgate's thread
    with as_user("daniel") as c:
        assert thread_names(c) == {"t_tp"}
    with as_user("tom") as c:
        assert thread_names(c) == set()
    with as_user("jim") as c:
        assert thread_names(c) == {"t_internal", "t_ng", "t_tp", "t_group", "t_all_hr"}


def test_outside_person_can_only_ask_their_own_firm_thread():
    with as_user("jane") as c:
        c.execute("insert into thread (room_id, file_id, visibility, vis_org_id, created_by) values (%s, %s, 'org', %s, %s)",
                  (uid("r_willow"), uid("x_cim"), uid("o_northgate"), uid("jane")))
        c.execute("insert into comment (thread_id, author_id, body) values (%s, %s, 'reply')", (uid("t_ng"), uid("jane")))
    bad = [("insert into thread (room_id, visibility, created_by) values (%(r)s, 'internal', %(me)s)", "internal"),
           ("insert into thread (room_id, visibility, created_by) values (%(r)s, 'all', %(me)s)", "everyone"),
           ("insert into thread (room_id, visibility, vis_org_id, created_by) values (%(r)s, 'org', %(tp)s, %(me)s)", "another firm"),
           ("insert into thread (room_id, file_id, visibility, vis_org_id, created_by) values (%(r)s, %(census)s, 'org', %(ng)s, %(me)s)", "hidden file"),
           ("insert into comment (thread_id, author_id, body) values (%(t_tp)s, %(me)s, 'x')", "another firm's thread"),
           ("insert into comment (thread_id, author_id, body) values (%(t_group)s, %(me)s, 'x')", "a thread other firms can read"),
           ("insert into comment (thread_id, author_id, body) values (%(t_ng)s, %(jim)s, 'x')", "as someone else")]
    args = {"r": uid("r_willow"), "me": uid("jane"), "tp": uid("o_tessellate"), "ng": uid("o_northgate"),
            "census": uid("x_census"), "t_tp": uid("t_tp"), "t_ng": uid("t_ng"), "t_group": uid("t_group"), "jim": uid("jim")}
    for sql, what in bad:
        with as_user("jane") as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute(sql, args)
            pytest.fail(f"allowed a thread or comment to {what}")


@pytest.mark.parametrize("change, undo", [
    ("update membership set status = 'paused' where account_id = %(jane)s", "update membership set status = 'active' where account_id = %(jane)s"),
    ("update membership set access_ends_at = now() - interval '1 minute' where account_id = %(jane)s", "update membership set access_ends_at = null where account_id = %(jane)s"),
    ("update room_group set access_ends_at = now() - interval '1 minute' where id = %(g)s", "update room_group set access_ends_at = now() + interval '30 days' where id = %(g)s"),
    ("update membership set terms_accepted_at = null where account_id = %(jane)s", "update membership set terms_accepted_at = now() where account_id = %(jane)s"),
    ("update account set status = 'disabled' where id = %(jane)s", "update account set status = 'active' where id = %(jane)s"),
    ("update room set closed_at = now() where id = %(r)s", "update room set closed_at = null where id = %(r)s"),
], ids=["paused", "own access expired", "group access expired", "terms not accepted", "account disabled", "room closed"])
def test_access_stops_the_moment_it_is_withdrawn(change, undo):
    args = {"jane": uid("jane"), "g": uid("g_lenders"), "r": uid("r_willow")}
    owner(change, args)
    try:
        with as_user("jane") as c:
            assert names(c, "file") == set() and names(c, "room") == set() and thread_names(c) == set()
    finally:
        owner(undo, args)
    with as_user("jane") as c:
        assert names(c, "file") == {"cim", "nda"}


def test_accepting_terms_is_the_only_thing_an_invited_person_can_do():
    owner("update membership set terms_accepted_at = null, status = 'invited' where account_id = %s", (uid("jane"),))
    try:
        with psycopg.connect(APP, autocommit=True) as c:
            c.execute("set search_path = vdr, public")
            with c.transaction():
                c.execute("select set_config('vdr.account_id', %s, true)", (uid("jane"),))
                assert names(c, "file") == set()
                c.execute("select accept_terms(%s)", (uid("g_lenders"),))
                assert names(c, "file") == {"cim", "nda"}
    finally:
        owner("update membership set terms_accepted_at = now(), status = 'active' where account_id = %s", (uid("jane"),))


def test_staff_see_everything():
    with as_user("jim") as c:
        assert names(c, "room") == {"willow", "harbor"}
        assert {"cim", "qoe", "nda", "census", "h_cim"} <= names(c, "file")
        assert len(names(c, "account")) == 8


def test_audit_log_is_append_only_and_tamper_evident():
    with psycopg.connect(APP, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        for k in range(3):
            with c.transaction():
                c.execute("select set_config('vdr.account_id', %s, true)", (uid("jane"),))
                c.execute("select log('file.viewed', %s, %s)", (uid("r_willow"), psycopg.types.json.Jsonb({"n": k})))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("insert into audit (action, hash) values ('forged', '\\x00')")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("delete from audit")
    for sql in ["update audit set action = 'edited'", "delete from audit", "truncate audit"]:
        with pytest.raises(psycopg.errors.RaiseException):      # even the owner is stopped by the trigger
            owner(sql)
    assert owner("select audit_verify()").fetchone()[0] == 0
    with as_user("jane") as c:
        assert c.execute("select count(*) from audit").fetchone()[0] == 0      # outside people cannot read the log
    with as_user("jim") as c:
        assert c.execute("select count(*) from audit where actor_id = %s", (uid("jane"),)).fetchone()[0] >= 3
    # Someone with full database rights who switches the trigger off and edits a row is still caught.
    owner("alter table audit disable trigger audit_no_change")
    owner("update audit set detail = '{\"n\": 99}' where id = (select min(id) from audit)")
    owner("alter table audit enable trigger audit_no_change")
    assert owner("select audit_verify()").fetchone()[0] >= 1
