"""The API end to end, as three real people would use it: a Surge staff member, two lenders
from different firms, and a seller who may only upload. Everything after the first staff
account is created through the API itself. Tests run in order and build on each other."""
import io
import os
import re
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import psycopg
import pytest
from psycopg.types.json import Jsonb
from PIL import Image

pytest.importorskip("trustmark")
from fastapi.testclient import TestClient  # noqa: E402

from dataroom import copies, mark, robust, worker  # noqa: E402
from uploads import done, settle  # noqa: E402
from dataroom.api import create_app  # noqa: E402
from dataroom.config import Settings  # noqa: E402
from dataroom.crypto import Master, decrypt_bytes  # noqa: E402
from dataroom.mailer import MemoryMailer  # noqa: E402
from test_pipeline import make_pdf  # noqa: E402

OWNER, APP, WORKER = (os.environ.get(k) for k in ("VDR_OWNER_DSN", "VDR_APP_DSN", "VDR_WORKER_DSN"))
pytestmark = pytest.mark.skipif(not (OWNER and APP and WORKER), reason="set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
HDR = {"x-requested-with": "dataroom"}
S = {}                                  # ids and clients shared between the ordered tests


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
    tmp = tmp_path_factory.mktemp("api")
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False)
    mailer = MemoryMailer()
    app = create_app(settings, mailer)
    x = SimpleNamespace(app=app, mailer=mailer, settings=settings, tmp=tmp, client=lambda: TestClient(app, headers=HDR))
    yield x
    app.state.db.close()


def sign_in(ctx, email):
    c = ctx.client()
    assert c.post("/api/auth/start", json={"email": email}).json() == {"sent": True}
    to, _, body = ctx.mailer.sent[-1]
    assert to == email
    assert c.post("/api/auth/verify", json={"email": email, "code": re.search(r"\b(\d{6})\b", body).group(1)}).status_code == 200
    return c


def run_worker(ctx):
    n = 0
    while worker.run_once(WORKER, ctx.app.state.store, Master(ctx.settings.master_key), ctx.settings.mark_key):
        n += 1
    return n


def png(a):
    b = io.BytesIO()
    Image.fromarray(a).save(b, "PNG")
    return b.getvalue()


def test_sign_in_by_emailed_code(ctx):
    anon = ctx.client()
    assert anon.get("/api/rooms").status_code == 401
    assert TestClient(ctx.app).post("/api/auth/start", json={"email": "jim@surge.example"}).status_code == 403   # no header
    assert anon.post("/api/auth/start", json={"email": "nobody@nowhere.example"}).json() == {"sent": True}
    assert ctx.mailer.sent == []                                        # same answer, but nothing was sent

    anon.post("/api/auth/start", json={"email": "jim@surge.example"})
    code = re.search(r"\b(\d{6})\b", ctx.mailer.sent[-1][2]).group(1)
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(4):
        assert anon.post("/api/auth/verify", json={"email": "jim@surge.example", "code": wrong}).status_code == 401
    # the request and four wrong codes are five tries in a row; a sixth would lock the address (test_signin_protection.py)
    assert anon.post("/api/auth/verify", json={"email": "jim@surge.example", "code": code}).status_code == 200
    anon.post("/api/auth/signout")

    S["jim"] = sign_in(ctx, "jim@surge.example")
    me = S["jim"].get("/api/me").json()
    assert me["account"]["is_staff"] and me["account"]["org"] == "Surge Private Equity"
    assert "vdr_s" in S["jim"].cookies and not any(k for k in me["account"] if "hash" in k)
    stored = owner("select token_hash from session")[0][0]
    assert S["jim"].cookies["vdr_s"].encode() not in bytes(stored)      # the token itself is never stored

    sent = len(ctx.mailer.sent)
    other = ctx.client()
    for _ in range(5):                                                  # five requests in a row are allowed; a sixth locks the address
        other.post("/api/auth/start", json={"email": "jim@surge.example"})
    assert len(ctx.mailer.sent) - sent == 5
    last = re.search(r"\b(\d{6})\b", ctx.mailer.sent[-1][2]).group(1)
    assert other.post("/api/auth/verify", json={"email": "jim@surge.example", "code": last}).status_code == 200   # a right code clears the count


def test_staff_set_up_a_room_and_invite_people(ctx):
    jim = S["jim"]
    S["room"] = jim.post("/api/rooms", json={"name": "Project Willow", "kind": "deal", "portal_deal_id": "DL-2291"}).json()["id"]
    r = jim.get(f"/api/rooms/{S['room']}").json()
    S["folders"] = {f["name"]: f["id"] for f in r["folders"]}
    assert len(r["folders"]) == 6 and r["perms"] == []                  # a new room starts with no outside access
    for g, days in [("Lenders", 30), ("Seller", 90)]:
        S[g] = jim.post(f"/api/rooms/{S['room']}/groups", json={"name": g, "days": days}).json()["id"]
        assert jim.patch(f"/api/groups/{S[g]}", json={"can_ask": True}).status_code == 200      # a new group cannot comment or ask until allowed
    assert jim.put(f"/api/folders/{S['folders']['Financials']}/perms/{S['Lenders']}", json={"level": "view"}).status_code == 200
    assert jim.put(f"/api/folders/{S['folders']['Seller uploads']}/perms/{S['Seller']}", json={"level": "upload"}).status_code == 200
    assert jim.put(f"/api/folders/{S['folders']['HR']}/perms/{S['Lenders']}", json={"level": "everything"}).status_code == 400
    before = len(ctx.mailer.sent)
    for email, g in [("jane.okafor@northgate.example", "Lenders"), ("priya.raman@harborridge.example", "Lenders"), ("tom@willowmech.example", "Seller")]:
        assert jim.post(f"/api/groups/{S[g]}/members", json={"email": email}).status_code == 200
    assert jim.post(f"/api/groups/{S['Lenders']}/members", json={"email": "not an email"}).status_code == 400
    assert len(ctx.mailer.sent) - before == 3 and "No file is ever attached" in ctx.mailer.sent[-1][2]
    people = jim.get(f"/api/rooms/{S['room']}/people").json()
    assert {(p["name"], p["org"], p["status"]) for p in people} == {
        ("Jane Okafor", "Northgate", "invited"), ("Priya Raman", "Harborridge", "invited"), ("Tom", "Willowmech", "invited")}
    S["members"] = {p["email"].split("@")[0].split(".")[0]: p["id"] for p in people}


