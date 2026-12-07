"""Spreadsheets drawn as sheets: the drawing, the weave in it, and reading a leak (dataroom/sheet.py).

The rule that matters most is at the top: a leak never names the wrong person. Every damaged
piece is scored against 40 people who "opened the file" and 300 strangers; nobody but the true
reader may reach the naming line, and nobody at all for an unmarked or a different sheet.
"""
import io
import json

import cv2
import numpy as np
import pytest
from PIL import Image

from dataroom import mark, ocr, sheet
from sheet_model import model_layout

KEY = bytes(range(32))
LABEL = "jane.okafor@northgate.example  ·  7KQ2-M9XA  ·  13 Nov 2026 10:42 UTC"


def code_no(i: int) -> str:
    """A view code in mark.py's alphabet, the same every run."""
    v = (i * 2654435761 + 97) % (32 ** 8)
    return "".join(mark.B32[(v >> (5 * k)) & 31] for k in range(8))


CODES = [code_no(i) for i in range(340)]          # 0 and 1 are the two readers, 2..39 also opened the file, the rest are strangers


def jpeg(a, q):
    buf = io.BytesIO()
    Image.fromarray(a).save(buf, "JPEG", quality=q, subsampling=2)
    return np.asarray(Image.open(buf).convert("RGB"))


def shrink_back(a, f=0.7):
    h, w = a.shape[:2]
    return cv2.resize(cv2.resize(a, (round(w * f), round(h * f)), interpolation=cv2.INTER_AREA), (w, h), interpolation=cv2.INTER_CUBIC)


def served(g, pad, code, x0, y0, w, h, ratio=1):
    """A piece of the sheet exactly as the tile route sends it to one reader: the tiles it touches, joined, cut."""
    tx0, ty0, tx1, ty1 = x0 // sheet.TILE, y0 // sheet.TILE, (x0 + w - 1) // sheet.TILE, (y0 + h - 1) // sheet.TILE
    ch = sheet.Choices(KEY, code, 1, g.ncols)
    rows = [np.hstack([sheet.tile(g, tx, ty, pad, ch, code, KEY, LABEL, ratio) for tx in range(tx0, tx1 + 1)]) for ty in range(ty0, ty1 + 1)]
    big = np.vstack(rows)
    return big[y0 - ty0 * sheet.TILE:y0 - ty0 * sheet.TILE + h, x0 - tx0 * sheet.TILE:x0 - tx0 * sheet.TILE + w]


@pytest.fixture(scope="module")
def world():
    lay = sheet.load(json.dumps(model_layout()).encode())
    g = sheet.Geom(lay["sheets"][0], 1.0)
    pad = sheet.Pad(KEY, "file/1", 1, 100, g.ncols)
    return lay, g, pad, [sheet.Choices(KEY, c, 1, g.ncols) for c in CODES]


def test_a_leak_names_the_reader_and_never_anyone_else(world):
    lay, g, pad, people = world
    rng = np.random.default_rng(11)
    attacks = {"png": lambda a: a, "jpeg 90": lambda a: jpeg(a, 90), "jpeg 75": lambda a: jpeg(a, 75), "70% and back": shrink_back,
               "70%, jpeg 75, back": lambda a: shrink_back(jpeg(cv2.resize(a, None, fx=0.7, fy=0.7, interpolation=cv2.INTER_AREA), 75), 1 / 0.7)[:a.shape[0], :a.shape[1]]}
    right = {k: 0 for k in attacks}
    n, highest_other = 12, 0.0
    for k in range(n):
        who = k % 2
        x, y = int(rng.integers(250, g.W - 400)), int(rng.integers(0, g.H - 300))
        piece = served(g, pad, CODES[who], x, y, 400, 300)
        for name, fn in attacks.items():
            leak = fn(piece)
            if leak.shape != piece.shape:
                leak = cv2.resize(leak, (400, 300), interpolation=cv2.INTER_CUBIC)
            ev = sheet.measure(leak, g, pad, (x, y))
            z = sheet.score(ev, people)
            best = int(np.argmax(z[:40]))
            assert not (z[best] >= sheet.Z_NAME and best != who), f"{name}: the wrong person was named"
            highest_other = max(highest_other, float(np.delete(z, who).max()))
            right[name] += best == who and z[who] >= sheet.Z_NAME
    assert highest_other < 5.5                               # 4,080 strangers' scores; the naming line is 7
    assert right["png"] >= n - 1 and right["jpeg 90"] >= n - 2 and right["jpeg 75"] >= n - 2, right
    assert right["70% and back"] >= n - 4, right


