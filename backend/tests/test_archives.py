"""Archives are never accepted (Ram, 13 Nov 2026: "we will not allow any .zip files").

Refused by name, and by content so a renamed archive is caught too. Word, Excel, PowerPoint and
OpenDocument files are ZIP containers inside and are still accepted.
"""
import bz2
import gzip
import io
import lzma
import tarfile
import zipfile

import pytest

from dataroom.pipeline import ARCHIVE_REFUSED, Blocked, archive_of, check_zip, identify


def zipped(**parts) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for k, v in parts.items():
            z.writestr(k, v)
    return buf.getvalue()


def tarred(gz: bool = False) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz" if gz else "w") as t:
        info = tarfile.TarInfo("a.txt")
        info.size = 5
        t.addfile(info, io.BytesIO(b"hello"))
    return buf.getvalue()


ARCHIVES = {
    "zip": zipped(**{"a.txt": "hello"}),
    "tar": tarred(),
    "gzip": tarred(gz=True),
    "bzip2": bz2.compress(b"hello" * 100),
    "xz": lzma.compress(b"hello" * 100),
    "7z": b"7z\xbc\xaf\x27\x1c\x00\x04" + b"\x00" * 600,
    "rar": b"Rar!\x1a\x07\x01\x00" + b"\x00" * 600,
    "cab": b"MSCF\x00\x00\x00\x00" + b"\x00" * 600,
}


def test_every_archive_name_is_refused_with_the_plain_reason(tmp_path):
    p = tmp_path / "x"
    p.write_bytes(b"%PDF-1.7\n")
    for name in ("all.zip", "ALL.ZIP", "backup.tar.gz", "backup.tgz", "x.7z", "x.rar", "x.tar", "x.gz", "x.bz2", "x.xz", "x.zst", "x.cab"):
        with pytest.raises(Blocked) as e:
            identify(p, name)
        assert str(e.value) == ARCHIVE_REFUSED, name
    assert ARCHIVE_REFUSED == "ZIP and other archive files can't be uploaded. Upload the files inside it instead."


def test_archive_formats_are_known_by_their_first_bytes():
    for kind, data in ARCHIVES.items():
        assert archive_of(data[:1024]) == kind, kind
    for plain in (b"%PDF-1.7\n", b"Name,Amount\n" + b"gustar ustar, " * 40, b"\x89PNG\r\n\x1a\n", b"BZh is just text", b"LZIP text"):
        assert archive_of(plain[:1024]) is None, plain[:12]


@pytest.mark.parametrize("kind", sorted(ARCHIVES))
@pytest.mark.parametrize("name", ["Report.pdf", "Figures.csv", "Notes.txt", "Photo.png", "Deck.pptx", "Memo.odt"])
def test_a_renamed_archive_is_refused_as_an_archive(tmp_path, kind, name):
    p = tmp_path / name
    p.write_bytes(ARCHIVES[kind])
    with pytest.raises(Blocked) as e:
        kind_found = identify(p, name)
        check_zip(p, kind_found)                    # an Office name: the ZIP is opened in the check, and it is not Office
    assert str(e.value) == ARCHIVE_REFUSED


def test_office_files_are_zip_inside_and_still_accepted(tmp_path):
    docx = tmp_path / "Memo.docx"
    docx.write_bytes(zipped(**{"[Content_Types].xml": "<Types/>", "word/document.xml": "<w/>"}))
    assert identify(docx, "Memo.docx") == "docx" and check_zip(docx, "docx") == []
    odt = tmp_path / "Memo.odt"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.text")
        z.writestr("content.xml", "<x/>")
    odt.write_bytes(buf.getvalue())
    assert identify(odt, "Memo.odt") == "odt" and check_zip(odt, "odt") == []
    # a Word file named as a workbook is still a mismatch, not an archive
    with pytest.raises(Blocked, match="not a real XLSX"):
        check_zip(docx, "xlsx")


def test_compressed_text_is_not_text(tmp_path):
    p = tmp_path / "Ledger.csv"
    p.write_bytes(gzip.compress(b"a,b\n1,2\n"))
    with pytest.raises(Blocked, match="archive files can't be uploaded"):
        identify(p, "Ledger.csv")
