"""Hidden details removed from what people outside Surge get. Runs only inside the document service.

Two kinds of output, both kept in the check report and shown to staff on the file's details:
- scrubbed: what was taken out ("Author", "Comments (3)" ...). None of it is on the pages.
- flags:    what is still in the file and worth a look (tracked changes, hidden sheets and rows,
            hidden text, speaker notes). Content is never deleted: only Surge decides that.

What people see is never changed. The pages are drawn from the uploaded file as it came; the PDF
the pages come from loses only its document properties, XMP and private application data
(scrub_pdf); the Office copy outside editors open loses only properties, comments and the names
and times on tracked changes (scrub_office). The original stays as uploaded, for Surge.
"""
from __future__ import annotations

import re
import zipfile
from pathlib import Path, PurePosixPath

PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
CP = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
EP = "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"

_EMPTY_CORE = (b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
               b'<cp:coreProperties xmlns:cp="' + CP.encode() + b'" xmlns:dc="http://purl.org/dc/elements/1.1/" '
               b'xmlns:dcterms="http://purl.org/dc/terms/" xmlns:dcmitype="http://purl.org/dc/dcmitype/" '
               b'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"/>')
_CORE_LABEL = {"creator": "author", "lastModifiedBy": "last edited by", "lastPrinted": "last printed",
               "title": "title", "subject": "subject", "keywords": "keywords", "description": "description",
               "category": "category", "contentStatus": "status", "identifier": "identifier", "revision": "revision number",
               "created": "dates", "modified": "dates", "language": None, "version": "version"}
_APP_DROP = {"Company": "company", "Manager": "manager", "Template": "template name", "HyperlinkBase": "link base"}
# Word elements that record who changed what, and when
_TRACKED = ("ins", "del", "moveFrom", "moveTo", "rPrChange", "pPrChange", "sectPrChange", "tblPrChange", "trPrChange",
            "tcPrChange", "tblGridChange", "tblPrExChange", "numberingChange", "cellIns", "cellDel", "cellMerge",
            "moveFromRangeStart", "moveToRangeStart", "customXmlInsRangeStart", "customXmlDelRangeStart",
            "customXmlMoveFromRangeStart", "customXmlMoveToRangeStart")
_COMMENT_PARTS = re.compile(
    r"^(word/comments(Extended|Ids|Extensible)?\.xml|word/people\.xml"
    r"|xl/comments\d*\.xml|xl/threadedComments/[^/]+\.xml|xl/persons/[^/]+\.xml"
    r"|ppt/comments/[^/]+\.xml|ppt/commentAuthors\.xml|ppt/authors\.xml)$", re.I)
_HISTORY_PARTS = re.compile(r"^(xl/revisions/[^/]+|xl/usernames\.xml)$", re.I)


def _parser():
    from lxml import etree
    # No entities, no network, no giant text nodes: the file is a stranger's.
    return etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False, load_dtd=False)


def _xml(data: bytes):
    from lxml import etree
    return etree.fromstring(data, _parser())


def _bytes(root) -> bytes:
    from lxml import etree
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


# ------------------------------------------------------------------------------------- PDF
_INFO_LABEL = {"/Author": "author", "/Creator": "program", "/Producer": "program", "/Title": "title", "/Subject": "subject",
               "/Keywords": "keywords", "/CreationDate": "dates", "/ModDate": "dates", "/Company": "company"}


