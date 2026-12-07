# Upload scanner (Package U, 23 Nov 2026, branch `scanner`, migration 055)

Ram, 23 Nov: "it is our core product". The goal: a hostile file can never reach a buyer, run code on
our server, or slip through because one engine missed it. Everything is measured.

## Gap list (read against main at ebb1143 before any code was written)

What already held is marked **holds**; everything else was built here.

| # | Brief item | What main had | Gap |
|---|---|---|---|
| 1 | Signature freshness | `scan.version()` reads "ClamAV 1.5.4/28181/<date>" but nothing reads the date | No age check, no setting, no staff alert, no freshclam doc |
| 2 | Second engine (YARA) | None | No second engine at all; one ClamAV miss reaches the checks |
| 3a | PDF active content | `clean_pdf` removes JavaScript, OpenAction, AA (root, pages, annotations), Launch/SubmitForm/ImportData/GoToR/GoToE on annotation actions, embedded files (`/EmbeddedFiles`, `/AF`, `/EF`, FileAttachment), RichMedia, XFA. **Holds** for those places | Actions in outline items, in `/Next` chains and in any other dictionary are kept (an outline item with `/S /Launch` survives). Nothing is counted or flagged per kind for staff; no engine row in the report |
| 3b | Office active content | `check_zip` notes that a `vbaProject.bin` exists; the template path (`attachedTemplate`) is removed from the outside copy | The outside copy keeps VBA projects, XLM macro sheets, DDE fields, external links and remote templates set by relationship (`TargetMode="External"` on oleObject, frame, subDocument, externalLinkPath, attachedTemplate), embedded OLE and ActiveX. No olevba, no detection of macro droppers, no flag |
| 3c | SVG and HTML-like content | SVG and HTML are not accepted types (refused by name and by content); Markdown is rendered with raw HTML off and becomes pages | Not proven by a test for SVG inside Office files, which the outside copy carried raw |
| 3d | Polyglots | None | A PDF that is also a ZIP, a JPEG that is also HTML, pass |
| 4 | Type policy | `identify()` checks content against the extension (one table, `TYPES`) | The declared MIME is never recorded or compared; no check for executables inside allowed types (MZ/PE or ELF in an embedded stream or part) |
| 5 | Encrypted content | Encrypted PDF and encrypted OOXML (`EncryptedPackage`) and zip entries with the encryption bit are refused as "Password protected" | Legacy .doc/.xls/.ppt encryption (RC4, XOR) and encrypted OpenDocument are not detected; no setting (hold or refuse) |
| 6 | Limits | 5,000 pages (constant), 40 MP per rendered page, 80 MP per image upload, zip-bomb limits, 120 s per sandbox child, 1.5 GB address space | Pixel bombs inside a PDF (image XObjects, rendered by pdfium outside the sandbox) and inside Office media are not checked; no object count limit; no nesting depth limit; none of it is a setting; the time budget is a constant |
| 7 | Re-scan | Rescans only versions the scanner could not read (`gate_unscanned`) | No record of which signature or rule version a stored original was scanned with, so nothing is rescanned when they update; no YARA rescan; no staff alert on a late find |
| 8 | Quarantine and review | Held files show as Held with the reason; `file.gate` and `file.blocked` in Activity; Delete exists | Nothing of a held file is kept, so it can never be released; no release (audited, reason required); the engine that held a file is not recorded or shown; an outside uploader sees the hold reason ("Not accepted. Virus found ...") |
| 9 | The report | One scan row (ClamAV, verdict), "Removed from this file", "Still in the file" | No per-engine rows with version, verdict and time; YARA, Office macro analysis and type policy missing |

## What was built

### The order a file goes through

1. **ClamAV** over clamd's socket (`scan.py`), in the worker. New: the signature database's number and age are
   read from clamd's version line on every scan; a clean answer from signatures older than the setting is
   recorded as *not scanned* (item 1, `docs/FRESHCLAM.md`).
2. **The document service's sandboxed child** (`sandbox.py`, RLIMIT_AS 1.5 GB, no network), `pipeline.check_local`:
   1. **Type policy** (`identify`, `scanpolicy.mime_ok`, `active.polyglot`): the name, the type the browser
      declared and the first bytes must agree with the one allow-list (`pipeline.TYPES`, with `scanpolicy.MIME`
      for declared types); a file that is also a second type (a ZIP or PDF inside an image or Office file, HTML
      in an image, markup or a program around a PDF) is refused. Legacy and OpenDocument encryption are now
      detected (`active.encrypted_ole`, `encrypted_odf`).
   2. **YARA** (`yarascan.py`, rules in `dataroom/rules/*.yar`, version in `rules/VERSION`) over the raw bytes.
   3. Per family, **limits and active content** (`active.inspect_pdf`, `active.inspect_office`), which unpack
      every Office part, every decoded PDF stream (images skipped) and the macro source olevba extracts, and feed
      each to YARA, within a byte budget (`VDR_SCAN_DECODE_MB`) and the time budget.
   4. **olevba** (oletools) for VBA and XLM: an auto-run macro that also uses a download or launch keyword is
      held (code `macro`, rule `olevba`); any other macro is removed from what outsiders get.
   5. The **outside copy** (`scrub.py`): VBA projects, XLM macro sheets (and their sheets, defined names and
      auto_open), embedded OLE and ActiveX parts, external workbook links, DDE fields, external relationships of
      the kinds that load something (templates, OLE links, frames, subdocuments), scripts in SVG pictures,
      OpenDocument Basic and Scripts and event listeners. The original stays as uploaded, encrypted, for Surge.
   6. For a PDF, `clean_pdf` now also follows `/Next` chains and sweeps every object for an active `/A`, so an
      outline item that launches a program is emptied like an annotation's.
