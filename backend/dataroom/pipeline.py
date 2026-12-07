"""What happens to an upload before anyone can open it.

    virus scan  ->  identify  ->  check  ->  remove hidden details  ->  convert to PDF  ->  clean  ->  render pages

Nothing here trusts the file name. A file that fails a step is held with a reason a person can
act on. Viewers are only ever sent the rendered page images, never this file.

Where each step runs:
- The virus scan streams the bytes to clamd over its socket (dataroom/scan.py). Nothing is parsed
  before it, so a file that fails it is never opened, converted or shown.
- Everything that parses the upload (identify, the ZIP checks, PDF repair and cleaning, removing
  hidden details, conversion) runs only in the sandboxed document service (dataroom/convert.py):
  its own user, no network. Inside it the PDF and XML work runs in a child process with its own
  memory cap (dataroom/sandbox.py). The functions below are that code; the API and the worker
  never call them on an upload directly, they call process() or the stage functions, which hand
  the file to the service.
- Uploads go through the stages as background jobs (dataroom/worker.py); edits and redactions,
  made by our own tools, call process() and wait.
"""
from __future__ import annotations

import hashlib
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pikepdf
import pypdfium2 as pdfium

MAX_PAGES = 5000
MAX_PIXELS = 40_000_000          # per rendered page

OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"     # legacy Office files and password-protected new ones
ZIP = b"PK\x03\x04"

# extension -> (canonical type, family, what to call it). The family decides how it is checked and converted.
TYPES: dict[str, tuple[str, str, str]] = {
    "pdf": ("pdf", "pdf", "PDF"),
    "docx": ("docx", "ooxml", "Word document"), "docm": ("docm", "ooxml", "Word document with macros"),
    "dotx": ("dotx", "ooxml", "Word template"),
    "xlsx": ("xlsx", "ooxml", "Excel workbook"), "xlsm": ("xlsm", "ooxml", "Excel workbook with macros"),
    "xltx": ("xltx", "ooxml", "Excel template"),
    "pptx": ("pptx", "ooxml", "PowerPoint presentation"), "pptm": ("pptm", "ooxml", "PowerPoint presentation with macros"),
    "ppsx": ("ppsx", "ooxml", "PowerPoint show"), "potx": ("potx", "ooxml", "PowerPoint template"),
    "doc": ("doc", "ole", "Word 97-2003 document"), "dot": ("dot", "ole", "Word 97-2003 template"),
    "xls": ("xls", "ole", "Excel 97-2003 workbook"), "xlt": ("xlt", "ole", "Excel 97-2003 template"),
    "ppt": ("ppt", "ole", "PowerPoint 97-2003 presentation"), "pps": ("pps", "ole", "PowerPoint 97-2003 show"),
    "odt": ("odt", "odf", "OpenDocument text"), "ods": ("ods", "odf", "OpenDocument spreadsheet"),
    "odp": ("odp", "odf", "OpenDocument presentation"),
    "rtf": ("rtf", "rtf", "Rich text document"),
    "txt": ("txt", "text", "Text file"), "text": ("txt", "text", "Text file"),
    "md": ("md", "text", "Markdown file"), "markdown": ("md", "text", "Markdown file"),
    "csv": ("csv", "text", "CSV file"), "tsv": ("tsv", "text", "Tab-separated file"),
    "png": ("png", "image", "PNG image"), "jpg": ("jpg", "image", "JPEG image"), "jpeg": ("jpg", "image", "JPEG image"),
    "tif": ("tiff", "image", "TIFF image"), "tiff": ("tiff", "image", "TIFF image"),
    "webp": ("webp", "image", "WebP image"), "gif": ("gif", "image", "GIF image"), "bmp": ("bmp", "image", "BMP image"),
    "heic": ("heic", "image", "HEIC photo"), "heif": ("heic", "image", "HEIC photo"),
}
# Said back to people when a type is refused, so they know what to send instead.
REFUSED = {
    "heic": "HEIC photos cannot be opened on this server yet. On an iPhone, choose Settings, Camera, Formats, "
            "Most Compatible, or send the photo as a JPEG.",
    "msg": "Outlook .msg files are not accepted. Save the email as a PDF and upload that.",
    "eml": "Email files are not accepted yet. Save the email as a PDF and upload that.",
    "xlsb": "Excel binary workbooks (.xlsb) are not accepted. Save it as .xlsx and upload that.",
    "pages": "Apple Pages files are not accepted. Export it as PDF or Word and upload that.",
    "numbers": "Apple Numbers files are not accepted. Export it as PDF or Excel and upload that.",
    "key": "Apple Keynote files are not accepted. Export it as PDF or PowerPoint and upload that.",
}
# Archives are never accepted (Ram, 13 Nov 2026: "we will not allow any .zip files"). Refused by name
# before a byte is sent, and by content in the document service, so a renamed archive is caught too.
# Word, Excel, PowerPoint and OpenDocument files are ZIP containers inside and are not archives here.
ARCHIVE_REFUSED = "ZIP and other archive files can't be uploaded. Upload the files inside it instead."
ARCHIVE_EXT = {"zip", "zipx", "7z", "rar", "tar", "gz", "gzip", "tgz", "bz2", "bzip2", "tbz", "tbz2", "xz", "txz", "lz", "lzma",
               "tlz", "zst", "tzst", "z", "taz", "cab", "arj", "lzh", "lha", "ace", "sit", "sitx", "cpio", "jar", "war", "apk"}
