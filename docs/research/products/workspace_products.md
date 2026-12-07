# Workspace products: file browsing and sharing

Prepared 2026-11-12 for the surge-dataroom project. Purpose: make a private-equity data room with folders, shared with outside firms, feel familiar to Google Drive users while keeping strict access control.

Products: Google Drive, Dropbox, Box, Microsoft OneDrive and SharePoint, Notion, Egnyte.

---

## 0. How to read this report

Every claim carries one tag:

- **[V]** Read on the official page during this pass (fetched 2026-11-12). Wording is paraphrased. UI labels are written in code font as they appeared. Re-check the live page before quoting anything externally.
- **[S]** Seen only in a search result snippet, a community forum, or a third-party page. Treat as a lead, not a fact.
- **[NF]** Not found in the official sources I could read in this pass. This means "not found", not "the product lacks the feature".
- **(inferred)** My reasoning from [V] facts. Not stated by the source.

Known gaps in evidence:

- Egnyte's Help Center returned HTTP 403 to my fetch tool for articles 201637254, 201637104, 201637444 and 16517907101837. Every Egnyte Help Center claim below is therefore [S]. Egnyte's own folder-permissions page at https://egnyte.com/admin-controls/folder-permissions was readable and is [V].
- Several official pages were not found in search: Google's PDF editing, Box's request-access flow, OneDrive's search help, Microsoft's SharePoint break-inheritance steps. Those are marked [NF] or [S].
- Google's Help Center sometimes contradicts itself across pages, and so do the fetch summaries. Conflicts are listed in section 1.

---

## 1. Conflicts between sources

