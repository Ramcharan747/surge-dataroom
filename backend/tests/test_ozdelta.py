"""Package X, Office deltas (dataroom/ozdelta.py, dataroom/ozdelta_jobs.py, migration 047).

An Office edit is kept as the parts of the saved file that its version's original does not have. These
tests show: the rebuilt file has the saved file's parts (names, order, bytes, stored parts stored); pictures
LibreOffice renamed are taken from the original by content; removed and added parts; zip order and
compression differences; old binary formats and anything else that is not a plain zip are kept whole;
the whole file is kept when the proof fails; rebuild timings at 5 MB and 100 MB; and, against the test
database, the make_delta job end to end with who may queue it and that a decided row never changes.

Synthetic files only: zips built here with the part names and layout of Word, Excel, PowerPoint and ODF
files, pictures as random bytes (as incompressible as a JPEG)."""
import io
import json
import os
import statistics
import struct
import subprocess
import sys
import time
import uuid
import zipfile
from contextlib import contextmanager
from pathlib import Path

import psycopg
import pytest

from dataroom import ozdelta as oz

D, S = zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED
RNG_SEED = 7


def office(parts, level=6, comment=b""):
    """A zip of (name, bytes, method) in that order."""
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for name, data, method in parts:
            z.writestr(zipfile.ZipInfo(name, (2026, 11, 16, 10, 0, 0)), data, compress_type=method,
                       compresslevel=level if method == D else None)
        z.comment = comment
    return b.getvalue()


def pic(n, seed):
    return (seed.to_bytes(4, "big") * 4) + os.urandom(n)


def xml(tag, n=200):
    return (f'<?xml version="1.0" encoding="UTF-8"?><{tag}>' + "".join(f"<p>paragraph {i} of the {tag}</p>" for i in range(n)) + f"</{tag}>").encode()


def docx(pics, body="document", names=None, level=6, pic_method=D):
    names = names or [f"word/media/image{k + 1}.jpeg" for k in range(len(pics))]
    return office([("[Content_Types].xml", xml("Types", 5), D), ("_rels/.rels", xml("Relationships", 3), D),
                   ("word/document.xml", xml(body), D), ("word/styles.xml", xml("styles", 50), D),
                   *[(n, p, pic_method) for n, p in zip(names, pics)],
                   ("word/_rels/document.xml.rels", xml("Relationships", 5), D), ("docProps/core.xml", xml("core", 2), D)], level)


def parts_of(data):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return [(i.filename, z.read(i), i.compress_type) for i in z.infolist()]


def same_parts(a, b):
    return [(n, d) for n, d, _ in parts_of(a)] == [(n, d) for n, d, _ in parts_of(b)]


# =============================================================================== make, apply, prove
def test_the_rebuilt_file_has_identical_parts():
    photos = [pic(300_000, k) for k in range(4)]
    orig = docx(photos, level=9)                                     # made by Word: another deflate level
    saved = docx(photos, body="document, edited", level=1)           # saved elsewhere: another level, one part changed
    m = oz.make(orig, saved)
    assert (m.parts, m.from_base, m.renamed, m.changed, m.removed) == (10, 9, 0, 1, 0)
    rebuilt = oz.apply(orig, m.delta)
    oz.prove(saved, rebuilt)
    assert same_parts(saved, rebuilt) and rebuilt != saved           # the parts, not the zip's bytes
    with zipfile.ZipFile(io.BytesIO(rebuilt)) as z:
        assert z.testzip() is None                                    # every CRC right, as any reader checks
    assert len(m.delta) < 0.05 * len(saved)
    # the pictures were copied as compressed bytes, not inflated and deflated again
    assert [p[2] for p in parts_of(rebuilt)] == [p[2] for p in parts_of(saved)]


