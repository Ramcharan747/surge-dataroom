import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { api } from "./api";
import { Empty, I, MenuButton } from "./ui";

// A spreadsheet shown as a spreadsheet, read-only, the way Google Sheets shows one. The server draws
// the cells as picture tiles marked to the reader (backend/dataroom/sheet.py); the browser is told
// only the tab names, column widths, row heights and frozen panes, and draws the column letters and
// row numbers itself. No cell text is ever in the page.
//
// A tile is TILE device pixels square and is laid out at exactly that many device pixels, so the
// browser never resamples it and a screenshot is pixel for pixel what was sent.
//
// Scrolling is the browser's own (trackpad, Shift and the wheel, the scrollbars, the keyboard), so it
// feels like any page. Frozen rows and columns, the letters and the numbers are held in place with
// position: sticky. The sheet is cut into four regions, each showing its own part of the tiles:
//
//     corner (frozen rows x frozen columns)  |  top (frozen rows, scrolls sideways)
//     ---------------------------------------+--------------------------------------
//     left (frozen columns, scrolls down)    |  main (scrolls both ways)
export type SheetZoom = "fit" | 50 | 75 | 100 | 125 | 150 | 200;
export const SHEET_STEPS = [50, 75, 100, 125, 150, 200] as const;
type Meta = { no: number; name: string; cols: number[]; rows: number[]; freeze: number[] };
type Info = { sheets: Meta[]; tile: number; zooms: number[]; ratios: number[] };
const HEAD_W = 48, HEAD_H = 24;                                       // CSS px; multiples of 4 so they are whole device pixels at 125, 150 and 175 %

const tileCache = new Map<string, Blob>();                            // newest kept, about 64 MB
let tileBytes = 0, fetching = 0;
const queue: (() => void)[] = [];
type TileResult = { status: "ready"; blob: Blob } | { status: "wait" | "gone" | "updated" | "skip" };
/** One tile. At most six requests run at once; a tile scrolled past while it waited its turn is not asked for at all. */
async function fetchTile(sid: string, n: number, z: number, r: number, x: number, y: number, wanted: () => boolean): Promise<TileResult> {
  const key = `${sid}:${n}:${z}:${r}:${x}:${y}`, hit = tileCache.get(key);
  if (hit) { tileCache.delete(key); tileCache.set(key, hit); return { status: "ready", blob: hit }; }
  if (fetching >= 6) await new Promise<void>(res => queue.push(res));
  if (!wanted()) { queue.shift()?.(); return { status: "skip" }; }
  fetching++;
  try {
    const res = await fetch(`/api/sessions/${sid}/sheets/${n}/tile?x=${x}&y=${y}&z=${z}&r=${r}`, { credentials: "same-origin", headers: { "x-requested-with": "dataroom" } });
    if (res.status === 409) return { status: "updated" };
    if (res.status === 401) window.dispatchEvent(new Event("vdr:signedout"));
    if (res.status === 429) { await new Promise(ok => setTimeout(ok, 1500)); return { status: "wait" }; }
    if (!res.ok) return { status: "gone" };
    const blob = await res.blob();
    tileCache.set(key, blob); tileBytes += blob.size;
    for (const [old, o] of tileCache) { if (tileBytes <= 64e6 || tileCache.size <= 1) break; tileCache.delete(old); tileBytes -= o.size; }
    return { status: "ready", blob };
  } catch { return { status: "wait" }; }
  finally { fetching--; queue.shift()?.(); }
}

/** Column letters as a spreadsheet names them: A..Z, AA.. */
function letters(c: number) { let s = ""; for (c += 1; c > 0; c = Math.floor((c - 1) / 26)) s = String.fromCharCode(65 + (c - 1) % 26) + s; return s; }
/** Where every line falls, in device pixels. The same sum the server does (sheet.Geom), so headers and tiles agree to the pixel. */
function edges(sizes: number[], scale: number) { const out = new Float64Array(sizes.length + 1); let sum = 0; for (let i = 0; i < sizes.length; i++) { sum += sizes[i]; out[i + 1] = Math.floor(sum * scale + 0.5); } return out; }
function firstAfter(e: Float64Array, v: number) { let lo = 0, hi = e.length - 1; while (lo < hi) { const m = (lo + hi) >> 1; if (e[m + 1] > v) hi = m; else lo = m + 1; } return lo; }
const ratioOf = (dpr: number) => Math.min(3, Math.max(1, Math.round(dpr)));

