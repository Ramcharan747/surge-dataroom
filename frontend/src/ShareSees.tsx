// The Share dialog's "Sees" column (B6). Package J, 16 Nov 2026. Design: design/prototypes/branches.html screen 5.
//
// For a file, every firm and outside person with access gets a "Sees" select next to "Can": Main, or one of the
// file's branches. Choosing a branch for a whole firm moves everyone in it; choosing one for a single person sets
// them apart from their firm (the firm's people then show one per row). Under a firm on a branch, one line offers
// "follow main when it gets a new version" (asks a second team member, as in the branch panel). Branch names are
// never shown to the people on them.
//
// Share.tsx renders these with one import and a few small insertions (listed in DECISIONS.md, package J):
//   <SeesHead fileId={...}>People with access</SeesHead>   the column heads, and widens the dialog when shown
//   <SeesCell fileId={...} group={{ id, name }} />         on a firm row;   <SeesCell fileId={...} person={id} /> on a person row
//   <SeesFollow fileId={...} group={{ id, name }} />       under a firm row
//   <SeesNote fileId={...}>{the dialog's own note}</SeesNote> in the footer
// Each piece shows nothing unless the signed-in person can manage branches on this file (the branch API answers).
import { ReactNode, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { BI, Popover, menuKeys } from "./Branches";
import { audienceName, branchApi, branchesChanged, FileBranches, LineId, Lines, treeOrder } from "./branchApi";
import { I, useAct, useToast } from "./ui";

// ---------------------------------------------------------------- one load per file, shared by every cell
type Got = { tree: FileBranches; lines: Lines } | null;
const cache = new Map<string, { got: Got; failed: boolean; subs: Set<() => void>; loading: boolean }>();
function slot(fileId: string) {
  let s = cache.get(fileId);
  if (!s) { s = { got: null, failed: false, subs: new Set(), loading: false }; cache.set(fileId, s); }
  return s;
}
async function load(fileId: string) {
  const s = slot(fileId); if (s.loading) return; s.loading = true;
  try { const [tree, lines] = await Promise.all([branchApi.list(fileId), branchApi.lines(fileId)]); s.got = { tree, lines }; s.failed = false; }
  catch { s.failed = true; }
  s.loading = false; s.subs.forEach(f => f());
}
function useSees(fileId: string | null | undefined): Got {
  const [, tick] = useState(0);
  useEffect(() => {
    if (!fileId) return;
    const s = slot(fileId), f = () => tick(x => x + 1);
    s.subs.add(f); if (!s.got && !s.failed) load(fileId);
    const re = (e: Event) => { if ((e as CustomEvent).detail?.fileId === fileId) load(fileId); };
    window.addEventListener("vdr:branches", re);
    return () => { s.subs.delete(f); window.removeEventListener("vdr:branches", re); };
  }, [fileId]);
  if (!fileId) return null;
  const g = cache.get(fileId)?.got || null;
  return g && g.tree.can.manage ? g : null;
}

// ---------------------------------------------------------------- the pieces
/** The column heads "People with access · Sees · Can". Widens the Share dialog while the column shows. */
export function SeesHead({ fileId, children }: { fileId?: string | null; children: ReactNode }) {
  const d = useSees(fileId), ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => { const m = ref.current?.closest(".modal"); if (!m) return; m.classList.toggle("wsees", !!d); return () => m.classList.remove("wsees"); }, [!!d]);
  if (!d) return <div ref={ref} className="shh2">{children}</div>;
  return <div ref={ref} className="shh2 shcolh"><span className="grow">{children}</span><span className="sees">Sees</span><span className="shcan">Can</span></div>;
}

type Who = { group?: { id: string; name: string }; person?: string };
/** Where a firm (group) or person sits now. */
function where(d: NonNullable<Got>, w: Who): { line: LineId; name: string; apart: boolean; mixed: boolean } | null {
  if (w.person) {
    const p = d.lines.people.find(x => x.account_id === w.person);
    if (!p) return null;
    return { line: p.line.id, name: p.line.id ? p.line.name : "Main", apart: p.set_apart, mixed: false };
  }
  const f = d.lines.firms.find(x => x.org_id === w.group!.id) || d.lines.firms.find(x => x.name === w.group!.name);
  if (!f) return { line: null, name: "Main", apart: false, mixed: false };
  return { line: f.line?.id ?? null, name: f.mixed ? "Split" : f.line?.id ? f.line.name : "Main", apart: false, mixed: f.mixed };
}

