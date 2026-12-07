"""Regression tests for the second round of the security review of 23 Nov 2026 (Package V; SECURITY-REVIEW-2026-11-23.md
in the briefs). Each test reproduces one finding or plain bug: it fails on branch secfix (4a5d3f5) and passes with the
fix. The database tests need the TEST database (VDR_OWNER_DSN, VDR_APP_DSN, VDR_WORKER_DSN).

People: Jim (Surge, Admin), Ed (Surge, a custom role with Edit and Upload but not See through), Sam (Surge, the same
role, scoped to another room), Jane and Bob (lenders in the room), Zed (an outside account in no room)."""
import hashlib
import io
import os
import re
import subprocess
import sys
import threading
import time
import uuid
import zlib
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pikepdf
import psycopg
import pypdfium2 as pdfium
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pikepdf import Name

from dataroom import anchors, convert, lines, pdfobjects as po, pdfwrite, renditions, verify
from uploads import settle

OWNER, APP, WORKER = (os.environ.get(k) for k in ("VDR_OWNER_DSN", "VDR_APP_DSN", "VDR_WORKER_DSN"))
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
HDR = {"x-requested-with": "dataroom"}
FRONT = Path(__file__).parents[2] / "frontend" / "src"
S: dict = {}
db_needed = pytest.mark.skipif(not (OWNER and APP and WORKER), reason="set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
PARA = "Willow Packaging runs two plants and employs 312 people across Leeds."


def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


def as_user(uid, sql, args=()):
    """One statement as the API runs it: the app role, with the person set."""
    with psycopg.connect(APP, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        if uid:
            c.execute("select set_config('vdr.account_id', %s, false)", (str(uid),))
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


def memo_pdf() -> bytes:
    """Page 1: a heading in Helvetica and one line in a TrueType font with no widths (the box editor can only
    cover it), holding "312 people"; a Helvetica line under it."""
    pdf = pikepdf.Pdf.new()
    helv = pdf.make_indirect(pikepdf.Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica, Encoding=Name.WinAnsiEncoding))
    odd = pdf.make_indirect(pikepdf.Dictionary(Type=Name.Font, Subtype=Name.TrueType, BaseFont=Name("/QQQQQQ+Zorblax-Book"),
                                              Encoding=Name.WinAnsiEncoding))
    body = (f"BT /H 16 Tf 72 730 Td (Business overview) Tj ET\nBT /Z 11 Tf 72 700 Td ({PARA}) Tj ET\n"
            "BT /H 11 Tf 72 660 Td (Helvetica line stays.) Tj ET\n")
    for content in (body, "BT /H 11 Tf 72 700 Td (Second page line.) Tj ET"):
        pdf.pages.append(pikepdf.Page(pikepdf.Dictionary(Type=Name.Page, MediaBox=[0, 0, 612, 792],
                                                         Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(H=helv, Z=odd)),
                                                         Contents=pdf.make_stream(content.encode()))))
    b = io.BytesIO()
    pdf.save(b)
    return b.getvalue()


# ================================================================== no database needed
def test_verify_messages_never_name_the_redacted_words():
    """M11: verify put the redacted words into its failures, stored as verify_report.reason and job.error and shown as
    build_reason to staff who cannot see through redactions."""
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page()
    pdf.Root.Outlines = pdf.make_indirect(pikepdf.Dictionary(Title=pikepdf.String("Falcon acquisition price 41.2")))
    found = verify._scan_objects(pdf, [po.normalise("Falcon acquisition")])
    assert found, "the target is in the file: it must be reported"
    assert not any("falcon" in f.lower() for f in found), found


