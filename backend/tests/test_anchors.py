"""Anchors (dataroom/anchors.py): marks tied to content, carried to new versions.

No database, no PDF: pages are built here in the exact shape `redact.text_layout` returns, from a small
typesetter that knows which word every glyph came from, so each test knows where a mark truly belongs
in the new version and can tell a right carry from a wrong one."""
from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from dataroom import anchors as A  # noqa: E402

LIG = {"fi": "ﬁ", "fl": "ﬂ", "ff": "ﬀ"}


# ------------------------------------------------------------------------------------ typesetter
def typeset(paras, width=60, lines=40, hyphenate=False, ligatures=False, upper=(), spaced=(), first_page=1):
    """Lay paragraphs out as pages. A paragraph is a list of (word id, word). Returns (layouts, where):
    layouts as text_layout gives them, `where[id]` the [(page, first, last)] glyphs of that word.
    `upper`: word ids drawn in capitals; `spaced`: word ids drawn letter-spaced (a gap before every glyph)."""
    cw, lh = 1 / (width + 10), 1 / (lines + 10)
    pages: list[dict] = []
    where: dict = {}
    page = {"text": [], "chars": []}
    row = col = 0

    def new_line():
        nonlocal row, col, page
        row += 1
        col = 0
        if row >= lines:
            pages.append(page)
            page = {"text": [], "chars": []}
            row = 0

    def put(ch, gap, wid):
        nonlocal col
        page["chars"].append([round(5 * cw + col * cw, 5), round(5 * lh + row * lh, 5), round(cw * 0.9, 5), round(lh * 0.8, 5), row, 1 if gap else 0])
        page["text"].append(ch)
        if wid is not None:
            idx = len(page["chars"]) - 1
            pg = first_page + len(pages)
            spans = where.setdefault(wid, [])
            if spans and spans[-1][0] == pg and spans[-1][2] == idx - 1:
                spans[-1][2] = idx
            else:
                spans.append([pg, idx, idx])
        col += 1

    def glyphs(word):
        if ligatures:
            out, i = [], 0
            while i < len(word):
                if word[i:i + 2] in LIG:
                    out.append(LIG[word[i:i + 2]])
                    i += 2
                else:
                    out.append(word[i])
                    i += 1
            return out
        return list(word)

    for p in paras:
        for wid, word in p:
            w = word.upper() if wid in upper else word
            g = glyphs(w)
            if col and col + 1 + len(g) > width:
                if hyphenate and len(g) >= 8 and width - col - 2 >= 3:
                    k = width - col - 2
                    put(g[0], True, wid)
                    for ch in g[1:k]:
                        put(ch, wid in spaced, wid)
                    put("-", False, wid)
                    new_line()
                    for ch in g[k:]:
                        put(ch, wid in spaced and ch is not g[k], wid)
                    continue
                new_line()
            for i, ch in enumerate(g):
                put(ch, i == 0 or wid in spaced, wid)
        new_line()
    if page["chars"]:
        pages.append(page)
    lays = [(first_page + i, {"text": "".join(pg["text"]), "chars": pg["chars"]}) for i, pg in enumerate(pages)]
    return lays, where


WORDS = ("the of and to in a is that for on with as by at from this be are or an will which under any all such shall "
         "company buyer seller purchase price closing agreement shares capital revenue ebitda margin growth fund "
         "lender facility term loan interest rate fee escrow indemnity warranty schedule exhibit section clause "
         "party parties date effective consideration cash working target adjustment net debt equity holder notice "
         "delivery confidential information diligence management plan budget forecast customer supplier contract "
         "employee benefit tax return liability claim loss damages limitation period survival release consent "
         "approval board director officer meeting vote resolution transfer assignment financing commitment").split()
NAMES = ["Falcon", "Brightline", "Northfield", "Quarry", "Cedar", "Willow", "Halcyon", "Meridian"]


def prose(seed, n_paras=30):
    """Deal-document-like paragraphs: common words, names, figures. Every word gets an id."""
    rnd = random.Random(seed)
    paras, k = [], 0
    for _ in range(n_paras):
        p = []
        for _ in range(rnd.randint(25, 70)):
            r = rnd.random()
            if r < 0.06:
                w = rnd.choice(NAMES)
            elif r < 0.12:
                w = f"${rnd.randint(1, 999)}.{rnd.randint(0, 9)}m"
            elif r < 0.15:
                w = f"{rnd.randint(1, 30)}.{rnd.randint(0, 9)}%"
            else:
                w = rnd.choice(WORDS)
            if rnd.random() < 0.08:
                w += rnd.choice([",", ".", ";"])
            p.append((k, w))
            k += 1
        paras.append(p)
    return paras