def scrub_pdf(pdf) -> list[str]:
    """Remove document properties (Info), XMP metadata, private application data (PieceInfo) and
    camera details inside JPEG pictures from an open pikepdf.Pdf. Nothing that draws is touched."""
    import pikepdf
    found: list[str] = []
    info = pdf.trailer.get("/Info")
    if info is not None:
        labels = []
        try:
            for k in info.keys():
                if str(info.get(k, "")).strip():
                    lab = _INFO_LABEL.get(str(k), "other properties")
                    if lab not in labels:
                        labels.append(lab)
        except Exception:  # noqa: BLE001 - a broken Info dictionary goes anyway
            labels.append("properties")
        del pdf.trailer["/Info"]
        if labels:
            found.append("Document properties (" + ", ".join(labels) + ")")
    xmp = piece = photos = 0
    if "/Metadata" in pdf.Root:
        del pdf.Root["/Metadata"]
        xmp += 1
    for obj in pdf.objects:
        if not isinstance(obj, (pikepdf.Dictionary, pikepdf.Stream)):
            continue
        if "/Metadata" in obj and obj.get("/Type") != pikepdf.Name.Metadata:
            del obj["/Metadata"]
            xmp += 1
        if "/PieceInfo" in obj:
            del obj["/PieceInfo"]
            piece += 1
        if isinstance(obj, pikepdf.Stream) and obj.get("/Subtype") == pikepdf.Name.Image:
            filt = obj.get("/Filter")
            if filt == pikepdf.Name.DCTDecode or (isinstance(filt, pikepdf.Array) and len(filt) == 1 and filt[0] == pikepdf.Name.DCTDecode):
                try:
                    new = strip_jpeg_details(obj.read_raw_bytes())
                except Exception:  # noqa: BLE001 - an odd picture is left as it is
                    new = None
                if new is not None:
                    obj.write(new, filter=pikepdf.Name.DCTDecode, decode_parms=obj.get("/DecodeParms"))
                    photos += 1
    if xmp:
        found.append("XMP metadata")
    if piece:
        found.append("Private data saved by the program that made it")
    if photos:
        found.append(f"Camera and editing details in {_plural(photos, 'picture')}")
    return found


def strip_jpeg_details(data: bytes) -> bytes | None:
    """A JPEG without its EXIF/XMP (APP1), Photoshop/IPTC (APP13) and comment segments. The
    picture data, colour profile (APP2) and Adobe colour flags (APP14) are kept byte for byte,
    so it decodes to exactly the same pixels. None when there is nothing to remove."""
    if data[:2] != b"\xff\xd8":
        return None
    out, i, changed, n = bytearray(b"\xff\xd8"), 2, False, len(data)
    while i + 1 < n:
        if data[i] != 0xFF:
            return None
        marker = data[i + 1]
        if marker == 0xFF:                       # fill byte
            i += 1
            continue
        if marker == 0xDA or marker == 0xD9:     # start of scan or end: the rest is picture data, copied as it is
            out += data[i:]
            break
        if 0xD0 <= marker <= 0xD7 or marker == 0x01:
            out += data[i:i + 2]
            i += 2
            continue
        if i + 4 > n:
            return None
        seg_len = int.from_bytes(data[i + 2:i + 4], "big")
        if seg_len < 2 or i + 2 + seg_len > n:
            return None
        if marker in (0xE1, 0xED, 0xFE):
            changed = True
        else:
            out += data[i:i + 2 + seg_len]
        i += 2 + seg_len
    return bytes(out) if changed else None


# ---------------------------------------------------------------------------------- Office
def _resolve(rels_name: str, target: str) -> str:
    """The part a relationship points at, as a name inside the zip."""
    if target.startswith("/"):
        return target.lstrip("/")
    base = PurePosixPath(rels_name).parent.parent          # foo/_rels/bar.xml.rels -> foo
    parts: list[str] = []
    for p in (base / target).parts:
        if p == "..":
            if parts:
                parts.pop()
        elif p not in (".", ""):
            parts.append(p)
    return "/".join(parts)


def _rewrite_zip(src: Path, dst: Path, new: dict[str, bytes], drop: set[str]) -> None:
    """Copy a zip with some parts replaced or dropped, keeping order and each part's compression
    (an OpenDocument's `mimetype` must stay first and stored)."""
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w") as zout:
        for info in zin.infolist():
            if info.filename in drop:
                continue
            data = new[info.filename] if info.filename in new else zin.read(info.filename)
            zi = zipfile.ZipInfo(info.filename, date_time=(1980, 1, 1, 0, 0, 0))
            zi.compress_type = info.compress_type
            zi.external_attr = 0o644 << 16
            zout.writestr(zi, data)


def scrub_office(src: Path, dst: Path, kind: str) -> tuple[list[str], list[str]]:
    """Write a copy of an Office file without the hidden details. Returns (scrubbed, flags).
    Older formats (doc, xls, ppt, rtf) cannot be rewritten safely here: nothing is written and a flag says so."""
    if kind in ("docx", "docm", "dotx", "xlsx", "xlsm", "xltx", "pptx", "pptm", "ppsx", "potx"):
        return _scrub_ooxml(src, dst, kind)
    if kind in ("odt", "ods", "odp"):
        return _scrub_odf(src, dst)
    if kind in ("doc", "dot", "xls", "xlt", "ppt", "pps", "rtf"):
        return [], ["Author, comments and other hidden details could not be removed from this older format. "
                    "They are not on the pages, but an outside editor would see them. Ask for a .docx, .xlsx or .pptx."]
    return [], []


