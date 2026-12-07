// Needs update (B9) and the edit compare (B10). Package J, 16 Nov 2026.
// Design: design/prototypes/branches.html screens 8, 9 and 10.
//
// Update is a draft, never automatic: the line under the bar says "Updating X to v3. Draft. The audience keeps
// seeing v2 until you publish." The carry report lists marks to place again, marks that moved with the text and
// marks in the same place, plus rule counts that changed. A lost mark is outlined in sky where its words used to
// be; Place again lets you click the new words, Drop is the other way out, and Publish stays off until every lost
// mark is placed or dropped. Children update after their parent. Edits are never merged: two columns, or three
// when main moved under the edit, with Redo on vN+1. No approval: an edit is a history entry (Ram, 16 Nov).
import { ReactNode, useEffect, useRef, useState } from "react";
import { BI } from "./Branches";
import { Branch, branchApi, CarryMark, CarryReport, EditCompare, PageRect, Rect } from "./branchApi";
import { I } from "./ui";

/** The state of an update in progress. */
export type Carry = { branch: string; state: string; report: CarryReport | null; placing: string | null; error?: string; built?: string };

/** Ask for the draft on main's current version (BRANCH_API 3.7); the carry runs while the draft's render is built,
 *  so the state is asked for again (2.4) until it is ready, then where its marks land (2.5) makes the report. */
export async function startUpdate(b: Branch, kids: string[], set: (c: Carry | null) => void, stillWanted: () => boolean) {
  await branchApi.update(b.id, kids, b.base_version || 0, stillWanted, (s, r) => {
    if (stillWanted()) set({ branch: b.id, state: s.id, report: r, placing: null, built: s.build, error: s.build === "failed" ? "The new version could not be built. Discard and try again." : undefined });
  });
}

export const lostLeft = (r: CarryReport | null) => r ? r.lost.length : 0;

/** The line under the bar while updating. */
export function UpdatingLine({ branch, mainVersion, report, busy, onDiscard, onPublish }: {
  branch: Branch; mainVersion: number; report: CarryReport | null; busy: boolean; onDiscard: () => void; onPublish: () => void }) {
  const left = lostLeft(report);
  return <div className="val">
    <BI n="branch" /><b>Updating {branch.name} to v{mainVersion}</b>
    <span className="d">Draft. The audience keeps seeing v{branch.base_version} until you publish.</span><span className="grow" />
    <button className="btn sm ghost" disabled={busy} onClick={onDiscard}>Discard</button>
    <button className="btn sm dark" disabled={busy || !report || left > 0} title={!report ? "Carrying the marks over" : left ? "Place or drop the lost marks first" : undefined} onClick={onPublish}>
      {busy ? <span className="spin" /> : "Publish"}</button>
  </div>;
}

/** The carry report, in the side panel. */
export function CarryPanel({ carry, branch, children, onPlace, onDrop }: {
  carry: Carry; branch: Branch; children: Branch[]; onPlace: (m: string | null) => void; onDrop: (m: string) => void }) {
  const r = carry.report;
  const total = r ? r.lost.length + r.moved.length + r.same.length + r.placed.length : 0;
  const placed = r ? total - r.lost.length : 0;
  return <aside className="vside bside" aria-label="Carry report"><div className="in">
    <div className="bp-h"><span className="h2">Carry report</span></div>
    <div className="bp-scroll">
      {carry.error ? <div className="bp-note">{carry.error}</div> : !r ? <div className="bp-note"><span className="spin" /> Carrying {branch.name}'s marks to the new version</div> : <>
        <div className="sup" style={{ color: "var(--ink-2)", marginBottom: 12, fontSize: 13 }}>Main v{r.from_version} to v{r.to_version} · {placed} of {total} marks placed</div>
        {r.lost.length > 0 && <div className="bp-sec">
          <div className="lostn"><I n="alert" s /><b>{r.lost.length} to place again</b></div>
          {r.lost.map(m => <div key={m.id} className="bp-card">
            <span className="sup" style={{ fontWeight: 500 }}>“{m.words}”</span>
            <span className="meta">{m.layer_name ? `${m.layer_name} · ` : ""}page {m.page}. The sentence changed in v{r.to_version}, so the words were not found.</span>
            <span className="acts"><button className={"btn sm" + (carry.placing === m.id ? " on" : "")} aria-pressed={carry.placing === m.id} onClick={() => onPlace(carry.placing === m.id ? null : m.id)}>
              {carry.placing === m.id ? "Click the words on the page" : "Place again"}</button>
              <button className="btn sm ghost" onClick={() => onDrop(m.id)}>Drop</button></span></div>)}</div>}
        {r.placed.length > 0 && <div className="bp-sec">
          {r.placed.map(m => <div key={m.id} className="mrow"><I n="check" s /><span className="w">“{m.words}” placed by hand</span></div>)}</div>}
        {r.moved.length > 0 && <MarkList title={`Moved with the text · ${r.moved.length}`} marks={r.moved} />}
        {r.same.length > 0 && <MarkList title={`Same place · ${r.same.length}`} marks={r.same} />}
        {r.rules && r.rules.found > 0 && <div className="bp-sec"><div className="meta" style={{ fontSize: 12, color: "var(--muted)" }}>
          Rules marked {r.rules.found} {r.rules.found === 1 ? "place" : "places"} on v{r.to_version}.</div></div>}
        {children.length > 0 && <div className="meta" style={{ fontSize: 12, color: "var(--muted)" }}>{children.map(k => k.name).join(", ")} {children.length === 1 ? "updates" : "update"} after this is published.</div>}
      </>}
    </div></div></aside>;
}

