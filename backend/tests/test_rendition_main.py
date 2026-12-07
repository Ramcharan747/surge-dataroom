"""Package A, the seams (migration 038, dataroom/seams.py, worker.register_kind): nothing anyone is served
changes. Every existing path (open, page, thumbnail, find, search, download, trace, compare, sheets,
editing) still serves main and writes rows whose rendition_id is null (main), even with a rendition and a
layer planted on the file whose blob does not exist. my_rendition() is main for everyone who may see a
file and null for anyone else; rendition_blob() gives main's bytes or a queued build, never other bytes.
Originals, layers and rendition recipes refuse to be rewritten. The route and job-kind registries work
without api.py or worker.py being edited. And 038 applies under a live session that keeps working.

People: Jim (Surge), Jane (lender in the room), Omar (lender in no group of the room)."""
import io
import os
import re
import shutil
import time
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from dataroom import jobs, seams, worker
from dataroom.jobs import Pool

OWNER, APP, WORKER = (os.environ.get(k) for k in ("VDR_OWNER_DSN", "VDR_APP_DSN", "VDR_WORKER_DSN"))
needs_db = pytest.mark.skipif(not (OWNER and APP and WORKER), reason="set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
M038 = next(m for m in MIGRATIONS if m.name.startswith("038_"))
MAIN = "00000000-0000-0000-0000-000000000000"
HDR = {"x-requested-with": "dataroom"}
PER_RENDITION = ("marked_copy", "view_session", "doc_chunk", "file_text", "sheet_layout", "compare_visit")
S: dict = {}


def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


def fresh(migrations):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in migrations:
            c.execute(m.read_text())


# =============================================================================== seams, no database
def _as_module(fn, module):
    fn.__module__ = module
    return fn


def test_a_module_named_api_mounts_its_routes_without_api_py():
    def mount(x: seams.Ctx):
        @x.app.get("/api/probe")
        def probe():
            return {"ok": x.cookie}
    seams.routes(_as_module(mount, "dataroom.zz_probe_api"))
    try:
        app = FastAPI()
        noop = lambda *a, **k: None  # noqa: E731
        ctx = seams.Ctx(app=app, settings=None, db=None, store=None, master=None, cfg=None, mailer=None, spool=None, user=noop,
                        one=noop, staff_only=noop, need=noop, need_on=noop, can=noop, room_of=noop, ip=noop, cookie="vdr_s", sha=noop)
        assert "dataroom.zz_probe_api.test_a_module_named_api_mounts_its_routes_without_api_py.<locals>.mount" in seams.mount_all(ctx)
        assert TestClient(app).get("/api/probe").json() == {"ok": "vdr_s"}
    finally:
        seams.forget("dataroom.zz_probe_api.test_a_module_named_api_mounts_its_routes_without_api_py.<locals>.mount")
    with pytest.raises(ValueError):                       # only from a *_api module, which discovery imports
        seams.routes(_as_module(lambda x: None, "dataroom.branches"))


def test_discovery_imports_by_name_only():
    assert {"requests_api", "settings_api", "sheet_api"} <= set(seams.discover("_api"))
    found = seams.discover("_jobs")
    assert all(n.endswith("_jobs") for n in found)
    assert worker.load_kinds() == found                   # what every worker process runs on start


def test_a_module_named_jobs_adds_a_kind_and_its_pool_without_worker_py():
    def build(c, ctx, job):
        pass

    def analyse(c, ctx, job):
        pass
    _as_module(build, "dataroom.zz_probe_jobs")
    _as_module(analyse, "dataroom.zz_probe_jobs")
    real = jobs.all_pools()                               # the pools with every real *_jobs module's kinds (renditions_jobs, ...)
    try:
        worker.register_kind("zz_build", build, pool="zz_renditions", new_pool=Pool((), 0, 2, 600, scale=True))
        worker.register_kind("zz_analyse", analyse, pool="index")
        worker.register_kind("zz_build", build, pool="zz_renditions", new_pool=Pool((), 0, 2, 600, scale=True))   # importing twice is fine
        pools = jobs.all_pools()
        assert pools["zz_renditions"] == Pool(("zz_build",), 0, 2, 600, scale=True)
        assert pools["index"].kinds == ("index", "zz_analyse")                       # joins a built-in pool
        assert {k: v for k, v in pools.items() if k not in ("zz_renditions",)} == {
            **real, "index": Pool(("index", "zz_analyse"), 0, 2, 512, scale=True)}   # the other pools are otherwise as they were
        os.environ["VDR_POOLS"] = "zz_renditions=1:3"
        try:
            assert jobs.pools_from_env(pools)["zz_renditions"].workers == 1         # sized like any pool
        finally:
            del os.environ["VDR_POOLS"]
        for bad in [dict(kind="mark_copy", handler=build, pool="marks"),           # built-in kinds keep their own dispatch
                    dict(kind="zz_other", handler=_as_module(lambda c, x, j: None, "dataroom.renditions"), pool="index"),  # not a *_jobs module
                    dict(kind="zz_build", handler=analyse, pool="zz_renditions"),  # someone else's kind
                    dict(kind="Bad kind", handler=build, pool="index"),
                    dict(kind="zz_x", handler=build, pool="index", lease="5 minutes; drop table job")]:
            with pytest.raises(ValueError):
                worker.register_kind(**bad)
        worker.register_kind("zz_clash", build, pool="marks", new_pool=Pool((), 0, 1, 100))
        with pytest.raises(ValueError):                                             # a built-in pool is sized in POOLS only
            jobs.all_pools()
    finally:
        for k in ("zz_build", "zz_analyse", "zz_clash"):
            worker.unregister_kind(k)
    assert jobs.all_pools() == real
    assert {k: v for k, v in real.items() if k in jobs.POOLS and k != "marks"} == {k: v for k, v in jobs.POOLS.items() if k != "marks"}


# =============================================================================== 038 applies under live work
@needs_db
def test_038_applies_while_a_session_is_using_the_copy_functions():
    """The live API keeps pooled connections that have already run open_document, whose plpgsql caches
    marked_copy's row type. 038 adds a column to marked_copy and view_session; the same connection must
    go on working, and the migration must not wait long for its locks."""
    fresh([m for m in MIGRATIONS if m.name < "038_"])
    ids = {n: f"00000000-0000-4000-9800-{i:012d}" for i, n in enumerate(["org", "lender", "jim", "jane", "priya", "room", "g", "fin", "cim"], 1)}
    owner("insert into org (id, name) values (%s, 'surge'), (%s, 'northgate')", (ids["org"], ids["lender"]))
    owner("""insert into account (id, email, name, org_id, is_staff, role) values
             (%s, 'jim@x.example', 'Jim', %s, true, 'member'), (%s, 'jane@x.example', 'Jane', %s, false, null),
             (%s, 'priya@x.example', 'Priya', %s, false, null)""",
          (ids["jim"], ids["org"], ids["jane"], ids["lender"], ids["priya"], ids["lender"]))
    owner("insert into room (id, name, kind) values (%s, 'willow', 'deal')", (ids["room"],))
    owner("insert into room_group (id, room_id, name, access_ends_at) values (%s, %s, 'lenders', now() + interval '30 days')", (ids["g"], ids["room"]))
    owner("insert into membership (group_id, account_id, status, terms_accepted_at) values (%s, %s, 'active', now()), (%s, %s, 'active', now())",
          (ids["g"], ids["jane"], ids["g"], ids["priya"]))
    owner("insert into folder (id, room_id, name) values (%s, %s, 'fin')", (ids["fin"], ids["room"]))
    owner("insert into folder_perm values (%s, %s, 'view')", (ids["fin"], ids["g"]))
    owner("""insert into file (id, room_id, folder_id, name, kind, status, uploaded_by, storage_key, wrapped_key, pages)
             values (%s, %s, %s, 'cim', 'pdf', 'published', %s, 'files/cim/v1.pdf', '\\x00', 3)""", (ids["cim"], ids["room"], ids["fin"], ids["jim"]))
    owner("""insert into file_version (file_id, version, storage_key, wrapped_key, aad, pages, bytes) values (%s, 1, 'files/cim/v1.pdf', '\\x00', 'a', 3, 0)
             on conflict (file_id, version) do nothing""", (ids["cim"],))
    owner("update file_gate set scan = 'clean'")

    def visit(c, who):
        with c.transaction():
            c.execute("select set_config('vdr.account_id', %s, true)", (ids[who],))
            sid = c.execute("select session_id from open_document(%s, '203.0.113.9', 'test')", (ids["cim"],)).fetchone()[0]
            assert c.execute("select * from session_copy(%s)", (sid,)).fetchone() is not None
            assert c.execute("select storage_key from session_source(%s)", (sid,)).fetchone()[0] == "files/cim/v1.pdf"
            return sid

    with psycopg.connect(APP) as live:                      # one pooled API connection, kept across the migration
        live.execute("set search_path = vdr, public")
        live.commit()
        visit(live, "jane")
        t = time.perf_counter()
        with psycopg.connect(OWNER) as mig:                 # as scripts/migrate.sh: one transaction
            mig.execute(M038.read_text())
            mig.commit()
        took = time.perf_counter() - t
        print(f"\n038 applied in {took * 1000:.0f} ms")
        assert took < 3
        visit(live, "jane")                                 # her copy again, through cached functions
        visit(live, "priya")                                # a new copy row, with the new column
    assert owner("select count(*), count(rendition_id) from marked_copy") == [(owner("select count(*) from marked_copy")[0][0], 0)]
    assert owner("select count(*) from view_session where rendition_id is null")[0][0] == 3


# =============================================================================== the app on 038
@pytest.fixture(scope="module")
def ctx(tmp_path_factory, services):
    if not (OWNER and APP and WORKER):
        pytest.skip("set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
    pytest.importorskip("trustmark")
    from dataroom.api import create_app
    from dataroom.config import Settings
    from dataroom.mailer import MemoryMailer
    fresh(MIGRATIONS)
    org = "00000000-0000-4000-a000-000000000001"
    owner("insert into org (id, name, domain) values (%s, 'Surge Private Equity', 'surge.example')", (org,))
    owner("insert into account (email, name, org_id, is_staff) values ('jim@surge.example', 'Jim Bennett', %s, true)", (org,))

    # the example module of seams.py, mounted by create_app through the registry, using its helpers
    def mount(x: seams.Ctx):
        @x.app.get("/api/probe/files/{file_id}/rendition")
        def served(file_id: str, uid: str = Depends(x.user)):
            with x.db.tx(uid) as c:
                return {"rendition": x.one(c, "select my_rendition(%s) as r", (file_id,))["r"]}
    seams.routes(_as_module(mount, "dataroom.zz_probe_api"))
    key = seams.mounted()[-1]
    tmp = tmp_path_factory.mktemp("rendition-main")
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False, convert_dir=str(services["spool"]))
    mailer = MemoryMailer()
    try:
        app = create_app(settings, mailer)
    finally:
        seams.forget(key)
    yield SimpleNamespace(app=app, mailer=mailer, settings=settings, tmp=tmp, client=lambda: TestClient(app, headers=HDR), probe=key)
    app.state.db.close()


def sign_in(ctx, email):
    c = ctx.client()
    c.post("/api/auth/start", json={"email": email})
    code = re.search(r"\b(\d{6})\b", [m for m in ctx.mailer.sent if m[0] == email][-1][2]).group(1)
    assert c.post("/api/auth/verify", json={"email": email, "code": code}).status_code == 200
    return c


def marks(ctx):
    from dataroom.crypto import Master
    s = ctx.settings
    while worker.run_once(WORKER, ctx.app.state.store, Master(s.master_key), s.mark_key, kinds=("mark_copy",)):
        pass


def upload(ctx, client, name, data, mime):
    from uploads import settle
    r = client.post(f"/api/folders/{S['fin']}/files", files={"file": (name, data, mime)}).json()
    settle(ctx.app)
    assert client.get(f"/api/uploads/{r['upload_id']}").json()["stage"] == "ready"
    assert client.post(f"/api/files/{r['id']}/publish").status_code == 200
    return r["id"]


def plain_version(ctx, fid, v) -> bytes:
    from dataroom.crypto import Master, decrypt_bytes
    k, w, a = owner("select storage_key, wrapped_key, aad from file_version where file_id = %s and version = %s", (fid, v))[0]
    return decrypt_bytes(ctx.app.state.store.get(k), Master(ctx.settings.master_key), bytes(w), a)


def test_setup_and_a_planted_rendition_nothing_reads(ctx):
    from test_pipeline import make_pdf
    assert ctx.probe in ctx.app.state.mounted
    jim = S["jim"] = sign_in(ctx, "jim@surge.example")
    S["room"] = jim.post("/api/rooms", json={"name": "Project Cedar", "kind": "deal"}).json()["id"]
    S["fin"] = {x["name"]: x["id"] for x in jim.get(f"/api/rooms/{S['room']}").json()["folders"]}["Financials"]
    g = jim.post(f"/api/rooms/{S['room']}/groups", json={"name": "Lenders", "days": 30}).json()["id"]
    jim.put(f"/api/folders/{S['fin']}/perms/{g}", json={"level": "view"})
    jim.post(f"/api/groups/{g}/members", json={"email": "jane@northgate.example"})
    jane = S["jane"] = sign_in(ctx, "jane@northgate.example")
    for inv in jane.get("/api/me").json()["invitations"]:
        jane.post(f"/api/groups/{inv['group_id']}/accept-terms")
    other = jim.post("/api/rooms", json={"name": "Project Harbor", "kind": "deal"}).json()["id"]
    og = jim.post(f"/api/rooms/{other}/groups", json={"name": "Buyers", "days": 30}).json()["id"]
    jim.post(f"/api/groups/{og}/members", json={"email": "omar@elsewhere.example"})
    S["omar"] = sign_in(ctx, "omar@elsewhere.example")                 # outside, in another room only
    S["cim_bytes"] = make_pdf(ctx.tmp / "cim.pdf", pages=2).read_bytes()
    S["cim"] = upload(ctx, jim, "CIM.pdf", S["cim_bytes"], "application/pdf")
    marks(ctx)
    # A rendition of the CIM with a layer, whose blob does not exist in the store: any path that read it
    # instead of main would fail below.
    jim_id = owner("select id from account where email = 'jim@surge.example'")[0][0]
    S["layer"] = owner("""insert into file_layer (file_id, base_version, kind, ord, payload, content_hash, created_by)
                          values (%s, 1, 'redaction_set', 1, '{"marks": []}', '\\x01', %s) returning id""", (S["cim"], jim_id))[0][0]
    S["planted"] = owner("""insert into rendition (file_id, base_version, content_key, layers, engine, status, pages, blob_key, blob_wrapped, blob_aad)
                            values (%s, 1, '\\x02', array[%s]::uuid[], 'test-engine', 'ready', 2, 'renditions/not-there', '\\x00', 'x')
                            returning id""", (S["cim"], S["layer"]))[0][0]


def test_my_rendition_is_main_for_everyone_who_may_see_the_file(ctx):
    path = f"/api/probe/files/{S['cim']}/rendition"
    assert S["jim"].get(path).json() == {"rendition": MAIN}
    assert S["jane"].get(path).json() == {"rendition": MAIN}
    assert S["omar"].get(path).json() == {"rendition": None}            # not in the room: null, never main
    assert ctx.client().get(path).status_code == 401
    S["jim"].post(f"/api/files/{S['cim']}/unpublish")
    try:
        assert S["jane"].get(path).json() == {"rendition": None}        # unpublished: nothing for outside people
        assert S["jim"].get(path).json() == {"rendition": MAIN}
    finally:
        assert S["jim"].post(f"/api/files/{S['cim']}/publish").status_code == 200


def test_open_page_thumb_and_find_serve_main(ctx):
    from dataroom import copies
    jane = S["jane"]
    v = S["visit"] = jane.post(f"/api/files/{S['cim']}/open").json()
    assert v["copy_status"] == "ready"
    page = jane.get(f"/api/sessions/{v['session_id']}/pages/1")
    assert page.status_code == 200 and page.headers["content-type"] == "image/webp"
    S["page"] = copies.decode(page.content)
    th = jane.get(f"/api/sessions/{v['session_id']}/thumbs/1")
    assert th.status_code == 200 and copies.decode(th.content).shape[1] == copies.THUMB_W
    found = jane.get(f"/api/sessions/{v['session_id']}/find", params={"q": "document"}).json()
    assert found["total"] == 24 and set(found["pages"]) == {"1", "2"}  # 12 lines a page, from main's text
    # rendition_blob for main gives the very bytes the visit is served from
    with psycopg.connect(APP) as c:
        c.execute("set search_path = vdr, public")
        jid = owner("select id from account where email = 'jane@northgate.example'")[0][0]
        c.execute("select set_config('vdr.account_id', %s, true)", (str(jid),))
        src = c.execute("select storage_key, wrapped_key, aad from session_source(%s)", (v["session_id"],)).fetchone()
        blob = c.execute("select storage_key, wrapped_key, aad, ready from rendition_blob(%s, my_rendition(%s))", (S["cim"], S["cim"])).fetchone()
        assert blob == (*src, True)
        assert c.execute("select * from rendition_blob(%s, %s)", (S["cim"], S["planted"])).fetchall() == []   # not hers
        assert c.execute("select * from rendition_blob(%s, %s, 7)", (S["cim"], MAIN)).fetchall() == []        # no such version


def test_search_download_and_trace_serve_main(ctx):
    jim, jane = S["jim"], S["jane"]
    res = jane.get("/api/search", params={"q": "test document"}).json()
    assert {(p["name"], p["page"]) for r in res["rooms"] for p in r["pages"]} == {("CIM.pdf", 1), ("CIM.pdf", 2)}
    got = jim.get(f"/api/files/{S['cim']}/download")
    assert got.status_code == 200 and got.content == S["cim_bytes"]          # staff get the file as uploaded
    img = S["page"]
    b = io.BytesIO()
    Image.fromarray(img).save(b, "PNG")
    t = jim.post(f"/api/files/{S['cim']}/trace", files={"image": ("leak.png", b.getvalue(), "image/png")}).json()
    assert t["found"] and t["person"]["email"] == "jane@northgate.example" and t["version"] == 1


def test_a_redaction_and_compare_serve_main(ctx):
    jim = S["jim"]
    r = jim.post(f"/api/files/{S['cim']}/redact", json={"boxes": [{"page": 1, "x": 0.1, "y": 0.2, "w": 0.5, "h": 0.06}], "version": 1})
    assert r.status_code == 200, r.text
    assert owner("select version from file where id = %s", (S["cim"],)) == [(2,)]
    owner("update file_gate set scan = 'clean'")          # as the other tests do: a version made here is not rescanned
    marks(ctx)
    cmp = jim.post(f"/api/files/{S['cim']}/compare", json={"old": 1, "new": 2})
    assert cmp.status_code == 200
    v2 = S["jane"].post(f"/api/files/{S['cim']}/open").json()
    marks(ctx)
    assert S["jane"].get(f"/api/sessions/{v2['session_id']}/pages/1").status_code == 200


@pytest.mark.skipif(not shutil.which("soffice"), reason="LibreOffice is not installed")
def test_sheets_serve_main(ctx):
    jim, jane = S["jim"], S["jane"]
    csv = "\n".join(f'"Line {r}",' + ",".join(str(r * 100 + c) for c in range(6)) for r in range(12)).encode() + b"\n"
    sid_file = upload(ctx, jim, "Model.csv", csv, "text/csv")
    marks(ctx)
    v = jane.post(f"/api/files/{sid_file}/open").json()
    assert v.get("sheet") is True
    assert jane.get(f"/api/sessions/{v['session_id']}/sheet").status_code == 200
    assert owner("select count(*) from sheet_layout where file_id = %s", (sid_file,))[0][0] == 1


def test_editing_serves_main(ctx):
    jim, jane = S["jim"], S["jane"]
    # editing in the browser: a PDF filled in and signed, saved back as a new version (no Collabora needed;
    # the Office lane is covered by test_editing where that service runs)
    src = jim.get(f"/api/files/{S['cim']}/edit/source")
    base = src.headers["x-version"]
    assert src.status_code == 200 and src.content == plain_version(ctx, S["cim"], int(base))   # main's own PDF
    res = jim.post(f"/api/files/{S['cim']}/edit/save", files={"content": ("x.pdf", src.content)}, data={"base_version": base, "note": "Signed"})
    assert res.status_code == 200 and res.json()["version"] == int(base) + 1, res.text
    owner("update file_gate set scan = 'clean'")
    v3 = jane.post(f"/api/files/{S['cim']}/open").json()
    marks(ctx)
    assert jane.get(f"/api/sessions/{v3['session_id']}/pages/2").status_code == 200


def test_every_row_written_is_main(ctx):
    counts = {t: owner(f"select count(*), count(rendition_id) from {t}")[0] for t in PER_RENDITION}
    assert all(n > 0 for t, (n, _) in counts.items() if t not in ("sheet_layout",)), counts
    assert all(with_id == 0 for _, with_id in counts.values()), counts
    # the planted rendition was never touched: same record, no build queued, its layer as written
    assert owner("select status, blob_key from rendition where id = %s", (S["planted"],)) == [("ready", "renditions/not-there")]
    assert owner("select count(*) from job where kind = 'build_rendition'")[0][0] == 0


# =============================================================================== immutability
def test_an_original_is_never_rewritten_or_deleted(ctx):
    fid, v = owner("select file_id, version from file_original limit 1")[0] if owner("select count(*) from file_original")[0][0] else (None, None)
    if fid is None:                                       # no LibreOffice here: an original row of our own
        fid = S["cim"]
        v = owner("select max(version) from file_version where file_id = %s", (fid,))[0][0]
        owner("""insert into file_original (file_id, version, kind, storage_key, wrapped_key, aad, bytes, sha256)
                 values (%s, %s, 'docx', 'k', '\\x00', 'a', 1, '\\x00')""", (fid, v))
    for sql in ["update file_original set storage_key = 'swapped' where file_id = %s and version = %s",
                "update file_original set sha256 = sha256 where file_id = %s and version = %s",      # even a no-op
                "delete from file_original where file_id = %s and version = %s"]:
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="never changed"):
            owner(sql, (fid, v))                          # not even the schema owner
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="never changed"):
        owner("truncate file_original")
    with psycopg.connect(APP) as c:                       # the API has no right to try
        c.execute("set search_path = vdr, public")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("update file_original set storage_key = 'x'")
    # a whole version going away takes its original with it (the cascade), as before
    other = owner("""insert into file (room_id, folder_id, name, kind, status, uploaded_by, storage_key, wrapped_key, pages)
                     select room_id, folder_id, 'gone', 'docx', 'unpublished', uploaded_by, 'k', '\\x00', 1 from file where id = %s
                     returning id""", (S["cim"],))[0][0]
    owner("insert into file_version (file_id, version, storage_key, wrapped_key, aad, pages, bytes) values (%s, 1, 'k', '\\x00', 'a', 1, 0) on conflict do nothing", (other,))
    owner("insert into file_original (file_id, version, kind, storage_key, wrapped_key, aad, bytes, sha256) values (%s, 1, 'docx', 'k', '\\x00', 'a', 1, '\\x00')", (other,))
    owner("delete from file_version where file_id = %s", (other,))
    assert owner("select count(*) from file_original where file_id = %s", (other,))[0][0] == 0


