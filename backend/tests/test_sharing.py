"""Uploads of every type through the API, and per-file sharing decided by the database.

As in test_api.py, the whole product is used as real people would: Surge staff, lenders from
two firms, a co-investor and a seller. Tests run in order and build on each other.
"""
import os
import re
import shutil
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest

pytest.importorskip("trustmark")
from fastapi.testclient import TestClient  # noqa: E402

import samples  # noqa: E402
from dataroom import convert, worker  # noqa: E402
from uploads import done, settle  # noqa: E402
from dataroom.api import create_app  # noqa: E402
from dataroom.config import Settings  # noqa: E402
from dataroom.crypto import Master, decrypt_bytes  # noqa: E402
from dataroom.mailer import MemoryMailer  # noqa: E402
from test_pipeline import make_pdf  # noqa: E402

OWNER, APP, WORKER = (os.environ.get(k) for k in ("VDR_OWNER_DSN", "VDR_APP_DSN", "VDR_WORKER_DSN"))
pytestmark = pytest.mark.skipif(not (OWNER and APP and WORKER and shutil.which("soffice")),
                                reason="set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN, and install LibreOffice")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
HDR = {"x-requested-with": "dataroom"}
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
    owner("insert into account (email, name, org_id, is_staff) values ('amy@surge.example', 'Amy Chen', '00000000-0000-4000-a000-000000000001', true)")
    tmp = tmp_path_factory.mktemp("sharing")
    spool, stop = tmp / "spool", threading.Event()
    t = threading.Thread(target=convert.serve, args=(spool, 2, stop), daemon=True)
    t.start()
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False, convert_dir=str(spool))
    mailer = MemoryMailer()
    app = create_app(settings, mailer)
    for _ in range(300):
        if (spool / ".alive").exists():
            break
        time.sleep(0.1)
    x = SimpleNamespace(app=app, mailer=mailer, settings=settings, tmp=tmp, samples=samples.office_samples(tmp / "s") | samples.image_samples(tmp / "s"),
                        client=lambda: TestClient(app, headers=HDR))
    yield x
    stop.set()
    app.state.db.close()


def sign_in(ctx, email):
    c = ctx.client()
    c.post("/api/auth/start", json={"email": email})
    code = re.search(r"\b(\d{6})\b", [m for m in ctx.mailer.sent if m[0] == email][-1][2]).group(1)
    assert c.post("/api/auth/verify", json={"email": email, "code": code}).status_code == 200
    return c


def run_worker(ctx):
    while worker.run_once(WORKER, ctx.app.state.store, Master(ctx.settings.master_key), ctx.settings.mark_key):
        pass


def names(client, room=None):
    r = client.get(f"/api/rooms/{room or S['room']}").json()
    folders = {f["id"]: f["name"] for f in r["folders"]}
    return {f["name"]: folders.get(f["folder_id"]) for f in r["files"]}


def upload(client, folder, path, name=None):
    return done(client, client.post(f"/api/folders/{folder}/files", files={"file": (name or path.name, path.read_bytes(), "application/octet-stream")}))


