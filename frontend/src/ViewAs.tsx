// View as (B2, B3), See through, and the one hook the viewer mounts for every branch screen. Package J, 16 Nov 2026.
// Design: design/prototypes/branches.html screens 1 and 2; BRANCHES_SPEC.md decision 2; Ram's changes of 16 Nov.
//
// View as never changes the toolbar (Ram, 16 Nov), only the line under it: it names the audience ("Viewing as
// Halcyon Capital"), the version and head count, and holds See through, Details and Exit. Esc exits. The page shows
// exactly what the audience gets: the viewer opens the staff member's own visit of that line (BRANCH_API 3.12).
//
// See through is team only, for roles holding "See through redactions" (SEE_THROUGH_PERM), in the normal viewer
// (Tools menu, Shift+S) and in View as (the switch on the line): each hidden piece of text becomes an outlined box
// with its words, and who redacted it and when. Never shown to outsiders, and never remembered between sessions.
//
// ---------------------------------------------------------------- how the viewer mounts it (package H, viewerslots.tsx)
//   const br = useBranchViewer({ doc, me, enabled: staff && !phone, redacting, onShare, onNewBranch });
//   1. open:   br.openBody ({as_branch, as_state}) is the line to open with POST /files/{id}/view-as; reopen on br.openKey.
//              {as_branch: "", as_version: n} (Main's Version history) asks for main's version n: POST /files/{id}/open {version: n}
//   2. bar:    {br.control} right after the file name;  {br.line} right under the bar;  <ToolsMenu> from Tools.tsx
//   3. body:   {br.side} as the side panel (when it is not null, no other side panel shows);
//              {br.overlay(k)} as the children of each <Page>;  {br.dialogs} anywhere;  br.footer in the footer
// Everything else (state, Esc, loading the tree, the menu, the panel and its history, Needs update, compare, See
// through) is inside.
import { ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { BranchPanel, MainHistoryPanel, PanelTab } from "./BranchPanel";
import { BI, BranchMenuButton, pendingHistory, pendingLine, pendingNew, useFileBranches } from "./Branches";
import { audienceName, Branch, branchApi, branchesChanged, Change, FileBranches, HistoryEntry, LineId, SEE_THROUGH_PERM, SEE_THROUGH_REMEMBERED, SeeMark, sees } from "./branchApi";
import { Carry, CarryOverlay, CarryPanel, CompareDialog, lostLeft, pct, startUpdate, UpdatingLine } from "./NeedsUpdate";
import { seeThrough } from "./Tools";
import { useRequestThis } from "./RequestThis";
import { go } from "./App";
import { fmtDate, I, may, useAct, useToast } from "./ui";

/** The View as line (B2, B3). */
export function ViewAsLine({ branch, see, seeAllowed, seeLocked, panelOpen, preview, onSee, onDetails, onExit, onBack }: {
  branch: Branch; see: boolean; seeAllowed: boolean; seeLocked?: boolean; panelOpen: boolean; preview: HistoryEntry | null;
  onSee: () => void; onDetails: () => void; onExit: () => void; onBack: () => void }) {
  const aud = audienceName(branch);
  const detail = preview ? `As it was ${previewWhen(preview)}${preview.name ? `, “${preview.name}”` : ""} · ${preview.by ? preview.by.name + " " : ""}${preview.text}` : asDetail(branch, aud);
  return <div className="val">
    <I n="eye" /><b className="ell" style={{ flex: "0 1 auto", minWidth: 80 }}>Viewing as {aud}</b><span className="d">{detail}</span><span className="grow" />
    {preview && <button className="btn sm" onClick={onBack}>Back to now</button>}
    {seeAllowed && <button className="swb" role="switch" aria-checked={see} onClick={onSee} title={seeLocked ? "Always on while redacting" : "Show the hidden words, for you only (Shift+S)"}>
      <span className={"swt" + (see ? " on" : "")}><span /></span><span>See through</span></button>}
    {!panelOpen && <button className="btn sm ghost" onClick={onDetails}>Details</button>}
    <button className="btn sm" onClick={onExit} title="Exit (Esc)">Exit</button>
  </div>;
}
const previewWhen = (e: HistoryEntry) => {
  const d = new Date(e.at), today = d.toDateString() === new Date().toDateString();
  const t = d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
  return today ? `at ${t}` : `on ${d.toLocaleDateString("en-GB", { day: "numeric", month: "short" })} at ${t}`;
};
/** "Strategic buyers · on v2 · Corvane Industries · 2 people": the branch name only when it is not the audience's. */
function asDetail(b: Branch, aud: string) {
  const parts: string[] = [];
  if (b.name !== aud) parts.push(b.name);
  parts.push(b.base_version ? `on v${b.base_version}` : "not published yet");
  const firms = [...new Set(b.people.map(p => p.org).filter(Boolean))].join(", ");
  if (b.people.length && firms && firms !== aud) parts.push(firms);
  if (b.people.length) parts.push(`${b.people.length} ${b.people.length === 1 ? "person" : "people"}`);
  const t = parts.join(" · ");
  return t[0].toUpperCase() + t.slice(1);
}

export type BranchViewerArgs = {
  doc: { id: string; roomId: string; name: string };
  me: any;                                    // /api/me
  enabled: boolean;                           // staff on a computer
  redacting?: boolean;                        // H's Redact panel is open: See through is locked on
  onShare?: () => void;                       // the viewer's Share dialog (Add people in the panel)
  onNewBranch?: (from: LineId) => void;       // H's Redact "Save to: New branch for..." (B5); defaults to an event
  initialLine?: LineId;                       // open straight as a line (from file details or Who sees what)
};
export type BranchViewer = {
  files: FileBranches | null;
  current: LineId; setCurrent: (l: LineId) => void;   // the line on screen (null is main) and a way to change it
  openBody: { as_branch: string; as_state?: string; as_version?: number } | undefined;   // BRANCH_API 3.12 {branch_id, state_id}; as_version: an older main version; undefined: open main
  openKey: string;                            // re-open whenever this changes
  control: ReactNode; line: ReactNode; side: ReactNode | null; dialogs: ReactNode;
  overlay: (n: number) => ReactNode;
  footer: string | null;                      // "Halcyon Capital, built on version 3"
};

const seeKey = "vdr:seethrough";
const EMPTY: SeeMark[] = [];
/** Everything the viewer needs for branches and See through, in one hook. Returns empty slots when not allowed. */
export function useBranchViewer({ doc, me, enabled, redacting, onShare, onNewBranch, initialLine = null }: BranchViewerArgs): BranchViewer {
  const staff = enabled && !!me?.account?.is_staff, perms = me?.account?.perms;
  const allowed = staff && may(perms, "branches.manage");
  const seeAllowed = staff && may(perms, SEE_THROUGH_PERM);
  const tree = useFileBranches(doc.id, allowed, me?.account?.id || "");
  // an outsider: black boxes with Request this (B13), and nothing else from here
  const outsider = !!me?.account && !me.account.is_staff;
  const ask = useRequestThis(doc.id, outsider);
  const files = tree.data;
  const toast = useToast(), act = useAct();
  const [line, setLineS] = useState<LineId>(() => { const p = pendingLine.get(doc.id); pendingLine.delete(doc.id); return p !== undefined ? p : initialLine; });
  const [see, setSeeS] = useState(() => { if (!SEE_THROUGH_REMEMBERED) return false; try { return localStorage.getItem(seeKey) === "1"; } catch { return false; } });
  const setSee = (v: boolean) => { setSeeS(v); if (SEE_THROUGH_REMEMBERED) try { localStorage.setItem(seeKey, v ? "1" : "0"); } catch { /* private window */ } };
  const [panel, setPanel] = useState(false), [tab, setTab] = useState<PanelTab>("history");
  const [preview, setPreview] = useState<HistoryEntry | null>(null);
  const [mainPanel, setMainPanel] = useState(() => { const p = pendingHistory.has(doc.id); pendingHistory.delete(doc.id); return p; });
  const [showChanges, setShowChanges] = useState(false), [changes, setChanges] = useState<Change[]>([]);
  const [carry, setCarry] = useState<Carry | null>(null), carryRef = useRef<Carry | null>(null); carryRef.current = carry;
  const [compare, setCompare] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [hidden, setHidden] = useState<SeeMark[]>(EMPTY);
  useEffect(() => { if (initialLine) setLineS(initialLine); }, [initialLine]);
  useEffect(() => { const h = (e: Event) => { const d = (e as CustomEvent).detail; if (d?.fileId === doc.id) { pendingLine.delete(doc.id); setLineS(d.line); setPreview(null); setCarry(null); } };
    window.addEventListener("vdr:viewas", h); return () => window.removeEventListener("vdr:viewas", h); }, [doc.id]);
  const branch = files && line ? files.branches.find(b => b.id === line) || null : null;
  // a line that no longer exists (deleted, or this person lost the right): back to main
  useEffect(() => { if (files && line && !branch) { setLineS(null); setPanel(false); } }, [files, line, branch]);

  const tipKey = "vdr:tip:viewas:" + (me?.account?.id || "");
  const setLine = useCallback((l: LineId) => {
    setLineS(l); setPreview(null); setCarry(null); setShowChanges(false); setTab("history"); setMainPanel(false);
    if (!l) setPanel(false);
    else { let seen = true; try { seen = localStorage.getItem(tipKey) === "1"; localStorage.setItem(tipKey, "1"); } catch { /* private window */ }
      const b = files?.branches.find(x => x.id === l);
      if (!seen && b) toast(`Viewing as ${audienceName(b)}. Esc to exit.`); }
  }, [files, tipKey, toast]);

  // See through: on main or on the line shown (a preview's state, else the live one); locked on while redacting
  const seeing = seeAllowed && (see || !!redacting) && !carry;
  const seeState = branch ? (preview?.state_id || branch.live?.id || null) : null;
  useEffect(() => {
    if (!seeing || (branch && !seeState)) { setHidden(EMPTY); return; }
    let live = true;
    branchApi.seeThrough(doc.id, seeState).then(m => { if (live) setHidden(m); }).catch(() => { if (live) setHidden(EMPTY); });
    return () => { live = false; };
  }, [seeing, seeState, doc.id, !!branch]);   // eslint-disable-line react-hooks/exhaustive-deps
  const toggleSee = useCallback(() => { if (redacting) toast("See through is always on while redacting"); else setSeeS(v => { const n = !v; if (SEE_THROUGH_REMEMBERED) try { localStorage.setItem(seeKey, n ? "1" : "0"); } catch { /* */ } return n; }); }, [redacting, toast]);
  useEffect(() => { seeThrough.set({ allowed: seeAllowed, on: seeing, locked: !!redacting, toggle: toggleSee }); }, [seeAllowed, seeing, redacting, toggleSee]);
  useEffect(() => () => seeThrough.set({ allowed: false, on: false, locked: false, toggle: () => {} }), []);
  useEffect(() => {
    if (!seeAllowed) return;
    const k = (e: KeyboardEvent) => {
      if (e.code !== "KeyS" || !e.shiftKey || e.metaKey || e.ctrlKey || e.altKey) return;
      if ((e.target as HTMLElement).closest?.("input, textarea, select, [contenteditable=true], .modal")) return;
      e.preventDefault(); toggleSee();
    };
    window.addEventListener("keydown", k); return () => window.removeEventListener("keydown", k);
  }, [seeAllowed, toggleSee]);

  useEffect(() => { const h = (e: Event) => { if ((e as CustomEvent).detail?.fileId === doc.id) { pendingHistory.delete(doc.id); setLineS(null); setPanel(false); setPreview(null); setMainPanel(true); } };
    window.addEventListener("vdr:history", h); return () => window.removeEventListener("vdr:history", h); }, [doc.id]);
  const openHistory = () => { setPreview(null); setCarry(null); if (line) { setPanel(true); setTab("history"); } else setMainPanel(true); };
  const compareVersions = (from: number, to: number) => window.dispatchEvent(new CustomEvent("vdr:compare", { detail: { id: doc.id, name: doc.name, roomId: doc.roomId, from, to } }));

  // a history preview brings its change into view once the page under it is drawn
  useEffect(() => {
    if (!preview?.rects?.length) return;
    let n = 0; const t = window.setInterval(() => {
      const el = document.querySelector(".bmk.hl"); n++;
      if (el) { el.scrollIntoView({ block: "center", behavior: "smooth" }); clearInterval(t); } else if (n > 40) clearInterval(t);
    }, 100);
    return () => clearInterval(t);
  }, [preview?.id]);   // eslint-disable-line react-hooks/exhaustive-deps

  // Show changes: each person's marks in their colour, up to the previewed entry
  useEffect(() => {
    if (!showChanges || !line) { setChanges([]); return; }
    let live = true;
    branchApi.changes(line, preview?.id).then(c => { if (live) setChanges(c); }).catch(() => { if (live) setChanges([]); });
    return () => { live = false; };
  }, [showChanges, line, preview?.id, branch?.live?.id, branch?.draft?.id]);

  // Esc: leaves a preview first, then View as; not while a menu, dialog or field has it, never while updating
  useEffect(() => {
    if ((!line && !preview) || carry) return;
    const k = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      const t = e.target as HTMLElement;
      if (t.closest("input, textarea, select, [contenteditable=true]") || document.querySelector(".menu, .brpop, .bdlg, .modal, #layer, .gpop")) return;
      if (preview) setPreview(null); else setLine(null);
    };
    window.addEventListener("keydown", k); return () => window.removeEventListener("keydown", k);
  }, [line, carry, preview, setLine]);

  const kidsOf = (b: string) => (files?.branches || []).filter(x => x.parent_id === b).map(x => x.id);
  const update = async (b: string) => {
    const br = files?.branches.find(x => x.id === b); if (!br || !files) return;
    setLineS(b); setPanel(false); setPreview(null); setSee(false); setShowChanges(false);
    const want = () => carryRef.current?.branch === b;
    setCarry({ branch: b, state: "", report: null, placing: null });
    try { await startUpdate(br, kidsOf(b), c => setCarry(c), want); }
    catch (e: any) { setCarry(null); toast(e?.message || "Could not start the update", { bad: true }); }
  };
  const publishCarry = async () => {
    if (!carry || !branch || !files) return;
    setBusy(true);
    const ok = await act(() => branchApi.publish(carry.state));
    setBusy(false);
    if (!ok) return;
    toast(`${branch.name} is on v${files.main_version}. ${sees(branch)} it now.`);
    setCarry(null); branchesChanged(doc.id);
  };
  const discardCarry = async () => {
    if (!carry) return;
    if (carry.state) await act(() => branchApi.discard(carry.state));
    setCarry(null); toast("Draft discarded. Nothing changed for the audience."); branchesChanged(doc.id);
  };
  const resolve = async (mark: string, how: { place: any } | { drop: true }) => {
    const c = carryRef.current; if (!c?.report || !branch) return;
    const m = c.report.lost.find(x => x.id === mark); if (!m) return;
    const r = await act(() => branchApi.resolve(c.state, m, how, kidsOf(branch.id), c.report!.from_version));
    if (!r) return;
    setCarry({ ...c, state: r.s.id, report: r.r, placing: null });
    if ("place" in how && !lostLeft(r.r)) toast("Placed. Publish is ready.");
  };

  // the Share dialog's "New branch for ..." (ShareSees.tsx) while this file is open: Redact, saving to a new branch
  useEffect(() => {
    if (!allowed) return;
    if (pendingNew.has(doc.id)) { pendingNew.delete(doc.id); newBranch(null); }
    const h = (e: Event) => { const d = (e as CustomEvent).detail; if (d?.fileId !== doc.id || !d.for) return; d.handled = true; pendingNew.delete(doc.id); newBranch(line); };
    window.addEventListener("vdr:newbranch", h); return () => window.removeEventListener("vdr:newbranch", h);
  }, [allowed, doc.id, line, onNewBranch]);   // eslint-disable-line react-hooks/exhaustive-deps

  const whoSeesWhat = () => go(`room/${doc.roomId}/access/who`);
  const newBranch = (from: LineId) => {
    if (onNewBranch) onNewBranch(from);
    else window.dispatchEvent(new CustomEvent("vdr:newbranch", { detail: { fileId: doc.id, from } }));
  };

  return useMemo<BranchViewer>(() => {
    const seeOverlay = (n: number) => hidden.filter(m => m.page === n).map((m, k) => <div key={"s" + k} className="bmk st" style={pct(m)} tabIndex={m.words ? 0 : -1}>
      {m.words && <span className="w">{m.words}</span>}{(m.by || m.at) && <span className="by">{[m.by ? `Redacted by ${m.by}` : "Redacted", m.at ? fmtDate(m.at) : ""].filter(Boolean).join(" · ")}</span>}</div>);
    if (outsider) return { files: null, current: null, setCurrent: setLine, openBody: undefined, openKey: "main", control: null, line: null, side: null,
      dialogs: ask.dialogs, overlay: n => <>{ask.overlay(n)}</>, footer: null };
    if (!allowed || !files) return { files: null, current: null, setCurrent: setLine, openBody: undefined, openKey: "main", control: null, line: null, side: null, dialogs: null,
      overlay: seeAllowed ? (n => seeing ? <>{seeOverlay(n)}</> : null) : () => null, footer: null };
    // the page shows the line as its audience gets it; while redacting or updating, main's words under the marks
    const asLine = line && !redacting && !carry ? line : null;
    // Main's older version: as_version (package H opens it with POST /files/{id}/open {version}); as_branch stays empty
    const openBody = asLine ? (preview?.state_id ? { as_branch: asLine, as_state: preview.state_id } : { as_branch: asLine })
      : !line && preview?.version && !redacting ? { as_branch: "", as_version: preview.version } : undefined;
    const control = <BranchMenuButton files={files} line={line} onViewAs={setLine}
      onDetails={b => { setLineS(b); setPreview(null); setCarry(null); setPanel(true); setTab("history"); }}
      onUpdate={update} onNewBranch={newBranch} onWhoSeesWhat={whoSeesWhat} onHistory={openHistory} />;
    const lineEl = carry && branch ? <UpdatingLine branch={branch} mainVersion={files.main_version} report={carry.report} busy={busy} onDiscard={discardCarry} onPublish={publishCarry} />
      : branch ? <ViewAsLine branch={branch} see={seeing} seeAllowed={seeAllowed} seeLocked={!!redacting} panelOpen={panel} preview={preview}
        onSee={toggleSee} onDetails={() => { setPanel(true); setTab("history"); }} onExit={() => setLine(null)} onBack={() => setPreview(null)} />
      : !line && preview ? <div className="val"><BI n="main" /><b className="ell" style={{ flex: "0 1 auto", minWidth: 80 }}>Main as it was at v{preview.version}</b>
        <span className="d">{preview.by ? preview.by.name + " " : ""}{preview.text} · {fmtDate(preview.at)}</span><span className="grow" />
        <button className="btn sm" onClick={() => setPreview(null)}>Back to now</button></div> : null;
    const lineSlot = <div className={"valw" + (lineEl ? " open" : "")}><div>{lineEl}</div></div>;
    const side = carry && branch ? <CarryPanel carry={carry} branch={branch} children={files.branches.filter(b => b.parent_id === branch.id)}
        onPlace={m => setCarry(c => c && { ...c, placing: m })} onDrop={m => resolve(m, { drop: true })} />
      : panel && branch ? <BranchPanel files={files} branch={branch} tab={tab} onTab={setTab} preview={preview?.id || null} onPreview={setPreview}
        showChanges={showChanges} onShowChanges={setShowChanges}
        onClose={() => { setPanel(false); setPreview(null); setShowChanges(false); }} onUpdate={() => update(branch.id)} onShare={() => onShare?.()} onCompare={setCompare}
        onNewInside={() => newBranch(branch.id)} onWhoSeesWhat={whoSeesWhat} onRemoved={() => setLine(null)} />
      : mainPanel && !line ? <MainHistoryPanel files={files} preview={preview?.id || null} onPreview={setPreview} onClose={() => { setMainPanel(false); setPreview(null); }} onCompare={compareVersions} /> : null;
    const dialogs = compare && branch ? <CompareDialog edit={compare} onClose={() => setCompare(null)}
      onRedo={() => { setCompare(null); window.dispatchEvent(new CustomEvent("vdr:edit", { detail: { id: doc.id, name: doc.name, roomId: doc.roomId, branch: branch.id, redo: compare } })); }} /> : null;
    const overlay = (n: number) => carry ? <CarryOverlay n={n} carry={carry} onPlaced={(m, at) => resolve(m, { place: at })} />
      : <>
        {changes.flatMap((c, i) => c.rects.filter(r => r.page === n).map((r, k) => <div key={`c${i}:${k}`} className={`bmk who t${c.tone % 8}`} style={pct(r)} title={c.by.name} />))}
        {(preview?.rects || []).filter(r => r.page === n).map((r, k) => <div key={"h" + k} className="bmk hl" style={pct(r)} />)}
        {seeing && seeOverlay(n)}</>;
    const footer = !line && preview?.version ? `Main, version ${preview.version} (an earlier version)` : branch ? `${branch.name}, built on version ${carry?.report ? files.main_version : branch.base_version ?? files.main_version}${carry ? " (draft)" : preview ? ` (as it was ${previewWhen(preview)})` : ""}` : null;
    return { files, current: line, setCurrent: setLine, openBody, openKey: openBody ? `${openBody.as_branch}:${openBody.as_state || ""}:${(openBody as any).as_version || ""}:${branch?.live?.id || ""}` : "main", control, line: lineSlot, side, dialogs, overlay, footer };
  }, [mainPanel, outsider, ask, allowed, seeAllowed, files, line, seeing, carry, preview, redacting, panel, tab, branch, compare, busy, hidden, changes, showChanges, toggleSee]);   // eslint-disable-line react-hooks/exhaustive-deps
}
