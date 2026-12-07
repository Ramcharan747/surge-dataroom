// Staff roles: named sets of permissions, and which rooms each person works in.
// The rules live in the database (db/migrations/011_roles.sql). These screens record what an Admin
// chooses and show back what a role allows. Nothing here is a security check.
import { useEffect, useMemo, useState } from "react";
import { api } from "./api";
import { Saved, TextField, useSaver } from "./Settings";
import { ActionSheet, Avatar, confirmBox, Empty, fmtDate, I, ListGroup, ListRow, MenuButton, Modal, NavButton, plural, Skel, useAct, useLoad, usePhone } from "./ui";
import { GPage, SwitchRow } from "./RoomPhone";

// ---------------------------------------------------------------- what a role can hold
export const PERM_GROUPS: { key: string; label: string; adminOnly?: boolean; perms: [string, string][] }[] = [
  { key: "rooms", label: "Rooms", perms: [["rooms.create", "Create rooms"], ["rooms.settings", "Change room settings"]] },
  { key: "files", label: "Files", perms: [["files.upload", "Upload, add versions, rename and move"], ["files.create", "Create new files"], ["files.publish", "Publish and unpublish"], ["files.delete", "Delete files"],
    ["files.redact", "Redact"], ["files.see_through", "See through redactions"], ["files.edit", "Edit in the browser"], ["files.share", "Share single files"]] },
  { key: "branches", label: "Branches", perms: [["branches.manage", "Make and change branches, and publish them"], ["branches.approve", "Approve Follow main on branches"]] },
  { key: "people", label: "People and access", perms: [["people.invite", "Invite outside people and manage groups"], ["people.access", "Change who can see what"], ["share.edit", "Give Edit when sharing"]] },
  { key: "questions", label: "Questions", perms: [["questions.answer", "Answer and assign questions"]] },
  { key: "requests", label: "Requests", perms: [["requests.manage", "Manage requests"]] },
  { key: "oversight", label: "Oversight", perms: [["oversight.activity", "See the activity log and reading time"], ["oversight.trace", "Trace a leak"]] },
  { key: "team", label: "Closing rooms, team and app", adminOnly: true, perms: [["rooms.close", "Close and reopen rooms"], ["team.manage", "Manage the team and roles"], ["app.settings", "Change app settings"]] },
];
const GRANTABLE = PERM_GROUPS.filter(g => !g.adminOnly).flatMap(g => g.perms.map(p => p[0]));
const permsOf = (role: any) => role?.id === "admin" ? [...role.perms, "rooms.close", "team.manage", "app.settings"] : role?.perms || [];
export const allows = (role: any) => role?.id === "admin" ? "Everything" : !role?.perms.length ? "Nothing" : role.perms.length === GRANTABLE.length ? "Everything in rooms" : `${role.perms.length} of ${GRANTABLE.length}`;

/** What a role allows, grouped, read only. Groups with nothing allowed are left out. */
export function RoleSummary({ role }: { role: any }) {
  const have = permsOf(role);
  const groups = PERM_GROUPS.map(g => ({ ...g, on: g.perms.filter(([k]) => have.includes(k)) })).filter(g => g.on.length);
  if (!groups.length) return <div className="mute">Sees rooms and changes nothing.</div>;
  return <div className="psum">{groups.map(g => <div key={g.key} className="psg"><span className="psl">{g.label}</span>
    {g.on.map(([k, l]) => <span key={k} className="psi"><I n="check" s />{l}</span>)}</div>)}</div>;
}

