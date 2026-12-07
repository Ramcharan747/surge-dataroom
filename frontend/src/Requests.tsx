// Due-diligence request lists (backend/dataroom/requests_api.py, db/migrations/026_requests.sql).
// A bidder's list of what it wants to see, worked through by Surge: one table grouped by section,
// a details panel beside it (the Files details column, same slide), import from a spreadsheet and
// export to one. Outside people see their own firm's list only; the database decides that.
import React, { ReactNode, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api, ApiError } from "./api";
import { describe } from "./Activity";
import { go } from "./App";
import { Bubbles, Messages, NavSlot, PersonAv, TalkComposer, TalkPage, useNavSlot } from "./Comments";
import { buildTree, FolderPicker, plural } from "./Folders";
import { TypeIcon } from "./Share";
import { startUpload } from "./Uploads";
import {
  ActionSheet, Avatar, Check, Disclosure, FilterButton, FirmIcon, goBack, isPhone, ListGroup, ListRow, MidName, Empty, fmtDate, fmtFull, I, initials, isoDay, may, MenuButton, MenuItem, Modal,
  PickerRow, Segmented, Sheet, SheetButton, Skel, tone, useAct, useLoad, usePhone, useSheet, useToast, when,
} from "./ui";

// The words people read. Kept here and in requests_api.py only.
export const STATUS: Record<string, string> = { open: "Open", in_progress: "In progress", submitted: "Submitted", completed: "Completed", na: "Not applicable" };
const ORDER = ["open", "in_progress", "submitted", "completed", "na"];
const PRIORITY: Record<string, string> = { high: "High", normal: "Normal", low: "Low" };
const FIELD: Record<string, string> = { ref: "Number", section: "Section", subsection: "Subsection", title: "Request", detail: "Description", priority: "Priority", mandatory: "Mandatory", due_on: "Due" };

const today = () => isoDay(new Date().toISOString());
export const isOverdue = (q: any) => !!q.due_on && q.due_on < today() && (q.status === "open" || q.status === "in_progress");
export const isDone = (q: any) => q.status === "completed" || q.status === "na";

// Each status has its own mark, as in Linear, told apart by shape alone (no colours; red stays for overdue).
const ST_TONE: Record<string, string> = { open: "var(--slate)", in_progress: "var(--ink-2)", submitted: "var(--ink-2)", completed: "var(--ink-2)", na: "var(--faint)" };
export function StatusIcon({ s }: { s: string }) {
  const c = ST_TONE[s] || "var(--slate)";
  return <svg className="sti" width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">
    {s === "completed" || s === "na" ? <><circle cx="7" cy="7" r="6.25" fill={c} />
      {s === "completed" ? <path d="M4.3 7.2 6.1 9 9.7 5.2" fill="none" stroke="var(--surface)" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
        : <path d="M4.5 7h5" stroke="var(--surface)" strokeWidth="1.6" strokeLinecap="round" />}</>
      : <><circle cx="7" cy="7" r="5.75" fill="none" stroke={c} strokeWidth="1.5" />
        {s === "in_progress" && <path d="M7 3.5A3.5 3.5 0 0 1 7 10.5Z" fill={c} />}
        {s === "submitted" && <path d="M7 3.5A3.5 3.5 0 1 1 3.5 7H7Z" fill={c} />}</>}
  </svg>;
}
/** How far a set of requests is done, as one plain bar (Completed and Not applicable count as done). */
export function StatusMix({ rows, w }: { rows: any[]; w?: number }) {
  if (!rows.length) return null;
  const done = rows.filter(isDone).length;
  return <span className="stmix" style={w ? { width: w } : undefined} aria-hidden="true"><i style={{ width: `${Math.round(100 * done / rows.length)}%` }} /></span>;
}
/** One line per bidder for the room Overview: their list, how far along, what waits on whom. */
export function bidders(all: any[]) {
  const m = new Map<string, any>();
  for (const q of all) {
    if (!m.has(q.org_id)) m.set(q.org_id, { id: q.org_id, org: q.org, rows: [], done: 0, overdue: [], submitted: 0, reopened: [] });
    const b = m.get(q.org_id); b.rows.push(q);
    if (isDone(q)) b.done++; if (isOverdue(q)) b.overdue.push(q); if (q.status === "submitted") b.submitted++;
    if (q.status === "open" && q.reopened > 0) b.reopened.push(q);
  }
  return [...m.values()].sort((a, b) => a.org.localeCompare(b.org));
}
/** A due date as a day, with the year only when it is not this one. The date is a calendar day, not a moment. */
const dueText = (d?: string | null) => {
  if (!d) return "";
  const x = new Date(d + "T12:00:00"), same = x.getFullYear() === new Date().getFullYear();
  return x.toLocaleDateString("en-GB", same ? { day: "numeric", month: "short" } : { day: "numeric", month: "short", year: "numeric" });
};
const dueLong = (d?: string | null) => d ? new Date(d + "T12:00:00").toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" }) : "";
const numKey = (n: string) => n.split(".").map(x => x.padStart(5, "0")).join(".");

async function download(path: string, fallback: string) {
  const res = await fetch("/api" + path, { credentials: "same-origin", headers: { "x-requested-with": "dataroom" } });
  if (res.status === 401) { window.dispatchEvent(new Event("vdr:signedout")); throw new ApiError(401, "Signed out"); }
  if (!res.ok) throw new ApiError(res.status, "The download did not start.");
  const cd = res.headers.get("content-disposition") || "", m = /filename="([^"]+)"/i.exec(cd);
  const url = URL.createObjectURL(await res.blob()), a = document.createElement("a");
  a.href = url; a.download = m ? m[1] : fallback; document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}
export const downloadTemplate = () => download("/request-list/template", "Request list template.xlsx");

