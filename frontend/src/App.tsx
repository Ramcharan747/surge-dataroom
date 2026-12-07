import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import { api, forgetTabs } from "./api";
import { Home } from "./Home";
import { Inbox, waitingOn } from "./Rooms";
import { SignIn } from "./SignIn";
import { Avatar, forget, I, initials, isPhone, may, MenuButton, Modal, setZone, Skel, ToastProvider, tone, useAct, useLoad, usePhone, whenSettled } from "./ui";
import { editDoc } from "./links";
import { FileIcon } from "./fileicons";
import { UploadsPanel } from "./Uploads";
import { LinkPage, LinkTarget } from "./LinkPage";
import { Compare, Editor, prefetchRooms, Room, SettingsPage, TimeZoneSelect, Trace, Viewer, zoneToast } from "./lazy";
import { PhoneApp } from "./Phone";
import { Recheck } from "./Devices";
const AccountPage = lazy(() => import("./Devices").then(m => ({ default: m.AccountPage })));   // outside people: Your account (Package Z)

export type Doc = { id: string; name: string; roomId: string; pages?: number; page?: number; tab?: string; mode?: "edit" | "compare"; fileId?: string; from?: number; to?: number;
  find?: string; findAt?: number };       // a search that opened it: its words are marked on the pages
const useHash = () => {
  const [h, setH] = useState(location.hash || "#/");
  useEffect(() => { const f = () => setH(location.hash || "#/"); window.addEventListener("hashchange", f); return () => window.removeEventListener("hashchange", f); }, []);
  return h.slice(2).split("/").filter(Boolean);
};
/** Go to a route (a new history entry). On a phone it waits for a closing sheet's back step to land first. */
export const go = (path: string) => whenSettled(() => { location.hash = "#/" + path; });

/** The token of a share link (#/l/{token}), which has its own page whether or not anyone is signed in. */
const linkToken = () => /^#\/l\/([A-Za-z0-9_-]{1,64})$/.exec(location.hash)?.[1] || null;

export function App() {
  const [me, setMe] = useState<any>(undefined);             // undefined: loading, null: signed out
  const [link, setLink] = useState(linkToken);
  useEffect(() => { const f = () => setLink(linkToken()); window.addEventListener("hashchange", f); return () => window.removeEventListener("hashchange", f); }, []);
  const [ended, setEnded] = useState(false);                // session ended while the app was open
  const [epoch, setEpoch] = useState(0);                    // bumped after signing back in, so screens reload
  // Loaded answers are cached per session; a different person signing in on this tab starts with none.
  const who = useRef<string | null>(null);
  const load = useCallback(() => api.get("/me").then(m => {
    if (who.current !== m.account.id) { forget(); who.current = m.account.id; }
    setZone(m.account.time_zone);           // every date shows in the person's own time zone
    setMe(m); setEnded(false); setEpoch(e => e + 1);
  }).catch(() => setMe((m: any) => m || null)), []);
  useEffect(() => {
    load();
    const out = () => setEnded(true);
    window.addEventListener("vdr:signedout", out);
    return () => window.removeEventListener("vdr:signedout", out);
  }, [load]);
  // The frame drawn by index.html stays until we know who this is, then the app replaces it.
  useEffect(() => {
    if (me === undefined) return;
    document.getElementById("boot")?.remove();
    try { if (me) localStorage.setItem("vdr:in", "1"); else localStorage.removeItem("vdr:in"); } catch { /* private window */ }
  }, [me]);
  // A share link: its own page, then straight to the file (opened) or folder it leads to.
  if (link) return <LinkPage key={link} token={link} onDone={async (t: LinkTarget) => {
    await load();
    if (isPhone()) history.replaceState({ vi: 0 }, "", "#/");      // phone: back from the file goes to Home, not to the link page
    location.hash = t.file_id ? `#/room/${t.room_id}/files/${t.file_id}/open` : `#/room/${t.room_id}/files/${t.folder_id}`;
  }} />;
  if (me === undefined) return null;
  if (me === null) return <SignIn onDone={load} page />;
  return <ToastProvider>
    <Shell me={me} epoch={epoch} reloadMe={load} onSignOut={() => { forget(); who.current = null; setMe(null); setEnded(false); }} />
    <UploadsPanel />
    <Recheck />
    {ended && <div id="lock"><SignIn onDone={load} email={me.account.email}
      note={`Your session ended after ${me.config?.idle_minutes ?? 15} minutes without activity. Sign in again and you are back where you were, with your documents still open.`} /></div>}
  </ToastProvider>;
}

