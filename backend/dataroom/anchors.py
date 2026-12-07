"""Anchors: a redaction or an edit tied to what it covered, not to where it was, so it can be carried
to a new version of the file (plan sections 2.3, 5.1 and 8.3).

Pure: no database, no PDF library, no file is opened here. Pages come in as the layouts
`redact.text_layout` already makes ({"text": "...", "chars": [[x, y, w, h, line, gap], ...]}, boxes as
fractions of the shown page), sheets as the layout `sheetlayout` makes ({"sheets": [{"name", "cells":
[[row, col, style, text], ...]}]}), and pictures as grey pixels the caller drew ((width, height, bytes)).

Four kinds of anchor, each a small dict that is stored as it is (jsonb) and never changes:

- text   the quoted words (whole words), 32 characters of context before and after, which of the
         context-and-quote matches it was, and a digest of the whole text it was made on.
- area   a page region (fractions) with no text under it, and a 16 x 16 grey thumbnail of the pixels
         under it plus a margin.
- cells  a sheet and a cell range, the cells' text, and the labels that name the range (the row
         label to its left, the column heading above).
- rule   a term ("every Falcon") or a pattern, run again in full on every version.

Resolving an anchor on a version gives a `Resolution` with one of three outcomes:

- placed     where it is now (`places`), how it was found (`method`) and how sure (`confidence`).
- ambiguous  several places fit and nothing tells them apart (`candidates`). Never guessed: a person
             chooses. One weak candidate is also ambiguous rather than placed (see `resolve_text`).
- lost       nothing fits: the text or the pixels under the mark are no longer there.

Text is compared after normalising both sides the same way: Unicode compatibility forms (so the
ligature "fi" glyph is "fi"), curly quotes as straight ones, case folded, every hyphen and dash and
every space ignored, and a word broken over a line with a hyphen joined. So line breaks, page moves,
hyphenation, ligatures, whitespace and case may all change between versions; the letters, digits and
other punctuation of the quote may not. Everything is deterministic: no randomness, no hash ordering,
ties broken by position.
"""
from __future__ import annotations

import base64
import bisect
import difflib
import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Callable, Iterable, Sequence

from . import saferegex

VERSION = 1          # of the normalisation and the anchor format; stored in every anchor
CTX = 32             # characters of context kept each side of a quote (normalised characters)
MIN_UNIQUE = 10      # a quote shorter than this (normalised) is never placed by fuzzy context when it occurs more than once
SIDE_EXACT = 24      # an unchanged run of context this long on one side is evidence, not a guess
TOLERANT_MIN = 0.6   # best context score needed to place one of several candidates
TOLERANT_LEAD = 0.15  # and its lead over the next one
SINGLE_MIN = 0.3     # one candidate with a quote shorter than MIN_UNIQUE needs at least this much context
MAX_SCORED = 64      # candidates scored in full; above this only those with an exact edge are scored
MAX_LISTED = 20      # candidates listed in an ambiguous result
THUMB = 16           # area anchors: thumbnail side in cells
AREA_MAX = 24        # area anchors: largest difference of one thumbnail cell (0..255) still "unchanged"
AREA_MEAN = 3.0      # and the largest mean difference
MAX_CELLS = 400      # cells anchors: cells whose text is kept; a larger range keeps a digest only

_HYPHENS = frozenset("-­‐‑‒–—―−⁃﹣－\x02")
_PUNCT = {"‘": "'", "’": "'", "‚": "'", "‛": "'", "′": "'", "´": "'",
          "“": '"', "”": '"', "„": '"', "‟": '"', "″": '"', "«": '"', "»": '"'}
_disp_cache: dict[str, str] = {}


def _disp(ch: str) -> str:
    """One character as shown, normalised: compatibility form, straight quotes, "-" for every hyphen and
    dash, " " for every space. Case is kept (patterns may need it)."""
    d = _disp_cache.get(ch)
    if d is None:
        if ch in _HYPHENS:
            d = "-"
        elif ch.isspace() or ch in "\x00﻿￾":
            d = " "
        else:
            d = unicodedata.normalize("NFKC", _PUNCT.get(ch, ch))
            d = "".join("-" if x in _HYPHENS else (" " if x.isspace() else _PUNCT.get(x, x)) for x in d)
        _disp_cache[ch] = d
    return d


def squeeze(s: str) -> str:
    """Plain text as anchors compare it: normalised, case folded, no spaces, no hyphens or dashes."""
    out = []
    for ch in s:
        for d in _disp(ch):
            if d != " " and d != "-":
                out.append(d.casefold())
    return "".join(out)


def _digest(s: str) -> str:
    return hashlib.blake2b(s.encode("utf-8", "surrogatepass"), digest_size=12).hexdigest()


def _sim(a: str, b: str) -> float:
    if not a and not b:
        return 1.0
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


