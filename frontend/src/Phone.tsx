import { lazy, ReactNode, Suspense, useEffect, useState } from "react";
import { api } from "./api";
import { Doc, go } from "./App";
import { STAGES, waitingOn } from "./Rooms";
import { Home } from "./Home";
import { PageSearch } from "./Search";
import { FileIcon } from "./fileicons";
import { SETTINGS_SECTIONS } from "./sections";
import { Compare, Editor, Room, SettingsSection, Trace, Viewer } from "./lazy";
const MyDevices = lazy(() => import("./Devices").then(m => ({ default: m.MyDevices })));   // signed-in devices (Package Z)
import {
  ago, Avatar, Empty, FilterButton, filterCount, FilterGroup, FilterSheet, FilterValue, I, initials, KINDS, ListGroup, ListRow, may, MidName, NavButton, plural, PushPage, replaceRoute, Screen, Segmented, Skel,
  standalone, TabBar, TabItem, tone, useLoad, when,
} from "./ui";

// the messenger list of Questions (Comments.tsx), loaded with the room's code rather than in the first load
const PhoneQuestions = lazy(() => import("./Comments").then(m => ({ default: m.PhoneQuestions })));

/* The app on a phone (docs/PHONE.md section 1): no rail and no document tab strip. One screen at a time
   with a nav bar and a large title, the app's tab bar at the bottom (a room brings its own), and an open
   document as a full-screen page pushed over everything. Rooms draw their own phone frame (Room.tsx). */

type Loaded<T> = { data: T | null; reload: () => void };
export type PhoneProps = {
  me: any; route: string[]; rooms: Loaded<any[]>; docs: Doc[]; active: string; openDoc: (d: Doc) => void; closeDoc: (id: string) => void; epoch: number;
  reloadMe: () => void; signOut: () => void; waiting: number; openTz: () => void; tzModal: ReactNode;
};

export function PhoneApp(p: PhoneProps) {
  const { me, route, rooms, openDoc } = p;
  const staff = me.account.is_staff, trace = staff && may(me.account.perms, "oversight.trace");
  const view = route[0] || "home";
  const doc = p.active !== "main" ? p.docs.find(d => d.id === p.active) : undefined;
  const qs = useBuyerThreads(!staff, rooms.data, p.epoch);
  const unread = (qs || []).filter(t => isUnread(t)).length;
  const tab = (key: string, label: string, icon: string, path: string, on: boolean, badge?: number): TabItem => ({ key, label, icon, badge, on, onPress: () => replaceRoute(path) });
  const tabs: TabItem[] = staff
    ? [tab("rooms", "Rooms", "grid", "", view === "home"), tab("inbox", "Questions", "msg", "inbox", view === "inbox", p.waiting),
      ...(trace ? [tab("trace", "Trace", "scan", "trace", view === "trace")] : []), tab("settings", "Settings", "gear", "settings", view === "settings")]
    : [tab("home", "Home", "home", "", view === "home"), tab("questions", "Questions", "msg", "questions", view === "questions", unread), tab("account", "Account", "user", "account", view === "account")];
  const room = view === "room" ? rooms.data?.find(r => r.id === route[1]) : null;
  const screen = view === "room" ? <Suspense fallback={<RoomLoading name={room?.name} staff={staff} />}>
      <Room key={route[1]} roomId={route[1]} tab={route[2] || ""} item={route[3]} openItem={route[4] === "open"} me={me} epoch={p.epoch} openDoc={openDoc} onChanged={rooms.reload} /></Suspense>
    : view === "inbox" || view === "questions" ? <Suspense fallback={<Screen title="Questions" large><div className="pagew"><Skel kind="thread" n={4} /></div></Screen>}>
      <PhoneQuestions me={me} threads={staff ? undefined : qs} rooms={rooms.data} /></Suspense>
    : view === "trace" && trace ? <Screen title="Trace a leak" large><Suspense fallback={<div className="pagew"><Skel n={5} /></div>}><Trace rooms={rooms.data || []} /></Suspense></Screen>
    : view === "settings" && staff ? (route[1] ? <SettingsPage section={route[1]} {...p} /> : <SettingsList {...p} />)
    : view === "account" && !staff ? <AccountScreen {...p} />
    : <Home me={me} rooms={rooms.data} openDoc={openDoc} epoch={p.epoch} reload={() => { rooms.reload(); p.reloadMe(); }} />;
  const backTo = view === "room" ? room?.name || "Room" : view === "inbox" || view === "questions" ? "Questions" : view === "settings" ? "Settings" : staff ? "Rooms" : "Home";
  return <div id="papp">
    <div className="pstage">{screen}</div>
    {view !== "room" && <TabBar items={tabs} />}
    {doc && <DocPage key={doc.id} d={doc} me={me} epoch={p.epoch} back={backTo} onClose={() => p.closeDoc(doc.id)} />}
    {p.tzModal}
  </div>;
}

