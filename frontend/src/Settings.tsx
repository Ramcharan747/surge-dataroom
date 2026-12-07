import { ReactNode, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api, forgetTabs } from "./api";
import { go } from "./App";
import { PERM_GROUPS, PhoneRoomAccess, RoleRows, RoleSummary, RolesSection, RoomAccess, RoomPicker } from "./Roles";
import { ActionSheet, ago, Avatar, BROWSER_ZONE, confirmBox, Empty, fmtDateTime, I, ListGroup, ListRow, Modal, MoreOptions, NavButton, PickerRow, plural, useAct, Skel, useLoad } from "./ui";
import { FieldRow, GPage, NumInput, SwitchRow } from "./RoomPhone";
import { SETTINGS_SECTIONS } from "./sections";
import { DeviceTable, PDevices } from "./Devices";

// ---------------------------------------------------------------- pieces shared with RoomSettings
/** Saves one change and says so twice: a toast, and "Saved" beside the setting for a few seconds. */
export function useSaver() {
  const act = useAct();
  const [saved, setSaved] = useState<string | null>(null);
  useEffect(() => { if (!saved) return; const t = setTimeout(() => setSaved(null), 2600); return () => clearTimeout(t); }, [saved]);
  const save = async (key: string, fn: () => Promise<any>, msg: string) => {
    const r = await act(fn, msg);
    if (r) setSaved(key);
    return r;
  };
  return { save, saved };
}

export const Saved = ({ on }: { on: boolean }) => on ? <span className="saved" role="status"><I n="check" s />Saved</span> : null;

export function Row({ label, help, children, full }: { label: string; help?: ReactNode; children?: ReactNode; full?: boolean }) {
  return <div className={"srow" + (full ? " full" : "")}>
    <div className="sl"><b>{label}</b>{help && <p>{help}</p>}</div>
    {children !== undefined && <div className="sc">{children}</div>}
  </div>;
}

export function Nav({ title, items, on, pick }: { title?: string; items: [string, string, string][]; on: string; pick: (k: string) => void }) {
  return <nav className="set-nav" aria-label="Settings sections">
    {title && <h1 className="title">{title}</h1>}
    {items.map(([k, label, icon]) => <button key={k} className={on === k ? "on" : ""} aria-current={on === k ? "page" : undefined} onClick={() => pick(k)}>
      <I n={icon} />{label}</button>)}
  </nav>;
}

export function Seg({ value, options, onPick, disabled, label }: { value: any; options: [any, string][]; onPick: (v: any) => void; disabled?: boolean; label: string }) {
  return <div className="seg" role="radiogroup" aria-label={label}>{options.map(([v, l]) =>
    <button key={String(v)} role="radio" aria-checked={value === v} className={value === v ? "on" : ""} disabled={disabled}
      onClick={() => { if (value !== v) onPick(v); }}>{l}</button>)}</div>;
}

/** A whole number that saves when you leave the field or press Enter. Out-of-range values are refused here and by the server. */
export function NumberField({ value, min, max, unit, disabled, onSave, label }:
  { value: number; min: number; max: number; unit: string; disabled?: boolean; onSave: (n: number) => Promise<any>; label: string }) {
  const [v, setV] = useState(String(value)), [bad, setBad] = useState("");
  useEffect(() => { setV(String(value)); }, [value]);
  const commit = async () => {
    const n = Number(v.trim());
    if (v.trim() === String(value)) { setBad(""); return; }
    if (!Number.isInteger(n) || n < min || n > max) { setBad(`Enter a whole number from ${min} to ${max}.`); return; }
    setBad("");
    if (!(await onSave(n))) setV(String(value));
  };
  return <>
    <span className="unit"><input className="inp num" inputMode="numeric" aria-label={label} value={v} disabled={disabled}
      onChange={e => setV(e.target.value)} onBlur={commit} onKeyDown={e => { if (e.key === "Enter") (e.target as HTMLInputElement).blur(); }} />{unit}</span>
    {bad ? <span className="bad">{bad}</span> : <span className="hint">From {min} to {max}</span>}
  </>;
}

/** A line of text that saves when you leave the field or press Enter. */
export function TextField({ value, onSave, disabled, placeholder, label, allowEmpty }:
  { value: string; onSave: (v: string) => Promise<any>; disabled?: boolean; placeholder?: string; label: string; allowEmpty?: boolean }) {
  const [v, setV] = useState(value || "");
  useEffect(() => { setV(value || ""); }, [value]);
  const commit = async () => {
    const t = v.trim();
    if (t === (value || "")) { setV(value || ""); return; }
    if (!t && !allowEmpty) { setV(value || ""); return; }
    if (!(await onSave(t))) setV(value || "");
  };
  return <input className="inp" aria-label={label} value={v} disabled={disabled} placeholder={placeholder}
    onChange={e => setV(e.target.value)} onBlur={commit} onKeyDown={e => { if (e.key === "Enter") (e.target as HTMLInputElement).blur(); if (e.key === "Escape") setV(value || ""); }} />;
}

// ---------------------------------------------------------------- the Settings page
const SECTIONS = SETTINGS_SECTIONS;

export function SettingsPage({ me, section, reloadMe }: { me: any; section: string; reloadMe: () => void }) {
  const on = SECTIONS.some(s => s[0] === section) ? section : "team";
  return <div className="setw"><div className="set">
    <Nav title="Settings" items={SECTIONS} on={on} pick={k => go(`settings/${k}`)} />
    <div className="set-body"><div className="set-col" key={on}>
      {on === "team" ? <Team me={me} reloadMe={reloadMe} /> : on === "roles" ? <RolesSection /> : on === "security" ? <Security reloadMe={reloadMe} /> : on === "rooms" ? <NewRooms />
        : on === "account" ? <Account me={me} reloadMe={reloadMe} /> : <History />}
    </div></div>
  </div></div>;
}

/** Phone: one section of Settings on its own page (the list of sections is the page below it), drawn as
 *  the iOS Settings app draws a page: inset groups of rows, switches, choices and fields in rows. */
export function SettingsSection({ me, section, reloadMe }: { me: any; section: string; reloadMe: () => void }) {
  return <div className="pset2">
    {section === "team" ? <PTeam me={me} reloadMe={reloadMe} /> : section === "roles" ? <RolesSection /> : section === "security" ? <PSecurity reloadMe={reloadMe} /> : section === "rooms" ? <PNewRooms />
      : section === "account" ? <PAccount me={me} reloadMe={reloadMe} /> : <PHistory />}
  </div>;
}

const ReadOnly = ({ what }: { what: string }) =>
  <div className="note set-note">Only an admin can change {what}. You can see the current values.</div>;

// ---------------------------------------------------------------- Surge team
const roomsLabel = (p: any) => p.all_rooms ? "All rooms" : `${p.rooms} ${p.rooms === 1 ? "room" : "rooms"}`;

