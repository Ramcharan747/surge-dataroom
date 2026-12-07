"""Duplicate uploads (migration 027) and the archive rule.

Before an upload the page asks which files are already in the room, byte for byte (the sha256 of the
file as sent, which is what file.sha256 holds for the current version), and which have the same name
in the folder they go to. The answer is read as the person asking: a file they cannot see is never
named, counted or hinted at, not even through the free name offered for "keep both". Staff get the
hash with the room's files, for the Duplicates list; nobody else does. Tests run in order.
"""
import hashlib
import io
import os
import re
import tarfile
import zipfile
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest

pytest.importorskip("trustmark")
from fastapi.testclient import TestClient  # noqa: E402

from dataroom.api import create_app  # noqa: E402
from dataroom.config import Settings  # noqa: E402
from dataroom.mailer import MemoryMailer  # noqa: E402
from dataroom.pipeline import ARCHIVE_REFUSED  # noqa: E402
from test_pipeline import make_pdf  # noqa: E402
from uploads import done  # noqa: E402

OWNER, APP, WORKER = (os.environ.get(k) for k in ("VDR_OWNER_DSN", "VDR_APP_DSN", "VDR_WORKER_DSN"))
pytestmark = pytest.mark.skipif(not (OWNER and APP and WORKER), reason="set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
HDR = {"x-requested-with": "dataroom"}
S = {}


def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


@pytest.fixture(scope="module")
def ctx(tmp_path_factory, services):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
    owner("insert into org (id, name, domain) values ('00000000-0000-4000-a000-000000000001', 'Surge Private Equity', 'surge.example')")
    owner("insert into account (email, name, org_id, is_staff, role) values ('jim@surge.example', 'Jim Bennett', '00000000-0000-4000-a000-000000000001', true, 'admin')")
    tmp = tmp_path_factory.mktemp("dups")
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False, convert_dir=str(services["spool"]))
    mailer = MemoryMailer()
    app = create_app(settings, mailer)
    yield SimpleNamespace(app=app, mailer=mailer, tmp=tmp, settings=settings, client=lambda: TestClient(app, headers=HDR))
    app.state.db.close()


def sign_in(ctx, email):
    c = ctx.client()
    c.post("/api/auth/start", json={"email": email})
    code = re.search(r"\b(\d{6})\b", [m for m in ctx.mailer.sent if m[0] == email][-1][2]).group(1)
    assert c.post("/api/auth/verify", json={"email": email, "code": code}).status_code == 200
    return c


def put(client, folder, name, data) -> dict:
    r = done(client, client.post(f"/api/folders/{folder}/files", files={"file": (name, data, "application/pdf")}))
    assert r["stage"] == "ready", r
    return r


def check(client, *items, room=None):
    r = client.post(f"/api/rooms/{room or S['room']}/uploads/check",
                    json={"items": [{"name": n, "folder_id": f, "sha256": h} for n, f, h in items]})
    assert r.status_code == 200, r.text
    return r.json()["items"]


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


_PDFS: dict[int, bytes] = {}


def pdf(ctx, pages: int) -> bytes:
    """One PDF per page count, made once (a PDF's /ID differs every time it is saved)."""
    if pages not in _PDFS:
        _PDFS[pages] = make_pdf(ctx.tmp / f"p{pages}.pdf", pages=pages).read_bytes()
    return _PDFS[pages]