def test_a_whole_screen_is_named_even_after_shrinking_and_jpeg(world):
    lay, g, pad, people = world
    piece = served(g, pad, CODES[1], 0, 1100, 1280, 800)
    for leak in (jpeg(piece, 75), shrink_back(piece)):
        z = sheet.score(sheet.measure(leak, g, pad, (0, 1100)), people)
        assert int(np.argmax(z)) == 1 and z[1] > 15 and np.delete(z, 1).max() < 5.5


def test_a_retina_tile_carries_the_same_person(world):
    lay, _, _, _ = world
    g2 = sheet.Geom(lay["sheets"][0], 2.0)
    pad2 = sheet.Pad(KEY, "file/1", 1, 200, g2.ncols)
    people = [sheet.Choices(KEY, c, 1, g2.ncols) for c in CODES[:60]]
    piece = served(g2, pad2, CODES[0], 600, 900, 800, 600, ratio=2)          # 400 x 300 on the screen
    for leak in (piece, jpeg(piece, 75)):
        z = sheet.score(sheet.measure(leak, g2, pad2, (600, 900)), people)
        assert int(np.argmax(z)) == 0 and z[0] >= sheet.Z_NAME and z[1:].max() < 5.5


def test_an_unmarked_sheet_and_another_sheet_name_nobody(world):
    lay, g, pad, people = world
    rng = np.random.default_rng(5)
    other = sheet.Geom(sheet.load(json.dumps(model_layout(seed=99)).encode())["sheets"][0], 1.0)
    for k in range(8):
        x, y = int(rng.integers(250, g.W - 400)), int(rng.integers(0, g.H - 300))
        plain = sheet.to_u8(sheet.neutral(g, (x, y, x + 400, y + 300), pad))
        different = served(other, sheet.Pad(KEY, "other/1", 1, 100, other.ncols), CODES[0], x, y, 400, 300)
        for leak in (plain, jpeg(plain, 75), different, jpeg(different, 75)):
            assert sheet.score(sheet.measure(leak, g, pad, (x, y)), people).max() < sheet.Z_NAME


def test_placing_by_search_finds_the_piece_and_a_wrong_place_names_nobody(world):
    lay, g, pad, people = world
    piece = jpeg(served(g, pad, CODES[0], 420, 2300, 400, 300), 75)
    at = sheet.place_by_search(piece, g, pad)
    assert at is not None and abs(at[0] - 420) <= 1 and abs(at[1] - 2300) <= 1
    code, z, _ = sheet.name(sheet.measure(piece, g, pad, at[:2]), KEY, CODES[:40], 1, g.ncols)
    assert code == CODES[0] and z >= sheet.Z_NAME
    wrong = sheet.name(sheet.measure(piece, g, pad, (420, 2300 + 20 * 9)), KEY, CODES[:40], 1, g.ncols)     # nine rows down: look-alike rows
    assert wrong[0] is None


