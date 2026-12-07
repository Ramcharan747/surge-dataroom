import { useState } from "react";
import { api } from "./api";
import { Nav, NumberField, Row, Saved, Seg, TextField, useSaver } from "./Settings";
import { confirmBox, Empty, fmtDate, I, ListGroup, ListRow, Modal, NavButton, PickerRow, plural, Skel, useAct, useLoad, usePhone } from "./ui";
import { DateRow, FieldRow, GPage, NumInput, SwitchRow } from "./RoomPhone";
import { AlertBoxes } from "./Folders";
import { go } from "./App";
import { groupSees } from "./People";

const SECTIONS: [string, string, string][] = [
  ["general", "General", "edit"], ["email", "Email me", "mail"], ["terms", "Confidentiality terms", "lock"], ["groups", "Groups", "users"],
  ["questions", "Questions", "msg"], ["requests", "Requests", "list"], ["versions", "Versions", "compare"], ["close", "Close room", "x"],
];

type RSP = { roomId: string; room: any; onChanged: () => void };
/** A room's own settings. Staff only; the server refuses everyone else. */
export const RoomSettings = (p: RSP) => usePhone() ? <PhoneRoomSettings {...p} /> : <DeskRoomSettings {...p} />;
function DeskRoomSettings({ roomId, room, onChanged }: RSP) {
  const s = useLoad<any>(() => api.get(`/rooms/${roomId}/settings`), [roomId], `/rooms/${roomId}/settings`);
  const [on, setOn] = useState("general");
  const { save, saved } = useSaver();
  if (s.error) return <div className="pagew"><Empty title="Settings could not be loaded">{s.error}</Empty></div>;
  if (!s.data) return <div className="pagew"><Skel kind="line" n={8} /></div>;
  const r = s.data.room;
  const patch = (key: string, body: any, msg: string) =>
    save(key, () => api.patch(`/rooms/${roomId}`, body), msg).then(x => { if (x) { s.reload(); onChanged(); } return x; });
  const props = { d: s.data, r, patch, saved, save, reload: () => { s.reload(); onChanged(); }, roomId };
  return <div className="setw"><div className="set">
    <Nav items={SECTIONS} on={on} pick={setOn} />
    <div className="set-body"><div className="set-col">
      {on === "general" ? <General {...props} /> : on === "email" ? <><h2>Email me when someone outside Surge</h2><div className="setal"><AlertBoxes room={room} folderId={null} reload={onChanged} /></div></> : on === "terms" ? <Terms {...props} /> : on === "groups" ? <Groups {...props} />
        : on === "questions" ? <Questions {...props} /> : on === "requests" ? <Requests {...props} /> : on === "versions" ? <Versions {...props} /> : <Close {...props} />}
    </div></div>
  </div></div>;
}

type P = { d: any; r: any; patch: (key: string, body: any, msg: string) => Promise<any>; saved: string | null; save: any; reload: () => void; roomId: string };

const NoEdit = ({ what }: { what: string }) => <div className="note set-note">Your role cannot change {what}.</div>;

function General({ d, r, patch, saved }: P) {
  const off = !r.can_edit;
  return <>
    <h2>General</h2>
    {off && <NoEdit what="room settings" />}
    <Row label="Name" help="Shown to outside people on invitations.">
      <TextField label="Room name" disabled={off} value={r.name} onSave={v => patch("name", { name: v }, `Renamed to ${v}.`)} /><Saved on={saved === "name"} /></Row>
    <Row label="Type">
      <Seg label="Room type" disabled={off} value={r.kind} options={[["deal", "Deal"], ["investor", "Investor"], ["portfolio", "Portfolio company"]]} onPick={v => patch("kind", { kind: v }, `This is now ${v === "deal" ? "a deal room" : v === "investor" ? "an investor room" : "a portfolio company room"}.`)} />
      <Saved on={saved === "kind"} /></Row>
    <Row label="Stage" help="Does not change access.">
      <select className="inp" aria-label="Stage" disabled={off} value={r.stage || ""} onChange={e => patch("stage", { stage: e.target.value }, `Stage set to ${e.target.value}.`)}>
        {!r.stage && <option value="">No stage</option>}{d.stages.map((x: string) => <option key={x}>{x}</option>)}</select>
      <Saved on={saved === "stage"} /></Row>
    <Row label="Portal deal ID" help="Events go to this portal deal. Nothing is read back.">
      <TextField label="Portal deal ID" disabled={off} allowEmpty placeholder="Not linked" value={r.portal_deal_id || ""}
        onSave={v => patch("portal", { portal_deal_id: v || null }, v ? `Linked to ${v}.` : "Unlinked from the portal.")} />
      <Saved on={saved === "portal"} /></Row>
    <Row label="Access length for new groups" help={`How long a new group in this room gets unless you pick another length. The app default is ${d.default_access_days} days.`}>
      <Seg label="Access length for new groups" disabled={off} value={r.default_access_days === null ? "app" : "own"}
        options={[["app", `App default, ${d.default_access_days} days`], ["own", "This room's own"]]}
        onPick={v => patch("days", { default_access_days: v === "app" ? null : d.default_access_days }, v === "app" ? "This room now uses the app default." : "Set this room's own length below.")} />
      {r.default_access_days !== null && <NumberField label="Days for new groups in this room" disabled={off} value={r.default_access_days} min={1} max={730} unit="days"
        onSave={n => patch("days", { default_access_days: n }, `New groups in this room now get ${n} days.`)} />}
      <Saved on={saved === "days"} /></Row>
  </>;
}