ACCEPTED_HINT = "Send a PDF, Word, Excel, PowerPoint, OpenDocument, RTF, text, CSV, Markdown or image file."
ENCRYPTED = ("Password protected, so it cannot be checked for viruses or opened. "
             "Ask the sender for an unlocked copy.")

IMAGE_SIGNATURES = {
    "png": [b"\x89PNG\r\n\x1a\n"], "jpg": [b"\xff\xd8\xff"], "tiff": [b"II*\x00", b"MM\x00*"],
    "gif": [b"GIF87a", b"GIF89a"], "bmp": [b"BM"],
}
OOXML_PART = {"docx": "word/", "docm": "word/", "dotx": "word/", "xlsx": "xl/", "xlsm": "xl/", "xltx": "xl/",
              "pptx": "ppt/", "pptm": "ppt/", "ppsx": "ppt/", "potx": "ppt/"}
ODF_MIME = {"odt": "application/vnd.oasis.opendocument.text", "ods": "application/vnd.oasis.opendocument.spreadsheet",
            "odp": "application/vnd.oasis.opendocument.presentation"}
# Streams inside a legacy Office file that say which program made it (stored as UTF-16 names).
OLE_STREAM = {"word": "WordDocument", "excel": "Workbook", "excel5": "Book", "powerpoint": "PowerPoint Document"}
OLE_FAMILY = {"doc": ("word",), "dot": ("word",), "xls": ("excel", "excel5"), "xlt": ("excel", "excel5"),
              "ppt": ("powerpoint",), "pps": ("powerpoint",),
              "docx": ("word",), "docm": ("word",), "dotx": ("word",), "xlsx": ("excel", "excel5"), "xlsm": ("excel", "excel5"),
              "xltx": ("excel", "excel5"), "pptx": ("powerpoint",), "pptm": ("powerpoint",), "ppsx": ("powerpoint",), "potx": ("powerpoint",)}
LEGACY_OF = {"word": "doc", "excel": "xls", "excel5": "xls", "powerpoint": "ppt"}

# Limits on what a ZIP-based document (docx, xlsx, pptx, odt ...) may unpack to. A real
# 200-slide deck or a large model stays far below them; a zip bomb does not.
ZIP_MAX_ENTRIES = 20_000
ZIP_MAX_TOTAL = 1_000_000_000          # bytes, all parts unpacked
ZIP_MAX_RATIO = 200                    # unpacked / packed, for any part over 10 MB unpacked
TEXT_MAX = 20 * 1024 * 1024            # text, Markdown, CSV: about 5,000 printed pages already


def archive_of(head: bytes) -> str | None:
    """The archive format these first bytes (at least 512) start, or None. A ZIP is reported as "zip";
    the caller decides whether it is an Office file (allowed) or an archive (refused)."""
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return "zip"
    for sig, kind in ((b"7z\xbc\xaf\x27\x1c", "7z"), (b"Rar!\x1a\x07", "rar"), (b"\x1f\x8b\x08", "gzip"),
                      (b"\xfd7zXZ\x00", "xz"), (b"\x28\xb5\x2f\xfd", "zstd"), (b"MSCF\x00\x00\x00\x00", "cab"),
                      (b"LZIP\x01", "lzip"), (b"\x1f\x9d", "compress")):
        if head.startswith(sig):
            return kind
    if head[:3] == b"BZh" and head[3:4].isdigit() and head[4:10] in (b"1AY&SY", b"\x17rE8P\x90"):
        return "bzip2"
    if head[257:263] == b"ustar\x00" or head[257:265] == b"ustar  \x00":      # POSIX and GNU tar
        return "tar"
    return None


class Blocked(Exception):
    """The upload is refused or held. The message is shown to staff, and to the uploader only when the
    hold is one they can fix (scanpolicy.HOLDS: a wrong type, a damaged file, too many pages); a threat
    is never explained to the person who sent it. `code` says which engine held it (scanpolicy.HOLDS)."""

    def __init__(self, msg: str = "", code: str = "damaged", rule: str | None = None):
        super().__init__(msg)
        self.code, self.rule = code, rule

    def info(self) -> dict:
        from .scanpolicy import hold_info
        return hold_info(self.code, self.rule)


class ServiceDown(Blocked):
    """The document service is not running or did not answer: not the file's fault. A background
    upload is marked failed (staff can retry) instead of held."""

    def __init__(self, msg: str = ""):
        super().__init__(msg, code="damaged")