def test_pictures_libreoffice_renamed_are_taken_from_the_original():
    photos = [pic(250_000, k) for k in range(5)]
    orig = docx(photos, names=[f"word/media/image{k + 1}.jpeg" for k in range(5)])
    renamed = [f"word/media/{uuid.uuid4().hex}.jpg" for _ in range(5)]
    saved = docx(photos[::-1], body="document, edited", names=renamed)   # renamed and reordered
    m = oz.make(orig, saved)
    assert (m.renamed, m.from_base, m.changed) == (5, 5, 1)
    assert len(m.delta) < 20_000                                      # no picture in the delta
    rebuilt = oz.apply(orig, m.delta)
    oz.prove(saved, rebuilt)
    assert [n for n, _, _ in parts_of(rebuilt)] == [n for n, _, _ in parts_of(saved)]


def test_removed_and_added_parts():
    photos = [pic(200_000, k) for k in range(3)]
    orig = docx(photos)
    # LibreOffice drops one picture (deleted in the editor), adds a part of its own and a new picture
    new_pic = pic(150_000, 99)
    saved = office([(n, d, m) for n, d, m in parts_of(docx(photos[:2], body="edited")) if n != "docProps/core.xml"]
                   + [("word/media/image9.png", new_pic, D), ("docProps/app.xml", xml("Properties", 4), D)])
    m = oz.make(orig, saved)
    assert m.removed == 2                                             # image3 and core.xml
    assert (m.changed, m.from_base) == (3, 6)                         # document.xml and the 2 new parts
    rebuilt = oz.apply(orig, m.delta)
    oz.prove(saved, rebuilt)
    names = [n for n, _, _ in parts_of(rebuilt)]
    assert "word/media/image3.jpeg" not in names and "docProps/core.xml" not in names and "word/media/image9.png" in names


def test_zip_order_and_compression_differences():
    photos = [pic(100_000, k) for k in range(3)]
    orig = office([("mimetype", b"application/vnd.oasis.opendocument.text", S), ("content.xml", xml("content"), D),
                   *[(f"Pictures/{k}.jpg", p, S) for k, p in enumerate(photos)], ("META-INF/manifest.xml", xml("manifest"), D)])
    # saved: another order, the pictures deflated instead of stored, mimetype still first and stored
    saved = office([("mimetype", b"application/vnd.oasis.opendocument.text", S), ("META-INF/manifest.xml", xml("manifest"), D),
                    *[(f"Pictures/{k}.jpg", p, D) for k, p in reversed(list(enumerate(photos)))], ("content.xml", xml("content", 201), D)],
                   comment=b"made by LibreOffice")
    m = oz.make(orig, saved)
    assert m.changed == 1                                             # only content.xml; a picture's compression is not its content
    rebuilt = oz.apply(orig, m.delta)
    oz.prove(saved, rebuilt)
    with zipfile.ZipFile(io.BytesIO(rebuilt)) as z:
        assert z.infolist()[0].filename == "mimetype" and z.infolist()[0].compress_type == S
        assert z.comment == b"made by LibreOffice"
    # a part the saved file stores uncompressed is never taken from a compressed base part
    orig2 = office([("mimetype", b"application/vnd.oasis.opendocument.text", D), ("content.xml", xml("content"), D)])
    saved2 = office([("mimetype", b"application/vnd.oasis.opendocument.text", S), ("content.xml", xml("content"), D)])
    m2 = oz.make(orig2, saved2)
    assert m2.changed == 1 and m2.from_base == 1
    r2 = oz.apply(orig2, m2.delta)
    oz.prove(saved2, r2)
    assert parts_of(r2)[0][2] == S


def test_old_binary_formats_and_other_files_are_kept_whole():
    cfb = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + os.urandom(2 << 20)      # .doc, .xls, .ppt: compound files, not zips
    for saved, why in [(cfb, "old binary format"), (b"{\\rtf1\\ansi " + b"x" * (2 << 20) + b"}", "old binary format"),
                       (b"a,b,c\n" * 400_000, "old binary format")]:
        out = oz.decide([cfb], saved)
        assert out.form == "whole" and why in out.reason and out.delta is None
    # an Office file whose original is an old binary format (a .doc saved as .docx): no base to read, whole
    saved = docx([pic(1_200_000, 1)])
    out = oz.decide([cfb], saved)
    assert out.form == "whole" and "base 0" in out.reason