/** The "Sees" select on one row. */
export function SeesCell({ fileId, group, person, everything }: { fileId?: string | null; everything?: boolean } & Who) {
  const d = useSees(fileId), act = useAct(), toast = useToast();
  const [open, setOpen] = useState(false);
  const btn = useRef<HTMLButtonElement>(null);
  const close = useCallback(() => setOpen(false), []);
  if (!d || !fileId) return null;
  if (everything) return <span className="sees"><span className="seesb fixed">Everything</span></span>;   // the team
  const at = where(d, { group, person });
  if (!at) return <span className="sees"><span className="seesb fixed">Main</span></span>;
  const label = person ? d.lines.people.find(x => x.account_id === person)?.name || "" : group!.name;
  const pick = async (l: LineId) => {
    close();
    const target = person ? { account_id: person } : { group_id: group!.id };
    const lines = await act(() => branchApi.place(fileId, target, l));
    if (!lines) return;
    const b = l ? d.tree.branches.find(x => x.id === l) : null;
    toast(`${label} ${person ? "sees" : "see"} ${b ? b.name : "Main"} now.${person && l ? " Set apart from their firm." : ""}`);
    branchesChanged(fileId);
  };
  const newFor = () => {
    close();
    const ev = new CustomEvent("vdr:newbranch", { detail: { fileId, from: null, for: person ? { account_id: person, name: label } : { group_id: group!.id, name: label }, handled: false } });
    window.dispatchEvent(ev);
    if (!(ev.detail as any).handled) toast(`Open the file and choose Redact to make a branch for ${label}.`);
  };
  return <span className="sees">
    <button ref={btn} className={"seesb" + (open ? " open" : "")} aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen(o => !o)} title={`What ${label} sees`}>
      {at.line ? <BI n="branch" s className="br" /> : null}<span className="ell">{at.line ? at.name : at.mixed ? "Split" : `Main · v${d.tree.main_version}`}</span><I n="down" s /></button>
    {open && <Popover anchor={btn.current} onClose={close} width={300} label={`${label} sees`}>
      <div onKeyDown={menuKeys}>
        <div className="mh">{label} {person ? "sees" : "see"}</div>
        <Opt cur={at.line === null && !at.mixed} icon={<BI n="main" />} title={`Main · v${d.tree.main_version}`} sub={d.tree.main.firms.map(f => f.name).join(", ") || "Everyone with access"} onPick={() => pick(null)} />
        {d.tree.branches.length > 0 && <hr />}
        {treeOrder(d.tree.branches).map(({ b }) => <Opt key={b.id} cur={at.line === b.id} icon={<BI n="branch" />} title={b.name}
          sub={`${b.base_version ? `On v${b.base_version}` : "Not published yet"} · ${b.parent_id ? `inside ${d.tree.branches.find(x => x.id === b.parent_id)?.name}` : audienceName(b)}`} onPick={() => pick(b.id)} />)}
        <hr />
        <Opt icon={<I n="plus" />} title={`New branch for ${label}`} sub="Mark the words to hold back in Redact" onPick={newFor} />
      </div></Popover>}
  </span>;
}
function Opt({ cur, icon, title, sub, onPick }: { cur?: boolean; icon: ReactNode; title: string; sub: string; onPick: () => void }) {
  return <button className={"bmi" + (cur ? " cur" : "")} role="menuitemradio" aria-checked={!!cur} data-row onClick={onPick}>
    {icon}<span className="mt"><span className="ell">{title}</span><small className="ell">{sub}</small></span>{cur && <I n="check" s />}</button>;
}

/** Under a firm on a branch: follow main, asked of a second team member (Follow main approval is unchanged). */
export function SeesFollow({ fileId, group }: { fileId?: string | null; group: { id: string; name: string } }) {
  const d = useSees(fileId), act = useAct();
  if (!d || !fileId) return null;
  const at = where(d, { group });
  const b = at?.line ? d.tree.branches.find(x => x.id === at.line) : null;
  if (!b) return null;
  const f = b.follow, asked = !f.on && !!f.asked;
  const flip = () => act(() => branchApi.follow(b.id, !(f.on || asked)), f.on || asked ? `${b.name} stays on v${b.base_version} when main changes.` : "Asked a second team member to approve following main").then(r => { if (r) branchesChanged(fileId); });
  return <div className="fmline">
    <button className="l1" role="checkbox" aria-checked={f.on || asked} onClick={flip}><span className={"bcb" + (f.on || asked ? " on" : "")}>{(f.on || asked) && <I n="check" />}</span>
      <span>{b.name}: follow main when it gets a new version</span></button>
    {asked && <div className="l2"><I n="clock" s /><span>{f.asked!.by.id === d.tree.me ? "Waiting for a second team member" : `${f.asked!.by.name} asked. Needs a second team member.`}</span>
      {f.you_can_approve && <><span className="grow" /><button className="btn sm dark" onClick={() => act(() => branchApi.followApprove(b.id), `${b.name} now follows main.`).then(r => { if (r) branchesChanged(fileId); })}>Approve</button></>}</div>}
    {f.on && <div className="l2"><I n="check" s /><span>Approved{f.approved ? ` by ${f.approved.by.name}` : ""}. New main versions carry over; lost marks hold it back.</span></div>}
  </div>;
}

/** The footer note: while the column shows, it says branch names stay with the team; else the dialog's own note. */
export function SeesNote({ fileId, children }: { fileId?: string | null; children: ReactNode }) {
  const d = useSees(fileId);
  return d ? <span className="shonly">Branch names are never shown to the people on them.</span> : <>{children}</>;
}
