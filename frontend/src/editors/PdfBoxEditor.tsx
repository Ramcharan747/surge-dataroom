// The PDF box editor (package T, docs/DECISIONS.md "PDF box editor"; design: Figma page "PDF box editor",
// prototype design/prototypes/pdf-box-editor.html). The page images come from the server and the text is
// laid out as boxes over them: select a box, type in it, change its font, size, bold, italic and alignment,
// move it, resize it (the text reflows inside the new width), undo, and save as a new version.
//
// The browser never gets the PDF or a font file: only page images (WebP) and block maps (where each box
// is and its text), from backend/dataroom/pdfedit_api.py. The browser holds the list of operations
// (format 1 of BOXEDIT_API.md); every preview and the save send the whole list, so undo is dropping the
// last one. While the server draws the new page, the box shows the typed text at once, so typing and
// dragging never wait for the network.
import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { EditorProps } from "../Editor";
import { api, ApiError } from "../api";
import {
  Act, ActionBar, I, MenuBtn, menuRows, PhoneMenu, Sheet, ShortcutsSheet, StayToast, useEscape, usePageKeys, usePhone, useToast,
} from "../ui";
import "./boxeditor.css";

// ------------------------------------------------------------------ the engine's shapes (BOXEDIT_API.md v1)
type Run = { text: string; font: string; size: number; color: number[] };
type Font = { ref: string; name: string; family: string; bold: boolean; italic: boolean; usable: boolean;
  match: { font: string; family: string; style: string; how: string; score: number; notice: string | null } };
type Block = { id: string; page: number; kind: string; box: number[]; view: number[]; text: string; runs: Run[]; size: number;
  pitch: number | null; align: Align; mode: "inplace" | "cover"; why: string | null; lines?: any[] };
type BlockMap = { page: number; size: number[]; crop: number[]; rotation: number; fonts: Font[]; blocks: Block[]; skipped?: { rotated: number; in_forms: number } };
type Align = "left" | "center" | "right" | "justify";
type Op = { op: "set"; block: string; text?: string; runs?: Run[]; box?: number[]; align?: Align }
  | { op: "delete"; block: string }
  | { op: "insert"; page: number; id: string; box: number[]; runs: Run[]; align?: Align };
type Report = { block: string; page: number; action: string; mode: string; lines: number; overflow: boolean; notice: string | null };
type Session = { file: string; version: number; base_version: number; pages: number; engine: string; ops: Op[]; name: string;
  sizes: number[][]; blocks: Record<string, BlockMap> };
type Preview = { key: string; image: string; blocks: BlockMap; report: Report[] };
type Step = { ops: Op[]; label: string };
type LibFont = { id: string; family: string; styles: string[]; class: string; files?: Record<string, string> };

const SIZES = [8, 9, 10, 10.5, 11, 12, 14, 16, 18, 20, 24, 28, 36];
const ALIGNS: [Align, string][] = [["left", "Align left"], ["center", "Centre"], ["right", "Align right"], ["justify", "Justify"]];
const opPage = (o: Op, inserts: Map<string, number>) => o.op === "insert" ? o.page : o.block.startsWith("new:") ? inserts.get(o.block) ?? 0 : parseInt(o.block, 10);
const kindWord = (b: Block) => b.kind === "cell" ? "table cell" : b.kind === "heading" || (b.kind === "line" && b.size >= 13) ? "heading" : "paragraph";
const once = (k: string) => { try { if (localStorage.getItem(k)) return false; localStorage.setItem(k, "1"); } catch { /* private mode: show it */ } return true; };
const libStyle = (id: string, bold: boolean, italic: boolean) => {
  // "lib:Carlito:Carlito-Regular.ttf" -> the same family's Bold, Italic or BoldItalic file. A library entry's
  // own `files` map (when the engine gives one) is used first; this is the fallback by file name.
  const style = bold && italic ? "BoldItalic" : bold ? "Bold" : italic ? "Italic" : "Regular";
  return id.replace(/-(Regular|Bold|Italic|BoldItalic|Oblique|BoldOblique)(\.[a-z]+)$/i, `-${style}$2`);
};
const isBold = (id: string, fonts: Font[]) => { const f = fonts.find(x => x.ref === id); return f ? f.bold : /Bold/.test(id); };
const isItalic = (id: string, fonts: Font[]) => { const f = fonts.find(x => x.ref === id); return f ? f.italic : /Italic|Oblique/.test(id); };
const famOf = (id: string, fonts: Font[]) => { const f = fonts.find(x => x.ref === id); return f ? f.match.family : id.split(":")[1] || "sans-serif"; };
const cssFamily = (fam: string) => `"${fam}", ${/serif|caladea|tinos|times|georgia/i.test(fam) && !/sans/i.test(fam) ? "serif" : /mono|courier|cousine/i.test(fam) ? "monospace" : "sans-serif"}`;
const rgb = (c?: number[]) => c ? `rgb(${c[0]},${c[1]},${c[2]})` : "#000";

/** Prepared while the pointer rests on Edit (links.ts warmEdit for a PDF): the editor's code, the open
 *  answer and the server-side decrypt and page 1 map. Taken once within 15 s. */
const opened = new Map<string, { at: number; p: Promise<any> }>();
export function warmBoxEdit(fileId: string, noEngine?: () => void) {
  const had = opened.get(fileId);
  if (had && had.at > Date.now() - 15000) return;
  const p = api.get(`/files/${fileId}/boxedit`);
  p.catch(e => { if (e instanceof ApiError && e.status === 503) noEngine?.(); });
  opened.set(fileId, { at: Date.now(), p });
}
function openSession(fileId: string): Promise<Session> {
  const hit = opened.get(fileId);
  opened.delete(fileId);
  return hit && hit.at > Date.now() - 15000 ? hit.p : api.get(`/files/${fileId}/boxedit`);
}

/** POST that keeps the engine's refusal (detail {code, message}) readable: the message is what the person sees. */
async function send(path: string, body: any): Promise<any> {
  const res = await fetch("/api" + path, { method: "POST", credentials: "same-origin",
    headers: { "x-requested-with": "dataroom", "content-type": "application/json" }, body: JSON.stringify(body) });
  const data = res.headers.get("content-type")?.includes("json") ? await res.json() : null;
  if (res.status === 401) window.dispatchEvent(new Event("vdr:signedout"));
  if (!res.ok) {
    const d = data?.detail;
    const e = new ApiError(res.status, typeof d === "string" ? d : d?.message || "Something went wrong") as ApiError & { code?: string };
    e.code = d?.code;
    throw e;
  }
  return data;
}

