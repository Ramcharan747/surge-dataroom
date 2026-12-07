# Browser check of the UI kit (frontend/src/ui.tsx "UI KIT" block) on the dev-only demo page #/uikit.
# Opens every menu and sheet by mouse and by keyboard on desktop, iPhone and Android sizes, checks roles,
# focus return, Esc layers, shortcuts and the typing guard, and saves screenshots. Also shoots the approved
# prototype in the same states for comparison (its viewer and phone states are in its own app-cleanup-shots).
#   python check_uikit.py <base url of a development build> <out dir> [prototype html]
# Build that serves #/uikit:  NODE_ENV=development npx vite build --mode development --outDir <dir>
# Chromium with device profiles (the server's WebKit does not match its Playwright version).
import sys, pathlib, time
from playwright.sync_api import sync_playwright

BASE, OUT = sys.argv[1].rstrip("/"), pathlib.Path(sys.argv[2]); OUT.mkdir(parents=True, exist_ok=True)
PROTO = pathlib.Path(sys.argv[3]).resolve().as_uri() if len(sys.argv) > 3 else None
results, errors = [], []

def check(name, ok, detail=""):
    results.append((name, bool(ok), detail)); print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))

def last(pg): return pg.locator("[data-last]").inner_text()
def menu(pg): return pg.locator(".amenu").first
def labels(pg, sel=".amenu >> nth=0"): return pg.eval_on_selector(sel, "m => [...m.children].map(c => c.matches('button') ? c.dataset.k : c.getAttribute('role') === 'separator' ? '-' : '#' + c.textContent)")
def focused(pg): return pg.evaluate("() => { const a = document.activeElement; return a ? (a.getAttribute('aria-label') || a.dataset.k || a.dataset.row || a.textContent || a.tagName).trim() : '' }")
def shot(pg, name): pg.screenshot(path=str(OUT / f"{name}.png"))