function Team({ me, reloadMe }: { me: any; reloadMe: () => void }) {
  const t = useLoad<any>(() => api.get("/team"), [], "/team");
  const { save, saved } = useSaver();
  const [open, setOpen] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const last = useRef<any>(null);
  useEffect(() => {
    if (!open) return;
    const k = (e: KeyboardEvent) => { if (e.key === "Escape" && !document.querySelector(".modal")) setOpen(null); };
    window.addEventListener("keydown", k); return () => window.removeEventListener("keydown", k);
  }, [open]);
  if (t.error) return <Empty title="The team could not be loaded">{t.error}</Empty>;
  if (!t.data) return <Skel n={4} />;
  const { people, roles, rooms, can_edit } = t.data;
  const roleOf = (id: string) => roles.find((r: any) => r.id === id);
  const change = async (p: any, body: any, msg: string) => {
    const r = await save(p.id, () => api.patch(`/team/${p.id}`, body), msg);
    if (r) { t.reload(); if (p.id === me.account.id) reloadMe(); }
    return r;
  };
  const sel = people.find((p: any) => p.id === open);
  if (sel) last.current = sel;
  const shown = sel || last.current;
  return <>
    <div className="set-head"><h2>Surge team</h2><span className="grow" />
      {can_edit && <button className="btn dark" onClick={() => setAdding(true)}><I n="userplus" />Add someone</button>}</div>
    {!can_edit && <ReadOnly what="the team" />}
    <div className="set-scroll"><table className="set-tbl rows">
      <thead><tr><th>Name</th><th>Role</th><th>Rooms</th><th>Status</th><th>Last sign-in</th></tr></thead>
      <tbody>{people.map((p: any) => {
        const self = p.id === me.account.id, off = p.status !== "active";
        return <tr key={p.id} className={"pr " + (open === p.id ? "on" : "")} tabIndex={0} onClick={() => setOpen(open === p.id ? null : p.id)}
          onKeyDown={e => { if (e.key === "Enter" && e.target === e.currentTarget) setOpen(p.id); }}>
          <td className={off ? "off" : ""}><b style={{ fontWeight: 500 }}>{p.name}</b>{self && <span className="faint"> (you)</span>}<span className="sub">{p.email}</span></td>
          <td onClick={e => e.stopPropagation()}>{can_edit && !self
            ? <select className="inp" aria-label={`Role for ${p.name}`} value={p.role}
                onChange={e => change(p, { role: e.target.value }, `${p.name} is now ${roleOf(e.target.value)?.name}.`)}>
                {roles.map((r: any) => <option key={r.id} value={r.id}>{r.name}</option>)}</select>
            : <span title={self && can_edit ? "Ask another admin to change your role" : undefined}>{p.role_name}</span>}</td>
          <td className="mute">{roomsLabel(p)}</td>
          <td>{off ? "Disabled" : "Active"}{p.live_sessions > 0 && !off && <span className="sub">Signed in now</span>}<Saved on={saved === p.id} /></td>
          <td className="mute">{p.last_signin_at ? ago(p.last_signin_at) : "Never"}{p.last_signin_at && <span className="sub">{fmtDateTime(p.last_signin_at)}</span>}</td>
        </tr>;
      })}</tbody>
    </table></div>
    <aside className={"set-panel " + (sel ? "on" : "")} aria-hidden={!sel} aria-label={shown ? `${shown.name}` : undefined}>
      {shown && <PersonPanel key={shown.id} p={shown} me={me} roles={roles} rooms={rooms} canEdit={can_edit} saved={saved}
        change={change} onClose={() => setOpen(null)} />}
    </aside>
    {adding && <AddPerson roles={roles} rooms={rooms || []} onClose={() => setAdding(false)} onDone={id => { setAdding(false); t.reload().then(() => setOpen(id)); }} />}
  </>;
}

/** One person, opened from the team table: their role, what it allows, and which rooms they work in. */
function PersonPanel({ p, me, roles, rooms, canEdit, saved, change, onClose }:
  { p: any; me: any; roles: any[]; rooms?: any[]; canEdit: boolean; saved: string | null; change: (p: any, body: any, msg: string) => Promise<any>; onClose: () => void }) {
  const [confirm, setConfirm] = useState(false);
  const self = p.id === me.account.id, off = p.status !== "active", edit = canEdit && !self;
  const role = roles.find((r: any) => r.id === p.role);
  return <div className="spi">
    <div className="sph"><Avatar name={p.name} org="Surge" /><div className="grow" style={{ minWidth: 0 }}><h3 className="ell">{p.name}{self && <span className="faint" style={{ fontWeight: 400 }}> (you)</span>}</h3>
      <div className="mute ell">{p.email}</div></div>
      <button className="btn sm ic ghost" onClick={onClose} aria-label="Close"><I n="x" /></button></div>
    <div className="mute" style={{ fontSize: 13, marginTop: 10 }}>{off ? "Disabled" : p.live_sessions > 0 ? "Active, signed in now" : "Active"} · {p.last_signin_at ? `last signed in ${ago(p.last_signin_at)}` : "never signed in"}</div>
    <div className="sec"><h4>Role<Saved on={saved === p.id} /></h4>
      {edit ? <select className="inp" style={{ width: "100%" }} aria-label={`Role for ${p.name}`} value={p.role}
          onChange={e => change(p, { role: e.target.value }, `${p.name} is now ${roles.find((r: any) => r.id === e.target.value)?.name}.`)}>
          {roles.map((r: any) => <option key={r.id} value={r.id}>{r.name}</option>)}</select>
        : <div title={self && canEdit ? "Ask another admin to change your role" : undefined}>{p.role_name}</div>}
      <div className="psw" key={p.role}><RoleSummary role={role} /></div>
    </div>
    <div className="sec"><h4>Rooms they can work in</h4>
      <RoomAccess person={p} rooms={rooms} canEdit={edit || (canEdit && self && p.role !== "admin")} onSave={(body, msg) => change(p, body, msg)} /></div>
    {edit && <div className="sec">
      {off ? <button className="btn" onClick={() => change(p, { status: "active" }, `${p.name} can sign in again.`)}><I n="play" />Re-enable account</button>
        : <button className="btn danger" onClick={() => setConfirm(true)}><I n="pause" />Disable account</button>}</div>}
    {confirm && <Modal title={`Disable ${p.name}?`} onClose={() => setConfirm(false)} footer={<><span className="grow" />
      <button className="btn" onClick={() => setConfirm(false)}>Cancel</button>
      <button className="btn dark" onClick={async () => { setConfirm(false); await change(p, { status: "disabled" }, `${p.name} is disabled and signed out everywhere.`); }}>Disable and sign out</button></>}>
      <p style={{ margin: 0 }}>{p.name} is signed out of every browser at once{p.live_sessions > 0 ? `, including ${p.live_sessions === 1 ? "the session" : `${p.live_sessions} sessions`} open now` : ""}, and cannot sign in until an admin re-enables the account. Their rooms, files and comments stay as they are.</p>
    </Modal>}
  </div>;
}

function AddPerson({ roles, rooms, onClose, onDone }: { roles: any[]; rooms: any[]; onClose: () => void; onDone: (id: string) => void }) {
  const act = useAct();
  const [name, setName] = useState(""), [email, setEmail] = useState(""), [role, setRole] = useState("member");
  const [all, setAll] = useState(true), [chosen, setChosen] = useState<string[]>([]);
  const r = roles.find(x => x.id === role);
  const ready = name.trim() && email.trim() && (all || role === "admin" || chosen.length > 0);
  const add = async () => {
    if (!ready) return;
    const made = await act(() => api.post("/team", { name: name.trim(), email: email.trim(), role, all_rooms: all || role === "admin", rooms: all ? [] : chosen }),
      `${name.trim()} added as ${r?.name}. They sign in with a code sent to ${email.trim()}.`);
    if (made) onDone(made.id);
  };
  return <Modal title="Add someone to the Surge team" onClose={onClose} footer={<><span className="grow" />
    <button className="btn" onClick={onClose}>Cancel</button><button className="btn dark" disabled={!ready} onClick={add}>Add person</button></>}>
    <div className="fgrid">
      <label className="fld"><span>Full name</span><input className="inp" autoFocus value={name} onChange={e => setName(e.target.value)} /></label>
      <label className="fld"><span>Work email</span><input className="inp" placeholder="name@surgepe.com" value={email} onChange={e => setEmail(e.target.value)} onKeyDown={e => { if (e.key === "Enter") add(); }} /></label>
    </div>
    <label className="fld"><span>Role</span><select className="inp" value={role} onChange={e => setRole(e.target.value)}>
      {roles.map(x => <option key={x.id} value={x.id}>{x.name}</option>)}</select></label>
    <div className="psw" key={role}><RoleSummary role={r} /></div>
    <div className="fld" style={{ marginTop: 14 }}><span>Rooms they can work in</span>
      {role === "admin" ? <div className="mute">All rooms. Admins always have every room.</div> : <>
        <div className="seg wide" role="radiogroup" aria-label="Rooms they can work in">
          <button role="radio" aria-checked={all} className={all ? "on" : ""} onClick={() => setAll(true)}>All rooms</button>
          <button role="radio" aria-checked={!all} className={!all ? "on" : ""} onClick={() => setAll(false)}>Only these rooms</button></div>
        {!all && <RoomPicker rooms={rooms} chosen={chosen} onToggle={(id, on) => setChosen(c => on ? [...c, id] : c.filter(x => x !== id))} />}</>}
    </div>
  </Modal>;
}