/** Applies what the browser already knows (boxes, text, alignment, deletes) to a block map, so a moved or
 *  typed box shows at once while the server draws the page. The server's preview replaces it. */
function optimistic(map: BlockMap, ops: Op[]): BlockMap {
  const blocks = map.blocks.map(b => ({ ...b }));
  const [pw, ph] = [map.size[0], map.size[1]];
  const crop = map.crop?.length === 4 ? map.crop : [0, 0, pw, ph];
  const toView = (bx: number[]) => [(bx[0] - crop[0]) / (crop[2] - crop[0]), 1 - (bx[3] - crop[1]) / (crop[3] - crop[1]), (bx[2] - crop[0]) / (crop[2] - crop[0]), 1 - (bx[1] - crop[1]) / (crop[3] - crop[1])];
  for (const o of ops) {
    if (o.op === "insert") { if (o.page === map.page) blocks.push({ id: o.id, page: o.page, kind: "paragraph", box: o.box, view: toView(o.box), text: o.runs.map(r => r.text).join(""), runs: o.runs, size: o.runs[0]?.size || 11, pitch: null, align: o.align || "left", mode: "inplace", why: null }); continue; }
    const i = blocks.findIndex(b => b.id === o.block);
    if (i < 0) continue;
    if (o.op === "delete") { blocks.splice(i, 1); continue; }
    const b = blocks[i];
    if (o.box) { b.box = o.box; b.view = toView(o.box); }
    if (o.align) b.align = o.align;
    if (o.text !== undefined) { b.runs = [{ ...(b.runs[0] || { font: "", size: b.size, color: [0, 0, 0] }), text: o.text }]; b.text = o.text; }
    if (o.runs) { b.runs = o.runs; b.text = o.runs.map(r => r.text).join(""); b.size = o.runs[0]?.size || b.size; }
  }
  return { ...map, blocks };
}