def test_setup(ctx):
    jim = S["jim"] = sign_in(ctx, "jim@surge.example")
    S["room"] = jim.post("/api/rooms", json={"name": "Project Alder", "kind": "deal"}).json()["id"]
    S["other_room"] = jim.post("/api/rooms", json={"name": "Project Rowan", "kind": "deal"}).json()["id"]
    folders = {f["name"]: f["id"] for f in jim.get(f"/api/rooms/{S['room']}").json()["folders"]}
    S["fin"], S["legal"], S["inbox"] = folders["Financials"], folders["Legal"], folders["Seller uploads"]
    # Legal stays closed to lenders; a folder inside it is open to them, so its parent's name must never reach them
    S["side"] = jim.post(f"/api/rooms/{S['room']}/folders", json={"name": "Side letters", "parent_id": S["legal"]}).json()["id"]
    groups = {}
    for name in ("Lenders", "Seller", "Second seller"):
        groups[name] = jim.post(f"/api/rooms/{S['room']}/groups", json={"name": name, "days": 30, "requires_terms": False}).json()["id"]
    jim.put(f"/api/folders/{S['fin']}/perms/{groups['Lenders']}", json={"level": "view"})
    jim.put(f"/api/folders/{S['side']}/perms/{groups['Lenders']}", json={"level": "view"})
    jim.put(f"/api/folders/{S['inbox']}/perms/{groups['Seller']}", json={"level": "upload"})
    jim.put(f"/api/folders/{S['inbox']}/perms/{groups['Second seller']}", json={"level": "upload"})
    for email, g in (("jane@northgate.example", "Lenders"), ("tom@alder.example", "Seller"), ("ola@birchco.example", "Second seller")):
        jim.post(f"/api/groups/{groups[g]}/members", json={"email": email})
    S["jane"], S["tom"], S["ola"] = (sign_in(ctx, e) for e in ("jane@northgate.example", "tom@alder.example", "ola@birchco.example"))
    for who, g in (("jane", "Lenders"), ("tom", "Seller"), ("ola", "Second seller")):
        S[who].post(f"/api/groups/{groups[g]}/accept-terms")
    S["a"], S["b"] = pdf(ctx, 3), pdf(ctx, 4)
    assert S["a"] != S["b"]


def test_staff_are_told_an_identical_file_is_already_in_the_room_with_its_path(ctx):
    jim = S["jim"]
    model = put(jim, S["fin"], "Model.pdf", S["a"])
    S["model"] = model["id"]
    assert owner("select encode(sha256, 'hex') from file where id = %s", (model["id"],))[0][0] == sha(S["a"])   # the bytes as sent
    # the same bytes under another name, going to another folder
    got, = check(jim, ("Model copy.pdf", S["legal"], sha(S["a"])))
    assert [(x["id"], x["path"]) for x in got["same"]] == [(model["id"], "Financials / Model.pdf")]
    assert got["same_name"] is None and got["free_name"] == "Model copy.pdf"
    # other bytes: nothing, and no file sha at all (the browser could not work it out): nothing either
    assert check(jim, ("Other.pdf", S["legal"], sha(S["b"])), ("Other.pdf", S["legal"], None)) == [
        {"same": [], "same_name": None, "free_name": "Other.pdf"}] * 2


def test_the_same_name_in_the_folder_is_flagged_with_a_free_name_for_keep_both(ctx):
    jim = S["jim"]
    got, = check(jim, ("model.PDF", S["fin"], sha(S["b"])))                 # other bytes, same name in another case
    assert got["same"] == []
    assert got["same_name"] == {"id": S["model"], "name": "Model.pdf", "can_version": True}
    assert got["free_name"] == "model (1).PDF"
    put(jim, S["fin"], "Model (1).pdf", S["b"])
    assert check(jim, ("Model.pdf", S["fin"], None))[0]["free_name"] == "Model (2).pdf"
    # identical and the same name: one file, both ways
    got, = check(jim, ("Model.pdf", S["fin"], sha(S["a"])))
    assert [x["id"] for x in got["same"]] == [S["model"]] and got["same_name"]["id"] == S["model"]
    # the closest copy is named first: the same name in the same folder, before a newer copy elsewhere
    put(jim, S["legal"], "Model again.pdf", S["a"])
    got, = check(jim, ("Model.pdf", S["fin"], sha(S["a"])))
    assert [x["path"] for x in got["same"]] == ["Financials / Model.pdf", "Legal / Model again.pdf"]


