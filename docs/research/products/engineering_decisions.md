# Engineering decisions behind file-sharing and document products

Prepared 2026-11-12 for the surge-dataroom project (FastAPI, Postgres with row-level security, encrypted object store, per-viewer watermarked page images, Collabora Online for Office files, PDF.js for PDF viewing).

## How to read this report

- Code citations are `key/path:line`, read in shallow clones made on 2026-11-12. The key is the repository in the source key table, and the path is relative to that repository's root. Where a repository has an inner directory with the same name (seahub and mayan-edms), the citation repeats the name, for example `seahub/seahub/thumbnail/utils.py` or `mayan/mayan/mayan/apps/cabinets/models.py`. GitHub permalinks follow the pattern `https://github.com/<owner>/<repo>/blob/<commit>/<path>#L<line>`.
- **[V]** means I read the code or fetched the page myself.
- **[A]** means a research sub-agent fetched the page and reported it. Web pages were read through a summarising fetch, so the wording is a paraphrase. I spot-checked a few [A] items (noted), but not all of them. Check the page before quoting it.
- **(inferred)** means my reasoning, not a stated fact.
- No quotations are used. Everything is paraphrased.
- Where sources conflict, the conflict is stated, not resolved by guessing.

### Source key

| Key | Repository | Commit | Licence (as read) |
|---|---|---|---|
| papermark | https://github.com/mfts/papermark | ed19717ec02a1ac79aecf5569159aa9d2d869312 | AGPLv3 for most files. Directories `ee/` and `app/(ee)/` are under a commercial licence (LICENSE:1-7) [V] |
| nextcloud | https://github.com/nextcloud/server | d04a299b92c744b6a22255f01032fa755208bef0 | AGPLv3 (COPYING:1) [V] |
| seafile | https://github.com/haiwen/seafile | af6539cebf8484fcd07a4cab7ddfdfc425034a76 | GPLv2 with OpenSSL linking exception (LICENSE.txt:1-2) [V] |
| seahub | https://github.com/haiwen/seahub | 56d9f7f17476f215062eafa18e64835fa201311e | Apache-2.0 (LICENSE.txt:3) [V] |
| stirling | https://github.com/Stirling-Tools/Stirling-PDF | 01da4d96a0a250d3bab0417de0ea9b1f2147fc1b | MIT for the root LICENSE (Copyright 2025 Stirling PDF Inc.) [V]. Some directories are carved out (see section 1.4) [A] |
| libreoffice | https://github.com/LibreOffice/core | 870b5ba476f2ca504a2b81cf4812421ca2069d13 | MPL-2.0 (COPYING.MPL:1) with LGPL (COPYING.LGPL) also present [V] |
| mayan | https://github.com/mayan-edms/mayan-edms | 8da13ee7e49fa23d24ab49906bf9cf6bfe3f44e9 | Apache-2.0 (LICENSE:3) [V] |
| paperless | https://github.com/paperless-ngx/paperless-ngx | a1d76f3a19c9bf7067491de6f0a12672676ae9f1 | GPLv3 (LICENSE) [V] |

Local checkouts used for the reading (temporary, outside the output folder): the session scratchpad under `src/`. The LibreOffice checkout is a sparse checkout, so it contains only the directories I asked for. That limits what I could check (section 3).

---

## 0. Summary

- Papermark keeps a folder's `parentId` as the source of truth, stores a materialized `path` as a derived value, and copies a parent's grant rows onto a new child at creation time. It does not compute inheritance on every read.
- Nextcloud forbids sharing a folder that already contains received shares, and it says why (tracking inherited access is costly). Its preview cache is keyed by file id and deleted on write.
- Seafile keys thumbnails by a hash of repo id and path, and checks file mtime before reusing one.
- Mayan puts only the root cabinet on an ACL and delegates everything below it. Paperless-ngx and Mayan both separate search into a pluggable engine.
- Dropbox moved from per-format services to one shared rendering platform, and it generates previews on demand where it can. Notion keeps a separate parent pointer used only for permission checks, because the content tree can be ambiguous.
- Google Drive's model is "expansive by default": a child cannot be narrower than its parent, except through an explicit folder-only "limited access" setting. Box and Figma follow the same expansive-only pattern.
- In-place PDF text editing with true paragraph reflow is not something I could verify in any open-source tool. The commercial SDKs edit content boxes and try to keep the original layout. The reliable route to reflow is conversion to an editable office format.
- Postgres ltree labels cannot contain spaces and are limited in count and length, so use folder ids as labels. The row-level security docs say that policies evaluated per row are fastest and that sub-selects add cost, so keep the policy to an indexed check.

---

## 1. Open-source code

### 1.1 Papermark (dataroom feature, viewer, watermarking, analytics)

**Folders and placement.**
- `DataroomFolder` stores `path` ("the materialized path ... starts always with /"), `parentId` (adjacency), and `dataroomId`. It has a unique key on (dataroomId, path) and an index on parentId (papermark/prisma/schema/dataroom.prisma:262-285) [V].
- A `Document` belongs to a team, with an optional team-level `folderId` (papermark/prisma/schema/document.prisma:27-28, 99-119) [V]. Placement inside a dataroom is a separate join row, `DataroomDocument`, which has its own `folderId` (dataroom.prisma:230-260) [V]. A document can be in several datarooms (document.prisma:30 says "Datarooms associated with this document") [V]. The dataroom-scoped folder and placement model is therefore a different tree from the team folder tree.
- Versions are `DocumentVersion` rows with `isPrimary`, and pages are `DocumentPage` rows keyed by (pageNumber, versionId) (document.prisma:47-92) [V].

