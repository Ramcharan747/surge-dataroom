"""Subfolders, one person set apart from their firm, downloads, alerts, stars, search, portfolio
company rooms, sharing a file with a new email and notifying people (014_files_upgrade.sql,
docs/FILES_UPGRADE.md). Tests run in order and build on each other.
"""
import io

import pikepdf

from test_pipeline import make_pdf
from test_sharing import ctx, owner, run_worker, sign_in, upload  # noqa: F401  (ctx is the fixture)

T = {}


def folders(client, room=None):
    return {f["name"]: f for f in client.get(f"/api/rooms/{room or T['room']}").json()["folders"]}


def files(client, room=None):
    return {f["name"]: f for f in client.get(f"/api/rooms/{room or T['room']}").json()["files"]}


def mails_to(ctx, email):
    return [m for m in ctx.mailer.sent if m[0] == email]


def test_setup(ctx, tmp_path):
    jim = T["jim"] = sign_in(ctx, "jim@surge.example")
    T["room"] = jim.post("/api/rooms", json={"name": "Project Alder", "kind": "deal"}).json()["id"]
    f = folders(jim)
    assert list(f)[:2] == ["Financials", "Legal"]                 # the template no longer types numbers
    T["fin"], T["inbox"] = f["Financials"]["id"], f["Seller uploads"]["id"]
    T["Lenders"] = jim.post(f"/api/rooms/{T['room']}/groups", json={"name": "Lenders", "days": 30}).json()["id"]
    T["Seller"] = jim.post(f"/api/rooms/{T['room']}/groups", json={"name": "Seller", "days": 30}).json()["id"]
    jim.put(f"/api/folders/{T['fin']}/perms/{T['Lenders']}", json={"level": "view"})
    jim.put(f"/api/folders/{T['inbox']}/perms/{T['Seller']}", json={"level": "upload"})
    for email, g in (("jane@northgate.example", "Lenders"), ("priya@harborridge.example", "Lenders"), ("tom@alderworks.example", "Seller")):
        jim.post(f"/api/groups/{T[g]}/members", json={"email": email})
        k = email.split("@")[0]
        T[k] = sign_in(ctx, email)
        for inv in T[k].get("/api/me").json()["invitations"]:
            T[k].post(f"/api/groups/{inv['group_id']}/accept-terms")
        T[k + "_id"] = str(owner("select id from account where email = %s", (email,))[0][0])
    T["pdf"] = make_pdf(tmp_path / "q.pdf", 2)


def test_subfolders_inherit_and_can_be_set_apart(ctx):
    jim, jane = T["jim"], T["jane"]
    T["monthly"] = jim.post(f"/api/rooms/{T['room']}/folders", json={"name": "Monthly", "parent_id": T["fin"]}).json()["id"]
    T["y2025"] = jim.post(f"/api/rooms/{T['room']}/folders", json={"name": "2025", "parent_id": T["monthly"]}).json()["id"]
    up = upload(jim, T["y2025"], T["pdf"], "September pack.pdf")
    T["sep"] = up["id"]
    jim.post(f"/api/files/{T['sep']}/publish")
    f = folders(jane)
    assert f["Monthly"]["parent_id"] == T["fin"] and f["2025"]["parent_id"] == T["monthly"]   # inherited from Financials
    assert "September pack.pdf" in files(jane)
    assert not folders(T["tom"]).get("Monthly")

    jim.put(f"/api/folders/{T['monthly']}/perms/{T['Lenders']}", json={"level": "none"})       # No access on the subfolder
    f = folders(jane)
    assert "Monthly" not in f and "2025" not in f and "September pack.pdf" not in files(jane)
    room = jim.get(f"/api/rooms/{T['room']}").json()
    eff = {(e["folder_id"], e["group_id"]): e["level"] for e in room["effective"]}
    assert eff[(T["monthly"], T["Lenders"])] is None and eff[(T["fin"], T["Lenders"])] == "view"
    assert {"folder_id": T["monthly"], "group_id": T["Lenders"], "level": "none", "subfolders": True} in room["perms"]

    jim.put(f"/api/folders/{T['y2025']}/perms/{T['Lenders']}", json={"level": "view"})          # open the year again
    f = folders(jane)
    assert "Monthly" not in f and f["2025"]["parent_id"] is None      # at the top for her: the hidden parent's name never shows
    assert "September pack.pdf" in files(jane)
    jim.put(f"/api/folders/{T['monthly']}/perms/{T['Lenders']}", json={"level": None})          # back to "same as parent"
    jim.put(f"/api/folders/{T['y2025']}/perms/{T['Lenders']}", json={"level": None})
    assert folders(jane)["2025"]["parent_id"] == T["monthly"]
    # "none" on a top folder is simply no entry
    jim.put(f"/api/folders/{T['fin']}/perms/{T['Seller']}", json={"level": "none"})
    assert not owner("select 1 from folder_perm where folder_id = %s and group_id = %s", (T["fin"], T["Seller"]))


