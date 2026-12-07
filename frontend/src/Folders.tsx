// Folders: the tree (folders inside folders, any depth), numbering from position, the folder column with
// drag and drop, the folder details panel (access per firm and per person, downloads, alerts), and
// reading a folder dropped from the desktop. The rules live in the database (014_files_upgrade.sql);
// this only shows them and sends what staff choose. Design: design/figma/FILES_UPGRADE_SPEC.md, section 1.
import { DragEvent as RDragEvent, KeyboardEvent as RKeyboardEvent, useEffect, useLayoutEffect, useRef, useState } from "react";
import { api } from "./api";
import { Avatar, I, iconSvg, LEVELS, may, MenuButton, MenuItem, NO_EDIT, REACH_ALL, REACH_FILES, size, Skel, useAct, useLoad } from "./ui";

/** The pseudo-folder an outside person sees files in when the file was shared on its own (api.py SHARED_FOLDER). */
export const SHARED = "shared";
/** Folders nest to any depth (migration 015); the tree indents up to Level 4 and then stays there. */
export const MAX_DEPTH = Number.POSITIVE_INFINITY;
export const indent = (depth: number) => `${8 + Math.min(depth - 1, 3) * 16}px`;
export { plural } from "./ui";
import { plural } from "./ui";

export type FNode = {
  id: string; name: string; is_inbox: boolean; parent_id: string | null; position: number; my_level: string | null; can_upload: boolean;
  downloads: boolean; starred: boolean;
  kids: FNode[]; parent: FNode | null; depth: number; num: string; count: number; bytes: number; modified: string | null; height: number; below: number;
};
export type Tree = { roots: FNode[]; byId: Map<string, FNode>; flat: FNode[] };

/** The folders as a tree, numbered from position over the folders this person can see (1, 1.2, 1.2.3),
 *  so numbers never skip. The upload folder and "Shared with you" take no number, nor do the folders inside them.
 *  Each folder also knows the files in it and below (how many, how big, the latest change) and how many folders are below it. */
export function buildTree(folders: any[], files: any[]): Tree {
  const byId = new Map<string, FNode>();
  for (const f of folders) byId.set(f.id, { ...f, kids: [], parent: null, depth: 1, num: "", count: 0, bytes: 0, modified: null, height: 1, below: 0 });
  const roots: FNode[] = [];
  for (const n of byId.values()) { const p = n.parent_id ? byId.get(n.parent_id) : undefined; if (p) { n.parent = p; p.kids.push(n); } else roots.push(n); }
  const order = (a: FNode, b: FNode) => (a.position ?? 0) - (b.position ?? 0) || a.name.localeCompare(b.name);
  const flat: FNode[] = [];
  const walk = (list: FNode[], prefix: string | null, depth: number) => {
    list.sort(order);
    let k = 0;
    for (const n of list) {
      n.depth = depth;
      n.num = prefix !== null && !n.is_inbox && n.id !== SHARED ? (prefix ? `${prefix}.${++k}` : `${++k}`) : "";
      flat.push(n);
      walk(n.kids, n.num || null, depth + 1);
      n.height = 1 + Math.max(0, ...n.kids.map(c => c.height));
      n.below = n.kids.reduce((s, c) => s + 1 + c.below, 0);
    }
  };
  walk(roots, "", 1);
  for (const f of files) for (let n = byId.get(f.folder_id); n; n = n.parent) {
    n.count++; n.bytes += f.bytes || 0;
    const m = f.updated_at || f.created_at;
    if (m && (!n.modified || m > n.modified)) n.modified = m;
  }
  return { roots, byId, flat };
}
/** The number shown beside a folder: none when its name already carries one ("01 Financials", "2.1 Leases"); a year is a name ("2026"). */
export const shownNum = (n?: FNode | null) => n && n.num && !/^\d{1,2}(\.\d+)*\.?\s/.test(n.name.trim()) ? n.num : "";
/** What a file's number starts with: always the folder's computed number, whatever its name says. */
export const filePrefix = (n?: FNode | null) => !n || n.is_inbox || n.id === SHARED ? "" : n.num;
export const ancestors = (n?: FNode | null) => { const out: FNode[] = []; for (let p = n?.parent; p; p = p.parent) out.unshift(p); return out; };
export const within = (n: FNode, of: FNode) => { for (let p: FNode | null = n; p; p = p.parent) if (p === of) return true; return false; };

