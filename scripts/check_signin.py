# Browser check of Package Z's screens against a throwaway instance (scripts/check_signin.sh). Usage:
#   check_signin.py BASE_URL OUT_DIR ENGINE[,ENGINE] [SIZES]     ENGINE: chromium or webkit; SIZES: 1440,1280,iphone
# Screens: the sign-in page (email, code, paused), inside after a right code (timed from Continue to the app),
# Settings > Security with the lock list and the "Confirm it is you" code before Unlock, Settings > Your account
# (devices), and an outside person's Your account. The dev-code note gives the codes (VDR_DEV_CODES=1, log mode).
import os, subprocess, sys, time
from playwright.sync_api import sync_playwright

BASE, OUT = sys.argv[1], sys.argv[2]
ENGINES = sys.argv[3].split(",")
SIZES = (sys.argv[4] if len(sys.argv) > 4 else "1440,1280,iphone").split(",")
OWNER = os.environ.get("CHECK_OWNER_DSN")          # set by the .sh on the server; absent from the Mac (no ageing step)
os.makedirs(OUT, exist_ok=True)
fails, times = [], []


def ok(cond, what):
    print(("PASS " if cond else "FAIL ") + what)
    if not cond:
        fails.append(what)


def sql(q):
    if OWNER:
        subprocess.run(["psql", OWNER, "-qc", "set search_path = vdr, public; " + q], check=True, capture_output=True)


def code_of(pg):
    pg.wait_for_selector(".devcode b.mono", timeout=10000)
    return pg.inner_text(".devcode b.mono").strip()


def type_code(pg, code, phone):
    if phone:
        pg.fill(".otp input", code)                      # six digits submit on their own
    else:
        pg.fill("input[aria-label='6 digit code']", code)
        pg.click(".signin button.btn.dark")


