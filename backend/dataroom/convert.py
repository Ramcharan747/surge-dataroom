"""Turning Word, Excel, PowerPoint, OpenDocument, RTF, text, CSV, Markdown and image files into PDF.

Opening these files means running large parsers (LibreOffice, image decoders) on content a
stranger chose, so none of it runs inside the API. It runs in its own systemd service,
deploy/dataroom-convert.service, as its own Linux user, with no network at all, capped memory
and CPU, a read-only system, and a file system in which /srv, /home and the database socket do
not exist. The API hands it a file through one shared folder (the spool) and waits:

    <spool>/<job>/input.<ext>   written by the API
    <spool>/<job>/ready         written by the API last, so a half-written input is never read
    <spool>/<job>/taken         the service claims a job by renaming ready to taken
    <spool>/<job>/out.pdf       written by the service, or error.txt (out.odg for a drawing to edit,
                                out.json for a spreadsheet's layout, see sheetlayout.py; words.json
                                and pixels.npy for the numbers read from a leaked picture, see ocr.py)
    <spool>/<job>/done          written by the service last
    <spool>/.alive              touched by the service every few seconds; the API checks it first. It
                                holds what this service can do, as JSON ({"numbers": true} when
                                Tesseract is here: it then reads both the numbers and the words of a
                                leaked picture), written once when the service starts

Every LibreOffice job gets a fresh profile copied from a clean one, so nothing one file does
can carry over to the next. Macros are never run and links to other files or web addresses are
never updated (the profile says so, and the sandbox has no network and no data to reach).
Images are decoded by Pillow in a child process with its own memory limit. So is a leaked picture
handed in for tracing: it is decoded and its numbers and words are read by Tesseract in such a child,
and the API gets back plain pixels and JSON (ocr.py).

From 020 the service also does the file checks themselves, so nothing outside it ever parses an
upload. Two more job kinds:

    check     identify, ZIP limits, text encoding, PDF repair and cleaning, hidden details removed
              (pipeline.check_local), in a child process with its own memory cap (dataroom/sandbox.py)
    convert   a checked file to PDF (LibreOffice or Pillow), then the same cleaning in a child

The service keeps three pools of workers, one per kind of work (check, convert, ocr), sized separately
(VDR_CONVERT_CHECKERS, VDR_CONVERT_WORKERS, VDR_OCR_WORKERS), so a queue of slow conversions never
holds up checks, and a long scan never holds up either.

    numbers   a leaked picture handed in for tracing: decoded, then read once by Tesseract; back come
              the pixels, the numbers in it (for spreadsheets) and every word with its box (for
              pages, textindex.find_pages). In the check pool: about a second, 60 s at most, and
              someone is waiting on it. A child process with a 1.5 GB cap (ocr.py).
    ocr       OCRmyPDF on Tesseract adds a text layer to a small PDF of the pages the worker found
              without text (dataroom/textindex.py), for search and Trace a leak. Only ever on a
              version that passed the gate: scanned clean, checked, and recorded at Ready.
    icon      a firm's website icon the worker fetched (028, orgicon.py): ICO, PNG, JPEG, GIF or WebP,
              never SVG, at most 512 KB, decoded in a child with a 768 MB cap; back comes a 128 x 128
              PNG of its pixels only (out.png) and the source frame's size (size.json). In the check pool.
    table     a request list being imported (026): an already scanned and checked spreadsheet or CSV
              opened by LibreOffice and saved as flat XML, then read into plain JSON, every sheet's
              cells as text (reqimport.extract). In the convert pool; nothing is stored.

The server has Ubuntu's OCRmyPDF 15, which draws pages with Ghostscript; OCRmyPDF 17 from pip, if
installed in the venv, is used instead and needs no Ghostscript (it draws with pypdfium2; read in
17.14.1: Ghostscript is only needed there for PDF/A output and as the fallback renderer). The PDF
that comes out is not trusted either: the worker puts it through the same checks as an uploaded
PDF (pipeline.clean_pdf) before reading it.
"""
from __future__ import annotations

import html
import io
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

SPOOL = Path(os.environ.get("VDR_CONVERT_DIR", "/srv/dataroom/var/convert"))
TIMEOUT = 120            # seconds one file may take inside the service
WAIT = 300               # how long the API waits for an answer, queue included
ALIVE_WITHIN = 30        # the service touches .alive more often than this
WORKERS = int(os.environ.get("VDR_CONVERT_WORKERS", "2"))
CHECKERS = int(os.environ.get("VDR_CONVERT_CHECKERS", "2"))
CHECK_MEMORY = 1536 * 1024 * 1024    # address space for the child that reads one PDF or Office file
OCR_WORKERS = int(os.environ.get("VDR_OCR_WORKERS", "1"))
OCR_PAGE_SECONDS = 60     # one page may take this long in OCR (measured on the server: 3 to 8 s)
OCR_LANGUAGES = os.environ.get("VDR_OCR_LANGUAGES", "eng")
OCR_PATH = os.environ.get("VDR_OCR_PATH", "/usr/bin:/bin")      # where tesseract is (Ubuntu: /usr/bin)

# Image limits. A page is drawn 1224 px wide, so nothing is lost by shrinking very large photos;
# the original stays stored for Surge.
MAX_IMAGE_PIXELS = 80_000_000        # one frame, before shrinking (a 100 MP camera is above this)
MAX_FRAMES = 100                     # multi-page TIFF, animated GIF or WebP: one page per frame
MAX_SIDE = 3000                      # longest side kept in the PDF
MAX_ASPECT = 25                      # taller than this (a very long screenshot) cannot be drawn as one page
IMAGE_MEMORY = 1536 * 1024 * 1024    # address space for the child that decodes images
NUMBERS_WAIT = 90                    # how long the API waits for the numbers in a leaked picture, queue included
# A firm's website icon (orgicon.py): small, so tight limits. The worker never sends more than 512 KB.
ICON_SIZE = 128                      # what comes back: a square PNG this many pixels a side (crisp at 2x for 32 px tiles)
ICON_PNG_MAX = 128 * 1024            # what comes back is never larger (a 128 x 128 picture of noise is about 66 KB)
ICON_MAX_BYTES = 512 * 1024
ICON_MAX_PIXELS = 4096 * 4096        # one frame; the largest real favicons are 1024 or 2048 a side
ICON_MEMORY = 768 * 1024 * 1024      # address space for the child that decodes one icon
ICON_TIMEOUT = 20
ICON_WAIT = 60                       # how long the worker waits, queue included
NOT_AN_ICON = "Not an icon this server reads (ICO, PNG, JPEG, GIF or WebP)."