def test_small_files_and_deltas_that_save_too_little_are_kept_whole():
    small = docx([pic(100_000, 1)])
    assert oz.decide([small], small).reason == f"under {oz.MIN_BYTES} bytes"
    # text only: LibreOffice rewrites every part, so the delta is the whole file (Phase 0 M3)
    orig = office([("[Content_Types].xml", xml("Types"), D), ("xl/worksheets/sheet1.xml", os.urandom(1_500_000), S)])
    saved = office([("[Content_Types].xml", xml("Types", 201), D), ("xl/worksheets/sheet1.xml", os.urandom(1_500_000), S)])
    out = oz.decide([orig], saved)
    assert out.form == "whole" and out.reason.startswith("the delta is 100%") and out.stats["changed"] == 2


def test_the_whole_file_is_kept_when_the_proof_fails(monkeypatch):
    photos = [pic(400_000, k) for k in range(3)]
    orig, saved = docx(photos), docx(photos, body="edited")
    assert oz.decide([orig], saved).form == "delta"
    real = oz.apply

    def wrong(base, delta):                       # a rebuild that loses one byte of one picture
        z = parts_of(real(base, delta))
        z[4] = (z[4][0], z[4][1][:-1] + bytes([z[4][1][-1] ^ 1]), z[4][2])
        return office(z)
    monkeypatch.setattr(oz, "apply", wrong)
    out = oz.decide([orig], saved)
    assert out.form == "whole" and out.reason == "proof failed: a part's bytes differ" and out.delta is None


def test_prove_refuses_anything_but_identical_parts():
    a = office([("a.xml", b"<a/>", D), ("b.bin", b"0" * 1000, S), ("c.xml", b"<c/>", D)])
    for other, why in [(office([("a.xml", b"<a/>", D), ("c.xml", b"<c/>", D), ("b.bin", b"0" * 1000, S)]), "order"),
                       (office([("a.xml", b"<a/>", D), ("b.bin", b"0" * 1000, S)]), "order"),
                       (office([("a.xml", b"<A/>", D), ("b.bin", b"0" * 1000, S), ("c.xml", b"<c/>", D)]), "bytes differ"),
                       (office([("a.xml", b"<a/>", D), ("b.bin", b"0" * 1000, D), ("c.xml", b"<c/>", D)]), "uncompressed"),
                       (b"not a zip at all", "not a zip")]:
        with pytest.raises(oz.NotProved, match=why):
            oz.prove(a, other)
    oz.prove(a, office([("a.xml", b"<a/>", D), ("b.bin", b"0" * 1000, S), ("c.xml", b"<c/>", D)], level=9))


def test_a_delta_only_rebuilds_from_its_own_base():
    photos = [pic(200_000, k) for k in range(2)]
    orig, saved = docx(photos), docx(photos, body="edited")
    m = oz.make(orig, saved)
    with pytest.raises(oz.NotZip, match="another base"):
        oz.apply(docx(photos, body="another version"), m.delta)
    with pytest.raises(oz.NotZip, match="not a delta"):
        oz.apply(orig, saved)


def _patch(data, offset, fmt, value):
    b = bytearray(data)
    struct.pack_into(fmt, b, offset, value)
    return bytes(b)


