"""After the box editor check: does a saved version still hold the words it replaced in its text layer?

Run in the throwaway instance's environment (scripts/check_boxeditor.sh does it). For every file in the check
room with more than one version, reads version 1 and the newest version as the server stores them, extracts
their text with PDFium, and prints which of the replaced words ("312") are still in the newest version's text.
In-place edits should leave none; cover edits leave them under the cover.
"""
import os, sys
import psycopg
import pypdfium2 as pdfium
sys.path.insert(0, os.getcwd())
from dataroom.config import Settings
from dataroom.crypto import Master, decrypt_bytes
from dataroom.storage import LocalStore

OLD = ["312 people"]
dsn = os.environ["VDR_OWNER_DSN"]; assert "dataroom_test" in dsn
st = Settings.from_env(); store, master = LocalStore(st.store_dir), Master(st.master_key)


def text(pdf: bytes) -> str:
    d = pdfium.PdfDocument(pdf)
    try:
        return "\n".join(d[i].get_textpage().get_text_range() for i in range(len(d)))
    finally:
        d.close()


with psycopg.connect(dsn) as c:
    c.execute("set search_path = vdr, public")
    rows = c.execute("""select f.id, f.name, fv.version, fv.storage_key, fv.wrapped_key, fv.aad, fv.source
                        from file f join file_version fv on fv.file_id = f.id
                        where f.version > 1 and fv.version in (1, f.version) order by f.name, fv.version""").fetchall()
bad = 0
for fid, name, v, key, wrapped, aad, source in rows:
    t = " ".join(text(decrypt_bytes(store.get(key), master, bytes(wrapped), aad)).split())
    left = [w for w in OLD if w in t]
    print(f"TEXTLAYER {name} v{v} ({source}): old words {'present: ' + ', '.join(left) if left else 'absent'}; '334 people' {'present' if '334 people' in t else 'absent'}")
    if v > 1 and left:
        bad += 1
print(f"TEXTLAYER {bad} saved version(s) still hold replaced words")
