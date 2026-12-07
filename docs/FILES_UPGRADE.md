# Files upgrade: what ShareFile has that we did not (plan, 12 Nov 2026)

Ram, 12 Nov 2026, after Alex's ShareFile walkthrough: build the things ShareFile does that the data room does not. Folder handling is the weakest part of the app and must become easy. Every new component goes into the Figma file first (file `g9joEvDrdLNa5nTJlcCMMR`), and the app follows the file.

Ram's earlier picks still stand:
- a Portfolio company room type;
- downloads are a marked PDF only, switched on per folder by staff;
- access stays one row per firm, and a firm can be expanded to set one person differently.

Not copied from ShareFile:
- the per-person grid of seven checkboxes;
- Tutorials, Shortcuts, the Templates catalog, Projects, File Box and the Inbox;
- Clone user.

## Features

1. **Subfolders.**
   - Folders nest to any depth (changed 12 Nov, migration 015; it was 4 levels).
   - A subfolder inherits access from its parent. On a subfolder, each firm's choice is Same as parent folder (showing what that is), No access, View only, Edit or Upload.
   - Subfolders show in two places:
     - in the folder column as a tree, with chevrons to open and close it, animated;
     - at the top of the file list as folder rows, as in Drive. Double-click opens one.
2. **Folder management.**
   - **New folder:** typed in place in the column. Enter makes it, Esc cancels. No dialog.
   - **New subfolder, Rename, Delete:** from a ⋯ menu on the folder row, and from right-click. Rename is in place.
   - **Delete:** only for an empty folder (no files, no subfolders). It asks to confirm, and it's the only red item.
   - **Reorder and move:** drag a folder up or down, or onto another folder to put it inside.
   - **Move files:** drag one or several files onto a folder in the column.
   - **Numbering:** worked out from position (1, 1.2, 1.2.3), like the file numbers already are. It counts only the folders the viewer can see, so the numbers never skip and never hint that hidden folders exist. A name that starts with its own number ("01 Financials") gets no extra number. New rooms' templates drop the typed numbers.
   - **Moving a file still makes it unpublished.** The row says so ("Unpublished after the move").
3. **Upload a folder.**
   - The Upload button becomes a menu: Files, Folder.
   - You can also drop a folder from the desktop.
   - The folder tree is rebuilt as subfolders of the open folder, and every file goes through the usual checks.
4. **Select several files.**
   - Each row has a checkbox, the header has a select-all box, and shift-click selects a range.
   - With one or more rows selected, a bar replaces the column headers: "3 selected", then Publish, Unpublish, Move, Download, Delete (red), and Clear.
   - Outside people get only Download, and only where downloads are on.
5. **File list columns.**
   - Staff see Name, Status, Size, Added by and Modified. Outside people see Name, Size and Modified.
   - Clicking a header sorts by it, and the browser remembers the choice.
   - Folder rows show their total size.
6. **Search everything.**
   - A search field at the top of the main sidebar. "/" focuses it.
   - It searches file and folder names in every room the person can see, and nothing else.
   - Results are grouped by room, each with its folder path. Opening a result opens the file, or the folder in its room.
7. **Starred.**
   - A star on any file or folder row (shown on hover, and kept once starred).
   - Starred items appear on Home, for both staff and outside people.
8. **Home.**
   - Outside people: Home gets "Recent files" (the last 8 they opened, with their path) and "Starred" above their rooms.
   - Staff: the same two strips go above the Rooms table.
9. **A simpler outside view.**
   - The left "Shared by Surge / Your access" panel goes, because it repeated the folder column.
   - The room header line carries the access end date and an Ask Surge button.
   - The view becomes two columns: the folder tree and the file list. The selected file's details slide in at the right only when a file is selected.
10. **Downloads (marked PDF).**
    - Staff switch a folder's Downloads setting between Off and Marked PDF in the folder panel. Subfolders inherit it unless set.
    - Outside people then get a Download button on files in it, in the list and in the viewer. They receive a PDF of their own marked copy: the same mark and dots as on screen.
    - Every download is logged.
    - Staff can always download, and they get the original as uploaded.
11. **Folder and room alerts.**
    - In the folder panel, staff see "Email me when someone:" with three boxes: Opens a file, Downloads, Uploads. It covers the subfolders too.
    - The same three boxes on the room Overview cover the whole room.
    - At most one email per person per folder every 12 hours, like the per-file alert.