@dataclass
class Resolution:
    status: str                                    # placed | ambiguous | lost
    method: str = ""                               # how it was found, or why not
    confidence: float = 0.0
    places: list[dict] = field(default_factory=list)
    candidates: list[dict] = field(default_factory=list)
    count: int = 0                                 # candidates found (may be more than listed)
    changed: bool = False                          # cells: placed by labels, the cells' text changed

    def as_json(self) -> dict:
        out = {"status": self.status, "method": self.method, "confidence": round(self.confidence, 3)}
        if self.places:
            out["places"] = self.places
        if self.candidates:
            out["candidates"] = self.candidates
        if self.count:
            out["count"] = self.count
        if self.changed:
            out["changed"] = True
        return out


# ===================================================================================== text
class Text:
    """A version's text from its page layouts, normalised once so every mark resolves against it fast.

    Three views of the same characters, each mapping back to the one before:
    `disp` (normalised as shown, single spaces, a word hyphenated over a line joined) -> glyphs,
    `key` (case folded, hyphens and dashes as spaces; the same length as disp unless a character folds to
    several) -> disp, `sq` (key without spaces) -> key.
    A glyph is (page, index into that page's layout chars)."""

    def __init__(self, layouts: Iterable[tuple[int, dict]]):
        self.pages: list[int] = []
        self.offsets: list[int] = []               # first glyph id of each page
        self.boxes: list[list] = []                # per glyph: [x, y, w, h, line, gap]
        disp: list[str] = []
        dsrc: list[int] = []
        g0 = 0
        for page_no, lay in layouts:
            text, chars = lay.get("text", ""), lay.get("chars", [])
            n = min(len(text), len(chars))
            self.pages.append(int(page_no))
            self.offsets.append(g0)
            self.boxes.extend(chars[:n])
            join = False                           # the last glyph was a hyphen that ends its line: no space before the next
            for i in range(n):
                c = chars[i]
                d = _disp(text[i])
                sep = i == 0 or bool(c[5]) or c[4] != chars[i - 1][4]
                if sep and not join and disp and disp[-1] != " ":
                    disp.append(" ")
                    dsrc.append(-1)
                join = False
                if d == "-" and i + 1 < n and chars[i + 1][4] != c[4] and text[i + 1].isalpha() and i > 0 and text[i - 1].isalpha() \
                        and chars[i - 1][4] == c[4]:
                    join = True                    # "pro-" at the end of a line, "cessing" on the next: one word
                    continue
                for x in d:
                    if x == " ":
                        if disp and disp[-1] != " ":
                            disp.append(" ")
                            dsrc.append(-1)
                    else:
                        disp.append(x)
                        dsrc.append(g0 + i)
            g0 += n
        while disp and disp[-1] == " ":
            disp.pop()
            dsrc.pop()
        self.disp = "".join(disp)
        self.dsrc = dsrc
        folded = self.disp.casefold()
        if len(folded) == len(self.disp):          # the usual case: one character each, positions line up
            self.key = folded.replace("-", " ")
            self.kdsp = range(len(self.key))
        else:                                      # a character that folds to several ("ß" to "ss")
            key: list[str] = []
            kdsp: list[int] = []
            for j, ch in enumerate(self.disp):
                for x in (" " if ch == "-" else ch.casefold()):
                    key.append(x)
                    kdsp.append(j)
            self.key = "".join(key)
            self.kdsp = kdsp
        self.sq = self.key.replace(" ", "")
        self.sqk = [j for j, ch in enumerate(self.key) if ch != " "]
        self.digest = _digest(self.sq)
        self._dpos: list[int] = []
        self._dkeys: list[int] | None = None

    # ---------------------------------------------------------------- mapping back to glyphs
    def glyph(self, page: int, index: int) -> int:
        p = self.pages.index(page)
        return self.offsets[p] + index

    def page_of(self, g: int) -> tuple[int, int]:
        p = bisect.bisect_right(self.offsets, g) - 1
        return self.pages[p], g - self.offsets[p]

    def _sq_glyphs(self, s: int, e: int) -> tuple[int, int]:
        """The first and last glyph under squeezed characters s..e-1."""
        lo = self.dsrc[self.kdsp[self.sqk[s]]]
        hi = self.dsrc[self.kdsp[self.sqk[e - 1]]]
        return lo, hi

    def places(self, g_first: int, g_last: int) -> list[dict]:
        """Glyphs g_first..g_last as places: per page the first and last char index and one box per line."""
        out: list[dict] = []
        g = g_first
        while g <= g_last:
            page, i = self.page_of(g)
            p = self.pages.index(page)
            end = self.offsets[p + 1] - 1 if p + 1 < len(self.offsets) else len(self.boxes) - 1
            last = min(end, g_last)
            lines: dict[int, list[float]] = {}
            order: list[int] = []
            for k in range(g, last + 1):
                x, y, w, h, line = self.boxes[k][:5]
                r = lines.get(line)
                if r is None:
                    lines[line] = [x, y, x + w, y + h]
                    order.append(line)
                else:
                    r[0], r[1], r[2], r[3] = min(r[0], x), min(r[1], y), max(r[2], x + w), max(r[3], y + h)
            boxes = [[round(r[0], 5), round(r[1], 5), round(r[2] - r[0], 5), round(r[3] - r[1], 5)] for r in (lines[ln] for ln in order)]
            out.append({"page": page, "first": i, "last": last - self.offsets[p], "boxes": boxes})
            g = last + 1
        return out

    def _place_sq(self, s: int, e: int) -> list[dict]:
        lo, hi = self._sq_glyphs(s, e)
        return self.places(lo, hi)

    # ---------------------------------------------------------------- from glyphs to text
    def _disp_of_glyphs(self, g0: int, g1: int) -> list[int]:
        """Disp positions made by glyphs g0..g1 (dsrc only grows, apart from the -1 of spaces)."""
        if self._dkeys is None:
            self._dpos = [j for j, g in enumerate(self.dsrc) if g >= 0]
            self._dkeys = [self.dsrc[j] for j in self._dpos]
        lo, hi = bisect.bisect_left(self._dkeys, g0), bisect.bisect_right(self._dkeys, g1)
        return self._dpos[lo:hi]

    def words_at(self, page: int, first: int, last: int) -> tuple[int, int] | None:
        """The disp span of every word that glyphs first..last on the page touch, whole."""
        if page not in self.pages:
            return None
        ds = self._disp_of_glyphs(self.glyph(page, first), self.glyph(page, last))
        if not ds:
            return None
        a, b = ds[0], ds[-1] + 1
        while a > 0 and self.disp[a - 1] != " ":
            a -= 1
        while b < len(self.disp) and self.disp[b] != " ":
            b += 1
        return a, b

    def sq_span(self, a: int, b: int) -> tuple[int, int] | None:
        """Squeezed span of disp span a..b-1."""
        k0, k1 = bisect.bisect_left(self.kdsp, a), bisect.bisect_left(self.kdsp, b)
        if k1 <= k0:
            return None
        s = bisect.bisect_left(self.sqk, k0)
        e = bisect.bisect_right(self.sqk, k1 - 1)
        return (s, e) if e > s else None


