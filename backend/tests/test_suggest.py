"""Redaction suggestions without a database: the checks, where boxes land, the traps, accuracy on the
synthetic documents (tests/redaction_corpus.py) and speed on a 100-page document."""
import re
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from dataroom import suggest, textindex  # noqa: E402
import redaction_corpus as rc  # noqa: E402
import suggest_eval as ev  # noqa: E402


def page_of(tmp_path, lines, name="p.pdf"):
    d = rc.Doc("t", [[[(72.0, ln)] if isinstance(ln, str) else ln for ln in lines]])
    return ev.pages_of(rc.build(d, tmp_path / name))


def found(tmp_path, lines, terms=(), people=()):
    return suggest.suggest(page_of(tmp_path, lines), list(terms), list(people))


def kinds(sg):
    return {(s.kind, s.text) for s in sg}


# ------------------------------------------------------------------ the checks
def test_checks():
    assert suggest.luhn("4111111111111111") and not suggest.luhn("4111111111111112")
    assert suggest.card_issuer("4111111111111111") == "Visa" and suggest.card_issuer("378282246310005") == "American Express"
    assert suggest.card_issuer("9111111111111111") is None
    assert suggest.iban_ok("GB82 WEST 1234 5698 7654 32") and not suggest.iban_ok("GB82 WEST 1234 5698 7654 33")
    assert not suggest.iban_ok("GB82WEST123456987654")                     # wrong length for GB
    assert suggest.aba_ok("021000021") and not suggest.aba_ok("021000022") and not suggest.aba_ok("991000021")
    assert suggest.ssn_ok("123", "45", "6789")
    assert not any(suggest.ssn_ok(*x) for x in (("000", "45", "6789"), ("666", "45", "6789"), ("912", "45", "6789"), ("123", "00", "6789"), ("123", "45", "0000")))
    assert suggest.calling_code("442079460000") == "44" and suggest.calling_code("0123") is None


# ------------------------------------------------------------------ placement
def test_boxes_are_the_stored_word_boxes_joined_along_the_line(tmp_path):
    """An email is two stored words (the @ splits it); its suggestion is one box from the first word's
    left edge to the second's right edge, so the @ between them is covered too."""
    pages = page_of(tmp_path, ["Write to jane.doe@example.com today."])
    p = pages[0]
    [s] = [x for x in suggest.suggest(pages) if x.kind == "email"]
    assert p.words[s.first:s.last + 1] == ["janedoe", "examplecom"]
    a, b = p.boxes[4 * s.first:4 * s.first + 4], p.boxes[4 * s.last:4 * s.last + 4]
    [(x, y, w, h)] = s.boxes
    assert x == pytest.approx(a[0], abs=1e-5) and x + w == pytest.approx(b[0] + b[2], abs=1e-5)
    assert y == pytest.approx(min(a[1], b[1]), abs=1e-5) and h >= max(a[3], b[3]) - 1e-5


def test_an_item_across_a_line_break_gets_a_box_per_line(tmp_path):
    sg = found(tmp_path, ["Our client Brightline", "Logistics renewed."], terms=["Brightline Logistics"])
    [s] = [x for x in sg if x.kind == "term"]
    assert len(s.boxes) == 2 and s.boxes[1][1] > s.boxes[0][1]


def test_a_leading_plus_is_covered(tmp_path):
    """+ is not kept in stored words; the box grows left over it."""
    pages = page_of(tmp_path, ["Call +44 20 7946 0123 now."])
    [s] = [x for x in suggest.suggest(pages) if x.kind == "phone"]
    first = pages[0].boxes[4 * s.first]
    assert s.boxes[0][0] < first


def test_every_box_stays_on_its_words(tmp_path):
    for d in rc.corpus()[:6]:
        pages = ev.pages_of(rc.build(d, tmp_path / f"{d.name}.pdf"))
        for s in suggest.suggest(pages, d.terms):
            p = pages[s.page - 1]
            xs = [p.boxes[4 * w] for w in range(s.first, s.last + 1)]
            ys = [p.boxes[4 * w + 1] for w in range(s.first, s.last + 1)]
            assert min(b[1] for b in s.boxes) == pytest.approx(min(ys), abs=1e-4)
            assert min(b[0] for b in s.boxes) <= min(xs) + 1e-5
            assert all(0 <= v <= 1 for b in s.boxes for v in (b[0], b[1], b[0] + b[2], b[1] + b[3]))


# ------------------------------------------------------------------ what is and is not suggested
def test_formats_found(tmp_path):
    sg = kinds(found(tmp_path, [
        "Phones: (214) 555-0147, 214.555.0148, 214/555-0149, +1 214 555 0150, +49 30 90182015, Tel: 020 7946 0958",
        "Card 4012 8888 8888 1881; Amex 3782-822463-10005; IBAN DE89 3704 0044 0532 0130 00",
        "SSN: 123-45-6789. Date of birth: 4/12/1971. Passport No. 512345678",
        "ABA routing number: 021000021  Account number: 0012345678"]))
    for k, t in [("phone", "(214) 555-0147"), ("phone", "214.555.0148"), ("phone", "214/555-0149"), ("phone", "+1 214 555 0150"),
                 ("phone", "+49 30 90182015"), ("phone", "020 7946 0958"), ("card", "4012 8888 8888 1881"), ("card", "3782-822463-10005"),
                 ("iban", "DE89 3704 0044 0532 0130 00"), ("ssn", "123-45-6789"), ("dob", "4/12/1971"), ("id", "512345678"),
                 ("routing", "021000021"), ("bank", "0012345678")]:
        assert (k, t) in sg, (k, t)


