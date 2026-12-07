"""Rewriting blocks of a PDF: the box editor's operations replayed on a version's PDF (package S).

An edit is a list of operations (format 1, ~/Work/surge-dataroom-briefs/BOXEDIT_API.md):

    {"op": "set", "block": id, "runs": [...] | "text": str, "box": [l, b, r, t], "align": ...}
    {"op": "delete", "block": id}
    {"op": "insert", "page": n, "id": "new:...", "box": [...], "runs": [...], "align": ...}

They are folded into one final state per block, and each touched block is then rewritten once:

1. Remove (mode `inplace`). The block's glyphs are found with pdfobjects' own reading of the page (the
   redaction engine's interpreter, package D): the top-level glyphs whose centre lies in one of the block's
   runs. Each is taken out with D's rewrite (a glyph becomes a TJ position move of its exact advance, so
   nothing else on the page moves), aimed by a small box at the glyph's centre. Paths, pictures and forms
   are never touched. Then the page is read again: what is left must be exactly what was there minus the
   block's glyphs, or the block is not edited in place.
2. Cover (mode `cover`, the fallback, plan 14.2 and 14.5): when the block's fonts cannot be read (Type 3,
   unknown widths, clipping text) or step 1's proof fails, the old ink is covered with the background colour
   sampled round the block, and the new text is set on top. Before that, the covered area is truly redacted
   (redact_pdf, the same engine and checks as any redaction): the old glyphs, and anything else under the cover,
   leave the file, so the text layer, Find, the text index and every copy lose the old words (security review H4,
   23 Nov 2026). If that cannot be verified, the edit is refused. The report says `redacted: true`.
3. Lay out. The text is shaped with HarfBuzz in the library font each run is matched to (pdffonts.py), broken
   greedily into lines inside the box at the block's own pitch, from its first baseline. An unchanged
   paragraph's width is taken from the range its original breaks allow (Phase 0 M4: 44% of paragraphs kept
   their breaks with the longest line as the width, 96.3% with the range). A single line that was not resized
   does not wrap. A soft hyphen (U+00AD, a hyphen the original line break made) shows only where a word breaks.
4. Embed. One Type 0 / CIDFontType2 / Identity-H font per library font per document, subset to the glyphs
   used on every page (glyph ids kept), with a ToUnicode map, so search and copy read what was typed.
5. Check, on every touched page: drawn before and after, no pixel may differ outside the old and new boxes
   (a margin of max(2 pt, a quarter of the size) for anti-aliasing and overhangs); the text read back from the
   glyphs set in our fonts inside each new box must equal the laid-out text; every font we wrote is embedded.
   A page that fails is done again with all its blocks on `cover`; if that fails too, the edit is refused.

Nothing here touches the database or the store: bytes in, bytes out (boxedit.py does the rest).
"""
from __future__ import annotations

import ctypes
import hashlib
import io
import math
import re
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

import numpy as np
import pikepdf
from pikepdf import Name

from . import pdfblocks, pdffonts
from . import pdfobjects as po

try:
    from .copies import _pdfium as _PDFIUM
except Exception:  # noqa: BLE001 - outside the app (tools)
    import threading
    _PDFIUM = threading.Lock()

CSI = pikepdf.ContentStreamInstruction
FORMAT = 1
ENGINE = f"boxedit-{FORMAT}.{pdfblocks.VERSION}"
SCALE = 2.0                      # check renders at 144 dpi
MAX_OPS = 2000
MAX_TEXT = 20000
MAX_RUNS = 200
SOFT = "­"
MAX_RENDER_PX = 64_000_000       # pixels of one check render (A0 at 2x is 32 million): a crafted page size is refused (L17)
COVER_ROUNDS = 3                 # redaction passes for covers found by later passes (a page redone on cover)
_OP_KEYS = {"set": {"op", "block", "runs", "text", "box", "align"}, "delete": {"op", "block"},
            "insert": {"op", "page", "id", "box", "runs", "text", "align"}}
_RUN_KEYS = {"text", "font", "size", "color"}
_ALIGN = {"left", "right", "center", "justify"}


class Refused(Exception):
    """An operation the engine will not do. `code` is stable (BOXEDIT_API.md), `message` plain words."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


# ------------------------------------------------------------------------------------------- operations
def _num(v, what) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise Refused("bad_op", f"{what} is not a number")
    return float(v)


def _box(v) -> list[float]:
    if not isinstance(v, (list, tuple)) or len(v) != 4:
        raise Refused("bad_op", "a box is four numbers [l, b, r, t]")
    l, b, r, t = (_num(x, "box") for x in v)
    if not (l < r and b < t) or max(abs(l), abs(b), abs(r), abs(t)) > 100000:
        raise Refused("bad_op", "a box needs l < r and b < t")
    return [l, b, r, t]


def _runs(v) -> list[dict]:
    if not isinstance(v, list) or not 1 <= len(v) <= MAX_RUNS:
        raise Refused("bad_op", f"runs is a list of 1 to {MAX_RUNS} runs")
    out = []
    for r in v:
        if not isinstance(r, dict) or set(r) - _RUN_KEYS or not {"text", "font", "size"} <= set(r):
            raise Refused("bad_op", "a run is {text, font, size, color}")
        if not isinstance(r["text"], str) or not isinstance(r["font"], str):
            raise Refused("bad_op", "a run's text and font are strings")
        size = _num(r["size"], "size")
        if not 1 <= size <= 400:
            raise Refused("bad_op", "a size is 1 to 400 points")
        col = r.get("color", [0, 0, 0])
        if not isinstance(col, (list, tuple)) or len(col) != 3 or not all(isinstance(c, int) and not isinstance(c, bool) and 0 <= c <= 255 for c in col):
            raise Refused("bad_op", "a colour is three integers 0 to 255")
        out.append({"text": _clean(r["text"]), "font": r["font"], "size": round(size, 3), "color": list(col)})
    if sum(len(r["text"]) for r in out) > MAX_TEXT:
        raise Refused("bad_op", f"at most {MAX_TEXT} characters in a block")
    return out


def _clean(s: str) -> str:
    """Text as it may be set: tabs as spaces, line breaks as \\n, no other control characters."""
    s = s.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    return "".join(ch for ch in s if ch == "\n" or ch == SOFT or unicodedata.category(ch)[0] != "C")


def normalise(ops) -> list[dict]:
    """A checked copy of an operation list, or Refused('bad_op')."""
    if not isinstance(ops, list) or len(ops) > MAX_OPS:
        raise Refused("bad_op", f"operations are a list of at most {MAX_OPS}")
    out, new_ids = [], set()
    for o in ops:
        if not isinstance(o, dict) or o.get("op") not in _OP_KEYS:
            raise Refused("bad_op", "each operation is an object with op set, delete or insert")
        kind = o["op"]
        extra = set(o) - _OP_KEYS[kind]
        if extra:
            raise Refused("bad_op", f"unknown fields in {kind}: {', '.join(sorted(extra))}")
        n: dict = {"op": kind}
        if kind in ("set", "delete"):
            if not isinstance(o.get("block"), str) or not o["block"] or len(o["block"]) > 80:
                raise Refused("bad_op", f"{kind} names a block")
            n["block"] = o["block"]
        if kind == "insert":
            if not isinstance(o.get("id"), str) or not re.fullmatch(r"new:[A-Za-z0-9_-]{1,64}", o["id"]) or o["id"] in new_ids:
                raise Refused("bad_op", "insert needs a new id 'new:...' used once")
            new_ids.add(o["id"])
            if isinstance(o.get("page"), bool) or not isinstance(o.get("page"), int) or o["page"] < 1:
                raise Refused("bad_op", "insert names a page (from 1)")
            n["page"], n["id"], n["box"] = o["page"], o["id"], _box(o.get("box"))
            if "runs" not in o and "text" not in o:
                raise Refused("bad_op", "insert needs runs")
        if kind in ("set", "insert"):
            if "runs" in o and "text" in o:
                raise Refused("bad_op", "give runs or text, not both")
            if "runs" in o:
                n["runs"] = _runs(o["runs"])
            if "text" in o:
                if not isinstance(o["text"], str) or len(o["text"]) > MAX_TEXT:
                    raise Refused("bad_op", "text is a string")
                n["text"] = _clean(o["text"])
            if "box" in o:
                n["box"] = _box(o["box"])
            if "align" in o:
                if o["align"] not in _ALIGN:
                    raise Refused("bad_op", "align is left, right, center or justify")
                n["align"] = o["align"]
        if kind == "insert" and "text" in n:
            raise Refused("bad_op", "insert needs runs (a font is needed)")
        out.append(n)
    return out


@dataclass
class State:
    """One block's final state after folding the operations."""
    id: str
    page: int
    block: dict | None            # the block map's entry (None for an inserted block)
    deleted: bool = False
    runs: list | None = None      # library-font runs; None: the block's own text
    text: str | None = None
    box: list | None = None
    align: str | None = None
    changed_box: bool = False


