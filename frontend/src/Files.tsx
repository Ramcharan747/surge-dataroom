// The Files tab, Files v2 (design/figma/FILES_V2_SPEC.md): the folder tree on the left; on the right the
// page search, a toolbar (breadcrumb, New, Share, View as, list or grid, details) and the folder's
// folders and files as a grid of first pages or as a list. The details pane slides in beside it.
// View as redraws the page with what one firm sees, read-only, as the server works it out.
import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { ACCEPT, FileIcon, pathOf, RequestDialog, ShareDialog, splitName, Thumb, TypeIcon } from "./Share";
import { api } from "./api";
import { Doc, go } from "./App";
import { ancestors, buildTree, desktopFolder, drag, endDrag, filePrefix, FNode, folderDrop, FolderPicker, FolderTree, fromDesktop, MAX_DEPTH, Picked, plural, readDrop, readPicked, seenOutside, SHARED, startDrag, within, Zone } from "./Folders";
import { needsReply } from "./Comments";
import { editable, NewDocument } from "./Editor";
import { PageSearch, SearchHandle } from "./Search";
import { isArchive, refuseArchives, retryUpload, startUpload, stageText, uploadBatch, useUploads } from "./Uploads";
import { comparable, openCompare, warmEdit } from "./links";
import { AddToRequest } from "./Requests";
import { MidName, ago, Avatar, Check, ContextMenu, dur, Empty, fmtDate, fmtDateTime, fmtFull, I, LEVELS, may, MenuButton, MenuItem, Modal, size, Skel, useAct, useDownload, useLoad, useToast, when, usePhone, confirmBox, goBack } from "./ui";
import { PhoneFiles } from "./FilesPhone";
import { FileBranchesSection, historyOf, newBranchOn, openAs } from "./Branches";   // package J: the Branches section (B11)

const STATUS: Record<string, string> = { published: "Published", unpublished: "Unpublished", review: "Needs review", blocked: "Held", checking: "Preparing" };
const LV: Record<string, string> = { view: "View only", edit: "Edit", upload: "Upload only", none: "No access", download_marked: "View only", download_original: "View only" };
const TYPE: Record<string, string> = { pdf: "PDF", docx: "Word", doc: "Word", xlsx: "Excel", xls: "Excel", csv: "Spreadsheet", pptx: "PowerPoint", ppt: "PowerPoint", png: "Image", jpg: "Image", jpeg: "Image", txt: "Text", md: "Text" };
const typeOf = (f: any) => TYPE[(f.kind || splitName(f.name)[1].slice(1) || "").toLowerCase()] || (f.kind || "File").toUpperCase();
const SORTS: Record<string, (f: any) => any> = {
  num: () => 0,
  name: f => f.name.toLowerCase(), status: f => ["review", "blocked", "checking", "unpublished", "published"].indexOf(f.status),
  size: f => f.bytes || 0, by: f => (f.added_by || "").toLowerCase(), modified: f => f.updated_at || f.created_at || "",
};
const FSORTS: Record<string, (n: FNode) => any> = { num: () => 0, name: n => n.name.toLowerCase(), size: n => n.bytes, modified: n => n.modified || "", status: n => n.count };
const saved = (k: string, d: string) => { try { return localStorage.getItem(k) || d; } catch { return d; } };
const keep = (k: string, v: string) => { try { localStorage.setItem(k, v); } catch { /* private window */ } };
const savedSort = (): [string, number] => { const [k, d] = saved("vdr.sort", "").split(":"); return k in SORTS ? [k, d === "desc" ? -1 : 1] : ["num", 1]; };
/** "Today, 09:40", "Yesterday, 17:05", or the date and time. */
const dayTime = (iso?: string | null) => {
  if (!iso) return "";
  const t = fmtDateTime(iso).split(", ").pop() || "", d = new Date(iso), now = new Date(), y = new Date(now.getTime() - 864e5);
  const same = (a: Date, b: Date) => fmtDate(a.toISOString()) === fmtDate(b.toISOString());
  return same(d, now) ? `Today, ${t}` : same(d, y) ? `Yesterday, ${t}` : fmtDateTime(iso);
};
const names = (xs: string[]) => xs.length <= 1 ? xs.join("") : `${xs.slice(0, -1).join(", ")} and ${xs[xs.length - 1]}`;
type Up = { file: File; to: string };
type VA = { g: any; data: any | null };
let vaTaken = 0;                       // a View as asked for from another tab starts once, not on every return to Files

