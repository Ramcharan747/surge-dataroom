"""Rewriting blocks for the box editor (package S): pdfwrite.py.

Every check here is measured by the test itself, not read from the engine's own report: pages rendered
before and after at 2x and compared pixel by pixel outside the edited boxes, text read back with PDFium
inside the new box, fonts looked up in the written file. No database.
"""
from __future__ import annotations

import io
import re
import time
import unicodedata

import numpy as np
import pikepdf
import pypdfium2 as pdfium
import pytest

from dataroom import pdfblocks, pdffonts, pdfwrite

import boxedit_corpus as bc

SCALE = 2.0
TIMES: dict[str, list[float]] = {}


@pytest.fixture(scope="module")
def lib():
    lib = pdffonts.Library.build(pdffonts.font_dirs())
    if not lib.fonts or not lib.pick("Liberation Sans", False, False, strict=True):
        pytest.skip("no Liberation fonts on this machine")
    pdffonts.set_library(lib)
    yield lib
    pdffonts.set_library(None)


DOCS = {**bc.corpus(), **bc.hostile()}


def mapof(pdf: bytes, lib) -> dict[int, dict]:
    return {m["page"]: m for m in pdfblocks.document_map(pdf, None, lib)}


def render(pdf: bytes, page: int = 1) -> np.ndarray:
    doc = pdfium.PdfDocument(pdf)
    img = doc[page - 1].render(scale=SCALE).to_numpy()[..., 2::-1].astype(np.int16)      # PDFium gives BGR(A)
    doc.close()
    return img


def changed_outside(before: np.ndarray, after: np.ndarray, boxes, height: float, grow: float = 2.0) -> int:
    diff = np.abs(before - after).max(axis=2) > 0
    keep = np.ones(diff.shape, bool)
    for l, b, r, t in boxes:
        x0, x1 = int((l - grow) * SCALE) - 1, int((r + grow) * SCALE) + 2
        y0, y1 = int((height - t - grow) * SCALE) - 1, int((height - b + grow) * SCALE) + 2
        keep[max(0, y0):y1, max(0, x0):x1] = False
    return int((diff & keep).sum())


def text_in(pdf: bytes, box, page: int = 1) -> str:
    doc = pdfium.PdfDocument(pdf)
    tp = doc[page - 1].get_textpage()
    l, b, r, t = box
    s = tp.get_text_bounded(left=l - 1, bottom=b - 1, right=r + 1, top=t + 1)
    doc.close()
    return s


def loose(s: str) -> str:
    return re.sub(r"[\s­￾\x02-]+", "", unicodedata.normalize("NFKC", s).lower())


def our_fonts(pdf: bytes, page: int = 1) -> list[tuple[str, bool]]:
    """(BaseFont, has FontFile2) of the Type0 fonts the editor wrote on a page."""
    out = []
    with pikepdf.open(io.BytesIO(pdf)) as p:
        fonts = p.pages[page - 1].obj.Resources.get("/Font") or {}
        for name, fd in fonts.items():
            if name.startswith("/BxF"):
                assert fd.Subtype == "/Type0" and fd.Encoding == "/Identity-H" and "/ToUnicode" in fd
                d = fd.DescendantFonts[0].FontDescriptor
                out.append((str(fd.BaseFont), "/FontFile2" in d))
    return out