def _scrub_ooxml(src: Path, dst: Path, kind: str) -> tuple[list[str], list[str]]:
    scrubbed: list[str] = []
    flags: list[str] = []
    new: dict[str, bytes] = {}
    with zipfile.ZipFile(src) as z:
        names = [i.filename for i in z.infolist()]
        nameset = set(names)

        def read(n: str) -> bytes:
            return new.get(n) or z.read(n)

        # Document properties
        if "docProps/core.xml" in nameset:
            core = _xml(z.read("docProps/core.xml"))
            labels = []
            for el in core:
                local = el.tag.split("}")[-1] if isinstance(el.tag, str) else ""
                lab = _CORE_LABEL.get(local, "other properties")
                if lab and (el.text or "").strip() and lab not in labels:
                    labels.append(lab)
            new["docProps/core.xml"] = _EMPTY_CORE
            for lab, text in (("author", "Author"), ("last edited by", "Last edited by")):
                if lab in labels:
                    scrubbed.append(text)
                    labels.remove(lab)
            if labels:
                scrubbed.append("Document properties (" + ", ".join(labels) + ")")
        if "docProps/app.xml" in nameset:
            app = _xml(z.read("docProps/app.xml"))
            gone = []
            for el in list(app):
                local = el.tag.split("}")[-1] if isinstance(el.tag, str) else ""
                if local in _APP_DROP:
                    if (el.text or "").strip():
                        gone.append(_APP_DROP[local])
                    app.remove(el)
            if gone:
                new["docProps/app.xml"] = _bytes(app)
                scrubbed.append("Program properties (" + ", ".join(gone) + ")")

        drop: set[str] = set()
        if "docProps/custom.xml" in nameset:
            drop.add("docProps/custom.xml")
            n = len(_xml(z.read("docProps/custom.xml")))
            if n:
                scrubbed.append(f"Custom properties ({n})")

        # Comments
        comment_parts = {n for n in names if _COMMENT_PARTS.match(n)}
        n_comments = 0
        for n in comment_parts:
            if n.lower() in ("word/comments.xml",) or re.match(r"(?i)^xl/comments\d*\.xml$", n) or re.match(r"(?i)^ppt/comments/", n):
                root = _xml(z.read(n))
                n_comments += sum(1 for el in root.iter() if isinstance(el.tag, str) and el.tag.split("}")[-1] in ("comment", "cm"))
        drop |= comment_parts
        if kind.startswith(("xl",)):
            drop |= _xlsx_note_drawings(z, names, new)
        if kind.startswith("doc") or kind == "dotx":
            for n in names:
                if re.match(r"^word/(document|header\d*|footer\d*|footnotes|endnotes)\.xml$", n):
                    root = _xml(read(n))
                    hit = [el for el in root.iter(f"{{{W}}}commentRangeStart", f"{{{W}}}commentRangeEnd", f"{{{W}}}commentReference")]
                    for el in hit:
                        el.getparent().remove(el)
                    if hit:
                        new[n] = _bytes(root)
        if n_comments or comment_parts:
            scrubbed.append(f"Comments ({n_comments})" if n_comments else "Comments")

        history = {n for n in names if _HISTORY_PARTS.match(n)}
        if history:
            drop |= history
            scrubbed.append("Change history of the shared workbook")

        # Word: tracked changes keep their content (it is on the pages); who made them and when goes.
        if kind.startswith("doc") or kind == "dotx":
            changes = named = 0
            hidden_text = 0
            for n in names:
                if not re.match(r"^word/(document|header\d*|footer\d*|footnotes|endnotes)\.xml$", n):
                    continue
                root = _xml(read(n))
                touched = False
                for el in root.iter(*[f"{{{W}}}{t}" for t in _TRACKED]):
                    if el.tag.split("}")[-1] in ("ins", "del", "moveFrom", "moveTo"):
                        changes += 1
                    a, d = f"{{{W}}}author", f"{{{W}}}date"
                    if el.get(a) not in (None, "Author") or el.get(d) is not None:
                        named += 1
                        touched = True
                        if el.get(a) is not None:
                            el.set(a, "Author")
                        if el.get(d) is not None:
                            del el.attrib[d]
                hidden_text += sum(1 for _ in root.iter(f"{{{W}}}vanish"))
                if touched:
                    new[n] = _bytes(root)
            if named:
                scrubbed.append(f"Names and times on {_plural(named, 'tracked change')}")
            if changes:
                flags.append(f"{_plural(changes, 'tracked change')} {'is' if changes == 1 else 'are'} still in the file, "
                             f"and an outside editor would see {'it' if changes == 1 else 'them'}. To remove them, accept or "
                             f"reject them in Word and upload a new version.")
            if hidden_text:
                flags.append("Hidden text is still in the file. It is not on the pages.")
            if "word/settings.xml" in nameset:
                st = _xml(read("word/settings.xml"))
                tpl = st.find(f"{{{W}}}attachedTemplate")
                if tpl is not None:
                    st.remove(tpl)
                    new["word/settings.xml"] = _bytes(st)
                    rid = tpl.get(f"{{{R}}}id")
                    if rid and "word/_rels/settings.xml.rels" in nameset:
                        rels = _xml(read("word/_rels/settings.xml.rels"))
                        for rel in list(rels):
                            if rel.get("Id") == rid:
                                rels.remove(rel)
                        new["word/_rels/settings.xml.rels"] = _bytes(rels)
                    scrubbed.append("Template path")

        # Excel: hidden sheets, rows and columns are flagged, never removed.
        if kind.startswith("xl"):
            hidden_sheets, rows, cols = [], 0, 0
            if "xl/workbook.xml" in nameset:
                wb = _xml(read("xl/workbook.xml"))
                for sh in wb.iter(f"{{{S}}}sheet"):
                    if sh.get("state") in ("hidden", "veryHidden"):
                        hidden_sheets.append(sh.get("name") or "?")
            for n in names:
                if re.match(r"^xl/worksheets/sheet\d+\.xml$", n):
                    data = read(n)
                    rows += len(re.findall(rb"<(?:\w+:)?row\b[^>]*\bhidden=\"(?:1|true)\"", data))
                    cols += len(re.findall(rb"<(?:\w+:)?col\b[^>]*\bhidden=\"(?:1|true)\"", data))
            if hidden_sheets:
                flags.append(f"{_plural(len(hidden_sheets), 'hidden sheet')} ({', '.join(hidden_sheets[:5])}"
                             f"{', ...' if len(hidden_sheets) > 5 else ''}) {'is' if len(hidden_sheets) == 1 else 'are'} still in the file. "
                             "They are not on the pages.")
            if rows or cols:
                what = " and ".join(x for x in (_plural(rows, "hidden row") if rows else "", _plural(cols, "hidden column range") if cols else "") if x)
                flags.append(f"{what} {'is' if rows + cols == 1 else 'are'} still in the file. They are not on the pages.")

        # PowerPoint: speaker notes are flagged.
        if kind.startswith(("ppt", "pps", "pot")):
            notes = [n for n in names if re.match(r"^ppt/notesSlides/notesSlide\d+\.xml$", n)]
            with_words = 0
            for n in notes:
                if re.search(rb"<a:t>[^<]*\S[^<]*</a:t>", read(n)):
                    with_words += 1
            if with_words:
                flags.append(f"Speaker notes on {_plural(with_words, 'slide')} are still in the file. They are not on the pages.")

        # Active content (Package U): macros, macro sheets, DDE, links that load other files, embedded
        # programs and controls, scripts in SVG pictures. Gone from this copy; flagged by the check.
        scrubbed += _neutralise_ooxml(z, names, nameset, new, drop, read, kind)

        # Relationships and content types that pointed at dropped parts
        if drop:
            for n in names:
                if n.endswith(".rels") and n not in drop:
                    rels = _xml(read(n))
                    gone = [rel for rel in rels if rel.get("TargetMode") != "External"
                            and _resolve(n, rel.get("Target", "")) in drop]
                    for rel in gone:
                        rels.remove(rel)
                    if gone:
                        new[n] = _bytes(rels)
            if "[Content_Types].xml" in nameset:
                ct = _xml(read("[Content_Types].xml"))
                gone = [o for o in ct if o.get("PartName", "").lstrip("/") in drop]
                if any(_VBA_PART.search(n) for n in drop):      # a macro type declared for a whole extension goes with the macros
                    gone += [o for o in ct if "vbaproject" in (o.get("ContentType") or "").lower() and o.get("Extension")]
                for o in gone:
                    ct.remove(o)
                if gone:
                    new["[Content_Types].xml"] = _bytes(ct)
    _rewrite_zip(src, dst, new, drop)
    return scrubbed, flags