1. **Dropbox PDF text editing plans.** The official page https://help.dropbox.com/view-edit/edit-pdf lists seven plans (Professional, Standard, Advanced, Essentials, Business, Business Plus, Enterprise) as able to edit existing PDF text [V]. An earlier search summary listed only three plans [S]. This report uses the official page.
2. **Dropbox PDF editor file size.** A search summary said 111 MB and no password-protected files [S]. The official page does not state a size limit [V, NF]. Treat 111 MB as unverified.
3. **Google shared drive folder nesting.** The official limits page https://support.google.com/a/answer/7338880 says 100 levels [V]. Third-party pages and an rclone forum thread say 20 [S]. The official figure is used here.
4. **Google My Drive folder nesting.** A Google admin migration page cites 100 levels for My Drive and shared drives [S] (https://knowledge.workspace.google.com/admin/getting-started/google-drive-large-migration-best-practices, snippet only, not fetched).
5. **Google Drive search filters.** The official search help lists the filter chips Type, People and Modified [V] (https://support.google.com/drive/answer/2375114). A search summary also listed Owner and Location as chips [S]. Owner appears in the official page only as a search operator [V].
6. **Box inheritance example.** The Box folder-permissions article says that changing a role beneath a parent throws an error [V] (https://support.box.com/hc/en-us/articles/360043697254-Understanding-Folder-Permissions). The same fetched page also appears to describe an example where lowering a subfolder role changes the parent too [V, but contradictory]. Verify on the live page before any product decision depends on it.
7. **OneDrive path-length counting.** Microsoft's limits page https://support.microsoft.com/en-us/onedrive/what-are-file-path-length-limits describes the 400-character limit as counting the decoded path in one place, and says encoded forms count toward it in a later note [V]. Plan on the encoded length.
8. **Notion upload sizes.** The Notion files page https://www.notion.com/help/images-files-and-media says paid-plan PDFs must be under 20 MB in one section and says up to 5 GB per file in its FAQ [V]. The page does not reconcile these.
9. **Dropbox owner notification for join requests.** The official article does not say what the folder owner receives [V]. A community thread title asks why owners do not receive requests (https://www.dropboxforum.com/discussions/101001014/owner-of-shared-file-doesnt-receive-my-request-asking-for-access/737404) [S].

---

## 2. Product sections

### 2.1 Google Drive

**1. Share dialog**

- Controls: a Share + button, an email or Google Group field, a role selector, a Notify people checkbox, and a send button [V] (https://support.google.com/drive/answer/2494822).
- A dot next to Share + means you have a pending share request [V] (https://support.google.com/drive/answer/2494822).
- Roles: Viewer, Commenter, Editor [V] (https://support.google.com/drive/answer/7166529).
  - Viewer can view and open files inside a shared folder, but cannot edit, comment or reshare [V] (same).
  - Commenter can add comments and suggestions on files, but cannot change folder structure or reshare [V] (same).
  - Editor can open, edit, delete, move and add files, and by default can also change permissions and reshare [V] (same).
- Editors' ability to change permissions and reshare can be switched off under Settings with the option labeled Allow editors to change permissions and share [V] (https://support.google.com/drive/answer/2494822).
- One file can be shared with up to 600 individual email addresses [V] (https://support.google.com/drive/answer/2494822).
- General access dropdown: Restricted, Anyone with the link, and Your Organization (work or school accounts only). After choosing a role, use Copy link and Done [V] (https://support.google.com/drive/answer/2494822).
- Expiration: set through Add expiration. Available for work and school accounts. For folders, only the Viewer role can expire. The date must be within one year [V] (https://support.google.com/drive/answer/2494822 and https://support.google.com/drive/answer/7166529).
- Downloads, copying and printing: a control under Share, then Settings, for who can download, copy, print and access. The official article does not state the default for Viewers and Commenters [V] (https://support.google.com/drive/answer/2494822).
- Folder and file share through the same dialog. The official articles distinguish them by folder-only features (Limit access, Viewer-only expiry) and by inheritance rules, not by a separate scope label [V] (https://support.google.com/drive/answer/7166529) (inferred from the absence of a separate dialog).
- How the dialog marks inherited access, or where a file's access came from: not covered by the official article [NF] (https://support.google.com/drive/answer/7166529).
- Inheritance: sharing a folder passes the same permissions to every file and subfolder inside it [V] (https://support.google.com/drive/answer/7166529). A file cannot be given less access than its parent folder, and Drive asks you to change the permission at folder level instead [V] (same).
- Folder permissions override file-level settings inside a shared folder [V] (https://support.google.com/drive/answer/2494822).
- To give a file stricter access than its folder, the official guidance is to move it into a folder you control or a dedicated limited-access folder, leaving a shortcut behind [V] (https://support.google.com/drive/answer/7166529).
- Limit access (folders only): Share, then Settings, then the Limit access toggle. Only people you add can open the folder. Others see it grayed out and cannot open it [V] (https://support.google.com/drive/answer/14254362).
  - In My Drive, folder owners can switch it on or off. Editors can too when the Editors can change permissions and share setting is on [V] (same).
  - In shared drives, Managers can switch it on or off [V] (same).
  - Removed people appear under an Access removed section of the dialog, where the Add control changes their role [V] (same).
  - Drive can apply limited access to a file automatically. When that automatic setting is turned off, it cannot be re-added [V] (same).
  - You cannot apply limited access to an individual file manually. The advice is to move the file into a subfolder and limit that folder [V] (same).
- Who-has-access view: right-click the item, then More, File Information, Details, and Manage access [V] (https://support.google.com/drive/answer/7166529).
- Remove a person with Remove access, then Save [V] (https://support.google.com/drive/answer/2494822).
- Access panel for a single file or folder in the sharing dialog: described above, no separate inherited-access label [NF].

**2. Request access**

- Viewer on a view-only file: click Request edit access, optionally add a note, then Send request [V] (https://support.google.com/docs/answer/6239515).
- Comment or suggest access: click Share at top right, enter your email address, then Send request [V] (same).
- The owner receives an email notification and opens the file to give edit access [V] (same). The official article does not describe the approval options or a Drive-side approval panel [NF].
- Approvals are a different feature. The Get approvals on files page covers approve and reject with notes, lists items under Awaiting my approval, and is available only on Enterprise and Google Workspace for Education Plus accounts [V] (https://support.google.com/drive/answer/9387535). Do not confuse it with the access-request flow.
- Re-granting a removed person: use the Access removed section and the Add control [V] (https://support.google.com/drive/answer/14254362).
- A 2015 Google Cloud blog post described one-tap access requests on mobile, with owners alerted on their devices [S] (https://cloud.googleblog.com/2015/11/because-its-gotta-be-super-easy-to.html). Old; not confirmed for current apps.

**3. Guests and members; what externals see of the tree**

- Work and school accounts see suggested recipients [V] (https://support.google.com/drive/answer/2494822).
- Limited-access folders: people with the drive's general access can see the folder listed, grayed out, but cannot open it [V] (https://support.google.com/drive/answer/14254362).
- Whether an invited external sees parent folders of a shared folder: [NF] in the pages read. (inferred) An invited folder appears as a shared item for the recipient; the parent is not described.

**4. File browser**

- Default layout is list. Grid and list icons sit in the toolbar [V] (https://support.google.com/drive/answer/2375177).
- Whether the chosen layout is remembered per folder or globally: not stated [NF] (https://support.google.com/drive/answer/2375177).
- Preview cards appear when you hover over a file or folder icon. A Settings, General option turns them off [V] (https://support.google.com/drive/answer/2375177).
- Thumbnail generation, size and placeholder during generation: [NF].
- Keyboard shortcuts, web version [V] (https://support.google.com/drive/answer/2563044):
  - Select: Shift+Space toggles the item, arrows move, Shift+arrows extend, Ctrl+A or Cmd+A selects all visible, Esc clears.
  - Open: Enter opens selected items; Ctrl+Enter or Cmd+Enter opens in a new tab.
  - Actions: F2 rename; Ctrl+Alt+A or Cmd+Option+A share; Ctrl+Alt+M or Cmd+Option+M move to new folder; Ctrl+Alt+S or Cmd+Option+S star; Delete removes.
  - New: Alt+C then T (document), Alt+C then F (folder), Alt+C then U (upload file); Alt+N opens the Create menu.
  - Views: Alt+V then L switches grid and list; Alt+G then I goes to items view.
  - Search: / searches Drive; Ctrl+F or Cmd+F finds on page.
  - Ctrl+click and Shift+click mouse selection are not listed on that page [V].
- Right-click menu: contains Share and More, File Information [V] (https://support.google.com/drive/answer/7166529). Full contents: [NF].
- Details panel: opens from File Information and holds Manage access [V] (https://support.google.com/drive/answer/7166529). Activity feed inside it: [NF].
- Not found in the pages read [NF]: breadcrumbs, folder tree, multi-select action bar, drag-and-drop to move, upload folder, the contents of the New button beyond the shortcuts above, single-click versus double-click behavior, empty-folder states.

**5. Search**

- Keyboard shortcut / focuses Drive search [V] (https://support.google.com/drive/answer/2563044). Position of the search bar on screen: [NF].
- Filter chips: Type, People, Modified [V] (https://support.google.com/drive/answer/2375114).
- Search operators [V] (same): owner, pendingowner, creator, to, from, app, sharedwith; is:starred and is:trashed; type (Folder, Document, Spreadsheet, Presentation, PDF, Image, Video, Drawing, Form, Site, Script, Table, Email layout, Jam file); quoted exact phrase; minus sign to exclude; dates as YYYY-MM-DD.
- Chips combine with terms that match file names and text within the file, as the page describes [V] (same).
- Search scope (this folder or everywhere): [NF]. Recent items in the dropdown: [NF].

**6. Depth and path limits**

- Shared drives: a folder can nest up to 100 levels. A shared drive can hold up to 500,000 items, including trash, and the cap counts items, not storage. Users see a warning banner when less than 20% of the cap remains [V] (https://support.google.com/a/answer/7338880).
- My Drive: a Google admin migration page says 100 levels for My Drive and shared drives [S] (https://knowledge.workspace.google.com/admin/getting-started/google-drive-large-migration-best-practices, snippet only).
- Path length: not in the pages read [NF].

**7. Editing existing PDF text in the browser**

- An official Google page that describes in-place PDF text editing in Drive: [NF].
- Third-party workaround: right-click the PDF, choose Open with, then Google Docs. Drive creates an editable copy and the original PDF is left alone [S] (https://www.foxit.com/blog/how-to-edit-pdf-in-google-drive/ and https://smallpdf.com/blog/how-to-open-and-edit-pdfs-in-google-docs).
- Limits reported by third-party guides [S]: multi-column layouts, text boxes and complex page structure can break; non-standard fonts are replaced; one guide cites a 50 MB size limit; sources disagree on whether scanned PDFs need OCR first.
- (inferred) Drive does not edit PDF text in place. The conversion-to-Doc path is the workaround. Not confirmed by an official Google page.

**8. Notifications**

- Notify people checkbox in the share step [V] (https://support.google.com/drive/answer/2494822).
- Access-request email to the owner [V] (https://support.google.com/docs/answer/6239515).
- Activity notifications or digest emails: [NF].

---

### 2.2 Dropbox

**1. Share dialog**

- Member roles: Can edit, Can view, Remove [V] (https://help.dropbox.com/files-folders/share/set-folder-permissions). Remove asks whether the member keeps a copy, then asks you to confirm [V] (same).
- Owner: the creator of a shared folder is the owner unless ownership is moved [S] (https://www.dropbox.com/help/60, snippet).
- Owners can stop members from inviting others. The setting is labeled Manage who can add people, with choices Team members who can edit and Only the owner [V] (https://help.dropbox.com/files-folders/share/set-folder-permissions).
- Default role for a new member: the official article does not name it. Its permissions table marks one setting as the shared-folder default with an asterisk [V] (same). A search summary of the older help page says editors [S] (https://www.dropbox.com/help/60).
- Where the member list lives [V] (https://help.dropbox.com/files-folders/share/set-folder-permissions):
  - Web: click the member avatars at the top right of the share dialog, or use the folder's menu and choose Manage permissions.
  - Desktop: open the folder's Share option, then Who can access.
  - Android and iOS have their own labels for the same actions (same page).
- Shared links [V] (same page):
  - Team admins can change default link settings. Those defaults do not apply to existing links, to shares from mobile, or to links copied from the address bar.
  - The Anyone with the link option makes the file publicly reachable.
  - Downloads cannot be disabled for direct sharing. To control downloads, use shared links.
- Link expiry: not mentioned in the folder-permissions article [V].
- Inherited access display in the dialog: [NF].
- Sharing a single file: the file-permissions article exists (https://help.dropbox.com/share/set-file-permissions) but was not fetched [NF in this pass].

**2. Request access**

- Start from the invitation link. Click Request access, and choose which account to join with if you have more than one [V] (https://help.dropbox.com/files-folders/share/add-shared-folder).
- You need a Dropbox account and a verified email address to accept a shared folder invitation [V] (same).
- Other join routes: Home, then Shared, then Join folder; or the bell notification, then Join folder [V] (same).
- The owner: the official article says the request is sent to the folder owner, and the requester is notified if the owner accepts [V] (same). The article does not describe what the owner sees or where, and does not say whether the owner can choose an access level [NF].
- Requester choice of edit or view: not described [NF] (same). The article says the person who shared may have granted editor or viewer rights.

**3. Guests and members; tree visibility**

- Members of a shared folder, with admin-controlled defaults [V] (https://help.dropbox.com/files-folders/share/set-folder-permissions).
- External-user model, and whether invited members see parent folders: [NF] in the pages read.

**4. File browser**

- Web view options: community threads describe Grid, Large Grid and List, and say the web app does not remember a view per folder [S] (https://community.dropbox.com/en/discussion/842072/allow-the-website-to-remember-the-view-options-for-each-separate-folder-grid-list, a feature request). The official view-switch article was not found [NF].
- Thumbnails, keyboard shortcuts, right-click menus, multi-select, drag-and-drop, upload folder, New button, breadcrumbs, folder tree, empty states: [NF].
- Shared folders are reached from Home, then Shared in the left sidebar [V] (https://help.dropbox.com/files-folders/share/add-shared-folder).
- PDF editing starts from the file preview on dropbox.com [V] (https://help.dropbox.com/view-edit/edit-pdf).

**5. Search**

- Dropdown filters on dropbox.com: Folder, Type, Last modified, People, Image date taken, Image dimensions. Results can be sorted by Most relevant, Newest or Oldest [V] (https://help.dropbox.com/view-edit/search).
- Desktop app filters: Date (last 24 hours, 7 days, 30 days, 90 days, 12 months) and Type (Images, Folders, PDFs, Videos, Documents, Spreadsheets, Presentations, Audio, Paper docs, Other) [V] (same).
- Searching inside file contents is limited to Dropbox Plus, Family, Professional, Standard, Business, Advanced, Business Plus and Enterprise [V] (same). Supported languages: not stated [NF].
- Desktop results load as you type [V] (same).
- Title is an advanced search operator. The page notes the document title can differ from the file name [V] (same).
- Search scope (current folder or everywhere): [NF]. Recent items in the dropdown: [NF].
- Dynamic filters (AI-generated filter buttons) appear in a search result as a lead only [S] (https://help.dropbox.com/organize/dynamic-filters?fallback=true, not fetched).

**6. Depth and path limits**

- Maximum file size: 2 TB. Web uploads above 375 GB may time out or be interrupted [V] (https://help.dropbox.com/installs-integrations/sync-uploads/upload-limitations).
- Path length: the page recommends keeping paths under 260 characters. It is a recommendation, not a hard limit [V] (same).
- Folder nesting: not mentioned [V] (same).
- Forum threads report "file name too long" errors and disagree about 255 versus 260 characters [S] (https://www.dropboxforum.com/t5/Apps-and-Installations/I-keeping-getting-a-message-that-file-name-is-too-long/m-p/106961).

**7. Editing existing PDF text**

- Yes, in the browser. Click Edit PDF, then Edit text, then double-click the text box and type. A pop-up offers Apply changes or Discard changes on close [V] (https://help.dropbox.com/view-edit/edit-pdf).
- Where it runs: dropbox.com preview and the Dropbox mobile app. Not available on Android. The article does not mention a desktop app [V] (same).
- Engine: Apryse. The article says Dropbox does not share the PDF with Apryse [V] (same).
- Plans: the seven plans listed in section 1 can edit existing text. All users can change pages or add text [V] (same).
- Limits: the file-size and password-protection limits are not stated on the official page [NF]. Community reports describe PDFs whose text could not be edited [S] (https://www.dropboxforum.com/discussions/101001013/can-not-edit-pdfs-in-dropbox-/613027).

**8. Notifications**

- Follow a folder: from dropbox.com, open Folder settings from the folder's settings icon, then Follow. Choose actions (adds, deletes) and frequency, then Confirm [V] (https://help.dropbox.com/organize/follow-folder).
- Frequency: as activity happens (batched in roughly 10-minute increments) or once a day [V] (same).
- Your own adds and deletes do not email you [V] (same). Other followers do get emails for those changes [V] (same).
- Root folder cannot be followed [V] (same). File moves and renames do not trigger notifications; folder moves and renames do not stop them [V] (same). Losing access stops notifications [V] (same).
- Notifications on share or invite: not in the official article [NF]. A community thread reports invitation emails pre-checked in some business accounts [S] (https://www.dropboxforum.com/discussions/101001019/team-members-receiving-emails-inviting-them-to-edit-the-folders-i-uploaded/775633).

---

### 2.3 Box

**1. Share dialog**

- Waterfall model: access granted on an item applies to all content beneath it. A collaborator has access only to the item they are invited into and what is beneath it [V] (https://support.box.com/hc/en-us/articles/360043697254-Understanding-Folder-Permissions).
- Changing an inherited collaborator's role on a subfolder throws an error [V] (same). Giving someone a higher role beneath a parent is allowed [V] (same).
- The collaboration can only be changed at the item where it was created [V] (same). See section 1, item 6, for the contradictory example.
- Folder roles named in the folder article: Co-Owner, Editor, Viewer [V] (same). Uploader, Previewer and Previewer Uploader are named in the annotations article [V] (https://support.box.com/hc/en-us/articles/360048016153-Annotating-Documents).
- Shared links [V] (https://support.box.com/hc/en-us/articles/360043697554):
  - The link-scope named in the article is People with the link.
  - Expiry: a Link Expiration setting disables the link automatically on a chosen date. An admin must enable this capability.
  - Password: a Require Password checkbox in the Shared Link Settings window. At least 8 characters, not one character type only. Premium feature, not on free personal accounts. Only owners, co-owners and editors can set the password.
- Other link access levels (for example People in your company) and download or edit controls on links: [NF] in the verified text.
- Inherited-access display in the share dialog: [NF].

**2. Request access**

- No Box-native request-access flow was found in official pages [NF]. Community posts say a denied-access page shows no request button, and advise contacting the owner directly [S] (https://support.box.com/hc/en-us/community/posts/5318037884819-I-don-t-have-access-to-a-specific-Box-folder-How-to-check-who-is-the-owner/comments/26544254985363).
- Box File Request is a different feature for collecting files from others [S] (same community thread area; not fetched).
- An app could apply approvals through the collaborations API, which can grant editor, viewer, previewer, uploader and co-owner roles [S] (https://developer.box.com/reference/post-collaborations, not fetched).

**3. Guests and tree visibility**

- Collaborators see the item they were invited into and content beneath it [V] (https://support.box.com/hc/en-us/articles/360043697254-Understanding-Folder-Permissions).
- (inferred) Parent folders are not part of a collaborator's access. The article does not say whether parents are visible to them [NF].

**4. File browser**

- Selection in list and grid views [V] (https://support.box.com/hc/en-us/articles/10117683547539-List-view-and-grid-view-enhancements):
  - Checkbox appears on hover. Click it to select.
  - Shift+X, or focus the checkbox and press Space.
  - Cmd or Ctrl plus click on the empty part of a row or grid cell.
  - Shift plus arrow keys select adjoining items. Esc deselects all.
  - Touch: tap Select, then tap items.
  - Grid cell size adjusts to screen size [V] (same).
- Whether a chosen view is remembered per folder or globally: [NF] (same article).
- Box Apps (not the web app) default to list with a grid alternative [S] (https://docs.box.com/en/box-apps/using-box-apps/configuring-view-in-box-apps).
- Annotation tools in Preview: Highlight and Comment, Comment on Region, and freehand drawing on iOS and the Box web app [V] (https://support.box.com/hc/en-us/articles/360048016153-Annotating-Documents).
- Comments and annotations appear in the File Activity pane [V] (same).
- Thumbnails, folder tree, breadcrumbs, right-click menu, drag-and-drop, New button, keyboard navigation beyond selection: [NF].

**5. Search**

- A Search Options icon sits at the right of the search bar in the header [V] (https://support.box.com/hc/en-us/articles/360043696314).
- Filters [V] (same): Keywords, File type, Folders, Date modified, File Owner, In Folder (Anywhere, In trash, Specify a folder), Search Only (Comments, Descriptions, File and folder names, File contents, Tags), File Size, Tags, and Metadata (choose a custom template).
- Results-page dropdowns can filter by file type, date uploaded and search titles, or open the filters panel [V] (same). Note the label mismatch: Date modified in the panel, Date uploaded on the results page.
- What is searched [V] (same):
  - Only content you have access to and can preview or view.
  - Searching within trash shows results only where you have Viewer Uploader or above.
  - Only the current version of a document is indexed.
  - Box does not currently perform OCR on documents.
- (inferred) Scanned PDFs without a text layer will not match on contents.
- Default scope (everywhere or current folder): [NF].

**6. Depth and path limits**

- Official folder nesting limit and path length limit: [NF] in the pages read.
- Community posts say Box does not impose a path-length limit, and that the 255-character figure comes from Windows or Box Drive [S] (https://support.box.com/hc/ja/community/posts/4402663026451-Limited-Characters-in-File-Path/comments/4402666368915).

**7. Editing existing PDF text**

- Box annotations are an overlay in Preview and are not added to the file contents. Annotations do not appear when the file is opened in its native application [V] (https://support.box.com/hc/en-us/articles/360048016153-Annotating-Documents).
- Box's annotation article makes no statement about editing PDF text [V, NF].
- Adobe documentation describes opening a Box file with Adobe Acrobat (web) through the Open With menu to edit PDF text [S] (https://helpx.adobe.com/ee/document-cloud/help/using-box.html, snippet only).

**8. Notifications**

- Account-level alternate notification address: open Account Settings from the account icon, go to the Notifications tab, then Change Email [V] (https://support.box.com/hc/en-us/articles/14266164085267).
- Default: all notification emails go to the primary Box email address. An alternate address is used only where the organization allows it [V] (same).
- Admin path: Admin Console, Enterprise Settings, Notifications, Email Notifications. Admins can allow users to receive notifications at an alternate address and allow users to change the notification email [V] (same).
- Which notification types exist for sharing or changes: [NF] in the official article.
- Folder-level email settings: a university guide in search results describes an Email and Notifications section in folder settings [S] (https://it.umn.edu/services-technologies/how-tos/box-change-email-notification-settings, not fetched and not confirmed for the folder-level detail).

---

### 2.4 Microsoft OneDrive and SharePoint

**1. Share dialog (OneDrive)**

- Share options: Copy link and Share with specific people [V] (https://support.microsoft.com/en-us/office/share-files-and-folders-in-microsoft-onedrive-9fcc2f7d-de0c-4cec-93b0-a82024800c07).
- Link scope labels [V] (same): Anyone; People in your organization with the link; People with existing access; Specific people.
- People with existing access is for people who already have access, so it does not add anyone [V, wording] (inferred from that wording). University guides in search describe it as leaving permissions unchanged [S] (https://tdx.unc.edu/TDClient/33/Portal/KB/Article/237/OneDrive-Sharing).
- Permission choices: Can edit, Can view, and Can review (comments and suggestions only) [V] (same).
- Link settings [V] (same): Allow editing (on by default), Block download, Set expiration date, Set password, Open in review mode only. Some options need a Microsoft 365 subscription. Expiration for folders is available only on Anyone links.
- Send step: a message field and a Send button. There is no Notify people checkbox in the article [V] (same).
- File versus folder [V] (same): recipients can add shared folders to their OneDrive, not individual files. To expose only some files, put them in a separate folder and share that folder. Edit permission on a folder lets people copy, move, edit, rename, share and delete items inside it.
- Manage access: in the Details pane, the Has Access header shows People, Links and Email icons, and a Manage access action [V] (same).
- Inherited-access display: not covered [NF] (same).
- Anyone links can reach people outside the organization [S] (https://support.office.com/en-us/article/51bb79a9-b696-410d-a7a7-c320e541272d, search snippet).

**1b. SharePoint: breaking inheritance**

- Microsoft's official steps: [NF] (search did not return a Microsoft article).
- Third-party steps: open the folder's Manage access panel, choose Advanced, then Stop Inheriting Permissions. Requires Site Owner or Full Control [S] (https://td.usnh.edu/TDClient/60/Portal/KB/Article/3173/SharePoint-Breaking-and-Managing-Permission-Inheritance).
- Broad sharing links or groups higher up can keep access alive [S] (same).

**2. Request access**

- The access-request feature lets people ask for content they cannot see. Sharing can also create a request for the site owner [V] (https://support.microsoft.com/office/set-up-and-manage-access-requests-94b26e0b-2822-49d4-929a-8455698654b3).
- Who receives the request depends on site type [V] (same): Classic and Communication and modern sites without a group go to the Owners group; OneDrive and Project sites go to the Primary Site administrator; group-connected sites (including Teams) go to Group Administrators. You can also name a specific email or distribution list.
- Mail-enabled security groups can stop owners from receiving request emails [V] (same).
- Approver flow [V] (same): open the request's menu, choose the permission level to assign, optionally write a message, then Approve or Decline. Show History lists past requests. Only members of the default Owners group can use the Access Requests page.
- Bulk approval: not mentioned [NF] (same).
- Turning requests on or off: Site Sharing, Change how members can share, then Access requests toggle [V] (same). Turning off sharing does not hide the Share menu [V] (same).
- OneDrive file-level requests: a third-party blog says pending requests appear in the Share dialog for anyone who can share the item, with individual or bulk approve or decline [S] (https://m365admin.handsontek.net/onedrive-respond-access-requests-directly-share-dialog/, not fetched).
- Requester's view while waiting: [NF].

**3. Guests and tree visibility**

- Organization-scoped and Anyone links [V] (https://support.microsoft.com/en-us/office/share-files-and-folders-in-microsoft-onedrive-9fcc2f7d-de0c-4cec-93b0-a82024800c07).
- Folder sharing gives the recipient a shared folder in their OneDrive, not separate files [V] (same).
- Parent-folder visibility for recipients: [NF]. (inferred) The shared folder appears as its own item.

**4. File browser**

- View options: List, Compact list and Tiles. The layout control sits in the top menu bar, and its icon changes with the current view [V] (https://support.microsoft.com/en-us/onedrive/change-views-on-the-onedrive-website).
- Tiles show image thumbnails and previews. Image previews are limited to images under 100 MB, about 12000 by 8000 pixels [V] (same).
- The article heading says List, Grid, Compact, but the body only names List, Compact list and Tiles [V] (same).
- Sorting: on work or school accounts, sort changes are not saved after sign-out. On personal accounts, Save sort order under the Sort menu keeps the order [V] (same).
- Remembered per folder or globally: [NF] (same).
- Libraries browsing experience with list and tiles: a third-party admin blog describes a switch in OneDrive web from More places to Libraries [S] (https://m365admin.handsontek.net/?p=22175). The post's date has passed and rollout is unconfirmed.
- Keyboard, right-click, multi-select, drag-and-drop, New button, breadcrumbs, folder tree, thumbnail generation: [NF].

**5. Search**

- Official Microsoft help for OneDrive web search filters: [NF].
- A Microsoft Message Center notice describes improved OneDrive search with filters and new Location, Created by and Modified by columns [S] (https://mc.merill.net/message/MC875179). The notice is marked as expired.
- Third-party coverage describes a scope switch between All Files, My Files, Current Folder and Current Library, with filter tags [S] (https://petri.com/microsoft-onedrive-search-filters/, not fetched).
- Mobile: search covers only the open folder; search all files from the Files view [S] (https://prod.support.services.microsoft.com/en-gb/office/find-files-in-onedrive-for-android-ios-or-windows-mobile-15a3e3fc-a229-447f-99a5-cfb92cd9db9e, not fetched).

**6. Depth and path limits**

- Cloud path limit: 400 characters for the entire decoded path including the file name. Encoded forms also count toward the limit [V] (https://support.microsoft.com/en-us/onedrive/what-are-file-path-length-limits).
- Single file or folder name: 255 characters [V] (same).
- Synced local path: up to 400 characters plus a OneDrive root folder of up to 120 characters, for 520 in total. Paths over 520 show a sync error [V] (same).
- Folder nesting depth: the article sets no maximum. It advises keeping folder structures shallow because each level adds characters [V] (same).
- Items per folder: a university migration note says a single folder cannot hold more than 10,000 items [S] (https://services.northwestern.edu/TDClient/30/Portal/KB/Article/1312/Migrations-into-OneDrive-SharePoint-Known-Limitations).

**7. Editing existing PDF text**

- The browser PDF reader for OneDrive and team libraries lets you view and print. Microsoft says you cannot edit a PDF's contents there, and that you must convert it to an editable format such as .docx first [V] (https://support.microsoft.com/en-us/office/view-print-and-edit-pdfs-in-a-pdf-reader-5b2a8713-16ce-406c-a648-6978761306b3).
- Third-party coverage describes annotation tools in the OneDrive PDF viewer: ink, highlight, shapes and sticky notes, with an Edit control at top right [S] (https://office-watch.com/?p=77835, not fetched). This is annotation, not text editing. Microsoft's article addresses content editing.
- Third-party guides describe an Edit in Word conversion that makes a copy [S] (search snippets).

**8. Notifications**

- No Notify people checkbox in the OneDrive share step [V] (https://support.microsoft.com/en-us/office/share-files-and-folders-in-microsoft-onedrive-9fcc2f7d-de0c-4cec-93b0-a82024800c07).
- Sharing emails: a Microsoft OneDrive blog says sharing mail is sent from the sharing user's Exchange Online mailbox [S] (https://techcommunity.microsoft.com/t5/microsoft-onedrive-blog/update-to-sharing-emails-in-onedrive/ba-p/119172).
- Click alerts when a recipient opens a link: a third-party knowledge base describes a setting in OneDrive settings [S] (https://oryon.net/knowledge-base/article/how-to-receive-a-notification-when-someone-clicks-on-the-onedrive-share-link/, not fetched).
- Corporate filters can quarantine sharing mail [S] (search snippet).
- SharePoint access-request emails go to the owner group or admin for the site type [V] (https://support.microsoft.com/office/set-up-and-manage-access-requests-94b26e0b-2822-49d4-929a-8455698654b3).

---

### 2.5 Notion

**1. Share dialog**

- Share menu labels [V] (https://www.notion.com/help/sharing-and-permissions): Share, Publish, Invite, Remove (in the dropdown next to someone), General access, Hide in search, Link expires, Request edit access.
- General access options: Only people invited, Everyone at your workspace, Anyone on the web with link [V] (same).
- Permission levels [V] (same):
  - Full access: edit everything and share the page with anyone.
  - Can edit: edit content but not share.
  - Can comment: comment only.
  - Can view: read only, without commenting, editing or sharing.
- Scope is the page, not a folder. A subpage created inside a page takes on that page's permissions. To change it, open the subpage and change its permissions [V] (same).
- Inherited-access display: [NF].
- Link expiry: open the dropdown next to Anyone on the web with link, then choose a time or date under Link expires [V] (same).
- Public link visitors must log in to Notion to comment or edit [V] (same). Enterprise workspace owners can disable public sharing links [V] (same).
- Broadest access wins: where a user has several grants, Notion uses the broadest one [V] (same).
- Moving a shared page into the Private section removes everyone else's access on that page. Grants on its subpages remain [V] (same).
- Pages inside a default teamspace are accessible to everyone in the workspace, except restricted members [V] (same).

**2. Request access**

- A user with view or comment access opens the Share tab and uses the dropdown to Request edit access [V] (same).
- The request goes to the page creator, who can accept or ignore it. The creator sees it in their Inbox [V] (same).
- The requester is notified when it is accepted. They may need to refresh before they can edit [V] (same).
- A person with no access uses Request access to a page. That notifies the page's creators or editors [V] (same).
- Approval options beyond edit: [NF]. The request is described for edit access only.

**3. Guests versus members; tree visibility**

- Guests are people outside the workspace. A guest needs their own Notion account to access a page [V] (https://www.notion.com/help/sharing-and-permissions).
- Emails on the organization's domains are added as members, not guests [V] (same).
- Guest limits: the page says a workspace can reach its guest limit, and a workspace or teamspace setting can block guests on pages. Enterprise owners can stop members from inviting guests, in which case invitees are added as members [V] (same). No numeric guest limit is stated [V].
- Whether guests see parent pages in the tree: [NF]. (inferred) With Only people invited, a guest sees only pages shared with them.

**4. File browser**

- Sidebar sections in the home view include Recents, Favorites, Teamspaces and Agents. A Private section is visible only to you. A Teamspaces section appears when there is more than one person in the workspace [V] (https://www.notion.com/help/category/sidebar-navigation).
- Help articles include Navigate with the sidebar and Customize your sidebar [V] (same).
- Breadcrumbs: a McGill guide describes a breadcrumb strip at the top of each page [S] (https://classroom-physicists.physics.mcgill.ca/documentation/notes/quick-guide-to-using-notion/navigate-your-workspace). MakeUseOf says the top trail shows only three levels [S] (https://www.makeuseof.com/useful-navigation-features-notion-keep-organized/). Official confirmation: [NF].
- Quick Find: a third-party guide calls it the top sidebar search [S] (same MakeUseOf URL). Official: [NF].
- Grid or list views, thumbnails, selection, keyboard shortcuts, right-click menus, drag-and-drop: [NF] in the pages read.

**5. Search**

- A help article titled Search in your workspace exists [V] (https://www.notion.com/help/category/sidebar-navigation). Its body was not read [NF].
- Filters for search in the workspace: [NF].

**6. Depth and path limits**

- Nesting depth or path length: [NF] in the pages read.

**7. Editing existing PDF text**

- Notion's files page lists PDF among supported types and describes embedding a file with an Embed link so it appears like a PDF [V] (https://www.notion.com/help/images-files-and-media).
- The page does not say whether PDFs can be previewed inside the file block, and does not say whether PDF contents can be edited [NF] (same).
- Uploads are stored in Notion [V] (same).
- Sizes: Free plan uploads under 5 MB. Paid plans: PDFs under 20 MB in one section, and up to 5 GB per file in the FAQ. Not reconciled [V] (same).

**8. Notifications**

- Settings, then Notifications on desktop. On mobile: the more menu on the home page, then Settings, then My notifications [V] (https://www.notion.com/help/notification-settings).
- Notification triggers [V] (same): mentions and replies, All comments on a page, being added to a Person property in a database, reminders, and page updates.
- Email delivery [V] (same): emails go out when Notion is not open at the time, or when mobile notifications are off and a notification is unseen for five minutes. An Always send email notifications option sends emails even when the app is open.
- Workspace digests and emails about trending or recommended pages are available [V] (same).
- Notifications for pages shared with you: not a separate type in the article [NF] (same).
- A Notion bot can message you in Microsoft Teams about activity you follow [V] (same).

---

### 2.6 Egnyte

Caveat: Help Center articles returned 403 to the fetch tool. The vendor page below is [V]. Everything else is [S].

**1. Share dialog and folder permissions**

- Folder roles [V] (https://egnyte.com/admin-controls/folder-permissions):
  - Viewer: read access to folder contents, plus download and local copies.
  - Editor: Viewer rights plus edit files and upload new content, create Upload Links and create subfolders.
  - Full: Editor rights plus rename and move files and folders, and delete files, file versions and folders.
  - Owner: complete authority over folder permission management and decides how folders are shared.
  - NONE: denies access. Can only be set through the Permissions API [V] (same).
- Inheritance is on by default. To override, turn off the parent-folder permissions option. Two choices: Remove Inherited Permissions (ignore the parent's users) or Keep Existing Permissions (copy the parent's users, then change a few). With Keep Existing Permissions, later parent changes do not affect the child [V] (same).
- Conflicts [V] (same): user permissions beat group permissions; a user in several groups gets the highest level among them; sub-folder grants override parent grants; you cannot exclude one user from a group, so you lower that user's access within the group instead.
- A NONE entry is overridden if the user belongs to a group that has permission on the folder [V] (same).
- Share links, public or private, with passwords, and a Links dashboard with All Links, Shared With Me and Shared By Me tabs: [S] (https://helpdesk.egnyte.com/hc/en-us/articles/201637104-Sharing-Files-in-Egnyte, blocked for fetch; search summaries only).
- Removing a user's folder permissions deletes share links that user created. Restoring access does not restore those links [S] (https://helpdesk.egnyte.com/hc/en-us/articles/201637254-Additional-Details-on-Folder-Sharing, blocked for fetch).
- Standard users have no private folders and cannot create folder or file links [S] (search summary).

**2. Request access**

- Egnyte request-access flow: [NF] in readable sources.

**3. Guests and tree visibility**

- A folder and its files are visible only when shared with the user or with a group containing the user. Otherwise they are hidden [S] (https://helpdesk.egnyte.com/hc/en-us/articles/201637254-Additional-Details-on-Folder-Sharing, blocked for fetch).
- Only Admins and folder owners can grant access to shared folders [S] (search summary).

**4. File browser**

- A WebUI article titled Search for Files and Folders in the WebUI exists [S] (https://helpdesk.egnyte.com/hc/en-us/articles/201637724, title only).
- Auto-suggest in search offers recent searches and bookmarks [S] (https://helpdesk.egnyte.com/hc/en-us/articles/34726508178189-WebUI-Auto-Suggest-in-Search).
- Views, thumbnails, keyboard, right-click, drag-and-drop, breadcrumbs: [NF] in readable sources.

**5. Search**

- Search scope: current folder by default, or any folder in the domain. Type: files, folders or both. Modified-time filters, and an updated-by filter [S] (https://helpdesk.egnyte.com/hc/en-us/articles/201637724).
- Quick Search Filters can be saved as personal defaults, applied to every search. A lock icon saves the set [S] (https://helpdesk.egnyte.com/hc/en-us/articles/13854898782477-Quick-Search-Filters).
- Phrase search also matches hyphenated and run-together variants [S] (article 201637724 summary).

**6. Depth and path limits**

- Not found in readable sources [NF].

**7. Editing existing PDF text**

- The PDF viewer is included in all plans. PDF Editing is an optional add-on covering annotations, text editing, page manipulation and form fields. It can be bought from the Plan Details page or from sales [S] (https://helpdesk.egnyte.com/hc/en-us/articles/16517907101837-PDF-Viewing-and-Editing, blocked for fetch).
- XFA forms are not supported in the Web and Mobile PDF viewers or editors [S] (same).
- Vendor marketing says users can edit PDF text and images [S] (https://egnyte.com/products/pdf-editor, not fetched; marketing).

**8. Notifications**

- Not found in readable sources [NF].

---

## 3. Common pattern across products

Organized by the eight topics. Each line is a synthesis of section 2, with the product that shows the pattern named.

**1. Share dialog and scope.** Every product uses one share panel with a role dropdown. Scope differs. Google uses one dialog for files and folders, with folder-only options (Limit access, Viewer-only expiry) [V]. OneDrive separates link scope from people and puts Manage access in the Details pane [V]. Notion scopes sharing to a page, with subpages inheriting by default [V]. Box makes inheritance an explicit rule and errors on child changes [V]. Dropbox keeps a plain member list with three words (Can edit, Can view, Remove) [V]. Egnyte lets you turn off parent-folder inheritance on a folder, then choose between two explicit outcomes [V].

**2. Roles.** Most products use three tiers and an owner or full tier. Google: Viewer, Commenter, Editor [V]. Dropbox: Can edit, Can view [V]. Notion: Full access, Can edit, Can comment, Can view [V]. Box: Co-Owner, Editor, Viewer, plus Uploader and Previewer variants [V]. Egnyte: Viewer, Editor, Full, Owner, NONE [V]. The owner or full tier can reshare or manage permissions in every product that documents it.

**3. Inheritance and override.** Inheritance from parent to child is the default for every product that has folders. Ways of handling a child override differ: Google blocks lower child access, and says to change it at folder level [V]. Box errors on a child change and allows a higher child role [V]. Egnyte lets you break inheritance and choose to keep a copy [V]. SharePoint lets you stop inheritance [S]. OneDrive has no official inherited-display label in the article [NF].

**4. Request access.** Google: a Request edit access button on a view-only file, with an optional note, emails the owner, who grants access in the file [V]. Notion: Request edit access goes to the page creator's Inbox, who accepts or ignores [V]. SharePoint and OneDrive: site-owner queue, with the approver choosing a level, an optional message, then Approve or Decline [V]. Dropbox: a join request through the invitation link, with the owner's side unclear [V, NF]. Box: no official flow found [NF].

**5. Guests versus members.** Notion splits guests (need their own account) from members (same domain) [V]. Google offers an Organization access option and suggested recipients for work and school accounts [V]. Box limits collaborators to the item and what is beneath it [V]. Dropbox treats recipients as members with the same two roles [V]. Egnyte limits visibility to users and groups granted access [S]. Parent visibility for externals is [NF] in nearly every product.

**6. File browser.** Google documents list as the default, a toolbar grid or list toggle, and a full shortcut set [V]. OneDrive documents List, Compact list and Tiles with the layout control in the top menu bar [V]. Box documents checkbox selection with keyboard and touch rules [V]. Dropbox's grid and list behavior is community-sourced only [S]. No product in this pass documented whether the chosen view is remembered per folder or globally [NF].

**7. Search.** Google: filter chips Type, People, Modified, plus operators [V]. Dropbox: dropdown filters Folder, Type, Last modified, People, plus desktop Date and Type, with content search limited by plan [V]. Box: a filter panel with In Folder, Search Only (names versus contents), File Owner and File Type, and no OCR [V]. Egnyte: scope (current folder or domain), type, modified and updated-by filters, with saved defaults [S]. OneDrive and Notion: official search details not found [NF].

**8. Limits.** Google shared drives: 100 nested levels, 500,000 items per drive [V]. Dropbox: 260-character path recommendation and 2 TB upload ceiling [V]. OneDrive and SharePoint: 400-character cloud path, 255-character names, 520-character synced path, no stated nesting depth [V]. Box, Notion and Egnyte: official nesting and path limits not found [NF].

**9. PDF text editing.** No product's official pages in this pass describe in-place PDF text editing except Dropbox (in the browser, plan-gated, Apryse engine) [V]. Egnyte offers a PDF Editing add-on [S]. Microsoft says the OneDrive browser reader cannot edit contents and suggests converting to .docx [V]. Google's workaround is a conversion to a Doc [S]. Box annotations are an overlay [V]. Notion documents embedding only [V].

**10. Notifications.** Google: a Notify people checkbox at share, and an email to the owner on request [V]. Dropbox: follow-folder emails with batching or daily digest [V]. Box: a per-account notification email address and an admin policy [V]. Notion: a per-account notifications panel with mention, comment and reminder triggers, plus email rules and digests [V]. OneDrive: sharing mail from the sharing user's mailbox [S]. Egnyte: [NF].

---

## 4. Patterns to copy

1. **Google Drive:** view-only users get a Request edit access button with an optional note, and the owner upgrades that same file rather than re-sharing it.
2. **Google Drive:** Limit access on a folder keeps removed people in an Access removed list, so an owner can restore them without starting over.
3. **Google Drive:** folder-level expiry is offered only for Viewer grants and capped at one year, a sensible default for outside firms.
4. **Box:** inheritance is explicit, so a grant on a parent applies everywhere beneath, and changing an inherited role at a child throws an error instead of silently diverging.
5. **Box:** annotations are a layer over the preview that never changes the source file, and they are logged in the File Activity pane.
6. **Dropbox:** a three-word role vocabulary (Can edit, Can view, Remove) and an owner switch that stops members from inviting others.
7. **OneDrive:** the People with existing access link scope is meant for people who already have access, which makes it a re-share option that should not widen access (inferred from Microsoft's wording).
8. **SharePoint (Microsoft 365):** the approver picks the permission level, adds an optional message, then Approves or Declines, with a Show History view of past requests.
9. **Notion:** Request edit access routes to the page creator's Inbox, the requester is notified on approval, and public links can carry a Link expires setting.
10. **Egnyte:** breaking inheritance offers two explicit choices, Remove Inherited Permissions or Keep Existing Permissions, so the admin sees what happens to the parent's users.

---

## 5. Traps to avoid

1. **Egnyte:** a NONE entry is overridden by any group that has permission on the folder, so a deny does not block a user who is in an allowed group.
2. **Notion:** the broadest grant wins, and moving a shared page to Private removes others' access on that page only, leaving subpage grants in place.
3. **Google Drive:** inside a shared folder the folder's settings override file-level choices, and Drive can auto-apply limited access to a file that cannot be re-added once turned off.
4. **OneDrive:** the 400-character path limit counts encoded characters, so names with spaces hit the limit sooner than the visible length suggests.
5. **Dropbox:** changing default link settings as an admin does not touch existing links, and downloads cannot be disabled for direct sharing, so use shared links for download control.