export function FilesTab({ room: r, threads, reload, open, openDoc, side, pending, focus, onSide, viewAsFirst }: {
  room: any; threads: any[]; reload: () => void; open: (id: string, page?: number, side?: string, name?: string) => void; openDoc: (d: Doc) => void;
  side: HTMLElement | null; pending: { folder: string; files: File[]; n: number } | null; focus?: string; onSide?: (on: boolean) => void; viewAsFirst?: any }) {
  const act = useAct(), toast = useToast(), rid = r.room.id, isStaff = r.is_staff, phone = usePhone();
  const can = (p: string) => may(r.can, p);

  // ---- View as: the page as one firm sees it, read-only
  const [va, setVa] = useState<VA | null>(null);
  const vaRef = useRef<VA | null>(null); vaRef.current = va;
  const leave = (g: any) => fetch(`/api/groups/${g.id}/preview/exit`, { method: "POST", keepalive: true, credentials: "same-origin", headers: { "x-requested-with": "dataroom" } }).catch(() => {});
  const enterView = (g: any) => {
    if (vaRef.current?.g.id === g.id) return;
    if (vaRef.current) leave(vaRef.current.g);
    setVa({ g, data: null }); setChecked(new Set()); setSel(null);
    api.get(`/groups/${g.id}/preview`).then(d => setVa(v => v && v.g.id === g.id ? { g, data: d } : v)).catch(e => { toast(e.message, { bad: true }); setVa(null); });
  };
  const exitView = () => { if (vaRef.current) { leave(vaRef.current.g); setVa(null); setSel(null); } };
  useEffect(() => { if (viewAsFirst && isStaff && viewAsFirst.n !== vaTaken) { vaTaken = viewAsFirst.n; enterView(viewAsFirst); } }, [viewAsFirst]);    // eslint-disable-line
  useEffect(() => {                          // leaving the Files tab, or the page, ends it
    const bye = () => { if (vaRef.current) leave(vaRef.current.g); };
    window.addEventListener("pagehide", bye);
    return () => { window.removeEventListener("pagehide", bye); bye(); };
  }, []);
  const ro = !!va, staff = isStaff && !ro;                 // staff controls, unless viewing as a firm
  const src = useMemo(() => {
    if (!va?.data) return { folders: r.folders, files: r.files };
    return {
      folders: va.data.folders.map((f: any, k: number) => ({ ...f, position: k, is_inbox: f.level === "upload", my_level: f.level, can_upload: false, downloads: false, starred: false })),
      files: va.data.files.map((f: any) => ({ ...f, status: "published", starred: false, my_level: f.level, can_download: /^download/.test(f.level || ""), created_at: f.updated_at })),
    };
  }, [va, r.folders, r.files]);

  const tree = useMemo(() => buildTree(src.folders, src.files), [src]);
  const itemCount = useMemo(() => new Map<string, number>(src.folders.map((f: any) => [f.id, f.item_count ?? 0])), [src]);
  const [folderS, setFolder] = useState<string>(() => tree.roots[0]?.id || "");
  // On a phone the folder is the route (#/room/<id>/files/<folder>): one folder per screen, back is the browser's back.
  const phoneFolder = !focus ? "" : tree.byId.has(focus) ? focus : (r.files.find((x: any) => x.id === focus)?.folder_id ?? "");
  const folder = phone ? (tree.byId.has(phoneFolder) ? phoneFolder : "") : folderS;
  const [sel, setSel] = useState<string | null>(null);                 // the item whose details show
  const [checked, setChecked] = useState<Set<string>>(new Set());       // files picked for the selection bar
  const anchor = useRef<string | null>(null);
  const [view, setViewS] = useState<"grid" | "list">(() => phone ? (saved("vdr.pview", "list") === "grid" ? "grid" : "list") : saved("vdr.view", "grid") === "list" ? "list" : "grid");
  const [details, setDetailsS] = useState(() => saved("vdr.details", "0") === "1");
  const setView = (v: "grid" | "list") => { setViewS(v); keep(phone ? "vdr.pview" : "vdr.view", v); };     // a phone keeps its own (a list unless picked)
  const setDetails = (on: boolean) => { setDetailsS(on); keep("vdr.details", on ? "1" : "0"); };
  const [bulkBusy, setBulkBusy] = useState("");
  const [over, setOver] = useState<false | { folder: string | null | false }>(false);
  const [dropOn, setDropOn] = useState<string | null>(null);
  const [dragging, setDragging] = useState<string[]>([]);
  const [gone, setGone] = useState<Set<string>>(new Set());             // moved away: fading out
  const [dialog, setDialog] = useState<any>(null);
  const [ctx, setCtx] = useState<{ x: number; y: number; items: MenuItem[] } | null>(null);
  const treeKey = `vdr:tree:${rid}`;
  const [openSet, setOpenSet] = useState<Set<string>>(() => { try { return new Set(JSON.parse(localStorage.getItem(treeKey) || "[]")); } catch { return new Set(); } });
  const [renaming, setRenaming] = useState<string | null>(null);
  const [creating, setCreating] = useState<string | null>(null);
  const [sort, setSortS] = useState<[string, number]>(savedSort);
  const [moved, setMoved] = useState<Set<string>>(new Set());
  const [dups, setDups] = useState(false);                              // staff: the Duplicates list instead of a folder
  const [cur, setCur] = useState<string | null>(null);                  // keyboard focus in the content
  const pick = useRef<HTMLInputElement>(null), pickDir = useRef<HTMLInputElement>(null), upTo = useRef(""), scan = useRef<HTMLInputElement>(null);
  const lastSel = useRef<any>(null);
  const body = useRef<HTMLDivElement>(null), mainRef = useRef<HTMLDivElement>(null), search = useRef<SearchHandle>(null);
  const [narrowW, setNarrowW] = useState(false);
  useLayoutEffect(() => {
    const el = mainRef.current; if (!el) return;
    const ro2 = new ResizeObserver(() => setNarrowW(el.clientWidth < 760)); ro2.observe(el);
    return () => ro2.disconnect();
  }, []);
  const narrow = narrowW || details;
  // a long path: View as folds to its eye first, before the crumbs fold (the Empty folder, deep frame)
  const crbRef = useRef<HTMLElement>(null);
  const [tight, setTight] = useState(false);
  useLayoutEffect(() => { setTight(false); }, [folder, narrow, va?.g.id]);
  useLayoutEffect(() => { const el = crbRef.current; if (!tight && el && [...el.querySelectorAll<HTMLElement>(".ell")].some(x => x.scrollWidth > x.clientWidth + 1)) setTight(true); });

  const setOpen = (fn: (s: Set<string>) => Set<string>) => setOpenSet(s => { const n = fn(new Set(s)); if (!ro) keep(treeKey, JSON.stringify([...n])); return n; });
  const toggleOpen = (id: string, on?: boolean) => setOpen(s => { (on ?? !s.has(id)) ? s.add(id) : s.delete(id); return s; });
  /** Open a folder: it opens in the tree, and so does every folder above it. "" is the room itself. */
  const go2 = (id: string) => {
    if (phone) { if (id !== folder) go(`room/${rid}/files${id ? "/" + id : ""}`); return; }
    setFolder(id); setSel(null); setChecked(new Set()); setCur(null); setDups(false);
    const n = tree.byId.get(id); if (n) setOpen(s => { ancestors(n).forEach(a => s.add(a.id)); if (n.kids.length) s.add(id); return s; });
  };
  useEffect(() => { const n = tree.byId.get(folder); if (n?.kids.length && !focus) setOpen(s => { s.add(n.id); return s; }); }, []);   // eslint-disable-line
  useEffect(() => { if (folder && !tree.byId.has(folder)) setFolder(tree.roots[0]?.id || ""); }, [tree, folder]);
  useEffect(() => { setChecked(c => { const ids = new Set(src.files.map((f: any) => f.id)); const n = new Set([...c].filter(x => ids.has(x))); return n.size === c.size ? c : n; }); }, [src.files]);
  const took = useRef(0);
  useEffect(() => { if (pending && pending.n !== took.current) { took.current = pending.n; go2(pending.folder); sendFiles(pending.files.map(file => ({ file, to: pending.folder }))); } }, [pending]);   // eslint-disable-line
  useEffect(() => {                           // a link to one file or folder (#/room/<id>/files/<file or folder>) opens it
    if (!focus || phone) return;
    if (tree.byId.has(focus)) { go2(focus); return; }
    const f = r.files.find((x: any) => x.id === focus); if (f) { go2(f.folder_id); setSel(f.id); }
  }, [focus]);   // eslint-disable-line
  useEffect(() => { onSide?.(details); }, [details, onSide]);
  // uploads move through their stages in the background: the list follows (debounced, so a folder of files is one refresh)
  const sessionUps = useUploads();
  const liveUp = useMemo(() => new Map(sessionUps.filter(x => x.fileId).map(x => [x.fileId!, x])), [sessionUps]);
  useEffect(() => {
    let t = 0;
    const on = (e: Event) => { const d = (e as CustomEvent).detail || {}; if (!d.roomId || d.roomId === rid) { clearTimeout(t); t = window.setTimeout(reload, 250); } };
    window.addEventListener("vdr:uploads", on);
    return () => { window.removeEventListener("vdr:uploads", on); clearTimeout(t); };
  }, [rid, reload]);
  const hasPending = r.files.some((f: any) => f.status === "checking" && f.upload && !["failed", "cancelled"].includes(f.upload.stage) && !liveUp.has(f.id));
  useEffect(() => {                          // someone else's upload in progress (another tab, a colleague): look again now and then
    if (!hasPending) return;
    const t = window.setInterval(() => { if (document.visibilityState === "visible") reload(); }, 4000);
    return () => clearInterval(t);
  }, [hasPending, reload]);

  const fo = folder ? tree.byId.get(folder) : undefined;
  // identical files (same bytes as uploaded): staff only; the server sends the hash to staff alone
  const dupGroups = useMemo(() => {
    const by = new Map<string, any[]>();
    if (isStaff) for (const f of r.files) if (f.sha256 && !["removed", "blocked", "checking"].includes(f.status)) by.set(f.sha256, [...(by.get(f.sha256) || []), f]);
    return [...by.values()].filter(g => g.length > 1).sort((a, b) => b.length - a.length || b[0].bytes - a[0].bytes || a[0].name.localeCompare(b[0].name));
  }, [r.files, isStaff]);
  const showDups = dups && staff;
  const pickable = (f: any) => staff || (!ro && f.can_download);
  const counts = useMemo(() => Object.fromEntries(r.files.map((f: any) => [f.id, threads.filter(t => t.file_id === f.id)])), [r.files, threads]);
  const canUploadTo = (n?: FNode | null) => !ro && !!n && n.id !== SHARED && (isStaff ? can("files.upload") : n.can_upload);
  const canUpload = canUploadTo(fo), canMove = staff && can("files.upload");
  const internal = (id: string) => !seenOutside(r, id);
  // numbers: the folder's own, then the folders in it, then its files in the order they were added
  const numFile = useCallback((f: any) => {
    const n = tree.byId.get(f.folder_id), p = filePrefix(n);
    if (!p || !n) return "";
    const here = src.files.filter((x: any) => x.folder_id === f.folder_id);
    return `${p}.${n.kids.filter(k => k.num).length + here.findIndex((x: any) => x.id === f.id) + 1}`;
  }, [tree, src.files]);
  const here = src.files.filter((f: any) => f.folder_id === folder && !gone.has(f.id));
  const sorter = (get: (x: any) => any, d: number) => (a: any, b: any) => { const x = get(a), y = get(b); return (x > y ? 1 : x < y ? -1 : 0) * d || a.name.localeCompare(b.name); };
  const kids = fo ? fo.kids : folder ? [] : tree.roots;
  // the number order is the order the folder holds them in (folders by position, files as added); reversed on a second click
  const byNum = sort[0] === "num";
  const subs = byNum ? (sort[1] > 0 ? kids : kids.slice().reverse()) : kids.slice().sort(sorter(FSORTS[sort[0]] || FSORTS.name, sort[1]));
  const files = byNum ? (sort[1] > 0 ? here : here.slice().reverse()) : here.slice().sort(sorter(SORTS[sort[0]] || SORTS.name, sort[1]));
  const shownPick = files.filter(pickable);
  const pickCol = staff || files.some(pickable);
  const chosen = src.files.filter((f: any) => checked.has(f.id));
  const allOn = shownPick.length > 0 && shownPick.every((f: any) => checked.has(f.id)), someOn = shownPick.some((f: any) => checked.has(f.id));
  const order = [...subs.map(n => n.id), ...files.map((f: any) => f.id)];
  const isFolder = (id: string) => tree.byId.has(id);
  const sortBy = (k: string) => { const s: [string, number] = sort[0] === k ? [k, -sort[1]] : [k, k === "modified" || k === "size" ? -1 : 1];
    setSortS(s); keep("vdr.sort", `${s[0]}:${s[1] > 0 ? "asc" : "desc"}`); };
  const sh = (k: string, label: string) => { const on = sort[0] === k;
    return <button className={"sh " + (on ? "on" : "")} aria-label={label ? undefined : "Number"} onClick={() => sortBy(k)} aria-sort={on ? (sort[1] > 0 ? "ascending" : "descending") : undefined}>
      {label}<span className="sarr"><I n={(on ? sort[1] > 0 : !(k === "modified" || k === "size")) ? "up" : "down"} s /></span></button>; };

  // ---- selection: a click selects; Cmd or Ctrl-click adds or removes; Shift-click takes a range
  const range = (a: string, b: string) => { const ids = files.filter(pickable).map((f: any) => f.id), i = ids.indexOf(a), j = ids.indexOf(b);
    return i < 0 || j < 0 ? [b] : ids.slice(Math.min(i, j), Math.max(i, j) + 1); };
  const toggle = (id: string, on: boolean, e: { shiftKey: boolean }) => {
    setChecked(c => { const n = new Set(c); if (e.shiftKey && anchor.current) range(anchor.current, id).forEach(x => on ? n.add(x) : n.delete(x)); else on ? n.add(id) : n.delete(id); return n; });
    anchor.current = id;
  };
  const all = (on: boolean) => setChecked(on ? new Set(shownPick.map((f: any) => f.id)) : new Set());
  const clear = () => { setChecked(new Set()); anchor.current = null; };
  const choose = (id: string, e?: { shiftKey?: boolean; metaKey?: boolean; ctrlKey?: boolean }) => {
    setCur(id);
    const f = !isFolder(id) && src.files.find((x: any) => x.id === id);
    if (f && pickable(f) && e && (e.metaKey || e.ctrlKey)) {
      setChecked(c => { const n = new Set(c); if (!n.size && sel && sel !== id && !isFolder(sel)) n.add(sel); n.has(id) ? n.delete(id) : n.add(id); return n; });
      anchor.current = id; setSel(id); return;
    }
    if (f && pickable(f) && e?.shiftKey && (anchor.current || sel)) { setChecked(new Set(range(anchor.current || sel!, id))); setSel(id); return; }
    setSel(id); setChecked(new Set()); anchor.current = id;
  };

  // ---- uploads
  /** Send files: each appears in the list at once, greyed, and the uploads panel follows it to Ready.
   *  Two files go at a time, each in parts; nobody waits on a large one. The batch is first compared
   *  with the room: files already here wait in the panel for one answer (Uploads.tsx, uploadBatch). */
  async function upload(items: Up[]) {
    if (!items.length) return;
    let t = 0;
    const appeared = (b: any) => { clearTimeout(t); t = window.setTimeout(reload, 150); if (isStaff && items.length === 1) setSel(b.id); };
    await uploadBatch(items, { roomId: rid, staff: isStaff, canPublish: can("files.publish"), canShare: can("files.share"),
      canVersion: isStaff && can("files.upload"), onBegun: appeared });
  }
  const sendFiles = (items: Up[]) => upload(items.filter(x => canUploadTo(tree.byId.get(x.to))));
  /** A folder dropped or picked becomes folders inside the target (one of the same name is reused). */
  async function sendTree(list: Picked[], to: string) {
    const target = tree.byId.get(to);
    if (!canUploadTo(target) || !list.length) return;
    refuseArchives(list.filter(p => isArchive(p.file.name)).map(p => p.file), rid, isStaff);   // skipped with the reason; the rest go
    list = list.filter(p => !isArchive(p.file.name));
    if (!list.length) return;
    if (!isStaff || !list.some(p => p.path.length)) return upload(list.map(p => ({ file: p.file, to })));
    const made = new Map<string, string>(), items: Up[] = [];
    for (const p of list) {
      let parent = to;
      for (let i = 0; i < p.path.length; i++) {
        const key = p.path.slice(0, i + 1).join("/");
        if (made.has(key)) { parent = made.get(key)!; continue; }
        const name = p.path[i].trim().slice(0, 120);
        const have = r.folders.find((f: any) => f.parent_id === parent && f.name.trim().toLowerCase() === name.toLowerCase());
        const id = have?.id || (await act(() => api.post(`/rooms/${rid}/folders`, { name, parent_id: parent })))?.id;
        if (!id) { made.set(key, parent); continue; }
        made.set(key, id); parent = id;
      }
      items.push({ file: p.file, to: parent });
    }
    if (made.size) { setOpen(s => { s.add(to); return s; }); reload(); }
    await upload(items);
  }
  const uploadPick = (to: string, dir = false) => { upTo.current = to; (dir ? pickDir : pick).current?.click(); };
  const dropUpload = (dt: DataTransfer, to: string) => { readDrop(dt).then(l => sendTree(l, to)); };

  // ---- files
  async function offerNotify(id: string, kind: "publish" | "version") {
    const who = can("files.share") ? await api.get(`/files/${id}/notify`).catch(() => null) : null;
    const n = who?.people?.length || 0;
    const msg = kind === "version" ? "New version added. Readers are offered it." : n ? `Published. ${plural(n, "person", "people")} can open it now.` : "Published. Nobody outside Surge can open it yet.";
    toast(msg, n ? { action: { label: `Notify ${plural(n, "person", "people")}`, fn: () => setDialog({ kind: "notify", f: r.files.find((x: any) => x.id === id) || { id } }) } } : undefined);
  }
  async function publish(id: string, on: boolean) {
    if (!await act(() => api.post(`/files/${id}/${on ? "publish" : "unpublish"}`))) return;
    reload();
    if (!on) { toast("Unpublished. Outside people can no longer open it, even mid-document."); return; }
    setMoved(m => { if (!m.has(id)) return m; const n = new Set(m); n.delete(id); return n; });
    offerNotify(id, "publish");
  }
  const each = async (ids: string[], fn: (id: string) => Promise<any>) => {
    let ok = 0, err = "";
    for (const id of ids) { try { await fn(id); ok++; } catch (e: any) { err = e?.message || "Something went wrong"; } }
    if (err) toast(err, { bad: true });
    return ok;
  };
  const dl = useDownload();
  const download = (f: any) => dl(f.id, isStaff);
  async function bulk(kind: "publish" | "unpublish" | "download") {
    if (kind === "download") { setBulkBusy(`Downloading ${plural(chosen.filter(pickable).length, "file")}`); for (const f of chosen.filter(pickable)) await download(f); setBulkBusy(""); return; }
    const ids = chosen.filter((f: any) => kind === "publish" ? ["unpublished", "review"].includes(f.status) : f.status === "published").map((f: any) => f.id);
    setBulkBusy(`${kind === "publish" ? "Publishing" : "Unpublishing"} ${plural(ids.length, "file")}`);
    const ok = await each(ids, id => api.post(`/files/${id}/${kind}`));
    setBulkBusy("");
    if (ok) { toast(kind === "publish" ? `Published ${plural(ok, "file")}.` : `Unpublished ${plural(ok, "file")}. Outside people can no longer open them.`); if (kind === "publish") setMoved(m => new Set([...m].filter(x => !ids.includes(x)))); }
    clear(); reload();
  }
  async function moveFiles(ids: string[], to: string, undo = false) {
    const from = new Map<string, string>(ids.map(id => [id, r.files.find((f: any) => f.id === id)?.folder_id]).filter(x => x[1] && x[1] !== to) as [string, string][]);
    if (!from.size) return;
    setGone(g => new Set([...g, ...from.keys()]));                       // fade out first, then the list catches up
    const ok = await each([...from.keys()], id => api.patch(`/files/${id}`, { folder_id: to }));
    if (ok) {
      setMoved(m => new Set([...m, ...from.keys()]));
      const name = ok === 1 ? r.files.find((f: any) => f.id === [...from.keys()][0])?.name || "1 file" : plural(ok, "file");
      if (undo) toast(`Moved back. ${ok === 1 ? "It is" : "They are"} unpublished until you publish ${ok === 1 ? "it" : "them"} again.`);
      else toast(`${name} moved to ${tree.byId.get(to)?.name}. ${ok === 1 ? "It is" : "They are"} unpublished.`, { action: { label: "Undo", fn: async () => {
        const back = new Map<string, string[]>(); from.forEach((f, id) => back.set(f, [...(back.get(f) || []), id]));
        for (const [f, list] of back) await moveFiles(list, f, true);
      } } });
    }
    clear(); await reload(); setGone(new Set());
  }
  const star = (b: any, on: boolean) => act(() => api.put("/stars", { ...b, on })).then(x => { if (x) reload(); });
  // this session's own uploads move on every poll of the panel; the room's copy only when it reloads
  const upOf = (f: any) => liveUp.get(f.id) || f.upload;
  const upText = (f: any) => { const u = upOf(f); return u ? stageText(u, isStaff) : "Preparing"; };
  const openFile = (f: any) => f.status === "blocked" ? toast(`Held: ${f.block_reason}`, { bad: true }) : f.status === "checking" ? toast(upOf(f)?.stage === "failed" ? upText(f) : `Not ready yet: ${upText(f)}.`) : open(f.id);
  const mine = (f: any) => (r.my_requests || []).find((q: any) => (f.file_id ? q.file_id === f.file_id : q.folder_id === f.folder_id) && (!f.want || q.want === f.want));
  const homeFolder = (f: any) => f.home_folder_id ? { id: f.home_folder_id, name: f.home_folder_name || "its folder" } : null;   // see FILES_V2 notes: lone files need their folder
  const fileMenu = (f: any): MenuItem[] => {
    if (ro) return [{ label: "Open", icon: "eye", hint: "Enter", fn: () => openFile(f) }, f.can_download && { label: "Download", icon: "download", fn: () => download(f) }];
    if (staff) return [
      { label: "Open", icon: "eye", hint: "Enter", fn: () => openFile(f) },
      !["blocked", "checking"].includes(f.status) && { label: "Download original", icon: "download", fn: () => download(f) },
      can("files.share") && !["blocked", "checking"].includes(f.status) && { label: "Share", icon: "userplus", hint: reqsFor({ file: f.id }) ? `${reqsFor({ file: f.id })} asked` : undefined, fn: () => setDialog({ kind: "share", file: f.id }) },
      can("files.share") && f.status === "published" && { label: "Notify people", icon: "mail", fn: () => setDialog({ kind: "notify", f }) },
      can("requests.manage") && !["blocked", "removed"].includes(f.status) && { label: "Add to request…", icon: "list", fn: () => setDialog({ kind: "toreq", f }) },
      "-",
      can("files.publish") && (f.status === "published" ? { label: "Unpublish", icon: "eyeoff", fn: () => publish(f.id, false) } : ["unpublished", "review"].includes(f.status) && { label: "Publish", icon: "eye", fn: () => publish(f.id, true) }),
      editable(f) && can("files.edit") && { label: "Edit", icon: "edit", warm: () => warmEdit(f), fn: () => open(f.id, undefined, "edit") },
      f.status === "checking" && upOf(f)?.stage === "failed" && f.upload?.id && can("files.upload") && { label: "Try again", icon: "history", fn: () => act(() => retryUpload(f.upload.id)) },
      can("files.upload") && f.status !== "checking" && { label: "Rename", icon: "edit", fn: () => setDialog({ kind: "rename", f, name: splitName(f.name)[0] }) },
      can("files.upload") && f.status !== "checking" && { label: "Move to", icon: "folder", fn: () => setDialog({ kind: "move", ids: [f.id], to: f.folder_id }) },
      { label: f.starred ? "Remove from starred" : "Add to starred", icon: "star", fn: () => star({ file_id: f.id }, !f.starred) },
      can("files.delete") ? "-" : false, can("files.delete") && { label: "Delete", icon: "trash", danger: true, fn: () => setDialog({ kind: "remove", ids: [f.id] }) },
    ];
    const lone = f.folder_id === SHARED, home = homeFolder(f);
    const askFolder = lone && home && mine({ folder_id: home.id }), askEdit = mine({ file_id: f.id, want: "edit" });
    return [
      { label: "Open", icon: "eye", hint: "Enter", fn: () => openFile(f) },
      f.can_download && { label: "Download", icon: "download", fn: () => download(f) },
      { label: f.starred ? "Remove from starred" : "Add to starred", icon: "star", fn: () => star({ file_id: f.id }, !f.starred) },
      (lone && home) || (f.my_level === "view" && !f.my_edit) ? "-" : false,
      lone && home && (askFolder ? { label: `Requested ${fmtDate(askFolder.created_at)}`, icon: "folder", off: true, fn: () => {} }
        : { label: "Ask for the whole folder", icon: "folder", fn: () => setDialog({ kind: "ask", want: "view", target: { folder_id: home.id }, name: home.name }) }),
      f.my_level === "view" && !f.my_edit && (askEdit ? { label: `Requested ${fmtDate(askEdit.created_at)}`, icon: "edit", off: true, fn: () => {} }
        : { label: "Request edit access", icon: "edit", fn: () => setDialog({ kind: "ask", want: "edit", target: { file_id: f.id }, name: f.name }) }),
    ];
  };
  const reqsFor = ({ file, folder: fid }: { file?: string; folder?: string }) => (r.open_requests || []).filter((q: any) => file ? q.file_id === file : q.folder_id === fid).length;

  // ---- folders
  const startNew = (parent: string) => { if (parent) setOpen(s => { const n = tree.byId.get(parent); ancestors(n).forEach(a => s.add(a.id)); s.add(parent); return s; }); setCreating(parent); };
  const folderMenu = (n: FNode, crumb = false): MenuItem[] => {
    if (ro) return [];
    const full = n.count > 0 || n.kids.length > 0;
    if (crumb && staff) return [
      can("files.upload") && { label: "New folder", icon: "folderplus", fn: () => startNew(n.id) },
      can("files.upload") && { label: "Upload files", icon: "upload", fn: () => uploadPick(n.id) },
      can("files.upload") && { label: "Upload folder", icon: "folder", fn: () => uploadPick(n.id, true) },
      "-",
      can("people.access") && { label: "Share", icon: "userplus", fn: () => setDialog({ kind: "share", folder: n.id }) },
      can("files.upload") && { label: "Rename", icon: "edit", fn: () => { setOpen(s => { ancestors(n).forEach(a => s.add(a.id)); return s; }); setRenaming(n.id); } },
    ];
    return staff ? [
      { label: "Open", icon: "folder", fn: () => go2(n.id) },
      can("people.access") && { label: "Share", icon: "userplus", hint: reqsFor({ folder: n.id }) ? `${reqsFor({ folder: n.id })} asked` : undefined, fn: () => setDialog({ kind: "share", folder: n.id }) },
      "-",
      can("files.upload") && { label: "New folder", icon: "folderplus", fn: () => startNew(n.id) },
      can("files.upload") && { label: "Upload files", icon: "upload", fn: () => uploadPick(n.id) },
      can("files.upload") && { label: "Rename", icon: "edit", fn: () => { setOpen(s => { ancestors(n).forEach(a => s.add(a.id)); return s; }); setRenaming(n.id); } },
      { label: n.starred ? "Remove from starred" : "Add to starred", icon: "star", fn: () => star({ folder_id: n.id }, !n.starred) },
      can("files.delete") ? "-" : false,
      can("files.delete") && { label: "Delete folder", icon: "trash", danger: true, off: full, hint: full ? "Not empty" : undefined, fn: () => setDialog({ kind: "rmfolder", n }) },
    ] : [
      { label: "Open", icon: "folder", fn: () => go2(n.id) },
      canUploadTo(n) && { label: "Upload files", icon: "upload", fn: () => uploadPick(n.id) },
      n.id !== SHARED && { label: n.starred ? "Remove from starred" : "Add to starred", icon: "star", fn: () => star({ folder_id: n.id }, !n.starred) },
    ];
  };
  const blankMenu = (): MenuItem[] => ro ? [] : staff && can("files.upload") ? [
    { label: "New folder", icon: "folderplus", hint: "Shift N", fn: () => startNew(folder) },
    !!folder && { label: "Upload files", icon: "upload", fn: () => uploadPick(folder) },
    !!folder && { label: "Upload folder", icon: "folder", fn: () => uploadPick(folder, true) },
    shownPick.length ? "-" : false, shownPick.length ? { label: "Select all", icon: "check", hint: "⌘A", fn: () => all(true) } : false,
  ] : canUpload ? [{ label: "Upload files", icon: "upload", fn: () => uploadPick(folder) }] : [];
  const showMenu = (items: MenuItem[], x: number, y: number) => { if (items.some(it => it && it !== "-")) setCtx({ x, y, items }); };
  const createFolder = async (parent: string, name: string | null) => {
    if (name === null) { setCreating(null); return true; }
    const res = await act(() => api.post(`/rooms/${rid}/folders`, { name, ...(parent ? { parent_id: parent } : {}) }));
    if (!res) return false;
    setCreating(null); if (parent) toggleOpen(parent, true); reload();
    return true;
  };
  const renameFolder = async (n: FNode, name: string | null) => { setRenaming(null); if (name && await act(() => api.patch(`/folders/${n.id}`, { name }))) reload(); };
  const moveFolder = async (id: string, target: FNode, zone: Zone) => {
    const x = tree.byId.get(id); if (!x) return;
    let b: any;
    if (zone === "inside") b = { parent_id: target.id };
    else { const sibs = (target.parent ? target.parent.kids : tree.roots).filter(s => s.id !== id), i = sibs.indexOf(target);
      b = { parent_id: target.parent?.id || "", after_id: zone === "after" ? target.id : sibs[i - 1]?.id || "" }; }
    if (await act(() => api.patch(`/folders/${id}`, b), zone === "inside" ? `Moved ${x.name} into ${target.name}.` : undefined)) { if (zone === "inside") toggleOpen(target.id, true); reload(); }
  };
  const treeKeys = (n: FNode, e: React.KeyboardEvent) => {
    if (e.key === "F2" && canMove) { e.preventDefault(); setRenaming(n.id); }
    if ((e.key === "Delete" || e.key === "Backspace") && staff && can("files.delete")) { e.preventDefault();
      if (n.count || n.kids.length) toast("Only an empty folder can be deleted. Move or remove what is in it first."); else setDialog({ kind: "rmfolder", n }); }
  };
  // drops on a folder (tile, row or crumb): files, a folder, or files from the desktop
  const dropOnto = (n: FNode, key = n.id) => ({
    onDragOver: (e: React.DragEvent) => {
      const ok = drag.kind === "files" ? canMove && !drag.ids.every(id => r.files.find((f: any) => f.id === id)?.folder_id === n.id)
        : drag.kind === "folder" ? canMove && folderDrop(tree, n, "inside") : canUploadTo(n) && fromDesktop(e);
      if (!ok) return; e.preventDefault(); e.stopPropagation(); setOver(false); if (dropOn !== key) setDropOn(key); },
    onDragLeave: (e: React.DragEvent) => { if (!e.currentTarget.contains(e.relatedTarget as Node)) setDropOn(d => d === key ? null : d); },
    onDrop: (e: React.DragEvent) => { if (dropOn !== key) return; e.preventDefault(); e.stopPropagation(); setDropOn(null); setOver(false);
      if (drag.kind === "files") moveFiles(drag.ids, n.id); else if (drag.kind === "folder") moveFolder(drag.ids[0], n, "inside"); else dropUpload(e.dataTransfer, n.id); endDrag(); setDragging([]); },
  });
  const dragFile = (f: any) => ({
    draggable: canMove,
    onDragStart: (e: React.DragEvent) => { const ids = checked.has(f.id) ? [...checked] : [f.id]; startDrag(e, "files", ids, ids.length > 1 ? plural(ids.length, "file") : f.name); setDragging(ids); },
    onDragEnd: () => { endDrag(); setDragging([]); setDropOn(null); },
  });
  const dragFolder = (n: FNode) => ({
    draggable: canMove,
    onDragStart: (e: React.DragEvent) => { startDrag(e, "folder", [n.id], n.name); setDragging([n.id]); },
    onDragEnd: () => { endDrag(); setDragging([]); setDropOn(null); },
  });

  // ---- keyboard in the content: arrows move (the grid in two directions), Enter opens, Backspace goes up
  const elOf = (id: string) => body.current?.querySelector(`[data-id="${id}"]`) as HTMLElement | null;
  const focusItem = (id?: string | null, extend = false) => {
    if (!id) return;
    const el = elOf(id); el?.focus({ preventScroll: true }); el?.scrollIntoView({ block: "nearest" });
    if (extend && !isFolder(id)) { setChecked(c => { const n = new Set(c); if (!n.size && sel && !isFolder(sel)) n.add(sel); n.add(id); return n; }); setSel(id); setCur(id); }
    else choose(id);
  };
  const vertical = (from: string, dir: 1 | -1) => {
    if (view === "list") return order[order.indexOf(from) + dir];
    const els = [...(body.current?.querySelectorAll<HTMLElement>("[data-id]") || [])], a = elOf(from)?.getBoundingClientRect(); if (!a) return;
    const cand = els.map(el => ({ id: el.dataset.id!, r: el.getBoundingClientRect() })).filter(x => dir > 0 ? x.r.top >= a.bottom - 1 : x.r.bottom <= a.top + 1);
    if (!cand.length) return;
    const row = dir > 0 ? Math.min(...cand.map(x => x.r.top)) : Math.max(...cand.map(x => x.r.top));
    const cx = a.left + a.width / 2;
    return cand.filter(x => Math.abs(x.r.top - row) < 4).sort((p, q) => Math.abs(p.r.left + p.r.width / 2 - cx) - Math.abs(q.r.left + q.r.width / 2 - cx))[0]?.id;
  };
  const itemOf = (id: string) => isFolder(id) ? { n: tree.byId.get(id)! } : { f: src.files.find((x: any) => x.id === id) };
  const openItem = (id: string) => { const it = itemOf(id); if (it.n) go2(it.n.id); else if (it.f) openFile(it.f); };
  const menuFor = (id: string): MenuItem[] => { const it = itemOf(id); return it.n ? folderMenu(it.n) : it.f ? fileMenu(it.f) : []; };
  const contentKeys = (e: React.KeyboardEvent) => {
    if ((e.target as HTMLElement).closest("input,select,textarea")) return;
    const c = cur && order.includes(cur) ? cur : null;
    const k = e.key;
    if (k === "ArrowDown" || k === "ArrowUp" || ((k === "ArrowLeft" || k === "ArrowRight") && view === "grid")) {
      e.preventDefault();
      const next = !c ? order[0] : k === "ArrowRight" ? order[order.indexOf(c) + 1] : k === "ArrowLeft" ? order[order.indexOf(c) - 1] : vertical(c, k === "ArrowDown" ? 1 : -1);
      focusItem(next, e.shiftKey); return;
    }
    if (k === "Enter" && c) { e.preventDefault(); openItem(c); return; }
    if (k === "Backspace" && !e.metaKey && !(staff && checked.size)) { e.preventDefault(); if (fo) go2(fo.parent?.id || ""); return; }
    if ((k === "Delete" || k === "Backspace") && checked.size && staff && can("files.delete")) { e.preventDefault(); setDialog({ kind: "remove", ids: [...checked] }); return; }
    if (k === "a" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); all(true); return; }
    if (k === " " && c) { e.preventDefault(); setSel(c); setDetails(!details); return; }
    if ((k === "F10" && e.shiftKey) || k === "ContextMenu") { e.preventDefault(); const b = (c && elOf(c)?.getBoundingClientRect()); if (c && b) showMenu(menuFor(c), b.left + 24, b.top + 24); return; }
    if (k === "N" && e.shiftKey && staff && can("files.upload")) { e.preventDefault(); startNew(folder); return; }
  };
  useEffect(() => {                                       // Esc: clear the selection, then end View as
    const k = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || document.querySelector("#layer .scrim, .menu") || (e.target as HTMLElement).closest?.("input,textarea")) return;
      if (checked.size) { clear(); return; }
      if (sel) { setSel(null); return; }
      if (vaRef.current) exitView();
    };
    window.addEventListener("keydown", k); return () => window.removeEventListener("keydown", k);
  });

  // ---- the breadcrumb: room › … › folder; every crumb takes a drop; the last one opens the folder menu
  const trail = fo ? [...ancestors(fo), fo] : [];
  type Cr = { id: string; name: string; n?: FNode } | { gap: { id: string; name: string }[] };
  const roomCrumb = { id: "", name: r.room.name };
  const crumbs: Cr[] = narrow
    ? (trail.length ? [{ gap: [roomCrumb, ...trail.slice(0, -2).map(n => ({ id: n.id, name: n.name }))] }, ...trail.slice(-2).map(n => ({ id: n.id, name: n.name, n }))] : [roomCrumb])
    : trail.length > 3 ? [roomCrumb, { gap: trail.slice(0, -2).map(n => ({ id: n.id, name: n.name })) }, ...trail.slice(-2).map(n => ({ id: n.id, name: n.name, n }))]
      : [roomCrumb, ...trail.map(n => ({ id: n.id, name: n.name, n }))];
  const lastMenu: MenuItem[] = fo ? (staff ? folderMenu(fo, true) : ro ? [] : ([!!canUploadTo(fo) && { label: "Upload files", icon: "upload", fn: () => uploadPick(fo.id) } as MenuItem,
    fo.id !== SHARED ? { label: fo.starred ? "Remove from starred" : "Add to starred", icon: "star", fn: () => star({ folder_id: fo.id }, !fo.starred) } as MenuItem : false] as MenuItem[]))
    : staff && can("files.upload") ? [{ label: "New folder", icon: "folderplus", fn: () => startNew("") }] as MenuItem[] : [];
  const crumbEl = <nav ref={crbRef} className="crb" aria-label="Where you are">{crumbs.map((c, k) => {
    const last = k === crumbs.length - 1;
    if ("gap" in c) return <span key="gap" className="crp">{k > 0 && <I n="chev" s />}<MenuButton className="crg" label="Hidden folders" items={c.gap.map(x => ({ label: x.name, icon: x.id ? "folder" : "grid", fn: () => go2(x.id) }))}>…</MenuButton></span>;
    const node = c.id ? tree.byId.get(c.id) : undefined, dkey = "crumb:" + c.id;
    const drop = node && !last ? dropOnto(node, dkey) : {};
    return <span key={c.id || "room"} className="crp">{k > 0 && <I n="chev" s />}
      {last ? (lastMenu.some(Boolean) ? <MenuButton className="crc cur" label={`${c.name}, folder actions`} items={lastMenu}><span className="ell">{c.name}</span><I n="down" s /></MenuButton>
        : <span className="crc cur nomenu"><span className="ell">{c.name}</span></span>)
        : <button className={"crc" + (dropOn === dkey ? " drop" : "")} onClick={() => go2(c.id)} {...drop}><span className="ell">{c.name}</span></button>}</span>;
  })}</nav>;

  // ---- toolbar
  const groups: any[] = r.groups || [];
  const vaMenu: MenuItem[] = [{ head: "Show this page as" }, { label: "Surge (you, everything)", check: !va, fn: exitView }, "-",
    ...groups.map(g => va?.g.id === g.id ? { label: g.name, check: true, fn: () => {} } : { label: g.name, icon: "building", fn: () => enterView(g) }),
    groups.length ? { note: "Firms with access to this room" } : { note: "No firms in this room yet" }];
  const newItems: MenuItem[] = [can("files.upload") && { label: "New folder", icon: "folderplus", fn: () => startNew(folder) },
    !!fo && canUpload && { label: "Upload files", icon: "upload", fn: () => uploadPick(folder) }, !!fo && canUpload && { label: "Upload folder", icon: "folder", fn: () => uploadPick(folder, true) }];
  const shareReqs = fo ? reqsFor({ folder: fo.id }) : 0;
  const toolbar = <div className="ftools">
    {crumbEl}<span className="grow" />
    {staff && <>
      {fo && fo.id !== SHARED && can("files.create") ? <NewDocument roomId={rid} folderId={fo.id} compact={narrow} before={newItems} onMade={(x: any) => { reload(); open(x.id, undefined, "edit", x.name); }} />
        : newItems.some(Boolean) && <MenuButton className={narrow ? "btn ic" : "btn"} label="New" title={narrow ? "New" : undefined} items={newItems}><I n="plus" />{!narrow && "New"}</MenuButton>}
      {fo && fo.id !== SHARED && can("people.access") && <button className={narrow ? "btn ic" : "btn"} title={narrow ? "Share" : undefined} aria-label="Share" onClick={() => setDialog({ kind: "share", folder: fo.id })}>
        <I n="userplus" />{!narrow && "Share"}{shareReqs > 0 && <span className="rqn">{shareReqs}</span>}</button>}
      <span className="tsep" /></>}
    {isStaff && <MenuButton className={"vas" + (va ? " on" : "") + (narrow || tight ? " c" : "")} label={va ? `Viewing as ${va.g.name}` : "View as"} title={narrow || tight ? (va ? `Viewing as ${va.g.name}` : "View as") : undefined} menuClass="vam" items={vaMenu}>
      <I n="eye" />{!(narrow || tight) && <span className="ell">{va ? va.g.name : "View as"}</span>}{!(narrow || tight) && <I n="down" s />}</MenuButton>}
    {!isStaff && canUpload && <button className={narrow ? "btn ic" : "btn"} title={narrow ? "Upload" : undefined} onClick={() => uploadPick(folder)}><I n="upload" />{!narrow && "Upload"}</button>}
    <div className="vtog" role="radiogroup" aria-label="View">
      <button role="radio" aria-checked={view === "list"} className={view === "list" ? "on" : ""} title="List" aria-label="List" onClick={() => setView("list")}><I n="list" /></button>
      <button role="radio" aria-checked={view === "grid"} className={view === "grid" ? "on" : ""} title="Grid" aria-label="Grid" onClick={() => setView("grid")}><I n="grid" /></button></div>
    <button className={"dtog" + (details ? " on" : "")} aria-pressed={details} title={details ? "Hide details" : "Show details"} aria-label="Details" onClick={() => setDetails(!details)}><I n="info" /></button>
  </div>;

  // ---- content
  const statusCell = (f: any) => {
    if (moved.has(f.id) && f.status === "unpublished") return <span className="st unpublished">Unpublished<small>after the move</small></span>;
    if (f.status === "checking") { const failed = upOf(f)?.stage === "failed";
      return <span className={"st checking" + (failed ? " failed" : "")} title={upText(f)}>{!failed && <span className="spin" />}<span key={upText(f).replace(/\d+%$/, "")} className="stx">{failed ? "Failed" : upText(f)}</span></span>; }
    if (f.status === "blocked") return <span className="st blocked" title={f.block_reason}>Held<small className="ell">{f.block_reason}</small></span>;
    if (f.scan_hold) return <span className={"st " + f.status + " held2"}>{STATUS[f.status] || f.status}<small>Not scanned yet</small></span>;
    return <span className={"st " + f.status}>{STATUS[f.status] || f.status}</span>;
  };
  const isOn = (id: string) => checked.has(id) || (sel === id && !checked.size);
  const tabFor = (id: string) => (cur ? cur === id : order[0] === id) ? 0 : -1;
  const itemEvents = (id: string) => ({
    "data-id": id, tabIndex: tabFor(id),
    onClick: (e: React.MouseEvent) => { e.stopPropagation(); choose(id, e); },
    onDoubleClick: () => openItem(id),
    onFocus: () => setCur(id),
    onContextMenu: (e: React.MouseEvent) => { e.preventDefault(); e.stopPropagation(); if (!isOn(id)) choose(id); showMenu(menuFor(id), e.clientX, e.clientY); },
  });
  const moreBtn = (id: string, name: string) => <button className="fmore" tabIndex={-1} aria-label={`More for ${name}`} title="More"
    onClick={e => { e.stopPropagation(); if (!isOn(id)) choose(id); const b = e.currentTarget.getBoundingClientRect(); showMenu(menuFor(id), b.right - 200, b.bottom + 4); }} onDoubleClick={e => e.stopPropagation()}><I n="more" /></button>;
  const countOf = (n: FNode) => { const c = itemCount.get(n.id) ?? n.kids.length; return c ? plural(c, "item") : "Empty"; };
  const empty = !subs.length && !files.length;

  const grid = <div className="vgrid">
    {subs.length > 0 && <><div className="fsh">Folders</div>
      <div className="gtiles">{subs.map(n => <div key={n.id} role="button" aria-label={`${n.name}, folder`} className={"ftile" + (isOn(n.id) ? " on" : "") + (dropOn === n.id ? " drop" : "") + (dragging.includes(n.id) ? " dragging" : "")}
        {...itemEvents(n.id)} {...dragFolder(n)} {...dropOnto(n)}>
        <span className="fti"><I n={n.is_inbox ? "inbox" : n.id === SHARED ? "users" : "folder"} /></span>
        <span className="t"><span className="ell" title={n.name}>{n.name}</span><small>{countOf(n)}</small></span>
        {staff && internal(n.id) && <span className="lockd" title="Only Surge can see this folder"><I n="lock" s /></span>}
        {!ro && moreBtn(n.id, n.name)}</div>)}</div></>}
    {files.length > 0 && <><div className="fsh">Files</div>
      <div className="gcards">{files.map((f: any) => <div key={f.id} role="button" aria-label={f.name} className={"fcard" + (isOn(f.id) ? " on" : "") + (dragging.includes(f.id) ? " dragging" : "") + (gone.has(f.id) ? " gone" : "") + (f.status === "checking" ? " pend" : "")}
        {...itemEvents(f.id)} {...dragFile(f)}>
        <Thumb f={f} />
        {f.status === "checking" ? <span className="fveil"><span className="fchip">{upOf(f)?.stage !== "failed" && <span className="spin" />}<span className="stx" key={upText(f).replace(/\d+%$/, "")}>{upOf(f)?.stage === "failed" ? "Failed" : upText(f)}</span></span></span>
          : staff && f.status !== "published" ? <span className="fveil"><span className="fchip"><I n={f.status === "blocked" ? "alert" : "eyeoff"} s />{moved.has(f.id) && f.status === "unpublished" ? "Unpublished after the move" : STATUS[f.status]}</span></span>
          : staff && f.scan_hold ? <span className="fveil"><span className="fchip"><I n="clock" s />Not scanned yet</span></span> : null}
        <div className="fcn"><TypeIcon kind={f.kind} name={f.name} size={20} /><MidName className="nm" name={f.name} />
          {f.starred && <span className="stard" title="Starred"><I n="star" s /></span>}
          {(counts[f.id] || []).length > 0 && <span className={"cbadge " + ((counts[f.id] || []).some(needsReply) ? "need" : "")} title={`${counts[f.id].length} comment threads`}><I n="msg" s />{counts[f.id].length}</span>}
          {moreBtn(f.id, f.name)}</div>
      </div>)}</div></>}
  </div>;

  const list = <table className={"ft v2" + (checked.size ? " picking" : "") + (isStaff ? "" : " out")}><thead className={checked.size ? "hid" : ""}><tr>
    {pickCol && <th className="ckc"><Check on={allOn} some={someOn} label="Select all" onChange={all} /></th>}
    <th className="c-ix">{sh("num", "")}</th>
    <th className="c-nm">{sh("name", "Name")}</th>
    {isStaff && !ro && <th className="c-st">{sh("status", "Status")}</th>}
    <th className="c-sz">{sh("size", "Size")}</th>
    {isStaff && !ro && <th className="c-by">{sh("by", "Added by")}</th>}
    <th className="c-md">{sh("modified", "Modified")}</th></tr></thead>
    <tbody>
      {subs.map(n => <tr key={n.id} className={"row frow" + (isOn(n.id) ? " sel" : "") + (dropOn === n.id ? " drop" : "") + (dragging.includes(n.id) ? " dragging" : "")}
        {...itemEvents(n.id)} {...dragFolder(n)} {...dropOnto(n)}>
        {pickCol && <td className="ckc" />}
        <td className="c-ix">{n.num}</td>
        <td className="c-nm"><span className="fn"><span className="fic fo"><I n={n.is_inbox ? "inbox" : n.id === SHARED ? "users" : "folder"} s /></span><span className="nm" title={n.name}>{n.name}</span>
          <span className="fbad">{n.starred && <span className="stard" title="Starred"><I n="star" s /></span>}
            {staff && internal(n.id) && <span className="lockd" title="Only Surge can see this folder"><I n="lock" s /></span>}</span>
          {!ro && <span className="racts">{moreBtn(n.id, n.name)}</span>}</span></td>
        {isStaff && !ro && <td className="c-st"><span className="st">{n.count ? plural(n.count, "file") : "Empty"}</span></td>}
        <td className="num c-sz">{size(n.bytes || 0).replace(/^1 KB$/, n.bytes ? "1 KB" : "0 B")}</td>
        {isStaff && !ro && <td className="c-by" />}
        <td className="c-md" title={fmtFull(n.modified)}>{when(n.modified)}</td></tr>)}
      {files.map((f: any) => { const ths = counts[f.id] || [], mod = f.updated_at || f.created_at;
        return <tr key={f.id} className={"row" + (isOn(f.id) ? " sel" : "") + (checked.has(f.id) ? " ckd" : "") + (dragging.includes(f.id) ? " dragging" : "") + (gone.has(f.id) ? " gone" : "") + (f.status === "checking" ? " pend" : "")}
          {...itemEvents(f.id)} {...dragFile(f)}>
          {pickCol && <td className="ckc" onClick={e => e.stopPropagation()}>{pickable(f) && <Check on={checked.has(f.id)} label={`Select ${f.name}`} onChange={(on, e) => toggle(f.id, on, e)} />}</td>}
          <td className="c-ix">{numFile(f)}</td>
          <td className="c-nm"><span className="fn"><TypeIcon kind={f.kind} name={f.name} /><MidName className="nm" name={f.name} />
            <span className="fbad">{f.starred && <span className="stard" title="Starred"><I n="star" s /></span>}
              {f.version > 1 && f.updated_at && <span className="upd" title={`Updated ${fmtDate(f.updated_at)}${isStaff ? `, version ${f.version}` : ""}`}>Updated</span>}
              {ths.length > 0 && <span className={"cbadge " + (ths.some(needsReply) ? "need" : "")} title={`${ths.length} comment threads`}><I n="msg" s />{ths.length}</span>}</span>
            <span className="racts">{moreBtn(f.id, f.name)}</span></span></td>
          {isStaff && !ro && <td className="c-st">{statusCell(f)}</td>}
          <td className="num c-sz" title={f.pages ? plural(f.pages, "page") : undefined}>{f.bytes ? size(f.bytes) : ""}</td>
          {isStaff && !ro && <td className="c-by"><span className="ell" style={{ display: "block" }} title={f.added_by || undefined}>{f.added_by || ""}</span></td>}
          <td className="c-md" title={fmtFull(mod)}>{when(mod)}</td></tr>; })}
    </tbody></table>;

  const emptyEl = <div className={"fempty" + (over ? " over" : "")}>
    <span className="fet"><I n="upload" s /></span>
    {over ? <b>Drop to upload to {fo?.name}</b> : canUpload || (staff && can("files.upload")) ? <b>{folder ? "Drop files here" : "No folders yet"}</b> : <b>Nothing here yet</b>}
    {!over && (canUpload || (staff && can("files.upload"))) && <div className="fea">
      {canUpload && <button className="btn" onClick={() => uploadPick(folder)}><I n="upload" />Upload files</button>}
      {staff && can("files.upload") && <button className="btn" onClick={() => startNew(folder)}><I n="folderplus" />New folder</button>}</div>}
  </div>;

  // ---- details
  const selected = (sel && (src.files.find((f: any) => f.id === sel) || tree.byId.get(sel))) || null;
  const multi = checked.size > 1 ? chosen : null;
  const shownItem: any = multi ? { multi } : selected ? (isFolder(sel!) ? { n: selected } : { f: selected }) : fo ? { n: fo } : null;
  if (shownItem) lastSel.current = shownItem;
  const paneItem = shownItem || lastSel.current;
  const folderLinks = (n?: FNode | null) => n ? [...ancestors(n), n].map(a => ({ id: a.id, name: a.name })) : [];
  const pane = paneItem && <DetailsPane key={paneItem.f?.id || paneItem.n?.id || "multi"} item={paneItem} room={r} staff={staff} viewing={va?.g?.name}
    num={paneItem.f ? numFile(paneItem.f) : paneItem.n?.num || ""} where={paneItem.f ? folderLinks(tree.byId.get(paneItem.f.folder_id)) : folderLinks(paneItem.n?.parent)}
    threads={paneItem.f ? counts[paneItem.f.id] || [] : []} onGo={go2} onClose={() => setDetails(false)} onOpen={openItem} onDownload={download} onMenu={menuFor}
    onShare={(it: any) => setDialog(it.f ? { kind: "share", file: it.f.id } : { kind: "share", folder: it.n.id })}
    onMove={() => setDialog({ kind: "move", ids: [...checked], to: folder })} publish={publish} open={open} reload={reload} onVersion={(id: string) => offerNotify(id, "version")} />;

  const dialogs = <>
    {dialog?.kind === "share" && <ShareDialog fileId={dialog.file} folderId={dialog.folder} room={r} onClose={() => setDialog(null)} onChanged={reload} />}
    {dialog?.kind === "ask" && <RequestDialog want={dialog.want} target={dialog.target} name={dialog.name} onClose={() => setDialog(null)} onSent={reload} />}
    {dialog?.kind === "notify" && <NotifyDialog f={dialog.f} onClose={() => setDialog(null)} />}
    {dialog?.kind === "toreq" && <AddToRequest room={r} file={dialog.f} onClose={() => setDialog(null)} />}
    {dialog?.kind === "rename" && <Modal title="Rename" onClose={() => setDialog(null)} footer={<><span className="grow" /><button className="btn" onClick={() => setDialog(null)}>Cancel</button>
      <button className="btn dark" onClick={async () => { if (dialog.name.trim() && await act(() => api.patch(`/files/${dialog.f.id}`, { name: dialog.name.trim() + splitName(dialog.f.name)[1] }), "Renamed.")) { setDialog(null); reload(); } }}>Rename</button></>}>
      <label className="fld"><span>Name</span><input className="inp" autoFocus value={dialog.name} onChange={e => setDialog({ ...dialog, name: e.target.value })}
        onKeyDown={async e => { if (e.key === "Enter" && dialog.name.trim() && await act(() => api.patch(`/files/${dialog.f.id}`, { name: dialog.name.trim() + splitName(dialog.f.name)[1] }), "Renamed.")) { setDialog(null); reload(); } }} /></label></Modal>}
    {dialog?.kind === "move" && <Modal title={dialog.ids.length === 1 ? `Move ${r.files.find((f: any) => f.id === dialog.ids[0])?.name}` : `Move ${plural(dialog.ids.length, "file")}`} onClose={() => setDialog(null)}
      footer={<><span className="grow" /><button className="btn" onClick={() => setDialog(null)}>Cancel</button>
        <button className="btn dark" disabled={!dialog.to || dialog.ids.every((id: string) => r.files.find((f: any) => f.id === id)?.folder_id === dialog.to)} onClick={async () => { const d = dialog; setDialog(null); await moveFiles(d.ids, d.to); }}>Move</button></>}>
      <FolderPicker tree={tree} value={dialog.to} onPick={to => setDialog({ ...dialog, to })} />
      <div className="mute" style={{ marginTop: 10 }}>Moved files are unpublished until you publish them in their new folder.</div></Modal>}
    {dialog?.kind === "remove" && <Modal title={dialog.ids.length === 1 ? "Move to bin" : `Move ${plural(dialog.ids.length, "file")} to the bin?`} onClose={() => setDialog(null)} footer={<><span className="grow" /><button className="btn" onClick={() => setDialog(null)}>Cancel</button>
      <button className="btn danger" autoFocus onClick={async () => { const ids = dialog.ids; setDialog(null); const ok = await each(ids, id => api.del(`/files/${id}`));
        if (ok) toast(ok === 1 ? "Removed. Nobody can open it any more." : `${plural(ok, "file")} removed. Nobody can open them any more.`); if (sel && ids.includes(sel)) setSel(null); clear(); reload(); }}>{dialog.ids.length === 1 ? "Move to bin" : "Delete"}</button></>}>
      <div>{dialog.ids.length === 1 ? `${r.files.find((f: any) => f.id === dialog.ids[0])?.name} will disappear` : "They will disappear"} for everyone, including people who have {dialog.ids.length === 1 ? "it" : "them"} open. The activity log keeps the record.</div></Modal>}
    {dialog?.kind === "rmfolder" && <Modal title={`Delete ${dialog.n.name}?`} onClose={() => setDialog(null)} footer={<><span className="grow" /><button className="btn" onClick={() => setDialog(null)}>Cancel</button>
      <button className="btn danger" autoFocus onClick={async () => { const n = dialog.n; setDialog(null);
        if (await act(() => api.del(`/folders/${n.id}`), `${n.name} deleted.`)) { if (fo && within(fo, n)) { if (phone) goBack(`room/${rid}/files${n.parent ? "/" + n.parent.id : ""}`); else go2(n.parent?.id || tree.roots.find(x => x.id !== n.id)?.id || ""); } if (sel === n.id) setSel(null); reload(); } }}>Delete</button></>}>
      <div>It is empty, so nothing else is removed.</div></Modal>}
    {dialog?.kind === "newfolder" && <Modal title="New folder" sub={dialog.parent ? `In ${tree.byId.get(dialog.parent)?.name || ""}` : `In ${r.room.name}`} onClose={() => setDialog(null)}
      footer={<><span className="grow" /><button className="btn" onClick={() => setDialog(null)}>Cancel</button>
        <button className="btn dark" disabled={!dialog.name.trim()} onClick={async () => { if (await createFolder(dialog.parent, dialog.name.trim().slice(0, 120))) setDialog(null); }}>Create</button></>}>
      <label className="fld"><span>Name</span><input className="inp" autoFocus value={dialog.name} maxLength={120} onChange={e => setDialog({ ...dialog, name: e.target.value })}
        onKeyDown={async e => { if (e.key === "Enter" && dialog.name.trim() && await createFolder(dialog.parent, dialog.name.trim().slice(0, 120))) setDialog(null); }} /></label></Modal>}
    {dialog?.kind === "renamefolder" && <Modal title="Rename folder" onClose={() => setDialog(null)}
      footer={<><span className="grow" /><button className="btn" onClick={() => setDialog(null)}>Cancel</button>
        <button className="btn dark" disabled={!dialog.name.trim() || dialog.name.trim() === dialog.n.name} onClick={() => { const d = dialog; setDialog(null); renameFolder(d.n, d.name.trim()); }}>Rename</button></>}>
      <label className="fld"><span>Name</span><input className="inp" autoFocus value={dialog.name} maxLength={120} onChange={e => setDialog({ ...dialog, name: e.target.value })}
        onKeyDown={e => { if (e.key === "Enter" && dialog.name.trim()) { const d = dialog; setDialog(null); renameFolder(d.n, d.name.trim()); } }} /></label></Modal>}
  </>;
  if (phone) {
    // ---- the phone (FilesPhone.tsx): the same rules and requests, drawn one folder per screen
    const removeFiles = async (ids: string[]) => {
      const one = ids.length === 1 ? r.files.find((f: any) => f.id === ids[0])?.name : "";
      if (!await confirmBox({ title: one ? `Remove ${one}?` : `Remove ${plural(ids.length, "file")}?`, ok: "Remove", danger: true,
        message: `${one ? "It disappears" : "They disappear"} for everyone, including people who have ${one ? "it" : "them"} open. The activity log keeps the record.` })) return;
      const ok = await each(ids, id => api.del(`/files/${id}`));
      if (ok) toast(ok === 1 ? "Removed. Nobody can open it any more." : `${plural(ok, "file")} removed. Nobody can open them any more.`);
      clear(); reload();
    };
    const bulkDownload = async (fs: any[]) => { if (fs.length > 1) toast(`Downloading ${plural(fs.length, "file")}.`); for (const f of fs) await download(f); };
    return <>
      <PhoneFiles r={r} rid={rid} isStaff={isStaff} staff={staff} ro={ro} va={va} exitView={exitView} enterView={enterView} tree={tree} fo={fo} folder={folder}
        subs={subs} files={files} empty={empty} loading={ro && !va?.data} sort={sort} sortBy={sortBy} view={view} setView={setView} counts={counts} numFile={numFile}
        internal={internal} pickable={pickable} canUpload={canUpload} canUploadTo={canUploadTo} can={can} openFile={openFile} open={open}
        openDoc={(d: any) => d.roomId === rid ? open(d.id, d.page, undefined, d.name) : openDoc(d)} download={download} upText={upText} upOf={upOf} liveUp={liveUp} moved={moved}
        setDialog={setDialog} publish={publish} star={star} removeFiles={removeFiles} checked={checked} setChecked={setChecked} bulkDownload={bulkDownload}
        uploadPick={to => uploadPick(to)} scanPick={to => { upTo.current = to; scan.current?.click(); }} newFolder={parent => setDialog({ kind: "newfolder", parent, name: "" })}
        dupGroups={dupGroups} reload={reload} mine={mine} homeFolder={homeFolder} toast={m => toast(m)} retry={id => act(() => retryUpload(id))} editable={editable}
        extras={f => <StaffFileExtras f={f} room={r} threads={counts[f.id] || []} open={open} reload={reload} onVersion={(id: string) => offerNotify(id, "version")} phone />}
        versions={f => <Versions f={f} roomId={rid} can={r.can} reload={reload} open={open} expanded />} />
      {dialogs}
      <input ref={pick} type="file" multiple accept={ACCEPT} hidden onChange={e => { const fs = [...(e.target.files || [])]; e.target.value = ""; sendFiles(fs.map(file => ({ file, to: upTo.current || folder }))); }} />
      <input ref={scan} type="file" accept="image/*" capture="environment" hidden onChange={e => { const fs = [...(e.target.files || [])]; e.target.value = ""; sendFiles(fs.map(file => ({ file, to: upTo.current || folder }))); }} />
    </>;
  }
  const hidden = va?.data?.hidden;
  return <>
    <div className="tree" onScroll={e => { if (e.currentTarget.scrollLeft) e.currentTarget.scrollLeft = 0; }}>
      <div className={"tswap" + (ro ? " va" : "")} key={va ? "va:" + va.g.id + (va.data ? "" : ":l") : "all"}>
        {ro && !va?.data ? <Skel kind="line" n={6} /> : <FolderTree tree={tree} current={showDups ? "\u0000" : folder} open={openSet} staff={staff} canMove={canMove} internal={staff ? internal : () => false}
          renaming={renaming} creating={creating} onPick={go2} onToggle={toggleOpen}
          onMenu={(n, x, y) => showMenu(folderMenu(n), x, y)} onRename={renameFolder} onCreate={createFolder}
          onMoveFolder={moveFolder} onMoveFiles={moveFiles} onDropUpload={dropUpload} canUploadTo={canUploadTo} onKey={treeKeys} />}
        {canMove && creating !== "" && <button className="fold faint tadd" onClick={() => setCreating("")}><I n="plus" />New folder</button>}
        {staff && (dupGroups.length > 0 || dups) && <button className={"fold tdup" + (showDups ? " on" : "")} aria-current={showDups || undefined}
          onClick={() => { setDups(true); setSel(null); setChecked(new Set()); }}><I n="copy" />Duplicates<span className="c">{dupGroups.length || ""}</span></button>}
        {!src.folders.length && !ro && <div className="faint" style={{ padding: 8 }}>{isStaff ? "No folders yet." : "No folders are shared with you yet."}</div>}
      </div>
    </div>
    <div ref={mainRef} className={"fmain" + (over && !empty ? " drag" : "")}
      onDragOver={e => { if (canUpload && fromDesktop(e)) { e.preventDefault(); if (!over || dropOn) { setDropOn(null); setOver({ folder: desktopFolder(e) }); } } }}
      onDragLeave={e => { if (!e.currentTarget.contains(e.relatedTarget as Node)) setOver(false); }}
      onDrop={e => { e.preventDefault(); setOver(false); if (drag.kind) { endDrag(); return; } if (canUpload) dropUpload(e.dataTransfer, folder); }}>
      {va && <div className="vabar" role="status"><I n="eye" s /><b>Viewing as {va.g.name}</b>
        <span className="ell">{hidden ? `Hidden from them: ${[plural(hidden.folders, "folder"), plural(hidden.unpublished, "unpublished file"), hidden.internal_notes ? "internal notes" : ""].filter(Boolean).join(", ")}` : ""}</span>
        <span className="grow" /><button className="btn sm" onClick={exitView}>Exit view</button></div>}
      <div className="fsrch"><PageSearch ref={search} room={{ id: rid, name: r.room.name }} openDoc={d => d.roomId === rid ? open(d.id, undefined, undefined, d.name) : openDoc(d)}
        onFolder={id => go2(id)} numOf={h => h.folder ? tree.byId.get(h.id)?.num || "" : (() => { const f = r.files.find((x: any) => x.id === h.id); return f ? numFile(f) : ""; })()}
        pathOf={h => { const n = h.folder ? tree.byId.get(h.id)?.parent : h.folder_id ? tree.byId.get(h.folder_id) : null; return n ? [...ancestors(n), n].map(a => a.name) : h.folder ? [] : null; }} /></div>
      {showDups ? <DupList groups={dupGroups} tree={tree} statusCell={statusCell} menu={fileMenu} onOpen={openFile}
        onShow={(f: any) => { go2(f.folder_id); setSel(f.id); }} /> : <>
      {toolbar}
      <div className="fbodyw">
        <div className={"selbar" + (checked.size ? " on" : "")} aria-hidden={!checked.size}>
          <span className="ckc"><Check on={allOn} some={someOn} label="Select all" onChange={all} /></span>
          <b className="nw">{checked.size} selected</b>
          {bulkBusy ? <span className="sbusy"><span className="spin" />{bulkBusy}</span> : <>
            {staff && can("files.publish") && chosen.some((f: any) => ["unpublished", "review"].includes(f.status)) && <button className="qb2" onClick={() => bulk("publish")}>Publish</button>}
            {staff && can("files.publish") && chosen.some((f: any) => f.status === "published") && <button className="qb2" onClick={() => bulk("unpublish")}>Unpublish</button>}
            {canMove && <button className="qb2" onClick={() => setDialog({ kind: "move", ids: [...checked], to: folder })}>Move</button>}
            {chosen.some((f: any) => pickable(f) && !["blocked", "checking"].includes(f.status)) && <button className="qb2" onClick={() => bulk("download")}>Download</button>}
            {staff && can("files.delete") && <button className="qb2 d" onClick={() => setDialog({ kind: "remove", ids: [...checked] })}>Delete</button>}</>}
          <span className="grow" /><button className="qb2" onClick={clear}>Clear</button>
        </div>
        <div ref={body} className={"fbody v-" + view} key={view + (va ? ":va:" + va.g.id : "")} onKeyDown={contentKeys}
          onClick={e => { if (e.target === e.currentTarget || (e.target as HTMLElement).classList.contains("vgrid")) { setSel(null); clear(); } }}
          onContextMenu={e => { if ((e.target as HTMLElement).closest("[data-id]")) return; e.preventDefault(); showMenu(blankMenu(), e.clientX, e.clientY); }}>
          {ro && !va?.data ? <div className="vgrid"><Skel kind="tile" n={6} /></div> : empty ? emptyEl : view === "grid" ? grid : list}
        </div>
        <div className="dropz"><div><I n={isStaff && over && over.folder !== false ? "folder" : "upload"} />
          <b>{over && over.folder ? `Drop to upload ${over.folder} into ${fo?.name}` : `Drop to upload to ${fo?.name}`}</b></div></div>
      </div>
      </>}
      <input ref={pick} type="file" multiple accept={ACCEPT} hidden onChange={e => { const fs = [...(e.target.files || [])]; e.target.value = ""; sendFiles(fs.map(file => ({ file, to: upTo.current || folder }))); }} />
      <input ref={pickDir} type="file" multiple hidden {...{ webkitdirectory: "", directory: "" } as any} onChange={e => { const fs = [...(e.target.files || [])]; e.target.value = ""; sendTree(readPicked(fs), upTo.current || folder); }} />
    </div>
    {side && createPortal(<div className="dpane">{pane}</div>, side)}

    {ctx && <ContextMenu x={ctx.x} y={ctx.y} items={ctx.items} onClose={() => setCtx(null)} />}
    {dialogs}
  </>;
}