12. **Share a file with a new email.**
    - The Share dialog's "Add people" field takes any email address. For someone not yet in the room it offers "Invite to this file only", with View only or Edit and an optional end date.
    - They get an invitation and must sign in. There are no anonymous links.
    - Behind it, they join a group named after their firm that has no folder access.
13. **Notify people.**
    - After Publish, or after adding a new version, a toast offers "Notify N people".
    - It opens a small dialog: who will get it, and an optional note.
    - One email per person names the file and links to it. The file is never attached.
    - The file's ⋯ menu also has Notify people.
14. **Portfolio company room type.**
    - New room offers Deal, Investor or Portfolio company.
    - The template has two folders:
      - Reports from Surge: the company can view it.
      - Reports to Surge: the company uploads there.
    - Each upload from the company goes into a subfolder for its month ("2026-11"), made when needed.
    - The person who makes the room gets an upload alert on it.
15. **Who exactly can see a folder.**
    - In the folder panel, each firm row expands to show its people, each with their own level.
    - A person can be set to Same as firm, No access, View only or Edit.
    - A person set differently shows a small dot on the firm row.
16. **Time zone.**
    - Account page: Time zone, defaulting to the browser's.
    - Every date and time in the app shows in it.

## Data (migration 014)
- `folder.parent_id` (same room, no loops, any depth since 015), `folder.downloads boolean` (null means inherit; a top folder with null means off), `folder.removed_at`.
- `folder_perm.level` may be null: an explicit "No access" on a subfolder. No row means "same as parent".
- `folder_person_perm(folder_id, account_id, level null = no access, can_edit)`: one person set differently from their firm.
- `folder_level_core(folder, person, groups)`:
  - the nearest entry for the person, on the folder or any folder above it, decides;
  - otherwise, for each group, the nearest entry on the folder or above it, and the highest of those.
  - `can_view`, `can_upload`, `my_level`, `file_level_core` and `file_edit_core` all read through it.
- `star(account_id, file_id | folder_id)`, `alert(room_id, folder_id null = whole room, account_id, on_open, on_download, on_upload)`, `alert_sent` for the 12-hour limit.
- `room.kind` adds `portfolio`; `app_settings.portfolio_folders`, `portfolio_upload_folder`.
- `account.time_zone`.

## API (new or changed)
- `GET /api/rooms/{rid}`: folders gain `parent_id`, `position`, `downloads` (effective), `size`; for staff also `downloads_set` (own value), `alert` (mine: on_open, on_download, on_upload). Files gain `added_by` (staff only), `starred`, `can_download`. Staff `perms` rows may have level `none` (explicit no access). New staff `person_perms`: [{folder_id, account_id, level}]. Staff `room_alert`.
- `POST /api/rooms/{rid}/folders` {name, parent_id?} returns {id}.
- `PATCH /api/folders/{fid}` {name?, parent_id? ("" for top), after_id? (place after this sibling, "" for first), downloads? (true, false, or null for inherit)}.
- `DELETE /api/folders/{fid}`: empty folders only (409 otherwise).
- `PUT /api/folders/{fid}/perms/{gid}` {level: "upload" | "view" | "edit" | "none" | null}. null means same as parent (delete the row). "none" means explicit no access (subfolders only).
- `PUT /api/folders/{fid}/people/{aid}` {level: "view" | "edit" | "none" | null}. null means same as firm.
- `GET /api/folders/{fid}/people`: staff only: every person in the room's groups with their firm, their effective level here and whether it is set on them.
- `PUT /api/alerts` {room_id, folder_id?, on_open, on_download, on_upload}.
- `PUT /api/stars` {file_id? | folder_id?, on: bool}. `GET /api/home` returns {recent: [...], starred: [...]}, each with room, path, kind and id.
- `GET /api/search?q=` returns {rooms: [{id, name, folders: [{id, name, path}], files: [{id, name, path, folder_id}]}]}.
- `GET /api/files/{id}/download`: the marked PDF (outside people), or the original (staff). 202 {status: "preparing"} while the copy is being made.
- `POST /api/files/{id}/notify` {note?} returns {sent}. `GET /api/files/{id}/notify` returns {people: [{name, email, org}]} (who would get it).
- `POST /api/files/{id}/share/email` {email, name?, level: "view" | "edit", ends_at?} returns {account_id}.
- `POST /api/rooms` kind may be `portfolio`.
- `PATCH /api/me` {time_zone}. `GET /api/me` returns time_zone.
