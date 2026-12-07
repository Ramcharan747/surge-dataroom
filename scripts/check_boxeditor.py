"""Browser check of the PDF box editor (package T), on a throwaway instance (scripts/check_boxeditor.sh).

    check_boxeditor.py BASE_URL OUTDIR chromium     desktop, 1440 and 1280: open, select, edit, reflow, resize,
                                                    bold, font notice, undo, Tools, save as a new version
    check_boxeditor.py BASE_URL OUTDIR webkit       iPhone 390 x 844 in WebKit (run from the Mac over a tunnel):
                                                    select, the Edit text sheet, the Format sheet, More, save

Each run uploads its own invented PDF ("Project Willow"), so the runs do not depend on each other. Prints PASS or
FAIL per step and a timings line in JSON; exits 1 when a step failed.
"""
import json, sys, time, zlib
from pathlib import Path
from playwright.sync_api import sync_playwright

B, OUT, ENGINE = sys.argv[1].rstrip("/"), Path(sys.argv[2]), sys.argv[3]
OUT.mkdir(parents=True, exist_ok=True)
H = {"X-Requested-With": "dataroom", "Origin": B}
results, timings = [], {}


def ok(name, cond, extra=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + (f"  ({extra})" if extra else ""), flush=True)


# ------------------------------------------------------------------ an invented two-page memo, written by hand
def memo_pdf() -> bytes:
    para = ["The company employs 312 people across two plants in Ohio and Tulsa, with",
            "a third line planned for 2027. Revenue grew 14% last year on new contracts",
            "with regional distributors, and gross margin held at 38% through the year.",
            "Management expects the Tulsa plant to reach full output by the third quarter."]
    p2 = ["Customers renewed through 2028 and the backlog stands at eleven months of",
          "output. Capital spending of $1.2M funds the new line without new debt."]
    def esc(t): return t.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    c1 = "BT /F2 20 Tf 72 712 Td (Project Willow: operations summary) Tj ET\n"
    c1 += "BT /F1 11 Tf 14 TL 72 670 Td " + " ".join(f"({esc(t)}) Tj T*" for t in para) + " ET\n"
    c1 += "BT /F1 11 Tf 14 TL 72 590 Td " + " ".join(f"({esc(t)}) Tj T*" for t in p2) + " ET\n"
    c2 = "BT /F1 11 Tf 72 712 Td (Second page: appendix with site details.) Tj ET\n"
    objs = ["<< /Type /Catalog /Pages 2 0 R >>",
            "<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R /F2 6 0 R >> >> /Contents 7 0 R >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R /F2 6 0 R >> >> /Contents 8 0 R >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>"]
    out, offs = bytearray(b"%PDF-1.7\n"), []
    for i, o in enumerate(objs):
        offs.append(len(out)); out += f"{i + 1} 0 obj\n{o}\nendobj\n".encode()
    for i, c in enumerate((c1, c2)):
        z = zlib.compress(c.encode())
        offs.append(len(out)); out += f"{7 + i} 0 obj\n<< /Length {len(z)} /Filter /FlateDecode >>\nstream\n".encode() + z + b"\nendstream\nendobj\n"
    x = len(out)
    out += f"xref\n0 {len(offs) + 1}\n0000000000 65535 f \n".encode() + b"".join(f"{o:010d} 00000 n \n".encode() for o in offs)
    out += f"trailer\n<< /Size {len(offs) + 1} /Root 1 0 R >>\nstartxref\n{x}\n%%EOF\n".encode()
    return bytes(out)


def login(ctx, email="perf@surge.example"):
    code = ctx.request.post(B + "/api/auth/start", data={"email": email}, headers=H).json()["dev_code"]
    assert ctx.request.post(B + "/api/auth/verify", data={"email": email, "code": code}, headers=H).ok


def upload(ctx, name):
    rq = ctx.request
    rooms = rq.get(B + "/api/rooms", headers=H).json()
    rooms = rooms.get("rooms", rooms) if isinstance(rooms, dict) else rooms
    rid = next((r["id"] for r in rooms if r["name"] == "Project Willow (box editor check)"), None)
    if not rid:
        rid = rq.post(B + "/api/rooms", data={"name": "Project Willow (box editor check)", "kind": "deal"}, headers=H).json()["id"]
    fin = {x["name"]: x["id"] for x in rq.get(f"{B}/api/rooms/{rid}", headers=H).json()["folders"]}["Financials"]
    r = rq.post(f"{B}/api/folders/{fin}/files", headers=H,
                multipart={"file": {"name": name, "mimeType": "application/pdf", "buffer": memo_pdf()}}).json()
    for _ in range(600):
        if rq.get(f"{B}/api/uploads/{r['upload_id']}", headers=H).json()["stage"] == "ready":
            break
        time.sleep(0.2)
    return rid, fin, r["id"]