// ---------------------------------------------------------------- the tab
export function RequestsTab({ room: r, side, onSide, focus, openFile, reloadRoom }: {
  room: any; side: HTMLElement | null; onSide: (on: boolean) => void; focus?: string; openFile: (id: string, name: string) => void; reloadRoom: () => void }) {
  const rid = r.room.id, staff = !!r.is_staff;
  const L = useLoad<any>(() => api.get(`/rooms/${rid}/request-list`), [rid], `/rooms/${rid}/request-list`);
  const act = useAct(), toast = useToast();
  const d = L.data;
  const manage = staff && !!d?.can_manage;
  const [bidder, setBidder] = useState<string>("all");
  const [status, setStatus] = useState<string>("all");          // all, a status, or "overdue"
  const [owner, setOwner] = useState<string>("");               // "", "me", "none", or a person
  const [section, setSection] = useState<string>("");
  const [text, setText] = useState("");
  const [sort, setSort] = useState<[string, number]>(["no", 1]);
  const [shut, setShut] = useState<Set<string>>(new Set());
  const [checked, setChecked] = useState<Set<string>>(new Set());
  const [cur, setCur] = useState<string | null>(focus || null);
  const [panel, setPanel] = useState<boolean>(!!focus);
  const [dialog, setDialog] = useState<any>(null);
  const body = useRef<HTMLDivElement>(null), search = useRef<HTMLInputElement>(null);
  const meId = d?.me_id;
  // Phone (docs/PHONE.md 9): cards grouped by section, filters in one sheet, a request as a pushed page
  // tied to the route (#/room/{id}/requests/{request}) instead of the side panel.
  const phone = usePhone(), [filtering, setFiltering] = useState(false), [picking, setPicking] = useState(false);
  const [seg, setSeg] = useState<"open" | "overdue" | "all">("open"), [stats, setStats] = useState<string[]>([]), [odOnly, setOdOnly] = useState(false);
  const anchor = useRef<HTMLDivElement>(null), nav = useNavSlot(anchor), leaveBid = useRef<(() => void) | null>(null);
  // owners coloured by their place in the team, so no two people on one list share a colour
  const teamIdx = (id: string) => (d?.team || []).findIndex((p: any) => p.id === id);

  useEffect(() => { onSide(!phone && panel && !!cur); }, [panel, cur, onSide, phone]);
  useEffect(() => () => onSide(false), [onSide]);
  useEffect(() => { if (focus && focus !== cur) { setCur(focus); setPanel(true); } }, [focus]);   // eslint-disable-line
  const reload = useCallback(() => { L.reload(); reloadRoom(); }, [L.reload, reloadRoom]);   // eslint-disable-line

  const all: any[] = d?.requests || [];
  const firms: any[] = staff ? d?.firms || [] : d?.my_org ? [d.my_org] : [];
  const scoped = all.filter(q => bidder === "all" || q.org_id === bidder);
  const counts = useMemo(() => {
    const c: Record<string, number> = { all: scoped.length, overdue: 0 };
    for (const k of ORDER) c[k] = 0;
    for (const q of scoped) { c[q.status]++; if (isOverdue(q)) c.overdue++; }
    return c;
  }, [scoped]);
  const needle = text.trim().toLowerCase();
  const shown = scoped.filter(q => (status === "all" || (status === "overdue" ? isOverdue(q) : q.status === status))
    && (!owner || (owner === "none" ? !q.owner_id : owner === "me" ? q.owner_id === meId : q.owner_id === owner))
    && (!section || q.section === section)
    && (!needle || `${q.number} ${q.title} ${q.detail || ""} ${q.ref || ""} ${q.subsection || ""}`.toLowerCase().includes(needle)));
  const by: Record<string, (q: any) => any> = { no: q => numKey(q.number), title: q => q.title.toLowerCase(), status: q => ORDER.indexOf(q.status),
    owner: q => (q.owner || "~").toLowerCase(), due: q => q.due_on || "9999", files: q => q.files.length, updated: q => q.updated_at };
  const sorted = [...shown].sort((a, b) => { const x = by[sort[0]](a), y = by[sort[0]](b); return (x < y ? -1 : x > y ? 1 : numKey(a.number) < numKey(b.number) ? -1 : 1) * (x === y ? 1 : sort[1]); });
  // grouped: bidder (when all are shown), then section in its number order
  type G = { key: string; org: string; orgId: string; no: number; name: string; rows: any[]; every: any[]; total: number; done: number };
  const groups: G[] = [];
  const gidx = new Map<string, G>();
  for (const q of [...scoped].sort((a, b) => a.org.localeCompare(b.org) || a.section_no - b.section_no)) {
    const key = q.org_id + ":" + q.section_id;
    if (!gidx.has(key)) { const g = { key, org: q.org, orgId: q.org_id, no: q.section_no, name: q.section, rows: [], every: [], total: 0, done: 0 }; gidx.set(key, g); groups.push(g); }
    const g = gidx.get(key)!; g.every.push(q); g.total++; if (isDone(q)) g.done++;
  }
  for (const q of sorted) gidx.get(q.org_id + ":" + q.section_id)!.rows.push(q);
  const visibleGroups = groups.filter(g => g.rows.length);
  const order = visibleGroups.flatMap(g => shut.has(g.key) ? [] : g.rows.map(q => q.id));
  const byId = new Map(all.map(q => [q.id, q]));
  const curQ = cur ? byId.get(cur) : null;
  const firmName = (id: string) => firms.find(f => f.id === id)?.name || "";
  const sectionsHere = [...new Set(scoped.map(q => q.section))].sort((a, b) => a.localeCompare(b));
  const filtered = status !== "all" || owner || section || needle;
  const clearFilters = () => { setStatus("all"); setOwner(""); setSection(""); setText(""); };

  // ---- changing
  const patch = async (ids: string[], body: any, ok?: string) => {
    const res = await act(() => ids.length === 1 ? api.patch(`/dd-requests/${ids[0]}`, body) : api.patch(`/rooms/${rid}/request-list`, { ...body, ids }));
    if (!res) return null;
    reload();
    if (body.status === "submitted" && res.emails) toast(`${ok || "Submitted."} ${plural(res.emails, "email")} sent to the bidder.`);
    else if (ok) toast(ok);
    return res;
  };
  const statusItems = (ids: string[], now?: string): MenuItem[] => ORDER.map(s => ({ label: STATUS[s], check: now === s,
    fn: () => s === "na" ? setDialog({ kind: "na", ids }) : now !== s && patch(ids, { status: s }, s === "submitted" ? `Submitted.` : ids.length > 1 ? `${plural(ids.length, "request")} marked ${STATUS[s]}.` : undefined) }));
  const ownerItems = (ids: string[], now?: string | null): MenuItem[] => [
    ...(d?.team || []).map((p: any) => ({ label: p.id === meId ? `${p.name} (you)` : p.name, check: now === p.id, fn: () => now !== p.id && patch(ids, { owner_id: p.id }, ids.length > 1 ? `${plural(ids.length, "request")} given to ${p.name}.` : undefined) })),
    "-", { label: "No owner", check: now === null, fn: () => now && patch(ids, { owner_id: null }) }];

  // ---- selection and keys
  const toggle = (id: string, on: boolean) => setChecked(s => { const n = new Set(s); on ? n.add(id) : n.delete(id); return n; });
  const allOn = shown.length > 0 && shown.every(q => checked.has(q.id)), someOn = shown.some(q => checked.has(q.id));
  const pickAll = (on: boolean) => setChecked(on ? new Set(shown.map(q => q.id)) : new Set());
  const openQ = (id: string) => { if (isPhone()) { go(`room/${rid}/requests/${id}`); return; } setCur(id); setPanel(true); history.replaceState(null, "", `#/room/${rid}/requests/${id}`); };
  const closePanel = () => { if (isPhone()) { goBack(`room/${rid}/requests`); return; } setPanel(false); history.replaceState(null, "", `#/room/${rid}/requests`); body.current?.focus({ preventScroll: true }); };
  const moveTo = (id?: string) => {
    if (!id) return;
    setCur(id);
    if (panel) history.replaceState(null, "", `#/room/${rid}/requests/${id}`);
    requestAnimationFrame(() => (body.current?.querySelector(`[data-id="${id}"]`) as HTMLElement | null)?.scrollIntoView({ block: "nearest" }));
  };
  const keys = (e: React.KeyboardEvent) => {
    if ((e.target as HTMLElement).closest("input,select,textarea,.menu")) return;
    const i = cur ? order.indexOf(cur) : -1;
    if (e.key === "ArrowDown" || e.key === "j") { e.preventDefault(); moveTo(order[Math.min(order.length - 1, i + 1)] || order[0]); }
    else if (e.key === "ArrowUp" || e.key === "k") { e.preventDefault(); moveTo(order[Math.max(0, i - 1)] || order[0]); }
    else if (e.key === "Enter" && cur) { e.preventDefault(); openQ(cur); }
    else if (e.key === " " && cur && manage) { e.preventDefault(); toggle(cur, !checked.has(cur)); }
    else if (e.key === "a" && (e.metaKey || e.ctrlKey) && manage) { e.preventDefault(); pickAll(true); }
  };
  useEffect(() => {                                   // Esc: the panel first, then the selection
    const k = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || document.querySelector("#layer .scrim, .menu") || (e.target as HTMLElement).closest?.("input,textarea")) return;
      if (panel && cur) { closePanel(); return; }
      if (checked.size) setChecked(new Set());
    };
    const slash = (e: KeyboardEvent) => { if (e.key === "/" && !(e.target as HTMLElement).closest?.("input,textarea,[contenteditable]") && !document.querySelector("#layer .scrim")) { e.preventDefault(); search.current?.focus(); } };
    window.addEventListener("keydown", k); window.addEventListener("keydown", slash);
    return () => { window.removeEventListener("keydown", k); window.removeEventListener("keydown", slash); };
  });

  if (L.error) return <div className="pagew"><Empty title="Requests could not be loaded">{L.error}</Empty></div>;
  if (!d) return phone ? <div className="pagew"><Skel kind="card" n={5} /></div> : <div className="rq"><div className="rqhead"><Skel kind="line" n={1} /></div><div className="rqbody"><Skel n={8} /></div></div>;

  const done = scoped.filter(isDone).length;
  const canAdd = manage || (!staff && d.can_add);
  const bidderLabel = bidder === "all" ? "All bidders" : firmName(bidder);
  const exportPath = `/rooms/${rid}/request-list/export${staff && bidder !== "all" ? `?org_id=${bidder}` : ""}`;
  if (phone) return phoneView();
  const head = <div className="rqhead">
    {staff ? <MenuButton className="btn ghost rqbid" label="Bidder" items={[{ label: "All bidders", check: bidder === "all", fn: () => setBidder("all") }, firms.length ? "-" : null,
      ...firms.map(f => ({ label: f.name, check: bidder === f.id, fn: () => setBidder(f.id) }))]}>{bidder !== "all" && <FirmIcon id={bidder} name={bidderLabel} sm />}<b>{bidderLabel}</b><I n="down" s /></MenuButton>
      : <b className="rqbid">{d.my_org && <FirmIcon id={d.my_org.id} name={d.my_org.name} sm />}{d.my_org?.name}'s requests</b>}
    <span className="rqprog">{scoped.length ? <><StatusMix rows={scoped} w={120} />{done} of {scoped.length} completed{counts.overdue > 0 && <> · <button className="rqod" onClick={() => setStatus(status === "overdue" ? "all" : "overdue")}>{counts.overdue} overdue</button></>}</> : null}</span>
    <span className="grow" />
    {manage && <button className="btn" onClick={() => setDialog({ kind: "import" })}><I n="upload" />Import</button>}
    {scoped.length > 0 && <button className="btn" onClick={() => act(() => download(exportPath, "Requests.xlsx"))}><I n="download" />Export</button>}
    {canAdd && <button className="btn dark" onClick={() => setDialog({ kind: "new" })}><I n="plus" />New request</button>}
  </div>;

  if (!all.length) return <div className="rq">
    {head}
    <div className="rqempty">
      <b>No requests yet</b>
      {canAdd && <div className="rqea">
        {manage && <button className="btn" onClick={() => setDialog({ kind: "import" })}><I n="upload" />Import a list</button>}
        <button className="btn" onClick={() => setDialog({ kind: "new" })}><I n="plus" />New request</button>
        {manage && <button className="dlink" onClick={() => act(downloadTemplate)}>Download the template</button>}</div>}
    </div>
    {dialogs()}
  </div>;

  const sh = (k: string, label: string) => { const on = sort[0] === k;
    return <button className={"sh " + (on ? "on" : "")} onClick={() => setSort(on ? [k, -sort[1]] : [k, k === "updated" || k === "files" ? -1 : 1])} aria-sort={on ? (sort[1] > 0 ? "ascending" : "descending") : undefined}>
      {label}<span className="sarr"><I n={(on ? sort[1] > 0 : !(k === "updated" || k === "files")) ? "up" : "down"} s /></span></button>; };
  const cols = staff ? 7 + (manage ? 1 : 0) : 6;
  const chosen = all.filter(q => checked.has(q.id));

  const row = (q: any) => {
    const od = isOverdue(q), unshared = staff ? q.files.filter((f: any) => f.reach === 0).length : 0;
    return <tr key={q.id} data-id={q.id} className={"row" + (cur === q.id ? " sel" : "") + (checked.has(q.id) ? " ckd" : "") + (isDone(q) ? " done" : "")}
      onClick={e => { if ((e.target as HTMLElement).closest("button,input,.menu")) return; setCur(q.id); openQ(q.id); }}>
      {manage && <td className="ckc" onClick={e => e.stopPropagation()}><Check on={checked.has(q.id)} label={`Select ${q.number}`} onChange={on => toggle(q.id, on)} /></td>}
      <td className="c-no">{q.number}</td>
      <td className="c-rq"><span className="rqt1">
        <span className={"nm" + (q.unread ? " unread" : "")} title={q.title}>{q.title}</span>
        <span className="rqtags">{q.priority === "high" && <span className="rqtag hi">High</span>}{q.mandatory && <span className="rqtag">Mandatory</span>}
          {q.comments > 0 && <span className={"rqtag cm" + (q.unread ? " unread" : "")} title={q.unread ? "New messages" : plural(q.comments, "message")}><I n="msg" s />{q.comments}</span>}</span>
        {!staff && q.status === "submitted" && <span className="racts"><button className="qb2" onClick={() => act(() => api.post(`/dd-requests/${q.id}/respond`, { accept: true }), `${q.number} accepted.`).then(x => x && reload())}>Accept</button></span>}
      </span></td>
      <td className="c-st">{manage
        ? <MenuButton className={"cellbtn st-" + q.status} label={`Status of ${q.number}`} items={statusItems([q.id], q.status)}><StatusIcon s={q.status} />{STATUS[q.status]}{q.reopened > 0 && q.status === "open" && <small>Reopened</small>}</MenuButton>
        : <span className={"rqst st-" + q.status}><StatusIcon s={q.status} />{STATUS[q.status]}</span>}</td>
      {staff && <td className="c-ow">{manage
        ? <MenuButton className={"cellbtn" + (q.owner ? "" : " none")} label={`Owner of ${q.number}`} items={ownerItems([q.id], q.owner_id)}>{q.owner && <Avatar name={q.owner} sm i={teamIdx(q.owner_id)} />}{q.owner || "No owner"}</MenuButton>
        : <span className={"rqown" + (q.owner ? "" : " faint")}>{q.owner && <Avatar name={q.owner} sm i={teamIdx(q.owner_id)} />}{q.owner || "No owner"}</span>}</td>}
      <td className={"c-due" + (od ? " od" : "")} title={od ? `Overdue since ${dueLong(q.due_on)}` : q.due_on ? dueLong(q.due_on) : undefined}>
        {manage ? <DueCell value={q.due_on} label={`Due date of ${q.number}`} overdue={od} onPick={v => patch([q.id], { due_on: v })} /> : dueText(q.due_on)}</td>
      <td className="c-fl">{q.files.length > 0 && <span className="rqfc" title={unshared ? `${plural(unshared, "file")} not shared with ${q.org} yet` : plural(q.files.length, "file")}>
        <I n="pdf" s />{q.files.length}{unshared > 0 && <span className="rqwarn"><I n="eyeoff" s /></span>}</span>}</td>
      <td className="c-up" title={fmtFull(q.updated_at)}>{when(q.updated_at)}</td>
    </tr>;
  };

  const table = <table className={"ft rqt" + (checked.size ? " picking" : "") + (staff ? "" : " out") + (manage ? "" : " ro")}>
    <colgroup>{manage && <col className="w-ck" />}<col className="w-no" /><col /><col className="w-st" />{staff && <col className="w-ow" />}<col className="w-due" /><col className="w-fl" /><col className="w-up" /></colgroup>
    <thead className={checked.size ? "hid" : ""}><tr>
      {manage && <th className="ckc"><Check on={allOn} some={someOn} label="Select all" onChange={pickAll} /></th>}
      <th className="c-no">{sh("no", "No.")}</th><th className="c-rq">{sh("title", "Request")}</th><th className="c-st">{sh("status", "Status")}</th>
      {staff && <th className="c-ow">{sh("owner", "Owner")}</th>}<th className="c-due">{sh("due", "Due")}</th><th className="c-fl">{sh("files", "Files")}</th><th className="c-up">{sh("updated", "Updated")}</th>
    </tr></thead>
    {visibleGroups.map((g, k) => { const closed = shut.has(g.key), firstOfOrg = bidder === "all" && staff && (k === 0 || visibleGroups[k - 1].orgId !== g.orgId);
      const orgRows = firstOfOrg ? scoped.filter(q => q.org_id === g.orgId) : [];
      return <tbody key={g.key}>
        {firstOfOrg && <tr className="rqorg"><td colSpan={cols}><span className="rqorgi"><FirmIcon id={g.orgId} name={g.org} /><b>{g.org}</b>
          <span>{orgRows.filter(isDone).length} of {orgRows.length} completed</span><StatusMix rows={orgRows} w={96} />
          {orgRows.some(isOverdue) && <span className="od">{orgRows.filter(isOverdue).length} overdue</span>}</span></td></tr>}
        <tr className={"rqgrp" + (closed ? " shut" : "")}><td colSpan={cols}>
          <button className="rqgh" aria-expanded={!closed} onClick={() => setShut(s => { const n = new Set(s); closed ? n.delete(g.key) : n.add(g.key); return n; })}>
            <span className="tchev"><I n="chev" s /></span><span className="rqgn">{g.no}</span><b className="ell">{g.name}</b>
            <span className="rqgc">{g.done} of {g.total}</span><StatusMix rows={g.every} w={56} />
            {filtered && g.rows.length !== g.total && <span className="faint rqgm">{g.rows.length} shown</span>}
          </button></td></tr>
        {!closed && g.rows.map(row)}
      </tbody>; })}
  </table>;

  const filters = <div className="rqfilt">
    <div className="rqstats" role="tablist" aria-label="Status">
      {[["all", "All"], ...ORDER.map(s => [s, STATUS[s]])].map(([k, l]) => <button key={k} role="tab" aria-selected={status === k} className={status === k ? "on" : ""}
        onClick={() => setStatus(k)}>{k !== "all" && <StatusIcon s={k} />}{l} <span>{counts[k]}</span></button>)}
      {counts.overdue > 0 && <button role="tab" aria-selected={status === "overdue"} className={"od" + (status === "overdue" ? " on" : "")} onClick={() => setStatus(status === "overdue" ? "all" : "overdue")}>Overdue <span>{counts.overdue}</span></button>}
    </div>
    <span className="grow" />
    <label className="find rqfind"><I n="search" s /><input ref={search} value={text} onChange={e => setText(e.target.value)} placeholder="Find a request" aria-label="Find a request"
      onKeyDown={e => { if (e.key === "Escape") { setText(""); (e.target as HTMLInputElement).blur(); } if (e.key === "ArrowDown") { e.preventDefault(); body.current?.focus(); moveTo(order[0]); } }} />
      {text && <button className="rqx" aria-label="Clear" onClick={() => setText("")}><I n="x" s /></button>}</label>
    {staff && <MenuButton className={"btn sm" + (owner ? " on" : "")} label="Owner" items={[{ label: "Anyone", check: !owner, fn: () => setOwner("") }, { label: "Mine", check: owner === "me", fn: () => setOwner("me") },
      { label: "No owner", check: owner === "none", fn: () => setOwner("none") }, "-", ...(d.team || []).map((p: any) => ({ label: p.name, check: owner === p.id, fn: () => setOwner(p.id) }))]}>
      {owner ? owner === "me" ? "Mine" : owner === "none" ? "No owner" : d.team.find((p: any) => p.id === owner)?.name || "Owner" : "Owner"}<I n="down" s /></MenuButton>}
    {sectionsHere.length > 1 && <MenuButton className={"btn sm" + (section ? " on" : "")} label="Section" items={[{ label: "Every section", check: !section, fn: () => setSection("") }, "-",
      ...sectionsHere.map(s => ({ label: s, check: section === s, fn: () => setSection(s) }))]}>{section || "Section"}<I n="down" s /></MenuButton>}
  </div>;

  return <div className="rq">
    {head}
    {filters}
    <div className="rqbodyw">
      {manage && <div className={"selbar" + (checked.size ? " on" : "")} aria-hidden={!checked.size}>
        <span className="ckc"><Check on={allOn} some={someOn} label="Select all" onChange={pickAll} /></span>
        <b className="nw">{checked.size} selected</b>
        <MenuButton className="qb2" label="Status" items={statusItems([...checked])}>Status<I n="down" s /></MenuButton>
        <MenuButton className="qb2" label="Owner" items={ownerItems([...checked])}>Owner<I n="down" s /></MenuButton>
        <button className="qb2" onClick={() => setDialog({ kind: "due", ids: [...checked] })}>Due date</button>
        <MenuButton className="qb2" label="Priority" items={Object.entries(PRIORITY).map(([k, l]) => ({ label: l, fn: () => patch([...checked], { priority: k }, `${plural(checked.size, "request")} set to ${l}.`) }))}>Priority<I n="down" s /></MenuButton>
        <button className="qb2 d" onClick={() => setDialog({ kind: "remove", ids: [...checked] })}>Delete</button>
        <span className="grow" /><button className="qb2" onClick={() => setChecked(new Set())}>Clear</button>
      </div>}
      <div ref={body} className="rqbody" tabIndex={0} onKeyDown={keys} aria-label="Requests">
        {shown.length ? table : <div className="rqnone"><b>No requests match</b><button className="dlink" onClick={clearFilters}>Clear filters</button></div>}
      </div>
    </div>
    {side && createPortal(<div className="dpane">{curQ && <RequestPanel key={curQ.id} q={curQ} room={r} list={d} manage={manage} staff={staff} meId={meId}
      onClose={closePanel} reload={reload} patch={patch} statusItems={statusItems} ownerItems={ownerItems} openFile={openFile} setDialog={setDialog} firmName={firmName} />}</div>, side)}
    {dialogs()}
  </div>;

  // ---- the phone (design/figma/PHONE_SPEC.md 8): a scope line that pushes the bidder list, Open / Overdue / All
  // and one Filter, cards grouped by section, a request as a pushed page tied to the route.
  function phoneView() {
    const pass = (q: any, s = seg) => (s === "all" || (s === "overdue" ? isOverdue(q) : !isDone(q))) && (!stats.length || stats.includes(q.status)) && (!odOnly || isOverdue(q))
      && (!owner || (owner === "none" ? !q.owner_id : owner === "me" ? q.owner_id === meId : q.owner_id === owner)) && (!section || q.section === section);
    const pShown = scoped.filter(q => pass(q)).sort((a, b) => a.section_no - b.section_no || numKey(a.number).localeCompare(numKey(b.number)) || a.org.localeCompare(b.org));
    const segN = { open: scoped.filter(q => !isDone(q)).length, overdue: counts.overdue, all: scoped.length };
    const nf = (stats.length ? 1 : 0) + (owner ? 1 : 0) + (section ? 1 : 0) + (odOnly ? 1 : 0);
    const reset = () => { setStats([]); setOwner(""); setSection(""); setOdOnly(false); };
    // groups by section, across bidders
    const secs: { name: string; rows: any[]; every: any[] }[] = [];
    for (const q of pShown) { let g = secs.find(x => x.name === q.section); if (!g) secs.push(g = { name: q.section, rows: [], every: scoped.filter(x => x.section === q.section) }); g.rows.push(q); }
    const showOrg = staff && bidder === "all";
    const card = (q: any) => { const od = isOverdue(q);
      return <button key={q.id} className={"rqc" + (isDone(q) ? " done" : "")} onClick={() => openQ(q.id)}>
        <span className="rqc-1"><span className="rqc-n ell">{q.unread && <span className="tkud" aria-label="New messages" />}{q.number}{showOrg && <> · <I n="building" s />{q.org}</>}</span>
          {q.due_on && !isDone(q) && <span className={"rqc-d" + (od ? " od" : "")}>{od ? `Overdue · ${dueText(q.due_on)}` : `Due ${dueText(q.due_on)}`}</span>}</span>
        <span className="rqc-t">{q.title}</span>
        <span className="rqc-s"><StatusIcon s={q.status} /><b>{STATUS[q.status]}</b><span className="ell">· {q.section}</span></span>
        <span className="rqc-o">{q.owner ? <><Avatar name={q.owner} sm i={teamIdx(q.owner_id)} /><span className="ell">{q.owner}</span></> : <span className="ell faint">{staff ? "No owner" : ""}</span>}
          <span className="rqc-f"><I n="copy" s />{q.files.length ? plural(q.files.length, "file") : "No files"}</span></span>
      </button>; };
    const curQ = focus ? byId.get(focus) : null;
    const moreItems: MenuItem[] = [manage && { label: "Import a list", icon: "upload", fn: () => setDialog({ kind: "import" }) },
      manage && { label: "Download the template", icon: "download", fn: () => act(downloadTemplate) },
      scoped.length > 0 && { label: staff && bidder !== "all" ? `Export ${bidderLabel}` : "Export to Excel", icon: "download", fn: () => act(() => download(exportPath, "Requests.xlsx")) }];
    const firmRow = (rows: any[]) => `${rows.filter(isDone).length} of ${rows.length} done${rows.some(isOverdue) ? ` · ${rows.filter(isOverdue).length} overdue` : ""}`;
    return <div ref={anchor} className="rqp">
      <NavSlot at={nav}>
        {canAdd && <button className="nb" aria-label="New request" onClick={() => setDialog({ kind: "new" })}><I n="plus" /></button>}
        {moreItems.some(Boolean) && <MenuButton className="nb" label="Request list actions" items={moreItems}><I n="more" /></MenuButton>}
      </NavSlot>
      {all.length > 0 && <>
        {staff ? <button className="rqp-scope" onClick={() => setPicking(true)}><span className="ell">{bidderLabel} · {done} of {scoped.length} done</span><I n="down" s /></button>
          : <div className="rqp-scope"><span className="ell">{d.my_org?.name || "Your firm"} · {done} of {scoped.length} done</span></div>}
        <div className="rqp-sr"><Segmented<"open" | "overdue" | "all"> label="Show" value={seg} onPick={setSeg} options={[["open", "Open", segN.open], ["overdue", "Overdue", segN.overdue], ["all", "All", segN.all]]} />
          <FilterButton count={nf} onClick={() => setFiltering(true)} /></div>
      </>}
      {!all.length ? <div className="pempty"><b>No requests yet</b>{canAdd ? (manage ? "Add one with +, or import a list from the ⋯ menu." : "Add one with +.") : "Requests from your firm and Surge's answers appear here."}</div>
        : !pShown.length ? <div className="pempty"><b>{nf ? "No requests match" : seg === "overdue" ? "Nothing is overdue" : seg === "open" ? "Everything here is done" : "No requests"}</b>
          {nf > 0 && <button className="link" onClick={reset}>Clear filters</button>}</div>
        : secs.map(g => <section key={g.name} className="rqp-sec">
            <h3 className="rqp-gh"><span className="rqp-gi"><I n="folder" s /></span><b className="ell">{g.name}</b><span>{g.every.filter(isDone).length} of {g.every.length}</span></h3>
            {g.rows.map(card)}
          </section>)}
      {picking && <TalkPage layer leaveRef={leaveBid} title="Bidder" back="Requests" onBack={() => setPicking(false)} className="rqbidp">
        <ListGroup>
          <ListRow title="All bidders" sub={firmRow(all)} check={bidder === "all"} onClick={() => { setBidder("all"); leaveBid.current?.(); }} />
          {firms.map(f => <ListRow key={f.id} title={f.name} sub={firmRow(all.filter(q => q.org_id === f.id))} check={bidder === f.id} onClick={() => { setBidder(f.id); leaveBid.current?.(); }} />)}
        </ListGroup></TalkPage>}
      {filtering && <Sheet title="Filter" className="rqfs" onClose={() => setFiltering(false)} dirty={false} cancel={false}
        left={<button className="shbtn" onClick={reset} disabled={!nf}>Reset</button>} right={<SheetButton primary>Done</SheetButton>}>
        <ListGroup head="Status">{ORDER.filter(k => counts[k] > 0 || stats.includes(k)).map(k =>
          <ListRow key={k} title={`${STATUS[k]} · ${counts[k]}`} check={stats.includes(k)} onClick={() => setStats(s => s.includes(k) ? s.filter(x => x !== k) : [...s, k])} />)}</ListGroup>
        <ListGroup>
          {staff && firms.length > 1 && <PickerRow label="Bidder" value={bidder} sheetTitle="Bidder" onPick={setBidder} options={[["all", "All bidders"], ...firms.map(f => [f.id, f.name] as [string, string])]} />}
          {staff && <PickerRow label="Owner" value={owner || "any"} sheetTitle="Owner" onPick={v => setOwner(v === "any" ? "" : v)}
            options={[["any", "Anyone"], ["me", "Mine"], ["none", "No owner"], ...(d.team || []).filter((p: any) => p.id !== meId).map((p: any) => [p.id, p.name] as [string, string])]} />}
          {sectionsHere.length > 1 && <PickerRow label="Section" value={section || "any"} sheetTitle="Section" onPick={v => setSection(v === "any" ? "" : v)}
            options={[["any", "All sections"], ...sectionsHere.map(x => [x, x] as [string, string])]} />}
          <button className="lrow rqsw" role="switch" aria-checked={odOnly} onClick={() => setOdOnly(!odOnly)}><span className="lrt"><span className="lrtt">Overdue only</span></span><span className={"tksw" + (odOnly ? " on" : "")} aria-hidden="true"><i /></span></button>
        </ListGroup>
        <ShowButton n={pShown.length} />
      </Sheet>}
      {focus && (curQ ? <PhoneRequest key={curQ.id} q={curQ} room={r} list={d} manage={manage} staff={staff} meId={meId} reload={reload} patch={patch}
          statusItems={statusItems} ownerItems={ownerItems} openFile={openFile} setDialog={setDialog} onBack={() => goBack(`room/${rid}/requests`)} />
        : <TalkPage title="Request" back="Requests" onBack={() => goBack(`room/${rid}/requests`)}><div className="pempty"><b>This request is not available</b>It may have been deleted, or it is on another firm's list.</div></TalkPage>)}
      {dialogs()}
    </div>;
  }

  function dialogs() {
    const close = () => setDialog(null);
    return <>
      {dialog?.kind === "new" && <NewRequest room={r} list={d} staff={staff} bidder={bidder !== "all" ? bidder : firms.length === 1 ? firms[0].id : ""} onClose={close}
        onDone={(id: string) => { close(); reload(); openQ(id); }} />}
      {dialog?.kind === "import" && <ImportList room={r} firms={firms} bidder={bidder !== "all" ? bidder : firms.length === 1 ? firms[0].id : ""} onClose={close}
        onDone={(org: string) => { close(); reload(); setBidder(org); }} />}
      {dialog?.kind === "na" && <NaDialog n={dialog.ids.length} onClose={close} onSave={async reason => { if (await patch(dialog.ids, { status: "na", na_reason: reason }, dialog.ids.length > 1 ? `${plural(dialog.ids.length, "request")} marked Not applicable.` : "Marked Not applicable.")) close(); }} />}
      {dialog?.kind === "due" && <DueDialog n={dialog.ids.length} onClose={close} onSave={async v => { if (await patch(dialog.ids, { due_on: v }, v ? `Due ${dueText(v)}.` : "Due date cleared.")) close(); }} />}
      {dialog?.kind === "remove" && <Modal title={dialog.ids.length === 1 ? `Delete request ${byId.get(dialog.ids[0])?.number}?` : `Delete ${plural(dialog.ids.length, "request")}?`} onClose={close}
        footer={<><span className="grow" /><button className="btn" onClick={close}>Cancel</button><button className="btn danger" autoFocus onClick={async () => {
          const ids = dialog.ids; close(); let n = 0;
          for (const id of ids) if (await act(() => api.del(`/dd-requests/${id}`))) n++;
          if (n) toast(n === 1 ? "Request deleted." : `${plural(n, "request")} deleted.`);
          setChecked(new Set()); if (cur && ids.includes(cur)) closePanel(); reload(); }}>Delete</button></>}>
        <div>The bidder no longer sees {dialog.ids.length === 1 ? "it" : "them"}. Numbers are not reused, and the activity log keeps the record.</div></Modal>}
      {dialog?.kind === "link" && <LinkFiles room={r} q={byId.get(dialog.id)} onClose={close} onDone={() => { close(); reload(); }} />}
      {dialog?.kind === "upload" && <UploadInto room={r} q={byId.get(dialog.id)} onClose={close} onDone={() => { close(); setTimeout(reload, 600); }} />}
      {dialog?.kind === "same" && <SameAs q={byId.get(dialog.id)} all={all} onClose={close} onDone={() => { close(); reload(); }} />}
    </>;
  }
}

// ---------------------------------------------------------------- cells
/** A due date in the table: the day as text, a date field when clicked. Red only when overdue. */
function DueCell({ value, label, overdue, onPick }: { value: string | null; label: string; overdue: boolean; onPick: (v: string | null) => void }) {
  const [edit, setEdit] = useState(false);
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => { if (edit) { ref.current?.focus(); try { ref.current?.showPicker?.(); } catch { /* not every browser */ } } }, [edit]);
  if (!edit) return <button className={"cellbtn" + (value ? "" : " none") + (overdue ? " od" : "")} aria-label={label} onClick={() => setEdit(true)}>{value ? dueText(value) : "Set date"}</button>;
  return <input ref={ref} type="date" className="cell date" aria-label={label} defaultValue={value || ""}
    onKeyDown={e => { if (e.key === "Escape") { e.stopPropagation(); setEdit(false); } if (e.key === "Enter") (e.target as HTMLInputElement).blur(); }}
    onBlur={e => { setEdit(false); const v = e.target.value || null; if (v !== value) onPick(v); }} />;
}

/** Text that turns into a field when clicked (staff who manage requests). Enter or leaving saves; Esc puts it back. */
function EditText({ value, multi, placeholder, label, disabled, onSave, className }: { value: string; multi?: boolean; placeholder?: string; label: string; disabled?: boolean; onSave: (v: string) => void; className?: string }) {
  const [edit, setEdit] = useState(false), [v, setV] = useState(value);
  const ref = useRef<any>(null);
  useEffect(() => { if (!edit) setV(value); }, [value, edit]);
  useLayoutEffect(() => { const el = ref.current; if (edit && el) { el.focus(); if (multi) { el.style.height = "auto"; el.style.height = Math.min(el.scrollHeight, 320) + "px"; } } }, [edit, v, multi]);
  if (disabled || !edit) return <div className={"etx " + (className || "") + (disabled ? "" : " can") + (value ? "" : " empty")} role={disabled ? undefined : "button"} tabIndex={disabled ? undefined : 0}
    aria-label={disabled ? undefined : `Edit ${label}`} onClick={() => !disabled && setEdit(true)} onKeyDown={e => { if (!disabled && e.key === "Enter") { e.preventDefault(); setEdit(true); } }}>{value || placeholder}</div>;
  const done = (save: boolean) => { setEdit(false); if (save && v.trim() !== value.trim()) onSave(v.trim()); else setV(value); };
  const p = { ref, value: v, "aria-label": label, className: "inp etin " + (className || ""), onChange: (e: any) => setV(e.target.value), onBlur: () => done(true),
    onKeyDown: (e: any) => { if (e.key === "Escape") { e.stopPropagation(); done(false); } else if (e.key === "Enter" && (!multi || e.metaKey || e.ctrlKey)) { e.preventDefault(); done(true); } } };
  return multi ? <textarea rows={3} {...p} /> : <input {...p} />;
}

// ---------------------------------------------------------------- the details panel
function RequestPanel({ q, room, list, manage, staff, meId, onClose, reload, patch, statusItems, ownerItems, openFile, setDialog, firmName }: any) {
  const D = useLoad<any>(() => api.get(`/dd-requests/${q.id}`), [q.id, q.updated_at, q.comments, q.files.length], `/dd-requests/${q.id}`);
  const act = useAct(), toast = useToast();
  const det = D.data;
  const [reopen, setReopen] = useState(false);
  const teamIdx = (id: string) => (list.team || []).findIndex((p: any) => p.id === id);
  useEffect(() => { if (q.unread) api.post(`/dd-requests/${q.id}/read`).then(() => reload()).catch(() => {}); }, [q.id]);   // eslint-disable-line
  const od = isOverdue(q), unshared = staff ? q.files.filter((f: any) => f.reach === 0) : [];
  const fact = (k: string, v: React.ReactNode) => <div className="dfact"><span>{k}</span><span>{v}</span></div>;
  const sectionList = (list.sections || []).filter((s: any) => s.org_id === q.org_id).map((s: any) => s.name);
  const set = (body: any, ok?: string) => patch([q.id], body, ok);
  const unlink = async (f: any) => { if (await act(() => api.del(`/dd-requests/${q.id}/files/${f.id}`))) { toast(`${f.name} unlinked from ${q.number}.`); reload(); } };
  const respond = async (accept: boolean, note?: string) => {
    if (await act(() => api.post(`/dd-requests/${q.id}/respond`, { accept, note: note || null }), accept ? `${q.number} accepted.` : `${q.number} reopened. Surge has been told.`)) { setReopen(false); reload(); D.reload(); }
  };

  return <div className="dp rqp">
    <div className="dtitle"><span className="rqpn">{q.number}</span>
      <h3><EditText value={q.title} label="Request" disabled={!manage} onSave={v => v && set({ title: v })} /></h3>
      <button className="btn ic ghost sm" aria-label="Close details" title="Close (Esc)" onClick={onClose}><I n="x" /></button></div>
    <div className="rqpsub">{staff && <><FirmIcon id={q.org_id} name={q.org} sm /><b>{q.org}</b> · </>}{q.section}{q.subsection ? ` › ${q.subsection}` : ""}{q.ref ? <span className="faint"> · Their ref {q.ref}</span> : null}</div>

    {/* the status, and what to do next */}
    {!staff && q.status === "submitted" ? <div className="rqnext">
      <div><b>Surge has answered this.</b> Check the files, then accept it or reopen it with a note.</div>
      {reopen ? <ReplyBox placeholder="What is still missing?" cta="Reopen" autoFocus onSend={note => respond(false, note)} onCancel={() => setReopen(false)} />
        : <div className="dacts"><button className="btn sm dark" onClick={() => respond(true)}><I n="check" s />Accept</button><button className="btn sm" onClick={() => setReopen(true)}>Reopen</button></div>}
    </div> : null}
    {q.status === "na" && q.na_reason && <div className="note">Not applicable: {q.na_reason}</div>}

    <div className="dfacts">
      {fact("Status", manage ? <MenuButton className={"cellbtn st-" + q.status} label="Status" items={statusItems([q.id], q.status)}><StatusIcon s={q.status} />{STATUS[q.status]}<I n="down" s /></MenuButton>
        : <span className={"rqst st-" + q.status}><StatusIcon s={q.status} />{STATUS[q.status]}</span>)}
      {staff && fact("Owner", manage ? <MenuButton className={"cellbtn" + (q.owner ? "" : " none")} label="Owner" items={ownerItems([q.id], q.owner_id)}>{q.owner && <Avatar name={q.owner} sm i={teamIdx(q.owner_id)} />}{q.owner || "No owner"}<I n="down" s /></MenuButton> : q.owner || "No owner")}
      {fact("Due", manage ? <DueCell value={q.due_on} label="Due date" overdue={od} onPick={v => set({ due_on: v })} /> : q.due_on ? <span className={od ? "od" : ""}>{dueLong(q.due_on)}{od ? ", overdue" : ""}</span> : <span className="faint">No date</span>)}
      {fact("Priority", manage ? <MenuButton className="cellbtn" label="Priority" items={Object.entries(PRIORITY).map(([k, l]) => ({ label: l, check: q.priority === k, fn: () => q.priority !== k && set({ priority: k }) }))}>{PRIORITY[q.priority]}<I n="down" s /></MenuButton> : PRIORITY[q.priority])}
      {fact("Mandatory", manage ? <label className="rqck"><input type="checkbox" className="ck" checked={q.mandatory} onChange={e => set({ mandatory: e.target.checked })} />{q.mandatory ? "Yes" : "No"}</label> : q.mandatory ? "Yes" : "No")}
      {manage && fact("Section", <SectionField value={q.section} options={sectionList} onSave={v => set({ section: v }, `Moved to ${v}. The request has a new number.`)} />)}
      {manage && fact("Subsection", <EditText value={q.subsection || ""} placeholder="None" label="Subsection" onSave={v => set({ subsection: v || null })} />)}
      {fact("Added", <>{fmtDate(q.created_at)}{q.created_by_name ? ` by ${q.created_by_name}` : ""}{q.source === "import" ? ", imported" : ""}</>)}
      {q.submitted_at && fact("Answered", fmtDate(q.submitted_at))}
      {q.completed_at && fact("Completed", fmtDate(q.completed_at))}
      {q.reopened > 0 && fact("Reopened", plural(q.reopened, "time"))}
    </div>

    {(manage || q.detail) && <div className="dsec"><div className="dsh"><b>Description</b></div>
      <EditText value={q.detail || ""} multi placeholder="Add a description" label="Description" disabled={!manage} className="rqdesc" onSave={v => set({ detail: v || null })} /></div>}

    <div className="dsec"><div className="dsh"><b>Files</b>{manage && <span className="rqlinks"><button className="dlink" onClick={() => setDialog({ kind: "link", id: q.id })}>Link files</button>
      <button className="dlink" onClick={() => setDialog({ kind: "upload", id: q.id })}>Upload</button></span>}</div>
      {q.files.length ? <div className="rqfiles">{q.files.map((f: any) => <div key={f.id} className="rqfile">
        <button className="rqfo" onClick={() => openFile(f.id, f.name)} title={f.name}><TypeIcon kind={f.kind} name={f.name} /><MidName name={f.name} /></button>
        {staff && f.reach === 0 && <span className="rqns" title={`Nobody at ${q.org} can open this file yet. Linking a file never shares it.`}>Not shared</span>}
        {manage && <button className="ract" aria-label={`Unlink ${f.name}`} title="Unlink" onClick={() => unlink(f)}><I n="x" s /></button>}</div>)}</div>
        : <div className="faint">{manage ? "Link files from the room, or upload new ones." : "No files yet."}</div>}
      {unshared.length > 0 && <div className="rqwarnl"><I n="eyeoff" s />{unshared.length === 1 ? "1 file" : `${unshared.length} files`} not shared with {q.org} yet</div>}
    </div>

    {staff && <div className="dsec"><div className="dsh"><b>Same as</b>{manage && <button className="dlink" onClick={() => setDialog({ kind: "same", id: q.id })}>{q.same_as?.length ? "Add" : "Link"}</button>}</div>
      {q.same_as?.length ? q.same_as.map((t: any) => <div key={t.id} className="rqtwin"><span>{t.org} {t.number}</span><span className="faint">{STATUS[t.status]}</span>
        {manage && <button className="ract" aria-label="Unlink" title="Not the same" onClick={() => act(() => api.del(`/dd-requests/${t.id}/same-as`)).then(x => x && reload())}><I n="x" s /></button>}</div>)
        : <div className="faint">Other bidders asking for the same thing. Only Surge sees this.</div>}</div>}

    <div className="dsec"><div className="dsh"><b>Conversation</b></div>
      {staff && <div className="faint rqhint">{q.org} sees every message not marked Surge only.</div>}
      {det ? det.thread.length ? <Messages t={{ comments: det.thread }} tail={12} /> : null : <Skel kind="line" n={2} />}
      {(manage || !staff) && <ReplyBox staff={staff} placeholder={staff ? `Write to ${q.org}` : "Write to Surge"} cta="Send"
        onSend={async (body, internal) => !!(await act(() => api.post(`/dd-requests/${q.id}/comments`, { body, internal }))) && (D.reload(), reload(), true)} />}
    </div>

    {staff && det?.history?.length > 0 && <div className="dsec"><div className="dsh"><b>History</b></div>
      <div className="rqhist">{det.history.slice(0, 20).map((a: any) => { const [, text] = describe(a, room);
        return <div key={a.id}><span>{text}</span><small className="faint" title={fmtFull(a.at)}>{a.actor || "System"}, {when(a.at)}</small></div>; })}</div></div>}
  </div>;
}

/** The filter sheet's main button: how many requests the filters leave, and closing the sheet. */
function ShowButton({ n }: { n: number }) {
  const { dismiss } = useSheet();
  return <div className="rqshow"><button className="btn dark" onClick={() => dismiss()}>{n === 1 ? "Show 1 request" : `Show ${n} requests`}</button></div>;
}

/** A request on a phone, pushed over the list (Jira and GitHub issue pages, PHONE_SPEC.md 8): where it sits, the title,
 *  its status and who asked; the facts as rows that open pickers; the files; the conversation as one row that pushes
 *  the messages; the composer at the foot. Everything else is behind the ⋯. */
function PhoneRequest({ q, room, list, manage, staff, meId, reload, patch, statusItems, ownerItems, openFile, setDialog, onBack }: any) {
  const D = useLoad<any>(() => api.get(`/dd-requests/${q.id}`), [q.id, q.updated_at, q.comments, q.files.length], `/dd-requests/${q.id}`);
  const act = useAct(), toast = useToast();
  const det = D.data;
  const [note, setNote] = useState(false), [draft, setDraft] = useState("");
  const [sheet, setSheet] = useState<null | "attach" | "reopen" | "owner" | "priority">(null), [why, setWhy] = useState(""), [conv, setConv] = useState(false);
  const due = useRef<HTMLInputElement>(null);
  const teamIdx = (id: string) => (list.team || []).findIndex((p: any) => p.id === id);
  useEffect(() => { if (q.unread) api.post(`/dd-requests/${q.id}/read`).then(() => reload()).catch(() => {}); }, [q.id]);   // eslint-disable-line
  const od = isOverdue(q);
  const set = (body: any, ok?: string) => patch([q.id], body, ok);
  const close = () => setSheet(null);
  const respond = async (accept: boolean, text?: string) =>
    !!(await act(() => api.post(`/dd-requests/${q.id}/respond`, { accept, note: text || null }), accept ? `${q.number} accepted.` : `${q.number} reopened. Surge has been told.`)) && (reload(), D.reload(), true);
  const unlink = async (f: any) => { if (await act(() => api.del(`/dd-requests/${q.id}/files/${f.id}`))) { toast(`${f.name} unlinked from ${q.number}.`); reload(); } };
  const pickDue = () => { const el = due.current; if (!el) return; try { el.showPicker(); } catch { el.focus(); el.click(); } };
  const more: MenuItem[] = manage ? [
    !isDone(q) && { label: "Mark completed", icon: "check", fn: () => set({ status: "completed" }, `${q.number} completed.`) },
    { label: "Change due date", icon: "clock", fn: pickDue },
    { label: "Reassign", icon: "userplus", fn: () => setSheet("owner") },
    { label: `Priority: ${PRIORITY[q.priority]}`, icon: "alert", fn: () => setSheet("priority") },
    { label: q.mandatory ? "Not mandatory" : "Mark as mandatory", icon: "checklist", fn: () => set({ mandatory: !q.mandatory }) },
    { label: q.same_as?.length ? "Same as another request" : "Same as another bidder's request", icon: "compare", fn: () => setDialog({ kind: "same", id: q.id }) },
    "-", { label: "Delete", icon: "trash", danger: true, fn: () => setDialog({ kind: "remove", ids: [q.id] }) }] : [];
  const thread: any[] = det?.thread || [], last = thread[thread.length - 1];
  const canWrite = manage || !staff;
  const send = async (body: string) => { const ok = !!(await act(() => api.post(`/dd-requests/${q.id}/comments`, { body, internal: staff && note }))); if (ok) { D.reload(); reload(); } return ok; };
  const composer = canWrite && <TalkComposer value={draft} onChange={setDraft} placeholder={staff ? `Reply to ${q.org}` : "Reply to Surge"} onSend={send}
    note={staff && note} onNote={staff ? setNote : undefined} audience={staff ? `To ${q.org}` : undefined} onAttach={manage ? () => setSheet("attach") : undefined} />;
  const answered = !staff && q.status === "submitted" && <div className="tkbar"><span>Surge has answered this. Check the files, then accept it or reopen it.</span>
    <button className="btn" onClick={() => setSheet("reopen")}>Reopen</button><button className="btn dark" onClick={() => respond(true)}>Accept</button></div>;
  const asked = [q.created_by_name ? `Asked by ${q.created_by_name}, ${dueText(isoDay(q.created_at))}` : `Added ${dueText(isoDay(q.created_at))}`, q.source === "import" && "imported",
    q.reopened > 0 && `reopened ${plural(q.reopened, "time")}`, q.ref && `their ref ${q.ref}`].filter(Boolean).join(" · ");
  const row = (label: string, value: ReactNode, icon: string, items?: MenuItem[], title?: string) => items
    ? <MenuButton className="lrow rqpk" label={label} sheetTitle={title || label} items={items}><span className="lrt"><span className="lrtt">{label}</span></span><span className="lrv">{value}</span><span className="lrch"><I n={icon} /></span></MenuButton>
    : <ListRow title={label} value={value} />;
  const ownerV = q.owner ? (q.owner_id === meId ? "You" : q.owner) : "No owner";
  return <TalkPage title={`Request ${q.number}`} back="Requests" onBack={onBack} className="rqpage" footer={answered || composer ? <>{answered}{composer}</> : undefined}
    actions={more.length ? <MenuButton className="nb" label="Request actions" sheetTitle={`${q.number} ${q.title}`} items={more}><I n="more" /></MenuButton> : undefined}>
    <div className="rqp-h">
      <div className="rqp-meta ell">{q.number} · {q.section}{q.subsection ? ` › ${q.subsection}` : ""}{staff && ` · ${q.org}`}</div>
      <h2><EditText value={q.title} label="Request" disabled={!manage} onSave={v => v && set({ title: v })} /></h2>
      <div className="rqp-st"><StatusIcon s={q.status} /><span>{STATUS[q.status]}</span>
        {q.due_on && !isDone(q) && <><span>·</span><span className={od ? "od" : ""}>{od ? `Overdue, due ${dueText(q.due_on)}` : `Due ${dueText(q.due_on)}`}</span></>}
        {q.priority === "high" && <><span>·</span><span>High priority</span></>}{q.mandatory && <><span>·</span><span>Mandatory</span></>}</div>
      <div className="rqp-by">{asked}</div>
      {(q.detail || manage) && <EditText value={q.detail || ""} multi placeholder="Add a description" label="Description" disabled={!manage} className="rqp-desc" onSave={v => set({ detail: v || null })} />}
      {q.status === "na" && q.na_reason && <p className="rqp-na">Not applicable: {q.na_reason}</p>}
    </div>
    <ListGroup className="rqpf">
      {row("Status", STATUS[q.status], "updown", manage ? statusItems([q.id], q.status) : undefined, "Status")}
      {staff && row("Owner", ownerV, "chev", manage ? ownerItems([q.id], q.owner_id) : undefined, "Owner at Surge")}
      {manage ? <label className="lrow rqp-due"><span className="lrt"><span className="lrtt">Due</span></span><span className={"lrv" + (od ? " od" : "")}>{q.due_on ? dueText(q.due_on) : "No date"}</span><span className="lrch"><I n="chev" /></span>
        <input ref={due} type="date" aria-label="Due date" value={q.due_on || ""} onChange={e => { const v = e.target.value || null; if (v !== q.due_on) set({ due_on: v }, v ? `Due ${dueText(v)}.` : "Due date cleared."); }} /></label>
        : <ListRow title="Due" value={q.due_on ? <span className={od ? "od" : ""}>{dueText(q.due_on)}</span> : "No date"} />}
      {staff && <ListRow title="Bidder" value={q.org} />}
    </ListGroup>
    <ListGroup head={`Files · ${q.files.length}`} className="rqfl">
      {q.files.map((f: any) => <div key={f.id} className="lrow hasic rqf">
        <button className="rqf-o" onClick={() => openFile(f.id, f.name)}><span className="rqp-fi"><TypeIcon kind={f.kind} name={f.name} /></span>
          <span className="lrt"><span className="lrtt"><MidName name={f.name} /></span>{staff && f.reach === 0 && <span className="lrs">Not shared with {q.org} yet</span>}</span></button>
        {manage && <MenuButton className="nb rqf-m" label={`${f.name} actions`} sheetTitle={f.name} items={[{ label: "Open", icon: "pdf", fn: () => openFile(f.id, f.name) },
          { label: "Unlink from this request", icon: "x", danger: true, fn: () => unlink(f) }]}><I n="dots" /></MenuButton>}
      </div>)}
      {manage ? <button className="lrow rqf-add" onClick={() => setSheet("attach")}><span className="rqf-pl"><I n="plus" /></span><span className="lrt"><span className="lrtt">Attach a file</span></span></button>
        : !q.files.length && <ListRow title={<span className="faint">No files yet</span>} />}
    </ListGroup>
    {q.files.some((f: any) => f.reach === 0) && staff && <p className="rqp-hint">Linking a file never shares it. Share it with {q.org} from Files.</p>}
    <ListGroup head={`Conversation · ${thread.length}`} className="rqcv">
      {!det ? <div className="pagew"><Skel kind="line" n={1} /></div>
        : last ? <ListRow lead={<PersonAv c={last} />} title={last.mine ? "You" : `${last.author || "Surge"}${last.staff ? (staff ? "" : " · Surge") : last.org ? ` · ${last.org}` : ""}`}
            sub={<>{last.internal && <I n="lock" s />}<span className="ell">{last.body}</span></>} chevron onClick={() => setConv(true)} />
          : <ListRow title={<span className="faint">No messages yet</span>} />}
    </ListGroup>
    {staff && q.same_as?.length > 0 && <ListGroup head="Same as">{q.same_as.map((t: any) => <ListRow key={t.id} title={`${t.org} ${t.number}`} value={STATUS[t.status]} />)}</ListGroup>}
    {staff && det?.history?.length > 0 && <div className="rqp-hist"><Disclosure id="rq:phone:history" title="History" summary={plural(det.history.length, "event")}>
      <div className="rqhist">{det.history.slice(0, 20).map((a: any) => { const [, words] = describe(a, room);
        return <div key={a.id}><span>{words}</span><small className="faint">{a.actor || "System"}, {when(a.at)}</small></div>; })}</div></Disclosure></div>}
    {conv && <TalkPage layer title="Conversation" back={q.number} onBack={() => setConv(false)} bottom className="rqconv" footer={answered || composer ? <>{answered}{composer}</> : undefined}>
      {thread.length ? <Bubbles t={{ comments: thread }} staff={staff} /> : <div className="pempty"><b>No messages yet</b></div>}</TalkPage>}
    {sheet === "attach" && <ActionSheet title={`Files for ${q.number}`} onClose={close} items={[
      { label: "Link files from the room", icon: "link", fn: () => setDialog({ kind: "link", id: q.id }) },
      { label: "Upload files", icon: "upload", fn: () => setDialog({ kind: "upload", id: q.id }) }]} />}
    {sheet === "owner" && <ActionSheet title="Owner at Surge" onClose={close} items={ownerItems([q.id], q.owner_id)} />}
    {sheet === "priority" && <ActionSheet title="Priority" onClose={close} items={Object.entries(PRIORITY).map(([k, l]) => ({ label: l, check: q.priority === k, fn: () => { if (q.priority !== k) set({ priority: k }); } }))} />}
    {sheet === "reopen" && <Sheet title="Reopen" onClose={() => { close(); setWhy(""); }} dirty={!!why.trim()}
      primary={{ label: "Reopen", disabled: !why.trim(), onClick: async () => { const ok = await respond(false, why.trim()); if (ok) setWhy(""); return ok; } }}>
      <p className="tkhint">What is still missing? Surge sees this with the request.</p>
      <textarea className="tkta" autoFocus value={why} onChange={e => setWhy(e.target.value)} aria-label="What is still missing" placeholder="The FY2022 accounts are not in the file" /></Sheet>}
  </TalkPage>;
}

function SectionField({ value, options, onSave }: { value: string; options: string[]; onSave: (v: string) => void }) {
  const [edit, setEdit] = useState(false), [v, setV] = useState(value);
  const id = useMemo(() => "sec" + Math.random().toString(36).slice(2), []);
  if (!edit) return <div className="etx can" role="button" tabIndex={0} onClick={() => { setV(value); setEdit(true); }} onKeyDown={e => { if (e.key === "Enter") setEdit(true); }}>{value}</div>;
  const done = () => { setEdit(false); if (v.trim() && v.trim().toLowerCase() !== value.toLowerCase()) onSave(v.trim()); };
  return <><input className="inp etin" autoFocus list={id} value={v} aria-label="Section" onChange={e => setV(e.target.value)} onBlur={done}
    onKeyDown={e => { if (e.key === "Enter") done(); if (e.key === "Escape") { e.stopPropagation(); setEdit(false); } }} />
    <datalist id={id}>{options.map(o => <option key={o} value={o} />)}</datalist></>;
}

/** A message box: grows with the text; Enter sends, Shift+Enter starts a new line. Staff can keep a note to Surge. */
function ReplyBox({ placeholder, cta, staff, autoFocus, onSend, onCancel }: { placeholder: string; cta: string; staff?: boolean; autoFocus?: boolean; onSend: (body: string, internal: boolean) => any; onCancel?: () => void }) {
  const [text, setText] = useState(""), [busy, setBusy] = useState(false), [internal, setInternal] = useState(false);
  const ref = useRef<HTMLTextAreaElement>(null);
  useLayoutEffect(() => { const el = ref.current; if (el) { el.style.height = "auto"; el.style.height = Math.min(el.scrollHeight, 200) + "px"; } }, [text]);
  useEffect(() => { if (autoFocus) ref.current?.focus(); }, [autoFocus]);
  const send = async () => { if (!text.trim() || busy) return; setBusy(true); const ok = await onSend(text.trim(), internal); setBusy(false); if (ok !== false) setText(""); };
  return <div className={"rqreply" + (internal ? " int" : "")}>
    <textarea ref={ref} rows={1} value={text} placeholder={internal ? "A note only Surge sees" : placeholder} aria-label={placeholder} onChange={e => setText(e.target.value)}
      onKeyDown={e => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(); } if (e.key === "Escape" && onCancel) { e.stopPropagation(); onCancel(); } }} />
    <div className="rqra">{staff && <label className="rqck"><input type="checkbox" className="ck" checked={internal} onChange={e => setInternal(e.target.checked)} />Surge only</label>}
      <span className="grow" />{onCancel && <button className="btn sm ghost" onClick={onCancel}>Cancel</button>}
      <button className="btn sm dark" disabled={!text.trim() || busy} onClick={send}>{busy ? <span className="spin" /> : cta}</button></div>
  </div>;
}