def test_invited_person_sees_nothing_until_they_accept_the_terms(ctx):
    jane = S["jane"] = sign_in(ctx, "jane.okafor@northgate.example")
    assert jane.get("/api/rooms").json() == []
    inv = jane.get("/api/me").json()["invitations"]
    assert [(i["room_name"], i["group_name"]) for i in inv] == [("Project Willow", "Lenders")]
    assert jane.post(f"/api/groups/{inv[0]['group_id']}/accept-terms").status_code == 200
    assert jane.get("/api/me").json()["invitations"] == []
    r = jane.get(f"/api/rooms/{S['room']}").json()
    assert [f["name"] for f in r["folders"]] == ["Financials"] and r["folders"][0]["my_level"] == "view"
    assert not r["is_staff"] and not ({"groups", "perms", "checks"} & set(r))    # who-sees-what is not sent to her at all
    for path in ["people", "activity"]:
        assert jane.get(f"/api/rooms/{S['room']}/{path}").status_code == 403
    assert jane.post("/api/rooms", json={"name": "Mine"}).status_code == 403


def test_uploads_are_checked_before_anyone_can_open_them(ctx):
    jim, jane, fin = S["jim"], S["jane"], S["folders"]["Financials"]
    pdf = make_pdf(ctx.tmp / "cim.pdf", pages=2, active=True).read_bytes()
    up = done(jim, jim.post(f"/api/folders/{fin}/files", files={"file": ("CIM.pdf", pdf, "application/pdf")}))
    assert up["status"] == "unpublished" and up["pages"] == 2 and "scripts" in up["removed"] and "attached files" in up["removed"]
    S["cim"] = up["id"]
    fake = done(jim, jim.post(f"/api/folders/{fin}/files", files={"file": ("Payroll.pdf", b"MZ this is a program", "application/pdf")}))
    assert fake["status"] == "blocked" and "not a real PDF" in fake["reason"]
    sheet = done(jim, jim.post(f"/api/folders/{fin}/files", files={"file": ("Model.xlsx", b"PK\x03\x04rest-of-a-workbook", "application/octet-stream")}))
    assert sheet["status"] == "blocked" and "damaged" in sheet["reason"]          # a workbook name, but not a workbook inside
    assert jane.get(f"/api/rooms/{S['room']}").json()["files"] == []                 # nothing is published yet
    assert jane.post(f"/api/folders/{fin}/files", files={"file": ("x.pdf", pdf, "application/pdf")}).status_code == 403
    assert jane.post(f"/api/files/{S['cim']}/open").status_code == 403
    stored = b"".join(p.read_bytes() for p in (ctx.tmp / "store").rglob("*") if p.is_file())
    assert b"%PDF" not in stored and b"test document" not in stored                  # only ciphertext on disk

    tom = S["tom"] = sign_in(ctx, "tom@willowmech.example")
    tom.post(f"/api/groups/{tom.get('/api/me').json()['invitations'][0]['group_id']}/accept-terms")
    r = tom.get(f"/api/rooms/{S['room']}").json()
    assert [(f["name"], f["can_upload"], f["my_level"]) for f in r["folders"]] == [("Seller uploads", True, None)]
    sent = done(tom, tom.post(f"/api/folders/{S['folders']['Seller uploads']}/files", files={"file": ("AR aging.pdf", pdf, "application/pdf")}))
    assert sent["status"] == "review"                                                # waits for staff, never public
    assert [f["name"] for f in tom.get(f"/api/rooms/{S['room']}").json()["files"]] == ["AR aging.pdf"]
    assert tom.post(f"/api/files/{sent['id']}/publish").status_code == 403
    assert len(jim.get(f"/api/rooms/{S['room']}").json()["files"]) == 4


