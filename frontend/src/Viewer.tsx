import { MouseEvent as RMouseEvent, PointerEvent as RPointerEvent, ReactNode, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { api } from "./api";
import { Doc } from "./App";
import { Composer, DocTalk, ThreadCard } from "./Comments";
import { ShareDialog } from "./Share";
import { MidName, ago, dur, Empty, fmtDate, I, MenuButton, Modal, useAct, Skel, useLoad, useToast, may, useDownload, isPhone, Sheet, ListGroup, ListRow, size as fsize, whenSettled,
  Act, PhoneMenu, StayToast, menuRows, moreIcon } from "./ui";
import OfficeView, { OfficeHandle } from "./editors/OfficeView";
import { SheetView, SheetZoom, SHEET_STEPS } from "./SheetView";
import { mask, order, SItem, SResult, SuggestSection, REASON_LABEL } from "./Suggest";
import { warmEdit, warmRedact } from "./links";
import { LineId, ToolsMenu, useBranchViewer } from "./viewerslots";
import { AnchoredMark, BFile, branches, layerName, redactApi, VerifyReport } from "./redactApi";
import "./redact.css";

/** Where the Redact panel saves (B4, B5): Main, a branch, or a new branch for chosen people that starts from main or a branch. */
type SaveTo = { kind: "main" } | { kind: "branch"; id: string } | { kind: "new"; from: LineId };
/** The check after a save: main's new version (plan 5.4 on what was made), or a branch's draft being built, checked and published. */
type Check = { kind: "main"; version: number; report: VerifyReport | null }
  | { kind: "branch"; branch: string; name: string; state: string; phase: "building" | "live" | "held" | "failed" | "waiting"; report: VerifyReport | null; note?: string };

export const RATIO = 1584 / 1224;
// Pages are drawn by the server at exactly the number of screen pixels they cover, so text is as sharp
// as the screen allows and a screenshot is pixel for pixel what was sent (which is what lets a small
// crop be traced). Widths come from a ladder, every STEP device pixels; the page is laid out at the
// ladder width, never the other way round, so the browser does not resample it.
export const STEP = 64, MIN_W = 768, MAX_W = 4864, PAGE_100 = 816;          // 816 CSS px: a Letter page at 100 %
export type Zoom = "fit" | "page" | number;
export const STEPS = [50, 75, 100, 125, 150, 200];
export const zoomName = (z: Zoom) => z === "fit" ? "Fit width" : z === "page" ? "Fit page" : `${z}%`;
const savedZoom = (): Zoom => { try { const v = localStorage.getItem("vdr:zoom") || "fit"; return v === "fit" || v === "page" ? v : STEPS.includes(+v) ? +v : "fit"; } catch { return "fit"; } };
// A sheet has its own zoom: the steps the server draws, or Fit width (Fit page has no meaning for a sheet)
const savedSheetZoom = (): SheetZoom => { try { const v = localStorage.getItem("vdr:sheetzoom") || "100"; return v === "fit" ? "fit" : (SHEET_STEPS as readonly number[]).includes(+v) ? +v as SheetZoom : 100; } catch { return 100; } };
export const ratios = new Map<string, number>();                     // height over width of pages already seen

type Strip = { blob: Blob; height: number; strips: number; rows: number };
type StripResult = ({ status: "ready" } & Strip) | { status: "preparing"; soon?: boolean } | { status: "gone" | "updated" };
// Strips already fetched, kept in the browser (about 160 MB of image data, least recently used let go first),
// so a page scrolled back to is drawn again at once and a page fetched ahead is there when it is reached.
// Keys carry the visit, so nothing is reused across visits: each visit's own trace record is complete.
const CACHE_MAX = 160e6;
const stripCache = new Map<string, Strip>();
let stripBytes = 0;
const inflight = new Map<string, Promise<StripResult>>();     // one request per strip, whoever asks
const stripsOf = new Map<string, number>();                   // how many strips a page has at a width, once one has arrived
const asked = new Map<string, number>();                      // when each page of a visit was last asked for (the server's page rate)
const counted = new Set<string>();                            // pages the server has recorded as opened in this visit
const unshown = new Set<string>();                            // pages fetched ahead and not yet drawn: not recorded as opened yet
const skey = (sid: string, n: number, w: number, k: number) => `${sid}:${n}:${w}:${k}`;
export const hasStrip = (sid: string, n: number, w: number, k: number) => stripCache.has(skey(sid, n, w, k));

function keep(key: string, v: Strip) {
  stripCache.set(key, v); stripBytes += v.blob.size;
  if (stripBytes <= CACHE_MAX) return;
  // let go of the oldest first, but of pages in the reading window only when nothing else is left
  for (const pass of [0, 1]) for (const [old, o] of stripCache) {
    if (stripBytes <= CACHE_MAX || stripCache.size <= 1) return;
    if (old === key || (!pass && inWindow(old))) continue;
    stripCache.delete(old); stripBytes -= o.blob.size;
  }
}

/** One request. `ahead`: fetched before it is needed; the server records it as sent but not as opened. */
async function request(sid: string, n: number, w: number, k: number, base: string, ahead: boolean): Promise<StripResult> {
  const pk = `${sid}:${n}`;
  asked.set(pk, Date.now());
  try {
    const res = await fetch(`${base}/${sid}/pages/${n}?w=${w}&s=${k}`, { credentials: "same-origin",
      headers: { "x-requested-with": "dataroom", ...(ahead ? { "x-prefetch": "1" } : {}) } });
    if (res.status === 202) return { status: "preparing", soon: res.headers.get("x-waited") === "1" };   // the server already waited a moment: ask again at once
    if (res.status === 409) return { status: "updated" };              // a newer version replaced the one this visit was showing
    if (res.status === 401) window.dispatchEvent(new Event("vdr:signedout"));
    if (res.status === 429) {                                          // asked to slow down: nothing goes ahead for a while
      bgHold = Date.now() + 10000;
      if (!ahead) await new Promise(r => setTimeout(r, 1500));
      return { status: "preparing" };
    }
    if (!res.ok) return { status: "gone" };
    const v: Strip = { blob: await res.blob(), height: +(res.headers.get("x-page-height") || 0), strips: +(res.headers.get("x-strips") || 1), rows: +(res.headers.get("x-strip-height") || 1024) };
    keep(skey(sid, n, w, k), v); stripsOf.set(`${sid}:${n}:${w}`, v.strips);
    if (!ahead) { counted.add(pk); unshown.delete(pk); } else if (!counted.has(pk)) unshown.add(pk);
    return { status: "ready", ...v };
  } catch { return { status: "preparing" }; }                          // the network dropped: the page asks again
}

// Pages near the screen: at most four requests at once. Fetching ahead waits until none of those is
// running or waiting, and then runs at most two at a time, so it never holds up a page being looked at.
const FG_MAX = 4, BG_MAX = 2;
let fgActive = 0, bgActive = 0, fgIdleAt = 0, bgHold = 0, bgTimer = 0;
const fgQueue: (() => void)[] = [];

/** One full-width strip of a page at width w (device pixels).
 *  `base` is where the visit's pages are: the viewer's, or one side of a comparison (Compare.tsx). */
async function fetchStrip(sid: string, n: number, w: number, k: number, base = "/api/sessions"): Promise<StripResult> {
  const key = skey(sid, n, w, k), hit = stripCache.get(key);
  if (hit) { stripCache.delete(key); stripCache.set(key, hit); return { status: "ready", ...hit }; }
  const going = inflight.get(key);
  if (going) return going;                                             // already on its way (perhaps fetched ahead)
  const p = (async () => {
    if (fgActive >= FG_MAX) await new Promise<void>(r => fgQueue.push(r));
    fgActive++;
    try { return await request(sid, n, w, k, base, false); }
    finally { fgActive--; fgQueue.shift()?.(); if (!fgActive && !fgQueue.length) { fgIdleAt = performance.now(); kick(); } }
  })();
  inflight.set(key, p); p.finally(() => inflight.delete(key));
  return p;
}

/** A page of a viewer visit was drawn. A page that was only fetched ahead is recorded as opened now,
 *  as it would have been had it been fetched at this moment. */
function noteShown(sid: string, n: number, base?: string) {
  const pk = `${sid}:${n}`;
  if (base || !unshown.has(pk)) return;
  unshown.delete(pk); counted.add(pk);
  api.post(`/sessions/${sid}/pages/${n}/shown`).catch(() => { unshown.add(pk); counted.delete(pk); });
}

/** What to fetch ahead for the visit being read: its pages in order of need, at the width on screen,
 *  and the server's limit of distinct pages a minute (record_fetch), most of which it may use. */
type Plan = { sid: string; w: number; pages: number[]; rate: number };
let plan: Plan | null = null, planSet = new Set<number>();
const failed = new Map<string, number>();                     // strips that could not be fetched ahead, and until when to leave them
function inWindow(key: string) {
  if (!plan) return false;
  const [sid, n, w] = key.split(":");
  return sid === plan.sid && +w === plan.w && planSet.has(+n);
}
export function setPrefetch(p: Plan | null) { plan = p; planSet = new Set(p?.pages || []); kick(); }
export function clearPrefetch(sid: string) { if (plan?.sid === sid) setPrefetch(null); }

type Next = { n: number; k: number } | { wait: number } | null;
function next(): Next {
  if (!plan) return null;
  const now = Date.now();
  if (now < bgHold) return { wait: bgHold - now };
  const { sid, w, pages, rate } = plan;
  // distinct pages asked for in the last minute, as the server counts them, with a margin for the trip
  const recent = new Set<string>(); let oldest = Infinity;
  for (const [pk, t] of asked) {
    if (now - t > 120000) asked.delete(pk);
    else if (now - t < 63000 && pk.startsWith(sid + ":")) { recent.add(pk); oldest = Math.min(oldest, t); }
  }
  const budget = rate - Math.max(8, Math.ceil(rate / 4));            // the rest is kept for pages the person scrolls to
  let bytes = 0;
  for (const n of pages) for (let k = 0; k < (stripsOf.get(`${sid}:${n}:${w}`) ?? 1); k++) { const s = stripCache.get(skey(sid, n, w, k)); if (s) bytes += s.blob.size; }
  if (bytes > CACHE_MAX / 2) return null;                            // half the cache for the window ahead, the rest for what was read
  let waiting = Infinity;
  for (const n of pages) {
    const total = stripsOf.get(`${sid}:${n}:${w}`);
    for (let k = 0; k < (total ?? 1); k++) {
      const key = skey(sid, n, w, k);
      if (stripCache.has(key) || inflight.has(key)) continue;
      const f = failed.get(key);
      if (f && f > now) { waiting = Math.min(waiting, f - now); continue; }
      if (!recent.has(`${sid}:${n}`) && recent.size >= budget) return { wait: Math.max(250, oldest + 63000 - now) };
      return { n, k };
    }
  }
  return waiting < Infinity ? { wait: waiting } : null;
}

function kick() {
  clearTimeout(bgTimer);
  while (plan && bgActive < BG_MAX) {
    if (fgActive || fgQueue.length) return;                          // pages near the screen first; called again when they are done
    const idle = performance.now() - fgIdleAt;
    if (idle < 300) { bgTimer = window.setTimeout(kick, 300 - idle); return; }
    const x = next();
    if (!x) return;
    if ("wait" in x) { bgTimer = window.setTimeout(kick, x.wait); return; }
    const { sid, w } = plan, key = skey(sid, x.n, w, x.k);
    bgActive++;
    const p = request(sid, x.n, w, x.k, "/api/sessions", true);
    inflight.set(key, p);
    p.then(r => { if (r.status !== "ready") failed.set(key, Date.now() + (r.status === "preparing" ? 5000 : 600000)); })
      .finally(() => { inflight.delete(key); bgActive--; kick(); });
  }
}
/** The screen's device pixels per CSS pixel, kept current through browser zoom and a move to another monitor. */
export function useDpr() {
  const [d, setD] = useState(window.devicePixelRatio || 1);
  useEffect(() => {
    const on = () => setD(window.devicePixelRatio || 1);
    const mq = window.matchMedia(`(resolution: ${d}dppx)`);
    mq.addEventListener("change", on); window.addEventListener("resize", on);
    return () => { mq.removeEventListener("change", on); window.removeEventListener("resize", on); };
  }, [d]);
  return d;
}
/** A redaction box: fractions of the page as shown, from the top left. Boxes made by one text
 *  selection share a group, so they are listed and removed together. */
type RBox = { id: number; g: number; page: number; x: number; y: number; w: number; h: number; found?: string; kind?: "find" | "text" | "area" | "suggest";
  reason?: string; th?: string; sid?: string };     // an accepted suggestion: its category, the keyed hash of its text, and which one
type Area = Omit<RBox, "id" | "g">;
let nextBox = 1, nextGroup = 1;
const pct = (b: { x: number; y: number; w: number; h: number }) => ({ left: `${b.x * 100}%`, top: `${b.y * 100}%`, width: `${b.w * 100}%`, height: `${b.h * 100}%` });

/** Where each character sits on a page: [x, y, w, h, line, space before], fractions of the page. */
type Layout = { text: string; chars: number[][] };
const layouts = new Map<string, Promise<Layout>>();
// `v`: the version being marked when it is not the current one (a branch on an older base is marked on its own base)
const getLayout = (fileId: string, sid: string, n: number, v?: number) => {
  const k = `${sid}:${n}:${v || ""}`;
  if (!layouts.has(k)) layouts.set(k, api.get(v ? `/files/${fileId}/redact/v/${v}/text/${n}` : `/files/${fileId}/redact/text/${n}`).catch(() => ({ text: "", chars: [] })));
  return layouts.get(k)!;
};
/** The character nearest a point, weighting distance across lines more than along them, in page pixels. */
function nearest(L: Layout, x: number, y: number, W: number, H: number): [number, number] {
  let best = -1, bd = Infinity;
  for (let i = 0; i < L.chars.length; i++) {
    const [cx, cy, cw, ch] = L.chars[i];
    const dx = x < cx ? cx - x : x > cx + cw ? x - cx - cw : 0, dy = y < cy ? cy - y : y > cy + ch ? y - cy - ch : 0;
    const d = dx * W + dy * H * 3;
    if (d < bd) { bd = d; best = i; }
  }
  return [best, bd];
}
/** While dragging: the line under the pointer, or the closest line above or below it, then the character along that line,
 *  so dragging past the end of a short line (a title) keeps to that line instead of jumping to a longer one under it. */
function nearestOnLine(L: Layout, x: number, y: number, W: number, H: number) {
  const band = new Map<number, [number, number]>();
  for (const [, cy, , ch, ln] of L.chars) { const b = band.get(ln); band.set(ln, b ? [Math.min(b[0], cy), Math.max(b[1], cy + ch)] : [cy, cy + ch]); }
  let line = -1, ld = Infinity;
  band.forEach(([t, b], ln) => { const d = (y < t ? t - y : y > b ? y - b : 0) * H; if (d < ld) { ld = d; line = ln; } });
  let best = -1, bd = Infinity;
  for (let i = 0; i < L.chars.length; i++) {
    const [cx, , cw, , ln] = L.chars[i];
    if (ln !== line) continue;
    const d = (x < cx ? cx - x : x > cx + cw ? x - cx - cw : 0) * W;
    if (d < bd) { bd = d; best = i; }
  }
  return best;
}
/** One box per line for the characters from a to b. */
function lineBoxes(L: Layout, a: number, b: number) {
  const out: { x: number; y: number; w: number; h: number }[] = [];
  let cur: number[] | null = null, line = -1;
  for (let i = a; i <= b; i++) {
    const [x, y, w, h, ln] = L.chars[i];
    if (ln !== line || !cur) { if (cur) out.push({ x: cur[0], y: cur[1], w: cur[2] - cur[0], h: cur[3] - cur[1] }); cur = [x, y, x + w, y + h]; line = ln; }
    else cur = [Math.min(cur[0], x), Math.min(cur[1], y), Math.max(cur[2], x + w), Math.max(cur[3], y + h)];
  }
  if (cur) out.push({ x: cur[0], y: cur[1], w: cur[2] - cur[0], h: cur[3] - cur[1] });
  return out;
}
function textOf(L: Layout, a: number, b: number) {
  let s = "";
  for (let i = a; i <= b; i++) s += (i > a && (L.chars[i][5] || L.chars[i][4] !== L.chars[i - 1][4]) ? " " : "") + L.text[i];
  return s;
}
/** The word or line round one character, for double and triple click. */
function around(L: Layout, i: number, whole: "word" | "line"): [number, number] {
  let a = i, b = i;
  const same = (j: number, k: number) => L.chars[j][4] === L.chars[k][4];
  while (a > 0 && same(a - 1, i) && (whole === "line" || !L.chars[a][5])) a--;
  while (b < L.chars.length - 1 && same(b + 1, i) && (whole === "line" || !L.chars[b + 1][5])) b++;
  return [a, b];
}

/** One page. Loads only when it comes near the screen, a strip at a time; waits and retries while the person's copy is being prepared.
 *  `width` is the page's width on screen in CSS pixels and `W` the same in device pixels (0 until the column has been measured).
 *  When W changes (zoom, a resized window, another monitor) the picture already on screen stays, stretched, until the sharper one has arrived.
 *  In redaction mode, dragging across text selects it like in a document; dragging anywhere else marks an area. */
export function Page({ fileId, sid, n, width, W, root, onLoaded, onUpdated, register, boxes, drawing, onMark, onRemove, base, children, marks, cur, sugg, selSug, onSug, textV }: {
  fileId: string; sid: string; n: number; width: number; W: number; root: HTMLElement | null; onLoaded: (n: number) => void; onUpdated: () => void;
  register: (n: number, el: HTMLElement | null) => void; boxes: RBox[]; drawing: boolean; onMark: (bs: Area[], replaceLast?: boolean) => void; onRemove: (g: number) => void;
  base?: string; children?: ReactNode;      // a comparison side's pages (Compare.tsx), and what it draws over them
  marks?: number[][]; cur?: boolean;        // where a search's words sit on this page, and whether it is the page the search opened
  sugg?: SItem[]; selSug?: string | null; onSug?: (it: SItem, what: "pick" | "accept" | "reject") => void;   // suggestions still to review on this page
  textV?: number;                           // redacting a version other than the current one: its text layout
}) {
  const [state, setState] = useState<"idle" | "loading" | "preparing" | "ready" | "gone">("idle");
  const [shown, setShown] = useState(false);
  const [ratio, setRatio] = useState(() => ratios.get(`${sid}:${n}`) || RATIO);
  const [drag, setDrag] = useState<{ x0: number; y0: number; x1: number; y1: number } | null>(null);
  const [sel, setSel] = useState<{ a: number; b: number; anchor: [number, number]; clicks: number; moved: boolean } | null>(null);
  const [layout, setLayout] = useState<Layout | null>(null);
  const [overText, setOverText] = useState(false);
  const el = useRef<HTMLDivElement>(null), slot = useRef<HTMLDivElement>(null);
  const alive = useRef(true), clicks = useRef({ t: 0, n: 0, x: 0, y: 0 });
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => {
    const host = slot.current, pageEl = el.current;
    if (!W || !host || !pageEl) return;
    let dead = false, near = false, started = false, wait = 0;
    const timers: number[] = [];
    // The layer for this width goes on top of the one before it. The earlier picture is taken away only
    // when every strip of the new one is drawn, so there is never a blank or a flash in between.
    const earlier = (Array.from(host.children) as HTMLElement[]).reverse();
    const under = earlier.find(o => o.querySelector("canvas"));
    earlier.forEach(o => { if (o !== under) o.remove(); });
    const layer = document.createElement("div");
    layer.style.cssText = "position:absolute;inset:0";
    host.appendChild(layer);
    type S = { box: HTMLDivElement; state: "idle" | "loading" | "drawn"; near: boolean };
    const strips: S[] = [];
    const settle = () => { if (under && strips.length && strips.every(x => x.state === "drawn")) under.remove(); };
    const draw = async (k: number, blob: Blob) => {
      const bmp = await createImageBitmap(blob, { colorSpaceConversion: "none", premultiplyAlpha: "none" });
      if (dead) { bmp.close(); return; }
      const c = document.createElement("canvas");
      c.width = bmp.width; c.height = bmp.height;
      c.getContext("2d")!.drawImage(bmp, 0, 0); bmp.close();
      c.style.cssText = "position:absolute;left:0;top:0;width:100%;height:100%";
      c.setAttribute("aria-label", k ? `Page ${n}, part ${k + 1}` : `Page ${n}`); c.oncontextmenu = e => e.preventDefault();
      strips[k].box.replaceChildren(c); strips[k].state = "drawn";
      setShown(true); setState("ready"); onLoaded(n); noteShown(sid, n, base); settle();
    };
    const again = (f: () => void, ok: () => boolean, soon = false) => timers.push(window.setTimeout(() => { if (!dead && ok()) f(); }, soon ? 100 : 1500));
    const want = async (k: number) => {
      const st = strips[k];
      if (st.state !== "idle") return;
      st.state = "loading";
      const r = await fetchStrip(sid, n, W, k, base);
      if (dead) return;
      if (r.status === "ready") await draw(k, r.blob);
      else { st.state = "idle"; if (r.status === "preparing") again(() => want(k), () => st.near, r.soon); else if (r.status === "updated") onUpdated(); }
    };
    // Strips are fetched as they come within a screen of the visible part, not the whole page at once.
    const io = new IntersectionObserver(es => { for (const e of es) { const st = strips[+(e.target as HTMLElement).dataset.k!]; st.near = e.isIntersecting; if (st.near) want(+(e.target as HTMLElement).dataset.k!); } },
      { root, rootMargin: "100% 0px" });
    const first = async () => {
      if (started || dead) return;
      started = true; setState(s => s === "ready" ? s : "loading");
      const r = await fetchStrip(sid, n, W, 0, base);
      if (dead) return;
      if (r.status !== "ready") {
        started = false;
        if (r.status === "preparing") { setState(s => s === "ready" ? s : "preparing"); again(first, () => near, r.soon); }
        else { if (r.status === "updated") onUpdated(); if (!under) setState("gone"); }
        return;
      }
      const H = r.height || Math.round(W * RATIO);
      ratios.set(`${sid}:${n}`, H / W); setRatio(H / W);
      for (let k = 0; k < r.strips; k++) {
        const y0 = k * r.rows, y1 = k === r.strips - 1 ? H : (k + 1) * r.rows;
        const box = document.createElement("div");
        box.dataset.k = String(k);
        box.style.cssText = `position:absolute;left:0;width:100%;top:${y0 / H * 100}%;height:${(y1 - y0) / H * 100}%`;
        layer.appendChild(box); strips.push({ box, state: k ? "idle" : "loading", near: !k });
      }
      await draw(0, r.blob);
      if (!dead) strips.forEach(x => io.observe(x.box));          // strip 0 too: after a release it is asked for again like the rest
    };
    // A page is fetched once it has stayed near the screen for a moment, so dragging the scrollbar
    // past fifty pages does not fetch fifty pages. One screen ahead is fetched before it is needed,
    // and a page already fetched ahead is drawn at once.
    const pageIo = new IntersectionObserver(es => {
      near = es[0].isIntersecting; clearTimeout(wait);
      if (near && hasStrip(sid, n, W, 0)) first();
      else if (near) wait = window.setTimeout(() => { if (!dead && near) first(); }, 150);
    }, { root, rootMargin: "100% 0px" });
    pageIo.observe(pageEl);
    // Far from the screen the pictures are let go, or a long document at this resolution would hold gigabytes.
    const farIo = new IntersectionObserver(es => {
      if (es[0].isIntersecting || !strips.some(x => x.state === "drawn")) return;
      // a document in a tab that is not showing is not far away: keep its pages for when the tab comes back
      if (!pageEl.getClientRects().length) return;
      strips.forEach(x => { if (x.state === "drawn") { const c = x.box.firstElementChild as HTMLCanvasElement | null; if (c) c.width = c.height = 0; x.box.replaceChildren(); x.state = "idle"; } });
      under?.remove(); setShown(false); setState("idle");
      // Coming back, each strip is asked for again as it nears the screen (usually from the cache above).
      // The strip boxes stay laid out for that: the slot holding them is never hidden (a hidden slot has no
      // box, so `io` would never see a strip come near and the page would stay blank).
      strips.forEach(x => { io.unobserve(x.box); io.observe(x.box); });
    }, { root, rootMargin: "500% 0px" });
    farIo.observe(pageEl);
    return () => { dead = true; clearTimeout(wait); timers.forEach(clearTimeout); io.disconnect(); pageIo.disconnect(); farIo.disconnect(); };
  }, [sid, n, W, root, onLoaded, onUpdated, base]);
  useEffect(() => { setLayout(null); }, [textV]);
  useEffect(() => { if (drawing && shown && !layout) getLayout(fileId, sid, n, textV).then(l => { if (alive.current) setLayout(l); }); }, [drawing, shown, layout, fileId, sid, n, textV]);
  const H = width * ratio;
  const at = (e: RPointerEvent) => { const r = el.current!.getBoundingClientRect(); return [Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), Math.min(1, Math.max(0, (e.clientY - r.top) / r.height))]; };
  const onText = (x: number, y: number) => { if (!layout?.chars.length) return -1; const [i, d] = nearest(layout, x, y, width, H); return d <= 6 ? i : -1; };
  const down = (e: RPointerEvent) => {
    if (!drawing || e.button !== 0) return;
    e.preventDefault(); el.current!.setPointerCapture(e.pointerId);
    const [x, y] = at(e), c = clicks.current, now = performance.now();
    c.n = now - c.t < 450 && Math.abs(e.clientX - c.x) < 6 && Math.abs(e.clientY - c.y) < 6 ? c.n + 1 : 1;
    Object.assign(c, { t: now, x: e.clientX, y: e.clientY });
    const i = e.altKey ? -1 : onText(x, y);
    if (i >= 0 && layout) {
      const [a, b] = c.n >= 3 ? around(layout, i, "line") : c.n === 2 ? around(layout, i, "word") : [i, i];
      setSel({ a, b, anchor: [a, b], clicks: c.n, moved: false });
    } else setDrag({ x0: x, y0: y, x1: x, y1: y });
  };
  const move = (e: RPointerEvent) => {
    const [x, y] = at(e);
    if (sel && layout) {
      const i = nearestOnLine(layout, x, y, width, H);
      if (i < 0) return;
      const a = Math.min(sel.anchor[0], i), b = Math.max(sel.anchor[1], i);
      if (a !== sel.a || b !== sel.b) setSel({ ...sel, a, b, moved: true });
    } else if (drag) setDrag({ ...drag, x1: x, y1: y });
    else if (drawing) setOverText(!e.altKey && onText(x, y) >= 0);
  };
  const up = () => {
    if (sel && layout) {
      setSel(null);
      if (sel.clicks === 1 && !sel.moved) return;          // a plain click marks nothing; it may be the start of a double click
      const label = textOf(layout, sel.a, sel.b);
      // a triple click grows the word its double click marked into the whole line
      onMark(lineBoxes(layout, sel.a, sel.b).map(b => ({ ...b, page: n, found: label, kind: "text" as const })), sel.clicks >= 3 && !sel.moved);
      return;
    }
    if (!drag) return;
    const x = Math.min(drag.x0, drag.x1), y = Math.min(drag.y0, drag.y1), w = Math.abs(drag.x1 - drag.x0), h = Math.abs(drag.y1 - drag.y0);
    setDrag(null);
    if (w * width > 4 && h * H > 4) onMark([{ page: n, x, y, w, h, kind: "area" }]);       // a click without a drag marks nothing
  };
  const live = sel && layout ? lineBoxes(layout, sel.a, sel.b) : [];
  return <div ref={x => { (el as any).current = x; register(n, x); }} className={"rpg" + (drawing ? " drawing" + (overText || sel ? " text" : "") : "")} style={{ width, height: H }}
    onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={() => { setDrag(null); setSel(null); }} onPointerLeave={() => setOverText(false)}>
    <div ref={slot} className="cv" style={{ position: "relative" }} />
    {!shown && <div className="ph">{state === "gone" ? "This page is no longer available to you." : state === "preparing" ? <span><span className="spin" /> Preparing your copy of page {n}</span> : state === "loading" ? <span><span className="spin" /> Page {n}</span> : `Page ${n}`}</div>}
    {boxes.map(b => <div key={b.id} className={"rbox pend" + (b.kind === "find" ? " found" : "")} style={pct(b)} title={b.found ? `“${b.found}”` : "Marked area"}>
      {drawing && <button onPointerDown={e => e.stopPropagation()} onClick={() => onRemove(b.g)} aria-label="Remove"><I n="x" s /></button>}</div>)}
    {shown && marks?.map(([x, y, w, h], k) => <div key={"m" + k} className={"hitm" + (cur ? " cur" : "")} style={pct({ x, y, w, h })} />)}
    {sugg?.map(it => it.boxes.map((b, k) => <div key={it.id + k} className={"sbox" + (selSug === it.id ? " on" : "")} style={pct(b)} title={`${it.why}. A accepts, R rejects.`}
      onPointerDown={e => { e.stopPropagation(); onSug?.(it, "pick"); }}>
      {k === 0 && selSug === it.id && <span className="sbar" onPointerDown={e => e.stopPropagation()}>
        <button onClick={() => onSug?.(it, "accept")} aria-label="Accept" title="Accept (A)"><I n="check" s /></button>
        <button onClick={() => onSug?.(it, "reject")} aria-label="Reject" title="Reject (R)"><I n="x" s /></button></span>}</div>))}
    {live.map((b, k) => <div key={k} className="rsel" style={pct(b)} />)}
    {drag && <div className="rbox live" style={pct({ x: Math.min(drag.x0, drag.x1), y: Math.min(drag.y0, drag.y1), w: Math.abs(drag.x1 - drag.x0), h: Math.abs(drag.y1 - drag.y0) })} />}
    {children}
  </div>;
}