@dataclass
class Report:
    kind: str
    sha256: str
    pages: int = 0
    repaired: bool = False
    removed: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    converted: bool = False             # made into a PDF by the document service
    scrubbed: list[str] = field(default_factory=list)   # hidden details removed ("Removed from this file")
    flags: list[str] = field(default_factory=list)      # still in the file and worth a look
    scan: dict = field(default_factory=dict)            # dataroom.scan.Result.as_json()
    outside: Path | None = None         # the Office file without hidden details, for outside editors
    engines: list[dict] = field(default_factory=list)   # one row per engine: name, version, verdict, ms (docs/SCANNER.md)

    def as_json(self) -> dict:
        """The check report kept with the version and shown to staff."""
        return {"repaired": self.repaired, "removed": self.removed, "notes": self.notes, "kind": self.kind,
                "label": label_of(self.kind), "converted": self.converted, "scrubbed": self.scrubbed, "flags": self.flags,
                "scan": {k: self.scan.get(k) for k in ("status", "engine", "ms")} if self.scan else {},
                "engines": self.engines}


def _ole_streams(data: bytes) -> set[str]:
    return {k for k, name in OLE_STREAM.items() if name.encode("utf-16-le") in data}


def check_zip(path: Path, kind: str) -> list[str]:
    """Check a ZIP-based document without unpacking it: the parts its type must have, and limits
    that stop a zip bomb before LibreOffice ever opens it. Returns notes for the check report."""
    try:
        z = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError):
        raise Blocked("The file is damaged: its contents could not be read.", code="damaged") from None
    notes: list[str] = []
    with z:
        infos = z.infolist()
        if len(infos) > ZIP_MAX_ENTRIES:
            raise Blocked(f"The file has {len(infos):,} parts inside. The limit is {ZIP_MAX_ENTRIES:,}.", code="limits")
        total = 0
        for i in infos:
            if i.flag_bits & 0x1:
                raise Blocked(ENCRYPTED, code="encrypted")
            if i.filename.startswith(("/", "\\")) or ".." in i.filename.replace("\\", "/").split("/"):
                raise Blocked("The file is built in an unsafe way and was not opened.", code="damaged")
            total += i.file_size
            if i.file_size > 10_000_000 and i.file_size > ZIP_MAX_RATIO * max(i.compress_size, 1):
                raise Blocked("The file expands to far more than its size (a zip bomb) and was not opened.", code="limits")
        if total > ZIP_MAX_TOTAL:
            raise Blocked(f"The file unpacks to more than {ZIP_MAX_TOTAL // 1_000_000_000} GB and was not opened.", code="limits")
        names = {i.filename for i in infos}
        if "[Content_Types].xml" not in names and "mimetype" not in names:
            raise Blocked(ARCHIVE_REFUSED, code="archive")      # a plain ZIP given an Office name, not an Office file
        if kind in OOXML_PART:
            if "[Content_Types].xml" not in names or not any(n.startswith(OOXML_PART[kind]) for n in names):
                raise Blocked(f"The content is not a real {kind.upper()} file. The name and what is inside do not match.", code="type")
            if any(n.lower().endswith("vbaproject.bin") for n in names):
                notes.append("Macros were not run and are not in the pages")
        elif kind in ODF_MIME:
            first = infos[0].filename if infos else ""
            try:
                mime = z.read("mimetype")[:100].decode("ascii", "replace").strip() if "mimetype" in names else ""
            except (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError):
                mime = ""
            if first != "mimetype" or mime not in (ODF_MIME[kind], ODF_MIME[kind] + "-template"):
                raise Blocked(f"The content is not a real {kind.upper()} file. The name and what is inside do not match.", code="type")
            from .active import encrypted_odf
            if encrypted_odf(z):
                raise Blocked(ENCRYPTED, code="encrypted")
            if any(n.startswith("Basic/") or n.startswith("Scripts/") for n in names):
                notes.append("Macros were not run and are not in the pages")
        if any(n.lower().endswith((".bin", ".ole")) and "embeddings" in n.lower() for n in names):
            notes.append("Embedded objects are shown as pictures only")
    return notes


def _is_heic(head: bytes) -> bool:
    return head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1", b"heim", b"heis")


