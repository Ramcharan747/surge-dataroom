import { forwardRef, ReactNode, useEffect, useImperativeHandle, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api } from "./api";
import { Doc, go } from "./App";
import { FileIcon, TypeIcon } from "./fileicons";
import { MidName, I, Segmented, useAct, useBackLayer, useLoad, when } from "./ui";

/** Where an item lives: room, then its folders. */
const where = (room: string | undefined, path: string[]) => [room, ...path].filter(Boolean).join(" · ");
/** The matched part of a name in 600. */
const hit = (name: string, q: string): ReactNode => {
  const i = q ? name.toLowerCase().indexOf(q.toLowerCase()) : -1;
  return i < 0 ? name : <>{name.slice(0, i)}<b>{name.slice(i, i + q.length)}</b>{name.slice(i + q.length)}</>;
};

export type SearchHandle = { focus: () => void };
type PHit = { id: string; name: string; kind?: string; folder: boolean; roomId: string; sub: string; page?: number; snippet?: [string, boolean][]; more?: number };
/** A snippet from inside a page: the matched words in 600. The text comes as plain pieces and is never read as HTML. */
const snip = (parts: [string, boolean][]) => parts.map(([t, m], k) => m ? <b key={k}>{t}</b> : <span key={k}>{t}</span>);
/** Page search: Drive's search bar, on the page. In a room it searches that room and numbers each hit
 *  as the tree does; on Rooms and Home it searches every room. "/" focuses it from anywhere outside a
 *  field; Esc clears it, a second Esc leaves it. Results come 150 ms after typing stops: folders, then
 *  files by name, then pages whose text matches, each with its page number and a line of the text.
 *  A page opens in the viewer at that page with the words marked. */
