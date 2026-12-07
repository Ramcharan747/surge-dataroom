"""Paragraphs instead of lines when a PDF is opened for editing.

LibreOffice's PDF import (draw_pdf_import, see convert.pdf_to_drawing) gives one text box per
line, because a PDF only stores lines. Changing a sentence that runs over three lines then means
editing three boxes and fixing the breaks by hand, which Ram found slow and confusing (12 Nov).
So before the drawing reaches the editor, consecutive line boxes that are clearly one paragraph
(same style and size, same left edge, an even line pitch) become one box with a fixed line height
equal to the measured pitch. Typing then reflows the paragraph inside its box, as in Docs or
Acrobat.

The box is as wide as the paragraph's longest line as LibreOffice sets it (its line box less the
trailing space it holds). Lines that end at the same edge in the original PDF (measured from its
glyphs; the line boxes lose the stretch of justified text) are justified text, and the paragraph
is justified again. A first line set in or out from the rest becomes a first-line indent. A line
ending in a hyphen before a lowercase word is joined with a soft hyphen, which shows only when
the word breaks there.

Nothing may move when the merged drawing is opened and left alone. So every merge is checked:
the merged drawing is exported to PDF and each line is read back from the band where it sat
(moved()). convert.paragraphs gives a paragraph that fails a second try, with a little more room
if a line lost a word or a little less if it took one, and puts any that still fail back to
their line boxes. Fonts LibreOffice sets wider than the original sometimes make that impossible
(seen with tightly justified text); those paragraphs stay as lines.

This runs inside the conversion service (the drawing comes from a stranger's PDF).
"""
from __future__ import annotations

import io
import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field

from lxml import etree

NS = {
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
    "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
    "svg": "urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0",
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    "style": "urn:oasis:names:tc:opendocument:xmlns:style:1.0",
    "fo": "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0",
}
MAX_CONTENT = 60 * 1024 * 1024      # a content.xml bigger than this is left as it is
PT_PER_CM = 72 / 2.54
SHORT = 0.75                        # a line narrower than this share of a full line ends its paragraph
SLACK = 0.02                        # cm added to the longest line
SPACE = 0.235                       # a space is about this share of a line box's height (0.27 em)
STEP = 0.08                         # cm a box is widened or narrowed by on the second try
GAP = 0.8                           # cm of empty space that ends a line (the gap before another column)


def q(prefix: str, name: str) -> str:
    return f"{{{NS[prefix]}}}{name}"


@dataclass
class Line:
    frame: etree._Element
    page: int
    x: float
    y: float
    w: float
    h: float
    key: tuple
    text: str
    src: float = 0.0                # where the line ends in the original PDF

    def __post_init__(self):
        self.src = self.src or self.x + self.w

    @property
    def right(self) -> float:
        """Where LibreOffice's layout ends the line: its box holds the trailing space too."""
        spaces = len(self.text) - len(self.text.rstrip(" "))
        return self.x + self.w - spaces * SPACE * self.h


@dataclass
class Group:
    page: int
    lines: list[Line] = field(default_factory=list)

    @property
    def pitch(self) -> float:
        return (self.lines[-1].y - self.lines[0].y) / (len(self.lines) - 1)

    @property
    def x(self) -> float:           # the body's left edge; the first line may be indented
        return self.lines[1].x if len(self.lines) > 1 else self.lines[0].x

    @property
    def right(self) -> float:
        return max(l.right for l in self.lines)

    @property
    def justified(self) -> bool:
        """In the original, every line but the last ends at the same edge, and there are enough
        of them to tell."""
        ends = [l.src for l in self.lines[:-1]]
        return len(self.lines) >= 3 and max(ends) - min(ends) < 0.04


def _cm(v: str | None) -> float | None:
    m = re.fullmatch(r"(-?[\d.]+)cm", v or "")
    return float(m.group(1)) if m else None


def _line(frame: etree._Element, page: int) -> Line | None:
    """A text box that holds exactly one line of plain spans, or None."""
    if frame.tag != q("draw", "frame") or frame.get(q("draw", "transform")):
        return None
    dims = [_cm(frame.get(q("svg", a))) for a in ("width", "height", "x", "y")]
    if None in dims or len(frame) != 1 or frame[0].tag != q("draw", "text-box"):
        return None
    box = frame[0]
    if len(box) != 1 or box[0].tag != q("text", "p") or (box.text or "").strip():
        return None
    p = box[0]
    if (p.text or "").strip() or not len(p) or any(c.tag != q("text", "span") or (c.tail or "").strip() for c in p):
        return None
    w, h, x, y = dims
    text = "".join(p.itertext())
    if not text.strip() or h <= 0:
        return None
    # the look of most of the line's letters: a bold heading never joins the body text under it
    weight = Counter()
    for sp in p:
        weight[sp.get(q("text", "style-name"))] += len("".join(sp.itertext()).strip())
    key = (frame.get(q("draw", "style-name")), frame.get(q("draw", "text-style-name")), p.get(q("text", "style-name")),
           weight.most_common(1)[0][0])
    return Line(frame, page, x, y, w, h, key, text)


