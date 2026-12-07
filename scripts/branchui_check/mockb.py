"""Package J browser check: a throwaway, in-memory data room API with branches, per BRANCH_API.md v1 plus the
calls branchApi.ts marks ASSUMED (history timeline, restore, name, undo, changes, see-through, compare, hidden,
request-this). No database. Usage: python3 mockb.py DIST PORT. Built on base_mock.py (the Files v2 check mock)."""
import json, re, sys
from datetime import timedelta
from urllib.parse import urlparse, parse_qs
from http.server import ThreadingHTTPServer
import base_mock as B

ago, iso, now = B.ago, B.iso, B.now
SEE = "files.see_through"
B.PERMS += ["branches.manage", "branches.approve", SEE]
B.ACC["maya"]["perms"] = B.PERMS
B.ACC["jacob"] = dict(B.ACC["maya"], id="a_jacob", name="Jacob Lee", email="jacob@surge.example", perms=[p for p in B.PERMS if p != SEE])
B.ACC["priya"] = {"id": "a_priya", "name": "Priya Shah", "email": "priya@halcyon.example", "is_staff": False, "role": None, "perms": [], "org": "Halcyon Capital", "time_zone": None, "group": "g1"}
B.STAR["jacob"] = set(); B.STAR["priya"] = set()
CIM = "cim"
B.files.insert(0, B.FI(CIM, "Project Willow CIM.pdf", "f11", mb=14.1, made=ago(days=6), mod=ago(hours=3), pages=6, version=3))
MAIN_V = 3
W, H_ = 612, 792
who = lambda i, n: {"id": i, "name": n}
MAYA, JACOB, DANIEL = who("a_maya", "Maya Kent"), who("a_jacob", "Jacob Lee"), who("a_daniel", "Daniel Ortiz")
LUIS, PRIYA = ("a_luis", "Luis Ortega"), ("a_priya", "Priya Shah")
TOM, KEN, JANE = ("a_tom", "Tom Reyes"), ("a_ken", "Ken Ito"), ("a_jane", "Jane Okafor")

# ---------------------------------------------------------------- the page: lines of text, with real words on page 3
P3 = [(0.12, 0.20, "Financial overview"), (0.12, 0.26, "Revenue grew to 48.2 million in FY2024, up 11 percent on FY2023."),
      (0.12, 0.30, "Adjusted EBITDA rose to 7.68 million after one-off costs of 0.42 million."),
      (0.12, 0.34, "Gross margin held at 38.5 percent across both Dallas plants."),
      (0.12, 0.40, "Top customers: Kessler Foods, Arden Retail, Brightline Logistics."),
      (0.12, 0.44, "Contact: dana.price@willow.example, +1 214 555 0142.")]
def rect(page, x, y, w, h): return [page, x, y, w, h]
def locate(words, scale=1.6):
    """Where words sit on page 3, measured with the same font the page is drawn with, as page fractions."""
    from PIL import ImageFont
    f = ImageFont.load_default(size=round(12 * scale))
    for x, y, t in P3:
        i = t.find(words)
        if i >= 0:
            x0 = x * W + f.getlength(t[:i]) / scale; ww = f.getlength(words) / scale
            return [round(x0 / W, 4), round((y * H_ + 1) / H_ - 0.002, 4), round(ww / W + 0.006, 4), round(16 / H_, 4)]
    raise ValueError(words)
MARKS = {   # mark id -> (page, box, words, by, at)
    "m1": (3, locate("7.68 million"), "7.68 million", "Daniel Ortiz", ago(hours=2)),
    "m2": (3, locate("0.42 million"), "0.42 million", "Daniel Ortiz", ago(hours=2)),
    "m3": (3, locate("38.5 percent"), "38.5 percent", "Daniel Ortiz", ago(hours=2)),
    "m4": (3, locate("Kessler Foods, Arden Retail, Brightline Logistics"), "Kessler Foods, Arden Retail, Brightline Logistics", "Maya Kent", ago(days=2)),
}
MAIN_MARKS = {"k1": (3, locate("dana.price@willow.example"), "dana.price@willow.example", "Maya Kent", ago(days=4)),
              "k2": (3, locate("+1 214 555 0142"), "+1 214 555 0142", "Maya Kent", ago(days=4))}