def test_a_layer_is_switched_off_never_rewritten_or_deleted(ctx):
    jim_id = owner("select id from account where email = 'jim@surge.example'")[0][0]
    owner("update file_layer set enabled = false, disabled_by = %s, disabled_at = now() where id = %s", (jim_id, S["layer"]))
    owner("update file_layer set enabled = true, disabled_by = null, disabled_at = null where id = %s", (S["layer"],))
    with pytest.raises(psycopg.errors.CheckViolation):
        owner("update file_layer set enabled = false where id = %s", (S["layer"],))       # who and when are recorded
    for sql in ["update file_layer set payload = '{}' where id = %s", "update file_layer set ord = 9 where id = %s",
                "delete from file_layer where id = %s"]:
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="layer is never"):
            owner(sql, (S["layer"],))


def test_a_rendition_keeps_its_recipe_and_only_its_cache_changes(ctx):
    owner("update rendition set blob_key = null, blob_wrapped = null, blob_aad = null where id = %s", (S["planted"],))   # evicted
    for sql in ["update rendition set content_key = '\\x09' where id = %s", "update rendition set layers = '{}' where id = %s",
                "update rendition set engine = 'other' where id = %s", "delete from rendition where id = %s"]:
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="rendition"):
            owner(sql, (S["planted"],))
    with pytest.raises(psycopg.errors.CheckViolation):
        owner("insert into rendition (id, file_id, base_version, content_key, engine) values (%s, %s, 1, '\\x03', 'e')", (MAIN, S["cim"]))
    with pytest.raises(psycopg.errors.CheckViolation):
        owner("update rendition set blob_key = 'half' where id = %s", (S["planted"],))


