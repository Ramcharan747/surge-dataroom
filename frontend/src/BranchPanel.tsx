// The branch panel (B7 Overview, B8 History). Package J, 16 Nov 2026.
// Design: design/prototypes/branches.html screens 6 and 7. Opened by Details on the View as line or "..." in the menu.
//
// Ram, 16 Nov: History is the main view, Google Sheets style. A timeline grouped by person and time ("Daniel
// Ortiz · redacted 3 items on page 3 · 10:20"); clicking an entry shows the branch exactly as it was then with
// that change highlighted; Restore this version (a new entry, nothing is deleted), Name this version, Show changes
// (each person's marks in their colour) and Undo this change. Edits are entries like any other (no second
// approval: "history is enough"). Overview keeps the audience, Follow main, the end date and Freeze. Underneath,
// each entry is a layer event; the word layer never appears here.
import { useEffect, useState } from "react";
import { PersonAv, BI } from "./Branches";
import { Branch, branchApi, branchesChanged, FileBranches, FOLLOW_APPROVER, HistoryEntry, sees, UNDO_NEEDS_PUBLISH } from "./branchApi";
import { confirmBox, fmtDate, I, initials, isoDay, MenuButton, MenuItem, Modal, tone, useAct, useToast } from "./ui";

export type PanelTab = "history" | "overview";
export type BranchPanelProps = {
  files: FileBranches;
  branch: Branch;
  tab: PanelTab; onTab: (t: PanelTab) => void;
  preview: string | null;                                // the history entry shown on the page, or null for live
  onPreview: (e: HistoryEntry | null) => void;
  showChanges: boolean; onShowChanges: (on: boolean) => void;
  onClose: () => void;
  onUpdate: () => void;                                  // main is ahead
  onShare: () => void;                                   // Add people: the Share dialog
  onCompare: (edit: string) => void;
  onNewInside: () => void;
  onWhoSeesWhat: () => void;
  onRemoved: () => void;                                 // the branch was deleted: back to main
};
type Run = (k: string, fn: () => Promise<any>, ok?: string) => Promise<any>;

const endOf = (day: string) => new Date(`${day}T23:59:59`).toISOString();
const plusDays = (n: number) => endOf(isoDay(new Date(Date.now() + n * 864e5).toISOString()));
const ago = (iso: string) => { const d = (Date.now() - new Date(iso).getTime()) / 6e4; return d < 1 ? "just now" : d < 60 ? `${Math.round(d)} min ago` : d < 1440 ? `${Math.round(d / 60)} h ago` : fmtDate(iso); };