def png(n, w, boxes):
    """One page as a PNG at w pixels wide (the viewer decodes strips with createImageBitmap, which needs a raster)."""
    import io
    from PIL import Image, ImageDraw, ImageFont
    s = w / W; h = round(H_ * s)
    im = Image.new("RGB", (w, h), "white"); d = ImageDraw.Draw(im)
    f = lambda px: ImageFont.load_default(size=max(6, round(px * s)))
    d.text((72 * s, 50 * s), f"Project Willow · Confidential information memorandum · page {n}", fill="#8a93a6", font=f(10))
    if n == 3:
        for x, y, t in P3: d.text((x * W * s, (y * H_ + 1) * s), t, fill="#1b2235", font=f(16 if t == "Financial overview" else 12))
        y0 = 0.52
    else:
        d.text((72 * s, 125 * s), f"Section {n}", fill="#1b2235", font=f(16)); y0 = 0.22
    k = 0
    while y0 < 0.9:
        ww = 0.76 - (k % 4) * 0.07
        d.rectangle([0.12 * W * s, y0 * H_ * s, (0.12 + ww) * W * s, (y0 * H_ + 6) * s], fill="#d9dde5"); y0 += 0.03; k += 1
    for b in boxes:
        if b[0] == n: d.rectangle([b[1] * W * s, b[2] * H_ * s, (b[1] + b[3]) * W * s, (b[2] + b[4]) * H_ * s], fill="black")
    out = io.BytesIO(); im.save(out, "PNG"); return out.getvalue()

# ---------------------------------------------------------------- branches
def ppl(ids, org, via="firm"): return [{"account_id": a, "name": n, "email": n.split()[0].lower() + "@x.example", "org_id": org[0], "org_name": org[1], "via": via} for a, n in ids]
HC, NG = ("g1", "Halcyon Capital"), ("g2", "Northgate Capital")
def state(i, seq, base, status="live", build="ready", marks=(), carry=None, by=MAYA, at=None):
    return {"id": i, "seq": seq, "label": f"State {seq}", "status": status, "base_version": base, "layers": [], "build": build, "publishable": build == "ready",
            "blockers": [], "carry": carry, "created": {"at": at or ago(hours=3), "by": by}, "published": {"at": at or ago(hours=3), "by": by} if status == "live" else None,
            "superseded_at": None, "visits": [], "_marks": list(marks)}