def test_rendition_blob_of_an_evicted_rendition_queues_one_build_and_never_gives_other_bytes(ctx):
    jim_id = str(owner("select id from account where email = 'jim@surge.example'")[0][0])
    with psycopg.connect(APP) as c:
        c.execute("set search_path = vdr, public")
        for _ in range(2):
            c.execute("select set_config('vdr.account_id', %s, true)", (jim_id,))
            assert c.execute("select * from rendition_blob(%s, %s)", (S["cim"], S["planted"])).fetchall() == [(None, None, None, False)]
            c.commit()
        assert c.execute("select count(*) from rendition").fetchone()[0] == 0          # signed out: nothing
    assert owner("select count(*), min(priority) from job where kind = 'build_rendition' and payload->>'rendition' = %s", (str(S["planted"]),)) == [(1, 10)]
    owner("update rendition set blob_key = 'renditions/r1', blob_wrapped = '\\x01', blob_aad = 'r1' where id = %s", (S["planted"],))
    with psycopg.connect(APP) as c:
        c.execute("set search_path = vdr, public")
        c.execute("select set_config('vdr.account_id', %s, true)", (jim_id,))
        assert c.execute("select * from rendition_blob(%s, %s)", (S["cim"], S["planted"])).fetchall() == [("renditions/r1", b"\x01", "r1", True)]
        assert c.execute("select count(*) from rendition").fetchone()[0] == 1          # staff of the room read the record
        assert c.execute("select count(*) from file_layer").fetchone()[0] == 1
    jane_id = str(owner("select id from account where email = 'jane@northgate.example'")[0][0])
    with psycopg.connect(APP) as c:
        c.execute("set search_path = vdr, public")
        c.execute("select set_config('vdr.account_id', %s, true)", (jane_id,))
        assert c.execute("select count(*) from rendition").fetchone()[0] == 0          # outside: no direct read
        assert c.execute("select count(*) from file_layer").fetchone()[0] == 0
        assert c.execute("select * from rendition_blob(%s, %s)", (S["cim"], S["planted"])).fetchall() == []
    owner("update job set status = 'cancelled' where kind = 'build_rendition'")


