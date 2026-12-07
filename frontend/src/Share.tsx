// Per-file sharing, the way a file in Google Drive is shared, plus file-type icons.
// The rules live in the database (db/migrations/008_file_sharing.sql). This dialog only records
// what staff choose and shows back who has access as a result, as the server computed it.
import { useEffect, useRef, useState } from "react";
import { SeesCell, SeesFollow, SeesHead, SeesNote } from "./ShareSees";   // package J: the "Sees" column (B6)
import { api } from "./api";
import { Avatar, editChoice, fmtDate, I, isoDay, LEVELS, may, MenuButton, MenuItem, Modal, REACH_ALL, REACH_FILES, Skel, useAct, useLoad, useToast, DialogFrame, usePhone } from "./ui";
import { LevelPick, plural } from "./Folders";
import { go } from "./App";
import "./share.css";
import { extOf, KIND_CAT, v2cat } from "./fileicons";
export { FileIcon, TypeIcon } from "./fileicons";
import { TypeIcon } from "./fileicons";

// ---------------------------------------------------------------- file types
type Cat = { cat: string; label: string; path: string };
const PAGE = '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5"/>';
const CATS: Record<string, Cat> = {
  pdf: { cat: "pdf", label: "PDF", path: PAGE + '<path d="M9 13h6M9 17h4"/>' },
  word: { cat: "word", label: "Word", path: PAGE + '<path d="M8.5 12l1.2 5 1.3-3.6 1.3 3.6 1.2-5"/>' },
  excel: { cat: "excel", label: "Excel", path: PAGE + '<path d="M8 12h8v6H8zM8 15h8M12 12v6"/>' },
  slides: { cat: "slides", label: "PowerPoint", path: PAGE + '<rect x="8" y="12" width="8" height="5" rx=".5"/>' },
  image: { cat: "image", label: "Image", path: '<rect x="3.5" y="4.5" width="17" height="15" rx="2"/><circle cx="9" cy="10" r="1.6"/><path d="m4 18 5.5-5 4 3.5 2.5-2 4 3.5"/>' },
  text: { cat: "text", label: "Text", path: PAGE + '<path d="M9 12h6M9 15h6M9 18h3"/>' },
};
export const fileCat = (kind?: string, name?: string): Cat => CATS[KIND_CAT[(kind || "").toLowerCase()] || KIND_CAT[extOf(name)] || "pdf"];

