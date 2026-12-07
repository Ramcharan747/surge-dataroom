"""What the scanner looks for inside a file, in the sandboxed child (dataroom/sandbox.py) only.

    polyglot()        a file that is also valid as a second type: refused
    image_limits()    a picture that unpacks to more pixels than the limit (a decompression bomb): refused
    encrypted_ole()   legacy Office encryption (RC4, XOR) and encrypted OpenDocument: held
    inspect_pdf()     limits (objects, nesting, picture sizes, streams that unpack too far) and the
                      decoded streams handed to the second engine (YARA)
    inspect_office()  every part unpacked for YARA, picture sizes, macros (olevba), XLM macro sheets,
                      DDE fields, external links and remote templates, embedded OLE and ActiveX

Removal is not done here: scrub.py writes the copy outside editors get and pipeline.clean_pdf the PDF
pages come from. This module finds things, so they can be flagged and, for droppers, held.
"""
from __future__ import annotations

import io
import re
import time
import zipfile
from pathlib import Path

from .scanpolicy import Policy

_MARKUP = re.compile(rb"<\s*(script|html|svg|iframe|body|object|embed)\b|<\?php|javascript:", re.I)
_REMOTE = re.compile(r"^\s*(https?:|ftp:|//|\\\\|file:/*\\\\|file://[^/])", re.I)
_DDE_FIELD = re.compile(rb"<w:instrText[^>]*>\s*DDE(AUTO)?\b|w:instr=\"\s*DDE(AUTO)?\b|<w:fldSimple[^>]*DDE", re.I)
# Relationship types (the last part of the Type URL) that load another file when the document opens
LOADS = {"attachedTemplate", "oleObject", "frame", "subDocument", "externalLinkPath", "image", "package", "control"}
# Of those, the ones attacks use to pull code in from a web server or a share (remote template injection,
# linked OLE): held when the target is remote. A remote picture or linked workbook is only removed and flagged.
HOLD_REMOTE = {"attachedTemplate", "oleObject", "frame", "subDocument"}


def _blocked(msg: str, code: str, rule: str | None = None):
    from .pipeline import Blocked
    return Blocked(msg, code=code, rule=rule)


# ------------------------------------------------------------------ polyglots
def _is_zip(path: Path) -> bool:
    """A ZIP reader would open it: an end record it can find, and at least one real entry."""
    try:
        with zipfile.ZipFile(path) as z:
            infos = z.infolist()
            if not infos:
                return False
            with path.open("rb") as f:          # the first entry's local header is where the directory says
                f.seek(infos[0].header_offset)
                return f.read(4) == b"PK\x03\x04"
    except (zipfile.BadZipFile, OSError, ValueError, EOFError, NotImplementedError):
        return False


def polyglot(path: Path, kind: str, family: str) -> None:
    """Refuse a file that is valid as two types: a PDF that is also a ZIP, a picture that is also a web
    page, an Office file that a PDF reader would also open. Each test is what the other reader looks for."""
    size = path.stat().st_size
    with path.open("rb") as f:
        head = f.read(1024)
        f.seek(max(0, size - 4096))
        tail = f.read()
    second = None
    if family not in ("ooxml", "odf") and _is_zip(path):
        second = "a ZIP archive"
    elif family in ("ooxml", "odf", "ole", "image", "rtf") and b"%PDF-" in head:
        second = "a PDF"                                          # PDF readers take the header anywhere in the first 1024 bytes
    elif family == "image":
        with path.open("rb") as f:
            data = f.read()
        if _MARKUP.search(data):
            second = "a web page"
    elif family == "pdf":
        cut = tail.rfind(b"%%EOF")
        after = tail[cut + 5:] if cut >= 0 else b""
        if _MARKUP.search(head) or _MARKUP.search(after) or head.lstrip()[:2] == b"MZ":
            second = "a web page or a program"
    elif family in ("ooxml", "odf") and _MARKUP.search(head[:64]):
        second = "a web page"
    if second:
        raise _blocked(f"The file is also {second} at the same time, a trick used to slip past checks. "
                       "It was not opened. Save it again from the program that made it and upload that.", "polyglot")


# ------------------------------------------------------------------ pictures
def picture_pixels(data: bytes) -> tuple[int, int] | None:
    """Width and height from a picture's header only (PNG, JPEG, GIF, BMP, TIFF, WebP), or None."""
    try:
        from PIL import Image
        Image.MAX_IMAGE_PIXELS = None              # the size is read here and judged by the caller
        with Image.open(io.BytesIO(data)) as im:   # lazy: reads the header, decodes nothing
            return im.size
    except Exception:  # noqa: BLE001 - not a picture we know, or damaged: the converter will say so
        return None