3. **Convert** (LibreOffice, unchanged), then the made PDF goes through `clean_local` with the same limits.

### Holds (`scanpolicy.HOLDS`)

| Code | Engine | Example | Admin can release | The sender is told |
|---|---|---|---|---|
| virus | ClamAV | a signature match | no | no ("Being checked") |
| scan_limits | ClamAV | `Heuristics.Limits.Exceeded` | no | no |
| yara | YARA | heap spray, web shell, EICAR inside a part | yes | no |
| exe | YARA | a PE, ELF or Mach-O program inside any part or stream | yes | no |
| macro | olevba / YARA | auto-run macro that downloads or launches, XLM EXEC, DDE with a command | yes | no |
| link | Active content | a template or object loaded from the internet or a share when opened | yes | no |
| encrypted | Structure | password-protected PDF, Office, OpenDocument | no | only when the setting is *refuse* |
| polyglot | Type policy | PDF that is also a ZIP, JPEG that is also HTML | no | yes |
| type | Type policy | a program named .pdf, an SVG, a declared type that disagrees | no | yes |
| archive | Type policy | ZIP and other archives | no | yes |
| limits | Limits | pixel bomb, 5,001 pages, nesting 400 deep, too many objects | no | yes |
| damaged | Structure | cannot be read | no | yes |

A **release** (`POST /api/files/{id}/release`, admins only, a reason of 4 to 500 characters, logged as
`file.released`) sends a held upload back through every check with only that finding waived (`upload.result.waive`);
everything else still runs. A file held by a later rescan goes back to the status it had, and the finding is
waived for that version (`file_gate.waived`). A releasable hold keeps its encrypted upload parts; they are
dropped when the file is deleted or after 30 days (worker chores). Nothing converted or cleaned is kept for a
held file, as before.

### Settings

| Setting | Where | Default | Range |
|---|---|---|---|
| Oldest virus signatures allowed | `app_settings.sig_max_age_hours` (Settings, admins) | 48 hours | 1 to 720 |
| Password-protected files | `app_settings.encrypted_policy` | hold (quiet, staff decide) | hold or refuse (the sender is told why) |
| Rescan stored files at most every | `app_settings.rescan_min_hours` | 24 hours | 1 to 720 |
| Pages | `VDR_SCAN_MAX_PAGES` | 5,000 | |
| Objects in a PDF | `VDR_SCAN_MAX_OBJECTS` | 1,000,000 | |
| Pixels in one picture (upload, PDF image, Office media) | `VDR_SCAN_MAX_PIXELS` | 80 million | |
| Nesting depth (PDF objects and page tree) | `VDR_SCAN_MAX_DEPTH` | 64 | |
| Time budget for one file's checks | `VDR_SCAN_TIME` | 120 s | 10 to 1,800 |
| Bytes unpacked for YARA | `VDR_SCAN_DECODE_MB` | 256 MB | |

The limits are environment settings of the worker (the worker passes them to the document service with each
job), not database settings: they protect the server, so they belong with its memory budget.

### Rescans (item 7)

Each version records the ClamAV signature number and the rule set that read it (`file_gate.sig_version`,
`rules_version`, `rescanned_at`). Every minute, while clamd answers and its signatures are within the setting,
the worker queues up to 20 current versions read with older ones (`gate_rescan_due`), each at most once per
`rescan_min_hours`, as `scan` jobs at backfill priority (200) in the existing scan pool. No new pool, so the
3,072 MB worker budget is unchanged. The job decrypts the stored original, streams it to clamd, and has the
document service read it with YARA in its sandboxed child (job kind `yara`, its check pool). A new find holds
the whole file for everyone (`gate_rescanned_v2`) and emails the active admins.

### The report (item 9)

