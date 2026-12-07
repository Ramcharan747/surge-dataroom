"""Package L: storage that is cheap and growable (migration 059).

- S3Store: originals in an S3-compatible bucket behind a local hot cache; rebuilt caches stay local; what
  comes back is checked against its SHA-256; the cache keeps to its cap. Against an in-memory stand-in for
  the bucket here, and against a real MinIO when VDR_TEST_S3_ENDPOINT is set (scripts/capacity_minio.sh).
- storemove: the store to the bucket and back, with checksums, safe to run again.
- Marked copies as a capped cache: the least recently used person's copy is evicted, never a spare; the
  next page asked for answers "preparing" and queues the rebuild; the rebuilt copy is the same pixels; a
  spare retired before anyone had it loses its pages at once; a trace of an evicted copy queues its rebuild.
- The page without a width keeps nothing per visit: it is logged as a recipe like any page.
- Redactions on main as add-ons: a redaction version records how it was made; the sweep drops it only
  after making it again and finding it identical, never the current version; reading it then makes it
  again, byte for byte; a version whose rebuild differs is kept.
"""
import hashlib
import io
import os
import re
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import psycopg
import pytest

from dataroom import storage, storemove

OWNER, APP, WORKER = (os.environ.get(k) for k in ("VDR_OWNER_DSN", "VDR_APP_DSN", "VDR_WORKER_DSN"))
HDR = {"x-requested-with": "dataroom"}


# ------------------------------------------------------------------ an in-memory bucket
class _NoSuchKey(Exception):
    response = {"ResponseMetadata": {"HTTPStatusCode": 404}}


class FakeS3:
    """Just enough of boto3's S3 client for storage.S3Store, with the provider's Content-MD5 check."""

    class exceptions:
        NoSuchKey = _NoSuchKey

    def __init__(self):
        self.objects: dict[str, tuple[bytes, dict]] = {}
        self.calls: list[str] = []

    def put_object(self, Bucket, Key, Body, ContentMD5=None, Metadata=None, **_):
        import base64
        data = Body if isinstance(Body, bytes) else Body.read()
        if ContentMD5 and base64.b64encode(hashlib.md5(data).digest()).decode() != ContentMD5:
            raise IOError("BadDigest")
        self.calls.append("put")
        self.objects[Key] = (data, dict(Metadata or {}))

    def upload_file(self, filename, bucket, key, ExtraArgs=None, Config=None):
        self.calls.append("multipart")
        self.objects[key] = (Path(filename).read_bytes(), dict((ExtraArgs or {}).get("Metadata", {})))

    def get_object(self, Bucket, Key):
        self.calls.append("get")
        if Key not in self.objects:
            raise _NoSuchKey()
        data, meta = self.objects[Key]
        body = SimpleNamespace(iter_chunks=lambda n: (data[i:i + n] for i in range(0, len(data), n)), read=lambda: data)
        return {"Body": body, "Metadata": meta, "ContentLength": len(data)}

    def head_object(self, Bucket, Key):
        self.calls.append("head")
        if Key not in self.objects:
            raise _NoSuchKey()
        data, meta = self.objects[Key]
        return {"ContentLength": len(data), "Metadata": meta}

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)

    def delete_objects(self, Bucket, Delete):
        for o in Delete["Objects"]:
            self.objects.pop(o["Key"], None)

    def list_objects_v2(self, Bucket, Prefix="", ContinuationToken=None):
        keys = sorted(k for k in self.objects if k.startswith(Prefix))
        start = int(ContinuationToken or 0)
        page = keys[start:start + 2]                     # tiny pages, so paging is exercised
        more = start + 2 < len(keys)
        return {"Contents": [{"Key": k, "Size": len(self.objects[k][0])} for k in page], "IsTruncated": more,
                "NextContinuationToken": str(start + 2) if more else None}


def s3store(tmp: Path, cap=1 << 30, client=None, prefix="vdr"):
    local = storage.LocalStore(tmp / "store")
    return storage.S3Store("bucket", local, storage.HotCache(tmp / "store" / ".s3cache", cap), client=client or FakeS3(), prefix=prefix)


