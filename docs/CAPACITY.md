# Capacity: storage, load and growth

Package L, 23 Nov 2026, branch `capacity`. Every number here was measured; where a number is a projection the
formula is given with it. Load numbers come from demo data on a throwaway instance on `dataroom_test`, on the
current server (6 vCPU, 12 GB, shared with other work), never from live. Live was read with catalogue and size
queries only (`scripts/measure_store.py`).

## 1. What the store holds today (live, read-only, 23 Nov 2026)

Total on disk: 464.3 MB in the store and 20.5 MB of database, for 53 files, 96 versions (49 of them uploads)
and 352 current pages. The brief's 493 MB for 76 MB of "originals" counted the redaction versions as originals.

| What | MB | Count | Grows with |
|---|---:|---:|---|
| Marked copies given to people (robust layer, lossless WebP at 1224 px) | 222.3 | 406 pages, 89 copies, 12 people | people x files they open |
| Spare copies (one per published file, so a first opening is instant) | 69.7 | 108 pages | files (pages) |
| Redactions on main, each a whole new version | 90.4 | 36 versions | redactions x file size |
| OCR text sources of those redaction versions | 62.7 | 26 | redactions x file size |
| Branch renditions (drawing and text) | 14.9 | 10 | branches x files |
| Drafts (editing) | 2.8 | 1 | edits in progress |
| Uploaded originals | 0.45 | 49 | files |
| Office originals and outside Office copies | 0.53 | 48 | Office files |
| Thumbnails, firm cards, sheets, text analysis, comparisons, other | 0.5 | 125 | files |
| Database | 20.5 | | visits (page_sent, page_fetch, audit about 1 MB each) |

Why 464 MB for under 1 MB of uploads:

- **A marked page is a picture, a PDF page is mostly text.** Each person gets their own copy of every page they
  open, stored as a lossless 1224 px WebP carrying the robust layer: 547 KB a page on live (722 KB for the
  stress test's chart-heavy pages). A text PDF page is 5 to 150 KB. So every reader adds 4 to 100 times the
  file's size, for every file they open: the people x files term.
- **One spare per published file** adds the same again once per file.
- **Redactions on main saved whole rasterised versions.** One 6-page CIM redacted 32 times is 90 MB of
  versions (2.8 MB each, pages drawn at 200 dpi) and 63 MB of OCR text sources for them.
- The `served/` per-visit images are gone since 13 Nov (recipes and pixel hashes instead); the 64 MB of
  11 and 12 Nov files was outside this count and is Ram's to delete.

## 2. What changed (item 4) and the ratio after

Built on `capacity` (migration 059):

- **Marked copies are a capped cache** (`VDR_COPY_CACHE_GB`, default 20; `VDR_COPY_IDLE`, default 1 day).
  Least recently used first; people's copies before spares; copies marked from nothing before carried ones.
  The row (code, person, version) stays; the pages are built again when next needed, page 1 first.
- **Spares retired before anyone was given them are deleted at once.**
- **Redactions on main are derived versions** (`VDR_REDACTION_CACHE_MB`, default 2048; `VDR_REDACTION_IDLE`,
  default 1 day): the version keeps its row, number, boxes and history; its PDF is dropped when idle, only after
  making it again proved byte-identical, and made again on the next read.
- **No per-visit images**: the legacy page path without a width now logs a recipe and keeps nothing.
- **Branch renditions** were already capped (`VDR_RENDITION_CACHE_MB`, default 10240).
- **S3Store**: originals, clean versions and the text index can live in any S3-compatible bucket with the
  local disk as a hot cache (`VDR_S3_CACHE_GB`, default 20).

What lasts per page of an original, after:

    persistent = original + text index (database rows) + OCR text source (scanned pages only)
    caches     = min(copies, VDR_COPY_CACHE_GB) + min(redactions, VDR_REDACTION_CACHE_MB) + min(renditions, VDR_RENDITION_CACHE_MB)

**The steady-state ratio.** What grows with files is now only the persistent part; what grows with people
times files stops at the caps.

| On live today | Before (all kept for good) | After (persistent) | After (caches, capped) |
|---|---:|---:|---:|
| Uploaded originals, Office originals and outside copies | 1.0 MB | 1.0 MB | |
| Thumbnails, firm cards, sheets, text analysis, other | 0.5 MB | 0.5 MB | |
| OCR text sources of redaction versions | 62.7 MB | 62.7 MB | |
| Drafts | 2.8 MB | 2.8 MB | |
| Marked copies and spares | 292.0 MB | | 292.0 MB (cap 20 GB) |
| Redactions on main | 90.4 MB | | 90.4 MB (cap 2 GB) |
| Branch renditions | 14.9 MB | | 14.9 MB (cap 10 GB) |
| Total | 464.3 MB | 67.0 MB | 397.3 MB |

Live is far below every cap, so nothing is evicted there today; the change is that the 397 MB can no longer
grow without limit. Of the 67 MB that lasts, 63 MB is the OCR text sources of the 32 redaction versions of
one CIM, which stay persistent: a redaction's OCR is not made again on demand (not changed in this package;
making it a derived cache like the redacted PDF is the next step for the store).

