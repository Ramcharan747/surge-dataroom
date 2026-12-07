import { DragEvent, useRef, useState } from "react";
import { GPage } from "./RoomPhone";
import { api } from "./api";
import { MidName, Empty, I, ListGroup, ListRow, PickerRow, useAct, useLoad, usePhone } from "./ui";

const sentence = (t?: string | null) => t ? t[0].toUpperCase() + t.slice(1) + (/[.!?]$/.test(t) ? "" : ".") : "";

export function Trace({ rooms }: { rooms: any[] }) {
  // "all": every room this person may trace in, so nobody needs to know where a leak came from (13 Nov, Ram)
  const [roomId, setRoomId] = useState("all");
  const [fileId, setFileId] = useState("find");
  const [busy, setBusy] = useState(false), [over, setOver] = useState(false);
  const [res, setRes] = useState<any>(null), [shot, setShot] = useState("");
  const all = roomId === "all";
  const rid0 = all ? rooms[0]?.id : roomId;   // the room list may not have arrived yet: wait for it instead of asking for /rooms/undefined
  const room = useLoad<any>(() => rid0 ? api.get(`/rooms/${rid0}`) : Promise.resolve(null), [rid0]);
  const pick = useRef<HTMLInputElement>(null), act = useAct(), phone = usePhone();
  const files = all ? [] : (room.data?.files || []).filter((f: any) => f.pages && ["published", "unpublished"].includes(f.status));
  // "find": the picture is read once in the server's document service; its words are matched to the
  // room's pages and its numbers to its spreadsheets, so no file need be picked. Offered only when that
  // service says it can read pictures (room.number_reader).
  const anyOk = !!room.data?.number_reader;
  const fid = fileId === "find" && anyOk ? "find" : files.some((f: any) => f.id === fileId) ? fileId : files[0]?.id;
  const roomRow = (r: any) => all && r.room ? <><dt>Room</dt><dd className="ell">{r.room.name}</dd></> : null;
  const sheetWhere = (r: any) => r.file && r.sheet ? <>{roomRow(r)}<dt>File</dt><dd><MidName name={r.file.name} /></dd><dt>Sheet</dt><dd className="ell">{r.sheet}</dd>
    {r.cells && <><dt>Cells</dt><dd>{r.cells}</dd></>}
    <dt>Found by</dt><dd>{r.how === "numbers" ? `${r.numbers} numbers in the picture matched this sheet` : "Lining the picture up with the sheet"}</dd></> : null;
  const pageWhere = (r: any) => <>{roomRow(r)}{r.file && <><dt>File</dt><dd><MidName name={r.file.name} /></dd></>}{r.page && <><dt>Page</dt><dd>{r.page}</dd></>}
    {r.words > 0 && <><dt>Found by</dt><dd>{r.words} words in the picture sit where this page has them</dd></>}</>;
  async function run(f?: File) {
    if (!f || !fid) return;
    setBusy(true); setRes(null); setShot(URL.createObjectURL(f));
    setRes(await act(() => api.upload(fid === "find" ? (all ? "/trace/find" : `/rooms/${roomId}/trace/find`) : `/files/${fid}/trace`, "image", f)));
    setBusy(false);
  }
  const drop = (e: DragEvent) => { e.preventDefault(); setOver(false); run(e.dataTransfer.files[0]); };
  if (!rooms.length) return <div className="pagew"><Empty title="No rooms yet">Tracing works on documents in a room.</Empty></div>;
  if (phone) return <PhoneTrace {...{ rooms, roomId, setRoomId, fid, setFileId, files, anyOk, all, busy, res, setRes, shot, run }} />;
  return <div className="trace">
    <div className="trl">
      <h1 className="title" style={{ marginBottom: 4 }}>Trace a leak</h1>
      <div className="lead">Upload a leaked screenshot or crop to see whose copy it came from.</div>
      <div className="trc">
        <label>Room<select className="inp" value={roomId} onChange={e => { setRoomId(e.target.value); setRes(null); }}>{anyOk || all ? <option value="all">All rooms</option> : null}{rooms.map(r => <option key={r.id} value={r.id}>{r.name}</option>)}</select></label>
        <label>Document<select className="inp" value={fid || ""} onChange={e => { setFileId(e.target.value); setRes(null); }} style={{ minWidth: 260 }}>
          {anyOk && <option value="find">Find it from the picture</option>}
          {files.map((f: any) => <option key={f.id} value={f.id}>{f.name}</option>)}{!files.length && !anyOk && <option value="">No documents in this room</option>}</select></label>
      </div>
      <div className={"drop " + (over ? "over" : "")} onDragOver={e => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)} onDrop={drop}>
        <I n="upload" /><div style={{ margin: "8px 0", fontWeight: 600, color: "var(--ink)" }}>Drop the leaked image here</div>
        <div>PNG or JPEG, up to 30 MB.</div>
        <button className="btn" style={{ marginTop: 12 }} onClick={() => pick.current?.click()} disabled={!fid}>Choose an image</button>
        <input ref={pick} type="file" accept="image/*" hidden onChange={e => { run(e.target.files?.[0]); e.target.value = ""; }} />
      </div>
      {shot && <img src={shot} alt="The image being traced" style={{ maxWidth: "100%", maxHeight: 360, marginTop: 14, border: "1px solid var(--line)", borderRadius: 8 }} />}
    </div>
    <div className="trr">
      {busy && <div className="res"><span className="spin" /> Reading. This takes up to {fid === "find" ? "a minute" : "half a minute"}.</div>}
      {!busy && !res && <div className="res"><h3><I n="scan" />Result</h3><div className="mute">Nothing traced yet.</div></div>}
      {res && (res.found ? <div className="res"><h3><I n="shield" />Result</h3>
        <div className="verdict"><span className="av" style={{ width: 40, height: 40, fontSize: 14 }}>{res.person.name.split(" ").map((w: string) => w[0]).slice(0, 2).join("")}</span>
          <div className="grow"><b>{res.person.name}</b><span className="mute">{res.person.org}</span></div><span className="pill b">Confirmed</span></div>
        <dl className="kv"><dt>Email</dt><dd className="ell">{res.person.email}</dd><dt>View code</dt><dd className="mono">{res.code.slice(0, 4)}-{res.code.slice(4)}</dd>
          {res.method === "sheet" ? sheetWhere(res) : pageWhere(res)}
          {res.version && res.latest_version && res.version !== res.latest_version && <><dt>Version</dt><dd>{res.version} of {res.latest_version}</dd></>}
          <dt>Read from</dt><dd>{res.method === "sheet" ? "Where the text sits in each cell" : res.method === "dot code" ? "The dot code (small, pixel-exact piece)" : "The robust layer (survives JPEG, resizing)"}</dd></dl>
        <div className="faint" style={{ fontSize: 12, marginTop: 10 }}>{res.method === "sheet" ? "The match is far past what chance allows (under one in a billion), so this is not a guess." : "The code's check bits matched, so this is not a guess."} To cut this person off, pause them on the room's People tab.</div></div>
        : <div className="res"><h3><I n="alert" />No match</h3><div className="mute">{res.unassigned_copy ? "The code belongs to a spare copy that was never given to anyone."
          : res.reason === "neither layer could be read" ? "The page was found, but no code could be read from this image." : sentence(res.reason) || "The image could not be matched to this document."}</div>
          {res.file && (res.sheet || res.page) && <dl className="kv" style={{ marginTop: 12 }}>{res.sheet ? sheetWhere(res) : pageWhere(res)}</dl>}
          <div className="faint" style={{ fontSize: 12, marginTop: 10 }}>{fid === "find"
            ? (res.file ? "Nobody is named unless the code is read or the match is far past chance. Check who opened this file under its Reading activity."
              : "Pick the document instead if you know it. A small piece, or one with few words or numbers, often cannot be matched.")
            : "Check the document is right. A piece under about 8 cm saved as JPEG often cannot be read. Then see who opened that page under the file's Reading activity."}</div></div>)}
      <div className="res"><h3>What this can and cannot catch</h3><table className="lim" style={{ width: "100%", borderCollapse: "collapse" }}><tbody>
        <tr><th>Kind of leak</th><th>Outcome</th></tr>
        <tr><td>Screenshot of the window or the page, any screen or zoom</td><td className="y">Named</td></tr>
        <tr><td>Piece of a screenshot, 13 cm or larger, PNG or JPEG</td><td className="y">Named</td></tr>
        <tr><td>Piece about 8 cm, saved as PNG</td><td className="y">Named</td></tr>
        <tr><td>Piece about 8 cm, saved as JPEG</td><td className="mute">Read on a Mac, not on Windows</td></tr>
        <tr><td>Piece about 5 cm</td><td className="mute">Usually as PNG, rarely as JPEG</td></tr>
        <tr><td>Spreadsheet: a screen, or a piece about 10 cm wide, PNG or JPEG</td><td className="y">Named</td></tr>
        <tr><td>Spreadsheet: a piece under about 8 cm</td><td className="mute">Usually not named</td></tr>
        {anyOk && <><tr><td>Spreadsheet, file not picked: a piece about 10 cm wide at 50% to 100% zoom</td><td className="y">File, sheet and person found</td></tr>
        <tr><td>Spreadsheet, file not picked: zoomed to 150% or more</td><td className="mute">File found, person usually not named</td></tr></>}
        <tr><td>Phone photo of the screen</td><td className="mute">Not tested on a real photo</td></tr>
        <tr><td>Retyped, or redrawn by an AI tool</td><td className="mute">Not provable</td></tr></tbody></table></div>
    </div>
  </div>;
}

