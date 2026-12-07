// The branch menu on the file name (B1) and the Branches section of a file's details (B11). Package J, 16 Nov 2026.
// Design: design/prototypes/branches.html screens 0 and 11, Figma page "Branches" frames B1 and B11.
//
// For the viewer (package H mounts it; Viewer.tsx is not edited here):
//   <BranchMenuButton files={tree} line={line} onViewAs={...} onDetails={...} onUpdate={...} onNewBranch={...} onWhoSeesWhat={...} />
// sits right after the file name. It reads "Main v3" or "Strategic buyers v2" and opens the tree. A row is View as;
// the only action on a row is Update when main is ahead; "..." opens the branch panel. Staff with branches.manage only.
import { CSSProperties, KeyboardEvent as RKeyboardEvent, ReactNode, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import "./branches.css";
import { audienceName, Branch, branchApi, branchMeta, FileBranches, LineId, Person, treeOrder } from "./branchApi";
import { initials, I, tone } from "./ui";

/** Icons the app's set does not have: a branch (Figma "Icon/branch", 213:41) and Main's page. */
const BIC: Record<string, string> = {
  branch: '<circle cx="6" cy="5" r="2"/><circle cx="6" cy="19" r="2"/><circle cx="18" cy="6.5" r="2"/><path d="M6 7v10M18 8.5c0 5-12 3.5-12 8.5"/>',
  main: '<rect x="5" y="3" width="14" height="18" rx="2"/><path d="M9 8h6M9 12h6M9 16h4"/>',
};
export const BI = ({ n, s, className }: { n: "branch" | "main"; s?: boolean; className?: string }) =>
  <svg className={"i" + (s ? " s" : "") + (className ? " " + className : "")} viewBox="0 0 24 24" aria-hidden="true" dangerouslySetInnerHTML={{ __html: BIC[n] }} />;

/** "Open this file as that line": set before opening a file from file details or Who sees what; the viewer's
 *  branch hook takes it once when it mounts (or when the file is already open, through the vdr:viewas event). */
export const pendingLine = new Map<string, LineId>();
export function openAs(roomId: string, fileId: string, line: LineId) {
  pendingLine.set(fileId, line);
  window.dispatchEvent(new CustomEvent("vdr:viewas", { detail: { fileId, line } }));
  location.hash = `#/room/${roomId}/files/${fileId}/open`;
}

/** "Version history" from file details: open the file with Main's version history in the side panel. */
export const pendingHistory = new Set<string>();
export function historyOf(roomId: string, fileId: string) {
  pendingHistory.add(fileId);
  window.dispatchEvent(new CustomEvent("vdr:history", { detail: { fileId } }));
  location.hash = `#/room/${roomId}/files/${fileId}/open`;
}

/** "New branch" from file details: open the file, and the viewer starts Redact saving to a new branch. */
export const pendingNew = new Set<string>();
export function newBranchOn(roomId: string, fileId: string) {
  pendingNew.add(fileId);
  window.dispatchEvent(new CustomEvent("vdr:newbranch", { detail: { fileId, from: null, for: { name: "" }, handled: false } }));
  location.hash = `#/room/${roomId}/files/${fileId}/open`;
}

/** Load a file's branches; reload when any branch screen changes something on this file. `enabled` false
 *  loads nothing (an outside person, a phone, or someone without branches.manage). */
export function useFileBranches(fileId: string | undefined, enabled = true, me = "") {
  const [data, setData] = useState<FileBranches | null>(null);
  const [error, setError] = useState<string | null>(null);
  const run = useRef(0);
  const reload = useCallback(() => {
    if (!fileId || !enabled) return;
    const k = ++run.current;
    branchApi.list(fileId, me).then(d => { if (k === run.current) { setData(d); setError(null); } })
      .catch(e => { if (k === run.current) setError(e?.message || "Could not load branches"); });
  }, [fileId, enabled, me]);
  useEffect(() => { setData(null); reload(); }, [reload]);
  useEffect(() => {
    const h = (e: Event) => { if ((e as CustomEvent).detail?.fileId === fileId) reload(); };
    window.addEventListener("vdr:branches", h); return () => window.removeEventListener("vdr:branches", h);
  }, [fileId, reload]);
  return { data, error, reload };
}

/** A person's avatar, coloured by their firm (the firm's tone, as Share and People use). */
export const PersonAv = ({ p, sm = true }: { p: Person; sm?: boolean }) =>
  <span className={`av ${sm ? "sm" : ""} t${tone(p.org || p.name)}`} title={p.name}>{initials(p.name)}</span>;
/** At most three avatars, then "+N". */
export const Avs = ({ people }: { people: Person[] }) =>
  <span className="avs">{people.slice(0, 3).map(p => <PersonAv key={p.id} p={p} />)}{people.length > 3 && <span className="more">+{people.length - 3}</span>}</span>;

/** A popover drawn in the top layer under its anchor, closed by a click outside, Esc, resize or scroll. */
export function Popover({ anchor, onClose, className, width, align = "left", children, label }: {
  anchor: HTMLElement | null; onClose: () => void; className?: string; width: number; align?: "left" | "right"; children: ReactNode; label?: string }) {
  const box = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<CSSProperties>({ visibility: "hidden" });
  useLayoutEffect(() => {
    if (!anchor || !box.current) return;
    const r = anchor.getBoundingClientRect(), h = box.current.offsetHeight, vw = innerWidth, vh = innerHeight;
    let x = align === "right" ? r.right - width : r.left; x = Math.max(8, Math.min(vw - width - 8, x));
    const up = r.bottom + 6 + h > vh - 8 && r.top - 6 - h > 8;
    setPos(up ? { left: x, bottom: vh - r.top + 6, width } : { left: x, top: r.bottom + 6, width });
  }, [anchor, width, align]);
  useEffect(() => {
    const down = (e: Event) => { if (!box.current?.contains(e.target as Node) && !anchor?.contains(e.target as Node)) onClose(); };
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") { e.stopPropagation(); onClose(); } };
    const gone = (e: Event) => { if (!box.current?.contains(e.target as Node)) onClose(); };
    document.addEventListener("mousedown", down); window.addEventListener("keydown", key, true);
    window.addEventListener("resize", onClose); window.addEventListener("scroll", gone, true);
    return () => { document.removeEventListener("mousedown", down); window.removeEventListener("keydown", key, true); window.removeEventListener("resize", onClose); window.removeEventListener("scroll", gone, true); };
  }, [anchor, onClose]);
  return createPortal(<div ref={box} className={"brpop " + (className || "")} role="menu" aria-label={label} style={pos}>{children}</div>, document.body);
}

/** Arrow keys move between a menu's rows (Up, Down, Home, End); Enter or Space chooses. */
export function menuKeys(e: RKeyboardEvent<HTMLElement>) {
  const rows = [...e.currentTarget.querySelectorAll<HTMLElement>("[data-row]")];
  const i = rows.indexOf(document.activeElement as HTMLElement);
  const to = (k: number) => { e.preventDefault(); rows[(k + rows.length) % rows.length]?.focus(); };
  if (e.key === "ArrowDown") to(i + 1); else if (e.key === "ArrowUp") to(i < 0 ? rows.length - 1 : i - 1);
  else if (e.key === "Home") to(0); else if (e.key === "End") to(rows.length - 1);
  else if ((e.key === "Enter" || e.key === " ") && i >= 0 && document.activeElement?.classList.contains("trow")) { e.preventDefault(); (document.activeElement as HTMLElement).click(); }
}

export type BranchMenuProps = {
  files: FileBranches;
  line: LineId;                                       // the line on screen: a branch id, or null for main
  onViewAs: (line: LineId) => void;                   // a row: view the file as that line (null exits to main)
  onDetails: (b: string) => void;                     // "..." on a row: the branch panel
  onUpdate: (b: string) => void;                      // Update on a row whose main is ahead (Needs update)
  onNewBranch: (from: LineId) => void;                // New branch, starting from the line on screen
  onWhoSeesWhat: () => void;                          // the room's Who sees what (under Access)
  onHistory: () => void;                              // Version history of the line on screen (Ram, 16 Nov)
};

/** The select on the file name, and its tree menu (B1). */
export function BranchMenuButton(p: BranchMenuProps) {
  const [open, setOpen] = useState(false);
  const btn = useRef<HTMLButtonElement>(null);
  const cur = p.line ? p.files.branches.find(b => b.id === p.line) : null;
  const close = useCallback(() => setOpen(false), []);
  return <>
    <button ref={btn} className={"bctl" + (cur ? " br" : "") + (open ? " open" : "")} aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen(o => !o)}
      title="Which line of this file is on screen">
      <BI n="branch" /><span className="ell">{cur ? cur.name : "Main"}</span><span className="v">v{cur ? cur.base_version : p.files.main_version}</span><I n="down" s />
    </button>
    {open && <Popover anchor={btn.current} onClose={close} className="tree" width={540} label="Lines of this file">
      <BranchTree {...p} close={close} /></Popover>}
  </>;
}