// ---------------------------------------------------------------- drag and drop
/** What is being dragged inside the app. Drag events only reveal data on drop, so it is kept here. */
export const drag: { kind: "folder" | "files" | null; ids: string[] } = { kind: null, ids: [] };
/** Starts a drag with the Drag preview: a navy chip at +12, +12 from the pointer; several files get a card behind it. */
export const startDrag = (e: RDragEvent, kind: "folder" | "files", ids: string[], label: string) => {
  drag.kind = kind; drag.ids = ids;
  e.dataTransfer.effectAllowed = "move";
  e.dataTransfer.setData("text/plain", label);
  const w = document.createElement("div");
  w.className = "dragwrap";
  w.innerHTML = `<div class="dragghost${kind === "files" && ids.length > 1 ? " many" : ""}">${iconSvg(kind === "folder" ? "folder" : "pdf")}<span></span></div>`;
  w.querySelector("span")!.textContent = label;
  document.body.appendChild(w); e.dataTransfer.setDragImage(w, 0, 0); setTimeout(() => w.remove(), 0);
};
export const endDrag = () => { drag.kind = null; drag.ids = []; };
export const fromDesktop = (e: RDragEvent) => !drag.kind && [...e.dataTransfer.types].includes("Files");
/** A folder being dragged from the desktop, if the browser says so during the drag (it may not). */
export const desktopFolder = (e: RDragEvent): string | null | false => {
  try { for (const it of [...e.dataTransfer.items]) { const en = (it as any).webkitGetAsEntry?.(); if (en?.isDirectory) return en.name || null; } } catch { /* not known yet */ }
  return false;
};
export type Zone = "before" | "inside" | "after";

/** Whether a dragged folder may land relative to a target row. */
export function folderDrop(t: Tree, target: FNode, zone: Zone): boolean {
  const x = t.byId.get(drag.ids[0]);
  if (!x || target.id === SHARED || within(target, x)) return false;
  if (zone === "inside") return target.id !== x.parent_id && target.depth + x.height <= MAX_DEPTH;
  return target.depth - 1 + x.height <= MAX_DEPTH;
}

// ---------------------------------------------------------------- a folder dropped from the desktop, or picked with Folder
export type Picked = { path: string[]; file: File };
const junk = (name: string) => name.startsWith(".") || name === "Thumbs.db" || name === "desktop.ini";
/** Files and the folders they sit in, from a drop. Folders are walked with webkitGetAsEntry.
 *  The entries are taken before the first await: a drop's items are gone once the event ends. */
export async function readDrop(dt: DataTransfer): Promise<Picked[]> {
  const entries = [...dt.items].filter(i => i.kind === "file").map(i => (i as any).webkitGetAsEntry?.()).filter(Boolean);
  if (!entries.length) return [...dt.files].filter(f => !junk(f.name)).map(file => ({ path: [], file }));
  const out: Picked[] = [];
  const walk = async (e: any, path: string[]): Promise<void> => {
    if (junk(e.name)) return;
    if (e.isFile) { out.push({ path, file: await new Promise<File>((ok, no) => e.file(ok, no)) }); return; }
    const reader = e.createReader();
    for (;;) {          // readEntries returns at most 100 at a time
      const batch: any[] = await new Promise((ok, no) => reader.readEntries(ok, no));
      if (!batch.length) break;
      for (const c of batch) await walk(c, [...path, e.name]);
    }
  };
  for (const e of entries) await walk(e, []);
  return out;
}
/** Files picked with the Folder option (webkitdirectory): their relative path names the folders. */
export const readPicked = (files: File[]): Picked[] => files.filter(f => !(f.webkitRelativePath || f.name).split("/").some(junk))
  .map(file => ({ path: (file.webkitRelativePath || file.name).split("/").slice(0, -1), file }));