/** What the upload buttons offer. Anything else is refused by the server with a reason. */
export const ACCEPT = [".pdf", ".docx", ".docm", ".dotx", ".doc", ".dot", ".odt", ".rtf", ".xlsx", ".xlsm", ".xltx", ".xls", ".xlt", ".ods",
  ".csv", ".tsv", ".pptx", ".pptm", ".ppsx", ".potx", ".ppt", ".pps", ".odp", ".txt", ".md", ".markdown",
  ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp", ".gif", ".bmp", ".heic"].join(",");

/** A name with its extension split off, so renaming keeps the type. */
export function splitName(name: string): [string, string] {
  const i = name.lastIndexOf(".");
  return i > 0 && name.length - i <= 10 ? [name.slice(0, i), name.slice(i)] : [name, ""];
}

// ---------------------------------------------------------------- small pieces for the file list and details
/** Marks a file whose sharing differs from its folder. */
export const OwnSharing = ({ f }: { f: any }) => f.sharing?.own
  ? <span className="shr" title="This file has its own sharing"><I n="users" s /></span> : null;

const toEnd = (d: string) => d ? new Date(d + "T23:59:59").toISOString() : null;
const asDay = isoDay;          // the day in the person's own time zone

/** "Sharing" section for the file details column: who gets it, in one or two lines, and the button. */
export function ShareSummary({ f, room, onShare }: { f: any; room: any; onShare?: () => void }) {
  const sh = f.sharing || { groups: [], people: 0 };
  const groups = sh.groups.map((g: any) => room.groups?.find((x: any) => x.id === g.id)?.name).filter(Boolean);
  const ended = sh.access_ends_at && new Date(sh.access_ends_at) < new Date();
  const folder = room.folders?.find((x: any) => x.id === f.folder_id)?.name || "its folder";
  return <div className="shsum">
    <div className="who"><span className="t">
      <span>{ended ? "Access ended" : groups.length || sh.people ? [...groups, ...(sh.people ? [`${sh.people} ${sh.people === 1 ? "person" : "people"} by name`] : [])].join(", ") : "Surge only"}</span>
      <small>{f.status !== "published" ? "Not published" : sh.restricted ? "Restricted" : sh.own ? `From ${folder}, with changes` : `From ${folder}`}</small>
      {(sh.access_ends_at && !ended) || sh.notify_on_open || sh.questions === false ? <small>{[sh.access_ends_at && !ended && `Ends ${fmtDate(sh.access_ends_at)}`,
        sh.notify_on_open && "Opens are emailed", sh.questions === false && "Questions off"].filter(Boolean).join(" · ")}</small> : null}
    </span>{onShare && <button className="btn sm" onClick={onShare}><I n="userplus" />Share</button>}</div>
  </div>;
}

/** Plain words for the activity log. */
export function describeShare(a: any, file: string): [string, string, string] | null {
  const d = a.detail || {};
  if (a.action === "access.file") {
    const who = d.kind === "person" ? (d.email || d.target) : d.target;
    if (d.removed) return ["users", `Removed ${who}'s own setting on ${d.name || file}`, "Back to what the folder gives"];
    if (d.hidden) return ["eyeoff", `Hid ${d.name || file} from ${who}`, ""];
    return ["userplus", `Shared ${d.name || file} with ${who}`, d.ends_at ? `Until ${fmtDate(d.ends_at)}` : ""];
  }
  if (a.action === "access.file_settings") {
    const parts = [d.restricted === true && "only the groups and people added", d.restricted === false && "everyone the folder is shared with",
      "access_ends_at" in d && (d.access_ends_at ? `access ends ${fmtDate(d.access_ends_at)}` : "no end date"),
      d.notify_on_open === true && "email on open", d.notify_on_open === false && "no email on open",
      d.questions === true && "questions on", d.questions === false && "questions off"].filter(Boolean);
    return ["shield", `Changed sharing of ${d.name || file}`, parts.join(", ")];
  }
  if (a.action === "file.open_notified") return ["msg", `Emailed Surge that ${file} was opened`, ""];
  if (a.action.startsWith("link.")) {
    const what = d.name || file, made = `Link by ${d.creator || "Surge"}, ${fmtDate(d.created_at)}`;
    const forWhom = d.audience === "domain" ? `anyone at ${d.domain}` : "one person";
    switch (a.action) {
      case "link.created": return ["link", `Made a link to ${what} for ${forWhom}`, `${lv(d.level)}${d.subfolders === false ? ", files only" : ""}${d.ends_at ? `, until ${fmtDate(d.ends_at)}` : ""}`];
      case "link.claimed": return ["link", `Came through a link to ${what}`, `${d.locked ? "Link now works only for them. " : ""}${made}`];
      case "link.used": return ["link", `Opened a link to ${what} again`, made];
      case "link.changed": {
        const c = d.changes || { ends_at: { from: d.was, to: d.ends_at } }, parts: string[] = [];
        if (c.level) parts.push(`${lv(c.level.from)} to ${lv(c.level.to)}`);
        if (c.subfolders) parts.push(c.subfolders.to ? "files only to everything inside" : "everything inside to files only");
        if (c.ends_at) parts.push(c.ends_at.to ? `${c.ends_at.from ? `end date ${fmtDate(c.ends_at.from)}` : "no end date"} to ${fmtDate(c.ends_at.to)}` : `end date ${fmtDate(c.ends_at.from)} taken off`);
        if (c.domain) parts.push(`anyone at ${c.domain.from} to anyone at ${c.domain.to}`);
        const by = d.changed_by ? `${d.changed_by} changed ` : "";
        return ["clock", `Changed a link to ${what}`, `${by}${parts.join(", ")}. ${made}`];
      }
      case "link.on": return ["link", `Turned a link to ${what} back on`, `${d.people ? `${plural(d.people, "person", "people")} got access back. ` : ""}${made}`];
      case "link.off": return ["x", `Turned off a link to ${what}`, `${d.people ? `${plural(d.people, "person", "people")} lost access through it. ` : ""}${made}`];
      case "link.refused": return ["lock", `A link to ${what} was refused to ${d.email || "someone"}`, `${REFUSED[d.reason] || d.reason || ""}. ${made}`];
    }
  }
  return null;
}

// ---------------------------------------------------------------- Files v2: type icon and first-page thumbnail
/** First pages already fetched this session (object URLs), by file and version. "none" means there is no
 *  thumbnail to show (still being made after one retry, or none at all); it is asked for again after a minute. */
const thumbs = new Map<string, { url: string | null; at: number }>();
let running = 0;
const waiting: (() => void)[] = [];
const slot = () => new Promise<void>(ok => { if (running < 4) { running++; ok(); } else waiting.push(() => { running++; ok(); }); });
const done = () => { running--; waiting.shift()?.(); };
async function fetchThumb(id: string): Promise<{ status: number; url?: string }> {
  await slot();
  try {
    const res = await fetch(`/api/files/${id}/thumb`, { credentials: "same-origin", headers: { "x-requested-with": "dataroom" } });
    if (res.status === 200 && (res.headers.get("content-type") || "").startsWith("image/")) return { status: 200, url: URL.createObjectURL(await res.blob()) };
    return { status: res.status };
  } catch { return { status: 0 }; } finally { done(); }
}
/** 202 means the first page is still being made: ask once more a little later, then settle for the icon. */
async function getThumb(id: string): Promise<string | null> {
  let r = await fetchThumb(id);
  if (r.status === 202) { await new Promise(ok => setTimeout(ok, 2500)); r = await fetchThumb(id); }
  return r.url || null;
}
/** The Thumbnail: the neutral fill while it loads, the first page fading in over 150 ms, or the large type icon. Never a spinner. */
export function Thumb({ f, h = 128 }: { f: any; h?: number }) {
  const key = `${f.id}:${f.version || 1}`;
  const img = v2cat(f.kind, f.name) === "image";
  const cached = thumbs.get(key);
  const [url, setUrl] = useState<string | null | undefined>(cached && (cached.url || Date.now() - cached.at < 60000) ? cached.url : undefined);
  const [shown, setShown] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const skip = ["blocked", "checking"].includes(f.status);
  useEffect(() => {
    if (skip || url !== undefined) return;
    let live = true;
    const io = new IntersectionObserver(es => {
      if (!es.some(e => e.isIntersecting)) return;
      io.disconnect();
      getThumb(f.id).then(u => { thumbs.set(key, { url: u, at: Date.now() }); if (live) setUrl(u); });
    }, { rootMargin: "200px" });
    if (box.current) io.observe(box.current);
    return () => { live = false; io.disconnect(); };
  }, [key, skip, url]);   // eslint-disable-line
  const none = skip || url === null;
  return <div ref={box} className={"thumb" + (img ? " img" : "")} style={{ height: h }}>
    {url && <img src={url} alt="" draggable={false} className={shown ? "on" : ""} onLoad={() => setShown(true)} onError={() => setUrl(null)} />}
    {none && <span className="tyw"><TypeIcon kind={f.kind} name={f.name} size={48} /></span>}
  </div>;
}

// ---------------------------------------------------------------- Share dialog v2 (file or folder)
// Notion-style: open requests on top, then invite (people, firms or emails; scope; level; end date),
// then everyone with access and where it comes from. Inherited access is changed only where it is set.
const LV: Record<string, string> = { view: "View only", edit: "Edit", upload: "Upload only", none: "No access", download_marked: "View only", download_original: "View only" };
const lv = (l?: string | null) => LV[l || "none"] || LEVELS[l || "none"] || l || "";
export const pathOf = (room: any, folderId?: string | null): string[] => {
  const by = new Map<string, any>((room?.folders || []).map((f: any) => [f.id, f])), out: string[] = [];
  for (let f = folderId ? by.get(folderId) : null, k = 0; f && k < 64; f = f.parent_id ? by.get(f.parent_id) : null, k++) out.unshift(f.name);
  return out;
};
const toEndOf = (d: string) => d ? new Date(d + "T23:59:59").toISOString() : null;
const plusDays = (n: number) => { const d = new Date(Date.now() + n * 864e5); return isoDay(d.toISOString()); };
const ago2 = (iso?: string | null) => { if (!iso) return ""; const m = (Date.now() - new Date(iso).getTime()) / 6e4;
  return m < 1 ? "just now" : m < 60 ? `${Math.round(m)} min ago` : m < 24 * 60 ? `${Math.round(m / 60)} h ago` : fmtDate(iso).replace(/ \d{4}$/, ""); };
const dayShort = (iso?: string | null) => iso ? fmtDate(iso).replace(new RegExp(` ${new Date().getFullYear()}$`), "") : "";

type Chip = { kind: "group" | "person" | "email"; id: string; label: string; sub?: string };
type Scope = "file" | "folder_only" | "folder";
type Tgt = { kind: "file" | "folder"; id: string };

/** A level shown at the end of an access row, with its menu. Inherited levels are muted. */
function LevelMenu({ label, inherited, items, name }: { label: string; inherited?: boolean; items: MenuItem[]; name: string }) {
  return <MenuButton className={"lvq" + (inherited ? " inh" : "")} menuClass="lvm" label={`Access for ${name}: ${label}`} items={items}><span>{label}</span><I n="down" s /></MenuButton>;
}

export function ShareDialog({ fileId, folderId, room, onClose, onChanged }: { fileId?: string; folderId?: string; room: any; onClose: () => void; onChanged: () => void }) {
  const act = useAct(), toast = useToast();
  const phone = usePhone();     // phone (PHONE_SPEC 7): Cancel, "Share", Send in the title row; the choices as rows
  const [tgt, setTgt] = useState<Tgt>(fileId ? { kind: "file", id: fileId } : { kind: "folder", id: folderId! });
  const isFile = tgt.kind === "file";
  const share = useLoad<any>(() => api.get(isFile ? `/files/${tgt.id}/share` : `/folders/${tgt.id}/share`), [tgt.kind, tgt.id]);
  const reqs = useLoad<any>(() => api.get(`/access-requests?${isFile ? "file_id" : "folder_id"}=${tgt.id}`).catch(() => ({ open: [], earlier: [] })), [tgt.kind, tgt.id]);
  const firmPeople = useLoad<any[]>(() => isFile ? Promise.resolve([]) : api.get(`/folders/${tgt.id}/people`).catch(() => []), [tgt.kind, tgt.id]);
  const [page, setPage] = useState<"main" | "settings">("main");
  const [chips, setChips] = useState<Chip[]>([]);
  const [q, setQ] = useState(""), [sugg, setSugg] = useState(false), [act2, setAct2] = useState(0);
  // How far an invite reaches (029). From a file: this file, the files in its folder, or everything in its
  // folder. From a folder: everything inside it, or only the files directly in it.
  const [scope, setScope] = useState<Scope>(fileId ? "file" : "folder");
  const [level, setLevel] = useState<"view" | "edit">("view");
  const [ends, setEnds] = useState(""), [dating, setDating] = useState(false);
  const [msg, setMsg] = useState(""), [busy, setBusy] = useState(false);
  const [openFirms, setOpenFirms] = useState<Set<string>>(new Set());
  const [earlier, setEarlier] = useState<boolean | null>(null);
  const [replies, setReplies] = useState<Record<string, { m: string; l: string; busy?: boolean }>>({});
  const field = useRef<HTMLInputElement>(null);
  useEffect(() => {
    const k = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || document.querySelector(".menu")) return;       // an open menu closes first
      if (sugg) { setSugg(false); return; }
      if (page === "settings") { setPage("main"); return; }
      onClose();
    };
    window.addEventListener("keydown", k); return () => window.removeEventListener("keydown", k);
  }, [onClose, sugg, page]);
  const d = share.data;
  const reloadAll = () => { share.reload(); reqs.reload(); firmPeople.reload(); onChanged(); };
  const run = async (fn: () => Promise<any>, ok?: string) => { const r = await act(fn, ok); if (r) reloadAll(); return r; };

  const name = !d ? "" : isFile ? d.file.name : d.folder.name;
  const folderOfFile = isFile && d ? d.file.folder_id : null;
  const parentId = !isFile && d ? d.folder.parent_id : null;
  const where = !d ? [] : isFile ? pathOf(room, d.file.folder_id) : pathOf(room, d.folder.parent_id);
  const parentName = parentId ? (room.folders || []).find((f: any) => f.id === parentId)?.name : null;
  const goFolder = (id: string) => { setTgt({ kind: "folder", id }); setPage("main"); setChips([]); setOpenFirms(new Set()); setEarlier(null); setScope("folder"); };

  let phoneSend: React.ReactNode = null;
  const shell = (body: React.ReactNode, foot: React.ReactNode, head?: React.ReactNode) =>
    <DialogFrame label={`Share ${name}`} className="shd v2" onClose={onClose} footer={foot}
      header={phone ? (page === "settings" ? <>{head}<span className="mht"><h2>Settings</h2><small className="ell">{name}</small></span><span /></>
        : <><button className="pshc" onClick={onClose}>Cancel</button><span className="mht"><h2>Share</h2>{name && <small className="ell">{name}</small>}</span>{phoneSend || <span />}</>) : <>{head}<span className="mht"><h2 className="ell">{page === "settings" ? "Settings" : `Share "${name}"`}</h2>
          {page === "main" && <small className="ell">{where.length ? `In ${where.join(" › ")}` : room?.room?.name ? `In ${room.room.name}` : ""}</small>}</span>
          <span className="grow" />
          {page === "main" && d && <button className="btn ic ghost sm" aria-label="Settings" title="Settings" onClick={() => setPage("settings")}><I n="gear" /></button>}</>}>
      {body}</DialogFrame>;
  if (!d) return shell(<div className="shload"><Skel kind="line" n={4} /></div>, <><span className="grow" /><button className="btn dark" onClick={onClose}>Done</button></>);

  // ---- settings behind the gear: the file's own switches, or the folder's downloads and alerts
  if (page === "settings") {
    const back = <button className="btn ic ghost sm" aria-label="Back" onClick={() => setPage("main")}><span className="back"><I n="chev" /></span></button>;
    if (isFile) {
      const st = d.settings, settings = (body: any) => run(() => api.patch(`/files/${tgt.id}/share`, body));
      return shell(<div className="share">
        <label className="shopt"><input type="checkbox" checked={!!st.restricted} onChange={e => settings({ restricted: e.target.checked })} />
          <span>Only the firms and people added here can open it<small>Off: everyone with access to {d.file.folder} can</small></span></label>
        <label className="shopt"><input type="checkbox" checked={st.notify_on_open} onChange={e => settings({ notify_on_open: e.target.checked })} />
          <span>Email me when someone outside Surge opens it{st.notify_on_open && !st.notify_me && st.notify_name && <small>Emails go to {st.notify_name}</small>}</span></label>
        <label className="shopt"><input type="checkbox" checked={st.questions} onChange={e => settings({ questions: e.target.checked })} />
          <span>People outside Surge can ask questions about it</span></label>
        <label className="shopt"><input type="checkbox" checked={!!st.access_ends_at || dating} onChange={e => e.target.checked ? setDating(true) : (setDating(false), settings({ access_ends_at: null }))} />
          <span>End everyone's access on a date
            {(st.access_ends_at || dating) && <input className="inp sm" type="date" aria-label="End date" value={isoDay(st.access_ends_at)} min={isoDay(new Date().toISOString())}
              onChange={e => { setDating(false); settings({ access_ends_at: toEndOf(e.target.value) }); }} />}</span></label>
      </div>, <><span className="grow" /><button className="btn dark" onClick={() => setPage("main")}>Done</button></>, back);
    }
    const fo = (room.folders || []).find((f: any) => f.id === tgt.id) || d.folder;
    const own = room.downloads_set?.[tgt.id], dlSet = own !== undefined && own !== null;
    const par = parentId ? (room.folders || []).find((f: any) => f.id === parentId) : null;
    const setDl = (v: string) => run(() => api.patch(`/folders/${tgt.id}`, { downloads: v === "" ? null : v === "on" }));
    return shell(<div className="share">
      <div className="shset"><span className="t"><b>Downloads</b><small>Outside people get a PDF with their own mark</small></span>
        <LevelPick wide value={par ? (dlSet ? (own ? "on" : "off") : "") : (fo.downloads ? "on" : "off")} shown={(dlSet ? own : par ? par.downloads : fo.downloads) ? "Marked PDF" : "Off"}
          inherited={!!par && !dlSet} label="Downloads" disabled={!may(room.can, "people.access")}
          options={[...(par ? [["", `Same as ${par.name}`, par.downloads ? "Marked PDF" : "Off"] as any, "-" as any] : []), ["off", "Off"], ["on", "Marked PDF"]]} onPick={v => setDl(par ? v : v === "on" ? "on" : "")} /></div>
    </div>, <><span className="grow" /><button className="btn dark" onClick={() => setPage("main")}>Done</button></>, back);
  }

  // ---- who is who
  const groups: any[] = d.groups || [];
  const folderPeopleOfFile: any[] = isFile ? (d.folder_people || []).filter((p: any) => !(d.entries || []).some((e: any) => e.account_id === p.account_id)) : [];
  const byFolder = new Set<string>(folderPeopleOfFile.map((p: any) => p.account_id));
  const entryOf = (kind: "group" | "person", id: string) => isFile ? (d.entries || []).find((e: any) => (kind === "group" ? e.group_id : e.account_id) === id) : null;
  const filePeople: any[] = isFile ? d.people || [] : [];
  const folderPeople: any[] = isFile ? [] : firmPeople.data || [];
  const canManage = may(room.can, isFile ? "files.share" : "people.access"), giveEdit = may(room.can, "share.edit");
  const canInvite = may(room.can, "people.invite");

  // ---- the people field: firms and people of the room, or an email address
  const term = q.trim().toLowerCase();
  const isEmail = /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(term);
  const taken = new Set(chips.map(c => c.kind + c.id));
  const roomGroups: any[] = room.groups || [];
  const roomPeople: any[] = isFile ? filePeople.map(p => ({ id: p.account_id, name: p.name, email: p.email, org: p.org }))
    : [...new Map([...folderPeople.map((p: any) => [p.account_id, { id: p.account_id, name: p.name, email: p.email, org: p.org }]), ...(d.people || []).map((p: any) => [p.id, { id: p.id, name: p.name, email: p.email, org: p.org }])] as any).values()];
  const match = (...s: string[]) => !term || s.some(x => (x || "").toLowerCase().includes(term));
  const options: Chip[] = [
    ...roomGroups.filter(g => !taken.has("group" + g.id) && match(g.name)).map(g => ({ kind: "group" as const, id: g.id, label: g.name, sub: plural(g.people, "person", "people") })),
    ...roomPeople.filter((p: any) => !taken.has("person" + p.id) && match(p.name, p.email, p.org)).map((p: any) => ({ kind: "person" as const, id: p.id, label: p.name, sub: [p.org, p.email].filter(Boolean).join(" · ") })),
    ...(isEmail && canInvite && !roomPeople.some((p: any) => (p.email || "").toLowerCase() === term) && !taken.has("email" + term) ? [{ kind: "email" as const, id: term, label: term, sub: "Not in this room yet. Invite by email" }] : []),
  ].slice(0, 8);
  const addChip = (c?: Chip) => { if (!c) return; setChips(cs => [...cs, c]); setQ(""); setAct2(0); field.current?.focus(); };
  const hasEmail = chips.some(c => c.kind === "email");
  const invite = async () => {
    if (!chips.length || busy) return;
    setBusy(true);
    const ends_at = ends ? toEndOf(ends) : null, onFolder = !isFile || scope !== "file", fo = isFile ? folderOfFile : tgt.id, subfolders = scope === "folder";
    let ok = 0;
    for (const c of chips) {
      const r = await act(() => c.kind === "email"
        ? api.post(isFile ? `/files/${tgt.id}/share/email` : `/folders/${tgt.id}/share/email`, { email: c.id, level, ends_at, message: msg.trim() || null, ...(isFile ? { scope } : { subfolders }) })
        : onFolder
          ? api.put(c.kind === "group" ? `/folders/${fo}/perms/${c.id}` : `/folders/${fo}/people/${c.id}`, { level, ends_at, subfolders })
          : api.put(`/files/${tgt.id}/share/${c.kind === "group" ? "groups" : "people"}/${c.id}`, { level, ends_at }));
      if (r) ok++;
    }
    setBusy(false);
    if (ok) {
      const fname = isFile ? d.file.folder : name;
      const what = isFile && scope === "file" ? name : scope === "folder_only" ? `the files in ${fname}` : `everything in ${fname}`;
      toast(`${ok === 1 ? chips[0].label : plural(ok, "invite")} ${ok === 1 ? "can" : "added; they can"} ${level === "edit" ? "edit" : "view"} ${what}.`);
      setChips([]); setMsg(""); setEnds(""); reloadAll();
    }
  };

  // ---- requests
  const open: any[] = reqs.data?.open || [], past: any[] = reqs.data?.earlier || [];
  const showEarlier = earlier ?? !open.length;
  const levelNow = (r: any) => { const p = isFile ? filePeople.find(x => x.account_id === r.account_id)?.level : (d.people || []).find((x: any) => x.id === r.account_id)?.level;
    return p && p !== "none" ? `${lv(p)} now` : ""; };
  const answer = async (r: any, yes: boolean) => {
    const rp: { m: string; l: string; busy?: boolean } = replies[r.id] || { m: "", l: r.want };
    setReplies(x => ({ ...x, [r.id]: { ...rp, busy: true } }));
    try {
      await api.put(`/access-requests/${r.id}`, yes ? { approve: rp.l, message: rp.m.trim() || null } : { decline: true, message: rp.m.trim() || null });
      toast(yes ? `${r.name} can now ${rp.l === "edit" ? "edit" : "view"} ${r.item_name || name}. They are emailed.` : `Declined. ${r.name} is emailed.`);
    } catch (e: any) { toast(e?.message || "Something went wrong", { bad: true }); }
    reloadAll();
  };
  const asked = (r: any) => r.want === "edit" ? (isFile ? "asked to edit this file" : `asked to edit ${r.item_name || name}`) : isFile ? "asked for this file" : `asked for ${r.item_name || name}`;
  const outcome = (r: any) => r.status === "approved" ? `Approved as ${lv(r.granted)} by ${r.decided_by || "Surge"} · ${dayShort(r.decided_at)}` : `Declined by ${r.decided_by || "Surge"} · ${dayShort(r.decided_at)}`;

  // ---- access rows
  const surge = <div className="shrow"><span className="av surge">SP</span><span className="t"><span className="ell">Surge Private Equity</span><small>Everyone at Surge</small></span><SeesCell fileId={isFile ? tgt.id : null} everything /><span className="shfix">Full access</span></div>;
  const inheritedMenu = (lvl: string, from: { id: string; name: string } | null, extra?: MenuItem[], filesOnly?: boolean): MenuItem[] => from
    ? [{ head: `${lv(lvl)}, set on ${from.name}${filesOnly ? " for its files only" : ""}` }, { label: `Change on ${from.name}`, icon: "arrowupright", fn: () => goFolder(from.id) }, ...(extra || [])]
    : [{ head: `${lv(lvl)}, set on ${room?.room?.name || "the room"}` }];
  /** "From Financials", or "From Financials, files only" when that grant stops at its own files. */
  const fromLine = (from: string, filesOnly?: boolean) => `From ${from}${filesOnly ? ", files only" : ""}`;
  /** The reach of a grant set on this folder, as two choices under its levels. */
  const reachItems = (subfolders: boolean, put: (subfolders: boolean) => void): MenuItem[] => ["-",
    { label: `${name} and everything inside`, sub: REACH_ALL, check: subfolders, fn: () => { if (!subfolders) put(true); } },
    { label: `Only files in ${name}`, sub: REACH_FILES, check: !subfolders, fn: () => { if (subfolders) put(false); } }];
  const fileGroupRow = (g: any) => {
    const e = entryOf("group", g.id), own = e && !e.hidden, inh = !own && !!g.from_folder_id;
    const from = inh ? { id: g.from_folder_id, name: g.from_folder || d.file.folder } : null;
    const put = (body: any) => run(() => api.put(`/files/${tgt.id}/share/groups/${g.id}`, body));
    const items: MenuItem[] = own || !inh ? [{ label: "View only", check: g.level !== "edit", fn: () => put({ level: "view", ends_at: e?.ends_at ?? null }) },
      editChoice(giveEdit, g.level === "edit", () => put({ level: "edit", ends_at: e?.ends_at ?? null })), "-",
      { label: "Remove", danger: true, fn: () => g.folder_level ? put({ hidden: true }) : run(() => api.del(`/files/${tgt.id}/share/groups/${g.id}`)) }]
      : inheritedMenu(g.level, from, canManage ? ["-", { label: "Remove from this file", danger: true, fn: () => put({ hidden: true }) }] : [], g.from_subfolders === false);
    const people = filePeople.filter(p => (p.groups || []).includes(g.name) && !p.by_name && !p.hidden && p.level && !byFolder.has(p.account_id));
    return firmRow(g, people.map(p => ({ id: p.account_id, name: p.name, org: p.org || g.name, level: p.level })), inh ? fromLine(from!.name, g.from_subfolders === false) : e?.ends_at ? `Until ${fmtDate(e.ends_at)}` : "", items, inh);
  };
  const folderGroupRow = (g: any) => {
    const inh = !!g.from, reach = g.subfolders !== false;
    const put = (level: string | null, subfolders?: boolean) => run(() => api.put(`/folders/${tgt.id}/perms/${g.id}`, { level, ends_at: level ? g.ends_at ?? null : null, subfolders }),
      subfolders === undefined ? undefined : subfolders ? `${g.name}: everything in ${name}.` : `${g.name}: only the files in ${name}.`);
    const items: MenuItem[] = inh ? inheritedMenu(g.level, g.from, canManage ? ["-", { label: "No access here", danger: true, fn: () => put("none") }] : [])
      : [...(parentId ? [{ label: `Same as ${parentName || "the folder above"}`, fn: () => put(null) } as MenuItem, "-" as MenuItem] : []),
        { label: "View only", check: g.level === "view", fn: () => put("view") }, editChoice(giveEdit, g.level === "edit", () => put("edit")),
        { label: "Upload only", check: g.level === "upload", sub: "Can send files, cannot see them", fn: () => put("upload") },
        ...reachItems(reach, sub => put(g.level, sub)), "-",
        { label: "No access", danger: true, fn: () => put(parentId ? "none" : null) }];
    const people = folderPeople.filter((p: any) => (p.group_ids || []).includes(g.id)).map((p: any) => ({ id: p.account_id, name: p.name, org: g.name,
      level: p.own !== null && p.own !== undefined ? p.own : g.level, own: p.own !== null && p.own !== undefined }));
    return firmRow(g, people, inh ? fromLine(g.from.name) : [!reach && "Files only", g.ends_at && `Until ${fmtDate(g.ends_at)}`].filter(Boolean).join(" · "), items, inh);
  };
  const firmRow = (g: any, people: any[], from: string, items: MenuItem[], inh: boolean) => {
    const isOpen = openFirms.has(g.id);
    const flip = () => setOpenFirms(s => { const n = new Set(s); n.has(g.id) ? n.delete(g.id) : n.add(g.id); return n; });
    return <div key={g.id} className={"shfirm" + (isOpen ? " open" : "")}>
      <div className="shrow">
        <Avatar name={g.name} org={g.name} />
        <button className="t shfb" aria-expanded={isOpen} onClick={flip}><span className="ell">{g.name}</span>
          <small className="ell">{[plural(g.people, "person", "people"), from].filter(Boolean).join(" · ")}</small></button>
        <SeesCell fileId={isFile ? tgt.id : null} group={g} />{canManage ? <LevelMenu name={g.name} label={lv(g.level)} inherited={inh} items={items} /> : <span className={"shfix" + (inh ? " inh" : "")}>{lv(g.level)}</span>}
      </div><SeesFollow fileId={isFile ? tgt.id : null} group={g} />
      <div className="shkids"><div>{people.length ? people.map(p => <div key={p.id} className="shrow kid">
        <Avatar sm name={p.name} org={p.org} /><span className="t"><span className="ell">{p.name}</span><small className="ell">{p.own ? "Set here" : `From ${g.name}`}</small></span>
        <SeesCell fileId={isFile ? tgt.id : null} person={p.id} />{canManage ? <LevelMenu name={p.name} label={lv(p.level)} inherited={!p.own} items={personItems(p.id, p.level, !!p.own)} /> : <span className="shfix inh">{lv(p.level)}</span>}
      </div>) : <div className="shnone2">{firmPeople.data === null && !isFile ? "Loading" : "Nobody in this firm has access here"}</div>}</div></div>
    </div>;
  };
  const personItems = (aid: string, level: string, own: boolean, subfolders?: boolean): MenuItem[] => {
    const put = (body: any) => run(() => isFile ? api.put(`/files/${tgt.id}/share/people/${aid}`, body) : api.put(`/folders/${tgt.id}/people/${aid}`, body));
    return [...(!isFile && own ? [{ label: "Same as their firm", fn: () => put({ level: null }) } as MenuItem, "-" as MenuItem] : []),
      { label: "View only", check: level !== "edit" && level !== "none", fn: () => put({ level: "view" }) }, editChoice(giveEdit, level === "edit", () => put({ level: "edit" })),
      ...(!isFile && own && subfolders !== undefined && level !== "none" ? reachItems(subfolders, sub => put({ level, subfolders: sub })) : []), "-",
      { label: isFile ? "Remove" : "No access", danger: true, fn: () => isFile ? put({ hidden: true }) : put({ level: "none" }) }];
  };
  const direct = isFile
    ? [...(d.entries || []).filter((e: any) => e.account_id && !e.hidden).map((e: any) => { const p = filePeople.find(x => x.account_id === e.account_id) || {};
      return { id: e.account_id, name: e.name, org: e.org, sub: e.link_id ? `${e.email} · From link` : p.member_status === "invited" && !p.would_have ? "Invited · this file only" : e.email, level: e.level, own: true, from: null, ends: e.ends_at }; }),
      // people given this file's folder, or a folder above it, by name: changed where it is set
      ...folderPeopleOfFile.map((p: any) => ({ id: p.account_id, name: p.name, org: p.org, sub: [p.email, fromLine(p.from_folder, p.from_subfolders === false), p.link_id ? "From link" : ""].filter(Boolean).join(" · "),
        level: p.level, own: false, from: { id: p.from_folder_id, name: p.from_folder }, filesOnly: p.from_subfolders === false, ends: p.ends_at }))]
    : (d.people || []).filter((p: any) => p.level && p.level !== "none").map((p: any) => ({ id: p.id, name: p.name, org: p.org,
      sub: [p.email, p.from ? fromLine(p.from.name) : p.subfolders === false ? "Files only" : "", !p.from && p.link_id ? "From link" : ""].filter(Boolean).join(" · "),
      level: p.level, own: !p.from, from: p.from, subfolders: p.subfolders !== false, ends: p.ends_at }));
  const shownGroups = isFile ? groups.filter((g: any) => g.level) : groups;

  const copy = () => navigator.clipboard?.writeText(`${location.origin}/#/room/${room.room.id}/files/${tgt.id}`).then(() => toast("Link copied. Only people with access can open it."));
  const endLabel = ends ? `Until ${fmtDate(toEndOf(ends))}` : "No end date";

  phoneSend = <button className="pshs" disabled={!chips.length || busy} onClick={invite}>{busy ? "Sending" : "Send"}</button>;
  return shell(<div className="share">
    {open.map(r => { const rp: { m: string; l: string; busy?: boolean } = replies[r.id] || { m: "", l: r.want };
      return <div key={r.id} className="rqbox">
        <Avatar name={r.name} org={r.org || r.name} />
        <div className="rqb">
          <div className="rq1"><b>{r.name}</b> {asked(r)}</div>
          <div className="rq2">{[r.org, levelNow(r), ago2(r.created_at)].filter(Boolean).join(" · ")}</div>
          {r.note && <div className="rq3">"{r.note}"</div>}
          <input className="inp rqm" placeholder="Add a message (optional)" aria-label={`Message to ${r.name}`} maxLength={1000} value={rp.m} onChange={e => setReplies(x => ({ ...x, [r.id]: { ...rp, m: e.target.value } }))} />
          <div className="rqa">
            <MenuButton className="shsel" label="Level" items={[{ label: "View only", check: rp.l === "view", fn: () => setReplies(x => ({ ...x, [r.id]: { ...rp, l: "view" } })) },
              editChoice(giveEdit, rp.l === "edit", () => setReplies(x => ({ ...x, [r.id]: { ...rp, l: "edit" } })))]}>{lv(rp.l)}<I n="down" s /></MenuButton>
            <button className="btn dark" disabled={rp.busy} onClick={() => answer(r, true)}>Approve</button>
            <button className="btn ghost" disabled={rp.busy} onClick={() => answer(r, false)}>Decline</button>
          </div>
        </div>
      </div>; })}
    {past.length > 0 && <div className="rqold">
      <button className={"rqh" + (showEarlier ? " open" : "")} aria-expanded={showEarlier} onClick={() => setEarlier(!showEarlier)}>Earlier requests<I n="down" s /></button>
      <div className={"rqlist" + (showEarlier ? " open" : "")}><div>{past.map(r => <div key={r.id} className="rqrow"><span>{r.name} {r.want === "edit" ? "asked to edit" : `asked for ${r.item_name || name}`}</span><span className="mute">{outcome(r)}</span></div>)}</div></div>
    </div>}

    {(canManage || canInvite) && <div className="shinv">
      <div className={"shfield" + (chips.length ? " has" : "")} onClick={() => field.current?.focus()}>
        {chips.map(c => <span key={c.kind + c.id} className="shchip">{c.kind === "group" && <I n="building" s />}{c.label}
          <button aria-label={`Remove ${c.label}`} onClick={e => { e.stopPropagation(); setChips(cs => cs.filter(x => x !== c)); }}><I n="x" s /></button></span>)}
        <input ref={field} placeholder={chips.length ? "" : "Add people, firms or emails"} aria-label="Add people, firms or emails" value={q}
          onChange={e => { setQ(e.target.value); setSugg(true); setAct2(0); }} onFocus={() => setSugg(true)} onBlur={() => setTimeout(() => setSugg(false), 150)}
          onKeyDown={e => {
            if (e.key === "ArrowDown" && options.length) { e.preventDefault(); setAct2(a => (a + 1) % options.length); }
            else if (e.key === "ArrowUp" && options.length) { e.preventDefault(); setAct2(a => (a - 1 + options.length) % options.length); }
            else if ((e.key === "Enter" || e.key === ",") && term) { e.preventDefault(); addChip(options[act2] || (isEmail ? { kind: "email", id: term, label: term } : undefined)); }
            else if (e.key === "Backspace" && !q && chips.length) setChips(cs => cs.slice(0, -1));
          }} />
        {sugg && (term || !chips.length) && options.length > 0 && <div className="shmenu" role="listbox">
          {options.map((o, k) => <button key={o.kind + o.id} role="option" aria-selected={k === act2} className={"shopt2" + (k === act2 ? " on" : "")}
            onMouseDown={e => e.preventDefault()} onMouseEnter={() => setAct2(k)} onClick={() => addChip(o)}>
            {o.kind === "group" ? <Avatar name={o.label} org={o.label} /> : o.kind === "email" ? <span className="shav"><I n="mail" s /></span> : <Avatar name={o.label} org={o.sub} />}
            <span className="t"><span className="ell">{o.label}</span><small className="ell">{o.sub}</small></span>{k === act2 && <kbd className="shent">Enter</kbd>}</button>)}
        </div>}
      </div>
      <div className="shopts">
        {isFile ? <MenuButton className="shsel" label="Scope" menuClass="scm" items={[
          { label: "This file", sub: `Only ${name}`, check: scope === "file", fn: () => setScope("file") },
          { label: `Files in ${d.file.folder}`, sub: REACH_FILES, check: scope === "folder_only", fn: () => setScope("folder_only") },
          { label: `Everything in ${d.file.folder}`, sub: REACH_ALL, check: scope === "folder", fn: () => setScope("folder") }]}>
          {phone && <span className="pshl">Applies to</span>}<span className="ell">{scope === "file" ? "This file" : scope === "folder_only" ? `Files in ${d.file.folder}` : `Everything in ${d.file.folder}`}</span><I n="down" s /></MenuButton>
          : <MenuButton className="shsel" label="Scope" menuClass="scm" items={[
          { label: `${name} and everything inside`, sub: REACH_ALL, check: scope !== "folder_only", fn: () => setScope("folder") },
          { label: `Only files in ${name}`, sub: REACH_FILES, check: scope === "folder_only", fn: () => setScope("folder_only") }]}>
          {phone && <span className="pshl">Applies to</span>}<span className="ell">{scope === "folder_only" ? `Only files in ${name}` : `Everything in ${name}`}</span><I n="down" s /></MenuButton>}
        <MenuButton className="shsel" label="Level" items={[{ label: "View only", check: level === "view", fn: () => setLevel("view") }, editChoice(giveEdit, level === "edit", () => setLevel("edit"))]}>
          {phone && <span className="pshl">Access</span>}{lv(level)}<I n="down" s /></MenuButton>
        {dating ? <label className="shsel shdt">{phone ? <span className="pshl">Ends</span> : <I n="clock" s />}<input type="date" autoFocus aria-label="Access ends on" value={ends} min={isoDay(new Date().toISOString())}
          onChange={e => { setEnds(e.target.value); }} onBlur={() => setDating(false)} /></label>
          : <MenuButton className="shsel" label="End date" items={[{ label: "No end date", check: !ends, fn: () => setEnds("") }, "-",
            { label: "In 7 days", fn: () => setEnds(plusDays(7)) }, { label: "In 30 days", fn: () => setEnds(plusDays(30)) }, { label: "In 90 days", fn: () => setEnds(plusDays(90)) },
            { label: "On a date", fn: () => setDating(true) }]}>{phone ? <span className="pshl">Ends</span> : <I n="clock" s />}{endLabel}<I n="down" s /></MenuButton>}
        {!phone && <><span className="grow" />
        <button className="btn dark" disabled={!chips.length || busy} onClick={invite}>{busy ? "Inviting" : "Invite"}</button></>}
      </div>
      {hasEmail && <textarea className="inp nnote shmsg2" placeholder="Message (optional)" maxLength={2000} value={msg} aria-label="Message" onChange={e => setMsg(e.target.value)} />}
    </div>}

    <SeesHead fileId={isFile ? tgt.id : null}>People with access</SeesHead>
    {surge}
    {shownGroups.filter((g: any) => g.level).map((g: any) => isFile ? fileGroupRow(g) : folderGroupRow(g))}
    {direct.map((p: any) => <div key={p.id} className="shrow">
      <Avatar name={p.name} org={p.org} /><span className="t"><span className="ell">{p.name}</span><small className="ell">{[p.sub, p.ends ? `Until ${fmtDate(p.ends)}` : ""].filter(Boolean).join(" · ")}</small></span>
      <SeesCell fileId={isFile ? tgt.id : null} person={p.id} />{canManage ? <LevelMenu name={p.name} label={lv(p.level)} inherited={!p.own} items={p.own ? personItems(p.id, p.level, true, p.subfolders) : inheritedMenu(p.level, p.from, undefined, p.filesOnly)} />
        : <span className="shfix">{lv(p.level)}</span>}</div>)}
    {!isFile && (d.removed_here || []).length > 0 && <>
      <div className="shh2">Access removed here</div>
      {d.removed_here.map((g: any) => <div key={g.id} className="shrow gone">
        <Avatar name={g.name} org={g.name} /><span className="t"><span className="ell">{g.name}</span><small className="ell">{lv(g.above_level)} on {g.above_from?.name || parentName} · No access here</small></span>
        {canManage && <button className="btn ghost sm" onClick={() => run(() => api.put(`/folders/${tgt.id}/perms/${g.id}`, { level: null }), `${g.name}: ${lv(g.above_level)} again, same as ${g.above_from?.name || parentName}.`)}>Restore</button>}
      </div>)}</>}
    <LinkSection target={isFile ? { file_id: tgt.id } : { folder_id: tgt.id }} key={tgt.kind + tgt.id} canManage={canManage} giveEdit={giveEdit}
      published={!isFile || d.file.status === "published"} onChanged={reloadAll} folderName={isFile ? undefined : name} />
  </div>, <>
    <button className="btn" onClick={copy}><I n="link" />Copy link</button>{phone ? <><span className="grow" /><button className="btn" onClick={() => setPage("settings")}><I n="gear" />Settings</button></>
      : <><SeesNote fileId={isFile ? tgt.id : null}><span className="shonly">Only people with access can open it</span></SeesNote><span className="grow" />
    <button className="btn dark" onClick={onClose}>Done</button></>}</>);
}

