"""Package F: renditions built from an original plus layers, and their cache (renditions.py, rcache.py,
renditions_jobs.py, migration 044).

Same key gives identical bytes and pixel hashes on rebuild; evict and rebuild while a reader is reading;
two recipes with the same content share one rendition (and both branches can publish it); the
verification gate blocks a rendition from being stored or published; main's spare is carried to a branch
(only the changed page marked again) and a person's main copy carried to the branch with the same code;
following main places marks on the new version and goes live on its own, and holds (never guesses) when
a mark is ambiguous; the cache evicts least recently used and never what is protected. Timings of a build
per page and of a cache hit are printed (and written to $VDR_TIMINGS_OUT when set).

People: Jim and Sam (Surge), Jane and Priya (Northgate, lenders in the room)."""
import hashlib
import io
import json
import os
import statistics
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import pikepdf
import psycopg
import pypdfium2 as pdfium
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from dataroom import anchors, copies, pipeline, rcache, redact, redact_pdf, renditions, warm, worker
from dataroom import renditions_jobs  # noqa: F401  registers build_rendition, rebase_branch, rendition_copy
from dataroom.crypto import Master, encrypt_bytes
from dataroom.storage import LocalStore

KEY = b"m" * 32
OWNER, APP, WORKER = (os.environ.get(k) for k in ("VDR_OWNER_DSN", "VDR_APP_DSN", "VDR_WORKER_DSN"))
pytestmark = pytest.mark.skipif(not (OWNER and APP and WORKER), reason="set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
MAIN = renditions.MAIN
ID: dict = {}
S: dict = {}
TIMES: dict = {}


def uid(n):
    return ID.setdefault(n, f"00000000-0000-4000-9f00-{len(ID) + 1:012d}")


def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


def as_(who, sql, args=()):
    with psycopg.connect(APP) as c:
        c.execute("set search_path = vdr, public")
        c.execute("select set_config('vdr.account_id', %s, true)", (uid(who),))
        cur = c.execute(sql, args)
        row = cur.fetchone() if cur.description else None
        c.commit()
        return row


@contextmanager
def wconn():
    with psycopg.connect(WORKER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        yield c


class Db:
    """What api.py's Database gives a request: one transaction as the person, dict rows."""

    @contextmanager
    def tx(self, account_id=None):
        with psycopg.connect(APP, row_factory=dict_row) as c:
            c.execute("set search_path = vdr, public")
            if account_id:
                c.execute("select set_config('vdr.account_id', %s, true)", (account_id,))
            yield c
            c.commit()


def ctx():
    return worker.Context(WORKER, S["store"], S["master"], KEY)


def run(kinds=("build_rendition", "rebase_branch")) -> int:
    n = 0
    while worker.run_once(WORKER, S["store"], S["master"], KEY, kinds=kinds, ctx=ctx()):
        n += 1
        retried = owner("select kind, error from job where status = 'queued' and error is not null and kind = any(%s)", (list(kinds),))
        assert not retried, retried                    # a build never errors its way into a retry
    return n


def read(who, rid, **kw):
    return renditions.read(Db(), uid(who), uid("cim"), rid, store=S["store"], master=S["master"], **kw)


# ------------------------------------------------------------------------------------------- documents
FILLER = ["The business designs and installs commercial landscaping for office parks.",
          "Revenue grew in each of the last three years with steady margins.",
          "Customers are property managers on multi-year maintenance contracts.",
          "The founder intends to stay on through a transition period of two years.",
          "Equipment is owned outright and serviced in the company's own yard.",
          "Crews are scheduled weekly from a central dispatch office downtown."]


def page_lines(n: int) -> list[str]:
    lines = [f"Section {n}. Overview of operations, page {n} of the memorandum."]
    lines += [f"{FILLER[(n + k) % len(FILLER)]} Item {n}.{k}." for k in range(8)]
    if n == 2:
        lines.insert(3, "The buyer of record is Project Falcon Holdings of Dallas, Texas.")
    if n == 4:
        lines.insert(2, "Contact the owner at 214 555 0147 before any site visit.")
    return lines


def make_pdf(path: Path, pages: list[list[str]]) -> Path:
    pdf = pikepdf.Pdf.new()
    font = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica,
                                                Encoding=pikepdf.Name.WinAnsiEncoding))
    for lines in pages:
        ops = "".join(f"1 0 0 1 72 {720 - 22 * k} Tm ({t}) Tj " for k, t in enumerate(lines))
        pdf.pages.append(pikepdf.Page(pikepdf.Dictionary(
            Type=pikepdf.Name.Page, MediaBox=[0, 0, 612, 792], Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font)),
            Contents=pdf.make_stream(f"BT /F1 11 Tf {ops}ET".encode("cp1252")))))
    raw = path.with_suffix(".raw.pdf")
    pdf.save(raw)
    pipeline.clean_pdf(raw, path)
    return path


def store_version(v: int, pdf: Path):
    key = f"files/cim/v{v}.pdf"
    wrapped, blob = encrypt_bytes(pdf.read_bytes(), S["master"], f"{uid('cim')}/{v}")
    S["store"].put(key, blob)
    S["pdf"][v] = pdf
    return key, wrapped


