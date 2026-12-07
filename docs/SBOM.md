# Software bill of materials (SBOM)

What the data room runs on, at which version, under which licence, and why it is there. Versions are the
pins on branch `deps` (23 Nov 2026) and, for system packages, what `apt list --installed` showed on the
server the same day. Licences are the SPDX expression the package publishes on PyPI or npm, or the
Debian `copyright` file for system packages. "Via X" means it is only there because X needs it.

Run `scripts/audit_deps.sh` weekly to check this list against the advisory databases (see "Weekly audit"
at the end).

## 1. Python, the API, worker and document service (`backend/requirements.txt`)

Exported from `backend/uv.lock` with `uv export --frozen --no-hashes --no-emit-project -o requirements.txt`.
Python 3.12.3 (Ubuntu). `deploy.sh` installs this file into `/srv/dataroom/backend/.venv`.

| Package | Version | Licence | Why |
|---|---|---|---|
| annotated-doc | 0.0.7 | MIT | via fastapi |
| annotated-types | 0.8.0 | MIT | via pydantic |
| anyio | 4.16.0 | MIT | async I/O under Starlette and httpx |
| certifi | 2026.11.20 | MPL-2.0 | CA bundle for httpx |
| cffi | 2.1.1 | MIT-0 | via cryptography |
| click | 8.5.1 | BSD-3-Clause | via uvicorn |
| colorama | 0.4.6 | BSD-3-Clause | via pytest, Windows only, not installed |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause | AES-256-GCM file encryption |
| fastapi | 0.165.0 | MIT | web framework for the API |
| fonttools | 4.68.0 | MIT | font subsetting and metrics for PDF edits |
| h11 | 0.16.0 | MIT | HTTP/1.1 for uvicorn and httpx |
| httpcore | 1.0.9 | BSD-3-Clause | via httpx |
| httpx | 0.28.1 | BSD-3-Clause | calls Collabora from the API; test client |
| idna | 3.20 | BSD-3-Clause | via anyio and httpx |
| iniconfig | 2.3.1 | MIT | via pytest |
| lxml | 6.1.3 | BSD-3-Clause | XML in Office files, PDF edits, scrubbing |
| markdown-it-py | 4.3.0 | MIT | Markdown to HTML |
| mdurl | 0.1.2 | MIT | via markdown-it-py |
| nh3 | 0.3.8 | MIT | HTML sanitiser for Markdown output |
| numpy | 2.5.5 | BSD-3-Clause | watermark and image maths |
| opencv-python-headless | 5.0.0.93 | Apache-2.0 | leak-trace reader (finds the mark in photos and crops) |
| opentelemetry-api | 1.45.2 | Apache-2.0 | via fastapi |
| packaging | 26.3 | Apache-2.0 OR BSD-2-Clause | via pikepdf |
| pikepdf | 10.18.2 | MPL-2.0 | validates, repairs and cleans PDFs (qpdf) |
| pillow | 13.0.0 | MIT-CMU (HPND) | images, page bitmaps, watermark |
| pluggy | 1.7.0 | MIT | via pytest |
| psycopg | 3.3.9 | LGPL-3.0-only | PostgreSQL driver |
| psycopg-binary | 3.3.9 | LGPL-3.0-only (bundles libpq, PostgreSQL licence) | compiled driver core |
| psycopg-pool | 3.3.3 | LGPL-3.0-only | connection pools |
| pycparser | 3.12 | BSD-3-Clause | via cffi |
| pydantic | 2.14.4 | MIT | request and response validation |
| pydantic-core | 2.50.5 | MIT | via pydantic |
| pygments | 2.21.0 | BSD-2-Clause | via pytest |
| pypdfium2 | 5.15.2 | BSD-3-Clause AND Apache-2.0 (PDFium) | renders PDF pages, character boxes for compare and search |
| pytest | 9.2.0 | MIT | tests (installed on the server by deploy) |
| python-multipart | 0.0.34 | Apache-2.0 | parses file uploads |
| starlette | 1.10.0 | BSD-3-Clause | HTTP layer under FastAPI |
| typing-extensions | 4.16.0 | PSF-2.0 | typing backports |
| typing-inspection | 0.4.5 | MIT | via pydantic |
| tzdata | 2026.6 | Apache-2.0 | via psycopg, Windows only, not installed |
| uharfbuzz | 0.57.0 | Apache-2.0 | text shaping for PDF edits |
| uvicorn | 0.54.0 | BSD-3-Clause | ASGI server running the API |
| websockets | 17.4 | BSD-3-Clause | Collabora editor proxy |
| pip | 26.3 | MIT | installer; pinned in `scripts/deploy.sh` because the venv's own pip (24.0, from `python3.12-venv`) carries six advisories |