def text_of(lays, where, ids):
    out = []
    for wid in ids:
        for page, a, b in where[wid]:
            lay = dict(lays)[page]
            out.append(lay["text"][a:b + 1])
    return "".join(out)


def mark(text, where, ids):
    """Anchor the run of words `ids` as the Redact panel would: from their glyphs on the page."""
    (pa, a, _), (pb, _, b) = where[ids[0]][0], where[ids[-1]][-1]
    assert pa == pb, "test marks stay on one page"
    return A.text_anchor(text, pa, a, b)


def glyph_set(where, ids):
    out = set()
    for wid in ids:
        for page, a, b in where[wid]:
            out.update((page, i) for i in range(a, b + 1))
    return out


def placed_set(res):
    out = set()
    for pl in res.places:
        out.update((pl["page"], i) for i in range(pl["first"], pl["last"] + 1))
    return out


def roundtrip(anchor):
    return json.loads(json.dumps(anchor))


# ------------------------------------------------------------------------------------ text
def test_same_version_places_every_mark_where_it_was():
    paras = prose(1)
    lays, where = typeset(paras)
    t = A.Text(lays)
    rnd = random.Random(5)
    for _ in range(40):
        i = rnd.randrange(len(paras))
        j = rnd.randrange(len(paras[i]) - 3)
        ids = [w for w, _ in paras[i][j:j + rnd.randint(1, 3)]]
        if len({where[x][0][0] for x in ids} | {where[x][-1][0] for x in ids}) > 1:
            continue
        an = roundtrip(mark(t, where, ids))
        res = A.resolve(an, text=t)
        assert res.status == "placed" and res.method == "same_text" and res.confidence == 1.0
        assert placed_set(res) == glyph_set(where, ids)


def test_whole_words_and_boxes():
    paras = [[(0, "The"), (1, "purchase"), (2, "price"), (3, "is"), (4, "$41.5m,"), (5, "payable"), (6, "at"), (7, "closing.")]]
    lays, where = typeset(paras)
    t = A.Text(lays)
    page, a, _ = where[1][0]
    an = A.text_anchor(t, page, a + 2, a + 3)              # two letters inside "purchase"
    assert an["quote"] == "purchase"
    an = A.text_anchor(t, page, where[2][0][2], where[4][0][1])   # last letter of price .. first of the figure
    assert an["quote"] == "price is $41.5m,"
    res = A.resolve(an, text=t)
    assert len(res.places) == 1 and len(res.places[0]["boxes"]) == 1      # one line, one box
    x, y, w, h = res.places[0]["boxes"][0]
    c0, c1 = lays[0][1]["chars"][where[2][0][1]], lays[0][1]["chars"][where[4][0][2]]
    assert x == c0[0] and abs((x + w) - (c1[0] + c1[2])) < 1e-4 and y == c0[1]


def test_box_on_page_gives_anchors_or_nothing():
    paras = [[(0, "Seller:"), (1, "Brightline"), (2, "Logistics"), (3, "LLC")]]
    lays, where = typeset(paras)
    t = A.Text(lays)
    ch = lays[0][1]["chars"]
    a, b = ch[where[1][0][1]], ch[where[2][0][2]]
    box = (a[0] - 0.001, a[1] - 0.001, b[0] + b[2] - a[0] + 0.002, a[3] + 0.002)
    found = A.anchors_in_box(t, 1, box)
    assert [x["quote"] for x in found] == ["Brightline Logistics"]
    assert A.anchors_in_box(t, 1, (0.5, 0.8, 0.1, 0.1)) == []          # nothing under it: the caller makes an area anchor
    assert A.anchors_in_box(t, 9, box) == []


def reflow_pair(seed, **new_style):
    paras = prose(seed)
    old_lays, old_where = typeset(paras)
    added = [[(10_000 + k, w) for k, w in enumerate("This paragraph was added at the top of the new version so that everything below moves down".split())]]
    new_lays, new_where = typeset(added + paras, **new_style)
    return paras, (old_lays, old_where), (new_lays, new_where)


@pytest.mark.parametrize("style", [
    {"width": 48},                                           # larger type: every line breaks elsewhere
    {"width": 48, "hyphenate": True},                        # words broken over lines with a hyphen
    {"width": 72, "lines": 30, "ligatures": True},           # ligature glyphs, other page breaks
    {"width": 55, "hyphenate": True, "ligatures": True},
])
def test_reflowed_versions_carry_every_mark_to_the_same_words(style):
    paras, (ol, ow), (nl, nw) = reflow_pair(2, **style)
    old, new = A.Text(ol), A.Text(nl)
    assert old.digest != new.digest or style.get("ligatures")
    rnd = random.Random(7)
    placed = ambiguous = 0
    for _ in range(60):
        i = rnd.randrange(len(paras))
        j = rnd.randrange(len(paras[i]) - 4)
        ids = [w for w, _ in paras[i][j:j + rnd.randint(2, 4)]]
        if len({p for x in ids for p, _, _ in ow[x]}) > 1:
            continue
        an = roundtrip(mark(old, ow, ids))
        res = A.resolve(an, text=new)
        if res.status == "placed":
            placed += 1
            assert placed_set(res) == glyph_set(nw, ids), (an["quote"], res.method)
        else:
            assert res.status == "ambiguous", (an["quote"], res.method)
            ambiguous += 1
    assert placed >= 50 and placed + ambiguous >= 55


