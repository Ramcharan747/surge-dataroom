"""Package G, leak paths (migrations 042 and 043): every path that serves content to a person reads the
person's own line, never main by default. One test per row of section 9 of the plan
(ARCH-content-editing-and-branches.md), each as four people:

  Priya   (Halcyon)    on main (her group's entry names main)
  Dana    (Northgate)  on the branch "Sponsors" (her firm's entry)
  Marcus  (Northgate)  split from his firm: his own entry puts him back on main
  Tom     (Willow Mech) held: his two groups name different lines

plus Jim (Surge, staff). A secret word, ZEBRAFINCH, is on page 1 of the CIM on main. The branch's
rendition is version 1 with that word removed and a black box drawn where it was (what a redaction
makes); main has since moved on to version 2 (a redaction elsewhere), which still shows the word. Each
test proves Dana and Tom cannot get the word (or anything of main's) through its path, while Priya and
Marcus still get main.

Package F (the rendition builder) is built in parallel, so the rendition, its stored form, its page text
and its state are made here directly, and F's two entry points G uses are stood in for: its reader
(`renditions.read`, through G's adapter `dataroom.lines`, here reading a whole encrypted PDF through
`rendition_blob`) and its `rendition_copy` job (here marking the copy from that PDF). Everything else is
the code as deployed."""
import io
import os
import re
import zlib
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pikepdf
import psycopg
import pytest
from psycopg.types.json import Jsonb
from fastapi.testclient import TestClient
from PIL import Image

from dataroom import copies, lines, search as text_search, worker
from dataroom.crypto import Master

OWNER, APP, WORKER = (os.environ.get(k) for k in ("VDR_OWNER_DSN", "VDR_APP_DSN", "VDR_WORKER_DSN"))
pytestmark = pytest.mark.skipif(not (OWNER and APP and WORKER), reason="set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
MAIN = "00000000-0000-0000-0000-000000000000"
HDR = {"x-requested-with": "dataroom"}
SECRET = "ZEBRAFINCH"
W = 1280                                   # a width on the ladder
S: dict = {}
ON_MAIN, BRANCH, SPLIT, HELD = "priya", "dana", "marcus", "tom"
OUTSIDE = (ON_MAIN, BRANCH, SPLIT, HELD)


def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


def as_worker(sql, args=()):
    """doc_chunk forces row-level security even on its owner; the worker writes page text, as F's builder will."""
    with psycopg.connect(WORKER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


def as_app(who, sql, args=()):
    with psycopg.connect(APP) as c:
        c.execute("set search_path = vdr, public")
        c.execute("select set_config('vdr.account_id', %s, true)", (S["ids"][who],))
        cur = c.execute(sql, args)
        rows = cur.fetchall() if cur.description else None
        c.commit()
        return rows


def doc_pdf(path: Path, secret: bool = True, boxed: bool = False, pages: int = 2) -> bytes:
    """Two pages of twelve lines. Page 1, line 3 says the purchase price; with `secret` it names it. With
    `boxed` a black box covers where the name was, as a redaction leaves it."""
    pdf = pikepdf.Pdf.new()
    font = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica))
    for i in range(pages):
        lines = []
        for k in range(12):
            text = f"Page {i + 1}: line {k + 1} of the sale document"
            if i == 0 and k == 2:
                text = "Purchase price " + (f"{SECRET} million" if secret else "")
            lines.append(f"1 0 0 1 72 {700 - 28 * k} Tm ({text}) Tj ")
        ops = f"BT /F1 16 Tf {''.join(lines)}ET"
        if boxed and i == 0:
            ops += " 0 0 0 rg 180 638 210 22 re f"
        pdf.pages.append(pikepdf.Page(pikepdf.Dictionary(
            Type=pikepdf.Name.Page, MediaBox=[0, 0, 612, 792], Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font)),
            Contents=pdf.make_stream(ops.encode()))))
    pdf.save(path)
    return path.read_bytes()


def dark(img: np.ndarray) -> float:
    """How much of where the secret is printed (page 1, line 3) is ink. The box: nearly all of it; the word: a little."""
    s = img.shape[1] / 612
    y0, y1, x0, x1 = round((792 - 655) * s), round((792 - 643) * s), round(195 * s), round(330 * s)
    region = img[y0:y1, x0:x1, :3].astype(int).mean(axis=2)
    return float((region < 110).mean())


# =============================================================================== the room
@pytest.fixture(scope="module")
def ctx(tmp_path_factory, services):
    pytest.importorskip("trustmark")
    from dataroom.api import create_app
    from dataroom.config import Settings
    from dataroom.mailer import MemoryMailer
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
    owner("update app_settings set page_rate = 200")       # many pages are fetched per visit here
    org = "00000000-0000-4000-a000-000000000001"
    owner("insert into org (id, name, domain) values (%s, 'Surge Private Equity', 'surge.example')", (org,))
    owner("insert into account (email, name, org_id, is_staff) values ('jim@surge.example', 'Jim Bennett', %s, true)", (org,))
    tmp = tmp_path_factory.mktemp("leak-paths")
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False, convert_dir=str(services["spool"]))
    mailer = MemoryMailer()
    app = create_app(settings, mailer)
    try:
        yield SimpleNamespace(app=app, mailer=mailer, settings=settings, tmp=tmp, client=lambda: TestClient(app, headers=HDR))
    finally:
        lines.READER = None
        app.state.db.close()


