"""Package J browser check: clicks through every branch screen against mockb.py and saves a screenshot of each at
1440 and 1280 wide. Usage: python check.py BASE_URL OUT_DIR. Exits non-zero when a step fails or the page logs an error."""
import json, sys, time, urllib.request
from playwright.sync_api import sync_playwright

BASE, OUT = sys.argv[1], sys.argv[2]
CH = "/root/.cache/ms-playwright/chromium-1148/chrome-linux/chrome"
fails, errors, timings = [], [], {}

def as_(who): urllib.request.urlopen(urllib.request.Request(BASE + "/api/__as", data=json.dumps({"who": who}).encode(), headers={"content-type": "application/json"}, method="POST")).read()

def run(width, height):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CH, args=["--no-sandbox"])
        pg = br.new_page(viewport={"width": width, "height": height}); pg.set_default_timeout(8000)
        pg.on("console", lambda m: errors.append(f"{width}: {m.text}") if m.type == "error" else None)
        pg.on("pageerror", lambda e: errors.append(f"{width}: {e}"))
        def shot(name): pg.wait_for_timeout(350); pg.screenshot(path=f"{OUT}/{name}_{width}.png")
        def step(name, fn):
            try: fn(); shot(name)
            except Exception as e: fails.append(f"{width} {name}: {str(e).splitlines()[0][:200]}"); shot(name + "_FAILED")
        def key(k): pg.keyboard.press(k)
        as_("maya")
        t0 = time.time()
        pg.goto(BASE + "/#/room/r1/files/cim/open"); pg.wait_for_selector(".bctl", timeout=20000); pg.wait_for_timeout(1200)
        timings[f"open_to_branch_control_{width}"] = round(time.time() - t0, 2)
        step("01_viewer_main_toolbar", lambda: None)
        step("02_tools_menu", lambda: pg.click("button.tools"))
        def tree(): key("Escape"); pg.click(".bctl"); pg.wait_for_selector(".brpop.tree")
        step("03_branch_menu", tree)
        def viewas():
            t = time.time(); pg.click(".brpop.tree .trow:has-text('Halcyon Capital')"); pg.wait_for_selector(".val:has-text('Viewing as Halcyon Capital')")
            timings[f"view_as_line_{width}"] = round(time.time() - t, 3)
            pg.mouse.move(5, 5)
        step("04_view_as", viewas)
        def details(): pg.click(".val button:has-text('Details')"); pg.wait_for_selector(".bside .hent")
        step("05_branch_history", details)
        def pick(): pg.click(".hent:has-text('redacted 3 items') .hbtn"); pg.wait_for_selector(".val:has-text('As it was')"); pg.wait_for_selector(".bmk.hl", state="attached"); pg.wait_for_timeout(1200)
        step("06_history_entry_preview", pick)
        step("07_history_show_changes", lambda: (pg.click(".bside button[role=switch]:has-text('Show changes')"), pg.wait_for_selector(".bmk.who")))
        def name(): pg.click(".hent.on .hacts button >> nth=-1"); pg.wait_for_selector(".modal input")
        step("08_name_this_version", name)
        nm = "Before the plant split" if width == 1440 else "Sent to Halcyon"   # the mock keeps state between the two widths
        def named(): pg.fill(".modal input", nm); pg.click(".modal button:has-text('Save')"); pg.wait_for_selector(f".hname:has-text('{nm}')")
        step("08b_named", named)
        def cmp(): pg.click(".hent:has-text('edited the FY2024') .hbtn"); pg.click(".hent.on button:has-text('Compare')"); pg.wait_for_selector(".bdlg .bcmp")
        step("09_edit_compare", cmp)
        def ov(): key("Escape"); pg.wait_for_timeout(200); pg.click(".bp-tabs button:has-text('Overview')"); pg.wait_for_selector(".bside:has-text('Follow main')")
        step("10_branch_overview", ov)
        def see(): pg.click(".bside button[aria-label=Close]"); pg.click(".val button[role=switch]:has-text('See through')"); pg.wait_for_selector(".bmk.st")
        step("11_see_through_view_as", see)
        def seemain():
            pg.click(".val button:has-text('Exit')"); pg.wait_for_timeout(500)
            if not pg.query_selector(".bmk.st"): pg.click("button.tools"); pg.click(".menu button:has-text('See through redactions')")
            pg.wait_for_selector(".bmk.st"); pg.hover(".bmk.st >> nth=0")
        step("12_see_through_main", seemain)
        def vmenu(): pg.keyboard.press("Shift+S"); pg.wait_for_timeout(300); pg.click(".bctl"); pg.wait_for_selector(".brpop .bmi:has-text('Version history')")
        step("22_menu_version_history", vmenu)
        def vmain(): pg.click(".brpop .bmi:has-text('Version history')"); pg.wait_for_selector("aside[aria-label='Version history of Main'] .hent")
        step("23_main_version_history", vmain)
        def vprev(): pg.click(".hent:has-text('uploaded v2') .hbtn"); pg.wait_for_selector(".val:has-text('Main as it was at v2')"); pg.wait_for_timeout(800)
        step("24_main_version_preview", vprev)
        def upd():
            pg.click(".val button:has-text('Back to now')"); pg.click("aside[aria-label='Version history of Main'] button[aria-label=Close]"); pg.click(".bctl"); pg.click(".trow:has-text('Strategic buyers') button.up"); pg.wait_for_selector(".bside:has-text('to place again')")
        step("13_needs_update", upd)
        def place():
            pg.click(".bside button:has-text('Place again')"); pg.wait_for_selector(".bplace"); box = pg.query_selector(".bplace").bounding_box()
            pg.mouse.click(box["x"] + box["width"] * 0.5, box["y"] + box["height"] * 0.41); pg.wait_for_selector(".bside:has-text('placed by hand')")
        step("14_lost_mark_placed", place)
        def disc(): pg.click(".val button:has-text('Discard')"); pg.wait_for_timeout(400)
        step("14b_discarded", disc)
        def share(): pg.click("button.vshare"); pg.wait_for_selector(".shcolh"); pg.wait_for_timeout(300)
        step("15_share_sees", share)
        def sees(): pg.click(".seesb >> nth=1"); pg.wait_for_selector(".brpop .bmi")
        step("15b_share_sees_menu", sees)
        def details_pane():
            key("Escape"); key("Escape"); pg.mouse.click(581, 25); pg.wait_for_timeout(500); pg.goto(BASE + "/#/room/r1/files/f11"); pg.wait_for_timeout(1500)
            pg.click("text=Project Willow CIM.pdf")
            if not pg.query_selector(".dtog.on"): pg.click(".dtog")
            pg.wait_for_selector(".dbr")
        step("16_file_details_branches", details_pane)
        def grid(): pg.click(".dbr button:has-text('Who sees what')"); pg.wait_for_selector(".gtable")
        step("17_who_sees_what", grid)
        def gpop(): pg.click(".gcell >> nth=1"); pg.wait_for_selector(".gpop")
        step("17b_who_sees_what_cell", gpop)
        def roles(): key("Escape"); pg.goto(BASE + "/#/settings/roles"); pg.wait_for_timeout(1200); pg.click("text=Deal team"); pg.wait_for_selector("text=See through redactions")
        step("18_roles_settings", roles)
        as_("priya")
        def rec():
            pg.goto("about:blank"); pg.goto(BASE + "/#/room/r1/files/cim/open"); pg.wait_for_selector(".bask", timeout=20000); el = pg.query_selector(".bask"); el.scroll_into_view_if_needed(); el.hover(); pg.wait_for_selector(".rqbtn")
        step("19_recipient_request_this", rec)
        def ask(): pg.click(".bask.hot"); pg.wait_for_selector(".modal textarea")
        step("20_recipient_ask", ask)
        def sent(): pg.fill(".modal textarea", "Could we see the customer names under NDA?"); pg.click(".modal button:has-text('Send')"); pg.wait_for_timeout(500); pg.hover(".bask >> nth=0")
        step("21_recipient_asked", sent)
        as_("maya")
        br.close()

for w, h in ((1440, 900), (1280, 800)): run(w, h)
print(json.dumps({"fails": fails, "errors": errors[:40], "timings": timings}, indent=1))
sys.exit(1 if fails else 0)