def image_limits(path: Path, policy: Policy) -> None:
    with path.open("rb") as f:
        head = f.read(1 << 20)
    wh = picture_pixels(head) if path.stat().st_size > (1 << 20) else picture_pixels(path.read_bytes())
    if wh and wh[0] * wh[1] > policy.max_pixels:
        raise _blocked(f"The picture is {wh[0]:,} by {wh[1]:,} pixels. The limit is {policy.max_pixels // 1_000_000} million pixels, "
                       "so it was not opened.", "limits")


# ------------------------------------------------------------------ encryption the name does not show
def encrypted_ole(path: Path) -> bool:
    """Legacy Word, Excel or PowerPoint encrypted with a password (RC4, CryptoAPI or XOR)."""
    try:
        import msoffcrypto
        with path.open("rb") as f:
            return bool(msoffcrypto.OfficeFile(f).is_encrypted())
    except Exception:  # noqa: BLE001 - msoffcrypto does not know the file: the check after it decides
        return False


def encrypted_odf(z: zipfile.ZipFile) -> bool:
    try:
        return b"encryption-data" in z.read("META-INF/manifest.xml")[:2_000_000]
    except (KeyError, zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError):
        return False


# ------------------------------------------------------------------ PDF
_IMAGE_CODECS = {"/DCTDecode", "/JPXDecode", "/JBIG2Decode", "/CCITTFaxDecode"}


def _depth(obj, limit: int, d: int = 0) -> int:
    """How deeply arrays and dictionaries nest inside one object (indirect references end a branch)."""
    import pikepdf
    if d > limit:
        return d
    best = d
    if isinstance(obj, pikepdf.Array):
        for x in obj:
            if isinstance(x, (pikepdf.Array, pikepdf.Dictionary)) and not x.is_indirect:
                best = max(best, _depth(x, limit, d + 1))
                if best > limit:
                    break
    elif isinstance(obj, (pikepdf.Dictionary, pikepdf.Stream)):
        for k in obj.keys():
            x = obj.get(k)
            if isinstance(x, (pikepdf.Array, pikepdf.Dictionary)) and not x.is_indirect:
                best = max(best, _depth(x, limit, d + 1))
                if best > limit:
                    break
    return best


def _page_tree_depth(node, limit: int, d: int = 0, seen=None) -> int:
    import pikepdf
    seen = seen if seen is not None else set()
    kids = node.get("/Kids") if isinstance(node, pikepdf.Dictionary) else None
    if kids is None or d > limit:
        return d
    best = d
    for k in kids:
        og = k.objgen if k.is_indirect else None
        if og in seen:
            continue                      # a loop: qpdf already refuses those; never walk it twice
        if og:
            seen.add(og)
        best = max(best, _page_tree_depth(k, limit, d + 1, seen))
        if best > limit:
            break
    return best


def inspect_pdf(pdf, policy: Policy, scanner=None) -> dict:
    """Limits on an open pikepdf.Pdf, then every stream decoded once for the second engine. Raises
    Blocked for a limit; returns what it counted."""
    import zlib

    import pikepdf
    objs = pdf.objects
    n = len(objs)
    if n > policy.max_objects:
        raise _blocked(f"The file has {n:,} objects inside. The limit is {policy.max_objects:,}, so it was not opened.", "limits")
    tree = _page_tree_depth(pdf.Root.get("/Pages"), policy.max_depth)
    if tree > policy.max_depth:
        raise _blocked("The file's pages are nested too deeply to open safely.", "limits")
    cap = policy.decode_mb << 20
    streams = embedded = 0
    for obj in objs:
        if not isinstance(obj, (pikepdf.Dictionary, pikepdf.Stream, pikepdf.Array)):
            continue
        if _depth(obj, policy.max_depth) > policy.max_depth:
            raise _blocked("The file is built with structures nested too deeply to open safely.", "limits")
        if not isinstance(obj, pikepdf.Stream):
            continue
        sub, typ = str(obj.get("/Subtype", "")), str(obj.get("/Type", ""))
        if sub == "/Image":
            w, h = obj.get("/Width", 0), obj.get("/Height", 0)
            try:
                w, h = int(w), int(h)
            except (TypeError, ValueError):
                w = h = 0
            if w * h > policy.max_pixels:
                raise _blocked(f"A picture in the file is {w:,} by {h:,} pixels. The limit is {policy.max_pixels // 1_000_000} million "
                               "pixels, so it was not opened.", "limits")
        filt = obj.get("/Filter")
        names = [str(x) for x in filt] if isinstance(filt, pikepdf.Array) else ([str(filt)] if filt is not None else [])
        if any(x in _IMAGE_CODECS for x in names):
            continue                      # picture data: its size is checked above; YARA reads the raw file anyway
        streams += 1
        embedded += typ == "/EmbeddedFile"
        try:
            if names == ["/FlateDecode"]:
                # inflate ourselves, with a ceiling, so a stream that unpacks to gigabytes is found, not unpacked
                d = zlib.decompressobj()
                data = d.decompress(obj.read_raw_bytes(), cap + 1)
                if len(data) > cap:
                    raise _blocked(f"A part of the file unpacks to more than {policy.decode_mb} MB (a decompression bomb), "
                                   "so it was not opened.", "limits")
            elif not names:
                data = obj.read_raw_bytes()
            else:
                data = obj.read_bytes()
                if len(data) > cap:
                    raise _blocked(f"A part of the file unpacks to more than {policy.decode_mb} MB (a decompression bomb), "
                                   "so it was not opened.", "limits")
        except pikepdf.PdfError:
            continue                      # a stream qpdf cannot decode is not drawn either
        if scanner is not None:
            scanner.match(data, "an attached file" if typ == "/EmbeddedFile" else "a stream inside the PDF")
    return {"objects": n, "streams": streams, "embedded": embedded}