// ---------------------------------------------------------------- the folder column
type TreeProps = {
  tree: Tree; current: string; open: Set<string>; staff: boolean; canMove: boolean;
  internal: (id: string) => boolean;
  renaming: string | null; creating: string | null;
  onPick: (id: string) => void; onToggle: (id: string, on?: boolean) => void;
  onMenu: (n: FNode, x: number, y: number) => void;
  onRename: (n: FNode, name: string | null) => void;
  onCreate: (parent: string, name: string | null) => Promise<boolean>;
  onMoveFolder: (id: string, target: FNode, zone: Zone) => void;
  onMoveFiles: (ids: string[], to: string) => void;
  onDropUpload: (dt: DataTransfer, to: string) => void;
  canUploadTo: (n: FNode) => boolean;
  onKey: (n: FNode, e: RKeyboardEvent) => void;
};

export function FolderTree(p: TreeProps) {
  const [over, setOver] = useState<{ id: string; zone: Zone | null } | null>(null);
  const [, setTick] = useState(0);
  const box = useRef<HTMLDivElement>(null), hold = useRef<{ id: string; t: number } | null>(null), tops = useRef(new Map<string, number>());
  // Reorder and move: each row that changed place slides from where it was, 220 ms (FLIP).
  useLayoutEffect(() => {
    const rows = [...(box.current?.querySelectorAll<HTMLElement>("[data-fid]") || [])], next = new Map<string, number>();
    const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
    for (const el of rows) {
      const id = el.dataset.fid!, top = el.getBoundingClientRect().top, was = tops.current.get(id);
      next.set(id, top);
      if (!still && was !== undefined && Math.abs(was - top) > 2 && el.offsetHeight > 0)
        el.animate([{ transform: `translateY(${was - top}px)` }, { transform: "none" }], { duration: 220, easing: "cubic-bezier(.2,0,0,1)" });
    }
    tops.current = next;
  }, [p.tree]);
  useEffect(() => () => { if (hold.current) clearTimeout(hold.current.t); }, []);
  const dragged = drag.kind === "folder" ? p.tree.byId.get(drag.ids[0]) : undefined;
  const visible = () => { const out: FNode[] = []; const walk = (l: FNode[]) => l.forEach(n => { out.push(n); if (p.open.has(n.id)) walk(n.kids); }); walk(p.tree.roots); return out; };
  const focusRow = (id?: string) => { const r = id && box.current?.querySelector(`[data-fid="${id}"]`) as HTMLElement | null;
    if (r) { r.focus({ preventScroll: true }); r.scrollIntoView({ block: "nearest", inline: "nearest" }); } };
  const key = (n: FNode, e: RKeyboardEvent) => {
    if ((e.target as HTMLElement).tagName === "INPUT") return;
    const v = visible(), i = v.indexOf(n);
    if (e.key === "ArrowDown") { e.preventDefault(); focusRow(v[i + 1]?.id); }
    else if (e.key === "ArrowUp") { e.preventDefault(); focusRow(v[i - 1]?.id); }
    else if (e.key === "ArrowRight") { e.preventDefault(); if (n.kids.length && !p.open.has(n.id)) p.onToggle(n.id, true); else focusRow(n.kids[0]?.id); }
    else if (e.key === "ArrowLeft") { e.preventDefault(); if (n.kids.length && p.open.has(n.id)) p.onToggle(n.id, false); else focusRow(n.parent?.id); }
    else if (e.key === "Enter" || e.key === " ") { e.preventDefault(); p.onPick(n.id); }
    else if (e.key === "ContextMenu" || (e.key === "F10" && e.shiftKey)) { e.preventDefault(); const r = (e.currentTarget as HTMLElement).getBoundingClientRect(); p.onMenu(n, r.right - 24, r.bottom); }
    else p.onKey(n, e);
  };
  // the middle half of a row drops inside; the top or bottom quarter drops between rows
  const zoneAt = (e: RDragEvent, n: FNode): Zone | null => {
    if (fromDesktop(e)) return p.canUploadTo(n) ? "inside" : null;
    if (drag.kind === "files") return n.id !== SHARED && p.canMove ? "inside" : null;
    if (drag.kind !== "folder" || !p.canMove) return null;
    const r = (e.currentTarget as HTMLElement).getBoundingClientRect(), y = (e.clientY - r.top) / r.height;
    const z: Zone = y < .25 ? "before" : y > .75 ? "after" : "inside";
    return folderDrop(p.tree, n, z) ? z : null;
  };
  // holding a drag over a closed folder for 600 ms opens it
  const holdOpen = (n: FNode, z: Zone | null) => {
    if (z !== "inside" || !n.kids.length || p.open.has(n.id)) { if (hold.current && hold.current.id !== n.id) { clearTimeout(hold.current.t); hold.current = null; } return; }
    if (hold.current?.id === n.id) return;
    if (hold.current) clearTimeout(hold.current.t);
    hold.current = { id: n.id, t: window.setTimeout(() => { p.onToggle(n.id, true); hold.current = null; }, 600) };
  };
  const row = (n: FNode): JSX.Element => {
    const kids = n.kids.length > 0, isOpen = p.open.has(n.id), num = shownNum(n), on = n.id === p.current;
    const z = over?.id === n.id ? over.zone : undefined;
    const off = (dragged && within(n, dragged)) || z === null;
    return <div key={n.id} className="tnode" role="none">
      <div role="treeitem" aria-level={n.depth} aria-selected={on} aria-expanded={kids ? isOpen : undefined} tabIndex={on ? 0 : -1} data-fid={n.id}
        className={"tfr" + (on ? " on" : "") + (z === "inside" ? " drop" : z === "before" ? " ins-a" : z === "after" ? " ins-b" : "") + (off ? " off" : "") + (p.renaming === n.id ? " ren" : "")}
        style={{ ["--ind" as any]: indent(n.depth) }}
        draggable={p.canMove && n.id !== SHARED && p.renaming !== n.id}
        onDragStart={e => { startDrag(e, "folder", [n.id], n.name); setTick(t => t + 1); }} onDragEnd={() => { endDrag(); setOver(null); setTick(t => t + 1); }}
        onDragOver={e => { const zz = zoneAt(e, n); holdOpen(n, zz);
          if (!zz) { e.dataTransfer.dropEffect = "none"; if (drag.kind === "folder" && (over?.id !== n.id || over.zone !== null)) setOver({ id: n.id, zone: null }); else if (!drag.kind && over?.id === n.id) setOver(null); return; }
          e.preventDefault(); e.stopPropagation(); e.dataTransfer.dropEffect = fromDesktop(e) ? "copy" : "move"; if (over?.id !== n.id || over.zone !== zz) setOver({ id: n.id, zone: zz }); }}
        onDragLeave={e => { if (!e.currentTarget.contains(e.relatedTarget as Node)) setOver(o => o?.id === n.id ? null : o); }}
        onDrop={e => { const zz = zoneAt(e, n); setOver(null); if (!zz) return; e.preventDefault(); e.stopPropagation();
          if (fromDesktop(e)) p.onDropUpload(e.dataTransfer, n.id);
          else if (drag.kind === "files") p.onMoveFiles(drag.ids, n.id);
          else if (drag.kind === "folder") p.onMoveFolder(drag.ids[0], n, zz);
          endDrag(); }}
        onClick={() => p.onPick(n.id)} onKeyDown={e => key(n, e)}
        onContextMenu={e => { e.preventDefault(); p.onMenu(n, e.clientX, e.clientY); }}>
        <span className={"tchev" + (isOpen ? " open" : "")} onClick={e => { if (kids) { e.stopPropagation(); p.onToggle(n.id); } }} aria-hidden="true">{kids && <I n="chev" s />}</span>
        {num ? <span className="tnum">{num}</span> : <I n={n.is_inbox ? "inbox" : n.id === SHARED ? "users" : "folder"} />}
        {p.renaming === n.id ? <RenameField name={n.name} onDone={v => p.onRename(n, v)} />
          : <span className="tname ell" title={n.name}>{n.name}</span>}
        {p.renaming !== n.id && <span className="tmeta">
          {n.starred && <span className="tstar" title="Starred"><I n="star" s /></span>}
          {p.staff && p.internal(n.id) && <span title="Only Surge can see this folder"><I n="lock" s /></span>}
          {n.count > 0 && <span className="tcount">{n.count}</span>}
          <button className="tmore" tabIndex={-1} aria-label={`More for ${n.name}`} onClick={e => { e.stopPropagation(); const r = e.currentTarget.getBoundingClientRect(); p.onMenu(n, r.left, r.bottom + 4); }}><I n="more" /></button>
        </span>}
      </div>
      {(kids || p.creating === n.id) && <div className={"tkids" + (isOpen || p.creating === n.id ? " open" : "")} role="group"><div>
        {n.kids.map(row)}
        {p.creating === n.id && <NewFolderField depth={n.depth + 1} siblings={n.kids.map(k => k.name)} onDone={v => p.onCreate(n.id, v)} />}
      </div></div>}
    </div>;
  };
  return <div ref={box} role="tree" aria-label="Folders" className="tlist"
    onDragLeave={e => { if (!e.currentTarget.contains(e.relatedTarget as Node)) { setOver(null); if (hold.current) { clearTimeout(hold.current.t); hold.current = null; } } }}>
    {p.tree.roots.map(row)}
    {p.creating === "" && <NewFolderField depth={1} siblings={p.tree.roots.map(k => k.name)} onDone={v => p.onCreate("", v)} />}
  </div>;
}