def contract(st, big: bytes | None = None):
    """What every caller relies on, for any store."""
    st.put("files/f1/clean.pdf", b"one")
    assert st.get("files/f1/clean.pdf") == b"one" and st.exists("files/f1/clean.pdf")
    with st.open("files/f1/clean.pdf") as f:
        assert f.read() == b"one"
    st.put("files/f1/clean.pdf", b"two")                      # overwrite
    assert st.get("files/f1/clean.pdf") == b"two"
    st.put("files/f1/text/v1.pdf", b"x" * 1000)
    assert st.size("files/f1") == 1003
    assert not st.exists("files/none.pdf")
    with pytest.raises(FileNotFoundError):
        st.get("files/none.pdf")
    st.delete("files/f1/clean.pdf")
    assert not st.exists("files/f1/clean.pdf")
    st.delete_prefix("files/f1")
    assert not st.exists("files/f1/text/v1.pdf") and st.size("files/f1") == 0
    for bad in ("../etc/passwd", "/abs", "files/../../x", ""):
        with pytest.raises(ValueError):
            st.put(bad, b"x")
    if big is not None:
        src = Path(st.local.root) / "big.part.src"
        src.write_bytes(big)
        st.put_path("files/big.bin", src)
        assert hashlib.sha256(st.get("files/big.bin")).digest() == hashlib.sha256(big).digest()
        st.delete("files/big.bin")
        src.unlink()


def test_local_store_keeps_its_contract(tmp_path):
    contract(storage.LocalStore(tmp_path / "s"))
    assert isinstance(storage.from_env(str(tmp_path / "e"), env={}), storage.LocalStore)      # local unless VDR_STORE=s3


def test_s3_store_bucket_behind_a_hot_cache(tmp_path):
    fake = FakeS3()
    st = s3store(tmp_path, client=fake)
    contract(st, big=os.urandom(70 * 1024 * 1024))
    assert "multipart" in fake.calls                                          # a blob over 64 MB goes up in parts

    # rebuilt caches never reach the bucket
    st.put("copies/c1/0001.bin", b"page")
    st.put("thumbs/f1/v1.bin", b"card")
    st.put("uploads/u1/0001", b"part")
    assert not any(k.startswith(("vdr/copies", "vdr/thumbs", "vdr/uploads")) for k in fake.objects)
    assert st.get("copies/c1/0001.bin") == b"page" and (tmp_path / "store" / "copies" / "c1" / "0001.bin").exists()

    # originals do, under the prefix, with their SHA-256; reads come from the cache after the first
    st.put("files/f2/clean.pdf", b"original")
    data, meta = fake.objects["vdr/files/f2/clean.pdf"]
    assert data == b"original" and meta["sha256"] == hashlib.sha256(b"original").hexdigest()
    gets = fake.calls.count("get")
    assert st.get("files/f2/clean.pdf") == b"original" and fake.calls.count("get") == gets      # hot cache hit
    st.cache.drop("files/f2/clean.pdf")
    assert st.get("files/f2/clean.pdf") == b"original" and fake.calls.count("get") == gets + 1  # a miss fetches once
    assert st.get("files/f2/clean.pdf") == b"original" and fake.calls.count("get") == gets + 1

    # bytes that do not match their SHA-256 are refused, and not cached
    fake.objects["vdr/files/f2/clean.pdf"] = (b"tampered", meta)
    st.cache.drop("files/f2/clean.pdf")
    with pytest.raises(IOError):
        st.get("files/f2/clean.pdf")
    assert st.cache.hit("files/f2/clean.pdf") is None


def test_hot_cache_keeps_to_its_cap(tmp_path):
    fake = FakeS3()
    st = s3store(tmp_path, cap=10_000, client=fake)
    for i in range(8):
        st.put(f"files/f{i}/clean.pdf", bytes([i]) * 3000)
        os.utime(st.cache.path(f"files/f{i}/clean.pdf"), (1000 + i, 1000 + i))               # older first
    st.cache.sweep()
    assert st.cache.usage() <= 10_000
    kept = [i for i in range(8) if st.cache.hit(f"files/f{i}/clean.pdf")]
    assert kept == [5, 6, 7]                                                               # the most recently read stay
    assert all(st.get(f"files/f{i}/clean.pdf") == bytes([i]) * 3000 for i in range(8))     # the rest come back from the bucket


