import { useRef, useState } from "react";
import { api } from "./api";
import { Doc, go } from "./App";
import { HomeStrips, PageSearch } from "./Search";
import { RoomsIndex } from "./Rooms";
import { daysLeft, Empty, fmtDate, I, KINDS, ListGroup, ListRow, may, Modal, Sheet, Skel, useAct, usePhone } from "./ui";
import { PhoneHome, PhoneRooms } from "./Phone";

// The terms come with the invitation: the room's own text, or the default set in Settings. One term per line.
const KIND_LIST: [string, string, string, string][] = [["deal", "folder", "Deal", "Selling or buying a company"], ["investor", "users", "Investor", "Reports to your investors"],
  ["portfolio", "building", "Portfolio company", "Reports both ways, each month"]];
const PHONE_KIND_ICON: Record<string, string> = { deal: "building", investor: "users", portfolio: "activity" };   // the phone New room sheet (Figma, 14 Nov)
const terms = (text?: string) => (text || "").split("\n").map(t => t.trim()).filter(Boolean);

export function Home({ me, rooms, reload, openDoc, epoch }: { me: any; rooms: any[] | null; reload: () => void; openDoc: (d: Doc) => void; epoch?: number }) {
  const staff = me.account.is_staff, act = useAct(), phone = usePhone();
  const [creating, setCreating] = useState(false);
  const [inv, setInv] = useState<any>(null);
  const [agree, setAgree] = useState(false);
  const [name, setName] = useState(""), [kind, setKind] = useState("deal");
  const nameRef = useRef<HTMLInputElement>(null);
  const create = async () => {
    if (!name.trim()) return;
    const r = await act(() => api.post("/rooms", { name: name.trim(), kind }), `${name.trim()} created. Nobody outside Surge can see it yet.`);
    if (r) { setCreating(false); setName(""); reload(); go(`room/${r.id}`); }
  };
  const accept = async () => {
    if (!agree) return;
    if (await act(() => api.post(`/groups/${inv.group_id}/accept-terms`))) { setInv(null); setAgree(false); reload(); }
  };
  // Phone: an iOS form sheet like Calendar's New Event (Ram, 14 Nov): Cancel, title, Create; the name in a
  // row; the kinds as rows with a checkmark; what the room starts with as the group's footer.
  const startsWith = (me.config?.[`${kind}_folders`] || []) as string[];
  const newRoom = creating && phone ? <Sheet title="New room" className="pnew" dirty={!!name.trim()} onClose={() => setCreating(false)}
      primary={{ label: "Create", disabled: !name.trim(), onClick: async () => { await create(); return false; } }}>
      <ListGroup><div className="lrow pin"><input ref={nameRef} autoFocus enterKeyHint="go" placeholder="Room name" aria-label="Room name" value={name} onChange={e => setName(e.target.value)}
        onKeyDown={e => { if (e.key === "Enter" && name.trim()) { e.preventDefault(); create(); } }} />
        {name && <button type="button" className="pclr" aria-label="Clear room name" onMouseDown={e => e.preventDefault()} onClick={() => { setName(""); nameRef.current?.focus(); }}><I n="x" /></button>}</div></ListGroup>
      <ListGroup head="Type" foot={startsWith.length ? `Starts with these folders: ${startsWith.join(", ")}.` : "Starts with no folders."}>
        {KIND_LIST.map(([k, , label, line]) => <ListRow key={k} lead={<span className="ktile"><I n={PHONE_KIND_ICON[k]} /></span>} title={label} sub={line} check={kind === k} onClick={() => setKind(k)} className="pkind" />)}
      </ListGroup>
    </Sheet>
    : creating && <Modal title="New room" onClose={() => setCreating(false)} footer={<><span className="grow" />
      <button className="btn" onClick={() => setCreating(false)}>Cancel</button><button className="btn dark" onClick={create}>Create room</button></>}>
      <label className="fld"><span>Name</span><input className="inp" autoFocus placeholder="Project Cedar" value={name} onChange={e => setName(e.target.value)} onKeyDown={e => { if (e.key === "Enter") create(); }} /></label>
      <div className="fld"><span>Kind</span>
        <div className="kinds" role="radiogroup" aria-label="Kind" onKeyDown={e => { const i = KIND_LIST.findIndex(k => k[0] === kind);
          if (e.key === "ArrowRight" || e.key === "ArrowDown") { e.preventDefault(); setKind(KIND_LIST[(i + 1) % 3][0]); }
          if (e.key === "ArrowLeft" || e.key === "ArrowUp") { e.preventDefault(); setKind(KIND_LIST[(i + 2) % 3][0]); } }}>
          {KIND_LIST.map(([k, icon, name, line]) => <button key={k} role="radio" aria-checked={kind === k} tabIndex={kind === k ? 0 : -1} className={"kcard" + (kind === k ? " on" : "")}
            ref={el => { if (el && kind === k && el.parentElement?.contains(document.activeElement)) el.focus(); }} onClick={() => setKind(k)}>
            <span className="ktile"><I n={icon} /></span><b>{name}</b><small>{line}</small></button>)}</div>
        <div className="kstart">Starts with: {(me.config?.[`${kind}_folders`] || []).join(", ") || "no folders"}</div></div>
    </Modal>;
  const termsModal = inv && <Modal title={`Before you enter ${inv.room_name}`} onClose={() => setInv(null)} footer={<>
      <label style={{ display: "flex", gap: 8, alignItems: "center" }} className="grow"><input type="checkbox" checked={agree} onChange={e => setAgree(e.target.checked)} style={{ accentColor: "var(--accent)" }} />
        I accept these terms on behalf of {me.account.org}</label>
      <button className="btn" onClick={() => setInv(null)}>Not now</button><button className="btn dark" onClick={accept} style={{ opacity: agree ? 1 : .5 }}>Accept and enter</button></>}>
      <div className="mute" style={{ marginBottom: 10 }}>You are entering as {me.account.name}, {me.account.email}. Access ends in {daysLeft(inv.access_ends_at)} days, on {fmtDate(inv.access_ends_at)}.</div>
      <ol className="terms">{terms(inv.terms).map((t, k) => <li key={k}>{t}</li>)}</ol>
    </Modal>;
  if (phone) return <>{staff ? <PhoneRooms rooms={rooms} openDoc={openDoc} epoch={epoch} onNew={may(me.account.perms, "rooms.create") ? () => { setName(""); setKind("deal"); setCreating(true); } : undefined} />
    : <PhoneHome me={me} rooms={rooms} openDoc={openDoc} epoch={epoch} onTerms={i => { setInv(i); setAgree(false); }} />}{newRoom}{termsModal}</>;
  if (staff) return <><RoomsIndex rooms={rooms} search={<PageSearch openDoc={openDoc} />} top={<HomeStrips openDoc={openDoc} epoch={epoch} />} onNew={may(me.account.perms, "rooms.create") ? () => setCreating(true) : undefined} />{newRoom}</>;
  return <div className="pagew narrow"><div>
    <div className="pstop"><PageSearch openDoc={openDoc} /></div>
    <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
      <h1 className="title">{staff ? "Rooms" : `Welcome, ${me.account.name.split(" ")[0]}`}</h1>
      <span className="grow" />{staff && <button className="btn dark" onClick={() => setCreating(true)}><I n="plus" />New room</button>}
    </div>
    <div className="mute" style={{ marginBottom: 18 }}>{staff ? "Each room holds one deal's or one investor group's documents." : `You are signed in as ${me.account.email}, ${me.account.org}.`}</div>

    {me.invitations.map((i: any) => <div key={i.group_id} className="note" style={{ display: "flex", gap: 12, alignItems: "center", marginBottom: 12 }}>
      <I n="lock" /><span className="grow"><b>You have been invited to {i.room_name}.</b><br />
        Access runs until {fmtDate(i.access_ends_at)}. Read and accept the confidentiality terms to enter.</span>
      <button className="btn dark" onClick={() => { setInv(i); setAgree(false); }}>Review terms</button></div>)}

    {rooms === null ? <div className="card"><div className="pad"><Skel kind="card" n={3} /></div></div> : rooms.length === 0 && !me.invitations.length ?
      <div className="card"><Empty title={staff ? "No rooms yet" : "Nothing is open to you yet"}>{staff ? "Create the first room to start adding documents." : "When Surge gives you access to a room it appears here."}</Empty></div> :
      <div className="hgrid">{rooms.map(r => <button key={r.id} className="cont" onClick={() => go(`room/${r.id}`)}>
        <span className="th"><I n="folder" /></span>
        <span className="grow"><b className="ell">{r.name}</b><span className="mute">{KINDS[r.kind] || "Deal room"} · {r.files} {r.files === 1 ? "file" : "files"}</span></span>
        <I n="chev" /></button>)}</div>}
    <div className="hstripo"><HomeStrips openDoc={openDoc} epoch={epoch} /></div>

    {newRoom}
    {termsModal}
  </div></div>;
}