def new_version(pdf: Path) -> int:
    v = owner("select version from file where id = %s", (uid("cim"),))[0][0] + 1
    key, wrapped = store_version(v, pdf)
    got = as_("jim", "select add_version(%s, %s, 0, null, %s, %s, %s, null, 'upload', null)",
              (uid("cim"), len(pdfium.PdfDocument(str(pdf))), key, wrapped, f"{uid('cim')}/{v}"))[0]
    owner("update file_gate set scan = 'clean'")
    return got


def text_of(pdf: bytes, page: int) -> str:
    with copies._pdfium:
        doc = pdfium.PdfDocument(pdf)
        try:
            tp = doc[page - 1].get_textpage()
            return tp.get_text_range()
        finally:
            doc.close()


def mark_on(v: int, phrase: str, page: int, with_boxes=True, mid=None) -> dict:
    """A mark as the Redact panel will save it (Package H): text anchors of the words under the box, and the
    box as drawn on that version."""
    data = S["pdf"][v].read_bytes()
    hits = [b for b in redact.find(data, phrase) if b.page == page]
    assert hits, phrase
    b = hits[0]
    text = anchors.Text(list(redact.text_layouts(data, range(1, len(pdfium.PdfDocument(data)) + 1))))
    an = anchors.anchors_in_box(text, page, [b.x, b.y, b.w, b.h])
    assert len(an) == 1
    m = {"id": mid or uuid.uuid4().hex[:8], "anchor": an[0], "reason": "test"}
    if with_boxes:
        m["boxes"] = [[b.page, b.x, b.y, b.w, b.h]]
    return m


def layer(v: int, marks: list, branch=None, ord_=10) -> str:
    payload = {"v": 1, "marks": marks}
    lid = str(uuid.uuid4())
    owner("""insert into file_layer (id, file_id, base_version, branch_id, kind, ord, payload, content_hash, created_by)
             values (%s, %s, %s, %s, 'redaction_set', %s, %s, %s, %s)""",
          (lid, uid("cim"), v, branch, ord_, Jsonb(payload), renditions.layer_hash("redaction_set", payload), uid("jim")))
    return lid


def ensure(layers, v=1, prio=20) -> str:
    with wconn() as c:
        return str(c.execute("select rendition_ensure_internal(%s, %s, %s::uuid[], %s, %s)",
                             (uid("cim"), v, layers, renditions.ENGINE, prio)).fetchone()[0])


def rrow(rid) -> dict:
    with psycopg.connect(OWNER, row_factory=dict_row) as c:
        c.execute("set search_path = vdr, public")
        return c.execute("select * from rendition where id = %s", (rid,)).fetchone()


def jobs(kind=None):
    return owner("select kind, payload, priority, status from job where (%s::text is null or kind = %s) order by id", (kind, kind))


@pytest.fixture(scope="module", autouse=True)
def db(tmp_path_factory):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
        c.execute("set search_path = vdr, public")
        for o in ["surge", "northgate"]:
            c.execute("insert into org (id, name) values (%s, %s)", (uid("o_" + o), o))
        for n, o, staff, role in [("jim", "surge", True, "deal_lead"), ("sam", "surge", True, "member"),
                                  ("jane", "northgate", False, None), ("priya", "northgate", False, None)]:
            c.execute("insert into account (id, email, name, org_id, is_staff, role) values (%s, %s, %s, %s, %s, %s)",
                      (uid(n), n + "@x.example", n.capitalize(), uid("o_" + o), staff, role))
        c.execute("insert into room (id, name, kind) values (%s, 'willow', 'deal')", (uid("room"),))
        c.execute("insert into room_group (id, room_id, name, access_ends_at) values (%s, %s, 'lenders', now() + interval '30 days')",
                  (uid("g"), uid("room")))
        for n in ["jane", "priya"]:
            c.execute("insert into membership (group_id, account_id, status, terms_accepted_at) values (%s, %s, 'active', now())", (uid("g"), uid(n)))
        c.execute("insert into folder (id, room_id, name) values (%s, %s, 'fin')", (uid("fin"), uid("room")))
        c.execute("insert into folder_perm values (%s, %s, 'view')", (uid("fin"), uid("g")))
    tmp = tmp_path_factory.mktemp("renditions")
    S.update(tmp=tmp, store=LocalStore(tmp / "store"), master=Master(os.urandom(32)), pdf={})
    S["pages"] = [page_lines(n) for n in range(1, 7)]
    v1 = make_pdf(tmp / "v1.pdf", S["pages"])
    key, wrapped = store_version(1, v1)
    owner("""insert into file (id, room_id, folder_id, name, kind, status, uploaded_by, storage_key, wrapped_key, pages)
             values (%s, %s, %s, 'cim', 'pdf', 'published', %s, %s, %s, 6)""",
          (uid("cim"), uid("room"), uid("fin"), uid("jim"), key, wrapped))
    owner("""insert into file_version (file_id, version, storage_key, wrapped_key, aad, pages, bytes)
             values (%s, 1, %s, %s, %s, 6, 0) on conflict (file_id, version) do update
             set storage_key = excluded.storage_key, wrapped_key = excluded.wrapped_key, aad = excluded.aad, pages = 6""",
          (uid("cim"), key, wrapped, f"{uid('cim')}/1"))
    owner("update file_gate set scan = 'clean'")
    owner("update job set status = 'done' where kind in ('mark_copy', 'index', 'ocr')")     # main's own copies: only where a test asks
    warm.cache.clear()
    yield
    out = os.environ.get("VDR_TIMINGS_OUT")
    if out and TIMES:
        Path(out).write_text(json.dumps(TIMES, indent=2))