def test_hostile_or_broken_zips_are_kept_whole_not_read():
    good = docx([pic(1_100_000, 1)])
    z = oz.read(good)
    cd = len(good) - 22 - sum(46 + len(p.name) for p in z.parts)       # where the central directory starts
    dup = office([("a.xml", b"1", D), ("b.xml", b"2", D)]).replace(b"b.xml", b"a.xml")
    enc = _patch(good, cd + 8, "<H", z.parts[0].flags | 1)                # the first part says it is encrypted
    crc = _patch(good, cd + 16, "<I", z.parts[0].crc ^ 1)                 # its CRC is wrong
    bomb = _patch(good, cd + 24, "<I", 0xFFFFFFFE)                        # claims to inflate to 4 GB
    for bad, why in [(dup, "same name"), (enc, "encrypted"), (good[:-30], "end record"), (bomb, "too many bytes"),
                     (good + b"trailing", "end record")]:
        with pytest.raises(oz.NotZip, match=why):
            oz.digests(oz.read(bad))
        assert oz.decide([good], bad, min_bytes=0).form == "whole"
    with pytest.raises(oz.NotZip, match="CRC"):
        oz.digests(oz.read(crc))
    assert oz.decide([good], crc).reason == "a part's size or CRC is wrong"


# =============================================================================== speed (plan section 15.4)
def _deck(mb, seed=0):
    n = max(1, mb)                                                    # pictures of about 1 MB, as in a photo deck
    photos = [pic(1_000_000, seed + k) for k in range(n)]
    slides = [(f"ppt/slides/slide{k + 1}.xml", xml(f"slide{k}", 40), D) for k in range(n)]
    rels = [(f"ppt/slides/_rels/slide{k + 1}.xml.rels", xml("Relationships", 2), D) for k in range(n)]
    head = [("[Content_Types].xml", xml("Types", 30), D), ("ppt/presentation.xml", xml("presentation", 30), D)]
    return photos, head, slides, rels


def _timed(mb):
    photos, head, slides, rels = _deck(mb)
    orig = office(head + slides + rels + [(f"ppt/media/image{k + 1}.jpeg", p, D) for k, p in enumerate(photos)], level=9)
    edited = [(n, d + b"<!-- saved -->", m) for n, d, m in head + slides + rels]          # every XML part rewritten
    saved = office(edited + [(f"ppt/media/{uuid.uuid4().hex}.jpg", p, D) for p in photos], level=1)   # every picture renamed
    t = time.perf_counter()
    out = oz.decide([orig], saved)
    t_decide = time.perf_counter() - t
    assert out.form == "delta", out.reason
    times = []
    for _ in range(5):
        t = time.perf_counter()
        rebuilt = oz.apply(orig, out.delta)
        times.append(time.perf_counter() - t)
    oz.prove(saved, rebuilt)
    return {"orig_mb": round(len(orig) / 2**20, 1), "delta_kb": round(len(out.delta) / 1024, 1), "renamed": out.stats["renamed"],
            "rebuild_ms_median": round(statistics.median(times) * 1000, 1), "rebuild_ms_max": round(max(times) * 1000, 1),
            "decide_ms": round(t_decide * 1000, 1)}


def test_rebuild_at_5_mb_is_under_50_ms():
    r = _timed(5)
    print("ozdelta 5 MB", json.dumps(r))
    assert r["renamed"] == 5 and r["rebuild_ms_median"] < 50


def test_rebuild_at_100_mb_is_under_1_s():
    r = _timed(100)
    print("ozdelta 100 MB", json.dumps(r))
    assert r["renamed"] == 100 and r["rebuild_ms_median"] < 1000


