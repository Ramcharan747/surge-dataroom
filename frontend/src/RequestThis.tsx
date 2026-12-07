// The recipient's side of branches (B13, B14). Package J, 16 Nov 2026. Design: design/prototypes/branches.html
// screens 13 and 14. Outsiders see black boxes only: never See through, never a "Reveal" (Ram, 16 Nov).
//
// B13 Request this: pointing at a black box shows "Request this" above it; it opens "Ask Surge about this" with the
// box attached, and the question goes to Questions (REQUEST_NOTIFIES_OWNER also tells the branch's owner). After
// sending, the box reads "Asked · Surge will reply". The viewer gets it through the branch hook: for someone who
// is not on the team, br.overlay(n) draws the hotspots and br.dialogs the dialog, so Viewer.tsx needs nothing new.
// B14 Being prepared: <BeingPrepared name=... /> is what the viewer shows while a copy is built (202 on open).
import { useEffect, useMemo, useRef, useState } from "react";
import { branchApi, PageRect } from "./branchApi";
import { pct } from "./NeedsUpdate";
import { I, Modal, useAct, useToast } from "./ui";

type Box = PageRect & { id: string };

export function useRequestThis(fileId: string, enabled: boolean) {
  const [boxes, setBoxes] = useState<Box[]>([]), [asked, setAsked] = useState<Set<string>>(new Set());
  const [hot, setHot] = useState<string | null>(null), [asking, setAsking] = useState<Box | null>(null);
  useEffect(() => {
    if (!enabled) { setBoxes([]); return; }
    let live = true;
    branchApi.hidden(fileId).then(d => { if (live) { setBoxes(d.boxes); setAsked(new Set(d.asked)); } }).catch(() => { if (live) setBoxes([]); });
    return () => { live = false; };
  }, [fileId, enabled]);
  return useMemo(() => {
  const overlay = (n: number) => boxes.filter(b => b.page === n).map(b => {
    const done = asked.has(b.id), on = hot === b.id;
    return <div key={b.id} className={"bask" + (on ? " hot" : "")} style={pct(b)} tabIndex={0} role="button" aria-label={done ? "Asked. Surge will reply." : "Request this"}
      onMouseEnter={() => setHot(b.id)} onMouseLeave={() => setHot(h => h === b.id ? null : h)} onFocus={() => setHot(b.id)} onBlur={() => setHot(h => h === b.id ? null : h)}
      onClick={() => { if (!done) setAsking(b); }} onKeyDown={e => { if ((e.key === "Enter" || e.key === " ") && !done) { e.preventDefault(); setAsking(b); } }}>
      {on && <span className={"rqbtn" + (done ? " done" : "")} style={{ left: "50%", bottom: "calc(100% + 8px)", transform: "translateX(-50%)" }}>
        {done ? <><I n="check" s />Asked · Surge will reply</> : <><I n="msg" s />Request this</>}</span>}
    </div>; });
  const dialogs = asking ? <AskDialog box={asking} fileId={fileId} onClose={() => setAsking(null)} onSent={id => { setAsked(s => new Set(s).add(id)); setAsking(null); }} /> : null;
  return { overlay, dialogs };
  }, [boxes, asked, hot, asking, fileId]);
}

function AskDialog({ box, fileId, onClose, onSent }: { box: Box; fileId: string; onClose: () => void; onSent: (id: string) => void }) {
  const [note, setNote] = useState(""), [busy, setBusy] = useState(false);
  const act = useAct(), toast = useToast(), ta = useRef<HTMLTextAreaElement>(null);
  useEffect(() => { ta.current?.focus(); }, []);
  const send = async () => { setBusy(true); const r = await act(() => branchApi.requestThis(fileId, box, note)); setBusy(false);
    if (r) { toast("Sent to Surge. The reply comes to Questions."); onSent(box.id); } };
  return <Modal title="Ask Surge about this" onClose={onClose} className="rqdlg" footer={<><span className="grow" />
    <button className="btn ghost" onClick={onClose}>Cancel</button><button className="btn dark" disabled={busy} onClick={send}>{busy ? <span className="spin" /> : "Send"}</button></>}>
    <div className="mute" style={{ fontSize: 13, marginBottom: 12 }}>Page {box.page} · the box you chose is attached to your question</div>
    <textarea ref={ta} value={note} maxLength={2000} placeholder="What do you need, and why? (optional)" aria-label="Your question" onChange={e => setNote(e.target.value)}
      onKeyDown={e => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) send(); }} />
  </Modal>;
}

/** B14: the copy for this person is being built. No line or branch words: outsiders never see those. */
export function BeingPrepared({ name }: { name?: string }) {
  return <div className="bprep"><div><I n="clock" /><div className="h2">Being prepared</div>
    <div className="sup">Surge is getting {name ? `“${name}”` : "this file"} ready. We will email you when it opens.</div></div></div>;
}