# =============================================================================================== keys
def test_the_key_in_python_is_the_key_in_sql_and_a_layer_hash_is_canonical():
    p1 = {"v": 1, "marks": [{"id": "a", "anchor": {"kind": "rule", "term": "Falcon", "v": 1}}]}
    p2 = json.loads(json.dumps(p1))
    assert renditions.layer_hash("redaction_set", p1) == renditions.layer_hash("redaction_set", dict(reversed(list(p2.items()))))
    assert renditions.layer_hash("redaction_set", p1) != renditions.layer_hash("pdf_ops", p1)
    a = layer(1, [{"id": "a", "anchor": {"kind": "rule", "term": "Falcon", "v": 1, "case": False, "whole_word": True}}])
    b = layer(1, [{"id": "b", "anchor": {"kind": "rule", "term": "555", "v": 1, "case": False, "whole_word": True}}], ord_=11)
    sk = owner("select storage_key from file_version where file_id = %s and version = 1", (uid("cim"),))[0][0]
    hashes = [bytes(h[0]) for h in owner("select content_hash from file_layer where id = any(%s::uuid[]) order by ord", ([a, b],))]
    with wconn() as c:
        for order in ([a, b], [b, a], []):
            sql = bytes(c.execute("select rendition_key(%s, 1, %s::uuid[], %s)", (uid("cim"), order, renditions.ENGINE)).fetchone()[0])
            hs = hashes if order == [a, b] else hashes[::-1] if order else []
            assert sql == renditions.content_key(renditions.ENGINE, uid("cim"), 1, sk, hs)
    with psycopg.connect(APP) as c:                       # the API role cannot make keys or renditions without being staff
        c.execute("set search_path = vdr, public")
        with pytest.raises(psycopg.Error):
            c.execute("select rendition_key(%s, 1, %s::uuid[], 'x')", (uid("cim"), [a]))
    with pytest.raises(psycopg.Error):
        as_("jane", "select rendition_ensure(%s, 1, %s::uuid[], %s)", (uid("cim"), [a], renditions.ENGINE))
    S["rule_layers"] = (a, b)


# ============================================================================================= build
def test_a_rendition_is_built_per_page_verified_and_put_back_together_exactly():
    lid = layer(1, [mark_on(1, "Project Falcon Holdings", 2)], ord_=20)
    rid = ensure([lid])
    assert jobs("build_rendition")[-1][1] == {"rendition": rid}
    t = time.perf_counter()
    assert run() == 1
    TIMES["build_one_marked_page_of_6_ms"] = round((time.perf_counter() - t) * 1000, 1)
    r = rrow(rid)
    assert r["status"] == "ready" and r["blob_key"] and r["verify_report"]["clean"] is True
    pm = r["page_map"]
    assert pm["mode"] == "pages" and pm["built"] == [2] and pm["pages"] == 6 and pm["patch_bytes"] < pm["bytes"]
    assert len(r["page_hashes"]) == 6
    warm.cache.clear()
    t = time.perf_counter()
    pdf = read("jim", rid)
    TIMES["read_cold_assemble_ms"] = round((time.perf_counter() - t) * 1000, 1)
    assert hashlib.sha256(pdf).hexdigest() == pm["sha256"]
    assert "Falcon" not in text_of(pdf, 2) and "Dallas" in text_of(pdf, 2)
    orig = S["pdf"][1].read_bytes()
    for n in (1, 3, 4, 5, 6):
        assert text_of(pdf, n) == text_of(orig, n)
    same = copies.same_pages(S["pdf"][1], _write(pdf, "r1.pdf"))          # what carry_copy skips without drawing
    assert same == {1, 3, 4, 5, 6}
    assert [bytes(h) for h in r["page_hashes"]] == renditions.page_hashes(pdf)
    hits = []
    for _ in range(20):
        t = time.perf_counter()
        read("jim", rid)
        hits.append((time.perf_counter() - t) * 1000)
    TIMES["read_cache_hit_ms_median"] = round(statistics.median(hits), 2)
    TIMES["read_cache_hit_ms_max"] = round(max(hits), 2)
    S["r1"], S["l1"] = rid, lid


def _write(data: bytes, name: str) -> Path:
    p = S["tmp"] / name
    p.write_bytes(data)
    return p


def test_build_time_per_marked_page():
    """Every page of a 6-page file marked: per-page cost of resolve, redact, verify and patch."""
    marks = []
    for n in range(1, 7):
        marks.append(mark_on(1, f"Overview of operations, page {n}", n))
    lid = layer(1, marks, ord_=30)
    data = S["pdf"][1].read_bytes()
    lay = renditions._layers
    with wconn() as c:
        layers = lay(c, [lid])
    runs = []
    for _ in range(3):
        t = time.perf_counter()
        b = renditions.build_bytes(data, 1, layers)
        runs.append((time.perf_counter() - t) * 1000)
    assert b.verify_report["clean"] and b.page_map["mode"] == "whole"     # every page built: nothing to take from main
    TIMES["build_6_of_6_pages_marked_ms_median"] = round(statistics.median(runs), 1)
    TIMES["build_per_marked_page_ms"] = round(statistics.median(runs) / 6, 1)
    TIMES["build_6_of_6_breakdown_ms"] = b.ms
    TIMES["fallback_pages"] = b.verify_report["fallback_pages"]
    TIMES["patch_vs_whole_bytes_one_page"] = rrow(S["r1"])["page_map"]["patch_bytes"], rrow(S["r1"])["page_map"]["bytes"]


