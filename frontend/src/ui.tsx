import React, { createContext, CSSProperties, ReactElement, ReactNode, useCallback, useContext, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { createPortal } from "react-dom";
import { api, ApiError, downloadFile } from "./api";

const IC: Record<string, string> = {
  grid: '<rect x="4" y="4" width="7" height="7" rx="1.5"/><rect x="13" y="4" width="7" height="7" rx="1.5"/><rect x="4" y="13" width="7" height="7" rx="1.5"/><rect x="13" y="13" width="7" height="7" rx="1.5"/>',
  home: '<path d="M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z"/>',
  folder: '<path d="M3 6.5a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V18a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  pdf: '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5M9 13h6M9 17h4"/>',
  search: '<circle cx="11" cy="11" r="6.5"/><path d="m20 20-4.2-4.2"/>',
  upload: '<path d="M12 16V4M7 9l5-5 5 5M4 20h16"/>',
  userplus: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c.6-3.4 3.2-5.5 6.5-5.5s5.9 2.1 6.5 5.5M19 8v6M16 11h6"/>',
  users: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c.6-3.4 3.2-5.5 6.5-5.5s5.9 2.1 6.5 5.5M16 4.6a3.5 3.5 0 0 1 0 6.8M18 14.8c2 .7 3.2 2.5 3.5 5.2"/>',
  eye: '<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
  eyeoff: '<path d="M4 4l16 16M10 6.2A9.6 9.6 0 0 1 12 6c6.4 0 10 6 10 6a17 17 0 0 1-3.2 3.8M6.4 7.9A17 17 0 0 0 2 12s3.6 6 10 6c1.5 0 2.9-.3 4.1-.8"/>',
  lock: '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
  side: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/>', chev: '<path d="m9 6 6 6-6 6"/>', down: '<path d="m6 9 6 6 6-6"/>', up: '<path d="m6 15 6-6 6 6"/>',
  x: '<path d="M6 6l12 12M18 6 6 18"/>', check: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
  more: '<circle cx="5" cy="12" r="1.2"/><circle cx="12" cy="12" r="1.2"/><circle cx="19" cy="12" r="1.2"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  alert: '<path d="M12 4 2.5 20h19z"/><path d="M12 10v5M12 17.4v.4"/>',
  shield: '<path d="M12 3 4.5 6v6c0 4.5 3.2 7.7 7.5 9 4.3-1.3 7.5-4.5 7.5-9V6z"/><path d="m9 12 2.2 2.2L15 10.5"/>',
  activity: '<path d="M3 12h4l3-7 4 14 3-7h4"/>',
  scan: '<path d="M4 8V5a1 1 0 0 1 1-1h3M16 4h3a1 1 0 0 1 1 1v3M20 16v3a1 1 0 0 1-1 1h-3M8 20H5a1 1 0 0 1-1-1v-3M7 12h10"/>',
  plus: '<path d="M12 5v14M5 12h14"/>', minus: '<path d="M5 12h14"/>',
  link: '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>',
  trash: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>',
  moon: '<path d="M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5z"/>',
  inbox: '<path d="M3 13 6 5h12l3 8v5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1z"/><path d="M3 13h5l1 3h6l1-3h5"/>',
  panel: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M15 4v16"/>',
  pages: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/><path d="M5.5 8h1.5M5.5 11.5h1.5M5.5 15h1.5"/>',
  send: '<path d="M21 3 10 14M21 3l-7 18-4-7-7-4z"/>',
  pause: '<path d="M8 5v14M16 5v14"/>', play: '<path d="M7 4v16l13-8z"/>',
  msg: '<path d="M4 5h16a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1h-8l-5 4v-4H4a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1z"/>',
  out: '<path d="M10 4H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h4M15 8l4 4-4 4M19 12H9"/>',
  edit: '<path d="M4 20h4L19 9l-4-4L4 16zM14 6l4 4"/>',
  redact: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M7 10h6M7 14h10" stroke-width="3"/>',
  gear: '<circle cx="12" cy="12" r="3"/><path d="M12 2.8v2.4M12 18.8v2.4M2.8 12h2.4M18.8 12h2.4M5.5 5.5l1.7 1.7M16.8 16.8l1.7 1.7M5.5 18.5l1.7-1.7M16.8 7.2l1.7-1.7"/>',
  history: '<path d="M3 12a9 9 0 1 0 3-6.7L3 8M3 3v5h5M12 7v5l3 2"/>',
  copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/>',
  key: '<circle cx="8" cy="15" r="4"/><path d="m11 12 9-9M17 6l3 3M15 8l2 2"/>',
  star: '<path d="m12 3.6 2.55 5.17 5.7.83-4.12 4.02.97 5.68L12 16.62l-5.1 2.68.97-5.68L3.75 9.6l5.7-.83z"/>',
  download: '<path d="M12 4v12M7 11l5 5 5-5M4 20h16"/>',
  folderplus: '<path d="M3 6.5a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V18a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><path d="M12 10.5v6M9 13.5h6"/>',
  mail: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3.5 6.5 8.5 6.5 8.5-6.5"/>',
  building: '<path d="M4 21V5a1 1 0 0 1 1-1h9a1 1 0 0 1 1 1v16M15 9h4a1 1 0 0 1 1 1v11M3 21h18M8 8h3M8 12h3M8 16h3"/>',
  bell: '<path d="M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15zM10 20.5a2 2 0 0 0 4 0"/>',
  list: '<path d="M9 6h11M9 12h11M9 18h11"/><circle cx="4.5" cy="6" r=".9"/><circle cx="4.5" cy="12" r=".9"/><circle cx="4.5" cy="18" r=".9"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.6v.4"/>',
  arrowupright: '<path d="M7 17 17 7M9 7h8v8"/>',
  compare: '<rect x="3" y="4" width="7.5" height="16" rx="1.5"/><rect x="13.5" y="4" width="7.5" height="16" rx="1.5"/><path d="M5.5 9h2.5M5.5 12.5h2.5M16 9h2.5M16 12.5h2.5M16 16h2.5"/>',
  chevl: '<path d="m15 6-6 6 6 6"/>', updown: '<path d="m8 9.5 4-4 4 4M8 14.5l4 4 4-4"/>',
  filter: '<path d="M4 6.5h16M7 12h10M10 17.5h4"/>',
  user: '<circle cx="12" cy="8" r="3.8"/><path d="M4.5 20.5c.8-3.8 3.8-6 7.5-6s6.7 2.2 7.5 6"/>',
  dash: '<rect x="3.5" y="3.5" width="7" height="9" rx="1.6"/><rect x="13.5" y="3.5" width="7" height="5" rx="1.6"/><rect x="13.5" y="11.5" width="7" height="9" rx="1.6"/><rect x="3.5" y="15.5" width="7" height="5" rx="1.6"/>',
  checklist: '<path d="M11 6.5h9M11 12h9M11 17.5h9"/><path d="m3.8 6.5 1.6 1.6L8.2 5.3M3.8 12l1.6 1.6 2.8-2.8M3.8 17.5l1.6 1.6 2.8-2.8"/>',
  dots: '<circle cx="5" cy="12" r="1.7"/><circle cx="12" cy="12" r="1.7"/><circle cx="19" cy="12" r="1.7"/>',
  share: '<path d="M12 15V3.5M8 7.5l4-4 4 4M6 10.5H5a1 1 0 0 0-1 1V20a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-8.5a1 1 0 0 0-1-1h-1"/>',
  addhome: '<rect x="4" y="4" width="16" height="16" rx="3.5"/><path d="M12 8.5v7M8.5 12h7"/>',
  globe: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c2.5 2.6 3.7 5.6 3.7 9s-1.2 6.4-3.7 9c-2.5-2.6-3.7-5.6-3.7-9S9.5 5.6 12 3z"/>',
};
/** An icon as markup, for things drawn outside React (a drag image). */
export const iconSvg = (n: string) => `<svg class="i" viewBox="0 0 24 24" aria-hidden="true">${IC[n] || ""}</svg>`;
export const I = ({ n, s }: { n: string; s?: boolean }) =>
  <svg className={"i" + (s ? " s" : "")} viewBox="0 0 24 24" aria-hidden="true" dangerouslySetInnerHTML={{ __html: IC[n] || "" }} />;

/** The time zone every date is shown in: the person's own (Account page), else the browser's.
 *  Set once /api/me has loaded (App.tsx), before anything is drawn. */
export const BROWSER_ZONE = (() => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC"; } catch { return "UTC"; } })();
let ZONE: string | undefined;
export const setZone = (z?: string | null) => { ZONE = z || undefined; };
const zoned = (o: Intl.DateTimeFormatOptions) => { try { return ZONE ? { ...o, timeZone: ZONE } : o; } catch { return o; } };
export const fmtDate = (iso?: string | null) => iso ? new Date(iso).toLocaleDateString("en-GB", zoned({ day: "numeric", month: "short", year: "numeric" })) : "";
export const fmtDateTime = (iso?: string | null) => iso ? new Date(iso).toLocaleString("en-GB", zoned({ day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })) : "";
/** A day as YYYY-MM-DD in the person's zone, for date inputs. */
/** The exact date and time with the zone's short name, for tooltips. */
export const fmtFull = (iso?: string | null) => iso ? new Date(iso).toLocaleString("en-GB", zoned({ day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", timeZoneName: "short" })) : "";
export const isoDay = (iso?: string | null) => iso ? new Date(iso).toLocaleDateString("en-CA", zoned({})) : "";
/** A short date for lists: "2 h ago", "Yesterday", "10 Oct" (with the year when it is not this one). */
export function when(iso?: string | null) {
  if (!iso) return "";
  const d = new Date(iso), m = Math.round((Date.now() - d.getTime()) / 60000);
  if (m < 1) return "just now";
  if (m < 60) return `${m} min ago`;
  const day = (x: Date) => x.toLocaleDateString("en-CA", zoned({}));
  const today = day(new Date()), yest = day(new Date(Date.now() - 864e5));
  if (day(d) === today) return `${Math.round(m / 60)} h ago`;
  if (day(d) === yest) return "Yesterday";
  const sameYear = d.toLocaleDateString("en-GB", zoned({ year: "numeric" })) === new Date().toLocaleDateString("en-GB", zoned({ year: "numeric" }));
  return d.toLocaleDateString("en-GB", zoned(sameYear ? { day: "numeric", month: "short" } : { day: "numeric", month: "short", year: "numeric" }));
}
/** How long ago, in words; past a week it is the date itself, in the person's zone. */
export function ago(iso?: string | null) {
  if (!iso) return "Never";
  const m = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  return m < 1 ? "just now" : m < 60 ? `${m} min ago` : m < 1440 ? `${Math.round(m / 60)} h ago` : m < 10080 ? `${Math.round(m / 1440)} d ago` : fmtDate(iso);
}
/** "1 file", "3 files". */
export const plural = (n: number, one: string, many = one + "s") => `${n} ${n === 1 ? one : many}`;
export const daysLeft = (iso?: string | null) => iso ? Math.ceil((new Date(iso).getTime() - Date.now()) / 864e5) : 0;
export const size = (b: number) => b < 1e6 ? `${Math.max(1, Math.round(b / 1e3))} KB` : `${(b / 1e6).toFixed(1)} MB`;
export const dur = (s: number) => s < 60 ? `${s} s` : s < 3600 ? `${Math.floor(s / 60)} min` : `${(s / 3600).toFixed(1)} h`;
/** Two letters for a person, firm or room. */
export const initials = (name: string) => (name || "?").replace(/[()]/g, "").split(/\s+/).filter(Boolean).map(w => w[0]).slice(0, 2).join("").toUpperCase();
/** One of eight colours, always the same for the same name, so a firm or room is recognised at a glance. */
export const tone = (key: string) => { let h = 0; for (const ch of key || "") h = (h * 31 + ch.charCodeAt(0)) >>> 0; return h % 8; };
/** Every person has their own colour, the same wherever they appear (13 Nov, Ram). Firms keep theirs on firm tiles. */
export const Avatar = ({ name, org, sm, i }: { name: string; org?: string; sm?: boolean; i?: number }) =>
  <span className={`av ${sm ? "sm" : ""} t${i !== undefined && i >= 0 ? i % 8 : tone(name)}`} data-org={org}>{initials(name)}</span>;
/** A list that shows its first few rows; the next one peeks through a soft blur with a frosted
 *  "Show N more" button over it, and the rest opens in place (220 ms), as current products do (13 Nov, Ram). */
export function Clamp({ children, n = 3 }: { children: ReactNode; n?: number }) {
  const all = React.Children.toArray(children);
  const [open, setOpen] = useState(false), [settled, setSettled] = useState(false), [h, setH] = useState(0);
  const rest = useRef<HTMLDivElement>(null);
  useEffect(() => { if (rest.current) (rest.current as any).inert = !open; }, [open, all.length]);
  if (all.length <= n + 1) return <>{all}</>;      // one hidden row costs as much room as the button: show it
  const toggle = () => { setH(rest.current?.scrollHeight || 0); setSettled(false); requestAnimationFrame(() => setOpen(o => !o)); };
  return <>
    {all.slice(0, n)}
    <div ref={rest} className={"clr" + (open ? " open" : "")} aria-hidden={!open}
      style={{ maxHeight: open ? (settled ? "none" : h) : 56 }} onTransitionEnd={e => { if (e.target === rest.current && open) setSettled(true); }}>{all.slice(n)}</div>
    <div className={"clb" + (open ? " open" : "")}><button className="clbtn" onClick={toggle} aria-expanded={open}>
      {open ? "Show less" : `Show ${all.length - n} more`}<I n="down" s /></button></div>
  </>;
}
/** A file name cut in the middle when it does not fit, keeping its end and type: "Quality of earn…summary.pdf"
 *  (as Finder and Drive do). The full name is the tooltip. */
export function MidName({ name, className, tail = 8 }: { name: string; className?: string; tail?: number }) {
  const i = name.lastIndexOf("."), ext = i > 0 && name.length - i <= 10 ? name.slice(i) : "", base = ext ? name.slice(0, i) : name;
  const cut = base.length > tail + 6;
  return <span className={"mid " + (className || "")} title={name}><span className="mh">{cut ? base.slice(0, -tail) : base}</span><span className="mt">{cut ? base.slice(-tail) : ""}{ext}</span></span>;
}
/** A firm: its own website's icon when the server has one (GET /api/orgs/{id}/icon, fetched by the worker
 *  from the firm's domain and re-encoded in the sandbox), otherwise a solid tile in the firm's colour.
 *  The tile shows until the icon has loaded, so nothing jumps. One rule everywhere a firm appears (13 Nov, Ram). */
// Icon versions: asked for in one batch per page (GET /api/orgs/icons?ids=), kept in this browser so icons
// paint at once on the next visit, and checked again once per session. The image URL carries the version,
// so the browser keeps the image for a year and a new icon is a new URL. Firms without one keep the letter tile.
const ICON_KEY = "vdr.firmicons";
const iconV = new Map<string, string | null>(), fresh = new Set<string>(), wanted = new Set<string>(), iconSubs = new Set<() => void>();
try { for (const [k, v] of Object.entries(JSON.parse(localStorage.getItem(ICON_KEY) || "{}"))) iconV.set(k, v as string | null); } catch { /* storage off */ }
let iconTimer = 0;
async function flushIcons() {
  const ids = [...wanted]; wanted.clear(); iconTimer = 0;
  for (let i = 0; i < ids.length; i += 100) {
    const part = ids.slice(i, i + 100);
    try { const r = await api.get(`/orgs/icons?ids=${part.join(",")}`); for (const id of part) { iconV.set(id, r?.[id] ?? null); fresh.add(id); } }
    catch { for (const id of part) { if (!iconV.has(id)) iconV.set(id, null); fresh.add(id); } }
  }
  try { localStorage.setItem(ICON_KEY, JSON.stringify(Object.fromEntries(iconV))); } catch { /* storage off */ }
  iconSubs.forEach(f => f());
}
function useIconVersion(id?: string | null) {
  const [, bump] = useState(0);
  useEffect(() => {
    if (!id) return;
    const f = () => bump(x => x + 1); iconSubs.add(f);
    if (!fresh.has(id)) { wanted.add(id); if (!iconTimer) iconTimer = window.setTimeout(flushIcons, 0); }
    return () => { iconSubs.delete(f); };
  }, [id]);
  return id ? iconV.get(id) || null : null;
}
const badIcon = new Set<string>();
export function FirmIcon({ id, name, sm }: { id?: string | null; name: string; sm?: boolean }) {
  const v = useIconVersion(id);
  const [ok, setOk] = useState(false), [, bump] = useState(0);
  const src = id && v && !badIcon.has(id + v) ? `/api/orgs/${id}/icon?v=${encodeURIComponent(v)}` : null;
  return <span className={`av fav ${sm ? "sm" : ""} t${tone(name)}${ok && src ? " img" : ""}`} title={name}>
    {!(ok && src) && initials(name)}
    {src && <img key={src} src={src} alt="" draggable={false} decoding="async" onLoad={() => setOk(true)} onError={() => { badIcon.add(id + v); setOk(false); bump(x => x + 1); }} />}
  </span>;
}
/** Whether the signed-in person's role allows something: pass room.can or me.account.perms
 *  (db/migrations/011_roles.sql). Only decides what is shown; the server and database check again. */
export const may = (perms: string[] | null | undefined, p: string) => !!perms?.includes(p);
/** "Edit" in a level menu. Giving Edit is a role permission (share.edit, set by an admin); without it
 *  the choice is shown greyed with one line saying why. Choosing what is already set stays possible. */
export const NO_EDIT = "Your role cannot give Edit";
export const editChoice = (giveEdit: boolean, check: boolean, fn: () => void) =>
  ({ label: "Edit", check, off: !giveEdit && !check, sub: !giveEdit && !check ? NO_EDIT : undefined, fn });
/** The line under each reach of a folder grant in the menus (029), the same wherever a folder is shared. */
export const REACH_ALL = "Folders inside it and anything added later", REACH_FILES = "Not the folders inside it";
export const LEVELS: Record<string, string> = { none: "No access", view: "View only", edit: "Edit", download_marked: "Download, marked copy", download_original: "Download original", upload: "Upload only" };
/** Room kinds, as people read them. */
export const KINDS: Record<string, string> = { deal: "Deal room", investor: "Investor room", portfolio: "Portfolio company" };

// ---------------------------------------------------------------- toasts
type Toast = { id: number; msg: string; bad?: boolean; spin?: boolean; action?: { label: string; fn: () => void } };
type ToastOpt = { bad?: boolean; spin?: boolean; action?: Toast["action"] };
const ToastCtx = createContext<(msg: string, opt?: ToastOpt) => void>(() => {});
export const useToast = () => useContext(ToastCtx);
export function ToastProvider({ children }: { children: ReactNode }) {
  const [list, setList] = useState<Toast[]>([]);
  const phone = usePhone();
  const drop = useCallback((id: number) => setList(l => l.filter(t => t.id !== id)), []);
  const push = useCallback((msg: string, opt?: ToastOpt) => {
    const id = Date.now() + Math.random();
    setList(l => [...l, { id, msg, ...opt }]);
    setTimeout(() => setList(l => l.filter(t => t.id !== id)), opt?.action ? 8000 : 4200);
  }, []);
  return <ToastCtx.Provider value={push}>{children}
    <div id="toasts">{list.map(t => <div key={t.id} className="toast" role="status" {...(phone ? swipeAway(() => drop(t.id)) : {})}>
      {t.bad && <I n="alert" />}{t.spin && <span className="spin" />}<span>{t.msg}</span>
      {t.action && <button onClick={() => { t.action!.fn(); setList(l => l.filter(x => x.id !== t.id)); }}>{t.action.label}</button>}
    </div>)}</div>
    <AlertHost />
  </ToastCtx.Provider>;
}
/** Phone: a toast follows the finger sideways or down and goes when let go far enough or fast. */
const swipeAway = (gone: () => void) => {
  let x0 = 0, y0 = 0, t0 = 0, on = false;
  const el = (e: React.PointerEvent) => e.currentTarget as HTMLElement;
  return {
    onPointerDown: (e: React.PointerEvent) => { if (e.pointerType === "mouse") return; on = true; x0 = e.clientX; y0 = e.clientY; t0 = e.timeStamp; el(e).style.transition = "none"; },
    onPointerMove: (e: React.PointerEvent) => { if (!on) return; const dx = e.clientX - x0, dy = Math.max(0, e.clientY - y0);
      el(e).style.transform = Math.abs(dx) > dy ? `translateX(${dx}px)` : `translateY(${dy}px)`; el(e).style.opacity = String(1 - Math.min(.6, Math.max(Math.abs(dx), dy) / 300)); },
    onPointerUp: (e: React.PointerEvent) => { if (!on) return; on = false; const dx = e.clientX - x0, dy = e.clientY - y0, v = Math.max(Math.abs(dx), dy) / Math.max(1, e.timeStamp - t0);
      const s = el(e).style; s.transition = "transform .22s ease-out, opacity .22s";
      if (Math.abs(dx) > 80 || dy > 40 || v > .6) { s.transform = Math.abs(dx) > dy ? `translateX(${dx > 0 ? 120 : -120}%)` : "translateY(140%)"; s.opacity = "0"; setTimeout(gone, 200); }
      else { s.transform = ""; s.opacity = ""; } },
    onPointerCancel: (e: React.PointerEvent) => { on = false; el(e).style.transform = ""; el(e).style.opacity = ""; },
  };
};
/** Download a file: staff get the original; outside people a PDF of their own marked copy, made on demand. */
export function useDownload() {
  const toast = useToast();
  const run = useCallback(async (fileId: string, staff: boolean, session?: string): Promise<boolean> => {
    try { await downloadFile(fileId, session, () => toast(staff ? "Preparing the download" : "Preparing your PDF", { spin: true })); return true; }
    catch (e) {
      if (e instanceof ApiError && e.status === 401) return false;
      if (e instanceof ApiError && (e.status === 409 || e.status === 404)) toast(e.message, { bad: true });
      else toast(staff ? "The download did not start." : "The PDF could not be made.", { bad: true, action: { label: "Try again", fn: () => { run(fileId, staff, session); } } });
      return false;
    }
  }, [toast]);
  return run;
}
/** Run something that talks to the server; show the server's own message if it refuses. */
export function useAct() {
  const toast = useToast();
  return useCallback(async (fn: () => Promise<any>, ok?: string) => {
    try { const r = await fn(); if (ok) toast(ok); return r ?? true; }
    catch (e) { if (!(e instanceof ApiError && e.status === 401)) toast(e instanceof Error ? e.message : "Something went wrong", { bad: true }); return null; }
  }, [toast]);
}

// ---------------------------------------------------------------- data loading
/** Answers already fetched this session, by URL. A page that has been seen opens at once with what it
 *  showed last time and refreshes behind it (stale while revalidate), so moving between tabs never waits.
 *  Kept in memory only: nothing is written to the browser's storage, and signing out reloads the page. */
const cache = new Map<string, unknown>();
export const forget = (prefix = "") => { for (const k of [...cache.keys()]) if (k.startsWith(prefix)) cache.delete(k); };

export function useLoad<T = any>(fn: () => Promise<T>, deps: any[], key?: string | null) {
  const [data, setData] = useState<T | null>(() => (key && cache.has(key) ? cache.get(key) as T : null));
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const run = useRef(0);
  const reload = useCallback(() => {
    const mine = ++run.current;
    setBusy(true);
    return fn().then(d => { if (mine === run.current) { setData(d); setError(null); if (key) cache.set(key, d); } })
      .catch(e => { if (mine === run.current) setError(e instanceof ApiError && e.status === 404 ? "This is not available to you, or no longer exists." : e.message); })
      .finally(() => { if (mine === run.current) setBusy(false); });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  useEffect(() => { reload(); }, [reload]);
  // Coming back to the tab refreshes what is on screen (at most every 30 s), so nobody needs a Refresh button.
  useEffect(() => {
    let last = Date.now();
    const back = () => { if (document.visibilityState === "visible" && Date.now() - last > 30000) { last = Date.now(); reload(); } };
    document.addEventListener("visibilitychange", back);
    return () => document.removeEventListener("visibilitychange", back);
  }, [reload]);
  return { data, error, reload, busy };
}

/** A grey outline of what is loading, in the shape it will take. It only appears if loading takes longer
 *  than a blink (150 ms), so fast answers never flash a placeholder. */
const W = [68, 52, 74, 46, 60, 38];
export function Skel({ kind = "row", n = 4 }: { kind?: "row" | "line" | "tile" | "thread" | "card"; n?: number }) {
  return <div className={"skel " + kind} aria-busy="true" aria-label="Loading">
    {Array.from({ length: n }, (_, k) => <div key={k} className="sk">
      {kind !== "line" && kind !== "tile" && <i />}
      <span><b style={{ width: `${W[k % W.length]}%` }} />{kind !== "line" && <b style={{ width: `${W[(k + 3) % W.length] - 14}%` }} />}</span>
    </div>)}
  </div>;
}

// ---------------------------------------------------------------- modal and menu
export type ModalProps = { title: string; sub?: ReactNode; wide?: boolean; className?: string; onClose: () => void; children: ReactNode; footer?: ReactNode;
  /** Phone: a confirmation drawn as a centred alert. By default every dialog whose title is a question ("Delete X?") is one. */
  alert?: boolean };
/** A dialog. On a desktop a centred card; on a phone a large Sheet, or a centred alert for a confirmation (see PhoneDialog). */
export function Modal(props: ModalProps) {
  return usePhone() ? <PhoneDialog {...props} /> : <DesktopModal {...props} />;
}
function DesktopModal({ title, sub, wide, className, onClose, children, footer }: ModalProps) {
  useEffect(() => {
    const k = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose]);
  return <div id="layer"><div className="scrim" onMouseDown={e => { if (e.target === e.currentTarget) onClose(); }}>
    <div className={"modal" + (wide ? " w" : "") + (className ? " " + className : "")} role="dialog" aria-modal="true" aria-label={title}>
      <header>{sub ? <span className="mht"><h2>{title}</h2><small>{sub}</small></span> : <h2>{title}</h2>}<span className="grow" /><button className="btn sm ic ghost" onClick={onClose} aria-label="Close"><I n="x" /></button></header>
      <div className="mb">{children}</div>
      {footer && <footer>{footer}</footer>}
    </div></div></div>;
}
/** A menu row. `check` makes it a choice: a check mark on the current one (shown 600), an empty slot on the rest. */
export type MenuItem = { label: string; icon?: string; danger?: boolean; hint?: string; sub?: string; off?: boolean; check?: boolean; fn: () => void;
  /** Called when the pointer reaches the item, to prepare what choosing it will need (links.warmEdit). */ warm?: () => void } | { head: string } | { note: string } | "-" | null | false;
const MenuItems = ({ items, close }: { items: MenuItem[]; close: () => void }) => <>{items.filter(Boolean).map((it: any, k) => it === "-" ? <hr key={k} /> :
  "head" in it ? <div key={k} className="mh">{it.head}</div> : "note" in it ? <div key={k} className="mnote">{it.note}</div> :
  <button key={k} role={it.check === undefined ? "menuitem" : "menuitemradio"} aria-checked={it.check} disabled={it.off}
    className={[it.danger && !it.off ? "d" : "", it.check ? "cur" : "", it.sub ? "two" : ""].join(" ").trim()} onPointerEnter={it.warm} onFocus={it.warm} onClick={e => { e.stopPropagation(); close(); it.fn(); }}>
    {it.check !== undefined ? <span className="mck">{it.check && <I n="check" />}</span> : it.icon && <I n={it.icon} />}
    {it.sub ? <span className="mt"><span>{it.label}</span><small>{it.sub}</small></span> : <span>{it.label}</span>}{it.hint && <small>{it.hint}</small>}
  </button>)}</>;
/** A right-click menu, drawn at the pointer. Same items and look as a MenuButton's menu. */
export function ContextMenu(props: { x: number; y: number; items: MenuItem[]; onClose: () => void; title?: ReactNode }) {
  return usePhone() ? <ActionSheet items={props.items} title={props.title} onClose={props.onClose} /> : <DesktopContextMenu {...props} />;
}
function DesktopContextMenu({ x, y, items, onClose }: { x: number; y: number; items: MenuItem[]; onClose: () => void }) {
  const menu = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<CSSProperties>({ left: x, top: y, visibility: "hidden" });
  useEffect(() => {
    const r = menu.current!.getBoundingClientRect();
    setPos({ left: Math.max(8, Math.min(x, innerWidth - r.width - 8)), top: Math.max(8, Math.min(y, innerHeight - r.height - 8)), transformOrigin: `${x > innerWidth - r.width - 8 ? "right" : "left"} ${y > innerHeight - r.height - 8 ? "bottom" : "top"}` });
    const close = (e: Event) => { if (!menu.current?.contains(e.target as Node)) onClose(); };
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    document.addEventListener("mousedown", close); window.addEventListener("keydown", key); window.addEventListener("resize", onClose); window.addEventListener("scroll", onClose, true);
    return () => { document.removeEventListener("mousedown", close); window.removeEventListener("keydown", key); window.removeEventListener("resize", onClose); window.removeEventListener("scroll", onClose, true); };
  }, [x, y, onClose]);
  return createPortal(<div ref={menu} className="menu" role="menu" style={{ position: "fixed", zIndex: 80, ...pos }} onContextMenu={e => { e.preventDefault(); onClose(); }}>
    <MenuItems items={items} close={onClose} /></div>, document.body);
}
/** A checkbox that can also show "some" (the select-all box when only some rows are ticked). */
export function Check({ on, some, label, onChange, className }: { on: boolean; some?: boolean; label: string; onChange: (on: boolean, e: React.MouseEvent) => void; className?: string }) {
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => { if (ref.current) ref.current.indeterminate = !!some && !on; }, [some, on]);
  return <input ref={ref} type="checkbox" className={"ck " + (className || "")} aria-label={label} checked={on} onChange={() => {}}
    onClick={e => { e.stopPropagation(); onChange(!on, e); }} />;
}
/** A button that opens a menu. On a phone the menu is an action sheet (ActionSheet) with the same items. */
export function MenuButton({ items, children, className, label, up, menuClass, title, disabled, sheetTitle }: { items: MenuItem[]; children: ReactNode; className?: string; label?: string; up?: boolean; menuClass?: string; title?: string; disabled?: boolean;
  /** Phone: a short line over the action sheet's rows, such as the file's name. */ sheetTitle?: ReactNode }) {
  const [pos, setPos] = useState<CSSProperties | null>(null);
  const phone = usePhone(), [sheet, setSheet] = useState(false);
  const ref = useRef<HTMLSpanElement>(null), menu = useRef<HTMLDivElement>(null);
  const open = !!pos;
  useEffect(() => {
    if (!open) return;
    const close = (e: Event) => { if (!ref.current?.contains(e.target as Node) && !menu.current?.contains(e.target as Node)) setPos(null); };
    const gone = () => setPos(null);
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") { e.stopPropagation(); setPos(null); } };     // Esc closes the menu only, not the dialog under it
    document.addEventListener("mousedown", close);
    window.addEventListener("resize", gone); window.addEventListener("scroll", gone, true); window.addEventListener("keydown", key, true);
    return () => { document.removeEventListener("mousedown", close); window.removeEventListener("resize", gone); window.removeEventListener("scroll", gone, true); window.removeEventListener("keydown", key, true); };
  }, [open]);
  /** The menu is drawn in the top layer at the button, so no panel edge can cut it off. It opens
   *  downwards unless there is no room, and to the left of the button unless that would leave the window. */
  const toggle = () => {
    if (phone) { setSheet(true); return; }
    if (open) { setPos(null); return; }
    const r = ref.current!.getBoundingClientRect(), vw = window.innerWidth, vh = window.innerHeight;
    const below = vh - r.bottom, goUp = up || (below < 240 && r.top > below);
    setPos({ position: "fixed", zIndex: 80, ...(goUp ? { bottom: vh - r.top + 4 } : { top: r.bottom + 4 }),
             ...(r.right < 220 || (r.left + r.width / 2 < vw / 2 && r.left + 320 < vw) ? { left: Math.max(8, r.left) } : { right: Math.max(8, vw - r.right) }), maxHeight: (goUp ? r.top : below) - 12, overflow: "auto" });
  };
  return <span ref={ref} style={{ display: "inline-flex" }}>
    <button className={(className || "") + (open || sheet ? " open" : "")} aria-label={label} title={phone ? undefined : title} disabled={disabled} aria-expanded={open || sheet} aria-haspopup="menu" onClick={e => { e.stopPropagation(); toggle(); }}>{children}</button>
    {sheet && <ActionSheet items={items} title={sheetTitle} onClose={() => setSheet(false)} />}
    {pos && createPortal(<div ref={menu} className={"menu " + (menuClass || "")} role="menu" style={{ ...pos, transformOrigin: `${pos.left !== undefined ? "left" : "right"} ${pos.bottom !== undefined ? "bottom" : "top"}` }}>
      <MenuItems items={items} close={() => setPos(null)} />
    </div>, document.body)}
  </span>;
}
export const Pill = ({ tone, children }: { tone?: "g" | "a" | "r" | "b"; children: ReactNode }) => <span className={"pill " + (tone || "")}>{children}</span>;
export const Empty = ({ title, children }: { title: string; children?: ReactNode }) => <div className="empty"><b>{title}</b>{children}</div>;

// ================================================================ phone
// Everything below is the shared phone layer (docs/PHONE.md, "Components and hooks"). The phone
// layout lives behind one breakpoint: usePhone() here and `@media (max-width: 760px)` in styles.css.
// At 761 px and up nothing here is drawn and the desktop stays exactly as it was.
export const PHONE_QUERY = "(max-width: 760px)";
const phoneMq = typeof window !== "undefined" && window.matchMedia ? window.matchMedia(PHONE_QUERY) : null;
/** Whether the phone layout is on right now (outside React). */
export const isPhone = () => !!phoneMq?.matches;
const onPhoneChange = (cb: () => void) => { phoneMq?.addEventListener?.("change", cb); return () => phoneMq?.removeEventListener?.("change", cb); };
/** True at 760 px wide and narrower: the same query as the CSS, so both always agree. */
export const usePhone = () => useSyncExternalStore(onPhoneChange, isPhone, () => false);
const reducedMotion = () => !!window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
/** Opened as an app from the Home Screen: iOS then gives no swipe-back of its own, so pages add one. */
export const standalone = () => !!window.matchMedia?.("(display-mode: standalone)").matches || (navigator as any).standalone === true;

// ---------------------------------------------------------------- back is the browser history
// Every pushed page and every sheet is a history entry, so iOS swipe-back, Android back and the back
// button close the top sheet first, then pop the page. Route pages are hash entries (#/room/...);
// sheets and pushed pages that are not routes are entries of the same URL marked { vl: depth }.
// Entries get { vi: index } so the back chevron knows whether there is an in-app page below.
type HistState = { vi?: number; vl?: number };
const hst = (): HistState => (history.state && typeof history.state === "object" ? history.state : {});
type Layer = { close: () => boolean | void };
const layers: Layer[] = [];
let wantBack = 0, inFlight = false, settleTimer = 0, virtVl = 0, navIdx = 0, navAt = 0, replacing = false;
let navDir: "push" | "pop" | "none" = "none";
const settleQ: (() => void)[] = [];
const navTitles: string[] = [];
const busyBack = () => inFlight || wantBack > 0;
function flushSettled() { const q = settleQ.splice(0); q.forEach(f => f()); }
/** Run fn now, or as soon as a back step the app started has landed (so a push never races a pop). */
export function whenSettled(fn: () => void) { if (busyBack()) settleQ.push(fn); else fn(); }
function kick() {
  if (inFlight || wantBack <= 0) return;
  inFlight = true; wantBack--;
  clearTimeout(settleTimer);
  settleTimer = window.setTimeout(() => { inFlight = false; wantBack = 0; flushSettled(); }, 700);    // a back that never lands
  history.back();
}
function stepBack() { wantBack++; virtVl = Math.max(0, virtVl - 1); kick(); }
function setDir(d: typeof navDir) { navDir = d; navAt = Date.now(); }
/** Close every layer above the entry we are on; step over a layer entry that a navigation left behind. */
function reconcile() {
  const depth = hst().vl || 0;
  virtVl = depth;
  while (layers.length > depth) {
    const l = layers[layers.length - 1];
    if (l.close() === false) { history.pushState({ ...hst(), vl: layers.length }, ""); virtVl = layers.length; return; }   // kept: unsaved input
    if (layers[layers.length - 1] === l) layers.pop();
  }
  if (depth > layers.length && isPhone()) stepBack();
}
if (typeof window !== "undefined") {
  window.addEventListener("popstate", () => {
    const s = hst();
    if (s.vi !== undefined) { if (s.vi < navIdx) setDir("pop"); navIdx = s.vi; }
    if (inFlight) { inFlight = false; clearTimeout(settleTimer); }
    if (wantBack > 0) { kick(); return; }          // more steps of ours to go: decide when the last one lands
    reconcile();
    if (!busyBack()) flushSettled();
  });
  window.addEventListener("hashchange", () => {
    if (!isPhone()) return;
    if (hst().vi === undefined) {                   // a new entry made by navigating (or a replace)
      if (replacing) { replacing = false; setDir("none"); } else { navIdx++; setDir("push"); }
      history.replaceState({ vi: navIdx }, "");
      virtVl = 0;
    }
  });
}
/** Phone, once before the app draws: a link straight into a room gets the pages above it in history,
 *  so the first back goes to the room's list or Rooms, never out of the app. */
export function seedHistory() {
  if (!isPhone() || hst().vi !== undefined) return;
  const h = location.hash || "#/", parts = h.slice(2).split("/").filter(Boolean);
  const chain: string[] = [];
  if (parts.length && parts[0] !== "l") {
    chain.push("#/");
    if (parts[0] === "room" && parts.length > 3) chain.push(`#/room/${parts[1]}/${parts[2]}`);
    if (parts[0] === "settings" && parts.length > 1) chain.push("#/settings");
  }
  chain.forEach((u, k) => k ? history.pushState({ vi: k }, "", u) : history.replaceState({ vi: 0 }, "", u));
  if (chain.length) history.pushState({ vi: chain.length }, "", h); else history.replaceState({ vi: 0 }, "");
  navIdx = chain.length;
}
/** Go to a route without adding a history entry (tab switches). */
export function replaceRoute(path: string) {
  whenSettled(() => { if (location.hash === "#/" + path || (location.hash || "#/") === "#/" + path) return; replacing = isPhone(); location.replace("#/" + path); });
}
/** The back chevron: the page below in history if there is one in the app, else the parent route. */
export function goBack(fallback = "") { if (navIdx > 0) whenSettled(() => history.back()); else replaceRoute(fallback); }
/** The name the back chevron shows: the title of the page below in history, else the parent's name. */
export const backLabel = (fallback: string) => (navIdx > 0 && navTitles[navIdx - 1]) || fallback;
const setNavTitle = (t: string) => { navTitles[navIdx] = t; };
/** Whether this screen arrived by a push just now (it slides in from the right). */
const pushedNow = () => navDir === "push" && Date.now() - navAt < 400;

/** A history entry for something open on a phone: a sheet, a pushed page, an alert. While `open`, back
 *  (gesture, button, key) calls `close` instead of leaving the page. Return false from `close` to stay
 *  open (unsaved input), and the entry comes back. Closing it from the UI: call the returned `pop()`
 *  first, then your own close, so the entry goes too. Unmounting without pop() also removes it. Off on
 *  desktop unless `enabled` says otherwise. Also exported as useSheetHistory and usePushed. */
export function useBackLayer(open: boolean, close: () => boolean | void, enabled: boolean = isPhone()) {
  const cb = useRef(close); cb.current = close;
  const me = useRef<{ layer: Layer; popped: boolean } | null>(null);
  useEffect(() => {
    if (!open || !enabled) return;
    const m = { popped: false, layer: { close: () => { const r = cb.current(); if (r !== false) m.popped = true; return r; } } as Layer };
    me.current = m;
    layers.push(m.layer);
    whenSettled(() => { const i = layers.indexOf(m.layer); if (i >= 0 && !m.popped) { history.pushState({ ...hst(), vl: i + 1 }, ""); virtVl = i + 1; } });
    return () => { dropLayer(m); if (me.current === m) me.current = null; };
  }, [open, enabled]);
  return useCallback(() => { if (me.current) dropLayer(me.current); }, []);
}
function dropLayer(m: { layer: Layer; popped: boolean }) {
  const i = layers.indexOf(m.layer);
  if (i < 0 || m.popped) return;
  m.popped = true;
  const top = i === layers.length - 1;
  layers.splice(i, 1);
  if (top && virtVl === i + 1) stepBack();
}
export const useSheetHistory = useBackLayer;
export const usePushed = useBackLayer;
const isTopLayer = (open: boolean) => open;   // (kept simple: Escape goes to the newest sheet, see useTopEscape)
const escStack: (() => void)[] = [];
/** Escape closes only the newest sheet or alert. */
function useTopEscape(fn: () => void) {
  const f = useRef(fn); f.current = fn;
  useEffect(() => {
    const me = () => f.current();
    escStack.push(me);
    const k = (e: KeyboardEvent) => { if (e.key === "Escape" && escStack[escStack.length - 1] === me) { e.stopPropagation(); me(); } };
    window.addEventListener("keydown", k, true);
    return () => { window.removeEventListener("keydown", k, true); escStack.splice(escStack.indexOf(me), 1); };
  }, []);
}
void isTopLayer;

/** A copy of a closing sheet that slides away, so the owner can unmount it at once (the copy is inert). */
function ghost(layer: HTMLElement, closedY?: (panel: HTMLElement) => string) {
  if (reducedMotion() || !layer.isConnected && !layer.firstChild) return;
  const g = layer.cloneNode(true) as HTMLElement;
  const src = layer.querySelectorAll("input,textarea"), dst = g.querySelectorAll("input,textarea");
  src.forEach((e, k) => { (dst[k] as HTMLInputElement).value = (e as HTMLInputElement).value; });
  g.classList.add("vgh"); g.removeAttribute("id"); g.setAttribute("aria-hidden", "true");
  document.body.appendChild(g);
  const p = g.querySelector<HTMLElement>("[data-panel]");
  g.getBoundingClientRect();
  g.classList.remove("in");
  if (p && closedY) { p.classList.add("anim"); p.style.transform = closedY(p); }
  setTimeout(() => g.remove(), 380);
}

// ---------------------------------------------------------------- Sheet
type Detent = "medium" | "large";
const SheetCtx = createContext<{ dismiss: (then?: () => void) => void; tryClose: () => void }>({ dismiss: () => {}, tryClose: () => {} });
/** Inside a Sheet: dismiss() closes it (and its history entry), then runs `then`; tryClose() asks
 *  first when there is unsaved input, as a swipe down does. */
export const useSheet = () => useContext(SheetCtx);
/** A button for a Sheet's title row: runs onClick, then closes the sheet unless onClick returns false. */
export function SheetButton({ children, onClick, primary, danger, disabled }: { children: ReactNode; onClick?: () => any; primary?: boolean; danger?: boolean; disabled?: boolean }) {
  const { dismiss } = useSheet();
  return <button className={"shbtn" + (primary ? " pri" : "") + (danger ? " d" : "")} disabled={disabled}
    onClick={async () => { const r = await onClick?.(); if (r !== false) dismiss(); }}>{children}</button>;
}
export type SheetProps = {
  onClose: () => void; children?: ReactNode;
  /** The title in the middle of the title row, and the dialog's accessible name (or `label`). */
  title?: ReactNode; label?: string;
  /** The left button: "Cancel" by default, false for none, or your own node in `left`. */
  cancel?: string | false; left?: ReactNode;
  /** The right button: { label, onClick } (Done, Save, Share), or your own node in `right`. */
  primary?: { label: string; onClick: () => any; disabled?: boolean; danger?: boolean } | null; right?: ReactNode;
  /** Heights it can rest at; the first is where it opens unless `initial` says otherwise. */
  detents?: Detent[]; initial?: Detent;
  /** As tall as its content (capped at large): menus and short forms. */
  fit?: boolean;
  /** Unsaved input: a swipe down, a tap outside or back asks before closing. Left out, typing into it counts. */
  dirty?: boolean;
  /** Stays at the bottom, above the home indicator (buttons, a composer). */
  footer?: ReactNode;
  className?: string;
  /** false: no title row, only the grabber. */
  head?: boolean;
  /** @internal the action sheet look */
  variant?: "actions";
};
/** A bottom sheet (iOS): grabber, detents medium (about half) and large (top at the safe area + 12),
 *  drag to resize and swipe down to dismiss with velocity, backdrop at 40 percent, a history entry.
 *  On desktop it is drawn the same way; use Modal for dialogs that also run on desktop. */
export function Sheet(p: SheetProps) {
  const { detents = ["large"], fit, variant } = p;
  const lay = useRef<HTMLDivElement>(null), pan = useRef<HTMLDivElement>(null), body = useRef<HTMLDivElement>(null);
  const [det, setDet] = useState<Detent>(p.initial || detents[0]);
  const curDet = useRef(det); curDet.current = det;
  const [ask, setAsk] = useState(false);
  const typed = useRef(false), y = useRef(0), mounted = useRef(false);
  const closeCb = useRef(p.onClose); closeCb.current = p.onClose;
  const dirtyRef = useRef(p.dirty); dirtyRef.current = p.dirty;
  const isDirty = () => dirtyRef.current ?? typed.current;
  const H = () => pan.current?.offsetHeight || 0;
  const yOf = (d: Detent | "closed") => d === "closed" ? H() + 24 : fit || d === "large" ? 0 : Math.max(0, H() - Math.round((lay.current?.clientHeight || innerHeight) * .52));
  const place = (to: number, anim: boolean) => {
    const el = pan.current; if (!el) return;
    y.current = to; el.classList.toggle("anim", anim && !reducedMotion()); el.style.transform = `translate3d(0,${to}px,0)`;
  };
  const stay = () => { setAsk(true); place(yOf(curDet.current), true); };
  const pop = useBackLayer(true, () => { if (isDirty()) { stay(); return false; } closeCb.current(); }, true);
  const tryClose = () => { if (isDirty()) { stay(); return; } pop(); closeCb.current(); };
  // `then` waits until the sheet's back step has landed, so a page it opens is not closed by that back
  const dismiss = (then?: () => void) => { pop(); closeCb.current(); if (then) whenSettled(then); };
  useTopEscape(tryClose);
  useLayoutEffect(() => {
    const el = lay.current!;
    place(yOf("closed"), false);
    el.getBoundingClientRect();
    const r = requestAnimationFrame(() => { el.classList.add("in"); place(yOf(curDet.current), true); mounted.current = true; });
    return () => { cancelAnimationFrame(r); ghost(el, panel => `translate3d(0,${panel.offsetHeight + 24}px,0)`); };
  }, []);   // eslint-disable-line
  useEffect(() => { if (mounted.current) place(yOf(det), true); }, [det]);   // eslint-disable-line
  // focus moves into the sheet (the panel itself, so screen readers start at its title and no button
  // lights up), unless something inside already took it (an autoFocus field)
  useEffect(() => { const el = pan.current; if (el && !el.contains(document.activeElement)) el.focus({ preventScroll: true }); }, []);
  // follow the visual viewport, so the sheet sits above the keyboard and its content scrolls
  useEffect(() => {
    const vv = window.visualViewport; if (!vv) return;
    const f = () => { const l = lay.current; if (!l) return; l.style.height = `${vv.height}px`; l.style.top = `${vv.offsetTop}px`; if (mounted.current) place(yOf(curDet.current), false); };
    f(); vv.addEventListener("resize", f); vv.addEventListener("scroll", f);
    return () => { vv.removeEventListener("resize", f); vv.removeEventListener("scroll", f); };
  }, []);   // eslint-disable-line
  // drag the sheet (anywhere on it; inside its content only from the top of the scroll, or upwards at medium)
  useEffect(() => {
    const el = pan.current!, b = body.current;
    let s: null | { x: number; y: number; base: number; drag: boolean; inBody: boolean; pts: [number, number][] } = null;
    const settle = (v: number) => {
      const stops: [Detent | "closed", number][] = [...(fit ? [["large", 0] as [Detent, number]] : detents.map(d => [d, yOf(d)] as [Detent, number])), ["closed", H()]];
      stops.sort((a, b) => a[1] - b[1]);
      const cur = y.current;
      const pick = v > .7 ? stops.find(x => x[1] > cur + 4) || stops[stops.length - 1]
        : v < -.7 ? [...stops].reverse().find(x => x[1] < cur - 4) || stops[0]
          : stops.reduce((a, x) => Math.abs(x[1] - (cur + v * 160)) < Math.abs(a[1] - (cur + v * 160)) ? x : a);
      if (pick[0] === "closed") tryClose();
      else if (pick[0] === curDet.current) place(pick[1], true);
      else setDet(pick[0]);
    };
    const start = (e: TouchEvent) => {
      if (e.touches.length !== 1) { s = null; return; }
      const t = e.touches[0], tg = e.target as HTMLElement;
      if (tg.closest("input,textarea,select,[contenteditable=true],[data-nodrag]")) { s = null; return; }
      s = { x: t.clientX, y: t.clientY, base: y.current, drag: false, inBody: !!b && b.contains(tg), pts: [[t.clientY, e.timeStamp]] };
    };
    const move = (e: TouchEvent) => {
      if (!s) return;
      const t = e.touches[0], dy = t.clientY - s.y, dx = t.clientX - s.x;
      if (!s.drag) {
        if (Math.abs(dy) < 6 && Math.abs(dx) < 6) return;
        if (Math.abs(dx) > Math.abs(dy)) { s = null; return; }
        const grow = !fit && detents.includes("large") && curDet.current === "medium";
        if (s.inBody && !(dy > 0 && (b?.scrollTop || 0) <= 0) && !(dy < 0 && grow)) { s = null; return; }
        s.drag = true; s.y = t.clientY; s.pts = [[t.clientY, e.timeStamp]];
      }
      e.preventDefault();
      let to = s.base + (t.clientY - s.y);
      if (to < 0) to = -Math.min(40, Math.sqrt(-to) * 3);       // a little give past the top
      place(to, false);
      s.pts.push([t.clientY, e.timeStamp]); if (s.pts.length > 6) s.pts.shift();
    };
    const end = () => {
      if (!s || !s.drag) { s = null; return; }
      const [y1, t1] = s.pts[0], [y2, t2] = s.pts[s.pts.length - 1]; s = null;
      settle(t2 - t1 > 0 ? (y2 - y1) / (t2 - t1) : 0);
    };
    el.addEventListener("touchstart", start, { passive: true });
    el.addEventListener("touchmove", move, { passive: false });
    el.addEventListener("touchend", end); el.addEventListener("touchcancel", end);
    return () => { el.removeEventListener("touchstart", start); el.removeEventListener("touchmove", move); el.removeEventListener("touchend", end); el.removeEventListener("touchcancel", end); };
  }, []);   // eslint-disable-line
  const grow = (e: React.FocusEvent) => {
    const t = e.target as HTMLElement;
    if (!t.matches("input:not([type=checkbox]):not([type=radio]):not([type=file]),textarea,select,[contenteditable=true]")) return;
    if (!fit && detents.includes("large") && curDet.current !== "large") setDet("large");
    setTimeout(() => { if (document.activeElement === t) t.scrollIntoView({ block: "nearest" }); }, 320);
  };
  const right = p.right !== undefined ? p.right : p.primary
    ? <button className={"shbtn pri" + (p.primary.danger ? " d" : "")} disabled={p.primary.disabled} onClick={async () => { if ((await p.primary!.onClick()) !== false) dismiss(); }}>{p.primary.label}</button> : null;
  const left = p.left !== undefined ? p.left : p.cancel !== false && <button className="shbtn" onClick={tryClose}>{p.cancel || "Cancel"}</button>;
  return createPortal(<SheetCtx.Provider value={{ dismiss, tryClose }}>
    <div ref={lay} className={"lay vsh" + (variant === "actions" ? " acts" : "")} role="dialog" aria-modal="true" aria-label={p.label || (typeof p.title === "string" ? p.title : undefined)}>
      <div className="lbd" onClick={tryClose} />
      <div ref={pan} data-panel="" tabIndex={-1} className={"shp" + (fit ? " fit" : "") + (det === "medium" && !fit && detents.includes("large") ? " med" : "") + (p.className ? " " + p.className : "")}
        onFocus={grow} onInput={() => { typed.current = true; }}>
        {variant !== "actions" && <div className="shg" aria-hidden="true"><i /></div>}
        {variant !== "actions" && p.head !== false && <div className="sh-h"><div className="sh-l">{left}</div><h2 className="sht ell">{p.title}</h2><div className="sh-r">{right}</div></div>}
        <div ref={body} className="shc">{p.children}</div>
        {p.footer && <div className="shf">{p.footer}</div>}
      </div>
    </div>
    {ask && <Alert title="Discard changes?" actions={[{ label: "Keep editing" }, { label: "Discard", danger: true, onClick: () => { typed.current = false; dirtyRef.current = false; dismiss(); } }]} onClose={() => setAsk(false)} />}
  </SheetCtx.Provider>, document.body);
}

/** A menu as an iOS action sheet: rows 52 px with icon and label, destructive rows red at the bottom,
 *  Cancel as its own block. MenuButton and ContextMenu turn into this on a phone by themselves. */
export function ActionSheet({ items, title, onClose }: { items: MenuItem[]; title?: ReactNode; onClose: () => void }) {
  const list = items.filter(Boolean) as Exclude<MenuItem, null | false>[];
  const groups: any[][] = [[]], bad: any[] = [];
  for (const it of list) {
    if (it === "-") { if (groups[groups.length - 1].length) groups.push([]); continue; }
    if (typeof it === "object" && "label" in it && it.danger && !it.off) bad.push(it); else groups[groups.length - 1].push(it);
  }
  if (bad.length) groups.push(bad);
  const shown = groups.filter(g => g.length);
  return <Sheet variant="actions" fit onClose={onClose} label={typeof title === "string" ? title : "Actions"}><ActionRows groups={shown} title={title} /></Sheet>;
}
function ActionRows({ groups, title }: { groups: any[][]; title?: ReactNode }) {
  const { dismiss } = useSheet();
  return <>
    {groups.map((g, gi) => <div key={gi} className="acg" role="menu">
      {gi === 0 && title && <div className="act">{title}</div>}
      {g.map((it: any, k: number) => "head" in it ? <div key={k} className="ach">{it.head}</div> : "note" in it ? <div key={k} className="acn">{it.note}</div> :
        <button key={k} role={it.check === undefined ? "menuitem" : "menuitemradio"} aria-checked={it.check} disabled={it.off}
          className={"acr" + (it.danger && !it.off ? " d" : "") + (it.check ? " cur" : "")} onClick={() => dismiss(it.fn)}>
          {it.check === undefined && it.icon && <I n={it.icon} />}
          <span className="acl"><span>{it.label}</span>{it.sub && <small>{it.sub}</small>}</span>
          {it.hint && <small className="ahint">{it.hint}</small>}
          {it.check !== undefined && <span className="ack">{it.check && <I n="check" />}</span>}
        </button>)}
    </div>)}
    <div className="acg"><button className="acr acc" onClick={() => dismiss()}>Cancel</button></div>
  </>;
}

// ---------------------------------------------------------------- Alert
export type AlertAction = { label: string; onClick?: () => void; danger?: boolean; bold?: boolean };
/** A centred alert for confirmations (delete, revoke, unpublish): title, an optional line, two buttons
 *  side by side (three or more stack), destructive one red. Back or Escape is Cancel. */
export function Alert({ title, message, actions, buttons, onClose }: { title: ReactNode; message?: ReactNode; actions?: AlertAction[]; buttons?: ReactNode[]; onClose: () => void }) {
  const lay = useRef<HTMLDivElement>(null);
  const closeCb = useRef(onClose); closeCb.current = onClose;
  const pop = useBackLayer(true, () => { closeCb.current(); }, isPhone());
  useTopEscape(() => { pop(); closeCb.current(); });
  useLayoutEffect(() => {
    const el = lay.current!;
    const r = requestAnimationFrame(() => el.classList.add("in"));
    return () => { cancelAnimationFrame(r); ghost(el); };
  }, []);
  const run = (a: AlertAction) => { pop(); a.onClick?.(); closeCb.current(); };
  const n = actions?.length ?? buttons?.length ?? 0;
  return createPortal(<div ref={lay} className="lay val" role="alertdialog" aria-modal="true" aria-label={typeof title === "string" ? title : "Confirm"}>
    <div className="lbd" />
    <div className="alr" data-panel="">
      <div className="alt"><h2>{title}</h2>{message && <div className="alm">{message}</div>}</div>
      <div className={"alb" + (n > 2 ? " col" : "")}>
        {actions ? actions.map((a, k) => <button key={k} className={(a.danger ? "d" : "") + (a.bold ? " b" : "")} onClick={() => run(a)}>{a.label}</button>) : buttons}
      </div>
    </div>
  </div>, document.body);
}
type Pending = { title: string; message?: ReactNode; ok: string; cancel: string; danger?: boolean; done: (ok: boolean) => void };
let alertSet: ((p: Pending | null) => void) | null = null;
/** Ask a yes or no question in an Alert: `if (await confirmBox({ title: "Delete X?", ok: "Delete", danger: true })) ...` */
export function confirmBox(o: { title: string; message?: ReactNode; ok?: string; cancel?: string; danger?: boolean }): Promise<boolean> {
  return new Promise(res => { if (!alertSet) { res(window.confirm(o.title)); return; } alertSet({ ...o, ok: o.ok || "OK", cancel: o.cancel || "Cancel", done: res }); });
}
function AlertHost() {
  const [p, setP] = useState<Pending | null>(null);
  useEffect(() => { alertSet = setP; return () => { alertSet = null; }; }, []);
  if (!p) return null;
  return <Alert title={p.title} message={p.message} onClose={() => { p.done(false); setP(null); }}
    actions={[{ label: p.cancel, onClick: () => p.done(false) }, { label: p.ok, danger: p.danger, bold: !p.danger, onClick: () => p.done(true) }]} />;
}

// ---------------------------------------------------------------- desktop dialogs on a phone
const flat = (n: ReactNode): ReactNode[] => React.Children.toArray(n).flatMap(c => React.isValidElement(c) && c.type === React.Fragment ? flat((c.props as any).children) : [c]);
const textOf = (n: ReactNode): string => typeof n === "string" || typeof n === "number" ? String(n)
  : Array.isArray(n) ? n.map(textOf).join("") : React.isValidElement(n) ? textOf((n.props as any).children) : "";
const isBtn = (n: ReactNode): n is ReactElement<any> => React.isValidElement(n) && n.type === "button";
const cls = (n: ReactElement<any>) => String(n.props.className || "");
/** A Modal on a phone. A question ("Delete X?") becomes a centred Alert with the footer's buttons side
 *  by side. Anything else becomes a large Sheet: Cancel on the left, the footer's main button (dark or
 *  danger, or Done) moved to the right of the title row, other footer content kept at the bottom. */
function PhoneDialog({ title, sub, wide, onClose, children, footer, alert, className }: ModalProps) {
  const parts = flat(footer);
  if (alert ?? (/\?$/.test(title.trim()) && !wide)) return <Alert title={title} onClose={onClose}
    message={<>{sub && <div className="faint">{sub}</div>}{children}</>} buttons={parts.filter(isBtn)} />;
  const primary = [...parts].reverse().find(n => isBtn(n) && /\b(dark|danger)\b/.test(cls(n))) || parts.find(n => isBtn(n) && textOf(n).trim() === "Done");
  const rest = parts.filter(n => n !== primary && !(isBtn(n) && /^(Cancel|Not now|Close)$/.test(textOf(n).trim()))
    && !(React.isValidElement(n) && n.type === "span" && /\bgrow\b/.test(cls(n as any))));
  // The main button sits at the right of the title row (Done, Save, Create room); a longer one would
  // crowd the title, so it stays at the bottom, full width.
  const short = isBtn(primary) && textOf(primary).trim().length <= 12;
  const right = short ? React.cloneElement(primary as ReactElement<any>, { className: "shbtn pri" + (/\bdanger\b/.test(cls(primary as ReactElement<any>)) ? " d" : ""), children: textOf(primary).trim(), autoFocus: false }) : null;
  const bottom = short || !primary ? rest : [...rest, React.cloneElement(primary as ReactElement<any>, { key: "main", className: cls(primary as ReactElement<any>) + " main" })];
  return <Sheet title={title} onClose={onClose} right={right} className={"dlg" + (className ? " " + className : "")} footer={bottom.length ? <div className="dlgf">{bottom}</div> : undefined}>
    {sub && <div className="shsub">{sub}</div>}{children}</Sheet>;
}
/** The frame of a dialog that draws its own header (Share): the desktop card, or a large Sheet on a phone. */
export function DialogFrame({ label, header, footer, children, onClose, className }: { label: string; header: ReactNode; footer?: ReactNode; children: ReactNode; onClose: () => void; className?: string }) {
  if (usePhone()) return <Sheet label={label} head={false} onClose={onClose} className={"dlg " + (className || "")} footer={footer ? <div className="dlgf">{footer}</div> : undefined}>
    <div className="dlgh">{header}</div>{children}</Sheet>;
  return <div id="layer"><div className="scrim" onMouseDown={e => { if (e.target === e.currentTarget) onClose(); }}>
    <div className={"modal " + (className || "")} role="dialog" aria-modal="true" aria-label={label}>
      <header>{header}</header>
      <div className="mb">{children}</div>
      {footer && <footer>{footer}</footer>}
    </div></div></div>;
}

// ---------------------------------------------------------------- lists, rows, disclosure, pickers
/** An inset group of rows (iOS Settings): an optional heading above and a short line below. */
export const ListGroup = ({ head, foot, children, className }: { head?: ReactNode; foot?: ReactNode; children: ReactNode; className?: string }) =>
  <section className={"lgp" + (className ? " " + className : "")}>{head && <h3 className="lgh">{head}</h3>}<div className="lgc">{children}</div>{foot && <p className="lgf">{foot}</p>}</section>;
/** One row: 52 px (60 with a second line). `lead` replaces the icon (an avatar, a file icon). `value`
 *  sits at the right in grey; `chevron` adds › (or the icon you name); `check` shows a choice. */
export function ListRow({ icon, lead, title, sub, value, chevron, check, badge, danger, disabled, onClick, className, children }: {
  icon?: string; lead?: ReactNode; title: ReactNode; sub?: ReactNode; value?: ReactNode; chevron?: boolean | string; check?: boolean; badge?: ReactNode;
  danger?: boolean; disabled?: boolean; onClick?: () => void; className?: string; children?: ReactNode }) {
  const inner = <>
    {lead ?? (icon && <span className="lric"><I n={icon} /></span>)}
    <span className="lrt"><span className="lrtt">{title}</span>{sub && <span className="lrs">{sub}</span>}</span>
    {badge !== undefined && badge !== null && badge !== false && badge !== 0 && <span className="lrb">{badge}</span>}
    {value !== undefined && <span className="lrv">{value}</span>}
    {children}
    {check !== undefined && <span className="lrck">{check && <I n="check" />}</span>}
    {chevron && <span className="lrch"><I n={chevron === true ? "chev" : chevron} /></span>}
  </>;
  const c = "lrow" + (sub ? " two" : "") + (lead || icon ? " hasic" : "") + (danger ? " d" : "") + (check ? " cur" : "") + (className ? " " + className : "");
  return onClick || disabled ? <button className={c} disabled={disabled} onClick={onClick}>{inner}</button> : <div className={c}>{inner}</div>;
}
/** A heading with a one-line summary and a chevron; the content opens under it (220 ms). Whether it is
 *  open is remembered per `id` in this browser, so give each screen's disclosures their own ids. */
export function Disclosure({ id, title, summary, children, defaultOpen = false, className }: { id: string; title: ReactNode; summary?: ReactNode; children: ReactNode; defaultOpen?: boolean; className?: string }) {
  const key = "vdr:disc:" + id;
  const [open, setOpen] = useState(() => { try { const v = localStorage.getItem(key); return v === null ? defaultOpen : v === "1"; } catch { return defaultOpen; } });
  const [seen, setSeen] = useState(open);
  const inner = useRef<HTMLDivElement>(null);
  useEffect(() => { if (inner.current) (inner.current as any).inert = !open; }, [open]);
  const flip = () => { setSeen(true); setOpen(o => { try { localStorage.setItem(key, o ? "0" : "1"); } catch { /* private window */ } return !o; }); };
  return <section className={"dsc" + (open ? " open" : "") + (className ? " " + className : "")}>
    <button className="dsc-h" aria-expanded={open} onClick={flip}><span className="dst"><span className="dsn">{title}</span>{summary && <span className="dss">{summary}</span>}</span><I n="chev" /></button>
    <div className="dsb"><div ref={inner} className="dsi">{(open || seen) && children}</div></div>
  </section>;
}
/** Phone: advanced fields of a settings page, under a closed "More options". Desktop: shown as they are. */
export function MoreOptions({ id, children, summary }: { id: string; children: ReactNode; summary?: ReactNode }) {
  return usePhone() ? <Disclosure id={"more:" + id} title="More options" summary={summary} className="moreopt">{children}</Disclosure> : <>{children}</>;
}
/** The one filter button of a list: "Filter", or "Filter · 2" with two filters on. */
export const FilterButton = ({ count = 0, onClick, label = "Filter" }: { count?: number; onClick: () => void; label?: string }) =>
  <button className={"fbtn" + (count ? " on" : "")} onClick={onClick} aria-label={count ? `${label}, ${count} on` : label}><I n="filter" /><span>{label}{count ? ` · ${count}` : ""}</span></button>;
export type FilterGroup = { key: string; label: string; options: [string, string][]; multi?: boolean; any?: string };
export type FilterValue = Record<string, string | string[] | undefined>;
/** How many filters are on, for FilterButton. */
export const filterCount = (v: FilterValue) => Object.values(v).filter(x => Array.isArray(x) ? x.length > 0 : !!x).length;
/** The filter sheet behind a FilterButton: one group of choices per filter, applied as they are tapped. */
export function FilterSheet({ groups, value, onChange, onClose, title = "Filter" }: { groups: FilterGroup[]; value: FilterValue; onChange: (v: FilterValue) => void; onClose: () => void; title?: string }) {
  const n = filterCount(value);
  const set = (g: FilterGroup, v: string) => {
    if (!g.multi) { onChange({ ...value, [g.key]: v || undefined }); return; }
    const cur = (value[g.key] as string[] | undefined) || [];
    onChange({ ...value, [g.key]: cur.includes(v) ? cur.filter(x => x !== v) : [...cur, v] });
  };
  return <Sheet title={n ? `${title} · ${n}` : title} onClose={onClose} detents={["medium", "large"]} dirty={false}
    left={n ? <button className="shbtn" onClick={() => onChange({})}>Reset</button> : false} right={<SheetButton primary>Done</SheetButton>}>
    {groups.map(g => <ListGroup key={g.key} head={g.label}>
      {!g.multi && <ListRow title={g.any || "Any"} check={!value[g.key]} onClick={() => set(g, "")} />}
      {g.options.map(([v, l]) => <ListRow key={v} title={l} check={g.multi ? ((value[g.key] as string[] | undefined) || []).includes(v) : value[g.key] === v} onClick={() => set(g, v)} />)}
    </ListGroup>)}
  </Sheet>;
}
export type PickOption = { value: string; label: string; sub?: string; off?: boolean };
/** A row showing the current value that opens an action sheet of the choices (more than three of them;
 *  two or three can be a Segmented). On desktop the choices open as a menu. */
export function PickerRow({ label, value, options, onPick, disabled, sheetTitle, icon, sub }: { label: ReactNode; value: string; options: (PickOption | [string, string])[]; onPick: (v: string) => void; disabled?: boolean; sheetTitle?: ReactNode; icon?: string; sub?: ReactNode }) {
  const [open, setOpen] = useState(false), phone = usePhone();
  const opts: PickOption[] = options.map(o => Array.isArray(o) ? { value: o[0], label: o[1] } : o);
  const items: MenuItem[] = opts.map(o => ({ label: o.label, sub: o.sub, off: o.off, check: o.value === value, fn: () => { if (o.value !== value) onPick(o.value); } }));
  const cur = opts.find(o => o.value === value)?.label ?? value;
  if (!phone) return <MenuButton className="lrow pick" items={items} disabled={disabled}>{icon && <span className="lric"><I n={icon} /></span>}
    <span className="lrt"><span className="lrtt">{label}</span>{sub && <span className="lrs">{sub}</span>}</span><span className="lrv">{cur}</span><span className="lrch"><I n="updown" /></span></MenuButton>;
  return <>
    <ListRow icon={icon} title={label} sub={sub} value={cur} chevron="updown" disabled={disabled} onClick={() => setOpen(true)} className="pick" />
    {open && <ActionSheet title={sheetTitle ?? label} items={items} onClose={() => setOpen(false)} />}
  </>;
}
/** Two to five choices in one control (iOS segmented). `scroll` lets a longer row scroll sideways. */
export function Segmented<T extends string | number | boolean>({ value, options, onPick, label, scroll, className }: { value: T; options: [T, ReactNode, number?][]; onPick: (v: T) => void; label: string; scroll?: boolean; className?: string }) {
  const box = useRef<HTMLDivElement>(null), thumb = useRef<HTMLSpanElement>(null), first = useRef(true);
  useLayoutEffect(() => {
    const b = box.current, t = thumb.current; if (!b || !t) return;
    const on = b.querySelector<HTMLElement>("button.on");
    if (!on) { t.style.opacity = "0"; return; }
    t.style.transition = first.current || reducedMotion() ? "none" : "";
    t.style.opacity = "1"; t.style.width = `${on.offsetWidth}px`; t.style.transform = `translateX(${on.offsetLeft}px)`;
    if (scroll) on.scrollIntoView({ block: "nearest", inline: "nearest", behavior: first.current ? "auto" : "smooth" });
    first.current = false;
  });
  return <div ref={box} className={"sgm" + (scroll ? " scroll" : "") + (className ? " " + className : "")} role="radiogroup" aria-label={label}>
    <span ref={thumb} className="sgt" aria-hidden="true" />
    {options.map(([v, l, n]) => <button key={String(v)} role="radio" aria-checked={value === v} className={value === v ? "on" : ""} onClick={() => { if (value !== v) onPick(v); }}>
      {l}{n ? <span className="n">{n}</span> : null}</button>)}
  </div>;
}

// ---------------------------------------------------------------- nav bar, large title, screens, pushed pages, tab bar
export type Back = { label: string; to?: string; onBack?: () => void; exact?: boolean };
/** ‹ and the name of the page below (from history), never the word "Back". `exact`: always `label`. */
export function BackButton({ label, to = "", onBack, exact }: Back) {
  const text = onBack || exact ? label : backLabel(label);
  return <button className="nvback" onClick={() => onBack ? onBack() : goBack(to)} aria-label={`Back to ${text}`}><I n="chevl" /><span className="ell">{text}</span></button>;
}
/** An icon (or a short word: Select, Save) for the right of the nav bar, 44 x 44. */
export const NavButton = ({ icon, label, onClick, text, disabled }: { icon?: string; label: string; onClick: () => void; text?: string; disabled?: boolean }) =>
  <button className={"nb" + (text ? " tx" : "")} aria-label={label} onClick={onClick} disabled={disabled}>{text || <I n={icon || "more"} />}</button>;
/** The bar at the top: back on the left, the title in the middle, up to two actions on the right.
 *  Translucent with a hairline once content scrolls under it. */
export function NavBar({ title, back, actions, scrolled, showTitle = true }: { title?: ReactNode; back?: Back | null; actions?: ReactNode; scrolled?: boolean; showTitle?: boolean }) {
  return <header className={"nvb" + (scrolled ? " sc" : "")}>
    <div className="nvl">{back && <BackButton {...back} />}</div>
    <div className={"nvt" + (showTitle ? " on" : "")}>{typeof title === "string" ? <span className="ell">{title}</span> : title}</div>
    <div className="nvr">{actions}</div>
  </header>;
}
/** The large title of a top-level page (28/600), with one short line under it at most. */
export const LargeTitle = React.forwardRef<HTMLDivElement, { children: ReactNode; sub?: ReactNode }>(function LargeTitle({ children, sub }, ref) {
  return <div ref={ref} className="lgt"><h1>{children}</h1>{sub && <div className="lgts">{sub}</div>}</div>;
});
/** Swipe from the left edge to go back, for the app opened from the Home Screen (Safari has its own). */
function useEdgeSwipe(ref: React.RefObject<HTMLElement>, back: (() => void) | null) {
  const cb = useRef(back); cb.current = back;
  useEffect(() => {
    const el = ref.current; if (!el || !standalone()) return;
    let s: { x: number; t: number; on: boolean } | null = null;
    const start = (e: TouchEvent) => { const t = e.touches[0]; s = cb.current && e.touches.length === 1 && t.clientX < 22 ? { x: t.clientX, t: e.timeStamp, on: true } : null; };
    const move = (e: TouchEvent) => { if (!s) return; const dx = Math.max(0, e.touches[0].clientX - s.x); e.preventDefault(); el.style.transition = "none"; el.style.transform = `translateX(${dx}px)`; };
    const end = (e: TouchEvent) => {
      if (!s) return; const dx = (e.changedTouches[0]?.clientX || 0) - s.x, v = dx / Math.max(1, e.timeStamp - s.t); s = null;
      el.style.transition = "transform .22s cubic-bezier(.2,.8,.2,1)";
      if (dx > el.clientWidth * .35 || v > .5) { el.style.transform = "translateX(100%)"; setTimeout(() => { cb.current?.(); el.style.transform = ""; el.style.transition = ""; }, 200); }
      else el.style.transform = "";
    };
    el.addEventListener("touchstart", start, { passive: true }); el.addEventListener("touchmove", move, { passive: false }); el.addEventListener("touchend", end);
    return () => { el.removeEventListener("touchstart", start); el.removeEventListener("touchmove", move); el.removeEventListener("touchend", end); };
  }, [ref]);
}
/** A phone page: the nav bar, an optional large title that slides under it on scroll, then the content.
 *  The Screen is the page's one scroll container: content inside must not scroll vertically on its own.
 *  `grouped` gives the grey background of an inset list (Settings); `below` sits between the large
 *  title and the content (a search field, a segmented control). `fill` drops the scroll for content
 *  that fills the height itself (a viewer, a thread with its composer). */
export function Screen({ title, large, sub, back, actions, children, grouped, className, below, fill }: {
  title: ReactNode; large?: boolean; sub?: ReactNode; back?: Back | null; actions?: ReactNode; children: ReactNode; grouped?: boolean; className?: string; below?: ReactNode; fill?: boolean }) {
  const sc = useRef<HTMLDivElement>(null), lt = useRef<HTMLDivElement>(null);
  const [scrolled, setScrolled] = useState(false), [titled, setTitled] = useState(!large);
  const [enter] = useState(pushedNow);
  useEffect(() => { if (typeof title === "string") setNavTitle(title); }, [title]);
  useEdgeSwipe(sc, back ? () => (back.onBack ? back.onBack() : goBack(back.to)) : null);
  const onScroll = () => {
    const t = sc.current?.scrollTop || 0;
    setScrolled(t > 1);
    if (large) setTitled(t > (lt.current?.offsetHeight || 44) - 12);
  };
  return <div ref={sc} className={"scr" + (grouped ? " grp" : "") + (fill ? " fill" : "") + (enter ? " enter" : "") + (className ? " " + className : "")} onScroll={fill ? undefined : onScroll}>
    <NavBar title={title} back={back} actions={actions} scrolled={scrolled || !!fill} showTitle={titled} />
    {large && <LargeTitle ref={lt} sub={sub}>{title}</LargeTitle>}
    {below}
    <div className="scb">{children}</div>
  </div>;
}
/** A full-screen page pushed over everything, tab bar included (the viewer, a thread, a request), with a
 *  history entry: back, the swipe and the ‹ all close it. Its content scrolls in a Screen unless `fill`. */
export function PushPage({ onBack, title, back, actions, children, fill, large, sub, className }: {
  onBack: () => void; title: ReactNode; back: { label: string }; actions?: ReactNode; children: ReactNode; fill?: boolean; large?: boolean; sub?: ReactNode; className?: string }) {
  const el = useRef<HTMLDivElement>(null);
  const cb = useRef(onBack); cb.current = onBack;
  const pop = usePushed(true, () => { cb.current(); }, true);
  useLayoutEffect(() => { const n = el.current!; const r = requestAnimationFrame(() => n.classList.add("in")); return () => cancelAnimationFrame(r); }, []);
  const leave = () => {
    const n = el.current;
    pop();
    if (!n || reducedMotion()) { cb.current(); return; }
    n.classList.remove("in"); setTimeout(() => cb.current(), 200);
  };
  return createPortal(<div ref={el} className={"push" + (className ? " " + className : "")}>
    <Screen title={title} back={{ label: back.label, onBack: leave }} actions={actions} fill={fill} large={large} sub={sub}>{children}</Screen>
  </div>, document.body);
}
export type TabItem = { key: string; label: string; icon: string; badge?: number | boolean; on?: boolean; onPress: () => void };
let tabbars = 0;
/** The bottom tab bar: icon 24, label under it, the current one in ink and 600; badges are a navy count
 *  (a dot for `true`). Tapping the current tab scrolls its page to the top. */
export function TabBar({ items }: { items: TabItem[] }) {
  useEffect(() => { tabbars++; document.documentElement.classList.add("tabbar"); return () => { if (--tabbars === 0) document.documentElement.classList.remove("tabbar"); }; }, []);
  return <nav className="tbar" aria-label="Sections">{items.map(t => <button key={t.key} className={"tbi" + (t.on ? " on" : "")} aria-current={t.on ? "page" : undefined}
    onClick={() => { if (t.on) document.querySelector("#papp .scr")?.scrollTo({ top: 0, behavior: reducedMotion() ? "auto" : "smooth" }); else t.onPress(); }}>
    <span className="tbic"><I n={t.icon} />{t.badge ? <span className={"tbb" + (t.badge === true ? " dot" : "")}>{t.badge === true ? "" : t.badge > 99 ? "99+" : t.badge}</span> : null}</span>
    <span className="tbl">{t.label}</span></button>)}</nav>;
}

// ================================================================================================
// UI KIT: page bar, action menu, phone sheets, keys (UI clean-up step 1, 16 Nov 2026)
// design/UI_CLEANUP_SPEC.md sections 2 and 2.4; usage in docs/UI_KIT.md. Everything below is new and
// used only by screens that switch to it, so nothing above changes. CSS: the "UI KIT" block in styles.css.
// ================================================================================================
Object.assign(IC, {
  vmore: '<circle cx="12" cy="5" r="1.2"/><circle cx="12" cy="12" r="1.2"/><circle cx="12" cy="19" r="1.2"/>',
  move: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><path d="M10 13h6M13.5 10.5 16 13l-2.5 2.5"/>',
  select: '<rect x="4" y="4" width="16" height="16" rx="3"/><path d="m8.5 12 2.5 2.5 4.5-5"/>',
  kbd: '<rect x="2.5" y="6" width="19" height="12" rx="2"/><path d="M6 10h.01M10 10h.01M14 10h.01M18 10h.01M8 14h8"/>',
  export: '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5M12 18v-6M9.5 14.5 12 12l2.5 2.5"/>',
  word: '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5M8.5 12l1.2 5 1.8-4 1.8 4 1.2-5"/>',
});

/** Android draws its own sheets and the ⋮ glyph (spec 2.5); everything else gets the iOS ones. */
export const isAndroid = () => typeof navigator !== "undefined" && /Android/i.test(navigator.userAgent);
const IS_MAC = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
/** The "more" glyph for this platform: ⋯ everywhere, ⋮ on Android. Never both on one screen. */
export const moreIcon = () => isAndroid() ? "vmore" : "more";

// ---------------------------------------------------------------- items and their order
/** The five groups of a More or Tools menu, always in this order (spec 2.2). "lead" is internal: the
 *  page's secondary buttons, which open the phone sheet. */
export type ActGroup = "act" | "view" | "out" | "room" | "danger";
const GROUP_ORDER = ["lead", "act", "view", "out", "room", "danger"];
/** One action. `keys` is its shortcut as shown and bound: "⇧R", "N", "F2", "⌘A" (Ctrl+A off a Mac), "⌫".
 *  `hidden`: the role lacks the permission, so it is not drawn and its key does nothing. `off`: the state
 *  blocks it; a string is the reason, shown under the label. Danger items always go last, in red;
 *  confirming them is the caller's job (confirmBox). `items` makes it a submenu (View as ▸). */
export type Act = {
  label: string; icon?: string; group?: ActGroup; keys?: string; run?: () => void; items?: Act[];
  danger?: boolean; off?: boolean | string; hidden?: boolean; check?: boolean; radio?: boolean; keepOpen?: boolean;
  warm?: () => void; id?: string;
};
/** A row in a drawn menu: an action, a heading or a divider. */
export type MenuRow = Act | { head: string } | "-";
const isAct = (r: MenuRow): r is Act => typeof r === "object" && "label" in r;
/** Sorts actions into their groups (stable inside a group) with a divider between groups. */
export function menuRows(items: (Act | null | false | undefined)[]): MenuRow[] {
  const by = new Map<string, Act[]>();
  for (const it of items) {
    if (!it || it.hidden) continue;
    const g = it.danger ? "danger" : ((it as any)._lead ? "lead" : it.group || "act");
    by.set(g, [...(by.get(g) || []), it]);
  }
  const out: MenuRow[] = [];
  for (const g of GROUP_ORDER) { const l = by.get(g); if (!l?.length) continue; if (out.length) out.push("-"); out.push(...l); }
  return out;
}
const countActs = (items: (Act | null | false | undefined)[]) => items.filter(i => i && !i.hidden).length;

// ---------------------------------------------------------------- shortcuts
/** A shortcut as this platform writes it: ⇧R and ⌘A on a Mac, Shift+R and Ctrl+A elsewhere. */
export const fmtKeys = (k?: string) => !k ? "" : IS_MAC ? k.replace(/^Mod\+/, "⌘") : k.replace(/^⇧/, "Shift+").replace(/^(⌘|Mod\+)/, "Ctrl+").replace(/^⌫$/, "Delete");
/** True when a key press should be left to the field it was typed in. */
export const typingIn = (t: EventTarget | null) => {
  const el = t as HTMLElement | null;
  if (!el || !el.closest) return false;
  if (el.closest("textarea,select,[contenteditable=''],[contenteditable=true]")) return true;
  const inp = el.closest("input") as HTMLInputElement | null;
  return !!inp && !/^(checkbox|radio|button|submit|reset|range|color|file)$/.test(inp.type);
};
/** Whether a key press is the shortcut `k` (see Act.keys). Letters match by physical key, so they also
 *  work on other keyboard layouts. */
export function keyMatches(e: KeyboardEvent | React.KeyboardEvent, k?: string) {
  if (!k || e.altKey) return false;
  const mod = IS_MAC ? e.metaKey : e.ctrlKey, other = IS_MAC ? e.ctrlKey : e.metaKey;
  if (other) return false;
  let m = /^(?:⌘|Mod\+)([A-Z])$/.exec(k);
  if (m) return mod && !e.shiftKey && e.code === "Key" + m[1];
  if (mod) return false;
  if ((m = /^⇧([A-Z])$/.exec(k))) return e.shiftKey && e.code === "Key" + m[1];
  if (/^[A-Z]$/.test(k)) return !e.shiftKey && e.code === "Key" + k;
  if (/^F\d{1,2}$/.test(k)) return !e.shiftKey && e.key === k;
  if (k === "⌫") return !e.shiftKey && (e.key === "Backspace" || e.key === "Delete");
  return false;
}
const flatActs = (items: (Act | null | false | undefined)[]): Act[] => items.flatMap(i => !i || i.hidden ? [] : [i, ...(i.items ? flatActs(i.items) : [])]);
const findByKeys = (e: KeyboardEvent | React.KeyboardEvent, items: (Act | null | false | undefined)[]) => flatActs(items).find(i => keyMatches(e, i.keys));
/** Whether an element is on screen now: panes behind other tabs stay mounted with display:none. */
const shown = (el: Element | null) => !!el && (el as HTMLElement).getClientRects().length > 0;
const modalOpen = () => !!document.querySelector('[aria-modal="true"],.amenu');

/** ⇧+letter (or the item's own key) runs an item of a menu with the menu closed, and "." opens the menu
 *  (spec 2.4). `active`: a boolean, or a function asked at each key press (ActionBar passes "my bar is
 *  on screen and no dialog is open"). Never fires while typing in a field. Lifted from the viewer's Tools
 *  handler (package H). */
export function useMenuKeys(items: (Act | null | false | undefined)[], active: boolean | (() => boolean), o: { onDot?: () => void; openSub?: (a: Act) => void } = {}) {
  const ref = useRef({ items, active, o }); ref.current = { items, active, o };
  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      const { items, active, o } = ref.current;
      if (e.defaultPrevented || typingIn(e.target) || !(typeof active === "function" ? active() : active)) return;
      if (e.key === "." && !e.metaKey && !e.ctrlKey && !e.altKey && o.onDot) { e.preventDefault(); o.onDot(); return; }
      const it = findByKeys(e, items);
      if (!it) return;
      e.preventDefault();
      if (it.off) return;
      if (it.items && !it.run) { o.openSub?.(it); return; }
      it.warm?.(); it.run?.();
    };
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, []);
}
/** The page keys of spec 2.4 that are not menu items: "/" focuses the page search, "?" opens the
 *  shortcuts sheet, G then a letter goes to a room tab. */
export function usePageKeys({ active = true, search, help, go }: { active?: boolean | (() => boolean); search?: () => void; help?: () => void; go?: Record<string, () => void> }) {
  const ref = useRef({ active, search, help, go }); ref.current = { active, search, help, go };
  useEffect(() => {
    let g = 0;
    const h = (e: KeyboardEvent) => {
      const { active, search, help, go } = ref.current;
      if (e.defaultPrevented || typingIn(e.target) || e.metaKey || e.ctrlKey || e.altKey || modalOpen() || !(typeof active === "function" ? active() : active)) return;
      if (g && go) { const f = go[e.key.toLowerCase()]; g = 0; if (f) { e.preventDefault(); f(); } return; }
      if (e.key === "/" && search) { e.preventDefault(); search(); return; }
      if (e.key === "?" && help) { e.preventDefault(); help(); return; }
      if (e.key.toLowerCase() === "g" && !e.shiftKey && go) { g = window.setTimeout(() => { g = 0; }, 1200); }
    };
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, []);
}

// ---------------------------------------------------------------- Escape, one layer per press
type EscLayer = { pri: number; fn: () => void; on: () => boolean };
const escLayers: EscLayer[] = [];
const ESC_PRI = { viewas: 1, selection: 2, panel: 3, dialog: 4 };
if (typeof window !== "undefined") window.addEventListener("keydown", e => {
  if (e.key !== "Escape" || e.defaultPrevented) return;
  if ((e.target as HTMLElement)?.closest?.("textarea,[contenteditable=true],[aria-modal=true]")) return;
  const live = escLayers.filter(l => l.on());
  if (!live.length) return;
  const top = live.reduce((a, l) => l.pri >= a.pri ? l : a);
  e.preventDefault(); top.fn();
});
/** Esc closes the open menu, then the open panel, then the selection, then View as: one layer per press
 *  (spec 2.4). Menus close themselves first; register the rest here with their kind. */
export function useEscape(active: boolean, fn: () => void, kind: keyof typeof ESC_PRI = "panel", el?: React.RefObject<Element>) {
  const f = useRef(fn); f.current = fn;
  useEffect(() => {
    if (!active) return;
    const l: EscLayer = { pri: ESC_PRI[kind], fn: () => f.current(), on: () => !el || shown(el.current) };
    escLayers.push(l);
    return () => { escLayers.splice(escLayers.indexOf(l), 1); };
  }, [active, kind]);   // eslint-disable-line react-hooks/exhaustive-deps
}

// ---------------------------------------------------------------- the desktop menu
type MenuAt = { anchor?: HTMLElement | null; at?: [number, number]; side?: boolean };
/** A menu drawn at a button, a point (right-click) or beside a parent item (a submenu). Arrow keys,
 *  Home and End move; Enter or Space runs; → opens a submenu and ← closes it; a letter jumps to the next
 *  item that starts with it; Esc closes and gives focus back. */
function MenuPop({ rows, at, label, focus, onClose, openSub, depth = 0, className }: {
  rows: MenuRow[]; at: MenuAt; label: string; focus: "first" | "last" | "none"; onClose: (how: "esc" | "run" | "out" | "tab" | "left") => void;
  openSub?: string; depth?: number; className?: string }) {
  const el = useRef<HTMLDivElement>(null);
  // drawn off screen first (not hidden: a hidden element cannot take focus), then placed and focused
  const [pos, setPos] = useState<CSSProperties>({ left: -9999, top: 0 });
  const [sub, setSub] = useState<{ act: Act; anchor: HTMLElement; focus: "first" | "none" } | null>(null);
  const id = React.useId();
  const btns = () => [...(el.current?.querySelectorAll<HTMLButtonElement>(":scope > button.ami") || [])];
  const enabled = () => btns().filter(b => b.getAttribute("aria-disabled") !== "true");
  useLayoutEffect(() => {
    const m = el.current!, r = m.getBoundingClientRect(), vw = innerWidth, vh = innerHeight;
    let x: number, y: number;
    if (at.at) { [x, y] = at.at; if (x + r.width > vw - 8) x = vw - 8 - r.width; if (y + r.height > vh - 8) y = Math.max(8, y - r.height); }
    else {
      const a = at.anchor!.getBoundingClientRect();
      if (at.side) { x = a.right + 2; y = a.top - 7; if (x + r.width > vw - 8) x = a.left - r.width - 2; if (y + r.height > vh - 8) y = vh - 8 - r.height; }
      else { x = a.right - r.width; if (x < 8) x = Math.min(a.left, vw - 8 - r.width); y = a.bottom + 6; if (y + r.height > vh - 8) y = a.top - 6 - r.height; }
    }
    const p = { left: Math.max(8, x), top: Math.max(8, y), maxHeight: vh - 16 };
    Object.assign(m.style, { left: p.left + "px", top: p.top + "px", maxHeight: p.maxHeight + "px" }); setPos(p);
    const list = enabled();
    if (focus !== "none") (focus === "last" ? list[list.length - 1] : list[0])?.focus({ preventScroll: true });
    else m.focus({ preventScroll: true });
    if (openSub) { const b = btns().find(b => b.dataset.k === openSub); const act = rows.find(r => isAct(r) && r.label === openSub) as Act | undefined; if (b && act?.items) { b.focus(); setSub({ act, anchor: b, focus: "first" }); } }
  }, []);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (depth) return;
    const out = (e: Event) => { const t = e.target as Node; if (![...document.querySelectorAll(".amenu")].some(m => m.contains(t)) && !at.anchor?.contains(t)) onClose("out"); };
    const gone = (e: Event) => { if (!(e.target instanceof Node) || ![...document.querySelectorAll(".amenu")].some(m => m.contains(e.target as Node))) onClose("out"); };
    document.addEventListener("mousedown", out); window.addEventListener("resize", gone); window.addEventListener("scroll", gone, true); window.addEventListener("blur", gone);
    return () => { document.removeEventListener("mousedown", out); window.removeEventListener("resize", gone); window.removeEventListener("scroll", gone, true); window.removeEventListener("blur", gone); };
  }, [depth, onClose, at.anchor]);
  const choose = (a: Act, b: HTMLButtonElement, how: "key" | "mouse") => {
    if (a.off) return;
    if (a.items) { setSub({ act: a, anchor: b, focus: how === "key" ? "first" : "none" }); return; }
    if (a.keepOpen) { a.run?.(); return; }
    onClose("run"); a.warm?.(); a.run?.();
  };
  const onKey = (e: React.KeyboardEvent) => {
    e.stopPropagation();
    // disabled items stay reachable, so a screen reader hears them and their reason; they just do not run
    const list = btns(), cur = list.indexOf(document.activeElement as HTMLButtonElement);
    const go = (i: number) => { e.preventDefault(); list[(i + list.length) % list.length]?.focus(); };
    if (e.key === "ArrowDown") return go(cur + 1);
    if (e.key === "ArrowUp") return go(cur < 0 ? list.length - 1 : cur - 1);
    if (e.key === "Home") return go(0);
    if (e.key === "End") return go(list.length - 1);
    if (e.key === "Escape") { e.preventDefault(); onClose("esc"); return; }
    if (e.key === "ArrowLeft" && depth) { e.preventDefault(); onClose("left"); return; }
    if (e.key === "Tab") { e.preventDefault(); onClose("tab"); return; }
    const b = document.activeElement as HTMLButtonElement, a = b?.dataset?.k !== undefined ? rows.find(r => isAct(r) && r.label === b.dataset.k) as Act : undefined;
    if ((e.key === "Enter" || e.key === " " || (e.key === "ArrowRight" && a?.items)) && a) { e.preventDefault(); choose(a, b, "key"); return; }
    const k = findByKeys(e, rows.filter(isAct));
    if (k && !k.off) { e.preventDefault(); const kb = btns().find(x => x.dataset.k === k.label); if (kb) choose(k, kb, "key"); else { onClose("run"); k.run?.(); } return; }
    if (e.key.length === 1 && /\S/.test(e.key) && !e.metaKey && !e.ctrlKey) {       // type to jump
      const ch = e.key.toLowerCase(), n = list.length;
      for (let s = 1; s <= n; s++) { const x = list[(cur + s) % n]; if (x.dataset.k?.toLowerCase().startsWith(ch)) { e.preventDefault(); x.focus(); return; } }
    }
  };
  return createPortal(<div ref={el} id={id} className={"amenu" + (className ? " " + className : "")} role="menu" aria-label={label} tabIndex={-1} style={{ position: "fixed", zIndex: 90 + depth, ...pos }}
    onKeyDown={onKey} onContextMenu={e => e.preventDefault()}>
    {rows.map((r, k) => r === "-" ? <div key={k} className="amd-v" role="separator" /> : !isAct(r) ? <div key={k} className="amh" role="presentation">{r.head}</div> :
      <button key={k} type="button" tabIndex={-1} data-k={r.label} className={"ami" + (r.danger ? " d" : "") + (r.check ? " cur" : "") + (r.off ? " off" : "")}
        role={r.check === undefined ? "menuitem" : r.radio ? "menuitemradio" : "menuitemcheckbox"} aria-checked={r.check} aria-disabled={r.off ? true : undefined}
        aria-haspopup={r.items ? "menu" : undefined} aria-expanded={r.items ? sub?.act === r : undefined} aria-keyshortcuts={r.keys && !/[⌫]/.test(r.keys) ? fmtKeys(r.keys).replace("⇧", "Shift+").replace("⌘", "Meta+") : undefined}
        onPointerMove={e => { if (document.activeElement !== e.currentTarget) e.currentTarget.focus({ preventScroll: true }); if (sub && sub.act !== r) setSub(null); }}
        onPointerEnter={r.warm} onClick={e => { e.stopPropagation(); choose(r, e.currentTarget, e.detail === 0 ? "key" : "mouse"); }}>
        {r.check !== undefined ? <span className="amck">{r.check && <I n="check" />}</span> : r.icon ? <I n={r.icon} /> : <span className="amck" />}
        <span className="aml">{r.label}{typeof r.off === "string" && <small>{r.off}</small>}</span>
        {r.items ? <span className="amk"><I n="chev" s /></span> : r.keys ? <span className="amk" aria-hidden="true">{fmtKeys(r.keys)}</span> : null}
      </button>)}
    {sub && <MenuPop rows={menuRows(sub.act.items!)} at={{ anchor: sub.anchor, side: true }} label={sub.act.label} focus={sub.focus} depth={depth + 1}
      onClose={how => { const a = sub.anchor; setSub(null); if (how === "left" || how === "esc") a.focus(); else onClose(how); }} />}
  </div>, document.body);
}

// ---------------------------------------------------------------- the phone sheets
/** A menu on a phone: an iOS action sheet (one card of rows, destructive last in red, Cancel on its own)
 *  or, on Android, a bottom sheet with 56 px rows and dividers between groups. Same items and order as the
 *  desktop menu; shortcuts are not shown. A submenu replaces the rows in the same sheet. */
export function PhoneMenu({ rows, title, onClose }: { rows: MenuRow[]; title?: ReactNode; onClose: () => void }) {
  const [sub, setSub] = useState<Act | null>(null);
  const list = sub ? menuRows(sub.items || []) : rows, head = sub ? sub.label : title;
  const label = typeof head === "string" ? head : "Actions";
  if (isAndroid()) return <Sheet fit head={false} className="amds" label={label} onClose={onClose}><AndroidRows rows={list} title={head} onSub={setSub} /></Sheet>;
  return <Sheet variant="actions" fit className="amios" label={label} onClose={onClose}><IosRows rows={list} title={head} onSub={setSub} /></Sheet>;
}
const rowRun = (dismiss: (then?: () => void) => void, a: Act, onSub: (a: Act) => void) => () => {
  if (a.off) return;
  if (a.items) { onSub(a); return; }
  if (a.keepOpen) { a.run?.(); return; }
  dismiss(a.run);
};
function IosRows({ rows, title, onSub }: { rows: MenuRow[]; title?: ReactNode; onSub: (a: Act) => void }) {
  const { dismiss } = useSheet();
  return <>
    <div className="acg" role="menu" aria-label={typeof title === "string" ? title : undefined}>
      {title && <div className="act">{title}</div>}
      {rows.map((r, k) => r === "-" ? null : !isAct(r) ? <div key={k} className="ach">{r.head}</div> :
        <button key={k} type="button" role={r.check === undefined ? "menuitem" : r.radio ? "menuitemradio" : "menuitemcheckbox"} aria-checked={r.check} aria-disabled={r.off ? true : undefined}
          className={"acr" + (r.danger ? " d" : "") + (r.check ? " cur" : "") + (r.off ? " aoff" : "")} onClick={rowRun(dismiss, r, onSub)}>
          {r.check === undefined && r.icon && <I n={r.icon} />}
          <span className="acl"><span>{r.label}</span>{typeof r.off === "string" && <small>{r.off}</small>}</span>
          {r.items && <span className="ahint"><I n="chev" s /></span>}
          {r.check !== undefined && <span className="ack">{r.check && <I n="check" />}</span>}
        </button>)}
    </div>
    <div className="acg"><button type="button" className="acr acc" onClick={() => dismiss()}>Cancel</button></div>
  </>;
}
function AndroidRows({ rows, title, onSub }: { rows: MenuRow[]; title?: ReactNode; onSub: (a: Act) => void }) {
  const { dismiss } = useSheet();
  return <div role="menu" aria-label={typeof title === "string" ? title : undefined}>
    {title && <div className="amt">{title}</div>}
    {rows.map((r, k) => r === "-" ? <div key={k} className="amdv" role="separator" /> : !isAct(r) ? <div key={k} className="amt">{r.head}</div> :
      <button key={k} type="button" role={r.check === undefined ? "menuitem" : r.radio ? "menuitemradio" : "menuitemcheckbox"} aria-checked={r.check} aria-disabled={r.off ? true : undefined}
        className={"amr" + (r.danger ? " d" : "") + (r.check ? " cur" : "") + (r.off ? " aoff" : "")} onClick={rowRun(dismiss, r, onSub)}>
        {r.check === undefined ? r.icon ? <I n={r.icon} /> : <span className="amck" /> : <span className="amck">{r.check && <I n="check" />}</span>}
        <span className="aml">{r.label}{typeof r.off === "string" && <small>{r.off}</small>}</span>
        {r.items && <I n="chev" s />}
      </button>)}
  </div>;
}

// ---------------------------------------------------------------- one menu, opened from a button, a point or a key
export type MenuHandle = { open: (focus?: "first" | "last", sub?: string) => void; openAt: (x: number, y: number, returnTo?: HTMLElement | null) => void; close: () => void };
/** The state of one menu: the desktop popover or the phone sheet, with focus given back on close.
 *  Spread `trigger` on the button that opens it, render `node` anywhere. */
export function useMenu(rows: MenuRow[], o: { label: string; sheetTitle?: ReactNode; className?: string }) {
  const phone = usePhone();
  const [st, setSt] = useState<null | { at: MenuAt; focus: "first" | "last"; sub?: string; back: HTMLElement | null }>(null);
  const [sheet, setSheet] = useState(false);
  const trig = useRef<HTMLButtonElement | null>(null);
  const stRef = useRef(st); stRef.current = st;
  const close = useCallback((how: string = "out") => {
    const s = stRef.current; setSt(null);
    if (how !== "out" && s) { const b = s.back && s.back.isConnected ? s.back : trig.current; b?.focus({ preventScroll: true }); }
  }, []);
  const api: MenuHandle = {
    open: (focus = "first", sub) => { if (phone) setSheet(true); else setSt({ at: { anchor: trig.current }, focus, sub, back: trig.current }); },
    openAt: (x, y, back) => { if (phone) setSheet(true); else setSt({ at: { at: [x, y] }, focus: "first", back: back || (document.activeElement as HTMLElement) }); },
    close: () => close("esc"),
  };
  const open = !!st || sheet;
  const trigger = {
    ref: (b: HTMLButtonElement | null) => { trig.current = b; },
    "aria-haspopup": "menu" as const, "aria-expanded": open,
    onClick: (e: React.MouseEvent) => { e.stopPropagation(); if (st) setSt(null); else api.open("first"); },
    onKeyDown: (e: React.KeyboardEvent) => { if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); api.open(e.key === "ArrowUp" ? "last" : "first"); } },
  };
  const node = <>
    {st && <MenuPop rows={rows} at={st.at} label={o.label} focus={st.focus} openSub={st.sub} onClose={close} className={o.className} />}
    {sheet && <PhoneMenu rows={rows} title={o.sheetTitle} onClose={() => { setSheet(false); trig.current?.focus({ preventScroll: true }); }} />}
  </>;
  return { ...api, isOpen: open, trigger, node };
}

// ---------------------------------------------------------------- buttons
/** A button of the page bar. `items` turns it into a menu button (New ▾). `keys` is its single-key
 *  shortcut, shown in the tooltip and bound by the ActionBar. `fold`: drop the label to the icon when
 *  the bar is narrow (spec 3.10). */
export type BarButton = { label: string; icon?: string; run?: () => void; items?: Act[]; keys?: string; title?: string; disabled?: boolean; fold?: boolean; count?: number; id?: string; warm?: () => void };
const tip = (b: { label: string; title?: string; keys?: string }) => `${b.title || b.label}${b.keys ? ` (${fmtKeys(b.keys)})` : ""}`;
const BtnFace = ({ b, caret }: { b: BarButton; caret?: boolean }) => <>
  {b.icon && <I n={b.icon} />}<span className="lb">{b.label}</span>
  {b.count !== undefined && b.count !== null && <span className="cnt num">{b.count}</span>}
  {caret && <I n="down" s />}
</>;
/** One page-bar button: "pri" filled navy (one per page, far right), "sec" outline, "ghost" for menus. */
export const ActionButton = React.forwardRef<HTMLButtonElement, { b: BarButton; kind?: "pri" | "sec" | "ghost"; menuOpen?: boolean; caret?: boolean } & React.ButtonHTMLAttributes<HTMLButtonElement>>(
  function ActionButton({ b, kind = "sec", menuOpen, caret, className, ...rest }, ref) {
    return <button ref={ref} type="button" id={b.id} className={`abtn ab-${kind}${b.fold && b.icon ? " ab-fold" : ""}${menuOpen ? " open" : ""}${className ? " " + className : ""}`} title={tip(b)} aria-label={b.label}
      disabled={b.disabled} onClick={b.run} onPointerEnter={b.warm} onFocus={b.warm} {...rest}><BtnFace b={b} caret={!!b.items || caret} /></button>;
  });
/** A button that opens a menu: More, Tools, or a primary with choices (New ▾). */
export const MenuBtn = React.forwardRef<MenuHandle, { b: BarButton; kind?: "pri" | "sec" | "ghost"; rows: MenuRow[]; sheetTitle?: ReactNode; className?: string; menuClass?: string }>(
  function MenuBtn({ b, kind = "ghost", rows, sheetTitle, className, menuClass }, ref) {
    const m = useMenu(rows, { label: b.label, sheetTitle, className: menuClass });
    React.useImperativeHandle(ref, () => m, [m.open]);   // eslint-disable-line react-hooks/exhaustive-deps
    return <><ActionButton b={{ ...b, run: undefined }} kind={kind} caret menuOpen={m.isOpen} className={className} {...m.trigger} />{m.node}</>;
  });
/** An icon toggle for the bar (Details, Comments with its count): ghost 32 x 32, on = neutral fill. */
export const Toggle = ({ icon, label, on, onClick, count, keys }: { icon: string; label: string; on?: boolean; onClick: () => void; count?: number; keys?: string }) =>
  <button type="button" className={"abtn ab-tg" + (on ? " on" : "") + (count ? " wc" : "")} aria-pressed={!!on} aria-label={count ? `${label}, ${count}` : label} title={tip({ label, keys })} onClick={onClick}>
    <I n={icon} />{count ? <span className="cnt num">{count}</span> : null}</button>;
/** Two to three view modes as one control (List and Grid); never used to filter (spec 2.6.4). */
export function ViewSwitch<T extends string>({ value, options, onPick, label }: { value: T; options: [T, string, string][]; onPick: (v: T) => void; label: string }) {
  return <div className="aseg" role="radiogroup" aria-label={label}>{options.map(([v, l, icon]) =>
    <button key={v} type="button" role="radio" aria-checked={value === v} aria-label={l} title={l} className={value === v ? "on" : ""} onClick={() => onPick(v)}><I n={icon} /></button>)}</div>;
}

// ---------------------------------------------------------------- the page bar
export type ActionBarProps = {
  /** A page outside a room: its title (22/600). A room tab has no title. */
  title?: ReactNode;
  /** What narrows the page: breadcrumb, view tabs, search and Filter, the bidder. */
  scope?: ReactNode;
  /** Icon toggles for panels and views (Toggle, ViewSwitch). */
  toggles?: ReactNode;
  /** The More or Tools menu. Drawn only with two or more items; one item alone is an outline button. */
  menu?: (Act | null | false | undefined)[]; menuLabel?: "More" | "Tools" | string;
  /** At most two outline buttons. */
  secondary?: (BarButton | null | false | undefined)[];
  /** One filled button at the far right, or none. `items` makes it a menu (New ▾). */
  primary?: BarButton | null | false;
  /** Bind "." , ⇧ letters and the primary key while this bar is on screen (default true). */
  keys?: boolean;
  /** Phone: a line over the sheet's rows (the folder or file name). */
  sheetTitle?: ReactNode;
  className?: string;
};
const barRowsFor = (menu: Act[], secondary: BarButton[]) => menuRows([...secondary.map(b => ({ label: b.label, icon: b.icon, run: b.run, items: b.items, keys: b.keys, off: b.disabled, _lead: true } as Act)), ...menu]);
/** The one page bar (spec 2.1): 56 high, scope on the left; toggles, the menu, up to two secondary
 *  buttons and one primary on the right, in that order. On a phone it becomes the nav-bar actions:
 *  the primary as an icon and ⋯ with the secondary buttons first, then the menu (spec 2.5). */
export function ActionBar(p: ActionBarProps) {
  const phone = usePhone();
  const bar = useRef<HTMLDivElement>(null), menu = useRef<MenuHandle>(null), prim = useRef<MenuHandle>(null);
  const items = (p.menu || []).filter(Boolean) as Act[];
  const n = countActs(items);
  const single = n === 1 ? items.find(i => !i.hidden)! : null;
  const secondary = [...(single ? [{ label: single.label, icon: single.icon, run: single.run, keys: single.keys, disabled: !!single.off, items: single.items } as BarButton] : []),
    ...(p.secondary || []).filter(Boolean) as BarButton[]].slice(0, single ? 3 : 2);
  if ((import.meta as any).env?.DEV && (p.secondary || []).filter(Boolean).length > 2) console.warn("ActionBar: at most two secondary buttons (spec 2.1)");
  const primary = p.primary || null;
  const label = p.menuLabel || "More";
  // keys: only while this bar is on screen and no dialog or menu is over it
  const live = () => p.keys !== false && shown(bar.current) && !modalOpen();
  useMenuKeys([...items, ...secondary.map(b => ({ label: b.label, keys: b.keys, run: b.run, off: b.disabled, items: b.items } as Act)),
    primary ? { label: primary.label, keys: primary.keys, run: primary.items ? () => prim.current?.open() : primary.run, off: primary.disabled } as Act : null], live,
    { onDot: n >= 2 ? () => menu.current?.open("first") : undefined, openSub: a => n >= 2 && menu.current?.open("first", a.label) });
  // narrow bars fold labels (spec 2.2 and 3.10): measured on the bar, not the window
  const [w, setW] = useState(9999);
  useLayoutEffect(() => {
    const el = bar.current; if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(([e]) => setW(Math.round(e.contentRect.width + 48)));
    ro.observe(el); return () => ro.disconnect();
  }, [phone]);
  const fold = (w < 1000 ? " n1000" : "") + (w < 1100 ? " n1100" : "") + (w < 1240 ? " n1240" : "");
  if (phone) return <div ref={bar} className={"pbar ph" + (p.className ? " " + p.className : "")}>
    <div className="pbscope">{p.title && <h1 className="title ell">{p.title}</h1>}{p.scope}</div>
    <div className="pbacts"><NavActions {...p} /></div></div>;
  const rows = menuRows(items);
  return <div ref={bar} className={"pbar" + fold + (p.className ? " " + p.className : "")}>
    <div className="pbscope">{p.title && <h1 className="title ell">{p.title}</h1>}{p.scope}</div>
    <div className="pbacts">
      {p.toggles}{p.toggles && (n >= 2 || secondary.length || primary) ? <span className="pbsep" aria-hidden="true" /> : null}
      {n >= 2 && <MenuBtn ref={menu} b={{ label, title: label + " (.)" }} rows={rows} className="amore" sheetTitle={p.sheetTitle} />}
      {secondary.map((b, k) => b.items ? <MenuBtn key={k} b={b} kind="sec" rows={menuRows(b.items)} /> : <ActionButton key={k} b={b} kind="sec" />)}
      {primary && (primary.items ? <MenuBtn ref={prim} b={primary} kind="pri" rows={menuRows(primary.items)} /> : <ActionButton b={primary} kind="pri" />)}
    </div>
  </div>;
}
/** The same actions for a phone nav bar (Screen's `actions`): the primary as one icon, then ⋯ (⋮ on
 *  Android) opening a sheet with the secondary buttons first and the menu after, in its groups. */
export function NavActions({ menu, secondary, primary, sheetTitle, menuLabel = "More" }: ActionBarProps) {
  const items = (menu || []).filter(Boolean) as Act[], sec = (secondary || []).filter(Boolean) as BarButton[];
  const rows = barRowsFor(items, sec);
  const m = useMenu(rows, { label: menuLabel, sheetTitle });
  const pm = useMenu(primary && primary.items ? menuRows(primary.items) : [], { label: primary ? primary.label : "", sheetTitle: primary ? primary.label : undefined });
  return <>
    {primary && <button type="button" className="nb" aria-label={primary.label} disabled={primary.disabled} {...(primary.items ? pm.trigger : { onClick: primary.run })}><I n={primary.icon || "plus"} /></button>}
    {rows.length > 0 && <button type="button" className="nb" aria-label={menuLabel} {...m.trigger}><I n={moreIcon()} /></button>}
    {m.node}{pm.node}
  </>;
}
/** The page bar while rows are checked (spec 3.7): "3 selected" and × on the left; the selection's own
 *  More, secondary and primary on the right. Esc clears the selection (after menus and panels). */
export function SelectionBar({ count, onClear, noun, ...p }: { count: number; onClear: () => void; noun?: string } & Omit<ActionBarProps, "title" | "scope">) {
  const ref = useRef<HTMLDivElement>(null);
  useEscape(count > 0, onClear, "selection", ref);
  return <div ref={ref} className="pbsel"><ActionBar {...p} className={"selm" + (p.className ? " " + p.className : "")}
    scope={<><button type="button" className="abtn ab-ghost ab-ic" aria-label="Clear selection" title="Clear selection (Esc)" onClick={onClear}><I n="x" /></button>
      <b className="num" aria-live="polite">{count} {noun ? (count === 1 ? noun : noun + "s") + " " : ""}selected</b></>} /></div>;
}

// ---------------------------------------------------------------- row menus
/** A row's ⋯ (shown on hover and focus) and its right-click menu, both the same items. Spread `rowProps`
 *  on the row (it should be focusable): right-click, the context-menu key or Shift+F10 open the menu at
 *  the row, and the items' own shortcuts run while the row has focus. Render `button` in the row. */
export function useRowMenu(items: (Act | null | false | undefined)[], o: { label: string; sheetTitle?: ReactNode }) {
  const phone = usePhone();
  const list = items.filter(Boolean) as Act[];
  const m = useMenu(menuRows(list), { label: `Actions for ${o.label}`, sheetTitle: o.sheetTitle ?? o.label });
  const button = <><button type="button" className={"abtn ab-ghost ab-ic rmenu" + (m.isOpen ? " open" : "")} aria-label={`More for ${o.label}`} title="More" {...m.trigger}><I n={moreIcon()} /></button>{m.node}</>;
  const rowProps = {
    onContextMenu: (e: React.MouseEvent<HTMLElement>) => { if (phone || (e.target as HTMLElement).closest("input,textarea,a[href]")) return; e.preventDefault(); m.openAt(e.clientX, e.clientY, e.currentTarget); },
    onKeyDown: (e: React.KeyboardEvent<HTMLElement>) => {
      if (e.target !== e.currentTarget) return;
      if (e.key === "ContextMenu" || (e.shiftKey && e.key === "F10")) { e.preventDefault(); const r = e.currentTarget.getBoundingClientRect(); m.openAt(r.left + 24, r.bottom - 4, e.currentTarget); return; }
      const it = findByKeys(e, list);
      if (it && !it.off && it.run) { e.preventDefault(); e.stopPropagation(); it.run(); }
    },
  };
  return { button, rowProps, open: m.open, isOpen: m.isOpen };
}

// ---------------------------------------------------------------- view tabs, search, Filter
export type ViewTab = { key: string; label: string; count?: number; urgent?: boolean };
/** Underlined view tabs under the page bar (spec 2.6.3): 44 high, at most five, counts as plain 12/500
 *  numbers (red only for overdue). ← → move between them. `right` holds search and Filter. On a phone,
 *  three or fewer become a segmented control and more become a picker row (spec 2.5). */
export function ViewTabs({ tabs, value, onChange, right, label = "Views" }: { tabs: ViewTab[]; value: string; onChange: (k: string) => void; right?: ReactNode; label?: string }) {
  const phone = usePhone();
  if ((import.meta as any).env?.DEV && tabs.length > 5) console.warn("ViewTabs: at most five tabs (spec 2.6.3)");
  if (phone && tabs.length <= 3) return <div className="vtabs v2 ph"><Segmented value={value} label={label} onPick={onChange} options={tabs.map(t => [t.key, t.label, t.count] as [string, ReactNode, number?])} />{right && <div className="vtr">{right}</div>}</div>;
  if (phone) return <div className="vtabs v2 ph"><PickerRow label={label} value={value} onPick={onChange} options={tabs.map(t => ({ value: t.key, label: t.count !== undefined ? `${t.label} (${t.count})` : t.label }))} />{right && <div className="vtr">{right}</div>}</div>;
  const move = (e: React.KeyboardEvent, i: number) => {
    const n = tabs.length, j = e.key === "ArrowRight" ? (i + 1) % n : e.key === "ArrowLeft" ? (i - 1 + n) % n : e.key === "Home" ? 0 : e.key === "End" ? n - 1 : -1;
    if (j < 0) return;
    e.preventDefault(); onChange(tabs[j].key);
    (e.currentTarget.parentElement?.children[j] as HTMLElement)?.focus();
  };
  return <div className="vtabs v2"><div className="vtl" role="tablist" aria-label={label}>
    {tabs.map((t, i) => <button key={t.key} type="button" role="tab" aria-selected={value === t.key} tabIndex={value === t.key ? 0 : -1} className={value === t.key ? "on" : ""}
      onClick={() => onChange(t.key)} onKeyDown={e => move(e, i)}>{t.label}{t.count !== undefined && <span className={"n num" + (t.urgent ? " red" : "")}>{t.count}</span>}</button>)}
  </div>{right && <div className="vtr">{right}</div>}</div>;
}
/** The page's one search field (spec 2.6.4): 280 wide, 36 high, "/" focuses it (usePageKeys). */
export const PageSearch = React.forwardRef<HTMLInputElement, { value: string; onChange: (v: string) => void; placeholder: string; width?: number | string; label?: string }>(
  function PageSearch({ value, onChange, placeholder, width, label }, ref) {
    return <label className="pfind" style={width ? { width } : undefined}><I n="search" />
      <input ref={ref} data-page-search="" value={value} placeholder={placeholder} aria-label={label || placeholder} aria-keyshortcuts="/"
        onChange={e => onChange(e.target.value)} onKeyDown={e => { if (e.key === "Escape") { if (value) { e.preventDefault(); onChange(""); } else e.currentTarget.blur(); } }} />
      {!value && <kbd aria-hidden="true">/</kbd>}</label>;
  });
/** Focus the search field of the page that is on screen. */
export const focusPageSearch = () => { const s = [...document.querySelectorAll<HTMLInputElement>("[data-page-search]")].find(shown); s?.focus(); s?.select(); return !!s; };
/** The one Filter button (spec 2.6.4): a menu of grouped checks that stays open while you tick; with
 *  filters on, it shows their count and a "Clear" link appears. On a phone it opens the filter sheet. */
export function FilterMenu({ groups, value, onChange, label = "Filter" }: { groups: FilterGroup[]; value: FilterValue; onChange: (v: FilterValue) => void; label?: string }) {
  const phone = usePhone(), [sheet, setSheet] = useState(false);
  const n = filterCount(value);
  const set = (g: FilterGroup, v: string) => {
    if (!g.multi) { onChange({ ...value, [g.key]: v || undefined }); return; }
    const cur = (value[g.key] as string[] | undefined) || [];
    onChange({ ...value, [g.key]: cur.includes(v) ? cur.filter(x => x !== v) : [...cur, v] });
  };
  const rows: MenuRow[] = groups.flatMap((g, gi) => [...(gi ? ["-" as const] : []), { head: g.label },
    ...(g.multi ? [] : [{ label: g.any || "Any", check: !value[g.key], radio: true, keepOpen: true, run: () => set(g, "") } as Act]),
    ...g.options.map(([v, l]) => ({ label: l, keepOpen: true, radio: !g.multi, run: () => set(g, v),
      check: g.multi ? ((value[g.key] as string[] | undefined) || []).includes(v) : value[g.key] === v } as Act))]);
  const m = useMenu(rows, { label });
  const face = <><I n="filter" /><span className="lb">{label}</span>{n > 0 && <span className="cnt num">{n}</span>}</>;
  return <span className="filterwrap">
    {phone ? <button type="button" className={"abtn ab-sec filterbtn" + (n ? " on" : "")} aria-label={n ? `${label}, ${n} on` : label} onClick={() => setSheet(true)}>{face}</button>
      : <button type="button" className={"abtn ab-sec filterbtn" + (n ? " on" : "") + (m.isOpen ? " open" : "")} aria-label={n ? `${label}, ${n} on` : label} title={label} {...m.trigger}>{face}</button>}
    {n > 0 && <button type="button" className="fclear" onClick={() => onChange({})}>Clear</button>}
    {m.node}
    {sheet && <FilterSheet groups={groups} value={value} onChange={onChange} onClose={() => setSheet(false)} title={label} />}
  </span>;
}

// ---------------------------------------------------------------- a toast that stays
/** A notice that stays until acted on or dismissed, in place of a banner (spec 2.6.9): "Version 4 is
 *  out" with "Open it". Render it while the notice holds; it sits above the app's passing toasts. */
export function StayToast({ msg, action, onClose }: { msg: ReactNode; action?: { label: string; run: () => void }; onClose: () => void }) {
  return createPortal(<div className="stoast" role="status" aria-live="polite">
    <span className="stm">{msg}</span>
    {action && <button type="button" className="sta" onClick={() => { action.run(); onClose(); }}>{action.label}</button>}
    <button type="button" className="stx" aria-label="Dismiss" title="Dismiss" onClick={onClose}><I n="x" s /></button>
  </div>, document.body);
}

// ---------------------------------------------------------------- the shortcuts sheet
/** The "?" sheet: this page's shortcuts (spec 2.4). `rows` are [what it does, keys]. */
export function ShortcutsSheet({ rows, onClose }: { rows: [string, string][]; onClose: () => void }) {
  return <Modal title="Keyboard shortcuts" onClose={onClose} footer={<><span className="grow" /><button className="abtn ab-pri" onClick={onClose}>Done</button></>}>
    <dl className="skeys">{rows.map(([w, k], i) => <React.Fragment key={i}><dt>{w}</dt><dd>{k.split(" · ").map((x, j) => <kbd key={j}>{fmtKeys(x)}</kbd>)}</dd></React.Fragment>)}</dl>
  </Modal>;
}
