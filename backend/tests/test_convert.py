"""Every accepted type ends as a checked PDF, by way of the sandboxed document service.

The service runs here in a background thread on a throwaway spool, exactly as it runs under
systemd (deploy/dataroom-convert.service), minus the sandbox. Samples are real files: written
as OpenDocument and saved as Word, Excel and PowerPoint by LibreOffice, and images from Pillow.
"""
import json
import os
import shutil
import threading
import time
import zipfile
from pathlib import Path

import pikepdf
import pypdfium2 as pdfium
import pytest
from PIL import Image

import samples
from dataroom import convert, pipeline
from dataroom.pipeline import Blocked, check_zip, identify, normalise_text, process, render_pdf

HAVE_SOFFICE = shutil.which("soffice") is not None
needs_soffice = pytest.mark.skipif(not HAVE_SOFFICE, reason="LibreOffice is not installed")


@pytest.fixture(scope="module")
def spool(tmp_path_factory):
    """The document service, running on its own spool for the length of this module."""
    if not HAVE_SOFFICE:
        pytest.skip("LibreOffice is not installed")
    sp = tmp_path_factory.mktemp("spool")
    stop = threading.Event()
    t = threading.Thread(target=convert.serve, args=(sp, 2, stop), daemon=True)
    t.start()
    for _ in range(300):
        if (sp / ".alive").exists():
            break
        time.sleep(0.1)
    yield sp
    stop.set()
    t.join(timeout=30)


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    d = tmp_path_factory.mktemp("samples")
    made = samples.image_samples(d)
    if HAVE_SOFFICE:
        made.update(samples.office_samples(d))
    return made


def text_of(pdf: Path) -> str:
    doc = pdfium.PdfDocument(str(pdf))
    try:
        return " ".join(doc[i].get_textpage().get_text_range() for i in range(len(doc)))
    finally:
        doc.close()


# ------------------------------------------------------------------ type by content
def test_every_type_is_identified_by_its_content(files):
    expect = {"jpg": "jpg", "png": "png", "tiff": "tiff", "webp": "webp", "gif": "gif", "bmp": "bmp",
              "docx": "docx", "doc": "doc", "odt": "odt", "rtf": "rtf", "xlsx": "xlsx", "xls": "xls", "ods": "ods",
              "pptx": "pptx", "ppt": "ppt", "odp": "odp", "md": "md", "txt": "txt", "csv": "csv", "tsv": "tsv"}
    for ext, path in files.items():
        assert identify(path, f"Some file.{ext.upper()}") == expect[ext], ext
    assert identify(files["jpg"], "photo.jpeg") == "jpg"
    if "doc" in files:
        assert identify(files["doc"], "old memo.docx") == "doc"          # an old Word file with a new name is still read
        with pytest.raises(Blocked, match="not a real XLSX"):
            check_zip(files["docx"], "xlsx")                            # a Word file named as a workbook
        with pytest.raises(Blocked, match="not a real XLS"):
            identify(files["doc"], "model.xls")                         # an old Word file named as an old workbook
        with pytest.raises(Blocked, match="not a real PPTX"):
            check_zip(files["docx"], "pptx")
    with pytest.raises(Blocked, match="not a real PNG"):
        identify(files["jpg"], "photo.png")
    with pytest.raises(Blocked, match="ZIP and other archive files can't be uploaded"):
        identify(files["jpg"], "everything.zip")
    with pytest.raises(Blocked, match="not accepted"):
        identify(files["jpg"], "setup.exe")


def test_password_protected_office_files_are_refused_with_a_reason(tmp_path):
    p = tmp_path / "locked.xlsx"                        # Office saves a locked .xlsx as a legacy container with this stream
    p.write_bytes(pipeline.OLE + b"\0" * 504 + "EncryptedPackage".encode("utf-16-le") + b"\0" * 64)
    with pytest.raises(Blocked, match="Password protected"):
        identify(p, "Model.xlsx")
    z = tmp_path / "enc.docx"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", "<w/>")
    raw = bytearray(z.read_bytes())
    for sig in (b"PK\x03\x04", b"PK\x01\x02"):                # set the "encrypted" flag on every entry
        i = 0
        while (i := raw.find(sig, i)) != -1:
            off = 6 if sig == b"PK\x03\x04" else 8
            raw[i + off] |= 1
            i += 4
    z.write_bytes(bytes(raw))
    with pytest.raises(Blocked, match="Password protected"):
        check_zip(z, "docx")