Per GB of uploaded originals, what lasts (measured on the stress instance's synthetic PDFs and Office
files: 674 KB uploaded, 681 KB clean versions, 611 KB text analysis, 10 files):

    persistent per GB of originals  = 1 (uploaded) + about 1 (clean PDF or Office conversion) + about 0.9 (text and analysis)
                                    = about 2.9 GB, on small synthetic files
    real PDFs of tens of pages      : the clean version is the file itself and the text is a few percent, so 2 to 2.2 GB

    before: disk = 2.9 x originals + 0.55 MB x pages opened x people + 0.55 MB x pages of every published file
            + (redactions x file size x about 10, rasterised at 200 dpi)
    after:  disk = 2.9 x originals + min(copies, 20 GB) + min(redactions, 2 GB) + min(renditions, 10 GB)

Example: 1,000 files of 20 pages at 200 KB a page (4 GB of originals), 2,000 LPs each opening 10 files. Before:
2,000 x 200 pages x 0.55 MB = 220 GB of marked copies plus 11 GB of spares. After: 12 GB of persistent data
and at most 32 GB of caches. What eviction costs is a rebuild when an evicted copy is next read (section 3).

## 3. Load test

How it was run (`scripts/stress/`, locust 2.47.0): a throwaway instance of the API (2 uvicorn workers), the job
worker and the convert service on `dataroom_test`, seeded by `seed.py` with 21 staff, 2,000 LPs in 40 firms, one
deal room with a 2-page quarterly report, a 12-page CIM, 8 memos and Office and image files (demo data, labelled).
Each process ran in its own transient memory scope (API 4 GB as live, worker 3.5 GB, convert 1.5 GB), all three
pinned to the same 2 cores at nice 19, with locust on a third. The server (6 vCPU, 12 GB) was shared with other
work throughout, so these are lower bounds for a dedicated machine. Generated users and files were logged under
~/Work/capacity-run (users.csv, seed.json per run) and deleted from the server after each run.

A reader signs in, opens the room and the report, and reads it as the viewer does: every strip of each page
at one screen width (1280, 1536, 1920 or 2560 px), the next page fetched ahead, 3 to 8 s on each page, then
5 to 15 s before the next visit. That is a fast reader; a real LP reading a CIM spends far longer per page.

**Readers with a copy already made** (2 cores for the API):

| Readers | Strip p50 | Strip p95 | Strip p99 | Sign-in p50 / p95 | Open report p95 | API CPU | API memory (both workers) | Errors |
|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 1 | 0.27 to 0.38 s | 0.77 s (first strip at 2560: 1.8 s) | | 0.03 s | | 14% of a core | 0.77 GB | none |
| 50 | 1.9 to 3.1 s | 18 to 22 s | about 25 s | 0.24 / 0.54 s | | 188% of 200% | 2.26 GB | none (10 client keep-alive resets) |
| 200, before shedding | 44 to 55 s | 97 s | 98 s | 0.99 / 2.8 s (rooms p95 8.7 s) | 24 s | 186% | 2.41 GB | none |
| 200, with shedding (429) | about 15 s | 23 s | 24 to 26 s | 0.63 / 1.5 s (rooms p95 3.2 s) | 8.4 s | 184% | 2.50 GB | 4 client resets |
| 500, before shedding | 49 s | 78 s | 81 s | 44 / 51 s | | 185% | 2.60 GB | 200 sign-in 401s (a harness artefact: 500 users over 300 seeded accounts) |