// Phone stopgap, 14 Nov 2026: one column of inset lists. Where to look, one big Choose an image, the
// picture, the result as rows, and the limits as a list (kind of leak, then its outcome under it).
const LIMITS: [string, string, boolean][] = [
  ["Screenshot of the window or the page, any screen or zoom", "Named", true],
  ["Piece of a screenshot, 13 cm or larger, PNG or JPEG", "Named", true],
  ["Piece about 8 cm, saved as PNG", "Named", true],
  ["Piece about 8 cm, saved as JPEG", "Read on a Mac, not on Windows", false],
  ["Piece about 5 cm", "Usually as PNG, rarely as JPEG", false],
  ["Spreadsheet: a screen, or a piece about 10 cm wide, PNG or JPEG", "Named", true],
  ["Spreadsheet: a piece under about 8 cm", "Usually not named", false],
];
const LIMITS_FIND: [string, string, boolean][] = [
  ["Spreadsheet, file not picked: a piece about 10 cm wide at 50% to 100% zoom", "File, sheet and person found", true],
  ["Spreadsheet, file not picked: zoomed to 150% or more", "File found, person usually not named", false],
];
const LIMITS_END: [string, string, boolean][] = [
  ["Phone photo of the screen", "Not tested on a real photo", false],
  ["Retyped, or redrawn by an AI tool", "Not provable", false],
];