def test_keep_both_is_logged_and_a_new_version_keeps_one_file(ctx):
    jim = S["jim"]
    r = jim.post(f"/api/folders/{S['fin']}/uploads", json={"name": "Model (2).pdf", "bytes": len(S["a"]), "duplicate_of": S["model"]}).json()
    jim.put(f"/api/uploads/{r['upload_id']}/parts/0", content=S["a"])
    jim.post(f"/api/uploads/{r['upload_id']}/complete")
    assert done(jim, r)["stage"] == "ready"
    S["model2"] = r["id"]
    logged = owner("select detail from audit where action = 'file.duplicate_kept'")
    assert [d[0]["same_as"] for d in logged] == [S["model"]] and logged[0][0]["file"] == r["id"]
    # "upload as new version": the same file gets version 2, no second file
    before = len(jim.get(f"/api/rooms/{S['room']}").json()["files"])
    v = jim.post(f"/api/files/{S['model']}/uploads", json={"name": "Model.pdf", "bytes": len(S["b"])}).json()
    jim.put(f"/api/uploads/{v['upload_id']}/parts/0", content=S["b"])
    jim.post(f"/api/uploads/{v['upload_id']}/complete")
    assert done(jim, v)["version"] == 2
    assert len(jim.get(f"/api/rooms/{S['room']}").json()["files"]) == before
    # the comparison is with each file's current version: Model.pdf is now the b bytes
    ids = [x["id"] for x in check(jim, ("x.pdf", S["legal"], sha(S["a"])))[0]["same"]]
    assert S["model2"] in ids and S["model"] not in ids


def test_staff_get_groups_of_identical_files_and_nobody_else_gets_a_hash(ctx):
    jim, jane = S["jim"], S["jane"]
    files = jim.get(f"/api/rooms/{S['room']}").json()["files"]
    groups = {}
    for f in files:
        groups.setdefault(f["sha256"], []).append(f["name"])
    assert sorted(groups[sha(S["b"])]) == ["Model (1).pdf", "Model.pdf"]
    jim.post(f"/api/files/{S['model']}/publish")
    seen = jane.get(f"/api/rooms/{S['room']}").json()["files"]
    assert [f["name"] for f in seen] == ["Model.pdf"] and all(f["sha256"] is None for f in seen)


def test_outside_people_never_hear_of_files_they_cannot_see(ctx):
    jim, jane = S["jim"], S["jane"]
    # Model (1).pdf (unpublished) and Model (2).pdf (unpublished) are in Financials; Model.pdf is published
    got, = check(jane, ("Mine.pdf", S["fin"], sha(S["a"])))
    assert got == {"same": [], "same_name": None, "free_name": "Mine.pdf"}       # only unpublished copies have these bytes
    got, = check(jane, ("Model (1).pdf", S["fin"], sha(S["b"])))
    assert [x["id"] for x in got["same"]] == [S["model"]]                         # the published one, which she can open
    assert got["same_name"] is None and got["free_name"] == "Model (1).pdf"       # the unpublished namesake is not hinted at
    # a published file in a folder closed to her: nothing at all
    secret = put(jim, S["legal"], "Term sheet.pdf", pdf(ctx, 5))
    jim.post(f"/api/files/{secret['id']}/publish")
    assert check(jane, ("Term sheet.pdf", S["fin"], sha(pdf(ctx, 5))))[0]["same"] == []
    # a folder she can see inside one she cannot: the path starts at the folder she can see
    side = put(jim, S["side"], "Letter.pdf", pdf(ctx, 6))
    jim.post(f"/api/files/{side['id']}/publish")
    got, = check(jane, ("Letter.pdf", S["fin"], sha(pdf(ctx, 6))))
    assert [x["path"] for x in got["same"]] == ["Side letters / Letter.pdf"]
    assert "Legal" not in str(got)
    # staff see the whole path
    assert check(jim, ("Letter.pdf", S["fin"], sha(pdf(ctx, 6))))[0]["same"][0]["path"] == "Legal / Side letters / Letter.pdf"
    # a file held for its virus scan is out of her reach, so out of the answer too
    owner("update file_gate set scan = 'not_scanned' where file_id = %s", (S["model"],))
    assert check(jane, ("Model (1).pdf", S["fin"], sha(S["b"])))[0]["same"] == []
    owner("update file_gate set scan = 'clean' where file_id = %s", (S["model"],))
    # another room, or a room she is not in: not found, as if it did not exist
    assert jane.post(f"/api/rooms/{S['other_room']}/uploads/check", json={"items": []}).status_code == 404