With shedding, a strip's time counts the viewer's waits after "slow down", so it is the time the reader
waits for the strip. Throughput at saturation was about 4.5 strips a second on 2 cores, the same with or
without shedding: shedding does not draw pages faster, it keeps sign-in, rooms and opening a file quick
while pages queue.

**The statement drop: 100 LPs who have never opened the report, at once** (the 2,000-LP drop scaled down):

| Measure | Before the two fixes (059 search, settings) | After |
|---|---|---|
| Sign-in p50 / p95 | 7.9 s / 14 s | 0.39 s / 1.4 s |
| Opening the report p50 / p95, errors | 3.5 s / 45 s, 94 of 243 failed (PoolTimeout) | 0.92 s / 1.8 s, none |
| LPs who saw their first page within 6 minutes | 15 of 100 | 17 of 100 |
| First page p50 / p95 | 63 s / 167 s | 140 s / 331 s (more LPs waiting, none failing) |
| Pages marked in the 370 s | 42 (21 copies) | 35 |
| mark_copy queue at its peak | 99 | 98 |
| Worker CPU / memory peak | 162% / 1.6 GB | 129% / 1.8 GB |
| Server errors | 94 opens, 37 strips, 8 page-seen | none (3 client connection resets) |

The strip counts in this scenario are mostly the viewer asking again while its copy is prepared (202). With
2 mark workers sharing the API's 2 cores, marking ran at about 0.1 pages a second: that, not the API, is
the drop's limit.

Every LP in a drop needs their own marked copy, built at 5 to 7 s a page on live (8.4 s here), so the drop is
bounded by mark workers, not by the API:

    time to mark a drop = N people x P pages x t per page / W mark workers
    2,000 LPs x 2 pages x 6 s / 2 workers = 3.3 h on live's settings; 10.8 h at this run's 0.10 pages a second

**Upload storm: 20 staff uploading at once** (3 files each; 110 s of the planned 240 measured, see the report):

| File type | Upload request p50 | Upload to ready p50 |
|---|---:|---:|
| PDF | 0.15 s | 2.5 s (p95 5.1 s) |
| Word | | 20 s |
| PowerPoint | | 22 s (p95 34 s) |
| Excel | | 30 s |
| JPEG / PNG | | 25 s / 20 s |

Worker CPU peaked at 204% (scan, check and convert queued behind one another on 2 cores), convert at 381 MB.
The upload request itself stayed under 0.65 s at p95.

**Search, questions and comments: 96 LPs and 24 staff** (LPs search 3 times as often as they ask, comment or
list threads; staff search across all rooms and answer):

| Request | Before the 059 fix: p50 / p95, errors | After: p50 / p95 / p99, errors |
|---|---|---|
| Sign-in (code request) | 30 s / 60 s, 41 of 120 failed | 0.14 / 0.21 / 0.23 s, none |
| Search, LP (one room) | 55 s / 119 s, 44 of 72 failed | 0.28 / 0.60 / 1.0 s, none (1,100 searches) |
| Search, staff (all rooms) | 51 s / 59 s, 14 of 25 failed | 0.07 / 0.28 / 0.47 s, none |
| Ask a question | 30 s / 55 s, 10 of 20 failed | 0.09 / 0.26 / 0.48 s, none |
| List questions | 30 s / 77 s, 10 of 19 failed | 0.46 / 0.80 / 1.0 s, none |
| Staff answer | 30 s / 57 s, 11 of 16 failed | 0.05 / 0.26 / 0.47 s, none |
| Requests in 150 s | 363 | 2,916 (19.5 a second) |

The failures before were PoolTimeout (section "What broke first", item 3). After the fix the API used 31% of
a core; Postgres peaked at 388% of a core, mostly LP searches (7.4 a second), so search is the next database
limit with 2,000 accounts. LPs' comments on other LPs' questions were refused with 404 (342 of 362), which is
right: a question is visible to its asker and Surge only; the harness picked threads at random.