def test_the_tree_stays_a_tree(ctx):
    jim = T["jim"]
    deep = jim.post(f"/api/rooms/{T['room']}/folders", json={"name": "Q3", "parent_id": T["y2025"]})
    assert deep.status_code == 200
    T["q3"] = deep.json()["id"]
    # any depth: ten more levels under Q3, and access still comes down from the top
    parent, levels = T["q3"], []
    for n in range(10):
        r = jim.post(f"/api/rooms/{T['room']}/folders", json={"name": f"Level {n + 5}", "parent_id": parent})
        assert r.status_code == 200
        parent = r.json()["id"]
        levels.append(parent)
    assert owner("select max(depth) from folder_chain(%s)", (parent,))[0][0] == 13      # Financials is 13 folders up
    jim.put(f"/api/folders/{T['fin']}/perms/{T['Lenders']}", json={"level": "view"})
    assert folders(T["jane"])["Level 14"]["parent_id"] == levels[-2]                       # Jane sees all the way down
    r = jim.patch(f"/api/folders/{T['fin']}", json={"parent_id": parent})
    assert r.status_code == 400 and "inside itself" in r.json()["detail"]
    r = jim.patch(f"/api/folders/{T['fin']}", json={"parent_id": T["y2025"]})
    assert r.status_code == 400 and "inside itself" in r.json()["detail"]
    # a folder with folders inside moves anywhere, however deep that makes it
    legal = folders(jim)["Legal"]["id"]
    leases = jim.post(f"/api/rooms/{T['room']}/folders", json={"name": "Leases", "parent_id": legal}).json()["id"]
    assert jim.patch(f"/api/folders/{T['monthly']}", json={"parent_id": leases}).status_code == 200
    assert jim.patch(f"/api/folders/{T['monthly']}", json={"parent_id": legal}).status_code == 200
    jim.patch(f"/api/folders/{T['monthly']}", json={"parent_id": T["fin"]})
    jim.delete(f"/api/folders/{leases}")
    for f in reversed(levels):
        assert jim.delete(f"/api/folders/{f}").status_code == 200
    other = jim.post("/api/rooms", json={"name": "Other", "kind": "deal"}).json()["id"]
    r = jim.post(f"/api/rooms/{other}/folders", json={"name": "Stray", "parent_id": T["fin"]})
    assert r.status_code == 404
    # outside people cannot make folders
    assert T["jane"].post(f"/api/rooms/{T['room']}/folders", json={"name": "Mine"}).status_code == 403


def test_rename_reorder_and_delete(ctx):
    jim = T["jim"]
    jim.patch(f"/api/folders/{T['q3']}", json={"name": "Third quarter"})
    assert "Third quarter" in folders(jim)
    top = [n for n, f in folders(jim).items() if f["parent_id"] is None]
    assert top[:3] == ["Financials", "Legal", "Commercial"]
    legal = folders(jim)["Legal"]["id"]
    jim.patch(f"/api/folders/{T['fin']}", json={"after_id": legal})
    top = [n for n, f in folders(jim).items() if f["parent_id"] is None]
    assert top[:3] == ["Legal", "Financials", "Commercial"]
    jim.patch(f"/api/folders/{T['fin']}", json={"after_id": ""})
    assert [n for n, f in folders(jim).items() if f["parent_id"] is None][0] == "Financials"
    r = jim.delete(f"/api/folders/{T['y2025']}")
    assert r.status_code == 409                                   # it holds a subfolder and a file
    assert jim.delete(f"/api/folders/{T['q3']}").status_code == 200
    assert "Third quarter" not in folders(jim)
    assert T["jane"].delete(f"/api/folders/{T['monthly']}").status_code == 403