def sign_in(ctx, email):
    c = ctx.client()
    c.post("/api/auth/start", json={"email": email})
    code = re.search(r"\b(\d{6})\b", [m for m in ctx.mailer.sent if m[0] == email][-1][2]).group(1)
    assert c.post("/api/auth/verify", json={"email": email, "code": code}).status_code == 200
    return c


def run(ctx, kinds=("mark_copy",)):
    s = ctx.settings
    while worker.run_once(WORKER, ctx.app.state.store, Master(s.master_key), s.mark_key, kinds=kinds):
        pass
    f_copies(ctx)


# ------------------------------------------------------------------ stand-ins for Package F
def f_read(db, uid, file_id, rendition_id, version, *, store, master):
    """renditions.read's contract: the rendition for that person or nothing; Pending while it is built."""
    from dataroom.crypto import decrypt_bytes
    with db.tx(uid) as c:
        row = c.execute("select * from rendition_blob(%s, %s, %s)", (file_id, rendition_id, version)).fetchone()
    if not row:
        raise lines.Unavailable("not allowed")
    if not row["ready"]:
        raise lines.Pending("being prepared")
    return decrypt_bytes(store.get(row["storage_key"]), master, bytes(row["wrapped_key"]), row["aad"])


def f_copies(ctx):
    """F's rendition_copy job: a copy of a rendition marked from that rendition, never from main."""
    import tempfile
    from dataroom.crypto import decrypt_bytes
    m = Master(ctx.settings.master_key)
    for jid, copy_id in owner("select id, payload->>'copy' from job where kind = 'rendition_copy' and status = 'queued' order by id"):
        row = owner("""select m.code, r.blob_key, r.blob_wrapped, r.blob_aad from marked_copy m join rendition r on r.id = m.rendition_id
                       where m.id = %s and m.status = 'queued'""", (copy_id,))
        if not row or row[0][1] is None:
            continue                                   # not built: F's job would wait for its build
        code, key, wrapped, aad = row[0]
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "r.pdf"
            pdf.write_bytes(decrypt_bytes(ctx.app.state.store.get(key), m, bytes(wrapped), aad))
            n = copies.build_copy(pdf, copy_id, code, ctx.settings.mark_key, m, ctx.app.state.store)
        owner("update marked_copy set status = 'ready', pages_done = %s, ready_at = now() where id = %s", (n, copy_id))
        owner("update job set status = 'done' where id = %s", (jid,))


def settle(ctx):
    from uploads import settle as settle_uploads
    owner("update file_gate set scan = 'clean'")
    settle_uploads(ctx.app)
    run(ctx, ("index", "mark_copy"))


def opened(ctx, who, f=None):
    """A visit, with its copy ready."""
    v = S[who].post(f"/api/files/{f or S['cim']}/open")
    if v.status_code == 202:
        return v
    run(ctx)
    return v


def page(client, sid, n=1, w=W):
    """A whole page as sent: every strip at width w, stacked."""
    first = client.get(f"/api/sessions/{sid}/pages/{n}", params={"w": w, "s": 0})
    if first.status_code != 200:
        return first
    parts = [copies.decode(first.content)]
    for s in range(1, int(first.headers["x-strips"])):
        r = client.get(f"/api/sessions/{sid}/pages/{n}", params={"w": w, "s": s})
        assert r.status_code == 200
        parts.append(copies.decode(r.content))
    return np.vstack(parts)


def store_blob(ctx, key: str, data: bytes):
    from dataroom.crypto import Master, encrypt_bytes
    wrapped, blob = encrypt_bytes(data, Master(ctx.settings.master_key), key)
    ctx.app.state.store.put(key, blob)
    return wrapped


def make_rendition(ctx, base: int, data: bytes, tag: bytes) -> str:
    """What Package F does for a branch state: the rendition's PDF encrypted in the store, its record, and
    its page text (main's rows of the base version, less what the layer removed)."""
    import uuid
    rid = str(uuid.uuid4())
    key = f"renditions/{S['cim']}/{rid}.pdf"
    wrapped = store_blob(ctx, key, data)
    # its page text: main's rows of the base version, or (once main has moved on and re-indexed) the rows
    # an earlier rendition of the same base kept
    src = None if as_worker("select count(*) from doc_chunk where file_id = %s and version = %s and rendition_id is null",
                            (S["cim"], base))[0][0] else S.get("r1")
    owner("""insert into rendition (id, file_id, base_version, content_key, engine, status, pages, verify_report,
                                    blob_key, blob_wrapped, blob_aad, blob_at, ready_at)
             values (%s, %s, %s, %s, 'test', 'ready', 2, '{"clean": true}', %s, %s, %s, now(), now())""",
          (rid, S["cim"], base, tag, key, wrapped, key))
    as_worker("""insert into doc_chunk (file_id, version, page, source, ocr_reason, body, words, boxes, aspect, rendition_id)
             select file_id, version, page, source, ocr_reason, replace(body, %s, ''), array_remove(words, lower(%s)), boxes, aspect, %s
             from doc_chunk where file_id = %s and version = %s and rendition_id is not distinct from %s::uuid""",
              (SECRET, SECRET, rid, S["cim"], base, src))
    assert as_worker("select count(*) from doc_chunk where rendition_id = %s", (rid,)) == [(2,)]
    as_worker("insert into file_text (file_id, version, rendition_id, status, pages) values (%s, %s, %s, 'ready', 2)", (S["cim"], base, rid))
    return rid


