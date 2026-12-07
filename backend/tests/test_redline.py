"""Comparing two versions of a file (redline): the engine on a sample agreement, the pages it draws,
who may compare (staff; outside people only when the room allows it and only versions they could
open), the marks and tracing on comparison pages, and the audit trail (dataroom/redline.py,
db/migrations/022_compare.sql). Tests run in order and build on each other.
"""
import io
import json
import time

import numpy as np
import pytest
from PIL import Image, ImageDraw

import samples
from dataroom import copies, redline, robust
from dataroom.crypto import Master, decrypt_bytes
from test_sharing import ctx, owner, run_worker, sign_in, upload  # noqa: F401  (ctx is the fixture)
from uploads import done

T = {}
W = 1216                                       # a 608 px column on a Retina screen


def png(a):
    b = io.BytesIO()
    Image.fromarray(a).save(b, "PNG")
    return b.getvalue()


def tokens(text):
    return len(redline.TOKEN.findall(text))


def scan_pdf(path, text, pages=2):
    """A PDF whose pages are only pictures, as a scanner makes them."""
    ims = []
    for k in range(pages):
        im = Image.new("RGB", (1275, 1650), "white")
        d = ImageDraw.Draw(im)
        for i in range(30):
            d.text((120, 150 + 40 * i), f"{text} page {k + 1} line {i + 1}", fill="black")
        ims.append(im)
    ims[0].save(path, "PDF", resolution=150, save_all=True, append_images=ims[1:])
    return path


# ------------------------------------------------------------------ the engine on its own
def test_the_engine_finds_exactly_the_edits_in_a_sample_agreement(ctx):
    files = T["spa"] = samples.spa_files(ctx.tmp / "spa", 0, ("pdf", "docx"))
    a, b = files[(3, "pdf")].read_bytes(), files[(4, "pdf")].read_bytes()
    r = T["result"] = redline.compare(a, b)
    kinds = sorted((c["kind"], c["old_words"], c["new_words"]) for c in r["changes"])
    # draft number, the price in words and in figures, the notice period: replaced; one sentence out,
    # one clause in, the confidentiality clause moved from section 7 to 9. Nothing else.
    assert kinds == sorted([("replace", 1, 1), ("replace", 2, 5), ("replace", 1, 1), ("replace", 3, 5),
                            ("delete", tokens(samples.SPA_DROPPED), 0), ("insert", 0, tokens(samples.SPA_ADDED)),
                            ("move", tokens(samples.SPA_MOVED), tokens(samples.SPA_MOVED))]), kinds
    assert r["counts"] == {"insert": 1, "delete": 1, "replace": 4, "move": 1}
    move = next(c for c in r["changes"] if c["kind"] == "move")
    assert move["old"][0][0] == 1 and move["new"][0][0] == 2               # from page 1 (section 7) to page 2 (section 9)
    # the removed sentence is marked as a whole sentence, not shifted onto the next one's first word
    gone = next(c for c in r["changes"] if c["kind"] == "delete")
    assert gone["old_here"] and not gone["new_here"]
    # the same agreement against itself: nothing
    same = redline.compare(b, b)
    assert same["changes"] == [] and same["marks"] == {"old": {}, "new": {}}
    # what the browser is sent has positions and counts, never the agreement's words
    sent = json.dumps(redline.public(r))
    for word in ("Seller", "Completion", "12,500,000", "solicit", "confidential"):
        assert word not in sent
    assert "marks" not in redline.public(r)