# ------------------------------------------------------------------ Office
def _rel_findings(z: zipfile.ZipFile, names: list[str]) -> tuple[list[dict], list[dict]]:
    """External relationships that load something when the file opens. Returns (remote, local)."""
    from lxml import etree
    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False, load_dtd=False)
    remote, local = [], []
    for n in names:
        if not n.endswith(".rels"):
            continue
        try:
            root = etree.fromstring(z.read(n), parser)
        except Exception:  # noqa: BLE001 - a broken .rels is not loaded by anyone either
            continue
        for rel in root:
            if rel.get("TargetMode") != "External":
                continue
            typ = (rel.get("Type") or "").rsplit("/", 1)[-1]
            if typ not in LOADS:
                continue
            item = {"type": typ, "part": n, "target": (rel.get("Target") or "")[:200]}
            (remote if typ in HOLD_REMOTE and _REMOTE.match(item["target"]) else local).append(item)
    return remote, local


_PIC = re.compile(r"\.(png|jpe?g|gif|bmp|tiff?|webp)$", re.I)


def inspect_office(path: Path, kind: str, family: str, policy: Policy, scanner=None, deadline: float | None = None) -> dict:
    """Everything active inside an Office, OpenDocument or RTF file. Returns findings for the report;
    raises Blocked for a dropper (a macro that runs on open and fetches or starts something, a remote
    template or linked object, DDE that starts a command) and for limits."""
    found = {"vba": False, "xlm": False, "dde": 0, "remote": [], "local_links": [], "ole_objects": 0, "activex": 0,
             "svg": 0, "macro_modules": 0, "olevba": None, "autoexec": [], "suspicious": []}
    if family in ("ooxml", "odf"):
        with zipfile.ZipFile(path) as z:
            infos = z.infolist()
            names = [i.filename for i in infos]
            for i in infos:
                if deadline is not None and time.monotonic() > deadline:
                    if scanner is not None:
                        scanner.skipped += 1
                    continue
                low = i.filename.lower()
                if i.file_size > (policy.decode_mb << 20):
                    raise _blocked(f"A part of the file unpacks to more than {policy.decode_mb} MB, so it was not opened.", "limits")
                if _PIC.search(low):
                    with z.open(i) as f:
                        head = f.read(1 << 16)
                    wh = picture_pixels(head)
                    if wh and wh[0] * wh[1] > policy.max_pixels:
                        raise _blocked(f"A picture in the file is {wh[0]:,} by {wh[1]:,} pixels. The limit is "
                                       f"{policy.max_pixels // 1_000_000} million pixels, so it was not opened.", "limits")
                    continue              # picture data is not where code hides from YARA; the raw scan still sees it
                data = z.read(i)
                if low.endswith(".svg"):
                    found["svg"] += 1
                if "/embeddings/" in low and (low.endswith(".bin") or "oleobject" in low):
                    found["ole_objects"] += 1
                if "/activex/" in low:
                    found["activex"] += low.endswith(".xml")
                if low.startswith("xl/macrosheets/") or low.startswith("xl/intlmacrosheets/"):
                    found["xlm"] = True
                if low.endswith("vbaproject.bin") or low.startswith(("basic/", "scripts/")):
                    found["vba"] = True
                if low.endswith(".xml") and b"DDE" in data:
                    found["dde"] += len(_DDE_FIELD.findall(data))
                if low.startswith("xl/externallinks/") and b"ddeLink" in data:
                    found["dde"] += 1
                if scanner is not None:
                    scanner.match(data, i.filename)
            found["remote"], found["local_links"] = _rel_findings(z, names)
    elif family == "rtf":
        raw = path.read_bytes()
        found["dde"] = len(re.findall(rb"\\fldinst[^}]{0,40}DDE", raw))
        found["ole_objects"] = raw.count(b"\\objdata")
    if family in ("ooxml", "ole"):
        _olevba(path, found, scanner)
    if found["remote"] and "link" not in policy.waive:
        r = found["remote"][0]
        what = {"attachedTemplate": "a template", "oleObject": "a linked object", "frame": "a frame", "subDocument": "a sub-document",
                "image": "a picture", "externalLinkPath": "a linked workbook", "package": "a package", "control": "a control"}[r["type"]]
        raise _blocked(f"The file loads {what} from the internet or a network share when it is opened ({r['target'][:80]}). "
                       "That is how remote-template attacks work, so it was held for Surge to look at.", "link", r["type"])
    return found