// ---------------------------------------------------------------- Security and sign-in
function useSettings() { return useLoad<any>(() => api.get("/settings"), [], "/settings"); }

function Security({ reloadMe }: { reloadMe: () => void }) {
  const s = useSettings();
  const { save, saved } = useSaver();
  if (s.error) return <Empty title="Settings could not be loaded">{s.error}</Empty>;
  if (!s.data) return <Skel kind="line" n={6} />;
  const { values: v, bounds: b, can_edit } = s.data;
  const set = (key: string, value: any, msg: string, after?: () => void) =>
    save(key, () => api.patch("/settings", { [key]: value }), msg).then(r => { if (r) { s.reload(); after?.(); } return r; });
  const num = (key: string, unit: string, label: string, msg: (n: number) => string, after?: () => void) =>
    <><NumberField label={label} value={v[key]} min={b[key].min} max={b[key].max} unit={unit} disabled={!can_edit} onSave={n => set(key, n, msg(n), after)} /><Saved on={saved === key} /></>;
  const onoff = (key: string, label: string, yes: string, no: string) =>
    <><Seg label={label} value={v[key]} disabled={!can_edit} options={[[true, "On"], [false, "Off"]]} onPick={x => set(key, x, x ? yes : no)} /><Saved on={saved === key} /></>;
  return <>
    <h2>Security and sign-in</h2>
    
    {!can_edit && <ReadOnly what="these settings" />}
    <h3 className="set-sub">Sessions</h3>
    <Row label="Sign out after idle">
      {num("idle_minutes", "minutes", "Minutes idle before sign-out", n => `People are now signed out after ${n} minutes idle.`, reloadMe)}</Row>
    <Row label="Longest session" help="Applies to new sessions.">
      {num("session_hours", "hours", "Longest session in hours", n => `New sessions now last at most ${n} hours.`)}</Row>
    <Row label="Sign-in code expiry" help="Five wrong tries end a code early.">
      {num("code_minutes", "minutes", "Minutes a sign-in code works", n => `Sign-in codes now work for ${n} minutes.`)}</Row>
    <h3 className="set-sub">Wrong codes</h3>
    <p className="lead">Five wrong codes or code requests in a row, from one address or one device, pause sign-in there. The sixth locks the address and bans the network and the device. The person and every admin are emailed.</p>
    <Row label="Locked email address">
      {v.email_lock_hours ? <>{num("email_lock_hours", "hours", "Hours an address stays locked", n => n ? `Locked addresses now open again after ${plural(n, "hour")}.` : "Locked addresses now stay locked until an admin unlocks them.")}</>
        : <span className="set-ro">Until an admin unlocks it</span>}
      <button className="btn sm" disabled={!can_edit} onClick={() => set("email_lock_hours", v.email_lock_hours ? 0 : 24, v.email_lock_hours ? "Locked addresses now stay locked until an admin unlocks them." : "Locked addresses now open again after 24 hours.")}>
        {v.email_lock_hours ? "Until an admin unlocks it" : "Use hours instead"}</button></Row>
    <Row label="Banned network address" help="An office or VPN can share one address, so a ban can stop a whole firm. Lift it below.">
      {num("ip_ban_hours", "hours", "Hours a network address stays banned", n => `Network addresses are now banned for ${plural(n, "hour")}.`)}</Row>
    <Row label="Banned device">
      {num("device_ban_hours", "hours", "Hours a device stays banned", n => `Devices are now banned for ${plural(n, "hour")}.`)}</Row>
    <Blocks />
    <MoreOptions id="security" summary="Page fetching, virus scan, flags">
    <h3 className="set-sub">Page fetching</h3>
    <Row label="Page fetch limit" help="Per visit, per minute. Readers never reach it; scripts do.">
      {num("page_rate", "pages a minute", "Pages a minute", n => `A visit may now fetch ${n} pages a minute.`)}</Row>
    <h3 className="set-sub">Virus scan</h3>
    <Row label="Wait for the virus scan" help="If the scanner is not running, new files still reach Surge, and are scanned as soon as it is back.">
      {onoff("scan_hold", "Keep unscanned files from people outside Surge", "Files the virus scanner has not read stay out of reach of people outside Surge.",
        "Files the virus scanner has not read are now shown to people outside Surge with access.")}</Row>
    <Row label="Oldest virus signatures allowed" help="Older than this, new files wait as not scanned and admins are emailed.">
      {num("sig_max_age_hours", "hours", "Oldest virus signatures allowed, in hours", n => `Files now wait as not scanned when the signatures are over ${n} hours old.`)}</Row>
    <Row label="Rescan stored files" help="When the signatures or the rules update, each stored file is read again at most this often.">
      {num("rescan_min_hours", "hours", "Hours between rescans of a stored file", n => `Stored files are now rescanned at most every ${n} hours.`)}</Row>
    <Row label="Password-protected files" help="They cannot be scanned. Held: staff decide. Refused: the sender is told to send it without a password.">
      <Seg label="Password-protected files" value={v.encrypted_policy} disabled={!can_edit} options={[["hold", "Hold"], ["refuse", "Refuse"]]}
        onPick={x => set("encrypted_policy", x, x === "hold" ? "Password-protected files are now held for staff." : "Password-protected files are now refused, and the sender is told why.")} />
      <Saved on={saved === "encrypted_policy"} /></Row>
    <ScannerState />
    <h3 className="set-sub">Flags for unusual visits</h3>
    <p className="lead">Flags show in the room's Overview. They never cut anyone off.</p>
    <Row label="Slowed down repeatedly">
      {num("flag_throttled", "times", "Times slowed down", n => `Visits slowed down ${n} or more times are flagged.`)}</Row>
    <Row label="Pages fetched but never on screen">
      {num("flag_unseen_pages", "pages", "Pages fetched but not shown", n => `Visits fetching ${n} or more unseen pages are flagged.`)}</Row>
    <Row label="Pages fetched outside the viewer">
      {onoff("flag_outside_viewer", "Flag pages fetched outside the viewer", "Pages fetched outside the viewer are flagged.", "Pages fetched outside the viewer are no longer flagged.")}</Row>
    <Row label="One visit from several places">
      {onoff("flag_shared_login", "Flag one visit from several places", "Visits from several addresses or browsers are flagged.", "Visits from several addresses or browsers are no longer flagged.")}</Row>
    </MoreOptions>
    <Updated v={v} />
  </>;
}

/** How fresh ClamAV's signatures were at the worker's last look, and the engines' versions. */
function ScannerState() {
  const st = useLoad(() => api.get("/scanner"), [], "/scanner");
  const d: any = st.data;
  if (!d) return null;
  const sig = d.signatures || {};
  return <p className="faint" style={{ fontSize: 12 }}>
    {sig.stale ? <b style={{ color: "var(--ink)", fontWeight: 600 }}>Out of date: new files wait as not scanned. </b> : null}
    {sig.age_hours != null ? `Signatures ${sig.age_hours} hours old (${sig.version ?? "unknown"}), checked ${ago(sig.checked_at)}. ` : "The scanner has not reported yet. "}
    {d.yara ? `${d.yara}. ` : "YARA not installed. "}{d.olevba ? `${d.olevba}.` : "oletools not installed."}</p>;
}

const Updated = ({ v }: { v: any }) => v.updated_at
  ? <p className="faint" style={{ fontSize: 12, marginTop: 20 }}>Last changed {fmtDateTime(v.updated_at)}{v.updated_by_name ? ` by ${v.updated_by_name}` : ""}. See Change history for every change.</p> : null;

// ---------------------------------------------------------------- locks and bans (Package Z)
const blockWhat = (b: any) => b.kind === "email" ? b.email : b.kind === "ip" ? b.ip : b.device || "A device";
const blockKind = (b: any) => b.kind === "email" ? (b.account_name ? `Email address · ${b.account_name}` : "Email address")
  : b.kind === "ip" ? "Network address" : `Device${b.place ? ` · ${b.place}` : b.device_ip ? ` · last at ${b.device_ip}` : ""}`;
