"""Seed the throwaway stress instance (scripts/stress/run.sh) on a TEST database. Never live.

    seed.py BASE_URL OUT_DIR LPS WARM

- The schema is dropped and migrated from this tree (the owner DSN must end in dataroom_test or dataroom_test2).
- Surge staff: 1 admin and 20 uploaders. LPs: LPS outside people in 40 firms, all members of one room group
  with the terms accepted (as if each had accepted their invitation).
- Documents, uploaded through the API as staff and published: a 2-page quarterly report (text and a chart on
  every page), a 12-page CIM, and 8 searchable memos.
- WARM LPs get a ready marked copy of the quarterly report, as if they had opened it before: one copy is built
  for real (the robust layer), and the others are its pages sealed again under their own copy ids
  (copies._reseal). Their robust layer carries the first copy's code, which does not matter for load: every
  page is still decrypted, decoded, marked and encoded per person exactly as in production. This is how 500
  readers are given copies in seconds instead of the 90 minutes the marks pool would take.
- Writes OUT_DIR/users.csv (email, role) and OUT_DIR/seed.json (ids, sizes, timings).
"""
from __future__ import annotations

import csv
import io
import json
import os
import sys
import time
from pathlib import Path

import psycopg

HERE = Path(__file__).resolve()
TREE = HERE.parents[2]
sys.path.insert(0, str(TREE / "backend"))
sys.path.insert(0, str(TREE / "backend" / "tests"))

import httpx  # noqa: E402

BASE, OUT, LPS, WARM = sys.argv[1], Path(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
OWNER = os.environ["VDR_OWNER_DSN"]
assert OWNER.rsplit("/", 1)[-1] in ("dataroom_test", "dataroom_test2"), "refusing: not a test database"
H = {"x-requested-with": "dataroom"}
SURGE = "00000000-0000-4000-a000-000000000001"


def sql(q, args=(), many=None):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        if many is not None:
            with c.cursor() as cur:
                cur.executemany(q, many)
            return None
        cur = c.execute(q, args)
        return cur.fetchall() if cur.description else None


def sign_in(email: str) -> httpx.Client:
    cl = httpx.Client(base_url=BASE, headers=H, timeout=120)
    code = cl.post("/api/auth/start", json={"email": email}).json()["dev_code"]
    assert cl.post("/api/auth/verify", json={"email": email, "code": code}).status_code == 200
    return cl


def report_pdf(path: Path, pages: int, title: str, words: list[str]) -> Path:
    """Pages with a heading, 30 lines of text and a bar chart picture: closer to a real report than plain text."""
    import pikepdf
    from PIL import Image, ImageDraw
    pdf = pikepdf.Pdf.new()
    font = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica))
    for i in range(pages):
        im = Image.new("RGB", (900, 360), "white")
        d = ImageDraw.Draw(im)
        for k in range(12):
            h = 40 + (k * 37 + i * 53) % 280
            d.rectangle([40 + k * 70, 340 - h, 90 + k * 70, 340], fill=(9, 27 + k * 9, 67 + k * 12))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
        img = pikepdf.Stream(pdf, buf.getvalue(), Type=pikepdf.Name.XObject, Subtype=pikepdf.Name.Image, Width=900, Height=360,
                             ColorSpace=pikepdf.Name.DeviceRGB, BitsPerComponent=8, Filter=pikepdf.Name.DCTDecode)
        text = "".join(f"1 0 0 1 60 {700 - 15 * k} Tm (Line {k + 1}: {words[(i * 30 + k) % len(words)]} revenue EBITDA "
                       f"capital call distribution NAV {1000 + 37 * k + i}) Tj " for k in range(30))
        content = (f"BT /F1 20 Tf 1 0 0 1 60 740 Tm ({title} page {i + 1}) Tj ET BT /F1 10 Tf {text}ET "
                   f"q 480 0 0 192 66 40 cm /Im1 Do Q").encode()
        pdf.pages.append(pikepdf.Page(pikepdf.Dictionary(
            Type=pikepdf.Name.Page, MediaBox=[0, 0, 612, 792],
            Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font), XObject=pikepdf.Dictionary(Im1=img)),
            Contents=pdf.make_stream(content))))
    pdf.save(path)
    return path


