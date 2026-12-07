# Viewer sharpness and PDF editing: an independent review

13 Nov 2026. Analysis and small experiments only; no repo file other than this one was changed. Experiments ran in a scratch folder on the dev server against the test tree (`/tmp/vdr-wt`), using the fake Project Cedar demo files, and the folder was removed afterwards. Nothing under `/srv` was touched.

How to read the labels:
- **[measured]** I ran it on the dev server today.
- **[code]** read in this repo.
- **[source: URL]** stated on a page that was fetched for this review.
- **[snippet: URL]** seen only in a search result or a secondary page; treat as a lead, not a fact.
- **(inferred)** my own reasoning, not checked.

---

## Short answers

**Viewer.** Do not move to vector delivery. A screen is a grid of pixels, and a "vector" viewer such as PDF.js also just paints pixels into a canvas at the screen's resolution. An image rendered on the server at exactly one image pixel per device pixel is as sharp as that. The softness today has one cause: a 1224 px image is being stretched to 1920 or more device pixels. Fix that and the "vector look" is there, with every mark still inside the pixels. True vector delivery would hand each outside reader a clean, unmarked, infinitely sharp copy of the page, with the marks in a layer they can leave out. Ram rejected exactly that on 12 Nov when he chose one image per page.

So the plan you already had is the right direction. I would change five things in it (section 1.4): snap the page size to the image instead of the image to the page, send strips instead of whole pages, cache the visible-line mask, stop storing every sent image, and scale the visible line with the resolution.

**PDF editing.** No open-source tool gives Acrobat-level editing today, and both LibreOffice import filters give one box per line (measured). Three steps:
1. Now, at no licence cost: merge the line boxes into paragraph boxes after the import. A 90-line prototype did it on the demo letter of intent with every line break unchanged (section 2.2). This removes the "line by line" complaint but stays a drawing editor.
2. For real Acrobat-level editing: buy it. Run a two-day test of three candidates on five real Surge PDFs, all self-hosted or in-browser: ONLYOFFICE's PDF editor (cheapest, speaks WOPI, which we already built), Apryse WebViewer content editing (the only vendor that states reflow in writing), and Nutrient. None of their documentation settles the reflow question, so it has to be tested.
3. For Docs-level editing: a separate, clearly named "Convert to Word" action that makes a flowing DOCX and opens it in Collabora Writer. Do not pretend this is the same file; the layout is rebuilt.

Scans: OCR on upload with OCRmyPDF for search and redaction. For editing a scan, the honest route is rebuild as a flowing document with the scan shown beside it and doubtful words highlighted. Only Acrobat-class desktop tools replace scanned text in place.

---

## 1. Viewer quality

### 1.1 What is actually wrong [code]

- `copies.WIDTH = 1224`. Every page is one 1224 px image.
- `Viewer.tsx` line 199: fit width shows it at up to 960 CSS px. On a 2x screen that is 1920 device px, so the browser stretches the image by 1.57. On a 1x 1440p monitor the same image is shrunk to 960 px, which also resamples it.
- `DECISIONS.md`, "Known limits": "the viewer must show page images at one image pixel per screen pixel". Fit width has been breaking that rule. So today's softness and today's weaker dot-code tracing on real screenshots have the same cause.

This matters for the framing: sharpness and traceability are not in tension here. Sending device-resolution pixels makes text crisp and makes an ordinary screenshot pixel-exact again, which is the case where the dot code reads small crops.

### 1.2 (a) Is real vector delivery compatible with the promise?

No, not for outside people.

What vector delivery means in practice: the browser receives the page content (the PDF itself for PDF.js, or SVG, or text turned into outlines) and draws it. Any per-person mark is then a second thing drawn on top.

| Promise | Server-marked pixels (today) | Vector content plus overlay |
|---|---|---|
| Outside people never receive the document | Holds | Broken. They hold the page content in a form sharper than any screenshot. |
| Marks cannot be stripped | Holds, one image | Broken. The overlay is a separate request or a separate draw call. Skip it, or save the content before it is drawn. `docs/research/devtools-extraction.md` already concluded this for the two-part delivery of 11 Nov. |
| Robust layer (survives JPEG, resize, photo) | Holds | Gone. TrustMark changes pixels of the page itself. In an overlay it is as strippable as the dots. |
| Leak from a screenshot is traceable | Holds | Only if the leaker left the overlay on. An honest but careless person is traced; a deliberate one is not. |