// ---------------------------------------------------------------- share links (Notion-style, 019_share_links.sql)
const REFUSED: Record<string, string> = { claimed: "It is locked to someone else", "other domain": "Another domain", off: "It was off", ended: "It had ended",
  unavailable: "The file is not published, or the creator can no longer share it", paused: "They are paused", removed: "Their access had been taken away",
  hidden: "The file is hidden from them", "no access": "Set to No access", "surge address": "A Surge address", "account disabled": "Their account is disabled" };
type LinkRow = { id: string; audience: "one" | "domain"; domain: string | null; level: "view" | "edit"; ends_at: string | null; subfolders: boolean; created_at: string; created_by: string;
  edited_by: string | null; edited_at: string | null; off_at: string | null; off_by: string | null; claimed_name: string | null; claimed_email: string | null; works: boolean; url: string | null; people: any[] };
const linkTitle = (l: LinkRow) => `${l.audience === "domain" ? `Anyone at ${l.domain}` : "One person"} · ${lv(l.level)}${l.subfolders === false ? " · Files only" : ""}`;
const ended = (l: LinkRow) => !!l.ends_at && new Date(l.ends_at) <= new Date();

/** The settings a link has, as made and as edited: the domain (for "anyone at"), how far a folder link
 *  reaches, the level, the end date. */