def test_publish_open_and_read_pages(ctx):
    jim, jane = S["jim"], S["jane"]
    assert jane.post(f"/api/files/{S['cim']}/publish").status_code == 403
    assert jim.post(f"/api/files/{S['cim']}/publish").json() == {"status": "published"}
    assert [f["name"] for f in jane.get(f"/api/rooms/{S['room']}").json()["files"]] == ["CIM.pdf"]
    assert run_worker(ctx) == 1                                          # the spare copy was built before anyone opened it

    v = S["jane_visit"] = jane.post(f"/api/files/{S['cim']}/open").json()
    assert (v["copy_status"], v["pages"], v["pages_done"], v["reused"]) == ("ready", 2, 2, False)
    res = jane.get(f"/api/sessions/{v['session_id']}/pages/1")
    assert res.status_code == 200 and res.headers["content-type"] == "image/webp" and res.headers["cache-control"] == "no-store"
    assert len(res.content) < 600_000
    img = S["jane_page"] = copies.decode(res.content)                    # what her browser draws
    assert img.shape[1] == copies.WIDTH
    store, master = ctx.app.state.store, Master(ctx.settings.master_key)
    base = copies.load_base(store, master, str(v["copy_id"]), 1)
    ref = np.clip(img.astype(np.int16) - mark.dot_layer(base, v["code"], ctx.settings.mark_key).astype(np.int16) + 128, 0, 255).astype(np.uint8)   # the page less its dots
    assert ctx.app.state.store.size("served") == 0                       # nothing kept per visit: a recipe and a pixel hash instead (page_sent)
    assert owner("select width, hashes ? %s from page_sent where session_id = %s and page_no = 1", ("page", v["session_id"])) == [(copies.WIDTH, True)]
    got = mark.read_aligned(img[200:420, 150:520], ref[200:420, 150:520], ctx.settings.mark_key)
    assert got.ok and got.code == v["code"]                              # the page she was sent carries her code
    assert jane.get(f"/api/sessions/{v['session_id']}/pages/3").status_code == 404
    th = jane.get(f"/api/sessions/{v['session_id']}/thumbs/1")
    assert th.status_code == 200 and th.headers["content-type"] == "image/webp" and len(th.content) < 30_000
    assert copies.decode(th.content).shape[1] == copies.THUMB_W               # too small to read
    assert jane.get(f"/api/files/{S['cim']}/redact/text/1").status_code == 403  # where the words are is for staff only
    lay = S["jim"].get(f"/api/files/{S['cim']}/redact/text/1").json()
    assert len(lay["text"]) == len(lay["chars"]) > 100

    priya = S["priya"] = sign_in(ctx, "priya.raman@harborridge.example")
    priya.post(f"/api/groups/{priya.get('/api/me').json()['invitations'][0]['group_id']}/accept-terms")
    assert priya.get(f"/api/sessions/{v['session_id']}/pages/1").status_code == 404      # someone else's visit
    pv = priya.post(f"/api/files/{S['cim']}/open").json()
    assert pv["code"] != v["code"] and pv["copy_status"] != "ready"      # the next spare was queued but not built yet
    assert priya.get(f"/api/sessions/{pv['session_id']}/pages/1").status_code == 202
    assert run_worker(ctx) >= 1
    assert priya.get(f"/api/sessions/{pv['session_id']}/pages/1").status_code == 200
    again = jane.post(f"/api/files/{S['cim']}/open").json()
    assert again["reused"] and again["code"] == v["code"]


def test_reading_time_is_recorded_but_only_shown_to_staff_who_ask(ctx):
    jim, jane, sid = S["jim"], S["jane"], S["jane_visit"]["session_id"]
    assert jane.post(f"/api/sessions/{sid}/pages/1/seen", json={"seconds": 20}).status_code == 200
    assert jane.post(f"/api/sessions/{sid}/pages/1/seen", json={"seconds": 10}).status_code == 200
    assert jane.post(f"/api/sessions/{sid}/pages/1/seen", json={"seconds": 5000}).status_code == 422
    assert S["priya"].post(f"/api/sessions/{sid}/pages/1/seen", json={"seconds": 10}).status_code == 403
    rows = jim.get(f"/api/files/{S['cim']}/reading").json()
    assert [(r["name"], r["page_no"], r["seconds"]) for r in rows if r["name"] == "Jane Okafor"] == [("Jane Okafor", 1, 30)]
    assert jane.get(f"/api/files/{S['cim']}/reading").status_code == 403
    assert "seconds" not in str(jim.get(f"/api/rooms/{S['room']}").json())          # not in the normal room data


def test_comments_reach_only_who_they_were_shared_with(ctx):
    jim, jane, priya, room = S["jim"], S["jane"], S["priya"], S["room"]
    asked = jane.post(f"/api/rooms/{room}/threads", json={"body": "Can you share monthly revenue?", "file_id": S["cim"], "page_no": 1, "visibility": "all"}).json()
    assert asked["visibility"] == "org"                                  # she asked for "all"; it went to her firm and Surge only
    jim.post(f"/api/rooms/{room}/threads", json={"body": "Add-back looks high. Check before the lender call.", "file_id": S["cim"], "page_no": 2})
    note = jim.post(f"/api/rooms/{room}/threads", json={"body": "Management meetings in December.", "visibility": "group", "vis_group_id": S["Lenders"]}).json()
    assert jim.post(f"/api/threads/{asked['id']}/comments", json={"body": "Yes, it is in Financials now."}).status_code == 200

    def seen(c):
        return sorted(t["comments"][0]["body"][:12] for t in c.get(f"/api/rooms/{room}/threads").json())
    assert seen(jim) == ["Add-back loo", "Can you shar", "Management m"]
    assert seen(jane) == ["Can you shar", "Management m"]                # never the internal note
    assert seen(priya) == ["Management m"]                               # same group, other firm: not Jane's question
    assert seen(S["tom"]) == []
    mine = next(t for t in jane.get(f"/api/rooms/{room}/threads?file_id={S['cim']}").json())
    assert [(c["author"], c["staff"], c["mine"]) for c in mine["comments"]] == [("Jane Okafor", False, True), ("Jim Bennett", True, False)]
    assert priya.post(f"/api/threads/{note['id']}/comments", json={"body": "We are free on the 3rd."}).status_code == 403   # would reveal her firm to others
    assert priya.post(f"/api/threads/{asked['id']}/comments", json={"body": "x"}).status_code == 404
    assert jane.post(f"/api/threads/{asked['id']}/resolve").status_code == 403
    assert jim.post(f"/api/threads/{asked['id']}/resolve").status_code == 200


