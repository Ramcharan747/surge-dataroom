"""Word, Excel and PowerPoint for outside people (db/migrations/012_outside_office.sql): no access until
given, View only by default, Edit as a choice, and the per-group extras (comment and ask, see the firm's
questions). Needs the Collabora service on this machine, like test_editing.py."""
import json
import os
import re
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient

from dataroom import editing
from dataroom.api import create_app
from dataroom.config import Settings
from dataroom.mailer import MemoryMailer
from test_editing import _office_up

OWNER, APP = os.environ.get("VDR_OWNER_DSN"), os.environ.get("VDR_APP_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
HDR = {"x-requested-with": "dataroom"}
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
    tmp = tmp_path_factory.mktemp("guest")
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False)
    mailer = MemoryMailer()
    app = create_app(settings, mailer)
    yield SimpleNamespace(app=app, mailer=mailer, client=lambda: TestClient(app, headers=HDR, client=("127.0.0.1", 50000)))
    app.state.db.close()


def sign_in(ctx, email):
    c = ctx.client()
    c.post("/api/auth/start", json={"email": email})
    code = re.search(r"\b(\d{6})\b", ctx.mailer.sent[-1][2]).group(1)
    assert c.post("/api/auth/verify", json={"email": email, "code": code}).status_code == 200
    return c


def office(c, fid):
    """Open a file as an outside person and get the Office viewer for that visit."""
    v = c.post(f"/api/files/{fid}/open").json()
    assert v["office"] == "docx"
    g = c.post(f"/api/sessions/{v['session_id']}/office")
    assert g.status_code == 200, g.text
    return v, g.json()


def test_setup(ctx):
    jim = S["jim"] = sign_in(ctx, "jim@surge.example")
    S["room"] = room = jim.post("/api/rooms", json={"name": "Project Alder", "kind": "deal"}).json()["id"]
    S["fin"] = next(f["id"] for f in jim.get(f"/api/rooms/{room}").json()["folders"] if f["name"] == "Financials")
    S["g"] = g = jim.post(f"/api/rooms/{room}/groups", json={"name": "Lenders", "days": 30, "requires_terms": False}).json()["id"]
    for e in ("jane@northgate.example", "john@northgate.example"):
        jim.post(f"/api/groups/{g}/members", json={"email": e})
    S["jane"], S["john"] = sign_in(ctx, "jane@northgate.example"), sign_in(ctx, "john@northgate.example")
    for c in (S["jane"], S["john"]):
        c.post(f"/api/groups/{g}/accept-terms")
    # a Word file with words in it, made and saved by Surge through the editor
    fid = S["docx"] = jim.post(f"/api/rooms/{room}/documents", json={"folder_id": S["fin"], "name": "Term sheet", "kind": "docx"}).json()["id"]
    tok = jim.post(f"/api/files/{fid}/edit/office").json()["access_token"]
    S["words"] = editing.convert(b"Indicative terms: $41.2M enterprise value\n", "txt", "docx")
    w = ctx.client()
    assert w.post(f"/wopi/files/{fid}?access_token={tok}", headers={"X-WOPI-Override": "LOCK", "X-WOPI-Lock": "l"}).status_code == 200
    assert w.post(f"/wopi/files/{fid}/contents?access_token={tok}", content=S["words"], headers={"X-WOPI-Lock": "l"}).status_code == 200
    assert jim.post(f"/api/files/{fid}/edit/commit", json={"note": "Terms"}).json()["version"] == 2
    assert jim.post(f"/api/files/{fid}/publish").status_code == 200


def test_a_new_group_sees_nothing_and_cannot_ask(ctx):
    jim, jane = S["jim"], S["jane"]
    grp = next(x for x in jim.get(f"/api/rooms/{S['room']}").json()["groups"] if x["id"] == S["g"])
    assert (grp["can_ask"], grp["sees_firm"]) == (False, False)
    assert jane.get(f"/api/rooms/{S['room']}").json()["files"] == []
    assert jane.post(f"/api/files/{S['docx']}/open").status_code in (403, 404)
    r = jane.get(f"/api/rooms/{S['room']}").json()
    assert r["can_ask"] is False
    assert jane.post(f"/api/rooms/{S['room']}/threads", json={"body": "Can we see the payroll?"}).status_code == 403