def fold(ops: list[dict], maps: dict[int, dict]) -> dict[str, State]:
    """Final state per touched block, in first-touched order. `maps` is page -> block map. Raises Refused for a
    block that is not on its page."""
    by_id = {b["id"]: b for m in maps.values() for b in m["blocks"]}
    states: dict[str, State] = {}
    for o in ops:
        if o["op"] == "insert":
            if o["page"] not in maps:
                raise Refused("bad_op", f"there is no page {o['page']}")
            states[o["id"]] = State(o["id"], o["page"], None, runs=o.get("runs"), box=list(o["box"]),
                                    align=o.get("align", "left"), changed_box=True)
            continue
        bid = o["block"]
        st = states.get(bid)
        if st is None:
            if bid.startswith("new:"):
                raise Refused("unknown_block", f"no block {bid} was inserted before this")
            blk = by_id.get(bid)
            if blk is None:
                raise Refused("unknown_block", f"no block {bid} on its page")
            st = states[bid] = State(bid, blk["page"], blk)
        if st.deleted:
            raise Refused("unknown_block", f"block {bid} was deleted")
        if o["op"] == "delete":
            st.deleted = True
            continue
        if "runs" in o:
            st.runs, st.text = o["runs"], None
        if "text" in o:
            st.text, st.runs = o["text"], None
        if "box" in o:
            st.box, st.changed_box = list(o["box"]), True
        if "align" in o:
            st.align = o["align"]
    return states


def pages_of(ops: list[dict], maps_hint: dict | None = None) -> set[int]:
    """The pages an operation list touches, from block ids (page:index:hash) and insert pages."""
    out = set()
    for o in ops:
        if o["op"] == "insert":
            out.add(o["page"])
        elif not o["block"].startswith("new:"):
            try:
                out.add(int(o["block"].split(":", 1)[0]))
            except ValueError:
                raise Refused("unknown_block", f"no block {o['block']}") from None
    return out


# ------------------------------------------------------------------------------------------------ fonts
_FONTS: dict = {}


def _static(lf: pdffonts.LibFont):
    """(bytes, TTFont, hb.Font) of a library font made static, kept per process (fonts are pinned by hash)."""
    key = (lf.path, lf.sha, tuple(sorted(lf.axes.items())))
    got = _FONTS.get(key)
    if got is None:
        import uharfbuzz as hb
        f = pdffonts.open_static(lf.path, lf.axes or None)
        if "glyf" not in f:
            raise Refused("check", f"the font {lf.family} cannot be embedded (not TrueType outlines)")
        buf = io.BytesIO()
        f.recalcTimestamp = False          # keep head.modified: a save must give the same bytes every time
        f.save(buf)
        data = buf.getvalue()
        from fontTools.ttLib import TTFont
        f = TTFont(io.BytesIO(data))
        got = _FONTS[key] = (data, f, hb.Font(hb.Face(hb.Blob(data))))
        if len(_FONTS) > 64:
            _FONTS.pop(next(iter(_FONTS)))
    return got


