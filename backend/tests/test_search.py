"""Search inside documents, OCR'd scans, and who can find what.

The same people as the other API tests: Surge staff, lenders at two firms, a co-investor, and a
lender in another room. Pages are read by the worker with the OCR double from test_textindex, so no
Tesseract is needed. The access tests check the answers (hits, snippets, counts) and the query plan:
the plan must read page rows only of files the person can see, so a file they cannot see cannot
change how long a search takes.
"""
import json
import os
import re
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from psycopg.rows import dict_row

pytest.importorskip("trustmark")
from fastapi.testclient import TestClient  # noqa: E402

import threading  # noqa: E402

from dataroom import convert, search as text_search, textindex, worker  # noqa: E402
from dataroom.api import create_app  # noqa: E402
from dataroom.config import Settings  # noqa: E402
from dataroom.crypto import Master  # noqa: E402
from dataroom.mailer import MemoryMailer  # noqa: E402
from test_pipeline import make_pdf  # noqa: E402
from test_textindex import ocr_double, scan_pdf  # noqa: E402
from uploads import settle  # noqa: E402

import pikepdf  # noqa: E402

OWNER, APP, WORKER = (os.environ.get(k) for k in ("VDR_OWNER_DSN", "VDR_APP_DSN", "VDR_WORKER_DSN"))
pytestmark = pytest.mark.skipif(not (OWNER and APP and WORKER), reason="set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
HDR = {"x-requested-with": "dataroom"}
S: dict = {}


def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


def as_worker(sql, args=()):
    with psycopg.connect(WORKER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


@pytest.fixture(scope="module")
def ctx(tmp_path_factory):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
    owner("insert into org (id, name, domain) values ('00000000-0000-4000-a000-000000000001', 'Surge Private Equity', 'surge.example')")
    owner("insert into account (email, name, org_id, is_staff) values ('jim@surge.example', 'Jim Bennett', '00000000-0000-4000-a000-000000000001', true)")
    owner("""insert into account (email, name, org_id, is_staff, role) values
             ('rita@surge.example', 'Rita Read', '00000000-0000-4000-a000-000000000001', true, 'read_only')""")
    tmp = tmp_path_factory.mktemp("search")
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False)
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


GATE = ("scan", "check", "convert")       # the upload stages; reading for search comes after, in read_all


def read_all(ctx, ocr=ocr_double):
    """Run the index and ocr jobs until none is queued, with this OCR."""
    while worker.run_text_once(WORKER, ctx.app.state.store, Master(ctx.settings.master_key), ocr, "double"):
        pass


def text_pdf(path: Path, lines: list[str], pages: int = 1) -> Path:
    """A digital PDF with these lines on every page (page n's first line says which page it is)."""
    pdf = pikepdf.Pdf.new()
    font = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica))
    for n in range(pages):
        body = [f"Section {n + 1} of the document"] + lines
        ops = "".join(f"1 0 0 1 72 {700 - 24 * k} Tm ({t}) Tj " for k, t in enumerate(body))
        pdf.pages.append(pikepdf.Page(pikepdf.Dictionary(Type=pikepdf.Name.Page, MediaBox=[0, 0, 612, 792],
                                                         Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font)),
                                                         Contents=pdf.make_stream(f"BT /F1 12 Tf {ops}ET".encode()))))
    pdf.save(path)
    return path


def upload(client, folder, path, publish=True):
    """Upload through the gate (scan, check) to Ready; the version's index job is then queued."""
    r = client.post(f"/api/folders/{folder}/files", files={"file": (path.name, path.read_bytes(), "application/pdf")}).json()
    settle(client.app, GATE)
    assert client.get(f"/api/uploads/{r['upload_id']}").json()["stage"] == "ready"
    if publish:
        assert client.post(f"/api/files/{r['id']}/publish").status_code == 200
    return r["id"]


def hits(client, q, room=None):
    r = client.get("/api/search", params={"q": q, **({"room_id": room} if room else {})})
    assert r.status_code == 200
    return r.json()


def pages_of(res):
    return {(p["name"], p["page"]) for r in res["rooms"] for p in r["pages"]}