// ------------------------------------------------------------------ the editor
export default function PdfBoxEditor({ fileId, register, onDirty, onUnavailable }: EditorProps & { onUnavailable?: (why: string) => void }) {
  const phone = usePhone();
  const toast = useToast();
  const [s, setS] = useState<Session | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [maps, setMaps] = useState<Record<number, BlockMap>>({});
  const [ops, setOps] = useState<Op[]>([]);
  const [undo, setUndo] = useState<Step[]>([]);
  const [redo, setRedo] = useState<Step[]>([]);
  const [previews, setPreviews] = useState<Record<number, Preview>>({});
  const [sel, setSel] = useState<string | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [showAll, setShowAll] = useState(false);
  const [width, setWidth] = useState(0);
  const [drag, setDrag] = useState<{ id: string; page: number; h: string | null; dx: number; dy: number; sx: number; sy: number; moved: boolean } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [keysOpen, setKeysOpen] = useState(false);
  const [sheet, setSheet] = useState<"text" | "format" | "more" | null>(null);
  const [lib, setLib] = useState<{ document: any[]; library: LibFont[] } | null>(null);
  const desk = useRef<HTMLDivElement>(null);
  const editEl = useRef<HTMLDivElement>(null);
  const seq = useRef<Record<number, number>>({});
  const timing = useRef<Record<string, number>>({});
  const initial = useRef<string>("[]");

  // -------------------------------------------------------------- open
  const load = useCallback(() => {
    const t0 = performance.now();
    openSession(fileId).then((r: Session) => {
      setS(r); setOps(r.ops || []); initial.current = JSON.stringify(r.ops || []); setUndo([]); setRedo([]); setPreviews({}); setSel(null); setEditing(null);
      const m: Record<number, BlockMap> = {};
      for (const [k, v] of Object.entries(r.blocks || {})) m[+k] = v;
      setMaps(m);
      timing.current.open = performance.now() - t0;
      (window as any).__boxTiming = timing.current;
    }).catch(e => {
      if (e instanceof ApiError && (e.status === 503 || e.status === 409)) { onUnavailable?.(e.message); setErr(e.message); }
      else setErr(e instanceof Error ? e.message : "This file could not be opened");
    });
  }, [fileId]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { load(); }, [load]);

  // the fonts for the chooser, once
  useEffect(() => { if (s) api.get(`/files/${fileId}/boxedit/fonts?base=${s.base_version}`).then(setLib).catch(() => {}); }, [s?.base_version]);   // eslint-disable-line react-hooks/exhaustive-deps

  // page width: fit the desk, at most 1000 (desktop) ; phone: the screen less 16 px gutters
  useLayoutEffect(() => {
    const el = desk.current; if (!el) return;
    const fit = () => setWidth(Math.max(240, Math.min(phone ? el.clientWidth - 32 : 1000, el.clientWidth - (phone ? 32 : 48))));
    fit();
    const ro = new ResizeObserver(fit); ro.observe(el); return () => ro.disconnect();
  }, [phone, !!s]);   // eslint-disable-line react-hooks/exhaustive-deps

  // block maps of the pages in view (and the next one), on demand
  const wanted = useRef(new Set<number>());
  const needMap = useCallback((n: number) => {
    if (!s || maps[n] || wanted.current.has(n) || n < 1 || n > s.pages) return;
    wanted.current.add(n);
    api.get(`/files/${fileId}/boxedit/blocks/${n}?base=${s.base_version}`).then((m: BlockMap) => setMaps(x => ({ ...x, [n]: m })))
      .catch(() => wanted.current.delete(n));
  }, [s, maps, fileId]);

  // -------------------------------------------------------------- ops, undo, preview
  const inserts = useMemo(() => new Map(ops.filter(o => o.op === "insert").map(o => [(o as any).id as string, (o as any).page as number])), [ops]);
  const pageOps = useCallback((n: number) => ops.filter(o => opPage(o, inserts) === n), [ops, inserts]);
  const dirty = JSON.stringify(ops) !== initial.current;
  useEffect(() => { onDirty(dirty); }, [dirty]);   // eslint-disable-line react-hooks/exhaustive-deps

  // The newest list, also between a change and the next render (Save pressed while typing).
  const opsRef = useRef<Op[]>(ops); opsRef.current = ops;
  const editingRef = useRef<string | null>(editing); editingRef.current = editing;
  const commit = (op: Op, label: string) => {
    const before = opsRef.current;
    opsRef.current = [...before, op];
    setUndo(u => [...u, { ops: before, label }]); setRedo([]);
    setOps(opsRef.current);
    timing.current.lastCommit = performance.now();
  };
  const doUndo = () => {
    if (editing || !undo.length) return;
    const last = undo[undo.length - 1];
    setRedo(r => [...r, { ops, label: last.label }]); setUndo(u => u.slice(0, -1)); setOps(last.ops);
    toast(`Undone: ${last.label}`, { action: { label: "Redo", fn: () => doRedoRef.current() } });
  };
  const doRedo = () => {
    if (!redo.length) return;
    const nx = redo[redo.length - 1];
    setUndo(u => [...u, { ops, label: nx.label }]); setRedo(r => r.slice(0, -1)); setOps(nx.ops);
  };
  const doRedoRef = useRef(doRedo); doRedoRef.current = doRedo;

  // one preview per page whose operations changed; the newest answer wins
  // Answers are kept by (base, width, page, ops), so undo and redo show an earlier page at once, with no request.
  const asked = useRef<Record<number, string>>({});
  const drawnCache = useRef(new Map<string, Preview>());
  const undoRef = useRef(undo); undoRef.current = undo;
  useEffect(() => {
    if (!s || !width) return;
    const w = Math.min(2600, Math.round(width * (window.devicePixelRatio || 1)));
    const pages = new Set<number>([...Object.keys(previews).map(Number), ...ops.map(o => opPage(o, inserts))]);
    for (const n of pages) {
      if (!n) continue;
      const list = pageOps(n);
      const key = JSON.stringify(list);
      if (!list.length) { if (previews[n]) setPreviews(p => { const q = { ...p }; delete q[n]; return q; }); asked.current[n] = key; continue; }
      if (previews[n]?.key === key) { asked.current[n] = key; continue; }
      const ck = `${s.base_version}|${w}|${n}|${key}`, hit = drawnCache.current.get(ck);
      if (hit) { asked.current[n] = key; seq.current[n] = (seq.current[n] || 0) + 1; setPreviews(p => ({ ...p, [n]: hit })); continue; }
      if (asked.current[n] === key) continue;
      asked.current[n] = key;
      const id = (seq.current[n] = (seq.current[n] || 0) + 1);
      const t0 = performance.now();
      send(`/files/${fileId}/boxedit/preview`, { base_version: s.base_version, page: n, ops: list, w })
        .then((r: any) => {
          if (seq.current[n] !== id) return;
          const img = new Image();
          img.onload = () => {
            if (seq.current[n] !== id) return;
            const pv = { key, image: r.image, blocks: r.blocks, report: r.report };
            (window as any).__boxReport = r.report;
            drawnCache.current.set(ck, pv);
            if (drawnCache.current.size > 40) drawnCache.current.delete(drawnCache.current.keys().next().value!);
            setPreviews(p => ({ ...p, [n]: pv }));
            timing.current.preview = performance.now() - t0;
            if (timing.current.lastCommit) timing.current.commitToPreview = performance.now() - timing.current.lastCommit;
            for (const rep of r.report as Report[]) if (rep.mode === "cover" && rep.action !== "delete") {
              const b0 = maps[n]?.blocks.find(b => b.id === rep.block);
              if (b0 && b0.mode === "inplace" && once(`vdr.boxcover.${fileId}.${rep.block}`)) toast("This box could not be changed in place: its old words are taken out of the file and the new text is set over a cover.");
            }
          };
          img.src = r.image;
        })
        .catch(e => {
          if (seq.current[n] !== id) return;
          asked.current[n] = "";
          toast(e instanceof Error ? e.message : "The page could not be drawn", { bad: true });
          // the change the server refused is taken back, as an undo that leaves no redo
          const u = undoRef.current, last = u[u.length - 1];
          if (last && JSON.stringify(opsRef.current.filter(o => opPage(o, inserts) === n)) === key) { setUndo(u.slice(0, -1)); setOps(last.ops); }
        });
    }
  }, [ops, s, width]);   // eslint-disable-line react-hooks/exhaustive-deps

  // what each page shows: the preview when it matches the ops, else the base map with the ops laid on
  const shown = useCallback((n: number): BlockMap | null => {
    const list = pageOps(n), key = JSON.stringify(list), p = previews[n];
    if (p && p.key === key) return p.blocks;
    const base = maps[n];
    return base ? optimistic(base, list) : null;
  }, [pageOps, previews, maps]);
  const pending = (n: number) => { const list = pageOps(n); return list.length > 0 && previews[n]?.key !== JSON.stringify(list); };

  const pageOf = (id: string | null) => !id ? 0 : id.startsWith("new:") ? inserts.get(id) || 0 : parseInt(id, 10);
  const block = (id: string | null): Block | null => { if (!id) return null; const m = shown(pageOf(id)); return m?.blocks.find(b => b.id === id) || null; };
  const fontsOf = (n: number) => maps[n]?.fonts || [];
  const selB = block(sel);
  const selFonts = fontsOf(pageOf(sel));

  // -------------------------------------------------------------- actions
  const fontNotice = (b: Block) => {
    const fonts = fontsOf(b.page);
    const f = fonts.find(x => x.ref === b.runs[0]?.font);
    if (!f || !s) return;
    const replaced = f.match.family.toLowerCase() !== f.family.toLowerCase();
    if ((!replaced && !f.match.notice) || !once(`vdr.boxfont.${fileId}.${f.family}`)) return;
    setNotice(f.match.notice ? `${f.family} is set in ${f.match.family}, the closest font on the server.`
      : `${f.family} is not on the server, so this ${kindWord(b)} is set in ${f.match.family}, made to the same widths.`);
  };
  const runsWith = (b: Block, fn: (r: Run) => Run): Run[] => b.runs.map(r => fn({ ...r, font: r.font.startsWith("lib:") ? r.font : (selFonts.find(f => f.ref === r.font)?.match.font || r.font) }));
  const setFormat = (label: string, fn: (r: Run) => Run) => { if (!selB) return; commit({ op: "set", block: selB.id, runs: runsWith(selB, fn) }, label); fontNotice(selB); };
  const setAlign = (a: Align) => { if (selB && selB.align !== a) commit({ op: "set", block: selB.id, align: a }, "alignment"); };
  const toggle = (which: "bold" | "italic") => {
    if (editing) { document.execCommand(which); return; }
    if (!selB) return;
    const on = selB.runs.every(r => which === "bold" ? isBold(r.font, selFonts) : isItalic(r.font, selFonts));
    setFormat(which, r => ({ ...r, font: libStyle(r.font, which === "bold" ? !on : isBold(r.font, selFonts), which === "italic" ? !on : isItalic(r.font, selFonts)) }));
  };
  const startEdit = () => { if (!selB) return; if (phone) { setSheet("text"); return; } setEditing(selB.id); };
  const endEdit = () => {
    const id = editingRef.current; if (!id) return;
    const b = block(id), el = editEl.current;
    editingRef.current = null; setEditing(null);
    if (!b || !el) return;
    const runs = domRuns(el, b);
    const text = runs.map(r => r.text).join("");
    const same = JSON.stringify(runs.map(r => [r.text, r.font])) === JSON.stringify(b.runs.map(r => [r.text, libOf(r.font)]));
    if (same) return;
    const plain = runs.every(r => r.font === runs[0].font) && b.runs.length === 1 && runs[0].font === libOf(b.runs[0].font);
    commit(plain ? { op: "set", block: b.id, text } : { op: "set", block: b.id, runs }, `your change to this ${kindWord(b)}`);
    fontNotice(b);
  };
  const endEditRef = useRef(endEdit); endEditRef.current = endEdit;
  const libOf = (font: string) => font.startsWith("lib:") ? font : (selFonts.find(f => f.ref === font)?.match.font || font);
  /** The text in the box being typed in, as runs: each stretch's bold and italic picks that style of the run's font. */
  const domRuns = (el: HTMLElement, b: Block): Run[] => {
    const base = b.runs[0] || { font: "", size: b.size, color: [0, 0, 0], text: "" };
    const baseFont = libOf(base.font);
    const out: Run[] = [];
    const walk = (n: Node, bold: boolean, italic: boolean, src: Run) => {
      if (n.nodeType === Node.TEXT_NODE) {
        const t = n.textContent || ""; if (!t) return;
        const font = libStyle(libOf(src.font) || baseFont, bold, italic);
        const last = out[out.length - 1];
        if (last && last.font === font && last.size === src.size && String(last.color) === String(src.color)) last.text += t;
        else out.push({ text: t, font, size: src.size, color: src.color });
        return;
      }
      if (!(n instanceof HTMLElement)) return;
      if (n.tagName === "BR") { if (out.length) out[out.length - 1].text += "\n"; return; }
      const cs = n.style, i = n.dataset.run !== undefined ? +n.dataset.run : -1;
      const r = i >= 0 ? b.runs[i] || src : src;
      const nb = n.tagName === "B" || n.tagName === "STRONG" || cs.fontWeight === "700" || cs.fontWeight === "bold" ? true : (i >= 0 ? isBold(r.font, selFonts) : bold);
      const ni = n.tagName === "I" || n.tagName === "EM" || cs.fontStyle === "italic" ? true : (i >= 0 ? isItalic(r.font, selFonts) : italic);
      const block = n.tagName === "DIV" && out.length && n !== el;
      if (block) out[out.length - 1].text += "\n";
      n.childNodes.forEach(c => walk(c, cs.fontWeight === "400" ? false : nb, cs.fontStyle === "normal" ? false : ni, r));
    };
    el.childNodes.forEach(c => walk(c, isBold(base.font, selFonts), isItalic(base.font, selFonts), base));
    return out.length ? out : [{ ...base, font: baseFont, text: "" }];
  };
  const del = () => { if (selB) { commit({ op: "delete", block: selB.id }, `the ${kindWord(selB)}`); setSel(null); } };
  const reset = () => { if (!selB) return; const keep = ops.filter(o => !("block" in o) || o.block !== selB.id); setUndo(u => [...u, { ops, label: "the reset" }]); setRedo([]); setOps(keep); };
  const addBox = () => {
    const n = pageOf(sel) || visiblePage(); const m = maps[n]; if (!m) return;
    const [pw, ph] = m.size, f = m.fonts[0]?.match.font || "lib:Carlito:Carlito-Regular.ttf";
    const id = "new:" + Math.random().toString(36).slice(2, 8);
    commit({ op: "insert", page: n, id, box: [pw * 0.15, ph * 0.5, pw * 0.6, ph * 0.5 + 28], runs: [{ text: "New text", font: f, size: 11, color: [0, 0, 0] }], align: "left" }, "the new text box");
    setSel(id); setTimeout(() => phone ? setSheet("text") : setEditing(id), 0);
  };
  const copyText = () => { if (selB) navigator.clipboard?.writeText(selB.text).then(() => toast("Copied")).catch(() => {}); };
  const visiblePage = () => {
    const el = desk.current; if (!el) return 1;
    const pages = [...el.querySelectorAll<HTMLElement>(".bxpage")];
    const mid = el.getBoundingClientRect().top + el.clientHeight / 2;
    return +(pages.find(p => { const r = p.getBoundingClientRect(); return r.top <= mid && r.bottom >= mid; })?.dataset.page || 1);
  };
  const overflowOf = (b: Block) => {
    const n = b.page, p = previews[n];
    const rp = p && p.key === JSON.stringify(pageOps(n)) ? p.report.find(r => r.block === b.id) : null;
    if (!rp?.overflow) return 0;
    const fit = Math.max(1, Math.floor((b.box[3] - b.box[1]) / (b.pitch || b.size * 1.2) + 0.25));
    return Math.max(1, rp.lines - fit);
  };
  const changed = !!selB && ops.some(o => "block" in o && o.block === selB.id);

  // -------------------------------------------------------------- keys (the kit binds ⌫, ⇧B, "." and "?"; the rest here)
  const order = useMemo(() => { const out: string[] = []; for (let n = 1; n <= (s?.pages || 0); n++) { const m = shown(n); if (m) out.push(...m.blocks.map(b => b.id)); } return out; }, [s, shown]);
  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      if (!desk.current || !desk.current.getClientRects().length || document.querySelector('[aria-modal="true"],.amenu')) return;
      const mod = e.metaKey || e.ctrlKey;
      if (editing) {
        if (e.key === "Escape") { e.preventDefault(); endEdit(); }
        else if (mod && (e.key === "b" || e.key === "i")) { e.preventDefault(); document.execCommand(e.key === "b" ? "bold" : "italic"); }
        else if (mod && e.key === "s") { e.preventDefault(); endEdit(); setTimeout(() => (desk.current?.closest(".ed")?.querySelector(".edbar .btn.dark") as HTMLElement | null)?.click(), 0); }
        return;
      }
      if ((e.target as HTMLElement)?.closest?.("input,textarea,select,[contenteditable=true]")) return;
      if (mod && e.key === "s") { e.preventDefault(); (desk.current.closest(".ed")?.querySelector(".edbar .btn.dark") as HTMLElement | null)?.click(); return; }
      if (mod && e.key.toLowerCase() === "z") { e.preventDefault(); e.shiftKey ? doRedo() : doUndo(); return; }
      if (mod && (e.key === "b" || e.key === "i")) { e.preventDefault(); toggle(e.key === "b" ? "bold" : "italic"); return; }
      if (e.key === "Tab" && order.length && !mod) {
        e.preventDefault(); const i = order.indexOf(sel || ""); const nx = order[(i + (e.shiftKey ? -1 : 1) + order.length) % order.length];
        setSel(nx); document.querySelector(`[data-box="${nx}"]`)?.scrollIntoView({ block: "nearest" }); return;
      }
      if (e.key === "Enter" && selB) { e.preventDefault(); startEdit(); return; }
      const mv = ({ ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1] } as Record<string, number[]>)[e.key];
      if (mv && selB && !mod) {
        e.preventDefault(); const k = e.shiftKey ? 10 : 1; const [l, b, r, t] = selB.box;
        commit({ op: "set", block: selB.id, box: [l + mv[0] * k, b + mv[1] * k, r + mv[0] * k, t + mv[1] * k] }, "the move");
      }
    };
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  });
  useEscape(!!sel && !editing, () => setSel(null), "selection", desk);
  usePageKeys({ active: () => !!desk.current?.getClientRects().length, help: () => setKeysOpen(true) });

  // -------------------------------------------------------------- pointer: select, move, resize
  const scaleOf = (n: number) => { const m = maps[n] || shown(n); return m ? width / m.size[0] : 1; };
  const onDown = (e: React.PointerEvent, b: Block, h: string | null) => {
    if (editing === b.id) return;
    if (editing) endEdit();
    e.stopPropagation();
    if (sel !== b.id) { setSel(b.id); timing.current.selected = performance.now(); }
    if (e.button !== 0) return;
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    setDrag({ id: b.id, page: b.page, h, dx: 0, dy: 0, sx: e.clientX, sy: e.clientY, moved: false });
  };
  const onMove = (e: React.PointerEvent) => {
    if (!drag) return;
    const dx = e.clientX - drag.sx, dy = e.clientY - drag.sy;
    if (!drag.moved && Math.hypot(dx, dy) < 4) return;
    setDrag({ ...drag, dx, dy, moved: true });
  };
  const dragged = (b: Block, d: NonNullable<typeof drag>): number[] => {
    const k = scaleOf(b.page), ddx = d.dx / k, ddy = -d.dy / k;
    let [l, bo, r, t] = b.box;
    if (!d.h) return [l + ddx, bo + ddy, r + ddx, t + ddy];
    if (d.h.includes("e")) r = Math.max(l + 12, r + ddx);
    if (d.h.includes("w")) l = Math.min(r - 12, l + ddx);
    if (d.h.includes("n")) t = Math.max(bo + 6, t + ddy);
    if (d.h.includes("s")) bo = Math.min(t - 6, bo + ddy);
    return [l, bo, r, t];
  };
  const dragRef = useRef(drag); dragRef.current = drag;
  const onUp = (e: React.PointerEvent) => {
    e.stopPropagation();
    const drag = dragRef.current;
    if (!drag) return;
    dragRef.current = null;
    const b = block(drag.id);
    if (drag.moved && b) commit({ op: "set", block: b.id, box: dragged(b, drag).map(v => Math.round(v * 100) / 100) }, drag.h ? "the resize" : "the move");
    setDrag(null);
  };

  // -------------------------------------------------------------- saving (the editor bar's Save as new version)
  useEffect(() => register({
    save: async (note) => {
      endEdit();
      const list = opsRef.current;
      if (!s || JSON.stringify(list) === initial.current) return null;
      const t0 = performance.now();
      const r = await send(`/files/${fileId}/boxedit/save`, { base_version: s.base_version, version: s.version, ops: list, note });
      timing.current.save = performance.now() - t0;
      (window as any).__boxSaved = r.report;
      // A box the engine could only cover: its area was redacted first (old words gone from the file), said once, at the save.
      const covered = new Set((r.report as Report[] || []).filter(x => x.mode === "cover").map(x => x.block)).size;
      if (covered) setNotice(`${covered === 1 ? "One box was" : `${covered} boxes were`} covered, not changed in place: the old words were taken out of the file first, and anything else under the cover with them.`);
      load();
      return r.version as number;
    },
  }));

  if (err) return <div className="bxempty"><b>The box editor cannot open this file</b><span>{err}</span></div>;
  if (!s) return <div className="bxempty"><span className="spin" /></div>;

  // -------------------------------------------------------------- the text bar
  const run0 = selB?.runs[0];
  const fontName = run0 ? (selFonts.find(f => f.ref === run0.font)?.family || famOf(run0.font, selFonts)) : "Font";
  const shownAs = run0 ? famOf(libOf(run0.font), selFonts) : "";
  const allBold = !!selB && selB.runs.every(r => isBold(r.font, selFonts));
  const allItalic = !!selB && selB.runs.every(r => isItalic(r.font, selFonts));
  const docFonts: Act[] = (lib?.document || []).filter((f: any) => f.usable !== false).reduce((a: any[], f: any) => a.some(x => x.family === f.family) ? a : [...a, f], [])
    .map((f: any) => ({ label: f.family, icon: undefined, check: fontName === f.family, radio: true,
      run: () => setFormat("the font", r => ({ ...r, font: libStyle(f.match.font, isBold(r.font, selFonts), isItalic(r.font, selFonts)) })) }));
  const libFonts: Act[] = (lib?.library || []).map(f => ({ label: f.family, group: "view" as const, check: shownAs === f.family && !docFonts.some(d => d.check), radio: true,
    run: () => setFormat("the font", r => { const st = (isBold(r.font, selFonts) ? "Bold" : "") + (isItalic(r.font, selFonts) ? "Italic" : "") || "Regular"; return { ...r, font: f.files?.[st] || libStyle(f.id, isBold(r.font, selFonts), isItalic(r.font, selFonts)) }; }) }));
  const fontRows = [{ head: "In this document" }, ...docFonts, ...(libFonts.length ? ["-" as const, { head: "Library" }, ...libFonts] : [])];
  const sizeRows = menuRows(SIZES.map(n => ({ label: String(n), check: !!run0 && Math.abs(run0.size - n) < 0.05, radio: true, run: () => setFormat("the size", r => ({ ...r, size: n })) })));
  const off = !selB || !!editing && false;
  const status = !selB ? (() => { const sk = maps[visiblePage()]?.skipped; const n = (sk?.rotated || 0) + (sk?.in_forms || 0); return n ? `${n} piece${n > 1 ? "s" : ""} of text on this page cannot be edited (turned, or inside a drawing)` : "Click a box to select it · Tab moves between boxes"; })()
    : editing ? "Editing · Esc when done"
      : overflowOf(selB) ? `Text runs ${overflowOf(selB)} line${overflowOf(selB) > 1 ? "s" : ""} below the box · drag its bottom edge down or make it wider`
      : selB.mode === "cover" ? `${selB.why || "Cannot be changed in place"}: an edit takes the old words out of the file and covers the area`
        : `Page ${selB.page} · ${kindWord(selB)[0].toUpperCase() + kindWord(selB).slice(1)}${selB.lines?.length ? `, ${selB.lines.length} line${selB.lines.length > 1 ? "s" : ""}` : ""}${shownAs && shownAs !== fontName ? ` · set in ${shownAs}` : ""}`;
  const tools: Act[] = [
    { label: "Edit text", icon: "edit", run: startEdit, off: !selB },
    { label: "Add a text box", icon: "plus", run: addBox },
    { label: "Reset this box", icon: "history", run: reset, off: !selB ? true : !changed ? "No changes yet" : false },
    { label: "Delete text", icon: "trash", keys: "⌫", run: del, off: !selB },
    { label: showAll ? "Hide all boxes" : "Show all boxes", icon: "grid", group: "view", keys: "⇧B", run: () => setShowAll(v => !v) },
    { label: "Copy text", icon: "copy", group: "out", run: copyText, off: !selB },
    { label: "Keyboard shortcuts", icon: "info", group: "out", run: () => setKeysOpen(true) },
  ];
  const bar = <ActionBar className="bxbar" menuLabel="Tools" menu={tools}
    scope={<div className="bxfmt" aria-label="Text">
      <MenuBtn b={{ label: fontName, title: shownAs && shownAs !== fontName ? `${fontName}, shown as ${shownAs}` : "Font", disabled: off }} rows={fontRows} className="bxfont" />
      <MenuBtn b={{ label: run0 ? String(Math.round(run0.size * 10) / 10) : "Size", title: "Size", disabled: off }} rows={sizeRows} className="bxsize" />
      <span className="pbsep" aria-hidden="true" />
      <button type="button" className={"abtn ab-tg bxb" + (allBold ? " on" : "")} aria-pressed={allBold} aria-label="Bold" title="Bold (⌘B)" disabled={off} onMouseDown={e => e.preventDefault()} onClick={() => toggle("bold")}>B</button>
      <button type="button" className={"abtn ab-tg bxi" + (allItalic ? " on" : "")} aria-pressed={allItalic} aria-label="Italic" title="Italic (⌘I)" disabled={off} onMouseDown={e => e.preventDefault()} onClick={() => toggle("italic")}>I</button>
      <span className="aseg" role="radiogroup" aria-label="Alignment">{ALIGNS.map(([a, l]) =>
        <button key={a} type="button" role="radio" aria-checked={selB?.align === a} aria-label={l} title={l} disabled={off} className={selB?.align === a ? "on" : ""} onClick={() => setAlign(a)}><AlignIcon a={a} /></button>)}</span>
      <span className="pbsep" aria-hidden="true" />
      <button type="button" className="abtn ab-ic" aria-label="Undo" title="Undo (⌘Z)" disabled={!undo.length || !!editing} onClick={doUndo}><UndoIcon /></button>
      <button type="button" className="abtn ab-ic" aria-label="Redo" title="Redo (⇧⌘Z)" disabled={!redo.length || !!editing} onClick={doRedo}><UndoIcon redo /></button>
      <span className="pbsep" aria-hidden="true" />
      <span className="bxstatus" aria-live="polite" title={status}>{status}</span>
    </div>}
    toggles={<button type="button" className={"abtn ab-tg" + (showAll ? " on" : "")} aria-pressed={showAll} aria-label="Show all boxes" title="Show all boxes (⇧B)" onClick={() => setShowAll(v => !v)}><I n="grid" /></button>} />;

  // -------------------------------------------------------------- the pages
  const pages = Array.from({ length: s.pages }, (_, i) => i + 1);
  return <div className={"bx" + (phone ? " ph" : "")}>
    {!phone && bar}
    <div className="bxdesk" ref={desk} onPointerDown={() => { if (editing) endEdit(); else setSel(null); }}>
      {width > 0 && pages.map(n => {
        const size = s.sizes[n - 1] || [612, 792], h = Math.round(width * size[1] / size[0]);
        const map = shown(n), p = previews[n], list = pageOps(n);
        const src = list.length && p ? p.image : `/api/files/${fileId}/boxedit/page/${n}?base=${s.base_version}&w=${Math.min(2600, Math.round(width * (window.devicePixelRatio || 1)))}`;
        const busy = pending(n);
        return <PageView key={n} n={n} w={width} h={h} src={src} onSeen={() => { needMap(n); needMap(n + 1); }}>
          {map?.blocks.map(b => {
            const d = drag?.id === b.id && drag.moved ? drag : null;
            const bx = d ? dragged(b, d) : b.box;
            const v = d ? toViewBox(map, bx) : b.view;
            // text longer than its box is set below it (BOXEDIT_API "overflow"): the box drawn here reaches the last line
            const rp = !d && p && p.key === JSON.stringify(list) ? p.report.find(r => r.block === b.id) : null;
            const need = rp?.overflow ? rp.lines * (b.pitch || b.size * 1.2) * h / map.size[1] : 0;
            const st: React.CSSProperties = { left: v[0] * width, top: v[1] * h, width: (v[2] - v[0]) * width, height: Math.max((v[3] - v[1]) * h, need) };
            const k = width / map.size[0];
            const typed = busy && list.some(o => "block" in o && o.block === b.id && ((o as any).text !== undefined || (o as any).runs)) || b.id.startsWith("new:") && !p;
            const moved = busy && !typed && list.some(o => "block" in o && o.block === b.id && (o as any).box);
            return <div key={b.id} data-box={b.id} role="button" tabIndex={-1} aria-label={b.text.slice(0, 400)} aria-pressed={sel === b.id}
              className={"bxbox" + (sel === b.id ? " sel" : "") + (editing === b.id ? " ed" : "") + (b.mode === "cover" ? " cov" : "") + (need ? " over" : "") + (showAll ? " all" : "") + (d ? " drag" : "")}
              style={st} onPointerDown={e => onDown(e, b, null)} onPointerMove={onMove} onPointerUp={onUp} onPointerCancel={() => setDrag(null)}
              onDoubleClick={() => { setSel(b.id); if (phone) setSheet("text"); else setEditing(b.id); }}>
              {(typed || moved || editing === b.id) && <TextLayer b={b} k={k} fonts={map.fonts} edit={editing === b.id} elRef={editEl}
                onBlur={() => setTimeout(() => { if (!editEl.current?.contains(document.activeElement) && !document.querySelector(".amenu")) endEditRef.current(); }, 0)} />}
              {sel === b.id && editing !== b.id && ["nw", "n", "ne", "e", "se", "s", "sw", "w"].map(hh =>
                <span key={hh} className={"bxh " + hh} onPointerDown={e => onDown(e, b, hh)} onPointerMove={e => { e.stopPropagation(); onMove(e); }} onPointerUp={onUp} />)}
              {d && <span className="bxtip">{Math.round(bx[2] - bx[0])} × {Math.round(bx[3] - bx[1])} pt</span>}
            </div>;
          })}
          {drag?.moved && drag.page === n && (() => { const b = block(drag.id); if (!b) return null; const v = b.view;
            return <div className="bxghost" style={{ left: v[0] * width, top: v[1] * h, width: (v[2] - v[0]) * width, height: (v[3] - v[1]) * h }} />; })()}
        </PageView>;
      })}
    </div>
    {phone && <div className="bxptools" role="toolbar" aria-label="Edit">
      <button type="button" aria-label="Edit text" disabled={!selB} onClick={startEdit}><I n="edit" /></button>
      <button type="button" aria-label="Format" disabled={!selB} onClick={() => setSheet("format")}>Aa</button>
      <button type="button" aria-label="Undo" disabled={!undo.length} onClick={doUndo}><UndoIcon /></button>
      <button type="button" aria-label="More" onClick={() => setSheet("more")}><I n="more" /></button>
    </div>}
    {sheet === "text" && selB && <TextSheet b={selB} note={shownAs && shownAs !== fontName ? `Set in ${shownAs}, made to the widths of ${fontName}` : ""}
      onClose={() => setSheet(null)} onDone={t => { if (t !== selB.text) { commit({ op: "set", block: selB.id, text: t }, `your change to this ${kindWord(selB)}`); fontNotice(selB); } }} />}
    {sheet === "format" && selB && <FormatSheet b={selB} fontName={fontName} shownAs={shownAs} bold={allBold} italic={allItalic} onClose={() => setSheet(null)}
      onDone={f => {
        if (f.size !== run0?.size || f.bold !== allBold || f.italic !== allItalic) setFormat("the format", r => ({ ...r, size: f.size, font: libStyle(libOf(r.font), f.bold, f.italic) }));
        if (f.align !== selB.align) setAlign(f.align);
      }} />}
    {sheet === "more" && <PhoneMenu rows={menuRows(tools.filter(t => t.label !== "Keyboard shortcuts"))} title={selB ? "Selected box" : s.name} onClose={() => setSheet(null)} />}
    {notice && <StayToast msg={notice} action={!phone ? { label: "Choose font", run: () => (document.querySelector(".bxfont") as HTMLElement)?.click() } : undefined} onClose={() => setNotice(null)} />}
    {keysOpen && <ShortcutsSheet onClose={() => setKeysOpen(false)} rows={[["Next box · previous box", "Tab · ⇧Tab"], ["Edit the selected box", "↵"], ["Finish editing", "Esc"],
      ["Move 1 pt · 10 pt", "← → ↑ ↓ · ⇧ arrows"], ["Bold · italic", "⌘B · ⌘I"], ["Undo · redo", "⌘Z · ⇧⌘Z"], ["Delete text", "⌫"], ["Show all boxes", "⇧B"], ["Tools", "."], ["Save as new version", "⌘S"]]} />}
  </div>;
}