class EmbedFont:
    """A library font as written into one document: shaping, metrics, the glyphs used and their text."""

    def __init__(self, lf: pdffonts.LibFont, res_name: str):
        self.lf, self.res_name = lf, res_name
        self.data, self.tt, self.hb = _static(lf)
        self.upem = self.tt["head"].unitsPerEm
        self.cmap = self.tt.getBestCmap() or {}
        self.hmtx = self.tt["hmtx"]
        self.order = self.tt.getGlyphOrder()
        hhea = self.tt["hhea"]
        self.asc, self.dsc = hhea.ascent / self.upem, hhea.descent / self.upem
        self.used: dict[int, str] = {}
        self.cache: dict[str, list] = {}
        self.ps = re.sub(r"[^A-Za-z0-9-]", "", self.tt["name"].getDebugName(6) or lf.family)[:40] or "Font"

    def covers(self, text: str) -> bool:
        return all(ord(ch) in self.cmap for ch in text if ch not in " \n" + SOFT)

    def shape(self, text: str) -> list[tuple[int, float, str]]:
        """[(glyph id, advance per 1000 em, the text it stands for)]."""
        got = self.cache.get(text)
        if got is not None:
            return got
        import uharfbuzz as hb
        buf = hb.Buffer()
        buf.add_codepoints([ord(ch) for ch in text])      # clusters are then character offsets, whatever the script
        buf.guess_segment_properties()
        hb.shape(self.hb, buf, {"kern": True, "liga": False, "clig": False, "dlig": False})
        infos, poss = buf.glyph_infos, buf.glyph_positions
        out = []
        clusters = sorted({i.cluster for i in infos})
        for inf, pos in zip(infos, poss):
            start = inf.cluster
            nxt = [c for c in clusters if c > start]
            end = nxt[0] if nxt else len(text)
            out.append((inf.codepoint, pos.x_advance * 1000.0 / self.upem, text[start:end]))
        if len(self.cache) < 5000:
            self.cache[text] = out
        return out

    def natural(self, gid: int) -> float:
        return self.hmtx[self.order[gid]][0] * 1000.0 / self.upem

    def pdf_object(self, pdf: pikepdf.Pdf, subset: bool = True):
        import logging

        from fontTools import subset as ftsub
        logging.getLogger("fontTools.subset").setLevel(logging.ERROR)
        from fontTools.ttLib import TTFont
        gids = sorted(set(self.used) | {0})
        if subset:
            opts = ftsub.Options()
            opts.retain_gids = True
            opts.notdef_outline = True
            opts.hinting = False
            opts.layout_features = []
            opts.name_IDs = ["*"]
            opts.drop_tables += ["GSUB", "GPOS", "GDEF", "DSIG"]
            f = TTFont(io.BytesIO(self.data))
            sub = ftsub.Subsetter(opts)
            sub.populate(gids=gids)
            sub.subset(f)
            buf = io.BytesIO()
            f.recalcTimestamp = False      # same: no clock in the embedded subset
            f.save(buf)
            data = buf.getvalue()
        else:
            f, data = self.tt, self.data
        tag = "".join(chr(65 + b % 26) for b in hashlib.sha256(self.lf.id.encode() + bytes(str(gids), "ascii")).digest()[:6])
        self.base = f"{tag}+{self.ps}"
        head, os2 = f["head"], f["OS/2"] if "OS/2" in f else None
        k = 1000.0 / self.upem
        flags = 32 | (1 if self.lf.cls == "mono" else 0) | (2 if self.lf.cls == "serif" else 0) | (64 if self.lf.italic else 0)
        desc = pikepdf.Dictionary(
            Type=Name.FontDescriptor, FontName=Name("/" + self.base), Flags=flags,
            FontBBox=[round(head.xMin * k), round(head.yMin * k), round(head.xMax * k), round(head.yMax * k)],
            ItalicAngle=round(float(f["post"].italicAngle), 2) if "post" in f else 0,
            Ascent=round(self.asc * 1000), Descent=round(self.dsc * 1000),
            CapHeight=round(getattr(os2, "sCapHeight", 0) * k) if os2 is not None and getattr(os2, "sCapHeight", 0) else round(self.asc * 700),
            StemV=120 if self.lf.bold else 80, FontFile2=pdf.make_stream(data))
        ws = []
        for g in gids:
            ws += [g, [round(self.natural(g), 2)]]
        cid = pikepdf.Dictionary(Type=Name.Font, Subtype=Name.CIDFontType2, BaseFont=Name("/" + self.base),
                                 CIDSystemInfo=pikepdf.Dictionary(Registry=pikepdf.String("Adobe"),
                                                                  Ordering=pikepdf.String("Identity"), Supplement=0),
                                 FontDescriptor=pdf.make_indirect(desc), W=ws, DW=1000, CIDToGIDMap=Name.Identity)
        lines = []
        for g, t in sorted(self.used.items()):
            if t:
                hexs = "".join(f"{b:02X}" for b in t.encode("utf-16-be"))
                lines.append(f"<{g:04X}> <{hexs}>")
        cmap = ("/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CIDSystemInfo << /Registry (Adobe) "
                "/Ordering (UCS) /Supplement 0 >> def /CMapName /Adobe-Identity-UCS def /CMapType 2 def "
                "1 begincodespacerange <0000> <FFFF> endcodespacerange\n")
        for s in range(0, len(lines), 100):
            chunk = lines[s:s + 100]
            cmap += f"{len(chunk)} beginbfchar\n" + "\n".join(chunk) + "\nendbfchar\n"
        cmap += "endcmap CMapName currentdict /CMap defineresource pop end end"
        return pdf.make_indirect(pikepdf.Dictionary(
            Type=Name.Font, Subtype=Name.Type0, BaseFont=Name("/" + self.base), Encoding=Name("/Identity-H"),
            DescendantFonts=[pdf.make_indirect(cid)], ToUnicode=pdf.make_stream(cmap.encode())))


class Fonts:
    """The library fonts used by one replay, each embedded once for the whole document."""

    def __init__(self, lib: pdffonts.Library):
        self.lib = lib
        self.by_id: dict[str, EmbedFont] = {}

    def get(self, font_id: str) -> EmbedFont:
        ef = self.by_id.get(font_id)
        if ef is None:
            lf = self.lib.get(font_id)
            if lf is None:
                raise Refused("bad_op", f"no font {font_id} in the library")
            ef = self.by_id[font_id] = EmbedFont(lf, f"BxF{len(self.by_id)}")
        return ef

    def fallback(self, text: str, like: EmbedFont) -> EmbedFont | None:
        """A font with every letter of `text`, for letters the chosen font lacks: the class default, then any."""
        cands = [self.lib.default(like.lf.cls, like.lf.bold, like.lf.italic)] + \
                [self.lib.pick(f, like.lf.bold, like.lf.italic) for f in ("DejaVu Sans", "Liberation Sans", "Noto Sans")]
        for lf in cands:
            if lf is not None and lf.id != like.lf.id:
                ef = self.get(lf.id)
                if ef.covers(text):
                    return ef
        return None


# ----------------------------------------------------------------------------------------------- layout
@dataclass
class Seg:
    font: EmbedFont
    size: float
    color: tuple
    glyphs: list            # [(gid, adv per 1000 em, text)]
    text: str

    @property
    def width(self) -> float:
        return sum(a for _, a, _ in self.glyphs) * self.size / 1000.0


@dataclass
class LaidLine:
    segs: list               # Seg or ("space", Seg)
    width: float
    hard: bool               # ends at a hard break (or the end)
    x: float = 0.0
    y: float = 0.0
    extra_per_space: float = 0.0

    @property
    def text(self) -> str:
        return "".join(s.text for s in self.segs)


@dataclass
class Layout:
    lines: list
    box: list                # where the text is: [l, b, r, t]
    overflow: bool
    fonts: list
    text: str                # the text as set, line by line, joined with spaces


def _words(runs: list[dict], fonts: Fonts):
    """Runs to tokens: ("word", [(EmbedFont, size, color, text)]), ("space", style), ("br", None)."""
    toks: list = []
    cur: list = []
    for r in runs:
        ef = fonts.get(r["font"])
        style = (ef, r["size"], tuple(r["color"]))
        for ch in r["text"]:
            if ch == "\n":
                if cur:
                    toks.append(("word", cur))
                    cur = []
                toks.append(("br", style))
            elif ch == " ":
                if cur:
                    toks.append(("word", cur))
                    cur = []
                toks.append(("space", style))
            elif cur and cur[-1][:3] == style:
                cur[-1] = (*style, cur[-1][3] + ch)
            else:
                cur.append((*style, ch))
    if cur:
        toks.append(("word", cur))
    return toks


def _segs(parts, fonts: Fonts, drop_soft=True) -> list[Seg]:
    out = []
    for ef, size, color, text in parts:
        t = text.replace(SOFT, "") if drop_soft else text
        if not t:
            continue
        use = ef
        if not ef.covers(t):
            fb = fonts.fallback(t, ef)
            if fb is not None:
                use = fb
        out.append(Seg(use, size, color, use.shape(t), t))
    return out