def test_staff_regex_rules_stop_at_a_deadline():
    """M11: a staff rule's pattern ran in the API thread with no limit; (a+)+$ on 40 a's and a b stalled every thread.
    Run in a child process so the old code (which never returns) fails by timeout instead of hanging the suite."""
    code = ("import sys; sys.path.insert(0, %r)\n"
            "from dataroom import anchors\n"
            "s = 'a' * 40 + 'b'\n"
            "t = anchors.Text([(1, {'text': s, 'chars': [[i, 0, 1, 1, 0, 0] for i in range(len(s))]})])\n"
            "try:\n"
            "    anchors.resolve({'kind': 'rule', 'v': anchors.VERSION, 'pattern': '(a+)+$', 'case': False}, text=t)\n"
            "except ValueError as e:\n"
            "    print('stopped:', e)\n") % str(Path(__file__).parents[1])
    t0 = time.monotonic()
    try:
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=20).stdout
    except subprocess.TimeoutExpired:
        pytest.fail("the pattern ran for 20 seconds without a deadline")
    assert "stopped" in out and time.monotonic() - t0 < 15
    # a rule's anchor goes through the same door: an unreadable or stopped pattern is a ValueError, never re.error
    with pytest.raises(ValueError):
        anchors.rule_anchor(pattern="(")


def test_a_bad_pattern_in_a_stored_anchor_is_a_value_error():
    """Plain bug: a stored anchor with a raw pattern raised re.error, caught by nobody (a 500 or a failed job)."""
    text = anchors.Text([])
    with pytest.raises(ValueError):
        anchors.resolve({"kind": "rule", "v": anchors.VERSION, "pattern": "([a-z", "case": False}, text=text)


def test_rendition_cache_keys_are_one_format():
    """Plain bug: renditions.cache_key said "rendition:" and lines.cache_key "rendition/": each rendition cached twice."""
    k = os.urandom(32)
    assert renditions.cache_key(k) == lines.cache_key(k)


def test_database_messages_are_ours_or_plain():
    """L3: raw Postgres 22023 messages were echoed to the browser."""
    from dataroom.api import own_message
    ours = SimpleNamespace(diag=SimpleNamespace(message_primary="That state has no rendition",
                                                context="PL/pgSQL function vdr.branch_view_as(uuid) line 30 at RAISE"))
    pg = SimpleNamespace(diag=SimpleNamespace(message_primary='interval field value out of range: "99999999999"',
                                              context="SQL function \"session_account\" statement 1"))
    assert own_message(ours, "x") == "That state has no rendition"
    assert own_message(pg, "That value is not allowed") == "That value is not allowed"


def test_a_form_that_fails_to_parse_is_not_left_on_the_stack():
    """Plain bug: pdfobjects' form() pushed the form, then returned on a parse error without popping it, so the next
    use of the same form read as a cycle ("forms nested too deep")."""
    pdf = pikepdf.Pdf.new()
    bad = pdf.make_stream(os.urandom(200))
    bad.Type, bad.Subtype, bad.BBox, bad.Filter = Name.XObject, Name.Form, [0, 0, 100, 100], Name.FlateDecode
    res = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Fx=pdf.make_indirect(bad)))
    pdf.pages.append(pikepdf.Page(pikepdf.Dictionary(Type=Name.Page, MediaBox=[0, 0, 200, 200], Resources=res,
                                                     Contents=pdf.make_stream(b"q /Fx Do Q q /Fx Do Q"))))
    w = po.Walker(pdf)
    w.run(pikepdf.parse_content_stream(pdf.pages[0]), pdf.pages[0].Resources)
    reasons = [r for r, _ in w.unreadable]
    assert w._stack == [] and "forms nested too deep" not in reasons, reasons


def test_only_page_zero_is_refused():
    """Plain bug: pdfwrite.apply(only_page=0) took pages[-1], the last page."""
    pdf = memo_pdf()
    with pytest.raises(pdfwrite.Refused):
        pdfwrite.apply(pdf, [], only_page=0)


