import { ReactNode, useMemo, useState } from "react";
import { api } from "./api";
import { Doc, go } from "./App";
import { ago, Avatar, Empty, fmtDate, I, KINDS, Pill, Skel, useLoad } from "./ui";

export const STAGES = ["Setting up", "Live", "On hold", "Wrapping up"];
export const stageTone = (s?: string) => (s === "Live" || s === "Wrapping up" ? "" : "a") as any;   // words only; live work reads darker
const saved = (k: string, d: string) => { try { return localStorage.getItem(k) || d; } catch { return d; } };
const keep = (k: string, v: string) => { try { localStorage.setItem(k, v); } catch { /* private window */ } };

/** Work waiting on Surge in one room: questions with the last word from outside, uploads to review. */
export const waitingOn = (r: any) => (r.waiting || 0) + (r.to_review || 0);

type Col = { k: string; label: string; w?: number; sort: (r: any) => any; cell: (r: any) => ReactNode; title?: string };
const COLS: Col[] = [
  { k: "name", label: "Room", sort: r => r.name.toLowerCase(), cell: r => <span className="rn">
    <span className="t"><b className="ell">{r.name}</b><small>{KINDS[r.kind] || "Deal room"}{r.portal_deal_id ? ` · ${r.portal_deal_id}` : ""}</small></span></span> },
  { k: "stage", label: "Stage", w: 120, sort: r => STAGES.indexOf(r.stage), cell: r => <Pill tone={stageTone(r.stage)}>{r.stage || "None"}</Pill> },
  { k: "waiting", label: "Waiting on Surge", w: 150, title: "Questions whose last word is from outside Surge, plus uploads to review", sort: r => waitingOn(r),
    cell: r => waitingOn(r) ? <span className="wt">{r.waiting > 0 && <span><I n="msg" s />{r.waiting}</span>}{r.to_review > 0 && <span><I n="inbox" s />{r.to_review}</span>}</span> : <span className="faint">Nothing</span> },
  { k: "files", label: "Files", w: 110, sort: r => r.published, cell: r => <span className="num">{r.published} published<span className="faint"> of {r.files}</span></span> },
  { k: "people", label: "People", w: 120, title: "Inside the room / invited", sort: r => r.people_in,
    cell: r => r.people ? <span className="num">{r.people_in}<span className="faint"> of {r.people} in</span></span> : <span className="faint">None yet</span> },
  { k: "firms", label: "Firms", w: 70, sort: r => r.firms, cell: r => <span className="num">{r.firms || <span className="faint">0</span>}</span> },
  { k: "ending", label: "Access ending", w: 120, title: "People whose access ends in the next 7 days", sort: r => r.ending_soon,
    cell: r => r.ending_soon ? <Pill tone="b">{r.ending_soon} this week</Pill> : <span className="faint">None soon</span> },
  { k: "last", label: "Last activity", w: 120, sort: r => r.last_activity || "", cell: r => <span className="mute">{ago(r.last_activity)}</span> },
  { k: "owner", label: "Created", w: 150, sort: r => r.created_at, cell: r => <span className="mute ell" style={{ display: "block" }}>{fmtDate(r.created_at)}{r.owner ? ` · ${r.owner.split(" ")[0]}` : ""}</span> },
];
const VIEWS: [string, string, (r: any) => boolean][] = [
  ["all", "All rooms", () => true],
  ["attention", "Waiting on Surge", r => waitingOn(r) > 0 || r.ending_soon > 0],
  ["live", "Live", r => r.stage === "Live"],
  ["deal", "Deal rooms", r => r.kind === "deal"],
  ["investor", "Investor rooms", r => r.kind === "investor"],
  ["portfolio", "Portfolio companies", r => r.kind === "portfolio"],
];