function LinkFields({ domain, setDomain, level, setLevel, ends, setEnds, onEnter, giveEdit, folder, reach, setReach }: { domain?: string | null; setDomain?: (v: string) => void; giveEdit: boolean;
  level: "view" | "edit"; setLevel: (v: "view" | "edit") => void; ends: string; setEnds: (v: string) => void; onEnter: () => void;
  folder?: string; reach?: boolean; setReach?: (v: boolean) => void }) {
  const [dating, setDating] = useState(false);
  return <>
    {domain != null && setDomain && <input className="inp lkdom" autoFocus placeholder="northgate.com" aria-label="Domain" value={domain}
      onChange={e => setDomain(e.target.value)} onKeyDown={e => { if (e.key === "Enter") onEnter(); }} />}
    {folder && setReach && <MenuButton className="shsel" label="Scope" menuClass="scm" items={[
      { label: `${folder} and everything inside`, sub: REACH_ALL, check: reach !== false, fn: () => setReach(true) },
      { label: `Only files in ${folder}`, sub: REACH_FILES, check: reach === false, fn: () => setReach(false) }]}>
      <span className="ell">{reach === false ? "Files only" : "Everything inside"}</span><I n="down" s /></MenuButton>}
    <MenuButton className="shsel" label="Level" items={[{ label: "View only", check: level === "view", fn: () => setLevel("view") }, editChoice(giveEdit, level === "edit", () => setLevel("edit"))]}>
      {lv(level)}<I n="down" s /></MenuButton>
    {dating ? <label className="shsel shdt"><I n="clock" s /><input type="date" autoFocus aria-label="Link ends on" value={ends} min={isoDay(new Date().toISOString())}
      onChange={e => setEnds(e.target.value)} onBlur={() => setDating(false)} /></label>
      : <MenuButton className="shsel" label="End date" items={[{ label: "No end date", check: !ends, fn: () => setEnds("") }, "-",
        { label: "In 7 days", fn: () => setEnds(plusDays(7)) }, { label: "In 30 days", fn: () => setEnds(plusDays(30)) }, { label: "In 90 days", fn: () => setEnds(plusDays(90)) },
        { label: "On a date", fn: () => setDating(true) }]}><I n="clock" s />{ends ? `Until ${fmtDate(toEndOf(ends))}` : "No end date"}<I n="down" s /></MenuButton>}
  </>;
}

