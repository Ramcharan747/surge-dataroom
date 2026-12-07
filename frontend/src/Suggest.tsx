/** Redaction suggestions in the redaction panel (backend: dataroom/suggest.py, POST /files/{id}/redact/suggest).
 *  Suggestions are dashed outlines on the page until someone accepts them; an accepted one becomes an ordinary
 *  pending redaction box, and nothing is burned in until Apply redaction. Rejected ones are remembered for the file. */
import { useEffect, useRef, useState } from "react";
import { I } from "./ui";

export type SBox = { x: number; y: number; w: number; h: number };
export type SItem = { id: string; kind: string; page: number; text: string; why: string; ocr: boolean; boxes: SBox[]; key: string; th: string; rejected: boolean };
export type SKind = { kind: string; label: string; group: "on" | "review"; validated: boolean };
export type SResult = { version: number; items: SItem[]; kinds: SKind[]; terms: string[]; text: { status: string; waiting: number[]; read: number } };

/** Names for an applied box's reason, for the Apply summary and the activity log. The server sends its own
 *  labels with each Suggest (suggest.KINDS); these are for places that have no Suggest result to hand. */
export const REASON_LABEL: Record<string, string> = {
  term: "Your terms", email: "Emails", phone: "Phone numbers", card: "Card numbers", iban: "IBANs", ssn: "Social Security numbers",
  routing: "Routing numbers", bank: "Bank account numbers", dob: "Dates of birth", id: "Passport and licence numbers", name: "Names",
  address: "Postal addresses", salary: "Salaries", manual: "Marked by hand", find: "Found with Find text",
};
export const reasonsLine = (r: Record<string, number> | undefined) =>
  Object.entries(r || {}).sort((a, b) => b[1] - a[1]).map(([k, n]) => `${REASON_LABEL[k] || k} ${n}`).join(", ");

/** What the panel shows of a match: its first and last characters only. */
export const mask = (t: string) => {
  const s = t.replace(/\s+/g, " ").trim();
  return s.length <= 2 ? s : s[0] + "•".repeat(Math.min(10, Math.max(3, s.length - 2))) + s[s.length - 1];
};
/** Reading order on the page, for J and K. */
export const order = (a: SItem, b: SItem) => a.page - b.page || a.boxes[0].y - b.boxes[0].y || a.boxes[0].x - b.boxes[0].x;

/** One kind's row: the label, how many are left, accept or reject them all, and its items when open. */
function Group({ k, items, accepted, rejected, sel, open, onOpen, onPick, onAccept, onReject, onRestore }: {
  k: SKind; items: SItem[]; accepted: Set<string>; rejected: Set<string>; sel: string | null; open: boolean; onOpen: () => void;
  onPick: (it: SItem) => void; onAccept: (its: SItem[]) => void; onReject: (its: SItem[]) => void; onRestore: (its: SItem[]) => void;
}) {
  const pending = items.filter(i => !accepted.has(i.id) && !rejected.has(i.id));
  const acc = items.filter(i => accepted.has(i.id)).length;
  const selRef = useRef<HTMLDivElement>(null);
  useEffect(() => { if (open && selRef.current) selRef.current.scrollIntoView({ block: "nearest", behavior: "smooth" }); }, [sel, open]);
  return <div className={"sgk" + (open ? " open" : "")}>
    <div className="sgkh">
      <button className="sgkt" onClick={onOpen} aria-expanded={open}><span className="chv"><I n="chev" s /></span>
        <span className="grow ell">{k.label}</span>
        <span className={"num " + (pending.length ? "" : "faint")}>{pending.length || (acc ? `${acc} accepted` : "Done")}</span></button>
      {pending.length > 0 && <>
        <button className="btn sm ic ghost" onClick={() => onAccept(pending)} title={`Accept ${pending.length === 1 ? "it" : `all ${pending.length}`}`} aria-label={`Accept all ${k.label}`}><I n="check" s /></button>
        <button className="btn sm ic ghost" onClick={() => onReject(pending)} title={`Reject ${pending.length === 1 ? "it" : `all ${pending.length}`}`} aria-label={`Reject all ${k.label}`}><I n="x" s /></button></>}
    </div>
    <div className="sgkb"><div>
      {items.map(it => {
        const st = accepted.has(it.id) ? "accepted" : rejected.has(it.id) ? "rejected" : "pending";
        return <div key={it.id} ref={sel === it.id ? selRef : undefined} className={"sgi " + st + (sel === it.id ? " on" : "")}>
          <button className="sgit" onClick={() => onPick(it)} title={it.why + (it.ocr ? ". Read by OCR from a scan: check it on the page." : "")}>
            <span className="mono ell">{mask(it.text)}</span>
            {it.ocr && <span className="sgocr">Scan</span>}
            <span className="grow" /><span className="faint num">p. {it.page}</span></button>
          {st === "pending" ? <>
            <button className="btn sm ic ghost" onClick={() => onAccept([it])} aria-label="Accept" title="Accept (A)"><I n="check" s /></button>
            <button className="btn sm ic ghost" onClick={() => onReject([it])} aria-label="Reject" title="Reject (R)"><I n="x" s /></button></>
            : st === "rejected" ? <button className="btn sm ghost" onClick={() => onRestore([it])}>Restore</button>
            : <span className="faint sgst">Accepted</span>}
        </div>;
      })}
    </div></div>
  </div>;
}