**Permissions storage.**
- No ACL column sits on a folder or a document. Grants are rows in `ViewerGroupAccessControls` and `PermissionGroupAccessControls`, keyed by (groupId, itemId), with `itemType` set to DATAROOM_DOCUMENT or DATAROOM_FOLDER and the flags `canView`, `canDownload`, and (permission groups only) `canDownloadOriginal` (dataroom.prisma:369-392 and 408-441) [V].
- "Not visible" is represented by the absence of a row. The HIDDEN root-item setting produces no row at all (papermark/lib/dataroom/root-item-access.ts:4-7, 17-18) [V].

**Inheritance.**
- It is copied on create, not computed on read. When a folder is created under `INHERIT_FROM_PARENT`, the server reads the parent folder's grant rows and inserts copies for the new folder (papermark/pages/api/teams/[teamId]/datarooms/[id]/folders/index.ts:117-141 for viewer groups, and 175-200 for permission groups) [V].
- A root-level item has no parent, so the dataroom's `RootItemAccess` setting decides: VIEW_ONLY, VIEW_AND_DOWNLOAD, or HIDDEN (root-item-access.ts:9-24; dataroom.prisma:66-70, 400-406) [V].
- Dataroom defaults are `defaultPermissionStrategy` and `defaultGroupPermissionStrategy`, both defaulting to INHERIT_FROM_PARENT, with ASK_EVERY_TIME and HIDDEN_BY_DEFAULT as the other options (dataroom.prisma:56, 64, 394-398) [V].
- Navigation visibility is a separate step. For a group link, the viewer path loads the grant rows, adds every ancestor folder with `getAllParentFolderIds` so the tree renders, then filters documents by id (papermark/lib/api/links/link-data.ts:190-228, with the helper at :134) [V].
- The ancestor set is a single recursive CTE. It starts from the visible folders and from the folders of visible documents, walks `parentId` with `UNION`, and is constrained to one dataroomId (papermark/lib/dataroom/permissions-sql.ts:137-138, 168-197) [V].
- Changing one item's view or download flag updates ancestors (forced visible when view is turned on, recomputed from remaining children when view is turned off), per the design comment in papermark/lib/dataroom/permissions-tree.ts:75-81 [V].

**Stale `path` (a decision Papermark had to fix).**
- `build-folder-hierarchy.ts` says the materialized `path` "can become stale after renames/moves", so download structure is built from `parentId` instead (papermark/lib/dataroom/build-folder-hierarchy.ts:12-14) [V].
- It also says to use parentId traversal "instead of path startsWith queries" (build-folder-hierarchy.ts:57-63) [V]. So the materialized path is a derived cache in practice, and the adjacency list is the truth.

**Watermarking (two layers).**
- On screen: an SVG overlay drawn over the rendered page. The text is a template filled with viewer data (components/view/watermark-svg.tsx:1-37) [V]. `ViewerData` carries email, date, IP address, link and time (papermark/lib/utils/watermark-pdf.ts:32-38) [V].
- On download: the server rewrites the PDF and writes the text into the page content stream. The code comment says there is no separate annotation or optional-content layer to remove (watermark-pdf.ts:209-212) [V]. The endpoint is pages/api/mupdf/annotate-document.ts, which restricts fetches to an HTTPS allow-list of distribution hosts (:15-57) and allows a 300-second run (:10-13) [V].
- The download is meant to match the preview. The comment at watermark-pdf.ts:166-170 says so explicitly [V].
- Non-WinAnsi characters are replaced with ASCII equivalents, because the watermark uses standard Helvetica (watermark-pdf.ts:40-43, 91-95) [V].
- The watermark config is stored as JSON on the link (papermark/prisma/schema/link.prisma:49) [V].

**Thumbnails and page images.**
- Pages are created per version. `convert-page.ts` looks up (pageNumber, versionId) and creates a `DocumentPage` only if none exists (papermark/pages/api/mupdf/convert-page.ts:329-355) [V].
- The conversion job sets `numPages`, `hasPages` and `isPrimary` on the new version and clears `isPrimary` on the others (papermark/lib/trigger/convert-pdf-direct.ts:317, 326) [V].
- A new upload creates a new `DocumentVersion`, sets it as primary, and clears the flag on the other versions (papermark/pages/api/teams/[teamId]/documents/[id]/versions/index.ts:157-173) [V]. So invalidation is by new row, not by overwriting files.
- The thumbnail endpoint takes documentId, pageNumber and versionNumber, and returns a URL. It is rate-limited to 150 requests per minute per user (papermark/pages/api/jobs/get-thumbnail.ts:26, 33-50) [V]. (inferred: thumbnails are the per-page images of one version.)

**Search.**
- Dataroom search is Prisma `contains` with `mode: "insensitive"` on document names and folder names (papermark/pages/api/teams/[teamId]/datarooms/[id]/search.ts:73-82, 117-124) [V]. That is a substring match on names, not on content.
- The schema has a `(teamId, name)` index for name search (document.prisma:43) [V]. I found no full-text index in the schema.

**Analytics.** `View` and `Viewer` are first-class models (papermark/prisma/schema/schema.prisma:124, 193) [V]. I did not trace the analytics pipeline further.

**Licence.** AGPLv3 for most content, with the `ee/` and `app/(ee)/` directories under a commercial licence (papermark/LICENSE:1-7) [V].

### 1.2 Nextcloud (folder sharing, inherited access, previews, search)

**Storage.**
- The file cache row mapping includes `path_hash` and `parent` (nextcloud/lib/private/Files/Cache/Cache.php:169-172) [V]. Lookups by path use an md5 of the path (Cache.php:495) [V]. A move rewrites `path_hash` and `parent` (Cache.php:855-857) [V].
- Subtree queries use a LIKE on the path prefix (Cache.php:897) [V].