/** Rename in place: the name becomes a field with the text selected. Enter or leaving saves, Esc cancels. */
function RenameField({ name, onDone }: { name: string; onDone: (v: string | null) => void }) {
  const [v, setV] = useState(name), done = useRef(false), el = useRef<HTMLInputElement>(null);
  useEffect(() => { el.current?.focus({ preventScroll: true }); el.current?.select(); }, []);     // focusing never scrolls the column
  const end = (val: string | null) => { if (done.current) return; done.current = true; onDone(val === null || !val.trim() || val.trim() === name ? null : val.trim()); };
  return <input ref={el} className="tren" value={v} aria-label="Folder name" maxLength={120} onFocus={e => e.target.select()} onClick={e => e.stopPropagation()}
    onChange={e => setV(e.target.value)} onBlur={() => end(v)} onKeyDown={e => { e.stopPropagation(); if (e.key === "Enter") end(v); if (e.key === "Escape") end(null); }} />;
}

/** A new folder, typed in place at the end of its level. Enter makes it; Esc, or leaving it empty, cancels. */
function NewFolderField({ depth, siblings, onDone }: { depth: number; siblings: string[]; onDone: (v: string | null) => Promise<boolean> }) {
  const [v, setV] = useState(""), [busy, setBusy] = useState(false), done = useRef(false), el = useRef<HTMLInputElement>(null);
  useEffect(() => { el.current?.focus({ preventScroll: true }); }, []);
  const taken = siblings.find(s => s.trim().toLowerCase() === v.trim().toLowerCase());
  const end = async (val: string | null) => {
    if (done.current || busy) return;
    if (val !== null && taken) return;
    if (val === null || !val.trim()) { done.current = true; onDone(null); return; }
    setBusy(true);
    if (await onDone(val.trim())) done.current = true; else setBusy(false);
  };
  return <div className="tnew" style={{ ["--ind" as any]: indent(depth) }}>
    <div className="tnewr"><span className="tchev" /><span className={"tfield" + (taken ? " bad" : "")}>
      <input ref={el} placeholder="Folder name" aria-label="New folder name" aria-invalid={!!taken} value={v} disabled={busy} maxLength={120} onChange={e => setV(e.target.value)}
        onBlur={() => end(v)} onKeyDown={e => { e.stopPropagation(); if (e.key === "Enter") end(v); if (e.key === "Escape") end(null); }} />
      {busy && <span className="spin" />}</span></div>
    {taken && <div className="terr" role="alert">A folder here is called {taken}</div>}
  </div>;
}