def test_view_only_is_the_default_and_edit_is_a_choice(ctx):
    jim, jane = S["jim"], S["jane"]
    assert jim.put(f"/api/folders/{S['fin']}/perms/{S['g']}", json={"level": "view"}).status_code == 200
    f = jane.get(f"/api/rooms/{S['room']}").json()["files"][0]
    assert (f["my_level"], f["my_edit"]) == ("view", False)
    assert jim.put(f"/api/folders/{S['fin']}/perms/{S['g']}", json={"level": "edit"}).status_code == 200
    assert {p["level"] for p in jim.get(f"/api/rooms/{S['room']}").json()["perms"]} == {"edit"}
    assert jane.get(f"/api/rooms/{S['room']}").json()["files"][0]["my_edit"] is True
    assert owner("select level::text, can_edit from folder_perm")[0] == ("view", True)          # Edit is View only plus editing
    # per file, as in the Share dialog: the folder gives Edit, the file can say Viewer for this group
    assert jim.put(f"/api/files/{S['docx']}/share/groups/{S['g']}", json={"level": "view"}).status_code == 200
    assert jane.get(f"/api/rooms/{S['room']}").json()["files"][0]["my_edit"] is False
    share = jim.get(f"/api/files/{S['docx']}/share").json()
    assert share["groups"][0]["level"] == "view" and share["groups"][0]["folder_edit"] is True
    assert jim.delete(f"/api/files/{S['docx']}/share/groups/{S['g']}").status_code == 200
    assert jim.get(f"/api/files/{S['docx']}/share").json()["groups"][0]["level"] == "edit"
    assert jim.put(f"/api/folders/{S['fin']}/perms/{S['g']}", json={"level": "view"}).status_code == 200


def test_a_reader_reads_office_files_in_the_viewer(ctx):
    # Ram, 12 Nov: one viewer for every file type (the same mark, dots and comments panel); the Office service is for Edit only
    jane, jim = S["jane"], S["jim"]
    v = jane.post(f"/api/files/{S['docx']}/open").json()
    assert v["office"] is None and v["code"]
    assert jane.post(f"/api/sessions/{v['session_id']}/office").status_code == 403
    assert owner("select count(*) from edit_token where mode <> 'edit'")[0][0] == 0
    static = editing.action_path("docx").replace("cool.html", "bundle.js")
    assert jane.get(static).status_code == 404                            # no opening, none of the Office service's files
    jv = jim.post(f"/api/files/{S['docx']}/open").json()
    assert jv["office"] is None and jim.post(f"/api/sessions/{jv['session_id']}/office").status_code in (400, 403)


