"""Spreadsheets drawn as sheets, end to end through the API: a workbook is uploaded and read into a
layout by the document service, an outside reader is sent picture tiles of it and never any cell
text, and a JPEG crop of what she was sent is traced back to her. Tests run in order."""
import io
import json
import os
import re
import shutil
import subprocess
import threading
import zipfile
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import psycopg
import pytest
from PIL import Image

from fastapi.testclient import TestClient

from dataroom import convert, copies, ocr, sheet
from dataroom.api import create_app
from dataroom.config import Settings
from dataroom.mailer import MemoryMailer
from sheet_model import model_layout
import samples
from uploads import done

OWNER, APP = os.environ.get("VDR_OWNER_DSN"), os.environ.get("VDR_APP_DSN")
pytestmark = pytest.mark.skipif(not (OWNER and APP) or shutil.which("soffice") is None,
                                reason="set VDR_OWNER_DSN and VDR_APP_DSN; needs LibreOffice")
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
    tmp = tmp_path_factory.mktemp("sheets")
    spool, stop = tmp / "spool", threading.Event()
    spool.mkdir()
    threading.Thread(target=convert.serve, args=(spool, 2, stop), daemon=True).start()
    for _ in range(600):
        if (spool / ".alive").exists():
            break
        time.sleep(0.1)
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False, convert_dir=str(spool))
    mailer = MemoryMailer()
    app = create_app(settings, mailer)
    yield SimpleNamespace(app=app, mailer=mailer, settings=settings, tmp=tmp, client=lambda: TestClient(app, headers=HDR))
    stop.set()
    app.state.db.close()


def sign_in(ctx, email):
    c = ctx.client()
    assert c.post("/api/auth/start", json={"email": email}).json() == {"sent": True}
    body = ctx.mailer.sent[-1][2]
    assert c.post("/api/auth/verify", json={"email": email, "code": re.search(r"\b(\d{6})\b", body).group(1)}).status_code == 200
    return c


def model_csv(seed: int) -> bytes:
    """The made-up operating model as a CSV: a label and twelve numbers a row."""
    cells = {}
    for r, c, _, t in model_layout(seed)["sheets"][0]["cells"]:
        cells.setdefault(r, {})[c] = t
    lines = []
    for r in range(max(cells) + 1):
        row = cells.get(r, {})
        lines.append(",".join('"' + sheet.digits(row[c]) + '"' if c >= 2 and sheet.digits(row.get(c, "")) else '"' + row.get(c, "").strip() + '"' for c in range(15)))
    return ("\n".join(lines) + "\n").encode()


def jpeg(a, q=75):
    b = io.BytesIO()
    Image.fromarray(a).save(b, "JPEG", quality=q, subsampling=2)
    return b.getvalue()