/** Folders to pick from in a Move dialog: the tree, indented and numbered, in a 320 px scroll. */
export function FolderPicker({ tree, value, onPick, skip }: { tree: Tree; value: string; onPick: (id: string) => void; skip?: (n: FNode) => boolean }) {
  return <div className="fpick" role="listbox" aria-label="Folders">
    {tree.flat.filter(n => n.id !== SHARED && !skip?.(n)).map(n => <button key={n.id} role="option" aria-selected={n.id === value} className={"tfr" + (n.id === value ? " on" : "")}
      style={{ ["--ind" as any]: indent(n.depth) }} onClick={() => onPick(n.id)}>
      <span className="tchev" />{shownNum(n) ? <span className="tnum">{shownNum(n)}</span> : <I n={n.is_inbox ? "inbox" : "folder"} />}<span className="tname ell">{n.name}</span>
      {n.id === value && <I n="check" s />}</button>)}
  </div>;
}

// ---------------------------------------------------------------- the folder panel (staff)
/** What one firm (group) ends up with on a folder, as the server worked it out. */
export const effOf = (room: any, folderId: string | null | undefined, groupId: string): string | null =>
  folderId ? room.effective?.find((e: any) => e.folder_id === folderId && e.group_id === groupId)?.level ?? null : null;