const blockEnds = (b: any) => !b.live ? (b.lifted_at ? `${b.kind === "email" ? "Unlocked" : "Lifted"} by ${b.lifted_by_name || "an admin"}, ${fmtDateTime(b.lifted_at)}` : `Ended ${fmtDateTime(b.ends_at)}`)
  : b.ends_at ? fmtDateTime(b.ends_at) : "Until an admin unlocks it";
function useBlocks() { return useLoad<any>(() => api.get("/settings/signin-blocks"), [], "/settings/signin-blocks"); }
async function liftBlock(b: any, save: (k: string, fn: () => Promise<any>, msg: string) => Promise<any>, reload: () => void) {
  const what = blockWhat(b);
  if (await save("blocks", () => api.post(`/settings/signin-blocks/${b.id}/lift`), b.kind === "email" ? `Unlocked ${what}.${b.account_name ? " They were emailed." : ""}` : `Lifted the ban on ${what}.`)) reload();
}
function Blocks() {
  const bl = useBlocks();
  const { save } = useSaver();
  if (bl.error) return <Empty title="Locks and bans could not be loaded">{bl.error}</Empty>;
  if (!bl.data) return <Skel kind="line" n={3} />;
  const live = bl.data.blocks.filter((b: any) => b.live), past = bl.data.blocks.filter((b: any) => !b.live);
  return <>
    <h3 className="set-sub">Locked and banned {live.length > 0 && <span className="cnt">{live.length}</span>}</h3>
    {!live.length ? <p className="lead">Nothing is locked or banned.</p> : <div className="set-scroll"><table className="set-tbl blk-tbl">
      <thead><tr><th>What</th><th>Why</th><th>Ends</th><th aria-label="Actions" /></tr></thead>
      <tbody>{live.map((b: any) => <tr key={b.id}>
        <td><span className="ell" style={{ display: "block", maxWidth: 300 }}>{blockWhat(b)}</span><span className="sub">{blockKind(b)}</span></td>
        <td>{b.reason}<span className="sub">{fmtDateTime(b.created_at)}</span></td>
        <td className="mute">{blockEnds(b)}</td>
        <td>{bl.data.can_lift && <button className="btn sm" onClick={() => liftBlock(b, save, bl.reload)}>{b.kind === "email" ? "Unlock" : "Lift"}</button>}</td></tr>)}</tbody>
    </table></div>}
    {past.length > 0 && <p className="faint" style={{ fontSize: 12, marginTop: 10 }}>In the last 30 days: {past.slice(0, 3).map((b: any) => `${blockWhat(b)}, ${blockEnds(b).toLowerCase()}`).join("; ")}{past.length > 3 ? `; and ${past.length - 3} more` : ""}. Every unlock and lift is in Change history.</p>}
  </>;
}
function PBlocks() {
  const bl = useBlocks();
  const { save } = useSaver();
  const [pick, setPick] = useState<any>(null);
  if (!bl.data) return null;
  const live = bl.data.blocks.filter((b: any) => b.live);
  return <>
    <ListGroup head="Locked and banned" foot={bl.data.can_lift ? undefined : "Only an admin can unlock or lift."}>
      {!live.length ? <ListRow title="Nothing is locked or banned" /> : live.map((b: any) => <ListRow key={b.id} title={blockWhat(b)}
        sub={`${blockKind(b).split(" · ")[0]} · ${b.ends_at ? `ends ${fmtDateTime(b.ends_at)}` : "until unlocked"}`}
        value={bl.data.can_lift ? (b.kind === "email" ? "Unlock" : "Lift") : undefined} onClick={bl.data.can_lift ? () => setPick(b) : undefined} />)}</ListGroup>
    {pick && <ActionSheet title={blockWhat(pick)} onClose={() => setPick(null)} items={[{ label: pick.kind === "email" ? "Unlock" : "Lift the ban", fn: () => liftBlock(pick, save, bl.reload) }]} />}
  </>;
}

// ---------------------------------------------------------------- New rooms
function FolderList({ names, inbox, disabled, onSave, label }: { names: string[]; inbox: string | null; disabled: boolean; label: string; onSave: (names: string[], inbox: string | null) => Promise<any> }) {
  const [text, setText] = useState(names.join("\n"));
  useEffect(() => { setText(names.join("\n")); }, [names.join("\n")]);
  const commit = async () => {
    const list = text.split("\n").map(x => x.trim()).filter(Boolean);
    if (list.join("\n") === names.join("\n")) { setText(names.join("\n")); return; }
    if (!list.length) { setText(names.join("\n")); return; }
    if (!(await onSave(list, inbox && list.includes(inbox) ? inbox : null))) setText(names.join("\n"));
  };
  return <>
    <textarea className="set-ta short" aria-label={label} value={text} disabled={disabled} onChange={e => setText(e.target.value)} onBlur={commit} />
    <span className="hint">One folder per line, in order. Saved when you click away.</span>
    <label className="unit" style={{ marginTop: 6 }}>Outside uploads go to
      <select className="inp sm" style={{ width: "auto" }} aria-label={`${label}: folder for outside uploads`} value={inbox || ""} disabled={disabled}
        onChange={e => onSave(names, e.target.value || null)}>
        <option value="">No upload folder</option>{names.map(n => <option key={n} value={n}>{n}</option>)}</select></label>
  </>;
}

function NewRooms() {
  const s = useSettings();
  const { save, saved } = useSaver();
  const [terms, setTerms] = useState<string | null>(null);
  if (s.error) return <Empty title="Settings could not be loaded">{s.error}</Empty>;
  if (!s.data) return <Skel kind="line" n={6} />;
  const { values: v, bounds: b, can_edit } = s.data;
  const patch = (key: string, body: any, msg: string) => save(key, () => api.patch("/settings", body), msg).then(r => { if (r) s.reload(); return r; });
  const draft = terms ?? v.default_terms, dirty = terms !== null && terms.trim() !== v.default_terms;
  return <>
    <h2>New rooms</h2>
    <p className="lead">Existing rooms keep what they have.</p>
    {!can_edit && <ReadOnly what="these defaults" />}
    <Row label="Deal room folders">
      <FolderList label="Deal room folders" names={v.deal_folders} inbox={v.deal_upload_folder} disabled={!can_edit}
        onSave={(n, i) => patch("deal", { deal_folders: n, deal_upload_folder: i }, "Deal room template saved. New deal rooms start with these folders.")} />
      <Saved on={saved === "deal"} /></Row>
    <Row label="Investor room folders">
      <FolderList label="Investor room folders" names={v.investor_folders} inbox={v.investor_upload_folder} disabled={!can_edit}
        onSave={(n, i) => patch("investor", { investor_folders: n, investor_upload_folder: i }, "Investor room template saved.")} />
      <Saved on={saved === "investor"} /></Row>
    <Row label="Portfolio company folders">
      <FolderList label="Portfolio company folders" names={v.portfolio_folders || []} inbox={v.portfolio_upload_folder ?? null} disabled={!can_edit}
        onSave={(n, i) => patch("portfolio", { portfolio_folders: n, portfolio_upload_folder: i }, "Portfolio company template saved. Uploads from the company go into a folder for their month.")} />
      <Saved on={saved === "portfolio"} /></Row>
    <MoreOptions id="newrooms" summary="Access length, default terms">
    <Row label="Access length for new groups" help="A room can set its own.">
      <NumberField label="Days of access for new groups" value={v.default_access_days} min={b.default_access_days.min} max={b.default_access_days.max} unit="days" disabled={!can_edit}
        onSave={n => patch("days", { default_access_days: n }, `New groups now get ${n} days of access.`)} />
      <Saved on={saved === "days"} /></Row>
    <Row full label="Default confidentiality terms" help="One term per line. A room can set its own.">
      <textarea className="set-ta" aria-label="Default confidentiality terms" value={draft} disabled={!can_edit} onChange={e => setTerms(e.target.value)} />
      {can_edit && <div className="set-acts">
        <button className="btn dark" disabled={!dirty} onClick={async () => { if (await patch("terms", { default_terms: draft }, "Default terms saved. Invitations from now on show the new text.")) setTerms(null); }}>Save terms</button>
        {dirty && <button className="btn ghost" onClick={() => setTerms(null)}>Discard changes</button>}
        <Saved on={saved === "terms"} />
        {dirty && <span className="faint" style={{ fontSize: 12 }}>Not saved yet</span>}
      </div>}
      <span className="hint">People who already accepted are not asked again. To ask them, use Ask everyone to accept again in a room's Settings.</span>
    </Row>
    </MoreOptions>
    <Updated v={v} />
  </>;
}