export const PageSearch = forwardRef<SearchHandle, {
  openDoc: (d: Doc) => void; room?: { id: string; name: string }; onFolder?: (id: string) => void;
  numOf?: (h: { id: string; folder: boolean; folder_id?: string | null }) => string; pathOf?: (h: { id: string; folder: boolean; folder_id?: string | null }) => string[] | null;
}>(function PageSearch({ openDoc, room, onFolder, numOf, pathOf }, ref) {
  const [q, setQ] = useState(""), [open, setOpen] = useState(false), [act, setAct] = useState(0), [all, setAll] = useState(false);
  const [res, setRes] = useState<{ q: string; all: boolean; rooms: any[]; close?: boolean } | null>(null);
  const input = useRef<HTMLInputElement>(null), box = useRef<HTMLDivElement>(null);
  useImperativeHandle(ref, () => ({ focus: () => { input.current?.focus(); input.current?.select(); } }));
  const term = q.trim(), everywhere = !room || all;
  useEffect(() => {
    const k = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      if (e.key !== "/" || e.metaKey || e.ctrlKey || e.altKey || t.closest("input,textarea,select,[contenteditable=true],.ProseMirror")) return;
      if (!box.current || box.current.offsetParent === null || document.querySelector("#layer .scrim")) return;      // only the search on screen, never under a dialog
      e.preventDefault(); input.current?.focus(); input.current?.select();
    };
    window.addEventListener("keydown", k); return () => window.removeEventListener("keydown", k);
  }, []);
  useEffect(() => {
    if (term.length < 2) { setRes(null); return; }
    let live = true;
    const t = setTimeout(() => {
      api.get(`/search?q=${encodeURIComponent(term)}${everywhere ? "" : `&room_id=${room!.id}`}`)
        .then(d => { if (live) { setRes({ q: term, all: everywhere, rooms: d.rooms || [], close: d.close }); setAct(0); } })
        .catch(() => live && setRes({ q: term, all: everywhere, rooms: [] }));
    }, 150);
    return () => { live = false; clearTimeout(t); };
  }, [term, everywhere]);   // eslint-disable-line
  const loading = term.length >= 2 && (!res || res.q !== term || res.all !== everywhere);
  const hits: PHit[] = [];
  if (res && !loading) {
    const fo: PHit[] = [], fi: PHit[] = [], pg: PHit[] = [];
    for (const r of res.rooms) {
      const inRoom = !everywhere && room && r.id === room.id;
      for (const f of r.folders || []) {
        const p = (inRoom && pathOf?.({ id: f.id, folder: true })) || f.path || [];
        const n = inRoom ? numOf?.({ id: f.id, folder: true }) || "" : "";
        fo.push({ id: f.id, name: f.name, folder: true, roomId: r.id, sub: everywhere ? [r.name, ...p].join(" › ") : [n, p.join(" › ")].filter(Boolean).join(" · ") });
      }
      for (const f of r.files || []) {
        const p = (inRoom && pathOf?.({ id: f.id, folder: false, folder_id: f.folder_id })) || f.path || [];
        const n = inRoom ? numOf?.({ id: f.id, folder: false, folder_id: f.folder_id }) || "" : "";
        fi.push({ id: f.id, name: f.name, kind: f.kind, folder: false, roomId: r.id, sub: everywhere ? [r.name, ...p].join(" › ") : [n, p.join(" › ")].filter(Boolean).join(" · ") });
      }
      for (const f of r.pages || []) {
        const p = (inRoom && pathOf?.({ id: f.id, folder: false, folder_id: f.folder_id })) || f.path || [];
        pg.push({ id: f.id, name: f.name, kind: f.kind, folder: false, roomId: r.id, page: f.page, snippet: f.snippet, more: f.more,
          sub: [`Page ${f.page}`, everywhere ? [r.name, ...p].join(" › ") : p.join(" › ")].filter(Boolean).join(" · ") });
      }
    }
    hits.push(...fo.slice(0, 6), ...fi.slice(0, 8), ...pg.slice(0, 10));
  }
  const nFolders = hits.filter(h => h.folder).length, nFiles = hits.filter(h => !h.folder && !h.page).length;
  const wide = !everywhere && term.length >= 2;              // the last row: search all rooms
  const rows = hits.length + (wide ? 1 : 0);
  const pick = (k: number) => {
    if (wide && k === hits.length) { setAll(true); input.current?.focus(); return; }
    const h = hits[k]; if (!h) return;
    if (h.folder) { if (room && h.roomId === room.id && onFolder) onFolder(h.id); else go(`room/${h.roomId}/files/${h.id}`); }
    else if (h.page) openDoc({ id: h.id, name: h.name, roomId: h.roomId, page: h.page, find: res!.q, findAt: Date.now() });
    else openDoc({ id: h.id, name: h.name, roomId: h.roomId });
    setOpen(false); input.current?.blur();
  };
  const shown = open && term.length >= 2;
  const prow = (h: PHit, k: number) => <div key={`${h.id}:${h.page}`} role="option" aria-selected={k === act} className={"psr pg" + (k === act ? " on" : "")} onMouseEnter={() => setAct(k)} onClick={() => pick(k)}>
    <span className="psi"><TypeIcon kind={h.kind} name={h.name} /></span>
    <span className="t"><span className="ell">{h.name}</span><small className="ell">{h.sub}</small>
      <small className="psnip">{snip(h.snippet || [])}</small></span>
    {k === act && <span className="sent">Enter</span>}</div>;
  const row = (h: PHit, k: number) => <div key={h.id} role="option" aria-selected={k === act} className={"psr" + (k === act ? " on" : "")} onMouseEnter={() => setAct(k)} onClick={() => pick(k)}>
    {h.folder ? <span className="psi"><I n="folder" s /></span> : <span className="psi"><TypeIcon kind={h.kind} name={h.name} /></span>}
    <span className="t"><span className="ell">{hit(h.name, res!.q)}</span><small className="ell">{h.sub}</small></span>
    {k === act && <span className="sent">Enter</span>}</div>;
  return <div ref={box} className={"psearch" + (q ? " filled" : "") + (shown ? " open" : "")}>
    <label className="psf"><I n="search" />
      <input ref={input} placeholder={room ? `Search in ${room.name}` : "Search all rooms"} value={q} aria-label={room ? `Search in ${room.name}` : "Search all rooms"} role="combobox" aria-expanded={shown} aria-controls="psres"
        onChange={e => { setQ(e.target.value); setOpen(true); if (!e.target.value.trim()) setAll(false); }} onFocus={() => setOpen(true)} onBlur={() => setTimeout(() => setOpen(false), 120)}
        onKeyDown={e => {
          if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); if (q) { setQ(""); setAll(false); } else input.current?.blur(); }
          if (e.key === "ArrowDown" && rows) { e.preventDefault(); setAct(a => (a + 1) % rows); }
          if (e.key === "ArrowUp" && rows) { e.preventDefault(); setAct(a => (a - 1 + rows) % rows); }
          if (e.key === "Enter") { e.preventDefault(); pick(act); }
        }} />
      {q ? <button className="psx" aria-label="Clear search" onMouseDown={e => e.preventDefault()} onClick={() => { setQ(""); setAll(false); input.current?.focus(); }}><I n="x" s /></button> : <kbd>/</kbd>}
    </label>
    {shown && <div id="psres" className="psdrop" role="listbox" onMouseDown={e => e.preventDefault()}>
      {loading ? <div className="sskel">{[0, 1, 2].map(k => <div key={k}><i /><span><b /><b /></span></div>)}</div>
        : !hits.length ? <div className="psnone">Nothing called "{res!.q}" and no page that says it{everywhere ? "" : " in this room"}</div>
          : <>{nFolders > 0 && <div className="psh">Folders</div>}{hits.slice(0, nFolders).map((h, k) => row(h, k))}
            {nFiles > 0 && <div className="psh">Files</div>}{hits.slice(nFolders, nFolders + nFiles).map((h, k) => row(h, k + nFolders))}
            {hits.length > nFolders + nFiles && <div className="psh">{res!.close ? "Close matches inside files" : "Inside files"}</div>}
            {hits.slice(nFolders + nFiles).map((h, k) => prow(h, k + nFolders + nFiles))}</>}
      {wide && !loading && <div className={"psall" + (act === hits.length ? " on" : "")} role="option" aria-selected={act === hits.length} onMouseEnter={() => setAct(hits.length)} onClick={() => pick(hits.length)}>
        <I n="search" s />Search all rooms for "{term}"</div>}
    </div>}
  </div>;
});