with sync_playwright() as p:
    for eng in ENGINES:
        b = getattr(p, eng).launch()
        for size in SIZES:
            phone = size == "iphone"
            vp = {"width": 393, "height": 852} if phone else {"width": int(size), "height": 900 if size == "1440" else 800}
            extra = {"device_scale_factor": 3, "has_touch": True, "is_mobile": eng == "chromium"} if phone else {}
            tag = f"{eng}-{size}"

            # 1. the sign-in page, and inside as an Admin
            ctx = b.new_context(viewport=vp, **extra); pg = ctx.new_page()
            errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
            t0 = time.perf_counter(); pg.goto(BASE + "/"); pg.wait_for_selector("#sgn-email")
            t_form = time.perf_counter() - t0
            if not phone:
                pg.wait_for_selector(".sgn-img", timeout=15000); t_photo = time.perf_counter() - t0
                ok(pg.is_visible(".sgn-art"), f"{tag}: photo half shown")
            else:
                t_photo = None
                ok(not pg.is_visible(".sgn-art"), f"{tag}: no photo under 900 px")
                ok(pg.evaluate("[...performance.getEntriesByType('resource')].every(r => !r.name.includes('/signin/'))"), f"{tag}: photo never fetched on the phone")
            pg.wait_for_timeout(600); pg.screenshot(path=f"{OUT}/{tag}-01-email.png")
            pg.fill("#sgn-email", "dana@surge.example")
            t1 = time.perf_counter(); pg.click(".signin button.btn.dark")
            code = code_of(pg); t_code = time.perf_counter() - t1
            pg.screenshot(path=f"{OUT}/{tag}-02-code.png")
            t2 = time.perf_counter(); type_code(pg, code, phone)
            pg.wait_for_selector('.sgn', state='detached', timeout=15000)
            pg.wait_for_load_state("networkidle"); t_in = time.perf_counter() - t2
            times.append((tag, t_form, t_photo, t_code, t_in))
            pg.screenshot(path=f"{OUT}/{tag}-03-inside.png")

            # 2. Settings > Security: the wrong-codes settings, the lock list, Unlock asks for a fresh code
            pg.goto(BASE + "/#/settings/security"); pg.wait_for_timeout(1200)
            lee = pg.locator("text=lee.park@harborridge.example").first
            ok(lee.count() > 0, f"{tag}: the live lock is listed")
            lee.scroll_into_view_if_needed(); pg.wait_for_timeout(300)
            pg.screenshot(path=f"{OUT}/{tag}-04-security.png", full_page=not phone)
            if OWNER and not phone:
                sql("update session set code_at = now() - interval '11 minutes' where revoked_at is null")
                pg.locator("tr", has_text="lee.park@harborridge.example").get_by_role("button", name="Unlock").click()
                pg.wait_for_selector(".recheck", timeout=8000); pg.wait_for_timeout(400)
                pg.screenshot(path=f"{OUT}/{tag}-05-recheck.png")
                pg.fill(".recheck input[aria-label='6 digit code']", code_of(pg))
                pg.get_by_role("button", name="Confirm").click()
                pg.wait_for_timeout(1200)
                ok(pg.locator("text=Unlocked by Dana Whitfield").count() > 0, f"{tag}: unlocked after the fresh code")
                pg.screenshot(path=f"{OUT}/{tag}-06-unlocked.png", full_page=True)
                sql("update signin_block set lifted_at = null, lifted_by = null where email = 'lee.park@harborridge.example'")

            # 3. Settings > Your account: the signed-in devices
            pg.goto(BASE + "/#/settings/account"); pg.wait_for_timeout(1200)
            ok(pg.locator("text=Sign out everywhere").count() > 0, f"{tag}: Sign out everywhere offered")
            pg.screenshot(path=f"{OUT}/{tag}-07-account.png", full_page=not phone)
            ok(not errs, f"{tag}: no page errors {errs[:2]}")
            ctx.close()

            # 4. an outside person: Your account
            ctx = b.new_context(viewport=vp, **extra); pg = ctx.new_page()
            pg.goto(BASE + "/"); pg.fill("#sgn-email", "jane.okafor@northgate.example"); pg.click(".signin button.btn.dark")
            type_code(pg, code_of(pg), phone); pg.wait_for_selector('.sgn', state='detached', timeout=15000)
            pg.goto(BASE + "/#/account"); pg.wait_for_timeout(1500)
            ok(pg.locator("text=Sign out everywhere").count() > 0, f"{tag}: outside person sees their devices")
            pg.screenshot(path=f"{OUT}/{tag}-08-outside-account.png")
            ctx.close()

            # 5. five wrong tries in a row, then paused (an address with no access, so nobody real is locked)
            ctx = b.new_context(viewport=vp, **extra); pg = ctx.new_page()
            pg.goto(BASE + "/"); pg.fill("#sgn-email", f"nobody-{eng}-{size}-{int(time.time())}@else.example"); pg.click(".signin button.btn.dark")
            pg.wait_for_selector(".otp input" if phone else "input[aria-label='6 digit code']")
            for _ in range(5):
                type_code(pg, "000000", phone); pg.wait_for_timeout(300)
                pg.wait_for_selector(".paused, .signin button.btn.dark:not([disabled])")   # the answer is back before the next try
                if pg.locator(".paused").count():
                    break
            if not pg.locator(".paused").count():
                print("  note:", pg.inner_text(".signin")[:300].replace("\n", " | "))
            pg.wait_for_selector(".paused", timeout=8000)
            ok(pg.inner_text(".paused h1") == "Sign-in is paused", f"{tag}: paused after the sixth try")
            pg.screenshot(path=f"{OUT}/{tag}-09-paused.png")
            ctx.close()
        b.close()

for t in times:
    print("TIME %s: form %.0f ms, photo %s, Continue to code %.0f ms, code to inside %.0f ms" % (
        t[0], t[1] * 1000, "-" if t[2] is None else "%.0f ms" % (t[2] * 1000), t[3] * 1000, t[4] * 1000))
print(f"{len(fails)} failed" if fails else "all passed")
sys.exit(1 if fails else 0)