Turning text into outlines does not help. It stops copy and paste, but OCR on a perfectly sharp vector page gets the text back with no effort, and the page still carries no mark.

There is one kind of mark that lives in vector content: tiny per-person changes to word spacing, line spacing or letter shapes.
- Brassil and others (1995) coded a recipient into line and word shifts that survive photocopying [snippet: https://typeset.io/pdf/electronic-marking-and-identification-techniques-to-37sdqqo04m.pdf].
- FontCode (2018) hides data in glyph shapes [snippet: https://arxiv.org/pdf/1707.09418].
- EchoMark sells per-recipient invisible marks in documents and claims tracing from a phone photo [snippet: https://prnewswire.com/news-releases/echomark-launches-ai-powered-solution-to-safeguard-private-communications-in-the-digital-age-301939647.html].

That is a research project, it does nothing for pages that are charts, tables or scans, and the reader would still hold a clean vector copy to retype or re-typeset. Not for this product now (inferred).

**What other products do.** Vendors publish very little. What could be found:

| Product | Delivery | Watermark | Evidence |
|---|---|---|---|
| DocSend | Page images (scraper tools pull one image per page) | Dynamic text; where it is drawn is not documented | [snippet: https://pypi.org/project/docsend-to-pdf/], [source: https://help.dropbox.com/share/dropbox-docsend-watermarks] |
| Papermark | Server-side rasterising likely: `mupdf` in its package list, no pdf.js | "rendered as part of the viewing experience", mechanism not given | [source: https://raw.githubusercontent.com/mfts/papermark/main/package.json], (inferred) |
| Box | Offers both: a "pixel-based" mode that changes the page pixels and a vector mode that keeps text searchable | Both documented | [source: https://support.box.com/hc/en-us/articles/4403555547795-Dynamic-multi-layered-watermarking] |
| Nutrient Document Engine | Server renders and streams image tiles "instead of the full document"; client-side mode also exists | Browser-drawn watermark in client mode | [snippet: https://www.nutrient.io/sdk/document-engine], [snippet: https://www.nutrient.io/guides/web/features/watermarks.md] |
| Apryse WebViewer Server | Sends "an image of each page" so the file never reaches the browser; can be forced to image-only | Not found | [source: https://apryse.com/blog/client-side-vs-server-side-document-viewers], [snippet: https://docs.apryse.com/documentation/web/guides/deployment-options/] |
| Intralinks | Uses Apryse WebViewer for in-browser redaction; how viewing is rendered is not confirmed | Visible watermark on PDF and Office | [snippet: https://apryse.com/blog/customers/how-intralinks-enhances-vdr-with-secure-web-redaction] |
| Datasite, Ansarada, iDeals, Digify, Firmex | Not found | Visible, dynamic text. iDeals "fence view" and Digify "screen shield" cover part of the page | [snippet: https://help.digify.com/en/articles/2820319-screen-shield], [source: https://www.firmex.com/blog/firmex-introduces-new-document-viewer-that-removes-need-for-plug-ins/] |

Two things follow:
1. Where security is the stated goal (Apryse server mode, Nutrient Document Engine, Box pixel mode), the vendor's own answer is server-rendered images, re-rendered at the resolution the screen needs, in tiles. That is the pattern to copy.
2. No data room vendor was found that claims an invisible per-person mark readable from a screenshot. That feature is ours, and it only exists in pixels. Giving it up to match the others' sharpness would be trading the one thing they do not have for something we can get anyway.

### 1.3 (b) Is there a hybrid that keeps both?

Not one that keeps "cannot be stripped". Every hybrid where the browser composites content and mark fails the same way: the content arrives clean. The real cost of the example in the question (outlined vector page, device-resolution dot overlay from the server, composited in a canvas):

- Stripping takes one blocked request or one saved response. No skill needed beyond the Network tab.
- What is leaked is better than the original raster: clean, any resolution, and OCR-ready.
- The robust layer cannot be in it at all.
- What you gain is zoom with no round trip. Nothing visible on a still page, because a server render at device resolution looks the same.

Two hybrids that are honest about who they serve:

- **By audience.** Surge staff who hold the download permission can already take the file as uploaded [code: `api.ts` `downloadFile` comment]. For them a stock PDF.js view of the real PDF is true vector and costs the server nothing. It would mean staff screenshots are not traceable, which is already true of their downloads. Outside people stay on marked pixels. This is a product decision for Ram, not a technical gap, and it breaks "one look for every file type" unless the PDF.js view is styled to match.
- **Instant zoom feel.** On zoom, stretch the canvas already on screen with CSS at once, then swap in sharp strips as they arrive. PDF.js does the same thing (it scales the old canvas, then re-renders). Both images are marked, so nothing is exposed.

### 1.4 (c) Recommended architecture

Keep server-marked pixels. Render them at the device's own resolution, in strips, on demand.

**Measurements behind it [measured, Quality of earnings demo page, 6 CPUs, one request at a time]:**

| Step | W=1920 | W=2448 | W=3200 |
|---|---|---|---|
| Render clean page (PDFium; this page is simple) | 0.01 s | 0.01 s | 0.02 s |
| Scale the 1224 robust layer up and add it | 0.05 s | 0.07 s | 0.08 s |
| Visible line plus dots, as `mark_page` is written | 0.68 s | 1.16 s | 1.67 s |
| of which drawing and rotating the text mask | 0.52 s | 0.77 s | 1.26 s |
| Visible line plus dots with the masks cached (identical output, max pixel difference 0) | 0.13 s | 0.18 s | 0.30 s |
| PNG level 1, whole page | 0.17 s, 2.0 MB | 0.29 s, 2.6 MB | 0.46 s, 4.6 MB |
| PNG level 1, 1024 px strips on 6 threads (wall time) | 0.10 s | 0.11 s | 0.12 s |
| Lossless WebP method 0, whole page | 1.05 s, 1.25 MB | 0.78 s, 1.5 MB | 1.69 s, 2.7 MB |
| Lossless WebP method 0, strips on 6 threads (wall time) | 0.43 s | 0.31 s | 0.57 s |
| Dot code, 40 random 90 x 90 pixel-exact crops | 40 of 40 | 40 of 40 | 40 of 40 |
| Robust layer: as sent / after JPEG 75 / screenshot shrunk to half | 24, 24, 24 of 24 tiles | 24, 24, 24 | 24, 23, 24 |

Three things in that table are worth saying out loud:
- Three quarters of the marking time is `mark._text_mask` redrawing and rotating the same label for every page. It depends only on the label and the size, so it can be made once per visit and size. That alone takes marking from 1.2 s to 0.18 s at 2448.
- The bytes are the robust layer, not the page. The clean 1920 page is 0.22 MB as PNG; with the robust layer it is 1.20 MB; with the visible line and dots 2.03 MB. The layer is fine noise on every pixel, and noise does not compress.
- The robust layer scales cleanly. This is by design: TrustMark computes its change at 256 x 256 and scales it up to the image [source: https://arxiv.org/abs/2311.18297, "Universal Watermarking for Arbitrary Resolution Images"]. So the slow step stays at 1224, stays in the spare copy, and is never repeated per width.

**The design.**

1. **Sizes the server offers.** A ladder of widths, every multiple of 64 px from 768 to 4896 (4 times today's width, about 576 dpi on Letter). Not arbitrary widths.
2. **The viewer snaps the page to the ladder, not the other way round.** For fit width, take the available width in device pixels, pick the largest ladder width that fits, and lay the page out at exactly that many device pixels. The page is at most 64 device px (32 CSS px on a 2x screen) narrower than the pane, which nobody will see. In return every image pixel lands on one device pixel, so nothing is resampled. Read the true device-pixel size with `ResizeObserver` and `devicePixelContentBoxSize` where the browser has it, and fall back to CSS width times `devicePixelRatio`, rounded [source: https://web.dev/articles/device-pixel-content-box]. This is what handles Windows at 125% and 150% and browser zoom, where a rounded CSS width is off by a pixel and blurs the whole page.
3. **Zoom** is a step along the ladder (for example 100, 125, 150, 200, 300, 400% of fit). The old canvas is stretched at once and sharp strips replace it.
4. **Strips, not whole pages.** The page at width W is cut into full-width bands 1024 px tall. The viewer fetches the bands on screen plus one ahead. A tall 4K window shows about two bands of a four-band page, so bytes and CPU follow what is on screen, not the zoom level. A band at the top width is 4896 x 1024, about 5 MP, the same work as one page today.
5. **Server, per band:** clean render at W (kept in a small in-memory cache per file version, page and width, shared by all readers, never written to disk unencrypted) plus the copy's robust layer scaled from 1224, plus the visible line and dots from the cached masks, then encode. Dots and the visible line are laid out in whole-page coordinates so bands join without a seam and tracing does not care where the cuts are.
6. **Format.** PNG level 1 by default: about 0.3 CPU-seconds a page at 2448. Lossless WebP is 40% smaller but costs about four times the CPU. On the Dallas server with US office readers, PNG. A room setting or a slow-link check can switch to WebP later.
7. **Visible line.** Its font is a fixed 15 px today, so at 2448 it would print at half size. Scale it with W / 1224. The dot pitch stays at 7 device px on purpose: finer on a sharper screen, and the smallest readable crop stays 77 device px.

**Trade-offs, plainly.**

| | Today (1224, one WebP) | Recommended at W=2448 |
|---|---|---|
| Sharpness on a 2x laptop | Soft (1.57x stretch) | Pixel-exact |
| Bytes per full page | about 0.4 MB | about 2.6 MB PNG, 1.5 MB WebP; about half of that fetched at first because of strips |
| Time on a 100 Mbit/s office line | 0.03 s | about 0.2 s |
| Time on 25 Mbit/s | 0.13 s | about 0.85 s for the whole page, about 0.4 s for the bands on screen |
| Time on 5 Mbit/s hotel Wi-Fi | 0.6 s | about 4 s whole page as PNG, 2.4 s as WebP. Too slow as PNG: this is the case for the WebP switch |
| Server CPU per page | about 0.3 s | about 0.5 to 0.7 s, more for pages heavy with images (inferred from the steps above; the demo page is light, so measure a real CIM) |
| 100-page read | about 40 MB | about 150 to 260 MB |
| Zoom | Stretch only | Sharp at every step up to 4x; about 0.2 to 0.5 s to sharpen after the instant stretch |
| Storage per visit | Every sent image kept | See tracing below: a log line and a hash instead |

Limits that remain, so nobody is surprised:
- On 1x Windows monitors, native PDF readers use sub-pixel (ClearType-style) text smoothing. A server image uses grey smoothing. Text will be crisp but a touch lighter than in Acrobat on those screens (inferred). On Macs and on 2x screens there is no difference.
- Find-in-document and text selection do not come with images. Find can be done on the server with highlight boxes, the way redaction search already works [code: `/files/{id}/redact/text/{n}`].
- The 40-pages-a-minute limit must count distinct pages, not bands or re-fetches at a new zoom, or a reader who zooms will be told to slow down.
- Six CPUs and several people paging at once: bands are small and independent, so cap the encode pool at four threads and let requests queue. Pre-fetch one band ahead, not two screens of full-resolution pages.

**What changes in tracing.**

- **Robust layer: nothing.** `trace_leak` already places the leak on the clean 1224 page at any scale and reads tiles there. Keep the reading at 1224: `robust.tiles()` derives its grid from the image size, so a 2448 image fed in directly would be cut into 8 x 12 tiles and fail. Always scale back first.
- **Dot code: the reference becomes a recipe instead of a stored file.** Today `served/<visit>/<page>.bin` keeps the bytes sent. At 2 to 5 MB a page per width that grows fast. The sent image is fully determined by file version, page, width, copy, view code and label, so log those per visit with a SHA-256 of what was sent, and rebuild the reference when tracing. If a library upgrade ever changes the render, the hash will not match; then say so and rely on the robust layer for that visit. Pin pypdfium2, Pillow, OpenCV and the font used for the label.
- **Which width to test.** The placement gives the leak's scale against the 1224 page. Multiply by 1224 to get the width it was shown at, and test the logged widths for that visit nearest to it first. A normal screenshot will match one of them at scale 1.00, the pixel-exact case, which is the dot code's strong case. Today's real screenshots are all in the weak, rescaled case.
- Tests to add: pixel-exact crops at three ladder widths across a band join; a screenshot taken at browser zoom 110%; a 150% Windows screen.

### 1.5 Where your plan and mine differ

| Your plan | What I would change, and why |
|---|---|
| Width = CSS width x devicePixelRatio, rounded, capped near 4096 | Snap the layout to a ladder of widths instead. Arbitrary widths cannot share a clean-render cache between readers, and rounding a CSS width gives off-by-one resampling at fractional scales. |
| Whole page per request | Strips. A 4096-wide page is 21.7 MP, about 3 s to encode and 8 MB. Bands keep every request the size of today's page. |
| Cache per visit, page and width | Keep a short-lived cache for re-opens, but make the permanent record a log line and a hash. |
| Marks 0.65 to 1.96 s | Cache the text mask: 0.13 to 0.30 s for the same pixels. |
| Lossless WebP method 0 | PNG level 1 in bands is 4 to 10 times cheaper in wall time on this box. Offer WebP for slow links. |
| "Go for vector" as an alternative | It is not an alternative with the same promise. Say this to Ram in terms of outcome: what he asked for is sharpness at any size, and he gets that. |

---

## 2. PDF editing

### 2.1 Where things stand

- Edit on a PDF runs `draw_pdf_import` and opens the ODG in Collabora Draw [code: `convert.pdf_to_drawing`, `editing.py`].
- The import itself is quick: 1.6 s for a one-page letter outside the sandbox queue [measured]. If opening feels slow, the time is in the spool polling, Collabora loading a drawing with hundreds of objects, or the network, not the conversion. I did not time Collabora's load; time it before optimising.
- LibreOffice's Writer import (`writer_pdf_import`) is no better. Same file, same result: 24 frames, one per line, anchored to the page [measured]. So "import into Writer instead" does not give a flowing document.
- The plain round trip already moves things slightly: comparing the original page with the re-exported one, 2.75% of page pixels differ strongly, on a page that is 3.07% ink [measured]. It "matches by eye" as DECISIONS says, but glyphs shift by a pixel or so.

A framing point first. "Google Docs level" and "Acrobat level" are different products, and no tool does both on the same file:
- **Acrobat level** keeps the page fixed. Text is edited inside its block and wraps inside that block. Nothing else on the page moves. A paragraph that grows runs into whatever is below it.
- **Docs level** is a flowing document. That only exists after converting the PDF into a Word-type file, and the layout is then rebuilt, never preserved.

Users get confused when one button does something in between. Offer two actions with two names.

Also worth telling Ram: none of the ten data rooms in `vdr_products.md` edits PDF text in the room. This is beyond what the market does, so it is fair for it to cost money or come in stages.

### 2.2 (d) Routes to Acrobat-like editing

**Route A: merge the line boxes into paragraph boxes ourselves. Works, cheap, limited.**

I wrote a small prototype (about 90 lines, not in the repo). It reads `content.xml` in the ODG and joins neighbouring line frames when they share the text style and left edge and the line spacing is regular. Each group becomes one frame with one paragraph, wrapping on, width set to the widest line, line height set to the measured pitch.

Results [measured]:
- Letter of intent (made from the demo DOCX): 24 line boxes became 18 boxes, 6 of them real paragraphs. After export back to PDF, 24 of 24 lines break at exactly the same words as the original.
- Quality of earnings and Financial statements demo pages: only the prose paragraphs merged (4 each); table cells were left alone.
- Positions shift a little more than the plain round trip (3.83% of pixels against 2.75%), so the vertical offset needs tuning.

This is the best case: the font (Carlito) is on the server, so the widths match. With a subset font the server does not have, a substitute font is used, widths differ, and merged paragraphs would wrap differently before anyone edits a word. So the step needs a safety check built in:
1. Merge.
2. Export the merged drawing to PDF once on the server.
3. Compare line breaks paragraph by paragraph with the original (PDFium text, as in my test).
4. Any paragraph that wraps differently goes back to line boxes.

Other things it must handle before real documents: justified text (set justify when both edges line up), bullets and numbered lists, hyphenated line ends, paragraphs split across columns, two paragraphs with no extra space between them (use a short last line as the break signal).

What it gives: typing in a paragraph reflows that paragraph, which is the specific thing Ram complained about. What it does not give: an Acrobat feel. It is still a drawing program with text boxes, and the long tail of odd layouts never ends. Estimate about a week to a version worth showing (inferred). Ram's rule of 12 Nov was "existing editors only"; this is a conversion step, not an editor, but it is our code to maintain.

**Route B: a commercial SDK in the browser.** All of these run on our own server or entirely in the browser, so no document goes to a third party.

| Product | Reflow inside the block | Where it runs | Price | Notes |
|---|---|---|---|---|
| Apryse WebViewer, content editing | Claimed: "Paragraphs are detectable and have resizable bounding boxes that reflow text automatically" [snippet: https://apryse.com/blog/webviewer/webviewer-8-3-pdf-text-editing]. The docs describe a paragraph box but do not say reflow [source: https://docs.apryse.com/web/guides/edit/text-edit] | Browser, or with their server | Add-on outside the standard licence. Entry "from $1,500", then by quote [source: https://apryse.com/pricing]. Vendr, 45 purchases, Apryse overall: median $24,351 a year, low $6,556, high $108,539 [source: https://vendr.com/marketplace/apryse] | Demo mode runs without a key, so it can be tried today. Scans need a separate add-on (Structured Output, with Tesseract 4 as default OCR) [snippet: docs.apryse.com] |
| Nutrient (PSPDFKit) Web SDK, Content Editor | Not stated. "Add or delete content in the text box" [source: https://www.nutrient.io/guides/web/editor/edit-text/]. An API option for a block's maximum width suggests wrapping [snippet: nutrient.io content-editor-api guide] | Browser, or with Document Engine | By quote, yearly [source: https://www.nutrient.io/sdk/pricing]. Third-party range $11,962 to $41,580 a year, not specific to the Web SDK [snippet: Vendr] | Left-to-right text only; fonts from dynamic bundles are missing in the editor [source: https://www.nutrient.io/guides/web/troubleshooting/content-editor/known-limitations/] |
| Foxit PDF SDK for Web | "Advanced Edit" text blocks; no reflow wording found [snippet: webviewer-demo.foxit.com docs] | Not verified | By quote [source: https://developers.foxit.com/?p=1210]. "$3,000 per platform per year" seen only in a snippet | An OCR add-on is named, no detail |
| ComPDFKit Web | Edit text boxes; no reflow claim found [snippet: compdf.com] | Not verified | "Starting at $1,300", period not stated; Web SDK by quote [source: https://www.compdf.com/pricing?tag=buy] | Least known of the four |
| ONLYOFFICE Docs PDF editor | "Edit Text" on the Home tab since 8.1; no reflow wording [source: https://www.onlyoffice.com/blog/2024/06/onlyoffice-docs-8-1-released] | Self-hosted server, like Collabora | Community build is AGPL v3 with added terms and must keep its branding [source: https://helpcenter.onlyoffice.com/docs/faq/docs-community.aspx]. Developer Edition by quote, from 250 connections; Enterprise "from $33 per connection per year" from 50 [source: https://www.onlyoffice.com/docs-enterprise-prices.aspx]. A reseller lists a 20-connection developer licence at $1,911 [snippet] | Speaks WOPI, which this app already implements for Collabora. Likely the cheapest real editor |

Not editors for existing text: Syncfusion's viewer [snippet: help.syncfusion.com], EmbedPDF [source: https://www.embedpdf.com/docs], PDF.js (annotations only), Collabora (PDF opens as page pictures).

Stirling-PDF: its release notes say the text editor was open-sourced in v2.1.0 and left alpha by v3.0 [source: https://github.com/Stirling-Tools/Stirling-PDF/releases/tag/v2.1.0]. That conflicts with the Alpha label recorded in `engineering_decisions.md`. Its licence file is MIT with carve-outs for several directories, and I could not confirm which side the editor is on. It is also built into its own app, not a component. Worth a second look only if the licence check comes back clean.

**Route C: build an in-place editor on PDFium.** PDFium (BSD) can replace and regenerate text objects, which is how Stirling's editor works. Months of work and against the "existing editors" rule. Not recommended.

### 2.3 (d) Routes to Docs-like editing

All of these make a new, flowing file. Layout is rebuilt.

| Route | What you get | Licence and cost | Verdict |
|---|---|---|---|
| LibreOffice `writer_pdf_import` | One page-anchored frame per line [measured]. Not a flowing document | Already installed | No |
| Docling, then HTML, then DOCX through the document service | Headings, paragraphs, lists, tables and pictures in reading order. No DOCX export of its own; it writes HTML, Markdown and JSON [source: https://docling-project.github.io/docling/usage/supported_formats]. Its paper does not say fonts, sizes or bold are kept, so expect a clean but plain document | MIT. 0.6 to 2.45 pages a second without OCR on a Xeon and an M3 Max [source: https://arxiv.org/html/2408.09869v5] | Best permissive option. Good for "let me rework this text". It will not look like the original |
| pdf2docx | Rule-based, keeps fonts, sizes and approximate positions | Its own licence is MIT but it needs PyMuPDF, which is AGPL or commercial [source: https://pymupdf.readthedocs.io/en/latest/about.html] | Better fidelity than Docling for digital PDFs (inferred), but see the licence note below |
| Our own, from the merged paragraphs of Route A | Paragraphs with their fonts and sizes in reading order, written as ODT | No new dependency | Possible second step after Route A; tables are the hard part |
| Apryse Structured Output; Solid Framework | Commercial PDF to Word engines, on our server | Apryse add-on by quote. Solid: $40,000 a year for internal use at the lowest tier [source: https://www.xlsoft.com/en/products/soliddocuments/prices.html] | Only if Apryse is bought anyway |
| Aspose.PDF | PDF to DOCX library | "From $1,199" [snippet] | Forum reports of flow-mode output as pictures [snippet: forum.aspose.com]. Test before believing |

**On "AGPL means we cannot use it".** That is stricter than the licence. Running an unmodified AGPL program as its own process on our own server, called from the command line, is normally treated as using a separate program, and the network clause applies to modified versions [source: https://www.gnu.org/licenses/gpl-faq.en.html on pipes, sockets and command-line arguments; source: https://www.gnu.org/licenses/agpl-3.0.html sections 0 and 13]. The document service is already a separate sandboxed process. The real risks are: importing PyMuPDF into our own process, changing its code, or handing the installed system to Surge, which may count as conveying it (inferred). Artifex sells the commercial licence and is known to press its reading. So: do not rule it out on reflex, but do not ship it on my reading either. One question to counsel settles it. The same reasoning applies to an unmodified ONLYOFFICE community server.

### 2.4 What I would ship

1. **This week: Route A with the safety check.** It answers the complaint Ram actually made, costs nothing, and every paragraph that cannot be merged safely simply stays as it is today. Rename the action so the two modes are distinct (for example "Edit text on the page").
2. **In parallel, a two-day test before spending money.** Five real Surge PDFs (a CIM made in PowerPoint, a Word-made contract, a QoE with tables, a two-column brochure, a scan). For each of ONLYOFFICE's PDF editor, Apryse (demo mode) and Nutrient (trial): change a number, add a sentence to a paragraph, delete a line, save, and compare the pages. Score reflow, fonts, what moved, time to open. The vendors' own pages do not settle reflow, so nobody should pick from documentation, including me.
3. **Then one of two paths.**
   - If ONLYOFFICE is good enough: run it beside Collabora for PDFs only, through the WOPI endpoints that exist. Get a Developer Edition quote so its branding can be removed, since the design rules allow nothing but Surge's colours. DECISIONS rejected ONLYOFFICE for Office files; for PDF-only staff editing as an unmodified separate service that judgement is worth revisiting.
   - If only Apryse or Nutrient is good enough: it is a five-figure yearly cost on the third-party figures above. That is Surge's decision, with the test results in front of them.
4. **"Convert to Word" as its own action.** Start with Docling to HTML to DOCX, opened in Collabora Writer and saved as a new file next to the PDF, not as a version of it. Add pdf2docx as the converter for digital PDFs only if counsel is comfortable.

My expectation, to be checked by the test (inferred): Route A plus "Convert to Word" covers most of what staff will do in a data room (fix a figure, change a date, drop a paragraph, rework a draft). The SDK is for when Ram wants it to feel like Acrobat rather than work like it.

### 2.5 (e) Scanned PDFs

A scan is a picture. There is no text to edit until OCR has run, and OCR text is never certain. Neither Tesseract nor OCRmyPDF is installed on the dev server today [measured].

**Step 1, on upload, for every scan: OCRmyPDF with Tesseract** (MPL-2.0 and Apache-2.0), in the sandboxed document service, with deskew and page rotation on. Output is the same page picture with an invisible text layer under it. This is worth doing regardless of editing: it gives search, and it lets "find and redact" work on scans, which DECISIONS lists as a gap. Readers see no change, because marked copies are rendered from the page as before. Expect a few seconds a page on this CPU (inferred; measure).

**Step 2, editing. Pick by what the user wants:**

- **Small fixes on the page.** In-place editors (ours, Apryse, Nutrient, ONLYOFFICE) treat a scanned page as one image; the invisible OCR text is not editable content. The practical tool is "cover and retype": pick an OCR word or line, paint over it with the paper colour sampled around it, and set new text in a matching size on top. Acrobat does a polished version of this by building a font from the scan; no open-source tool does. In our stack this is a white box plus a text box in Draw, or a small addition to the redaction tool (which already knows where each word is once OCR has run). The typed text will look cleaner than the scan around it. That is honest and usually acceptable.
- **Real editing at the level of a digital PDF.** Rebuild the document: Docling with Tesseract or RapidOCR for layout, tables and reading order, then HTML, then DOCX in Collabora Writer, the same "Convert to Word" path as 2.3. Do not use EasyOCR on this box: Docling's own paper puts it at "upwards of 30 seconds per page" on CPU [source: https://arxiv.org/html/2408.09869v5]. Commercial engines that do scan to Word on our own server exist (Apryse Structured Output, Solid Professional+OCR at $400,000 a year internal use [source: xlsoft price page], ABBYY FineReader Engine with no public price) and are out of proportion here.

**Two rules for scans whichever route is used:**
1. Show the original scan next to the rebuilt document, and highlight words Tesseract was unsure of (it reports a confidence per word). In a CIM or a financial statement a misread digit is the real danger, and no engine is free of it.
2. Keep the scan as the version readers see until a person has checked the rebuilt one. The rebuilt document is a new file, not a silent replacement.

"The same level as a digital PDF" is reachable for clean, typed scans of text pages. For a scanned CIM with charts, photos and tables, expect a usable Word draft with pictures cut out as images, not a twin of the original.

---

## 3. Things to check before building

1. One real CIM page with photos and charts through the 1.4 pipeline: render time, bytes, and whether PNG is still acceptable. The demo page is light.
2. `devicePixelContentBoxSize` in Safari; if missing, confirm the fallback gives pixel-exact pages at Safari's zoom steps (inferred risk).
3. A real screenshot from a 2x Mac and from Windows at 150%, traced through the dot code at the logged width.
4. Where the time goes when a PDF is opened for editing (spool wait, Collabora load, network).
5. Route A on five real PDFs: share of paragraphs that pass the line-break check.
6. The licence of Stirling's editor directory, and one question to counsel on running unmodified AGPL tools as separate services.

## 4. Sources and method

- Code read: `backend/dataroom/copies.py`, `mark.py`, `robust.py`, `editing.py`, `convert.py`, `pipeline.render_pdf`; `frontend/src/Viewer.tsx`, `api.ts`, `editors/PdfEditor.tsx`; `docs/DECISIONS.md`; `docs/research/devtools-extraction.md`, `editing.md` and the four reports in `docs/research/products/`.
- Experiments: one script timing each step of a per-request high-resolution page and checking both mark layers; LibreOffice Draw and Writer PDF import on the demo letter of intent; a paragraph-merge prototype with a line-break comparison. The scripts are in the session scratch folder, not in the repo; ask if you want them kept.
- Web claims were gathered by two research passes on 13 Nov 2026. Several vendor pages refused automated reading, so many competitor facts are snippet-level and are labelled so. Nothing about Datasite's, Ansarada's, iDeals', Digify's or Firmex's rendering pipeline could be found; anything said about them beyond the table is inference.
- No prices were guessed. Where a price is from a third party it is labelled.