Licence notes: psycopg is LGPL-3.0, used unmodified as a library, which the LGPL allows without opening our
code. Everything else in this section is permissive (MIT, BSD, Apache-2.0, MPL-2.0, HPND).

## 2. Python, the robust watermark layer (`backend/requirements-mark.txt`)

Installed by `deploy.sh` from the PyTorch CPU index.

| Package | Version | Licence | Why |
|---|---|---|---|
| torch | 2.15.0+cpu | BSD-3-Clause | robust watermark layer |
| torchvision | 0.29.2+cpu | BSD-3-Clause | robust watermark layer |
| trustmark | 0.9.2 | MIT | robust watermark layer |

Pulled in by trustmark and torch and not pinned by us (installed set on the server, 23 Nov): aiohttp 3.14.5,
aiohappyeyeballs 2.7.1, aiosignal 1.4.0, einops 0.8.2, filelock 4.2.10, frozenlist 1.8.0, fsspec 2026.9.0,
Jinja2 3.1.6, lightning 2.6.6, lightning-utilities 0.15.3, MarkupSafe 3.0.4, mpmath 1.3.0, multidict 7.2.1,
networkx 3.7, omegaconf 2.4.0, propcache 0.5.4, pytorch-lightning 2.6.6, PyYAML 6.0.3, setuptools 84.2.1,
six 1.17.0, sympy 1.14.0, torchmetrics 1.9.0, tqdm 4.70.1, yarl 1.25.1. All permissive (MIT, BSD, Apache-2.0,
PSF, MPL-2.0 for parts of tqdm). None has a known vulnerability. The audit script checks them through the
live venv's installed set.

## 3. Python, optional OCR engine (`backend/requirements-ocr.txt`, not installed)

Installing it makes the document service use OCRmyPDF 17 instead of Ubuntu's 15.2. `deploy.sh` does not
install it.

| Package | Version | Licence | Why |
|---|---|---|---|
| ocrmypdf | 17.14.2 | MPL-2.0 | via ocrmypdf 17 |
| attrs | 26.1.0 | MIT | via ocrmypdf 17 |
| charset-normalizer | 3.5.3 | MIT | via ocrmypdf 17 |
| fonttools | 4.68.0 | MIT | font subsetting and metrics for PDF edits |
| fpdf2 | 2.9.0 | LGPL-3.0-only | via ocrmypdf 17 |
| img2pdf | 0.6.3 | LGPL-3.0-or-later | via ocrmypdf 17 |
| jsonschema | 4.26.0 | MIT | via ocrmypdf 17 |
| jsonschema-specifications | 2025.9.1 | MIT | via ocrmypdf 17 |
| pdfminer.six | 20260107 | MIT | via ocrmypdf 17 |
| referencing | 0.37.0 | MIT | via ocrmypdf 17 |
| rich | 15.0.0 | MIT | via ocrmypdf 17 |
| rpds-py | 2026.9.1 | MIT | via ocrmypdf 17 |
| uharfbuzz | 0.57.0 | Apache-2.0 | text shaping for PDF edits |

## 4. JavaScript, the web app (`frontend/package.json`, `frontend/package-lock.json`)

All direct dependencies are pinned to exact versions; the lock file pins the rest. 86 packages ship in the
browser bundle, 112 are build tools only. Of the 198 in the lock: 189 MIT, 5 ISC, 2 Apache-2.0,
1 BSD-3-Clause, 1 CC-BY-4.0 (caniuse-lite, browser-support data used at build time only).

| Package | Version | Licence | Why |
|---|---|---|---|
| react, react-dom | 18.3.1 | MIT | the web app |
| @tiptap/react, @tiptap/pm, @tiptap/starter-kit | 3.35.0 | MIT | Markdown editor (ProseMirror) |
| @tiptap/markdown, @tiptap/extension-text-style, @tiptap/extension-underline | 3.35.0 | MIT | Markdown editor features; @tiptap/markdown brings marked 17.0.6 (MIT) |
| codemirror | 6.0.2 | MIT | plain-text editor and the Markdown source view |
| @codemirror/lang-markdown | 6.5.2 | MIT | Markdown syntax in CodeMirror |
| @types/react, @types/react-dom | 18.3.31, 18.3.7 | MIT | type definitions (build only) |
| vite | 6.4.6 | MIT | build tool (brings esbuild 0.25.12 and rollup 4.68.2, MIT); the dev server is never run on the server |
| @vitejs/plugin-react | 4.7.0 | MIT | JSX in the build |
| typescript | 5.9.3 | Apache-2.0 | type check in `npm run build` |