def test_what_my_rendition_costs(ctx):
    """Not on any page path yet (the leak-path package puts it there). Measured here for that package:
    each call made for real in a loop, against can_view_file, which every open already calls."""
    jane_id = str(owner("select id from account where email = 'jane@northgate.example'")[0][0])
    took = {}
    with psycopg.connect(APP) as c:
        c.add_notice_handler(lambda d: took.update([d.message_primary.split("=")]))
        c.execute("set search_path = vdr, public")
        c.execute("select set_config('vdr.account_id', %s, true)", (jane_id,))
        for fn in ("my_rendition", "can_view_file"):
            c.execute(f"""do $$ declare t timestamptz := clock_timestamp(); x text;
                          begin for i in 1..2000 loop x := vdr.{fn}('{S["cim"]}'::uuid)::text; end loop;
                                raise notice '{fn}=%', extract(epoch from clock_timestamp() - t) * 1e6 / 2000; end $$""")
    us = {k: float(v) for k, v in took.items()}
    print(f"\nmy_rendition: {us['my_rendition']:.1f} us a call; can_view_file: {us['can_view_file']:.1f} us a call")
    # About a millisecond, almost all of it can_view_file: too much to call per page fetch. So a visit
    # records its rendition once, at open (view_session.rendition_id), and pages read it from the row they
    # already read (docs/DECISIONS.md, "Layers and renditions: the seams").
    assert us["my_rendition"] < 2 * us["can_view_file"] + 200