function toViewBox(map: BlockMap, bx: number[]) {
  const crop = map.crop?.length === 4 ? map.crop : [0, 0, map.size[0], map.size[1]];
  const W = crop[2] - crop[0], H = crop[3] - crop[1];
  return [(bx[0] - crop[0]) / W, 1 - (bx[3] - crop[1]) / H, (bx[2] - crop[0]) / W, 1 - (bx[1] - crop[1]) / H];
}

/** One page: its image (the base, or the server's preview with the changes) and the boxes over it.
 *  Asks for its block map when it comes near the screen. */
function PageView({ n, w, h, src, onSeen, children }: { n: number; w: number; h: number; src: string; onSeen: () => void; children: React.ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  const [near, setNear] = useState(n <= 2);
  const seen = useRef(onSeen); seen.current = onSeen;
  useEffect(() => {
    const el = ref.current; if (!el) return;
    const io = new IntersectionObserver(([e]) => { if (e.isIntersecting) { setNear(true); seen.current(); } }, { rootMargin: "600px 0px" });
    io.observe(el); return () => io.disconnect();
  }, []);
  useEffect(() => { if (n === 1) seen.current(); }, [n]);
  return <div ref={ref} className="bxpage" data-page={n} style={{ width: w, height: h }}>
    {near && <img src={src} alt={`Page ${n}`} draggable={false} width={w} height={h} decoding="async" />}
    {children}
  </div>;
}

/** The box's text drawn in the browser: while typing (editable), and for a moment after a change until
 *  the server's page arrives. Fonts are the open families by name; the server's page is the exact one. */
function TextLayer({ b, k, fonts, edit, elRef, onBlur }: { b: Block; k: number; fonts: Font[]; edit: boolean; elRef: React.RefObject<HTMLDivElement>; onBlur?: () => void }) {
  const r0 = b.runs[0];
  const style: React.CSSProperties = {
    fontSize: (r0?.size || b.size) * k, lineHeight: `${(b.pitch || (r0?.size || b.size) * 1.2) * k}px`, textAlign: b.align === "justify" ? "justify" : b.align,
    fontFamily: cssFamily(r0 ? famOf(r0.font, fonts) : "sans-serif"), color: rgb(r0?.color),
  };
  const html = useMemo(() => b.runs.map((r, i) => {
    const t = r.text.replace(/[&<>]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]!)).replace(/\n/g, "<br>");
    return `<span data-run="${i}" style="font-weight:${isBold(r.font, fonts) ? 700 : 400};font-style:${isItalic(r.font, fonts) ? "italic" : "normal"};font-size:${r.size * k}px;font-family:${cssFamily(famOf(r.font, fonts)).replace(/"/g, "'")};color:${rgb(r.color)}">${t}</span>`;
  }).join(""), [b.id, edit]);   // eslint-disable-line react-hooks/exhaustive-deps
  const mine = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (!edit || !mine.current) return;
    const el = mine.current; el.focus();
    const rg = document.createRange(); rg.selectNodeContents(el); rg.collapse(false);
    const sl = getSelection(); sl?.removeAllRanges(); sl?.addRange(rg);
  }, [edit]);
  return <div ref={el => { (mine as any).current = el; if (edit) (elRef as any).current = el; }} className={"bxtext" + (edit ? " live" : "")} style={style}
    contentEditable={edit} suppressContentEditableWarning spellCheck={false} role={edit ? "textbox" : undefined} aria-multiline={edit || undefined}
    aria-label={edit ? "Text of the box" : undefined} onBlur={edit ? onBlur : undefined} onPointerDown={e => { if (edit) e.stopPropagation(); }} dangerouslySetInnerHTML={{ __html: html }} />;
}