def go_live(branch: str, rid: str, base: int, seq: int) -> str:
    """A state made live, as branch_publish would; the one before is superseded in the same transaction."""
    with psycopg.connect(OWNER) as c:
        c.execute("set search_path = vdr, public")
        c.execute("update branch_state set status = 'superseded', superseded_at = now() where branch_id = %s and status = 'live'", (branch,))
        st = c.execute("""insert into branch_state (branch_id, file_id, seq, base_version, rendition_id, status, published_at)
                          values (%s, %s, %s, %s, %s, 'live', now()) returning id""", (branch, S["cim"], seq, base, rid)).fetchone()[0]
        c.commit()
    return str(st)


def test_setup(ctx):
    lines.READER = f_read
    jim = S["jim"] = sign_in(ctx, "jim@surge.example")
    S["room"] = jim.post("/api/rooms", json={"name": "Project Cedar", "kind": "deal"}).json()["id"]
    S["fin"] = {x["name"]: x["id"] for x in jim.get(f"/api/rooms/{S['room']}").json()["folders"]}["Financials"]
    groups = {}
    for name, members in [("Bidders", ["priya@halcyon.example", "dana@northgate.example", "marcus@northgate.example", "tom@willowmech.example"]),
                          ("Lenders", ["tom@willowmech.example"])]:
        g = groups[name] = jim.post(f"/api/rooms/{S['room']}/groups", json={"name": name, "days": 30}).json()["id"]
        jim.put(f"/api/folders/{S['fin']}/perms/{g}", json={"level": "download_marked"})
        for e in members:
            jim.post(f"/api/groups/{g}/members", json={"email": e})
    for who, email in [("priya", "priya@halcyon.example"), ("dana", "dana@northgate.example"), ("marcus", "marcus@northgate.example"),
                       ("tom", "tom@willowmech.example")]:
        S[who] = sign_in(ctx, email)
        for inv in S[who].get("/api/me").json()["invitations"]:
            S[who].post(f"/api/groups/{inv['group_id']}/accept-terms")
    S["ids"] = {n: str(owner("select id from account where email like %s", (n + "@%",))[0][0]) for n in ("jim", *OUTSIDE)}
    # the CIM, version 1, with the secret on page 1
    v1 = doc_pdf(ctx.tmp / "v1.pdf")
    r = jim.post(f"/api/folders/{S['fin']}/files", files={"file": ("CIM.pdf", v1, "application/pdf")}).json()
    S["cim"] = r["id"]
    settle(ctx)
    assert jim.get(f"/api/uploads/{r['upload_id']}").json()["stage"] == "ready"
    assert jim.post(f"/api/files/{S['cim']}/publish").status_code == 200
    run(ctx)
    # the branch's rendition of version 1: the secret removed, a box where it was
    S["r1"] = make_rendition(ctx, 1, doc_pdf(ctx.tmp / "r1.pdf", secret=False, boxed=True), b"r1")
    # main moves on: a redaction on page 2 makes version 2, which still shows the secret on page 1
    red = jim.post(f"/api/files/{S['cim']}/redact", json={"boxes": [{"page": 2, "x": 0.1, "y": 0.3, "w": 0.4, "h": 0.04}], "version": 1})
    assert red.status_code == 200, red.text
    settle(ctx)
    assert owner("select version from file where id = %s", (S["cim"],)) == [(2,)]
    # the lines: Northgate on Sponsors, Marcus set apart onto main, Bidders on main, Lenders on Sponsors, Tom in both groups
    jim_id = S["ids"]["jim"]
    S["branch"] = str(owner("insert into branch (file_id, name, created_by) values (%s, 'Sponsors', %s) returning id", (S["cim"], jim_id))[0][0])
    S["s1"] = go_live(S["branch"], S["r1"], 1, 1)
    northgate = owner("select org_id from account where id = %s", (S["ids"]["dana"],))[0][0]
    for col, val, line in [("org_id", northgate, S["branch"]), ("account_id", S["ids"]["marcus"], None),
                           ("group_id", groups["Bidders"], None), ("group_id", groups["Lenders"], S["branch"])]:
        owner(f"insert into branch_audience (file_id, branch_id, {col}, added_by) values (%s, %s, %s, %s)", (S["cim"], line, val, jim_id))
    S["groups"] = groups
    assert owner("select lined from file where id = %s", (S["cim"],)) == [(True,)]
    served = {w: as_app(w, "select my_rendition(%s)", (S["cim"],))[0][0] for w in OUTSIDE}
    assert {k: str(v) if v else None for k, v in served.items()} == {ON_MAIN: MAIN, BRANCH: S["r1"], SPLIT: MAIN, HELD: None}