function BranchTree({ files, line, onViewAs, onDetails, onUpdate, onNewBranch, onWhoSeesWhat, onHistory, close }: BranchMenuProps & { close: () => void }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => { (ref.current?.querySelector(".trow.cur") as HTMLElement | null)?.focus(); }, []);
  const pick = (l: LineId) => { close(); onViewAs(l); };
  const mainFirms = files.main.firms.map(f => f.name).join(", ");
  const from = line ? files.branches.find(b => b.id === line)?.name : `Main v${files.main_version}`;
  return <div ref={ref} onKeyDown={menuKeys}>
    <div className={"trow" + (line === null ? " cur" : "")} role="menuitem" tabIndex={0} data-row onClick={() => pick(null)}>
      <BI n="main" />
      <span className="t"><span className="nm">Main</span>
        <small>{[`v${files.main_version}`, mainFirms, `${files.main.people.length} ${files.main.people.length === 1 ? "person" : "people"}`].filter(Boolean).join(" · ")}</small></span>
      <Avs people={files.main.people} /><span className="st">{line === null ? "Viewing" : ""}</span><span style={{ width: 28, flex: "none" }} />
    </div>
    {treeOrder(files.branches).map(({ b, depth, last }) => <TreeRow key={b.id} b={b} depth={depth} last={last} cur={line === b.id}
      onPick={() => pick(b.id)} onUpdate={() => { close(); onUpdate(b.id); }} onMore={() => { close(); onDetails(b.id); }} />)}
    {files.can.manage && <><hr />
      <button className="bmi" data-row onClick={() => { close(); onNewBranch(line); }}><I n="plus" />
        <span className="mt"><span>New branch</span><small>From {from}, for people you choose</small></span></button></>}
    <button className="bmi" data-row onClick={() => { close(); onWhoSeesWhat(); }}><I n="users" /><span className="mt"><span>Who sees what</span></span><small className="mute">Whole room</small></button>
    <button className="bmi" data-row onClick={() => { close(); onHistory(); }}><I n="clock" /><span className="mt"><span>Version history</span></span>
      <small className="mute">{line ? files.branches.find(b => b.id === line)?.name : "Main"}</small></button>
  </div>;
}