def test_crafted_sizes_are_refused_before_they_are_read():
    """L17: a small stream that inflates past the cap, a picture whose size needs gigabytes, and a page too large to
    draw are refused before any of it is held in memory."""
    pdf = pikepdf.Pdf.new()
    bomb = pdf.make_stream(zlib.compress(b"0 0 m 1 1 l S\n" * (1_400_000), 9))
    bomb.Filter = Name.FlateDecode
    assert len(bomb.read_raw_bytes()) < 200_000
    with pytest.raises(po.Refuse):
        po.parse_content(bomb)
    huge = pdf.make_stream(b"\x00" * 16)
    huge.Width, huge.Height, huge.BitsPerComponent, huge.ColorSpace = 200_000, 200_000, 8, Name.DeviceRGB
    with pytest.raises(po.Refuse):
        po.paint_image(pdf, huge, (1, 0, 0, 1, 0, 0), [(0, 0, 1, 1)])
    big = pikepdf.Pdf.new()
    big.pages.append(pikepdf.Page(pikepdf.Dictionary(Type=Name.Page, MediaBox=[0, 0, 14400, 14400],
                                                     Contents=big.make_stream(b""))))
    b = io.BytesIO()
    big.save(b)
    with pytest.raises(pdfwrite.Refused):
        pdfwrite.render(b.getvalue(), 1)


def _fake_service(spool: Path, stop: threading.Event, make):
    (spool / ".alive").touch()
    while not stop.is_set():
        (spool / ".alive").touch()
        for job in spool.iterdir():
            if job.is_dir() and (job / "ready").exists() and not (job / "done").exists():
                make(job)
                (job / "done").write_text("")
        time.sleep(0.02)


@pytest.mark.parametrize("how", ["output", "error"])
def test_converter_outputs_are_not_followed_through_a_symlink(tmp_path, how):
    """L16: a compromised document service could point an output (or error.txt) at one of the API's own files, which
    the API then copied out (or echoed as the error)."""
    secret = tmp_path / "secret.env"
    secret.write_text("VDR_MASTER_KEY=" + "ab" * 32)
    spool = tmp_path / "spool"
    spool.mkdir()

    def make(job):
        if how == "output":
            (job / "result.json").write_text('{"pdf": "clean.pdf"}')
            os.symlink(secret, job / "clean.pdf")
        else:
            os.symlink(secret, job / "error.txt")
    stop = threading.Event()
    t = threading.Thread(target=_fake_service, args=(spool, stop, make), daemon=True)
    t.start()
    try:
        src = tmp_path / "in.pdf"
        src.write_bytes(memo_pdf())
        work = tmp_path / "work"
        with pytest.raises(convert.ConvertError) as e:
            convert.submit_check(src, "in.pdf", work, spool=spool, wait=10)
        assert "VDR_MASTER_KEY" not in str(e.value)
        assert not (work / "clean.pdf").exists() or b"VDR_MASTER_KEY" not in (work / "clean.pdf").read_bytes()
    finally:
        stop.set()
        t.join(5)


def test_tab_names_leave_the_browser_at_sign_out():
    """L10: open-tab names (file names) stayed in localStorage after sign-out."""
    api = (FRONT / "api.ts").read_text()
    assert re.search(r"export function forgetTabs\(\)[^}]*vdr:tabs:", api, re.S)
    for f in ("App.tsx", "Settings.tsx"):
        src = (FRONT / f).read_text()
        for m in re.finditer(r'api\.post\("/auth/signout"\)', src):
            assert "forgetTabs()" in src[m.end():m.end() + 120], f


def test_view_as_polling_stops_with_its_panel():
    """Plain bug: branchApi.viewAs kept asking about 100 times after the panel that asked was closed."""
    src = (FRONT / "branchApi.ts").read_text()
    body = src[src.index("viewAs: async"):src.index("/** 2.7 Who sees what.")]
    assert "signal?: AbortSignal" in body and body.count("signal?.aborted") >= 2


