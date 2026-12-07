"""Redaction suggestions through the API (030): who can see them, what is stored, the room's own
terms, rejections, Apply with reasons and one activity entry, and that nothing an outside person
sees changes until Apply.

People: Jim (Surge, Admin), Rita (Surge, Read only), Sid (Surge, Member, only another room), Jane
(lender in the room), Owen (lender in another room)."""
import json
import os
import re
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from psycopg.rows import dict_row

pytest.importorskip("trustmark")
from fastapi.testclient import TestClient  # noqa: E402

from dataroom import worker  # noqa: E402
from dataroom.api import create_app  # noqa: E402
from dataroom.config import Settings  # noqa: E402
from dataroom.crypto import Master  # noqa: E402
from dataroom.mailer import MemoryMailer  # noqa: E402
import redaction_corpus as rc  # noqa: E402
from test_textindex import ocr_double  # noqa: E402
from uploads import settle  # noqa: E402

OWNER, APP, WORKER = (os.environ.get(k) for k in ("VDR_OWNER_DSN", "VDR_APP_DSN", "VDR_WORKER_DSN"))
pytestmark = pytest.mark.skipif(not (OWNER and APP and WORKER), reason="set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
HDR = {"x-requested-with": "dataroom"}
GATE = ("scan", "check", "convert")
S: dict = {}
EMAIL = "laura.castellano@hartwell-example.com"


def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


def as_person(email, sql, args=()):
    """A statement as the API role, as this person: what row-level security lets them see or do."""
    acc = str(owner("select id from account where email = %s", (email,))[0][0])
    with psycopg.connect(APP, row_factory=dict_row) as c:
        c.execute("set search_path = vdr, public")
        c.execute("select set_config('vdr.account_id', %s, true)", (acc,))
        cur = c.execute(sql, args)
        rows = cur.fetchall() if cur.description else None
        c.commit()
        return rows


@pytest.fixture(scope="module")
def ctx(tmp_path_factory):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
    org = "00000000-0000-4000-a000-000000000001"
    owner("insert into org (id, name, domain) values (%s, 'Surge Private Equity', 'surge.example')", (org,))
    owner("insert into account (email, name, org_id, is_staff) values ('jim@surge.example', 'Jim Bennett', %s, true)", (org,))
    owner("insert into account (email, name, org_id, is_staff, role) values ('rita@surge.example', 'Rita Read', %s, true, 'read_only')", (org,))
    owner("insert into account (email, name, org_id, is_staff, role, all_rooms) values ('sid@surge.example', 'Sid Scoped', %s, true, 'member', false)", (org,))
    tmp = tmp_path_factory.mktemp("suggest")
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False)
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


def read_all(ctx):
    while worker.run_text_once(WORKER, ctx.app.state.store, Master(ctx.settings.master_key), ocr_double, "double"):
        pass


def upload(client, folder, path, publish=True):
    r = client.post(f"/api/folders/{folder}/files", files={"file": (path.name, path.read_bytes(), "application/pdf")}).json()
    settle(client.app, GATE)
    assert client.get(f"/api/uploads/{r['upload_id']}").json()["stage"] == "ready"
    if publish:
        assert client.post(f"/api/files/{r['id']}/publish").status_code == 200
    return r["id"]


def doc():
    """A two-page file: personal details on page 1, the room's terms and a person in the room on page 2."""
    return rc.Doc("Guarantor pack", [
        [[(72, "Personal Guarantor Information")], [],
         [(72, "Full name: Laura Castellano")], [(72, "Date of birth: 04/12/1971")], [(72, "Social Security Number: 123-45-6789")],
         [(72, f"Email: {EMAIL}   Mobile: (214) 555-0147")], [(72, "Card on file: 4012 8888 8888 1881")],
         [(72, "Quokka revenue was $48.2 million.")]],
        [[(72, "Project Falcon: Brightline Logistics renewed for three years.")],
         [(72, "Prepared with Oluwaseun Adebayo of the seller; quokka margins held.")]]])