# =============================================================================== section 9, row by row
def test_page_images_strips_and_sharp_pages(ctx):
    """Page images, strips, sharp pages: drawn from the visit's rendition, never main's version."""
    for who in OUTSIDE:
        v = opened(ctx, who)
        if who == HELD:
            assert v.status_code == 202 and v.json()["session_id"] is None and v.json()["status"] == "preparing"
            continue
        v = v.json()
        S[f"visit_{who}"] = v["session_id"]
        img = page(S[who], v["session_id"])
        S[f"page_{who}"] = img
        if who == BRANCH:
            assert v["pages"] == 2 and dark(img) > 0.8                                   # the box, not the word
            # its PDF is never handed out as a blob: session_source says "not here", session_line names the rendition
            assert as_app(who, "select storage_key from session_source(%s)", (v["session_id"],)) == [(None,)]
            assert [str(x) for (x,) in as_app(who, "select rendition_id from session_line(%s)", (v["session_id"],))] == [S["r1"]]
            assert owner("""select j.kind from job j join marked_copy m on m.id = (j.payload->>'copy')::uuid
                            where m.account_id = %s""", (S["ids"][who],)) == [("rendition_copy",)]
            legacy = S[who].get(f"/api/sessions/{v['session_id']}/pages/1")                 # the whole page from the copy
            assert legacy.status_code == 200 and dark(copies.decode(legacy.content)) > 0.8
        else:
            assert dark(img) < 0.5                                                       # main: the word itself
            src = as_app(who, "select storage_key from session_source(%s)", (v["session_id"],))[0][0]
            assert src == owner("select storage_key from file_version where file_id = %s and version = 2", (S["cim"],))[0][0]
            assert as_app(who, "select * from session_line(%s)", (v["session_id"],)) == []
    rows = owner("select a.email, vs.rendition_id, vs.branch_state_id from view_session vs join account a on a.id = vs.account_id where vs.file_id = %s",
                 (S["cim"],))
    by = {e.split("@")[0]: (str(r) if r else None, str(st) if st else None) for e, r, st in rows}
    assert by[BRANCH] == (S["r1"], S["s1"])
    assert by[ON_MAIN] == (None, None) and by[SPLIT] == (None, None) and HELD not in by


def test_marked_copies_and_spares(ctx):
    """Marked copies and spares: keyed by rendition. A branch spare is never handed to someone on main,
    and a main copy is never carried into a branch."""
    copy = {e.split("@")[0]: (str(r) if r else None, v) for e, r, v in owner(
        "select a.email, m.rendition_id, m.version from marked_copy m join account a on a.id = m.account_id where m.file_id = %s", (S["cim"],))}
    assert copy[BRANCH] == (S["r1"], 1)
    assert copy[ON_MAIN] == (None, 2) and copy[SPLIT] == (None, 2) and HELD not in copy
    # a ready spare of the branch's rendition, at its base version: a newcomer on main never gets it
    spare = owner("""insert into marked_copy (file_id, version, code, rendition_id, status, pages_done, ready_at)
                     values (%s, 1, 'SPRBR001', %s, 'ready', 2, now()) returning id""", (S["cim"], S["r1"]))[0][0]
    owner("update marked_copy set status = 'retired' where file_id = %s and rendition_id is null and account_id is null", (S["cim"],))
    jim = S["jim"]
    v = jim.post(f"/api/files/{S['cim']}/open").json()
    assert owner("select rendition_id, version from marked_copy where id = %s", (v["copy_id"],)) == [(None, 2)]
    assert owner("select account_id from marked_copy where id = %s", (spare,)) == [(None,)]
    # ensure_spare made a main spare, not counting the branch one
    assert owner("select count(*) from marked_copy where file_id = %s and account_id is null and rendition_id is null and status <> 'retired'",
                 (S["cim"],))[0][0] >= 1
    # the person's own main copy is never carried into the branch: own_copy_to_carry looks at main copies only
    assert owner("select (own_copy_to_carry(%s, %s, 5)).rendition_id", (S["cim"], S["ids"][BRANCH])) == [(None,)]
    assert owner("select (own_copy_to_carry(%s, %s, 5)).id", (S["cim"], S["ids"][BRANCH])) == [(None,)]
    # a copy of a rendition is made by F's rendition_copy only: handed to mark_copy by mistake it fails, and is
    # never marked from the version's own PDF (main's pages)
    blank = owner("""insert into marked_copy (file_id, version, code, rendition_id) values (%s, 1, 'WRKBR001', %s) returning id""", (S["cim"], S["r1"]))[0][0]
    owner("insert into job (kind, file_id, payload, priority) values ('mark_copy', %s, %s, 10)", (S["cim"], Jsonb({"copy": str(blank)})))
    run(ctx)
    assert owner("select status, pages_done from marked_copy where id = %s", (blank,)) == [("failed", 0)]
    assert not (Path(ctx.settings.store_dir) / "copies" / str(blank)).exists()
    # Dana's own copy, made by the rendition_copy stand-in from the rendition: the box, not the word
    mine = owner("select id from marked_copy where account_id = %s and rendition_id = %s", (S["ids"][BRANCH], S["r1"]))[0][0]
    assert dark(copies.load_base(ctx.app.state.store, Master(ctx.settings.master_key), str(mine), 1)) > 0.8
    S["spare"] = str(spare)


def test_thumbnails_and_grid_cards(ctx):
    """Thumbnails and grid cards follow the copy; the card is kept per rendition."""
    for who in OUTSIDE:
        card = S[who].get(f"/api/files/{S['cim']}/thumb")
        if who == HELD:
            assert card.status_code == 202
            continue
        assert card.status_code == 200
        img = np.asarray(Image.open(io.BytesIO(card.content)).convert("RGB"))
        assert (dark(img) > 0.6) == (who == BRANCH), (who, dark(img))
        assert (S["r1"] in card.headers["etag"]) == (who == BRANCH)
        rail = S[who].get(f"/api/sessions/{S['visit_' + who]}/thumbs/1")
        assert rail.status_code == 200
        timg = np.asarray(Image.open(io.BytesIO(rail.content)).convert("RGB"))
        assert (dark(timg) > 0.6) == (who == BRANCH), (who, dark(timg))
    keys = [k for k in os.listdir(Path(ctx.settings.store_dir) / "thumbs" / S["cim"])]
    assert f"r{S['r1']}.clean.bin" in keys and "v2.clean.bin" in keys      # drawn from the clean page: names nobody (L15)


