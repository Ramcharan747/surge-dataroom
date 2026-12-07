import { FileIcon } from "./Share";
import { ReactNode, useState } from "react";
import { actTone, describe, mergeRedactions } from "./Activity";
import { api } from "./api";
import { go } from "./App";
import { needsReply } from "./Comments";
import { STAGES, stageTone } from "./Rooms";
import { ago, Avatar, Clamp, FirmIcon, MidName, daysLeft, fmtDate, I, initials, isoDay, KINDS, LEVELS, ListGroup, ListRow, may, MenuButton, PickerRow, Skel, tone, useAct, useLoad, useToast, when } from "./ui";
import { GPage } from "./RoomPhone";
import { plural } from "./Folders";
import { bidders, StatusIcon, StatusMix, STATUS } from "./Requests";

/** One editable property, HubSpot style: shows the value, becomes a field on click, saves on Enter or leaving. */
function Prop({ label, value, edit, placeholder, children }: { label: string; value?: string | null; edit?: (v: string) => Promise<any>; placeholder?: string; children?: ReactNode }) {
  const [draft, setDraft] = useState<string | null>(null);
  const save = async () => { const v = (draft ?? "").trim(); setDraft(null); if (edit && v !== (value || "")) await edit(v); };
  return <div className="prop"><span className="pl">{label}</span>
    {children ? children : draft !== null ? <input className="inp sm" autoFocus value={draft} placeholder={placeholder} onChange={e => setDraft(e.target.value)} onBlur={save}
      onKeyDown={e => { if (e.key === "Enter") save(); if (e.key === "Escape") setDraft(null); }} />
      : <button className={"pv " + (edit ? "can" : "")} disabled={!edit} onClick={() => setDraft(value || "")}>{value || <span className="faint">{placeholder || "None"}</span>}{edit && <I n="edit" s />}</button>}
  </div>;
}

/** A collapsible section of a side column, HubSpot style. Whether it is open is remembered per person and browser. */
export function Section({ id, title, count, extra, children }: { id: string; title: string; count?: number; extra?: ReactNode; children: ReactNode }) {
  const key = `vdr:sec:${id}`;
  const [open, setOpen] = useState(() => { try { return localStorage.getItem(key) !== "0"; } catch { return true; } });
  const flip = () => { setOpen(!open); try { localStorage.setItem(key, open ? "0" : "1"); } catch { /* private window */ } };
  return <section className={"cs " + (open ? "open" : "")}>
    <div className="csh"><button className="cst" aria-expanded={open} onClick={flip}><I n="chev" s /><span>{title}</span>{count != null && <span className="n">{count}</span>}</button>
      {extra && open && <span className="csx">{extra}</span>}</div>
    {open && <div className="csb">{children}</div>}
  </section>;
}

const protectRows = (r: any): [string, string, string][] => [["eye", "Name on every page", "Each page shows the reader's email, a copy code and the time, light enough to read through."],
  ["scan", "Every copy is traceable", "Hidden marks in each page identify who it was given to, even from a photo or a crop."],
  ["shield", "Pages, never files", "Readers are sent page images. Downloads follow each folder's access level."],
  ["clock", "Paced reading", `A visit can fetch ${r.rules?.page_rate ?? 40} pages a minute. Faster fetching is slowed and flagged.`],
  ["lock", "Idle sign-out", `Everyone is signed out after ${r.rules?.idle_minutes ?? 15} minutes without activity.`]];

type QA = { icon: string; label: string; fn?: () => void; items?: any[] };
const Quick = ({ a }: { a: QA }) => {
  const face = <><span className="qi"><I n={a.icon} /></span><span className="ql">{a.label}</span></>;
  return a.items ? <MenuButton className="qb" label={a.label} items={a.items}>{face}</MenuButton> : <button className="qb" onClick={a.fn}>{face}</button>;
};

/** The left column of a room: what the room is, the few things you do most, and its properties.
 *  It is the same on every tab. */