def test_one_copy_cannot_be_read_with_a_ruler_or_a_colour_picker(world):
    """Rule 3. A reader holding one copy measures where each number's ink ends (ruler) and how dark
    the edge of its last character is (colour picker), and splits each column's cells into two
    groups. Against the true choices that split must do no better than against coin flips."""
    lay, g, pad, _ = world
    ch = sheet.Choices(KEY, CODES[0], 1, g.ncols)
    img = sheet.to_u8(sheet.draw(g, (0, 0, g.W, g.H), pad, ch)).astype(int)
    ruler, picker = {}, {}
    for r, cells in g.by_row.items():
        for c, sti, t in cells:
            st = g.styles[sti]
            if c < 2 or not t:
                continue
            x0, y0, x1, y1 = g.rect(r, c)
            box = img[y0:y1 - 1, x0:x1 - 1]
            dark = np.abs(box - np.array(sheet._rgb(st["fill"]))).sum(-1)
            hard, soft = np.flatnonzero((dark > 150).any(0)), np.flatnonzero((dark > 12).any(0))
            if not len(hard):
                continue
            bit = float(ch.row(r)[0][c])
            ruler.setdefault((c, sti), []).append((hard[-1], bit))
            picker.setdefault((c, sti, t[-1]), []).append((dark[:, max(0, soft[-1] - 1):soft[-1] + 1].sum(), bit))

    def readable(groups, rng=None):
        hit = n = 0
        for v in groups.values():
            if len(v) < 8:
                continue
            val, bit = np.array(v).T
            if rng is not None:
                bit = rng.integers(0, 2, len(bit))
            guess = val > np.median(val)
            acc = (guess == (bit > 0.5)).mean()
            hit += max(acc, 1 - acc) * len(bit)
            n += len(bit)
        return hit / n, n

    rng = np.random.default_rng(0)
    for groups in (ruler, picker):
        got, n = readable(groups)
        chance = float(np.mean([readable(groups, rng)[0] for _ in range(20)]))
        assert n > 1500 and abs(got - chance) < 0.03, (got, chance, n)
    blank = {tuple(img[int(g.Y[r]) + 6, int(g.X[c]) + 6]) for r in range(2, g.nrows, 37) for c in range(2, g.ncols)
             if not any(cc == c for cc, _, _ in g.by_row.get(r, ()))}
    assert blank <= {(255, 255, 255)}                       # no tint: a colour picker on the background finds one colour