def test_rendition_cache_keys(ctx):
    """The key is worked out by the database from the caller's line, never taken from a request, and
    knowing another line's rendition gives nothing."""
    # a request naming a rendition changes nothing: the visit is the caller's line
    v = S[ON_MAIN].post(f"/api/files/{S['cim']}/open", params={"rendition": S["r1"]}).json()
    assert owner("select rendition_id from view_session where id = %s", (v["session_id"],)) == [(None,)]
    assert as_app(ON_MAIN, "select * from rendition_blob(%s, %s)", (S["cim"], S["r1"])) == []
    assert as_app(HELD, "select * from rendition_blob(%s, %s)", (S["cim"], S["r1"])) == []
    assert as_app(HELD, "select * from rendition_blob(%s, %s)", (S["cim"], MAIN)) == []
    assert as_app(BRANCH, "select storage_key from rendition_blob(%s, %s)", (S["cim"], S["r1"]))[0][0].endswith(f"{S['r1']}.pdf")
    assert as_app(BRANCH, "select * from rendition_blob(%s, %s)", (S["cim"], MAIN)) == []        # main is not hers either
    # my_line remembers per account: the same transaction asking as someone else is never answered from the first
    with psycopg.connect(APP) as c:
        c.execute("set search_path = vdr, public")
        c.execute("select set_config('vdr.account_id', %s, true)", (S["ids"][BRANCH],))
        assert str(c.execute("select (my_line(%s)).rendition_id", (S["cim"],)).fetchone()[0]) == S["r1"]
        c.execute("select set_config('vdr.account_id', %s, true)", (S["ids"][ON_MAIN],))
        assert str(c.execute("select (my_line(%s)).rendition_id", (S["cim"],)).fetchone()[0]) == MAIN
        c.execute("select set_config('vdr.account_id', %s, true)", (S["ids"][HELD],))
        assert c.execute("select (my_line(%s)).rendition_id", (S["cim"],)).fetchone()[0] is None
        c.rollback()
    # nobody but the audience trigger switches a file's lines off (that would put everyone on main)
    with psycopg.connect(APP) as c:
        c.execute("set search_path = vdr, public")
        c.execute("select set_config('vdr.account_id', %s, true)", (S["ids"]["jim"],))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("update file set lined = false where id = %s", (S["cim"],))


def test_cache_miss_or_eviction(ctx):
    """Evicted mid-read: sharp pages wait for the rebuild (a build is queued), the page at normal size
    still comes from the person's stored copy, and nothing falls back to main. Rebuilt, the same pages."""
    sid = S[f"visit_{BRANCH}"]
    before = page(S[BRANCH], sid, w=W + 64)
    blob = owner("select blob_key, blob_wrapped, blob_aad from rendition where id = %s", (S["r1"],))[0]
    owner("update job set status = 'cancelled' where kind = 'build_rendition'")
    owner("update rendition set blob_key = null, blob_wrapped = null, blob_aad = null where id = %s", (S["r1"],))
    try:
        r = S[BRANCH].get(f"/api/sessions/{sid}/pages/1", params={"w": W + 128, "s": 0})
        assert r.status_code == 202 and r.json()["status"] == "preparing"
        assert S[BRANCH].get(f"/api/sessions/{sid}/find", params={"q": "price"}).status_code == 202
        legacy = S[BRANCH].get(f"/api/sessions/{sid}/pages/1")
        assert legacy.status_code == 200 and dark(copies.decode(legacy.content)) > 0.8
        assert owner("select count(*), min(priority) from job where kind = 'build_rendition' and status = 'queued' and payload->>'rendition' = %s",
                     (S["r1"],)) == [(1, 10)]
        v = S[BRANCH].post(f"/api/files/{S['cim']}/open")                  # reopening waits too: no visit, never main
        assert v.status_code == 202 and v.json()["session_id"] is None
    finally:
        owner("update rendition set blob_key = %s, blob_wrapped = %s, blob_aad = %s where id = %s", (*blob, S["r1"]))
        owner("update job set status = 'cancelled' where kind = 'build_rendition'")
    after = page(S[BRANCH], sid, w=W + 64)
    assert np.array_equal(before, after)
    assert dark(page(S[BRANCH], sid, w=W + 128)) > 0.8


def test_rebuilt_office_files_kept_warm_for_the_editor(ctx):
    """Rebuilt Office files kept warm are staff only (built by packages X and N): nobody outside Surge
    reaches the editor's warm-up or source, on any line."""
    for who in OUTSIDE:
        assert S[who].post(f"/api/files/{S['cim']}/edit/warm").status_code in (403, 404)
        assert S[who].get(f"/api/files/{S['cim']}/edit/source").status_code in (403, 404)


