"""What is prepared ahead (warm.py), pages carried without drawing them (copies.same_pages), and the
sandbox children started ahead (convert._Spares). No database: test_warm_api.py has the routes."""
import os
import time
from pathlib import Path

import numpy as np
import pikepdf
import pytest

from dataroom import convert, copies, pipeline, redact, warm
from dataroom.crypto import Master, encrypt_bytes
from dataroom.storage import LocalStore
from test_pipeline import make_pdf


# ------------------------------------------------------------------ the cache
def test_made_once_kept_until_it_expires(tmp_path):
    c, made = warm.Cache(1 << 20, ttl=0.3), []
    make = lambda: (made.append(1), b"plain bytes")[1]     # noqa: E731
    assert c.get(("plain", "k", "w"), make) == b"plain bytes"
    assert c.get(("plain", "k", "w"), make) == b"plain bytes" and len(made) == 1
    assert c.peek(("plain", "other", "w")) is None              # peeking never makes
    time.sleep(0.45)
    assert c.peek(("plain", "k", "w")) is None                  # expired
    assert c.get(("plain", "k", "w"), make) == b"plain bytes" and len(made) == 2


def test_held_under_its_byte_cap():
    c = warm.Cache(100, ttl=60)
    for i in range(5):
        c.put(("x", i), bytes(40))
    assert c.size <= 100 and c.peek(("x", 4)) is not None and c.peek(("x", 0)) is None
    c.put(("big",), bytes(500))                                 # larger than the whole cap: not kept at all
    assert c.peek(("big",)) is None and c.size <= 100


def test_two_processes_share_through_memory(tmp_path):
    """Two caches on one shared folder stand for the two API processes: what one decrypted, the other reads."""
    a = warm.Cache(1 << 20, ttl=5, shared_root=str(tmp_path / "shm"), shared_cap=1 << 20)
    b = warm.Cache(1 << 20, ttl=5, shared_root=str(tmp_path / "shm"), shared_cap=1 << 20)
    assert a.get(("plain", "k", "w"), lambda: b"from a") == b"from a"
    assert b.get(("plain", "k", "w"), lambda: b"would be made again") == b"from a"


def test_a_rewritten_storage_key_is_never_answered_from_its_old_bytes(tmp_path):
    """An editor's working copy is written again under the same key. Entries are keyed by the wrapped key
    too, which is new random bytes on every write, so the second read gets the second bytes."""
    store, master = LocalStore(tmp_path / "s"), Master(os.urandom(32))
    key = "drafts/f/current.docx"
    w1, blob = encrypt_bytes(b"first", master, key)
    store.put(key, blob)
    assert warm.plain(store, master, key, w1, key) == b"first"
    w2, blob = encrypt_bytes(b"second", master, key)
    store.put(key, blob)
    assert warm.plain(store, master, key, w2, key) == b"second"


def test_background_runs_one_warm_up_per_key(tmp_path):
    seen = []
    assert warm.background(("t", 1), lambda: (time.sleep(0.2), seen.append(1)))
    assert not warm.background(("t", 1), lambda: seen.append(2))     # the same warm-up is already running
    time.sleep(0.5)
    assert seen == [1]
    assert warm.background(("t", 1), lambda: seen.append(3))
    time.sleep(0.2)
    assert seen == [1, 3]


# ------------------------------------------------------------------ text layouts, from memory
def test_layouts_of_many_pages_match_one_at_a_time(tmp_path):
    pdf = make_pdf(tmp_path / "a.pdf", pages=3)
    data = pdf.read_bytes()
    many = dict(redact.text_layouts(data, range(1, 6), skip=lambda n: n == 2))
    assert sorted(many) == [1, 3]                                # page 2 skipped, pages 4 and 5 do not exist
    for n in (1, 3):
        assert many[n] == redact.text_layout(pdf, n) == redact.text_layout(data, n)
    assert [vars(b) for b in redact.find(data, "line 3 of")] == [vars(b) for b in redact.find(pdf, "line 3 of")]


# ------------------------------------------------------------------ carrying a copy without drawing untouched pages
def redacted_and_cleaned(tmp_path, pages=3, page=2):
    old = tmp_path / "old.pdf"
    pipeline.clean_pdf(make_pdf(tmp_path / "upload.pdf", pages=pages), old)       # every version is a cleaned PDF
    raw = tmp_path / "raw.pdf"
    redact.apply(old, [redact.Box(page, 0.2, 0.3, 0.4, 0.08)], raw)
    new = tmp_path / "new.pdf"
    pipeline.clean_pdf(raw, new)                                                  # as the sandbox check leaves it
    return old, new


def test_untouched_pages_of_a_redaction_are_found_without_drawing_them(tmp_path):
    old, new = redacted_and_cleaned(tmp_path)
    assert copies.same_pages(old, new) == {1, 3}
    a, b = list(pipeline.render_pdf(old, copies.WIDTH)), list(pipeline.render_pdf(new, copies.WIDTH))
    for n in (1, 3):                                             # and they really do draw the same
        assert np.array_equal(a[n - 1], b[n - 1])


