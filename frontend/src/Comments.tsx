import { KeyboardEvent, MouseEvent as RMouseEvent, ReactNode, RefObject, TouchEvent as RTouchEvent, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api } from "./api";
import { go } from "./App";
import {
  ago, ActionSheet, Alert, Avatar, Empty, filterCount, FilterGroup, FilterSheet, FilterValue, FirmIcon, fmtDate, goBack, I, initials, MenuButton, MenuItem,
  Screen, Segmented, Sheet, SheetButton, Skel, useAct, useLoad, may, usePhone, usePushed, whenSettled,
} from "./ui";

/** Who can read a thread, in plain words. Staff see this on every thread so nothing is shared by accident. */
export const visLabel = (t: any) => t.visibility === "internal" ? "Surge only" : t.visibility === "all" ? "Everyone with access"
  : t.visibility === "group" ? (t.vis_group || "A group") : (t.vis_org || "One firm");
export const needsReply = (t: any) => !t.resolved_at && t.comments?.length > 0 && !t.comments[t.comments.length - 1].staff;
const lastOf = (t: any) => t.comments?.[t.comments.length - 1];
/** New to me: someone else wrote after I last looked. */
export const isUnread = (t: any) => { const l = lastOf(t); return !!l && !l.mine && (!t.read_at || new Date(l.at) > new Date(t.read_at)); };
const canReplyTo = (t: any, staff: boolean) => staff || t.visibility === "org";   // a thread shared with a whole group is read-only outside Surge

const day = (iso: string) => { const d = new Date(iso), n = new Date(); const y = new Date(n); y.setDate(n.getDate() - 1);
  return d.toDateString() === n.toDateString() ? "Today" : d.toDateString() === y.toDateString() ? "Yesterday" : fmtDate(iso); };
const clock = (iso: string) => new Date(iso).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });

/** A conversation as people read one: messages by the same person close together share one header,
 *  days are marked, new messages are marked, and a long middle folds away until asked for. */
export function Messages({ t, tail = 8 }: { t: any; tail?: number }) {
  const cs: any[] = t.comments || [];
  const [all, setAll] = useState(false);
  const firstNew = cs.findIndex(c => !c.mine && t.read_at && new Date(c.at) > new Date(t.read_at));
  let from = Math.max(1, cs.length - tail);
  if (firstNew > 0) from = Math.min(from, firstNew);       // never fold away something unread
  const folded = !all && from > 2 ? from - 1 : 0;
  const shown = folded ? [cs[0], ...cs.slice(from)] : cs;
  const out: ReactNode[] = [];
  shown.forEach((c, k) => {
    const prev = k ? shown[k - 1] : null;
    if (folded && k === 1) out.push(<button key="fold" className="mfold" onClick={() => setAll(true)}>
      <span>Show {folded} earlier {folded === 1 ? "reply" : "replies"}</span></button>);
    if (!prev || day(prev.at) !== day(c.at)) out.push(<div key={"d" + c.id} className="mday"><span>{day(c.at)}</span></div>);
    if (cs.indexOf(c) === firstNew && firstNew > 0) out.push(<div key="new" className="mnew"><span>New</span></div>);
    const joined = prev && !(folded && k === 1) && prev.author === c.author && day(prev.at) === day(c.at)
      && new Date(c.at).getTime() - new Date(prev.at).getTime() < 10 * 60000 && cs.indexOf(c) !== firstNew;
    out.push(<div key={c.id} className={"msg " + (joined ? "j" : "") + (c.staff ? " s" : "")}>
      {joined ? <span className="mt" title={new Date(c.at).toLocaleString("en-GB")}>{clock(c.at)}</span> : <Avatar name={c.author || "?"} org={c.staff ? "Surge Private Equity" : c.org} sm />}
      <div className="mb">{!joined && <div className="mh"><b>{c.mine ? "You" : c.author}</b><span className="mo">{c.staff ? "Surge" : c.org}</span>{c.internal && <span className="mint">Surge only</span>}
        <span className="faint" title={new Date(c.at).toLocaleString("en-GB")}>{clock(c.at)}</span></div>}
        <div className="tht">{c.body}</div></div></div>);
  });
  return <div className="msgs">{out}</div>;
}

/** Reply box: grows with the text; Enter sends, Shift+Enter starts a new line. */
function Reply({ t, staff, onSent, autoFocus }: { t: any; staff: boolean; onSent: () => void; autoFocus?: boolean }) {
  const [text, setText] = useState(""), [busy, setBusy] = useState(false);
  const act = useAct(), ref = useRef<HTMLTextAreaElement>(null);
  useLayoutEffect(() => { const el = ref.current; if (el) { el.style.height = "auto"; el.style.height = Math.min(el.scrollHeight, 200) + "px"; } }, [text]);
  useEffect(() => { if (autoFocus) ref.current?.focus({ preventScroll: true }); }, [t.id, autoFocus]);
  const send = async () => {
    if (!text.trim() || busy) return;
    setBusy(true);
    const ok = await act(() => api.post(`/threads/${t.id}/comments`, { body: text.trim() }));
    setBusy(false);
    if (ok) { setText(""); onSent(); }
  };
  const key = (e: KeyboardEvent) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(); } };
  const internal = t.visibility === "internal";
  return <div className={"rply " + (internal ? "int" : "")}>
    <textarea ref={ref} rows={1} value={text} onChange={e => setText(e.target.value)} onKeyDown={key} aria-label="Reply"
      placeholder={!staff ? "Reply to Surge" : internal ? "Add to this internal note" : `Reply to ${visLabel(t)}`} />
    <button className="btn sm dark" disabled={!text.trim() || busy} onClick={send}>{busy ? <span className="spin" /> : "Send"}</button>
  </div>;
}

/** A thread as a compact card, used beside a document where space is narrow. */
export function ThreadCard({ t, staff, answer = true, onChange, onOpen }: { t: any; staff: boolean; answer?: boolean; fileName?: string; onChange: () => void; onOpen?: () => void }) {
  const act = useAct();
  const internal = t.visibility === "internal";
  useEffect(() => { if (isUnread(t)) api.post(`/threads/${t.id}/read`).catch(() => {}); }, [t.id]);
  return <div id={"th-" + t.id} className={"th " + (internal ? "int " : "") + (t.resolved_at ? "done" : "")}>
    <div className="thv">{staff && <span className="vt ell" title={internal ? "Only Surge can read this" : `Shared with ${visLabel(t)}`}><I n={internal ? "lock" : "users"} s />{visLabel(t)}</span>}
      {t.page_no && onOpen && <button className="link pgl" onClick={onOpen}>Page {t.page_no}</button>}
      <span className="grow" />{t.resolved_at ? <span className="faint">Resolved</span>
        : staff && answer && <button className="link pgl" onClick={async () => { if (await act(() => api.post(`/threads/${t.id}/resolve`), "Resolved.")) onChange(); }}>Resolve</button>}</div>
    <Messages t={t} tail={3} />
    {!t.resolved_at && answer && (canReplyTo(t, staff) ? <div className="tha"><Reply t={t} staff={staff} onSent={onChange} /></div>
      : <div className="faint" style={{ fontSize: 12, marginTop: 8 }}>An announcement from Surge. To ask about it, start your own question.</div>)}
  </div>;
}

