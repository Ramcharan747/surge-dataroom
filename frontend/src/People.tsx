import { useMemo, useRef, useState } from "react";
import { api } from "./api";
import { PhoneRoomTeam, RoomTeam } from "./Roles";
import { AccessPick, buildTree, FNode, inheritOf, ownOf, reachOf, shownNum } from "./Folders";
import { FileIcon } from "./fileicons";
import { go } from "./App";
import { ActionSheet, isoDay, MenuItem, Segmented, ago, Avatar, confirmBox, PickerRow, Sheet, daysLeft, Empty, FilterButton, filterCount, FilterGroup, FilterSheet, FilterValue, FirmIcon, fmtDate, I, LEVELS, ListGroup, ListRow, may, MenuButton, Modal, NavButton, Pill, plural, Skel, useAct, useLoad, usePhone } from "./ui";
import { clock, DateRow, dayLabel, GPage, SwitchRow } from "./RoomPhone";
import { WithWhoSeesWhat } from "./Grid";   // package J: Who sees what under Access (B12)

const PERSONAL = ["gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "icloud.com", "proton.me"];
const status = (p: any): [any, string] => p.status === "paused" ? ["r", "Paused"] : p.status === "invited" || !p.terms_accepted_at ? ["a", "Invited, has not entered"] : daysLeft(p.access_ends_at) <= 0 ? ["a", "Access ended"] : ["g", "Active"];
/** What a group can open right now, from the room data staff already have. */
export function groupSees(room: any, groupId: string) {
  const lv = (f: string) => (room.effective || room.perms || []).find((p: any) => p.folder_id === f && p.group_id === groupId)?.level;
  const folders = buildTree(room.folders, room.files).flat.map(f => ({ ...f, level: lv(f.id) })).filter((f: any) => f.level && f.level !== "none");
  const files = room.files.filter((x: any) => x.status === "published" && folders.some((f: any) => f.id === x.folder_id && f.level !== "upload"));
  return { folders, files };
}

type TabP = { room: any; reload: () => void; onInvite: (groupId?: string) => void; onPreview: (g: any) => void };
export const PeopleTab = (p: TabP) => usePhone() ? <PhonePeople {...p} /> : <DeskPeople {...p} />;
function DeskPeople({ room, reload, onInvite, onPreview }: TabP) {
  const people = useLoad<any[]>(() => api.get(`/rooms/${room.room.id}/people`), [room.room.id, room], `/rooms/${room.room.id}/people`);
  const [q, setQ] = useState(""), [f, setF] = useState("all"), [open, setOpen] = useState<string | null>(null);
  const act = useAct();
  const invite = may(room.can, "people.invite"), manage = may(room.can, "people.access"), oversee = may(room.can, "oversight.activity");
  const list = (people.data || []).filter(p => (f === "all" || status(p)[1].toLowerCase().startsWith(f)) && `${p.name} ${p.email} ${p.org}`.toLowerCase().includes(q.toLowerCase()));
  const sel = (people.data || []).find(p => p.id === open);
  const change = async (p: any, body: any, ok: string) => { if (await act(() => api.patch(`/memberships/${p.id}`, body), ok)) { people.reload(); reload(); } };
  const actions = (p: any) => [
    p.status === "paused" ? { label: "Resume access", icon: "play", fn: () => change(p, { status: "active" }, `${p.name} can sign in to this room again.`) }
      : { label: "Pause access now", icon: "pause", fn: () => change(p, { status: "paused" }, `${p.name} is cut off now, including any document they have open.`) },
    { label: "Extend access 30 days", icon: "clock", fn: () => change(p, { extend_days: 30 }, `${p.name}'s access extended by 30 days.`) },
    "-" as const,
    { label: "Remove from room", icon: "trash", danger: true, fn: () => { setOpen(null); change(p, { status: "removed" }, `${p.name} removed. Their past activity stays in the log.`); } }];
  return <>
    <div className="pagew" style={{ flex: 1 }}><div className="pcol">
      <div style={{ display: "flex", gap: 10, alignItems: "center", marginBottom: 14 }}>
        <label className="find" style={{ width: 240 }}><I n="search" /><input placeholder="Search people or firms" value={q} onChange={e => setQ(e.target.value)} /></label>
        <div className="seg">{[["all", "All"], ["active", "Active"], ["invited", "Invited"], ["paused", "Paused"]].map(([k, l]) => <button key={k} className={f === k ? "on" : ""} onClick={() => setF(k)}>{l}</button>)}</div>
        <span className="grow" />{invite && <button className="btn dark" onClick={() => onInvite()}><I n="userplus" />Invite people</button>}
      </div>
      {people.data === null ? <div className="card"><div className="pad"><Skel n={5} /></div></div> : room.groups.map((g: any) => { const rows = list.filter(p => p.group_id === g.id), sees = groupSees(room, g.id), firms = new Set(rows.map(p => p.org)).size;
        if ((q || f !== "all") && !rows.length) return null;
        return <div key={g.id} className="gsec">
          <div className="gsech"><b>{g.name}</b>
            <span className="mute">{rows.length} {rows.length === 1 ? "person" : "people"}{firms > 1 ? ` from ${firms} firms` : ""} · can open {sees.files.length} {sees.files.length === 1 ? "file" : "files"} in {sees.folders.length} {sees.folders.length === 1 ? "folder" : "folders"} · access ends {fmtDate(g.access_ends_at)}</span>
            <span className="grow" /><button className="btn sm" onClick={() => onPreview(g)}><I n="eye" />What they see</button>
            {invite && <button className="btn sm" onClick={() => onInvite(g.id)}><I n="userplus" />Invite to this group</button>}</div>
          <div className="card">{rows.length ? <table className="dt"><thead><tr><th>Person</th><th>Firm</th><th>Status</th>{oversee && <th>Last opened a document</th>}<th>Access ends</th><th style={{ width: 44 }} /></tr></thead><tbody>
            {rows.map(p => { const [tone, label] = status(p); return <tr key={p.id} className={"pr " + (open === p.id ? "on" : "")} onClick={() => setOpen(open === p.id ? null : p.id)}>
              <td><span className="who"><Avatar name={p.name} org={p.org} /><span className="t"><span style={{ fontWeight: 500 }}>{p.name}</span><small>{p.email}</small></span></span></td>
              <td>{p.org}</td><td><Pill tone={tone}>{label}</Pill></td>{oversee && <td className="mute">{p.last_opened ? ago(p.last_opened) : "Not yet"}</td>}
              <td className="mute">{fmtDate(p.access_ends_at)}<span className="sub">{daysLeft(p.access_ends_at) > 0 ? `in ${daysLeft(p.access_ends_at)} days` : "ended"}</span></td>
              <td onClick={e => e.stopPropagation()}>{manage && <MenuButton className="btn sm ic ghost" label={`Actions for ${p.name}`} items={actions(p)}><I n="more" /></MenuButton>}</td></tr>; })}
          </tbody></table> : <Empty title="Nobody in this group yet">{invite ? "Invite the first person, or set what the group can open on the Access tab first." : undefined}</Empty>}</div>
        </div>; })}
      {!room.groups.length && <div className="card"><Empty title="No outside people yet">{invite ? "Invite someone to create the first group. A group is a set of people who see the same folders, for example Lenders." : undefined}</Empty></div>}
      <RoomTeam roomId={room.room.id} />
    </div></div>
    {sel && <div className="drawer">
      <div style={{ display: "flex", gap: 10, alignItems: "center" }}><Avatar name={sel.name} org={sel.org} />
        <div className="grow"><h3 className="h2">{sel.name}</h3><div className="mute ell">{sel.email}</div></div>
        <button className="btn sm ic ghost" onClick={() => setOpen(null)} aria-label="Close"><I n="x" /></button></div>
      <div style={{ display: "flex", gap: 8, margin: "12px 0", flexWrap: "wrap" }}><Pill tone={status(sel)[0]}>{status(sel)[1]}</Pill>
        {manage && (sel.status === "paused" ? <button className="btn sm" onClick={() => actions(sel)[0] && (actions(sel)[0] as any).fn()}><I n="play" />Resume</button>
          : <button className="btn sm danger" onClick={() => (actions(sel)[0] as any).fn()}><I n="pause" />Pause now</button>)}
        {manage && <button className="btn sm" onClick={() => (actions(sel)[1] as any).fn()}>Extend 30 days</button>}</div>
      <div className="sec"><h4>Access</h4><dl className="kv"><dt>Firm</dt><dd>{sel.org}</dd><dt>Group</dt><dd>{sel.group}</dd>
        <dt>Invited</dt><dd>{fmtDate(sel.invited_at)}</dd><dt>Terms accepted</dt><dd>{sel.terms_accepted_at ? fmtDate(sel.terms_accepted_at) : "Not yet"}</dd>
        <dt>Access ends</dt><dd>{fmtDate(sel.access_ends_at)}</dd>{oversee && <><dt>Documents opened</dt><dd>{sel.documents_opened || "None"}</dd></>}</dl></div>
      <div className="sec"><h4>What they can open</h4>
        {groupSees(room, sel.group_id).folders.map((fo: any) => <div key={fo.id} className="who"><span className="t ell"><I n={fo.level === "upload" ? "inbox" : "folder"} s /> {fo.name}</span><span className="mute">{LEVELS[fo.level]}</span></div>)}
        {!groupSees(room, sel.group_id).folders.length && <div className="mute">Nothing yet. Give their group folders on the Access tab.</div>}
        <div className="faint" style={{ fontSize: 12, marginTop: 6 }}>Everyone in {sel.group} sees the same folders. They never see each other.</div></div>
      {oversee && <div className="sec"><div className="note">Which pages they read, and for how long, is under each file's details, shown only when you open it there.</div></div>}
    </div>}
  </>;
}

// Per-group extras, set next to the group's folders. Both start off for a new group (Ram, 12 Nov).
const EXTRAS: [string, string, string][] = [
  ["can_ask", "Comment and ask", "Leave comments on pages and ask Surge questions"],
  ["sees_firm", "See their firm's questions", "Read what colleagues at the same firm asked and the answers"],
];

type AccP = { room: any; reload: () => void; onPreview: (g: any) => void };
export const AccessTab = (p: AccP) => usePhone() ? <PhoneAccess {...p} /> : <WithWhoSeesWhat room={p.room}><DeskAccess {...p} /></WithWhoSeesWhat>;
function DeskAccess({ room, reload, onPreview }: AccP) {
  const act = useAct();
  const manage = may(room.can, "people.access");
  const tree = useMemo(() => buildTree(room.folders, room.files), [room.folders, room.files]);
  return <div className="pagew"><div className="pcol wide">
    <div className="lead" style={{ marginBottom: 12 }}>One place to see and change which group gets which folder. A change applies on the person's next click, even mid-document.</div>
    {room.groups.length ? <div className="card"><table className="dt matrix"><thead><tr><th>Folder</th>
      {room.groups.map((g: any) => <th key={g.id} className="g"><b>{g.name}</b><small>{g.people} people · ends {fmtDate(g.access_ends_at)}</small>
        <div style={{ marginTop: 6 }}><button className="link" onClick={() => onPreview(g)}>What they see</button></div></th>)}</tr></thead>
      <tbody>{tree.flat.filter(f => f.id !== "shared").map(f => <tr key={f.id}><td><span className="mxf" style={{ ["--ind" as any]: `${(f.depth - 1) * 16}px` }}>
        {shownNum(f) ? <span className="tnum">{shownNum(f)}</span> : <I n={f.is_inbox ? "inbox" : "folder"} />}<b className="ell">{f.name}</b>
        <span className="faint">{room.files.filter((x: any) => x.folder_id === f.id && x.status === "published").length} published</span></span></td>
        {room.groups.map((g: any) => <td key={g.id}><AccessPick room={room} fo={f} g={g} disabled={!manage} reload={reload} parentName={f.parent?.name} /></td>)}</tr>)}</tbody>
      <tbody className="xtra"><tr><th>Each group can also</th>{room.groups.map((g: any) => <th key={g.id} />)}</tr>
        {EXTRAS.map(([k, label, sub]) => <tr key={k}><td><span className="xl">{label}<small>{sub}</small></span></td>
          {room.groups.map((g: any) => <td key={g.id}><label className="xc"><input type="checkbox" checked={!!g[k]} disabled={!manage} aria-label={`${g.name}: ${label}`}
            title={manage ? undefined : "Your role cannot change who can see what"}
            onChange={async e => { const on = e.target.checked; if (await act(() => api.patch(`/groups/${g.id}`, { [k]: on }), `${g.name} ${on ? "can now" : "can no longer"} ${label.toLowerCase()}.`)) reload(); }} />
            <span className={g[k] ? "" : "faint"}>{g[k] ? "Yes" : "No"}</span></label></td>)}</tr>)}</tbody></table></div>
      : <div className="card"><Empty title="No groups yet">Use Invite people to create the first group, then choose its folders here.</Empty></div>}
  </div></div>;
}

type InvP = { room: any; group?: string; onClose: () => void; onDone: () => void };
export const InviteModal = (p: InvP) => usePhone() ? <PhoneInvite {...p} /> : <DeskInvite {...p} />;
function DeskInvite({ room, group, onClose, onDone }: InvP) {
  const act = useAct();
  const [g, setG] = useState(group || room.groups[0]?.id || "new");
  const [name, setName] = useState(""), [days, setDays] = useState<number>(room.access_days || 30);   // the room's default, from Settings
  const [emails, setEmails] = useState<string[]>([]), [draft, setDraft] = useState(""), [err, setErr] = useState("");
  const sees = useMemo(() => g === "new" ? { folders: [], files: [] } : groupSees(room, g), [g, room]);
  const add = (raw = draft) => {
    const v = raw.trim().replace(/[,;]$/, "").toLowerCase();
    if (!v) return true;
    if (!/^[^@\s]+@[^@\s]+\.[a-z]{2,}$/.test(v)) { setErr("That does not look like an email address."); return false; }
    if (!emails.includes(v)) setEmails(e => [...e, v]);
    setDraft(""); setErr(""); return true;
  };
  const personal = emails.filter(e => PERSONAL.includes(e.split("@")[1]));
  const send = async () => {
    if (!add()) return;
    const all = draft.trim() ? [...emails, draft.trim().toLowerCase()] : emails;
    if (!all.length) { setErr("Add at least one email address."); return; }
    let gid = g;
    if (g === "new") {
      if (!name.trim()) { setErr("Give the new group a name."); return; }
      const made = await act(() => api.post(`/rooms/${room.room.id}/groups`, { name: name.trim(), days }));
      if (!made) return;
      gid = made.id;
    }
    let ok = 0;
    for (const e of all) if (await act(() => api.post(`/groups/${gid}/members`, { email: e }))) ok++;
    if (ok) { await act(async () => null, `${ok} ${ok === 1 ? "person" : "people"} invited. They sign in with their email and accept the terms before they see anything.`); onDone(); }
  };
  return <Modal wide title={`Invite people to ${room.room.name}`} onClose={onClose} footer={<>
    <span className="mute grow">{emails.length ? `${emails.length} ${emails.length === 1 ? "person" : "people"} will be added.` : "No file is ever attached to an email."}</span>
    <button className="btn" onClick={onClose}>Cancel</button><button className="btn dark" onClick={send}><I n="send" />Send invites</button></>}>
    <div className="shr" style={{ margin: "0 -18px -16px", borderTop: "1px solid var(--line-2)" }}>
      <div className="l" style={{ paddingTop: 14 }}>
        <label className="fld"><span>Add to group</span><select className="inp" value={g} onChange={e => setG(e.target.value)}>
          {room.groups.map((x: any) => <option key={x.id} value={x.id}>{x.name} ({x.people} people)</option>)}<option value="new">New group…</option></select></label>
        {g === "new" && <div style={{ display: "grid", gridTemplateColumns: "1fr 150px", gap: 10 }}>
          <label className="fld"><span>Group name</span><input className="inp" placeholder="Lenders" value={name} onChange={e => setName(e.target.value)} /></label>
          <label className="fld"><span>Access ends</span><select className="inp" value={days} onChange={e => setDays(+e.target.value)}>{[...new Set([room.access_days || 30, 30, 60, 90, 365])].sort((a, b) => a - b).map(d => <option key={d} value={d}>In {d} days</option>)}</select></label></div>}
        <div className="fld"><span>People, by work email</span><div className="chips">
          {emails.map(e => <span key={e} className={"chip " + (PERSONAL.includes(e.split("@")[1]) ? "w" : "")}>{e}<button onClick={() => setEmails(x => x.filter(y => y !== e))} aria-label={`Remove ${e}`}><I n="x" s /></button></span>)}
          <input value={draft} placeholder={emails.length ? "Add another" : "name@firm.com, then Enter"} onChange={e => { setDraft(e.target.value); setErr(""); }} onBlur={() => add()}
            onKeyDown={e => { if (["Enter", ",", " ", ";"].includes(e.key) && draft.trim()) { e.preventDefault(); add(); } else if (e.key === "Backspace" && !draft && emails.length) setEmails(x => x.slice(0, -1)); }} /></div>
          {err && <div className="note r" style={{ marginTop: 6 }}>{err}</div>}
          {personal.length > 0 && <div className="note a" style={{ marginTop: 6 }}>{personal.map(e => e.split("@")[1]).join(", ")} is a personal mailbox, not a firm address. Check this is the right person before sending.</div>}</div>
        <div className="faint" style={{ fontSize: 12 }}>They sign in with a one-time code sent to this address and must accept the confidentiality terms before they see anything.</div>
      </div>
      <div className="r">
        <div style={{ fontWeight: 600, marginBottom: 2 }}>What they will see</div>
        {g === "new" ? <div className="note a" style={{ marginTop: 8 }}>A new group starts with no access. After inviting, choose its folders on the Access tab. Until then they can sign in but see an empty room.</div> : <>
          <div className="mute" style={{ marginBottom: 10 }}>{sees.files.length} {sees.files.length === 1 ? "file" : "files"} in {sees.folders.length} {sees.folders.length === 1 ? "folder" : "folders"}</div>
          {sees.folders.map((f: any) => <div key={f.id} style={{ marginBottom: 8 }}><div className="see" style={{ fontWeight: 600 }}><I n={f.level === "upload" ? "inbox" : "folder"} /><span className="grow ell">{f.name}</span><span className="faint" style={{ fontWeight: 400 }}>{LEVELS[f.level]}</span></div>
            {sees.files.filter((x: any) => x.folder_id === f.id).map((x: any) => <div key={x.id} className="see" style={{ paddingLeft: 23 }}><span className="ell">{x.name}</span></div>)}</div>)}
          {!sees.folders.length && <div className="note a">This group cannot see anything yet. Set its folders on the Access tab.</div>}
          <div className="faint" style={{ fontSize: 12, marginTop: 10 }}>Unpublished files, other folders, other people and internal notes are never shown to them.</div></>}
      </div>
    </div>
  </Modal>;
}

// ---------------------------------------------------------------- People and Access on a phone (stopgap, 14 Nov 2026)
// People: Contacts. A section per firm (its name and one quiet line), a person per row, the firm and the
// person each their own pushed page. Access: no grid. Firms first; a firm pushes its folders, a folder
// with folders inside pushes those; a level is changed from a sheet of choices.
const shortStatus = (p: any) => p.status === "paused" ? "Paused" : p.status === "invited" || !p.terms_accepted_at ? "Invited" : daysLeft(p.access_ends_at) <= 0 ? "Expired" : "";
const seesLine = (sees: { files: any[]; folders: any[] }) => sees.folders.length ? `${plural(sees.files.length, "file")} in ${plural(sees.folders.length, "folder")}` : "No folders yet";
const short = (iso: string) => fmtDate(iso).replace(/ \d{4}$/, "");
const SURGE_ORG = /^surge\b/i;

/** What a group can open, as rows with their level (the Invite sheet). */
const SeesRows = ({ room, groupId }: { room: any; groupId: string }) => { const sees = groupSees(room, groupId);
  return <>{sees.folders.map((fo: any) => <ListRow key={fo.id} icon={fo.level === "upload" ? "inbox" : "folder"} title={fo.name} value={LEVELS[fo.level]} />)}
    {!sees.folders.length && <ListRow title="Nothing yet" sub="Give the group folders in Access." />}</>; };

// ---- People on a phone (Figma group 4, Contacts): a header row per firm that opens the firm, its people under it
function PhonePeople({ room, reload, onInvite, onPreview }: TabP) {
  const rid = room.room.id;
  const people = useLoad<any[]>(() => api.get(`/rooms/${rid}/people`), [rid, room], `/rooms/${rid}/people`);
  const [q, setQ] = useState(""), [f, setF] = useState<FilterValue>({}), [filtering, setFiltering] = useState(false);
  const [gid, setGid] = useState<string | null>(null), [pid, setPid] = useState<string | null>(null), [sees, setSees] = useState(false);
  const act = useAct();
  const invite = may(room.can, "people.invite"), manage = may(room.can, "people.access"), oversee = may(room.can, "oversight.activity");
  const all = people.data || [];
  const st = f.status as string | undefined, firm = f.firm as string | undefined, terms = f.terms as string | undefined;
  const list = all.filter(p => (!st || (st === "active" ? !shortStatus(p) : shortStatus(p).toLowerCase() === st)) && (!firm || p.group_id === firm)
    && (!terms || (terms === "yes") === !!p.terms_accepted_at) && `${p.name} ${p.email} ${p.org}`.toLowerCase().includes(q.trim().toLowerCase()));
  const filters: FilterGroup[] = [{ key: "status", label: "Status", any: "Everyone", options: [["active", "Active"], ["invited", "Invited"], ["paused", "Paused"], ["expired", "Expired"]] },
    { key: "firm", label: "Firm", any: "Every firm", options: room.groups.map((g: any) => [g.id, g.name] as [string, string]) },
    { key: "terms", label: "Terms accepted", any: "Either", options: [["yes", "Accepted"], ["no", "Not yet"]] }];
  const change = async (p: any, body: any, ok: string) => { const r = await act(() => api.patch(`/memberships/${p.id}`, body), ok); if (r) { people.reload(); reload(); } return r; };
  const g = room.groups.find((x: any) => x.id === gid), person = all.find(p => p.id === pid);
  const pg = person && room.groups.find((x: any) => x.id === person.group_id);
  const row = (p: any) => { const w = shortStatus(p);
    return <button key={p.id} className="prow ppr" onClick={() => setPid(p.id)}><Avatar name={p.name} org={p.org} />
      <span className="t"><b>{p.name}</b><small>{p.email}</small></span>{w && <span className="pst">{w}</span>}</button>; };
  const groupLine = (x: any) => { const sees = groupSees(room, x.id);
    return [plural(x.people ?? all.filter(p => p.group_id === x.id).length, "person", "people"), plural(sees.files.length, "file"), `ends ${short(x.access_ends_at)}`].join(" · "); };
  const nFirms = new Set(all.map(p => p.group_id)).size, filtered = !!(filterCount(f) || q.trim());
  return <>
    <div className="psrch"><label className="find"><I n="search" /><input type="search" placeholder="Search people or firms" aria-label="Search people or firms" value={q} onChange={e => setQ(e.target.value)} /></label></div>
    {people.data !== null && all.length > 0 && <div className="plh"><span>{filtered ? `${list.length} of ${plural(all.length, "person", "people")}` : `${plural(all.length, "person", "people")} in ${plural(nFirms, "firm")}`}</span>
      <FilterButton count={filterCount(f)} onClick={() => setFiltering(true)} /></div>}
    {people.data === null ? <div className="pagew"><Skel n={6} /></div> : <>
      {room.groups.map((x: any) => { const rows = list.filter(p => p.group_id === x.id);
        if (filtered && !rows.length) return null;
        return <section key={x.id} className="pps">
          <button className="ppsh" onClick={() => setGid(x.id)} aria-label={`${x.name}, open the firm`}><FirmIcon name={x.name} />
            <span className="t"><b>{x.name}</b><small>{groupLine(x)}</small></span><I n="chev" /></button>
          {rows.map(row)}
          {!rows.length && <div className="pnone">Nobody in this group yet.</div>}
        </section>; })}
      {!room.groups.length && <div className="pempty"><b>No outside people yet</b>{invite ? "Invite someone with + to create the first group." : ""}</div>}
      {filtered && !list.length && room.groups.length > 0 && <div className="pempty"><b>Nobody matches</b><button className="link" onClick={() => { setQ(""); setF({}); }}>Clear search and filter</button></div>}
    </>}
    {!filtered && <PhoneRoomTeam roomId={rid} />}
    {filtering && <FilterSheet title="Filter people" groups={filters} value={f} onChange={setF} onClose={() => setFiltering(false)} />}
    {g && <FirmPage room={room} g={g} people={all.filter(p => p.group_id === g.id)} manage={manage} reload={() => { people.reload(); reload(); }} change={change}
      onBack={() => setGid(null)} onPerson={setPid} onSees={() => setSees(true)} onInvite={invite ? () => onInvite(g.id) : undefined} />}
    {g && sees && <AccessFirm room={room} g={g} reload={reload} back={g.name} onBack={() => setSees(false)} />}
    {person && <PersonPage room={room} p={person} g={pg} manage={manage} oversee={oversee} change={change} back={g ? g.name : "People"}
      onBack={() => setPid(null)} onFirm={pg && !g ? () => { setGid(pg.id); setPid(null); } : g ? () => setPid(null) : undefined} />}
  </>;
}

/** A firm (a group): when access ends, terms, what they see, its people. */
function FirmPage({ room, g, people, manage, reload, change, onBack, onPerson, onSees, onInvite }: { room: any; g: any; people: any[]; manage: boolean; reload: () => void;
  change: (p: any, body: any, ok: string) => Promise<any>; onBack: () => void; onPerson: (id: string) => void; onSees: () => void; onInvite?: () => void }) {
  const act = useAct();
  const dates = !may(room.can, "people.access");
  const patch = async (body: any, ok: string) => { const r = await act(() => api.patch(`/groups/${g.id}`, body), ok); if (r) reload(); return r; };
  const plus30 = () => { const d = new Date((g.access_ends_on || isoToday()) + "T12:00:00"); d.setDate(d.getDate() + 30); return d.toISOString().slice(0, 10); };
  const live = people.filter(p => p.status !== "paused");
  const items: MenuItem[] = manage ? [
    live.length > 0 && { label: "Pause everyone", icon: "pause", fn: async () => {
      if (await confirmBox({ title: `Pause everyone at ${g.name}?`, message: `${plural(live.length, "person is", "people are")} cut off now, including any document they have open. You can resume each one.`, ok: "Pause everyone" }))
        for (const p of live) await change(p, { status: "paused" }, `${p.name} is paused.`); } },
    !dates && { label: "Extend access 30 days", icon: "clock", fn: () => { const d = plus30(); patch({ access_ends_on: d }, `${g.name}: access now ends ${fmtDate(d + "T12:00:00")}, Dallas time.`); } },
  ] : [];
  return <GPage title={g.name} large sub={`Group · ${plural(people.length, "person", "people")}`} back="People" onBack={onBack}
    actions={items.filter(Boolean).length ? <MenuButton className="nb" label={`${g.name} actions`} sheetTitle={g.name} items={items}><I n="more" /></MenuButton> : undefined}>
    <ListGroup head="Access" foot="Unpublished files, other folders, other people and internal notes are never shown to them.">
      <DateRow label="Access ends" disabled={dates} aria={`Access end for ${g.name}`} value={g.access_ends_on || (g.access_ends_at ? isoDay(g.access_ends_at) : "")}
        onPick={v => patch({ access_ends_on: v }, `${g.name}: access ends at the end of ${fmtDate(v + "T12:00:00")}, Dallas time.`)} />
      <SwitchRow title="Must accept terms" on={!!g.requires_terms} disabled={!may(room.can, "people.invite")}
        onChange={v => patch({ requires_terms: v }, v ? `${g.name} must accept the terms.` : `${g.name} no longer has to accept terms.`)} />
      <ListRow title="What they see" value={seesLine(groupSees(room, g.id))} chevron onClick={onSees} />
    </ListGroup>
    <ListGroup head="People">
      {people.map(p => { const w = shortStatus(p);
        return <ListRow key={p.id} lead={<Avatar name={p.name} org={p.org} />} title={p.name} sub={p.email} value={w || undefined} onClick={() => onPerson(p.id)} />; })}
      {!people.length && <ListRow title="Nobody in this group yet" />}
      {onInvite && <ListRow icon="userplus" title="Invite to this group" className="pcen" onClick={onInvite} />}
    </ListGroup>
  </GPage>;
}
const isoToday = () => new Date().toISOString().slice(0, 10);

/** A person (Contacts card): who they are, their state, the facts, their last three file events. */
function PersonPage({ room, p, g, manage, oversee, change, back, onBack, onFirm }: { room: any; p: any; g?: any; manage: boolean; oversee: boolean;
  change: (p: any, body: any, ok: string) => Promise<any>; back: string; onBack: () => void; onFirm?: () => void }) {
  const rid = room.room.id;
  const acts = useLoad<any[]>(() => oversee ? api.get(`/rooms/${rid}/activity`) : Promise.resolve([]), [rid, oversee], oversee ? `/rooms/${rid}/activity` : null);
  const recent = (acts.data || []).filter(a => a.actor_email === p.email && a.action.startsWith("file.") && (a.detail?.file || a.file_id)).slice(0, 3);
  const state = [shortStatus(p) || "Active", p.terms_accepted_at ? `Terms accepted ${short(p.terms_accepted_at)}` : "Terms not accepted"].join(" · ");
  const items: MenuItem[] = manage ? [
    p.status === "paused" ? { label: "Resume access", icon: "play", fn: () => change(p, { status: "active" }, `${p.name} can sign in to this room again.`) }
      : { label: "Pause access", icon: "pause", fn: () => change(p, { status: "paused" }, `${p.name} is cut off now, including any document they have open.`) },
    { label: "Remove from room", icon: "trash", danger: true, fn: async () => {
      if (await confirmBox({ title: `Remove ${p.name}?`, message: "They lose access at once. Their past activity stays in the log.", ok: "Remove", danger: true }))
        if (await change(p, { status: "removed" }, `${p.name} removed. Their past activity stays in the log.`)) onBack(); } },
  ] : [];
  return <GPage title={p.name} back={back} onBack={onBack} className="pperson"
    actions={items.length ? <MenuButton className="nb" label={`${p.name} actions`} sheetTitle={p.name} items={items}><I n="more" /></MenuButton> : undefined}>
    <div className="ppcard"><Avatar name={p.name} org={p.org} /><b>{p.name}</b><span>{p.email}</span><small>{state}</small></div>
    <ListGroup>
      <ListRow title="Firm" value={g?.name || p.org} chevron={!!onFirm} onClick={onFirm} />
      <ListRow title="Invited" value={[short(p.invited_at), p.invited_by && `by ${p.invited_by}`].filter(Boolean).join(" ")} />
      {oversee && <ListRow title="Last opened a document" value={p.last_opened ? `${dayLabel(p.last_opened)}, ${clock(p.last_opened)}` : "Not yet"} />}
      {oversee && <ListRow title="Documents opened" value={String(p.documents_opened || 0)} />}
    </ListGroup>
    {oversee && recent.length > 0 && <ListGroup head="Recent">{recent.map(a => { const f = room.files.find((x: any) => x.id === (a.detail?.file || a.file_id));
      return <ListRow key={a.id} lead={<span className="lric"><FileIcon name={f?.name || ""} s /></span>} title={f?.name || "A file"} sub={`${verb(a.action)} ${dayLabel(a.at).toLowerCase() === "today" ? "today" : dayLabel(a.at)}, ${clock(a.at)}`} />; })}</ListGroup>}
  </GPage>;
}
const verb = (a: string) => a === "file.downloaded" ? "Downloaded" : a.startsWith("file.comment") ? "Commented" : "Opened";

// ---- Access on a phone (Figma group 4): By firm | By folder; a level is a row's value and opens an action sheet
function PhoneAccess({ room, reload }: AccP) {
  const tree = useMemo(() => buildTree(room.folders, room.files), [room.folders, room.files]);
  const [view, setView] = useState<"firm" | "folder">("firm");
  const [gid, setGid] = useState<string | null>(null), [fid, setFid] = useState<string | null>(null);
  const [lv, setLv] = useState<{ fo: FNode; g: any } | null>(null);
  const g = room.groups.find((x: any) => x.id === gid), fo = fid ? tree.byId.get(fid) : null;
  const flat = tree.flat.filter(f => f.id !== "shared");
  const levels = (x: any) => { const n: Record<string, number> = {};
    for (const f of flat) { const l = (room.effective || room.perms || []).find((p: any) => p.folder_id === f.id && p.group_id === x.id)?.level; if (l && l !== "none") n[l] = (n[l] || 0) + 1; }
    const parts = Object.entries(n).sort((a, b) => b[1] - a[1]).map(([l, k], i) => i === 0 ? `${LEVELS[l]} on ${plural(k, "folder")}` : `${LEVELS[l]} on ${k}`);
    return parts.join(" · ") || "No folders yet"; };
  return <>
    <div className="pseg"><Segmented<"firm" | "folder"> label="Show access" value={view} onPick={setView} options={[["firm", "By firm"], ["folder", "By folder"]]} /></div>
    {view === "firm" ? <ListGroup foot="Unpublished files, other folders, other people and internal notes are never shown to outside people.">
        {room.groups.map((x: any) => <ListRow key={x.id} icon="building" title={x.name} sub={levels(x)} chevron onClick={() => setGid(x.id)} />)}
        {!room.groups.length && <ListRow title="No groups yet" sub="Invite people to create the first group." />}
      </ListGroup>
      : <ListGroup foot="Tap a folder to see which firms can open it.">
        {flat.map(f => { const k = room.groups.filter((x: any) => { const l = levelOf(room, f, x).raw; return l && l !== "none"; }).length;
          return <ListRow key={f.id} icon={f.is_inbox ? "inbox" : "folder"} title={<>{shownNum(f) && <span className="tnum">{shownNum(f)} </span>}{f.name}</>}
            sub={room.groups.length ? `${k} of ${plural(room.groups.length, "firm")} can open it` : "No firms yet"} chevron onClick={() => setFid(f.id)} />; })}
      </ListGroup>}
    <ListGroup head="Surge"><ListRow icon="users" title="Surge team" value="Full access" chevron onClick={() => go("settings/team")} /></ListGroup>
    {g && <AccessFirm room={room} g={g} reload={reload} back="Access" onBack={() => setGid(null)} />}
    {fo && <GPage title={fo.name} large sub="Firms that can open this folder" back="Access" onBack={() => setFid(null)}>
      <ListGroup head="Firms" foot={may(room.can, "people.access") ? "Tap a firm to change its level." : "Your role cannot change who can see what."}>
        {room.groups.map((x: any) => { const v = levelOf(room, fo, x);
          return <ListRow key={x.id} icon="building" title={x.name} value={<span className={v.inherited ? "pinh" : ""}>{v.shown}</span>} chevron="updown"
            disabled={!may(room.can, "people.access")} onClick={() => setLv({ fo, g: x })} />; })}
      </ListGroup>
    </GPage>}
    {lv && <LevelSheet room={room} fo={lv.fo} g={lv.g} reload={reload} onClose={() => setLv(null)} />}
  </>;
}

/** The folders one firm can open, each with its level; a row opens the level sheet. */
function AccessFirm({ room, g, reload, back, onBack }: { room: any; g: any; reload: () => void; back: string; onBack: () => void }) {
  const act = useAct();
  const tree = useMemo(() => buildTree(room.folders, room.files), [room.folders, room.files]);
  const [lv, setLv] = useState<FNode | null>(null);
  const manage = may(room.can, "people.access");
  const extra = async (k: string, label: string, on: boolean) => { const r = await act(() => api.patch(`/groups/${g.id}`, { [k]: on }), `${g.name} ${on ? "can now" : "can no longer"} ${label.toLowerCase()}.`); if (r) reload(); return r; };
  return <GPage title={g.name} large sub="Folders this group can open" back={back} onBack={onBack}>
    <ListGroup head="Folders" foot={manage ? "Tap a folder to change its level. View only: open and read, download only if the room allows it. Edit: upload new versions and comment." : "Your role cannot change who can see what."}>
      {tree.flat.filter(f => f.id !== "shared").map(f => { const v = levelOf(room, f, g);
        return <ListRow key={f.id} icon={f.is_inbox ? "inbox" : "folder"} title={<>{shownNum(f) && <span className="tnum">{shownNum(f)} </span>}{f.name}</>}
          value={<span className={v.inherited ? "pinh" : ""}>{v.shown}</span>} chevron="updown" disabled={!manage} onClick={() => setLv(f)} className={f.parent_id ? "psubf" : undefined} />; })}
    </ListGroup>
    <ListGroup head="They can also">{EXTRAS.map(([k, label, sub]) =>
      <SwitchRow key={k} title={label} sub={sub} on={!!g[k]} disabled={!manage} onChange={v => extra(k, label, v)} />)}</ListGroup>
    {lv && <LevelSheet room={room} fo={lv} g={g} reload={reload} onClose={() => setLv(null)} />}
  </GPage>;
}

/** A firm's level on a folder as the row shows it (the same rules as AccessPick in Folders.tsx). */
function levelOf(room: any, fo: any, g: any) {
  const sub = !!fo.parent_id, own = ownOf(room, fo.id, g.id), reach = reachOf(room, fo.id, g.id);
  const value = !sub && own === "none" ? "" : own, parent = sub ? inheritOf(room, fo.id, g.id) : null;
  const granted = value !== "" && value !== "none";
  const level = value === "" ? LEVELS[sub ? parent || "none" : "none"] : LEVELS[value] || value;
  return { sub, value, parent, granted, reach, raw: value === "" ? (sub ? parent : "none") : value, inherited: value === "" || (!sub && value === "none"),
    shown: granted && !reach ? `${level}, files only` : level };
}

/** The level action sheet: "Financials for Halcyon Capital", a check on the current level. */
function LevelSheet({ room, fo, g, reload, onClose }: { room: any; fo: any; g: any; reload: () => void; onClose: () => void }) {
  const act = useAct(), v = levelOf(room, fo, g), parentName = fo.parent?.name || "the folder above";
  const pick = async (x: string) => {
    const lvl = x === "" ? null : !v.sub && x === "none" ? null : x;
    const msg = x === "" ? `${g.name}: ${LEVELS[v.parent || "none"]} on ${fo.name}, same as ${parentName}.` : `${g.name}: ${LEVELS[x]} on ${fo.name}.`;
    if (await act(() => api.put(`/folders/${fo.id}/perms/${g.id}`, { level: lvl }), msg)) reload();
  };
  const reach = async (subfolders: boolean) => { if (subfolders === v.reach) return;
    if (await act(() => api.put(`/folders/${fo.id}/perms/${g.id}`, { level: v.value, subfolders }),
      subfolders ? `${g.name}: ${LEVELS[v.value]} on ${fo.name} and everything inside.` : `${g.name}: ${LEVELS[v.value]} on the files in ${fo.name} only.`)) reload(); };
  const cur = v.sub ? v.value : v.value || "none";
  const items: MenuItem[] = [
    v.sub && { label: `Same as ${parentName}`, icon: "up", sub: LEVELS[v.parent || "none"], check: cur === "", fn: () => pick("") },
    { label: "View only", icon: "eye", check: cur === "view", fn: () => pick("view") },
    may(room.can, "share.edit") && { label: "Edit", icon: "edit", check: cur === "edit", fn: () => pick("edit") },
    { label: "No access", icon: "eyeoff", check: cur === "none", fn: () => pick("none") },
    { label: "Upload", icon: "inbox", sub: "Send only", check: cur === "upload", fn: () => pick("upload") },
    ...(v.granted ? ["-" as MenuItem, { label: `${fo.name} and everything inside`, check: v.reach, fn: () => reach(true) }, { label: `Only the files in ${fo.name}`, check: !v.reach, fn: () => reach(false) }] : []),
  ];
  return <ActionSheet title={`${fo.name} for ${g.name}`} items={items} onClose={onClose} />;
}

/** Invite on a phone: a form sheet (Cancel, Invite people, Send), the group as a picker row, each address a row. */
function PhoneInvite({ room, group, onClose, onDone }: InvP) {
  const act = useAct();
  const [g, setG] = useState(group || room.groups[0]?.id || "new");
  const [name, setName] = useState(""), [days, setDays] = useState<number>(room.access_days || 30);
  const [emails, setEmails] = useState<string[]>([]), [draft, setDraft] = useState(""), [err, setErr] = useState("");
  const sent = useRef(false);
  const add = (raw = draft) => {
    const v = raw.trim().replace(/[,;]$/, "").toLowerCase();
    if (!v) return true;
    if (!/^[^@\s]+@[^@\s]+\.[a-z]{2,}$/.test(v)) { setErr("That does not look like an email address."); return false; }
    if (!emails.includes(v)) setEmails(e => [...e, v]);
    setDraft(""); setErr(""); return true;
  };
  const personal = emails.filter(e => PERSONAL.includes(e.split("@")[1]));
  const send = async () => {
    if (!add()) return false;
    const all = draft.trim() ? [...emails, draft.trim().toLowerCase()] : emails;
    if (!all.length) { setErr("Add at least one email address."); return false; }
    let gid = g;
    if (g === "new") {
      if (!name.trim()) { setErr("Give the new group a name."); return false; }
      const made = await act(() => api.post(`/rooms/${room.room.id}/groups`, { name: name.trim(), days }));
      if (!made) return false;
      gid = made.id;
    }
    let ok = 0;
    for (const e of all) if (await act(() => api.post(`/groups/${gid}/members`, { email: e }))) ok++;
    if (!ok) return false;
    await act(async () => null, `${plural(ok, "person", "people")} invited. They sign in with their email and accept the terms before they see anything.`);
    sent.current = true; return true;
  };
  const dayOpts = [...new Set([room.access_days || 30, 30, 60, 90, 365])].sort((a, b) => a - b);
  const foot = err ? <span className="od">{err}</span> : personal.length ? `${personal.map(e => e.split("@")[1]).join(", ")} is a personal mailbox, not a firm address. Check this is the right person before sending.`
    : "They sign in with a one-time code sent to this address and accept the confidentiality terms before they see anything. No file is ever attached to an email.";
  return <Sheet title="Invite people" className="pnew" onClose={() => sent.current ? onDone() : onClose()} dirty={!sent.current && (emails.length > 0 || !!draft.trim() || !!name.trim())}
    primary={{ label: "Send", disabled: !emails.length && !draft.trim(), onClick: send }}>
    <ListGroup head={`Add to a group in ${room.room.name}`}>
      <PickerRow label="Group" value={g} sheetTitle="Add to group" options={[...room.groups.map((x: any) => ({ value: x.id, label: x.name, sub: plural(x.people, "person", "people") })), { value: "new", label: "New group" }]} onPick={setG} />
      {g === "new" && <div className="lrow pin"><input placeholder="Group name, for example Lenders" aria-label="Group name" value={name} onChange={e => setName(e.target.value)} /></div>}
      {g === "new" && <PickerRow label="Access ends" value={String(days)} options={dayOpts.map(d => [String(d), `In ${d} days`] as [string, string])} onPick={v => setDays(+v)} />}
    </ListGroup>
    <ListGroup head="People, by work email" foot={foot}>
      {emails.map(e => <ListRow key={e} icon="mail" title={e} sub={PERSONAL.includes(e.split("@")[1]) ? "Personal mailbox" : undefined}>
        <button className="nb" aria-label={`Remove ${e}`} onClick={() => setEmails(x => x.filter(y => y !== e))}><I n="x" /></button></ListRow>)}
      <div className="lrow pin"><input type="email" inputMode="email" autoCapitalize="none" autoCorrect="off" enterKeyHint="next" aria-label="Work email"
        placeholder={emails.length ? "Add another" : "name@firm.com"} value={draft} onChange={e => { setDraft(e.target.value); setErr(""); }} onBlur={() => add()}
        onKeyDown={e => { if (["Enter", ",", " ", ";"].includes(e.key) && draft.trim()) { e.preventDefault(); add(); } }} /></div>
    </ListGroup>
    <ListGroup head="What they will see" foot="Unpublished files, other folders, other people and internal notes are never shown to them.">
      {g === "new" ? <ListRow title="Nothing yet" sub="A new group starts with no access. After inviting, choose its folders in Access." className="pwrap" /> : <SeesRows room={room} groupId={g} />}
    </ListGroup>
  </Sheet>;
}