def piece(client, sid, n, x0, y0, w, h, z=100, r=1):
    """A piece of a sheet as the viewer shows it: the tiles it touches, fetched and joined, then cut."""
    T = sheet.TILE
    rows = []
    for ty in range(y0 // T, (y0 + h - 1) // T + 1):
        row = []
        for tx in range(x0 // T, (x0 + w - 1) // T + 1):
            res = client.get(f"/api/sessions/{sid}/sheets/{n}/tile", params={"x": tx, "y": ty, "z": z, "r": r})
            assert res.status_code == 200, res.text
            row.append(np.asarray(Image.open(io.BytesIO(res.content)).convert("RGB")))
        rows.append(np.hstack(row))
    big = np.vstack(rows)
    oy, ox = y0 - (y0 // T) * T, x0 - (x0 // T) * T
    return big[oy:oy + h, ox:ox + w]


def test_a_workbook_is_read_into_a_layout_when_it_is_uploaded(ctx):
    jim = S["jim"] = sign_in(ctx, "jim@surge.example")
    S["room"] = jim.post("/api/rooms", json={"name": "Project Cedar", "kind": "deal"}).json()["id"]
    r = jim.get(f"/api/rooms/{S['room']}").json()
    fin = S["fin"] = {f["name"]: f["id"] for f in r["folders"]}["Financials"]
    S["group"] = jim.post(f"/api/rooms/{S['room']}/groups", json={"name": "Lenders", "days": 30}).json()["id"]
    assert jim.put(f"/api/folders/{fin}/perms/{S['group']}", json={"level": "view"}).status_code == 200
    for email in ("jane.okafor@northgate.example", "priya.raman@harborridge.example"):
        assert jim.post(f"/api/groups/{S['group']}/members", json={"email": email}).status_code == 200
    S["members"] = {p["email"].split(".")[0]: p["id"] for p in jim.get(f"/api/rooms/{S['room']}/people").json()}

    up = done(jim, jim.post(f"/api/folders/{fin}/files", files={"file": ("Cedar model.csv", model_csv(7), "text/csv")}))
    assert up["status"] == "unpublished" and up["kind"] == "csv" and not any("Shown as pages" in n for n in up["notes"]), up
    S["model"] = up["id"]
    made = samples.office_samples(ctx.tmp / "samples")
    book = done(jim, jim.post(f"/api/folders/{fin}/files", files={"file": ("Willow.xlsx", made["xlsx"].read_bytes(), "application/octet-stream")}))
    assert book["status"] == "unpublished" and book["kind"] == "xlsx"
    S["book"] = book["id"]
    other = done(jim, jim.post(f"/api/folders/{fin}/files", files={"file": ("Birch model.csv", model_csv(99), "text/csv")}))
    S["other"] = other["id"]
    pdf = done(jim, jim.post(f"/api/folders/{fin}/files", files={"file": ("Note.txt", b"Call notes\nNothing to see\n", "text/plain")}))
    S["note"] = pdf["id"]

    rows = owner("select file_id::text, version, sheets from sheet_layout order by created_at")
    assert [(r[0], r[1]) for r in rows] == [(S["model"], 1), (S["book"], 1), (S["other"], 1)] and rows[1][2] == 2     # a text file has no layout
    n = owner("select count(*), min(length(digits)), count(distinct sheet_no) from sheet_number where file_id = %s", (S["model"],))[0]
    assert n[0] > 2000 and n[1] >= sheet.MIN_DIGITS and n[2] == 1
    stored = b"".join(p.read_bytes() for p in (ctx.tmp / "store").rglob("*") if p.is_file())
    assert b"Landscape maintenance" not in stored and b'"sheets"' not in stored            # the layout is only ever stored encrypted
    for f in (S["model"], S["book"], S["other"], S["note"]):
        assert jim.post(f"/api/files/{f}/publish").json() == {"status": "published"}


def test_an_outside_reader_gets_tiles_and_never_cell_text(ctx):
    jim = S["jim"]
    jane = S["jane"] = sign_in(ctx, "jane.okafor@northgate.example")
    jane.post(f"/api/groups/{jane.get('/api/me').json()['invitations'][0]['group_id']}/accept-terms")
    v = S["jane_visit"] = jane.post(f"/api/files/{S['model']}/open").json()
    assert v["sheet"] is True
    info = jane.get(f"/api/sessions/{v['session_id']}/sheet")
    assert info.status_code == 200
    m = info.json()
    assert [s["name"] for s in m["sheets"]] == ["Cedar model"] and m["tile"] == sheet.TILE and m["zooms"] == list(sheet.ZOOMS)
    assert set(m["sheets"][0]) == {"no", "name", "cols", "rows", "freeze"} and len(m["sheets"][0]["cols"]) == 15
    assert "Landscape" not in info.text and "FY2021" not in info.text and not re.search(r"\d{4},", info.text.replace(".0,", ","))

    sid = v["session_id"]
    res = jane.get(f"/api/sessions/{sid}/sheets/1/tile", params={"x": 0, "y": 0, "z": 100, "r": 1})
    assert res.status_code == 200 and res.headers["content-type"] == "image/png" and "no-store" in res.headers["cache-control"]
    img = np.asarray(Image.open(io.BytesIO(res.content)).convert("RGB"))
    assert img.shape == (sheet.TILE, sheet.TILE, 3) and (img < 80).any()                   # a picture with text drawn in it
    sent = owner("select scale, ratio, recipe, hashes from tile_sent where session_id = %s", (sid,))
    assert [(s[0], s[1], s[2]) for s in sent] == [(100, 1, sheet.RECIPE)] and sent[0][3] == {"0,0": copies.pixel_hash(img)}
    retina = jane.get(f"/api/sessions/{sid}/sheets/1/tile", params={"x": 1, "y": 1, "z": 100, "r": 2})
    assert retina.status_code == 200 and Image.open(io.BytesIO(retina.content)).size == (sheet.TILE, sheet.TILE)
    for bad in ({"z": 110}, {"r": 4}, {"x": -1}):
        assert jane.get(f"/api/sessions/{sid}/sheets/1/tile", params={"x": 0, "y": 0, "z": 100, "r": 1, **bad}).status_code == 400
    assert jane.get(f"/api/sessions/{sid}/sheets/1/tile", params={"x": 90, "y": 0}).status_code == 404
    assert jane.get(f"/api/sessions/{sid}/sheets/2/tile").status_code == 404
    assert owner("select count(*) from page_fetch where session_id = %s and width is not null", (sid,))[0][0] == 2   # only tiles that were sent are logged as fetched

    # a two-sheet workbook made by Excel's own format: both tabs, formulas never leave the server
    b = jane.post(f"/api/files/{S['book']}/open").json()
    tabs = jane.get(f"/api/sessions/{b['session_id']}/sheet").json()["sheets"]
    assert [(t["no"], t["name"]) for t in tabs] == [(1, "PL"), (2, "Customers")]
    assert jane.get(f"/api/sessions/{b['session_id']}/sheets/2/tile").status_code == 200
    store, master = ctx.app.state.store, None
    key = owner("select storage_key, wrapped_key, aad from sheet_layout where file_id = %s", (S["book"],))[0]
    from dataroom.crypto import Master, decrypt_bytes
    lay = decrypt_bytes(store.get(key[0]), Master(ctx.settings.master_key), bytes(key[1]), key[2]).decode()
    assert "of:=" not in lay and "formula" not in lay and '"2.9"' in lay                   # what the cell shows, not how it is worked out

    # a file that is not a spreadsheet stays pages
    note = jane.post(f"/api/files/{S['note']}/open").json()
    assert note["sheet"] is False and jane.get(f"/api/sessions/{note['session_id']}/sheet").status_code == 404
    assert jane.get(f"/api/sessions/{note['session_id']}/sheets/1/tile").status_code == 404

    # nobody else can use her visit, and someone not signed in gets nothing
    priya = S["priya"] = sign_in(ctx, "priya.raman@harborridge.example")
    assert priya.get(f"/api/sessions/{sid}/sheet").status_code == 404                      # invited, terms not accepted, and not her visit
    assert priya.post(f"/api/files/{S['model']}/open").status_code == 403
    priya.post(f"/api/groups/{priya.get('/api/me').json()['invitations'][0]['group_id']}/accept-terms")
    assert priya.get(f"/api/sessions/{sid}/sheets/1/tile").status_code == 404
    assert ctx.client().get(f"/api/sessions/{sid}/sheets/1/tile").status_code == 401
    assert jim.get(f"/api/sessions/{sid}/sheets/1/tile").status_code == 404                # not even staff: a visit belongs to one person


def test_pausing_unpublishing_and_a_new_version_stop_the_tiles(ctx):
    jim, jane, sid = S["jim"], S["jane"], S["jane_visit"]["session_id"]
    tile = lambda: jane.get(f"/api/sessions/{sid}/sheets/1/tile", params={"x": 0, "y": 1}).status_code      # noqa: E731
    assert tile() == 200
    assert jim.patch(f"/api/memberships/{S['members']['jane']}", json={"status": "paused"}).status_code == 200
    assert tile() == 404 and jane.get(f"/api/sessions/{sid}/sheet").status_code == 404
    assert jim.patch(f"/api/memberships/{S['members']['jane']}", json={"status": "active", "extend_days": 30}).status_code == 200
    assert tile() == 200
    assert jim.post(f"/api/files/{S['model']}/unpublish").json() == {"status": "unpublished"}
    assert tile() == 404
    jim.post(f"/api/files/{S['model']}/publish")
    assert tile() == 200


def test_a_jpeg_crop_of_served_tiles_names_the_reader(ctx):
    jim, jane, priya = S["jim"], S["jane"], S["priya"]
    sid = S["jane_visit"]["session_id"]
    pv = S["priya_visit"] = priya.post(f"/api/files/{S['model']}/open").json()
    assert pv["code"] != S["jane_visit"]["code"]
    mine = piece(jane, sid, 1, 420, 900, 400, 300)
    hers = piece(priya, pv["session_id"], 1, 420, 900, 400, 300)
    assert (mine != hers).any()                                                            # the same cells, drawn differently for each
    for who, img, name in ((jane, mine, "Jane Okafor"), (priya, hers, "Priya Raman")):
        got = jim.post(f"/api/files/{S['model']}/trace", files={"image": ("leak.jpg", jpeg(img), "image/jpeg")}).json()
        assert got["found"] and got["method"] == "sheet" and got["person"]["name"] == name, got
        assert got["sheet"] == "Cedar model" and got["version"] == 1 and got["score"] >= sheet.Z_NAME
    # a piece too small to carry enough choices names nobody
    small = jim.post(f"/api/files/{S['model']}/trace", files={"image": ("leak.png", jpeg(mine[:90, :160]), "image/jpeg")}).json()
    assert not small["found"]
    # a piece of another workbook from the same template, traced against this file, names nobody
    ov = jane.post(f"/api/files/{S['other']}/open").json()
    foreign = piece(jane, ov["session_id"], 1, 420, 900, 400, 300)
    wrong_file = jim.post(f"/api/files/{S['model']}/trace", files={"image": ("leak.jpg", jpeg(foreign), "image/jpeg")}).json()
    assert not wrong_file["found"], wrong_file
    assert jane.post(f"/api/files/{S['model']}/trace", files={"image": ("leak.jpg", jpeg(mine), "image/jpeg")}).status_code == 403
    assert jane.post(f"/api/rooms/{S['room']}/trace", files={"image": ("leak.jpg", jpeg(mine), "image/jpeg")}).status_code == 403
    S["mine"], S["foreign"] = mine, foreign
    log = owner("select detail from audit where action = 'leak.traced' order by at desc limit 4")
    assert any(d[0].get("sheet") and d[0].get("found") for d in log)


def layout_of(ctx, file_id, version=1):
    from dataroom.crypto import Master, decrypt_bytes
    key = owner("select storage_key, wrapped_key, aad from sheet_layout where file_id = %s and version = %s", (file_id, version))[0]
    return sheet.load(decrypt_bytes(ctx.app.state.store.get(key[0]), Master(ctx.settings.master_key), bytes(key[1]), key[2]))


def test_without_a_number_reader_the_room_wide_trace_is_not_offered(ctx):
    jim, alive = S["jim"], Path(ctx.settings.convert_dir) / ".alive"
    was = alive.read_text()
    alive.write_text("{}")                                          # a document service without Tesseract
    try:
        assert jim.get(f"/api/rooms/{S['room']}").json()["number_reader"] is False
        got = jim.post(f"/api/rooms/{S['room']}/trace", files={"image": ("leak.jpg", jpeg(S["mine"]), "image/jpeg")}).json()
        assert not got["found"] and "number reader" in got["reason"]                       # says why, names nobody
    finally:
        alive.write_text(was)
    assert S["jane"].get(f"/api/rooms/{S['room']}").json().get("number_reader") is None     # staff only


@pytest.mark.skipif(not ocr.available(), reason="Tesseract is not installed")
def test_tracing_room_wide_finds_the_file_from_the_numbers(ctx):
    """A room of look-alike workbooks (one template, different numbers). JPEG crops of the tiles two
    readers were sent are traced with "Any spreadsheet in this room": the right workbook, sheet,
    cells and person every time; nobody for an unmarked sheet; never anyone who did not make the leak."""
    jim, jane, priya = S["jim"], S["jane"], S["priya"]
    assert jim.get(f"/api/rooms/{S['room']}").json()["number_reader"] is True
    alike = {}
    for name, seed in (("Aspen model.csv", 11), ("Maple model.csv", 12), ("Oak model.csv", 13), ("Pine model.csv", 14)):
        up = done(jim, jim.post(f"/api/folders/{S['fin']}/files", files={"file": (name, model_csv(seed), "text/csv")}))
        assert jim.post(f"/api/files/{up['id']}/publish").json() == {"status": "published"}
        alike[name] = up["id"]
    S["alike"] = alike
    # a third reader at another firm opens the same workbooks: a stranger to every leak below
    assert jim.post(f"/api/groups/{S['group']}/members", json={"email": "omar.haddad@crestline.example"}).status_code == 200
    omar = sign_in(ctx, "omar.haddad@crestline.example")
    omar.post(f"/api/groups/{omar.get('/api/me').json()['invitations'][0]['group_id']}/accept-terms")
    for f in (S["model"], alike["Aspen model.csv"]):
        assert omar.post(f"/api/files/{f}/open").status_code == 200

    def room_trace(img, q=75):
        return jim.post(f"/api/rooms/{S['room']}/trace", files={"image": ("leak.jpg", jpeg(img, q), "image/jpeg")}).json()

    got = room_trace(S["mine"])
    assert got["found"] and got["person"]["name"] == "Jane Okafor" and got["file"]["id"] == S["model"] and got["how"] == "numbers", got
    assert got["sheet"] == "Cedar model" and re.fullmatch(r"[A-Z]+\d+:[A-Z]+\d+", got["cells"]) and got["numbers"] >= 5 and got["read"] >= got["numbers"]
    sid_j, sid_p = S["jane_visit"]["session_id"], S["priya_visit"]["session_id"]
    for x, y in ((450, 300), (500, 2200), (480, 4100)):             # the sheet is 1,095 x 5,247: numbers from x 433
        for client, sid, name in ((jane, sid_j, "Jane Okafor"), (priya, sid_p, "Priya Raman")):
            got = room_trace(piece(client, sid, 1, x, y, 560, 360))                      # about 15 cm wide on a laptop screen
            assert got["found"] and got["person"]["name"] == name and got["file"]["id"] == S["model"], (x, y, name, got.get("score"), got.get("cells"))
    # the same reader in another look-alike workbook
    pa = priya.post(f"/api/files/{alike['Aspen model.csv']}/open").json()
    got = room_trace(piece(priya, pa["session_id"], 1, 700, 1500, 400, 300))
    assert got["found"] and got["person"]["name"] == "Priya Raman" and got["file"]["id"] == alike["Aspen model.csv"], got
    other = room_trace(S["foreign"])
    assert other["found"] and other["file"]["id"] == S["other"] and other["person"]["name"] == "Jane Okafor"
    big = np.asarray(Image.fromarray(S["mine"]).resize((600, 450), Image.BICUBIC))          # a zoomed grab of the same piece
    zoomed = room_trace(big, 90)
    assert zoomed["file"] and zoomed["file"]["id"] == S["model"] and (not zoomed["found"] or zoomed["person"]["name"] == "Jane Okafor")
    # an unmarked picture of the sheet: the file is found, nobody is named
    lay = layout_of(ctx, S["model"])
    g = sheet.Geom(lay["sheets"][0], 1.0)
    plain = sheet.to_u8(sheet.neutral(g, (650, 2200, 1050, 2500), sheet.Pad(ctx.settings.mark_key, f"{S['model']}/1", 1, 100, g.ncols)))
    got = room_trace(plain)
    assert not got["found"] and got["person"] is None and (got["file"] is None or got["file"]["id"] == S["model"]), got
    noise = np.random.default_rng(0).integers(0, 255, (300, 400, 3), dtype=np.uint8)
    got = room_trace(noise)
    assert not got["found"] and got["file"] is None
    assert jim.post(f"/api/rooms/{S['room']}/trace", files={"image": ("x.jpg", b"not a picture", "image/jpeg")}).status_code == 400
    log = owner("select count(*) from audit where action = 'leak.traced' and (detail->>'sheet')::bool and detail->>'code' is not null")
    assert log[0][0] >= 9


def test_a_new_version_is_a_new_sheet_and_old_leaks_still_trace(ctx):
    jim, jane, sid = S["jim"], S["jane"], S["jane_visit"]["session_id"]
    up = done(jim, jim.post(f"/api/files/{S['model']}/versions", files={"file": ("Cedar model v2.csv", model_csv(8), "text/csv")}, data={"note": "New numbers"}))
    assert up["version"] == 2 and up["kind"] == "csv"
    gone = jane.get(f"/api/sessions/{sid}/sheets/1/tile", params={"x": 0, "y": 0})
    assert gone.status_code == 409 and gone.json()["status"] == "updated"
    assert jane.get(f"/api/sessions/{sid}/sheet").status_code == 409
    v2 = jane.post(f"/api/files/{S['model']}/open").json()
    assert v2["sheet"] is True and v2["code"] != S["jane_visit"]["code"]
    new = piece(jane, v2["session_id"], 1, 420, 900, 400, 300)
    assert (new != S["mine"]).any()
    old = jim.post(f"/api/files/{S['model']}/trace", files={"image": ("leak.jpg", jpeg(S["mine"]), "image/jpeg")}).json()
    assert old["found"] and old["person"]["name"] == "Jane Okafor" and old["version"] == 1 and old["latest_version"] == 2
    cur = jim.post(f"/api/files/{S['model']}/trace", files={"image": ("leak.jpg", jpeg(new), "image/jpeg")}).json()
    assert cur["found"] and cur["person"]["name"] == "Jane Okafor" and cur["version"] == 2


# ---------------------------------------------------------------------------- narrow columns, frozen panes, reading time per sheet
NS_SHEET = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0" '
            'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
            'xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0" xmlns:number="urn:oasis:names:tc:opendocument:xmlns:datastyle:1.0" '
            'xmlns:config="urn:oasis:names:tc:opendocument:xmlns:config:1.0"')


def _split(name, rows, cols):
    item = lambda n, t, v: f'<config:config-item config:name="{n}" config:type="{t}">{v}</config:config-item>'   # noqa: E731
    return (f'<config:config-item-map-entry config:name="{name}">' + item("HorizontalSplitMode", "short", 2) + item("VerticalSplitMode", "short", 2)
            + item("HorizontalSplitPosition", "int", cols) + item("VerticalSplitPosition", "int", rows) + item("ActiveSplitRange", "short", 2)
            + item("PositionLeft", "int", 0) + item("PositionRight", "int", cols) + item("PositionTop", "int", 0) + item("PositionBottom", "int", rows)
            + "</config:config-item-map-entry>")


def narrow_fods() -> str:
    """A two-tab workbook with columns far too narrow for their numbers, frozen panes, and one cell whose
    stored text is ### (as a file saved by another program might have)."""
    num = lambda v, style="ce1": f'<table:table-cell table:style-name="{style}" office:value-type="float" office:value="{v}"/>'   # noqa: E731
    word = lambda t: f'<table:table-cell office:value-type="string"><text:p>{t}</text:p></table:table-cell>'                      # noqa: E731
    rows = ['<table:table-row>' + word("Line") + word("FY2024") + word("FY2025") + word("FY2026") + '</table:table-row>',
            '<table:table-row>' + word("Units") + word("$") + word("$") + word("$") + '</table:table-row>',
            '<table:table-row>' + word("Revenue") + '<table:table-cell table:style-name="ce1" office:value-type="float" office:value="1234567.891"><text:p>###</text:p></table:table-cell>'
            + num(2345678.5) + num(3456789.25) + '</table:table-row>',
            '<table:table-row>' + word("Margin") + num(98765, "ce2") + num(87654, "ce2") + num(76543, "ce2") + '</table:table-row>']
    rows += ['<table:table-row>' + word(f"Line {k}") + num(1000 * k + 0.5) + num(2000 * k + 0.25) + num(3000 * k + 0.75) + '</table:table-row>' for k in range(1, 61)]
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<office:document {NS_SHEET} office:version="1.3" office:mimetype="application/vnd.oasis.opendocument.spreadsheet">
<office:settings><config:config-item-set config:name="ooo:view-settings"><config:config-item-map-indexed config:name="Views"><config:config-item-map-entry>
<config:config-item-map-named config:name="Tables">{_split("Model", 2, 1)}</config:config-item-map-named>
</config:config-item-map-entry></config:config-item-map-indexed></config:config-item-set></office:settings>
<office:automatic-styles>
<number:number-style style:name="N1"><number:number number:decimal-places="2" number:min-decimal-places="2" number:min-integer-digits="1" number:grouping="true"/></number:number-style>
<number:number-style style:name="N2"><number:number number:decimal-places="0" number:min-decimal-places="0" number:min-integer-digits="1" number:grouping="true"/></number:number-style>
<style:style style:name="co1" style:family="table-column"><style:table-column-properties style:column-width="1.1in"/></style:style>
<style:style style:name="co2" style:family="table-column"><style:table-column-properties style:column-width="0.45in"/></style:style>
<style:style style:name="ce1" style:family="table-cell" style:parent-style-name="Default" style:data-style-name="N1"/>
<style:style style:name="ce2" style:family="table-cell" style:parent-style-name="Default" style:data-style-name="N2"/>
</office:automatic-styles>
<office:body><office:spreadsheet>
<table:table table:name="Model"><table:table-column table:style-name="co1"/><table:table-column table:style-name="co2" table:number-columns-repeated="3"/>
{"".join(rows)}
</table:table>
<table:table table:name="Notes"><table:table-row>{word("Prepared for lenders")}</table:table-row></table:table>
</office:spreadsheet></office:body></office:document>
"""


def narrow_xlsx(tmp: Path) -> bytes:
    """narrow_fods() saved by LibreOffice as .xlsx, then given frozen panes the way Excel writes them
    (two rows and one column on the first sheet). LibreOffice without a window would drop them."""
    src = tmp / "narrow.fods"
    src.write_text(narrow_fods(), encoding="utf-8")
    subprocess.run(["soffice", f"-env:UserInstallation=file://{tmp}/lo-profile", "--headless", "--norestore", "--convert-to", "xlsx", "--outdir", str(tmp), str(src)],
                   check=True, capture_output=True, timeout=180, env={"PATH": "/usr/bin:/bin", "HOME": str(tmp)})
    made = tmp / "narrow.xlsx"
    out = io.BytesIO()
    with zipfile.ZipFile(made) as zin, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                pane = '<pane xSplit="1" ySplit="2" topLeftCell="B3" activePane="bottomRight" state="frozen"/>'
                data = re.sub(rb"<sheetView([^>]*?)(/?)>", lambda m: b"<sheetView" + m.group(1) + b">" + pane.encode() + (b"</sheetView>" if m.group(2) else b""),
                              data, count=1)
            zout.writestr(item, data)
    return out.getvalue()


def test_numbers_in_narrow_columns_show_in_full_and_frozen_panes_reach_the_viewer(ctx):
    jim, jane = S["jim"], S["jane"]
    up = done(jim, jim.post(f"/api/folders/{S['fin']}/files", files={"file": ("Narrow.xlsx", narrow_xlsx(ctx.tmp), "application/octet-stream")}))
    assert up["kind"] == "xlsx" and any("drawn a little wider" in n for n in up["notes"]), up
    S["narrow"] = up["id"]
    assert jim.post(f"/api/files/{up['id']}/publish").json() == {"status": "published"}
    key = owner("select storage_key, wrapped_key, aad, names from sheet_layout where file_id = %s", (up["id"],))[0]
    assert key[3] == ["Model", "Notes"]
    from dataroom.crypto import Master, decrypt_bytes
    lay = json.loads(decrypt_bytes(ctx.app.state.store.get(key[0]), Master(ctx.settings.master_key), bytes(key[1]), key[2]))
    model = lay["sheets"][0]
    texts = {t for _, _, _, t in model["cells"]}
    # the cell stored as ### in the upload shows its number; nothing anywhere is ###
    assert {"1,234,567.89", "2,345,678.50", "98,765"} <= texts and not any("#" in t for t in texts)
    assert model["freeze"] == [2, 1] and model["widened"] and all(b <= min(a * 1.5, a + 80) + 1e-9 for _, a, b in model["widened"])
    assert lay["sheets"][1]["freeze"] == [0, 0]
    v = jane.post(f"/api/files/{up['id']}/open").json()
    S["narrow_visit"] = v
    m = jane.get(f"/api/sessions/{v['session_id']}/sheet").json()
    assert [(s["no"], s["name"], s["freeze"]) for s in m["sheets"]] == [(1, "Model", [2, 1]), (2, "Notes", [0, 0])]
    assert m["sheets"][0]["cols"] == model["cols"]                     # the browser lays out the widened widths
    t = jane.get(f"/api/sessions/{v['session_id']}/sheets/1/tile", params={"x": 0, "y": 0, "z": 100, "r": 1})
    assert t.status_code == 200
    assert owner("select recipe from tile_sent where session_id = %s", (v["session_id"],)) == [(sheet.RECIPE,)] and sheet.RECIPE == 2


def test_reading_time_is_kept_per_sheet(ctx):
    jim, jane, priya, v = S["jim"], S["jane"], S["priya"], S["narrow_visit"]
    sid = v["session_id"]
    assert jane.get(f"/api/sessions/{sid}/sheets/2/tile", params={"x": 0, "y": 0}).status_code == 200
    assert jane.post(f"/api/sessions/{sid}/sheets/1/seen", json={"seconds": 20}).status_code == 200
    assert jane.post(f"/api/sessions/{sid}/sheets/1/seen", json={"seconds": 10}).status_code == 200
    assert jane.post(f"/api/sessions/{sid}/sheets/2/seen", json={"seconds": 10}).status_code == 200
    assert jane.post(f"/api/sessions/{sid}/sheets/1/seen", json={"seconds": 5000}).status_code == 422
    assert jane.post(f"/api/sessions/{sid}/sheets/0/seen", json={"seconds": 10}).status_code == 404
    assert priya.post(f"/api/sessions/{sid}/sheets/1/seen", json={"seconds": 10}).status_code == 403    # not her visit
    assert owner("select count(*) from page_view where session_id = %s", (sid,))[0][0] == 0      # sheets are not counted as pages
    rows = jim.get(f"/api/files/{S['narrow']}/reading").json()
    mine = [(r["sheet_no"], r["sheet"], r["sheets"], r["seconds"], r["page_no"]) for r in rows if r["email"].startswith("jane")]
    assert mine == [(1, "Model", 2, 30, None), (2, "Notes", 2, 10, None)], rows
    assert jane.get(f"/api/files/{S['narrow']}/reading").status_code == 403
    # a document read as pages still reports pages
    pages = jim.get(f"/api/files/{S['note']}/reading").json()
    assert all(r["sheet_no"] is None for r in pages)