// ---------------------------------------------------------------- small dialogs
function NaDialog({ n, onClose, onSave }: { n: number; onClose: () => void; onSave: (reason: string) => void }) {
  const [v, setV] = useState("");
  return <Modal title={n === 1 ? "Not applicable" : `Mark ${plural(n, "request")} not applicable`} onClose={onClose}
    footer={<><span className="grow" /><button className="btn" onClick={onClose}>Cancel</button><button className="btn dark" disabled={!v.trim()} onClick={() => onSave(v.trim())}>Mark not applicable</button></>}>
    <label className="fld"><span>Why it does not apply. The bidder sees this.</span>
      <textarea className="inp ta" rows={3} autoFocus value={v} onChange={e => setV(e.target.value)} maxLength={1000} placeholder="The company has no pension schemes" /></label></Modal>;
}
function DueDialog({ n, onClose, onSave }: { n: number; onClose: () => void; onSave: (v: string | null) => void }) {
  const [v, setV] = useState("");
  return <Modal title={`Due date for ${plural(n, "request")}`} onClose={onClose}
    footer={<><button className="btn ghost" onClick={() => onSave(null)}>Clear date</button><span className="grow" /><button className="btn" onClick={onClose}>Cancel</button><button className="btn dark" disabled={!v} onClick={() => onSave(v)}>Set date</button></>}>
    <label className="fld"><span>Due</span><input type="date" className="inp" autoFocus value={v} onChange={e => setV(e.target.value)} /></label></Modal>;
}

