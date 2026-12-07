"""Version comparison (redline): what changed between two versions of a file, drawn on its pages.

Deal teams compare revised drafts (an SPA v3 against v4). Both versions are already clean PDFs
(Word files were turned into pages when they were uploaded), so one engine serves both:

1. Words and where they sit come from the PDF's own text layer through PDFium (pypdfium2, already
   in the stack). A scanned page has no text layer; such a version is refused with a plain reason
   until OCR is built.
2. The difference is found on lines first (most lines of a revised draft are untouched), then
   word by word inside the blocks that differ, with Python's difflib. Small islands of one or two
   unchanged words inside a rewritten passage are folded into it, as Word does, so a rewritten
   sentence reads as one change rather than ten.
3. A passage deleted in one place and inserted in another, at least MOVE_MIN words long and at
   least 90 % the same, is shown as a move (difflib has no notion of moves; this is our own step).
4. The marks are drawn into the page pixels, the familiar way: words added are underlined, words
   removed are struck through, both in one ink with a light wash behind, as Word draws one
   author's changes. Moves get a double line. The page then goes through exactly the same marking
   as the viewer (robust layer, visible line, dot code), so Trace a leak works on it.

What reaches the browser is the change list as positions (page and box, fractions of the page)
and counts, never the words themselves.
"""
from __future__ import annotations

import io
import json
import re
import threading
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass, field
from difflib import SequenceMatcher

import numpy as np
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from . import copies, mark
from .redact import _to_view

RECIPE = 1                          # bump when the way changes are found or drawn changes
MOVE_MIN = 8                        # words; shorter passages that recur elsewhere are ordinary edits
FOLD = 2                            # unchanged words between two changes that are folded into one change
MIN_CHARS = 20                      # a page with fewer characters than this has no usable text (a scan)
INK = np.array([4, 102, 170], np.uint16)      # sky (#00A3FF) mixed with navy (#091B43): readable on white
WASH = np.array([226, 243, 255], np.uint16)   # sky at about 11 % on white
# A number such as 12,500,000 or 4.2(b)'s parts stay whole; hyphens are their own token, so co-investor
# compares the same whether or not a line ends at its hyphen.
TOKEN = re.compile(r"\w+(?:[.,'’/:]\w+)*|[^\w\s]", re.UNICODE)
_SAME = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-", "‐": "-", "‑": "-", " ": " "})


class NoText(ValueError):
    """A version whose pages are pictures (a scan): there are no words to compare."""


@dataclass
class Tok:
    text: str                       # normalised, for comparing
    page: int                       # 1-based
    line: int                       # global line number in the document
    rects: list = field(default_factory=list)     # [page, x0, y0, x1, y1] fractions of the shown page; two when hyphenated over a line end


@dataclass
class Doc:
    toks: list
    lines: list                     # (first token, last token + 1) per line
    pages: int
    empty: list                     # pages without text


def _norm(s: str) -> str:
    return unicodedata.normalize("NFKC", s).translate(_SAME)


def words(pdf: bytes) -> Doc:
    """_words under the page-drawing lock: PDFium is not safe to call from two threads at once, and the
    API draws pages for viewers on other threads while a comparison reads words."""
    with copies._pdfium:
        return _words(pdf)


def _words(pdf: bytes) -> Doc:
    """Every word of a PDF with its box, in reading order, split into tokens (a number such as
    12,500,000 stays one token; punctuation after a word is its own)."""
    toks: list[Tok] = []
    lines: list[tuple[int, int]] = []
    empty: list[int] = []
    doc = pdfium.PdfDocument(pdf)
    try:
        n_pages = len(doc)
        for n in range(1, n_pages + 1):
            page = doc[n - 1]
            tp = page.get_textpage()
            crop, rot = page.get_cropbox(), page.get_rotation()
            count = tp.count_chars()
            word: list[tuple[str, tuple]] = []           # characters of the word being read, with their boxes
            line_start, seen, prev = len(toks), 0, None

            def flush():
                nonlocal word
                if word:
                    _add_word(toks, word, n, len(lines))
                    word = []

            def new_line():
                nonlocal line_start
                flush()
                if len(toks) > line_start:
                    lines.append((line_start, len(toks)))
                line_start = len(toks)

            for i in range(count):
                u = pdfium_c.FPDFText_GetUnicode(tp.raw, i)
                ch = chr(u) if 0 < u < 0x110000 else ""
                if ch in ("\r", "\n"):
                    new_line()
                    prev = None
                    continue
                if not ch or ch.isspace() or u in (0xFFFE, 0xFEFF):
                    flush()
                    continue
                if u in (0x02, 0xAD):
                    ch = "\u00ad"                         # a soft hyphen: a word broken over a line end
                l, b, r, t = tp.get_charbox(i, loose=True)
                if r <= l or t <= b:
                    continue
                x, y, w, h = _to_view((l, b, r, t), crop, rot)
                if prev is not None and abs((y + h / 2) - (prev[1] + prev[3] / 2)) > max(h, prev[3]) * 0.6:
                    new_line()                            # moved to another line without a break character
                seen += 1
                word.append((ch, (x, y, x + w, y + h)))
                prev = (x, y, w, h)
            new_line()
            if seen < MIN_CHARS:
                empty.append(n)
            tp.close()
            page.close()
    finally:
        doc.close()
    _join_hyphens(toks, lines)
    return Doc(toks, lines, n_pages, empty)