export function RecordCard({ r, reload, onInvite, onPreview, onUpload, shown = true }: {
  shown?: boolean; r: any; reload: () => void; onInvite: () => void; onPreview: (g: any) => void; onUpload: (folderId: string) => void }) {
  const act = useAct(), toast = useToast();
  const staff = r.is_staff, rid = r.room.id;
  const patch = (body: any, ok: string) => act(() => api.patch(`/rooms/${rid}`, body), ok).then(x => { if (x) reload(); });
  const pub = r.files.filter((f: any) => f.status === "published").length;
  const can = (p: string) => may(r.can, p), edit = can("rooms.settings");
  const upFolders = r.folders.filter((f: any) => staff ? can("files.upload") : f.can_upload);
  const upItems = upFolders.map((f: any) => ({ label: f.name, icon: f.is_inbox ? "inbox" : "folder", fn: () => onUpload(f.id) }));
  const copyLink = () => navigator.clipboard?.writeText(`${location.origin}/#/room/${rid}`).then(() => toast("Link copied. Only people with access to this room can open it."));
  const quick: QA[] = staff ? [
    ...(upItems.length ? [{ icon: "upload", label: "Upload", items: upItems }] : []),
    ...(can("people.invite") ? [{ icon: "userplus", label: "Invite", fn: onInvite }] : []),
    { icon: "msg", label: can("questions.answer") ? "Comment" : "Comments", fn: () => go(`room/${rid}/comments`) },
    { icon: "eye", label: "Preview", items: r.groups.length ? r.groups.map((g: any) => ({ label: `As ${g.name}`, icon: "eye", hint: `${g.people} ${g.people === 1 ? "person" : "people"}`, fn: () => onPreview(g) }))
      : [{ label: can("people.invite") ? "No groups yet. Invite people first." : "No groups yet", fn: can("people.invite") ? onInvite : () => {} }] },
  ] : [
    { icon: "msg", label: "Ask Surge", fn: () => go(`room/${rid}/comments`) },
    ...(upItems.length ? [{ icon: "upload", label: "Send files", items: upItems }] : []),
  ];
  const ends = staff ? null : r.access_ends_at;
  return <aside className={"rcol l " + (shown ? "" : "off")} aria-hidden={!shown}><div className="rin">
    <div className="hl">
      <div className="hlt">{staff ? <button className="link back" onClick={() => go("")}><I n="chev" s />Rooms</button> : <span className="faint">Shared by Surge</span>}<span className="grow" />
        {staff && <MenuButton className="btn sm" items={[can("people.invite") && { label: "Invite people", icon: "userplus", fn: onInvite }, { label: "Copy link to this room", icon: "link", fn: copyLink },
          can("oversight.activity") && { label: "Activity", icon: "activity", fn: () => go(`room/${rid}/activity`) }, { label: "Room settings", icon: "gear", fn: () => go(`room/${rid}/settings`) },
          can("oversight.trace") ? "-" as const : null, can("oversight.trace") && { label: "Trace a leaked copy", icon: "scan", fn: () => go("trace") }]}>Actions<I n="down" s /></MenuButton>}</div>
      <span className={"rchip lg t" + tone(r.room.name)}>{initials(r.room.name)}</span>
      <h1 className="hln">{r.room.name}</h1>
      <div className="hls">{staff ? <>{KINDS[r.room.kind] || "Deal room"}{r.room.stage && <> · {r.room.stage}</>}</>
        : ends ? `Your access ends ${fmtDate(ends)}` : "Surge Private Equity"}</div>
      <div className="qa">{quick.map(a => <Quick key={a.label} a={a} />)}</div>
    </div>
    {staff ? <>
      <Section id="about" title="About this room">
        <Prop label="Name" value={r.room.name} edit={edit ? (v => v ? patch({ name: v }, "Renamed.") : Promise.resolve()) : undefined} />
        <Prop label="Stage"><select className="inp sm" value={r.room.stage || ""} disabled={!edit} title={edit ? undefined : "Your role cannot change room settings"} onChange={e => patch({ stage: e.target.value }, `Stage set to ${e.target.value}.`)}>
          {STAGES.map(s => <option key={s}>{s}</option>)}</select></Prop>
        <Prop label="Type" value={KINDS[r.room.kind] || "Deal room"} />
        <Prop label="Portal deal" value={r.room.portal_deal_id} placeholder="Not linked" edit={!edit ? undefined : v => patch({ portal_deal_id: v }, v ? `Linked to ${v}. The room only sends events to it.` : "Unlinked from the portal.")} />
        <Prop label="Files" value={`${pub} published of ${r.files.length}`} />
        <Prop label="Created" value={`${fmtDate(r.room.created_at)}${r.room.created_by_name ? ` by ${r.room.created_by_name}` : ""}`} />
      </Section>
      <Section id="protect" title="Protection">
        {protectRows(r).map(([ic, t, d]) =>
          <div key={t} className="fact"><I n={ic} s /><span><b>{t}</b><small>{d}</small></span></div>)}
      </Section>
      <RoomRules r={r} />
    </> : <Section id="mine" title="Your access">
      {r.folders.map((f: any) => <div key={f.id} className="fact"><I n={f.is_inbox || !f.my_level ? "inbox" : "folder"} s />
        <span><b className="ell">{f.name}</b><small>{f.can_upload && !f.my_level ? "You can send files here" : LEVELS[f.my_level || "view"]}</small></span></div>)}
      {!r.folders.length && <div className="mute">Surge has not shared a folder with you yet.</div>}
      <div className="faint hint2">Every page you open shows your email and the time. Surge sees which documents you open.</div>
    </Section>}
  </div></aside>;
}