// ---------------------------------------------------------------- duplicates
/** Staff: every group of identical files in the room (the same bytes as uploaded), largest first, each
 *  with where it is. A click on the place opens that folder with the file selected. */
function DupList({ groups, tree, statusCell, menu, onOpen, onShow }: { groups: any[][]; tree: any; statusCell: (f: any) => React.ReactNode;
  menu: (f: any) => MenuItem[]; onOpen: (f: any) => void; onShow: (f: any) => void }) {
  const where = (f: any) => { const n = tree.byId.get(f.folder_id); return n ? [...ancestors(n), n].map((a: FNode) => a.name).join(" / ") : ""; };
  return <>
    <div className="ftools"><nav className="crb" aria-label="Where you are"><span className="crp"><span className="crc cur nomenu"><span className="ell">Duplicates</span></span></span></nav><span className="grow" /></div>
    <div className="fbody dupl">
      {!groups.length ? <Empty title="No duplicates">No two files in this room are the same.</Empty> : groups.map(g =>
        <section className="dupg" key={g[0].sha256} aria-label={`${g.length} identical files`}>
          <div className="fsh">{plural(g.length, "identical file")} · {size(g[0].bytes)}</div>
          <table className="ft v2"><tbody>{g.map((f: any) => <tr key={f.id} className="row" onDoubleClick={() => onOpen(f)}>
            <td className="c-nm"><span className="fn"><TypeIcon kind={f.kind} name={f.name} /><MidName className="nm" name={f.name} />
              <span className="racts"><MenuButton className="fmore" label={`More for ${f.name}`} title="More" items={menu(f)}><I n="more" /></MenuButton></span></span></td>
            <td className="c-pa"><button className="ell" title={`Show in ${where(f)}`} onClick={() => onShow(f)}>{where(f)}</button></td>
            <td className="c-st">{statusCell(f)}</td>
            <td className="c-md" title={fmtFull(f.updated_at || f.created_at)}>{when(f.updated_at || f.created_at)}</td></tr>)}</tbody></table>
        </section>)}
    </div></>;
}