# ------------------------------------------------------------------ setup
def test_setup_room_people_and_files(ctx):
    jim = S["jim"] = sign_in(ctx, "jim@surge.example")
    S["room"] = jim.post("/api/rooms", json={"name": "Project Willow", "kind": "deal"}).json()["id"]
    S["other_room"] = jim.post("/api/rooms", json={"name": "Project Harbor", "kind": "deal"}).json()["id"]
    r = jim.get(f"/api/rooms/{S['room']}").json()
    S["f"] = {f["name"]: f["id"] for f in r["folders"]}
    for g in ("Lenders", "Co-investors", "Seller"):
        S[g] = jim.post(f"/api/rooms/{S['room']}/groups", json={"name": g, "days": 30}).json()["id"]
        jim.patch(f"/api/groups/{S[g]}", json={"can_ask": True})
    S["Harbor lenders"] = jim.post(f"/api/rooms/{S['other_room']}/groups", json={"name": "Harbor lenders"}).json()["id"]
    jim.put(f"/api/folders/{S['f']['Financials']}/perms/{S['Lenders']}", json={"level": "view"})
    jim.put(f"/api/folders/{S['f']['Seller uploads']}/perms/{S['Seller']}", json={"level": "upload"})
    people = [("jane@northgate.example", "Lenders"), ("priya@harborridge.example", "Lenders"),
              ("daniel@tessellate.example", "Co-investors"), ("tom@willowmech.example", "Seller"),
              ("owen@elsewhere.example", "Harbor lenders")]
    for email, g in people:
        jim.post(f"/api/groups/{S[g]}/members", json={"email": email})
    for email, _ in people:
        k = email.split("@")[0]
        S[k] = sign_in(ctx, email)
        for inv in S[k].get("/api/me").json()["invitations"]:
            S[k].post(f"/api/groups/{inv['group_id']}/accept-terms")
    S["acc"] = {p["email"].split("@")[0]: p for p in jim.get(f"/api/rooms/{S['room']}/people").json()}
    S["acc_ids"] = {k: str(owner("select id from account where email = %s", (v["email"],))[0][0]) for k, v in S["acc"].items()}
    S["owen_id"] = str(owner("select id from account where email = 'owen@elsewhere.example'")[0][0])


# ------------------------------------------------------------------ every type through the API
def test_office_files_and_images_upload_as_pages_with_the_original_kept(ctx):
    jim, fin = S["jim"], S["f"]["Financials"]
    got = {}
    for ext in ("docx", "xlsx", "pptx", "odt", "rtf", "csv", "md", "jpg"):
        up = upload(jim, fin, ctx.samples[ext], f"Willow {ext}.{ext}")
        assert up["status"] == "unpublished" and up["converted"] and up["kind"] == ext and up["pages"] >= 1, up
        got[ext] = up["id"]
    S["docx"], S["xlsx"] = got["docx"], got["xlsx"]
    row = owner("""select o.storage_key, o.wrapped_key, o.aad, o.kind, o.bytes, fv.storage_key, f.check_report
                   from file_original o join file_version fv using (file_id, version) join file f on f.id = o.file_id where f.id = %s""", (got["docx"],))[0]
    key, wrapped, aad, kind, size, pdf_key, report = row
    assert key.startswith(f"files/{got['docx']}/original/") and key.endswith(".docx") and pdf_key != key
    assert (kind, size) == ("docx", ctx.samples["docx"].stat().st_size)
    store, master = ctx.app.state.store, Master(ctx.settings.master_key)
    assert decrypt_bytes(store.get(key), master, bytes(wrapped), aad) == ctx.samples["docx"].read_bytes()   # exactly what was sent
    assert decrypt_bytes(store.get(pdf_key), master, bytes(owner("select wrapped_key from file_version where file_id = %s", (got["docx"],))[0][0]),
                         owner("select aad from file_version where file_id = %s", (got["docx"],))[0][0]).startswith(b"%PDF")
    assert report["kind"] == "docx" and report["converted"] and report["label"] == "Word document"
    stored = b"".join(p.read_bytes() for p in (ctx.tmp / "store").rglob("*") if p.is_file())
    for needle in (b"word/document.xml", b"Information Memorandum", b"%PDF", b"Phone maker"):
        assert needle not in stored, needle                         # only ciphertext on disk, originals included
    bad = upload(jim, fin, ctx.samples["jpg"], "Payroll.docx")
    assert bad["status"] == "blocked" and "not a real DOCX" in bad["reason"]
    assert owner("select count(*) from file_version where file_id = %s", (bad["id"],))[0][0] == 0   # nothing kept of a blocked file