// ---------------------------------------------------------------- new request
function NewRequest({ room, list, staff, bidder, onClose, onDone }: any) {
  const rid = room.room.id, act = useAct();
  const firms: any[] = staff ? list.firms || [] : [];
  const [f, setF] = useState<any>({ org_id: bidder, title: "", detail: "", section: "", subsection: "", priority: "normal", mandatory: false, owner_id: "", due_on: "" });
  const [busy, setBusy] = useState(false);
  const [similar, setSimilar] = useState<any[]>([]);
  const [same, setSame] = useState<any>(null);
  const up = (k: string, v: any) => setF((x: any) => ({ ...x, [k]: v }));
  const secs: string[] = [...new Set<string>([...(list.sections || []).filter((s: any) => !staff || s.org_id === f.org_id).map((s: any) => s.name), ...(list.suggested || [])])];
  useEffect(() => {                         // earlier requests like this one, with what answered them (staff)
    if (!staff || f.title.trim().length < 4) { setSimilar([]); return; }
    const t = setTimeout(() => api.get(`/rooms/${rid}/request-list/similar?q=${encodeURIComponent(f.title.trim())}${f.org_id ? `&org_id=${f.org_id}` : ""}`)
      .then(x => setSimilar(x.similar || [])).catch(() => {}), 250);
    return () => clearTimeout(t);
  }, [f.title, f.org_id]);   // eslint-disable-line
  const ok = f.title.trim() && (!staff || f.org_id);
  const save = async () => {
    if (!ok || busy) return;
    setBusy(true);
    const res = await act(() => api.post(`/rooms/${rid}/request-list`, { ...f, title: f.title.trim(), detail: f.detail.trim() || null, section: f.section.trim() || null,
      subsection: f.subsection.trim() || null, owner_id: f.owner_id || null, due_on: f.due_on || null, org_id: staff ? f.org_id : null }));
    if (res && same) {
      if (same.room_id === rid && same.org !== firms.find(x => x.id === f.org_id)?.name) await act(() => api.post(`/dd-requests/${res.id}/same-as`, { other_id: same.id }));
      if (same.files?.length && same.room_id === rid) await act(() => api.post(`/dd-requests/${res.id}/files`, { file_ids: same.files.map((x: any) => x.id) }));
    }
    setBusy(false);
    if (res) onDone(res.id);
  };
  return <Modal title="New request" wide onClose={onClose} className="rqnew"
    footer={<><span className="faint">{staff ? "The bidder sees it at once." : "Surge sees it at once."}</span><span className="grow" /><button className="btn" onClick={onClose}>Cancel</button>
      <button className="btn dark" disabled={!ok || busy} onClick={save}>{busy ? <span className="spin" /> : "Add request"}</button></>}>
    {staff && !firms.length && <div className="note">Nobody from outside Surge is in this room yet. A list belongs to one bidder's firm, so invite them first.</div>}
    {staff && firms.length > 0 && <label className="fld"><span>Bidder</span><select className="inp" value={f.org_id} onChange={e => up("org_id", e.target.value)} autoFocus={!f.org_id}>
      {!f.org_id && <option value="">Pick a bidder</option>}{firms.map(x => <option key={x.id} value={x.id}>{x.name}</option>)}</select></label>}
    <label className="fld"><span>Request</span><input className="inp" autoFocus={!staff || !!f.org_id} value={f.title} maxLength={500} placeholder="Audited financial statements, last three years"
      onChange={e => up("title", e.target.value)} onKeyDown={e => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) save(); }} /></label>
    {similar.length > 0 && <div className="rqsim"><div className="rqsimh">Asked before</div>
      {similar.map(s => <button key={s.id} className={"rqsimr" + (same?.id === s.id ? " on" : "")} onClick={() => setSame(same?.id === s.id ? null : s)}>
        <span className="mck">{same?.id === s.id && <I n="check" s />}</span>
        <span className="grow"><span className="ell rqsimt">{s.title}</span>
          <small className="faint">{s.org} {s.number}{s.room_id !== rid ? ` in ${s.room}` : ""} · {STATUS[s.status]}{s.files.length ? ` · ${s.files.map((x: any) => x.name).slice(0, 2).join(", ")}${s.files.length > 2 ? ` and ${s.files.length - 2} more` : ""}` : ""}</small></span></button>)}
      {same && <div className="faint rqsimn">{same.room_id === rid ? `Marked the same as ${same.org} ${same.number}${same.files.length ? `, with its ${plural(same.files.length, "file")} linked` : ""}.` : "From another room: shown for reference only."}</div>}
    </div>}
    <label className="fld"><span>Description</span><textarea className="inp ta" rows={3} value={f.detail} maxLength={10000} onChange={e => up("detail", e.target.value)} placeholder="Optional" /></label>
    <div className="frow2">
      <label className="fld"><span>Section</span><input className="inp" list="rq-secs" value={f.section} maxLength={80} placeholder="General" onChange={e => up("section", e.target.value)} />
        <datalist id="rq-secs">{secs.map(s => <option key={s} value={s} />)}</datalist></label>
      <label className="fld"><span>Subsection</span><input className="inp" value={f.subsection} maxLength={80} placeholder="Optional" onChange={e => up("subsection", e.target.value)} /></label>
    </div>
    <div className="frow2">
      <label className="fld"><span>Priority</span><span className="seg">{Object.entries(PRIORITY).map(([k, l]) => <button key={k} type="button" className={f.priority === k ? "on" : ""} onClick={() => up("priority", k)}>{l}</button>)}</span></label>
      <label className="fld"><span>Due</span><input type="date" className="inp" value={f.due_on} onChange={e => up("due_on", e.target.value)} /></label>
    </div>
    {staff && <div className="frow2">
      <label className="fld"><span>Owner at Surge</span><select className="inp" value={f.owner_id} onChange={e => up("owner_id", e.target.value)}>
        <option value="">No owner</option>{(list.team || []).map((p: any) => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
      <label className="fld"><span>&nbsp;</span><span className="rqck"><input type="checkbox" className="ck" checked={f.mandatory} onChange={e => up("mandatory", e.target.checked)} />Mandatory</span></label>
    </div>}
  </Modal>;
}

// ---------------------------------------------------------------- import
type Sheet = { name: string; hidden: boolean; truncated: boolean; rows: string[][] };
const PRI = (s: string) => /^(h|high|1|urgent|critical|p1|a)$/i.test(s.trim()) ? "high" : /^(l|low|3|p3|c)$/i.test(s.trim()) ? "low" : "normal";
const YES = (s: string) => /^(y|yes|true|x|✓|✔|mandatory|required|must|1)$/i.test(s.trim());
const DAY = (s: string) => { const t = s.trim(); if (/^\d{4}-\d{2}-\d{2}/.test(t)) return t.slice(0, 10);
  if (/^\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}$/.test(t)) return null;      // 03/04/2027 could be either order: left for staff to set
  const x = Date.parse(t); return isNaN(x) ? null : new Date(x).toISOString().slice(0, 10); };