/** What is set on the folder itself for a firm: "" when nothing is (same as the parent folder, or no access at the top). */
export const ownOf = (room: any, folderId: string, groupId: string): string => room.perms?.find((p: any) => p.folder_id === folderId && p.group_id === groupId)?.level ?? "";
/** Whether a firm's entry on a folder reaches the folders inside it (029). True when there is no entry. */
export const reachOf = (room: any, folderId: string, groupId: string): boolean => room.perms?.find((p: any) => p.folder_id === folderId && p.group_id === groupId)?.subfolders !== false;
/** What a folder inside another gets for a firm when it has no entry of its own ("Same as {parent}"). */
export const inheritOf = (room: any, folderId: string, groupId: string): string | null =>
  room.effective?.find((e: any) => e.folder_id === folderId && e.group_id === groupId)?.inherit ?? null;
/** Whether any firm outside Surge can see a folder at all. */
export const seenOutside = (room: any, folderId: string) => (room.effective || []).some((e: any) => e.folder_id === folderId && e.level);

const NAMES: Record<string, string> = { none: "No access", view: "View only", edit: "Edit", upload: "Upload", download_marked: LEVELS.download_marked, download_original: LEVELS.download_original };
type Opt = [string, string, string?] | "-";
/** The quiet level select (Menu / Folder access): a check on the current choice; an inherited value shows muted. */
export function LevelPick({ value, shown, inherited, options, label, disabled, wide, noEdit, onPick, extra }: {
  value: string; shown: string; inherited: boolean; options: Opt[]; label: string; disabled?: boolean; wide?: boolean; noEdit?: boolean; onPick: (v: string) => void; extra?: MenuItem[] }) {
  const items: MenuItem[] = [...options.map((o): MenuItem => o === "-" ? "-" : o[0] === "edit" && noEdit && value !== "edit" ? { label: o[1], off: true, sub: NO_EDIT, fn: () => {} }
    : { label: o[1], hint: o[2], check: o[0] === value, fn: () => { if (o[0] !== value) onPick(o[0]); } }), ...(extra || [])];
  return <MenuButton className={"qsel" + (inherited ? " inh" : "") + (wide ? " w" : "")} menuClass="lvl" label={`${label}: ${shown}`} items={items} disabled={disabled}
    title={disabled ? "Your role cannot change who can see what" : undefined}><span className="ell">{shown}</span><I n="down" s /></MenuButton>;
}

/** A firm's access on a folder. A folder inside another offers "Same as {that folder}". A level set here
 *  also says how far it reaches: the folder and everything inside, or only the files in it (029). */