def _fits(g: Group, l: Line) -> bool:
    last = g.lines[-1]
    if l.key != last.key or abs(l.h - last.h) > 0.02:
        return False
    if abs(l.x - last.x) > 0.05 and not (len(g.lines) == 1 and abs(l.x - last.x) < 3):   # only the first line may sit in or out
        return False
    dy = l.y - last.y
    if not 0 < dy < 1.5 * last.h:
        return False
    return len(g.lines) < 2 or abs(dy - g.pitch) < 0.03


def find_groups(root: etree._Element) -> list[Group]:
    """Paragraphs of two or more lines, in document order."""
    out: list[Group] = []
    for page_no, page in enumerate(root.iter(q("draw", "page"))):
        lines = [_line(child, page_no) for child in page]
        # how wide a full line is in each column: the widest line that starts at the same place
        full: dict[tuple, float] = {}
        for l in lines:
            if l:
                full[_col(l)] = max(full.get(_col(l), 0), l.w)
        cur: Group | None = None
        for l in lines:
            if l and cur and _fits(cur, l):
                cur.lines.append(l)
                continue
            if cur:
                out += _split_short(cur, full)
            cur = Group(page_no, [l]) if l else None
        if cur:
            out += _split_short(cur, full)
    return [g for g in out if len(g.lines) > 1]


def _col(l: Line) -> tuple:
    return (round(l.x, 1), l.key)


def _split_short(g: Group, full: dict[tuple, float]) -> list[Group]:
    """A line that stops well short of a full line ended a paragraph (or was a hard line break,
    as in "Yours sincerely,"), even with no gap after it."""
    body = g.lines[1] if len(g.lines) > 1 else g.lines[0]
    widest = max(full.get(_col(body), 0), *(l.w for l in g.lines))
    parts, cur = [], Group(g.page)
    for i, l in enumerate(g.lines):
        cur.lines.append(l)
        if i < len(g.lines) - 1 and l.w < SHORT * widest:
            parts.append(cur)
            cur = Group(g.page)
    parts.append(cur)
    return parts


def measure(groups: list[Group], pdf: bytes, attr: str) -> None:
    """Set each line's `attr` to where its text ends in `pdf`: the advance of the last glyph that
    is not a space, in the band where the line sits."""
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(pdf)
    try:
        by_page: dict[int, list[Group]] = {}
        for g in groups:
            by_page.setdefault(g.page, []).append(g)
        for page_no, gs in by_page.items():
            if page_no >= len(doc):
                continue
            pg = doc[page_no]
            tp, height = pg.get_textpage(), pg.get_size()[1]
            boxes = []
            for i in range(tp.count_chars()):
                if tp.get_text_range(i, 1).strip():
                    left, bottom, _, top = tp.get_charbox(i)
                    right = tp.get_charbox(i, loose=True)[2]
                    boxes.append((left / PT_PER_CM, (height - (top + bottom) / 2) / PT_PER_CM, right / PT_PER_CM))
            for g in gs:
                for l in g.lines:
                    # the glyphs from the line's start rightwards, up to a gap wider than any word
                    # space (the next column); justified lines run past their LibreOffice box
                    band = sorted((x, r) for x, y, r in boxes if abs(y - (l.y + l.h / 2)) < l.h * 0.35 and x >= l.x - 0.05)
                    end = None
                    for x, r in band:
                        if end is not None and x - end > GAP:
                            break
                        end = r if end is None else max(end, r)
                    if end is not None and l.x + 0.5 * l.w < end < l.x + 1.5 * l.w:
                        setattr(l, attr, end)
    finally:
        doc.close()


def _last_text(el: etree._Element) -> tuple[etree._Element, str] | None:
    """The element and attribute ("text" or "tail") holding the last characters inside el."""
    for node in reversed(list(el.iter())):
        if node is not el and (node.tail or ""):
            return node, "tail"
        if node.text:
            return node, "text"
    return None