_TEXT_FILTER = "Text (encoded):UTF8,LF,Liberation Mono,en-US,,,,,true"
_IN_FILTER = {
    "txt": _TEXT_FILTER,
    "csv": "CSV:44,34,76,1",
    "tsv": "CSV:9,34,76,1",
    "md": "HTML (StarWriter)",       # Markdown is turned into plain HTML first, without images or raw HTML
}
# Settings written into the clean profile. Values were checked against LibreOffice 24.2:
# Writer/Calc "Update/Link" 0 means never, "Update/Field" 0 never, and
# MacroSecurityLevel 3 with DisableMacrosExecution means no macro runs, signed or not.
_PROFILE_ITEMS = """\
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="BlockUntrustedRefererLinks" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Misc"><prop oor:name="UseLocking" oor:op="fuse"><value>false</value></prop></item>
<item oor:path="/org.openoffice.Office.Writer/Content/Update"><prop oor:name="Link" oor:op="fuse"><value>0</value></prop></item>
<item oor:path="/org.openoffice.Office.Writer/Content/Update"><prop oor:name="Field" oor:op="fuse"><value>0</value></prop></item>
<item oor:path="/org.openoffice.Office.Calc/Content/Update"><prop oor:name="Link" oor:op="fuse"><value>0</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Internet/Proxy"><prop oor:name="ooInetProxyType" oor:op="fuse"><value>0</value></prop></item>
"""
_REGISTRY = ('<?xml version="1.0" encoding="UTF-8"?>\n<oor:items xmlns:oor="http://openoffice.org/2001/registry" '
             'xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">\n'
             + _PROFILE_ITEMS + "</oor:items>\n")


class ConvertError(Exception):
    """The file could not be turned into pages. The message is shown to the uploader. `hold` says which
    engine held it (scanpolicy.hold_info), when the sandboxed check said so."""

    def __init__(self, msg: str = "", hold: dict | None = None):
        super().__init__(msg)
        self.hold = hold


class ServiceDown(ConvertError):
    """The document service is not running or did not answer. Not the file's fault: try again."""


class NotAPicture(ConvertError):
    """A picture handed in for tracing could not be decoded."""


NOT_A_PICTURE = "That file is not a picture this server can read."


# ---------------------------------------------------------------------------------- API side
def to_pdf(src: Path, ext: str, kind: str, workdir: Path, spool: Path | None = None, wait: float = WAIT,
           title: str = "") -> Path:
    """Hand one file to the conversion service and wait for its PDF. `ext` is the type by
    content (pipeline.identify), `kind` is "image" or "office". `title` is the upload's name
    without extension; a CSV's pages are headed with it instead of "input"."""
    return _submit(src, ext, kind, "out.pdf", workdir / "converted.pdf", spool, wait, title)


def pdf_to_drawing(src: Path, workdir: Path, spool: Path | None = None, wait: float = WAIT) -> Path:
    """A PDF as an editable drawing (.odg) in which every line of text is a text box that can be
    changed, for the Office editor. LibreOffice's own PDF import (draw_pdf_import); Collabora's
    built-in import only gives pictures of the pages."""
    return _submit(src, "pdf", "pdf_edit", "out.odg", workdir / "drawing.odg", spool, wait, "")


def submit_check(src: Path, name: str, workdir: Path, spool: Path | None = None, wait: float = WAIT,
                 drop_notes: bool = False, policy: dict | None = None, mime: str | None = None) -> dict:
    """Have the service check one upload. Its files (clean.pdf, feed, outside.<kind>) land in workdir.
    `policy` is scanpolicy.Policy.as_json() (limits, time budget, released holds); `mime` the declared type."""
    return _submit_job(src, "upload", {"kind": "check", "name": name[:200], "drop_notes": drop_notes, "policy": policy or {},
                                       "mime": (mime or "")[:200]}, workdir, spool, max(wait, _budget(policy) + 60))


def submit_convert(src: Path, ext: str, kind: str, workdir: Path, spool: Path | None = None, wait: float = WAIT,
                   title: str = "", policy: dict | None = None) -> dict:
    """Have the service turn a checked file into a clean PDF (workdir/clean.pdf)."""
    return _submit_job(src, ext, {"kind": "convert", "via": kind, "title": title[:80], "policy": policy or {}}, workdir, spool,
                       max(wait, 2 * _budget(policy) + 60))


def submit_yara(src: Path, workdir: Path, spool: Path | None = None, wait: float = WAIT, policy: dict | None = None) -> dict:
    """Have the service read a stored original with the second engine only (a rescan after the rules changed)."""
    return _submit_job(src, "bin", {"kind": "yara", "policy": policy or {}}, workdir, spool, max(wait, _budget(policy) + 60))


def _budget(policy: dict | None) -> int:
    b = (policy or {}).get("time_budget")
    return b if isinstance(b, int) and not isinstance(b, bool) and 10 <= b <= 1800 else TIMEOUT


def _alive_or_raise(spool: Path) -> None:
    alive = spool / ".alive"
    if not alive.exists() or time.time() - alive.stat().st_mtime > ALIVE_WITHIN:
        raise ServiceDown("The document service is not running, so this file cannot be checked yet. Try again later.")


def _submit_job(src: Path, ext: str, meta: dict, workdir: Path, spool: Path | None, wait: float) -> dict:
    spool = spool or SPOOL
    _alive_or_raise(spool)
    job = spool / uuid.uuid4().hex
    job.mkdir()
    os.chmod(job, 0o2770)
    try:
        dst = job / f"input.{ext}"
        shutil.copyfile(src, dst)
        os.chmod(dst, 0o640)
        (job / "ready.part").write_text(json.dumps({**meta, "ext": ext}))
        os.chmod(job / "ready.part", 0o640)
        os.replace(job / "ready.part", job / "ready")
        deadline, nap = time.monotonic() + wait, 0.005
        while not (job / "done").exists():
            if time.monotonic() > deadline:
                raise ServiceDown("The document service did not answer in time. Try again in a minute.")
            time.sleep(nap)
            nap = min(nap * 1.5, 0.1)        # a check is answered in a few tenths of a second: look often at first
        if (job / "error.txt").exists():
            hold = None
            if (job / "hold.json").exists():
                try:
                    hold = json.loads(_read_out(job / "hold.json", 4000))
                except ValueError:
                    hold = None
            raise ConvertError(_read_out(job / "error.txt", 500).decode("utf-8", "replace"), hold if isinstance(hold, dict) else None)
        res = json.loads(_read_out(job / "result.json", 1 << 20))
        workdir.mkdir(parents=True, exist_ok=True)
        for k in ("pdf", "feed", "outside"):
            if res.get(k):
                name = Path(res[k]).name
                _copy_out(job / name, workdir / name)
        return res
    finally:
        shutil.rmtree(job, ignore_errors=True)


def to_sheets(src: Path, ext: str, workdir: Path, spool: Path | None = None, wait: float = WAIT) -> Path:
    """A spreadsheet as a layout (sheetlayout.py): sizes, looks and the text each cell shows, as
    JSON. The sheet viewer draws from it. No formula and no stored value is in it."""
    return _submit(src, ext, "sheets", "out.json", workdir / "sheets.json", spool, wait, "")