def _break_soft(parts, room: float, fonts: Fonts):
    """Split a word at its last soft hyphen that leaves a head (with a visible hyphen) of at most `room` points.
    (head segs, tail parts) or None."""
    flat = "".join(p[3] for p in parts)
    cuts = [i for i, ch in enumerate(flat) if ch == SOFT]
    for cut in reversed(cuts):
        head, tail, pos = [], [], 0
        for ef, size, color, text in parts:
            a, b = pos, pos + len(text)
            if b <= cut:
                head.append((ef, size, color, text))
            elif a > cut:
                tail.append((ef, size, color, text))
            else:
                k = cut - a
                if text[:k]:
                    head.append((ef, size, color, text[:k]))
                if text[k + 1:]:
                    tail.append((ef, size, color, text[k + 1:]))
            pos = b
        if not head or not tail:
            continue
        ef, size, color, text = head[-1]
        head[-1] = (ef, size, color, text + "-")
        hs = _segs(head, fonts)
        if sum(s.width for s in hs) <= room:
            return hs, tail
    return None


def layout(runs: list[dict], fonts: Fonts, box: list, width: float | None, first_baseline: float, pitch: float,
           align: str, indent: float = 0.0, span: float | None = None) -> Layout:
    """Lines of the runs inside `width` points (None: no wrapping), placed from `first_baseline` down. `span`:
    the width lines are aligned and justified to, when it is not the breaking width."""
    toks = _words(runs, fonts)
    lines: list[LaidLine] = []
    cur: list = []
    cur_w = 0.0
    pending_space: Seg | None = None
    limit = math.inf if width is None else width

    def end_line(hard: bool):
        nonlocal cur, cur_w, pending_space
        lines.append(LaidLine(cur, cur_w, hard))
        cur, cur_w, pending_space = [], 0.0, None

    space_cache: dict = {}

    def space_seg(style):
        ef, size, color = style
        key = (ef.lf.id, size, color)
        if key not in space_cache:
            space_cache[key] = Seg(ef, size, color, ef.shape(" "), " ")
        return space_cache[key]

    i = 0
    while i < len(toks):
        kind, val = toks[i]
        if kind == "br":
            end_line(True)
            i += 1
            continue
        if kind == "space":
            if cur:
                pending_space = space_seg(val)
            i += 1
            continue
        room = limit - (indent if not lines else 0.0)
        segs = _segs(val, fonts)
        w = sum(s.width for s in segs)
        sp = pending_space.width if (pending_space is not None and cur) else 0.0
        if not cur or cur_w + sp + w <= room:
            if cur and pending_space is not None:
                cur.append(pending_space)
                cur_w += sp
            cur += segs
            cur_w += w
            pending_space = None
            i += 1
            continue
        got = _break_soft(val, room - cur_w - sp, fonts) if SOFT in "".join(p[3] for p in val) else None
        if got is not None:
            hs, tail = got
            if pending_space is not None:
                cur.append(pending_space)
                cur_w += sp
            cur += hs
            cur_w += sum(s.width for s in hs)
            toks[i] = ("word", tail)
            end_line(False)
            continue
        end_line(False)
    if cur or not lines:
        end_line(True)

    l, b, r, t = box
    if span is None:
        span = (r - l) if width is None else width
    y = first_baseline
    maxx, minx = -math.inf, math.inf
    max_size = max((s.size for ln in lines for s in ln.segs), default=10.0)
    for k, ln in enumerate(lines):
        start = l + (indent if k == 0 else 0.0)
        avail = (l + span) - start
        if align == "right":
            ln.x = (r if width is None else l + span) - ln.width
        elif align == "center":
            ln.x = ((l + r) / 2 if width is None else l + span / 2) - ln.width / 2
        else:
            ln.x = start
            if align == "justify" and not ln.hard and width is not None:
                n_sp = sum(1 for s in ln.segs if s.text == " ")
                if n_sp:
                    ln.extra_per_space = max(0.0, (avail - ln.width) / n_sp)
        ln.y = y - k * pitch
        maxx = max(maxx, ln.x + ln.width + ln.extra_per_space * sum(1 for s in ln.segs if s.text == " "))
        minx = min(minx, ln.x)
    asc = max((s.font.asc * s.size for ln in lines for s in ln.segs), default=0.8 * max_size)
    dsc = min((s.font.dsc * s.size for ln in lines for s in ln.segs), default=-0.25 * max_size)
    top = first_baseline + asc
    bottom = lines[-1].y + dsc
    used = sorted({s.font.lf.id for ln in lines for s in ln.segs})
    return Layout(lines, [round(minx, 2), round(bottom, 2), round(maxx, 2), round(top, 2)],
                  bottom < b - 0.5, used, " ".join(ln.text.strip() for ln in lines))


def _emit(lay: Layout) -> bytes:
    """Content stream operators that draw a layout (in user space, default graphics state)."""
    out = ["BT"]
    cur_font = cur_color = None
    for ln in lay.lines:
        x = ln.x
        out.append(f"1 0 0 1 {x:.3f} {ln.y:.3f} Tm")
        for s in ln.segs:
            if (s.font.res_name, s.size) != cur_font:
                out.append(f"/{s.font.res_name} {s.size:.3f} Tf")
                cur_font = (s.font.res_name, s.size)
            if s.color != cur_color:
                out.append(" ".join(f"{c / 255:.4f}" for c in s.color) + " rg")
                cur_color = s.color
            parts = []
            for gid, adv, txt in s.glyphs:
                if gid == 0 and txt.strip():
                    raise Refused("check", f"no font in the library has the letter {txt!r}")
                s.font.used.setdefault(gid, txt)
                parts.append(f"<{gid:04X}>")
                adj = adv - s.font.natural(gid)
                if s.text == " " and ln.extra_per_space:
                    adj += ln.extra_per_space * 1000.0 / s.size
                if abs(adj) > 0.005:
                    parts.append(f"{-adj:.3f}")
            out.append(f"[{' '.join(parts)}] TJ")
    out.append("ET")
    return "\n".join(out).encode()


# ---------------------------------------------------------------------------------- one block's geometry
def _block_runs(st: State, maps: dict[int, dict]) -> list[dict]:
    """The runs to set, as library-font runs."""
    if st.runs is not None:
        return st.runs
    blk = st.block
    fonts = {f["ref"]: f for f in maps[st.page]["fonts"]}

    def lib_id(ref):
        m = fonts[ref].get("match") or {}
        if not m.get("font"):
            raise Refused("check", f"no library font for {fonts[ref]['name']}")
        return m["font"]

    if st.text is not None:
        r0 = blk["runs"][0]
        return [{"text": st.text, "font": lib_id(r0["font"]), "size": r0["size"], "color": r0["color"]}]
    return [{"text": r["text"], "font": lib_id(r["font"]), "size": r["size"], "color": r["color"]} for r in blk["runs"]]


def _feasible_width(blk: dict, runs: list[dict], fonts: Fonts) -> float | None:
    """The width the block's original line breaks allow, measured in the fonts it is set in now (Phase 0 M4):
    the middle of [longest line, shortest of line + space + next line's first word]. None when there is no such
    range (hard breaks, lines not broken greedily)."""
    lines = [ln["text"] for ln in blk["lines"]]
    if len(lines) < 2:
        return None
    r0 = runs[0]
    ef = fonts.get(r0["font"])
    size = r0["size"]

    def w(s: str) -> float:
        return sum(a for _, a, _ in ef.shape(s.replace(SOFT, ""))) * size / 1000.0

    widths = [w(t) for t in lines]
    sp = w(" ")
    hi = min(widths[i] + sp + w((lines[i + 1].split() or [""])[0]) for i in range(len(lines) - 1))
    lo = max(widths)
    indent = blk.get("indent") or 0.0
    if indent > 0:
        lo = max(lo, widths[0] + indent)
    if hi > lo:
        return (lo + hi) / 2
    return None


