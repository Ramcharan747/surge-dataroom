"""Share links, the Notion way (db/migrations/019_share_links.sql).

Staff make a link to one file or one folder, for one person (the first to sign in through it claims
it) or for anyone with an email at a domain. Coming through it is the ordinary emailed-code sign-in,
then the room's terms, then that one item. Tests run in order and build on each other, as people would.
"""
import hashlib
import os
import re
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest

pytest.importorskip("trustmark")
from fastapi.testclient import TestClient  # noqa: E402

from dataroom import worker  # noqa: E402
from dataroom.api import LINK_GONE, create_app  # noqa: E402
from dataroom.config import Settings  # noqa: E402
from dataroom.crypto import Master  # noqa: E402
from dataroom.mailer import MemoryMailer  # noqa: E402
from test_pipeline import make_pdf  # noqa: E402
from uploads import done  # noqa: E402

OWNER, APP, WORKER = (os.environ.get(k) for k in ("VDR_OWNER_DSN", "VDR_APP_DSN", "VDR_WORKER_DSN"))
pytestmark = pytest.mark.skipif(not (OWNER and APP and WORKER), reason="set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
HDR = {"x-requested-with": "dataroom"}
PUBLIC = "https://rooms.surgepe.example"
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
    for email, name, role in [("jim@surge.example", "Jim Bennett", "admin"), ("amy@surge.example", "Amy Chen", "member"),
                              ("rita@surge.example", "Rita Ortiz", "read_only")]:
        owner("insert into account (email, name, org_id, is_staff, role) values (%s, %s, '00000000-0000-4000-a000-000000000001', true, %s)", (email, name, role))
    tmp = tmp_path_factory.mktemp("links")
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False, public_url=PUBLIC,
                        convert_dir=str(services["spool"]))   # uploads are checked in the document service (020)
    mailer = MemoryMailer()
    app = create_app(settings, mailer)
    yield SimpleNamespace(app=app, mailer=mailer, settings=settings, tmp=tmp, client=lambda: TestClient(app, headers=HDR))
    app.state.db.close()


def code_for(ctx, email):
    return re.search(r"\b(\d{6})\b", [m for m in ctx.mailer.sent if m[0] == email][-1][2]).group(1)


def sign_in(ctx, email):
    c = ctx.client()
    c.post("/api/auth/start", json={"email": email})
    assert c.post("/api/auth/verify", json={"email": email, "code": code_for(ctx, email)}).status_code == 200
    return c


def tok(url):
    return url.split("#/l/")[1]


def through(ctx, token, email, client=None):
    """Come through a link as a person on a fresh browser: email, code. Returns (client, last response)."""
    owner("delete from link_attempt")          # the test client has no network address, so every test shares one bucket
    c = client or ctx.client()
    r = c.post(f"/api/l/{token}/start", json={"email": email})
    if r.status_code != 200:
        return c, r
    return c, c.post(f"/api/l/{token}/verify", json={"email": email, "code": code_for(ctx, email)})


def accept_terms(c):
    for inv in c.get("/api/me").json()["invitations"]:
        assert c.post(f"/api/groups/{inv['group_id']}/accept-terms").status_code == 200


def run_worker(ctx):
    while worker.run_once(WORKER, ctx.app.state.store, Master(ctx.settings.master_key), ctx.settings.mark_key):
        pass


def names(client, room=None):
    r = client.get(f"/api/rooms/{room or S['room']}")
    if r.status_code != 200:                     # not in the room (yet): nothing
        return {}
    r = r.json()
    folders = {f["id"]: f["name"] for f in r["folders"]}
    return {f["name"]: folders.get(f["folder_id"]) for f in r["files"]}


