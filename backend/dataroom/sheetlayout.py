"""A workbook as a layout: what the sheet viewer draws from.

Runs only inside the document service (convert.py), never in the API. LibreOffice opens the
upload and saves it as one flat XML file (.fods); this module reads that XML and writes plain JSON:

    {"v": 1, "sheets": [{
        "name": "Model", "hidden": false,
        "cols": [61.0, 244.2, ...],          width of each column in CSS px (96 to the inch)
        "rows": [20.0, 20.0, ...],           height of each row
        "hidden_cols": [3], "hidden_rows": [],
        "merges": [[row, col, rows, cols], ...],
        "freeze": [rows, cols],
        "styles": [{"font": "Arial", "size": 10.0, "bold": false, "italic": false, "color": "#000000",
                    "fill": null, "align": "right", "valign": "bottom", "wrap": false,
                    "borders": [top, right, bottom, left]}, ...],      a border is [px, "#rrggbb"] or null
        "cells": [[row, col, style, "1,234.5"], ...]}]}

The text of a cell is what the spreadsheet shows (the number already formatted), never the stored
value, and formulas are not read at all. LibreOffice formats every number itself when it saves, from
the stored value and the number format, so the text is always the full number: never the "###" a
spreadsheet shows in a column too narrow for it, even when the uploaded file stored that.

Frozen panes are not in the flat XML (LibreOffice without a window writes no view settings); they are
read from the uploaded file itself (panes()).

The API checks the layout (sheet.load) and adds Ram's column rule before storing it (sheet.fit_columns):
"widened": [[column, width in the file, width drawn], ...] and "shrunk": [[row, column], ...]. Rows and columns are 0-based. Charts, pictures, comments,
conditional formatting and colours that come from a number format ("[Red]") are not carried over.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

MAX_SHEETS = 60
MAX_ROWS = 60_000          # per sheet, after trailing empty rows are dropped
MAX_COLS = 1_000
MAX_CELLS = 1_500_000      # cells with text or their own look, whole workbook
MAX_TEXT = 2_000           # characters kept of one cell

NS = {
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
    "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    "style": "urn:oasis:names:tc:opendocument:xmlns:style:1.0",
    "fo": "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0",
    "config": "urn:oasis:names:tc:opendocument:xmlns:config:1.0",
}


def q(name: str) -> str:
    p, n = name.split(":")
    return "{%s}%s" % (NS[p], n)


class TooLarge(Exception):
    """The workbook is past what the sheet viewer draws. It is still shown as pages."""


_LEN = re.compile(r"^(-?[\d.]+)(in|cm|mm|pt|px)$")
_PER_INCH = {"in": 1.0, "cm": 2.54, "mm": 25.4, "pt": 72.0, "px": 96.0}


def px(v: str | None, default: float = 0.0) -> float:
    m = _LEN.match(v or "")
    return round(float(m.group(1)) / _PER_INCH[m.group(2)] * 96.0, 2) if m else default


def _colour(v: str | None) -> str | None:
    return v.lower() if v and re.fullmatch(r"#[0-9a-fA-F]{6}", v) else None


def _border(v: str | None):
    """'0.74pt solid #000000' -> [1, '#000000']; 'none' or nothing -> None."""
    if not v or v.startswith("none"):
        return None
    parts = v.split()
    col = next((_colour(p) for p in parts if p.startswith("#")), None) or "#000000"
    w = px(parts[0], 1.0)
    return [1 if w < 1.6 else 2 if w < 2.6 else 3, col]


def _style_props(el) -> dict:
    """The properties one <style:style> sets itself (nothing inherited)."""
    out: dict = {}
    cell, para, text = el.find(q("style:table-cell-properties")), el.find(q("style:paragraph-properties")), el.find(q("style:text-properties"))
    if cell is not None:
        g = cell.get
        if g(q("fo:background-color")):
            out["fill"] = _colour(g(q("fo:background-color")))          # "transparent" -> None
        if g(q("fo:wrap-option")):
            out["wrap"] = g(q("fo:wrap-option")) == "wrap"
        if g(q("style:vertical-align")):
            out["valign"] = {"top": "top", "middle": "middle"}.get(g(q("style:vertical-align")), "bottom")
        if g(q("style:text-align-source")):
            out["fixed"] = g(q("style:text-align-source")) == "fix"
        if g(q("fo:border")) is not None:
            out["borders"] = [_border(g(q("fo:border")))] * 4
        else:
            sides = [g(q("fo:border-" + s)) for s in ("top", "right", "bottom", "left")]
            if any(s is not None for s in sides):
                out["borders"] = [_border(s) for s in sides]
    if para is not None and para.get(q("fo:text-align")):
        out["align"] = {"start": "left", "left": "left", "end": "right", "right": "right", "center": "center",
                        "justify": "left"}.get(para.get(q("fo:text-align")), "left")
    if text is not None:
        g = text.get
        if g(q("fo:color")):
            out["color"] = _colour(g(q("fo:color"))) or "#000000"
        if g(q("style:font-name")) or g(q("fo:font-family")):
            out["font"] = (g(q("style:font-name")) or g(q("fo:font-family"))).strip("'\"")[:60]
        if g(q("fo:font-size")):
            out["size"] = round(px(g(q("fo:font-size")), 13.33) * 72 / 96, 2)
        if g(q("fo:font-weight")):
            out["bold"] = g(q("fo:font-weight")) in ("bold", "600", "700", "800", "900")
        if g(q("fo:font-style")):
            out["italic"] = g(q("fo:font-style")) in ("italic", "oblique")
    return out


_BASE = {"font": "Liberation Sans", "size": 10.0, "bold": False, "italic": False, "color": "#000000", "fill": None,
         "align": None, "valign": "bottom", "wrap": False, "borders": [None, None, None, None], "fixed": False}


def _text_of(cell) -> str:
    lines = []
    for p in cell.iterchildren(q("text:p")):
        parts = []
        for node in p.iter():
            if node.tag == q("text:s"):
                parts.append(" " * int(node.get(q("text:c"), "1")))
            elif node.tag == q("text:tab"):
                parts.append("    ")
            elif node.tag == q("text:line-break"):
                parts.append("\n")
            if node.text and node.tag != q("text:s"):
                parts.append(node.text)
            if node is not p and node.tail:
                parts.append(node.tail)
        lines.append("".join(parts))
    return "\n".join(lines)[:MAX_TEXT]


def parse(fods: Path) -> dict:
    """Read LibreOffice's flat XML into the layout. Streams, so a large workbook is never held whole."""
    from lxml import etree

    styles: dict[str, dict] = {}            # name -> own properties, with "parent"
    col_w: dict[str, float] = {}
    row_h: dict[str, float] = {}
    hidden_tables: set[str] = set()
    freeze: dict[str, list[int]] = {}
    sheets: list[dict] = []
    total = 0
    resolved: dict[str, dict] = {}

    def look(name: str | None) -> dict:
        if not name:
            name = "Default"
        if name not in resolved:
            chain, seen = [], set()
            n = name
            while n and n in styles and n not in seen:
                seen.add(n)
                chain.append(styles[n])
                n = styles[n].get("parent")
            out = dict(_BASE)
            for s in reversed(chain):
                out.update({k: v for k, v in s.items() if k != "parent"})
            resolved[name] = out
        return resolved[name]

    ctx = etree.iterparse(str(fods), events=("start", "end"), resolve_entities=False, no_network=True, huge_tree=False)
    cur = None                  # the sheet being read
    in_row = None
    for ev, el in ctx:
        tag = el.tag
        if ev == "start":
            if tag == q("table:table") and cur is None:
                if len(sheets) >= MAX_SHEETS:
                    raise TooLarge(f"The workbook has more than {MAX_SHEETS} sheets.")
                cur = {"name": (el.get(q("table:name")) or f"Sheet{len(sheets) + 1}")[:100], "style": el.get(q("table:style-name")),
                       "cols": [], "col_default": [], "hidden_cols": [], "rows": [], "hidden_rows": [], "merges": [],
                       "styles": [], "style_ix": {}, "cells": [], "r": 0, "max_c": 0, "pending_rows": []}
            continue
        # ---- end events
        if tag == q("style:style"):
            fam, name = el.get(q("style:family")), el.get(q("style:name"))
            if fam == "table-cell":
                styles[name] = {**_style_props(el), "parent": el.get(q("style:parent-style-name"))}
            elif fam == "table-column":
                p = el.find(q("style:table-column-properties"))
                col_w[name] = px(p.get(q("style:column-width")) if p is not None else None, 64.0)
            elif fam == "table-row":
                p = el.find(q("style:table-row-properties"))
                row_h[name] = px(p.get(q("style:row-height")) if p is not None else None, 20.0)
            elif fam == "table":
                p = el.find(q("style:table-properties"))
                if p is not None and p.get(q("table:display")) == "false":
                    hidden_tables.add(name)
            el.clear()
        elif tag == q("style:default-style") and el.get(q("style:family")) == "table-cell":
            styles.setdefault("Default", {}).update({k: v for k, v in _style_props(el).items()})
            el.clear()
        elif tag == q("config:config-item-map-entry") and el.get(q("config:name")) and el.getparent() is not None \
                and el.getparent().get(q("config:name")) == "Tables":
            items = {i.get(q("config:name")): (i.text or "") for i in el.iterchildren(q("config:config-item"))}
            try:
                cols = int(items.get("HorizontalSplitPosition", "0")) if items.get("HorizontalSplitMode") == "2" else 0
                rows = int(items.get("VerticalSplitPosition", "0")) if items.get("VerticalSplitMode") == "2" else 0
            except ValueError:
                rows = cols = 0
            freeze[el.get(q("config:name"))] = [max(0, min(rows, 200)), max(0, min(cols, 50))]
        elif cur is not None and tag == q("table:table-column") and in_row is None:
            n = int(el.get(q("table:number-columns-repeated"), "1"))
            w = col_w.get(el.get(q("table:style-name")), 64.0)
            hid = el.get(q("table:visibility"), "visible") != "visible"
            for _ in range(min(n, MAX_COLS + 1 - len(cur["cols"]))):
                if hid:
                    cur["hidden_cols"].append(len(cur["cols"]))
                cur["cols"].append(w)
                cur["col_default"].append(el.get(q("table:default-cell-style-name")))
            el.clear()
        elif cur is not None and tag == q("table:table-row"):
            n = int(el.get(q("table:number-rows-repeated"), "1"))
            h = row_h.get(el.get(q("table:style-name")), 20.0)
            hid = el.get(q("table:visibility"), "visible") != "visible"
            cells, c = [], 0
            for cell in el:
                if cell.tag not in (q("table:table-cell"), q("table:covered-table-cell")):
                    continue
                rep = int(cell.get(q("table:number-columns-repeated"), "1"))
                if cell.tag == q("table:table-cell") and c < MAX_COLS:
                    text = _text_of(cell)
                    sname = cell.get(q("table:style-name"))
                    spans = (int(cell.get(q("table:number-rows-spanned"), "1")), int(cell.get(q("table:number-columns-spanned"), "1")))
                    if text or sname or spans != (1, 1):
                        vt = cell.get(q("office:value-type")) or ""
                        cells.append((c, min(rep, MAX_COLS - c), sname, text, vt, spans))
                c += rep
            el.clear()
            # a run of identical empty rows at the end of a sheet is how "the rest of the sheet" is written
            cur["pending_rows"].append((n, h, hid, cells))
            if cells:
                for (rn, rh, rhid, rcells) in cur["pending_rows"]:
                    for k in range(rn):
                        r = cur["r"]
                        if r >= MAX_ROWS:
                            raise TooLarge(f"A sheet has more than {MAX_ROWS:,} rows.")
                        cur["rows"].append(rh)
                        if rhid:
                            cur["hidden_rows"].append(r)
                        for (c0, rep, sname, text, vt, spans) in rcells:
                            for j in range(rep if not text or rep <= 64 else 1):
                                c = c0 + j
                                st = dict(look(sname or (cur["col_default"][c] if c < len(cur["col_default"]) else None)))
                                fixed = st.pop("fixed", False)
                                if not (fixed and st["align"]):         # "standard" alignment: numbers right, words left
                                    st["align"] = ("right" if vt in ("float", "percentage", "currency", "date", "time") else
                                                   "center" if vt == "boolean" else "left")
                                plain = not text and st["fill"] is None and not any(st["borders"])
                                if plain and spans == (1, 1):
                                    continue
                                key = json.dumps(st, sort_keys=True)
                                ix = cur["style_ix"].get(key)
                                if ix is None:
                                    ix = cur["style_ix"][key] = len(cur["styles"])
                                    cur["styles"].append(st)
                                cur["cells"].append([r, c, ix, text])
                                cur["max_c"] = max(cur["max_c"], c + spans[1] - 1)
                                total += 1
                                if total > MAX_CELLS:
                                    raise TooLarge("The workbook has too many filled cells.")
                                if spans != (1, 1) and j == 0:
                                    cur["merges"].append([r, c, min(spans[0], MAX_ROWS), min(spans[1], MAX_COLS)])
                        cur["r"] += 1
                cur["pending_rows"] = []
        elif tag == q("table:table") and cur is not None:
            nr = cur["r"]
            for m in cur["merges"]:
                nr = max(nr, m[0] + m[2])
            nc = min(max(cur["max_c"] + 1, 1), MAX_COLS)
            while len(cur["rows"]) < nr:
                cur["rows"].append(20.0)
            while len(cur["cols"]) < nc:
                cur["cols"].append(64.0)
            sheets.append({"name": cur["name"], "hidden": cur["style"] in hidden_tables, "cols": cur["cols"][:nc], "rows": cur["rows"][:max(nr, 1)],
                           "hidden_cols": [c for c in cur["hidden_cols"] if c < nc], "hidden_rows": [r for r in cur["hidden_rows"] if r < nr],
                           "merges": cur["merges"], "freeze": [0, 0], "styles": cur["styles"], "cells": cur["cells"]})
            cur = None
            el.clear()
    for s in sheets:
        f = freeze.get(s["name"], [0, 0])
        s["freeze"] = [min(f[0], len(s["rows"])), min(f[1], len(s["cols"]))]
    if not sheets:
        raise TooLarge("The workbook has no sheets.")
    return {"v": 1, "sheets": sheets}