def test_traps_are_not_suggested(tmp_path):
    sg = found(tmp_path, [
        "Order 4111 1111 1111 1112 failed the card check; PO 4500183920; ZIP 75201; EIN 12-3456789.",
        "Revenue 214 555 0147 thousand in three columns; ranges 2019-2023; invoice INV-2024-004217.",
        "Effective date 01/02/1980 and closing on 3/14/2025.",
        "Wire batch 021000021 has no label.",
        "Morgan Stanley, Grace Period terms and Charles River Associates; Austin, Texas."])
    assert [s for s in sg if s.kind not in ("address",)] == []


def test_dob_needs_its_label_on_the_line_or_the_line_before(tmp_path):
    sg = kinds(found(tmp_path, ["Date of birth (MM/DD/YYYY):", "04/12/1980", "Hire date 05/01/1999"]))
    assert ("dob", "04/12/1980") in sg and not any(t == "05/01/1999" for _, t in sg)


def test_terms_any_case_possessive_whole_words(tmp_path):
    sg = found(tmp_path, ["FALCON's board; the falcon deal; Falconer is someone else; project falcon."], terms=["Falcon", "Project Falcon"])
    assert sorted(s.text for s in sg if s.kind == "term") == ["FALCON's", "falcon", "project falcon"]


def test_people_in_the_room_and_names_spread_through_the_file(tmp_path):
    pages = page_of(tmp_path, ["Prepared with Oluwaseun Adebayo of the seller.", "Adebayo signed. Dr. Kwame Osei agreed; Osei left."])
    sg = kinds(suggest.suggest(pages, people=["Oluwaseun Adebayo"]))
    assert {("name", "Oluwaseun Adebayo"), ("name", "Adebayo"), ("name", "Dr. Kwame Osei"), ("name", "Osei")} <= sg


def test_census_columns(tmp_path):
    d = rc.census(__import__("random").Random(3), rows=5)
    pages = ev.pages_of(rc.build(d, tmp_path / "c.pdf"))
    sg = suggest.suggest(pages)
    by = {}
    for s in sg:
        by.setdefault(s.kind, []).append(s)
    assert len(by["dob"]) == 5 and len(by["salary"]) == 5 and len(by["ssn"]) == 5 and len(by["name"]) >= 5
    assert all("column" in s.rule for s in by["dob"] + by["salary"])
    assert "Hire" not in " ".join(s.text for s in by["dob"])


def test_ocr_pages_are_flagged(tmp_path):
    pages = page_of(tmp_path, ["Mail jane.doe@example.com"])
    pages[0].source = "ocr"
    [s] = suggest.suggest(pages)
    assert s.ocr and s.as_json()["ocr"] is True


# ------------------------------------------------------------------ accuracy and speed
def test_accuracy_on_the_synthetic_documents():
    """Floors at the figures measured on 13 Nov (DECISIONS, "Redaction suggestions"), so a change that
    makes things worse fails here. The held-out set was written after tuning, so its figures are the honest ones."""
    for docs, floor in ((rc.corpus(), {"*": (1.0, 1.0), "name": (1.0, 0.95)}),
                        (rc.holdout(), {"*": (1.0, 1.0), "card": (1.0, 0.5), "name": (0.75, 1.0)})):
        st, _, _ = ev.evaluate(docs)
        for k, x in st.items():
            if not x["planted"]:
                continue
            r_min, p_min = floor.get(k, floor["*"])
            assert x["found"] / x["planted"] >= r_min, (k, x)
            assert x["right"] / max(1, x["suggested"]) >= p_min, (k, x)


def test_a_hundred_pages_in_well_under_a_few_seconds(tmp_path):
    d = rc.long_doc(100)
    pages = ev.pages_of(rc.build(d, tmp_path / "long.pdf"))
    t = time.perf_counter()
    sg = suggest.suggest(pages, d.terms)
    took = time.perf_counter() - t
    print(f"\n100 pages, {sum(len(p.words) for p in pages)} words: {len(sg)} suggestions in {took:.2f} s")
    assert len(pages) == 100 and took < 5


def test_the_hash_text_is_normalised():
    s = suggest.Suggestion("email", 1, "Jane.Doe@Example.com", 0, 1, [])
    assert s.norm == "janedoeexamplecom" and re.fullmatch(r"[0-9a-f]{12}", s.id)


def test_the_frontend_names_each_reason_as_the_server_does():
    """Suggest.tsx keeps a copy of the category names for the activity log; it must not drift from KINDS."""
    src = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "Suggest.tsx").read_text()
    block = src[src.index("REASON_LABEL"):src.index("};", src.index("REASON_LABEL"))]
    fe = dict(re.findall(r'(\w+): "([^"]+)"', block))
    assert {k: fe.get(k) for k in suggest.LABEL} == suggest.LABEL