def test_any_change_to_what_a_page_is_drawn_from_is_seen(tmp_path):
    old = make_pdf(tmp_path / "old.pdf", pages=3)
    with pikepdf.open(old) as p:                                 # one word on page 3, the font of page 1
        p.pages[2].Contents = p.make_stream(p.pages[2].Contents.read_bytes().replace(b"line 5", b"line X"))
        p.pages[0].Resources.Font.F1 = p.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1,
                                                                          BaseFont=pikepdf.Name.Courier))
        p.save(tmp_path / "edited.pdf")
    assert copies.same_pages(old, tmp_path / "edited.pdf") == {2}
    with pikepdf.open(old) as p:                                 # a rotation, and a crop box inherited from the page tree
        p.pages[1].obj.Rotate = 90
        p.Root.Pages.CropBox = pikepdf.Array([0, 0, 600, 780])
        p.save(tmp_path / "turned.pdf")
    assert copies.same_pages(old, tmp_path / "turned.pdf") == set()
    with pikepdf.open(old) as p:                                 # optional content settings change every page's drawing
        p.Root.OCProperties = pikepdf.Dictionary(OCGs=pikepdf.Array([]), D=pikepdf.Dictionary(BaseState=pikepdf.Name.OFF))
        p.save(tmp_path / "layers.pdf")
    assert copies.same_pages(old, tmp_path / "layers.pdf") == set()
    (tmp_path / "junk.pdf").write_bytes(b"not a pdf")
    assert copies.same_pages(old, tmp_path / "junk.pdf") == set()   # unreadable: every page is drawn, as before


def test_carry_draws_only_the_redacted_page_and_matches_a_full_carry(tmp_path, monkeypatch):
    pytest.importorskip("trustmark")
    old, new = redacted_and_cleaned(tmp_path)
    key = b"m" * 32
    store, master = LocalStore(tmp_path / "store"), Master(os.urandom(32))
    copies.build_copy(old, "fast", "ABCD2345", key, master, store)
    copies.build_copy(old, "slow", "ABCD2345", key, master, store)
    drawn, real = [], copies.render_one
    monkeypatch.setattr(copies, "render_one", lambda doc, i, w: (drawn.append(i + 1), real(doc, i, w))[1])
    assert copies.carry_copy(old, new, "fast", "ABCD2345", key, master, store) == 3
    assert sorted(set(drawn)) == [2]                             # pages 1 and 3 were not drawn at all
    monkeypatch.setattr(copies, "same_pages", lambda a, b: set())   # as before: every page drawn and compared
    assert copies.carry_copy(old, new, "slow", "ABCD2345", key, master, store) == 3
    for n in (1, 2, 3):
        assert np.array_equal(copies.load_base(store, master, "fast", n), copies.load_base(store, master, "slow", n))


# ------------------------------------------------------------------ sandbox children started ahead
def test_a_spare_child_checks_a_pdf_exactly_like_a_fresh_one(tmp_path, monkeypatch):
    pdf = make_pdf(tmp_path / "in.pdf", pages=2, active=True)
    spares = convert._Spares(1)
    monkeypatch.setattr(convert, "_spares", spares)
    spares.fill()
    first = spares.ready[0]
    a = tmp_path / "a"
    a.mkdir()
    res = convert.sandbox_child(["check", str(pdf), "in.pdf", str(a), "0"], a)
    assert first.poll() is not None                              # the spare did the job, then exited
    assert len(spares.ready) == 1 and spares.ready[0] is not first   # and the next one is already waiting
    monkeypatch.setattr(spares, "n", 0)                          # VDR_SANDBOX_SPARES=0: started at the moment of the job
    b = tmp_path / "b"
    b.mkdir()
    again = convert.sandbox_child(["check", str(pdf), "in.pdf", str(b), "0"], b)
    untimed = lambda r: {**r, "engines": [{k: v for k, v in e.items() if k != "ms"} for e in r.get("engines", [])]}
    assert untimed(res) == untimed(again) and res["kind"] == "pdf" and res["removed"]   # engine rows carry their own ms
    assert (a / "clean.pdf").read_bytes() != b"" and copies.page_prints(a / "clean.pdf") == copies.page_prints(b / "clean.pdf")
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"%PDF-1.4 nothing else")
    monkeypatch.setattr(spares, "n", 1)
    c = tmp_path / "c"
    c.mkdir()
    with pytest.raises(convert.ConvertError):
        convert.sandbox_child(["check", str(bad), "bad.pdf", str(c), "0"], c)
    spares.close()


def test_a_spare_takes_only_a_list_of_words_as_its_job(tmp_path):
    import subprocess
    import sys
    root = Path(convert.__file__).resolve().parents[1]
    for line in ('{"not": "a list"}', '["wait"]', "[1, 2]", ""):
        r = subprocess.run([sys.executable, "-m", "dataroom.sandbox", "wait"], input=line + "\n", text=True, cwd=root,
                           capture_output=True, timeout=60)
        assert r.returncode in (0, 2) and not list(tmp_path.iterdir())