def test_page_moves_and_page_order():
    paras = prose(3, 40)
    ol, ow = typeset(paras)
    old = A.Text(ol)
    # the new version: the last page first (an appendix moved to the front), pages renumbered
    order = [ol[-1][1]] + [lay for _, lay in ol[:-1]]
    nl = [(i + 1, lay) for i, lay in enumerate(order)]
    new = A.Text(nl)
    last_page = ol[-1][0]
    wid = next(w for w, spans in ow.items() if spans[0][0] == last_page and len(spans) == 1 and A.squeeze(dict(ol)[last_page]["text"][spans[0][1]:spans[0][2] + 1]).isalpha())
    ids = [wid, wid + 1, wid + 2]
    an = mark(old, ow, ids)
    res = A.resolve(an, text=new)
    assert res.status == "placed" and {pl["page"] for pl in res.places} == {1}


def test_case_whitespace_and_letter_spacing_drift():
    paras = [[(k, w) for k, w in enumerate("Schedule 4 Purchase Price Allocation between Falcon Holdings and the Sellers as agreed".split())],
             [(100 + k, w) for k, w in enumerate("The escrow amount of $12.5m is held by Northfield Trust for eighteen months".split())]]
    ol, ow = typeset(paras)
    old = A.Text(ol)
    an_head = mark(old, ow, [2, 3, 4])                 # "Purchase Price Allocation"
    an_body = mark(old, ow, [106, 107])                # "Northfield Trust"
    # new: the heading in capitals, the body letter-spaced, a non-breaking space and curly quote elsewhere
    nl, nw = typeset(paras, upper=set(range(0, 20)), spaced={106, 107}, width=40)
    nl[0][1]["text"] = nl[0][1]["text"].replace("'", "’")
    new = A.Text(nl)
    r1, r2 = A.resolve(an_head, text=new), A.resolve(an_body, text=new)
    assert r1.status == "placed" and placed_set(r1) == glyph_set(nw, [2, 3, 4])
    assert r2.status == "placed" and placed_set(r2) == glyph_set(nw, [106, 107])
    assert A.squeeze("PURCHASE  Price allo-cation") == A.squeeze("purchase price allocation")
    assert A.squeeze("ﬁnancing") == "financing"


def test_lost_when_the_words_changed():
    paras = prose(4)
    ol, ow = typeset(paras)
    old = A.Text(ol)
    wid = next(w for p in paras for w, x in p if x.startswith("$"))
    an = mark(old, ow, [wid])
    new_paras = [[(w, "$999.9bn" if w == wid else x) for w, x in p] for p in paras]
    new = A.Text(typeset(new_paras, width=50)[0])
    res = A.resolve(an, text=new)
    assert res.status == "lost" and res.method == "not_found" and not res.places


def test_part_of_a_word_is_not_a_match():
    paras = [[(0, "Art"), (1, "collection"), (2, "valued"), (3, "at"), (4, "cost")]]
    ol, ow = typeset(paras)
    an = mark(A.Text(ol), ow, [0])
    new = A.Text(typeset([[(0, "Start"), (1, "of"), (2, "the"), (3, "partnership")]])[0])
    assert A.resolve(an, text=new).status == "lost"


def test_one_candidate_with_changed_context_is_placed_tolerantly():
    paras = [[(k, w) for k, w in enumerate("The parties agree that Meridian Capital Partners will act as lead arranger for the facility".split())]]
    ol, ow = typeset(paras)
    an = mark(A.Text(ol), ow, [4, 5, 6])               # "Meridian Capital Partners"
    new_paras = [[(k + 50, w) for k, w in enumerate("It is now agreed by everyone that".split())] + [(4, "Meridian"), (5, "Capital"), (6, "Partners")] +
                 [(k + 80, w) for k, w in enumerate("shall arrange and underwrite the whole loan".split())]]
    nl, nw = typeset(new_paras)
    res = A.resolve(an, text=A.Text(nl))
    assert res.status == "placed" and res.method == "tolerant" and 0.5 <= res.confidence < 1.0
    assert placed_set(res) == glyph_set(nw, [4, 5, 6])