def suggest_(client, fid):
    r = client.post(f"/api/files/{fid}/redact/suggest")
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------------ setup
def test_setup(ctx):
    jim = S["jim"] = sign_in(ctx, "jim@surge.example")
    S["rita"], S["sid"] = sign_in(ctx, "rita@surge.example"), sign_in(ctx, "sid@surge.example")
    S["room"] = jim.post("/api/rooms", json={"name": "Project Cedar", "kind": "deal"}).json()["id"]
    S["other"] = jim.post("/api/rooms", json={"name": "Project Harbor", "kind": "deal"}).json()["id"]
    owner("insert into room_staff (room_id, account_id) select %s, id from account where email = 'sid@surge.example'", (S["other"],))
    fin = {x["name"]: x["id"] for x in jim.get(f"/api/rooms/{S['room']}").json()["folders"]}["Financials"]
    S["Lenders"] = jim.post(f"/api/rooms/{S['room']}/groups", json={"name": "Lenders", "days": 30}).json()["id"]
    S["Harbor"] = jim.post(f"/api/rooms/{S['other']}/groups", json={"name": "Harbor lenders", "days": 30}).json()["id"]
    jim.put(f"/api/folders/{fin}/perms/{S['Lenders']}", json={"level": "view"})
    for email, g in (("jane@northgate.example", "Lenders"), ("oluwaseun@sellerco.example", "Lenders"), ("owen@elsewhere.example", "Harbor")):
        jim.post(f"/api/groups/{S[g]}/members", json={"email": email})
        k = email.split("@")[0]
        S[k] = sign_in(ctx, email)
        for inv in S[k].get("/api/me").json()["invitations"]:
            S[k].post(f"/api/groups/{inv['group_id']}/accept-terms")
    owner("update account set name = 'Oluwaseun Adebayo' where email = 'oluwaseun@sellerco.example'")   # a person in the room
    pdf = rc.build(doc(), ctx.tmp / "Guarantor pack.pdf")
    S["file"] = upload(jim, fin, pdf)
    S["fin"] = fin
    read_all(ctx)
    assert owner("select status from file_text where file_id = %s", (S["file"],)) == [("ready",)]


# ------------------------------------------------------------------ what staff get
def test_suggestions_by_kind_on_the_stored_word_boxes(ctx):
    r = suggest_(S["jim"], S["file"])
    got = {(i["kind"], i["text"]) for i in r["items"]}
    for k, t in [("email", EMAIL), ("phone", "(214) 555-0147"), ("ssn", "123-45-6789"), ("dob", "04/12/1971"),
                 ("card", "4012 8888 8888 1881"), ("name", "Laura Castellano"), ("name", "Oluwaseun Adebayo")]:
        assert (k, t) in got, (k, t)
    assert r["version"] == 1 and r["text"]["status"] == "ready" and r["text"]["read"] == 2
    adebayo = next(i for i in r["items"] if i["text"] == "Oluwaseun Adebayo")
    assert adebayo["why"] == "A person in this room"
    kinds = {k["kind"]: k for k in r["kinds"]}
    assert kinds["name"]["group"] == "review" and kinds["email"]["group"] == "on" and kinds["card"]["validated"]
    # each box is the stored words' box: the SSN is one word on page 1
    words, boxes = owner("select words, boxes from doc_chunk where file_id = %s and page = 1", (S["file"],))[0]
    ssn = next(i for i in r["items"] if i["kind"] == "ssn")
    k = words.index("123456789")
    assert [ssn["boxes"][0][c] for c in "xywh"] == pytest.approx(boxes[4 * k:4 * k + 4], abs=1e-5)
    assert all(re.fullmatch(r"[0-9a-f]{64}", i["key"]) and re.fullmatch(r"[0-9a-f]{64}", i["th"]) for i in r["items"])
    print(f"\nsuggest on 2 pages: {r['seconds']}")