def test_office_websocket_origin_check():
    """L12 (unit): only a page of this host may open the editor's websocket."""
    from dataroom.editing import ws_same_origin
    assert ws_same_origin({"origin": "https://vdr.surgepe.com", "host": "vdr.surgepe.com"})
    assert not ws_same_origin({"origin": "https://evil.example", "host": "vdr.surgepe.com"})
    assert not ws_same_origin({"host": "vdr.surgepe.com"})
    assert not ws_same_origin({"origin": "null", "host": "vdr.surgepe.com"})


# ================================================================== against the test database
@pytest.fixture(scope="module")
def ctx(tmp_path_factory, services):
    if not (OWNER and APP and WORKER):
        pytest.skip("set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
    from dataroom.api import create_app
    from dataroom.config import Settings
    from dataroom.mailer import MemoryMailer
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
    org = "00000000-0000-4000-a000-000000000001"
    owner("insert into org (id, name, domain) values (%s, 'Surge Private Equity', 'surge.example')", (org,))
    owner("insert into staff_role (id, name, perms) values ('editor', 'Editor', array['files.edit', 'files.upload'])")
    owner("insert into account (email, name, org_id, is_staff) values ('jim@surge.example', 'Jim Bennett', %s, true)", (org,))
    owner("insert into account (email, name, org_id, is_staff, role) values ('ed@surge.example', 'Ed Edit', %s, true, 'editor')", (org,))
    owner("insert into account (email, name, org_id, is_staff, role, all_rooms) values ('sam@surge.example', 'Sam Scoped', %s, true, 'editor', false)", (org,))
    owner("insert into org (name, domain) values ('Elsewhere', 'else.example')")
    owner("insert into account (email, name, org_id) select 'zed@else.example', 'Zed', id from org where domain = 'else.example'")
    tmp = tmp_path_factory.mktemp("secreview2")
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False, convert_dir=str(services["spool"]))
    mailer = MemoryMailer()
    app = create_app(settings, mailer)
    yield SimpleNamespace(app=app, mailer=mailer, settings=settings, tmp=tmp, client=lambda **k: TestClient(app, headers=HDR, **k))
    app.state.db.close()


def sign_in(ctx, email):
    c = ctx.client()
    c.post("/api/auth/start", json={"email": email})
    code = re.search(r"\b(\d{6})\b", [m for m in ctx.mailer.sent if m[0] == email][-1][2]).group(1)
    assert c.post("/api/auth/verify", json={"email": email, "code": code}).status_code == 200
    return c


def work(ctx):
    settle(ctx.app)


def acc(email):
    return str(owner("select id from account where email = %s", (email,))[0][0])


def current_pdf(ctx, fid) -> bytes:
    from dataroom.crypto import Master, decrypt_bytes
    row = owner("""select fv.storage_key, fv.wrapped_key, fv.aad from file_version fv
                   join file f on f.id = fv.file_id and f.version = fv.version where f.id = %s""", (fid,))[0]
    return decrypt_bytes(ctx.app.state.store.get(row[0]), Master(ctx.settings.master_key), bytes(row[1]), row[2])


@db_needed
def test_setup(ctx):
    jim = S["jim"] = sign_in(ctx, "jim@surge.example")
    S["room"] = room = jim.post("/api/rooms", json={"name": "Project Willow", "kind": "deal", "portal_deal_id": "D-77"}).json()["id"]
    S["fin"] = next(f["id"] for f in jim.get(f"/api/rooms/{room}").json()["folders"] if f["name"] == "Financials")
    S["g"] = g = jim.post(f"/api/rooms/{room}/groups", json={"name": "Lenders", "days": 30, "requires_terms": False}).json()["id"]
    jim.put(f"/api/folders/{S['fin']}/perms/{g}", json={"level": "view"})
    for e in ("jane@northgate.example", "bob@harbour.example"):
        jim.post(f"/api/groups/{g}/members", json={"email": e})
    S["jane"], S["bob"] = sign_in(ctx, "jane@northgate.example"), sign_in(ctx, "bob@harbour.example")
    for c in (S["jane"], S["bob"]):
        c.post(f"/api/groups/{g}/accept-terms")
    S["ed"], S["sam"] = sign_in(ctx, "ed@surge.example"), sign_in(ctx, "sam@surge.example")
    S["room_b"] = jim.post("/api/rooms", json={"name": "Project Birch", "kind": "deal"}).json()["id"]
    owner("insert into room_staff (room_id, account_id) values (%s, %s)", (S["room_b"], acc("sam@surge.example")))
    up = jim.post(f"/api/folders/{S['fin']}/files", files={"file": ("Willow memo.pdf", memo_pdf(), "application/pdf")}).json()
    work(ctx)
    assert jim.get(f"/api/uploads/{up['upload_id']}").json()["stage"] == "ready"
    assert jim.post(f"/api/files/{up['id']}/publish").status_code == 200
    S["fid"] = up["id"]
    work(ctx)