MAX_PART = 64 * 1024 * 1024        # bytes of a workbook, relations or settings part read for frozen panes (a sheet is read only up to its cells)
_X = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PKG = "{http://schemas.openxmlformats.org/package/2006/relationships}"


def _xml_head(z, name: str, stop: str | None = None):
    """Elements of one zip member as they end, stopping at `stop` (the start of a sheet's cells), so a
    large sheet is never read whole. No entities, no network."""
    from lxml import etree
    info = z.getinfo(name)
    if stop is None and info.file_size > MAX_PART:
        return
    with z.open(info) as f:
        for ev, el in etree.iterparse(f, events=("start", "end"), resolve_entities=False, no_network=True, huge_tree=False):
            if ev == "start":
                if stop and el.tag == stop:
                    return
                continue
            yield el


def panes(src: Path, ext: str) -> dict[str, list[int]]:
    """Frozen rows and columns per sheet name, read from the file as uploaded. LibreOffice writes no
    view settings when it runs without a window, so the flat XML never has them. Excel files keep
    them in each sheet's <pane state="frozen">, OpenDocument files in settings.xml. Anything odd is
    ignored: frozen panes are a nicety, never a reason to refuse a file."""
    import zipfile
    out: dict[str, list[int]] = {}
    try:
        with zipfile.ZipFile(src) as z:
            names = set(z.namelist())
            if ext in ("xlsx", "xlsm", "xltx") and "xl/workbook.xml" in names:
                sheets = [(el.get("name"), el.get(_R + "id")) for el in _xml_head(z, "xl/workbook.xml") if el.tag == _X + "sheet"]
                rels = {}
                if "xl/_rels/workbook.xml.rels" in names:
                    for el in _xml_head(z, "xl/_rels/workbook.xml.rels"):
                        if el.tag == _PKG + "Relationship":
                            t = (el.get("Target") or "").lstrip("/")
                            rels[el.get("Id")] = t if t.startswith("xl/") else "xl/" + t
                for name, rid in sheets[:MAX_SHEETS]:
                    part = rels.get(rid)
                    if not name or part not in names:
                        continue
                    for el in _xml_head(z, part, stop=_X + "sheetData"):
                        if el.tag == _X + "pane" and el.get("state") in ("frozen", "frozenSplit"):
                            rows, cols = int(float(el.get("ySplit") or 0)), int(float(el.get("xSplit") or 0))
                            out[name[:100]] = [max(0, min(rows, 200)), max(0, min(cols, 50))]
                            break
            elif ext == "ods" and "settings.xml" in names:
                for el in _xml_head(z, "settings.xml"):
                    if el.tag == q("config:config-item-map-entry") and el.get(q("config:name")) and el.getparent() is not None \
                            and el.getparent().get(q("config:name")) == "Tables":
                        items = {i.get(q("config:name")): (i.text or "") for i in el.iterchildren(q("config:config-item"))}
                        cols = int(items.get("HorizontalSplitPosition", "0")) if items.get("HorizontalSplitMode") == "2" else 0
                        rows = int(items.get("VerticalSplitPosition", "0")) if items.get("VerticalSplitMode") == "2" else 0
                        out[el.get(q("config:name"))[:100]] = [max(0, min(rows, 200)), max(0, min(cols, 50))]
    except Exception:   # noqa: BLE001 - see the docstring
        return out
    return out


def write(fods: Path, out: Path, src: Path | None = None, ext: str = "") -> None:
    layout = parse(fods)
    if src is not None:
        frozen = panes(src, ext)
        for s in layout["sheets"]:
            f = frozen.get(s["name"])
            if f and s["freeze"] == [0, 0]:
                s["freeze"] = [min(f[0], len(s["rows"])), min(f[1], len(s["cols"]))]
    out.write_text(json.dumps(layout, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