def test_short_phrase_twice_in_a_moved_paragraph_is_ambiguous():
    """The M3 prototype's one doubtful carry: a 5-character quote that occurs twice, inside a paragraph
    that moved, so neither occurrence keeps its context exactly. The prototype placed it (best context
    score 0.6 or more and 0.15 ahead); it must come back ambiguous."""
    head = "Fees. The arrangement fee payable on signing is"
    tail = "of the commitment and the agent fee is"
    old_txt = f"Introduction to the facility and its main terms. {head} 2.0% {tail} 1.5% per annum. Other terms apply."
    ol, ow = typeset([[(k, w) for k, w in enumerate(old_txt.split())]])
    old = A.Text(ol)
    k = old_txt.split().index("2.0%")
    an = mark(old, ow, [k])
    assert an["quote"] == "2.0%" and len(A.squeeze(an["quote"])) < A.MIN_UNIQUE
    # new: the paragraph moved to the end, its first sentence reworded; a second "2.0%" appears with the
    # old wording after it, so one candidate's context scores well above the other's
    new_txt = ("Other terms apply. A commitment fee of 2.0% of the commitment and the agent fee is charged quarterly. "
               "Introduction. Fees. The arrangement fee due when the agreement is signed is 2.0% of the total.")
    nl, _ = typeset([[(k, w) for k, w in enumerate(new_txt.split())]], width=45)
    new = A.Text(nl)
    res = A.resolve(an, text=new)
    assert res.status == "ambiguous" and res.method == "short_repeated"
    assert res.count == 2 and len(res.candidates) == 2 and not res.places
    # what the M3 rule would have done with the same candidates: placed on context score
    q, pre, suf = A.squeeze(an["quote"]), an["prefix"], an["suffix"]
    cands = A._find_all(new.sq, q)
    scores = sorted((A._score(new.sq, c, len(q), pre, suf) for c in cands), reverse=True)
    assert scores[0] >= 0.6 and scores[0] - scores[1] >= 0.15


def test_short_repeated_quote_with_one_side_unchanged_is_placed():
    old_txt = "The holdback is 5% of the price and is released after twelve months unless a claim is made. The deposit is 5% of nothing."
    ol, ow = typeset([[(k, w) for k, w in enumerate(old_txt.split())]])
    k = old_txt.split().index("5%")
    an = mark(A.Text(ol), ow, [k])
    new_txt = "Revised. The retention is 5% of the price and is released after twelve months unless a claim is made. A fee of 5% is due."
    nl, nw = typeset([[(i, w) for i, w in enumerate(new_txt.split())]], width=30)
    res = A.resolve(an, text=A.Text(nl))
    assert res.status == "placed" and res.method == "exact_side" and res.confidence == 0.85
    assert placed_set(res) == glyph_set(nw, [new_txt.split().index("5%")])


def test_a_twin_left_behind_is_not_taken_for_the_deleted_mark():
    """Measured on the live room's synthetic pairs: a figure row repeated in the old version (Jan and Feb
    alike); the new version changed Jan's row, so the one match left is Feb's. The M3 rule carried the Jan
    mark to Feb. With the quote seen twice in the old version, only unchanged context may place it."""
    rows = ["EBITDA", "Jan 2024 1,888,000 (1,205,000) 683,000 (325,000) 358,000",
            "Feb 2024 1,888,000 (1,205,000) 683,000 (325,000) 358,000", "Mar 2024 2,918,000 (1,862,000) 1,056,000"]
    ol, ow = typeset([[(k, w) for k, w in enumerate(" ".join(rows).split())]])
    old = A.Text(ol)
    words = " ".join(rows).split()
    k = words.index("683,000")
    an = mark(old, ow, [k, k + 1])
    assert an["seen"] == 2
    rows2 = list(rows)
    rows2[1] = "Jan 2024 5,675,011 (1,205,000) 1,076,011 (325,000) 751,011"
    nl, _ = typeset([[(i, w) for i, w in enumerate(" ".join(rows2).split())]], width=40)
    res = A.resolve(an, text=A.Text(nl))
    assert res.status == "ambiguous" and res.method == "repeated_in_old" and res.count == 1
    # the Feb mark keeps its context on one side and is carried
    an_feb = mark(old, ow, [words.index("683,000", k + 1)])
    res = A.resolve(an_feb, text=A.Text(nl))
    assert res.status == "placed" and res.method == "exact_side"