/** An open document: a page pushed over everything (the tab bar too). Back closes it. */
function DocPage({ d, me, epoch, back, onClose }: { d: Doc; me: any; epoch: number; back: string; onClose: () => void }) {
  return <PushPage onBack={onClose} title={d.mode === "compare" ? "Compare" : d.mode === "edit" ? "Edit" : d.name} back={{ label: back }} fill className="pdoc">
    <Suspense fallback={<div className="pagew"><Skel kind="line" n={6} /></div>}>
      {d.mode === "edit" ? <Editor doc={d} me={me} active onClose={onClose} />
        : d.mode === "compare" ? <Compare key={`${d.from}-${d.to}`} doc={d} me={me} active onClose={onClose} />
        : <Viewer doc={d} me={me} active epoch={epoch} onClose={onClose} />}
    </Suspense>
  </PushPage>;
}

const RoomLoading = ({ name, staff }: { name?: string; staff: boolean }) =>
  <Screen title={name || ""} large back={{ label: staff ? "Rooms" : "Home", to: "" }}><div className="pagew"><Skel n={7} /></div></Screen>;

// ---------------------------------------------------------------- Rooms (staff) and Home (outside people)
/** One room as a row: its tile, its name, and one line of what it holds and what waits on Surge. */
export function RoomRow({ r, staff }: { r: any; staff: boolean }) {
  const w = staff ? waitingOn(r) : 0;
  const line = [KINDS[r.kind] || "Deal room", plural(Number(r.files) || 0, "file"), staff && r.stage ? r.stage : "", w ? `${w} waiting` : ""].filter(Boolean).join(" · ");
  return <button className="prow" onClick={() => go(`room/${r.id}`)}>
    <span className={"rchip t" + tone(r.name)}>{initials(r.name)}</span>
    <span className="t"><b>{r.name}</b><small>{line}</small></span>
    <I n="chev" /></button>;
}

/** Recent files, then starred: three of each, "Show all" pushes the full list. */
function FileLists({ openDoc, epoch }: { openDoc: (d: Doc) => void; epoch?: number }) {
  const home = useLoad<any>(() => api.get("/home"), [epoch], "/home");
  const [all, setAll] = useState<null | "recent" | "starred">(null);
  if (!home.data) return null;
  const recent: any[] = home.data.recent || [], starred: any[] = home.data.starred || [];
  const openIt = (x: any) => x.is_folder ? go(`room/${x.room_id}/files/${x.id}`) : openDoc({ id: x.id, name: x.name, roomId: x.room_id });
  const row = (x: any, star?: boolean) => <button key={x.id} className="prow" onClick={() => openIt(x)}>
    <span className="pfic">{x.is_folder ? <I n="folder" /> : <FileIcon kind={x.kind} name={x.name} />}</span>
    <span className="t"><b>{x.is_folder ? x.name : <MidName name={x.name} />}</b>
      <small>{[x.room, ...(x.path || []).slice(-1), !star && x.at ? when(x.at) : ""].filter(Boolean).join(" · ")}</small></span></button>;
  const list = (key: "recent" | "starred", title: string, xs: any[], star?: boolean) => <section className="psec">
    <h2>{title}</h2>
    {xs.slice(0, 3).map(x => row(x, star))}
    {xs.length > 3 && <button className="prow pmore" onClick={() => setAll(key)}><span className="t"><b className="tint">Show all {xs.length}</b></span><I n="chev" /></button>}
  </section>;
  return <>
    {recent.length > 0 && list("recent", "Recent files", recent)}
    {starred.length > 0 ? list("starred", "Starred", starred, true) : <section className="psec"><h2>Starred</h2><div className="pnone">Star a file or folder to keep it here.</div></section>}
    {all && <PushPage title={all === "recent" ? "Recent files" : "Starred"} back={{ label: "Rooms" }} onBack={() => setAll(null)}>
      <div className="psec">{(all === "recent" ? recent : starred).map(x => row(x, all === "starred"))}</div></PushPage>}
  </>;
}

