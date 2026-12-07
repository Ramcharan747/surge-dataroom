"""Block maps and font matching for the box editor (package S): pdfblocks.py, pdffonts.py.

No database. The documents are built here (tests/boxedit_corpus.py) from the fonts on the machine
(VDR_FONT_DIRS, default /usr/share/fonts: Carlito, Caladea, Liberation, DejaVu); a test whose font is missing
is skipped, not failed.
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import numpy as np
import pikepdf
import pytest

from dataroom import pdfblocks, pdffonts

import boxedit_corpus as bc


@pytest.fixture(scope="module")
def lib():
    lib = pdffonts.Library.build(pdffonts.font_dirs())
    if not lib.fonts or not lib.pick("Liberation Sans", False, False, strict=True):
        pytest.skip("no Liberation fonts on this machine")
    pdffonts.set_library(lib)
    yield lib
    pdffonts.set_library(None)


def one(pdf: bytes, lib) -> dict:
    maps = pdfblocks.document_map(pdf, None, lib)
    assert len(maps) == 1
    return maps[0]


def texts(m: dict) -> list[str]:
    return [b["text"] for b in m["blocks"]]


# ------------------------------------------------------------------------------------------------ grouping
def test_memo_blocks_and_alignment(lib):
    m = one(bc.memo_helvetica(), lib)
    kinds = [(b["kind"], b["align"], len(b["lines"])) for b in m["blocks"]]
    assert kinds == [("line", "left", 1), ("paragraph", "justify", 4), ("paragraph", "left", 2), ("line", "left", 1)]
    assert m["blocks"][0]["text"] == "Project Cedar: overview"
    assert m["blocks"][1]["text"].startswith("The Company designs and installs commercial landscaping")
    assert all(b["mode"] == "inplace" for b in m["blocks"])
    assert m["skipped"] == {"rotated": 0, "in_forms": 0, "invisible": 0, "too_many": 0}
    assert {f["name"]: f["match"]["how"] for f in m["fonts"]} == {"Helvetica-Bold": "map", "Helvetica": "map"}
    assert {f["name"]: f["match"]["family"] for f in m["fonts"]} == {"Helvetica-Bold": "Liberation Sans", "Helvetica": "Liberation Sans"}
    bold = next(f for f in m["fonts"] if f["name"] == "Helvetica-Bold")
    assert bold["match"]["style"] == "Bold" and bold["bold"]


def test_report_right_justify_and_style_runs(lib):
    m = one(bc.report_carlito(), lib)
    got = [(b["kind"], b["align"], len(b["lines"])) for b in m["blocks"]]
    assert got == [("line", "left", 1), ("paragraph", "justify", 6), ("paragraph", "right", 3), ("line", "left", 1), ("line", "left", 1)]
    mixed = m["blocks"][4]
    assert mixed["text"] == "The buyer is Osprey Partners and the price is fixed."
    refs = {f["ref"]: f["name"] for f in m["fonts"]}
    assert [refs[r["font"]] for r in mixed["runs"]] == ["Carlito-Regular", "Carlito-Bold", "Carlito-Regular"]
    assert mixed["runs"][1]["text"].strip() == "Osprey Partners"
    head = m["blocks"][0]
    assert head["runs"][0]["color"] == [26, 51, 128]           # 0.1 0.2 0.5 rg
    assert {f["match"]["how"] for f in m["fonts"]} == {"name"}


def test_hyphen_at_line_end_becomes_soft(lib):
    m = one(bc.hyphenated_liberation(), lib)
    (b,) = m["blocks"]
    assert b["text"].startswith("The board approved the recom­mendation of the committee")
    assert "recom-" not in b["text"]
    assert len(b["lines"]) == 3


def test_columns_and_table_cells_stay_apart(lib):
    m = one(bc.two_columns_and_table(), lib)
    assert [b["kind"] for b in m["blocks"][:3]] == ["paragraph", "line", "paragraph"]
    cells = texts(m)[3:]
    assert cells == ["Item", "FY2024", "FY2025", "Revenue", "43.5", "48.7", "EBITDA", "8.1", "9.3"]
    left, right = m["blocks"][0]["box"], m["blocks"][2]["box"]
    assert left[2] < right[0]                                  # the columns do not merge


def test_hostile_fonts_are_cover_and_skips_are_counted(lib):
    m = one(bc.type3(), lib)
    t3, plain = m["blocks"]
    assert (t3["mode"], t3["why"]) == ("cover", "Type 3 font")
    assert plain["mode"] == "inplace"
    t3f = next(f for f in m["fonts"] if f["kind"] == "type3")
    assert not t3f["usable"] and t3f["match"]["how"] == "class" and t3f["match"]["notice"]

    m = one(bc.no_widths(), lib)
    assert m["blocks"][0]["mode"] == "cover" and m["blocks"][0]["why"].startswith("no widths")
    assert m["fonts"][0]["match"]["how"] == "class"            # Zorblax is nobody's font: class default, with a notice
    assert m["fonts"][0]["match"]["notice"]

    m = one(bc.broken_program(), lib)                           # garbage program: no crash, a match by name
    assert m["blocks"][0]["text"].startswith("Customer concentration")
    assert m["fonts"][0]["match"]["family"] == "Liberation Sans"

    m = one(bc.form_rotated_clipping_spacing(), lib)
    assert m["skipped"] == {"rotated": 1, "in_forms": 1, "invisible": 0, "too_many": 0}
    assert texts(m) == ["Spaced out words here", "Clipping text", "Plain line at the end."]
    assert [b["mode"] for b in m["blocks"]] == ["inplace", "cover", "inplace"]


def test_ids_views_and_public_shape(lib):
    pdf = bc.memo_helvetica()
    a, b = one(pdf, lib), one(pdf, lib)
    assert [x["id"] for x in a["blocks"]] == [x["id"] for x in b["blocks"]]          # stable
    for k, blk in enumerate(a["blocks"]):
        assert re.fullmatch(rf"1:{k}:[0-9a-f]{{6}}", blk["id"])
        l, bt, r, t = blk["box"]
        vl, vt, vr, vb = blk["view"]
        assert 0 <= vl < vr <= 1 and 0 <= vt < vb <= 1
        assert vl == pytest.approx(l / 612, abs=1e-3) and vt == pytest.approx(1 - t / 792, abs=1e-3)
    pub = pdfblocks.public(a)
    assert set(pub) >= {"v", "page", "size", "crop", "rotation", "fonts", "blocks", "skipped"}
    assert not {"key", "problem"} & set(pub["fonts"][0])
    assert not {"tidx", "run_boxes"} & set(pub["blocks"][0])
    json.dumps(pub)
    json.dumps(a)                                               # the stored map is JSON as it is


def test_pages_subset_and_not_a_pdf(lib):
    pdf = pikepdf.Pdf.new()
    for _ in range(3):
        pdf.add_blank_page()
    data = bc.save(pdf)
    maps = pdfblocks.document_map(data, [2, 3], lib)
    assert [m["page"] for m in maps] == [2, 3] and all(m["blocks"] == [] for m in maps)


# ---------------------------------------------------------------------------------------------- matching
@pytest.mark.parametrize("file,base,family,style", [
    ("Carlito-Regular.ttf", "QWERTY+Brandface-Book", "Carlito", "Regular"),
    ("Caladea-Regular.ttf", "ABCDEF+Hausschrift", "Caladea", "Regular"),
    ("LiberationMono-Regular.ttf", "ZZZZZZ+Typer", "Liberation Mono", "Regular"),
    ("LiberationSans-Bold.ttf", "YYYYYY+CorpHeavy", "Liberation Sans", "Bold"),
])
def test_shape_match_of_renamed_embedded_fonts(lib, file, base, family, style):
    """A font embedded under a name nobody knows is found by its shapes (14.6 step 2)."""
    pdf = pikepdf.Pdf.new()
    f = bc.TT(pdf, bc.font_path(file), base=base)
    bc.page(pdf, bc.para(f, "R", bc.LOREM, 72, 700, 400, 11), {"R": f.obj})
    m = one(bc.save(pdf), lib)
    (fnt,) = m["fonts"]
    assert fnt["embedded"] and fnt["match"]["how"] == "shape"
    assert (fnt["match"]["family"], fnt["match"]["style"]) == (family, style)
    assert fnt["match"]["score"] < pdffonts.SILENT and fnt["match"]["notice"] is None


def test_names_and_classes():
    assert pdffonts.strip_subset("ABCDEF+Calibri-Bold") == "Calibri-Bold"
    assert pdffonts.strip_subset("Calibri") == "Calibri"
    assert pdffonts.split_name("ABCDEF+Calibri-BoldItalic") == ("Calibri", True, True)
    assert pdffonts.split_name("Arial,Bold")[1:] == (True, False)
    assert pdffonts.font_class("CourierNewPSMT") == "mono"
    assert pdffonts.font_class("Whatever", flags=2) == "serif"


def test_name_map_and_strict_styles(lib):
    for pdf_name, fam in [("ABCDEF+Calibri", "Carlito"), ("Arial-BoldMT", "Liberation Sans"), ("TimesNewRomanPSMT", "Liberation Serif"),
                          ("CourierNewPSMT", "Liberation Mono"), ("Cambria", "Caladea")]:
        got = lib.match(pdf_name)
        if got["family"] != fam and lib.pick(fam, False, False) is None:
            continue                                            # that stand-in is not installed here
        assert got["family"] == fam and got["how"] in ("name", "map"), (pdf_name, got)
    assert lib.match("Arial-BoldMT")["style"] == "Bold"
    # bold is never faked: a family without a bold file gives None under strict
    fam = next((f for f in lib.families() if not any(x.bold for x in lib.fonts if x.family == f)), None)
    if fam:
        assert lib.pick(fam, True, False, strict=True) is None


def test_licence_filter_and_index_round_trip(lib, tmp_path):
    src = Path(bc.font_path("LiberationSans-Regular.ttf"))
    ok, bad = tmp_path / "fonts" / "ok", tmp_path / "fonts" / "gpl"
    ok.mkdir(parents=True)
    bad.mkdir(parents=True)
    shutil.copy(src, ok / src.name)
    from fontTools.ttLib import TTFont
    f = TTFont(src)
    for rec in f["name"].names:
        if rec.nameID in (0, 13, 14):
            rec.string = "GNU General Public License v3" if rec.nameID == 13 else "https://www.gnu.org/licenses/gpl.html" if rec.nameID == 14 else "nobody"
        if rec.nameID in (1, 4, 6, 16):
            rec.string = "Gplface"
    f.save(bad / "Gplface.ttf")
    built = pdffonts.Library.build([tmp_path / "fonts"], out=tmp_path / "index")
    fams = built.families()
    assert "Liberation Sans" in fams and "Gplface" not in fams
    again = pdffonts.Library.load(tmp_path / "index")
    assert [x.id for x in again.fonts] == [x.id for x in built.fonts] and again.hash == built.hash
    assert np.array_equal(again.W, built.W, equal_nan=True)