def test_repeated_boilerplate_is_ambiguous_unless_the_text_is_unchanged():
    clause = "Subject to clause 9 each party shall bear its own costs in connection with this Agreement and the Transaction Documents"
    words = f"Clause 7. {clause}. Clause 19. {clause}. End.".split()
    ol, ow = typeset([[(k, w) for k, w in enumerate(words)]])
    old = A.Text(ol)
    second = [i for i, w in enumerate(words) if w == "costs"][1]
    an = mark(old, ow, [second])
    assert an["count"] == 2 and an["occurrence"] == 1
    res = A.resolve(an, text=old)
    assert res.status == "placed" and res.method == "same_text" and placed_set(res) == glyph_set(ow, [second])
    nl, _ = typeset([[(k, w) for k, w in enumerate(words)]], width=33)    # same words, reflowed: the digest is the same
    assert A.Text(nl).digest == old.digest
    words2 = ["Preamble."] + words
    nl2, _ = typeset([[(k, w) for k, w in enumerate(words2)]], width=33)
    res2 = A.resolve(an, text=A.Text(nl2))
    assert res2.status == "ambiguous" and res2.method == "repeated_context" and res2.count == 2


def test_m3_style_synthetic_pairs_no_wrong_carry():
    """The M3 protocol on synthetic pairs: a paragraph added at the top, larger type (every line reflows),
    words replaced, a sentence deleted; 20 seeded marks of 1 to 4 words per pair. No mark may be carried to
    the wrong words, and nearly every mark whose words survived is carried."""
    tot = surv = right = wrong = 0
    for seed in range(6):
        paras = prose(100 + seed, 25)
        rnd = random.Random(seed)
        new_paras = [list(p) for p in paras]
        for _ in range(3):
            i = rnd.randrange(len(new_paras))
            j = rnd.randrange(len(new_paras[i]))
            wid, _ = new_paras[i][j]
            new_paras[i][j] = (-1 - wid, rnd.choice(["Northfield", "amended", "Delta", "revised", "Quarry", "interim"]))
        i = rnd.randrange(len(new_paras))
        a = rnd.randrange(max(1, len(new_paras[i]) - 12))
        del new_paras[i][a:a + 10]
        added = [[(50_000 + k, w) for k, w in enumerate("This paragraph was added at the top of the new version so that everything below moves down".split())]]
        ol, ow = typeset(paras, width=70)
        nl, nw = typeset(added + new_paras, width=56, hyphenate=bool(seed % 2), ligatures=seed >= 3)
        old, new = A.Text(ol), A.Text(nl)
        all_ids = [w for p in paras for w, _ in p]
        marks = 0
        while marks < 20:
            k = rnd.randrange(len(all_ids) - 4)
            ids = all_ids[k:k + rnd.choice([1, 1, 2, 3, 4])]
            if len({p for x in ids for p, _, _ in ow[x]}) > 1:
                continue
            marks += 1
            tot += 1
            res = A.resolve(mark(old, ow, ids), text=new)
            alive = all(x in nw for x in ids) and _contiguous(new_paras, ids)
            surv += alive
            if res.status == "placed":
                if alive and placed_set(res) == glyph_set(nw, ids):
                    right += 1
                else:
                    wrong += 1
    print(f"\nM3-style synthetic pairs: {tot} marks, {surv} whose words survived, {right} carried right, {wrong} wrong")
    assert wrong == 0
    assert right / surv >= 0.85, (right, surv, tot)


def _contiguous(paras, ids):
    flat = [w for p in paras for w, _ in p]
    try:
        k = flat.index(ids[0])
    except ValueError:
        return False
    return flat[k:k + len(ids)] == list(ids)


# ------------------------------------------------------------------------------------ rules
def test_rule_every_occurrence_through_drift():
    words = ("Falcon owns the target. FALCON's lenders and Falcon-owned entities report to falcon. "
             "Falconer is someone else. The Falcons signed.").split()
    lays, where = typeset([[(k, w) for k, w in enumerate(words)]], width=22, hyphenate=True)
    t = A.Text(lays)
    res = A.resolve(A.rule_anchor("Falcon"), text=t)
    assert res.status == "placed" and res.count == 5          # Falcon, FALCON's, Falcon(-owned), falcon., Falcons; not Falconer
    shown = sorted(A.squeeze(dict(lays)[pl["page"]]["text"][pl["first"]:pl["last"] + 1]) for pl in res.places)
    assert all(s.startswith("falcon") and not s.startswith("falconer") for s in shown)
    assert A.resolve(A.rule_anchor("Falcon", case=True), text=t).count == 3     # Falcon, Falcon(-owned), Falcons
    assert A.resolve(A.rule_anchor("Falcon", whole_word=False), text=t).count == 6
    assert A.resolve(A.rule_anchor("Osprey"), text=t).places == []


def test_rule_across_a_hyphenated_line_break_and_ligatures():
    words = "The counterparty is Hollingsworthshire Infrastructure Financing Limited and its affiliates".split()
    lays, _ = typeset([[(k, w) for k, w in enumerate(words)]], width=30, hyphenate=True, ligatures=True)
    assert "-" in dict(lays)[1]["text"] and "ﬁ" in dict(lays)[1]["text"].lower() + "ﬁ"
    t = A.Text(lays)
    for term in ("Hollingsworthshire", "Infrastructure Financing", "infrastructure-financing"):
        assert A.resolve(A.rule_anchor(term), text=t).count == 1, term