// ---------------------------------------------------------------- the details pane
/** Details pane: the selected item, or the open folder when nothing is selected. Staff see who has access;
 *  outside people see their own access. Staff files keep their versions, comments and checks below. */
function DetailsPane({ item, room, staff, viewing, num, where, threads, onGo, onClose, onOpen, onDownload, onMenu, onShare, onMove, publish, open, reload, onVersion }: any) {
  const f = item.f, n = item.n, multi = item.multi as any[] | undefined;
  const rid = room.room.id, can = (p: string) => may(room.can, p);
  const who = useLoad<any>(() => !staff || multi || (!f && !n) ? Promise.resolve(null) : api.get(f ? `/files/${f.id}/share` : `/folders/${n.id}/share`).catch(() => null),
    [f?.id, n?.id, staff, room], null);
  const [prep, setPrep] = useState(false);
  const access = (() => {
    const d = who.data; if (!d) return null;
    const gs = (d.groups || []).filter((g: any) => g.level && g.level !== "none").map((g: any) => g.name);
    const ps = f ? (d.entries || []).filter((e: any) => e.account_id && !e.hidden).map((e: any) => e.name) : (d.people || []).filter((p: any) => p.level && p.level !== "none").map((p: any) => p.name);
    return [...gs, ...ps];
  })();
  const close = <button className="btn ic ghost sm" aria-label="Close details" title="Close details" onClick={onClose}><I n="x" /></button>;
  const fact = (k: string, v: React.ReactNode) => v ? <div className="dfact"><span>{k}</span><span>{v}</span></div> : null;
  const whereEl = where.length ? <span className="dwhere">{where.map((w: any, k: number) => <React.Fragment key={w.id}>{k > 0 && " › "}<button className="dlink" onClick={() => onGo(w.id)}>{w.name}</button></React.Fragment>)}</span> : room.room.name;
  const seeActivity = staff && can("oversight.activity") && <button className="dact" onClick={() => go(`room/${rid}/activity/${f?.id || n?.id}`)}><I n="activity" s />See activity</button>;
  const whoEl = staff && <div className="dsec"><div className="dsh"><b>Who has access</b>{(f ? can("files.share") : can("people.access")) && <button className="dlink" onClick={() => onShare(item)}>Manage</button>}</div>
    {access === null ? <Skel kind="line" n={1} /> : access.length ? <div className="dwho"><span className="avst">{access.slice(0, 3).map((x: string) => <Avatar key={x} sm name={x} org={x} />)}</span>
      <span>{names(access.length > 4 ? [...access.slice(0, 3), `${access.length - 3} more`] : access)}</span></div> : <div className="mute">Surge only</div>}</div>;

  if (multi) {
    const bytes = multi.reduce((s, x) => s + (x.bytes || 0), 0);
    return <div className="dp">
      <div className="dtitle"><span className="dti"><I n="copy" /></span><h3>{plural(multi.length, "item")}</h3>{close}</div>
      <div className="dmeta">{plural(multi.length, "file")} · {size(bytes)}</div>
      <div className="dacts"><button className="btn" onClick={() => multi.forEach(x => onDownload(x))}><I n="download" />Download</button>
        {staff && can("files.upload") && <button className="btn" onClick={onMove}><I n="folder" />Move</button>}</div>
    </div>;
  }
  if (n) {
    const files = n.count, folders = n.kids.length;
    return <div className="dp">
      <div className="dtitle"><span className="dti"><I n={n.is_inbox ? "inbox" : "folder"} /></span><h3>{n.name}</h3>
        {staff && onMenu(n.id).some((x: any) => x && x !== "-") && <MenuButton className="btn ic ghost sm" label={`More for ${n.name}`} title="More" items={onMenu(n.id)}><I n="more" /></MenuButton>}{close}</div>
      <div className="dwell"><I n={n.is_inbox ? "inbox" : "folder"} /></div>
      {staff && can("people.access") && n.id !== SHARED && <div className="dacts"><button className="btn" onClick={() => onShare(item)}><I n="userplus" />Share</button></div>}
      <div className="ddiv" />
      <div className="dfacts">
        {fact("Number", num)}
        {fact("Where", whereEl)}
        {fact("Contains", [files ? plural(files, "file") : "", folders ? plural(folders, "folder") : ""].filter(Boolean).join(", ") || "Nothing yet")}
        {fact("Size", n.bytes ? size(n.bytes) : "")}
        {fact("Modified", n.modified ? when(n.modified) : "")}
      </div>
      <div className="ddiv" />
      {staff ? whoEl : <div className="dsec"><div className="dsh"><b>{viewing ? "Their access" : "Your access"}</b></div>
        <div className="dyou">{n.can_upload && !n.my_level ? "Send only" : LV[n.my_level || "none"] || LEVELS[n.my_level || "none"]}{n.my_level && !viewing ? ` · Downloads ${n.downloads ? "on" : "off"}` : ""}</div></div>}
      {seeActivity}
    </div>;
  }
  if (!f) return null;
  const mod = f.updated_at || f.created_at;
  const more = staff ? onMenu(f.id).filter((x: any, k: number, a: any[]) => !(x && x !== "-" && ["Open", "Download", "Share"].includes(x.label)) && !(x === "-" && (k === 0 || a[k - 1] === "-"))) : [];
  return <div className="dp">
    <div className="dtitle"><TypeIcon kind={f.kind} name={f.name} size={20} /><h3>{f.name}</h3>
      {more.some((x: any) => x && x !== "-") && <MenuButton className="btn ic ghost sm" label={`More for ${f.name}`} title="More" items={more}><I n="more" /></MenuButton>}{close}</div>
    <div className="dthumb"><Thumb f={f} h={176} /></div>
    <div className="dacts">
      {!["blocked", "checking"].includes(f.status) && <button className="btn dark" onClick={() => onOpen(f.id)}>Open</button>}
      {(staff ? !["blocked", "checking"].includes(f.status) : f.can_download) && <button className="btn dlb" disabled={prep} onClick={async () => { setPrep(true); await onDownload(f); setPrep(false); }}>
        {prep ? <><span className="spin" />{staff ? "Preparing" : "Preparing PDF"}</> : <><I n="download" />{staff ? "Download original" : "Download"}</>}</button>}
      {staff && can("files.share") && !["blocked", "checking"].includes(f.status) && <button className="btn" onClick={() => onShare(item)}><I n="userplus" />Share</button>}
      {!staff && !viewing && room.room.outside_compare && comparable(f) && <button className="btn" onClick={() => openCompare({ id: f.id, name: f.name, roomId: rid })}><I n="compare" />Compare versions</button>}
    </div>
    {f.status === "checking" && <UploadState f={f} staff={staff} can={can} />}
    {staff && f.status === "blocked" && <Held f={f} admin={!!room.is_admin} canDelete={can("files.delete")} reload={reload}
      onDelete={() => { const d = onMenu(f.id).find((x: any) => x && x.label === "Delete"); d?.fn(); }} />}
    {staff && f.status !== "blocked" && f.upload?.stage === "held" && f.upload?.kind === "version" && f.hold &&
      <Held f={{ ...f, block_reason: `A new version was held: ${f.upload.reason || "it failed the checks"}. The current version stays.` }}
        admin={!!room.is_admin} canDelete={false} reload={reload} onDelete={() => {}} />}
    <div className="ddiv" />
    <div className="dfacts">
      {fact("Number", num)}
      {fact("Where", whereEl)}
      {staff && f.status !== "published" && fact("Status", <span className={"st " + f.status}>{STATUS[f.status]}</span>)}
      {fact("Type", [typeOf(f), f.pages ? plural(f.pages, "page") : ""].filter(Boolean).join(" · "))}
      {fact("Size", f.bytes ? size(f.bytes) : "")}
      {fact("Modified", `${dayTime(mod)}${f.modified_by ? ` by ${f.modified_by}` : ""}`)}
      {fact("Added", `${fmtDate(f.created_at)}${staff && f.added_by && f.added_by !== f.modified_by ? ` by ${f.added_by}` : ""}`)}
    </div>
    <div className="ddiv" />
    {staff ? whoEl : <div className="dsec"><div className="dsh"><b>{viewing ? "Their access" : "Your access"}</b></div>
      <div className="dyou">{f.my_edit ? "Edit" : LV[f.my_level || "view"] || "View only"} · Downloads {f.can_download ? "on" : "off"}</div></div>}
    {staff && can("branches.manage") && <FileBranchesSection fileId={f.id} onViewAs={b => openAs(rid, f.id, b)} onNewBranch={() => newBranchOn(rid, f.id)} onWhoSeesWhat={() => go(`room/${rid}/access/who`)} />}
    {seeActivity}
    {staff && <StaffFileExtras f={f} room={room} threads={threads} open={open} reload={reload} onVersion={onVersion} />}
  </div>;
}

