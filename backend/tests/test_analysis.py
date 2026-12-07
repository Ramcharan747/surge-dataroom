"""Package Y, one-time document analysis (dataroom/analysis.py, analysis_jobs.py, migration 046).

Without a database: a record gives exactly what today's readers work out from the PDF (redact.text_layout,
textindex.read_pdf / read_version with OCR, redline._words), plus blocks in reading order, regions, fonts
with the matcher's inputs, table flags and fingerprints.

With the test database, in order: an upload is analysed once, by one job; staff read it and outside people
do not; a second request does no work, the same bytes again make no record, and a redacted version makes a
record only for the page it changed; OCR that arrives later fills in only the waiting pages; a new analyser
version re-runs as a backfill at low priority and keeps the old results readable until the new ones exist,
and prune deletes the old ones unless pinned. People: Jim (Surge), Jane (lender in the room)."""
import ctypes
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pikepdf
import psycopg
import pypdfium2 as pdfium
import pypdfium2.raw as R
import pytest

from dataroom import analysis, analysis_jobs, jobs, redact, redline, textindex, worker
from dataroom.copies import page_prints
from dataroom.jobs import Pool
from test_pipeline import make_pdf
from test_textindex import ocr_double, scan_pdf

OWNER, APP, WORKER = (os.environ.get(k) for k in ("VDR_OWNER_DSN", "VDR_APP_DSN", "VDR_WORKER_DSN"))
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
HDR = {"x-requested-with": "dataroom"}
S: dict = {}
FONT = next((p for p in ("/usr/share/fonts/truetype/crosextra/Carlito-Regular.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                         "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf") if Path(p).exists()), None)


# ------------------------------------------------------------------------------- test documents
def _page(pdf, ops: str, font=None, **extra):
    res = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font)) if font is not None else pikepdf.Dictionary()
    pdf.pages.append(pikepdf.Page(pikepdf.Dictionary(Type=pikepdf.Name.Page, MediaBox=[0, 0, 612, 792], Resources=res,
                                                     Contents=pdf.make_stream(ops.encode("latin-1")), **extra)))


def odd_pdf(path: Path) -> Path:
    """A rotated, cropped page; a word broken with a soft hyphen at a line end and over a page end; two columns
    under a heading; a ruled grid; a table without rules."""
    pdf = pikepdf.Pdf.new()
    font = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica,
                                                Encoding=pikepdf.Name.WinAnsiEncoding))
    lines = "".join(f"1 0 0 1 72 {700 - 20 * k} Tm (Clause {k + 1}: the purchase price is subject to agree\xad) Tj "
                    f"1 0 0 1 72 {690 - 20 * k} Tm (ment by both parties) Tj " for k in range(6))
    _page(pdf, f"BT /F1 11 Tf {lines}ET", font, Rotate=90, CropBox=[20, 30, 600, 760])
    left = "".join(f"1 0 0 1 60 {640 - 14 * k} Tm (Left column line {k + 1} of the memorandum text) Tj " for k in range(10))
    right = "".join(f"1 0 0 1 330 {640 - 14 * k} Tm (Right column line {k + 1} of the memorandum) Tj " for k in range(10))
    _page(pdf, f"BT /F1 20 Tf 1 0 0 1 60 720 Tm (Executive Summary of the Business) Tj /F1 10 Tf {left}{right}"
               f"1 0 0 1 60 100 Tm (The last line of this page ends in agree\xad) Tj ET", font)
    grid = "".join(f"72 {600 - 30 * r} m 472 {600 - 30 * r} l S " for r in range(5)) + \
        "".join(f"{72 + 100 * c} 480 m {72 + 100 * c} 600 l S " for c in range(5))
    cells = "".join(f"1 0 0 1 {80 + 100 * c} {580 - 30 * r} Tm (R{r}C{c}) Tj " for r in range(4) for c in range(4))
    _page(pdf, f"BT /F1 9 Tf 1 0 0 1 72 720 Tm (ment continues on this page) Tj ET 0.5 w {grid}BT /F1 9 Tf {cells}ET", font)
    rows = "".join(f"1 0 0 1 72 {700 - 16 * r} Tm (Item {r}) Tj 1 0 0 1 250 {700 - 16 * r} Tm ({1000 + 37 * r:,}) Tj "
                   f"1 0 0 1 400 {700 - 16 * r} Tm ({2000 + 53 * r:,}) Tj " for r in range(8))
    _page(pdf, f"BT /F1 10 Tf {rows}ET", font)
    pdf.save(path)
    return path


