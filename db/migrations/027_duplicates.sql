-- 027: duplicate uploads (13 Nov 2026).
--
-- Before an upload, the page asks whether the same file is already in the room (byte for byte, the
-- sha256 of the file as uploaded, which file.sha256 already holds for the current version) and
-- whether the folder it goes to already has a file of that name. The question is read as the person
-- asking, so row-level security decides what can be named: a file they cannot see is never mentioned.
-- Staff also get a list of identical files in the room (Files, Duplicates).
--
-- The number was set aside for "ZIP unpacking and duplicates". ZIP unpacking was dropped (Ram,
-- 13 Nov 2026: "we will not allow any .zip files"); archives are refused in dataroom/pipeline.py and
-- need nothing here.
set search_path = vdr, public;

-- Identical files in a room: the pre-upload check and the Duplicates list.
create index if not exists file_room_sha on file (room_id, sha256)
  where sha256 is not null and status not in ('removed', 'blocked', 'checking');
-- The same name in a folder (case does not count, as on Windows, macOS and in Drive).
create index if not exists file_folder_name on file (folder_id, lower(name)) where status <> 'removed';
