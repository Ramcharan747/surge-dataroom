"""The PDF box editor's routes (pdfedit_api.py, package T): who may use them, what they answer, that only
page images and block text leave the server, preview, undo as a shorter list, save as a new version and a
stale save. Written to the engine interface (BOXEDIT_API.md version 1), so it runs on package S's engine
when that is merged and on the stand-in (boxedit_standin.py) until then.

People: Jim (Surge, Admin), Rita (Surge, Read only), Jane (lender in the room)."""
import os
import re
from pathlib import Path
from types import SimpleNamespace

import pikepdf
import psycopg
import pypdfium2 as pdfium
import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("VDR_BOXEDIT_STANDIN", "1")     # used only while dataroom.boxedit (package S) is not here

from dataroom import pdfedit_api  # noqa: E402
from dataroom.api import create_app  # noqa: E402
from dataroom.config import Settings  # noqa: E402
from dataroom.crypto import Master, decrypt_bytes  # noqa: E402
from dataroom.mailer import MemoryMailer  # noqa: E402
from uploads import settle  # noqa: E402

OWNER, APP, WORKER = (os.environ.get(k) for k in ("VDR_OWNER_DSN", "VDR_APP_DSN", "VDR_WORKER_DSN"))
pytestmark = pytest.mark.skipif(not (OWNER and APP and WORKER), reason="set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
HDR = {"x-requested-with": "dataroom"}
GATE = ("scan", "check", "convert")
S: dict = {}
PARA = ["Willow Packaging makes moulded fibre trays and food-service",
        "containers for UK grocers and caterers. It runs two plants",
        "and employs 312 people across Leeds and Wakefield."]


def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


def memo_pdf(path: Path) -> Path:
    """Two pages: a heading and a three-line paragraph (Helvetica 11 on a 14 pt pitch), then a line."""
    pdf = pikepdf.Pdf.new()
    font = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica))
    bold = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name("/Helvetica-Bold")))
    body = "BT /F2 18 Tf 1 0 0 1 72 720 Tm (Business overview) Tj ET "
    body += "BT /F1 11 Tf " + "".join(f"1 0 0 1 72 {690 - 14 * i} Tm ({t}) Tj " for i, t in enumerate(PARA)) + "ET"
    for content in (body, "BT /F1 11 Tf 1 0 0 1 72 700 Tm (Second page line.) Tj ET"):
        pdf.pages.append(pikepdf.Page(pikepdf.Dictionary(
            Type=pikepdf.Name.Page, MediaBox=[0, 0, 612, 792],
            Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font, F2=bold)), Contents=pdf.make_stream(content.encode()))))
    pdf.save(path)
    return path


@pytest.fixture(scope="module")
def ctx(tmp_path_factory, services):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
    org = "00000000-0000-4000-a000-000000000001"
    owner("insert into org (id, name, domain) values (%s, 'Surge Private Equity', 'surge.example')", (org,))
    owner("insert into account (email, name, org_id, is_staff) values ('jim@surge.example', 'Jim Bennett', %s, true)", (org,))
    owner("insert into account (email, name, org_id, is_staff, role) values ('rita@surge.example', 'Rita Read', %s, true, 'read_only')", (org,))
    tmp = tmp_path_factory.mktemp("boxedit")
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False, convert_dir=str(services["spool"]))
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


def readers_pdf(ctx, fid) -> bytes:
    row = owner("""select fv.storage_key, fv.wrapped_key, fv.aad from file_version fv
                   join file f on f.id = fv.file_id and f.version = fv.version where f.id = %s""", (fid,))[0]
    return decrypt_bytes(ctx.app.state.store.get(row[0]), Master(ctx.settings.master_key), bytes(row[1]), row[2])


def text_of(data: bytes) -> str:
    doc = pdfium.PdfDocument(data)
    try:
        return "\n".join(doc[i].get_textpage().get_text_range() for i in range(len(doc)))
    finally:
        doc.close()


def para_block(blocks: dict) -> dict:
    return next(b for b in blocks["blocks"] if "Willow" in b["text"])


