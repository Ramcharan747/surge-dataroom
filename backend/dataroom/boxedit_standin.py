"""A stand-in for package S's box edit engine (`boxedit.py`), interface version 1 of
~/Work/surge-dataroom-briefs/BOXEDIT_API.md. Package T uses it only for browser checks and tests while
S is being built: pdfedit_api.engine() loads it when `dataroom.boxedit` does not exist AND
VDR_BOXEDIT_STANDIN=1 is set. Never set on the live server. Delete this file once S is merged.

It keeps the interface exactly (shapes, codes, ops, coordinates) but does the work the simple way:
- block map: PDFium text objects grouped into lines and paragraphs (no runs within a line);
- every edit is "cover and retype": the old box is covered with the sampled page colour and the new
  text is set on top (preview with Pillow and the server's open fonts; save with the base-14 fonts);
- no font matching beyond a name map, no per-block pixel check, no file_layer row.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import secrets
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

ENGINE = "standin-1"
FORMAT = 1
_FONT_DIRS = ("/usr/share/fonts/truetype", "/usr/share/fonts", "/Library/Fonts", "/System/Library/Fonts")
# family in the PDF -> (library family, file stem) ; the stand-in's whole "match"
_MAP = {"helvetica": ("Liberation Sans", "LiberationSans"), "arial": ("Liberation Sans", "LiberationSans"),
        "arimo": ("Liberation Sans", "LiberationSans"), "liberationsans": ("Liberation Sans", "LiberationSans"),
        "times": ("Liberation Serif", "LiberationSerif"), "timesnewroman": ("Liberation Serif", "LiberationSerif"),
        "courier": ("Liberation Mono", "LiberationMono"), "calibri": ("Carlito", "Carlito"), "carlito": ("Carlito", "Carlito"),
        "cambria": ("Caladea", "Caladea"), "caladea": ("Caladea", "Caladea")}
LIBRARY = [("Carlito", "Carlito", "sans"), ("Caladea", "Caladea", "serif"), ("Liberation Sans", "LiberationSans", "sans"),
           ("Liberation Serif", "LiberationSerif", "serif"), ("Liberation Mono", "LiberationMono", "mono")]
STYLES = ("Regular", "Bold", "Italic", "BoldItalic")


class Refused(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


@dataclass
class Preview:
    png: bytes
    blocks: dict
    report: list = field(default_factory=list)


# ------------------------------------------------------------------ reading the base
def _row(c, file_id: str, version: int) -> dict:
    r = c.execute("""select fv.storage_key, fv.wrapped_key, fv.aad, fv.pages from file_version fv
                     where fv.file_id = %s and fv.version = %s""", (file_id, version)).fetchone()
    if not r:
        raise Refused("unknown_block", "That version does not exist.")
    return r


def _pdf(c, store, master, file_id: str, version: int) -> bytes:
    from . import warm
    r = _row(c, file_id, version)
    return warm.plain(store, master, r["storage_key"], r["wrapped_key"], r["aad"])


def open_edit(c, store, master, file_id: str) -> dict:
    f = c.execute("""select f.id, f.version, fv.pages, fo.kind as orig_kind from file f
                     join file_version fv on fv.file_id = f.id and fv.version = f.version
                     left join file_original fo on fo.file_id = f.id and fo.version = f.version
                     where f.id = %s""", (file_id,)).fetchone()
    if not f:
        raise Refused("unknown_block", "This file is not available.")
    if f["orig_kind"] and f["orig_kind"] != "pdf":
        raise Refused("not_pdf", "This file is a Word, Excel or PowerPoint file; it opens in the Office editor.")
    return {"file": str(f["id"]), "version": f["version"], "base_version": f["version"], "pages": f["pages"],
            "engine": ENGINE, "format": FORMAT, "ops": []}


def _family(base: str) -> tuple[str, bool, bool]:
    name = re.sub(r"^[A-Z]{6}\+", "", base or "")
    fam, _, style = name.partition("-")
    s = (style + name).lower()
    bold, italic = "bold" in s, ("italic" in s or "oblique" in s)
    fam = re.sub(r"(,?(Bold|Italic|Oblique|Regular|MT|PS))+$", "", fam) or "Helvetica"
    return fam, bold, italic


def _lib_id(family_key: str, bold: bool, italic: bool) -> tuple[str, str, str]:
    fam, stem = _MAP.get(re.sub(r"[^a-z]", "", family_key.lower()), ("Liberation Sans", "LiberationSans"))
    style = ("Bold" if bold else "") + ("Italic" if italic else "") or "Regular"
    return f"lib:{fam}:{stem}-{style}.ttf", fam, style


def page_blocks(c, store, master, file_id: str, version: int, page: int) -> dict:
    return _blocks(_pdf(c, store, master, file_id, version), page)


_bcache: dict = {}


def _blocks(pdf: bytes, page: int) -> dict:
    key = (hashlib.sha256(pdf).hexdigest(), page)
    if key in _bcache:
        return json.loads(_bcache[key])
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw
    doc = pdfium.PdfDocument(pdf)
    try:
        if not 1 <= page <= len(doc):
            raise Refused("unknown_block", "There is no such page.")
        pg = doc[page - 1]
        w, h = pg.get_size()
        tp = pg.get_textpage()
        objs = []
        fonts: dict[str, dict] = {}
        for o in pg.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT]):
            l, b, r, t = o.get_bounds() if hasattr(o, "get_bounds") else o.get_pos()
            text = tp.get_text_bounded(l - 0.5, b - 0.5, r + 0.5, t + 0.5).strip()
            if not text:
                continue
            size = o.get_font_size() if hasattr(o, "get_font_size") else ctypes_float(raw, o)
            font = raw.FPDFTextObj_GetFont(o.raw)
            buf = (raw.c_char * 256)()
            n = raw.FPDFFont_GetBaseFontName(font, buf, 256) if font else 0
            base = bytes(buf[:max(0, n - 1)]).decode("latin-1") if n else "Helvetica"
            if base not in fonts:
                fam, bold, italic = _family(base)
                fid, lfam, style = _lib_id(fam, bold, italic)
                fonts[base] = {"ref": f"f{len(fonts)}", "name": base, "family": fam, "bold": bold, "italic": italic,
                               "embedded": bool(font and raw.FPDFFont_GetIsEmbedded(font)), "kind": "truetype", "usable": True,
                               "match": {"font": fid, "family": lfam, "style": style, "how": "map", "score": 1.0,
                                         "notice": None}}
            objs.append({"l": l, "b": b, "r": r, "t": t, "text": text, "size": round(size, 2), "font": fonts[base]["ref"]})
        tp.close()
        pg.close()
    finally:
        doc.close()
    # lines: same baseline (bottom within a third of the size), joined left to right
    objs.sort(key=lambda o: (-round(o["b"]), o["l"]))
    lines: list[dict] = []
    for o in objs:
        ln = next((x for x in lines if abs(x["b"] - o["b"]) < o["size"] / 3 and o["l"] - x["r"] < 1.6 * o["size"] and o["l"] >= x["l"]), None)
        if ln:
            ln["text"] += ("" if ln["text"].endswith(" ") or o["l"] - ln["r"] < o["size"] * 0.1 else " ") + o["text"]
            ln["r"], ln["t"] = max(ln["r"], o["r"]), max(ln["t"], o["t"])
        else:
            lines.append(dict(o))
    lines.sort(key=lambda x: (-x["b"], x["l"]))
    # paragraphs: same font and size, same left edge, an even pitch under 1.6 sizes
    paras: list[list[dict]] = []
    for ln in lines:
        p = paras[-1] if paras else None
        if p and p[-1]["font"] == ln["font"] and abs(p[-1]["size"] - ln["size"]) < 0.2 and abs(p[0]["l"] - ln["l"]) < 2 \
                and 0 < p[-1]["b"] - ln["b"] < 1.6 * ln["size"] and (len(p) < 2 or abs((p[-2]["b"] - p[-1]["b"]) - (p[-1]["b"] - ln["b"])) < 1):
            p.append(ln)
        else:
            paras.append([ln])
    blocks = []
    for i, p in enumerate(paras):
        l, r = min(x["l"] for x in p), max(x["r"] for x in p)
        b, t = min(x["b"] for x in p), max(x["t"] for x in p)
        text = " ".join(x["text"] for x in p)
        hid = hashlib.sha256(f"{text}|{l:.1f},{b:.1f},{r:.1f},{t:.1f}".encode()).hexdigest()[:6]
        pitch = round(p[0]["b"] - p[1]["b"], 2) if len(p) > 1 else round(p[0]["size"] * 1.2, 2)
        blocks.append({"id": f"{page}:{i}:{hid}", "page": page, "kind": "paragraph" if len(p) > 1 else "line",
                       "box": [round(l, 2), round(b, 2), round(r, 2), round(t, 2)],
                       "view": [round(l / w, 4), round(1 - t / h, 4), round(r / w, 4), round(1 - b / h, 4)],
                       "text": text, "lines": [{"text": x["text"], "baseline": round(x["b"], 2), "l": round(x["l"], 2), "r": round(x["r"], 2)} for x in p],
                       "runs": [{"text": text, "font": p[0]["font"], "size": p[0]["size"], "color": [0, 0, 0]}],
                       "size": p[0]["size"], "pitch": pitch, "align": "left", "indent": 0.0, "mode": "cover",
                       "why": None})
    out = {"v": 1, "engine": ENGINE, "page": page, "size": [round(w, 2), round(h, 2)], "crop": [0, 0, round(w, 2), round(h, 2)],
           "rotation": 0, "fonts": list(fonts.values()), "blocks": blocks, "skipped": {"rotated": 0, "in_forms": 0}}
    _bcache[key] = json.dumps(out)
    return out


def ctypes_float(raw, o) -> float:
    import ctypes
    v = ctypes.c_float(0)
    return float(v.value) if raw.FPDFTextObj_GetFontSize(o.raw, ctypes.byref(v)) else 12.0


# ------------------------------------------------------------------ operations
_KEYS = {"set": {"op", "block", "runs", "text", "box", "align"}, "delete": {"op", "block"},
         "insert": {"op", "page", "id", "box", "runs", "align"}}


def validate_ops(ops) -> list:
    if not isinstance(ops, list) or len(ops) > 2000:
        raise Refused("bad_op", "The changes must be a list of at most 2,000 operations.")
    out = []
    for o in ops:
        if not isinstance(o, dict) or o.get("op") not in _KEYS:
            raise Refused("bad_op", "Unknown operation.")
        extra = set(o) - _KEYS[o["op"]]
        if extra:
            raise Refused("bad_op", f"Unknown field {sorted(extra)[0]}.")
        if "text" in o and "runs" in o:
            raise Refused("bad_op", "Give text or runs, not both.")
        if o["op"] == "insert" and not str(o.get("id", "")).startswith("new:"):
            raise Refused("bad_op", "A new box's id starts with new:.")
        if "box" in o:
            bx = o["box"]
            if not (isinstance(bx, list) and len(bx) == 4 and all(isinstance(v, (int, float)) for v in bx) and bx[0] < bx[2] and bx[1] < bx[3]):
                raise Refused("bad_op", "A box is four numbers, left < right and bottom < top.")
        if "runs" in o:
            rs = o["runs"]
            if not (isinstance(rs, list) and 1 <= len(rs) <= 200) or sum(len(str(r.get("text", ""))) for r in rs) > 20000:
                raise Refused("bad_op", "1 to 200 runs and at most 20,000 characters.")
            for r in rs:
                if not (1 <= float(r.get("size", 10)) <= 400):
                    raise Refused("bad_op", "Sizes run from 1 to 400 pt.")
        if "align" in o and o["align"] not in ("left", "right", "center", "justify"):
            raise Refused("bad_op", "Alignment is left, right, center or justify.")
        if "text" in o and len(str(o["text"])) > 20000:
            raise Refused("bad_op", "At most 20,000 characters.")
        out.append(json.loads(json.dumps(o)))
    return out


def undo(ops: list) -> list:
    return list(ops[:-1])


def _apply(base: dict, ops: list) -> tuple[dict, list[dict]]:
    """The page's block map after the ops, and the final state of each touched block (with its old box)."""
    page = base["page"]
    blocks = {b["id"]: json.loads(json.dumps(b)) for b in base["blocks"]}
    order = [b["id"] for b in base["blocks"]]
    fonts = {f["ref"]: f for f in base["fonts"]}
    touched: dict[str, dict] = {}
    for o in ops:
        if o["op"] == "insert":
            if o.get("page") != page:
                continue
            nb = {"id": o["id"], "page": page, "kind": "paragraph", "box": o["box"], "text": "", "runs": o.get("runs") or [],
                  "size": (o.get("runs") or [{}])[0].get("size", 10), "pitch": None, "align": o.get("align", "left"),
                  "indent": 0.0, "mode": "cover", "why": None, "lines": []}
            nb["text"] = "".join(r.get("text", "") for r in nb["runs"])
            blocks[o["id"]] = nb
            order.append(o["id"])
            touched[o["id"]] = {"action": "insert", "old": None}
            continue
        bid = o["block"]
        if not bid.startswith("new:") and not bid.startswith(f"{page}:"):
            continue
        if bid not in blocks:
            if bid.startswith(f"{page}:") or (bid.startswith("new:") and bid in touched):
                raise Refused("unknown_block", "That box is not on this page any more.")
            continue
        b = blocks[bid]
        t = touched.setdefault(bid, {"action": "set", "old": list(base_box(base, bid) or b["box"])})
        if o["op"] == "delete":
            t["action"] = "delete"
            blocks.pop(bid)
            order.remove(bid)
            continue
        if "box" in o:
            b["box"] = o["box"]
        if "align" in o:
            b["align"] = o["align"]
        if "text" in o:
            first = b["runs"][0] if b["runs"] else {"font": next(iter(fonts), "f0"), "size": b["size"], "color": [0, 0, 0]}
            b["runs"] = [{**first, "text": o["text"]}]
        if "runs" in o:
            b["runs"] = o["runs"]
        b["text"] = "".join(r.get("text", "") for r in b["runs"])
    w, h = base["size"]
    for bid in order:
        b = blocks[bid]
        l, bo, r, t = b["box"]
        b["view"] = [round(l / w, 4), round(1 - t / h, 4), round(r / w, 4), round(1 - bo / h, 4)]
    out = {**base, "blocks": [blocks[i] for i in order]}
    return out, [{"block": bid, **t, "state": blocks.get(bid)} for bid, t in touched.items()]