# ------------------------------------------------------------------ setup
def test_setup(ctx):
    jim = S["jim"] = sign_in(ctx, "jim@surge.example")
    S["room"] = jim.post("/api/rooms", json={"name": "Project Cedar", "kind": "deal"}).json()["id"]
    S["other"] = jim.post("/api/rooms", json={"name": "Project Harbor", "kind": "deal"}).json()["id"]
    f = {x["name"]: x["id"] for x in jim.get(f"/api/rooms/{S['room']}").json()["folders"]}
    S["fin"], S["legal"] = f["Financials"], f["Legal"]
    S["private"] = jim.post(f"/api/rooms/{S['room']}/folders", json={"name": "Private", "parent_id": S["fin"]}).json()["id"]
    S["harbor_fin"] = {x["name"]: x["id"] for x in jim.get(f"/api/rooms/{S['other']}").json()["folders"]}["Financials"]
    for g in ("Lenders", "Co-investors"):
        S[g] = jim.post(f"/api/rooms/{S['room']}/groups", json={"name": g, "days": 30}).json()["id"]
    S["Harbor"] = jim.post(f"/api/rooms/{S['other']}/groups", json={"name": "Harbor lenders", "days": 30}).json()["id"]
    jim.put(f"/api/folders/{S['fin']}/perms/{S['Lenders']}", json={"level": "view"})
    jim.put(f"/api/folders/{S['private']}/perms/{S['Lenders']}", json={"level": "none"})      # No access on a folder inside Financials
    jim.put(f"/api/folders/{S['harbor_fin']}/perms/{S['Harbor']}", json={"level": "view"})
    for email, g in (("jane@northgate.example", "Lenders"), ("priya@harborridge.example", "Lenders"),
                     ("daniel@tessellate.example", "Co-investors"), ("owen@elsewhere.example", "Harbor")):
        jim.post(f"/api/groups/{S[g]}/members", json={"email": email})
        k = email.split("@")[0]
        S[k] = sign_in(ctx, email)
        for inv in S[k].get("/api/me").json()["invitations"]:
            S[k].post(f"/api/groups/{inv['group_id']}/accept-terms")
        S[k + "_id"] = str(owner("select id from account where email = %s", (email,))[0][0])

    t = ctx.tmp
    # Every file holds the made-up word "quokka", so a hit can only come through access, never through wording.
    S["model"] = upload(jim, S["fin"], text_pdf(t / "Model notes.pdf", ["The quokka model shows EBITDA of 4,250,000 for FY2024."], pages=3))
    S["minutes"] = upload(jim, S["legal"], text_pdf(t / "Board minutes.pdf", ["The board discussed the quokka matter in private."]))
    S["salaries"] = upload(jim, S["private"], text_pdf(t / "Salaries.pdf", ["Quokka bonus pool, not for lenders."]))
    S["hidden"] = upload(jim, S["fin"], text_pdf(t / "Side letter.pdf", ["Quokka side letter terms."]))
    S["draft"] = upload(jim, S["fin"], text_pdf(t / "Draft model.pdf", ["Quokka draft, not published."]), publish=False)
    S["daniel_only"] = upload(jim, S["legal"], text_pdf(t / "Term sheet.pdf", ["Quokka term sheet for the co-investor."]))
    S["ended"] = upload(jim, S["legal"], text_pdf(t / "Old offer.pdf", ["Quokka offer that has lapsed."]))
    S["harbor"] = upload(jim, S["harbor_fin"], text_pdf(t / "Harbor model.pdf", ["Quokka numbers for another deal."]))
    S["lease"] = upload(jim, S["fin"], scan_pdf(t / "Signed lease.pdf", pages=1, digital_after=1))
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    jim.put(f"/api/files/{S['hidden']}/share/people/{S['jane_id']}", json={"hidden": True})            # hidden from Jane alone
    jim.put(f"/api/files/{S['daniel_only']}/share/people/{S['daniel_id']}", json={"level": "view"})    # shared by person entry only
    jim.put(f"/api/files/{S['ended']}/share/people/{S['daniel_id']}", json={"level": "view", "ends_at": past})   # an ended entry
    assert {f["name"] for f in S["jane"].get(f"/api/rooms/{S['room']}").json()["files"]} == {"Model notes.pdf", "Signed lease.pdf"}


