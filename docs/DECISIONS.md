# Surge data room: decisions

A running record of what was decided, why, and whether it is built. Newest facts win; update in place.

## Where it lives

| Thing | Decision |
|---|---|
| Source control | Git. During development, a bare repo on the development server at `/srv/git/dataroom.git` that `scripts/deploy.sh` checks out; a plain clone in `/srv/dataroom` works too (see README). |
| Server | Ubuntu 24.04. App in `/srv/dataroom`, run by its own Linux user `dataroom`. Built on a development server; runs on Surge's own server. |
| Database | Its own Postgres 16 instance on `127.0.0.1:5433`, separate from anything else on the box. Secrets in `/srv/dataroom/.env` (mode 600), generated on the server, never in git. |
| Link to the Surge portal | One way. The room writes events to an outbox that is pushed to the portal. It holds no portal credentials and never reads portal data. |

## Stack

| Layer | Choice | Why |
|---|---|---|
| Backend | Python 3.12, FastAPI | Same language as the Surge portal backend; best document libraries. |
| Database | PostgreSQL 16 with row-level security | Access rules enforced by the database itself, not only by API code. |
| DB access | psycopg 3, plain SQL, one transaction per request with `SET LOCAL vdr.account_id` | Nothing hidden between the API and the access rules. |
| Background work | Worker process, job queue in Postgres | No extra service to run or secure. |
| File storage | S3-compatible object store, files encrypted by us before upload | The storage provider only ever holds ciphertext. Provider not chosen yet. |
| Frontend | TypeScript, React, Vite, the prototype's own CSS | Matches the portal's TypeScript frontend; no UI kit dependency. |
| Sign-in | Outside people: emailed one-time code. Staff: Microsoft sign-in. Server-side sessions in an httpOnly cookie | No passwords to store; a session can be revoked instantly. |
| Edge | Caddy for TLS; only the API is reachable; database, storage and worker on a private network | Smallest exposed surface. |

## Packages (versions pinned in `backend/requirements.txt`)

