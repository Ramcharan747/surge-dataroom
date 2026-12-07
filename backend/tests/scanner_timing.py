"""Added time per file from the scanner upgrade (docs/SCANNER.md, "Measured").

    python tests/scanner_timing.py make DIR          build the three files (needs soffice for the pptx)
    python tests/scanner_timing.py run DIR [N]       time the check step N times (default 7) with the
                                                     dataroom package found first on sys.path

Run `run` once from this tree and once from a checkout of main, and subtract. The check step is what changed:
check_local (type policy, YARA, olevba, active content, limits, the outside copy) and clean_local for the PDF
the document service makes from an Office file. ClamAV and LibreOffice's conversion did not change.
Not collected by pytest (no test_ prefix).
"""
from __future__ import annotations

import inspect
import io
import json
import random
import statistics
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

CT = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'


def make(d: Path) -> None:
    import pikepdf
    from PIL import Image
    d.mkdir(parents=True, exist_ok=True)
    rnd = random.Random(23)
    # 40-page PDF: text on every page and a 1200 x 900 photo-like JPEG on each
    pdf = pikepdf.Pdf.new()
    font = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica))
    for i in range(40):
        im = Image.effect_noise((1200, 900), 40 + i).convert("RGB")
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=80)
        img = pikepdf.Stream(pdf, buf.getvalue(), Type=pikepdf.Name.XObject, Subtype=pikepdf.Name.Image, Width=1200, Height=900,
                             ColorSpace=pikepdf.Name.DeviceRGB, BitsPerComponent=8, Filter=pikepdf.Name.DCTDecode)
        lines = "".join(f"1 0 0 1 72 {760 - 14 * k} Tm (Page {i + 1}, line {k + 1}: revenue, margin and working capital) Tj " for k in range(20))
        pdf.pages.append(pikepdf.Page(pikepdf.Dictionary(
            Type=pikepdf.Name.Page, MediaBox=[0, 0, 612, 792],
            Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font), XObject=pikepdf.Dictionary(Im1=img)),
            Contents=pdf.make_stream(f"BT /F1 10 Tf {lines}ET q 468 0 0 351 72 72 cm /Im1 Do Q".encode()))))
    pdf.save(d / "cim-40-pages.pdf")
    # 5 MB xlsx: one sheet of numbers and labels, written as SpreadsheetML directly
    rows, n = [], 0
    while True:
        cells = "".join(f'<c r="{chr(65 + c)}{n + 1}"><v>{rnd.uniform(-1e6, 1e6):.4f}</v></c>' for c in range(20))
        rows.append(f'<row r="{n + 1}"><c r="U{n + 1}" t="inlineStr"><is><t>Account {n} {rnd.randint(1000, 9999)}</t></is></c>{cells}</row>')
        n += 1
        if n % 5000 == 0:
            out = _xlsx(d / "model-5mb.xlsx", rows)
            if out.stat().st_size >= 5 * 1024 * 1024:
                break
    # 20-slide pptx from a flat OpenDocument presentation, through LibreOffice (as Surge's files come from PowerPoint)
    pic = io.BytesIO()
    Image.effect_noise((800, 450), 60).convert("RGB").save(pic, "PNG")
    import base64
    b64 = base64.b64encode(pic.getvalue()).decode()
    ns = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" '
          'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0" '
          'xmlns:xlink="http://www.w3.org/1999/xlink"')
    pages = "".join(
        f'<draw:page draw:name="S{i}"><draw:frame svg:x="2cm" svg:y="1cm" svg:width="22cm" svg:height="3cm"><draw:text-box>'
        f'<text:p>Slide {i + 1}: management presentation</text:p><text:p>Growth, margins and the plan for year {i + 1}</text:p></draw:text-box></draw:frame>'
        f'<draw:frame svg:x="4cm" svg:y="5cm" svg:width="16cm" svg:height="9cm"><draw:image><office:binary-data>{b64}</office:binary-data></draw:image></draw:frame>'
        f'</draw:page>' for i in range(20))
    src = d / "deck.fodp"
    src.write_text(f'<?xml version="1.0" encoding="UTF-8"?><office:document {ns} office:mimetype="application/vnd.oasis.opendocument.presentation">'
                   f'<office:body><office:presentation>{pages}</office:presentation></office:body></office:document>', encoding="utf-8")
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["soffice", f"-env:UserInstallation=file://{tmp}/p", "--headless", "--norestore", "--convert-to",
                        "pptx:Impress MS PowerPoint 2007 XML", "--outdir", str(d), str(src)], check=True, capture_output=True, timeout=300,
                       env={"PATH": "/usr/bin:/bin", "HOME": tmp})
    (d / "deck.pptx").rename(d / "deck-20-slides.pptx")
    src.unlink()
    for p in sorted(d.iterdir()):
        print(f"{p.name}: {p.stat().st_size:,} bytes")


def _xlsx(path: Path, rows: list[str]) -> Path:
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    parts = {
        "[Content_Types].xml": CT + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>',
        "_rels/.rels": CT + f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": CT + f'<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="{rel}"><sheets><sheet name="Model" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": CT + f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="{rel}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/worksheets/sheet1.xml": CT + '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>' + "".join(rows) + "</sheetData></worksheet>",
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for k, v in parts.items():
            z.writestr(k, v)
    return path


def run(d: Path, n: int) -> None:
    sys.path.insert(0, str(Path.cwd()))          # the tree to time: run from its backend folder
    from dataroom import pipeline
    has_policy = "policy" in inspect.signature(pipeline.check_local).parameters
    out = {}
    for name in ("cim-40-pages.pdf", "model-5mb.xlsx", "deck-20-slides.pptx"):
        src = d / name
        times = []
        for _ in range(n):
            with tempfile.TemporaryDirectory() as tmp:
                t = time.perf_counter()
                pipeline.check_local(src, name, Path(tmp))
                times.append((time.perf_counter() - t) * 1000)
        out[name] = {"median_ms": round(statistics.median(times[1:] or times)), "first_ms": round(times[0]),
                     "runs": n, "new_code": has_policy}
    print(json.dumps(out))


if __name__ == "__main__":
    if sys.argv[1] == "make":
        make(Path(sys.argv[2]))
    else:
        run(Path(sys.argv[2]), int(sys.argv[3]) if len(sys.argv) > 3 else 7)