# ============================================================================== same key, same pixels
def test_same_key_gives_identical_pixel_hashes_on_rebuild():
    rid = S["r1"]
    before = rrow(rid)
    with wconn() as c:
        assert rcache.evict(c, S["store"], rid, force=True)
    gone = rrow(rid)
    assert gone["blob_key"] is None and gone["status"] == "ready" and gone["page_hashes"] == before["page_hashes"]
    assert not S["store"].exists(before["blob_key"])
    warm.cache.clear()
    t = time.perf_counter()
    with wconn() as c:
        renditions.build(c, ctx(), rid)
    TIMES["rebuild_after_eviction_ms"] = round((time.perf_counter() - t) * 1000, 1)
    after = rrow(rid)
    assert after["blob_key"] != before["blob_key"]                       # a fresh entry under its own key
    assert after["page_map"]["sha256"] == before["page_map"]["sha256"]
    warm.cache.clear()
    pdf = read("jim", rid)
    assert renditions.page_hashes(pdf) == [bytes(h) for h in before["page_hashes"]]
    # and from nothing: a second build of the same recipe in memory gives the same bytes again
    with wconn() as c:
        layers = renditions._layers(c, [S["l1"]])
    again = renditions.build_bytes(S["pdf"][1].read_bytes(), 1, layers)
    assert hashlib.sha256(again.pdf).hexdigest() == before["page_map"]["sha256"]
    assert again.stored == renditions.build_bytes(S["pdf"][1].read_bytes(), 1, layers).stored


def test_a_rebuild_that_differs_is_never_stored(monkeypatch):
    rid = S["r1"]
    with wconn() as c:
        assert rcache.evict(c, S["store"], rid, force=True)
    real = renditions.build_bytes

    def other(*a, **kw):                                    # an engine that no longer gives the same bytes
        b = real(*a, **kw)
        b.page_map = dict(b.page_map, sha256="0" * 64)
        return b
    monkeypatch.setattr(renditions, "build_bytes", other)
    with wconn() as c, pytest.raises(renditions.Fail, match="rebuild"):
        renditions.build(c, ctx(), rid)
    r = rrow(rid)
    assert r["blob_key"] is None and r["status"] == "failed"
    owner("update rendition set status = 'ready', verify_report = verify_report - 'rebuild_differs' where id = %s", (rid,))
    monkeypatch.undo()
    with wconn() as c:
        renditions.build(c, ctx(), rid)
    assert rrow(rid)["blob_key"]


# ====================================================================================== evict mid-read
def test_evict_and_rebuild_mid_read():
    """A reader that already holds the cache key when the entry is evicted gets the same bytes, rebuilt."""
    rid = S["r1"]
    want = rrow(rid)["page_map"]["sha256"]
    warm.cache.clear()
    real_get = S["store"].get
    evicted = threading.Event()

    def get(key):                                            # the eviction lands between the key and the read
        if key.startswith("renditions/") and not evicted.is_set():
            evicted.set()
            with wconn() as c:
                assert rcache.evict(c, S["store"], rid, force=True)
        return real_get(key)
    S["store"].get = get
    stop = threading.Event()

    def worker_loop():
        while not stop.is_set():
            if not run(("build_rendition",)):
                time.sleep(0.01)
    w = threading.Thread(target=worker_loop, daemon=True)
    w.start()
    try:
        t = time.perf_counter()
        pdf = read("jim", rid, wait=30)
        TIMES["read_after_eviction_mid_read_ms"] = round((time.perf_counter() - t) * 1000, 1)
    finally:
        stop.set()
        w.join(10)
        S["store"].get = real_get
    assert evicted.is_set()
    assert hashlib.sha256(pdf).hexdigest() == want
    assert rrow(rid)["blob_key"]
    builds = owner("select count(*) from job where kind = 'build_rendition' and payload->>'rendition' = %s and status = 'done'", (rid,))[0][0]
    assert builds >= 2


def test_a_reader_waits_then_is_told_it_is_being_prepared():
    rid = S["r1"]
    with wconn() as c:
        assert rcache.evict(c, S["store"], rid, force=True)
    warm.cache.clear()
    t = time.perf_counter()
    with pytest.raises(renditions.Pending):
        read("jim", rid, wait=0.3)
    assert 0.25 < time.perf_counter() - t < 2
    q = owner("select priority from job where kind = 'build_rendition' and payload->>'rendition' = %s and status = 'queued'", (rid,))
    assert q == [(10,)]                                      # one build, at the reader's priority
    with pytest.raises(renditions.Pending):
        read("jim", rid, wait=0.05)
    assert len(owner("select 1 from job where kind = 'build_rendition' and payload->>'rendition' = %s and status = 'queued'", (rid,))) == 1
    run(("build_rendition",))
    assert read("jim", rid)
    with pytest.raises(renditions.Unavailable):              # nobody outside Surge reads a rendition they are not served
        read("jane", rid)