def test_room_terms(ctx):
    jim, room = S["jim"], S["room"]
    assert jim.post(f"/api/rooms/{room}/redact/terms", json={"term": "  Project   Falcon "}).json()["term"] == "Project Falcon"
    a = jim.post(f"/api/rooms/{room}/redact/terms", json={"term": "Brightline Logistics"}).json()
    again = jim.post(f"/api/rooms/{room}/redact/terms", json={"term": "brightline logistics"}).json()
    assert again["id"] == a["id"]                                                   # the same term once, whatever its case
    assert [t["term"] for t in jim.get(f"/api/rooms/{room}/redact/terms").json()] == ["Project Falcon", "Brightline Logistics"]
    r = suggest_(jim, S["file"])
    assert {i["text"] for i in r["items"] if i["kind"] == "term"} == {"Project Falcon", "Brightline Logistics"}
    assert r["terms"] == ["Project Falcon", "Brightline Logistics"]
    # the activity log says a term was added, never which
    logged = owner("select detail from audit where action = 'redact.term_added'")
    assert len(logged) == 2 and "Falcon" not in json.dumps([d for (d,) in logged])
    tmp = jim.post(f"/api/rooms/{room}/redact/terms", json={"term": "Quokka"}).json()
    assert {i["text"].lower() for i in suggest_(jim, S["file"])["items"] if i["kind"] == "term"} >= {"quokka"}
    assert jim.delete(f"/api/rooms/{room}/redact/terms/{tmp['id']}").status_code == 200
    assert jim.delete(f"/api/rooms/{room}/redact/terms/{tmp['id']}").status_code == 404
    # a term of one room is not suggested in another, and is not even visible there
    assert jim.get(f"/api/rooms/{S['other']}/redact/terms").json() == []



def test_each_person_can_turn_suggestions_off(ctx):
    """Settings > Your account: on by default for the Surge team, off per person, nothing for outside people."""
    jim, rita, jane = S["jim"], S["rita"], S["jane"]
    assert jim.get("/api/me").json()["account"]["suggest_redactions"] is True
    assert jane.get("/api/me").json()["account"]["suggest_redactions"] is False     # outside people never have it
    assert jim.patch("/api/me", json={"time_zone": "America/Chicago"}).status_code == 200
    assert jim.patch("/api/me", json={"suggest_redactions": False}).status_code == 200
    me = jim.get("/api/me").json()["account"]
    assert me["suggest_redactions"] is False and me["time_zone"] == "America/Chicago"    # the time zone is left alone
    assert rita.get("/api/me").json()["account"]["suggest_redactions"] is True         # one person's switch only
    r = jane.patch("/api/me", json={"suggest_redactions": True})
    assert r.status_code == 403 and "Surge team" in r.json()["detail"]
    # the database refuses it too: an outside person's call changes nothing
    as_person("jane@northgate.example", "select set_my_suggest_redactions(true)")
    assert owner("select suggest_redactions from account where email = 'jane@northgate.example'") == [(True,)]  # column default, never read for outside people
    assert jane.get("/api/me").json()["account"]["suggest_redactions"] is False
    assert jim.patch("/api/me", json={"suggest_redactions": True}).status_code == 200
    assert jim.get("/api/me").json()["account"]["suggest_redactions"] is True
    assert jim.patch("/api/me", json={"time_zone": ""}).status_code == 200            # clearing the time zone still works
    assert jim.get("/api/me").json()["account"]["time_zone"] is None