def text_anchor(text: Text, page: int, first: int, last: int) -> dict | None:
    """The anchor of a selection: glyphs first..last (indexes into the page layout's chars) on a page.
    Any word touched is taken whole. None when there is nothing to quote (the caller makes an area anchor)."""
    w = text.words_at(page, first, last)
    if w is None:
        return None
    sp = text.sq_span(*w)
    if sp is None:
        return None
    s, e = sp
    quote = text.disp[w[0]:w[1]]
    full = text.sq[max(0, s - CTX):e + CTX]
    pre, suf = text.sq[max(0, s - CTX):s], text.sq[e:e + CTX]
    occ, count, at = 0, 0, text.sq.find(full)
    while at != -1:
        if at + len(pre) < s:
            occ += 1
        count += 1
        at = text.sq.find(full, at + 1)
    q = text.sq[s:e]
    seen = sum(1 for c in _find_all(text.sq, q, 1000) if _bounded(text, c, c + len(q)))
    return {"kind": "text", "v": VERSION, "quote": quote, "prefix": pre, "suffix": suf,
            "occurrence": occ, "count": count, "seen": seen, "page": page, "at": s, "doc": text.digest}


def anchors_in_box(text: Text, page: int, box: Sequence[float]) -> list[dict]:
    """Text anchors for a box drawn on the page (fractions x, y, w, h): every glyph whose centre is in
    the box, one anchor per run of glyphs that follow each other in reading order. Empty: no text under it."""
    if page not in text.pages:
        return []
    p = text.pages.index(page)
    lo = text.offsets[p]
    hi = text.offsets[p + 1] if p + 1 < len(text.offsets) else len(text.boxes)
    x0, y0, x1, y1 = box[0], box[1], box[0] + box[2], box[1] + box[3]
    hits = [g - lo for g in range(lo, hi)
            if x0 <= text.boxes[g][0] + text.boxes[g][2] / 2 <= x1 and y0 <= text.boxes[g][1] + text.boxes[g][3] / 2 <= y1]
    runs: list[list[int]] = []
    for i in hits:
        if runs and i == runs[-1][1] + 1:
            runs[-1][1] = i
        else:
            runs.append([i, i])
    out = []
    for a, b in runs:
        an = text_anchor(text, page, a, b)
        if an is not None and an not in out:
            out.append(an)
    return out


