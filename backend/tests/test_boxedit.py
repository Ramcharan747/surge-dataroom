"""The box editor's engine through the interface package T calls (dataroom/boxedit.py, migration 052),
against the test database: open, block map (computed, then stored by the block_map job), preview, save as a
new version with its pdf_ops layer, a second edit replayed from the same base, undo, stale and refused saves,
and the original never written.

People: Jim (Surge, admin), Rob (Surge, read only), Jane (lender in the room)."""
from __future__ import annotations

import io
import os
import re
import time
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pypdfium2 as pdfium
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from dataroom import boxedit, pdffonts, worker
from dataroom.crypto import Master, decrypt_bytes

import boxedit_corpus as bc

OWNER, APP, WORKER = (os.environ.get(k) for k in ("VDR_OWNER_DSN", "VDR_APP_DSN", "VDR_WORKER_DSN"))
pytestmark = pytest.mark.skipif(not (OWNER and APP and WORKER), reason="set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
HDR = {"x-requested-with": "dataroom"}
S: dict = {}
T: dict[str, list[float]] = {}


def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


@pytest.fixture(scope="module")
def ctx(tmp_path_factory, services):
    from dataroom.api import create_app
    from dataroom.config import Settings
    from dataroom.mailer import MemoryMailer
    lib = pdffonts.Library.build(pdffonts.font_dirs())
    if not lib.pick("Carlito", False, False, strict=True):
        pytest.skip("no Carlito font on this machine")
    pdffonts.set_library(lib)
    from dataroom import boxedit_jobs  # noqa: F401  - registers block_map, as every worker does (load_kinds)
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
    org = "00000000-0000-4000-a000-000000000001"
    owner("insert into org (id, name, domain) values (%s, 'Surge Private Equity', 'surge.example')", (org,))
    owner("insert into account (email, name, org_id, is_staff) values ('jim@surge.example', 'Jim Bennett', %s, true)", (org,))
    tmp = tmp_path_factory.mktemp("boxedit")
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False, convert_dir=str(services["spool"]))
    mailer = MemoryMailer()
    app = create_app(settings, mailer)
    boxedit._MAPS.clear()
    yield SimpleNamespace(app=app, mailer=mailer, settings=settings, tmp=tmp, lib=lib, db=app.state.db, store=app.state.store,
                          master=Master(settings.master_key), client=lambda: TestClient(app, headers=HDR))
    app.state.db.close()
    pdffonts.set_library(None)
    boxedit._MAPS.clear()


def sign_in(ctx, email):
    c = ctx.client()
    c.post("/api/auth/start", json={"email": email})
    code = re.search(r"\b(\d{6})\b", [m for m in ctx.mailer.sent if m[0] == email][-1][2]).group(1)
    assert c.post("/api/auth/verify", json={"email": email, "code": code}).status_code == 200
    return c


def uid(email: str) -> str:
    return str(owner("select id from account where email = %s", (email,))[0][0])


def version_pdf(ctx, fid, v) -> bytes:
    k, w, a = owner("select storage_key, wrapped_key, aad from file_version where file_id = %s and version = %s", (fid, v))[0]
    return decrypt_bytes(ctx.store.get(k), ctx.master, bytes(w), a)


def text_of(pdf: bytes) -> str:
    doc = pdfium.PdfDocument(pdf)
    try:
        return " ".join(doc[i].get_textpage().get_text_range() for i in range(len(doc)))
    finally:
        doc.close()


def flat(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("￾", "").replace("­", "").replace("\x02", ""))


def timed(name, fn, *a, **k):
    t = time.perf_counter()
    out = fn(*a, **k)
    T.setdefault(name, []).append(time.perf_counter() - t)
    return out