def test_one_person_set_apart_from_their_firm(ctx):
    jim, jane, priya, tom = T["jim"], T["jane"], T["priya"], T["tom"]
    jim.put(f"/api/folders/{T['fin']}/people/{T['priya_id']}", json={"level": "none"})
    assert "September pack.pdf" in files(jane) and "September pack.pdf" not in files(priya)
    assert "Financials" not in folders(priya)
    jim.put(f"/api/folders/{T['fin']}/people/{T['tom_id']}", json={"level": "view"})      # more than his firm has
    assert "September pack.pdf" in files(tom)
    people = {p["email"]: p for p in jim.get(f"/api/folders/{T['monthly']}/people").json()}
    assert people["priya@harborridge.example"]["level"] is None and people["priya@harborridge.example"]["own"] is None   # set on the parent
    assert people["jane@northgate.example"]["level"] == "view"
    assert {p["email"]: p for p in jim.get(f"/api/folders/{T['fin']}/people").json()}["priya@harborridge.example"]["own"] == "none"
    room = jim.get(f"/api/rooms/{T['room']}").json()
    assert {"folder_id": T["fin"], "account_id": T["priya_id"], "level": "none", "subfolders": True} in room["person_perms"]
    jim.put(f"/api/folders/{T['fin']}/people/{T['priya_id']}", json={"level": None})
    jim.put(f"/api/folders/{T['fin']}/people/{T['tom_id']}", json={"level": None})
    assert "September pack.pdf" in files(priya) and "September pack.pdf" not in files(tom)
    # only people in the room's firms
    stranger = str(owner("select id from account where email = 'jim@surge.example'")[0][0])
    assert jim.put(f"/api/folders/{T['fin']}/people/{stranger}", json={"level": "view"}).status_code == 400
    assert jane.put(f"/api/folders/{T['fin']}/people/{T['priya_id']}", json={"level": "view"}).status_code == 403


def test_edit_follows_the_tree_and_the_person(ctx):
    jim, jane = T["jim"], T["jane"]
    jim.put(f"/api/folders/{T['fin']}/perms/{T['Lenders']}", json={"level": "edit"})
    assert files(jane)["September pack.pdf"]["my_edit"]
    jim.put(f"/api/folders/{T['fin']}/people/{T['jane_id']}", json={"level": "view"})     # Viewer for her alone
    assert not files(jane)["September pack.pdf"]["my_edit"] and files(T["priya"])["September pack.pdf"]["my_edit"]
    jim.put(f"/api/folders/{T['fin']}/people/{T['jane_id']}", json={"level": None})
    jim.put(f"/api/folders/{T['fin']}/perms/{T['Lenders']}", json={"level": "view"})
    assert not files(jane)["September pack.pdf"]["my_edit"]


