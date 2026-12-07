"""Editing in the browser, as Surge staff and as an outside person who must never get near it.

Needs the Collabora service (CODE) on this machine for conversions and the Office editor;
on the dev server it runs as `coolwsd` on 127.0.0.1:9980."""
import os
import io
import re
import shutil
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import psycopg
import pypdfium2 as pdfium
import pytest
from fastapi.testclient import TestClient

from dataroom import convert, editing
from uploads import done, settle  # noqa: E402
from dataroom.api import create_app
from dataroom.config import Settings
from dataroom.mailer import MemoryMailer

OWNER, APP = os.environ.get("VDR_OWNER_DSN"), os.environ.get("VDR_APP_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
HDR = {"x-requested-with": "dataroom"}


def _office_up():
    try:
        return httpx.get(editing.office_url() + "/hosting/discovery", timeout=3).status_code == 200
    except httpx.HTTPError:
        return False


pytestmark = [pytest.mark.skipif(not (OWNER and APP), reason="set VDR_OWNER_DSN and VDR_APP_DSN"),
              pytest.mark.skipif(not _office_up(), reason="the Collabora service is not running here")]
S = {}


def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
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
    tmp = tmp_path_factory.mktemp("edit")
    # the document service on its own spool: a PDF is opened for editing through it
    spool, stop = tmp / "spool", threading.Event()
    spool.mkdir()
    if shutil.which("soffice"):
        threading.Thread(target=convert.serve, args=(spool, 1, stop), daemon=True).start()
        for _ in range(300):
            if (spool / ".alive").exists():
                break
            time.sleep(0.1)
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False, convert_dir=str(spool))
    mailer = MemoryMailer()
    app = create_app(settings, mailer)
    yield SimpleNamespace(app=app, mailer=mailer, tmp=tmp, settings=settings, client=lambda: TestClient(app, headers=HDR, client=("127.0.0.1", 50000)))
    stop.set()
    app.state.db.close()


def sign_in(ctx, email):
    c = ctx.client()
    c.post("/api/auth/start", json={"email": email})
    code = re.search(r"\b(\d{6})\b", ctx.mailer.sent[-1][2]).group(1)
    assert c.post("/api/auth/verify", json={"email": email, "code": code}).status_code == 200
    return c


def pdf_text(data: bytes) -> str:
    doc = pdfium.PdfDocument(data)
    try:
        return "\n".join(doc[i].get_textpage().get_text_range() for i in range(len(doc)))
    finally:
        doc.close()


def readers_pdf(ctx, fid) -> bytes:
    """The PDF readers are given pages of, straight from the store, as the worker reads it."""
    from dataroom.crypto import Master, decrypt_bytes
    row = owner("""select fv.storage_key, fv.wrapped_key, fv.aad from file_version fv
                   join file f on f.id = fv.file_id and f.version = fv.version where f.id = %s""", (fid,))[0]
    return decrypt_bytes(ctx.app.state.store.get(row[0]), Master(ctx.settings.master_key), bytes(row[1]), row[2])


def test_setup(ctx):
    jim = S["jim"] = sign_in(ctx, "jim@surge.example")
    S["room"] = jim.post("/api/rooms", json={"name": "Project Alder", "kind": "deal"}).json()["id"]
    r = jim.get(f"/api/rooms/{S['room']}").json()
    S["fin"] = next(f["id"] for f in r["folders"] if f["name"] == "Financials")
    g = jim.post(f"/api/rooms/{S['room']}/groups", json={"name": "Lenders", "days": 30, "requires_terms": False}).json()["id"]
    jim.put(f"/api/folders/{S['fin']}/perms/{g}", json={"level": "view"})
    jim.post(f"/api/groups/{g}/members", json={"email": "jane@northgate.example"})
    jane = S["jane"] = sign_in(ctx, "jane@northgate.example")
    jane.post(f"/api/groups/{g}/accept-terms")


