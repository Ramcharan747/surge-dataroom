"""Spare copies: the robust watermark layer, who may open what, and the whole path from a
stored PDF to a traced leak. Slow (the robust layer takes about two seconds a page)."""
import io
import os
import threading
from pathlib import Path

import numpy as np
import psycopg
import pytest
from PIL import Image

pytest.importorskip("trustmark")
from dataroom import copies, mark, robust, worker  # noqa: E402
from dataroom.crypto import Master, encrypt_bytes  # noqa: E402
from dataroom.pipeline import clean_pdf, render_pdf  # noqa: E402
from dataroom.storage import LocalStore  # noqa: E402
from test_pipeline import make_pdf  # noqa: E402

KEY = b"m" * 32
OWNER, APP, WORKER = (os.environ.get(k) for k in ("VDR_OWNER_DSN", "VDR_APP_DSN", "VDR_WORKER_DSN"))
needs_db = pytest.mark.skipif(not (OWNER and APP and WORKER), reason="set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
ID = {}


def uid(n):
    return ID.setdefault(n, f"00000000-0000-4000-9000-{len(ID) + 1:012d}")


def jpeg(a, q):
    b = io.BytesIO()
    Image.fromarray(a).save(b, "JPEG", quality=q)
    return np.asarray(Image.open(b).convert("RGB"))


def shown(a, s):
    """A page as a screen draws it at another scale, which is what a screenshot captures."""
    im = Image.fromarray(a)
    return np.asarray(im.resize((round(im.width * s), round(im.height * s)), Image.LANCZOS if s < 1 else Image.BILINEAR))


def resized(a, s):
    im = Image.fromarray(a)
    return np.asarray(im.resize((round(im.width * s), round(im.height * s)), Image.LANCZOS).resize(im.size, Image.LANCZOS))


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    return next(render_pdf(make_pdf(tmp_path_factory.mktemp("p") / "a.pdf", pages=1), copies.WIDTH))


def test_strips_cover_the_page_once():
    assert copies.strips(3148) == [(0, 1024), (1024, 2048), (2048, 3072), (3072, 3148)]
    assert copies.strips(2085) == [(0, 1024), (1024, 2085)]             # a sliver is joined to the strip above
    assert copies.strips(900) == [(0, 900)]
    assert copies.on_ladder(768) and copies.on_ladder(2432) and copies.on_ladder(4864)
    assert not any(copies.on_ladder(w) for w in (704, 1224, 2000, 4928))


def test_a_page_sent_sharp_is_rebuilt_from_its_recipe_and_traced(tmp_path):
    """A visit shown at 2x: the page is drawn at 2432 px, the robust layer comes from the 1224 copy,
    and tracing builds the page again from what was logged instead of reading a stored file."""
    pdf = make_pdf(tmp_path / "a.pdf", pages=1).read_bytes()
    code, other, W = mark.new_code(), mark.new_code(), 2432
    clean_base, clean = copies.render_page(pdf, 1, copies.WIDTH), copies.render_page(pdf, 1, W)
    assert np.array_equal(clean_base, next(render_pdf(tmp_path / "a.pdf", copies.WIDTH)))
    base, label = robust.embed(clean_base, code, KEY), f"jane@lender.example · {code}"
    sent = copies.compose(clean, clean_base, base, code, KEY, label)
    assert sent.shape[1] == W and np.abs(sent.astype(int) - clean.astype(int)).mean() < 1.5
    log = copies.Sent(W, label, {str(k): copies.pixel_hash(sent[a:b]) for k, (a, b) in enumerate(copies.strips(sent.shape[0]))})
    built = []

    def candidates(n):
        yield other, copies.Ref(copies.WIDTH, lambda: None)             # someone else's visit with nothing to read
        yield code, copies.Ref(W, lambda: built.append(1) or copies.rebuilt_reference(clean, clean_base, base, code, KEY, log))

    r = copies.trace_leak(jpeg(sent, 75), [clean_base], KEY, candidates)             # whole page as JPEG: robust layer, read at 1224
    assert (r.ok, r.code, r.reason) == (True, code, "robust layer") and not built    # the page was not even rebuilt
    r = copies.trace_leak(sent[400:560, 300:520], [clean_base], KEY, candidates)     # 160 px of a Retina screenshot
    assert (r.ok, r.code, r.page, r.reason) == (True, code, 1, "dot code")
    r = copies.trace_leak(shown(sent, 0.8)[300:1100, 200:1200], [clean_base], KEY, candidates)   # browser zoom 80 %
    assert (r.ok, r.code) == (True, code)
    wrong = copies.Sent(W, label, {"0": "0" * 64})                                   # the log says something else was sent
    assert copies.rebuilt_reference(clean, clean_base, base, code, KEY, wrong) is None
    assert copies.rebuilt_reference(clean, clean_base, base, code, KEY, copies.Sent(W, label, log.hashes, recipe=copies.RECIPE + 1)) is None
    # the visible line is drawn to scale: about the same share of the page is touched at both widths
    line = lambda a, b: (np.abs(a.astype(int) - b.astype(int)).max(axis=2) > 0).mean()          # noqa: E731
    one = mark.visible_line(clean_base, code, KEY, label)
    two = mark.visible_line(clean, code, KEY, label, scale=W / copies.WIDTH)
    assert 0.6 < line(two, clean) / line(one, clean_base) < 1.6


def test_robust_layer_survives_what_the_dot_code_cannot(page):
    code = mark.new_code()
    base = robust.embed(page, code, KEY)
    served = mark.mark_page(base, code, KEY, f"jane@lender.example · {code}")       # fast layers on top
    assert np.abs(served.astype(int) - page.astype(int)).mean() < 1.5               # still light on the page
    for what, leak in {"exact": served, "JPEG 75": jpeg(served, 75), "half size": resized(served, 0.5)}.items():
        assert robust.read(leak, KEY)[0] == code, what
    assert robust.read(page, KEY)[0] is None                                        # clean page names nobody
    assert robust.read(served, b"another-secret-key-of-32-bytes!!")[0] is None      # wrong secret names nobody


def test_dot_code_reads_a_small_crop_only_against_its_own_copy(page):
    a, b = mark.new_code(), mark.new_code()
    base_a, base_b = robust.embed(page, a, KEY), robust.embed(page, b, KEY)
    served = mark.mark_page(base_a, a, KEY, f"jane@lender.example · {a}")
    y, x, s = 150, 140, 110
    r = mark.read_aligned(served[y:y + s, x:x + s], base_a[y:y + s, x:x + s], KEY)
    assert r.ok and r.code == a
    other = mark.read_aligned(served[y:y + s, x:x + s], base_b[y:y + s, x:x + s], KEY)
    assert not (other.ok and other.code == b)                                       # never credited to someone else


# ----------------------------------------------------------------------------- database rules
@pytest.fixture(scope="module")
def db():
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
        c.execute("set search_path = vdr, public")
        for o in ["surge", "northgate", "other"]:
            c.execute("insert into org (id, name) values (%s, %s)", (uid("o_" + o), o))
        for n, o, staff in [("jim", "surge", True), ("jane", "northgate", False), ("priya", "northgate", False),
                            ("marcus", "northgate", False), ("daniel", "northgate", False), ("stranger", "other", False)]:
            c.execute("insert into account (id, email, name, org_id, is_staff) values (%s, %s, %s, %s, %s)",
                      (uid(n), n + "@x.example", n, uid("o_" + o), staff))
        c.execute("insert into room (id, name, kind) values (%s, 'willow', 'deal')", (uid("room"),))
        c.execute("insert into room_group (id, room_id, name, access_ends_at) values (%s, %s, 'lenders', now() + interval '30 days')", (uid("g"), uid("room")))
        for n in ["jane", "priya", "marcus", "daniel"]:
            c.execute("insert into membership (group_id, account_id, status, terms_accepted_at) values (%s, %s, 'active', now())", (uid("g"), uid(n)))
        c.execute("insert into folder (id, room_id, name) values (%s, %s, 'fin')", (uid("fin"), uid("room")))
        c.execute("insert into folder_perm values (%s, %s, 'view')", (uid("fin"), uid("g")))
        for f, st in [("cim", "published"), ("qoe", "unpublished")]:
            c.execute("insert into file (id, room_id, folder_id, name, kind, status, uploaded_by) values (%s, %s, %s, %s, 'pdf', %s, %s)",
                      (uid(f), uid("room"), uid("fin"), f, st, uid("jim")))
    yield


def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


def open_doc(who, file="cim"):
    with psycopg.connect(APP) as c:
        c.execute("set search_path = vdr, public")
        if who:
            c.execute("select set_config('vdr.account_id', %s, true)", (uid(who),))
        row = c.execute("select * from open_document(%s, '203.0.113.9', 'test')", (uid(file),)).fetchone()
        c.commit()
        return dict(zip(["session", "copy", "code", "status", "pages_done", "reused"], row))


@needs_db
def test_only_people_who_may_see_a_file_can_open_it(db):
    for who, file in [(None, "cim"), ("stranger", "cim"), ("jane", "qoe")]:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            open_doc(who, file)
    assert owner("select count(*) from marked_copy")[0][0] == 0                     # refused requests create nothing


@needs_db
def test_first_open_takes_a_copy_and_queues_the_next_spare(db):
    jane = open_doc("jane")
    assert not jane["reused"] and len(jane["code"]) == 8
    rows = owner("select account_id is null, status from marked_copy where file_id = %s order by created_at", (uid("cim"),))
    assert rows == [(False, "queued"), (True, "queued")]                            # hers, plus a spare for the next person
    assert owner("select count(*) from job where kind = 'mark_copy' and status = 'queued'")[0][0] == 2

    again = open_doc("jane")                                                        # same person, same file: same copy
    assert again["reused"] and again["copy"] == jane["copy"] and again["code"] == jane["code"] and again["session"] != jane["session"]
    assert owner("select count(*) from marked_copy")[0][0] == 2

    spare = owner("select id from marked_copy where account_id is null")[0][0]
    priya = open_doc("priya")                                                       # next person gets the spare...
    assert priya["copy"] == spare and priya["code"] != jane["code"]
    assert owner("select count(*) from marked_copy where account_id is null")[0][0] == 1     # ...and a new spare is queued
    assert owner("select count(*) from audit where action = 'file.opened'")[0][0] == 3


@needs_db
def test_two_people_opening_at_the_same_moment_never_share_a_copy(db):
    got, a = {}, psycopg.connect(APP)
    a.execute("set search_path = vdr, public")
    a.execute("select set_config('vdr.account_id', %s, true)", (uid("marcus"),))
    got["marcus"] = a.execute("select copy_id, code from open_document(%s)", (uid("cim"),)).fetchone()   # not committed yet
    t = threading.Thread(target=lambda: got.update(daniel=open_doc("daniel")))
    t.start()
    t.join(1.0)                                    # daniel waits for marcus to finish (the audit log is strictly ordered)
    a.commit()
    a.close()
    t.join(20)
    assert not t.is_alive() and got["daniel"]["copy"] != got["marcus"][0] and got["daniel"]["code"] != got["marcus"][1]
    codes = [r[0] for r in owner("select code from marked_copy")]
    assert len(codes) == len(set(codes))
    assert owner("select count(*) from (select account_id from marked_copy where account_id is not null group by 1 having count(*) > 1) x")[0][0] == 0


@needs_db
def test_outside_people_cannot_see_the_copy_table(db):
    with psycopg.connect(APP) as c:
        c.execute("set search_path = vdr, public")
        c.execute("select set_config('vdr.account_id', %s, true)", (uid("jane"),))
        assert c.execute("select count(*) from marked_copy").fetchone()[0] == 0
        for sql in ["select ensure_spare(%s)", "insert into job (kind, file_id) values ('mark_copy', %s)"]:
            with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():
                c.execute(sql, (uid("cim"),))


# ----------------------------------------------------------------------------- stored PDF -> traced leak
@needs_db
def test_worker_builds_copies_and_leaks_trace_to_the_right_person(db, tmp_path):
    store, master = LocalStore(tmp_path / "store"), Master(os.urandom(32))
    clean = tmp_path / "clean.pdf"
    clean_pdf(make_pdf(tmp_path / "cim.pdf", pages=2, active=True), clean)
    wrapped, blob = encrypt_bytes(clean.read_bytes(), master, uid("cim"))
    store.put("files/cim/clean.pdf", blob)
    owner("update file set storage_key = 'files/cim/clean.pdf', wrapped_key = %s, pages = 2 where id = %s", (wrapped, uid("cim")))
    owner("""insert into file_version (file_id, version, storage_key, wrapped_key, aad, pages, bytes)
             select id, version, storage_key, wrapped_key, id::text, pages, 0 from file where id = %s
             on conflict (file_id, version) do update set storage_key = excluded.storage_key, wrapped_key = excluded.wrapped_key, aad = excluded.aad, pages = excluded.pages""", (uid("cim"),))
    owner("update file_gate set scan = 'clean' where file_id = %s", (uid("cim"),))   # a version made here skipped the gate (020), which holds it

    built = 0
    while worker.run_once(WORKER, store, master, KEY, kinds=("mark_copy",)):     # (the version's search reading is an index job)
        built += 1
    rows = owner("select id::text, code, account_id::text, status, pages_done from marked_copy order by created_at")
    assert built == len(rows) >= 5 and all(r[3] == "ready" and r[4] == 2 for r in rows)
    assert open_doc("jane")["status"] == "ready"                                    # her next visit finds it waiting

    # a worker stopped mid-build (every deploy restarts it): the job is picked up again once its lease runs out
    while worker.run_once(WORKER, store, master, KEY):                               # nothing else queued
        pass
    stuck = rows[0][0]
    owner("update marked_copy set status = 'building', pages_done = 1 where id = %s", (stuck,))
    owner("insert into job (kind, file_id, payload, status, attempts, locked_at) values ('mark_copy', %s, jsonb_build_object('copy', %s::text), 'running', 1, now() - interval '1 minute')", (uid("cim"), stuck))
    assert not worker.run_once(WORKER, store, master, KEY)                          # still within its lease: left alone
    owner("update job set locked_at = now() - interval '10 minutes' where status = 'running'")
    assert worker.run_once(WORKER, store, master, KEY)
    assert owner("select status, pages_done from marked_copy where id = %s", (stuck,)) == [("ready", 2)]
    assert owner("select count(*) from job where status in ('running', 'queued') and kind not in ('org_icon', 'analyse')") == [(0,)]   # firm icons (028) and analyses (046) have their own pools
    assert b"Page 1" not in b"".join(p.read_bytes() for p in (tmp_path / "store").rglob("*") if p.is_file())

    by_person = {r[2]: r for r in rows}
    pages = list(render_pdf(clean, copies.WIDTH))

    visits = {}

    def candidates(n):                                  # every visit's page as it was sent, less its dots, as the API does
        for (who, vn), (img, cid, code) in visits.items():
            if vn == n:
                base = copies.load_base(store, master, cid, n)
                yield code, np.clip(img.astype(np.int16) - mark.dot_layer(base, code, KEY).astype(np.int16) + 128, 0, 255).astype(np.uint8)

    def served(who, n):
        """What the browser shows: the page at 1224 built from the copy (the recipe path; nothing is kept per visit)."""
        cid, code, *_ = by_person[uid(who)]
        label = f"{who}@x.example · {code}"
        img = copies.compose(pages[n - 1], pages[n - 1], copies.load_base(store, master, cid, n), code, KEY, label)
        body = copies.webp(img)
        assert len(body) < 600_000 and body[8:12] == b"WEBP"     # was 1.3 MB as PNG
        img = copies.decode(body)
        assert np.array_equal(img, copies.serve_page(store, master, cid, n, code, KEY, label))   # lossless, and the same pixels as the old whole-page path
        visits[(who, n)] = (img, cid, code)
        return img, code

    img, jane_code = served("jane", 1)
    r = copies.trace_leak(jpeg(img, 75), pages, KEY, candidates)                    # whole page, saved as JPEG
    assert (r.ok, r.code, r.page, r.reason) == (True, jane_code, 1, "robust layer")
    r = copies.trace_leak(img[150:260, 140:250], pages, KEY, candidates)            # 110 px pixel-exact crop
    assert (r.ok, r.code, r.page, r.reason) == (True, jane_code, 1, "dot code")

    img2, priya_code = served("priya", 2)
    r = copies.trace_leak(resized(img2, 0.6)[0:800, 0:700], pages, KEY, candidates)  # part of page 2, shrunk and scaled back
    assert (r.ok, r.code, r.page) == (True, priya_code, 2) and priya_code != jane_code
    # Real screenshots are never at the scale the page was sent (12 Nov: Ram's Retina screenshot
    # found the page but read nothing). Each is traced at the scale it was taken.
    # The piece starts at the left margin so it holds the words "Page 2": the two test pages differ in nothing else,
    # and a piece without them could be either page (it used to start at 400 and named page 1 as often as page 2).
    r = copies.trace_leak(shown(img2, 1.57)[450:1050, 200:800], pages, KEY, candidates)   # Mac, viewer fit to width, 600 px piece
    assert (r.ok, r.code, r.page) == (True, priya_code, 2)
    r = copies.trace_leak(shown(img2, 0.78), pages, KEY, candidates)                      # Windows at 100 %, the whole page
    assert (r.ok, r.code, r.page) == (True, priya_code, 2)
    r = copies.trace_leak(jpeg(shown(img, 2.0)[300:1300, 250:1250], 75), pages, KEY, candidates)  # zoomed in, saved as JPEG
    assert (r.ok, r.code, r.page) == (True, jane_code, 1)
    assert not copies.trace_leak(pages[0][100:400, 100:500], pages, KEY, candidates).ok       # a clean page names nobody
    per_page = store.size("copies") / (len(rows) * 2)
    Path(os.environ.get("VDR_REPORT", tmp_path / "report.txt")).write_text(f"stored size per marked page: {per_page / 1024:.0f} KB\n")


def test_pages_built_once_across_processes(tmp_path):
    """Two API processes asking for the same page: the second reads what the first built (copies._Shared)."""
    import multiprocessing as mp
    import numpy as np
    from dataroom import copies
    root = str(tmp_path / "shared")
    made = mp.get_context("fork").Value("i", 0)

    def ask(out):
        c = copies._Cache(10 * 1024 * 1024, copies._Shared(root, 10 * 1024 * 1024))
        def make():
            with made.get_lock():
                made.value += 1
            return np.arange(1000, dtype=np.uint8).reshape(10, 100)
        out.put(c.get(("sent", "s", 1, 1280, "label"), make).sum())
    ctx = mp.get_context("fork"); q = ctx.Queue()
    ps = [ctx.Process(target=ask, args=(q,)) for _ in range(3)]
    [p.start() for p in ps]; [p.join(20) for p in ps]
    sums = {q.get(timeout=5) for _ in ps}
    assert made.value == 1 and len(sums) == 1
    off = copies._Cache(1024, copies._Shared("", 0))        # off: no directory, built in the process
    assert off.shared is None and off.get("k", lambda: b"x") == b"x"


def test_a_new_version_marks_only_the_tiles_it_changed(tmp_path):
    """A spare carried to a redacted version (copies.carry_copy): an untouched page is not stored again;
    on the redacted page only the tiles under the box are marked from nothing (the rest of the page is
    redrawn as a picture and moved a little, and keeps its mark); and it traces as well as a copy marked
    from nothing, as is, after JPEG and at another scale."""
    from dataroom import redact
    old = make_pdf(tmp_path / "old.pdf", pages=2)
    new = tmp_path / "new.pdf"
    redact.apply(old, [redact.Box(1, 0.2, 0.3, 0.4, 0.08)], new)
    store, master = LocalStore(tmp_path / "store"), Master(os.urandom(32))
    copies.build_copy(old, "carried", "ABCD2345", KEY, master, store)
    tm, calls, puts = robust._model(), [0], []
    real_encode, real_put = tm.encode, store.put
    tm.encode = lambda *a, **k: (calls.__setitem__(0, calls[0] + 1), real_encode(*a, **k))[1]
    store.put = lambda key, data: (puts.append(key), real_put(key, data))[1]
    try:
        assert copies.carry_copy(old, new, "carried", "ABCD2345", KEY, master, store) == 2
    finally:
        tm.encode, store.put = real_encode, real_put
    a, b = next(render_pdf(old, copies.WIDTH)), next(render_pdf(new, copies.WIDTH))
    assert a.shape == b.shape                                # the redacted page keeps its size (redact.same_size)
    boxes = robust.tiles(*a.shape[:2])
    under = [t for t in boxes if not (t[2] <= 0.2 * a.shape[1] or t[0] >= 0.6 * a.shape[1] or t[3] <= 0.3 * a.shape[0] or t[1] >= 0.38 * a.shape[0])]
    assert 0 < calls[0] <= len(under) + 2 < len(boxes)       # the tiles under the box, not the page
    assert puts == [copies._key("carried", 1)]               # page 2 did not change: its stored copy stands
    copies.build_copy(new, "fresh", "ABCD2345", KEY, master, store)
    assert np.array_equal(copies.load_base(store, master, "carried", 2), copies.load_base(store, master, "fresh", 2))
    carried, fresh = copies.load_base(store, master, "carried", 1), copies.load_base(store, master, "fresh", 1)
    for look in (lambda x: x, lambda x: jpeg(x, 70), lambda x: resized(x, 0.6)):
        got, want = robust.read(look(carried), KEY), robust.read(look(fresh), KEY)
        assert got[0] == "ABCD2345" and got[1] >= want[1] - 1


def test_page_rail_pictures_are_made_once_per_copy_version_and_page(tmp_path, monkeypatch):
    """16 Nov 2026: the page rail's pictures were decoded, resized and encoded again for every visit.
    Now one is made per copy, version and page, kept encrypted beside the copy and in memory."""
    store, master = LocalStore(tmp_path / "store"), Master(os.urandom(32))
    white = np.full((1584, 1224, 3), 255, np.uint8)
    dark = white.copy()
    dark[200:900, 100:1100] = 30
    store.put(copies._key("c1", 1), copies._pack(white, master, "c1/1"))
    copies._thumbs.clear()
    made, real = [], copies.thumbnail
    monkeypatch.setattr(copies, "thumbnail", lambda *a, **k: (made.append(a[2:4]), real(*a, **k))[1])
    t1 = copies.page_thumb(store, master, "c1", 1, 1)
    assert copies.decode(t1).shape[1] == copies.THUMB_W and made == [("c1", 1)]
    assert copies.page_thumb(store, master, "c1", 1, 1) == t1 and len(made) == 1      # from memory
    assert b"WEBP" not in store.get(copies._thumb_key("c1", 1, 1))                   # kept encrypted
    copies._thumbs.clear()                                                             # another process, or a restart
    assert copies.page_thumb(store, master, "c1", 1, 1) == t1 and len(made) == 1      # from the store
    # the copy carried to version 2 with that page changed: a new picture, never the old one
    store.put(copies._key("c1", 1), copies._pack(dark, master, "c1/1"))
    t2 = copies.page_thumb(store, master, "c1", 2, 1)
    assert t2 != t1 and len(made) == 2
    # one that cannot be read is made again
    store.put(copies._thumb_key("c1", 2, 1), b"torn")
    copies._thumbs.clear()
    assert copies.page_thumb(store, master, "c1", 2, 1) == t2 and len(made) == 3
