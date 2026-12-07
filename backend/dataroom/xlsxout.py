"""A plain .xlsx written by hand (OOXML in a ZIP), for exporting request lists.

No spreadsheet library is needed for this: one sheet, a bold header row that stays in place,
an AutoFilter on it, set column widths and wrapped text. Every cell is an inline string, so a cell
that starts with "=", "+", "-" or "@" is text in Excel, never a formula. Dates are written as text
in ISO form ("2027-01-15"), which every spreadsheet sorts correctly.
"""
from __future__ import annotations

import io
import re
import zipfile
from datetime import datetime, timezone
from xml.sax.saxutils import escape

_BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")     # not allowed in XML


def _col(n: int) -> str:
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _cell(ref: str, value, style: int) -> str:
    if value is None or value == "":
        return f'<c r="{ref}" s="{style}"/>' if style else ""
    if isinstance(value, bool):
        value = "Yes" if value else "No"
    if isinstance(value, (int, float)):
        return f'<c r="{ref}" s="{style}"><v>{value}</v></c>'
    text = escape(_BAD.sub("", str(value))[:32_000])
    space = ' xml:space="preserve"' if text != text.strip() or "\n" in text else ""
    return f'<c r="{ref}" s="{style}" t="inlineStr"><is><t{space}>{text}</t></is></c>'


def _sheet_xml(title: str, header: list[str], rows: list[list], widths: list[int]) -> tuple[str, int, int]:
    lines, r = [], 1
    if title:
        lines.append(f'<row r="1">{_cell("A1", title, 2)}</row>')
        r = 3
    head_row = r
    lines.append(f'<row r="{r}">' + "".join(_cell(f"{_col(i)}{r}", h, 1) for i, h in enumerate(header)) + "</row>")
    for row in rows:
        r += 1
        lines.append(f'<row r="{r}">' + "".join(_cell(f"{_col(i)}{r}", v, 3) for i, v in enumerate(row)) + "</row>")
    last = f"{_col(len(header) - 1)}{max(r, head_row)}"
    cols = "".join(f'<col min="{i + 1}" max="{i + 1}" width="{w}" customWidth="1"/>' for i, w in enumerate(widths))
    xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
           f'<sheetViews><sheetView workbookViewId="0"><pane ySplit="{head_row}" topLeftCell="A{head_row + 1}" activePane="bottomLeft" state="frozen"/>'
           '</sheetView></sheetViews>'
           f'<cols>{cols}</cols><sheetData>{"".join(lines)}</sheetData>'
           f'<autoFilter ref="A{head_row}:{last}"/></worksheet>')
    return xml, head_row, max(r, head_row)


def sheet_name(name: str, used: set[str]) -> str:
    """A name Excel accepts: at most 31 characters, none of []:*?/\\, unique in the workbook."""
    base = re.sub(r"[\[\]:*?/\\']", " ", name).strip()[:31] or "Sheet"
    out, k = base, 2
    while out.lower() in used:
        tail = f" ({k})"
        out, k = base[:31 - len(tail)] + tail, k + 1
    used.add(out.lower())
    return out


def workbook(sheet: str, header: list[str], rows: list[list], widths: list[int], title: str = "") -> bytes:
    """One sheet: an optional title line, the header (bold, frozen, filtered), then the rows."""
    return workbook_many([(sheet, title, header, rows, widths)])


def workbook_many(sheets: list[tuple[str, str, list[str], list[list], list[int]]], doc_title: str = "") -> bytes:
    """Several sheets, each (name, title line, header, rows, column widths)."""
    used: set[str] = set()
    parts, names, filters = {}, [], []
    for i, (nm, title, header, rows, widths) in enumerate(sheets, 1):
        name = sheet_name(nm, used)
        xml, head, last_row = _sheet_xml(title, header, rows, widths)
        parts[f"xl/worksheets/sheet{i}.xml"] = xml
        names.append(name)
        filters.append(f'<definedName name="_xlnm._FilterDatabase" localSheetId="{i - 1}" hidden="1">'
                       f"'{escape(name)}'!$A${head}:${_col(len(header) - 1)}${last_row}</definedName>")
    styles = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
              '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
              '<fonts count="3"><font><sz val="10"/><name val="Arial"/></font><font><b/><sz val="10"/><name val="Arial"/></font>'
              '<font><b/><sz val="13"/><name val="Arial"/></font></fonts>'
              '<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>'
              '<fill><patternFill patternType="solid"><fgColor rgb="FFEEF0F4"/></patternFill></fill></fills>'
              '<borders count="2"><border/><border><bottom style="thin"><color rgb="FF8F99B1"/></bottom></border></borders>'
              '<cellStyleXfs count="1"><xf/></cellStyleXfs>'
              '<cellXfs count="4"><xf/>'
              '<xf fontId="1" fillId="2" borderId="1" applyFont="1" applyFill="1" applyBorder="1"><alignment vertical="top" wrapText="1"/></xf>'
              '<xf fontId="2" applyFont="1"/>'
              '<xf applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf></cellXfs>'
              '</styleSheet>')
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    n = len(names)
    files = {
        "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                      for i in range(1, n + 1)) +
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
            '</Types>',
        "_rels/.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
            '</Relationships>',
        "docProps/core.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            f'<dc:title>{escape(_BAD.sub("", doc_title or sheets[0][1])[:200])}</dc:title><dc:creator>Surge data room</dc:creator>'
            f'<dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created></cp:coreProperties>',
        "xl/workbook.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets>' + "".join(f'<sheet name="{escape(nm)}" sheetId="{i}" r:id="rId{i}"/>' for i, nm in enumerate(names, 1)) + '</sheets>'
            f'<definedNames>{"".join(filters)}</definedNames></workbook>',
        "xl/_rels/workbook.xml.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + "".join(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
                      for i in range(1, n + 1)) +
            f'<Relationship Id="rId{n + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            '</Relationships>',
        **parts,
        "xl/styles.xml": styles,
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for k, v in files.items():
            z.writestr(k, v)
    return out.getvalue()