def _add_word(toks: list, chars: list, page: int, line: int) -> None:
    raw = "".join(c for c, _ in chars)
    for m in TOKEN.finditer(raw):
        boxes = [b for _, b in chars[m.start():m.end()]]
        rect = [page, min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]
        toks.append(Tok(_norm(raw[m.start():m.end()]), page, line, [rect]))


def _join_hyphens(toks: list, lines: list) -> None:
    """A word broken with a soft hyphen at a line end (agree- / ment) compares as agreement, so a
    paragraph that reflows does not show a change there. Both halves keep their own boxes."""
    for k in range(len(lines) - 1, 0, -1):
        a0, a1 = lines[k - 1]
        b0, b1 = lines[k]
        if a1 - a0 < 2 or b1 <= b0 or a1 != b0:
            continue
        dash, before, after = toks[a1 - 1], toks[a1 - 2], toks[b0]
        if dash.text == "\u00ad" and before.text[-1:].isalpha() and after.text[:1].isalpha():
            before.text += after.text
            before.rects += after.rects
            del toks[a1 - 1:b0 + 1]
            lines[k - 1] = (a0, a1 - 1)
            lines[k] = (b0 - 1, b1 - 2) if b1 - 2 > b0 - 1 else (b0 - 1, b0 - 1)
            for j in range(k + 1, len(lines)):
                lines[j] = (lines[j][0] - 2, lines[j][1] - 2)
    lines[:] = [ln for ln in lines if ln[1] > ln[0]]


# ------------------------------------------------------------------ finding the differences
def _ops(a: Doc, b: Doc) -> list[tuple[str, int, int, int, int]]:
    """Token-level opcodes over the whole documents: lines first, then words inside blocks that differ."""
    la = [" ".join(t.text for t in a.toks[s:e]) for s, e in a.lines]
    lb = [" ".join(t.text for t in b.toks[s:e]) for s, e in b.lines]
    out: list[tuple[str, int, int, int, int]] = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, la, lb, autojunk=False).get_opcodes():
        ta0 = a.lines[i1][0] if i1 < len(a.lines) else len(a.toks)
        ta1 = a.lines[i2 - 1][1] if i2 > i1 else ta0
        tb0 = b.lines[j1][0] if j1 < len(b.lines) else len(b.toks)
        tb1 = b.lines[j2 - 1][1] if j2 > j1 else tb0
        if tag == "equal":
            out.append(("equal", ta0, ta1, tb0, tb1))
            continue
        xa, xb = [t.text for t in a.toks[ta0:ta1]], [t.text for t in b.toks[tb0:tb1]]
        big = len(xa) * len(xb) > 4_000_000        # a whole reflowed document: let difflib skip very common words
        for t2, p1, p2, q1, q2 in SequenceMatcher(None, xa, xb, autojunk=big).get_opcodes():
            out.append((t2, ta0 + p1, ta0 + p2, tb0 + q1, tb0 + q2))
    return out


def _groups(ops: list) -> list[tuple[int, int, int, int]]:
    """Changes as (a0, a1, b0, b1) token ranges. Neighbouring changes with at most FOLD unchanged
    words between them become one."""
    groups: list[list[int]] = []
    gap: tuple | None = None
    for tag, a0, a1, b0, b1 in ops:
        if tag == "equal":
            if a1 > a0:
                gap = (a0, a1, b0, b1)
            continue
        if groups and gap is not None and gap[1] - gap[0] <= FOLD and groups[-1][1] == gap[0] and groups[-1][3] == gap[2]:
            groups[-1][1], groups[-1][3] = a1, b1
        elif groups and gap is None and groups[-1][1] == a0 and groups[-1][3] == b0:
            groups[-1][1], groups[-1][3] = a1, b1
        else:
            groups.append([a0, a1, b0, b1])
        gap = None
    return [tuple(g) for g in groups]