// ---------------------------------------------------------------- Your account
type Zone = { id: string; label: string; city: string; off: number };
let ZONES: Zone[] | null = null;
// the browser may list a zone under its old name; people know the new one
const RENAMED: Record<string, string> = { Calcutta: "Kolkata", Saigon: "Ho Chi Minh", Katmandu: "Kathmandu", Rangoon: "Yangon", Kiev: "Kyiv", Godthab: "Nuuk", Asmera: "Asmara" };
const city = (z: string) => { const c = (z.split("/").pop() || z).replace(/_/g, " "); return RENAMED[c] || c; };
/** Every time zone the browser knows, as "(UTC+05:30) India Standard Time, Kolkata", ordered by offset. */
const zones = () => ZONES || (ZONES = (() => {
  const listed: string[] = (Intl as any).supportedValuesOf?.("timeZone") || ["UTC"];
  const names = listed.includes(BROWSER_ZONE) ? listed : [...listed, BROWSER_ZONE];
  const part = (z: string, n: string) => { try { return new Intl.DateTimeFormat("en-GB", { timeZone: z, timeZoneName: n as any }).formatToParts(new Date()).find(p => p.type === "timeZoneName")?.value || ""; } catch { return ""; } };
  return names.map(z => {
    const m = /GMT([+-])(\d+)(?::(\d+))?/.exec(part(z, "longOffset")), sign = m?.[1] || "+", h = m?.[2] || "0", mi = m?.[3] || "00";
    const off = (sign === "-" ? -1 : 1) * (+h * 60 + +mi);
    return { id: z, city: city(z), off, label: `(UTC${sign}${h.padStart(2, "0")}:${mi}) ${part(z, "long") || z}, ${city(z)}` };
  }).sort((a, b) => a.off - b.off || a.city.localeCompare(b.city));
})());
export const zoneToast = (z: string) => `Times now show in ${city(z || BROWSER_ZONE)} time.`;
/** Time zone: a field with a searchable list. Empty means the browser's own; picking saves at once. */
export function TimeZoneSelect({ value, onSave, disabled }: { value: string; onSave: (z: string) => Promise<any>; disabled?: boolean }) {
  const [v, setV] = useState(value), [open, setOpen] = useState(false), [q, setQ] = useState("");
  const btn = useRef<HTMLButtonElement>(null), list = useRef<HTMLDivElement>(null);
  useEffect(() => setV(value), [value]);
  useEffect(() => {
    if (!open) return;
    const off = (e: MouseEvent) => { if (!list.current?.contains(e.target as Node) && !btn.current?.contains(e.target as Node)) setOpen(false); };
    const k = (e: KeyboardEvent) => { if (e.key === "Escape") { e.stopPropagation(); setOpen(false); btn.current?.focus(); } };
    document.addEventListener("mousedown", off); window.addEventListener("keydown", k, true);
    setTimeout(() => list.current?.querySelector(".cur")?.scrollIntoView({ block: "center" }), 0);
    return () => { document.removeEventListener("mousedown", off); window.removeEventListener("keydown", k, true); };
  }, [open]);
  const cur = v || BROWSER_ZONE, all = zones(), t = q.trim().toLowerCase();
  const shown = t ? all.filter(z => `${z.label} ${z.id}`.toLowerCase().includes(t)) : all;
  const pick = async (z: string) => { const save = z === BROWSER_ZONE ? "" : z, was = v; setOpen(false); setQ(""); if (save === v) return; setV(save); if (!await onSave(save)) setV(was); };
  const r = btn.current?.getBoundingClientRect();
  return <>
    <button ref={btn} className={"tzf" + (open ? " open" : "")} disabled={disabled} aria-haspopup="listbox" aria-expanded={open} onClick={() => setOpen(o => !o)}>
      <I n="globe" /><span className="ell">{all.find(z => z.id === cur)?.label || cur}</span><I n="down" s /></button>
    {open && r && createPortal(<div ref={list} className="tzpop" style={{ left: r.left, top: r.bottom + 4 }}>
      <label className="find"><I n="search" /><input autoFocus placeholder="Search time zones" value={q} onChange={e => setQ(e.target.value)}
        onKeyDown={e => { if (e.key === "Enter" && shown[0]) pick(shown[0].id); }} /></label>
      <div className="tzl" role="listbox">{shown.slice(0, 200).map(z => <button key={z.id} role="option" aria-selected={z.id === cur} className={z.id === cur ? "cur" : ""} onClick={() => pick(z.id)}>
        <span className="mck">{z.id === cur && <I n="check" />}</span><span className="ell">{z.label}</span>{z.id === BROWSER_ZONE && <small>This browser</small>}</button>)}
        {!shown.length && <div className="faint" style={{ padding: "6px 10px" }}>No time zone matches</div>}</div>
    </div>, document.body)}
  </>;
}
function Account({ me, reloadMe }: { me: any; reloadMe: () => void }) {
  const a = useLoad<any>(() => api.get("/account"), [], "/account");
  const { save, saved } = useSaver();
  if (a.error) return <Empty title="Your account could not be loaded">{a.error}</Empty>;
  if (!a.data) return <Skel kind="line" n={4} />;
  return <>
    <h2>Your account</h2>
    
    <Row label="Name">
      <TextField label="Your name" value={a.data.name} onSave={n => save("name", () => api.patch("/account", { name: n }), "Your name is saved.").then(r => { if (r) { a.reload(); reloadMe(); } return r; })} />
      <Saved on={saved === "name"} /></Row>
    <Row label="Email"><span className="set-ro">{a.data.email}</span></Row>
    <Row label="Time zone" help="Every date and time in the app shows in it.">
      <TimeZoneSelect value={me.account.time_zone || ""} onSave={z => save("tz", () => api.patch("/me", { time_zone: z }), zoneToast(z)).then(r => { if (r) reloadMe(); return r; })} />
      <Saved on={saved === "tz"} /></Row>
    <Row label="Role" help="An admin changes roles in Surge team.">
      <span className="set-ro">{a.data.role_name || "Outside person"}</span>
      {a.data.role && <button className="link" style={{ fontSize: 13 }} onClick={() => go("settings/roles")}>What it allows</button>}</Row>
    <DeviceTable a={a.data} reload={a.reload} />
  </>;
}

function browser(ua?: string) {
  if (!ua) return "Unknown browser";
  const b = /Edg\//.test(ua) ? "Edge" : /Firefox\//.test(ua) ? "Firefox" : /Chrome\//.test(ua) ? "Chrome" : /Safari\//.test(ua) ? "Safari" : /python|curl|httpx|testclient/i.test(ua) ? "Script or tool" : "Browser";
  const os = /iPhone|iPad/.test(ua) ? "iOS" : /Android/.test(ua) ? "Android" : /Mac OS X/.test(ua) ? "macOS" : /Windows/.test(ua) ? "Windows" : /Linux/.test(ua) ? "Linux" : "";
  return os ? `${b} on ${os}` : b;
}