function Terms({ d, r, patch, saved, save, reload, roomId }: P) {
  const own = r.terms !== null;
  const [text, setText] = useState<string | null>(null);
  const [ask, setAsk] = useState(false);
  const draft = text ?? (r.terms || d.default_terms), dirty = text !== null && text.trim() !== (r.terms || "");
  const accepted = d.groups.filter((g: any) => g.requires_terms).reduce((n: number, g: any) => n + Number(g.accepted), 0);
  const off = !r.can_edit;
  return <>
    <h2>Confidentiality terms</h2>
    <p className="lead">Accepted by outside people before they open anything.</p>
    {off && <NoEdit what="room settings" />}
    <Row label="Text for this room">
      <Seg label="Which terms" disabled={off} value={own ? "own" : "default"} options={[["default", "Default terms"], ["own", "This room's own"]]}
        onPick={v => v === "default" ? patch("terms", { terms: null }, "This room now uses the default terms.").then(() => setText(null)) : setText(d.default_terms)} />
      <Saved on={saved === "terms"} /></Row>
    <Row full label={own || text !== null ? "This room's terms" : "Default terms (read only here)"} help="One term per line.">
      <textarea className="set-ta" aria-label="Terms for this room" value={draft} readOnly={off || (!own && text === null)} onChange={e => setText(e.target.value)} />
      {!off && (own || text !== null) && <div className="set-acts">
        <button className="btn dark" disabled={!dirty} onClick={async () => { if (await patch("terms", { terms: draft }, "This room's terms are saved. New acceptances are of this text.")) setText(null); }}>Save terms</button>
        {text !== null && <button className="btn ghost" onClick={() => setText(null)}>Discard changes</button>}
        {dirty && <span className="faint" style={{ fontSize: 12 }}>Not saved yet</span>}
      </div>}
    </Row>
    <Row label="Ask everyone to accept again" help={accepted
      ? `${accepted} ${accepted === 1 ? "person has" : "people have"} accepted the terms in this room. After a change you can ask them to accept the current text; until they do, they cannot open anything.`
      : "Nobody has accepted the terms in this room yet."}>
      <button className="btn" disabled={!accepted || off} onClick={() => setAsk(true)}>Ask {accepted || ""} to accept again</button><Saved on={saved === "again"} /></Row>
    {ask && <Modal title="Ask everyone to accept again?" onClose={() => setAsk(false)} footer={<><span className="grow" />
      <button className="btn" onClick={() => setAsk(false)}>Cancel</button>
      <button className="btn dark" onClick={async () => { setAsk(false); if (await save("again", () => api.post(`/rooms/${roomId}/terms/ask-again`), "Done. Each person sees the terms again the next time they come in.")) reload(); }}>Ask {accepted} to accept again</button></>}>
      <p style={{ margin: 0 }}>{accepted} {accepted === 1 ? "person loses" : "people lose"} access to this room straight away, including anyone reading now, until they accept the current text on their Home page. No email is sent; tell them yourself if they need to know now.</p>
    </Modal>}
  </>;
}