/** The staff index of rooms: one row per room with what it takes to run it. */
export function RoomsIndex({ rooms, onNew, top, search }: { rooms: any[] | null; onNew?: () => void; top?: ReactNode; search?: ReactNode }) {
  const [view, setView] = useState(() => saved("vdr:rooms:view", "all"));
  const [q, setQ] = useState(""), [stage, setStage] = useState("");
  const [sort, setSort] = useState<[string, number]>(() => { const [k, d] = saved("vdr:rooms:sort", "last:-1").split(":"); return [k, +d || -1]; });
  const all = rooms || [];
  const rows = useMemo(() => {
    const v = VIEWS.find(x => x[0] === view) || VIEWS[0], col = COLS.find(c => c.k === sort[0]) || COLS[0];
    return all.filter(r => v[2](r) && (!stage || r.stage === stage) && `${r.name} ${r.portal_deal_id || ""}`.toLowerCase().includes(q.toLowerCase()))
      .sort((a, b) => { const x = col.sort(a), y = col.sort(b); return (x > y ? 1 : x < y ? -1 : 0) * sort[1]; });
  }, [all, view, stage, q, sort]);
  const pickView = (k: string) => { setView(k); keep("vdr:rooms:view", k); };
  const sortBy = (k: string) => { const s: [string, number] = [k, sort[0] === k ? -sort[1] : k === "name" ? 1 : -1]; setSort(s); keep("vdr:rooms:sort", s.join(":")); };
  const totals = { waiting: all.reduce((s, r) => s + waitingOn(r), 0), people: all.reduce((s, r) => s + r.people_in, 0), live: all.filter(r => r.stage === "Live").length };

  return <div className="idx">
    {search && <div className="pstop idxs">{search}</div>}
    <div className="idxh">
      <div><h1>Rooms</h1><div className="mute">{all.length} {all.length === 1 ? "room" : "rooms"} · {totals.live} live · {totals.people} outside people inside · {totals.waiting} {totals.waiting === 1 ? "item" : "items"} waiting on Surge</div></div>
      <span className="grow" />{onNew && <button className="btn dark" onClick={onNew}><I n="plus" />New room</button>}
    </div>
    {top && <div className="idxtop">{top}</div>}
    <div className="vtabs">{VIEWS.map(([k, l, f]) => <button key={k} className={view === k ? "on" : ""} onClick={() => pickView(k)}>{l}<span className="n">{all.filter(f).length}</span></button>)}</div>
    <div className="idxbar">
      <label className="find" style={{ width: 260 }}><I n="search" /><input placeholder="Search rooms or deal IDs" value={q} onChange={e => setQ(e.target.value)} /></label>
      <select className="inp sm" value={stage} onChange={e => setStage(e.target.value)} aria-label="Stage"><option value="">Any stage</option>{STAGES.map(s => <option key={s}>{s}</option>)}</select>
      {(q || stage) && <button className="link" onClick={() => { setQ(""); setStage(""); }}>Clear filters</button>}
      <span className="grow" /><span className="mute num">{rows.length} shown</span>
    </div>
    <div className="idxt">
      {rooms === null ? <div className="pagew"><Skel n={6} /></div> : !all.length ? <Empty title="No rooms yet">{onNew ? "Create the first room to start adding documents. A new room starts with no outside access." : "Rooms an admin adds you to appear here."}</Empty> :
        <table className="dt idxtbl"><thead><tr>{COLS.map(c => <th key={c.k} style={{ width: c.w }} title={c.title}>
          <button className={"sh " + (sort[0] === c.k ? "on" : "")} onClick={() => sortBy(c.k)}>{c.label}{sort[0] === c.k && <I n={sort[1] > 0 ? "up" : "down"} s />}</button></th>)}</tr></thead>
          <tbody>{rows.map(r => <tr key={r.id} className="pr" tabIndex={0} onClick={() => go(`room/${r.id}`)} onKeyDown={e => { if (e.key === "Enter") go(`room/${r.id}`); }}>
            {COLS.map(c => <td key={c.k}>{c.cell(r)}</td>)}</tr>)}</tbody></table>}
      {rooms !== null && all.length > 0 && !rows.length && <Empty title="No rooms match">Change the view or clear the filters.</Empty>}
    </div>
  </div>;
}