def _find(c, fid, q):
    v = c.post(f"/api/files/{fid}/open").json()
    for _ in range(50):
        r = c.get(f"/api/sessions/{v['session_id']}/find", params={"q": q})
        if r.status_code == 200:
            return r.json()
        time.sleep(0.2)
    pytest.fail(r.text)


@db_needed
def test_cover_mode_takes_the_old_words_out_of_the_file(ctx):
    """H4: text replaced in the box editor's cover mode stayed in the PDF under the cover, so an outsider's Find (and
    the text index, and the raw file) still had it."""
    jim, jane, fid = S["jim"], S["jane"], S["fid"]
    hits = _find(jane, fid, "312")
    assert any(hits.get("pages", {}).values()), hits                  # before: the words are there to find
    o = jim.get(f"/api/files/{fid}/boxedit").json()
    blk = next(b for b in o["blocks"]["1"]["blocks"] if "312 people" in b["text"])
    assert blk["mode"] == "cover", blk
    ops = [{"op": "set", "block": blk["id"], "text": blk["text"].replace("312 people", "334 people")}]
    r = jim.post(f"/api/files/{fid}/boxedit/save", json={"base_version": o["base_version"], "version": o["version"], "ops": ops, "note": "Headcount"})
    assert r.status_code == 200, r.text
    rep = next(e for e in r.json()["report"] if e["block"] == blk["id"])
    assert rep["mode"] == "cover" and rep["redacted"] is True
    S["edited"] = r.json()["version"]
    work(ctx)
    hits = _find(jane, fid, "312")
    assert not any(hits.get("pages", {}).values()), hits
    assert any(_find(jane, fid, "334").get("pages", {}).values())
    chunks = owner("select body, words from doc_chunk where file_id = %s and version = %s", (fid, S["edited"]))
    assert chunks and not any("312" in body or "312" in words for body, words in chunks), chunks
    data = current_pdf(ctx, fid)
    assert b"312 people" not in data
    with pikepdf.open(io.BytesIO(data)) as pk:
        for obj in pk.objects:
            if isinstance(obj, pikepdf.Stream):
                try:
                    assert b"312 people" not in obj.read_bytes()
                except pikepdf.PdfError:
                    pass
    doc = pdfium.PdfDocument(data)
    try:
        text = "".join(doc[i].get_textpage().get_text_range() for i in range(len(doc)))
    finally:
        doc.close()
    assert "312 people" not in text and "334 people" in text


@db_needed
def test_grid_card_names_nobody(ctx):
    """L15: the grid card was the first viewer's marked copy, shown to everyone, so a leaked card named that person.
    It is now the clean first page at 240 px."""
    from dataroom import copies
    work(ctx)
    for _ in range(30):
        a = S["jane"].get(f"/api/files/{S['fid']}/thumb")
        if a.status_code != 202:
            break
        work(ctx)
        time.sleep(0.3)
    b = S["bob"].get(f"/api/files/{S['fid']}/thumb")
    assert a.status_code == 200 and a.content == b.content
    img = copies.render_page(current_pdf(ctx, S["fid"]), 1, copies.CARD_W)
    buf = io.BytesIO()
    Image.fromarray(img).save(buf, "WEBP", quality=70, method=4)
    assert a.content == buf.getvalue()


