import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { api } from "./api";
import { Doc } from "./App";
import { MidName, Empty, fmtDate, I, MenuButton, Modal } from "./ui";
import { MAX_W, MIN_W, Page, PAGE_100, RATIO, ratios, STEP, useDpr } from "./Viewer";

/* Comparing two versions of a file, the way Word's Compare does it: the earlier version on the left with
 * what was removed struck through, the later one on the right with what was added underlined, and the
 * list of changes beside them. Both sides are page images drawn and marked by the server exactly like the
 * viewer's (backend dataroom/redline.py), so no text of the document reaches the browser: the list holds
 * where each change is and how many words it touches. The two sides scroll together. */

type Box = [number, number, number, number, number];         // page, x0, y0, x1, y1 as fractions of the page
type Change = { id: number; kind: "insert" | "delete" | "replace" | "move"; old: Box[]; new: Box[]; old_here: boolean; new_here: boolean; old_words: number; new_words: number };
type Side = { session_id: string; code: string; copy_status: string; pages: number };
type Result = { compare_id: string; old_version: number; new_version: number; old: Side; new: Side; changes: Change[]; anchors: number[][];
  counts: Record<string, number>; empty: number[][]; pages: number[] };
type Version = { version: number; pages: number; created_at: string; source?: string; note?: string; by_name?: string; is_current: boolean };

const KIND: Record<Change["kind"], string> = { insert: "Added", delete: "Removed", replace: "Replaced", move: "Moved" };
const words = (n: number) => `${n} ${n === 1 ? "word" : "words"}`;
function detail(c: Change) {
  if (c.kind === "insert") return words(c.new_words);
  if (c.kind === "delete") return words(c.old_words);
  if (c.kind === "move") return `${words(c.new_words)}, from page ${c.old[0][0]}`;
  return c.old_words === c.new_words ? words(c.new_words) : `${words(c.old_words)} with ${c.new_words}`;
}
const ZOOMS = [75, 100, 125, 150];
type CZoom = "fit" | number;