| Job | Package | Licence |
|---|---|---|
| Validate, repair, clean PDFs | pikepdf (qpdf) | MPL-2.0 |
| Render PDF pages | pypdfium2 (PDFium, Chrome's engine) | BSD-3-Clause / Apache-2.0 |
| Watermark and reader | our own code on numpy, Pillow, OpenCV | BSD / MIT-CMU / Apache-2.0 |
| Robust watermark layer | TrustMark on PyTorch, CPU build (`requirements-mark.txt`) | MIT / BSD-3-Clause |
| Encryption | cryptography (AES-256-GCM) | Apache-2.0 / BSD |
| Database driver | psycopg 3 | LGPL-3.0 (fine to use as a library) |
| Office files to PDF, and editing Office files | Collabora Online (CODE), a systemd service on 127.0.0.1:9980, reached only through our API under `/office/` | MPL-2.0 (read from `COPYING`). Installed 12 Nov; see docs/research/editing.md. |
| Editing Markdown and text | TipTap 3 with @tiptap/markdown, CodeMirror 6 | MIT, MIT |
| Markdown to HTML for the PDF | markdown-it-py, nh3 | MIT, MIT |
| Editing PDFs | The stock PDF.js viewer, release 6.4.299, served unchanged from `frontend/public/vendor/` | Apache-2.0 |
| Office files to PDF, for uploads | LibreOffice 24.2 headless (Ubuntu package), in its own sandboxed service | MPL-2.0. Fonts: Carlito, Caladea, Liberation, DejaVu (OFL / GPL with font exception). |
| Markdown to HTML before LibreOffice | markdown-it-py 4.3.0 and mdurl 0.1.2 | MIT and MIT (licence files in the wheels read 12 Nov 2026). |
| Images to pages | Pillow (already used) and pikepdf | HPND (MIT-CMU) / MPL-2.0 |
| HEIC photos | pi-heif 1.4.0, **not installed** | The package is BSD-3, but its binary wheel bundles libheif and libde265 and is **LGPL-3.0** as a whole (its LICENSES_bundled.txt, read 12 Nov 2026). Not permissive, so HEIC is refused with a plain reason. Installing it switches HEIC on with no code change. pillow-heif was ruled out: its wheel also bundles x265 (GPL-2.0). |
| Virus scan | ClamAV, as a separate service | GPL-2.0, used over a socket. Not installed yet (needs about 1.2 GB RAM). |
| Text from scans | OCRmyPDF 15.2 with Tesseract 5.3.4 (English) and Ghostscript 10.02, Ubuntu packages installed 13 Nov, run in the document service. Optional instead: OCRmyPDF 17.14.1 from pip (`requirements-ocr.txt`), which needs no Ghostscript | MPL-2.0 / Apache-2.0 / **AGPL-3.0** (Ghostscript, run unmodified as a separate program; see Search inside documents). OCRmyPDF 17's pip dependencies add fpdf2 and img2pdf (LGPL-3.0, used as libraries). |
| Search inside documents | PostgreSQL full-text search and pg_trgm (in Postgres already) | PostgreSQL licence |
| Comparing versions | pypdfium2 (already used) for each character and its box, `difflib` from the Python standard library for the differences, our own code for moves and drawing | BSD-3-Clause / Apache-2.0 (licence files of the installed 5.15.2 wheel, read 13 Nov 2026: no LGPL text; the LGPL entry the research pass saw belongs to the musl builds), PSF. Nothing new installed. pdfplumber (MIT) not added: pypdfium2 already gives the same character boxes, and pdfplumber would bring pdfminer.six as a second PDF parser. python-redlines (MIT) not added: it wraps a self-contained .NET binary, works on .docx only and writes a Word file with tracked changes, with no page positions to draw from. |
| Reading the numbers in a leaked picture of a spreadsheet | Tesseract 5.3.4 with its English model (Ubuntu `tesseract-ocr`, `tesseract-ocr-eng`), run only inside the document service | Apache-2.0 (both packages' `copyright` files, read 13 Nov 2026). Installed on the dev server 13 Nov; Surge's server needs the same two packages. |

Deliberately not used: PyMuPDF (AGPL, would force our code open or a paid licence), ONLYOFFICE (AGPL-3.0 with extra Section 7 terms, and its open build turns UI customisation off in `license.js`), Stirling-PDF (parts under a commercial licence).

## Built and tested (531 tests, measured in one run on 14 Nov on the phone-shell branch: 530 passed and 1 skipped (the real-clamd check skips when it cannot reach clamd), none failed)

- **Database access rules** (`db/migrations/001_init.sql`, `tests/test_rls.py`). Connected as the API's own role: no identity sees nothing; an outside person sees only published files in folders their group was given; other rooms are invisible even by id; outside people never see each other; upload-only people can add but not browse; pausing, expiry, unaccepted terms, a disabled account or a closed room cut access at once; comments reach only the firm or group they were shared with; the audit log cannot be edited, deleted or truncated, and editing it with the trigger switched off is still detected.
- **Leak-tracing mark** (`dataroom/mark.py`). Visible line plus a blue-channel dot code with HMAC check bits. Reads any pixel-exact crop of 77 x 77 px or more, on white, dark and coloured areas; finds the page and position itself; a crop running past the page edge still reads.
- **Encryption** (`dataroom/crypto.py`). Per-file key wrapped by a master key, 1 MB chunks. Any flipped bit, swapped, dropped, repeated or truncated chunk, wrong key or key moved to another file is refused.
- **File pipeline** (`dataroom/pipeline.py`). Type by content not name; password-protected files blocked; damaged files repaired or blocked; scripts, auto-run actions, attachments (including the `/AF` route) removed; pages rendered at an exact pixel width.

- **API** (`dataroom/api.py`, `db/migrations/003_api.sql`, `tests/test_api.py`). One test file walks the whole product as four people (staff, two lenders from different firms, a seller): sign-in by emailed code, room setup, invitations, accepting terms, checked uploads, publishing, opening a document, page images, reading time, comments, people, pausing, activity log, leak tracing.
- **Services on the dev server.** `dataroom-api` (127.0.0.1:8800) and `dataroom-worker` run under systemd as the `dataroom` user with a read-only file system apart from `/srv/dataroom/var`. Nothing is reachable from outside the machine yet.

- **Web app** (`frontend/`, TypeScript and React, built by `scripts/deploy.sh` and served by the API). Sign-in, rooms, files with checked upload, details panel, People, Access, Comments, Activity, document viewer, leak tracing, and the outside person's side (invitation, terms, their room, questions). Walked through in a browser as a staff member and as an invited lender on 11 Nov 2026; it has no automated browser tests yet.

- **Staff views (11 Nov 2026, Ram asked for a HubSpot-style layout).** Rooms list with saved views (All, Waiting on Surge, Live, Deal, Investor), search, stage filter and sortable columns; a Questions inbox of every open thread in every room whose last word is from outside Surge; each room is a record with an editable properties panel (name, stage, portal deal), an Overview tab (waiting items, files, people, firms, needs-attention list, recent activity, firm engagement, what each group can open), then Files, People, Access, Comments, Activity. Open documents stay as tabs and survive a reload; a restored tab only opens its document when clicked. Stage is a label only; it does not open or close access.
- **Versions and redaction (12 Nov 2026).** Staff can upload a new version of a file in place, or redact it: draw boxes on pages in the viewer, or find a word or phrase and mark every place it appears. Redacted pages are redrawn as pictures at 200 dpi with the areas burned in, so the text is gone from the file, not covered; pages without boxes keep their text; the outline and metadata are dropped. Either way the name, folder, access and comments stay. Spare copies of the old version are retired; copies already given to people are kept, and every version's file stays stored for Surge only, so a leak from an older version is still traced to the right person and version. Anyone reading when a file changes is told "This document was updated" and offered the new version; outside people see "Updated" and the date.
- **Surge look.** Colours, logo and type taken from surgepe.com: navy `#08142F` / `#091B43`, sky blue `#00A3FF`, slate `#8F99B1`, Roboto (bundled with the app through `@fontsource-variable/roboto`, so no request goes to Google).

### Page delivery (measured 11 and 12 Nov 2026)

Each page goes out as one lossless WebP with every mark inside it: robust layer, visible line and dot code (`copies.serve_image`). About 400 KB a page on the test document, against 760 KB as PNG and 1.3 MB as the first PNG version; encoding takes about 0.3 s the first time a visit opens a page. The bytes each visit received are kept encrypted under `served/<visit>/`, so a reopened page is not encoded again and tracing reads a crop's dots against exactly what was sent.

From 11 to 12 Nov pages went out in two parts instead (a lossy page of about 107 KB plus a separate lossless dot layer the browser added back), about 200 KB in all. Ram chose to give up some of that speed so there is no part to leave out: with two parts, someone using developer tools could save the page without the dot layer. The research behind this is in `docs/research/devtools-extraction.md`. Time per page at 400 KB: about 0.6 s on the 700 KB/s tunnel from India, about 0.03 s on a US office line. Pages are fetched two screens ahead, so most are ready before they are reached.

Where the time went when Ram tested: the SSH tunnel I had left running had slowed to about 18 KB/s; a fresh tunnel does about 700 KB/s. The server answers an API call in 4 to 7 ms; through the tunnel from India to the German server each call takes 330 to 480 ms. On Surge's own server near Dallas that distance goes away.

### Developer tools and scripts (research 12 Nov 2026)

Nothing in a browser can reliably stop, block or detect developer tools: every detection trick has public bypasses and misfires on normal users, and a proxy or a copied request gets the same bytes without opening them. No data room vendor we found claims a working block. So nothing is attempted in the browser, and nothing that freezes the tab is used. What is built instead (`db/migrations/005_access_checks.sql`):

- Every page fetch is logged with address, browser string and whether it carried the headers our viewer sends from our own page.
- A visit may fetch 40 pages a minute (set in Settings, Security and sign-in; `VDR_PAGE_RATE` is gone). Above that it gets "slow down" and the viewer waits and asks again; a reader never comes near it, a script pulling a whole document does.
- Staff see a flag in the room's Overview when a visit was slowed down three times or more, fetched 15 or more pages with none ever on screen, fetched pages from outside the viewer, or was used from several addresses or browsers. A flag is a reason to look, not proof; it never cuts access on its own.
- Outside people are told in "About this view" that page requests are logged with address and browser. No device fingerprinting (EU ePrivacy rules cover it).

### Settings, roles and room rules (12 Nov 2026, Ram asked for more settings and team management) - built

Replaces "staff accounts only from the server script". Staff have a role: **Admin** (team and app settings) or **Member** (runs rooms). Everyone who was staff before became an Admin. `scripts/create_staff.sh` still makes an Admin on the server, for the first one or to get back in. Where it is enforced (`db/migrations/007_settings.sql`, `dataroom/settings_api.py`, `tests/test_settings.py`):

| Setting or rule | Enforced by |
|---|---|
| Only Admins add staff, change roles, disable or re-enable | Database: the API role cannot insert or change any staff row (row-level security); only `staff_add`, `staff_set_role`, `staff_set_status` can, and each checks for an active Admin and writes to the audit log |
| An outside account can never become staff | Database |
| Admins cannot demote or disable themselves, so one admin always remains | Database |
| Disabling ends every session at once; re-enabling does not bring old sessions back; no code goes to a disabled address | Database |
| App settings changed only by Admins, within bounds, every change logged with old and new value | Database (row-level security, CHECK constraints, trigger) |
| Sign-in code expiry, session length, flag thresholds | Database functions read the settings |
| Idle sign-out, page fetch limit | API reads the settings (cached 15 s) and passes them to the database |
| Folder template for new deal and investor rooms, default access length for new groups, default confidentiality terms | API on room and group creation; terms in `my_invitations()` |
| Your name; sign out of all other sessions | Database functions, logged |
| Room: name, type, stage, portal deal ID, own access length for new groups | API, logged |
| Room: own confidentiality terms or the default; ask everyone to accept again | Database (`my_invitations`, access needs acceptance); accepting logs a fingerprint of the exact text |
| Group: rename, access end date, must accept terms | API, logged; access is cut by the database |
| Questions off: outside people can read but not ask or reply | Database (row-level security) |
| Colleagues at a firm see each other's questions, on or off (on by default, as before); off: each person sees only their own, a message Surge sends to the firm still reaches all of it | Database (row-level security) |
| Close now, reopen, or close on a date | Database: `closed_at` may be in the future; access functions treat the room as closed from then |

A date picked in settings ends at midnight Dallas time. Settings are a page from the sidebar (Surge team, Security and sign-in, New rooms, Your account, Change history) and a Settings tab in each room.

### Roles, permissions and room access (12 Nov 2026, Ram: Admins hand out access and manage it) - built, branch `roles`

Replaces the fixed Admin and Member pair above. A **role** is a named set of permissions; each staff person holds one. A person works in **all rooms** or **only the rooms they are added to**. Where: `db/migrations/011_roles.sql`, `dataroom/settings_api.py`, `dataroom/api.py` (`need()`), `frontend/src/Roles.tsx`, `tests/test_roles.py`.

| Permission | Admin | Deal lead | Member | Read only |
|---|---|---|---|---|
| Create rooms | yes | yes | yes | |
| Change room settings (name, type, stage, portal ID, terms, questions) | yes | yes | yes | |
| Close and reopen rooms, schedule a close (Admin only, no role can be given it; Ram, 12 Nov) | yes | | | |
| Upload, add versions, rename and move, make folders | yes | yes | yes | |
| Create new files (blank Word, Excel, Markdown and so on) | yes | yes | yes | |
| Publish and unpublish | yes | yes | yes | |
| Delete files | yes | yes | yes | |
| Redact | yes | yes | yes | |
| Edit in the browser | yes | yes | yes | |
| Share single files | yes | yes | yes | |
| Invite outside people and manage groups (create, rename, must accept terms) | yes | yes | yes | |
| Change who can see what (folder access, pause, extend, remove, access end dates) | yes | yes | yes | |
| Answer and assign questions, internal notes | yes | yes | yes | |
| See the activity log and reading time | yes | yes | yes | yes |
| Trace a leak | yes | yes | yes | |
| Manage the team and roles; app settings | yes | | | |

Everyone on staff sees the rooms they work in: files (published or not), people, groups, questions. Read only changes nothing. Managing the team and roles and app settings are the Admin role's alone and cannot be given to another role. Upload, create new files and edit in the browser are three separate permissions on purpose (later work on per-file access levels builds on them; no file Editor level exists yet).

Custom roles: Admins create, duplicate, rename and re-permission them, and delete one nobody holds. Built-ins are locked. A role change applies on the person's next click; an open editor stops saving at once.

Room access: Admins always have all rooms. A person on "only these rooms" sees only those rooms everywhere (rooms list, questions inbox, people, firms, activity, trace) and gets "Not found" for any other. Admins add and remove people from the person's panel in Settings, or from the Surge team section of a room's People tab. Whoever creates a room is added to it. A scoped person must keep at least one room. A question can only be assigned to someone who can answer in that room.

Day one (migration 011): Admins became Admin, Members became Member with all rooms. Member holds every permission except closing, which is what a Member could do before, so nothing anyone can do changed.

| Rule | Enforced by |
|---|---|
| What a role allows | Database: `can(p)`, `can_room(r)`, `can_in_room(p, r)`; every staff policy that gave staff everything is replaced by one that needs the room, and the permission for writes |
| Actions that are one column of a shared table (closing a room, publishing, renaming a file, group end dates, room settings) | Database triggers on statements the API role runs directly; the narrow security-definer functions check for themselves |
| Roles and room lists change only through `role_create`, `role_update`, `role_delete`, `staff_add`, `staff_set_role`, `staff_set_rooms`, `room_staff_add`, `room_staff_remove`, each Admin only and logged with old and new values | Database |
| At least one active Admin; no self-demote or self-disable; an outside account never becomes staff; a staff account is never an outside member of a group | Database (007 guarantees kept) |
| Plain refusals ("Your role cannot publish or unpublish files") | API checks the permission before any row lock and returns 403 with the message; the database raises the same wording if a request gets past |
| Controls a role does not allow | Web app hides them, or disables them with a tooltip where hiding would confuse; it never decides access |
| Editor tokens (Collabora) | Database: `edit_token_check` needs `files.edit` in that room at the moment of the save |

Later migrations that redefine `open_document`, `session_copy`, `my_groups`, `groups_of`, `create_room`, `room_team` or any staff policy must keep the room scoping and permission checks from 011; `tests/test_roles.py` will fail if they do not.

### How to open it

On a development server with no public address, reach it through an ssh tunnel from your own computer:

    ssh -N -L 8800:127.0.0.1:8800 <user>@<your-server>

then open http://localhost:8800. Sign in with a staff address made by `scripts/create_staff.sh`. On this dev server the sign-in code is shown on screen (`VDR_DEV_CODES=1` in `.env`) because email is not connected; that setting must be off on any real deployment. To see the outside person's side, invite any address to a group and sign in as it in a private window.

### How the API is protected

| Layer | What is in place |
|---|---|
| Network | Listens on 127.0.0.1 only. Database on 127.0.0.1:5433. No public port. A TLS reverse proxy is still to be added. |
| Sign-in | Emailed 6-digit code, 10 minutes, 5 tries, 5 codes per quarter hour. The same reply whether or not the address exists. Codes and session tokens are stored only as hashes. |
| Session | httpOnly, Secure, SameSite cookie. Ends after 15 minutes idle or 12 hours. Checked in the database on every request, so it can be ended at once. |
| Cross-site requests | Every changing request must carry a header a foreign page cannot add. |
| Access | Each request runs as the person, inside one transaction; the database rules decide. Pausing a person or unpublishing a file stops page images mid-document. |
| Privileged tables | The API role has no rights on sign-in codes, sessions, the job queue or the portal outbox; it reaches them only through eleven narrow functions. |
| Storage | Only ciphertext on disk (tested by searching the store for file content). |

## Known limits, measured (`scripts/mark_experiments.py`)

| Leak | Named |
|---|---|
| PNG screenshot, exact pixels | 60 of 60 |
| With light noise | 60 of 60 |
| Saved as JPEG (quality 95, 90 or 75) | 0 of 60 |
| Shrunk to 90% and scaled back | 16 of 60 |
| Shrunk to 50% and scaled back | 0 of 60 |

It never named the wrong person in any run. JPEG and resizing defeat the dot code on its own. The open-source review below found a second layer (TrustMark) that covers those cases; until it is built in, the page-level log is the fallback.

Because of this, the viewer must show page images at one image pixel per screen pixel (zoom snaps to sizes the server renders), so an ordinary screenshot stays pixel-exact.

## Open-source review (11 Nov 2026)

Whole products:

| Project | Licence | Finding | Verdict |
|---|---|---|---|
| Papermark (9.3k stars, Next.js) | AGPL core, commercial `ee/` folder | Permissions, data room invitations, security, storage and conversations are in `ee/`, which needs a paid subscription for production. Uses MuPDF (AGPL) and several hosted services. | Do not adopt. Useful as a feature reference. |
| Coneshare (46 stars, Django + Celery + Postgres) | MIT | Closest to our stack. Data rooms, link controls, visible watermark, page analytics, file requests, video streaming. Sits on top of Nextcloud, Drive or Dropbox. Young: created Sep 2025, 8 contributors, active daily. Its permission model was not audited. | Do not adopt whole. MIT, so borrow patterns and code (file requests, lazy rendering, video). |
| hashdocs, docbase | Apache-2.0 / other | No activity since 2024 and May 2026. | Skip. |

No open-source project was found that replaces a ShareFile-style data room with tracing of leaks.

Parts worth using:

| Need | Project | Licence | Note |
|---|---|---|---|
| Watermark that survives JPEG, resizing, photos | TrustMark (Adobe) | MIT | Measured below. Needs PyTorch (about 1.4 GB installed). |
| Office files to PDF | Gotenberg | MIT | LibreOffice behind an API. Needs Docker; use on Surge's server. |
| Text from scans | OCRmyPDF | MPL-2.0 | |
| Editing Office files in the browser | Collabora Online | MPL-2.0 (read from `COPYING`) | Built 12 Nov for staff. |
| Self-hosted file storage | SeaweedFS | Apache-2.0 | MinIO's repository is archived and AGPL: do not use. |
| Converting risky files to pixels in a sandbox | Dangerzone | AGPL | Confirms our approach. Use the idea, not the code. |

### Watermark comparison on our own page (`scripts/watermark_bakeoff.py`, run on the server)

| Leak | Our dot code | blind_watermark, default | TrustMark P, whole page | TrustMark P, 4 x 6 tiles |
|---|---|---|---|---|
| Change to the page (mean, of 255) | under 0.8 | 1.9 | 0.64 | 0.68 |
| Time to mark one page (CPU) | milliseconds | 3.6 s | 0.2 s | 2.1 s |
| Exact screenshot | read | read | read | read |
| JPEG 90 / 75 | fails | read | read | read |
| Resized 90% / 50% | mostly fails | read | read | read |
| Photo-like (warp, blur, noise, JPEG) | fails | 6 of 64 bits wrong | read | read |
| Quarter page crop | read | read | fails | read |
| 300 x 300 and 200 x 200 crop | read | 1 and 10 bits wrong | fails | read |
| 120 x 120 crop | read (to 77 px) | fails | fails | fails |
| 300 x 300 crop that is also JPEG 75 | fails | fails | fails | fails |
| Unmarked page | "no dots" | random bits | "nothing found" | "nothing found" |

Decision: keep our dot code for small pixel-exact crops and add TrustMark P in tiles as a second layer for compressed, resized and photographed leaks. Built (`dataroom/robust.py`). A small crop that is also compressed is still not traceable by either layer.

### Spare copies (Ram, 11 Nov 2026) - built

The robust layer takes about 2 s a page, so it is never done while someone waits.

- Each published file keeps one spare copy, fully marked with a code nobody owns yet.
- The first time a person opens the file, the spare becomes theirs and a new spare is queued for the next person. Opening it again reuses their copy.
- If two people open at the same moment, the second gets a copy built while they read (page 1 first).
- When a page is served, the fast layers go on top of the copy: the visible line with their email, and the dot code. Both layers carry the same view code.
- Tracing tries the robust layer first, then the dot code against each copy of that page.

Where: `db/migrations/002_copies.sql` (`open_document` is the only way a document is opened), `dataroom/copies.py`, `dataroom/worker.py`, `tests/test_copies.py`.

Measured on the server: 249 KB stored per marked page on simple test pages (encrypted, lossless). Expect roughly 85 s and 10 MB or more per copy of a 41-page document; real pages with images will be larger. Not yet handled: rebuilding a copy that failed after it was assigned, and deleting copies when a file is replaced or a person is removed.

Known trade-off: the audit log is strictly ordered, so two requests that both write to it finish one after the other.

The "photo-like" case is a simulated distortion lined back up with a known transform. A real phone photo has not been tested.

## Per-file sharing (built 12 Nov 2026, branch `sharing`)

Ram asked for Google Docs-style sharing on each file. Folder access (`folder_perm`) still sets the default; each file can now differ from its folder. The database decides, the same way it does for folders (`db/migrations/008_file_sharing.sql`):

- `file_perm`: a group or one person on one file, with a level and an optional end date, or `hidden` (hide the file from that group or person even though the folder is shared with them). A group must be in the file's room and a person must already be in the room; a trigger refuses anything else, even from the database owner. Being added to a file never skips the invitation and the terms.
- `file_setting`: `restricted` (ignore the folder: only groups and people added on the file), `access_ends_at` (nobody outside Surge can open the file after it), `notify_on_open` (email the Surge person who switched it on, at most once per person per file every 12 hours), `questions` (off: outside people cannot ask or reply about this file; they still read answers already given; Surge can still write).
- The rule is in one function, `file_level_core()`, used through `can_view_file()` by the file policy, `open_document()` and `session_copy()`. Most specific first: staff see everything; unpublished or ended files are seen by nobody outside Surge; a person must be an active member of a group in the room; a person hidden on the file sees nothing; a person added by name gets that level; otherwise their groups decide, and if any of their groups is hidden on the file the groups give nothing, else the best of the folder's level (unless restricted) and any level added for their groups.
- Hiding, restricting or ending a file stops page images at once, even mid-document, like pausing a person.
- An outside person given a file whose folder they cannot see finds it under "Shared with you", so the folder's name is not revealed. Group previews ("What Lenders can see") follow the per-file rules.
- `migrations 002 and 004` defined `open_document()` and `session_copy()`; 008 replaces both with the access test changed to `can_view_file()`. **Any later migration that redefines them must keep `can_view_file()`**, or per-file sharing silently stops applying there.
- Download levels can be stored, but downloads are not built, so the Share dialog only offers "Viewer".
- Every change is in the activity log (`access.file`, `access.file_settings`, `file.open_notified`).

The Share dialog (`frontend/src/Share.tsx`, `share.css`) is laid out like Google Drive's, so people already know it: "Add people and groups" at the top (groups and people already in the room); "People with access" with one row per group or person and the access on the right (Viewer, Viewer until a date, Remove access; a folder group removed on one file is hidden from it, deny wins); "Show all people who can open it" lists each person with the same dropdown, so one person can be hidden; "General access" switches between everyone with access to the folder and Restricted; Copy link and Done at the bottom. File settings sit behind the gear: email me when someone outside Surge opens it, questions on or off, and an end date for everyone. A file with its own sharing shows a people icon in the file list.

## Product decisions from Ram

| Decision | Status |
|---|---|
| Room links to the portal append-only | Schema has the outbox; sender not built |
| Reading must never be harder because of the mark | Built: average change under one grey level of 255 |
| No warnings about fast reading | Removed from the prototype; not in the schema |
| Reading time and per-page data only shown on demand | Built: fetched only when staff open "Reading activity"; time spent needs a second click |
| Comments per document and per room, internal or shared | Built: every thread shows who can read it; the composer names the audience on its button |
| People as its own, richer section per room | Built: own tab, grouped by group, search, status, pause, extend, remove, what each person can open |
| Outside person's side as a first-class experience | Built: invitation, terms, their room, viewer, questions. Staff can also ask "what does this group see" |
| Build for real, not a mock | Real database, API, worker and web app running on the dev server |
| One spare marked copy per PDF, replaced as soon as it is assigned | Built and tested |
| Add TrustMark as the second watermark layer | Built and tested |
| Surge colours only, no other site styling; clear type and visual hierarchy | Built: see Design rules |

## Design rules (12 Nov 2026, from Ram)

All styling is in `frontend/src/styles.css`; there is no other stylesheet.

- **Only Surge's colours, nothing else from their website.** Navy (#091b43, #08142f, #0a0f21), sky (#00a3ff) and slate (#8f99b1), plus neutral greys mixed from the navy. The site's fonts, spaced capital labels and other styling are not used.
- **Red has one meaning:** something destructive or blocked. Status words, stages, kinds and avatars carry no colour.
- **System UI font, five sizes, three weights.** 22/600 page title, 15/600 section, 14 body, 13 supporting text, 12/500 labels. Weights 400, 500 and 600 only.
- **Selection is shown by weight and a neutral fill.** No coloured side bars, no rounded pill highlights. The sidebar is text only: the current item is white and 600. View tabs are underlined.
- **Hierarchy comes from size, weight and space**, not from colour or boxes.
- Long names shrink with an ellipsis; dates and versions that do not need to be read every time go in the tooltip.

## Other file types (built 12 Nov 2026, branch `sharing`)

Every accepted type ends as a PDF and then goes through exactly the same checks, marks, spare copies and tracing as an uploaded PDF. Outside people only ever get watermarked page images.

| Type | Extensions | How |
|---|---|---|
| PDF | .pdf | As before. |
| Word, OpenDocument text, RTF | .docx .docm .dotx .doc .dot .odt .rtf | LibreOffice to PDF. Macros are never run; a macro file gets the note "Macros were not run and are not in the pages". |
| Excel, OpenDocument spreadsheet, CSV, TSV | .xlsx .xlsm .xltx .xls .xlt .ods .csv .tsv | LibreOffice to PDF, printed as the workbook's own page setup says. A CSV's pages are headed with its own name. Since 13 Nov they are also read into a layout and shown as sheets (see "Spreadsheets drawn as sheets"); the pages are kept for downloads and redaction. |
| PowerPoint, OpenDocument presentation | .pptx .pptm .ppsx .potx .ppt .pps .odp | LibreOffice to PDF, one page per slide. |
| Text, Markdown | .txt .md .markdown | Text read as UTF-8, UTF-16 or old Windows text and passed on as UTF-8. Markdown becomes formatted pages (headings, lists, tables); raw HTML in it is shown as text and images become their description, so nothing is ever loaded. |
| Images | .png .jpg .jpeg .tif .tiff .webp .gif .bmp | Pillow, in a child process with its own 1.5 GB memory cap. Camera orientation applied, then only the pixels are kept: location, camera, dates, comments, colour profiles all dropped. One page per frame (multi-page TIFF, animated GIF), at most 100. Larger than 80 megapixels, more than 25 times longer than wide, or more frames are refused. Photos longer than 3000 px are shrunk (pages are drawn 1224 px wide). JPEG and HEIC stay JPEG; everything else is stored losslessly. |
| HEIC | .heic .heif | Refused for now, see Packages. |
| Refused with a reason | .zip .msg .eml .xlsb .pages .numbers .key, anything else | Each gets a sentence saying what to send instead. |

Checks before anything is opened (`dataroom/pipeline.py`): type by content, not name (ZIP, legacy Office container and image signatures; the streams inside a legacy Office file say whether it is Word, Excel or PowerPoint; an old .doc named .docx is read as what it is). ZIP-based documents are checked without unpacking: the parts their type must have (`word/`, `xl/`, `ppt/` and `[Content_Types].xml`; the ODF `mimetype`), at most 20,000 parts, 1 GB unpacked, and no part over 10 MB that expands more than 200 times (a zip bomb); encrypted parts and paths with `..` are refused. A password-protected Office file is named as such. Text files over 20 MB are refused.

**The document service** (`dataroom/convert.py`, `deploy/dataroom-convert.service`). LibreOffice and the image decoders never run inside the API. The service runs as its own Linux user `dataroom-convert`, with `PrivateNetwork=yes` (no network at all), `ProtectSystem=strict`, `NoNewPrivileges`, no capabilities, `MemoryMax=1536M`, `CPUQuota=200%`, and a file system in which `/srv` (the app, `.env`, the encrypted store), `/home`, `/root`, `/var/lib` and the database socket do not exist. Its only writable folder is the spool, `/srv/dataroom/var/convert`, owned by the group `dataroom-convert`, which the `dataroom` user is also in. The API drops a job there (`input.<ext>`, then `ready`), the service claims it by renaming `ready` to `taken`, and writes `out.pdf` or `error.txt`, then `done`. The API waits up to 5 minutes; if the service has not touched `.alive` in 30 seconds the upload is refused at once with "The document service is not running". Each LibreOffice job gets a fresh profile with macros off, link and field updates off. `systemd-analyze security` rates it 2.1 ("OK"). Tested: a document whose section links to `/etc/hostname`, to a file in `/srv` and to another file in the spool came out without the linked text. Time on this server: about 1.3 to 2 s per Office file, 0.2 s per image.

**Originals.** A converted upload exactly as it came is kept, encrypted with its own key like everything else, at `files/<file id>/original/<random>.<type>` in the store, next to the PDF made from it. It is recorded through `set_original()` in `file_original` (migration 009), the same table the editor opens files from, so an uploaded .docx can be edited. Since migration 020 a PDF's original is kept too (staff "Download original" gets exactly the bytes sent); a redacted version has none. Originals are never served to outside people.

Still planned for other types:

| Type | How | Package, licence | Notes |
|---|---|---|---|
| Excel models people need to scroll | Spreadsheet viewer: read cells server-side, draw the grid as marked tiles | python-calamine (MIT) for values, Pillow for drawing | A printed PDF of a wide model is unreadable. Formulas hidden unless the person has Download original. About a week. |
| Text, CSV, code | Syntax-coloured, monospace, line numbers, to PDF | Pygments (BSD-2) and Gotenberg's Chromium | Same 5% watermark, which does not get in the way of code. About a day. |
| Scanned PDFs | Add a text layer so they can be searched | OCRmyPDF (MPL-2.0) with Tesseract (Apache-2.0) | Needed before a search box makes sense. |
| ZIP | Unpack in the worker with limits on count, size, ratio and nesting; each file goes through the path above | Python standard library | Zip bombs blocked by the limits. |
| Outlook .msg | Not planned: the common library (extract-msg) is GPL-3.0 | | .eml works with the standard library. |
| Video, audio | Not planned | | |

The licences in this table are from memory, not from reading each package's licence file. Read it before adding the package.

## Editing: plan

"Editing" can mean four things. Recommended order:

1. **Versions** (staff, built 12 Nov): upload a new version of a file in place. Comments, history and access stay; everyone's marked copies are rebuilt; outside people see "Updated" with the date. Rename and move are already built. About 2 days.
2. **Redaction** (staff, built 12 Nov): draw boxes on pages in the viewer, or search for a word and redact every hit. The server makes a new version in which those pages are re-drawn as images with the boxes burned in, so the text is really gone, not covered. Uses pypdfium2 and pikepdf, already in the stack. The most useful editing feature in a data room. About 4 to 5 days.
3. **Markup tied to comments**: a highlight or box on a page area, attached to the comment thread. Today threads are tied to a page; this ties them to a place on it. About 2 days.
4. **Editing files in the browser** (staff only, built 12 Nov, see below).

## Editing in the browser (built 12 Nov)

Staff can edit Word, Excel, PowerPoint (and the older and OpenDocument formats, RTF, CSV), Markdown, text and PDF files in a document tab, and make new blank ones with "New" in the Files tab. Research and licences: `docs/research/editing.md`.

- Office files open in Collabora Online inside our tab. Collabora talks WOPI to our API (`/wopi/files/...`) with a token that lives 8 hours at most, belongs to one staff person and one sign-in, and dies when they sign out. Its own autosaves go to a private working copy (`edit_draft`); only "Save as new version" makes a version. Readers never see a half-finished edit.
- Existing editors only, no editing tools of our own (Ram, 12 Nov). Office files: Collabora with its menus, toolbar, ruler and sidebar button, minus what leads out of the room. PDF: see "Editing the words already in a PDF" below; the stock PDF.js viewer stays as the "Fill in and sign" tool (text, drawing, highlight, image, signature on top of the page). Markdown: TipTap with a Google Docs style toolbar and a Markdown view. Text: CodeMirror. The shell around them is only the file name, Saved or Saving, the version note, Save as new version and Close.
- Every save goes through `add_version()` with source `edit` and the optional note, so marked copies rebuild and outside readers see "Updated". A save based on an older version is refused.
- The original file (the .docx, .md and so on) is kept encrypted next to the PDF in `file_original` (migration 009). Uploads that are not PDFs should store theirs the same way: call `set_original(file, version, kind, storage_key, wrapped_key, aad, bytes, sha256)` in the same transaction as the version. Staff who can upload or edit in that room may call it for any version; someone who created the file (`files.create`) or an outside uploader may call it for version 1.
- Collabora is the converter for edited files (Office and Markdown to PDF), so Gotenberg is not needed for these.
- Outside people get 403 on every staff edit route and 404 on `/office/` unless they hold an opening of their own (below); the converter and admin paths of Collabora are refused for everyone.

## Office files for outside people (built 12 Nov, migrations 012 and 013)

Ram, 12 Nov: "first no access and if given access we will decide what type of is it only view or edit ... by default we will keep view only". Outside Edit: "Build it, off by default". Extras per group: "Can comment and ask", then "seeing their own firm's comments".

- A group starts with no access. Giving a folder (Access tab) or a file (Share) offers View only, the default, or Edit. Edit is stored as View only plus `can_edit` (folder_perm, file_perm); it never comes with downloading. An entry on the file decides Edit for its group or person, so Viewer on a file overrides Edit from its folder.
- Outside readers see Word, Excel and PowerPoint in the same viewer as every other file: their marked copy, with the same visible mark, the same dot code and invisible layer (so Trace a leak works on them), and the same comments panel. Ram, 12 Nov: one look for every file type. (Migration 012 first opened Collabora read-only for readers; it drew its own diagonal mark, carried no dots and showed its own comment cards. 013 removed that: the database refuses an Office opening to anyone without Edit.)
- Outside people given Edit edit in Collabora. Each opening is its own document there (`/wopi/guest/{token id}`), so editors never share a session, a cursor or a name list. Collabora paints their email and view code across every page (WatermarkText); print, download, export and the clipboard are cut in the websocket relay, and the comments saved inside a Word file are neither shown nor added to there (comments live in our panel).
- Access is checked again every 15 seconds while a document is open, by the relay and by the page: taking Edit or access away, pausing the person or signing out closes it, and the page reopens the file in the viewer.
- An outside editor's autosaves go to their own working copy (`guest_draft`, one per person per file); "Save as new version" makes it the next version through the same checks as any upload, recorded under their name.
- Per group, set on the Access tab under the folders: "Comment and ask" and "See their firm's questions", both off for a new group. Groups made before 12 Nov keep asking (they could already). The room switch for questions and each file's own switch still apply.
- Not done: while an outside person is editing, the pages are Collabora's pictures, so they carry Collabora's mark (email and code) and not our dot code; Trace a leak cannot name the person from a screenshot taken while editing. Reading time per page is not recorded while editing.

## Files upgrade: what ShareFile had that we did not (built 12 Nov, migration 014)

Ram, 12 Nov, after Alex's ShareFile walkthrough: build what ShareFile does that the data room does not, and make folder handling easy. Each new component is designed in the Figma file first (`design/figma/FILES_UPGRADE_SPEC.md`), and the app follows it. The plan and the API are in `docs/FILES_UPGRADE.md`.

Ram's picks:
- a Portfolio company room type;
- downloads as a marked PDF only, switched on per folder by staff;
- firm rows in Access, with one person settable apart from their firm. No per-person grid.

For the rest, my recommendations stand.

**Not copied from ShareFile:**
- the seven-checkbox grid per person, which mixes what people can do with what staff want to hear about;
- Tutorials, Shortcuts, the Templates catalog, Projects, File Box and the Inbox (Alex: unused);
- Clone user, because groups already do that.

- **Subfolders.**
  - Any depth (Ram, 12 Nov: "no restrictions, a folder can have more folders"; migration 015). The database keeps only two rules (`folder_tree_check`): a folder stays in its room and never goes inside itself.
  - A subfolder follows the folder above it. On a subfolder, each firm can be set to No access, View only, Edit or Upload; no entry means "same as the folder above". A `folder_perm` row with no level is an explicit No access.
  - Everything is read through one rule, `folder_level_core`:
    1. an entry for the person on the folder, or the nearest folder above it, decides;
    2. otherwise each firm's nearest entry counts, and the highest wins.
  - `can_view`, `can_upload`, `my_level`, `file_level_core` and `file_edit_core` all go through it, so row-level security, the viewer, the Office editor and the access screens agree.
  - An outside person who can see a subfolder but not its parent sees it at the top. The parent's name never reaches them.
- **Folder numbers come from position**, counted over the folders the viewer can see. So they never skip, and never hint that hidden folders exist. That replaces the old "your numbers skip" warning. The default deal template lost its typed numbers ("Financials", not "01 Financials"). A name that starts with its own number keeps it and gets no second one.
- **Deleting a folder** works only when it's empty: no files, no subfolders. The folder is marked removed, not erased, so files in the room's bin keep their folder.
- **One person set apart from their firm** (`folder_person_perm`). In the folder panel, a firm row expands to its people. Each person can be Same as firm, No access, View only or Edit, and it carries down to subfolders. An entry on a single file still beats any folder setting.
- **Downloads (`folder.downloads`, inherited, off by default).**
  - Staff switch a folder to Marked PDF.
  - Outside people then download a PDF of their own marked copy. The pages are the same images the viewer serves, stored losslessly (Flate), so the visible mark, the dots and the invisible layer all survive, and Trace a leak works on a downloaded page.
  - Staff download the file as uploaded.
  - Every download is in Activity (`file.downloaded`). The person's Edit level never adds download.
- **Folder and room alerts.**
  - Staff tick "Email me when someone opens a file / downloads / uploads" on a folder (subfolders included), or on the whole room.
  - Only what people outside Surge do sends an email: at most one per alert, kind and person every 12 hours.
  - The per-file "notify me when someone opens it" stays as it was.
- **Stars, recent files and search.**
  - A star on any file or folder.
  - Home shows Recent files (the last 8 a person opened, from the audit log) and Starred, for staff above the Rooms table and for outside people above their rooms.
  - The sidebar search ("/" focuses it; results drop down under it) finds file and folder names in every room the person can see. The database decides what that is, and drafts and other firms' uploads never show to outside people.
- **Share a file with a new email.** From the Share dialog, an address not yet in the room gets "Invite to this file only".
  - They join a group named after their firm that has no folder access, and the file is shared with them alone (View only or Edit, optional end date, optional message in the invitation).
  - They sign in and accept terms like anyone else. There are no anonymous links, so every view stays traced.
- **Notify people.** After Publish or a new version, staff can email everyone outside Surge who can open the file now, with an optional note. It's one email per person naming the file; the file is never attached.
- **Portfolio company rooms** (`room.kind = 'portfolio'`).
  - Template: "Reports from Surge" (the company views it) and "Reports to Surge" (the company uploads there). The template is editable in Settings like the other two.
  - What the company uploads goes into a subfolder for its month ("2026-11"), made when needed, as Alex's ShareFile folders do by hand.
  - The person who makes the room gets an upload alert for it.
- **Time zone** per person on the Account page. Dates show in it; with none set, the browser's zone is used.

## Not built yet

Not yet in the web app, though the prototype had them: several documents side by side, page thumbnails. Microsoft sign-in for staff (needs an app registration from Surge; staff use the emailed code for now). Real email sending (messages go to `/srv/dataroom/var/mail.log`). HEIC (licence decision). (ZIP unpacking will not be built: see No archives.) Markup tied to comments. Portal event sender (events queue in the outbox). TLS reverse proxy and per-address rate limits (only share links have one so far). Backups. Clean-up of failed or outdated copies. Comparing scanned versions (the OCR text that search reads is there for every version since 025; the comparison does not read it yet). Comparing spreadsheets (they are shown as sheets; see Version comparison).

## Open questions

1. Whether markup tied to comments is wanted (versions, redaction and editing are built).
2. Where it will be hosted on Surge's side, which decides the storage provider and the key service.
3. Resolved 12 Nov 2026: room access is per person (all rooms, or only the rooms they are added to). See Roles, permissions and room access.

## Editing the words already in a PDF (12 Nov, Ram: "a full editor experience")

Ram asked for this before and the PDF.js editor did not do it: it can only add text on top of a page. Now:

- **Edit** on a PDF opens it in the Office editor (Collabora) as a drawing in which every paragraph is a text box: click into it and type, and the paragraph rewraps inside its own width, as in Docs or Acrobat; move it, change its font or size, replace an image, add shapes. The editor's bar has a second tool, "Fill in and sign", which is the PDF.js editor as before.
- **Paragraphs, not lines (13 Nov).** Ram: line-by-line editing "is so slow and also confuses users"; he chose this over a commercial SDK (Apryse, Nutrient) or the ONLYOFFICE trial for now. LibreOffice's import gives one box per line, so `dataroom/pdfedit.py` joins lines that are clearly one paragraph (same style and size, same left edge, an even pitch, not cut short) into one box with the measured line height, the width of its longest line, a first-line indent where the first line sits in or out, justification where the original's lines all end at one edge, and a soft hyphen where a word was hyphenated at a line end. Design and prototype: Fable (docs/research/fable_viewer_and_editor.md).
- **Nothing moves on opening.** Each merge is checked by exporting the merged drawing and reading every line back from where it sat; a paragraph that comes back different gets one more try with slightly more or less width, and otherwise stays as line boxes. On a test document with justified, hyphenated, indented, two-column, list and table text, 10 of 11 paragraphs merged and the one left as lines was tightly justified text whose font LibreOffice sets wider than the original. This adds one or two LibreOffice exports to the first opening of a version (about 1.5 s for a short letter).
- The drawing is made by LibreOffice's own PDF import (`draw_pdf_import`) in the document service (the same sandbox as uploads: own user, no network). Collabora's built-in PDF import was tried first and gives only pictures of the pages, so it cannot be used for this. The drawing is made once per version and kept encrypted (`files/<id>/drawing/v<n>.odg`); the first opening takes a few seconds.
- Saving makes the next version as for any edit: the PDF readers see is printed from the drawing, checked like an upload, and the drawing is kept as that version's original, so the next edit carries on from it.
- Round trip checked on a 20-page specification: the saved PDF matches the original page for page by eye.
- Limits: text reflows within a paragraph but never pushes the paragraphs below it down (as in Acrobat); paragraphs the check could not reproduce, and table cells of one line, stay line by line; a scanned PDF has no text to change until it has been through OCR; fonts the server does not have are replaced by the closest metric match. Outside editors still edit Office files only.

## Folders, grid view and search (12 Nov, Ram: "it should feel like Google Drive")

- The word "subfolder" never appears; everything is a folder. Folders nest to any depth (migration 015).
- Grid and list views; the grid shows the first page of each file (`GET /api/files/{id}/thumb`), 240 px wide, made from a finished marked copy of the current version and kept encrypted per version. At that width body text is a blur, so it is not counted as a page view. People who cannot see the file get nothing (the same answer as "not ready yet"), and the page shows the file-type icon.
- Search sits on the page, not in the sidebar: in a room it searches that room (`GET /api/search?q=&room_id=`), on Rooms and Home it searches everything the person can see.

## Sharing, the Notion way (13 Nov, Ram: "if we are giving just a file or the whole folder, like that option"; migration 016)

Research behind it: docs/research/products/ (data rooms, Drive/Box/Notion/SharePoint/Egnyte, engineering write-ups, open source).

- **Scope when inviting.** From a file's Share: "This file" or "Everything in {folder}". The second is a person entry on the folder, so it covers folders inside it and anything added later. Folders have their own Share with the same invite.
- **Where access comes from.** Every row in Share says it: "From Financials" (the nearest folder with an entry for that firm or person) or nothing when set on this item. Inherited access is changed only where it is set ("Change on Financials"), as in Box. Nothing diverges silently.
- **Ask for the whole folder.** Someone given one file sees it under "Shared with you"; the file carries its folder's id (never its name), so they can ask for the folder it is in.
- **Access removed here.** A firm set to No access on a folder while it has access from above is listed apart with one-click Restore (deletes the entry), as Drive does.
- **End dates per entry.** A folder entry (firm or person) can end on a date. Past it, the entry counts as not there and the folder above decides again. Files already had this.
- **Asking.** An outside person can ask for a whole folder, for a file, or for Edit on a file they can view, with a note. Only someone already in the room is stored; anyone else, or an id that does not exist, gets the same "ok", so asking never reveals anything. One open request per person per item; asking again replaces the note. The room's creator is emailed.
- **Answering.** Staff with access rights approve with a level (preset to what was asked) or decline, with an optional message that goes in the email. Approving adds a person entry on that folder or file. The last five answers stay visible in Share.
- **Levels outside Surge** stay three plain words: View only, Edit, No access. Comment is not a level; the per-firm switch stays.
- **View as {firm}** (every serious data room has it): staff see the Files page exactly as one firm sees it, read-only. Entering and leaving are both in the audit log.

## Sharp pages on any screen (13 Nov, Ram: "users have big screens", migration 017)

Pages were drawn once at 1224 px and the browser stretched them, about 1.6 times on a Retina or 4K screen, so text looked soft. Ram chose screen-resolution images over sending the PDF itself (a PDF can be saved and has no mark per person). Design: Fable (docs/research/fable_viewer_and_editor.md).

- The viewer asks for each page at the number of device pixels it covers, rounded to a 64 px ladder from 768 to 4864, in full-width strips of 1024 px fetched as they come near the screen. The page is laid out at that width, so the browser never resamples it. While a sharper width loads (zoom, resize, another monitor) the picture already shown stays until every strip has arrived.
- Each strip carries the same visible line (scaled to the page) and dot code as before. The invisible layer is still made at 1224 and scaled up, so Trace a leak reads it as before.
- What was sent is no longer kept as a file per visit and page: the recipe (version, page, width, copy, code, line) and a hash of each strip go into `page_sent`, and tracing rebuilds the page and checks the hash. Visits from before keep their stored pages.
- The page limit counts distinct pages a minute, since one page is now several requests and zooming fetches it again.
- Downloads (marked PDF) are built at 1728 px.

## Search inside documents and OCR for scans (13 Nov, branch `search`, migration 025)

Research behind it: docs/research/products/open_source_heavy_builds.md, ranks 2 and 3.

**What people get.** The Search box on a room (or on Rooms and Home) now also lists pages whose text matches, under "Inside files": the file, "Page 4" and its folder, and a line of the page with the matched words in 600. Clicking one opens the viewer at that page with every place the words appear marked in sky blue, and a slim bar under the toolbar: "3 matches for "ebitda" on pages 2, 4", with previous and next page and a close button. Words match in any form ("showing" finds "shown"); a search with digits or signs also matches as typed inside the text ("4,250" finds "4,250,000"). Plain words skip that pass over the text, which is the slow part. When nothing matches exactly, a one-word search is retried for close spellings, so an OCR misreading still turns up, and the list says "Close matches inside files". The redaction panel's Find text now works on scanned pages too.

**Who can find what.** Exactly the files the person could list, by the same database rules (row-level security on `doc_chunk`, which defers to `file`'s rules and to the current version). Outside people never get a hit, a snippet, a count, or a difference in time from a file they cannot see. Two points that were measured, not assumed:
- In PostgreSQL 16 the text-match operators (`@@`, `ilike`) are not "leakproof", so under row-level security an index on the text cannot be used before the access check anyway. There is no text index; the query starts from the files the person can see and reads their pages by primary key. Full scans, bitmap scans, and hash and merge joins are switched off for that statement (`search.PLAN`), so the only plan left loops over visible files, and no plan can read a page of a hidden file. The joins are switched off as a precaution: with 20,000 pages in a hidden file, the test now also checks that the lender's search reads exactly as many page rows as before, after `analyze`. `tests/test_search.py` checks this from Postgres's own counters: a lender's search reads the same 5 page rows before and after a 60-page file they cannot see is added.
- So search costs time in proportion to the pages a person can see, not to the room. Measured on the busy server with 20,000 dense pages added to a file only staff can see:
  - a lender's search (the whole `/api/search` call, median of 5, two runs) took 1.36 to 1.49 s, against 1.39 to 1.55 s before the pages were added;
  - for the page query alone, 0.75 to 0.81 s against 0.79 to 0.82 s;
  - staff, who can see those pages, took 1.0 to 1.1 s for a word and 1.8 to 1.9 s for "4,250", which also reads the text itself.
  
  Most of a lender's time is fixed cost (access rules and planning), not pages; it was not tuned here.

Tested for: a file shared only by a person entry, an entry that has ended, No access set on a folder, a file hidden from one person of a firm, a file not yet published or unpublished, a file whose access end date has passed, a paused membership, another room, and another person's viewer session (marks).

**Where the text comes from.** Each version is read by the job pools (`dataroom/jobs.py`) once it is Ready and the virus scan has passed it: an `index` job (pool "index") reads every page with pypdfium2 and stores, per page, its text (`doc_chunk.body`, with a stored `tsvector`), its words with their boxes in page-width units, and whether the text came from the file, from OCR, or neither. If any page needs OCR, it queues an `ocr` job (pool "ocr"), which has those pages OCR'd and reads the version again. Office files are read through the PDF they are turned into at upload. The scan passing a version queues it (a trigger on `file_gate`, migration 025); files already in rooms are queued once with `scripts/search_backfill.sh`.

**Fitted into the upload gate (merge of main, 13 Nov).** Main left two after-pages stage slots for this branch (`worker.register_stage("ocr" | "index")`, between Preparing pages and Ready). They are not used; reading runs as its own jobs after Ready instead:
- **Ready is not held up by OCR.** At the measured 3.4 to 7.2 CPU s a page, a 100-page scan would sit in "Reading text" for 6 to 12 minutes before anyone could open it. As jobs after Ready, the file opens at once and its digital pages are searchable within seconds; scanned pages follow.
- **Every version goes the same way.** Redactions, edits in the browser and restored versions never pass through an upload's stages; they are read exactly like uploads.
- **Never unscanned or held bytes.** A held file never gets a version, so nothing of it is read. A version recorded while clamd was down ("Not scanned yet") gets a text row marked `waiting` and no job; the job is queued when a rescan passes it. The index job checks again before reading, and the backfill skips such versions. Already-read pages of a version held for its scan are found by nobody outside Surge (`file_scan_held` in the page rule and in the search query; tested).
- **Search follows share links**, because their access is a person entry on the file, which the page rule already reads (tested: a link user finds that file's pages only, and nothing once the link is ended).
- The `index` and `ocr` pools are main's (0 to 2 and 0 to 4 workers, growing with their queue). An ocr job mostly waits on the document service, which does the OCR in its own `ocr` pool, next to its check and convert pools (`VDR_OCR_WORKERS`, default 1). An ocr job's lease is 20 minutes, renewed after each batch of 10 pages, since one batch may wait behind others; everything else keeps the 5-minute lease.
- The worker reads only checked PDFs (the version, and what the OCR service sends back after `pipeline.clean_pdf`), as the marks pool already does; it never parses an upload.

**OCR only where needed.** A page is sent to OCR only if its own text is missing or useless: fewer than 25 letters and digits on a page with ink on it, more than 30% unreadable characters, or a page that is mostly a picture with under 200 characters on it (a scan with a Bates stamp). Each page records which (`doc_chunk.source`, `ocr_reason`). OCR runs in the no-network document service (`convert.py`, job kind `ocr`) in its own pool (`VDR_OCR_WORKERS`, default 1), so a 300-page scan never holds up a check or an Office conversion, in batches of 10 pages, one Tesseract thread each. The worker keeps its job alive while it waits.

**The original is kept.** OCR output is a separate encrypted file (`files/<id>/text/v<n>-<hex>.pdf`): the version's own PDF with only the OCR'd pages replaced. Every page anyone sees is still drawn from the original. The OCR copy is used only for search, the viewer's marks, redaction Find and text selection. Before using it, each OCR'd page is checked to have the same shown size as the original to within 1 pt; otherwise it is refused. Measured on the Mac: OCRmyPDF keeps the shown geometry for a plain page, a page with a CropBox, and a page with /Rotate 90, and found words land within 0.3% of the page. OCR text boxes sit up to 10 px (at 300 dpi) below the tops of capitals. On OCR'd pages, redaction and marks therefore use the full font height, measured to cover the ink with 0 px left showing. A redacted version is OCR'd again from the burned-in pages, so redacted words can no longer be found (tested).

**Without Tesseract** nothing breaks: digital pages are searchable, scanned pages are left unread, the file's text status is `partial`, and the redaction panel says some scanned pages could not be read. After installing, `scripts/search_backfill.sh --retry-ocr` reads them.

**What runs, and Ghostscript.** Since 13 Nov the server has Ubuntu 24.04's `tesseract-ocr` 5.3.4 (English, the 4 MB "fast" model), `ocrmypdf` 15.2.0, `ghostscript` 10.02.1 and `qpdf` 11.9.0, installed by apt after Ram approved. The service uses whichever OCRmyPDF it finds (`convert.ocr_command`):
- the system one (15.2) today. It draws pages with Ghostscript, which is AGPL-3.0. We run Ghostscript unmodified, as a separate program inside the no-network document service, and never offer it to anyone. As commonly read, the AGPL then asks nothing of our code, but Ram may want a lawyer's view.
- OCRmyPDF 17 from pip (`backend/requirements-ocr.txt`), if it is ever installed into the venv. It is then preferred, and it needs no Ghostscript at all: `--rasterizer pypdfium --pdf-renderer fpdf2`, checked in its source (`builtin_plugins/ghostscript.py`) and on a Mac with no Ghostscript. That is the way to drop the AGPL piece.

Three things found by running the real OCR on the server, each fixed and covered by a test that runs when OCR is installed (`tests/test_textindex.py`, `test_real_ocr_*`; `tests/test_search.py::test_real_ocr_end_to_end`):
- OCRmyPDF 15's default text layer ("sandwich") gives word boxes that stop short of the last letter: 50 of 785 dark pixels of a word were left outside the box. A redaction made from Find would have left part of the word showing. We use its `hocr` layer, which covers every pixel (measured), and on OCR'd pages the box is the full font height.
- OCRmyPDF 15 returns a page that had a CropBox as its whole sheet. The size check refused it, which is safe but leaves the page unread. Now the original CropBox is put back when the sheet is the same, and the result is checked again.
- A noisy 150 dpi scan read at its own pixels gave Tesseract no text at all. Drawn at 300 dpi first (`--oversample 300`), it read every line. This costs about twice the CPU on such pages; see below.
- The same tests found a fault in the upload pipeline (not new): `pipeline.clean_pdf` ran pikepdf's syntax check on the copy it then saved. On some files (OCRmyPDF 17's output, an xref stream with /Prev) that check leaves the copy without its page tree, and the saved file is empty. It now checks a second copy.

**OCR speed and accuracy on the server, measured 13 Nov** (`~/Work/surge-dataroom-ocr-bench/bench_server.py`, results in `server-result.json`). OCRmyPDF 15.2 with Tesseract 5.3.4, run exactly as the service runs it: one page at a time, one Tesseract thread, nice 5, on the 6-core 2.0 GHz EPYC. Pages are 12 Letter pages drawn from known text: 4 clean pages at 300 dpi, 4 poor pages at 150 dpi (1 to 2.5 degrees of skew, grey paper with faded ink, speckle, JPEG quality 50), and 4 pages of financial tables at 300 dpi (two 20-row tables, 9 to 10 pt, parentheses and percentages).
- **The server was busy throughout.** Load average was 2.3 to 4.7 on 6 cores. Postgres was using 50 to 100% of a core, from other branches' test suites and from this branch's own search tests, which ran at the same time. ClamAV was resident at 1 GB, and a Python process at 15 to 20%. The figures are what OCR gets on this machine as it is shared today, not on an idle one.
- **CPU seconds per page, one worker:** clean 300 dpi 3.4 s; tables 300 dpi 2.9 s; poor 150 dpi 7.2 s, because it is drawn at 300 dpi and the noise costs Tesseract more. In a mixed batch of 10 the average is 3.8 s.
- **Memory per worker:** 77 MB peak on a clean page and 84 MB on a poor one, for OCRmyPDF, Ghostscript and Tesseract together. A 10-page batch peaks at 106 to 111 MB.
- **Pages per hour,** each worker on a mixed 10-page batch at the same time:

  | Workers | Pages per hour | CPU per page |
  |---|---|---|
  | 1 | 960 | 3.8 s |
  | 2 | 1,980 | 3.6 s |
  | 4 | 3,360 | 4.0 s |

  Four workers do not quite reach four times one, because the machine is shared. The document service is capped at 2 cores (`CPUQuota=200%`) and shares them with Office conversion. With the default `VDR_OCR_WORKERS=1` that is about 950 pages an hour, so a 300-page scan takes about 20 minutes. Raising it to 2 needs the cap raised or checks and Office uploads will wait. OCR adds about 110 MB to the service, inside its 1.5 GB limit shared with the check and convert pools.
- **Accuracy against the known text:**

  | Pages | Characters right | Words right | Digits wrong | Numbers exactly right | Words findable | Numbers findable |
  |---|---|---|---|---|---|---|
  | Clean | 100.0% | 100.0% | 0 of 439 | 114 of 114 | 100% | 100% |
  | Poor, 150 dpi | 94.2% | 93.1% | 20 of 418 (4.8%) | 115 of 118 | 98.7% | 97.5% |
  | Tables | 99.7% | 97.4% | 8 of 4,485 (0.18%) | 641 of 660 | 100% | 97.9% |

  On poor pages most of the error is not misread letters. A capital letter is read for a small one ("Stayed"), which search ignores. On the most skewed page, lines are read in a different order, which counts as errors here but does not stop a search. In tables, the misses are adjacent numbers run together or a digit dropped in the densest columns. A misread digit cannot be found by its true value; close-match search helps with words, not numbers.
- For comparison, the Mac (Apple M2, OCRmyPDF 17, Tesseract 5.5.2, same model; M) took 1.8 s per page in a batch, at 167 MB, with the same accuracy on clean pages. Tesseract's published figure is 2.1 s for one image with this model on a 2.6 GHz i7 (P, tesseract-ocr.github.io/tessdoc/Benchmarks.html).
- The demo room (M): 0 of its 37 pages need OCR (6 PDFs and 9 Office files, all made digitally). Real rooms differ: signed contracts, certificates and leases are often scans.

**To deploy** (after the gate is deployed: migrations 018 to 024 and its units, see "Unit and config changes to make" under the upload gate). Nothing more to install.
1. Copy the code to `/srv/dataroom`, then `cd frontend && npm run build`.
2. Run migration 025 as the schema owner (`025_search.sql`; it only adds tables, a policy, two triggers and a function).
3. Units: `deploy/dataroom-convert.service` adds `VDR_OCR_WORKERS=1` to its `Environment=` line (copy it to `/etc/systemd/system/`); `deploy/dataroom-worker.service` is main's, unchanged. Then `systemctl daemon-reload`.
4. Restart `dataroom-convert`, `dataroom-worker` and `dataroom-api`.
5. Once, as the dataroom user: `sudo -u dataroom -H scripts/search_backfill.sh`. It queues every current version not read yet at backfill priority, behind uploads. Versions waiting for their scan are left for the rescan to queue.

`requirements-ocr.txt` is optional: it is the Ghostscript-free OCRmyPDF 17, should Ram prefer it.

**Trace a leak.** `textindex.find_pages(c, words_with_boxes, room_id)` takes the words read from a leaked photo or screenshot, each with its box in the leak's pixels. It returns candidate pages, best first: file, version, page, and the transform from leak pixels to the page. Pages are pre-ranked by how many of the leak's words they hold (rarer words count more). The best 40 are then voted on by word position, as `sheet.vote` does for sheets: pairs of words propose a scale and shift, and the candidate with the most words agreeing wins. Staff with `oversight.trace` in that room only; anyone else gets PermissionError.

It is wired into the Trace page as the one room-wide choice, **"Find it from the picture"** (`POST /api/rooms/{id}/trace/find`), shown when the document service says it can read pictures (`number_reader`), above the per-file choices. The picture is never decoded or read in the API: it goes to the document service as main's `numbers` job (check pool, a child process with a 1.5 GB cap and a 60 s limit, Pillow under a 40 MP cap, `ocr.py`), and one Tesseract reading gives back the pixels, the numbers and now also every word with its box (`ocr.parse_words`; the API checks each field before use, `convert.read_picture`). The words are matched to the room's pages (`find_pages`) and the files of the best pages (at most 2, each with at least 4 words where the page has them) are traced as if picked; the numbers are looked up among the room's spreadsheets (`trace_sheets`). Whichever names a reader wins. If neither does, the page match is reported when its words agree, else the sheet placed by its numbers: File, then Page and how many words matched, or Sheet, Cells and how many numbers matched. Main's sheet-only room route stays for scripts; the page no longer offers it separately. Picking a document by hand works as before (that path still decodes the picture in the API, as on main).

**What keeping positions costs** (M, the 20 OCR'd test pages in Postgres): a dense prose page of 484 words stores about 1.7 KB of text, 2.3 KB of search vector, 1.8 KB of words and 6.1 KB of boxes. Positions are therefore 7.9 KB of a 11.8 KB page, about two thirds. Averaged over prose and tables: 6.5 KB of positions per page, about 65 MB per 10,000 pages. Halving it is easy if needed: store boxes as 16-bit integers (1/10,000 of the page width) instead of 32-bit floats.

**Files.** `db/migrations/025_search.sql`; `backend/dataroom/textindex.py` (reading, OCR decisions, the OCR copy, find_pages), `search.py` (the query and snippets), changes in `api.py` (`/api/search` pages, `/api/sessions/{sid}/find`, redaction on the OCR copy), `worker.py` (index and ocr jobs, backfill), `convert.py` (the OCR pool), `api.py` `/api/rooms/{id}/trace/find`, `redact.py` (full-height boxes); `scripts/search_backfill.sh`; `backend/requirements-ocr.txt`; `frontend/src/Search.tsx`, `Viewer.tsx`, `App.tsx`, `Trace.tsx`, `styles.css`.

**Tests.** 38: 17 in `tests/test_textindex.py`, which needs no database (13 use the OCR double or none, 4 run real OCR when it is installed), and 21 in `tests/test_search.py` (access, plan, marks, redaction, versions, backfill, find_pages, timing, one end to end with real OCR, and since the merge with main: nothing read before the virus scan passes a version and nothing found by outside people while it is held, search through a share link and its end, and "Find it from the picture" on the Trace page, with the API unable to open a picture at all). Other tests changed for the merge: `conftest.py` sets `VDR_OCR=0` so other modules' uploads are read without OCR; `test_copies.py` and `test_uploads.py` allow for the index job that follows Ready; the convert claim test covers the three pools. **After the second merge of main (13 Nov, one run on the server, OCR and Tesseract installed): 347 tests, 346 passed, 1 skipped (main's `test_gate.py`, "no real clamd on this machine"), none failed, in 38 minutes while other branches' suites shared the machine. `npm run build` passed.**

**Limits.** English only (more languages are one apt package each and `VDR_OCR_LANGUAGES`). Handwriting is not read. Outside people who edit an Office file in the Office editor see no marks there. Each search reads every page the person can see. That is quick for a room's worth of pages, but staff searching every room at once pay for all of them (about 1 s per 20,000 pages, measured above). If rooms grow past about 50,000 pages, staff search will want a different design.
## Upload gate and background uploads (13 Nov 2026, branch `gate`, migrations 020 and 024)

Ram asked for a safety gate on every upload, hidden details removed from everything outside people can download, uploads that never make anyone wait, and memory used well with a pool of workers per kind of job.

### What happens to an upload

1. **The request only stores the bytes.** The page asks to start an upload (`POST /api/folders/{id}/uploads`, or `/api/files/{id}/uploads` for a new version), then sends the file in parts of 8 MB (`PUT /api/uploads/{id}/parts/{n}`, three at a time), each encrypted at once under `uploads/<upload id>/<n>`. Sending a part again replaces it. After a dropped connection the page asks which parts arrived (`GET /api/uploads/{id}`) and sends only the rest; a part that fails is tried again after 1, 2, 4, 8 and 15 seconds. `POST .../complete` checks every part is there and queues the first job; it returns at once. The old one-request upload (`POST /api/folders/{id}/files`) still works for scripts and goes the same way. Size limit (200 MB) and the zip-bomb limits are unchanged; a type we never accept is refused before a single part is sent.
2. **Stages, one job each** (`dataroom/worker.py`): `scanning` (clamd), `checking` (type, structure, active content, hidden details, in the sandbox), `preparing` (pages, in the sandbox; a PDF has none to make), then any registered after-pages stage (`ocr`, then `indexing`), then `ready`. A file that fails is `held`; a stage that could not run (the document service down, a crash three times) is `failed`, with one plain line, and staff can try it again (`POST /api/uploads/{id}/retry`).
3. **Only at Ready does the file get a version.** The worker records the first or next version as the person who uploaded it, through the same database functions the API uses, then publishes and emails people outside Surge if staff asked. Until then outside people see nothing: there is no version to open, and a new version of a published file leaves the current one in place until the new one is ready.

The order is **scan first, then check**, not "checking, scanning" as in Ram's list: nothing reads the bytes before ClamAV has.

### The gate

- **Virus scan** (`dataroom/scan.py`). ClamAV's `clamd`, a separate daemon reached over its local socket with `INSTREAM` in 1 MB chunks. Never linked or imported (GPL-2.0). Found: held as "Virus found (signature)", never opened, nothing of it kept. A file too big or too deeply packed for ClamAV to read in full is held too (`AlertExceedsMax`, decision below). Anything that is not a clear answer counts as **not scanned**, never as clean.
- **Scanner down: fails closed for outside people only.** The file goes on through the checks and staff see it with "Not scanned yet"; nobody outside Surge can open it (`file_scan_held()` is the first line of `file_level_core`, which every outside door goes through). Every minute the worker queues a rescan of unscanned files once clamd answers; a pass logs `file.scan_passed` and opens it. The one setting is **Settings, Security and sign-in, Virus scan, "Wait for the virus scan"** (`app_settings.scan_hold`, on by default, admins only, logged). Versions from before 020 have no gate row and are not held.
- **Checks in the sandbox.** Since 020 the API and the worker never parse an upload: identification, the zip-bomb checks, the PDF structure check and repair (qpdf, through pikepdf), the active-content removal and the hidden-detail removal all run in `dataroom-convert` (`dataroom/sandbox.py`, a child with a 1.5 GB address-space cap per file). Removed from PDFs: JavaScript, launch and other external actions, embedded files (also through `/AF` and `/EF`), XFA and form scripts, auto-actions on open and on each page, rich media.
- **Macros never run.** Office files are only opened by LibreOffice, to make pages, with `MacroSecurityLevel 3` and `DisableMacrosExecution` (tested). A macro on its own is not a reason to hold a file (`AlertOLE2Macros no`).
- **Every decision is in the audit log:** `file.upload_received`, `file.gate` (clean or not scanned, what was removed and flagged, or held and why), `file.blocked`, `file.version_held`, `file.upload_failed`, `file.upload_retried`, `file.upload_cancelled`, `file.scan_passed`.

### Hidden details (`dataroom/scrub.py`)

What people see never changes: pages are drawn from the file as uploaded. Removed only from what outside people get (the PDF pages come from, and the Office copy outside editors open):

- **PDF:** document properties (author, title, program, dates), XMP metadata, private application data (`/PieceInfo`), camera and editing details inside JPEG pictures (EXIF, XMP, IPTC, comments; the picture bytes are untouched). Tested: every page renders pixel for pixel the same before and after.
- **Word, Excel, PowerPoint (OOXML) and OpenDocument:** author, last edited by and other properties, company and manager, custom properties, comments and their anchors, Excel notes, shared-workbook history, the template path, and the names and times on tracked changes. Content is never deleted: **flagged, not removed** are the tracked changes themselves, hidden text, hidden sheets, rows and columns, and speaker notes. The older formats (.doc, .xls, .ppt, .rtf) cannot be rewritten safely here; they are flagged "could not be removed from this older format".
- **Images:** everything except the pixels was already dropped.

Staff see "Removed from this file" on the file's details, with what is still in the file below it. The original is kept as uploaded, for staff only ("Download original").

### The uploads panel (`frontend/src/Uploads.tsx`)

Like Google Drive's. Each file is in the list at once, greyed until it is ready, with its stage in plain words: Uploading 40%, Scanning, Checking, Preparing pages, Ready, or Held with the reason. A panel at the bottom right lists this session's uploads with real progress (bytes acknowledged by the server, per part) and can be minimised; it polls `GET /api/uploads?ids=` every 1.5 s. A row being sent can be cancelled; a failed one can be tried again; a ready one opens the file. Staff choose, while it is on its way, what happens when it is ready: leave unpublished, publish, or publish and notify (`PATCH /api/uploads/{id}`). A new version can notify people when it is ready. Leaving the page while bytes are still going asks first.

### Job pools (`dataroom/jobs.py`)

One queue, many pools. Each kind has its own pool, sized in `POOLS` (the one place), overridable with `VDR_POOLS="marks=2,ocr=0:6"`:

| Pool | Kinds | Always | At most | Cap per worker | Grows with its queue |
|---|---|---|---|---|---|
| scan | scan | 1 | 4 | 160 MB | yes |
| check | check | 2 | 4 | 160 MB | yes |
| convert | convert | 1 | 2 | 160 MB | no |
| marks | mark_copy | 1 | 3 | 1000 MB | yes |
| ocr | ocr | 0 | 4 | 900 MB (a guess; the OCR itself, 77 to 111 MB measured, runs in the document service) | yes |
| index | index | 0 | 2 | 512 MB (a guess, not measured in the worker) | yes |

A pool grows while its queue is longer than its workers and the memory budget (`VDR_RAM_BUDGET`, MB; default a third of RAM, 3072 in the unit) has room for another worker's whole cap; an extra worker leaves after 60 s without work. Each worker is its own process in its own cgroup with `memory.max` at its cap (the service has `Delegate=memory cpu`), and all pools together sit in `dataroom-jobs.slice` (`MemoryMax=3584M`), so one big file can kill only its own worker, never the API. Priorities: an upload someone is waiting on (10) before a spare copy (100) before a rescan or backfill (200). The OCR and search branch does not use the after-pages stage slots (`worker.register_stage`): reading for search and OCR run as `index` and `ocr` jobs after Ready, once the scan has passed the version (see Search inside documents).

**Postgres, not Redis, for the queue:** the job row is written in the same transaction as the stage it belongs to (an upload is never "scanning" without its scan job, and a job never outlives its upload); it is durable and backed up with everything else; it needs no new service, no more memory and no second place where the truth lives. Workers take jobs with `FOR UPDATE SKIP LOCKED` and sleep on `LISTEN vdr_jobs` (a trigger notifies on every queued job), so a job starts within milliseconds. Our rate is tens of jobs a minute. Redis may still earn its place for the page cache, rate limits and progress events; that is for the RAM pass after the merges.

### Measured (dev server, 13 Nov 2026, `scripts/measure_jobs.py`, each in a fresh process, while other branches' tests were running)

| Job | Peak memory | CPU time | Wall time |
|---|---|---|---|
| Worker process, idle | 84 MB | | |
| Scan, streaming to the socket (against tests/fake_clamd.py, not ClamAV): 1, 10, 50, 200 MB | 71 to 76 MB | 0.07, 0.07, 0.14, 0.46 s | 0.08, 0.08, 0.2, 0.7 s |
| Encrypting the parts, 200 MB, streaming | 76 MB | 0.5 s | 0.5 s |
| Check in the sandbox: PDF of 3, 100, 500 pages; hostile PDF; .docx; .xlsx; .pptx; JPEG | 122 MB | 0.6 to 0.8 s | 0.25 to 0.4 s |
| Convert, LibreOffice: .docx, .xlsx, .pptx | 216 MB | 1.5 s a file | 1.5 s |
| Convert, image | 122 MB | 0.2 s | 0.2 s |
| Marks (render and invisible mark): 1, 10, 30 pages | 781 to 788 MB | 20 to 26 s a page (PyTorch uses every core) | 5 s a page |

The marks job dominates: it is the one to give more workers when there is CPU, and the one whose cap matters. **ClamAV's own figures (published, docs.clamav.net, not measured here):** "upwards of 1.2 GiB of RAM simply to load the signature definitions", "upwards of 2.4 GiB ... for a short period each day when loading new signature definitions", and `ConcurrentDatabaseReload no` avoids the doubling at the cost of blocking scans until the reload is done; 3 GiB minimum, 4 GiB preferred for a machine running ClamAV alone.

**The real clamd, measured** (ClamAV 1.5.4, signatures 28181, on this server, 13 Nov 2026, `scripts/measure_clamd.py`, while other branches' tests were running). clamd keeps a cache of files it found clean, so only the first scan of a file reads it; these are first scans. A rescan of the same bytes takes 2 to 10 ms (about 1 s for 200 MB, which is the hashing).

| File | Scan | clamd resident memory |
|---|---|---|
| Idle | | 1,014 MB |
| EICAR test file | 9 ms, found ("Eicar-Signature") | no change |
| PDF, 3 / 100 / 500 pages (1.6 KB / 41 KB / 205 KB) | 19 ms / 1.3 s / 5.2 s | up to 1,015 MB |
| PDF with scripts, an attachment, XMP and a photo | 0.54 s | peak 1,165 MB |
| .docx, .xlsx, .pptx (small) | 25 to 223 ms | up to 1,022 MB |
| Images (JPEG, PNG, TIFF, WebP, GIF, BMP 2.9 MB) | 7 to 264 ms | up to 1,026 MB |
| Random bytes, 1 / 10 / 50 / 200 MB | 0.24 / 0.82 / 4.0 / 15.2 s | peak 1,025 / 1,034 / 1,044 / 1,072 MB |
| Real PDF of 198 MB (one large picture) | 17.2 s | peak 1,223 MB |

So: about 1 GB for clamd all the time, about 200 MB more for each 200 MB file being scanned, and up to about 17 s for the largest upload. Four at once (the scan pool's maximum) is about 1.9 GB. Many-page PDFs cost more than their size suggests (5 s for 500 small pages).

### ClamAV on the server (installed 13 Nov 2026 after Ram approved)

The coordinator installed `clamav-daemon` and `clamav-freshclam` 1.5.4, `qpdf` 11.9.0 and `ghostscript` 10.02.1. clamd runs from systemd's socket unit at `/var/run/clamav/clamd.ctl` (= `/run/clamav/clamd.ctl`, our default), group `clamav`, mode 666, about 1.0 GB resident; `StreamMaxLength 1024M`, `MaxFileSize 1024M`, `MaxScanSize 2048M`, `ConcurrentDatabaseReload no`; the original is `clamd.conf.orig`. Tested against it: `tests/test_gate.py::test_the_real_clamd_finds_eicar_and_passes_clean_files` (skips where there is no clamd) passes; the fake stays for every other test.

Found while testing against it:
- **clamd 1.5.4 answers `VERSION` with "COMMAND UNAVAILABLE".** `scan.version()` now asks `VERSIONCOMMANDS` next, whose answer starts with the same "ClamAV 1.5.4/28181/..." (the fake answers both; a test covers it). Before the fix every scan would have been "not scanned".
- **ClamAV's EICAR signature only matches a file, or a file inside an archive, that starts with the test string.** The fake finds it anywhere, which is stricter on our side; the real-clamd test uses a file that starts with it, and one inside a .docx past the first 1 MB.
- **Which processes open the socket:** the worker pools (scan stage and rescans, `dataroom-worker.service`) and the API (files it makes: a saved edit, a redaction, a new document; `dataroom-api.service`). The document service never does. Checked with `systemd-run` as user `dataroom` with each unit's hardening (nothing installed, nothing left running): both reach clamd with no `BindPaths` or `ReadWritePaths`, because `ProtectSystem=strict` makes `/run` read-only, which does not stop connecting to a socket. The document service's hardening also reaches it today; with `InaccessiblePaths=-/run/clamav` it cannot (checked).

### Unit and config changes to make (not done: /etc and the live units are untouched)

1. `/etc/systemd/system/clamav-daemon.socket.d/extend.conf`: `SocketMode=0660` (now 666, which lets any local account make clamd scan), as in `deploy/clamav/clamav-daemon.socket.override.conf`.
2. `dataroom-worker.service` and `dataroom-api.service`: add `SupplementaryGroups=clamav` (needed once the socket is 660; harmless before). The worker unit also gets `Slice=dataroom-jobs.slice`, `Delegate=memory cpu`, `VDR_RAM_BUDGET=3072`, `VDR_CLAMD_SOCKET=/run/clamav/clamd.ctl` and `ExecStart=... -m dataroom.jobs` (see `deploy/`), and `deploy/dataroom-jobs.slice` is new.
3. `dataroom-convert.service`: `InaccessiblePaths=-/run/postgresql -/var/run/postgresql -/run/clamav -/var/run/clamav`, and `VDR_CONVERT_CHECKERS=2`. With the search merge, also `VDR_OCR_WORKERS=1` on the same `Environment=` line (migration 025; see Search inside documents, To deploy).
4. `/etc/clamav/clamd.conf`: add `AlertExceedsMax yes` (not set now: clamd answers "OK" for what it could not read in full; decision 1), `AlertOLE2Macros no`, `MaxRecursion 17`; `MaxThreads 4` instead of 12 to match the scan pool. The current 1024M/2048M limits are fine for us.
5. clamd hardening drop-in `deploy/clamav/clamav-daemon.override.conf` into `/etc/systemd/system/clamav-daemon.service.d/override.conf`. `MemoryMax=2560M` from the measurements above. The first version also gave clamd a mount sandbox (`ProtectSystem`, `PrivateTmp`, `PrivateNetwork` and the like), and clamd then refused the socket systemd hands it. Ubuntu's AppArmor profile for clamd cannot name a socket bound outside the service's own mount namespace ("disconnected path"), so it blocks clamd's `getsockname()` and clamd thinks it was given no socket. Tested one directive at a time on a throwaway socket-activated copy (13 Nov 2026). The drop-in now keeps only directives that create no mount or network namespace, and AppArmor plus the `clamav` user give the file confinement. With it, clamd found EICAR over the socket. The deploy ran with the resource lines only until this is installed.
6. freshclam: `Checks 12`, `NotifyClamd /etc/clamav/clamd.conf` (`deploy/clamav/freshclam.conf.settings`).
7. Then `systemctl daemon-reload`, restart the socket, clamd and our three services, and run migration 020. Until then the live room has no virus scan; once 020 runs, "Wait for the virus scan" is on by default.

### With the sheet view, share links and version compare (merged from main, 13 Nov 2026)

- **Sheet layouts are made in Preparing pages.** For an upload, `worker.sheet_stage` asks the document service for the layout right after the pages are made, from the same checked bytes (a CSV after it was made UTF-8), and keeps it encrypted with the upload; `finish()` records it with the version at Ready (`set_sheet_layout`, granted to the worker in 020). It never runs before the scan and the checks, and a held file never gets a layout or tiles. While clamd is down a workbook goes on to its pages and its layout for staff, like any file, and outside people get neither until a rescan passes. An edit saved from the Office editor is scanned as saved before it is turned into pages or a layout. `backfill_sheets` skips any version the scanner has not passed.
- **Share links follow the scan hold** with no change of their own: what a link gives is a person entry, and every door still goes through `file_level_core`, whose first line is the scan check (019 and 022 do not redefine it). A link to a file still on its way leads nowhere until Ready (the file is not published), and to a file held for its scan shows nothing until the scan passes. Tested.
- **Comparing versions refuses one the scanner has not passed**, for everyone (migration 024 adds the line to `can_compare_version`, so the list, the comparison and every page fetched all follow it). Staff are told "Version N has not passed the virus scan yet". A held file never has a version to compare.
- **Migration order.** 020 sits between main's 019 and 022 (021 was the search branch's; it is 025 since that merge, so it runs after 024 everywhere) and applies in either order: it touches nothing 022 makes. The compare rule needs 022 first, so it is its own migration, 024 (023 is taken by the share-links edit branch).

### Tested (13 Nov 2026, on the server, test database, throwaway copy)

After merging the sheet view, share links and version compare from main: full suite 300 passed, none failed or skipped (one run, 13 Nov 2026). Before that merge: full suite 226 passed, none failed or skipped, including `tests/test_gate.py` (13, one against the real clamd) and `tests/test_uploads.py` (13: parts resumed after a dropped connection, stage order, Office files through Preparing pages and the index hook, nobody outside before Ready, held file and held new version, scanner down failing closed and the setting, a failed stage retried, publish and notify chosen on the way, cancel, priorities, pools as processes). In headless Chrome against a throwaway instance with the real clamd and the real job pools: a 199 MiB PDF sent in 8 MB parts with the connection cut at 42% (it went back to 36% and finished), "Publish" chosen while it was sending, then Scanning (4 s), Checking (18 s), Ready; the lender saw nothing until Ready and the file at Ready, published. The panel minimised, in dark mode and at phone width looked right.

### Decisions for Ram

1. **Held when too big to scan in full** (`AlertExceedsMax yes`). The other choice lets such a file through as scanned.
2. **"Wait for the virus scan" can be switched off** by an admin. Remove the switch if it should never be off.
3. **Tracked changes stay in the outside copy, flagged.** Accepting them automatically would change the content, which we never do.
4. **Hidden sheets, rows and speaker notes stay, flagged.** Same reason.
5. **Not removed yet:** custom XML parts and printer settings inside Office files; embedded objects' own properties; and the drawing (.odg) kept when a PDF is edited in the browser, which is not an upload type and so is not run through the Office check (its pages are).
6. **Rendering is still outside the sandbox.** pdfium draws pages of the clean PDF in the worker and the API (for marks and pages). The clean PDF is one we wrote, but a pdfium bug could still be reached through it.
7. **Other branches redefine `file_level_core`.** Whichever migration lands after 020 must keep its first line, `if file_scan_held(f) then return null; end if;`. The same for `can_compare_version` after 024.

## Version comparison (13 Nov 2026, branch `redline`, migration 022)

Research: docs/research/products/open_source_heavy_builds.md, rank 5 and section 3.5. It should feel like Word's Compare or Google Docs' compare.

- **What it does.** From a file's Versions (or the Compare button in the viewer) pick an earlier and a later version. The two open side by side as pages: on the earlier one removed words are struck through, on the later one added words are underlined, both in a dark sky blue with a light wash behind them, as Word marks revisions. A paragraph that moved is drawn with a double strike where it left and a double underline where it arrived, and listed once as "Moved". The two sides scroll together, aligned on unchanged text. A list down the side counts the changes and jumps to each one (click, or `[` and `]`); the change is outlined on both pages, and where one side has nothing (an addition, say) a caret shows where it would have been.
- **How changes are found** (`backend/dataroom/redline.py`). The words and their boxes come from each version's PDF through pypdfium2. Lines are matched first with `difflib`, then words inside the lines that differ, so a long agreement compares in well under a second. Changes a word or two apart are joined, as Word does, and a removed or added sentence is slid to sentence boundaries so it is marked as the sentence. A removed run and an added run of 8 or more words that are at least 90% the same are a move. Quotes, dashes and a word broken by a soft hyphen at a line end compare as the same text. The result is worked out once per pair of versions and kept encrypted (`compare/<file>/v<a>-v<b>-r<recipe>.json`); a change to the method raises the recipe number.
- **File types.** Anything that becomes a PDF with text: digital PDFs, and Word files through the PDF made from them at upload (two Word drafts give the same seven changes as their PDFs in the tests). Slides compare through their PDF pages, which works but reads like a printout. Spreadsheets are not compared for now: since the sheet view (migration 018) they are shown as sheet tiles, not pages, and a comparison of their PDF pages would not match what readers see. Compare is hidden for them (the kinds in `sheet_api.SHEET_KINDS`) and the API answers "Spreadsheets cannot be compared yet. They are shown as sheets, and comparing them cell by cell is not built." Comparing cells would build on the sheet layout (text of every cell, by sheet, row and column) and draw the changes into tiles.
- **Scans** (fewer than 20 characters on more than half the pages) say plainly: "Version 1 is a scanned document, so its words cannot be compared yet. Comparing scans needs text recognition, which is being built." No visit is opened. OCR is on another branch; once a version has a text layer it compares with no change here.
- **Who can compare.**
  - Staff who can work in the room: any two versions, including a staff role with read-only access. Changing the room setting needs room settings rights.
  - Outside people: only when the room allows it (Room settings, Versions, "Outside people can compare versions", off by default), only while they can open the file, and only versions they could open: the current one, and earlier ones they were given a marked copy of (they opened them while they were current). Someone who never read version 1 sees only the current version and is told "You can compare the current version and earlier versions you have opened". They never see who uploaded a version or its note.
  - One SQL rule, `can_compare_version()`, decides all of it, and it is checked again on every page fetched, so hiding the file, switching the room setting off or unpublishing stops a comparison mid-document, as in the viewer.
- **Marks and tracing.** A comparison is a visit like any other: each side is drawn on the server from the person's own marked copy of that version (their existing copy if they have one, else the spare, else one built while they wait), with the changes drawn into the clean page first and then the same robust layer, visible line and dot code as the viewer (`copies.compose`). What was sent is logged by recipe and hash in `page_sent`, and Trace a leak rebuilds compare pages too: a crop over struck-through or underlined words traces to the person and to the right version. Pages count in reading time and in the page rate limit.
- **No text to the browser.** The browser gets page images and, for the change list, kinds, word counts and positions only. Tests check that no word of the agreement is in what is sent.
- **Audit.** Each comparison is `file.compared` (file, from, to) in the room's Activity ("Compared versions 1 and 2 of ..."), plus two visits (one per side) with their page fetches. Turning the room setting on or off is `room.changed`.
- **Cost, measured on the server** (`tests/test_redline.py::test_timing_report`, CPU time, 13 Nov 2026). A 35-page agreement against its next draft, 47,175 words, the same seven edits: finding the changes takes 2.0 s once per pair of versions (58 ms a page), then is stored. Each page served costs what a viewer page costs (rendering one at 2432 px is 26 ms) plus 2.3 ms to draw the changes into it. The whole compare call for two 2-page Word drafts through the API was 88 ms. The first comparison of a long document waits on the 2 s in the request; it could move to the worker if documents get much longer. Staff comparing an old version they never opened get a new marked copy of it built, about 2 s a page of robust layer, page 1 first.
- **Not done, and why.** python-redlines and pdfplumber are not used (see Packages). Moves are our own step; `difflib` has none. Formatting-only changes (bold, font) are not marked, since only the words are compared.

## Share links (13 Nov, Ram: "same like Notion"; migration 019)

Ram: "share links for a file level, not just a folder or firm level, that means it can be for a single external person who came through that link, same like Notion".

- **Making one.** Share on a file or a folder has a "Share by link" section under the people list, as Drive's General access and Notion's link sharing. Staff who may share that item choose who (One person, the default, or Anyone with an email at a domain), View only or Edit, and an optional end date, then Copy link. A one-person link is claimed by the first person to finish sign-in through it and from then on works only for that email.
- **Who made it.** Every link stores its creator, the time and its source (which Share dialog made it: file or folder). Share shows "Created by {name}, {date}" on each link, then "Edited by {name}, {date}" once it has been changed, and each link lists who came through it and when. Every audit entry for a link (created, claimed, used, refused, changed, turned off, turned back on) carries the creator; a change records who made it and each setting from what to what, turning off and back on record who did it. They show in the room's Activity under People.
- **Opening one.** The link page asks for an email, sends the usual 6-digit code, shows the room's terms if the person has not accepted them, then opens that one file (or folder). Someone new gets an account and joins the room's "Shared by link" group, which has no folders of its own, so the link's entry is all they can open. The access is a person entry on that file or folder with the link's level and end date; Share lists it as a person with "From link", and the person finds it under "Shared with you".
- **Editing (13 Nov, Ram: links must be editable).** "Edit link" in a link's menu changes its level (View only or Edit), its end date (change, add or take off) and, for "Anyone at", its domain. A new level or end date moves every entry the link gave with it, except entries staff changed by hand, which stay as set. A new domain takes away what the link gave people at the old one; changing it back lets them come through again. Edit never comes with downloading: it is View plus editing, as everywhere else. Each edit needs the same permission as sharing that item by hand, checked in the database against the person editing, so an edit never gives more than they could share.
- **Who may give Edit (13 Nov, Ram: "Who can give Edit is decided by admin").** A role permission, "Give Edit when sharing" (`share.edit`), set in Settings > Roles under People and access. Admins always have it. On deploy every role that can share today (Deal lead, Member, and any custom role with "Share single files" or "Change who can see what") gets it, so nothing anyone can do changes; Read only does not. The database enforces it for every way Edit is given: a firm or a person on a file or a folder (by hand, by invitation, by approving a request) and links (making one at Edit, raising one to Edit, turning an Edit link back on). Keeping or lowering Edit someone else gave needs nothing. Without it, Edit is greyed out in Share, the Access tab and the link forms, with "Your role cannot give Edit".
- **Raising a link to Edit does not upgrade people who already had View from elsewhere (Ram: "do as per the security suits it").** Someone who had View through their firm when they came through got no entry from the link, so raising the link changes nothing for them; they get Edit only by opening the link again. Least privilege: Edit reaches a person only through an explicit action of theirs (opening the link) after the change, not silently.
- **Turning off, and back on.** Turning a link off takes away the access it gave at once (open documents stop on their next 15-second check). "Turn back on" restores it to everyone it gave access to, except people whose access staff removed or changed by hand meanwhile; the link does not give that back either. A link that ended by date comes back by setting a later date. Off and ended links sit under "Turned off and ended" in Share.
- **A link never gives more than its maker could.** Making one needs Share on a file or People access on a folder (checked in the database, not only the API); a link stops working when its maker loses that right, leaves the room or is disabled, when the room closes, the file is unpublished or past its access end, or the folder is removed.
- **A link never lowers or overrides access.** Someone who already has the link's level gets no entry (shown as "Had access already"). A manual entry on that item, including No access, wins over the link. Access staff removed by hand is not given back by opening the link again. If staff change a link's entry by hand it becomes an ordinary entry and outlives the link.
- **Refused the same way every time.** Wrong, ended, off, claimed, other domain, a Surge address, a paused or disabled person: all get "This link is not available. Ask the person who sent it for a new one." Nothing about the file, folder or room is shown before sign-in, and the code email names nothing. The reason is kept in the audit log for staff. Staff signed in who open a link are told to use a private window.
- **Domains.** Free mail domains (gmail.com, outlook.com and the like) and Surge's own domains cannot be used for an "Anyone at" link. Subdomains do not count (anyone at tessellate.com does not include x.tessellate.com).
- **The token.** 192 random-looking bits, base64url, derived as HMAC(mark key, link id) so staff can copy a link again later; the database keeps only a SHA-256 of it, so a copy of the database alone opens nothing. It sits after `#` in the URL (`/#/l/{token}`), so it never reaches server or proxy logs.
- **Rate limit.** 30 link requests per network address per 15 minutes, plus the usual 5 codes per email per 15 minutes. Behind a proxy the API must be given the real client address, or every visitor shares one bucket (true of all per-address checks in the app).
- **One setting for the address.** `VDR_PUBLIC_URL` (`.env.example`) builds every link; moving to a surgepe.com name changes that one value. Empty, the link uses the address the staff member is on.
- **Email** goes through the existing mailer (`mail.log` on the dev server).

## Spreadsheets drawn as sheets (13 Nov, Ram: "I want to see the Excel sheet as the Excel sheet")

Excel, OpenDocument and CSV files were printed to PDF pages. Wide models came out unreadable. Ram also asked that the sheet itself carry the trace: "there should be a method we can engineer here, playing around with the content that is in it and the font, the numbers, the grid lines, or the colors." Research and measurements: `research/fable/REPORT.md` (design) and `research/opus/REPORT.md` (prior art). Migration 018. Built on branch `sheets`, deployed 13 Nov.

What a reader gets now:

- A spreadsheet opens as a spreadsheet, read-only, the way Google Sheets shows one: column letters, row numbers, gridlines and sheet tabs at the bottom. Nothing in it can be selected or copied.
- Frozen rows and columns stay in place while the rest scrolls, as in Excel and Google Sheets, with a grey line at their edge. Column letters and row numbers stay at the top and left. All of it is the browser's own scrolling with `position: sticky`, so trackpad, Shift and the mouse wheel, the scrollbars and the keyboard all scroll as on any page; the sheet is drawn in four parts (frozen corner, frozen rows, frozen columns, the rest), each showing only the tiles near the window, in both directions.
- Zoom is the same menu as for pages, without Fit page: Fit width (the largest step at which every column fits the window) and 50, 75, 100, 125, 150 and 200 percent. The choice is remembered on that computer. While a new zoom loads, the tiles already on screen stay, stretched, until every sharp tile in view has arrived, as pages do; the sheet is never blank. Each tab keeps its place when you come back to it or change zoom. Column letters and row numbers stay at 12px at every zoom; where rows are drawn shorter than that, only every second or fifth row is numbered.
- The cells arrive as picture tiles drawn on the server. The browser is told tab names, column widths, row heights and frozen panes, nothing else. No cell text, value or formula reaches it.
- The PDF made from the workbook is still made and kept. Downloads, redaction, thumbnails and the old page view use it. A redacted version is pages only.

How a workbook is read (`dataroom/sheetlayout.py`, in the document service):

- Reading cells happens only in the sandboxed document service, never in the API. LibreOffice opens the upload and saves one flat XML file; the service turns that into a layout as JSON: column widths, row heights, hidden rows and columns, merged ranges, frozen panes, and per cell the text it shows (the number already formatted), font, size, bold, italic, colours, fill, alignment and borders.
- The text of a number is LibreOffice's own formatting of the stored value with the cell's number format, done when it saves. It is never "###", even when the uploaded file stored "###" as the cell's text (tested: such a cell comes out as 1,234,567.89).
- LibreOffice without a window writes no view settings, so frozen panes are read from the upload itself, in the same service: an Excel file's `<pane state="frozen">` per sheet, an OpenDocument file's settings.xml. Only the start of each sheet is read. Old .xls files and CSV have none.
- Formulas and stored values are not in the layout. A formula cell carries only what it displays.
- The layout is stored encrypted like every derived file, one per file version (`sheet_layout`). The API checks every field of it before use, since it came from the service that opens strangers' files.
- Limits: 60 sheets, 60,000 rows and 1,000 columns a sheet, 1.5 million filled cells a workbook. Past those, or if the workbook cannot be read, the file is shown as pages and the check report says so.
- Spreadsheets uploaded before 13 Nov have no layout. `python -m dataroom.backfill_sheets [--dry-run] [--room NAME]`, run once on the server as `dataroom` with the app's `.env`, gives the current version of each one its layout from the kept original ("Originals" above), through the document service as an upload does, recorded as the person who added that version. Each file gets `file.sheet_layout_added` in the audit log ("System" in Activity). A file that fails is listed and skipped; running it again only touches files still without a layout. Tested in `tests/test_backfill_sheets.py`.
- Not carried over: charts, pictures, comments, conditional formatting, colours that come from a number format, rotated text. Hidden sheets are not shown.

How it is drawn (`dataroom/sheet.py`):

- Tiles of 560 device pixels, at the zoom the viewer asks for and at 1, 2 or 3 device pixels per CSS pixel, laid out at exactly that many device pixels so the browser never resamples them. Only tiles near the screen are fetched, nearest first; one scrolled past before its turn is never asked for.
- Drawing recipe 2 (`sheet.RECIPE`), with Ram's column rule below. Tiles logged under recipe 1 were drawn without it.
- Fonts are the metric-compatible ones on the server: Liberation Sans, Serif and Mono for Arial, Times New Roman and Courier New, Carlito for Calibri, Caladea for Cambria.
- Today's visible line and dot code are on every tile. The line is laid on one lattice for the whole sheet so it runs unbroken from tile to tile; the tile size is a multiple of the dot code's 70 px so that continues too.
- What was sent is logged as a recipe and a pixel hash per tile (`tile_sent`), as `page_sent` does for pages. Each tile is logged and rate-limited like a page.
- Reading time is kept per sheet in its own table (`sheet_view`), not as page numbers. The Reading panel lists, per person, the sheets they had on screen by name, each with its time when "Show time spent" is on; the file's Reading activity says "2 of 3 sheets". Sheet time counts in the access flags like page time.

Column widths and text (13 Nov, Ram):

- Column widths and row heights stay as in the file.
- Text runs on into empty neighbours as in Excel: left-aligned to the right, right-aligned to the left, centred both ways.
- A column is widened only when a cell's text cannot fit and cannot run on, and then just enough (plus 2 px so it also fits at the other zooms), to at most 1.5 times its width and at most 80 px more. Numbers, dates and amounts are widened first even where they could run on, since Excel would show ### there. This is worked out once when the layout is stored (`sheet.fit_columns`), so every tile and every trace draws the same widths; the layout records `widened` (column, width in the file, width drawn) and `shrunk` (cells still drawn smaller). Staff see "Shown as a spreadsheet" and "N narrow columns are drawn a little wider so nothing in them is cut off" in the file checks.
- A number that still does not fit at that width runs on into an empty neighbour; with both sides full it is drawn smaller until it fits, like Excel's shrink to fit, with no lower limit. A number is never cut and never shown as ###.
- Words that cannot fit, run on or be widened enough are drawn smaller down to 60% of their size; past that they end at the last whole character that fits, followed by an ellipsis. A word wider than a wrapped cell breaks between characters, as in Excel.
- The half-pixel personal move and the secret starting position never push ink outside the cell's padding: one device pixel of the padding is kept for the move, and text is placed so its ink, moved, stays inside the rest. Text is never cut through a character. Tested at 50% to 300% (`tests/test_sheet.py`), with a trace on a sheet of widened columns naming the right reader and nobody among 338 others.

The trace in the sheet itself (the "weave"):

- Every cell's text has a secret starting position within its pixel, sideways, and every row's text has one up and down. These come from the server secret and the file version and are the same for every reader.
- Each reader has one yes/no choice per cell with text and one per row, from HMAC(secret, their view code). A yes moves that text half a device pixel further, wrapping within the pixel.
- Nothing else differs between readers. No value, word, font, colour, fill, border, width or height changes. (Ram's rules: nothing misleading, nothing harder to read, and a reader must not be able to work out how it is done.)
- Because of the secret starting position, one copy shows text at every sub-pixel position whether a choice was yes or no. A reader measuring one copy with a ruler or a colour picker reads the choices no better than chance. This is a test (`tests/test_sheet.py`).
- Rejected on Ram's rules, with measurements in the research report: tinting cell backgrounds (a colour picker reads it and one filter strips it), moving text a whole pixel (a ruler reads it), moving gridlines (too few to matter and the most visible).

Reading a leak:

- The neutral sheet is drawn again, the leak is laid on it, and each choice is measured from the leak alone. Every person who opened that file version is then scored.
- A person is named only at a score of 7 or more. For anyone who did not make the leak the chance of that is under 2.3 in 100 billion, whatever was done to the picture (Hoeffding's bound, not a fit to test data). Below 7 the answer is "not found".
- Finding the file: the numbers in the picture are read by Tesseract in the document service (see "Reading the numbers" below) and looked up in an index of every number shown on every sheet in the room (`sheet_number`: digits, sheet, row, column, numbers of 4 digits or more). The numbers that agree on one sheet, one scale and one position vote for it; it needs 5 agreeing numbers and twice the runner-up. The picture is then lined up within 8 px of that place only, so look-alike rows elsewhere cannot win. It is measured at the three drawing scales nearest the size it shows and at every scale that version's tiles were actually sent at (at most six, nearest first), so a screenshot that was shrunk or enlarged afterwards is still measured at the size its reader was sent.
- Trace a leak has a choice "Any spreadsheet in this room" (`POST /api/rooms/{id}/trace`), offered only when the document service says it can read numbers (`number_reader` in the room, staff only). Since the second search merge the page offers one choice instead, "Find it from the picture" (`POST /api/rooms/{id}/trace/find`), which reads the picture once in the document service and tries both the room's pages (by their words) and its spreadsheets (by these numbers); see Search inside documents. The sheet-only route is kept. Its result names the file, the sheet, the cells the picture covers ("C41:H55") and how many numbers agreed, as well as the person. With a file picked, a spreadsheet is tried as a sheet first and then as pages exactly as before.

Measured on the research prototype (a made-up 320-row model, two readers, 40 people on the list, 1,000 strangers scored on every leak, 60 leaks a cell):

| Leak | Screen 1280 x 800 | Crop 400 x 300 | Crop 300 x 200 | Crop 200 x 150 |
|---|---|---|---|---|
| PNG, exact | 60 | 58 | 6 | 0 |
| JPEG 90 | 60 | 58 | 5 | 0 |
| JPEG 75 | 60 | 59 | 6 | 0 |
| Shrunk to 70% and back | 60 | 54 | 9 | 0 |
| Shrunk to 70%, JPEG 75, back | 60 | 35 | 0 | 0 |
| Photo-like, mild (blur, colour cast, noise, JPEG 85) | 60 | 11 | 1 | 0 |
| Photo-like, hard | 4 | 0 | 0 | 0 |

Wrong person named: 0 in 4,620 damaged leaks and 240 control leaks (unmarked sheet, another sheet). Highest score of anyone who did not make the leak, out of 5.0 million: 4.83.

| One copy, no key (rule 3) | Choices read right | Chance by the same scoring |
|---|---|---|
| Ruler: where each number's ink ends | 55% | 56% |
| Colour picker on the edge of a digit | 57% | 57% |
| The same two tests without the secret starting position | 86% and 81% | 55% and 57% |

| Finding the file among 60 look-alike workbooks (30 crops of 400 x 300 each) | Right sheet | Wrong sheet | Placed within 1 px | Seconds |
|---|---|---|---|---|
| PNG | 30 | 0 | 30 | 0.40 |
| JPEG 75 | 30 | 0 | 30 | 0.41 |
| Shrunk to 70% and left small, JPEG 75 | 30 | 0 | 30 | 0.45 |
| Enlarged to 150% | 30 | 0 | 30 | 0.45 |
| Photo-like, mild | 30 | 0 | 30 | 0.36 |

In the built code (`tests/test_sheet.py`, `tests/test_sheets_api.py`, run on the server): the wrong-person test with strangers, the unmarked and other-sheet controls, the one-copy ruler and colour-picker test, a Retina tile, tile access for outside people (another person's visit, paused, unpublished, a newer version), and a JPEG crop of served tiles traced back to the reader through the API, for two readers and across a new version.

Reading the numbers (13 Nov, Ram: "use Tesseract OCR as the number reader"; built on branch `sheettrace`):

- **Where it runs.** A leaked picture is a stranger's file, so it is opened only in the sandboxed document service (no network, own user, memory and CPU caps), as job kind `numbers` (`convert.read_numbers`, `dataroom/ocr.py`). The API checks who may trace, then hands over the bytes as uploaded. In the service a child process with a 1.5 GB memory cap and a 60 s limit decodes the picture with Pillow (at most 40 megapixels, colour profile turned into sRGB as before), writes a clean greyscale PNG of its own and runs Tesseract on that; Tesseract runs in the child's process group and dies with it. The API gets back plain pixels (`pixels.npy`, read with pickling off and its shape checked) and the numbers as JSON, checked field by field. The room-wide route never opens the picture itself. A file that is not a picture gets "That file is not an image"; a service that is down gets a plain sentence and nobody is named.
- **Whether it is offered.** The service writes what it can do into its `.alive` file when it starts (`{"numbers": true}` when `tesseract --list-langs` lists English). The API reads that (`convert.capabilities`) and the room's response carries `number_reader`; Trace a leak shows "Any spreadsheet in this room" only then. The service deployed before this branch writes nothing there, so the choice stays hidden until the new service is running.
- **Settings, tuned on our own tiles** (`scripts/ocr_bench.py`). Crops of served tiles (visible line and dot code on) of look-alike model workbooks in Arial 10 and Calibri 11, 400 x 300 screen px, at every zoom on 1x and 2x screens, saved as PNG, JPEG 75, shrunk to 70% then JPEG 75, and enlarged to 150% then JPEG 90. A number counts as read when all its digits are right and it sits where the vote expects it. Chosen: grey picture, enlarged until a capital or digit is about 32 px tall, Tesseract's LSTM engine, page mode 11 (sparse text), no character list. Compared on 144 crops each (mean of the 12 zoom and screen cases): the first build's settings (enlarge 3 times, page mode 11, digits-only list) 85.2%; page mode 6 77.5%; Otsu threshold 84.1%; gridlines taken out first 73.8%; a digits-only list costs 1.5 points and was slower; page mode 12, Lanczos enlarging, sharpening and enlarging to 24, 40 or 48 px all within a point of the choice or worse; chosen 87.9%.
- **Measured with those settings**, 288 leaks (6 crops for each of 12 zoom and screen cases and 4 kinds of damage), a room of 24 look-alike workbooks, 40 people on each file:

| Zoom, screen | Numbers read (PNG and JPEG 75) | Numbers read (all four) | Right sheet found | Reader named |
|---|---|---|---|---|
| 50%, 1x | 14% | 11% | 18 of 24 | 18 of 24 |
| 50%, 2x | 98% | 96% | 24 of 24 | 24 of 24 |
| 75%, 1x | 85% | 69% | 24 of 24 | 23 of 24 |
| 75%, 2x | 100% | 100% | 24 of 24 | 21 of 24 |
| 100%, 1x | 97% | 95% | 24 of 24 | 24 of 24 |
| 100%, 2x | 100% | 100% | 24 of 24 | 22 of 24 |
| 125%, 1x | 100% | 99% | 24 of 24 | 19 of 24 |
| 125%, 2x | 99% | 99% | 24 of 24 | 13 of 24 |
| 150%, 1x | 98% | 98% | 24 of 24 | 6 of 24 |
| 150%, 2x | 95% | 93% | 20 of 24 | 0 of 24 |
| 200%, 1x | 100% | 100% | 20 of 24 | 0 of 24 |
| 200%, 2x | 96% | 96% | 16 of 24 | 0 of 24 |

  Wrong sheet: 0 of 288. Wrong person: 0 of 288. By damage: named 48 of 72 as PNG, 48 as JPEG 75, 31 shrunk to 70% with JPEG 75, 43 enlarged to 150% with JPEG 90; measuring at the scales that were sent (above) raised the last two from 18 and 10. Where the sheet is found but nobody is named, the piece shows too little of the sheet: a 400 x 300 piece at 150% or 200% zoom holds a quarter of the cells it holds at 100% (the weave's limit, the same as "a crop smaller than about 400 x 300" below), not a reading failure. At 50% on a 1x screen the digits are about 5 px tall and are mostly not read.
- **Time**, on the dev server while other test runs kept it at a load of 10 to 17 on 6 cores: reading the numbers 0.8 s (median; 2.2 s for the 90th percentile, the larger 50% pieces), the whole trace 5.5 s median and 19 s at the 90th percentile. Lining up and measuring, not reading, is most of it, and more so on 2x pieces and when nobody is named (every scale is tried).
- **End to end on a throwaway instance** (test database, the document service running with Tesseract, 13 Nov): a room of six look-alike model workbooks, two readers at different firms who opened the same file. 36 JPEG 75 pieces of 400 x 300 screen px cut from the tiles each reader was sent (zoom 50%, 100% and 150%, 1x and 2x screens, three places each), traced through "Any spreadsheet in this room": the right reader, file and sheet named in 35 of 36; wrong person 0, wrong file 0. The miss was a 50% piece on a 1x screen, mostly the label column, where 32 numbers were read but too few agreed on one place. This sheet has narrow columns, so a 150% piece still holds enough cells and all 12 were named (the bench's wider workbooks name few at 150%; how many cells a piece holds decides it). Six unmarked pictures of the sheet: the sheet found every time, nobody named. Time per trace: 4.6 s median, 8.7 s at the 90th percentile; an unmarked picture takes 12 to 15 s because every scale is tried before giving up. Screenshots of the result screens: `demo/` in the branch's worktree (not committed).
- In the API tests a room of six look-alike workbooks and an Excel file is traced through "Any spreadsheet in this room" (`tests/test_sheets_api.py`): JPEG crops of the tiles two readers were sent, at three places each, name the right reader, file, sheet and cells; a third reader at another firm who opened the same files is never named; an unmarked picture of the sheet and random noise name nobody; a crop of another look-alike names the reader in that file. Tesseract's own test (`tests/test_sheet.py`) reads JPEG crops at 100% and 150% on 1x and 75% and 50% on 2x screens, and the service test (`tests/test_convert.py`) checks the hand-over, a file that is not a picture and an 81-megapixel picture of a few kilobytes.

Known limits:

- A crop smaller than about 400 x 300 screen pixels is usually not named. There are not enough cells in it. This is the price of dropping the background tint.
- A real phone photo has not been tested. The photo-like cases have no tilt or screen pattern.
- Retyping the numbers, or OCR and redrawing, removes every mark. Only the access log narrows those.
- Two readers who compare their copies pixel by pixel can see that text edges differ. They cannot fake a third person's copy. Averaging two copies leaves both unnamed on a 400 x 300 crop and never names someone else.
- At 50% zoom on an ordinary (1x) screen the digits are about 5 px tall and Tesseract reads only about one number in seven; shrunk further it reads none. The sheet is still found in most such pieces because they hold so many numbers (see "Reading the numbers"). With a file picked, the picture is slid over each sheet at the sizes that were sent, which works for same-size screenshots of sheets up to 60 megapixels.
- A sheet with few numbers of 4 digits or more (a text tab, a summary of small counts) gets too few votes. Pick the file instead.
- Comments are tied to the file, not to a cell or a sheet.
- A screenshot taken across the frozen edge joins rows (or columns) that are not next to each other on the sheet. The trace lines the picture up as one piece, so the frozen part only adds noise: the reader is named less often on such a crop, never someone else.
- Text that runs on into a neighbour is measured as that neighbour's cell when tracing, which adds noise but cannot name anyone else (the bound does not depend on it).
- In the dark theme the sheet stays white, as Excel and Google Sheets do.
- The dot code is drawn on tiles but the sheet trace does not read it; it reads the weave.

## Request lists (13 Nov 2026, branch `requests`, migration 026)

Ram made due-diligence request lists the priority feature, modelled on Datasite, DealRoom, Ansarada, ShareFile and Papermark (research: the `requests-research.md` brief). A bidder sends a list of what it wants to see; Surge works through it, answers each request with files in the room, and the bidder accepts or reopens.

- **One list per bidder firm.** A request belongs to one firm in one room. Everyone from that firm who is in the room sees the firm's list (whatever their group); no other bidder ever sees it, not even its existence or its sections. Staff who can work in the room see every list. Enforced by row-level security on every table (`dd_section`, `dd_request`, `dd_request_file`, `dd_request_twin`, `dd_request_comment`, `dd_request_read`), so a hand-made SQL statement as the API's role gets the same answer as the screen.
- **Numbers.** Hierarchical and automatic: section number, then item number (3.12). Each firm's list numbers its own sections in the order they first appear (an import keeps the file's order). Numbers are never reused: deleting 1.3 leaves a gap, and moving a request to another section gives it the next number there and retires the old one. The bidder's own reference from an imported list is kept beside it ("Their ref A.1").
- **Statuses** (exact names): Open, In progress, Submitted (Surge answered, waiting for the bidder), Completed (the bidder accepted, or staff closed it), Not applicable (needs a reason, which the bidder sees). Linking files can mark a request Submitted in the same step. The bidder's people can Accept a Submitted request (it becomes Completed) or Reopen it with a note (back to Open, the note goes into its conversation, the owner is emailed). Reopen is a logged change and a count ("Reopened 2 times"), not a status of its own, so open work stays one filter. A Submitted request the bidder never answers stays Submitted; staff can mark it Completed. Status is text with weight, not colour: what waits on someone is heavier, finished work recedes. Red is used only for overdue dates (due date past, still Open or In progress).
- **Fields.** Number, title, description, section and optional subsection, priority (High, Normal, Low), Mandatory, one Surge owner (someone with "Manage requests" who works in the room; the database refuses anyone else), due date, linked files, conversation, and created, updated, status-changed, answered and completed times. The trigger on `dd_request` owns the number, every timestamp and the reopen count; nobody can set them by hand.
- **Answering with files. A link never shares a file.** Staff link files from the room (Link files in the panel, or "Add to request…" in a file's menu in Files), or upload straight into a request: the upload goes through the normal gate into a folder they pick (the section's folder is guessed) and is linked as it starts. The bidder sees only the linked files it can already open under the usual rules (published, scan passed, folder or file access); everything else stays invisible to it, including that a link exists. Staff see "Not shared" on each such file and "1 file not shared with Northgate yet" under the list, so an answer the bidder cannot open is never sent by accident. `dd_file_reach()` counts the firm's people who can open the file, through the same `file_level_core()` the viewer uses.
- **Several bidders.** "Same as" (staff only, its own table with no outside policy) links a request to identical ones on other bidders' lists. After linking files to one, a one-time prompt offers to link the same files to the others. When staff type a new request, earlier requests with similar titles (pg_trgm, similarity 0.35 or more, this room first, then other rooms the person works in) are shown with their status and the files that answered them; picking one from this room marks the new request the same as it and links its files.
- **Import.** .xlsx, .xls, .ods, .csv or .tsv up to 10 MB. Nothing is stored: the bytes are virus-scanned first (an infected list is refused and logged as `request.import_held`; with the scanner down nothing is opened, 503), then the usual file check, then a new document-service job (`table`) opens the file in LibreOffice inside the sandbox and returns every sheet as text (`reqimport.extract`; a date cell gives its ISO date, formulas give what they show, at most 20 sheets, 2,000 rows and 40 columns). The API checks that JSON field by field and guesses the header row and the columns by their names (Number, Request, Description, Category, Priority, Due and about 120 variants). The import screen shows the first rows with a column picker over each column, the header row and sheet to use, and a summary ("118 requests, 6 sections, 2 rows skipped (empty)"). A list with no section column but heading rows ("A. Financial") is read that way. Ambiguous dates such as 03/04/2027 are left empty for staff to set rather than guessed. A downloadable template has the columns the import reads.
- **Export.** .xlsx written by hand (`xlsxout.py`, no spreadsheet library): one sheet per bidder when "All bidders" is shown, every field, status, dates, linked file names, a frozen bold header with filters. Every cell is a text cell, so nothing in a request becomes a formula in Excel. Outside people export only their own firm's list, only with files they can open, and never the owner or internal notes.
- **Conversation.** Each request has its own thread. Staff can write a note marked Surge only; the bidder never sees it (row-level security, and the trigger refuses an outside person writing one). Outside people can write on their own firm's requests.
- **Emails, through the existing mailer** (no new mailer, nothing attached, no file names): the owner when a request is assigned to them (one email per owner per action, not to yourself), every active person at the bidder when requests become Submitted (one email per person per action, so marking 30 Submitted at once sends one email each), the owner when the bidder reopens one. There is no digest mechanism in the app, so the daily overdue digest is not built; overdue shows in the tab's count and the Overdue filter.
- **Who can do what.** A new staff permission, "Manage requests" (`requests.manage`), in Settings > Roles under Requests, after "Answer and assign questions" in the catalogue. On deploy Admin, Deal lead and Member get it; Read only can see every list and export but change nothing (the API says "Your role cannot manage requests"; the database refuses the same). Custom roles do not get it automatically. Outside people may add requests to their own firm's list only when the room allows it (Room settings, Requests, "Outside people can add requests", off by default; changing it needs room settings rights). What they add starts Open with no owner, whatever they send.
- **Every change is in the room's Activity**, under a new Requests filter: added, changed (status, owner, due date, section and number, priority, title; descriptions are noted as changed, not copied), deleted, file linked or unlinked, comment (internal or not), bidder told, accepted, reopened, same as, imported, import refused, exported, and the room setting. The panel shows a request's own history to staff.
- **Kept apart from Q&A, on purpose.** Requests reuse the conversation drawing (`Messages` from Comments.tsx) but not the Q&A tables. A question's visibility is chosen per thread (internal, firm, group, everyone), the room's Q&A switch and each group's "can ask" and "sees firm" settings decide who may ask and read, and the Questions inbox counts threads that need a reply. A request list has one fixed audience (the firm) and its own workflow (statuses, owner, due date, numbering, files). Folding them together would have needed an exception in every one of those rules, and a change to Q&A visibility could then leak a request list, or the reverse. Two small tables and their own policies are easier to check.
- **The screen** (`frontend/src/Requests.tsx`). A Requests tab beside Files, for staff and for outside people (theirs appears once their firm has a list or the room lets them add one). Header: bidder picker (staff: All bidders or one firm), "42 of 118 completed · 9 overdue" in plain text, Import, Export, New request. Below it, the statuses as text filters with their counts, then Find, Owner (Anyone, Mine, No owner, a person) and Section. The table is grouped by section with a collapsible heading ("1 Financial  12 of 30" and a thin neutral bar), and by bidder above that when all are shown; sort by any column within sections. Status, owner and due date edit in place; tick rows for the selection bar (status, owner, due date, priority, delete). Click a row or press Enter for the details panel in the Files details column with the same slide; Up and Down (or J and K) move through rows and the panel follows; Esc closes the panel, then clears the selection; `/` jumps to Find. The bidder's view is the same table with Accept on hover for Submitted rows, and Accept or Reopen with a note in the panel. Empty: "No requests yet" with Import a list, New request and Download the template.

### Measured and tested (13 Nov 2026, on the server, test database)

- **Tests** (`backend/tests/test_requests.py`, 21 tests, two bidders in one room: Northgate with two people, Harborridge with one). Every access rule is checked through the API and again at the database connected as the API's own role: a bidder sees only its own list and sections, and cannot read, change, delete or comment on another's, even by id; staff not on the room see nothing; linked files never grant access (a file in a folder the bidder lacks, an unpublished draft and a file held for its virus scan stay invisible, with reach 0 for staff); internal notes never reach the bidder and an outside person cannot write one; only the requesting firm can accept or reopen, only a Submitted request, and reopening needs a note; Read only staff are refused by the API and the database; outside people can add only when the room allows it, only to their own firm's list, and what they add is forced to Open with no owner even by hand-made SQL; Same as is invisible outside Surge; numbers are per section per bidder, survive deletes and moves without reuse; Not applicable needs a reason; emails go to the right people only, one per person per action; import reads a CSV with title rows and our own template (.xlsx, through LibreOffice in the document service), refuses EICAR and logs it, and opens nothing when the scanner is down; export gives staff one sheet per bidder and a bidder only its own sheet with only files it can open; formulas stay text; every action is in Activity.
- **Full suite**: 368 tests in one run on the server (`scripts/test.sh`, 13 Nov 2026), 367 passed, 1 skipped (an existing skip), none failed.
- **In a browser**: a throwaway instance on the test database (headless Chromium 1148), seeded with 22 requests for one bidder and an 8-row imported list for another. Screenshots are in `demo/` in the branch's worktree (not committed).

### Deploy

1. Apply `db/migrations/026_requests.sql` (adds the permission to Admin, Deal lead and Member, the room setting, six tables and their policies; nothing existing is changed apart from `grantable_perms()`).
2. Restart the document service (`dataroom-convert`: new job kind `table`) and the API (`dataroom-api`). No new units, no new packages (LibreOffice, lxml and pg_trgm are already there).
3. Build and publish the frontend as usual.

### Decisions for Ram

- **Outside people adding requests** is off by default in every room. Turn it on per room in Room settings, Requests.
- **Surge is not told when a bidder adds a request** (only that it shows in the list). Say if a request added by a bidder should email the room's Surge team or a set person.
- **The whole firm sees its list**, whichever group each person is in, and ignoring the Q&A "sees firm" setting. Narrowing a list to one group is possible later if a firm ever has people who must not see each other's requests.
- **Bidders can write on their own requests** even when the room's Q&A is off or their group may not ask. Say if Q&A switches should also silence request threads.
- **No daily overdue digest**: the app has no digest mechanism. Building one (a timer and a mail per owner) is a separate small piece of work.
- **Custom roles** do not get "Manage requests" on deploy; an admin adds it in Settings > Roles where wanted.
- **A Submitted request the bidder never answers stays Submitted.** Auto-completing after 7 days was considered and left out; staff can mark it Completed.

## No archives, and duplicate uploads (13 Nov 2026, branch `zipdup`, migration 027)

### No archives (Ram, 13 Nov 2026: "we will not allow any .zip files")

The brief first asked for ZIP files to be unpacked into folders. Ram dropped that before any of it was built: nothing unpacks an archive anywhere.

- **The rule is final, not "not yet".** ZIP and other archives are refused with one reason, in plain words: "ZIP and other archive files can't be uploaded. Upload the files inside it instead."
- **By name, before a byte is sent** (`api.refuse_by_name`, and `identify` in the document service): .zip, .zipx, .7z, .rar, .tar, .gz, .gzip, .tgz, .bz2, .bzip2, .tbz, .tbz2, .xz, .txz, .lz, .lzma, .tlz, .zst, .tzst, .z, .taz, .cab, .arj, .lzh, .lha, .ace, .sit, .sitx, .cpio, .jar, .war, .apk (`pipeline.ARCHIVE_EXT`).
- **By content, so a renamed archive is caught** (`pipeline.archive_of`, in the sandbox, after the virus scan like every check): the first bytes of ZIP, 7z, RAR, gzip, bzip2, xz, zstd, lzip, Unix compress, CAB and tar (POSIX and GNU). A file named .pdf, .csv, .png and so on that starts like one of these is held with the same reason, not with "the name and what is inside do not match".
- **Office files are ZIP inside and still accepted.** For a .docx, .xlsx, .pptx (and the other OOXML names) or .odt, .ods, .odp the ZIP is opened as before (`check_zip`); a ZIP with neither `[Content_Types].xml` nor `mimetype` in it is not an Office file but a renamed archive, and gets the archive reason. A real Word file named as a workbook is still "not a real XLSX".
- **Folder upload:** an archive inside a dropped or picked folder is listed in the uploads panel as not sent, with the reason, and the rest of the folder goes through. No folder is made for an archive.
- One existing test changed its expectation: a plain ZIP named .docx used to be "not a real DOCX" and is now the archive reason (`tests/test_convert.py`).

### Duplicate uploads

**What people get.** Before a batch is sent (one file, a pick of many, a dropped or picked folder), the page works out each file's sha256 and asks the server once which files are already in the room. Files with nothing to ask about go at once. The others wait in the uploads panel, which opens a question above its list, as Drive's "Upload options" does:

- **Identical file anywhere in the room:** "Already in this room: Financials / 2025 audit / Model.pdf" (and "and 2 other places" when there are more). The closest copy is named first: the same name in the same folder, then the same folder, then the newest elsewhere.
- **Same name in the folder, other bytes** (Drive's near duplicate; case does not count): "This folder already has a file named Model.pdf".
- **Answers:** Skip, Keep both, Upload as new version. Keep both with a name clash adds " (1)", " (2)" before the extension, as Drive and Windows do. The new version goes to the same-name file, or the only identical one; with several identical files and no same-name one, the button opens a menu of their places to pick from. Outside people get Skip and Keep both only (only staff can add versions).
- **The first button is the likely answer:** Skip for identical bytes; Upload as new version for the same name with other bytes; Keep both otherwise.
- **Batches get one question:** "3 files already in this room" with "Do this for all 3" ticked. Unticked, it asks for each file in turn. "Upload as new versions" for all is offered only when every one of them has a version target; otherwise untick and answer one by one. Each waiting row shows its own line ("Already in this room: Legal / Lease.pdf" or "Same name in this folder") and can be cancelled.
- **Never blocked silently:** nothing is skipped without the person choosing it. If the check cannot run (the request fails), the files go as they are; a file the browser cannot hash (no Web Crypto, or over 512 MB) is still checked by name. Skipped files show "Skipped, already in this room".
- **Publish choice:** a waiting file keeps the staff "When it is ready" menu; what was chosen applies when it is sent. A new version follows the file's own status, as any new version does.
- **Audit:** Keep both of an identical file logs `file.duplicate_kept` (the new file and the one it is the same as), only when the uploader can see that file. Activity shows "Uploaded X although it was already in the room".

**Staff: Duplicates.** Under the folder tree, staff see "Duplicates" with the number of groups when the room has any. It lists each group of identical current files, most copies first, with where each one is (a click opens that folder with the file selected), its status and date, and the usual file menu (Delete is there). Files has no other filters today; the list sits where Drive puts its views. The room's file list carries each file's hash for staff only (`sha256`, null for everyone else), so the list follows uploads and deletes with no request of its own.

**Which bytes are compared: the original, as uploaded.** `file.sha256` already holds the hash of the bytes as sent (the worker hashes the parts as it joins them), and the browser can work out the same hash before sending. Cleaning (hidden details removed, PDFs rewritten, Office files converted) changes the bytes in ways that depend on the cleaner's version and even the time (a rewritten PDF gets a new ID), so the same document uploaded twice may not match after cleaning, and two different files can never be told apart by it. For a version made in the room (an edit, a redaction) the hash is of the file that version was made from, so an edited file matches only an upload of that same edited file. Only each file's current version is compared; files still being prepared, held or deleted are not.

**What outside people never learn.** `POST /api/rooms/{id}/uploads/check` runs as the person asking, inside their row-level security, so the database decides which files exist for them:
- a file they cannot open (unpublished, in a folder closed to them, another firm's upload in a shared upload-only folder, a published file held for its virus scan) is never named, counted or hinted at, by bytes or by name;
- the free name offered for Keep both is worked out from names they can see only, so " (1)" never gives away a hidden namesake;
- paths are built from the folders they can see: a folder they can see inside one they cannot starts the path, so the hidden parent's name never appears;
- a room they are not in answers 404, as if it did not exist;
- naming a file they cannot see as "the same as" when keeping both records nothing about it.

**Deliberately not done.** The sha256 the browser sends is not trusted for anything but the question: the stored hash is always the worker's own. Scripts using the one-request upload are not asked anything. A portfolio company's monthly folder (made by `upload_target`) is not where the same-name check looks; its identical check still works.

**Migration 027** (`027_duplicates.sql`) adds two indexes only: `file (room_id, sha256)` for current files and `file (folder_id, lower(name))`. No new function, permission or grant: the check reads `file` and `folder` through the policies that already exist.

### Tested (13 Nov 2026)

- Full suite on the server, one run (13 Nov 2026, branch `zipdup`): 409 collected, 408 passed, 1 skipped (`test_gate.py::test_the_real_clamd_finds_eicar_and_passes_clean_files`, which skips when the test run cannot reach clamd), none failed. 61 are new: 52 in `tests/test_archives.py` (most of them one renamed archive each) and 9 in `tests/test_duplicates.py`.
- `tests/test_archives.py`: every archive name refused with the reason; every format known by its first bytes and plain text that merely contains "ustar", "BZh" or "LZIP" is not; each of 8 archive formats renamed to .pdf, .csv, .txt, .png, .pptx and .odt is refused as an archive; real .docx and .odt pass; gzip text named .csv is refused.
- `tests/test_duplicates.py` (API, worker and database together): identical file with its path; other bytes and no hash give nothing; same name in another case with " (1)" and " (2)"; the closest copy first; Keep both logged; a new version keeps one file and the comparison follows the current version; staff get the hash, a lender does not; a lender is never told of unpublished files, files in a closed folder, a hidden parent folder's name, a file held for its scan, or another room; an upload-only seller sees only their own uploads and another firm in the same upload-only folder gets no hint by bytes or by name, and a false "same as" logs nothing; archive names refused for staff and outside people; a ZIP named .pdf, a .tar.gz named .csv and a plain ZIP named .docx are held with the archive reason.
- In headless Chromium against a throwaway instance (test database, fake clamd, the document service and the worker running): two files picked, one already in the folder (Skip; the other went to Ready); a same-name file with other bytes (Upload as new version, the file showed "Updated"); a folder of five with three already in the room, one archive and one new file (one question, "Do this for all 3", unticked to one at a time and back, Keep both; the archive listed as not sent; the new file Ready); the Duplicates list before and after; the panel at phone width. Screenshots: `demo/zd-*.png` in the worktree (not committed).


## Firm icons (13 Nov 2026, branch `favicon`, migration 028)

Ram asked for each outside firm to be shown with its real website icon wherever firms appear, at high quality. This branch is the backend only; the frontend is someone else's.

### How an icon gets there

1. **Queued.** A trigger on `org` queues an `org_icon` job when a firm is added (inviting someone from a new domain, a share link) or its domain changes. The worker's minute chores queue up to 20 more that are due: never fetched, fetched for another domain, 30 days after ok or none, a day after a failure. `python -m dataroom.worker icons` queues every firm that is due at once (the one-off backfill).
2. **Fetched by the worker** (`dataroom/orgicon.py`, pool `icons`, 0 to 1 worker, 160 MB). Never in the API request, never in the document service (no network). Never through a third-party favicon service (Google s2, DuckDuckGo): they would learn which firms are in our deals. From `https://<domain>/`: the home page's first 256 KB, its `apple-touch-icon` / `apple-touch-icon-precomposed`, `icon` and `shortcut icon` links and the icons of its web app manifest (`<link rel="manifest">`, JSON, at most 64 KB), **largest first** (Ram, 13 Nov: highest quality the site offers; a maskable-only manifest icon counts as half its size, since it is padded); then `/favicon.ico`. At most 4 icon addresses per firm plus the manifest. SVG links are never fetched.
3. **Decoded in the document service** (`convert.icon_to_png`, job kind `icon`, check pool, a child with a 768 MB address-space cap and 20 s). ICO (largest frame), PNG, JPEG, GIF, WebP (first frame), told apart by their first bytes; **SVG is refused** (it is a document with scripts and references, not pixels); anything else refused. Out comes a **128 x 128 PNG** (crisp at 2x for 32 px tiles), scaled to fit and centred on transparent. Icons that divide 128 exactly (16, 32, 64) are scaled up without smoothing, so they stay crisp; others with Lanczos on premultiplied alpha (no dark fringes). Only the pixels are kept: no text chunks, colour profile or EXIF. Written as a palette PNG at compression level 9 when it has 256 colours or fewer (lossless: the exact colours, alpha in tRNS), else RGBA at level 9, whichever is smaller. The worker checks what comes back (PNG signature, IHDR 128 x 128, at most 128 KB, the source size as two integers) before keeping it.
4. **Kept** in `org_icon`: the PNG, its version (first 12 hex digits of its sha256, a generated column), the domain it was fetched for, the icon's address, the source frame's width and height, the outcome (ok, none, failed), one plain line on why, and `next_at`. **Never the bytes the website sent.** A source under 32 px is kept, with "Source is only 16 x 16 px" in `error` and its size in `source_w`, `source_h`. A failure (timeout, no answer) never throws away an icon already kept for the same domain: it stays served and is tried again in a day.

### What a fetch may do (SSRF)

https only, port 443, no user name in the address. Every address (the start, each redirect, each icon link, the manifest and its icons) must be on the firm's domain, a subdomain of it, or its www (or the bare name when the domain is a www one); an icon on a CDN of another domain is skipped. At most 3 redirects, each checked before it is followed. Each name is resolved here with a 5 s limit; if **any** address it resolves to is private, loopback, link-local, CGNAT, multicast, reserved, unspecified, or an IPv6 form carrying an IPv4 address (mapped, 6to4, Teredo), the request is refused; otherwise the connection goes to that checked address with the certificate checked against the name, so a second lookup cannot point it elsewhere (DNS rebinding). 5 s for the name lookup, then 5 s for the whole request, headers included: a watchdog shuts the socket at the deadline, so a site that trickles a byte at a time inside the socket timeout is still cut off. The home page is cut at 256 KB; an icon over 512 KB is refused on its stated length before reading, or one chunk past the cap; gzip is decompressed only up to the cap (a 20 MB gzip bomb is refused); other encodings are refused. The User-Agent says nothing about us (`Mozilla/5.0 (compatible; icon-fetch/1.0)`).

**Never fetched, outcome none, no request:** personal email domains (gmail.com, googlemail.com, outlook.com, hotmail.com, live.com, msn.com, yahoo.com, icloud.com, me.com, proton.me, aol.com, gmx, web.de, yandex, qq.com, comcast.net and others: `orgicon.PERSONAL`, which is `api.FREE_MAIL` plus regional ones), reserved and test names (`.example`, `.test`, `.invalid`, `localhost`, `.local`, `.internal`, `.arpa`, `.onion`, `.lan`, `.home`, `.corp`, `.intranet`, example.com/.net/.org), anything that is not a domain name (an IP address), and no domain.

### Who sees it, and the API

`org_icon` has one read rule, `exists (select 1 from org o where o.id = org_id)`: the subquery runs under org's own rules for the caller, so an icon is seen exactly when the firm is (`staff_sees_org` from 011, `own_org` from 001), and it follows them if they change. The API role can only read it; the worker reads `org (id, domain)` (a column grant) and writes `org_icon`.

- `GET /api/orgs/{id}/icon`: 200 with the PNG (`image/png`), `ETag: "<version>"`, `Cache-Control: private, max-age=86400, stale-while-revalidate=604800`, `X-Content-Type-Options: nosniff`, `Content-Security-Policy: default-src 'none'`. `If-None-Match` with the current version gives 304. With `?v=<version>` matching the current icon, `Cache-Control: private, max-age=31536000, immutable`. 404 with `Cache-Control: private, max-age=3600` for no icon, no domain, an icon fetched for an earlier domain, a firm the caller cannot see, or a malformed id; never 500. Not signed in: 401, as everywhere.
- `GET /api/orgs/icons?ids=a,b,c`: `{"<id>": "<version>" | null}` for up to 100 firms (null: no icon, or not visible), read as the caller; `Cache-Control: private, max-age=300`. More than 100 ids, or a malformed one: 400.
- `api.py`'s guard overwrites every `/api/` response's `Cache-Control` with `no-store` and sets the page's CSP. For these two routes only (`orgicon.PATH_RE`) it now keeps the route's own `Cache-Control` and `Content-Security-Policy`. Found on the way, not changed: the same overwrite already turns the file card's and the page thumbnails' `private, max-age=...` into `no-store`.

### Deploy

1. Migration `028_org_icons.sql` (`scripts/migrate.sh`). It queues nothing for existing firms by itself.
2. Restart `dataroom-convert` (new job kind `icon`), `dataroom-worker` (new pool `icons`, chores) and `dataroom-api` (new routes). No unit file changes: the worker unit already has network, the document service keeps none.
3. Once: `sudo -u dataroom -H bash -c 'set -a; . /srv/dataroom/.env; cd /srv/dataroom/backend; .venv/bin/python -m dataroom.worker icons'` (the backfill; without it the chores still work through every firm at 20 a minute).
4. `VDR_ICONS=0` in the environment switches fetching off (the tests set it).

`org_icon` jobs run only in their own pool: `worker.run_once` without kinds does not take them, so scripts and tests that drain the queue are unchanged (`tests/test_copies.py`'s "nothing left queued" check now leaves icon jobs out).

### Decisions for Ram

1. **Skip list** (`orgicon.PERSONAL`, `RESERVED_TLDS`): as above. A firm on a personal domain gets no icon (the page shows its fallback).
2. **Refresh** every 30 days; a failure is tried again after 1 day. Up to 20 firms queued a minute by the chores.
3. **Icons only from the firm's own domain** (and its subdomains and www). A site whose icon sits on a CDN of another domain (Squarespace, Wix, Shopify CDNs) falls back to `/favicon.ico`, which most such sites still serve. Allowing other hosts would raise the hit rate and tell those CDNs which firms we look at, one firm each.
4. **Largest first** means a 512 px manifest icon wins over a 180 px apple-touch-icon; a maskable-only manifest icon counts as half its size.
5. **Small sources** (under 32 px) are kept and marked, not dropped.
6. **User-Agent** names neither Surge nor a data room. The firm's server still sees our server's address fetch its home page once a month.
7. **No staff view** of `source`, `error` or a "fetch again" button: say if wanted.

### Tested (13 Nov 2026)

Full suite on the server, one run (13 Nov 2026, branch `favicon`): 511 collected, 510 passed, 1 skipped, none failed; 82 are new in `tests/test_orgicon.py`. Nothing in them reaches the internet: the network is a stand-in and the socket fails the test if anything connects. `tests/test_orgicon.py`: the skip list; public and private addresses (IPv4, IPv6, mapped, 6to4, CGNAT, metadata address); a name resolving to any private address is never connected to (the socket is replaced with one that fails the test); only https on the firm's domain, port 443, no user name; redirects checked one by one and at most 3; the icon cap on stated length (nothing read), on unstated length and through gzip, the home page cut at 256 KB; unknown encodings refused; a site that never finishes its headers cut off at the deadline; failures are Unreachable, never a crash; largest raster first across links and the manifest, SVG and other hosts left out, four tries at most, a manifest over 64 KB skipped; `/favicon.ico` when there are no links. In the real document service: an ICO's largest frame (not its first), letterboxing on transparent, crisp 16 px upscaling and a palette PNG, PNG text chunks dropped, SVG refused in three forms, damaged and unknown bytes refused, JPEG, GIF and WebP read, too large refused. Through the API, worker and database: a new firm queues one job; the worker (network stood in, decoding real) keeps a 128 x 128 PNG that is not the original bytes, the source size and 30 days to the next try, and makes no request for gmail.com or surge.example; the endpoint's 200, 304, `?v=`, 404 and 401 with their headers; who sees what (an outside person their own firm only, Admin all, a staff member scoped to one room only that room's firms, nobody signed in nothing, the API role cannot write); the batch endpoint; a domain change hides the old icon at once and fetches again; the 30-day refresh through `org_icon_due` and `queue_due`; a failed refetch keeps the icon and retries in a day; a 16 px source kept and marked; no domain and an SVG-only site give none.

## How far sharing reaches (13 Nov 2026, branch `scope`, migration 029)

Ram, 13 Nov: when sharing, staff choose how far it reaches, as in Notion (a page shared carries down to its sub-pages unless you limit it).

**What staff choose.**
- Sharing a file (Share on a file, "Add people, firms or emails"): **This file** ("Only {file}"), **Files in {folder}** ("Not the folders inside it") or **Everything in {folder}** ("Folders inside it and anything added later"). Before, only the first and last were offered.
- Sharing a folder: **{folder} and everything inside** (the default, today's behaviour) or **Only files in {folder}**. Folders inside it then keep their own access and do not inherit this grant.
- The same two choices sit under the levels in the menu of a firm or person set on a folder in Share, in each cell of the Access grid (and the folder panel's firm rows, which use the same picker) once a level is set there, and in a folder's share link form and its Edit link form.
- Rows say where it comes from: "From Financials, files only" on a file whose access comes from a files-only grant on its folder; "Files only" on the folder's own row; the Access grid cell reads "View, files only". People given a folder by name now also show in a file's Share as "From {folder}" (or "..., files only"), changed where it is set, as Box does; before, they did not show there at all.

**The rule** (`db/migrations/029_share_reach.sql`). Every entry on a folder, for a firm (`folder_perm`) or a person (`folder_person_perm`), has `subfolders boolean not null default true`. When the walk up the tree (`folder_level_core`, `folder_edit_core`, now through `folder_walk_level` / `folder_walk_edit`) looks for the nearest entry, an entry on a folder above counts only if `subfolders` is true; an entry on the folder itself always counts. So:
- files directly in the folder are covered either way, including files added later (they are read through their folder);
- a folder inside, including one made later, gets nothing from a files-only entry: it is as if the entry were not there, so the next folder up decides (if it has an entry that reaches down) or there is no access;
- an entry on a folder inside still decides there (a firm or person set on 2025 under a files-only Financials sees 2025, at the top, without Monthly's name);
- No access always reaches down (the API stores it with `subfolders = true`), as before.
Every door already goes through those two functions (row-level security on folders and files, `can_view`, `can_upload`, `my_level`, `file_level_core`, `file_edit_core`, the viewer, the Office editor, search, request lists, share links), so they all agree. `file_edit_core` also reads the person's own folder entry only where it reaches. `folder_group_source` and `folder_person_source` ("From X") follow the same rule. Two staff-only helpers say what a folder inside gets from above: `folder_group_level_in` (what "Same as {parent}" shows, and what "Restore" gives back) and `folder_group_source_in`; "Access removed here" lists a firm only when something really came from above.

Existing entries keep today's behaviour: the column defaults to true. Tested by building a room on the schema before 029 with every kind of entry (firm and person, View, Edit, Upload, No access on a folder inside, an ended entry, file entries and a hidden file), reading every person's and firm's level and Edit on every folder and file, applying 029, and reading again: identical.

**API.** `POST /api/files/{id}/share/email` takes `scope` "file" | "folder_only" | "folder" (anything else 400 "Unknown scope"); both folder scopes need `people.access`, as "folder" did. `PUT /api/folders/{id}/perms/{group}` and `/people/{person}` take `subfolders` (not sent: a new entry reaches down, an existing one keeps its reach, so a level picked in the grid never resets it). `POST /api/folders/{id}/share/email` takes `subfolders`. Share links: `POST /api/links` and `PATCH /api/links/{id}` take `subfolders` for a folder link (400 for a file link). Payloads: room `perms` and `person_perms` carry `subfolders`, `effective` carries `inherit`; file Share carries `from_subfolders` per firm and `folder_people`; folder Share carries `subfolders` on rows set there; links carry `subfolders`. Logged: `access.changed` and `access.person` carry `subfolders`, an email invite carries `scope`; `link.created` and every link audit entry carry the link's `subfolders`, and `link.changed` records `subfolders` from and to. Activity now describes `access.person` ("Set Financials to View only for Olga Berg", "Files only, not the folders inside it"); it used to show the bare action name.

**Share links reuse the grant path**, so they take the reach too (`share_link.subfolders`): the person entry a folder link gives carries the link's reach, changing it moves those entries with it (like the level and the end date; same permission, stamped "Edited by", logged), and turning a link back on restores them with its reach. A link "for everything" is no longer skipped for someone who already has the folder for its files only: "had access already" now also means the folders inside are open to them.

**Portfolio company rooms.** A company given its upload folder for files only uploads straight into that folder; the month folder `upload_target` makes would not carry the grant, so they could not have uploaded into it.

**Deploy.** Copy the code, `cd frontend && npm run build`, run `029_share_reach.sql` as the schema owner (three columns with defaults, one check, redefined functions, two new staff functions), restart `dataroom-api`. No unit, setting or one-off script. 029 redefines `folder_level_core`, `folder_edit_core`, `file_edit_core`, `folder_group_source`, `folder_person_source`, `upload_target`, `share_link_change_check`, `link_audit`, `share_link_after` and `link_redeem`; any later migration that redefines one of them must keep the reach.

**Not changed.** Per-person rows in the folder panel (Files, right column) set a level only; a person's reach is set in Share. Approving a request for a folder gives the whole folder, as before. The "View as {firm}" preview and "What they can open" follow the database, so they show the reach without change.

**Kept as they are (Ram, 14 Nov 2026: "ok too").** All three stay: a person's reach is set only in Share; approving a buyer's folder request gives the whole folder, folders inside included; No access always reaches into the folders inside.

**Fixed on the way.** The level menu in the Access grid (and the folder panel) laid its items out in two columns: an old `.lvl` grid rule from an earlier Share layout matched the menu's class. The menu is a plain list again, and the level menus in Share and the grid are 300 px wide like the scope menu, so the one-line descriptions do not wrap.

**Tested** (13 Nov 2026, on the server against the test database). `tests/test_reach.py`, 14 tests: files only from a file's Share by email and by firm, everything, the database deciding (not the API: `open_document`, `can_view`, `my_level` as the app role), files added later and folders made later, a firm and a person set apart on a folder inside a files-only grant, the grid keeping the reach, No access forced to reach down, the share payloads, a folder emailed for its files only, unknown scope 400, both folder scopes refused to a role with `files.share` but not `people.access`, a files-only folder link (widened, narrowed, off and on again, refused on a file link and to a role without the permission), "everything" links no longer skipped for people with files only, portfolio upload target, and existing grants identical before and after 029. `tests/test_files_upgrade.py` now expects `subfolders` in the room's `perms` and `person_perms`. Full suite, one run: 443 tests, 442 passed, 1 skipped, none failed, about 25 minutes. `npm run build` passed. Screenshots in headless Chromium (`demo/`, not in git): a file's Share and its scope menu, the folder's Share, its scope menu, a firm's row menu, the link form, the Access grid and a cell's menu, and the file scope menu in dark mode.

## Phone shell (14 Nov 2026, branch `phone-shell`, docs/PHONE.md sections 0 to 4, 12, 13, 14 and 16)

The shared frame every phone section is built on. Phone layout lives behind one breakpoint,
`@media (max-width: 760px)` and `usePhone()` (ui.tsx, a matchMedia hook on the same query). At 761 px
and up nothing changes: desktop screenshots before and after are identical (see Tested).

| Decision | Why |
|---|---|
| On a phone `App.tsx` draws `PhoneApp` (Phone.tsx) instead of the rail and the document tab strip | Spec section 1. The rail and the strip are not rendered at all, not hidden. |
| App tab bar: staff Rooms, Questions (waiting count), Trace (with `oversight.trace`), Settings; outside people Home, Questions (unread count), Account | Spec section 1. Outside people's Questions lists their threads across rooms (one `/threads` call per room; they have a few rooms). No new API. |
| A room brings its own tab bar: staff Overview, Files (files to review), Requests (waiting), Q&A (needing a reply), More (dot when access requests wait); outside people Files, Requests (only when they have any), Questions (unread) | Spec section 1. More is the route `#/room/{id}/more`: People, Access, Activity (with the permission), Settings, then the room's actions. Its pages are pushed (`‹ More`). |
| The room's actions (Upload to a folder, Invite, Preview as a group, Copy link, Trace) are the nav bar's ⋯ on each section root and the Actions group in More | "One ⋯ per screen". Section agents add their screen's own actions to the same ⋯. |
| Tab switches replace the route; opening a room, a More page or a document pushes | Back from a room returns to Rooms in one step, however many tabs were visited (iOS tabs have no back). |
| Back is the browser history. Every sheet, alert and pushed page adds a same-URL entry `{ vl }`; routes carry `{ vi }` | iOS swipe-back, Android back and the browser button close the top sheet first, then pop. A back step the app starts (Cancel, Done, swipe down) is queued, and a push waits for it (`whenSettled`), so the two never race. |
| Deep links on a phone get their parents seeded into history (`seedHistory`) | The first back from a link straight into a room lands on Rooms, never outside the app. |
| `Modal` on a phone: a title ending in "?" becomes a centred Alert; everything else a large Sheet with the main button in the title row, or at the bottom full width when its label is longer than 12 characters | All desktop dialogs adapt with no change in callers. Long labels ("Accept and enter") crowded the title. |
| Sheets: swipe down from large rests at medium when the sheet has both; from medium it dismisses | Matches iOS. Typing in a sheet counts as unsaved input: swipe, back and Cancel ask "Discard changes?". |
| An open document on a phone is one pushed page over everything; back closes it (and its tab) | Spec: only the active document, tab bar hidden. |
| Settings (staff) and Account (outside people) hold appearance, time zone, install and sign out | "Settings in one place". Security, New rooms and Your account keep their main fields open and the rest under "More options" (`MoreOptions`, same DOM on desktop). |
| Code split: Room (with Files, Requests, People, Comments, Share, Activity, Room settings), Viewer (with SheetView), Editor, Compare, Trace and Settings load on first use (`lazy.ts`); the room's code is prefetched when the browser is idle | Spec section 14. `fileicons.tsx` and `links.ts` hold the small helpers that used to pull Share, Editor and Compare into the first load. `share.css` and `editor.css` stay in the first stylesheet in their old order, so the desktop cascade is unchanged. |
| Service worker `public/sw.js`: cache first for `/assets/*` and `/fonts/*`, network first for the page, nothing else touched (never `/api`, `/office`, `/wopi`, never a non-GET) | Spec section 14. The build stamps it with a hash of the built page, so each deploy installs a new worker that takes over (`skipWaiting`, `clients.claim`) and deletes older caches. Registered only in production builds on a secure origin. |
| **Service worker kill switch** | Set `const KILL = false;` to `true` in `frontend/public/sw.js` and deploy. On its next check each browser installs that worker, which deletes every `vdr-` cache, unregisters itself and stops answering requests; the next page load runs with no worker. Removing the registration call from `main.tsx` alone is not enough (workers already installed stay). |
| Installable: `manifest.webmanifest` (Surge Data Room / Data Room, standalone, navy), icons 192, 512, maskable 512 and apple-touch-icon 180 drawn from the ant mark of `surge-logo.svg` on navy | Spec section 14. `api.py` registers `application/manifest+json` for `.webmanifest`; `deploy.sh` gzips it with the other text files. No other header rule changed: `default-src 'self'` already covers the worker and the manifest, and both get `no-cache` like the page. No favicon was added (the desktop tab icon is unchanged): Ram's call. |
| Install hint: one row in Settings or Account, once per person (`vdr:install:{account}` in the browser), with a dismiss button; iOS Safari gets one line (Share, then Add to Home Screen), Android Chrome the browser's own prompt from `beforeinstallprompt` | Never a banner. |
| Status bar style `default`, theme colour follows the app's own light or dark choice (main.tsx keeps both `theme-color` metas in step) | `black-translucent` would put white status text over the white nav bar in light mode. |
| Sign-in and the link page on a phone: the form in the upper third, six code boxes over one `one-time-code` field, paste keeps the digits, six digits submit, Resend after 30 s, WebOTP only where `OTPCredential` exists | Spec section 3. Desktop keeps the single field (it gains `autocomplete="one-time-code"` and the same paste handling, which change nothing on screen). |
| The rooms list on a phone has one Filter button (show, kind, stage) in a filter sheet; the choice is kept in this browser | "One filter button per list". |
| No DB migration | None was needed. |

**Left for the section agents** (spec sections 5 to 13): the content inside each room section still
renders the desktop components in one column (the Files folder tree and table, Requests, People,
Access, Activity, Room settings, the Viewer's toolbar, the Team table in Settings). They fit the
width, and wide tables scroll sideways inside the section, never the page.

**Measured.** Main JavaScript chunk 591.07 kB / 179.17 kB gzipped before; after: 262.34 kB / 84.24 kB gzipped. Lazy chunks: Room 53.75 kB gz, Comments 21.25, Viewer 16.42,
Settings 12.49, Trace 2.93. CSS 147.82 kB / 28.87 kB gzipped (was 129.4 / 25.1).
First load on a phone (iPhone UA, 393 x 852, gzipped bytes on the wire, service worker blocked):
| Screen | Before | After |
|---|---|---|
| Staff, Rooms (`#/`) | 174.0 KiB JS in 1 file before first paint | 81.9 KiB (main only) before the Rooms list shows; Room, Settings, Comments and Editor (87.5 KiB) follow when the browser is idle |
| Buyer, Home (`#/`) | 174.0 KiB, 1 file | 169.4 KiB, 5 files (on localhost the idle prefetch lands before the page is ready, so it is counted; the Home screen itself needs only the main file) |
| Staff, a room by link (`#/room/...`) | 174.0 KiB, 1 file | 169.4 KiB, 5 files |

Measured on the test instance over localhost, so the times (0.2 s to 0.6 s) say little; the bytes are
what a phone on a slow line waits for. Repeat visits load nothing: the worker answers `/assets` from
its cache.

**Tested** (14 Nov 2026). `backend/tests/test_phone_static.py` (6 tests): the worker is served as a
script with `no-cache` and the page's CSP, gzip included; the manifest has `application/manifest+json`
and its fields; icons are PNG; `/assets` stay immutable; the page policy still allows one inline
script; `/api` stays `no-store`; the worker source handles only `/`, `/index.html`, `/assets/`,
`/fonts/`, GET only, with the kill switch present and off. Full backend suite, one run on the server under the shared lock: 531 tests, 530 passed and 1 skipped (the real-clamd check), none failed.
In the browser (Playwright Chromium, phone emulation, iPhone 15 Pro 393 x 852, iPhone SE 375 x 667,
Pixel 7 412 x 915; staff and buyer; light and dark; scripts in `demo/phone/scripts/`, shots untracked):
93 checks, all passing on the final build. Covered: no rail or doc strip; both app tab bars and both room tab
bars; no sideways page scroll; sheet drag from medium to large, a fast swipe from large rests at
medium and from medium dismisses, the dismissed sheet's history entry is gone, back closes a sheet
and stays on the page, back with unsaved input asks first (Keep editing / Discard); the nav bar turns
translucent with its title on scroll; back from an action sheet keeps the room; More pushes People
with back "More"; back from a room returns to Rooms (tab switches do not stack); a buyer's back says
"Home"; sign-in and link page inputs are 16 px with the right `autocomplete`, `inputmode`,
`autocapitalize` and `enterkeyhint`; Continue stays above a 336 px keyboard; resend locked for 30 s;
a pasted code with a space signs in on its own. Every shot was looked at. Desktop at 1440 x 900,
eight pages in light and dark, shot from the old and the new build back to back: identical apart from
anti-aliasing at card corners and thumbnails (under 45 pixels), one relative time ticking over and
3 pixels of logo anti-aliasing. WebKit (Safari's engine) does not start on the test host (missing
libwoff1, libevent-2.1-7t64, gstreamer, enchant, libsecret, libmanette; system packages are not ours
to install), so `demo/phone/scripts/webkit.py` runs Playwright WebKit on the Mac against the test
instance through an SSH tunnel: iPhone 15 Pro and iPhone SE, light and dark, staff and buyer, 40
checks passed (tab bars, no sideways scroll, tab bar flush with the bottom, 16 px inputs, back closes
a sheet, back labels Rooms and More, back twice reaches Rooms, the code field, six typed digits sign
in). It found one thing Chromium did not: a focus ring on the sheet's Done button when a sheet
opened; sheets now move focus to the panel itself. Not covered by any engine here: real iOS safe
areas, the home indicator, the Share sheet, Add to Home Screen, and touch drags in WebKit (WebKit
has no CDP); those need a real iPhone.

## Redaction suggestions (13 Nov 2026, branch `redactsuggest`, migration 030)

Research behind it: `~/Work/surge-dataroom-briefs/redaction-research.md` (Datasite, Intralinks and Ansarada smart redaction, Microsoft Presidio, open rule sets).

**What staff get.** In the Redact panel of the viewer, **Suggest** reads the current version's stored page text (025) and lists what looks personal or deal-sensitive, grouped by category with a count ("Emails 3"). A group opens to its items, each shown masked to its first and last characters (`j••••••••m`) with its page; clicking one scrolls the page to it and selects it. On the page a suggestion is a dashed sky outline, never red; the selected one is a solid sky outline with a light fill and a small accept or reject bar. Accepting one turns it into an ordinary marked box (black, as before); nothing is burned in until **Apply redaction**, which works exactly as before (`redact.py`: the page is redrawn as a picture with plain black boxes, no overlay text). Every accept and reject can be undone until Apply (Undo button, Cmd or Ctrl+Z); J/K or the arrow keys move between suggestions, A accepts, R rejects, Escape clears the selection, all shown once in a one-time hint.

- **On by default** (checked or self-evident): Your terms, Emails, Phone numbers, Card numbers (Luhn and an issuer prefix), IBANs (country length and mod 97), Social Security numbers (SSA rules: no area 000, 666 or 900 to 999, no group 00, no serial 0000), Routing numbers (ABA check digit and Federal Reserve prefix, and a bank word on the line or the line before), and, only next to their own label on the line or the line before (or under that column heading in a table), Bank account numbers, Dates of birth, and Passport and licence numbers.
- **Needs review** (a switch, off by default, remembered per file in the browser): Names, Postal addresses and Salaries. They are found by rules, not checked, and the panel says so in one line.
- **Accept N checked numbers** accepts every pending card, IBAN, SSN and routing number at once: only the kinds with a real check. Every group also has accept all and reject all.
- **Your terms** are the staff's own words for a room (the target's real name, a customer, a codename), kept in the database for that room and shared by the staff who can redact there. Matching ignores case, keeps whole words only (Falcon is not found in Falconer), takes a possessive with it (FALCON's) and follows a phrase across a line break.
- **Rejected** items are remembered for that file (by a keyed hash, see below) and hidden on the next Suggest; "Show rejected (n)" brings them back with Restore.
- **Scans.** Migration 025 keeps no per-word OCR confidence, so a low-confidence word cannot be singled out. Every item on a page that was read by OCR is marked "Scan" instead, with "check it on the page" in its tooltip.
- **Placement.** Boxes are the stored word boxes (025), joined along the line so the `@` of an email or the dashes of a phone number are covered too; an item across a line break gets a box per line; a leading `+` that is not part of a stored word is covered by widening the box over it. The tests check that every box stays on its words.

**How it finds things** (`backend/dataroom/suggest.py`, about 830 lines, no new packages). Deterministic rules with validation, in the order above, then three steps across the whole file: a name found anywhere (a person in the room, a title such as Dr., a label such as Name: or Present:, a known first name followed by a capitalised surname, "Last, First") is then looked for on every page, as the full name, the surname alone when capitalised, and the first name alone when it is not followed by another capitalised word; a first.last email adds that person; overlapping items keep the stronger kind. Table columns are found from word positions, so a census with "Date of Birth", "Salary" and "SSN" headings has every value in those columns suggested even without a label on the line. The names of outside people in the room (two words or more; staff are excluded) are always looked for. At most 5,000 suggestions per file.

**What is stored, and where.** Suggestions themselves are never stored: they are worked out on each request and sent only to the person who asked.

| Table (030) | Holds | Who can read or write it (row-level security) |
|---|---|---|
| `redact_term` | the room's terms as typed (they must be searched for) | staff with Redact in that room; insert and delete only |
| `redact_rejection` | file, a keyed hash of kind, page and the normalised text, who and when | staff with Redact in that room; insert and delete only |
| `redaction_box` | each applied box: file, version made, page, position, reason (the category, or `manual` / `find`), a keyed hash of the text it covered | read by staff who can work in the room; written only by the person who just made that redaction version; never updated or deleted |

The hashes are HMAC-SHA256 under a key derived from the server's mark key, so a short or guessable text (a nine-digit SSN) cannot be found by hashing guesses from a database copy. The activity log gets one `file.redacted` entry per Apply with the count per category, who, and the version made, never the text; the Activity tab shows it on the same row as the new version ("Emails 3, Social Security numbers 1, Marked by hand 2"). Adding or removing a term logs `redact.term_added` / `redact.term_removed` with no detail, so the term text is not copied into the log. The original stays stored for Surge only, as before.

**Leak-trace rule.** Nothing about suggestions changes what an outside person sees until Apply: Suggest, accept, reject, terms and rejections write no version, page, copy, job, page text or search entry. A test compares all of those before and after, as the lender.

**Access.** `POST /api/files/{id}/redact/suggest`, `POST /api/files/{id}/redact/rejections`, `GET/POST /api/rooms/{rid}/redact/terms`, `DELETE /api/rooms/{rid}/redact/terms/{tid}`: staff with `files.redact` in that room only (403 for outside people and for staff without Redact, 404 for staff not on the room). Apply now also takes the version the boxes were drawn on and refuses with 409 if the file has moved on since.

**Accuracy** (`scripts/suggest_eval.py`, synthetic documents in `tests/redaction_corpus.py`; every person, number and address is made up). Each document is written as a PDF, read exactly as the worker reads it, and compared with what was planted. Recall counts a planted item as found only if every word of it is covered by suggestions of its own kind. The tuning set (12 documents: two payroll censuses, letters, wire instructions, guarantor forms, a CIM, board minutes) carries the traps: card-like order numbers that fail Luhn, invoice and PO numbers, ZIP codes, hire dates and closing dates next to dates of birth, a 214 dispatch line and phone-like part numbers, unlabelled nine-digit batch numbers, company names that look like people (Morgan Stanley, Grant Thornton, Charles River Associates, Grace Period terms, Will Rogers Park). After tuning, every kind is at 100% recall and 100% precision on it, which says only that the rules fit what they were tuned on.

The held-out set (7 documents: payroll with a different layout, memos, bank forms, a CIM with unusual names) was written after tuning. First run, detector untouched (two labelling mistakes in the set itself were corrected first: a 1-800 number and the codename in a page header were real items that had not been marked as planted):

| Kind | Recall | Precision | Why |
|---|---|---|---|
| Phone numbers | 6 of 8 | 100% | two numbers written as ten bare digits after a Phone label |
| Card numbers | 2 of 2 | 50% (2 wrong) | a 16-digit plan number that passes Luhn with a Visa prefix: a real trap no rule can tell apart |
| Social Security numbers | 0 of 32 | none suggested | nine digits with no dashes under an "SS#" heading: the heading was unknown |
| Names | 24 of 62 (39%) | 93% | prose names whose first name is not on the list, first names alone, names in a "Last, First" column; wrong: a company (Brent Industrial) |
| Postal addresses | 4 of 6 | 100% | a UK address on one line was only partly covered |
| Everything else | 100% | 100% | |

The rules were then fixed for the general cases (bare ten-digit phones after a label, the SS# heading and other headings, one-line UK addresses, "Last, First" columns, a company-word stoplist), so the set is no longer independent: now 100% for every kind except Card numbers (precision 50%, the same plan number, kept as the honest case) and Names (48 of 62, 77% recall, 100% precision).

**What is weak, plainly.**
- **Names** are the weakest. Prose names whose first name is not on the list of about 740 common first names, with no title or label, are missed (Quentin Lockwood, Rosalind Achebe in prose), and so is a first name used alone before the full name appears. Names in the room's people list are always found. Companies named like people are mostly avoided by a stoplist, which will never be complete. Expect to read the pages yourself for names; that is why they sit under Needs review.
- **Addresses** are US and UK forms only (number and street type, PO Box, "City, ST 12345", UK postcodes). A foreign address or a street with no type word is missed.
- **Card numbers**: any 13 to 19 digit number with a card prefix that passes Luhn is suggested; about one in ten random 16-digit numbers passes Luhn, so expect the occasional account or plan number. A number wrapped across two lines is missed.
- **Dates of birth, bank accounts, passports and licences** need their label nearby; an unlabelled one is missed by design (a bare date or nine digits is far more often something else).
- **Scans**: only as good as the OCR text; low-confidence words are not singled out (no confidence is stored).

**spaCy (measured, not shipped).** `en_core_web_sm` 3.8 in a throwaway venv on the server, CPU only, on top of the rules: held-out name recall up 8 points, name precision down 14 points (it tags products, places and company names as people), 2.6 s more per 100 pages, about 100 MB more in each API process and about 400 MB on disk. Not worth it for names that already sit under Needs review. `phonenumbers` is not in the server's venv, so phone numbers use our own rules with the ITU calling codes; nothing was installed on /srv.

**Speed.** On 100 dense pages (31,046 words, 1,649 suggestions): the rules take 0.54 s on a laptop. Through the API on the server, on a 100-page file in a throwaway instance, three runs while other branches' tests were running: 1.12, 1.28 and 1.36 s for the whole request (0.07 s reading the page text from the database, 0.9 to 1.2 s finding). The 7-page guarantor pack took 0.05 s.

**Tests.** 16 in `tests/test_suggest.py`, which needs no database (the checks, box placement, formats found, traps not suggested, labels on the previous line, terms, people and names spread through the file, census columns, OCR flag, accuracy floors at the figures above for both sets, 100 pages under 5 s, hash normalisation, and that the frontend's category names match the server's), and 13 in `tests/test_redact_suggest.py` (suggestions on the stored word boxes; terms added once whatever the case, never in the log; outside people in the room and in another room, a read-only staff member and staff not on the room refused on every route; the three tables refuse writes that break their rules; a rejection kept by hash and undone; nothing an outside person sees changes until Apply, compared as the lender; Apply keeps a reason per box and one log entry with counts and no text, and a second Suggest on the new version finds nothing left of what was applied; 409 for an older version; nothing suggested before the virus scan passes a version).

**Tested.** One full run on the server on 13 Nov (main at a70b4c0 plus this branch): 376 tests, 374 passed, 1 skipped (`test_gate.py`, no real clamd), 1 failed: `test_apply_keeps_reasons_and_logs_once_without_the_text`, whose assertion expected the email's box before the SSN's while the API stores them in the order sent. The assertion was fixed after the run; neither it nor the PDFium lock in `redact.py` (below) has been through a full run yet. `npm run build` passed. In the UI, only the panel before Suggest was checked in headless Chromium; the demo instance was stopped to free the shared test lock before the rest was taken.

**Found on the way: PDFium from two threads.** The first demo instance died with "double free or corruption" when the Redact panel read a page's text (`redact.text_layout`) while page images were being drawn in another thread of the same process. `copies.py` already had a lock for this (`_pdfium`); `redact.find`, `redact.text_layout` and `redact.apply` now take the same lock. This predates suggestions and can happen on the live API today when someone opens Redact. `redline.py` calls PDFium in the API process too and was not checked.

**Decisions that are Ram's.**
- spaCy left out (above). The design keeps a slot (`suggest(..., ner=...)`) if a better local model is ever wanted.
- Terms are per room and shared by everyone who can redact there, not per person.
- A rejection is remembered per file, kind, page and text: rejecting "Jordan" on page 3 does not hide "Jordan" on page 5.
- Outside people's names in the room are always looked for; staff names never are.
- Card-like numbers made of two or fewer different digits (4111 1111 1111 1111, the best-known test number) are not suggested.

**Deploy.** Migration `030_redaction_suggestions.sql`; no new packages; build the frontend; restart `dataroom-api`. No worker change and no backfill: suggestions use the page text 025 already stores.

## Prepared before it is asked for (16 Nov 2026, branch `warm`)

Ram: "Whenever the person clicks Redact, the server should have that file in its cache so we are not waiting when they save. We know they will do it, so we prepare it." Same for Edit.

**What is prepared, and when.**
- **Redact** (`POST /api/files/{id}/redact/warm`, sent when the pointer reaches Redact and every 2 minutes while the panel is open): the current version decrypted, and the text layout of up to 60 pages (Find and selecting text). Kept in `warm.py`: per API process, shared between the two through `/dev/shm/dataroom-warm`, 256 MB cap, each entry gone 5 minutes after its last use. Entries are keyed by storage key and a digest of the wrapped key, so a rewritten key (an editor's working copy) is never answered from old bytes. The route checks permission exactly as Apply does, so the cache never widens access.
- **Edit** (`POST /api/files/{id}/edit/warm`, on the pointer reaching Edit in the viewer or the file menu): the draft, the editable drawing of a PDF, or the original, decrypted. The same pointer also asks for the editor's details and, for the Office editor, its token, and loads the editor's code; the first time per editor version it prefetches the Office editor's own files, which the editor otherwise fetches one after another (its language files alone took eight round trips).

**Measured: decrypting was never the slow part.** About 5 ms for a 2.8 MB CIM. The time was in the sandbox check (640 to 880 ms, half of it Python importing its libraries in a fresh child), in the worker drawing every page of the new version to find the unchanged ones, in the viewer asking for a page and then waiting 1.5 s before asking again, and in a second round trip to open the new version. So most of the gain is from these, not from the cache:
- **Sandbox children started ahead** (`convert._Spares`, `VDR_SANDBOX_SPARES`, default one per checker): a child that has already imported its libraries waits on stdin for its job (`python -m dataroom.sandbox wait`), with the same limits, environment and session as before. Check of a redacted CIM: 640 to 880 ms before, 362 to 377 ms after.
- **Unchanged pages found without drawing them** (`copies.page_prints`, `same_pages`): a structural fingerprint of everything a page is drawn from (contents, resources, inherited boxes and rotation, optional content, forms), 8 to 9 ms for the CIM. The carry then draws only the redacted pages; anything unreadable falls back to drawing every page, as before.
- **The page waits for its copy** (up to 2.5 s, at most 8 waiting at once) instead of answering 202 and being asked again 1.5 s later; the viewer asks again after 100 ms when the server says it waited.
- **Apply opens the new version in its own answer** and prepares the redacted pages at the width the viewer will show them, which is the width without the redaction panel (it closes on Apply); before, the viewer first asked at the narrower width and then again.
- **Commit of an edit** runs the Office file's check alongside its conversion to PDF instead of after it.
- Smaller: a caller looks for its answer from 5 ms rising to 100 ms (was a flat 100 ms; 200 ms for conversions), and the document service picks up a check within 20 ms (was 100 ms); `redact.apply` now holds the PDFium lock while drawing (it drew without it).

**Before and after** (throwaway instances of main at 128396a and of this branch on the test database, same server, one after the other; Willow's current version, 6 pages, 2.8 MB; headless Chromium at 250 ms latency):

| | main | warm |
|---|---|---|
| Apply redaction: the answer | 0.91 to 1.19 s | 0.57 to 0.62 s |
| Apply redaction: redacted page on screen | 2.04 to 2.85 s, median 2.53 (5 runs) | 1.49 to 2.17 s, median 1.71 (11 runs) |
| Save of a redaction, server only | 708 to 818 ms | 540 to 622 ms |
| Edit, first time in a browser (Word) | 4.25 to 4.54 s | 1.58 to 1.94 s |
| Edit, again (pointer on Edit for 0.4 s) | 1.32 to 1.44 s | 0.69 to 0.91 s |
| Saving an edit (commit) | 1.17 to 1.81 s | 0.35 to 0.39 s |

The first redaction right after an upload took 3.9 s on both: the new file's text index was still being built and took the CPU. Edit "again" without the pointer resting on Edit first was 1.44 s; what is left is the editor's own start (its websocket and loading the document), about 0.6 s at this latency.

**Tests.** `tests/test_warm.py` (no database: the cache, expiry, the byte cap, sharing between processes, rewritten keys, layouts, fingerprints, carry draws only changed pages and matches a full carry, spare children) and `tests/test_warm_api.py` (who may warm up, entries expire, Apply gives the same version with and without a warm-up, the visit in Apply's answer, the page wait), plus one in `tests/test_editing.py` for the Edit warm-up.

**Deploy.** No migration, no new package. Build the frontend; restart `dataroom-api` and `dataroom-convert` (the spare children and the faster polling are in the document service); the worker needs a restart for the carry change. For Ram, not done: Collabora keeps one editor process started ahead (`num_prespawn_children` 1 in /etc/coolwsd/coolwsd.xml, default 4); opening two documents close together waits for a new one to start.

## Carrying a person's own copy to the next version (16 Nov 2026, branch `carryown`, migration 037)

**The bug, measured on the live site.** Three redactions in a row on a 6-page file, each saved as its own version: the redacted page was on screen 2.43 s after Save on the first, 28.0 s on the second, 41.6 s on the third. 035 carries one ready spare of the old version forward, which is why the first was fast. The spare queued to replace it is marked from nothing (about 45 s for 6 pages on the marks pool), so at the second save there was no ready spare: the person's copy of the new version was marked from nothing at priority 10 while that spare competed for the same CPU.

**What changed.** The person who saved already holds their own copy of the version before, almost always ready (they were just looking at it). It is now carried to the new version, with the same code, so only the tiles the save changed are marked again and every other page is copied.

- **A new row, not the old one moved.** `view_session.copy_id`, `page_sent` and `page_view` name a copy; a copy row keeps meaning "these exact pages of this version". The carry inserts a new `marked_copy` row for (person, new version) with `carried_from` pointing at the old one; the old row and its stored pages are never touched. (The spare carried in place by 035 is still moved: nobody was ever given it.)
- **The code.** The mark is the code, and carrying keeps the old pages' mark, so the new row must carry the same code. `marked_copy.code` was `unique`. Replaced by: a unique index on `code` where `carried_from is null` (every code has exactly one first row, and `new_code()` collisions are still caught there), `unique (code, version)`, and a trigger `carried_copy_check` that refuses a carried row unless the row it names has the same code, the same file, the same person (not a spare) and an earlier version, and refuses a first row (or a spare handed a code) whose code is already on a carried row. So a code still leads to exactly one person and to at most one row per version. Keying the mark by account instead was rejected: it changes what every existing copy's mark means and what the leak path reads.
- **Every place that looks a copy up by code, checked.** `api.trace_file` reads a code from the leak and looks it up among the file's copies: every row with that code is the same person, so the name is right; it now reports the row of the version the leak was read in, so the version shown is right too. Its dot-code candidates are per copy row and version, unchanged. `sheet_api.codes_for` looks codes up per (file, version): one row per code there. `view_session.code` is a copy of the row's code. Nothing else in `backend/` or the migrations looks a copy up by code (grep for `code` in SQL across both).
- **`copies.carry_copy` from one copy to another** (`source_id`): an unchanged page (same drawing per `same_pages`, or same pixels) is the source's stored blob opened and sealed again under the new copy's key and binding (`_reseal`, no drawing, no image decode, milliseconds); a changed page is marked from the source's base exactly as the in-place carry does. Without `source_id` it is the in-place carry of 035, unchanged.
- **Whose copies are carried.** In `add_version`: the saver's own, at priority 10, ahead of everything, for a redaction or an edit only (an uploaded version is a different document; it is marked from nothing as before). The ready spare is still carried, at priority 20 behind theirs (10 when there is no own copy, as before). In `open_document`: when someone opens a version they have no copy of and no ready spare is waiting, their own newest ready copy is carried for them (priority 10) instead of a spare still being marked from nothing, or a new copy marked from nothing. A ready spare still goes first: it is already done, a carry takes a second or two. Carrying every holder's copy at save time was considered and rejected: in a room with dozens of readers every save would queue dozens of carries, most thrown away by the next save in a back-to-back sequence, and the work would sit in front of spares; carrying on open does it only for people who actually come back, when they do, at the cost of a carry instead of a 45 s build, with access checked by `open_document`'s own rule at that moment.
- **Which earlier copy.** `own_copy_to_carry`: the person's newest *ready* copy of an earlier version, provided every version after it was made by a redaction or an edit. A copy still being built is never waited for: it is skipped, and with no ready copy the old path is taken (the spare, or a copy marked from nothing). If the source stops being ready between queueing and the job running, the worker marks the copy from nothing (`worker.mark_copy`).
- **Access.** Nothing is carried for anyone but the saver (who just passed `add_version`'s permission check) or the person opening (who just passed `open_document`'s). Someone whose access was withdrawn gets nothing: their open is refused before any row is made.
- **Unchanged elsewhere.** The page wait in `api.py` (`PREP_WAIT`), `warm.py`, spares, compare visits, and the cost of every other open.

**Before and after** (throwaway instances of main at e8b5001 and of this branch on the test database, same server, one after the other; Willow, 6 pages; five redactions in a row, each saved as its own version, the next one as soon as the redacted page was on screen; `~/Work/surge-dataroom-carryown-perf/b2b.py`, time from pressing Save to the first strip of the redacted page):

| Run | main | carryown |
|---|---|---|
| 1 | 2.23 s | 2.68 s |
| 2 | 25.12 s | 2.31 s |
| 3 | 44.58 s | 2.58 s |
| 4 | 46.64 s | 1.93 s |
| 5 | 18.54 s | 1.88 s |

On main, from run 2 on, the person's copy of each new version was marked from nothing (jobs of 47 to 60 s). On this branch every one of the five was carried from their own copy of the version before (each job 1.2 to 1.9 s), and the spare carried behind it (1.2 to 1.9 s) was ready again before the next save, so after the setup no copy at all was marked from nothing.

**Tests.** `tests/test_carry_own.py` (6, database and the real mark model): three saves in a row each carry the saver's copy to a new row with the same code, first in the queue, a few tiles marked and never a page from nothing, the old row untouched; carried pages equal the same mark carried in place through the same versions, and untouched pages equal `build_copy`; a code leads to one person and the constraints refuse a second first row, a carried row for someone else, a carried row with another code and two rows in one version; someone coming back is carried when no spare is ready and takes the ready spare when there is one; a copy still being built is not waited for, and a carry whose source stopped being ready is marked from nothing; nobody whose access was removed is carried, and an uploaded version is not carried. `tests/test_api.py`: the spare carry's priority. Full suite on the test database: 596 passed, 1 skipped (no real clamd), none failed.

**Safe on live data.** 037 adds a nullable column, drops the old unique constraint and builds two unique indexes over existing rows (all codes there are already unique, all `carried_from` null), adds a trigger and replaces three functions. The table is small; the locks are brief. Existing rows keep their meaning.

**Not changed: index jobs waiting behind marks.** Measured on the live test: `index` jobs sat queued throughout. `jobs.target_size` starts an extra worker only when the whole cap fits the budget. With `VDR_RAM_BUDGET` 3072 MB, the permanent workers (scan 160, check 2 x 160, convert 160) and two marks workers (2 x 1000) use 2640 MB, leaving 432 MB, less than one index worker's 512 MB cap. Index (0 permanent workers) starts only after the extra marks worker has been idle for 60 s. Not a lockout, a delay; the fix is a judgement call (lower the index cap, which is a guess anyway; give index one permanent worker; or let a pool with work and no worker exceed the budget by one), so it is left for a decision rather than changed here.

## Layers and renditions: the seams (16 Nov 2026, branch `seams`, migration 038)

Package A of `ARCH-content-editing-and-branches.md` (section 11). Nothing anyone is served changes. It lays the places later packages plug into, so after it they add new files instead of editing `api.py`, `worker.py` or `jobs.py`.

**Migration number.** The plan says 040. 031 to 033 are still kept for `qa-gaps` and 034 to 037 are taken, so this is 038. Later packages take the next free number when they land, not the plan's.

**Routes: `dataroom/seams.py`.** A module named `*_api.py` decorates its mount function with `@seams.routes`. `api.create_app` imports every `*_api` module (by file name, nothing else is imported) and calls each registered mount once, in module-name order, with one `seams.Ctx`: the app, settings, db, store, master, cfg, mailer, spool, and the same helpers api.py's own routes use (`user`, `one`, `staff_only`, `need`, `need_on`, `can`, `room_of`, `ip`, `cookie`, `sha`). They mount after every route api.py and the existing modules add and before the web app catch-all. The five existing modules (`sheet_api`, `settings_api`, `editing`, `requests_api`, `orgicon`) keep their explicit calls: their position among api.py's routes is part of how requests match today, and `sheet_api.mount` returns helpers api.py uses. Moving them buys nothing and risks a route matching differently. Example:

```python
# dataroom/branches_api.py
from fastapi import Depends
from . import seams

@seams.routes
def mount(x: seams.Ctx) -> None:
    @x.app.get("/api/files/{file_id}/branches")
    def branches(file_id: str, uid: str = Depends(x.user)):
        with x.db.tx(uid) as c:
            x.need_on(c, None, "file", file_id)
            ...
```

**Job kinds: `worker.register_kind`, not `register_stage`.** The plan says "job kinds through `register_stage`". That function is the after-pages chain of an upload (`ocr`, then `index`, before the version is recorded), with a fixed order and a different handler shape. New kinds (`build_rendition`, `rebase_branch`, `analyse`, `make_delta`, `block_map`) are free-standing jobs, so they get their own seam. A module named `*_jobs.py` calls `worker.register_kind(kind, handler, pool, new_pool=None, lease="5 minutes", on_failed=None)` at import. `handler(c, ctx, job)` gets the autocommit connection, the worker `Context` and a `worker.Job` (id, kind, file_id, payload, attempts, priority). The worker and the supervisor import every `*_jobs` module (`worker.load_kinds`, also in each spawned worker process). The kind then:
- is dispatched in `run_once` before the built-in chain, with the same rule as the built-in kinds: retried up to three times, failed at once on `worker.Fail`, `on_failed(c, job, message)` called when it fails for good;
- joins the pool it names, or brings a new one (`jobs.all_pools()` is `POOLS` plus these, and it is what `supervise` runs; `VDR_POOLS` sizes them like any pool). A built-in pool's size stays set in `POOLS` only; a kind cannot bring a pool under a built-in name;
- may set its own lease, which `recover` uses to put back a job whose worker stopped.

Built-in kind names are refused, as are a second handler for a taken kind and a registration from a module not named `*_jobs` (discovery would miss it in the worker processes). `run_once`'s default kinds, used by tests and one-off runs, are unchanged; pools pass their kinds explicitly. Example:

```python
# dataroom/renditions_jobs.py
from . import worker
from .jobs import Pool

def build(c, ctx, job):
    from . import renditions          # the heavy module is loaded only when a job runs
    renditions.build(c, ctx, job.payload["rendition"])

worker.register_kind("build_rendition", build, pool="renditions", new_pool=Pool((), 1, 2, 600, scale=True), lease="10 minutes")
```

**What main is.** The plan says both "a null `rendition_id` means main" (existing rows) and "`my_rendition` returning null means being prepared, never main". Both hold with a constant: `main_rendition()` is the nil uuid, which no real rendition can have (`rendition.id` refuses it). Columns store null for main, so no existing row changes. `my_rendition(f)` returns `main_rendition()` for main and null for someone who may not see the file (and, from Package E, for someone whose branch is held or being prepared). Readers compare `coalesce(t.rendition_id, main_rendition()) = my_rendition(f)`, which is false for null, so null never reaches main.

**038, what it adds.**
- `file_original` refuses UPDATE, DELETE and TRUNCATE from everyone, the schema owner included (triggers `file_original_frozen`, `file_original_no_truncate`). A whole version being deleted still takes its original with it: that delete comes through the foreign key's cascade, one trigger level down, and is let through. `purge_original()` (section 5.3, admin, logged) does not exist yet; when it is built it is the one change to this trigger.
- `file_layer`: one row per add-on, as section 4 lists, except `branch_id` has no foreign key yet (the `branch` table is Package E's). Never deleted except with its version; only `enabled`, `disabled_by` and `disabled_at` may change, and switching off records who and when.
- `rendition`: the recipe (file, base version, content key, ordered layer ids, engine) never changes once written; the record (status, pages, page map, pixel hash per page, verify report, frozen) and the cache (`blob_key`, `blob_wrapped`, `blob_aad`, all or none) do. Unique per (file, content key), so two branches that come to the same content share one. Not deleted except with its version.
- `rendition_id`, nullable, on `marked_copy`, `view_session`, `doc_chunk`, `file_text`, `sheet_layout`, `compare_visit`, each with a `NOT VALID` foreign key to `rendition` (new rows are checked; existing rows are null).
- `my_rendition(f)`: main for staff who work in the room and for outside people who may see the published file; null otherwise.
- `rendition_blob(f, r, v default null)`: for a caller who is served `r` (or works in the room). Main: the version's own PDF (the current version, or `v`; someone outside only a version they hold a copy of, as `session_source` allows). Any other rendition: its cached blob, or, when it is not built or was evicted, `ready = false` with a `build_rendition` job queued at priority 10 (one per rendition). It never returns other bytes in place of the ones asked for. A SQL function cannot wait, so "queues and waits" (plan section 4) is split: the function queues, and the Python reader in Package F waits. Until F registers `build_rendition`, such a job waits in the queue untouched; nothing creates one, because no rendition other than main exists.
- RLS: staff who work in the room read `file_layer` and `rendition`; the worker reads layers and writes renditions; outside people read neither (they are served through the two functions).

**Safe on the live database.** Additive only. Each `ALTER TABLE ... ADD COLUMN` adds a nullable column without a default: a catalogue change, no rewrite, no scan. Each foreign key is `NOT VALID`: no scan of existing rows. New tables are empty. Triggers are created on `file_original`, which nothing updates or deletes today (checked: no code, migration, script or test does; the only write is the insert in `set_original`, which is a plain insert with no `on conflict` update). The migration sets `lock_timeout = 3s`, so it cannot queue the API behind a long transaction: it fails and is run again. Measured: on the test database it applies in 54 to 144 ms. `test_038_applies_while_a_session_is_using_the_copy_functions` applies 038 on a database at 037 while one app connection, which has already run `open_document`, `session_copy` and `session_source` (so plpgsql has cached `marked_copy`'s row type), stays open; the same connection then opens the file again and a second person opens it for the first time, both through the new column, with no error. Not applied to the live database here.

**Not done in A, and who does it.**
- The five functions (`open_document`, `session_copy`, `session_source`, `session_text_source`, `compare_sources`), the `doc_chunk` policy and the file listing are not switched to `my_rendition` here. Package G owns them and their call sites (migration after 038). Rewriting them twice would mean two chances to drop a check like 008's `can_view_file()`; today they serve main by construction, because nothing else exists.
- Unique keys. `marked_copy` has `unique (file_id, version, account_id)` and, since 037, `unique (code, version)` plus `carried_copy_check` (a carried row is for a later version). With branches one person can hold a main copy and a branch copy of the same version under the same code, so Package E must make them `unique nulls not distinct (file_id, version, rendition_id, account_id)` and `(code, version, rendition_id)`, and let a carried row move to another rendition at the same version. The plan's "(file, rendition, account)" leaves out the version, which 037 needs. `doc_chunk`'s and `file_text`'s and `sheet_layout`'s primary keys (`file_id, version[, page]`) likewise need the rendition when F writes rows for a branch; a nullable column cannot be in a primary key, so use a unique index with `nulls not distinct`.
- Indexes on the `rendition_id` columns: none yet (every value is null; an index would only cost a build on live). F or G add the ones their queries need.
- `file_original.role` (`master` or `as_sent`): Package P, with source attach.

**Speed.** No path a person uses runs any new code: the page, thumbnail, find, search, download, trace, compare, sheet and editing paths call the same functions as before, and `my_rendition` is not called on any of them, so there is no before and after to measure for A. Measured for Package G, in the test database, as a lender, each call made for real in a loop of 2,000: `my_rendition` 1.36 to 1.43 ms a call, of which `can_view_file` alone is 1.24 ms. That is too much to add to every page fetch. So the rule for G: a visit records its rendition once, when it is opened (`view_session.rendition_id`, set in `open_document`), and the page, strip, thumbnail and text paths read it from the session row they already read. `my_rendition` runs once per open, never per page.

**Tests.** `tests/test_rendition_main.py` (18): routes from a `*_api` module mount without api.py and are refused from any other module; discovery imports by name only; a `*_jobs` kind gets a new pool or joins a built-in one, `VDR_POOLS` sizes it, and bad, built-in, duplicate and misplaced registrations are refused; a registered kind is taken, retried three times, failed at once on `Fail`, reported to `on_failed`, and put back after its own lease; 038 applies under a live session; with a rendition and a layer planted on the file whose blob does not exist, open, page, thumbnail, find, search, staff download (the file as uploaded), trace (names the lender), a redaction, compare, a sheet and a PDF edit all work and serve main, and every row they wrote in the six tables has a null `rendition_id`; `my_rendition` is main for staff and the lender, null for someone outside the room, signed out or on an unpublished file; `rendition_blob` for main is exactly what `session_source` gives the visit; originals refuse update (even a no-op), delete and truncate from the schema owner and the API, and still go with their version; a layer is switched off with who and when and is never rewritten or deleted; a rendition's recipe never changes while its cache may be evicted; an evicted rendition queues one build at priority 10 and returns no bytes, staff read layers and renditions and outside people do not.

## Branches: the schema (16 Nov 2026, branch `branchschema`, migrations 039 to 041)

Package E of `ARCH-content-editing-and-branches.md` (sections 4, 8, 9, 11 row E and 18), shaped by the branch screens in `surge-dataroom-branchesui/design/figma/BRANCHES_SPEC.md` and the prototype `branches.html`. Nobody is served anything different yet: the five readers, the `doc_chunk` policy and the file listing still serve main (Package G moves them onto `my_rendition`), and nothing builds a branch's rendition yet (Package F).

**Ram's decisions, as built.**
- Per person and reusable: a branch has an audience of any number of people, firms and room groups. Children allowed, at most 4 deep, on the same file.
- Never in main's version history: a branch makes no `file_version` row. Its own list is `branch_state`.
- Follow main: off by default. Turning it on (at share time with `branch_create(..., follow => true)`, or later with `branch_follow`) only records who asked (and, optionally, the teammate named in the prototype's "Waiting for Jacob Lee"); it is on once someone else with `branches.approve` approves. A check constraint makes `follow_main` impossible without an approver who is not the requester, even for the schema owner. Off: at once, no approval, even on a frozen branch.
- Edited branches: off by default, per room (`room.branch_edits`), changed only by someone with `rooms.settings`. An edit also needs a reason and a second person (never the one who asked), checked again at publish, so switching the room off later stops any edited state from going live.
- Hard remove (`branch_purge`) is Admin only and only after a soft remove (`branch_remove`, `branches.manage`). I read "hard remove is admin only" as deleting a branch for good; "remove for Surge too" (rewriting an original, decision 4) is `purge_original()`, not built here.

**Tables (040).** `branch` (tree, name and reason for staff, follow main with asked/approved, `frozen_at`, `expires_at`, `removed_at`), `branch_audience`, `branch_layer` (a branch's own layers, on or off per branch), `branch_edit` (reason, requested, approved or sent back), `branch_state` (seq, base version, ordered layer list, the parent's state it was made from, rendition, status, carry report, published and superseded times). `file_layer.branch_id` gets its foreign key (same file). `view_session.branch_state_id` records the state a visit was served: renditions are shared by content key between branches, so the rendition alone cannot name the branch in a trace. Permissions `branches.manage` and `branches.approve`, after `files.share`; Admin, Deal lead and Member get both on deploy (they already held every permission, as with 026), Read only and custom roles do not.

**Who gets which line.** A person entry beats a firm entry, which beats a group entry (plan section 8.2 names person, group, profile; the screens add firms, "a firm row sets everyone at once" and "set apart"). A firm is narrower than a room group, so it sits between them. An entry may name main (`branch_id` null): that is how someone is set apart from their firm's branch back onto main. One entry per person, per firm and per group per file at a time (partial unique indexes), so the only clash possible is a person in two groups whose entries name different lines. Adding such a group entry is refused with the names. When a membership change makes one later, that person is held: `my_rendition` is null and `branch_held(f)` lists them for staff. A branch cannot publish while someone is held because of it. Staff are never in an audience: they always see main (view as is Package J). Audience changes take effect at once; what a line serves changes only when it publishes.

**`my_rendition(f)` (041).** Staff who work in the room: main. Not allowed to see the file (or signed out, or unpublished): null. Otherwise the deciding entry: none or main, main; held, null; a branch, the rendition of its live state, or null when it has nothing live, or it or any branch above it has ended or was removed. A removed branch does not drop its people to main: they are held until staff move them. Same signature as 038; `rendition_blob` already calls it, so a branch reader gets their rendition's blob and nothing else, main's included.

**Publishing.** A change (a layer switched, a layer added, a new base) makes a draft with `branch_draft`, discarding any open one. The draft snapshots the layers: for a child, every layer of its parent's live state, then its own enabled ones by `ord`. Nothing reaches the audience until `branch_publish(state)`, which requires: the branch not frozen, ended or removed, nor any branch above it; the state a draft (not `needs_update`); a rendition of exactly its recipe (file, base, layer list) with status `ready` and `verify_report.clean = true`; `carry_report.lost` and `.ambiguous` zero; every layer still enabled; a child made from its parent's current live state; every content layer approved by a second person, with edits on in the room; nobody held because of this branch. The old live state is superseded in the same transaction, so `branch_state` is the history of what each audience was served and when. Contract for Packages D and F: the verify report says `{"clean": true}`; the carry report says `{"lost": n, "ambiguous": n, ...}`; F fills `rendition_id` and `carry_report` on drafts (the worker's only update rights) and may insert drafts; a trigger refuses any `live` or `superseded` status from the API's role or the worker, and refuses to change the recipe of any state or the rendition of one that has been live.

**Freeze and end date.** Frozen: serves its last live state and refuses drafts, layer changes, publishing, follow on and approvals; audience changes are still allowed (who, not what). Ended: serves nothing, and neither do its children; its states stay.

**039: keys per rendition (section 18's corrections).** `marked_copy`: a unique index on `(file_id, version, coalesce(rendition_id, main_rendition()), account_id)` replaces `(file_id, version, account_id)`, and `unique nulls not distinct (code, version, rendition_id)` replaces `(code, version)`. Section 18 says "nulls not distinct" for the first one too; taken literally that would also make `account_id` nulls not distinct and allow only one spare per version, so main is folded into one value with `coalesce` and spares stay many. `carried_copy_check` now also lets a carried row sit at the same version in another rendition (a person's main copy carried to their view-as or branch copy), still with the same code, file and person. `file_text`, `doc_chunk` and `sheet_layout` lose their primary keys for `unique nulls not distinct` keys with `rendition_id` (`doc_chunk` keeps page before rendition so page lookups use the index prefix). `sheet_number`'s foreign key named `sheet_layout`'s old key: it now points at `file_version` (same lifetime) and gains `rendition_id`. The three `on conflict (file_id, version)` statements in `worker.py` and the one in 025's `queue_text` named the old key; they now insert with `on conflict do nothing` and then update main's row, which works before and after 039, so deploying the code and the migration in either order is safe. The worker's other `file_text` updates and its `doc_chunk` delete now touch main's rows only (`rendition_id is null`), so a branch's rows on an older version survive main being re-read.

**Safe on the live database.** 039: no table rewrite; new unique indexes are built over rows that already satisfy them (all `rendition_id` null, old keys unique), under a SHARE lock for the build (reads continue); the new foreign key is NOT VALID. 040: new tables are empty; `room.branch_edits` is NOT NULL with a constant default (catalogue only since PostgreSQL 11); `view_session` and `file_layer` foreign keys are NOT VALID; `staff_role` is a handful of rows. 041: functions only. Each sets `lock_timeout = 3s`, so it fails rather than queue the API behind a long transaction.

**Not done here, and who does it.** G: the five readers, the `doc_chunk` policy and the listing onto `my_rendition`, `view_session.rendition_id` and `branch_state_id` set at open, and `search.py` / `textindex.py` joins on `doc_chunk` (they join by file and version and would see a branch's rows too once F writes them). F: building drafts' renditions (nothing queues a build for a draft yet; `branch_draft` only records it), `rebase_branch`, going live on its own for follow main with every mark resolved and no edit. Q: profiles as a fourth, lowest audience level and `lifts_at_stage`. I and J: the API and view as. Tables `redaction_set`, `redaction_mark`, `mark_resolution`, `disclosure_profile`, `unredact_request` belong to H, K, Q and R.
## Editor speed (16 Nov 2026, branch `editorspeed`, package B)

Package B of `ARCH-content-editing-and-branches.md` (sections 7, 11). No migration.

**The editor is opened before it is asked for.** The pointer on Edit (`links.warmEdit`) now opens the whole Office editor out of sight (`OfficeEditor.preopen`), not only its token. The frame is posted with `vdr_open=1` and no token; `office_proxy` makes the token in the same request (`grant_office`, the same checks and transaction as `POST /edit/office`) and hands Collabora the page with it, so the separate token round trip is gone. A form post carries no custom header, so the opening must come from our own page: `Sec-Fetch-Site: same-origin`, or without that header an `Origin` naming our host. The origin Collabora posts its messages to is the page's own `location.origin` sent in the form (only taken when its host is ours), because Chromium sends `Origin: null` under our `no-referrer` policy and a proxy that ends TLS can make the scheme look like http. Every refusal is a small page with a `vdr-error` meta tag that the tab shows, never an endless spinner.
- The frame lives in a fixed layer of its own and is laid over the tab's editor area; it is never moved in the page, because a moved iframe loads again from nothing.
- At most two frames wait unclaimed per browser tab; one opened by the pointer and not taken is closed after 60 s. Each costs Collabora one document process (110 to 138 MB) while it waits.
- **A tab closed with nothing changed keeps its editor, hidden, for two minutes.** Measured: closing and opening the same file within about 3 s met Collabora still unloading the document ("DocBroker is unloading"); it refused the connection and the page connected again, 1.1 s more (a third of the earlier warm runs). Any change, save or discard in the tab closes the editor as before, and a kept editor showing an older version than the file now has is not reused.
- Unchanged from before: opening is still logged (`file.edit_opened`), as the hover token already was since the warm work; a frame only opened by the pointer is logged too.

**Server.** One `httpx.AsyncClient` per event loop and one `httpx.Client` for conversions and discovery, kept open (was a new client per request). `Server-Timing` on the editor page (`auth, grant, office, page`), `POST /edit/office`, and every WOPI call (`auth, db, size|read|save|lock`); none on the editor's 40 static files. The editor page is gzipped (11.7 KB to 3.9 KB) and always `no-store`: it carries its token, so it is never cached (the plan's "cache the rewritten cool.html" is not safe for that reason). `GET /api/files/{id}/edit` names the frame address (`frame`), so the browser can open any file's editor without asking first.

**Measured** (test instance on the test database, test files only: a 7-page memo made for this; headless Chromium on the server; latency through a relay that holds each chunk half the round trip and each new connection one round trip; pointer on Edit 400 ms, then a click; 8 s between openings; ms from the click; median, range; main = acc40bd):

| | main | editorspeed | target |
|---|---|---|---|
| 250 ms, first time in a browser: typing possible | 2217 (2036-2313) | 2019 (1723-2180) | 1500 |
| 250 ms, again: typing possible | 1685 (1595-1946) | 1335 (1287-1784) | 800 |
| 30 ms, first time: typing possible | 1223 (1152-1230) | 702 (694-894) | |
| 30 ms, again: typing possible | 812 (760-1085) | 292 (218-466) | 400 |
| 250 ms, again, click without the pointer resting | 2161 (2036-2300) | 1756 (1724-2270) | |
| 250 ms, closed unchanged and opened again | 1643 (1632-1715) | 56 (54-74) | |
| 30 ms, closed unchanged and opened again | | 66 (57-83) | |
| Bar on screen, 250 ms, again | 127 (111-154) | 54 (36-90) | 150 |
| Bar on screen, 30 ms, first time | 63 (51-71) | 648 (544-650) | 150 |

Not met: 0.8 s warm and 1.5 s cold at 250 ms; 400 ms of pointer rest is not enough time at that latency for the page, its files, the websocket and the document. Worse: at 30 ms the first opening's bar waits up to 650 ms, because the hidden editor runs Collabora's script (one long task on this server's CPU) in the page's own thread when the click arrives. A frame on another site (a separate process) would remove that; not done.

**Fonts for package W.** `officeFonts(fileId)` in `OfficeEditor.tsx`: `current()` reads `app.map.stateChangeHandler.getItemValue('.uno:CharFontName')`, `list()` is `app.map.getToolbarCommandValues('.uno:CharFontName')`, `set(family)` posts `Send_UNO_Command` `.uno:CharFontName` with `{"CharFontName.FamilyName": {"type": "string", "value": family}}`. Confirmed in a running editor on a test instance: set and read back in Writer, Calc and Impress (215 families listed). No UI.

**For Ram, not applied (no agent edits /etc).** In `/etc/coolwsd/coolwsd.xml`, `<num_prespawn_children ...>1</num_prespawn_children>` to `4` (Collabora's default), and in the `coolwsd` unit `MemoryMax=2G` to `3G` (`MemoryHigh` 1600M to 2400M), then restart `coolwsd`. Effect: an editor opened while another just took the waiting process does not wait for a new one to start; with opening on the pointer, two openings close together are now more likely. Cost: three more idle processes, 110 to 138 MB each (about 400 MB), which is why the memory cap goes up. The throwaway-coolwsd comparison (`/tmp/vdr-es-bin/es_cool_ab.sh`, port 9981, own jails, /etc only read) was not run: the server disk stayed at 10.2 GB free and the rule is never below 10 GB.

**Tests.** `tests/test_office_proxy.py` (15): the shared clients, Server-Timing names, the page with its own token in one request, never cached, gzip, our origin required, the origin Collabora posts to, only a staff file of this service, outside people and strangers get nothing, signing out ends the token, discovery once an hour. `scripts/measure_editor.py` is the repeatable waterfall (every request with its Server-Timing, the websocket, and the reason when the editor did not open).

**Deploy.** No migration. Build the frontend, restart `dataroom-api`.

## UI kit: one page bar, one menu (17 Nov 2026, branch `ui-base`, UI clean-up step 1)

**What.** The shared pieces of the approved UI clean-up (spec 2.1 to 2.6): `ActionBar`, `SelectionBar`,
`MenuBtn`, `useMenu`, `useRowMenu`, `PhoneMenu` (iOS action sheet, Android bottom sheet), `ViewTabs`,
`PageSearch`, `FilterMenu`, `StayToast`, `ShortcutsSheet`, `useMenuKeys`, `usePageKeys`, `useEscape`. All in a
separate `UI KIT` block at the end of `ui.tsx` and `styles.css`; nothing live uses them yet, so live does not
change until a screen package switches over. Usage: `docs/UI_KIT.md`.

**Decisions.**
- Menu groups are a field on each action (`group`), and the kit sorts and divides them, so no screen can put
  Delete above Rename. Permissions hide (`hidden`), state disables with a reason (`off: "Not empty"`).
- A menu with one item renders as an outline button, as the spec asks, inside `ActionBar` itself.
- Disabled menu items are reachable by keyboard (aria-disabled, not disabled) so a screen reader hears the
  reason; they do not run.
- Shortcuts bind only while the bar is on screen and no dialog is open, because document tabs keep hidden
  panes mounted. Letters match by physical key (`e.code`), as package H's Tools handler does.
- Esc is one layer per press through a priority stack: menu, dialog, panel, selection, View as.
- Label folding is measured on the bar with a ResizeObserver, not the window (the sidebar changes the width).
- Android is detected by user agent; it gets ⋮ and a bottom sheet. The older `ActionSheet`/`MenuButton` keep
  drawing iOS sheets, so live phone screens do not change.
- New button modifiers are prefixed (`ab-sec`, `ab-fold`) because `.sec` and `.fold` already exist.
- The selection bar follows the prototype (no fill), not the Figma component (`--sel` fill).

**Measured.** Production bundle: JS +3.8 KB gzip (87.2 to 90.9 KB), CSS +1.9 KB gzip (36.5 to 38.4 KB). The
demo page is not in the production build. `scripts/check_uikit.py`: 77 checks, all pass, in about 33 s.

**Deploy.** No migration, no backend change. Nothing to deploy until a screen uses the kit.
## Office deltas (16 Nov 2026, branch `officedelta`, migration 047)

Package X of `ARCH-content-editing-and-branches.md` (sections 3.1, 3.2, 11 row X, 15, 17, 18) with Phase 0 M3's findings. New files only: `dataroom/ozdelta.py` (make, apply, prove, decide; and `stash` / `layer_file` for the two call sites), `dataroom/ozdelta_jobs.py` (job kind `make_delta`), `db/migrations/047_office_delta.sql`, `tests/test_ozdelta.py`, `scripts/measure_ozdelta.py`. `editing.py` is not touched.

**What an Office edit becomes.** A `file_layer` of kind `office_delta` on a version's original. Its content is the whole file the editor saved. How that content is stored is a separate row, `office_delta`, because a layer never changes (038) and the storing does, once:
- `pending`: the saved file stored whole and sealed at `files/{file}/layers/{layer}.{kind}`, and a `make_delta` job queued at priority 200 (behind everything a person waits for). Opening the edit reads it whole.
- `whole`, for good: under 1 MB, not a zip, a delta over 70% of the file, or a rebuild that failed the proof. The reason is in `report`.
- `delta`, for good: the parts the original does not have, sealed at `files/{file}/layers/{layer}.ozd`, proved, read back from the store byte for byte, and only then the whole file deleted.
A trigger makes the decision final and the rest of the row unchangeable, for the schema owner too: a reader rebuilding from a row must never see it move. The base of every delta is the layer's own version's original (immutable since 038), never an earlier edit: rebuilding is always one step and any edit can be restored alone (section 3.1 rule 4).

**The delta.** A zip: `ozdelta.json` first (format 1; the saved file's parts in order, each "from the base, part k" or "from the delta, part k", with the saved part's name, flags, times, CRC and size; the base's part list with CRCs; the zip comment), then the carried parts' compressed bytes as they were in the saved file. A part matches the base by name and content first, then by content alone, which is how pictures LibreOffice renamed are caught (104 of 104 on the 100 MB deck below). Removed parts are simply not listed. A part the saved file stores uncompressed (ODF `mimetype`) is only taken from a base part that is stored too, so it is written stored again.

**Rebuild: compressed bytes copied, never inflated or deflated** (M3's finding). Our own zip reader (central directory) and writer, not `zipfile`'s internals: nothing is copied to be read, and the output is one join. Apply checks the base's part list and CRCs against the delta's record (from the directory, no hashing), so a delta can never be applied to another file.

**The proof** (`ozdelta.prove`), before anything is deleted: the rebuilt file read by our reader and independently by Python's `zipfile`; the same part names in the same order; SHA-256 of every inflated part equal to the saved file's, with each part's size and CRC checked while inflating; every part stored uncompressed in the saved file stored uncompressed in the rebuilt one. Zip bytes are not compared: they never match (M3), and readers read parts.

**Kept whole, not guessed at:** not a zip (`.doc`, `.xls`, `.ppt` are compound files; RTF, CSV, text); an encrypted part; zip64 (never needed: uploads are capped at 200 MB); a split zip, data after the end record, a directory that does not add up; duplicate, NUL-carrying or non-UTF-8 names; a compression method other than stored or deflate; more than 20,000 parts or 2 GiB once inflated; a wrong size or CRC; a part that inflates past its stated size (inflation is streamed in bounded pieces and stops there). The plan's "binary or text diff" for old binary formats is not built: whole file, as the brief says.

**Which base, decided with numbers** (`scripts/measure_ozdelta.py` on the server, 16 Nov; generated files only, no room documents; the original made to look written by another program, every XML part's bytes different and pictures under other names; each edit one small XML change then opened and saved by LibreOffice 24.2 headless, the engine Collabora runs, three edits in a row). Delta size against each base we could use:

| File (whole size) | Against the original | Against a LibreOffice-saved copy of the original | Against the first edit, kept whole |
|---|---|---|---|
| Word, text, 5.8 KB | 5.9 KB (101%) | 1.8 KB | 1.8 KB |
| Word, text, 36.6 KB | 36.7 KB (100%) | 32.5 KB (89%) | 32.5 KB (89%) |
| Excel, text, 3.6 MB | 3.65 MB (100%) | 3.64 MB (99.9%) | 3.64 MB (99.9%) |
| Word with 5 photos, 4.9 MB | 6.6 KB (0.14%), 5 renamed | 2.4 KB | 2.4 KB |
| Deck with 5 photos, 4.9 MB | 17.3 KB (0.36%), 5 renamed | 6.8 to 10.7 KB | 10.7 KB |
| Deck with 104 photos, 99.9 MB | 150.6 to 152.8 KB (0.15%), 104 renamed | 14.1 to 115.8 KB | 115.8 KB |

A LibreOffice-saved base saves 4 to 37 KB per edit. Where the file is text, the part that holds the text is rewritten by the edit itself, so even the best base leaves 89 to 100%: a 3.6 MB spreadsheet's delta is 3.64 MB against any base. A normalised copy would cost a LibreOffice save per version (1.5 to 8.6 s measured here, in `dataroom-convert`) and a second stored copy of every edited original (99.9 MB for the deck, to save 37 KB an edit); a chain onto an earlier whole edit exists only for files that are small or text-heavy, where it saves under 4 KB, and it ties one edit's bytes to another's. **Decision: the base is always the version's original; an edit is kept whole when it is under 1 MB or its delta is over 70% of it.** Under 1 MB the most an edit can save is under 1 MB, the text-only files that live there have deltas of 89 to 101% anyway, and a whole file opens with no rebuild. What is still not saved: a large text-only file (a 3.6 MB model) costs its whole size per edit, as today. Only a binary diff inside the changed part would help (M3 measured zstd patches of 0.6 to 0.9 KB against a normalised base); that needs the normalised base above and is left out.

**Speed, measured on the server** (2 cores, `nice`; the LibreOffice-saved files above, median of 5): rebuild 0.2 ms (5.8 KB), 0.6 ms and 0.8 ms (4.9 MB Word and deck), 71 to 88 ms (99.9 MB deck); a rezip of the same files 2.3 ms, 132 to 155 ms and 2.93 to 3.03 s. Section 15.4's targets are 50 ms at 5 MB and 1 s at 100 MB: met with room to spare (M3's raw copy through `zipfile` internals took 19 to 36 ms and 0.65 s). The job's whole decision (read both, make, rebuild, prove): 51 to 78 ms at 4.9 MB, 1.34 to 1.68 s at 99.9 MB, off the save path. Synthetic decks in the test suite (every XML part rewritten, every picture renamed): rebuild 0.8 ms median at 4.8 MB and 78 ms median (81 ms max) at 95.5 MB. Memory, measured with the peak reset just before the decision: a 186 MB file and its original held decrypted is 414 MB resident and the decision peaks at 604 MB; decrypting one file before it costs its size again, briefly. Hence the 900 MB cap at the 200 MB upload limit.

**The job.** `make_delta` in its own pool `deltas` (no permanent worker, at most one, cgroup cap `MEM_MB` = 900, lease 10 minutes), registered from `ozdelta_jobs.py` through `worker.register_kind`. It decrypts in the worker directly, not through `warm.py` (the worker does not write the API's shared memory). Running twice is harmless: a decided row is left alone, except that a run which stopped between keeping the delta and deleting the whole file finishes the delete. A version removed meanwhile takes its layers and rows with it; the job then does nothing. Under the memory budget a 0-worker pool starts only when a whole 900 MB cap fits (see "Not changed: index jobs waiting behind marks" above); until then edits simply stay whole, which costs space, not correctness. If that proves too slow, put `make_delta` in the `marks` pool (1 permanent worker, 1000 MB cap) at its priority of 200.

**Who may do what (047).** `office_delta_queue(layer, kind, key, bytes)` is the only way a row is made: someone who can work in the room and whose role has `files.edit`, for a layer of kind `office_delta`, with the saved file stored under that layer's own key (so a row cannot point at another layer's bytes). Staff who work in the room read the rows; outside people read none (they are served renditions, never edits). The worker reads them and may decide a pending row, nothing else. Nobody inserts or deletes rows directly.

**The two call sites in `editing.py`, for B's owner (or N's, who moves edits onto layers).**

1. Save, where an edit becomes a layer (today's `commit` makes a new version; N's branch save makes a layer instead):
   ```python
   from . import ozdelta
   with db.tx(uid) as c:
       staff_only(c); need(c, "files.edit", f["room_id"])
       layer = ...   # N inserts the file_layer: kind 'office_delta', base_version, branch_id, ord,
                     # payload {"kind": kind, "bytes": len(data)}, content_hash = hashlib.sha256(data).digest()
       ozdelta.stash(c, store, master, layer, kind, data)   # stores it whole, queues make_delta, keeps it warm
   ```
   Nothing new is waited for: one encrypt and one store write, as `commit` does today for the original. The content hash is the saved file's SHA-256, as `set_original` already takes: the same edit stored whole or as a delta has the same hash, since the layer is the edit, not its storage.
2. Open (`get_file`, `check_file_info`, and the hover warm-up `edit_warm`), when the editor opens a line whose content is an `office_delta` layer, inside the same `db.tx` as `current()`:
   ```python
   data = ozdelta.layer_file(c, store, master, layer_id)
   ```
   It reads the original of the layer's own base version itself (through `warm.plain`), so it cannot be handed the wrong one, and keeps the result warm per layer (`warm.cache`, key `("ozdelta", layer)`: a layer never changes and its id is never reused). WOPI `Size` must be `len(data)`, not `office_delta.whole_bytes`: a rebuilt file has the saved file's parts, not its bytes. An open that lands while the job deletes the whole file reads the row again and rebuilds (tested).

**What this does not do, and why.** Today's "Save as new version" on main stays as it is: each edit is a new version with its own whole original, and 038 forbids replacing an original, so those cannot become deltas. Only edits stored as layers (N, and main if main's edits move onto layers) are made smaller. An `office_delta` layer is the whole edited document, not a patch on the layer before it: when a stack has more than one enabled, the last one is the document (for F's builder).

**Tests** (`tests/test_ozdelta.py`): 19. Pure: identical parts after a rebuild (another deflate level, compressed bytes copied as they were); pictures renamed and reordered taken from the original; removed and added parts; zip order, compression and comment differences, an ODF `mimetype` kept first and stored; `.doc`/`.xls`/`.ppt`, RTF and CSV kept whole, and a `.docx` whose original is a `.doc`; under 1 MB and text-only deltas kept whole; the whole file kept when a rebuild loses one bit of one picture; `prove` refuses order, missing parts, other bytes and a stored part come back compressed; a delta refuses another base; duplicate names, an encrypted flag, a cut end record, trailing data, a 4 GB claim and a wrong CRC kept whole unread. Speed at 5 MB and 100 MB and memory at 186 MB (above). Against the test database: stash then job then open, the whole file deleted only after the proof, a warm second open; small and `.doc` edits stay whole; the job keeps the whole file when the proof fails; an open racing the job's delete rebuilds from the delta; a read-only role, someone outside the room, another layer's key and a non-Office layer are refused, the API cannot update rows, outside people read none, and a decided row cannot be changed even by the schema owner; `make_delta` registered with its own pool. With `tests/test_rendition_main.py`: 39 passed. Full suite on the test database (inside the shared lock, 16 Nov): 716 passed, none failed, errored or skipped (counted from pytest's progress lines; the run printed no summary line).

**One change outside the package.** `tests/test_rendition_main.py::test_a_module_named_jobs_adds_a_kind_and_its_pool_without_worker_py` asserted that, with its probe kinds removed, `jobs.all_pools() == jobs.POOLS`. That is false as soon as any real `*_jobs` module exists (this is the first), so it now compares with the pools as they were before the probe and checks that the built-in ones are still exactly `POOLS`. Same intent; F and Y would have hit it too.

**Safe on the live database.** 047 adds one empty table with its policies, grants, a trigger on it and one function; nothing existing is touched. `lock_timeout = 3s` as the others. Not applied to the live database here.

**Incident on deploy (16 Nov, 17:00 CET), and the fix.** The live `dataroom-worker` crash-looped on start (15 times in 35 s) with `ValueError: job kind make_delta: no pool deltas and no new_pool given`; the lead reverted the merge. Cause: the unit runs `python -m dataroom.jobs`, so `jobs.py` runs as `__main__`, a second copy of the module. `ozdelta_jobs.py` registers with `dataroom.jobs.Pool`, and `all_pools()` in the `__main__` copy checked `isinstance(new_pool, Pool)` against its own, different `Pool` class, so the new pool was not recognised. Every test imported `dataroom.jobs` normally and passed; only a real start shows it (reproduced on the server: `python -m dataroom.jobs deltas` fails, `jobs.all_pools()` from an import lists `deltas`). Fixed for every `*_jobs` module, including F's and Y's: `jobs.py`'s `__main__` block now runs `dataroom.jobs.main()` (one module, one `Pool`, one `POOLS`); `all_pools()` takes a new pool by its fields, not its class; `worker.register_kind` refuses at import anything that is not shaped like a `Pool`. `VDR_CGROUPS=0` turns per-worker cgroups off, for tests that start the real supervisor outside the unit; the unit does not set it. `tests/test_supervisor_kinds.py` starts `python -m dataroom.jobs` as the unit does, against the test database, with every `*_jobs` module present plus a probe module that brings its own pool (as F and Y will), queues one job of each new kind and checks the supervisor stays up, lists both new pools and runs each job in a spawned worker. Migration 047 is already applied on live (left there after the revert); it is harmless with no code using it. After the fix: `test_supervisor_kinds.py`, `test_rendition_main.py` and `test_ozdelta.py` 38 passed; full suite on the test database inside the shared lock 717 passed, none failed, errored or skipped (counted from pytest's progress lines).

## Rendition builder and cache (16 Nov 2026, branch `renditions`, migration 044)

Package F of `ARCH-content-editing-and-branches.md` (sections 3, 4, 5, 8.3, 11 row F, 15 to 18). New: `backend/dataroom/renditions.py` (builds a rendition from an immutable original and an ordered layer list, the page map and the content key; the reader), `backend/dataroom/rcache.py` (cap, eviction, freeze), `backend/dataroom/renditions_jobs.py` (job kinds through `worker.register_kind`), migration 044. Nobody is served a branch yet: the five readers still serve main until Package G moves them onto `my_rendition` and the functions below.

**Content key.** `sha256("vdr-rendition/1" 0x00 engine 0x00 original-id || layer-hash ...)`. The original is named by `sha256(file/version/storage_key)`: originals are never rewritten (038), so those three name its bytes for good. A layer hash is `sha256("vdr-layer/1" 0x00 kind 0x00 canonical-json(payload))` (sorted keys, no spaces, UTF-8 kept); it is what `file_layer.content_hash` must hold, and a build refuses a layer whose stored hash does not match its payload. `ENGINE` names this module's format, `redact_pdf`, `anchors`, pikepdf, qpdf and pdfium versions, so a change in any of them is a new key, never a silent change of bytes. `rendition_key` in SQL and `renditions.content_key` in Python make the same bytes (tested). Two recipes with the same content (two branches with the same marks) get one rendition row (`rendition_ensure`, unique `(file_id, content_key)`).

**Redaction layer payload, version 1** (what H's editor writes and F builds): `{"v": 1, "marks": [{"id", "anchor": <anchors.py anchor>, "boxes": [[page, x, y, w, h], ...], "reason"}]}`. Boxes are optional and are the boxes as drawn on the layer's own base version. On that base they are used as drawn; on any other base the anchor is resolved with C's `anchors.py` (text and rule anchors through `redact.text_layout`, area anchors through a grey render at `copies.WIDTH`). A rule anchor is always resolved, and its terms also go to `redact_pdf.apply` as strings so the verify gate checks them on every page. Lost or ambiguous marks are never guessed: the branch is held (`needs_update`) with candidates in `carry_report`. Cell anchors (sheets) report lost with reason `cells_not_in_pdf_renditions`: a sheet branch is not built here.

**Per-page build.** Only marked pages are built. They are cut into a sub-PDF, D's `redact_pdf.apply` runs on it (its whole ladder, native first, per-page raster fallback, and its verify gate), and the redacted pages are put back into the original. Then the whole file is checked again: every target string that was on a marked page is not shown as text anywhere (minus strings the untouched pages already show as their own text, which are not secret on those pages), `verify._scan_objects` on the assembled file, no dropped root keys, no embedded files, one `startxref`, and page prints prove that built pages equal the redacted sub-PDF's and untouched pages equal the scrubbed original's. Scrubbing with and without the targets must give the same bytes; when anything differs, or the document has `/AcroForm` or `/OCProperties` (forms and layers reach across pages), the whole file is redacted instead (mode `whole`). The cache stores only the verified sub-PDF in mode `pages`, or a patch against the original in mode `patch`, or the whole output; `page_map` records `{"v", "mode", "pages", "built", "sha256", "bytes", "patch_bytes", "fallback"}`, and the reader re-assembles and checks the sha256 on every assembly. Fallback pages are stored as D decided (PNG-predicted Flate, its smallest exact form): measured about 325 KB per 300 dpi fallback page; lossless WebP was not used because a PDF cannot hold WebP and the stored form must be the served bytes.

**Determinism.** pikepdf saves with `deterministic_id`, fixed object streams and compression, and `redact_pdf` is already deterministic for the same input. A rebuild must give the recorded sha256 or it is not stored and the rendition is marked failed with reason `rebuild` (tested by forcing a different output). Pixel hashes per page (`page_hashes`, sha256 of the grey render at `copies.WIDTH`) are recorded on the first build and compared on every rebuild in the tests.

**Cache (rcache.py).** Cap `VDR_RENDITION_CACHE_MB`, 10240 by default (section 3's 10 GB). Over the cap, the least recently read entries go first (`used_at`, set by `rendition_parts` at most once a minute, else `blob_at`). Never evicted: frozen; main's (main-line layers only, on the file's current version); a visit that started within 2 hours (`VDR_RENDITION_VISIT`) served it; a copy of it queued or building, or a queued or running job that will read it; a person's copy of it made within 7 days (`VDR_RENDITION_UNOPENED`) and not yet opened. The predicate is one security-definer SQL function, `rendition_protected`, because the worker cannot read `view_session`. Each build stores at a new key (`renditions/<file>/<key>/<uuid>.bin`), so evicting an old entry never deletes a newer build; the delete happens after the row is cleared and committed, and a reader that already had the key gets `FileNotFoundError`, polls again, which queues the rebuild, and waits. `freeze_served(engine)` is the retirement step of section 3: run under the old code, it freezes every rendition anyone was served and queues a rebuild under the same engine for those not cached.

**Jobs.** `build_rendition` (`{"rendition"}` or `{"state"}`) and `rebase_branch` in a new pool `renditions` (1 permanent worker, 2 at most, 400 MB cap, scales), so a reader waiting on a build never waits for a process to start and a rebase never takes a marks worker. `rendition_copy` (a marked copy of a rendition) joins `marks`. Priorities follow 034: 10 when someone waits (`rendition_parts`, `rendition_carry_copy`), 20 for a draft someone made, 100 for spares and follow-main rebases, 200 for freeze rebuilds.

**Branches.** A draft made by a person queues `build_rendition {"state"}` (044's trigger). The build resolves the layers on the state's base, fills `carry_report` (`placed`, `moved`, `lost`, `ambiguous`, per mark method and candidates), holds the state (`needs_update`) when anything is lost or ambiguous, else sets `rendition_id`, builds, and, when the branch has an audience, moves a ready main spare onto the rendition (`rendition_spare`). Follow main: a new version of the file queues `rebase_branch` for every following root branch, and a parent going live queues it for following children. `branch_rebase_draft` (worker) makes the draft on the new base exactly as `branch_draft` would; a branch with approved edits made on another base is held with `edits_to_redo`. When every mark is placed and there are no edits, `branch_publish_follow` publishes it on its own (published_by null, logged `branch.published_following`); otherwise readers stay on the old live state.

**Two fixes to 041 found while building.** `branch_publish` compared the rendition's layer ids with the state's, so the second branch to share one rendition by content could never publish: it now compares layer contents (`layer_contents`, hashes in order, and the count). `branch_publish` and `branch_held` need `me()` and `can_room`, which the worker has neither of: the shared checks are in `branch_publish_core(state, branch, auto)`, called by `branch_publish` (a person) and `branch_publish_follow` (the worker, no edits allowed), with `branch_held_all(f)` for the worker.

**Interface for Package G (stub, agreed shapes).** F owns the rendition format; G calls these and nothing else of F's. A rendition's stored blob is NOT a PDF: in mode `pages` it is the verified sub-PDF of the built pages only, in mode `patch` a patch against the original, and only in mode `whole` the full output. It must never be served or decrypted directly, and `rendition_blob` must not be called for a non-main rendition (it returns that blob). Every reader goes through `renditions.py`, which assembles with the original and checks the sha256 in `page_map`.

Whole document bytes (downloads, search and text indexing, find, compare, trace, sharper strips):
- `renditions.read(db, uid, file_id, rendition_id, version=None, *, store, master, wait=renditions.WAIT) -> bytes`. `db` is api.py's `Database` (anything with `.tx(account_id)` giving one transaction as that person). Main (`renditions.MAIN`, the nil uuid) goes through `rendition_blob` and returns the original exactly as today, so G may call it for every visit without a branch check. Otherwise through `rendition_parts`, which applies `rendition_blob`'s permission rule, queues the build at priority 10 when the cache has no entry, and refreshes `used_at`. Waits up to `VDR_RENDITION_WAIT` (2.5 s, as `api.PREP_WAIT`). Raises `renditions.Pending` (still building: answer 202 and let the page poll, as today) or `renditions.Unavailable` (not allowed, failed, or no such page: 404). The assembled PDF is kept in `warm.cache` under `("rendition", content_key.hex())`; G's own derived caches (text, strips, thumbnails) key on the content key (`renditions.cache_key`), never on the branch, since branches share renditions.

One page (sharper strip or a page render outside the marked copy):
- `renditions.read_page(db, uid, file_id, rendition_id, page, version=None, *, store, master, wait) -> bytes`: a one-page PDF, 1-based, same rules and exceptions. A page at normal size is never served from here: it comes from the person's marked copy, which is what keeps a cache miss off the page path (section 15.2).

Which pages differ (indexing and thumbnails reuse main's rows for the rest, section 15.1):
- `renditions.changed_pages(db, uid, file_id, rendition_id, version=None, *, store, master, wait) -> list[int]`: the built pages of the page map; every other page is the original's page byte for byte. `[]` for main.

The person's marked copy (the viewer's pages at normal size):
- SQL `rendition_copy_for(r uuid, who uuid, prio int default 10) -> uuid`, security definer, internal (granted to `vdr_worker`, not `vdr_app`; G calls it from inside `open_document`, which has already checked access). Returns the person's copy of rendition `r`, in this order: their existing one; `r`'s ready spare given to them (the next spare is queued); their ready main copy at the same version carried to `r` (same code, `carried_from` set, 039); else a new copy with a new code. It queues job kind `rendition_copy` (marks pool), never `mark_copy`: `mark_copy` marks the original, which for a branch would hand the person the unredacted text. The copy row is an ordinary `marked_copy` with `rendition_id = r`, so G waits on its status and pages exactly as for main's copies, and serves its pages through the existing copy readers once they filter on `rendition_id`.
- `rendition_spare(r, prio)` (worker; F calls it when a branch with an audience gets its rendition, and `rendition_copy_for` calls it) and `rendition_carry_copy(src, r, prio)` (worker; for J's view as, a person's copy carried to the rendition they will now see).
- Filters G must add: `open_document`, `add_version` and `own_copy_to_carry` match marked copies by file, version and person only. Once rendition copies exist they could hand a person a copy of another rendition. Each must add `rendition_id is not distinct from <the visit's rendition>` (null for main). `ensure_spare` is fixed in 044 (main's spares only).

Recorded at open (G): `view_session.rendition_id` and `branch_state_id`. They are what keeps a rendition protected from eviction while a visit lasts (`rendition_protected`).

Other SQL G may use: `rendition_ensure(f, v, layers uuid[], engine, prio)` (staff only; for J's view as and H's preview: find or make a rendition and queue its build; `engine` is `renditions.ENGINE`). `rendition_parts` only through `renditions.read`.

Not yet written by F: `file_text`, `doc_chunk` and `sheet_layout` rows for renditions. When G indexes a branch it reads `renditions.read` and indexes only `changed_pages`, reusing main's rows for the rest.

**Measured** (test database on the server, synthetic documents only, 2 cores at nice 19 with other suites running; live holds only demo documents).
- 6-page Helvetica file, 1 marked page: build 113 to 120 ms (mode `pages`); stored 1,168 B against 3,715 B for the whole redacted file; page hashes for 6 pages 46 ms.
- 40-page synthetic CIM (`redaction_corpus.long_doc`), 5 boxes on 3 pages plus a curve page: per-page build 2.75 to 2.89 s (whole-file redaction was 6.0 to 6.8 s: `redact_pdf.verify` reads every page on each attempt, about 3 s an attempt, and `_targets` 1.08 s); 2 pages went to fallback at 0.62 to 0.65 s each (mostly PNG encoding), 2 native at 1.5 to 8.4 ms; stored 660 KB against 713 KB whole; assembly from cache cold 5.7 ms (median), warm cache hit 0.4 microseconds; page hashes for 40 pages 353 ms; `copies.same_pages` 7.3 ms (36 pages the same); peak RSS 275 MB (pool cap 400 MB).
- Against section 15.4: "rebuild of an evicted rendition, pixel hashes identical": passes (tested). "Cache miss, page at normal size, no added wait": by design (pages come from the marked copy; nothing in F is on that path). "Cache miss, sharp strip, 2 s or under": passes for the 6-page file (about 0.12 s), fails for the 40-page file with fallback pages (2.8 s). Per section 15.4's order, the first remedy is freezing that file's renditions (`rcache.freeze`), which is in place; fallback pages are the cost. "First open with nothing pre-built, 4 s or under": the build alone uses 2.8 s of it on the 40-page file before the carry starts, so it relies on pre-building on share (done: the draft's build and the spare move are queued when it is made). "Rebase of 10 following branches while a reader opens another file": not measured here; rebases run at priority 100 in their own pool, so they cannot take a marks worker from an open.

**Safe on the live database.** Two nullable columns without defaults on `rendition` (catalogue only; the table is empty on live), a partial index on an empty table, functions, and three triggers whose rows nothing on live makes (`branch_state` inserts; `file.version` updates fire only for branches that follow main, and live has none). `ensure_spare` keeps its signature and gives the same answer for every existing row, since every `rendition_id` is null. `branch_publish` keeps its signature and its checks. `lock_timeout` 3 s.

**Supervisor crash at start, fixed in `jobs.py`'s entry point.** `python -m dataroom.jobs` (the service's ExecStart) loads `jobs.py` as `__main__`; a `*_jobs` module imports `Pool` from `dataroom.jobs`, a second copy of the module, so `all_pools`' `isinstance(k.new_pool, Pool)` is false and every new pool is refused ("no pool renditions and no new_pool given"), the same crash Package X hit on live. Reproduced in a throwaway copy with this branch's `renditions_jobs.py`. The fix runs `dataroom.jobs.main` from the `__main__` block, so there is one `Pool` class and spawned workers pickle `dataroom.jobs._worker_main`. X is fixing the registry too; either fix is enough, and they do not conflict. Test: `test_the_real_supervisor_starts_with_the_rendition_pool_and_runs_its_jobs` starts the real supervisor against the test database, checks it stays up, lists `renditions 1..2 x 400 MB`, and that a spawned worker takes a queued `build_rendition` job.

**Seam hazard found.** `worker.run_once` marks a job `done` without running anything when its kind is in the `kinds` it was asked for but no module registered it (it falls through the built-in branches). Pools only list registered kinds, so a deployed worker cannot hit this, but a test or script that passes `kinds=("build_rendition",)` without importing `renditions_jobs` (or calling `worker.load_kinds()`) silently swallows the job; the tests import it. Worth a guard in `worker.py` by whoever owns it next.

**Not done here.** Office and PDF-edit layers (`pdf_ops`, office deltas) are not built: a recipe with one fails with a clear reason. Scanned pages: a text anchor resolves only against the page's own text layer (OCR rows are not read). Search and thumbnails per rendition (G). Profiles (Q). The timing of "view as" and the rebase-under-load test (M5).

## One-time document analysis (16 Nov 2026, branch `analysis`, migration 046)

Package Y of `ARCH-content-editing-and-branches.md` (sections 16, 11 row Y, 17, 18). Ram: "we only do it once per file". An original never changes, so each version's PDF is analysed once by a worker and the result is kept and reused. No reader is switched over here (package G's owner and later packages do that); this package builds the store, the job and the read functions, and checks that each read function gives exactly what today's reader works out.

**Where it lives.** `dataroom/analysis.py` (the record, the store, the readers), `dataroom/analysis_jobs.py` (job kind `analyse`, registered through `worker.register_kind`), migration 046.
- `analysis`: one per document, addressed by the sha256 of the version's PDF bytes and `ANALYSER` (`unique (doc_sha256, analyser)`). Two files or versions with the same bytes share one.
- `analysis_record`: one per page, addressed by the page's drawing fingerprint (`copies.page_prints`, the same fingerprint `carry_copy` uses to skip unchanged pages) and `ANALYSER`. The record itself is a JSON object, zlib level 6, encrypted with the master key like every file, in the store under `analysis/v<ANALYSER>/<2 hex>/<page hash>-<random>`. Two versions that share a page share its record: a redaction of page 2 of a 4-page file makes one new record.
- `analysis_page` (which record each page of an analysis is), `analysis_version` (which analysis each version uses; more than one while a new analyser is backfilled), `analysis_font` (the font matcher's inputs, once per font program), `analysis_pin` (see "When the analyser changes").
- A file pikepdf cannot parse (PDFium may still open it) gets page fingerprints from its own bytes and page number, so it is analysed but its pages are never shared.

**What a page record holds.** Every field is listed in `analysis.py`'s docstring. In short: `layout` (exactly `redact.text_layout`), `text` (exactly `textindex.read_pdf`'s page: body, words, boxes, aspect, `needs_ocr` reason, source), `redline` (the page's part of `redline._words`), `blocks` (paragraphs and single lines in reading order, from Phase 0 M4's block map with `pdfedit.py`'s rules; each line names the operator index of each run, `tidx`, which is what package S rewrites), `regions` (image and vector regions; counts of text objects, text inside form XObjects and rotated runs, which the block map leaves out), `fonts` (every font on the page: key, name, embedded, flags, weight, italic angle, sizes, character count; runs name fonts by index), `tables` (ruled grid, unruled candidate, flag, `structure` null), `fp` (content: the page fingerprint; pixels: sha256 of the page drawn at `copies.WIDTH`), `ocr` (null, `{"state": "waiting"}`, or `done` with the OCR text source's loose layout, its text and the engine), `missing` (parts not made yet).

Font matcher inputs (Phase 0 M4): for each of M4's 82 Latin, digit and punctuation characters the embedded program draws, its advance width per 1000 em and its outline at 64 px reduced to 16 by 16, through PDFium (the library side uses the same rasteriser). Stored per font program (`analysis_font`, key = sha256 of the embedded program's bytes) rather than per page: the inputs depend only on the program, and the same subset appears on every page of a file. Shapes are stored as levels 0 to 16, which is exactly the float grid M4's matcher compares (`analysis.shapes_of` gives the float32 array back). Fonts that are not embedded get no fingerprint (the viewer draws a stand-in, so only the name says anything; M4's name map handles them).

Tables: a ruled grid is horizontal and vertical rules (single segments, or each side of a rectangle or each line of a grid drawn as one path, curves excluded) that cross at three or more places across and down; an unruled candidate is three or more rows of three or more cells (a line cut at wide gaps) whose cells start or end at the same places. Either sets `flag`. The flag only says "a table model should look here"; it does not read the table (package U does that).

**Heavy models: not installed (Ram's call).** Docling's layout model and TableFormer need about 2.3 GB of disk (torch plus models) and 1.2 GB resident with a 27 s load (Phase 0 M2c); the server disk is at 90% (11 GB free on 16 Nov) and the job pools' memory budget has 432 MB to spare. So nothing here imports them. The record is shaped for them: a flagged page lists `table_structure` in `missing` and has `tables.structure` null; `analysis_record.table_flag` and `missing` are columns, so the pages to run are one query. When Ram decides to add them: a separate venv (not the product venv), one kind (say `analyse_tables`) in its own pool of one long-lived worker (`Pool((), 0, 1, ~1600, scale=True)`, which loads the model once and leaves after idling), backfill priority, run only on records with `table_flag and 'table_structure' = any(missing)`; it rewrites the record with `tables.structure` filled and removes the word from `missing`, under the same `ANALYSER` (new key, as the OCR fill-in below does). On the demo corpus 77 of 153 distinct pages are flagged, but 60 of them are one synthetic 60-page test PDF whose pages carry a drawn grid; on real documents the rate is unknown.

**OCR: the product's own, never run twice.** The analysis does not OCR. A page that `textindex.needs_ocr` sends to OCR gets `ocr: {"state": "waiting"}`. The `ocr` job (OCRmyPDF on Tesseract in the document service) already builds the version's text source (`file_text.ocr_*`); when it adds pages, 046's trigger on `file_text.ocr_pages` queues the analysis again, and that run only reads the waiting pages from the text source (`redact.text_layout(source, n, loose=True)` and `textindex.read_pdf(source, [n], check=False)`), rewrites those records under new keys and deletes the old blobs. Nothing else is redone. A scan of 40 pages therefore costs the analysis about 3 s, not 4 minutes; the minutes stay in OCR, as today.

**When it runs.** 046 queues an `analyse` job (priority 100) when a version's virus scan passes, the same moment 025 queues reading it for search: after the gate, after Ready, never as an upload stage. Every version is analysed, not only the current one (compare reads old versions). The handler checks the scan again and does nothing for a version not passed (the trigger queues it when it is). Plan section 16 asks for text and blocks at normal priority and tables, fonts and fingerprints at backfill priority; measured, the whole record is 60 ms a page (whole-document median), so splitting it into two jobs would cost more in bookkeeping than it saves. One job does it all at normal priority, in its own pool.

**One analysis per original; a second request does no work.**
- `analysis.request(c, file_id, version)` (SQL `analysis_request`) answers `ready` and queues nothing when the version has a ready analysis under `ANALYSER`; otherwise it queues one job (never a second while one is queued).
- The handler's first step is the same check, before decrypting anything: a version already analysed only looks for OCR that has arrived since.
- A version not linked yet is decrypted and hashed; if the same bytes were analysed under `ANALYSER` (another file, a restored version), the version is linked to that analysis and no page is read.
- Otherwise only pages whose fingerprint has no record yet are analysed; the rest are linked.
- Two jobs on the same bytes are serialised by an advisory lock on the hash; a record another run made meanwhile wins and ours is deleted.

**Pool and memory.** `analysis_jobs.py`: pool `analysis`, no permanent worker, at most one, `scale=True`, cap 384 MB, lease 10 minutes. Measured (demo corpus, one process, the largest file a 2.8 MB image-only CIM): 84 MB after importing what a worker imports, 184.5 MB peak. 384 MB leaves room for larger files and fits the 432 MB the budget has left with both marks workers running (see "Carrying a person's own copy", index pool note). A permanent worker was rejected: its cap counts against the budget all the time and would stop the second marks worker from starting. Larger PDFs (a 100 MB scan) are held in memory twice (decrypted bytes and PDFium's copy); if real CIMs push past the cap, the worker is killed by its cgroup and the job fails after three tries, so raise `MEM_MB` with a measurement then.

**Parsing in the worker, not the sandbox.** Plan section 16 says "parsing happens inside `dataroom-convert`". Today's readers (`textindex` in the index job, `redact` and `redline` in the API) parse the version's PDF in their own process, and that PDF has already been cleaned by the sandboxed check. The analysis does the same, in its own worker under its own memory cap. Moving it into the sandbox would add a round trip and a process start per document; it is a security call for Ram, not made here.

**Who reads it.** `analysis_of(f, v)` (security definer) returns records for the worker and for staff who work in the file's room; for anyone else, nothing. The API's role has no grant on the tables: a record holds a page's full text and records are shared between files, so the file check must happen in one place. Outside people get nothing from here on purpose: with branches, a reader on a redacted branch must never be handed main's text; they are served through their rendition (package G decides how a branch's pages are analysed, see below).

**Read functions, and how each reader switches (for package G's owner and later packages).** All take the caller's transaction for the lookup and the store and master key for the record; each returns None while there is no analysis, so every switch keeps today's code as the fallback.

```python
found = analysis.lookup(c, file_id, version)     # in the caller's transaction, as the caller; None if not analysed or not allowed
analysis.record(store, master, found, n)         # the whole page record (dict), decrypted once per process (LRU of 256 by storage key)
analysis.layout(store, master, found, n, loose)  # == redact.text_layout(pdf, n) (loose False) / (text source, n, loose=True)
analysis.page_text(store, master, found, n)      # == textindex.read_version(...).pages[n-1] (PageText, OCR merged the same way)
analysis.redline_doc(store, master, found)       # == redline._words(pdf) (redline.Doc; boxes within 1e-6 of a page)
analysis.request(c, file_id, version)            # 'ready' | 'queued' | 'not allowed'
```

- `redact.text_layout` in `api.redact_text` and `redact_warm`: look up inside the same `db.tx` as `text_source`, then `warm.layout(f["src"], n, loose, lambda: analysis.layout(store, master, found, n, loose) or redact.text_layout(text_bytes(f), n, loose=loose))`. That is how **warm.layout reads from the store**: the store is the `make` of warm's entry, so the first read of a page decrypts one small record (a few ms) instead of opening the PDF, and warm keeps sharing it between the two API processes as now. `redact_warm` can skip `text_layouts` entirely for pages the analysis has. `loose` is chosen exactly as today (`n in ocr_pages`); `layout(..., loose=True)` answers None until the page's OCR part is filled, and the fallback reads the text source as now.
- `redact.find` is not a pure lookup: it uses PDFium's text search and its per-line rectangles. It can be served from `layout` (join the characters, a space where `gap` is 1, match case-insensitively, take each matched run's character boxes per line), but the rectangles would differ from PDFium's by fractions of a point, so that switch needs its own test against today's boxes. Not done here.
- `textindex.read_version` in `worker.index_version`: `page_text` for every page gives the same `PageText` list (`ocr_missing` set for pages still waiting). The text source PDF is still made by the ocr job; the index job may keep writing `doc_chunk` rows as now, built from `page_text`.
- `redline.words(pdf)` in `get_result`: `redline_doc(store, master, lookup(c, f, old))` and the same for new.
- Suggestions (030) and package S/T/U (block map, table grid, font matching): `record(...)["blocks"]`, `["tables"]`, `["fonts"]`, and `analysis_font` by key.
- A branch's rendition (package F): pages a layer changes (an edit, not a redaction) can be analysed alone with `analysis.analyse_pdf(rendition_pdf, pages=[n], prints=page_prints(rendition_pdf))` and stored under their own page hash in the same tables; untouched pages already have records under main's fingerprints. Not built here (no rendition exists yet), and `analysis_of` would need a rendition argument checked against `my_rendition` before an outside person may read it.

**When the analyser changes.** `ANALYSER` is part of every address. Bumping it and running `python -m dataroom.analysis backfill` queues every version without a ready analysis under the new number, at backfill priority (200), newest versions first, then most opened in the last 30 days (counted by people's own marked copies made in that time; the worker's role cannot read `view_session`). Until a version's new analysis exists, `analysis_of` returns the newest ready one, the old one. `python -m dataroom.analysis prune` deletes an analysis only when every version it serves has a newer ready one (or none uses it), and never one named in `analysis_pin` (frozen renditions, saved PDF edits, resolved marks; those packages insert the pin); then records and fonts no analysis uses, with their blobs. Prune is a command, not a chore: `worker.chores` lives in `worker.py`, which this package does not touch; adding `analysis.prune` to it is one line for whoever owns `worker.py` next. Re-resolving marks under a new analysis and reporting any that move (section 16) belongs to whoever builds resolved marks.

**046, safe on live.** New tables (empty), new functions, and two AFTER triggers that only insert a job row: on `file_gate` (scan becomes clean) and on `file_text` (main's `ocr_pages` change). No existing table is altered, rewritten or scanned; `lock_timeout = 3s`. Existing versions are not queued by the migration: run `backfill` when Ram chooses (about 60 ms a page of background work on one core). The `analyse` jobs queued after deploy wait in the queue until the worker is restarted with this code (nothing else takes them: no built-in pool lists the kind).

**Measured (demo: the live room's demo and test documents, 16 Nov 2026; `scripts/measure_analysis.py`, read-only, decrypted in memory, one core).** 84 distinct documents, 153 pages analysed, 127 more pages shared by fingerprint (the same page in another version), 41 fonts fingerprinted.

| | median | p90 | max |
|---|---|---|---|
| Time per page, whole document pass (60 documents with pages to do) | 60 ms | 108 ms | 294 ms |
| Time per page, digital (119) | 82 ms | 150 ms | 293 ms |
| Time per page, scan before OCR (34) | 67 ms | 76 ms | 85 ms |
| Stored record, all pages | 9.9 KB | 30.1 KB | 30.1 KB |
| Stored record, digital | 29.7 KB | 30.1 KB | 30.1 KB |
| Stored record, scan before OCR | 0.4 KB | 0.9 KB | 1.2 KB |
| Font inputs per font program | 2.1 KB | 3.2 KB | 3.4 KB |
| Worker memory | 84 MB after imports | | 184.5 MB peak |

Against Phase 0 M2c (39 ms and 4 to 18 KB a page): this record also carries words for search, redline's tokens, fonts and their inputs, and blocks with runs, so it is larger and slower, and still under section 16's estimates (0.1 to 0.3 s, 20 to 100 KB). 60 of the 119 digital pages are one synthetic 60-page test PDF with about 200 KB of JSON a page (dense text), which is why the digital median sits at 30 KB; on the parts, the character layout is the largest (8.3 KB compressed on average), then redline's tokens (3.4 KB) and the search words (1.4 KB). These are demo files; re-measure on real CIMs and statements.

**Tests.** `tests/test_analysis.py`. Without a database: on a plain PDF and on one with a rotated, cropped page, soft hyphens across lines and a page end, two columns under a heading, a ruled grid and an unruled table, every page's record gives exactly `redact.text_layout`, `textindex.read_pdf`, the page fingerprint and (whole document) `redline._words`, and the same record every run; blocks come in reading order with operator indexes; tables are flagged right; an embedded TrueType font is keyed by its program, carries the matcher's inputs on the exact 0 to 16 grid, and is not fingerprinted twice; the OCR part equals `redact.text_layout(source, n, loose=True)` and `read_version`'s merge with the OCR double; the kind has its own pool and the built-in pools are unchanged. With the test database, in order: an upload queues one `analyse` job at 100 when its scan passes, and the real supervisor's analysis worker does it; staff read records equal to today's readers (layout, search rows, redline) and the lender reads nothing and may not ask; blobs are encrypted; a second request queues nothing and a forced run makes nothing; the same bytes uploaded as another file make no record and no blob; a redacted version makes one record (the page it changed) and shares the other three; OCR arriving later (index and ocr jobs with the double) queues the analysis again, which fills only the waiting record (the two identical picture pages share one), equal to the text source's loose layout and the search rows; a new analyser version queues every version at 200 (twice is a no-op), old results are read until the new ones exist, and prune then deletes the old ones except the pinned one, and a second prune deletes nothing.

**The real supervisor, and one fix in `jobs.py`.** The worker unit runs `python -m dataroom.jobs`, so `jobs.py` is `__main__` there and its `Pool` is a different class from the `dataroom.jobs.Pool` a `*_jobs` module passes as `new_pool`; `all_pools()`'s `isinstance` check refused every new pool ("job kind analyse: no pool analysis and no new_pool given"), the same crash package X's `make_delta` caused on the live worker. Reproduced from this branch with no database. Fixed by running the imported module from `__main__` (two lines at the end of `jobs.py`); package X is fixing the registry too, so whichever lands second should keep one of the two. `test_the_real_supervisor_starts_with_the_kind_and_its_worker_takes_the_job` starts `python -m dataroom.jobs analysis` against the test database, checks it lists the analysis pool, spawns a worker that does the queued job, stays up, and stops on SIGTERM by its own pid.

Two existing tests changed, both because a real `*_jobs` module now exists: `test_rendition_main.py` compared `jobs.all_pools()` with `jobs.POOLS` and now compares the built-in pools only (and checks no probe kind is left behind); `test_copies.py` counted every queued job except `org_icon` and now also leaves out `analyse` (its own pool, queued by 046 when the test sets a scan clean).

**Not done here.** Switching any reader (G and later). `redact.find` from records (needs its own box test). TableFormer and Docling (Ram's call; shape above). Pages of a branch's rendition (F, with G's access rule). `prune` as a chore. Re-resolving marks after an analyser change. Running `backfill` on live.

## Leak paths: every reader serves the person's own line (16 Nov 2026, branch `leakpaths`, migrations 042 and 043)

Package G of `ARCH-content-editing-and-branches.md` (sections 4, 8, 9, 11 row G, 15 and 18). Every path that gives a person outside Surge anything of a document now reads what their line serves: main, their branch's live rendition, or nothing. Staff always read main (view as is Package J).

**The rule for null.** `my_rendition` null means not allowed, held, or the branch has nothing live. It is never read as main. Such a person gets "being prepared" (202) or nothing, on every path: open, page, strip, find, download, the grid card, the list, search.

**Resolved once, at open.** `open_document` (042) asks `my_rendition` once and records the answer in `view_session.rendition_id` (null for main) and `view_session.branch_state_id` (the live state, for a branch). Pages, strips, the page rail, find and downloads read the session row they already read. Two cheap guards keep it cheap for everyone:
- `file.lined` (042): true while a file has any active `branch_audience` entry, kept by a trigger on `branch_audience`; the API's role and the worker cannot change it. A file with no lines takes exactly the path it took before plus one boolean, and `my_rendition` is never asked for it.
- `my_line(f)`: `my_rendition` plus the version that line is of, remembered for the rest of the transaction in the transaction-local setting `vdr.lines`, headed by the caller's account so a pooled connection never reuses someone else's answer. The `doc_chunk` policy, search and the list call it, so it runs once per file per statement, not once per row.
- `line_still(f, state)` (internal): the per-page check that the visit's line has not moved since it opened (a new state published, an audience change, held). It reads `branch_for` and the live state, not `can_view_file`. A visit whose line moved is told "updated" (409), exactly as when main gets a new version, and the next open lands on the new line.

**What each path does now.**

| Path (section 9) | Main reader | Branch reader | Held / nothing live |
|---|---|---|---|
| Open | as before | their copy of the rendition at its base version from `line_copy_for`, which calls F's `rendition_copy_for` once 044 is deployed (own, ready spare, their main copy carried, or new; F's `rendition_copy` job) and until then takes a ready spare of that rendition or queues a new copy as `rendition_copy`; a rendition not built yet queues its build and answers 202 | 202 `{"status": "preparing", "session_id": null}`, logged `file.open_held` |
| Pages, strips, page rail | main's version | the whole page and the rail from their marked copy; sharper strips drawn from the rendition read through F's `renditions.read` (adapter `dataroom/lines.py`), clean renders keyed on the rendition's content key | no visit |
| Evicted rendition | | F's reader queues the rebuild and waits up to 2.5 s; still building: 202 for strips, find and download; the whole-page image still comes from the stored copy; never main | |
| Grid card | `thumbs/{file}/v{n}.bin` | `thumbs/{file}/r{rendition}.bin`, from a copy of the rendition | 202 |
| Search, `doc_chunk` policy | main's rows at the current version | only that rendition's rows | no rows |
| Find in document | main's text | the rendition's `file_text` OCR copy if one exists, else the rendition through F's reader | no visit |
| File list | as before | the rendition's base version and pages, size null, Updated = the state's `published_at` | version, pages, size and date null, `preparing: true` |
| Download | own marked copy | own marked copy of the rendition | 202 `{"status": "preparing", "session": null}` |
| Compare | as before | nothing: `versions` empty, `current` null, POST 403 | same |
| Sheet view | main's layout | only a layout with that `rendition_id`; none: shown as pages | no visit |
| Trace | as before | renditions with copies are searched too, read through F's reader (one still building is skipped, its rebuild queued); the result adds `branch: {id, name, state}` from the visit's state | |
| Outside Office editing | as before | refused (`my_file_can_edit` false) | refused |
| "Notify people", upload-ready email | as before | not emailed (`file_on_main`) | not emailed |
| "Updated" banner on a new main version | 409 as before | keeps reading their state | |
| Duplicate-upload check (027) | as before | the file is left out of the comparison | same |
| Copies, spares, carry | main only (`ensure_spare`, `own_copy_to_carry`, `add_version`'s spare carry, cancel and retire filter `rendition_id is null`) | never handed a main spare, never carried from main | |

**Shapes for Package H (Viewer.tsx and the list).** Open may answer 202 `{"status": "preparing", "session_id": null, "copy_status": "preparing", "pages_done": 0, "pages": null}`: show "being prepared" and open again later. A page, strip or find may answer 202 `{"status": "preparing"}` on a visit whose rendition is being rebuilt. Each file in `GET /api/rooms/{id}` may carry `preparing: true` (held or nothing live) or `preparing: false` (a branch reader); `bytes` is null for a branch reader. The download route's 202 has `session: null` when there is nothing to prepare a copy of yet.

**Package F's side, and the adapter.** G never reads `rendition.blob_*` and never hands a rendition's stored form to anyone: F stores a page set or a patch, and only F's `renditions.read(db, uid, file, rendition, version, store=, master=)` puts the PDF together (checking the caller again through `rendition_parts`). G calls it through one module it owns, `dataroom/lines.py` (`read`, `Pending`, `Unavailable`, `cache_key`), so the call sites do not change when F merges. Until F is merged `lines.read` raises `Pending`: a branch reader's sharper strips, find and download answer 202, and their copy (queued as `rendition_copy`, which no deployed worker runs yet) stays "being prepared". In the database: `session_source` and `session_text_source` give a branch visit one row of nulls ("not here"), and `session_line(s)` (042) gives the API the visit's file, rendition, base version and content key while the line is still theirs. `open_document` gets a branch copy from `line_copy_for(f, r, v, who)` (042, internal), which runs F's `rendition_copy_for(r, who, 10)` by name when it exists and otherwise does the same without the carry, queuing `rendition_copy` `{"copy": id}`, and queues `build_rendition` `{"rendition": id}` (as `rendition_parts` does) when the rendition is not built; `mark_copy` refuses a copy with a `rendition_id` (it fails rather than mark main's pages). G adds no job kind. Notes for F: branch spares (`rendition_spare`) and carrying a person's copy onto a rendition (`rendition_carry_copy`) are F's, and `open_document` takes a ready spare of the visit's rendition when there is one; `add_version` no longer retires a branch's spares. G's search and `doc_chunk` policy read rows with `rendition_id` set; F writes none yet, so until a branch is indexed, a branch reader's search finds nothing in that file, which is safe but empty. Indexing a branch (F's `changed_pages`: index those pages from `renditions.read`, copy main's rows for the rest) is not built here: it needs a job kind, and the brief kept G to the read side.

**Notes for L.** Comments carry no quoted text today (a thread has a file and page number only), so nothing is switched; the quote guard is L's. `requests_api.py` reports main's `f.pages` for a linked file; L or I should take it from `my_lines` when they touch it.

**Outside the listed files.** `worker.py` had to change: `mark_copy` refuses a rendition's copy (otherwise it would be marked on main's pages, the leak this package closes), and the upload-ready email skips people not on main. `textindex.find_pages` reads main's rows only. New: `dataroom/lines.py`, the adapter onto F.

**Safe on the live database.** 042: `file.lined` is NOT NULL with a constant default (catalogue only); the backfill touches no rows on live (no branch audience exists); two triggers and functions replaced with the same signatures, except `file_thumb_copy`, dropped and recreated in the same transaction with one more column (the old API reads it by name, so either order of deploy works). 043: one policy replaced inside one transaction, functions added. Both set `lock_timeout = 3s`.

**Speed, measured.** Two throwaway instances on the test database, one after the other (main at 84735a1, then this branch), 2 cores at nice 19, files in RAM, timed from a client on the server, one request at a time; synthetic 20-page PDFs (no real documents). Another agent's pytest was running outside the shared lock during the first instance, so the main tree's numbers are inflated by contention; the comparison can only say this branch is not slower. Medians (p90), ms:

| | main 84735a1 | leakpaths |
|---|---|---|
| open, file with no lines | 76 to 92 (96 to 119) | 64 (67 to 69) |
| open, file with lines, reader on main | 94 (128) | 68 (73) |
| strip already drawn, no lines | 219 to 609 (280 to 700) | 184 to 187 (207 to 222) |
| strip already drawn, lines, reader on main | 635 (725) | 178 (198) |
| strip first drawn | 244 to 748 | 195 to 235 |
| search with hits / no hits | 13,721 to 14,141 / 27,365 to 28,435 | 11,051 / 22,029 |

A branch reader could not be timed: F's reader is not in this tree, so their sharper strips answer 202 (as designed until F merges). Search took 11 to 28 s on 40 pages in both trees under this load; that is not G's (main is as slow), but it should be looked at on a quiet machine: the no-hit query runs the trigram pass with sequential scans switched off.

**Not done.** Staff "view as" (J). Rebuilt Office files kept warm for an outside editor: outside editing is refused off main, so nothing is warmed for a branch (F/N if branches ever get Office editing). A per-reader portal outbox ("document updated" in the portal is staff-side and room level today). Comparing a branch's own states.
## Branch API (16 and 17 Nov 2026, branch `branchapi`, migrations 048 to 050)

Package I of `ARCH-content-editing-and-branches.md` (sections 8 and 12), built to the contract in `docs/BRANCH_API.md` (version 2; a copy sits in the briefs folder for Packages H and J). `backend/dataroom/branches_api.py` is mounted through the seam; every change is a database function of 041 or 048, which check the permission, freeze, end date and clashes again and write the audit log, so the API only adds plain messages, one call per screen action, and shapes the screens draw without more requests. Every route answers 403 to anyone outside Surge before looking anything up, and 404 to staff who do not work in the file's room.

**Ram's decisions of 16 Nov, as built.**
- Edits on a branch need no second person ("No, history is enough"). Nothing in this API asks for or records an edit approval, and the contract has no approval state, refusal or route for edits. Follow main still needs a second person with `branches.approve`, never the one who asked.
- Version history per branch, Google Sheets style, replaces layer switches in the UI. `branch_entry` (048) is written by triggers on `branch`, `branch_layer`, `branch_audience` and `branch_state`, so no path can change a branch without an entry. Each entry keeps the recipe right after it (own layers on, in order; a child's parent live layers; the base version), so any entry can be previewed or restored. Entries are never edited (a trigger lets only the name change) and are deleted only with their branch by the Admin hard remove. Restore switches the branch's own layers back to the snapshot and undo switches one change's layer; both are one new entry each (the per-layer switch triggers are quieted with a transaction-local setting) and make a draft, never a live change. Restore on a root branch drafts on the entry's base version (as it was); on a child, on the parent's current live state (a child cannot be on another version than its parent).
- See through is for the Surge team only: permission `files.see_through` (050; 048's `branches.see_through` was renamed before it was ever deployed, to the name Package J's screens use), right after `files.redact`, given to Admin and to every role that holds `files.redact` (Admin, Deal lead, Member today; Read only and custom roles without redact do not get it). The words under redactions go only to its holders: in 2.5 (the screens' See through), from `POST /api/branch-states/{id}/see-through`, and for main from `GET /api/files/{id}/see-through`, each after `branch_see_through()` / `file_see_through()` checked the permission and wrote an audit line in the same transaction. Each use is an audit line, not a history entry (17 Nov: the history is what was done to the branch). `words` and `term` in layer lists and carry reports are null without the permission. A read that shows no words is not logged. Because the carry report also reads 2.5, a holder opening one is logged as a look too; Package J could pass a flag for outlines only later if that is too noisy.

**View as (049).** `branch_view_as` gives the staff member their own visit and their own marked copy of the line's rendition: nothing of any recipient is made or touched. The visit records `rendition_id` and leaves `branch_state_id` null on purpose: that column means "a visit the audience was served" (the states list counts visits by it, and Package K's disclosure record will read it), and with it null Package G's readers (`line_still`) treat the visit like any staff visit instead of checking whether the staff member's own line moved. The state is in the audit line (`branch.viewed_as`). A state not yet built, or a rendition evicted from the cache, answers "preparing" and queues a build at priority 10; it never falls back to main's pages. The history preview is the same function with a rendition id, accepted only when every layer of it belongs to the branch or a branch above it.

**Package F, through one seam each.** `layer_hash` uses `renditions.layer_hash` when F is installed and the same formula otherwise (a test checks they agree). The copy for View as is carried with F's `rendition_carry_copy` when `to_regprocedure` finds it, else a new code of the staff member's plus a `mark_copy` job. The history preview asks F's `rendition_ensure` for the recipe's rendition (content addressed: built once, cached); without F it answers 409 `unavailable`.

**Not done here, and who does it.**
- Edit approval is gone from the database (050, 17 Nov). `branch_draft` never makes `needs_approval`; `branch_layer_add` still sends an edit through `branch_edit_request` (it carries the reason); `branch_edit_approve` and `branch_edit_send_back` are dropped; open `needs_approval` states became drafts. Publishing: when Package F's `branch_publish_core` exists (044 applied first), 050 replaces it and F's `branch_rebase_draft` without the approval; otherwise it replaces 041's `branch_publish`. Order matters for live: 044 must be applied before 050 (numeric order). If F's 044 were applied after 050, its `create function branch_publish_core` would bring the approval back, so the integrator must not apply 044 out of order (or re-run 050's publish block after it). The value `needs_approval` stays allowed in `branch_state.status` (nothing writes it); E's test now checks that an edit needs the room switch and a reason, and no second person.
- `room.branch_edits` (edited branches on per room) stays as 040 made it; `PUT /api/rooms/{id}/branch-edits` switches it, and publish shows `edits_off` while it is off.
- See-through limits: staff who work in a room can still open main, so this permission hides the words under a branch's redactions in the branch screens, not the original from staff.
- F and G conflicts noticed while reading them (not edited): G's `session_source` serves `rendition.blob_key` as a whole PDF, while F stores a rendition's blob as a page set or a patch; G queues `mark_copy` for rendition copies while F uses `rendition_copy`. The integrator should settle these before F and G are merged together.

**17 Nov: what Package J's screens assumed (contract v3).** J (`branchui` 1d43331, `frontend/src/branchApi.ts`) was written before v2 reached it; every call it marked ASSUMED that belongs to Package I now answers in exactly the shape J reads, so nothing on J's side changes:
- `GET /branches/{id}/history` keeps v2's entries and also carries `states` (J's `states()` reads visits from there). J's history list reads `GET /branches/{id}/timeline` (5.8): kinds in J's words, a sentence without the name, where the change sits, `live` (the Publish the audience's state ends at), `draft` (a marks change after it), `state_id` (the state made with exactly that entry's recipe, which J opens through 3.12), `edit` for Compare. Restore, undo, name and view also answer at `/branch-entries/{id}/...`.
- Show changes: `GET /branches/{id}/changes?entry=`, each person's marks right after an entry, placed on that entry's base version.
- View as at a history entry: 3.12 accepts `entry_id`, the same as 5.3 (409 `unavailable` until Package F is installed).
- Main's Version history: the existing `GET /files/{id}/versions` list (its shape kept: J maps a list) gains `by_id`, `restored_from` and `boxes` (a redaction version's `redaction_box` rows; RLS gives outside people none). Restore of a main version (`file_restore_version`, 050) adds a version with source `restore` that points at the same stored, encrypted file (no copy, no re-check: the bytes are the ones already checked) and copies its gate record (which also queues its text), Office original and sheet layout. Nothing is deleted. Needs `files.upload`, as any new version. Note for whoever deletes stored originals later (`purge_original`): two versions can now share one storage key.
- See through on main: `GET /files/{id}/see-through`, the redactions applied since main's last upload or restore, the words read from the version each was applied to.
- Who sees what export: `GET /rooms/{id}/lines.xlsx`, built with `xlsxout` (no openpyxl on the server).
- Left out, as briefed: hidden boxes and Request this (G, R), edit compare (N), opening an older main version (H).

## The Redact panel (16 Nov 2026, branch `redactpanel`, package H)

Package H of the branches plan (sections 5.1, 8, 11 row H, 12), built to the approved prototype (`design/prototypes/branches.html`, screens 3 and 4) and Figma frames B4 and B5. No migration.

**Save to.** The panel has one "Save to" field: Main, any branch (indented under its parent, "inside X"), or "New branch for…". A new branch asks for people or firms (chips, matches from `GET /files/{id}/lines`), a name (defaults to the audience) and "Starts from": the line on screen (a child that keeps its marks and its version) or Main. The primary button names the target: "Save to Main", "Save to Northgate", "Make branch and save".
- Main keeps the existing route (`POST /files/{id}/redact`, a new version), as BRANCH_API.md says. Its marks are not stored as anchors: `file_layer` is select-only for the app and this package has no migration. The version itself is the record.
- A branch save turns the drawn boxes into anchors first (`POST /files/{id}/redact/v/{version}/marks`, `redactmarks_api.py`, package C's `anchors.py`, nothing stored), then sends them as one layer (3.5) or with the new branch (3.1). Text marks are the glyphs whose centre lies in the boxes, split into runs, each a text anchor; anything else is an area anchor over the page's own pixels, made the way package F compares them.
- Marks on a branch are drawn on that branch's base version. When it is older than Main the viewer opens View as for it (3.12) and the panel reads that version's text and Find (`/redact/v/{version}/text`, `/find`); suggestions, which are for Main, are left out and the panel says so.

**The check.** After a save the panel shows the check in place, under the marks.
- Main: `GET /files/{id}/redact/verify/{version}` checks version N against N-1 with `verify.check` (the rectangles and targets the redaction actually used) in a background thread, 202 until done.
- Branch: the panel polls the draft state (2.4) until its render is built. Package F stores a rendition only after its verify gate passed; `GET /files/{id}/renditions/{rid}/verify` maps F's stored report to the panel's shape (checks, per-page mode, "Still visible elsewhere"). A ready, publishable draft is published (3.10) so its audience sees it; held, failed and blocked drafts say why and change nothing for the audience.

**Package J's mount points** are in `viewerslots.tsx`: `useBranchViewer` (ViewAs.tsx) gives `control` after the file name, `line` under the bar, `side`, `overlay(n)` per page, `dialogs` and `footer`; `<ToolsMenu>` (Tools.tsx) sits in the toolbar. Both are found by name at build time (`import.meta.glob`), so Viewer.tsx builds without J's files and picks them up with no edit; until then the slots are empty and Tools is drawn with the app's own menu.

**Toolbar (Ram, 16 Nov).** At the right: Edit, Share, Download, in that order. Comments is an icon button with its count in the label. Redact, Compare versions and Who has read it are one "Tools" menu, each item with its shortcut, which works with the menu closed: Shift+R, Shift+C, Shift+A (by key code, so any keyboard layout; never inside a field). View as changes only the line under the bar.

**Checking a Main version made by `redact.py`.** `verify.check` was written for package F's engine. Two of its checks needed the facts of the older engine, both found by this package's test on a real save:
- Pixels: `redact.py` draws a marked page as one 200 dpi picture; compared at 300 dpi the scaled JPEG differs from the vector page past the tolerance on every page (measured: 12,022 pixels over on a 3-line test page; at 200 dpi, 0). `verify.check` takes `picture_dpi` (default 300, so package F is unchanged) and the Main check passes `redact.DPI`.
- One revision: a stored version is linearized (`pipeline.clean`), and qpdf's first-page trailer carries a `/Prev` that points at the main cross-reference, not at an earlier save. An appended save adds a second `startxref`, so a linearized file with one `startxref` counts as one revision. Done in `redactmarks_api.verify_main`, not in `verify.py`.

**The shared UI kit (branch `ui-base`).** Not merged and not committed when this branch was finished, so nothing here imports it. The toolbar is built so the switch is mechanical: the Tools items already carry `key`, `label`, `icon`, `shortcut` in the kit's `Act.keys` form ("⇧R"), and the one keyboard handler (Shift plus the key code, never inside a field) does what the kit's `keyMatches` and `typingIn` do. When `ui-base` lands, the viewer bar's right side becomes the kit's `ActionBar` (primary Share, secondary Edit and Download, Comments a `Toggle` with its count, Tools a `MenuBtn`) and the handler becomes `useMenuKeys(tools)`.

**17 Nov changes (lead, phone agent).**
- The viewer waiting on a line's render says "Being prepared".
- The Tools menu is always mounted for the team, even with no items, so package J's "See through redactions" shows. The stand-in menu draws nothing when it has nothing.
- At 1280 the bar was crowded. Edit, Share and Download stay the buttons at the right. "Marked to you" moved into Tools for the team (outside people keep it on the bar, where it is all they have). The "Updated" pill became plain text and goes when J's branch control shows the version. Under 1240 px of viewer width (the kit's fold width) Edit and Download keep their icons and lose their words, with their names kept for screen readers; Share keeps its word down to 1000.
- **Earlier main versions, no migration.** `POST /files/{id}/open {version}` (staff with access to the room) opens main's version N for J's Version history. It is the earlier side of a comparison with the current version (`open_compare`, 022): that already gives the staff member a marked copy of any version, checks the virus scan and logs `file.compared`. Its pages come from `GET /api/version-sessions/{sid}/pages/{n}`, built, marked and logged like the viewer's pages, without the changes drawn. The viewer opens it when J's hook asks `{as_branch: "", as_version: n}`, and does not fetch ahead or show thumbnails for it. The audit line says "compared" rather than "opened an earlier version"; a migration could name it properly later.
- **Phone viewer.** The ⋯ sheet is the kit's `PhoneMenu` (an iOS action sheet, an Android bottom sheet, ⋮ on Android): Details, Edit, Version history (Compare versions inside it) and Who has read it; Download is there only when Share holds its toolbar place. Details and Who has read it are separate sheets. The "updated" banner is the kit's `StayToast` on the phone and on the desktop.
- **Measured (17 Nov, throwaway instance on dataroom_test2, shared server under load).** Save answers in 0.4 s; the redacted page is on screen 15.5 s after Save (16.9 s in the run before), against a target of 1 to 2 s. The time goes to the marks pool (PyTorch, one worker, about 5 to 7 s a page, jobs picked up 24 to 30 s after they are made on a busy host), which the panel does not own. Opening a document to page 1 took 9 to 13 s on the same instance. Target not met.
## Branch screens (16 Nov 2026, branch `branchui`, packages J and the K grid)

The staff screens for branches and the recipient's side, built in new files against `BRANCH_API.md` v1 through
one typed client, `frontend/src/branchApi.ts`. No migration, no backend change. Design authority: the prototype
`design/prototypes/branches.html` in the `branchesui` worktree, updated the same day to Ram's changes below.

**Ram's changes of 16 Nov, applied.**
1. The viewer toolbar: Comments (icon and count), Tools, Edit, Share, Download. Redact, Compare versions and Who
   has read it sit in one Tools menu with their shortcuts (Shift R, C, A). `Tools.tsx` is the menu; package H
   mounts it through `viewerslots.tsx`. View as changes only the line under the bar.
2. The branch panel opens on **History**, a version history in the manner of Google Sheets: grouped by day, then by
   person within an hour; a click shows the branch as it was then with that change outlined in sky; Restore this
   version (a new entry, nothing deleted), Name this version, Undo this change, Show changes (each person's marks in
   their avatar colour). Overview keeps Audience, Follow main, Ends and Freeze. Layers stay the storage model; the
   word never appears on screen.
3. "No, history is enough": there is no edit approval at all. An edit is a history entry with Compare, Undo this
   change and Restore. The compare dialog has Close, and Redo on vN+1 when main moved under the edit. Follow main
   approval is unchanged. Roles: "Approve Follow main on branches".
4. See through is team only, for roles holding the new permission **See through redactions**
   (`files.see_through`, added to the Roles list; package I adds it to the server's list). It works in the normal
   viewer (Tools menu, Shift S) and in View as (the switch on the line): each hidden piece of text is an outlined
   box with its words, and "Redacted by Daniel Ortiz · 12 Nov 2026" on hover. Outsiders never get it.

**Ram's open questions, one constant each in `branchApi.ts`.** `FOLLOW_APPROVER = "any"` (any other team member
with branches.approve); `UNDO_NEEDS_PUBLISH = true` (undo or restore on a live branch makes a draft that needs
Publish; replaces the old layer-off constant); `WHO_SEES_WHAT_UNDER_ACCESS = true`; `REQUEST_NOTIFIES_OWNER = true`;
`SEE_THROUGH_REMEMBERED = false`; `SEE_THROUGH_PERM = "files.see_through"`.

**How the viewer mounts it (package H, no edit to Viewer.tsx here).** `useBranchViewer` in `ViewAs.tsx` returns
`control` (after the file name), `line` (under the bar), `side`, `overlay(n)` (children of each Page), `dialogs`,
`footer`, and `openBody`/`openKey` (the line to open with `POST /files/{id}/view-as`). A history preview opens the
entry's `state_id` the same way. For someone outside the team the same hook gives the Request this hotspots
through `overlay(n)` and its dialog through `dialogs`. See through state reaches the Tools menu through a small
store in `Tools.tsx`, so it needs no new prop. `BeingPrepared` (RequestThis.tsx) is for H to show in place of
"is being prepared for this line" (that wording names a line to an outsider).

**Edits to existing files (all one import plus small insertions).** `Share.tsx`: imports `ShareSees`; the "People
with access" heading becomes `SeesHead`; a `SeesCell` before each level menu (team row, firm rows, kid rows,
direct rows); `SeesFollow` under a firm row; the footer note through `SeesNote`. `Files.tsx`: imports from
`Branches`; `FileBranchesSection` under Who has access. `People.tsx`: imports `Grid`; the desktop Access tab is
wrapped in `WithWhoSeesWhat`. `Roles.tsx`: the new permission, and the approve label.

**Opening a file as a line from elsewhere.** File details and Who sees what call `openAs(room, file, line)`: it
leaves the line in `pendingLine` and opens `#/room/{r}/files/{f}/open`; the hook takes it once on mount, or at once
through the `vdr:viewas` event when the file is already open. "New branch" from file details and "New branch for
X" in Share use `vdr:newbranch`, answered by the open viewer (Redact, saving to a new branch).

**Assumed until the contract lists them (all in branchApi.ts, marked ASSUMED).** `GET /branches/{b}/timeline`,
`POST /branch-entries/{e}/restore`, `PUT /branch-entries/{e}/name`, `POST /branch-entries/{e}/undo`,
`GET /branches/{b}/changes?entry=`, an entry's `state_id` and `rects`; `GET /files/{f}/see-through` for main and
`words`, `by`, `at` on 2.5 marks; `GET /branch-edits/{e}/compare` (package N); `GET /files/{f}/hidden` and
`POST /files/{f}/request-this` (packages G and R); `GET /rooms/{r}/lines.xlsx`.

5. **Version history** in the branch menu (with New branch and Who sees what) opens the same history panel for
   the line on screen: a branch's History tab, or on Main a panel of main's versions (who, how: upload, redaction,
   edit, restore; when), with Restore this version and Compare with current (the existing version compare). The
   file details' Versions list is now one row with a "Version history" link into that panel (`historyOf`).
   Main's versions come from `GET /files/{f}/versions`; opening an older version needs package H to send
   `POST /files/{id}/open {version}` when `br.openBody.as_version` is set, and restore is
   `POST /files/{f}/versions/{n}/restore` (ASSUMED, not in api.py today); the changed areas of a version
   (`boxes`) are ASSUMED too.

**Checked in a browser.** `scripts/branchui_check/`: `mockb.py` (in-memory API per the contract and the assumed
calls, built on the Files v2 mock), `check.py` (Playwright: every screen at 1440 and 1280), `run.sh`. The build is
this branch plus package H's uncommitted `Viewer.tsx`, `viewerslots.tsx`, `redactApi.ts`, `redact.css` (not
committed here). Shots in `design/shots/`.

**Differences from the prototype, and why.**
- The toolbar around the branch control is package H's (it still shows "Updated", the zoom select and "Marked to
  you"); at 1280 the file name is cut to a few letters. H's to settle; nothing of J's is in the toolbar but the
  branch control and the Tools menu.
- State words come from the server's `state_label` ("Main is on v3"), not the prototype's ("Main is 1 ahead").
- A history entry's actions are buttons under the entry, as in the prototype; the Figma notes' "..." menu and the
  person-coloured preview outline (sky here) are left for Ram (listed in BRANCHES_SPEC.md).
- See through words are drawn at 12 px (the scale's smallest step), smaller than the page's own text.
- "Set apart" shows in the Sees select only as the branch name; the kid row's subtitle is Share's own ("From
  Halcyon Capital").
- Main's older versions preview on the line and in the panel, but the page stays on the current version until
  package H opens `as_version`.
- Being prepared (B14): `BeingPrepared` is built; H still shows its own "is being prepared for this line", which
  names a line to an outsider.
- The mock's black boxes sit a few pixels off the words (the mock draws its own pages); nothing in the product.

## Box edit engine (17 Nov 2026, branch `boxengine`, package S, migration 052)

**What.** The engine behind the box editor (plan sections 3.1, 14, 14.6, 14.7): a block map per page
(`pdfblocks.py`), the rewrite of a block in place with our own embedded fonts (`pdfwrite.py`), font matching
and the font index (`pdffonts.py`, `fontmap.json`), the interface package T calls (`boxedit.py`, documented in
~/Work/surge-dataroom-briefs/BOXEDIT_API.md, interface 1.1) and the job kind `block_map` (`boxedit_jobs.py`).

**How a save is stored.**
- The operations are the edit. A save makes a `pdf_ops` layer on the base version (`file_layer`, main, next
  `ord`) and also adds the baked result as the next version through `add_version(..., 'edit')`, checked by
  `pipeline.process` like every other edit. `pdf_edit_version` (052) ties the two: version v IS base + layer.
  The version list and every reader path keep working with no change, which is what section 4 asks for.
- Contract for package F: a `pdf_ops` layer named in `pdf_edit_version` is the recipe of that later version,
  not an add-on to its base's main rendition. F must not stack it on the base.
- An edit is always one replay from a base. When the current version was made by the box editor, the editor
  opens on that edit's base with its operations prefilled; saving again makes a new layer (ord + 1) and a new
  version. No edit of an edit, so errors never compound.
- `file_original` is never written. The base version's bytes are only read (tested: byte for byte).
- The ops hash (sha256 of the canonical JSON) is the layer's `content_hash`; the layer payload pins the
  engine and the sha of every library font used, so a replay can be checked against the fonts it was made with.

**Block map.**
- Y's `analysis.py` is not on main, so the map is computed here behind one function (`boxedit.make_maps`):
  the stored map when the job has made it, else the pages asked for, now. Switch it to Y's `lookup` there.
- The grouping rules are pdfedit.py's, restated in `pdfblocks.py` (V retires pdfedit.py): lines on one
  baseline cut at gaps over 1.6 em, paragraphs by font key, left edge, even pitch, and the short-line rule.
  Added: lines that share a right edge or a centre also join (right-aligned and centred paragraphs were split).
- Left out of the map and counted in `skipped`: rotated or mirrored text, text inside form XObjects, invisible
  text (Tr 3), pages over 20,000 text objects. Not editable in version 1.
- A block is `cover` when the PDF font cannot be trusted (pdfobjects.Font reports a problem, Type 3) or the
  text is clipping text (Tr 4 to 7).
- Queued when the editor first opens a version (`block_map_queue`), not at upload: no change to worker.py or
  to the job counts other tests check, and nothing is spent on files nobody edits.
- Stored sealed in the store (wrapped key in front, as drawings), keyed by version and engine; the engine key
  is the code version plus the font library's hash, so a new font library makes new maps.

**Rewrite.**
- Removal goes through D's `pdfobjects.Walker` (text only: paths, images, shadings untouched), aimed at the
  centres of the block's own glyphs. Then the page is read again: the glyphs left must be the original
  multiset minus exactly the ones removed, else the block falls back to cover. No guessing.
- **Change to D's `pdfobjects.py`** (minimal): two class attributes on `Walker`,
  `remove_covered_forms = True` and `clean_replacement_text = True`, read by the two places that use them.
  Defaults keep D's behaviour exactly; the box engine's subclass turns both off (a covered form or marked
  content is not ours to touch). D's tests pass unchanged.
- New text is shaped with HarfBuzz (kerning on, ligatures off so every glyph maps to its letters) and set in a
  Type0 / Identity-H font, a fontTools subset with a ToUnicode map, one object per library font per document.
- Per page check, at 2x: zero pixels may change outside the old box, the new text box and any cover; the text
  read back from our glyphs must equal what was typed; every font we wrote carries its program. A page that
  fails is redone with all its blocks on cover; if that fails too the save is refused (`check`).
- Cover mode keeps the old words in the text layer under the cover (`hidden_text: true`). It is never used
  for redaction. T shows it. **Replaced 23 Nov 2026 (security review H4, Package V):** each cover box is first
  truly redacted with redact_pdf (same engine and verification as any redaction), then the cover and the new
  text are drawn. The report says `redacted: true` and gives the `cover` box. Covers found on a later pass
  (a page redone on cover) are redacted too, up to 3 rounds; a cover that cannot be verified refuses the save
  (`check`). Side effect: a file saved with a cover loses what redact_pdf scrubs from any redacted file
  (outline, metadata, attachments, scripts), and a page redact_pdf can only redraw as a picture cannot take a
  cover (the pixel check refuses it).
- Line breaks: an unchanged paragraph keeps its breaks (M4's feasible width); justified text breaks at that
  width and stretches to the box; a line-end hyphen before a lower-case word becomes a soft hyphen.

**Fonts (14.6).**
- Step 1 name, then the stand-ins in `fontmap.json` (Monotype's PS/MT suffixes stripped); step 2 shape (advance
  widths and a 16x16 outline grid per character, 82 Latin characters); step 3 the class default. Bold and
  italic are never faked: a family without that style does not match by name.
- A notice is shown for class matches and shape matches scoring over `SILENT = 1.0`. Provisional: on the test
  set real shape matches score 0.016 to 0.063.
- Licence allow-list: OFL, Apache, UFL, Bitstream Vera, DejaVu. GPL and AGPL fonts are never indexed (FreeFont
  and WenQuanYi on the server are skipped). Only TrueType-outline fonts are indexed and embedded (CFF .otf files are skipped).
- The PDF side is read with PDFium only; fontTools never parses a font that came in a document.
- The index is a CLI (`python -m dataroom.pdffonts index`, into `/srv/dataroom/var/fontindex`), not a job.
  With no index the library is built in memory from `VDR_FONT_DIRS` (default `/srv/dataroom/fonts` and
  `/usr/share/fonts`): measured 2.1 s on the dev server, 28 files, 8 families.

**Worker.** `block_map` has its own pool, `boxedit`, 0 to 1 workers, 600 MB. The officedelta fix for the
16 Nov crash (pools by their fields in `jobs.all_pools`, `VDR_CGROUPS=0`, `register_kind` checks `new_pool`'s
shape) is applied here as the same hunks, so the two merge cleanly. `tests/test_boxedit_jobs.py` starts the
real supervisor with `python -m dataroom.jobs boxedit` and runs a block map through it.

**Dependencies.** `fonttools` 4.68.0 and `uharfbuzz` 0.57.0 added to `pyproject.toml`, `uv.lock` and
`requirements.txt`. The server venv does not have them: deploy must install them.

**Deploy.** Migration 052 (two new tables, two functions, nothing existing changed). Install the two packages,
restart `dataroom-api` and `dataroom-worker`, then check NRestarts 0 and the `boxedit 0..1 x 600 MB` pool
line. Optional: put OFL fonts in `/srv/dataroom/fonts` and run the index CLI.

## PDF box editor: the UI and the routes (17 Nov 2026, branch `boxeditor`, package T)

Ram asked for box editing in PDFs: select a block of text, type in it, change font, size, bold, italic and
alignment, move and resize it (the text reflows), undo, save as a new version. Design: Figma page "PDF box
editor" (frames E1 to E8, P1 to P3); prototype `design/prototypes/pdf-box-editor.html`. Built against package
S's engine interface (`surge-dataroom-briefs/BOXEDIT_API.md`, v1).

**What was built.**
- `backend/dataroom/pdfedit_api.py`, mounted with `@seams.routes`: open, block map per page, page image, preview,
  fonts, save, warm. All staff only and checked like opening any editor (`files.edit` in the file's room).
- `frontend/src/editors/PdfBoxEditor.tsx` and `boxeditor.css`. `Editor.tsx` opens PDFs in it by default; the
  tool choice is now Edit text, Drawing editor (the old Office Draw editor), Fill in and sign.
- `links.ts`: the pointer on Edit for a PDF loads the box editor's code and its open answer instead of opening
  the Office editor out of sight.
- `backend/dataroom/boxedit_standin.py`: a stand-in for the engine, used only when `dataroom.boxedit` is missing
  and `VDR_BOXEDIT_STANDIN=1` (tests and the browser check). Never set on the live server. Delete it when S merges.

**Decisions.**
- Only page images (WebP) and block maps (positions and the blocks' text) reach the browser. The routes never
  answer with the PDF or a font file; a test checks every answer for `%PDF`, `/FontFile` and `glyf`.
- The engine is behind one function, `pdfedit_api.engine()`. With no engine installed the routes answer 503 and
  the editor tab switches to the drawing editor by itself, so merging T before S changes nothing for staff.
- The server keeps no session. The browser holds the list of operations; preview and save send the whole list.
  Undo drops the last operation, redo puts it back. One preview per page whose operations changed, and the
  newest answer wins.
- A preview comes back as a WebP data URL inside the JSON answer (one round trip with the blocks and report).
  Base pages are WebP from `copies.clean_render`, cached private for a day (a version never changes).
- While the server draws, the changed box shows the new text in the browser (open fonts by name over a white
  box), so typing and dragging never wait for the network. The server's page replaces it when it arrives.
- Font and size apply to the whole box in v1. Bold and italic apply to the selected words while typing and to
  the whole box otherwise. The bold or italic font is the same family's `-Bold`, `-Italic` or `-BoldItalic`
  file, taken from `list_fonts` `files` when given, else by file name.
- The "font replaced" notice is a toast that stays until closed, once per file and font (kept in localStorage):
  "Helvetica is not on the server, so this paragraph is set in Liberation Sans, made to the same widths."
- Cover boxes keep their handles. In engine v1 every mapped block can be edited, in place or by cover, so the
  Figma E5 state ("cannot be edited in place") is a dashed box with the engine's `why` in the status line, and
  Cover and retype is not a separate command. Text the engine skips (turned, inside a drawing) is counted in the
  status line; "Add a text box" covers that case. This differs from the prototype, which had a forced cover op.
- Move and resize use PDF points from the box's `view` fractions and the page's crop box.
- ⌘S saves from inside the editor. The note and Save stay in the shared editor bar (Editor.tsx), unchanged.
- Phone: the text bar becomes a bottom toolbar (Edit text, Aa, Undo, More), edit and format are sheets, Save
  stays in the editor bar. Hit areas 44 px.

**Viewer hook for package H.** None is required: Viewer's Edit already calls `warmEdit(doc)` and dispatches
`vdr:edit`, and both now lead PDFs to the box editor. If H wants a separate "Edit text" item for PDFs in its
Tools menu, these three lines are all it needs:

    can("files.edit") && /\.pdf$/i.test(doc.name) && { label: "Edit text", icon: "edit",
      warm: () => warmEdit(doc),
      fn: () => window.dispatchEvent(new CustomEvent("vdr:edit", { detail: { id: doc.id, name: doc.name, roomId: doc.roomId } })) },

**Asks for package S.**
- Give each library entry in `list_fonts` its per-style file ids (`files: {Regular, Bold, Italic, BoldItalic}`);
  T falls back to file-name suffixes without them.
- Keep `mode: "cover"` with a `why` for blocks that cannot be changed in place; T shows the `why`.
- The stand-in's save covers old text with a white box and sets the new text over it, so the old words may stay in
  the file's text layer under the cover. S's in-place removal does not have this problem; the stand-in must
  never run live.

**Decided after the browser check.**
- When the engine reports `overflow`, the box drawn in the editor reaches the last line and the status line
  says how many lines run below it. The engine does not move the blocks underneath (contract), so reflowed text
  can overlap the next paragraph until the person resizes or moves it.
- Page previews are cached in the browser by (base, width, page, ops), 40 at most, so undo and redo show the
  earlier page at once. A change the server refuses is taken back like an undo, with the server's message.
- Phone: the shared editor bar hides the version note below 520 px wide so Save as new version fits
  (`editor.css`, all editors).

**Measured** (throwaway instance on `dataroom_test2`, engine stand-in, invented two-page memo, Chromium on the
server; `scripts/check_boxeditor.sh`, 26 of 26 checks pass). Open the editor to page 1 with boxes: 657 ms at
1440 (first run, cold) and 387 ms at 1280. Select a box (click to selection drawn): 109 and 87 ms. Preview an
edit (Esc to the server's page on screen): 174 and 168 ms; a resize: 149 and 121 ms. Save as a new version
(click to "Saved as version 2"): 336 and 420 ms, of which the save request 197 and 243 ms. Phone (iPhone 390 x
844, WebKit on the Mac over a tunnel, 4 of 4 pass): open 1,025 ms, edit preview 337 ms. These times are the
stand-in's; package S's engine will differ.

**Migration.** None.

**With package S's engine** (integ-box plus this branch, `STANDIN=0`, `dataroom_test2`, 17 Nov 2026).
Chromium 1440 and 1280: 26 of 26 pass. iPhone in WebKit from the Mac: 4 of 4 pass, including a save. Open:
2,388 ms at 1440 (the first file on a fresh instance) and 308 ms at 1280; phone 3,120 ms (cold, over the
tunnel). Select: 88 and 53 ms. Edit preview: 471 and 212 ms (phone 962 ms); resize preview: 201 and 206 ms.
Save: 379 and 876 ms (request 277 and 413 ms; phone 840 ms). The engine set every edit in place
(`set:inplace`, with `overflow` after the reflow). Text layer of each saved version, read on the server
(`scripts/boxeditor_textlayer.py`): the replaced words ("312 people") are gone from all three saved versions and
the new ones are there.
- A box the engine can only cover now always says so: the status line gives the engine's reason (or "Cannot be
  changed in place") and that the old words stay in the file underneath, and after a save that covered any box
  a notice stays until closed saying how many were covered and that search and copy can still find their words.
  No test PDF so far makes the engine choose cover, so this path was not exercised with the real engine.

## Sign-in and devices (23 Nov 2026, branch `signin`, package Z, migrations 053 and 054)

**In two lines.** Nobody has a password, so there is none to guess, steal or reuse from another
site's leak: everyone confirms with a fresh code sent to their invited email, every time. Five wrong tries in a
row pause sign-in for that address, that network and that browser, and Surge's Admins are told at once.

**Scope.** Ram changed the brief on 23 Nov 2026: no authenticator app (TOTP), no passkeys (WebAuthn), no
recovery codes and no 2FA policies. They were dropped before any of them was built. Sign-in stays invite-only
with an emailed code for everyone.

**Counting wrong tries** (`db/migrations/053_signin_protection.sql`, the rules live in the database).
- Two counts. Per email address: every code request and every wrong code, in a row. Per device: wrong codes,
  and requests for addresses that get no code, from one browser across any addresses (someone trying many
  addresses from one browser is caught even though each address gets one try). A right code clears both. A
  count also starts again after a day with no tries.
- The device is a random id in a cookie (`vdr_d`, httponly, SameSite Lax, 400 days) that the API signs with
  HMAC, so a forged or edited cookie is a new device. Only a keyed hash of it reaches the database, so the
  database alone cannot make a cookie. The user agent is stored with it, for lists and emails.
- On the sixth try by either count: the address is locked, the network address is banned and the device is
  banned. Every refusal (locked, banned network, banned device) is the same answer, HTTP 423 with
  "Sign-in is paused here for now. Try again later, or ask your Surge contact to let you back in." The person
  is never told which rule hit. The code that was waiting for the locked address is deleted with the lock.
- A lock or ban stops new sign-ins only. Anyone already signed in carries on (an Admin can end their sessions
  from Team, as before).
- Lengths, in Settings > Security and sign-in > Wrong codes (Admins): locked address 24 hours by default, or
  "Until an admin unlocks it" (0); banned network address and banned device 24 hours by default, 1 to 720.
- The test that settles the edge: a request and three wrong codes, then the right code on the fifth try, goes
  in and clears both counts; after that, five more tries in a row are allowed again
  (`test_a_right_code_on_the_fifth_try_still_works_and_clears_the_counts`).
- The 5-codes-a-quarter-hour limit per address (003) stays, and so do the network 429 limits. In practice the
  lock now comes first, since a sixth request in a row locks.

**Never banned.** Loopback and every address of this machine are never banned (the database refuses them
too, so this holds whatever the API passes). `VDR_NEVER_BAN` adds more (for example the office's fixed
address). The address and email lock still apply there. **Proxy:** the API takes the client address from
uvicorn (`_ip`), which reads `X-Forwarded-For` only from a proxy on 127.0.0.1 (its default). If a proxy in front sends
no forwarded header, every caller looks like 127.0.0.1 and no network ban ever applies (the email and device
rules still do). Check this when the proxy or TLS setup changes.

**The list of locks and bans.** Settings > Security and sign-in lists every live lock and ban, with what
(address, network address, or browser and its last network address), why, when it ends, and Unlock (address)
or Lift (network, device) for Admins. Members see the list without the buttons. Ended and lifted ones stay
listed for 30 days, with who lifted them. Every lock (`signin.locked`), unlock (`signin.unlocked`) and lift
(`signin.lifted`) is in Change history. On a lock, the person (when the address is invited) and every active
Admin are emailed; on an unlock, the person is emailed. The emails to Admins are not rate-limited: a burst
of wrong codes across many addresses sends one email per lock to each Admin. If that ever gets noisy, send a
digest instead.

**Re-check for risky actions.** Changing someone's role, and unlocking or lifting, need a right emailed code
from within the last 10 minutes; signing in counts. Without one the server answers 428, the app shows "Confirm
it is you" (a code to the person's own address), and then repeats the request once. A wrong code there counts
like a wrong code at sign-in. Changing one's own email and downloading a whole folder do not exist yet;
`security_api.need_fresh()` is the one check to call when they are added.

**Sessions and devices.**
- Every sign-in gets a new session id; the browser's old session, if any, ends at that moment (no session
  fixation).
- Settings > Your account (staff) and Your account (outside people, from the menu under their name) list the
  signed-in devices: browser and system, place, signed in, last active. Each other device has "Sign out this
  device"; "Sign out everywhere" ends every session, this one too. Both are audited.
- New-device email: when someone signs in on a browser that account has not used before, they get "Signed
  in on a new device", with a link to Your account. Not on the very first sign-in of an account.
- More than 3 devices in a day writes `account.many_devices`, once a day, to Change history and to Activity
  in each of the person's rooms (staff only see Activity).
- **Place.** There is no GeoIP database on the server, so "place" is the network address. Setting
  `VDR_GEOIP_DB` to a MaxMind GeoLite2 City file (and installing `maxminddb`) shows "near Dallas" instead.
  GeoLite2 needs a free MaxMind account and its licence.

**Real email** (`backend/dataroom/mailer.py`, `mail_jobs.py`, `db/migrations/054_mail_outbox.sql`, `docs/EMAIL_DNS.md`).
- `VDR_MAIL_MODE=log` is the default: messages are written to the mail log exactly as before, so nothing
  changes on live until Ram sets up a provider.
- `smtp`: every message goes into `mail_outbox` and a `send_mail` job. The body (text and HTML) is encrypted
  with the master key (AES-GCM, bound to the message id), so a sign-in code is never stored in plain form, and
  it is wiped when the message is sent or has failed for good. Codes go first (job priority 10; the rest 100).
  A failed send is tried again after 1, 2, 5, 15, 30, 60 and 120 minutes, then marked failed; a send stuck for
  5 minutes is picked up again by the worker's minute chores. Port 465 uses TLS from the start; any other port
  requires STARTTLS, so a password never goes over a plain connection.
- Every email has a plain text part and an HTML part in Surge colours (inline styles, no images, no
  tracking). The sign-in code email sets the code apart in large type.
- Pool `mail`: no permanent worker, at most 2, 128 MB each. A worker starts when there is mail and leaves
  after a minute idle, so it costs no RAM between emails. The first code after a quiet spell waits for a
  worker to start (measured below). If that is too slow, give the pool one permanent worker (about 84 MB).
- The job kind starts under the real supervisor (`python -m dataroom.jobs`), checked by
  `test_send_mail_runs_under_the_real_supervisor` against a local fake SMTP server.

**Demo accounts.** They sign in with emailed codes as before (no passwords existed). Migrations 053 and 054
only add tables, columns with defaults, and functions; no account changes. Nothing needs seeding.

**Sign-in page look** (Ram, 23 Nov 2026; Figma "Sign-in and security", S1 to S4 and SP1 to SP2;
`design/prototypes/signin-look.html`).
- The photo is on the left half, inset 12 px with 10 px corners, edge to edge vertically. The form is on the
  right half: logo, Sign in, one quiet label per field, one primary button, 320 px wide, about a fifth of the
  way down. "No access? Ask the person who invited you." and the confidentiality line are pinned at the bottom
  of the form side. No SSO button and no demo link: the room is invitation only. Layout taken from Ram's
  reference; nothing else (logo, photo, words, colours) was taken from it.
- **Photo:** "Team in a glass room", generated for Surge with ChatGPT, 23 Nov 2026 (Ram picked 4 of 5).
  Stored as `frontend/public/signin/team-glass-room.webp` (708 x 1062, 70 KB) and `@2x` (1024 x 1536, the full
  source, 112 KB). The source is 1024 px wide, so on a Retina screen at 1440 the 2x is a little soft; ChatGPT
  could not make a sharper one. Shown with cover, centred at 40% from the top so the standing man and the
  windows stay in frame at 1440 and 1280.
- The photo never slows sign-in: it is requested only after the page has loaded and the browser is idle, and
  never under 900 px, then fades in. With no photo set (`PHOTO` in `SignIn.tsx`), the left half is the plain
  navy panel with the Surge mark.
- Under 900 px only the form shows, centred, with 48 px fields. The phone keeps the six code boxes and the
  30-second resend.
- The signed-out card over the app ("Sign in again", keeps your place) stays a card; only the sign-in page
  is split.
- The email step's button is now "Continue", the code step's is "Sign in"; the code step says "Check your
  email" and keeps "If ... has access, a code is on its way", so it still does not reveal who has access.

**Measured** (23 Nov 2026, test database `dataroom_test`, throwaway instance, mail in log mode unless said).
- Sign-in from email to inside, API only (TestClient, start + verify + `/api/me`): median of 5 was 87 ms and
  133 ms in two runs; the first sign-in of a run, 230 and 375 ms.
- In the browser, Chromium on the server (`scripts/check_signin.sh`): Continue to the code step 175 ms at
  1440, 175 ms at 1280, 244 ms on the iPhone layout; code to inside the app 341, 208 and 263 ms. The form is
  ready 257 to 616 ms after the page is asked for, and the photo appears 42 to 188 ms after the form.
- WebKit on the Mac over an ssh tunnel (adds the tunnel's round trips): Continue to code 214 to 840 ms, code to
  inside 802 to 1,189 ms, form ready 1,376 to 1,820 ms, photo about 300 ms after the form.
- SMTP through the real supervisor to a local fake server: a code queued to accepted by SMTP took 1,471 and
  1,587 ms with no mail worker running (it has to start one), and 108 and 184 ms with one already running.
- Browser checks at 1440, 1280 and iPhone 393 x 852: Chromium on the server 21 of 21, WebKit on the Mac 19 of 19:
  photo shown on desktop and never fetched on the phone, the lock list, Unlock asking for a fresh code and then
  unlocking (Chromium; it needs the database to age the session), devices with Sign out everywhere, an outside
  person's Your account, and paused after the sixth try. iPhone SE (375 x 667) and phone landscape scroll to
  the footer. Shots in `design/shots/signin-real/` and `design/shots/signin-look/` (prototype).
- Full suite at commit 7048dbd on `dataroom_test` (lock 1, nice 19): 894 passed, 2 skipped, 0 failed, in
  3,014 s (50 min 14 s). 16 of the 894 are new (`test_signin_protection.py`); `test_api.py`'s first sign-in
  test was changed to the five-tries rule.

## Upload scanner upgrade (23 Nov 2026, branch `scanner`, package U, migration 055)

The full description, the gap list and the hold table are in `docs/SCANNER.md`; freshclam in `docs/FRESHCLAM.md`.

- **Two engines, not one.** ClamAV stays first, over its socket. YARA (yara-python 4.5.4, our own rules in
  `dataroom/rules`, version `2026.11.23-1`) reads the raw bytes again and everything unpacked from them, in the
  document service's sandboxed child only (unpacking is parsing). A YARA hit holds the file like a virus. The
  rules are deliberately few and specific (programs inside documents, EICAR, PDF heap sprays and known exploit
  calls, macro droppers, XLM EXEC, DDE commands, RTF exploits, web shells): a rule that fires on ordinary deal
  documents would train staff to release without reading.
- **Launch is neutralised, not held.** A PDF launch action is removed for outsiders (as before, and now also in
  outlines and `/Next` chains); there is no YARA rule for it. Existing fixtures (`make_pdf(active=True)`) depend
  on this, and the brief says neutralise.
- **Holds that can be released and holds that cannot.** A rule hit, a hidden program, a macro dropper and a
  remote template are judgement calls (a seller's own tool, a test string), so an admin can release them with a
  reason; the file then goes through every check again with only that finding waived. A ClamAV signature, a
  password and a refused type cannot be released: nobody at Surge can judge them better than the engine.
- **The sender is told only what they can fix.** A threat shows to them as "Checking" forever; a wrong type, a
  damaged file or too many pages shows the plain reason, as before.
- **Held bytes are kept as the encrypted upload parts**, not as a stored original, so nothing held can be opened
  through any reader. They go when the file is deleted or after 30 days.
- **Limits are environment settings of the worker, not database settings.** They protect the server's memory
  and time, which the server's operator owns; admins in the app own the policy settings (signature age,
  rescan interval, encrypted files).
- **No pcodedmp, no easygui.** oletools lists both. pcodedmp is GPL-3.0 and olevba only imports it, lazily,
  to compare VBA p-code with the source (stomping); the source is what we read, and every macro is removed from
  what outsiders get anyway. easygui is used only by oletools' desktop tools. `requirements-scan.txt` is
  installed with `--no-deps` so pip does not pull them back.
- **Old formats.** A .doc/.xls/.ppt/.rtf cannot be rewritten here, so an outside editor would get its macros and
  objects; the report says so and asks staff to give View only (left open, see SCANNER.md).

## Dependencies and supply chain (23 Nov 2026, branch `deps`, package D, no migrations)

- Every Python and JavaScript direct dependency is pinned to an exact version; the lock files (`backend/uv.lock`,
  `frontend/package-lock.json`) pin the rest. `backend/requirements.txt` is exported from `uv.lock`, never edited by hand.
- Upgrade rule: any package with a known advisory goes to a fixed version; anything more than one minor
  behind goes up after its changelog is read; patch releases go in with each dependency pass. Majors (React 19,
  TypeScript 7, Vite 7 and 8) wait for a branch of their own, since they change the editor stack or the build.
- pip itself is pinned in `scripts/deploy.sh` (26.3): the venv's own pip comes from `python3.12-venv` (24.0) and
  carried six advisories.
- httpx and lxml are declared runtime dependencies: the API imports both directly (Collabora calls, Office XML,
  PDF edits). Before, they were installed only because the dev group and pikepdf pulled them in.
- pikepdf 10.18 deprecates `Page.images`; `redact.same_size` uses `get_images(recursive=False)`, which is the same
  set (only images the page can draw by name itself).
- The vendored PDF.js is checked byte for byte against Mozilla's release zip (docs/SBOM.md section 5);
  `pdf.sandbox.mjs` stays out, so PDF JavaScript cannot run in the viewer.
- `scripts/audit_deps.sh` is the weekly read-only check; docs/SBOM.md says how to read it. It is not scheduled
  by the branch.
- Tested on the server in a throwaway venv (`/tmp/vdr-deps/venv`) that held only the upgraded packages over the
  live venv's set, which stayed untouched (its `pip freeze` was the same before and after). Full suite at 3b5c156
  on `dataroom_test` (lock 1, nice 19): 894 passed, 2 skipped, 0 failed, in 2,971 s. After the pikepdf change:
  test_copies, test_files_upgrade and test_redact_pdf, 61 passed, with DeprecationWarning from redact made an error.
  With `requirements-ocr.txt` installed as well (OCRmyPDF 17.14.2, which the document service then picks):
  test_convert, test_search, test_textindex, test_analysis and test_leak_paths, 103 passed, 1 skipped. Frontend on the
  server tree: `npm ci`, `tsc --noEmit` clean, `vite build` succeeds, `npm audit` 0. The venv and tree were removed.
- Open: Ubuntu's `python3-pdfminer` 20221105 (used by the apt OCRmyPDF 15) carries CVE-2025-64512 and
  CVE-2025-70559 with no noble fix. Installing `requirements-ocr.txt` in the venv moves OCR to OCRmyPDF 17 with
  pdfminer.six 20260107 and closes both; that is Ram's call, since `deploy.sh` does not install it today.

## Capacity: caches, S3 and the load test (23 Nov 2026, branch `capacity`, package L, migration 059)

The numbers, the capacity model, the growth path and the provider prices are in `docs/CAPACITY.md`.

- **Only originals, the text index and small records last; everything we build is a cache.** Marked copies,
  redactions on main and branch renditions are capped, evicted least recently used, and made again on demand.
  The rows (a copy's code and person, a version's boxes and history) stay for good; only the pages go.
- **Copies are evicted least recently used, copies made from nothing first.** A copy carried from an earlier
  version (a redaction, an edit) cannot be rebuilt pixel for pixel by marking from nothing, so it is evicted
  after the fresh ones (`marked_copy.fresh`). A file's spare goes last, only when it too has been idle: the
  next person to open that file is given the spare's row and code and waits for it to be built, page 1 first.
  Without that, one 550 KB picture per page of every file would last forever and set the storage ratio.
  Branch copies and a copy a next version is being carried from are never evicted.
- **A rebuilt copy is exact only at the same `VDR_MARK_THREADS`.** TrustMark's output measured pixel-identical
  across processes at the same thread count, and off by 1 at 2 against 3 threads. The robust layer still reads
  either way; the dot code for visits before an eviction is trusted only when the rebuilt page's hash matches
  the logged one, otherwise the robust layer names the person (the trace answer lists evicted copies).
- **Redactions on main are derived `file_version` rows, not layers or renditions.** Each new redaction records
  its parent, the recipe (library versions) and the SHA-256 of its clean PDF. Readers are unchanged: a read of a
  dropped version makes it again (`derive.Rebuilding`) and stores it back. The sweep drops a version only after
  making it again in memory and finding it identical, and only under the current recipe. Saving with
  `deterministic_id=True` (redact.py, pipeline.py) is what makes the bytes repeatable.
- **Existing redaction versions are not adopted unless proven.** They were saved with random PDF /IDs, so
  `python -m dataroom.derive adopt` makes each one again and adopts it only if identical; in practice it keeps
  them as they are. That is safe, it just leaves those bytes on disk.
- **No per-visit images.** The legacy `served/` path is gone: a page asked for without a width is drawn at 1224,
  logged as a recipe and pixel hash like every strip, and never kept.
- **Spares retired before anyone was given one are deleted at once** (rows stay).
- **One cache sweep job, its own pool ("cache", one worker).** Proving a redaction means making it again, which
  must not hold up the supervisor or an upload.
- **S3 is the store of record when chosen, the local disk a hot cache.** `VDR_STORE=s3` with any S3-compatible
  bucket (path addressing, SigV4, Content-MD5 on every put, SHA-256 in metadata checked on every fetch).
  Copies, thumbs, upload parts and comparison scratch stay local only (`LOCAL_ONLY`): they are caches or
  in-flight, and a round trip per strip would be the wrong trade. `python -m dataroom.storemove` moves the store
  either way with checksums and a JSONL log.
- **moto stands in for MinIO in the S3 test.** MinIO's community binaries were withdrawn (dl.min.io answers 410
  Gone). moto's server is real HTTP with SigV4 and multipart; a test against Backblaze B2 needs a bucket from Ram.
- **The width ladder and the in-memory page cache are unchanged** (768 to 4864 in steps of 64).
- **Pages composed and strips encoded at once are bounded per API process** (`VDR_PAGE_BUILDS`, default 2,
  each). The load test's first break: with every one of the API's 40 threads composing a page (a few hundred
  MB of arrays at 2560 px), one process reached 3.3 GB and the kernel's OOM killer at 50 readers on 2 cores.
  CPU is the limit anyway, so the others now wait for a turn instead of holding memory.
- **A viewer's page that waits too long for a turn is told to slow down** (`VDR_PAGE_WAIT`, default 8 s:
  429 with Retry-After 2, as the page rate already does; the viewer asks again). Waiting without limit held
  the API's 40 threads, so at 200 readers signing in took 44 s at p50 and opening a room 24 s at p95. With
  the limit, at 200 readers: sign-in p50 0.63 s and p95 1.5 s, opening the report p95 8.4 s. Printing still
  waits its turn.
- **The access rules' helper functions run with the default planner** (059, section 4). search.py turns
  sequential scans, bitmap scans, hash and merge joins off for its statement so the page table is read only
  by key; those settings also reached inside `can_view_file`, `file_scan_held`, `my_line` and the others the
  rules call for every file and page, and made each call 10 to 20 times slower with 2,000 accounts. One
  outside person's search took 11.4 s on an idle server (0.16 s after); under load, 120 people searching
  and asking held all 20 of the API's connections for 50 s at a time and everything else, sign-in included,
  failed with PoolTimeout. The search statement keeps its settings and its plan (tests/test_search.py).
- **Reading the settings again never makes other requests wait** (settings_api.AppConfig). Request threads
  read the cached settings from inside a transaction (`user()` on every request, the page rate, sign-in).
  When the cache expired, one thread took the lock and asked the pool for a second connection, while every
  other thread waited for that lock holding its own: with 10 or more requests at once in a process the pool
  had none left, and the whole process stalled until the 30 s PoolTimeout, then again (the load test's
  statement drop: 10 connections "idle in transaction" after BEGIN for up to 129 s, py-spy showing 10 threads
  in AppConfig.get under user()). Now only the very first read makes others wait; afterwards one thread reads
  again and the others keep the values they have, and `user()` reads the settings before its transaction.
  This is on main and live today; it shows only with many requests at once.
- **`MALLOC_ARENA_MAX=2` for the API is proposed for live** (the load test ran with it): page-sized arrays
  freed by many threads otherwise stay in glibc's per-thread arenas.