/** Rows of the sheet as requests, by the chosen mapping. A row with one cell filled and no section
 *  column is a section heading ("A. Financial"), as many lists are laid out. */
function toRows(sheet: Sheet, header: number | null, map: Record<string, number>) {
  const out: any[] = []; let skipped = 0, heading = "";
  const get = (r: string[], k: string) => map[k] !== undefined ? (r[map[k]] || "").trim() : "";
  for (const r of sheet.rows.slice(header === null ? 0 : header + 1)) {
    const filled = r.filter(c => c && c.trim());
    if (!filled.length) { skipped++; continue; }
    const title = get(r, "title");
    if (map.section === undefined && filled.length === 1 && !get(r, "detail") && !(get(r, "ref") && title)) { heading = filled[0].trim().replace(/^[A-Z0-9]{1,3}[.)]\s+/, "").slice(0, 80); continue; }
    if (!title) { skipped++; continue; }
    out.push({ ref: get(r, "ref").slice(0, 40) || null, section: (get(r, "section") || heading).slice(0, 80) || null, subsection: get(r, "subsection").slice(0, 80) || null,
      title: title.slice(0, 500), detail: get(r, "detail").slice(0, 10000) || null, priority: PRI(get(r, "priority")), mandatory: YES(get(r, "mandatory")), due_on: DAY(get(r, "due_on")) });
  }
  return { rows: out, skipped, sections: new Set(out.map(x => (x.section || "General").toLowerCase())).size };
}