**Copy rebuild after eviction** (`rebuild_cost.py`; what a reader waits for when their copy was evicted):

| Copy | Pages | First page back | Whole copy | Per page |
|---|---:|---:|---:|---:|
| Quarterly report, three readers | 2 | 8.3 to 9.4 s | 16.1 to 18.0 s | 8.1 to 9.0 s |
| CIM, one reader | 12 | 8.4 s | 101 s | 8.4 s |

Live measured 5 to 7 s a page for the same work. The reader sees "preparing" and gets page 1 first; the
rest follow while they read.

**Redaction on main as a derived version** (12-page CIM, one box on every page): the 271 KB version became a
5.6 MB redacted version. Applying took 1.37 s; the sweep's proof (made again in memory, compared byte for
byte) 1.75 s; reading it after it was dropped (made again and stored back) 1.12 s; identical: yes.

**What broke first, and why**

1. **Memory, at 50 readers, before the fix.** Every one of the API's 40 threads composed a page at once (a few
   hundred MB of arrays at 2560 px each); one process reached 3.3 GB and the kernel's OOM killer stopped the
   instance. Fixed: at most `VDR_PAGE_BUILDS` (2) pages composed and 2 strips encoded at a time per process;
   at 500 readers both workers together then stayed at 2.6 GB.
2. **Threads, at 200 readers.** Page requests waiting for a turn held all 40 threads, so sign-in took 44 s.
   Fixed: a page that waits more than `VDR_PAGE_WAIT` (8 s) is told to slow down (429), as the viewer already
   handles; sign-in p50 is now 0.63 s at 200 readers.
3. **Database connections, at 120 people searching.** Search ran 11.4 s for one outside person even on an
   idle server, because its planner settings reached into the access rules' helpers; 20 searches held both
   workers' 20 connections and everything else failed with PoolTimeout after 30 s. Fixed in 059 (0.16 s).
4. **Database connections again, at 100 people opening a file at once** (the statement drop). Every request
   reads the cached settings from inside its transaction; when the cache expired, one thread held its lock
   waiting for a second connection while every other thread waited for the lock holding one. A process with
   10 or more requests at once stalled until the 30 s PoolTimeout, over and over: 171 of 319 opens failed.
   This is on main and live. Fixed in settings_api.AppConfig: the same drop then had no server errors and
   opening the report took 1.8 s at p95.
5. **CPU for page drawing, from about 50 fast readers on 2 cores.** Not a fault: each strip is drawn for
   one person (their marks), about 1.4 core-seconds a page across the widths readers use. This is the limit
   the model in section 4 is built on.
6. **Mark workers in a statement drop.** Linear in people x pages (formula above).

## 4. Capacity model for the 24 GB, 150 GB NVMe server

Measured inputs (section 3; a contended server, so a dedicated one does at least this):

| Input | Value |
|---|---|
| CPU to draw one page for one person, across the widths readers use | about 1.4 core-seconds (4.5 strips a second on 2 cores, 2 to 4 strips a page) |
| Marking a copy | 5 to 7 s a page per mark worker on live (3 threads each), 8.4 s here |
| API memory, both workers together, at 50 to 500 readers | 2.3 to 2.6 GB (page builds bounded at 2 per process) |
| Job worker tree at its peak (2 mark workers and the others) | 1.7 GB |
| Convert service at its peak (LibreOffice) | 0.4 GB |
| Database growth | about 1 KB per page sent (page_sent, page_fetch, audit); 20.5 MB on live today |

**Readers at once.** Each strip is drawn for one person (their visible line and dot code), so page drawing
scales with readers turning pages, not with readers signed in:

    readers turning pages at once = 0.7 x API cores x t / 1.4
    t = seconds a reader spends on a page (5.5 s in the test; 30 s or more reading a CIM); 0.7 keeps 30% spare

Signed-in readers who are not turning a page cost almost nothing: sign-in, rooms and opening a file stayed
under 1.5 s at p95 with 200 readers on 2 saturated cores, once pages were shed.

**Statement drop.** `hours = N x P x t / W / 3600` with t = 6 s on live's settings; it does not depend on
the API. More mark workers need cores (3 threads each) and 1 GB each.