def test_downloads_are_marked_pdfs_switched_on_per_folder(ctx):
    jim, jane = T["jim"], T["jane"]
    assert not files(jane)["September pack.pdf"]["can_download"]
    assert jane.get(f"/api/files/{T['sep']}/download").status_code == 404
    assert jane.patch(f"/api/folders/{T['fin']}", json={"downloads": True}).status_code == 403
    jim.patch(f"/api/folders/{T['fin']}", json={"downloads": True})
    f = folders(jane)
    assert f["Financials"]["downloads"] and f["2025"]["downloads"]          # subfolders follow
    assert files(jane)["September pack.pdf"]["can_download"]
    run_worker(ctx)
    r = jane.get(f"/api/files/{T['sep']}/download")
    if r.status_code == 202:
        run_worker(ctx)
        r = jane.get(f"/api/files/{T['sep']}/download", params={"session": r.json()["session"]})
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert "(marked).pdf" in r.headers["content-disposition"]
    pdf = pikepdf.open(io.BytesIO(r.content))
    assert len(pdf.pages) == 2
    img = pikepdf.PdfImage(next(iter(pdf.pages[0].get_images().values())))
    assert img.filters == ["/FlateDecode"]                       # lossless, so the dots survive
    assert owner("select count(*) from audit where action = 'file.downloaded' and detail->>'file' = %s", (T["sep"],))[0][0] == 1
    # a page taken out of the downloaded PDF names her, like a screenshot of the viewer
    page = img.as_pil_image().convert("RGB")
    buf = io.BytesIO()
    page.crop((100, 120, 420, 440)).save(buf, "PNG")
    t = jim.post(f"/api/files/{T['sep']}/trace", files={"image": ("leak.png", buf.getvalue(), "image/png")}).json()
    assert t["found"] and t["person"]["email"] == "jane@northgate.example", t
    # Surge gets the file as uploaded
    r = jim.get(f"/api/files/{T['sep']}/download")
    assert r.status_code == 200 and r.content.startswith(b"%PDF") and "(marked)" not in r.headers["content-disposition"]
    # a subfolder can be switched off on its own
    jim.patch(f"/api/folders/{T['y2025']}", json={"downloads": False})
    assert not files(jane)["September pack.pdf"]["can_download"]
    jim.patch(f"/api/folders/{T['y2025']}", json={"downloads": None})
    assert files(jane)["September pack.pdf"]["can_download"]


def test_folder_and_room_alerts(ctx):
    jim, jane, tom = T["jim"], T["jane"], T["tom"]
    jim.put("/api/alerts", json={"room_id": T["room"], "folder_id": T["fin"], "on_open": True, "on_download": True})
    jim.put("/api/alerts", json={"room_id": T["room"], "on_upload": True})
    assert jane.put("/api/alerts", json={"room_id": T["room"], "on_open": True}).status_code == 403
    before = len(mails_to(ctx, "jim@surge.example"))
    jane.post(f"/api/files/{T['sep']}/open")
    got = mails_to(ctx, "jim@surge.example")[before:]
    assert len(got) == 1 and "opened September pack.pdf" in got[0][1] and "jane@northgate.example" in got[0][2]
    jane.post(f"/api/files/{T['sep']}/open")                           # once per 12 hours
    jim.post(f"/api/files/{T['sep']}/open")                             # Surge's own opens send nothing
    assert len(mails_to(ctx, "jim@surge.example")) == before + 1
    up = upload(tom, T["inbox"], T["pdf"], "Signed NDA.pdf")
    assert up["status"] == "review"
    got = mails_to(ctx, "jim@surge.example")[before + 1:]
    assert len(got) == 1 and "uploaded Signed NDA.pdf" in got[0][1]
    room = jim.get(f"/api/rooms/{T['room']}").json()
    assert {"folder_id": T["fin"], "on_open": True, "on_download": True, "on_upload": False} in room["alerts"]
    jim.put("/api/alerts", json={"room_id": T["room"], "folder_id": T["fin"]})          # all off removes it
    assert len(jim.get(f"/api/rooms/{T['room']}").json()["alerts"]) == 1


def test_stars_recent_files_and_search(ctx):
    jim, jane, tom = T["jim"], T["jane"], T["tom"]
    assert jane.put("/api/stars", json={"file_id": T["sep"]}).status_code == 200
    assert jane.put("/api/stars", json={"folder_id": T["monthly"]}).status_code == 200
    assert tom.put("/api/stars", json={"file_id": T["sep"]}).status_code == 404       # he cannot see it
    assert files(jane)["September pack.pdf"]["starred"] and folders(jane)["Monthly"]["starred"]
    home = jane.get("/api/home").json()
    assert [x["name"] for x in home["recent"]][:1] == ["September pack.pdf"]
    assert home["recent"][0]["path"] == ["Financials", "Monthly", "2025"]
    assert {x["name"] for x in home["starred"]} == {"September pack.pdf", "Monthly"}
    assert tom.get("/api/home").json()["recent"] == []
    res = jane.get("/api/search", params={"q": "septem"}).json()["rooms"]
    assert res[0]["name"] == "Project Alder" and res[0]["files"][0]["path"] == ["Financials", "Monthly", "2025"]
    assert jane.get("/api/search", params={"q": "nda"}).json()["rooms"] == []          # not hers
    assert tom.get("/api/search", params={"q": "septem"}).json()["rooms"] == []
    assert jim.get("/api/search", params={"q": "signed"}).json()["rooms"][0]["files"][0]["name"] == "Signed NDA.pdf"
    jane.put("/api/stars", json={"file_id": T["sep"], "on": False})
    assert not files(jane)["September pack.pdf"]["starred"]
    # search inside one room
    other = jim.post("/api/rooms", json={"name": "Elsewhere", "kind": "deal"}).json()["id"]
    assert jim.get("/api/search", params={"q": "signed", "room_id": other}).json()["rooms"] == []
    assert jim.get("/api/search", params={"q": "signed", "room_id": T["room"]}).json()["rooms"][0]["id"] == T["room"]
    assert jim.get("/api/search", params={"q": "signed", "room_id": "nope"}).status_code == 404