/** A searchable list of rooms with a checkbox each. */
export function RoomPicker({ rooms, chosen, onToggle, disabled }: { rooms: any[]; chosen: string[]; onToggle: (id: string, on: boolean) => void; disabled?: boolean }) {
  const [q, setQ] = useState("");
  const shown = rooms.filter(r => r.name.toLowerCase().includes(q.trim().toLowerCase()));
  return <div className="rpick appear">
    {rooms.length > 6 && <label className="find"><I n="search" /><input placeholder="Search rooms" aria-label="Search rooms" value={q} onChange={e => setQ(e.target.value)} /></label>}
    <div className="rlist" role="group" aria-label="Rooms">
      {shown.map(r => <label key={r.id} className="rli">
        <input type="checkbox" checked={chosen.includes(r.id)} disabled={disabled} onChange={e => onToggle(r.id, e.target.checked)} />
        <span className="t"><span className="ell">{r.name}</span><small>{r.kind === "investor" ? "Investor room" : "Deal room"}{r.closed_at && new Date(r.closed_at) <= new Date() ? " · closed" : ""}</small></span></label>)}
      {!shown.length && <div className="rli faint">{rooms.length ? "No room matches" : "No rooms yet"}</div>}
    </div>
  </div>;
}

// ---------------------------------------------------------------- Settings: Roles
export const RolesSection = () => usePhone() ? <PhoneRoles /> : <DeskRoles />;
function DeskRoles() {
  const r = useLoad<any>(() => api.get("/roles"), [], "/roles");
  const [open, setOpen] = useState<string | null>(null);
  const [making, setMaking] = useState<any>(null);          // { name, from } for New role and Duplicate
  const act = useAct();
  if (r.error) return <Empty title="Roles could not be loaded">{r.error}</Empty>;
  if (!r.data) return <Skel kind="line" n={5} />;
  const { roles, can_edit } = r.data;
  const role = roles.find((x: any) => x.id === open);
  const startCopy = (from: any) => {
    const names = new Set(roles.map((x: any) => x.name.toLowerCase()));
    let name = `${from.name} copy`, k = 2;
    while (names.has(name.toLowerCase())) name = `${from.name} copy ${k++}`;
    setMaking({ name, from: from.id });
  };
  const create = async () => {
    const from = roles.find((x: any) => x.id === making.from);
    const made = await act(() => api.post("/roles", { name: making.name.trim(), perms: from?.perms || [] }), `${making.name.trim()} created. Nobody holds it yet.`);
    if (made) { setMaking(null); await r.reload(); setOpen(made.id); }
  };
  return <>
    {role ? <RoleEditor key={role.id} role={role} canEdit={can_edit} onBack={() => setOpen(null)} onCopy={() => startCopy(role)}
        onChanged={r.reload} onDeleted={() => { setOpen(null); r.reload(); }} />
      : <div className="appear">
        <div className="set-head"><h2>Roles</h2><span className="grow" />{can_edit && <button className="btn dark" onClick={() => startCopy(roles.find((x: any) => x.id === "member") || roles[0])}><I n="plus" />New role</button>}</div>
        <div className="set-scroll"><table className="set-tbl rows">
          <thead><tr><th>Role</th><th>Allows</th><th>People</th><th /></tr></thead>
          <tbody>{roles.map((x: any) => <tr key={x.id} className="pr" tabIndex={0} onClick={() => setOpen(x.id)} onKeyDown={e => { if (e.key === "Enter") setOpen(x.id); }}>
            <td><b style={{ fontWeight: 500 }}>{x.name}</b>{x.builtin && <span className="sub">Built-in</span>}</td>
            <td className="mute">{allows(x)}</td>
            <td className="mute num">{x.people}</td>
            <td><I n="chev" s /></td></tr>)}</tbody>
        </table></div>
      </div>}
    {making && <Modal title={making.from && roles.some((x: any) => x.id === making.from) && open ? "Duplicate role" : "New role"} onClose={() => setMaking(null)} footer={<><span className="grow" />
      <button className="btn" onClick={() => setMaking(null)}>Cancel</button>
      <button className="btn dark" disabled={!making.name.trim()} onClick={create}>Create role</button></>}>
      <label className="fld"><span>Name</span><input className="inp" autoFocus maxLength={60} value={making.name}
        onChange={e => setMaking({ ...making, name: e.target.value })} onKeyDown={e => { if (e.key === "Enter" && making.name.trim()) create(); }} /></label>
      <label className="fld"><span>Start with the permissions of</span><select className="inp" value={making.from} onChange={e => setMaking({ ...making, from: e.target.value })}>
        {roles.filter((x: any) => x.id !== "admin").map((x: any) => <option key={x.id} value={x.id}>{x.name}</option>)}</select></label>
    </Modal>}
  </>;
}