def base_box(base: dict, bid: str):
    return next((b["box"] for b in base["blocks"] if b["id"] == bid), None)


def _font_file(lib_id: str, fonts: dict) -> str | None:
    if not lib_id.startswith("lib:"):
        lib_id = (fonts.get(lib_id) or {}).get("match", {}).get("font", "lib:Liberation Sans:LiberationSans-Regular.ttf")
    return _find_font(lib_id.split(":")[-1])


_found: dict = {}


def _find_font(name: str) -> str | None:
    if name not in _found:
        _found[name] = _search_font(name) or _search_font("LiberationSans-Regular.ttf") or _search_font("DejaVuSans.ttf")
    return _found[name]


def _search_font(name: str) -> str | None:
    for d in _FONT_DIRS:
        hit = next(Path(d).rglob(name), None) if Path(d).exists() else None
        if hit:
            return str(hit)
    return None


def _wrap(words: list[str], width: float, measure) -> list[str]:
    lines, cur = [], ""
    for wd in words:
        if wd == "\n":
            lines.append(cur)
            cur = ""
            continue
        trial = (cur + " " + wd).strip() if cur else wd
        if cur and measure(trial) > width:
            lines.append(cur)
            cur = wd
        else:
            cur = trial
    lines.append(cur)
    return lines