/** Search on a phone (PHONE_SPEC 5, iOS search): a layer over the screen with the field and Cancel on top,
 *  the scope as two choices (this folder, the entire room), then folders, files and pages inside files.
 *  Back or Cancel closes it. The same search as PageSearch, 150 ms after typing stops. */
export function PhoneSearch({ room, folder, onClose, within, numOf, pathOf, onFolder, openDoc }: {
  room: { id: string; name: string }; folder: { id: string; name: string } | null; onClose: () => void; within: (folderId: string | null | undefined) => boolean;
  numOf: (h: { id: string; folder: boolean; folder_id?: string | null }) => string; pathOf: (h: { id: string; folder: boolean; folder_id?: string | null }) => string[] | null;
  onFolder: (id: string) => void; openDoc: (d: Doc) => void }) {
  const [q, setQ] = useState(""), [all, setAll] = useState(!folder);
  const [res, setRes] = useState<{ q: string; rooms: any[]; close?: boolean } | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const pop = useBackLayer(true, () => { onClose(); });
  const close = () => { pop(); onClose(); };
  const term = q.trim();
  useEffect(() => { const t = setTimeout(() => input.current?.focus(), 60); return () => clearTimeout(t); }, []);
  useEffect(() => {
    if (term.length < 2) { setRes(null); return; }
    let live = true;
    const t = setTimeout(() => api.get(`/search?q=${encodeURIComponent(term)}&room_id=${room.id}`)
      .then(d => { if (live) setRes({ q: term, rooms: d.rooms || [], close: d.close }); }).catch(() => live && setRes({ q: term, rooms: [] })), 150);
    return () => { live = false; clearTimeout(t); };
  }, [term, room.id]);
  const loading = term.length >= 2 && (!res || res.q !== term);
  const inScope = (folderId: string | null | undefined) => all || within(folderId);
  const fo: PHit[] = [], fi: PHit[] = [], pg: PHit[] = [];
  const line = (h: { id: string; folder: boolean; folder_id?: string | null }, raw: string[]) => { const p = pathOf(h) || raw || []; return [numOf(h), p.join(" › ") || room.name].filter(Boolean).join(" · "); };
  if (res && !loading) for (const r of res.rooms) {
    if (r.id !== room.id) continue;
    for (const f of r.folders || []) if (inScope(f.id) && (all || f.id !== folder?.id)) fo.push({ id: f.id, name: f.name, folder: true, roomId: r.id, sub: line({ id: f.id, folder: true }, f.path) });
    for (const f of r.files || []) if (inScope(f.folder_id)) fi.push({ id: f.id, name: f.name, kind: f.kind, folder: false, roomId: r.id, sub: line({ id: f.id, folder: false, folder_id: f.folder_id }, f.path) });
    for (const f of r.pages || []) if (inScope(f.folder_id)) pg.push({ id: f.id, name: f.name, kind: f.kind, folder: false, roomId: r.id, page: f.page, snippet: f.snippet,
      sub: [`Page ${f.page}`, (pathOf({ id: f.id, folder: false, folder_id: f.folder_id }) || f.path || []).join(" › ")].filter(Boolean).join(" · ") });
  }
  const pick = (h: PHit) => {
    close();
    if (h.folder) onFolder(h.id);
    else if (h.page) openDoc({ id: h.id, name: h.name, roomId: h.roomId, page: h.page, find: res!.q, findAt: Date.now() });
    else openDoc({ id: h.id, name: h.name, roomId: h.roomId });
  };
  const row = (h: PHit) => <button key={`${h.id}:${h.page || ""}`} className="pfr psr2" onClick={() => pick(h)}>
    <span className="pfi">{h.folder ? <span className="pfi fo"><I n="folder" /></span> : <TypeIcon kind={h.kind} name={h.name} size={28} />}</span>
    <span className="pftx"><span className="pfn ell">{h.page ? h.name : hit(h.name, res!.q)}</span><span className="pfs ell">{h.sub}</span>
      {h.snippet && <span className="pfsn">{snip(h.snippet)}</span>}</span></button>;
  const none = res && !loading && !fo.length && !fi.length && !pg.length;
  return createPortal(<div className="psl" role="dialog" aria-label="Search">
    <div className="pslh">
      <label className="pslf"><I n="search" /><input ref={input} type="search" enterKeyHint="search" value={q} placeholder={`Search in ${folder && !all ? folder.name : room.name}`} aria-label="Search"
        onChange={e => setQ(e.target.value)} onKeyDown={e => { if (e.key === "Enter") input.current?.blur(); if (e.key === "Escape") close(); }} />
        {q && <button className="pslx" aria-label="Clear search" onMouseDown={e => e.preventDefault()} onClick={() => { setQ(""); input.current?.focus(); }}><I n="x" s /></button>}</label>
      <button className="shbtn" onClick={close}>Cancel</button></div>
    {folder && <div className="psls"><Segmented label="Search in" value={all} onPick={v => setAll(!!v)} options={[[false, <span className="ell">{folder.name}</span>], [true, "Entire room"]]} /></div>}
    <div className="pslb">
      {term.length < 2 ? <div className="pslhint">Search file and folder names, and the words inside files.</div>
        : loading ? <div className="sskel">{[0, 1, 2].map(k => <div key={k}><i /><span><b /><b /></span></div>)}</div>
        : none ? <div className="pslnone"><b>No files called "{res!.q}"{folder && !all ? ` in ${folder.name}` : ""}</b>{folder && !all && <button className="link" onClick={() => setAll(true)}>Search the entire room</button>}</div>
        : <>{fo.length > 0 && <h3 className="lgh">Folders</h3>}{fo.slice(0, 8).map(row)}
          {fi.length > 0 && <h3 className="lgh">Files</h3>}{fi.slice(0, 20).map(row)}
          {pg.length > 0 && <h3 className="lgh">{res!.close ? "Close matches inside files" : "Inside files"}</h3>}{pg.slice(0, 20).map(row)}</>}
    </div>
  </div>, document.querySelector("#papp") || document.body);
}