const mini = (f: any) => f.status === "published" ? "Published" : f.status === "review" ? "To review" : f.status === "blocked" ? "Held" : f.status === "checking" ? "Preparing" : "Unpublished";

/** Beside the Overview: the records a room is linked to, as HubSpot shows a contact's companies and deals. Staff only. */
export function Associations({ r, threads, firms, open, onInvite, onPreview, onUpload }: {
  r: any; threads: any[]; firms: any[] | null; open: (id: string, page?: number, side?: string) => void; onInvite: () => void; onPreview: (g: any) => void; onUpload: (folderId: string) => void }) {
  const rid = r.room.id, staff = r.is_staff;
  const waiting = threads.filter(needsReply);
  const recent = [...r.files].filter((f: any) => staff || f.status === "published")
    .sort((a: any, b: any) => +new Date(b.updated_at || b.created_at) - +new Date(a.updated_at || a.created_at)).slice(0, 8);
  const can = (p: string) => may(r.can, p);
  const firstFolder = r.folders.find((f: any) => !f.is_inbox && (staff ? can("files.upload") : f.can_upload));
  const fileRows = recent.map((f: any) => <button key={f.id} className="arow" onClick={() => open(f.id)} disabled={["blocked", "checking"].includes(f.status)}>
    <FileIcon kind={f.kind} name={f.name} /><span className="t"><MidName name={f.name} />
      <small>{staff ? `${mini(f)} · ` : ""}{f.version > 1 ? `updated ${ago(f.updated_at)}` : `added ${ago(f.created_at)}`}</small></span></button>);
  return <>
    <Section id="a-firms" title="Firms" count={firms?.length} extra={can("people.invite") ? <button className="link" onClick={onInvite}><I n="plus" s />Invite</button> : undefined}>
      {firms === null ? <Skel n={2} /> : !firms.length ? <div className="mute">No outside firms yet.</div> : <Clamp>{firms.map(f => <div key={f.id} className="arow st">
        <FirmIcon id={f.id} name={f.name} /><span className="t"><span className="ell">{f.name}</span>
          <small>{f.people_in} of {f.people} in{f.documents_opened === null ? "" : f.documents_opened ? ` · opened ${f.documents_opened}, ${ago(f.last_seen)}` : " · nothing opened yet"}</small></span></div>)}</Clamp>}
    </Section>
    <Section id="a-groups" title="Groups" count={r.groups.length} extra={<button className="link" onClick={() => go(`room/${rid}/access`)}>{can("people.access") ? "Manage" : "View"}</button>}>
      <Clamp>{r.groups.map((g: any) => { const fs = (r.effective || r.perms).filter((p: any) => p.group_id === g.id && p.level && p.level !== "none" && !(r.folders.find((f: any) => f.id === p.folder_id)?.parent_id)), d = daysLeft(g.access_ends_at);
        return <div key={g.id} className="arow st"><span className={"ati t" + tone(g.name)}><I n="users" s /></span><span className="t"><span className="ell">{g.name}</span>
          <small>{g.people} {g.people === 1 ? "person" : "people"} · {fs.length ? `${fs.length} ${fs.length === 1 ? "folder" : "folders"}` : "no folders yet"} · {g.access_ends_at ? (d > 0 ? `ends in ${d} days` : "ended") : "no end date"}</small></span>
          <button className="btn sm ic ghost" title={`See what ${g.name} sees`} aria-label={`See what ${g.name} sees`} onClick={() => onPreview(g)}><I n="eye" /></button></div>; })}</Clamp>
      {!r.groups.length && <div className="mute">{can("people.invite") ? "Invite people to create the first group." : "No groups yet."}</div>}
    </Section>
    <Section id="a-files" title="Files" count={r.files.length} extra={<>{firstFolder && <button className="link" onClick={() => onUpload(firstFolder.id)}><I n="plus" s />Upload</button>}
      <button className="link" onClick={() => go(`room/${rid}/files`)}>View all</button></>}>
      {recent.length ? <Clamp>{fileRows}</Clamp> : <div className="mute">No files yet.</div>}</Section>
    <Section id="a-q" title="Waiting for a reply" count={waiting.length} extra={<button className="link" onClick={() => go(`room/${rid}/comments`)}>View all</button>}>
      <Clamp>{waiting.slice(0, 8).map((t: any) => { const last = t.comments[t.comments.length - 1], f = r.files.find((x: any) => x.id === t.file_id);
        return <button key={t.id} className="arow" onClick={() => t.file_id ? open(t.file_id, t.page_no || undefined, "comments") : go(`room/${rid}/comments/${t.id}`)}>
          <Avatar name={last.author} org={last.org} /><span className="t"><span className="ell">{last.body}</span><small>{last.author} · {f ? f.name : "Room"} · {ago(last.at)}</small></span></button>; })}</Clamp>
      {!waiting.length && <div className="mute">Every question has an answer.</div>}
    </Section>
  </>;
}