def test_markdown_document_is_made_edited_and_saved_as_a_new_version(ctx):
    jim, jane = S["jim"], S["jane"]
    assert jane.post(f"/api/rooms/{S['room']}/documents", json={"folder_id": S["fin"], "name": "Notes", "kind": "md"}).status_code == 403
    assert jim.post(f"/api/rooms/{S['room']}/documents", json={"folder_id": S["fin"], "name": "x", "kind": "exe"}).status_code == 400
    doc = jim.post(f"/api/rooms/{S['room']}/documents", json={"folder_id": S["fin"], "name": "IC notes", "kind": "md"}).json()
    S["md"] = fid = doc["id"]
    assert doc["name"] == "IC notes.md"
    info = jim.get(f"/api/files/{fid}/edit").json()
    assert (info["editor"], info["kind"], info["version"]) == ("markdown", "md", 1)
    assert jim.get(f"/api/files/{fid}/edit/source").content == b""
    src = "# Alder Mechanical\n\nRevenue grew **12%** to <span style=\"color: #00a3ff\">$41.2M</span>.\n\n- one\n- two\n\n```\ncode block\n```\n<script>alert(1)</script>\n"
    saved = jim.post(f"/api/files/{fid}/edit/save", files={"content": ("x.md", src.encode())}, data={"note": "First draft", "base_version": "1"}).json()
    assert saved["version"] == 2
    assert jim.get(f"/api/files/{fid}/edit/source").content.decode() == src           # the Markdown itself is kept
    hist = jim.get(f"/api/files/{fid}/versions").json()
    assert [(h["version"], h["source"], h["note"]) for h in hist][0] == (2, "edit", "First draft")
    # what readers get is a PDF made from it, with the words and without the script
    text = pdf_text(readers_pdf(ctx, fid))
    assert "Alder Mechanical" in text and "$41.2M" in text and "code block" in text and "alert" not in text


def test_stale_save_is_refused_and_outside_people_never_reach_an_editor(ctx):
    jim, jane, fid = S["jim"], S["jane"], S["md"]
    stale = jim.post(f"/api/files/{fid}/edit/save", files={"content": ("x.md", b"old")}, data={"base_version": "1"})
    assert stale.status_code == 409
    assert jim.get(f"/api/files/{fid}/edit/source").content != b"old"
    jim.post(f"/api/files/{fid}/publish")
    assert jane.get(f"/api/rooms/{S['room']}").json()["files"][0]["id"] == fid        # she can read it as pages ...
    for path in ["edit", "edit/source"]:                                               # ... but never edit or fetch it
        assert jane.get(f"/api/files/{fid}/{path}").status_code == 403
    assert jane.post(f"/api/files/{fid}/edit/save", files={"content": ("x.md", b"mine")}, data={"base_version": "2"}).status_code == 403
    assert jane.post(f"/api/files/{fid}/edit/office").status_code == 403
    assert jane.get("/office/hosting/discovery").status_code == 404
    assert jane.get(editing.action_path("docx").replace("cool.html", "bundle.js")).status_code == 404
    assert ctx.client().get(editing.action_path("docx").replace("cool.html", "bundle.js")).status_code == 404


