"""The upload scanner (docs/SCANNER.md): every file of the hostile corpus (tests/hostile.py) ends held or
neutralised, and the clean files pass with nothing held. Run through the real document service and its
sandboxed child (the `services` fixture), as uploads are; no database."""
import io
import time
import zipfile
from pathlib import Path

import pikepdf
import pytest

from dataroom import convert, pipeline, rescan, scan, scanpolicy, yarascan
from dataroom.pipeline import Blocked
from fake_clamd import EICAR, FakeClamd, sig_line
from test_pipeline import make_pdf

import hostile as H

pytest.importorskip("yara", reason="the second engine needs yara-python (backend/requirements-scan.txt)")
pytest.importorskip("oletools", reason="the macro engine needs oletools (backend/requirements-scan.txt)")


def check(src: Path, name: str, tmp: Path, mime: str | None = None, **pol):
    """The check stage as the worker runs it: the document service's sandboxed child."""
    out = tmp / f"o-{name}-{time.monotonic_ns()}"
    out.mkdir()
    policy = scanpolicy.Policy.from_env()
    for k, v in pol.items():
        setattr(policy, k, v)
    return pipeline.check_stage(src, name, out, policy=policy, mime=mime)


def held(src: Path, name: str, tmp: Path, **kw) -> Blocked:
    with pytest.raises(Blocked) as e:
        check(src, name, tmp, **kw)
    return e.value


# ------------------------------------------------------------------ the corpus: held
HELD = [
    # label, builder(tmp) -> path, name, hold code
    ("docm, VBA dropper", lambda t: H.docm(t / "a.docm"), "Board memo.docm", "macro"),
    ("xlsm, VBA dropper", lambda t: H.xlsm(t / "b.xlsm"), "Model.xlsm", "macro"),
    ("XLM macro sheet, EXEC", lambda t: H.xlm_sheet(t / "c.xlsm"), "Old model.xlsm", "macro"),
    ("DDE docx with a command", lambda t: H.dde_docx(t / "d.docx"), "Letter.docx", "macro"),
    ("remote template docx", lambda t: H.remote_template_docx(t / "e.docx"), "Engagement.docx", "link"),
    ("program inside a docx", lambda t: H.exe_in_docx(t / "f.docx"), "Appendix.docx", "exe"),
    ("PDF with an EXE attached", lambda t: H.pdf_with_exe(t / "g.pdf"), "CIM.pdf", "exe"),
    ("PDF JavaScript heap spray", lambda t: H.pdf_heap_spray(t / "h.pdf"), "Teaser.pdf", "yara"),
    ("PDF/ZIP polyglot", lambda t: H.pdf_zip_polyglot(t / "i.pdf"), "Financials.pdf", "polyglot"),
    ("JPG/HTML polyglot", lambda t: H.jpg_html_polyglot(t / "j.jpg"), "Site photo.jpg", "polyglot"),
    ("program renamed .pdf", lambda t: H.renamed_exe(t / "k.pdf"), "invoice.pdf", "type"),
    ("SVG with a script", lambda t: _write(t / "l.svg", H.SVG_SCRIPT), "logo.svg", "type"),
    ("SVG renamed .png", lambda t: _write(t / "m.png", H.SVG_SCRIPT), "logo.png", "type"),
    ("PNG pixel bomb", lambda t: H.pixel_bomb_png(t / "n.png"), "Plan.png", "limits"),
    ("PDF pixel bomb", lambda t: H.pdf_pixel_bomb(t / "o.pdf"), "Survey.pdf", "limits"),
    ("PDF nested 400 deep", lambda t: H.pdf_deep_nesting(t / "p.pdf"), "Deep.pdf", "limits"),
    ("PDF with 5,001 pages", lambda t: H.pdf_many_pages(t / "q.pdf"), "Long.pdf", "limits"),
    ("encrypted PDF", lambda t: H.encrypted_pdf(t / "r.pdf"), "Locked.pdf", "encrypted"),
    ("encrypted docx", lambda t: H.encrypted_docx(t / "s.docx", t), "Locked.docx", "encrypted"),
    ("PHP web shell as .txt", lambda t: H.webshell_txt(t / "u.txt"), "notes.txt", "yara"),
]


def _write(p: Path, data: bytes) -> Path:
    p.write_bytes(data)
    return p