export function BranchPanel(p: BranchPanelProps) {
  const { files, branch: b } = p;
  const act = useAct(), toast = useToast();
  const [busy, setBusy] = useState("");
  const [renaming, setRenaming] = useState(false);
  const parent = b.parent_id ? files.branches.find(x => x.id === b.parent_id) : null;
  const run: Run = async (key, fn, ok) => { setBusy(key); const r = await act(fn, ok); setBusy(""); if (r) branchesChanged(files.file_id); return r; };
  const del = async () => {
    if (!(await confirmBox({ title: `Delete ${b.name}?`, message: "Its audience is held until you choose a line for them. Its history is kept.", ok: "Delete", danger: true }))) return;
    if (await run("del", () => branchApi.remove(b.id), `${b.name} deleted. Its history is kept.`)) p.onRemoved();
  };
  const more: MenuItem[] = [
    files.can.manage && { label: "Rename", icon: "edit", fn: () => setRenaming(true) },
    files.can.manage && { label: "New branch inside", icon: "plus", fn: p.onNewInside },
    { label: "Who sees what", icon: "users", fn: p.onWhoSeesWhat },
    files.can.manage ? "-" : false, files.can.manage && { label: "Delete branch", danger: true, fn: del },
  ];
  return <aside className="vside bside" aria-label={`Branch ${b.name}`}><div className="in">
    <div className="bp-h"><BI n="branch" /><span className="h2 ell grow">{b.name}</span>
      <MenuButton className="btn sm ghost ic" label="More" title="More" items={more}><I n="more" /></MenuButton>
      <button className="btn sm ghost ic" aria-label="Close" title="Close" onClick={p.onClose}><I n="x" /></button></div>
    <div className="bp-sub">{parent ? `In ${parent.name} · ` : ""}{b.base_version ? `v${b.base_version} · ` : ""}{b.state_label.toLowerCase()}
      {b.can_update && files.can.manage && <> · <button className="dlink" style={{ fontSize: 12 }} onClick={p.onUpdate}>Update</button></>}</div>
    <div className="bp-tabs" role="tablist">
      <button role="tab" aria-selected={p.tab === "history"} className={p.tab === "history" ? "on" : ""} onClick={() => p.onTab("history")}>History</button>
      <button role="tab" aria-selected={p.tab === "overview"} className={p.tab === "overview" ? "on" : ""} onClick={() => p.onTab("overview")}>Overview</button></div>
    {p.tab === "history" ? <History {...p} busy={busy} run={run} /> : <Overview {...p} busy={busy} run={run} />}
    {renaming && <Rename name={b.name} onClose={() => setRenaming(false)} onSave={async n => { if (await run("rename", () => branchApi.rename(b.id, n), "Renamed. The audience never sees branch names.")) setRenaming(false); }} />}
  </div></aside>;
}

// ---------------------------------------------------------------- History (the default tab)
/** Entries of one person close together in time, the way Google Sheets groups its version history. */
type Group = { day: string; by: HistoryEntry["by"]; at: string; entries: HistoryEntry[] };
function groups(list: HistoryEntry[]): Group[] {
  const out: Group[] = [];
  const dayOf = (iso: string) => { const d = new Date(iso), t = new Date(); const y = new Date(t.getTime() - 864e5);
    return d.toDateString() === t.toDateString() ? "Today" : d.toDateString() === y.toDateString() ? "Yesterday" : d.toLocaleDateString("en-GB", { day: "numeric", month: "long" }); };
  for (const e of list) {
    const g = out[out.length - 1], day = dayOf(e.at);
    if (g && g.day === day && (g.by?.id || "") === (e.by?.id || "") && !e.name && !g.entries.some(x => x.name)
      && Math.abs(new Date(g.entries[g.entries.length - 1].at).getTime() - new Date(e.at).getTime()) < 36e5) g.entries.push(e);
    else out.push({ day, by: e.by, at: e.at, entries: [e] });
  }
  return out;
}
const hhmm = (iso: string) => new Date(iso).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });

function History({ files, branch: b, preview, onPreview, showChanges, onShowChanges, onCompare, busy, run }: BranchPanelProps & { busy: string; run: Run }) {
  const [list, setList] = useState<HistoryEntry[] | null>(null), [err, setErr] = useState("");
  const [naming, setNaming] = useState<HistoryEntry | null>(null);
  const manage = files.can.manage, fr = !!b.frozen;
  useEffect(() => { let live = true; setErr("");
    branchApi.history(b.id).then(x => { if (live) setList(x); }).catch(e => { if (live) { setList([]); setErr(e?.message || "Could not load the history"); } });
    return () => { live = false; }; }, [b.id, b.live?.id, b.draft?.id, b.counts.marks, b.people.length]);
  const sel = preview ? (list || []).find(e => e.id === preview) || null : null;
  const draft = b.draft && (b.draft.status === "draft" || b.draft.status === "needs_approval") ? b.draft : null;
  const aud = sees(b);
  const restore = (e: HistoryEntry) => run("restore", () => branchApi.restore(e.id),
    `Restored${e.name ? ` “${e.name}”` : ` the version of ${hhmm(e.at)}`}. ${UNDO_NEEDS_PUBLISH ? "Publish to show it to the audience." : `${aud} it now.`} Nothing was deleted.`).then(r => { if (r) onPreview(null); });
  const undo = (e: HistoryEntry) => run("undo" + e.id, () => branchApi.undo(e.id),
    `Undone. ${UNDO_NEEDS_PUBLISH ? "Publish to show it to the audience." : `${aud} it now.`} The change stays in the history.`);
  const tones = new Map<string, number>();
  (list || []).forEach(e => { if (e.by && !tones.has(e.by.id)) tones.set(e.by.id, tone(e.by.id)); });
  return <>
    <div className="bp-scroll">
      <button className="bp-lrow" style={{ minHeight: 44 }} role="switch" aria-checked={showChanges} onClick={() => onShowChanges(!showChanges)}>
        <span className={"swt" + (showChanges ? " on" : "")}><span /></span>
        <span className="t"><span style={{ fontSize: 13, lineHeight: "18px" }}>Show changes</span></span></button>
      {draft && <div className="bp-card row" style={{ margin: "8px 0 4px" }}><span className="sup grow">{draft.build === "queued" || draft.build === "building" ? "Preparing the new render" : "Changes not shown to the audience yet"}</span>
        <button className="btn sm dark" disabled={!draft.publishable || !manage || busy === "pub"} title={draft.blockers[0] || undefined}
          onClick={() => run("pub", () => branchApi.publish(draft.id), `${aud} the new render now.`)}>{busy === "pub" ? <span className="spin" /> : "Publish"}</button></div>}
      {list === null ? <div className="bp-note">Loading</div> : err ? <div className="bp-note">{err}</div> : !list.length ? <div className="bp-note">No changes yet. Marks saved to this branch in Redact show here.</div>
        : groups(list).map((g, gi, all) => <div key={g.entries[0].id} className="hgrp">
          {(gi === 0 || all[gi - 1].day !== g.day) && <div className="hday">{g.day}</div>}
          {g.entries.map((e, k) => { const on = sel?.id === e.id;
            return <div key={e.id} className={"hent" + (on ? " on" : "") + (e.live ? " live" : "")}>
              <button className="hbtn" aria-pressed={on} onClick={() => onPreview(on ? null : e)}>
                {k === 0 ? (e.by ? <span className={"av t" + (tones.get(e.by.id) ?? 0)}>{initials(e.by.name)}</span> : <span className="av"><BI n="main" /></span>) : <span className="hgap" />}
                <span className="t">
                  {e.name && <b className="hname">{e.name}</b>}
                  <span className="hline">{k === 0 && <b>{e.by?.name || "Follow main"}</b>}{k === 0 ? " " + e.text : e.text.charAt(0).toUpperCase() + e.text.slice(1)}</span>
                  <small>{hhmm(e.at)}{e.live ? " · the audience sees this" : e.draft ? " · not published" : ""}</small></span>
                {showChanges && e.by && k === 0 && <span className={"hsw t" + (tones.get(e.by.id) ?? 0)} aria-hidden />}
              </button>
              {on && <div className="hacts">
                {e.can_restore && manage && !e.live && <button className="btn sm dark" disabled={fr || busy === "restore"} title={fr ? "Frozen" : undefined} onClick={() => restore(e)}>Restore this version</button>}
                {e.edit && <button className="btn sm" onClick={() => onCompare(e.edit!)}>Compare</button>}
                {e.can_undo && manage && <button className="btn sm" disabled={fr || busy === "undo" + e.id} title={fr ? "Frozen" : undefined} onClick={() => undo(e)}>Undo this change</button>}
                {manage && <button className="btn sm" onClick={() => setNaming(e)}>{e.name ? "Rename version" : "Name this version"}</button>}
              </div>}
            </div>; })}
        </div>)}
    </div>
    <div className="bp-foot"><a className="dlink" href={branchApi.disclosure(b.id)} download>Disclosure record</a></div>
    {naming && <NameVersion entry={naming} onClose={() => setNaming(null)} onSave={async n => {
      if (await run("name", () => branchApi.nameVersion(naming.id, n), n ? `Named “${n}”.` : "Name removed.")) { setNaming(null); setList(l => l && l.map(x => x.id === naming.id ? { ...x, name: n } : x)); } }} />}
  </>;
}