def test_text_and_pdf_editing(ctx):
    jim = S["jim"]
    t = jim.post(f"/api/rooms/{S['room']}/documents", json={"folder_id": S["fin"], "name": "readme.txt", "kind": "txt"}).json()
    assert t["name"] == "readme.txt" and jim.get(f"/api/files/{t['id']}/edit").json()["editor"] == "text"
    assert jim.post(f"/api/files/{t['id']}/edit/save", files={"content": ("x.txt", b"\xff\xfe bad")}, data={"base_version": "1"}).status_code == 400
    assert jim.post(f"/api/files/{t['id']}/edit/save", files={"content": ("x.txt", "Plain text, line one\n".encode())},
                    data={"base_version": "1"}).json()["version"] == 2
    # A PDF can also be filled in and signed in the PDF editor; that saves back as a PDF, through the normal checks.
    from test_pipeline import make_pdf
    pdf = make_pdf(ctx.tmp / "cim.pdf", pages=2, active=True).read_bytes()
    up = done(jim, jim.post(f"/api/folders/{S['fin']}/files", files={"file": ("CIM.pdf", pdf, "application/pdf")}))
    info = jim.get(f"/api/files/{up['id']}/edit").json()
    assert info["editor"] == "office" and info["sign"]
    src = jim.get(f"/api/files/{up['id']}/edit/source")
    assert src.headers["content-type"] == "application/pdf" and src.headers["x-version"] == "1"
    res = jim.post(f"/api/files/{up['id']}/edit/save", files={"content": ("x.pdf", src.content)}, data={"base_version": "1", "note": "Signed"}).json()
    assert res == {"version": 2, "pages": 2}
    assert jim.post(f"/api/files/{up['id']}/edit/save", files={"content": ("x.pdf", b"not a pdf")}, data={"base_version": "2"}).status_code == 400


def test_office_document_through_wopi(ctx):
    jim = S["jim"]
    doc = jim.post(f"/api/rooms/{S['room']}/documents", json={"folder_id": S["fin"], "name": "Term sheet", "kind": "docx"}).json()
    S["docx"] = fid = doc["id"]
    assert jim.get(f"/api/files/{fid}/edit").json()["editor"] == "office"
    assert jim.get(f"/api/files/{fid}/edit/source").status_code == 400
    g = jim.post(f"/api/files/{fid}/edit/office").json()
    assert g["action"].startswith("/office/browser/") and "WOPISrc=" in g["action"] and g["access_token_ttl"] > 0
    tok = g["access_token"]
    w = ctx.client()                                    # Collabora: no cookie, only the token
    assert w.get(f"/wopi/files/{fid}").status_code == 401
    assert w.get(f"/wopi/files/{fid}?access_token=wrong").status_code == 401
    assert w.get(f"/wopi/files/{S['md']}?access_token={tok}").status_code == 401        # a token is for one file only
    info = w.get(f"/wopi/files/{fid}?access_token={tok}").json()
    assert info["BaseFileName"] == "Term sheet.docx" and info["UserCanWrite"] and info["UserCanNotWriteRelative"]
    assert info["PostMessageOrigin"] == "http://testserver" and info["DisableExport"]
    body = w.get(f"/wopi/files/{fid}/contents?access_token={tok}")
    assert body.status_code == 200 and body.content[:2] == b"PK"
    lock = {"X-WOPI-Override": "LOCK", "X-WOPI-Lock": "lock-a"}
    assert w.post(f"/wopi/files/{fid}?access_token={tok}", headers=lock).status_code == 200
    assert w.post(f"/wopi/files/{fid}?access_token={tok}", headers={"X-WOPI-Override": "LOCK", "X-WOPI-Lock": "lock-b"}).status_code == 409
    assert w.post(f"/wopi/files/{fid}?access_token={tok}", headers={"X-WOPI-Override": "GET_LOCK"}).headers["x-wopi-lock"] == "lock-a"
    # an edited document: convert some text to docx with the same engine
    edited = editing.convert(b"Indicative terms: $41.2M enterprise value\n", "txt", "docx")
    assert w.post(f"/wopi/files/{fid}/contents?access_token={tok}", content=edited,
                  headers={"X-WOPI-Override": "PUT", "X-WOPI-Lock": "lock-b"}).status_code == 409
    put = w.post(f"/wopi/files/{fid}/contents?access_token={tok}", content=edited,
                 headers={"X-WOPI-Override": "PUT", "X-WOPI-Lock": "lock-a", "X-COOL-WOPI-IsAutosave": "true"})
    assert put.status_code == 200 and put.json()["LastModifiedTime"]
    # autosaves are a private working copy, not a version
    info2 = jim.get(f"/api/files/{fid}/edit").json()
    assert info2["version"] == 1 and info2["draft"]["by"] == "Jim Bennett"
    assert w.get(f"/wopi/files/{fid}/contents?access_token={tok}").content == edited  # reopening continues from the working copy
    stale = w.post(f"/wopi/files/{fid}/contents?access_token={tok}", content=edited,
                   headers={"X-WOPI-Lock": "lock-a", "X-COOL-WOPI-Timestamp": "2001-01-01T00:00:00.000000Z"})
    assert stale.status_code == 409 and stale.json()["COOLStatusCode"] == 1010
    res = jim.post(f"/api/files/{fid}/edit/commit", json={"note": "Indicative terms"}).json()
    assert res["version"] == 2
    assert jim.post(f"/api/files/{fid}/edit/commit", json={}).status_code == 400                 # nothing new to save
    assert jim.get(f"/api/files/{fid}/edit").json()["draft"] is None
    assert w.get(f"/wopi/files/{fid}/contents?access_token={tok}").content == edited  # the version's original is the edited docx
    hist = jim.get(f"/api/files/{fid}/versions").json()
    assert [(h["version"], h["source"], h["note"]) for h in hist][0] == (2, "edit", "Indicative terms")
    assert w.post(f"/wopi/files/{fid}?access_token={tok}", headers={"X-WOPI-Override": "UNLOCK", "X-WOPI-Lock": "lock-a"}).status_code == 200
    S["tok"] = tok