def test_grid_thumbnails(ctx):
    from io import BytesIO
    from PIL import Image
    run_worker(ctx)
    r = T["jane"].get(f"/api/files/{T['sep']}/thumb")
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp"
    assert Image.open(BytesIO(r.content)).width == 240
    assert T["jim"].get(f"/api/files/{T['sep']}/thumb").content == r.content          # made once per version, then kept
    assert T["tom"].get(f"/api/files/{T['sep']}/thumb").status_code == 202            # cannot see it: nothing to show


def test_share_a_file_with_a_new_email(ctx):
    jim = T["jim"]
    legal = folders(jim)["Legal"]["id"]
    up = upload(jim, legal, T["pdf"], "Lease.pdf")
    jim.post(f"/api/files/{up['id']}/publish")
    r = jim.post(f"/api/files/{up['id']}/share/email", json={"email": "Rita@Newco.example", "level": "view", "message": "Rita, the lease is in."})
    assert r.status_code == 200
    m = mails_to(ctx, "rita@newco.example")[-1]
    assert "Lease.pdf has been shared with you" in m[1] and m[2].startswith("Rita, the lease is in.")
    assert owner("select name from room_group where id = %s", (r.json()["group_id"],))[0][0] == "Newco"
    assert not owner("select 1 from folder_perm where group_id = %s", (r.json()["group_id"],))     # no folder access
    rita = sign_in(ctx, "rita@newco.example")
    for inv in rita.get("/api/me").json()["invitations"]:
        rita.post(f"/api/groups/{inv['group_id']}/accept-terms")
    room = rita.get(f"/api/rooms/{T['room']}").json()
    assert [f["name"] for f in room["files"]] == ["Lease.pdf"] and [f["name"] for f in room["folders"]] == ["Shared with you"]
    # its folder's id comes along (so she can ask for the whole folder) but never its name
    assert room["files"][0]["home_folder_id"] == legal and "Legal" not in str(room)
    assert T["jane"].post(f"/api/files/{up['id']}/share/email", json={"email": "x@y.example"}).status_code == 403
    T["lease"] = up["id"]


def test_notify_people(ctx):
    jim = T["jim"]
    who = jim.get(f"/api/files/{T['sep']}/notify").json()["people"]
    assert {p["email"] for p in who} == {"jane@northgate.example", "priya@harborridge.example"}
    r = jim.post(f"/api/files/{T['sep']}/notify", json={"note": "September is in."})
    assert r.json() == {"sent": 2}
    m = mails_to(ctx, "priya@harborridge.example")[-1]
    assert m[1] == "September pack.pdf is ready in Project Alder" and m[2].startswith("September is in.") and "No file is ever attached" in m[2]
    unpub = upload(jim, T["fin"], T["pdf"], "Draft.pdf")["id"]
    assert jim.post(f"/api/files/{unpub}/notify", json={}).status_code == 409
    assert T["jane"].post(f"/api/files/{T['sep']}/notify", json={}).status_code == 403