def read_table(src: Path, ext: str, workdir: Path, spool: Path | None = None, wait: float = WAIT) -> Path:
    """A request list's cells as text, by sheet, row and column (reqimport.py), as JSON. Only for a
    file that has passed the virus scan and the file check."""
    return _submit(src, ext, "table", "out.json", workdir / "table.json", spool, wait, "",
                   down="The document service is not running, so the list cannot be read. Try again later.")


def read_numbers(data: bytes, workdir: Path, spool: Path | None = None, wait: float = NUMBERS_WAIT):
    """Decode a leaked picture and read the numbers in it, in the document service (ocr.py).
    Returns (pixels as an H x W x 3 uint8 array, [(digits, x, y)]). Raises ConvertError when the
    service is not running, has no number reader, or cannot read the picture."""
    pixels, words, _ = read_picture(data, workdir, spool, wait)
    return pixels, words


def read_picture(data: bytes, workdir: Path, spool: Path | None = None, wait: float = NUMBERS_WAIT):
    """Decode a leaked picture and read it once, in the document service (ocr.py, job "numbers").
    Returns (pixels as an H x W x 3 uint8 array, numbers [(digits, x, y)], words [(text, x, y, w, h)]).
    The words are for matching the picture to pages (textindex.find_pages); an older service that
    sends none gives []. Raises ConvertError as read_numbers does."""
    import numpy as np
    if not capabilities(spool).get("numbers"):
        raise ConvertError("The number reader is not installed on this server.")
    src = workdir / "leak.bin"
    src.write_bytes(data)
    words_at, pixels_at = workdir / "words.json", workdir / "pixels.npy"
    try:
        _submit(src, "img", "numbers", "words.json", words_at, spool, wait, "", extra={"pixels.npy": pixels_at},
                down="The document service is not running, so the picture cannot be read. Try again later.")
    except ConvertError as e:
        if str(e) == NOT_A_PICTURE:
            raise NotAPicture(str(e)) from None
        raise
    got = json.loads(words_at.read_text())
    pixels = np.load(pixels_at, allow_pickle=False)
    h, w = int(got["h"]), int(got["w"])
    if pixels.dtype != np.uint8 or pixels.shape != (h, w, 3):
        raise ConvertError("The picture could not be read.")
    num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)        # noqa: E731
    words = []                      # written by the service that opened a stranger's picture: checked field by field
    for item in got["words"][:5000]:
        if not (isinstance(item, list) and len(item) == 3):
            continue
        d, x, y = item
        if isinstance(d, str) and d.isdigit() and 0 < len(d) <= 30 and all(num(v) for v in (x, y)) \
                and -1 <= x <= w + 1 and -1 <= y <= h + 1:
            words.append((d, float(x), float(y)))
    text = []
    items = got.get("text")
    for item in (items if isinstance(items, list) else [])[:5000]:
        if not (isinstance(item, list) and len(item) == 5):
            continue
        t, x, y, bw, bh = item
        if isinstance(t, str) and 0 < len(t) <= 100 and all(num(v) for v in (x, y, bw, bh)) \
                and -1 <= x <= w + 1 and -1 <= y <= h + 1 and 0 <= bw <= w + 1 and 0 <= bh <= h + 1:
            text.append((t, float(x), float(y), float(bw), float(bh)))
    return pixels, words, text


def icon_png(data: bytes, workdir: Path, spool: Path | None = None, wait: float = ICON_WAIT) -> tuple[bytes, int, int]:
    """A firm's website icon (ICO, PNG, JPEG, GIF or WebP; never SVG), as fetched by the worker
    (orgicon.py), decoded in the document service and given back as a 128 x 128 PNG made from its
    pixels only, with the width and height of the frame it was made from. Raises ConvertError when the
    service cannot read it, ServiceDown when it is not running."""
    src = workdir / "icon.bin"
    src.write_bytes(data[:ICON_MAX_BYTES + 1])
    size_at = workdir / "size.json"
    out = _submit(src, "bin", "icon", "out.png", workdir / "icon.png", spool, wait, "", extra={"size.json": size_at},
                  down="The document service is not running, so the icon cannot be read. Try again later.")
    png = out.read_bytes()
    # written by the service that opened a stranger's bytes: checked before it is kept or served
    if not (len(png) <= ICON_PNG_MAX and png[:8] == b"\x89PNG\r\n\x1a\n" and png[12:16] == b"IHDR"
            and int.from_bytes(png[16:20], "big") == ICON_SIZE and int.from_bytes(png[20:24], "big") == ICON_SIZE):
        raise ConvertError("The icon could not be read.")
    try:
        got = json.loads(size_at.read_text())
        w, h = got["w"], got["h"]
        if not (type(w) is int and type(h) is int and 0 < w * h <= ICON_MAX_PIXELS):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        raise ConvertError("The icon could not be read.") from None
    return png, w, h


def capabilities(spool: Path | None = None) -> dict:
    """What the running document service says it can do, from .alive. Empty when it is not running,
    or is an older build that writes nothing there."""
    alive = (spool or SPOOL) / ".alive"
    try:
        if time.time() - alive.stat().st_mtime > ALIVE_WITHIN:
            return {}
        got = json.loads(alive.read_text() or "{}")
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _submit(src: Path, ext: str, kind: str, out_name: str, out: Path, spool: Path | None, wait: float, title: str,
            extra: dict | None = None, down: str = "") -> Path:
    spool = spool or SPOOL
    alive = spool / ".alive"
    if not alive.exists() or time.time() - alive.stat().st_mtime > ALIVE_WITHIN:
        raise ServiceDown(down or "The document service is not running, so this file cannot be turned into pages. "
                          "Upload a PDF instead, or try again later.")
    job = spool / uuid.uuid4().hex
    job.mkdir()
    # The service user writes here through the shared group. Keep the setgid bit the spool passes
    # down, so every file made in the job belongs to that group too.
    os.chmod(job, 0o2770)
    try:
        dst = job / f"input.{ext}"
        shutil.copyfile(src, dst)
        os.chmod(dst, 0o640)
        (job / "ready.part").write_text(json.dumps({"ext": ext, "kind": kind, "title": title[:80]}))
        os.chmod(job / "ready.part", 0o640)
        os.replace(job / "ready.part", job / "ready")
        deadline, nap = time.monotonic() + wait, 0.01
        while not (job / "done").exists():
            if time.monotonic() > deadline:
                raise ServiceDown("The document service did not answer in time. Try again in a minute.")
            time.sleep(nap)
            nap = min(nap * 1.5, 0.2)
        if (job / "error.txt").exists():
            raise ConvertError(_read_out(job / "error.txt", 300).decode("utf-8", "replace"))
        _copy_out(job / out_name, out)
        for name, dest in (extra or {}).items():
            _copy_out(job / name, dest)
        return out
    finally:
        shutil.rmtree(job, ignore_errors=True)


# The service writes into the job folder as its own user. What we read back is opened without following a
# symlink and must be a regular file, so a compromised service cannot point us at our own files (.env, the
# store) and have them copied out or echoed as an error (security review L16).
def _open_out(path: Path) -> int:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0))
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ConvertError("The document service gave back something that is not a file")
    return fd