**Disk.** `free for originals = disk - system - database - caches at their caps - 15% headroom`, then
divide by the persistent ratio (about 2.9 on small files, 2 to 2.2 on real PDFs; section 2).

**The table, for a 24 GB, 150 GB NVMe server:**

| | 6 vCPU | 8 vCPU |
|---|---|---|
| Cores: API / mark workers / everything else (Postgres, scan, convert) | 3 / 2 / 1 | 4 / 3 / 1 |
| Readers turning pages at once, fast (5.5 s a page) | about 8 | about 11 |
| Readers turning pages at once, reading (30 s a page) | about 45 | about 60 |
| LPs signed in at once | several hundred (not the limit) | several hundred |
| Statement drop, 2,000 LPs x 2 pages (6 s a page) | 2 workers: 3.3 h | 3 workers: 2.2 h |
| Statement drop, 2,000 LPs x 12 pages (a CIM) | 2 workers: 20 h | 3 workers: 13 h |
| Memory: Postgres (shared_buffers 2 GB, work memory) | 3 GB | 3 GB |
| Memory: API, 2 workers (MemoryMax) | 4 GB (peak 2.6) | 6 GB, 3 workers |
| Memory: job pools, `VDR_RAM_BUDGET` | 6 GB: marks 2 x 1 GB, scan, check, convert, index, ocr up to 4 x 0.9 GB | 7 GB: marks 3 x 1 GB, the same others |
| Memory: convert (LibreOffice) and clamd | 2 GB | 2 GB |
| Memory: shared page cache in /dev/shm | 0.4 GB | 0.6 GB |
| Memory: system and file cache | the rest, about 8 GB | about 5 GB |
| Disk: system, app, logs | 15 GB | 15 GB |
| Disk: database | 10 GB (about 10 million pages sent) | 10 GB |
| Disk: caches at their caps (copies 20, redactions 2, renditions 10) | 32 GB | 32 GB |
| Disk: headroom 15% | 22 GB | 22 GB |
| Disk: left for persistent data | 71 GB | 71 GB |
| GB of originals, after this package (ratio 2.2 to 2.9) | 24 to 32 GB | 24 to 32 GB |
| GB of originals at today's ratio (everything kept; 6.5 as the brief counted, and growing with readers) | under 16 GB ((150 - 15 - 10 - 22) / 6.5), and less with every reader | the same |
| GB of originals with S3 as the store (section 6) | the bucket's size; the local disk keeps 20 GB of hot cache instead | the same |

The 2-mark-worker figures assume live's 6 s a page; this run measured 0.10 pages a second for 2 workers
sharing 2 cores with the API, which would make the 2-page drop 11 h. Two ways to shorten a drop, not built
here: mark the LPs' copies before the statement goes out (the drop is known in advance), or make spares for
a group instead of one per file.

The job-pool memory budget on 24 GB: `VDR_RAM_BUDGET` = 6144 on 6 vCPU (7168 on 8) and
`VDR_POOLS="marks=2:2"` (3:3 on 8 vCPU), set with the cores above; the pools' own caps (jobs.py) are unchanged.

## 5. Growth path

1. **More local disk** (a bigger NVMe or an attached volume) while originals stay under about half the disk.
   Nothing changes in the app; caches stay at their caps.
2. **S3 for the store of record** (section 6). The local disk then holds only caches with caps, so the server's
   disk no longer limits how many files Surge keeps. Readers are served from the local caches; only a cache
   miss on an original or a clean version goes to the bucket (17 ms for 1 MB, 455 ms for 100 MB against a
   local S3 server; add the provider's round trip).
3. **A second app node** when page drawing needs more than one server's cores (section 4: about 2.7
   readers turning pages at once per core at 5.5 s a page, 15 at 30 s). Both nodes read the same bucket and the same Postgres; each keeps its own
   copy cache (a reader's strips must land on one node: sticky sessions by cookie at the proxy). The job
   workers run on either node; the queue is already in Postgres with `skip locked`.
4. **A separate Postgres** when the database's working set no longer fits beside the app (page_sent,
   page_fetch and audit grow with visits, about 1 KB a page sent), or for a managed standby and point-in-time
   recovery.

## 6. When Surge wants more storage, step by step