function Groups({ d, r, saved, save, reload }: P) {
  const change = (g: any, key: string, body: any, msg: string) => save(`${g.id}:${key}`, () => api.patch(`/groups/${g.id}`, body), msg).then((x: any) => { if (x) reload(); return x; });
  const own = d.groups.reduce((n: number, g: any) => n + Number(g.own_dates), 0);
  const names = !r.can_groups, dates = !r.can_dates;
  return <>
    <h2>Groups</h2>
    {names && dates && <NoEdit what="groups" />}
    {!d.groups.length ? <Empty title="No groups yet">Create one when you invite people.</Empty> :
      <div className="set-scroll"><table className="set-tbl">
        <thead><tr><th>Group</th><th>Access ends</th><th>Must accept terms</th><th>People</th></tr></thead>
        <tbody>{d.groups.map((g: any) => <tr key={g.id}>
          <td style={{ width: "34%" }}><TextField label={`Name of ${g.name}`} disabled={names} value={g.name} onSave={v => change(g, "name", { name: v }, `Renamed to ${v}.`)} />
            <Saved on={saved === `${g.id}:name`} /></td>
          <td><input type="date" className="inp" disabled={dates} title={dates ? "Your role cannot change who can see what" : undefined} aria-label={`Access end for ${g.name}`} value={g.access_ends_on || ""}
            onChange={e => e.target.value && change(g, "ends", { access_ends_on: e.target.value }, `${g.name}: access ends at the end of ${fmtDate(e.target.value + "T12:00:00")}, Dallas time.`)} />
            <span className="sub">{new Date(g.access_ends_at) < new Date() ? "Ended" : `Ends ${fmtDate(g.access_ends_on + "T12:00:00")}, Dallas time`}</span><Saved on={saved === `${g.id}:ends`} /></td>
          <td><Seg label={`${g.name} must accept terms`} disabled={names} value={g.requires_terms} options={[[true, "Yes"], [false, "No"]]}
            onPick={v => change(g, "terms", { requires_terms: v }, v ? `${g.name} must accept the terms. People who have not yet cannot open anything until they do.` : `${g.name} no longer has to accept terms.`)} />
            <Saved on={saved === `${g.id}:terms`} /></td>
          <td className="mute">{g.people}<span className="sub">{g.accepted} accepted</span></td>
        </tr>)}</tbody>
      </table></div>}
    <div className="note set-note">A date in the past ends the group's access at once. Access ends at midnight Dallas time on the date you pick.
      {own > 0 && ` ${own} ${own === 1 ? "person has" : "people have"} their own end date from an extension in People; changing the group's date does not change theirs.`}</div>
  </>;
}

function Questions({ r, patch, saved }: P) {
  return <>
    <h2>Questions</h2>
    {!r.can_edit && <NoEdit what="room settings" />}
    <Row label="Outside people can ask questions" help="Only groups allowed to comment and ask, set on the Access tab. When off, earlier questions stay readable.">
      <Seg label="Outside people can ask questions" disabled={!r.can_edit} value={r.qa_enabled} options={[[true, "On"], [false, "Off"]]}
        onPick={v => patch("qa", { qa_enabled: v }, v ? "Outside people can ask questions again." : "Questions are off. Outside people can only read what is there.")} />
      <Saved on={saved === "qa"} /></Row>
    <Row label="Who sees a question"><span className="set-ro">The person who asked it, Surge, and their firm when their group is allowed</span></Row>
  </>;
}

function Requests({ r, patch, saved }: P) {
  return <>
    <h2>Requests</h2>
    {!r.can_edit && <NoEdit what="room settings" />}
    <Row label="Outside people can add requests" help="To their own firm's list. New requests start Open with no owner. Off by default.">
      <Seg label="Outside people can add requests" disabled={!r.can_edit} value={!!r.outside_requests} options={[[true, "On"], [false, "Off"]]}
        onPick={v => patch("requests", { outside_requests: v }, v ? "Outside people can add requests to their firm's list." : "Only Surge adds requests now. Existing requests stay.")} />
      <Saved on={saved === "requests"} /></Row>
    <Row label="Who sees a list"><span className="set-ro">Everyone at the bidder's firm in this room, and Surge. Never another bidder</span></Row>
  </>;
}