def _olevba(path: Path, found: dict, scanner) -> None:
    """VBA and XLM macros, by oletools' olevba (BSD-2-Clause). The macro source goes through YARA."""
    try:
        from oletools import olevba
    except ImportError:
        found["olevba"] = "not installed"
        return
    import logging
    logging.getLogger("olevba").setLevel(logging.CRITICAL)
    try:
        vp = olevba.VBA_Parser(str(path), relaxed=True)
    except Exception:  # noqa: BLE001 - not a container olevba reads: nothing for it here
        found["olevba"] = "nothing to read"
        return
    try:
        if vp.detect_vba_macros():
            found["vba"] = True
            code_all = []
            for _sub, _stream, vba_name, code in vp.extract_macros():
                found["macro_modules"] += 1
                code_all.append(code or "")
            text = "\n".join(code_all)
            if scanner is not None and text:
                scanner.match(text.encode("utf-8", "replace"), "macro source")
            for kw_type, keyword, _desc in vp.analyze_macros() or []:
                if kw_type == "AutoExec" and keyword not in found["autoexec"]:
                    found["autoexec"].append(str(keyword)[:60])
                elif kw_type == "Suspicious" and keyword not in found["suspicious"]:
                    found["suspicious"].append(str(keyword)[:60])
        try:
            if vp.detect_xlm_macros():
                found["xlm"] = True
                text = "\n".join(str(x) for x in (vp.xlm_macros or []))
                if scanner is not None and text:
                    scanner.match(("macrosheet\n" + text).encode("utf-8", "replace"), "Excel 4.0 macros")
        except Exception:  # noqa: BLE001 - olevba's XLM reader is best effort
            pass
        found["olevba"] = "read"
    except Exception:  # noqa: BLE001 - a damaged macro project: flagged, still removed from the outside copy
        found["olevba"] = "could not read the macros"
    finally:
        try:
            vp.close()
        except Exception:  # noqa: BLE001
            pass


def office_flags(found: dict) -> list[str]:
    """Plain lines for staff: what was active in the file and what happened to it."""
    out = []
    if found.get("vba"):
        n = found.get("macro_modules") or 0
        auto = f" Runs on open ({', '.join(found['autoexec'][:3])})." if found.get("autoexec") else ""
        label = f"Macros ({n} module{'s' if n != 1 else ''})" if n else "Macros"
        out.append(f"{label}: never run here, and not in the copy outside editors get.{auto}")
    if found.get("xlm"):
        out.append("Excel 4.0 macro sheets: never run here, and not in the copy outside editors get.")
    if found.get("dde"):
        out.append(f"{found['dde']} DDE field{'s' if found['dde'] != 1 else ''} (they can start other programs): "
                   "not in the copy outside editors get.")
    if found.get("local_links"):
        out.append(f"{len(found['local_links'])} link{'s' if len(found['local_links']) != 1 else ''} to other files "
                   "(templates, linked objects): not in the copy outside editors get.")
    if found.get("ole_objects"):
        out.append(f"{found['ole_objects']} embedded object{'s' if found['ole_objects'] != 1 else ''}: shown as pictures only, "
                   "and not in the copy outside editors get.")
    if found.get("activex"):
        out.append(f"{found['activex']} ActiveX control{'s' if found['activex'] != 1 else ''}: not in the copy outside editors get.")
    if found.get("svg"):
        out.append(f"{found['svg']} SVG picture{'s' if found['svg'] != 1 else ''}: scripts and outside references removed "
                   "from the copy outside editors get; pages show it as a picture.")
    return out