def make_link(c, **body):
    r = c.post("/api/links", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def acc_id(email):
    return str(owner("select id from account where email = %s", (email,))[0][0])


# ------------------------------------------------------------------ setup
def test_setup_room_people_and_files(ctx):
    jim = S["jim"] = sign_in(ctx, "jim@surge.example")
    S["amy"] = sign_in(ctx, "amy@surge.example")
    S["rita"] = sign_in(ctx, "rita@surge.example")
    S["room"] = jim.post("/api/rooms", json={"name": "Project Cedar", "kind": "deal"}).json()["id"]
    S["f"] = {f["name"]: f["id"] for f in jim.get(f"/api/rooms/{S['room']}").json()["folders"]}
    S["Lenders"] = jim.post(f"/api/rooms/{S['room']}/groups", json={"name": "Lenders", "days": 30}).json()["id"]
    jim.put(f"/api/folders/{S['f']['Financials']}/perms/{S['Lenders']}", json={"level": "edit"})
    jim.post(f"/api/groups/{S['Lenders']}/members", json={"email": "jane@northgate.example"})
    S["jane"] = sign_in(ctx, "jane@northgate.example")
    accept_terms(S["jane"])
    for name, folder in [("CIM.pdf", "Financials"), ("QoE.pdf", "Financials"), ("NDA.pdf", "Legal"), ("Side letter.pdf", "Legal")]:
        up = done(jim, jim.post(f"/api/folders/{S['f'][folder]}/files", files={"file": (name, make_pdf(ctx.tmp / name, pages=1).read_bytes(), "application/pdf")}))
        S[name] = up["id"]
        assert jim.post(f"/api/files/{S[name]}/publish").status_code == 200
    run_worker(ctx)
    assert set(names(S["jane"])) == {"CIM.pdf", "QoE.pdf"}


# ------------------------------------------------------------------ making a link, and nothing before sign-in
def test_a_link_is_made_from_one_setting_and_stored_only_as_a_hash(ctx):
    jim = S["jim"]
    made = make_link(jim, file_id=S["NDA.pdf"])                     # one person, View only, no end: the defaults
    assert made["url"].startswith(PUBLIC + "/#/l/")
    t = S["nda_token"] = tok(made["url"])
    S["nda_link"] = made["id"]
    assert re.fullmatch(r"[A-Za-z0-9_-]{32}", t)                     # 24 random-looking bytes: 192 bits
    row = owner("select token_hash, audience, level, ends_at, source, created_by from share_link where id = %s", (made["id"],))[0]
    assert bytes(row[0]) == hashlib.sha256(b"share link|" + t.encode()).digest()
    assert row[1:] == ("one", "view", None, "file_share", owner("select id from account where email = 'jim@surge.example'")[0][0])
    everything = str(owner("select * from share_link")) + str(owner("select * from audit"))
    assert t not in everything                                       # the token itself is stored nowhere
    listed = jim.get(f"/api/links?file_id={S['NDA.pdf']}").json()["links"]
    assert [x["url"] for x in listed] == [made["url"]]               # staff can copy it again later
    assert (listed[0]["created_by"], listed[0]["works"]) == ("Jim Bennett", True)
    assert listed[0]["created_at"]


def test_nothing_about_the_file_or_room_shows_before_sign_in(ctx):
    anon = ctx.client()
    owner("delete from link_attempt")
    r = anon.get(f"/api/l/{S['nda_token']}")
    assert r.status_code == 200 and r.json() == {"live": True, "signed_in": None}
    wrong = anon.get("/api/l/" + "A" * 32)
    odd = anon.get("/api/l/not-a-token")
    assert wrong.status_code == odd.status_code == 404 and wrong.json()["detail"] == odd.json()["detail"] == LINK_GONE
    before = len(ctx.mailer.sent)
    r = anon.post(f"/api/l/{S['nda_token']}/start", json={"email": "sam@harbor.example"})
    assert r.status_code == 200 and r.json() == {"sent": True}       # no dev code unless the server shows them
    mail = ctx.mailer.sent[before:]
    assert [m[0] for m in mail] == ["sam@harbor.example"]
    for text in (r.text, mail[0][1], mail[0][2]):
        for secret in ("NDA", "Cedar", "Legal", "Jim", "harbor"):
            assert secret not in text
    assert owner("select count(*) from account where email = 'sam@harbor.example'")[0][0] == 0   # no account until the code is right


# ------------------------------------------------------------------ one person: claim and lock
def test_the_first_person_through_claims_the_link(ctx):
    owner("delete from link_attempt")
    sam = ctx.client()
    r = sam.post(f"/api/l/{S['nda_token']}/verify", json={"email": "sam@harbor.example", "code": "000000"})
    assert r.status_code == 401                                      # a wrong code is just a wrong code
    sam, r = through(ctx, S["nda_token"], "sam@harbor.example", sam)
    assert r.status_code == 200, r.text
    got = r.json()
    assert (got["room_id"], got["file_id"], got["folder_id"]) == (S["room"], S["NDA.pdf"], None)
    assert got["invitation"]["room_name"] == "Project Cedar" and got["invitation"]["terms"]      # the terms come next
    S["sam"] = sam
    me = sam.get("/api/me").json()
    assert me["account"]["org"] == "Harbor" and not me["account"]["is_staff"]
    assert [i["room_name"] for i in me["invitations"]] == ["Project Cedar"] and me["invitations"][0]["terms"]   # then the room's terms
    assert names(sam) == {}                                          # nothing before the terms are accepted
    accept_terms(sam)
    assert names(sam) == {"NDA.pdf": "Shared with you"}
    claimed = owner("select claimed_by, claimed_at from share_link where id = %s", (S["nda_link"],))[0]
    assert str(claimed[0]) == acc_id("sam@harbor.example") and claimed[1]
    # their access is a person entry on that file, from the link, shown in Share like any other
    share = S["jim"].get(f"/api/files/{S['NDA.pdf']}/share").json()
    entry = next(e for e in share["entries"] if e["email"] == "sam@harbor.example")
    assert (entry["level"], entry["link_id"], entry["hidden"]) == ("view", S["nda_link"], False)
    people = S["jim"].get(f"/api/rooms/{S['room']}/people").json()
    assert [(p["email"], p["group"]) for p in people if p["email"] == "sam@harbor.example"] == [("sam@harbor.example", "Shared by link")]


def test_a_second_person_is_refused_with_the_same_message(ctx):
    _, r = through(ctx, S["nda_token"], "kim@harbor.example")
    assert r.status_code == 404 and r.json()["detail"] == LINK_GONE
    assert owner("select count(*) from account where email = 'kim@harbor.example'")[0][0] == 0
    _, r = through(ctx, S["nda_token"], "jane@northgate.example")    # someone already in the room is no different
    assert r.status_code == 404 and r.json()["detail"] == LINK_GONE
    assert "NDA.pdf" not in names(S["jane"])


def test_the_claimer_comes_back_through_the_link(ctx):
    _, r = through(ctx, S["nda_token"], "sam@harbor.example")        # new browser: sign in again through it
    assert r.status_code == 200 and r.json()["file_id"] == S["NDA.pdf"]
    owner("delete from link_attempt")
    r = S["sam"].post(f"/api/l/{S['nda_token']}/claim")              # already signed in
    assert r.status_code == 200 and r.json()["file_id"] == S["NDA.pdf"]
    uses = S["jim"].get(f"/api/links?file_id={S['NDA.pdf']}").json()["links"][0]["people"]
    assert [(u["email"], u["uses"], u["granted"], u["has_entry"]) for u in uses] == [("sam@harbor.example", 3, True, True)]


def test_a_link_user_sees_only_that_file(ctx):
    sam = S["sam"]
    room = sam.get(f"/api/rooms/{S['room']}").json()
    assert [f["name"] for f in room["files"]] == ["NDA.pdf"] and [f["name"] for f in room["folders"]] == ["Shared with you"]
    for hidden in ("Legal", "Financials", "Side letter", "CIM", "Lenders", "Shared by link", "jane@"):
        assert hidden not in str(room)
    assert sam.post(f"/api/files/{S['Side letter.pdf']}/open").status_code in (403, 404)
    assert sam.post(f"/api/files/{S['CIM.pdf']}/open").status_code in (403, 404)
    v = S["sam_nda"] = sam.post(f"/api/files/{S['NDA.pdf']}/open").json()
    run_worker(ctx)
    page = sam.get(f"/api/sessions/{v['session_id']}/pages/1")
    assert page.status_code == 200
    sc = owner("select a.email from view_session vs join account a on a.id = vs.account_id where vs.id = %s", (v["session_id"],))
    assert sc == [("sam@harbor.example",)]                           # an ordinary visit: their email and code on every page
    assert sam.get("/api/links?file_id=" + S["NDA.pdf"]).status_code == 403
    assert sam.post("/api/links", json={"file_id": S["NDA.pdf"]}).status_code == 403


# ------------------------------------------------------------------ anyone at a domain
def test_a_domain_link_lets_in_everyone_at_that_firm_and_nobody_else(ctx):
    jim = S["jim"]
    made = make_link(jim, folder_id=S["f"]["Legal"], audience="domain", domain="@Tessellate.example")
    S["legal_link"], S["legal_token"] = made["id"], tok(made["url"])
    assert owner("select domain::text, source from share_link where id = %s", (made["id"],)) == [("tessellate.example", "folder_share")]
    for email in ("daniel@tessellate.example", "priya@tessellate.example"):
        c, r = through(ctx, S["legal_token"], email)
        assert r.status_code == 200 and (r.json()["file_id"], r.json()["folder_id"]) == (None, S["f"]["Legal"])
        accept_terms(c)
        assert names(c) == {"NDA.pdf": "Legal", "Side letter.pdf": "Legal"}       # the folder and what is in it, nothing else
        S[email.split("@")[0]] = c
    assert owner("select claimed_by from share_link where id = %s", (made["id"],)) == [(None,)]   # never locked
    _, r = through(ctx, S["legal_token"], "owen@elsewhere.example")
    assert r.status_code == 404 and r.json()["detail"] == LINK_GONE
    _, r = through(ctx, S["legal_token"], "eve@tessellate.example.evil.example")
    assert r.status_code == 404
    folder = jim.get(f"/api/folders/{S['f']['Legal']}/share").json()
    assert {p["email"]: p["link_id"] for p in folder["people"]} == {"daniel@tessellate.example": made["id"], "priya@tessellate.example": made["id"]}


def test_domain_links_refuse_public_mail_and_the_surge_domain(ctx):
    jim = S["jim"]
    for d in ("gmail.com", "outlook.com", "surge.example", "not a domain"):
        r = jim.post("/api/links", json={"file_id": S["CIM.pdf"], "audience": "domain", "domain": d})
        assert r.status_code == 400, d


# ------------------------------------------------------------------ never more than the creator could share
def test_a_link_never_gives_more_than_its_creator_could_share(ctx):
    amy, rita = S["amy"], S["rita"]
    assert rita.post("/api/links", json={"file_id": S["CIM.pdf"]}).status_code == 403          # Read only cannot share
    assert S["jane"].post("/api/links", json={"file_id": S["CIM.pdf"]}).status_code == 403     # nor can anyone outside Surge
    made = make_link(amy, file_id=S["QoE.pdf"], level="edit")
    S["amy_link"], S["amy_token"] = made["id"], tok(made["url"])
    # Amy's role loses sharing: her link stops working at once
    owner("insert into staff_role (id, name, perms) values ('no_share', 'No sharing', array['files.upload', 'oversight.activity'])")
    owner("update account set role = 'no_share' where email = 'amy@surge.example'")
    owner("delete from link_attempt")
    assert ctx.client().get(f"/api/l/{S['amy_token']}").status_code == 404
    assert S["jim"].get(f"/api/links?file_id={S['QoE.pdf']}").json()["links"][0]["works"] is False
    _, r = through(ctx, S["amy_token"], "lee@harbor.example")
    assert r.status_code == 404
    owner("update account set role = 'member' where email = 'amy@surge.example'")
    _, r = through(ctx, S["amy_token"], "lee@harbor.example")
    assert r.status_code == 200 and r.json()["file_id"] == S["QoE.pdf"]
    # the database refuses a link written in someone else's name, or by a role without sharing
    with psycopg.connect(APP) as c:
        c.execute("set search_path = vdr, public")
        c.execute("select set_config('vdr.account_id', %s, true)", (acc_id("rita@surge.example"),))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("""insert into share_link (id, room_id, file_id, token_hash, audience, created_by)
                         values (gen_random_uuid(), %s, %s, '\\x01', 'one', %s)""", (S["room"], S["CIM.pdf"], acc_id("rita@surge.example")))
    with psycopg.connect(APP) as c:
        c.execute("set search_path = vdr, public")
        c.execute("select set_config('vdr.account_id', %s, true)", (acc_id("jim@surge.example"),))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("""insert into share_link (id, room_id, file_id, token_hash, audience, created_by)
                         values (gen_random_uuid(), %s, %s, '\\x02', 'one', %s)""", (S["room"], S["CIM.pdf"], acc_id("amy@surge.example")))
    for col, val in (("created_by", acc_id("amy@surge.example")), ("audience", "domain"), ("claimed_by", None)):
        with psycopg.connect(APP) as c:                               # nor can staff change who made a link, what kind it is, or who claimed it
            c.execute("set search_path = vdr, public")
            c.execute("select set_config('vdr.account_id', %s, true)", (acc_id("jim@surge.example"),))
            with pytest.raises((psycopg.errors.InsufficientPrivilege, psycopg.errors.CheckViolation)):
                c.execute(f"update share_link set {col} = %s where id = %s", (val, S["nda_link"]))
    with psycopg.connect(APP) as c:
        c.execute("set search_path = vdr, public")
        c.execute("select set_config('vdr.account_id', %s, true)", (acc_id("sam@harbor.example"),))
        assert c.execute("select count(*) from share_link").fetchone()[0] == 0                  # outside people see no links
        assert c.execute("select count(*) from share_link_use").fetchone()[0] == 0


def test_a_link_never_lowers_what_someone_already_had(ctx):
    jim, jane = S["jim"], S["jane"]
    made = make_link(jim, file_id=S["CIM.pdf"])                      # View only, while Lenders can edit Financials
    owner("delete from link_attempt")
    r = jane.post(f"/api/l/{tok(made['url'])}/claim")
    assert r.status_code == 200 and r.json()["file_id"] == S["CIM.pdf"]
    cim = next(f for f in jane.get(f"/api/rooms/{S['room']}").json()["files"] if f["id"] == S["CIM.pdf"])
    assert cim["my_edit"] is True                                    # still Edit, from her firm
    assert owner("select count(*) from file_perm where link_id = %s", (made["id"],))[0][0] == 0
    use = jim.get(f"/api/links?file_id={S['CIM.pdf']}").json()["links"][0]["people"][0]
    assert (use["email"], use["granted"]) == ("jane@northgate.example", False)


def test_staff_signed_in_are_told_links_are_for_outside_people(ctx):
    owner("delete from link_attempt")
    r = S["jim"].post(f"/api/l/{S['legal_token']}/claim")
    assert r.status_code == 409 and "Surge staff" in r.json()["detail"]
    assert S["jim"].get(f"/api/l/{S['legal_token']}").json()["signed_in"]["staff"] is True


# ------------------------------------------------------------------ ending and turning off
def test_an_end_date_ends_the_link_and_its_access_mid_session(ctx):
    jim = S["jim"]
    soon = (datetime.now(timezone.utc) + timedelta(days=3)).replace(microsecond=0)
    made = make_link(jim, file_id=S["Side letter.pdf"], ends_at=soon.isoformat())
    S["side_link"], S["side_token"] = made["id"], tok(made["url"])
    noor, r = through(ctx, S["side_token"], "noor@harbor.example")
    assert r.status_code == 200
    accept_terms(noor)
    assert names(noor) == {"Side letter.pdf": "Shared with you"}
    ends = owner("select ends_at from file_perm where link_id = %s", (made["id"],))
    assert ends == [(soon,)]                                         # their entry ends with the link
    v = noor.post(f"/api/files/{S['Side letter.pdf']}/open").json()
    run_worker(ctx)
    assert noor.get(f"/api/sessions/{v['session_id']}/pages/1").status_code == 200
    assert jim.post("/api/links", json={"file_id": S["CIM.pdf"], "ends_at": "2020-01-01T00:00:00Z"}).status_code == 400
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    assert jim.patch(f"/api/links/{made['id']}", json={"ends_at": past}).status_code == 200    # end it now
    assert noor.get(f"/api/sessions/{v['session_id']}/pages/1").status_code == 404           # cut off mid-document
    assert names(noor) == {}
    owner("delete from link_attempt")
    assert ctx.client().get(f"/api/l/{S['side_token']}").json()["detail"] == LINK_GONE
    later = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
    jim.patch(f"/api/links/{made['id']}", json={"ends_at": later})                            # extended: back again
    assert names(noor) == {"Side letter.pdf": "Shared with you"}
    S["noor"], S["noor_side"] = noor, v


def test_turning_a_link_off_stops_it_at_once(ctx):
    jim, sam, sid = S["jim"], S["sam"], S["sam_nda"]["session_id"]
    assert sam.get(f"/api/sessions/{sid}/pages/1").status_code == 200
    assert jim.patch(f"/api/links/{S['nda_link']}", json={"off": True}).status_code == 200
    assert sam.get(f"/api/sessions/{sid}/pages/1").status_code == 404                        # the next 15-second check closes it
    assert names(sam) == {}
    owner("delete from link_attempt")
    assert sam.post(f"/api/l/{S['nda_token']}/claim").status_code == 404
    assert ctx.client().get(f"/api/l/{S['nda_token']}").json()["detail"] == LINK_GONE
    share = jim.get(f"/api/files/{S['NDA.pdf']}/share").json()
    assert "sam@harbor.example" not in [e["email"] for e in share["entries"]]
    link = jim.get(f"/api/links?file_id={S['NDA.pdf']}").json()["links"][0]
    assert link["off_by"] == "Jim Bennett" and link["off_at"] and link["url"] is None
    assert link["people"][0]["email"] == "sam@harbor.example" and not link["people"][0]["has_entry"]   # who came through stays
    with psycopg.connect(APP) as c:                                   # off_by is whoever turned it off, never what the statement says
        c.execute("set search_path = vdr, public")
        c.execute("select set_config('vdr.account_id', %s, true)", (acc_id("jim@surge.example"),))
        c.execute("update share_link set off_by = %s where id = %s", (acc_id("amy@surge.example"), S["nda_link"]))
        assert str(c.execute("select off_by from share_link where id = %s", (S["nda_link"],)).fetchone()[0]) == acc_id("jim@surge.example")


def test_turning_a_link_back_on_restores_what_it_gave(ctx):
    jim, sam = S["jim"], S["sam"]
    S["amy"].patch(f"/api/links/{S['nda_link']}", json={"off": False})                     # Amy turns Jim's link back on
    assert names(sam) == {"NDA.pdf": "Shared with you"}
    v = sam.post(f"/api/files/{S['NDA.pdf']}/open").json()
    run_worker(ctx)
    assert sam.get(f"/api/sessions/{v['session_id']}/pages/1").status_code == 200
    link = next(l for l in jim.get(f"/api/links?file_id={S['NDA.pdf']}").json()["links"] if l["id"] == S["nda_link"])
    assert link["off_at"] is None and link["off_by"] is None and link["url"] and link["works"]
    assert (link["edited_by"], link["created_by"]) == ("Amy Chen", "Jim Bennett") and link["edited_at"]
    assert link["people"][0]["has_entry"] and link["claimed_email"] == "sam@harbor.example"      # still locked to Sam
    owner("delete from link_attempt")
    _, r = through(ctx, S["nda_token"], "kim@harbor.example")
    assert r.status_code == 404
    on = next(a for a in jim.get(f"/api/rooms/{S['room']}/activity").json() if a["action"] == "link.on")
    assert (on["actor"], on["detail"]["on_by"], on["detail"]["people"], on["detail"]["creator"], on["detail"]["was_off_by"]) == \
           ("Amy Chen", "Amy Chen", 1, "Jim Bennett", "Jim Bennett")


def test_access_staff_removed_by_hand_stays_removed_when_a_link_comes_back_on(ctx):
    jim, sam = S["jim"], S["sam"]
    entry = next(e for e in jim.get(f"/api/files/{S['NDA.pdf']}/share").json()["entries"] if e.get("email") == "sam@harbor.example")
    assert entry["link_id"] == S["nda_link"]
    assert jim.delete(f"/api/files/{S['NDA.pdf']}/share/people/{entry['account_id']}").status_code == 200
    assert names(sam) == {}
    jim.patch(f"/api/links/{S['nda_link']}", json={"off": True})
    jim.patch(f"/api/links/{S['nda_link']}", json={"off": False})
    assert names(sam) == {}                                          # off and on again: still removed
    owner("delete from link_attempt")
    assert sam.post(f"/api/l/{S['nda_token']}/claim").status_code == 404                    # and the link does not give it back
    person = next(l for l in jim.get(f"/api/links?file_id={S['NDA.pdf']}").json()["links"] if l["id"] == S["nda_link"])["people"][0]
    assert person["removed_at"] and not person["has_entry"]


def test_access_staff_take_away_is_not_given_back_by_the_link(ctx):
    jim, daniel = S["jim"], S["daniel"]
    assert jim.put(f"/api/folders/{S['f']['Legal']}/people/{acc_id('daniel@tessellate.example')}", json={"level": None}).status_code == 200
    assert names(daniel) == {}
    owner("delete from link_attempt")
    assert daniel.post(f"/api/l/{S['legal_token']}/claim").status_code == 404
    assert names(daniel) == {}
    # changing a link entry by hand makes it an ordinary one, which outlives the link
    priya = acc_id("priya@tessellate.example")
    jim.put(f"/api/folders/{S['f']['Legal']}/people/{priya}", json={"level": "view"})
    assert owner("select link_id from folder_person_perm where account_id = %s", (priya,)) == [(None,)]
    jim.patch(f"/api/links/{S['legal_link']}", json={"off": True})
    assert set(names(S["priya"])) == {"NDA.pdf", "Side letter.pdf"}


# ------------------------------------------------------------------ editing a link
def test_a_new_level_moves_the_links_entries_but_not_ones_changed_by_hand(ctx):
    jim = S["jim"]
    made = make_link(jim, file_id=S["CIM.pdf"], audience="domain", domain="meridian.example")
    S["mer_link"], S["mer_token"] = made["id"], tok(made["url"])
    for who in ("ava", "ben"):
        c, r = through(ctx, S["mer_token"], f"{who}@meridian.example")
        assert r.status_code == 200
        accept_terms(c)
        S[who] = c
    ben = acc_id("ben@meridian.example")
    assert jim.put(f"/api/files/{S['CIM.pdf']}/share/people/{ben}", json={"level": "view"}).status_code == 200   # by hand: no longer the link's
    assert jim.patch(f"/api/links/{S['mer_link']}", json={"level": "edit"}).status_code == 200
    got = {r[0]: r[1:] for r in owner("""select a.email::text, p.level::text, p.can_edit, p.link_id is not null from file_perm p join account a on a.id = p.account_id
                                         where p.file_id = %s and a.email like '%%@meridian.example'""", (S["CIM.pdf"],))}
    assert got["ava@meridian.example"] == ("view", True, True)       # Edit, never download
    assert got["ben@meridian.example"] == ("view", False, False)     # as staff set it
    f = next(x for x in S["ava"].get(f"/api/rooms/{S['room']}").json()["files"] if x["name"] == "CIM.pdf")
    assert f["my_edit"] and not f["can_download"]
    jim.patch(f"/api/links/{S['mer_link']}", json={"level": "view"})
    assert owner("select can_edit from file_perm where link_id = %s", (S["mer_link"],)) == [(False,)]
    link = next(l for l in jim.get(f"/api/links?file_id={S['CIM.pdf']}").json()["links"] if l["id"] == S["mer_link"])
    assert link["edited_by"] == "Jim Bennett" and link["level"] == "view"
    changed = [a for a in jim.get(f"/api/rooms/{S['room']}/activity").json() if a["action"] == "link.changed" and a["detail"]["link"] == S["mer_link"]]
    assert [a["detail"]["changes"]["level"] for a in reversed(changed)] == [{"from": "view", "to": "edit", "people": 1}, {"from": "edit", "to": "view", "people": 1}]
    assert all(a["detail"]["changed_by"] == "Jim Bennett" and a["detail"]["creator"] == "Jim Bennett" for a in changed)


def test_an_edit_never_goes_beyond_what_the_editor_may_share(ctx):
    rita, amy = S["rita"], S["amy"]
    assert rita.patch(f"/api/links/{S['mer_link']}", json={"level": "edit"}).status_code == 403
    owner("update account set role = 'no_share' where email = 'amy@surge.example'")
    try:
        assert amy.patch(f"/api/links/{S['mer_link']}", json={"level": "edit"}).status_code == 403
        assert amy.patch(f"/api/links/{S['mer_link']}", json={"off": True}).status_code == 403
        for who in ("rita@surge.example", "amy@surge.example"):       # nor by hand in the database: the row is not theirs to change
            with psycopg.connect(APP) as c:
                c.execute("set search_path = vdr, public")
                c.execute("select set_config('vdr.account_id', %s, true)", (acc_id(who),))
                assert c.execute("update share_link set level = 'edit' where id = %s", (S["mer_link"],)).rowcount == 0
    finally:
        owner("update account set role = 'member' where email = 'amy@surge.example'")
    assert owner("select level, edited_by from share_link where id = %s", (S["mer_link"],)) == [("view", owner("select id from account where email = 'jim@surge.example'")[0][0])]
    assert S["jim"].patch(f"/api/links/{S['mer_link']}", json={"level": "download_original"}).status_code == 400


def test_a_new_domain_takes_away_what_it_gave_the_old_one(ctx):
    jim = S["jim"]
    for d in ("gmail.com", "surge.example", "not a domain"):
        assert jim.patch(f"/api/links/{S['mer_link']}", json={"domain": d}).status_code == 400, d
    assert jim.patch(f"/api/links/{S['side_link']}", json={"domain": "harbor.example"}).status_code == 400   # a one-person link has no domain
    assert jim.patch(f"/api/links/{S['mer_link']}", json={"domain": "meridianpartners.example"}).status_code == 200
    assert names(S["ava"]) == {}                                     # the link's entry for the old domain is gone
    assert names(S["ben"]) == {"CIM.pdf": "Shared with you"}         # set by hand: stays
    owner("delete from link_attempt")
    assert S["ava"].post(f"/api/l/{S['mer_token']}/claim").status_code == 404
    c, r = through(ctx, S["mer_token"], "cleo@meridianpartners.example")
    assert r.status_code == 200
    accept_terms(c)
    assert names(c) == {"CIM.pdf": "Shared with you"}
    ch = next(a for a in jim.get(f"/api/rooms/{S['room']}/activity").json() if a["action"] == "link.changed" and "domain" in a["detail"]["changes"])
    assert ch["detail"]["changes"]["domain"] == {"from": "meridian.example", "to": "meridianpartners.example", "people": 1}
    jim.patch(f"/api/links/{S['mer_link']}", json={"domain": "meridian.example"})          # and back: they may come through again
    owner("delete from link_attempt")
    assert S["ava"].post(f"/api/l/{S['mer_token']}/claim").status_code == 200
    assert names(S["ava"]) == {"CIM.pdf": "Shared with you"}


# ------------------------------------------------------------------ who may give Edit (an admin decides, per role)
def test_built_in_roles_keep_giving_edit_and_read_only_does_not(ctx):
    roles = {r: has for r, has in owner("select id, 'share.edit' = any(perms) from staff_role where builtin")}
    assert roles == {"admin": True, "deal_lead": True, "member": True, "read_only": False}
    assert "share.edit" in owner("select grantable_perms()")[0][0]
    assert "share.edit" in S["jim"].get(f"/api/rooms/{S['room']}").json()["can"]


def test_without_give_edit_a_role_shares_view_only_by_hand_and_by_link(ctx):
    perms = [p for p in owner("select grantable_perms()")[0][0] if p != "share.edit"]
    owner("insert into staff_role (id, name, perms) values ('no_edit', 'Shares, no Edit', %s)", (perms,))
    owner("update account set role = 'no_edit' where email = 'amy@surge.example'")
    amy, jim, jane = S["amy"], S["jim"], acc_id("jane@northgate.example")
    try:
        assert "share.edit" not in amy.get(f"/api/rooms/{S['room']}").json()["can"]
        r = amy.put(f"/api/files/{S['QoE.pdf']}/share/people/{jane}", json={"level": "edit"})
        assert r.status_code == 403 and r.json()["detail"].startswith("Your role cannot give Edit")
        assert amy.put(f"/api/files/{S['QoE.pdf']}/share/people/{jane}", json={"level": "view"}).status_code == 200
        assert amy.put(f"/api/files/{S['QoE.pdf']}/share/groups/{S['Lenders']}", json={"level": "edit"}).status_code == 403
        assert amy.put(f"/api/folders/{S['f']['HR']}/perms/{S['Lenders']}", json={"level": "edit"}).status_code == 403
        assert amy.put(f"/api/folders/{S['f']['HR']}/perms/{S['Lenders']}", json={"level": "view"}).status_code == 200
        assert amy.put(f"/api/folders/{S['f']['HR']}/people/{jane}", json={"level": "edit"}).status_code == 403
        later = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()      # keeping Edit someone else gave is not giving it
        assert amy.put(f"/api/folders/{S['f']['Financials']}/perms/{S['Lenders']}", json={"level": "edit", "ends_at": later}).status_code == 200
        # links: made at Edit, raised to Edit, an Edit link turned back on
        assert amy.post("/api/links", json={"file_id": S["QoE.pdf"], "level": "edit"}).status_code == 403
        made = make_link(amy, file_id=S["QoE.pdf"])
        assert amy.patch(f"/api/links/{made['id']}", json={"level": "edit"}).status_code == 403
        assert jim.patch(f"/api/links/{made['id']}", json={"level": "edit"}).status_code == 200
        assert jim.patch(f"/api/links/{made['id']}", json={"off": True}).status_code == 200
        assert amy.patch(f"/api/links/{made['id']}", json={"off": False}).status_code == 403
        assert amy.patch(f"/api/links/{made['id']}", json={"off": False, "level": "view"}).status_code == 200   # back on at View only
        assert owner("select level, off_at from share_link where id = %s", (made["id"],)) == [("view", None)]
        # and by hand in the database, as the API's role
        for sql, args in [
            ("insert into file_perm (file_id, account_id, level, can_edit, created_by) values (%s, %s, 'view', true, %s)", (S["Side letter.pdf"], jane, acc_id("amy@surge.example"))),
            ("update folder_perm set can_edit = true where folder_id = %s and group_id = %s", (S["f"]["HR"], S["Lenders"])),
            ("""insert into share_link (id, room_id, file_id, token_hash, audience, level, created_by)
                values (gen_random_uuid(), %s, %s, '\\x03', 'one', 'edit', %s)""", (S["room"], S["QoE.pdf"], acc_id("amy@surge.example"))),
            ("update share_link set level = 'edit' where id = %s", (made["id"],)),
        ]:
            with psycopg.connect(APP) as c:
                c.execute("set search_path = vdr, public")
                c.execute("select set_config('vdr.account_id', %s, true)", (acc_id("amy@surge.example"),))
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    c.execute(sql, args)
    finally:
        owner("update account set role = 'member' where email = 'amy@surge.example'")
    assert amy.put(f"/api/folders/{S['f']['HR']}/perms/{S['Lenders']}", json={"level": "edit"}).status_code == 200   # given back: Edit again
    assert amy.patch(f"/api/links/{made['id']}", json={"level": "edit"}).status_code == 200


def test_a_paused_person_cannot_come_back_through_a_link(ctx):
    jim = S["jim"]
    made = make_link(jim, file_id=S["CIM.pdf"], audience="domain", domain="harbor.example")
    mid = next(p["id"] for p in jim.get(f"/api/rooms/{S['room']}/people").json() if p["email"] == "noor@harbor.example")
    jim.patch(f"/api/memberships/{mid}", json={"status": "paused"})
    owner("delete from link_attempt")
    assert S["noor"].post(f"/api/l/{tok(made['url'])}/claim").status_code == 404


# ------------------------------------------------------------------ rate limit
def test_link_requests_are_limited_per_address(ctx):
    owner("delete from link_attempt")
    anon = ctx.client()
    codes = [anon.get("/api/l/" + "B" * 32).status_code for _ in range(30)]
    assert set(codes) == {404}
    r = anon.get(f"/api/l/{S['amy_token']}")                          # the 31st, even with a good token
    assert r.status_code == 429
    assert anon.post(f"/api/l/{S['amy_token']}/start", json={"email": "x@harbor.example"}).status_code == 429
    owner("delete from link_attempt")
    assert anon.get(f"/api/l/{S['amy_token']}").status_code == 200


# ------------------------------------------------------------------ audit
def test_every_create_claim_use_change_and_turn_off_is_logged_with_its_creator(ctx):
    acts = [a for a in S["jim"].get(f"/api/rooms/{S['room']}/activity").json() if a["action"].startswith("link.")]
    kinds = {a["action"] for a in acts}
    assert {"link.created", "link.claimed", "link.used", "link.changed", "link.off", "link.on", "link.refused"} <= kinds
    for a in acts:                                                   # the creator is in every one of them
        assert a["detail"]["creator"] in ("Jim Bennett", "Amy Chen") and a["detail"]["creator_id"] and a["detail"]["created_at"], a
    nda = [a for a in acts if a["detail"]["link"] == S["nda_link"]]
    assert [a["action"] for a in reversed(nda)][:3] == ["link.created", "link.claimed", "link.refused"]
    off = [a for a in nda if a["action"] == "link.off"][-1]          # the first time it was turned off
    assert (off["actor"], off["detail"]["off_by"], off["detail"]["people"]) == ("Jim Bennett", "Jim Bennett", 1)
    claimed = next(a for a in nda if a["action"] == "link.claimed")
    assert (claimed["actor_email"], claimed["detail"]["email"], claimed["detail"]["locked"]) == ("sam@harbor.example",) * 2 + (True,)
    refused = next(a for a in nda if a["action"] == "link.refused" and a["detail"]["email"] == "kim@harbor.example")
    assert refused["detail"]["reason"] == "claimed" and refused["actor"] is None
    changed = next(a for a in acts if a["action"] == "link.changed" and a["detail"]["link"] == S["side_link"])
    assert changed["detail"]["changed_by"] == "Jim Bennett" and changed["detail"]["creator"] == "Jim Bennett"
    amy = [a for a in acts if a["detail"]["link"] == S["amy_link"]]
    assert {a["detail"]["creator"] for a in amy} == {"Amy Chen"} and "link.claimed" in {a["action"] for a in amy}
    assert owner("select audit_verify()")[0][0] == 0