def test_a_layer_switched_off_stops_the_old_copies_at_once(ctx):
    """Restoring (a layer switched off) publishes a new state: from that transaction on, the old state's
    visits are told "updated" and get no page, and the next open is on the new rendition."""
    old_sid = S[f"visit_{BRANCH}"]
    r2 = make_rendition(ctx, 1, doc_pdf(ctx.tmp / "r2.pdf", secret=False, boxed=True, pages=2), b"r2")
    s2 = go_live(S["branch"], r2, 1, 2)
    gone = S[BRANCH].get(f"/api/sessions/{old_sid}/pages/1", params={"w": W, "s": 0})
    assert gone.status_code == 409 and gone.json()["status"] == "updated"
    assert S[BRANCH].get(f"/api/sessions/{old_sid}/thumbs/1").status_code == 409
    assert as_app(BRANCH, "select * from session_source(%s)", (old_sid,)) == []
    v = opened(ctx, BRANCH).json()
    assert [tuple(map(str, x)) for x in owner("select rendition_id, branch_state_id from view_session where id = %s", (v["session_id"],))] == [(r2, s2)]
    assert dark(page(S[BRANCH], v["session_id"])) > 0.8
    S[f"visit_{BRANCH}"], S["r1_old"], S["r1"], S["s1"] = v["session_id"], S["r1"], r2, s2
    # the others did not move
    for who in (ON_MAIN, SPLIT):
        assert S[who].get(f"/api/sessions/{S['visit_' + who]}/pages/1", params={"w": W, "s": 0}).status_code == 200


def test_search_hits_snippets_counts_and_timing(ctx):
    """Search reads doc_chunk through the policy, which admits only the caller's own line: no hit, snippet
    or count from main for someone on the branch, nothing for someone held, and the same rows are read
    whether or not a hit exists."""
    def found(who, q):
        res = S[who].get("/api/search", params={"q": q}).json()
        return [(p["name"], p["page"], p["snippet"], p["more"]) for r in res["rooms"] for p in r["pages"]]
    for who in (ON_MAIN, SPLIT):
        hits = found(who, SECRET.lower())
        assert [(n, p) for n, p, _, _ in hits] == [("CIM.pdf", 1)], hits
        assert SECRET in "".join(t for t, _ in hits[0][2])
    assert found(BRANCH, SECRET.lower()) == []
    price = found(BRANCH, "purchase price")
    assert [(n, p) for n, p, _, _ in price] == [("CIM.pdf", 1)]
    assert SECRET not in "".join(t for t, _ in price[0][2])
    assert found(HELD, SECRET.lower()) == [] and found(HELD, "purchase price") == []
    # the doc_chunk rows themselves, read directly as the API's role
    for who, want in [(ON_MAIN, {None}), (SPLIT, {None}), (BRANCH, {S["r1"]}), (HELD, set())]:
        got = {str(r) if r else None for (r,) in as_app(who, "select distinct rendition_id from doc_chunk where file_id = %s", (S["cim"],))}
        assert got == want, (who, got)
        assert not as_app(who, "select 1 from doc_chunk where file_id = %s and body like %s", (S["cim"], f"%{SECRET}%")) or who in (ON_MAIN, SPLIT)

    def rows_read(q):
        with psycopg.connect(APP) as c:
            c.execute("set search_path = vdr, public")
            c.execute("select set_config('vdr.account_id', %s, true)", (S["ids"][BRANCH],))
            for setting in text_search.PLAN:
                c.execute(setting)
            args = {"q": q, "like": text_search.like(q), "room": S["room"], "opts": text_search.HEADLINE,
                    "per_file": text_search.PER_FILE, "limit": text_search.LIMIT, "close": text_search.CLOSE}
            plan = c.execute("explain (analyze, format json) " + text_search.exact(q), args).fetchone()[0][0]["Plan"]
            c.rollback()
        total = 0

        def walk(n):
            nonlocal total
            if n.get("Relation Name") == "doc_chunk":
                total += (n["Actual Rows"] + n.get("Rows Removed by Filter", 0)) * n["Actual Loops"]
            for k in n.get("Plans", []):
                walk(k)
        walk(plan)
        return total
    assert rows_read("purchase") == rows_read("nothingmatchesthis") > 0


def test_find_in_document_and_text_selection(ctx):
    """Find in document reads the visit's own text source."""
    for who in (ON_MAIN, SPLIT, BRANCH):
        sid = S[f"visit_{who}"]
        secret = S[who].get(f"/api/sessions/{sid}/find", params={"q": SECRET}).json()
        price = S[who].get(f"/api/sessions/{sid}/find", params={"q": "purchase"}).json()
        assert price["total"] >= 1
        assert (secret["total"] > 0) == (who != BRANCH), (who, secret)
    assert as_app(BRANCH, "select storage_key, ocr_pages from session_text_source(%s)", (S[f"visit_{BRANCH}"],)) == [(None, [])]


def test_page_count_size_updated_and_version_in_lists(ctx):
    """The file list shows each person their own line's version, pages, size and date; main's version
    number is never shown to someone on a branch, and someone held sees the file as being prepared."""
    live = owner("select published_at from branch_state where id = %s", (S["s1"],))[0][0]
    for who in OUTSIDE:
        f = next(x for x in S[who].get(f"/api/rooms/{S['room']}").json()["files"] if x["id"] == S["cim"])
        assert "lined" not in f
        if who == BRANCH:
            assert (f["version"], f["pages"], f["bytes"], f.get("preparing")) == (1, 2, None, False)
            assert datetime.fromisoformat(f["updated_at"].replace("Z", "+00:00")) == live
        elif who == HELD:
            assert (f["version"], f["pages"], f["bytes"], f["updated_at"], f["preparing"]) == (None, None, None, None, True)
        else:
            assert (f["version"], f.get("preparing")) == (2, None) and f["bytes"] > 0