_VBA_PART = re.compile(r"(^|/)(vbaProject\.bin|vbaProjectSignature[^/]*\.bin|vbaData\.xml|customizations\.xml|attachedToolbars\.bin)$", re.I)
_XLM_PART = re.compile(r"^xl/(macrosheets|intlMacrosheets)/", re.I)
_OLE_PART = re.compile(r"/(embeddings/(oleObject[^/]*|[^/]+\.bin|[^/]+\.(docm|xlsm|pptm|xlsb))|activeX/.+)$", re.I)
_EXT_LINK_PART = re.compile(r"^xl/externalLinks/", re.I)
_AUTO_NAMES = re.compile(r"^(_xlnm\.)?auto_(open|close|activate|deactivate)", re.I)
_DDE_INSTR = re.compile(r"^\s*DDE(AUTO)?\b", re.I)
_WORD_STORY = re.compile(r"^word/(document|header\d*|footer\d*|footnotes|endnotes|glossary/document)\.xml$")
# relationship types (last part of the URL) whose external target is loaded when the file opens
_LOADS = {"attachedTemplate", "oleObject", "frame", "subDocument", "externalLinkPath", "image", "package", "control",
          "externalLink", "slideUpdateUrl", "dataConnections"}


def _neutralise_ooxml(z, names, nameset, new, drop, read, kind) -> list[str]:
    """Take active content out of the copy outside editors open. Returns lines for "Removed from this file"."""
    out: list[str] = []
    vba = {n for n in names if _VBA_PART.search(n)}
    if vba:
        drop |= vba
        out.append("Macros (VBA)")
    xlm = {n for n in names if _XLM_PART.match(n)}
    if xlm:
        drop |= xlm
        out.append("Excel 4.0 macro sheets")
    ole = {n for n in names if _OLE_PART.search(n)}
    if ole:
        drop |= ole
        n_ax = sum(1 for n in ole if "/activex/" in n.lower() and n.lower().endswith(".xml"))
        n_ole = len(ole) - sum(1 for n in ole if "/activex/" in n.lower())
        if n_ole:
            out.append(f"Embedded objects ({n_ole}); their pictures stay")
        if n_ax:
            out.append(f"ActiveX controls ({n_ax})")
    links = {n for n in names if _EXT_LINK_PART.match(n)}
    if links:
        drop |= links
        out.append("Links to other workbooks and DDE links")
    # Excel: the workbook stops naming what was dropped (macro sheets, external references, auto-run names)
    if kind.startswith("xl") and "xl/workbook.xml" in nameset and (xlm or links):
        wb = _xml(read("xl/workbook.xml"))
        rels = _xml(read("xl/_rels/workbook.xml.rels")) if "xl/_rels/workbook.xml.rels" in nameset else None
        gone_ids = set()
        if rels is not None:
            for rel in rels:
                if _resolve("xl/_rels/workbook.xml.rels", rel.get("Target", "")) in drop and rel.get("TargetMode") != "External":
                    gone_ids.add(rel.get("Id"))
        sheets = wb.find(f"{{{S}}}sheets")
        removed_idx = []
        if sheets is not None:
            for i, sh in enumerate(list(sheets)):
                if sh.get(f"{{{R}}}id") in gone_ids:
                    removed_idx.append(i)
                    sheets.remove(sh)
        refs = wb.find(f"{{{S}}}externalReferences")
        if refs is not None and links:
            wb.remove(refs)
        dn = wb.find(f"{{{S}}}definedNames")
        if dn is not None:
            for d in list(dn):
                lsid = d.get("localSheetId")
                if _AUTO_NAMES.match(d.get("name") or "") or (lsid is not None and lsid.isdigit() and int(lsid) in removed_idx):
                    dn.remove(d)
                elif lsid is not None and lsid.isdigit():
                    d.set("localSheetId", str(int(lsid) - sum(1 for i in removed_idx if i < int(lsid))))
            if len(dn) == 0:
                wb.remove(dn)
        for view in wb.iter(f"{{{S}}}workbookView"):
            for a in ("activeTab", "firstSheet"):
                if view.get(a) is not None:
                    view.set(a, "0")
        new["xl/workbook.xml"] = _bytes(wb)
    # Word: DDE fields keep the text they last showed, without the command
    n_dde = 0
    for n in names:
        if not _WORD_STORY.match(n):
            continue
        data = read(n)
        if b"DDE" not in data:
            continue
        root = _xml(data)
        touched = False
        for el in list(root.iter(f"{{{W}}}instrText")):
            if _DDE_INSTR.match(el.text or ""):
                el.text = ""
                n_dde += 1
                touched = True
        for el in list(root.iter(f"{{{W}}}fldSimple")):
            if _DDE_INSTR.match(el.get(f"{{{W}}}instr") or ""):
                parent = el.getparent()
                at = parent.index(el)
                for child in list(el):
                    parent.insert(at, child)
                    at += 1
                parent.remove(el)
                n_dde += 1
                touched = True
        if touched:
            new[n] = _bytes(root)
    if n_dde:
        out.append(f"DDE fields ({n_dde}); the text they showed stays")
    # Links that load another file when the document opens: templates, linked objects, frames, pictures
    n_links = 0
    for n in names:
        if not n.endswith(".rels") or n in drop:
            continue
        rels = _xml(read(n))
        gone = [rel for rel in rels if rel.get("TargetMode") == "External" and (rel.get("Type") or "").rsplit("/", 1)[-1] in _LOADS]
        for rel in gone:
            rels.remove(rel)
        if gone:
            n_links += len(gone)
            new[n] = _bytes(rels)
    if n_links:
        out.append(f"Links that load other files or web addresses when it opens ({n_links})")
    # SVG pictures: scripts, event handlers and outside references out; the drawing stays
    n_svg = 0
    for n in names:
        if n.lower().endswith(".svg") and n not in drop:
            cleaned = clean_svg(read(n))
            if cleaned is None:
                drop.add(n)
                n_svg += 1
            elif cleaned != read(n):
                new[n] = cleaned
                n_svg += 1
    if n_svg:
        out.append(f"Scripts and outside references in SVG pictures ({n_svg})")
    return out