def identify(path: Path, name: str, mime: str | None = None) -> str:
    """The type of an upload, by content. The name only says which type to expect, and so does the type
    the browser declared (`mime`): both must agree with the one allow-list (TYPES, scanpolicy.MIME)."""
    from .scanpolicy import mime_ok
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext in ARCHIVE_EXT:
        raise Blocked(ARCHIVE_REFUSED, code="archive")
    if ext in REFUSED and ext not in TYPES:
        raise Blocked(REFUSED[ext], code="type")
    if ext not in TYPES:
        raise Blocked(f".{ext or '?'} files are not accepted. {ACCEPTED_HINT}", code="type")
    kind, family, _ = TYPES[ext]
    if not mime_ok(kind, mime):
        raise Blocked(f"The file was sent as {str(mime)[:60]}, but its name says it is a {label_of(kind)}. "
                      "Upload it again from the program that made it.", code="type")
    with path.open("rb") as f:
        head = f.read(1024)
    packed = archive_of(head)
    if packed is not None and not (packed == "zip" and family in ("ooxml", "odf")):
        raise Blocked(ARCHIVE_REFUSED, code="archive")      # a renamed archive: refused for what it is, not as a mismatch
    mismatch = Blocked(f"The content is not a real {ext.upper()} file. The name and what is inside do not match.", code="type")
    if family == "pdf":
        # PDF readers accept the header anywhere in the first 1024 bytes; so do we, and no further.
        if b"%PDF-" not in head:
            raise mismatch
    elif family in ("ooxml", "ole"):
        if head.startswith(OLE):
            data = path.read_bytes()
            streams = _ole_streams(data)
            if "EncryptedPackage".encode("utf-16-le") in data:
                raise Blocked(ENCRYPTED, code="encrypted")
            fam = [s for s in OLE_FAMILY[kind] if s in streams]
            if not fam:
                raise mismatch
            from .active import encrypted_ole
            if encrypted_ole(path):                  # legacy RC4, CryptoAPI or XOR: the streams are there but unreadable
                raise Blocked(ENCRYPTED, code="encrypted")
            kind = LEGACY_OF[fam[0]] if family == "ooxml" else kind    # an old-format file with a new-format name
        elif head.startswith(ZIP) and family == "ooxml":
            pass
        else:
            raise mismatch
    elif family == "odf":
        if not head.startswith(ZIP):
            raise mismatch
    elif family == "rtf":
        if not head.startswith(b"{\\rtf"):
            raise mismatch
    elif family == "text":
        if b"\x00" in head and not head.startswith((b"\xff\xfe", b"\xfe\xff")):
            raise mismatch
    elif family == "image":
        if kind == "webp":
            ok = head[:4] == b"RIFF" and head[8:12] == b"WEBP"
        elif kind == "heic":
            ok = _is_heic(head)
            if ok and not heic_supported():
                raise Blocked(REFUSED["heic"], code="type")
        else:
            ok = any(head.startswith(sig) for sig in IMAGE_SIGNATURES[kind])
        if not ok:
            raise mismatch
    return kind


def heic_supported() -> bool:
    """HEIC needs pi-heif, whose binary wheel is LGPL-3.0 (libheif, libde265). It is not in
    requirements.txt; installing it switches HEIC on (see docs/DECISIONS.md)."""
    try:
        import pi_heif  # noqa: F401
        return True
    except ImportError:
        return False


def family_of(kind: str) -> str:
    return TYPES[kind][1]


def label_of(kind: str) -> str:
    return TYPES.get(kind, (kind, "", kind.upper()))[2]


def normalise_text(src: Path, dst: Path) -> list[str]:
    """Text, Markdown and CSV files come in many encodings. Turn them into UTF-8 here, so the
    document service only ever reads one. Returns notes for the check report."""
    if src.stat().st_size > TEXT_MAX:
        raise Blocked(f"The file is larger than {TEXT_MAX // (1024 * 1024)} MB of text. Split it, or send it as a PDF.", code="limits")
    raw = src.read_bytes()
    notes = []
    for enc in ("utf-8-sig", "utf-16") if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-8-sig",):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("cp1252", "replace")         # what old Windows programs wrote
        notes.append("Read as Windows text (not UTF-8)")
    if "\x00" in text:
        raise Blocked("The content is not text. The name and what is inside do not match.", code="type")
    dst.write_text(text.replace("\r\n", "\n").replace("\r", "\n"), encoding="utf-8")
    return notes


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


# Things in a PDF that run, launch or carry other files. All are removed.
_ROOT_KEYS = {"/OpenAction": "auto-run action", "/AA": "auto-run action", "/AcroForm": "form scripts"}
_NAME_KEYS = {"/JavaScript": "scripts", "/EmbeddedFiles": "attached files"}
_ACTION_TYPES = {"/JavaScript", "/Launch", "/SubmitForm", "/ImportData", "/GoToR", "/GoToE", "/Rendition", "/RichMediaExecute"}
_ACTION_WORD = {"/JavaScript": "scripts", "/Rendition": "embedded media", "/RichMediaExecute": "embedded media"}


def _active_action(a) -> bool:
    """An action dictionary (or a /Next chain of them) that runs a script, launches, submits or opens another file."""
    import pikepdf
    seen = 0
    while isinstance(a, pikepdf.Dictionary) and seen < 50:
        if str(a.get("/S", "")) in _ACTION_TYPES or "/JS" in a:
            return True
        nxt = a.get("/Next")
        if isinstance(nxt, pikepdf.Array):
            return any(_active_action(x) for x in list(nxt)[:50])
        a, seen = nxt, seen + 1
    return False


def _action_word(a) -> str:
    import pikepdf
    s = str(a.get("/S", "")) if isinstance(a, pikepdf.Dictionary) else ""
    return _ACTION_WORD.get(s, "launch or external action")