function RoleEditor({ role, canEdit, onBack, onCopy, onChanged, onDeleted }:
  { role: any; canEdit: boolean; onBack: () => void; onCopy: () => void; onChanged: () => void; onDeleted: () => void }) {
  const locked = role.builtin || !canEdit;
  const [draft, setDraft] = useState<string[] | null>(null);
  const [del, setDel] = useState(false);
  const { save, saved } = useSaver();
  const act = useAct();
  const have = draft ?? permsOf(role);
  const dirty = draft !== null && [...draft].sort().join() !== [...role.perms].sort().join();
  const flip = (k: string, on: boolean) => setDraft(d => { const cur = d ?? role.perms; return on ? [...cur, k] : cur.filter((x: string) => x !== k); });
  const saveAll = async () => { if (await save("perms", () => api.patch(`/roles/${role.id}`, { perms: draft }),
    role.people ? `${role.name} saved. It applies to ${role.people} ${role.people === 1 ? "person" : "people"} straight away.` : `${role.name} saved.`)) { setDraft(null); onChanged(); } };
  return <div className="appear">
    <button className="link back" onClick={onBack}><I n="chev" s />Roles</button>
    <div className="set-head" style={{ marginTop: 8 }}><h2>{role.name}</h2>{role.builtin && <span className="lockp" title="Built-in roles cannot be changed. Duplicate one to make your own."><I n="lock" s />Built-in</span>}
      <span className="grow" />
      {canEdit && <button className="btn" onClick={onCopy}><I n="copy" />Duplicate</button>}
      {canEdit && !role.builtin && <span title={role.people ? `Give the ${role.people} ${role.people === 1 ? "person" : "people"} holding it another role first` : undefined}>
        <button className="btn danger" disabled={role.people > 0} onClick={() => setDel(true)}><I n="trash" />Delete</button></span>}</div>
    <p className="lead">{role.people ? `${role.people} ${role.people === 1 ? "person holds" : "people hold"} this role.` : "Nobody holds this role."}</p>
    {!role.builtin && canEdit && <div className="srow">
      <div className="sl"><b>Name</b></div>
      <div className="sc"><TextField label="Role name" value={role.name} onSave={v => save("name", () => api.patch(`/roles/${role.id}`, { name: v }), `Renamed to ${v}.`).then(x => { if (x) onChanged(); return x; })} />
        <Saved on={saved === "name"} /></div></div>}
    {PERM_GROUPS.map(g => <div key={g.key} className="pgrp">
      <h3 className="set-sub">{g.label}{g.adminOnly && <span className="lbl">Admin only</span>}</h3>
      {g.perms.map(([k, l]) => <label key={k} className={"perm " + (locked || g.adminOnly ? "off" : "")}
        title={g.adminOnly ? "Only the Admin role has this" : role.builtin ? "Built-in roles cannot be changed" : undefined}>
        <input type="checkbox" checked={have.includes(k)} disabled={locked || g.adminOnly} onChange={e => flip(k, e.target.checked)} /><span>{l}</span></label>)}
    </div>)}
    {!locked && <div className={"set-bar " + (dirty ? "on" : "")} aria-hidden={!dirty}>
      <button className="btn dark" disabled={!dirty} onClick={saveAll}>Save changes</button>
      <button className="btn ghost" disabled={!dirty} onClick={() => setDraft(null)}>Discard</button>
      {role.people > 0 && <span className="faint" style={{ fontSize: 12 }}>Applies to {role.people} {role.people === 1 ? "person" : "people"} at once</span>}
      <Saved on={saved === "perms"} /></div>}
    {del && <Modal title={`Delete ${role.name}?`} onClose={() => setDel(false)} footer={<><span className="grow" />
      <button className="btn" onClick={() => setDel(false)}>Cancel</button>
      <button className="btn danger" onClick={async () => { setDel(false); if (await act(() => api.del(`/roles/${role.id}`), `${role.name} deleted.`)) onDeleted(); }}>Delete role</button></>}>
      <p style={{ margin: 0 }}>Nobody holds it. The change history keeps a record of it.</p>
    </Modal>}
  </div>;
}