// ---------------------------------------------------------------- Overview
function Overview({ files, branch: b, onShare, busy, run }: BranchPanelProps & { busy: string; run: Run }) {
  const fr = !!b.frozen, manage = files.can.manage;
  return <div className="bp-scroll">
    <div className="bp-sec"><div className="bp-sech"><span className="grow">Audience</span>{manage && <button className="dlink" onClick={onShare}>Add</button>}</div>
      {b.people.length ? b.people.map(x => <div key={x.id} className="bp-row"><PersonAv p={x} sm={false} /><span className="t"><span className="ell">{x.name}</span><small className="ell">{x.org || x.email}</small></span></div>)
        : <div className="bp-note">Nobody yet. Add people in Share.</div>}</div>
    <div className="bp-sec">
      <FollowRow files={files} b={b} busy={busy} run={run} />
      <div className="bp-row"><I n="clock" /><span className="t"><span>Ends</span></span>
        <Ends b={b} disabled={!manage} onPick={at => run("end", () => branchApi.setEnd(b.id, at), at ? `${b.name} ends on ${fmtDate(at)}. After that it serves nothing.` : `${b.name} has no end date.`)} /></div>
      <button className="bp-lrow" style={{ minHeight: 44 }} role="switch" aria-checked={fr} disabled={!manage || busy === "freeze"}
        onClick={() => run("freeze", () => branchApi.freeze(b.id, !fr), fr ? `${b.name} takes changes again.` : `${b.name} is frozen. Its audience keeps today's render.`)}>
        <span className={"swt" + (fr ? " on" : "")}><span /></span>
        <span className="t"><span style={{ fontSize: 13, lineHeight: "18px" }}>Freeze</span><small>{fr ? "Serving today's render, taking no changes" : "Keeps the last render, takes no changes"}</small></span></button>
    </div>
  </div>;
}

/** Follow main: off by default; turning it on asks a second team member (FOLLOW_APPROVER decides who). Unchanged by
 *  the 16 Nov decisions: this is the one approval left on branches. */
function FollowRow({ files, b, busy, run }: { files: FileBranches; b: Branch; busy: string; run: Run }) {
  const f = b.follow, me = files.me, manage = files.can.manage, fr = !!b.frozen;
  const asked = !f.on && !!f.asked, mineAsk = asked && f.asked!.by.id === me;
  const waitingFor = FOLLOW_APPROVER === "named" && f.asked?.of ? f.asked.of.name : "a second team member";
  if (f.on) return <button className="bp-lrow" style={{ minHeight: 44 }} role="switch" aria-checked disabled={!manage || busy === "follow"}
    onClick={() => run("follow", () => branchApi.follow(b.id, false), "Follow main is off. No approval is needed to turn it off.")}>
    <span className="swt on"><span /></span><span className="t"><span style={{ fontSize: 13, lineHeight: "18px" }}>Follow main</span>
      <small>On{f.approved ? ` · approved by ${f.approved.by.id === me ? "you" : f.approved.by.name}` : ""}</small></span></button>;
  if (asked && !mineAsk) return <>
    <div className="bp-row"><span className="swt dis"><span /></span><span className="t"><span>Follow main</span><small>{f.asked!.by.name} asked {ago(f.asked!.at)}</small></span></div>
    {f.you_can_approve && <div style={{ display: "flex", gap: 8, padding: "0 0 4px 38px" }}>
      <button className="btn sm dark" disabled={fr || busy === "follow"} onClick={() => run("follow", () => branchApi.followApprove(b.id), `${b.name} now follows main. ${f.asked!.by.name} is told.`)}>Approve</button>
      <button className="btn sm ghost" disabled={busy === "follow"} onClick={() => run("follow", () => branchApi.followDecline(b.id), `Declined. ${f.asked!.by.name} is told.`)}>Decline</button></div>}</>;
  if (asked) return <div className="bp-row"><span className="swt dis"><span /></span><span className="t"><span>Follow main</span><small className="ell">Waiting for {waitingFor} · asked {ago(f.asked!.at)}</small></span>
    <button className="btn sm ghost" disabled={busy === "follow"} onClick={() => run("follow", () => branchApi.follow(b.id, false))}>Cancel</button></div>;
  return <button className="bp-lrow" style={{ minHeight: 44 }} role="switch" aria-checked={false} disabled={!manage || fr || busy === "follow"} title={fr ? "Frozen" : "Ask a second team member to turn it on"}
    onClick={() => run("follow", () => branchApi.follow(b.id, true), "Asked a second team member to approve following main")}>
    <span className={"swt" + (fr ? " dis" : "")}><span /></span><span className="t"><span style={{ fontSize: 13, lineHeight: "18px" }}>Follow main</span>
      <small>Off · stays on v{b.base_version} when main changes</small></span></button>;
}