# ------------------------------------------------------------------ reading pages
def test_every_new_version_is_queued_and_read(ctx):
    queued = as_worker("select count(*) from job where kind = 'index' and status = 'queued'")[0][0]
    assert queued == 9
    read_all(ctx)
    rows = as_worker("select f.name, t.status, t.pages, t.ocr_pages, t.ocr_missing, t.ocr_storage_key is not null from file_text t join file f on f.id = t.file_id order by f.name")
    by = {r[0]: r[1:] for r in rows}
    assert by["Model notes.pdf"] == ("ready", 3, [], [], False)
    assert by["Signed lease.pdf"] == ("ready", 2, [1], [], True)        # page 1 is a scan and was OCR'd; page 2 has its own text
    src = dict(as_worker("""select page, source from doc_chunk where file_id = %s order by page""", (S["lease"],)))
    assert src == {1: "ocr", 2: "file"}
    # the version itself is unchanged: what readers see is drawn from the upload as it was
    v = as_worker("select storage_key from file_version where file_id = %s and version = 1", (S["lease"],))[0][0]
    t = as_worker("select ocr_storage_key from file_text where file_id = %s", (S["lease"],))[0][0]
    assert v != t and ctx.app.state.store.exists(v) and ctx.app.state.store.exists(t)
    words, boxes, aspect = as_worker("select words, boxes, aspect from doc_chunk where file_id = %s and page = 1", (S["model"],))[0]
    assert "quokka" in words and len(boxes) == 4 * len(words) and abs(aspect - 792 / 612) < 1e-3
    assert all(0 <= b <= 1 for b in boxes)


def test_staff_find_pages_with_page_number_and_snippet(ctx):
    res = hits(S["jim"], "ebitda", S["room"])
    ps = [p for r in res["rooms"] for p in r["pages"]]
    assert {(p["name"], p["page"]) for p in ps} == {("Model notes.pdf", n) for n in (1, 2, 3)}
    p = ps[0]
    marked = [t for t, m in p["snippet"] if m]
    assert marked and all(t.lower().startswith("ebitda") for t in marked)
    assert "\x02" not in json.dumps(res) and "\x03" not in json.dumps(res)
    # three pages of one file are listed, the rest counted
    res = hits(S["jim"], "quokka", S["room"])
    model = [p for r in res["rooms"] for p in r["pages"] if p["name"] == "Model notes.pdf"]
    assert len(model) == 3 and model[0]["more"] == 0
    # numbers inside the text (a substring, not a whole word) and stemmed words
    assert ("Model notes.pdf", 1) in pages_of(hits(S["jim"], "4,250", S["room"]))
    assert ("Model notes.pdf", 1) in pages_of(hits(S["jim"], "showing", S["room"]))    # "shows", by its stem
    # a scan is found by its OCR text
    res = hits(S["jim"], "Meridian")
    assert pages_of(res) == {("Signed lease.pdf", 1)}
    assert [p for r in res["rooms"] for p in r["pages"]][0]["ocr"] is True
    # an OCR misread is still found as a close match
    res = hits(S["jim"], "Merdian")
    assert res["close"] and ("Signed lease.pdf", 1) in pages_of(res)
    # staff see unpublished files too, in every room they work in
    assert {"Draft model.pdf", "Harbor model.pdf", "Board minutes.pdf"} <= {n for n, _ in pages_of(hits(S["jim"], "quokka"))}


VISIBLE = {
    "jane": {"Model notes.pdf"},                                         # Financials only; not Private, not the file hidden from her
    "priya": {"Model notes.pdf", "Side letter.pdf"},                     # same firm group, but the file is hidden from Jane only
    "daniel": {"Term sheet.pdf"},                                        # shared with him by person entry; the other entry has ended
    "owen": {"Harbor model.pdf"},                                        # another room
}
# words that appear in one file only
ONLY_IN = {"Model notes.pdf": "quokka model", "Board minutes.pdf": "board discussed", "Salaries.pdf": "bonus pool",
           "Side letter.pdf": "side letter terms", "Draft model.pdf": "not published", "Term sheet.pdf": "term sheet for",
           "Old offer.pdf": "has lapsed", "Harbor model.pdf": "another deal"}