def test_what_package_g_calls_a_page_the_changed_pages_and_a_persons_copy():
    rid = S["r1"]
    one = renditions.read_page(Db(), uid("jim"), uid("cim"), rid, 2, store=S["store"], master=S["master"])
    assert len(pikepdf.open(io.BytesIO(one)).pages) == 1 and "Falcon" not in text_of(one, 1) and "Dallas" in text_of(one, 1)
    assert renditions.read_page(Db(), uid("jim"), uid("cim"), rid, 2, store=S["store"], master=S["master"]) == one
    with pytest.raises(renditions.Unavailable):
        renditions.read_page(Db(), uid("jim"), uid("cim"), rid, 7, store=S["store"], master=S["master"])
    assert renditions.changed_pages(Db(), uid("jim"), uid("cim"), rid, store=S["store"], master=S["master"]) == [2]
    assert renditions.changed_pages(Db(), uid("jim"), uid("cim"), renditions.MAIN, store=S["store"], master=S["master"]) == []
    with pytest.raises(renditions.Unavailable):
        renditions.changed_pages(Db(), uid("jane"), uid("cim"), rid, store=S["store"], master=S["master"])
    # a person's copy of a rendition: carried from their ready main copy (same code), or new; never mark_copy
    owner("delete from marked_copy where account_id in (%s, %s)", (uid("jane"), uid("priya")))
    before = {r[0] for r in owner("select id from marked_copy")}
    main_copy = owner("""insert into marked_copy (file_id, version, code, account_id, assigned_at, status, ready_at)
                         values (%s, 1, new_code(), %s, now(), 'ready', now()) returning id, code""", (uid("cim"), uid("jane")))[0]
    with wconn() as c:
        jc = str(c.execute("select rendition_copy_for(%s, %s)", (rid, uid("jane"))).fetchone()[0])
        assert str(c.execute("select rendition_copy_for(%s, %s)", (rid, uid("jane"))).fetchone()[0]) == jc
        pc = str(c.execute("select rendition_copy_for(%s, %s)", (rid, uid("priya"))).fetchone()[0])
    j = owner("select code, carried_from, rendition_id, account_id from marked_copy where id = %s", (jc,))[0]
    assert j[0] == main_copy[1] and j[1] == main_copy[0] and str(j[2]) == rid and str(j[3]) == uid("jane")
    p = owner("select code <> %s, carried_from, rendition_id from marked_copy where id = %s", (main_copy[1], pc))[0]
    assert p[0] and p[1] is None and str(p[2]) == rid
    kinds = owner("select kind, payload from job where payload->>'copy' in (%s, %s) and status = 'queued'", (jc, pc))
    assert sorted(k for k, _ in kinds) == ["rendition_copy", "rendition_copy"]
    assert {"copy": jc, "source": str(main_copy[0])} in [pl for _, pl in kinds]
    owner("update job set status = 'cancelled' where kind in ('rendition_copy', 'mark_copy') and status = 'queued'")
    made = [r[0] for r in owner("select id from marked_copy") if r[0] not in before]
    owner("delete from marked_copy where id = any(%s::uuid[]) and carried_from is not null", (made,))
    owner("delete from marked_copy where id = any(%s::uuid[])", (made,))


# ============================================================================================== dedupe
def test_same_content_shares_one_rendition_and_both_branches_publish_it():
    m = mark_on(1, "214 555 0147", 4, mid="phone")
    b1 = str(as_("jim", "select branch_create(%s, 'Northgate', null, 'lender view', false, null)", (uid("cim"),))[0])
    b2 = str(as_("jim", "select branch_create(%s, 'Second', null, 'same marks', false, null)", (uid("cim"),))[0])
    l1, l2 = layer(1, [m], branch=b1), layer(1, [m], branch=b2)          # two layer rows, one content
    for b, lid in ((b1, l1), (b2, l2)):
        as_("jim", "select branch_layer_add(%s, %s)", (b, lid))
    as_("jim", "select branch_audience_add(%s, %s, %s)", (uid("cim"), b1, uid("jane")))
    s1 = str(as_("jim", "select branch_draft(%s)", (b1,))[0])
    s2 = str(as_("jim", "select branch_draft(%s)", (b2,))[0])
    assert [j[1] for j in jobs("build_rendition")[-2:]] == [{"state": s1}, {"state": s2}]
    before = owner("select count(*) from rendition")[0][0]
    run(("build_rendition",))
    r1, r2 = (owner("select rendition_id from branch_state where id = %s", (s,))[0][0] for s in (s1, s2))
    assert r1 == r2 and owner("select count(*) from rendition")[0][0] == before + 1
    assert owner("select layers from rendition where id = %s", (r1,))[0][0] == [uuid.UUID(l1)]
    built = owner("select count(*) from job where kind = 'build_rendition' and status = 'done' and payload->>'rendition' = %s", (str(r1),))[0][0]
    assert built <= 1                                        # built once (inline for the first state, a no-op after)
    as_("jim", "select branch_publish(%s)", (s1,))
    as_("jim", "select branch_publish(%s)", (s2,))           # 041 refused this: the rendition's layer ids are b1's
    assert str(as_("jane", "select my_rendition(%s)", (uid("cim"),))[0]) == str(r1)
    assert str(as_("priya", "select my_rendition(%s)", (uid("cim"),))[0]) == MAIN
    pdf = read("jane", str(r1))
    assert "555 0147" not in text_of(pdf, 4) and "Falcon" in text_of(pdf, 2)
    with pytest.raises(renditions.Unavailable):
        read("priya", str(r1))
    assert read("priya", MAIN) == S["pdf"][1].read_bytes()
    S.update(b1=b1, s1=s1, branch_r=str(r1), phone_mark=m)