/** Every open question, in every room, waiting for Surge to answer. Oldest first: it has waited longest. */
export function Inbox({ openDoc, reload, me }: { openDoc: (d: Doc) => void; reload: () => void; me?: any }) {
  const box = useLoad<any[]>(() => api.get("/inbox"), [], "/inbox");
  const [room, setRoom] = useState("");
  const [whose, setWhose] = useState<"all" | "mine" | "none">("all");
  const myId = me?.account?.id;
  const list = (box.data || []).filter(t => (!room || t.room_id === room) && (whose === "all" || (whose === "mine" ? t.assignee_id === myId : !t.assignee_id)));
  const rooms = [...new Map((box.data || []).map(t => [t.room_id, t.room])).entries()];
  const open = (t: any) => t.file_id ? openDoc({ id: t.file_id, name: t.file, roomId: t.room_id, page: t.page_no || undefined, tab: "comments" }) : go(`room/${t.room_id}/comments/${t.id}`);
  return <div className="idx">
    <div className="idxh"><div><h1>Questions</h1><div className="mute">{box.data ? `${box.data.length} waiting for an answer from Surge` : "\u00a0"}</div></div>
      <span className="grow" /><div className="seg">{([["all", "Everyone's"], ["mine", "Mine"], ["none", "No owner"]] as const).map(([k, l]) =>
        <button key={k} className={whose === k ? "on" : ""} onClick={() => setWhose(k)}>{l}</button>)}</div></div>
    <div className="vtabs"><button className={!room ? "on" : ""} onClick={() => setRoom("")}>All rooms<span className="n">{box.data?.length || 0}</span></button>
      {rooms.map(([id, name]) => <button key={id} className={room === id ? "on" : ""} onClick={() => setRoom(id)}>{name}<span className="n">{(box.data || []).filter(t => t.room_id === id).length}</span></button>)}</div>
    <div className="idxt">
      {box.data === null ? <div className="pagew"><Skel n={5} /></div> : !list.length ? <Empty title={whose === "mine" ? "Nothing of yours is waiting" : whose === "none" ? "Every waiting question has an owner" : "Nothing is waiting on Surge"}>{whose === "all" ? "New questions from outside people appear here, across every room." : "Switch to Everyone's to see the rest."}</Empty> :
        <table className="dt idxtbl"><thead><tr><th>From</th><th>Question</th><th style={{ width: 220 }}>Where</th><th style={{ width: 120 }}>Owner</th><th style={{ width: 110 }}>Waiting</th><th style={{ width: 90 }} /></tr></thead>
          <tbody>{list.map(t => <tr key={t.id} className="pr" onClick={() => open(t)}>
            <td style={{ width: 220 }}><span className="who"><Avatar name={t.author} org={t.org} /><span className="t"><span className="ell" style={{ display: "block", fontWeight: 500 }}>{t.author}</span><small>{t.org}</small></span></span></td>
            <td><span className="q2">{t.body}</span>{t.comments > 1 && <small className="faint">{t.comments} messages in thread</small>}</td>
            <td><span className="t"><span className="ell" style={{ display: "block" }}>{t.room}</span><small className="mute ell" style={{ display: "block" }}>{t.file ? `${t.file}${t.page_no ? `, page ${t.page_no}` : ""}` : "Room question"}</small></span></td>
            <td className="mute ell">{t.assignee ? (t.assignee_id === myId ? "You" : t.assignee) : "No owner"}</td>
            <td className="mute">{ago(t.at)}</td><td><button className="btn sm">Answer</button></td></tr>)}</tbody></table>}
    </div>
  </div>;
}