def test_a_new_version_can_be_another_type_and_keeps_its_own_original(ctx):
    jim = S["jim"]
    v2 = done(jim, jim.post(f"/api/files/{S['docx']}/versions", files={"file": ("memo v2.pdf", make_pdf(ctx.tmp / "v2.pdf", pages=2).read_bytes(), "application/pdf")}))
    assert v2["version"] == 2 and v2["kind"] == "pdf" and not v2["converted"]
    v3 = done(jim, jim.post(f"/api/files/{S['docx']}/versions", files={"file": ("memo v3.rtf", ctx.samples["rtf"].read_bytes(), "application/rtf")}))
    assert v3["version"] == 3 and v3["kind"] == "rtf" and v3["converted"]
    jim.post(f"/api/files/{S['docx']}/publish")
    red = jim.post(f"/api/files/{S['docx']}/redact", json={"boxes": [{"page": 1, "x": .1, "y": .1, "w": .3, "h": .05}]}).json()
    assert red.get("version") == 4, red
    rows = owner("select version, kind from file_original where file_id = %s order by version", (S["docx"],))
    assert rows == [(1, "docx"), (2, "pdf"), (3, "rtf")]   # every upload keeps its original (020); a redaction is made from a PDF


def test_an_outside_uploader_sends_a_photo_and_its_original_is_kept(ctx):
    tom = S["tom"]
    up = upload(tom, S["f"]["Seller uploads"], ctx.samples["jpg"], "site photo.jpg")
    assert up["status"] == "review" and up["kind"] == "jpg"
    assert owner("select kind from file_original where file_id = %s", (up["id"],)) == [("jpg",)]
    with psycopg.connect(APP) as c:                                   # he cannot record an original for anything else
        c.execute("set search_path = vdr, public")
        c.execute("select set_config('vdr.account_id', %s, true)", (S["acc_ids"]["tom"],))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("select set_original(%s, 1, 'pdf', 'x', '\\x00', 'x', 1, '\\x00')", (S["docx"],))


# ------------------------------------------------------------------ per-file sharing
def test_files_inherit_their_folder_until_told_otherwise(ctx):
    jim, fin = S["jim"], S["f"]["Financials"]
    for name, folder in [("CIM.pdf", fin), ("QoE.pdf", fin), ("NDA.pdf", S["f"]["Legal"])]:
        S[name] = upload(jim, folder, make_pdf(ctx.tmp / name, pages=2))["id"]
        assert jim.post(f"/api/files/{S[name]}/publish").status_code == 200
    run_worker(ctx)
    assert {"CIM.pdf", "QoE.pdf"} <= set(names(S["jane"])) and "NDA.pdf" not in names(S["jane"])
    assert names(S["daniel"]) == {}
    share = jim.get(f"/api/files/{S['CIM.pdf']}/share").json()
    assert share["entries"] == [] and not share["settings"]["restricted"]
    lenders = next(g for g in share["groups"] if g["name"] == "Lenders")
    assert (lenders["folder_level"], lenders["level"]) == ("view", "view")
    people = {p["email"]: p for p in share["people"]}
    assert people["jane@northgate.example"]["level"] == "view" and people["daniel@tessellate.example"]["level"] is None
    room = jim.get(f"/api/rooms/{S['room']}").json()
    cim = next(f for f in room["files"] if f["id"] == S["CIM.pdf"])
    assert not cim["sharing"]["own"] and [g["id"] for g in cim["sharing"]["groups"]] == [S["Lenders"]]


def test_add_one_person_to_one_file_without_revealing_its_folder(ctx):
    jim, daniel = S["jim"], S["daniel"]
    assert jim.put(f"/api/files/{S['NDA.pdf']}/share/people/{S['acc_ids']['daniel']}", json={"level": "view"}).status_code == 200
    r = daniel.get(f"/api/rooms/{S['room']}").json()
    assert [f["name"] for f in r["folders"]] == ["Shared with you"]            # not "Legal"
    assert "Legal" not in str(r)
    assert [(f["name"], f["my_level"]) for f in r["files"]] == [("NDA.pdf", "view")]
    S["daniel_nda"] = daniel.post(f"/api/files/{S['NDA.pdf']}/open").json()
    run_worker(ctx)
    assert daniel.get(f"/api/sessions/{S['daniel_nda']['session_id']}/pages/1").status_code == 200
    assert "NDA.pdf" not in names(S["jane"])                                 # nobody else got it
    room = jim.get(f"/api/rooms/{S['room']}").json()
    nda = next(f for f in room["files"] if f["id"] == S["NDA.pdf"])
    assert nda["sharing"]["own"] and nda["sharing"]["people"] == 1


