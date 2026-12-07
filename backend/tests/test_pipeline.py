from pathlib import Path

import numpy as np
import pikepdf
import pytest

from dataroom import mark
from dataroom.pipeline import Blocked, clean_pdf, identify, process, render_pdf


def make_pdf(path: Path, pages=3, active=False, **save):
    pdf = pikepdf.Pdf.new()
    font = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica))
    for i in range(pages):
        lines = "".join(f"1 0 0 1 72 {700 - 28 * k} Tm (Page {i + 1}: line {k + 1} of the test document) Tj " for k in range(12))
        pdf.pages.append(pikepdf.Page(pikepdf.Dictionary(
            Type=pikepdf.Name.Page, MediaBox=[0, 0, 612, 792],
            Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font)),
            Contents=pdf.make_stream(f"BT /F1 16 Tf {lines}ET".encode()))))
    if active:
        js = pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS="app.alert('x')")
        pdf.Root.OpenAction = js
        pdf.Root.Names = pikepdf.Dictionary(JavaScript=pikepdf.Dictionary(Names=pikepdf.Array(["a", js])))
        pdf.attachments["payload.exe"] = b"MZ not really"
        pdf.pages[0].obj.Annots = pikepdf.Array([pikepdf.Dictionary(
            Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Link, Rect=[0, 0, 612, 792],
            A=pikepdf.Dictionary(S=pikepdf.Name.Launch, F="cmd.exe"))])
        pdf.pages[1].obj.AA = pikepdf.Dictionary(O=js)
    pdf.save(path, **save)
    return path


def test_identify_goes_by_content_not_name(tmp_path):
    good = make_pdf(tmp_path / "a.pdf")
    assert identify(good, "Report.PDF") == "pdf"
    fake = tmp_path / "fake.pdf"
    fake.write_bytes(b"MZ\x90\x00 this is a program renamed to .pdf")
    with pytest.raises(Blocked, match="not a real PDF"):
        identify(fake, "invoice.pdf")
    with pytest.raises(Blocked, match="not a real XLSX"):
        identify(good, "model.xlsx")
    with pytest.raises(Blocked, match="not accepted"):
        identify(fake, "setup.exe")
    with pytest.raises(Blocked, match="not accepted"):
        identify(good, "noextension")


def test_clean_pdf_leaves_a_normal_file_alone(tmp_path):
    rep = clean_pdf(make_pdf(tmp_path / "a.pdf"), tmp_path / "out.pdf")
    assert (rep.pages, rep.repaired, rep.removed) == (3, False, [])
    assert len(rep.sha256) == 64 and len(pikepdf.open(tmp_path / "out.pdf").pages) == 3


def test_everything_active_is_removed(tmp_path):
    rep = clean_pdf(make_pdf(tmp_path / "a.pdf", active=True), tmp_path / "out.pdf")
    assert {"scripts", "attached files", "auto-run action", "launch or external action"} <= set(rep.removed)
    raw = (tmp_path / "out.pdf").read_bytes()
    with pikepdf.open(tmp_path / "out.pdf") as pdf:
        assert "/OpenAction" not in pdf.Root and len(pdf.attachments) == 0
        assert all("/AA" not in p.obj for p in pdf.pages)
        assert all("/A" not in a for p in pdf.pages for a in p.obj.get("/Annots", []))
        everything = b"".join(bytes(str(o), "latin1", "replace") for o in pdf.objects)
    for needle in (b"JavaScript", b"app.alert", b"cmd.exe", b"payload.exe", b"Launch"):
        assert needle not in raw and needle not in everything, needle


def test_password_protected_is_blocked_with_a_clear_reason(tmp_path):
    for enc in (pikepdf.Encryption(user="u", owner="o"), pikepdf.Encryption(user="", owner="o")):
        p = make_pdf(tmp_path / "locked.pdf", encryption=enc)
        with pytest.raises(Blocked, match="Password protected"):
            clean_pdf(p, tmp_path / "out.pdf")


def test_damaged_file_is_repaired_or_blocked_never_passed_through(tmp_path):
    data = make_pdf(tmp_path / "a.pdf", object_stream_mode=pikepdf.ObjectStreamMode.disable).read_bytes()
    cut = tmp_path / "cut.pdf"
    cut.write_bytes(data[: data.rindex(b"xref")])                 # index and trailer gone, pages intact
    rep = clean_pdf(cut, tmp_path / "out.pdf")
    assert rep.repaired and rep.pages == 3
    assert len(pikepdf.open(tmp_path / "out.pdf").pages) == 3
    junk = tmp_path / "junk.pdf"
    junk.write_bytes(b"%PDF-1.7\n" + bytes(range(256)) * 40)
    with pytest.raises(Blocked):
        clean_pdf(junk, tmp_path / "out2.pdf")


def test_render_gives_pages_at_the_asked_width(tmp_path):
    pages = list(render_pdf(make_pdf(tmp_path / "a.pdf"), width=1224))
    assert len(pages) == 3
    for p in pages:
        assert p.dtype == np.uint8 and p.shape[2] == 3 and abs(p.shape[1] - 1224) <= 1 and abs(p.shape[0] - 1584) <= 1
        assert p.min() < 80 and p.max() == 255                    # dark text on white paper
    assert not np.array_equal(pages[0], pages[1])


def test_upload_to_traced_leak_end_to_end(tmp_path):
    """A PDF goes through the checks, is rendered, served to one viewer, cropped, and traced back."""
    key, code = b"s" * 32, mark.new_code()
    rep, clean = process(make_pdf(tmp_path / "cim.pdf", active=True), "cim.pdf", tmp_path)
    assert rep.removed
    pages = list(render_pdf(clean, width=1224))
    served = mark.mark_page(pages[1], code, key, f"jane@lender.example · {code}")
    r = mark.trace(served[150:420, 130:620], pages, key)
    assert r.ok and r.code == code and r.page == 2