def place(st: State, maps: dict[int, dict], fonts: Fonts) -> Layout:
    """The layout of a block's final state."""
    runs = _block_runs(st, maps)
    blk = st.block
    if blk is None:                                   # an inserted block
        l, b, r, t = st.box
        size = max(x["size"] for x in runs)
        ef = fonts.get(runs[0]["font"])
        return layout(runs, fonts, st.box, r - l, t - ef.asc * size, 1.2 * size, st.align or "left")
    ol, ob, orr, ot = blk["box"]
    box = st.box or [ol, ob, orr, ot]
    l, b, r, t = box
    size0 = blk["size"] or runs[0]["size"]
    size = max(x["size"] for x in runs)
    k = size / size0 if size0 else 1.0
    top_off = (ot - blk["lines"][0]["baseline"]) * k
    pitch = (blk["pitch"] or 1.2 * size0) * k
    align = st.align or blk["align"]
    indent = (blk.get("indent") or 0.0) if align in ("left", "justify") else 0.0
    same_width = abs((r - l) - (orr - ol)) < 0.01
    if not same_width:
        width = r - l
    elif blk["kind"] == "line":
        width = None                                  # a single line not resized grows, as point text
        if "\n" in "".join(x["text"] for x in runs):
            width = None
    else:
        fw = _feasible_width(blk, runs, fonts) if align in ("left", "justify") else None
        width = fw if fw is not None and align == "left" else (r - l) + 0.02 * size + 0.5
        if align == "justify":
            # break where the original broke (natural widths), stretch to the box's right edge
            span = max(r - l, (blk["lines"][0]["r"] - blk["lines"][0]["l"]) + indent)
            return layout(runs, fonts, box, fw if fw is not None else span + 0.02 * size + 0.5, t - top_off, pitch,
                          align, indent, span=span)
    return layout(runs, fonts, box, width, t - top_off, pitch, align, indent if width is not None else 0.0)


# --------------------------------------------------------------------------------------------- removal
class _TextOnly(po.Walker):
    """D's interpreter, rewriting text only: paths, pictures, shadings and soft masks are left as they are."""
    remove_covered_forms = False
    clean_replacement_text = False

    def paint(self, path, op, gs):
        return None

    def inline_image(self, ins, res, gs):
        return None

    def shading(self, name, res, gs):
        return None

    def extgstate(self, name, res, gs):
        return None

    def do(self, name, res, gs, depth, hide=False):
        xo = res.get("/XObject", {}).get(str(name)) if res is not None else None
        if xo is None or str(xo.get("/Subtype", "")) != "/Form":
            return None
        return super().do(name, res, gs, depth, hide)


def _gkey(g: po.Glyph):
    qb = po.bbox(g.quad)
    return (bytes(g.code), round(qb[0], 1), round(qb[1], 1), g.depth)


def _loose(s: str) -> str:
    return re.sub("[\\s\\u00ad\\ufffe\\x02-]+", "", unicodedata.normalize("NFKC", s).lower())


def remove(pdf: pikepdf.Pdf, page: pikepdf.Page, blocks: list[dict]) -> tuple[list | None, dict[str, str]]:
    """Take the glyphs of `blocks` out of the page's content. (new instructions or None when no block could be
    removed, {block id: why} for blocks that must fall back to cover)."""
    res = po.page_resources(page.obj)
    if res is None:
        return None, {b["id"]: "page has no resources" for b in blocks}
    try:
        instrs = list(po.parse_content(page))
    except Exception as e:  # noqa: BLE001
        return None, {b["id"]: f"content cannot be parsed ({type(e).__name__})" for b in blocks}
    reader = po.Walker(pdf)
    try:
        reader.run(instrs, res)
    except Exception as e:  # noqa: BLE001
        return None, {b["id"]: f"page cannot be read ({type(e).__name__})" for b in blocks}
    glyphs = reader.glyphs
    centres = [((q[0] + q[2]) / 2, (q[1] + q[3]) / 2) for q in (po.bbox(g.quad) for g in glyphs)]
    fail: dict[str, str] = {}
    take: dict[str, list[int]] = {}
    claimed: set[int] = set()
    for b in blocks:
        rbs = [(x0 - 0.25, y0 - 0.25, x1 + 0.25, y1 + 0.25) for x0, y0, x1, y1 in b["run_boxes"]]
        idx = [i for i, (cx, cy) in enumerate(centres)
               if glyphs[i].depth == 0 and glyphs[i].render != 3 and any(x0 <= cx <= x1 and y0 <= cy <= y1 for x0, y0, x1, y1 in rbs)]
        got = _loose("".join(glyphs[i].text for i in idx))
        want = _loose(b["text"])
        n_ink = sum(1 for i in idx if glyphs[i].text.strip() or not glyphs[i].text)
        if not idx or (got != want and n_ink != len(want)):
            fail[b["id"]] = "the block's glyphs could not be told apart"
            continue
        if claimed & set(idx):
            fail[b["id"]] = "the block overlaps another edited block"
            continue
        claimed |= set(idx)
        take[b["id"]] = idx
    if not take:
        return None, fail
    # each glyph is aimed at by a box over the middle of its own metric box: COVER (15%) of it on both axes, and
    # clear of its neighbours (pdfobjects.glyph_under)
    boxes = []
    for idx in take.values():
        for i in idx:
            g = glyphs[i]
            q = po.bbox(g.quad)
            cx, cy = centres[i]
            hw, hh = max((q[2] - q[0]) * 0.3, 0.06), max((q[3] - q[1]) * 0.22, 0.06)
            boxes.append((cx - hw, cy - hh, cx + hw, cy + hh))
    own = "/Resources" in page.obj
    saved_x = res.get("/XObject")
    w = _TextOnly(pdf, boxes, rewrite=True)
    try:
        new, _ = w.run(instrs, res)
        after = po.Walker(pdf)
        after.run(new, res)
    except po.Refuse as e:
        _restore(res, saved_x, own)
        return None, {**fail, **{k: str(e) for k in take}}
    except Exception as e:  # noqa: BLE001
        _restore(res, saved_x, own)
        return None, {**fail, **{k: f"rewrite failed ({type(e).__name__})" for k in take}}
    removed = {i for idx in take.values() for i in idx}
    want = Counter(_gkey(g) for i, g in enumerate(glyphs) if i not in removed)
    got = Counter(_gkey(g) for g in after.glyphs)
    if want != got:
        _restore(res, saved_x, own)
        return None, {**fail, **{k: "removing the glyphs would change other text" for k in take}}
    return new, fail


def _restore(res, saved_x, own):
    if saved_x is None:
        if "/XObject" in res:
            del res["/XObject"]
    else:
        res[Name.XObject] = saved_x