export function Composer({ roomId, staff, fileId, page, orgs, groups, myOrg, onPosted, big }:
  { roomId: string; staff: boolean; fileId?: string; page?: number; orgs?: any[]; groups?: any[]; myOrg?: string; onPosted: (id?: string) => void; big?: boolean }) {
  const [text, setText] = useState("");
  const [vis, setVis] = useState("internal");
  const act = useAct();
  const [kind, id] = vis.split(":");
  const target = kind === "org" ? orgs?.find(o => o.id === id)?.name : kind === "group" ? groups?.find(g => g.id === id)?.name : kind === "all" ? "everyone" : "";
  const hint = !staff ? `Goes to Surge and your colleagues at ${myOrg}. People at other firms cannot see it.`
    : kind === "internal" ? "Only Surge staff will see this."
      : kind === "org" ? `Everyone at ${target} with access will see this. Other firms will not.`
        : kind === "group" ? `Everyone in ${target} will see this, across all their firms. They can read it but not reply.`
          : "Everyone with access to this room will see this.";
  const post = async () => {
    if (!text.trim()) return;
    const body: any = { body: text.trim(), file_id: fileId || null, page_no: fileId ? page || null : null, visibility: kind };
    if (kind === "org") body.vis_org_id = id;
    if (kind === "group") body.vis_group_id = id;
    const r = await act(() => api.post(`/rooms/${roomId}/threads`, body), !staff ? "Sent to Surge." : kind === "internal" ? "Internal note saved." : `Posted to ${target}.`);
    if (r) { setText(""); onPosted(r.id); }
  };
  return <div className={"cmp " + (big ? "big " : "") + (staff ? (kind === "internal" ? "int" : "shared") : "")}>
    <textarea value={text} autoFocus={big} onChange={e => setText(e.target.value)} aria-label="Comment"
      onKeyDown={e => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) post(); }}
      placeholder={staff ? (fileId && page ? `Note or message about page ${page}` : "Note or message about this room") : (fileId && page ? `Ask Surge about page ${page}` : "Ask Surge a question")} />
    <div className="row">
      {staff && <select className="inp" style={{ height: 28, maxWidth: 190 }} value={vis} onChange={e => setVis(e.target.value)} aria-label="Who can see this">
        <option value="internal">Surge only</option>
        {(orgs || []).map(o => <option key={o.id} value={`org:${o.id}`}>{o.name}</option>)}
        {(groups || []).map(g => <option key={g.id} value={`group:${g.id}`}>Group: {g.name}</option>)}
        <option value="all">Everyone with access</option></select>}
      <span className="grow" />
      <button className="btn sm dark" onClick={post}>{!staff ? "Send to Surge" : kind === "internal" ? "Save internal note" : `Post to ${target}`}</button>
    </div>
    <div className="hint">{hint}</div>
  </div>;
}

type Filter = "reply" | "open" | "mine" | "resolved" | "all";

type TabProps = { room: any; me: any; threads: any[]; reload: () => void; openDoc: (fileId: string, page?: number) => void; focus?: string; loading?: boolean };
/** The room's Comments (staff) or Questions (outside people) tab: a two-pane inbox on a computer,
 *  a messenger on a phone (conversation list, then a pushed thread). */
export function CommentsTab(p: TabProps) {
  return usePhone() ? <PhoneComments {...p} /> : <DeskComments {...p} />;
}

/** Comments and questions as an inbox: a searchable list on the left, one conversation at a time on
 *  the right. It stays usable at hundreds of threads and at long back-and-forths. */
function DeskComments({ room, me, threads, reload, openDoc, focus, loading }: TabProps) {
  const staff = room.is_staff, rid = room.room.id, myId = me.account.id;
  const act = useAct();
  const [f, setF] = useState<Filter>("open");
  const [q, setQ] = useState("");
  const [who, setWho] = useState<string>("");            // a firm, "internal" or "" for any
  const [writing, setWriting] = useState(false);
  const [seen, setSeen] = useState<Record<string, string>>({});   // read marks made on this screen, until the next load
  const answer = staff ? may(room.can, "questions.answer") : room.can_ask !== false;     // outside: their group may comment and ask (012)
  // who can own a thread: people on the team who work in this room and may answer questions
  const team = useLoad<any>(() => staff && answer ? api.get(`/rooms/${rid}/team`) : Promise.resolve({ people: [] }), [staff, answer, rid], staff && answer ? `/rooms/${rid}/team` : null);
  const files: Record<string, string> = useMemo(() => Object.fromEntries(room.files.map((x: any) => [x.id, x.name])), [room.files]);
  const list = threads.map(t => seen[t.id] ? { ...t, read_at: seen[t.id] } : t);
  const at = (t: any) => new Date(lastOf(t)?.at || t.created_at).getTime();
  const counts = { reply: list.filter(needsReply).length, open: list.filter(t => !t.resolved_at).length, mine: list.filter(t => !t.resolved_at && t.assignee_id === myId).length };
  const needle = q.trim().toLowerCase();
  const shown = list.filter(t => f === "all" || (f === "reply" ? needsReply(t) : f === "open" ? !t.resolved_at : f === "mine" ? !t.resolved_at && t.assignee_id === myId : !!t.resolved_at))
    .filter(t => !who || (who === "internal" ? t.visibility === "internal" : t.vis_org_id === who))
    .filter(t => !needle || (t.comments || []).some((c: any) => `${c.body} ${c.author} ${c.org}`.toLowerCase().includes(needle)) || (t.file_id && files[t.file_id]?.toLowerCase().includes(needle)))
    .sort((a, b) => f === "reply" ? at(a) - at(b) : at(b) - at(a));   // waiting longest first when answering
  // a link to a thread that the current filter hides shows everything instead
  useEffect(() => { if (focus && threads.some(t => t.id === focus) && !shown.some(t => t.id === focus)) { setF("all"); setWho(""); setQ(""); } }, [focus, threads.length]);
  const cur = list.find(t => t.id === focus) || (!writing ? shown[0] : undefined);
  useEffect(() => {
    if (!cur || !isUnread(cur)) return;
    const now = new Date().toISOString();
    api.post(`/threads/${cur.id}/read`).then(() => setSeen(s => ({ ...s, [cur.id]: now }))).catch(() => {});
  }, [cur?.id, cur && lastOf(cur)?.id]);
  useEffect(() => { setSeen({}); }, [threads]);
  const pick = (id: string) => { setWriting(false); go(`room/${rid}/comments/${id}`); };
  const firms = (room.orgs || []) as any[];
  const segs: [Filter, string, number?][] = staff
    ? [["reply", "Needs reply", counts.reply], ["open", "Open"], ["mine", "Mine", counts.mine], ["resolved", "Resolved"], ["all", "All"]]
    : [["open", "Open"], ["resolved", "Resolved"], ["all", "All"]];
  const people = (team.data?.people || []).filter((p: any) => p.status !== "disabled" && p.can_answer);

  return <div className="inbox">
    <div className="tlist">
      <div className="tlh">
        <label className="find grow"><I n="search" /><input placeholder={staff ? "Search comments" : "Search questions"} value={q} onChange={e => setQ(e.target.value)} /></label>
{staff && <MenuButton className={"tlw " + (who ? "on" : "")} label="Filter by who can read it" items={[{ label: "All threads", fn: () => setWho("") }, { label: "Surge only", icon: "lock", fn: () => setWho("internal") },
          ...(firms.length ? ["-" as const] : []), ...firms.map(o => ({ label: o.name, icon: "users", fn: () => setWho(o.id) }))]}>
          <I n="users" s />{who && <span className="ell">{who === "internal" ? "Surge only" : firms.find(o => o.id === who)?.name}</span>}</MenuButton>}
        {answer && <button className="btn sm dark" onClick={() => { setWriting(true); go(`room/${rid}/comments`); }}><I n="plus" s />{staff ? "New" : "Ask"}</button>}
      </div>
      <div className="tlf">{segs.map(([k, l, n]) => <button key={k} className={f === k ? "on" : ""} onClick={() => setF(k)}>{l}{n ? <span className="n">{n}</span> : null}</button>)}

      </div>
      <div className="tlb">
        {loading ? <Skel kind="thread" n={6} /> : shown.map(t => { const first = t.comments?.[0], last = lastOf(t), un = isUnread(t), n = t.comments?.length || 0;
          return <button key={t.id} className={"trow " + (cur?.id === t.id && !writing ? "on " : "") + (un ? "un" : "")} onClick={() => pick(t.id)}>
            <Avatar name={last?.author || "?"} org={last?.staff ? "Surge Private Equity" : last?.org} sm />
            <span className="t">
              <span className="l1"><span className="ell">{last?.mine ? "You" : last?.author}{n > 1 && <span className="faint"> · {n}</span>}</span><span className="tm">{ago(last?.at)}</span></span>
              <span className="l2">{first?.body}</span>
              <span className="l3">{staff && <span className={"vt " + (t.visibility === "internal" ? "int" : "")}><I n={t.visibility === "internal" ? "lock" : "users"} s />{visLabel(t)}</span>}
                <span className="ell">{t.file_id ? `${(files[t.file_id] || "Document").replace(/\.pdf$/i, "")}${t.page_no ? `, p. ${t.page_no}` : ""}` : "Room"}</span>
                <span className="grow" />
                {staff && t.assignee && <span className="asg" title={`Owned by ${t.assignee}`}>{initials(t.assignee)}</span>}
                {t.resolved_at ? <I n="check" s /> : staff && needsReply(t) ? <span className="wt">Waiting</span> : null}</span>
            </span>{un && <span className="ud" aria-label="New" />}</button>; })}
        {!loading && !shown.length && <div className="tempty"><b>{needle ? "Nothing matches" : f === "reply" ? "Nothing is waiting for Surge" : f === "mine" ? "Nothing is assigned to you" : threads.length ? "Nothing here" : staff ? "No comments yet" : "No questions yet"}</b>
          <span>{needle ? "Try other words, or All." : !threads.length ? (staff ? "Write a note or message with New, or comment on a page inside a document." : "Ask Surge here, or open a document and ask about a page.") : "Try another filter."}</span></div>}
      </div>
    </div>
    <div className="conv">
      {loading ? <div className="cvb"><Skel n={4} /></div> : !answer && !cur ? <Empty title="Pick a thread to read it" />
        : (writing && answer) || !cur ? <div className="cnew">
        <div className="h2" style={{ marginBottom: 4 }}>{staff ? "New note or message" : "Ask Surge"}</div>
        <div className="mute" style={{ marginBottom: 14 }}>{staff ? "About the whole room. To comment on a page, open the document." : "About the whole room. To ask about a page, open the document and ask there."}</div>
        <Composer big roomId={rid} staff={staff} orgs={room.orgs} groups={room.groups} myOrg={me.account.org} onPosted={id => { setWriting(false); reload(); if (id) go(`room/${rid}/comments/${id}`); }} />
      </div> : <>
        <div className="cvh">
          <div className="grow">
            <div className="cvt">{cur.comments?.[0]?.body}</div>
            <div className="cvm">{staff && <span className={"vt " + (cur.visibility === "internal" ? "int" : "")}><I n={cur.visibility === "internal" ? "lock" : "users"} s />{cur.visibility === "internal" ? "Surge only" : `Shared with ${visLabel(cur)}`}</span>}
              {cur.file_id && files[cur.file_id] ? <button className="link" onClick={() => openDoc(cur.file_id, cur.page_no || 1)}><I n="pdf" s />{files[cur.file_id].replace(/\.pdf$/i, "")}{cur.page_no ? `, page ${cur.page_no}` : ""}</button> : <span>About the room</span>}
              <span>Started {fmtDate(cur.created_at)}</span>{cur.resolved_at && <span>Resolved {fmtDate(cur.resolved_at)}</span>}</div>
          </div>
          {staff && answer && <MenuButton className={"btn sm " + (cur.assignee ? "" : "ghost")} label="Owner" items={[...people.map((p: any) => ({ label: p.id === myId ? `${p.name} (you)` : p.name, fn: async () => { if (await act(() => api.post(`/threads/${cur.id}/assign`, { account_id: p.id }), `${p.id === myId ? "You own" : p.name + " owns"} this thread.`)) reload(); } })),
            ...(cur.assignee ? ["-" as const, { label: "No owner", fn: async () => { if (await act(() => api.post(`/threads/${cur.id}/assign`, { account_id: null }))) reload(); } }] : [])]}>
            {cur.assignee ? <><span className="asg">{initials(cur.assignee)}</span>{cur.assignee_id === myId ? "You" : cur.assignee.split(" ")[0]}</> : <><I n="userplus" s />Assign</>}</MenuButton>}
          {staff && answer && (cur.resolved_at ? <button className="btn sm" onClick={async () => { if (await act(() => api.post(`/threads/${cur.id}/reopen`))) reload(); }}>Reopen</button>
            : <button className="btn sm" onClick={async () => { if (await act(() => api.post(`/threads/${cur.id}/resolve`), "Resolved.")) reload(); }}><I n="check" s />Resolve</button>)}
        </div>
        <ConvBody key={cur.id} t={cur} />
        {cur.resolved_at ? <div className="cvx">{staff ? "Resolved. Reopen it to reply." : "Surge marked this resolved. Ask a new question if you need more."}</div>
          : !answer ? null : canReplyTo(cur, staff) ? <div className="cvr"><Reply t={cur} staff={staff} onSent={reload} autoFocus={!!focus} />
            <div className="hint">{!staff ? "Surge and your colleagues see replies." : cur.visibility === "internal" ? "Only Surge sees this." : `${visLabel(cur)} will see your reply.`}</div></div>
          : <div className="cvx">An announcement from Surge. To ask about it, start your own question.</div>}
      </>}
    </div>
  </div>;
}