def shot(page, name):
    p = OUT / name; page.screenshot(path=str(p)); print("shot", p, flush=True)


def open_editor(page, rid, fin, fid, name):
    page.goto(f"{B}/#/room/{rid}/files/{fin}")
    page.get_by_text(name).first.wait_for(timeout=30000)
    t0 = page.evaluate("performance.now()")
    page.evaluate("""([id, name, roomId]) => window.dispatchEvent(new CustomEvent('vdr:edit', {detail: {id, name, roomId}}))""", [fid, name, rid])
    page.locator(".bxbox").first.wait_for(timeout=60000)
    page.wait_for_function("() => [...document.querySelectorAll('.bxpage img')].slice(0, 1).every(i => i.complete && i.naturalWidth > 0)", timeout=60000)
    return page.evaluate("performance.now()") - t0


def para(page):
    return page.locator('.bxbox[aria-label^="The company employs"]').first


def wait_preview(page, t0, timeout=30000):
    """The newest page image is a preview (data: URL) that loaded after t0; returns ms from t0."""
    page.wait_for_function("""(t0) => (window.__boxTiming?.lastCommit || 0) >= t0 && !document.querySelector('.bxtext:not(.live)')""", arg=t0, timeout=timeout)
    return page.evaluate("performance.now()") - t0