type Item = { icon: string; tone?: string; text: ReactNode; sub?: string; action?: [string, () => void] };

/** What the Overview shows, worked out once for the desktop and the phone. */
function useOverview(r: any, threads: any[], firms: any[] | null, open: (id: string, page?: number, side?: string) => void, loading?: boolean) {
  const rid = r.room.id;
  const people = useLoad<any[]>(() => api.get(`/rooms/${rid}/people`), [rid, r], `/rooms/${rid}/people`);
  const oversee = may(r.can, "oversight.activity");      // activity and flags are oversight; without it they are not asked for
  const acts = useLoad<any[]>(() => oversee ? api.get(`/rooms/${rid}/activity`) : Promise.resolve([]), [rid, r, oversee], oversee ? `/rooms/${rid}/activity` : null);
  const flags = useLoad<any[]>(() => oversee ? api.get(`/rooms/${rid}/flags`) : Promise.resolve([]), [rid, r, oversee], oversee ? `/rooms/${rid}/flags` : null);
  // the bidders' request lists (Requests.tsx), so the Overview shows where diligence stands
  const rqTotal = r.request_counts?.total || 0;
  const reqs = useLoad<any>(() => rqTotal ? api.get(`/rooms/${rid}/request-list`) : Promise.resolve({ requests: [] }), [rid, r, rqTotal], rqTotal ? `/rooms/${rid}/request-list` : null);
  const bids = bidders(reqs.data?.requests || []);
  const rqAll = bids.flatMap(b => b.rows), rqDone = bids.reduce((n, b) => n + b.done, 0);
  const ps = people.data || [];
  const waiting = threads.filter(needsReply);
  const review = r.files.filter((f: any) => f.status === "review"), ready = r.files.filter((f: any) => f.status === "unpublished");
  const notIn = ps.filter(p => p.status === "invited" || (p.status === "active" && !p.terms_accepted_at));
  const ending = ps.filter(p => p.status === "active" && daysLeft(p.access_ends_at) > 0 && daysLeft(p.access_ends_at) <= 7);
  const emptyGroups = r.groups.filter((g: any) => !(r.effective || r.perms).some((p: any) => p.group_id === g.id && p.level && p.level !== "none"));
  const items: Item[] = [
    ...waiting.map((t: any): Item => { const last = t.comments[t.comments.length - 1], f = r.files.find((x: any) => x.id === t.file_id);
      return { icon: "msg", tone: "b", text: <><b>{last.author}</b> ({last.org}) asked: “{last.body.length > 90 ? last.body.slice(0, 90) + "…" : last.body}”</>,
        sub: `${f ? `${f.name}${t.page_no ? `, page ${t.page_no}` : ""}` : "Room question"} · ${ago(last.at)}`,
        action: ["Answer", () => t.file_id ? open(t.file_id, t.page_no || undefined, "comments") : go(`room/${rid}/comments/${t.id}`)] }; }),
    ...bids.filter(b => b.overdue.length).map((b: any): Item => ({ icon: "clock", tone: "r",
      text: <><b>{plural(b.overdue.length, `${b.org} request`)}</b> {b.overdue.length === 1 ? "is" : "are"} overdue</>,
      sub: b.overdue.slice(0, 3).map((q: any) => `${q.number} ${q.title}`).join(", ") + (b.overdue.length > 3 ? ` and ${b.overdue.length - 3} more` : ""),
      action: ["Open", () => go(`room/${rid}/requests`)] })),
    ...bids.flatMap((b: any) => b.reopened.map((q: any): Item => ({ icon: "msg", tone: "b",
      text: <><b>{b.org}</b> reopened {q.number} {q.title}</>, sub: "They want more before accepting it.", action: ["Open", () => go(`room/${rid}/requests/${q.id}`)] }))),
    ...(flags.data || []).map((f: any): Item => ({ icon: "shield", tone: "r", text: <><b>{f.name}</b> ({f.org}): {f.reasons.join("; ")}</>,
      sub: `${f.file} · visit ${fmtDate(f.started_at)} · ${f.pages_fetched} pages fetched, ${f.seconds ? `${Math.round(f.seconds / 60)} min on screen` : "none on screen"}${f.addresses > 1 ? ` · ${f.addresses} addresses` : ""}. A flag is a reason to look, not proof.`,
      action: ["Manage", () => go(`room/${rid}/people`)] })),
    ...r.files.filter((f: any) => f.status === "blocked").map((f: any): Item => ({ icon: "alert", tone: "r", text: <><b>{f.name}</b> is held</>,
      sub: `${(f.block_reason || "It failed the file checks").replace(/\.$/, "")}. Nobody can open it. Delete it, or upload a clean copy.`, action: ["Review", () => go(`room/${rid}/files/${f.id}`)] })),
    ...review.map((f: any): Item => ({ icon: "inbox", tone: "b", text: <><b>{f.name}</b> was sent by an outside person</>, sub: "Passed the checks. Move it to its folder and publish it there.", action: ["Review", () => go(`room/${rid}/files/${f.id}`)] })),
    ...emptyGroups.map((g: any): Item => ({ icon: "shield", tone: "a", text: <><b>{g.name}</b> cannot see any folder yet</>, sub: `${g.people} ${g.people === 1 ? "person" : "people"} would sign in to an empty room`, action: ["Set access", () => go(`room/${rid}/access`)] })),
    ...ending.map((p: any): Item => ({ icon: "clock", tone: "a", text: <><b>{p.name}</b>'s access ends {fmtDate(p.access_ends_at)}</>, sub: `${p.org} · ${p.group}`, action: ["Manage", () => go(`room/${rid}/people`)] })),
    ...(ready.length ? [{ icon: "eye", text: ready.length === 1 ? <><b>{ready[0].name}</b> passed the checks and is not published</> : <><b>{ready.length} files</b> passed the checks and are not published</>, sub: ready.length === 1 ? undefined : ready.slice(0, 3).map((f: any) => f.name).join(", "), action: [ready.length === 1 ? "Review" : "Open files", () => go(`room/${rid}/files${ready.length === 1 ? "/" + ready[0].id : ""}`)] } as Item] : []),
    ...(notIn.length ? [{ icon: "userplus", text: <><b>{notIn.length} invited {notIn.length === 1 ? "person has" : "people have"}</b> not entered yet</>, sub: notIn.slice(0, 3).map(p => p.name).join(", "), action: ["People", () => go(`room/${rid}/people`)] } as Item] : []),
  ];
  const waitTiles = loading || people.data === null || firms === null;   // never show a 0 that is really "not loaded yet"
  const tiles: [string, ReactNode, string][] = [
    ["Waiting on Surge", waiting.length + review.length, waiting.length || review.length ? `${waiting.length} ${waiting.length === 1 ? "question" : "questions"} · ${review.length} ${review.length === 1 ? "upload" : "uploads"}` : "All answered"],
    ["Published files", `${r.files.filter((f: any) => f.status === "published").length} / ${r.files.length}`, `${r.folders.length} folders`],
    ["People inside", `${ps.filter(p => p.status === "active" && p.terms_accepted_at).length} / ${ps.length}`, `${notIn.length} not entered yet`],
    ["Firms", (firms || []).length, oversee ? `${(firms || []).filter(f => f.last_seen).length} have opened documents` : `${ps.length} ${ps.length === 1 ? "person" : "people"} invited`],
  ];
  const raw = { waiting, review, ready, notIn, ending, emptyGroups, flags: flags.data || [], blocked: r.files.filter((f: any) => f.status === "blocked"), ps };
  return { rid, people, oversee, acts, rqTotal, reqs, bids, rqAll, rqDone, items, waitTiles, tiles, raw };
}

/** A room at a glance for the Surge team: what needs doing, who is engaged, what happened lately. */
export function OverviewTab({ r, threads, firms, open, loading }: { r: any; threads: any[]; firms: any[] | null; open: (id: string, page?: number, side?: string) => void; loading?: boolean; reload: () => void }) {
  const { rid, people, oversee, acts, rqTotal, reqs, bids, rqAll, rqDone, items, waitTiles, tiles } = useOverview(r, threads, firms, open, loading);
  return <div className="ov">
    <div className="ovmain">
      <div className="tiles">{tiles.map(([l, v, s]) => <div key={l} className="tile"><span className="tl">{l}</span>{waitTiles ? <Skel kind="tile" n={1} /> : <><b className="num">{v}</b><small>{s}</small></>}</div>)}</div>
      <div className="card"><h2>Needs attention<span className="n">{items.length}</span></h2>
        {people.data === null ? <div className="pad"><Skel n={3} /></div> : items.length ? <Clamp>{items.map((it, k) => <div key={k} className="att">
          <span className={"ai " + (it.tone === "r" ? "r" : it.icon === "msg" ? "t0" : it.icon === "inbox" ? "t1" : it.icon === "clock" ? "t3" : it.icon === "userplus" ? "t6" : it.icon === "eye" ? "t2" : "t7")}><I n={it.icon} /></span><span className="t"><span>{it.text}</span>{it.sub && <small>{it.sub}</small>}</span>
          {it.action && <button className="btn sm" onClick={it.action[1]}>{it.action[0]}</button>}</div>)}</Clamp>
          : <div className="pad mute"><I n="check" s /> Nothing needs you in this room right now.</div>}
      </div>
      <div className="card"><h2>Requests{rqAll.length > 0 && <span className="n">{rqDone} of {rqAll.length} completed</span>}<button className="link" onClick={() => go(`room/${rid}/requests`)}>Open requests</button></h2>
        {!rqTotal ? <div className="pad mute">No request lists yet. Import a bidder's list on the Requests tab.</div>
          : reqs.error ? <div className="pad mute">Requests could not be loaded.</div>
          : reqs.data === null ? <div className="pad"><Skel n={2} /></div>
          : <><Clamp>{bids.map((b: any) => { const n = b.rows.length, withUs = b.rows.filter((q: any) => q.status === "open" || q.status === "in_progress").length;
              return <div key={b.id} className="rqov"><FirmIcon id={b.id} name={b.org} />
                <span className="t"><b>{b.org}</b><small>{plural(withUs, "request")} with Surge{b.submitted ? ` · ${b.submitted} waiting on ${b.org} to accept` : ""}
                  {b.overdue.length > 0 && <> · <span className="od">{b.overdue.length} overdue</span></>}</small></span>
                <StatusMix rows={b.rows} /><span className="pct">{Math.round(100 * b.done / n)}%</span>
                <button className="btn sm" onClick={() => go(`room/${rid}/requests`)}>Open</button></div>; })}</Clamp>
            <div className="rqkey">{["open", "in_progress", "submitted", "completed", "na"].map(k => { const c = rqAll.filter((q: any) => q.status === k).length;
              return c ? <span key={k}><StatusIcon s={k} />{STATUS[k]} {c}</span> : null; })}</div></>}
      </div>
      {oversee && <div className="card"><h2>Recent activity<button className="link" onClick={() => go(`room/${rid}/activity`)}>See all</button></h2>
        {acts.data === null ? <div className="pad"><Skel n={5} /></div> : !acts.data.length ? <div className="pad mute">Nothing yet.</div> :
          <div className="tl2"><Clamp>{mergeRedactions(acts.data).slice(0, 10).map((a: any) => { const [ic, text, sub] = describe(a, r); return <div key={a.id} className="tle">
            <span className={"ti " + actTone(a.action)}><I n={ic} s /></span><span className="t"><span><b>{a.actor || "System"}</b> {text.charAt(0).toLowerCase() + text.slice(1)}</span>{sub && <small>{sub}</small>}</span>
            <span className="faint nw">{ago(a.at)}</span></div>; })}</Clamp></div>}
      </div>}
    </div>
  </div>;
}

/** The rules set in this room's Settings tab, in one place on the record card. */
function ruleRows(r: any): [string, string, string][] {
  const rm = r.room, closed = rm.closed_at && new Date(rm.closed_at) <= new Date();
  return [
    ["lock", "Status", closed ? `Closed since ${fmtDate(rm.closed_at)}. Nobody outside Surge can enter.` : rm.closed_at ? `Open. Closes by itself on ${fmtDate(rm.closed_at)}.` : "Open"],
    ["shield", "Confidentiality terms", rm.own_terms ? "This room's own text" : "The default text from Settings"],
    ["msg", "Questions", rm.qa_enabled === false ? "Off. Outside people can read earlier ones only." : "On for groups allowed to comment and ask, set on the Access tab."],
    ["clock", "New groups", `${r.access_days ?? 30} days of access${rm.default_access_days ? ", this room's own length" : ""}`],
  ];
}
function RoomRules({ r }: { r: any }) {
  const rm = r.room, rows = ruleRows(r);
  return <Section id="rules" title="Room rules" extra={<button className="link" onClick={() => go(`room/${rm.id}/settings`)}>{may(r.can, "rooms.settings") ? "Change" : "View"}</button>}>
    {rows.map(([ic, t, d]) => <div key={t} className="fact"><I n={ic} s /><span><b>{t}</b><small>{d}</small></span></div>)}
  </Section>;
}

// ---------------------------------------------------------------- the Overview on a phone (Figma group 4, 14 Nov 2026)
// No number tiles (Ram). Needs attention is one row per fact with its oldest item, then each bidder's
// requests, then Activity and People. About, Protection and Room rules sit in the nav bar's ⋯ (Room.tsx).
export type OvPage = null | "about" | "protect" | "rules";
type Fact = { icon: string; red?: boolean; title: string; sub?: string; go: () => void };

export function PhoneOverview({ r, threads, firms, open, loading, reload, page, setPage }: { r: any; threads: any[]; firms: any[] | null; open: (id: string, page?: number, side?: string) => void; loading?: boolean; reload: () => void; page: OvPage; setPage: (p: OvPage) => void }) {
  const { rid, people, oversee, acts, rqTotal, reqs, bids, raw } = useOverview(r, threads, firms, open, loading);
  const close = () => setPage(null);
  const can = (p: string) => may(r.can, p), edit = can("rooms.settings");
  const act = useAct();
  const rm = r.room;
  const { waiting, review, ready, notIn, ending, emptyGroups, flags, blocked, ps } = raw;
  const oldest = <T,>(xs: T[], at: (x: T) => string) => [...xs].sort((a, b) => at(a).localeCompare(at(b)))[0];
  const facts: Fact[] = [];
  if (waiting.length) { const t: any = oldest(waiting, (x: any) => x.comments[x.comments.length - 1].at), last = t.comments[t.comments.length - 1];
    facts.push({ icon: "msg", title: `${plural(waiting.length, "question")} ${waiting.length === 1 ? "needs" : "need"} a reply`, sub: `Oldest from ${last.author}, ${ago(last.at)}`, go: () => go(`room/${rid}/comments`) }); }
  const overdue = bids.flatMap((b: any) => b.overdue.map((q: any) => ({ ...q, org: b.org })));
  if (overdue.length) { const q = overdue[0];
    facts.push({ icon: "clock", red: true, title: `${plural(overdue.length, "request")} ${overdue.length === 1 ? "is" : "are"} overdue`, sub: `${q.org} · ${q.number} ${q.title}`, go: () => go(`room/${rid}/requests`) }); }
  const reopened = bids.flatMap((b: any) => b.reopened.map((q: any) => ({ ...q, org: b.org })));
  if (reopened.length) facts.push({ icon: "msg", title: `${plural(reopened.length, "request")} reopened`, sub: `${reopened[0].org} · ${reopened[0].number} ${reopened[0].title}`, go: () => go(`room/${rid}/requests/${reopened[0].id}`) });
  if (review.length) { const f = review[0], fo = r.folders.find((x: any) => x.id === f.folder_id);
    facts.push({ icon: "upload", title: `${plural(review.length, "upload")} to review`, sub: [fo?.name, f.name].filter(Boolean).join(" · "), go: () => go(`room/${rid}/files${review.length === 1 ? "/" + f.id : ""}`) }); }
  if (blocked.length) facts.push({ icon: "alert", red: true, title: `${plural(blocked.length, "file is", "files are")} held`, sub: `${blocked[0].name} · nobody can open it`, go: () => go(`room/${rid}/files/${blocked[0].id}`) });
  if (flags.length) facts.push({ icon: "shield", title: `${plural(flags.length, "visit")} flagged`, sub: `${flags[0].name} (${flags[0].org}) · ${flags[0].file}`, go: () => go(`room/${rid}/people`) });
  // access ending within a week, one row per firm with its soonest date
  const byOrg = new Map<string, any[]>(); for (const p of ending) byOrg.set(p.org, [...(byOrg.get(p.org) || []), p]);
  for (const [org, xs] of byOrg) { const d = oldest(xs, (x: any) => x.access_ends_at).access_ends_at, n = daysLeft(d);
    facts.push({ icon: "alert", title: `${org} access ends ${n <= 1 ? "tomorrow" : `in ${n} days`}`, sub: `${fmtDate(d).replace(/ \d{4}$/, "")} · ${plural(xs.length, "person", "people")}`, go: () => go(`room/${rid}/people`) }); }
  for (const g of emptyGroups) facts.push({ icon: "key", title: `${g.name} cannot see any folder`, sub: `${plural(g.people, "person", "people")} would sign in to an empty room`, go: () => go(`room/${rid}/access`) });
  if (ready.length) facts.push({ icon: "eye", title: `${plural(ready.length, "file is", "files are")} ready to publish`, sub: ready.slice(0, 2).map((f: any) => f.name).join(", "), go: () => go(`room/${rid}/files${ready.length === 1 ? "/" + ready[0].id : ""}`) });
  if (notIn.length) facts.push({ icon: "userplus", title: `${plural(notIn.length, "person has", "people have")} not entered yet`, sub: notIn.slice(0, 3).map((p: any) => p.name).join(", "), go: () => go(`room/${rid}/people`) });
  const today = isoDay(new Date().toISOString()), nToday = (acts.data || []).filter((a: any) => isoDay(a.at) === today).length;
  const nFirms = new Set(ps.map((p: any) => p.org)).size;
  return <div className="pov2">
    <ListGroup head="Needs attention">
      {people.data === null ? <div className="pskel"><Skel n={3} /></div>
        : !facts.length ? <ListRow title="Nothing needs you" className="pnone" />
        : facts.map(f => <ListRow key={f.title} icon={f.icon} title={f.title} sub={f.sub} chevron onClick={f.go} className={"patt" + (f.red ? " pred" : "")} />)}
    </ListGroup>

    {rqTotal > 0 && <ListGroup head="Requests by bidder">
      {reqs.error ? <ListRow title="Requests could not be loaded" />
        : reqs.data === null ? <div className="pskel"><Skel n={2} /></div>
        : bids.map((b: any) => <ListRow key={b.id} icon="building" chevron onClick={() => go(`room/${rid}/requests`)} className="prq" title={b.org}
            sub={<>{b.done} of {b.rows.length} done{b.overdue.length > 0 && <> · <span className="od">{b.overdue.length} overdue</span></>}</>} />)}
    </ListGroup>}

    <ListGroup head="In this room">
      {oversee && <ListRow icon="activity" title="Activity" value={acts.data === null ? undefined : `${nToday} today`} chevron onClick={() => go(`room/${rid}/activity`)} />}
      <ListRow icon="users" title="People" value={people.data === null ? undefined : `${ps.length} in ${plural(nFirms, "firm")}`} chevron onClick={() => go(`room/${rid}/people`)} />
    </ListGroup>

    {page === "about" && <GPage title="About this room" back={rm.name} onBack={close}>
      <ListGroup>
        <ListRow title="Name" value={rm.name} />
        <ListRow title="Type" value={KINDS[rm.kind] || "Deal room"} />
        {edit ? <PickerRow label="Stage" value={rm.stage || ""} options={STAGES.map(x => [x, x] as [string, string])}
            onPick={v => act(() => api.patch(`/rooms/${rid}`, { stage: v }), `Stage set to ${v}.`).then(x => { if (x) reload(); })} />
          : <ListRow title="Stage" value={rm.stage || "None"} />}
        <ListRow title="Portal deal" value={rm.portal_deal_id || "Not linked"} />
      </ListGroup>
      <ListGroup>
        <ListRow title="Files" value={`${r.files.filter((f: any) => f.status === "published").length} published of ${r.files.length}`} />
        <ListRow title="Created" value={fmtDate(rm.created_at)} sub={rm.created_by_name ? `By ${rm.created_by_name}` : undefined} />
      </ListGroup>
      <ListGroup foot={edit ? "The name and the portal deal are changed in Room settings." : undefined}>
        <ListRow icon="gear" title="Room settings" chevron onClick={() => go(`room/${rid}/settings`)} /></ListGroup>
    </GPage>}
    {page === "protect" && <GPage title="Protection" large sub="What every reader gets in this room" back={rm.name} onBack={close}>
      {protectFacts(r).map(([t, v, d, to]) => <ListGroup key={t} foot={d}>
        <ListRow title={t} value={v} chevron={!!to} onClick={to ? () => go(to) : undefined} /></ListGroup>)}
    </GPage>}
    {page === "rules" && <GPage title="Room rules" back={rm.name} onBack={close}>
      <ListGroup>{ruleRows(r).map(([ic, t, d]) => <ListRow key={t} icon={ic} title={t} sub={d} className="pwrap" />)}</ListGroup>
      <ListGroup><ListRow icon="gear" title={edit ? "Change in Room settings" : "See Room settings"} chevron onClick={() => go(`room/${rid}/settings`)} /></ListGroup>
    </GPage>}
  </div>;
}
// Protection on a phone: each protection with its value, and one sentence under it (iOS Settings, Privacy)
const protectFacts = (r: any): [string, string, string, string?][] => [
  ["Name on every page", "On", "Each page shows the reader's email, a copy code and the time, light enough to read through."],
  ["Every copy is traceable", "On", "Hidden marks in each page identify who it was given to, even from a photo or a crop."],
  ["Pages, never files", "On", "Readers are sent page images. Downloads follow each folder's access level."],
  ["Paced reading", `${r.rules?.page_rate ?? 40} pages a minute`, "Faster fetching is slowed and flagged."],
  ["Idle sign-out", `${r.rules?.idle_minutes ?? 15} minutes`, "Change it in Settings, Security and sign-in.", "settings/security"],
];