def desktop(b):
    ctx = b.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
    pg = ctx.new_page(); pg.on("pageerror", lambda e: errors.append(f"desktop: {e}"))
    pg.goto(BASE + "/#/uikit"); pg.wait_for_selector(".pbar"); pg.wait_for_timeout(300)
    shot(pg, "desktop-01-page")
    files = pg.locator("[data-demo=files]")
    # More by mouse
    more = files.locator(".amore"); more.click(); pg.wait_for_selector(".amenu")
    check("More opens by mouse", menu(pg).get_attribute("role") == "menu" and more.get_attribute("aria-expanded") == "true")
    ls = labels(pg)
    check("More: fixed group order with dividers", ls == ["Rename folder", "Folder details", "-", "View as", "Select all", "Duplicates", "-", "Copy link to this folder", "-", "Invite people", "Room settings", "Trace a leaked copy", "-", "Delete folder"], str(ls))
    d = pg.locator(".amenu .ami", has_text="Delete folder")
    check("Danger item last, red, disabled with its reason", d.get_attribute("aria-disabled") == "true" and "Not empty" in d.inner_text() and "d" in d.get_attribute("class").split())
    check("Shortcuts shown on the right", pg.locator(".amenu .ami", has_text="View as").locator(".amk").count() == 1 and ("⌘A" in pg.locator(".amenu").inner_text() or "Ctrl+A" in pg.locator(".amenu").inner_text()))
    check("Menu items have menu roles", pg.locator(".amenu [role=menuitem]").count() == 10)
    check("Focus moves into the menu", focused(pg) == "Rename folder", focused(pg))
    shot(pg, "desktop-02-more-mouse")
    pg.keyboard.press("Escape"); pg.wait_for_timeout(100)
    check("Esc closes the menu and focus returns to More", pg.locator(".amenu").count() == 0 and focused(pg) == "More", focused(pg))
    # outside click closes
    more.click(); pg.mouse.click(700, 860); pg.wait_for_timeout(100)
    check("Click outside closes the menu", pg.locator(".amenu").count() == 0)
    # More by keyboard: "." then arrows, submenu with →, Enter
    pg.locator("body").click(position={"x": 5, "y": 5}); pg.keyboard.press("."); pg.wait_for_selector(".amenu")
    check("'.' opens the page menu on its first item", focused(pg) == "Rename folder", focused(pg))
    pg.keyboard.press("ArrowDown"); pg.keyboard.press("ArrowDown")
    check("Arrow keys move (dividers skipped)", focused(pg) == "View as", focused(pg))
    pg.keyboard.press("End"); check("End goes to the last item, disabled ones included", focused(pg) == "Delete folder", focused(pg))
    pg.keyboard.press("Home"); pg.keyboard.press("v")
    check("A letter jumps to the next item starting with it", focused(pg) == "View as", focused(pg))
    pg.keyboard.press("ArrowRight"); pg.wait_for_timeout(100)
    check("→ opens the submenu on its first item", pg.locator(".amenu").count() == 2 and focused(pg) == "Halcyon Capital", focused(pg))
    shot(pg, "desktop-03-more-keyboard-submenu")
    pg.keyboard.press("ArrowLeft")
    check("← closes the submenu, focus back on its item", pg.locator(".amenu").count() == 1 and focused(pg) == "View as", focused(pg))
    pg.keyboard.press("ArrowRight"); pg.keyboard.press("Enter"); pg.wait_for_timeout(150)
    check("Enter runs the item and closes", pg.locator(".amenu").count() == 0 and "Viewing as Halcyon" in last(pg), last(pg))
    check("Focus returns to More after running", focused(pg) == "More", focused(pg))
    pg.keyboard.press("Escape"); pg.wait_for_timeout(100)
    check("Esc then leaves View as", pg.locator(".vkline").count() == 0)
    # ⇧V with the menu closed opens straight into the submenu
    pg.locator("body").click(position={"x": 5, "y": 5}); pg.keyboard.press("Shift+V"); pg.wait_for_timeout(150)
    check("⇧V opens View as with the menu closed", pg.locator(".amenu").count() == 2 and focused(pg) == "Halcyon Capital", focused(pg))
    pg.keyboard.press("Escape"); pg.keyboard.press("Escape"); pg.wait_for_timeout(100)
    check("Esc closes one menu level per press", pg.locator(".amenu").count() == 0)
    # primary with choices: N opens New, U inside runs Upload files; ⇧S runs Share
    pg.keyboard.press("n"); pg.wait_for_timeout(100)
    check("N opens New (the primary key)", pg.locator(".amenu").count() == 1 and labels(pg)[0] == "Upload files")
    shot(pg, "desktop-04-new")
    pg.keyboard.press("u"); pg.wait_for_timeout(100)
    check("A shown key runs its item inside the open menu", "Upload files" in last(pg), last(pg))
    pg.keyboard.press("Shift+S"); pg.wait_for_timeout(100)
    check("⇧S runs Share with no menu open", last(pg) == "Share folder", last(pg))
    # typing guard
    pg.locator("[data-page-search]").click(); pg.keyboard.type("n.?"); pg.keyboard.press("Shift+S"); pg.wait_for_timeout(100)
    check("Keys typed into a field are left alone", pg.locator(".amenu").count() == 0 and pg.locator("[data-page-search]").input_value() == "n.?S" and pg.locator(".modal").count() == 0)
    pg.keyboard.press("Escape"); pg.keyboard.press("Escape")
    # "/" focuses search, "?" opens the shortcuts sheet
    pg.locator("body").click(position={"x": 5, "y": 5}); pg.keyboard.press("/")
    check("'/' focuses the page search", pg.evaluate("document.activeElement.hasAttribute('data-page-search')"))
    pg.locator("body").click(position={"x": 5, "y": 5}); pg.keyboard.press("?"); pg.wait_for_timeout(150)
    check("'?' opens the shortcuts sheet", pg.locator(".modal .skeys").count() == 1); shot(pg, "desktop-05-shortcuts")
    pg.keyboard.press("Escape"); pg.wait_for_timeout(100)
    pg.keyboard.press("g"); pg.keyboard.press("r"); pg.wait_for_timeout(50)
    check("G then R goes to a room tab", last(pg) == "Go to Requests", last(pg))
    # row menu: ⋯ by mouse, right-click, keyboard
    row = files.locator("tr").nth(1); row.hover()
    btn = row.locator(".rmenu")
    check("Row ⋯ shows on hover", float(btn.evaluate("e => getComputedStyle(e).opacity")) == 1)
    btn.click(); pg.wait_for_selector(".amenu")
    check("Row ⋯ opens the row menu", labels(pg)[:3] == ["Open", "Download original", "Share"] and labels(pg)[-1] == "Delete")
    shot(pg, "desktop-06-row-menu")
    pg.keyboard.press("Escape"); check("Esc returns focus to the row's ⋯", focused(pg).startswith("More for Quality"), focused(pg))
    bb = row.bounding_box(); pg.mouse.click(bb["x"] + 600, bb["y"] + 24, button="right"); pg.wait_for_timeout(100)
    mb = menu(pg).bounding_box()
    check("Right-click opens the same menu at the pointer", abs(mb["x"] - (bb["x"] + 600)) < 3 and labels(pg)[0] == "Open")
    shot(pg, "desktop-07-right-click")
    pg.keyboard.press("Escape"); check("Esc returns focus to the row", focused(pg) == "1.3", focused(pg))
    pg.keyboard.press("Shift+F10"); pg.wait_for_timeout(100)
    check("Shift+F10 on a focused row opens its menu", pg.locator(".amenu").count() == 1); pg.keyboard.press("Escape")
    pg.keyboard.press("F2"); pg.wait_for_timeout(50)
    check("A row item's key runs while the row has focus", last(pg).startswith("Rename Quality"), last(pg))
    # selection bar
    files.locator("tr").nth(0).locator("input").check(); files.locator("tr").nth(1).locator("input").check(); pg.wait_for_timeout(100)
    check("Checking rows turns the bar into the selection bar", "2 files selected" in files.locator(".pbar").inner_text())
    files.locator(".amore").click(); pg.wait_for_timeout(100)
    check("Selection More: actions then Delete last", labels(pg) == ["Move to", "Notify people", "Publish", "Unpublish", "-", "Delete"], str(labels(pg)))
    shot(pg, "desktop-08-selection-more")
    pg.keyboard.press("Escape"); check("First Esc closes the menu, selection stays", "selected" in files.locator(".pbar").inner_text())
    pg.keyboard.press("Escape"); pg.wait_for_timeout(100)
    check("Next Esc clears the selection", "selected" not in files.locator(".pbar").inner_text())
    # Filter, view tabs
    req = pg.locator("[data-demo=requests]")
    req.locator(".filterbtn").click(); pg.wait_for_timeout(100)
    check("Filter opens grouped checks", labels(pg) == ["#Status", "Open", "In progress", "Submitted", "-", "#Owner", "Anyone", "Mine", "No owner"], str(labels(pg)))
    pg.locator(".amenu .ami", has_text="In progress").click(); pg.wait_for_timeout(100)
    check("A check keeps the menu open and ticks", pg.locator(".amenu").count() == 1 and pg.locator(".amenu .ami", has_text="In progress").get_attribute("aria-checked") == "true")
    pg.keyboard.press("ArrowDown"); pg.keyboard.press("ArrowDown"); pg.keyboard.press("ArrowDown"); pg.keyboard.press("Space"); pg.wait_for_timeout(50)
    check("Space ticks by keyboard", pg.locator(".amenu .ami", has_text="Mine").get_attribute("aria-checked") == "true", focused(pg))
    shot(pg, "desktop-09-filter")
    pg.keyboard.press("Escape")
    check("Filter shows its count and Clear", req.locator(".filterbtn .cnt").inner_text() == "2" and req.locator(".fclear").count() == 1)
    req.locator("[role=tab]").first.focus(); pg.keyboard.press("ArrowRight")
    check("← → move between view tabs", req.locator("[role=tab][aria-selected=true]").inner_text().startswith("Overdue") and focused(pg).startswith("Overdue"))
    shot(pg, "desktop-10-tabs-filter")
    fb, sb = req.locator(".filterbtn").bounding_box(), req.locator(".pfind").bounding_box()
    check("Filter is 32 high and centred with the search", round(fb["height"]) == 32 and abs((fb["y"] + fb["height"] / 2) - (sb["y"] + sb["height"] / 2)) <= 1, str((fb, sb)))
    req.locator(".fclear").click()
    # one item alone is a button, not a menu
    rooms = pg.locator("[data-demo=rooms]")
    check("A menu with one item is an outline button", rooms.locator(".amore").count() == 0 and rooms.locator(".abtn.ab-sec", has_text="Import rooms").count() == 1)
    # viewer bar: Tools by keyboard (Enter on the button), the toast that stays
    tools = pg.locator("[data-demo=viewer] .amore"); tools.focus(); pg.keyboard.press("Enter"); pg.wait_for_timeout(100)
    check("Enter on Tools opens it on the first item", focused(pg) == "Redact", focused(pg)); shot(pg, "desktop-11-tools")
    pg.keyboard.press("Escape")
    check("The version notice stays until acted on", pg.locator(".stoast").count() == 1)
    pg.locator(".stoast .sta").click(); pg.wait_for_timeout(100)
    check("Its action runs and it goes", pg.locator(".stoast").count() == 0 and last(pg) == "Opened version 4")
    # hit areas: 6 px above and beside the visible edge still lands on the button
    for name, sel in (("primary", "[data-demo=rooms] .abtn.ab-pri"), ("toggle", "[data-demo=files] .abtn.ab-tg"), ("More", "[data-demo=files] .amore")):
        r = pg.locator(sel).bounding_box()
        hit = pg.evaluate("([x,y,s]) => !!document.elementFromPoint(x,y)?.closest(s)", [r["x"] + r["width"] / 2, r["y"] - 5.5, sel])
        check(f"44 px hit area on {name} ({r['height']:.0f} drawn)", hit and round(r["height"]) == 32)
    # buyer: three items, Upload primary
    pg.locator(".vkrole input").check(); pg.wait_for_timeout(100); shot(pg, "desktop-12-buyer")
    pg.locator(".vkrole input").uncheck()
    # narrow: labels fold
    pg.set_viewport_size({"width": 990, "height": 800}); pg.wait_for_timeout(250)
    vb = pg.locator("[data-demo=viewer] .pbar")
    check("Under 1100 More folds to ⋯, under 1240 Edit and Download to icons, under 1000 Share",
          vb.evaluate("e => e.classList.contains('n1000') && e.classList.contains('n1100')") and not pg.locator("[data-demo=viewer] .amore .lb").is_visible() and not pg.locator("[data-demo=viewer] .abtn.ab-pri .lb").is_visible())
    shot(pg, "desktop-13-narrow-990")
    ctx.close()

