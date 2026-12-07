"""Reading a buyer's request list (.xlsx, .xls, .ods, .csv, .tsv) for import.

Two halves, as for sheet layouts (sheetlayout.py):

* extract() and write() run only inside the document service (convert.py, job "table"), never in the
  API. LibreOffice opens the upload (after the virus scan and the file check) and saves it as one flat
  XML file; this reads that XML and writes plain JSON: every sheet's cells as text, rows by columns.

      {"v": 1, "sheets": [{"name": "DRL", "hidden": false, "truncated": false,
                           "rows": [["#", "Request", "Category", ...], ["1.1", "Audited ...", ...], ...]}]}

  A date cell gives its ISO date ("2027-01-15"), not the text the sheet shows, so "01/02/2027" is
  never misread. Formulas are not read: a formula cell gives the text it shows.

* load() and guess() run in the API on that JSON. load() checks every field (the JSON came from the
  service that opens strangers' files); guess() finds the header row and which column is which.
  The browser shows the guess, lets staff change it, and sends back plain rows (api: ImportRow).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

MAX_SHEETS = 20
MAX_ROWS = 2_000           # rows read per sheet; a request list longer than this is cut and says so
MAX_COLS = 40
MAX_TEXT = 2_000           # characters kept of one cell
HEADER_SCAN = 15           # the header is looked for in the first rows of a sheet

FIELDS = ("ref", "section", "subsection", "title", "detail", "priority", "mandatory", "due_on")

# Words a buyer's list uses for each column, lower case, compared after punctuation is dropped.
_NAMES = {
    "ref": {"#", "no", "number", "ref", "reference", "ref no", "item", "item no", "item number", "id", "request no", "request number",
            "req no", "request id", "index", "line", "dd ref", "drl ref", "s no", "sl no", "sr no"},
    "title": {"request", "requests", "document request", "item description", "requested item", "requested items",
              "information requested", "request description", "documents requested", "document", "documents", "title", "question",
              "requested information", "information request", "request item", "data request", "deliverable", "requirement",
              "diligence request", "request detail", "item requested", "documentation requested", "information required"},
    "detail": {"description", "detail", "details", "long description", "full description", "comment", "comments", "notes", "note", "additional detail", "additional details", "clarification",
               "explanation", "context", "buyer comments", "buyer notes", "remarks", "additional information", "guidance"},
    "section": {"category", "section", "workstream", "work stream", "area", "topic", "type", "subject", "diligence area",
                "function", "group", "heading", "module", "stream", "section name", "category name"},
    "subsection": {"subsection", "sub section", "subcategory", "sub category", "sub topic", "subtopic", "sub area", "sub heading"},
    "mandatory": {"mandatory", "required", "must have", "day 1", "day one", "critical", "essential", "key"},
    "priority": {"priority", "importance", "urgency", "rank", "tier"},
    "due_on": {"due", "due date", "deadline", "date required", "required by", "target date", "date due", "requested by",
               "needed by", "response date", "timing"},
}

# ------------------------------------------------------------------------------ service side
_NS = {
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
    "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
    "style": "urn:oasis:names:tc:opendocument:xmlns:style:1.0",
}


def _q(name: str) -> str:
    p, n = name.split(":")
    return "{%s}%s" % (_NS[p], n)


def extract(fods: Path) -> dict:
    """Every sheet's cells as text. Streams the XML, so a large file is never held whole."""
    from lxml import etree

    from .sheetlayout import _text_of

    hidden_styles: set[str] = set()
    sheets: list[dict] = []
    cur = None
    ctx = etree.iterparse(str(fods), events=("start", "end"), resolve_entities=False, no_network=True, huge_tree=False)
    for ev, el in ctx:
        tag = el.tag
        if ev == "start":
            if tag == _q("table:table") and cur is None and len(sheets) < MAX_SHEETS:
                cur = {"name": (el.get(_q("table:name")) or f"Sheet{len(sheets) + 1}")[:100], "style": el.get(_q("table:style-name")),
                       "rows": [], "pending": 0, "truncated": False}
            continue
        if tag == _q("style:style") and el.get(_q("style:family")) == "table":
            p = el.find(_q("style:table-properties"))
            if p is not None and p.get(_q("table:display")) == "false":
                hidden_styles.add(el.get(_q("style:name")))
            el.clear()
        elif cur is not None and tag == _q("table:table-row"):
            n = int(el.get(_q("table:number-rows-repeated"), "1"))
            row: list[str] = []
            for cell in el:
                if cell.tag not in (_q("table:table-cell"), _q("table:covered-table-cell")):
                    continue
                rep = int(cell.get(_q("table:number-columns-repeated"), "1"))
                if cell.tag == _q("table:table-cell"):
                    vt = cell.get(_q("office:value-type")) or ""
                    text = (cell.get(_q("office:date-value")) or "")[:10] if vt == "date" else _text_of(cell)
                    text = text.strip()[:MAX_TEXT]
                else:
                    text = ""
                for _ in range(min(rep, MAX_COLS - len(row))):
                    row.append(text)
                if len(row) >= MAX_COLS:
                    break
            el.clear()
            while row and not row[-1]:
                row.pop()
            if not row:                      # empty rows count only if something follows them
                cur["pending"] += n
                continue
            for _ in range(cur["pending"]):
                if len(cur["rows"]) < MAX_ROWS:
                    cur["rows"].append([])
            cur["pending"] = 0
            for _ in range(min(n, 50)):
                if len(cur["rows"]) >= MAX_ROWS:
                    cur["truncated"] = True
                    break
                cur["rows"].append(list(row))
        elif tag == _q("table:table") and cur is not None:
            sheets.append({"name": cur["name"], "hidden": cur["style"] in hidden_styles, "truncated": cur["truncated"], "rows": cur["rows"]})
            cur = None
            el.clear()
    return {"v": 1, "sheets": sheets}