def test_upload_only_people_see_only_their_own_uploads_in_the_answer(ctx):
    tom, ola = S["tom"], S["ola"]
    data = pdf(ctx, 7)
    r = put(tom, S["inbox"], "Accounts.pdf", data)
    got, = check(tom, ("Accounts.pdf", S["inbox"], sha(data)))
    assert [x["id"] for x in got["same"]] == [r["id"]] and got["same_name"]["id"] == r["id"]
    assert got["same"][0]["path"] == "Seller uploads / Accounts.pdf"
    # another firm sending the same file, under the same name, to the same folder: no hint of any kind
    got, = check(ola, ("Accounts.pdf", S["inbox"], sha(data)))
    assert got == {"same": [], "same_name": None, "free_name": "Accounts.pdf"}
    # nor of staff files, published or not, by bytes
    assert check(ola, ("x.pdf", S["inbox"], sha(S["b"])))[0]["same"] == []
    # claiming to keep both with a file they cannot see records nothing about that file
    before = owner("select count(*) from audit where action = 'file.duplicate_kept'")[0][0]
    b = ola.post(f"/api/folders/{S['inbox']}/uploads", json={"name": "Accounts.pdf", "bytes": len(data), "duplicate_of": r["id"]})
    assert b.status_code == 200
    assert owner("select count(*) from audit where action = 'file.duplicate_kept'")[0][0] == before
    ola.delete(f"/api/uploads/{b.json()['upload_id']}")


# ------------------------------------------------------------------------------ archives (Ram, 13 Nov 2026)
def zip_bytes(**parts) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for k, v in parts.items():
            z.writestr(k, v)
    return buf.getvalue()


def test_archives_are_refused_by_name_before_any_byte_is_sent(ctx):
    jim, tom = S["jim"], S["tom"]
    for name in ("Data room.zip", "Backup.tar.gz", "photos.7z", "old.RAR", "logs.tgz", "dump.tar", "x.bz2", "y.xz"):
        for who, folder in ((jim, S["fin"]), (tom, S["inbox"])):
            r = who.post(f"/api/folders/{folder}/uploads", json={"name": name, "bytes": 100})
            assert r.status_code == 400 and r.json()["detail"] == ARCHIVE_REFUSED, name
    assert "—" not in ARCHIVE_REFUSED
    # in a folder upload each file is its own request: the archive is refused, the rest go
    ok = jim.post(f"/api/folders/{S['fin']}/uploads", json={"name": "Notes.pdf", "bytes": 100})
    assert ok.status_code == 200
    jim.delete(f"/api/uploads/{ok.json()['upload_id']}")


def test_a_renamed_archive_is_held_for_what_it_is(ctx):
    jim = S["jim"]
    tgz = io.BytesIO()
    with tarfile.open(fileobj=tgz, mode="w:gz") as t:
        info = tarfile.TarInfo("a.pdf")
        info.size = len(S["a"])
        t.addfile(info, io.BytesIO(S["a"]))
    for name, data in (("Report.pdf", zip_bytes(**{"a.pdf": S["a"]})), ("Figures.csv", tgz.getvalue()),
                       ("Memo.docx", zip_bytes(**{"memo.txt": "hello"}))):
        r = done(jim, jim.post(f"/api/folders/{S['fin']}/files", files={"file": (name, data, "application/octet-stream")}))
        assert (r["stage"], r["reason"]) == ("held", ARCHIVE_REFUSED), name