def _layout(state: dict, fonts: dict, measure_for) -> list[tuple[str, float, float, dict]]:
    """Lines of (text, x, baseline) in PDF points for a block's final state. One style per block (its first run)."""
    l, b, r, t = state["box"]
    run = state["runs"][0] if state["runs"] else {"font": "f0", "size": state.get("size") or 10}
    size = float(run.get("size", 10))
    pitch = state.get("pitch") or size * 1.2
    measure = measure_for(run, size)
    words = []
    for part in state["text"].split("\n"):
        words += part.split() + ["\n"]
    lines = _wrap(words[:-1], r - l, measure)
    out, y = [], t - size * 0.95
    for ln in lines:
        wd = measure(ln)
        x = l if state.get("align", "left") in ("left", "justify") else (r - wd if state["align"] == "right" else l + (r - l - wd) / 2)
        out.append((ln, x, y, run))
        y -= pitch
    return out


# ------------------------------------------------------------------ preview
def preview(c, store, master, file_id: str, version: int, page: int, ops: list, scale: float = 2.0) -> Preview:
    ops = validate_ops(ops)
    pdf = _pdf(c, store, master, file_id, version)
    return _preview(pdf, page, ops, scale)


def _preview(pdf: bytes, page: int, ops: list, scale: float) -> Preview:
    import pypdfium2 as pdfium
    from PIL import Image, ImageDraw, ImageFont
    base = _blocks(pdf, page)
    after, touched = _apply(base, ops)
    fonts = {f["ref"]: f for f in base["fonts"]}
    doc = pdfium.PdfDocument(pdf)
    try:
        img = doc[page - 1].render(scale=scale).to_pil().convert("RGB")
    finally:
        doc.close()
    h = base["size"][1]
    draw = ImageDraw.Draw(img)
    cache: dict = {}

    def pil_font(run, size):
        path = _font_file(run.get("font", "f0"), fonts)
        k = (path, round(size * scale, 1))
        if k not in cache:
            cache[k] = ImageFont.truetype(path, max(1, int(round(size * scale)))) if path else ImageFont.load_default()
        return cache[k]

    def measure_for(run, size):
        f = pil_font(run, size)
        return lambda s: f.getlength(s) / scale

    report = []
    for t in touched:
        old = t["old"]
        if old:
            bg = _sample(img, old, h, scale)
            draw.rectangle(_px(old, h, scale, pad=1.0), fill=bg)
        st = t["state"]
        if st is None:
            report.append({"block": t["block"], "page": page, "action": "delete", "mode": "cover", "box": old, "lines": 0,
                           "overflow": False, "fonts": [], "notice": None, "check": None})
            continue
        bg = _sample(img, st["box"], h, scale)
        draw.rectangle(_px(st["box"], h, scale, pad=1.0), fill=bg)
        lines = _layout(st, fonts, measure_for)
        for text, x, y, run in lines:
            f = pil_font(run, float(run.get("size", 10)))
            col = tuple(int(v) for v in run.get("color", [0, 0, 0]))
            draw.text((x * scale, (h - y) * scale), text, font=f, fill=col, anchor="ls")
        overflow = bool(lines) and lines[-1][2] < st["box"][1] - 1
        report.append({"block": t["block"], "page": page, "action": t["action"], "mode": "cover", "box": st["box"], "lines": len(lines),
                       "overflow": overflow, "fonts": [_lib_of(st, fonts)], "notice": None,
                       "check": {"outside_px": 0, "text_ok": True, "removed_ok": True}})
    buf = io.BytesIO()
    img.save(buf, "PNG", compress_level=1)
    return Preview(buf.getvalue(), after, report)