_SVG_DROP = {"script", "foreignObject", "iframe", "embed", "object", "handler", "listener"}
_SVG_ANIM = {"set", "animate", "animateTransform", "animateMotion", "animateColor"}
_SAFE_REF = re.compile(r"^\s*(#|data:image/(png|jpe?g|gif);base64,)", re.I)


def clean_svg(data: bytes) -> bytes | None:
    """An SVG without anything that runs or reaches out: scripts, foreignObject, event handlers (on*),
    animations that rewrite links, links and references that are not inside the picture itself, CSS
    imports and outside url()s. None when it cannot be read (the caller drops it)."""
    try:
        root = _xml(data)
    except Exception:  # noqa: BLE001 - an SVG we cannot parse is not kept
        return None
    for el in list(root.iter()):
        if not isinstance(el.tag, str):
            continue
        local = el.tag.split("}")[-1]
        parent = el.getparent()
        if local in _SVG_DROP or (local in _SVG_ANIM and (el.get("attributeName") or "").lower().endswith("href")):
            if parent is not None:
                parent.remove(el)
            continue
        for a in list(el.attrib):
            la = a.split("}")[-1].lower()
            v = el.attrib[a]
            if la.startswith("on"):
                del el.attrib[a]
            elif la in ("href", "src", "action", "formaction") and not _SAFE_REF.match(v):
                del el.attrib[a]
            elif "url(" in v.lower() and re.search(r"url\(\s*['\"]?\s*(?!#)", v, re.I):
                del el.attrib[a]
        if local == "style" and el.text and re.search(r"@import|url\(\s*['\"]?\s*(?!#)", el.text, re.I):
            el.text = re.sub(r"@import[^;]*;?", "", el.text, flags=re.I)
            el.text = re.sub(r"url\(\s*['\"]?\s*(?!#)[^)]*\)", "none", el.text, flags=re.I)
    return _bytes(root)