const MarkList = ({ title, marks }: { title: string; marks: CarryMark[] }) => <div className="bp-sec">
  <div className="bp-sech">{title}</div>
  {marks.map(m => <div key={m.id} className="mrow"><span className="sw" /><span className="w">“{m.words}”</span><span className="meta">p. {m.page}</span></div>)}</div>;

/** Over one page while updating: carried marks under a tint, lost marks outlined in sky where their words used
 *  to be, and while placing, a click on the page places the mark on the words there (the server snaps the
 *  point to the words). Coordinates are page fractions, as the viewer's own boxes. */
export function CarryOverlay({ n, carry, onPlaced }: { n: number; carry: Carry | null; onPlaced: (mark: string, at: PageRect) => void }) {
  const r = carry?.report;
  if (!r) return null;
  const carried = [...r.moved, ...r.same, ...r.placed].filter(m => m.page === n).flatMap(m => (m.rects || []) as Rect[]);
  const lost = r.lost.filter(m => m.page === n);
  const placing = carry!.placing ? r.lost.find(m => m.id === carry!.placing) : null;
  return <>
    {carried.map((b, k) => <div key={"c" + k} className="bmk see" style={pct(b)} />)}
    {lost.map(m => (m.was_rects || []).map((b, k) => <div key={m.id + k} className={"bmk " + (placing?.id === m.id ? "place" : "lost")} style={pct(b)}>
      {k === 0 && <span className="btag" style={{ left: 0, top: "100%" }}>{placing?.id === m.id ? "Click to place the mark here" : `Was “${m.words}” here in v${r.from_version}`}</span>}</div>))}
    {placing && placing.page === n && <div className="bplace" onClick={e => {
      const box = (e.currentTarget as HTMLElement).getBoundingClientRect();
      onPlaced(placing.id, { page: n, x: (e.clientX - box.left) / box.width, y: (e.clientY - box.top) / box.height, w: 0, h: 0 });
    }} />}
  </>;
}

export const pct = (b: Rect) => ({ left: `${b.x * 100}%`, top: `${b.y * 100}%`, width: `${b.w * 100}%`, height: `${b.h * 100}%` });

/** Compare an edit (B10): main and the branch side by side, or three columns when main moved under it. Ram,
 *  16 Nov: "history is enough", so there is no Approve: an edit is a history entry, undone or restored there. */
export function CompareDialog({ edit, onClose, onRedo }: { edit: string; onClose: () => void; onRedo: () => void }) {
  const [c, setC] = useState<EditCompare | null>(null), [err, setErr] = useState("");
  const first = useRef<HTMLButtonElement>(null);
  useEffect(() => { branchApi.compare(edit).then(setC).catch(e => setErr(e?.message || "Could not load the compare")); }, [edit]);
  useEffect(() => { const k = (e: KeyboardEvent) => { if (e.key === "Escape" && !document.querySelector(".menu,.brpop")) onClose(); };
    window.addEventListener("keydown", k); return () => window.removeEventListener("keydown", k); }, [onClose]);
  useEffect(() => { first.current?.focus(); }, [c]);
  const three = !!c?.moved;
  return <div className="bdlg" role="dialog" aria-modal="true" aria-label={c?.title || "Compare"}>
    <div className="scrim" onMouseDown={onClose} />
    <div className="box" style={{ width: three ? 1080 : 880 }}>
      <header><div className="grow"><div className="title">{c?.title || "Compare"}</div><div className="sup">{c?.sub || ""}</div></div>
        <button className="btn ghost ic" aria-label="Close" onClick={onClose}><I n="x" /></button></header>
      {err ? <div className="body"><div className="mute">{err}</div></div> : !c ? <div className="body"><span className="spin" /></div>
        : <div className="bcmp" style={{ ["--n" as any]: c.columns.length }}>{c.columns.map((col, k) => <div key={k}>
          <div className="ct">{col.title}</div><div className="cs">{col.sub}</div><Marked text={col.text} ins={col.ins} /></div>)}</div>}
      <footer>
        <span className="meta grow">{three ? `Edits are never merged. The edit stays on v${(c?.new_version || 1) - 1} until you redo it on v${c?.new_version}.` : "If main gets a new version, this shows three columns and the edit is redone, never merged."}</span>
        <button ref={first} className={"btn" + (three ? "" : " dark")} onClick={onClose}>Close</button>
        {three && <button className="btn dark" onClick={onRedo}>Redo on v{c?.new_version}</button>}
      </footer>
    </div></div>;
}

/** Text with the inserted spans underlined and bold, never coloured. */
function Marked({ text, ins }: { text: string; ins?: [number, number][] }) {
  if (!ins?.length) return <>{text}</>;
  const out: ReactNode[] = []; let at = 0;
  [...ins].sort((a, b) => a[0] - b[0]).forEach(([a, b], k) => { if (a > at) out.push(text.slice(at, a)); out.push(<ins key={k}>{text.slice(a, b)}</ins>); at = b; });
  out.push(text.slice(at));
  return <>{out}</>;
}