`file_gate.engines` (and the version's check report) has one row per engine: ClamAV, Type policy, YARA,
Office macros (olevba), Limits, Active content, each with its version, outcome (passed, removed, flagged,
incomplete, skipped, held), verdict, time in ms and a detail line. Staff see them under *File checks*, with
when the file was last read in full and with which rules. Held files show the engine and rule; an admin gets
*Release*. Activity lines name the engine for `file.gate`, `file.blocked` and the new `file.released`.

### What outsiders see

`scanner_api.mask_upload` and `mask_file`: a held upload or a blocked file is shown to someone outside Surge as
*Checking*, with no reason and no engine, unless the hold is one they can fix (type, polyglot, archive, limits,
damaged, or encrypted when the setting is *refuse*). Before this, the sender saw "Not accepted. Virus found
(...)".

## Hostile corpus (tests/hostile.py, tests/test_scanner.py, through the real sandboxed child)

| File | Ends | Engine, code or rule |
|---|---|---|
| EICAR inside pdf, docx, xlsx, pptx, odt, rtf, txt, csv, md, tsv, png, jpg, gif, bmp, tiff, webp (16 types) | held | YARA `EICAR_Test_File` on what is inside, for all 16; the whole pipeline holds every one too (ClamAV first where it sees it) |
| PDF with JavaScript, OpenAction, page AA, Launch link, attached file (`make_pdf(active=True)`) | neutralised | Active content: scripts, auto-run, launch, attached files removed |
| PDF with a launch action in an outline item and a `/Next` chain | neutralised | Active content (new: outlines and chains) |
| PDF with a program attached | held | YARA `Embedded_PE_Executable` (exe) |
| PDF JavaScript heap spray | held | YARA `PDF_JS_Heap_Spray` |
| docm, auto-run VBA that downloads and runs | held | YARA `VBA_Autorun_Downloader_Or_Launcher` (macro) |
| xlsm, auto-run VBA that launches | held | same (macro) |
| docm with an ordinary macro | neutralised | olevba: VBA removed from the outside copy, content type too |
| XLM macro sheet with EXEC | held | YARA `XLM_Macro_Sheet_Exec` (macro) |
| XLM macro sheet without a command | neutralised | sheet, defined names and auto_open removed |
| DDE docx with a command | held | YARA `Office_DDE_Command` (macro) |
| DDE docx without a command | neutralised | field emptied, its shown text kept |
| docx with a remote template | held | Active content `attachedTemplate` (link) |
| docx with a linked OLE object and ActiveX | neutralised | parts, their relationships and the link removed |
| docx with a scripted SVG picture | neutralised | script, handlers and outside references removed; pages are pictures |
| program inside a docx part | held | YARA `Embedded_PE_Executable` (exe) |
| PDF that is also a ZIP | refused | Type policy (polyglot) |
| JPEG that is also HTML | refused | Type policy (polyglot) |
| SVG with a script, as .svg and renamed .png | refused | Type policy (type): SVG is not an accepted type, so it is never served raw |
| program renamed invoice.pdf | refused | Type policy (type) |
| PDF declared as image/png by the browser | refused | Type policy (type) |
| PNG 100,000 x 100,000 | refused | Limits |
| PDF with a 60,000 x 60,000 image | refused | Limits |
| PDF nested 400 deep | refused | Limits |
| PDF with 5,001 pages | refused | Limits |
| encrypted PDF, encrypted docx | held (or refused, by the setting) | Structure (encrypted) |
| PHP web shell as .txt | held | YARA `PHP_Webshell` |

Clean fixtures with nothing held: the LibreOffice-made docx, doc, odt, xlsx, xls, ods, pptx, ppt, odp, md, txt
(UTF-8 and cp1252), csv, tsv, every image sample, a 40-page PDF and a plain docx. Every one has a YARA row of
passed.

## Measured added time per file

The check step (`check_local`, in-process on the server, 2 cores pinned, the server under its usual load of
4 to 6 from other agents' tests), main against this branch, median of 7 and 9 runs, `tests/scanner_timing.py`:

| File | main | scanner | Added |
|---|---|---|---|
| 40-page PDF, a photo on every page (24 MB) | 622 / 687 ms | 760 / 790 ms | about 100 to 140 ms |
| 5 MB xlsx (one sheet of numbers and labels, 21 columns) | 865 / 852 ms | 999 / 1,073 ms | about 130 to 220 ms |
| 20-slide pptx with a picture on each (0.8 MB) | 52 / 52 ms | 67 / 68 ms | about 15 ms |

ClamAV, LibreOffice and the page renders did not change. Compiling the rules takes 4 ms and happens once per
sandbox spare, before a job arrives.

## Left open

- An outside editor of a legacy .doc/.xls/.ppt/.rtf still gets its macros and objects, because those formats
  are not rewritten here. The report says so and asks for View only. Converting them to OOXML before editing
  would close it.
- Versions made inside a request (edits, redactions) use `VDR_SIG_MAX_HOURS` rather than the database setting.
- The rules are a small, specific starting set. Adding a rule bumps `rules/VERSION`, and every stored file is
  then rescanned once, in the background.
- ClamAV's own limits (`MaxScanSize`, `MaxFileSize` and so on in `/etc/clamav/clamd.conf`) were not changed.
  A file over them is held as `scan_limits`, as before.