def edit_text(text: str) -> str:
    words = text.split()
    return " ".join(words[:len(words) // 2] + ["Quartz", "48.9%"] + words[len(words) // 2:])


def check_edit(pdf: bytes, maps: dict, ops: list, lib, old_boxes=()) -> pdfwrite.Result:
    t = time.perf_counter()
    res = pdfwrite.apply(pdf, ops, maps=maps, lib=lib)
    TIMES.setdefault("apply", []).append(time.perf_counter() - t)
    h = maps[1]["size"][1]
    before, after = render(pdf), render(res.pdf)
    boxes = list(old_boxes) + [e["box"] for e in res.report]
    assert all(len(e["box"]) == 4 for e in res.report)
    if any(e.get("redaction") == "picture" for e in res.report):
        # H4: the cover's area was redacted, and redact_pdf could only redraw this page as a picture (fonts it cannot
        # read): anti-aliasing differs from the original by a few pixels, nothing more
        assert changed_outside(before, after, boxes, h) < 0.005 * before.shape[0] * before.shape[1]
    else:
        assert changed_outside(before, after, boxes, h) == 0
    for e in res.report:
        assert e["check"]["outside_px"] == 0 and e["check"]["text_ok"] and e["check"]["fonts_embedded"]
    fonts = our_fonts(res.pdf)
    assert fonts and all(has for _, has in fonts)
    assert all(re.fullmatch(r"/[A-Z]{6}\+\S+", b) for b, _ in fonts)
    return res


# ------------------------------------------------------------------------------------------- every block
@pytest.mark.parametrize("name", list(DOCS))
def test_every_block_edits_with_nothing_else_changed(lib, name):
    """Per block: pixels outside the box identical, the text inside as typed, fonts embedded."""
    pdf = DOCS[name]
    maps = mapof(pdf, lib)
    blocks = maps[1]["blocks"]
    assert blocks
    for b in blocks:
        new = edit_text(b["text"])
        res = check_edit(pdf, maps, [{"op": "set", "block": b["id"], "text": new}], lib, [b["box"]])
        (e,) = res.report
        assert e["action"] == "set" and e["mode"] == b["mode"] or e["mode"] == "cover"
        got = text_in(res.pdf, e["box"])
        assert loose(new) in loose(got), (b["id"], got)
        if e["mode"] == "inplace":                             # the old words are gone from the file
            whole = loose(text_in(res.pdf, [0, 0, 10000, 10000]))
            assert whole.count(loose(b["text"])) == 0 or loose(b["text"]) in loose(new)
            assert e["check"]["removed_ok"]


def test_hostile_fonts_fall_back_to_cover(lib):
    for name in ("type3", "no_widths"):
        pdf = DOCS[name]
        maps = mapof(pdf, lib)
        b = maps[1]["blocks"][0]
        res = check_edit(pdf, maps, [{"op": "set", "block": b["id"], "text": "Replaced line"}], lib, [b["box"]])
        (e,) = res.report
        assert e["mode"] == "cover" and e["redacted"] is True and e["why"] and e["check"]["removed_ok"]
        assert e["notice"]                                     # the class font is shown as a guess
        assert "replacedline" in loose(text_in(res.pdf, e["box"]))


def test_unchanged_paragraphs_keep_their_line_breaks(lib):
    """Set the same text back: the same lines come out (M4's feasible width, the soft hyphen kept)."""
    for name in ("memo_helvetica", "report_carlito", "hyphenated", "columns_table"):
        pdf = DOCS[name]
        maps = mapof(pdf, lib)
        for b in maps[1]["blocks"]:
            if b["kind"] != "paragraph":
                continue
            res = pdfwrite.apply(pdf, [{"op": "set", "block": b["id"], "text": b["text"]}], maps=maps, lib=lib)
            lay = res.layouts[b["id"]]
            want = [ln["text"].replace("­", "-").strip() for ln in b["lines"]]
            got = [ln.text.strip() for ln in lay.lines]
            assert got == want, (name, b["id"])
            for ln, orig in zip(lay.lines, b["lines"]):
                assert ln.y == pytest.approx(orig["baseline"], abs=0.6)


def test_reflow_inside_the_box(lib):
    pdf = DOCS["memo_helvetica"]
    maps = mapof(pdf, lib)
    b = maps[1]["blocks"][2]                                   # two-line left paragraph
    longer = b["text"] + " " + b["text"]
    res = check_edit(pdf, maps, [{"op": "set", "block": b["id"], "text": longer}], lib, [b["box"]])
    (e,) = res.report
    l, _, r, t = b["box"]
    assert e["lines"] > len(b["lines"])
    assert e["box"][0] >= l - 0.5
    assert e["overflow"] is True                               # more lines than the box had: it grows down
    lay = res.layouts[b["id"]]
    assert lay.lines[0].y == pytest.approx(b["lines"][0]["baseline"], abs=0.6)      # from the same first baseline
    assert all(ln.width <= 1.02 * (r - l) + 1 for ln in lay.lines)                  # inside the box's width
    assert [round(ln.y - lay.lines[k + 1].y, 2) for k, ln in enumerate(lay.lines[:-1])] == \
        [pytest.approx(b["pitch"], abs=0.05)] * (len(lay.lines) - 1)               # at the paragraph's pitch


def test_resize_and_move(lib):
    pdf = DOCS["report_carlito"]
    maps = mapof(pdf, lib)
    b = maps[1]["blocks"][1]                                   # justified paragraph, 6 lines
    l, bt, r, t = b["box"]
    narrow = [l, bt - 80, l + (r - l) * 0.6, t]
    res = check_edit(pdf, maps, [{"op": "set", "block": b["id"], "box": narrow}], lib, [b["box"]])
    (e,) = res.report
    assert e["lines"] > len(b["lines"])
    lay = res.layouts[b["id"]]
    assert max(ln.x + ln.width for ln in lay.lines) <= narrow[2] + 0.6
    assert loose(b["text"]) in loose(text_in(res.pdf, e["box"]))

    moved = [l, bt - 100, r, t - 100]
    res = check_edit(pdf, maps, [{"op": "set", "block": b["id"], "box": moved}], lib, [b["box"]])
    (e,) = res.report
    lay = res.layouts[b["id"]]
    assert [round(ln.y, 2) for ln in lay.lines] == [pytest.approx(x["baseline"] - 100, abs=0.15) for x in b["lines"]]
    assert loose(b["text"]) in loose(text_in(res.pdf, e["box"]))


def test_delete_insert_and_restyle(lib):
    pdf = DOCS["memo_helvetica"]
    maps = mapof(pdf, lib)
    head, body, short, last = maps[1]["blocks"]
    serif = lib.pick("Liberation Serif", False, False, strict=True)
    ops = [{"op": "delete", "block": last["id"]},
           {"op": "insert", "page": 1, "id": "new:a1", "box": [72, 300, 400, 330],
            "runs": [{"text": "Inserted note in ", "font": serif.id, "size": 12},
                     {"text": "red", "font": serif.id, "size": 12, "color": [200, 0, 0]}]},
           {"op": "set", "block": head["id"], "runs": [{"text": "Project Cedar", "font": serif.id, "size": 22}]}]
    res = check_edit(pdf, maps, ops, lib, [last["box"], head["box"]])
    by = {e["block"]: e for e in res.report}
    assert by[last["id"]]["action"] == "delete"
    assert "preparedfordiscussion" not in loose(text_in(res.pdf, [0, 0, 1000, 1000]))
    assert "insertednoteinred" in loose(text_in(res.pdf, by["new:a1"]["box"]))
    assert by[head["id"]]["fonts"] == [serif.id]
    lay = res.layouts[head["id"]]
    assert lay.lines[0].segs[0].size == 22
    # the red run is red on the page
    img = render(res.pdf)
    l, b, r, t = by["new:a1"]["box"]
    crop = img[int((792 - t) * SCALE):int((792 - b) * SCALE), int(l * SCALE):int(r * SCALE)]
    assert ((crop[..., 0] > 150) & (crop[..., 1] < 80) & (crop[..., 2] < 80)).any()


def test_bold_run_kept_when_text_edited_around_it(lib):
    pdf = DOCS["report_carlito"]
    maps = mapof(pdf, lib)
    b = maps[1]["blocks"][4]
    refs = {f["ref"]: f["match"]["font"] for f in maps[1]["fonts"]}
    runs = [{"text": r["text"], "font": refs[r["font"]], "size": r["size"], "color": r["color"]} for r in b["runs"]]
    runs[2]["text"] = " and the price is fixed at closing."
    res = check_edit(pdf, maps, [{"op": "set", "block": b["id"], "runs": runs}], lib, [b["box"]])
    assert sorted(set(res.report[0]["fonts"])) == sorted({refs[r["font"]] for r in b["runs"]})
    assert "ospreypartnersandthepriceisfixedatclosing" in loose(text_in(res.pdf, res.report[0]["box"]))


def test_undo_and_last_op_wins(lib):
    pdf = DOCS["memo_helvetica"]
    maps = mapof(pdf, lib)
    b = maps[1]["blocks"][0]
    ops = [{"op": "set", "block": b["id"], "text": "First try"}, {"op": "set", "block": b["id"], "text": "Second try"}]
    res = pdfwrite.apply(pdf, ops, maps=maps, lib=lib)
    assert "secondtry" in loose(text_in(res.pdf, res.report[0]["box"]))
    res = pdfwrite.apply(pdf, ops[:-1], maps=maps, lib=lib)
    assert "firsttry" in loose(text_in(res.pdf, res.report[0]["box"]))


def test_deterministic_and_original_untouched(lib):
    pdf = DOCS["report_carlito"]
    keep = bytes(pdf)
    maps = mapof(pdf, lib)
    ops = [{"op": "set", "block": maps[1]["blocks"][2]["id"], "text": "Short right text"}]
    a = pdfwrite.apply(pdf, ops, maps=maps, lib=lib).pdf
    b = pdfwrite.apply(pdf, ops, maps=maps, lib=lib).pdf
    assert a == b and pdf == keep


def test_preview_is_one_page(lib):
    pdf = pikepdf.Pdf.new()
    for k in range(3):
        h = bc.Helv(pdf)
        bc.page(pdf, f"BT /F1 14 Tf 72 700 Td (Page {k + 1} heading) Tj ET\n", {"F1": h.obj})
    data = bc.save(pdf)
    maps = mapof(data, lib) | {m["page"]: m for m in pdfblocks.document_map(data, [2, 3], lib)}
    b = maps[2]["blocks"][0]
    res = pdfwrite.apply(data, [{"op": "set", "block": b["id"], "text": "Edited heading"}], maps=maps, lib=lib,
                         only_page=2, subset=False)
    assert len(pdfium.PdfDocument(res.pdf)) == 1
    assert "editedheading" in loose(text_in(res.pdf, res.report[0]["box"]))
    full = pdfwrite.apply(data, [{"op": "set", "block": b["id"], "text": "Edited heading"}], maps=maps, lib=lib)
    assert len(pdfium.PdfDocument(full.pdf)) == 3
    assert "page1heading" in loose(text_in(full.pdf, [0, 0, 612, 792], 1))
    assert "editedheading" in loose(text_in(full.pdf, [0, 0, 612, 792], 2))


def test_letters_missing_from_the_font_use_a_fallback(lib):
    pdf = DOCS["memo_helvetica"]
    maps = mapof(pdf, lib)
    b = maps[1]["blocks"][3]
    if not lib.pick("DejaVu Sans", False, False):
        pytest.skip("no DejaVu Sans")
    res = check_edit(pdf, maps, [{"op": "set", "block": b["id"], "text": "Ελληνικά and Кириллица \u2713 ok"}], lib, [b["box"]])
    assert "ελληνικάandкириллица\u2713ok" in loose(text_in(res.pdf, res.report[0]["box"]))
    fams = {lib.get(f).family for f in res.report[0]["fonts"]}
    assert "DejaVu Sans" in fams and "Liberation Sans" in fams          # the tick mark from the fallback only


@pytest.mark.parametrize("ops,code", [
    ("nope", "bad_op"),
    ([{"op": "paint"}], "bad_op"),
    ([{"op": "set"}], "bad_op"),
    ([{"op": "set", "block": "1:0:abcdef", "text": "x", "runs": []}], "bad_op"),
    ([{"op": "set", "block": "1:0:abcdef", "box": [5, 5, 1, 1]}], "bad_op"),
    ([{"op": "set", "block": "1:0:abcdef", "extra": 1}], "bad_op"),
    ([{"op": "insert", "page": 1, "id": "x", "box": [0, 0, 1, 1], "runs": []}], "bad_op"),
    ([{"op": "insert", "page": 1, "id": "new:a", "box": [0, 0, 10, 10], "text": "no font"}], "bad_op"),
    ([{"op": "set", "block": "1:0:abcdef", "runs": [{"text": "a", "font": "f", "size": 0}]}], "bad_op"),
    ([{"op": "set", "block": "1:0:abcdef", "runs": [{"text": "a", "font": "f", "size": 9, "color": [0, 0, 300]}]}], "bad_op"),
    ([{"op": "set", "block": "1:9:abcdef", "text": "x"}], "unknown_block"),
    ([{"op": "set", "block": "7:0:abcdef", "text": "x"}], "unknown_block"),
    ([{"op": "delete", "block": "new:zz"}], "unknown_block"),
])
def test_refusals(lib, ops, code):
    pdf = DOCS["memo_helvetica"]
    with pytest.raises(pdfwrite.Refused) as e:
        pdfwrite.apply(pdf, ops, maps=mapof(pdf, lib), lib=lib)
    assert e.value.code == code


def test_unknown_library_font_is_refused(lib):
    pdf = DOCS["memo_helvetica"]
    maps = mapof(pdf, lib)
    b = maps[1]["blocks"][0]
    with pytest.raises(pdfwrite.Refused):
        pdfwrite.apply(pdf, [{"op": "set", "block": b["id"], "runs": [{"text": "x", "font": "lib:Nope:x.ttf", "size": 9}]}],
                       maps=maps, lib=lib)


def test_timings(lib, capsys):
    """Measured: block map per page, one edit applied (preview, no subsetting) and as saved (subset, checked)."""
    per_page, prev, save = [], [], []
    for name, pdf in DOCS.items():
        t = time.perf_counter()
        maps = mapof(pdf, lib)
        per_page.append((time.perf_counter() - t) / len(maps))
        b = maps[1]["blocks"][0]
        ops = [{"op": "set", "block": b["id"], "text": edit_text(b["text"])}]
        t = time.perf_counter()
        r = pdfwrite.apply(pdf, ops, maps=maps, lib=lib, only_page=1, subset=False)
        pdfwrite.png(r.pdf, 1, 2.0)
        prev.append(time.perf_counter() - t)
        t = time.perf_counter()
        pdfwrite.apply(pdf, ops, maps=maps, lib=lib)
        save.append(time.perf_counter() - t)
    with capsys.disabled():
        ms = lambda xs: f"median {1000 * float(np.median(xs)):.1f} ms, max {1000 * max(xs):.1f} ms"
        print(f"\n[boxedit timings, {len(DOCS)} documents] block map per page: {ms(per_page)}; "
              f"preview of one edit (with PNG): {ms(prev)}; apply as saved: {ms(save)}")
    assert max(per_page) < 2 and max(prev) < 5 and max(save) < 10
