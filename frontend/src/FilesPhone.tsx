// Files on a phone (design/figma/PHONE_SPEC.md section 5, Google Drive iOS): one folder per screen with the
// folder as the large title and back to the parent, the search field under it, a sort row with the list or
// grid switch, then folders and files as rows (icon, name, one grey line, ⋮ for a file). + in the nav bar
// adds, ⋯ holds the folder's actions, a long press or ⋯ > Select picks files and the tab bar becomes the
// action bar. Details is a pushed page. FilesTab (Files.tsx) keeps every rule and request; this only draws.
import React, { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { go } from "./App";
import { needsReply } from "./Comments";
import { ancestors, FNode, shownNum, SHARED } from "./Folders";
import { PhoneSearch } from "./Search";
import { Thumb, TypeIcon } from "./Share";
import { cancelUpload } from "./Uploads";
import { ActionSheet, ago, Avatar, Disclosure, Empty, fmtDate, I, ListGroup, ListRow, MenuButton, MenuItem, MidName, plural, PushPage, Screen, size, Skel, useLoad, when, whenSettled } from "./ui";

/** A long press (iOS and Android) or a right click: runs `fn` and swallows the click that follows. */
export function useLongPress(fn: (() => void) | null) {
  const t = useRef(0), at = useRef<{ x: number; y: number } | null>(null), fired = useRef(false);
  const stop = () => { clearTimeout(t.current); at.current = null; };
  useEffect(() => () => clearTimeout(t.current), []);
  if (!fn) return { fired, on: {} };
  return { fired, on: {
    onTouchStart: (e: React.TouchEvent) => { fired.current = false; const p = e.touches[0]; at.current = { x: p.clientX, y: p.clientY };
      clearTimeout(t.current); t.current = window.setTimeout(() => { fired.current = true; at.current = null; navigator.vibrate?.(10); fn(); }, 480); },
    onTouchMove: (e: React.TouchEvent) => { const p = e.touches[0], a = at.current; if (a && Math.hypot(p.clientX - a.x, p.clientY - a.y) > 8) stop(); },
    onTouchEnd: stop, onTouchCancel: stop,
    onContextMenu: (e: React.MouseEvent) => { e.preventDefault(); if (!fired.current) { fired.current = true; fn(); } },
  } };
}

const NOTPUB: Record<string, string> = { unpublished: "Not published", review: "Needs review", blocked: "Held", checking: "Preparing" };
const route = (rid: string, id?: string | null) => `room/${rid}/files${id ? "/" + id : ""}`;
const folderLine = (n: FNode) => {
  const what = n.count ? plural(n.count, "file") : n.kids.length ? plural(n.kids.length, "folder") : "Empty";
  return [shownNum(n), what, n.modified ? `Updated ${when(n.modified)}` : ""].filter(Boolean).join(" · ");
};

/** Everything FilesTab works out for the open folder, and what it can do. */
export type PF = {
  r: any; rid: string; isStaff: boolean; staff: boolean; ro: boolean; va: any; exitView: () => void; enterView: (g: any) => void;
  tree: { roots: FNode[]; byId: Map<string, FNode> }; fo?: FNode; folder: string; subs: FNode[]; files: any[]; empty: boolean; loading: boolean;
  sort: [string, number]; sortBy: (k: string) => void; view: "grid" | "list"; setView: (v: "grid" | "list") => void;
  counts: Record<string, any[]>; numFile: (f: any) => string; internal: (id: string) => boolean; pickable: (f: any) => boolean;
  canUpload: boolean; canUploadTo: (n?: FNode | null) => boolean; can: (p: string) => boolean;
  openFile: (f: any) => void; open: (id: string, page?: number, side?: string, name?: string) => void; openDoc: (d: any) => void;
  download: (f: any) => Promise<any> | void; upText: (f: any) => string; upOf: (f: any) => any; liveUp: Map<string, any>; moved: Set<string>;
  setDialog: (d: any) => void; publish: (id: string, on: boolean) => void; star: (b: any, on: boolean) => void; removeFiles: (ids: string[]) => void;
  checked: Set<string>; setChecked: (s: Set<string>) => void; bulkDownload: (fs: any[]) => void;
  uploadPick: (to: string) => void; scanPick: (to: string) => void; newFolder: (parent: string) => void;
  dupGroups: any[][]; reload: () => void; mine: (q: any) => any; homeFolder: (f: any) => any; extras: (f: any) => React.ReactNode; versions: (f: any) => React.ReactNode;
  toast: (m: string) => void; retry: (uploadId: string) => void; editable: (f: any) => boolean;
};

// A sheet row that opens another sheet, page or alert waits until the sheet's own back step has landed,
// or that landing closes the new layer at once. Rows that need the tap itself (file picker, clipboard,
// download) run straight away.
const NOW = new Set(["download", "upload", "scan", "link"]);
const afterBack = (items: MenuItem[]): MenuItem[] => items.map(it => it && typeof it === "object" && "fn" in it && it.fn && !NOW.has((it as any).icon || "")
  ? { ...it, fn: () => whenSettled(it.fn!) } : it);

export function PhoneFiles(F: PF) {
  const { r, rid, isStaff, staff, ro, va, tree, fo, folder, subs, files, can } = F;
  const [selecting, setSelecting] = useState(false);
  const [sheet, setSheet] = useState<null | { items: MenuItem[]; title?: React.ReactNode }>(null);
  const [details, setDetails] = useState<null | { f?: any; n?: FNode }>(null);
  const [searching, setSearching] = useState(false);
  const [dups, setDups] = useState(false);
  const [lit, setLit] = useState<string | null>(null);
  useEffect(() => { setSelecting(false); F.setChecked(new Set()); }, [folder]);   // eslint-disable-line
  useEffect(() => { if (!F.checked.size && selecting && !files.some(F.pickable)) setSelecting(false); }, [files]);   // eslint-disable-line
  // a link to one file (#/room/<id>/files/<file>) shows its folder with the file lit for a moment
  const focusFile = useRef<string | null>(null);
  useEffect(() => { const id = location.hash.split("/")[4]; if (id && !tree.byId.has(id) && r.files.some((x: any) => x.id === id) && focusFile.current !== id) { focusFile.current = id; setLit(id); setTimeout(() => setLit(null), 1600); } });

  const parent = fo?.parent || null;
  const title = fo ? fo.name : "Files";
  const sub = fo ? [shownNum(fo), r.room.name].filter(Boolean).join(" · ") : r.room.name;
  const back = fo ? { label: parent ? parent.name : "Files", to: route(rid, parent?.id), exact: true } : { label: isStaff ? "Rooms" : "Home", to: "", exact: true };
  const pickables = files.filter(F.pickable);
  const chosen = files.filter((f: any) => F.checked.has(f.id));

  // ---- the file's ⋮ sheet (spec: Share, Download, Move, Details and activity, Remove; buyers: Download, Ask a question, Details)
  const ready = (f: any) => !["blocked", "checking"].includes(f.status);
  const fileItems = (f: any): MenuItem[] => {
    const live = F.liveUp.get(f.id);
    const upload: MenuItem[] = f.status === "checking" ? [
      live && ["uploading", "queued", "asking"].includes(live.stage) && { label: "Cancel upload", icon: "x", fn: () => cancelUpload(live) },
      staff && F.upOf(f)?.stage === "failed" && f.upload?.id && can("files.upload") && { label: "Try again", icon: "history", fn: () => F.retry(f.upload.id) }] : [];
    if (ro) return [f.can_download && { label: "Download", icon: "download", fn: () => F.download(f) }, { label: "Details and activity", icon: "info", fn: () => setDetails({ f }) }];
    if (staff) return [...upload,
      can("files.share") && ready(f) && { label: "Share", icon: "share", fn: () => F.setDialog({ kind: "share", file: f.id }) },
      ready(f) && { label: "Download", icon: "download", fn: () => F.download(f) },
      can("files.upload") && f.status !== "checking" && { label: "Move", icon: "folder", fn: () => F.setDialog({ kind: "move", ids: [f.id], to: f.folder_id }) },
      { label: "Details and activity", icon: "info", fn: () => setDetails({ f }) },
      can("files.delete") && { label: "Remove", icon: "trash", danger: true, fn: () => F.removeFiles([f.id]) }];
    return [...upload,
      f.can_download && { label: "Download", icon: "download", fn: () => F.download(f) },
      r.can_ask !== false && f.questions !== false && ready(f) && { label: "Ask a question", icon: "msg", fn: () => F.open(f.id, undefined, "comments") },
      { label: "Details and activity", icon: "info", fn: () => setDetails({ f }) }];
  };
  const more = (f: any) => setSheet({ items: afterBack(fileItems(f)), title: f.name });

  // ---- + and ⋯ in the nav bar
  const addItems: MenuItem[] = ro ? [] : [
    !!fo && F.canUpload && { label: "Upload files", icon: "upload", fn: () => F.uploadPick(folder) },
    staff && can("files.upload") && (!fo || fo.id !== SHARED) && { label: "New folder", icon: "folderplus", fn: () => F.newFolder(folder) },
    !!fo && F.canUpload && { label: "Scan a document", icon: "scan", fn: () => F.scanPick(folder) }];
  const copyLink = () => navigator.clipboard?.writeText(`${location.origin}/#/${route(rid, fo?.id)}`).then(() => F.toast("Link copied. Only people with access can open it."));
  // Seeing the folder as a firm sees it: one row here, the firms in a second sheet (a long list would push the rest off screen)
  const vaChoices: MenuItem[] = [{ label: "Surge (you, everything)", check: !va, fn: F.exitView },
    ...(r.groups || []).map((g: any) => ({ label: g.name, check: va?.g.id === g.id, fn: () => va?.g.id === g.id ? undefined : F.enterView(g) }))];
  const vaItems: MenuItem[] = isStaff && (r.groups || []).length ? [{ label: "View as", icon: "eye", hint: va ? va.g.name : "Surge",
    fn: () => setSheet({ title: "Show this folder as", items: vaChoices }) }] : [];
  const folderItems = [
    !!fo && staff && can("people.access") && fo.id !== SHARED && { label: "Share", icon: "share", fn: () => F.setDialog({ kind: "share", folder: fo.id }) },
    pickables.length > 0 && { label: "Select", icon: "check", fn: () => setSelecting(true) },
    pickables.length > 0 && { label: pickables.length === 1 ? "Download" : `Download all ${pickables.length}`, icon: "download", fn: () => F.bulkDownload(pickables) },
    !!fo && { label: "Folder details", icon: "info", fn: () => setDetails({ n: fo }) },
    !!fo && staff && can("files.upload") && fo.id !== SHARED && { label: "Rename", icon: "edit", fn: () => F.setDialog({ kind: "renamefolder", n: fo, name: fo.name }) },
    !!fo && !ro && fo.id !== SHARED && { label: fo.starred ? "Remove from starred" : "Add to starred", icon: "star", fn: () => F.star({ folder_id: fo.id }, !fo.starred) },
    isStaff && { label: "Copy link", icon: "link", fn: copyLink },
    staff && !fo && F.dupGroups.length > 0 && { label: "Duplicates", icon: "copy", hint: String(F.dupGroups.length), fn: () => setDups(true) },
    ...(vaItems.length ? ["-" as MenuItem, ...vaItems] : []),
    !!fo && staff && can("files.delete") && fo.id !== SHARED && "-",
    !!fo && staff && can("files.delete") && fo.id !== SHARED && { label: "Delete folder", icon: "trash", danger: true, off: fo.count > 0 || fo.kids.length > 0, hint: fo.count > 0 || fo.kids.length > 0 ? "Not empty" : undefined, fn: () => F.setDialog({ kind: "rmfolder", n: fo }) },
  ].map(x => x || false) as MenuItem[];
  const actions = <>
    {addItems.some(Boolean) && <MenuButton className="nb" label={fo ? `Add to ${fo.name}` : "Add"} sheetTitle={fo ? `Add to ${fo.name}` : "Add to Files"} items={afterBack(addItems)}><I n="plus" /></MenuButton>}
    {folderItems.some(x => x && x !== "-") && <MenuButton className="nb" label={fo ? `${fo.name}, folder actions` : "Files actions"} sheetTitle={title} items={afterBack(folderItems)}><I n="more" /></MenuButton>}
  </>;

  // ---- sort row
  const SORTN: Record<string, string> = { num: "Number", name: "Name", modified: "Last modified", size: "Size", status: "Status" };
  const sortItems: MenuItem[] = [{ head: "Sort by" }, ...Object.entries(SORTN).filter(([k]) => k !== "status" || staff).map(([k, l]) => ({ label: l, check: F.sort[0] === k,
    sub: F.sort[0] === k ? (F.sort[1] > 0 ? (k === "modified" ? "Oldest first" : k === "size" ? "Smallest first" : "In order") : (k === "modified" ? "Newest first" : k === "size" ? "Largest first" : "Reversed")) : undefined,
    fn: () => F.sortBy(k) })), { note: "Pick the current one again to reverse it." }];
  const sortRow = <div className="pfsort">
    <MenuButton className="pfsb" label={`Sort by ${SORTN[F.sort[0]] || "Number"}`} sheetTitle="Sort" items={sortItems}>
      <span>{SORTN[F.sort[0]] || "Number"}</span><I n={F.sort[1] > 0 ? "up" : "down"} s /></MenuButton>
    <span className="grow" />
    <button className="pfvt" aria-label={F.view === "list" ? "Show as grid" : "Show as list"} onClick={() => F.setView(F.view === "list" ? "grid" : "list")}><I n={F.view === "list" ? "grid" : "list"} /></button>
  </div>;

  // ---- rows
  const fileLine = (f: any) => {
    if (f.status === "checking") return F.upText(f);
    const mod = f.updated_at || f.created_at;
    const st = staff && f.status !== "published" ? (F.moved.has(f.id) && f.status === "unpublished" ? "Not published after the move" : NOTPUB[f.status] || f.status)
      : staff && f.scan_hold ? "Not scanned yet" : `Updated ${when(mod)}`;
    return [st, f.bytes ? size(f.bytes) : ""].filter(Boolean).join(" · ");
  };
  const tileLine = (f: any) => f.status === "checking" ? F.upText(f) : staff && f.status !== "published" ? NOTPUB[f.status] || f.status : "";   // the design tile is the name alone; only a state worth knowing adds a line
  const toggle = (id: string) => { const n = new Set(F.checked); n.has(id) ? n.delete(id) : n.add(id); F.setChecked(n); };
  const startSelect = (f: any) => { if (!F.pickable(f)) return; setSelecting(true); F.setChecked(new Set([f.id])); };
  const tapFile = (f: any) => selecting ? (F.pickable(f) && toggle(f.id)) : F.openFile(f);
  const tapFolder = (n: FNode) => { if (!selecting) go(route(rid, n.id)); };
  const folderIcon = (n: FNode) => n.is_inbox ? "inbox" : n.id === SHARED ? "users" : "folder";

  const list = <div className="pfl" role="list">
    {subs.map(n => <FolderRow key={n.id} n={n} icon={folderIcon(n)} line={folderLine(n)} lock={staff && F.internal(n.id)} dim={selecting} onTap={() => tapFolder(n)} />)}
    {files.map((f: any) => <FileRow key={f.id} f={f} line={fileLine(f)} selecting={selecting} on={F.checked.has(f.id)} pickable={F.pickable(f)} lit={lit === f.id}
      threads={F.counts[f.id] || []} onTap={() => tapFile(f)} onMore={() => more(f)} onLong={F.pickable(f) && !selecting ? () => startSelect(f) : null}
      progress={f.status === "checking" ? F.liveUp.get(f.id) : null} />)}
  </div>;
  const grid = <div className="pfg">
    {subs.map(n => <button key={n.id} className={"pft fo" + (selecting ? " dim" : "")} onClick={() => tapFolder(n)} aria-label={`${n.name}, folder`}>
      <span className="pftb"><I n={folderIcon(n)} /></span>
      <span className="pftn"><span className="ell">{n.name}</span>{staff && F.internal(n.id) && <I n="lock" s />}</span></button>)}
    {files.map((f: any) => <FileTile key={f.id} f={f} selecting={selecting} on={F.checked.has(f.id)} pickable={F.pickable(f)} line={tileLine(f)}
      onTap={() => tapFile(f)} onMore={() => more(f)} onLong={F.pickable(f) && !selecting ? () => startSelect(f) : null} />)}
  </div>;
  const emptyEl = <div className="pfempty"><span className="pfei"><I n={fo ? "folder" : "grid"} /></span>
    <b>{fo ? "This folder is empty" : isStaff ? "No folders yet" : "Nothing is shared with you yet"}</b>
    <span>{addItems.some(Boolean) ? `Tap + to ${fo && F.canUpload ? "upload files or add a folder" : "add a folder"}.` : fo ? "Files appear here when Surge adds them." : "Surge will let you know when there is something to read."}</span></div>;
  const hidden = va?.data?.hidden;

  return <>
    <Screen key={folder || "root"} title={title} large sub={sub} back={back} actions={selecting ? undefined : actions} className={"pfiles" + (selecting ? " selm" : "")}
      below={<div className="pfsr"><button className="pfsf" onClick={() => setSearching(true)} aria-label={`Search in ${fo ? fo.name : r.room.name}`}><I n="search" /><span className="ell">Search in {fo ? fo.name : r.room.name}</span></button></div>}>
      {va && <div className="pfva" role="status"><I n="eye" s /><span className="t"><b className="ell">Viewing as {va.g.name}</b>
        {hidden && <small className="ell">Hidden from them: {[plural(hidden.folders, "folder"), plural(hidden.unpublished, "unpublished file")].join(", ")}</small>}</span>
        <button className="pfvx" onClick={F.exitView}>Exit</button></div>}
      {!F.empty && !F.loading && sortRow}
      {F.loading ? <div className="pfpad"><Skel kind="row" n={5} /></div> : F.empty ? emptyEl : F.view === "grid" ? grid : list}
      {staff && !fo && F.dupGroups.length > 0 && !F.empty && <div className="pfl pfx"><ListRow icon="copy" title="Duplicates" value={String(F.dupGroups.length)} chevron onClick={() => setDups(true)} /></div>}
    </Screen>
    {selecting && <>
      <div className="pselh" role="toolbar" aria-label="Selection">
        <button className="shbtn" onClick={() => F.setChecked(F.checked.size === pickables.length ? new Set() : new Set(pickables.map((f: any) => f.id)))}>{F.checked.size === pickables.length && pickables.length ? "Select none" : "Select all"}</button>
        <b className="ell">{F.checked.size ? `${F.checked.size} selected` : "Select files"}</b>
        <button className="shbtn pri" onClick={() => { setSelecting(false); F.setChecked(new Set()); }}>Done</button></div>
      <nav className="pabar" aria-label="Selected files">
        {staff && can("files.share") && <ABtn icon="userplus" label="Share" off={chosen.length !== 1 || !ready(chosen[0])} onClick={() => F.setDialog({ kind: "share", file: chosen[0].id })} />}
        {staff && can("files.upload") && <ABtn icon="folder" label="Move" off={!chosen.length} onClick={() => F.setDialog({ kind: "move", ids: chosen.map((f: any) => f.id), to: folder })} />}
        <ABtn icon="download" label="Download" off={!chosen.some((f: any) => F.pickable(f) && ready(f))} onClick={() => F.bulkDownload(chosen.filter((f: any) => F.pickable(f) && ready(f)))} />
        {staff && can("files.delete") && <ABtn icon="trash" label="Remove" danger off={!chosen.length} onClick={() => F.removeFiles(chosen.map((f: any) => f.id))} />}
      </nav></>}
    {sheet && <ActionSheet items={sheet.items} title={sheet.title} onClose={() => setSheet(null)} />}
    {searching && <PhoneSearch room={{ id: rid, name: r.room.name }} folder={fo ? { id: fo.id, name: fo.name } : null} onClose={() => setSearching(false)}
      within={(fid: string | null | undefined) => { if (!fo) return true; for (let n = fid ? tree.byId.get(fid) : undefined; n; n = n.parent || undefined) if (n.id === fo.id) return true; return false; }}
      numOf={(h: any) => h.folder ? tree.byId.get(h.id)?.num || "" : (() => { const f = r.files.find((x: any) => x.id === h.id); return f ? F.numFile(f) : ""; })()}
      pathOf={(h: any) => { const n = h.folder ? tree.byId.get(h.id)?.parent : h.folder_id ? tree.byId.get(h.folder_id) : null; return n ? [...ancestors(n), n].map(a => a.name) : h.folder ? [] : null; }}
      onFolder={(id: string) => go(route(rid, id))} openDoc={F.openDoc} />}
    {details && <PhoneDetails F={F} item={details} onClose={() => setDetails(null)} />}
    {dups && <PushPage title="Duplicates" back={{ label: title }} onBack={() => setDups(false)} className="pdet">
      <div className="pfdup">{F.dupGroups.map(g => <section key={g[0].sha256}>
        <h3 className="lgh">{plural(g.length, "identical file")} · {size(g[0].bytes)}</h3>
        <div className="pfl">{g.map((f: any) => { const n = tree.byId.get(f.folder_id);
          return <FileRow key={f.id} f={f} line={n ? [...ancestors(n), n].map(a => a.name).join(" › ") : ""} selecting={false} on={false} pickable={false} threads={[]}
            onTap={() => F.openFile(f)} onMore={() => more(f)} onLong={null} progress={null} />; })}</div></section>)}
        {!F.dupGroups.length && <Empty title="No duplicates">No two files in this room are the same.</Empty>}</div>
    </PushPage>}
  </>;
}

const ABtn = ({ icon, label, off, danger, onClick }: { icon: string; label: string; off?: boolean; danger?: boolean; onClick: () => void }) =>
  <button className={"pab" + (danger ? " d" : "")} disabled={off} onClick={onClick}><I n={icon} /><span>{label}</span></button>;

function FolderRow({ n, icon, line, lock, dim, onTap }: { n: FNode; icon: string; line: string; lock: boolean; dim: boolean; onTap: () => void }) {
  return <button className={"pfr fo" + (dim ? " dim" : "")} role="listitem" onClick={onTap} aria-label={`${n.name}, folder`}>
    <span className="pfi fo"><I n={icon} /></span>
    <span className="pftx"><span className="pfn ell">{n.name}{n.starred && <I n="star" s />}</span><span className="pfs ell">{line}</span></span>
    {lock && <span className="pflock" title="Only Surge can see this folder"><I n="lock" s /></span>}
    <span className="pfch"><I n="chev" /></span>
  </button>;
}

function FileRow({ f, line, selecting, on, pickable, lit, threads, onTap, onMore, onLong, progress }: { f: any; line: string; selecting: boolean; on: boolean; pickable: boolean; lit?: boolean;
  threads: any[]; onTap: () => void; onMore: () => void; onLong: (() => void) | null; progress: any }) {
  const lp = useLongPress(onLong);
  const pct = progress?.stage === "uploading" && progress.bytes ? Math.round(100 * progress.sent / progress.bytes) : null;
  return <div className={"pfr" + (on ? " on" : "") + (lit ? " lit" : "") + (f.status === "checking" ? " pend" : "") + (selecting && !pickable ? " dim" : "")} role="listitem">
    <button className="pfhit" aria-label={f.name} aria-pressed={selecting ? on : undefined} {...lp.on}
      onClick={() => { if (lp.fired.current) { lp.fired.current = false; return; } onTap(); }} />
    {selecting && <span className={"pfck" + (on ? " on" : "")} aria-hidden>{on && <I n="check" s />}</span>}
    <span className="pfi"><TypeIcon kind={f.kind} name={f.name} size={28} /></span>
    <span className="pftx"><span className="pfn"><MidName name={f.name} />{f.starred && <I n="star" s />}</span>
      <span className="pfs ell">{line}{threads.length > 0 && <span className={"pfc" + (threads.some(needsReply) ? " need" : "")}> · {plural(threads.length, "comment")}</span>}</span>
      {pct !== null && <span className="pfpb"><i style={{ width: `${pct}%` }} /></span>}</span>
    {!selecting && (progress && ["uploading", "queued", "asking"].includes(progress.stage)
      ? <button className="pfm x" aria-label={`Cancel ${f.name}`} onClick={() => cancelUpload(progress)}><I n="x" /></button>
      : <button className="pfm" aria-label={`More for ${f.name}`} onClick={onMore}><I n="more" /></button>)}
  </div>;
}

function FileTile({ f, selecting, on, pickable, line, onTap, onMore, onLong }: { f: any; selecting: boolean; on: boolean; pickable: boolean; line: string; onTap: () => void; onMore: () => void; onLong: (() => void) | null }) {
  const lp = useLongPress(onLong);
  return <div className={"pft" + (on ? " on" : "") + (selecting && !pickable ? " dim" : "") + (f.status === "checking" ? " pend" : "")}>
    <button className="pfhit" aria-label={f.name} aria-pressed={selecting ? on : undefined} {...lp.on}
      onClick={() => { if (lp.fired.current) { lp.fired.current = false; return; } onTap(); }} />
    <span className="pftb"><Thumb f={f} h={112} /><span className="pftty"><TypeIcon kind={f.kind} name={f.name} size={16} /></span></span>
    {selecting && <span className={"pfck" + (on ? " on" : "")} aria-hidden>{on && <I n="check" s />}</span>}
    <span className="pftn"><span className="pftt"><span className="ell" title={f.name}>{f.name}</span>{line && <small className="ell">{line}</small>}</span>
      {!selecting && <button className="pfm" aria-label={`More for ${f.name}`} onClick={onMore}><I n="more" /></button>}</span>
  </div>;
}

// ---------------------------------------------------------------- Details and activity (pushed)
const TYPE: Record<string, string> = { pdf: "PDF", docx: "Word", doc: "Word", xlsx: "Excel", xls: "Excel", csv: "Spreadsheet", pptx: "PowerPoint", ppt: "PowerPoint", png: "Image", jpg: "Image", jpeg: "Image", txt: "Text", md: "Text" };
const typeOf = (f: any) => TYPE[(f.kind || (f.name.split(".").pop() || "")).toLowerCase()] || (f.kind || "File").toUpperCase();
const LV: Record<string, string> = { view: "View only", edit: "Edit", upload: "Upload only", none: "No access", download_marked: "View only", download_original: "View only" };

function PhoneDetails({ F, item, onClose }: { F: PF; item: { f?: any; n?: FNode }; onClose: () => void }) {
  const { r, rid, staff, can } = F;
  const f = item.f ? r.files.find((x: any) => x.id === item.f.id) || item.f : null, n = item.n ? F.tree.byId.get(item.n.id) || item.n : null;
  const [versions, setVersions] = useState(false);
  const who = useLoad<any>(() => !staff ? Promise.resolve(null) : api.get(f ? `/files/${f.id}/share` : `/folders/${n!.id}/share`).catch(() => null), [f?.id, n?.id, staff, r], null);
  const reading = useLoad<any[]>(() => staff && f && f.status === "published" && can("oversight.activity") ? api.get(`/files/${f.id}/reading`).catch(() => []) : Promise.resolve([]), [f?.id, staff], null);
  const access = (() => {
    const d = who.data; if (!d) return null;
    const gs = (d.groups || []).filter((g: any) => g.level && g.level !== "none").map((g: any) => g.name);
    const ps = f ? (d.entries || []).filter((e: any) => e.account_id && !e.hidden).map((e: any) => e.name) : (d.people || []).filter((p: any) => p.level && p.level !== "none").map((p: any) => p.name);
    return { gs, ps };
  })();
  const accessLine = access ? [access.gs.length ? plural(access.gs.length, "firm") : "", access.ps.length ? plural(access.ps.length, "person", "people") : ""].filter(Boolean).join(" · ") || "Surge only" : "";
  const home = f ? F.tree.byId.get(f.folder_id) : n?.parent;
  const where = home ? [...ancestors(home), home] : [];
  const goFolder = (id?: string) => { onClose(); go(route(rid, id)); };
  const seeAll = staff && can("oversight.activity") && <ListRow icon="activity" title="Show all activity" chevron onClick={() => { onClose(); go(`room/${rid}/activity/${f?.id || n?.id}`); }} />;
  const people = Object.values((reading.data || []).reduce((m: any, x: any) => { const p = m[x.email] || (m[x.email] = { ...x, pages: 0, sheets: 0 });
    if (x.sheet_no) p.sheets++; else p.pages++; return m; }, {})) as any[];

  if (n) {
    const yours = n.can_upload && !n.my_level ? "Send only" : LV[n.my_level || "none"] || "No access";
    return <PushPage title="Details" back={{ label: n.name }} onBack={onClose} className="pdet">
      <div className="pdh"><span className="pdi fo"><I n={n.is_inbox ? "inbox" : "folder"} /></span><h2>{n.name}</h2>
        <div className="pdm">{[n.count ? plural(n.count, "file") : "No files", n.kids.length ? plural(n.kids.length, "folder") : "", n.bytes ? size(n.bytes) : ""].filter(Boolean).join(" · ")}</div></div>
      <ListGroup>
        <ListRow title="Location" value={where.length ? where[where.length - 1].name : r.room.name} chevron={where.length > 0} onClick={where.length ? () => goFolder(where[where.length - 1].id) : undefined} />
        {shownNum(n) && <ListRow title="Number" value={shownNum(n)} />}
        {n.modified && <ListRow title="Updated" value={when(n.modified)} />}
      </ListGroup>
      {staff ? <ListGroup head="Who can see it">
        <ListRow title={access === null ? "Loading" : access.gs.length || access.ps.length ? names3([...access.gs, ...access.ps]) : "Surge only"} sub={accessLine || undefined}
          chevron={can("people.access") && n.id !== SHARED} onClick={can("people.access") && n.id !== SHARED ? () => F.setDialog({ kind: "share", folder: n.id }) : undefined} />
      </ListGroup> : <ListGroup head={F.va ? "Their access" : "Your access"}><ListRow title={yours} value={n.my_level && !F.va ? `Downloads ${n.downloads ? "on" : "off"}` : undefined} /></ListGroup>}
      {seeAll && <ListGroup head="Activity">{seeAll}</ListGroup>}
    </PushPage>;
  }
  if (!f) return null;
  const mod = f.updated_at || f.created_at;
  const lone = f.folder_id === SHARED, hf = F.homeFolder(f);
  const askFolder = !staff && lone && hf ? F.mine({ folder_id: hf.id }) : null, askEdit = !staff ? F.mine({ file_id: f.id, want: "edit" }) : null;
  const status = staff && f.status !== "published" ? NOTPUB[f.status] || f.status : "";
  const th = F.counts[f.id] || [];
  return <PushPage title="Details" back={{ label: where.length ? where[where.length - 1].name : "Files" }} onBack={onClose} className="pdet">
    <div className="pdh"><span className="pdi"><TypeIcon kind={f.kind} name={f.name} size={48} /></span><h2>{f.name}</h2>
      <div className="pdm">{[typeOf(f), f.pages ? plural(f.pages, "page") : "", f.bytes ? size(f.bytes) : "", status].filter(Boolean).join(" · ")}</div>
      {ready(f) && <div className="pdb"><button className="btn dark" onClick={() => { onClose(); F.openFile(f); }}>Open</button>
        {(staff || f.can_download) && <button className="btn" onClick={() => F.download(f)}><I n="download" />Download</button>}</div>}</div>
    {staff && f.status === "blocked" && <div className="pdnote"><I n="alert" s /><span><b>Held:</b> {f.block_reason}</span></div>}
    <ListGroup>
      <ListRow title="Location" value={where.length ? where[where.length - 1].name : r.room.name} chevron={!!home} onClick={home ? () => goFolder(home.id) : undefined} />
      {F.numFile(f) && <ListRow title="Number" value={F.numFile(f)} />}
      <ListRow title="Updated" value={when(mod)} sub={f.modified_by ? `by ${f.modified_by}` : undefined} />
      <ListRow title={staff ? "Uploaded" : "Added"} value={fmtDate(f.created_at)} sub={staff && f.added_by ? `by ${f.added_by}` : undefined} />
      {staff && ready(f) && <ListRow title="Versions" value={f.version > 1 ? `Version ${f.version}` : "1"} chevron onClick={() => setVersions(true)} />}
    </ListGroup>
    {staff ? <ListGroup head="Who can see it">
      <ListRow title={access === null ? "Loading" : access.gs.length || access.ps.length ? names3([...access.gs, ...access.ps]) : `Same as ${f.folder || home?.name || "its folder"}`}
        sub={accessLine || undefined} chevron={can("files.share") && ready(f)} onClick={can("files.share") && ready(f) ? () => F.setDialog({ kind: "share", file: f.id }) : undefined} />
      {can("files.publish") && ["published", "unpublished", "review"].includes(f.status) && <ListRow title="Published" sub={f.status === "published" ? "People with access can open it" : "Only Surge can see it"}>
        <button className={"pswi" + (f.status === "published" ? " on" : "")} role="switch" aria-checked={f.status === "published"} aria-label="Published" onClick={() => F.publish(f.id, f.status !== "published")}><i /></button></ListRow>}
    </ListGroup> : <ListGroup head={F.va ? "Their access" : "Your access"}>
      <ListRow title={f.my_edit ? "Edit" : LV[f.my_level || "view"] || "View only"} value={`Downloads ${f.can_download ? "on" : "off"}`} />
      {lone && hf && <ListRow icon="folder" title={askFolder ? `Asked for ${hf.name} ${fmtDate(askFolder.created_at)}` : `Ask for all of ${hf.name}`} disabled={!!askFolder}
        onClick={askFolder ? undefined : () => F.setDialog({ kind: "ask", want: "view", target: { folder_id: hf.id }, name: hf.name })} />}
      {f.my_level === "view" && !f.my_edit && <ListRow icon="edit" title={askEdit ? `Edit access asked ${fmtDate(askEdit.created_at)}` : "Request edit access"} disabled={!!askEdit}
        onClick={askEdit ? undefined : () => F.setDialog({ kind: "ask", want: "edit", target: { file_id: f.id }, name: f.name })} />}
    </ListGroup>}
    {(th.length > 0 || (ready(f) && (staff || r.can_ask !== false))) && <ListGroup head={staff ? "Comments" : "Questions"}>
      <ListRow icon="msg" title={th.length ? plural(th.length, "thread") : staff ? "No comments yet" : "No questions yet"} sub={th.some(needsReply) ? `${th.filter(needsReply).length} waiting for a reply` : undefined}
        chevron={ready(f)} onClick={ready(f) ? () => { onClose(); F.open(f.id, undefined, "comments"); } : undefined} /></ListGroup>}
    {staff && can("oversight.activity") && <ListGroup head="Activity">
      {f.status !== "published" ? <ListRow title="Nobody outside Surge can open it yet" /> : reading.data === null ? <div className="pdpad"><Skel kind="line" n={2} /></div>
        : !people.length ? <ListRow title="Nobody outside Surge has opened it yet" /> : people.slice(0, 5).map(p => <ListRow key={p.email} lead={<Avatar sm name={p.name} org={p.org} />}
          title={`${p.name} read it`} sub={[p.org, p.pages ? `${p.pages} of ${f.pages} pages` : "", p.sheets ? plural(p.sheets, "sheet") : "", ago(p.last_visit)].filter(Boolean).join(" · ")} />)}
      {seeAll}</ListGroup>}
    {staff && ready(f) && <div className="pdextra"><Disclosure id="pfiles:extras" title="File checks" summary="What was checked and removed">{F.extras(f)}</Disclosure></div>}
    <ListGroup>
      {staff && can("files.upload") && f.status !== "checking" && <ListRow icon="edit" title="Rename" onClick={() => F.setDialog({ kind: "rename", f, name: f.name.replace(/\.[^.]+$/, "") })} />}
      {staff && can("files.share") && f.status === "published" && <ListRow icon="mail" title="Notify people" onClick={() => F.setDialog({ kind: "notify", f })} />}
      {staff && can("requests.manage") && !["blocked", "removed"].includes(f.status) && <ListRow icon="list" title="Add to request" onClick={() => F.setDialog({ kind: "toreq", f })} />}
      {staff && can("files.edit") && F.editable(f) && f.status !== "checking" && <ListRow icon="edit" title="Edit" onClick={() => { onClose(); F.open(f.id, undefined, "edit"); }} />}
      {!F.ro && <ListRow icon="star" title={f.starred ? "Remove from starred" : "Add to starred"} onClick={() => F.star({ file_id: f.id }, !f.starred)} />}
      {staff && can("files.delete") && <ListRow icon="trash" title="Remove" danger onClick={() => { onClose(); F.removeFiles([f.id]); }} />}
    </ListGroup>
    {versions && <PushPage title="Versions" back={{ label: "Details" }} onBack={() => setVersions(false)} className="pdet pdvp"><div className="pdvers">{F.versions(f)}</div></PushPage>}
  </PushPage>;
}
const ready = (f: any) => !["blocked", "checking"].includes(f.status);
const names3 = (xs: string[]) => xs.length <= 3 ? xs.join(", ") : `${xs.slice(0, 2).join(", ")} and ${xs.length - 2} more`;