export function AccessPick({ room, fo, g, disabled, reload, parentName }: { room: any; fo: any; g: any; disabled?: boolean; reload: () => void; parentName?: string }) {
  const act = useAct();
  const sub = !!fo.parent_id, own = ownOf(room, fo.id, g.id), reach = reachOf(room, fo.id, g.id);
  const value = !sub && own === "none" ? "" : own;
  const parent = sub ? inheritOf(room, fo.id, g.id) : null;
  const opts: Opt[] = [...(sub ? [["", `Same as ${parentName || "the folder above"}`, NAMES[parent || "none"]] as Opt, "-" as Opt] : []),
    ["none", "No access"], ["view", "View only"], ["edit", "Edit"], ["upload", "Upload", "Send only"]];
  const granted = value !== "" && value !== "none";
  const level = value === "" ? NAMES[sub ? parent || "none" : "none"] : NAMES[value] || value;
  const shown = granted && !reach ? `${level === "View only" ? "View" : level}, files only` : level;
  const pick = async (v: string) => {
    const lvl = v === "" ? null : !sub && v === "none" ? null : v;
    const msg = v === "" ? `${g.name}: ${NAMES[parent || "none"]} on ${fo.name}, same as ${parentName || "the folder above"}.` : `${g.name}: ${NAMES[v]} on ${fo.name}.`;
    if (await act(() => api.put(`/folders/${fo.id}/perms/${g.id}`, { level: lvl }), msg)) reload();
  };
  const setReach = async (subfolders: boolean) => {
    if (subfolders === reach) return;
    if (await act(() => api.put(`/folders/${fo.id}/perms/${g.id}`, { level: value, subfolders }),
      subfolders ? `${g.name}: ${NAMES[value]} on ${fo.name} and everything inside.` : `${g.name}: ${NAMES[value]} on the files in ${fo.name} only.`)) reload();
  };
  const extra: MenuItem[] = granted ? ["-",
    { label: `${fo.name} and everything inside`, sub: REACH_ALL, check: reach, fn: () => setReach(true) },
    { label: `Only files in ${fo.name}`, sub: REACH_FILES, check: !reach, fn: () => setReach(false) }] : [];
  return <LevelPick value={sub ? value : value || "none"} shown={shown} inherited={value === "" || (!sub && value === "none")} options={opts} label={`${g.name} on ${fo.name}`} disabled={disabled}
    wide={granted && !reach} noEdit={!may(room.can, "share.edit")} onPick={pick} extra={extra} />;
}

/** Folder or room alerts: email me when someone outside Surge opens, downloads or uploads. Saves on click. */
export function AlertBoxes({ room, folderId, reload, inline }: { room: any; folderId: string | null; reload: () => void; inline?: boolean }) {
  const act = useAct();
  const cur = (room.alerts || []).find((a: any) => (a.folder_id || null) === folderId) || { on_open: false, on_download: false, on_upload: false };
  const [st, setSt] = useState(cur);
  useEffect(() => { setSt(cur); }, [cur.on_open, cur.on_download, cur.on_upload, folderId]);    // eslint-disable-line
  const flip = async (k: string, on: boolean) => {
    const was = st, next = { ...st, [k]: on };
    setSt(next);
    if (await act(() => api.put("/alerts", { room_id: room.room.id, folder_id: folderId, on_open: next.on_open, on_download: next.on_download, on_upload: next.on_upload }))) reload();
    else setSt(was);
  };
  return <div className={"alerts" + (inline ? " inl" : "")}><div className="ah">Email me when someone</div>
    <div className="abody">{([["on_open", "Opens a file"], ["on_download", "Downloads"], ["on_upload", "Uploads"]] as const).map(([k, l]) =>
      <label key={k} className="abox"><input type="checkbox" checked={!!st[k]} onChange={e => flip(k, e.target.checked)} /><span>{l}</span></label>)}</div>
  </div>;
}