/** The scrolling part of a conversation. Opens at the newest message, and stays there as replies arrive. */
function ConvBody({ t }: { t: any }) {
  const ref = useRef<HTMLDivElement>(null), n = t.comments?.length || 0;
  const [mark] = useState(t.read_at);          // the "New" line stays where it was while the conversation is open
  useLayoutEffect(() => { const el = ref.current; if (el) el.scrollTop = el.scrollHeight; }, [n]);
  return <div className="cvb" ref={ref}><Messages t={{ ...t, read_at: mark }} /></div>;
}

// ================================================================ phone: a messenger (docs/PHONE.md 10)
// Phone only. Ram, 14 Nov: "this is not how a messenger UI looks". Built to the Figma frames (design/figma/PHONE_SPEC.md
// section 9) with Ram's review on top: no swipe cells (a long-press menu over the row, and the thread's ⋯), Surge-only
// notes as tinted note cards (Intercom, Front), never dashed, and a Reply | Note switch where a note is possible.
// Patterns: WhatsApp and Messages on iOS (~/Work/surge-dataroom-briefs/phone-patterns.md, section 5).

/** When a message was sent, as a messenger lists it: the time today, then "Yesterday", the weekday, the date. */
export const stamp = (iso?: string | null) => {
  if (!iso) return "";
  const d = new Date(iso), n = new Date();
  const days = Math.round((new Date(n.toDateString()).getTime() - new Date(d.toDateString()).getTime()) / 864e5);
  return days <= 0 ? clock(iso) : days === 1 ? "Yesterday" : days < 7 ? d.toLocaleDateString("en-GB", { weekday: "short" }) : d.toLocaleDateString("en-GB", { day: "numeric", month: "short" });
};
const first = (name?: string) => (name || "").split(" ")[0];
/** A person's avatar; Surge people in navy, as in the frames. */
export const PersonAv = ({ c }: { c: any }) => c?.staff ? <span className="av surge">{initials(c.author || "Surge")}</span> : <Avatar name={c?.author || "?"} org={c?.org} />;
/** The row and title of a conversation: who spoke last, and their firm ("Surge" for Surge people). */
function speaker(t: any) {
  const l = lastOf(t) || t.comments?.[0];
  if (!l) return { name: "", org: "", av: <span className="av tkic"><I n="msg" /></span> };
  return { name: l.mine ? "You" : l.author || "Surge", org: l.mine ? "" : l.staff ? "Surge" : l.org || "", av: <PersonAv c={l} /> };
}
/** Who started it, for the thread's title: the asking person and firm. */
function asker(t: any) {
  const c = t.comments?.[0];
  if (!c) return { name: visLabel(t), org: "" };
  return { name: c.mine ? "You" : c.author || "Surge", org: c.mine ? "" : c.staff ? "Surge" : c.org || "" };
}
const fileWhere = (t: any, files: Record<string, string>) => {
  if (!t.file_id && !t.file) return "";
  const name = files[t.file_id] || t.file;           // the app inbox has no file names: then the page alone
  return name ? `${name.replace(/\.pdf$/i, "")}${t.page_no ? `, p. ${t.page_no}` : ""}` : t.page_no ? `Page ${t.page_no}` : "A document";
};
/** Who can read a conversation, as one sentence. */
const seesOf = (t: any, staff: boolean, myOrg?: string) => !staff ? `Surge and your colleagues${myOrg ? ` at ${myOrg}` : ""} can read this conversation. Other firms cannot.`
  : t.visibility === "internal" ? "Only Surge can read this. Nobody outside Surge sees it."
    : t.visibility === "org" ? `Surge and everyone at ${t.vis_org || "the firm"} with access can read this. Other firms cannot.`
      : t.visibility === "group" ? `Everyone in ${t.vis_group || "the group"} can read this, across their firms. They cannot reply.` : "Everyone with access to this room can read this.";

// ---------------------------------------------------------------- long press: an iOS menu over the row
type RowAction = { label: string; icon: string; danger?: boolean; fn: () => void };
function useLongPress(open: () => void) {
  const timer = useRef(0), at = useRef<{ x: number; y: number } | null>(null), fired = useRef(false);
  const cancel = () => { clearTimeout(timer.current); at.current = null; };
  return {
    handlers: {
      onTouchStart: (e: RTouchEvent) => { fired.current = false; const p = e.touches[0]; at.current = { x: p.clientX, y: p.clientY };
        timer.current = window.setTimeout(() => { fired.current = true; (navigator as any).vibrate?.(8); open(); }, 450); },
      onTouchMove: (e: RTouchEvent) => { const s = at.current, p = e.touches[0]; if (s && Math.hypot(p.clientX - s.x, p.clientY - s.y) > 8) cancel(); },
      onTouchEnd: cancel, onTouchCancel: cancel,
      onContextMenu: (e: RMouseEvent) => { e.preventDefault(); cancel(); fired.current = true; open(); },
    },
    wasLong: () => { const f = fired.current; fired.current = false; return f; },
  };
}
/** The row lifted over a blurred screen with a rounded menu under it (above it near the bottom), as iOS
 *  context menus do. Back, a tap outside or an item closes it. */