def _xlsx_note_drawings(z: zipfile.ZipFile, names: list[str], new: dict[str, bytes]) -> set[str]:
    """The VML drawings Excel keeps only to draw comment boxes. Dropped with the comments, and the
    sheet's <legacyDrawing> that points at one goes too. A drawing with anything else in it stays."""
    drop: set[str] = set()
    for n in names:
        m = re.match(r"^xl/worksheets/_rels/(sheet\d+\.xml)\.rels$", n)
        if not m:
            continue
        rels = _xml(z.read(n))
        sheet = f"xl/worksheets/{m.group(1)}"
        for rel in rels:
            if not rel.get("Type", "").endswith("/vmlDrawing"):
                continue
            target = _resolve(n, rel.get("Target", ""))
            if target not in names:
                continue
            vml = z.read(target)
            shapes = len(re.findall(rb"<v:shape\b", vml))
            notes = len(re.findall(rb"ObjectType=\"Note\"", vml))
            if shapes and shapes == notes and sheet in names:
                drop.add(target)
                root = _xml(new.get(sheet) or z.read(sheet))
                for el in list(root.iter(f"{{{S}}}legacyDrawing")):
                    if el.get(f"{{{R}}}id") == rel.get("Id"):
                        el.getparent().remove(el)
                new[sheet] = _bytes(root)
    return drop