# ------------------------------------------------------------------------------------------- the replay
@dataclass
class PageResult:
    page: int
    report: list = field(default_factory=list)
    masks: list = field(default_factory=list)      # user-space boxes where pixels may change
    written: list = field(default_factory=list)    # (block id, laid-out text, new box)
    layouts: dict = field(default_factory=dict)
    covers: list = field(default_factory=list)     # user-space boxes painted over (cover mode): redacted first


@dataclass
class Result:
    pdf: bytes
    report: list
    pages: list[int]
    timings: dict
    layouts: dict


def _fits(page, scale: float) -> None:
    w, h = page.get_size()
    if w * scale * h * scale > MAX_RENDER_PX:
        raise Refused("check", "This page is too large to be edited here")


def render(pdf_bytes: bytes, page_no: int, scale: float = SCALE) -> np.ndarray:
    import pypdfium2 as pdfium
    with _PDFIUM:
        doc = pdfium.PdfDocument(pdf_bytes)
        try:
            page = doc[page_no - 1]
            _fits(page, scale)
            bmp = page.render(scale=scale, draw_annots=True)
            img = bmp.to_numpy().copy()
            page.close()
            return img
        finally:
            doc.close()


def png(pdf_bytes: bytes, page_no: int, scale: float = 2.0) -> bytes:
    import pypdfium2 as pdfium
    with _PDFIUM:
        doc = pdfium.PdfDocument(pdf_bytes)
        try:
            page = doc[page_no - 1]
            _fits(page, scale)
            im = page.render(scale=scale, draw_annots=True).to_pil()
            page.close()
        finally:
            doc.close()
    out = io.BytesIO()
    im.convert("RGB").save(out, "PNG", compress_level=1)
    return out.getvalue()


def _cover_colour(img: np.ndarray, view, margin_px: int = 3) -> tuple[int, int, int]:
    """The most common colour in a thin ring just outside a block (its background), from a render at SCALE."""
    h, w = img.shape[:2]
    x0, y0, x1, y1 = int(view[0] * w), int(view[1] * h), int(math.ceil(view[2] * w)), int(math.ceil(view[3] * h))
    ring = []
    for ys, xs in (((max(y0 - margin_px - 2, 0), max(y0 - 1, 0)), (x0, x1)), ((min(y1 + 1, h), min(y1 + margin_px + 2, h)), (x0, x1)),
                   ((y0, y1), (max(x0 - margin_px - 2, 0), max(x0 - 1, 0))), ((y0, y1), (min(x1 + 1, w), min(x1 + margin_px + 2, w)))):
        part = img[ys[0]:ys[1], xs[0]:xs[1], :3]
        if part.size:
            ring.append(part.reshape(-1, 3))
    if not ring:
        return (255, 255, 255)
    px = np.concatenate(ring)
    vals, counts = np.unique(px, axis=0, return_counts=True)
    c = vals[int(np.argmax(counts))]
    # BGR from PDFium's default bitmap format
    return (int(c[2]), int(c[1]), int(c[0]))


def _grow(box, by):
    return [box[0] - by, box[1] - by, box[2] + by, box[3] + by]


def _contents_streams(page_obj) -> list:
    c = page_obj.get("/Contents")
    if c is None:
        return []
    if isinstance(c, pikepdf.Array):
        return list(c)
    return [c]


def _apply_page(pdf: pikepdf.Pdf, pn: int, states: list[State], maps: dict[int, dict], fonts: Fonts,
                before_img: np.ndarray | None, force_cover: bool, burned: list | None = None) -> PageResult:
    page = pdf.pages[pn - 1]
    pr = PageResult(pn)
    m = maps[pn]
    view = lambda box: pdfblocks._view(box, m["crop"], m["rotation"], None)  # noqa: E731
    old = [st for st in states if st.block is not None]
    modes: dict[str, str] = {}
    whys: dict[str, str] = {}
    for st in old:
        if force_cover or st.block["mode"] == "cover":
            modes[st.id] = "cover"
            whys[st.id] = st.block.get("why") or "fell back after the check"
        else:
            modes[st.id] = "inplace"
    new_instrs = None
    inplace = [st.block for st in old if modes[st.id] == "inplace"]
    if inplace:
        if "/Resources" not in page.obj:
            inh = po.page_resources(page.obj)
            page.obj.Resources = po._res_copy(inh) if inh is not None else pikepdf.Dictionary()
        new_instrs, fail = remove(pdf, page, inplace)
        for bid, why in fail.items():
            modes[bid], whys[bid] = "cover", why
        if new_instrs is None:
            for st in old:
                if modes[st.id] == "inplace":
                    modes[st.id], whys[st.id] = "cover", whys.get(st.id, "fell back")
    overlay: list[bytes] = []
    for st in states:
        entry = {"block": st.id, "page": pn, "action": "insert" if st.block is None else ("delete" if st.deleted else "set")}
        size = st.block["size"] if st.block else 10.0
        margin = max(2.0, 0.25 * (size or 10.0))
        if st.block is not None:
            ob = st.block["box"]
            pr.masks.append(_grow(ob, margin))
            entry["mode"] = modes[st.id]
            if modes[st.id] == "cover":
                cov = _grow(ob, min(1.0, margin / 2))
                pr.covers.append(tuple(round(v, 3) for v in cov))     # what is redacted: the cover as the block gives it
                for d in burned or ():               # a page redact_pdf redrew as a picture: cover its whole burned box
                    if po.overlaps(d, cov):
                        cov = list(po.union(cov, d))
                col = _cover_colour(before_img, view(cov)) if before_img is not None else (255, 255, 255)
                overlay.append(("q " + " ".join(f"{c / 255:.4f}" for c in col) +
                                f" rg {cov[0]:.3f} {cov[1]:.3f} {cov[2] - cov[0]:.3f} {cov[3] - cov[1]:.3f} re f Q").encode())
                pr.masks.append(_grow(cov, 1.0))
                entry["why"] = whys.get(st.id)
                entry["cover"] = [round(v, 3) for v in cov]
        else:
            entry["mode"] = "insert"
        if not st.deleted:
            lay = place(st, maps, fonts)
            overlay.append(b"q\n" + _emit(lay) + b"\nQ")
            mx = max((s.size for ln in lay.lines for s in ln.segs), default=10.0)
            pr.masks.append(_grow(lay.box, max(2.0, 0.25 * mx)))
            pr.written.append((st.id, lay.text, lay.box))
            entry.update(box=lay.box, lines=len(lay.lines), overflow=lay.overflow, fonts=lay.fonts,
                         notice=_notice(st, maps, lay))
            pr.layouts[st.id] = lay
        else:
            entry.update(box=list(st.block["box"]), lines=0, overflow=False, fonts=[], notice=None)
        pr.report.append(entry)
    # the page's content: the original (or its text-rewritten copy) inside q/Q, then our drawing
    tail = b"\nQ\n" + b"\n".join(overlay) + b"\n"
    if new_instrs is not None:
        body = pikepdf.unparse_content_stream(new_instrs)
        page.obj.Contents = pdf.make_stream(b"q\n" + body + tail)
    else:
        page.obj.Contents = pikepdf.Array([pdf.make_stream(b"q\n"), *_contents_streams(page.obj), pdf.make_stream(tail)])
    if "/Resources" not in page.obj:
        inh = po.page_resources(page.obj)
        page.obj.Resources = po._res_copy(inh) if inh is not None else pikepdf.Dictionary()
    return pr