/** Rooms on a phone (staff): large title, search, one row per room, recent and starred files. */
const ROOM_FILTERS: FilterGroup[] = [
  { key: "show", label: "Show", any: "All rooms", options: [["waiting", "Waiting on Surge"], ["ending", "Access ending this week"]] },
  { key: "kind", label: "Kind", any: "Any kind", options: Object.entries(KINDS) },
  { key: "stage", label: "Stage", any: "Any stage", options: STAGES.map(s => [s, s] as [string, string]) },
];
const savedFilter = (): FilterValue => { try { return JSON.parse(localStorage.getItem("vdr:rooms:filter") || "{}"); } catch { return {}; } };
export function PhoneRooms({ rooms, onNew, openDoc, epoch }: { rooms: any[] | null; onNew?: () => void; openDoc: (d: Doc) => void; epoch?: number }) {
  const [f, setF] = useState<FilterValue>(savedFilter), [filtering, setFiltering] = useState(false);
  const pick = (v: FilterValue) => { setF(v); try { localStorage.setItem("vdr:rooms:filter", JSON.stringify(v)); } catch { /* private window */ } };
  const all = (rooms || []).filter(r => (!f.show || (f.show === "waiting" ? waitingOn(r) > 0 : r.ending_soon > 0)) && (!f.kind || r.kind === f.kind) && (!f.stage || r.stage === f.stage))
    .sort((a, b) => (b.last_activity || "").localeCompare(a.last_activity || ""));
  const n = filterCount(f);
  return <Screen title="Rooms" large actions={onNew && <NavButton icon="plus" label="New room" onClick={onNew} />}
    below={<div className="psrch"><PageSearch openDoc={openDoc} /></div>}>
    {rooms !== null && rooms.length > 0 && <div className="plh"><span>{n ? `${all.length} of ${plural(rooms.length, "room")}` : plural(rooms.length, "room")}</span>
      <FilterButton count={n} onClick={() => setFiltering(true)} /></div>}
    {rooms === null ? <div className="pagew"><Skel n={5} /></div> : !rooms.length
      ? <div className="pempty"><b>No rooms yet</b>{onNew ? "Create the first room with +." : "Rooms an admin adds you to appear here."}</div>
      : !all.length ? <div className="pempty"><b>No rooms match</b><button className="link" onClick={() => pick({})}>Clear filters</button></div>
      : <section className="psec">{all.map(r => <RoomRow key={r.id} r={r} staff />)}</section>}
    {filtering && <FilterSheet title="Filter rooms" groups={ROOM_FILTERS} value={f} onChange={pick} onClose={() => setFiltering(false)} />}
    <FileLists openDoc={openDoc} epoch={epoch} />
  </Screen>;
}

/** Home on a phone (outside people): welcome, invitations to accept, their rooms, recent files. */
export function PhoneHome({ me, rooms, openDoc, epoch, onTerms }: { me: any; rooms: any[] | null; openDoc: (d: Doc) => void; epoch?: number; onTerms: (i: any) => void }) {
  const first = me.account.name.split(" ")[0];
  return <Screen title={`Welcome, ${first}`} large below={<div className="psrch"><PageSearch openDoc={openDoc} /></div>}>
    {me.invitations.map((i: any) => <div key={i.group_id} className="pinv">
      <span><b>You have been invited to {i.room_name}.</b><br /><span className="mute">Accept the confidentiality terms to enter.</span></span>
      <button className="btn dark" onClick={() => onTerms(i)}>Review terms</button></div>)}
    {rooms === null ? <div className="pagew"><Skel n={3} /></div> : rooms.length === 0 && !me.invitations.length
      ? <div className="pempty"><b>Nothing is open to you yet</b>When Surge gives you access to a room it appears here.</div>
      : rooms.length > 0 && <section className="psec"><h2>Your rooms</h2>{rooms.map(r => <RoomRow key={r.id} r={r} staff={false} />)}</section>}
    <FileLists openDoc={openDoc} epoch={epoch} />
  </Screen>;
}