def test_setup(ctx):
    from uploads import settle
    jim = S["jim"] = sign_in(ctx, "jim@surge.example")
    S["room"] = jim.post("/api/rooms", json={"name": "Project Cedar", "kind": "deal"}).json()["id"]
    S["fin"] = {x["name"]: x["id"] for x in jim.get(f"/api/rooms/{S['room']}").json()["folders"]}["Financials"]
    owner("""insert into account (email, name, org_id, is_staff, role) values
             ('rob@surge.example', 'Rob Reader', '00000000-0000-4000-a000-000000000001', true, 'read_only')""")
    S["rob"] = sign_in(ctx, "rob@surge.example")
    g = jim.post(f"/api/rooms/{S['room']}/groups", json={"name": "Lenders", "days": 30}).json()["id"]
    jim.put(f"/api/folders/{S['fin']}/perms/{g}", json={"level": "view"})
    jim.post(f"/api/groups/{g}/members", json={"email": "jane@northgate.example"})
    jane = S["jane"] = sign_in(ctx, "jane@northgate.example")
    for inv in jane.get("/api/me").json()["invitations"]:
        jane.post(f"/api/groups/{inv['group_id']}/accept-terms")
    # a two-page PDF: the Carlito report, then the Helvetica memo
    import pikepdf
    out = pikepdf.Pdf.new()
    for data in (bc.report_carlito(), bc.memo_helvetica()):
        out.pages.extend(pikepdf.open(io.BytesIO(data)).pages)
    S["pdf"] = bc.save(out)
    r = jim.post(f"/api/folders/{S['fin']}/files", files={"file": ("Annual review.pdf", S["pdf"], "application/pdf")}).json()
    settle(ctx.app)
    assert jim.get(f"/api/uploads/{r['upload_id']}").json()["stage"] == "ready"
    assert jim.post(f"/api/files/{r['id']}/publish").status_code == 200
    S["file"] = r["id"]
    S["ids"] = {k: uid(f"{k}@{'northgate' if k == 'jane' else 'surge'}.example") for k in ("jim", "rob", "jane")}
    S["originals"] = owner("select file_id, version, storage_key, sha256 from file_original order by 1, 2")
    S["v1"] = version_pdf(ctx, S["file"], 1)


def test_open_and_block_map_computed_then_queued_once(ctx):
    fid = S["file"]
    with ctx.db.tx(S["ids"]["jim"]) as c:
        o = boxedit.open_edit(c, ctx.store, ctx.master, fid)
        assert (o["version"], o["base_version"], o["pages"], o["ops"], o["format"]) == (1, 1, 2, [], boxedit.FORMAT)
        p1 = timed("block map, computed (1 page)", boxedit.page_blocks, c, ctx.store, ctx.master, fid, 1, 1)
        p2 = boxedit.page_blocks(c, ctx.store, ctx.master, fid, 1, 2)
    assert [b["align"] for b in p1["blocks"]] == ["left", "justify", "right", "left", "left"]
    assert p2["blocks"][0]["text"] == "Project Cedar: overview"
    assert not {"tidx", "run_boxes"} & set(p1["blocks"][0]) and not {"key", "problem"} & set(p1["fonts"][0])
    S["p1"], S["p2"] = p1, p2
    jobs = owner("select payload from job where kind = 'block_map' and file_id = %s", (fid,))
    assert len(jobs) == 1 and jobs[0][0]["version"] == 1 and jobs[0][0]["engine"] == boxedit.engine_key(ctx.lib)
    with ctx.db.tx(S["ids"]["jim"]) as c:
        with pytest.raises(boxedit.Refused) as e:
            boxedit.page_blocks(c, ctx.store, ctx.master, fid, 1, 3)
        assert e.value.code == "unknown_block"


def test_the_block_map_job_stores_the_map_once(ctx):
    s = ctx.settings
    while worker.run_once(WORKER, ctx.store, ctx.master, s.mark_key, kinds=("block_map",)):
        pass
    assert owner("select status from job where kind = 'block_map'") == [("done",)]
    row = owner("select pages, blocks, engine, report from pdf_block_map where file_id = %s and version = 1", (S["file"],))
    assert row and row[0][:3] == (2, 9, boxedit.engine_key(ctx.lib)) and row[0][3]["per_page_ms"] >= 0
    T.setdefault("block map job, per page", []).append(row[0][3]["per_page_ms"] / 1000)
    boxedit._MAPS.clear()
    with ctx.db.tx(S["ids"]["jim"]) as c:
        p1 = timed("block map, stored (1 page, first read)", boxedit.page_blocks, c, ctx.store, ctx.master, S["file"], 1, 1)
        timed("block map, stored (1 page, cached)", boxedit.page_blocks, c, ctx.store, ctx.master, S["file"], 1, 1)
        assert c.execute("select block_map_queue(%s, 1, %s) as q", (S["file"], boxedit.engine_key(ctx.lib))).fetchone()["q"] is False
    assert p1 == S["p1"]                                         # the stored map is the computed one
    assert owner("select count(*) from job where kind = 'block_map'") == [(1,)]
    # the stored blob is sealed: no plain text of the document in the store
    key = owner("select storage_key from pdf_block_map")[0][0]
    assert b"Osprey" not in ctx.store.get(key)