def clean_pdf(src: Path, dst: Path, drop_notes: bool = False, policy=None, scanner=None) -> Report:
    """Open (repairing if damaged), check the limits, strip anything active, and write a fresh, valid PDF.
    With drop_notes, the comment notes a Word, Excel or PowerPoint file carried (they come through
    conversion as note icons) are removed: comments in the data room live in its own panel, never on the
    page. `scanner` (yarascan.Scanner) gets every decoded stream; `policy` (scanpolicy.Policy) sets the limits."""
    from .active import inspect_pdf
    from .scanpolicy import Policy
    policy = policy or Policy()
    rep = Report("pdf", sha256_of(src))
    try:
        pdf = pikepdf.open(src)
    except pikepdf.PasswordError:
        raise Blocked(ENCRYPTED, code="encrypted") from None
    except pikepdf.PdfError as e:
        raise Blocked("The file is damaged and could not be repaired.", code="damaged") from e
    except RecursionError:
        raise Blocked("The file is built with structures nested too deeply to open safely.", code="limits") from None
    with pdf:
        if pdf.is_encrypted:
            raise Blocked(ENCRYPTED, code="encrypted")
        # checked on a second copy: on some files (seen with OCRmyPDF 17's output, an xref stream with /Prev)
        # pikepdf 10's check leaves the open copy without its page tree, and the file saved from it is empty
        with pikepdf.open(src) as probe:
            problems = probe.check_pdf_syntax() if hasattr(probe, "check_pdf_syntax") else probe.check()
        if problems:
            rep.repaired = True
            rep.notes.append(f"Repaired {len(problems)} structural problem{'s' if len(problems) != 1 else ''}")
        try:
            rep.pages = len(pdf.pages)
        except (pikepdf.PdfError, RecursionError):
            raise Blocked("The file's pages could not be read.", code="damaged") from None
        if rep.pages == 0:
            raise Blocked("The file has no pages.", code="damaged")
        max_pages = min(MAX_PAGES, policy.max_pages)
        if rep.pages > max_pages:
            raise Blocked(f"The file has {rep.pages:,} pages. The limit is {max_pages:,}.", code="limits")
        try:
            inspect_pdf(pdf, policy, scanner)
        except RecursionError:
            raise Blocked("The file is built with structures nested too deeply to open safely.", code="limits") from None
        removed: set[str] = set()
        root = pdf.Root
        for k, what in _ROOT_KEYS.items():
            if k in root:
                if k == "/AcroForm":                      # keep form fields, drop the script-capable parts
                    for sub in ("/XFA", "/CO"):
                        if sub in root.AcroForm:
                            del root.AcroForm[sub]
                            removed.add(what)
                    continue
                del root[k]
                removed.add(what)
        if drop_notes:
            notes = 0
            for page in pdf.pages:
                annots = page.obj.get("/Annots")
                if annots is None:
                    continue
                keep = [a for a in annots if a.get("/Subtype") not in ("/Text", "/Popup")]
                if len(keep) != len(annots):
                    notes += len(annots) - len(keep)
                    if keep:
                        page.obj.Annots = pikepdf.Array(keep)
                    else:
                        del page.obj["/Annots"]
            if notes:
                removed.add("comment notes")
        names = root.get("/Names")
        if names is not None:
            for k, what in _NAME_KEYS.items():
                if k in names:
                    del names[k]
                    removed.add(what)
        for page in pdf.pages:
            if "/AA" in page.obj:
                del page.obj["/AA"]
                removed.add("auto-run action")
            keep = []
            for annot in page.obj.get("/Annots", []):
                if "/AA" in annot:
                    del annot["/AA"]
                    removed.add("auto-run action")
                action = annot.get("/A")
                if action is not None and _active_action(action):
                    removed.add("scripts" if str(action.get("/S")) == "/JavaScript" else _action_word(action))
                    del annot["/A"]
                if str(annot.get("/Subtype")) in ("/FileAttachment", "/RichMedia", "/Movie", "/Sound", "/Screen", "/3D"):
                    removed.add("attached files" if str(annot.get("/Subtype")) == "/FileAttachment" else "embedded media")
                    continue
                keep.append(annot)
            if "/Annots" in page.obj:
                page.obj["/Annots"] = pikepdf.Array(keep)
        # Sweep every object, not just the usual places: attachments also hang off /AF
        # ("associated files"), scripts can sit in any action dictionary, and actions hide in outline
        # items, form fields and /Next chains (an outline item can launch a program just as a link can).
        for obj in pdf.objects:
            if not isinstance(obj, (pikepdf.Dictionary, pikepdf.Stream)):
                continue
            for k, what in (("/AF", "attached files"), ("/EF", "attached files"), ("/JS", "scripts"),
                            ("/Collection", "attached files"), ("/RichMediaContent", "embedded media"),
                            ("/AA", "auto-run action"), ("/OpenAction", "auto-run action")):
                if k in obj:
                    del obj[k]
                    removed.add(what)
            for k in ("/A", "/Next"):
                a = obj.get(k)
                if a is not None and _active_action(a):
                    removed.add("scripts" if isinstance(a, pikepdf.Dictionary) and str(a.get("/S")) == "/JavaScript" else _action_word(a))
                    del obj[k]
            if str(obj.get("/Type", "")) == "/Action" and _active_action(obj):
                # an action object referenced from somewhere we did not look: emptied so it does nothing
                removed.add(_action_word(obj))
                for k in list(obj.keys()):
                    if k != "/Type":
                        del obj[k]
                obj.S = pikepdf.Name("/GoTo")
                obj.D = pikepdf.Array([])
        if "/Names" in root and len(root.Names.keys()) == 0:
            del root["/Names"]
        rep.removed = sorted(removed)
        from .scrub import scrub_pdf
        rep.scrubbed = scrub_pdf(pdf)
        pdf.remove_unreferenced_resources()
        pdf.save(dst, linearize=True, object_stream_mode=pikepdf.ObjectStreamMode.generate, fix_metadata_version=False,
                 deterministic_id=True)       # no random /ID: the same file cleaned twice is the same bytes (derive.py)
    return rep