function Ends({ b, disabled, onPick }: { b: Branch; disabled: boolean; onPick: (at: string | null) => void }) {
  const [dating, setDating] = useState(false);
  if (dating) return <input className="inp sm" type="date" autoFocus aria-label="Ends on" min={isoDay(new Date().toISOString())} style={{ height: 28 }}
    onChange={e => { if (e.target.value) { setDating(false); onPick(endOf(e.target.value)); } }} onBlur={() => setDating(false)} />;
  const items: MenuItem[] = [{ label: "No end date", check: !b.ends_at, fn: () => onPick(null) }, "-",
    { label: "In 7 days", fn: () => onPick(plusDays(7)) }, { label: "In 30 days", fn: () => onPick(plusDays(30)) }, { label: "In 90 days", fn: () => onPick(plusDays(90)) },
    { label: "On a date", fn: () => setDating(true) }];
  const label = b.ends_at ? fmtDate(b.ends_at) : "No end date";
  return disabled ? <span className="bp-sel fixed">{label}</span>
    : <MenuButton className="bp-sel" label="Ends" items={items}>{label}<I n="down" s /></MenuButton>;
}

function NameVersion({ entry, onClose, onSave }: { entry: HistoryEntry; onClose: () => void; onSave: (n: string | null) => void }) {
  const [v, setV] = useState(entry.name || "");
  return <Modal title={entry.name ? "Rename version" : "Name this version"} onClose={onClose} footer={<>
    {entry.name && <button className="btn ghost" onClick={() => onSave(null)}>Remove name</button>}<span className="grow" />
    <button className="btn" onClick={onClose}>Cancel</button>
    <button className="btn dark" disabled={!v.trim() || v.trim() === entry.name} onClick={() => onSave(v.trim())}>Save</button></>}>
    <label className="fld"><span>Name</span><input className="inp" autoFocus maxLength={120} value={v} placeholder="Sent before management call" onChange={e => setV(e.target.value)}
      onKeyDown={e => { if (e.key === "Enter" && v.trim()) onSave(v.trim()); }} /></label>
    <div className="mute" style={{ fontSize: 12, marginTop: 6 }}>Named versions are kept together and easy to restore. The audience never sees the name.</div>
  </Modal>;
}

function Rename({ name, onClose, onSave }: { name: string; onClose: () => void; onSave: (n: string) => void }) {
  const [v, setV] = useState(name);
  const ok = v.trim().length > 0 && v.trim() !== name;
  return <Modal title="Rename branch" onClose={onClose} footer={<><span className="grow" /><button className="btn" onClick={onClose}>Cancel</button>
    <button className="btn dark" disabled={!ok} onClick={() => onSave(v.trim())}>Rename</button></>}>
    <label className="fld"><span>Name</span><input className="inp" autoFocus maxLength={120} value={v} onChange={e => setV(e.target.value)} onKeyDown={e => { if (e.key === "Enter" && ok) onSave(v.trim()); }} /></label>
    <div className="mute" style={{ fontSize: 12, marginTop: 6 }}>Branch names are never shown to the people on them.</div>
  </Modal>;
}