def test_nothing_but_position_differs_between_two_readers(world):
    lay, g, pad, _ = world
    reg = (0, 0, 1200, 700)
    a = sheet.to_u8(sheet.draw(g, reg, pad, sheet.Choices(KEY, CODES[0], 1, g.ncols)))
    b = sheet.to_u8(sheet.draw(g, reg, pad, sheet.Choices(KEY, CODES[1], 1, g.ncols)))
    blank = sheet.to_u8(sheet.draw(g, reg, pad, sheet.Flat(0, 0, g.ncols), text=False))
    differ = (a != b).any(-1)
    assert differ.any() and differ.mean() < 0.2
    near_text = cv2.dilate(((a != blank).any(-1) | (b != blank).any(-1)).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    assert not (differ & ~near_text).any()                  # fills, gridlines and borders are identical
    assert abs(int(a.sum()) - int(b.sum())) / a.sum() < 2e-4   # the same ink, moved


def test_the_visible_line_and_the_dots_run_unbroken_across_tiles(world):
    lay, g, pad, _ = world
    whole = sheet.line_step((0, 0, 2 * sheet.TILE, 2 * sheet.TILE), LABEL, 1.0)
    parts = np.vstack([np.hstack([sheet.line_step((x * sheet.TILE, y * sheet.TILE, (x + 1) * sheet.TILE, (y + 1) * sheet.TILE), LABEL, 1.0)
                                  for x in range(2)]) for y in range(2)])
    assert whole.max() > 0 and np.array_equal(whole, parts)
    assert sheet.TILE % (mark.P * mark.N) == 0              # so mark's dot tile continues from tile to tile
    t = sheet.tile(g, 1, 2, pad, sheet.Choices(KEY, "7KQ2M9XA", 1, g.ncols), "7KQ2M9XA", KEY, LABEL, 1)
    clean = sheet.to_u8(sheet.draw(g, (sheet.TILE, 2 * sheet.TILE, 2 * sheet.TILE, 3 * sheet.TILE), pad, sheet.Choices(KEY, "7KQ2M9XA", 1, g.ncols)))
    assert np.abs(t.astype(int) - clean).max() <= 24 and (t != clean).any()     # faint, and on every tile


def test_what_the_browser_is_told_has_no_cell_text(world):
    lay, g, _, _ = world
    m = sheet.meta(lay)
    assert [s["name"] for s in m] == ["Model"] and len(m[0]["cols"]) == 15 and m[0]["freeze"] == [4, 1]
    text = json.dumps(m)
    assert "Landscape" not in text and "FY2021" not in text and set(m[0]) == {"no", "name", "cols", "rows", "freeze"}


def test_the_number_index_holds_digits_and_places_only(world):
    lay, g, _, _ = world
    nums = sheet.numbers(lay)
    assert len(nums) > 2000 and all(n[3].isdigit() and len(n[3]) >= sheet.MIN_DIGITS for n in nums)
    texts = {(r, c): t for r, c, _, t in lay["sheets"][0]["cells"]}
    s, r, c, d = nums[100]
    assert s == 1 and sheet.digits(texts[(r, c)]) == d
    assert not any(texts[(r, c)].startswith("FY") for _, r, c, _ in nums)      # year headings are words, not numbers


def test_numbers_vote_for_the_right_sheet_among_look_alikes():
    """Sixty workbooks from one template. The numbers read from a piece of one of them, with misreads
    and a few missing, pick that workbook and place the piece; random numbers pick nothing."""
    rng = np.random.default_rng(3)
    geoms = {i: sheet.Geom(sheet.load(json.dumps(model_layout(seed=i)).encode())["sheets"][0], 1.0) for i in range(60)}
    index = {}
    for i, g in geoms.items():
        for _, r, c, d in sheet.numbers({"sheets": [g.sheet]}):
            index.setdefault(d, []).append((i, r, c))
    target, scale, ox, oy = 7, 1.5, 310.0, 2040.0            # the piece was grabbed at 150%, its corner at (310, 2040) CSS px
    g = geoms[target]
    words = []
    for r in g.rows_in(int(oy), int(oy) + 200):
        for c in g.cols_in(int(ox), int(ox) + 270):
            p = sheet.cell_point(g, r, c)
            t = next((t for cc, _, t in g.by_row.get(r, ()) if cc == c), "")
            if p and len(sheet.digits(t)) >= 4 and rng.random() > 0.2:
                d = sheet.digits(t)
                if rng.random() < 0.15:
                    d = d[:-1] + str((int(d[-1]) + 1) % 10)                    # a misread digit
                words.append((d, (p[0] - ox) * scale + rng.normal(0, 0.7), (p[1] - oy) * scale + rng.normal(0, 0.7)))
    assert len(words) >= 12
    hits = {}
    for d, _, _ in words:
        for i, r, c in index.get(d, ()):
            hits.setdefault(i, []).append((d, *sheet.cell_point(geoms[i], r, c)))
    v = sheet.vote(words, hits)
    assert v is not None and v.sheet == target and v.agree >= 2 * max(v.runner_up, 1)
    assert abs(v.scale - 1 / scale) < 0.01 and abs(v.dx - ox) < 3 and abs(v.dy - oy) < 3
    assert sheet.nearest_scale(1 / v.scale) == 1.5
    junk = [(str(rng.integers(1000, 99999)), float(rng.uniform(0, 400)), float(rng.uniform(0, 300))) for _ in range(30)]
    jhits = {}
    for d, _, _ in junk:
        for i, r, c in index.get(d, ()):
            jhits.setdefault(i, []).append((d, *sheet.cell_point(geoms[i], r, c)))
    assert sheet.vote(junk, jhits) is None


def numbers_in(g, x0, y0, w, h):
    """(digits, right edge, middle) of every indexed number whose text lies wholly inside a piece, in the piece's px."""
    out = []
    for r in g.rows_in(y0, y0 + h):
        for c, st, t in g.by_row.get(r, ()):
            if len(sheet.digits(t)) < sheet.MIN_DIGITS:
                continue
            placed, _ = g.text_place(r, c, g.styles[st], t)
            if placed:
                m, x, y = placed[0]
                if x >= x0 and y >= y0 and x + m.shape[1] <= x0 + w and y + m.shape[0] <= y0 + h:
                    out.append((sheet.digits(t), x + m.shape[1] - 1 - x0, y + m.shape[0] / 2 - y0, m.shape[0]))
    return out


@pytest.mark.skipif(not ocr.available(), reason="Tesseract is not installed")
@pytest.mark.parametrize("zoom,ratio", [(100, 1), (75, 2), (150, 1), (50, 2)])
def test_the_number_reader_reads_a_served_piece(world, zoom, ratio):
    """Tesseract with the settings the document service uses (ocr.py), on a JPEG 75 piece of served
    tiles 400 x 300 on the screen: nearly every number in it is read with the right digits, at the
    place the vote expects it."""
    lay, _, _, _ = world
    s = zoom * ratio / 100
    g = sheet.Geom(lay["sheets"][0], s)
    pad = sheet.Pad(KEY, "file/1", 1, round(s * 100), g.ncols)
    x0, y0, w, h = int(300 * s), int(400 * s), 400 * ratio, 300 * ratio
    piece = jpeg(served(g, pad, CODES[0], x0, y0, w, h, ratio), 75)
    words = ocr.read(piece)
    truth = numbers_in(g, x0, y0, w, h)
    right = sum(any(d == td and abs(x - tx) < 0.8 * th + 4 and abs(y - ty) < 0.6 * th + 3 for td, tx, ty, th in truth) for d, x, y in words)
    assert len(truth) >= 10 and right >= 0.9 * len(truth) and len(words) - right <= 0.2 * len(words), (len(truth), right, len(words))


def test_merged_hidden_wrapped_and_bordered_cells_draw(world):
    lay = {"v": 1, "sheets": [{"name": "S", "hidden": False, "cols": [80.0, 80.0, 80.0, 0.0, 80.0], "rows": [20.0, 20.0, 40.0, 20.0],
                               "hidden_cols": [3], "hidden_rows": [], "merges": [[0, 0, 2, 2]], "freeze": [0, 0],
                               "styles": [{"font": "Calibri", "size": 11.0, "bold": True, "italic": False, "color": "#000000", "fill": "#ddebf7",
                                           "align": "center", "valign": "middle", "wrap": False, "borders": [[2, "#000000"]] * 4},
                                          {"font": "Arial", "size": 10.0, "bold": False, "italic": False, "color": "#000000", "fill": None,
                                           "align": "left", "valign": "top", "wrap": True, "borders": [None] * 4},
                                          {"font": "Arial", "size": 10.0, "bold": False, "italic": False, "color": "#000000", "fill": None,
                                           "align": "left", "valign": "bottom", "wrap": False, "borders": [None] * 4}],
                               "cells": [[0, 0, 0, "Merged"], [2, 0, 1, "wrapped text that runs over two lines"], [2, 3, 1, "hidden"], [3, 2, 2, "a long label that runs over empty cells"]]}]}
    g = sheet.Geom(sheet.load(json.dumps(lay).encode())["sheets"][0], 1.0)
    assert g.W == 320 and g.H == 100
    img = sheet.to_u8(sheet.draw(g, (0, 0, g.W, g.H), None, sheet.Flat(0, 0, g.ncols)))
    assert tuple(img[10, 79]) == (221, 235, 247)            # inside the merged cell: no gridline through it
    assert (img[45:78, 4:76] < 100).any(axis=(1, 2)).sum() > 12     # two lines of wrapped text
    assert (img[82:98, 245:315] < 100).any()                # the long label runs over the hidden and the empty column
    top = sheet.to_u8(sheet.draw(g, (0, 20, 160, 40), None, sheet.Flat(0, 0, g.ncols)))      # a tile that starts below the merge's first row
    assert np.array_equal(top, img[20:40, 0:160])


def test_a_layout_the_document_service_did_not_write_is_refused():
    good = model_layout()
    sheet.load(json.dumps(good).encode())
    for path, bad in ((("sheets", 0, "cols", 0), "wide"), (("sheets", 0, "cells", 0, 0), 10 ** 9), (("sheets", 0, "styles", 0, "fill"), "red"),
                      (("sheets", 0, "styles", 0, "align"), "justify"), (("sheets", 0, "cells", 0, 3), 5), (("v",), 2)):
        doc = json.loads(json.dumps(good))
        at = doc
        for k in path[:-1]:
            at = at[k]
        at[path[-1]] = bad
        with pytest.raises((ValueError, KeyError, TypeError, IndexError)):
            sheet.load(json.dumps(doc).encode())


# ---------------------------------------------------------------------------- Ram's column and text rules (RECIPE 2)
def _st(align="right", wrap=False, font="Arial", size=10.0, valign="bottom"):
    return {"font": font, "size": size, "bold": False, "italic": False, "color": "#000000", "fill": None,
            "align": align, "valign": valign, "wrap": wrap, "borders": [None] * 4}


def tight_layout():
    """Narrow columns and the cases the rules are about: numbers too wide for their column with full
    neighbours, words that can and cannot run on, centred headings, wrapped text, a merged cell, a short row."""
    return {"v": 1, "sheets": [{"name": "Tight", "hidden": False, "cols": [30.0, 40.0, 64.0, 64.0, 20.0, 64.0, 34.0, 120.0],
                                "rows": [20.0] * 9 + [12.0, 20.0], "hidden_cols": [], "hidden_rows": [], "merges": [[8, 6, 1, 2]], "freeze": [1, 1],
                                "styles": [_st("right"), _st("left"), _st("center"), _st("left", wrap=True), _st("center", size=11.0, valign="middle")],
                                "cells": [[0, 0, 0, "1,234,567.89"], [0, 1, 1, "x"],
                                          [1, 1, 1, "A long label that runs on"],
                                          [2, 2, 2, "Centred heading text"],
                                          [3, 0, 0, "$000"], [3, 1, 1, "y"],
                                          [4, 4, 0, "98,765"], [4, 3, 1, "z"], [4, 5, 1, "w"],
                                          [5, 1, 1, "Words that cannot run on"], [5, 2, 1, "blocked"],
                                          [6, 6, 0, "(12,345.6)"], [6, 7, 1, "full"],
                                          [7, 7, 3, "Wrapped words in a cell with a longwordthatmustbreak"],
                                          [8, 6, 4, "Merged and centred"],
                                          [9, 0, 0, "4,321"], [9, 2, 1, "short row"],
                                          [10, 5, 0, "31/12/2024"], [10, 4, 1, "q"], [10, 6, 1, "r"]]}]}


def _inset(scale):
    return max(1, max(1, round(sheet.PAD_X * scale)) - 1)


def test_columns_widen_only_when_needed_and_never_past_the_cap():
    lay = sheet.fit_columns(sheet.load(json.dumps(tight_layout()).encode()))
    s = lay["sheets"][0]
    was = tight_layout()["sheets"][0]["cols"]
    wide = {c: (a, b) for c, a, b in s["widened"]}
    assert wide, "narrow numeric columns are widened"
    for c, (a, b) in wide.items():
        assert a == was[c] and s["cols"][c] == b and a < b <= min(a * sheet.WIDEN_TIMES, a + sheet.WIDEN_PX) + 1e-9
    for c in range(len(was)):
        if c not in wide:
            assert s["cols"][c] == was[c]                 # every other width stays as in the file
    assert 2 not in wide and 3 not in wide             # text that can run on over empty cells never widens its column
    assert 0 in wide and 4 in wide                     # numbers widen first, even where they could run on
    assert sheet.load(json.dumps(lay).encode())["sheets"][0]["widened"] == s["widened"]      # stored and read back as is
    g = sheet.Geom(s, 1.0)
    how = {(r, c): g.place(r, c, g.styles[sti], t)[2] for r, c, sti, t in s["cells"]}
    assert how[(1, 1)] == "overflow" and how[(3, 0)] == "fit" and how[(0, 0)] == "shrink" and how[(4, 4)] == "shrink"
    assert [0, 0] in s["shrunk"] and [4, 4] in s["shrunk"]
    # centred text runs on both ways, by the same amount either side
    _, box, h, _ = g.place(2, 2, g.styles[2], "Centred heading text")
    assert h == "overflow" and box[0] < g.X[2] and box[2] > g.X[3] - 1
    # a fit_columns run on a sheet that fits changes nothing
    m = sheet.fit_columns(sheet.load(json.dumps(model_layout()).encode()))["sheets"][0]
    assert m["cols"] == model_layout()["sheets"][0]["cols"] and m["widened"] == []


@pytest.mark.parametrize("scale", [0.5, 1.0, 1.5, 2.0, 3.0])
def test_ink_never_leaves_the_padding_and_numbers_are_never_cut(scale):
    """The half-pixel move and the pad never push ink outside a cell's padding (less the one device
    pixel kept for the move), whatever the reader and whatever the zoom, and a number is always drawn
    whole: shrunk if it must be, never cut, never ###."""
    s = sheet.fit_columns(sheet.load(json.dumps(tight_layout()).encode()))["sheets"][0]
    g = sheet.Geom(s, scale)
    pad = sheet.Pad(KEY, "tight/1", 1, round(scale * 100), g.ncols)
    inset = _inset(scale)
    allowed = np.zeros((g.H, g.W), bool)
    for r, c, sti, t in s["cells"]:
        st = g.styles[sti]
        placed, (bx0, by0, bx1, by1), how, _ = g.place(r, c, st, t)
        if sheet.is_number(t):
            assert how != "cut" and len(placed) == 1
            size = round(st["size"] * 96 / 72 * scale * 4) / 4
            assert placed[0][0].shape[0] <= sheet.text_mask(t, sheet._face("sans", False, False), size)[0].shape[0]
        allowed[by0:by1, bx0 + inset:bx1 - inset] = True
        for m, tx, ty in placed:
            cols, rows = np.flatnonzero(m.any(0)), np.flatnonzero(m.any(1))
            if len(cols):
                assert bx0 + inset <= tx + cols[0] and tx + cols[-1] + 1 <= bx1 - 1 - inset, (r, c, t, scale)
                assert by0 <= ty + rows[0] and ty + rows[-1] + 1 <= by1 - 1, (r, c, t, scale)
    blank = sheet.draw(g, (0, 0, g.W, g.H), pad, sheet.Flat(0, 0, g.ncols), text=False)
    for who in CODES[:3]:
        img = sheet.draw(g, (0, 0, g.W, g.H), pad, sheet.Choices(KEY, who, 1, g.ncols))
        ink = np.abs(img - blank).max(-1) > 0.5
        assert ink.any() and not (ink & ~allowed).any()


def test_a_sheet_with_widened_columns_still_names_the_reader_and_nobody_else():
    """The model with its number columns made too narrow for their numbers: the columns are widened
    (RECIPE 2), some numbers are drawn smaller, and a leak still names its reader and never a stranger."""
    lay = model_layout()
    lay["sheets"][0]["cols"] = [244.0, 60.0] + [50.0] * 12 + [70.0]
    lay = sheet.fit_columns(sheet.load(json.dumps(lay).encode()))
    s = lay["sheets"][0]
    assert len(s["widened"]) >= 12 and all(b <= a * sheet.WIDEN_TIMES + 1e-9 for _, a, b in s["widened"])
    g = sheet.Geom(s, 1.0)
    pad = sheet.Pad(KEY, "narrow/1", 1, 100, g.ncols)
    people = [sheet.Choices(KEY, c, 1, g.ncols) for c in CODES]
    rng = np.random.default_rng(23)
    named = {"png": 0, "jpeg 75": 0}
    n, highest_other = 10, 0.0
    for k in range(n):
        who = k % 2
        x, y = int(rng.integers(200, g.W - 400)), int(rng.integers(0, g.H - 300))
        piece = served(g, pad, CODES[who], x, y, 400, 300)
        for name, leak in (("png", piece), ("jpeg 75", jpeg(piece, 75))):
            z = sheet.score(sheet.measure(leak, g, pad, (x, y)), people)
            best = int(np.argmax(z[:40]))
            assert not (z[best] >= sheet.Z_NAME and best != who), f"{name}: the wrong person was named"
            highest_other = max(highest_other, float(np.delete(z, who).max()))
            named[name] += best == who and z[who] >= sheet.Z_NAME
    assert highest_other < 5.5, highest_other            # 300 strangers and 38 other readers on every leak; the naming line is 7
    assert named["png"] >= n - 1 and named["jpeg 75"] >= n - 2, named