def render_pdf(path: Path, width: int):
    """Yield each page as an H x W x 3 uint8 array, exactly `width` px wide. The viewer asks for
    the width it will show at one image pixel per screen pixel, so a screenshot keeps the mark intact."""
    doc = pdfium.PdfDocument(str(path))
    try:
        for i in range(len(doc)):
            yield render_one(doc, i, width)
    finally:
        doc.close()


def render_one(doc, i: int, width: int):
    """Page i (from 0) of an open PDFium document, exactly as render_pdf draws it."""
    page = doc[i]
    pw, ph = page.get_size()
    scale = width / pw
    if width * ph * scale > MAX_PIXELS:
        page.close()
        raise Blocked(f"Page {i + 1} is too large to render safely.", code="limits")
    img = page.render(scale=scale, rev_byteorder=True).to_numpy()   # RGB
    page.close()
    return np.ascontiguousarray(img[..., :3])


# ------------------------------------------------------------------ inside the document service
def _row(engine: str, version: str, outcome: str, verdict: str, ms: int, detail: str = "") -> dict:
    """One engine's line in the report: which engine, its version, what it decided and how long it took.
    outcome: passed | removed | flagged | held | incomplete | skipped."""
    from .scanpolicy import ENGINES
    return {"engine": ENGINES.get(engine, engine), "key": engine, "version": version, "outcome": outcome,
            "verdict": verdict, "ms": ms, "detail": detail}


_DROPPER_WORDS = {"shell", "wscript.shell", "shellexecute", "shellexecutea", "urldownloadtofile", "urldownloadtofilea",
                  "msxml2.xmlhttp", "microsoft.xmlhttp", "msxml2.serverxmlhttp", "winhttp.winhttprequest", "adodb.stream",
                  "powershell", "createprocess", "createprocessa", "winexec", "macscript", "callbyname", "exec"}


def _yara_hold(hits: list[dict]) -> Blocked:
    h = hits[0]
    if h["code"] == "exe":
        return Blocked(f"A program is hidden inside the file ({h['where']}). It was not opened, and is held for Surge to look at.",
                       code="exe", rule=h["rule"])
    if h["code"] == "macro":
        return Blocked(f"The file has a macro or field that runs on open and downloads or starts a program ({h['description']}). "
                       "It was not opened, and is held for Surge to look at.", code="macro", rule=h["rule"])
    return Blocked(f"The second virus engine matched rule {h['rule']}: {h['description']}. It was not opened, and is held "
                   "for Surge to look at.", code="yara", rule=h["rule"])


