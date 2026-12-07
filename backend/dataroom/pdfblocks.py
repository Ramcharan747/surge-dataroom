"""The box editor's block map: paragraphs and single lines of a PDF page, with their fonts (package S).

A run is one top-level PDFium text object (one text-showing operator in the page's content stream). Runs on
one baseline become a line, cut where the gap is wider than GAP_EM font sizes (the next column or cell).
Lines become paragraphs with pdfedit.py's rules, which the Draw lane has used since 12 Nov: same look (the
font and size of most of the line's letters), same left edge (only the first line may sit in or out), an
even line pitch, and a line well short of the column's widest (SHORT) ends its paragraph. pdfedit.py works
on LibreOffice's drawing XML and is retired by package V, so the rules are restated here on PDF runs rather
than imported (as Phase 0 M4 did; package Y's analysis.py has the same code for its record).

What the map leaves out, and counts in `skipped`: turned or mirrored text, text inside form XObjects, and
invisible text (render mode 3, an OCR layer). Pages with none of their own text have no blocks.

Each block also says how it can be edited (`mode`): `inplace` when every font in it can be read (widths,
codes) by pdfobjects.Font, else `cover` (cover and retype) with the reason.

`page_map` is pure (bytes in, JSON-ready dict out). `blocks_for` is the one place the box editor gets a map
from: the stored map made by the `block_map` job, else made now. When package Y's analysis is on main this
is the function to switch to its record (see docs/DECISIONS.md, "Box edit engine").
"""
from __future__ import annotations

import ctypes
import hashlib
import io
import math
import threading
from collections import Counter
from dataclasses import dataclass, field

import pypdfium2 as pdfium
import pypdfium2.raw as R

from . import pdffonts

try:
    from .copies import _pdfium as _PDFIUM
except Exception:  # noqa: BLE001 - outside the app (tools, Phase 0 scripts)
    _PDFIUM = threading.Lock()

VERSION = 1           # of the map's shape and rules: part of the engine version
SHORT = 0.75          # a line narrower than this share of the column's widest line ends its paragraph
GAP_EM = 1.6          # a horizontal gap wider than this many font sizes ends a line (next column or cell)
MAX_RUNS = 20000      # a page with more text objects than this is not mapped (a drawing set in text)


@dataclass
class Run:
    tidx: int
    l: float
    b: float
    r: float
    t: float
    font: int             # index into the page's fonts
    size: float           # effective size in page space
    matrix: tuple
    text: str
    mode: int
    color: tuple

    @property
    def baseline(self) -> float:
        return self.matrix[5]

    @property
    def upright(self) -> bool:
        a, b, c, d = self.matrix[:4]
        return abs(b) < 1e-3 and abs(c) < 1e-3 and a > 0 and d > 0


@dataclass
class Line:
    runs: list[Run]

    @property
    def l(self):
        return min(r.l for r in self.runs)

    @property
    def r(self):
        return max(r.r for r in self.runs)

    @property
    def baseline(self):
        return Counter(round(r.baseline, 1) for r in self.runs).most_common(1)[0][0]

    @property
    def key(self):
        """The look of most of the line's letters: (font, size)."""
        c = Counter()
        for r in self.runs:
            c[(r.font, round(r.size, 1))] += len(r.text.strip()) or 1
        return c.most_common(1)[0][0]

    @property
    def size(self):
        return self.key[1]

    def pieces(self) -> list[tuple[Run, str]]:
        """The runs with the text each contributes, a space added where the gap between two runs is a space."""
        out, prev = [], None
        for r in self.runs:
            txt = r.text
            if prev is not None and r.l - prev.r > 0.15 * r.size and not out[-1][1].endswith(" ") and not txt.startswith(" "):
                out[-1] = (out[-1][0], out[-1][1] + " ")
            out.append((r, txt))
            prev = r
        return out

    @property
    def text(self) -> str:
        return "".join(t for _, t in self.pieces())


@dataclass
class Block:
    lines: list[Line] = field(default_factory=list)

    @property
    def runs(self):
        return [r for ln in self.lines for r in ln.runs]

    @property
    def bbox(self):
        rs = self.runs
        return (min(r.l for r in rs), min(r.b for r in rs), max(r.r for r in rs), max(r.t for r in rs))

    @property
    def pitch(self):
        if len(self.lines) < 2:
            return None
        return (self.lines[0].baseline - self.lines[-1].baseline) / (len(self.lines) - 1)