/** Home: Recent files and Starred. Recent hides when empty; Starred says how to use it. */
export function HomeStrips({ openDoc, epoch }: { openDoc: (d: Doc) => void; epoch?: number }) {
  const home = useLoad<any>(() => api.get("/home"), [epoch], "/home");
  const act = useAct();
  const [all, setAll] = useState(false);
  if (!home.data) return null;
  const recent: any[] = home.data.recent || [], starred: any[] = home.data.starred || [];
  const openIt = (x: any) => x.is_folder ? go(`room/${x.room_id}/files/${x.id}`) : openDoc({ id: x.id, name: x.name, roomId: x.room_id });
  const unstar = async (x: any) => { if (await act(() => api.put("/stars", { [x.is_folder ? "folder_id" : "file_id"]: x.id, on: false }))) home.reload(); };
  const card = (x: any, star?: boolean) => <div key={x.id} className="hcard" role="button" tabIndex={0} title={x.name}
    onClick={() => openIt(x)} onKeyDown={e => { if (e.key === "Enter") openIt(x); }}>
    {x.is_folder ? <span className="htile fo"><I n="folder" /></span> : <span className="htile"><FileIcon kind={x.kind} name={x.name} /></span>}
    <span className="t">{x.is_folder ? <span className="ell">{x.name}</span> : <MidName name={x.name} />}<small className="ell">{[where(x.room, x.path.slice(-1)), !star && x.at ? when(x.at) : ""].filter(Boolean).join(" · ")}</small></span>
    {star && <button className="ract on" aria-label={`Remove ${x.name} from starred`} title="Remove from starred" onClick={e => { e.stopPropagation(); unstar(x); }}><I n="star" /></button>}
  </div>;
  return <div className="hstrips">
    {recent.length > 0 && <section><h2 className="hsh">Recent files</h2><div className="hrow">{recent.map(x => card(x))}</div></section>}
    <section><h2 className="hsh">Starred{starred.length > 8 && <button className="link" onClick={() => setAll(a => !a)}>{all ? "Show fewer" : `Show all ${starred.length}`}</button>}</h2>
      {starred.length ? <div className="hrow">{(all ? starred : starred.slice(0, 8)).map(x => card(x, true))}</div>
        : <div className="mute hnone">Star a file or folder to keep it here.</div>}</section>
  </div>;
}