def _notice(st: State, maps, lay) -> str | None:
    if st.block is None:
        return None
    fonts = {f["ref"]: f for f in maps[st.page]["fonts"]}
    for r in st.block["runs"]:
        m = fonts.get(r["font"], {}).get("match") or {}
        if m.get("notice"):
            return m["notice"]
    return None


def _attach_fonts(pdf: pikepdf.Pdf, pages: dict[int, PageResult], fonts: Fonts, subset: bool) -> list[str]:
    objs = {fid: ef.pdf_object(pdf, subset) for fid, ef in fonts.by_id.items() if ef.used}
    names = []
    for pn in pages:
        page = pdf.pages[pn - 1]
        res = page.obj.Resources
        fd = po._res_copy(res.get("/Font"))
        for fid, obj in objs.items():
            fd[Name("/" + fonts.by_id[fid].res_name)] = obj
        res[Name.Font] = fd
    for fid in objs:
        names.append(fonts.by_id[fid].base)
    return names


def _readback(pdf_bytes: bytes, pn: int, written, ours: set[str]) -> dict[str, str]:
    """The text of the glyphs set in our fonts inside each written box, by block."""
    import pypdfium2 as pdfium
    import pypdfium2.raw as R
    with _PDFIUM:
        return _readback_locked(pdfium, R, pdf_bytes, pn, written, ours)


def _readback_locked(pdfium, R, pdf_bytes: bytes, pn: int, written, ours: set[str]) -> dict[str, str]:
    doc = pdfium.PdfDocument(pdf_bytes)
    got: dict[str, list[str]] = {bid: [] for bid, _, _ in written}
    try:
        page = doc[pn - 1]
        tp = page.get_textpage()
        name_of: dict[int, str] = {}
        for i in range(tp.count_chars()):
            o = R.FPDFText_GetTextObject(tp.raw, i)
            if not o:
                continue
            addr = ctypes.cast(o, ctypes.c_void_p).value
            if addr not in name_of:
                name_of[addr] = pdfblocks._font_name(R.FPDFTextObj_GetFont(o))
            if name_of[addr] not in ours:
                continue
            l, r, b, t = ctypes.c_double(), ctypes.c_double(), ctypes.c_double(), ctypes.c_double()
            R.FPDFText_GetCharBox(tp.raw, i, l, r, b, t)
            cx, cy = (l.value + r.value) / 2, (b.value + t.value) / 2
            ch = tp.get_text_range(i, 1)
            for bid, _, box in written:
                if box[0] - 1 <= cx <= box[2] + 1 and box[1] - 1 <= cy <= box[3] + 1:
                    got[bid].append(ch)
                    break
        tp.close()
        page.close()
    finally:
        doc.close()
    return {k: "".join(v) for k, v in got.items()}


def _outside(before: np.ndarray, after: np.ndarray, masks, m: dict) -> int:
    if before.shape != after.shape:
        return -1
    diff = np.any(before[:, :, :3] != after[:, :, :3], axis=2)
    mask = np.zeros_like(diff)
    h, w = diff.shape
    for box in masks:
        v = pdfblocks._view(box, m["crop"], m["rotation"], None)
        x0, y0 = max(int(math.floor(v[0] * w)) - 1, 0), max(int(math.floor(v[1] * h)) - 1, 0)
        x1, y1 = min(int(math.ceil(v[2] * w)) + 1, w), min(int(math.ceil(v[3] * h)) + 1, h)
        mask[y0:y1, x0:x1] = True
    return int(np.count_nonzero(diff & ~mask))


def _maps_for(pdf_bytes: bytes, pages: set[int], lib, maps: dict[int, dict] | None) -> dict[int, dict]:
    maps = dict(maps or {})
    need = sorted(p for p in pages if p not in maps)
    if need:
        for m in pdfblocks.document_map(pdf_bytes, need, lib):
            maps[m["page"]] = m
    return maps