def desktop(br, W):
    ctx = br.new_context(viewport={"width": W, "height": 900}, device_scale_factor=1, bypass_csp=True)
    ctx.set_default_timeout(30000)
    global LAST
    LAST = ctx
    login(ctx)
    name = f"Willow memo {W}.pdf"
    rid, fin, fid = upload(ctx, name)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    ms = open_editor(page, rid, fin, fid, name)
    timings[f"{W}_open_ms"] = round(ms)
    ok(f"{W} opens with boxes on page 1", page.locator(".bxbox").count() >= 3, f"{round(ms)} ms")
    ok(f"{W} the PDF itself never reached the browser", not page.evaluate("performance.getEntriesByType('resource').some(r => /\\.pdf($|\\?)|\\/download|\\/original/.test(r.name))"))
    page.wait_for_timeout(400)
    shot(page, f"{W}-1-open.png")

    # select
    p = para(page)
    b0 = p.bounding_box()
    t = page.evaluate("performance.now()")
    p.click(position={"x": 30, "y": 6})
    page.locator(".bxbox.sel").wait_for()
    sel_ms = page.evaluate("(t) => (window.__boxTiming.selected || 0) - t", t)
    timings[f"{W}_select_ms"] = round(page.evaluate("performance.now()") - t)
    ok(f"{W} click selects the paragraph", page.locator(".bxbox.sel .bxh").count() == 8, f"handler {round(sel_ms)} ms")
    ok(f"{W} status names the block", "Paragraph" in page.locator(".bxstatus").inner_text())
    shot(page, f"{W}-2-select.png")

    # edit: Enter, type at the end, Esc -> reflow
    page.keyboard.press("Enter")
    page.locator(".bxbox.ed .bxtext.live").wait_for()
    # change a word inside the text (312 -> 334), then add a sentence at the end
    page.evaluate("""() => { const el = document.querySelector('.bxbox.ed .bxtext.live'); const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
      let n; while ((n = w.nextNode())) { const i = n.textContent.indexOf('312'); if (i >= 0) { const r = document.createRange(); r.setStart(n, i); r.setEnd(n, i + 3);
      const s = getSelection(); s.removeAllRanges(); s.addRange(r); return; } } }""")
    page.keyboard.type("334")
    page.keyboard.press("Control+End")
    page.keyboard.type(" A fourth shift starts in May, adding forty jobs at the Ohio plant.")
    shot(page, f"{W}-3-editing.png")
    t = page.evaluate("performance.now()")
    page.keyboard.press("Escape")
    timings[f"{W}_edit_preview_ms"] = round(wait_preview(page, t))
    modes = page.evaluate("(window.__boxReport || []).map(r => r.action + ':' + r.mode + (r.overflow ? ':overflow' : ''))")
    print(f"REPORT {W} edit {modes}", flush=True)
    page.wait_for_timeout(300)
    b1 = page.locator(".bxbox.sel").bounding_box()
    ok(f"{W} typed text reflows to more lines", b1["height"] > b0["height"] + 8, f"box {round(b0['height'])} -> {round(b1['height'])} px")
    ok(f"{W} the font notice shows once", page.locator(".stoast, [role=status]").filter(has_text="Helvetica").count() >= 1 or page.get_by_text("Liberation Sans").count() >= 1)
    shot(page, f"{W}-4-reflow-and-font-notice.png")
    close = page.locator("button[aria-label='Dismiss'], button[aria-label='Close']").filter(has_text="").first
    if close.count():
        close.click()

    # resize: drag the right handle 160 px left -> narrower box, more lines
    h = page.locator(".bxbox.sel .bxh.e"); hb = h.bounding_box()
    x, y = hb["x"] + 4, hb["y"] + 4
    page.mouse.move(x, y); page.mouse.down(); page.mouse.move(x - 80, y, steps=4); page.mouse.move(x - 160, y, steps=4)
    shot(page, f"{W}-5-resizing.png")
    t = page.evaluate("performance.now()")
    page.mouse.up()
    timings[f"{W}_resize_preview_ms"] = round(wait_preview(page, t))
    page.wait_for_timeout(300)
    b2 = page.locator(".bxbox.sel").bounding_box()
    ok(f"{W} resize narrows the box and the text reflows", b2["width"] < b1["width"] - 100 and b2["height"] > b1["height"] + 8,
       f"{round(b1['width'])}x{round(b1['height'])} -> {round(b2['width'])}x{round(b2['height'])}")
    shot(page, f"{W}-6-resized.png")

    # bold from the text bar
    t = page.evaluate("performance.now()")
    page.locator(".bxbar .bxb").click()
    wait_preview(page, t)
    ok(f"{W} bold turns on for the box", page.locator(".bxbar .bxb.on").count() == 1)

    # font menu
    page.locator(".bxbar .bxfont").click()
    page.locator(".amenu").first.wait_for()
    shot(page, f"{W}-7-font-menu.png")
    page.keyboard.press("Escape")

    # undo twice (bold, resize) -> back to the reflowed width
    page.locator(".bxdesk").click(position={"x": 5, "y": 5})
    page.keyboard.press("Control+z")
    page.keyboard.press("Control+z")
    page.wait_for_timeout(200)
    shot(page, f"{W}-8-undo.png")
    t = page.evaluate("performance.now()")
    page.wait_for_function("() => !document.querySelector('.bxtext:not(.live)')", timeout=30000)
    page.wait_for_timeout(500)
    p = para(page)
    b3 = p.bounding_box()
    ok(f"{W} undo puts the width back", abs(b3["width"] - b1["width"]) < 3, f"{round(b3['width'])} vs {round(b1['width'])}")
    ok(f"{W} undo toast offers Redo", page.get_by_text("Undone:").count() >= 1)

    # Tools menu with "."
    p.click(position={"x": 30, "y": 6})
    page.keyboard.press(".")
    page.locator(".amenu").first.wait_for()
    shot(page, f"{W}-9-tools.png")
    page.keyboard.press("Escape")

    # save as new version
    page.locator(".ednote").fill("Headcount line updated")
    t = page.evaluate("performance.now()")
    page.locator(".edbar .btn.dark").click()
    page.get_by_text("Saved as version 2").first.wait_for(timeout=60000)
    timings[f"{W}_save_ms"] = round(page.evaluate("performance.now()") - t)
    timings[f"{W}_save_request_ms"] = round(page.evaluate("window.__boxTiming.save || 0"))
    saved = page.evaluate("(window.__boxSaved || []).map(r => r.action + ':' + r.mode)")
    print(f"REPORT {W} save {saved}", flush=True)
    if any(m.endswith(":cover") for m in saved):
        ok(f"{W} a covered save says the old words stay", page.get_by_text("old words are still in the file").count() >= 1)
    page.wait_for_timeout(600)
    shot(page, f"{W}-10-saved.png")
    vs = ctx.request.get(f"{B}/api/files/{fid}/versions", headers=H).json()
    ok(f"{W} version 2 exists with the note", vs and vs[0]["version"] == 2 and vs[0]["note"] == "Headcount line updated", str(vs[:1])[:160])
    # the saved version reopens at the narrow-then-undone width: the paragraph is back to its first width
    page.locator(".bxbox").first.wait_for()
    ok(f"{W} the saved page has the new sentence", page.locator('.bxbox[aria-label*="fourth shift"]').count() >= 1)
    ok(f"{W} no page errors", not errors, "; ".join(errors[:2]))
    ctx.close()