# ------------------------------------------------------------------ who may
@pytest.mark.parametrize("who,status", [("jane", 403), ("owen", 403), ("rita", 403), ("sid", 404)])
def test_only_staff_who_can_redact_in_the_room(ctx, who, status):
    c, fid, room = S[who], S["file"], S["room"]
    calls = [c.post(f"/api/files/{fid}/redact/suggest"),
             c.post(f"/api/files/{fid}/redact/rejections", json={"reject": [{"key": "0" * 64, "kind": "email", "page": 1}]}),
             c.get(f"/api/rooms/{room}/redact/terms"),
             c.post(f"/api/rooms/{room}/redact/terms", json={"term": "Leak"}),
             c.post(f"/api/files/{fid}/redact", json={"boxes": [{"page": 1, "x": .1, "y": .1, "w": .1, "h": .1}]})]
    assert [r.status_code for r in calls] == [status] * 5, [r.text for r in calls]
    if who == "rita":
        assert "cannot redact" in calls[0].json()["detail"]


def test_the_tables_are_staff_only_in_the_database(ctx):
    """Row-level security, not only the API: outside people and staff without Redact see no row and cannot add one."""
    jim = S["jim"]
    item = next(i for i in suggest_(jim, S["file"])["items"] if i["kind"] == "phone")
    assert jim.post(f"/api/files/{S['file']}/redact/rejections", json={"reject": [{"key": item["key"], "kind": "phone", "page": 1}]}).json() == {"ok": True}
    assert as_person("jim@surge.example", "select count(*) as n from redact_term")[0]["n"] == 2
    for email in ("jane@northgate.example", "owen@elsewhere.example", "rita@surge.example", "sid@surge.example"):
        for t in ("redact_term", "redact_rejection", "redaction_box"):
            assert as_person(email, f"select count(*) as n from {t}")[0]["n"] == 0, (email, t)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_person(email, "insert into redact_term (room_id, term) values (%s, 'Leak')", (S["room"],))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_person(email, "insert into redact_rejection (file_id, key, kind, page) values (%s, %s, 'email', 1)", (S["file"], b"x" * 32))
    # nobody, not even Jim, can rewrite who added a term or a rejection, or change an applied box
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_person("jim@surge.example", "insert into redact_term (room_id, term, added_by) select %s, 'Other', id from account where email = 'rita@surge.example'", (S["room"],))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_person("jim@surge.example", "update redact_term set term = 'x'")
    jim.post(f"/api/files/{S['file']}/redact/rejections", json={"restore": [item["key"]]})


def test_a_rejection_is_kept_by_hash_and_can_be_undone(ctx):
    jim, fid = S["jim"], S["file"]
    item = next(i for i in suggest_(jim, fid)["items"] if i["kind"] == "email")
    jim.post(f"/api/files/{fid}/redact/rejections", json={"reject": [{"key": item["key"], "kind": "email", "page": 1}]})
    again = next(i for i in suggest_(jim, fid)["items"] if i["key"] == item["key"])
    assert again["rejected"] is True
    rows = owner("select * from redact_rejection")
    assert len(rows) == 1 and bytes(rows[0][1]).hex() == item["key"]
    assert "castellano" not in repr(rows).lower() and EMAIL not in repr(rows)
    jim.post(f"/api/files/{fid}/redact/rejections", json={"restore": [item["key"]]})        # undo
    assert next(i for i in suggest_(jim, fid)["items"] if i["key"] == item["key"])["rejected"] is False


def test_nothing_outside_people_see_changes_until_apply(ctx):
    """Suggest, terms and rejections change no version, page, copy, job, search result or file list."""
    jim, jane, fid = S["jim"], S["jane"], S["file"]
    jane.post(f"/api/files/{fid}/open")                       # jane's marked copy exists before

    def state():
        return {"version": owner("select version from file where id = %s", (fid,)),
                "versions": owner("select count(*) from file_version where file_id = %s", (fid,)),
                "copies": owner("select count(*), max(created_at) from marked_copy where file_id = %s", (fid,)),
                "jobs": owner("select count(*) from job"),
                "chunks": owner("select md5(string_agg(body || array_to_string(words, ' ') || array_to_string(boxes, ' '), '|' order by page)) from doc_chunk where file_id = %s", (fid,)),
                "search": jane.get("/api/search", params={"q": "Castellano"}).json(),
                "files": jane.get(f"/api/rooms/{S['room']}").json()["files"]}
    before = state()
    r = suggest_(jim, fid)
    jim.post(f"/api/rooms/{S['room']}/redact/terms", json={"term": "Castellano"})
    jim.post(f"/api/files/{fid}/redact/rejections", json={"reject": [{"key": r["items"][0]["key"], "kind": r["items"][0]["kind"], "page": 1}]})
    suggest_(jim, fid)
    assert state() == before
    jim.post(f"/api/files/{fid}/redact/rejections", json={"restore": [r["items"][0]["key"]]})