def test_threads_track_what_each_person_has_read_and_who_owns_the_answer(ctx):
    jim, jane, priya, room = S["jim"], S["jane"], S["priya"], S["room"]
    q = jane.post(f"/api/rooms/{room}/threads", json={"body": "Is the FY2025 budget in yet?"}).json()["id"]

    def row(c):
        return next(t for t in c.get(f"/api/rooms/{room}/threads").json() if t["id"] == q)

    def ts(v):
        return datetime.fromisoformat(v.replace("Z", "+00:00"))
    mine = row(jane)
    assert ts(mine["read_at"]) >= ts(mine["comments"][-1]["at"])                 # asking marks it read for the asker
    assert row(jim)["read_at"] is None                                   # new to Surge
    assert jim.post(f"/api/threads/{q}/read").status_code == 200
    assert ts(row(jim)["read_at"]) >= ts(row(jim)["comments"][-1]["at"])
    assert jim.post(f"/api/threads/{q}/comments", json={"body": "Monday."}).status_code == 200
    assert ts(row(jane)["read_at"]) < ts(row(jane)["comments"][-1]["at"])        # Surge's reply is new to her
    assert priya.post(f"/api/threads/{q}/read").status_code == 404       # cannot mark a thread she cannot see
    assert owner("select count(*) from thread_read where thread_id = %s and account_id <> all(select id from account where email in ('jim@surge.example', 'jane.okafor@northgate.example'))", (q,))[0][0] == 0

    jim_id = owner("select id from account where email = 'jim@surge.example'")[0][0]
    jane_id = owner("select id from account where email = 'jane.okafor@northgate.example'")[0][0]
    assert jim.post(f"/api/threads/{q}/assign", json={"account_id": str(jim_id)}).status_code == 200
    assert row(jim)["assignee"] == "Jim Bennett"
    assert row(jane)["assignee"] is None and row(jane)["assignee_id"] is None     # outside people never see who owns it
    assert jim.post(f"/api/threads/{q}/assign", json={"account_id": str(jane_id)}).status_code == 400   # only Surge can own an answer
    assert jane.post(f"/api/threads/{q}/assign", json={"account_id": None}).status_code == 403
    assert jim.post(f"/api/threads/{q}/resolve").status_code == 200 and row(jim)["resolved_at"]
    assert jane.post(f"/api/threads/{q}/reopen").status_code == 403
    assert jim.post(f"/api/threads/{q}/reopen").status_code == 200 and row(jim)["resolved_at"] is None
    assert jim.post(f"/api/threads/{q}/resolve").status_code == 200


def test_staff_can_trace_a_leak_through_the_api(ctx):
    jim, img = S["jim"], S["jane_page"]
    crop = jim.post(f"/api/files/{S['cim']}/trace", files={"image": ("leak.png", png(img[150:260, 140:250]), "image/png")}).json()
    assert crop["found"], crop
    assert crop["person"]["email"] == "jane.okafor@northgate.example" and crop["method"] == "dot code" and crop["page"] == 1
    b = io.BytesIO()
    Image.fromarray(img).save(b, "JPEG", quality=75)
    whole = jim.post(f"/api/files/{S['cim']}/trace", files={"image": ("leak.jpg", b.getvalue(), "image/jpeg")}).json()
    assert whole["found"] and whole["person"]["name"] == "Jane Okafor" and whole["method"] == "robust layer"
    assert jim.post(f"/api/files/{S['cim']}/trace", files={"image": ("x.png", b"not an image", "image/png")}).status_code == 400
    assert S["jane"].post(f"/api/files/{S['cim']}/trace", files={"image": ("leak.png", png(img[:200, :200]), "image/png")}).status_code == 403