def merge(odg: bytes, original: bytes | None = None, skip: set[int] = frozenset(),
          adjust: dict[int, float] | None = None) -> tuple[bytes, list[Group]]:
    """The drawing with its paragraphs merged, except the groups numbered in `skip`, and the
    groups found (numbered by position in the list). `original` is the PDF the drawing came from,
    to tell justified text. `adjust` widens (or narrows) some groups' boxes, in cm."""
    zin = zipfile.ZipFile(io.BytesIO(odg))
    if zin.getinfo("content.xml").file_size > MAX_CONTENT:
        return odg, []
    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True)
    root = etree.fromstring(zin.read("content.xml"), parser)
    groups = find_groups(root)
    if original and groups:
        measure(groups, original, "src")
    styles = root.find(q("office", "automatic-styles"))
    made: dict[tuple, tuple[str, str]] = {}
    for n, g in enumerate(groups):
        if n in skip:
            continue
        first = g.lines[0]
        pitch, indent = round(g.pitch, 3), round(first.x - g.x, 3)
        look = (pitch, "justify" if g.justified else "start", indent, first.frame.get(q("draw", "style-name")))
        if look not in made:
            k = len(made) + 1
            gs = etree.SubElement(styles, q("style", "style"), {q("style", "name"): f"vdrg{k}", q("style", "family"): "graphic",
                                                                 q("style", "parent-style-name"): "standard"})
            etree.SubElement(gs, q("style", "graphic-properties"), {
                q("draw", "stroke"): "none", q("draw", "fill"): "none", q("draw", "textarea-horizontal-align"): "left",
                q("draw", "textarea-vertical-align"): "top", q("draw", "auto-grow-height"): "true",
                q("draw", "auto-grow-width"): "false", q("fo", "wrap-option"): "wrap", q("fo", "min-height"): "0cm",
                q("fo", "padding-top"): "0cm", q("fo", "padding-bottom"): "0cm", q("fo", "padding-left"): "0cm",
                q("fo", "padding-right"): "0cm"})
            ps = etree.SubElement(styles, q("style", "style"), {q("style", "name"): f"vdrp{k}", q("style", "family"): "paragraph"})
            etree.SubElement(ps, q("style", "paragraph-properties"), {
                q("fo", "text-align"): look[1], q("fo", "line-height"): f"{pitch:.3f}cm", q("fo", "text-indent"): f"{indent:.3f}cm",
                q("style", "writing-mode"): "lr-tb"})
            made[look] = (f"vdrg{k}", f"vdrp{k}")
        gname, pname = made[look]

        frame = first.frame
        p = frame[0][0]
        for l in g.lines[1:]:
            end = _last_text(p)
            if end is not None:
                node, attr = end
                s = getattr(node, attr)
                if re.search(r"\w-$", s) and l.text.lstrip()[:1].islower():
                    setattr(node, attr, s[:-1] + "­")       # a hyphen the line break made
                elif not s.endswith((" ", " ")):
                    setattr(node, attr, s + " ")
            for sp in list(l.frame[0][0]):
                p.append(sp)
            l.frame.getparent().remove(l.frame)
        end = _last_text(p)
        if end is not None:                                     # no trailing space to wrap onto a new line
            node, attr = end
            setattr(node, attr, getattr(node, attr).rstrip(" "))
        frame.set(q("draw", "style-name"), gname)
        p.set(q("text", "style-name"), pname)
        frame.set(q("svg", "x"), f"{g.x:.3f}cm")
        frame.set(q("svg", "width"), f"{g.right - g.x + SLACK + (adjust or {}).get(n, 0):.3f}cm")
        frame.set(q("svg", "height"), f"{pitch * len(g.lines):.3f}cm")
        frame.set(q("svg", "y"), f"{first.y - (pitch - first.h) / 2:.3f}cm")

    content = etree.tostring(root, xml_declaration=True, encoding="UTF-8")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zout:
        for item in zin.infolist():
            data = content if item.filename == "content.xml" else zin.read(item.filename)
            zout.writestr(item, data, zipfile.ZIP_STORED if item.filename == "mimetype" else zipfile.ZIP_DEFLATED)
    return out.getvalue(), groups


def _norm(s: str) -> str:
    s = re.sub(r"[\s ]+", " ", s.replace("­", "").replace("\x02", "")).strip()
    return re.sub(r"[-‐‑]$", "", s)


def moved(groups: list[Group], pdf: bytes, only: set[int] | None = None) -> dict[int, float]:
    """The groups (all, or those in `only`) whose lines did not come back the same, in the same
    place, in the exported PDF, each with the change in box width that might put it right: wider
    when a line lost a word to the next one, narrower when it took one."""
    import pypdfium2 as pdfium
    bad: dict[int, float] = {}
    doc = pdfium.PdfDocument(pdf)
    try:
        pages: dict[int, tuple] = {}
        for n, g in enumerate(groups):
            if only is not None and n not in only:
                continue
            if g.page >= len(doc):
                bad[n] = 0.0
                continue
            if g.page not in pages:
                pg = doc[g.page]
                pages[g.page] = (pg, pg.get_textpage(), pg.get_size()[1])
            _, tp, height = pages[g.page]
            right = (max(g.right, max(l.src for l in g.lines)) + 0.3) * PT_PER_CM
            for l in g.lines:
                mid = l.y + l.h / 2
                top, bottom = height - (mid - g.pitch * 0.42) * PT_PER_CM, height - (mid + g.pitch * 0.42) * PT_PER_CM
                got = tp.get_text_bounded(left=l.x * PT_PER_CM + 0.5, bottom=bottom, right=right, top=top)
                want, got = _norm(l.text), _norm(got)
                if got != want:
                    bad[n] = STEP if len(got) < len(want) else -STEP
                    break
    finally:
        doc.close()
    return bad