**Sharing model (a decision with a stated reason).**
- Nextcloud uses a flat model. A folder that contains a received share cannot itself be shared. The code throws an error with a comment saying that allowing it would require tracking inherited access, which "adds complexity and hurts performance/scalability" (nextcloud/lib/private/Share20/Manager.php:495-508, comment at :501-504) [V].
- Recipients see a shared tree through a mount. `getMountsForUser` returns the mounts derived from the super shares for a user (nextcloud/apps/files_sharing/lib/MountProvider.php:48-50) [V]. (inferred: children of a shared folder are reached through the mounted root, so they need no per-child grant row. I did not trace the full read path.)
- Link shares lose create and update permissions for folders when public upload is disabled (Manager.php:1574-1577) [V].

**Thumbnails and previews.**
- Previews are rows in a preview table keyed by file id. `Generator::getPreview` looks up cached previews by file id before generating (nextcloud/lib/private/Preview/Generator.php:64-99, 119) [V].
- If there are no previews, Generator can migrate old previews on demand (Generator.php:121-123) [V].
- Invalidation is on write. `Watcher::postWrite` deletes all previews for the node, removing both the stored object and the row (nextcloud/lib/private/Preview/Watcher.php:37-38, 41-66) [V]. The same delete runs on version rollback (Watcher.php:68-70) [V].

**Search.**
- File search maps name, mimetype and path to LIKE comparisons, and name search uses `%term%` (nextcloud/apps/files/lib/Search/FilesSearchProvider.php:151-158) [V].
- I did not find content (full-text) search in this core checkout. (inferred: content search is provided by apps, which I did not read.)

**Licence.** AGPLv3 (nextcloud/COPYING:1) [V].

### 1.3 Seafile (folder model, thumbnails, search)