@pytest.mark.parametrize("label,build,name,code", HELD, ids=[h[0] for h in HELD])
def test_hostile_files_are_held(tmp_path, label, build, name, code):
    b = held(build(tmp_path), name, tmp_path)
    info = b.info()
    assert info["code"] == code, (label, str(b))
    assert info["engine"] == scanpolicy.HOLDS[code][0]
    # a threat is never explained to the sender; what they can fix is
    assert info["tell"] is (code in ("polyglot", "type", "limits", "damaged"))


@pytest.mark.parametrize("ext", ["pdf", "docx", "xlsx", "pptx", "odt", "rtf", "txt", "csv", "md", "tsv",
                                 "png", "jpg", "gif", "bmp", "tiff", "webp"])
def test_eicar_in_every_allowed_type_is_held_by_both_engines(tmp_path, services, ext):
    src = H.eicar_files(tmp_path)[ext]
    # the second engine alone, on what is inside (ClamAV reads the raw bytes; see below)
    b = held(src, src.name, tmp_path)
    assert (b.code, b.rule) == ("yara", "EICAR_Test_File")
    # and the whole pipeline: whichever engine sees it first, it is held, never converted
    with pytest.raises(Blocked):
        pipeline.process(src, src.name, tmp_path / f"w-{ext}", clamd=str(services["clamd"].path))


