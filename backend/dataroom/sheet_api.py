"""Spreadsheets drawn as sheets: storing the layout at upload, serving tiles, tracing a leak.

The drawing and the reading live in sheet.py; the rules for who may see what live in the database
(db/migrations/018_sheets.sql). This file joins them to HTTP, as api.py does for pages.
"""
from __future__ import annotations

import json
import math
import secrets
import tempfile
import threading
from collections import OrderedDict
from pathlib import Path

import numpy as np
from fastapi import Depends, FastAPI, HTTPException, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from . import convert, copies, sheet
from .crypto import decrypt_bytes, encrypt_bytes

SHEET_KINDS = {"xlsx", "xlsm", "xltx", "xls", "xlt", "ods", "csv", "tsv"}
MAX_TRACE_SHEETS = 12          # sheets a picked-file trace will search whole when no number vote is possible
MAX_TRACE_SCALES = 6           # scales a voted leak is measured at, nearest first


class SeenIn(BaseModel):
    seconds: int = Field(ge=1, le=60)


class _Lru:
    """A few parsed layouts and their geometry, newest kept. Per API process."""

    def __init__(self, cap: int):
        self.cap, self.items, self.lock = cap, OrderedDict(), threading.Lock()

    def get(self, key, make):
        with self.lock:
            if key in self.items:
                self.items.move_to_end(key)
                return self.items[key]
        value = make()
        with self.lock:
            self.items[key] = value
            while len(self.items) > self.cap:
                self.items.popitem(last=False)
        return value


_layouts, _geoms = _Lru(8), _Lru(48)


def build_layout(src: Path, kind: str, name: str, tmp: Path, spool: Path | None) -> tuple[bytes, dict] | None:
    """Ask the document service for the layout of a spreadsheet. Returns (JSON as stored, parsed)
    or None when the file is not a spreadsheet or cannot be drawn as one; it is then shown as pages only."""
    if kind not in SHEET_KINDS:
        return None
    try:
        layout = sheet.load(convert.to_sheets(src, kind, tmp, spool).read_bytes())
    except (convert.ConvertError, ValueError, KeyError, TypeError, IndexError):
        return None
    if kind in ("csv", "tsv") and len(layout["sheets"]) == 1:
        layout["sheets"][0]["name"] = (name.rsplit(".", 1)[0] or "Sheet1")[:100]
    # Ram's column rule, once: the widths stored are the widths every tile and every trace draws
    layout = sheet.fit_columns(layout)
    raw = json.dumps(layout, separators=(",", ":"), ensure_ascii=False).encode()
    return raw, layout


def keep_layout(c, store, master, file_id: str, version: int, built: tuple[bytes, dict] | None) -> None:
    """Store a layout encrypted next to the version it belongs to, and index its numbers.
    Key: files/<file>/sheets/<random>.json, bound to that key like every derived file."""
    if not built:
        return
    raw, layout = built
    key = f"files/{file_id}/sheets/{secrets.token_hex(8)}.json"
    wrapped, blob = encrypt_bytes(raw, master, key)
    store.put(key, blob)
    nums = sheet.numbers(layout)
    names = [None if s.get("hidden") else s["name"] for s in layout["sheets"]]
    c.execute("select set_sheet_layout(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
              (file_id, version, key, wrapped, key, len(layout["sheets"]), names, [n[0] for n in nums], [n[1] for n in nums],
               [n[2] for n in nums], [n[3] for n in nums]))


def col_name(c: int) -> str:
    """Column letters as a spreadsheet shows them: 0 is A, 26 is AA."""
    s = ""
    c += 1
    while c:
        c, rem = divmod(c - 1, 26)
        s = chr(65 + rem) + s
    return s


def cells_of(ev: sheet.Evidence) -> str | None:
    """The cells a placed picture covers, as a range ("C41:H55")."""
    (r0, r1), (c0, c1) = ev.rows, ev.cols
    if r1 <= r0 or c1 <= c0:
        return None
    return f"{col_name(c0)}{r0 + 1}:{col_name(c1 - 1)}{r1}"