export function Compare({ doc, me, active }: { doc: Doc; me: any; active: boolean; onClose: () => void }) {
  const fileId = doc.fileId!;
  const [list, setList] = useState<{ versions: Version[]; current: number; room_allows: boolean; sheet?: boolean } | null>(null);
  const [pick, setPick] = useState<{ old: number; new: number } | null>(null);
  const [res, setRes] = useState<Result | null>(null);
  const [error, setError] = useState("");
  const [sel, setSel] = useState<number | null>(null);
  const [zoom, setZoom] = useState<CZoom>("fit");
  const [about, setAbout] = useState(false);
  const [stale, setStale] = useState(false);
  const [shown, setShown] = useState({ old: false, new: false });      // a page of each side has arrived
  const staff = me.account.is_staff;

  useEffect(() => {
    api.get(`/files/${fileId}/compare`).then(l => {
      setList(l);
      const vs: Version[] = l.versions;
      if (vs.length < 2 || l.sheet) return;
      const nw = doc.to && vs.some(v => v.version === doc.to) ? doc.to : vs[0].version;
      const od = doc.from && doc.from < nw && vs.some(v => v.version === doc.from) ? doc.from : vs.find(v => v.version < nw)!.version;
      setPick({ old: od, new: nw });
    }).catch(e => setError(e.status === 403 || e.status === 404 ? "You no longer have access to this document." : e.message));
  }, [fileId]);      // eslint-disable-line
  useEffect(() => {
    if (!pick) return;
    setRes(null); setError(""); setSel(null); setStale(false); setShown({ old: false, new: false });
    api.post(`/files/${fileId}/compare`, pick).then(setRes).catch(e => setError(e.message));
  }, [pick, fileId]);

  // ---- layout: two columns of pages, each laid out at a width from the server's ladder (as in the viewer)
  const body = useRef<HTMLDivElement>(null);
  const [bodyW, setBodyW] = useState(0);
  useEffect(() => { if (!body.current) return; const ro = new ResizeObserver(() => setBodyW(body.current?.clientWidth || 0)); ro.observe(body.current); return () => ro.disconnect(); }, [res]);
  const dpr = useDpr();
  const colW = Math.max(300, ((bodyW || 1200) - 1) / 2), avail = colW - 40;
  const want = zoom === "fit" ? avail : PAGE_100 * zoom / 100;
  const W = Math.min(MAX_W, Math.max(MIN_W, zoom === "fit" ? Math.floor(want * dpr / STEP) * STEP : Math.round(want * dpr / STEP) * STEP));
  const width = W / dpr > want && (zoom === "fit" || want * dpr < MIN_W) ? want : W / dpr;
  const [fetchW, setFetchW] = useState(0);
  useEffect(() => { if (!bodyW) return; const t = setTimeout(() => setFetchW(W), fetchW ? 200 : 0); return () => clearTimeout(t); }, [W, bodyW]);   // eslint-disable-line

  // ---- the two columns and scrolling them together
  const cols = { old: useRef<HTMLDivElement>(null), new: useRef<HTMLDivElement>(null) };
  const [roots, setRoots] = useState<{ old: HTMLElement | null; new: HTMLElement | null }>({ old: null, new: null });
  useEffect(() => { setRoots({ old: cols.old.current, new: cols.new.current }); }, [res]);   // eslint-disable-line
  const els = useRef<{ old: Record<number, HTMLElement | null>; new: Record<number, HTMLElement | null> }>({ old: {}, new: {} });
  const regOld = useCallback((k: number, e: HTMLElement | null) => { els.current.old[k] = e; }, []);
  const regNew = useCallback((k: number, e: HTMLElement | null) => { els.current.new[k] = e; }, []);
  const driver = useRef<"old" | "new" | null>(null);
  const pageH = (side: "old" | "new", p: number) => els.current[side][p]?.offsetHeight || width * (ratios.get(`${res?.[side].session_id}:${p}`) || RATIO);
  const abs = (side: "old" | "new", p: number, y: number) => { const e = els.current[side][p]; return e ? e.offsetTop + y * pageH(side, p) : 0; };
  // Matching places on the two sides: the start of unchanged lines, and every change in place. Between
  // them, linear. A move is left out: its two ends are far apart and would yank the other side away.
  const pairs = useMemo(() => {
    if (!res) return [] as [number, number, number, number][];
    const pts: [number, number, number, number][] = res.anchors.map(a => [a[0], a[1], a[2], a[3]]);
    for (const c of res.changes) if (c.kind !== "move") pts.push([c.old[0][0], c.old[0][2], c.new[0][0], c.new[0][2]]);
    return pts;
  }, [res]);
  const follow = (from: "old" | "new") => {
    const a = cols[from].current, to = from === "old" ? "new" : "old", b = cols[to].current;
    if (!a || !b || !pairs.length) return;
    const pos = a.scrollTop + a.clientHeight * 0.3;
    const pts: [number, number][] = pairs.map(([op, oy, np, ny]): [number, number] => from === "old" ? [abs("old", op, oy), abs("new", np, ny)] : [abs("new", np, ny), abs("old", op, oy)])
      .filter(([x]) => x > 0).sort((p, q) => p[0] - q[0]);
    if (!pts.length) return;
    let k = 0;
    while (k < pts.length - 1 && pts[k + 1][0] <= pos) k++;
    const [x0, y0] = pts[k], [x1, y1] = pts[Math.min(k + 1, pts.length - 1)];
    const target = x1 > x0 && pos > x0 ? y0 + (Math.min(pos, x1) - x0) * (y1 - y0) / (x1 - x0) + Math.max(0, pos - x1) : y0 + (pos - x0);
    b.scrollTop = target - b.clientHeight * 0.3;
  };
  const onScroll = (side: "old" | "new") => { if (driver.current === side) follow(side); };
  const take = (side: "old" | "new") => () => { driver.current = side; };

  const jump = (c: Change) => {
    setSel(c.id);
    driver.current = null;
    for (const side of ["old", "new"] as const) {
      const [p, , y] = c[side][0], col = cols[side].current;
      if (col && els.current[side][p]) col.scrollTo({ top: abs(side, p, y) - col.clientHeight * 0.3, behavior: "smooth" });
    }
  };
  const step = (d: number) => {
    if (!res?.changes.length) return;
    const k = sel === null ? (d > 0 ? 0 : res.changes.length - 1) : Math.min(res.changes.length - 1, Math.max(0, res.changes.findIndex(c => c.id === sel) + d));
    jump(res.changes[k]);
  };
  useEffect(() => {
    if (!active || !res) return;
    const key = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement)?.closest?.("input,textarea,[contenteditable]")) return;
      if (e.key === "ArrowDown" && e.altKey || e.key === "]") { e.preventDefault(); step(1); }
      if (e.key === "ArrowUp" && e.altKey || e.key === "[") { e.preventDefault(); step(-1); }
    };
    window.addEventListener("keydown", key); return () => window.removeEventListener("keydown", key);
  });
  // the selected change stays in view in the list
  const listEl = useRef<HTMLDivElement>(null);
  // and keeps the keyboard focus when the focus is in the list
  useLayoutEffect(() => {
    const on = listEl.current?.querySelector<HTMLElement>(".chg.on");
    on?.scrollIntoView({ block: "nearest" });
    if (on && listEl.current?.contains(document.activeElement) && document.activeElement !== on) on.focus({ preventScroll: true });
  }, [sel]);

  // reading time, as in the viewer: the page in the middle of each column, every 10 seconds
  const loaded = useRef({ old: new Set<number>(), new: new Set<number>() });
  const onLoadedOld = useCallback((k: number) => { loaded.current.old.add(k); setShown(v => v.old ? v : { ...v, old: true }); }, []);
  const onLoadedNew = useCallback((k: number) => { loaded.current.new.add(k); setShown(v => v.new ? v : { ...v, new: true }); }, []);
  const onUpdated = useCallback(() => setStale(true), []);
  useEffect(() => {
    if (!res || !active) return;
    const t = setInterval(() => {
      if (document.hidden) return;
      for (const side of ["old", "new"] as const) {
        const col = cols[side].current; if (!col) continue;
        const mid = col.scrollTop + col.clientHeight * 0.4;
        let p = 1;
        for (let k = 1; k <= res[side].pages; k++) if ((els.current[side][k]?.offsetTop ?? Infinity) <= mid) p = k;
        if (loaded.current[side].has(p)) api.post(`/sessions/${res[side].session_id}/pages/${p}/seen`, { seconds: 10 }).catch(() => {});
      }
    }, 10000);
    return () => clearInterval(t);
  }, [res, active]);    // eslint-disable-line

  const vs = list?.versions || [];
  const vname = (v: number) => `Version ${v}`;
  const vsub = (v: Version) => [fmtDate(v.created_at), v.is_current ? "current" : "", staff && v.by_name ? v.by_name : ""].filter(Boolean).join(" · ");
  const picker = (which: "old" | "new") => {
    const cur = pick![which], other = pick![which === "old" ? "new" : "old"];
    const items = vs.filter(v => which === "old" ? v.version < other : v.version > other)
      .map(v => ({ label: vname(v.version), sub: vsub(v), check: v.version === cur, fn: () => setPick(p => ({ ...p!, [which]: v.version })) }));
    if (items.length < 2 && items[0]?.check) return <span className="cmpv1">{vname(cur)}</span>;      // nothing else to pick
    return <MenuButton className="btn sm ghost cmpv" label={`${which === "old" ? "Earlier" : "Later"} version, ${cur}`} items={items}>
      <span>{vname(cur)}</span><I n="down" s /></MenuButton>;
  };

  if (error) return <div className="pagew"><Empty title="These versions cannot be compared">{error}</Empty></div>;
  if (list?.sheet) return <div className="pagew"><Empty title="Spreadsheets cannot be compared yet">
    They are shown as sheets, and comparing them cell by cell is not built.</Empty></div>;
  if (list && vs.length < 2) return <div className="pagew"><Empty title="Nothing to compare">
    {staff ? "This file has only one version." : !list.room_allows ? "Comparing versions is not turned on in this room."
      : "You can compare the current version with earlier versions you have opened. You have not opened an earlier version of this file."}</Empty></div>;
  if (!res || !pick) return <div className="pagew"><span className="spin" /> {pick ? `Comparing version ${pick.old} with version ${pick.new}` : `Opening ${doc.name}`}</div>;

  const current = res.changes.find(c => c.id === sel) || null;
  const pos = current ? res.changes.indexOf(current) + 1 : 0;
  const total = res.changes.length;
  const codes = [res.old.code, res.new.code].map(c => `${c.slice(0, 4)}-${c.slice(4)}`);
  const preparing = (res.old.copy_status !== "ready" && !shown.old) || (res.new.copy_status !== "ready" && !shown.new);
  const summary = [["replace", "replaced"], ["insert", "added"], ["delete", "removed"], ["move", "moved"]]
    .filter(([k]) => res.counts[k]).map(([k, l]) => `${res.counts[k]} ${l}`).join(" · ");
  const empty = (side: 0 | 1) => res.empty[side].length ? `Page${res.empty[side].length === 1 ? "" : "s"} ${res.empty[side].join(", ")} of version ${side ? res.new_version : res.old_version} ${res.empty[side].length === 1 ? "has" : "have"} no text and ${res.empty[side].length === 1 ? "is" : "are"} not compared.` : "";

  const column = (side: "old" | "new") => {
    const s = res[side];
    return <div className="cmpcol" key={side}>
      <div className="cmphd"><b>{vname(side === "old" ? res.old_version : res.new_version)}</b>
        <span className="mute">{side === "old" ? "Earlier · removed words struck through" : "Later · added words underlined"}</span></div>
      <div className="rpages cmppages" ref={cols[side]} onScroll={() => onScroll(side)} onWheel={take(side)} onPointerDown={take(side)} onKeyDown={take(side)} onTouchStart={take(side)} tabIndex={0}>
        {Array.from({ length: s.pages }, (_, k) => k + 1).map(k => <Page key={`${s.session_id}:${k}`} fileId={fileId} sid={s.session_id} n={k} width={width} W={fetchW}
          root={roots[side]} onLoaded={side === "old" ? onLoadedOld : onLoadedNew} onUpdated={onUpdated} register={side === "old" ? regOld : regNew}
          boxes={[]} drawing={false} onMark={() => {}} onRemove={() => {}} base="/api/compare/sessions">
          {res.changes.map(c => c[side].filter(b => b[0] === k).map((b, j) => {
            const here = c[`${side}_here` as "old_here" | "new_here"];
            return <button key={`${c.id}:${j}`} className={"chit" + (here ? "" : " caret") + (sel === c.id ? " on" : "")} aria-label={`${KIND[c.kind]}, ${detail(c)}`}
              style={{ left: `${b[1] * 100}%`, top: `${b[2] * 100}%`, width: here ? `${(b[3] - b[1]) * 100}%` : undefined, height: `${(b[4] - b[2]) * 100}%` }}
              onClick={() => jump(c)} />;
          }))}
        </Page>)}
      </div>
    </div>;
  };

  return <div className="vw cmp">
    <div className="vbar">
      <MidName className="ttl" name={doc.name} /><span className="vsep" />
      <span className="mute lb">Compare</span>
      {picker("old")}<I n="chev" s />{picker("new")}<span className="vsep" />
      <MenuButton className="btn sm ghost zm" label={`Zoom, ${zoom === "fit" ? "Fit width" : `${zoom}%`}`} items={[
        { label: "Fit width", check: zoom === "fit", fn: () => setZoom("fit") }, "-", ...ZOOMS.map(z => ({ label: `${z}%`, check: zoom === z, fn: () => setZoom(z) }))]}>
        <span className="num">{zoom === "fit" ? "Fit width" : `${zoom}%`}</span><I n="down" s /></MenuButton>
      <span className="grow" />
      <button className="pill" onClick={() => setAbout(true)} title="What this means"><I n="lock" s /><span className="lb">Marked to you</span></button>
    </div>
    {stale && <div className="vban"><I n="alert" /><span className="grow">This comparison was drawn by an earlier version of the app. Open it again to keep reading.</span>
      <button className="btn sm dark" onClick={() => setPick(p => ({ ...p! }))}>Open again</button></div>}
    <div className="vbody">
      <div className="cmpbody" ref={body}>{column("old")}{column("new")}</div>
      <aside className="cmplist" aria-label="Changes">
        <div className="cmplh">
          <div className="cmplt"><span className="h2">{total ? `${total} ${total === 1 ? "change" : "changes"}` : "No changes"}</span><span className="grow" />
            <button className="btn sm ic ghost" disabled={!total} onClick={() => step(-1)} aria-label="Previous change" title="Previous change  [ "><I n="up" /></button>
            <button className="btn sm ic ghost" disabled={!total} onClick={() => step(1)} aria-label="Next change" title="Next change  ] "><I n="down" /></button></div>
          {total > 0 && <div className="cmpsum">{summary}</div>}
          <div className="ckey"><span><u>added</u></span><span><s>removed</s></span><span><u className="dbl">moved</u></span></div>
        </div>
        <div className="cmpitems" ref={listEl} role="listbox" aria-label="Changes" tabIndex={0}
          onKeyDown={e => { if (e.key === "ArrowDown") { e.preventDefault(); step(1); } if (e.key === "ArrowUp") { e.preventDefault(); step(-1); } }}>
          {!total && <div className="mute" style={{ padding: "4px 16px" }}>The words of these two versions are the same. Layout and pictures are not compared.</div>}
          {res.changes.map(c => <button key={c.id} role="option" aria-selected={sel === c.id} className={"chg" + (sel === c.id ? " on" : "")} onClick={() => jump(c)}>
            <span className={"cgl " + c.kind} aria-hidden="true">{c.kind === "insert" ? <u>ab</u> : c.kind === "delete" ? <s>ab</s> : c.kind === "move" ? <u className="dbl">ab</u> : <><s>a</s><u>b</u></>}</span>
            <span className="t"><span className="k">{KIND[c.kind]}</span><small>{detail(c)}</small></span>
            <span className="pg num">p. {c.new_here ? c.new[0][0] : c.old[0][0]}</span>
          </button>)}
          {(empty(0) || empty(1)) && <div className="note" style={{ margin: 12 }}>{[empty(0), empty(1)].filter(Boolean).join(" ")}</div>}
        </div>
      </aside>
    </div>
    <div className="vfoot">{total > 0 && <span>{pos ? `Change ${pos} of ${total}` : `${total} ${total === 1 ? "change" : "changes"}`}</span>}
      {preparing && <span className="mute">· Your copies of these versions are being prepared. Pages appear as they are ready.</span>}
      <span className="grow" /><span className="mono">{me.account.email} · views {codes[0]}, {codes[1]}</span></div>
    {about && <Modal title="About this view" onClose={() => setAbout(false)} footer={<><span className="grow" /><button className="btn dark" onClick={() => setAbout(false)}>Got it</button></>}>
      <p style={{ margin: "0 0 10px" }}>You are signed in as <b>{me.account.name}</b> ({me.account.email}).</p>
      <div className="chk"><I n="check" /><span>Both versions are your own marked copies.<small>Your email and the codes <span className="mono">{codes[0]}</span> and <span className="mono">{codes[1]}</span> are printed faintly across every page, as in the viewer, with a second mark you cannot see.</small></span></div>
      <div className="chk"><I n="check" /><span>Words are compared, not layout.<small>A change of font, spacing or a picture is not listed. Scanned pages have no words to compare yet.</small></span></div>
      <div className="chk"><I n="check" /><span>Surge can see that you compared these versions and which pages you opened.<small>Each page request is logged with your network address and browser, as any website does.</small></span></div>
    </Modal>}
  </div>;
}

/** Spreadsheets are shown as sheets (SheetView), which are not compared yet: no Compare for them.
 *  The same kinds as backend sheet_api.SHEET_KINDS; the API refuses them too. */
export { SHEET_KINDS, comparable, openCompare } from "./links";