function Versions({ r, patch, saved }: P) {
  return <>
    <h2>Versions</h2>
    {!r.can_edit && <NoEdit what="room settings" />}
    <Row label="Outside people can compare versions" help="Only versions of a file they could open: the current one, and earlier ones they opened while those were current. Pages are marked to them as in the viewer, and each comparison is in Activity.">
      <Seg label="Outside people can compare versions" disabled={!r.can_edit} value={r.outside_compare} options={[[false, "Off"], [true, "On"]]}
        onPick={v => patch("compare", { outside_compare: v }, v ? "Outside people can now compare versions they could open." : "Only Surge can compare versions now.")} />
      <Saved on={saved === "compare"} /></Row>
    <Row label="Surge"><span className="set-ro">Anyone on the Surge team who works in this room can compare any two versions</span></Row>
  </>;
}

function Close({ d, r, patch, saved }: P) {
  const [confirm, setConfirm] = useState(false);
  const [on, setOn] = useState("");
  const scheduled = !r.is_closed && r.closed_at;
  return <>
    <h2>Close room</h2>
    <p className="lead">Ends access for every outside person at once. Surge keeps everything and can reopen.</p>
    <Row label="Status" help={r.is_closed ? `Closed since ${fmtDate(r.closed_at)}. Outside people cannot see the room or their invitations to it.`
      : scheduled ? `Open until the end of ${fmtDate(r.close_on + "T12:00:00")}, Dallas time. Then it closes by itself.` : d.outside_people ? `Open. ${d.outside_people} outside ${d.outside_people === 1 ? "person has" : "people have"} access.` : "Open. Nobody outside Surge has entered yet."}>
      <span className="set-ro">{r.is_closed ? "Closed" : scheduled ? "Closes on a date" : "Open"}</span><Saved on={saved === "close"} /></Row>
    {!r.can_close ? <Row label="Change"><span className="set-ro mute">Only an Admin can close or reopen a room</span></Row>
      : r.is_closed ? <Row label="Reopen">
      <button className="btn" onClick={() => patch("close", { closed: false }, `${r.name} is open again.`)}><I n="play" />Reopen room</button></Row>
      : <>
        <Row label="Close now">
          <button className="btn danger" onClick={() => setConfirm(true)}><I n="lock" />Close room now</button></Row>
        <Row label="Close on a date" help="At midnight Dallas time.">
          <span className="unit"><input type="date" className="inp" style={{ width: 170 }} aria-label="Close on" value={on || r.close_on || ""} onChange={e => setOn(e.target.value)} />
            <button className="btn" disabled={!on || on === r.close_on} onClick={async () => { if (await patch("close", { close_on: on }, `${r.name} closes at the end of ${fmtDate(on + "T12:00:00")}.`)) setOn(""); }}>Set date</button></span>
          {scheduled && <button className="link" style={{ fontSize: 13 }} onClick={() => patch("close", { closed: false }, "The closing date is cancelled. The room stays open.")}>Cancel the closing date</button>}
        </Row>
      </>}
    {confirm && <Modal title={`Close ${r.name}?`} onClose={() => setConfirm(false)} footer={<><span className="grow" />
      <button className="btn" onClick={() => setConfirm(false)}>Cancel</button>
      <button className="btn dark" onClick={async () => { setConfirm(false); await patch("close", { closed: true }, `${r.name} is closed. Nobody outside Surge can open it.`); }}>Close room</button></>}>
      <p style={{ margin: 0 }}>{d.outside_people ? `${d.outside_people} outside ${d.outside_people === 1 ? "person loses" : "people lose"} access at once, including anyone reading right now.` : "Nobody outside Surge has entered this room yet."} Open invitations to it disappear too. Nothing is deleted, and you can reopen the room.</p>
    </Modal>}
  </>;
}