export function ImportList({ room, firms, bidder, onClose, onDone }: any) {
  const rid = room.room.id, act = useAct(), toast = useToast();
  const [org, setOrg] = useState<string>(bidder);
  const [stage, setStage] = useState<"pick" | "reading" | "map">("pick");
  const [err, setErr] = useState<string | null>(null);
  const [got, setGot] = useState<any>(null);
  const [si, setSi] = useState(0), [header, setHeader] = useState<number | null>(0), [map, setMap] = useState<Record<string, number>>({});
  const [over, setOver] = useState(false), [busy, setBusy] = useState(false);
  const pick = useRef<HTMLInputElement>(null);
  const read = async (file: File) => {
    setErr(null); setStage("reading");
    try {
      const g = await api.upload(`/rooms/${rid}/request-list/import`, "file", file);
      setGot(g); setSi(g.guess.sheet); setHeader(g.guess.header); setMap(g.guess.map); setStage("map");
    } catch (e) { setErr(e instanceof Error ? e.message : "The list could not be read."); setStage("pick"); }
  };
  const sheet: Sheet | null = got ? got.sheets[si] : null;
  const res = sheet ? toRows(sheet, header, map) : null;
  const width = sheet ? Math.min(40, Math.max(1, ...sheet.rows.slice(0, 60).map(r => r.length))) : 0;
  const colOf = (c: number) => Object.keys(map).find(k => map[k] === c) || "";
  const setCol = (c: number, field: string) => setMap(m => { const n: Record<string, number> = {}; for (const [k, v] of Object.entries(m)) if (v !== c && k !== field) n[k] = v; if (field) n[field] = c; return n; });
  const firstRow = header === null ? 0 : header + 1;
  const go = async () => {
    if (!res || !res.rows.length || !org || busy) return;
    setBusy(true);
    const r = await act(() => api.post(`/rooms/${rid}/request-list/import/rows`, { org_id: org, name: got.name, rows: res.rows }));
    setBusy(false);
    if (r) { toast(`${plural(r.added, "request")} imported in ${plural(r.sections, "section")}.`); onDone(org); }
  };
  const letter = (n: number) => { let s = ""; n++; while (n) { const m = (n - 1) % 26; s = String.fromCharCode(65 + m) + s; n = Math.floor((n - 1) / 26); } return s; };

  return <Modal title="Import a request list" wide className="rqimp" onClose={onClose} sub={stage === "map" ? got.name : undefined}
    footer={stage === "map" && res ? <><span className="rqsum">{plural(res.rows.length, "request")}, {plural(res.sections, "section")}{res.skipped ? `, ${plural(res.skipped, "row")} skipped (empty)` : ""}</span>
      <span className="grow" /><button className="btn" onClick={() => { setStage("pick"); setGot(null); }}>Choose another file</button>
      <button className="btn dark" disabled={!res.rows.length || !org || busy || map.title === undefined} onClick={go}>{busy ? <span className="spin" /> : `Import ${plural(res.rows.length, "request")}`}</button></>
      : <><button className="dlink" onClick={() => act(downloadTemplate)}>Download the template</button><span className="grow" /><button className="btn" onClick={onClose}>Cancel</button></>}>
    {!firms.length && <div className="note" style={{ marginBottom: 12 }}>Nobody from outside Surge is in this room yet. A list belongs to one bidder's firm, so invite them first.</div>}
    {firms.length > 0 && <label className="fld rqimpb"><span>Bidder</span><select className="inp" value={org} onChange={e => setOrg(e.target.value)}>
      {!org && <option value="">Pick the bidder whose list this is</option>}{firms.map((x: any) => <option key={x.id} value={x.id}>{x.name}</option>)}</select></label>}
    {stage !== "map" ? <div className={"drop rqdrop" + (over ? " over" : "")} onDragOver={e => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)}
      onDrop={e => { e.preventDefault(); setOver(false); const f = e.dataTransfer.files[0]; if (f && stage === "pick") read(f); }}>
      {stage === "reading" ? <><span className="spin" /><b>Checking and reading the list</b><span className="mute">It is scanned for viruses before anything opens it.</span></>
        : <><I n="upload" /><b>Drop an Excel or CSV file here</b><span className="mute">.xlsx, .xls, .ods or .csv, up to 10 MB</span>
          <button className="btn" onClick={() => pick.current?.click()}>Choose file</button></>}
      {err && <div className="note r">{err}</div>}
      <input ref={pick} type="file" hidden accept=".xlsx,.xlsm,.xls,.ods,.csv,.tsv" onChange={e => { const f = e.target.files?.[0]; e.target.value = ""; if (f) read(f); }} />
    </div> : sheet && <>
      <div className="rqmapbar">
        {got.sheets.length > 1 && <label className="rqmapf"><span>Sheet</span><select className="inp" value={si} onChange={e => { const k = +e.target.value; setSi(k); setHeader(0); setMap({ title: 0 }); }}>
          {got.sheets.map((s: Sheet, k: number) => <option key={k} value={k}>{s.name}{s.hidden ? " (hidden)" : ""}</option>)}</select></label>}
        <label className="rqmapf"><span>Column names are in</span><select className="inp" value={header === null ? "" : header} onChange={e => setHeader(e.target.value === "" ? null : +e.target.value)}>
          <option value="">No row: every row is a request</option>{sheet.rows.slice(0, 15).map((r, k) => <option key={k} value={k}>Row {k + 1}{r.some(Boolean) ? `: ${r.filter(Boolean).slice(0, 3).join(", ").slice(0, 40)}` : ""}</option>)}</select></label>
        <span className="grow" />{sheet.truncated && <span className="mute">Only the first 2,000 rows are read.</span>}
      </div>
      {map.title === undefined && <div className="note r">Pick which column holds the request.</div>}
      <div className="rqmapw"><table className="rqmap">
        <thead><tr><th className="rn" />{Array.from({ length: width }, (_, c) => <th key={c}>
          <select className={"cell" + (colOf(c) ? " on" : "")} aria-label={`Column ${letter(c)}`} value={colOf(c)} onChange={e => setCol(c, e.target.value)}>
            <option value="">Do not import</option>{got.fields.map((k: string) => <option key={k} value={k}>{FIELD[k]}</option>)}</select></th>)}</tr>
          {header !== null && <tr className="hd"><th className="rn">{header + 1}</th>{Array.from({ length: width }, (_, c) => <th key={c} className={colOf(c) ? "" : "off"}>{sheet.rows[header]?.[c] || ""}</th>)}</tr>}
        </thead>
        <tbody>{sheet.rows.slice(firstRow, firstRow + 8).map((r, k) => <tr key={k}><td className="rn">{firstRow + k + 1}</td>
          {Array.from({ length: width }, (_, c) => <td key={c} className={colOf(c) ? "" : "off"} title={r[c] || undefined}>{r[c] || ""}</td>)}</tr>)}</tbody>
      </table></div>
      {res && res.rows.length > 0 && <div className="faint rqprev">First request: {res.rows[0].section ? `${res.rows[0].section} › ` : ""}{res.rows[0].title}</div>}
    </>}
  </Modal>;
}