def test_an_outside_editor_saves_a_new_version(ctx):
    jim, jane = S["jim"], S["jane"]
    jim.put(f"/api/folders/{S['fin']}/perms/{S['g']}", json={"level": "edit"})
    v, g = office(jane, S["docx"])
    assert g["mode"] == "edit" and "permission=readonly" not in g["action"] and "%2Fwopi%2Fguest%2F" in g["action"]
    w, tok, tid = ctx.client(), g["access_token"], g["id"]
    info = w.get(f"/wopi/guest/{tid}?access_token={tok}").json()
    code = f"{v['code'][:4]}-{v['code'][4:]}"
    assert info["UserCanWrite"] is True and info["DisableCopy"] and info["DisablePrint"] and info["DisableExport"] and not info["SupportsLocks"]
    assert info["WatermarkText"] == f"jane@northgate.example  ·  {code}" and info["BaseFileName"] == "Term sheet.docx"
    assert w.get(f"/wopi/guest/{tid}?access_token=wrong").status_code == 401
    assert w.get(f"/wopi/files/{S['docx']}?access_token={tok}").status_code == 401           # not a Surge editor token
    assert S["john"].post(f"/api/sessions/{v['session_id']}/office").status_code in (403, 404)
    assert jane.get(f"/api/office/{tid}").json() == {"mode": "edit"} and S["john"].get(f"/api/office/{tid}").status_code == 404
    # the Office service's own files load only for someone with an opening, and never the clipboard, downloads or media
    static = editing.action_path("docx").replace("cool.html", "bundle.js")
    assert jane.get(static).status_code == 200
    assert jane.get("/office/hosting/discovery").status_code == 404 and jane.get("/office/cool/clipboard").status_code == 404
    assert S["john"].get(static).status_code == 404 and ctx.client().get(static).status_code == 404
    assert jane.post(f"/api/office/{tid}/commit", json={}).status_code == 400                   # nothing changed yet
    mine = editing.convert(b"Indicative terms: $43.0M enterprise value, Northgate mark-up\n", "txt", "docx")
    put = w.post(f"/wopi/guest/{tid}/contents?access_token={tok}", content=mine, headers={"X-COOL-WOPI-Timestamp": info["LastModifiedTime"]})
    assert put.status_code == 200
    assert w.get(f"/wopi/guest/{tid}/contents?access_token={tok}").content == mine            # her working copy, private to her
    assert jim.get(f"/api/files/{S['docx']}/edit").json()["draft"] is None                    # Surge's working copy is untouched
    assert jim.get(f"/api/files/{S['docx']}/versions").json()[0]["version"] == 2
    res = jane.post(f"/api/office/{tid}/commit", json={"note": "Our mark-up"}).json()
    assert res["version"] == 3
    top = jim.get(f"/api/files/{S['docx']}/versions").json()[0]
    assert (top["version"], top["source"], top["note"]) == (3, "edit", "Our mark-up")
    assert owner("select a.email from file_version v join account a on a.id = v.created_by where v.version = 3")[0][0] == "jane@northgate.example"
    assert owner("select count(*) from audit where action = 'file.office_edit_opened'")[0][0] == 1
    # Edit taken away while open: the opening ends at once and the file reads in the viewer
    jim.put(f"/api/folders/{S['fin']}/perms/{S['g']}", json={"level": "view"})
    assert w.get(f"/wopi/guest/{tid}?access_token={tok}").status_code == 401
    assert w.post(f"/wopi/guest/{tid}/contents?access_token={tok}", content=mine).status_code == 401
    assert jane.get(f"/api/office/{tid}").status_code == 404
    v2 = jane.post(f"/api/files/{S['docx']}/open").json()
    assert v2["office"] is None and jane.post(f"/api/sessions/{v2['session_id']}/office").status_code == 403


def test_taking_access_away_or_signing_out_ends_an_opening(ctx):
    jim, w = S["jim"], ctx.client()
    jim.put(f"/api/folders/{S['fin']}/perms/{S['g']}", json={"level": "edit"})
    _, g = office(S["jane"], S["docx"])
    assert jim.put(f"/api/folders/{S['fin']}/perms/{S['g']}", json={"level": None}).status_code == 200
    assert w.get(f"/wopi/guest/{g['id']}?access_token={g['access_token']}").status_code == 401
    assert jim.put(f"/api/folders/{S['fin']}/perms/{S['g']}", json={"level": "edit"}).status_code == 200
    assert w.get(f"/wopi/guest/{g['id']}?access_token={g['access_token']}").status_code == 200
    S["jane"].post("/api/auth/signout")
    assert w.get(f"/wopi/guest/{g['id']}?access_token={g['access_token']}").status_code == 401   # signing out ends it too
    S["jane"] = sign_in(ctx, "jane@northgate.example")
    assert jim.put(f"/api/folders/{S['fin']}/perms/{S['g']}", json={"level": "view"}).status_code == 200