# ======================================================================================== verify gate
def test_the_verification_gate_blocks_storing_and_publishing(monkeypatch):
    lid = layer(1, [mark_on(1, "Item 3.4", 3)], ord_=40)
    rid = ensure([lid])
    calls = []

    def failing(*a, **k):
        calls.append(1)
        return {"ok": False, "pages": {}, "doc": {}, "failures": ["page 3: pdfium_under"]}
    monkeypatch.setattr(redact_pdf.verify, "check", failing)
    run(("build_rendition",))
    assert calls
    r = rrow(rid)
    assert r["status"] == "failed" and r["blob_key"] is None and r["verify_report"]["clean"] is False
    assert "verified" in r["verify_report"]["reason"]
    assert owner("select status from job where kind = 'build_rendition' and payload->>'rendition' = %s", (rid,)) == [("failed",)]
    with pytest.raises(renditions.Unavailable):
        read("jim", rid)
    assert not owner("select 1 from job where kind = 'build_rendition' and payload->>'rendition' = %s and status = 'queued'", (rid,))
    # a branch whose draft needs that rendition cannot publish
    b = str(as_("jim", "select branch_create(%s, 'Gate', null, null, false, null)", (uid("cim"),))[0])
    bl = layer(1, [mark_on(1, "Item 3.4", 3)], branch=b)
    as_("jim", "select branch_layer_add(%s, %s)", (b, bl))
    st = str(as_("jim", "select branch_draft(%s)", (b,))[0])
    run(("build_rendition",))
    sr = owner("select rendition_id from branch_state where id = %s", (st,))[0][0]
    assert rrow(sr)["status"] == "failed"
    with pytest.raises(psycopg.Error, match="still being prepared"):
        as_("jim", "select branch_publish(%s)", (st,))
    monkeypatch.undo()
    # and a stored rendition whose report is not clean cannot publish either (041's check, kept in 044)
    owner("update rendition set status = 'ready', verify_report = '{\"clean\": false}' where id = %s", (sr,))
    with pytest.raises(psycopg.Error, match="found something"):
        as_("jim", "select branch_publish(%s)", (st,))
    owner("update rendition set status = 'failed' where id = %s", (sr,))


def test_a_layer_whose_hash_lies_is_not_built():
    lid = str(uuid.uuid4())
    payload = {"v": 1, "marks": [mark_on(1, "Item 5.2", 5)]}
    owner("""insert into file_layer (id, file_id, base_version, kind, ord, payload, content_hash, created_by)
             values (%s, %s, 1, 'redaction_set', 50, %s, %s, %s)""",
          (lid, uid("cim"), Jsonb(payload), renditions.layer_hash("redaction_set", {"v": 1, "marks": []}), uid("jim")))
    rid = ensure([lid])
    run(("build_rendition",))
    r = rrow(rid)
    assert r["status"] == "failed" and r["blob_key"] is None and "hash" in r["verify_report"]["reason"]


# ===================================================================================== spares and copies
def test_main_spare_and_a_persons_copy_are_carried_to_the_branch(monkeypatch):
    pytest.importorskip("trustmark")
    from dataroom import robust
    # copies other tests queued (the Northgate branch's spare) wait; this test runs its own
    owner("update job set status = 'cancelled' where kind = 'rendition_copy' and status = 'queued'")
    # main's spare and Jane's own main copy, marked from nothing
    owner("select ensure_spare(%s)", (uid("cim"),))
    run(("mark_copy",))
    spare = owner("select id::text, code from marked_copy where file_id = %s and account_id is null and rendition_id is null and status = 'ready'",
                  (uid("cim"),))[0]
    before = {n: S["store"].get(copies._key(spare[0], n)) for n in range(1, 7)}
    # a branch on page 2 with an audience: its draft is built and takes main's spare
    b = str(as_("jim", "select branch_create(%s, 'Spare', null, null, false, null)", (uid("cim"),))[0])
    bl = layer(1, [mark_on(1, "Project Falcon Holdings", 2)], branch=b)
    as_("jim", "select branch_layer_add(%s, %s)", (b, bl))
    as_("jim", "select branch_audience_add(%s, %s, %s)", (uid("cim"), b, uid("priya")))
    st = str(as_("jim", "select branch_draft(%s)", (b,))[0])
    run(("build_rendition",))
    rid = str(owner("select rendition_id from branch_state where id = %s", (st,))[0][0])
    row = owner("select rendition_id::text, status, code from marked_copy where id = %s", (spare[0],))[0]
    assert row == (rid, "queued", spare[1])                  # moved, same code, to be carried
    q = owner("select payload, priority from job where kind = 'rendition_copy' and payload->>'copy' = %s", (spare[0],))[0]
    assert q == ({"copy": spare[0], "from": "main"}, 100)
    assert owner("select count(*) from marked_copy where file_id = %s and account_id is null and rendition_id is null and status = 'queued'",
                 (uid("cim"),))[0][0] == 1                   # main gets a new spare
    tm, calls = robust._model(), [0]
    real = tm.encode
    monkeypatch.setattr(tm, "encode", lambda *a, **k: (calls.__setitem__(0, calls[0] + 1), real(*a, **k))[1])
    t = time.perf_counter()
    worker.run_once(WORKER, S["store"], S["master"], KEY, kinds=("rendition_copy",), ctx=ctx())
    TIMES["branch_spare_carried_from_main_spare_s"] = round(time.perf_counter() - t, 2)
    assert owner("select status from marked_copy where id = %s", (spare[0],))[0][0] == "ready"
    tiles = len(robust.tiles(1584, copies.WIDTH))
    assert 0 < calls[0] < tiles                               # a few tiles of page 2, never a page from nothing
    for n in (1, 3, 4, 5, 6):
        assert S["store"].get(copies._key(spare[0], n)) == before[n]      # untouched pages not even rewritten
    assert S["store"].get(copies._key(spare[0], 2)) != before[2]
    # a person's main copy carried to the branch: same code, new row, the source untouched
    owner("select ensure_spare(%s)", (uid("cim"),))
    run(("mark_copy",))
    jc = owner("select id::text, code from marked_copy where file_id = %s and account_id is null and rendition_id is null and status = 'ready'",
               (uid("cim"),))[0]
    owner("update marked_copy set account_id = %s, assigned_at = now() where id = %s", (uid("jim"), jc[0]))
    new = str(owner("select rendition_carry_copy(%s, %s, 10)", (jc[0], rid))[0][0])
    assert owner("select code, account_id::text, carried_from::text, rendition_id::text, version from marked_copy where id = %s", (new,))[0] == \
        (jc[1], uid("jim"), jc[0], rid, 1)
    calls[0] = 0
    t = time.perf_counter()
    worker.run_once(WORKER, S["store"], S["master"], KEY, kinds=("rendition_copy",), ctx=ctx())
    TIMES["own_copy_carried_to_branch_s"] = round(time.perf_counter() - t, 2)
    assert owner("select status from marked_copy where id = %s", (new,))[0][0] == "ready" and 0 < calls[0] < tiles
    assert owner("select status, rendition_id from marked_copy where id = %s", (jc[0],))[0] == ("ready", None)
    with pytest.raises(psycopg.Error):                         # a spare (nobody's) cannot be carried into someone's row
        owner("select rendition_carry_copy(%s, %s, 10)", (spare[0], rid))