def test_portfolio_company_room(ctx):
    jim = T["jim"]
    rid = jim.post("/api/rooms", json={"name": "Amberline Foods", "kind": "portfolio"}).json()["id"]
    f = folders(jim, rid)
    assert list(f) == ["Reports from Surge", "Reports to Surge"] and f["Reports to Surge"]["is_inbox"]
    g = jim.post(f"/api/rooms/{rid}/groups", json={"name": "Amberline", "days": 365}).json()["id"]
    jim.put(f"/api/folders/{f['Reports from Surge']['id']}/perms/{g}", json={"level": "view"})
    jim.put(f"/api/folders/{f['Reports to Surge']['id']}/perms/{g}", json={"level": "upload"})
    jim.post(f"/api/groups/{g}/members", json={"email": "cfo@amberline.example"})
    cfo = sign_in(ctx, "cfo@amberline.example")
    for inv in cfo.get("/api/me").json()["invitations"]:
        cfo.post(f"/api/groups/{inv['group_id']}/accept-terms")
    before = len(mails_to(ctx, "jim@surge.example"))
    up = upload(cfo, f["Reports to Surge"]["id"], T["pdf"], "October KPIs.pdf")
    month = folders(jim, rid)
    sub = [n for n, x in month.items() if x["parent_id"] == f["Reports to Surge"]["id"]]
    assert len(sub) == 1 and len(sub[0]) == 7 and sub[0][4] == "-" and up["folder_id"] == month[sub[0]]["id"]
    assert files(cfo, rid)["October KPIs.pdf"]["folder_id"] == month[sub[0]]["id"]       # she still sees what she sent
    upload(cfo, f["Reports to Surge"]["id"], T["pdf"], "October cash.pdf")
    assert len([n for n, x in folders(jim, rid).items() if x["parent_id"] == f["Reports to Surge"]["id"]]) == 1
    got = mails_to(ctx, "jim@surge.example")[before:]
    assert len(got) == 1 and "uploaded October KPIs.pdf" in got[0][1]   # the room's maker hears, once per 12 hours
    # Surge's own uploads go where they are put
    up = upload(jim, f["Reports to Surge"]["id"], T["pdf"], "Template.pdf")
    assert up["folder_id"] == f["Reports to Surge"]["id"]


def test_time_zone(ctx):
    jane = T["jane"]
    assert jane.patch("/api/me", json={"time_zone": "Mars/Olympus"}).status_code == 400
    assert jane.patch("/api/me", json={"time_zone": "Asia/Kolkata"}).status_code == 200
    assert jane.get("/api/me").json()["account"]["time_zone"] == "Asia/Kolkata"
    jane.patch("/api/me", json={"time_zone": ""})
    assert jane.get("/api/me").json()["account"]["time_zone"] is None