def write(fods: Path, out: Path) -> None:
    out.write_text(json.dumps(extract(fods), separators=(",", ":"), ensure_ascii=False), encoding="utf-8")


# ------------------------------------------------------------------------------ API side
class Unreadable(Exception):
    pass


def load(raw: str | bytes) -> list[dict]:
    """The service's JSON, checked field by field. Returns the sheets that have anything in them."""
    try:
        got = json.loads(raw)
    except ValueError:
        raise Unreadable("The list could not be read.") from None
    if not isinstance(got, dict) or not isinstance(got.get("sheets"), list):
        raise Unreadable("The list could not be read.")
    out = []
    for s in got["sheets"][:MAX_SHEETS]:
        if not isinstance(s, dict) or not isinstance(s.get("rows"), list):
            continue
        rows = []
        for r in s["rows"][:MAX_ROWS]:
            if not isinstance(r, list):
                r = []
            rows.append([c[:MAX_TEXT] if isinstance(c, str) else "" for c in r[:MAX_COLS]])
        while rows and not any(rows[-1]):
            rows.pop()
        if not any(any(r) for r in rows):
            continue
        name = s.get("name") if isinstance(s.get("name"), str) else "Sheet"
        out.append({"name": name[:100], "hidden": s.get("hidden") is True, "truncated": s.get("truncated") is True, "rows": rows})
    return out


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9#]+", " ", text.lower())).strip()


def field_of(header: str) -> str | None:
    h = _norm(header)
    if not h:
        return None
    for f, names in _NAMES.items():
        if h in names:
            return f
    for f, names in _NAMES.items():         # "Request description (please be specific)", "Due date (DD/MM)"
        if any(h.startswith(n + " ") for n in names if len(n) > 2):
            return f
    return None


def guess(sheets: list[dict]) -> dict:
    """Which sheet, which row is the header, and which column is which field."""
    best = None
    for si, s in enumerate(sheets):
        rows = s["rows"]
        for hi, r in enumerate(rows[:HEADER_SCAN]):
            found: dict[str, int] = {}
            for ci, cell in enumerate(r):
                f = field_of(cell)
                if f and f not in found:
                    found[f] = ci
            filled = sum(1 for x in rows[hi + 1:] if any(x))
            score = len(found) * 10 + ("title" in found) * 15 + min(filled, 500) / 100 - s["hidden"] * 30
            if found and (best is None or score > best[0]):
                best = (score, si, hi, found)
    if best is None:                              # no header: take the busiest visible sheet, every row is a request
        si = max(range(len(sheets)), key=lambda k: (not sheets[k]["hidden"], sum(1 for x in sheets[k]["rows"] if any(x))))
        return {"sheet": si, "header": None, "map": {"title": _longest(sheets[si]["rows"], 0)}}
    _, si, hi, found = best
    if "title" not in found and "detail" in found:     # a list with only "Description": that is the request itself
        found["title"] = found.pop("detail")
    if "title" not in found:
        found["title"] = _longest(sheets[si]["rows"], hi + 1, skip=set(found.values()))
    return {"sheet": si, "header": hi, "map": found}


def _longest(rows: list[list[str]], start: int, skip: set[int] | None = None) -> int:
    """The column whose cells are longest on average: where the request text usually is."""
    total: dict[int, int] = {}
    for r in rows[start:start + 200]:
        for ci, cell in enumerate(r):
            if skip and ci in skip:
                continue
            total[ci] = total.get(ci, 0) + len(cell)
    return max(total, key=lambda k: total[k]) if total else 0