function TreeRow({ b, depth, last, cur, onPick, onUpdate, onMore }: { b: Branch; depth: number; last: boolean; cur: boolean; onPick: () => void; onUpdate: () => void; onMore: () => void }) {
  // the state label comes from the server (BRANCH_API 1.2); red only for Held, the attention ones in navy weight
  const k = b.state === "held" ? " bad" : b.state === "needs_update" || b.state === "waits_for_approval" ? " k" : "";
  return <div className={"trow" + (cur ? " cur" : "")} role="menuitem" tabIndex={0} data-row onClick={onPick} aria-current={cur || undefined}>
    <span className={"tl" + (depth ? " c" : "") + (last ? " last" : "")} style={depth ? { ["--d" as any]: depth } : undefined}><i /></span><BI n="branch" />
    <span className="t"><span className="nm ell">{b.name}</span><small>{branchMeta(b)}</small></span>
    <Avs people={b.people} />
    <span className={"st" + k}>{b.state_label}</span>
    {b.can_update && <button className="up" onClick={e => { e.stopPropagation(); onUpdate(); }}>Update</button>}
    <button className="more" aria-label={`Details of ${b.name}`} title="Branch details" onClick={e => { e.stopPropagation(); onMore(); }}><I n="more" /></button>
  </div>;
}

/** The file details' Branches section (B11), under "Who has access": root branches with version, state, children
 *  and firm chips. A row opens the file as that branch; "Who sees what" opens the room's grid. */
export function FileBranchesSection({ fileId, onViewAs, onNewBranch, onWhoSeesWhat }: {
  fileId: string; onViewAs: (b: string) => void; onNewBranch: () => void; onWhoSeesWhat: () => void }) {
  const t = useFileBranches(fileId);
  const d = t.data;
  if (t.error && !d) return null;                     // no branch API yet, or no permission: the section stays out
  const roots = d ? d.branches.filter(b => !b.parent_id) : [];
  const under = (id: string): Branch[] => d ? d.branches.filter(b => b.parent_id === id).flatMap(k => [k, ...under(k.id)]) : [];
  return <div className="dsec dbr">
    <div className="dsh"><b>Branches</b><button className="dlink" onClick={onWhoSeesWhat}>Who sees what</button></div>
    {!d ? <div className="mute" style={{ fontSize: 13 }}>Loading</div>
      : roots.length ? <div>{roots.map(b => { const all = [b, ...under(b.id)]; const kids = all.length - 1;
        const firms = [...new Map(all.flatMap(x => x.people).map(p => [p.org || p.name, p.org || p.name])).values()];
        return <button key={b.id} className="brow" onClick={() => onViewAs(b.id)} title={`View the file as ${audienceName(b)}`}>
          <BI n="branch" /><span className="t"><span className="ell">{b.name}</span>
            <small>{[b.base_version ? `On v${b.base_version}` : "", b.state_label.toLowerCase(), kids ? `${kids} inside` : ""].filter(Boolean).join(" · ")}</small></span>
          <span className="avs">{firms.map(f => <span key={f} className={`fchip t${tone(f)}`} title={f}>{initials(f)}</span>)}</span>
        </button>; })}</div>
      : <div className="mute" style={{ fontSize: 13, padding: "4px 0" }}>Everyone sees Main.</div>}
    {d?.can.manage && <button className="brow add" onClick={onNewBranch}><I n="plus" s /><span>New branch</span></button>}
  </div>;
}
