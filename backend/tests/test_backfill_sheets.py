"""The one-off backfill (dataroom/backfill_sheets.py): spreadsheets uploaded before the sheet view
have no layout. They are uploaded here the old way (the layout step does nothing, as before 13 Nov),
then the backfill reads their kept originals through the document service, and an outside reader
is served tiles of them. Tests run in order."""
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import psycopg
import pytest
from PIL import Image

from fastapi.testclient import TestClient

from dataroom import backfill_sheets, convert, sheet, sheet_api
from dataroom.api import create_app
from dataroom.config import Settings
from dataroom.crypto import Master, decrypt_bytes
from dataroom.mailer import MemoryMailer
from test_sheets_api import model_csv, sign_in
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
    tmp = tmp_path_factory.mktemp("backfill")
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
    run = lambda **kw: backfill_sheets.run(OWNER, app.state.store, Master(settings.master_key), spool, out=S.setdefault("out", []).append, **kw)  # noqa: E731
    yield SimpleNamespace(app=app, mailer=mailer, settings=settings, tmp=tmp, spool=spool, run=run, client=lambda: TestClient(app, headers=HDR))
    stop.set()
    app.state.db.close()


def layouts():
    return {(r[0], r[1]): r[2] for r in owner("select file_id::text, version, storage_key from sheet_layout")}


def test_spreadsheets_uploaded_the_old_way_have_no_layout(ctx):
    jim = S["jim"] = sign_in(ctx, "jim@surge.example")
    S["room"] = jim.post("/api/rooms", json={"name": "Project Cedar", "kind": "deal"}).json()["id"]
    S["birch_room"] = jim.post("/api/rooms", json={"name": "Project Birch", "kind": "deal"}).json()["id"]
    fin = S["fin"] = {f["name"]: f["id"] for f in jim.get(f"/api/rooms/{S['room']}").json()["folders"]}["Financials"]
    bfin = {f["name"]: f["id"] for f in jim.get(f"/api/rooms/{S['birch_room']}").json()["folders"]}["Financials"]
    made = samples.office_samples(ctx.tmp / "samples")
    up = lambda folder, name, data: done(jim, jim.post(f"/api/folders/{folder}/files", files={"file": (name, data, "application/octet-stream")}))  # noqa: E731

    # Before 13 Nov an upload kept the PDF and the original, and no layout.
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(sheet_api, "build_layout", lambda *a, **k: None)
        S["model"] = up(fin, "Cedar model.csv", model_csv(7))["id"]
        S["willow"] = up(fin, "Willow.xlsx", made["xlsx"].read_bytes())["id"]
        v2 = done(jim, jim.post(f"/api/files/{S['willow']}/versions", files={"file": ("Willow.xls", made["xls"].read_bytes(), "application/octet-stream")},
                                data={"note": "Old Excel"}))
        assert v2["version"] == 2 and v2["kind"] == "xls"
        S["broken"] = up(fin, "Broken.ods", made["ods"].read_bytes())["id"]
        S["birch"] = up(bfin, "Birch model.csv", model_csv(99))["id"]
        S["note"] = up(fin, "Note.txt", b"Call notes\nNothing to see\n")["id"]
    # One uploaded today, the same numbers as Cedar model: it has its layout already.
    S["twin"] = up(fin, "Cedar twin.csv", model_csv(7))["id"]
    S["twin_key"] = layouts()[(S["twin"], 1)]
    assert set(layouts()) == {(S["twin"], 1)}
    kinds = dict(owner("select file_id::text, kind from file_original where (file_id, version) in (select id, version from file)"))
    assert [kinds[S[k]] for k in ("model", "willow", "broken", "birch", "twin")] == ["csv", "xls", "ods", "csv", "csv"]
    # Broken.ods: its kept original no longer decrypts
    key = owner("select storage_key from file_original where file_id = %s", (S["broken"],))[0][0]
    ctx.app.state.store.put(key, b"not what was stored")

    # a reader opening it today gets pages only
    for f in (S["model"], S["willow"]):
        assert jim.post(f"/api/files/{f}/publish").json() == {"status": "published"}
    S["group"] = jim.post(f"/api/rooms/{S['room']}/groups", json={"name": "Lenders", "days": 30}).json()["id"]
    assert jim.put(f"/api/folders/{fin}/perms/{S['group']}", json={"level": "view"}).status_code == 200
    assert jim.post(f"/api/groups/{S['group']}/members", json={"email": "jane.okafor@northgate.example"}).status_code == 200
    jane = S["jane"] = sign_in(ctx, "jane.okafor@northgate.example")
    jane.post(f"/api/groups/{jane.get('/api/me').json()['invitations'][0]['group_id']}/accept-terms")
    before = jane.post(f"/api/files/{S['model']}/open").json()
    assert before["sheet"] is False and jane.get(f"/api/sessions/{before['session_id']}/sheet").status_code == 404


def test_a_dry_run_lists_them_and_changes_nothing(ctx):
    audit = owner("select count(*) from audit")[0][0]
    S["out"] = []
    got = ctx.run(dry_run=True)
    assert got == {"found": 4, "built": 0, "failed": 1, "skipped": 0}, S["out"]
    assert sorted(l.split()[0] for l in S["out"][:-1]) == ["failed", "would", "would", "would"]
    assert any(S["broken"] in l and l.startswith("failed") for l in S["out"])
    assert "Dry run: nothing was changed" in S["out"][-1]
    assert set(layouts()) == {(S["twin"], 1)} and owner("select count(*) from audit")[0][0] == audit