def test_pages_at_screen_resolution_come_in_strips_and_are_traced(ctx):
    """13 Nov 2026: the viewer asks for a page at the width it covers on the screen, in strips.
    What was sent is logged as a recipe and a hash, not stored, and built again to trace a leak."""
    jim, jane, v = S["jim"], S["jane"], S["jane_visit"]
    sid, W = v["session_id"], 2432                                      # a 1216 px column on a Retina screen
    url = f"/api/sessions/{sid}/pages/1"
    first = jane.get(url, params={"w": W, "s": 0})
    assert first.status_code == 200 and first.headers["content-type"] == "image/webp" and first.headers["cache-control"] == "no-store"
    H, count = int(first.headers["x-page-height"]), int(first.headers["x-strips"])
    assert count == len(copies.strips(H)) >= 3
    S["served_bytes"] = ctx.app.state.store.size(f"served/{sid}")
    parts = [copies.decode(first.content)] + [copies.decode(jane.get(url, params={"w": W, "s": k}).content) for k in range(1, count)]
    whole = np.vstack(parts)
    assert whole.shape == (H, W, 3) and all(p.shape[0] == copies.STRIP_H for p in parts[:-1])
    assert np.array_equal(parts[0], copies.decode(jane.get(url, params={"w": W, "s": 0}).content))     # asked again: the same pixels

    # the strips are one page: built whole from the recipe, it is the same picture, seams included
    store, master, key = ctx.app.state.store, Master(ctx.settings.master_key), ctx.settings.mark_key
    sk, wk, aad = owner("select storage_key, wrapped_key, aad from file_version where file_id = %s and version = 1", (S["cim"],))[0]
    pdf = decrypt_bytes(store.get(sk), master, bytes(wk), aad)
    label, hashes, height = owner("select label, hashes, height from page_sent where session_id = %s and page_no = 1 and width = %s", (sid, W))[0]
    assert height == H and set(hashes) == {str(k) for k in range(count)} and "jane.okafor@northgate.example" in label
    base = copies.load_base(store, master, str(v["copy_id"]), 1)
    clean, clean_base = copies.render_page(pdf, 1, W), copies.render_page(pdf, 1, copies.WIDTH)
    assert np.array_equal(whole, copies.compose(clean, clean_base, base, v["code"], key, label))
    assert store.size(f"served/{sid}") == S["served_bytes"]            # nothing is stored per width
    # sharp: the page drawn at this width, not the 1224 one stretched; and still light on the page
    assert np.abs(whole.astype(int) - clean.astype(int)).mean() < 1.5
    # the robust layer came across from her 1224 copy and reads at 1224
    small = np.asarray(Image.fromarray(whole).resize((copies.WIDTH, clean_base.shape[0]), Image.LANCZOS))
    assert robust.read(small, key)[0] == v["code"]

    def traced(img, name="leak.png"):
        return jim.post(f"/api/files/{S['cim']}/trace", files={"image": (name, png(img), "image/png")}).json()

    crop = traced(whole[300:520, 280:560])                              # a small pixel-exact screenshot crop, across no tile of the robust layer
    assert crop["found"] and crop["person"]["email"] == "jane.okafor@northgate.example" and (crop["method"], crop["page"]) == ("dot code", 1), crop
    seam = traced(whole[copies.STRIP_H - 110:copies.STRIP_H + 110, 300:640])   # a crop across the join of two strips
    assert seam["found"] and seam["person"]["email"] == "jane.okafor@northgate.example", seam
    im = Image.fromarray(whole)
    zoomed = np.asarray(im.resize((round(W * 0.8), round(H * 0.8)), Image.LANCZOS))[200:1100, 150:1250]     # browser zoom 80 %, part of the page
    got = traced(zoomed)
    assert got["found"] and got["person"]["email"] == "jane.okafor@northgate.example" and got["page"] == 1, got
    # a visit from before this change (the whole page at 1224, stored) is still traced by its dots
    old = traced(S["jane_page"][150:260, 140:250])
    assert old["found"] and old["person"]["email"] == "jane.okafor@northgate.example" and old["method"] == "dot code"
    # a log that does not match what is built is not trusted: the dot code names nobody from it
    owner("update page_sent set hashes = jsonb_set(hashes, '{0}', to_jsonb(repeat('0', 64))) where session_id = %s and width = %s", (sid, W))
    assert not traced(whole[300:520, 280:560])["found"]
    owner("update page_sent set hashes = %s where session_id = %s and width = %s", (Jsonb(hashes), sid, W))

    assert jane.get(url, params={"w": 1000, "s": 0}).status_code == 400          # not on the ladder
    assert jane.get(url, params={"w": 5120, "s": 0}).status_code == 400
    assert jane.get(url, params={"w": W, "s": count}).status_code == 404
    assert S["priya"].get(url, params={"w": W, "s": 0}).status_code == 404       # someone else's visit


def test_the_page_limit_counts_pages_not_strips_or_zoom(ctx):
    jane, sid = S["jane"], S["jane_visit"]["session_id"]
    me = str(owner("select id from account where email = 'jane.okafor@northgate.example'")[0][0])
    owner("delete from page_fetch where session_id = %s", (sid,))

    def fetch(page, width, strip, limit=1):
        with ctx.app.state.db.tx(me) as c:
            return c.execute("select record_fetch(%s, %s, null, 'test', true, %s, %s, %s) as ok", (sid, page, limit, width, strip)).fetchone()["ok"]

    assert [fetch(1, 2432, k) for k in range(4)] == [True] * 4          # four strips of one page are one page
    assert fetch(1, 3072, 0) and fetch(1, 1216, 0)                      # zooming fetches the same page again
    assert not fetch(2, 2432, 0)                                        # a second page within the minute is over a limit of one
    assert fetch(1, 2432, 1)                                            # the page being read still loads
    assert fetch(2, 2432, 0, limit=2)
    assert owner("select count(*), count(*) filter (where throttled) from page_fetch where session_id = %s", (sid,)) == [(9, 1)]
    owner("delete from page_fetch where session_id = %s", (sid,))
    assert [fetch(1, 2432, 0) for _ in range(61)] == [True] * 60 + [False]     # but one page cannot be hammered without end
    owner("delete from page_fetch where session_id = %s", (sid,))
    # through the API: both pages in strips, twice over, with the lowest limit Settings allows
    owner("update account set role = 'admin' where email = 'jim@surge.example'")
    assert S["jim"].patch("/api/settings", json={"page_rate": 10}).status_code == 200
    try:
        codes = [jane.get(f"/api/sessions/{sid}/pages/{p}", params={"w": w, "s": k}).status_code for w in (1856, 2432) for p in (1, 2) for k in range(3)]
    finally:
        assert S["jim"].patch("/api/settings", json={"page_rate": 40}).status_code == 200
    assert codes == [200] * 12
    owner("delete from page_fetch where session_id = %s", (sid,))