// ---------------------------------------------------------------- Change history
const LABEL: Record<string, string> = {
  idle_minutes: "sign out after idle", session_hours: "longest session", code_minutes: "sign-in code expiry", page_rate: "page fetch limit",
  flag_throttled: "slowed-down flag", flag_unseen_pages: "unseen pages flag", flag_outside_viewer: "outside-the-viewer flag",
  flag_shared_login: "several-places flag", default_access_days: "access length for new groups", deal_folders: "deal room folders",
  deal_upload_folder: "deal room upload folder", investor_folders: "investor room folders", investor_upload_folder: "investor room upload folder",
  portfolio_folders: "portfolio company folders", portfolio_upload_folder: "portfolio company upload folder",
  default_terms: "default confidentiality terms", scan_hold: "wait for the virus scan",
  email_lock_hours: "locked email address", ip_ban_hours: "banned network address", device_ban_hours: "banned device",
  sig_max_age_hours: "oldest virus signatures allowed", rescan_min_hours: "rescan stored files", encrypted_policy: "password-protected files",
};
const show = (k: string, x: any) => typeof x === "boolean" ? (x ? "on" : "off") : x === null ? "none"
  : Array.isArray(x) ? x.join(", ") : k === "default_terms" ? "new text" : String(x);

const roleWord = (id?: string) => id === "admin" ? "Admin" : id === "member" ? "Member" : id === "deal_lead" ? "Deal lead" : id === "read_only" ? "Read only" : "another role";
const list = (xs?: string[]) => !xs?.length ? "no rooms" : xs.length <= 3 ? xs.join(", ") : `${xs.slice(0, 3).join(", ")} and ${xs.length - 3} more`;
const rooms = (x: any) => !x ? "none" : x.all_rooms ? "all rooms" : list(x.rooms);
const PERM_LABEL: Record<string, string> = Object.fromEntries(PERM_GROUPS.flatMap(g => g.perms));
const permList = (ps: string[]) => ps.map(p => (PERM_LABEL[p] || p).toLowerCase()).join(", ");
const permDiff = (a: string[], b: string[]) => {
  const added = b.filter(p => !a.includes(p)), gone = a.filter(p => !b.includes(p));
  return [added.length && `: now allows ${permList(added)}`, gone.length && `${added.length ? "; " : ": "}no longer ${permList(gone)}`].filter(Boolean).join("");
};

export function describe(action: string, d: any): string {
  switch (action) {
    case "settings.changed": return "Changed " + Object.entries(d).filter(([k, c]) => k === "default_terms" || (c && typeof c === "object")).map(([k, c]: [string, any]) =>
      k === "default_terms" ? "the default confidentiality terms" : `${LABEL[k] || k} from ${show(k, c.from)} to ${show(k, c.to)}`).join("; ");
    case "staff.added": return `Added ${d.name || d.email} (${d.email}) as ${d.role_name || roleWord(d.role)}${d.all_rooms === false ? `, in ${list(d.rooms)}` : ""}`;
    case "staff.added_on_server": return `${d.email} was made an Admin on the server`;
    case "staff.role_changed": return `Changed ${d.name || d.email} from ${d.from_name || roleWord(d.from)} to ${d.to_name || roleWord(d.to)}`;
    case "staff.rooms_changed": return `Changed ${d.name || d.email}'s rooms from ${rooms(d.from)} to ${rooms(d.to)}`;
    case "room.staff_added": return `Added ${d.name || d.email} to ${d.room_name || "a room"}`;
    case "room.staff_removed": return `Took ${d.name || d.email} off ${d.room_name || "a room"}`;
    case "role.created": return `Created the role ${d.name}${d.perms?.length ? `, allowing ${permList(d.perms)}` : ""}`;
    case "role.changed": return `Changed the role ${d.from?.name !== d.to?.name ? `${d.from?.name} to ${d.to?.name}` : d.to?.name}${permDiff(d.from?.perms || [], d.to?.perms || [])}`;
    case "role.deleted": return `Deleted the role ${d.name}`;
    case "staff.disabled": return `Disabled ${d.email}${d.sessions_ended ? ` and ended ${d.sessions_ended} ${d.sessions_ended === 1 ? "session" : "sessions"}` : ""}`;
    case "staff.enabled": return `Re-enabled ${d.email}`;
    case "account.renamed": return `Changed their name from ${d.from} to ${d.to}`;
    case "account.sessions_ended": return `Signed out of ${d.count} other ${d.count === 1 ? "session" : "sessions"}`;
    case "account.session_ended": return "Signed out one of their devices";
    case "account.signed_out_everywhere": return "Signed out everywhere";
    case "account.rechecked": return "Confirmed it was them with a fresh code";
    case "account.many_devices": return `${d.email} was active on ${d.devices} devices in a day`;
    case "signin.locked": return `Sign-in was paused for ${d.email || d.ip || "a device"}: ${String(d.reason || "too many wrong tries").toLowerCase()}`;
    case "signin.unlocked": return `Unlocked sign-in for ${d.email}`;
    case "signin.lifted": return `Lifted the ban on ${d.kind === "ip" ? `the network address ${d.ip}` : "a device"}`;
    default: return action;
  }
}

function History() {
  const h = useLoad<any[]>(() => api.get("/settings/history"), []);
  if (h.error) return <Empty title="The history could not be loaded">{h.error}</Empty>;
  return <>
    <h2>Change history</h2>
    <p className="lead">Other room changes are in each room's Activity tab.</p>
    {!h.data ? <Skel kind="line" n={5} /> : !h.data.length ? <Empty title="No changes yet" /> :
      <table className="set-tbl set-hist"><tbody>{h.data.map(x => <tr key={x.id}>
        <td>{fmtDateTime(x.at)}</td><td><b style={{ fontWeight: 500 }}>{x.actor || "Server"}</b> <span>{describe(x.action, { ...x.detail, room_name: x.room })}</span></td></tr>)}</tbody></table>}
  </>;
}

// ---------------------------------------------------------------- app Settings pages on a phone (stopgap, 14 Nov 2026)
const onlyAdmin = (what: string) => `Only an admin can change ${what}. You can see the current values.`;
const updatedLine = (v: any) => v.updated_at ? `Last changed ${fmtDateTime(v.updated_at)}${v.updated_by_name ? ` by ${v.updated_by_name}` : ""}. Every change is in Change history.` : undefined;