BR = {
    "b_hc": {"id": "b_hc", "name": "Halcyon Capital", "parent_id": None, "depth": 1, "reason": "Halcyon asked for the plant split", "children": [], "base_version": 3, "behind": 0,
             "state": "up_to_date", "state_label": "Up to date", "flags": [], "can_update": False,
             "audience": [{"id": "e1", "kind": "firm", "org_id": "g1", "name": "Halcyon Capital", "branch_id": "b_hc"}], "people": ppl([LUIS, PRIYA], HC), "firms": [{"org_id": "g1", "name": "Halcyon Capital"}],
             "counts": {"layers": 2, "marks": 3, "rules": 0, "edits": 1, "people": 2}, "follow": {"on": False, "asked": None, "approved": None, "you_can_approve": False},
             "frozen": None, "ends_at": None, "removed": None, "created": {"at": ago(days=3), "by": MAYA},
             "live": state("st_hc3", 3, 3, marks=["m1", "m2", "m3"], by=DANIEL, at=ago(hours=1)), "draft": None},
    "b_sb": {"id": "b_sb", "name": "Strategic buyers", "parent_id": None, "depth": 1, "reason": None, "children": ["b_sb2"], "base_version": 2, "behind": 1,
             "state": "main_ahead", "state_label": "Main is on v3", "flags": [], "can_update": True,
             "audience": [{"id": "e2", "kind": "person", "account_id": "a_tom", "name": "Tom Reyes", "branch_id": "b_sb"}], "people": ppl([TOM], NG, "person"), "firms": [],
             "counts": {"layers": 1, "marks": 4, "rules": 1, "edits": 0, "people": 1}, "follow": {"on": False, "asked": {"by": JACOB, "at": ago(hours=5), "of": None}, "approved": None, "you_can_approve": True},
             "frozen": None, "ends_at": iso(now + timedelta(days=30)), "removed": None, "created": {"at": ago(days=9), "by": JACOB},
             "live": state("st_sb1", 1, 2, marks=["m4", "m1"], by=JACOB, at=ago(days=5)), "draft": None},
    "b_sb2": {"id": "b_sb2", "name": "Ken, no customer names", "parent_id": "b_sb", "depth": 2, "reason": None, "children": [], "base_version": 2, "behind": 1,
              "state": "waits_for_parent", "state_label": "Waits for Strategic buyers", "flags": [], "can_update": False,
              "audience": [{"id": "e3", "kind": "person", "account_id": "a_ken", "name": "Ken Ito", "branch_id": "b_sb2"}], "people": ppl([KEN], NG, "person"), "firms": [],
              "counts": {"layers": 2, "marks": 5, "rules": 1, "edits": 0, "people": 1}, "follow": {"on": False, "asked": None, "approved": None, "you_can_approve": False},
              "frozen": None, "ends_at": None, "removed": None, "created": {"at": ago(days=4), "by": JACOB},
              "live": state("st_sb21", 1, 2, marks=["m4", "m1", "m3"], by=JACOB, at=ago(days=4)), "draft": None},
}
STATES = {s["id"]: s for b in BR.values() for s in [b["live"]] if s}
ENTRIES = {"b_hc": [
    {"id": "h7", "at": ago(minutes=40), "by": MAYA, "kind": "published", "text": "published this version", "live": True, "state_id": "st_hc3", "can_undo": False, "can_restore": False},
    {"id": "h6", "at": ago(hours=1), "by": DANIEL, "kind": "marks", "text": "redacted 3 items on page 3", "page": 3, "state_id": "st_hc3", "can_undo": True, "can_restore": True,
     "rects": [rect(3, *MARKS[m][1]) for m in ("m1", "m2", "m3")]},
    {"id": "h5", "at": ago(hours=1, minutes=5), "by": DANIEL, "kind": "edit", "text": "edited the FY2024 EBITDA note on page 3", "page": 3, "state_id": "st_hc2", "edit": "ed1", "can_undo": True, "can_restore": True,
     "rects": [[3] + locate("Adjusted EBITDA rose to 7.68 million after one-off costs of 0.42 million.")]},
    {"id": "h4", "at": ago(hours=3), "by": MAYA, "kind": "audience", "text": "added Priya Shah to the audience", "state_id": "st_hc2", "can_undo": False, "can_restore": True},
    {"id": "h3", "at": ago(days=1, hours=2), "by": JACOB, "kind": "restored", "text": "restored “Sent before management call”", "state_id": "st_hc1", "can_undo": True, "can_restore": True},
    {"id": "h2", "at": ago(days=2), "by": MAYA, "kind": "marks", "text": "redacted 1 item on page 3", "name": "Sent before management call", "page": 3, "state_id": "st_hc1", "can_undo": True, "can_restore": True,
     "rects": [rect(3, *MARKS["m1"][1])]},
    {"id": "h1", "at": ago(days=3), "by": MAYA, "kind": "created", "text": "made this branch for Halcyon Capital", "state_id": "st_hc1", "can_undo": False, "can_restore": True},
]}
for e in ENTRIES["b_hc"]: e.setdefault("name", None); e.setdefault("live", False); e.setdefault("draft", False)
STATES["st_hc2"] = state("st_hc2", 2, 3, status="superseded", marks=[]); STATES["st_hc1"] = state("st_hc1", 1, 2, status="superseded", marks=["m1"])

def branch_out(b): return {k: v for k, v in b.items()} | {"live": strip(b["live"]), "draft": strip(b["draft"])}
def strip(s): return {k: v for k, v in s.items() if not k.startswith("_")} if s else None
def tree():
    acc = B.ACC[B.me["who"]]
    return {"file": {"id": CIM, "name": "Project Willow CIM.pdf", "room_id": B.ROOM, "version": MAIN_V, "status": "published", "lined": True},
            "main": {"version": MAIN_V, "people": 3, "firms": [{"org_id": "g2", "name": "Northgate Capital"}], "people_list": ppl([JANE], NG) + [{"account_id": "a_sam", "name": "Sam Lowe", "org_id": "g2", "org_name": "Northgate Capital", "via": "firm"}]},
            "branches": [branch_out(BR[k]) for k in ("b_hc", "b_sb", "b_sb2")], "held": [],
            "can": {"manage": "branches.manage" in acc["perms"], "approve": True, "purge": False, "edits_on": True}, "approvers": [JACOB]}