def test_setup(ctx):
    assert "dataroom.pdfedit_api.mount" in ctx.app.state.mounted
    jim = S["jim"] = sign_in(ctx, "jim@surge.example")
    S["room"] = jim.post("/api/rooms", json={"name": "Project Willow", "kind": "deal"}).json()["id"]
    r = jim.get(f"/api/rooms/{S['room']}").json()
    S["fin"] = next(f["id"] for f in r["folders"] if f["name"] == "Financials")
    g = jim.post(f"/api/rooms/{S['room']}/groups", json={"name": "Lenders", "days": 30, "requires_terms": False}).json()["id"]
    jim.put(f"/api/folders/{S['fin']}/perms/{g}", json={"level": "view"})
    jim.post(f"/api/groups/{g}/members", json={"email": "jane@northgate.example"})
    S["jane"] = sign_in(ctx, "jane@northgate.example")
    S["jane"].post(f"/api/groups/{g}/accept-terms")
    S["rita"] = sign_in(ctx, "rita@surge.example")
    path = memo_pdf(ctx.tmp / "memo.pdf")
    up = jim.post(f"/api/folders/{S['fin']}/files", files={"file": ("Willow memo.pdf", path.read_bytes(), "application/pdf")}).json()
    settle(ctx.app, GATE)
    assert jim.get(f"/api/uploads/{up['upload_id']}").json()["stage"] == "ready"
    jim.post(f"/api/files/{up['id']}/publish")
    S["fid"] = up["id"]


def test_open_gives_sizes_versions_and_the_first_pages_blocks(ctx):
    o = S["jim"].get(f"/api/files/{S['fid']}/boxedit").json()
    assert o["version"] == 1 and o["base_version"] == 1 and o["pages"] == 2 and o["ops"] == []
    assert o["sizes"] == [[612.0, 792.0], [612.0, 792.0]] and o["name"] == "Willow memo.pdf"
    b = para_block(o["blocks"]["1"])
    assert b["text"].startswith("Willow Packaging") and "312 people" in b["text"]
    l, bo, r, t = b["box"]
    assert 70 < l < 74 and bo < 662 < t and 0 < b["view"][0] < b["view"][2] < 1 and 0 < b["view"][1] < b["view"][3] < 1
    assert b["runs"] and b["size"] == pytest.approx(11, abs=0.1)
    S["open"] = o
    assert S["jim"].get(f"/api/files/{S['fid']}/boxedit/blocks/2", params={"base": 1}).json()["blocks"][0]["text"] == "Second page line."


def test_only_staff_with_edit_reach_it(ctx):
    fid = S["fid"]
    for who in ("jane", "rita"):
        c = S[who]
        assert c.get(f"/api/files/{fid}/boxedit").status_code == 403
        assert c.get(f"/api/files/{fid}/boxedit/page/1", params={"base": 1}).status_code == 403
        assert c.get(f"/api/files/{fid}/boxedit/blocks/1", params={"base": 1}).status_code == 403
        assert c.post(f"/api/files/{fid}/boxedit/preview", json={"base_version": 1, "page": 1, "ops": []}).status_code == 403
        assert c.post(f"/api/files/{fid}/boxedit/save", json={"base_version": 1, "version": 1, "ops": [{"op": "delete", "block": "1:0:x"}]}).status_code == 403
        assert c.post(f"/api/files/{fid}/boxedit/warm").status_code == 403
    assert ctx.client().get(f"/api/files/{fid}/boxedit").status_code == 401


def test_page_images_and_text_only_never_the_pdf(ctx):
    fid, jim = S["fid"], S["jim"]
    img = jim.get(f"/api/files/{fid}/boxedit/page/1", params={"base": 1, "w": 900})
    assert img.status_code == 200 and img.headers["content-type"] == "image/webp" and img.content[:4] == b"RIFF"
    assert jim.get(f"/api/files/{fid}/boxedit/page/3", params={"base": 1}).status_code == 404
    answers = [jim.get(f"/api/files/{fid}/boxedit"), jim.get(f"/api/files/{fid}/boxedit/blocks/1", params={"base": 1}),
               jim.post(f"/api/files/{fid}/boxedit/preview", json={"base_version": 1, "page": 1, "ops": []}),
               jim.get(f"/api/files/{fid}/boxedit/fonts", params={"base": 1}), jim.post(f"/api/files/{fid}/boxedit/warm")]
    for a in answers:
        assert a.status_code == 200 and a.headers["content-type"].startswith("application/json")
        assert b"%PDF" not in a.content and b"/FontFile" not in a.content and b"glyf" not in a.content
    assert answers[2].json()["image"].startswith("data:image/webp;base64,")