def _read_out(path: Path, limit: int) -> bytes:
    try:
        fd = _open_out(path)
    except OSError:
        raise ConvertError("The document service gave back something that is not a file") from None
    with os.fdopen(fd, "rb") as f:
        return f.read(limit)


def _copy_out(src: Path, dst: Path) -> None:
    try:
        fd = _open_out(src)
    except OSError:
        raise ConvertError("The document service gave back something that is not a file") from None
    with os.fdopen(fd, "rb") as f, open(dst, "wb") as out:
        shutil.copyfileobj(f, out, 1 << 20)


# ------------------------------------------------------------------------------ service side
def _env(home: Path) -> dict:
    return {"PATH": "/usr/bin:/bin", "HOME": str(home), "LANG": "C.UTF-8", "SAL_USE_VCLPLUGIN": "svp",
            "TMPDIR": str(home)}


def _run(cmd: list[str], env: dict, timeout: float, preexec=None, cwd=None) -> subprocess.CompletedProcess:
    """Run a command in its own process group and kill the whole group on timeout, so a
    LibreOffice child left behind by its launcher cannot keep running."""
    p = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
                         preexec_fn=preexec, cwd=cwd)
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        p.communicate()
        raise
    finally:
        try:
            os.killpg(p.pid, signal.SIGKILL)      # nothing of this job outlives it
        except ProcessLookupError:
            pass
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)


def clean_profile(base: Path) -> Path:
    """A LibreOffice profile made once when the service starts, copied for every job."""
    for old in [*base.glob(".profile-*"), *base.glob(".home-*")]:        # left by an earlier start
        shutil.rmtree(old, ignore_errors=True)
    prof = base / f".profile-{os.getpid()}"
    home = base / f".home-{os.getpid()}"
    home.mkdir(exist_ok=True)
    _run(["soffice", f"-env:UserInstallation=file://{prof}", "--headless", "--norestore", "--terminate_after_init"],
         _env(home), 120)
    shutil.rmtree(home, ignore_errors=True)
    user = prof / "user"
    user.mkdir(parents=True, exist_ok=True)
    reg = user / "registrymodifications.xcu"
    text = reg.read_text() if reg.exists() else ""
    if "</oor:items>" in text:
        text = text.replace("</oor:items>", _PROFILE_ITEMS + "</oor:items>")
    else:
        text = _REGISTRY
    reg.write_text(text)
    return prof


def markdown_to_html(src: Path, dst: Path) -> None:
    """Markdown to plain HTML for LibreOffice. Raw HTML in the file is shown as text, never
    interpreted; images are dropped (an image link could point at a file or a web address)."""
    from markdown_it import MarkdownIt
    md = MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False}).enable("table")
    # an image becomes its description; nothing is ever loaded from a file or a web address
    md.add_render_rule("image", lambda self, tokens, idx, options, env: html.escape(tokens[idx].content))
    body = md.render(src.read_text(encoding="utf-8"))
    dst.write_text("<!DOCTYPE html><html><head><meta charset=\"utf-8\"><title></title></head>"
                   "<body style=\"font-family: Carlito, 'Liberation Sans', sans-serif\">" + body + "</body></html>",
                   encoding="utf-8")


def copy_profile(template: Path, prof: Path) -> None:
    """Copy the clean profile file by file. shutil.copytree also copies directory modes and extended
    attributes, which the sandbox refuses on the setgid spool."""
    for d, dirs, files in os.walk(template):
        out = prof / Path(d).relative_to(template)
        out.mkdir(mode=0o700, exist_ok=True)
        for f in files:
            shutil.copyfile(Path(d) / f, out / f)


def office_to_pdf(job: Path, src: Path, ext: str, template: Path, timeout: float = TIMEOUT, to: str = "pdf",
                  infilter: str | None = None) -> Path:
    prof = job / "profile"
    copy_profile(template, prof)
    try:
        cmd = ["soffice", f"-env:UserInstallation=file://{prof}", "--headless", "--norestore", "--nolockcheck",
               "--nodefault", "--nologo", "--nofirststartwizard"]
        if ext == "md":
            page = job / "page.html"
            markdown_to_html(src, page)
            src = page
        if infilter or ext in _IN_FILTER:
            cmd.append(f"--infilter={infilter or _IN_FILTER[ext]}")
        outdir = job / "lo"
        outdir.mkdir()
        cmd += ["--convert-to", to, "--outdir", str(outdir), str(src)]
        try:
            r = _run(cmd, _env(job), timeout)
        except subprocess.TimeoutExpired:
            raise ConvertError("The document took too long to open. Save it as a PDF and upload that.") from None
        made = outdir / (src.stem + "." + to)
        if r.returncode != 0 or not made.exists() or made.stat().st_size == 0:
            raise ConvertError("The document could not be opened. It may be damaged or password protected; "
                               "save it as a PDF and upload that.")
        return made
    finally:
        shutil.rmtree(prof, ignore_errors=True)


def _limit_memory():          # runs in the image child before it starts
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (IMAGE_MEMORY, IMAGE_MEMORY))


def image_to_pdf_isolated(src: Path, dst: Path, timeout: float = TIMEOUT) -> None:
    """Decode an image in a child process with its own memory cap, so a hostile image can at
    worst crash that child."""
    code = "import sys; from dataroom.convert import image_to_pdf; image_to_pdf(sys.argv[1], sys.argv[2])"
    env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    try:
        r = _run([sys.executable, "-c", code, str(src), str(dst)], env, timeout, preexec=_limit_memory,
                 cwd=Path(__file__).resolve().parents[1])
    except subprocess.TimeoutExpired:
        raise ConvertError("The image took too long to open.") from None
    if r.returncode != 0:
        msg = r.stderr.decode("utf-8", "replace").strip().splitlines()
        last = msg[-1] if msg else ""
        if last.startswith("dataroom.convert.ConvertError: "):
            raise ConvertError(last.split(": ", 1)[1])
        raise ConvertError("The image could not be opened. It may be damaged.")


def numbers_isolated(src: Path, job: Path, timeout: float = 0) -> None:
    """Decode a leaked picture and read its numbers (ocr.job) in a child process with its own memory
    cap and time limit. Tesseract runs as that child's own child, in its process group, so it is
    killed with it."""
    from . import ocr
    code = "import sys; from dataroom.ocr import job; job(sys.argv[1], sys.argv[2])"
    env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "OMP_THREAD_LIMIT": "1"}
    try:
        r = _run([sys.executable, "-c", code, str(src), str(job)], env, timeout or ocr.TIMEOUT + 15, preexec=_limit_memory,
                 cwd=Path(__file__).resolve().parents[1])
    except subprocess.TimeoutExpired:
        raise ConvertError("The picture took too long to read.") from None
    if r.returncode != 0 or not (job / "words.json").exists() or not (job / "pixels.npy").exists():
        msg = r.stderr.decode("utf-8", "replace").strip().splitlines()
        last = msg[-1] if msg else ""
        if last.startswith("dataroom.convert.ConvertError: "):
            raise ConvertError(last.split(": ", 1)[1])
        print(f"job {job.name}: numbers failed: {last[:200]}", file=sys.stderr, flush=True)
        raise ConvertError("The picture could not be read.")