// ---------------------------------------------------------------- room Settings on a phone (stopgap, 14 Nov 2026)
// The iOS Settings app (Ram: "keep it like how the settings app of phone works"): one list of sections,
// each its own pushed page of inset rows: switches, choices with a checkmark, dates as a row, fields in rows.
function PhoneRoomSettings({ roomId, room, onChanged }: RSP) {
  const s = useLoad<any>(() => api.get(`/rooms/${roomId}/settings`), [roomId], `/rooms/${roomId}/settings`);
  const [on, setOn] = useState<string | null>(null);
  const { save, saved } = useSaver();
  if (s.error) return <div className="pagew"><Empty title="Settings could not be loaded">{s.error}</Empty></div>;
  if (!s.data) return <div className="pagew"><Skel kind="line" n={8} /></div>;
  const d = s.data, r = d.room;
  const patch = (key: string, body: any, msg: string) =>
    save(key, () => api.patch(`/rooms/${roomId}`, body), msg).then(x => { if (x) { s.reload(); onChanged(); } return x; });
  const props: P & { room: any; onBack: () => void } = { d, r, patch, saved, save, reload: () => { s.reload(); onChanged(); }, roomId, room, onBack: () => setOn(null) };
  const al = (room.alerts || []).find((a: any) => !a.folder_id), alerts = al ? ["on_open", "on_download", "on_upload"].filter(k => al[k]).length : 0;
  const scheduled = !r.is_closed && r.closed_at;
  const value: Record<string, string> = {
    general: KIND_NAME[r.kind] || "Deal room",
    email: alerts ? plural(alerts, "alert") : "Off", terms: r.terms !== null ? "Own text" : "Default", groups: String(d.groups.length),
    questions: r.qa_enabled ? "On" : "Off", requests: r.outside_requests ? "On" : "Off", versions: r.outside_compare ? "On" : "Off",
    close: r.is_closed ? "Closed" : scheduled ? `Closes ${fmtDate(r.close_on + "T12:00:00")}` : "Open",
  };
  const row = (k: string) => { const x = SECTIONS.find(y => y[0] === k)!; return <ListRow key={k} icon={x[2]} title={x[1]} value={value[k]} chevron onClick={() => setOn(k)} />; };
  return <>
    <ListGroup>{["general", "email", "terms"].map(row)}</ListGroup>
    <ListGroup>{row("groups")}</ListGroup>
    <ListGroup>{["questions", "requests", "versions"].map(row)}</ListGroup>
    <ListGroup foot="Only an Admin can close or reopen a room.">{row("close")}</ListGroup>
    {on === "general" && <PGeneral {...props} />}
    {on === "email" && <PEmail {...props} />}
    {on === "terms" && <PTerms {...props} />}
    {on === "groups" && <PGroups {...props} />}
    {on === "questions" && <POnOff {...props} title="Questions" field="qa_enabled" label="Outside people can ask questions"
      help="Only groups allowed to comment and ask, set in Access. When off, earlier questions stay readable."
      say={v => v ? "Outside people can ask questions again." : "Questions are off. Outside people can only read what is there."}
      info={["Who sees a question", "The person who asked it, Surge, and their firm when their group is allowed."]} />}
    {on === "requests" && <POnOff {...props} title="Requests" field="outside_requests" label="Outside people can add requests"
      help="To their own firm's list. New requests start Open with no owner. Off by default."
      say={v => v ? "Outside people can add requests to their firm's list." : "Only Surge adds requests now. Existing requests stay."}
      info={["Who sees a list", "Everyone at the bidder's firm in this room, and Surge. Never another bidder."]} />}
    {on === "versions" && <POnOff {...props} title="Versions" field="outside_compare" label="Outside people can compare versions"
      help="Only versions of a file they could open. Pages are marked to them as in the viewer, and each comparison is in Activity."
      say={v => v ? "Outside people can now compare versions they could open." : "Only Surge can compare versions now."}
      info={["Surge", "Anyone on the Surge team who works in this room can compare any two versions."]} />}
    {on === "close" && <PClose {...props} />}
  </>;
}
type PP = P & { room: any; onBack: () => void };
const cantEdit = "Your role cannot change room settings.";

const KIND_NAME: Record<string, string> = { deal: "Deal room", investor: "Investor room", portfolio: "Portfolio company" };
const KIND_ROWS: [string, string, string, string][] = [["deal", "building", "Deal", "Selling or buying a company"], ["investor", "users", "Investor", "Reports to your investors"], ["portfolio", "activity", "Portfolio company", "Reports both ways, each month"]];