def test_changes_are_drawn_the_familiar_way(ctx):
    r, pdf = T["result"], T["spa"][(4, "pdf")].read_bytes()
    clean = copies.render_page(pdf, 1, copies.WIDTH)
    marks = redline.page_marks(r, "new", 1)
    drawn = redline.draw(clean, marks)
    h, w = clean.shape[:2]
    ins = [m for m in marks if m[0] == "ins"]
    assert ins and all(m[0] in ("ins", "moveto") for m in marks)          # the revised side only shows additions
    _, x0, y0, x1, y1 = max(ins, key=lambda m: (m[3] - m[1]) * (m[4] - m[2]))
    X0, X1, Y0, Y1 = int(x0 * w) + 2, int(x1 * w) - 2, int(y0 * h), int(y1 * h)
    box = drawn[Y0:Y1, X0:X1].astype(int)
    ink = np.abs(box - redline.INK.astype(int)).sum(axis=2) < 30
    assert ink.any(axis=1).sum() >= 1 and ink.mean() > 0.05               # text in the ink colour, with a line under it
    under = [y for y in range(Y0, Y1) if (np.abs(drawn[y, X0:X1].astype(int) - redline.INK.astype(int)).sum(axis=1) < 30).mean() > 0.95]
    assert under and min(under) > Y0 + (Y1 - Y0) * 0.6                    # a full-width underline in the lower part of the line
    outside = np.ones((h, w), bool)
    for _, a0, b0, a1, b1 in marks:
        outside[max(0, int(b0 * h) - 2):int(b1 * h) + 3, max(0, int(a0 * w) - 3):int(a1 * w) + 3] = False
    assert np.array_equal(drawn[outside], clean[outside])                  # nothing else on the page changes
    old = redline.page_marks(r, "old", 1)
    assert old and all(m[0] in ("del", "movefrom") for m in old)          # the earlier side only shows removals


def test_a_scan_cannot_be_compared_yet(ctx):
    a = scan_pdf(ctx.tmp / "scan1.pdf", "Lease")
    b = scan_pdf(ctx.tmp / "scan2.pdf", "Lease amended")
    with pytest.raises(redline.NoText):
        redline.compare(a.read_bytes(), b.read_bytes())
    with pytest.raises(redline.NoText) as e:
        redline.compare(T["spa"][(3, "pdf")].read_bytes(), b.read_bytes())
    assert str(e.value) == "new"


# ------------------------------------------------------------------ through the API
def test_setup(ctx):
    jim = T["jim"] = sign_in(ctx, "jim@surge.example")
    T["room"] = jim.post("/api/rooms", json={"name": "Project Cedar", "kind": "deal"}).json()["id"]
    f = {x["name"]: x["id"] for x in jim.get(f"/api/rooms/{T['room']}").json()["folders"]}
    T["legal"], T["inbox"] = f["Legal"], f["Seller uploads"]
    T["Lenders"] = jim.post(f"/api/rooms/{T['room']}/groups", json={"name": "Lenders", "days": 30}).json()["id"]
    T["Seller"] = jim.post(f"/api/rooms/{T['room']}/groups", json={"name": "Seller", "days": 30}).json()["id"]
    jim.put(f"/api/folders/{T['legal']}/perms/{T['Lenders']}", json={"level": "view"})
    jim.put(f"/api/folders/{T['inbox']}/perms/{T['Seller']}", json={"level": "upload"})
    for email, g in (("jane@northgate.example", "Lenders"), ("priya@harborridge.example", "Lenders"), ("tom@cedarworks.example", "Seller")):
        jim.post(f"/api/groups/{T[g]}/members", json={"email": email})
        k = email.split("@")[0]
        T[k] = sign_in(ctx, email)
        for inv in T[k].get("/api/me").json()["invitations"]:
            T[k].post(f"/api/groups/{inv['group_id']}/accept-terms")
        T[k + "_id"] = str(owner("select id from account where email = %s", (email,))[0][0])
    # The SPA goes up as Word draft 3, is published, and Jane reads it; then Word draft 4 replaces it.
    up = upload(jim, T["legal"], T["spa"][(3, "docx")], "SPA.docx")
    T["spa_id"] = up["id"]
    assert jim.post(f"/api/files/{T['spa_id']}/publish").json() == {"status": "published"}
    run_worker(ctx)
    T["jane_v1"] = T["jane"].post(f"/api/files/{T['spa_id']}/open").json()
    v2 = done(jim, jim.post(f"/api/files/{T['spa_id']}/versions", files={"file": ("SPA v4.docx", T["spa"][(4, "docx")].read_bytes(), "application/octet-stream")}))
    assert v2["stage"] == "ready" and v2["version"] == 2, v2
    run_worker(ctx)
    # a scanned lease in two versions, and a one-version file
    T["scan_id"] = upload(jim, T["legal"], scan_pdf(ctx.tmp / "lease1.pdf", "Lease"), "Lease.pdf")["id"]
    done(jim, jim.post(f"/api/files/{T['scan_id']}/versions", files={"file": ("Lease.pdf", scan_pdf(ctx.tmp / "lease2.pdf", "Lease v2").read_bytes(), "application/pdf")}))
    T["one_id"] = upload(jim, T["legal"], T["spa"][(3, "pdf")], "Single.pdf")["id"]