@pytest.mark.parametrize("who", sorted(VISIBLE))
def test_outside_people_find_only_pages_of_files_they_can_open(ctx, who):
    client = S[who]
    listed = {f["name"] for r in client.get("/api/rooms").json() for f in client.get(f"/api/rooms/{r['id']}").json()["files"]}
    res = hits(client, "quokka")
    found = {n for n, _ in pages_of(res)}
    assert found == VISIBLE[who] and found <= listed
    body = json.dumps(res).lower()
    for name, words in ONLY_IN.items():
        if name not in VISIBLE[who]:
            assert name.lower() not in body and words not in body
    if who != "owen":
        assert pages_of(hits(client, "quokka", S["other"])) == set()      # a room they are not in: nothing, not an error
    # counts are of their own pages only
    model = [p for r in res["rooms"] for p in r["pages"] if p["name"] == "Model notes.pdf"]
    if model:
        assert len(model) == 3 and all(p["more"] == 0 for p in model)


def test_unpublishing_pausing_and_ending_access_stop_hits_at_once(ctx):
    jim, jane = S["jim"], S["jane"]
    jim.post(f"/api/files/{S['model']}/unpublish")
    assert pages_of(hits(jane, "quokka")) == set()
    jim.post(f"/api/files/{S['model']}/publish")
    assert {n for n, _ in pages_of(hits(jane, "quokka"))} == {"Model notes.pdf"}
    jim.patch(f"/api/files/{S['model']}/share", json={"access_ends_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()})
    assert pages_of(hits(jane, "quokka")) == set()
    jim.patch(f"/api/files/{S['model']}/share", json={"access_ends_at": None})
    mid = [p for p in jim.get(f"/api/rooms/{S['room']}/people").json() if p["email"] == "jane@northgate.example"][0]["id"]
    jim.patch(f"/api/memberships/{mid}", json={"status": "paused"})
    assert pages_of(hits(jane, "quokka")) == set()
    jim.patch(f"/api/memberships/{mid}", json={"status": "active"})
    assert {n for n, _ in pages_of(hits(jane, "quokka"))} == {"Model notes.pdf"}


def explain(email, q, room=None):
    """Run the search as this person (exactly as the API does) and say how its plan reads page rows:
    the plan's steps on doc_chunk, and how many page rows the statement fetched in all (this
    transaction's own counters, so nobody else's work is counted)."""
    acc = str(owner("select id from account where email = %s", (email,))[0][0])
    args = {"q": q, "like": text_search.like(q), "room": room, "opts": text_search.HEADLINE,
            "per_file": text_search.PER_FILE, "limit": text_search.LIMIT, "close": text_search.CLOSE}
    stat = "select coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0) as n from pg_stat_xact_user_tables where relname = 'doc_chunk'"
    with psycopg.connect(APP, row_factory=dict_row) as c:
        c.execute("set search_path = vdr, public")
        c.execute("select set_config('vdr.account_id', %s, true)", (acc,))
        for setting in text_search.PLAN:
            c.execute(setting)
        sql = text_search.exact(q)
        plan = c.execute("explain (format json) " + sql, args).fetchone()["QUERY PLAN"][0]["Plan"]
        n0 = c.execute(stat).fetchone()["n"]
        rows = c.execute(sql, args).fetchall()
        read = c.execute(stat).fetchone()["n"] - n0
    nodes = []

    def walk(n):
        nodes.append(n)
        for k in n.get("Plans", []):
            walk(k)
    walk(plan)
    return [n["Node Type"] for n in nodes if n.get("Relation Name") == "doc_chunk"], read, [(r["name"], r["page"]) for r in rows]


def test_the_plan_reads_only_pages_of_files_the_person_can_see(ctx):
    steps, read, before = explain("jane@northgate.example", "quokka")
    assert steps and all(t in ("Index Scan", "Index Only Scan") for t in steps)
    assert read == 3 + 2                                       # the pages of Model notes (3) and Signed lease (2): no others
    # a large file she cannot see, full of the word, changes nothing she can measure
    upload(S["jim"], S["legal"], text_pdf(ctx.tmp / "Big hidden.pdf", ["quokka " * 40], pages=60))
    read_all(ctx)
    steps2, read2, after = explain("jane@northgate.example", "quokka")
    assert read2 == read and after == before and steps2 == steps
    assert {n for n, _ in pages_of(hits(S["jane"], "quokka"))} == {"Model notes.pdf"}
    # staff whose rooms include it read its pages, so the counter does see them
    assert explain("jim@surge.example", "quokka")[1] > 60


def test_viewer_marks_the_terms_on_the_page(ctx):
    jane = S["jane"]
    sid = jane.post(f"/api/files/{S['model']}/open").json()["session_id"]
    r = jane.get(f"/api/sessions/{sid}/find", params={"q": "quokka ebitda"}).json()
    assert r["terms"] == ["quokka", "ebitda"] and set(r["pages"]) == {"1", "2", "3"} and r["total"] == 6
    x, y, w, h = r["pages"]["1"][0]
    assert 0.1 < x < 0.5 and 0.1 < y < 0.2 and 0 < w < 0.2 and 0 < h < 0.05
    # on a scan, the OCR text marks the word
    sid2 = jane.post(f"/api/files/{S['lease']}/open").json()["session_id"]
    r = jane.get(f"/api/sessions/{sid2}/find", params={"q": "meridian"}).json()
    assert set(r["pages"]) == {"1"}
    # someone else's visit, or a file she cannot open, gives nothing
    assert S["priya"].get(f"/api/sessions/{sid}/find", params={"q": "quokka"}).status_code == 404
    assert jane.post(f"/api/files/{S['minutes']}/open").status_code in (403, 404)


def test_redaction_find_works_on_scans_and_the_redacted_word_is_gone_from_search(ctx):
    jim = S["jim"]
    r = jim.post(f"/api/files/{S['lease']}/redact/find", json={"text": "Meridian"}).json()
    assert r["pages"] == [1] and r["text"]["ocr_pages"] == [1]
    [b] = r["boxes"]
    assert b["x"] == pytest.approx((60 + 75 * 5) / 612, abs=0.01)
    layout = jim.get(f"/api/files/{S['lease']}/redact/text/1").json()          # select-to-redact works on the scan too
    assert "Meridian" in layout["text"]
    v = jim.post(f"/api/files/{S['lease']}/redact", json={"boxes": [b]}).json()
    assert v["version"] == 2
    assert as_worker("select count(*) from doc_chunk where file_id = %s and version = 1", (S["lease"],))[0][0] == 2   # until read again
    assert pages_of(hits(jim, "Meridian")) == set()                          # the old version's pages are never searched
    read_all(ctx)
    assert as_worker("select distinct version from doc_chunk where file_id = %s", (S["lease"],)) == [(2,)]
    assert pages_of(hits(jim, "Meridian")) == set() and pages_of(hits(S["jane"], "Meridian")) == set()
    assert ("Signed lease.pdf", 1) in pages_of(hits(jim, "escrow"))           # the rest of the redrawn page was read again


def test_a_new_version_replaces_the_old_text(ctx):
    jim = S["jim"]
    r = jim.post(f"/api/files/{S['model']}/versions", files={"file": ("Model notes.pdf", text_pdf(ctx.tmp / "m2.pdf", ["Wombat revised model."]).read_bytes(), "application/pdf")})
    assert r.status_code == 200
    assert pages_of(hits(S["jane"], "wombat")) == set()                     # nothing is read before the gate has passed it
    settle(ctx.app, GATE)
    read_all(ctx)
    assert pages_of(hits(S["jane"], "wombat")) == {("Model notes.pdf", 1)}
    assert "Model notes.pdf" not in {n for n, _ in pages_of(hits(S["jane"], "ebitda"))}


def test_backfill_reads_files_that_were_never_read(ctx):
    as_worker("delete from doc_chunk where file_id = %s", (S["minutes"],))
    as_worker("delete from file_text where file_id = %s", (S["minutes"],))
    assert "Board minutes.pdf" not in {n for n, _ in pages_of(hits(S["jim"], "quokka"))}
    assert worker.backfill(WORKER) == 1
    assert worker.backfill(WORKER) == 0                       # already queued: not twice
    read_all(ctx)
    assert "Board minutes.pdf" in {n for n, _ in pages_of(hits(S["jim"], "quokka"))}
    # pages that waited for OCR are queued again only when asked
    as_worker("update file_text set status = 'partial', ocr_missing = '{1}' where file_id = %s", (S["lease"],))
    assert worker.backfill(WORKER) == 0 and worker.backfill(WORKER, retry_ocr=True) == 1
    read_all(ctx)


def test_without_ocr_digital_pages_are_searchable_and_scans_wait(ctx):
    sid = upload(S["jim"], S["fin"], scan_pdf(ctx.tmp / "Unread scan.pdf", pages=1, digital_after=1))
    read_all(ctx, ocr=None)
    assert as_worker("select status, ocr_missing from file_text where file_id = %s", (sid,)) == [("partial", [1])]
    assert ("Unread scan.pdf", 2) in pages_of(hits(S["jim"], '"test document"'))
    assert worker.backfill(WORKER, retry_ocr=True) == 1
    read_all(ctx)
    assert as_worker("select status, ocr_pages from file_text where file_id = %s", (sid,)) == [("ready", [1])]


def test_nothing_is_read_before_the_virus_scan_passes_it(ctx, services):
    """020: with the scanner down a file goes on to Ready as "Not scanned yet". Its bytes are not read
    for search (no index job, no OCR) until a rescan passes them; then it is read and found."""
    jim, jane = S["jim"], S["jane"]
    services["clamd"].stop()
    try:
        fid = upload(jim, S["fin"], text_pdf(ctx.tmp / "Unscanned.pdf", ["Numbat schedule of leases."]))
    finally:
        services["clamd"].start()
    assert as_worker("select status from file_text where file_id = %s", (fid,)) == [("waiting",)]
    worker.backfill(WORKER)                                                    # the backfill skips it too
    assert as_worker("select count(*) from job where kind in ('index', 'ocr') and file_id = %s", (fid,)) == [(0,)]
    read_all(ctx)
    assert "Unscanned.pdf" not in {n for n, _ in pages_of(hits(jim, "numbat"))}   # (a close spelling may match elsewhere)
    worker.chores(worker.Context(WORKER, ctx.app.state.store, Master(ctx.settings.master_key), b"", clamd=os.environ["VDR_CLAMD_SOCKET"]))
    settle(ctx.app, ("scan",))                                                 # the rescan passes it
    assert as_worker("select status from file_text where file_id = %s", (fid,)) == [("queued",)]
    read_all(ctx)
    assert pages_of(hits(jane, "numbat")) == {("Unscanned.pdf", 1)}
    # pages already read stay out of reach of outside people while a version is held for its scan
    owner("update file_gate set scan = 'not_scanned' where file_id = %s", (fid,))
    assert "Unscanned.pdf" not in {n for n, _ in pages_of(hits(jane, "numbat"))}
    assert pages_of(hits(jim, "numbat")) == {("Unscanned.pdf", 1)}
    owner("update file_gate set scan = 'clean' where file_id = %s", (fid,))
    read_all(ctx)
    assert pages_of(hits(jane, "numbat")) == {("Unscanned.pdf", 1)}


def test_a_share_link_finds_the_pages_of_its_file_and_stops_with_it(ctx):
    """019: a link gives one person one file through a person entry; search follows it, and its end."""
    jim = S["jim"]
    made = jim.post("/api/links", json={"file_id": S["minutes"]}).json()
    token = made["url"].split("#/l/")[1]
    owner("delete from link_attempt")
    lucy = ctx.client()
    assert lucy.post(f"/api/l/{token}/start", json={"email": "lucy@kestrel.example"}).status_code == 200
    code = re.search(r"\b(\d{6})\b", [m for m in ctx.mailer.sent if m[0] == "lucy@kestrel.example"][-1][2]).group(1)
    assert lucy.post(f"/api/l/{token}/verify", json={"email": "lucy@kestrel.example", "code": code}).status_code == 200
    for inv in lucy.get("/api/me").json()["invitations"]:
        lucy.post(f"/api/groups/{inv['group_id']}/accept-terms")
    assert {n for n, _ in pages_of(hits(lucy, "quokka"))} == {"Board minutes.pdf"}
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    assert jim.patch(f"/api/links/{made['id']}", json={"ends_at": past}).status_code == 200
    assert pages_of(hits(lucy, "quokka")) == set()


def test_find_pages_names_the_page_a_leak_shows(ctx):
    room = S["room"]
    # a leak of the term sheet's page: its words where they sit, at 1300 px per page width, offset
    words, boxes, aspect = as_worker("select words, boxes, aspect from doc_chunk where file_id = %s and page = 1", (S["daniel_only"],))[0]
    s, ox, oy = 1300.0, -50.0, -100.0
    leak = [(w, (boxes[4 * k] * s) + ox, (boxes[4 * k + 1] * aspect * s) + oy, boxes[4 * k + 2] * s, boxes[4 * k + 3] * aspect * s)
            for k, w in enumerate(words)]
    with psycopg.connect(APP, row_factory=dict_row) as c:
        c.execute("set search_path = vdr, public")
        c.execute("select set_config('vdr.account_id', %s, false)", (str(owner("select id from account where email = 'jim@surge.example'")[0][0]),))
        got = textindex.find_pages(c, leak, room)
        assert got[0].file_id == S["daniel_only"] and got[0].page == 1 and got[0].agree >= 5
        assert got[0].scale == pytest.approx(1 / s, rel=0.02) and got[0].dx == pytest.approx(-ox / s, abs=0.01)
    for email in ("jane@northgate.example", "rita@surge.example"):         # outside people, and staff whose role cannot trace
        with psycopg.connect(APP, row_factory=dict_row) as c:
            c.execute("set search_path = vdr, public")
            c.execute("select set_config('vdr.account_id', %s, false)", (str(owner("select id from account where email = %s", (email,))[0][0]),))
            with pytest.raises(PermissionError):
                textindex.find_pages(c, leak, room)


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="Tesseract is not installed")
def test_trace_finds_the_document_from_the_words_in_a_picture(ctx, monkeypatch):
    """Trace a leak, "Find it from the picture": a screenshot of the term sheet, with no document
    picked, is matched to its file and page by its words. The picture is read in the document
    service, never in the API: here the API cannot open a picture at all. This picture carries no
    mark (it is drawn from the clean PDF), so nobody is named, and the answer says which page it is."""
    import io

    import PIL.Image
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument(str(ctx.tmp / "Term sheet.pdf"))
    im = pdf[0].render(scale=1300 / 612).to_pil().convert("RGB")
    pdf.close()
    buf = io.BytesIO()
    im.crop((40, 60, 1100, 420)).save(buf, "PNG")
    img = {"image": ("leak.png", buf.getvalue(), "image/png")}

    def no_decoding_here(*a, **k):
        raise AssertionError("the API opened the picture")
    monkeypatch.setattr(PIL.Image, "open", no_decoding_here)             # the reading happens in a child of the service
    assert S["jim"].get(f"/api/rooms/{S['room']}").json()["number_reader"] is True
    assert S["jane"].post(f"/api/rooms/{S['room']}/trace/find", files=img).status_code == 403
    r = S["jim"].post(f"/api/rooms/{S['room']}/trace/find", files=img)
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["found"] is False and got["person"] is None
    assert got["file"]["id"] == S["daniel_only"] and got["page"] == 1 and "Term sheet.pdf" in got["reason"]
    assert got["words"] >= textindex.LEAK_AGREE and got["read"] >= got["words"]


def test_storage_cost_of_page_words(ctx):
    """Records what keeping words and positions costs, for the report (printed, not asserted tightly)."""
    rows = as_worker("""select count(*), sum(pg_column_size(body)), sum(pg_column_size(tsv)), sum(pg_column_size(words)),
                               sum(pg_column_size(boxes)), sum(cardinality(words)) from doc_chunk""")
    n, body, tsv, words, boxes, nwords = rows[0]
    print(f"\npages {n}, words {nwords}: body {body} B, tsv {tsv} B, words {words} B, boxes {boxes} B")
    assert boxes > 0 and words > 0


@pytest.mark.skipif(convert.ocr_missing() is not None, reason="OCRmyPDF and Tesseract are not installed")
def test_real_ocr_end_to_end(ctx, monkeypatch):
    """With the installed OCRmyPDF and Tesseract, from upload to a lender's search and the marks in her viewer."""
    from PIL import Image, ImageDraw, ImageFont
    monkeypatch.setattr(convert, "clean_profile", lambda base: base)
    im = Image.new("L", (2550, 3300), 255)
    ImageDraw.Draw(im).text((300, 600), "Depot lease signed by Meridian Property Trust", font=ImageFont.load_default(size=56), fill=0)
    pdf = pikepdf.Pdf.new()
    x = pikepdf.Stream(pdf, im.tobytes())
    x.Type, x.Subtype, x.Width, x.Height = pikepdf.Name.XObject, pikepdf.Name.Image, im.width, im.height
    x.ColorSpace, x.BitsPerComponent = pikepdf.Name.DeviceGray, 8
    pdf.pages.append(pikepdf.Page(pikepdf.Dictionary(Type=pikepdf.Name.Page, MediaBox=[0, 0, 612, 792],
                                                     Resources=pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im0=x)),
                                                     Contents=pdf.make_stream(b"q 612 0 0 792 0 0 cm /Im0 Do Q"))))
    pdf.save(ctx.tmp / "Depot lease.pdf")
    fid = upload(S["jim"], S["fin"], ctx.tmp / "Depot lease.pdf")
    spool, stop = ctx.tmp / "ocr-spool", threading.Event()
    threading.Thread(target=convert.serve, args=(spool, 1, stop), daemon=True).start()
    try:
        read_all(ctx, ocr=lambda s, t: textindex.ocr_pdf(s, t, spool))
    finally:
        stop.set()
    assert as_worker("select status, ocr_pages from file_text where file_id = %s", (fid,)) == [("ready", [1])]
    res = hits(S["jane"], "depot")
    page = [p for r in res["rooms"] for p in r["pages"] if p["name"] == "Depot lease.pdf"]
    assert page and page[0]["page"] == 1 and page[0]["ocr"] is True
    sid = S["jane"].post(f"/api/files/{fid}/open").json()["session_id"]
    r = S["jane"].get(f"/api/sessions/{sid}/find", params={"q": "Meridian"}).json()
    assert r["total"] == 1 and set(r["pages"]) == {"1"}
    x, y, w, h = r["pages"]["1"][0]
    assert 0.1 < x < 0.6 and 0.15 < y < 0.22 and h < 0.04