/** "Share by link": links to this file or folder, who came through each, and making a new one. */
function LinkSection({ target, canManage, giveEdit, published, onChanged, folderName }: { target: { file_id?: string; folder_id?: string }; canManage: boolean; giveEdit: boolean; published: boolean; onChanged: () => void; folderName?: string }) {
  const toast = useToast(), act = useAct();
  const q = target.file_id ? `file_id=${target.file_id}` : `folder_id=${target.folder_id}`;
  const data = useLoad<{ links: LinkRow[]; can_share: boolean }>(() => api.get(`/links?${q}`), [q]);
  const [making, setMaking] = useState(false);
  const [aud, setAud] = useState<"one" | "domain">("one"), [domain, setDomain] = useState("");
  const [level, setLevel] = useState<"view" | "edit">("view"), [ends, setEnds] = useState(""), [reach, setReach] = useState(true);
  const [editing, setEditing] = useState<string | null>(null), [eLevel, setELevel] = useState<"view" | "edit">("view"), [eEnds, setEEnds] = useState(""), [eDomain, setEDomain] = useState("");
  const [eReach, setEReach] = useState(true);
  const folder = target.folder_id ? folderName : undefined;
  const [shownEdit, setShownEdit] = useState<string | null>(null);     // stays rendered while the form closes, so it can animate shut
  const [busy, setBusy] = useState(false), [err, setErr] = useState("");
  const [openRow, setOpenRow] = useState<string | null>(null), [confirm, setConfirm] = useState<string | null>(null);
  const [past, setPast] = useState(false);
  const links = data.data?.links || [];
  const live = links.filter(l => !l.off_at && !ended(l)), gone = links.filter(l => l.off_at || ended(l));
  const reload = () => { data.reload(); onChanged(); };
  if (!data.data || (!canManage && !links.length)) return null;

  const copy = (url: string | null) => url && navigator.clipboard?.writeText(url).then(() => toast("Link copied"), () => toast("Could not copy. Select the link and copy it.", { bad: true }));
  const create = async () => {
    if (aud === "domain" && !/^@?[^\s@]+\.[a-z]{2,}$/i.test(domain.trim())) { setErr("Enter a domain such as northgate.com"); return; }
    setBusy(true); setErr("");
    try {
      const r = await api.post("/links", { ...target, audience: aud, domain: aud === "domain" ? domain.trim() : null, level, ends_at: ends ? toEndOf(ends) : null,
        ...(target.folder_id ? { subfolders: reach } : {}) });
      try { await navigator.clipboard?.writeText(r.url); toast("Link made and copied"); } catch { toast("Link made"); }
      setMaking(false); setDomain(""); setEnds(""); setAud("one"); setLevel("view"); setReach(true); setOpenRow(r.id); reload();
    } catch (e: any) { setErr(e?.message || "Something went wrong"); }
    setBusy(false);
  };
  const patch = async (l: LinkRow, body: any, ok: string) => { if (await act(() => api.patch(`/links/${l.id}`, body), ok)) { setConfirm(null); setEditing(null); reload(); } };
  const startEdit = (l: LinkRow) => {
    setEditing(l.id); setShownEdit(l.id); setOpenRow(l.id); setConfirm(null); setErr("");
    setELevel(l.level); setEEnds(l.ends_at ? isoDay(l.ends_at) : ""); setEDomain(l.domain || ""); setEReach(l.subfolders !== false);
  };
  const save = async (l: LinkRow) => {
    const body: any = {};
    if (eLevel !== l.level) body.level = eLevel;
    if (folder && eReach !== (l.subfolders !== false)) body.subfolders = eReach;
    if (eEnds !== (l.ends_at ? isoDay(l.ends_at) : "")) body.ends_at = eEnds ? toEndOf(eEnds) : null;
    const dom = eDomain.trim().toLowerCase().replace(/^@/, "");
    if (l.audience === "domain" && dom !== l.domain) {
      if (!/^[^\s@]+\.[a-z]{2,}$/i.test(dom)) { setErr("Enter a domain such as northgate.com"); return; }
      body.domain = dom;
    }
    if (!Object.keys(body).length) { setEditing(null); return; }
    setBusy(true); setErr("");
    try { await api.patch(`/links/${l.id}`, body); toast("Link updated"); setEditing(null); reload(); }
    catch (e: any) { setErr(e?.message || "Something went wrong"); }
    setBusy(false);
  };
  const items = (l: LinkRow): MenuItem[] => l.off_at
    ? [{ label: "Turn back on", off: l.level === "edit" && !giveEdit, sub: l.level === "edit" && !giveEdit ? "It gives Edit, and your role cannot give Edit" : "People it let in get that access back",
         fn: () => patch(l, { off: false }, "Link turned back on") },
       { label: "Edit link", fn: () => startEdit(l) }]
    : [{ label: "Edit link", sub: ended(l) ? "Set a later end date to bring it back" : undefined, fn: () => startEdit(l) }, "-",
       { label: "Turn off", danger: true, fn: () => { setConfirm(l.id); setEditing(null); setOpenRow(l.id); } }];
  const status = (l: LinkRow) => l.off_at ? `Turned off by ${l.off_by || "Surge"}, ${fmtDate(l.off_at)}`
    : ended(l) ? `Ended ${fmtDate(l.ends_at)}`
    : !l.works ? (published ? "Not working: its creator can no longer share this" : "Works once the file is published")
    : [l.audience === "one" ? (l.claimed_email ? `Only for ${l.claimed_email}` : "Not used yet")
        : l.people.length ? plural(l.people.length, "person", "people") + " came through" : "Not used yet",
       l.ends_at ? `Ends ${fmtDate(l.ends_at)}` : ""].filter(Boolean).join(" · ");
  const standing = (l: LinkRow, p: any) => !p.granted ? "Had access already" : p.has_entry ? "Has access"
    : p.removed_at ? "Removed by Surge" : l.off_at ? "Back if turned on" : "No access now";
  const row = (l: LinkRow) => {
    const isOpen = openRow === l.id, off = !!l.off_at || ended(l), isEditing = editing === l.id;
    return <div key={l.id} className={"lkrow" + (isOpen ? " open" : "") + (off ? " off" : "")}>
      <div className="shrow">
        <span className="lkic"><I n="link" s /></span>
        <button className="t shfb" aria-expanded={isOpen} onClick={() => { setOpenRow(isOpen ? null : l.id); if (isOpen) setEditing(null); }}>
          <span className="ell">{linkTitle(l)}</span><small className="ell">{status(l)}</small></button>
        {!off && l.url && <button className="btn ghost sm" onClick={() => copy(l.url)}><I n="copy" s />Copy</button>}
        {canManage && <MenuButton className="btn ic ghost sm" label={`More for ${linkTitle(l)}`} items={items(l)}><I n="more" /></MenuButton>}
      </div>
      <div className="shkids"><div className="lkin">
        <div className={"lkmake lkedit" + (isEditing ? " open" : "")}><div>
          {shownEdit === l.id && <div className="lkform">
            <div className="shopts">
              <LinkFields domain={l.audience === "domain" ? eDomain : null} setDomain={setEDomain} level={eLevel} setLevel={setELevel}
                ends={eEnds} setEnds={setEEnds} onEnter={() => save(l)} giveEdit={giveEdit} folder={folder} reach={eReach} setReach={setEReach} />
              <span className="grow" />
              <button className="btn" onClick={() => { setEditing(null); setErr(""); }}>Cancel</button>
              <button className="btn dark" disabled={busy} onClick={() => save(l)}>{busy ? "Saving" : "Save"}</button>
            </div>
            <div className="lkhint">{err ? <span className="err">{err}</span>
              : l.audience === "domain" ? "People who came through keep what it gives them, unless they are not at the new domain."
              : `The person who came through gets the new ${folder ? "scope, " : ""}level and end date.`}</div>
          </div>}
        </div></div>
        <div className="lkmeta">Created by {l.created_by}, {fmtDate(l.created_at)}{l.edited_by && l.edited_at ? ` · Edited by ${l.edited_by}, ${fmtDate(l.edited_at)}` : ""}</div>
        {confirm === l.id && <div className="lkconf"><span className="grow">Turn off? {l.people.some(p => p.has_entry) ? "People who came through it lose that access until it is turned back on." : "Nobody can come through it while it is off."}</span>
          <button className="btn sm" onClick={() => setConfirm(null)}>Cancel</button>
          <button className="btn sm danger" onClick={() => patch(l, { off: true }, "Link turned off")}>Turn off</button></div>}
        {l.people.length ? l.people.map(p => <div key={p.account_id} className="shrow kid">
          <Avatar sm name={p.name || p.email} org={p.org} /><span className="t"><span className="ell">{p.name}</span>
            <small className="ell">{[p.email, `Came ${fmtDate(p.first_at)}`, p.uses > 1 ? `last ${ago2(p.last_at)}` : ""].filter(Boolean).join(" · ")}</small></span>
          <span className="shfix inh">{standing(l, p)}</span></div>)
          : <div className="shnone2">Nobody has come through it yet</div>}
      </div></div>
    </div>;
  };
  return <div className="lksec">
    <div className="lkhead"><span className="shh2">Share by link</span><span className="grow" />
      {canManage && !making && <button className="btn ghost sm" onClick={() => { setMaking(true); setErr(""); }}><I n="plus" s />Create link</button>}</div>
    <div className={"lkmake" + (making ? " open" : "")}><div>
      <div className="lkform">
        <div className="shopts">
          <MenuButton className="shsel" label="Who can use it" items={[
            { label: "One person", sub: "The first to sign in through it; then only them", check: aud === "one", fn: () => setAud("one") },
            { label: "Anyone with an email at a domain", sub: "Everyone at one firm", check: aud === "domain", fn: () => setAud("domain") }]}>
            <span className="ell">{aud === "one" ? "One person" : "Anyone at"}</span><I n="down" s /></MenuButton>
          <LinkFields domain={aud === "domain" ? domain : null} setDomain={setDomain} level={level} setLevel={setLevel} ends={ends} setEnds={setEnds} onEnter={create} giveEdit={giveEdit}
            folder={folder} reach={reach} setReach={setReach} />
          <span className="grow" />
          <button className="btn" onClick={() => { setMaking(false); setErr(""); }}>Cancel</button>
          <button className="btn dark" disabled={busy} onClick={create}>{busy ? "Making" : "Create link"}</button>
        </div>
        <div className="lkhint">{err ? <span className="err">{err}</span> : aud === "one" ? "Locks to the first person who signs in through it." : "Works for anyone who signs in with an email at that domain."}</div>
      </div>
    </div></div>
    {live.map(row)}
    {!live.length && !making && <div className="lknone">{canManage ? "No links. People outside Surge come in only when added above." : "No links."}</div>}
    {gone.length > 0 && <div className="rqold lkpast">
      <button className={"rqh" + (past ? " open" : "")} aria-expanded={past} onClick={() => setPast(!past)}>Turned off and ended ({gone.length})<I n="down" s /></button>
      <div className={"rqlist" + (past ? " open" : "")}><div>{gone.map(row)}</div></div>
    </div>}
  </div>;
}