END = {".", ";", ":", "!", "?"}


def _slide(a: Doc, b: Doc, groups: list) -> list:
    """A passage added or removed next to the same words can be drawn in more than one place
    ("Completion. The Seller ... until" or "The Seller ... until Completion."). Slide it to where it
    reads as a whole sentence or clause, as a person would mark it."""
    out = [list(g) for g in groups]
    for k, g in enumerate(out):
        a0, a1, b0, b1 = g
        if (a1 > a0) == (b1 > b0):
            continue                                       # only pure additions and removals can slide
        toks, s0, s1 = (a.toks, a0, a1) if a1 > a0 else (b.toks, b0, b1)
        lo_a = out[k - 1][1] if k else 0
        lo_b = out[k - 1][3] if k else 0
        hi_a = out[k + 1][0] if k + 1 < len(out) else len(a.toks)
        hi_b = out[k + 1][2] if k + 1 < len(out) else len(b.toks)
        left = 0
        while a0 - left - 1 >= lo_a and b0 - left - 1 >= lo_b and s0 - left - 1 >= 0 and toks[s0 - left - 1].text == toks[s1 - left - 1].text:
            left += 1
        right = 0
        while a1 + right < hi_a and b1 + right < hi_b and s1 + right < len(toks) and toks[s0 + right].text == toks[s1 + right].text:
            right += 1
        if not left and not right:
            continue

        def score(sh: int) -> int:
            first, last = toks[s0 + sh], toks[s1 + sh - 1]
            before = toks[s0 + sh - 1] if s0 + sh > 0 else None
            return 2 * (last.text in END) + (before is None or before.text in END) + first.text[:1].isupper()
        best = max(range(-left, right + 1), key=lambda sh: (score(sh), -abs(sh)))
        out[k] = [a0 + best, a1 + best, b0 + best, b1 + best]
    return [tuple(g) for g in out]


def _moves(a: Doc, b: Doc, groups: list) -> dict[int, int]:
    """Pure deletions paired with pure insertions of nearly the same words: {deleted group: inserted group}."""
    dels = [k for k, g in enumerate(groups) if g[3] == g[2] and g[1] - g[0] >= MOVE_MIN]
    ins = [k for k, g in enumerate(groups) if g[1] == g[0] and g[3] - g[2] >= MOVE_MIN]
    pairs: dict[int, int] = {}
    taken: set[int] = set()
    for d in dels:
        xa = [t.text for t in a.toks[groups[d][0]:groups[d][1]]]
        best, score = None, 0.9
        for i in ins:
            if i in taken:
                continue
            xb = [t.text for t in b.toks[groups[i][2]:groups[i][3]]]
            if not 0.8 <= len(xa) / len(xb) <= 1.25:
                continue
            sm = SequenceMatcher(None, xa, xb, autojunk=False)
            if sm.quick_ratio() < score:
                continue
            r = sm.ratio()
            if r >= score:
                best, score = i, r
        if best is not None:
            pairs[d] = best
            taken.add(best)
    return pairs


def _box(toks: list) -> list:
    """Per page: the box round a change's words there, [page, x0, y0, x1, y1]."""
    out: dict[int, list] = {}
    for t in toks:
        for p, x0, y0, x1, y1 in t.rects:
            b = out.setdefault(p, [p, x0, y0, x1, y1])
            b[1], b[2], b[3], b[4] = min(b[1], x0), min(b[2], y0), max(b[3], x1), max(b[4], y1)
    return [[round(v, 5) if k else v for k, v in enumerate(b)] for b in out.values()]


def _at(doc: Doc, k: int) -> list:
    """Where nothing is, between token k-1 and k: a caret position [page, x, y0, x, y1] for jumping there."""
    t = doc.toks[k - 1] if k > 0 else (doc.toks[0] if doc.toks else None)
    if t is None:
        return [1, 0.1, 0.1, 0.1, 0.12]
    p, x0, y0, x1, y1 = t.rects[-1] if k > 0 else t.rects[0]
    x = x1 if k > 0 else x0
    return [p, round(x, 5), round(y0, 5), round(x, 5), round(y1, 5)]


def _marks(toks: list, kind: str, side: dict) -> None:
    """Add the words' boxes as marks, joined along a line so an underline runs on under the spaces.
    Only words of one run are joined, so an unchanged word between two changes is never marked."""
    prev = None
    for t in toks:
        for p, x0, y0, x1, y1 in t.rects:
            ms = side.setdefault(p, [])
            if prev is not None and prev[0] == p and ms and prev[1] is ms[-1] and prev[2] == t.line and x0 >= prev[1][3] - 0.002:
                m = prev[1]
                m[3], m[2], m[4] = max(m[3], x1), min(m[2], y0), max(m[4], y1)
            else:
                m = [kind, x0, y0, x1, y1]
                ms.append(m)
            prev = (p, m, t.line)