**Storage model.**
- Directories are `SeafDir` objects holding an entries list and a directory id (seafile/common/fs-mgr.h:80-87) [V]. Accessors are `seaf_fs_manager_get_seafdir` (fs-mgr.c:1775) and `seaf_fs_manager_get_seafdir_sorted` (fs-mgr.c:1837) [V].
- The developer manual describes Seafile as similar to Git, built from repos, commits, FS objects and blocks [A, search snippet from manual.seafile.com/develop/data_model/]. (inferred: because objects are content-addressed, a directory's id changes when anything under it changes, which gives a natural cache key.)

**Folder permissions.** I found references to folder-level permission in seahub/seahub/share/views.py and seahub/seahub/share/utils.py, but I did not trace them to a data model. I have no verified statement about how folder permissions are inherited. This is an open gap.

**Thumbnails.**
- The thumbnail key is `md5_` plus MD5 of (repo_id + path) (seahub/seahub/thumbnail/utils.py:164-168) [V]. Files are stored under `THUMBNAIL_ROOT/<size>/` (utils.py:232-247) [V].
- Freshness is checked against the source file's mtime. If the cached file's mtime is at least the source mtime, it is reused. Otherwise it is deleted and regenerated (utils.py:249-260) [V].
- After an image rotation, the code removes thumbnails explicitly by path (seahub/seahub/api2/endpoints/repos.py:709-710; `remove_thumbnail_by_path` at utils.py:562-568) [V].
- (inferred) A path-keyed cache means a rename creates a new key and can orphan the old thumbnail files. I did not verify how rename is handled.

**Search.** Full-text search is delegated to a `seafes` module (seahub/seahub/search/utils.py:47) [V]. That module is not in this repository, so I did not verify its engine. The Seafile help template is named `full_text_file_search` (seahub/seahub/help/urls.py:16) [V], but I did not read its content.

**Licence.** Server core: GPLv2 with OpenSSL linking exception (seafile/LICENSE.txt:1-2) [V]. Seahub: Apache-2.0 (seahub/LICENSE.txt:3) [V].

### 1.4 Stirling-PDF (PDF toolkit, text editor, Office conversion)

Stirling-PDF is a PDF tool rather than a document store, so the folder, inheritance, thumbnail and search questions do not apply. The relevant parts are for section 3.

- The docs manifest lists "PDF Text Editor" as Alpha, described as "Edit text and images in the browser" (stirling/frontend/src/editor/core/generated/docsManifest.json:943) [V].
- The editor lives in `frontend/src/editor/core/tools/pdfTextEditor/`, with `PdfTextEditor.tsx` (859 lines), plus `commands/`, `model/`, `pdfium/` and `util/` directories [V, listing and line count].
- Office conversion uses LibreOffice filters. The Java paths below are under `stirling/app/core/src/main/java/stirling/software/SPDF/controller/api/converters/`. `impress_pdf_import` is used for presentation output (ConvertPDFToOffice.java:79), and `writer_pdf_import` for DOC, DOCX and ODT (ConvertPDFToOffice.java:136, 163) [V].
- The string `draw_pdf_import` appears only in the test suite, as the filter argument to `processPdfToOfficeFormat` (stirling/app/common/src/test/java/stirling/software/common/util/PDFToFileTest.java:141, 461, 533) [V].
- The research sub-agent reports the editor groups edits by paragraph, uses a device font of the same family or a Helvetica variant when a subset-embedded font lacks the needed glyphs (`util/fontCapability.ts:99-110`), and runs OCR through the existing endpoint before editing scans [A]. I did not re-read those files.
- Licence: the root LICENSE is MIT (Copyright 2025 Stirling PDF Inc.) [V]. The sub-agent reports carve-outs for `app/proprietary/`, `app/saas/`, `engine/`, and some frontend directories with their own licence [A]. I did not verify the carve-outs.

### 1.5 LibreOffice (PDF import into Draw)

- The PDF import filter is registered as `pdf_Import` in the build list (libreoffice/filter/Configuration_filter.mk:926) [V].
- The Draw PDF export filter is present as `draw_pdf_Export.xcu` (libreoffice/filter/source/config/fragments/filters/draw_pdf_Export.xcu) [V].
- The string `draw_pdf_import` does not occur in the sparse checkout I searched (filter/ and sd/source/filter, case-insensitive) [V]. So I could not confirm the Draw-specific import filter name, or whether it creates one text box per line, from source. The sparse checkout may exclude the code that does this (inferred).
- The PDF filter component is in filter/source/pdf/ (pdffilter.cxx, pdfexport.cxx and related files) [V, listing].
- Community answers (search snippets) say Draw imports a PDF as drawing shapes with short text labels, not as a text flow, and that paragraph edits disturb wrapping [A, snippet only].
- Licence: MPL-2.0 (COPYING.MPL:1) [V].

### 1.6 Mayan EDMS (cabinets, versions, previews, search)

**Folders (cabinets).**
- A `Cabinet` is an MPTT tree node with a `TreeForeignKey` to its parent, a label, and a many-to-many set of documents (mayan/mayan/apps/cabinets/models.py:6-7, 22-40) [V].
- Siblings must have unique labels under the same parent (models.py:45-48) [V]. MPTT ordering is by label (models.py:42-43) [V].

**Inheritance (a decision stated in the class docstring).**
- Only the top-level cabinet can have an ACL. The docstring says child cabinet access is delegated to the corresponding root cabinet (models.py:23-27) [V]. That is the root-only ACL model. It means a child cannot be narrower than its root (inferred from the delegation rule).

**Versions and previews.**
- Each document version has a cache partition. Its cache UUID is built from the document UUID and the version's primary key (mayan/mayan/apps/documents/models/document_version_models.py:380-383) [V]. A new version therefore gets a new cache key (inferred).
- Deleting a version deletes its pages and its cache partition (document_version_models.py:122-126) [V].

**Search.** Search backends are pluggable. The repository includes a Whoosh backend (mayan/mayan/apps/dynamic_search/backends/whoosh.py) and an Elasticsearch backend (backends/elasticsearch.py:24) [V].

**Licence.** Apache-2.0 (mayan/LICENSE:3) [V].

### 1.7 Paperless-ngx (versions, thumbnails, search)

**Versions.** A document version is a row with a `root_document` foreign key and a `version_index`, with a uniqueness constraint on (root_document, version_index) (paperless/src/documents/models.py:375-412) [V]. I did not trace a folder tree in the model code I read.

**Thumbnails.**
- Thumbnails are encoded as WebP (paperless/src/documents/parsers.py:131) and rendered from PDFs with a computed DPI (parsers.py:171, 200) [V].
- A default thumbnail is used when rendering fails (parsers.py:71-75, 228-253) [V].
- The thumbnail endpoint sends ETag and Last-Modified headers derived from the thumbnail file's mtime (paperless/src/documents/conditionals.py:120-152) [V], with a per-document cache key (paperless/src/documents/caching.py:308) [V]. (inferred: regenerating a thumbnail changes its mtime, which invalidates the browser copy.)

**Search.** The search package uses a Tantivy backend (paperless/src/documents/search/__init__.py:4; `_backend.py`) [V]. The field registry still imports a `whoosh_compat` module (paperless/src/documents/search/_registry.py:6-7) [V], which suggests a compatibility layer from an earlier Whoosh index (inferred).

**Licence.** GPLv3 (paperless/LICENSE) [V].

### 1.8 Cross-project comparison

| Project | Folder truth | Inheritance | Thumbnail or preview key | Invalidation | Search | Licence |
|---|---|---|---|---|---|---|
| Papermark | `parentId`, `path` is derived | copied grant rows at create time, plus explicit ancestor expansion on read | per page per version row | new version row, `isPrimary` flip | ILIKE on names | AGPLv3 plus commercial `ee/` |
| Nextcloud | `parent` file id, `path_hash` | flat sharing, mounts for recipients | file id | delete on write | LIKE on name, path, mimetype | AGPLv3 |
| Seafile | content-addressed `SeafDir` objects | not traced | md5(repo_id + path) | mtime compare, explicit delete | external `seafes` module | GPLv2 with OpenSSL exception (server); Apache-2.0 (seahub) |
| Mayan | MPTT tree (cabinets) | root-only ACL, children delegate | per version cache UUID | new version gets new partition | pluggable (Whoosh, Elasticsearch) | Apache-2.0 |
| Paperless-ngx | version rows with `root_document` | not traced | per document thumbnail file | file mtime, ETag | Tantivy | GPLv3 |
| Stirling-PDF | not a document store | not applicable | not applicable | not applicable | not applicable | MIT (core) |
| LibreOffice | not a document store | not applicable | not applicable | not applicable | not applicable | MPL-2.0 |

---

## 2. Engineering blogs and official docs

Decisions and reasons are paraphrased. Each item says whether I checked it [V] or a sub-agent fetched it [A].

### 2.1 Dropbox

- **Riviera (content processing platform)** [A, fetched] (https://dropbox.tech/infrastructure/how-our-universal-content-processing-platform-riviera-evolved-for-ai-and-beyond). One platform generates previews for more than 300 formats, including thumbnails, full previews, extracted text and streaming manifests. A shared thumbnail is generated once and reused by several consumers. The reason given is avoiding duplicated per-format logic and version drift, and separating request coordination from worker execution. A plugin model lets teams add formats without changing the core. The post does not state whether previews are precomputed or on demand, the cache lifetime, or how new versions are handled.
- **Document preview viewer (2017)** [A] (https://dropbox.tech/tech/2017/12/improving-document-preview-performance/). Every document is converted to PDF. A modified PDFium renders each page to PNG and also extracts the page count, dimensions, positioned text and links. Results are cached. The browser builds a skeleton from metadata and fetches pages and text as the user scrolls. The reasons given are security (the renderer runs in a restricted sandbox because PDF exploits are common), speed (fewer pages sent to the browser), render quality (PDFium handled unusual files better than PDF.js), and separating the renderer from the viewer. Cache duration and versioning are not stated.
- **Predictive pre-rendering (Cannes)** [A] (https://dropbox.tech/machine-learning/cannes--how-ml-saves-us--1-7m-a-year-on-document-previews). Previews are pre-generated only for files predicted to be opened within 60 days, and others are generated when opened. The reason is that pre-generating large files costs CPU and storage. The post labels its savings figure as an estimate. A wrong rejection makes the user wait, so the model was tuned against that guardrail.
- **Search previews (Dash)** [A] (https://dropbox.tech/infrastructure/multimedia-search-dropbox-dash-evolution). Previews are generated at query time, not at ingestion, because queries are far rarer than ingestion. Previews are cached for up to 30 days in several resolutions. (The 30-day figure comes from the sub-agent's reading of the post. I did not re-check it.)
- **Nucleus (sync engine)** [A] (https://dropbox.tech/infrastructure/rewriting-the-heart-of-our-sync-engine, March 2020). Nucleus replaced the desktop sync engine and is written in Rust. The stated reasons are that the old data model was built without sharing and had no stable file identifier across moves, and that incremental fixes had stopped giving gains. The design runs most logic on one deterministic thread, offloads I/O, and uses seeded simulation tests. Shared folders and files get globally unique identifiers, and moves are atomic regardless of subtree size.
- **Restricted subfolders** [A] (https://dropbox.tech/developers/implementing-restricted-access-with-nested-permissions-and-folders, December 2019). An admin can create a subfolder inside a team folder with narrower membership than its parent. Breaking inheritance removes the inherited members, and restoring it brings them back. Folders with 100 or more members cannot have inherited members removed. The stated reason is keeping a confidential subset inside the client's own folder hierarchy. (inferred: this is an explicit break-then-add model, not a deny rule.)

### 2.2 Notion (block-level permissions)

- **Permission model** [V, spot-checked] (https://www.notion.com/blog/data-model-behind-notion). A block inherits its access from the blocks above it in the tree. Each block also stores a parent pointer that the post says is used only for permission checks. The reasons given: a block can appear in more than one content array, which makes its inheritance source ambiguous and unacceptable for access control, and searching every content array for ancestors would be slow, especially on the client.
- **Data lake** [A] (https://www.notion.com/blog/building-and-scaling-notions-data-lake, July 2024). Permissions are not stored as a Postgres column. They are computed by walking each block's ancestors, and this runs in the denormalisation step. The team built the lake because rebuilding these permissions in a warehouse was too slow at their block count.

### 2.3 Google Drive

- **Shared drives** [A] (https://developers.google.com/workspace/drive/api/guides/about-shareddrives and https://support.google.com/a/users/answer/12380484?hl=en). Inherited permissions are "strictly expansive": access can be widened on specific items but not narrowed down the tree. Each file in a shared drive has exactly one parent. Removing a member also removes their direct shares. Moving a file keeps its direct shares but drops permissions inherited from its old folder.
- **Limited access** [A] (https://support.google.com/drive/answer/14254362 and https://developers.google.com/workspace/drive/api/guides/limited-expansive-access). Limited access is a folder-only setting. Only people listed on the folder can open it, and others who inherit access can see it but not open it. The API marks this with an `inheritedPermissionsDisabled` flag. Users with metadata-only access can get the folder but get an empty child list.
- **2021 link-sharing change** [V, spot-checked] (https://workspaceupdates.googleblog.com/2021/06/drive-file-link-updates.html). Files shared by link, to a whole domain or to anyone, where discovery is off, now need a resource key in the link for people who have not opened the file and lack direct access. The announcement is dated June 23, 2021. Enforcement was from September 13, 2021. The stated reason is security. **Correction to the premise**: the 2021 change did not make links restricted by default, and the sub-agent did not find such a change. The related admin feature that limits link sharing to target audiences went generally available in February 2021 (snippet only).
- **Later change (2025)** [A] (https://workspaceupdates.googleblog.com/2025/09/upcoming-change-to-drive-sharing.html). From September 22, 2025, restricted access can no longer be set on individual items inside a shared folder. Limited access is managed only at the folder level. The stated reason is consistency.

### 2.4 Box (waterfall permissions)

- **Permission flow** [A] (https://support.box.com/hc/en-us/articles/360043697254-Understanding-Folder-Permissions). Access flows down. An invite on a folder covers the folder and everything in it. An invite on a subfolder covers only that subfolder and its contents. A child cannot be set below its parent's role without changing the parent. A child can be set higher by inviting the subfolder at the higher role first, then the parent at the lower role.
- **Reason** [A]. The article gives none.
- **Depth limit** [A]. No limit found in the official pages reviewed. Community posts asking about one were unanswered (snippet only).

### 2.5 Figma (permission model, multiplayer)

- **Permission model** [A] (https://help.figma.com/hc/en-us/articles/35361119554711-File-and-folder-permissions and https://help.figma.com/hc/en-us/articles/360039970673-Team-permissions). There are three layers: audience access (set per file or folder, does not pass down), inherited roles (flow from a team or folder into its contents), and individual roles (most specific). Overrides can only expand access, never narrow it. Files always inherit folder roles. Team roles exist only on Organization and Enterprise plans. Project-level precedence is unresolved because the sources conflict.
- **Multiplayer** [A] (https://www.figma.com/blog/how-figmas-multiplayer-technology-works/, October 2019). The post rejects operational transforms as hard to get right and CRDTs as designed for decentralised systems. Figma has a central server that is the final authority on event order. Conflicts on one property resolve to the last value the server receives. Object ids are still generated on clients, so offline creation works. The stated principle is to keep the system no more complex than needed.

### 2.6 Linear and Slack (request-access flows)

- **Linear** [A] (https://linear.app/docs/private-teams). Private teams are available on Business and Enterprise plans. Non-members cannot see their issues. Access comes from an invite by a team owner, or from an admin adding themselves. Restricted sub-teams let parent-team members choose to join. The page documents no request-access or join-request flow.
- **Slack** [A]. No official source found for a member requesting to join a private channel. Searches returned only workspace join requests and Slack Connect approvals, which are different flows.
- (inferred) Neither product offers a request-access workflow to copy. A data room needs its own request object and approver step.

---

## 3. Editing existing text in PDFs

### 3.1 Approach comparison

| Approach | How it works | True paragraph reflow | Keeps exact layout | Licence | Known failure modes | Evidence |
|---|---|---|---|---|---|---|
| LibreOffice Draw PDF import | Imports the PDF as drawing objects. The community describes short text labels, not a text flow. | No (snippet) | Approximate (snippet) | MPL-2.0 for the code I could read [V] | Missing fonts are substituted on import; paragraph edits disturb wrapping; links can be lost (snippet) | Section 1.5 [V] for code, [A] for behaviour |
| PDF.js editor (Mozilla) | Adds annotations: FreeText, Ink, Highlight, Stamp, Signature. Its FreeText editor creates or updates annotation objects, not page content. | No. It does not rewrite the page text. | Yes, because nothing existing is rewritten (inferred) | Apache-2.0 [A, LICENSE fetched] | Annotation overlays do not change the text that extraction and search see (inferred) | [A] from `src/display/editor/freetext.js` |
| Nutrient (formerly PSPDFKit) Content Editor | Paragraphs become editable text boxes. Edits go into the content layer, not into annotations. Replacement text is said to keep the original fonts and layout, with font matching. | Not addressed in the product page [A] | Claimed (vendor claim, not measured) | Commercial, sales-led; no price stated | Custom fonts must be supplied; dynamic font bundles are not used for content editing (known-limitations page) [A] | https://www.nutrient.io/sdk/content-editor/ [A] |
| Apryse WebViewer content edit | Double-click a content box, change font, size and colour in a side panel, then commit. Boxes can be moved, resized or deleted. | Not stated in the docs. A blog snippet says added paragraphs reflow, but I did not fetch it. | Not stated | Commercial add-on behind a `ContentEdit` feature flag; demo mode runs without a key [A] | Not stated | https://docs.apryse.com/web/guides/edit/text-edit [A] |
| Adobe Acrobat (online and desktop) "Edit PDF" | Edits text in the PDF. Editing with a font needs that font installed. OCR results should be checked before editing scans. | Not verified | Not verified. Tables, graphs and images are likelier to break layout (snippet). | Commercial subscription (inferred from "paid" in snippets) | Missing font blocks text edits (snippet); OCR errors (snippet) | The Adobe help page returned 403. Snippets only. |
| pdf2docx (dothinking) | Rule-based layout analysis using PyMuPDF to parse and python-docx to write DOCX. Converts to an editable Word file, not an in-place PDF edit. | Yes, in the sense that output is a flowing DOCX, but layout is reconstructed, not preserved | No, layout is reconstructed | MIT according to the raw LICENSE [A]. Some aggregator and package listings say AGPL-3.0 or GPL for other versions (snippet). Check the exact installed version. | Text-based PDFs only, no built-in OCR; multi-column pages, headers and footers may not map cleanly (third-party snippets, unverified) | https://pdf2docx.readthedocs.io/en/latest/ and https://github.com/dothinking/pdf2docx [A] |
| Adobe PDF to Word export | Converts to Word. Export is a paid feature (snippet). | Output is a flowing document, layout approximated | No | Commercial | Accuracy depends on source quality; skewed or scanned pages convert poorly (snippet) | Adobe help snippets [A] |
| Google Drive: open PDF in Google Docs (OCR) | Creates a separate Google Doc with the text. Lists, tables, columns, footnotes and endnotes are usually not detected. | Output is a reflowed Doc, not the original layout (inferred from "not detected") | No | Proprietary hosted service | Non-standard fonts not detected; the page states a 2 MB file limit, which conflicts with a 50 MB figure in a snippet [A, support.google.com/drive/answer/176692] | [A] |
| Stirling-PDF text editor | In-browser text editing, grouped by paragraph, with OCR before editing scans and a PDFium-based save path. Labelled Alpha. | None found in the files read (inferred; not exhaustive) | Not verified | MIT core, with carve-outs [V for root LICENSE, A for carve-outs] | Alpha; subset fonts fall back to a device font or Helvetica [A]; complex PDFs may not come out perfectly (the sub-agent quotes a docs warning) | Section 1.4 (Alpha label [V]; other points [A]) |

### 3.2 What gives true reflow, and what keeps layout

- **No in-place editor I verified reflows an existing paragraph.** Nutrient says edits keep the original layout, which is the opposite goal. The Apryse blog snippet says added paragraphs reflow, but I did not check it.
- **Reflow comes from conversion.** The practical route is to convert to DOCX or ODT and edit there. Stirling does this with LibreOffice's `writer_pdf_import` (ConvertPDFToOffice.java:163) [V]. Google Docs and pdf2docx do the same in different ways. The cost is that the original layout is lost.
- **Exact layout comes from in-place content editing,** and only the commercial SDKs (Nutrient, Apryse) and Adobe claim it. I did not measure any of them.

### 3.3 Licensing summary

- **Open source you can ship in a closed product:** pdf.js (Apache-2.0 per its LICENSE), Stirling-PDF core (MIT), pdf2docx (MIT per its raw LICENSE, but check the installed version), Mayan (Apache-2.0), Seahub (Apache-2.0).
- **Copyleft:** LibreOffice (MPL-2.0 file-level copyleft), Seafile server (GPLv2 with OpenSSL exception), Paperless-ngx (GPLv3), Nextcloud (AGPLv3), Papermark (AGPLv3 outside `ee/`).
- **Commercial:** Nutrient, Apryse (add-on), Adobe Acrobat, Google Drive (hosted).

### 3.4 Failure modes

- **Scanned PDFs** have no text layer. Stirling runs OCR first (sub-agent report) [A]. Adobe warns that OCR can misread text (snippet). The Nutrient, Apryse and pdf2docx pages I checked do not address scans [A].
- **Subset embedded fonts** carry only the glyphs the original used. New characters may have no glyph. Nutrient says dynamic font bundles are not used for content editing [A]. Adobe says the font must be installed to edit with it [A snippet]. Stirling falls back to a loaded font of the same family or a Helvetica variant [A].
- **Ligatures (fi, fl)** can break search and copy because of how the ToUnicode map is written. Only snippets support this, so treat it as (inferred) until checked against a primary source.
- **Type 3 fonts** are drawn as procedures, so glyphs cannot be substituted in place (inferred). A pdf.js issue about selection on Type 3 glyphs is a snippet only.
- **Substituted fonts** change metrics and wrapping. Google's page says non-standard fonts are not detected [A]. LibreOffice's Draw import substitutes fonts (snippet).

---

## 4. Deep folder trees in Postgres

### 4.1 Options and evidence

**Adjacency list plus recursive CTE.**
- Simple writes. Ancestor and descendant queries need recursion.
- Papermark uses this: `parentId` plus a recursive CTE with `UNION` (papermark/lib/dataroom/permissions-sql.ts:168-197) [V].
- The PostgreSQL docs say a recursive CTE stops when the working table is empty. `UNION` removes duplicate rows, which can end a loop, but it only catches a cycle when the repeated row is identical in every column. A depth counter defeats it. Cycle detection needs the `CYCLE` clause, which the docs cover in section 7.8.2.2 [V via fetched page: https://www.postgresql.org/docs/current/queries-with.html]. The page does not state the release that added `CYCLE`. (inferred: PostgreSQL 14, not confirmed by the page.)

**ltree.**
- Labels may contain letters, digits, underscores and hyphens in the C locale. There is a 1000-character limit per label and a 65,535-label limit per path. Spaces are not allowed [V via fetched page: https://www.postgresql.org/docs/current/ltree.html].
- A GiST index with `gist_ltree_ops` supports the `<@` and `@>` ancestor and descendant operators. B-tree and hash indexes do not support them. The page gives an example with a custom signature length (`siglen`) [V].
- (inferred) Use folder ids as labels. Names contain spaces and punctuation, and they change on rename.

**Materialized path.**
- A cheap ancestor query by prefix, but it must be rewritten when an item moves.
- Papermark keeps a `path` column and has already found it can go stale, so it recomputes from `parentId` (build-folder-hierarchy.ts:12-14) [V].

**Closure table.**
- Stores every ancestor-descendant pair. Reads are fast. A move rewrites rows proportional to the moved subtree. It keeps foreign-key integrity.
- Secondary sources only: an Educative course page on SQL antipatterns and the libtree documentation [A, search snippets]. I could not reach Bill Karwin's writing to check the original claims.

**Nested sets (MPTT).**
- Subtree reads are cheap, but inserts and moves renumber many rows.
- Mayan's cabinets use django-mptt (mayan/mayan/apps/cabinets/models.py:6-7, 42-43) [V].
- A secondary source says the write cost is the main objection [A, snippet].

### 4.2 How products avoid depth limits

- **Google My Drive**: 100 levels, counting the parent folder, and the 100th folder can hold files and shortcuts but not more folders [V, https://knowledge.workspace.google.com/admin/drive/storage-and-upload-limits-for-google-workspace].
- **Google shared drives**: **conflicting sources.** The support page (https://support.google.com/a/answer/7338880), read through a summarising fetch, says 100 levels, with a cap of 500,000 items per shared drive (my own summarising fetch, so the wording is paraphrased). A search snippet says 20 levels. I did not resolve this. Check the live page before relying on either figure.
- **Box**: no folder depth limit found in official pages [A]. Box community posts asked about one and were not answered (snippet).
- **Dropbox**: no depth limit stated in the posts reviewed [A, not exhaustive].
- **Papermark**: no depth limit in the schema. The ancestor CTE is unbounded in principle, and `UNION` removes repeated rows (inferred).
- **Seafile**: directories are content-addressed objects with an entries list (fs-mgr.h:80-87) [V]. The struct has no depth field (inferred: depth is not a property of the object model).
- **Notion**: each block has a parent pointer, and permission data is built by walking ancestors to the root [A]. No depth limit is mentioned.

### 4.3 Interaction with row-level security

- Policy expressions run for each candidate row before the user's own functions, except leakproof functions. Policies that use only the current row's values are the simplest and fastest. Sub-selects add cost, and under READ COMMITTED a concurrent update can race with a policy that consults another table (the docs list mitigations: `FOR SHARE`, an `ACCESS EXCLUSIVE` lock, or waiting for the transaction to commit) [V via fetched page: https://www.postgresql.org/docs/current/ddl-rowsecurity.html].
- Permissive policies combine with OR, restrictive with AND, and with no policy no rows are visible (same page) [V].
- Referential-integrity checks (unique, primary key, foreign key) bypass row security, so they can leak existence (same page; the leak is inferred) [V].
- (inferred) A recursive ancestor walk inside a policy would run for every candidate row. That is expensive. Precompute the grants instead, as Papermark does with copy-on-create rows, and let the policy do an indexed lookup on (principal, item).

### 4.4 Inference for our data room

- Keep `parent_id` as the truth. Store a dataroom-scoped path only as a derived column, unique per dataroom, recomputed on move.
- Use an explicit grant table keyed by (principal, item, item type), with "not visible" as no row. Copy grants to new children, and store an explicit break-inheritance marker.
- Make the RLS policy an indexed check on that grant table. Compute ancestor sets for navigation with a bounded recursive CTE, not for access checks.
- If you use ltree, label with ids.

---

## 5. Gaps, conflicts and things I did not verify

- **Riviera and the 2017 viewer**: cache lifetime, eviction and new-version handling are not stated in the posts reviewed [A].
- **Dash 30-day cache figure**: from the sub-agent's reading of the post, not re-checked [A].
- **Google shared-drive nesting depth**: 100 (support page summary) versus 20 (search snippet). Unresolved.
- **Figma project-level precedence**: sources conflict. Unresolved.
- **Google "restricted by default" in 2021**: not found. The 2021 change was resource keys.
- **Box depth limit**: none found in official pages.
- **Slack request-access flow**: not found in official sources.
- **LibreOffice Draw import (`draw_pdf_import`)**: name not in the sparse checkout I searched, behaviour not verified. The official Draw PDF-import help page was not retrieved (the fetch returned the Writer page).
- **Adobe help pages**: returned 403 on fetch. Adobe claims are from snippets.
- **Nutrient** reflow, font subsetting, OCR and licence model: not stated on the pages I read.
- **Apryse** reflow claim: blog snippet, possibly dated, not fetched.
- **pdf2docx licence**: sources conflict across versions (MIT in the raw LICENSE, AGPL or GPL in listings). Check the installed version.
- **Ligature and Type 3 failure modes**: snippets only, no primary source read.
- **Stirling-PDF line-level claims** (paragraph grouping, `fontCapability.ts`, OCR endpoint): reported by a sub-agent, not re-read by me.
- **Seafile folder-permission model and search engine**: not traced. `seafes` is outside this repository.
- **Papermark analytics pipeline and viewer authentication**: not traced beyond the models.
- **Closure-table and nested-set trade-offs**: from secondary sources (Educative, libtree, a MySQL guide snippet), not the original book.
- **Postgres `CYCLE` clause release**: the docs page does not state it.

---

## Recommendations for us

1. Keep `parent_id` as the source of truth, and recompute a unique per-dataroom path on every move (Papermark: `dataroom.prisma:262-285`; `build-folder-hierarchy.ts:12-14`).
2. Store grants as rows and treat "no row" as no access, so the RLS policy defaults to deny (Papermark: `dataroom.prisma:369-392`; `root-item-access.ts:4-7`).
3. Copy a folder's grants onto each new child at creation, and make "break inheritance" an explicit stored action (Papermark: `folders/index.ts:117-141`; Dropbox restricted-subfolders post).
4. Keep the RLS policy a per-row indexed check on the grant table, never a recursive walk, and if you use ltree, label with folder ids only (PostgreSQL row-security and ltree docs).
5. Use the ancestor recursive CTE (with `UNION` or `CYCLE`) for navigation only, bounded to one dataroom, not for access decisions (Papermark: `permissions-sql.ts:168-197`; PostgreSQL WITH docs).
6. Decide between root-only ACLs and per-item rows now, because root-only forbids narrower children, as Box's rule does (Mayan: `cabinets/models.py:23-27`; Box folder-permissions article).
7. Watermark in two layers: a client overlay for viewing and a burn-in into the page content for downloads, so the download matches the preview (Papermark: `watermark-svg.tsx`; `watermark-pdf.ts:166-170, 209-212`).
8. Key page images and thumbnails by document version, add a new version row on each re-upload, and delete caches on write as a backstop (Papermark: `versions/index.ts:157-173`; Nextcloud: `Watcher.php:37-38`).
9. Render pages in a sandboxed worker behind one job interface, cache the output, and rate-limit thumbnail calls (Dropbox 2017 preview post; Papermark: `get-thumbnail.ts:26`).
10. Start search with name matching on a trigram index, and add a text-search engine only when you need content search (Papermark: `search.ts:73-82`; Paperless-ngx: `search/__init__.py:4`).
11. Promise reflow through conversion to DOCX or ODT, not in-place reflow, because the only open-source in-place editor I verified is Stirling's Alpha (Stirling: `docsManifest.json:943`; `ConvertPDFToOffice.java:163`).
12. Reuse code only from MIT, Apache-2.0 and MPL-2.0 sources, since AGPLv3 (Papermark, Nextcloud) and GPL (Seafile, Paperless-ngx) would copyleft a closed data room (LICENSE files in the source key).