def embedded_pdf(path: Path, text: str = "Quarterly revenue grew to 4,250,000 in fiscal 2025.") -> Path:
    """One line set in a real TrueType font, embedded by PDFium."""
    doc = pdfium.PdfDocument.new()
    page = doc.new_page(612, 792)
    data = Path(FONT).read_bytes()
    buf = (ctypes.c_uint8 * len(data)).from_buffer_copy(data)
    font = R.FPDFText_LoadFont(doc.raw, buf, len(data), R.FPDF_FONT_TRUETYPE, 0)
    obj = R.FPDFPageObj_CreateTextObj(doc.raw, font, ctypes.c_float(14))
    ws = ctypes.create_string_buffer((text + "\0").encode("utf-16-le"))
    R.FPDFText_SetText(obj, ctypes.cast(ws, ctypes.POINTER(ctypes.c_ushort)))
    R.FPDFPageObj_Transform(obj, 1, 0, 0, 1, 72, 700)
    R.FPDFPage_InsertObject(page.raw, obj)
    R.FPDFPage_GenerateContent(page.raw)
    doc.save(str(path))
    return path


def same_redline(a: redline.Doc, b: redline.Doc) -> bool:
    if (a.lines, a.pages, a.empty, len(a.toks)) != (b.lines, b.pages, b.empty, len(b.toks)):
        return False
    for x, y in zip(a.toks, b.toks):
        if (x.text, x.page, x.line, len(x.rects)) != (y.text, y.page, y.line, len(y.rects)):
            return False
        if any(p[0] != q[0] or max(abs(u - v) for u, v in zip(p[1:], q[1:])) > 1e-6 for p, q in zip(x.rects, y.rects)):
            return False
    return True


# =============================================================================== no database
@pytest.mark.parametrize("make", ["plain", "odd"])
def test_a_record_gives_what_todays_readers_work_out(tmp_path, make):
    path = make_pdf(tmp_path / "a.pdf", pages=3) if make == "plain" else odd_pdf(tmp_path / "a.pdf")
    pdf = path.read_bytes()
    recs, _ = analysis.analyse_pdf(pdf)
    want = textindex.read_pdf(path)
    assert sorted(recs) == [p.page for p in want]
    for p in want:
        rec = analysis.unpack(analysis.pack(recs[p.page]))          # as stored
        assert rec["layout"] == redact.text_layout(pdf, p.page)                        # redact: select text, warm.layout
        assert analysis.text_of(rec, p.page) == p                                     # search and tracing (no OCR needed here)
        assert rec["fp"]["content"] == page_prints(path)[p.page - 1]
    assert same_redline(analysis.redline_of([analysis.unpack(analysis.pack(recs[n])) for n in sorted(recs)]), redline._words(pdf))
    again, _ = analysis.analyse_pdf(pdf)
    assert again == recs                                                               # the same every time


def test_blocks_come_in_reading_order_and_tables_are_flagged(tmp_path):
    recs, _ = analysis.analyse_pdf(odd_pdf(tmp_path / "a.pdf").read_bytes())
    two = recs[2]
    texts = [b["lines"][0]["text"] for b in two["blocks"]]
    assert texts[0] == "Executive Summary of the Business"
    assert texts[1].startswith("Left column line 1") and texts[2].startswith("Right column line 1")    # a column, then the next
    assert len(two["blocks"][1]["lines"]) == 10 and two["blocks"][1]["pitch"] == 14
    run = two["blocks"][0]["lines"][0]["runs"][0]
    assert run == 0                                                                    # the operator the box editor rewrites
    assert two["tables"]["flag"] is False and two["missing"] == []
    ruled = recs[3]["tables"]
    assert ruled["ruled"]["rows"] == 4 and ruled["ruled"]["cols"] == 4 and ruled["flag"] and recs[3]["missing"] == ["table_structure"]
    unruled = recs[4]["tables"]
    assert unruled["ruled"] is None and unruled["unruled"]["rows"] == 8 and unruled["flag"]
    assert recs[1]["rotation"] == 90 and recs[1]["size"] == [730.0, 580.0]
    assert recs[1]["regions"]["text_objects"] == 12 and recs[3]["regions"]["paths"] == 10