function RowMenu({ row, items, onClose }: { row: HTMLElement; items: RowAction[]; onClose: () => void }) {
  const cb = useRef(onClose); cb.current = onClose;
  const pop = usePushed(true, () => { cb.current(); }, true);
  const lay = useRef<HTMLDivElement>(null), lift = useRef<HTMLDivElement>(null);
  const r = row.getBoundingClientRect(), h = window.visualViewport?.height || innerHeight;
  const below = r.bottom + 12 + items.length * 48 < h - 24;
  useLayoutEffect(() => {
    const c = row.cloneNode(true) as HTMLElement; c.removeAttribute("id"); c.setAttribute("aria-hidden", "true"); c.classList.add("lifted");
    lift.current?.appendChild(c);
    const n = requestAnimationFrame(() => lay.current?.classList.add("in"));
    return () => cancelAnimationFrame(n);
  }, [row]);
  const close = (fn?: () => void) => { pop(); cb.current(); if (fn) whenSettled(fn); };
  return createPortal(<div ref={lay} className="tkcm" onClick={() => close()}>
    <div ref={lift} className="tkcm-row" style={{ top: Math.max(8, r.top), left: r.left + 8, width: r.width - 16 }} />
    <div className="tkcm-m" role="menu" style={{ left: r.left + 8, ...(below ? { top: Math.max(8, r.top) + r.height + 8 } : { bottom: h - r.top + 8 }) }} onClick={e => e.stopPropagation()}>
      {items.map(it => <button key={it.label} role="menuitem" className={"tkcm-i" + (it.danger ? " d" : "")} onClick={() => close(it.fn)}><span>{it.label}</span><I n={it.icon} /></button>)}
    </div>
  </div>, document.body);
}

/** One conversation in a list: unread dot, avatar, "Name · Firm" and the time, the last message on two lines,
 *  then a quiet line of where it is. A long press opens the row's menu. */
export function ConvRow({ av, name, org, at, text, where, file, marks, unread, onClick, menu }: {
  av: ReactNode; name: string; org?: string; at?: string; text: ReactNode; where?: string; file?: boolean; marks?: ReactNode; unread?: boolean; onClick: () => void; menu?: RowAction[] }) {
  const ref = useRef<HTMLButtonElement>(null), [open, setOpen] = useState(false);
  const lp = useLongPress(() => { if (menu?.length) setOpen(true); });
  return <>
    <button ref={ref} className={"tkrow" + (unread ? " un" : "")} onClick={() => { if (!lp.wasLong()) onClick(); }} {...(menu?.length ? lp.handlers : {})}>
      {unread && <span className="tkud" aria-label="New" />}
      {av}
      <span className="tkr">
        <span className="tkl1"><span className="tkn"><b>{name}</b>{org ? <span className="tko"> · {org}</span> : null}</span><span className="tktm">{at}</span></span>
        <span className="tkx">{text}</span>
        {(where || marks) && <span className="tkl3">{marks}{where && <span className="tkw">{file && <I n="pdf" s />}<span className="ell">{where}</span></span>}</span>}
      </span>
    </button>
    {open && menu && ref.current && <RowMenu row={ref.current} items={menu} onClose={() => setOpen(false)} />}
  </>;
}

/** A conversation as bubbles: theirs on the left (name and firm over each run), yours on the right in navy,
 *  your colleagues' on the right with their name; the time once under each run; days between days; a "New"
 *  line at the first unread message. Surge-only notes are full-width note cards, never bubbles. */
export function Bubbles({ t, staff, mark, notes }: { t: any; staff: boolean; mark?: string | null; notes?: boolean }) {
  const cs: any[] = t.comments || [];
  const firstNew = mark ? cs.findIndex(c => !c.mine && new Date(c.at) > new Date(mark)) : -1;
  const isNote = (c: any) => !!(notes || c.internal);
  const same = (a: any, b: any, kb: number) => !!a && !!b && kb !== firstNew && a.author === b.author && !isNote(a) && !isNote(b) && day(a.at) === day(b.at)
    && Math.abs(new Date(b.at).getTime() - new Date(a.at).getTime()) < 5 * 60000;
  const out: ReactNode[] = [];
  cs.forEach((c, k) => {
    const prev = k ? cs[k - 1] : null, next = cs[k + 1];
    if (!prev || day(prev.at) !== day(c.at)) out.push(<div key={"d" + c.id} className="tkday"><span>{day(c.at)}</span></div>);
    if (k === firstNew && k > 0) out.push(<div key="new" className="tknew"><span>New</span></div>);
    if (isNote(c)) {
      out.push(<div key={c.id} className="tknote"><div className="tknh"><I n="lock" s /><b>Only Surge</b><span className="tknd">·</span><span className="ell">{c.mine ? "You" : c.author}</span><span className="tknc">{clock(c.at)}</span></div>
        <div className="tknt">{c.body}</div></div>);
      return;
    }
    const mine = staff ? !!c.staff : !c.staff, run = same(prev, c, k), ends = !same(c, next, k + 1);
    const from = c.staff ? (staff ? "" : "Surge") : (staff ? c.org : "");
    out.push(<div key={c.id} className={"tkb" + (mine ? " me" : "") + (run ? " run" : "") + (ends ? " end" : "")}>
      {!run && !c.mine && <div className="tkbn">{c.author || "Surge"}{from && ` · ${from}`}</div>}
      <div className="tkbb" title={new Date(c.at).toLocaleString("en-GB")}>{c.body}</div>
      {ends && <div className="tkbt">{clock(c.at)}</div>}
    </div>);
  });
  return <div className="tkmsgs">{out}</div>;
}

/** The message field pinned at the foot of a conversation (Intercom, Front, Messages). Staff get "Reply | Note"
 *  where a note is possible; the reply side shows who will see it (tappable when there is a choice). A note turns
 *  the field to the note tint. "+" adds files where that applies. Enter is a new line, as on every phone keyboard;
 *  Send keeps the keyboard up. A refused send keeps the text and the server's reason shows as a toast. */
export function TalkComposer({ placeholder, onSend, audience, onAudience, note, onNote, noteOnly, onAttach, value, onChange }: {
  placeholder: string; onSend: (text: string) => Promise<boolean> | boolean; audience?: string; onAudience?: () => void;
  note?: boolean; onNote?: (note: boolean) => void; noteOnly?: boolean; onAttach?: () => void; value?: string; onChange?: (v: string) => void }) {
  const [own, setOwn] = useState("");
  const text = value ?? own, set = onChange ?? setOwn;
  const [busy, setBusy] = useState(false);
  const ref = useRef<HTMLTextAreaElement>(null);
  const isNote = !!(note || noteOnly);
  useLayoutEffect(() => { const el = ref.current; if (el) { el.style.height = "auto"; el.style.height = Math.min(el.scrollHeight, 122) + "px"; } }, [text]);
  const send = async () => {
    if (!text.trim() || busy) return;
    setBusy(true);
    const ok = await onSend(text.trim());
    setBusy(false);
    if (ok) { set(""); if (note && onNote) onNote(false); }   // the switch goes back to Reply after each send
  };
  const label = isNote ? <span className="tkcl nt"><I n="lock" s /><span className="ell">Note · only Surge sees this</span></span>
    : audience ? (onAudience ? <button className="tkcl" onClick={onAudience}><span className="ell">{audience}</span><I n="down" s /></button>
      : <span className="tkcl"><span className="ell">{audience}</span></span>) : null;
  return <div className={"tkc" + (isNote ? " note" : "")}>
    {(onNote || label) && <div className="tkch">
      {onNote && <Segmented<"reply" | "note"> label="Reply or note" className="tksg" value={note ? "note" : "reply"} onPick={v => onNote(v === "note")} options={[["reply", "Reply"], ["note", "Note"]]} />}
      {label}</div>}
    <div className="tkcr">
      {onAttach && <button className="tkca" aria-label="Add files" onPointerDown={e => e.preventDefault()} onClick={onAttach}><I n="plus" /></button>}
      <textarea ref={ref} rows={1} value={text} placeholder={isNote ? "Add a note for Surge" : placeholder} aria-label={isNote ? "Note" : placeholder} onChange={e => set(e.target.value)} />
      <button className="tkcs" aria-label="Send" disabled={!text.trim() || busy} onPointerDown={e => e.preventDefault()} onClick={send}>{busy ? <span className="spin" /> : <I n="send" />}</button>
    </div>
  </div>;
}