function PGeneral({ d, r, patch, onBack }: PP) {
  const off = !r.can_edit, own = r.default_access_days !== null;
  const [sub, setSub] = useState<null | "type" | "stage" | "days">(null);
  const back = () => setSub(null);
  return <GPage title="General" back="Room settings" onBack={onBack}>
    <ListGroup head="Name" foot={off ? cantEdit : "Shown to outside people on invitations."}>
      <div className="lrow pin"><TextField label="Room name" disabled={off} value={r.name} onSave={v => patch("name", { name: v }, `Renamed to ${v}.`)} /></div></ListGroup>
    <ListGroup foot="Stage does not change access.">
      <ListRow title="Type" value={KIND_ROWS.find(k => k[0] === r.kind)?.[2] || "Deal"} chevron onClick={() => setSub("type")} />
      <ListRow title="Stage" value={r.stage || "None"} chevron onClick={() => setSub("stage")} />
    </ListGroup>
    <ListGroup foot="Events go to this portal deal. Nothing is read back.">
      <FieldRow label="Portal deal ID" className="pin"><TextField label="Portal deal ID" disabled={off} allowEmpty placeholder="Not linked" value={r.portal_deal_id || ""}
        onSave={v => patch("portal", { portal_deal_id: v || null }, v ? `Linked to ${v}.` : "Unlinked from the portal.")} /></FieldRow></ListGroup>
    <ListGroup foot="How long a new group in this room gets unless you pick another length when you invite.">
      <ListRow title="New groups get" value={own ? `${r.default_access_days} days` : `App default, ${d.default_access_days} days`} chevron onClick={() => setSub("days")} />
    </ListGroup>
    {sub === "type" && <GPage title="Type" back="General" onBack={back}>
      <ListGroup foot={off ? cantEdit : undefined}>{KIND_ROWS.map(([k, icon, label, line]) => <ListRow key={k} lead={<span className="ktile"><I n={icon} /></span>} title={label} sub={line}
        check={r.kind === k} disabled={off} className="pkind" onClick={() => { if (r.kind !== k) patch("kind", { kind: k }, `This is now ${k === "deal" ? "a deal room" : k === "investor" ? "an investor room" : "a portfolio company room"}.`); }} />)}</ListGroup>
    </GPage>}
    {sub === "stage" && <GPage title="Stage" back="General" onBack={back}>
      <ListGroup foot={off ? cantEdit : "Stage does not change access."}>{d.stages.map((x: string) => <ListRow key={x} title={x} check={r.stage === x} disabled={off}
        onClick={() => { if (r.stage !== x) patch("stage", { stage: x }, `Stage set to ${x}.`); }} />)}</ListGroup>
    </GPage>}
    {sub === "days" && <GPage title="New groups get" back="General" onBack={back}>
      <ListGroup foot="How long a new group in this room gets unless you pick another length when you invite.">
        <ListRow title={`App default, ${d.default_access_days} days`} check={!own} disabled={off} onClick={() => { if (own) patch("days", { default_access_days: null }, "This room now uses the app default."); }} />
        <ListRow title="This room's own" check={own} disabled={off} onClick={() => { if (!own) patch("days", { default_access_days: d.default_access_days }, "Set this room's own length below."); }} />
        {own && <FieldRow label="Days"><NumInput label="Days for new groups in this room" disabled={off} value={r.default_access_days} min={1} max={730} unit="days"
          onSave={n => patch("days", { default_access_days: n }, `New groups in this room now get ${n} days.`)} /></FieldRow>}
      </ListGroup>
    </GPage>}
  </GPage>;
}

function PEmail({ room, roomId, reload, onBack }: PP) {
  const act = useAct();
  const cur = (room.alerts || []).find((a: any) => !a.folder_id) || { on_open: false, on_download: false, on_upload: false };
  const flip = async (k: string, v: boolean) => {
    const next = { on_open: !!cur.on_open, on_download: !!cur.on_download, on_upload: !!cur.on_upload, [k]: v };
    const x = await act(() => api.put("/alerts", { room_id: roomId, folder_id: null, ...next }));
    if (x) reload();
    return x;
  };
  return <GPage title="Email me" back="Room settings" onBack={onBack}>
    <ListGroup head="Email me when someone outside Surge" foot="For the whole room. A folder can have its own alerts in its details in Files.">
      {([["on_open", "Opens a file"], ["on_download", "Downloads"], ["on_upload", "Uploads"]] as const).map(([k, l]) =>
        <SwitchRow key={k} title={l} on={!!cur[k]} onChange={v => flip(k, v)} />)}
    </ListGroup>
  </GPage>;
}

