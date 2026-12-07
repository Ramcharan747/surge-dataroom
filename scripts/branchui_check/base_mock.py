"""Copied from the Files v2 check mock (12 Nov); package J imports it from mockb.py.
Throwaway data room API for Files v2 screenshots: Project Willow, the demo data of the Files v2 frames.
In memory only, no database. Serves the built frontend from DIST and the /api the Files tab needs."""
import json, re, sys, uuid
from datetime import datetime, timezone, timedelta
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs

DIST = Path(sys.argv[1]); PORT = int(sys.argv[2])
now = datetime.now(timezone.utc)
iso = lambda d: d.isoformat()
ago = lambda **k: iso(now - timedelta(**k))
LOG = []
ROOM, RNAME = "r1", "Project Willow"
PERMS = ["rooms.create", "files.upload", "files.publish", "files.delete", "files.share", "files.edit", "files.create", "files.redact", "people.access", "people.invite", "oversight.activity", "questions.answer"]
ACC = {
    "maya": {"id": "a_maya", "name": "Maya Kent", "email": "maya@surge.example", "is_staff": True, "role": "admin", "role_name": "Admin", "all_rooms": True, "perms": PERMS, "org": "Surge Private Equity", "time_zone": None},
    "jane": {"id": "a_jane", "name": "Jane Okafor", "email": "jane@northgate.example", "is_staff": False, "role": None, "perms": [], "org": "Northgate Capital", "time_zone": None, "group": "g2"},
    "anna": {"id": "a_anna", "name": "Anna Berg", "email": "anna@brightwater.example", "is_staff": False, "role": None, "perms": [], "org": "Brightwater Partners", "time_zone": None, "group": None},
}
me = {"who": "maya"}
STAR = {"maya": {"x4", "f5"}, "jane": set(), "anna": {"x4"}}

def F(i, name, parent=None, pos=0, inbox=False, dl=False): return {"id": i, "name": name, "is_inbox": inbox, "parent_id": parent, "position": pos, "dl": dl}
folders = [F("f1", "Financials", None, 0), F("f11", "Monthly accounts", "f1", 0, dl=True), F("f111", "2026", "f11", 0), F("f1111", "Q1 packs", "f111", 0), F("f1112", "Q2 packs", "f111", 1),
           F("f1113", "Q4 packs and board materials", "f111", 2), F("f11131", "Board", "f1113", 0), F("f11132", "Lender packs", "f1113", 1), F("f112", "2025", "f11", 1),
           F("f12", "Audit", "f1", 1), F("f13", "Tax", "f1", 2), F("f2", "Legal", None, 1), F("f3", "Commercial", None, 2), F("f4", "HR", None, 3),
           F("f5", "Operations", None, 4), F("f51", "Monthly KPIs", "f5", 0), F("f6", "Seller uploads", None, 5, inbox=True)]
def FI(i, name, folder, status="published", mb=1.0, by="Maya Kent", made=None, mod=None, modby=None, pages=12, version=1):
    return {"id": i, "folder_id": folder, "name": name, "kind": name.rsplit(".", 1)[-1], "status": status, "version": version, "updated_at": mod, "pages": pages,
            "bytes": int(mb * 1e6), "created_at": made or ago(days=12), "published_at": None, "block_reason": None, "mine": False, "questions": True,
            "added_by": by, "modified_by": modby or by}