/** A page pushed over the room and its tab bar (a conversation, a request). Tied to the route (#/room/{id}/comments/
 *  {thread}) so back, the edge swipe and the ‹ return to the list and a link opens it directly; with `layer` it is a
 *  history entry of its own instead (a request's conversation). It follows the visual viewport, so the composer at
 *  its foot rides on the keyboard; `bottom` keeps a conversation at its newest message. */
export function TalkPage({ title, back, onBack, actions, children, footer, className, bottom, layer, leaveRef }: {
  title: ReactNode; back: string; onBack: () => void; actions?: ReactNode; children: ReactNode; footer?: ReactNode; className?: string; bottom?: boolean; layer?: boolean;
  /** Set to the page's own way out (slide away, then onBack), for a choice that ends the page (a picker). */
  leaveRef?: { current: (() => void) | null } }) {
  const el = useRef<HTMLDivElement>(null), body = useRef<HTMLDivElement>(null);
  const cb = useRef(onBack); cb.current = onBack;
  const pop = usePushed(!!layer, () => { cb.current(); }, true);
  useLayoutEffect(() => { const n = el.current!; const r = requestAnimationFrame(() => n.classList.add("in")); return () => cancelAnimationFrame(r); }, []);
  useEffect(() => {
    const vv = window.visualViewport; if (!vv) return;
    const f = () => { const n = el.current; if (!n) return; n.style.top = `${vv.offsetTop}px`; n.style.height = `${vv.height}px`; if (bottom && body.current) body.current.scrollTop = body.current.scrollHeight; };
    f(); vv.addEventListener("resize", f); vv.addEventListener("scroll", f);
    return () => { vv.removeEventListener("resize", f); vv.removeEventListener("scroll", f); };
  }, [bottom]);
  const n = (children as any)?.length;
  useLayoutEffect(() => { const b = body.current; if (bottom && b) b.scrollTop = b.scrollHeight; }, [bottom, n, (body.current?.scrollHeight || 0) > 0]);
  const leave = () => {
    const x = el.current;
    if (layer) pop();
    if (!x || window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) { cb.current(); return; }
    x.classList.remove("in"); setTimeout(() => cb.current(), 180);
  };
  if (leaveRef) leaveRef.current = leave;
  return createPortal(<div ref={el} className={"push tkp" + (className ? " " + className : "")}>
    <Screen title={title} back={{ label: back, onBack: leave, exact: true }} actions={actions} fill>
      <div ref={body} className="tkbody">{children}</div>
      {footer && <div className="tkf">{footer}</div>}
    </Screen></div>, document.body);
}
/** A two-line title in the nav bar (the Viewer bar component): who, then what it is about. */
export const TalkTitle = ({ name, sub }: { name: string; sub?: string }) => <span className="tkt"><b>{name}</b>{sub && <small>{sub}</small>}</span>;
/** Where a phone tab puts its own nav bar buttons: the right of its screen's nav bar. The room's ⋯ steps aside on
 *  that tab (phone-talk.css), as the frames show (+ and ⋯ on Requests, filter and compose on Q&A). */
export function useNavSlot(anchor: RefObject<HTMLElement>) {
  const [el, setEl] = useState<HTMLElement | null>(null);
  useLayoutEffect(() => { const n = anchor.current?.closest(".scr")?.querySelector<HTMLElement>(":scope > .nvb .nvr") || null; if (n !== el) setEl(n); });
  return el;
}
export const NavSlot = ({ at, children }: { at: HTMLElement | null; children: ReactNode }) => at ? createPortal(<span className="tknav">{children}</span>, at) : null;

// ---------------------------------------------------------------- who sees a new conversation
/** Staff starting a conversation: Reply (to one firm, a group, or everyone; "To Halcyon Capital ⌄" opens the Reply to
 *  sheet) or Note (only Surge). Reply is the default and the switch goes back to it after each send (PHONE_SPEC.md 9). */
function useAudience(orgs?: any[], groups?: any[], file?: boolean) {
  const [note, setNote] = useState(false);
  const [aud, setAud] = useState(() => orgs?.length ? `org:${orgs[0].id}` : "all");
  const [kind, id] = aud.split(":");
  const name = kind === "org" ? orgs?.find(o => o.id === id)?.name : kind === "group" ? groups?.find(g => g.id === id)?.name : "";
  const everyone = file ? "Everyone who can see the file" : "Everyone in this room";
  const label = kind === "all" ? `To ${everyone.toLowerCase()}` : `To ${name || "one firm"}`;
  const items = (): MenuItem[] => [
    ...(orgs || []).map(o => ({ label: o.name, sub: "Everyone at this firm with access", check: aud === `org:${o.id}`, fn: () => setAud(`org:${o.id}`) })),
    ...(groups || []).map(g => ({ label: g.name, sub: "A group: they can read, not reply", check: aud === `group:${g.id}`, fn: () => setAud(`group:${g.id}`) })),
    { label: everyone, sub: file ? "Every firm with access to this file" : "Every firm with access to this room", check: aud === "all", fn: () => setAud("all") }];
  const body = (text: string, fileId?: string, page?: number) => {
    const b: any = { body: text, file_id: fileId || null, page_no: fileId ? page || null : null, visibility: note ? "internal" : kind };
    if (!note && kind === "org") b.vis_org_id = id;
    if (!note && kind === "group") b.vis_group_id = id;
    return b;
  };
  const done = note ? "Note saved." : `Sent to ${kind === "all" ? "everyone" : name}.`;
  return { note, setNote, label, items, body, done };
}
/** The Reply to sheet (Mail's From picker): the firms, then everyone; a check on the current one. */
function ReplyTo({ items, onClose }: { items: MenuItem[]; onClose: () => void }) {
  return <Sheet title="Reply to" onClose={onClose} detents={["medium", "large"]} dirty={false} cancel={false} right={<SheetButton primary>Done</SheetButton>} className="tkaudsh">
    <div className="lgp tkaud"><div className="lgc">{(items.filter(Boolean) as any[]).map((it: any) =>
      <button key={it.label} className={"lrow two" + (it.check ? " cur" : "")} onClick={it.fn}><span className="lrt"><span className="lrtt">{it.label}</span><span className="lrs">{it.sub}</span></span>
        <span className="lrck">{it.check && <I n="check" />}</span></button>)}</div>
      <p className="lgf">Only Surge should see it? Switch the composer to Note instead.</p></div>
  </Sheet>;
}

/** A new conversation about the room: a full-height compose sheet, as Messages and Mail open theirs. */
function ComposeSheet({ roomId, staff, orgs, groups, myOrg, onClose, onPosted }: { roomId: string; staff: boolean; orgs?: any[]; groups?: any[]; myOrg?: string; onClose: () => void; onPosted: (id?: string) => void }) {
  const act = useAct(), a = useAudience(orgs, groups);
  const [text, setText] = useState(""), [busy, setBusy] = useState(false), [pick, setPick] = useState(false);
  const post = async () => {
    if (!text.trim() || busy) return false;
    setBusy(true);
    const r = await act(() => api.post(`/rooms/${roomId}/threads`, staff ? a.body(text.trim()) : { body: text.trim(), visibility: "org" }), !staff ? "Sent to Surge." : a.done);
    setBusy(false);
    if (!r) return false;
    onPosted(r.id);
    return true;
  };
  const note = staff && a.note;
  return <Sheet title={staff ? "New conversation" : "Ask Surge"} onClose={onClose} dirty={!!text.trim()} className={"tkcomp" + (note ? " note" : "")}
    primary={{ label: !staff ? "Send" : note ? "Save" : "Send", onClick: post, disabled: !text.trim() || busy }}>
    {staff && <div className="tkch"><Segmented<"reply" | "note"> label="Reply or note" className="tksg" value={a.note ? "note" : "reply"} onPick={v => a.setNote(v === "note")} options={[["reply", "Reply"], ["note", "Note"]]} />
      {a.note ? <span className="tkcl nt"><I n="lock" s /><span className="ell">Note · only Surge sees this</span></span>
        : <button className="tkcl" onClick={() => setPick(true)}><span className="ell">{a.label}</span><I n="down" s /></button>}</div>}
    <textarea className="tkta" autoFocus value={text} onChange={e => setText(e.target.value)} aria-label="Message"
      placeholder={note ? "Add a note for Surge" : staff ? "A message about this room" : "Ask Surge a question about this room"} />
    <p className="tkhint">{!staff ? `Surge and your colleagues at ${myOrg} see this. Other firms do not. To ask about a page, open the document and ask there.`
      : "To comment on a page, open the document."}</p>
    {pick && <ReplyTo items={a.items()} onClose={() => setPick(false)} />}
  </Sheet>;
}