// ---------------------------------------------------------------- asking for access (outside people)
/** Request access dialog: "Ask for {folder}" or "Request edit access". The answer is always "sent". */
export function RequestDialog({ want, target, name, onClose, onSent }: { want: "view" | "edit"; target: { file_id?: string; folder_id?: string }; name: string; onClose: () => void; onSent?: () => void }) {
  const toast = useToast();
  const [note, setNote] = useState(""), [busy, setBusy] = useState(false);
  const send = async () => {
    setBusy(true);
    try { await api.post("/access-requests", { ...target, want, note: note.trim() || null }); toast("Request sent to Surge"); onSent?.(); onClose(); }
    catch (e: any) { toast(e?.message || "Something went wrong", { bad: true }); setBusy(false); }
  };
  return <Modal className="rqd" title={want === "edit" ? "Request edit access" : `Ask for ${name}`} sub={want === "edit" ? `You can view ${name}. Ask Surge to let you edit it.` : "Surge replies by email."} onClose={onClose}
    footer={<><span className="grow" /><button className="btn" onClick={onClose}>Cancel</button><button className="btn dark" disabled={busy} onClick={send}>{busy ? "Sending" : "Send request"}</button></>}>
    <textarea className="inp nnote rqn" autoFocus placeholder="Add a note (optional)" aria-label="Note" maxLength={1000} value={note} onChange={e => setNote(e.target.value)} />
  </Modal>;
}