def test_pages_fetched_ahead_are_sent_but_not_counted_as_opened(ctx):
    """16 Nov 2026: the viewer fetches the rest of a document in the background (x-prefetch: 1).
    Such a page counts against the page rate and is in the record of what was sent, but is not
    shown as read until the viewer draws it (/shown)."""
    priya, jane = S["priya"], S["jane"]
    v = priya.post(f"/api/files/{S['cim']}/open").json()
    sid, W = v["session_id"], 1216
    assert v["page_rate"] == 40                                          # what the viewer keeps its fetching ahead under
    ahead = priya.get(f"/api/sessions/{sid}/pages/2", params={"w": W, "s": 0}, headers={"x-prefetch": "1"})
    assert ahead.status_code == 200
    assert owner("select count(*) from page_view where session_id = %s", (sid,)) == [(0,)]                      # not read
    assert owner("select page_no, width, strip from page_fetch where session_id = %s", (sid,)) == [(2, W, 0)]   # counted against the rate
    assert owner("select page_no, hashes ? '0' from page_sent where session_id = %s and width = %s", (sid, W)) == [(2, True)]   # recorded as sent
    assert priya.post(f"/api/sessions/{sid}/pages/2/shown").status_code == 200                                  # then drawn
    assert priya.post(f"/api/sessions/{sid}/pages/2/shown").status_code == 200                                  # twice is once
    assert owner("select page_no, seconds from page_view where session_id = %s", (sid,)) == [(2, 0)]
    assert priya.post(f"/api/sessions/{sid}/pages/3/shown").status_code == 404
    assert jane.post(f"/api/sessions/{sid}/pages/1/shown").status_code == 404                                   # someone else's visit
    assert priya.get(f"/api/sessions/{sid}/pages/1", params={"w": W, "s": 0}).status_code == 200               # an ordinary fetch is read
    assert owner("select page_no from page_view where session_id = %s order by 1", (sid,)) == [(1,), (2,)]
    owner("delete from page_fetch where session_id = %s", (sid,))


def test_page_rail_pictures_are_kept_per_copy(ctx):
    """The same person's thumbnails come from what was made on their first visit; another person's copy has its own."""
    priya, jane = S["priya"], S["jane"]
    store, master = ctx.app.state.store, Master(ctx.settings.master_key)
    v1, v2, vj = (who.post(f"/api/files/{S['cim']}/open").json() for who in (priya, priya, jane))
    assert v1["session_id"] != v2["session_id"] and v1["copy_id"] == v2["copy_id"] != vj["copy_id"]
    first = priya.get(f"/api/sessions/{v1['session_id']}/thumbs/1")
    assert first.status_code == 200 and first.headers["content-type"] == "image/webp"
    version = owner("select version from marked_copy where id = %s", (v1["copy_id"],))[0][0]
    key = copies._thumb_key(str(v1["copy_id"]), version, 1)
    assert store.exists(key) and b"WEBP" not in store.get(key)                       # kept, encrypted
    copies._thumbs.clear()
    real = copies.thumbnail
    copies.thumbnail = lambda *a, **k: (_ for _ in ()).throw(AssertionError("made again"))
    try:
        assert priya.get(f"/api/sessions/{v2['session_id']}/thumbs/1").content == first.content     # a later visit: not made again
    finally:
        copies.thumbnail = real
    other = jane.get(f"/api/sessions/{vj['session_id']}/thumbs/1")
    assert other.status_code == 200 and store.exists(copies._thumb_key(str(vj["copy_id"]), version, 1))


def test_pausing_a_person_cuts_them_off_mid_document(ctx):
    jim, jane, sid = S["jim"], S["jane"], S["jane_visit"]["session_id"]
    assert jim.patch(f"/api/memberships/{S['members']['jane']}", json={"status": "paused"}).status_code == 200
    assert jane.get("/api/rooms").json() == []
    assert jane.get(f"/api/sessions/{sid}/pages/2").status_code == 404   # already-open document stops serving pages
    assert jane.post(f"/api/files/{S['cim']}/open").status_code == 403
    assert jim.patch(f"/api/memberships/{S['members']['jane']}", json={"status": "active", "extend_days": 30}).status_code == 200
    assert jane.get(f"/api/sessions/{sid}/pages/2").status_code == 200
    assert jim.post(f"/api/files/{S['cim']}/unpublish").json() == {"status": "unpublished"}
    assert jane.get(f"/api/sessions/{sid}/pages/2").status_code == 404   # unpublishing does the same
    jim.post(f"/api/files/{S['cim']}/publish")


def test_everything_is_in_the_activity_log_and_the_portal_only_receives(ctx):
    acts = {a["action"] for a in S["jim"].get(f"/api/rooms/{S['room']}/activity").json()}
    assert {"room.created", "access.changed", "member.invited", "terms.accepted", "file.uploaded", "file.blocked", "file.published",
            "file.opened", "comment.added", "leak.traced", "member.changed", "file.unpublished"} <= acts
    assert owner("select audit_verify()")[0][0] == 0
    events = [e[0]["type"] for e in owner("select event from portal_outbox order by id")]
    assert events == ["file.published", "file.unpublished", "file.published"]
    with psycopg.connect(APP) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("select * from vdr.portal_outbox")                    # the API cannot even read the outbox