def test_add_a_group_to_one_file(ctx):
    jim = S["jim"]
    assert jim.put(f"/api/files/{S['CIM.pdf']}/share/groups/{S['Co-investors']}", json={"level": "view"}).status_code == 200
    assert names(S["daniel"]) == {"NDA.pdf": "Shared with you", "CIM.pdf": "Shared with you"}
    preview = jim.get(f"/api/groups/{S['Co-investors']}/preview").json()
    assert [f["name"] for f in preview["files"]] == ["CIM.pdf"] and [f["name"] for f in preview["folders"]] == ["Shared with you"]


def test_hide_a_file_from_a_group_even_though_the_folder_is_shared(ctx):
    jim, jane, priya = S["jim"], S["jane"], S["priya"]
    v = jane.post(f"/api/files/{S['QoE.pdf']}/open").json()
    run_worker(ctx)
    assert jane.get(f"/api/sessions/{v['session_id']}/pages/1").status_code == 200
    assert jim.put(f"/api/files/{S['QoE.pdf']}/share/groups/{S['Lenders']}", json={"hidden": True}).status_code == 200
    assert "QoE.pdf" not in names(jane) and "QoE.pdf" not in names(priya)
    assert jane.get(f"/api/sessions/{v['session_id']}/pages/2").status_code == 404   # cut off mid-document
    assert jane.post(f"/api/files/{S['QoE.pdf']}/open").status_code == 403
    # ...and one person in that group can still be added back by name
    jim.put(f"/api/files/{S['QoE.pdf']}/share/people/{S['acc_ids']['jane']}", json={"level": "view"})
    assert "QoE.pdf" in names(jane) and "QoE.pdf" not in names(priya)
    assert jane.get(f"/api/sessions/{v['session_id']}/pages/2").status_code == 200
    people = {p["email"]: p for p in jim.get(f"/api/files/{S['QoE.pdf']}/share").json()["people"]}
    assert (people["jane@northgate.example"]["level"], people["jane@northgate.example"]["by_name"]) == ("view", True)
    assert people["priya@harborridge.example"]["level"] is None
    preview = jim.get(f"/api/groups/{S['Lenders']}/preview").json()
    assert "QoE.pdf" not in [f["name"] for f in preview["files"]]


def test_hide_a_file_from_one_person(ctx):
    jim, jane = S["jim"], S["jane"]
    jim.put(f"/api/files/{S['CIM.pdf']}/share/people/{S['acc_ids']['jane']}", json={"hidden": True})
    assert "CIM.pdf" not in names(jane) and "CIM.pdf" in names(S["priya"])
    jim.delete(f"/api/files/{S['CIM.pdf']}/share/people/{S['acc_ids']['jane']}")
    assert "CIM.pdf" in names(jane)


def test_restrict_a_file_to_fewer_people_than_its_folder(ctx):
    jim = S["jim"]
    assert jim.patch(f"/api/files/{S['CIM.pdf']}/share", json={"restricted": True}).status_code == 200
    assert "CIM.pdf" not in names(S["jane"]) and "CIM.pdf" not in names(S["priya"])   # the folder no longer counts
    assert "CIM.pdf" in names(S["daniel"])                                            # the group added on the file still does
    jim.put(f"/api/files/{S['CIM.pdf']}/share/people/{S['acc_ids']['priya']}", json={"level": "view"})
    assert "CIM.pdf" in names(S["priya"]) and "CIM.pdf" not in names(S["jane"])
    jim.patch(f"/api/files/{S['CIM.pdf']}/share", json={"restricted": False})
    assert "CIM.pdf" in names(S["jane"])


