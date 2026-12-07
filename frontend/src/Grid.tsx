// Who sees what (B12), under the room's Access tab. Package J, 16 Nov 2026. Design: design/prototypes/branches.html screen 12.
//
// One row per file, one column per firm (or per person), and in each cell the line that firm sees: Main, a branch
// name, No access, Being prepared or Held, with "+N" when the firm is split. A cell opens who is behind it and
// "View as". Export gives counsel the same grid as a spreadsheet. BRANCH_API 2.7.
//
// People.tsx mounts it with one change: its AccessTab wraps the desktop access page in <WithWhoSeesWhat>, which adds
// the "Folders / Who sees what" switch (WHO_SEES_WHAT_UNDER_ACCESS) and reads #/room/{id}/access/who.
import { ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { BI, openAs } from "./Branches";
import { branchApi, Grid as GridT, GridCell, WHO_SEES_WHAT_UNDER_ACCESS } from "./branchApi";
import { I, initials, may, MenuButton, tone } from "./ui";
import "./branches.css";

const isWho = () => /\/access\/who(\/|$)/.test(location.hash);

/** The Access tab's switch between the folder grid and Who sees what. */
export function WithWhoSeesWhat({ room, children }: { room: any; children: ReactNode }) {
  const [who, setWho] = useState(isWho);
  useEffect(() => { const h = () => setWho(isWho()); window.addEventListener("hashchange", h); return () => window.removeEventListener("hashchange", h); }, []);
  if (!WHO_SEES_WHAT_UNDER_ACCESS || !may(room.can, "branches.manage")) return <>{children}</>;
  const to = (w: boolean) => { location.hash = `#/room/${room.room.id}/access${w ? "/who" : ""}`; };
  return <>
    <div className="accsw"><div className="seg" role="tablist" aria-label="Access view">
      <button role="tab" aria-selected={!who} className={!who ? "on" : ""} onClick={() => to(false)}>Folders</button>
      <button role="tab" aria-selected={who} className={who ? "on" : ""} onClick={() => to(true)}>Who sees what</button></div></div>
    {who ? <WhoSeesWhat room={room} /> : children}
  </>;
}

/** The grid itself. */
export function WhoSeesWhat({ room }: { room: any }) {
  const roomId = room.room.id;
  const [by, setBy] = useState<"firm" | "person">("firm");
  const [folder, setFolder] = useState<string | null>(null);
  const [g, setG] = useState<GridT | null>(null), [err, setErr] = useState("");
  const [pop, setPop] = useState<{ r: number; c: number; el: HTMLElement } | null>(null);
  useEffect(() => { let live = true; setG(null); setErr("");
    branchApi.grid(roomId, by, folder).then(x => { if (live) setG(x); }).catch(e => { if (live) setErr(e?.message || "Could not load who sees what"); });
    return () => { live = false; }; }, [roomId, by, folder]);
  const folders = (room.folders || []).filter((f: any) => f.id !== "shared");
  const fname = folder ? folders.find((f: any) => f.id === folder)?.name || "Folder" : "All folders";
  const close = useCallback(() => setPop(null), []);
  const cell = pop && g ? { row: g.rows[pop.r], col: g.columns[pop.c], c: g.rows[pop.r].cells[pop.c] } : null;
  return <div className="wsw">
    <div className="head">
      <div className="grow"><div className="h2">Who sees what</div>
        <div className="sub">{g ? `${room.room.name} · ${g.rows.length} ${g.rows.length === 1 ? "file" : "files"} · ${g.columns.length} ${by === "firm" ? (g.columns.length === 1 ? "firm" : "firms") : (g.columns.length === 1 ? "person" : "people")} outside Surge` : room.room.name}</div></div>
      <MenuButton className="fsel" label="Folder" items={[{ label: "All folders", check: !folder, fn: () => setFolder(null) }, "-",
        ...folders.map((f: any) => ({ label: f.name, check: folder === f.id, fn: () => setFolder(f.id) }))]}><span className="ell">{fname}</span><I n="down" s /></MenuButton>
      <div className="seg" role="tablist" aria-label="Columns">
        <button role="tab" aria-selected={by === "firm"} className={by === "firm" ? "on" : ""} onClick={() => setBy("firm")}>Firms</button>
        <button role="tab" aria-selected={by === "person"} className={by === "person" ? "on" : ""} onClick={() => setBy("person")}>People</button></div>
      <a className="btn" href={branchApi.gridExport(roomId)} download>Export</a>
    </div>
    {err ? <div className="mute" style={{ marginTop: 16, fontSize: 13 }}>{err}</div>
      : !g ? <div className="mute" style={{ marginTop: 16, fontSize: 13 }}>Loading</div>
      : !g.columns.length ? <div className="mute" style={{ marginTop: 16, fontSize: 13 }}>Nobody outside Surge has access yet.</div>
      : <div className="scroll"><table className="gtable"><thead><tr><th>File</th>
        {g.columns.map(c => <th key={c.id}><span className="f"><span className={`av sm t${tone(c.name)}`} style={{ borderRadius: 5 }}>{initials(c.name)}</span><span className="ell">{c.name}</span></span></th>)}</tr></thead>
        <tbody>{g.rows.map((r, ri) => <tr key={r.file_id}><td className="fn"><span><I n="file" /><span className="ell">{r.name}</span></span></td>
          {r.cells.map((c, ci) => <td key={ci}><Cell c={c} open={pop?.r === ri && pop?.c === ci}
            onClick={el => setPop(p => p && p.r === ri && p.c === ci ? null : { r: ri, c: ci, el })} /></td>)}</tr>)}</tbody></table></div>}
    {g && g.columns.length > 0 && <div className="foot">Click a cell to see who is behind it and view the file as them.</div>}
    {cell && pop && <CellPop anchor={pop.el} onClose={close} title={`${cell.col.name} on ${cell.row.name}`} c={cell.c}
      onViewAs={cell.c.kind === "main" || cell.c.kind === "branch" ? () => { close(); openAs(roomId, cell.row.file_id, cell.c.kind === "branch" ? cell.c.branch_id : null); } : null}
      who={cell.col.name.split(" ")[0]} />}
  </div>;
}

function Cell({ c, open, onClick }: { c: GridCell; open: boolean; onClick: (el: HTMLElement) => void }) {
  const k = c.kind === "none" ? " none" : c.kind === "preparing" ? " prep" : c.kind === "held" ? " held" : "";
  return <button className={"gcell" + k + (open ? " open" : "")} aria-expanded={open} onClick={e => onClick(e.currentTarget)}>
    {c.kind === "branch" ? <BI n="branch" s /> : c.kind === "preparing" ? <I n="clock" s /> : c.kind === "held" ? <I n="alert" s /> : null}
    <span className="ell">{c.label || ({ main: "Main", none: "No access", preparing: "Being prepared", held: "Held", branch: "Branch" } as any)[c.kind]}</span>
    {c.extra > 0 && <span className="plus">+{c.extra}</span>}</button>;
}

function CellPop({ anchor, onClose, title, c, onViewAs, who }: { anchor: HTMLElement; onClose: () => void; title: string; c: GridCell; onViewAs: (() => void) | null; who: string }) {
  const box = useRef<HTMLDivElement>(null);
  const r = anchor.getBoundingClientRect();
  useEffect(() => {
    const down = (e: Event) => { if (!box.current?.contains(e.target as Node) && !anchor.contains(e.target as Node)) onClose(); };
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    document.addEventListener("mousedown", down); window.addEventListener("keydown", key); window.addEventListener("resize", onClose);
    return () => { document.removeEventListener("mousedown", down); window.removeEventListener("keydown", key); window.removeEventListener("resize", onClose); };
  }, [anchor, onClose]);
  useEffect(() => { (box.current?.querySelector("button") as HTMLElement | null)?.focus(); }, []);
  const below = r.bottom + 220 < innerHeight;
  const style = { left: Math.max(8, Math.min(innerWidth - 288, r.left)), ...(below ? { top: r.bottom + 4 } : { bottom: innerHeight - r.top + 4 }) };
  return createPortal(<div ref={box} className="gpop" role="dialog" aria-label={title} style={style}>
    <span className="sup">{title}</span>
    {c.people.length ? c.people.map(p => <span key={p.account_id} className="meta">{p.name}: {p.line ? (p.line.id ? p.line.name : "Main") : "No access"}</span>)
      : <span className="meta">{c.kind === "none" ? "Nobody here has access to this file." : c.kind === "preparing" ? "Their copy is being prepared." : c.kind === "held" ? "Held until a team member chooses a line for them." : ""}</span>}
    {onViewAs && <span style={{ paddingTop: 8 }}><button className="btn sm" onClick={onViewAs}>View as {who}</button></span>}
  </div>, document.body);
}