The data room stores every byte encrypted before it leaves the app (per-file AES-GCM keys wrapped by the master
key), so any of these providers only ever holds ciphertext. Prices are list prices as read on 23 Nov 2026,
excluding VAT.

| Provider | Storage, per TB per month | Download (egress) | Minimums | Price page |
|---|---|---|---|---|
| Backblaze B2 | $6.95 | free up to 3x what is stored, then $0.01/GB | no minimum size or duration; first 10 GB free | https://www.backblaze.com/cloud-storage/pricing |
| Wasabi (pay as you go) | $7.99 | no egress or API fees | 90-day minimum storage duration; billed for at least 1 TB | https://wasabi.com/pricing |
| Cloudflare R2 (Standard) | $15.00 ($0.015/GB) | free | none for Standard; requests $4.50 per million writes, $0.36 per million reads | https://developers.cloudflare.com/r2/pricing/ |
| Hetzner Object Storage | EUR 6.49 base includes 1 TB and 1 TB egress; beyond that about EUR 6.47 per TB (EUR 0.0087 per TB-hour) | 1 TB included; beyond that billed per TB | 64 KB minimum object size | https://www.hetzner.com/storage/object-storage/ |
| Contabo Object Storage | from EUR 2.49 a month (tier size not stated on the page) | free and unlimited | existing Contabo customers only | https://contabo.com/en/object-storage/ |

Hetzner Storage Box (EUR 2.03 to 3.20 per TB, https://www.hetzner.com/storage/storage-box/) is cheaper still but
is not S3; it would only suit backups, not the store.

Steps (each is reversible with `storemove to-local`):

1. **Choose a provider and a region near the server.** For a server in Europe, Hetzner or Backblaze's EU
   region; in the US, Backblaze or Wasabi. Egress matters little here: only originals, clean versions and the
   text index go to the bucket, and readers are served from the local copies and the hot cache.
2. **Create a private bucket and a key limited to that bucket** (read, write, list, delete on it only). Turn on
   the provider's object versioning or lifecycle "keep deleted for 30 days" if offered, as a second line of
   defence against a mistaken delete.
3. **Give us the endpoint, region, bucket and key.** They go in the server's `.env` (never in git):
   `VDR_S3_ENDPOINT`, `VDR_S3_REGION`, `VDR_S3_BUCKET`, `VDR_S3_KEY_ID`, `VDR_S3_SECRET`, optionally
   `VDR_S3_PREFIX`, and `VDR_S3_CACHE_GB` for the local hot cache (default 20).
4. **We copy the store up with checksums, while the room stays open:**
   `python -m dataroom.storemove to-s3 --verify` uploads every key that belongs in the bucket, checks each
   object's MD5 on upload and SHA-256 on read-back, and logs every key to `storemove-*.jsonl`. Local files move
   into the hot cache, so nothing is fetched again at once.
5. **Switch:** `VDR_STORE=s3` and restart the API and the worker. Run `python -m dataroom.storemove verify`
   once more. From then on the local disk holds only caches (copies, thumbnails, upload parts, the hot cache),
   which have caps, so the disk stops growing with files.
6. **Back out at any time:** `python -m dataroom.storemove to-local`, set `VDR_STORE=local`, restart.

## 7. ShareFile, for comparison

ShareFile (Progress) list prices, read 23 Nov 2026 at https://www.sharefile.com/pricing. Each plan shows two
per-user prices (the page's monthly and annual billing; the lower is the annual):

| Plan | Per user per month | Minimum | Storage included |
|---|---|---|---|
| Advanced | $16.50 to $18.15 | 3 users | 3 TB base (1 TB per licence, pooled) |
| Premium | $26.00 to $28.59 | 3 users | 3 TB base |
| Enterprise | $35.00 to $42.00 | 3 users | 3 TB base |
| Virtual Data Room | $69.30 to $77.00 | 5 users | 1 GB per licence, minimum 5 licences |

Storage is not unlimited on any plan; more is sold as 3 TB add-on packs. On the VDR plan, 5 licences cost
$346.50 to $385.00 a month and include 5 GB. Our marginal storage cost on Backblaze B2 is $6.95 per TB per month,
about $0.007 per GB, and outside people do not need a licence.