def test_storemove_to_the_bucket_and_back(tmp_path):
    fake = FakeS3()
    st = s3store(tmp_path, client=fake)
    root = st.local.root
    blobs = {"files/a/clean.pdf": os.urandom(5000), "files/a/original.docx": os.urandom(300), "analysis/a/r1.bin": os.urandom(77),
             "copies/c/0001.bin": os.urandom(900), "thumbs/a/v1.bin": os.urandom(40)}
    for k, v in blobs.items():
        (root / k).parent.mkdir(parents=True, exist_ok=True)
        (root / k).write_bytes(v)
    dry = storemove.to_s3(st, dry=True, out=lambda *_: None)
    assert dry["uploaded"] == 3 and dry["local_only"] == 2 and not fake.objects
    r = storemove.to_s3(st, verify=True, out=lambda *_: None)
    assert (r["uploaded"], r["failed"], r["local_only"]) == (3, 0, 2)
    assert {k[4:] for k in fake.objects} == {"files/a/clean.pdf", "files/a/original.docx", "analysis/a/r1.bin"}
    assert not (root / "files/a/clean.pdf").exists() and st.cache.hit("files/a/clean.pdf")    # the local copy is now the hot cache
    assert st.get("files/a/clean.pdf") == blobs["files/a/clean.pdf"]
    assert storemove.verify(st, out=lambda *_: None) == {"same": 3, "only_local": 0, "only_bucket": 0, "differ": 0}
    again = storemove.to_s3(st, out=lambda *_: None)                                           # safe to run again
    assert again["uploaded"] == 0

    # and back: every object into the local folder, checked
    for k in list(blobs):
        st.cache.drop(k)
    back = storemove.to_local(st, out=lambda *_: None)
    assert (back["downloaded"], back["failed"]) == (3, 0)
    assert all((root / k).read_bytes() == v for k, v in blobs.items())
    assert storemove.to_local(st, out=lambda *_: None)["downloaded"] == 0

    # a damaged object is not written over a good local copy
    data, meta = fake.objects["vdr/files/a/clean.pdf"]
    fake.objects["vdr/files/a/clean.pdf"] = (b"x" + data[1:], meta)
    (root / "files/a/clean.pdf").unlink()
    assert storemove.to_local(st, out=lambda *_: None)["failed"] == 1 and not (root / "files/a/clean.pdf").exists()