def image_to_pdf(src: str | Path, dst: str | Path) -> int:
    """Every frame of an image as one PDF page. Orientation from the camera is applied, then
    everything except the pixels is dropped: location, camera, dates, colour profiles, comments.
    Returns the number of pages."""
    import zlib

    import pikepdf
    from PIL import Image, ImageOps, ImageSequence
    try:
        import pi_heif                       # optional: only if installed (LGPL, see DECISIONS.md)
        pi_heif.register_heif_opener()
    except ImportError:
        pass

    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        im = Image.open(src)
    except Image.DecompressionBombError:
        raise ConvertError("The image is too large to open safely.") from None
    except Exception:
        raise ConvertError("The image could not be opened. It may be damaged, or its format is not supported.") from None
    lossy = im.format in ("JPEG", "MPO", "HEIF")      # already lossy: JPEG again; everything else stays lossless
    pdf = pikepdf.Pdf.new()
    total = 0
    for n, frame in enumerate(ImageSequence.Iterator(im), 1):
        if n > MAX_FRAMES:
            raise ConvertError(f"The image has more than {MAX_FRAMES} frames. Send the pages you need as a PDF.")
        w, h = frame.size
        if w * h > MAX_IMAGE_PIXELS:
            raise ConvertError("The image is too large to open safely.")
        if max(w, h) > MAX_ASPECT * min(w, h):
            raise ConvertError("The image is too long and thin to show as a page. Split it into several images.")
        total += w * h
        if total > 4 * MAX_IMAGE_PIXELS:
            raise ConvertError("The image has too many large frames to open safely.")
        page = ImageOps.exif_transpose(frame.copy()) if n == 1 else frame.copy()
        if page.mode in ("RGBA", "LA", "PA") or (page.mode == "P" and "transparency" in page.info):
            page = page.convert("RGBA")
            white = Image.new("RGBA", page.size, (255, 255, 255, 255))
            white.alpha_composite(page)
            page = white
        page = page.convert("RGB")
        page = Image.frombytes("RGB", page.size, page.tobytes())     # pixels only: no EXIF, comment, ICC profile or XMP
        if max(page.size) > MAX_SIDE:
            page.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
        w, h = page.size
        if lossy:
            buf = io.BytesIO()
            page.save(buf, "JPEG", quality=92, subsampling=0, optimize=True)
            data, filt = buf.getvalue(), pikepdf.Name.DCTDecode
        else:
            data, filt = zlib.compress(page.tobytes(), 6), pikepdf.Name.FlateDecode
        xobj = pikepdf.Stream(pdf, data)
        xobj.Type, xobj.Subtype = pikepdf.Name.XObject, pikepdf.Name.Image
        xobj.Width, xobj.Height, xobj.ColorSpace, xobj.BitsPerComponent = w, h, pikepdf.Name.DeviceRGB, 8
        xobj.Filter = filt
        pw, ph = w * 72 / 150, h * 72 / 150        # 150 dpi: a phone photo becomes a page of ordinary size
        pdf.pages.append(pikepdf.Page(pikepdf.Dictionary(
            Type=pikepdf.Name.Page, MediaBox=[0, 0, pw, ph],
            Resources=pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im0=xobj)),
            Contents=pdf.make_stream(f"q {pw:.3f} 0 0 {ph:.3f} 0 0 cm /Im0 Do Q".encode()))))
    if total == 0:
        raise ConvertError("The image has no pictures in it.")
    pdf.save(dst)
    return len(pdf.pages)


def _limit_icon_memory():
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (ICON_MEMORY, ICON_MEMORY))


def icon_isolated(src: Path, dst: Path, timeout: float = ICON_TIMEOUT) -> None:
    """Decode a website icon in a child process with its own memory cap and time limit."""
    code = "import sys; from dataroom.convert import icon_to_png; icon_to_png(sys.argv[1], sys.argv[2])"
    env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    try:
        r = _run([sys.executable, "-c", code, str(src), str(dst)], env, timeout, preexec=_limit_icon_memory,
                 cwd=Path(__file__).resolve().parents[1])
    except subprocess.TimeoutExpired:
        raise ConvertError("The icon took too long to read.") from None
    if r.returncode != 0 or not dst.exists():
        msg = r.stderr.decode("utf-8", "replace").strip().splitlines()
        last = msg[-1] if msg else ""
        if last.startswith("dataroom.convert.ConvertError: "):
            raise ConvertError(last.split(": ", 1)[1])
        raise ConvertError("The icon could not be read.")


def icon_kind(data: bytes) -> str | None:
    """The icon's format by its first bytes, as Pillow names it, or None. SVG is never read: it is a
    program-like document (scripts, external references), not pixels."""
    if data[:4] == b"\x00\x00\x01\x00":
        return "ICO"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "PNG"
    if data[:3] == b"\xff\xd8\xff":
        return "JPEG"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "GIF"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "WEBP"
    return None