def test_preview_applies_the_ops_and_undo_is_the_shorter_list(ctx):
    fid, jim = S["fid"], S["jim"]
    b = para_block(S["open"]["blocks"]["1"])
    new = b["text"].replace("312 people", "334 people")
    l, bo, r, t = b["box"]
    ops = [{"op": "set", "block": b["id"], "text": new}, {"op": "set", "block": b["id"], "box": [l, bo - 20, l + 260, t]}]
    p = jim.post(f"/api/files/{fid}/boxedit/preview", json={"base_version": 1, "page": 1, "ops": ops, "w": 900}).json()
    after = next(x for x in p["blocks"]["blocks"] if x["id"] == b["id"])
    assert after["text"] == new and after["box"] == [l, bo - 20, l + 260, t]
    rep = next(x for x in p["report"] if x["block"] == b["id"])
    assert rep["action"] == "set" and rep["mode"] in ("inplace", "cover") and rep["lines"] >= 4      # narrower box, more lines
    back = jim.post(f"/api/files/{fid}/boxedit/preview", json={"base_version": 1, "page": 1, "ops": ops[:1], "w": 900}).json()
    # The real engine (package S) fits the box to the re-set text, so it may move by a point or two; the stand-in keeps it exact.
    assert all(abs(x - y) <= 3 for x, y in zip(next(x for x in back["blocks"]["blocks"] if x["id"] == b["id"])["box"], b["box"]))
    none = jim.post(f"/api/files/{fid}/boxedit/preview", json={"base_version": 1, "page": 1, "ops": [], "w": 900}).json()
    assert para_block(none["blocks"])["text"] == b["text"] and none["report"] == []
    S["ops"] = ops[:1]


def test_bad_ops_are_refused_with_a_code(ctx):
    fid, jim = S["fid"], S["jim"]
    bad = jim.post(f"/api/files/{fid}/boxedit/preview", json={"base_version": 1, "page": 1, "ops": [{"op": "paint", "block": "1:0:x"}]})
    assert bad.status_code == 400 and bad.json()["detail"]["code"] == "bad_op"
    extra = jim.post(f"/api/files/{fid}/boxedit/preview", json={"base_version": 1, "page": 1, "ops": [{"op": "delete", "block": "1:0:x", "pdf": 1}]})
    assert extra.status_code == 400
    gone = jim.post(f"/api/files/{fid}/boxedit/preview", json={"base_version": 1, "page": 1, "ops": [{"op": "set", "block": "1:99:abcdef", "text": "x"}]})
    assert gone.status_code == 409 and gone.json()["detail"]["code"] == "unknown_block"
    assert jim.post(f"/api/files/{fid}/boxedit/preview", json={"base_version": 9, "page": 1, "ops": []}).status_code == 404


def test_save_makes_the_next_version_and_a_stale_save_is_refused(ctx):
    fid, jim = S["fid"], S["jim"]
    r = jim.post(f"/api/files/{fid}/boxedit/save", json={"base_version": 1, "version": 1, "ops": S["ops"], "note": "Headcount"})
    assert r.status_code == 200, r.text
    assert r.json()["version"] == 2 and r.json()["pages"] == 2
    text = text_of(readers_pdf(ctx, fid))
    assert "334 people" in text and "Second page line." in text
    hist = jim.get(f"/api/files/{fid}/versions").json()
    assert any(v.get("note") == "Headcount" for v in (hist if isinstance(hist, list) else hist.get("versions", [])))
    stale = jim.post(f"/api/files/{fid}/boxedit/save", json={"base_version": 1, "version": 1, "ops": S["ops"]})
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "stale"
    assert jim.post(f"/api/files/{fid}/boxedit/save", json={"base_version": 2, "version": 2, "ops": []}).status_code == 422


def test_no_engine_means_503_so_the_tab_offers_the_old_editor(ctx, monkeypatch):
    import importlib.util
    if importlib.util.find_spec("dataroom.boxedit"):
        pytest.skip("package S's engine is installed")
    monkeypatch.setenv("VDR_BOXEDIT_STANDIN", "0")
    r = S["jim"].get(f"/api/files/{S['fid']}/boxedit")
    assert r.status_code == 503 and "not installed" in r.json()["detail"]
    assert pdfedit_api.STATUS["stale"] == 409
