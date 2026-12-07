"""Paragraph merging for PDF editing (dataroom.pdfedit), on drawings shaped like LibreOffice's PDF
import makes them: one text box per line. The end-to-end check, through LibreOffice, is in
test_editing.py."""
import io
import zipfile

from lxml import etree

from dataroom import pdfedit

HEAD = ('<?xml version="1.0" encoding="UTF-8"?><office:document-content '
        + " ".join(f'xmlns:{k}="{v}"' for k, v in pdfedit.NS.items())
        + '><office:automatic-styles/><office:body><office:drawing><draw:page draw:name="page1">')
TAIL = "</draw:page></office:drawing></office:body></office:document-content>"


def frame(x, y, w, text, h=0.471, span="T2", tstyle="P3"):
    return (f'<draw:frame draw:style-name="gr2" draw:text-style-name="{tstyle}" draw:layer="layout" svg:width="{w}cm" '
            f'svg:height="{h}cm" svg:x="{x}cm" svg:y="{y}cm"><draw:text-box><text:p text:style-name="P1">'
            f'<text:span text:style-name="{span}">{text}</text:span></text:p></draw:text-box></draw:frame>')


def odg(*frames) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.graphics", zipfile.ZIP_STORED)
        z.writestr("content.xml", HEAD + "".join(frames) + TAIL)
    return out.getvalue()


def frames_of(data: bytes):
    root = etree.fromstring(zipfile.ZipFile(io.BytesIO(data)).read("content.xml"))
    return [("".join(f.itertext()), f) for f in root.iter(pdfedit.q("draw", "frame"))]


LETTER = [
    frame(2.0, 1.38, 3.1, "Offer letter", h=0.704, span="T1", tstyle="P2"),
    frame(2.0, 2.313, 18.0, "Dear Ms Berg, we are pleased to confirm the terms on which we propose to acquire the "),
    frame(2.0, 2.800, 17.5, "entire issued share capital of Cedar Holdings Limited, and the recom-"),
    frame(2.0, 3.286, 14.6, "mendation of the board is unanimous."),
    frame(2.0, 4.272, 17.2, "The purchase price is forty one million dollars, payable in cash at "),
    frame(2.0, 4.759, 17.8, "completion, subject to a customary adjustment for net working capital."),
    frame(2.0, 5.800, 3.1, "Yours sincerely,"),
    frame(2.0, 6.287, 3.0, "Jim Bennett"),
]


def test_lines_of_one_paragraph_become_one_box():
    merged, groups = pdfedit.merge(odg(*LETTER))
    assert [len(g.lines) for g in groups] == [3, 2]
    texts = [t for t, _ in frames_of(merged)]
    assert texts == [
        "Offer letter",                                     # a heading never joins the text under it
        "Dear Ms Berg, we are pleased to confirm the terms on which we propose to acquire the entire issued share "
        "capital of Cedar Holdings Limited, and the recom­mendation of the board is unanimous.",
        "The purchase price is forty one million dollars, payable in cash at completion, subject to a customary "
        "adjustment for net working capital.",
        "Yours sincerely,", "Jim Bennett",               # short lines are hard breaks, not wrapping
    ]
    box = frames_of(merged)[1][1]
    a = lambda n, ns="svg": box.get(pdfedit.q(ns, n))
    assert a("x") == "2.000cm" and a("height") == f"{round((3.286 - 2.313) / 2, 3) * 3:.3f}cm"
    # as wide as the longest line without the space LibreOffice keeps after it, and set to wrap
    assert abs(float(a("width")[:-2]) - (18.0 - pdfedit.SPACE * 0.471 + pdfedit.SLACK)) < 0.002
    style = box.get(pdfedit.q("draw", "style-name"))
    root = etree.fromstring(zipfile.ZipFile(io.BytesIO(merged)).read("content.xml"))
    gp = root.find(f".//style:style[@style:name='{style}']/style:graphic-properties", pdfedit.NS)
    assert gp.get(pdfedit.q("fo", "wrap-option")) == "wrap" and gp.get(pdfedit.q("draw", "auto-grow-width")) == "false"


def test_skipped_paragraphs_keep_their_lines_and_width_can_be_adjusted():
    merged, groups = pdfedit.merge(odg(*LETTER), skip={0}, adjust={1: 0.08})
    texts = [t for t, _ in frames_of(merged)]
    assert len(texts) == 7 and texts[1].startswith("Dear Ms Berg") and texts[3] == "mendation of the board is unanimous."
    w = float(frames_of(merged)[4][1].get(pdfedit.q("svg", "width"))[:-2])
    assert abs(w - (17.8 + pdfedit.SLACK + 0.08)) < 0.002


def test_first_line_indent_and_different_columns():
    page = [
        frame(3.0, 2.0, 16.0, "An indented first line opens this paragraph about the purchase price and the "),
        frame(2.0, 2.487, 17.0, "conditions to completion, which run on to a second line and then a short "),
        frame(2.0, 2.974, 8.0, "third one."),
        frame(11.0, 4.0, 8.0, "Second column text that "),   # same height and pitch, other column: never joined
        frame(2.0, 4.487, 8.0, "first column again"),
    ]
    merged, groups = pdfedit.merge(odg(*page))
    assert [len(g.lines) for g in groups] == [3]
    box = frames_of(merged)[0][1]
    assert box.get(pdfedit.q("svg", "x")) == "2.000cm"
    root = etree.fromstring(zipfile.ZipFile(io.BytesIO(merged)).read("content.xml"))
    pstyle = box[0][0].get(pdfedit.q("text", "style-name"))
    pp = root.find(f".//style:style[@style:name='{pstyle}']/style:paragraph-properties", pdfedit.NS)
    assert pp.get(pdfedit.q("fo", "text-indent")) == "1.000cm" and pp.get(pdfedit.q("fo", "line-height")) == "0.487cm"


def test_drawings_that_are_not_lines_are_left_alone():
    rotated = frame(2.0, 2.0, 5.0, "Draft").replace('svg:x="2.0cm"', 'svg:x="2.0cm" draw:transform="rotate (0.7)"')
    merged, groups = pdfedit.merge(odg(rotated, frame(2.0, 2.487, 5.0, "next")))
    assert groups == []
    assert pdfedit._norm("  recom­-  ") == "recom" and pdfedit._norm("a  b") == "a b"