export function SuggestSection({ res, running, run, accepted, rejected, sel, review, setReview, showRejected, setShowRejected,
  onPick, onAccept, onReject, onRestore, terms, addTerm, removeTerm }: {
  res: SResult | null; running: boolean; run: () => void; accepted: Set<string>; rejected: Set<string>; sel: string | null;
  review: boolean; setReview: (on: boolean) => void; showRejected: boolean; setShowRejected: (on: boolean) => void;
  onPick: (it: SItem) => void; onAccept: (its: SItem[]) => void; onReject: (its: SItem[]) => void; onRestore: (its: SItem[]) => void;
  terms: { id: string; term: string }[]; addTerm: (t: string) => Promise<boolean>; removeTerm: (id: string) => void;
}) {
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [term, setTerm] = useState("");
  const selItem = res?.items.find(i => i.id === sel);
  // the group of the selected item opens, so J and K show where they are
  useEffect(() => { if (selItem && !open.has(selItem.kind)) setOpen(o => new Set(o).add(selItem.kind)); }, [selItem?.id]);  // eslint-disable-line
  const toggle = (k: string) => setOpen(o => { const n = new Set(o); n.has(k) ? n.delete(k) : n.add(k); return n; });
  if (!res) return <div className="sgs">
    <div className="sghd"><span className="lbl">Suggestions</span></div>
    <button className="btn grow sgrun" disabled={running} onClick={run}>{running ? <><span className="spin" /> Looking through the pages</> : <><I n="scan" />Suggest</>}</button>
  </div>;
  const visible = (it: SItem) => showRejected || !rejected.has(it.id);
  const groups = (g: "on" | "review") => res.kinds.filter(k => k.group === g)
    .map(k => ({ k, items: res.items.filter(i => i.kind === k.kind && visible(i)) })).filter(x => x.items.length);
  const pendingOf = (pred: (i: SItem) => boolean) => res.items.filter(i => pred(i) && !accepted.has(i.id) && !rejected.has(i.id));
  const validated = new Set(res.kinds.filter(k => k.validated).map(k => k.kind));
  const checked = pendingOf(i => validated.has(i.kind));
  const reviewKinds = new Set(res.kinds.filter(k => k.group === "review").map(k => k.kind));
  const reviewCount = pendingOf(i => reviewKinds.has(i.kind)).length;
  const left = pendingOf(i => !reviewKinds.has(i.kind) || review).length;
  const nRejected = res.items.filter(i => rejected.has(i.id)).length;
  const reading = res.text.status === "queued" || res.text.status === "reading" || res.text.status === "waiting" || res.text.waiting?.length > 0;
  const g = (x: { k: SKind; items: SItem[] }) => <Group key={x.k.kind} k={x.k} items={x.items} accepted={accepted} rejected={rejected} sel={sel}
    open={open.has(x.k.kind)} onOpen={() => toggle(x.k.kind)} onPick={onPick} onAccept={onAccept} onReject={onReject} onRestore={onRestore} />;
  const submit = async () => { const t = term.trim(); if (t.length >= 2 && await addTerm(t)) setTerm(""); };
  return <div className="sgs">
    <div className="sghd"><span className="lbl">Suggestions</span><span className="grow" />
      {running ? <span className="spin" /> : <span className="faint num">{left ? `${left} to review` : "All reviewed"}</span>}</div>
    {reading && <div className="faint sgnote">{res.text.status === "waiting" ? "This version waits for its virus scan before it is read." : "Some pages are still being read. Suggest again in a few minutes for those."}</div>}
    {checked.length > 0 && <button className="btn sm sgall" onClick={() => onAccept(checked)}
      title="Card numbers, IBANs, Social Security and routing numbers: each passed its check (Luhn, mod 97, the SSA rules, the ABA check)">
      <I n="check" s />Accept {checked.length} checked {checked.length === 1 ? "number" : "numbers"}</button>}
    {groups("on").map(g)}
    {!groups("on").length && <div className="faint sgnote">Nothing found{res.terms.length ? "" : ". Add your own terms below"}.</div>}
    <div className="sgrv">
      <button className="sgswrow" role="switch" aria-checked={review} onClick={() => setReview(!review)}>
        <span className="grow">Needs review</span>
        <span className="faint num">{reviewCount ? `${reviewCount}` : ""}</span>
        <span className={"swt" + (review ? " on" : "")}><span /></span></button>
      <div className={"sgrvb" + (review ? " open" : "")}><div>
        <div className="faint sgnote">Names, addresses and salaries. Found by rules, not checked: some will be wrong.</div>
        {groups("review").map(g)}
      </div></div>
    </div>
    <div className="sgterms">
      <div className="lbl">Your terms</div>
      <form className="rfind" onSubmit={e => { e.preventDefault(); submit(); }}>
        <input className="inp" placeholder="A name, customer or codename" value={term} maxLength={200} onChange={e => setTerm(e.target.value)} aria-label="Add a term for this room" />
        <button className="btn" disabled={term.trim().length < 2}>Add</button></form>
      {terms.map(t => <div key={t.id} className="ritem"><span className="grow ell">{t.term}</span>
        <button className="btn sm ic ghost" onClick={() => removeTerm(t.id)} aria-label={`Remove ${t.term}`}><I n="x" s /></button></div>)}
    </div>
    {nRejected > 0 && <button className="link sgrej" onClick={() => setShowRejected(!showRejected)}>{showRejected ? "Hide rejected" : `Show rejected (${nRejected})`}</button>}
  </div>;
}
