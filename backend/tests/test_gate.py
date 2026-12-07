"""The upload gate without a database: the virus scan over clamd's socket (against a stand-in that
speaks the same protocol), active content out of PDFs, hidden details out of what outside people get,
and the promise that nothing anyone sees on a page changes."""
import io
import os
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

import numpy as np
import pikepdf
import pytest
from PIL import Image

from dataroom import pipeline, scan, scrub
from dataroom.pipeline import Blocked, check_local, render_pdf
from fake_clamd import EICAR, FakeClamd
from test_pipeline import make_pdf


@pytest.fixture
def clamd(tmp_path):
    d = FakeClamd(tmp_path / "clamd.ctl").start()
    yield d
    d.stop()


# ------------------------------------------------------------------------------------ scan
def test_eicar_is_found_and_clean_files_pass(clamd, tmp_path):
    bad = tmp_path / "notes.txt"
    bad.write_bytes(b"Quarterly notes\n" + EICAR + b"\n")
    r = scan.scan_file(bad, str(clamd.path))
    assert (r.status, r.signature) == ("infected", "Eicar-Signature") and r.engine.startswith("ClamAV 1.4.3")
    with pytest.raises(Blocked, match=r"Virus found \(Eicar-Signature\)"):
        pipeline.scan_stage(bad, str(clamd.path))
    # the string split across two of the 1 MB pieces we stream in is still found
    split = tmp_path / "split.bin"
    split.write_bytes(b"\0" * (1024 * 1024 - 20) + EICAR + b"\0" * 1000)
    assert scan.scan_file(split, str(clamd.path)).status == "infected"
    ok = make_pdf(tmp_path / "ok.pdf")
    r = scan.scan_file(ok, str(clamd.path))
    assert r.status == "clean" and r.signature is None and r.ms >= 0
    assert r.as_json()["status"] == "clean"
    clamd.version_unavailable = True                     # as the real clamd 1.5.4 answers VERSION
    r = scan.scan_file(ok, str(clamd.path))
    assert r.status == "clean" and r.engine.startswith("ClamAV 1.4.3/27820/") and r.sig_version == 27820 and r.sig_age_hours == 0


def test_scanner_down_means_not_scanned_never_clean(tmp_path, clamd):
    pdf = make_pdf(tmp_path / "a.pdf")
    r = scan.scan_file(pdf, str(tmp_path / "nothing-here.ctl"))
    assert r.status == "not_scanned" and r.detail
    assert pipeline.scan_stage(pdf, str(tmp_path / "nothing-here.ctl")).status == "not_scanned"   # goes on, held from outside
    clamd.stop()
    assert scan.scan_file(pdf, str(clamd.path)).status == "not_scanned"
    assert not scan.available(str(clamd.path))
    clamd.start()
    assert scan.available(str(clamd.path))


def test_a_stream_over_clamds_limit_is_not_called_clean(tmp_path):
    small = FakeClamd(tmp_path / "small.ctl", stream_max=1000).start()
    try:
        big = tmp_path / "big.bin"
        big.write_bytes(b"x" * 5000)
        assert scan.scan_file(big, str(small.path)).status == "not_scanned"
    finally:
        small.stop()


def test_limits_exceeded_is_held_with_a_plain_reason():
    assert pipeline.held_reason("Heuristics.Limits.Exceeded.MaxScanSize") == "Too large or too deeply packed for the virus check to read in full"


# ------------------------------------------------------------------------------------ PDF
def _jpeg_with_details() -> tuple[bytes, Image.Image]:
    im = Image.new("RGB", (64, 48), (200, 30, 30))
    for x in range(64):
        im.putpixel((x, x % 48), (0, 0, 0))
    exif = Image.Exif()
    exif[0x010F] = "Canon"            # camera make
    exif[0x0132] = "2026:11:01 10:00:00"
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=90, exif=exif.tobytes(), comment=b"shot at 12 Elm St")
    return buf.getvalue(), im


REAL_CLAMD = os.environ.get("VDR_CLAMD_REAL", "/run/clamav/clamd.ctl")