// ---------------------------------------------------------------- the room's tab on a phone
function PhoneComments({ room, me, threads, reload, openDoc, focus, loading }: TabProps) {
  const staff = !!room.is_staff, rid = room.room.id, myId = me.account.id;
  const act = useAct();
  const answer = staff ? may(room.can, "questions.answer") : room.can_ask !== false;
  const team = useLoad<any>(() => staff && answer ? api.get(`/rooms/${rid}/team`) : Promise.resolve({ people: [] }), [staff, answer, rid], staff && answer ? `/rooms/${rid}/team` : null);
  const [seg, setSeg] = useState<string>(staff ? "reply" : "all");
  const [f, setF] = useState<FilterValue>({}), [filtering, setFiltering] = useState(false), [writing, setWriting] = useState(false);
  const [q, setQ] = useState(""), [who, setWho] = useState<any>(null);
  const [seen, setSeen] = useState<Record<string, string>>({});
  useEffect(() => { setSeen({}); }, [threads]);
  const anchor = useRef<HTMLDivElement>(null), nav = useNavSlot(anchor);
  const files: Record<string, string> = useMemo(() => Object.fromEntries(room.files.map((x: any) => [x.id, x.name])), [room.files]);
  const list = threads.map(t => seen[t.id] ? { ...t, read_at: seen[t.id] } : t);
  const firms = (room.orgs || []) as any[];
  const at = (t: any) => new Date(lastOf(t)?.at || t.created_at).getTime();
  const waiting = (t: any) => !t.resolved_at && needsReply(t);
  const inSeg = (t: any, s: string) => s === "all" || (s === "reply" || s === "waiting" ? waiting(t) : s === "open" ? !t.resolved_at : !waiting(t));
  const counts: Record<string, number> = Object.fromEntries((staff ? ["reply", "open", "all"] : ["waiting", "answered", "all"]).map(s => [s, list.filter(t => inSeg(t, s)).length]));
  const needle = q.trim().toLowerCase();
  const shown = list.filter(t => inSeg(t, seg))
    .filter(t => !f.owner || (f.owner === "mine" ? t.assignee_id === myId : !t.assignee_id))
    .filter(t => !f.who || (f.who === "internal" ? t.visibility === "internal" : t.vis_org_id === f.who))
    .filter(t => !needle || (t.comments || []).some((c: any) => `${c.body} ${c.author} ${c.org}`.toLowerCase().includes(needle)) || (t.file_id && files[t.file_id]?.toLowerCase().includes(needle)))
    .sort((a, b) => seg === "reply" ? at(a) - at(b) : at(b) - at(a));
  const groups: FilterGroup[] = [{ key: "owner", label: "Owner", any: "Anyone", options: [["mine", "Mine"], ["none", "No owner"]] },
    { key: "who", label: "Who can read it", any: "Anyone", options: [["internal", "Surge only"], ...firms.map(o => [o.id, o.name] as [string, string])] }];
  const cur = focus ? list.find(t => t.id === focus) : null;
  useEffect(() => {
    if (!cur || !isUnread(cur)) return;
    const now = new Date().toISOString();
    api.post(`/threads/${cur.id}/read`).then(() => setSeen(s => ({ ...s, [cur.id]: now }))).catch(() => {});
  }, [cur?.id, cur && lastOf(cur)?.id]);   // eslint-disable-line
  const people = (team.data?.people || []).filter((p: any) => p.status !== "disabled" && p.can_answer);
  const back = staff ? "Q&A" : "Questions";
  const run = async (fn: () => Promise<any>, ok?: string) => { if (await act(fn, ok)) reload(); };
  const rowMenu = (t: any): RowAction[] => [
    ...(staff && answer ? [t.resolved_at ? { label: "Reopen", icon: "history", fn: () => run(() => api.post(`/threads/${t.id}/reopen`)) }
      : { label: "Resolve", icon: "check", fn: () => run(() => api.post(`/threads/${t.id}/resolve`), "Resolved.") }] : []),
    ...(t.file_id ? [{ label: "Open the document", icon: "pdf", fn: () => openDoc(t.file_id, t.page_no || 1) }] : []),
    { label: "Who can see it", icon: "eye", fn: () => setWho(t) }];
  const nf = filterCount(f);
  const empty = needle ? ["Nothing matches", "Try other words."]
    : !threads.length ? [staff ? "No conversations yet" : "No questions yet", answer ? (staff ? "Start one with the pencil above, or comment on a page in a document." : "Ask Surge with the pencil above, or ask about a page inside a document.") : ""]
      : seg === "reply" ? ["Nothing is waiting for Surge", ""] : seg === "waiting" ? ["Nothing is waiting for Surge", "Answers appear under Answered."] : ["Nothing here", ""];

  return <div ref={anchor} className="tkl">
    <NavSlot at={nav}>
      {staff && <button className={"nb" + (nf ? " tkon" : "")} aria-label={nf ? `Filter, ${nf} on` : "Filter"} onClick={() => setFiltering(true)}><I n="filter" /></button>}
      {answer && <button className="nb" aria-label={staff ? "New conversation" : "Ask Surge"} onClick={() => setWriting(true)}><I n="edit" /></button>}
    </NavSlot>
    <div className="psrch"><label className="find"><I n="search" /><input placeholder="Search questions" value={q} onChange={e => setQ(e.target.value)} aria-label="Search questions" /></label></div>
    <div className="tkseg"><Segmented<string> label="Show" value={seg} onPick={setSeg}
      options={staff ? [["reply", "Needs reply", counts.reply], ["open", "Open", counts.open], ["all", "All", counts.all]] : [["waiting", "Waiting", counts.waiting], ["answered", "Answered", counts.answered], ["all", "All", counts.all]]} /></div>
    {nf > 0 && <div className="plh"><span className="ell">{shown.length} shown with filters</span><button className="link" onClick={() => setF({})}>Clear</button></div>}
    {loading ? <div className="pagew"><Skel kind="thread" n={5} /></div>
      : !shown.length ? <div className="pempty"><b>{empty[0]}</b>{empty[1]}</div>
      : <div className="tklist">{shown.map(t => { const p = speaker(t), w = fileWhere(t, files);
        return <ConvRow key={t.id} av={p.av} name={p.name} org={p.org} at={stamp(lastOf(t)?.at || t.created_at)} text={lastOf(t)?.body}
          where={w || (t.visibility === "internal" ? "" : "About the room")} file={!!w} unread={isUnread(t)} menu={rowMenu(t)} onClick={() => go(`room/${rid}/comments/${t.id}`)}
          marks={<>{staff && t.visibility === "internal" && <span className="tkm nt"><I n="lock" s />Only Surge</span>}{t.resolved_at && <span className="tkm"><I n="check" s />Resolved</span>}
            {!staff && waiting(t) && <span className="tkm">Waiting for Surge</span>}</>} />; })}</div>}
    {filtering && <FilterSheet title="Filter" groups={groups} value={f} onChange={setF} onClose={() => setFiltering(false)} />}
    {writing && <ComposeSheet roomId={rid} staff={staff} orgs={room.orgs} groups={room.groups} myOrg={me.account.org} onClose={() => setWriting(false)}
      onPosted={id => { reload(); if (id) go(`room/${rid}/comments/${id}`); }} />}
    {who && <Alert title="Who can see it" message={seesOf(who, staff, me.account.org)} actions={[{ label: "OK", bold: true }]} onClose={() => setWho(null)} />}
    {focus && (cur ? <PhoneThread key={cur.id} t={cur} staff={staff} answer={answer} myId={myId} myOrg={me.account.org} back={back} file={cur.file_id ? files[cur.file_id] : ""} people={people}
        reload={reload} openDoc={openDoc} onBack={() => goBack(`room/${rid}/comments`)} act={act} />
      : <TalkPage title="" back={back} onBack={() => goBack(`room/${rid}/comments`)}>
        {loading ? <div className="pagew"><Skel kind="thread" n={3} /></div> : <div className="pempty"><b>This conversation is not available</b>It may have been removed, or it is not shared with you.</div>}</TalkPage>)}
  </div>;
}

/** One conversation, pushed (tab bar hidden): a two-line title, bubbles and note cards, the composer at the foot,
 *  and Resolve, Owner, Who can see it and Open the document behind the ⋯. */