// ---------------------------------------------------------------- a room's People tab: who on the Surge team works here
export function RoomTeam({ roomId }: { roomId: string }) {
  const t = useLoad<any>(() => api.get(`/rooms/${roomId}/team`), [roomId], `/rooms/${roomId}/team`);
  const act = useAct();
  if (!t.data) return null;
  const { people, can_edit, others = [] } = t.data;
  const add = async (p: any) => { if (await act(() => api.put(`/rooms/${roomId}/team/${p.id}`), `${p.name} can now work in this room.`)) t.reload(); };
  const remove = async (p: any) => { if (await act(() => api.del(`/rooms/${roomId}/team/${p.id}`), `${p.name} no longer sees this room.`)) t.reload(); };
  return <div className="gsec">
    <div className="gsech"><b>Surge team</b><span className="mute">{people.length} {people.length === 1 ? "person" : "people"}</span><span className="grow" />
      {can_edit && <MenuButton className="btn sm" label="Add a teammate to this room" items={others.length
        ? others.map((p: any) => ({ label: p.name, hint: p.role_name, fn: () => add(p) }))
        : [{ label: "Everyone on the team already works here", fn: () => {} }]}><I n="userplus" />Add teammate</MenuButton>}</div>
    <div className="card"><table className="dt"><thead><tr><th>Person</th><th>Role</th><th>Rooms</th><th style={{ width: 44 }} /></tr></thead><tbody>
      {people.map((p: any) => <tr key={p.id}>
        <td><span className="who"><Avatar name={p.name} org="Surge" /><span className="t"><span style={{ fontWeight: 500 }}>{p.name}</span><small>{p.email}</small></span></span></td>
        <td>{p.role_name}</td>
        <td className="mute">{p.all_rooms ? "All rooms" : `Added ${fmtDate(p.added_at)}`}</td>
        <td>{can_edit && !p.all_rooms && <button className="btn sm ic ghost" title={`Take ${p.name} off this room`} aria-label={`Take ${p.name} off this room`} onClick={() => remove(p)}><I n="x" /></button>}</td>
      </tr>)}
    </tbody></table></div>
  </div>;
}

/** The Surge team of a room on a phone: one section like a firm's, a row per person with their role.
 *  Tap someone added to this room only to take them off it; Add teammate lists the rest of the team. */
export function PhoneRoomTeam({ roomId }: { roomId: string }) {
  const t = useLoad<any>(() => api.get(`/rooms/${roomId}/team`), [roomId], `/rooms/${roomId}/team`);
  const act = useAct();
  const [sheet, setSheet] = useState<any>(null);
  if (!t.data) return null;
  const { people, can_edit, others = [] } = t.data;
  const add = async (p: any) => { if (await act(() => api.put(`/rooms/${roomId}/team/${p.id}`), `${p.name} can now work in this room.`)) t.reload(); };
  const remove = async (p: any) => { if (await act(() => api.del(`/rooms/${roomId}/team/${p.id}`), `${p.name} no longer sees this room.`)) t.reload(); };
  return <section className="pps">
    <div className="ppsh st"><span className="t"><b>Surge team</b><small>{plural(people.length, "person", "people")} · Surge sees every folder</small></span></div>
    {people.map((p: any) => { const tap = can_edit && !p.all_rooms, inner = <><Avatar name={p.name} org="Surge" /><span className="t"><b>{p.name}</b><small>{p.email}</small></span><span className="pst">{p.role_name}</span></>;
      return tap ? <button key={p.id} className="prow ppr" onClick={() => setSheet(p)}>{inner}</button> : <div key={p.id} className="prow ppr">{inner}</div>; })}
    {can_edit && <button className="prow ppr padd" onClick={() => setSheet("add")}><span className="pai"><I n="userplus" /></span><span className="t"><b className="tint">Add teammate</b></span></button>}
    {sheet === "add" && <ActionSheet title="Add a teammate to this room" onClose={() => setSheet(null)}
      items={others.length ? others.map((p: any) => ({ label: p.name, sub: p.role_name, icon: "userplus", fn: () => add(p) })) : [{ note: "Everyone on the team already works here." }]} />}
    {sheet && sheet !== "add" && <ActionSheet title={sheet.name} onClose={() => setSheet(null)}
      items={[{ label: "Take off this room", icon: "x", danger: true, fn: () => remove(sheet) }]} />}
  </section>;
}