def check_local(src: Path, name: str, out: Path, drop_notes: bool = False, policy=None, mime: str | None = None) -> dict:
    """Step one inside the sandbox: what the upload is, whether it is safe to open, and a copy
    without hidden details. A PDF is cleaned here and is then done. Raises Blocked.

    Order: type policy (name, declared type and content agree; not two types at once), the second engine
    (YARA) over the raw bytes, then per family the limits and the active-content inspection, which feed the
    second engine everything unpacked; a hit holds the file before any copy is made."""
    import time

    from . import active, scrub, yarascan
    from .scanpolicy import Policy
    policy = policy if isinstance(policy, Policy) else Policy.from_json(policy)
    started = time.monotonic()
    deadline = started + max(5, policy.time_budget - 10)        # finish reading before the service kills the child
    engines: list[dict] = []
    t = time.monotonic()
    kind = identify(src, name, mime)
    family = family_of(kind)
    active.polyglot(src, kind, family)
    engines.append(_row("type", f"one allow-list, {len(set(v[0] for v in TYPES.values()))} types", "passed",
                        f"Content is a real {label_of(kind)}", int((time.monotonic() - t) * 1000),
                        "The name, the declared type and the first bytes agree; not also a second type"))
    scanner = yarascan.Scanner(policy.waive, policy.decode_mb << 20, deadline) if yarascan.available() else None
    if scanner is not None:
        scanner.match_file(src)
    res = {"kind": kind, "family": family, "notes": [], "scrubbed": [], "flags": [], "outside": None, "feed": None, "pdf": None,
           "engines": engines}

    def finish_yara(pieces_word: str = "parts") -> None:
        if scanner is None:
            engines.append(_row("yara", yarascan.engine_version(), "skipped", "Not installed on this server", 0))
            return
        if scanner.hits:
            raise _yara_hold(scanner.hits)
        outcome = "incomplete" if scanner.skipped else "passed"
        detail = f"Read the file and {scanner.pieces - 1} {pieces_word} unpacked"
        if scanner.skipped:
            detail += f"; {scanner.skipped} more not read within the limits"
            res["flags"].append(f"The second virus engine could not read {scanner.skipped} part{'s' if scanner.skipped != 1 else ''} "
                                "of this file within the time and size limits. ClamAV read all of it.")
        engines.append(_row("yara", yarascan.engine_version(), outcome, "Nothing found", scanner.ms(), detail))

    if family == "pdf":
        t = time.monotonic()
        rep = clean_pdf(src, out / "clean.pdf", drop_notes=drop_notes, policy=policy, scanner=scanner)
        took = int((time.monotonic() - t) * 1000)
        finish_yara("streams")
        engines.append(_row("limits", "", "passed", f"{rep.pages:,} of {min(MAX_PAGES, policy.max_pages):,} pages allowed", 0,
                            f"Objects, nesting and picture sizes within limits ({policy.max_pixels // 1_000_000} million pixels a picture)"))
        engines.append(_row("active", "pikepdf " + pikepdf.__version__, "removed" if rep.removed else "passed",
                            ("Removed: " + ", ".join(rep.removed)) if rep.removed else "Nothing active found", took,
                            "Removed only from what people outside Surge get; the original is kept as uploaded"))
        res.update(pdf="clean.pdf", pages=rep.pages, repaired=rep.repaired, removed=rep.removed, notes=rep.notes, scrubbed=rep.scrubbed)
        return res
    if family == "image":
        active.image_limits(src, policy)
    if family in ("ooxml", "odf"):
        res["notes"] += check_zip(src, kind)
    found = None
    if family in ("ooxml", "odf", "ole", "rtf"):
        t = time.monotonic()
        found = active.inspect_office(src, kind, family, policy, scanner, deadline)
        took = int((time.monotonic() - t) * 1000)
        finish_yara()
        dropper = found["autoexec"] and any(w.lower() in _DROPPER_WORDS for w in found["suspicious"])
        if dropper and "macro" not in policy.waive:
            raise Blocked(f"The file has macros that run when it opens ({', '.join(found['autoexec'][:2])}) and can download or "
                          f"start a program ({', '.join(found['suspicious'][:3])}). It was not opened, and is held for Surge to look at.",
                          code="macro", rule="olevba")
        try:
            from oletools import olevba
            ov = f"oletools {olevba.__version__}"
        except ImportError:
            ov = "oletools (not installed)"
        if family in ("ooxml", "ole"):
            macros = found["vba"] or found["xlm"]
            engines.append(_row("macros", ov, "removed" if macros else ("skipped" if found["olevba"] == "not installed" else "passed"),
                                ("Macros found: never run, not in the copy outside editors get" if macros else
                                 "Not installed on this server" if found["olevba"] == "not installed" else "No macros"), took))
        lines = active.office_flags(found)
        engines.append(_row("active", "", "removed" if lines else "passed",
                            f"{len(lines)} kind{'s' if len(lines) != 1 else ''} of active content" if lines else "Nothing active found", took,
                            "Removed only from the copy outside editors get; pages never run anything; the original is kept as uploaded"))
        res["flags"] += lines
    else:
        finish_yara()
    if family == "text":
        res["notes"] += normalise_text(src, out / "feed")
        res["feed"] = "feed"
    if family in ("ooxml", "odf", "ole", "rtf"):
        try:
            scrubbed, flags = scrub.scrub_office(src, out / f"outside.{kind}", kind)
            res["scrubbed"], res["flags"] = scrubbed, flags + res["flags"]
            if (out / f"outside.{kind}").exists():
                res["outside"] = f"outside.{kind}"
        except Exception:  # noqa: BLE001 - the pages are still made; staff are told the details stay
            (out / f"outside.{kind}").unlink(missing_ok=True)
            res["flags"].append("Hidden details could not be removed from this file. They are not on the pages, "
                                "but an outside editor would see them, so give View only.")
        if family in ("ole", "rtf") and found and (found["vba"] or found["xlm"] or found["dde"] or found["ole_objects"]):
            res["flags"].append("This older format cannot be rewritten here, so an outside editor would get the macros, fields "
                                "or objects listed above. Give View only, or ask for a .docx, .xlsx or .pptx.")
    if family == "image":
        res["scrubbed"].append("Location, camera and other photo details")
    return res


def clean_local(src: Path, out: Path, drop_notes: bool, policy=None) -> dict:
    """A PDF the document service made from a checked file: the same limits and cleaning as an upload."""
    from .scanpolicy import Policy
    policy = policy if isinstance(policy, Policy) else Policy.from_json(policy)
    rep = clean_pdf(src, out / "clean.pdf", drop_notes=drop_notes, policy=policy)
    return {"pdf": "clean.pdf", "pages": rep.pages, "repaired": rep.repaired, "removed": rep.removed, "notes": rep.notes,
            "scrubbed": rep.scrubbed}


# ------------------------------------------------------------------ outside the sandbox: hand files to it
def scan_stage(src: Path, clamd: str | None = None, max_age_hours: int | None = None):
    """Stream the bytes to the virus scanner. Raises Blocked when it finds something. Signatures older
    than max_age_hours make the answer not_scanned (scan.py)."""
    from . import scan
    r = scan.scan_file(src, clamd, max_age_hours=max_age_hours)
    if r.status == "infected":
        raise Blocked(held_reason(r.signature or "unknown"), code=hold_code(r.signature or ""), rule=r.signature)
    return r