def _bounded(text: Text, s: int, e: int) -> bool:
    """A squeezed match s..e-1 starts and ends on word edges in the version's text."""
    k0, k1 = text.sqk[s], text.sqk[e - 1]
    if text.key[k0].isalnum() and k0 > 0 and text.key[k0 - 1].isalnum():
        return False
    if text.key[k1].isalnum() and k1 + 1 < len(text.key) and text.key[k1 + 1].isalnum():
        return False
    return True


def _find_all(hay: str, needle: str, limit: int = 1_000_000) -> list[int]:
    out, at = [], hay.find(needle)
    while at != -1 and len(out) < limit:
        out.append(at)
        at = hay.find(needle, at + 1)
    return out


def resolve_text(anchor: dict, text: Text) -> Resolution:
    """Find a text anchor in a version.

    1. Same text as the anchor was made on: the same place.
    2. Context, quote and context found exactly: placed if once, ambiguous if more than once.
    3. Otherwise the quote (on word edges) with its context scored by similarity. None -> lost.
       - The quote was in the old version once and is in the new one once: placed (a quote shorter than
         MIN_UNIQUE needs SINGLE_MIN of context, else ambiguous).
       - The quote was in the old version more than once (`seen`): the one left in the new version may be
         another of them (ours deleted, a twin kept), so it is placed only on an unchanged run of SIDE_EXACT
         context that no other candidate has. Else ambiguous.
       - Once in the old version, several times in the new one: placed on an unchanged run of context as
         above, or, for a quote of MIN_UNIQUE or more, when the best scores TOLERANT_MIN and leads the next
         by TOLERANT_LEAD. A short quote is never placed on fuzzy context when it occurs more than once."""
    q = squeeze(anchor["quote"])
    pre, suf = anchor.get("prefix", ""), anchor.get("suffix", "")
    if not q:
        return Resolution("lost", "empty")
    sq = text.sq
    at = anchor.get("at")
    if anchor.get("doc") == text.digest and isinstance(at, int) and sq[at:at + len(q)] == q:
        return Resolution("placed", "same_text", 1.0, text._place_sq(at, at + len(q)))
    full = _find_all(sq, pre + q + suf, MAX_LISTED + 1)
    if len(full) == 1:
        s = full[0] + len(pre)
        return Resolution("placed", "exact", 1.0, text._place_sq(s, s + len(q)))
    if len(full) > 1:
        return _ambiguous(text, [f + len(pre) for f in full], len(q), "repeated_context", len(_find_all(sq, pre + q + suf)))
    cands = [c for c in _find_all(sq, q) if _bounded(text, c, c + len(q))]
    if not cands:
        return Resolution("lost", "not_found")
    seen = int(anchor.get("seen", 1))
    if (len(cands) > 1 and len(q) < MIN_UNIQUE) or seen > 1:
        sided = [c for c in cands if _exact_side(sq, c, len(q), pre, suf)]
        if len(sided) == 1:
            s = sided[0]
            return Resolution("placed", "exact_side", 0.85, text._place_sq(s, s + len(q)), count=len(cands))
        return _ambiguous(text, cands, len(q), "repeated_in_old" if seen > 1 else "short_repeated", len(cands))
    if len(cands) > MAX_SCORED:
        edge = [c for c in cands if (pre and sq[c - 4:c] == pre[-4:]) or (suf and sq[c + len(q):c + len(q) + 4] == suf[:4])]
        if not edge or len(edge) > MAX_SCORED:
            return _ambiguous(text, cands, len(q), "too_many", len(cands))
        scored_from = edge
    else:
        scored_from = cands
    scored = sorted(((_score(sq, c, len(q), pre, suf), -c) for c in scored_from), reverse=True)
    best, c0 = scored[0][0], -scored[0][1]
    if len(cands) == 1:
        if len(q) < MIN_UNIQUE and best < SINGLE_MIN:
            return _ambiguous(text, cands, len(q), "weak_context", 1)
        return Resolution("placed", "tolerant", round(0.5 + 0.45 * best, 3), text._place_sq(c0, c0 + len(q)), count=1)
    sided = [c for c in scored_from if _exact_side(sq, c, len(q), pre, suf)]
    if len(sided) == 1:
        s = sided[0]
        return Resolution("placed", "exact_side", 0.85, text._place_sq(s, s + len(q)), count=len(cands))
    second = scored[1][0] if len(scored) > 1 else 0.0
    if best >= TOLERANT_MIN and best - second >= TOLERANT_LEAD:
        return Resolution("placed", "tolerant", round(0.5 + 0.45 * best * min(1.0, (best - second) / 0.3), 3),
                          text._place_sq(c0, c0 + len(q)), count=len(cands))
    return _ambiguous(text, [-x[1] for x in scored], len(q), "close_scores", len(cands))