def test_rule_pattern_keeps_hyphens_and_case():
    words = "SSN 123-45-6789 and ref AB-12 and 123 45 6789".split()
    t = A.Text(typeset([[(k, w) for k, w in enumerate(words)]])[0])
    assert A.resolve(A.rule_anchor(pattern=r"\b\d{3}-\d{2}-\d{4}\b"), text=t).count == 1
    assert A.resolve(A.rule_anchor(pattern=r"\bab-\d+", case=True), text=t).count == 0
    assert A.resolve(A.rule_anchor(pattern=r"\bab-\d+"), text=t).count == 1
    with pytest.raises(ValueError):
        A.rule_anchor()
    with pytest.raises(ValueError):
        A.rule_anchor("x", pattern="y")


# ------------------------------------------------------------------------------------ area
def picture(seed, w=120, h=80):
    rnd = random.Random(seed)
    px = bytearray([255]) * (w * h)
    for _ in range(12):
        x0, y0 = rnd.randrange(w - 20), rnd.randrange(h - 20)
        v = rnd.randrange(0, 200)
        for y in range(y0, y0 + rnd.randrange(5, 20)):
            for x in range(x0, x0 + rnd.randrange(5, 20)):
                px[y * w + x] = v
    return (w, h, bytes(px))


def blank(w=120, h=80):
    return (w, h, bytes([255]) * (w * h))


def noisy(g, amount=6, seed=0):
    w, h, px = g
    rnd = random.Random(seed)
    return (w, h, bytes(max(0, min(255, v + rnd.randint(-amount, amount))) for v in px))


def test_area_same_page_moved_page_changed_and_repeated():
    logo, chart, other = picture(1), picture(2), picture(3)
    rect = (0.1, 0.2, 0.3, 0.2)
    an = roundtrip(A.area_anchor(4, rect, chart))
    assert not an["blank"] and len(an["thumb"]) < 400
    region = A.area_region(an)
    assert region[0] < rect[0] and region[2] > rect[2]

    def version(pages):
        return lambda p, r: noisy(pages[p], seed=p) if p in pages else None

    res = A.resolve(an, pages=[1, 2, 3, 4], region=version({1: other, 2: other, 3: other, 4: chart}))
    assert (res.status, res.method, res.confidence) == ("placed", "same_page", 1.0) and res.places[0]["page"] == 4
    res = A.resolve(an, pages=[1, 2, 3, 4, 5], region=version({1: other, 2: other, 3: other, 4: other, 5: chart}))
    assert (res.status, res.method) == ("placed", "moved_page") and res.places[0]["page"] == 5
    assert res.places[0]["boxes"] == [list(rect)]
    res = A.resolve(an, pages=[1, 2, 3, 4], region=version({1: other, 2: other, 3: other, 4: logo}))
    assert (res.status, res.method) == ("lost", "pixels_changed")
    res = A.resolve(an, pages=[1, 2, 3, 4], region=version({1: chart, 2: other, 3: chart, 4: logo}))
    assert res.status == "ambiguous" and res.count == 2 and [c["places"][0]["page"] for c in res.candidates] == [1, 3]


def test_area_blank_only_on_its_own_page():
    an = A.area_anchor(2, (0.5, 0.5, 0.1, 0.1), blank())
    assert an["blank"]
    assert A.resolve(an, pages=[1, 2], region=lambda p, r: blank()).places[0]["page"] == 2
    res = A.resolve(an, pages=[1, 2, 3], region=lambda p, r: blank() if p != 2 else picture(9))
    assert res.status == "lost" and res.method == "blank_changed"


def test_thumb_is_stable_and_small():
    g = picture(4, 640, 480)
    t = A.thumb(g)
    assert len(t) == A.THUMB * A.THUMB and A.thumb(g) == t
    assert A.same_pixels(t, A.thumb(noisy(g, 10)))
    with pytest.raises(ValueError):
        A.thumb((10, 10, b"\x00" * 5))


# ------------------------------------------------------------------------------------ cells
def workbook(rows, name="P&L", extra=()):
    """sheetlayout's shape from a list of rows of text."""
    cells = [[r, c, 0, t] for r, row in enumerate(rows) for c, t in enumerate(row) if t != ""]
    return {"v": 1, "sheets": [{"name": name, "cells": cells}] + list(extra)}


PNL = [["Income statement", "", "", ""],
       ["", "FY2024", "FY2025", "FY2026"],
       ["Revenue", "41,200", "45,900", "52,100"],
       ["Cost of sales", "(22,100)", "(24,000)", "(26,300)"],
       ["Gross profit", "19,100", "21,900", "25,800"],
       ["CEO salary", "450", "475", "500"],
       ["Net income", "8,100", "9,300", "11,000"]]