/** The page rail: a small picture of each page, loaded as it scrolls into view. */
function Thumb({ sid, n, on, notes, marked, root, onClick }: { sid: string; n: number; on: boolean; notes: boolean; marked: boolean; root: HTMLElement | null; onClick: () => void }) {
  const [tries, setTries] = useState(-1), [shown, setShown] = useState(false);
  const el = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!el.current) return;
    const io = new IntersectionObserver(es => { if (es[0].isIntersecting) { setTries(t => t < 0 ? 0 : t); io.disconnect(); } }, { root, rootMargin: "300px 0px" });
    io.observe(el.current);
    return () => io.disconnect();
  }, [root]);
  useEffect(() => { if (on) el.current?.scrollIntoView({ block: "nearest" }); }, [on]);
  return <button ref={el} className={"pt" + (on ? " on" : "")} onClick={onClick} aria-label={`Page ${n}`} aria-current={on ? "page" : undefined}>
    <span className="tf">{tries >= 0 && <img src={`/api/sessions/${sid}/thumbs/${n}${tries ? `?r=${tries}` : ""}`} alt="" draggable={false}
      style={{ visibility: shown ? "visible" : "hidden" }} onLoad={() => setShown(true)}
      onError={() => { setShown(false); if (tries < 40) setTimeout(() => setTries(t => t + 1), 1500); }} />}</span>
    <span className="tn">{n}{notes && <I n="msg" s />}{marked && <I n="redact" s />}</span>
  </button>;
}