def test_staff_compare_word_drafts_and_get_marked_pages(ctx):
    jim = T["jim"]
    vs = jim.get(f"/api/files/{T['spa_id']}/compare").json()
    assert [v["version"] for v in vs["versions"]] == [2, 1] and vs["room_allows"] and vs["current"] == 2
    t = time.process_time()
    r = jim.post(f"/api/files/{T['spa_id']}/compare", json={"old": 1, "new": 2})
    T["compare_cpu"] = time.process_time() - t
    assert r.status_code == 200, r.text
    c = T["jim_cmp"] = r.json()
    # Word files are compared through their text: the converted drafts give the same seven changes
    assert c["counts"] == T["result"]["counts"] and len(c["changes"]) == 7
    assert c["old"]["pages"] == c["new"]["pages"] == T["result"]["pages"][0]
    assert "marks" not in c and "Seller" not in r.text and "12,500,000" not in r.text
    # Jim never had a copy of version 1: one is built for him now, like a second reader's
    assert c["old"]["copy_status"] in ("queued", "building") and c["new"]["copy_status"] in ("ready", "queued", "building")
    url = f"/api/compare/sessions/{c['old']['session_id']}/pages/1"
    assert jim.get(url, params={"w": W, "s": 0}).status_code == 202        # being prepared
    run_worker(ctx)
    for side in ("old", "new"):
        sid = c[side]["session_id"]
        url = f"/api/compare/sessions/{sid}/pages/1"
        first = jim.get(url, params={"w": W, "s": 0})
        assert first.status_code == 200 and first.headers["content-type"] == "image/webp" and first.headers["cache-control"] == "no-store"
        H, count = int(first.headers["x-page-height"]), int(first.headers["x-strips"])
        whole = np.vstack([copies.decode(first.content)] + [copies.decode(jim.get(url, params={"w": W, "s": k}).content) for k in range(1, count)])
        assert whole.shape == (H, W, 3)
        T[f"jim_{side}_page"] = whole
    assert jim.get(url, params={"w": 1000, "s": 0}).status_code == 400   # not on the ladder
    assert jim.get(f"/api/compare/sessions/{c['new']['session_id']}/pages/99", params={"w": W}).status_code == 404
    # someone else's comparison visit is not theirs to fetch
    assert T["jane"].get(url, params={"w": W, "s": 0}).status_code == 404
    # comparing a version with itself, or backwards, is refused
    assert jim.post(f"/api/files/{T['spa_id']}/compare", json={"old": 2, "new": 1}).status_code == 400
    assert jim.post(f"/api/files/{T['spa_id']}/compare", json={"old": 1, "new": 9}).status_code == 404
    assert jim.post(f"/api/files/{T['one_id']}/compare", json={"old": 1, "new": 2}).status_code == 404


def test_comparison_pages_carry_the_viewers_marks_exactly(ctx):
    """Each side is the clean page with the changes drawn in, then the robust layer from the person's
    copy of that version, the visible line and the dot code: compose(), exactly as the viewer."""
    c, store, master, key = T["jim_cmp"], ctx.app.state.store, Master(ctx.settings.master_key), ctx.settings.mark_key
    rows = owner("""select vs.id, m.id, m.code, m.version from view_session vs join marked_copy m on m.id = vs.copy_id
                    where vs.id in (%s, %s)""", (c["old"]["session_id"], c["new"]["session_id"]))
    result = redline.get_result(store, master, T["spa_id"], 1, 2, None, None)          # stored: not compared again
    for sid, copy_id, code, version in rows:
        side = "old" if version == 1 else "new"
        sk, wk, aad = owner("select storage_key, wrapped_key, aad from file_version where file_id = %s and version = %s", (T["spa_id"], version))[0]
        pdf = decrypt_bytes(store.get(sk), master, bytes(wk), aad)
        label, = owner("select label from page_sent where session_id = %s and page_no = 1 and width = %s", (sid, W))[0]
        assert "jim@surge.example" in label and f"{code[:4]}-{code[4:]}" in label
        clean, clean_base = copies.render_page(pdf, 1, W), copies.render_page(pdf, 1, copies.WIDTH)
        base = copies.load_base(store, master, str(copy_id), 1)
        expect = copies.compose(redline.draw(clean, redline.page_marks(result, side, 1)), clean_base, base, code, key, label)
        whole = T[f"jim_{side}_page"]
        assert np.array_equal(whole, expect)
        # the changes are there: ink-coloured text on the page, where a clean page has none
        assert (np.abs(whole.astype(int) - redline.INK.astype(int)).sum(axis=2) < 40).sum() > 500
        # the robust layer came across from his copy of that version
        small = np.asarray(Image.fromarray(whole).resize((copies.WIDTH, clean_base.shape[0]), Image.LANCZOS))
        assert robust.read(small, key)[0] == code