def test_end_access_to_one_file_on_a_date(ctx):
    jim, daniel, sid = S["jim"], S["daniel"], S["daniel_nda"]["session_id"]
    soon = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()
    jim.patch(f"/api/files/{S['NDA.pdf']}/share", json={"access_ends_at": soon})
    assert "NDA.pdf" in names(daniel)
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    jim.patch(f"/api/files/{S['NDA.pdf']}/share", json={"access_ends_at": past})
    assert "NDA.pdf" not in names(daniel)
    assert daniel.get(f"/api/sessions/{sid}/pages/1").status_code == 404
    jim.patch(f"/api/files/{S['NDA.pdf']}/share", json={"access_ends_at": None})
    assert "NDA.pdf" in names(daniel)
    # one grant can end on its own date too
    jim.put(f"/api/files/{S['NDA.pdf']}/share/people/{S['acc_ids']['daniel']}", json={"level": "view", "ends_at": past})
    assert "NDA.pdf" not in names(daniel)
    jim.put(f"/api/files/{S['NDA.pdf']}/share/people/{S['acc_ids']['daniel']}", json={"level": "view", "ends_at": soon})
    assert "NDA.pdf" in names(daniel)


def test_questions_can_be_switched_off_on_one_file(ctx):
    jim, jane, room = S["jim"], S["jane"], S["room"]
    t = jane.post(f"/api/rooms/{room}/threads", json={"body": "Is FY2024 audited?", "file_id": S["CIM.pdf"]})
    assert t.status_code == 200
    jim.patch(f"/api/files/{S['CIM.pdf']}/share", json={"questions": False})
    cim = next(f for f in jane.get(f"/api/rooms/{room}").json()["files"] if f["id"] == S["CIM.pdf"])
    assert cim["questions"] is False
    assert jane.post(f"/api/rooms/{room}/threads", json={"body": "Another?", "file_id": S["CIM.pdf"]}).status_code == 403
    assert jane.post(f"/api/threads/{t.json()['id']}/comments", json={"body": "Following up"}).status_code == 403
    assert jane.post(f"/api/rooms/{room}/threads", json={"body": "General question"}).status_code == 200   # the room itself is unaffected
    assert jim.post(f"/api/threads/{t.json()['id']}/comments", json={"body": "Yes, by KPMG."}).status_code == 200   # Surge can still answer
    assert [c["body"] for c in [x for x in jane.get(f"/api/rooms/{room}/threads?file_id={S['CIM.pdf']}").json()][0]["comments"]] == \
        ["Is FY2024 audited?", "Yes, by KPMG."]                                       # and she still reads the answer
    jim.patch(f"/api/files/{S['CIM.pdf']}/share", json={"questions": True})
    assert jane.post(f"/api/threads/{t.json()['id']}/comments", json={"body": "Thanks"}).status_code == 200


def test_surge_is_told_when_someone_opens_a_file(ctx):
    jim, daniel = S["jim"], S["daniel"]
    jim.patch(f"/api/files/{S['CIM.pdf']}/share", json={"notify_on_open": True})
    st = jim.get(f"/api/files/{S['CIM.pdf']}/share").json()["settings"]
    assert st["notify_on_open"] and st["notify_name"] == "Jim Bennett" and st["notify_me"]
    before = len(ctx.mailer.sent)
    daniel.post(f"/api/files/{S['CIM.pdf']}/open")
    sent = ctx.mailer.sent[before:]
    assert [m[0] for m in sent] == ["jim@surge.example"] and "Daniel" in sent[0][1] and "CIM.pdf" in sent[0][1]
    assert "Tessellate" in sent[0][2] and "Project Willow" in sent[0][2]
    daniel.post(f"/api/files/{S['CIM.pdf']}/open")
    jim.post(f"/api/files/{S['CIM.pdf']}/open")
    assert len(ctx.mailer.sent) == before + 1                     # once per person per 12 hours; staff opening is not news
    S["jane"].post(f"/api/files/{S['CIM.pdf']}/open")
    assert len(ctx.mailer.sent) == before + 2
    jim.patch(f"/api/files/{S['CIM.pdf']}/share", json={"notify_on_open": False})
    S["priya"].post(f"/api/files/{S['CIM.pdf']}/open")
    assert len(ctx.mailer.sent) == before + 2