// ---------------------------------------------------------------- linking files
/** The room's files to pick from, with their folder, searchable. A link never shares a file: who can open it stays as it is. */
function FileChooser({ room, chosen, setChosen, already }: { room: any; chosen: Set<string>; setChosen: (s: Set<string>) => void; already: Set<string> }) {
  const [q, setQ] = useState("");
  const tree = useMemo(() => buildTree(room.folders, room.files), [room]);
  const pathOf = (f: any) => { const n = tree.byId.get(f.folder_id); const out: string[] = []; for (let p = n; p; p = p.parent) out.unshift(p.name); return out.join(" › "); };
  const files = room.files.filter((f: any) => !["removed", "blocked"].includes(f.status) && (!q.trim() || `${f.name} ${pathOf(f)}`.toLowerCase().includes(q.trim().toLowerCase())))
    .sort((a: any, b: any) => pathOf(a).localeCompare(pathOf(b)) || a.name.localeCompare(b.name));
  return <>
    <label className="find" style={{ marginBottom: 8 }}><I n="search" s /><input autoFocus value={q} onChange={e => setQ(e.target.value)} placeholder="Find a file" aria-label="Find a file" /></label>
    <div className="fpick rqpick">{files.length ? files.map((f: any) => { const on = chosen.has(f.id) || already.has(f.id);
      return <button key={f.id} className={"rqpr" + (on ? " on" : "")} disabled={already.has(f.id)} onClick={() => { const n = new Set(chosen); n.has(f.id) ? n.delete(f.id) : n.add(f.id); setChosen(n); }}>
        <span className="mck">{on && <I n="check" s />}</span><TypeIcon kind={f.kind} name={f.name} /><span className="grow"><MidName name={f.name} /><small className="faint ell">{pathOf(f)}</small></span>
        {f.status !== "published" && <small className="faint">{f.status === "checking" ? "Preparing" : "Unpublished"}</small>}{already.has(f.id) && <small className="faint">Linked</small>}</button>; })
      : <div className="faint" style={{ padding: 10 }}>No files match.</div>}</div>
  </>;
}