@db_needed
def test_versions_from_before_a_redaction_need_see_through(ctx):
    """M11: ?base= in the box editor, Version history, compare and restore read or brought back a version from before a
    redaction with only files.edit or files.upload."""
    jim, ed, fid = S["jim"], S["ed"], S["fid"]
    before = owner("select version from file where id = %s", (fid,))[0][0]
    r = jim.post(f"/api/files/{fid}/redact", json={"boxes": [{"page": 2, "x": 0.1, "y": 0.08, "w": 0.4, "h": 0.04}], "version": before})
    assert r.status_code == 200, r.text
    work(ctx)
    red = before + 1
    S["before"], S["red"] = before, red
    assert owner("select source from file_version where file_id = %s and version = %s", (fid, red))[0][0] == "redaction"
    assert ed.get(f"/api/files/{fid}/boxedit/blocks/1", params={"base": before}).status_code == 403
    assert ed.get(f"/api/files/{fid}/boxedit/page/1", params={"base": before, "w": 300}).status_code == 403
    assert ed.get(f"/api/files/{fid}/boxedit/blocks/1", params={"base": red}).status_code == 200
    assert ed.post(f"/api/files/{fid}/open", json={"version": before}).status_code == 403
    assert ed.post(f"/api/files/{fid}/compare", json={"old": before, "new": red}).status_code == 403
    assert ed.post(f"/api/files/{fid}/versions/{before}/restore", json={}).status_code == 403
    assert jim.get(f"/api/files/{fid}/boxedit/blocks/1", params={"base": before}).status_code == 200    # Admin sees through


@db_needed
def test_box_editor_and_redact_text_page_ranges(ctx):
    """Plain bugs: page_blocks with a page past the end was a 500; redact_text_at took any page number."""
    jim, fid = S["jim"], S["fid"]
    cur = owner("select version from file where id = %s", (fid,))[0][0]
    assert jim.get(f"/api/files/{fid}/boxedit/blocks/1", params={"base": cur}).status_code == 200
    assert jim.get(f"/api/files/{fid}/boxedit/blocks/999", params={"base": cur}).status_code == 404
    assert jim.get(f"/api/files/{fid}/boxedit/blocks/0", params={"base": cur}).status_code == 404
    assert jim.get(f"/api/files/{fid}/redact/v/{cur}/text/1").status_code == 200
    assert jim.get(f"/api/files/{fid}/redact/v/{cur}/text/100000").status_code == 404


@db_needed
def test_download_needs_our_page(ctx):
    """L1: GET /download opens a visit, logs and alerts; a link on another site made one in the victim's name."""
    jim = S["jim"]
    cross = jim.get(f"/api/files/{S['fid']}/download", headers={"x-requested-with": "", "sec-fetch-site": "cross-site"})
    assert cross.status_code == 403
    assert jim.get(f"/api/files/{S['fid']}/download").status_code == 200


@db_needed
def test_bidders_get_no_staff_fields(ctx):
    """L6: GET /api/rooms/{id} gave bidders portal_deal_id and the name of the staff member who made the room."""
    r = S["jane"].get(f"/api/rooms/{S['room']}").json()["room"]
    assert "portal_deal_id" not in r and "created_by_name" not in r
    assert S["jim"].get(f"/api/rooms/{S['room']}").json()["room"]["portal_deal_id"] == "D-77"