files = [
    FI("x3", "Management accounts Sep 2026.pdf", "f11", mb=2.4, made=ago(days=34), pages=22),
    FI("x4", "Management accounts Oct 2026.pdf", "f11", mb=2.6, by="Jacob Lee", made=ago(days=11), mod=ago(hours=2), modby="Jacob Lee", pages=24, version=2),
    FI("x5", "Cash flow forecast.xlsx", "f11", mb=0.412, made=ago(days=10, hours=6), mod=ago(days=1), pages=3),
    FI("x6", "Debt schedule.xlsx", "f11", "review", mb=0.188, by="Jane Okafor", made=ago(days=10, hours=4), mod=ago(hours=5), pages=2),
    FI("x7", "Board presentation Oct.pptx", "f11", mb=8.1, made=ago(days=10), pages=18),
    FI("x8", "Bank statements Q3.pdf", "f11", mb=5.9, made=ago(days=9), pages=40),
    FI("x9", "Site visit photo.jpg", "f11", "unpublished", mb=3.2, by="Jacob Lee", made=ago(days=8), pages=1),
    FI("y1", "Monthly cash report.xlsx", "f1111", mb=0.3), FI("y2", "Q1 pack.pdf", "f1111", mb=1.9), FI("y3", "Q1 covenant test.xlsx", "f1111", mb=0.1),
    FI("y4", "Q2 pack.pdf", "f1112", mb=2.0), FI("y5", "Q2 covenant test.xlsx", "f1112", mb=0.1), FI("y6", "Q2 commentary.docx", "f1112", mb=0.2),
    FI("y7", "Lender pack Oct.pdf", "f11132", mb=1.2), FI("y8", "Lender pack Sep.pdf", "f11132", mb=1.1),
    FI("z1", "Audited accounts 2025.pdf", "f12", mb=3.3), FI("z0", "Statutory accounts and directors report for the year ended 31 December 2025, signed copy with notes.pdf", "f12", mb=4.1, mod=ago(days=1), version=2), FI("z2", "Management letter 2025.pdf", "f12", mb=0.4),
    FI("z3", "Corporation tax return 2025.pdf", "f13", mb=0.9), FI("z4", "Tax computations.xlsx", "f13", mb=0.2),
    FI("l1", "Articles of association.pdf", "f2", mb=0.5), FI("l2", "Share purchase agreement draft.docx", "f2", "unpublished", mb=0.3),
    FI("c1", "Customer contracts summary.pdf", "f3", mb=0.8), FI("o1", "KPI pack Oct.xlsx", "f51", mb=0.2), FI("o2", "Site list.xlsx", "f5", mb=0.1), FI("o3", "Org chart.pdf", "f5", mb=0.2),
]
groups = [{"id": "g1", "name": "Halcyon Capital", "people": 2, "access_ends_at": iso(now + timedelta(days=28)), "requires_terms": True, "can_ask": True, "sees_firm": True},
          {"id": "g2", "name": "Northgate Capital", "people": 4, "access_ends_at": iso(now + timedelta(days=28)), "requires_terms": True, "can_ask": True, "sees_firm": True},
          {"id": "g3", "name": "Office check", "people": 1, "access_ends_at": None, "requires_terms": False, "can_ask": False, "sees_firm": False}]
gperm = {("f1", "g2"): "view", ("f13", "g2"): "none", ("f11", "g1"): "edit", ("f1", "g3"): "view", ("f11", "g3"): "none", ("f13", "g1"): "none", ("f13", "g3"): "none"}
pperm = {}          # (folder, account) -> level
fperm = [{"file_id": "x4", "account_id": "a_anna", "level": "view", "name": "Anna Berg", "email": "anna@brightwater.example", "org": "Brightwater Partners"}]
PEOPLE = {"g1": [("a_luis", "Luis Ortega"), ("a_priya", "Priya Shah")], "g2": [("a_jane", "Jane Okafor"), ("a_tom", "Tom Reyes"), ("a_ken", "Ken Ito"), ("a_sam", "Sam Lowe")], "g3": [("a_oc", "Office check")]}
REQS = [
    {"id": "q1", "file_id": None, "folder_id": "f11", "want": "view", "note": "Need the 2025 packs for the model.", "status": "open", "granted": None, "message": None,
     "created_at": ago(hours=2), "decided_at": None, "account_id": "a_ana", "name": "Ana Ruiz", "email": "ana@brightwater.example", "org": "Brightwater Partners", "decided_by": None, "item_name": "Monthly accounts"},
    {"id": "q0", "file_id": "x4", "folder_id": None, "want": "edit", "note": None, "status": "approved", "granted": "edit", "message": None, "created_at": ago(days=12), "decided_at": "2026-11-03T10:00:00+00:00",
     "account_id": "a_tom", "name": "Tom Reyes", "email": "tom@northgate.example", "org": "Northgate Capital", "decided_by": "Maya Kent", "item_name": "Management accounts Oct 2026.pdf"},
    {"id": "qk", "file_id": None, "folder_id": "f11", "want": "view", "note": None, "status": "declined", "granted": None, "message": None, "created_at": ago(days=17), "decided_at": "2026-10-28T10:00:00+00:00",
     "account_id": "a_ken", "name": "Ken Ito", "email": "ken@northgate.example", "org": "Northgate Capital", "decided_by": "Jacob Lee", "item_name": "Monthly accounts"},
]
by = lambda: {f["id"]: f for f in folders}