function PhoneTrace({ rooms, roomId, setRoomId, fid, setFileId, files, anyOk, all, busy, res, setRes, shot, run }: any) {
  const pick = useRef<HTMLInputElement>(null);
  const [pic, setPic] = useState<File | null>(null), [limits, setLimits] = useState(false);
  const mb = (n: number) => n >= 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1e3))} KB`;
  const where = res && (res.page ? `page ${res.page}` : res.sheet ? `sheet ${res.sheet}` : "");
  return <div className="ptrace">
    <p className="ptlead">Find whose copy a picture came from</p>
    <ListGroup>
      <PickerRow label="Room" value={roomId} sheetTitle="Room" onPick={v => { setRoomId(v); setRes(null); }}
        options={[...(anyOk || all ? [["all", "All rooms"] as [string, string]] : []), ...rooms.map((r: any) => [r.id, r.name] as [string, string])]} />
      <PickerRow label="Document" value={fid || ""} sheetTitle="Document" disabled={!files.length && !anyOk} onPick={v => { setFileId(v); setRes(null); }}
        options={[...(anyOk ? [["find", "Find it from the picture"] as [string, string]] : []), ...files.map((f: any) => [f.id, f.name] as [string, string]),
          ...(!files.length && !anyOk ? [["", "No documents in this room"] as [string, string]] : [])]} />
    </ListGroup>
    <ListGroup foot={pic ? undefined : "PNG or JPEG, up to 30 MB."}>
      {pic ? <div className="lrow ptpic"><span className="ptth">{shot ? <img src={shot} alt="" /> : <I n="upload" />}</span>
          <span className="lrt"><span className="lrtt">{pic.name}</span><span className="lrs">Screenshot · {mb(pic.size)}</span></span>
          <button className="ptchg" disabled={!fid || busy} onClick={() => pick.current?.click()}>Change</button></div>
        : <ListRow icon="upload" title="Choose an image" className="ptint" disabled={!fid || busy} onClick={() => pick.current?.click()} />}
    </ListGroup>
    <input ref={pick} type="file" accept="image/*" hidden onChange={e => { const f = e.target.files?.[0]; if (f) { setPic(f); run(f); } e.target.value = ""; }} />
    {busy && <ListGroup head="Result"><ListRow lead={<span className="spin" />} title={`Reading. This takes up to ${fid === "find" ? "a minute" : "half a minute"}.`} className="pwrap" /></ListGroup>}
    {!busy && res && (res.found
      ? <ListGroup head="Result" foot={`${res.method === "sheet" ? "The match is far past what chance allows, so this is not a guess." : "The code's check bits matched, so this is not a guess."} To cut this person off, pause them on the room's People page.`}>
        <ListRow icon="user" title={`${res.person.name} · ${res.person.org}`} sub={<span className="tint">Confirmed{where ? ` · named from ${where}` : ""}</span>} className="ptwho" />
        <ListRow title="Email" value={res.person.email} className="pkvs" />
        <ListRow title="View code" value={`${res.code.slice(0, 4)}-${res.code.slice(4)}`} className="pkvs" />
        {res.file && <ListRow title="File" value={res.file.name} className="pkvs" />}
        {res.version && <ListRow title="Version" value={res.latest_version && res.version !== res.latest_version ? `v${res.version} of ${res.latest_version}` : `v${res.version}`} className="pkvs" />}
      </ListGroup>
      : <ListGroup head="Result" foot={fid === "find"
          ? (res.file ? "Nobody is named unless the code is read or the match is far past chance. Check who opened this file under its Reading activity."
            : "Pick the document instead if you know it. A small piece, or one with few words or numbers, often cannot be matched.")
          : "Check the document is right. A piece under about 8 cm saved as JPEG often cannot be read. Then see who opened that page under the file's Reading activity."}>
        <ListRow className="pwrap pnone" title={res.unassigned_copy ? "The code belongs to a spare copy that was never given to anyone."
          : res.reason === "neither layer could be read" ? "No copy code found" : sentence(res.reason) || "No copy code found"} />
      </ListGroup>)}
    <ListGroup><ListRow icon="info" title="What this can and cannot catch" chevron onClick={() => setLimits(true)} /></ListGroup>
    {limits && <GPage title="What it can catch" back="Trace a leak" onBack={() => setLimits(false)}>
      <ListGroup foot="Named means the person whose copy it is, proven from the picture.">
        {[...LIMITS, ...(anyOk ? LIMITS_FIND : []), ...LIMITS_END].map(([k, o, y]) => <ListRow key={k} title={k} sub={o} className={"pwrap ptlim" + (y ? " y" : "")} />)}
      </ListGroup>
    </GPage>}
  </div>;
}