@db_needed
def test_reading_records_are_add_only(ctx):
    """L7: the page_view policy was FOR ALL, so outsiders could rewrite or delete their reading records. Plain bug:
    /seen took any page number."""
    jane = S["jane"]
    v = jane.post(f"/api/files/{S['fid']}/open").json()
    assert jane.post(f"/api/sessions/{v['session_id']}/pages/1/seen", json={"seconds": 5}).status_code == 200
    assert jane.post(f"/api/sessions/{v['session_id']}/pages/999/seen", json={"seconds": 5}).status_code == 400
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_user(acc("jane@northgate.example"), "update page_view set seconds = 0 where session_id = %s", (v["session_id"],))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_user(acc("jane@northgate.example"), "delete from page_view where session_id = %s", (v["session_id"],))
    assert owner("select seconds from page_view where session_id = %s and page_no = 1", (v["session_id"],)) == [(5,)]


@db_needed
def test_thread_page_numbers_are_bounded(ctx):
    """Plain bug: ThreadIn.page_no was unbounded (a 500 from the database on a huge number)."""
    r = S["jane"].post(f"/api/rooms/{S['room']}/threads", json={"body": "Page?", "file_id": S["fid"], "page_no": 10 ** 12})
    assert r.status_code == 422


@db_needed
def test_office_token_needs_its_hash_or_its_person(ctx):
    """L13: office_token_check (and office_source, guest_draft_get/put on top of it) accepted a NULL token hash, so
    a caller with no identity and only a token's id passed it."""
    jane_id = acc("jane@northgate.example")
    owner("insert into file_perm (file_id, account_id, level, can_edit) values (%s, %s, 'view', true)", (S["fid"], jane_id))
    try:
        v = S["jane"].post(f"/api/files/{S['fid']}/open").json()
        sess = owner("select token_hash from session where account_id = %s and revoked_at is null order by created_at desc limit 1", (jane_id,))[0][0]
        tid = owner("""insert into edit_token (token_hash, account_id, file_id, session_hash, origin, expires_at, mode, visit_id, label)
                       values (%s, %s, %s, %s, 'http://x', now() + interval '1 hour', 'guest_edit', %s, 'jane') returning id""",
                    (os.urandom(32), jane_id, S["fid"], bytes(sess), v["session_id"]))[0][0]
        assert len(as_user(jane_id, "select * from office_token_check(%s)", (tid,))) == 1     # her own page still checks it
        assert as_user(None, "select * from office_token_check(%s)", (tid,)) == []
        assert as_user(None, "select * from office_token_check(%s, null)", (tid,)) == []
        assert as_user(None, "select * from office_source(%s, null)", (tid,)) == []
        assert as_user(None, "select * from guest_draft_get(%s, null)", (tid,)) == []
    finally:
        owner("delete from edit_token where account_id = %s", (jane_id,))
        owner("delete from file_perm where file_id = %s and account_id = %s", (S["fid"], jane_id))


@db_needed
def test_staff_lookups_check_the_room_and_public_runs_nothing(ctx):
    """L14: file_group_can_edit, folder_group_level, folder_group_source and siblings checked only is_staff(), so staff
    read another room's settings; and many functions were executable by PUBLIC. L18: audit_verify by vdr_app."""
    sam = acc("sam@surge.example")
    for fn in ("folder_group_level", "folder_group_source", "folder_group_level_in", "folder_group_source_in"):
        assert as_user(sam, f"select {fn}(%s, %s)", (S["fin"], S["g"])) == [(None,)], fn
    assert as_user(acc("jim@surge.example"), "select folder_group_level(%s, %s)", (S["fin"], S["g"])) == [("view",)]
    assert as_user(sam, "select file_group_can_edit(%s, %s)", (S["fid"], S["g"])) == [(False,)]
    public = owner("""select p.oid::regprocedure::text from pg_proc p where p.pronamespace = 'vdr'::regnamespace and p.prokind = 'f'
                      and (p.proacl is null or exists (select 1 from aclexplode(p.proacl) a where a.grantee = 0 and a.privilege_type = 'EXECUTE'))
                      -- an extension's own functions (citext, and pg_trgm where 025 made it in vdr) stay as the extension made them
                      and not exists (select 1 from pg_depend d where d.classid = 'pg_proc'::regclass and d.objid = p.oid and d.deptype = 'e')""")
    assert public == [], public[:10]
    assert owner("select has_function_privilege('vdr_app', 'vdr.audit_verify()', 'execute')") == [(False,)]