/** The rooms someone works in, for the person panel in Settings. Saves on each change. */
export function RoomAccess({ person, rooms, canEdit, onSave }: { person: any; rooms: any[] | undefined; canEdit: boolean; onSave: (body: any, msg: string) => Promise<any> }) {
  const [mode, setMode] = useState<"all" | "some">(person.all_rooms ? "all" : "some");
  useEffect(() => { setMode(person.all_rooms ? "all" : "some"); }, [person.id, person.all_rooms]);
  const chosen: string[] = useMemo(() => person.room_ids || [], [person.room_ids]);
  const [warn, setWarn] = useState("");
  if (person.role === "admin") return <div className="mute">All rooms. Admins always have every room.</div>;
  if (!canEdit) return <div>{person.all_rooms ? "All rooms" : `${person.rooms} ${person.rooms === 1 ? "room" : "rooms"}`}</div>;
  const toggle = async (id: string, on: boolean) => {
    const next = on ? [...chosen, id] : chosen.filter(x => x !== id);
    if (!next.length) { setWarn("Keep at least one room, or give them all rooms."); return; }
    setWarn("");
    const name = rooms?.find(r => r.id === id)?.name || "the room";
    await onSave({ all_rooms: false, rooms: next }, on ? `${person.name} can now work in ${name}.` : `${person.name} no longer sees ${name}.`);
  };
  return <>
    <div className="seg wide" role="radiogroup" aria-label="Rooms they can work in">
      <button role="radio" aria-checked={mode === "all"} className={mode === "all" ? "on" : ""} onClick={async () => {
        if (mode === "all") return; setWarn("");
        if (person.all_rooms) { setMode("all"); return; }
        if (await onSave({ all_rooms: true }, `${person.name} now has every room.`)) setMode("all");
      }}>All rooms</button>
      <button role="radio" aria-checked={mode === "some"} className={mode === "some" ? "on" : ""} onClick={() => setMode("some")}>Only these rooms</button>
    </div>
    {mode === "some" && <>
      <div className="faint" style={{ fontSize: 12, marginTop: 8 }}>{person.all_rooms ? "Pick their first room to switch them over." : `${chosen.length} of ${rooms?.length ?? 0} rooms`}</div>
      <RoomPicker rooms={rooms || []} chosen={person.all_rooms ? [] : chosen} onToggle={toggle} />
      {warn && <div className="bad" role="alert">{warn}</div>}
    </>}
  </>;
}

// ---------------------------------------------------------------- Roles and room access on a phone (stopgap, 14 Nov 2026)
/** What a role allows, as rows: each permission group with what it holds, in grey. */
export function RoleRows({ role }: { role: any }) {
  const have = permsOf(role);
  const groups = PERM_GROUPS.map(g => ({ ...g, on: g.perms.filter(([k]) => have.includes(k)) })).filter(g => g.on.length);
  if (!groups.length) return <ListRow title="Sees rooms and changes nothing" />;
  return <>{groups.map(g => <ListRow key={g.key} title={g.label} sub={g.on.map(([, l]) => l).join(", ")} className="pwrap" />)}</>;
}