def test_pointing_at_edit_prepares_the_file_the_editor_will_ask_for(ctx):
    """warm.py: POST edit/warm decrypts the working copy, or the current version's original, ahead of the
    editor's GetFile. Staff who can edit only; what GetFile answers is the same with or without it."""
    from dataroom import warm
    jim, jane, fid, tok = S["jim"], S["jane"], S["docx"], S["tok"]
    w = ctx.client()
    warm.cache.clear()
    assert jane.post(f"/api/files/{fid}/edit/warm").status_code == 403
    assert ctx.client().post(f"/api/files/{fid}/edit/warm").status_code == 401
    cold = w.get(f"/wopi/files/{fid}/contents?access_token={tok}").content
    warm.cache.clear()
    assert jim.post(f"/api/files/{fid}/edit/warm").json() == {"ok": True}
    for _ in range(200):
        if not warm._running:
            break
        time.sleep(0.05)
    k, wr = owner("select storage_key, wrapped_key from file_original where file_id = %s and version = 2", (fid,))[0]
    assert warm.cache.peek(warm._plain_key(k, bytes(wr))) == cold
    assert w.get(f"/wopi/files/{fid}/contents?access_token={tok}").content == cold
    # a working copy is written again under the same storage key: the editor always gets the newest one
    newer = editing.convert(b"Indicative terms: $43.0M enterprise value\n", "txt", "docx")
    assert w.post(f"/wopi/files/{fid}/contents?access_token={tok}", content=newer, headers={"X-WOPI-Override": "PUT"}).status_code == 200
    assert w.get(f"/wopi/files/{fid}/contents?access_token={tok}").content == newer
    newest = editing.convert(b"Indicative terms: $44.5M enterprise value\n", "txt", "docx")
    assert w.post(f"/wopi/files/{fid}/contents?access_token={tok}", content=newest, headers={"X-WOPI-Override": "PUT"}).status_code == 200
    assert w.get(f"/wopi/files/{fid}/contents?access_token={tok}").content == newest
    jim.delete(f"/api/files/{fid}/edit/draft")