# ---------------------------------------------------------------- Files v2: Notion-style sharing (016_access_requests.sql)
def test_asking_for_a_folder_and_answering(ctx):
    jim, jane, tom = T["jim"], T["jane"], T["tom"]
    deals = jim.post(f"/api/rooms/{T['room']}/folders", json={"name": "Deal terms"}).json()["id"]
    up = upload(jim, deals, T["pdf"], "Term sheet.pdf")
    jim.post(f"/api/files/{up['id']}/publish")
    assert "Deal terms" not in folders(jane)
    sent = len(ctx.mailer.sent)
    assert jane.post("/api/access-requests", json={"folder_id": deals, "note": "Our credit committee needs the terms"}).json() == {"ok": True}
    m = ctx.mailer.sent[-1]
    assert len(ctx.mailer.sent) == sent + 1 and m[0] == "jim@surge.example" and "asked for Deal terms" in m[1] and "credit committee" in m[2]
    # asking again replaces the note rather than piling up
    jane.post("/api/access-requests", json={"folder_id": deals, "note": "Please, by Friday"})
    room = jane.get(f"/api/rooms/{T['room']}").json()
    assert [r["folder_id"] for r in room["my_requests"]] == [deals]
    assert len(jim.get(f"/api/rooms/{T['room']}").json()["open_requests"]) == 1
    req = jim.get("/api/access-requests", params={"folder_id": deals}).json()
    assert len(req["open"]) == 1 and req["open"][0]["note"] == "Please, by Friday" and req["open"][0]["org"]
    # a request for something that does not exist, or from someone not in the room, looks the same and stores nothing
    other = jim.post("/api/rooms", json={"name": "Not hers", "kind": "deal"}).json()["id"]
    hidden = folders(jim, other)["Financials"]["id"]
    assert jane.post("/api/access-requests", json={"folder_id": hidden}).json() == {"ok": True}
    assert jane.post("/api/access-requests", json={"folder_id": "00000000-0000-4000-a000-000000000999"}).json() == {"ok": True}
    assert jane.post("/api/access-requests", json={"folder_id": "nope"}).json() == {"ok": True}
    assert not owner("select 1 from access_request where folder_id = %s", (hidden,))
    assert jim.post("/api/access-requests", json={"folder_id": deals}).status_code == 400          # staff never ask
    assert tom.get("/api/access-requests", params={"folder_id": deals}).status_code == 403
    # approve with a message: she sees the folder, she is told, and it moves to the earlier list
    rid = req["open"][0]["id"]
    assert tom.put(f"/api/access-requests/{rid}", json={"approve": "view"}).status_code == 403
    assert jim.put(f"/api/access-requests/{rid}", json={"approve": "view", "message": "Opened for you, Jane."}).status_code == 200
    assert "Deal terms" in folders(jane) and "Term sheet.pdf" in files(jane)
    m = mails_to(ctx, "jane@northgate.example")[-1]
    assert m[1] == "You can now view Deal terms" and m[2].startswith("Opened for you, Jane.")
    assert jim.put(f"/api/access-requests/{rid}", json={"decline": True}).status_code == 409
    req = jim.get("/api/access-requests", params={"folder_id": deals}).json()
    assert req["open"] == [] and req["earlier"][0]["granted"] == "view" and req["earlier"][0]["decided_by"] == "Jim Bennett"
    assert jane.get(f"/api/rooms/{T['room']}").json()["my_requests"] == []
    T["deals"], T["term"] = deals, up["id"]


def test_asking_to_edit_a_file_and_being_declined(ctx):
    jim, jane = T["jim"], T["jane"]
    jane.post("/api/access-requests", json={"file_id": T["term"], "want": "edit", "note": "To mark up the terms"})
    req = jim.get("/api/access-requests", params={"file_id": T["term"]}).json()["open"][0]
    assert req["want"] == "edit" and req["item_name"] == "Term sheet.pdf"
    assert jim.put(f"/api/access-requests/{req['id']}", json={"approve": "view", "decline": True}).status_code == 400
    assert jim.put(f"/api/access-requests/{req['id']}", json={"decline": True, "message": "Send comments as questions."}).status_code == 200
    m = mails_to(ctx, "jane@northgate.example")[-1]
    assert m[1] == "Your request for Term sheet.pdf" and "Send comments as questions." in m[2]
    assert not files(jane)["Term sheet.pdf"]["my_edit"]


def test_folder_share_says_where_access_comes_from(ctx):
    jim = T["jim"]
    sub = jim.post(f"/api/rooms/{T['room']}/folders", json={"name": "Lender pack", "parent_id": T["fin"]}).json()["id"]
    sh = jim.get(f"/api/folders/{sub}/share").json()
    assert "groups" in sh, sh
    lenders = [g for g in sh["groups"] if g["name"] == "Lenders"][0]
    assert lenders["level"] == "view" and lenders["from"]["name"] == "Financials"
    assert not [g for g in sh["groups"] if g["name"] == "Seller"]
    # set here: no "from"; No access here while it has access above: listed as removed here
    jim.put(f"/api/folders/{sub}/perms/{T['Lenders']}", json={"level": "none"})
    sh = jim.get(f"/api/folders/{sub}/share").json()
    assert not [g for g in sh["groups"] if g["name"] == "Lenders"]
    gone = sh["removed_here"][0]
    assert gone["name"] == "Lenders" and gone["above_level"] == "view" and gone["above_from"]["name"] == "Financials"
    assert "Lender pack" not in folders(T["jane"])
    jim.put(f"/api/folders/{sub}/perms/{T['Lenders']}", json={"level": None})                    # Restore
    sh = jim.get(f"/api/folders/{sub}/share").json()
    assert sh["removed_here"] == [] and "Lender pack" in folders(T["jane"])
    jim.put(f"/api/folders/{sub}/perms/{T['Seller']}", json={"level": "view"})
    seller = [g for g in jim.get(f"/api/folders/{sub}/share").json()["groups"] if g["name"] == "Seller"][0]
    assert seller["from"] is None                                                                 # set on this folder
    # the file's Share says the same
    up = upload(jim, sub, T["pdf"], "Covenants.pdf")
    g = {x["name"]: x for x in jim.get(f"/api/files/{up['id']}/share").json()["groups"]}
    assert g["Lenders"]["from_folder"] == "Financials" and g["Seller"]["from_folder"] == "Lender pack"
    # item counts: what each folder holds that the viewer can see
    assert folders(jim)["Lender pack"]["item_count"] == 1 and folders(T["tom"])["Lender pack"]["item_count"] == 0
    T["sub"] = sub