def test_search_time_follows_the_pages_a_person_can_see(ctx):
    """20,000 dense pages are added to a file only staff can see. Staff searching pay for reading them;
    a lender's search does not change. Times are printed for the report; the bounds are loose."""
    import random
    import statistics
    import time
    big = owner("select id, version from file where name = 'Big hidden.pdf'")[0]
    explain_before = {q: explain("jane@northgate.example", q)[1] for q in ("quokka", "4,250")}

    def timed(client, q, n=5):
        ts = []
        for _ in range(n):
            t = time.perf_counter()
            hits(client, q, S["room"])
            ts.append(time.perf_counter() - t)
        return statistics.median(ts)
    jane_before = {q: timed(S["jane"], q) for q in ("quokka", "leasehold", "4,250")}

    def query_only(email, q, n=5):                   # the page query alone, as the person, without the HTTP round trip
        ts = []
        for _ in range(n):
            t = time.perf_counter()
            explain(email, q)
            ts.append(time.perf_counter() - t)
        return statistics.median(ts)
    jane_q_before = {q: query_only("jane@northgate.example", q) for q in ("quokka", "4,250")}
    rng = random.Random(1)
    vocab = [f"{a}{b}" for a in ("rev", "cost", "cap", "lease", "fleet", "crew", "snow", "lawn", "bank", "loan", "fee", "tax")
             for b in ("enue", "ings", "ital", "hold", "ment", "ance", "ward", "line", "ness", "ery", "ure", "ion")]
    body = lambda: " ".join(rng.choice(vocab) if rng.random() < 0.9 else f"{rng.randint(1, 9_999_999):,}" for _ in range(450))
    with psycopg.connect(WORKER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        with c.cursor() as cur:
            cur.executemany("insert into doc_chunk (file_id, version, page, source, body) values (%s, %s, %s, 'file', %s)",
                            [(big[0], big[1], 1000 + k, body()) for k in range(20_000)])
    owner("analyze doc_chunk")                       # as autovacuum would; the plan must hold either way
    try:
        for q in ("quokka", "4,250"):
            assert explain("jane@northgate.example", q)[1] == explain_before[q]
        for q in ("quokka", "leasehold", "4,250"):
            jim, jane = timed(S["jim"], q), timed(S["jane"], q)
            print(f"\n'{q}' in a room with 20,000 more pages: staff {jim * 1000:.0f} ms, "
                  f"lender (cannot see them) {jane * 1000:.0f} ms, lender before they were added {jane_before[q] * 1000:.0f} ms")
            assert jane < max(0.5, 2 * jane_before[q])
        for q in ("quokka", "4,250"):
            print(f"page query alone, '{q}': staff {query_only('jim@surge.example', q) * 1000:.0f} ms, "
                  f"lender {query_only('jane@northgate.example', q) * 1000:.0f} ms (before {jane_q_before[q] * 1000:.0f} ms)")
    finally:
        as_worker("delete from doc_chunk where file_id = %s and page >= 1000", (big[0],))