function PhoneThread({ t, staff, answer, myId, myOrg, back, file, people, reload, openDoc, onBack, act }: {
  t: any; staff: boolean; answer: boolean; myId: string; myOrg?: string; back: string; file: string; people: any[]; reload: () => void;
  openDoc: (fileId: string, page?: number) => void; onBack: () => void; act: ReturnType<typeof useAct> }) {
  const [mark] = useState(t.read_at);
  const [sheet, setSheet] = useState<null | "owner" | "who">(null);
  const a = asker(t), internal = t.visibility === "internal";
  const where = file || t.file_id ? `About ${(file || "the document").replace(/\.pdf$/i, "")}${t.page_no ? `, p. ${t.page_no}` : ""}` : "About the room";
  const run = async (fn: () => Promise<any>, ok?: string) => { if (await act(fn, ok)) reload(); };
  const items: MenuItem[] = [
    staff && answer && (t.resolved_at ? { label: "Reopen", icon: "history", fn: () => run(() => api.post(`/threads/${t.id}/reopen`)) }
      : { label: "Resolve", icon: "check", fn: () => run(() => api.post(`/threads/${t.id}/resolve`), "Resolved.") }),
    { label: "Who can see it", icon: "eye", fn: () => setSheet("who") },
    t.file_id && { label: "Open the document", icon: "pdf", fn: () => openDoc(t.file_id, t.page_no || 1) },
    staff && answer && { label: t.assignee ? `Owner: ${t.assignee_id === myId ? "you" : t.assignee}` : "Give it an owner", icon: "userplus", fn: () => setSheet("owner") },
  ];
  const foot = t.resolved_at ? <div className="tkbar"><span>{staff ? "Resolved. Reopen it to reply." : "Surge marked this resolved. Ask a new question if you need more."}</span>
      {staff && answer && <button className="btn" onClick={() => run(() => api.post(`/threads/${t.id}/reopen`))}>Reopen</button>}</div>
    : !answer ? null
    : canReplyTo(t, staff) ? <TalkComposer placeholder={!staff ? "Reply to Surge" : `Reply to ${t.visibility === "org" ? t.vis_org || "the firm" : t.visibility === "all" ? "everyone" : visLabel(t)}`} noteOnly={staff && internal}
        audience={staff && !internal ? `To ${t.visibility === "all" ? "everyone in this room" : visLabel(t)}` : undefined}
        onSend={async text => { const ok = !!(await act(() => api.post(`/threads/${t.id}/comments`, { body: text }))); if (ok) reload(); return ok; }} />
    : <div className="tkbar"><span>An announcement from Surge. To ask about it, start your own question.</span></div>;
  return <TalkPage title={<TalkTitle name={a.org ? `${a.name} · ${a.org}` : a.name} sub={where} />} back={back} onBack={onBack} bottom footer={foot} className="tkthread"
    actions={<MenuButton className="nb" label="Conversation actions" sheetTitle={(t.comments?.[0]?.body || "").split("\n")[0].slice(0, 80)} items={items}><I n="more" /></MenuButton>}>
    <Bubbles t={t} staff={staff} mark={mark} notes={internal} />
    {sheet === "who" && <Alert title="Who can see it" message={seesOf(t, staff, myOrg)} actions={[{ label: "OK", bold: true }]} onClose={() => setSheet(null)} />}
    {sheet === "owner" && <ActionSheet title="Owner" onClose={() => setSheet(null)} items={[...people.map((x: any) => ({ label: x.id === myId ? `${x.name} (you)` : x.name, check: t.assignee_id === x.id,
      fn: () => { if (t.assignee_id !== x.id) run(() => api.post(`/threads/${t.id}/assign`, { account_id: x.id }), `${x.id === myId ? "You own" : x.name + " owns"} this conversation.`); } })),
      ...(t.assignee ? ["-" as const, { label: "No owner", fn: () => run(() => api.post(`/threads/${t.id}/assign`, { account_id: null })) }] : [])]} />}
  </TalkPage>;
}

// ---------------------------------------------------------------- a document's comments on a phone
/** The comments on a document over the viewer, as a sheet "Comments · 3": This page / All pages, the conversations as
 *  rows, one conversation at a time as bubbles, and a composer that comments on the page you are on. Mounted by
 *  Viewer.tsx on a phone. */
export function DocTalk({ roomId, fileId, room, me, threads, reload, page, closed, goTo, onClose }: {
  roomId: string; fileId: string; room: any; me: any; threads: any[]; reload: () => void; page?: number; closed?: boolean; goTo?: (page: number) => void; onClose: () => void }) {
  const staff = !!me.account.is_staff, act = useAct();
  const answer = staff ? may(me.account.perms, "questions.answer") : room?.can_ask !== false;
  const canNew = answer && (staff || !closed);
  const [open, setOpen] = useState<string | null>(null), [scope, setScope] = useState<"page" | "all">(page ? "page" : "all");
  const [draft, setDraft] = useState(""), [reply, setReply] = useState(""), [pick, setPick] = useState(false), [who, setWho] = useState(false);
  const a = useAudience(room?.orgs, room?.groups, true);
  const t = open ? threads.find(x => x.id === open) : null;
  const [mark, setMark] = useState<string | null>(null);
  const body = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => { const sc = body.current?.closest(".shc"); if (sc) sc.scrollTop = t ? sc.scrollHeight : 0; }, [open, t?.comments?.length]);
  useEffect(() => { if (t && isUnread(t)) api.post(`/threads/${t.id}/read`).catch(() => {}); }, [t?.id]);   // eslint-disable-line
  const word = staff ? "Comments" : "Questions";
  const here = threads.filter(x => x.page_no === page);
  const listed = scope === "page" && page ? here : threads;
  const run = async (fn: () => Promise<any>, ok?: string) => { if (await act(fn, ok)) reload(); };
  const footer = t ? (t.resolved_at ? <div className="tkbar"><span>{staff ? "Resolved." : "Surge marked this resolved."}</span>
      {staff && answer && <button className="btn" onClick={() => run(() => api.post(`/threads/${t.id}/reopen`))}>Reopen</button>}</div>
    : !answer ? null : canReplyTo(t, staff) ? <TalkComposer value={reply} onChange={setReply} placeholder={!staff ? "Reply to Surge" : `Reply to ${t.visibility === "org" ? t.vis_org || "the firm" : t.visibility === "all" ? "everyone" : visLabel(t)}`} noteOnly={staff && t.visibility === "internal"}
        audience={staff && t.visibility !== "internal" ? `To ${t.visibility === "all" ? "everyone who can see the file" : visLabel(t)}` : undefined}
        onSend={async text => { const ok = !!(await act(() => api.post(`/threads/${t.id}/comments`, { body: text }))); if (ok) reload(); return ok; }} />
    : <div className="tkbar"><span>An announcement from Surge. To ask about it, start your own question.</span></div>)
    : canNew ? <TalkComposer value={draft} onChange={setDraft} note={staff && a.note} onNote={staff ? a.setNote : undefined}
        placeholder={staff ? (page ? `Comment on page ${page}` : "Comment on this document") : (page ? `Ask Surge about page ${page}` : "Ask Surge about this document")}
        audience={staff ? a.label : undefined} onAudience={staff ? () => setPick(true) : undefined}
        onSend={async text => { const r = await act(() => api.post(`/rooms/${roomId}/threads`, staff ? a.body(text, fileId, page) : { body: text, visibility: "org", file_id: fileId, page_no: page || null }), !staff ? "Sent to Surge." : a.done);
          if (r) { reload(); if (r.id) { setMark(null); setOpen(r.id); } } return !!r; }} />
    : closed && !staff ? <div className="tkbar"><span>Surge has closed questions on this document. Answers already given stay here.</span></div> : null;
  const items: MenuItem[] = t ? [
    staff && answer && (t.resolved_at ? { label: "Reopen", icon: "history", fn: () => run(() => api.post(`/threads/${t.id}/reopen`)) }
      : { label: "Resolve", icon: "check", fn: () => run(() => api.post(`/threads/${t.id}/resolve`), "Resolved.") }),
    { label: "Who can see it", icon: "eye", fn: () => setWho(true) },
    t.page_no && goTo && { label: `Go to page ${t.page_no}`, icon: "pages", fn: () => goTo(t.page_no) },
  ] : [];
  const rowMenu = (x: any): RowAction[] => [
    ...(staff && answer ? [x.resolved_at ? { label: "Reopen", icon: "history", fn: () => run(() => api.post(`/threads/${x.id}/reopen`)) }
      : { label: "Resolve", icon: "check", fn: () => run(() => api.post(`/threads/${x.id}/resolve`), "Resolved.") }] : []),
    ...(x.page_no && goTo ? [{ label: `Go to page ${x.page_no}`, icon: "pages", fn: () => goTo(x.page_no) }] : [])];
  const ta = t && asker(t);
  return <Sheet className="tkdoc" onClose={onClose} detents={["large", "medium"]} dirty={!!(draft.trim() || reply.trim())}
    title={t ? (ta?.org ? `${ta.name} · ${ta.org}` : ta?.name) : threads.length ? `${word} · ${threads.length}` : word}
    cancel={false} left={t ? <button className="shbtn tkbk" onClick={() => { setOpen(null); setReply(""); }}><I n="chevl" />{word}</button> : undefined}
    right={t ? <MenuButton className="nb" label="Conversation actions" items={items}><I n="more" /></MenuButton> : <SheetButton primary>Done</SheetButton>}
    footer={footer}>
    <div ref={body} className="tkdb">
      {t ? <><div className="tkctx">{t.page_no ? `About page ${t.page_no}` : "About this document"}</div><Bubbles t={t} staff={staff} mark={mark} notes={t.visibility === "internal"} /></>
        : <>
          {page && threads.length > 0 && <div className="tkseg"><Segmented<"page" | "all"> label="Show" value={scope} onPick={setScope} options={[["page", "This page", here.length], ["all", "All pages", threads.length]]} /></div>}
          {!listed.length ? <div className="pempty"><b>{!threads.length ? (staff ? "No comments yet" : "No questions yet") : `Nothing on page ${page}`}</b>
            {canNew ? (staff ? `Comments you write here are tied to ${page ? `page ${page}` : "this document"}.` : `Ask about ${page ? `page ${page}` : "this document"} below.`) : ""}</div>
          : <div className="tklist">{listed.map(x => { const p = speaker(x);
            return <ConvRow key={x.id} av={p.av} name={p.name} org={p.org} at={stamp(lastOf(x)?.at || x.created_at)} text={lastOf(x)?.body}
              where={x.page_no ? `p. ${x.page_no}` : undefined} unread={isUnread(x)} menu={rowMenu(x)} onClick={() => { setMark(x.read_at || null); setOpen(x.id); }}
              marks={<>{staff && x.visibility === "internal" && <span className="tkm nt"><I n="lock" s />Only Surge</span>}{x.resolved_at && <span className="tkm"><I n="check" s />Resolved</span>}</>} />; })}</div>}
        </>}
    </div>
    {pick && <ReplyTo items={a.items()} onClose={() => setPick(false)} />}
    {who && t && <Alert title="Who can see it" message={seesOf(t, staff, me.account.org)} actions={[{ label: "OK", bold: true }]} onClose={() => setWho(false)} />}
  </Sheet>;
}