def gsrc(fid, gid):
    """(level, source folder) for a group on a folder: the nearest folder with a setting."""
    b = by(); n = b.get(fid)
    while n:
        if (n["id"], gid) in gperm: lv = gperm[(n["id"], gid)]; return (None if lv == "none" else lv), n["id"]
        n = b.get(n["parent_id"])
    return None, None
def glevel(fid, gid): return gsrc(fid, gid)[0]
def path(fid):
    b = by(); out = []
    while fid and fid in b: out.insert(0, b[fid]["name"]); fid = b[fid]["parent_id"]
    return out
def visible_folders(acc):
    if acc["is_staff"]: return [f["id"] for f in folders]
    g = acc.get("group")
    return [f["id"] for f in folders if g and glevel(f["id"], g)]
def payload():
    acc = ACC[me["who"]]; staff = acc["is_staff"]; vis = set(visible_folders(acc)); st = STAR[me["who"]]
    fo, fi = [], []
    for f in folders:
        if f["id"] not in vis: continue
        lv = "edit" if staff else glevel(f["id"], acc["group"])
        fo.append({"id": f["id"], "name": f["name"], "is_inbox": f["is_inbox"], "parent_id": f["parent_id"] if (staff or f["parent_id"] in vis) else None, "position": f["position"],
                   "my_level": lv, "can_upload": staff or f["is_inbox"], "downloads": f["dl"], "starred": f["id"] in st})
    for x in sorted(files, key=lambda x: x["created_at"]):
        mine = [p for p in fperm if p["file_id"] == x["id"] and p["account_id"] == acc["id"]]
        if not staff and (x["status"] != "published" or (x["folder_id"] not in vis and not mine)): continue
        d = dict(x, starred=x["id"] in st, my_level="edit" if staff else "view", my_edit=staff, can_download=staff or by()[x["folder_id"]]["dl"])
        if not staff:
            d.pop("added_by"); d.pop("modified_by")
            if x["folder_id"] not in vis: d["folder_id"] = "shared"
        fi.append(d)
    if not staff and any(x["folder_id"] == "shared" for x in fi):
        fo.append({"id": "shared", "name": "Shared with you", "is_inbox": False, "my_level": "view", "can_upload": False, "parent_id": None, "position": 10**6, "downloads": False, "starred": False})
    cnt = {}
    for x in fo:
        if x["parent_id"]: cnt[x["parent_id"]] = cnt.get(x["parent_id"], 0) + 1
    for x in fi: cnt[x["folder_id"]] = cnt.get(x["folder_id"], 0) + 1
    for x in fo: x["item_count"] = cnt.get(x["id"], 0)
    r = {"room": {"id": ROOM, "name": RNAME, "kind": "deal", "stage": "Live", "portal_deal_id": None, "closed_at": None, "created_at": ago(days=40), "created_by_name": "Maya Kent",
                  "qa_enabled": True, "qa_firm_shared": False, "default_access_days": None, "own_terms": False}, "is_staff": staff, "folders": fo, "files": fi}
    if staff:
        r.update({"can": PERMS, "rules": {"idle_minutes": 15, "page_rate": 60}, "access_days": 30, "groups": groups,
                  "perms": [{"folder_id": k[0], "group_id": k[1], "level": v} for k, v in gperm.items()],
                  "effective": [{"folder_id": f["id"], "group_id": g["id"], "level": glevel(f["id"], g["id"])} for f in folders for g in groups],
                  "person_perms": [{"folder_id": k[0], "account_id": k[1], "level": v} for k, v in pperm.items()], "downloads_set": {"f11": True}, "alerts": [],
                  "orgs": [{"id": "o" + g["id"], "name": g["name"]} for g in groups], "checks": {},
                  "open_requests": [{k: q[k] for k in ("id", "file_id", "folder_id", "want")} for q in REQS if q["status"] == "open"]})
    else:
        r.update({"can_ask": True, "access_ends_at": iso(now + timedelta(days=28)),
                  "my_requests": [{k: q[k] for k in ("id", "file_id", "folder_id", "want", "created_at")} for q in REQS if q["status"] == "open" and q["account_id"] == acc["id"]]})
    return r