def icon_to_png(src: str | Path, dst: str | Path) -> None:
    """One website icon as a 128 x 128 PNG: the largest frame of an ICO (the first of anything animated),
    scaled to fit and centred on transparent. Small icons are scaled up by whole steps without
    smoothing when they fit exactly (16, 32 and 64 stay crisp). Only the pixels are kept. Written as a
    palette PNG when it has 256 colours or fewer (no colour changes), else RGBA, at compression level 9.
    The source frame's width and height go to size.json beside it."""
    from PIL import Image
    data = Path(src).read_bytes()
    if len(data) > ICON_MAX_BYTES:
        raise ConvertError("The icon is too large.")
    head = data[:1024].lstrip().lower()
    if head.startswith((b"<?xml", b"<svg", b"<!doctype svg")) or b"<svg" in head:
        raise ConvertError("SVG icons are not read.")
    fmt = icon_kind(data)
    if fmt is None:
        raise ConvertError(NOT_AN_ICON)
    Image.MAX_IMAGE_PIXELS = ICON_MAX_PIXELS
    try:
        im = Image.open(io.BytesIO(data), formats=[fmt])
        if fmt == "ICO":
            sizes = im.ico.sizes()
            if not sizes:
                raise ConvertError(NOT_AN_ICON)
            best = max(sizes, key=lambda s: (s[0] * s[1], s[0]))
            if best[0] * best[1] > ICON_MAX_PIXELS:
                raise ConvertError("The icon is too large.")
            frame = im.ico.getimage(best)
        else:
            if im.size[0] * im.size[1] > ICON_MAX_PIXELS:
                raise ConvertError("The icon is too large.")
            im.seek(0)
            frame = im
        frame.load()
        w, h = frame.size
        if not (0 < w * h <= ICON_MAX_PIXELS):
            raise ConvertError("The icon is too large.")
        frame = frame.convert("RGBA")
    except ConvertError:
        raise
    except Exception:  # noqa: BLE001 - a decoder's own error says nothing useful to anyone
        raise ConvertError(NOT_AN_ICON) from None
    scale = ICON_SIZE / max(w, h)
    nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
    if (nw, nh) != (w, h):
        if scale > 1 and ICON_SIZE % max(w, h) == 0:
            frame = frame.resize((nw, nh), Image.NEAREST)
        else:
            frame = frame.convert("RGBa").resize((nw, nh), Image.LANCZOS).convert("RGBA")   # premultiplied: no dark fringes
    canvas = Image.new("RGBA", (ICON_SIZE, ICON_SIZE), (0, 0, 0, 0))
    canvas.paste(frame, ((ICON_SIZE - nw) // 2, (ICON_SIZE - nh) // 2))
    clean = Image.frombytes("RGBA", canvas.size, canvas.tobytes())       # pixels only: no profile, text chunks or EXIF
    best = io.BytesIO()
    clean.save(best, "PNG", optimize=True, compress_level=9)
    colours = clean.getcolors(256)
    if colours:                              # 256 colours or fewer: the same pixels as a palette, alpha in tRNS
        index = {c: i for i, (_, c) in enumerate(colours)}
        pal = Image.frombytes("P", clean.size, bytes(index[p] for p in clean.getdata()))
        pal.putpalette([v for _, c in colours for v in c[:3]])
        small = io.BytesIO()
        pal.save(small, "PNG", optimize=True, compress_level=9, transparency=bytes(c[3] for _, c in colours))
        if small.tell() < best.tell():
            best = small
    Path(dst).write_bytes(best.getvalue())
    Path(dst).with_name("size.json").write_text(json.dumps({"w": w, "h": h}))


def _limit_check_memory():
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (CHECK_MEMORY, CHECK_MEMORY))


_SANDBOX_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}


class _Spares:
    """Sandbox children started ahead of need. Each is a fresh process, started exactly as before (same
    command, environment, memory cap and own session), that has already loaded its libraries (about 0.3 s
    of the 0.6 s a check took) and waits on its stdin for the one job it will ever do; it exits after that
    job, so no file is ever read by a process that read another. Measured 16 Nov 2026: a PDF check went
    from about 0.6 s to about 0.3 s. VDR_SANDBOX_SPARES=0 starts each child at the moment of the job instead."""

    def __init__(self, n: int):
        self.n, self.lock, self.ready = n, threading.Lock(), []

    def _start(self) -> subprocess.Popen:
        return subprocess.Popen([sys.executable, "-m", "dataroom.sandbox", "wait"], env=_SANDBOX_ENV, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
                                preexec_fn=_limit_check_memory, cwd=Path(__file__).resolve().parents[1])

    def take(self) -> subprocess.Popen | None:
        with self.lock:
            while self.ready:
                p = self.ready.pop(0)
                if p.poll() is None:
                    return p
        return None

    def fill(self) -> None:
        with self.lock:
            self.ready = [p for p in self.ready if p.poll() is None]
            while len(self.ready) < self.n:
                try:
                    self.ready.append(self._start())
                except OSError:
                    return

    def close(self) -> None:
        with self.lock:
            for p in self.ready:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                    p.communicate()
                except (ProcessLookupError, OSError, ValueError):
                    pass
            self.ready = []


_spares = _Spares(int(os.environ.get("VDR_SANDBOX_SPARES", str(max(CHECKERS, 1)))))


def _run_spare(p: subprocess.Popen, args: list[str], timeout: float) -> subprocess.CompletedProcess:
    try:
        out, err = p.communicate((json.dumps(args) + "\n").encode(), timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        p.communicate()
        raise
    finally:
        try:
            os.killpg(p.pid, signal.SIGKILL)      # nothing of this job outlives it
        except ProcessLookupError:
            pass
    return subprocess.CompletedProcess(args, p.returncode, out, err)


def sandbox_child(args: list[str], out: Path, timeout: float = TIMEOUT) -> dict:
    """Run one step of dataroom/sandbox.py in a child with its own memory cap. Returns its result.
    The child is a spare started ahead (_Spares) when one is waiting, else started now."""
    try:
        p = _spares.take() if _spares.n > 0 else None
        if p is not None:
            r = _run_spare(p, args, timeout)
        else:
            r = _run([sys.executable, "-m", "dataroom.sandbox", *args], _SANDBOX_ENV, timeout, preexec=_limit_check_memory,
                     cwd=Path(__file__).resolve().parents[1])
    except subprocess.TimeoutExpired:
        raise ConvertError("The file took too long to check. Save it as a PDF and upload that.") from None
    finally:
        if _spares.n > 0:
            _spares.fill()                         # the next one loads while this answer is handed back
    if r.returncode == 3 and (out / "blocked.txt").exists():
        hold = None
        try:
            hold = json.loads((out / "blocked.json").read_text()[:4000])
        except (OSError, ValueError):
            pass
        raise ConvertError((out / "blocked.txt").read_text()[:500], hold if isinstance(hold, dict) else None)
    if r.returncode != 0 or not (out / "result.json").exists():
        tail = r.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] if r.stderr else []
        print(f"sandbox {args[0]} failed ({r.returncode}): {tail}", file=sys.stderr, flush=True)
        if r.returncode in (-9, 137) or any("MemoryError" in t for t in tail):
            raise ConvertError("The file needs more memory to check than is allowed, so it was not opened.")
        raise ConvertError("The file could not be checked. It may be damaged; save it as a PDF and upload that.")
    return json.loads((out / "result.json").read_text())


def check_job(job: Path, meta: dict) -> None:
    policy = meta.get("policy") if isinstance(meta.get("policy"), dict) else {}
    sandbox_child(["check", str(job / f"input.{meta['ext']}"), meta.get("name") or "file", str(job),
                   "1" if meta.get("drop_notes") else "0", json.dumps(policy), str(meta.get("mime") or "")[:200]], job,
                  timeout=_budget(policy))


def yara_job(job: Path, meta: dict) -> None:
    policy = meta.get("policy") if isinstance(meta.get("policy"), dict) else {}
    sandbox_child(["yara", str(job / f"input.{meta['ext']}"), str(job), json.dumps(policy)], job, timeout=_budget(policy))


def convert_job(job: Path, meta: dict, template) -> None:
    """A checked file to PDF, then cleaned in a child like an uploaded PDF."""
    ext, src = meta["ext"], job / f"input.{meta['ext']}"
    policy = meta.get("policy") if isinstance(meta.get("policy"), dict) else {}
    made = job / "converted.pdf"
    if meta.get("via") == "image":
        image_to_pdf_isolated(src, made, timeout=_budget(policy))
    else:
        named = job / "named"
        named.mkdir(exist_ok=True)
        safe = re.sub(r"[^\w .,()-]", "", meta.get("title") or "").strip(" .")[:60] or "Sheet1"
        shutil.copyfile(src, named / f"{safe}.{ext}")
        os.replace(office_to_pdf(job, named / f"{safe}.{ext}", ext, template(), timeout=_budget(policy)), made)
    res = sandbox_child(["clean", str(made), str(job), "1", json.dumps(policy)], job, timeout=_budget(policy))
    made.unlink(missing_ok=True)
    (job / "result.json").write_text(json.dumps(res))


