# Open-source options for heavy data-room features

Prepared 2026-11-12. Scope: the ten categories in the brief. Features already built (per-viewer watermarks, leak tracing, burned-in redaction, Collabora editing, PDF.js annotation, conversion, Q&A comments, activity log, folder permissions, marked downloads, alerts, name search) are excluded.

Stack constraint: fully self-hosted. No document may be sent to a third-party API, so hosted OCR, signing, classification, speech, translation and LLM services are excluded.

## How to read this report

- Stars, last release and licence come from the GitHub REST API (`gh api repos/<owner>/<repo>` and `.../releases/latest`), read 2026-11-12. "Last release" is GitHub's latest release object. "no release" means the API returned 404 for it.
- "NOASSERTION" is GitHub's label when it cannot classify a licence. Where that appears we read the LICENSE file (URL given) and say what it says.
- Facts from READMEs, docs, model cards and standards were read in a research pass on 2026-11-12. The source URL sits next to each claim.
- (inferred) marks our reasoning. "not found" means no source we read states the fact.
- Not gathered: CVE histories, issue activity, and CPU or memory measurements on our own VPS. Vendor-published numbers are labelled self-reported. None of them are independent.
- Effort figures in section 1 are planning estimates (inferred). Replace them after the benchmarks in section 5.

## 1. Ranked shortlist: what to build first