// ---------------------------------------------------------------- the app's Questions on a phone
/** Every conversation across the person's rooms (one call per room, as Phone.tsx already does for outside people). */
function useAllThreads(rooms: any[] | null | undefined, given?: any[] | null) {
  const [list, setList] = useState<any[] | null>(null);
  const ids = (rooms || []).map(r => r.id).join(",");
  useEffect(() => {
    if (given !== undefined || !rooms) return;
    let live = true;
    Promise.all(rooms.map(r => api.get(`/rooms/${r.id}/threads`).then((ts: any[]) => ts.map(t => ({ ...t, room_id: r.id, room: r.name }))).catch(() => [])))
      .then(xs => { if (live) setList(xs.flat()); });
    return () => { live = false; };
  }, [ids, given === undefined]);   // eslint-disable-line
  return given !== undefined ? given : list;
}
/** Questions across rooms (the app tab), the same rows as a room's list with the room first on the third line.
 *  A row opens the thread inside its room; back returns here. */
export function PhoneQuestions({ me, threads, rooms }: { me: any; threads?: any[] | null; rooms?: any[] | null }) {
  const staff = !!me.account.is_staff, myId = me.account.id;
  const data = useAllThreads(rooms, staff ? undefined : threads ?? null);
  const [seg, setSeg] = useState<string>(staff ? "reply" : "all");
  const [f, setF] = useState<FilterValue>({}), [filtering, setFiltering] = useState(false), [q, setQ] = useState(""), [who, setWho] = useState<any>(null);
  const needle = q.trim().toLowerCase();
  const waiting = (t: any) => !t.resolved_at && needsReply(t);
  const inSeg = (t: any, s: string) => s === "all" || (s === "reply" || s === "waiting" ? waiting(t) : s === "open" ? !t.resolved_at : !waiting(t));
  const all = data || [];
  const counts: Record<string, number> = Object.fromEntries((staff ? ["reply", "open", "all"] : ["waiting", "answered", "all"]).map(s => [s, all.filter(t => inSeg(t, s)).length]));
  const roomsHere = [...new Map(all.map((t: any) => [t.room_id, t.room])).entries()] as [string, string][];
  const groups: FilterGroup[] = [...(roomsHere.length > 1 ? [{ key: "room", label: "Room", any: "All rooms", options: roomsHere }] : []),
    ...(staff ? [{ key: "owner", label: "Owner", any: "Anyone", options: [["mine", "Mine"], ["none", "No owner"]] as [string, string][] }] : [])];
  const at = (t: any) => new Date(lastOf(t)?.at || t.created_at).getTime();
  const list = all.filter(t => inSeg(t, seg) && (!f.room || t.room_id === f.room) && (!f.owner || (f.owner === "mine" ? t.assignee_id === myId : !t.assignee_id))
    && (!needle || `${(t.comments || []).map((c: any) => c.body + " " + c.author + " " + c.org).join(" ")} ${t.room}`.toLowerCase().includes(needle)))
    .sort((a, b) => seg === "reply" ? at(a) - at(b) : at(b) - at(a));
  const nf = filterCount(f);
  return <Screen title="Questions" large sub={staff ? "All rooms" : me.account.org}
    actions={groups.length > 0 && all.length > 0 && <button className={"nb" + (nf ? " tkon" : "")} aria-label={nf ? `Filter, ${nf} on` : "Filter"} onClick={() => setFiltering(true)}><I n="filter" /></button>}
    below={<><div className="psrch"><label className="find"><I n="search" /><input placeholder={staff ? "Search all questions" : "Search questions"} value={q} onChange={e => setQ(e.target.value)} aria-label="Search questions" /></label></div>
      <div className="tkseg"><Segmented<string> label="Show" value={seg} onPick={setSeg}
        options={staff ? [["reply", "Needs reply", counts.reply], ["open", "Open", counts.open], ["all", "All", counts.all]] : [["waiting", "Waiting", counts.waiting], ["answered", "Answered", counts.answered], ["all", "All", counts.all]]} /></div></>}>
    {nf > 0 && <div className="plh"><span className="ell">{list.length} shown with filters</span><button className="link" onClick={() => setF({})}>Clear</button></div>}
    {data === null ? <div className="pagew"><Skel kind="thread" n={4} /></div>
      : !list.length ? <div className="pempty"><b>{needle ? "Nothing matches" : seg === "reply" || seg === "waiting" ? "Nothing is waiting for Surge" : "No questions here"}</b>
        {needle ? "Try other words." : !all.length && !staff ? "Ask Surge from a room's Questions tab, or about a page in a document." : ""}</div>
      : <div className="tklist">{list.map((t: any) => { const p = speaker(t), w = fileWhere(t, {});
        return <ConvRow key={t.id} av={p.av} name={p.name} org={p.org} at={stamp(lastOf(t)?.at || t.created_at)} text={lastOf(t)?.body}
          where={[t.room, w].filter(Boolean).join(" · ")} file={!!w} unread={isUnread(t)} onClick={() => go(`room/${t.room_id}/comments/${t.id}`)}
          menu={[...(staff ? [t.resolved_at ? { label: "Open the conversation", icon: "msg", fn: () => go(`room/${t.room_id}/comments/${t.id}`) } : { label: "Resolve", icon: "check", fn: () => {
            api.post(`/threads/${t.id}/resolve`).then(() => { t.resolved_at = new Date().toISOString(); setSeg(s => s); }).catch(() => {}); } }] : []),
            { label: "Who can see it", icon: "eye", fn: () => setWho(t) }]}
          marks={<>{staff && t.visibility === "internal" && <span className="tkm nt"><I n="lock" s />Only Surge</span>}{!staff && waiting(t) && <span className="tkm">Waiting for Surge</span>}</>} />; })}</div>}
    {filtering && <FilterSheet title="Filter" groups={groups} value={f} onChange={setF} onClose={() => setFiltering(false)} />}
    {who && <Alert title="Who can see it" message={seesOf(who, staff, me.account.org)} actions={[{ label: "OK", bold: true }]} onClose={() => setWho(null)} />}
  </Screen>;
}