def wait_ready(cl, uploads: list[str], timeout=900) -> dict:
    t0, left, out = time.time(), set(uploads), {}
    while left and time.time() - t0 < timeout:
        for u in list(left):
            r = cl.get(f"/api/uploads/{u}").json()
            if r["stage"] in ("ready", "held", "failed", "cancelled"):
                out[u] = r
                left.discard(u)
        time.sleep(0.5)
    assert not left, f"uploads not ready: {left}"
    return out


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in sorted((TREE / "db" / "migrations").glob("*.sql")):
            c.execute(m.read_text())
    sql("insert into org (id, name, domain) values (%s, 'Surge Private Equity', 'surge.example')", (SURGE,))
    staff = [("admin@surge.example", "Admin", "staff")] + [(f"staff{k:02d}@surge.example", f"Staff {k}", "staff") for k in range(1, 21)]
    sql("insert into account (email, name, org_id, is_staff) values (%s, %s, %s, true)", many=[(e, n, SURGE) for e, n, _ in staff])
    firms = [(f"LP Firm {k:02d}", f"lp{k:02d}.example") for k in range(40)]
    sql("insert into org (name, domain) values (%s, %s)", many=firms)
    lps = [(f"lp{k:04d}@lp{k % 40:02d}.example", f"LP {k:04d}", f"lp{k % 40:02d}.example") for k in range(LPS)]
    sql("insert into account (email, name, org_id) select %s, %s, id from org where domain = %s", many=lps)
    seeded_accounts = time.time() - t0

    admin = sign_in("admin@surge.example")
    room = admin.post("/api/rooms", json={"name": "Fund III LP room", "kind": "deal"}).json()["id"]
    folders = {f["name"]: f["id"] for f in admin.get(f"/api/rooms/{room}").json()["folders"]}
    fin = folders["Financials"]
    group = admin.post(f"/api/rooms/{room}/groups", json={"name": "Fund III LPs", "days": 365}).json()["id"]
    admin.patch(f"/api/groups/{group}", json={"can_ask": True})
    admin.put(f"/api/folders/{fin}/perms/{group}", json={"level": "view"})
    sql("""insert into membership (group_id, account_id, status, terms_accepted_at)
           select %s, id, 'active', now() from account where not is_staff""", (group,))
    sql("update app_settings set page_rate = 200")                    # the highest the setting allows: the test measures the server, not the limit

    tmp = OUT / "docs"
    tmp.mkdir(exist_ok=True)
    words = ["Willow", "Harbor", "Alder", "Cedar", "Northgate", "Brookfield", "Summit", "Granite", "Juniper", "Maple"]
    docs = {"report": report_pdf(tmp / "Fund III Q3 report.pdf", 2, "Fund III Q3 report", words),
            "cim": report_pdf(tmp / "Project Cedar CIM.pdf", 12, "Project Cedar CIM", words)}
    for k in range(8):
        docs[f"memo{k}"] = report_pdf(tmp / f"Memo {k}.pdf", 2, f"Memo {k} {words[k]}", words[k:] + words[:k])
    # the upload storm's mix (locustfile Uploader): PDFs of 2 to 8 pages, Word, Excel, PowerPoint, photos
    mix = OUT / "mix"
    mix.mkdir(exist_ok=True)
    for k, n in enumerate((2, 4, 8)):
        report_pdf(mix / f"Board pack {k}.pdf", n, f"Board pack {k}", words)
    from samples import image_samples, office_samples
    made = {**office_samples(OUT / "office"), **image_samples(OUT / "images")}
    for ext in ("docx", "xlsx", "pptx", "jpg", "png"):
        (mix / f"sample.{ext}").write_bytes(made[ext].read_bytes())
    ids, ups = {}, {}
    t = time.time()
    for name, path in docs.items():
        r = admin.post(f"/api/folders/{fin}/files", files={"file": (path.name, path.read_bytes(), "application/pdf")}).json()
        ids[name], ups[name] = r["id"], r["upload_id"]
    wait_ready(admin, list(ups.values()))
    uploaded = time.time() - t
    for fid in ids.values():
        assert admin.post(f"/api/files/{fid}/publish").json() == {"status": "published"}

    # wait for the spares (one per file) and the search reading
    t = time.time()
    while time.time() - t < 1800:
        left = sql("select count(*) from job where status in ('queued', 'running') and kind in ('mark_copy', 'index')")[0][0]
        if not left:
            break
        time.sleep(2)
    spares = time.time() - t

    # warm copies of the quarterly report
    from dataroom import copies
    from dataroom.crypto import Master
    from dataroom.storage import LocalStore
    store, master = LocalStore(os.environ["VDR_STORE_DIR"]), Master.from_env()
    src = sql("select id::text, code from marked_copy where file_id = %s and status = 'ready' and account_id is null limit 1", (ids["report"],))[0]
    pages = sql("select pages, version from file where id = %s", (ids["report"],))[0]
    t = time.time()
    warm = [row[0] for row in sql("select id::text from account where not is_staff order by email limit %s", (WARM,))]
    rows = []
    for k, acc in enumerate(warm):
        cid = sql("""insert into marked_copy (file_id, version, code, status, pages_done, account_id, assigned_at, ready_at, fresh)
                     values (%s, %s, new_code(), 'ready', %s, %s, now(), now(), true) returning id::text""",
                  (ids["report"], pages[1], pages[0], acc))[0][0]
        for n in range(1, pages[0] + 1):
            copies._reseal(store, master, src[0], cid, n)
        rows.append(cid)
    sql("update marked_copy set bytes = %s where file_id = %s and account_id is not null", (store.size(f"copies/{src[0]}"), ids["report"]))
    cloned = time.time() - t
    base_bytes = store.size(f"copies/{src[0]}")

    with (OUT / "users.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["email", "role", "warm_copy"])
        for e, _, r in staff:
            w.writerow([e, "staff", ""])
        warm_set = set(warm)
        acc_ids = dict((e, str(i)) for e, i in sql("select email, id from account where not is_staff"))
        for e, _, _ in lps:
            w.writerow([e, "lp", "yes" if acc_ids[e] in warm_set else ""])
    info = {"room": room, "group": group, "folders": folders, "files": ids, "lps": LPS, "warm": WARM,
            "report_pages": pages[0], "report_copy_bytes": base_bytes,
            "seconds": {"accounts": round(seeded_accounts, 1), "upload_10_pdfs_to_ready": round(uploaded, 1),
                        "spares_and_index": round(spares, 1), f"clone_{WARM}_copies": round(cloned, 1), "total": round(time.time() - t0, 1)}}
    (OUT / "seed.json").write_text(json.dumps(info, indent=1))
    print(json.dumps(info))


if __name__ == "__main__":
    main()