def mount(app: FastAPI, settings, db, store, master, cfg, user, one, staff_only, need, ip_of) -> dict:
    """Register the sheet routes. Returns the helpers api.py uses (the file trace tries sheets first)."""
    spool = Path(settings.convert_dir) if settings.convert_dir else None

    def read_words(leak: np.ndarray) -> list | None:
        """The numbers in a picture the API already holds, read in the document service (ocr.py).
        None when the service has no number reader or cannot read it."""
        if not convert.capabilities(spool).get("numbers"):
            return None
        with tempfile.TemporaryDirectory() as tmp:
            try:
                _, words = convert.read_numbers(sheet.png(leak), Path(tmp), spool)
            except convert.ConvertError:
                return None
        return words

    def layout_of(row: dict) -> dict:
        return _layouts.get(row["storage_key"], lambda: sheet.load(
            decrypt_bytes(store.get(row["storage_key"]), master, bytes(row["wrapped_key"]), row["aad"])))

    def geom_of(row: dict, sheet_no: int, scale_pct: int) -> tuple[sheet.Geom, sheet.Pad]:
        def make():
            lay = layout_of(row)
            if not 1 <= sheet_no <= len(lay["sheets"]) or lay["sheets"][sheet_no - 1]["hidden"]:
                raise KeyError(sheet_no)
            g = sheet.Geom(lay["sheets"][sheet_no - 1], scale_pct / 100)
            return g, sheet.Pad(settings.mark_key, f"{row['file_id']}/{row['version']}", sheet_no, scale_pct, g.ncols)
        return _geoms.get((row["storage_key"], sheet_no, scale_pct), make)

    def session(uid: str, sid: str):
        with db.tx(uid) as c:
            sc = one(c, "select * from session_copy(%s)", (sid,))          # nothing comes back once access is withdrawn
            row = c.execute("select * from session_sheet(%s)", (sid,)).fetchone()
        return sc, row

    @app.get("/api/sessions/{sid}/sheet")
    def sheet_info(sid: str, uid: str = Depends(user)):
        """Tab names, column widths, row heights and frozen panes of the workbook a visit is reading.
        That is all the browser is told: the cells themselves only ever arrive as pictures."""
        sc, row = session(uid, sid)
        if row is None:
            raise HTTPException(404, "Not found")
        if sc["copy_version"] != sc["file_version"]:
            return JSONResponse({"status": "updated", "updated_at": sc["updated_at"].isoformat() if sc["updated_at"] else None}, status_code=409)
        return {"sheets": sheet.meta(layout_of(row)), "tile": sheet.TILE, "zooms": list(sheet.ZOOMS), "ratios": list(sheet.RATIOS)}

    @app.get("/api/sessions/{sid}/sheets/{n}/tile")
    def tile(sid: str, n: int, request: Request, x: int = 0, y: int = 0, z: int = 100, r: int = 1, uid: str = Depends(user)):
        """One tile of one sheet, marked to the person: sheet.TILE device pixels square (less at the
        edges), drawn at zoom z per cent for a screen with r device pixels per CSS pixel, as PNG.
        Same checks, logging and limits as a page."""
        if z not in sheet.ZOOMS or r not in sheet.RATIOS or x < 0 or y < 0 or x > 5000 or y > 100_000:
            raise HTTPException(400, "Not a size this server draws")
        sc, row = session(uid, sid)
        if row is None:
            raise HTTPException(404, "Not found")
        if sc["copy_version"] != sc["file_version"]:       # the file moved on; the viewer offers the new version
            return JSONResponse({"status": "updated", "updated_at": sc["updated_at"].isoformat() if sc["updated_at"] else None}, status_code=409)
        try:
            g, pad = geom_of(row, n, z * r)
        except KeyError:
            raise HTTPException(404, "Not found") from None
        nx, ny = sheet.tiles_of(g)
        if x >= nx or y >= ny:
            raise HTTPException(404, "Not found")
        h = request.headers
        from_viewer = h.get("x-requested-with") == "dataroom" and h.get("sec-fetch-site", "same-origin") == "same-origin"
        with db.tx(uid) as c:
            allowed = c.execute("select record_fetch(%s, %s, %s, %s, %s, %s, %s, %s) as ok",
                                (sid, n, ip_of(request), h.get("user-agent", ""), from_viewer, cfg.get()["page_rate"], z * r, y * 10_000 + x)).fetchone()["ok"]
        if not allowed:
            return JSONResponse({"status": "slow down"}, status_code=429, headers={"Retry-After": "2"})
        code = sc["code"]
        label = f"{sc['email']}  ·  {code[:4]}-{code[4:]}  ·  {sc['started_at']:%d %b %Y %H:%M} UTC"
        img = sheet.tile(g, x, y, pad, sheet.Choices(settings.mark_key, code, n, g.ncols), code, settings.mark_key, label, r)
        with db.tx(uid) as c:
            c.execute("select record_tile(%s, %s, %s, %s, %s, %s, %s, %s)", (sid, n, z * r, r, f"{x},{y}", copies.pixel_hash(img), label, sheet.RECIPE))
            c.execute("insert into sheet_view (session_id, sheet_no, seconds) values (%s, %s, 0) on conflict do nothing", (sid, n))
        return Response(sheet.png(img), media_type="image/png", headers={"Cache-Control": "private, no-store"})

    @app.post("/api/sessions/{sid}/sheets/{n}/seen")
    def sheet_seen(sid: str, n: int, body: SeenIn, uid: str = Depends(user)):
        """Ten more seconds with sheet n on screen. Reading time is kept per sheet (sheet_view), as it is per page for pages."""
        if not 1 <= n <= 60:
            raise HTTPException(404, "Not found")
        with db.tx(uid) as c:
            c.execute("""insert into sheet_view (session_id, sheet_no, seconds) values (%s, %s, %s)
                         on conflict (session_id, sheet_no) do update set seconds = sheet_view.seconds + excluded.seconds""", (sid, n, body.seconds))
        return {"ok": True}

    # ------------------------------------------------------------------ tracing
    def trace_sheets(c, leak: np.ndarray, room_id: str, file_id: str | None, words: list | None = None) -> dict | None:
        """Try to name the reader of a leaked picture of a spreadsheet. `c` is a transaction of a
        staff member who may trace in the room. With file_id the search stays in that file.
        `words` are the numbers already read from the picture; when None they are read here, in
        the document service. Returns None when no sheet in scope could be matched (the caller
        then says "not found" or, for a picked file, goes on to the page path)."""
        # One layout per version and rendition (null: main; 042). A branch's sheet was sent from its own
        # layout to its own copies, so everything below is keyed by (file, version, rendition).
        layouts = c.execute("""select sl.file_id, sl.version, sl.rendition_id, sl.storage_key, sl.wrapped_key, sl.aad, f.name, f.version as latest
                               from sheet_layout sl join file f on f.id = sl.file_id
                               where f.room_id = %s and (%s::uuid is null or f.id = %s::uuid) and f.status <> 'removed'
                               order by sl.version desc""", (room_id, file_id, file_id)).fetchall()
        if not layouts:
            return None
        by_key = {(str(r["file_id"]), r["version"], r["rendition_id"]): r for r in layouts}

        def codes_for(fid: str, version: int, rendition):
            rows = c.execute("""select m.code, a.name, a.email, o.name as org from marked_copy m join account a on a.id = m.account_id
                                left join org o on o.id = a.org_id where m.file_id = %s and m.version = %s
                                and m.rendition_id is not distinct from %s::uuid""", (fid, version, rendition)).fetchall()
            return {r["code"]: r for r in rows}

        def attempt(row, sheet_no: int, scale_pct: int, placed) -> tuple | None:
            """placed(g, pad) -> (x, y, leak at that scale) or None. Returns (code, z, second, g, ev)."""
            try:
                g, pad = geom_of(row, sheet_no, scale_pct)
            except KeyError:
                return None
            got = placed(g, pad)
            if got is None:
                return None
            x, y, at_scale = got
            ev = sheet.measure(at_scale, g, pad, (x, y))
            who = codes_for(str(row["file_id"]), row["version"], row["rendition_id"])
            code, z, second = sheet.name(ev, settings.mark_key, list(who), sheet_no, g.ncols)
            return code, z, second, ev, who

        best = {"z": 0.0, "row": None, "sheet": None, "how": "", "placed": False, "cells": None, "numbers": None}

        def try_scales(c, row, shown: float) -> list[float]:
            """The scales to measure a voted leak at: the three the viewer draws nearest to how big
            the picture shows the sheet (`shown`, device px per CSS px if it was not resized), and
            every scale that version's tiles were actually sent at, since a screenshot that was
            shrunk or enlarged afterwards shows a size nobody was sent. Nearest first."""
            sent = c.execute("""select distinct ts.scale from tile_sent ts join view_session vs on vs.id = ts.session_id
                                join marked_copy m on m.id = vs.copy_id where vs.file_id = %s and m.version = %s
                                and m.rendition_id is not distinct from %s::uuid""",
                             (row["file_id"], row["version"], row["rendition_id"])).fetchall()
            near = sorted(sheet.scales(), key=lambda s: abs(s - shown))[:3]
            every = set(near) | {x["scale"] / 100 for x in sent if x["scale"] / 100 in sheet.scales()}
            return sorted(every, key=lambda s: abs(math.log(s / shown)))[:MAX_TRACE_SCALES]

        def result(row, sheet_no, got, how, agree=None):
            code, z, second, ev, who = got
            lay = layout_of(row)
            best.update(placed=True)
            if z > best["z"] or best["row"] is None:
                best.update(z=z, row=row, sheet=sheet_no, how=how, cells=cells_of(ev), numbers=agree)
            if not code:
                return None
            p = who[code]
            return {"found": True, "method": "sheet", "reason": None, "page": sheet_no, "code": code, "version": row["version"],
                    "latest_version": row["latest"], "person": {"name": p["name"], "email": p["email"], "org": p["org"]},
                    "unassigned_copy": False, "file": {"id": str(row["file_id"]), "name": row["name"]},
                    "sheet": lay["sheets"][sheet_no - 1]["name"], "cells": cells_of(ev), "numbers": agree,
                    "choices": ev.choices, "score": round(z, 1), "how": how}

        # 1. Read the numbers in the picture and let them vote for a sheet.
        if words is None:
            words = read_words(leak)
        if words:
            found = c.execute("""select n.file_id, n.version, n.rendition_id, n.sheet_no, n.row_no, n.col_no, n.digits from sheet_number n join file f on f.id = n.file_id
                                 where n.digits = any(%s) and f.room_id = %s and (%s::uuid is null or f.id = %s::uuid) limit 200000""",
                              (sorted({w[0] for w in words}), room_id, file_id, file_id)).fetchall()
            groups: dict = {}
            for r in found:
                groups.setdefault((str(r["file_id"]), r["version"], r["rendition_id"], r["sheet_no"]), []).append(r)
            hits = {}
            for key, rows in sorted(groups.items(), key=lambda kv: -len(kv[1]))[:10]:
                row = by_key.get(key[:3])
                if row is None:
                    continue
                try:
                    g1, _ = geom_of(row, key[3], 100)
                except KeyError:
                    continue
                pts = [(r["digits"], *p) for r in rows if (p := sheet.cell_point(g1, r["row_no"], r["col_no"]))]
                if pts:
                    hits[key] = pts
            v = sheet.vote(words, hits)
            if v is not None:
                row = by_key[v.sheet[:3]]
                for s in try_scales(c, row, 1 / v.scale):
                    def placed(g, pad, s=s):
                        r_ = sheet.refine(leak, g, pad, v.scale * s, v.dx * s, v.dy * s)
                        return (r_[0], r_[1], r_[3]) if r_ and r_[2] >= 0.3 else None
                    got = attempt(row, v.sheet[3], round(s * 100), placed)
                    if got and (res := result(row, v.sheet[3], got, "numbers", v.agree)):
                        return res
        # 2. A picked file: slide the picture over each sheet as it was sent (only sizes that were sent).
        if file_id:
            sent = c.execute("""select distinct m.version, m.rendition_id, ts.sheet_no, ts.scale from tile_sent ts join view_session vs on vs.id = ts.session_id
                                join marked_copy m on m.id = vs.copy_id where vs.file_id = %s order by m.version desc, ts.sheet_no, ts.scale""", (file_id,)).fetchall()
            for srow in sent[:MAX_TRACE_SHEETS]:
                row = by_key.get((file_id, srow["version"], srow["rendition_id"]))
                if row is None:
                    continue

                def placed(g, pad):
                    at = sheet.place_by_search(leak, g, pad)
                    return (at[0], at[1], leak) if at else None
                got = attempt(row, srow["sheet_no"], srow["scale"], placed)
                if got and (res := result(row, srow["sheet_no"], got, "search")):
                    return res
        if not best["placed"]:
            return None
        row = best["row"]
        return {"found": False, "method": None, "reason": "the sheet was found, but the picture shows too little of it to name anyone",
                "page": best["sheet"], "code": None, "version": row["version"] if row else None, "latest_version": row["latest"] if row else None,
                "person": None, "unassigned_copy": False, "file": {"id": str(row["file_id"]), "name": row["name"]} if row else None,
                "sheet": layout_of(row)["sheets"][best["sheet"] - 1]["name"] if row else None, "cells": best["cells"], "numbers": best["numbers"],
                "score": round(best["z"], 1), "how": best["how"]}

    @app.post("/api/rooms/{rid}/trace")
    def trace_room(rid: str, image: UploadFile, uid: str = Depends(user)):
        """Trace a leaked picture of a spreadsheet without saying which file it is from. The picture
        is opened and its numbers are read in the sandboxed document service (ocr.py), never here;
        the numbers are looked up among every sheet in the room. Names a person only when the
        score clears sheet.Z_NAME; otherwise "not found"."""
        raw = image.file.read(30 * 1024 * 1024 + 1)
        if len(raw) > 30 * 1024 * 1024:
            raise HTTPException(413, "The image is larger than 30 MB")
        with db.tx(uid) as c:                          # who may trace is checked before the picture is opened
            staff_only(c)
            need(c, "oversight.trace", rid)
        res, leak, words = None, None, None
        if not convert.capabilities(spool).get("numbers"):
            reason = "Finding the file from a picture needs the number reader, which is not installed on this server. Pick the document instead."
        else:
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    leak, words = convert.read_numbers(raw, Path(tmp), spool)
                reason = "no spreadsheet in this room matches the numbers in the picture"
            except convert.NotAPicture:
                raise HTTPException(400, "That file is not an image") from None
            except convert.ConvertError as e:
                reason = str(e)
        with db.tx(uid) as c:
            need(c, "oversight.trace", rid)                 # again: this is a new transaction
            if leak is not None:
                res = trace_sheets(c, leak, rid, None, words=words)
            out = res or {"found": False, "method": None, "reason": reason, "page": None, "code": None, "version": None,
                          "latest_version": None, "person": None, "unassigned_copy": False, "file": None, "sheet": None}
            out["read"] = len(words) if words is not None else None
            c.execute("select log('leak.traced', %s, %s)", (rid, Jsonb({"file": out["file"]["id"] if out.get("file") else None,
                                                                          "found": out["found"], "code": out["code"], "sheet": True})))
        return out

    return {"trace_sheets": trace_sheets, "build_layout": build_layout, "keep_layout": keep_layout}