def test_downloads_are_the_persons_own_copy(ctx):
    """Downloads (a marked PDF) are the person's copy, so they follow the copy's rendition; "as uploaded"
    stays staff only."""
    def pdf_pages(data: bytes):
        pdf = pikepdf.open(io.BytesIO(data))
        out = []
        for p in pdf.pages:
            im = p.Resources.XObject.Im0
            out.append(np.frombuffer(zlib.decompress(im.read_raw_bytes()), np.uint8).reshape(int(im.Height), int(im.Width), 3))
        return out
    for who in OUTSIDE:
        r = S[who].get(f"/api/files/{S['cim']}/download")
        if who == HELD:
            assert r.status_code == 202 and r.json()["session"] is None
            continue
        for _ in range(5):
            if r.status_code != 202:
                break
            run(ctx)
            r = S[who].get(f"/api/files/{S['cim']}/download", params={"session": r.json()["session"]})
        assert r.status_code == 200 and r.headers["content-type"] == "application/pdf", (who, r.status_code)
        assert (dark(pdf_pages(r.content)[0]) > 0.8) == (who == BRANCH)
    staff = S["jim"].get(f"/api/files/{S['cim']}/download")
    assert staff.status_code == 200                                                 # Surge: main, as uploaded
    doc = pikepdf.open(io.BytesIO(staff.content))
    first = doc.pages[0].obj.Contents
    text = first.read_bytes() if isinstance(first, pikepdf.Stream) else b"".join(x.read_bytes() for x in first)
    assert SECRET.encode() in text


def test_compare_versions_only_on_main(ctx):
    """Someone on a branch compares nothing of main's (and is not told main's version); people on main
    compare main's versions as before."""
    owner("update room set outside_compare = true where id = %s", (S["room"],))
    try:
        for who in OUTSIDE:
            got = S[who].get(f"/api/files/{S['cim']}/compare").json()
            post = S[who].post(f"/api/files/{S['cim']}/compare", json={"old": 1, "new": 2})
            if who in (BRANCH, HELD):
                assert got["versions"] == [] and got["current"] is None
                assert post.status_code == 403
            else:
                assert got["current"] == 2 and 2 in [v["version"] for v in got["versions"]]
        assert as_app(BRANCH, "select can_compare_version(%s, 1), can_compare_version(%s, 2)", (S["cim"], S["cim"])) == [(False, False)]
    finally:
        owner("update room set outside_compare = false where id = %s", (S["room"],))


def test_spreadsheet_sheet_view_per_rendition(ctx):
    """A sheet is drawn from its own rendition's layout only: a branch with no layout of its own is shown
    as pages from its rendition, never with main's sheet."""
    owner("""insert into sheet_layout (file_id, version, storage_key, wrapped_key, aad, sheets, names)
             values (%s, 2, 'files/x/sheets/main.json', '\\x00', 'm', 1, '{Model}')""", (S["cim"],))
    try:
        assert as_app(ON_MAIN, "select storage_key from session_sheet(%s)", (S[f"visit_{ON_MAIN}"],)) == [("files/x/sheets/main.json",)]
        assert as_app(BRANCH, "select * from session_sheet(%s)", (S[f"visit_{BRANCH}"],)) == []
        assert S[BRANCH].get(f"/api/sessions/{S['visit_' + BRANCH]}/sheet").status_code == 404
        owner("""insert into sheet_layout (file_id, version, rendition_id, storage_key, wrapped_key, aad, sheets, names)
                 values (%s, 1, %s, 'files/x/sheets/branch.json', '\\x00', 'b', 1, '{Model}')""", (S["cim"], S["r1"]))
        assert as_app(BRANCH, "select storage_key from session_sheet(%s)", (S[f"visit_{BRANCH}"],)) == [("files/x/sheets/branch.json",)]
    finally:
        owner("delete from sheet_layout where file_id = %s", (S["cim"],))


def test_questions_and_comments_carry_no_document_text(ctx):
    """Q&A and comments: today a comment is free text with a page number; nothing quotes a rendition.
    The quote guard (a quote checked against each reader's rendition) is package L's. What holds now: a
    thread carries no text taken from the document, on any line."""
    owner("update room set qa_enabled = true where id = %s", (S["room"],))
    t = S["jim"].post(f"/api/rooms/{S['room']}/threads", json={"body": "Is the price final?", "file_id": S["cim"], "page_no": 1, "visibility": "all"})
    assert t.status_code == 200, t.text
    rows = S[BRANCH].get(f"/api/rooms/{S['room']}/threads", params={"file_id": S["cim"]}).json()
    assert rows and SECRET not in str(rows)
    assert set(rows[0]) <= {"id", "file_id", "page_no", "visibility", "vis_org_id", "vis_group_id", "created_at", "resolved_at", "assignee_id",
                            "vis_org", "vis_group", "assignee", "read_at", "comments"}


def test_outside_office_editing_only_on_main(ctx):
    """Outside Office editing opens the master, which is main's: refused unless the person's line is main."""
    owner("update folder_perm set level = 'view', can_edit = true where folder_id = %s", (S["fin"],))    # edit rides on view
    try:
        got = {w: as_app(w, "select my_file_can_edit(%s)", (S["cim"],))[0][0] for w in OUTSIDE}
        assert got == {ON_MAIN: True, BRANCH: False, SPLIT: True, HELD: False}
    finally:
        owner("update folder_perm set level = 'download_marked', can_edit = false where folder_id = %s", (S["fin"],))