def test_preview_of_one_edit(ctx):
    fid, p1 = S["file"], S["p1"]
    b = p1["blocks"][4]
    ops = [{"op": "set", "block": b["id"], "text": "The buyer is Heron Capital and the price is fixed."}]
    with ctx.db.tx(S["ids"]["jim"]) as c:
        pv = timed("preview of one edit (PNG at 2x)", boxedit.preview, c, ctx.store, ctx.master, fid, 1, 1, ops)
        other = boxedit.preview(c, ctx.store, ctx.master, fid, 1, 2, ops)
    assert pv.png[:8] == b"\x89PNG\r\n\x1a\n" and other.png[:8] == b"\x89PNG\r\n\x1a\n"
    (e,) = pv.report
    assert e["block"] == b["id"] and e["check"]["outside_px"] == 0 and e["check"]["text_ok"] and e["check"]["fonts_embedded"]
    got = {x["id"]: x for x in pv.blocks["blocks"]}
    assert got[b["id"]]["text"] == "The buyer is Heron Capital and the price is fixed."
    assert other.report == [] and other.blocks == S["p2"]
    with ctx.db.tx(S["ids"]["jim"]) as c:
        with pytest.raises(boxedit.Refused) as x:
            boxedit.preview(c, ctx.store, ctx.master, fid, 1, 1, [{"op": "set", "block": "1:99:abcdef", "text": "x"}])
        assert x.value.code == "unknown_block"
    assert boxedit.undo(ops) == [] and boxedit.undo(ops + ops) == ops


def test_save_makes_a_version_with_its_layer_and_never_writes_the_original(ctx):
    fid, p1, p2 = S["file"], S["p1"], S["p2"]
    ops = [{"op": "set", "block": p1["blocks"][4]["id"], "text": "The buyer is Heron Capital and the price is fixed."},
           {"op": "delete", "block": p2["blocks"][3]["id"]}]
    t: dict = {}
    out = timed("save (replay, check, scan, store, version)", boxedit.save_version, ctx.db, S["ids"]["jim"], ctx.settings, ctx.store,
                ctx.master, fid, 1, ops, note="Buyer name", expect_version=1, timings=t)
    S["save_timings"] = t
    assert out["version"] == 2 and out["pages"] == 2 and len(out["report"]) == 2
    v = owner("select source, note, check_report->>'edited' from file_version where file_id = %s and version = 2", (fid,))
    assert v == [("edit", "Buyer name", "pdf_ops")]
    layer = owner("select id, base_version, branch_id, kind, ord, payload, content_hash from file_layer where file_id = %s", (fid,))
    assert len(layer) == 1
    lid, base, branch, kind, ordn, payload, h = layer[0]
    assert (str(lid), base, branch, kind, ordn) == (out["layer"], 1, None, "pdf_ops", 1)
    assert payload["ops"] == ops and payload["format"] == boxedit.FORMAT and payload["engine"] == boxedit.ENGINE
    assert set(payload["fonts"]) == {f for e in out["report"] for f in e["fonts"]} and bytes(h) == boxedit.ops_hash(ops)
    assert owner("select version, base_version, layer_id from pdf_edit_version where file_id = %s", (fid,)) == [(2, 1, lid)]
    text = flat(text_of(version_pdf(ctx, fid, 2)))
    assert "Heron Capital" in text and "Osprey" not in text and "Prepared for discussion only" not in text
    assert "Annual review 2025" in text and "Project Cedar: overview" in text
    assert version_pdf(ctx, fid, 1) == S["v1"]                    # the base version's bytes as they were
    assert owner("select file_id, version, storage_key, sha256 from file_original order by 1, 2") == S["originals"]