def test_reading_order_cuts_rows_then_columns():
    # heading across the top, two columns, a footer across the bottom (points, y up)
    boxes = [(300, 100, 550, 600), (50, 700, 550, 740), (50, 100, 280, 600), (50, 40, 550, 60)]
    assert analysis.reading_order(boxes) == [1, 2, 0, 3]


@pytest.mark.skipif(FONT is None, reason="no TrueType font on this machine")
def test_fonts_name_their_program_and_carry_the_matchers_inputs(tmp_path):
    pdf = embedded_pdf(tmp_path / "e.pdf").read_bytes()
    asked = []
    recs, fonts = analysis.analyse_pdf(pdf, need_font=lambda k: asked.append(k) or True)
    f = recs[1]["fonts"]
    assert len(f) == 1 and f[0]["embedded"] and f[0]["sizes"] == [14.0] and asked == [f[0]["key"]]
    fp = fonts[f[0]["key"]]
    assert set(fp["chars"]) <= set(analysis.FP_CHARS) and set("Quarterly") <= set(fp["chars"])
    shapes = analysis.shapes_of(fp)
    assert shapes.shape == (len(fp["chars"]), 16, 16) and 0 < shapes.max() <= 1 and len(fp["widths"]) == len(fp["chars"])
    assert set(np.unique(shapes * 16)) <= set(range(17))                               # the matcher's float grid, exactly
    # the same font program in another file is the same key, and nobody fingerprints it twice
    other = embedded_pdf(tmp_path / "f.pdf", "Another document, same font.").read_bytes()
    recs2, fonts2 = analysis.analyse_pdf(other, need_font=lambda k: k not in fonts)
    assert recs2[1]["fonts"][0]["key"] == f[0]["key"] and fonts2 == {}
    plain = analysis.analyse_pdf(make_pdf(tmp_path / "p.pdf", pages=1).read_bytes())
    assert plain[0][1]["fonts"][0]["embedded"] is False and plain[1] == {}             # Helvetica, not embedded: a name only


def test_ocr_part_is_what_the_products_ocr_gives(tmp_path):
    scan = scan_pdf(tmp_path / "s.pdf", pages=1, digital_after=1)
    source = ocr_double(scan, tmp_path)
    recs, _ = analysis.analyse_pdf(scan.read_bytes())
    assert recs[1]["ocr"] == {"state": "waiting"} and recs[2]["ocr"] is None
    assert analysis.text_of(recs[1], 1).ocr_missing is True
    recs, _ = analysis.analyse_pdf(scan.read_bytes(), ocr_source=source.read_bytes(), ocr_pages={1}, engine="double")
    assert recs[1]["ocr"]["layout"] == redact.text_layout(source.read_bytes(), 1, loose=True)
    want = textindex.read_version(scan, ocr_double, engine="double").pages[0]
    assert analysis.text_of(recs[1], 1) == want and want.source == "ocr"


def test_the_kind_has_its_own_small_pool():
    assert worker.registered_kinds()["analyse"].pool == "analysis"
    assert jobs.all_pools()["analysis"] == Pool(("analyse",), 0, 1, analysis_jobs.MEM_MB, scale=True)
    # Other *_jobs modules may add kinds to built-in pools (renditions_jobs puts rendition_copy in "marks"),
    # so check that each built-in pool keeps its own kinds and sizing, not that it is unchanged.
    for name, base in jobs.POOLS.items():
        got = jobs.all_pools()[name]
        assert set(base.kinds) <= set(got.kinds) and "analyse" not in got.kinds
        assert (got.workers, got.max, got.mem_mb) == (base.workers, base.max, base.mem_mb)