def test_one_room_then_all_rooms_and_a_bad_file_does_not_stop_the_rest(ctx):
    S["out"] = []
    assert ctx.run(room="project cedar") == {"found": 3, "built": 2, "failed": 1, "skipped": 0}, S["out"]
    assert set(layouts()) == {(S["twin"], 1), (S["model"], 1), (S["willow"], 2)}            # the current version only, and not Birch
    assert S["out"][-1] == "3 spreadsheets without a sheet view in room 'project cedar': 2 built, 1 failed, 0 skipped."
    S["out"] = []
    assert ctx.run() == {"found": 2, "built": 1, "failed": 1, "skipped": 0}, S["out"]
    done = layouts()
    assert set(done) == {(S["twin"], 1), (S["model"], 1), (S["willow"], 2), (S["birch"], 1)}
    assert done[(S["twin"], 1)] == S["twin_key"]                                           # a file that had its layout is left alone
    # run again: nothing new, nothing doubled
    S["out"] = []
    assert ctx.run() == {"found": 1, "built": 0, "failed": 1, "skipped": 0}
    assert layouts() == done and owner("select count(*) from sheet_layout")[0][0] == 4

    log = owner("select actor_id, room_id::text, detail from audit where action = 'file.sheet_layout_added' order by id")
    assert [(d["file"], d["version"]) for _, _, d in log] == [(S["model"], 1), (S["willow"], 2), (S["birch"], 1)]
    assert all(a is None and d["by"] == "backfill_sheets" for a, _, d in log)
    assert [r for _, r, _ in log] == [S["room"], S["room"], S["birch_room"]]
    assert {d["file"]: d["sheets"] for _, _, d in log} == {S["model"]: 1, S["willow"]: 2, S["birch"]: 1}
    n = owner("select count(*) from sheet_number where file_id = %s", (S["birch"],))[0][0]
    assert n > 2000                                                                        # its numbers are indexed for tracing


def test_the_layout_is_the_one_an_upload_makes(ctx):
    master, store = Master(ctx.settings.master_key), ctx.app.state.store

    def lay(fid):
        k = owner("select storage_key, wrapped_key, aad from sheet_layout where file_id = %s", (fid,))[0]
        return json.loads(decrypt_bytes(store.get(k[0]), master, bytes(k[1]), k[2]))
    mine, twin = lay(S["model"]), lay(S["twin"])
    assert mine["sheets"][0].pop("name") == "Cedar model" and twin["sheets"][0].pop("name") == "Cedar twin"
    assert mine == twin
    nums = lambda f: owner("select sheet_no, row_no, col_no, digits from sheet_number where file_id = %s order by 1, 2, 3", (f,))  # noqa: E731
    assert nums(S["model"]) == nums(S["twin"])


def test_the_tile_route_serves_the_backfilled_sheets(ctx):
    jane = S["jane"]
    v = jane.post(f"/api/files/{S['model']}/open").json()
    assert v["sheet"] is True
    m = jane.get(f"/api/sessions/{v['session_id']}/sheet").json()
    assert [s["name"] for s in m["sheets"]] == ["Cedar model"] and len(m["sheets"][0]["cols"]) == 15
    res = jane.get(f"/api/sessions/{v['session_id']}/sheets/1/tile", params={"x": 0, "y": 0, "z": 100, "r": 1})
    assert res.status_code == 200 and res.headers["content-type"] == "image/png"
    img = np.asarray(Image.open(io.BytesIO(res.content)).convert("RGB"))
    assert img.shape == (sheet.TILE, sheet.TILE, 3) and (img < 80).any()

    w = jane.post(f"/api/files/{S['willow']}/open").json()                                  # version 2, the old .xls
    assert w["sheet"] is True
    assert [(t["no"], t["name"]) for t in jane.get(f"/api/sessions/{w['session_id']}/sheet").json()["sheets"]] == [(1, "PL"), (2, "Customers")]
    assert jane.get(f"/api/sessions/{w['session_id']}/sheets/2/tile").status_code == 200


def test_the_command_line(ctx):
    backend = Path(__file__).parents[1]
    env = {k: v for k, v in os.environ.items() if k != "VDR_OWNER_DSN"}
    helped = subprocess.run([sys.executable, "-m", "dataroom.backfill_sheets", "--help"], cwd=backend, capture_output=True, text=True)
    assert helped.returncode == 0 and "--dry-run" in helped.stdout and "--room" in helped.stdout
    bare = subprocess.run([sys.executable, "-m", "dataroom.backfill_sheets", "--dry-run"], cwd=backend, env=env, capture_output=True, text=True)
    assert bare.returncode == 2 and "VDR_OWNER_DSN is not set" in bare.stderr
    env = {**os.environ, "VDR_MASTER_KEY": ctx.settings.master_key.hex(), "VDR_STORE_DIR": ctx.settings.store_dir, "VDR_CONVERT_DIR": str(ctx.spool)}
    nobody = subprocess.run([sys.executable, "-m", "dataroom.backfill_sheets", "--room", "No such room"], cwd=backend, env=env, capture_output=True, text=True)
    assert nobody.returncode == 2 and "No room is named" in nobody.stderr
    dry = subprocess.run([sys.executable, "-m", "dataroom.backfill_sheets", "--dry-run"], cwd=backend, env=env, capture_output=True, text=True)
    assert dry.returncode == 1 and S["broken"] in dry.stdout and dry.stdout.strip().endswith("Dry run: nothing was changed."), dry.stdout + dry.stderr