@pytest.mark.skipif(not shutil.which("soffice"), reason="LibreOffice is not installed")
def test_existing_text_in_a_pdf_can_be_changed(ctx):
    """Ram, 12 Nov: editing a PDF must change the words already there, not only add new ones.
    The PDF opens in the Office editor as a drawing in which every line is a text box."""
    jim = S["jim"]
    from test_pipeline import make_pdf
    pdf = make_pdf(ctx.tmp / "offer.pdf", pages=1).read_bytes()
    fid = done(jim, jim.post(f"/api/folders/{S['fin']}/files", files={"file": ("Offer letter.pdf", pdf, "application/pdf")}))["id"]
    g = jim.post(f"/api/files/{fid}/edit/office").json()
    assert g["action"] == editing.action_path("odg") + "?" + g["action"].split("?", 1)[1]
    tok, w = g["access_token"], ctx.client()
    info = w.get(f"/wopi/files/{fid}?access_token={tok}").json()
    assert info["BaseFileName"] == "Offer letter.odg" and info["UserCanWrite"]
    odg = w.get(f"/wopi/files/{fid}/contents?access_token={tok}").content
    assert len(odg) == info["Size"]
    z = zipfile.ZipFile(io.BytesIO(odg))
    content = z.read("content.xml").decode()
    assert "Page 1: line 3 of the test document" in content                 # the words are text, not a picture
    # change a line the way the editor would, and save the drawing back
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as o:
        for item in z.infolist():
            data = z.read(item.filename)
            if item.filename == "content.xml":
                data = content.replace("Page 1: line 3 of the test document", "Purchase price: $41.2M, all cash").encode()
            o.writestr(item, data)
    put = w.post(f"/wopi/files/{fid}/contents?access_token={tok}", content=out.getvalue(), headers={"X-WOPI-Override": "PUT"})
    assert put.status_code == 200
    assert jim.post(f"/api/files/{fid}/edit/commit", json={"note": "Price"}).json()["version"] == 2
    text = pdf_text(readers_pdf(ctx, fid))
    assert "Purchase price: $41.2M, all cash" in text and "line 3 of the test document" not in text
    assert "Page 1: line 4 of the test document" in text                      # the rest is untouched
    after = jim.get(f"/api/files/{fid}/edit").json()
    assert after["kind"] == "odg" and after["editor"] == "office" and not after["sign"]   # next time it opens the edited drawing


FONT = Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf")
PARAGRAPH = ("The purchase price is forty one million dollars, payable in cash at completion, subject to a customary "
             "adjustment for net working capital and net debt measured at the completion date against an agreed target "
             "that reflects the normal level of the business over the trailing twelve months.")


def paragraph_pdf(path: Path) -> Path:
    """A heading and one paragraph wrapped at 400 pt, the way a word processor sets Helvetica."""
    import pikepdf
    from PIL import ImageFont
    font = ImageFont.truetype(str(FONT), 1000)            # metrics match Helvetica
    width = lambda s: font.getlength(s) * 11 / 1000
    lines, cur = [], ""
    for word in PARAGRAPH.split():
        if cur and width(cur + " " + word) > 400:
            lines.append(cur)
            cur = word
        else:
            cur = f"{cur} {word}".strip()
    lines.append(cur)
    ops = "BT /F1 16 Tf 1 0 0 1 72 720 Tm (Heads of terms) Tj ET BT /F1 11 Tf " + "".join(
        f"1 0 0 1 72 {690 - 13.5 * k} Tm ({t}) Tj " for k, t in enumerate(lines)) + "ET"
    pdf = pikepdf.Pdf.new()
    helv = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica))
    pdf.pages.append(pikepdf.Page(pikepdf.Dictionary(Type=pikepdf.Name.Page, MediaBox=[0, 0, 612, 792],
                                                     Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=helv)),
                                                     Contents=pdf.make_stream(ops.encode()))))
    pdf.save(path)
    assert len(lines) >= 3
    return path