@pytest.mark.skipif(not Path("/proc/self/clear_refs").exists(), reason="Linux only")
def test_memory_of_the_job_at_the_largest_upload():
    """make_delta decides on a 200 MB file (the upload limit) inside the worker's memory cap."""
    from dataroom import ozdelta_jobs
    code = f"""
import sys, gc
sys.path.insert(0, {str(Path(__file__).parents[1])!r}); sys.path.insert(0, {str(Path(__file__).parent)!r})
import test_ozdelta as t
from dataroom import ozdelta as oz
def mb(k):
    return next(int(l.split()[1]) // 1024 for l in open("/proc/self/status") if l.startswith(k))
photos, head, slides, rels = t._deck(195)
orig = t.office(head + slides + rels + [(f"ppt/media/image{{k}}.jpeg", p, t.D) for k, p in enumerate(photos)])
saved = t.office([(n, d + b"x", m) for n, d, m in head + slides + rels] + [(f"ppt/media/{{k}}.jpg", p, t.D) for k, p in enumerate(photos)])
del photos; gc.collect()
open("/proc/self/clear_refs", "w").write("5")     # resets the peak, so it is the decision's own
before = mb("VmRSS")
out = oz.decide([orig], saved)
assert out.form == "delta", out.reason
print(len(saved), before, mb("VmHWM"))
"""
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stderr[-2000:]
    size, before_mb, peak_mb = map(int, r.stdout.split())
    print("ozdelta memory", json.dumps({"saved_mb": round(size / 2**20), "rss_with_both_files_mb": before_mb, "peak_mb": peak_mb}))
    # the job holds the saved file and the original decrypted (decrypting one costs its size again, briefly,
    # before the decision starts), then the rebuilt file
    assert peak_mb < ozdelta_jobs.MEM_MB


