"""Sample files for the conversion tests, made the way real ones are: written as OpenDocument
and saved to Word, Excel and PowerPoint formats by LibreOffice itself, plus images from Pillow.

    python tests/samples.py OUTDIR      writes every sample into OUTDIR
"""
from __future__ import annotations

import io
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

NS = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
      'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
      'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
      'xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" '
      'xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0" '
      'xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0" '
      'xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0" '
      'xmlns:presentation="urn:oasis:names:tc:opendocument:xmlns:presentation:1.0" '
      'xmlns:xlink="http://www.w3.org/1999/xlink" office:version="1.3"')

FODT = f"""<?xml version="1.0" encoding="UTF-8"?>
<office:document {NS} office:mimetype="application/vnd.oasis.opendocument.text"><office:body><office:text>
<text:h text:outline-level="1">Project Willow: Information Memorandum</text:h>
<text:p>Willow Mechanical is a commercial HVAC services business in Dallas. Unicode: café, Zürich, 東京.</text:p>
<table:table table:name="Summary"><table:table-column table:number-columns-repeated="3"/>
<table:table-row><table:table-cell><text:p>Year</text:p></table:table-cell><table:table-cell><text:p>Revenue</text:p></table:table-cell><table:table-cell><text:p>EBITDA</text:p></table:table-cell></table:table-row>
<table:table-row><table:table-cell><text:p>FY2024</text:p></table:table-cell><table:table-cell><text:p>21.1</text:p></table:table-cell><table:table-cell><text:p>3.6</text:p></table:table-cell></table:table-row>
</table:table>
<text:p>Second paragraph with the phrase recurring maintenance contracts.</text:p>
</office:text></office:body></office:document>
"""

FODS = f"""<?xml version="1.0" encoding="UTF-8"?>
<office:document {NS} xmlns:of="urn:oasis:names:tc:opendocument:xmlns:of:1.2" office:mimetype="application/vnd.oasis.opendocument.spreadsheet"><office:body><office:spreadsheet>
<table:table table:name="PL">
<table:table-row><table:table-cell office:value-type="string"><text:p>Year</text:p></table:table-cell><table:table-cell office:value-type="string"><text:p>Revenue</text:p></table:table-cell><table:table-cell office:value-type="string"><text:p>Costs</text:p></table:table-cell><table:table-cell office:value-type="string"><text:p>EBITDA</text:p></table:table-cell></table:table-row>
<table:table-row><table:table-cell office:value-type="string"><text:p>FY2023</text:p></table:table-cell><table:table-cell office:value-type="float" office:value="18.4"/><table:table-cell office:value-type="float" office:value="15.5"/><table:table-cell table:formula="of:=[.B2]-[.C2]" office:value-type="float" office:value="2.9"/></table:table-row>
<table:table-row><table:table-cell office:value-type="string"><text:p>FY2024</text:p></table:table-cell><table:table-cell office:value-type="float" office:value="21.1"/><table:table-cell office:value-type="float" office:value="17.5"/><table:table-cell table:formula="of:=[.B3]-[.C3]" office:value-type="float" office:value="3.6"/></table:table-row>
</table:table>
<table:table table:name="Customers">
<table:table-row><table:table-cell office:value-type="string"><text:p>Top customer share</text:p></table:table-cell><table:table-cell office:value-type="percentage" office:value="0.31"/></table:table-row>
</table:table>
</office:spreadsheet></office:body></office:document>
"""

FODP = f"""<?xml version="1.0" encoding="UTF-8"?>
<office:document {NS} office:mimetype="application/vnd.oasis.opendocument.presentation"><office:body><office:presentation>
<draw:page draw:name="One"><draw:frame svg:x="2cm" svg:y="2cm" svg:width="22cm" svg:height="4cm"><draw:text-box><text:p>Project Willow management presentation</text:p></draw:text-box></draw:frame></draw:page>
<draw:page draw:name="Two"><draw:frame svg:x="2cm" svg:y="2cm" svg:width="22cm" svg:height="4cm"><draw:text-box><text:p>Second slide: growth plan</text:p></draw:text-box></draw:frame></draw:page>
</office:presentation></office:body></office:document>
"""

# A document that tries to pull another file on the server into its pages when converted.
LINKED = f"""<?xml version="1.0" encoding="UTF-8"?>
<office:document-content {NS}><office:body><office:text>
<text:p>Before the link.</text:p>
<text:section text:name="leak"><text:section-source xlink:href="file://TARGET" xlink:type="simple" text:filter-name="Text"/><text:p>placeholder</text:p></text:section>
<text:p>After the link.</text:p>
</office:text></office:body></office:document-content>
"""