@db_needed
def test_request_export_for_a_firm_staff_cannot_see(ctx):
    """Plain bug: the request list export was a 500 when staff passed an org_id that is not there for them."""
    r = S["jim"].get(f"/api/rooms/{S['room']}/request-list/export", params={"org_id": str(uuid.uuid4())})
    assert r.status_code == 404, r.text


@db_needed
def test_upload_parts_follow_the_stored_id(ctx):
    """Plain bug: a part sent to an upper-case or brace-form upload id was stored under a key the assembler never read."""
    jim, data = S["jim"], memo_pdf()
    up = jim.post(f"/api/folders/{S['fin']}/uploads", json={"name": "Upper.pdf", "bytes": len(data)}).json()
    loud = up["upload_id"].upper()
    assert jim.put(f"/api/uploads/{loud}/parts/0", content=data).status_code == 200
    assert jim.post(f"/api/uploads/{loud}/complete").status_code == 200
    work(ctx)
    assert jim.get(f"/api/uploads/{up['upload_id']}").json()["stage"] == "ready"


@db_needed
def test_trace_cache_reads_again_what_it_let_go(ctx):
    """Plain bug: the trace's rendition cache was cleared whole at 8 entries while clean_pdf still read it (KeyError)."""
    put, get = ctx.app.state.traced
    reads = {}

    def reader(k):
        def read():
            reads[k] = reads.get(k, 0) + 1
            return f"pdf {k}".encode()
        return read
    for k in range(12):
        put(f"rendition/{k:064x}", reader(k))
    assert get(f"rendition/{0:064x}") == b"pdf 0" and reads[0] == 2


@db_needed
def test_view_as_queues_the_renditions_copy(ctx):
    """Plain bug: staff View as queued mark_copy (main's pages) for a rendition's copy instead of rendition_copy."""
    src = "".join(r[0] for r in owner("select pg_get_functiondef(p.oid) from pg_proc p where p.proname = 'branch_view_as' and p.pronamespace = 'vdr'::regnamespace"))
    assert "'rendition_copy'" in src and "'mark_copy'" not in src


@db_needed
def test_office_websocket_refuses_another_sites_page(ctx):
    """L12: office_ws had no Origin check, so a page on another site could open a staff member's editor connection."""
    from starlette.websockets import WebSocketDisconnect
    jim = S["jim"]
    with pytest.raises(WebSocketDisconnect) as e:
        with jim.websocket_connect("/office/cool/x/ws", headers={"origin": "https://evil.example"}):
            pass
    assert e.value.code == 1008


@db_needed
def test_restore_from_before_a_redaction_with_see_through(ctx):
    """M11, the other side: Admin (who sees through redactions) may still restore an older version."""
    r = S["jim"].post(f"/api/files/{S['fid']}/versions/{S['before']}/restore", json={})
    assert r.status_code == 200, r.text


@db_needed
def test_branch_audience_must_be_in_the_room(ctx):
    """Plain bug: branch_audience_add did not check that the person (or firm) was in the file's room. Last: it leaves
    a branch on the file."""
    jim = acc("jim@surge.example")
    b = as_user(jim, "select branch_create(%s, 'Sponsors') as b", (S["fid"],))[0][0]
    with pytest.raises(psycopg.errors.InvalidParameterValue):
        as_user(jim, "select branch_audience_add(%s, %s, %s)", (S["fid"], b, acc("zed@else.example")))
    zed_org = owner("select org_id from account where email = 'zed@else.example'")[0][0]
    with pytest.raises(psycopg.errors.InvalidParameterValue):
        as_user(jim, "select branch_audience_add(%s, %s, null, %s)", (S["fid"], b, zed_org))
    assert as_user(jim, "select branch_audience_add(%s, %s, %s)", (S["fid"], b, acc("bob@harbour.example")))