def test_a_scanned_version_says_plainly_it_cannot_be_compared(ctx):
    r = T["jim"].post(f"/api/files/{T['scan_id']}/compare", json={"old": 1, "new": 2})
    assert r.status_code == 422
    assert r.json()["detail"] == ("Version 1 is a scanned document, so its words cannot be compared yet. "
                                  "Comparing scans needs text recognition, which is being built.")
    assert not owner("select 1 from compare_visit where file_id = %s", (T["scan_id"],))     # no visit was opened


def test_a_spreadsheet_is_not_compared_while_it_is_shown_as_a_sheet(ctx):
    """Spreadsheets are drawn as sheet tiles (sheet_api.py), not pages, so comparing their PDF pages
    would not match what readers see. Until cells are compared the API says so plainly."""
    jim = T["jim"]
    fid = done(jim, jim.post(f"/api/folders/{T['legal']}/files", files={"file": ("Model.csv", b"Year,Revenue\n2025,100\n", "text/csv")}))["id"]
    r = done(jim, jim.post(f"/api/files/{fid}/versions", files={"file": ("Model.csv", b"Year,Revenue\n2025,120\n", "text/csv")}))
    assert r["stage"] == "ready", r
    assert jim.get(f"/api/files/{fid}/compare").json()["sheet"] is True
    assert jim.get(f"/api/files/{T['spa_id']}/compare").json()["sheet"] is False
    r = jim.post(f"/api/files/{fid}/compare", json={"old": 1, "new": 2})
    assert r.status_code == 422
    assert r.json()["detail"] == "Spreadsheets cannot be compared yet. They are shown as sheets, and comparing them cell by cell is not built."
    assert not owner("select 1 from compare_visit where file_id = %s", (fid,))


def test_outside_people_cannot_compare_until_the_room_allows_it(ctx):
    jim, jane = T["jim"], T["jane"]
    assert jim.get(f"/api/rooms/{T['room']}/settings").json()["room"]["outside_compare"] is False     # off by default
    vs = jane.get(f"/api/files/{T['spa_id']}/compare").json()
    assert vs == {"versions": [], "current": 2, "room_allows": False, "sheet": False}
    r = jane.post(f"/api/files/{T['spa_id']}/compare", json={"old": 1, "new": 2})
    assert r.status_code == 403 and r.json()["detail"] == "Comparing versions is not turned on in this room"
    assert jane.get(f"/api/rooms/{T['room']}").json()["room"]["outside_compare"] is False
    # outside people cannot switch it on; a staff role without room settings cannot either
    assert jane.patch(f"/api/rooms/{T['room']}", json={"outside_compare": True}).status_code == 403
    owner("insert into account (email, name, org_id, is_staff, role) values ('rita@surge.example', 'Rita Read', '00000000-0000-4000-a000-000000000001', true, 'read_only')")
    rita = T["rita"] = sign_in(ctx, "rita@surge.example")
    r = rita.patch(f"/api/rooms/{T['room']}", json={"outside_compare": True})
    assert r.status_code == 403 and r.json()["detail"] == "Your role cannot change room settings"
    # a staff member with only read access may still compare (they can see every version)
    assert [v["version"] for v in rita.get(f"/api/files/{T['spa_id']}/compare").json()["versions"]] == [2, 1]
    assert jim.patch(f"/api/rooms/{T['room']}", json={"outside_compare": True}).status_code == 200
    assert jane.get(f"/api/rooms/{T['room']}").json()["room"]["outside_compare"] is True