def run_job(job: Path, template) -> None:
    """Do one claimed job. Always ends with `done`, and with either its output or error.txt.
    `template` is the clean LibreOffice profile, or a function that makes it on first use."""
    if not callable(template):
        template = (lambda t: (lambda: t))(template)
    try:
        meta = json.loads((job / "taken").read_text())
        ext, kind = meta["ext"], meta["kind"]
        src = job / f"input.{ext}"
        out = job / "out.pdf"
        if kind == "check":
            check_job(job, meta)
            out = None
        elif kind == "yara":                     # a rescan of a stored original with the second engine
            yara_job(job, meta)
            out = None
        elif kind == "convert":
            convert_job(job, meta, template)
            out = None
        elif kind == "image":
            image_to_pdf_isolated(src, out)
        elif kind == "ocr":
            ocr_pdf(job, src, out)
        elif kind == "icon":                     # a firm's website icon, fetched by the worker (orgicon.py)
            out = job / "out.png"
            icon_isolated(src, out)
        elif kind == "numbers":
            numbers_isolated(src, job)
            out = job / "words.json"
            os.chmod(job / "pixels.npy", 0o640)
        elif kind == "pdf_edit":
            out = job / "out.odg"
            os.replace(office_to_pdf(job, src, ext, template(), to="odg", infilter="draw_pdf_import"), out)
            paragraphs(job, out, src, template())
        elif kind == "table":                    # a buyer's request list, read for import (reqimport.py)
            from . import reqimport
            out = job / "out.json"
            reqimport.write(office_to_pdf(job, src, ext, template(), to="fods"), out)
        elif kind == "sheets":
            from . import sheetlayout
            out = job / "out.json"
            try:
                sheetlayout.write(office_to_pdf(job, src, ext, template(), to="fods"), out, src, ext)    # frozen panes come from the upload itself
            except sheetlayout.TooLarge as e:
                raise ConvertError(str(e)) from None
        else:
            named = job / "named"                     # LibreOffice heads spreadsheet pages with the file name
            named.mkdir(exist_ok=True)
            safe = re.sub(r"[^\w .,()-]", "", meta.get("title") or "").strip(" .")[:60] or "Sheet1"
            shutil.copyfile(src, named / f"{safe}.{ext}")
            made = office_to_pdf(job, named / f"{safe}.{ext}", ext, template())
            os.replace(made, out)
        for p in job.iterdir():                  # let the API's group read what the service wrote
            if p.is_file():
                try:
                    os.chmod(p, 0o640)
                except PermissionError:          # input.<ext> and taken belong to the API or worker's
                    pass                         # user on the server; they are 0640 already
    except ConvertError as e:
        if e.hold:
            _write(job / "hold.json", json.dumps(e.hold))
        _write(job / "error.txt", str(e))
    except FileNotFoundError:
        return                                   # the API gave up and removed the job
    except Exception as e:  # noqa: BLE001 - one bad file never stops the service
        print(f"job {job.name} failed: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        _write(job / "error.txt", "The file could not be turned into pages. Save it as a PDF and upload that.")
    finally:
        shutil.rmtree(job / "lo", ignore_errors=True)
        shutil.rmtree(job / "named", ignore_errors=True)
        shutil.rmtree(job / "profile", ignore_errors=True)
        _write(job / "done", "")


_ocr_cmd: dict[str, tuple[list[str], int]] = {}


def ocr_command() -> tuple[list[str], int] | None:
    """How to run OCRmyPDF here, and its major version: the copy in this Python if there is one
    (pip, `requirements-ocr.txt`, 17.x), else the system's (Ubuntu's `ocrmypdf` package, 15.x)."""
    if OCR_PATH not in _ocr_cmd:
        import importlib.metadata
        import importlib.util
        if importlib.util.find_spec("ocrmypdf") is not None:
            _ocr_cmd[OCR_PATH] = ([sys.executable, "-m", "ocrmypdf"], int(importlib.metadata.version("ocrmypdf").split(".")[0]))
        elif exe := shutil.which("ocrmypdf", path=OCR_PATH):
            try:
                v = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=30,
                                   env={"PATH": OCR_PATH, "LANG": "C.UTF-8"}).stdout.strip()
                _ocr_cmd[OCR_PATH] = ([exe], int(re.match(r"(\d+)", v).group(1)))
            except (OSError, subprocess.SubprocessError, AttributeError):
                return None
        else:
            return None
    return _ocr_cmd[OCR_PATH]


def ocr_missing() -> str | None:
    """Why OCR cannot run here, or None if it can."""
    cmd = ocr_command()
    if cmd is None:
        return "OCR is not installed on this server (OCRmyPDF is missing)."
    if shutil.which("tesseract", path=OCR_PATH) is None:
        return "OCR is not installed on this server (Tesseract is missing)."
    if cmd[1] < 16 and shutil.which("gs", path=OCR_PATH) is None:
        return "OCR is not installed on this server (OCRmyPDF 15 needs Ghostscript)."
    return None


def ocr_args() -> list[str]:
    """OCRmyPDF's options for its version. Every page is drawn again and read (force), the output is a
    plain PDF, nothing is optimised, one page at a time. OCRmyPDF 16 and later draw pages with
    pypdfium2 and need no Ghostscript; 15 (Ubuntu 24.04's package) draws them with Ghostscript and
    returns a page with a CropBox as its whole sheet (textindex puts the CropBox back)."""
    cmd, major = ocr_command()
    # --oversample 300: a page scanned below 300 dpi is drawn at 300 with smoothing before it is read.
    # Measured on the server: a noisy 150 dpi scan read at its own pixels gave Tesseract nothing at all;
    # drawn at 300 it read every line.
    common = ["--output-type", "pdf", "--optimize", "0", "--jobs", "1", "--oversample", "300", "-l", OCR_LANGUAGES,
              "--tesseract-timeout", str(OCR_PAGE_SECONDS), "--max-image-mpixels", "250", "-q"]
    if major >= 16:
        return cmd + ["--mode", "force", "--rasterizer", "pypdfium", "--pdf-renderer", "fpdf2"] + common
    # hocr, not 15's default sandwich: measured on the server, sandwich's word boxes stop short of the
    # last letter (50 of 785 dark pixels of a word left outside), hocr's cover all of it
    return cmd + ["--force-ocr", "--pdf-renderer", "hocr"] + common