/** The zoom step "Fit width" stands for: the largest the server draws at which every column fits the window, at least 50 %. */
export function fitStep(cols: number[], dpr: number, width: number) {
  const r = ratioOf(dpr);
  for (let i = SHEET_STEPS.length - 1; i >= 0; i--) {
    const e = edges(cols, SHEET_STEPS[i] * r / 100);
    if (HEAD_W + e[e.length - 1] / dpr + 16 <= width) return SHEET_STEPS[i];
  }
  return SHEET_STEPS[0];
}

type Region = "corner" | "top" | "left" | "main";
type Slot = { el: HTMLDivElement; state: "loading" | "drawn" };
/** The tiles of one region at one zoom. Older layers stay underneath, stretched, until the new one is drawn. */
type Layer = { el: HTMLDivElement; key: string; sheet: number; scale: number; dpr: number; slots: Map<string, Slot> };

export function SheetView({ sid, zoom, dpr, onUpdated, onSheet, onLoaded, onStep, phone }: {
  sid: string; zoom: SheetZoom; dpr: number; onUpdated: () => void; onSheet: (no: number, name: string, count: number) => void;
  onLoaded: (no: number) => void; onStep?: (step: number) => void;
  /** Phone: one Sheet picker bar (the sheet's name, "Sheet 1 of 3") opening a list, in place of the tab strip */ phone?: boolean;
}) {
  const [info, setInfo] = useState<Info | null>(null), [gone, setGone] = useState(false);
  const [tab, setTab] = useState(0);
  const [view, setView] = useState({ x: 0, y: 0, w: 0, h: 0, ow: 0 });   // scroll position and window, CSS px
  const scroller = useRef<HTMLDivElement>(null);
  const hosts = useRef<Record<Region, HTMLDivElement | null>>({ corner: null, top: null, left: null, main: null });
  const layers = useRef<Record<Region, Layer[]>>({ corner: [], top: [], left: [], main: [] });

  useEffect(() => { setInfo(null); setGone(false); setTab(0);
    api.get(`/sessions/${sid}/sheet`).then(setInfo).catch(e => { if (e.status === 409) onUpdated(); else setGone(true); }); }, [sid]);   // eslint-disable-line
  const sheet = info?.sheets[Math.min(tab, (info?.sheets.length || 1) - 1)];
  useEffect(() => { if (sheet && info) onSheet(sheet.no, sheet.name, info.sheets.length); }, [sheet?.no, info]);   // eslint-disable-line

  // r device pixels per CSS pixel are asked of the server; the tiles are then laid out at the screen's real ratio
  const r = ratioOf(dpr), TILE = info?.tile || 560;
  const step = !sheet ? 100 : zoom === "fit" ? (view.ow ? fitStep(sheet.cols, dpr, view.ow) : 100) : zoom;
  useEffect(() => { onStep?.(step); }, [step]);   // eslint-disable-line
  const scale = step * r / 100;
  const geo = useMemo(() => sheet ? { X: edges(sheet.cols, scale), Y: edges(sheet.rows, scale) } : null, [sheet, scale]);
  const W = geo ? geo.X[geo.X.length - 1] : 0, H = geo ? geo.Y[geo.Y.length - 1] : 0;       // device px
  const fr = sheet ? Math.min(sheet.freeze[0] || 0, sheet.rows.length) : 0, fc = sheet ? Math.min(sheet.freeze[1] || 0, sheet.cols.length) : 0;
  const FW = geo ? geo.X[fc] : 0, FH = geo ? geo.Y[fr] : 0;           // device px of the frozen columns and rows
  const css = (v: number) => v / dpr;
  const LW = HEAD_W + css(FW), TH = HEAD_H + css(FH);                  // CSS px held at the left and the top

  const measure = () => { const s = scroller.current; if (s) setView({ x: s.scrollLeft, y: s.scrollTop, w: s.clientWidth, h: s.clientHeight, ow: s.offsetWidth }); };
  useEffect(() => { const s = scroller.current; if (!s) return; measure(); const ro = new ResizeObserver(measure); ro.observe(s); return () => ro.disconnect(); }, [info]);
  const raf = useRef(0);
  const onScroll = () => { cancelAnimationFrame(raf.current); raf.current = requestAnimationFrame(measure); };
  // Shift and a mouse wheel scroll sideways in every browser; a trackpad already sends sideways movement itself.
  useEffect(() => {
    const s = scroller.current; if (!s) return;
    const wheel = (e: WheelEvent) => {
      if (!e.shiftKey || e.ctrlKey || e.metaKey || Math.abs(e.deltaY) <= Math.abs(e.deltaX)) return;
      e.preventDefault();
      s.scrollLeft += e.deltaY * (e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? s.clientWidth : 1);
    };
    s.addEventListener("wheel", wheel, { passive: false });
    return () => s.removeEventListener("wheel", wheel);
  }, [info]);

  // Where each tab was left, as the point of the sheet in the top left corner of its scrolling part
  // (fractions of the sheet, so a new zoom keeps the same cells in view).
  const spots = useRef(new Map<number, { fx: number; fy: number }>());
  const shown = useRef({ no: 0, scale: 0, dpr: 0 });
  useLayoutEffect(() => {
    const s = scroller.current;
    if (!s || !sheet || !W || !H) return;
    const was = shown.current;
    if (was.no === sheet.no && was.scale === scale && was.dpr === dpr) return;
    const at = spots.current.get(sheet.no) || { fx: 0, fy: 0 };
    s.scrollLeft = Math.max(0, (at.fx * W - FW) / dpr); s.scrollTop = Math.max(0, (at.fy * H - FH) / dpr);
    shown.current = { no: sheet.no, scale, dpr };
    measure();
  });
  useEffect(() => { if (sheet && W && H && shown.current.no === sheet.no) spots.current.set(sheet.no, { fx: (FW + view.x * dpr) / W, fy: (FH + view.y * dpr) / H }); }, [view.x, view.y]);   // eslint-disable-line

  // Tiles near the window are fetched and drawn into each region; tiles far from it are let go.
  useEffect(() => {
    if (!sheet || !geo || !view.w) return;
    const key = `${sheet.no}:${step}:${r}`, margin = TILE * 0.75;
    const nx = Math.ceil(W / TILE), ny = Math.ceil(H / TILE);
    // the part of the sheet each region shows, device px
    const mx0 = FW + view.x * dpr, mx1 = FW + (view.x + view.w - LW) * dpr, my0 = FH + view.y * dpr, my1 = FH + (view.y + view.h - TH) * dpr;
    const parts: Record<Region, [number, number, number, number, number, number]> = {      // x0, x1, y0, y1 in view; the region's own origin
      corner: [0, FW, 0, FH, 0, 0], top: [mx0, mx1, 0, FH, FW, 0], left: [0, FW, my0, my1, 0, FH], main: [mx0, mx1, my0, my1, FW, FH] };
    const cx = (mx0 + mx1) / 2, cy = (my0 + my1) / 2;
    for (const name of ["corner", "top", "left", "main"] as Region[]) {
      const host = hosts.current[name], list = layers.current[name];
      const [x0, x1, y0, y1, ox, oy] = parts[name];
      if (!host || list.some(l => l.el.parentElement !== host)) { list.forEach(l => drop(l)); layers.current[name] = []; }
      if (!host) continue;
      let cur = layers.current[name][layers.current[name].length - 1];
      if (!cur || cur.key !== key) {
        // A different sheet starts clean. A new zoom keeps the picture already drawn, stretched, under the new one.
        const old = layers.current[name];
        const keep = old.filter(l => l.sheet === sheet.no && [...l.slots.values()].some(t => t.state === "drawn")).slice(-1);
        old.filter(l => !keep.includes(l)).forEach(l => drop(l));
        const el = document.createElement("div");
        el.className = "shlayer";
        host.appendChild(el);
        cur = { el, key, sheet: sheet.no, scale, dpr, slots: new Map() };
        layers.current[name] = [...keep, cur];
      }
      for (const l of layers.current[name]) {          // each layer at the region's origin, scaled from its own zoom to this one
        const k = (scale / dpr) / (l.scale / l.dpr);
        l.el.style.left = `${-css(ox)}px`; l.el.style.top = `${-css(oy)}px`;
        l.el.style.transform = k === 1 ? "" : `scale(${k})`;
      }
      if (x1 <= x0 || y1 <= y0) { settle(name); continue; }
      const tx0 = Math.max(0, Math.floor((x0 - margin) / TILE)), tx1 = Math.min(nx - 1, Math.floor((x1 + margin) / TILE));
      const ty0 = Math.max(0, Math.floor((y0 - margin) / TILE)), ty1 = Math.min(ny - 1, Math.floor((y1 + margin) / TILE));
      const want: [number, number][] = [];
      for (let ty = ty0; ty <= ty1; ty++) for (let tx = tx0; tx <= tx1; tx++) want.push([tx, ty]);
      // the tiles on screen are asked for first, the ones a little way off after them
      want.sort((a, b) => Math.hypot((a[0] + .5) * TILE - cx, (a[1] + .5) * TILE - cy) - Math.hypot((b[0] + .5) * TILE - cx, (b[1] + .5) * TILE - cy));
      const keys = new Set(want.map(([tx, ty]) => `${tx}:${ty}`));
      const layer = cur;
      for (const [k, t] of layer.slots) if (!keys.has(k)) { free(t); layer.slots.delete(k); }
      for (const [tx, ty] of want) {
        const k = `${tx}:${ty}`;
        if (layer.slots.has(k)) continue;
        const el = document.createElement("div");
        const w = Math.min(TILE, W - tx * TILE), h = Math.min(TILE, H - ty * TILE);
        el.style.cssText = `position:absolute;left:${css(tx * TILE)}px;top:${css(ty * TILE)}px;width:${css(w)}px;height:${css(h)}px`;
        const slot: Slot = { el, state: "loading" };
        layer.el.appendChild(el); layer.slots.set(k, slot);
        load(name, layer, sheet.no, sheet.name, tx, ty, k, slot);
      }
      settle(name);
    }
  }, [sheet, geo, view, step, r, dpr, sid, TILE, W, H, FW, FH, LW, TH]);   // eslint-disable-line

  /** Old layers go once every tile the new one wants is drawn: never a blank sheet while zooming. */
  function settle(name: Region) {
    const list = layers.current[name], cur = list[list.length - 1];
    if (list.length > 1 && cur && [...cur.slots.values()].every(t => t.state === "drawn")) { list.slice(0, -1).forEach(l => drop(l)); layers.current[name] = [cur]; }
  }
  function free(t: Slot) { const c = t.el.firstElementChild as HTMLCanvasElement | null; if (c) c.width = c.height = 0; t.el.remove(); }
  function drop(l: Layer) { l.slots.forEach(free); l.slots.clear(); l.el.remove(); }
  // A tile that is still wanted when its picture arrives is drawn, however often the view has moved meanwhile.
  async function load(name: Region, layer: Layer, no: number, label: string, tx: number, ty: number, k: string, slot: Slot, tries = 0) {
    const [, z, rr] = layer.key.split(":").map(Number);
    const alive = () => layer.slots.get(k) === slot;
    const got = await fetchTile(sid, no, z, rr, tx, ty, alive);
    if (!alive()) return;
    if (got.status !== "ready") {
      if (got.status === "updated") onUpdated();
      else if (got.status === "gone") setGone(true);
      else if (got.status === "wait" && tries < 20) setTimeout(() => { if (alive()) load(name, layer, no, label, tx, ty, k, slot, tries + 1); }, 1500);
      return;
    }
    const bmp = await createImageBitmap(got.blob, { colorSpaceConversion: "none", premultiplyAlpha: "none" });
    if (!alive()) { bmp.close(); return; }
    const c = document.createElement("canvas");
    c.width = bmp.width; c.height = bmp.height;
    c.getContext("2d")!.drawImage(bmp, 0, 0); bmp.close();
    c.setAttribute("aria-label", `${label}, part ${ty + 1}.${tx + 1}`); c.oncontextmenu = e => e.preventDefault();
    slot.el.replaceChildren(c); slot.state = "drawn"; onLoaded(no);
    settle(name);
  }
  useEffect(() => () => { (Object.keys(layers.current) as Region[]).forEach(n => { layers.current[n].forEach(l => drop(l)); layers.current[n] = []; }); }, [sid]);   // eslint-disable-line

  if (gone) return <div className="shv"><Empty title="This document cannot be shown">You may no longer have access to it.</Empty></div>;
  if (!info || !sheet || !geo) return <div className="shv"><div className="shwait"><span className="spin" /> Opening the workbook</div></div>;
  // only the letters and numbers on screen are in the page
  const sx0 = FW + view.x * dpr, sy0 = FH + view.y * dpr;
  const c0 = Math.max(fc, firstAfter(geo.X, sx0) - 1), c1 = Math.min(sheet.cols.length - 1, firstAfter(geo.X, sx0 + view.w * dpr) + 1);
  const r0 = Math.max(fr, firstAfter(geo.Y, sy0) - 1), r1 = Math.min(sheet.rows.length - 1, firstAfter(geo.Y, sy0 + view.h * dpr) + 1);
  const letter = (c: number) => geo.X[c + 1] > geo.X[c] && <span key={c} style={{ left: HEAD_W + css(geo.X[c]), width: css(geo.X[c + 1] - geo.X[c]) }}>{letters(c)}</span>;
  // Row numbers stay at 12px; when rows are drawn shorter than that, as at 50%, only every second or fifth is numbered, so none overlap
  const number = (k: number, top: number) => {
    const h = css(geo.Y[k + 1] - geo.Y[k]);
    return h > 0 && <span key={k} style={{ top, height: h }}>{h >= 14 || (k + 1) % (h >= 7 ? 2 : 5) === 0 ? k + 1 : ""}</span>;
  };
  const cols = [], frozenCols = [], rows = [], frozenRows = [];
  for (let c = c0; c <= c1; c++) cols.push(letter(c));
  for (let c = 0; c < fc; c++) frozenCols.push(letter(c));
  for (let k = r0; k <= r1; k++) rows.push(number(k, css(geo.Y[k] - FH)));
  for (let k = 0; k < fr; k++) frozenRows.push(number(k, HEAD_H + css(geo.Y[k])));
  const host = (n: Region) => (el: HTMLDivElement | null) => { hosts.current[n] = el; };
  return <div className="shv">
    <div className="shscroll" ref={scroller} onScroll={onScroll} tabIndex={0} aria-label={`${sheet.name}, read only`} onCopy={e => e.preventDefault()} onDragStart={e => e.preventDefault()}>
      <div className="shsize" style={{ width: HEAD_W + css(W), height: HEAD_H + css(H) }}>
        <div className="shtop" style={{ height: TH }}>
          <div className="shcols" style={{ width: HEAD_W + css(W) }}>{cols}</div>
          {FH > 0 && W > FW && <div className="shreg" ref={host("top")} style={{ left: LW, top: HEAD_H, width: css(W - FW), height: css(FH) }} />}
          <div className="shfix" style={{ width: LW, height: TH }}>
            <div className="shcols">{frozenCols}</div>
            <div className="shrows" style={{ height: TH }}>{frozenRows}</div>
            {FH > 0 && FW > 0 && <div className="shreg" ref={host("corner")} style={{ left: HEAD_W, top: HEAD_H, width: css(FW), height: css(FH) }} />}
            <div className="shcorner" />
            {fc > 0 && <div className="shfz v" style={{ left: LW - 1, height: TH }} />}
          </div>
          {fr > 0 && <div className="shfz h" style={{ top: TH - 1, width: HEAD_W + css(W) }} />}
        </div>
        <div className="shbody" style={{ height: css(H - FH) }}>
          {W > FW && H > FH && <div className="shreg" ref={host("main")} style={{ left: LW, top: 0, width: css(W - FW), height: css(H - FH) }} />}
          <div className="shfix" style={{ width: LW, height: css(H - FH) }}>
            <div className="shrows" style={{ height: css(H - FH) }}>{rows}</div>
            {FW > 0 && H > FH && <div className="shreg" ref={host("left")} style={{ left: HEAD_W, top: 0, width: css(FW), height: css(H - FH) }} />}
            {fc > 0 && <div className="shfz v" style={{ left: LW - 1, height: css(H - FH) }} />}
          </div>
        </div>
      </div>
    </div>
    {phone && info.sheets.length > 1 && <MenuButton className="pshp" label={`Sheet, ${sheet.name}`} sheetTitle="Sheets"
      items={info.sheets.map((s, i) => ({ label: s.name, check: i === tab, fn: () => setTab(i) }))}>
      <I n="list" /><b className="ell">{sheet.name}</b><I n="down" s /><small className="num">Sheet {Math.min(tab, info.sheets.length - 1) + 1} of {info.sheets.length}</small></MenuButton>}
    {!phone && info.sheets.length > 1 && <div className="shtabs" role="tablist" aria-label="Sheets">{info.sheets.map((s, i) =>
      <button key={s.no} role="tab" aria-selected={i === tab} className={i === tab ? "on" : ""} onClick={() => setTab(i)} title={s.name}><span className="ell">{s.name}</span></button>)}</div>}
  </div>;
}
