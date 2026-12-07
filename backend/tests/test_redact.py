"""Redaction removes the text for good; untouched pages keep theirs."""
from pathlib import Path

import pikepdf
import pypdfium2 as pdfium

from dataroom import redact
from test_pipeline import make_pdf


def text_of(pdf: Path) -> list[str]:
    doc = pdfium.PdfDocument(str(pdf))
    out = [doc[n].get_textpage().get_text_range() for n in range(len(doc))]
    doc.close()
    return out


def test_find_returns_boxes_where_the_words_are(tmp_path):
    pdf = make_pdf(tmp_path / "a.pdf", pages=2)
    hits = redact.find(pdf, "line 3 of")
    assert sorted(b.page for b in hits) == [1, 2]
    b = hits[0]
    assert 0.1 < b.x < 0.3 and 0 < b.w < 0.5 and 0.15 < b.y < 0.3 and 0 < b.h < 0.05   # after "Page 1 ", 72 pt in, third line from the top
    assert redact.find(pdf, "not in the document") == []


def test_find_follows_page_rotation(tmp_path):
    src = make_pdf(tmp_path / "a.pdf", pages=1)
    with pikepdf.open(src) as p:
        p.pages[0].rotate(90, relative=False)
        p.save(tmp_path / "r.pdf")
    b = redact.find(tmp_path / "r.pdf", "line 1 of")[0]
    assert b.h > b.w and b.x > 0.5          # turned a quarter clockwise, the first line runs down the right side


def test_redacted_text_is_gone_and_other_pages_keep_theirs(tmp_path):
    pdf = make_pdf(tmp_path / "a.pdf", pages=3)
    hits = [b for b in redact.find(pdf, "line 3 of") if b.page == 2]
    out = tmp_path / "out.pdf"
    assert redact.apply(pdf, hits, out) == [2]
    pages = text_of(out)
    assert "Page 2" not in pages[1] and pages[1].strip() == ""        # the whole page is now a picture: no text at all
    assert "Page 1: line 3 of the test document" in pages[0] and "Page 3: line 3" in pages[2]
    raw = out.read_bytes()
    assert b"Page 2: line" not in raw                                  # not hidden under a box: absent from the file
    with pikepdf.open(out) as p:
        assert len(p.pages) == 3 and "/Font" not in str(p.pages[1].Resources)


def test_a_box_outside_the_document_is_refused(tmp_path):
    pdf = make_pdf(tmp_path / "a.pdf", pages=1)
    try:
        redact.apply(pdf, [redact.Box(3, 0.1, 0.1, 0.2, 0.2)], tmp_path / "o.pdf")
        raise AssertionError("expected a refusal")
    except ValueError:
        pass


def test_text_layout_lists_each_character_with_its_line_and_word_breaks(tmp_path):
    pdf = make_pdf(tmp_path / "a.pdf", pages=2)
    lay = redact.text_layout(pdf, 2)
    chars, text = lay["chars"], lay["text"]
    assert len(chars) == len(text) and " " not in text
    assert len({c[4] for c in chars}) == 12                       # twelve lines on the page
    # rebuilding the first line from the word-break flags gives the words back
    first = [k for k, c in enumerate(chars) if c[4] == chars[0][4]]
    words = "".join((" " if chars[k][5] and k != first[0] else "") + text[k] for k in first)
    assert words == "Page 2: line 1 of the test document"
    x, y, w, h = chars[0][:4]
    assert 0.1 < x < 0.15 and 0.1 < y < 0.15 and 0 < w < 0.05 and 0 < h < 0.05   # 72 pt in from the left, near the top
    try:
        redact.text_layout(pdf, 3)
        raise AssertionError("page 3 does not exist")
    except ValueError:
        pass