function PhoneRoles() {
  const r = useLoad<any>(() => api.get("/roles"), [], "/roles");
  const [open, setOpen] = useState<string | null>(null);
  const [making, setMaking] = useState<any>(null);
  const act = useAct();
  if (r.error) return <Empty title="Roles could not be loaded">{r.error}</Empty>;
  if (!r.data) return <Skel kind="line" n={5} />;
  const { roles, can_edit } = r.data;
  const role = roles.find((x: any) => x.id === open);
  const startCopy = (from: any) => {
    const names = new Set(roles.map((x: any) => x.name.toLowerCase()));
    let name = `${from.name} copy`, k = 2;
    while (names.has(name.toLowerCase())) name = `${from.name} copy ${k++}`;
    setMaking({ name, from: from.id });
  };
  const create = async () => {
    const from = roles.find((x: any) => x.id === making.from);
    const made = await act(() => api.post("/roles", { name: making.name.trim(), perms: from?.perms || [] }), `${making.name.trim()} created. Nobody holds it yet.`);
    if (made) { setMaking(null); await r.reload(); setOpen(made.id); }
  };
  return <>
    <ListGroup foot="A role is what someone on the Surge team may do. Which rooms they work in is set per person in Surge team.">
      {roles.map((x: any) => <ListRow key={x.id} icon={x.builtin ? "lock" : "key"} title={x.name} sub={[x.builtin && "Built-in", allows(x)].filter(Boolean).join(" · ")} value={String(x.people)} chevron onClick={() => setOpen(x.id)} />)}
    </ListGroup>
    {can_edit && <ListGroup><ListRow icon="plus" title="New role" className="ptint" onClick={() => startCopy(roles.find((x: any) => x.id === "member") || roles[0])} /></ListGroup>}
    {role && <PhoneRoleEditor key={role.id} role={role} canEdit={can_edit} onBack={() => setOpen(null)} onCopy={() => startCopy(role)}
      onChanged={r.reload} onDeleted={() => { setOpen(null); r.reload(); }} />}
    {making && <Modal title={open ? "Duplicate role" : "New role"} onClose={() => setMaking(null)} footer={<><span className="grow" />
      <button className="btn" onClick={() => setMaking(null)}>Cancel</button>
      <button className="btn dark" disabled={!making.name.trim()} onClick={create}>Create role</button></>}>
      <label className="fld"><span>Name</span><input className="inp" maxLength={60} value={making.name}
        onChange={e => setMaking({ ...making, name: e.target.value })} onKeyDown={e => { if (e.key === "Enter" && making.name.trim()) create(); }} /></label>
      <label className="fld"><span>Start with the permissions of</span><select className="inp" value={making.from} onChange={e => setMaking({ ...making, from: e.target.value })}>
        {roles.filter((x: any) => x.id !== "admin").map((x: any) => <option key={x.id} value={x.id}>{x.name}</option>)}</select></label>
    </Modal>}
  </>;
}