# =============================================================================== with the test database
def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


@pytest.fixture(scope="module")
def ctx(tmp_path_factory, services):
    if not (OWNER and APP and WORKER):
        pytest.skip("set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
    pytest.importorskip("trustmark")
    from fastapi.testclient import TestClient
    from dataroom.api import create_app
    from dataroom.config import Settings
    from dataroom.crypto import Master
    from dataroom.mailer import MemoryMailer
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
    org = "00000000-0000-4000-a000-000000000001"
    owner("insert into org (id, name, domain) values (%s, 'Surge Private Equity', 'surge.example')", (org,))
    owner("insert into account (email, name, org_id, is_staff) values ('jim@surge.example', 'Jim Bennett', %s, true)", (org,))
    tmp = tmp_path_factory.mktemp("analysis")
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False, convert_dir=str(services["spool"]))
    mailer = MemoryMailer()
    app = create_app(settings, mailer)
    yield SimpleNamespace(app=app, mailer=mailer, settings=settings, tmp=tmp, store=app.state.store, master=Master(settings.master_key),
                          client=lambda: TestClient(app, headers=HDR))
    app.state.db.close()


def sign_in(ctx, email):
    c = ctx.client()
    c.post("/api/auth/start", json={"email": email})
    code = re.search(r"\b(\d{6})\b", [m for m in ctx.mailer.sent if m[0] == email][-1][2]).group(1)
    assert c.post("/api/auth/verify", json={"email": email, "code": code}).status_code == 200
    return c


def upload(ctx, client, name, data):
    from uploads import settle
    r = client.post(f"/api/folders/{S['fin']}/files", files={"file": (name, data, "application/pdf")}).json()
    settle(ctx.app)
    assert client.get(f"/api/uploads/{r['upload_id']}").json()["stage"] == "ready"
    assert client.post(f"/api/files/{r['id']}/publish").status_code == 200
    return r["id"]


def analyse_all(ctx) -> int:
    n = 0
    while worker.run_once(WORKER, ctx.store, ctx.master, ctx.settings.mark_key, kinds=("analyse",)):
        n += 1
    return n


def as_person(ctx, email, fn):
    uid = owner("select id::text from account where email = %s", (email,))[0][0]
    with ctx.app.state.db.tx(uid) as c:
        return fn(c)


def plain(ctx, fid, v) -> bytes:
    from dataroom.crypto import decrypt_bytes
    k, w, a = owner("select storage_key, wrapped_key, aad from file_version where file_id = %s and version = %s", (fid, v))[0]
    return decrypt_bytes(ctx.store.get(k), ctx.master, bytes(w), a)


def blobs(ctx) -> set:
    root = Path(ctx.settings.store_dir) / "analysis"
    return {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()} if root.exists() else set()


def analyse_jobs(fid=None):
    return owner("""select status, priority, payload from job where kind = 'analyse' and (%s::uuid is null or file_id = %s::uuid)
                    order by id""", (fid, fid))


def test_setup_an_upload_queues_one_analysis_when_its_scan_passes(ctx):
    jim = S["jim"] = sign_in(ctx, "jim@surge.example")
    S["room"] = jim.post("/api/rooms", json={"name": "Project Cedar", "kind": "deal"}).json()["id"]
    S["fin"] = {x["name"]: x["id"] for x in jim.get(f"/api/rooms/{S['room']}").json()["folders"]}["Financials"]
    g = jim.post(f"/api/rooms/{S['room']}/groups", json={"name": "Lenders", "days": 30}).json()["id"]
    jim.put(f"/api/folders/{S['fin']}/perms/{g}", json={"level": "view"})
    jim.post(f"/api/groups/{g}/members", json={"email": "jane@northgate.example"})
    jane = S["jane"] = sign_in(ctx, "jane@northgate.example")
    for inv in jane.get("/api/me").json()["invitations"]:
        jane.post(f"/api/groups/{inv['group_id']}/accept-terms")
    S["cim_bytes"] = odd_pdf(ctx.tmp / "cim.pdf").read_bytes()
    S["cim"] = upload(ctx, jim, "CIM.pdf", S["cim_bytes"])
    assert analyse_jobs(S["cim"]) == [("queued", 100, {"version": 1})]