LINES = {"a_luis": "b_hc", "a_priya": "b_hc", "a_tom": "b_sb", "a_ken": "b_sb2", "a_jane": None, "a_sam": None}
def lines():
    out = []
    for g, ids in (("g1", [LUIS, PRIYA]), ("g2", [JANE, TOM, KEN, ("a_sam", "Sam Lowe")])):
        for a, n in ids:
            l = LINES.get(a); out.append({"account_id": a, "name": n, "email": n.split()[0].lower() + "@x.example", "org_id": g, "org_name": dict([HC, NG])[g],
                                          "line": {"id": l, "name": BR[l]["name"] if l else "Main"}, "via": "firm", "set_apart": g == "g2" and l is not None, "held": False, "serving": True})
    firms = []
    for g, n in (HC, NG):
        ls = {p["line"]["id"] for p in out if p["org_id"] == g}
        main = [p["line"] for p in out if p["org_id"] == g][0] if len(ls) == 1 else {"id": None, "name": "Main"}
        firms.append({"org_id": g, "name": n, "line": main, "mixed": len(ls) > 1, "people": sum(p["org_id"] == g for p in out)})
    return {"people": out, "firms": firms, "entries": []}

SESS = {}   # sid -> list of black boxes
def session(line, st=None, who_=None):
    if line:
        s = STATES.get(st) if st else BR[line]["live"]
        boxes = [rect(MARKS[m][0], *MARKS[m][1]) for m in (s or {}).get("_marks", [])] + [rect(*MAIN_MARKS[k][:1], *MAIN_MARKS[k][1]) for k in MAIN_MARKS]
    else: boxes = [rect(MAIN_MARKS[k][0], *MAIN_MARKS[k][1]) for k in MAIN_MARKS]
    sid = f"s{len(SESS) + 1}"; SESS[sid] = boxes
    return {"session_id": sid, "pages": 6, "code": "7Q2K", "sheet": False, "office": False, "page_rate": 60, "copy_status": "ready"}