def test_cells_same_sheet_and_moved_by_an_inserted_row_and_column():
    g = A.Grid(workbook(PNL))
    an = roundtrip(A.cells_anchor(g, "P&L", 5, 1, 5, 3))          # the CEO salary row
    assert an["rows"] == ["ceo salary"] and an["cols"] == ["fy2024", "fy2025", "fy2026"]
    res = A.resolve(an, grid=g)
    assert (res.status, res.method) == ("placed", "same_sheet") and res.places == [{"sheet": "P&L", "range": [5, 1, 5, 3]}]
    moved = [r[:1] + ["note"] + r[1:] for r in PNL]
    moved.insert(3, ["Other income", "", "1", "2", "3"])
    res = A.resolve(an, grid=A.Grid(workbook(moved)))
    assert (res.status, res.method, res.confidence) == ("placed", "moved", 0.95)
    assert res.places == [{"sheet": "P&L", "range": [6, 2, 6, 4]}]


def test_cells_value_changed_carried_by_labels():
    g = A.Grid(workbook(PNL))
    an = A.cells_anchor(g, "P&L", 5, 2, 5, 2)                     # CEO salary FY2025
    new = [list(r) for r in PNL]
    new[5][2] = "490"
    new.insert(2, ["Units", "1", "2", "3"])
    res = A.resolve(an, grid=A.Grid(workbook(new)))
    assert (res.status, res.method, res.changed) == ("placed", "labels", True)
    assert res.places == [{"sheet": "P&L", "range": [6, 2, 6, 2]}]


def test_cells_repeated_without_labels_is_ambiguous_and_gone_is_lost():
    rows = [["1", "0", "0"], ["0", "1", "0"], ["0", "0", "1"]]
    g = A.Grid(workbook(rows, name="M"))
    an = A.cells_anchor(g, "M", 0, 1, 0, 1)                       # a "0" with nothing to name it
    rows2 = [["x", "x", "x"]] + rows
    res = A.resolve(an, grid=A.Grid(workbook(rows2, name="M")))
    assert res.status == "ambiguous" and res.count >= 2
    an2 = A.cells_anchor(A.Grid(workbook(PNL)), "P&L", 5, 0, 5, 3)
    gone = [r for r in PNL if r[0] != "CEO salary"]
    assert A.resolve(an2, grid=A.Grid(workbook(gone))).status == "lost"


def test_cells_sheet_renamed_and_copied():
    g = A.Grid(workbook(PNL))
    an = A.cells_anchor(g, "P&L", 5, 1, 5, 3)
    renamed = A.Grid(workbook(PNL, name="Income"))
    res = A.resolve(an, grid=renamed)
    assert res.status == "placed" and res.method == "exact_other_sheet" and res.places[0]["sheet"] == "Income"
    two = workbook(PNL, name="Income", extra=[{"name": "Income (2)", "cells": workbook(PNL)["sheets"][0]["cells"]}])
    assert A.resolve(an, grid=A.Grid(two)).status == "ambiguous"


def test_cells_large_range_keeps_a_digest_only():
    rows = [[f"r{r}c{c}" for c in range(30)] for r in range(30)]
    g = A.Grid(workbook(rows, name="Big"))
    an = A.cells_anchor(g, "Big", 0, 0, 29, 29)
    assert "cells" not in an and an["digest"]
    shifted = [["header"] * 30] + rows
    res = A.resolve(an, grid=A.Grid(workbook(shifted, name="Big")))
    assert res.status == "placed" and res.places[0]["range"] == [1, 0, 30, 29]


def test_rule_on_cells():
    g = A.Grid(workbook(PNL + [["Paid to Falcon-Holdings", "", "", ""], ["Falconer fees", "", "", ""]]))
    res = A.resolve(A.rule_anchor("Falcon Holdings"), grid=g)
    assert res.count == 1 and res.places == [{"sheet": "P&L", "range": [7, 0, 7, 0]}]
    assert A.resolve(A.rule_anchor(pattern=r"\(\d+,\d+\)"), grid=g).count == 3


# ------------------------------------------------------------------------------------ the door
def test_resolve_refuses_what_it_cannot_do():
    with pytest.raises(ValueError):
        A.resolve({"kind": "text", "quote": "x"})
    with pytest.raises(ValueError):
        A.resolve({"kind": "bogus"})
    with pytest.raises(ValueError):
        A.resolve({"kind": "text", "v": A.VERSION + 1, "quote": "x"}, text=A.Text([]))
    assert A.resolve({"kind": "text", "quote": "x", "prefix": "", "suffix": ""}, text=A.Text([])).status == "lost"
    assert A.Text([]).sq == ""