function LinkFiles({ room, q, onClose, onDone }: any) {
  const act = useAct(), toast = useToast();
  const [chosen, setChosen] = useState<Set<string>>(new Set());
  const [submit, setSubmit] = useState(!["submitted", "completed", "na"].includes(q.status));
  const already = new Set<string>(q.files.map((f: any) => f.id));
  const go = async () => {
    const ids = [...chosen];
    const r = await act(() => api.post(`/dd-requests/${q.id}/files`, { file_ids: ids, submit }));
    if (!r) return;
    toast(submit ? `${plural(r.linked, "file")} linked. ${q.number} is Submitted${r.emails ? ` and ${q.org} was told` : ""}.` : `${plural(r.linked, "file")} linked to ${q.number}.`,
      q.same_as?.length ? { action: { label: `Answer ${q.same_as.map((t: any) => `${t.org} ${t.number}`).join(", ")} too`, fn: () => {
        Promise.all(q.same_as.map((t: any) => api.post(`/dd-requests/${t.id}/files`, { file_ids: ids, submit }))).then(() => { toast("The same files answer the others too."); onDone(); }).catch(e => toast(e.message, { bad: true }));
      } } } : undefined);
    onDone();
  };
  return <Modal title={`Link files to ${q.number}`} sub={q.title} wide onClose={onClose}
    footer={<><label className="rqck"><input type="checkbox" className="ck" checked={submit} onChange={e => setSubmit(e.target.checked)} />Mark Submitted and tell {q.org}</label>
      <span className="grow" /><button className="btn" onClick={onClose}>Cancel</button><button className="btn dark" disabled={!chosen.size} onClick={go}>{chosen.size ? `Link ${plural(chosen.size, "file")}` : "Link"}</button></>}>
    <FileChooser room={room} chosen={chosen} setChosen={setChosen} already={already} />
    <div className="faint" style={{ marginTop: 8 }}>Linking does not share a file. If {q.org} cannot open one, the request says so.</div>
  </Modal>;
}

/** Upload straight into a request: the files go through the usual checks into a folder you pick, and are linked as they arrive. */
function UploadInto({ room, q, onClose, onDone }: any) {
  const rid = room.room.id, act = useAct(), toast = useToast();
  const tree = useMemo(() => buildTree(room.folders, room.files), [room]);
  const guess = tree.flat.find(n => { const a = n.name.toLowerCase().replace(/s$/, ""), b = q.section.toLowerCase().replace(/s$/, ""); return a === b || a.includes(b) || b.includes(a); });
  const [to, setTo] = useState<string>(guess?.id || tree.flat[0]?.id || "");
  const [publish, setPublish] = useState(may(room.can, "files.publish"));
  const pick = useRef<HTMLInputElement>(null);
  const send = (files: File[]) => {
    if (!files.length || !to) return;
    for (const file of files) startUpload(`/folders/${to}/uploads`, file, { roomId: rid, kind: "file", staff: true, canPublish: may(room.can, "files.publish"), canShare: may(room.can, "files.share"), publish,
      onBegun: (b: any) => { act(() => api.post(`/dd-requests/${q.id}/files`, { file_ids: [b.id] })); } });
    toast(`${plural(files.length, "file")} on the way to ${tree.byId.get(to)?.name}, linked to ${q.number}.`);
    onDone();
  };
  return <Modal title={`Upload to ${q.number}`} sub={q.title} onClose={onClose}
    footer={<>{may(room.can, "files.publish") && <label className="rqck"><input type="checkbox" className="ck" checked={publish} onChange={e => setPublish(e.target.checked)} />Publish when ready</label>}
      <span className="grow" /><button className="btn" onClick={onClose}>Cancel</button><button className="btn dark" disabled={!to} onClick={() => pick.current?.click()}><I n="upload" />Choose files</button></>}>
    <div className="fld"><span className="mute" style={{ fontSize: 12, fontWeight: 500 }}>Folder</span><FolderPicker tree={tree} value={to} onPick={setTo} /></div>
    <div className="faint">Files are checked and scanned first, like every upload, then linked here.</div>
    <input ref={pick} type="file" multiple hidden onChange={e => { const fs = [...(e.target.files || [])]; e.target.value = ""; send(fs); }} />
  </Modal>;
}

function SameAs({ q, all, onClose, onDone }: any) {
  const act = useAct();
  const [t, setT] = useState("");
  const twins = new Set((q.same_as || []).map((x: any) => x.id));
  const words = q.title.toLowerCase().split(/\W+/).filter((w: string) => w.length > 3);
  const score = (x: any) => words.filter((w: string) => x.title.toLowerCase().includes(w)).length;
  const others = all.filter((x: any) => x.org_id !== q.org_id && !twins.has(x.id) && (!t.trim() || `${x.number} ${x.title}`.toLowerCase().includes(t.trim().toLowerCase())))
    .sort((a: any, b: any) => score(b) - score(a) || a.org.localeCompare(b.org) || numKey(a.number).localeCompare(numKey(b.number))).slice(0, 60);
  return <Modal title={`${q.number} is the same as`} sub={q.title} wide onClose={onClose}>
    <label className="find" style={{ marginBottom: 8 }}><I n="search" s /><input autoFocus value={t} onChange={e => setT(e.target.value)} placeholder="Find a request on another bidder's list" aria-label="Find a request" /></label>
    <div className="fpick rqpick">{others.length ? others.map((x: any) => <button key={x.id} className="rqpr" onClick={async () => { if (await act(() => api.post(`/dd-requests/${q.id}/same-as`, { other_id: x.id }), `Linked to ${x.org} ${x.number}.`)) onDone(); }}>
      <span className="rqpn2">{x.number}</span><span className="grow"><span className="ell">{x.title}</span><small className="faint">{x.org} · {STATUS[x.status]}</small></span></button>)
      : <div className="faint" style={{ padding: 10 }}>No requests on other bidders' lists match.</div>}</div>
    <div className="faint" style={{ marginTop: 8 }}>Only Surge sees this link. Answering one offers to answer the others with the same files.</div>
  </Modal>;
}

/** "Add to request…" from a file's menu in Files: link this file to a request on any bidder's list. */
export function AddToRequest({ room, file, onClose }: { room: any; file: any; onClose: () => void }) {
  const rid = room.room.id, act = useAct(), toast = useToast();
  const L = useLoad<any>(() => api.get(`/rooms/${rid}/request-list`), [rid], `/rooms/${rid}/request-list`);
  const [t, setT] = useState(""), [org, setOrg] = useState(""), [submit, setSubmit] = useState(false);
  const all: any[] = L.data?.requests || [];
  const firms: any[] = L.data?.firms || [];
  const words = file.name.toLowerCase().replace(/\.[a-z0-9]+$/, "").split(/\W+/).filter((w: string) => w.length > 3);
  const score = (x: any) => words.filter((w: string) => x.title.toLowerCase().includes(w)).length;
  const list = all.filter(x => (!org || x.org_id === org) && (!t.trim() || `${x.number} ${x.title} ${x.section}`.toLowerCase().includes(t.trim().toLowerCase())))
    .sort((a, b) => score(b) - score(a) || a.org.localeCompare(b.org) || numKey(a.number).localeCompare(numKey(b.number))).slice(0, 80);
  const link = async (x: any) => {
    const r = await act(() => api.post(`/dd-requests/${x.id}/files`, { file_ids: [file.id], submit: submit && !["submitted", "completed", "na"].includes(x.status) }));
    if (r) { toast(`${file.name} linked to ${x.org} ${x.number}.`); onClose(); }
  };
  return <Modal title="Add to request" sub={file.name} wide onClose={onClose}
    footer={<><label className="rqck"><input type="checkbox" className="ck" checked={submit} onChange={e => setSubmit(e.target.checked)} />Also mark it Submitted and tell the bidder</label><span className="grow" /><button className="btn" onClick={onClose}>Cancel</button></>}>
    {!L.data ? <Skel kind="line" n={5} /> : !all.length ? <Empty title="No requests in this room yet" /> : <>
      <div style={{ display: "flex", gap: 8, marginBottom: 8 }}>
        <label className="find grow"><I n="search" s /><input autoFocus value={t} onChange={e => setT(e.target.value)} placeholder="Find a request" aria-label="Find a request" /></label>
        {firms.length > 1 && <select className="inp" value={org} onChange={e => setOrg(e.target.value)} aria-label="Bidder"><option value="">All bidders</option>{firms.map(f => <option key={f.id} value={f.id}>{f.name}</option>)}</select>}
      </div>
      <div className="fpick rqpick">{list.length ? list.map(x => { const has = x.files.some((f: any) => f.id === file.id);
        return <button key={x.id} className="rqpr" disabled={has} onClick={() => link(x)}><span className="rqpn2">{x.number}</span>
          <span className="grow"><span className="ell">{x.title}</span><small className="faint">{x.org} · {x.section} · {STATUS[x.status]}</small></span>{has && <small className="faint">Linked</small>}</button>; })
        : <div className="faint" style={{ padding: 10 }}>No requests match.</div>}</div></>}
  </Modal>;
}