def test_zip_bombs_and_unsafe_containers_are_never_opened(tmp_path):
    bomb = tmp_path / "bomb.docx"
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", b"\0" * 60_000_000)    # 60 MB of zeros packs to about 60 KB
    assert bomb.stat().st_size < 200_000
    with pytest.raises(Blocked, match="zip bomb"):
        check_zip(bomb, "docx")
    many = tmp_path / "many.xlsx"
    with zipfile.ZipFile(many, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        for i in range(pipeline.ZIP_MAX_ENTRIES + 1):
            zf.writestr(f"xl/p{i}.xml", "")
    with pytest.raises(Blocked, match="parts inside"):
        check_zip(many, "xlsx")
    sneaky = tmp_path / "sneaky.pptx"
    with zipfile.ZipFile(sneaky, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("ppt/presentation.xml", "<p/>")
        zf.writestr("../../etc/cron.d/x", "boom")
    with pytest.raises(Blocked, match="unsafe"):
        check_zip(sneaky, "pptx")
    empty = tmp_path / "empty.docx"
    with zipfile.ZipFile(empty, "w") as zf:
        zf.writestr("hello.txt", "not a document")
    with pytest.raises(Blocked, match="archive files can't be uploaded"):    # a plain ZIP with an Office name is an archive
        check_zip(empty, "docx")
    odt = tmp_path / "fake.odt"
    with zipfile.ZipFile(odt, "w") as zf:
        zf.writestr("mimetype", "application/vnd.oasis.opendocument.spreadsheet")
    with pytest.raises(Blocked, match="not a real ODT"):
        check_zip(odt, "odt")
    macro = tmp_path / "macro.docm"
    with zipfile.ZipFile(macro, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", "<w/>")
        zf.writestr("word/vbaProject.bin", b"\0" * 100)
    assert check_zip(macro, "docm") == ["Macros were not run and are not in the pages"]


def test_text_in_any_common_encoding_becomes_utf8(tmp_path):
    for raw, enc_note in [("Café 25€\r\nZoë".encode("cp1252"), ["Read as Windows text (not UTF-8)"]),
                          ("Café 25€\r\nZoë".encode("utf-16"), []), ("﻿Café 25€\r\nZoë".encode("utf-8"), [])]:
        src, dst = tmp_path / "in.txt", tmp_path / "out.txt"
        src.write_bytes(raw)
        assert normalise_text(src, dst) == enc_note
        assert dst.read_text(encoding="utf-8") == "Café 25€\nZoë"
    big = tmp_path / "big.csv"
    big.write_bytes(b"a,b\n" * (pipeline.TEXT_MAX // 4 + 1))
    with pytest.raises(Blocked, match="larger than"):
        normalise_text(big, tmp_path / "x")
    binary = tmp_path / "bin.txt"
    binary.write_bytes(b"MZ\x90\x00\x03\x00 a program")
    with pytest.raises(Blocked, match="not a real TXT"):
        identify(binary, "notes.txt")


# ------------------------------------------------------------------ through the service
@needs_soffice
@pytest.mark.parametrize("ext,expect,pages", [
    ("docx", "Information Memorandum", 1), ("doc", "Information Memorandum", 1), ("odt", "Information Memorandum", 1),
    ("rtf", "Information Memorandum", 1), ("xlsx", "FY2024", 2), ("xls", "FY2024", 2), ("ods", "FY2024", 2),
    ("pptx", "management presentation", 2), ("ppt", "management presentation", 2), ("odp", "management presentation", 2),
    ("md", "Data room index", 1), ("txt", "Revenue grew 15%", 1), ("csv", "Smith, Jones & Co", 1), ("tsv", "Acme Corp", 1)])
def test_office_and_text_files_become_checked_pdfs(spool, files, tmp_path, ext, expect, pages):
    rep, clean = process(files[ext], f"Willow.{ext}", tmp_path, spool)
    assert rep.converted and rep.kind == ext and rep.pages == pages
    assert rep.notes[0].startswith("Turned into pages from a")
    assert rep.sha256 == pipeline.sha256_of(files[ext])            # the fingerprint is of what was uploaded
    text = text_of(clean)
    assert expect in text, text[:300]
    assert len(list(render_pdf(clean, 612))) == pages
    if ext in ("docx", "doc", "odt", "rtf"):
        assert "Zürich" in text and "東京" in text                   # fonts and Unicode survive
    if ext in ("xlsx", "xls", "ods"):
        assert "2.9" in text and "3.6" in text and "Err:" not in text   # formulas show their values
    if ext == "csv":
        assert "Willow" in text and "input" not in text            # pages are headed with the file's own name


@needs_soffice
def test_markdown_never_runs_html_or_fetches_images(spool, files, tmp_path):
    rep, clean = process(files["md"], "index.md", tmp_path, spool)
    text = text_of(clean)
    assert "<script>alert(1)</script>" in text                     # shown as text, not taken as HTML
    assert "Financials" in text and "Folder" in text            # the table is a table
    assert "example.com" not in text and "Willow logo" in text     # the image is dropped, its words kept
    assert "vmi" not in text                                       # a file:// image is left as plain text, never read


@needs_soffice
def test_a_document_cannot_pull_another_file_into_its_pages(spool, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET-MASTER-KEY-0123456789")
    src = tmp_path / "linked.odt"
    src.write_bytes(samples.linked_odt(str(secret)))
    rep, clean = process(src, "linked.odt", tmp_path, spool)
    text = text_of(clean)
    assert "Before the link." in text and "After the link." in text
    assert "TOP-SECRET" not in text and b"TOP-SECRET" not in clean.read_bytes()


def test_images_become_pages_with_orientation_fixed_and_details_removed(spool, files, tmp_path):
    rep, clean = process(files["jpg"], "IMG_0042.JPG", tmp_path, spool)
    assert rep.converted and rep.pages == 1 and "Location, camera and other hidden details were removed" in rep.notes
    raw = clean.read_bytes()
    for needle in (b"Phone maker", b"Phone 15", b"secret comment", b"Exif", b"GPS"):
        assert needle not in raw, needle
    page = next(render_pdf(clean, 800))
    assert page.shape[0] > page.shape[1]                           # stored sideways, shown upright (1200 x 800 turned)
    with pikepdf.open(clean) as pdf:
        assert "/Metadata" not in pdf.Root and not pdf.docinfo.keys() - {"/Producer"}

    (tmp_path / "t").mkdir()
    rep, _ = process(files["tiff"], "scan.tif", tmp_path / "t", spool)
    assert rep.pages == 3                                          # one page per frame
    (tmp_path / "g").mkdir()
    rep, _ = process(files["gif"], "anim.gif", tmp_path / "g", spool)
    assert rep.pages == 2
    for ext in ("png", "webp", "bmp"):
        (tmp_path / ext).mkdir()
        rep, clean = process(files[ext], f"x.{ext}", tmp_path / ext, spool)
        assert rep.pages == 1, ext
    page = next(render_pdf(clean, 600))
    assert page[5, 5].tolist() == [255, 255, 255]                  # transparent areas are white paper, not black


def test_images_that_are_too_big_or_odd_are_refused(spool, tmp_path):
    cases = {
        "huge.png": (Image.new("1", (10_000, 9_000)), "limit is 80 million pixels"),
        "long.png": (Image.new("RGB", (100, 3_000), "white"), "too long and thin"),
    }
    for name, (im, msg) in cases.items():
        p = tmp_path / name
        im.save(p)
        (tmp_path / name.split(".")[0]).mkdir()
        with pytest.raises(Blocked, match=msg):
            process(p, name, tmp_path / name.split(".")[0], spool)
    frames = [Image.new("RGB", (20, 20), (i, 255 - i, (i * 7) % 256)) for i in range(convert.MAX_FRAMES + 1)]
    gif = tmp_path / "many.gif"
    frames[0].save(gif, save_all=True, append_images=frames[1:])
    (tmp_path / "many").mkdir()
    with pytest.raises(Blocked, match="more than 100 frames"):
        process(gif, "many.gif", tmp_path / "many", spool)
    broken = tmp_path / "broken.png"
    broken.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 200)
    (tmp_path / "broken").mkdir()
    with pytest.raises(Blocked, match="could not be opened"):
        process(broken, "broken.png", tmp_path / "broken", spool)


def test_heic_is_refused_until_its_library_is_allowed(tmp_path):
    p = tmp_path / "IMG_1.HEIC"
    p.write_bytes(b"\0\0\0\x18ftypheic\0\0\0\0mif1heic" + b"\0" * 100)
    if pipeline.heic_supported():
        assert identify(p, "IMG_1.HEIC") == "heic"
    else:
        with pytest.raises(Blocked, match="HEIC photos cannot be opened"):
            identify(p, "IMG_1.HEIC")


def test_when_the_service_is_down_the_upload_is_refused_at_once(files, tmp_path):
    dead = tmp_path / "dead"
    dead.mkdir()
    t = time.monotonic()
    with pytest.raises(Blocked, match="document service is not running"):
        process(files["png"], "x.png", tmp_path, dead)
    assert time.monotonic() - t < 1
    (dead / ".alive").touch()
    old = time.time() - 120
    os.utime(dead / ".alive", (old, old))                          # a service that stopped two minutes ago
    with pytest.raises(Blocked, match="not running"):
        process(files["png"], "x.png", tmp_path, dead)


def test_a_job_the_service_never_answers_times_out(files, tmp_path):
    quiet = tmp_path / "quiet"
    quiet.mkdir()
    (quiet / ".alive").touch()
    with pytest.raises(convert.ConvertError, match="did not answer in time"):
        convert.to_pdf(files["png"], "png", "image", tmp_path, quiet, wait=0.5)
    assert [p for p in quiet.iterdir() if not p.name.startswith(".")] == []   # the job is cleaned up


def test_the_service_survives_a_bad_job_and_keeps_going(spool, files, tmp_path):
    job = spool / "manual-bad-job"
    job.mkdir()
    (job / "ready").write_text("not json")
    for _ in range(100):
        if (job / "done").exists():
            break
        time.sleep(0.1)
    assert (job / "error.txt").exists()
    shutil.rmtree(job)
    rep, _ = process(files["bmp"], "after.bmp", tmp_path, spool)    # still working
    assert rep.pages == 1


def test_even_a_pdf_is_read_only_inside_the_service(tmp_path):
    """Since 020 the API and the worker never parse an upload: a PDF is checked by the service too."""
    from test_pipeline import make_pdf
    src = make_pdf(tmp_path / "a.pdf")
    with pytest.raises(pipeline.ServiceDown, match="not running"):
        process(src, "a.pdf", tmp_path / "x", tmp_path / "no-service")
    rep, clean = process(src, "a.pdf", tmp_path / "y")                 # the run's own service
    assert rep.kind == "pdf" and not rep.converted and rep.pages == 3 and clean.exists()
    assert rep.scan["status"] == "clean"


def test_a_job_whose_input_belongs_to_another_user_still_finishes(tmp_path, monkeypatch):
    """On the server the worker (user dataroom) writes input.<ext> and ready, and the service runs as
    dataroom-convert, so it may not chmod those two. That once failed every live upload."""
    from test_pipeline import make_pdf
    job = tmp_path / "job"
    job.mkdir()
    make_pdf(job / "input.upload")
    (job / "taken").write_text(json.dumps({"ext": "upload", "kind": "check", "name": "a.pdf"}))
    real = os.chmod
    def chmod(p, mode, *a, **k):
        if Path(p).name in ("input.upload", "taken"):
            raise PermissionError(1, "Operation not permitted", str(p))
        return real(p, mode, *a, **k)
    monkeypatch.setattr(os, "chmod", chmod)
    convert.run_job(job, None)
    assert (job / "done").exists() and not (job / "error.txt").exists()
    assert json.loads((job / "result.json").read_text())


def test_converted_pages_are_marked_like_any_page(spool, files, tmp_path):
    """A Word file goes all the way: converted, cleaned, rendered, marked, cropped, traced."""
    from dataroom import mark
    if "docx" not in files:
        pytest.skip("LibreOffice is not installed")
    key, code = b"s" * 32, mark.new_code()
    rep, clean = process(files["docx"], "memo.docx", tmp_path, spool)
    pages = list(render_pdf(clean, 1224))
    served = mark.mark_page(pages[0], code, key, f"jane@lender.example · {code}")
    r = mark.trace(served[100:400, 100:600], pages, key)
    assert r.ok and r.code == code


# ---------------------------------------------------------------------------- numbers in a leaked picture (ocr.py)
from dataroom import ocr  # noqa: E402

needs_tesseract = pytest.mark.skipif(not ocr.available(), reason="Tesseract is not installed")


def test_the_service_says_whether_it_can_read_numbers(spool, tmp_path):
    assert convert.capabilities(spool) == {"numbers": ocr.available()}
    assert convert.capabilities(tmp_path / "no-service") == {}
    old = tmp_path / "old"
    old.mkdir()
    (old / ".alive").touch()                                          # a service from before 13 Nov writes nothing there
    assert convert.capabilities(old) == {}
    with pytest.raises(convert.ConvertError, match="number reader is not installed"):
        convert.read_numbers(b"x", tmp_path, old)


@needs_tesseract
def test_a_leaked_picture_is_opened_and_read_in_the_service(spool, tmp_path):
    """The API hands over the bytes as uploaded; the service decodes them and reads the numbers.
    What comes back is plain pixels and checked JSON."""
    import io
    import json

    import numpy as np

    from dataroom import sheet
    from sheet_model import model_layout
    from test_sheet import KEY, served
    g = sheet.Geom(sheet.fit_columns(sheet.load(json.dumps(model_layout()).encode()))["sheets"][0], 1.0)
    pad = sheet.Pad(KEY, "file/1", 1, 100, g.ncols)
    piece = served(g, pad, "7KQ2M9XA", 300, 400, 400, 300)
    buf = io.BytesIO()
    Image.fromarray(piece).save(buf, "JPEG", quality=75)
    pixels, words = convert.read_numbers(buf.getvalue(), tmp_path, spool)
    assert pixels.shape == (300, 400, 3) and pixels.dtype == np.uint8
    assert np.array_equal(pixels, np.asarray(Image.open(io.BytesIO(buf.getvalue())).convert("RGB")))
    shown = {sheet.digits(t) for r in g.rows_in(400, 700) for _, _, t in g.by_row.get(r, ()) if len(sheet.digits(t)) >= sheet.MIN_DIGITS}
    assert len(words) >= 20 and sum(w[0] in shown for w in words) >= 0.9 * len(words)
    assert all(0 <= x <= 400 and 0 <= y <= 300 for _, x, y in words)
    with pytest.raises(convert.NotAPicture):
        convert.read_numbers(b"%PDF-1.4\nnot a picture at all", tmp_path, spool)
    bomb = io.BytesIO()
    Image.new("1", (9000, 9000)).save(bomb, "PNG")                    # 81 megapixels in a few kilobytes
    assert len(bomb.getvalue()) < 200_000
    with pytest.raises(convert.NotAPicture):
        convert.read_numbers(bomb.getvalue(), tmp_path, spool)
    assert [p for p in spool.iterdir() if not p.name.startswith(".")] == []        # every job cleaned up