/** The toolbar drops its button labels (icons with tooltips stay) only when they would not all fit,
 *  instead of at a fixed width: staff see up to eight buttons, outside readers two or three. */
function useFitBar() {
  const [el, setEl] = useState<HTMLDivElement | null>(null);
  useLayoutEffect(() => {
    if (!el) return;
    // first the secondary labels go (Marked to you, Compare, Reading, Edit, Redact), then the rest
    const over = () => el.scrollWidth > el.clientWidth + 1;
    const fit = () => { el.classList.remove("t1", "t2"); if (over()) { el.classList.add("t1"); if (over()) el.classList.add("t2"); } };
    fit();
    const ro = new ResizeObserver(fit); ro.observe(el);
    const mo = new MutationObserver(fit); mo.observe(el, { childList: true, subtree: true, characterData: true });
    return () => { ro.disconnect(); mo.disconnect(); };
  }, [el]);
  return setEl;
}

export function Viewer({ doc, me, active, epoch }: { doc: Doc; me: any; active: boolean; epoch: number; onClose: () => void }) {
  const staff = me.account.is_staff, act = useAct(), toast = useToast();
  const can = (p: string) => staff && may(me.account.perms, p);
  const saved = () => { try { return +(localStorage.getItem("vdr:pos:" + doc.id) || 1); } catch { return 1; } };
  const [visit, setVisit] = useState<any>(null);
  const [error, setError] = useState("");
  const [updated, setUpdated] = useState(false);
  const [opens, setOpens] = useState(0);                // bumped to open the newest version
  const [page, setPage] = useState(doc.page || saved());
  const [zoom, setZoomS] = useState<Zoom>(savedZoom);
  const setZoom = (z: Zoom) => { setZoomS(z); try { localStorage.setItem("vdr:zoom", String(z)); } catch { /* private window */ } };
  // a spreadsheet is shown as a sheet (SheetView); its pages are only used while redacting
  const [szoom, setSzoomS] = useState<SheetZoom>(savedSheetZoom), [sstep, setSstep] = useState(100), [tabName, setTabName] = useState({ name: "", count: 1 });
  const setSzoom = (z: SheetZoom) => { setSzoomS(z); try { localStorage.setItem("vdr:sheetzoom", String(z)); } catch { /* private window */ } };
  const fitBar = useFitBar();
  // The page pictures down the left: on by default on a computer (each person's choice is kept), off on a phone,
  // where they open full screen as a grid and close again on a pick (14 Nov, Ram).
  const phone = isPhone();
  const [rail, setRailOn] = useState(() => { if (phone) return false; try { return localStorage.getItem("vdr:rail") !== "0"; } catch { return true; } });
  const toggleRail = () => setRailOn(r => { if (!phone) try { localStorage.setItem("vdr:rail", r ? "0" : "1"); } catch { /* private window */ } return !r; });
  const [side, setSide] = useState<"comments" | "reading" | "redact" | null>(doc.tab === "comments" ? "comments" : doc.tab === "redact" && can("files.redact") ? "redact" : null);
  const [about, setAbout] = useState(false);
  const [boxW, setBoxW] = useState(0), [boxH, setBoxH] = useState(0);   // the reading column, 0 until it has been measured
  const [reading, setReading] = useState<any[] | null>(null), [times, setTimes] = useState(false);
  const [odirty, setOdirty] = useState(false), [osaving, setOsaving] = useState(false);
  const office = useRef<OfficeHandle | null>(null);
  const [boxes, setBoxes] = useState<RBox[]>([]), [find, setFind] = useState(""), [finding, setFinding] = useState(false);
  const [applying, setApplying] = useState(false);
  // A search that opened this document: its words are marked on every page where they appear as text.
  const [hits, setHits] = useState<{ q: string; pages: Record<string, number[][]>; total: number } | null>(null);
  // Phone: Search in document from the toolbar (fq), the bars hidden while reading (imm), the page pill, Details
  const [fq, setFq] = useState<string | null>(null), [psearch, setPsearch] = useState(false), [ftext, setFtext] = useState("");
  const [imm, setImm] = useState(false), [pill, setPill] = useState(false), [pdet, setPdet] = useState<false | "details" | "reading">(false), [pmore, setPmore] = useState(false);
  const scrollAcc = useRef({ last: 0, acc: 0 }), pillT = useRef(0);
  const box = useRef<HTMLDivElement>(null), els = useRef<Record<number, HTMLElement | null>>({}), loaded = useRef<Set<number>>(new Set()), jumped = useRef(false);
  const [rootEl, setRootEl] = useState<HTMLElement | null>(null), [railEl, setRailEl] = useState<HTMLElement | null>(null);
  const threads = useLoad<any[]>(() => api.get(`/rooms/${doc.roomId}/threads?file_id=${doc.id}`), [doc.id, epoch], `/rooms/${doc.roomId}/threads?file_id=${doc.id}`);
  const room = useLoad<any>(() => api.get(`/rooms/${doc.roomId}`), [doc.roomId, epoch, opens], `/rooms/${doc.roomId}`);
  const redacting = side === "redact" && can("files.redact");
  const asSheet = !!visit?.sheet && !redacting;

  // ---- branches: Package J's pieces mounted here (viewerslots.tsx), and where Redact saves to (B4, B5)
  const branchesOn = staff && !phone && may(me.account.perms, "branches.manage");
  const [saveTo, setSaveToS] = useState<SaveTo>({ kind: "main" });
  const [sharing, setSharing] = useState(false);       // Share sits on the file you are reading, as in Notion and Drive (13 Nov, Ram)
  const br = useBranchViewer({ doc, me, enabled: staff && !phone, redacting,
    onShare: () => setSharing(true), onNewBranch: from => { setSide("redact"); setSaveToS({ kind: "new", from }); } });
  const [bver, setBver] = useState(0), [bfile, setBfile] = useState<BFile | null>(null);
  useEffect(() => { const h = (e: Event) => { if ((e as CustomEvent).detail?.fileId === doc.id) setBver(v => v + 1); };
    window.addEventListener("vdr:branches", h); return () => window.removeEventListener("vdr:branches", h); }, [doc.id]);
  useEffect(() => { if (!redacting || !branchesOn) return; let live = true;
    branches.list(doc.id).then(d => { if (live) setBfile(d); }).catch(() => { if (live) setBfile(null); }); return () => { live = false; }; }, [redacting, branchesOn, doc.id, bver]);
  // Redact opens on the line on screen; picking a branch in Save to switches the viewer to View as it (B4)
  useEffect(() => { if (redacting) setSaveToS(s => s.kind === "new" ? s : br.current ? { kind: "branch", id: br.current } : { kind: "main" }); }, [redacting, br.current]);  // eslint-disable-line react-hooks/exhaustive-deps
  const pickSave = (t: SaveTo) => { setSaveToS(t); setCheck(null); if (t.kind === "branch") br.setCurrent(t.id); else if (t.kind === "main") br.setCurrent(null); };
  const lineOf = (id: LineId | undefined) => id ? bfile?.branches.find(b => b.id === id) || null : null;
  const tb = saveTo.kind === "branch" ? lineOf(saveTo.id) : null, fromB = saveTo.kind === "new" ? lineOf(saveTo.from) : null;
  const mainV: number | undefined = bfile?.main.version ?? room.data?.files?.find((f: any) => f.id === doc.id)?.version;
  // the version marks are drawn on: main's current one, or the base of the branch they go to (or start from)
  const markV = (saveTo.kind === "branch" ? tb?.base_version : saveTo.kind === "new" ? (fromB?.base_version ?? mainV) : mainV) ?? mainV;
  const oldBase = redacting && saveTo.kind !== "main" && !!markV && !!mainV && markV !== mainV;
  const asVersion = !br.openBody?.as_branch && br.openBody?.as_version ? br.openBody.as_version : null;
  const asBranch = br.openBody?.as_branch || (oldBase ? (saveTo.kind === "branch" ? saveTo.id : (saveTo as any).from) : null);
  const openKey = br.openKey + (oldBase ? `:base:${asBranch}` : "");
  const [preparing, setPreparing] = useState(false);

  const nextVisit = useRef<any>(null);                  // Apply redaction opens the new version in its own answer
  useEffect(() => { setVisit(null); setError(""); setUpdated(false); setDrawn(false); setRead(false); jumped.current = false; loaded.current = new Set(); sheetsLoaded.current = new Set();
    setPreparing(false);
    const pre = asBranch || asVersion ? null : nextVisit.current; nextVisit.current = null;
    let live = true, t = 0;
    // View as (BRANCH_API 3.12): the staff member's own visit of that line; 202 while its render is built, asked again
    const go = () => (asBranch ? branches.viewAs(doc.id, asBranch, br.openBody?.as_branch === asBranch ? br.openBody.as_state : null)
        : asVersion ? api.post(`/files/${doc.id}/open`, { version: asVersion })      // Main's Version history (package J)
        : pre ? Promise.resolve(pre) : api.post(`/files/${doc.id}/open`))
      .then(v => { if (!live) return; if (v?.session_id) { setPreparing(false); setVisit(v); } else { setPreparing(true); t = window.setTimeout(go, 1500); } })
      .catch(e => { if (live) setError(e.status === 403 || e.status === 404 ? "You no longer have access to this document." : e.message); });
    go();
    return () => { live = false; clearTimeout(t); }; }, [doc.id, epoch, opens, openKey]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (!box.current) return; setRootEl(box.current); const ro = new ResizeObserver(() => { if (box.current) { setBoxW(box.current.clientWidth); setBoxH(box.current.clientHeight); } }); ro.observe(box.current); return () => ro.disconnect(); }, [visit]);
  const n = visit?.pages || doc.pages || 0;
  // Fit width fills the reading column whatever the screen, Fit page shows the whole current page, and the percentages
  // are of a Letter page at its real size. The page takes a width from the ladder in device pixels and is laid out at
  // exactly that; only below the smallest size on the ladder is the picture shrunk to the size asked for.
  const dpr = useDpr(), fits = zoom === "fit" || zoom === "page";
  const wantFor = (bw: number) => { const avail = Math.max(160, bw - (phone ? 24 : 48));
    return zoom === "fit" ? avail : zoom === "page" ? Math.min(avail, Math.max(200, ((boxH || 800) - 24) / (ratios.get(`${visit?.session_id}:${page}`) || RATIO))) : PAGE_100 * zoom / 100; };
  const ladderW = (w: number) => Math.min(MAX_W, Math.max(MIN_W, fits ? Math.floor(w * dpr / STEP) * STEP : Math.round(w * dpr / STEP) * STEP));
  const want = wantFor(boxW || 900), W = ladderW(want);
  const width = W / dpr > want && (fits || want * dpr < MIN_W) ? want : W / dpr;
  // While a window is being dragged wider the picture on screen stretches; the sharp one is asked for when it settles.
  const [fetchW, setFetchW] = useState(0);
  useEffect(() => { if (!boxW) return; const t = setTimeout(() => setFetchW(W), fetchW ? 200 : 0); return () => clearTimeout(t); }, [W, boxW]);   // eslint-disable-line
  // Changing size keeps the same part of the same page in view.
  const anchor = useRef({ p: 1, f: 0 });
  useLayoutEffect(() => { const e = els.current[anchor.current.p]; if (e && box.current && jumped.current) box.current.scrollTop = e.offsetTop + anchor.current.f * e.offsetHeight; }, [width]);
  const goTo = useCallback((p: number, smooth = true) => { const e = els.current[p]; if (e && box.current) box.current.scrollTo({ top: e.offsetTop - 12, behavior: smooth ? "smooth" : "auto" }); }, []);
  // return to where you stopped, or to the page a comment pointed at
  useEffect(() => { if (visit && rootEl && !jumped.current) { jumped.current = true; setTimeout(() => goTo(Math.min(page, visit.pages || 1), false), 30); } }, [visit, rootEl, goTo, page]);
  useEffect(() => {
    const sid = visit?.session_id, q = (fq ?? doc.find)?.trim();
    if (!sid || !q) { setHits(null); return; }
    let live = true;
    api.get(`/sessions/${sid}/find?q=${encodeURIComponent(q)}`).then(r => { if (live) setHits({ q, pages: r.pages || {}, total: r.total || 0 }); }).catch(() => { if (live) setHits(null); });
    return () => { live = false; };
  }, [visit?.session_id, doc.find, doc.findAt, fq]);
  const hitPages = hits ? Object.keys(hits.pages).map(Number).sort((a, b) => a - b) : [];
  const nextHit = (dir: 1 | -1) => {
    if (!hitPages.length) return;
    const p = dir > 0 ? hitPages.find(x => x > page) ?? hitPages[0] : [...hitPages].reverse().find(x => x < page) ?? hitPages[hitPages.length - 1];
    setPage(p); goTo(p);
  };
  useEffect(() => { if (doc.page && visit) { goTo(doc.page); setPage(doc.page); } if (doc.tab === "comments") setSide("comments"); if (doc.tab === "redact" && can("files.redact")) setSide("redact"); }, [doc.page, doc.tab]);  // eslint-disable-line
  const onScroll = () => {
    if (!box.current) return;
    const mid = box.current.scrollTop + box.current.clientHeight * 0.4;
    let p = 1;
    for (let k = 1; k <= n; k++) if ((els.current[k]?.offsetTop ?? Infinity) <= mid) p = k;
    const pe = els.current[p]; if (pe) anchor.current = { p, f: (box.current.scrollTop - pe.offsetTop) / Math.max(1, pe.offsetHeight) };
    if (p !== page) { setPage(p); try { localStorage.setItem("vdr:pos:" + doc.id, String(p)); } catch { /* private window */ } }
  };
  // Phone: scrolling down hides the bars, back up shows them; a tap on the page toggles them; the pill shows the page while moving
  const phoneScroll = () => {
    onScroll();
    const y = box.current?.scrollTop || 0, s = scrollAcc.current, d = y - s.last;
    s.last = y;
    if (d && Math.sign(d) !== Math.sign(s.acc)) s.acc = 0;
    s.acc += d;
    if (s.acc > 30 && y > 60) setImm(true); else if (y < 10) setImm(false);      // down hides the bars; a tap or the top brings them back
    setPill(true); clearTimeout(pillT.current); pillT.current = window.setTimeout(() => setPill(false), 1000);
  };
  const phoneTap = (e: RMouseEvent) => {
    if (redacting || window.getSelection()?.toString()) return;
    if ((e.target as HTMLElement).closest("button, a, input, .vfind")) return;
    setImm(v => !v);
  };
  // reading time: recorded quietly, shown to staff only when they ask for it
  useEffect(() => {
    if (!visit || !active || updated) return;
    // a workbook shown as a sheet keeps its time per sheet (page is then the sheet number), a document per page
    const what = asSheet ? "sheets" : "pages";
    const t = setInterval(() => { if (!document.hidden && (asSheet ? sheetsLoaded : loaded).current.has(page)) api.post(`/sessions/${visit.session_id}/${what}/${page}/seen`, { seconds: 10 }).then(() => setRead(true)).catch(() => {}); }, 10000);
    return () => clearInterval(t);
  }, [visit, active, page, updated, asSheet]);
  const [drawn, setDrawn] = useState(false);          // a page of this visit is on screen: fetching ahead may start
  // Staff are alerted to a visit that fetched many pages but spent no time on any (access_flags, "Pages fetched
  // but not seen", 15 by default). Until this visit has its first ten seconds on a page recorded, only the next
  // three pages are fetched ahead, so someone glancing at a long document is not flagged; then the whole window.
  const [read, setRead] = useState(false);
  const onLoaded = useCallback((k: number) => { loaded.current.add(k); setDrawn(true); }, []);
  // Once the pages on screen are drawn, the rest of the document is fetched in the background, nearest
  // first and mostly ahead of the reading position, so pages are there when the person scrolls to them.
  // A window round the page being read, not the whole of a long document; the loader keeps it to half its memory.
  const sid = visit?.session_id as string | undefined;
  useEffect(() => {
    if (!sid || !active || asSheet || updated || !drawn || !fetchW || n < 2 || visit?.base) return;   // an earlier version: no fetching ahead
    const ahead: number[] = [], behind: number[] = [];
    for (let k = page + 1; k <= Math.min(n, page + 24); k++) ahead.push(k);
    for (let k = page - 1; k >= Math.max(1, page - 8); k--) behind.push(k);
    const pages = [page];
    while (ahead.length || behind.length) { pages.push(...ahead.splice(0, 3)); pages.push(...behind.splice(0, 1)); }
    setPrefetch({ sid, w: fetchW, pages: read ? pages : pages.slice(0, 4), rate: visit?.page_rate || 40 });
    return () => clearPrefetch(sid);
  }, [sid, active, asSheet, updated, drawn, read, fetchW, n, page]);   // eslint-disable-line react-hooks/exhaustive-deps
  const sheetsLoaded = useRef<Set<number>>(new Set());
  const onSheetLoaded = useCallback((k: number) => { sheetsLoaded.current.add(k); }, []);
  const onSheet = useCallback((no: number, name: string, count: number) => { setPage(no); setTabName({ name, count }); }, []);
  const onUpdated = useCallback(() => { setUpdated(true); window.dispatchEvent(new CustomEvent("vdr:changed", { detail: { roomId: doc.roomId, fileId: doc.id } })); }, [doc.roomId, doc.id]);
  const register = useCallback((k: number, e: HTMLElement | null) => { els.current[k] = e; }, []);
  const th = (threads.data || []).slice().sort((a, b) => (a.page_no || 0) - (b.page_no || 0));
  const withNotes = new Set(th.filter(t => !t.resolved_at).map(t => t.page_no));
  const openReading = () => { setSide(side === "reading" ? null : "reading"); if (reading === null) api.get(`/files/${doc.id}/reading`).then(setReading).catch(() => setReading([])); };
  // one row per person: the pages they had on screen, or for a workbook the sheets, each with its own time
  const byPerson = Object.values((reading || []).reduce((m: any, x: any) => {
    const p = m[x.email] || (m[x.email] = { ...x, pages: [], sheets: [], seconds: 0 });
    if (x.sheet_no) p.sheets.push({ no: x.sheet_no, name: x.sheet, seconds: x.seconds }); else p.pages.push(x.page_no);
    p.seconds += x.seconds; return m; }, {})) as any[];
  const file = room.data?.files?.find((f: any) => f.id === doc.id);
  // downloads: staff get the original; outside people a PDF of their own marked copy, where the folder allows it
  const canDl = staff || !!file?.can_download;
  const [dling, setDling] = useState(false), dl = useDownload();
  const download = async () => { setDling(true); await dl(doc.id, staff, visit?.session_id); setDling(false); };
  const dlBtn = canDl && <button className="btn sm dlb" aria-label={dling ? "Preparing PDF" : "Download"} disabled={dling} onClick={download} title={staff ? "Download the original" : "Download a PDF marked to you"}>
    {dling ? <><span className="spin" /><span className="lb">Preparing PDF</span></> : <><I n="download" /><span className="lb lbf">Download</span></>}</button>;

  // ---- redaction (staff)
  // Undo: every change to the marked boxes or to what was rejected is one step, until Apply. The rejections the
  // server keeps for this file are brought in line with the step undone.
  const boxesRef = useRef<RBox[]>([]); boxesRef.current = boxes;
  const [rejected, setRejected] = useState<Set<string>>(new Set());
  const rejectedRef = useRef(rejected); rejectedRef.current = rejected;
  const [history, setHistory] = useState<{ boxes: RBox[]; rejected: Set<string> }[]>([]);
  const remember = useCallback(() => setHistory(h => [...h.slice(-199), { boxes: boxesRef.current, rejected: new Set(rejectedRef.current) }]), []);
  /** Add boxes; each call is one group unless `each` is set (find results are listed one by one). */
  const lastGroup = useRef(0);
  const addAreas = useCallback((bs: Area[], each = false, replaceLast = false) => {
    if (!replaceLast) remember();
    setBoxes(prev => {
      const cur = replaceLast ? prev.filter(b => b.g !== lastGroup.current) : prev;
      const fresh = bs.filter(b => !cur.some(c => c.page === b.page && Math.abs(c.x - b.x) < 1e-4 && Math.abs(c.y - b.y) < 1e-4 && Math.abs(c.w - b.w) < 1e-4));
      const g = lastGroup.current = nextGroup++;
      return [...cur, ...fresh.map(b => ({ ...b, id: nextBox++, g: each ? nextGroup++ : g }))];
    });
  }, [remember]);
  const onMark = useCallback((bs: Area[], replaceLast?: boolean) => addAreas(bs, false, replaceLast), [addAreas]);
  const onRemove = useCallback((g: number) => { remember(); setBoxes(bs => bs.filter(b => b.g !== g)); }, [remember]);
  const runFind = async () => {
    const t = find.trim();
    if (t.length < 2) return;
    setFinding(true);
    const r = await act(() => markV && mainV && markV !== mainV ? redactApi.find(doc.id, markV, t) : api.post(`/files/${doc.id}/redact/find`, { text: t }));
    setFinding(false);
    if (!r) return;
    const reading = r.text?.waiting || r.text?.status === "queued" || r.text?.status === "reading";
    const unread = r.text?.status === "partial" || r.text?.status === "failed";
    if (!r.boxes.length) {
      toast(reading ? `“${t}” was not found. Scanned pages in this document are still being read, so try again in a few minutes.`
        : unread ? `“${t}” was not found. Some scanned pages could not be read: draw boxes on them instead.`
        : `“${t}” does not appear in this document.`);
      return;
    }
    addAreas(r.boxes.map((b: any) => ({ ...b, found: t, kind: "find" })), true);
    toast(`Found ${r.boxes.length} ${r.boxes.length === 1 ? "place" : "places"} on ${r.pages.length === 1 ? "page" : "pages"} ${r.pages.join(", ")}. Check each one before applying.`
      + (reading ? " Scanned pages are still being read and may have more." : ""));
    goTo(r.pages[0]);
  };

  // ---- suggestions: dashed outlines until accepted; an accepted one is an ordinary box with its category
  const [sres, setSres] = useState<SResult | null>(null), [srun, setSrun] = useState(false), [sel, setSel] = useState<string | null>(null);
  const [terms, setTerms] = useState<{ id: string; term: string }[]>([]);
  const reviewKey = "vdr:redact:review:" + me.account.id, keysTip = "vdr:tip:suggest:" + me.account.id;
  const [review, setReviewS] = useState(() => { try { return localStorage.getItem(reviewKey) === "1"; } catch { return false; } });
  const setReview = (on: boolean) => { setReviewS(on); try { localStorage.setItem(reviewKey, on ? "1" : "0"); } catch { /* private window */ } };
  const [showRejected, setShowRejected] = useState(false);
  const [keysSeen, setKeysSeen] = useState(() => { try { return localStorage.getItem(keysTip) === "1"; } catch { return false; } });
  const seeKeys = () => { setKeysSeen(true); try { localStorage.setItem(keysTip, "1"); } catch { /* private window */ } };
  useEffect(() => { if (redacting) api.get(`/rooms/${doc.roomId}/redact/terms`).then(setTerms).catch(() => {}); }, [redacting, doc.roomId]);
  // While Redact is open the server keeps this version ready for Find, selecting text and Apply (warm.py);
  // its entries last five minutes after their last use, so they are asked for again every two.
  useEffect(() => { if (!redacting) return; warmRedact(doc.id, true); const t = setInterval(() => warmRedact(doc.id, true), 120000); return () => clearInterval(t); }, [redacting, doc.id, opens]);
  // Each person's switch (Settings > Your account, on by default): when on, opening Redact runs Suggest at once.
  const sugOn = (me.account as any).suggest_redactions !== false;
  useEffect(() => { if (redacting && sugOn && !sres && !srun) runSuggest(); }, [redacting, sugOn]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { setSres(null); setSel(null); setRejected(new Set()); setHistory([]); }, [doc.id, opens]);
  const runSuggest = async () => {
    setSrun(true);
    const r: SResult | null = await act(() => api.post(`/files/${doc.id}/redact/suggest`));
    setSrun(false);
    if (!r) return;
    setSres(r);
    setRejected(prev => { const n = new Set([...prev].filter(id => r.items.some(i => i.id === id))); r.items.forEach(i => { if (i.rejected) n.add(i.id); }); return n; });
  };
  const label = (k: string) => sres?.kinds.find(x => x.kind === k)?.label || REASON_LABEL[k] || k;
  const accepted = new Set(boxes.filter(b => b.sid).map(b => b.sid!));
  const reviewKinds = new Set((sres?.kinds || []).filter(k => k.group === "review").map(k => k.kind));
  const pending = (sres?.items || []).filter(i => !accepted.has(i.id) && !rejected.has(i.id) && (review || !reviewKinds.has(i.kind))).sort(order);
  const byPage: Record<number, SItem[]> = {};
  pending.forEach(i => { (byPage[i.page] ||= []).push(i); });
  const syncRejections = (body: { reject?: SItem[]; restore?: SItem[] }) =>
    api.post(`/files/${doc.id}/redact/rejections`, { reject: (body.reject || []).map(i => ({ key: i.key, kind: i.kind, page: i.page })), restore: (body.restore || []).map(i => i.key) })
      .catch(() => toast("Could not save that rejection. It will show again next time."));
  const acceptItems = (its: SItem[]) => {
    const fresh = its.filter(i => !accepted.has(i.id));
    if (!fresh.length) return;
    remember();
    setBoxes(prev => [...prev, ...fresh.flatMap(it => { const g = nextGroup++; return it.boxes.map(b => ({ ...b, page: it.page, id: nextBox++, g, kind: "suggest" as const,
      found: `${label(it.kind)}: ${mask(it.text)}`, reason: it.kind, th: it.th, sid: it.id })); })]);
    const back = fresh.filter(i => rejectedRef.current.has(i.id));
    if (back.length) { setRejected(r => { const n = new Set(r); back.forEach(i => n.delete(i.id)); return n; }); syncRejections({ restore: back }); }
  };
  const rejectItems = (its: SItem[]) => {
    const fresh = its.filter(i => !rejected.has(i.id));
    if (!fresh.length) return;
    remember();
    setRejected(r => { const n = new Set(r); fresh.forEach(i => n.add(i.id)); return n; });
    syncRejections({ reject: fresh });
  };
  const restoreItems = (its: SItem[]) => {
    remember();
    setRejected(r => { const n = new Set(r); its.forEach(i => n.delete(i.id)); return n; });
    syncRejections({ restore: its });
  };
  const undo = () => {
    const last = history[history.length - 1];
    if (!last) return;
    setHistory(h => h.slice(0, -1));
    const items = sres?.items || [];
    const reject = items.filter(i => last.rejected.has(i.id) && !rejected.has(i.id)), restore = items.filter(i => !last.rejected.has(i.id) && rejected.has(i.id));
    if (reject.length || restore.length) syncRejections({ reject, restore });
    setBoxes(last.boxes); setRejected(last.rejected);
  };
  /** Show one suggestion: scroll its page so the box sits a third of the way down, and select it. */
  const pick = (it: SItem) => {
    setSel(it.id); setPage(it.page);
    const e = els.current[it.page];
    if (e && box.current) box.current.scrollTo({ top: e.offsetTop + it.boxes[0].y * e.offsetHeight - box.current.clientHeight / 3, behavior: "smooth" });
  };
  const step = (dir: 1 | -1, from?: SItem) => {
    if (!pending.length) { setSel(null); return; }
    const cur = from || sres?.items.find(i => i.id === sel);
    const list = pending.filter(i => i.id !== cur?.id);
    if (!list.length) { setSel(null); return; }
    const after = cur ? list.filter(i => dir > 0 ? order(i, cur) > 0 : order(i, cur) < 0) : list;
    pick(dir > 0 ? (after[0] || list[0]) : (after[after.length - 1] || list[list.length - 1]));
  };
  const onSug = (it: SItem, what: "pick" | "accept" | "reject") => {
    if (what === "pick") { setSel(it.id); return; }
    if (what === "accept") acceptItems([it]); else rejectItems([it]);
    step(1, it);
  };
  const keys = useRef<(e: KeyboardEvent) => void>(() => {});
  keys.current = (e: KeyboardEvent) => {
    const t = e.target as HTMLElement;
    if (!redacting || !active || t.closest("input, textarea, select, [contenteditable=true], .modal")) return;
    if ((e.metaKey || e.ctrlKey) && !e.shiftKey && e.key.toLowerCase() === "z") { if (history.length) { e.preventDefault(); undo(); } return; }
    if (e.metaKey || e.ctrlKey || e.altKey || e.shiftKey || !sres) return;     // Shift with a letter is a Tools shortcut
    const it = sres.items.find(i => i.id === sel);
    const k = e.key.toLowerCase();
    if (k === "j" || (k === "arrowdown" && it)) { e.preventDefault(); step(1); }
    else if (k === "k" || (k === "arrowup" && it)) { e.preventDefault(); step(-1); }
    else if (k === "a" && it && pending.includes(it)) { e.preventDefault(); onSug(it, "accept"); }
    else if (k === "r" && it && pending.includes(it)) { e.preventDefault(); onSug(it, "reject"); }
    else if (k === "escape" && it) setSel(null);
  };
  useEffect(() => { const h = (e: KeyboardEvent) => keys.current(e); window.addEventListener("keydown", h); return () => window.removeEventListener("keydown", h); }, []);
  const addTerm = async (t: string) => {
    const r = await act(() => api.post(`/rooms/${doc.roomId}/redact/terms`, { term: t }));
    if (!r) return false;
    setTerms(ts => ts.some(x => x.id === r.id) ? ts : [...ts, r]);
    if (sres) runSuggest();
    return true;
  };
  const removeTerm = async (id: string) => {
    if (await act(() => api.del(`/rooms/${doc.roomId}/redact/terms/${id}`)) === null) return;
    setTerms(ts => ts.filter(x => x.id !== id));
    if (sres) runSuggest();
  };
  // what Apply will record: one count per category (an accepted suggestion, a hand-drawn mark or a Find result counts once)
  const reasons: Record<string, number> = {};
  new Map(boxes.map(b => [b.g, b.reason || (b.kind === "find" ? "find" : "manual")])).forEach(r => { reasons[r] = (reasons[r] || 0) + 1; });
  // ---- saving (B4, B5): Main makes a new version as before; a branch gets one layer of anchored marks (BRANCH_API 3.5);
  // a new branch is made for the chosen people with that layer (3.1). Each is then checked (plan 5.4) and shown here.
  const reasonOf = (b: RBox) => b.reason || (b.kind === "find" ? "find" : "manual");
  const groups = [...new Map(boxes.map(b => [b.g, boxes.filter(x => x.g === b.g)])).values()];
  const [check, setCheck] = useState<Check | null>(null);
  const [who, setWho] = useState<{ q: string; open: boolean }>({ q: "", open: false });
  const [saveMenu, setSaveMenu] = useState(false);
  const [audience, setAudience] = useState<{ key: string; name: string; sub: string; body: any }[]>([]);
  const [newName, setNewName] = useState("");
  const [people, setPeople] = useState<{ key: string; name: string; sub: string; body: any; firm: boolean }[] | null>(null);
  useEffect(() => { if (saveTo.kind !== "new" || people) return;
    branches.lines(doc.id).then(l => setPeople([
      ...l.firms.map(f => ({ key: "F:" + f.org_id, name: f.name, sub: `Firm · ${f.people} ${f.people === 1 ? "person" : "people"}`, body: { org_id: f.org_id }, firm: true })),
      ...l.people.map(x => ({ key: x.account_id, name: x.name, sub: `${x.org_name || ""}${x.org_name ? " · " : ""}on ${x.line?.name || "Main"}`, body: { account_id: x.account_id }, firm: false }))]))
      .catch(() => setPeople([])); }, [saveTo.kind, people, doc.id]);
  useEffect(() => { setPeople(null); setAudience([]); setNewName(""); }, [doc.id]);
  const [tdetail, setTdetail] = useState<any>(null);       // the branch saved to: its layers and rules, for the list (B4)
  useEffect(() => { setTdetail(null); if (!redacting || saveTo.kind !== "branch") return; let live = true;
    branches.get(saveTo.id).then(d => { if (live) setTdetail(d); }).catch(() => {}); return () => { live = false; }; }, [redacting, saveTo, bver]);  // eslint-disable-line react-hooks/exhaustive-deps

  const applyMain = async () => {
    const r = await act(() => api.post(`/files/${doc.id}/redact`, {
      boxes: boxes.map(({ page, x, y, w, h, reason, th, kind }) => ({ page, x, y, w, h, reason: reason || (kind === "find" ? "find" : "manual"), ...(th ? { th } : {}) })),
      version: sres?.version ?? file?.version, open: true, widths: [fetchW || W] }));
    if (!r) return;
    if (r.visit) nextVisit.current = r.visit;            // the new version, already opened: no second round trip
    toast(`Saved to Main as version ${r.version}. ${r.redacted_pages.length === 1 ? "Page" : "Pages"} ${r.redacted_pages.join(", ")} redacted.`);
    setBoxes([]); setHistory([]); setOpens(o => o + 1);
    setCheck({ kind: "main", version: r.version, report: null });
    window.dispatchEvent(new CustomEvent("vdr:changed", { detail: { roomId: doc.roomId, fileId: doc.id } }));
  };
  const audName = (ps: { name: string }[]) => ps.length === 1 ? ps[0].name : ps.length === 2 ? `${ps[0].name} and ${ps[1].name}` : `${ps[0].name} and ${ps.length - 1} more`;
  const saveBranch = async () => {
    if (!markV) return;
    const made = await act(() => redactApi.marks(doc.id, markV, groups.map(bs => ({ boxes: bs.map(({ page, x, y, w, h }) => ({ page, x, y, w, h })),
      reason: reasonOf(bs[0]), kind: (bs[0].kind || "area") as any }))));
    if (!made) return;
    const marks = made.marks.map((m: AnchoredMark) => ({ anchor: m.anchor, boxes: m.boxes, reason: label(m.reason) }));
    const counts = new Map<string, number>(); marks.forEach(m => counts.set(m.reason, (counts.get(m.reason) || 0) + 1));
    const reason = [...counts].sort((a, b) => b[1] - a[1])[0]?.[0] || null;
    const n = new Set(boxes.map(b => b.g)).size;
    let id: string, name: string, draft: any, who: string;
    if (saveTo.kind === "branch") {
      const r = await act(() => branches.addLayer(saveTo.id, { name: layerName(), reason, marks }));
      if (!r) return;
      id = saveTo.id; name = tb?.name || "the branch"; draft = r.draft; who = tb?.people.length ? audName(tb.people) : name;
      toast(`Saved ${n} ${n === 1 ? "mark" : "marks"} to ${name}. ${who} ${tb && tb.people.length > 1 ? "see" : "sees"} them after the check.`);
    } else {
      const from = saveTo.kind === "new" ? saveTo.from : null;
      const r = await act(() => branches.create(doc.id, { name: newName.trim() || audName(audience), starts_from: from, reason,
        audience: audience.map(a => a.body), layer: { name: layerName(), reason, marks } }));
      if (!r) return;
      id = r.branch.id; name = r.branch.name; draft = r.draft; who = audName(audience);
      toast(`Made “${name}”. ${who} ${audience.length > 1 ? "see" : "sees"} it once its render is ready.`);
      setAudience([]); setNewName(""); setSaveToS({ kind: "branch", id }); br.setCurrent(id);
    }
    setBoxes([]); setHistory([]);
    window.dispatchEvent(new CustomEvent("vdr:branches", { detail: { fileId: doc.id } }));
    setCheck(draft ? { kind: "branch", branch: id, name, state: draft.id, phase: "building", report: null } : null);
  };
  const apply = async () => {
    setApplying(true);
    try { await (saveTo.kind === "main" ? applyMain() : saveBranch()); } finally { setApplying(false); }
  };
  // the check: main's version is verified on the server once asked (a few hundred ms); a branch's draft is built by the
  // renditions worker, which stores it only when it passes, then it is published so its audience sees it (prototype B4)
  const checkKey = check ? (check.kind === "main" ? `m${check.version}` : `b${check.state}`) : "";
  useEffect(() => {
    if (!check) return;
    let live = true, t = 0;
    const again = (f: () => void) => { t = window.setTimeout(f, 1000); };
    const step = async () => {
      if (!live) return;
      try {
        if (check.kind === "main") {
          const r = await redactApi.verifyMain(doc.id, check.version);
          if (!live) return;
          if (r.status === "checking") return again(step);
          setCheck(c => c && c.kind === "main" ? { ...c, report: r } : c);
          return;
        }
        const st = await branches.state(check.state);
        if (!live) return;
        if (st.build === "queued" || st.build === "building" || st.build === "none") return again(step);
        if (st.build === "held") { setCheck(c => c && c.kind === "branch" ? { ...c, phase: "held", note: `${(st.carry?.lost || 0) + (st.carry?.ambiguous || 0)} marks to place again` } : c); return; }
        const rep = st.rendition_id ? await redactApi.verifyRendition(doc.id, st.rendition_id).catch(() => null) : null;
        if (!live) return;
        if (st.build === "failed") { setCheck(c => c && c.kind === "branch" ? { ...c, phase: "failed", report: rep, note: st.build_reason || undefined } : c); return; }
        if (st.status === "live") { setCheck(c => c && c.kind === "branch" ? { ...c, phase: "live", report: rep } : c); return; }
        if (!st.publishable) { setCheck(c => c && c.kind === "branch" ? { ...c, phase: "waiting", report: rep, note: st.blockers.join(", ") } : c); return; }
        await branches.publish(st.id);
        if (!live) return;
        setCheck(c => c && c.kind === "branch" ? { ...c, phase: "live", report: rep } : c);
        window.dispatchEvent(new CustomEvent("vdr:branches", { detail: { fileId: doc.id } }));
      } catch (e: any) {
        if (live) setCheck(c => c && c.kind === "branch" ? { ...c, phase: "failed", note: e?.message } : c && c.kind === "main" ? { ...c, report: { status: "error", error: e?.message } } : c);
      }
    };
    step();
    return () => { live = false; clearTimeout(t); };
  }, [checkKey]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { setCheck(null); }, [doc.id]);
  const boxPages = [...new Set(boxes.map(b => b.page))].sort((a, b) => a - b);
  // ---- the Tools menu (Ram, 16 Nov): Redact, Compare and Reading, each with a shortcut that works with the menu closed
  const canCompare = file?.version > 1 && !visit?.sheet && (staff || room.data?.room?.outside_compare);
  const openCompare = () => window.dispatchEvent(new CustomEvent("vdr:compare", { detail: { id: doc.id, name: doc.name, roomId: doc.roomId } }));
  const tools = phone || !visit || visit.office ? [] : [
    can("files.redact") && { key: "redact", label: "Redact", icon: "redact", shortcut: "⇧R", on: redacting, count: boxes.length,
      onSelect: () => setSide(redacting ? null : "redact"), onWarm: () => warmRedact(doc.id) },
    canCompare && { key: "compare", label: "Compare versions", icon: "compare", shortcut: "⇧C", onSelect: openCompare },
    can("oversight.activity") && { key: "reading", label: "Who has read it", icon: "activity", shortcut: "⇧A", on: side === "reading", onSelect: openReading },
    staff && { key: "marks", label: "Marked to you", icon: "lock", shortcut: "", onSelect: () => setAbout(true) },
  ].filter(Boolean) as { key: string; label: string; icon: string; shortcut: string; on?: boolean; count?: number; onSelect: () => void; onWarm?: () => void }[];
  const toolsRef = useRef(tools); toolsRef.current = tools;
  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      if (!active || !e.shiftKey || e.metaKey || e.ctrlKey || e.altKey) return;
      if ((e.target as HTMLElement).closest?.("input, textarea, select, [contenteditable=true], .modal")) return;
      const key = ({ KeyR: "redact", KeyC: "compare", KeyA: "reading" } as Record<string, string>)[e.code];
      const it = key && toolsRef.current.find(t => t.key === key);
      if (it) { e.preventDefault(); it.onWarm?.(); it.onSelect(); }
    };
    window.addEventListener("keydown", h); return () => window.removeEventListener("keydown", h);
  }, [active]);
  // the how-to is shown once per person, then never again
  const tipKey = "vdr:tip:redact:" + me.account.id;
  const [tipSeen, setTipSeen] = useState(() => { try { return localStorage.getItem(tipKey) === "1"; } catch { return false; } });
  const seeTip = () => { setTipSeen(true); try { localStorage.setItem(tipKey, "1"); } catch { /* private window */ } };
  const mac = /Mac|iPhone|iPad/.test(navigator.platform);

  if (error) return <div className="pagew"><Empty title="This document cannot be opened">{error}</Empty></div>;
  if (!visit) return <div className="pagew"><span className="spin" /> {preparing ? `${doc.name}: Being prepared` : `Opening ${doc.name}`}</div>;
  const code = `${visit.code.slice(0, 4)}-${visit.code.slice(4)}`;
  const commentsInner = <>
    {staff && !can("questions.answer") || !staff && room.data?.can_ask === false ? null : staff || file?.questions !== false
      ? <Composer roomId={doc.roomId} staff={staff} fileId={doc.id} page={visit.office || visit.sheet ? undefined : page} orgs={room.data?.orgs} groups={room.data?.groups} myOrg={me.account.org} onPosted={threads.reload} />
      : <div className="mute" style={{ marginBottom: 12 }}>Surge has closed questions on this document. Answers already given stay here.</div>}
    {th.map(t => <ThreadCard key={t.id} t={t} staff={staff} answer={staff ? can("questions.answer") : room.data?.can_ask !== false} fileName="" onChange={threads.reload} onOpen={t.page_no && !visit.office && !asSheet ? () => goTo(t.page_no) : undefined} />)}
    {!th.length && <div className="mute">{staff ? `No comments on this document yet. Notes you write here are tied to ${asSheet ? "the workbook" : "the page you are on"}.` : visit.office || asSheet ? "No questions on this document yet." : "No questions on this document yet. Ask about the page you are on."}</div>}
  </>;
  const comments = side === "comments" && !phone && <div className="vside">{commentsInner}</div>;
  // ---- the Redact panel (Figma B4, B5; prototype design/prototypes/branches.html screens 3 and 4)
  const firmsLine = (fs: { name: string }[]) => fs.map(f => f.name).join(", ");
  const saveName = saveTo.kind === "main" ? "Main" : saveTo.kind === "new" ? "New branch" : tb?.name || "Branch";
  const saveSub = saveTo.kind === "main" ? (bfile?.main.firms.length ? `Everyone on Main: ${firmsLine(bfile.main.firms)}` : `Everyone on Main · v${mainV ?? ""}`)
    : saveTo.kind === "new" ? (audience.length ? `For ${audience.map(a => a.name).join(", ")}` : "Choose people")
    : tb ? `On v${tb.base_version ?? ""}${tb.people.length ? " · " + tb.people.map(p => p.name).join(", ") : ""}` : "";
  const saveSubFor = (_: null) => bfile?.main.firms.length ? `Everyone on Main: ${firmsLine(bfile.main.firms)}` : "Everyone on Main";
  const saveOpts = bfile ? bfile.branches.filter(b => b.state !== "removed" && b.state !== "ended") : [];
  const nGroups = new Set(boxes.map(b => b.g)).size;
  const saveLabel = saveTo.kind === "new" ? "Make branch and save" : `Save to ${saveName}`;
  const canSave = !!boxes.length && !applying && (saveTo.kind !== "new" || audience.length > 0) && (saveTo.kind === "main" || !!markV);
  const reasonCodes = ["manual", "find", ...(sres?.kinds || []).map(k => k.kind)].filter((k, i, a) => a.indexOf(k) === i);
  const setReason = (g: number, r: string) => { remember(); setBoxes(bs => bs.map(b => b.g === g ? { ...b, reason: r } : b)); };
  const matches = (people || []).filter(x => !audience.some(a => a.key === x.key) && (!who.q || x.name.toLowerCase().split(" ").some(w => w.startsWith(who.q.toLowerCase())))).slice(0, 6);
  const addWho = (x: { key: string; name: string; sub: string; body: any }) => { setAudience(a => [...a, x]); setWho({ q: "", open: false }); };
  const modeText = (m: string | null) => m === "picture" ? "redrawn as a picture" : m === "fallback" ? "drawn as a picture, text kept searchable" : "words removed, the rest kept as text";
  const report = check?.report;
  const checkSec = check && <div className="sec rcheck" aria-live="polite">
    <div className="lgh"><b>Check</b><span className="grow" /><span className="meta">{check.kind === "main" ? `Version ${check.version}` : check.name}</span></div>
    {(check.kind === "main" ? !report : check.phase === "building")
      ? <div className="mrow"><span className="spin" /><span className="w">{check.kind === "main" ? "Checking the new version" : "Building and checking the render"}</span></div>
      : check.kind === "branch" && check.phase === "held" ? <div className="mrow"><I n="alert" s /><span className="w">{check.note}. Nothing changed for the audience.</span></div>
      : report?.status === "error" ? <div className="mrow"><I n="alert" s /><span className="w">The check could not run: {report.error}</span></div>
      : <>
        {report && <div className="mrow"><I n={report.status === "ok" ? "check" : "alert"} s /><span className="w">{report.status === "ok" ? "Every check passed" : "The check found a problem"}</span></div>}
        {check.kind === "branch" && <div className="mrow"><span className="sw" /><span className="w">{check.phase === "live" ? "Live for its audience now" : check.phase === "waiting" ? `Not shown to the audience yet${check.note ? ` (${check.note})` : ""}` : `Not shown to the audience${check.note ? `: ${check.note}` : ""}`}</span></div>}
        {report?.checks?.filter(c => !c.ok).map(c => <div key={c.key} className="mrow"><I n="alert" s /><span className="w">{c.label}: failed</span></div>)}
        {report?.pages?.map(pg => <div key={pg.page} className="mrow"><I n={pg.ok ? "check" : "alert"} s /><span className="w">Page {pg.page}: {modeText(pg.mode)}</span></div>)}
        {report?.failures?.slice(0, 4).map((f, k) => <div key={k} className="mrow"><span className="w meta">{f}</span></div>)}
        {!!report?.elsewhere?.length && <>
          <div className="lab" style={{ margin: "8px 0 2px" }}>Still visible elsewhere</div>
          {report.elsewhere.slice(0, 8).map((e, k) => <div key={k} className="mrow"><I n="eye" s /><span className="w">“{e.words}”</span><span className="meta">{e.count} more {e.count === 1 ? "time" : "times"}</span></div>)}</>}
      </>}
  </div>;
  const redactPanel = <div className="vside rside rpanel">
    <div className="rhead"><span className="h2">Redact</span><span className="grow" /><button className="btn sm" onClick={() => setSide(null)}>Done</button></div>
    <div className="rscroll">
      {!tipSeen && <div className="tip"><span className="grow">Drag across text to mark it, or across empty space for an area. Double click marks a word. Marks are dashed until you save them.</span>
        <button className="btn sm ic ghost" onClick={seeTip} aria-label="Dismiss"><I n="x" s /></button></div>}
      {branchesOn && <>
        <div className="lab" style={{ marginBottom: 4 }}>Save to</div>
        <div className="savewrap">
          <button className={"savefld" + (saveMenu ? " open" : "")} aria-haspopup="menu" aria-expanded={saveMenu} onClick={() => setSaveMenu(o => !o)}>
            <I n={saveTo.kind === "main" ? "pages" : saveTo.kind === "new" ? "plus" : "share"} /><span className="t"><span className="ell">{saveName}</span><small className="ell">{saveSub}</small></span><I n="down" s /></button>
          {saveMenu && <><div className="rscrim" onClick={() => setSaveMenu(false)} />
            <div className="menu rsave" role="menu" onKeyDown={e => { if (e.key === "Escape") { e.stopPropagation(); setSaveMenu(false); } }}>
            <div className="rmh">Save to</div>
            <button role="menuitemradio" aria-checked={saveTo.kind === "main"} className={"mi" + (saveTo.kind === "main" ? " cur" : "")} onClick={() => { setSaveMenu(false); pickSave({ kind: "main" }); }}>
              <I n="pages" /><span className="mt"><span>Main</span><small className="ell">{saveSubFor(null)}</small></span>{saveTo.kind === "main" && <I n="check" />}</button>
            {saveOpts.length > 0 && <hr />}
            {saveOpts.map(b => { const cur = saveTo.kind === "branch" && saveTo.id === b.id; const par = b.parent_id ? lineOf(b.parent_id) : null;
              return <button key={b.id} role="menuitemradio" aria-checked={cur} className={"mi" + (cur ? " cur" : "")} onClick={() => { setSaveMenu(false); pickSave({ kind: "branch", id: b.id }); }}
                style={{ paddingLeft: 10 + Math.min(3, Math.max(0, (b.depth || 1) - 1)) * 16 }}>
                <I n="share" /><span className="mt"><span>{b.name}</span><small className="ell">{[b.people.map(p => p.name).join(", ") || "No one yet", par && `inside ${par.name}`].filter(Boolean).join(" · ")}</small></span>{cur && <I n="check" />}</button>; })}
            <hr />
            <button className="mi" onClick={() => { setSaveMenu(false); pickSave({ kind: "new", from: br.current }); }}>
              <I n="plus" /><span className="mt"><span>New branch for…</span><small>Choose people, then mark</small></span></button>
          </div></>}
        </div>
        {saveTo.kind === "new" && <div className="picker">
          <div className="pfld">
            {audience.map(a => <span key={a.key} className="chip"><span className="ell">{a.name}</span><button onClick={() => setAudience(x => x.filter(y => y.key !== a.key))} aria-label={`Remove ${a.name}`}><I n="x" s /></button></span>)}
            <input autoFocus placeholder={audience.length ? "Add more" : "Add people or a firm"} value={who.q} aria-label="Add people or a firm"
              onChange={e => setWho({ q: e.target.value, open: true })} onFocus={() => setWho(x => ({ ...x, open: true }))}
              onKeyDown={e => { if (e.key === "Enter" && matches[0]) { e.preventDefault(); addWho(matches[0]); } if (e.key === "Escape") setWho(x => ({ ...x, open: false })); if (e.key === "Backspace" && !who.q && audience.length) setAudience(a => a.slice(0, -1)); }} />
            {who.open && <div className="menu rpeople" role="listbox">{people === null ? <div className="rmh"><span className="spin" /></div> : matches.length ? matches.map((x, k) =>
              <button key={x.key} role="option" aria-selected={k === 0} className={"mi" + (k === 0 ? " kb" : "")} onMouseDown={e => e.preventDefault()} onClick={() => addWho(x)}>
                <I n={x.firm ? "building" : "user"} /><span className="mt"><span>{x.name}</span><small className="ell">{x.sub}</small></span></button>)
              : <div className="rmh">No one by that name in this room</div>}</div>}
          </div>
          <label className="fld0"><span className="lab">Name</span><input className="inp" value={newName} placeholder={audience.length ? audName(audience) : "Named after the audience"} onChange={e => setNewName(e.target.value)} /></label>
          <div role="radiogroup" aria-label="Starts from"><div className="lab" style={{ marginBottom: 2 }}>Starts from</div>
            {br.current && lineOf(br.current) && <button role="radio" aria-checked={saveTo.from === br.current} className={"opt" + (saveTo.from === br.current ? " on" : "")} onClick={() => setSaveToS({ kind: "new", from: br.current })}>
              <span className="rd" /><span className="t"><span>{lineOf(br.current)!.name}</span><small>Keeps its marks, stays on v{lineOf(br.current)!.base_version}</small></span></button>}
            <button role="radio" aria-checked={!saveTo.from} className={"opt" + (!saveTo.from ? " on" : "")} onClick={() => setSaveToS({ kind: "new", from: null })}>
              <span className="rd" /><span className="t"><span>Main v{mainV}</span><small>No marks yet</small></span></button>
          </div>
        </div>}
      </>}
      <form className="rfind" onSubmit={e => { e.preventDefault(); runFind(); }}>
        <input className="inp" placeholder="Find words to mark" value={find} onChange={e => setFind(e.target.value)} />
        <button className="btn" disabled={finding || find.trim().length < 2}>{finding ? <span className="spin" /> : "Find all"}</button></form>
      {oldBase && <div className="meta" style={{ margin: "8px 0 0" }}>Marking on v{markV}, the version this branch is built on. Suggestions are for Main v{mainV} and are left out.</div>}
      {sugOn && sres && !keysSeen && !oldBase && <div className="tip" style={{ marginTop: 12 }}><span className="grow">J and K move between suggestions. A accepts, R rejects, {mac ? "⌘Z" : "Ctrl+Z"} undoes.</span>
        <button className="btn sm ic ghost" onClick={seeKeys} aria-label="Dismiss"><I n="x" s /></button></div>}
      {sugOn && !oldBase && <div style={{ marginTop: 14 }}><SuggestSection res={sres} running={srun} run={runSuggest} accepted={accepted} rejected={rejected} sel={sel} review={review} setReview={setReview}
        showRejected={showRejected} setShowRejected={setShowRejected} onPick={pick} onAccept={acceptItems} onReject={rejectItems} onRestore={restoreItems}
        terms={terms} addTerm={addTerm} removeTerm={removeTerm} /></div>}
      <div className="sec" style={{ marginTop: 14 }}>
        <div className="lgh"><b>New marks</b>{nGroups > 0 && <span className="meta">{nGroups}</span>}<span className="grow" />{nGroups > 0 && <span className="meta">Not saved</span>}</div>
        {!boxes.length ? <div className="meta">Click or drag across words on the page to mark them.</div>
          : boxPages.map(p => [...new Set(boxes.filter(b => b.page === p).map(b => b.g))].map(g => { const b = boxes.find(x => x.g === g)!;
            return <div key={g} className="mrow"><span className="sw p" />
              <button className="w ell" title={b.found} onClick={() => goTo(p)}>{b.kind === "suggest" ? b.found : b.found ? `“${b.found}”` : `Area on page ${p}`}</button>
              <select className="rreason" aria-label="Reason" value={reasonOf(b)} onChange={e => setReason(g, e.target.value)}>
                {reasonCodes.map(k => <option key={k} value={k}>{label(k)}</option>)}</select>
              <span className="meta num">p. {p}</span>
              <button className="x" onClick={() => onRemove(g)} aria-label="Remove"><I n="x" s /></button></div>; }))}
      </div>
      {checkSec}
      {saveTo.kind === "branch" && tdetail && <>
        {(tdetail.layers || []).filter((l: any) => l.kind === "redaction_set").map((l: any) => <div key={l.id} className={"sec" + (l.on ? "" : " off")}>
          <div className="lgh"><b className="ell">{l.name}</b><span className="meta">{l.mark_count ?? l.marks.length}</span><span className="grow" /><span className="meta ell">{l.from ? `From ${l.from.name}` : l.reason || ""}{l.on ? "" : " · off"}</span></div>
          {l.marks.filter((m: any) => m.kind !== "rule").map((m: any) => <div key={m.id} className="mrow"><span className="sw" /><span className="w">{m.words ? `“${m.words}”` : "Area"}</span>{m.page && <span className="meta num">p. {m.page}</span>}</div>)}
        </div>)}
        {(tdetail.rules || []).length > 0 && <div className="sec"><div className="lgh"><b>Rules</b><span className="meta">{tdetail.rules.length}</span></div>
          {tdetail.rules.map((r: any, k: number) => <div key={k} className="mrow"><I n="search" s /><span className="w">{r.term}</span>{r.found != null && <span className="meta">{r.found} in this file</span>}</div>)}</div>}
      </>}
      {saveTo.kind === "main" && <div className="meta" style={{ marginTop: 4 }}>Saving to Main makes version {(file?.version || 1) + 1} for everyone on Main. Earlier versions stay stored, for Surge only.</div>}
    </div>
    <div className="rfoot">
      <button className="btn ghost sm" disabled={!history.length} onClick={undo} title={`Undo (${mac ? "⌘Z" : "Ctrl+Z"})`}>Undo</button><span className="grow" />
      <button className="btn dark" disabled={!canSave} onClick={apply}>{applying ? <span className="spin" /> : saveLabel}</button></div>
  </div>;
  const asks = staff || room.data?.can_ask !== false || th.length > 0;
  // Word, Excel and PowerPoint for an outside person given Edit: the Office editor, marked to them. Readers get the
  // viewer below, the same for every file type (013_office_editors_only.sql).
  if (visit.office) {
    const lost = () => { toast("Editing was turned off for you. The document is open to read."); setSide(null); setOpens(o => o + 1); };
    const saveVersion = async () => {
      setOsaving(true);
      const v = await act(() => office.current!.save(""));
      setOsaving(false);
      if (v === null) return;                        // it failed and said why
      toast(typeof v === "number" ? `Saved as version ${v}.` : "There were no changes to save.");
      if (typeof v === "number") { setOdirty(false); setOpens(o => o + 1); window.dispatchEvent(new CustomEvent("vdr:changed", { detail: { roomId: doc.roomId, fileId: doc.id } })); }
    };
    return <div className="vw">
      <div className="vbar">
        <MidName className="ttl" name={doc.name} />
        {file?.version > 1 && file.updated_at && <span className="pill b" title={`Updated ${fmtDate(file.updated_at)}`}>Updated</span>}
        <span className="grow" />
        <button className="pill" onClick={() => setAbout(true)} title="What this means"><I n="lock" s /><span className="lb">Editing, marked to you</span></button>
        {asks && <button className={"btn sm " + (side === "comments" ? "on" : "")} onClick={() => setSide(side === "comments" ? null : "comments")}><I n="msg" /><span className="lb">Questions</span>{th.length > 0 && <span className="n" style={{ fontSize: 11 }}>{th.length}</span>}</button>}
        {dlBtn}
        <button className={"btn sm " + (odirty ? "dark" : "")} disabled={osaving} onClick={saveVersion} title="Your changes become the next version for everyone with access">
          {osaving ? <span className="spin" /> : <I n="check" />}<span className="lb">Save as new version</span></button>
        {staff && may(room.data?.can, "files.share") && file && !["blocked", "checking"].includes(file.status) && <button className="btn sm dark vshare" onClick={() => setSharing(true)} title="Share this file"><I n="userplus" /><span className="lb">Share</span></button>}
      </div>
      {sharing && file && <ShareDialog fileId={doc.id} room={room.data} onClose={() => setSharing(false)} onChanged={() => room.reload()} />}
      <div className="vbody">
        <OfficeView key={visit.session_id} sid={visit.session_id} name={doc.name} onLost={lost} onDirty={setOdirty} register={h => { office.current = h; }} />
        {comments}
      </div>
      <div className="vfoot"><span className="grow" /><span className="mono">{me.account.email} · view {code}</span></div>
      {about && <Modal title="About this view" onClose={() => setAbout(false)} footer={<><span className="grow" /><button className="btn dark" onClick={() => setAbout(false)}>Got it</button></>}>
        <p style={{ margin: "0 0 10px" }}>You are signed in as <b>{me.account.name}</b> ({me.account.email}).</p>
        <div className="chk"><I n="check" /><span>Your email and the code <span className="mono">{code}</span> are printed faintly across every page.</span></div>
        <div className="chk"><I n="check" /><span>Surge can see that you opened this document and when.<small>Each request is logged with your network address and browser, as any website does. Nothing else is read from your device.</small></span></div>
        <div className="chk"><I n="check" /><span>You can change this document. Save as new version makes your changes the next version for everyone with access; earlier versions are kept.</span></div>
        <div className="chk"><I n="check" /><span>{canDl ? "Copying out and printing are off. Download gives you a PDF with the same mark." : "Copying out, printing and downloading are off."}</span></div>
      </Modal>}
    </div>;
  }
  const pagesBody = asSheet ? <SheetView key={visit.session_id} sid={visit.session_id} zoom={szoom} dpr={dpr} onUpdated={onUpdated} onSheet={onSheet} onLoaded={onSheetLoaded} onStep={setSstep} phone={phone} /> : <>
      {rail && !visit.base && <div className={"rail" + (phone ? " full" : "")} ref={setRailEl}>{Array.from({ length: n }, (_, k) => k + 1).map(k => <Thumb key={`${visit.session_id}:${k}`} sid={visit.session_id} n={k} on={k === page}
        notes={withNotes.has(k)} marked={redacting && boxPages.includes(k)} root={railEl} onClick={() => { setPage(k); if (phone) { setRailOn(false); setTimeout(() => goTo(k, false), 60); } else goTo(k); }} />)}</div>}
      <div className="rpages" ref={box} onScroll={phone ? phoneScroll : onScroll} tabIndex={0} onClick={phone ? phoneTap : undefined}>
        {Array.from({ length: n }, (_, k) => k + 1).map(k => <Page key={`${visit.session_id}:${k}`} fileId={doc.id} sid={visit.session_id} base={visit.base} n={k} width={width} W={fetchW} root={rootEl} onLoaded={onLoaded} onUpdated={onUpdated}
          register={register} boxes={redacting ? boxes.filter(b => b.page === k) : []} drawing={redacting} onMark={onMark} onRemove={onRemove}
          marks={hits?.pages[String(k)]} cur={k === doc.page} sugg={redacting ? byPage[k] : undefined} selSug={sel} onSug={onSug}
          textV={redacting && markV && mainV && markV !== mainV ? markV : undefined}>{br.overlay(k)}</Page>)}
        {visit.copy_status !== "ready" && <div className="note b" style={{ maxWidth: 520, margin: "0 auto" }}>Your personal copy of this document is being prepared. Pages appear as they are ready, starting with page 1.</div>}
      </div></>;
  const findBar = hits && !asSheet && <div className="vfind"><I n="search" s />
      <span className="grow ell">{hits.total ? <>{hits.total} {hits.total === 1 ? "match" : "matches"} for “{hits.q}” on {hitPages.length === 1 ? "page" : "pages"} <span className="num">{hitPages.join(", ")}</span></>
        : <>“{hits.q}” is not marked on the pages: it matched a form of the word or a close spelling.</>}</span>
      {hitPages.length > 1 && <><button className="btn sm ic ghost" onClick={() => nextHit(-1)} aria-label="Previous page with a match"><I n="up" s /></button>
        <button className="btn sm ic ghost" onClick={() => nextHit(1)} aria-label="Next page with a match"><I n="down" s /></button></>}
      <button className="btn sm ic ghost" onClick={() => { setHits(null); if (phone) { setFq(""); setPsearch(false); } }} aria-label="Clear marks"><I n="x" s /></button></div>;
  if (phone) {
    // Phone (PHONE_SPEC 6): one bar on top (back, the name once, the page, ⋯), one toolbar at the bottom
    // (Pages, Search in document, Comments, Share or Download). Reading hides both; a tap brings them back.
    const back = (e: RMouseEvent) => ((e.currentTarget as HTMLElement).closest(".push")?.querySelector(".nvb .nvl button") as HTMLElement | null)?.click();
    const canShare = staff && may(room.data?.can, "files.share") && file && !["blocked", "checking"].includes(file.status);
    const canAsk = staff ? can("questions.answer") : room.data?.can_ask !== false && file?.questions !== false;
    const compare = file?.version > 1 && !visit?.sheet && (staff || room.data?.room?.outside_compare);
    const showDetails = (m: "details" | "reading") => { setPdet(m); if (staff && can("oversight.activity") && reading === null) api.get(`/files/${doc.id}/reading`).then(setReading).catch(() => setReading([])); };
    // the ⋯ sheet (17 Nov): Details, Edit, Version history (Compare inside it) and Who has read it, as the kit's
    // PhoneMenu, so Android gets its own bottom sheet. Download stays here only when Share holds its toolbar place.
    const moreItems: (Act | false | null | undefined)[] = [
      { label: "Details", icon: "info", group: "view", run: () => whenSettled(() => showDetails("details")) },
      can("files.edit") && { label: "Edit", icon: "edit", warm: () => warmEdit(doc), run: () => whenSettled(() => window.dispatchEvent(new CustomEvent("vdr:edit", { detail: { id: doc.id, name: doc.name, roomId: doc.roomId } }))) },
      compare && { label: "Version history", icon: "history", group: "view", items: [{ label: "Compare versions", icon: "compare", run: () => whenSettled(openCompare) }] },
      staff && can("oversight.activity") && { label: "Who has read it", icon: "activity", group: "view", run: () => whenSettled(() => showDetails("reading")) },
      canShare && canDl && { label: "Download", icon: "download", group: "out", run: download },
    ];
    const moreRows = menuRows(moreItems);
    const sub = asSheet ? tabName.name : !n ? "" : rail ? `${n} ${n === 1 ? "page" : "pages"}` : `Page ${page} of ${n}`;
    const hide = imm && !rail && !psearch && side !== "comments";
    const andr = /Android/i.test(navigator.userAgent);
    return <div className={"vw pvw" + (hide ? " imm" : "") + (andr ? " andr" : "")}>
      {psearch ? <form className="pvb pvs" role="search" onSubmit={e => { e.preventDefault(); const t = ftext.trim(); if (t.length >= 2) { setFq(t); (document.activeElement as HTMLElement | null)?.blur(); } }}>
          <label className="pvsf"><I n="search" /><input type="search" enterKeyHint="search" autoFocus placeholder="Search in document" aria-label="Search in document" value={ftext} onChange={e => setFtext(e.target.value)} /></label>
          <button type="button" className="pvcan" onClick={() => { setPsearch(false); setFq(""); setFtext(""); setHits(null); }}>Cancel</button></form>
        : <header className="pvb">
          <button className="pvbk" onClick={back} aria-label="Back">{andr ? <svg className="i" viewBox="0 0 24 24" aria-hidden="true"><path d="M20 12H5M11 6l-6 6 6 6" /></svg> : <I n="chevl" />}</button>
          <div className="pvt1"><MidName className="pvn" name={doc.name} />{sub && <span className="pvp num">{sub}</span>}</div>
          {moreRows.length > 0 && <button className="pvbk" aria-label="More" aria-haspopup="menu" aria-expanded={pmore} onClick={() => setPmore(true)}><I n={moreIcon()} /></button>}
        </header>}
      {findBar}
      {pmore && <PhoneMenu rows={moreRows} title={doc.name} onClose={() => setPmore(false)} />}
      {updated && <StayToast msg="This document was updated after you opened it" action={{ label: "Open it", run: () => setOpens(o => o + 1) }} onClose={() => setUpdated(false)} />}
      <div className="vbody" onClick={asSheet ? phoneTap : undefined}>{pagesBody}</div>
      {!asSheet && n > 0 && <div className={"pvpill num" + (hide && pill ? " on" : "")} aria-hidden>{page} / {n}</div>}
      <nav className="pvtb" aria-label="Document">
        {!asSheet && n > 1 && <button className={rail ? "on" : ""} onClick={toggleRail} aria-pressed={rail} aria-label={rail ? "Hide pages" : "Pages"}><I n="pages" /></button>}
        {!asSheet && <button className={psearch ? "on" : ""} onClick={() => { setRailOn(false); setPsearch(true); }} aria-label="Search in document"><I n="search" /></button>}
        {asks && <button onClick={() => setSide("comments")} aria-label={`${staff ? "Comments" : "Questions"}${th.length ? `, ${th.length}` : ""}`}><I n="msg" />{th.length > 0 && <span className="pvbadge num">{th.length > 99 ? "99+" : th.length}</span>}</button>}
        {canShare ? <button onClick={() => setSharing(true)} aria-label="Share"><I n="share" /></button>
          : canDl ? <button disabled={dling} onClick={download} aria-label="Download">{dling ? <span className="spin" /> : <I n="download" />}</button> : null}
      </nav>
      {sharing && file && <ShareDialog fileId={doc.id} room={room.data} onClose={() => setSharing(false)} onChanged={() => room.reload()} />}
      {/* the messenger sheet for this document (Comments.tsx DocTalk, Figma phone group 3) */}
      {side === "comments" && <DocTalk roomId={doc.roomId} fileId={doc.id} room={room.data} me={me} threads={th} reload={threads.reload} page={visit.office || asSheet ? undefined : page} closed={file?.questions === false} goTo={visit.office || asSheet ? undefined : goTo} onClose={() => setSide(null)} />}
      {pdet && <Sheet onClose={() => setPdet(false)} title={pdet === "reading" ? "Who has read it" : "Details"} cancel={false} primary={{ label: "Done", onClick: () => {} }} className="pvdt">
        {pdet === "details" && <>
        <div className="pvdh"><b>{doc.name}</b></div>
        <ListGroup>
          {!asSheet && n > 0 && <ListRow title="Pages" value={String(n)} />}
          {file?.size != null && <ListRow title="Size" value={fsize(file.size)} />}
          {file?.updated_at && <ListRow title="Updated" value={fmtDate(file.updated_at)} />}
          {staff && file?.version > 1 && <ListRow title="Version" value={String(file.version)} />}
        </ListGroup>
        <ListGroup head="Marked to you" foot={`Your email and this code are printed faintly across every ${visit.sheet ? "sheet" : "page"}, and Surge can see which ${visit.sheet ? "sheets" : "pages"} you open. `
          + (visit.sheet ? "No cell can be copied. " : "") + (staff ? "Download gives you the original." : canDl ? "Download gives you a PDF with the same marks." : "Downloading and printing are off.")}>
          <ListRow title={me.account.email} value={<span className="mono">{code}</span>} />
        </ListGroup>
        </>}
        {pdet === "reading" && staff && can("oversight.activity") && <ListGroup head={doc.name}>
          {reading === null ? <div className="pvpad"><Skel kind="line" n={3} /></div> : !byPerson.length ? <div className="pvpad mute">Nobody has opened it yet.</div>
            : byPerson.map(p => <ListRow key={p.email} title={p.name} sub={[p.org, `last ${ago(p.last_visit)}`, p.pages.length ? `pages ${p.pages.sort((a: number, b: number) => a - b).join(", ")}` : p.sheets.length ? p.sheets.map((x: any) => x.name).join(", ") : ""].filter(Boolean).join(" · ")} value={dur(p.seconds)} />)}
        </ListGroup>}
      </Sheet>}
    </div>;
  }
  return <div className="vw">
    <div className="vbar" ref={fitBar}>
      {!asSheet && n > 1 && <button className={"btn sm ic ghost" + (rail ? " on" : "")} onClick={toggleRail} aria-pressed={rail}
        aria-label={rail ? "Hide pages" : "Show pages"} title={rail ? "Hide pages" : "Show pages"}><I n="pages" /></button>}
      <MidName className="ttl" name={doc.name} />
      {br.control}{/* Package J: the branch menu on the file name, "Main v3" (viewerslots.tsx) */}
      {!br.control && file?.version > 1 && file.updated_at && <span className="upd" title={`Updated ${fmtDate(file.updated_at)}${staff ? `, version ${file.version}` : ""}`}>Updated</span>}<span className="vsep" />
      {asSheet ? <MenuButton className="btn sm ghost zm" label={`Zoom, ${zoomName(szoom)}`} title={szoom === "fit" ? `Fit width, drawn at ${sstep}%` : undefined} items={[
          { label: "Fit width", check: szoom === "fit", fn: () => setSzoom("fit") }, "-",
          ...SHEET_STEPS.map(z => ({ label: `${z}%`, check: szoom === z, fn: () => setSzoom(z) }))]}><span className="num">{zoomName(szoom)}</span><I n="down" s /></MenuButton>
        : <><input className="pgin num" aria-label="Page" value={page} onChange={e => { const v = +e.target.value.replace(/\D/g, ""); if (v >= 1 && v <= n) { setPage(v); goTo(v); } }} onFocus={e => e.target.select()} />
      <span className="mute num">of {n}</span><span className="vsep" />
      <MenuButton className="btn sm ghost zm" label={`Zoom, ${zoomName(zoom)}`} items={[
        { label: "Fit width", check: zoom === "fit", fn: () => setZoom("fit") }, { label: "Fit page", check: zoom === "page", fn: () => { setZoom("page"); setTimeout(() => goTo(page, false), 60); } }, "-",
        ...STEPS.map(z => ({ label: `${z}%`, check: zoom === z, fn: () => setZoom(z) }))]}><span className="num">{zoomName(zoom)}</span><I n="down" s /></MenuButton></>}
      <span className="grow" />
      {!staff && <button className="pill" onClick={() => setAbout(true)} title="What this means"><I n="lock" s /><span className="lb lb2">{canDl ? "Marked to you" : "View only, marked to you"}</span></button>}
      {/* Ram, 16 Nov: Comments as an icon with its count; Redact, Compare and Reading in one Tools menu; then Edit, Share, Download */}
      {asks && <button className={"btn sm cmb" + (side === "comments" ? " on" : "")} onClick={() => setSide(side === "comments" ? null : "comments")}
        aria-label={`${staff ? "Comments" : "Questions"}${th.length ? `, ${th.length}` : ""}`} title={staff ? "Comments" : "Questions"}><I n="msg" />{th.length > 0 && <span className="n" style={{ fontSize: 11 }}>{th.length}</span>}</button>}
      {(staff || tools.length > 0) && <ToolsMenu items={tools} />}{/* always for the team: J's menu adds See through */}
      {can("files.edit") && <button className="btn sm" onPointerEnter={() => warmEdit(doc)} onPointerDown={() => warmEdit(doc)} onClick={() => window.dispatchEvent(new CustomEvent("vdr:edit", { detail: { id: doc.id, name: doc.name, roomId: doc.roomId } }))}
        aria-label="Edit" title="Edit this file. Saving makes a new version."><I n="edit" /><span className="lb lbf">Edit</span></button>}
      {staff && may(room.data?.can, "files.share") && file && !["blocked", "checking"].includes(file.status) && <button className="btn sm dark vshare" onClick={() => setSharing(true)} title="Share this file"><I n="userplus" /><span className="lb">Share</span></button>}
      {dlBtn}
    </div>
    {br.line}{/* Package J: the View as line under the bar (audience, See through, Details, Exit, Esc) */}
    {sharing && file && <ShareDialog fileId={doc.id} room={room.data} onClose={() => setSharing(false)} onChanged={() => room.reload()} />}
    {findBar}
    {updated && <StayToast msg="A newer version is out. The pages on screen are from the one you opened." action={{ label: "Open it", run: () => setOpens(o => o + 1) }} onClose={() => setUpdated(false)} />}
    <div className="vbody">
      {pagesBody}
      {br.side ? br.side : <>{/* Package J: the branch panel, or Needs update; when it shows, no other side panel does */}
      {comments}
      {side === "reading" && can("oversight.activity") && <div className="vside">
        <div className="h2" style={{ marginBottom: 12 }}>Who has read this document</div>
        {reading === null ? <Skel kind="line" n={3} /> : !byPerson.length ? <div className="mute">Nobody has opened it yet.</div> : byPerson.map(p => <div key={p.email} className="who" style={{ alignItems: "flex-start" }}>
          <span className="t"><span className="ell" style={{ display: "block", fontWeight: 500 }}>{p.name}</span><small>{p.org} · last {ago(p.last_visit)}</small>
            {p.pages.length > 0 && <small>Pages {p.pages.sort((a: number, b: number) => a - b).join(", ")}</small>}
            {p.sheets.length > 0 && <small>{p.sheets.length === 1 ? "Sheet" : "Sheets"} {p.sheets.sort((a: any, b: any) => a.no - b.no).map((x: any) => times ? `${x.name} ${dur(x.seconds)}` : x.name).join(", ")}</small>}</span>
          {times && <span className="mute num">{dur(p.seconds)}</span>}</div>)}
        {byPerson.length > 0 && <button className="link" style={{ fontSize: 12 }} onClick={() => setTimes(t => !t)}>{times ? "Hide time spent" : "Show time spent"}</button>}
      </div>}
      {redacting && redactPanel}</>}
    </div>
    <div className="vfoot"><span>{asSheet ? (tabName.count > 1 ? `${tabName.name}, sheet ${page} of ${tabName.count}` : tabName.name) : `Page ${page} of ${n}`}</span>
      {br.footer ? <span className="mute">· {br.footer}</span> : staff && file?.version > 1 && <span className="mute">· version {file.version}</span>}<span className="grow" /><span className="mono">{me.account.email} · view {code}</span></div>
    {br.dialogs}
    {about && <Modal title="About this view" onClose={() => setAbout(false)} footer={<><span className="grow" /><button className="btn dark" onClick={() => setAbout(false)}>Got it</button></>}>
      <p style={{ margin: "0 0 10px" }}>You are signed in as <b>{me.account.name}</b> ({me.account.email}).</p>
      <div className="chk"><I n="check" /><span>Your email and the code <span className="mono">{code}</span> are printed faintly across every {visit.sheet ? "sheet" : "page"}.<small>A second mark you cannot see carries the same code. Both are light enough not to get in the way of reading.</small></span></div>
      <div className="chk"><I n="check" /><span>Surge can see which {visit.sheet ? "sheets" : "pages"} you open and when.<small>Each page request is logged with your network address and browser, as any website does. Nothing else is read from your device.</small></span></div>
      <div className="chk"><I n="check" /><span>{(visit.sheet ? "Sheets are shown as pictures, so no cell can be copied. " : "Pages are shown as images. ") + (staff ? "Download gives you the original as uploaded." : canDl ? "Printing is off. Download gives you a PDF with the same marks." : "Downloading and printing are off.")}</span></div>
      <div className="chk"><I n="check" /><span>Your place is saved. If the session ends after 15 minutes idle, you return to this page.</span></div>
    </Modal>}
  </div>;
}