def phone(br):
    ua = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1"
    ctx = br.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=3, is_mobile=True, has_touch=True, user_agent=ua, bypass_csp=True)
    login(ctx)
    name = "Willow memo phone.pdf"
    rid, fin, fid = upload(ctx, name)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    ms = open_editor(page, rid, fin, fid, name)
    timings["phone_open_ms"] = round(ms)
    page.wait_for_timeout(500)
    shot(page, "phone-1-open.png")
    ok("phone shows the bottom toolbar, not the text bar", page.locator(".bxptools").is_visible() and page.locator(".bxbar").count() == 0)
    hits = page.evaluate("() => [...document.querySelectorAll('.bxptools button')].map(b => { const r = b.getBoundingClientRect(); return Math.min(r.width, r.height); })")
    ok("phone toolbar hit areas are 44 px", min(hits) >= 44, str(hits))
    para(page).tap(position={"x": 20, "y": 4})
    page.locator(".bxbox.sel").wait_for()
    shot(page, "phone-2-selected.png")
    page.locator(".bxptools button[aria-label='Edit text']").tap()
    page.locator(".bxta").wait_for()
    page.locator(".bxta").fill(page.locator(".bxta").input_value().replace("312", "334"))
    page.wait_for_timeout(500)
    shot(page, "phone-3-edit-sheet.png")
    t = page.evaluate("performance.now()")
    page.get_by_role("button", name="Done").tap()
    timings["phone_edit_preview_ms"] = round(wait_preview(page, t))
    page.wait_for_timeout(400)
    shot(page, "phone-4-edited.png")
    page.locator(".bxptools button[aria-label='Format']").tap()
    page.get_by_text("Alignment").first.wait_for(timeout=3000) if page.get_by_text("Alignment").count() else page.locator(".bxseg").wait_for()
    page.wait_for_timeout(500)
    shot(page, "phone-5-format-sheet.png")
    page.get_by_role("button", name="Done").tap()
    page.wait_for_timeout(300)
    page.locator(".bxptools button[aria-label='More']").tap()
    page.wait_for_timeout(500)
    shot(page, "phone-6-more.png")
    ok("phone More lists the tools", page.get_by_text("Add a text box").count() >= 1)
    page.get_by_role("button", name="Cancel").last.tap()
    page.wait_for_timeout(400)
    t = page.evaluate("performance.now()")
    page.locator(".edbar .btn.dark").tap()
    page.get_by_text("Saved as version 2").first.wait_for(timeout=60000)
    timings["phone_save_ms"] = round(page.evaluate("performance.now()") - t)
    print("REPORT phone save", page.evaluate("(window.__boxSaved || []).map(r => r.action + ':' + r.mode)"), flush=True)
    shot(page, "phone-7-saved.png")
    ok("phone no page errors", not errors, "; ".join(errors[:2]))
    ctx.close()


with sync_playwright() as pw:
    if ENGINE == "webkit":
        import os
        exe = os.environ.get("WEBKIT_EXE")
        br = pw.webkit.launch(executable_path=exe) if exe else pw.webkit.launch()
        phone(br)
    else:
        br = pw.chromium.launch(executable_path="/root/.cache/ms-playwright/chromium-1148/chrome-linux/chrome", args=["--no-sandbox"])
        for W in (1440, 1280):
            try:
                desktop(br, W)
            except Exception as e:      # a step that times out is a failure, the other width still runs
                import traceback; traceback.print_exc()
                ok(f"{W} ran to the end", False, repr(e)[:300])
    br.close()

print("TIMINGS " + json.dumps(timings))
print(f"{sum(r[1] for r in results)} passed, {sum(not r[1] for r in results)} failed")
sys.exit(0 if all(r[1] for r in results) else 1)