# ------------------------------------------------------------------ the corpus: neutralised for outsiders
def _members(p: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(p) as z:
        return {n: z.read(n) for n in z.namelist()}


def test_benign_macros_pass_and_are_gone_from_the_outside_copy(tmp_path):
    rep, _ = check(H.docm(tmp_path / "a.docm", H.BENIGN_VBA), "Totals.docm", tmp_path)
    assert any("Macros (VBA)" in s for s in rep.scrubbed)
    out = _members(rep.outside)
    assert not any("vbaProject" in n for n in out) and b"vbaProject" not in out["[Content_Types].xml"]
    assert {r["key"]: r["outcome"] for r in rep.engines}["macros"] == "removed"


def test_xlm_sheet_without_a_command_is_removed_for_outsiders(tmp_path):
    rep, _ = check(H.xlm_plain(tmp_path / "a.xlsm"), "Plain.xlsm", tmp_path)
    out = _members(rep.outside)
    assert not any("macrosheets" in n for n in out)
    assert b"Auto_Open" not in out["xl/workbook.xml"] and b"macrosheet" not in out["xl/workbook.xml"].lower()


def test_dde_field_without_a_command_is_emptied(tmp_path):
    rep, _ = check(H.dde_docx(tmp_path / "a.docx", command=False), "Letter.docx", tmp_path)
    doc = _members(rep.outside)["word/document.xml"]
    assert b"DDEAUTO" not in doc.upper() and b" DDE " not in doc.upper()


def test_linked_ole_and_activex_are_removed(tmp_path):
    rep, _ = check(H.linked_ole_docx(tmp_path / "a.docx"), "Exhibit.docx", tmp_path)
    out = _members(rep.outside)
    assert not any(n.startswith(("word/embeddings/", "word/activeX/")) for n in out)
    assert b'TargetMode="External"' not in out["word/_rels/document.xml.rels"]


def test_svg_inside_office_is_sanitised_and_pages_are_pictures(tmp_path):
    rep, _ = check(H.svg_docx(tmp_path / "a.docx"), "Logo.docx", tmp_path)
    svg = next(v for n, v in _members(rep.outside).items() if n.endswith(".svg"))
    low = svg.lower()
    assert b"<script" not in low and b"onload" not in low and b"javascript:" not in low and b"foreignobject" not in low


def test_pdf_actions_anywhere_are_removed(tmp_path):
    for src in (H.pdf_active_only(tmp_path / "a.pdf"), make_pdf(tmp_path / "b.pdf", active=True)):
        out = tmp_path / f"o-{src.stem}"
        out.mkdir()
        rep, res = pipeline.check_stage(src, src.name, out)
        assert rep.removed
        with pikepdf.open(out / "clean.pdf") as pdf:
            raw = b"".join(obj.read_raw_bytes() if isinstance(obj, pikepdf.Stream) else str(obj).encode(errors="ignore")
                           for obj in pdf.objects if isinstance(obj, (pikepdf.Dictionary, pikepdf.Stream)))
            for word in (b"/JavaScript", b"/Launch", b"/OpenAction", b"/EmbeddedFile", b"/SubmitForm", b"/ImportData", b"/GoToR"):
                assert word not in raw, word


# ------------------------------------------------------------------ no false holds
def test_clean_files_pass_with_nothing_held(tmp_path):
    from samples import image_samples, office_samples
    files = {**office_samples(tmp_path / "office"), **image_samples(tmp_path / "images")}
    files["pdf"] = make_pdf(tmp_path / "plain.pdf", pages=40)
    files["plain docx"] = H.plain_docx(tmp_path / "plain.docx")
    for k, src in files.items():
        rep, _ = check(src, src.name, tmp_path)
        rows = {r["key"]: r["outcome"] for r in rep.engines}
        assert "held" not in rows.values(), (k, rows)
        assert rows.get("yara") in ("passed", "incomplete"), (k, rows)


def test_a_waived_hold_lets_only_that_finding_through(tmp_path):
    src = H.docm(tmp_path / "a.docm")
    b = held(src, "Board memo.docm", tmp_path)
    key = f"yara:{b.rule}" if b.code == "yara" else b.code
    rep, _ = check(src, "Board memo.docm", tmp_path, waive=[key])
    assert any("Macros (VBA)" in s for s in rep.scrubbed)       # still removed for outsiders
    # a different finding is still held
    assert held(H.exe_in_docx(tmp_path / "b.docx"), "b.docx", tmp_path, waive=[key]).code == "exe"


# ------------------------------------------------------------------ type policy
def test_declared_type_must_agree_with_the_content(tmp_path):
    pdf = make_pdf(tmp_path / "a.pdf")
    check(pdf, "a.pdf", tmp_path, mime="application/pdf")
    check(pdf, "a.pdf", tmp_path, mime="application/octet-stream")          # browsers that do not know say this
    b = held(pdf, "a.pdf", tmp_path, mime="image/png")
    assert b.code == "type" and "sent as image/png" in str(b)


def test_limits_are_settings(tmp_path):
    pdf = make_pdf(tmp_path / "a.pdf", pages=12)
    assert held(pdf, "a.pdf", tmp_path, max_pages=10).code == "limits"
    check(pdf, "a.pdf", tmp_path, max_pages=20)


# ------------------------------------------------------------------ signature freshness
def test_old_signatures_mean_not_scanned_and_a_find_still_holds(tmp_path):
    d = FakeClamd(tmp_path / "c.ctl").start()
    try:
        ok = tmp_path / "ok.txt"
        ok.write_text("fine")
        d.sig_date = time.time() - 72 * 3600
        r = scan.scan_file(ok, str(d.path), max_age_hours=48)
        assert r.status == "not_scanned" and "72 hours old" in r.detail and r.sig_age_hours == 72
        assert scan.scan_file(ok, str(d.path), max_age_hours=96).status == "clean"
        bad = tmp_path / "bad.txt"
        bad.write_bytes(EICAR)
        assert scan.scan_file(bad, str(d.path), max_age_hours=48).status == "infected"
    finally:
        d.stop()
    assert scan.signatures(sig_line(time.time() - 5 * 3600))[1] == 5


# ------------------------------------------------------------------ rescans read what is inside, like at upload
def test_rescan_reads_inside_stored_originals(tmp_path):
    got = convert.submit_yara(H.eicar_files(tmp_path)["docx"], tmp_path)
    assert [h["rule"] for h in got["hits"]] == ["EICAR_Test_File"] and got["rules"] == yarascan.rules_version()
    clean = convert.submit_yara(H.plain_docx(tmp_path / "p.docx"), tmp_path)
    assert clean["hits"] == []
    remote = rescan.yara_local(H.remote_template_docx(tmp_path / "r.docx"))
    assert remote["hits"][0]["code"] == "link"


def test_report_has_a_row_per_engine_with_versions_and_times(tmp_path, services):
    rep, _ = pipeline.process(H.docm(tmp_path / "a.docm", H.BENIGN_VBA), "Totals.docm", tmp_path / "w",
                              clamd=str(services["clamd"].path))
    rows = {r["key"]: r for r in rep.engines}
    assert list(rows)[0] == "clamav" and {"clamav", "type", "yara", "macros", "active"} <= set(rows)
    assert rows["clamav"]["version"].startswith("ClamAV ") and rows["yara"]["version"].startswith("YARA 4.5.4, rules ")
    assert rows["macros"]["version"].startswith("oletools 0.60")
    assert all(isinstance(r["ms"], int) and r["verdict"] for r in rep.engines)