# =============================================================================== the job, against the test database
OWNER, APP, WORKER = (os.environ.get(k) for k in ("VDR_OWNER_DSN", "VDR_APP_DSN", "VDR_WORKER_DSN"))
needs_db = pytest.mark.skipif(not (OWNER and APP and WORKER), reason="set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
MIGRATIONS = sorted((Path(__file__).parents[2] / "db" / "migrations").glob("*.sql"))
ID: dict = {}


def uid(n):
    return ID.setdefault(n, f"00000000-0000-4000-b047-{len(ID) + 1:012d}")


def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


@contextmanager
def as_user(name):
    with psycopg.connect(APP) as c:
        c.execute("set search_path = vdr, public")
        c.execute("select set_config('vdr.account_id', %s, true)", (uid(name),))
        yield c
        c.commit()


@pytest.fixture(scope="module")
def room(tmp_path_factory):
    if not (OWNER and APP and WORKER):
        pytest.skip("no test database")
    from dataroom import ozdelta_jobs  # noqa: F401  (registers make_delta)
    from dataroom.crypto import Master, encrypt_bytes
    from dataroom.storage import LocalStore
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
    ID.clear()
    owner("insert into org (id, name, domain) values (%s, 'Surge', 'surge.example'), (%s, 'Northgate', 'northgate.example')",
          (uid("o_surge"), uid("o_ng")))
    for n, org, staff, role in [("jim", "o_surge", True, "deal_lead"), ("rita", "o_surge", True, "read_only"), ("dana", "o_ng", False, None)]:
        owner("insert into account (id, email, name, org_id, is_staff, role, all_rooms) values (%s, %s, %s, %s, %s, %s, true)",
              (uid(n), f"{n}@x.example", n.capitalize(), uid(org), staff, role))
    owner("insert into room (id, name, kind, created_by) values (%s, 'willow', 'deal', %s)", (uid("room"), uid("jim")))
    owner("insert into folder (id, room_id, name) values (%s, %s, 'fin')", (uid("folder"), uid("room")))
    store, master = LocalStore(tmp_path_factory.mktemp("store")), Master(os.urandom(32))
    files = {}
    photos = [pic(400_000, k) for k in range(4)]
    for name, kind, data in [("deck", "pptx", docx(photos)), ("memo", "docx", docx([pic(50_000, 9)])),
                             ("old", "doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + os.urandom(1_500_000))]:
        owner("""insert into file (id, room_id, folder_id, name, kind, status, uploaded_by, storage_key, wrapped_key, pages, version)
                 values (%s, %s, %s, %s, %s, 'published', %s, %s, '\\x00', 3, 1)""",
              (uid(name), uid("room"), uid("folder"), name, kind, uid("jim"), f"files/{uid(name)}/v1.pdf"))
        owner("""insert into file_version (file_id, version, storage_key, wrapped_key, aad, pages, bytes)
                 values (%s, 1, %s, '\\x00', 'a', 3, 0) on conflict do nothing""", (uid(name), f"files/{uid(name)}/v1.pdf"))
        key = f"files/{uid(name)}/orig.{kind}"
        wrapped, blob = encrypt_bytes(data, master, key)
        store.put(key, blob)
        owner("insert into file_original (file_id, version, kind, storage_key, wrapped_key, aad, bytes, sha256) values (%s, 1, %s, %s, %s, %s, %s, %s)",
              (uid(name), kind, key, wrapped, key, len(data), b"\0" * 32))
        files[name] = data
    return {"store": store, "master": master, "files": files, "photos": photos}


def new_layer(f, kind="office_delta", ord_=1):
    lid = str(uuid.uuid4())
    owner("""insert into file_layer (id, file_id, base_version, kind, ord, payload, content_hash, created_by)
             values (%s, %s, 1, %s, %s, '{}', %s, %s)""", (lid, uid(f), kind, ord_, os.urandom(32), uid("jim")))
    return lid


def run_jobs(room):
    from dataroom import worker
    n = 0
    while worker.run_once(WORKER, room["store"], room["master"], b"\0" * 32, kinds=("make_delta",)):
        n += 1
    return n


def row(layer):
    r = owner("select status, whole_key, delta_key, whole_bytes, stored_bytes, report from office_delta where layer_id = %s", (layer,))
    return dict(zip(["status", "whole_key", "delta_key", "whole_bytes", "stored_bytes", "report"], r[0])) if r else None


@needs_db
def test_an_edit_is_stored_whole_then_kept_as_a_proved_delta(room):
    from dataroom import warm
    store, master = room["store"], room["master"]
    saved = docx(room["photos"][::-1], body="edited in the browser", names=[f"word/media/{k}.jpg" for k in range(4)])
    layer = new_layer("deck")
    with as_user("jim") as c:
        key = oz.stash(c, store, master, layer, "pptx", saved)
    assert key == f"files/{uid('deck')}/layers/{layer}.pptx" and store.exists(key)
    assert row(layer)["status"] == "pending"
    assert owner("select kind, priority, payload from job where kind = 'make_delta'") == [("make_delta", 200, {"layer": layer})]
    warm.cache.clear()
    with as_user("jim") as c:                     # before the job: read whole
        assert oz.layer_file(c, store, master, layer) == saved
    assert run_jobs(room) == 1
    r = row(layer)
    assert r["status"] == "delta" and r["report"]["renamed"] == 4 and r["stored_bytes"] < 0.02 * len(saved)
    assert not store.exists(key) and store.exists(r["delta_key"])          # the whole file is gone once proved
    warm.cache.clear()
    with as_user("jim") as c:
        rebuilt = oz.layer_file(c, store, master, layer)
    oz.prove(saved, rebuilt)
    with as_user("jim") as c:                     # warm: the second open does not rebuild
        assert oz.layer_file(c, store, master, layer) is rebuilt
    assert run_jobs(room) == 0


@needs_db
def test_small_and_old_binary_edits_stay_whole(room):
    store, master = room["store"], room["master"]
    for f, kind, data, why in [("memo", "docx", docx([pic(60_000, 9)], body="edited"), "under"),
                               ("old", "doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + os.urandom(1_600_000), "old binary format")]:
        layer = new_layer(f)
        with as_user("jim") as c:
            key = oz.stash(c, store, master, layer, kind, data)
        run_jobs(room)
        r = row(layer)
        assert r["status"] == "whole" and why in r["report"]["reason"] and r["stored_bytes"] == len(data) and store.exists(key)
        with as_user("jim") as c:
            assert oz.layer_file(c, store, master, layer) == data


@needs_db
def test_the_job_keeps_the_whole_file_when_the_proof_fails(room, monkeypatch):
    store, master = room["store"], room["master"]
    saved = docx(room["photos"], body="edited again")
    layer = new_layer("deck", ord_=2)
    with as_user("jim") as c:
        key = oz.stash(c, store, master, layer, "pptx", saved)
    monkeypatch.setattr(oz, "apply", lambda base, delta: office(parts_of(saved)[:-1]))     # a rebuild missing a part
    run_jobs(room)
    r = row(layer)
    assert r["status"] == "whole" and r["report"]["reason"].startswith("proof failed") and store.exists(key)
    assert not store.exists(oz.delta_key(uid("deck"), layer))


@needs_db
def test_an_open_while_the_job_deletes_the_whole_file_reads_the_delta(room, monkeypatch):
    from dataroom import warm
    store, master = room["store"], room["master"]
    saved = docx(room["photos"], body="edited a third time")
    layer = new_layer("deck", ord_=3)
    with as_user("jim") as c:
        key = oz.stash(c, store, master, layer, "pptx", saved)
    warm.cache.clear()
    real, raced = warm.sealed, []

    def sealed(s, m, k):
        if k == key and not raced:              # the job finishes between reading the row and reading the file
            raced.append(run_jobs(room))
        return real(s, m, k)
    monkeypatch.setattr(warm, "sealed", sealed)
    with as_user("jim") as c:
        rebuilt = oz.layer_file(c, store, master, layer)
    assert raced == [1] and row(layer)["status"] == "delta"
    oz.prove(saved, rebuilt)


@needs_db
def test_who_may_queue_and_that_a_decided_edit_never_changes(room):
    store, master = room["store"], room["master"]
    layer = new_layer("deck", ord_=4)
    data = docx(room["photos"])
    key = oz.whole_key(uid("deck"), layer, "pptx")
    q = "select office_delta_queue(%s, 'pptx', %s, %s)"
    for who, args, why in [("rita", (layer, key, len(data)), "cannot edit"),            # read-only role
                           ("dana", (layer, key, len(data)), "not found"),              # outside the room
                           ("jim", (layer, f"files/{uid('deck')}/layers/{uuid.uuid4()}.pptx", 1), "this layer's key"),
                           ("jim", (new_layer("deck", "redaction_set", 5), key, 1), "not an Office edit")]:
        with pytest.raises(psycopg.Error, match=why):
            with as_user(who) as c:
                c.execute(q, args)
    with as_user("jim") as c:
        oz.stash(c, store, master, layer, "pptx", data)
    with pytest.raises(psycopg.Error, match="permission denied"):                     # only through the function
        with as_user("jim") as c:
            c.execute("update office_delta set status = 'whole' where layer_id = %s", (layer,))
    assert row(layer)["status"] == "pending"
    with as_user("dana") as c:                                                         # outside people read nothing
        assert c.execute("select count(*) from office_delta").fetchone()[0] == 0
    run_jobs(room)
    assert row(layer)["status"] == "delta"
    for sql in ["update office_delta set status = 'whole', delta_key = null where layer_id = %s",
                "update office_delta set whole_key = 'elsewhere' where layer_id = %s",
                "update office_delta set report = '{}' where layer_id = %s"]:
        with pytest.raises(psycopg.Error, match="never rewritten|decided once"):
            owner(sql, (layer,))                                                       # not even the schema owner


@needs_db
def test_make_delta_is_a_registered_kind_with_its_own_pool(room):
    from dataroom import jobs, worker
    assert "ozdelta_jobs" in worker.load_kinds()
    k = worker.registered_kinds()["make_delta"]
    assert (k.pool, k.lease) == ("deltas", "10 minutes")
    assert jobs.all_pools()["deltas"].kinds == ("make_delta",) and jobs.all_pools()["deltas"].workers == 0