_ODF_META_DROP = {"initial-creator": "author", "creator": "last edited by", "printed-by": "last printed by",
                  "user-defined": "custom properties", "title": "title", "description": "description",
                  "subject": "subject", "keyword": "keywords", "print-date": "dates", "creation-date": "dates", "date": "dates"}


def _scrub_odf(src: Path, dst: Path) -> tuple[list[str], list[str]]:
    scrubbed, flags, new = [], [], {}
    with zipfile.ZipFile(src) as z:
        names = set(z.namelist())
        if "meta.xml" in names:
            root = _xml(z.read("meta.xml"))
            labels = []
            for el in list(root.iter()):
                local = el.tag.split("}")[-1] if isinstance(el.tag, str) else ""
                if local in _ODF_META_DROP and el.getparent() is not None and el.getparent().tag.endswith("}meta"):
                    if (el.text or "").strip() or len(el):
                        lab = _ODF_META_DROP[local]
                        if lab not in labels:
                            labels.append(lab)
                    el.getparent().remove(el)
            new["meta.xml"] = _bytes(root)
            for lab, text in (("author", "Author"), ("last edited by", "Last edited by")):
                if lab in labels:
                    scrubbed.append(text)
                    labels.remove(lab)
            if labels:
                scrubbed.append("Document properties (" + ", ".join(labels) + ")")
        drop = {n for n in names if n.startswith(("Basic/", "Scripts/"))}
        if drop:
            scrubbed.append("Macros (Basic and scripts)")
            if "META-INF/manifest.xml" in names:
                man = _xml(z.read("META-INF/manifest.xml"))
                for el in list(man):
                    path = el.get("{urn:oasis:names:tc:opendocument:xmlns:manifest:1.0}full-path") or ""
                    if path.startswith(("Basic/", "Scripts/")):
                        man.remove(el)
                new["META-INF/manifest.xml"] = _bytes(man)
        n_events = 0
        n_notes = changes = 0
        for part in ("content.xml", "styles.xml"):
            if part not in names:
                continue
            root = _xml(z.read(part))
            touched = False
            for el in list(root.iter()):
                local = el.tag.split("}")[-1] if isinstance(el.tag, str) else ""
                if local in ("annotation", "annotation-end") and el.tag.startswith("{urn:oasis:names:tc:opendocument:xmlns:office"):
                    n_notes += local == "annotation"
                    tail = el.tail
                    parent = el.getparent()
                    if tail:                       # keep the text that followed the note
                        prev = el.getprevious()
                        if prev is not None:
                            prev.tail = (prev.tail or "") + tail
                        else:
                            parent.text = (parent.text or "") + tail
                    parent.remove(el)
                    touched = True
                elif local == "changed-region":
                    changes += 1
                elif local == "event-listeners":
                    n_events += 1
                    el.getparent().remove(el)
                    touched = True
            for info in root.iter("{urn:oasis:names:tc:opendocument:xmlns:office:1.0}change-info"):
                for el in list(info):
                    local = el.tag.split("}")[-1]
                    if local == "creator":
                        el.text = "Author"
                        touched = True
                    elif local == "date":
                        info.remove(el)
                        touched = True
            if touched:
                new[part] = _bytes(root)
        if n_events:
            scrubbed.append("Macro events (what runs on open or on click)")
        if n_notes:
            scrubbed.append(f"Comments ({n_notes})")
        if changes:
            scrubbed.append(f"Names and times on {_plural(changes, 'tracked change')}")
            flags.append(f"{_plural(changes, 'tracked change')} {'is' if changes == 1 else 'are'} still in the file. "
                         "To hide them, accept or reject them and upload a new version.")
    _rewrite_zip(src, dst, new, drop)
    return scrubbed, flags
