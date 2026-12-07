"""Editor open waterfall in a real browser, repeatable (plan section 10, package B).

Opens one Office file in the data room's editor from the viewer, the way a person does (pointer rests on
Edit, then a click), in headless Chromium, and prints for every opening:

    shell     the editor tab's own bar is on screen
    frame     Collabora's page answered Frame_Ready
    loaded    Collabora said Document_Loaded
    typing    the frame is shown, the document is loaded: a key pressed now lands in the document
    key       (with --type) a key pressed at "typing" was taken by the document (Doc_ModifiedStatus)

and the request waterfall after the click: start and end (ms after the click), status, method, path,
whether it came from the browser's cache, and the Server-Timing the API sent. The websocket's open and
its first message are listed too.

Latency is real, not emulated in the browser: the browser talks to a small TCP relay started here that
holds every chunk in each direction for half the round trip, and holds each new connection for one round
trip before it carries data (a tunnel's channel open). Websocket traffic, which Chromium's own throttling
leaves alone, is delayed the same way. Collabora reaches the API directly over WOPI, as in production.

    cold   a new browser profile (empty cache), first opening
    warm   the same browser, the editor closed and opened again (--runs times)

Sign-in uses a dev code (VDR_DEV_CODES=1 on the instance) or --cookie with a vdr_s value.

Usage (on the server, headless Chromium lives in /tmp/vdrpw):
    /tmp/vdrpw/bin/python scripts/measure_editor.py --base http://127.0.0.1:8871 --room R --file F \\
        --latency 250 --runs 3 [--cold 2] [--hover 400] [--type] [--json out.json]
Measure demo or test files only, and say so next to the numbers.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import socket
import statistics
import sys
import threading
import time
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

CHROME = "/root/.cache/ms-playwright/chromium-1148/chrome-linux/chrome"
H = {"X-Requested-With": "dataroom"}


# ------------------------------------------------------------------ the delaying relay
class Relay:
    """127.0.0.1:<port> -> target, every chunk held latency/2 each way, each new connection held one round trip."""

    def __init__(self, target: str, latency_ms: int):
        u = urlsplit(target)
        self.host, self.tport = u.hostname, u.port or 80
        self.half = latency_ms / 2000
        self.connect = latency_ms / 1000
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        self.port = s.getsockname()[1]
        s.close()
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self._run, daemon=True).start()
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.05)

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(asyncio.start_server(self._client, "127.0.0.1", self.port))
        self.loop.run_forever()

    async def _pipe(self, reader, writer, delay):
        q: asyncio.Queue = asyncio.Queue()

        async def send():
            while True:
                due, data = await q.get()
                wait = due - self.loop.time()
                if wait > 0:
                    await asyncio.sleep(wait)
                if data is None:
                    try:
                        writer.write_eof()
                    except OSError:
                        pass
                    return
                writer.write(data)
                await writer.drain()
        task = asyncio.create_task(send())
        try:
            while True:
                data = await reader.read(65536)
                await q.put((self.loop.time() + delay, data or None))
                if not data:
                    break
            await task
        except (OSError, asyncio.CancelledError):
            task.cancel()
        finally:
            try:
                writer.close()
            except OSError:
                pass

    async def _client(self, r1, w1):
        try:
            r2, w2 = await asyncio.open_connection(self.host, self.tport)
        except OSError:
            w1.close()
            return
        await asyncio.sleep(self.connect)
        await asyncio.gather(self._pipe(r1, w2, self.half), self._pipe(r2, w1, self.half), return_exceptions=True)


# ------------------------------------------------------------------ the browser
MARKS = """(() => {
  if (window.top !== window) return;
  window.__m = {};
  const mark = k => { if (window.__m[k] == null) window.__m[k] = performance.now(); };
  window.__mark = mark;
  window.addEventListener('message', e => {
    let m; try { m = typeof e.data === 'string' ? JSON.parse(e.data) : e.data; } catch (x) { return; }
    if (!m || !m.MessageId) return;
    const v = m.Values || {};
    if (m.MessageId === 'App_LoadingStatus' && v.Status === 'Frame_Ready') mark('frame');
    if (m.MessageId === 'App_LoadingStatus' && v.Status === 'Document_Loaded') mark('loaded');
    if (m.MessageId === 'Doc_ModifiedStatus' && v.Modified) mark('key');
  });
  const look = () => {
    if (document.querySelector('.ed .edbar')) mark('shell');
    const f = document.querySelector('iframe[data-vdr-editor="1"], .edoffice iframe');
    if (f && getComputedStyle(f).visibility === 'visible') mark('typing');
  };
  new MutationObserver(look).observe(document, { subtree: true, childList: true, attributes: true, attributeFilter: ['style', 'class', 'data-vdr-editor'] });
})();"""
DRAWN = """() => [...document.querySelectorAll('canvas[aria-label^="Page "]')].some(c => c.width)"""
STEPS = ("shell", "frame", "loaded", "typing", "key")


def strip(url: str) -> str:
    p = urlsplit(url)
    q = re.sub(r"(access_token|WOPISrc)=[^&]*", r"\1=…", p.query)
    return (p.path + ("?" + q if q else ""))[:110]


class Run:
    def __init__(self, page, cdp):
        self.page, self.reqs, self.ws, self.t0 = page, {}, [], None
        cdp.on("Network.requestWillBeSent", self._sent)
        cdp.on("Network.responseReceived", self._resp)
        cdp.on("Network.loadingFinished", self._done)
        cdp.on("Network.loadingFailed", self._done)
        cdp.on("Network.webSocketCreated", lambda e: self.ws.append({"id": e["requestId"], "url": e["url"], "s": time.time(), "first": None}))
        cdp.on("Network.webSocketFrameReceived", self._frame)
        cdp.send("Network.enable")

    def _sent(self, e):
        self.reqs[e["requestId"]] = {"s": time.time(), "e": None, "m": e["request"]["method"], "u": e["request"]["url"], "st": None,
                                     "cache": "", "timing": None}

    def _resp(self, e):
        x = self.reqs.get(e["requestId"])
        if not x:
            return
        r = e["response"]
        x["st"] = r["status"]
        x["cache"] = "prefetch" if r.get("fromPrefetchCache") else "cache" if r.get("fromDiskCache") or r.get("fromServiceWorker") else ""
        hd = {k.lower(): v for k, v in r.get("headers", {}).items()}
        x["timing"] = hd.get("server-timing")

    def _done(self, e):
        x = self.reqs.get(e["requestId"])
        if x and x["e"] is None:
            x["e"] = time.time()

    def _frame(self, e):
        for w in self.ws:
            if w["id"] == e["requestId"] and w["first"] is None:
                w["first"] = time.time()

    def reset(self):
        self.reqs.clear()
        self.ws.clear()


def ms(t, t0):
    return round((t - t0) * 1000) if t and t0 else None


def open_once(page, run: Run, fid: str, hover: int, type_key: bool, label: str, quiet: bool) -> dict:
    btn = page.locator('button[title^="Edit this file"]')
    btn.wait_for(timeout=30000)
    run.reset()
    btn.hover()
    page.wait_for_timeout(hover)
    page.evaluate("window.__m = {}")
    tclick = time.time()
    p0 = page.evaluate("performance.now()")
    btn.click()
    while time.time() - tclick < 40:
        m = page.evaluate("window.__m")
        if m.get("typing") is not None:
            break
        page.wait_for_timeout(15)
    m = page.evaluate("window.__m")
    if type_key and m.get("typing") is not None:
        f = page.locator('iframe[data-vdr-editor="1"], .edoffice iframe').first
        bb = f.bounding_box()
        page.mouse.click(bb["x"] + bb["width"] / 2, bb["y"] + bb["height"] / 3)
        page.keyboard.type("x")
        while time.time() - tclick < 40 and page.evaluate("window.__m").get("key") is None:
            page.wait_for_timeout(10)
        m = page.evaluate("window.__m")
    out = {"label": label, **{k: (round(m[k] - p0) if m.get(k) is not None else None) for k in STEPS}}
    if m.get("typing") is None:      # why the editor did not open: the reason the server put in the frame (editing.frame_error)
        out["error"] = page.evaluate("""() => [...document.querySelectorAll('iframe')].map(f => { try {
            const d = f.contentDocument; const e = d && d.querySelector('meta[name="vdr-error"]');
            return e ? e.content : null; } catch (x) { return null; } }).filter(Boolean).join('; ')""")
        print(f"   not opened: {out['error'] or 'no reason in the frame'}", file=sys.stderr)
    page.wait_for_timeout(1500)
    rows = []
    for x in sorted(run.reqs.values(), key=lambda x: x["s"]):
        rows.append({"start": ms(x["s"], tclick), "end": ms(x["e"], tclick), "status": x["st"], "method": x["m"],
                     "path": strip(x["u"]), "cache": x["cache"], "server_timing": x["timing"]})
    out["requests"] = rows
    out["websocket"] = [{"open": ms(w["s"], tclick), "first_message": ms(w["first"], tclick), "path": strip(w["url"])[:60]} for w in run.ws]
    if not quiet:
        print(f"== {label}: " + "  ".join(f"{k} {out[k]}" for k in STEPS if out[k] is not None or k != "key") + " (ms after click)")
        for r in rows:
            if "/api/sessions/" in r["path"] and ("/thumbs/" in r["path"] or "/seen" in r["path"] or r["path"].endswith("/shown")):
                continue
            st = f"  [{r['server_timing']}]" if r["server_timing"] else ""
            print(f"   {r['start']:>6} -> {str(r['end']):>6}  {r['status']} {r['method']:4} {r['path']}{'  (' + r['cache'] + ')' if r['cache'] else ''}{st}")
        for w in out["websocket"]:
            print(f"   ws open {w['open']}  first message {w['first_message']}  {w['path']}")
    return out


def close_editor(page, ids_room: str, fid: str, base: str, api):
    # the editor's tab is the last one; closing it shows the room, so go back to the viewer's tab
    page.evaluate("""() => { const b = [...document.querySelectorAll('#tabs .tab .cl')].pop(); if (b) b.click(); }""")
    page.wait_for_timeout(1200)
    api.delete(f"{base}/api/files/{fid}/edit/draft", headers=H)       # a key typed in --type mode: start every opening alike
    page.evaluate("""() => { const t = document.querySelector('#tabs div.tab'); if (t) t.click(); }""")
    page.wait_for_timeout(300)
    if not page.locator('button[title^="Edit this file"]').is_visible():
        page.goto(f"{base}/#/room/{ids_room}/files/{fid}/open")
        wait_drawn(page)


def wait_drawn(page):
    for _ in range(300):
        if page.evaluate(DRAWN):
            break
        page.wait_for_timeout(100)
    page.wait_for_timeout(1500)


def session(pw, args, base, cold_index: int, warm_runs: int, results: list):
    b = pw.chromium.launch(executable_path=args.chrome)
    ctx = b.new_context(viewport={"width": 1440, "height": 900}, service_workers="block")
    if args.cookie:
        ctx.add_cookies([{"name": "vdr_s", "value": args.cookie, "url": base}])
    else:
        code = ctx.request.post(base + "/api/auth/start", data={"email": args.email}, headers=H).json()["dev_code"]
        ctx.request.post(base + "/api/auth/verify", data={"email": args.email, "code": code}, headers=H)
    page = ctx.new_page()
    page.add_init_script(MARKS)
    page.on("pageerror", lambda e: print("pageerror:", str(e)[:200], file=sys.stderr))
    run = Run(page, ctx.new_cdp_session(page))
    page.goto(f"{base}/#/room/{args.room}/files/{args.file}/open")
    wait_drawn(page)
    results.append(open_once(page, run, args.file, args.hover, args.type, f"cold {cold_index + 1}", args.quiet))
    if args.shot and cold_index == 0:
        page.wait_for_timeout(1000)
        page.screenshot(path=args.shot)
    for i in range(warm_runs):
        close_editor(page, args.room, args.file, base, ctx.request)
        page.wait_for_timeout(args.gap)
        results.append(open_once(page, run, args.file, args.hover, args.type, f"warm {i + 1}", args.quiet))
    close_editor(page, args.room, args.file, base, ctx.request)
    b.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", required=True, help="the instance, e.g. http://127.0.0.1:8871")
    ap.add_argument("--room", required=True)
    ap.add_argument("--file", required=True)
    ap.add_argument("--email", default="perf@surge.example")
    ap.add_argument("--cookie", help="a vdr_s session value instead of a dev code")
    ap.add_argument("--latency", type=int, default=250, help="round trip in ms (0: no relay)")
    ap.add_argument("--cold", type=int, default=1, help="cold openings, each in a new browser profile")
    ap.add_argument("--runs", type=int, default=3, help="warm openings after each cold one")
    ap.add_argument("--hover", type=int, default=400, help="ms the pointer rests on Edit before the click")
    ap.add_argument("--gap", type=int, default=2000, help="ms between closing and the next opening")
    ap.add_argument("--type", action="store_true", help="press a key as soon as the frame shows and time when the document took it")
    ap.add_argument("--chrome", default=CHROME)
    ap.add_argument("--json", help="write every run here")
    ap.add_argument("--quiet", action="store_true", help="milestones summary only")
    ap.add_argument("--shot", help="a screenshot of the first opening, to check the editor sits in its tab")
    args = ap.parse_args()
    base = args.base.rstrip("/")
    if args.latency:
        relay = Relay(base, args.latency)
        base = f"http://127.0.0.1:{relay.port}"
    results: list = []
    with sync_playwright() as pw:
        for i in range(args.cold):
            session(pw, args, base, i, args.runs, results)
    print(f"\nSummary, latency {args.latency} ms (ms after click; median and range):")
    for kind in ("cold", "warm"):
        rs = [r for r in results if r["label"].startswith(kind)]
        if not rs:
            continue
        parts = []
        for k in STEPS:
            v = [r[k] for r in rs if r[k] is not None]
            if v:
                parts.append(f"{k} {round(statistics.median(v))} ({min(v)}-{max(v)})")
        print(f"  {kind:4} n={len(rs)}: " + "  ".join(parts))
    if args.json:
        json.dump({"latency": args.latency, "runs": results}, open(args.json, "w"), indent=1)


if __name__ == "__main__":
    main()
