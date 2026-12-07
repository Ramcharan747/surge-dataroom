# Editing files in the browser

Research for editing Word, Excel, PowerPoint, Markdown, text and PDF files inside a room, written 12 Nov 2026 before and while building it. Licences below were read from the licence files in each project's source, not from memory. Copies are kept outside the repo in `~/Work/surge-dataroom-editing-research/`.

Who can edit: Surge staff only. Outside people never reach an editor, the editor's server or the real file; they keep seeing marked page images.

## Office: Collabora Online against ONLYOFFICE

| | Collabora Online (CODE build) | ONLYOFFICE Docs (Community) |
|---|---|---|
| Licence of the source | MPL-2.0 (`COPYING` in the online repo; LibreOffice core is MPL-2.0 too) | AGPL-3.0 (`LICENSE.txt` in DocumentServer, server and web-apps), plus Section 7 terms in every source header: keep the legal notices and logo, no trademark rights, non-code assets under CC BY-SA 4.0 |
| What the licence asks of us | Talking to it over WOPI and HTTP does not make our code MPL. Changes to its own files would have to be published; we make none. | AGPL reaches anyone using it over a network. We would have to offer its source to staff and keep its notices and branding. |
| Free build limits | Set at build time in `configure.ac`. The packaged CODE build with `home_mode` on: 20 connections, 10 open documents, no welcome or feedback pop-ups. Without `home_mode`: no hard limit, but the welcome and feedback pop-ups cannot be switched off. | 20 simultaneous connections in the Community build (vendor documentation; not checked in the source). |
| UI customisation | Full: `ui_defaults` (compact toolbar, no sidebar, no ruler), `css_variables` (our colours and font), PostMessage API to hide menu items and buttons, and because it runs on our origin we can add our own stylesheet into its frame. | Turned off in the open build: `license.js` sets `branding: false, customization: false`, so logo, colours and most of the `customization` block need the paid edition. |
| Install without Docker | Official apt repository: `coolwsd`, `code-brand` and the `collaboraoffice*` packages. One systemd service. | Debian package needs PostgreSQL or MySQL, RabbitMQ, Redis and its own nginx; it wants ports 80 or 443 for itself. Several services to run and patch. |
| Memory | Measured here: about 180 MB idle, 286 MB peak with one document open. Each open document adds a kit process, roughly 100 to 200 MB. | Vendor guidance is 4 GB RAM minimum for the server plus its database and queue (not measured). |
| Protocol | WOPI: we host the file, it calls back to us for it. | Its own callback API (also WOPI in newer builds). |
| Fidelity | LibreOffice engine. Good with .docx and .xlsx; complex PowerPoint animations and some Excel features (Power Query, slicers) do not round-trip perfectly. | OOXML-native, usually closer to Microsoft Office on .pptx and .xlsx. |

**Decision: Collabora.** The licence lets us strip and theme the UI, it installs as one service with no Docker or extra database, and it is light enough for this server. ONLYOFFICE's fidelity is a little better, but under AGPL with customisation switched off in the free build we could not make it look like ours.

## What is on the server for Collabora

- Packages from Collabora's apt repository (keyring in `/etc/apt/keyrings/collaboraonline-release-keyring.gpg`, source in `/etc/apt/sources.list.d/collaboraonline.sources`): `coolwsd`, `code-brand`, 14 `collaboraoffice*` packages. About 810 MB on disk.
- `/etc/coolwsd/coolwsd.xml` (original kept as `coolwsd.xml.orig`): listens on 127.0.0.1:9980 only, no TLS (it never leaves the machine), `service_root` `/office`, `home_mode` on, one pre-spawned document process, admin console off, update check off, at most two threads per document, documents closed after 30 minutes idle. WOPI hosts allowed: `http://127.0.0.1` only.
- `/etc/systemd/system/coolwsd.service.d/limits.conf`: MemoryHigh 1600M, MemoryMax 2G, CPUQuota 300%, TasksMax 512.
- Nothing new is exposed. The browser reaches it through our own API under `/office/` (same origin, so no tunnel, no CORS, no extra port), and only with a staff session cookie. The converter and admin paths are refused at our proxy.

## Markdown and text

| Need | Library | Licence | Why |
|---|---|---|---|
| Rich Markdown editing | TipTap 3 (on ProseMirror) with `@tiptap/markdown` | MIT | Headless: no UI of its own, so the toolbar is ours. Reads and writes Markdown directly. |
| Text and Markdown source | CodeMirror 6 | MIT | Small, fast, accessible, also headless. |
| Markdown to PDF for readers | markdown-it-py, then nh3 to clean the HTML, then Collabora to PDF | MIT, MIT | The same converter as Office, so one service makes every PDF. |

Markdown has no syntax for colour, size or underline, so those are written as `<span style="color: ...; font-size: ...">` and `<u>`, which Markdown allows. Alignment has no Markdown form at all, so the toolbar has no alignment buttons. The server keeps only colour, background colour and font size on spans and drops every other tag attribute and all scripts. Tables and other HTML are kept safely by opening such a file in the Markdown source view only.

## PDF

Rule from Ram (12 Nov): use editors that already exist, do not build our own editing tools. No open-source tool changes the words already printed in a PDF reliably (PDFs store positioned glyphs, often in subset fonts without the letters you would add). The complete editors looked at:

| Option | What it gives | Why not, or why |
|---|---|---|
| Collabora (already installed) | Its discovery lists PDF only as `view_comment`: view and comment, no editing. Converting PDF to Draw or Writer and back breaks layout and swaps fonts. | Not an editor for PDFs in this build. |
| Stirling-PDF | Many tools, including a text editor. | Parts under a commercial licence; a large Java service; its editor is woven into its whole app. |
| **Stock PDF.js viewer** (Mozilla, Apache-2.0, release 6.4.299, its "legacy" build) | The same viewer and editing toolbar as Firefox: add text, draw, highlight, add images, add a signature; zoom, find, page thumbnails. Saves standard annotations with their own appearance, which PDFium draws into the pages readers see. | **Chosen.** A complete, familiar editor with no editing code of ours: the release's legacy build (the same viewer compiled with polyfills, so browsers a few versions old run it; the modern build needs `Map.getOrInsertComputed`, which Chromium 131 lacks) is served unchanged from our origin (`frontend/public/vendor/pdfjs-6.4.299/`, without its source maps, sample PDF, debugger and scripting sandbox). We set options (no scripting, signature tool on, comment tool off, light theme) and hide Open, Print and Download, since saving is our "Save as new version". About 60 lines of ours. |

Redaction stays in our own Viewer.

## Recommendation per file type

| File | Editor | Saved as |
|---|---|---|
| .docx .xlsx .pptx, .doc .xls .ppt, .odt .ods .odp, .rtf, .csv | Collabora in a document tab | The Office file (kept encrypted as the original) and a PDF for readers |
| .md | TipTap (the editing engine) with a toolbar laid out like Google Docs: undo, redo, styles, size, bold, italic, underline, text colour, link, lists, quote, code block; a Markdown view for the raw text | The Markdown text and a PDF for readers |
| .txt | CodeMirror, a plain editor like Notepad. Collabora could open it too, but it would treat it as a Word document (fonts, pages) for a file that has none. | The text and a PDF for readers |
| .pdf | The stock PDF.js viewer and its editing toolbar | The PDF with the additions |

Every save goes through `add_version()`, so history, comments and access stay, marked copies are rebuilt and outside readers see "Updated".