// ---------------------------------------------------------------- Main's version history (Ram, 16 Nov)
/** "Version history" on Main: the same panel and timeline as a branch's History, over main's versions. A click
 *  shows that version on the page with its changes outlined; Restore this version makes it the new main version
 *  (nothing is deleted); Compare with current opens the version compare. */
export function MainHistoryPanel({ files, preview, onPreview, onClose, onCompare }: {
  files: FileBranches; preview: string | null; onPreview: (e: HistoryEntry | null) => void; onClose: () => void; onCompare: (from: number, to: number) => void }) {
  const act = useAct();
  const [list, setList] = useState<HistoryEntry[] | null>(null), [err, setErr] = useState(""), [busy, setBusy] = useState(false);
  const cur = files.main_version;
  useEffect(() => { let live = true; setErr("");
    branchApi.mainHistory(files.file_id, cur).then(x => { if (live) setList(x); }).catch(e => { if (live) { setList([]); setErr(e?.message || "Could not load the versions"); } });
    return () => { live = false; }; }, [files.file_id, cur]);
  const tones = new Map<string, number>();
  (list || []).forEach(e => { if (e.by && !tones.has(e.by.id)) tones.set(e.by.id, tone(e.by.id)); });
  const firms = files.main.firms.map(f => f.name).join(", ");
  const restore = async (e: HistoryEntry) => {
    setBusy(true);
    const r = await act(() => branchApi.restoreVersion(files.file_id, e.version!), `v${e.version} is being restored as v${cur + 1}. Nothing was deleted.`);
    setBusy(false); if (r) { onPreview(null); branchesChanged(files.file_id); }
  };
  return <aside className="vside bside" aria-label="Version history of Main"><div className="in">
    <div className="bp-h"><BI n="main" /><span className="h2 ell grow">Main</span>
      <button className="btn sm ghost ic" aria-label="Close" title="Close" onClick={onClose}><I n="x" /></button></div>
    <div className="bp-sub">{[`v${cur}`, firms, `${files.main.people.length} ${files.main.people.length === 1 ? "person" : "people"}`].filter(Boolean).join(" · ")}</div>
    <div className="bp-scroll">
      {list === null ? <div className="bp-note">Loading</div> : err ? <div className="bp-note">{err}</div>
        : groups(list).map((g, gi, all) => <div key={g.entries[0].id} className="hgrp">
          {(gi === 0 || all[gi - 1].day !== g.day) && <div className="hday">{g.day}</div>}
          {g.entries.map((e, k) => { const on = preview === e.id;
            return <div key={e.id} className={"hent" + (on ? " on" : "") + (e.live ? " live" : "")}>
              <button className="hbtn" aria-pressed={on} onClick={() => onPreview(on || e.live ? null : e)}>
                {k === 0 ? <span className={"av t" + (e.by ? tones.get(e.by.id) ?? 0 : 0)}>{e.by ? initials(e.by.name) : "S"}</span> : <span className="hgap" />}
                <span className="t"><span className="hline">{k === 0 && <b>{e.by?.name || "Surge"}</b>}{k === 0 ? " " + e.text : e.text.charAt(0).toUpperCase() + e.text.slice(1)}</span>
                  {e.note && <span className="hline" style={{ color: "var(--ink-2)" }}>{e.note}</span>}
                  <small>{hhmm(e.at)}{e.live ? ` · v${e.version} · current` : ` · v${e.version}`}</small></span>
              </button>
              {on && <div className="hacts">
                {e.can_restore && files.can.manage && <button className="btn sm dark" disabled={busy} onClick={() => restore(e)}>Restore this version</button>}
                <button className="btn sm" onClick={() => onCompare(e.version!, cur)}>Compare with current</button>
              </div>}
            </div>; })}
        </div>)}
    </div>
  </div></aside>;
}