function TextSheet({ b, note, onClose, onDone }: { b: Block; note: string; onClose: () => void; onDone: (t: string) => void }) {
  const [t, setT] = useState(b.text);
  return <Sheet title="Edit text" onClose={onClose} fit dirty={t !== b.text} primary={{ label: "Done", onClick: () => onDone(t) }}>
    <div className="bxsheet">
      <textarea className="bxta" value={t} onChange={e => setT(e.target.value)} aria-label="Text" autoFocus />
      {note && <div className="bxnote">{note}</div>}
    </div>
  </Sheet>;
}

function FormatSheet({ b, fontName, shownAs, bold, italic, onClose, onDone }: { b: Block; fontName: string; shownAs: string; bold: boolean; italic: boolean; onClose: () => void;
  onDone: (f: { size: number; bold: boolean; italic: boolean; align: Align }) => void }) {
  const [f, setF] = useState({ size: b.runs[0]?.size || b.size, bold, italic, align: b.align });
  return <Sheet title="Format" onClose={onClose} fit primary={{ label: "Done", onClick: () => onDone(f) }}>
    <div className="bxsheet">
      <div className="bxrow"><span className="grow">Font{shownAs && shownAs !== fontName && <small>Set in {shownAs}</small>}</span><span className="mute">{fontName}</span></div>
      <div className="bxrow"><span className="grow">Size</span><span className="bxstep">
        <button type="button" aria-label="Smaller" onClick={() => setF({ ...f, size: Math.max(1, Math.round((f.size - 1) * 10) / 10) })}><I n="minus" /></button>
        <b className="num">{Math.round(f.size * 10) / 10}</b>
        <button type="button" aria-label="Larger" onClick={() => setF({ ...f, size: Math.min(400, Math.round((f.size + 1) * 10) / 10) })}><I n="plus" /></button></span></div>
      <div className="bxrow"><span className="grow">Style</span><span className="bxbi">
        <button type="button" aria-pressed={f.bold} className={f.bold ? "on" : ""} onClick={() => setF({ ...f, bold: !f.bold })}><b>B</b></button>
        <button type="button" aria-pressed={f.italic} className={f.italic ? "on" : ""} onClick={() => setF({ ...f, italic: !f.italic })}><i>I</i></button></span></div>
      <div className="bxseg" role="radiogroup" aria-label="Alignment">{ALIGNS.map(([a]) =>
        <button key={a} type="button" role="radio" aria-checked={f.align === a} className={f.align === a ? "on" : ""} onClick={() => setF({ ...f, align: a })}>
          {{ left: "Left", center: "Centre", right: "Right", justify: "Justify" }[a]}</button>)}</div>
    </div>
  </Sheet>;
}

const AlignIcon = ({ a }: { a: Align }) => {
  const R = { left: [[4, 20], [4, 16], [4, 20], [4, 13]], center: [[4, 20], [7, 17], [4, 20], [8, 16]], right: [[4, 20], [8, 20], [4, 20], [11, 20]], justify: [[4, 20], [4, 20], [4, 20], [4, 20]] }[a];
  return <svg className="i" viewBox="0 0 24 24" aria-hidden="true">{R.map((r, i) => <path key={i} d={`M${r[0]} ${6 + 4 * i}H${r[1]}`} />)}</svg>;
};
const UndoIcon = ({ redo }: { redo?: boolean }) => <svg className="i" viewBox="0 0 24 24" aria-hidden="true" style={redo ? { transform: "scaleX(-1)" } : undefined}>
  <path d="M9 14 4 9l5-5" /><path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11" /></svg>;