# =============================================================================== the job kind seam, on the queue
@needs_db
def test_a_registered_kind_is_taken_retried_failed_and_recovered_like_the_built_in_ones(ctx):
    from dataroom.crypto import Master
    seen, failed = [], []

    def work(c, x, job):
        seen.append((job.kind, job.payload, job.attempts, job.priority))
        if job.payload.get("boom"):
            raise RuntimeError("engine stopped")
        if job.payload.get("fail"):
            raise worker.Fail("not this file's fault")

    def gave_up(c, job, msg):
        failed.append((job.payload, msg))
    _as_module(work, "dataroom.zz_probe_jobs")
    worker.register_kind("zz_build", work, pool="zz_renditions", new_pool=Pool((), 0, 1, 100), lease="2 seconds", on_failed=gave_up)
    store, master, key = ctx.app.state.store, Master(ctx.settings.master_key), ctx.settings.mark_key

    def run(kinds=("zz_build",)):
        return worker.run_once(WORKER, store, master, key, kinds=kinds)
    try:
        ok, boom, fail = (owner("insert into job (kind, payload, priority) values ('zz_build', %s, 10) returning id", (p,))[0][0]
                          for p in ('{"n": 1}', '{"boom": true}', '{"fail": true}'))
        while run():
            pass
        status = dict(owner("select id, status from job where kind = 'zz_build'"))
        assert (status[ok], status[boom], status[fail]) == ("done", "failed", "failed")
        assert [s[2] for s in seen if s[1].get("boom")] == [1, 2, 3]                  # tried three times
        assert [s[2] for s in seen if s[1].get("fail")] == [1]                        # Fail: once
        assert failed == [({"boom": True}, "RuntimeError: engine stopped"), ({"fail": True}, "not this file's fault")]
        # its own lease: a worker that stopped mid-job is noticed after 2 s, not 5 minutes
        stuck = owner("""insert into job (kind, payload, status, attempts, locked_at) values ('zz_build', '{}', 'running', 1, now() - interval '3 seconds')
                         returning id""")[0][0]
        other = owner("""insert into job (kind, payload, status, attempts, locked_at) values ('zz_other', '{}', 'running', 1, now() - interval '3 seconds')
                         returning id""")[0][0]
        run(("nothing",))
        assert dict(owner("select id, status from job where id in (%s, %s)", (stuck, other))) == {stuck: "queued", other: "running"}
    finally:
        worker.unregister_kind("zz_build")
        owner("delete from job where kind in ('zz_build', 'zz_other')")