// ---------------------------------------------------------------- Questions (outside people)
const isUnread = (t: any) => { const l = t.comments?.[t.comments.length - 1]; return !!l && !l.mine && (!t.read_at || new Date(l.at) > new Date(t.read_at)); };
/** Every thread an outside person can see, across their rooms (a few rooms, so one call each). */
function useBuyerThreads(on: boolean, rooms: any[] | null, epoch: number) {
  const [list, setList] = useState<any[] | null>(null);
  const ids = (rooms || []).map(r => r.id).join(",");
  useEffect(() => {
    if (!on || !rooms) return;
    let live = true;
    Promise.all(rooms.map(r => api.get(`/rooms/${r.id}/threads`).then((ts: any[]) => ts.map(t => ({ ...t, room_id: r.id, room: r.name }))).catch(() => [])))
      .then(xs => { if (live) setList(xs.flat()); });
    return () => { live = false; };
  }, [on, ids, epoch]);   // eslint-disable-line
  return list;
}
function BuyerQuestions({ threads, rooms }: { threads: any[] | null; rooms: any[] | null }) {
  const [show, setShow] = useState<"open" | "done">("open");
  const last = (t: any) => t.comments?.[t.comments.length - 1];
  const list = (threads || []).filter(t => show === "open" ? !t.resolved_at : !!t.resolved_at)
    .sort((a, b) => (last(b)?.at || b.created_at).localeCompare(last(a)?.at || a.created_at));
  return <Screen title="Questions" large below={<div className="psrch"><Segmented<"open" | "done"> label="Show" value={show} onPick={setShow}
    options={[["open", "Open", (threads || []).filter(t => !t.resolved_at).length], ["done", "Answered"]]} /></div>}>
    {threads === null ? <div className="pagew"><Skel kind="thread" n={4} /></div> : !list.length
      ? <div className="pempty"><b>{show === "open" ? "No open questions" : "Nothing answered yet"}</b>{show === "open" && rooms?.length ? "Ask Surge from a room's Questions tab." : ""}</div>
      : <section className="psec">{list.map(t => { const l = last(t), u = isUnread(t);
        return <button key={t.id} className={"prow pq" + (u ? " un" : "")} onClick={() => go(`room/${t.room_id}/comments/${t.id}`)}>
          <Avatar name={l?.author || "?"} org={l?.org} />
          <span className="t"><b>{t.comments?.[0]?.body || "Question"}</b><small>{[t.room, t.page_no ? `page ${t.page_no}` : "", l ? `${l.staff ? "Surge" : l.author.split(" ")[0]} ${ago(l.at)}` : ""].filter(Boolean).join(" · ")}</small></span>
          {u && <span className="udot" aria-label="New" />}</button>; })}</section>}
  </Screen>;
}

// ---------------------------------------------------------------- Settings (staff) and Account (outside people)
const theme = () => document.documentElement.dataset.theme === "dark" ? "dark" : "light";
function Appearance() {
  const [t, setT] = useState(theme);
  const pick = (v: string) => { const d = document.documentElement; d.dataset.theme = v === "dark" ? "dark" : ""; try { localStorage.setItem("vdr:theme", d.dataset.theme); } catch { /* private window */ } setT(v); };
  return <div className="lrow"><span className="lrt"><span className="lrtt">Appearance</span></span>
    <Segmented label="Appearance" value={t} onPick={pick} options={[["light", "Light"], ["dark", "Dark"]]} className="papp-seg" /></div>;
}