def test_staff_can_preview_a_group_rename_move_and_remove(ctx):
    jim, jane = S["jim"], S["jane"]
    p = jim.get(f"/api/groups/{S['Lenders']}/preview").json()
    assert [f["name"] for f in p["folders"]] == ["Financials"] and [f["name"] for f in p["files"]] == ["CIM.pdf"]
    assert p["hidden"]["folders"] == 5 and p["hidden"]["internal_notes"] == 1 and p["hidden"]["unpublished"] >= 1
    assert jane.get(f"/api/groups/{S['Lenders']}/preview").status_code == 403
    ar = next(f for f in jim.get(f"/api/rooms/{S['room']}").json()["files"] if f["name"] == "AR aging.pdf")
    assert jim.patch(f"/api/files/{ar['id']}", json={"name": "AR aging October.pdf", "folder_id": S["folders"]["Financials"]}).status_code == 200
    moved = next(f for f in jim.get(f"/api/rooms/{S['room']}").json()["files"] if f["id"] == ar["id"])
    assert (moved["name"], moved["status"], moved["folder_id"]) == ("AR aging October.pdf", "unpublished", S["folders"]["Financials"])
    assert all(f["id"] != ar["id"] for f in jane.get(f"/api/rooms/{S['room']}").json()["files"])        # accepted, but still not public
    assert jane.patch(f"/api/files/{S['cim']}", json={"name": "x"}).status_code == 403
    assert jane.delete(f"/api/files/{S['cim']}").status_code == 403
    assert jim.delete(f"/api/files/{ar['id']}").status_code == 200
    assert all(f["id"] != ar["id"] for f in jim.get(f"/api/rooms/{S['room']}").json()["files"])


def test_staff_index_record_and_inbox(ctx):
    """The rooms list, room properties, firm engagement and the questions inbox are staff-only views."""
    jim, jane = S["jim"], S["jane"]
    row = next(r for r in jim.get("/api/rooms").json() if r["id"] == S["room"])
    assert row["people"] >= 2 and row["firms"] >= 2 and row["published"] >= 1 and row["last_activity"]
    assert set(jane.get("/api/rooms").json()[0]) == {"id", "name", "kind", "stage", "closed_at", "files"}   # no counts for outsiders
    assert jim.patch(f"/api/rooms/{S['room']}", json={"stage": "Live", "portal_deal_id": " DL-1 "}).status_code == 200
    assert jim.patch(f"/api/rooms/{S['room']}", json={"stage": "Sold"}).status_code == 400
    assert jim.patch(f"/api/rooms/{S['room']}", json={"name": None}).status_code == 200     # ignored, never blanks the name
    room = jim.get(f"/api/rooms/{S['room']}").json()["room"]
    assert (room["stage"], room["portal_deal_id"], room["name"]) == ("Live", "DL-1", row["name"])
    assert jane.patch(f"/api/rooms/{S['room']}", json={"stage": "On hold"}).status_code == 403
    firms = {f["name"]: f for f in jim.get(f"/api/rooms/{S['room']}/firms").json()}
    assert firms["Northgate"]["documents_opened"] >= 1 and "seconds" not in firms["Northgate"]
    assert jane.get(f"/api/rooms/{S['room']}/firms").status_code == 403
    asked = jane.post(f"/api/rooms/{S['room']}/threads", json={"body": "Is the customer list in the room?"}).json()
    box = jim.get("/api/inbox").json()
    assert [t["author"] for t in box if t["id"] == asked["id"]] == ["Jane Okafor"]
    jim.post(f"/api/threads/{asked['id']}/comments", json={"body": "Next week."})
    assert asked["id"] not in [t["id"] for t in jim.get("/api/inbox").json()]   # answered: off the list
    assert jane.get("/api/inbox").status_code == 403
    assert any(a["action"] == "room.changed" for a in jim.get(f"/api/rooms/{S['room']}/activity").json())