# ------------------------------------------------------------------------------------ determinism
_DET = r"""
import json, random, sys
sys.path.insert(0, sys.argv[1]); sys.path.insert(0, sys.argv[2])
import test_anchors as T
from dataroom import anchors as A
paras, (ol, ow), (nl, nw) = T.reflow_pair(9, width=50, hyphenate=True, ligatures=True)
old, new = A.Text(ol), A.Text(nl)
rnd = random.Random(3)
out = []
for _ in range(80):
    i = rnd.randrange(len(paras)); j = rnd.randrange(len(paras[i]) - 4)
    ids = [w for w, _ in paras[i][j:j + rnd.randint(1, 4)]]
    if len({p for x in ids for p, _, _ in ow[x]}) > 1:
        continue
    an = T.mark(old, ow, ids)
    out.append([an, A.resolve(an, text=new).as_json()])
for term in ("Falcon", "the", "fee"):
    out.append(A.resolve(A.rule_anchor(term), text=new).as_json())
g = A.Grid(T.workbook(T.PNL)); out.append(A.resolve(A.cells_anchor(g, "P&L", 5, 1, 5, 3), grid=g).as_json())
print(json.dumps(out, sort_keys=True))
"""


def test_deterministic_across_processes_and_hash_seeds():
    here = Path(__file__).parent
    runs = []
    for seed in ("0", "1", "12345"):
        env = dict(os.environ, PYTHONHASHSEED=seed)
        p = subprocess.run([sys.executable, "-c", _DET, str(here.parent), str(here)], capture_output=True, text=True, env=env, timeout=300)
        assert p.returncode == 0, p.stderr[-2000:]
        runs.append(p.stdout)
    assert runs[0] == runs[1] == runs[2] and len(json.loads(runs[0])) > 50


# ------------------------------------------------------------------------------------ speed
def test_benchmark_100_pages_well_under_10_ms_a_mark():
    paras = prose(77, 950)                               # about 100 pages of 40 lines of 80 characters
    ol, ow = typeset(paras, width=90, lines=40)
    old = A.Text(ol)
    added = [[(90_000 + k, w) for k, w in enumerate("A new opening paragraph moves every page".split())]]
    nl = typeset(added + paras, width=80, lines=40, hyphenate=True, ligatures=True)[0]
    t0 = time.perf_counter()
    new = A.Text(nl)
    build = time.perf_counter() - t0
    pages = len(new.pages)
    assert pages >= 100
    rnd = random.Random(1)
    marks = []
    all_ids = [w for p in paras for w, _ in p]
    while len(marks) < 300:
        k = rnd.randrange(len(all_ids) - 4)
        ids = all_ids[k:k + rnd.choice([1, 1, 2, 3, 4])]
        if len({p for x in ids for p, _, _ in ow[x]}) == 1:
            marks.append(mark(old, ow, ids))
    t0 = time.perf_counter()
    outcomes: dict = {}
    for an in marks:
        r = A.resolve(an, text=new)
        outcomes[r.status] = outcomes.get(r.status, 0) + 1
    per = (time.perf_counter() - t0) / len(marks) * 1000
    # the slow paths: context changed round every mark, so nothing matches exactly and candidates are scored
    hard = []
    for an in marks:
        h = dict(an, doc="", prefix="zz" + an["prefix"][2:-6] + "qqqqqq", suffix="xx" + an["suffix"][2:-6] + "wwwwww")
        hard.append(h)
    slow = []
    hard_out: dict = {}
    for an in hard:
        best = None
        for _ in range(3):                               # best of three per mark: the time the work takes, not the scheduler's
            t1 = time.perf_counter()
            r = A.resolve(an, text=new)
            took = (time.perf_counter() - t1) * 1000
            best = took if best is None else min(best, took)
        slow.append(best)
        hard_out[r.method] = hard_out.get(r.method, 0) + 1
    slow.sort()
    t0 = time.perf_counter()
    for term in ("Falcon", "fee", "the"):
        A.resolve(A.rule_anchor(term), text=new)
    rules = (time.perf_counter() - t0) / 3 * 1000
    print(f"\nanchors benchmark: {pages} pages, {len(new.sq)} chars; Text built in {build * 1000:.0f} ms; "
          f"{per:.3f} ms per text mark (mean of {len(marks)}: {outcomes}); context changed (best of 3 per mark): mean {sum(slow) / len(slow):.3f} ms, "
          f"p99 {slow[int(len(slow) * 0.99)]:.3f} ms, max {slow[-1]:.3f} ms ({hard_out}); {rules:.1f} ms per rule")
    assert sum(slow) / len(slow) < 10 / 4 and slow[-1] < 10
    assert per < 10 / 4, per                             # well under 10 ms: a quarter of it, with room for a slower machine