@pytest.mark.skipif(not (Path(REAL_CLAMD).is_socket() and scan.available(REAL_CLAMD)), reason="no real clamd on this machine")
def test_the_real_clamd_finds_eicar_and_passes_clean_files(tmp_path):
    """The same calls against ClamAV itself (clamav-daemon), when it is installed. The fake stays
    for the other tests; this one checks we read the real daemon's answers the same way."""
    assert scan.version(REAL_CLAMD).startswith("ClamAV ")
    # ClamAV's EICAR signature matches only a file (or a file inside an archive) that starts with it
    bad = tmp_path / "eicar.com"
    bad.write_bytes(EICAR + b"\n")
    r = scan.scan_file(bad, REAL_CLAMD)
    assert r.status == "infected" and "eicar" in r.signature.lower() and r.engine.startswith("ClamAV ")
    with pytest.raises(Blocked, match=r"Virus found \("):
        pipeline.scan_stage(bad, REAL_CLAMD)
    # inside the zip an Office file is, well past the first 1 MB piece we stream
    packed = tmp_path / "packed.docx"
    with zipfile.ZipFile(tracked_docx(tmp_path / "t.docx")) as z, zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as o:
        for item in z.infolist():
            o.writestr(item, z.read(item.filename))
        o.writestr("word/media/image1.bin", os.urandom(3 * 1024 * 1024 // 2), compress_type=zipfile.ZIP_STORED)
        o.writestr("word/media/readme.txt", EICAR)
    assert packed.stat().st_size > 1024 * 1024
    r = scan.scan_file(packed, REAL_CLAMD)
    assert r.status == "infected", r
    for clean in (make_pdf(tmp_path / "ok.pdf", pages=5), tracked_docx(tmp_path / "ok.docx"), hidden_xlsx(tmp_path / "ok.xlsx")):
        r = scan.scan_file(clean, REAL_CLAMD)
        assert (r.status, r.signature) == ("clean", None), (clean.name, r)


def hostile_pdf(path: Path) -> Path:
    """Scripts, a launch action, an attached file, XFA, auto-actions, and every kind of hidden detail."""
    make_pdf(path, pages=2, active=True)
    jpeg, _ = _jpeg_with_details()
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        pdf.docinfo["/Author"] = "Jane Smith"
        pdf.docinfo["/Producer"] = "Acme PDF 9"
        pdf.docinfo["/Title"] = "Project Cedar draft"
        with pdf.open_metadata(set_pikepdf_as_editor=False) as meta:
            meta["dc:creator"] = ["Jane Smith"]
        pdf.Root.AcroForm = pikepdf.Dictionary(Fields=pikepdf.Array(), XFA=pdf.make_stream(b"<xdp:xdp/>"))
        page = pdf.pages[0]
        page.obj.PieceInfo = pikepdf.Dictionary(Illustrator=pikepdf.Dictionary(Private=pikepdf.String("layers")))
        img = pikepdf.Stream(pdf, jpeg)
        img.Type, img.Subtype, img.Width, img.Height = pikepdf.Name.XObject, pikepdf.Name.Image, 64, 48
        img.ColorSpace, img.BitsPerComponent, img.Filter = pikepdf.Name.DeviceRGB, 8, pikepdf.Name.DCTDecode
        page.obj.Resources.XObject = pikepdf.Dictionary(Im0=img)
        page.obj.Contents = pikepdf.Array([page.obj.Contents, pdf.make_stream(b"q 128 0 0 96 400 600 cm /Im0 Do Q")])
        pdf.save(path)
    return path


def test_pdf_active_content_and_hidden_details_go_and_the_pages_do_not_change(tmp_path):
    src = hostile_pdf(tmp_path / "cim.pdf")
    out = tmp_path / "out"
    out.mkdir()
    res = check_local(src, "CIM.pdf", out)                          # what the sandbox runs
    assert res["kind"] == "pdf" and res["pages"] == 2 and res["pdf"] == "clean.pdf"
    for what in ("scripts", "attached files", "auto-run action", "launch or external action", "form scripts"):
        assert any(what.lower() in r.lower() for r in res["removed"]), (what, res["removed"])
    assert any(s.startswith("Document properties (author") for s in res["scrubbed"])
    assert "XMP metadata" in res["scrubbed"]
    assert "Private data saved by the program that made it" in res["scrubbed"]
    assert "Camera and editing details in 1 picture" in res["scrubbed"]
    clean = out / "clean.pdf"
    raw = clean.read_bytes()
    for gone in (b"Jane Smith", b"Acme PDF", b"Project Cedar", b"/JavaScript", b"/Launch", b"/EmbeddedFile", b"/XFA",
                 b"/PieceInfo", b"Canon", b"12 Elm St"):
        assert gone not in raw, gone
    with pikepdf.open(clean) as pdf:
        assert "/Info" not in pdf.trailer and "/Metadata" not in pdf.Root and not pdf.attachments
        assert "/OpenAction" not in pdf.Root
    # every page draws exactly as before, pixel for pixel
    before, after = list(render_pdf(src, 900)), list(render_pdf(clean, 900))
    assert len(before) == len(after) == 2
    for a, b in zip(before, after):
        assert a.shape == b.shape and np.array_equal(a, b)


def test_jpeg_details_go_and_the_picture_stays(tmp_path):
    jpeg, _ = _jpeg_with_details()
    stripped = scrub.strip_jpeg_details(jpeg)
    assert stripped is not None and b"Canon" not in stripped and b"Elm St" not in stripped and b"Exif" not in stripped
    assert np.array_equal(np.asarray(Image.open(io.BytesIO(jpeg))), np.asarray(Image.open(io.BytesIO(stripped))))
    assert scrub.strip_jpeg_details(stripped) is None               # nothing more to take


def test_a_pdf_with_nothing_hidden_reports_nothing(tmp_path):
    src = make_pdf(tmp_path / "plain.pdf")
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        if "/Info" in pdf.trailer:
            del pdf.trailer["/Info"]
        pdf.save(src)
    out = tmp_path / "o"
    out.mkdir()
    res = check_local(src, "plain.pdf", out)
    assert res["removed"] == [] and res["scrubbed"] == []


# ------------------------------------------------------------------------------------ Office
CT_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
W_NS = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')


def tracked_docx(path: Path) -> Path:
    """A Word file as people send them: an author, a company, a comment, and two tracked changes."""
    parts = {
        "[Content_Types].xml": CT_HEAD + (
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '<Override PartName="/word/comments.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"/>'
            '<Override PartName="/word/settings.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml"/>'
            '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
            '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>'
            '</Types>'),
        "_rels/.rels": CT_HEAD + (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
            '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>'
            '</Relationships>'),
        "word/_rels/document.xml.rels": CT_HEAD + (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments" Target="comments.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/settings" Target="settings.xml"/>'
            '</Relationships>'),
        "word/document.xml": CT_HEAD + (
            f'<w:document {W_NS}><w:body>'
            '<w:p><w:r><w:t>Alder Mechanical revenue grew </w:t></w:r>'
            '<w:commentRangeStart w:id="0"/>'
            '<w:ins w:id="1" w:author="Jane Smith" w:date="2026-11-01T10:00:00Z"><w:r><w:t>15%</w:t></w:r></w:ins>'
            '<w:del w:id="2" w:author="Bob Jones" w:date="2026-11-02T10:00:00Z"><w:r><w:delText>12%</w:delText></w:r></w:del>'
            '<w:commentRangeEnd w:id="0"/><w:r><w:commentReference w:id="0"/></w:r>'
            '<w:r><w:t xml:space="preserve"> in FY2024.</w:t></w:r></w:p>'
            '<w:sectPr/></w:body></w:document>'),
        "word/comments.xml": CT_HEAD + (
            f'<w:comments {W_NS}><w:comment w:id="0" w:author="Jane Smith" w:initials="JS" w:date="2026-11-01T10:00:00Z">'
            '<w:p><w:r><w:t>Check this against the QoE before it goes out</w:t></w:r></w:p></w:comment></w:comments>'),
        "word/settings.xml": CT_HEAD + f'<w:settings {W_NS}><w:trackRevisions/></w:settings>',
        "docProps/core.xml": CT_HEAD + (
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            '<dc:creator>Jane Smith</dc:creator><cp:lastModifiedBy>Bob Jones</cp:lastModifiedBy>'
            '<dc:title>Project Cedar memo</dc:title>'
            '<dcterms:created xsi:type="dcterms:W3CDTF">2026-11-01T09:00:00Z</dcterms:created></cp:coreProperties>'),
        "docProps/app.xml": CT_HEAD + (
            '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
            '<Application>Microsoft Office Word</Application><Company>Acme Advisors LLP</Company></Properties>'),
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in parts.items():
            z.writestr(name, text)
    return path


def test_docx_author_comments_and_change_names_go_and_the_words_stay(tmp_path):
    src = tracked_docx(tmp_path / "memo.docx")
    out = tmp_path / "out"
    out.mkdir()
    res = check_local(src, "memo.docx", out)                        # what the sandbox runs
    assert res["kind"] == "docx" and res["outside"] == "outside.docx"
    assert {"Author", "Last edited by", "Comments (1)", "Names and times on 2 tracked changes",
            "Program properties (company)"} <= set(res["scrubbed"])
    assert any(s.startswith("Document properties (title") for s in res["scrubbed"])
    assert any(f.startswith("2 tracked changes are still in the file") for f in res["flags"])
    outside = out / "outside.docx"
    with zipfile.ZipFile(outside) as z:
        names = z.namelist()
        assert "word/comments.xml" not in names
        blob = b"".join(z.read(n) for n in names)
        for gone in (b"Jane Smith", b"Bob Jones", b"Acme Advisors", b"Project Cedar", b"QoE", b"2026-11-0"):
            assert gone not in blob, gone
        doc = z.read("word/document.xml")
        assert b"15%" in doc and b"12%" in doc and b"<w:ins " in doc and b"<w:del " in doc   # the changes themselves stay
        assert b"commentReference" not in doc and b"comments.xml" not in z.read("word/_rels/document.xml.rels")
        assert b"comments+xml" not in z.read("[Content_Types].xml")
        from lxml import etree
        for n in names:
            if n.endswith((".xml", ".rels")):
                etree.fromstring(z.read(n))                          # every part still reads
    with zipfile.ZipFile(src) as z:
        assert b"Jane Smith" in z.read("docProps/core.xml")         # the original is kept as uploaded


@pytest.mark.skipif(not shutil.which("soffice"), reason="LibreOffice is not installed")
def test_the_scrubbed_docx_opens_with_the_same_words(tmp_path):
    src = tracked_docx(tmp_path / "memo.docx")
    out = tmp_path / "out"
    out.mkdir()
    check_local(src, "memo.docx", out)

    def words(p: Path) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["soffice", f"-env:UserInstallation=file://{tmp}/p", "--headless", "--norestore",
                            "--convert-to", "txt:Text", "--outdir", tmp, str(p)],
                           check=True, capture_output=True, timeout=180, env={"PATH": "/usr/bin:/bin", "HOME": tmp})
            return (Path(tmp) / (p.stem + ".txt")).read_text(encoding="utf-8", errors="replace").split()

    assert words(src) == words(out / "outside.docx") and "Alder" in words(src)


def hidden_xlsx(path: Path) -> Path:
    S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    parts = {
        "[Content_Types].xml": CT_HEAD + (
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '</Types>'),
        "_rels/.rels": CT_HEAD + (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            '</Relationships>'),
        "xl/_rels/workbook.xml.rels": CT_HEAD + (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
            '</Relationships>'),
        "xl/workbook.xml": CT_HEAD + (
            f'<workbook {S}><sheets><sheet name="Model" sheetId="1" r:id="rId1"/>'
            '<sheet name="Seller adjustments" sheetId="2" state="hidden" r:id="rId2"/></sheets></workbook>'),
        "xl/worksheets/sheet1.xml": CT_HEAD + (
            f'<worksheet {S}><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Revenue</t></is></c></row>'
            '<row r="2" hidden="1"><c r="A2" t="inlineStr"><is><t>Add-back</t></is></c></row></sheetData></worksheet>'),
        "xl/worksheets/sheet2.xml": CT_HEAD + f'<worksheet {S}><sheetData/></worksheet>',
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in parts.items():
            z.writestr(name, text)
    return path


def test_hidden_sheets_and_rows_are_flagged_never_removed(tmp_path):
    src = hidden_xlsx(tmp_path / "model.xlsx")
    scrubbed, flags = scrub.scrub_office(src, tmp_path / "outside.xlsx", "xlsx")
    assert any(f.startswith("1 hidden sheet (Seller adjustments) is still in the file") for f in flags)
    assert any(f.startswith("1 hidden row is still in the file") for f in flags)
    with zipfile.ZipFile(tmp_path / "outside.xlsx") as z:
        assert b"Seller adjustments" in z.read("xl/workbook.xml") and b"Add-back" in z.read("xl/worksheets/sheet1.xml")


def test_older_formats_are_flagged_not_rewritten(tmp_path):
    scrubbed, flags = scrub.scrub_office(tmp_path / "x.doc", tmp_path / "out.doc", "doc")
    assert scrubbed == [] and "older format" in flags[0] and not (tmp_path / "out.doc").exists()


def test_macros_never_run():
    """Office files are only ever opened by LibreOffice with macros off, and only to make pages."""
    from dataroom import convert
    items = convert._PROFILE_ITEMS
    assert '"MacroSecurityLevel" oor:op="fuse"><value>3</value>' in items
    assert '"DisableMacrosExecution" oor:op="fuse"><value>true</value>' in items