def svg_thumb(x):
    k = x["kind"]
    if k in ("jpg", "jpeg", "png"):
        return """<svg xmlns="http://www.w3.org/2000/svg" width="240" height="160" viewBox="0 0 240 160"><rect width="240" height="160" fill="#eef6f3"/><circle cx="196" cy="34" r="16" fill="#fbf1dc"/>
<path d="M0 160 L70 70 L120 130 L170 80 L240 150 V160Z" fill="#bcdcd4"/></svg>"""
    if k in ("xlsx", "xls", "csv"):
        rows = "".join(f'<line x1="14" x2="226" y1="{30+i*22}" y2="{30+i*22}" stroke="#d9dde5"/>' for i in range(13))
        cols = "".join(f'<line y1="20" y2="300" x1="{x}" x2="{x}" stroke="#d9dde5"/>' for x in (80, 150))
        cells = "".join(f'<rect x="{22 + (i % 3) * 68}" y="{37 + (i // 3) * 22}" width="{30 + (i * 7) % 20}" height="5" rx="1" fill="#9aa3b5"/>' for i in range(36) if i % 4 != 1)
        return f'<svg xmlns="http://www.w3.org/2000/svg" width="240" height="310" viewBox="0 0 240 310"><rect width="240" height="310" fill="#fff"/>{rows}{cols}{cells}</svg>'
    if k in ("pptx", "ppt"):
        return """<svg xmlns="http://www.w3.org/2000/svg" width="240" height="150" viewBox="0 0 240 150"><rect width="240" height="150" fill="#fff"/><rect x="18" y="22" width="120" height="10" fill="#8f99b1"/>
<rect x="18" y="48" width="96" height="5" fill="#cfd5e0"/><rect x="18" y="62" width="110" height="5" fill="#cfd5e0"/><rect x="18" y="76" width="80" height="5" fill="#cfd5e0"/>
<rect x="150" y="38" width="76" height="80" fill="#fbf0dd"/><circle cx="188" cy="78" r="18" fill="#dcb26e"/></svg>"""
    bars = "".join(f'<rect x="{40 + i * 30}" y="{180 - h}" width="14" height="{h}" fill="#6a9be0"/>' for i, h in enumerate((14, 34, 22, 44, 30)))
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="240" height="310" viewBox="0 0 240 310"><rect width="240" height="310" fill="#fff"/><rect x="20" y="22" width="120" height="8" fill="#8f99b1"/>
<rect x="20" y="44" width="200" height="4" fill="#d9dde5"/><rect x="20" y="56" width="200" height="4" fill="#d9dde5"/><rect x="20" y="68" width="150" height="4" fill="#d9dde5"/>
<rect x="20" y="110" width="200" height="72" fill="#e3edfb"/>{bars}<rect x="20" y="200" width="200" height="4" fill="#d9dde5"/><rect x="20" y="212" width="160" height="4" fill="#d9dde5"/></svg>"""

def folder_share(fid):
    f = by()[fid]; rows, removed = [], []
    for g in groups:
        lv, src = gsrc(fid, g["id"])
        here = gperm.get((fid, g["id"]))
        above = gsrc(f["parent_id"], g["id"]) if f["parent_id"] else (None, None)
        if here == "none" and above[0]:
            removed.append({"id": g["id"], "name": g["name"], "people": g["people"], "above_level": above[0], "above_from": {"kind": "folder", "id": above[1], "name": by()[above[1]]["name"]}})
        elif lv:
            rows.append({"id": g["id"], "name": g["name"], "people": g["people"], "level": lv, "from": None if src == fid else {"kind": "folder", "id": src, "name": by()[src]["name"]},
                         "ends_at": None, "group_ends_at": g["access_ends_at"]})
    people = [{"id": a, "name": n, "email": n.split()[0].lower() + "@x.example", "org": "Brightwater Partners", "level": lv, "ends_at": None, "from": None}
              for (fo, a), lv in pperm.items() if fo == fid for n in ["Ana Ruiz" if a == "a_ana" else a]]
    return {"folder": {"id": fid, "name": f["name"], "parent_id": f["parent_id"]}, "groups": rows, "people": people, "removed_here": removed}
def file_share(xid):
    x = next(x for x in files if x["id"] == xid); fo = x["folder_id"]
    gs = []
    for g in groups:
        lv, src = gsrc(fo, g["id"])
        gs.append({"id": g["id"], "name": g["name"], "people": g["people"], "access_ends_at": g["access_ends_at"], "folder_level": "view" if lv else None,
                   "level": lv, "folder_edit": lv == "edit", "from_folder_id": src, "from_folder": by()[src]["name"] if src else None})
    ent = [{"id": "e" + p["account_id"], "group_id": None, "account_id": p["account_id"], "level": p["level"], "hidden": False, "ends_at": None, "created_at": ago(days=3),
            "name": p["name"], "email": p["email"], "org": p["org"]} for p in fperm if p["file_id"] == xid]
    ppl = [{"account_id": a, "name": n, "email": n.split()[0].lower() + "@x.example", "org": g["name"], "level": glevel(fo, g["id"]), "groups": [g["name"]], "by_name": False,
            "would_have": True, "hidden": False, "member_status": "active"} for g in groups for a, n in PEOPLE[g["id"]] if glevel(fo, g["id"])]
    ppl += [{"account_id": p["account_id"], "name": p["name"], "email": p["email"], "org": p["org"], "level": p["level"], "groups": [], "by_name": True, "would_have": False, "hidden": False, "member_status": "active"} for p in ent]
    return {"file": {"id": xid, "name": x["name"], "status": x["status"], "room_id": ROOM, "folder_id": fo, "folder": by()[fo]["name"]},
            "settings": {"restricted": False, "access_ends_at": None, "notify_on_open": False, "questions": True, "notify_name": None, "notify_me": False},
            "groups": gs, "entries": ent, "people": ppl}
def preview(gid):
    g = next(g for g in groups if g["id"] == gid)
    fo = [{"id": f["id"], "name": f["name"], "parent_id": f["parent_id"], "level": glevel(f["id"], gid)} for f in folders if glevel(f["id"], gid)]
    ids = {f["id"] for f in fo}
    for f in fo:
        if f["parent_id"] not in ids: f["parent_id"] = None
    fi = [{k: x[k] for k in ("id", "folder_id", "name", "kind", "pages", "bytes", "version", "updated_at")} | {"level": glevel(x["folder_id"], gid)} for x in files if x["status"] == "published" and x["folder_id"] in ids]
    cnt = {}
    for x in fo:
        if x["parent_id"]: cnt[x["parent_id"]] = cnt.get(x["parent_id"], 0) + 1
    for x in fi: cnt[x["folder_id"]] = cnt.get(x["folder_id"], 0) + 1
    for x in fo: x["item_count"] = cnt.get(x["id"], 0)
    return {"group": {"id": gid, "name": g["name"], "room_id": ROOM, "access_ends_at": g["access_ends_at"]}, "folders": fo, "files": fi,
            "hidden": {"folders": len(folders) - len(fo), "unpublished": sum(x["status"] != "published" for x in files), "internal_notes": 2}}
ACT = [{"id": 1, "at": ago(hours=2), "actor": "Jacob Lee", "actor_org": "Surge Private Equity", "action": "file.version_added", "detail": {"file": "x4", "name": "Management accounts Oct 2026.pdf", "version": 2}, "file_id": "x4"},
       {"id": 2, "at": ago(hours=2), "actor": "Ana Ruiz", "actor_org": "Brightwater Partners", "action": "access.requested", "detail": {"request": "q1", "folder": "f11", "want": "view"}},
       {"id": 3, "at": ago(days=3), "actor": "Tom Reyes", "actor_org": "Northgate Capital", "action": "file.opened", "detail": {"file": "x4"}, "file_id": "x4"},
       {"id": 4, "at": ago(days=4), "actor": "Maya Kent", "actor_org": "Surge Private Equity", "action": "room.viewed_as", "detail": {"group": "g1", "name": "Halcyon Capital"}}]

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, code, body, ctype="application/json"):
        b = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
        self.send_response(code); self.send_header("content-type", ctype); self.send_header("content-length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def body(self):
        n = int(self.headers.get("content-length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}
    def do_GET(self):
        u = urlparse(self.path); p = u.path; q = {k: v[0] for k, v in parse_qs(u.query).items()}
        acc = ACC[me["who"]]
        if not p.startswith("/api/"):
            f = DIST / p.lstrip("/")
            if not f.is_file(): f = DIST / "index.html"
            ct = {"js": "text/javascript", "css": "text/css", "html": "text/html", "svg": "image/svg+xml", "woff2": "font/woff2", "png": "image/png"}.get(f.suffix[1:], "application/octet-stream")
            return self.send(200, f.read_bytes(), ct)
        if p == "/api/me": return self.send(200, {"account": acc, "config": {"idle_minutes": 15, "session_hours": 12, "deal_folders": ["Financials"], "investor_folders": ["Reports"], "portfolio_folders": ["Reports"], "default_access_days": 30}, "invitations": []})
        if p == "/api/rooms": return self.send(200, [{"id": ROOM, "name": RNAME, "kind": "deal", "stage": "Live", "closed_at": None, "portal_deal_id": None, "created_at": ago(days=40), "owner": "Maya Kent",
                                                   "files": len(files), "published": 20, "to_review": 1, "groups": 3, "people": 7, "people_in": 6, "firms": 3, "ending_soon": 0, "waiting": 1, "last_activity": ago(hours=2)}])
        if p == f"/api/rooms/{ROOM}": return self.send(200, payload())
        if p.startswith("/api/rooms/") and p.count("/") == 3 and p.split("/")[3] != ROOM: return self.send(404, {"detail": "Not found"})
        if p == f"/api/rooms/{ROOM}/activity": return self.send(200, ACT)
        if p == f"/api/rooms/{ROOM}/threads": return self.send(200, [{"id": "t1", "room_id": ROOM, "file_id": "z0", "page_no": 2, "visibility": "all", "resolved_at": None, "read_at": None,
            "comments": [{"id": "c1", "body": "Is note 7 final?", "staff": False, "at": ago(hours=3), "author": "Tom Reyes", "org": "Northgate Capital"}]}] if ACC[me["who"]]["is_staff"] else [])
        if p == "/api/home":
            it = lambda x: {"id": x["id"], "name": x["name"], "kind": x["kind"], "room_id": ROOM, "room": RNAME, "folder_id": x["folder_id"], "path": path(x["folder_id"]), "at": ago(hours=2)}
            vis = {x["id"] for x in payload()["files"]}
            return self.send(200, {"recent": [it(x) for x in files if x["id"] in ("x4", "x5") and x["id"] in vis], "starred": [dict(it(x), is_folder=False) for x in files if x["id"] in STAR[me["who"]] and x["id"] in vis]})
        if p == "/api/search":
            t = q.get("q", "").lower()
            if len(t) < 2: return self.send(200, {"rooms": []})
            pl = payload(); vis = {f["id"] for f in pl["folders"]}
            vpath = lambda fid: [n for n, i in zip(path(fid), self.ids(fid)) if i in vis]
            return self.send(200, {"rooms": [{"id": ROOM, "name": RNAME,
                "folders": [{"id": f["id"], "name": f["name"], "path": vpath(f["parent_id"])} for f in pl["folders"] if t in f["name"].lower() and f["id"] != "shared"],
                "files": [{"id": x["id"], "name": x["name"], "kind": x["kind"], "folder_id": None if x["folder_id"] == "shared" else x["folder_id"], "path": [] if x["folder_id"] == "shared" else vpath(x["folder_id"])}
                          for x in pl["files"] if t in x["name"].lower()]}]})
        m = re.match(r"/api/files/(\w+)/thumb$", p)
        if m:
            x = next((x for x in files if x["id"] == m.group(1)), None)
            if not x or x["id"] == "x8": return self.send(202, {"status": "preparing"})
            return self.send(200, svg_thumb(x).encode(), "image/svg+xml")
        m = re.match(r"/api/folders/(\w+)/share$", p)
        if m: return self.send(200, folder_share(m.group(1)))
        m = re.match(r"/api/folders/(\w+)/people$", p)
        if m:
            fid = m.group(1)
            return self.send(200, [{"account_id": a, "name": n, "email": n.split()[0].lower() + "@x.example", "group_ids": [g["id"]], "own": pperm.get((fid, a)), "member_status": "active"}
                                   for g in groups for a, n in PEOPLE[g["id"]]])
        m = re.match(r"/api/files/(\w+)/share$", p)
        if m: return self.send(200, file_share(m.group(1)))
        if p == "/api/access-requests":
            key, val = ("file_id", q["file_id"]) if "file_id" in q else ("folder_id", q.get("folder_id"))
            rs = [r for r in REQS if r[key] == val]
            return self.send(200, {"open": [r for r in rs if r["status"] == "open"], "earlier": [r for r in REQS if r["status"] != "open" and (r[key] == val or val == "f11")][:5]})
        m = re.match(r"/api/groups/(\w+)/preview$", p)
        if m: LOG.append(["GET", p, {}]); return self.send(200, preview(m.group(1)))
        if p.endswith("/notify"): return self.send(200, {"people": [{"name": n, "email": n.split()[0].lower() + "@x.example", "org": "Northgate Capital"} for _, n in PEOPLE["g2"]]})
        m = re.match(r"/api/files/(\w+)/versions$", p)
        if m:
            x = next(x for x in files if x["id"] == m.group(1))
            return self.send(200, [{"version": v, "source": "upload", "by": x.get("modified_by"), "created_at": x["created_at"], "pages": x["pages"], "note": None, "copies_given": 0} for v in range(x["version"], 0, -1)])
        if p == "/api/__log": return self.send(200, LOG)
        if p == "/api/account": return self.send(200, {"name": acc["name"], "email": acc["email"], "role_name": "Admin", "role": "admin", "sessions": []})
        return self.send(200, [])
    def ids(self, fid):
        b = by(); out = []
        while fid and fid in b: out.insert(0, fid); fid = b[fid]["parent_id"]
        return out
    def do_POST(self):
        p = self.path; b = self.body(); LOG.append(["POST", p, b])
        if p == "/api/__as": me["who"] = b.get("who", "maya"); return self.send(200, {"ok": True})
        if p == "/api/access-requests":
            acc = ACC[me["who"]]
            if (b.get("file_id") and any(x["id"] == b["file_id"] for x in files)) or (b.get("folder_id") and b["folder_id"] in by()):
                REQS.insert(0, {"id": "q" + uuid.uuid4().hex[:5], "file_id": b.get("file_id"), "folder_id": b.get("folder_id"), "want": b.get("want"), "note": b.get("note"), "status": "open",
                                "granted": None, "message": None, "created_at": iso(datetime.now(timezone.utc)), "decided_at": None, "account_id": acc["id"], "name": acc["name"], "email": acc["email"],
                                "org": acc["org"], "decided_by": None, "item_name": "x"})
            return self.send(200, {"ok": True})
        m = re.match(r"/api/rooms/\w+/folders$", p)
        if m:
            i = "n" + uuid.uuid4().hex[:6]; par = b.get("parent_id") or None
            folders.append(F(i, b["name"].strip(), par, 99)); return self.send(200, {"id": i})
        m = re.match(r"/api/files/(\w+)/(publish|unpublish)$", p)
        if m:
            x = next(x for x in files if x["id"] == m.group(1)); x["status"] = "published" if m.group(2) == "publish" else "unpublished"
        return self.send(200, {"ok": True})
    def do_PUT(self):
        p = self.path; b = self.body(); LOG.append(["PUT", p, b])
        if p == "/api/stars":
            k = b.get("file_id") or b.get("folder_id"); (STAR[me["who"]].add if b.get("on") else STAR[me["who"]].discard)(k)
        m = re.match(r"/api/access-requests/(\w+)$", p)
        if m:
            r = next(r for r in REQS if r["id"] == m.group(1))
            if r["status"] != "open": return self.send(409, {"detail": "This request has already been answered"})
            r.update(status="approved" if b.get("approve") else "declined", granted=b.get("approve"), decided_by="Maya Kent", decided_at=iso(now))
            if b.get("approve") and r["folder_id"]: pperm[(r["folder_id"], r["account_id"])] = b["approve"]
        m = re.match(r"/api/folders/(\w+)/perms/(\w+)$", p)
        if m:
            if b.get("level") is None: gperm.pop((m.group(1), m.group(2)), None)
            else: gperm[(m.group(1), m.group(2))] = b["level"]
        return self.send(200, {"ok": True})
    def do_PATCH(self):
        p = self.path; b = self.body(); LOG.append(["PATCH", p, b]); return self.send(200, {"ok": True})
    def do_DELETE(self):
        p = self.path; LOG.append(["DELETE", p, {}]); return self.send(200, {"ok": True})

if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