MANIFEST = """<?xml version="1.0" encoding="UTF-8"?>
<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.3">
<manifest:file-entry manifest:full-path="/" manifest:media-type="application/vnd.oasis.opendocument.text"/>
<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>
</manifest:manifest>
"""

MARKDOWN = """# Data room index

Prepared for **lenders**. See the [CIM](https://example.com/cim) and the table below.

| Folder | Files |
|---|---|
| Financials | 12 |
| Legal | 7 |

- Raw HTML is shown as text: <script>alert(1)</script>
- Images are dropped: ![Willow logo](https://example.com/logo.png)
- A file link stays text: ![x](file:///etc/hostname)
"""


def linked_odt(target: str) -> bytes:
    """An .odt whose only trick is a section linked to a file on the converting machine."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/vnd.oasis.opendocument.text")
        z.writestr("content.xml", LINKED.replace("TARGET", target), compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("META-INF/manifest.xml", MANIFEST, compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()


OFFICE = {"fodt": ("docx", "doc", "odt", "rtf"), "fods": ("xlsx", "xls", "ods"), "fodp": ("pptx", "ppt", "odp")}
FILTERS = {"docx": "docx:MS Word 2007 XML", "doc": "doc:MS Word 97", "odt": "odt", "rtf": "rtf",
           "xlsx": "xlsx:Calc MS Excel 2007 XML", "xls": "xls:MS Excel 97", "ods": "ods",
           "pptx": "pptx:Impress MS PowerPoint 2007 XML", "ppt": "ppt:MS PowerPoint 97", "odp": "odp"}


def office_samples(out: Path) -> dict[str, Path]:
    """Save the flat OpenDocument sources as every Office format with LibreOffice. Needs soffice."""
    out.mkdir(parents=True, exist_ok=True)
    made = {}
    with tempfile.TemporaryDirectory() as tmp:
        prof = Path(tmp) / "profile"
        for src_ext, targets in OFFICE.items():
            src = out / f"willow.{src_ext}"
            src.write_text({"fodt": FODT, "fods": FODS, "fodp": FODP}[src_ext], encoding="utf-8")
            for t in targets:
                subprocess.run(["soffice", f"-env:UserInstallation=file://{prof}", "--headless", "--norestore",
                                "--convert-to", FILTERS[t], "--outdir", str(out), str(src)],
                               check=True, capture_output=True, timeout=180, env={"PATH": "/usr/bin:/bin", "HOME": tmp})
                made[t] = out / f"willow.{t}"
    (out / "index.md").write_text(MARKDOWN, encoding="utf-8")
    (out / "notes.txt").write_text("Call notes, 12 Nov 2026\nRevenue grew 15% in FY2024.\nCafé owner: Zoë.\n", encoding="utf-8")
    (out / "notes-cp1252.txt").write_bytes("Café notes from a Windows PC: 25€ per unit\r\n".encode("cp1252"))
    (out / "customers.csv").write_text("Customer,City,Revenue\nAcme Corp,Dallas,1200000\n\"Smith, Jones & Co\",Austin,830000\n", encoding="utf-8")
    (out / "customers.tsv").write_text("Customer\tCity\tRevenue\nAcme Corp\tDallas\t1200000\n", encoding="utf-8")
    made.update({"md": out / "index.md", "txt": out / "notes.txt", "csv": out / "customers.csv", "tsv": out / "customers.tsv"})
    return made


def image_samples(out: Path) -> dict[str, Path]:
    from PIL import Image, ImageDraw
    out.mkdir(parents=True, exist_ok=True)

    def card(text, size=(1200, 800), color="white", mode="RGB"):
        im = Image.new(mode, size, color)
        d = ImageDraw.Draw(im)
        d.rectangle([40, 40, size[0] - 40, 200], outline=(9, 27, 67) if mode != "L" else 0, width=10)
        d.text((60, 90), text, fill=(0, 0, 0) if mode != "L" else 0)
        return im

    made = {}
    # A phone photo: stored sideways with orientation 6 (turn right), plus location and camera data.
    photo = card("PHOTO", (1200, 800))
    exif = Image.Exif()
    exif[0x0112] = 6                                         # orientation
    exif[0x010F], exif[0x0110] = "Phone maker", "Phone 15"     # camera make and model
    exif[0x8825] = {1: "N", 2: (32.0, 46.0, 45.0), 3: "W", 4: (96.0, 48.0, 0.0)}   # GPS: Dallas
    photo.save(out / "photo.jpg", quality=90, exif=exif, comment=b"secret comment")
    made["jpg"] = out / "photo.jpg"
    rgba = card("PNG with transparency", mode="RGBA", color=(0, 0, 0, 0))     # transparent black: must come out white
    rgba.save(out / "chart.png", pnginfo=None)
    made["png"] = out / "chart.png"
    frames = [card(f"Scan page {i}", (850, 1100)) for i in (1, 2, 3)]
    frames[0].save(out / "scan.tiff", save_all=True, append_images=frames[1:], compression="tiff_lzw")
    made["tiff"] = out / "scan.tiff"
    card("WebP image").save(out / "image.webp", lossless=True)
    made["webp"] = out / "image.webp"
    gif = [card(f"Frame {i}", (400, 300)).convert("P") for i in (1, 2)]
    gif[0].save(out / "anim.gif", save_all=True, append_images=gif[1:], duration=500, loop=0)
    made["gif"] = out / "anim.gif"
    card("Bitmap").save(out / "old.bmp")
    made["bmp"] = out / "old.bmp"
    return made


if __name__ == "__main__":
    d = Path(sys.argv[1])
    for k, v in {**office_samples(d), **image_samples(d)}.items():
        print(k, v, v.stat().st_size)
    (d / "linked.odt").write_bytes(linked_odt("/etc/hostname"))


# ------------------------------------------------------------------ a share purchase agreement in two drafts
# Version comparison (dataroom/redline.py) is tested on this. Draft 4 differs from draft 3 in known ways:
# the price, a notice period, one sentence taken out, one clause added, and the confidentiality clause
# moved from section 7 to section 9. Everything else is word for word the same, so any other change
# the comparison reports is a false one. `filler` adds boilerplate clauses (identical in both drafts)
# to make a long agreement for timing.
SPA_PRICE = {3: "Ten Million Dollars ($10,000,000)", 4: "Twelve Million Five Hundred Thousand Dollars ($12,500,000)"}
SPA_NOTICE = {3: "thirty (30) days", 4: "forty-five (45) days"}
SPA_DROPPED = "The Seller shall procure that each Group Company maintains its existing insurance policies until Completion."
SPA_ADDED = ("The Seller shall not, for a period of twenty-four (24) months after Completion, solicit or entice away "
             "from any Group Company any senior employee or any customer who was a customer during the twelve months before Completion.")
SPA_MOVED = ("Each party shall keep confidential the terms of this Agreement and all information received from the other "
             "party in connection with the Transaction, and shall not disclose it to any person except its professional "
             "advisers, its financing sources and as required by law or by any stock exchange on which its shares are listed.")


def spa_text(version: int, filler: int = 0) -> list[tuple[str, str]]:
    """The agreement as (style, text) paragraphs: style "h" is a heading, "p" a justified paragraph."""
    v = version
    out = [("h", "SHARE PURCHASE AGREEMENT"),
           ("p", f"This Agreement is dated the fourteenth day of November 2026 (draft {v}) and is made between Willow Holdings LLC, "
                 "a Delaware limited liability company (the Seller), and Surge Capital Fund II LP (the Buyer)."),
           ("h", "1. Definitions"),
           ("p", "In this Agreement, Business Day means a day other than a Saturday, Sunday or public holiday in Dallas, Texas, "
                 "and Completion means completion of the sale and purchase of the Shares in accordance with clause 6."),
           ("p", "Group Company means the Company and each of its subsidiaries from time to time, and Shares means all of the "
                 "issued shares in the capital of the Company."),
           ("h", "2. Sale and purchase"),
           ("p", "The Seller shall sell, and the Buyer shall purchase, the Shares with full title guarantee and free from all "
                 "encumbrances, together with all rights attaching to them at Completion."),
           ("h", "3. Consideration"),
           ("p", f"The consideration for the Shares shall be {SPA_PRICE[v]}, payable in cash at Completion, subject to "
                 "adjustment in accordance with the completion accounts set out in Schedule 4."),
           ("p", "The Seller shall procure that each Group Company carries on its business in the ordinary course between the "
                 "date of this Agreement and Completion. " + (SPA_DROPPED + " " if v == 3 else "") +
                 "No Group Company shall incur any capital expenditure above two hundred and fifty thousand dollars without "
                 "the prior written consent of the Buyer."),
           ("h", "4. Conditions"),
           ("p", "Completion is conditional on the receipt of all regulatory approvals listed in Schedule 2 and on no material "
                 "adverse change having occurred in the business of any Group Company before Completion."),
           ("h", "5. Seller's undertakings"),
           ("p", "The Seller shall give the Buyer and its advisers reasonable access to the books, records and senior management "
                 "of each Group Company during normal business hours before Completion.")]
    if v == 4:
        out.append(("p", SPA_ADDED))
    out += [("h", "6. Completion"),
            ("p", "Completion shall take place at the offices of the Buyer's lawyers in Dallas on the fifth Business Day after "
                  "the last of the conditions in clause 4 has been satisfied, or at such other time as the parties agree.")]
    for k in range(filler):
        out += [("h", f"{7 + k}A. General provision {k + 1}"),
                ("p", f"Provision {k + 1}. Each party shall bear its own costs in connection with the negotiation, preparation and "
                      "performance of this Agreement. No variation of this Agreement shall be effective unless it is in writing and "
                      "signed by or on behalf of each of the parties. A waiver of any right or remedy is only effective if given in "
                      "writing and shall not be deemed a waiver of any subsequent breach or default. If any provision of this "
                      "Agreement is found to be invalid or unenforceable, that provision shall be deemed deleted and the validity "
                      "and enforceability of the other provisions shall not be affected.")]
    out += [("h", "7. Warranties"),
            ("p", "The Seller warrants to the Buyer that each of the warranties set out in Schedule 3 is true and accurate at the "
                  "date of this Agreement and will be true and accurate at Completion.")]
    if v == 3:
        out.append(("p", SPA_MOVED))
    out += [("h", "8. Limitation of claims"),
            ("p", f"The Buyer shall notify the Seller of any claim within {SPA_NOTICE[v]} of becoming aware of the matter giving "
                  "rise to it, and the aggregate liability of the Seller for all claims shall not exceed the consideration."),
            ("h", "9. Miscellaneous"),
            ("p", "This Agreement constitutes the entire agreement between the parties and supersedes any previous arrangement "
                  "relating to its subject matter.")]
    if v == 4:
        out.append(("p", SPA_MOVED))
    out += [("p", "This Agreement is governed by the laws of the State of Texas, and the courts of Dallas County shall have "
                  "exclusive jurisdiction over any dispute arising out of it.")]
    return out


def spa_fodt(version: int, filler: int = 0) -> str:
    from xml.sax.saxutils import escape
    body = "".join(f'<text:h text:style-name="H" text:outline-level="1">{escape(t)}</text:h>' if s == "h"
                   else f'<text:p text:style-name="J">{escape(t)}</text:p>' for s, t in spa_text(version, filler))
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n<office:document {NS} office:mimetype="application/vnd.oasis.opendocument.text">'
            '<office:automatic-styles>'
            '<style:style style:name="J" style:family="paragraph"><style:paragraph-properties fo:text-align="justify" fo:margin-bottom="0.25cm"/>'
            '<style:text-properties style:font-name="Liberation Serif" fo:font-family="Liberation Serif" fo:font-size="12pt"/></style:style>'
            '<style:style style:name="H" style:family="paragraph"><style:paragraph-properties fo:margin-top="0.4cm" fo:margin-bottom="0.2cm"/>'
            '<style:text-properties fo:font-family="Liberation Sans" fo:font-size="13pt" fo:font-weight="bold"/></style:style>'
            f'</office:automatic-styles><office:body><office:text>{body}</office:text></office:body></office:document>\n')


def spa_files(out: Path, filler: int = 0, kinds: tuple = ("pdf", "docx")) -> dict:
    """Draft 3 and draft 4 of the agreement, saved by LibreOffice as each kind. Needs soffice.
    Returns {(version, kind): path}."""
    out.mkdir(parents=True, exist_ok=True)
    made = {}
    with tempfile.TemporaryDirectory() as tmp:
        prof = Path(tmp) / "profile"
        for v in (3, 4):
            src = out / f"spa-v{v}-{filler}.fodt"
            src.write_text(spa_fodt(v, filler), encoding="utf-8")
            for kind in kinds:
                filt = {"pdf": "pdf:writer_pdf_Export", "docx": FILTERS["docx"]}[kind]
                subprocess.run(["soffice", f"-env:UserInstallation=file://{prof}", "--headless", "--norestore",
                                "--convert-to", filt, "--outdir", str(out), str(src)],
                               check=True, capture_output=True, timeout=180, env={"PATH": "/usr/bin:/bin", "HOME": tmp})
                made[(v, kind)] = out / f"spa-v{v}-{filler}.{kind}"
    return made