function PTerms({ d, r, patch, save, reload, roomId, onBack }: PP) {
  const own = r.terms !== null, off = !r.can_edit;
  const [text, setText] = useState<string | null>(null);
  const draft = text ?? (r.terms || d.default_terms), dirty = text !== null && text.trim() !== (r.terms || "");
  const editing = !off && (own || text !== null);
  const accepted = d.groups.filter((g: any) => g.requires_terms).reduce((n: number, g: any) => n + Number(g.accepted), 0);
  const saveText = async () => { if (await patch("terms", { terms: draft }, "This room's terms are saved. New acceptances are of this text.")) setText(null); };
  const again = async () => {
    if (await confirmBox({ title: "Ask everyone to accept again?", message: `${plural(accepted, "person loses", "people lose")} access to this room straight away, including anyone reading now, until they accept the current text on their Home page. No email is sent.`, ok: `Ask ${accepted}` }))
      if (await save("again", () => api.post(`/rooms/${roomId}/terms/ask-again`), "Done. Each person sees the terms again the next time they come in.")) reload();
  };
  return <GPage title="Confidentiality terms" back="Room settings" onBack={onBack} actions={editing ? <NavButton text="Save" label="Save terms" disabled={!dirty} onClick={saveText} /> : undefined}>
    <ListGroup head="Text for this room" foot={off ? cantEdit : "Accepted by outside people before they open anything."}>
      <ListRow title="Default terms" check={!own && text === null} disabled={off} onClick={() => { if (own) patch("terms", { terms: null }, "This room now uses the default terms.").then(() => setText(null)); else setText(null); }} />
      <ListRow title="This room's own" check={own || text !== null} disabled={off} onClick={() => { if (!own && text === null) setText(d.default_terms); }} />
    </ListGroup>
    <ListGroup head={own || text !== null ? "This room's terms" : "Default terms"} foot={editing ? (dirty ? "Not saved yet. Save is at the top right." : "One term per line.") : "Set in app Settings, New rooms."}>
      {editing ? <textarea className="pta" aria-label="Terms for this room" value={draft} onChange={e => setText(e.target.value)} />
        : String(draft || "").split("\n").map(l => l.trim()).filter(Boolean).map((l, k) => <ListRow key={k} title={l} className="pwrap ptl" />)}
      {text !== null && <ListRow title="Discard changes" onClick={() => setText(null)} className="ptint" />}
    </ListGroup>
    <ListGroup foot={accepted ? `${plural(accepted, "person has", "people have")} accepted the terms in this room. Until they accept again, they cannot open anything.` : "Nobody has accepted the terms in this room yet."}>
      <ListRow title={accepted ? `Ask ${accepted} to accept again` : "Ask everyone to accept again"} disabled={!accepted || off} onClick={again} className="ptint" />
    </ListGroup>
  </GPage>;
}