function PTeam({ me, reloadMe }: { me: any; reloadMe: () => void }) {
  const t = useLoad<any>(() => api.get("/team"), [], "/team");
  const { save } = useSaver();
  const [open, setOpen] = useState<string | null>(null), [adding, setAdding] = useState(false);
  if (t.error) return <Empty title="The team could not be loaded">{t.error}</Empty>;
  if (!t.data) return <Skel n={4} />;
  const { people, roles, rooms, can_edit } = t.data;
  const change = async (p: any, body: any, msg: string) => {
    const r = await save(p.id, () => api.patch(`/team/${p.id}`, body), msg);
    if (r) { t.reload(); if (p.id === me.account.id) reloadMe(); }
    return r;
  };
  const sel = people.find((p: any) => p.id === open);
  return <>
    <ListGroup foot={can_edit ? undefined : onlyAdmin("the team")}>{people.map((p: any) => { const self = p.id === me.account.id, off = p.status !== "active";
      return <ListRow key={p.id} lead={<Avatar name={p.name} org="Surge" />} title={<>{p.name}{self && <span className="faint"> (you)</span>}</>} sub={p.email}
        value={off ? "Disabled" : p.role_name} chevron onClick={() => setOpen(p.id)} />; })}</ListGroup>
    {can_edit && <ListGroup><ListRow icon="userplus" title="Add someone" className="ptint" onClick={() => setAdding(true)} /></ListGroup>}
    {sel && <GPage title={sel.name} back="Surge team" onBack={() => setOpen(null)}>
      <PPerson p={sel} me={me} roles={roles} rooms={rooms} canEdit={can_edit} change={change} /></GPage>}
    {adding && <AddPerson roles={roles} rooms={rooms || []} onClose={() => setAdding(false)} onDone={id => { setAdding(false); t.reload().then(() => setOpen(id)); }} />}
  </>;
}
function PPerson({ p, me, roles, rooms, canEdit, change }: { p: any; me: any; roles: any[]; rooms?: any[]; canEdit: boolean; change: (p: any, body: any, msg: string) => Promise<any> }) {
  const self = p.id === me.account.id, off = p.status !== "active", edit = canEdit && !self;
  const role = roles.find((r: any) => r.id === p.role);
  const disable = async () => { if (await confirmBox({ title: `Disable ${p.name}?`, ok: "Disable", danger: true,
    message: `${p.name} is signed out of every browser at once${p.live_sessions > 0 ? `, including ${p.live_sessions === 1 ? "the session" : `${p.live_sessions} sessions`} open now` : ""}, and cannot sign in until an admin re-enables the account. Their rooms, files and comments stay as they are.` }))
    await change(p, { status: "disabled" }, `${p.name} is disabled and signed out everywhere.`); };
  return <>
    <ListGroup foot={`${off ? "Disabled" : p.live_sessions > 0 ? "Active, signed in now" : "Active"} · ${p.last_signin_at ? `last signed in ${ago(p.last_signin_at)}` : "never signed in"}`}>
      <ListRow lead={<Avatar name={p.name} org="Surge" />} title={<>{p.name}{self && <span className="faint"> (you)</span>}</>} sub={p.email} className="pme" /></ListGroup>
    <ListGroup foot={self && canEdit ? "Ask another admin to change your role." : undefined}>
      {edit ? <PickerRow label="Role" value={p.role} options={roles.map((r: any) => [r.id, r.name] as [string, string])}
          onPick={v => change(p, { role: v }, `${p.name} is now ${roles.find((r: any) => r.id === v)?.name}.`)} />
        : <ListRow title="Role" value={p.role_name} />}
    </ListGroup>
    <ListGroup head={`What ${role?.name || "the role"} allows`}><RoleRows role={role} /></ListGroup>
    <PhoneRoomAccess person={p} rooms={rooms} canEdit={edit || (canEdit && self && p.role !== "admin")} onSave={(body, msg) => change(p, body, msg)} />
    {edit && <ListGroup>{off ? <ListRow icon="play" title="Re-enable account" className="ptint" onClick={() => change(p, { status: "active" }, `${p.name} can sign in again.`)} />
      : <ListRow title="Disable account" danger onClick={disable} />}</ListGroup>}
  </>;
}

// Security and sign-in on a phone (Figma group 4, Screen Time limits): every number a picker row, three groups.
const STEPS: Record<string, number[]> = { idle_minutes: [5, 10, 15, 20, 30, 45, 60, 90, 120], session_hours: [1, 2, 4, 8, 12, 16, 24], code_minutes: [5, 10, 15, 20, 30],
  page_rate: [10, 20, 30, 40, 60, 80, 100, 150, 200], flag_throttled: [1, 2, 3, 5, 10, 20, 50], flag_unseen_pages: [3, 5, 10, 15, 25, 50, 100, 200, 500],
  email_lock_hours: [0, 1, 4, 12, 24, 48, 72, 168], ip_ban_hours: [1, 4, 12, 24, 48, 72, 168], device_ban_hours: [1, 4, 12, 24, 48, 72, 168, 720],
  sig_max_age_hours: [12, 24, 48, 72, 96, 168], rescan_min_hours: [6, 12, 24, 48, 168] };
function PSecurity({ reloadMe }: { reloadMe: () => void }) {
  const s = useSettings();
  const { save } = useSaver();
  if (s.error) return <Empty title="Settings could not be loaded">{s.error}</Empty>;
  if (!s.data) return <Skel kind="line" n={6} />;
  const { values: v, bounds: b, can_edit } = s.data;
  const set = (key: string, value: any, msg: string, after?: () => void) =>
    save(key, () => api.patch("/settings", { [key]: value }), msg).then(r => { if (r) { s.reload(); after?.(); } return r; });
  const pick = (key: string, label: string, word: (n: number) => string, msg: (n: number) => string, after?: () => void) => {
    const opts = [...new Set([...STEPS[key].filter(n => n >= b[key].min && n <= b[key].max), v[key]])].sort((x, y) => x - y);
    return <PickerRow label={label} value={String(v[key])} disabled={!can_edit} sheetTitle={label} options={opts.map(n => [String(n), word(n)] as [string, string])}
      onPick={x => set(key, Number(x), msg(Number(x)), after)} />;
  };
  const onoff = (key: string, label: string, yes: string, no: string) =>
    <SwitchRow title={label} on={!!v[key]} disabled={!can_edit} onChange={x => set(key, x, x ? yes : no)} />;
  return <>
    <ListGroup head="Sessions" foot={!can_edit ? onlyAdmin("these settings") : "Applies to new sessions. Five wrong tries end a code early."}>
      {pick("idle_minutes", "Sign out after idle", n => `${n} minutes`, n => `People are now signed out after ${n} minutes idle.`, reloadMe)}
      {pick("session_hours", "Longest session", n => plural(n, "hour"), n => `New sessions now last at most ${plural(n, "hour")}.`)}
      {pick("code_minutes", "Sign-in code expiry", n => `${n} minutes`, n => `Sign-in codes now work for ${n} minutes.`)}
    </ListGroup>
    <ListGroup head="Wrong codes" foot="The sixth wrong code or code request in a row locks the address and bans the network and the device. The person and every admin are emailed.">
      {pick("email_lock_hours", "Locked email address", n => n ? plural(n, "hour") : "Until unlocked", n => n ? `Locked addresses now open again after ${plural(n, "hour")}.` : "Locked addresses now stay locked until an admin unlocks them.")}
      {pick("ip_ban_hours", "Banned network address", n => plural(n, "hour"), n => `Network addresses are now banned for ${plural(n, "hour")}.`)}
      {pick("device_ban_hours", "Banned device", n => plural(n, "hour"), n => `Devices are now banned for ${plural(n, "hour")}.`)}
    </ListGroup>
    <PBlocks />
    <ListGroup head="Reading" foot="If the scanner is not running, new files still reach Surge, and are scanned as soon as it is back.">
      {pick("page_rate", "Page fetch limit", n => `${n} a minute`, n => `A visit may now fetch ${n} pages a minute.`)}
      {onoff("scan_hold", "Wait for the virus scan", "Files the virus scanner has not read stay out of reach of people outside Surge.", "Files the virus scanner has not read are now shown to people outside Surge with access.")}
      {pick("sig_max_age_hours", "Oldest signatures allowed", n => plural(n, "hour"), n => `Files now wait as not scanned when the signatures are over ${n} hours old.`)}
      {pick("rescan_min_hours", "Rescan stored files every", n => plural(n, "hour"), n => `Stored files are now rescanned at most every ${n} hours.`)}
      <PickerRow label="Password-protected files" value={v.encrypted_policy} disabled={!can_edit} sheetTitle="Password-protected files"
        options={[["hold", "Hold for staff"], ["refuse", "Refuse, tell the sender"]]}
        onPick={x => set("encrypted_policy", x, x === "hold" ? "Password-protected files are now held for staff." : "Password-protected files are now refused, and the sender is told why.")} />
    </ListGroup>
    <ListGroup head="Flag a visit when" foot={`Flags show in the room's Overview. They never cut anyone off. ${updatedLine(v)}`}>
      {pick("flag_throttled", "Slowed down repeatedly", n => plural(n, "time"), n => `Visits slowed down ${n} or more times are flagged.`)}
      {pick("flag_unseen_pages", "Pages fetched, never on screen", n => plural(n, "page"), n => `Visits fetching ${n} or more unseen pages are flagged.`)}
      {onoff("flag_outside_viewer", "Pages fetched outside the viewer", "Pages fetched outside the viewer are flagged.", "Pages fetched outside the viewer are no longer flagged.")}
      {onoff("flag_shared_login", "One visit from several places", "Visits from several addresses or browsers are flagged.", "Visits from several addresses or browsers are no longer flagged.")}
    </ListGroup>
  </>;
}

const KIND_TPL: [string, string, string][] = [["deal", "Deal room", "Deal room template saved. New deal rooms start with these folders."], ["investor", "Investor room", "Investor room template saved."],
  ["portfolio", "Portfolio company", "Portfolio company template saved. Uploads from the company go into a folder for their month."]];