// Install: iOS Safari has no prompt of its own, so one line says how; Android Chrome offers its prompt.
let deferred: any = null;
const installSubs = new Set<() => void>();
if (typeof window !== "undefined") window.addEventListener("beforeinstallprompt", e => { e.preventDefault(); deferred = e; installSubs.forEach(f => f()); });
const iosSafari = () => /iP(hone|od|ad)/.test(navigator.userAgent) && /Safari\//.test(navigator.userAgent) && !/CriOS|FxiOS|EdgiOS|OPiOS/.test(navigator.userAgent);
/** The install hint: once per person (dismissed or used, it never comes back), never a banner. */
function InstallHint({ me }: { me: any }) {
  const key = "vdr:install:" + me.account.id;
  const [gone, setGone] = useState(() => { try { return !!localStorage.getItem(key); } catch { return true; } });
  const [, bump] = useState(0);
  useEffect(() => { const f = () => bump(n => n + 1); installSubs.add(f); return () => { installSubs.delete(f); }; }, []);
  if (gone || standalone()) return null;
  const done = () => { try { localStorage.setItem(key, "1"); } catch { /* private window */ } setGone(true); };
  const close = <button className="nb" aria-label="Dismiss" onClick={done}><I n="x" /></button>;
  if (deferred) return <ListGroup><ListRow icon="addhome" title="Install the app" sub="Opens full screen from your home screen" onClick={async () => { const e = deferred; deferred = null; e.prompt(); try { await e.userChoice; } catch { /* closed */ } done(); }} >{close}</ListRow></ListGroup>;
  if (iosSafari()) return <ListGroup><ListRow icon="addhome" title="Add to Home Screen" sub={<>Tap Share <I n="share" s />, then Add to Home Screen</>}>{close}</ListRow></ListGroup>;
  return null;
}
const zoneCity = (z?: string) => { const c = ((z || Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC").split("/").pop() || "").replace(/_/g, " "); return c; };

function SettingsList({ me, openTz, signOut }: PhoneProps) {
  const [a, b] = [SETTINGS_SECTIONS.slice(0, 4), SETTINGS_SECTIONS.slice(4)];
  const row = ([k, label, icon]: [string, string, string]) => <ListRow key={k} icon={icon} title={label} chevron onClick={() => go(`settings/${k}`)} />;
  return <Screen title="Settings" large grouped>
    <ListGroup><ListRow lead={<Avatar name={me.account.name} org={me.account.org} />} title={me.account.name} sub={me.account.email} chevron onClick={() => go("settings/account")} className="pme" /></ListGroup>
    <ListGroup head="Surge">{a.map(row)}</ListGroup>
    <ListGroup>{b.map(row)}</ListGroup>
    <ListGroup head="This device"><Appearance /><ListRow icon="globe" title="Time zone" value={zoneCity(me.account.time_zone)} chevron onClick={openTz} /></ListGroup>
    <InstallHint me={me} />
    <ListGroup><ListRow title="Sign out" className="psign" onClick={signOut} /></ListGroup>
  </Screen>;
}
function SettingsPage({ section, me, reloadMe }: PhoneProps & { section: string }) {
  const s = SETTINGS_SECTIONS.find(x => x[0] === section);
  return <Screen title={s?.[1] || "Settings"} back={{ label: "Settings", to: "settings" }} className="psetp">
    <div className="pagew">{s ? <Suspense fallback={<Skel kind="line" n={6} />}><SettingsSection me={me} section={section} reloadMe={reloadMe} /></Suspense>
      : <Empty title="This page does not exist" />}</div>
  </Screen>;
}
function AccountScreen({ me, openTz, signOut }: PhoneProps) {
  return <Screen title="Account" large grouped>
    <ListGroup><ListRow lead={<Avatar name={me.account.name} org={me.account.org} />} title={me.account.name} sub={`${me.account.email} · ${me.account.org}`} className="pme" /></ListGroup>
    <Suspense fallback={null}><MyDevices /></Suspense>
    <ListGroup head="This device"><Appearance /><ListRow icon="globe" title="Time zone" value={zoneCity(me.account.time_zone)} chevron onClick={openTz} /></ListGroup>
    <InstallHint me={me} />
    <ListGroup><ListRow title="Sign out" className="psign" onClick={signOut} /></ListGroup>
  </Screen>;
}