def apply(pdf_bytes: bytes, ops, *, maps: dict[int, dict] | None = None, lib: pdffonts.Library | None = None,
          check: bool = True, only_page: int | None = None, subset: bool = True) -> Result:
    """Replay `ops` on a PDF. `maps` (page -> block map, from pdfblocks) saves remaking them. `only_page`:
    a preview, everything else on other pages is left out and the result is that one page as a one-page PDF.
    Raises Refused."""
    t0 = time.perf_counter()
    ops = normalise(ops)
    lib = lib if lib is not None else pdffonts.library()
    try:
        import pypdfium2 as pdfium
        with _PDFIUM:
            d = pdfium.PdfDocument(pdf_bytes)
            n_pages = len(d)
            d.close()
    except Exception:  # noqa: BLE001
        raise Refused("not_pdf", "the file cannot be read as a PDF") from None
    pages = pages_of(ops)
    bad = [p for p in pages if not 1 <= p <= n_pages]
    if bad:
        raise Refused("unknown_block", f"there is no page {bad[0]}")
    if only_page is not None and not (isinstance(only_page, int) and 1 <= only_page <= n_pages):
        raise Refused("unknown_block", f"there is no page {only_page}")      # 0 was page -1: the last page
    if only_page is not None:
        pages = {only_page} if only_page in pages else set()
    maps = _maps_for(pdf_bytes, pages | ({only_page} if only_page else set()), lib, maps)
    states = fold([o for o in ops if only_page is None or _op_page(o, ops) == only_page], maps)
    t1 = time.perf_counter()
    by_page: dict[int, list[State]] = {}
    for st in states.values():
        by_page.setdefault(st.page, []).append(st)
    try:
        src = pikepdf.open(io.BytesIO(pdf_bytes))
    except Exception as e:  # noqa: BLE001
        raise Refused("check", f"the file's structure cannot be rewritten ({type(e).__name__})") from None
    if only_page is not None:
        one = pikepdf.Pdf.new()
        one.pages.append(src.pages[only_page - 1])
        base = _save(one)
        page_map = {only_page: 1}
    else:
        base = pdf_bytes
        page_map = {p: p for p in by_page}
    src.close()
    befores = {}
    if by_page:
        for pn in by_page:
            befores[pn] = render(pdf_bytes, pn)
    t2 = time.perf_counter()

    def run_once(force: set[int], src_bytes: bytes):
        doc = pikepdf.open(io.BytesIO(src_bytes))
        fonts = Fonts(lib)
        results = {}
        lmaps = {page_map[p]: maps[p] for p in by_page}
        for pn, sts in by_page.items():
            local = page_map[pn]
            for st in sts:
                st.page = local
            try:
                results[pn] = _apply_page(doc, local, sts, lmaps, fonts, befores.get(pn), pn in force, burned.get(local))
            finally:
                for st in sts:
                    st.page = pn
        names = _attach_fonts(doc, {page_map[p]: r for p, r in results.items()}, fonts, subset)
        return _save(doc), results, set(names)

    redacted: set[tuple] = set()            # (local page, cover box) taken out of the base so far
    clean = {"bytes": base}
    burned: dict[int, list] = {}             # local page -> boxes burned into a page redact_pdf redrew as a picture
    originals = dict(befores)

    def run(force: set[int]):
        """A replay whose covers sit on truly redacted areas: each cover box a pass makes is redacted out of the base
        (redact_pdf), and the pass is made again on that base, until no new cover appears (H4)."""
        for _ in range(COVER_ROUNDS + 1):
            out_, results_, ours_ = run_once(force, clean["bytes"])
            want = {(page_map[pn], box) for pn, pr in results_.items() for box in pr.covers}
            if want <= redacted:
                for pn, pr in results_.items():
                    for e in pr.report:
                        if e.get("mode") == "cover":
                            e["redacted"] = True
                            # "picture": redact_pdf redrew the page as an exact picture with a text layer (its fonts
                            # could not be read); the page then matches that picture, not the original's pixels
                            e["redaction"] = "picture" if page_map[pn] in burned else "native"
                return out_, results_, ours_
            redacted.update(want)
            clean["bytes"], modes = _redact_covers(base, redacted)
            # A page redact_pdf could only redraw as a picture (fonts it cannot read: the usual reason for a cover) is
            # checked against that picture, since nothing outside the boxes may change from it; a page done natively is
            # still checked against the original, so a neighbour taken out with the cover is caught.
            burned.clear()
            for pn in by_page:
                local = page_map[pn]
                m = modes.get(local) or {}
                if m.get("mode") == "fallback":
                    burned[local] = [list(d) for d in m.get("drawn") or []]
                    befores[pn] = render(clean["bytes"], local)
                else:
                    befores[pn] = originals[pn]
        raise Refused("check", "the old words under a cover could not be taken out of the file")

    force: set[int] = set()
    out, results, ours = run(force)
    t3 = time.perf_counter()
    report = []
    if check:
        for attempt in range(2):
            bad_pages = set()
            for pn, pr in results.items():
                local = page_map[pn]
                after = render(out, local)
                outside = _outside(befores[pn], after, pr.masks, maps[pn])
                back = _readback(out, local, pr.written, ours) if pr.written else {}
                emb = _embedded(out, local, ours)
                for e in pr.report:
                    bid = e["block"]
                    want = next((t for b, t, _ in pr.written if b == bid), None)
                    text_ok = want is None or _loose(back.get(bid, "")) == _loose(want)
                    e["check"] = {"outside_px": outside, "text_ok": text_ok, "removed_ok": e.get("mode") != "cover" or e["action"] == "insert" or bool(e.get("redacted")),
                                  "fonts_embedded": emb}
                    if outside != 0 or not text_ok or not emb:
                        bad_pages.add(pn)
            if not bad_pages:
                break
            if attempt == 1 or bad_pages <= force:
                failed = [e for pn in bad_pages for e in results[pn].report]
                raise Refused("check", f"page {min(bad_pages)} could not be edited safely: "
                                       + "; ".join(f"{e['block']}: {e['check']}" for e in failed[:3]))
            force |= bad_pages
            out, results, ours = run(force)
    for pn in sorted(results):
        report += results[pn].report
    t4 = time.perf_counter()
    layouts = {bid: lay for pr in results.values() for bid, lay in pr.layouts.items()}
    return Result(out, report, sorted(by_page), {"fold": t1 - t0, "prepare": t2 - t1, "write": t3 - t2,
                                                  "check": t4 - t3, "total": t4 - t0}, layouts)


def _redact_covers(base: bytes, covers: set[tuple]) -> tuple[bytes, dict]:
    """The base with every cover box truly redacted (H4): redact_pdf takes out the glyphs, picture pixels and paths
    under each box and verifies it, then draws a black box there, which the cover is painted over."""
    from . import redact_pdf
    marks = [redact_pdf.PageRect(p, *box) for p, box in sorted(covers)]
    try:
        r = redact_pdf.apply(base, marks)
        return r.pdf, r.report.get("pages") or {}
    except (redact_pdf.NotRedacted, ValueError) as e:
        raise Refused("check", "the old words under a cover could not be taken out of the file") from e


def _op_page(o: dict, ops: list[dict]) -> int:
    if o["op"] == "insert":
        return o["page"]
    if o["block"].startswith("new:"):
        for x in ops:
            if x["op"] == "insert" and x["id"] == o["block"]:
                return x["page"]
        return -1
    return int(o["block"].split(":", 1)[0])


def _embedded(pdf_bytes: bytes, pn: int, ours: set[str]) -> bool:
    """Every font we wrote on the page carries its program."""
    with pikepdf.open(io.BytesIO(pdf_bytes)) as pdf:
        res = po.page_resources(pdf.pages[pn - 1].obj)
        for _, fd in (res.get("/Font") or {}).items():
            base = str(fd.get("/BaseFont", "/")).lstrip("/")
            if base in ours:
                d = fd["/DescendantFonts"][0].get("/FontDescriptor")
                if d is None or "/FontFile2" not in d:
                    return False
    return True


def _save(pdf: pikepdf.Pdf) -> bytes:
    buf = io.BytesIO()
    pdf.save(buf, deterministic_id=True)
    return buf.getvalue()


def state_map(m: dict, ops: list[dict], result: Result | None) -> dict:
    """A page's block map with the operations applied: deleted blocks gone, edited ones with their new text and
    box, inserted ones added. For the editor after a preview."""
    ops = normalise(ops)
    pn = m["page"]
    states = fold([o for o in ops if _op_page(o, ops) == pn], {pn: m})
    lays = result.layouts if result is not None else {}
    out = dict(m)
    blocks = []
    for b in m["blocks"]:
        st = states.get(b["id"])
        if st is None:
            blocks.append(b)
            continue
        if st.deleted:
            continue
        nb = dict(b)
        lay = lays.get(b["id"])
        if lay is not None:
            nb["text"] = lay.text
            nb["box"] = st.box or lay.box
            nb["view"] = pdfblocks._view(nb["box"], m["crop"], m["rotation"], None)
            nb["runs"] = st.runs or nb["runs"]
            nb["lines"] = [{"text": ln.text.strip(), "baseline": round(ln.y, 2), "l": round(ln.x, 2),
                            "r": round(ln.x + ln.width, 2)} for ln in lay.lines]
        if st.align:
            nb["align"] = st.align
        blocks.append(nb)
    for st in states.values():
        if st.block is None and not st.deleted:
            lay = lays.get(st.id)
            blocks.append({"id": st.id, "page": pn, "kind": "paragraph", "box": st.box,
                           "view": pdfblocks._view(st.box, m["crop"], m["rotation"], None),
                           "text": lay.text if lay else "".join(r["text"] for r in st.runs or []),
                           "lines": [], "runs": st.runs, "size": max(r["size"] for r in st.runs or [{"size": 10}]),
                           "pitch": None, "align": st.align or "left", "indent": 0.0, "mode": "inplace", "why": None})
    out["blocks"] = blocks
    return out