function PGroups({ d, r, save, reload, onBack, room, roomId }: PP) {
  const [gid, setGid] = useState<string | null>(null);
  const g = d.groups.find((x: any) => x.id === gid);
  const change = (x: any, key: string, body: any, msg: string) => save(`${x.id}:${key}`, () => api.patch(`/groups/${x.id}`, body), msg).then((y: any) => { if (y) reload(); return y; });
  const own = d.groups.reduce((n: number, x: any) => n + Number(x.own_dates), 0);
  const names = !r.can_groups, dates = !r.can_dates;
  const ended = (x: any) => new Date(x.access_ends_at) < new Date();
  return <GPage title="Groups" back="Room settings" onBack={onBack}>
    {!d.groups.length ? <div className="pempty"><b>No groups yet</b>Create one when you invite people.</div>
      : <ListGroup foot={names && dates ? "Your role cannot change groups." : `New groups get the app default of ${d.default_access_days} days. Create a group when you invite people.`}>{d.groups.map((x: any) =>
        <ListRow key={x.id} title={x.name} sub={`${ended(x) ? "Access ended" : "Access ends"} ${fmtDate(x.access_ends_on + "T12:00:00")} · ${x.requires_terms ? "Must accept terms" : "No terms"}`} chevron onClick={() => setGid(x.id)} />)}</ListGroup>}
    {g && <GPage title={g.name} back="Groups" onBack={() => setGid(null)}>
      <ListGroup head="Name"><div className="lrow pin"><TextField label={`Name of ${g.name}`} disabled={names} value={g.name} onSave={v => change(g, "name", { name: v }, `Renamed to ${v}.`)} /></div></ListGroup>
      <ListGroup foot={`At midnight Dallas time on that day, everyone in the group loses access. Terms are asked for at their next visit.${own > 0 ? ` ${plural(own, "person has", "people have")} their own end date from an extension in People; changing the group's date does not change theirs.` : ""}`}>
        <DateRow label="Access ends" sub={ended(g) ? "Ended" : undefined} disabled={dates} aria={`Access end for ${g.name}`} value={g.access_ends_on || ""}
          onPick={v => change(g, "ends", { access_ends_on: v }, `${g.name}: access ends at the end of ${fmtDate(v + "T12:00:00")}, Dallas time.`)} />
        <SwitchRow title="Must accept terms" on={!!g.requires_terms} disabled={names}
          onChange={v => change(g, "terms", { requires_terms: v }, v ? `${g.name} must accept the terms. People who have not yet cannot open anything until they do.` : `${g.name} no longer has to accept terms.`)} />
      </ListGroup>
      <ListGroup>
        <ListRow title="People" value={String(g.people)} sub={`${g.accepted} accepted the terms`} />
        <ListRow title="What they see" value={groupLine(room, g.id)} chevron onClick={() => go(`room/${roomId}/access`)} />
      </ListGroup>
    </GPage>}
  </GPage>;
}

const groupLine = (room: any, gid: string) => { const x = groupSees(room, gid); return x.folders.length ? `${plural(x.files.length, "file")} in ${plural(x.folders.length, "folder")}` : "Nothing yet"; };

function POnOff({ r, patch, onBack, title, field, label, help, say, info }: PP & { title: string; field: string; label: string; help: string; say: (v: boolean) => string; info: [string, string] }) {
  return <GPage title={title} back="Room settings" onBack={onBack}>
    <ListGroup foot={!r.can_edit ? cantEdit : help}><SwitchRow title={label} on={!!r[field]} disabled={!r.can_edit} onChange={v => patch(field, { [field]: v }, say(v))} /></ListGroup>
    <ListGroup><ListRow title={info[0]} sub={info[1]} className="pwrap" /></ListGroup>
  </GPage>;
}

function PClose({ d, r, patch, onBack }: PP) {
  const [on, setOn] = useState("");
  const scheduled = !r.is_closed && r.closed_at;
  const closeNow = async () => {
    if (await confirmBox({ title: `Close ${r.name}?`, message: `${d.outside_people ? `${plural(d.outside_people, "outside person loses", "outside people lose")} access at once, including anyone reading right now.` : "Nobody outside Surge has entered this room yet."} Open invitations to it disappear too. Nothing is deleted, and you can reopen the room.`, ok: "Close room", danger: true }))
      await patch("close", { closed: true }, `${r.name} is closed. Nobody outside Surge can open it.`);
  };
  return <GPage title="Close room" back="Room settings" onBack={onBack}>
    <ListGroup foot={r.is_closed ? `Outside people cannot see the room or their invitations to it.` : scheduled ? `Open until the end of ${fmtDate(r.close_on + "T12:00:00")}, Dallas time. Then it closes by itself.`
      : d.outside_people ? `${plural(d.outside_people, "outside person has", "outside people have")} access.` : "Nobody outside Surge has entered yet."}>
      <ListRow title="Status" value={r.is_closed ? `Closed since ${fmtDate(r.closed_at)}` : scheduled ? "Closes on a date" : "Open"} /></ListGroup>
    {!r.can_close ? <ListGroup foot="Only an Admin can close or reopen a room."><ListRow title="Close or reopen" value="Admin only" /></ListGroup>
      : r.is_closed ? <ListGroup><ListRow icon="play" title="Reopen room" onClick={() => patch("close", { closed: false }, `${r.name} is open again.`)} /></ListGroup>
      : <>
        <ListGroup foot="Ends access for every outside person at once. Surge keeps everything and can reopen."><ListRow title="Close room now" danger onClick={closeNow} /></ListGroup>
        <ListGroup head="Close on a date" foot="At midnight Dallas time.">
          <FieldRow label="Date"><input type="date" className="pdate" aria-label="Close on" value={on || r.close_on || ""} onChange={e => setOn(e.target.value)} /></FieldRow>
          {on && on !== r.close_on && <ListRow title="Set this date" className="ptint" onClick={async () => { if (await patch("close", { close_on: on }, `${r.name} closes at the end of ${fmtDate(on + "T12:00:00")}.`)) setOn(""); }} />}
          {scheduled && <ListRow title="Cancel the closing date" className="ptint" onClick={() => patch("close", { closed: false }, "The closing date is cancelled. The room stays open.")} />}
        </ListGroup>
      </>}
  </GPage>;
}