/** A file still on its way: its stage, and for staff a failed one can be tried again. */
function UploadState({ f, staff, can }: { f: any; staff: boolean; can: (p: string) => boolean }) {
  const act = useAct();
  const ups = useUploads(), live = ups.find(x => x.fileId === f.id);
  const u = live || f.upload;
  if (!u) return null;
  const failed = u.stage === "failed";
  return <div className={"dstage" + (failed ? " failed" : "")}>
    <span>{!failed && <span className="spin" />}<span className="stx" key={u.stage}>{stageText(u, staff)}</span></span>
    {!failed && <small>{staff ? "Nobody outside Surge sees it before it is ready." : "Surge sees it once the checks are done."}</small>}
    {failed && staff && can("files.upload") && f.upload?.id && <button className="btn sm" onClick={() => act(() => retryUpload(f.upload.id))}><I n="history" />Try again</button>}
  </div>;
}

/** A held file, for staff: why, which engine held it, and for an admin a release (a reason, logged) when the hold allows it. */
function Held({ f, admin, canDelete, reload, onDelete }: { f: any; admin: boolean; canDelete: boolean; reload: () => void; onDelete: () => void }) {
  const act = useAct();
  const [asking, setAsking] = useState(false), [why, setWhy] = useState(""), [busy, setBusy] = useState(false);
  const h = f.hold || {};
  const release = async () => {
    setBusy(true);
    const ok = await act(() => api.post(`/files/${f.id}/release`, { reason: why.trim() }), h.rescan ? "Released. People with access can open it again." : "Released. It is being checked again.");
    setBusy(false);
    if (ok) { setAsking(false); setWhy(""); reload(); }
  };
  return <div className="dheld"><span><I n="alert" s /><b>Held:</b> {f.block_reason || f.upload?.reason}</span>
    <small>{h.engine_name ? `Held by ${h.engine_name}${h.rule ? `, rule ${h.rule}` : ""}${h.rescan ? ", in a later scan" : ""}. ` : ""}
      {h.rescan ? "Nobody outside Surge can open it until it is released." : "It was never opened or turned into pages, and nobody outside Surge can see it."}
      {h.code && !h.releasable ? " This kind of hold cannot be released." : ""}</small>
    <span className="hacts">
      {admin && h.releasable && <button className="btn sm" onClick={() => setAsking(true)}><I n="check" />Release</button>}
      {canDelete && <button className="btn sm danger" onClick={onDelete}><I n="trash" />Delete</button>}</span>
    {asking && <Modal title={`Release ${f.name}?`} onClose={() => setAsking(false)}
      footer={<><span className="grow" /><button className="btn" onClick={() => setAsking(false)}>Cancel</button>
        <button className="btn dark" disabled={busy || why.trim().length < 4} onClick={release}>Release</button></>}>
      <p className="mute">{h.rescan ? "It goes back to how it was before the scan held it, and this finding is not raised again for this version."
        : "It goes through every check again with only this finding allowed. Everything else is still checked."} Your reason is kept in Activity.</p>
      <textarea className="inp nnote" autoFocus placeholder="Why it is safe" aria-label="Why it is safe" maxLength={500} value={why} onChange={e => setWhy(e.target.value)} />
    </Modal>}
  </div>;
}