def test_the_real_supervisor_starts_with_the_kind_and_its_worker_takes_the_job(ctx):
    """`python -m dataroom.jobs` is what the worker unit runs. With analysis_jobs.py present it must start, list the
    analysis pool, spawn its worker for the queued job, and stay up (package X's kind crash-looped it on 16 Nov)."""
    import signal
    import subprocess
    import time
    env = dict(os.environ, VDR_WORKER_DSN=WORKER, VDR_STORE_DIR=ctx.settings.store_dir, VDR_MASTER_KEY=ctx.settings.master_key.hex(),
               VDR_MARK_KEY=ctx.settings.mark_key.hex(), VDR_RAM_BUDGET="1024", VDR_MAIL_LOG=str(ctx.tmp / "mail.log"))
    log = ctx.tmp / "supervisor.log"
    with log.open("w") as out:
        p = subprocess.Popen([sys.executable, "-m", "dataroom.jobs", "analysis"], cwd=str(Path(__file__).parents[1]),
                             env=env, stdout=out, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline and analyse_jobs(S["cim"])[0][0] != "done":
            assert p.poll() is None, log.read_text()                                  # still up
            time.sleep(0.5)
        assert analyse_jobs(S["cim"]) == [("done", 100, {"version": 1})], log.read_text()
        assert "analysis 0..1 x %d MB" % analysis_jobs.MEM_MB in log.read_text()
        assert p.poll() is None, log.read_text()
    finally:
        p.send_signal(signal.SIGTERM)                                                 # by its own pid
        try:
            p.wait(30)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
    assert owner("select status, pages from analysis") == [("ready", 4)]


def test_one_analysis_per_original_read_by_staff_never_by_outside_people(ctx):
    fid = S["cim"]
    assert owner("select count(*), sum(pages), sum(pages_made) from analysis") == [(1, 4, 4)]
    assert owner("select count(*) from analysis_record") == [(4,)]
    pdf = plain(ctx, fid, 1)
    found = as_person(ctx, "jim@surge.example", lambda c: analysis.lookup(c, fid, 1))
    assert found is not None and found.analyser == analysis.ANALYSER and sorted(found.pages) == [1, 2, 3, 4]
    for n in range(1, 5):
        assert analysis.layout(ctx.store, ctx.master, found, n) == redact.text_layout(pdf, n)
    chunks = {r[0]: r[1:] for r in owner("select page, body, words, boxes from doc_chunk where file_id = %s and version = 1", (fid,))}
    if chunks:                                                       # read for search by the index job, if it has run
        for n, (body, words, boxes) in chunks.items():
            p = analysis.page_text(ctx.store, ctx.master, found, n)
            assert (p.body, p.words, [round(b, 5) for b in p.boxes]) == (body, words, [round(float(b), 5) for b in boxes])
    assert same_redline(analysis.redline_doc(ctx.store, ctx.master, found), redline._words(pdf))
    assert as_person(ctx, "jane@northgate.example", lambda c: analysis.lookup(c, fid, 1)) is None
    assert as_person(ctx, "jane@northgate.example", lambda c: analysis.request(c, fid, 1)) == "not allowed"
    assert b"Clause" not in b"".join((Path(ctx.settings.store_dir) / "analysis" / k).read_bytes() for k in blobs(ctx))   # encrypted


def test_a_second_request_does_no_work(ctx):
    fid = S["cim"]
    before = (blobs(ctx), owner("select id, pages_made, done_at from analysis order by id"), owner("select storage_key from analysis_record order by 1"))
    assert as_person(ctx, "jim@surge.example", lambda c: analysis.request(c, fid, 1)) == "ready"
    assert analyse_jobs(fid) == [("done", 100, {"version": 1})]                    # nothing queued
    with psycopg.connect(WORKER, autocommit=True) as c:                             # and a job that runs anyway makes nothing
        c.execute("set search_path = vdr, public")
        done = analysis.analyse_version(c, ctx.store, ctx.master, fid, 1)
    assert (done.status, done.made, done.bytes) == ("ready", 0, 0)
    # the same bytes as another file: its analysis or every record is shared, nothing is made
    S["copy"] = upload(ctx, S["jim"], "CIM copy.pdf", S["cim_bytes"])
    assert analyse_all(ctx) == 1
    assert owner("select storage_key from analysis_record order by 1") == before[2] and blobs(ctx) == before[0]
    ids = [r[0] for r in before[1]]
    assert owner("select coalesce(sum(pages_made), 0) from analysis where id <> all(%s)", (ids,)) == [(0,)]
    assert owner("select id, pages_made, done_at from analysis where id = any(%s) order by id", (ids,)) == before[1]


def test_a_redacted_version_makes_a_record_only_for_the_page_it_changed(ctx):
    fid, jim = S["cim"], S["jim"]
    r = jim.post(f"/api/files/{fid}/redact", json={"boxes": [{"page": 2, "x": 0.1, "y": 0.2, "w": 0.5, "h": 0.06}], "version": 1})
    assert r.status_code == 200, r.text
    owner("update file_gate set scan = 'clean' where file_id = %s and version = 2", (fid,))   # as other tests do: no rescan here
    assert analyse_jobs(fid)[-1] == ("queued", 100, {"version": 2})
    records = owner("select count(*) from analysis_record")[0][0]
    assert analyse_all(ctx) == 1
    assert owner("select pages, pages_made from analysis a join analysis_version v on v.analysis_id = a.id where v.file_id = %s and v.version = 2",
                 (fid,)) == [(4, 1)]
    assert owner("select count(*) from analysis_record")[0][0] == records + 1
    v1 = as_person(ctx, "jim@surge.example", lambda c: analysis.lookup(c, fid, 1))
    v2 = as_person(ctx, "jim@surge.example", lambda c: analysis.lookup(c, fid, 2))
    assert [v1.pages[n][0] == v2.pages[n][0] for n in (1, 2, 3, 4)] == [True, False, True, True]
    assert analysis.layout(ctx.store, ctx.master, v2, 2) == redact.text_layout(plain(ctx, fid, 2), 2)
    assert analysis.record(ctx.store, ctx.master, v2, 2)["ocr"] == {"state": "waiting"}   # a redacted page is a picture


def test_ocr_that_arrives_later_fills_only_the_waiting_pages(ctx):
    from dataroom.crypto import decrypt_bytes
    sid = S["scan"] = upload(ctx, S["jim"], "Scan.pdf", scan_pdf(ctx.tmp / "scan.pdf", pages=2, digital_after=1).read_bytes())
    assert analyse_all(ctx) == 1
    found = as_person(ctx, "jim@surge.example", lambda c: analysis.lookup(c, sid, 1))
    assert {n: v[3] for n, v in found.pages.items()} == {1: "waiting", 2: "waiting", 3: "none"}
    assert found.pages[1][0] == found.pages[2][0]                                       # two identical picture pages: one record
    assert analysis.layout(ctx.store, ctx.master, found, 1, loose=True) is None
    assert analysis.page_text(ctx.store, ctx.master, found, 1).ocr_missing
    # the product's OCR runs (the upload was read for search without OCR, VDR_OCR=0 in tests; the operator's
    # `backfill --retry-ocr` reads it again, now with the double), and 046 queues the analysis again
    worker.backfill(WORKER, retry_ocr=True)
    while worker.run_text_once(WORKER, ctx.store, ctx.master, ocr_double, "double"):
        pass
    assert analyse_jobs(sid)[-1] == ("queued", 100, {"version": 1}), (
        owner("select status, ocr_pages, ocr_missing, error from file_text where file_id = %s", (sid,)),
        owner("select kind, status, payload, error from job where file_id = %s order by id", (sid,)))
    kept = found.pages[3][0]
    with psycopg.connect(WORKER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        done = analysis.analyse_version(c, ctx.store, ctx.master, sid, 1)
    assert (done.made, done.ocr_filled) == (0, 1)                                     # the one record both pages share
    analyse_all(ctx)                                                                  # the queued one now does nothing
    found = as_person(ctx, "jim@surge.example", lambda c: analysis.lookup(c, sid, 1))
    assert {n: v[3] for n, v in found.pages.items()} == {1: "done", 2: "done", 3: "none"} and found.pages[3][0] == kept
    k, w, a = owner("select ocr_storage_key, ocr_wrapped_key, ocr_aad from file_text where file_id = %s and version = 1", (sid,))[0]
    source = decrypt_bytes(ctx.store.get(k), ctx.master, bytes(w), a)
    rows = {r[0]: r[1:] for r in owner("select page, body, words, source from doc_chunk where file_id = %s and version = 1", (sid,))}
    for n in (1, 2):
        assert analysis.layout(ctx.store, ctx.master, found, n, loose=True) == redact.text_layout(source, n, loose=True)
        p = analysis.page_text(ctx.store, ctx.master, found, n)
        assert (p.body, p.words, p.source) == rows[n] and not p.ocr_missing
    assert not [b for b in blobs(ctx) if not owner("select 1 from analysis_record where storage_key = 'analysis/' || %s "
                                                   "union all select 1 from analysis_font where storage_key = 'analysis/' || %s", (b, b))]


def test_a_new_analyser_reruns_as_a_backfill_and_keeps_old_results_until_the_new_ones_exist(ctx, monkeypatch):
    fid, sid = S["cim"], S["scan"]
    owner("delete from job where kind = 'analyse' and status = 'queued'")
    old = {(f, v): as_person(ctx, "jim@surge.example", lambda c, f=f, v=v: analysis.lookup(c, f, v))
           for f, v in ((fid, 1), (fid, 2), (sid, 1))}
    old_blobs = blobs(ctx)
    pinned = old[(sid, 1)].analysis_id
    owner("insert into analysis_pin (analysis_id, holder) values (%s, 'rendition:test')", (pinned,))
    monkeypatch.setattr(analysis, "ANALYSER", analysis.ANALYSER + 1)
    queued = analysis.backfill(WORKER)
    assert queued == owner("select count(*) from file_version")[0][0] == 4                  # cim 1 and 2, its copy, the scan
    assert {r[1] for r in analyse_jobs() if r[0] == "queued"} == {jobs.BACKFILL}
    assert analysis.backfill(WORKER) == 0                                                    # twice is fine
    for (f, v), was in old.items():                                                         # until it runs, the old results are read
        now = as_person(ctx, "jim@surge.example", lambda c: analysis.lookup(c, f, v))
        assert now == was and now.analyser == analysis.ANALYSER - 1
    assert analyse_all(ctx) == 4
    for (f, v), was in old.items():
        now = as_person(ctx, "jim@surge.example", lambda c: analysis.lookup(c, f, v))
        assert now.analyser == analysis.ANALYSER and now.analysis_id != was.analysis_id
        assert analysis.layout(ctx.store, ctx.master, now, 1) == analysis.layout(ctx.store, ctx.master, was, 1)
    assert old_blobs <= blobs(ctx)                                                           # old results kept ...
    old_count = owner("select count(*) from analysis where analyser = %s", (analysis.ANALYSER - 1,))[0][0]
    with psycopg.connect(WORKER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        gone = analysis.prune(c, ctx.store)
    assert gone["analyses"] == old_count - 1                                                # ... until prune, except the pinned one
    assert owner("select id from analysis where analyser = %s", (analysis.ANALYSER - 1,)) == [(pinned,)]
    left = blobs(ctx)
    assert all(b.startswith(f"v{analysis.ANALYSER - 1}/") for b in old_blobs - left)
    pinned_keys = {v[0].removeprefix("analysis/") for v in old[(sid, 1)].pages.values()}
    assert pinned_keys <= left and len(old_blobs - left) > 0
    with psycopg.connect(WORKER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        assert analysis.prune(c, ctx.store) == {"analyses": 0, "records": 0, "fonts": 0}
