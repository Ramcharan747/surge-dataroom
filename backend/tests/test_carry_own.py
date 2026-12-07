"""A person's own copy carried to the next version (037): redacting several boxes in a row, each saved as
its own version, never marks the saver's copy from nothing; the carried copy is a new row with the same
code, its pixels are exactly what carrying produces, codes still lead to one person, a copy still being
built is not waited for, and nobody who has lost access is carried. Slow (the robust layer)."""
import os
from pathlib import Path

import numpy as np
import psycopg
import pytest

pytest.importorskip("trustmark")
from dataroom import copies, pipeline, redact, robust, worker  # noqa: E402
from dataroom.crypto import Master, encrypt_bytes  # noqa: E402
from dataroom.storage import LocalStore  # noqa: E402
from test_pipeline import make_pdf  # noqa: E402

KEY = b"m" * 32
OWNER, APP, WORKER = (os.environ.get(k) for k in ("VDR_OWNER_DSN", "VDR_APP_DSN", "VDR_WORKER_DSN"))
pytestmark = pytest.mark.skipif(not (OWNER and APP and WORKER), reason="set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
ID = {}
S = {}                                   # shared between the ordered tests below


def uid(n):
    return ID.setdefault(n, f"00000000-0000-4000-9100-{len(ID) + 1:012d}")


def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


def as_(who, sql, args=()):
    with psycopg.connect(APP) as c:
        c.execute("set search_path = vdr, public")
        c.execute("select set_config('vdr.account_id', %s, true)", (uid(who),))
        row = c.execute(sql, args).fetchone()
        c.commit()
        return row


def open_doc(who):
    row = as_(who, "select * from open_document(%s, '203.0.113.9', 'test')", (uid("cim"),))
    return dict(zip(["session", "copy", "code", "status", "pages_done", "reused"], (str(row[0]), str(row[1]), *row[2:])))


def new_version(who, pdf: Path, source="redaction") -> int:
    v = owner("select version from file where id = %s", (uid("cim"),))[0][0] + 1
    key = f"files/cim/v{v}.pdf"
    wrapped, blob = encrypt_bytes(pdf.read_bytes(), S["master"], f"{uid('cim')}/{v}")
    S["store"].put(key, blob)
    got = as_(who, "select add_version(%s, %s, 0, null, %s, %s, %s, null, %s, null)",
              (uid("cim"), S["pages"], key, wrapped, f"{uid('cim')}/{v}", source))[0]
    owner("update file_gate set scan = 'clean'")                 # a version made here skipped the gate (020), which holds it
    S["pdf"][got] = pdf
    return got


def redacted(page: int) -> Path:
    """The current version with one more box on `page`, cleaned as the sandbox check leaves it."""
    v = owner("select version from file where id = %s", (uid("cim"),))[0][0]
    tmp = S["tmp"]
    raw, out = tmp / f"raw{v + 1}.pdf", tmp / f"v{v + 1}.pdf"
    redact.apply(S["pdf"][v], [redact.Box(page, 0.2, 0.1 + 0.1 * (v % 7), 0.4, 0.06)], raw)   # a new spot each time
    pipeline.clean_pdf(raw, out)
    return out


def run_one() -> bool:
    return worker.run_once(WORKER, S["store"], S["master"], KEY, kinds=("mark_copy",))


def run_all() -> int:
    n = 0
    while run_one():
        n += 1
    return n


def copy_of(who, v):
    rows = owner("""select id::text, code, status, pages_done, carried_from::text from marked_copy
                    where file_id = %s and version = %s and account_id = %s""", (uid("cim"), v, uid(who)))
    return dict(zip(["id", "code", "status", "pages_done", "carried_from"], rows[0])) if rows else None


def job_of(copy_id):
    rows = owner("select priority, payload, status from job where kind = 'mark_copy' and payload->>'copy' = %s", (copy_id,))
    return dict(zip(["priority", "payload", "status"], rows[0])) if rows else None


@pytest.fixture(scope="module", autouse=True)
def db(tmp_path_factory):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
        c.execute("set search_path = vdr, public")
        for o in ["surge", "northgate"]:
            c.execute("insert into org (id, name) values (%s, %s)", (uid("o_" + o), o))
        for n, o, staff in [("jim", "surge", True), ("sam", "surge", True), ("jane", "northgate", False), ("priya", "northgate", False)]:
            c.execute("insert into account (id, email, name, org_id, is_staff, role) values (%s, %s, %s, %s, %s, %s)",
                      (uid(n), n + "@x.example", n, uid("o_" + o), staff, "member" if staff else None))
        c.execute("insert into room (id, name, kind) values (%s, 'willow', 'deal')", (uid("room"),))
        c.execute("insert into room_group (id, room_id, name, access_ends_at) values (%s, %s, 'lenders', now() + interval '30 days')", (uid("g"), uid("room")))
        for n in ["jane", "priya"]:
            c.execute("insert into membership (group_id, account_id, status, terms_accepted_at) values (%s, %s, 'active', now())", (uid("g"), uid(n)))
        c.execute("insert into folder (id, room_id, name) values (%s, %s, 'fin')", (uid("fin"), uid("room")))
        c.execute("insert into folder_perm values (%s, %s, 'view')", (uid("fin"), uid("g")))
    tmp = tmp_path_factory.mktemp("carry")
    S.update(tmp=tmp, store=LocalStore(tmp / "store"), master=Master(os.urandom(32)), pdf={}, pages=3)
    v1 = tmp / "v1.pdf"
    pipeline.clean_pdf(make_pdf(tmp / "upload.pdf", pages=3), v1)
    wrapped, blob = encrypt_bytes(v1.read_bytes(), S["master"], uid("cim"))
    S["store"].put("files/cim/v1.pdf", blob)
    owner("""insert into file (id, room_id, folder_id, name, kind, status, uploaded_by, storage_key, wrapped_key, pages)
             values (%s, %s, %s, 'cim', 'pdf', 'published', %s, 'files/cim/v1.pdf', %s, 3)""",
          (uid("cim"), uid("room"), uid("fin"), uid("jim"), wrapped))
    owner("""insert into file_version (file_id, version, storage_key, wrapped_key, aad, pages, bytes)
             values (%s, 1, 'files/cim/v1.pdf', %s, %s, 3, 0) on conflict (file_id, version) do update
             set storage_key = excluded.storage_key, wrapped_key = excluded.wrapped_key, aad = excluded.aad, pages = 3""",
          (uid("cim"), wrapped, uid("cim")))
    owner("update file_gate set scan = 'clean'")
    S["pdf"][1] = v1
    yield


def same_pixels(a_id, b_id, pages=3):
    return all(np.array_equal(copies.load_base(S["store"], S["master"], a_id, n), copies.load_base(S["store"], S["master"], b_id, n))
               for n in range(1, pages + 1))


def test_back_to_back_redactions_carry_the_savers_own_copy(monkeypatch):
    for who in ("jim", "jane", "priya"):
        open_doc(who)
    run_all()                                                         # everyone's copy of version 1, and the next spare, ready
    first = copy_of("jim", 1)
    assert first["status"] == "ready" and first["carried_from"] is None
    S["jim_code"] = first["code"]

    tm, calls = robust._model(), [0]
    real = tm.encode
    monkeypatch.setattr(tm, "encode", lambda *a, **k: (calls.__setitem__(0, calls[0] + 1), real(*a, **k))[1])
    tiles = len(robust.tiles(1584, copies.WIDTH))                     # a Letter page at the copies' width
    prev = first
    for k, page in enumerate((2, 3, 2), start=2):                    # three saves in a row, each its own version
        v = new_version("jim", redacted(page))
        assert v == k
        mine = copy_of("jim", v)
        # a new row, same code, carried from his copy of the version before; first in the queue
        assert mine["id"] != prev["id"] and mine["code"] == S["jim_code"] and mine["carried_from"] == prev["id"]
        job = job_of(mine["id"])
        assert job["priority"] == 10 and job["payload"]["source"] == prev["id"] and job["payload"]["from"] == v - 1
        before = calls[0]
        assert run_one()                                              # the very next job is his
        assert copy_of("jim", v)["status"] == "ready" and copy_of("jim", v)["pages_done"] == 3
        assert 0 < calls[0] - before < tiles                         # a few tiles under the box, not a page marked from nothing
        # the copy he had stays exactly as it was: its row still means those pages of that version
        assert owner("select version, status, code from marked_copy where id = %s", (prev["id"],)) == [(v - 1, "ready", S["jim_code"])]
        reopen = open_doc("jim")
        assert reopen["reused"] and reopen["copy"] == mine["id"] and reopen["status"] == "ready" and reopen["code"] == S["jim_code"]
        prev = copy_of("jim", v)
        # the spare marked from nothing for this version has not even started: nothing was waiting for it
        assert owner("""select count(*) from marked_copy where file_id = %s and version = %s and account_id is null and status = 'ready'""",
                     (uid("cim"), v))[0][0] <= 1
    S["jim_v4"] = prev["id"]
    assert owner("select count(*) from audit where action = 'file.version_added' and (detail->>'own_copy_carried')::boolean")[0][0] == 3


def test_carried_pixels_are_what_carrying_the_same_mark_produces():
    """Each carried page equals, pixel for pixel, the same mark carried in place through the same versions
    (035's carry, which test_copies and test_warm hold to build_copy); untouched pages equal build_copy."""
    store, master, code = S["store"], S["master"], S["jim_code"]
    copies.build_copy(S["pdf"][1], "ref", code, KEY, master, store)
    for v in (2, 3, 4):
        copies.carry_copy(S["pdf"][v - 1], S["pdf"][v], "ref", code, KEY, master, store)
    assert same_pixels(S["jim_v4"], "ref")
    copies.build_copy(S["pdf"][4], "fresh", code, KEY, master, store)
    assert np.array_equal(copies.load_base(store, master, S["jim_v4"], 1), copies.load_base(store, master, "fresh", 1))   # never redacted
    for n in (2, 3):                                                   # redacted: reads as his, as well as a fresh copy does
        got, want = robust.read(copies.load_base(store, master, S["jim_v4"], n), KEY), robust.read(copies.load_base(store, master, "fresh", n), KEY)
        assert got[0] == code and got[1] >= want[1] - 1


def test_a_code_still_leads_to_one_person():
    code = S["jim_code"]
    rows = owner("select version, account_id::text, carried_from is null from marked_copy where code = %s order by version", (code,))
    assert [r[0] for r in rows] == [1, 2, 3, 4] and {r[1] for r in rows} == {uid("jim")}
    assert [r[2] for r in rows] == [True, False, False, False]        # one first row; the rest name where they came from
    # the leak path (api.trace_file) reads the code from the pages and looks it up among the file's copies: his
    base = copies.load_base(S["store"], S["master"], S["jim_v4"], 1)
    assert robust.read(base, KEY)[0] == code
    # no other row can take his code: not a new copy, not a carried one for someone else, not two in one version
    jane = copy_of("jane", 1)
    with pytest.raises(psycopg.errors.UniqueViolation):
        owner("insert into marked_copy (file_id, version, code) values (%s, 9, %s)", (uid("cim"), code))
    with pytest.raises(psycopg.errors.CheckViolation):
        owner("insert into marked_copy (file_id, version, code, account_id, carried_from) values (%s, 9, %s, %s, %s)",
              (uid("cim"), code, uid("jane"), copy_of("jim", 4)["id"]))
    with pytest.raises(psycopg.errors.CheckViolation):
        owner("insert into marked_copy (file_id, version, code, account_id, carried_from) values (%s, 9, %s, %s, %s)",
              (uid("cim"), code, uid("jim"), jane["id"]))
    with pytest.raises(psycopg.errors.UniqueViolation):
        owner("insert into marked_copy (file_id, version, code, account_id, carried_from) values (%s, 4, %s, %s, %s)",
              (uid("cim"), code, uid("jim"), copy_of("jim", 3)["id"]))
    with pytest.raises(psycopg.errors.UniqueViolation):                # a spare cannot be handed a code already carried
        owner("update marked_copy set code = %s where id = (select id from marked_copy where file_id = %s and account_id is null limit 1)",
              (code, uid("cim")))
    assert jane["code"] != code and copy_of("jane", 4) is None         # she has not opened the new versions


def test_someone_coming_back_gets_their_own_copy_carried_when_no_spare_is_ready():
    run_all()
    # the spare of this version is still being marked from nothing (held here so the test decides the order)
    spare = owner("select id::text from marked_copy where file_id = %s and version = 4 and account_id is null and status = 'ready'", (uid("cim"),))[0][0]
    owner("update marked_copy set status = 'queued', pages_done = 0 where id = %s", (spare,))
    owner("insert into job (kind, file_id, payload, status) values ('mark_copy', %s, jsonb_build_object('copy', %s::text), 'cancelled')", (uid("cim"), spare))
    jane = open_doc("jane")                                           # her copy is of version 1; three redactions since
    mine = copy_of("jane", 4)
    assert jane["copy"] == mine["id"] and mine["carried_from"] == copy_of("jane", 1)["id"] and mine["code"] == copy_of("jane", 1)["code"]
    assert job_of(mine["id"])["priority"] == 10
    assert owner("select detail->>'carried' from audit where action = 'file.opened' order by at desc limit 1") == [("true",)]
    assert run_one() and copy_of("jane", 4)["status"] == "ready"
    copies.build_copy(S["pdf"][1], "jane-ref", mine["code"], KEY, S["master"], S["store"])
    copies.carry_copy(S["pdf"][1], S["pdf"][4], "jane-ref", mine["code"], KEY, S["master"], S["store"])
    assert same_pixels(mine["id"], "jane-ref")
    assert owner("select account_id from marked_copy where id = %s", (spare,)) == [(None,)]     # the spare is left for someone new
    # a ready spare still goes first: instant, where carrying takes a second or two
    owner("update job set status = 'queued' where payload->>'copy' = %s", (spare,))
    run_all()
    assert owner("select count(*) from marked_copy where file_id = %s and version = 4 and account_id is null and status = 'ready'", (uid("cim"),))[0][0] == 1
    priya = open_doc("priya")
    assert copy_of("priya", 4)["carried_from"] is None and priya["status"] == "ready" and priya["code"] != copy_of("priya", 1)["code"]


def test_a_copy_still_being_built_is_not_waited_for(monkeypatch):
    run_all()
    sam = open_doc("sam")                                             # his first copy, still being built
    owner("update marked_copy set status = 'building', pages_done = 1 where id = %s", (sam["copy"],))
    owner("update job set status = 'cancelled' where status = 'queued'")
    v = new_version("sam", redacted(1))
    assert copy_of("sam", v) is None                                  # nothing ready to carry: today's path (the spare)
    assert owner("select count(*) from job where kind = 'mark_copy' and payload ? 'source' and status = 'queued'")[0][0] == 0
    # a carry queued from a copy that then stopped being ready is marked from nothing instead of failing
    run_all()
    v = new_version("jim", redacted(3))
    mine = copy_of("jim", v)
    assert mine["carried_from"] == S["jim_v4"]                        # his newest ready copy (he never opened sam's version)
    owner("update marked_copy set status = 'failed' where id = %s", (mine["carried_from"],))
    built, real = [], worker.build_copy
    monkeypatch.setattr(worker, "build_copy", lambda *a, **k: (built.append(a[1]), real(*a, **k))[1])
    assert run_one()
    assert built == [mine["id"]] and copy_of("jim", v)["status"] == "ready"
    copies.build_copy(S["pdf"][v], "jim-fresh", mine["code"], KEY, S["master"], S["store"])
    assert same_pixels(mine["id"], "jim-fresh")


def test_nobody_without_access_is_carried_and_uploads_are_not_carried():
    run_all()
    owner("update membership set status = 'removed' where account_id = %s", (uid("priya"),))
    v = new_version("jim", redacted(2))
    assert copy_of("priya", v) is None
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        open_doc("priya")
    assert copy_of("priya", v) is None
    run_all()
    up = make_pdf(S["tmp"] / "other.pdf", pages=3)
    clean = S["tmp"] / "upload-v.pdf"
    pipeline.clean_pdf(up, clean)
    v = new_version("jim", clean, source="upload")                     # a whole new document: marked from nothing, as before
    assert copy_of("jim", v) is None
    assert owner("select count(*) from job where kind = 'mark_copy' and payload ? 'source' and status = 'queued'")[0][0] == 0