function Shell({ me, epoch, reloadMe, onSignOut }: { me: any; epoch: number; reloadMe: () => void; onSignOut: () => void }) {
  const route = useHash();
  const staff = me.account.is_staff, trace = staff && may(me.account.perms, "oversight.trace");
  const rooms = useLoad<any[]>(() => api.get("/rooms"), [epoch], "/rooms");
  // Open document tabs survive a reload. A restored tab only opens its document (and records a
  // visit) when it is clicked, so reloading the app does not add visits to the log.
  const [docs, setDocs] = useState<Doc[]>(() => { try { return JSON.parse(localStorage.getItem("vdr:tabs:" + me.account.id) || "[]"); } catch { return []; } });
  const [active, setActive] = useState("main");
  const [shown, setShown] = useState<Set<string>>(new Set());
  useEffect(() => { if (active !== "main") setShown(s => s.has(active) ? s : new Set(s).add(active)); }, [active]);
  useEffect(() => { try { localStorage.setItem("vdr:tabs:" + me.account.id, JSON.stringify(docs.map(({ id, name, roomId, pages, mode, fileId, from, to }) => ({ id, name, roomId, pages, mode, fileId, from, to })))); } catch { /* private window */ } }, [docs, me.account.id]);
  const openDoc = useCallback((d: Doc) => {
    setDocs(ds => ds.some(x => x.id === d.id) ? ds.map(x => x.id === d.id ? { ...x, ...d } : x) : [...ds, d]);
    setActive(d.id);
  }, []);
  useEffect(() => {          // "Edit" in a viewer tab opens the editor in its own tab
    const h = (e: Event) => { const f = (e as CustomEvent).detail; if (f?.id) openDoc(editDoc(f, f.roomId)); };
    window.addEventListener("vdr:edit", h); return () => window.removeEventListener("vdr:edit", h);
  }, [openDoc]);
  useEffect(() => {          // "Compare" opens two versions side by side in a tab of its own (Compare.tsx)
    const h = (e: Event) => { const f = (e as CustomEvent).detail; if (f?.id) openDoc({ id: `cmp:${f.id}`, name: f.name, roomId: f.roomId, mode: "compare", fileId: f.id, from: f.from, to: f.to }); };
    window.addEventListener("vdr:compare", h); return () => window.removeEventListener("vdr:compare", h);
  }, [openDoc]);
  const closeDoc = (id: string) => { setDocs(ds => ds.filter(d => d.id !== id)); setActive(a => a === id ? "main" : a); };
  // Going somewhere shows the main pane; dropping "/open" after a share link opened its file does not.
  useEffect(() => { setActive("main"); }, [route.slice(0, 4).join("/")]);   // eslint-disable-line
  const view = route[0] || "home";
  const waiting = (rooms.data || []).reduce((n, r) => n + (r.waiting || 0), 0);
  const recent = (rooms.data || []).slice().sort((a, b) => (b.last_activity || "").localeCompare(a.last_activity || "")).slice(0, 8);
  const room = view === "room" ? rooms.data?.find(r => r.id === route[1]) : null;
  const title = view === "room" ? room?.name || "Room" : view === "trace" ? "Trace a leak" : view === "inbox" ? "Questions" : view === "settings" ? "Settings" : view === "account" && !staff ? "Your account" : staff ? "Rooms" : "Home";
  // The navigation is a column of its own: open, it is 240 px and the page narrows beside it;
  // folded, it is a 64 px rail of icons. The toggle at its foot remembers the choice per browser.
  const [navOpen, setNavOpen] = useState(() => { try { const v = localStorage.getItem("vdr:nav"); return v ? v === "1" : innerWidth >= 1280; } catch { return true; } });
  const toggleNav = () => setNavOpen(o => { try { localStorage.setItem("vdr:nav", o ? "0" : "1"); } catch { /* private window */ } return !o; });
  const theme = () => { const d = document.documentElement, t = d.dataset.theme === "dark" ? "" : "dark"; d.dataset.theme = t; localStorage.setItem("vdr:theme", t); };
  const [tz, setTz] = useState(false);
  const act = useAct();
  const phone = usePhone();
  useEffect(() => { prefetchRooms(); }, []);
  const signOut = async () => { try { await api.post("/auth/signout"); } catch { /* already gone */ } forgetTabs(); location.hash = "#/"; onSignOut(); };

  const tzModal = tz && <Modal title="Time zone" onClose={() => setTz(false)} footer={<><span className="grow" /><button className="btn" onClick={() => setTz(false)}>Done</button></>}>
      <div className="tzlab">Time zone</div>
      <Suspense fallback={<Skel kind="line" n={1} />}><TimeZoneSelect value={me.account.time_zone || ""} onSave={async z => act(() => api.patch("/me", { time_zone: z }), await zoneToast(z)).then(r => { if (r) reloadMe(); return r; })} /></Suspense>
      <div className="tzhelp">Every date and time in the app shows in it.</div>
    </Modal>;
  if (phone) return <PhoneApp me={me} route={route} rooms={rooms} docs={docs} active={active} openDoc={openDoc} closeDoc={closeDoc} epoch={epoch}
    reloadMe={reloadMe} signOut={signOut} waiting={waiting} openTz={() => setTz(true)} tzModal={tzModal} />;
  return <div id="app" className={navOpen ? "navopen" : ""}>
    <div id="banner" />
    <div id="sbw"><aside id="sb">
      {/* Folded, the logo turns into the expand button on hover, as in most apps with a sidebar. */}
      <div className="brand"><span className="logo"><img src="/surge-logo.svg" alt="Surge Private Equity" /></span>
        <button className="sbt" onClick={toggleNav} title={navOpen ? "Collapse sidebar" : "Expand sidebar"} aria-label={navOpen ? "Collapse sidebar" : "Expand sidebar"} aria-expanded={navOpen}><I n="side" /></button></div>
      <button className={"nav " + (view === "home" && active === "main" ? "on" : "")} onClick={() => go("")} title={staff ? "Rooms" : "Home"}>
        <I n={staff ? "grid" : "home"} /><span className="lb">{staff ? "Rooms" : "Home"}</span>
        {staff && <span className="cn">{rooms.data?.length ?? ""}</span>}</button>
      {staff && <button className={"nav " + (view === "inbox" && active === "main" ? "on" : "")} onClick={() => go("inbox")} title="Questions">
        <I n="msg" /><span className="lb">Questions</span>{waiting > 0 && <span className="ct">{waiting}</span>}</button>}
      <div className="sbh">{staff ? "Recent rooms" : "Your rooms"}</div>
      {recent.map(r => <button key={r.id} className={"nav " + (view === "room" && route[1] === r.id && active === "main" ? "on" : "")} onClick={() => go(`room/${r.id}`)} title={r.name}>
        <span className={"rchip t" + tone(r.name)}>{initials(r.name)}</span><span className="lb ell">{r.name}</span>{staff && waitingOn(r) > 0 && <span className="ct">{waitingOn(r)}</span>}</button>)}
      {rooms.data?.length === 0 && <div className="faint lb" style={{ padding: "4px 8px" }}>{staff ? "No rooms yet." : "No rooms are open to you yet."}</div>}
      <div className="sbfoot">
        {trace && <button className={"nav " + (view === "trace" && active === "main" ? "on" : "")} onClick={() => go("trace")} title="Trace a leak"><I n="scan" /><span className="lb">Trace a leak</span></button>}
        {staff && <button className={"nav " + (view === "settings" && active === "main" ? "on" : "")} onClick={() => go("settings")} title="Settings"><I n="gear" /><span className="lb">Settings</span></button>}
        <MenuButton up className="me" items={[
          { label: document.documentElement.dataset.theme === "dark" ? "Light appearance" : "Dark appearance", icon: "moon", fn: theme },
          !staff && { label: "Time zone", icon: "globe", fn: () => setTz(true) },
          { label: "Your account", icon: "user", fn: () => go(staff ? "settings/account" : "account") },
          { label: "Sign out", icon: "out", fn: signOut }]}>
          <Avatar name={me.account.name} org={me.account.org} /><span className="t"><span className="ell" style={{ display: "block", fontWeight: 600 }}>{me.account.name}</span>
            <small className="ell">{me.account.org}</small></span><I n="more" />
        </MenuButton>
      </div>
    </aside></div>
    <main id="mainw">
      <div id="tabs">
        <button className={"tab main " + (active === "main" ? "on" : "")} onClick={() => setActive("main")}>
          <I n={view === "room" ? (room?.kind === "portfolio" ? "building" : "folder") : view === "settings" ? "gear" : view === "trace" ? "scan" : view === "inbox" ? "msg" : staff ? "grid" : "home"} /><span className="ell">{title}</span></button>
        {docs.map(d => <div key={d.id} role="button" tabIndex={0} title={d.name} className={"tab " + (active === d.id ? "on" : "")}
          onClick={() => setActive(d.id)} onKeyDown={e => { if (e.key === "Enter") setActive(d.id); }}>
          {d.mode === "edit" || d.mode === "compare" ? <span className="fic" style={{ width: 18, height: 18 }}><I n={d.mode} s /></span> : <FileIcon name={d.name} />}<span className="ell">{d.mode === "compare" ? `Compare: ${d.name}` : d.name}</span>
          <button className="cl" aria-label={`Close ${d.name}`} onClick={e => { e.stopPropagation(); closeDoc(d.id); }}><I n="x" s /></button></div>)}
      </div>
      <div id="stage">
        <section className="pane" style={{ display: active === "main" ? "flex" : "none" }}>
          {view === "room" ? <Suspense fallback={<RoomLoading staff={staff} />}><Room key={route[1]} roomId={route[1]} tab={route[2] || ""} item={route[3]} openItem={route[4] === "open"} me={me} epoch={epoch} openDoc={openDoc} onChanged={rooms.reload} /></Suspense>
            : view === "trace" && trace ? <Suspense fallback={<div className="pagew"><Skel n={5} /></div>}><Trace rooms={rooms.data || []} /></Suspense>
              : view === "inbox" && staff ? <Inbox openDoc={openDoc} reload={rooms.reload} me={me} />
              : view === "settings" && staff ? <Suspense fallback={<div className="pagew"><Skel n={6} /></div>}><SettingsPage me={me} section={route[1] || ""} reloadMe={reloadMe} /></Suspense>
              : view === "account" && !staff ? <Suspense fallback={<div className="pagew"><Skel n={4} /></div>}><AccountPage /></Suspense>
              : <Home me={me} rooms={rooms.data} openDoc={openDoc} epoch={epoch} reload={() => { rooms.reload(); reloadMe(); }} />}
        </section>
        {docs.map(d => <section key={d.id} className="pane" style={{ display: active === d.id ? "flex" : "none" }}>
          {shown.has(d.id) && <Suspense fallback={<div className="pagew"><Skel kind="line" n={6} /></div>}>{d.mode === "edit" ? <Editor doc={d} me={me} active={active === d.id} onClose={() => closeDoc(d.id)} />
            : d.mode === "compare" ? <Compare key={`${d.from}-${d.to}`} doc={d} me={me} active={active === d.id} onClose={() => closeDoc(d.id)} />
            : <Viewer doc={d} me={me} active={active === d.id} epoch={epoch} onClose={() => closeDoc(d.id)} />}</Suspense>}</section>)}
      </div>
    </main>
    {tzModal}
  </div>;
}

/** What a room shows while its code and data load: the same outline as Room's own loading state. */
const RoomLoading = ({ staff }: { staff: boolean }) => <><div className="rtabs skeltabs" aria-hidden="true">{Array.from({ length: staff ? 8 : 2 }, (_, k) => <b key={k} />)}</div>
  <div className="rec"><div className="rmid"><div className="pagew"><Skel n={7} /></div></div></div></>;