def test_new_versions_and_redaction_keep_history_and_tracing(ctx):
    jim, jane = S["jim"], S["jane"]
    old_sid, old_page = S["jane_visit"]["session_id"], S["jane_page"]
    assert jane.get(f"/api/sessions/{old_sid}/pages/1").status_code == 200
    v2 = make_pdf(ctx.tmp / "cim2.pdf", pages=3).read_bytes()
    assert jane.post(f"/api/files/{S['cim']}/versions", files={"file": ("CIM v2.pdf", v2, "application/pdf")}).status_code == 403
    bad = done(jim, jim.post(f"/api/files/{S['cim']}/versions", files={"file": ("x.pdf", b"MZ program", "application/pdf")}))
    assert bad["stage"] == "held" and "not a real PDF" in bad["reason"] and bad["status"] == "published"   # held; version 1 stays
    up = done(jim, jim.post(f"/api/files/{S['cim']}/versions", files={"file": ("CIM v2.pdf", v2, "application/pdf")}, data={"note": "Updated FY2024 numbers"}))
    assert (up["version"], up["pages"], up["kind"], up["converted"]) == (2, 3, "pdf", False)
    gone = jane.get(f"/api/sessions/{old_sid}/pages/1")
    assert gone.status_code == 409 and gone.json()["status"] == "updated"        # her open copy of version 1 stops; she is offered version 2
    row = next(f for f in jane.get(f"/api/rooms/{S['room']}").json()["files"] if f["id"] == S["cim"])
    assert (row["version"], row["pages"], row["name"]) == (2, 3, "CIM.pdf") and row["updated_at"]
    assert run_worker(ctx) >= 1
    nv = jane.post(f"/api/files/{S['cim']}/open").json()
    assert not nv["reused"] and nv["code"] != S["jane_visit"]["code"] and nv["pages"] == 3

    found = jim.post(f"/api/files/{S['cim']}/redact/find", json={"text": "line 2 of"}).json()
    assert found["pages"] == [1, 2, 3]
    assert jane.post(f"/api/files/{S['cim']}/redact/find", json={"text": "line 2 of"}).status_code == 403
    boxes = [b for b in found["boxes"] if b["page"] == 3]
    run_worker(ctx)                                                     # version 2's next spare is ready
    red = jim.post(f"/api/files/{S['cim']}/redact", json={"boxes": boxes}).json()
    assert red["version"] == 3 and red["redacted_pages"] == [3]
    # that spare is carried to version 3, first in the queue, and only what the redaction changed is marked again (035)
    carried = owner("""select m.id, m.code, j.priority from marked_copy m join job j on (j.payload->>'copy')::uuid = m.id
                       where m.file_id = %s and m.version = 3 and j.payload->>'from' = '2' and m.account_id is null""", (S["cim"],))
    own = owner("select count(*) from marked_copy where file_id = %s and version = 3 and carried_from is not null", (S["cim"],))[0][0]
    assert len(carried) == 1 and carried[0][2] == (20 if own else 10)      # behind Jim's own copy when he had one to carry (037)
    run_worker(ctx)
    assert owner("select status, pages_done, account_id from marked_copy where id = %s", (carried[0][0],))[0] == ("ready", 3, None)
    assert jim.post(f"/api/files/{S['cim']}/redact/find", json={"text": "Page 3: line 2"}).json()["boxes"] == []
    assert len(jim.post(f"/api/files/{S['cim']}/redact/find", json={"text": "Page 2: line 2"}).json()["boxes"]) == 1   # other pages untouched
    assert jim.post(f"/api/files/{S['cim']}/redact", json={"boxes": [{"page": 9, "x": .1, "y": .1, "w": .1, "h": .1}]}).status_code == 400
    hist = jim.get(f"/api/files/{S['cim']}/versions").json()
    assert [(h["version"], h["source"]) for h in hist] == [(3, "redaction"), (2, "upload"), (1, "upload")]
    assert hist[1]["note"] == "Updated FY2024 numbers" and hist[0]["note"].startswith("Redacted 1 area on page 3")
    assert jane.get(f"/api/files/{S['cim']}/versions").status_code == 403

    # a leak from the copy she was given of version 1 is still traced to her
    b = io.BytesIO()
    Image.fromarray(old_page).save(b, "JPEG", quality=80)
    t = jim.post(f"/api/files/{S['cim']}/trace", files={"image": ("leak.jpg", b.getvalue(), "image/jpeg")}).json()
    assert t["found"] and t["person"]["name"] == "Jane Okafor" and (t["version"], t["latest_version"]) == (1, 3)
    acts = [a["action"] for a in jim.get(f"/api/rooms/{S['room']}/activity").json()]
    assert acts.count("file.version_added") == 2
    assert [e[0]["type"] for e in owner("select event from portal_outbox order by id")][-2:] == ["file.updated", "file.updated"]


def test_fast_fetching_is_slowed_and_unusual_visits_are_flagged(ctx):
    jim, jane = S["jim"], S["jane"]
    v = jane.post(f"/api/files/{S['cim']}/open").json()
    run_worker(ctx)                                                      # her copy of the current version is ready
    url, viewer = f"/api/sessions/{v['session_id']}/pages/1", {"x-requested-with": "dataroom"}
    owner("update account set role = 'admin' where email = 'jim@surge.example'")
    assert jim.patch("/api/settings", json={"page_rate": 10}).status_code == 200      # the lowest limit Settings allows
    try:
        codes = [jane.get(url, headers=viewer).status_code for _ in range(14)]
    finally:
        assert jim.patch("/api/settings", json={"page_rate": 40}).status_code == 200
    assert codes == [200] * 10 + [429] * 4                              # slowed, not cut off: the viewer waits and asks again
    assert jane.get(url, headers={"x-requested-with": "dataroom", "sec-fetch-site": "cross-site"}).status_code == 200
    assert jane.get(f"/api/rooms/{S['room']}/flags").status_code == 403
    flags = {f["session_id"]: f for f in jim.get(f"/api/rooms/{S['room']}/flags").json()}
    f = flags[v["session_id"]]
    assert (f["email"], f["throttled"], f["not_from_viewer"]) == ("jane.okafor@northgate.example", 4, 1)
    assert set(f["reasons"]) == {"fetched pages faster than anyone reads", "pages fetched from outside the viewer"}
    assert all(x["email"] != "jim@surge.example" for x in flags.values())        # staff are not flagged


def test_idle_sessions_end_and_sign_out_works(ctx):
    owner("update session set last_seen_at = now() - interval '20 minutes' where account_id = (select id from account where email = 'jane.okafor@northgate.example')")
    assert S["jane"].get("/api/me").status_code == 401                   # 15 minutes idle: sign in again
    assert S["jim"].post("/api/auth/signout").status_code == 200
    assert S["jim"].get("/api/me").status_code == 401