def test_outside_people_compare_only_versions_they_could_open(ctx):
    jane, priya, tom = T["jane"], T["priya"], T["tom"]
    # Jane read version 1 while it was current, and version 2 is current: both
    vs = jane.get(f"/api/files/{T['spa_id']}/compare").json()
    assert [v["version"] for v in vs["versions"]] == [2, 1] and vs["room_allows"]
    assert all(v["by_name"] is None and v["note"] is None for v in vs["versions"])     # staff details stay with staff
    # Priya never opened version 1: only the current one, so nothing to compare
    assert [v["version"] for v in priya.get(f"/api/files/{T['spa_id']}/compare").json()["versions"]] == [2]
    r = priya.post(f"/api/files/{T['spa_id']}/compare", json={"old": 1, "new": 2})
    assert r.status_code == 403 and r.json()["detail"] == "You can compare the current version and earlier versions you have opened"
    # Tom (the seller) cannot see the file at all
    assert tom.get(f"/api/files/{T['spa_id']}/compare").status_code == 404
    assert tom.post(f"/api/files/{T['spa_id']}/compare", json={"old": 1, "new": 2}).status_code == 404
    r = jane.post(f"/api/files/{T['spa_id']}/compare", json={"old": 1, "new": 2})
    assert r.status_code == 200, r.text
    c = T["jane_cmp"] = r.json()
    # her old side is her own copy of version 1, the same one she read: same code, nothing new built
    old_copy = owner("select copy_id from view_session where id = %s", (c["old"]["session_id"],))[0][0]
    assert str(old_copy) == str(T["jane_v1"]["copy_id"]) and c["old"]["code"] == T["jane_v1"]["code"]
    run_worker(ctx)
    for side in ("old", "new"):
        url = f"/api/compare/sessions/{c[side]['session_id']}/pages/1"
        first = jane.get(url, params={"w": W, "s": 0})
        assert first.status_code == 200, first.text
        count = int(first.headers["x-strips"])
        T[f"jane_{side}_page"] = np.vstack([copies.decode(first.content)] + [copies.decode(jane.get(url, params={"w": W, "s": k}).content) for k in range(1, count)])
    T["jane_url"] = f"/api/compare/sessions/{c['new']['session_id']}/pages/1"


def test_taking_access_away_stops_comparison_pages_at_once(ctx):
    jim, jane, url = T["jim"], T["jane"], T["jane_url"]
    share = f"/api/files/{T['spa_id']}/share/people/{T['jane_id']}"
    assert jim.put(share, json={"hidden": True}).status_code == 200            # the file hidden from her
    assert jane.get(url, params={"w": W, "s": 0}).status_code == 404
    assert jane.post(f"/api/files/{T['spa_id']}/compare", json={"old": 1, "new": 2}).status_code == 404
    assert jim.delete(share).status_code == 200
    assert jane.get(url, params={"w": W, "s": 0}).status_code == 200
    assert jim.patch(f"/api/rooms/{T['room']}", json={"outside_compare": False}).status_code == 200    # the room switch off
    assert jane.get(url, params={"w": W, "s": 0}).status_code == 404
    assert jim.patch(f"/api/rooms/{T['room']}", json={"outside_compare": True}).status_code == 200
    assert jane.get(url, params={"w": W, "s": 0}).status_code == 200
    assert jim.post(f"/api/files/{T['spa_id']}/unpublish").status_code == 200
    assert jane.get(url, params={"w": W, "s": 0}).status_code == 404
    assert jane.get(f"/api/files/{T['spa_id']}/compare").status_code == 404
    jim.post(f"/api/files/{T['spa_id']}/publish")
    assert jane.get(url, params={"w": W, "s": 0}).status_code == 200


def test_a_leaked_comparison_page_is_traced_to_the_person(ctx):
    jim, jane = T["jim"], T["jane"]

    def traced(img):
        return jim.post(f"/api/files/{T['spa_id']}/trace", files={"image": ("leak.png", png(img), "image/png")}).json()

    new, old = T["jane_new_page"], T["jane_old_page"]
    h = new.shape[0]
    added = next(ch for ch in T["jane_cmp"]["changes"] if ch["kind"] == "insert")["new"][0]     # the added clause, with its marks
    ya = int(added[2] * h)
    crop = traced(new[max(0, ya - 40):ya + 180, 300:580])                  # a small pixel-exact crop over marked words
    assert crop["found"] and crop["person"]["email"] == "jane@northgate.example" and crop["method"] == "dot code", crop
    assert crop["version"] == 2
    gone = next(ch for ch in T["jane_cmp"]["changes"] if ch["kind"] == "delete")["old"][0]
    y = int(gone[2] * old.shape[0])
    crop = traced(old[max(0, y - 40):y + 180, 300:580])                    # the earlier side: struck-through words, version 1
    assert crop["found"] and crop["person"]["email"] == "jane@northgate.example" and crop["version"] == 1, crop
    b = io.BytesIO()
    Image.fromarray(new).save(b, "JPEG", quality=80)                        # a whole page, compressed: the robust layer
    whole = jim.post(f"/api/files/{T['spa_id']}/trace", files={"image": ("leak.jpg", b.getvalue(), "image/jpeg")}).json()
    assert whole["found"] and whole["person"]["email"] == "jane@northgate.example" and whole["method"] == "robust layer", whole
    jims = traced(T["jim_new_page"][max(0, ya - 40):ya + 180, 300:580])
    assert jims["found"] and jims["person"]["email"] == "jim@surge.example", jims
    assert jane.post(f"/api/files/{T['spa_id']}/trace", files={"image": ("leak.png", png(new[:200, :200]), "image/png")}).status_code == 403