@pytest.mark.skipif(not shutil.which("soffice") or not FONT.exists(), reason="LibreOffice is not installed")
def test_a_paragraph_opens_as_one_box_and_rewraps_when_edited(ctx):
    """Ram, 13 Nov: line-by-line editing is slow and confusing; a PDF paragraph must edit like
    Docs or Acrobat, rewrapping inside its own width."""
    jim = S["jim"]
    pdf = paragraph_pdf(ctx.tmp / "terms.pdf").read_bytes()
    fid = done(jim, jim.post(f"/api/folders/{S['fin']}/files", files={"file": ("Terms.pdf", pdf, "application/pdf")}))["id"]
    tok, w = jim.post(f"/api/files/{fid}/edit/office").json()["access_token"], ctx.client()
    odg = w.get(f"/wopi/files/{fid}/contents?access_token={tok}").content
    z = zipfile.ZipFile(io.BytesIO(odg))
    content = z.read("content.xml").decode()
    boxes = [" ".join(re.sub(r"<[^>]+>", "", f).split()) for f in re.findall(r"<draw:frame.*?</draw:frame>", content)]
    assert PARAGRAPH in boxes and "Heads of terms" in boxes          # the whole paragraph is one box; the heading its own
    # make the second line much longer: the paragraph rewraps inside its width instead of running off the page
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as o:
        for item in z.infolist():
            data = z.read(item.filename)
            if item.filename == "content.xml":
                data = content.replace("net working capital", "net working capital, net debt, transaction costs and any leakage").encode()
            o.writestr(item, data)
    assert w.post(f"/wopi/files/{fid}/contents?access_token={tok}", content=out.getvalue(), headers={"X-WOPI-Override": "PUT"}).status_code == 200
    assert jim.post(f"/api/files/{fid}/edit/commit", json={"note": "Leakage"}).json()["version"] == 2
    doc = pdfium.PdfDocument(readers_pdf(ctx, fid))
    try:
        tp = doc[0].get_textpage()
        text = " ".join(tp.get_text_range().split())
        assert "net working capital, net debt, transaction costs and any leakage" in text
        right = max(tp.get_charbox(i)[2] for i in range(tp.count_chars()) if tp.get_text_range(i, 1).strip())
        assert right < 72 + 400 + 4, right
    finally:
        doc.close()


def test_editor_page_is_served_to_staff_on_our_own_origin(ctx):
    jim = S["jim"]
    page = editing.action_path("docx")
    r = jim.post(page, data={"access_token": S["tok"], "access_token_ttl": "0"})
    assert r.status_code == 200 and "<html" in r.text.lower()
    assert "frame-ancestors 'none'" not in r.headers.get("content-security-policy", "")
    assert jim.get(page.replace("cool.html", "bundle.js")).status_code == 200
    assert jim.post("/office/cool/convert-to/pdf", files={"data": ("a.txt", b"x")}).status_code == 404   # never exposed


def test_only_our_own_page_may_frame_the_pdf_editor(ctx):
    c = ctx.client()
    pdf = c.get("/vendor/pdfjs-6.4.299/web/viewer.html")      # the stock PDF.js viewer, static files of the web app
    assert pdf.headers["x-frame-options"] == "SAMEORIGIN" and "frame-ancestors 'self'" in pdf.headers["content-security-policy"]
    assert c.get("/api/me").headers["x-frame-options"] == "DENY"   # everything else stays unframeable


def test_signing_out_ends_the_editor_token(ctx):
    w = ctx.client()
    assert w.get(f"/wopi/files/{S['docx']}?access_token={S['tok']}").status_code == 200
    S["jim"].post("/api/auth/signout")
    assert w.get(f"/wopi/files/{S['docx']}?access_token={S['tok']}").status_code == 401


def test_editor_page_never_shows_welcome_or_feedback_popups():
    from dataroom.editing import quiet_page
    page = '<div data-auto-show-feedback = "true"\n data-auto-show-welcome = "true" data-enable-welcome-message="true" data-x="true">'
    out = quiet_page(page)
    assert out.count('"false"') == 3 and 'data-x="true"' in out