function PhoneRoleEditor({ role, canEdit, onBack, onCopy, onChanged, onDeleted }:
  { role: any; canEdit: boolean; onBack: () => void; onCopy: () => void; onChanged: () => void; onDeleted: () => void }) {
  const locked = role.builtin || !canEdit;
  const [draft, setDraft] = useState<string[] | null>(null);
  const { save } = useSaver();
  const act = useAct();
  const have = draft ?? permsOf(role);
  const dirty = draft !== null && [...draft].sort().join() !== [...role.perms].sort().join();
  const flip = (k: string, on: boolean) => { setDraft(d => { const cur = d ?? role.perms; return on ? [...cur, k] : cur.filter((x: string) => x !== k); }); return true; };
  const saveAll = async () => { if (await save("perms", () => api.patch(`/roles/${role.id}`, { perms: draft }),
    role.people ? `${role.name} saved. It applies to ${plural(role.people, "person", "people")} straight away.` : `${role.name} saved.`)) { setDraft(null); onChanged(); } };
  const del = async () => { if (await confirmBox({ title: `Delete ${role.name}?`, message: "Nobody holds it. The change history keeps a record of it.", ok: "Delete", danger: true }))
    if (await act(() => api.del(`/roles/${role.id}`), `${role.name} deleted.`)) onDeleted(); };
  const menu = canEdit ? [{ label: "Duplicate", icon: "copy", fn: onCopy },
    ...(!role.builtin ? [role.people > 0 ? { label: "Delete", icon: "trash", off: true, sub: `Give the ${plural(role.people, "person", "people")} holding it another role first`, fn: () => {} }
      : { label: "Delete role", icon: "trash", danger: true, fn: del }] : [])] : [];
  return <GPage title={role.name} back="Roles" onBack={onBack} actions={<>
    {!locked && <NavButton text="Save" label="Save changes" disabled={!dirty} onClick={saveAll} />}
    {menu.length > 0 && <MenuButton className="nb" label="Role actions" sheetTitle={role.name} items={menu as any}><I n="more" /></MenuButton>}</>}>
    <ListGroup foot={role.builtin ? "Built-in roles cannot be changed. Duplicate one to make your own." : role.people ? `${plural(role.people, "person holds", "people hold")} this role. A change applies to them at once.` : "Nobody holds this role."}>
      {!role.builtin && canEdit ? <div className="lrow pin"><TextField label="Role name" value={role.name} onSave={v => save("name", () => api.patch(`/roles/${role.id}`, { name: v }), `Renamed to ${v}.`).then(x => { if (x) onChanged(); return x; })} /></div>
        : <ListRow title="Name" value={role.name} />}
      {dirty && <ListRow title="Discard changes" className="ptint" onClick={() => setDraft(null)} />}
    </ListGroup>
    {PERM_GROUPS.map(g => <ListGroup key={g.key} head={g.adminOnly ? `${g.label}, Admin only` : g.label}>
      {g.perms.map(([k, l]) => <SwitchRow key={k} title={l} on={have.includes(k)} disabled={locked || g.adminOnly} onChange={v => flip(k, v)} />)}
    </ListGroup>)}
  </GPage>;
}

/** The rooms someone works in, as rows with a checkmark (phone). Saves on each change. */
export function PhoneRoomAccess({ person, rooms, canEdit, onSave }: { person: any; rooms: any[] | undefined; canEdit: boolean; onSave: (body: any, msg: string) => Promise<any> }) {
  const [mode, setMode] = useState<"all" | "some">(person.all_rooms ? "all" : "some");
  useEffect(() => { setMode(person.all_rooms ? "all" : "some"); }, [person.id, person.all_rooms]);
  const chosen: string[] = person.room_ids || [];
  const [warn, setWarn] = useState("");
  if (person.role === "admin") return <ListGroup head="Rooms they can work in" foot="Admins always have every room."><ListRow title="All rooms" /></ListGroup>;
  if (!canEdit) return <ListGroup head="Rooms they can work in"><ListRow title={person.all_rooms ? "All rooms" : plural(person.rooms, "room")} /></ListGroup>;
  const toggle = async (id: string) => {
    const on = person.all_rooms || !chosen.includes(id), base = person.all_rooms ? [] : chosen;
    const next = on ? [...base, id] : base.filter(x => x !== id);
    if (!next.length) { setWarn("Keep at least one room, or give them all rooms."); return; }
    setWarn("");
    const name = rooms?.find(r => r.id === id)?.name || "the room";
    await onSave({ all_rooms: false, rooms: next }, on ? `${person.name} can now work in ${name}.` : `${person.name} no longer sees ${name}.`);
  };
  return <>
    <ListGroup head="Rooms they can work in">
      <ListRow title="All rooms" check={mode === "all"} onClick={async () => { if (mode === "all") return; setWarn(""); if (person.all_rooms) { setMode("all"); return; }
        if (await onSave({ all_rooms: true }, `${person.name} now has every room.`)) setMode("all"); }} />
      <ListRow title="Only these rooms" check={mode === "some"} onClick={() => setMode("some")} />
    </ListGroup>
    {mode === "some" && <ListGroup head={person.all_rooms ? "Pick their first room" : `${chosen.length} of ${rooms?.length ?? 0} rooms`} foot={warn || undefined}>
      {(rooms || []).map(r => <ListRow key={r.id} title={r.name} sub={r.kind === "investor" ? "Investor room" : "Deal room"} check={!person.all_rooms && chosen.includes(r.id)} onClick={() => toggle(r.id)} />)}
    </ListGroup>}
  </>;
}