def test_sharing_is_refused_for_strangers_bad_levels_and_outsiders(ctx):
    jim, jane = S["jim"], S["jane"]
    url = f"/api/files/{S['CIM.pdf']}/share"
    assert jim.put(f"{url}/people/{S['owen_id']}", json={"level": "view"}).status_code == 404        # not in this room
    assert jim.put(f"{url}/groups/{S['Harbor lenders']}", json={"level": "view"}).status_code == 404  # another deal's group
    assert jim.put(f"{url}/groups/{S['Lenders']}", json={"level": "upload"}).status_code == 400
    assert jim.put(f"{url}/groups/{S['Lenders']}", json={"level": "view", "hidden": True}).status_code == 400
    assert jim.put(f"{url}/teams/{S['Lenders']}", json={"level": "view"}).status_code == 404
    for call in (lambda: jane.get(url), lambda: jane.patch(url, json={"restricted": True}),
                 lambda: jane.put(f"{url}/people/{S['acc_ids']['jane']}", json={"level": "download_original"}),
                 lambda: jane.delete(f"{url}/groups/{S['Lenders']}")):
        assert call().status_code == 403
    with psycopg.connect(APP) as c:                                # the database itself refuses, whatever the API does
        c.execute("set search_path = vdr, public")
        c.execute("select set_config('vdr.account_id', %s, true)", (S["acc_ids"]["jane"],))
        assert c.execute("select count(*) from file_perm").fetchone()[0] == 0
        assert c.execute("select count(*) from file_setting").fetchone()[0] == 0
        assert c.execute("select count(*) from file_people(%s)", (S["CIM.pdf"],)).fetchone()[0] == 0
        assert c.execute("select file_group_level(%s, %s)", (S["CIM.pdf"], S["Lenders"])).fetchone()[0] is None
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("insert into file_perm (file_id, account_id, level) values (%s, %s, 'view')", (S["QoE.pdf"], S["acc_ids"]["jane"]))
    with psycopg.connect(APP) as c:
        c.execute("set search_path = vdr, public")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("select file_level_core(%s, %s, '{}')", (S["CIM.pdf"], S["acc_ids"]["jane"]))
    with psycopg.connect(OWNER, autocommit=True) as c:             # even the owner cannot point a file at a stranger
        c.execute("set search_path = vdr, public")
        with pytest.raises(psycopg.errors.InvalidParameterValue):
            c.execute("insert into file_perm (file_id, account_id, level) values (%s, %s, 'view')", (S["CIM.pdf"], S["owen_id"]))


def test_unpublished_files_stay_invisible_whatever_the_sharing(ctx):
    jim = S["jim"]
    jim.post(f"/api/files/{S['NDA.pdf']}/unpublish")
    assert "NDA.pdf" not in names(S["daniel"])
    people = {p["email"]: p for p in jim.get(f"/api/files/{S['NDA.pdf']}/share").json()["people"]}
    assert people["daniel@tessellate.example"]["level"] == "view"       # what he gets once it is published
    jim.post(f"/api/files/{S['NDA.pdf']}/publish")


def test_people_not_yet_in_the_room_show_what_they_would_get(ctx):
    jim = S["jim"]
    jim.post(f"/api/groups/{S['Lenders']}/members", json={"email": "new@lender.example"})
    people = {p["email"]: p for p in jim.get(f"/api/files/{S['CIM.pdf']}/share").json()["people"]}
    new = people["new@lender.example"]
    assert (new["member_status"], new["level"], new["would_have"]) == ("invited", None, "view")


def test_every_sharing_change_is_in_the_activity_log(ctx):
    acts = [a for a in S["jim"].get(f"/api/rooms/{S['room']}/activity").json() if a["action"].startswith("access.file")]
    kinds = {a["action"] for a in acts}
    assert kinds == {"access.file", "access.file_settings"}
    assert any(a["detail"].get("hidden") for a in acts) and any(a["detail"].get("removed") for a in acts)
    assert any(a["detail"].get("restricted") is True for a in acts)
    assert any(a["action"] == "file.open_notified" for a in S["jim"].get(f"/api/rooms/{S['room']}/activity").json())
    assert owner("select audit_verify()")[0][0] == 0