def test_emails_outbox_and_the_updated_banner(ctx):
    """A new main version is news only to people on main: their visits are told "updated" and only they
    are emailed by Notify people. Someone on the branch keeps reading their state and is not told."""
    r = S["jim"].post(f"/api/files/{S['cim']}/redact", json={"boxes": [{"page": 2, "x": 0.1, "y": 0.5, "w": 0.4, "h": 0.04}], "version": 2})
    assert r.status_code == 200, r.text
    settle(ctx)
    for who in (ON_MAIN, SPLIT):
        assert S[who].get(f"/api/sessions/{S['visit_' + who]}/pages/1", params={"w": W, "s": 0}).status_code == 409
    assert S[BRANCH].get(f"/api/sessions/{S['visit_' + BRANCH]}/pages/1", params={"w": W, "s": 0}).status_code == 200
    who = S["jim"].get(f"/api/files/{S['cim']}/notify").json()["people"]
    assert sorted(p["email"].split("@")[0] for p in who) == sorted([ON_MAIN, SPLIT])
    n = len(ctx.mailer.sent)
    assert S["jim"].post(f"/api/files/{S['cim']}/notify", json={"note": "v3"}).json()["sent"] == 2
    assert sorted(m[0].split("@")[0] for m in ctx.mailer.sent[n:]) == sorted([ON_MAIN, SPLIT])
    with psycopg.connect(APP) as c:                          # file_on_main is staff knowledge
        c.execute("set search_path = vdr, public")
        c.execute("select set_config('vdr.account_id', %s, true)", (S["ids"][ON_MAIN],))
        assert c.execute("select file_on_main(%s, %s::uuid[])", (S["cim"], [S["ids"][ON_MAIN]])).fetchone()[0] == []


def test_staff_view_as_is_not_a_reader_path(ctx):
    """Staff never sit on a branch: their visits are main's, from main's version. View as is package J."""
    v = S["jim"].post(f"/api/files/{S['cim']}/open").json()
    run(ctx)
    assert owner("select rendition_id, branch_state_id from view_session where id = %s", (v["session_id"],)) == [(None, None)]
    src = as_app("jim", "select storage_key from session_source(%s)", (v["session_id"],))[0][0]
    assert src == owner("select storage_key from file where id = %s", (S["cim"],))[0][0]
    assert as_app("jim", "select (my_line(%s)).rendition_id", (S["cim"],))[0][0] is not None


def test_duplicate_upload_check_never_compares_against_what_they_cannot_see(ctx):
    """The pre-upload check compares the upload's hash with main's current version. Someone whose line is
    not main must never learn that their file equals it (it would confirm what the branch hides)."""
    sha = owner("select encode(sha256, 'hex') from file where id = %s", (S["cim"],))[0][0]
    for who in OUTSIDE:
        r = S[who].post(f"/api/rooms/{S['room']}/uploads/check", json={"items": [{"name": "Copy.pdf", "folder_id": S["fin"], "sha256": sha}]})
        assert r.status_code == 200
        same = [x["id"] for x in r.json()["items"][0]["same"]]
        assert (same == [S["cim"]]) == (who in (ON_MAIN, SPLIT)), (who, same)


# =============================================================================== beyond the rows
def test_until_f_is_deployed_a_branch_is_being_prepared(ctx):
    """With no rendition reader (Package F not merged), a branch reader's sharp strips, find and download wait
    (202); nothing falls back to main. The whole page from their stored copy still shows."""
    try:
        from dataroom import renditions  # noqa: F401
        pytest.skip("Package F is deployed: its reader is used")
    except ImportError:
        pass
    sid = S[f"visit_{BRANCH}"]
    lines.READER = None
    try:
        r = S[BRANCH].get(f"/api/sessions/{sid}/pages/1", params={"w": W + 192, "s": 0})
        assert r.status_code == 202 and r.json()["status"] == "preparing"
        assert S[BRANCH].get(f"/api/sessions/{sid}/find", params={"q": "price"}).status_code == 202
        # pages of her own rendition already drawn at print size (an earlier download) are kept by content key
        # and may still be served; anything not drawn waits. Either way, never main's.
        d = S[BRANCH].get(f"/api/files/{S['cim']}/download")
        assert d.status_code in (200, 202)
        if d.status_code == 200:
            doc = pikepdf.open(io.BytesIO(d.content))
            im = doc.pages[0].Resources.XObject.Im0
            assert dark(np.frombuffer(zlib.decompress(im.read_raw_bytes()), np.uint8).reshape(int(im.Height), int(im.Width), 3)) > 0.8
        assert S[ON_MAIN].get(f"/api/sessions/{S['visit_' + ON_MAIN]}/pages/1", params={"w": W + 192, "s": 0}).status_code in (200, 409)
    finally:
        lines.READER = f_read


# =============================================================================== beyond the rows: the record
def test_trace_names_the_person_the_branch_and_the_state(ctx):
    """A leak of a branch page names the reader, the branch and the state they were served (plan 8.5)."""
    img = page(S[BRANCH], S[f"visit_{BRANCH}"])
    b = io.BytesIO()
    Image.fromarray(img).save(b, "PNG")
    t = S["jim"].post(f"/api/files/{S['cim']}/trace", files={"image": ("leak.png", b.getvalue(), "image/png")}).json()
    assert t["found"] and t["person"]["email"].startswith(BRANCH), t
    assert t["branch"] == {"id": S["branch"], "name": "Sponsors", "state": 2}
    assert t["latest_version"] == 3 and t["version"] == 1