class H(B.H):
    def do_GET(self):
        u = urlparse(self.path); p = u.path; q = {k: v[0] for k, v in parse_qs(u.query).items()}
        m = re.match(r"/api/sessions/(\w+)/(pages|thumbs)/(\d+)$", p)
        if m:
            n = int(m.group(3)); w = int(q.get("w", 160)) if m.group(2) == "pages" else 160
            body = png(n, w, SESS.get(m.group(1), []))
            self.send_response(200); self.send_header("content-type", "image/png"); self.send_header("x-page-height", str(round(H_ * w / W)))
            self.send_header("x-strips", "1"); self.send_header("x-strip-height", str(round(H_ * w / W))); self.send_header("content-length", str(len(body))); self.end_headers(); self.wfile.write(body); return
        if p == f"/api/files/{CIM}/branches": return self.send(200, tree())
        if p == f"/api/files/{CIM}/lines": return self.send(200, lines())
        m = re.match(r"/api/branches/(\w+)$", p)
        if m: b = BR[m.group(1)]; return self.send(200, branch_out(b) | {"parent": {"id": b["parent_id"], "name": BR[b["parent_id"]]["name"]} if b["parent_id"] else None, "edits": [], "can": {}})
        m = re.match(r"/api/branches/(\w+)/timeline$", p)
        if m: return self.send(200, {"entries": ENTRIES.get(m.group(1), [])})
        m = re.match(r"/api/branches/(\w+)/history$", p)
        if m: return self.send(200, {"states": [strip(BR[m.group(1)]["live"])]})
        m = re.match(r"/api/branches/(\w+)/changes$", p)
        if m:
            upto = q.get("entry"); es = ENTRIES.get(m.group(1), []); idx = next((i for i, e in enumerate(es) if e["id"] == upto), 0)
            byp = {}
            for e in es[idx:]:
                if e.get("rects") and e["kind"] == "marks": byp.setdefault(e["by"]["id"], {"by": e["by"], "boxes": []})["boxes"] += e["rects"]
            return self.send(200, {"people": list(byp.values())})
        m = re.match(r"/api/branch-states/(\w+)/marks$", p)
        if m:
            s = STATES[m.group(1)]
            if s.get("carry"):
                ms = [{"layer_id": c["layer"], "mark_id": c["mark"], "status": "lost" if c["status"] == "lost" else "placed",
                       "boxes": [] if c["status"] == "lost" else [rect(3, *MARKS[c["mark"]][1])], "was": [rect(3, *MARKS[c["mark"]][1])] if c["status"] == "lost" else None} for c in s["carry"]["marks"]]
            else:
                ms = [{"layer_id": "l1", "mark_id": k, "status": "placed", "boxes": [rect(MARKS[k][0], *MARKS[k][1])], "was": None, "words": MARKS[k][2], "by": {"name": MARKS[k][3]}, "at": MARKS[k][4]} for k in s["_marks"]]
            return self.send(200, {"state_id": s["id"], "base_version": s["base_version"], "resolved": True, "marks": ms})
        m = re.match(r"/api/branch-states/(\w+)$", p)
        if m: return self.send(200, strip(STATES[m.group(1)]))
        if p == f"/api/files/{CIM}/see-through":
            return self.send(200, {"marks": [{"status": "placed", "boxes": [rect(v[0], *v[1])], "words": v[2], "by": {"name": v[3]}, "at": v[4]} for v in MAIN_MARKS.values()]})
        if p == f"/api/files/{CIM}/hidden":
            line = LINES.get(B.ACC[B.me["who"]]["id"]); s = BR[line]["live"] if line else None
            ids = (s["_marks"] if s else []); bx = [{"id": k, "box": rect(MARKS[k][0], *MARKS[k][1])} for k in ids] + [{"id": k, "box": rect(v[0], *v[1])} for k, v in MAIN_MARKS.items()]
            return self.send(200, {"boxes": bx, "asked": []})
        m = re.match(r"/api/rooms/\w+/lines$", p)
        if m: return self.send(200, grid(q.get("by", "firm")))
        m = re.match(r"/api/branch-edits/(\w+)/compare$", p)
        if m: return self.send(200, {"title": "Halcyon Capital's edit", "sub": "FY2024 EBITDA note, page 3 · by Daniel Ortiz, today 10:20", "moved": False, "columns": [
            {"title": "Main v3", "sub": "What the edit is made on", "text": "Adjusted EBITDA rose to 7.68 million after one-off costs of 0.42 million for the line move."},
            {"title": "Halcyon Capital", "sub": "Reason: Halcyon asked for the one-off costs split by plant.", "text": "Adjusted EBITDA rose to 7.68 million after one-off costs of 0.42 million for the line move: 0.27 million at the Dallas East plant and 0.15 million at Dallas West.", "ins": [[93, 162]]}]})
        if p == f"/api/files/{CIM}/versions": return self.send(200, [
            {"version": 3, "pages": 6, "bytes": 14100000, "source": "redaction", "note": None, "created_at": ago(hours=3), "by": "Maya Kent", "copies_given": 4,
             "boxes": [rect(v[0], *v[1]) for v in MAIN_MARKS.values()]},
            {"version": 2, "pages": 6, "bytes": 14000000, "source": "upload", "note": "Q3 numbers restated", "created_at": ago(days=2), "by": "Jacob Lee", "copies_given": 6},
            {"version": 1, "pages": 6, "bytes": 13900000, "source": "upload", "note": None, "created_at": ago(days=6), "by": "Maya Kent", "copies_given": 3}])
        if p == f"/api/files/{CIM}/reading": return self.send(200, [])
        if p == "/api/roles": return self.send(200, {"can_edit": True, "roles": [
            {"id": "admin", "name": "Admin", "builtin": True, "perms": B.PERMS, "people": 1},
            {"id": "r_deal", "name": "Deal team", "builtin": False, "people": 2, "perms": [x for x in B.PERMS if x not in ("rooms.create",)]},
            {"id": "r_ana", "name": "Analyst", "builtin": False, "people": 3, "perms": ["files.upload", "files.redact", "branches.manage"]}]})
        return super().do_GET()
    def do_POST(self):
        p = self.path
        if p == f"/api/files/{CIM}/open":
            b = self.body(); B.LOG.append(["POST", p, b])
            if b.get("version") and b["version"] < MAIN_V: SESS_V = session(None); SESS[SESS_V["session_id"]] = []; return self.send(200, SESS_V)
            line = LINES.get(B.ACC[B.me["who"]]["id"]) if not B.ACC[B.me["who"]]["is_staff"] else None
            return self.send(200, session(line))
        if p == f"/api/files/{CIM}/view-as":
            b = self.body(); B.LOG.append(["POST", p, b]); return self.send(200, session(b["branch_id"], b.get("state_id")))
        m = re.match(r"/api/branches/(\w+)/update$", p)
        if m:
            self.body(); b = BR[m.group(1)]
            st = state("st_up", 2, MAIN_V, status="draft", build="ready", marks=["m4"], carry={"placed": 3, "moved": 2, "lost": 1, "ambiguous": 0, "rule_places": 2, "marks": [
                {"layer": "l1", "mark": "m4", "status": "lost", "method": None, "pages": [3], "words": "Kessler Foods, Arden Retail, Brightline Logistics", "reason": "Customer names"},
                {"layer": "l1", "mark": "m1", "status": "placed", "method": "moved", "pages": [3], "words": "7.68 million"},
                {"layer": "l1", "mark": "m2", "status": "placed", "method": "moved", "pages": [3], "words": "0.42 million"},
                {"layer": "l1", "mark": "m3", "status": "placed", "method": "same", "pages": [3], "words": "38.5 percent"}]})
            STATES["st_up"] = st; return self.send(200, strip(st))
        m = re.match(r"/api/branch-states/(\w+)/resolve$", p)
        if m:
            b = self.body(); s = STATES[m.group(1)]
            for x in b["marks"]:
                for c in s["carry"]["marks"]:
                    if c["mark"] == x["mark_id"]: c["status"] = "dropped" if x.get("drop") else "placed_by_hand"
            s["carry"]["marks"] = [c for c in s["carry"]["marks"] if c["status"] != "dropped"]; s["carry"]["lost"] = 0
            return self.send(200, strip(s))
        if re.match(r"/api/branch-entries/(\w+)/(restore|undo)$", p) or re.match(r"/api/branch-states/\w+/(publish|discard)$", p) or re.match(r"/api/branches/\w+/follow/(approve|decline)$", p) or p.endswith("/request-this"):
            b = self.body(); B.LOG.append(["POST", p, b]); return self.send(200, {"ok": True})
        return super().do_POST()
    def do_PUT(self):
        p = self.path
        m = re.match(r"/api/branch-entries/(\w+)/name$", p)
        if m:
            b = self.body()
            for e in ENTRIES["b_hc"]:
                if e["id"] == m.group(1): e["name"] = b.get("name")
            return self.send(200, {"ok": True})
        if p == f"/api/files/{CIM}/lines":
            b = self.body(); B.LOG.append(["PUT", p, b])
            if b.get("account_id"): LINES[b["account_id"]] = b.get("line")
            if b.get("group_id"):
                for a in [x[0] for x in B.PEOPLE.get(b["group_id"], [])]: LINES[a] = b.get("line")
            return self.send(200, lines())
        return super().do_PUT()