const OUTCOME_ICON: Record<string, [string, string]> = { passed: ["check", ""], removed: ["check", ""], flagged: ["alert", "w"], incomplete: ["clock", "w"],
  skipped: ["minus", "todo"], held: ["alert", "bad"] };

/** One line per engine that read the file: its version, what it decided, what it removed or flagged, and how long it took. */
function EngineRows({ rows }: { rows: any[] }) {
  return <>{rows.map((r: any, k: number) => { const [icon, cls] = OUTCOME_ICON[r.outcome] || ["check", ""];
    return <div key={k} className={"chk " + cls}><I n={icon} /><span>{r.engine}{r.version ? <span className="faint"> · {r.version}</span> : null}
      <small>{r.verdict}{r.detail ? `. ${r.detail}` : ""}{typeof r.ms === "number" ? ` · ${r.ms.toLocaleString()} ms` : ""}</small></span></div>; })}</>;
}

/** What the checks took out of the copy outside people get, and what is still in the file. */
function Removed({ check }: { check: any }) {
  const scrubbed: string[] = check?.scrubbed || [], removed: string[] = check?.removed || [], flags: string[] = check?.flags || [];
  const all = [...removed.map(x => x[0].toUpperCase() + x.slice(1)), ...scrubbed];
  if (!all.length && !flags.length) return null;
  return <details className="sec"><summary><I n="chev" s />Removed from this file<span className="sv faint">{all.length ? plural(all.length, "item") : "Nothing"}{flags.length ? `, ${flags.length} to look at` : ""}</span></summary>
    {all.length > 0 && <ul className="rml">{all.map(x => <li key={x}><I n="check" s />{x}</li>)}</ul>}
    {all.length > 0 && <div className="mute rmn">Only from what people outside Surge get. The original is kept as uploaded, for Surge.</div>}
    {flags.length > 0 && <><div className="rmh">Still in the file</div><ul className="rml w">{flags.map(x => <li key={x}><I n="alert" s />{x}</li>)}</ul></>}
  </details>;
}