def held_reason(signature: str) -> str:
    if signature.startswith("Heuristics.Limits.Exceeded"):
        return "Too large or too deeply packed for the virus check to read in full"
    return f"Virus found ({signature})"


def hold_code(signature: str) -> str:
    return "scan_limits" if signature.startswith("Heuristics.Limits.Exceeded") else "virus"


def clamav_row(scan: dict | None) -> dict:
    """The ClamAV line of the report, from scan.Result.as_json()."""
    scan = scan or {}
    st = scan.get("status")
    verdict = {"clean": "Nothing found", "infected": f"Found {scan.get('signature')}",
               "not_scanned": "Not scanned yet" + (f": {scan['detail']}" if scan.get("detail") else "")}.get(st, "Not scanned")
    return _row("clamav", scan.get("engine") or "", {"clean": "passed", "infected": "held"}.get(st, "incomplete"), verdict,
                int(scan.get("ms") or 0), f"Signatures {scan['sig_age_hours']} hours old" if scan.get("sig_age_hours") is not None else "")


def blocked_from(e) -> Blocked:
    """The service's refusal (convert.ConvertError) as a Blocked with the engine that held it."""
    hold = getattr(e, "hold", None) or {}
    return Blocked(str(e), code=hold.get("code", "damaged"), rule=hold.get("rule"))


def check_stage(src: Path, name: str, workdir: Path, spool: Path | None = None, drop_notes: bool = False,
                policy=None, mime: str | None = None) -> tuple[Report, dict]:
    """Check one upload in the document service. Returns the report so far and the service's answer,
    whose files (clean.pdf, feed, outside.<kind>) are now in workdir."""
    from . import convert
    from .scanpolicy import Policy
    policy = policy if isinstance(policy, Policy) else (Policy.from_json(policy) if policy else Policy.from_env())
    try:
        res = convert.submit_check(src, name, workdir, spool, drop_notes=drop_notes, policy=policy.as_json(), mime=mime)
    except convert.ServiceDown as e:
        raise ServiceDown(str(e)) from None
    except convert.ConvertError as e:
        raise blocked_from(e) from None
    rep = Report(res["kind"], sha256_of(src), pages=res.get("pages", 0), repaired=res.get("repaired", False),
                 removed=res.get("removed", []), notes=res.get("notes", []), scrubbed=res.get("scrubbed", []), flags=res.get("flags", []),
                 engines=res.get("engines", []))
    rep.outside = workdir / res["outside"] if res.get("outside") else None
    return rep, res


def convert_stage(rep: Report, res: dict, src: Path, name: str, workdir: Path, spool: Path | None = None, policy=None) -> Path:
    """Turn a checked non-PDF into a clean PDF in the document service. Fills in the report."""
    from . import convert
    from .scanpolicy import Policy
    policy = policy if isinstance(policy, Policy) else (Policy.from_json(policy) if policy else Policy.from_env())
    feed = workdir / res["feed"] if res.get("feed") else src
    family = res["family"]
    try:
        out = convert.submit_convert(feed, rep.kind, "image" if family == "image" else "office", workdir, spool,
                                     title=name.rsplit(".", 1)[0], policy=policy.as_json())
    except convert.ServiceDown as e:
        raise ServiceDown(str(e)) from None
    except convert.ConvertError as e:
        raise blocked_from(e) from None
    rep.pages, rep.repaired, rep.removed = out["pages"], out["repaired"], out["removed"]
    rep.converted = True
    rep.notes = [f"Turned into pages from a {label_of(rep.kind)}"] + rep.notes + out["notes"]
    rep.scrubbed = rep.scrubbed + [x for x in out["scrubbed"] if x not in rep.scrubbed]
    if family == "image":
        rep.notes.append("Location, camera and other hidden details were removed")
    return workdir / "clean.pdf"


def process(src: Path, name: str, workdir: Path, spool: Path | None = None, drop_notes: bool = False,
            clamd: str | None = None, scan: bool = True, timing: dict | None = None, policy=None,
            max_age_hours: int | None = None) -> tuple[Report, Path]:
    """Run every step for one file and wait: scan, check, convert, clean. Used for edits and
    redactions (made by our own tools) and by tests; uploads go through the same steps as jobs.
    Returns the report and the cleaned PDF to render from. Raises Blocked. `timing` gets seconds per step."""
    import time
    t = time.perf_counter()
    result = scan_stage(src, clamd, max_age_hours) if scan else None
    if timing is not None:
        timing["scan"], t = time.perf_counter() - t, time.perf_counter()
    rep, res = check_stage(src, name, workdir, spool, drop_notes, policy)
    if timing is not None:
        timing["check"] = time.perf_counter() - t
    if result is not None:
        rep.scan = result.as_json()
        rep.engines = [clamav_row(rep.scan)] + rep.engines
    if res["family"] == "pdf":
        return rep, workdir / "clean.pdf"
    return rep, convert_stage(rep, res, src, name, workdir, spool, policy)