def _exact_side(sq: str, c: int, n: int, pre: str, suf: str) -> bool:
    if len(pre) >= SIDE_EXACT and c >= len(pre) and sq[c - len(pre):c] == pre:
        return True
    if len(suf) >= SIDE_EXACT and sq[c + n:c + n + len(suf)] == suf:
        return True
    return False


def _score(sq: str, c: int, n: int, pre: str, suf: str) -> float:
    """How alike the context round a candidate is to the anchor's, 0..1, weighted by each side's length."""
    lp, ls = len(pre), len(suf)
    if lp + ls == 0:
        return 1.0
    sp = _sim(pre, sq[max(0, c - lp):c]) if lp else 0.0
    ss = _sim(suf, sq[c + n:c + n + ls]) if ls else 0.0
    return (lp * sp + ls * ss) / (lp + ls)


def _ambiguous(text: Text, starts: list[int], n: int, why: str, count: int) -> Resolution:
    cands = [{"places": text._place_sq(s, s + n)} for s in sorted(starts)[:MAX_LISTED]]
    return Resolution("ambiguous", why, 0.0, candidates=cands, count=count)


# ===================================================================================== rules
def rule_anchor(term: str | None = None, *, pattern: str | None = None, case: bool = False, whole_word: bool = True) -> dict:
    """A rule: every occurrence of a term (any spacing, hyphenation, ligatures; any case unless `case`;
    whole words, with a possessive or plural s allowed after) or of a regular expression, run on the
    normalised text as shown (single spaces, a hyphenated line break joined, case kept)."""
    if (term is None) == (pattern is None):
        raise ValueError("A rule is a term or a pattern")
    if term is not None:
        if not squeeze(term):
            raise ValueError("Empty term")
        return {"kind": "rule", "v": VERSION, "term": term, "case": bool(case), "whole_word": bool(whole_word)}
    saferegex.compile_checked(pattern)
    return {"kind": "rule", "v": VERSION, "pattern": pattern, "case": bool(case)}


def resolve_rule(anchor: dict, text: Text) -> Resolution:
    """Every place a rule matches. A rule is always placed; it may be placed nowhere (an empty `places`)."""
    places: list[dict] = []
    n = 0
    if "term" in anchor:
        q = squeeze(anchor["term"])
        for c in _find_all(text.sq, q):
            e = c + len(q)
            if anchor.get("whole_word", True) and not _term_edges(text, c, e):
                continue
            if anchor.get("case") and not _same_case(text, c, e, anchor["term"]):
                continue
            n += 1
            places.extend(text._place_sq(c, e))
        return Resolution("placed", "rule", 1.0, places, count=n)
    # staff-written: run in a process with a deadline, never in this thread (security review M11)
    for start, end in saferegex.spans(anchor["pattern"], 0 if anchor.get("case") else re.I, text.disp):
        gs = [g for g in text.dsrc[start:end] if g >= 0]
        if gs:
            n += 1
            places.extend(text.places(min(gs), max(gs)))
    return Resolution("placed", "rule", 1.0, places, count=n)


def _term_edges(text: Text, s: int, e: int) -> bool:
    """A term match starts on a word edge and ends on one, or before a possessive or plural s."""
    key = text.key
    k0, k1 = text.sqk[s], text.sqk[e - 1]
    if key[k0].isalnum() and k0 > 0 and key[k0 - 1].isalnum():
        return False
    if not key[k1].isalnum():
        return True
    nxt = key[k1 + 1:k1 + 4]
    if not nxt[:1].isalnum() and nxt[:1] != "'":
        return True
    if nxt[:1] == "s" and not nxt[1:2].isalnum():
        return True
    return nxt[:2] == "'s" and not nxt[2:3].isalnum()


def _same_case(text: Text, s: int, e: int, term: str) -> bool:
    a, b = text.kdsp[text.sqk[s]], text.kdsp[text.sqk[e - 1]] + 1
    got = "".join(ch for ch in text.disp[a:b] if ch not in " -")
    want = "".join(ch for ch in "".join(_disp(x) for x in term) if ch not in " -")
    return got == want


# ===================================================================================== area
Gray = tuple[int, int, bytes]          # width, height, one byte per pixel (0 black .. 255 white)