def test_a_second_edit_replays_from_the_same_base(ctx):
    fid = S["file"]
    with ctx.db.tx(S["ids"]["jim"]) as c:
        o = boxedit.open_edit(c, ctx.store, ctx.master, fid)
    assert (o["version"], o["base_version"]) == (2, 1) and len(o["ops"]) == 2      # base and its operations, not version 2's PDF
    ops = o["ops"] + [{"op": "set", "block": S["p1"]["blocks"][0]["id"], "text": "Annual review 2026"}]
    out = boxedit.save_version(ctx.db, S["ids"]["jim"], ctx.settings, ctx.store, ctx.master, fid, 1, ops, expect_version=2)
    assert out["version"] == 3
    assert owner("select version, base_version from pdf_edit_version where file_id = %s order by 1", (fid,)) == [(2, 1), (3, 1)]
    assert owner("select ord from file_layer where file_id = %s order by ord", (fid,)) == [(1,), (2,)]
    text = flat(text_of(version_pdf(ctx, fid, 3)))
    assert "Annual review 2026" in text and "Heron Capital" in text and "Annual review 2025" not in text
    # undo the last change in the editor and save: back to version 2's content, as version 4
    out = boxedit.save_version(ctx.db, S["ids"]["jim"], ctx.settings, ctx.store, ctx.master, fid, 1, boxedit.undo(ops), expect_version=3)
    assert out["version"] == 4 and "Annual review 2025" in flat(text_of(version_pdf(ctx, fid, 4)))


def test_stale_and_refused_saves(ctx):
    fid, ops = S["file"], [{"op": "set", "block": S["p1"]["blocks"][0]["id"], "text": "Nope"}]
    db, st, m = ctx.db, ctx.store, ctx.master
    with pytest.raises(boxedit.Refused) as e:
        boxedit.save_version(db, S["ids"]["jim"], ctx.settings, st, m, fid, 1, ops, expect_version=2)
    assert e.value.code == "stale"
    with pytest.raises(boxedit.Refused) as e:
        boxedit.save_version(db, S["ids"]["jim"], ctx.settings, st, m, fid, 4, ops, expect_version=4)     # not the session's base
    assert e.value.code == "stale"
    with pytest.raises(boxedit.Refused) as e:
        boxedit.save_version(db, S["ids"]["jim"], ctx.settings, st, m, fid, 1, [], expect_version=4)
    assert e.value.code == "bad_op"
    with pytest.raises(HTTPException) as h:
        boxedit.save_version(db, S["ids"]["rob"], ctx.settings, st, m, fid, 1, ops, expect_version=4)
    assert h.value.status_code == 403
    with pytest.raises((HTTPException, boxedit.Refused)):
        boxedit.save_version(db, S["ids"]["jane"], ctx.settings, st, m, fid, 1, ops, expect_version=4)
    # the database refuses the writer itself for them, and for a version the edit did not make
    for who in ("rob", "jane"):
        with pytest.raises(psycopg.Error):
            with db.tx(S["ids"][who]) as c:
                c.execute("select pdf_ops_save(%s, 1, 4, '{\"ops\": []}', %s)", (fid, b"\0" * 32))
    with pytest.raises(psycopg.Error):
        with db.tx(S["ids"]["jim"]) as c:
            c.execute("select pdf_ops_save(%s, 1, 3, '{\"ops\": []}', %s)", (fid, b"\0" * 32))
    with pytest.raises(psycopg.Error):
        with db.tx(S["ids"]["jim"]) as c:
            c.execute("update file_layer set payload = '{}'")
    assert owner("select max(version) from file_version where file_id = %s", (fid,)) == [(4,)]
    assert owner("select count(*) from file_layer") == [(3,)]


def test_list_fonts(ctx):
    with ctx.db.tx(S["ids"]["jim"]) as c:
        f = timed("list fonts", boxedit.list_fonts, c, ctx.store, ctx.master, S["file"], 1)
        q = boxedit.list_fonts(c, ctx.store, ctx.master, S["file"], 1, query="carl")
    assert {x["name"] for x in f["document"]} == {"Carlito-Bold", "Carlito-Regular", "Caladea-Regular", "Helvetica-Bold", "Helvetica"}
    fams = {x["family"]: x for x in f["library"]}
    assert "Carlito" in fams and {"Regular", "Bold"} <= set(fams["Carlito"]["styles"])
    assert [x["family"] for x in q["library"]] == ["Carlito"]


def test_report_timings(ctx, capsys):
    with capsys.disabled():
        print("\n[boxedit timings on this machine, test documents]")
        for k, xs in T.items():
            print(f"  {k}: " + ", ".join(f"{1000 * x:.1f} ms" for x in xs))
        print("  save, by step: " + ", ".join(f"{k} {1000 * v:.1f} ms" for k, v in S.get("save_timings", {}).items()))