# ======================================================================================== follow main
def test_following_main_places_marks_and_goes_live_on_its_own_or_holds():
    b1 = S["b1"]
    as_("jim", "select branch_follow(%s, true, null)", (b1,))
    as_("sam", "select branch_follow_approve(%s)", (b1,))
    old_live = S["s1"]
    # a second branch, also following, whose mark will be ambiguous: version 2 repeats page 2
    b3 = str(as_("jim", "select branch_create(%s, 'Repeat', null, null, false, null)", (uid("cim"),))[0])
    l3 = layer(1, [mark_on(1, "Project Falcon Holdings", 2, mid="falcon")], branch=b3)
    as_("jim", "select branch_layer_add(%s, %s)", (b3, l3))
    s3 = str(as_("jim", "select branch_draft(%s)", (b3,))[0])
    run(("build_rendition",))
    as_("jim", "select branch_publish(%s)", (s3,))
    as_("jim", "select branch_follow(%s, true, null)", (b3,))
    as_("sam", "select branch_follow_approve(%s)", (b3,))
    # version 2: a cover page in front, page 2 (Falcon) now page 3, and a copy of it as page 4
    pages = [["Cover. Confidential information memorandum, prepared for discussion only."]] + S["pages"][:2] + [S["pages"][1]] + S["pages"][2:]
    v2 = make_pdf(S["tmp"] / "v2.pdf", pages)
    assert new_version(v2) == 2
    q = [j[1] for j in jobs("rebase_branch")]
    assert {"branch": b1, "version": 2} in q and {"branch": b3, "version": 2} in q
    t = time.perf_counter()
    run(("rebase_branch",))
    TIMES["rebase_two_branches_s"] = round(time.perf_counter() - t, 2)
    live1 = owner("select id::text, base_version, carry_report, published_by, rendition_id::text from branch_state where branch_id = %s and status = 'live'", (b1,))[0]
    assert live1[0] != old_live and live1[1] == 2 and live1[3] is None              # live on its own, nobody pressed publish
    assert live1[2]["lost"] == 0 and live1[2]["ambiguous"] == 0 and live1[2]["placed"] == 1 and live1[2]["moved"] == 1
    assert owner("select status from branch_state where id = %s", (old_live,))[0][0] == "superseded"
    pdf = read("jane", live1[4])
    assert "555 0147" not in text_of(pdf, 6) and "Falcon" in text_of(pdf, 3) and len(pdfium.PdfDocument(pdf)) == 8
    # the ambiguous one: held, readers stay on the old state, never guessed
    held = owner("select status, carry_report, rendition_id from branch_state where branch_id = %s and status <> 'superseded' order by seq desc limit 1", (b3,))[0]
    assert held[0] == "needs_update" and held[1]["ambiguous"] == 1 and held[2] is None
    assert held[1]["marks"][0]["status"] == "ambiguous" and held[1]["marks"][0].get("candidates") == 2
    assert owner("select id::text from branch_state where branch_id = %s and status = 'live'", (b3,))[0][0] == s3
    # nothing more to do on a second run
    owner("insert into job (kind, file_id, payload, priority) values ('rebase_branch', %s, %s, 100)", (uid("cim"), Jsonb({"branch": b1, "version": 2})))
    run(("rebase_branch",))
    assert owner("select count(*) from branch_state where branch_id = %s and base_version = 2", (b1,))[0][0] == 1