def ocr_pdf(job: Path, src: Path, out: Path) -> None:
    """Add a Tesseract text layer to every page of src with OCRmyPDF. Each page is drawn again from
    the PDF and read; what comes back is the same pages with the words laid invisibly over them.
    One page at a time and one thread for Tesseract, so a job uses one core; the service's cgroup
    caps its memory."""
    why = ocr_missing()
    if why:
        raise ConvertError(why)
    import pikepdf
    with pikepdf.open(src) as p:
        pages = len(p.pages)
    env = {"PATH": OCR_PATH, "HOME": str(job), "TMPDIR": str(job), "LANG": "C.UTF-8",
           "OMP_THREAD_LIMIT": "1"}
    cmd = ocr_args() + [str(src), str(out)]
    try:
        r = _run(cmd, env, 30 + OCR_PAGE_SECONDS * pages, cwd=job)
    except subprocess.TimeoutExpired:
        raise ConvertError("OCR took too long.") from None
    if r.returncode != 0 or not out.exists() or out.stat().st_size == 0:
        print(f"job {job.name}: ocrmypdf exit {r.returncode}: {r.stderr.decode('utf-8', 'replace')[-500:]}", file=sys.stderr, flush=True)
        raise ConvertError("OCR could not read these pages.")


def paragraphs(job: Path, odg: Path, src: Path, template: Path) -> None:
    """Merge the drawing's line boxes into paragraph boxes (see pdfedit), keeping only the merges
    that leave every line where it was. If anything goes wrong the line boxes stay."""
    from . import pdfedit
    started = time.monotonic()
    test = job / "merged.odg"

    def export(drawing: bytes) -> bytes:
        test.write_bytes(drawing)
        shutil.rmtree(job / "lo", ignore_errors=True)
        return office_to_pdf(job, test, "odg", template).read_bytes()

    try:
        lines, original = odg.read_bytes(), src.read_bytes()
        merged, groups = pdfedit.merge(lines, original)
        if not groups:
            return
        adjust = pdfedit.moved(groups, export(merged))
        skip: set[int] = set()
        if adjust:                                   # one more try with a little more, or less, room
            merged, _ = pdfedit.merge(lines, original, adjust=adjust)
            skip = set(pdfedit.moved(groups, export(merged), only=set(adjust)))
            if len(skip) == len(groups):
                return
            if skip:
                merged, _ = pdfedit.merge(lines, original, skip=skip, adjust=adjust)
        tmp = job / "out.odg.part"
        tmp.write_bytes(merged)
        os.replace(tmp, odg)
        print(f"job {job.name}: {len(groups) - len(skip)} of {len(groups)} paragraphs merged "
              f"in {time.monotonic() - started:.1f}s", file=sys.stderr, flush=True)
    except Exception as e:  # noqa: BLE001 - the line boxes still work
        print(f"job {job.name}: paragraphs left as lines: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
    finally:
        test.unlink(missing_ok=True)


def _write(p: Path, text: str) -> None:
    try:
        p.write_text(text)
        os.chmod(p, 0o640)
    except OSError:
        pass


def pool_of(meta_kind: str) -> str:
    # Reading a leaked picture is short (about a second, 60 s at most) and someone is waiting on it,
    # so it shares the fast pool with the file checks, not the LibreOffice queue. OCR has its own.
    # A website icon is the same: tiny, under a second.
    if meta_kind in ("check", "numbers", "icon", "yara"):
        return "check"
    return "ocr" if meta_kind == "ocr" else "convert"


def claim(spool: Path, pool: str | None = None) -> Path | None:
    """Take the oldest waiting job (of one pool, when given: check, ocr or convert). Renaming `ready`
    is atomic, so two workers never take the same one. A job whose kind cannot be read goes to the
    convert pool, which fails it with a reason."""
    waiting = []
    for p in spool.iterdir():
        try:
            if p.is_dir() and not p.name.startswith(".") and (p / "ready").exists():
                if pool is not None:
                    try:
                        k = json.loads((p / "ready").read_text()).get("kind", "")
                    except (ValueError, AttributeError):
                        k = ""
                    if pool_of(k) != pool:
                        continue
                waiting.append(((p / "ready").stat().st_mtime, p))
        except OSError:
            continue
    for _, p in sorted(waiting):
        try:
            os.rename(p / "ready", p / "taken")
            return p
        except OSError:
            continue
    return None


def sweep(spool: Path, older_than: float = 3600) -> None:
    """Remove jobs left behind by an API process that died."""
    for p in spool.iterdir():
        try:
            if p.is_dir() and not p.name.startswith(".") and time.time() - p.stat().st_mtime > older_than:
                shutil.rmtree(p, ignore_errors=True)
        except OSError:
            continue


def serve(spool: Path = SPOOL, workers: int = WORKERS, stop: threading.Event | None = None, checkers: int | None = None,
          ocr_workers: int = OCR_WORKERS) -> None:
    """The long-running service: a pool of checkers, a pool of converters and a pool for OCR taking jobs
    from the spool, so a long scan never makes an upload wait. The LibreOffice profile is made when the
    first Office job needs it, so checks start at once."""
    spool.mkdir(parents=True, exist_ok=True)
    for old in [*spool.glob(".profile-*"), *spool.glob(".home-*")]:        # left by an earlier start
        shutil.rmtree(old, ignore_errors=True)
    from . import ocr
    caps = {"numbers": ocr.available()}          # one reading of a leaked picture gives its numbers and its words (ocr.job)
    part = spool / ".alive.part"
    part.write_text(json.dumps(caps))
    os.chmod(part, 0o644)
    os.replace(part, spool / ".alive")         # touched from here on; its text stays what this service can do
    stop = stop or threading.Event()
    lock, made, plock = threading.Lock(), [], threading.Lock()

    def template() -> Path:
        with plock:
            if not made:
                made.append(clean_profile(spool))
            return made[0]

    def work(pool: str):
        idle = 0.02 if pool == "check" else 0.1         # someone is waiting on a check (a redaction, an edit): pick it up within 20 ms
        while not stop.is_set():
            with lock:
                job = claim(spool, pool)
            if job is None:
                stop.wait(idle)
                continue
            run_job(job, template)

    if _spares.n > 0:
        _spares.fill()

    sizes = {"check": checkers if checkers is not None else max(CHECKERS, 1), "convert": workers, "ocr": ocr_workers}
    threads = [threading.Thread(target=work, args=(pool,), daemon=True) for pool, n in sizes.items() for _ in range(n)]
    for t in threads:
        t.start()
    print(f"checking and converting files dropped in {spool}: {sizes['check']} checkers, {sizes['convert']} converters, "
          f"{sizes['ocr']} for OCR ({ocr_missing() or 'OCR ready'}); can read pictures: {caps['numbers']}", flush=True)
    last_sweep = 0.0
    while not stop.is_set():
        (spool / ".alive").touch()
        if time.time() - last_sweep > 300:
            sweep(spool)
            last_sweep = time.time()
        stop.wait(2)
    for t in threads:
        t.join(timeout=TIMEOUT + 5)
    _spares.close()


if __name__ == "__main__":     # pragma: no cover
    serve(Path(sys.argv[1]) if len(sys.argv) > 1 else SPOOL)
