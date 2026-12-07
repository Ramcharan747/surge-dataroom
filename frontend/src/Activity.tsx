import { describeShare } from "./Share";
import { ReactNode, useState } from "react";
import { createPortal } from "react-dom";
import { FileIcon } from "./fileicons";
import { api } from "./api";
import { go } from "./App";
import { Avatar, dur, Empty, fmtDateTime, I, LEVELS, ListGroup, ListRow, NavButton, PickerRow, plural, Sheet, SheetButton, Skel, useLoad, usePhone } from "./ui";
import { byDay, clock, dayLabel, GPage } from "./RoomPhone";
import { reasonsLine } from "./Suggest";

/** Turn one audit row into a plain sentence. Reading time is deliberately not here. */
export function describe(a: any, room: any): [string, string, string] {
  const d = a.detail || {}, file = room.files.find((f: any) => f.id === d.file)?.name || d.name || "a file";
  const group = room.groups?.find((g: any) => g.id === d.group)?.name || d.group || "";
  const shared = describeShare(a, file);
  if (shared) return shared;
  if (a.action === "group.changed" && ("can_ask" in d || "sees_firm" in d)) return ["shield", `Changed what ${d.group} can do: ${[d.can_ask !== undefined && (d.can_ask ? "can comment and ask" : "cannot comment or ask"), d.sees_firm !== undefined && (d.sees_firm ? "sees their firm's questions" : "sees only their own questions")].filter(Boolean).join(", ")}`, ""];
  switch (a.action) {
    case "room.created": return ["folder", "Created the room", ""];
    case "room.changed": return ["edit", "outside_requests" in d ? (d.outside_requests ? "Let outside people add requests" : "Stopped outside people adding requests") : "outside_compare" in d ? (d.outside_compare ? "Let outside people compare versions of files" : "Stopped outside people comparing versions") : d.stage ? `Set the stage to ${d.stage}` : d.name ? `Renamed the room to ${d.name}` : "portal_deal_id" in d ? (d.portal_deal_id ? `Linked the room to portal deal ${d.portal_deal_id}` : "Unlinked the room from the portal") : "Changed the room", ""];
    case "file.office_viewed": return ["eye", `Opened ${file} in the Office viewer`, ""];
    case "file.office_edit_opened": return ["edit", `Opened ${file} to edit`, ""];
    case "access.changed": return ["shield", d.level === null ? `Set ${d.folder} back to the folder above for ${group}` : `Set ${d.folder} to ${LEVELS[d.level || "none"]} for ${group}`,
      d.subfolders === false && d.level && d.level !== "none" ? "Files only, not the folders inside it" : ""];
    case "access.person": { const who = d.person || d.target || d.email || "someone";
      return ["users", d.level === null ? `Set ${who} back to their firm's access on ${d.folder}` : `Set ${d.folder} to ${LEVELS[d.level || "none"]} for ${who}`,
        d.subfolders === false && d.level && d.level !== "none" ? "Files only, not the folders inside it" : d.invited ? "Invited by email" : ""]; }
    case "access.requested": { const it = d.file ? file : room.folders?.find((x: any) => x.id === d.folder)?.name || d.item || "a folder";
      return ["userplus", `Asked for ${d.want === "edit" ? "edit" : "view"} access to ${it}`, ""]; }
    case "access.approved": return ["check", `Gave ${d.person || d.email} ${LEVELS[d.level] || d.level || "access"} on ${d.item || file}`, "Approved a request"];
    case "access.declined": return ["x", `Declined ${d.person || d.email}'s request for ${d.item || file}`, ""];
    case "room.viewed_as": return ["eye", `Viewed the room as ${d.name || group}`, ""];
    case "room.viewed_as_ended": return ["eye", `Stopped viewing as ${d.name || group}`, ""];
    case "member.invited": return ["userplus", `Invited ${d.email} to ${d.group}`, ""];
    case "member.changed": return ["users", `${d.status === "paused" ? "Paused" : d.status === "removed" ? "Removed" : d.status === "active" ? "Resumed" : "Updated"} ${d.email}`, d.extend_days ? `Access extended ${d.extend_days} days` : ""];
    case "terms.accepted": return ["check", "Accepted the confidentiality terms", ""];
    case "file.uploaded": return ["upload", `Uploaded ${file}`, "Passed the checks"];
    case "file.blocked": return ["alert", d.rescan ? `A later scan held ${file}` : `Uploaded ${room.files.some((f: any) => f.id === d.file) ? file : "a file, since removed,"} which the checks held`, [d.reason, d.engine && `Held by ${d.engine}${d.rule ? `, rule ${d.rule}` : ""}`].filter(Boolean).join(". ")];
    case "file.released": return ["check", `Released ${d.name || file}${d.rescan ? "" : " to be checked again"}`, [d.engine && `Held by ${d.engine}${d.rule ? `, rule ${d.rule}` : ""}`, d.reason && `Reason: ${d.reason}`].filter(Boolean).join(". ")];
    case "file.upload_received": return ["upload", `Sent ${file}`, d.kind === "version" ? "A new version, now being checked" : "Now being checked"];
    case "file.duplicate_kept": { const same = room.files.find((f: any) => f.id === d.same_as)?.name;
      return ["copy", `Uploaded ${file} although it was already in the room`, same ? `The same as ${same}` : "Kept both"]; }
    case "file.upload_failed": return ["alert", `Could not prepare ${file}`, d.reason || ""];
    case "file.upload_retried": return ["history", `Tried ${file} again`, ""];
    case "file.upload_cancelled": return ["x", `Stopped uploading ${file}`, ""];
    case "file.version_held": return ["alert", `A new version of ${file} was held`, d.reason ? `${String(d.reason).replace(/\.$/, "")}. The current version stays.` : "The current version stays."];
    case "file.scan_passed": return ["shield", `${file} passed a virus scan`, "Outside people with access can open it now"];
    case "file.gate": return d.decision === "held" ? ["alert", `Held ${file}`, [d.reason, d.engine && `Held by ${d.engine}${d.rule ? `, rule ${d.rule}` : ""}`, d.releasable && "An admin can release it"].filter(Boolean).join(". ")]
      : ["shield", `Checked ${file}`, [d.scan === "clean" ? "No viruses found" : "Not scanned yet", (d.scrubbed || []).length ? `removed ${(d.scrubbed as string[]).join(", ").toLowerCase()}` : ""].filter(Boolean).join("; ")];
    case "file.published": return ["eye", `Published ${file}`, ""];
    case "file.unpublished": return ["eyeoff", `Unpublished ${file}`, ""];
    case "file.changed": return ["edit", `Changed ${file}`, d.folder_id ? "Moved to another folder" : "Renamed"];
    case "file.removed": return ["trash", `Removed ${d.name || file}`, ""];
    case "file.version_added": return [d.source === "redaction" ? "redact" : "history",
      d.source === "redaction" ? `Redacted ${d.name || file}, now version ${d.version}` : `Uploaded version ${d.version} of ${d.name || file}`,
      [d.reasons && reasonsLine(d.reasons), d.note].filter(Boolean).join(". ")];
    case "file.redacted": return ["redact", `Redacted ${d.name || file}, now version ${d.version}`, reasonsLine(d.reasons)];
    case "file.edit_opened": return ["edit", `Opened ${file} to edit`, ""];
    case "file.open_notified": return ["send", `Was told someone opened ${file}`, ""];
    case "file.compared": return ["compare", `Compared versions ${d.from} and ${d.to} of ${file}`, ""];
    case "file.opened": return ["pdf", `Opened ${file}`, d.reused ? "" : "First visit: their marked copy was assigned"];
    case "comment.added": return ["msg", d.visibility === "internal" ? "Wrote an internal note" : "Wrote a comment", d.visibility === "internal" ? "Surge only" : "Shared"];
    case "room.staff_added": return ["users", `Added ${d.name || d.email} from the Surge team to the room`, ""];
    case "room.staff_removed": return ["users", `Took ${d.name || d.email} of the Surge team off the room`, ""];
    case "room.closed": return ["lock", "Closed the room", ""];
    case "room.reopened": return ["play", "Reopened the room", ""];
    case "room.close_scheduled": return ["clock", `Set the room to close on ${d.on}`, ""];
    case "request.added": return ["list", `Added request ${d.no}${d.org_name ? ` for ${d.org_name}` : ""}`, d.title || ""];
    case "request.changed": return ["edit", requestChange(d), d.title || ""];
    case "request.reopened": return ["history", `Reopened request ${d.no}`, d.note ? "With a note" : d.title || ""];
    case "request.accepted": return ["check", `Accepted the answer to request ${d.no}`, d.title || ""];
    case "request.removed": return ["trash", `Deleted request ${d.no}${d.org_name ? ` from ${d.org_name}'s list` : ""}`, d.title || ""];
    case "request.file_linked": return ["link", `Linked ${d.name || file} to request ${d.no}`, d.title || ""];
    case "request.file_unlinked": return ["x", `Unlinked ${d.name || file} from request ${d.no}`, d.title || ""];
    case "request.commented": return ["msg", d.internal ? `Wrote a Surge-only note on request ${d.no}` : `Wrote on request ${d.no}`, d.internal ? "Surge only" : ""];
    case "request.submitted_sent": return ["send", `Told ${d.people === 1 ? "1 person" : `${d.people} people`} at the bidder that ${d.no} has an answer`, ""];
    case "request.same_as": return ["link", `Marked ${d.no} the same as ${d.other_org} ${d.other_no}`, "Surge only"];
    case "request.same_as_removed": return ["x", `Unlinked ${d.no} from other bidders' requests`, ""];
    case "request.imported": return ["upload", `Imported ${d.count} requests${d.org_name ? ` for ${d.org_name}` : ""}`, d.name || ""];
    case "request.import_held": return ["alert", `A request list was not imported${d.name ? `: ${d.name}` : ""}`, d.reason || ""];
    case "request.exported": return ["download", `Exported ${d.org_name ? `${d.org_name}'s` : "every bidder's"} request list`, d.count !== undefined ? `${d.count} requests` : ""];
    case "leak.traced": return ["scan", `Traced a leaked image of ${file}`, d.found ? `Matched view code ${d.code}` : "No match"];
    default: return ["activity", a.action.replace(/^[a-z]+\./, "").replace(/_/g, " ").replace(/^./, (c: string) => c.toUpperCase()), ""];
  }
}
/** One Apply redaction writes two rows: the new version (with its note) and file.redacted (what each area was
 *  for). Show them as one: the reasons go onto the version row, and the second row is dropped. */
export function mergeRedactions(rows: any[]) {
  const why = new Map<string, any>();
  for (const a of rows) if (a.action === "file.redacted") why.set(`${a.detail?.file}:${a.detail?.version}`, a.detail?.reasons);
  return rows.flatMap(a => a.action === "file.redacted" ? (rows.some(b => b.action === "file.version_added" && b.detail?.file === a.detail?.file && b.detail?.version === a.detail?.version) ? [] : [a])
    : a.action === "file.version_added" && why.has(`${a.detail?.file}:${a.detail?.version}`) ? [{ ...a, detail: { ...a.detail, reasons: why.get(`${a.detail.file}:${a.detail.version}`) } }] : [a]);
}
const RQ: Record<string, string> = { open: "Open", in_progress: "In progress", submitted: "Submitted", completed: "Completed", na: "Not applicable" };
/** One change to a request, in words: the one that matters most when several changed together. */
function requestChange(d: any): string {
  const c = d.changes || {}, no = d.no;
  if (c.status) return `Marked request ${no} ${RQ[c.status[1]] || c.status[1]}`;
  if (c.owner) return c.owner[1] ? `Gave request ${no} to ${c.owner[1]}` : `Took the owner off request ${no}`;
  if (c.number) return `Moved request ${c.number[0]} to ${c.section ? c.section[1] : "another section"}, now ${c.number[1]}`;
  if (c.due_on) return c.due_on[1] ? `Set request ${no} due ${c.due_on[1]}` : `Cleared the due date of request ${no}`;
  if (c.priority) return `Set request ${no} to ${c.priority[1]} priority`;
  if (c.title) return `Renamed request ${no}`;
  return `Changed request ${no}`;
}
/** The colour of an activity's icon, by what it is about: files, people and access, comments, security, the room. */
export const actTone = (action: string) => action === "file.version_added" || action === "file.redacted" ? "t3" : action.startsWith("file.") ? "t0" : /^(member|access|terms|link)\./.test(action) ? "t6"
  : action.startsWith("comment.") ? "t1" : action.startsWith("leak.") ? "t5" : action.startsWith("request.") ? "t2" : "t7";
const KINDS: Record<string, string[]> = { files: ["file."], people: ["member.", "access.", "terms.", "room.staff_", "link."], comments: ["comment."], requests: ["request."], security: ["leak."] };

/** Rows about one file or folder (See activity in the Files details). */
const about = (a: any, id: string) => a.file_id === id || a.folder_id === id || JSON.stringify(a.detail || {}).includes(`"${id}"`);

export const ActivityTab = ({ nav, openFile, ...p }: { room: any; focus?: string; nav?: HTMLElement | null; openFile?: (id: string, page?: number) => void }) => usePhone() ? <PhoneActivity {...p} nav={nav} openFile={openFile} /> : <DeskActivity {...p} />;
function DeskActivity({ room, focus }: { room: any; focus?: string }) {
  const { data } = useLoad<any[]>(() => api.get(`/rooms/${room.room.id}/activity`), [room.room.id], `/rooms/${room.room.id}/activity`);
  const [f, setF] = useState("all");
  const item = focus && (room.files.find((x: any) => x.id === focus) || room.folders.find((x: any) => x.id === focus));
  const rows = mergeRedactions(data || []).filter(a => (f === "all" || KINDS[f].some(p => a.action.startsWith(p))) && (!item || about(a, item.id)));
  return <div className="pagew"><div className="pcol">
    {item && <div className="afocus"><I n={room.files.some((x: any) => x.id === item.id) ? "pdf" : "folder"} s /><b className="ell">{item.name}</b>
      <button className="btn ic ghost sm" aria-label="Show all activity" title="Show all activity" onClick={() => go(`room/${room.room.id}/activity`)}><I n="x" /></button></div>}
    <div className="seg" style={{ marginBottom: 12 }}>{[["all", "All"], ["files", "Files"], ["people", "People and access"], ["comments", "Comments"], ["requests", "Requests"], ["security", "Leak traces"]]
      .map(([k, l]) => <button key={k} className={f === k ? "on" : ""} onClick={() => setF(k)}>{l}</button>)}</div>
    {data === null ? <div className="card"><div className="pad"><Skel n={8} /></div></div> : <div className="card"><table className="dt" style={{ tableLayout: "fixed" }}><tbody>
      {rows.map(a => { const [icon, text, extra] = describe(a, room); return <tr key={a.id}>
        <td style={{ width: 120, whiteSpace: "nowrap" }} className="mute num">{fmtDateTime(a.at)}</td>
        <td style={{ width: 170 }}><span className="who">{a.actor ? <Avatar name={a.actor} org={a.actor_org} sm /> : null}<span className="t"><span className="ell">{a.actor || "System"}</span></span></span></td>
        <td><span style={{ display: "flex", gap: 10, alignItems: "center" }}><span className={"ati " + actTone(a.action)}><I n={icon} s /></span><span className="grow ell">{text}</span></span></td>
        <td className="mute ell" style={{ width: "28%" }} title={extra}>{extra}</td></tr>; })}
    </tbody></table>{!rows.length && <Empty title="Nothing yet">Actions in this room appear here as they happen.</Empty>}</div>}
  </div></div>;
}

// ---------------------------------------------------------------- Activity on a phone (stopgap, 14 Nov 2026)
// A feed, as GitHub Mobile and iOS notifications show one: grouped by day, who did what in one sentence,
// the time and any detail in grey under it. Kind and person in one Filter sheet.
const KIND_NAMES: [string, string][] = [["files", "Files"], ["people", "People and access"], ["comments", "Comments"], ["requests", "Requests"], ["security", "Leak traces"]];
const PAGE = 120;
// Figma group 4: a feed by day; the one Filter sits in the nav bar (Room.tsx gives it the slot); a row opens the
// event (the sentence, the file, the person, what is known about the reading).
const KIND_ICON: Record<string, string> = { files: "pages", people: "users", comments: "msg", requests: "checklist", security: "scan" };
const SURGE = /^surge\b/i;
function PhoneActivity({ room, focus, nav, openFile }: { room: any; focus?: string; nav?: HTMLElement | null; openFile?: (id: string, page?: number) => void }) {
  const { data } = useLoad<any[]>(() => api.get(`/rooms/${room.room.id}/activity`), [room.room.id], `/rooms/${room.room.id}/activity`);
  const [kinds, setKinds] = useState<string[]>([]), [who, setWho] = useState(""), [filtering, setFiltering] = useState(false), [n, setN] = useState(PAGE);
  const [ev, setEv] = useState<any>(null);
  const item = focus && (room.files.find((x: any) => x.id === focus) || room.folders.find((x: any) => x.id === focus));
  const match = (a: any, ks: string[], w: string) => (!ks.length || ks.some(k => KINDS[k].some(p => a.action.startsWith(p))))
    && (!w || (w.startsWith("org:") ? a.actor_org === w.slice(4) : (a.actor || "System") === w)) && (!item || about(a, item.id));
  const rows = (data || []).filter(a => match(a, kinds, who));
  const on = kinds.length + (who ? 1 : 0);
  const kindOf = (a: any) => KIND_NAMES.find(([k]) => KINDS[k].some(p => a.action.startsWith(p)))?.[1] || "";
  const sentence = (a: any) => { const [, text] = describe(a, room); return <><b>{a.actor || "System"}</b> {text.charAt(0).toLowerCase() + text.slice(1)}</>; };
  const fileOf = (a: any) => room.files.find((f: any) => f.id === (a.detail?.file || a.file_id));
  return <div className="pact">
    {nav && createPortal(<span className={on ? "pfon" : undefined}><NavButton icon="filter" label={on ? `Filter, ${on} on` : "Filter"} onClick={() => setFiltering(true)} /></span>, nav)}
    {item && <div className="pfoc"><I n={room.files.some((x: any) => x.id === item.id) ? "pdf" : "folder"} s /><span className="ell">{item.name}</span>
      <button className="link" onClick={() => go(`room/${room.room.id}/activity`)}>Show all</button></div>}
    {on > 0 && data !== null && <div className="plh"><span>{rows.length} of {plural(data.length, "event")}</span><button className="link" onClick={() => { setKinds([]); setWho(""); }}>Clear filters</button></div>}
    {data === null ? <div className="pagew"><Skel n={8} /></div> : !rows.length ? <div className="pempty"><b>Nothing yet</b>{on ? <button className="link" onClick={() => { setKinds([]); setWho(""); }}>Clear filters</button> : "Actions in this room appear here as they happen."}</div>
      : byDay(rows.slice(0, n), a => a.at).map(([day, xs]) => <section key={day} className="pfeed"><h2 className="pfdh">{day}</h2>
        {xs.map(a => { const [, , extra] = describe(a, room), f = fileOf(a), out = a.actor_org && !SURGE.test(a.actor_org);
          return <button key={a.id} className="pfe" onClick={() => setEv(a)}>
            <span className="pfav">{a.actor ? <Avatar name={a.actor} org={a.actor_org} /> : <span className="av t7"><I n="activity" s /></span>}</span>
            <span className="t"><span className="pft">{sentence(a)}</span>
              <small>{[clock(a.at), extra || (out ? a.actor_org : kindOf(a))].filter(Boolean).join(" · ")}</small></span>
            {f && <span className="pffi"><FileIcon name={f.name} s /></span>}</button>; })}
      </section>)}
    {rows.length > n && <button className="prow pmore" onClick={() => setN(x => x + PAGE)}><span className="t"><b className="tint">Show {Math.min(PAGE, rows.length - n)} more</b></span></button>}
    {filtering && <ActFilter data={data || []} kinds={kinds} who={who} count={(ks, w) => (data || []).filter(a => match(a, ks, w)).length}
      onApply={(ks, w) => { setKinds(ks); setWho(w); setN(PAGE); }} onClose={() => setFiltering(false)} />}
    {ev && <EventPage a={ev} room={room} sentence={sentence(ev)} onBack={() => setEv(null)} openFile={openFile}
      onPerson={() => { setKinds([]); setWho(ev.actor || "System"); setEv(null); }} />}
  </div>;
}

/** Filter: KIND (several), WHO (a person or a whole firm), and a button that says how many events it leaves. */
function ActFilter({ data, kinds, who, count, onApply, onClose }: { data: any[]; kinds: string[]; who: string; count: (ks: string[], w: string) => number; onApply: (ks: string[], w: string) => void; onClose: () => void }) {
  const [ks, setKs] = useState(kinds), [w, setW] = useState(who);
  const people = [...new Set(data.map(a => a.actor || "System"))].sort(), orgs = [...new Set(data.map(a => a.actor_org).filter(Boolean))].sort();
  const n = count(ks, w);
  return <Sheet title="Filter" className="pfsh" onClose={onClose} dirty={false} detents={["large"]}
    left={<button className="shbtn" disabled={!ks.length && !w} onClick={() => { setKs([]); setW(""); }}>Reset</button>}
    right={<SheetButton primary onClick={() => onApply(ks, w)}>Done</SheetButton>}
    footer={<SheetButton primary onClick={() => onApply(ks, w)}>{n ? `Show ${plural(n, "event")}` : "No events match"}</SheetButton>}>
    <ListGroup head="Kind">{KIND_NAMES.map(([k, l]) => <ListRow key={k} icon={KIND_ICON[k]} title={l} check={ks.includes(k)} onClick={() => setKs(x => x.includes(k) ? x.filter(y => y !== k) : [...x, k])} />)}</ListGroup>
    <ListGroup head="Who" foot="Pick one person or a whole firm.">
      <PickerRow label="Person or firm" value={w} sheetTitle="Person or firm" onPick={setW}
        options={[["", "Anyone"], ...orgs.map(o => ["org:" + o, `${o}, everyone`] as [string, string]), ...people.map(p => [p, p] as [string, string])]} />
    </ListGroup>
  </Sheet>;
}

/** One event (Wallet transaction detail): the sentence, the file, the person, and what is known about the reading. */
function EventPage({ a, room, sentence, onBack, onPerson, openFile }: { a: any; room: any; sentence: ReactNode; onBack: () => void; onPerson: () => void; openFile?: (id: string, page?: number) => void }) {
  const f = room.files.find((x: any) => x.id === (a.detail?.file || a.file_id)), fo = f && room.folders.find((x: any) => x.id === f.folder_id);
  const reading = useLoad<any[]>(() => f && a.action.startsWith("file.") ? api.get(`/files/${f.id}/reading`) : Promise.resolve([]), [f?.id], null);
  const mine = (reading.data || []).filter((x: any) => x.email === a.actor_email && x.page_no);
  const pages = mine.map((x: any) => x.page_no).sort((x: number, y: number) => x - y), secs = mine.reduce((k: number, x: any) => k + (x.seconds || 0), 0);
  const span = pages.length ? (pages.length === pages[pages.length - 1] - pages[0] + 1 && pages.length > 1 ? `${pages[0]} to ${pages[pages.length - 1]}` : pages.join(", ")) : "";
  const [, , extra] = describe(a, room);
  return <GPage title="" back="Activity" onBack={onBack} className="pevp">
    <div className="pevh">{a.actor ? <Avatar name={a.actor} org={a.actor_org} /> : <span className="av t7"><I n="activity" s /></span>}
      <div><p className="pevt">{sentence}</p><small>{dayLabel(a.at)}, {clock(a.at)}</small></div></div>
    {(f || a.actor) && <ListGroup>
      {f && <ListRow lead={<span className="lric"><FileIcon name={f.name} s /></span>} title={f.name} sub={[fo?.name, pages.length ? `Open at page ${pages[0]}` : "Open"].filter(Boolean).join(" · ")} chevron
        onClick={openFile ? () => openFile(f.id, pages[0]) : undefined} />}
      {a.actor && <ListRow icon="user" title={a.actor} sub={[a.actor_org, "See all their activity"].filter(Boolean).join(" · ")} chevron onClick={onPerson} />}
    </ListGroup>}
    {(span || secs > 0 || extra) && <ListGroup head="Details" foot={span || secs ? "Pages and time are across all of this person's visits to the file." : undefined}>
      {span && <ListRow title="Pages" value={span} />}
      {secs > 0 && <ListRow title="Time on the file" value={dur(secs)} />}
      {extra && <ListRow title="Note" sub={extra} className="pwrap" />}
    </ListGroup>}
  </GPage>;
}