const scanRow = (check: any) => {
  const s = check?.scan_now, eng = check?.scan?.engine ? String(check.scan.engine).split("/")[0] : "ClamAV";
  if (s === "clean") return <div className="chk"><I n="check" /><span>Virus scan<small>Nothing found by {eng}{check.scanned_at ? `, ${fmtDate(check.scanned_at)}` : ""}</small></span></div>;
  if (s === "not_scanned") return <div className="chk w"><I n="clock" /><span>Virus scan<small>Not scanned yet: the scanner was not running. Outside people cannot open it until a scan passes, unless that is switched off in Settings</small></span></div>;
  return <div className="chk todo"><I n="minus" /><span>Virus scan<small>Added before the virus scan was switched on</small></span></div>;
};

/** Versions, comments, file checks and reading activity, below the details for staff. */
function StaffFileExtras({ f, room, threads, open, reload, onVersion, phone }: any) {
  const [reading, setReading] = useState<any[] | null>(null);
  const [times, setTimes] = useState(false);
  const check = room.checks?.[f.id];
  const can = (p: string) => may(room.can, p);
  const loadReading = (e: any) => { if (e.currentTarget.open && reading === null) api.get(`/files/${f.id}/reading`).then(setReading).catch(() => setReading([])); };
  // pages read, or for a workbook shown as a sheet, sheets read (sheets: how many the workbook shows)
  const people = Object.values((reading || []).reduce((m: any, x: any) => { const p = m[x.email] || (m[x.email] = { ...x, pages: 0, sheetsRead: 0, sheets: 0, seconds: 0 });
    if (x.sheet_no) { p.sheetsRead++; p.sheets = Math.max(p.sheets, x.sheets || 0); } else p.pages++; p.seconds += x.seconds; return m; }, {})) as any[];
  return <div className="dextra">
    {!phone && !["blocked", "checking"].includes(f.status) && <Versions f={f} roomId={room.room.id} can={room.can} reload={reload} open={open} onVersion={onVersion} />}
    {!phone && <details className="sec"><summary><I n="chev" s />Comments<span className="sv faint">{threads.length ? `${threads.length} ${threads.length === 1 ? "thread" : "threads"}` : "None yet"}</span></summary>
      <div className="who"><span className="t">{threads.some(needsReply) ? <small style={{ color: "var(--ink)", fontWeight: 600 }}>{threads.filter(needsReply).length} waiting for a reply</small> : <small>{threads.length ? "All answered" : "Nobody has commented yet"}</small>}</span>
        {!["blocked", "checking"].includes(f.status) && <button className="btn sm" onClick={() => open(f.id, undefined, "comments")}><I n="msg" />Open comments</button>}</div></details>}
    {!["blocked", "checking"].includes(f.status) && <details className="sec"><summary><I n="chev" s />File checks<span className="sv"><I n={check?.scan_now === "not_scanned" ? "clock" : "check"} s />{check?.scan_now === "not_scanned" ? "Not scanned yet" : check?.repaired ? "Passed, repaired" : "Passed"}</span></summary>
      {(check?.engines_now?.length || check?.engines?.length) ? <>
        <EngineRows rows={check.engines_now?.length ? check.engines_now : check.engines} />
        {check?.rescanned_at && <div className="mute rmn">Last read in full {fmtDate(check.rescanned_at)}{check.rules_version ? `, rules ${check.rules_version}` : ""}. Read again when the signatures or rules update.</div>}
        <div className={"chk " + (check?.repaired ? "w" : "")}><I n={check?.repaired ? "alert" : "check"} /><span>Structure<small>{check?.repaired ? (check.notes?.[0] || "Damaged, and repaired") : "Valid"}</small></span></div>
        {check?.converted && <div className="chk"><I n="check" /><span>Turned into pages<small>By the document service, which has no network. The original is kept, encrypted, for Surge only</small></span></div>}
        <div className="chk"><I n="check" /><span>Stored encrypted<small>People are only ever sent page images, never this file</small></span></div>
      </> : <>
      <div className="chk"><I n="check" /><span>Type<small>Content really is a {check?.label || "PDF"}, whatever the name said</small></span></div>
      {check?.converted && <div className="chk"><I n="check" /><span>Turned into pages<small>By the document service, which has no network. The original is kept, encrypted, for Surge only</small></span></div>}
      <div className={"chk " + (check?.repaired ? "w" : "")}><I n={check?.repaired ? "alert" : "check"} /><span>Structure<small>{check?.repaired ? (check.notes?.[0] || "Damaged, and repaired") : "Valid"}</small></span></div>
      <div className="chk"><I n="check" /><span>Scripts and attachments<small>{check?.removed?.length ? `Removed: ${check.removed.join(", ")}` : "None found"}</small></span></div>
      <div className="chk"><I n="check" /><span>Macros<small>Never run. Office files are only opened to make pages, with macros off</small></span></div>
      <div className="chk"><I n="check" /><span>Stored encrypted<small>People are only ever sent page images, never this file</small></span></div>
      {scanRow(check)}</>}</details>}
    {!["blocked", "checking"].includes(f.status) && <Removed check={check} />}
    {!phone && f.status === "published" && can("oversight.activity") && <details className="sec" onToggle={loadReading}><summary><I n="chev" s />Reading activity<span className="sv faint">Show</span></summary>
      {reading === null ? <Skel kind="line" n={2} /> : !people.length ? <div className="mute">Nobody outside Surge has opened it yet.</div> : <>
        {people.map(p => <div key={p.email} className="who"><span className="t"><span className="ell" style={{ display: "block" }}>{p.name}</span>
          <small>{p.org} · {[p.pages ? `${p.pages} of ${f.pages} pages` : "", p.sheetsRead ? `${p.sheetsRead} of ${p.sheets || p.sheetsRead} ${p.sheets === 1 ? "sheet" : "sheets"}` : ""].filter(Boolean).join(", ")} · last {ago(p.last_visit)}</small></span>{times && <span className="mute num">{dur(p.seconds)}</span>}</div>)}
        <button className="link" style={{ fontSize: 12 }} onClick={() => setTimes(t => !t)}>{times ? "Hide time spent" : "Show time spent"}</button></>}</details>}
  </div>;
}