/** No access page: a link to something this person cannot open. It shows nothing about the item.
 *  The link does not say whether it is a file or a folder, so the request names it as both; the server
 *  keeps only the one that exists and answers the same either way. */
export function NoAccess({ id }: { id: string }) {
  const [note, setNote] = useState(""), [sent, setSent] = useState(false), [busy, setBusy] = useState(false);
  const toast = useToast();
  const send = async () => {
    setBusy(true);
    try {
      await api.post("/access-requests", { file_id: id, want: "view", note: note.trim() || null });
      await api.post("/access-requests", { folder_id: id, want: "view", note: note.trim() || null });
      setSent(true);
    } catch (e: any) { toast(e?.message || "Something went wrong", { bad: true }); }
    setBusy(false);
  };
  return <div className="noacc"><div className={"nain" + (sent ? " sent" : "")}>
    <span className="natile"><I n={sent ? "check" : "lock"} s /></span>
    <h1>{sent ? "Request sent" : "You don't have access"}</h1>
    <p>{sent ? "We'll email you when Surge replies." : "Ask Surge to open it for you."}</p>
    {sent ? <button className="btn" onClick={() => go("")}><I n="home" s />Go to Home</button> : <>
      <textarea className="inp nnote" placeholder="Add a note (optional)" aria-label="Note" maxLength={1000} value={note} onChange={e => setNote(e.target.value)} />
      <button className="btn dark" disabled={busy} onClick={send}>{busy ? "Sending" : "Request access"}</button></>}
  </div></div>;
}