def test_every_comparison_is_in_the_audit_trail(ctx):
    jim = T["jim"]
    rows = owner("""select a.email, d.detail->>'from', d.detail->>'to', d.detail->>'file' from audit d join account a on a.id = d.actor_id
                    where d.action = 'file.compared' order by d.id""")
    assert [(e, f, t, fid) for e, f, t, fid in rows] == [("jim@surge.example", "1", "2", T["spa_id"]), ("jane@northgate.example", "1", "2", T["spa_id"])]
    acts = jim.get(f"/api/rooms/{T['room']}/activity").json()
    compared = [a for a in acts if a["action"] == "file.compared"]
    assert len(compared) == 2 and {a["detail"]["from"] for a in compared} == {1}
    changed = [a["detail"] for a in acts if a["action"] == "room.changed" and "outside_compare" in a["detail"]]
    assert {d["outside_compare"] for d in changed} == {True, False}
    # each comparison is two visits, one per side, each logged page by page like the viewer's
    assert owner("select count(*) from view_session where compare_id is not null")[0][0] == 4
    assert owner("select count(*) from page_sent ps join view_session vs on vs.id = ps.session_id where vs.compare_id is not null")[0][0] >= 4
    assert owner("select count(*) from page_fetch pf join view_session vs on vs.id = pf.session_id where vs.compare_id is not null")[0][0] >= 4
    assert owner("select audit_verify()")[0][0] == 0
    # outside people see their own comparisons only; the trail stays staff knowledge
    assert T["jane"].get(f"/api/rooms/{T['room']}/activity").status_code == 403


def test_timing_report(ctx):
    """CPU time per page compared, printed for docs/DECISIONS.md (not an assertion). A long agreement,
    about 40 pages, with the same seven edits. Finding the changes is done once per pair of versions
    and stored; each page served then costs what a viewer page costs (render, marks, compose) plus
    drawing the changes into it."""
    files = samples.spa_files(ctx.tmp / "spa40", 200, ("pdf",))
    a, b = files[(3, "pdf")].read_bytes(), files[(4, "pdf")].read_bytes()
    t = time.process_time()
    r = redline.compare(a, b)
    find = time.process_time() - t
    pages = max(r["pages"])
    width = 2432                                                       # a 1216 px column on a Retina screen
    render = draw = 0.0
    for side, pdf in (("old", a), ("new", b)):
        for n in range(1, r["pages"][0 if side == "old" else 1] + 1):
            t = time.process_time()
            clean = copies.render_page(pdf, n, width)
            render += time.process_time() - t
            t = time.process_time()
            redline.draw(clean, redline.page_marks(r, side, n))
            draw += time.process_time() - t
    served = sum(r["pages"])
    print(f"\nTIMING {r['pages'][0]}+{r['pages'][1]} pages, {sum(r['words'])} words, changes {r['counts']}\n"
          f"  find the changes: {find:.3f} s CPU once, {find / pages * 1000:.1f} ms a page\n"
          f"  render a {width} px page (the viewer pays this too): {render / served * 1000:.1f} ms a page\n"
          f"  draw the changes into it (extra over the viewer): {draw / served * 1000:.1f} ms a page\n"
          f"  compare call through the API, 2 pages, two Word drafts: {T['compare_cpu'] * 1000:.0f} ms CPU")
    assert r["counts"] == T["result"]["counts"] and pages >= 30