## 5. Vendored code (`frontend/public/vendor/`)

| Component | Version | Licence | Why |
|---|---|---|---|
| PDF.js viewer, legacy build | 6.4.299 | Apache-2.0 | the "Fill in and sign" PDF editor |

Checked 23 Nov 2026: every one of the 402 files is byte-identical to the same path in Mozilla's release
`pdfjs-6.4.299-legacy-dist.zip` (GitHub release v6.4.299). We leave out 8 files: the source maps, the
debugger, the sample PDF, and `pdf.sandbox.mjs`, so PDF JavaScript cannot run in the viewer. No advisory
exists for 6.4.299. To update: download the legacy dist zip of the new release, copy `build/pdf.mjs`,
`build/pdf.worker.mjs`, `web/` without `debugger.*`, the sample PDF and the maps, rename the folder, and change
`VIEWER` in `frontend/src/editors/PdfEditor.tsx`.

## 6. System packages on the server (Ubuntu 24.04.5 LTS)

Installed with apt; Ubuntu security updates arrive through unattended-upgrades (origins noble and
noble-security). Collabora comes from Collabora's CODE apt repository, Node.js from NodeSource.

| Component | Package and version | Licence | Why |
|---|---|---|---|
| Collabora Online (CODE) | coolwsd 26.04.6.2-1, collaboraoffice 26.04.6-2 | MPL-2.0 | editing Office files, PDF editing as drawings |
| LibreOffice headless | libreoffice-core 4:24.2.7-0ubuntu0.24.04.7 (writer, calc, impress, draw, nogui) | MPL-2.0 | Office uploads to PDF, in the sandboxed document service |
| Poppler | libpoppler134 24.02.0-1ubuntu9.11 | GPL-2.0-or-later | pulled in by LibreOffice's PDF import; we do not call it |
| PDFium | bundled in pypdfium2 5.15.2 (PDFium 159.0.8149.0) | BSD-3-Clause / Apache-2.0 | page rendering; updates come with pypdfium2, not apt |
| qpdf | qpdf, libqpdf29t64 11.9.0-1.1ubuntu0.1 | Apache-2.0 | pikepdf wheel bundles its own qpdf; the apt package is for OCRmyPDF 15 |
| ClamAV | clamav, clamav-daemon, libclamav12 1.5.4+dfsg-0ubuntu0.24.04.1 | GPL-2.0 | virus scan of uploads, used over a socket |
| Tesseract | tesseract-ocr, libtesseract5 5.3.4-1build5; tesseract-ocr-eng 1:4.1.0-2 | Apache-2.0 | OCR of scans and of leaked photos |
| Leptonica | liblept5 1.82.0-3build4 | BSD-2-Clause | via Tesseract |
| OCRmyPDF | ocrmypdf 15.2.0+dfsg1-1 | MPL-2.0 | text layer for scanned PDFs |
| OCRmyPDF 15's Python libraries | python3-pdfminer 20221105+dfsg-1, python3-pikepdf 8.7.1+dfsg-2build2, python3-pil 10.2.0-1ubuntu1.5, python3-img2pdf 0.5.1-1, python3-reportlab 4.1.0-4, python3-lxml 5.2.1-1ubuntu0.2 | MIT, MPL-2.0, HPND, LGPL-3.0, BSD-3-Clause, BSD-3-Clause | via the apt `ocrmypdf`; python3-pdfminer carries CVE-2025-64512 and CVE-2025-70559 (see section 7) |
| Ghostscript | ghostscript, libgs10 10.02.1~dfsg1-0ubuntu7.10 | AGPL-3.0 | via OCRmyPDF 15, run unmodified as a separate program |
| PostgreSQL | postgresql-16 16.15-0ubuntu0.24.04.1, postgresql-16-rum 1.3.13-2 | PostgreSQL | the database (cluster `16/dataroom`, port 5433) and ranked search |
| libpq | libpq5 16.15-0ubuntu0.24.04.1 | PostgreSQL | client library (psycopg-binary bundles its own) |
| Node.js | nodejs 22.23.5-1nodesource1 | MIT | builds the web app at deploy time only |
| Python | python3.12 3.12.3-1ubuntu0.17, python3.12-venv | PSF-2.0 | the backend runtime |
| nginx | nginx 1.24.0-2ubuntu7.21 | BSD-2-Clause | TLS and reverse proxy |
| OpenSSL | openssl, libssl3t64 3.0.13-0ubuntu3.16 | Apache-2.0 | TLS for nginx and Python |
| Image and XML libraries | libjpeg-turbo8 2.1.5-2ubuntu2, libpng16-16t64 1.6.43-5ubuntu0.7, libtiff6 4.5.1+git230720-4ubuntu2.5, libfreetype6 2.13.2+dfsg-1ubuntu0.2, libxml2 2.9.14+dfsg-1.3ubuntu3.10 | IJG/BSD, libpng, libtiff, FTL/GPL-2.0, MIT | used by LibreOffice, Tesseract and Ghostscript (the Python wheels bundle their own copies) |