function PNewRooms() {
  const s = useSettings();
  const { save } = useSaver();
  const [page, setPage] = useState<string | null>(null);
  if (s.error) return <Empty title="Settings could not be loaded">{s.error}</Empty>;
  if (!s.data) return <Skel kind="line" n={6} />;
  const { values: v, bounds: b, can_edit } = s.data;
  const patch = (key: string, body: any, msg: string) => save(key, () => api.patch("/settings", body), msg).then(r => { if (r) s.reload(); return r; });
  const tpl = KIND_TPL.find(k => k[0] === page);
  return <>
    <ListGroup head="Folders a new room starts with" foot={can_edit ? "Existing rooms keep what they have." : onlyAdmin("these defaults")}>
      {KIND_TPL.map(([k, l]) => { const names: string[] = v[`${k}_folders`] || []; return <ListRow key={k} icon="folder" title={l} value={plural(names.length, "folder")} chevron onClick={() => setPage(k)} />; })}
    </ListGroup>
    <ListGroup head="Access length for new groups" foot="A room can set its own.">
      <FieldRow label="Days of access"><NumInput label="Days of access for new groups" value={v.default_access_days} min={b.default_access_days.min} max={b.default_access_days.max} unit="days" disabled={!can_edit}
        onSave={n => patch("days", { default_access_days: n }, `New groups now get ${n} days of access.`)} /></FieldRow>
    </ListGroup>
    <ListGroup head="Default confidentiality terms" foot={updatedLine(v)}>
      <ListRow icon="lock" title="Default terms" sub={(v.default_terms || "").split("\n")[0]} chevron onClick={() => setPage("terms")} /></ListGroup>
    {tpl && <PFolders key={tpl[0]} title={tpl[1]} names={v[`${tpl[0]}_folders`] || []} inbox={v[`${tpl[0]}_upload_folder`] ?? null} disabled={!can_edit} onBack={() => setPage(null)}
      onSave={(n, i) => patch(tpl[0], { [`${tpl[0]}_folders`]: n, [`${tpl[0]}_upload_folder`]: i }, tpl[2])} />}
    {page === "terms" && <PDefaultTerms text={v.default_terms} disabled={!can_edit} onBack={() => setPage(null)}
      onSave={t => patch("terms", { default_terms: t }, "Default terms saved. Invitations from now on show the new text.")} />}
  </>;
}
function PFolders({ title, names, inbox, disabled, onBack, onSave }: { title: string; names: string[]; inbox: string | null; disabled: boolean; onBack: () => void; onSave: (names: string[], inbox: string | null) => Promise<any> }) {
  const [text, setText] = useState(names.join("\n"));
  useEffect(() => { setText(names.join("\n")); }, [names.join("\n")]);   // eslint-disable-line
  const list = text.split("\n").map(x => x.trim()).filter(Boolean), dirty = list.join("\n") !== names.join("\n") && list.length > 0;
  return <GPage title={title} back="New rooms" onBack={onBack} actions={!disabled ? <NavButton text="Save" label="Save folders" disabled={!dirty} onClick={() => onSave(list, inbox && list.includes(inbox) ? inbox : null)} /> : undefined}>
    <ListGroup head="Folders, in order" foot={dirty ? "Not saved yet. Save is at the top right." : "One folder per line."}>
      <textarea className="pta short" aria-label={`${title} folders`} value={text} readOnly={disabled} onChange={e => setText(e.target.value)} /></ListGroup>
    <ListGroup foot="Files outside people send land here.">
      <PickerRow label="Outside uploads go to" value={inbox || ""} disabled={disabled} options={[["", "No upload folder"], ...names.map(n => [n, n] as [string, string])]} onPick={i => onSave(names, i || null)} /></ListGroup>
  </GPage>;
}
function PDefaultTerms({ text, disabled, onBack, onSave }: { text: string; disabled: boolean; onBack: () => void; onSave: (t: string) => Promise<any> }) {
  const [t, setT] = useState<string | null>(null);
  const draft = t ?? text, dirty = t !== null && t.trim() !== text;
  return <GPage title="Default terms" back="New rooms" onBack={onBack} actions={!disabled ? <NavButton text="Save" label="Save terms" disabled={!dirty} onClick={async () => { if (await onSave(draft)) setT(null); }} /> : undefined}>
    <ListGroup foot={dirty ? "Not saved yet. Save is at the top right." : "One term per line. A room can set its own. People who already accepted are not asked again; a room's Settings can ask them."}>
      <textarea className="pta" aria-label="Default confidentiality terms" value={draft} readOnly={disabled} onChange={e => setT(e.target.value)} />
      {dirty && <ListRow title="Discard changes" className="ptint" onClick={() => setT(null)} />}
    </ListGroup>
  </GPage>;
}

function PAccount({ me, reloadMe }: { me: any; reloadMe: () => void }) {
  const a = useLoad<any>(() => api.get("/account"), [], "/account");
  const { save } = useSaver();
  const [tz, setTz] = useState(false), [q, setQ] = useState(""), [allSes, setAllSes] = useState(false);
  if (a.error) return <Empty title="Your account could not be loaded">{a.error}</Empty>;
  if (!a.data) return <Skel kind="line" n={4} />;
  const cur = me.account.time_zone || BROWSER_ZONE, all = zones(), t = q.trim().toLowerCase();
  const shown = (t ? all.filter(z => `${z.label} ${z.id}`.toLowerCase().includes(t)) : all).slice(0, 200);
  const pickTz = async (z: string) => { const v = z === BROWSER_ZONE ? "" : z; if (await save("tz", () => api.patch("/me", { time_zone: v }), zoneToast(v))) { reloadMe(); setTz(false); } };
  return <>
    <ListGroup head="Name"><div className="lrow pin"><TextField label="Your name" value={a.data.name}
      onSave={n => save("name", () => api.patch("/account", { name: n }), "Your name is saved.").then(r => { if (r) { a.reload(); reloadMe(); } return r; })} /></div></ListGroup>
    <ListGroup foot="Every date and time in the app shows in your time zone. An admin changes roles in Surge team.">
      <ListRow title="Email" value={a.data.email} />
      <ListRow title="Time zone" value={city(cur)} chevron onClick={() => setTz(true)} />
      <ListRow title="Role" value={a.data.role_name || "Outside person"} />
    </ListGroup>
    <PDevices a={a.data} reload={a.reload} max={3} onAll={() => setAllSes(true)} />
    <ListGroup><ListRow title="Sign out" danger onClick={async () => { try { await api.post("/auth/signout"); } catch { /* already gone */ } forgetTabs(); location.hash = "#/"; location.reload(); }} /></ListGroup>
    {allSes && <GPage title="Signed-in devices" back="Your account" onBack={() => setAllSes(false)}>
      <PDevices a={a.data} reload={a.reload} />
    </GPage>}
    {tz && <GPage title="Time zone" back="Your account" onBack={() => setTz(false)}>
      <div className="psrch"><label className="find"><I n="search" /><input type="search" placeholder="Search time zones" aria-label="Search time zones" value={q} onChange={e => setQ(e.target.value)} /></label></div>
      <ListGroup>{shown.map(z => <ListRow key={z.id} title={z.city} sub={z.label.replace(/, [^,]*$/, "")} check={z.id === cur} onClick={() => pickTz(z.id)} />)}
        {!shown.length && <ListRow title="No time zone matches" />}</ListGroup>
    </GPage>}
  </>;
}

function PHistory() {
  const h = useLoad<any[]>(() => api.get("/settings/history"), []);
  if (h.error) return <Empty title="The history could not be loaded">{h.error}</Empty>;
  return <ListGroup foot="Other room changes are in each room's Activity.">
    {!h.data ? <div className="pskel"><Skel kind="line" n={5} /></div> : !h.data.length ? <ListRow title="No changes yet" />
      : h.data.map(x => <ListRow key={x.id} className="pwrap" title={<><b>{x.actor || "Server"}</b> {describe(x.action, { ...x.detail, room_name: x.room })}</>} sub={fmtDateTime(x.at)} />)}
  </ListGroup>;
}