def grid(by):
    cols = [{"id": "g1", "name": "Halcyon Capital", "people": 2}, {"id": "g2", "name": "Northgate Capital", "people": 4}, {"id": "o_bw", "name": "Brightwater Partners", "people": 1}]
    L = lines()
    def cell_cim(c):
        if c["id"] == "o_bw": return {"kind": "none", "label": "No access", "branch_id": None, "extra": 0, "people": []}
        ps = [p for p in L["people"] if p["org_id"] == c["id"]]
        ls = [p["line"]["id"] for p in ps]; first = ls[0]
        return {"kind": "branch" if first else "main", "label": BR[first]["name"] if first else "Main", "branch_id": first, "extra": len(set(ls)) - 1,
                "people": [{"account_id": p["account_id"], "name": p["name"], "line": p["line"], "kind": "branch" if p["line"]["id"] else "main"} for p in ps]}
    simple = lambda k, l: {"kind": k, "label": l, "branch_id": None, "extra": 0, "people": []}
    rows = [{"file_id": CIM, "name": "Project Willow CIM.pdf", "folder_id": "f11", "version": 3, "cells": [cell_cim(c) for c in cols]}]
    for fid, name, cells in (("x4", "Management accounts Oct 2026.pdf", [simple("main", "Main"), simple("main", "Main"), simple("main", "Main")]),
                             ("x5", "Cash flow forecast.xlsx", [simple("main", "Main"), simple("preparing", "Being prepared"), simple("none", "No access")]),
                             ("x7", "Board presentation Oct.pptx", [simple("held", "Held"), simple("main", "Main"), simple("none", "No access")]),
                             ("x8", "Bank statements Q3.pdf", [simple("main", "Main"), simple("none", "No access"), simple("none", "No access")])):
        rows.append({"file_id": fid, "name": name, "folder_id": "f11", "version": 1, "cells": cells})
    return {"columns": cols, "rows": rows}

if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", B.PORT), H).serve_forever()