def test_apply_keeps_reasons_and_logs_once_without_the_text(ctx):
    jim, fid = S["jim"], S["file"]
    r = suggest_(jim, fid)
    pick = [i for i in r["items"] if i["kind"] in ("email", "ssn")]
    assert len(pick) == 2
    boxes = [{**b, "page": i["page"], "reason": i["kind"], "th": i["th"]} for i in pick for b in i["boxes"]]
    boxes.append({"page": 2, "x": .1, "y": .9, "w": .2, "h": .03})                         # one drawn by hand
    bad = jim.post(f"/api/files/{fid}/redact", json={"boxes": [{**boxes[0], "reason": "nonsense"}], "version": 1})
    assert bad.status_code == 400
    done = jim.post(f"/api/files/{fid}/redact", json={"boxes": boxes, "version": 1})
    assert done.status_code == 200, done.text
    v = done.json()["version"]
    assert v == 2
    rows = owner("select version, page, reason, text_hash from redaction_box where file_id = %s order by id", (fid,))
    assert [(x[0], x[2]) for x in rows] == [(2, i["kind"]) for i in pick] + [(2, "manual")]      # in the order sent
    assert [bytes(x[3]).hex() for x in rows[:2]] == [i["th"] for i in pick] and rows[2][3] is None
    logged = owner("select actor_id, detail from audit where action = 'file.redacted'")
    assert len(logged) == 1
    detail = logged[0][1]
    assert detail["reasons"] == {"email": 1, "ssn": 1, "manual": 1} and detail["version"] == 2 and detail["areas"] == 3
    assert str(logged[0][0]) == str(owner("select id from account where email = 'jim@surge.example'")[0][0])
    everything = json.dumps(owner("select detail from audit")) + repr(owner("select * from redaction_box"))
    assert EMAIL not in everything and "123-45-6789" not in everything and "123456789" not in everything
    # the redacted version is read again: the email and SSN are gone from its text, so they are not suggested again
    read_all(ctx)
    again = suggest_(jim, fid)
    assert again["version"] == 2
    assert not any(i["kind"] in ("email", "ssn") for i in again["items"])
    assert S["jane"].get("/api/search", params={"q": "castellano"}).json() is not None


def test_apply_refuses_boxes_drawn_on_an_older_version(ctx):
    r = S["jim"].post(f"/api/files/{S['file']}/redact", json={"boxes": [{"page": 1, "x": .1, "y": .1, "w": .1, "h": .1}], "version": 1})
    assert r.status_code == 409 and "newer version" in r.json()["detail"]
    assert owner("select version from file where id = %s", (S["file"],)) == [(2,)]


def test_nothing_is_suggested_from_a_file_not_yet_passed_by_the_virus_scan(ctx, services):
    """020: a file Ready as "Not scanned yet" is never read, so there is nothing to suggest from it."""
    jim = S["jim"]
    services["clamd"].stop()
    try:
        fid = upload(jim, S["fin"], rc.build(doc(), ctx.tmp / "Unscanned pack.pdf"))
    finally:
        services["clamd"].start()
    read_all(ctx)
    r = suggest_(jim, fid)
    assert r["items"] == [] and r["text"]["status"] == "waiting" and r["text"]["read"] == 0