State on 23 Nov 2026: `apt list --upgradable` lists only the kernel (linux-virtual, linux-image-virtual,
linux-headers 6.8.0-151); the OS and Collabora updates were applied that morning. The server still runs
kernel 6.8.0-147 and `/var/run/reboot-required` names linux-image-6.8.0-149, linux-base and libc6, so a
reboot is pending; after it, needrestart's list of services on the old libc (both PostgreSQL clusters,
clamav-daemon, ssh and others) clears too.

## 7. Advisory status after the 23 Nov 2026 upgrade

| Where | Before | After |
|---|---|---|
| Python pins (all three files) | 0 known vulnerabilities | 0 |
| Live venv | pip 24.0: 6 advisories (CVE-2025-8869, CVE-2026-1703, CVE-2026-3219, CVE-2026-6357, CVE-2026-8643, CVE-2026-13346) | closed by pip 26.3 at the next deploy |
| npm (npm audit and osv-scanner) | vite 5.4.21 and esbuild 0.21.5: 9 advisories, all in the development server | 0 |
| PDF.js 6.4.299 | 0 | 0 |
| System packages | see section 6 | kernel reboot pending |
| OCRmyPDF 15 (apt) | python3-pdfminer 20221105: CVE-2025-64512, CVE-2025-70559 (pickle loading from the CMap path; needs an attacker-placed file on disk) | open: Ubuntu has not patched it in noble (package from universe). Closed by installing `requirements-ocr.txt` (OCRmyPDF 17.14.2 with pdfminer.six 20260107), which the document service then prefers on its own |

## Weekly audit (`scripts/audit_deps.sh`)

Read-only. It installs nothing into the app, changes no package and opens no database connection. It needs
`python3`, `npm` and network access to PyPI, npm and osv.dev; `osv-scanner` is used if present. If pip-audit
is not on the PATH it puts its own copy (pip-audit 2.10.1) in `~/.cache/vdr-audit-tools`, never in the app's
venv.

Run it on the server from the repo root:

    cd /srv/dataroom && scripts/audit_deps.sh > /tmp/vdr-audit.txt; echo $?

or from a laptop checkout, reading the server over ssh:

    VDR_SSH=<user>@<your-server> scripts/audit_deps.sh

Exit status: 0 nothing found, 1 something to read, 2 a check could not run (network, missing tool). The raw
outputs go to a new folder under `$TMPDIR` (or `AUDIT_OUT`); its path is printed at the end.

How to read each section:

- **Python, pinned requirement files**: advisories against the versions we pin. A finding here means: bump the
  pin in `backend/uv.lock` (`uv lock --upgrade-package NAME`), re-export `requirements.txt`, run the suite.
- **Python, live venv**: advisories against what is really installed. "drift from pins" lists packages whose
  installed version differs from the pin; on the day a branch with new pins is merged and not yet deployed,
  that is expected. After a deploy it should say "none".
- **Python, pins behind PyPI**: not a vulnerability. Our rule is to upgrade anything more than one minor
  behind, after reading its changelog; patch releases go in with the next dependency pass.
- **JavaScript**: `npm audit` against the lock file, then what is behind. Advisories marked "(dev)" in
  osv-scanner affect only build tools or the Vite development server, which never runs on the server.
- **Vendored code**: the PDF.js release we ship, the latest one, and any advisory for ours.
- **System packages**: installed versions of what the app calls, what apt can upgrade, when the apt lists were
  last refreshed (older than two days means unattended-upgrades is not running), whether a reboot is
  pending, the PDFium inside pypdfium2, and the date of the virus signatures (older than two days means
  freshclam is stuck). Kernel lines alone do not count as findings; they need a planned reboot.