def test_comment_and_ask_and_firm_questions_are_set_per_group(ctx):
    jim, jane, john = S["jim"], S["jane"], S["john"]
    assert jim.patch(f"/api/groups/{S['g']}", json={"can_ask": True}).status_code == 200
    assert jane.get(f"/api/rooms/{S['room']}").json()["can_ask"] is True
    q = jane.post(f"/api/rooms/{S['room']}/threads", json={"body": "Can we see the payroll?"})
    assert q.status_code == 200
    assert john.get(f"/api/rooms/{S['room']}/threads").json() == []                           # her questions are hers ...
    assert jim.patch(f"/api/groups/{S['g']}", json={"sees_firm": True}).status_code == 200
    assert [t["comments"][0]["body"] for t in john.get(f"/api/rooms/{S['room']}/threads").json()] == ["Can we see the payroll?"]   # ... until the group sees its firm's
    assert jim.patch(f"/api/groups/{S['g']}", json={"can_ask": False}).status_code == 200
    assert john.post(f"/api/threads/{q.json()['id']}/comments", json={"body": "Also the bonus plan"}).status_code == 403
    assert jane.patch(f"/api/groups/{S['g']}", json={"can_ask": True}).status_code == 403     # only Surge sets it


def test_an_editors_connection_keeps_the_ways_out_shut():
    # an editor needs the words to edit, so tiles, the formula bar and selections pass ...
    for m in ["tile: nviewid=0 part=0 width=256\n", b"tile: part=0 width=256\n\x89PNG....", "cellformula: =SUM(B2:B9)",
              "textselectioncontent: Indicative terms", 'commandvalues: {"commandName":".uno:ViewRowColumnHeaders","rows":[]}']:
        assert editing.guest_down(m) == m
    # ... the comments saved inside the file stay out (they live in the data room's panel), and so do files and the clipboard
    for m in ['comment: {"comment":{"text":"see payroll"}}', 'commandvalues: {"commandName":".uno:ViewAnnotations","comments":[{"text":"x"}]}',
              "downloadas: url=x", "clipboardcontent: x"]:
        assert editing.guest_down(m) is None, m
    for m in ["downloadas name=x.pdf id=export format=pdf", "getclipboard", "print", "uno .uno:Print", "uno .uno:InsertAnnotation",
              "commandvalues command=.uno:ViewAnnotations", "uno .uno:ExportToPDF"]:
        assert not editing.guest_up(m), m
    assert editing.guest_up("tilecombine nviewid=0 part=0") and editing.guest_up("uno .uno:Bold") and editing.guest_up("key type=input char=97 key=0")


def test_word_comment_notes_never_reach_the_pages(tmp_path):
    # a converted Word file carries its comments as note icons; they are removed, while a PDF uploaded as a PDF keeps its own
    import pikepdf
    from dataroom import pipeline
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    note = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Text, Rect=[500, 700, 520, 720],
                                                 Contents=pikepdf.String("SECRETDOCCOMMENT check the multiple")))
    link = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Link, Rect=[0, 0, 10, 10]))
    pdf.pages[0].obj.Annots = pikepdf.Array([note, link])
    pdf.save(tmp_path / "in.pdf")
    rep = pipeline.clean_pdf(tmp_path / "in.pdf", tmp_path / "office.pdf", drop_notes=True)
    assert "comment notes" in rep.removed
    with pikepdf.open(tmp_path / "office.pdf") as out:
        assert [str(a.Subtype) for a in out.pages[0].obj.get("/Annots", [])] == ["/Link"]
    assert b"SECRETDOCCOMMENT" not in (tmp_path / "office.pdf").read_bytes()
    pipeline.clean_pdf(tmp_path / "in.pdf", tmp_path / "upload.pdf")
    with pikepdf.open(tmp_path / "upload.pdf") as out:
        assert len(out.pages[0].obj.Annots) == 2