def thumb(gray: Gray, side: int = THUMB) -> bytes:
    """A side x side thumbnail of grey pixels, each cell the mean of the pixels it covers."""
    w, h, px = gray
    if w <= 0 or h <= 0 or len(px) < w * h:
        raise ValueError("Bad pixels")
    xs = [w * i // side for i in range(side + 1)]
    ys = [h * i // side for i in range(side + 1)]
    out = bytearray()
    for r in range(side):
        y0, y1 = ys[r], max(ys[r + 1], ys[r] + 1)
        sums = [0] * side
        for y in range(y0, min(y1, h)):
            row = px[y * w:(y + 1) * w]
            for c in range(side):
                x0, x1 = xs[c], max(xs[c + 1], xs[c] + 1)
                sums[c] += sum(row[x0:x1])
        for c in range(side):
            n = (min(y1, h) - y0) * (max(xs[c + 1], xs[c] + 1) - xs[c])
            out.append(round(sums[c] / n) if n else 255)
    return bytes(out)


def area_anchor(page: int, rect: Sequence[float], gray: Gray, margin: float = 0.01) -> dict:
    """An area anchor: the page, the rectangle (fractions x, y, w, h) and the thumbnail of `gray`, which
    the caller drew of the rectangle grown by `margin` on every side (`area_region` gives that rectangle)."""
    t = thumb(gray)
    m = sum(t) / len(t)
    blank = max(abs(v - m) for v in t) <= 4
    return {"kind": "area", "v": VERSION, "page": int(page), "rect": [round(float(v), 5) for v in rect], "margin": margin,
            "thumb": base64.b64encode(t).decode(), "blank": blank}


def area_region(anchor: dict) -> tuple[float, float, float, float]:
    """The rectangle (fractions) whose pixels the thumbnail is of: the mark plus its margin, clamped to the page."""
    x, y, w, h = anchor["rect"]
    m = anchor.get("margin", 0.0)
    x0, y0, x1, y1 = max(0.0, x - m), max(0.0, y - m), min(1.0, x + w + m), min(1.0, y + h + m)
    return x0, y0, x1 - x0, y1 - y0


def same_pixels(a: bytes, b: bytes) -> bool:
    if len(a) != len(b):
        return False
    d = [abs(x - y) for x, y in zip(a, b)]
    return max(d) <= AREA_MAX and sum(d) / len(d) <= AREA_MEAN


def resolve_area(anchor: dict, pages: Sequence[int], region: Callable[[int, tuple], "Gray | None"]) -> Resolution:
    """Carry an area mark only where the pixels under it are unchanged. `region(page, rect)` draws the
    version's page at the anchor's region (or returns None if it cannot). The anchor's own page is tried
    first; if it changed, every other page at the same place (pages inserted or removed before it).
    A blank region is carried only on its own page: blank paper matches anywhere."""
    want = base64.b64decode(anchor["thumb"])
    rect = area_region(anchor)
    page = anchor["page"]

    def same(p: int) -> bool:
        g = region(p, rect)
        return g is not None and same_pixels(want, thumb(g))

    def place(p: int) -> list[dict]:
        x, y, w, h = anchor["rect"]
        return [{"page": p, "boxes": [[x, y, w, h]]}]

    if page in pages and same(page):
        return Resolution("placed", "same_page", 1.0, place(page))
    if anchor.get("blank"):
        return Resolution("lost", "blank_changed")
    hits = [p for p in sorted(pages) if p != page and same(p)]
    if len(hits) == 1:
        return Resolution("placed", "moved_page", 0.9, place(hits[0]), count=1)
    if hits:
        return Resolution("ambiguous", "repeated_area", 0.0, candidates=[{"places": place(p)} for p in hits[:MAX_LISTED]], count=len(hits))
    return Resolution("lost", "pixels_changed")


# ===================================================================================== cells
def _fold_cell(s: str) -> str:
    return " ".join("".join(_disp(c) for c in s).casefold().split())


def _is_label(s: str) -> bool:
    return any(c.isalpha() for c in s)


class Grid:
    """A workbook's cells (sheetlayout's JSON), indexed for resolving cells anchors."""

    def __init__(self, layout: dict):
        self.sheets: list[str] = []
        self.cells: dict[str, dict[tuple[int, int], str]] = {}
        self.by_text: dict[str, dict[str, list[tuple[int, int]]]] = {}
        self.digests: dict[str, str] = {}
        for sh in layout.get("sheets", []):
            name = sh.get("name", "")
            cells: dict[tuple[int, int], str] = {}
            for cell in sh.get("cells", []):
                r, c, text = int(cell[0]), int(cell[1]), cell[3] if len(cell) > 3 else ""
                t = _fold_cell(text or "")
                if t:
                    cells[(r, c)] = t
            idx: dict[str, list[tuple[int, int]]] = {}
            for rc in sorted(cells):
                idx.setdefault(cells[rc], []).append(rc)
            self.sheets.append(name)
            self.cells[name] = cells
            self.by_text[name] = idx
            self.digests[name] = _digest("\n".join(f"{r},{c},{t}" for (r, c), t in sorted(cells.items())))

    def text(self, sheet: str, r: int, c: int) -> str:
        return self.cells.get(sheet, {}).get((r, c), "")

    def row_label(self, sheet: str, r: int, c0: int) -> str:
        """The leftmost cell with a letter in it left of column c0 on row r."""
        cells = self.cells[sheet]
        for c in range(0, c0):
            t = cells.get((r, c))
            if t and _is_label(t):
                return t
        return ""

    def col_label(self, sheet: str, c: int, r0: int) -> str:
        """The nearest cell with a letter in it above row r0 in column c."""
        cells = self.cells[sheet]
        for r in range(r0 - 1, -1, -1):
            t = cells.get((r, c))
            if t and _is_label(t):
                return t
        return ""

    def block(self, sheet: str, r0: int, c0: int, rows: int, cols: int) -> list[list[str]]:
        cells = self.cells[sheet]
        return [[cells.get((r0 + i, c0 + j), "") for j in range(cols)] for i in range(rows)]


def cells_anchor(grid: Grid, sheet: str, r0: int, c0: int, r1: int, c1: int) -> dict:
    """A cells anchor: the sheet, the range (inclusive, 0-based), its cells' text and its labels."""
    if sheet not in grid.cells:
        raise ValueError("No such sheet")
    r0, r1 = min(r0, r1), max(r0, r1)
    c0, c1 = min(c0, c1), max(c0, c1)
    rows, cols = r1 - r0 + 1, c1 - c0 + 1
    block = grid.block(sheet, r0, c0, rows, cols)
    an = {"kind": "cells", "v": VERSION, "sheet": sheet, "range": [r0, c0, r1, c1],
          "rows": [grid.row_label(sheet, r0 + i, c0) for i in range(rows)] if rows <= MAX_CELLS else [],
          "cols": [grid.col_label(sheet, c0 + j, r0) for j in range(cols)] if cols <= MAX_CELLS else [],
          "digest": _block_digest(block), "sheet_digest": grid.digests[sheet]}
    if rows * cols <= MAX_CELLS:
        an["cells"] = block
    else:
        head = next(((i, j, t) for i, row in enumerate(block) for j, t in enumerate(row) if t), None)
        if head:
            an["head"] = list(head)          # the first cell with text, to find a large range that moved
    return an


def resolve_cells(anchor: dict, grid: Grid) -> Resolution:
    """Find a cells anchor in a version's workbook.

    Candidates on the sheet of the same name: where the cells' text is found as a block, and where its
    row labels and column headings are found (both needed to place by labels). A candidate is full when
    its text and its labels match; else it matched by text only, or by labels only (the cells' text
    changed, e.g. a figure was updated: `changed`). One full candidate is placed; several are ambiguous.
    With no full one: one by text or one by labels is placed with less confidence; several, or text and
    labels pointing at different places, are ambiguous. When the sheet is gone or nothing fits on it, the
    other sheets are searched the same way, and more than one sheet fitting is ambiguous."""
    r0, c0, r1, c1 = anchor["range"]
    rows, cols = r1 - r0 + 1, c1 - c0 + 1
    name = anchor["sheet"]
    if name in grid.cells:
        if grid.digests[name] == anchor.get("sheet_digest"):
            return Resolution("placed", "same_sheet", 1.0, [_cell_place(name, r0, c0, r1, c1)])
        res = _cells_on(anchor, grid, name, rows, cols, renamed=False)
        if res.status != "lost":
            return res
    found = [r for r in (_cells_on(anchor, grid, s, rows, cols, renamed=True) for s in grid.sheets if s != name) if r.status != "lost"]
    if len(found) == 1:
        return found[0]
    if found:
        cands = [{"places": r.places} for r in found if r.places] + [c for r in found for c in r.candidates]
        return Resolution("ambiguous", "several_sheets", 0.0, candidates=cands[:MAX_LISTED], count=len(cands))
    return Resolution("lost", "not_found")


def _cell_place(sheet: str, r0: int, c0: int, r1: int, c1: int) -> dict:
    return {"sheet": sheet, "range": [r0, c0, r1, c1]}


def _cells_on(anchor: dict, grid: Grid, sheet: str, rows: int, cols: int, renamed: bool) -> Resolution:
    r0, c0 = anchor["range"][0], anchor["range"][1]
    want = anchor.get("cells")
    rl, cl = anchor.get("rows") or [], anchor.get("cols") or []
    kept = want is not None                         # small range: its text is kept; large: a digest only
    has_text = any(t for row in want for t in row) if kept else bool(anchor.get("head"))
    has_rows, has_cols = any(rl), any(cl)
    idx = grid.by_text[sheet]
    cands: set[tuple[int, int]] = set() if renamed else {(r0, c0)}
    head = next(((i, j, t) for i, row in enumerate(want) for j, t in enumerate(row) if t), None) if kept else anchor.get("head")
    if head:
        i0, j0, t0 = head
        for (r, c) in idx.get(t0, [])[:2000]:
            if r >= i0 and c >= j0:
                cands.add((r - i0, c - j0))
    if has_rows and has_cols:
        i = next(i for i, t in enumerate(rl) if t)
        j = next(j for j, t in enumerate(cl) if t)
        rs = sorted({r - i for (r, _) in idx.get(rl[i], []) if r >= i})[:500]
        cs = sorted({c - j for (_, c) in idx.get(cl[j], []) if c >= j})[:500]
        cands.update((r, c) for r in rs for c in cs)
    full, by_text, by_labels = [], [], []
    for (r, c) in sorted(cands):
        block = grid.block(sheet, r, c, rows, cols)
        text_ok = has_text and (block == want if kept else _block_digest(block) == anchor.get("digest"))
        labels_ok = None
        if has_rows or has_cols:
            labels_ok = all(not t or grid.row_label(sheet, r + i, c) == t for i, t in enumerate(rl)) and \
                all(not t or grid.col_label(sheet, c + j, r) == t for j, t in enumerate(cl))
        if text_ok and labels_ok is not False:
            full.append((r, c))
        elif text_ok:
            by_text.append((r, c))
        elif labels_ok and has_rows and has_cols:
            by_labels.append((r, c))

    def place(rc: tuple[int, int], method: str, conf: float, changed: bool) -> Resolution:
        r, c = rc
        if (r, c) != (r0, c0) and method == "exact":
            method, conf = "moved", 0.95
        if renamed:
            method += "_other_sheet"
        return Resolution("placed", method, conf, [_cell_place(sheet, r, c, r + rows - 1, c + cols - 1)], count=1, changed=changed)

    def ambiguous(group: list, why: str) -> Resolution:
        return Resolution("ambiguous", why, 0.0, count=len(group),
                          candidates=[{"places": [_cell_place(sheet, r, c, r + rows - 1, c + cols - 1)]} for (r, c) in group[:MAX_LISTED]])

    if full:
        return place(full[0], "exact", 1.0, False) if len(full) == 1 else ambiguous(full, "repeated_cells")
    if by_text and by_labels:
        return ambiguous(by_text + by_labels, "text_and_labels_disagree")
    if by_text:
        return place(by_text[0], "text", 0.8, False) if len(by_text) == 1 else ambiguous(by_text, "repeated_cells")
    if by_labels:
        return place(by_labels[0], "labels", 0.75, True) if len(by_labels) == 1 else ambiguous(by_labels, "repeated_labels")
    return Resolution("lost", "not_found")


def _block_digest(block: list[list[str]]) -> str:
    return _digest("\x1f".join("\x1e".join(r) for r in block))


def resolve_rule_cells(anchor: dict, grid: Grid) -> Resolution:
    """A term rule on a workbook: every cell whose text holds the term (whole words unless told not to)."""
    if "term" not in anchor:
        cells = [(sheet, rc, t) for sheet in grid.sheets for rc, t in sorted(grid.cells[sheet].items())]
        hits = saferegex.search_many(anchor["pattern"], 0 if anchor.get("case") else re.I, [t for _, _, t in cells])
        places = [_cell_place(sheet, r, c, r, c) for (sheet, (r, c), _), hit in zip(cells, hits) if hit]
        return Resolution("placed", "rule", 1.0, places, count=len(places))
    else:
        q = _fold_cell(anchor["term"]).replace("-", " ")
        q = " ".join(q.split())
        if anchor.get("whole_word", True):
            rx = re.compile(r"(?<![0-9a-z])" + r"[\s-]*".join(re.escape(x) for x in q.split()) + r"(?:'s|s)?(?![0-9a-z])")
        else:
            rx = re.compile(r"[\s-]*".join(re.escape(x) for x in q.split()))
        test = lambda t: rx.search(t) is not None
    places = []
    for sheet in grid.sheets:
        for (r, c), t in sorted(grid.cells[sheet].items()):
            if test(t):
                places.append(_cell_place(sheet, r, c, r, c))
    return Resolution("placed", "rule", 1.0, places, count=len(places))


# ===================================================================================== one door
def resolve(anchor: dict, *, text: Text | None = None, grid: Grid | None = None,
            pages: Sequence[int] = (), region: Callable | None = None) -> Resolution:
    """Resolve any anchor against what the caller has of the new version."""
    kind = anchor.get("kind")
    if anchor.get("v", VERSION) > VERSION:
        raise ValueError("Anchor made by a newer version of this module")
    if kind == "text":
        if text is None:
            raise ValueError("A text anchor needs the version's text")
        return resolve_text(anchor, text)
    if kind == "rule":
        if grid is not None:
            return resolve_rule_cells(anchor, grid)
        if text is None:
            raise ValueError("A rule needs the version's text or cells")
        return resolve_rule(anchor, text)
    if kind == "area":
        if region is None:
            raise ValueError("An area anchor needs the version's pixels")
        return resolve_area(anchor, pages, region)
    if kind == "cells":
        if grid is None:
            raise ValueError("A cells anchor needs the version's cells")
        return resolve_cells(anchor, grid)
    raise ValueError(f"Unknown anchor kind {kind!r}")