| Rank | Build | Candidate projects (GitHub) | Licence stance | Rough effort (inferred) | Why this position |
|---|---|---|---|---|---|
| 1 | Upload gate: structure check, active-content removal, malware scan, quarantine | ClamAV (https://github.com/Cisco-Talos/clamav), qpdf (https://github.com/qpdf/qpdf), pikepdf (https://github.com/pikepdf/pikepdf) | ClamAV GPL-2.0 (run as a daemon); qpdf Apache-2.0; pikepdf MPL-2.0 | 2 to 3 weeks | Every later step (search, OCR, conversion) parses untrusted bytes, so this comes first. ClamAV needs 3 to 4 GiB RAM, so a separate scan host may be needed (see 3.4). |
| 2 | Permission-aware full-text search inside documents | PostgreSQL full-text search and pg_trgm (https://www.postgresql.org/docs/16/textsearch-indexes.html, https://www.postgresql.org/docs/16/pgtrgm.html), pypdfium2 for text (https://github.com/pypdfium2-team/pypdfium2) | PostgreSQL License; pypdfium2 bundles Apache-2.0, BSD-3-Clause and other licences (see 3.2) | 3 to 4 weeks | Closes the largest gap (name-only search) with no new service. Access control is the row-level security policy on the chunk table, which the stack already uses. |
| 3 | OCR text layer for scanned PDFs | OCRmyPDF (https://github.com/ocrmypdf/OCRmyPDF) on Tesseract (https://github.com/tesseract-ocr/tesseract); Ghostscript as an external program | OCRmyPDF MPL-2.0; Tesseract Apache-2.0; Ghostscript AGPL-3.0 per its LICENSE file, which also notes other open-source licences for some directories (https://github.com/ArtifexSoftware/ghostpdl/blob/master/LICENSE) | 2 weeks plus CPU benchmark | Scanned statements are invisible to search today. OCR output feeds item 2. Runs on CPU. |
| 4 | Protected spreadsheet view | LibreOffice headless render to PDF (already in the stack), then the existing page pipeline | Already in use | 1 to 2 weeks | The browser receives page images only, so workbook bytes stay on the server (inferred). Reuses the watermark and trace code. |
| 5 | Version comparison (redline) | pdfplumber (https://github.com/jsvine/pdfplumber); python-redlines for DOCX (https://github.com/JSv4/Python-Redlines) | pdfplumber MIT; python-redlines MIT | 2 to 3 weeks | Deal teams review revised drafts. Digital PDFs first; scanned PDFs only after item 3. |
| 6 | NDA and click-through acceptance record | Build in-house first. Documenso (https://github.com/documenso/documenso) only if counterparties need signed PDFs with a certificate | Documenso AGPL-3.0 (unmodified service carries no section 13 duty, see section 2) | In-house about 1 week; Documenso service 2 to 3 weeks | A click-through needs an audit record, not a full e-signature product. Legal validity depends on jurisdiction (counsel question). |
| 7 | Duplicate detection and file-type checks | SHA-256 (standard library), datasketch (https://github.com/ekzhu/datasketch), python-magic (https://github.com/ahupp/python-magic) or Magika (https://github.com/google/magika), imagehash (https://github.com/JohannesBuchner/imagehash) | MIT; MIT or Apache-2.0; Apache-2.0; BSD-2-Clause | 1 to 2 weeks | Cheap and in-process. Matches must be scoped per room so a duplicate hit never reveals a document the viewer cannot see (see 3.8). |
| 8 | Metadata scrubbing and hidden-content checks | pikepdf (metadata), ExifTool (https://github.com/exiftool/exiftool mirror), mat2 (https://github.com/jvoisin/mat2) as a second opinion, custom OOXML checks | pikepdf MPL-2.0; ExifTool mirror GPL-3.0 (project licence statement to check); mat2 LGPL-3.0 | 1 to 2 weeks | Leaks through metadata, comments and tracked changes are common in deal rooms (inferred). Cheap and high value. |
| 9 | PII detection to suggest redactions | Presidio (https://github.com/data-privacy-stack/presidio, formerly microsoft/presidio) | MIT | About 2 weeks | Suggests boxes for the existing burned-in redaction. A human approves every box. |
| 10 | Transcripts for management presentation audio | faster-whisper (https://github.com/SYSTRAN/faster-whisper), or whisper.cpp (https://github.com/ggml-org/whisper.cpp) | MIT; MIT | 1 to 2 weeks | faster-whisper publishes the only CPU timing in this set (see 3.9). Run as a queued job, not live. |
| 11 | Video with segment-level access control | ffmpeg in an LGPL build (https://ffmpeg.org/legal.html), hls.js (https://github.com/video-dev/hls.js) player | LGPL-2.1 or later build; hls.js Apache-2.0 | 3 to 4 weeks | Per-viewer burned-in overlays need a per-viewer encode, which is expensive without a GPU (inferred). Deterrence only, not DRM. |
| 12 | Table extraction for financial statements | Docling (https://github.com/docling-project/docling) | MIT | 1 to 2 weeks to evaluate | Table quality on our own statements is unknown. Evaluate before committing. |
| 13 | Local AI Q&A over the room | llama.cpp (https://github.com/ggml-org/llama.cpp), BGE-small-en-v1.5 (https://huggingface.co/BAAI/bge-small-en-v1.5), Qwen3-1.7B GGUF (https://huggingface.co/Qwen/Qwen3-1.7B-GGUF) | MIT; MIT; Apache-2.0 | 4 to 6 weeks, gated on a VPS benchmark | No open-source framework we reviewed enforces document permissions in a way we would rely on (section 3.3). CPU latency is unmeasured. Build last. |

## 2. Licence rules for our deployment

- AGPL-3.0, section 13. The text says: "if you modify the Program, your modified version must prominently offer all users interacting with it remotely through a computer network" the source. Source: AGPL-3.0 text at https://www.gnu.org/licenses/agpl-3.0.html (copy checked in the LICENSE file of https://github.com/OpenSignLabs/OpenSign). (inferred) Running an unmodified AGPL program creates no section 13 duty. Modifying it, and letting bidders or sell-side advisers use the modified version, does. Rule: use AGPL tools unmodified behind an API, or get counsel sign-off before patching them.
- GPL-2.0 and GPL-3.0 (ClamAV, diff-pdf, peepdf, paperless-ngx, ExifTool mirror, OpenKM). GPL-3.0 defines conveying and states: "Mere interaction with a user through a computer network, with no transfer of a copy, is not conveying" (GPL-3.0 text, copy in https://github.com/exiftool/exiftool/blob/master/LICENSE). (inferred) Internal daemons that nobody receives a copy of should not trigger copyleft. Counsel should confirm this applies to GPL-2.0 too, and before any VPS image is shared with a buyer or client.
- AGPL-3.0 tools we would only use as separate programs: Ghostscript (https://github.com/ArtifexSoftware/ghostpdl), needed by OCRmyPDF; Dangerzone (https://github.com/freedomofpress/dangerzone); MuPDF (https://github.com/ArtifexSoftware/mupdf); PyMuPDF (https://github.com/pymupdf/PyMuPDF, dual AGPL-3.0 or commercial).
- MPL-2.0 (OCRmyPDF, pikepdf, Collabora Online at https://github.com/CollaboraOnline/online, COPYING file): file-level copyleft. (inferred) Unmodified use internally needs no source release.
- LGPL-3.0 (mat2; the pypdfium2 LICENSES folder also lists LGPL-3.0-or-later, see section 3.5). Use as a library without modification (inferred), and check which component carries the LGPL entry before bundling.
- Apache-2.0, MIT and BSD: notice obligations only (inferred).
- Model weights carry separate licences. Surya and Marker weights use a modified OpenRAIL-M licence that restricts commercial use above funding or revenue thresholds, per their READMEs (https://github.com/datalab-to/surya, https://github.com/datalab-to/marker). The Llama 3.2 Community License has a monthly-user clause (https://huggingface.co/meta-llama/Llama-3.2-3B-Instruct, research pass). Gemma uses its own terms (https://ai.google.dev/gemma/terms). Qwen2.5-3B-Instruct is tagged qwen-research, not Apache (https://huggingface.co/Qwen/Qwen2.5-3B-Instruct, research pass). Qwen3 GGUF models are Apache-2.0 (model cards in 3.3).
- Repository-level flags: MinerU's LICENSE.md is a custom licence based on Apache-2.0 with additional terms (https://github.com/opendatalab/MinerU/blob/master/LICENSE.md). Bento4 has no LICENSE file in its repository (https://github.com/axiomatic-systems/Bento4). Papermark's LICENSE file says portions are licensed differently (https://github.com/papermark/papermark/blob/main/LICENSE). Didier Stevens Suite has no licence file (https://github.com/DidierStevens/DidierStevensSuite).

## 3. Category findings

### 3.1 OCR and PDF conversion (categories 1a and 1b)

Table: OCR (1a)

| Project | GitHub | Stars | Last release | Licence | Language | CPU and RAM | Maturity | How it plugs in | Verdict |
|---|---|---|---|---|---|---|---|---|---|
| OCRmyPDF | https://github.com/ocrmypdf/OCRmyPDF | 35,305 | v17.14.1 (2026-11-09) | MPL-2.0 | Python | Uses all cores by default; RAM not found | Active (pushed 2026-11-09) | Worker that calls Tesseract and Ghostscript; sandboxed like the conversion service | Adopt as the orchestrator |
| Tesseract | https://github.com/tesseract-ocr/tesseract | 77,485 | 5.5.4 (2026-10-28) | Apache-2.0 | C++ | Benchmark page times one image on a named laptop; units not stated (https://tesseract-ocr.github.io/tessdoc/Benchmarks.html) | Active | Engine under OCRmyPDF; traineddata installed offline | Adopt as the engine; benchmark tessdata_fast against tessdata_best |
| docTR | https://github.com/mindee/doctr | 6,430 | v1.1.0 (2026-08-21) | Apache-2.0 | Python | CPU-only use not stated; Docker images use CUDA 12.2 (README) | Active | Python worker; PyTorch | Evaluate only for its layout and table models |
| PaddleOCR | https://github.com/PaddlePaddle/PaddleOCR | 92,633 | v3.7.0 (2026-06-11) | Apache-2.0 | Python | Claims a CPU speedup for PP-OCRv6 without naming hardware or baseline (README) | Active (pushed 2026-09-16) | Separate Python service | Evaluate for tables after an offline weight-caching test |
| Surya | https://github.com/datalab-to/surya | 21,592 | v0.23.0 (2026-10-29) | Code Apache-2.0; weights OpenRAIL-M with commercial limits | Python | Self-reported 0.190 pages/s on an M4 Max and 4.52 pages/s on an H100 (README) | Active | Separate inference server | Avoid until the weights licence is cleared; too slow on CPU to justify (inferred) |
| EasyOCR | https://github.com/JaidedAI/EasyOCR | 30,140 | v1.7.2 (2024-09-24) | Apache-2.0 | Python | GPU default; `gpu=False` for CPU; weights download on first use (README) | Last push 2025-12-05 | Library, images only, no PDF input | Avoid as primary engine |

Table: PDF to editable document (1b)

| Project | GitHub | Stars | Last release | Licence | Language | CPU and RAM | Maturity | How it plugs in | Verdict |
|---|---|---|---|---|---|---|---|---|---|
| Docling | https://github.com/docling-project/docling | 70,498 | v2.150.0 (2026-11-10) | MIT | Python | No CPU figures published; air-gapped use claimed (README) | Active | Python worker | Evaluate first; pypdfium2 backend and no PyMuPDF in pyproject |
| Marker | https://github.com/datalab-to/marker | 40,886 | v2.2.0 (2026-11-12) | Code Apache-2.0; weights OpenRAIL-M | Python | Self-reported 23.6 pages/s (fast) and 57.0 pages/s (no_ocr), hardware unnamed (README) | Active | In-process fast mode | Evaluate fast mode only; the pyproject lists LLM SDKs as dependencies (research pass), so keep them disabled |
| MinerU | https://github.com/opendatalab/MinerU | 83,572 | mineru-4.2.1-released (2026-11-11) | Custom, Apache-2.0 based (LICENSE.md) | Python | ONNX "basic" about 2 GB RAM, "standard" about 8 GB, CPU (agent guide in README) | Active | CLI or SDK in worker | Legal review first; see the README note in 3.1 |
| Unstructured | https://github.com/Unstructured-IO/unstructured | 15,726 | 0.27.37 (2026-11-06) | Apache-2.0 | Python | tesseract and poppler needed for PDFs (README) | Active | Library | Avoid; analytics on by default unless disabled (README) |
| pdf2docx | https://github.com/ArtifexSoftware/pdf2docx (formerly dothinking/pdf2docx) | 3,551 | v0.5.13 (2026-05-01) | MIT | Python | Not found | Last push 2026-05-01 | Library | Avoid: requirements pin PyMuPDF>=1.26.7 (https://github.com/ArtifexSoftware/pdf2docx/blob/main/requirements.txt), which is AGPL-3.0 or commercial |
| Stirling-PDF | https://github.com/Stirling-Tools/Stirling-PDF | 96,433 | v3.3.0 (2026-11-05) | MIT at root; other directories under separate terms (LICENSE, research pass) | Java, TypeScript | Not found | Active | Docker web service | Avoid as a dependency: split licensing and an unnamed OCR engine |
| Table Transformer | https://github.com/microsoft/table-transformer | 2,947 | v1.0.0 (2023-02-17) | MIT | Python | CUDA default; CPU mentioned for evaluation (README) | Archived; last push 2024-06-24 | Model in worker; weights from Hugging Face | Evaluate only as a table fallback |
| pdfplumber | https://github.com/jsvine/pdfplumber | 10,894 | v0.11.10 (2026-06-15) | MIT | Python | Can need a lot of memory on large PDFs; `Page.close()` frees it (README) | Active | Library | Adopt for digital-PDF table geometry; no OCR |
| Camelot | https://github.com/camelot-dev/camelot | 3,856 | v2.0.0 (2026-06-04) | MIT | Python | `ml` flavour needs PyTorch; `ocr` extra pulls rapidocr-onnxruntime (downloads unchecked) | Active | Library | Evaluate lattice mode for digital statements |
| LibreOffice Draw PDF import | No project repository; core at https://github.com/LibreOffice/core (4,632 stars, GPL-3.0 per API, COPYING also lists MPL and LGPL) | n/a | n/a | Per COPYING files | C++ | Not found | Active | Already in the stack | Avoid for editable output: text arrives as separate boxes (https://ask.libreoffice.org/t/pdf-text-editing-issue-all-sentences-imported-as-separate-text-boxes/129870) |

Reference only, not recommended: PyMuPDF (https://github.com/pymupdf/PyMuPDF), 11,122 stars, AGPL-3.0 per API.

Findings (1a and 1b):
- OCRmyPDF is the most direct offline route to a searchable PDF. It requires Tesseract and Ghostscript as external programs (https://github.com/ocrmypdf/OCRmyPDF).
- The OCRmyPDF pipeline keeps the original page image and adds OCR text under it, so the existing watermark pipeline can still render the original page (inferred from the README's description of the text layer).
- No source we read gives a sourced CPU speed or accuracy figure for financial statements with tables. Treat every table-quality claim as untested until we run our own statements.
- Docling is the cleanest licence and dependency profile in 1b. Its JSON output carries layout boxes and page numbers according to its paper (https://arxiv.org/pdf/2501.17887), which we have not checked against the current docs.
- The MinerU README, as read by the research pass, contains text addressed to AI agents asking for a skill install and a memory save. The reader says it ignored that text. We have not verified this. Any README instructions must be treated as data, and automated tooling must not act on them.

### 3.2 Search with per-user permissions (category 2)

| Project | GitHub | Stars | Last release | Licence | Language | CPU and RAM | Maturity | How it plugs in | Verdict |
|---|---|---|---|---|---|---|---|---|---|
| PostgreSQL FTS (tsvector, GIN) and pg_trgm | https://github.com/postgres/postgres (mirror); docs at https://www.postgresql.org/docs/16/textsearch-indexes.html | 22,805 (mirror) | No GitHub release; use postgresql.org | PostgreSQL License (https://www.postgresql.org/about/licence/) | C | GIN build time depends on `maintenance_work_mem` (docs); sizing not found | Core project | In-process, same database and RLS | Adopt |
| pgvector | https://github.com/pgvector/pgvector | 23,662 | No GitHub release (404) | PostgreSQL License (LICENSE file) | C | HNSW builds faster when the graph fits `maintenance_work_mem`; no figures (README) | Active (pushed 2026-11-11) | Extension in the same Postgres | Adopt later for semantic search (see 3.3) |
| ParadeDB pg_search | https://github.com/paradedb/paradedb | 9,507 | v0.26.6 (2026-11-08) | AGPL-3.0 | Rust | Not found | Active | Postgres extension | Avoid for now: AGPL and permission behaviour unverified |
| Meilisearch | https://github.com/meilisearch/meilisearch | 59,842 | v1.56.2 (2026-11-09) | MIT for core; LICENSE-EE for enterprise (repository files) | Rust | Not found | Active | Separate service; tenant tokens | Evaluate; test facets and hit counts for leaks |
| Typesense | https://github.com/typesense/typesense | 27,119 | v30.2 (2026-04-19) | GPL-3.0 | C++ | Not found | Active | Separate service; scoped keys | Evaluate; GPL and curated-hit behaviour need care |
| OpenSearch | https://github.com/opensearch-project/OpenSearch | 14,002 | 3.9.0 (2026-09-29) | Apache-2.0 | Java | JVM cluster, heavy (inferred) | Active | Separate cluster; document-level security | Evaluate only if we accept a JVM cluster |
| Elasticsearch | https://github.com/elastic/elasticsearch | 78,670 | v9.5.6 (2026-11-02) | Three options: AGPL-3.0, SSPL or Elastic License 2.0 (https://github.com/elastic/elasticsearch/blob/main/LICENSE.txt) | Java | Not found | Active | Separate cluster | Avoid: licence options and count leakage (below) |
| Apache Tika | https://github.com/apache/tika | 4,145 | No GitHub release (404) | Apache-2.0 | Java | Not found; runs crash-isolated forked parsers (README) | Active | tika-server as a sandboxed service bound to localhost (https://github.com/apache/tika-docker) | Evaluate for extraction only; pypdfium2 may cover PDF text (inferred) |
| Manticore Search | https://github.com/manticoresoftware/manticoresearch | 12,084 | release-29.9.0 (2026-09-11) | GPL-3.0 | C++ | Not found | Active | Separate service | Avoid for permission filtering; no row-level filter documented (research pass) |

Findings:
- Row-level security needs care. Table owners and roles with BYPASSRLS skip RLS unless the table has FORCE ROW LEVEL SECURITY (https://www.postgresql.org/docs/16/ddl-rowsecurity.html). Our chunk tables should be forced, and the application role must not own them (inferred).
- Full-text snippets must be escaped before rendering. The `ts_headline` output is not safe to place on a web page without sanitising (https://www.postgresql.org/docs/16/textsearch-controls.html).
- pgvector applies the filter after an approximate index scan: "With approximate indexes, filtering is applied after the index is scanned" (https://github.com/pgvector/pgvector). A narrow viewer may get few results. Read the iterative-scan options in that README before tuning (inferred on approach).
- Engines that enforce permissions inside the engine: Meilisearch tenant tokens apply search rules to every request (https://www.meilisearch.com/docs/learn/security/multitenancy_tenant_tokens), Typesense scoped keys embed `filter_by` (https://typesense.org/docs/latest/api/api-keys.html), OpenSearch document-level security restricts reads per role (https://docs.opensearch.org/latest/security/access-control/document-level-security/).
- Count leakage: Elasticsearch documents that do not match a role query "are never returned", but a restricted user "could still ... count how many inaccessible documents contain a given term" (https://www.elastic.co/docs/deploy-manage/users-roles/cluster-or-deployment-auth/controlling-access-at-document-field-level). Facets, hit counts and autocomplete need the same filter as results (inferred).
- Recommendation (inferred): one policy engine, Postgres RLS, for the chunk table. Add a separate engine only if a measured Postgres latency problem appears.

### 3.3 Local AI Q&A (category 8)

Embedding models (no GitHub stars apply; model cards cited)
- BGE-small-en-v1.5, MIT, 33.4M parameters, 384 dimensions, 512 tokens (https://huggingface.co/BAAI/bge-small-en-v1.5). CPU throughput not found on the card.
- BGE-M3, MIT, 1024 dimensions, 8192 tokens, dense, sparse and multi-vector (https://huggingface.co/BAAI/bge-m3). Parameter count not stated on the card. CPU cost not found.
- E5-small-v2, MIT, 33.4M parameters, 384 dimensions; needs "query:" and "passage:" prefixes (https://huggingface.co/intfloat/e5-small-v2).
- all-MiniLM-L6-v2, Apache-2.0, 22.7M parameters, input truncated at 256 word pieces (https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2).
- nomic-embed-text-v1.5, Apache-2.0, 8192 context, Matryoshka dimensions, task prefix required (https://huggingface.co/nomic-ai/nomic-embed-text-v1.5).

Runtimes and frameworks

| Project | GitHub | Stars | Last release | Licence | Language | CPU and RAM | Maturity | How it plugs in | Verdict |
|---|---|---|---|---|---|---|---|---|---|
| llama.cpp | https://github.com/ggml-org/llama.cpp | 134,416 | v0.9.0 (2026-11-04) | MIT | C++ | CPU kernels for AVX2, AVX512, AMX and NEON; 1.5 to 8 bit quantisation (README); memory not stated | Active | `llama-server` as a systemd service on localhost, own user, models loaded from sandboxed storage | Adopt as the single offline runtime |
| fastembed | https://github.com/qdrant/fastembed | 3,294 | v0.9.1 (2026-10-24) | Apache-2.0 | Python | ONNX Runtime, no GPU; model downloads on first use (README) | Active | In-process in the worker; pre-stage weights | Evaluate as a Python embedding path |
| ONNX Runtime | https://github.com/microsoft/onnxruntime | 22,295 | v1.31.1 (2026-10-26) | MIT | C++ | CPU provider not described on the page read | Active | Dependency | Avoid as a direct dependency unless fastembed needs it |
| sentence-transformers | https://github.com/huggingface/sentence-transformers (formerly UKPLab) | 19,281 | v6.3.0 (2026-11-11) | Apache-2.0 | Python | CPU support not stated on the page read | Active | Reference implementation | Evaluate |
| LlamaIndex | https://github.com/run-llama/llama_index | 52,883 | v0.14.25 (2026-09-21) | MIT | Python | Not applicable | Active | Library only; no access control described | Evaluate as a library; our own permission filter |
| Haystack | https://github.com/deepset-ai/haystack | 26,998 | v3.5.0 (2026-11-10) | Apache-2.0 | Python | Not applicable | Active | Library | Evaluate; metadata filtering not confirmed on the README |
| RAGFlow | https://github.com/infiniflow/ragflow | 94,093 | v1.0.0 (2026-11-06) | Apache-2.0 | Go (per API) | Needs Elasticsearch or Infinity, MySQL, MinIO, NATS and Kvrocks containers (README) | Active | Many containers | Avoid on a modest VPS (inferred) |
| Onyx | https://github.com/onyx-dot-app/onyx | 33,357 | v5.1.1 (2026-11-10) | NOASSERTION; research pass reports MIT community edition with a separate enterprise edition | Python | Needs Redis, MinIO and model servers (README) | Active | Containers | Evaluate as a reference for ingestion-time permissions; heavy to run |
| AnythingLLM | https://github.com/Mintplex-Labs/anything-llm | 68,219 | v1.19.0 (2026-10-26) | MIT | JavaScript | LanceDB default; per-user access in multi-user mode, Docker (README) | Active | Service | Evaluate as a reference only |
| PrivateGPT | https://github.com/zylon-ai/private-gpt | 57,634 | v1.0.1 (2026-06-18) | Apache-2.0 | Python | Not applicable | Active | Service | Avoid: role-based access control is in the commercial product (research pass) |

Generative models (CPU speed not found in any source read)
- Qwen3-1.7B GGUF, Apache-2.0, Q8_0 file 1.83 GB (https://huggingface.co/Qwen/Qwen3-1.7B-GGUF).
- Qwen3-4B GGUF, Apache-2.0, Q4_K_M file 2.5 GB, Q8_0 4.28 GB (https://huggingface.co/Qwen/Qwen3-4B-GGUF).
- Phi-3.5-mini-instruct, MIT, 3.8B parameters, 128K context (https://huggingface.co/microsoft/Phi-3.5-mini-instruct). CPU memory not stated.
- Llama 3.2 3B Instruct, Llama 3.2 Community License (https://huggingface.co/meta-llama/Llama-3.2-3B-Instruct). Avoid unless counsel accepts the custom terms.
- Gemma 3 1B, Gemma Terms of Use (https://huggingface.co/google/gemma-3-1b-it). Avoid for licence simplicity.

Findings:
- Access control: Onyx (ingestion-time permissions) and AnythingLLM (per-user access) are the only candidates in this set with any access control described. Nothing else reviewed enforces it (research pass).
- Design rule (inferred): retrieval must apply the viewer's permissions in the same query that returns chunks, before any text enters the prompt. A model reproduces whatever is in its context. Answer caches must be keyed by permission set. Counts must be computed on the filtered set, for the leakage reason in 3.2.
- CPU evidence is weak. The SBERT paper reports about 2 sentences per second on a single core on 2021 hardware (https://arxiv.org/pdf/2104.15114). Llama-family GGUF throughput figures exist only in a search summary of OpenBenchmarking, not fetched in full (https://openbenchmarking.org/test/pts/llama-cpp&eval=6ec440762e0ebc1af4c8a53ca2fae5a7403dd9fd). The HF blog's embedding figures are images only (https://huggingface.co/blog/intel-fast-embedding).
- Ingestion arithmetic (inferred, scenario assumptions: 3,000 documents, 40 pages each, 500 tokens per page): about 60 million tokens, or about 117,000 chunks of 512 tokens with no overlap. Ingestion time equals chunks divided by chunks per second. Each 1 chunk per second of measured throughput means about 32.5 hours for that scenario. We have no measured chunks per second for our VPS.
- Answer latency: prefill and decode speed for 1.7B to 4B models on this VPS are unmeasured. Qwen3-4B Q4_K_M weights alone are 2.5 GB (model card), so a 4 GB RAM host is tight (inferred).

### 3.4 Malware and active content (category 3)

| Project | GitHub | Stars | Last release | Licence | Language | CPU and RAM | Maturity | How it plugs in | Verdict |
|---|---|---|---|---|---|---|---|---|---|
| ClamAV | https://github.com/Cisco-Talos/clamav | 7,546 | clamav-1.5.4 (2026-08-07) | GPL-2.0 | C | Minimum 3 GiB, preferred 4 GiB RAM for the Docker install (https://docs.clamav.net/manual/Installing/Docker.html); `ConcurrentDatabaseReload no` lowers RAM but blocks scans during reload (same page) | Active (pushed 2026-11-06) | `clamd` systemd unit under its own user, `PrivateNetwork=yes`, Unix socket to the ingest worker (inferred) | Adopt |
| YARA | https://github.com/VirusTotal/yara | 10,032 | v4.6.0 (2026-10-27) | BSD-3-Clause | C | Not stated | Active | CLI or yara-python in worker with timeouts (inferred) | Evaluate for our own rules |
| Yara-Rules/rules | https://github.com/Yara-Rules/rules | 4,953 | No release (404) | GPL-2.0 | YARA | Not applicable | Last push 2024-04-17 | Rule source | Review licence before use |
| signature-base | https://github.com/Neo23x0/signature-base | 3,064 | v2.0 (2021-08-03) | Detection Rule License 1.1 (https://github.com/Neo23x0/signature-base/blob/master/LICENSE) | YARA | Not applicable | Active | Rule source | Licence review first |
| Didier Stevens Suite | https://github.com/DidierStevens/DidierStevensSuite | 2,576 | No release (404) | None detected; no licence file in repo | Python | Not found | Active (pushed 2026-10-13) | Analyst triage (inferred) | Avoid until a licence is confirmed; without one we have no reuse rights (inferred) |
| peepdf | https://github.com/jesparza/peepdf | 1,467 | No release (404) | GPL-3.0 | Python | Not found | Last push 2024-08-19 | Analyst tool for flagged files only | Avoid in the pipeline |
| qpdf | https://github.com/qpdf/qpdf | 5,582 | v12.4.2 (2026-09-27) | Apache-2.0 | C++ | Not found | Active | CLI in sandbox (`--check`, `--remove-attachment`, https://qpdf.readthedocs.io/en/stable/cli.html) | Adopt for structure checks |
| pikepdf | https://github.com/pikepdf/pikepdf | 2,821 | v10.18.0 (2026-11-08) | MPL-2.0 | Python (wraps qpdf) | Not found | Active | In-process sanitiser | Adopt (see below) |
| pdfcpu | https://github.com/pdfcpu/pdfcpu | 8,907 | v0.16.4 (2026-10-27) | Apache-2.0 | Go | Not found; PDF 2.0 validation "basic" (README) | Active | CLI validator | Evaluate as an independent second validator; not a sanitiser |
| veraPDF | https://github.com/veraPDF/veraPDF-library | 353 | v1.30.4 (2026-11-10) | GPL-3.0 per API; README says GPL-3.0 or MPL-2.0 (research pass) | Java | JVM | Active | Conformance checks | Avoid for security gating; PDF/A conformance only |
| MuPDF | https://github.com/ArtifexSoftware/mupdf | 3,048 | No release (404) | AGPL-3.0; commercial from Artifex | C | Not applicable | Active | Would be a sandboxed CLI | Avoid unless we accept AGPL or buy a licence; PDFium via pypdfium2 covers rendering |
| Dangerzone | https://github.com/freedomofpress/dangerzone | 5,841 | v0.11.1 (2026-10-22) | AGPL-3.0 | Python | Container runtime not named on the official page (research pass) | Active | Disposable containers that rasterise and rebuild | Evaluate the approach; prefer our own rasterisation in a no-network sandbox |

Findings:
- pikepdf has the only in-process active-content removal in this set: `remove_javascript()`, `remove_attachments()` and `remove_external_access()` (https://pikepdf.readthedocs.io/en/latest/topics/sanitize.html). The docs say "pikepdf is one layer, not a complete solution" and that it may break form validation (same page). OpenAction was not mentioned on the page read.
- ClamAV is the only signature layer here with a documented offline mirror. FreshClam can mirror CVDs to a local web server, and the database is "usually updated once or twice per day" (https://docs.clamav.net/faq/faq-cvd.html). Internet access is needed only on the mirror host (inferred).
- Recommended pipeline (inferred):
  1. Ingest to a quarantine path. Enforce size and type limits; reject files that cannot be parsed.
  2. Run `qpdf --check` as a sandbox user with no network, a wall-clock timeout, and memory and CPU limits.
  3. Run ClamAV on the raw bytes through clamd.
  4. Run static triage: count `/JavaScript`, `/JS`, `/OpenAction`, `/Launch`, `/EmbeddedFile`, `/AA`, `/RichMedia`. This is a signal, not a gate.
  5. Strip active content with pikepdf into a new file. Re-run qpdf and check that those keys are absent.
  6. Rasterise the sanitised file in the no-network sandbox and feed the existing watermarked page pipeline.
  7. Release only files that pass every step. A scanner error, timeout, OOM kill, non-zero exit or parse failure goes to quarantine. Never fail open.
- Office files are not covered by this pipeline. Office files reach the viewer only after the existing LibreOffice conversion (inferred), so scan the converted PDF as well as the original.

### 3.5 Version comparison (category 5)

| Project | GitHub | Stars | Last release | Licence | Language | CPU and RAM | Maturity | How it plugs in | Verdict |
|---|---|---|---|---|---|---|---|---|---|
| diff-pdf | https://github.com/vslavik/diff-pdf | 4,342 | v0.5.3 (2026-03-28) | GPL-2.0 | C++ | Depends on wxWidgets, Cairo and Poppler (research pass) | Active | CLI; `--output-diff` writes a highlighted PDF; exit 0 when identical | Evaluate for same-layout PDF versions; visual only |
| DiffPDF | No repository | n/a | n/a | Search snippet says the free edition was GPL v2 and is no longer maintained (not verified) | n/a | n/a | Author page returned 404 to the research pass | n/a | Avoid |
| python-redlines | https://github.com/JSv4/Python-Redlines | 137 | v2.0.0 (2026-10-24) | MIT | Python; self-contained .NET binaries | Not stated | Active; small community | Writes native Word tracked changes (`<name>.redline.docx`) | Evaluate; review the .NET binary and the code before sandboxing |
| diff-match-patch | https://github.com/google/diff-match-patch | 8,130 | No release | Apache-2.0 | Python, JavaScript | Not stated | ARCHIVED | Text diff library for extracted text | Evaluate; archived, so no upstream fixes |
| pdfplumber | https://github.com/jsvine/pdfplumber | 10,894 | v0.11.10 (2026-06-15) | MIT | Python | See 3.1 | Active | Per-character boxes with `x0`, `x1`, `top`, `bottom` (README) | Adopt for coordinate-accurate text diffs |
| pypdfium2 | https://github.com/pypdfium2-team/pypdfium2 | 863 | 5.15.2 (2026-11-09) | LICENSES folder: Apache-2.0, BSD-3-Clause, MIT, MPL-2.0, LGPL-3.0-or-later, CC-BY-4.0 (which component carries each entry is not confirmed) | Python | Not found | Active | In-process rendering and text | Adopt; check the LGPL entry before bundling |
| LibreOffice compare | https://github.com/LibreOffice/core (see 3.1) | n/a | n/a | MPL/LGPL/GPL per COPYING files | C++ | Not found | Active | Already in stack | Evaluate with a prototype; headless compare is not documented (https://help.libreoffice.org/latest/en-GB/text/shared/01/02240000.html) |

Findings:
- Scanned PDFs need OCR first. pdfplumber and pypdfium2 do not OCR (README and research pass).
- Output forms available: a visual overlay (diff-pdf), a DOCX with tracked changes (python-redlines), or a change list with page coordinates built from pdfplumber output (inferred). The change list fits our viewer best, since it can reuse the existing page-image overlay (inferred).
- Reflow produces false differences in visual diffs (research pass on diff-pdf). Text-level diffs avoid this for digital PDFs (inferred).

### 3.6 Spreadsheet viewing without download (category 6)

| Project | GitHub | Stars | Last release | Licence | Language | CPU and RAM | Maturity | How it plugs in | Verdict |
|---|---|---|---|---|---|---|---|---|---|
| Collabora Online (CODE) | https://github.com/CollaboraOnline/online | 3,396 | 25.04.7-mobile (2025-12-05) per API; check the CODE release we run | MPL-2.0 (COPYING) | Shell (per API) | Not in scope | Active | Already in stack, read-only through WOPI | Adopt for read-only viewing; verify print and export flags against the SDK |
| x-spreadsheet | https://github.com/myliang/x-spreadsheet | 14,573 | v1.1.7 (2020-09-13) | MIT | JavaScript | Not stated | Last push 2024-08-07; README says migrated to @wolf-table/table (research pass) | Browser component | Avoid |
| Univer | https://github.com/dream-num/univer | 23,354 | v1.4.0 (2026-11-07) | Apache-2.0 for open packages; commercial modules separate | TypeScript | Client-side | Active | Browser editor | Evaluate for editing UI only |
| Luckysheet | https://github.com/dream-num/Luckysheet | 16,627 | No release | MIT | JavaScript | Not stated | ARCHIVED (last push 2025-08-19); README says no longer maintained and points to Univer (research pass) | Browser component | Avoid |
| SheetJS | https://github.com/SheetJS/sheetjs | 36,345 | No release (404) | Apache-2.0 community edition; "All rights not explicitly granted ... are reserved" (https://docs.sheetjs.com/docs/miscellany/license) | JavaScript | Not stated | Last push 2024-04-18 | Parser | Avoid in the browser |

Findings:
- Browser-side rendering sends workbook data to the viewer, so no browser option can make "view without download" protected (inferred). SheetJS parse options keep formulas by default (`cellFormula` default true, https://docs.sheetjs.com/docs/api/parse-options). Hidden-row and comment exposure is not confirmed in its docs.
- Collabora read-only: `UserCanWrite` "indicates that the user has permission to alter the file" and `ReadOnly` means the file cannot be changed for this user (https://learn.microsoft.com/en-us/microsoft-365/cloud-storage-partner-program/rest/files/checkfileinfo/checkfileinfo-response). Collabora's Secure View article says permissions are enforced server-side and that `DisableCopy` stops the server serving text for selections (https://www.collaboraonline.com/blog/finding-a-secure-document-editor-for-your-organisation-part-3/). Print and export flags were not confirmed in the SDK pages we could read.
- Server-side render: LibreOffice headless `--convert-to pdf` is documented (https://help.libreoffice.org/latest/en-US/text/shared/guide/start_parameters.html). Only page images reach the browser, so the workbook bytes stay on the server (inferred). This is the only option here that protects the file by construction.
- Not researched: hidden sheets, hidden rows, cell comments and external links in the rendered output. Test these on real workbooks before release. Printed output usually shows values, not formulas (inferred).

### 3.7 E-signature for NDAs and click-through agreements (category 4)

| Project | GitHub | Stars | Last release | Licence | Language | CPU and RAM | Maturity | How it plugs in | Verdict |
|---|---|---|---|---|---|---|---|---|---|
| Documenso | https://github.com/documenso/documenso | 15,743 | v2.21.1 (2026-10-22) | AGPL-3.0 (LICENSE; no separate ee clause found by research pass) | TypeScript | Docker or Compose per README (research pass) | Active | Separate service with its API | Evaluate: the closest to certificate-based PDF signing |
| DocuSeal | https://github.com/docusealco/docuseal | 19,045 | 3.3.6 (2026-11-09) | AGPL-3.0 plus additional terms requiring attribution in interactive interfaces (https://raw.githubusercontent.com/docusealco/docuseal/master/LICENSE_ADDITIONAL_TERMS) | Ruby | Embedded form SDKs listed under "Pro Features" in the README; Pro licence not read | Active | Separate service | Evaluate after the Pro licence terms are read |
| OpenSign | https://github.com/OpenSignLabs/OpenSign | 7,254 | v3.1.1 (2026-11-10) | NOASSERTION; LICENSE is a composite of directory-specific terms and AGPL-3.0 for the main content | JavaScript | MongoDB by default, which the README calls "not persistant" (research pass) | Active | Separate service; API keys | Evaluate as a reference for audit-log contents |
| LibreSign | https://github.com/LibreSign/libresign | 844 | v15.0.12 (2026-11-04) | AGPL-3.0 | PHP | Needs Nextcloud (inferred from the app model) | Active | Nextcloud app | Avoid unless we already run Nextcloud (inferred) |

Findings:
- Audit contents: OpenSign's README says logs record timestamps, IP addresses, email IDs and phone numbers, and that the completion certificate includes the document's logs (research pass). Documenso's signing guide says it "needs a signing certificate", either a self-signed .p12 from OpenSSL or a Google Cloud HSM (https://raw.githubusercontent.com/documenso/documenso/main/SIGNING.md). The HSM option sends signing operations to a cloud service, which conflicts with the no-third-party rule unless the key stays local (inferred).
- Legal validity: none of the four primary pages reviewed makes an eIDAS or ESIGN validity claim. Validity depends on jurisdiction and signature type, so this is a counsel question.
- Click-through record (inferred design): store user identity, the document version hash, the exact accepted text, the timestamp, the IP address and the user agent in our database, with an append-only audit row. This needs no third-party licence.

### 3.8 Indexing, classification and duplicates (category 7)

| Project | GitHub | Stars | Last release | Licence | Language | CPU and RAM | Maturity | How it plugs in | Verdict |
|---|---|---|---|---|---|---|---|---|---|
| python-magic | https://github.com/ahupp/python-magic | 2,922 | No release | MIT (LICENSE) | Python | Wraps libmagic; read at least 2,048 bytes for reliable results (README) | Last push 2026-10-14 | In-process, inside the sandboxed worker (inferred, libmagic parses untrusted bytes) | Adopt |
| Magika | https://github.com/google/magika | 18,794 | cli/v1.1.0 (2026-04-24) | Apache-2.0 (weights licence not confirmed) | Rust, Python | About 5 ms per file after one model load; "a few MBs" model; runs on a single CPU (README) | Active | CLI or Python in worker | Evaluate beside libmagic after the weights licence is checked |
| Apache Tika | https://github.com/apache/tika | 4,145 | No release | Apache-2.0 | Java | See 3.2 | Active | Sandboxed server (see 3.2) | Evaluate for extraction, not as a detection gate |
| datasketch | https://github.com/ekzhu/datasketch | 2,980 | v2.0.0 (2026-07-05) | MIT | Python | Needs NumPy and SciPy; v2 "halves sketch memory" (README) | Active | In-process | Adopt for near-duplicate text |
| text-dedup | https://github.com/ChenghaoMou/text-dedup | 765 | 2023.09.20 (2023-09-20) | Apache-2.0 | Python | Reports CORE timings for MinHash and SimHash, hardware not stated (README) | Last push 2026-03-09 | Reference only | Copy the algorithms; do not depend on it |
| imagehash | https://github.com/JohannesBuchner/imagehash | 3,887 | v4.1.0 (2021-03-25) | BSD-2-Clause | Python | Needs Pillow, NumPy and SciPy | Last push 2026-10-12; last tagged release 2021 | In-process | Adopt in a pilot on scanned pages |
| PDQ (ThreatExchange repository) | https://github.com/meta/ThreatExchange (pdq folder) | 1,411 | hma-v1.2.2 (2026-11-04) (repository-level release, not PDQ-specific) | BSD-style LICENSE (research pass); no express patent grant (for counsel) | C++ (plus PHP, Python, Java, WASM per research pass) | Not found | Active | Library | Evaluate against imagehash on our own scans; hashes differ across implementations (research pass) |
| fastText | https://github.com/facebookresearch/fastText | 26,509 | v0.9.2 (2020-04-28) | MIT | C++ | Not researched | ARCHIVED (2024-03-22) | n/a | Avoid |
| scikit-learn | https://github.com/scikit-learn/scikit-learn | 68,156 | 1.9.1 (2026-09-11) | BSD-3-Clause | Python | CPU classifiers | Active | In-process | Adopt if a folder classifier is needed |
| Paperless-ngx (reference) | https://github.com/paperless-ngx/paperless-ngx | 48,061 | v3.4.2 (2026-11-03) | GPL-3.0 | Python | Not applicable | Active | Design reference | Copy the design (suggest, human confirms); do not embed GPL-3.0 code |

Findings:
- Paperless-ngx's matching modes include Auto, which "uses a neural network under the hood", retrains hourly by default, and needs negative examples (https://raw.githubusercontent.com/paperless-ngx/paperless-ngx/dev/docs/advanced_usage.md, research pass).
- Duplicate detection leaks by default (inferred): "a duplicate of a document in folder X" reveals that a restricted document exists. Safe design (inferred):
  - compare only within boundaries the viewer already holds;
  - use per-room keyed hashes (HMAC with a room key), so equal hashes cannot be compared across rooms;
  - never return IDs or counts for hidden matches; surface them only in an admin audit log;
  - build classification suggestions only from documents the viewer can read;
  - return the same response for a silent duplicate upload as for a new upload;
  - keep MinHash sketches inside the room boundary, because they reveal content similarity.
- Local zero-shot classification with embeddings was not researched.

### 3.9 Video and audio (category 9)

| Project | GitHub | Stars | Last release | Licence | Language | CPU and RAM | Maturity | How it plugs in | Verdict |
|---|---|---|---|---|---|---|---|---|---|
| FFmpeg | https://github.com/FFmpeg/FFmpeg (mirror); licence at https://ffmpeg.org/legal.html | 67,127 | No release (404 on mirror) | LGPL-2.1 or later; GPL when built with `--enable-gpl`; "not available under any other licensing terms" (legal page) | C | Not researched | Active | Sandboxed CLI, own user, no network | Adopt with an LGPL build (inferred: libx264 is GPL and forces a GPL build) |
| Shaka Packager | https://github.com/shaka-project/shaka-packager | 2,663 | v3.9.3 (2026-07-27) | BSD-3-Clause (LICENSE is BSD-style; GitHub shows NOASSERTION) | C++ | Not found | Active | Packager in the worker | Evaluate for DASH with CENC |
| Bento4 | https://github.com/axiomatic-systems/Bento4 | 2,528 | No release | No LICENSE file in repository | C++ | Not found | Last push 2026-06-27 | n/a | Avoid until the licence is confirmed |
| hls.js | https://github.com/video-dev/hls.js | 17,049 | v1.7.4 (2026-10-28) | Apache-2.0 (LICENSE) | TypeScript | Browser | Active | Player core | Adopt; decrypts AES-128 HLS (research pass) |
| Shaka Player | https://github.com/shaka-project/shaka-player | 8,276 | v5.3.4 (2026-11-06) | Apache-2.0 | JavaScript | Browser | Active | Alternative player (pick one) | Evaluate |
| Video.js | https://github.com/videojs/video.js | 40,171 | video.js@10.3.0 (2026-11-04) | Apache-2.0 (LICENSE) | TypeScript | Browser | Active | UI shell over hls.js (inferred) | Evaluate |
| whisper.cpp | https://github.com/ggml-org/whisper.cpp | 55,136 | v1.9.5 (2026-10-06) | MIT | C++ | Memory per model: tiny about 273 MB, base 388 MB, small 852 MB, medium 2.1 GB, large 3.9 GB (README) | Active | CLI in worker, no Python | Adopt if we want no Python in the path |
| faster-whisper | https://github.com/SYSTRAN/faster-whisper | 26,694 | v1.2.1 (2025-10-31) | MIT | Python | Benchmark below (README) | Active | Queued worker | Evaluate; int8 on CPU |
| Vosk | https://github.com/alphacep/vosk-api | 15,251 | v0.3.50 (2024-04-22) | Apache-2.0 | Jupyter Notebook (per API) | Not found | Last push 2026-10-15 | Worker | Evaluate for keyword use only |
| PeerTube | https://github.com/Chocobozzz/PeerTube | 15,399 | v8.3.2 (2026-10-26) | AGPL-3.0 | TypeScript | n/a | Active | Reference only | Do not adopt |
| Jellyfin | https://github.com/jellyfin/jellyfin | 59,262 | v12.4 (2026-10-26) | GPL-2.0 | C# | n/a | Active | Reference only | Do not adopt |

Findings:
- faster-whisper benchmark (README, research pass): 13 minutes of audio, small model, beam size 5, on an i7-12700K with 8 threads. fp32 took 2m37s with 2,257 MB RAM. int8 took 1m42s with 1,477 MB. int8 with batch size 8 took 51s with 3,608 MB (https://github.com/SYSTRAN/faster-whisper). This is a desktop CPU, so our VPS will be slower (inferred).
- Estimated transcription time (inferred from the benchmark): 13 minutes of audio took 51 to 157 seconds on that desktop CPU. A two-hour presentation therefore needs well over half an hour of CPU in a background queue on the VPS (inferred).
- AES-128 HLS: RFC 8216 defines full-segment AES-128 CBC with PKCS7 padding, and the key is fetched from a URI (https://datatracker.ietf.org/doc/html/rfc8216). Without DRM, the player holds the key (inferred). Signed, short-lived, session-bound playlist and key URLs deter casual download and link sharing. They do not stop screen recording (inferred).
- Forensic video watermarking: no open-source tool found (research pass: "not found"). Commercial vendors use per-session segment variants and cite survival requirements for screen recording and re-encoding (secondary: https://castlabs.com/blog/challenges-single-frame-forensic-watermarking/). A per-viewer scheme would need our own build, and per-viewer encoding costs CPU and storage (inferred).
- Achievable without a DRM vendor (inferred): AES-128 HLS, signed short-lived URLs, a per-viewer burned-in overlay produced by ffmpeg, the existing leak-trace logic, and no native download controls.

### 3.10 Other data-room needs (category 10)

| Project | GitHub | Stars | Last release | Licence | Language | CPU and RAM | Maturity | How it plugs in | Verdict |
|---|---|---|---|---|---|---|---|---|---|
| Presidio | https://github.com/data-privacy-stack/presidio (formerly microsoft/presidio) | 11,858 | 2.2.366 (2026-10-27) | MIT | Python | Not found; NER models add weight (research pass) | Active | In-process in the worker | Evaluate for redaction suggestions with human review; the page warns it will not catch everything |
| ExifTool | https://github.com/exiftool/exiftool (mirror); project at https://exiftool.org | 5,257 | No release (404) | Mirror LICENSE is GPL-3.0 text; project licence statement not verified | Perl | Not found | Active | CLI in worker | Evaluate; removal is "not guaranteed" complete, and it writes a `_original` backup that must be deleted (research pass) |
| mat2 | https://github.com/jvoisin/mat2 | 391 | 0.15.0 (2026-08-04) | LGPL-3.0 | Python | Not found | Active | Library and CLI | Evaluate as a second opinion; `-L` removes less and keeps PDF text selectable (research pass) |
| oletools | https://github.com/decalage2/oletools | 3,447 | v0.60.2 (2024-07-02) | LICENSE.md: BSD-style; `thirdparty` folder under its own licences | Python | Not found | Last push 2026-02-14 | CLI for macro and OLE triage | Evaluate for macros and embedded objects; does not report comments, tracked changes or hidden sheets (research pass) |
| Argos Translate | https://github.com/argosopentech/argos-translate | 6,649 | v1.4.0 (2021-08-24) per API (old tag); last push 2026-08-08 | MIT | Python | CPU and RAM not found; offline | Active | Library | Evaluate for cross-border translation; quality not researched |
| LibreTranslate | https://github.com/LibreTranslate/LibreTranslate | 17,506 | v1.9.6 (2026-05-26) | AGPL-3.0 | Python | Not found | Active | HTTP service; built on Argos Translate | Evaluate; prefer embedding Argos as a library |
| Papermark | https://github.com/papermark/papermark | 9,351 | v0.22.0 (2025-12-06) | LICENSE says "Portions ... are licensed as follows" (composite) | TypeScript | Next.js, Prisma, PostgreSQL, Tinybird, Resend, S3 (research pass) | Last push 2026-08-28 | Reference for view analytics | Avoid as a base (inferred: no row-level security described, several hosted dependencies) |
| Clear Ideas CE | https://github.com/clearideas/ce | 1 | v0.2.0 (2026-08-13) | AGPL-3.0 | TypeScript | MongoDB, local disk, MiniSearch (research pass) | Active | n/a | Avoid as a base: excludes signing and enterprise identity (research pass) |
| Nextcloud server | https://github.com/nextcloud/server | 37,495 | v33.0.11 (2026-11-12) | AGPL-3.0 | PHP | Not researched | Active | Reference only | Do not adopt as a base |
| Alfresco community | https://github.com/Alfresco/alfresco-community-repo | 242 | No release | LGPL-3.0 | Java | Not researched | Active | Reference only | Do not adopt |
| OpenKM | https://github.com/openkm/document-management-system | 845 | v6.3.13 (2026-02-03) | GPL-2.0 | Java | Not researched | ARCHIVED | Reference only | Do not adopt |

Other findings:
- Bates numbering: no open-source CLI was found (research pass). (inferred) Build it with pikepdf overlays and our own sequence.
- Hidden content in Office files: check the OOXML parts directly for comments, tracked revisions (`w:ins` and `w:del`) and hidden sheets (`state="hidden"`). The ECMA-376 standard was not fetched in the research pass (inferred that these are the right parts). Run this check on the converted PDF and the original file.
- A search-result claim (secondary, unverified) says one self-hosted open-source edition covers only personal and non-commercial use. This conflicts with the free self-hosting claim of another vendor. Read each LICENSE before any commercial deployment.

## 4. Not recommended, with reasons

- Elasticsearch: three licence options, and document-level security leaks counts (section 3.2).
- OpenSearch: Apache-2.0 with document-level security, but a JVM cluster is heavy for a modest VPS (inferred).
- RAGFlow: needs Elasticsearch or Infinity plus several other containers (README, research pass).
- PyMuPDF, MuPDF, pdf2docx: AGPL-3.0 or commercial pulled in or required (section 2; pdf2docx requirements pin PyMuPDF).
- Stirling-PDF: split licensing and an unnamed OCR engine (section 3.1).
- Surya and Marker weights: commercial restrictions in the model licence (section 2).
- LibreOffice Draw PDF import: fragments text into separate boxes (section 3.1).
- x-spreadsheet and Luckysheet: stale and archived (section 3.6). SheetJS in the browser: exposes workbook data (section 3.6).
- DiffPDF: author page unreachable and tool reported unmaintained (section 3.5, not verified).
- Didier Stevens Suite: no licence file (section 3.4).
- Bento4: no LICENSE file (section 2).
- MinerU: custom licence needs legal reading (section 2).
- Dangerzone: AGPL-3.0; our own rasterisation covers the same need (section 3.4).
- Typesense: GPL-3.0 and curated hits can bypass filters by default (section 3.2). ParadeDB: AGPL-3.0.
- Table Transformer, fastText, diff-match-patch: archived.
- Papermark and Clear Ideas CE as a base: missing core features (section 3.10).

## 5. Benchmarks to run on the VPS before committing

1. ClamAV: resident memory with our signature set on the target VM, and scan time for typical PDFs and Office files. Test the reload behaviour that `ConcurrentDatabaseReload no` affects.
2. OCRmyPDF: per-page time and RAM with tessdata_fast and tessdata_best on a sample of our scanned statements. Confirm the text layer is searchable in PDF.js.
3. Search: pypdfium2 extraction speed; GIN build time at the chosen `maintenance_work_mem`; query latency with the RLS predicate at a few million chunks.
4. Tables: pdfplumber against Docling on five financial statements with a text layer. Compare cell accuracy by hand.
5. Spreadsheets: LibreOffice XLSX to PDF time and page count for typical workbooks. Check that hidden sheets, hidden rows and comments do not appear.
6. AI Q&A: bge-small-en-v1.5 chunks per second at several thread counts. llama-server with Qwen3-1.7B Q8_0 and Qwen3-4B Q4_K_M: prefill tokens per second, decode tokens per second, and peak RSS.
7. Transcription: faster-whisper int8 on one management presentation audio file, with wall time and peak RAM.
8. Video: ffmpeg encode time for a 10-minute file with a per-viewer overlay, to size the cost of per-viewer burn-in.

## 6. Questions for counsel

- AGPL: any modified Documenso, DocuSeal, OpenSign or similar component, and any unmodified AGPL service used by external parties.
- Ghostscript (AGPL-3.0 per its LICENSE file) run as an external program by OCRmyPDF. The LICENSE file does not show commercial terms, so ask whether a vendor licence applies to our use.
- ClamAV (GPL-2.0) run as an internal daemon, and whether that changes if the VPS image is shared.
- Click-through NDA validity by jurisdiction, and whether an in-house acceptance record suffices.
- MinerU additional terms; Surya and Marker OpenRAIL-M terms; Llama 3.2 Community License clause; Gemma Terms of Use.
- PDQ's BSD-style licence and its patent grant.
- The LGPL-3.0-or-later entry in the pypdfium2 LICENSES folder.
- Didier Stevens Suite and Bento4 have no licence file: no reuse right until a licence is published.
- ExifTool's project licence statement (mirror says GPL-3.0; project site not verified).

## 7. Sources and method

- GitHub metadata: GitHub REST API via `gh`, 2026-11-12. Repository redirects were followed where the API resolved them (for example pdf2docx, Presidio, sentence-transformers, PDQ under ThreatExchange).
- Licence text checks: LICENSE, COPYING and LICENSES files in each repository, read through the GitHub contents API on 2026-11-12. Specific checks: pdf2docx requirements.txt, ghostpdl LICENSE (GNU Affero General Public License text; the file shows no commercial terms), pypdfium2 LICENSES folder, OpenSign LICENSE (AGPL-3.0 section 13 text), exiftool mirror LICENSE (GPL-3.0 section 0 "convey" text).
- Technical claims: READMEs, docs, model cards and standards, cited inline. Several vendor pages were unavailable or returned bot challenges (Collabora SDK pages, DiffPDF author page, DidierStevens README, some Hugging Face blog figures). Where we could not read a primary source, the report says "not found" or "not verified".