def phone(b, dev, android):
    prof = dict(b_devices[dev]); ctx = b.new_context(**prof)
    pg = ctx.new_page(); pg.on("pageerror", lambda e: errors.append(f"{dev}: {e}"))
    tag = "android" if android else "iphone"
    pg.goto(BASE + "/#/uikit"); pg.wait_for_selector(".pbar.ph"); pg.wait_for_timeout(300)
    shot(pg, f"{tag}-01-page")
    files = pg.locator("[data-demo=files]")
    more = files.locator(".pbar .nb[aria-label=More]")
    glyph = more.inner_html()
    check(f"{tag}: nav bar shows {'⋮' if android else '⋯'}", ('cx="12" cy="5"' in glyph) == android)
    more.click(); pg.wait_for_timeout(500)
    sheet = ".amds" if android else ".vsh.acts"
    check(f"{tag}: ⋯ opens the {'bottom' if android else 'action'} sheet", pg.locator(sheet).count() == 1)
    rows = pg.locator((".amr" if android else ".acr:not(.acc)")).all_inner_texts()
    rows = [r.split("\n")[0] for r in rows]
    check(f"{tag}: secondary first, then the menu in its groups, delete last", rows[0] == "Share" and rows[-1] == "Delete folder" and rows.index("View as") < rows.index("Invite people"), str(rows))
    check(f"{tag}: no shortcuts on the phone", "Ctrl+A" not in pg.locator(sheet).inner_text() and "⌘A" not in pg.locator(sheet).inner_text() and "F2" not in pg.locator(sheet).inner_text())
    check(f"{tag}: {'no Cancel block' if android else 'Cancel is its own block'}", pg.locator(".acc").count() == (0 if android else 1))
    if not android:
        cb = pg.locator(".acc").bounding_box(); vh = pg.viewport_size["height"]
        check("iphone: Cancel stays on screen with a long menu", cb and cb["y"] + cb["height"] <= vh, str(cb))
    if android: check("android: dividers between groups", pg.locator(".amdv").count() == 5, str(pg.locator(".amdv").count()))
    shot(pg, f"{tag}-02-more-sheet")
    pg.locator(".amr, .acr", has_text="View as").first.click(); pg.wait_for_timeout(250)
    check(f"{tag}: a submenu replaces the rows", pg.locator(".amr, .acr:not(.acc)").first.inner_text().startswith("Halcyon"))
    shot(pg, f"{tag}-03-submenu")
    pg.locator(".amr, .acr", has_text="Bluestem").first.click(); pg.wait_for_timeout(500)
    check(f"{tag}: choosing runs it and the sheet goes", "Viewing as Bluestem" in last(pg) and pg.locator(sheet).count() == 0, last(pg))
    files.locator(".vkline .abtn").click()
    files.locator("tr").nth(1).locator(".rmenu").click(); pg.wait_for_timeout(500)
    check(f"{tag}: row menu opens as a sheet titled with the file", "Quality of earnings summary.pdf" in pg.locator(sheet).inner_text())
    shot(pg, f"{tag}-04-row-sheet")
    if android: pg.keyboard.press("Escape")
    else: pg.locator(".acc").click()
    pg.wait_for_timeout(500)
    check(f"{tag}: the sheet closes", pg.locator(sheet).count() == 0)
    files.locator(".pbar .nb[aria-label=New]").click(); pg.wait_for_timeout(500)
    check(f"{tag}: the primary icon opens its choices", "Upload files" in pg.locator(sheet).inner_text()); shot(pg, f"{tag}-05-new-sheet")
    pg.keyboard.press("Escape"); pg.wait_for_timeout(500)
    req = pg.locator("[data-demo=requests]")
    check(f"{tag}: four view tabs become a picker row", req.locator(".lrow.pick").count() == 1)
    req.locator(".filterbtn").click(); pg.wait_for_timeout(500)
    check(f"{tag}: Filter opens the filter sheet", pg.locator(".vsh .lgp").count() == 2); shot(pg, f"{tag}-06-filter-sheet")
    pg.keyboard.press("Escape"); pg.wait_for_timeout(400)
    ctx.close()

def prototype(b):
    if not PROTO: return
    for w, states in ((1440, [("files", "files", "#pmenu"), ("files-new", "files", "#newBtn"), ("files-sel", "files-sel", "#pmenu")]),):
        ctx = b.new_context(viewport={"width": w, "height": 900}); pg = ctx.new_page()
        for name, s, click in states:
            pg.goto(f"{PROTO}#s={s}&role=staff&dev=desktop&clean=1"); pg.wait_for_timeout(600)
            if pg.locator(click).count(): pg.locator(click).first.click(); pg.wait_for_timeout(200)
            shot(pg, f"proto-desktop-{name}")
        ctx.close()

with sync_playwright() as p:
    b_devices = p.devices
    b = p.chromium.launch()
    t0 = time.time()
    desktop(b)
    phone(b, "iPhone 14", False)
    phone(b, "Pixel 7", True)
    prototype(b)
    b.close()
fails = [r for r in results if not r[1]]
print(f"\n{len(results) - len(fails)} of {len(results)} checks passed in {time.time() - t0:.1f} s; page errors: {len(errors)}")
for e in errors[:20]: print("  page error:", e)
for f in fails: print("  FAIL:", f[0], f[2])
sys.exit(1 if fails or errors else 0)