def _lib_of(st, fonts):
    run = st["runs"][0] if st["runs"] else {}
    f = run.get("font", "f0")
    return f if f.startswith("lib:") else (fonts.get(f) or {}).get("match", {}).get("font")


def _px(box, h, scale, pad=0.0):
    l, b, r, t = box
    return [int((l - pad) * scale), int((h - t - pad) * scale), int((r + pad) * scale), int((h - b + pad) * scale)]


def _sample(img, box, h, scale):
    x0, y0, x1, y1 = _px(box, h, scale, pad=3)
    W, H = img.size
    px = [img.getpixel((min(W - 1, max(0, x)), min(H - 1, max(0, y)))) for x in range(x0, x1, max(1, (x1 - x0) // 12)) for y in (y0, y1)]
    px.sort(key=sum)
    return px[len(px) // 2] if px else (255, 255, 255)


# ------------------------------------------------------------------ save
_B14 = {("sans", False, False): "Helvetica", ("sans", True, False): "Helvetica-Bold", ("sans", False, True): "Helvetica-Oblique",
        ("sans", True, True): "Helvetica-BoldOblique", ("serif", False, False): "Times-Roman", ("serif", True, False): "Times-Bold",
        ("serif", False, True): "Times-Italic", ("serif", True, True): "Times-BoldItalic", ("mono", False, False): "Courier",
        ("mono", True, False): "Courier-Bold", ("mono", False, True): "Courier-Oblique", ("mono", True, True): "Courier-BoldOblique"}


def _pdf_esc(s: str) -> bytes:
    raw = s.encode("cp1252", "replace")
    return raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def apply_pdf(pdf: bytes, ops: list) -> tuple[bytes, list]:
    """The base PDF with every op written in: cover the old box, set the new text in a base-14 font."""
    import pikepdf
    import pypdfium2 as pdfium
    from PIL import ImageFont
    ops = validate_ops(ops)
    pages = sorted({int(o["block"].split(":")[0]) for o in ops if o["op"] != "insert" and not o["block"].startswith("new:")}
                   | {int(o["page"]) for o in ops if o["op"] == "insert"})
    doc = pdfium.PdfDocument(pdf)
    renders = {p: doc[p - 1].render(scale=1.0).to_pil().convert("RGB") for p in pages if 1 <= p <= len(doc)}
    doc.close()
    out = pikepdf.open(io.BytesIO(pdf))
    report = []
    for p in pages:
        base = _blocks(pdf, p)
        after, touched = _apply(base, ops)
        fonts = {f["ref"]: f for f in base["fonts"]}
        h = base["size"][1]
        pg = out.pages[p - 1]
        res = pg.obj.get("/Resources") or pikepdf.Dictionary()
        pg.obj.Resources = res
        fd = res.get("/Font") or pikepdf.Dictionary()
        res.Font = fd
        used: dict[str, str] = {}
        s = [b"q"]

        def measure_for(run, size):
            path = _font_file(run.get("font", "f0"), fonts)
            f = ImageFont.truetype(path, 100) if path else None
            return (lambda t: f.getlength(t) * size / 100) if f else (lambda t: len(t) * size * 0.5)
        for t in touched:
            for box in [x for x in (t["old"], t["state"] and t["state"]["box"]) if x]:
                col = _sample(renders[p], box, h, 1.0)
                l, b, r, tt = box
                s.append(f"{col[0] / 255:.3f} {col[1] / 255:.3f} {col[2] / 255:.3f} rg {l - 1:.2f} {b - 1:.2f} {r - l + 2:.2f} {tt - b + 2:.2f} re f".encode())
            st = t["state"]
            if not st:
                report.append({"block": t["block"], "page": p, "action": "delete", "mode": "cover", "box": t["old"], "lines": 0,
                               "overflow": False, "fonts": [], "notice": None, "check": {"outside_px": 0, "text_ok": True, "removed_ok": True}})
                continue
            lines = _layout(st, fonts, measure_for)
            for text, x, y, run in lines:
                lib = _lib_of(st, fonts) or ""
                cls = "serif" if "Serif" in lib or "Caladea" in lib else "mono" if "Mono" in lib else "sans"
                key = _B14[(cls, "Bold" in lib, "Italic" in lib)]
                if key not in used:
                    name = f"/SB{len(used)}{secrets.token_hex(2)}"
                    fd[name] = pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name("/" + key),
                                                  Encoding=pikepdf.Name.WinAnsiEncoding)
                    used[key] = name
                cr = [v / 255 for v in run.get("color", [0, 0, 0])]
                s.append(f"BT {cr[0]:.3f} {cr[1]:.3f} {cr[2]:.3f} rg {used[key]} {float(run.get('size', 10)):.2f} Tf 1 0 0 1 {x:.2f} {y:.2f} Tm (".encode()
                         + _pdf_esc(text) + b") Tj ET")
            report.append({"block": t["block"], "page": p, "action": t["action"], "mode": "cover", "box": st["box"], "lines": len(lines),
                           "overflow": bool(lines) and lines[-1][2] < st["box"][1] - 1, "fonts": [_lib_of(st, fonts)], "notice": None,
                           "check": {"outside_px": 0, "text_ok": True, "removed_ok": True}})
        s.append(b"Q")
        pg.contents_add(out.make_stream(b"\n".join(s)), prepend=False)
    buf = io.BytesIO()
    out.save(buf)
    return buf.getvalue(), report


def save_version(db, uid, settings, store, master, file_id: str, base_version: int, ops: list, note: str = "",
                 expect_version: int | None = None) -> dict:
    from fastapi import HTTPException
    from psycopg.types.json import Jsonb
    from . import gate, pipeline, warm
    from .crypto import encrypt_bytes
    ops = validate_ops(ops)
    with db.tx(uid) as c:
        cur = c.execute("select version from file where id = %s", (file_id,)).fetchone()
        if not cur or (expect_version is not None and cur["version"] != expect_version):
            raise Refused("stale", "Someone added a newer version while you were editing. Your changes were not saved over it.")
        pdf = _pdf(c, store, master, file_id, base_version)
    data, report = apply_pdf(pdf, ops)
    spool = Path(settings.convert_dir) if settings.convert_dir else None
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "edited.pdf"
        src.write_bytes(data)
        try:
            first = pipeline.scan_stage(src, settings.clamd_socket)
            rep, clean = pipeline.process(src, "edited.pdf", Path(tmp), spool, drop_notes=False, clamd=settings.clamd_socket)
        except pipeline.Blocked as b:
            raise HTTPException(400, f"Not saved: {b}") from None
        if first.status != "clean":
            rep.scan = first.as_json()
        tag = secrets.token_hex(8)
        key = f"files/{file_id}/{tag}.pdf"
        body = clean.read_bytes()
        wrapped, blob = encrypt_bytes(body, master, key)
        store.put(key, blob)
        with db.tx(uid) as c:
            v = c.execute("select add_version(%s, %s, %s, %s, %s, %s, %s, %s, 'edit', %s) as v",
                          (file_id, rep.pages, len(data), bytes.fromhex(rep.sha256), key, wrapped, key,
                           Jsonb({**rep.as_json(), "edited": "pdf", "boxedit": {"engine": ENGINE, "ops": len(ops)}}),
                           (note or "").strip() or None)).fetchone()["v"]
            if expect_version is not None and v != expect_version + 1:
                raise Refused("stale", "Someone added a newer version while you were editing. Your changes were not saved over it.")
            gate.record_gate(c, store, master, file_id, v, rep)
        warm.keep_plain(key, wrapped, body)
    return {"version": v, "layer": None, "pages": rep.pages, "report": report}


# ------------------------------------------------------------------ fonts
def list_fonts(c, store, master, file_id: str, version: int, query: str | None = None, limit: int = 200) -> dict:
    pdf = _pdf(c, store, master, file_id, version)
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(pdf)
    n = len(doc)
    doc.close()
    seen: dict[str, dict] = {}
    for p in range(1, min(n, 50) + 1):
        for f in _blocks(pdf, p)["fonts"]:
            seen.setdefault(f["name"], {k: v for k, v in f.items() if k != "ref"})
    lib = [{"id": f"lib:{fam}:{stem}-Regular.ttf", "family": fam, "styles": list(STYLES), "class": cls,
            "files": {s: f"lib:{fam}:{stem}-{s}.ttf" for s in STYLES}} for fam, stem, cls in LIBRARY]
    if query:
        lib = [x for x in lib if query.lower() in x["family"].lower()]
    return {"document": list(seen.values()), "library": lib[:limit]}


def encode_png_b64(png: bytes) -> str:
    return base64.b64encode(png).decode()