def test_pages_composed_at_once_are_bounded(monkeypatch):
    """The load test's first break (Package L): every API thread composing a page at once ran a process to
    3.3 GB. sent_page lets VDR_PAGE_BUILDS (default 2) compose at a time; the others wait their turn."""
    import threading
    import time
    from dataroom import copies
    now = {"in": 0, "most": 0}
    guard = threading.Lock()

    def slow(*_a, **_k):
        with guard:
            now["in"] += 1
            now["most"] = max(now["most"], now["in"])
        time.sleep(0.05)
        with guard:
            now["in"] -= 1
        return np.zeros((4, 4, 3), np.uint8)

    monkeypatch.setattr(copies, "compose", slow)
    monkeypatch.setattr(copies, "clean_render", lambda *a, **k: None)
    monkeypatch.setattr(copies, "load_base", lambda *a, **k: None)
    ts = [threading.Thread(target=copies.sent_page, args=(None, None, "c", f"s{k}", 1, 1280, "ABCD2345", b"k", "x", "p", None))
          for k in range(12)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert now["most"] == copies._builds._initial_value == 2

    # a viewer's page that cannot get a slot in time is told to slow down (429) rather than hold a thread
    monkeypatch.setattr(copies, "PAGE_WAIT", 0.05)
    copies._builds.acquire()
    copies._builds.acquire()
    try:
        with pytest.raises(copies.Busy):
            copies.sent_page(None, None, "c", "busy", 1, 1280, "ABCD2345", b"k", "x", "p", None, shed=True)
    finally:
        copies._builds.release()
        copies._builds.release()


@pytest.mark.skipif(not os.environ.get("VDR_TEST_S3_ENDPOINT"), reason="set VDR_TEST_S3_ENDPOINT (a real S3-compatible server, e.g. MinIO)")
def test_s3_store_against_a_real_server(tmp_path):
    pytest.importorskip("boto3")
    e = {"VDR_STORE": "s3", "VDR_STORE_DIR": str(tmp_path / "store"), "VDR_S3_ENDPOINT": os.environ["VDR_TEST_S3_ENDPOINT"],
         "VDR_S3_BUCKET": os.environ["VDR_TEST_S3_BUCKET"], "VDR_S3_KEY_ID": os.environ["VDR_TEST_S3_KEY_ID"],
         "VDR_S3_SECRET": os.environ["VDR_TEST_S3_SECRET"], "VDR_S3_PREFIX": f"pytest-{os.getpid()}", "VDR_S3_CACHE_GB": "1"}
    st = storage.from_env(env=e)
    assert isinstance(st, storage.S3Store)
    contract(st, big=os.urandom(70 * 1024 * 1024))
    st.put("files/x/clean.pdf", b"real")
    assert st.head("files/x/clean.pdf") == {"size": 4, "sha256": hashlib.sha256(b"real").hexdigest()}
    st.cache.drop("files/x/clean.pdf")
    assert st.get("files/x/clean.pdf") == b"real"
    st.delete_prefix("files")


# ------------------------------------------------------------------ the database parts
db_only = pytest.mark.skipif(not (OWNER and APP and WORKER), reason="set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
S = {}


def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


def as_worker():
    c = psycopg.connect(WORKER, autocommit=True)
    c.execute("set search_path = vdr, public")
    return c


@pytest.fixture(scope="module")
def ctx(tmp_path_factory):
    pytest.importorskip("trustmark")
    if not (OWNER and APP and WORKER):
        pytest.skip("set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
    from fastapi.testclient import TestClient

    from dataroom.api import create_app
    from dataroom.config import Settings
    from dataroom.mailer import MemoryMailer
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
    owner("insert into org (id, name, domain) values ('00000000-0000-4000-a000-000000000001', 'Surge Private Equity', 'surge.example')")
    owner("insert into account (email, name, org_id, is_staff, role) values ('jim@surge.example', 'Jim', '00000000-0000-4000-a000-000000000001', true, 'admin')")
    tmp = tmp_path_factory.mktemp("capacity")
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False)
    mailer = MemoryMailer()
    app = create_app(settings, mailer)
    x = SimpleNamespace(app=app, mailer=mailer, settings=settings, tmp=tmp, client=lambda: TestClient(app, headers=HDR))
    yield x
    app.state.db.close()


def sign_in(ctx, email):
    c = ctx.client()
    c.post("/api/auth/start", json={"email": email})
    code = re.search(r"\b(\d{6})\b", ctx.mailer.sent[-1][2]).group(1)
    assert c.post("/api/auth/verify", json={"email": email, "code": code}).status_code == 200
    return c


def run_worker(ctx, kinds=None):
    from dataroom import worker
    from dataroom.crypto import Master
    n = 0
    while worker.run_once(WORKER, ctx.app.state.store, Master(ctx.settings.master_key), ctx.settings.mark_key, kinds=kinds):
        n += 1
    return n


def master(ctx):
    from dataroom.crypto import Master
    return Master(ctx.settings.master_key)


@db_only
def test_setup_a_room_with_two_readers(ctx):
    from test_pipeline import make_pdf
    from uploads import done
    jim = S["jim"] = sign_in(ctx, "jim@surge.example")
    room = jim.post("/api/rooms", json={"name": "Capacity", "kind": "deal"}).json()["id"]
    r = jim.get(f"/api/rooms/{room}").json()
    fin = {f["name"]: f["id"] for f in r["folders"]}["Financials"]
    g = jim.post(f"/api/rooms/{room}/groups", json={"name": "LPs", "days": 30}).json()["id"]
    jim.put(f"/api/folders/{fin}/perms/{g}", json={"level": "view"})
    for email in ("jane@lp.example", "priya@lp2.example"):
        jim.post(f"/api/groups/{g}/members", json={"email": email})
        who = S[email.split("@")[0]] = sign_in(ctx, email)
        who.post(f"/api/groups/{who.get('/api/me').json()['invitations'][0]['group_id']}/accept-terms")
    pdf = make_pdf(ctx.tmp / "statement.pdf", pages=2).read_bytes()
    up = done(jim, jim.post(f"/api/folders/{fin}/files", files={"file": ("Statement.pdf", pdf, "application/pdf")}))
    S["file"] = up["id"]
    assert jim.post(f"/api/files/{S['file']}/publish").json() == {"status": "published"}
    run_worker(ctx)                                                                  # the spare
    for who in ("jane", "priya"):
        v = S[f"{who}_visit"] = S[who].post(f"/api/files/{S['file']}/open").json()
        run_worker(ctx)
        assert S[who].get(f"/api/sessions/{v['session_id']}/pages/1").status_code == 200
    assert owner("select count(*) from marked_copy where account_id is not null and status = 'ready' and fresh and bytes > 0") == [(2,)]


@db_only
def test_page_without_a_width_keeps_nothing_per_visit(ctx):
    v = S["jane_visit"]
    res = S["jane"].get(f"/api/sessions/{v['session_id']}/pages/2")
    assert res.status_code == 200 and res.headers["content-type"] == "image/webp"
    assert ctx.app.state.store.size("served") == 0
    assert owner("select width, hashes ? 'page' from page_sent where session_id = %s and page_no = 2", (v["session_id"],)) == [(1224, True)]


@db_only
def test_least_recently_used_copy_is_evicted_and_built_again(ctx):
    from dataroom import copies, copycache
    store, m = ctx.app.state.store, master(ctx)
    jane, priya = S["jane_visit"], S["priya_visit"]
    before = [copies.load_base(store, m, jane["copy_id"], n) for n in (1, 2)]
    owner("update view_session set started_at = now() - interval '3 days' where id = %s", (jane["session_id"],))
    owner("update marked_copy set assigned_at = now() - interval '3 days', ready_at = now() - interval '3 days' where id = %s", (jane["copy_id"],))
    with as_worker() as c:
        held = copycache.usage(c, store)
        assert held > 0
        assert copycache.enforce(c, store, cap=held - 1, idle="1 day") == [jane["copy_id"]]      # only the one idle for a day; priya read today
        assert copycache.enforce(c, store, cap=0, idle="1 day") == []                             # the spare and priya's are never taken
    assert owner("select status, pages_done, evicted_at is not null from marked_copy where id = %s", (jane["copy_id"],)) == [("evicted", 0, True)]
    assert store.size(f"copies/{jane['copy_id']}") == 0 and store.size(f"copies/{priya['copy_id']}") > 0

    # her next page: "preparing", and the rebuild queued at the priority of someone waiting
    res = S["jane"].get(f"/api/sessions/{jane['session_id']}/pages/1", params={"w": 1280, "s": 0})
    assert res.status_code == 202
    assert owner("select status, rebuilt from marked_copy where id = %s", (jane["copy_id"],)) == [("queued", 1)]
    assert owner("select priority from job where kind = 'mark_copy' and status = 'queued' and payload->>'copy' = %s", (jane["copy_id"],)) == [(10,)]
    assert S["jane"].get(f"/api/sessions/{jane['session_id']}/pages/1", params={"w": 1280, "s": 1}).status_code == 202
    assert owner("select count(*) from job where kind = 'mark_copy' and status = 'queued' and payload->>'copy' = %s", (jane["copy_id"],)) == [(1,)]   # asked twice, built once
    run_worker(ctx, kinds=("mark_copy",))
    assert S["jane"].get(f"/api/sessions/{jane['session_id']}/pages/1", params={"w": 1280, "s": 0}).status_code == 200
    after = [copies.load_base(store, m, jane["copy_id"], n) for n in (1, 2)]
    assert all(np.array_equal(a, b) for a, b in zip(before, after))          # marked from nothing: the same pixels, so past visits trace as before
    assert owner("select status, evicted_at, bytes > 0 from marked_copy where id = %s", (jane["copy_id"],)) == [("ready", None, True)]

    # opening the file again while evicted: the visit says queued and the rebuild is on its way
    owner("update view_session set started_at = now() - interval '3 days' where copy_id = %s", (jane["copy_id"],))
    owner("update marked_copy set assigned_at = now() - interval '3 days', ready_at = now() - interval '3 days' where id = %s", (jane["copy_id"],))
    with as_worker() as c:
        assert copycache.enforce(c, store, cap=0, idle="1 day") == [jane["copy_id"]]
    again = S["jane"].post(f"/api/files/{S['file']}/open").json()
    assert again["copy_status"] == "queued" and again["copy_id"] == jane["copy_id"]
    run_worker(ctx, kinds=("mark_copy",))
    S["jane_visit"] = again


@db_only
def test_an_idle_spare_goes_last_and_the_next_reader_gets_its_row(ctx):
    from dataroom import copycache
    store = ctx.app.state.store
    spare = owner("select id::text from marked_copy where file_id = %s and account_id is null and status = 'ready'", (S["file"],))[0][0]
    owner("update marked_copy set ready_at = now() - interval '3 days', created_at = now() - interval '3 days' where id = %s", (spare,))
    with as_worker() as c:
        assert copycache.enforce(c, store, cap=0, idle="1 day") == [spare]                   # people's copies read today stay
    assert store.size(f"copies/{spare}") == 0
    assert owner("select vdr.ensure_spare(%s)::text", (S["file"],)) == [(spare,)]            # counted: no second spare
    jim, g = S["jim"], owner("select group_id::text from membership limit 1")[0][0]
    jim.post(f"/api/groups/{g}/members", json={"email": "tom@lp3.example"})
    tom = S["tom"] = sign_in(ctx, "tom@lp3.example")
    tom.post(f"/api/groups/{g}/accept-terms")
    v = tom.post(f"/api/files/{S['file']}/open").json()
    assert v["copy_id"] == spare and v["copy_status"] == "queued"                            # the spare's row and code, built again
    run_worker(ctx, kinds=("mark_copy",))
    assert tom.get(f"/api/sessions/{v['session_id']}/pages/1").status_code == 200
    assert owner("select status, account_id is not null, bytes > 0 from marked_copy where id = %s", (spare,)) == [("ready", True, True)]
    run_worker(ctx)                                                                          # the file's next spare


@db_only
def test_trace_of_an_evicted_copy_queues_its_rebuild(ctx):
    from dataroom import copies, copycache
    store = ctx.app.state.store
    v = S["priya_visit"]
    res = S["priya"].get(f"/api/sessions/{v['session_id']}/pages/1", params={"w": 1280, "s": 0})
    crop = copies.decode(res.content)[150:260, 140:250]                            # a small pixel-exact crop: dot code territory
    owner("update view_session set started_at = now() - interval '3 days' where copy_id = %s", (v["copy_id"],))
    owner("update marked_copy set assigned_at = now() - interval '3 days', ready_at = now() - interval '3 days' where id = %s", (v["copy_id"],))
    with as_worker() as c:
        assert v["copy_id"] in copycache.enforce(c, store, cap=0, idle="1 day")
    buf = io.BytesIO()
    from PIL import Image
    Image.fromarray(crop).save(buf, "PNG")
    t = S["jim"].post(f"/api/files/{S['file']}/trace", files={"image": ("leak.png", buf.getvalue(), "image/png")}).json()
    assert t["evicted_copies"] >= 1 and not t["found"], t
    assert owner("select status from marked_copy where id = %s", (v["copy_id"],)) == [("queued",)]
    run_worker(ctx, kinds=("mark_copy",))
    t = S["jim"].post(f"/api/files/{S['file']}/trace", files={"image": ("leak.png", buf.getvalue(), "image/png")}).json()
    assert t["found"] and t["person"]["email"] == "priya@lp2.example" and t["method"] == "dot code"


@db_only
def test_a_retired_spare_loses_its_pages(ctx):
    from dataroom import copycache
    store = ctx.app.state.store
    spare = owner("select id::text from marked_copy where file_id = %s and account_id is null and status = 'ready'", (S["file"],))[0][0]
    assert store.size(f"copies/{spare}") > 0
    owner("update marked_copy set status = 'retired' where id = %s", (spare,))
    with as_worker() as c:
        assert copycache.retired_spares(c, store) == 1
        assert copycache.retired_spares(c, store) == 0                                 # once
    assert store.size(f"copies/{spare}") == 0
    assert owner("select status, evicted_at is not null, bytes from marked_copy where id = %s", (spare,)) == [("retired", True, 0)]


@db_only
def test_redaction_versions_are_add_ons_made_again_on_demand(ctx):
    from dataroom import derive
    from dataroom.crypto import decrypt_bytes
    jim, f = S["jim"], S["file"]
    store, m = ctx.app.state.store, master(ctx)
    for page, y in ((1, 0.1), (2, 0.3)):
        r = jim.post(f"/api/files/{f}/redact", json={"boxes": [{"page": page, "x": 0.1, "y": y, "w": 0.5, "h": 0.05, "reason": "manual"}]})
        assert r.status_code == 200, r.text
    run_worker(ctx)
    rows = owner("""select version, derived_from, recipe = %s, plain_sha256, storage_key, wrapped_key, aad from file_version
                    where file_id = %s order by version""", (derive.recipe(), f))
    assert [(r[0], r[1], r[2]) for r in rows] == [(1, None, None), (2, 1, True), (3, 2, True)]
    v2 = rows[1]
    plain = decrypt_bytes(store.get(v2[4]), m, bytes(v2[5]), v2[6])
    assert hashlib.sha256(plain).digest() == bytes(v2[3])

    with as_worker() as c:
        assert derive.usage(c) > 0
        assert derive.enforce(c, store, cap=0, idle="0 seconds") == [(f, 2)]            # proved, then dropped; never v3 (current) or v1 (an upload)
    assert not store.inner.exists(v2[4])
    assert owner("select evicted_at is not null from file_version where file_id = %s and version = 2", (f,)) == [(True,)]

    # read again (a trace, a comparison, Version history): made again from v1 and its boxes, the same bytes
    again = decrypt_bytes(store.get(v2[4]), m, bytes(v2[5]), v2[6])
    assert again == plain and store.inner.exists(v2[4])
    assert owner("select evicted_at from file_version where file_id = %s and version = 2", (f,)) == [(None,)]
    hist = jim.get(f"/api/files/{f}/versions").json()                              # Version history: rows and boxes untouched
    assert [h["version"] for h in hist] == [3, 2, 1] and len(hist[1]["boxes"]) == 1 and hist[1]["source"] == "redaction"

    # a chain: v2 dropped and v3 not current any more, so v3 is made from v2, which is made from v1
    r = jim.post(f"/api/files/{f}/redact", json={"boxes": [{"page": 1, "x": 0.1, "y": 0.6, "w": 0.5, "h": 0.05, "reason": "manual"}]})
    run_worker(ctx)
    with as_worker() as c:
        assert sorted(derive.enforce(c, store, cap=0, idle="0 seconds")) == [(f, 2), (f, 3)]
    v3 = rows[2]
    assert hashlib.sha256(decrypt_bytes(store.get(v3[4]), m, bytes(v3[5]), v3[6])).digest() == bytes(v3[3])

    # a version whose rebuild would differ is kept (here: its recorded hash is wrong)
    owner("update file_version set plain_sha256 = %s where file_id = %s and version = 2", (b"\0" * 32, f))
    with as_worker() as c:
        assert (f, 2) not in derive.enforce(c, store, cap=0, idle="0 seconds")
    assert store.inner.exists(v2[4])

    # adopting older redactions: one that is made again identically is adopted, one that is not stays as it was
    owner("update file_version set derived_from = null, plain_sha256 = null, recipe = null where file_id = %s and version = 2", (f,))
    owner("update file_version set derived_from = null, plain_sha256 = null, recipe = null where file_id = %s and version = 4", (f,))
    v4 = owner("select storage_key, wrapped_key, aad from file_version where file_id = %s and version = 4", (f,))[0]
    from dataroom.crypto import encrypt_again
    store.inner.put(v4[0], encrypt_again(decrypt_bytes(store.get(v4[0]), m, bytes(v4[1]), v4[2]) + b"\n%old random id\n", m, bytes(v4[1]), v4[2]))
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        assert derive.adopt(c, store, out=lambda *_: None) == {"adopted": 1, "kept": 1}
    assert owner("select version, derived_from from file_version where file_id = %s and version in (2, 4) order by 1", (f,)) == [(2, 1), (4, None)]


@db_only
def test_the_cache_sweep_job_runs_from_the_chores(ctx):
    from dataroom import cache_jobs, worker
    with as_worker() as c:
        owner("delete from job where kind = 'cache_sweep'")
        cache_jobs.queue_due(c)
        cache_jobs.queue_due(c)
    assert owner("select count(*) from job where kind = 'cache_sweep' and status = 'queued'") == [(1,)]
    assert run_worker(ctx, kinds=("cache_sweep",)) == 1
    assert owner("select status from job where kind = 'cache_sweep'") == [("done",)]
    with as_worker() as c:
        cache_jobs.queue_due(c)                                           # not again within SWEEP_EVERY
    assert owner("select count(*) from job where kind = 'cache_sweep'") == [(1,)]
    assert "cache_sweep" in worker._KINDS


def test_access_rule_helpers_keep_the_default_planner(ctx):
    """Search turns scans and joins off for its statement (search.PLAN); inside the access rules' helpers that
    made one outside person's search take 11 s with 2,000 accounts and starved the API's connections (load
    test, Package L). 059 gives each helper the default planner back, whatever the caller set."""
    rows = owner("""select p.proname, coalesce(p.proconfig, '{}') from pg_proc p join pg_namespace n on n.oid = p.pronamespace
                    where n.nspname = 'vdr' and p.proname in ('can_view_file', 'file_scan_held', 'in_room', 'my_line', 'acct_can_room', 'is_staff')""")
    assert {r[0] for r in rows} >= {"can_view_file", "file_scan_held", "in_room", "my_line", "acct_can_room", "is_staff"}
    for name, conf in rows:
        assert {"enable_seqscan=on", "enable_bitmapscan=on", "enable_hashjoin=on", "enable_mergejoin=on"} <= set(conf), name
    with psycopg.connect(OWNER) as c:               # and the statement's own settings are untouched by calling one
        c.execute("set search_path = vdr, public")
        c.execute("set local enable_seqscan = off")
        c.execute("select is_staff()")
        assert c.execute("show enable_seqscan").fetchone()[0] == "off"


def test_settings_read_again_never_makes_others_wait():
    """Load test, Package L: request threads read the settings from inside a transaction. When one thread
    read them again (a second connection) and every other thread waited for it holding its own connection,
    a busy API process had none left and stalled until the pool's 30 s timeout. Now only the first read
    ever makes anyone wait; afterwards one thread reads again and the others keep the values they have."""
    import threading
    import time
    from contextlib import contextmanager
    from dataroom.settings_api import AppConfig

    reads, slow = [], threading.Event()

    class Cur:
        def fetchone(self):
            reads.append(1)
            if len(reads) > 1:
                slow.wait(5)                      # the second read hangs, as when the pool has no connection left
            return {"page_rate": 100 + len(reads)}

    class DB:
        @contextmanager
        def tx(self):
            yield SimpleNamespace(execute=lambda *_: Cur())

    cfg = AppConfig(DB(), ttl=0.01)
    assert cfg.get()["page_rate"] == 101          # the first read: everyone waits for it
    time.sleep(0.02)
    t = threading.Thread(target=cfg.get)          # this one reads again and hangs
    t.start()
    while len(reads) < 2:
        time.sleep(0.001)
    t0 = time.monotonic()
    assert cfg.get()["page_rate"] == 101          # the others keep the values they have, at once
    assert time.monotonic() - t0 < 0.5
    cfg.ttl = 60
    slow.set()
    t.join()
    assert cfg.get()["page_rate"] == 102 and len(reads) == 2
    cfg.clear()
    assert cfg.get()["page_rate"] == 103          # after a change, the next request reads again