/** The right column for a folder: who can see it (each firm, and inside a firm each person), downloads, alerts. */
export function FolderDetails({ fo, room, reload, menu }: { fo: FNode; room: any; reload: () => void; menu?: MenuItem[] }) {
  const act = useAct();
  const manage = may(room.can, "people.access");
  const [open, setOpen] = useState<Set<string>>(new Set());
  const people = useLoad<any[]>(() => api.get(`/folders/${fo.id}/people`), [fo.id, room], `/folders/${fo.id}/people`);
  const parent = fo.parent;
  const own = room.downloads_set?.[fo.id];
  const dlSet = own !== undefined && own !== null;
  const setDl = async (v: string) => { if (await act(() => api.patch(`/folders/${fo.id}`, { downloads: v === "" ? null : v === "on" }),
    v === "on" ? `Outside people can download marked PDFs from ${fo.name}.` : v === "off" ? `Downloads are off in ${fo.name}.` : `${fo.name} now follows ${parent?.name || "the folder above"} for downloads.`)) reload(); };
  const groups = room.groups || [];
  const line = [parent && `In ${parent.name}`, [plural(fo.count, "file"), fo.below ? plural(fo.below, "folder") : ""].filter(Boolean).join(", "), fo.bytes ? size(fo.bytes) : ""].filter(Boolean).join(" · ");
  return <>
    <div className="fdh"><span className="t"><h3>{fo.name}</h3><div className="meta">{line}</div></span>
      {menu && menu.some(Boolean) && <MenuButton className="btn sm ic ghost" label={`More for ${fo.name}`} items={menu}><I n="more" /></MenuButton>}</div>
    <div className="fsec"><h4>Who can see this folder</h4>
      {parent && <div className="fsub">Levels in grey follow {parent.name}.</div>}
      {groups.map((g: any) => {
        const ps = (people.data || []).filter(p => (p.group_ids || []).includes(g.id)), isOpen = open.has(g.id), apart = ps.some(p => p.own !== null && p.own !== undefined);
        const firm = effOf(room, fo.id, g.id);
        const flip = () => setOpen(s => { const n = new Set(s); n.has(g.id) ? n.delete(g.id) : n.add(g.id); return n; });
        return <div key={g.id} className={"firm2" + (isOpen ? " open" : "")}>
          <div className="farow">
            <Avatar sm name={g.name} org={g.name} />
            <span className="t"><span className="fname"><span className="ell">{g.name}</span>{apart && <span className="apart" title="Someone in this firm is set differently" />}</span>
              <button className="fpl" aria-expanded={isOpen} onClick={flip}>{plural(g.people, "person", "people")}<I n="chev" s /></button></span>
            <AccessPick room={room} fo={fo} g={g} disabled={!manage} reload={reload} parentName={parent?.name} />
          </div>
          <div className="fpeople"><div>
            {people.data === null ? <div className="pp"><Skel kind="line" n={2} /></div> : !ps.length ? <div className="faint pp pe">Nobody in this firm yet</div> :
              ps.map(p => { const set = p.own !== null && p.own !== undefined;
                return <div key={p.account_id} className="pprow">
                  <Avatar sm name={p.name} org={g.name} />
                  <span className="t"><span className="ell pn">{p.name}</span><small>{set ? "Set here" : p.member_status === "invited" ? "Same as firm · invited" : "Same as firm"}</small></span>
                  <LevelPick value={set ? p.own : ""} shown={set ? NAMES[p.own] : NAMES[firm || "none"]} inherited={!set} label={`${p.name} on ${fo.name}`} disabled={!manage} noEdit={!may(room.can, "share.edit")}
                    options={[["", "Same as firm", NAMES[firm || "none"]], "-", ["none", "No access"], ["view", "View only"], ["edit", "Edit"]]}
                    onPick={async v => { if (await act(() => api.put(`/folders/${fo.id}/people/${p.account_id}`, { level: v || null }),
                      v ? `${p.name}: ${NAMES[v]} on ${fo.name}. The rest of ${g.name} stays ${NAMES[firm || "none"]}.` : `${p.name} now has the same access as ${g.name} on ${fo.name}.`)) { people.reload(); reload(); } }} />
                </div>; })}
          </div></div>
        </div>; })}
      {!groups.length && <div className="mute">No outside groups yet. Use Invite people to add the first one.</div>}
    </div>
    {!fo.is_inbox && <div className="fsec"><div className="fdl"><h4>Downloads</h4>
      {!parent ? <div className="seg2" role="radiogroup" aria-label="Downloads">{([["off", "Off"], ["on", "Marked PDF"]] as const).map(([v, l]) =>
        <button key={v} role="radio" aria-checked={(v === "on") === !!fo.downloads} className={(v === "on") === !!fo.downloads ? "on" : ""} disabled={!manage}
          onClick={() => { if ((v === "on") !== !!fo.downloads) setDl(v === "on" ? "on" : ""); }}>{l}</button>)}</div>
        : <LevelPick wide value={dlSet ? (own ? "on" : "off") : ""} shown={(dlSet ? own : parent.downloads) ? "Marked PDF" : "Off"} inherited={!dlSet} label="Downloads" disabled={!manage}
          options={[["", `Same as ${parent.name}`, parent.downloads ? "Marked PDF" : "Off"], "-", ["off", "Off"], ["on", "Marked PDF"]]} onPick={setDl} />}</div>
      {parent && !dlSet && <div className="fsub">Same as {parent.name}</div>}
      {fo.downloads && <div className="fsub">Outside people get a PDF with their own mark.</div>}
    </div>}
    <div className="fsec"><AlertBoxes room={room} folderId={fo.id} reload={reload} /></div>
  </>;
}