def compare(old_pdf: bytes, new_pdf: bytes) -> dict:
    """Everything the comparison view needs, as positions: marks to draw on each side's pages, the
    change list, and anchors to scroll the two sides together. Raises NoText for a scan."""
    a, b = words(old_pdf), words(new_pdf)
    for d, which in ((a, "old"), (b, "new")):
        if len(d.empty) * 2 > d.pages:
            raise NoText(which)                       # the API names the version in its message
    ops = _ops(a, b)
    groups = _slide(a, b, _groups(ops))
    moves = _moves(a, b, groups)
    moved_to = {v: k for k, v in moves.items()}
    old_marks: dict = {}
    new_marks: dict = {}
    changes = []
    for k, (a0, a1, b0, b1) in enumerate(groups):
        if k in moved_to:
            continue                                   # listed once, with the deletion it pairs with
        ta, tb = a.toks[a0:a1], b.toks[b0:b1]
        if k in moves:
            m = groups[moves[k]]
            tb = b.toks[m[2]:m[3]]
            # inside a moved passage, words that also changed are marked as ordinary edits
            inner = SequenceMatcher(None, [t.text for t in ta], [t.text for t in tb], autojunk=False).get_opcodes()
            for tag, p1, p2, q1, q2 in inner:
                _marks(ta[p1:p2], "movefrom" if tag == "equal" else "del", old_marks)
                _marks(tb[q1:q2], "moveto" if tag == "equal" else "ins", new_marks)
            kind = "move"
        else:
            _marks(ta, "del", old_marks)
            _marks(tb, "ins", new_marks)
            kind = "replace" if ta and tb else "delete" if ta else "insert"
        ch = {"kind": kind, "old_words": len(ta), "new_words": len(tb),
              "old": _box(ta) if ta else [_at(a, a0)], "new": _box(tb) if tb else [_at(b, b0)],
              "old_here": bool(ta), "new_here": bool(tb)}
        changes.append(ch)
    changes.sort(key=lambda c: (c["new"][0][0], c["new"][0][2], c["new"][0][1]))
    for n, c in enumerate(changes):
        c["id"] = n
    anchors = []
    for tag, a0, a1, b0, b1 in ops:
        if tag == "equal" and a1 > a0:
            step = max(1, (a1 - a0) // 40)
            for k in range(0, a1 - a0, step):
                ta, tb = a.toks[a0 + k], b.toks[b0 + k]
                anchors.append([ta.rects[0][0], round(ta.rects[0][2], 4), tb.rects[0][0], round(tb.rects[0][2], 4)])
    counts = {"insert": 0, "delete": 0, "replace": 0, "move": 0}
    for c in changes:
        counts[c["kind"]] += 1
    strip = lambda side: {str(p): [m[:5] for m in ms] for p, ms in side.items()}   # noqa: E731
    return {"recipe": RECIPE, "pages": [a.pages, b.pages], "empty": [a.empty, b.empty],
            "marks": {"old": strip(old_marks), "new": strip(new_marks)},
            "changes": changes, "anchors": _thin(anchors), "counts": counts,
            "words": [len(a.toks), len(b.toks)]}


def _thin(anchors: list, per_page: int = 12) -> list:
    """At most a dozen anchors per page and side: enough to scroll the two sides together smoothly."""
    out, seen = [], {}
    for an in anchors:
        k = (an[0], an[2])
        if seen.get(k, 0) < per_page and (not out or an[1] - out[-1][1] > 0.04 or an[0] != out[-1][0]):
            out.append(an)
            seen[k] = seen.get(k, 0) + 1
    return out


def public(result: dict) -> dict:
    """What the browser is sent: positions and counts. The marks themselves are drawn on the server."""
    return {k: v for k, v in result.items() if k not in ("marks", "key")}


# ------------------------------------------------------------------ drawing
def draw(clean: np.ndarray, marks: list) -> np.ndarray:
    """The clean page with the changes marked, at the width of `clean`. Marks are fractions of the page."""
    if not marks:
        return clean
    h, w = clean.shape[:2]
    out = clean.copy()
    mask = np.zeros((h, w), bool)
    boxes = []
    for kind, x0, y0, x1, y1 in marks:
        X0, X1 = max(0, int(np.floor(x0 * w)) - 1), min(w, int(np.ceil(x1 * w)) + 1)
        Y0, Y1 = max(0, int(np.floor(y0 * h))), min(h, int(np.ceil(y1 * h)))
        if X1 > X0 and Y1 > Y0:
            mask[Y0:Y1, X0:X1] = True
            boxes.append((kind, X0, Y0, X1, Y1))
    px = out[mask].astype(np.uint16)
    px = 255 - (255 - px) * (255 - INK) // 255           # dark text takes the ink colour, paper stays white
    out[mask] = (px * WASH // 255).astype(np.uint8)       # a light wash behind, so a changed comma is findable
    ink = INK.astype(np.uint8)
    for kind, X0, Y0, X1, Y1 in boxes:
        lh = Y1 - Y0
        th = max(1, round(lh * 0.06))
        if kind in ("ins", "moveto"):
            y = min(h - th, Y0 + round(lh * 0.86))
            out[y:y + th, X0:X1] = ink
            if kind == "moveto":
                y2 = min(h - th, y + 2 * th + 1)
                out[y2:y2 + th, X0:X1] = ink
        else:
            y = Y0 + round(lh * 0.56)
            out[y:y + th, X0:X1] = ink
            if kind == "movefrom":
                y2 = max(0, y - 2 * th - 1)
                out[y2:y2 + th, X0:X1] = ink
    return out


def page_marks(result: dict, side: str, page: int) -> list:
    return result["marks"][side].get(str(page), [])


# ------------------------------------------------------------------ keeping results
class _Results:
    """Comparison results, newest kept in memory; also stored encrypted, so a restart or another
    process does not compare again (and tracing draws exactly the same marks)."""

    def __init__(self, cap: int = 24):
        self.cap, self.items, self.lock = cap, OrderedDict(), threading.Lock()
        self.making: dict = {}

    def get(self, key: str, store, master, make):
        with self.lock:
            if key in self.items:
                self.items.move_to_end(key)
                return self.items[key]
            gate = self.making.setdefault(key, threading.Lock())
        with gate:
            with self.lock:
                if key in self.items:
                    return self.items[key]
            if store.exists(key):
                value = json.loads(copies._open(store.get(key), master, key))
            else:
                value = make()
                value["key"] = key
                store.put(key, copies._seal(json.dumps(value, separators=(",", ":")).encode(), master, key))
            with self.lock:
                self.items[key] = value
                while len(self.items) > self.cap:
                    self.items.popitem(last=False)
                self.making.pop(key, None)
            return value


results = _Results()


def result_key(file_id: str, old: int, new: int) -> str:
    return f"compare/{file_id}/v{old}-v{new}-r{RECIPE}.json"


def get_result(store, master, file_id: str, old: int, new: int, old_pdf, new_pdf) -> dict:
    """The comparison of two versions of a file, made once. old_pdf and new_pdf are called only when needed."""
    return results.get(result_key(file_id, old, new), store, master, lambda: compare(old_pdf(), new_pdf()))


# ------------------------------------------------------------------ the page one person is sent
def sent_page(store, master, copy_id: str, session_id: str, page: int, width: int, code: str, mark_key: bytes, label: str,
              pdf_key: str, pdf, result: dict, side: str, keep: bool = True) -> np.ndarray:
    """A page of one side of a comparison, as this visit is sent it at `width`: the clean page with
    the changes drawn in, then exactly the viewer's marks on top (copies.compose): the robust layer
    from the person's copy of that version, the visible line and the dot code."""
    def make():
        clean = copies.clean_render(pdf_key, pdf, page, width)
        marked = copies._cache.get(("redline", result["key"], side, page, width),
                                   lambda: _frozen(draw(clean, page_marks(result, side, page))))
        img = copies.compose(marked, copies.clean_render(pdf_key, pdf, page, copies.WIDTH),
                             copies.load_base(store, master, copy_id, page), code, mark_key, label)
        img.setflags(write=False)
        return img
    return copies._cache.get(("sent-cmp", session_id, page, width, label), make) if keep else make()


def _frozen(a: np.ndarray) -> np.ndarray:
    a.setflags(write=False)
    return a


def rebuilt_reference(clean: np.ndarray, clean_base: np.ndarray, base: np.ndarray, code: str, mark_key: bytes,
                      sent: copies.Sent, result: dict, side: str, page: int) -> np.ndarray | None:
    """What a crop of a comparison page is read against: the page rebuilt from its recipe with the
    same changes drawn in, less its dots. None when it is not, pixel for pixel, what was sent."""
    return copies.rebuilt_reference(draw(clean, page_marks(result, side, page)), clean_base, base, code, mark_key, sent)


__all__ = ["NoText", "compare", "public", "draw", "get_result", "sent_page", "rebuilt_reference", "RECIPE", "mark"]