# --------------------------------------------------------------------------------------------- reading
def _font_name(fh) -> str:
    n = R.FPDFFont_GetBaseFontName(fh, None, 0)
    if n <= 0:
        return ""
    buf = ctypes.create_string_buffer(n)
    R.FPDFFont_GetBaseFontName(fh, buf, n)
    return buf.value.decode("utf-8", "replace")


def _font_data(fh) -> bytes:
    n = ctypes.c_size_t()
    if not R.FPDFFont_GetFontData(fh, None, 0, n) or n.value <= 0 or n.value > 50_000_000:
        return b""
    buf = (ctypes.c_uint8 * n.value)()
    R.FPDFFont_GetFontData(fh, buf, n.value, n)
    return bytes(buf)


def _obj_text(obj, tp) -> str:
    n = R.FPDFTextObj_GetText(obj, tp, None, 0)
    if n <= 2:
        return ""
    buf = (ctypes.c_ushort * (n // 2))()
    R.FPDFTextObj_GetText(obj, tp, buf, n)
    return bytes(buf).decode("utf-16-le", "replace").rstrip("\x00").replace("\x02", "-").replace("￾", "")


def _bounds(obj):
    l, b, r, t = (ctypes.c_float() for _ in range(4))
    R.FPDFPageObj_GetBounds(obj, l, b, r, t)
    return l.value, b.value, r.value, t.value


def _form_text(obj, depth=0) -> int:
    n = 0
    for i in range(R.FPDFFormObj_CountObjects(obj)):
        o = R.FPDFFormObj_GetObject(obj, i)
        t = R.FPDFPageObj_GetType(o)
        if t == R.FPDF_PAGEOBJ_TEXT:
            n += 1
        elif t == R.FPDF_PAGEOBJ_FORM and depth < 8:
            n += _form_text(o, depth + 1)
    return n


def font_key(name: str, data: bytes) -> str:
    """A font's address: its program's bytes when embedded (the same subset in two files is one font), else its
    name. The same rule as package Y's analysis.font_key."""
    return "sha256:" + hashlib.sha256(data).hexdigest() if data else "name:" + name


class FontCache:
    """Matches per document: each PDF font is matched once, whichever page it is on (plan 14.6)."""

    def __init__(self, lib: pdffonts.Library | None, pdf_fonts: dict | None = None):
        self.lib = lib
        self.pdf_fonts = pdf_fonts or {}          # BaseFont name -> (subtype, problem) from pikepdf
        self.done: dict[str, dict] = {}

    def describe(self, fh, chars: str) -> dict:
        name = _font_name(fh)
        embedded = bool(R.FPDFFont_GetIsEmbedded(fh))
        data = _font_data(fh) if embedded else b""
        key = font_key(name, data)
        got = self.done.get(key)
        if got is not None:
            return got
        flags = int(R.FPDFFont_GetFlags(fh))
        weight = int(R.FPDFFont_GetWeight(fh))
        fam, bold, italic = pdffonts.split_name(name)
        bold = bold or weight >= 600
        sub, problem = self.pdf_fonts.get(pdffonts.strip_subset(name)) or self.pdf_fonts.get("*", ("", ""))
        kind = {"/Type0": "type0", "/Type3": "type3", "/TrueType": "truetype", "/Type1": "type1",
                "/MMType1": "type1"}.get(sub, "unknown")
        if kind == "type3" and not problem:
            problem = "Type 3 font"
        match = None
        if self.lib is not None:
            fp = None
            if embedded and kind != "type3":
                try:
                    fp = pdffonts.pdf_fingerprint(fh, chars)
                except Exception:  # noqa: BLE001 - a font PDFium cannot draw is matched by name and class only
                    fp = None
            match = self.lib.match(name if not bold or "bold" in name.lower() else name + "-Bold", flags, fp)
        d = {"key": key, "name": name, "family": fam, "bold": bold, "italic": italic or bool(flags & 64),
             "embedded": embedded, "kind": kind, "usable": not problem, "problem": problem or None,
             "flags": flags, "match": match}
        self.done[key] = d
        return d


def pdf_font_kinds(pdf_bytes: bytes) -> dict[str, tuple[str, str]]:
    """BaseFont name -> (Subtype, problem or '') for every font the document's pages use, read with pikepdf and
    pdfobjects.Font (whose `problem` says the codes, widths or positions cannot be read reliably)."""
    import pikepdf

    from . import pdfobjects as po
    out: dict[str, tuple[str, str]] = {}
    try:
        with pikepdf.open(io.BytesIO(pdf_bytes)) as pdf:
            for page in pdf.pages:
                res = po.page_resources(page.obj)
                fonts = res.get("/Font") if res is not None else None
                if not isinstance(fonts, pikepdf.Dictionary):
                    continue
                for _, fd in fonts.items():
                    if not isinstance(fd, pikepdf.Dictionary):
                        continue
                    base = pdffonts.strip_subset(str(fd.get("/BaseFont", "/")).lstrip("/"))
                    if base in out:
                        continue
                    try:
                        prob = po.Font(fd).problem
                    except Exception as e:  # noqa: BLE001
                        prob = f"unreadable font ({type(e).__name__})"
                    out[base] = (str(fd.get("/Subtype", "")), prob)
    except Exception:  # noqa: BLE001 - pikepdf cannot parse the file: nothing can be edited in place
        return {"*": ("", "the file's structure cannot be read")}
    return out


def page_runs(page, tp):
    """(runs, fonts handles by index, chars by font index, skipped counts)."""
    runs: list[Run] = []
    handles: list = []
    index: dict[int, int] = {}
    chars: dict[int, set] = {}
    skipped = Counter()
    n = R.FPDFPage_CountObjects(page.raw)
    tidx = 0
    for i in range(n):
        o = R.FPDFPage_GetObject(page.raw, i)
        t = R.FPDFPageObj_GetType(o)
        if t == R.FPDF_PAGEOBJ_FORM:
            k = _form_text(o)
            if k:
                skipped["in_forms"] += k
            continue
        if t != R.FPDF_PAGEOBJ_TEXT:
            continue
        if tidx >= MAX_RUNS:
            skipped["too_many"] += 1
            continue
        fh = R.FPDFTextObj_GetFont(o)
        addr = ctypes.cast(fh, ctypes.c_void_p).value or 0
        if addr not in index:
            index[addr] = len(handles)
            handles.append(fh)
        fi = index[addr]
        fs = ctypes.c_float()
        R.FPDFTextObj_GetFontSize(o, fs)
        m = R.FS_MATRIX()
        R.FPDFPageObj_GetMatrix(o, m)
        mx = (m.a, m.b, m.c, m.d, m.e, m.f)
        txt = _obj_text(o, tp.raw)
        mode = int(R.FPDFTextObj_GetTextRenderMode(o))
        c = [ctypes.c_uint() for _ in range(4)]
        if mode in (1, 5):
            R.FPDFPageObj_GetStrokeColor(o, *c)
        else:
            R.FPDFPageObj_GetFillColor(o, *c)
        l, b, r, tt = _bounds(o)
        run = Run(tidx, l, b, r, tt, fi, fs.value * (math.hypot(mx[2], mx[3]) or 1.0), mx, txt, mode,
                  (c[0].value, c[1].value, c[2].value))
        tidx += 1
        if not txt.strip():
            continue
        if mode == 3:
            skipped["invisible"] += 1
            continue
        if not run.upright:
            skipped["rotated"] += 1
            continue
        chars.setdefault(fi, set()).update(txt)
        runs.append(run)
    return runs, handles, chars, skipped


def lines_of(runs: list[Run]) -> list[Line]:
    """Runs on one baseline, left to right, cut at gaps wider than GAP_EM font sizes."""
    rows: list[list[Run]] = []
    for r in sorted(runs, key=lambda r: (-r.baseline, r.l)):
        for row in rows:
            if abs(row[0].baseline - r.baseline) < 0.25 * max(r.size, row[0].size):
                row.append(r)
                break
        else:
            rows.append([r])
    out = []
    for row in rows:
        row.sort(key=lambda r: r.l)
        cur = [row[0]]
        for r in row[1:]:
            if r.l - cur[-1].r > GAP_EM * max(r.size, cur[-1].size) or r.l < cur[-1].l + 0.01 and r.r <= cur[-1].r:
                out.append(Line(cur))
                cur = [r]
            else:
                cur.append(r)
        out.append(Line(cur))
    return out


def _fits(blk: Block, ln: Line) -> bool:
    last = blk.lines[-1]
    if ln.key != last.key:
        return False
    tol = 0.15 * ln.size + 0.3
    same_left = abs(ln.l - last.l) <= 0.15 * ln.size or (len(blk.lines) == 1 and abs(ln.l - last.l) < 3 * ln.size)
    # right-aligned and centred paragraphs: every line ends (or is centred) where the one above does
    same_right = abs(ln.r - last.r) < tol and all(abs(x.r - last.r) < tol for x in blk.lines)
    same_mid = abs((ln.l + ln.r) - (last.l + last.r)) < 2 * tol and all(abs((x.l + x.r) - (last.l + last.r)) < 2 * tol for x in blk.lines)
    if not (same_left or same_right or same_mid):
        return False
    if ln.r < blk.lines[0].l or ln.l > blk.lines[0].r:
        return False
    dy = last.baseline - ln.baseline
    if not 0 < dy < 1.6 * ln.size:
        return False
    return len(blk.lines) < 2 or abs(dy - blk.pitch) < 0.05 * ln.size + 0.3


def blocks_of(lines: list[Line]) -> list[Block]:
    """Paragraphs (pdfedit.py's rules) and single lines."""
    lines = sorted(lines, key=lambda l: (-l.baseline, l.l))
    full: dict[tuple, float] = {}
    for ln in lines:
        k = (round(ln.l), ln.key)
        full[k] = max(full.get(k, 0), ln.r - ln.l)
    open_: list[Block] = []
    done: list[Block] = []
    for ln in lines:
        target = None
        for blk in open_:
            if _fits(blk, ln):
                prev = blk.lines[-1]
                body = blk.lines[1] if len(blk.lines) > 1 else prev
                widest = max(full.get((round(body.l), prev.key), 0), *(x.r - x.l for x in blk.lines))
                if prev.r - prev.l < SHORT * widest:
                    continue
                target = blk
                break
        if target:
            target.lines.append(ln)
        else:
            nb = Block([ln])
            open_.append(nb)
            done.append(nb)
        open_ = [b for b in open_ if b.lines[-1].baseline - ln.baseline < 3 * ln.size]
    return done


def _align(blk: Block) -> tuple[str, float]:
    """(alignment, first-line indent) from where the lines start and end."""
    ls = blk.lines
    if len(ls) == 1:
        return "left", 0.0
    tol = 0.15 * ls[0].size + 0.3
    body = ls[1:]
    same_left_body = max(x.l for x in body) - min(x.l for x in body) < tol
    same_left_all = max(x.l for x in ls) - min(x.l for x in ls) < tol
    same_right = max(x.r for x in ls) - min(x.r for x in ls) < tol
    mids = [(x.l + x.r) / 2 for x in ls]
    if same_left_body and len(ls) >= 3 and max(x.r for x in ls[:-1]) - min(x.r for x in ls[:-1]) < tol:
        return "justify", ls[0].l - ls[1].l
    if not same_left_all and same_right:
        return "right", 0.0
    if not same_left_all and max(mids) - min(mids) < tol:
        return "center", 0.0
    if same_left_body:
        return "left", ls[0].l - ls[1].l
    return "left", 0.0


def _join_runs(blk: Block, fonts_ref: list[str]) -> tuple[str, list[dict]]:
    """The block's text and its style runs. Lines are joined with a space; a hyphen that ends a line before a
    lower-case word is a soft hyphen (U+00AD) in the text, shown only when the word breaks there again."""
    runs: list[dict] = []
    text = ""
    for k, ln in enumerate(blk.lines):
        pieces = ln.pieces()
        if k > 0 and text:
            first = ln.text.lstrip()[:1]
            if text.endswith("-") and len(text) > 1 and text[-2].isalpha() and first.islower():
                text = text[:-1] + "­"
                runs[-1]["text"] = runs[-1]["text"][:-1] + "­"
            elif not text.endswith(" "):
                text += " "
                runs[-1]["text"] += " "
        for r, t in pieces:
            if k == 0 and r is pieces[0][0]:
                t = t.lstrip()
            if r is pieces[-1][0]:
                t = t.rstrip()
            if not t:
                continue
            if text.endswith(" ") and t.startswith(" "):
                t = t.lstrip()
                if not t:
                    continue
            style = {"font": fonts_ref[r.font], "size": round(r.size, 2), "color": list(r.color)}
            if runs and all(runs[-1][k2] == v for k2, v in style.items()):
                runs[-1]["text"] += t
            else:
                runs.append({"text": t, **style})
            text += t
    return text, runs


def _view(box, crop, rot, size):
    """A user-space box as fractions [x0, y0, x1, y1] of the page as shown (crop and rotation applied, origin
    top left)."""
    x0, y0, x1, y1 = crop
    w, h = x1 - x0, y1 - y0
    l, b, r, t = box
    pts = [((px - x0) / w, (y1 - py) / h) for px, py in ((l, b), (r, t))]
    (u0, v0), (u1, v1) = pts
    u0, u1 = sorted((u0, u1))
    v0, v1 = sorted((v0, v1))
    rot %= 360
    if rot == 90:
        u0, v0, u1, v1 = 1 - v1, u0, 1 - v0, u1
    elif rot == 180:
        u0, v0, u1, v1 = 1 - u1, 1 - v1, 1 - u0, 1 - v0
    elif rot == 270:
        u0, v0, u1, v1 = v0, 1 - u1, v1, 1 - u0
    return [round(max(0.0, min(1.0, v)), 5) for v in (u0, v0, u1, v1)]


def block_id(page_no: int, k: int, text: str, box) -> str:
    h = hashlib.sha1((text + "|" + ",".join(f"{v:.1f}" for v in box)).encode()).hexdigest()[:6]
    return f"{page_no}:{k}:{h}"


def page_map(doc: pdfium.PdfDocument, page_no: int, fonts: FontCache) -> dict:
    """The block map of page `page_no` (1-based) of an open PDFium document."""
    page = doc[page_no - 1]
    tp = page.get_textpage()
    try:
        crop = tuple(page.get_cropbox())
        media = tuple(page.get_mediabox())
        rot = page.get_rotation()
        runs, handles, chars, skipped = page_runs(page, tp)
        descs = [fonts.describe(fh, "".join(chars.get(i, ()))) for i, fh in enumerate(handles)]
        refs: dict[str, str] = {}
        page_fonts = []
        fonts_ref = []
        for d in descs:
            if d["key"] not in refs:
                refs[d["key"]] = f"f{len(page_fonts)}"
                page_fonts.append({"ref": refs[d["key"]], **{k: v for k, v in d.items() if k not in ("flags",)}})
            fonts_ref.append(refs[d["key"]])
        blocks = blocks_of(lines_of(runs))
        blocks.sort(key=lambda b: (-round(b.bbox[3], 0), b.bbox[0]))
        out = []
        for k, blk in enumerate(blocks):
            text, sruns = _join_runs(blk, fonts_ref)
            if not text.strip():
                continue
            box = tuple(round(v, 2) for v in blk.bbox)
            align, indent = _align(blk)
            bad = sorted({descs[r.font]["problem"] for r in blk.runs if descs[r.font]["problem"]})
            clip = any(r.mode >= 4 for r in blk.runs)
            why = "; ".join(bad + (["clipping text"] if clip else []))
            out.append({
                "id": block_id(page_no, k, text, box), "page": page_no,
                "kind": "paragraph" if len(blk.lines) > 1 else "line",
                "box": list(box), "view": _view(box, crop, rot, None), "text": text,
                "lines": [{"text": ln.text.strip(), "baseline": round(ln.baseline, 2), "l": round(ln.l, 2), "r": round(ln.r, 2)}
                          for ln in blk.lines],
                "runs": sruns, "size": blk.lines[0].size, "pitch": round(blk.pitch, 3) if blk.pitch else None,
                "align": align, "indent": round(indent, 2),
                "mode": "cover" if why else "inplace", "why": why or None,
                "tidx": [r.tidx for r in blk.runs],
                "run_boxes": [[round(r.l, 2), round(r.b, 2), round(r.r, 2), round(r.t, 2)] for r in blk.runs],
            })
        return {"v": VERSION, "page": page_no, "size": [round(media[2] - media[0], 2), round(media[3] - media[1], 2)],
                "crop": [round(v, 2) for v in crop], "media": [round(v, 2) for v in media], "rotation": rot,
                "fonts": page_fonts, "blocks": out,
                "skipped": {"rotated": skipped["rotated"], "in_forms": skipped["in_forms"],
                            "invisible": skipped["invisible"], "too_many": skipped["too_many"]}}
    finally:
        tp.close()
        page.close()


def document_map(pdf_bytes: bytes, pages: list[int] | None = None, lib: pdffonts.Library | None = None) -> list[dict]:
    """Block maps of the given pages (1-based; all when None). `lib` defaults to the process's library."""
    lib = lib if lib is not None else pdffonts.library()
    fonts = FontCache(lib, pdf_font_kinds(pdf_bytes))
    with _PDFIUM:                       # PDFium is not safe from two threads at once (copies.py; security review L17)
        doc = pdfium.PdfDocument(pdf_bytes)
        try:
            n = len(doc)
            return [page_map(doc, p, fonts) for p in (pages or range(1, n + 1)) if 1 <= p <= n]
        finally:
            doc.close()


def public(m: dict) -> dict:
    """The map as package T gets it: without the engine's own fields (run indexes, run boxes, font keys)."""
    out = {k: v for k, v in m.items() if k != "fonts" and k != "blocks"}
    out["fonts"] = [{k: v for k, v in f.items() if k not in ("key", "problem")} for f in m["fonts"]]
    out["blocks"] = [{k: v for k, v in b.items() if k not in ("tidx", "run_boxes")} for b in m["blocks"]]
    return out