/** Versions of one file: who made each, from what, and how many marked copies of it are out. */
// onVersion (offer to notify after a new version, main) is not called: a new version is uploaded in the
// background, and "Notify people when it is ready" below sends the emails at Ready instead (020).
function Versions({ f, roomId, can, reload, open, expanded }: { f: any; roomId: string; can: string[]; reload: () => void; open: (id: string, page?: number, side?: string) => void; onVersion?: (id: string) => void; expanded?: boolean }) {
  const list = useLoad<any[]>(() => api.get(`/files/${f.id}/versions`), [f.id, f.version], `/files/${f.id}/versions/${f.version}`);
  const [pick, setPick] = useState<File | null>(null), [note, setNote] = useState(""), [tell, setTell] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const toast = useToast();
  const mayTell = may(can, "files.share") && f.status === "published";
  const send = () => {
    if (!pick) return;
    const file = pick, n = note.trim(), notify = mayTell && tell;
    setPick(null); setNote(""); setTell(false);
    toast(`Uploading the new version. Readers keep version ${f.version} until it is ready${notify ? ", then they are told" : ""}.`);
    startUpload(`/files/${f.id}/uploads`, file, { roomId, kind: "version", staff: true, note: n, notify, canShare: may(can, "files.share") })
      .then(() => list.reload());
  };
  useEffect(() => { const on = (e: Event) => { if ((e as CustomEvent).detail?.fileId === f.id && (e as CustomEvent).detail?.stage === "ready") { reload(); list.reload(); } };
    window.addEventListener("vdr:uploads", on); return () => window.removeEventListener("vdr:uploads", on); }, [f.id]);   // eslint-disable-line
  return <details className="sec" open={expanded || undefined}><summary><I n="chev" s />Versions<span className="sv faint">{f.version > 1 ? `Version ${f.version}` : "1"}</span></summary>
    {may(can, "files.upload") && <button className="link" style={{ fontSize: 13 }} onClick={() => input.current?.click()}>Upload new version</button>}
    <input ref={input} type="file" accept={ACCEPT} hidden onChange={e => { setPick(e.target.files?.[0] || null); e.target.value = ""; }} />
    {pick && <div className="vnew">
      <div className="who"><FileIcon name={pick.name} /><span className="t"><span className="ell" style={{ display: "block" }}>{pick.name}</span><small>{size(pick.size)} · replaces version {f.version}</small></span></div>
      <input className="inp sm" placeholder="What changed (optional)" maxLength={300} value={note} onChange={e => setNote(e.target.value)} />
      {mayTell && <label className="ckl"><Check on={tell} label="Notify people when it is ready" onChange={on => setTell(on)} /><span>Notify people when it is ready</span></label>}
      <div style={{ display: "flex", gap: 8 }}><button className="btn sm" onClick={() => setPick(null)}>Cancel</button>
        <button className="btn sm dark" onClick={send}>Add version</button></div></div>}
    {/* package J (Ram, 16 Nov): one history UI everywhere; the list lives in the viewer's Version history panel */}
    {list.data === null ? <Skel kind="line" n={1} /> : <div className="vrow"><span className="vn cur">v{f.version}</span>
      <span className="t"><span>Current<span className="faint"> · {list.data.length} {list.data.length === 1 ? "version" : "versions"}</span></span>
        <button className="link vcmp" onClick={() => historyOf(roomId, f.id)}>Version history</button></span></div>}
    {may(can, "files.redact") && <button className="btn sm" style={{ marginTop: 8 }} onClick={() => open(f.id, undefined, "redact")}><I n="redact" />Redact parts of it</button>}
  </details>;
}

/** Notify people: one email each naming the file and linking to it. The file is never attached. */
function NotifyDialog({ f, onClose }: { f: any; onClose: () => void }) {
  const act = useAct(), toast = useToast();
  const who = useLoad<any>(() => api.get(`/files/${f.id}/notify`), [f.id]);
  const [note, setNote] = useState(""), [busy, setBusy] = useState(false), [more, setMore] = useState(false);
  const ps: any[] = who.data?.people || [];
  const send = async () => { setBusy(true); const r = await act(() => api.post(`/files/${f.id}/notify`, { note: note.trim() || null }), undefined); setBusy(false);
    if (r) { onClose(); toast(`Sent to ${plural(r.sent, "person", "people")}.`); } };
  return <Modal title="Notify people" sub={`About ${f.name}`} className="ntf" onClose={onClose} footer={<><span className="grow" /><button className="btn" onClick={onClose}>Cancel</button>
    <button className="btn dark" disabled={busy || !ps.length} style={busy ? { opacity: .7 } : undefined} onClick={send}><I n="send" />{busy ? "Sending" : "Send"}</button></>}>
    {who.data === null ? <Skel n={3} /> : !ps.length ? <div className="mute">Nobody outside Surge can open this file yet.</div> : <>
      <b className="nhead">{plural(ps.length, "person", "people")} will get an email with a link to it</b>
      <div className="nlist">{ps.slice(0, 4).map(p => <div key={p.email} className="nrow"><Avatar sm name={p.name} org={p.org} /><span className="t"><span className="ell">{p.name}</span><small className="ell">{p.org}</small></span></div>)}
        {ps.length > 4 && <div className={"nmore" + (more ? " open" : "")}><div>{ps.slice(4).map(p => <div key={p.email} className="nrow"><Avatar sm name={p.name} org={p.org} /><span className="t"><span className="ell">{p.name}</span><small className="ell">{p.org}</small></span></div>)}</div></div>}
        {ps.length > 4 && !more && <button className="nmorel" onClick={() => setMore(true)}>and {ps.length - 4} more</button>}</div>
      <textarea className="inp nnote" placeholder="Add a note (optional)" maxLength={2000} value={note} aria-label="Note"
        onChange={e => { setNote(e.target.value); const t = e.target; t.style.height = "auto"; t.style.height = Math.min(160, Math.max(80, t.scrollHeight)) + "px"; }} />
      <div className="nline">The file is never attached.</div></>}
  </Modal>;
}

export { pathOf, MAX_DEPTH };