def test_a_branch_not_following_never_moves():
    b = str(as_("jim", "select branch_create(%s, 'Still', null, null, false, null)", (uid("cim"),))[0])
    bl = layer(1, [S["phone_mark"]], branch=b)
    as_("jim", "select branch_layer_add(%s, %s)", (b, bl))
    st = str(as_("jim", "select branch_draft(%s, 1)", (b,))[0])
    run(("build_rendition",))
    as_("jim", "select branch_publish(%s)", (st,))
    v3 = make_pdf(S["tmp"] / "v3.pdf", S["pages"])
    new_version(v3)
    assert not [j for j in jobs("rebase_branch") if j[1].get("branch") == b]
    assert owner("select base_version from branch_state where branch_id = %s and status = 'live'", (b,))[0][0] == 1


# =============================================================================================== cache
def test_the_cache_evicts_least_recently_used_and_never_what_is_protected():
    # three renditions of main-line rule layers on version 1 (not current any more: version 3 is)
    a, b = S["rule_layers"]
    rids = [ensure([a]), ensure([b]), ensure([a, b])]
    run(("build_rendition",))
    for i, r in enumerate(rids):
        assert rrow(r)["blob_key"], r
        owner("update rendition set used_at = now() - make_interval(hours => %s) where id = %s", (10 - i, r))
    with wconn() as c:
        rcache.freeze(c, rids[0])                           # the oldest, frozen: kept
        total = rcache.usage(c)
        keep = total - rrow(rids[1])["blob_bytes"]
        gone = rcache.enforce(c, S["store"], cap=keep)
    assert gone == [rids[1]]                                 # the least recently used unfrozen one
    assert rrow(rids[0])["blob_key"] and rrow(rids[2])["blob_key"] and rrow(rids[1])["blob_key"] is None
    with wconn() as c:
        gone = rcache.enforce(c, S["store"], cap=0)
    assert rids[2] in gone and rids[0] not in gone and rrow(rids[0])["blob_key"]   # frozen survives a cap of nothing
    # an open visit protects; so does main's current rendition
    owner("""insert into view_session (code, account_id, file_id, rendition_id) values ('VISIT001', %s, %s, %s)""",
          (uid("jane"), uid("cim"), S["branch_r"]))
    with wconn() as c:
        if not rrow(S["branch_r"])["blob_key"]:
            renditions.build(c, ctx(), S["branch_r"])
        assert rcache.protected(c, S["branch_r"])
        assert not rcache.evict(c, S["store"], S["branch_r"])
    main_layer = layer(3, [{"id": "r", "anchor": anchors.rule_anchor("Falcon")}], ord_=60)
    mr = ensure([main_layer], v=3)
    run(("build_rendition",))
    with wconn() as c:
        assert rcache.protected(c, mr) and not rcache.evict(c, S["store"], mr)
    r = rrow(mr)
    assert r["verify_report"]["clean"] and r["page_map"]["built"] == [2]
    pdf = read("jim", mr)
    assert all("Falcon" not in text_of(pdf, n) for n in range(1, 7))


def test_freeze_served_keeps_what_was_served_under_a_retiring_engine():
    with wconn() as c:
        got = rcache.freeze_served(c, renditions.ENGINE)
    assert S["branch_r"] in got and rrow(S["branch_r"])["frozen"]


def test_timings_report(capsys):
    with capsys.disabled():
        print("\nrendition timings:", json.dumps(TIMES, indent=1))


# ================================================================================ the real supervisor
def test_the_real_supervisor_starts_with_the_rendition_pool_and_runs_its_jobs(tmp_path):
    """`python -m dataroom.jobs` as the service runs it (16 Nov: a *_jobs module's new pool crash-looped the
    live supervisor). It must stay up, list the renditions pool, and spawn a worker that takes a job."""
    owner("update job set status = 'cancelled' where status in ('queued', 'running')")
    bogus = str(uuid.uuid4())
    owner("insert into job (kind, file_id, payload, priority) values ('build_rendition', %s, %s, 10)",
          (uid("cim"), Jsonb({"rendition": bogus})))
    env = {k: v for k, v in os.environ.items() if k not in ("VDR_CONVERT_DIR", "VDR_CLAMD_SOCKET", "VDR_POOLS")}
    env.update(VDR_WORKER_DSN=WORKER, VDR_STORE_DIR=str(tmp_path / "store"), VDR_MAIL_LOG=str(tmp_path / "mail.log"))
    log = tmp_path / "supervisor.log"
    with open(log, "w") as out:
        p = subprocess.Popen([sys.executable, "-m", "dataroom.jobs", "renditions"], cwd=Path(__file__).resolve().parents[1],
                             env=env, stdout=out, stderr=subprocess.STDOUT)
    try:
        status = None
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline and p.poll() is None:
            status = owner("select status, error from job where payload->>'rendition' = %s", (bogus,))[0]
            if status[0] in ("failed", "done"):
                break
            time.sleep(0.5)
        text = log.read_text()
        assert p.poll() is None, text                                   # still up
        assert "renditions 1..2 x 400 MB" in text, text
        assert status == ("failed", "Fail: no such rendition"), (status, text)    # a renditions worker took it
    finally:
        p.terminate()
        p.wait(30)