def test_end_dates_and_inviting_to_a_whole_folder(ctx):
    jim = T["jim"]
    # an entry past its end date no longer counts; the folder above decides again
    jim.put(f"/api/folders/{T['sub']}/people/{T['tom_id']}", json={"level": "view", "ends_at": "2001-01-01T00:00:00Z"})
    assert "Lender pack" in folders(T["tom"])                                                      # Seller still has View here
    jim.put(f"/api/folders/{T['sub']}/perms/{T['Seller']}", json={"level": "view", "ends_at": "2001-01-01T00:00:00Z"})
    assert "Lender pack" not in folders(T["tom"])
    jim.put(f"/api/folders/{T['sub']}/perms/{T['Seller']}", json={"level": "view", "ends_at": "2099-01-01T00:00:00Z"})
    assert "Lender pack" in folders(T["tom"])
    jim.put(f"/api/folders/{T['sub']}/perms/{T['Seller']}", json={"level": None})
    jim.put(f"/api/folders/{T['sub']}/people/{T['tom_id']}", json={"level": None})
    # a new email, everything in the file's folder
    up = upload(jim, T["sub"], T["pdf"], "Facility agreement.pdf")
    jim.post(f"/api/files/{up['id']}/publish")
    r = jim.post(f"/api/files/{up['id']}/share/email", json={"email": "sam@lakeside.example", "level": "view", "scope": "folder"})
    assert r.status_code == 200
    assert mails_to(ctx, "sam@lakeside.example")[-1][1] == "the folder Lender pack has been shared with you"
    sam = sign_in(ctx, "sam@lakeside.example")
    for inv in sam.get("/api/me").json()["invitations"]:
        sam.post(f"/api/groups/{inv['group_id']}/accept-terms")
    assert {"Facility agreement.pdf", "Covenants.pdf"} <= set(files(sam)) or "Facility agreement.pdf" in files(sam)
    sh = jim.get(f"/api/folders/{T['sub']}/share").json()
    assert [p["email"] for p in sh["people"]] == ["sam@lakeside.example"] and sh["people"][0]["from"] is None
    # straight from the folder's own Share
    r = jim.post(f"/api/folders/{T['deals']}/share/email", json={"email": "lee@lakeside.example", "level": "edit"})
    assert r.status_code == 200 and mails_to(ctx, "lee@lakeside.example")[-1][1] == "the folder Deal terms has been shared with you"
    assert jim.post(f"/api/files/{up['id']}/share/email", json={"email": "x@y.example", "scope": "room"}).status_code == 400


def test_view_as_is_recorded(ctx):
    jim = T["jim"]
    pv = jim.get(f"/api/groups/{T['Lenders']}/preview").json()
    f = {x["name"]: x for x in pv["folders"]}
    assert f["Financials"]["item_count"] >= 2 and all("level" in x for x in pv["files"])
    assert jim.post(f"/api/groups/{T['Lenders']}/preview/exit").status_code == 200
    acts = [r[0] for r in owner("select action from audit where room_id = %s order by id desc limit 2", (T["room"],))]
    assert acts == ["room.viewed_as_ended", "room.viewed_as"]
    assert T["jane"].post(f"/api/groups/{T['Lenders']}/preview/exit").status_code == 403
