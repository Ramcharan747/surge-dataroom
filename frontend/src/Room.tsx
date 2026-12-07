import { useCallback, useEffect, useRef, useState } from "react";
import { NoAccess } from "./Share";
import { FilesTab } from "./Files";
import { ActivityTab } from "./Activity";
import { RoomSettings } from "./RoomSettings";
import { api } from "./api";
import { Doc, go } from "./App";
import { CommentsTab, isUnread, needsReply } from "./Comments";
import { AccessTab, InviteModal, PeopleTab } from "./People";
import { Associations, OverviewTab, OvPage, PhoneOverview, RecordCard } from "./Record";
import { editDoc } from "./links";
import { RequestsTab } from "./Requests";
import { ActionSheet, Empty, fmtDate, I, isoDay, ListGroup, ListRow, may, MenuButton, MenuItem, NavButton, replaceRoute, Screen, Skel, TabBar, TabItem, useLoad, initials, tone, usePhone, useToast } from "./ui";

const KINDS_OF = (k: string) => ({ deal: "Deal room", investor: "Investor room", portfolio: "Portfolio company" } as Record<string, string>)[k] || "Deal room";

export function Room({ roomId, tab, item, openItem, me, epoch, openDoc, onChanged }: { roomId: string; tab: string; item?: string; openItem?: boolean; me: any; epoch: number; openDoc: (d: Doc) => void; onChanged?: () => void }) {
  const room = useLoad<any>(() => api.get(`/rooms/${roomId}`), [roomId, epoch], `/rooms/${roomId}`);
  const phone = usePhone(), toast = useToast();
  const [sheet, setSheet] = useState<null | "upload" | "preview">(null);     // phone: the action sheets behind Upload and Preview as
  const [ovPage, setOvPage] = useState<OvPage>(null);                        // phone: About, Protection, Rules from the Overview's ⋯
  const [navEl, setNavEl] = useState<HTMLElement | null>(null);              // phone: where a tab puts its own nav buttons (Activity's filter)
  const threads = useLoad<any[]>(() => api.get(`/rooms/${roomId}/threads`), [roomId, epoch], `/rooms/${roomId}/threads`);
  const [invite, setInvite] = useState<string | boolean>(false);
  const [viewAs, setViewAs] = useState<any>(null);     // View as, started from People, Access or the record card
  // a document tab changed a file (a redaction, a new version): show it here without a reload
  const { reload: reloadRoom } = room, { reload: reloadThreads } = threads;
  useEffect(() => {
    const h = (e: Event) => { if ((e as CustomEvent).detail?.roomId === roomId) { reloadRoom(); reloadThreads(); onChanged?.(); } };
    window.addEventListener("vdr:changed", h); return () => window.removeEventListener("vdr:changed", h);
  }, [roomId, reloadRoom, reloadThreads, onChanged]);
  // Upload from the record card or the right column: the picker opens in the click itself (browsers
  // only allow that), then the Files tab takes the chosen files into the chosen folder.
  const picker = useRef<HTMLInputElement>(null), pickTo = useRef<string>("");
  const [pending, setPending] = useState<{ folder: string; files: File[]; n: number } | null>(null);
  const [sideEl, setSideEl] = useState<HTMLElement | null>(null);
  const lastSide = useRef<string | null>(null);
  const [details, setDetails] = useState(false);        // the Files details pane is open: the column slides in
  const onSide = useCallback((on: boolean) => setDetails(on), []);
  const setPreview = (g: any) => { setViewAs({ ...g, n: Date.now() }); go(`room/${roomId}/files`); };
  const firms = useLoad<any[]>(() => !room.data ? new Promise<any[]>(() => {}) : room.data.is_staff ? api.get(`/rooms/${roomId}/firms`) : Promise.resolve([]), [roomId, epoch, room.data], `/rooms/${roomId}/firms`);
  const r = room.data;
  // #/room/{id}/files/{file}/open (where a share link leads): open the file in its own tab once, then
  // stay on the file in the list, so going back to the room does not open it again.
  useEffect(() => {
    if (!openItem || !r || !item) return;
    const f = r.files.find((x: any) => x.id === item);
    if (f) openDoc({ id: f.id, name: f.name, roomId, pages: f.pages });
    replaceRoute(`room/${roomId}/files/${item}`);
  }, [openItem, r, item]);   // eslint-disable-line
  if (room.error && item && !me.account.is_staff) return <NoAccess id={item} />;
  if (room.error && phone) return <Screen title="Room" back={{ label: me.account.is_staff ? "Rooms" : "Home", to: "", exact: true }}><div className="pagew"><Empty title="This room is not available">{room.error}
    {me.invitations?.length > 0 && <div style={{ marginTop: 6 }}>You have an invitation waiting. Accept its terms on Home to enter.</div>}</Empty></div></Screen>;
  if (room.error) return <div className="pagew"><Empty title="This room is not available">{room.error}
    {me.invitations?.length > 0 && <div style={{ marginTop: 6 }}>You have an invitation waiting. Accept its terms on the Home page to enter.</div>}
    <div style={{ marginTop: 12 }}><button className="btn" onClick={() => go("")}>Go to Home</button></div></Empty></div>;
  if (!r && phone) return <Screen title="" large back={{ label: me.account.is_staff ? "Rooms" : "Home", to: "", exact: true }}><div className="pagew"><Skel n={7} /></div></Screen>;
  if (!r) return <><div className="rtabs skeltabs" aria-hidden="true">{Array.from({ length: me.account.is_staff ? 8 : 2 }, (_, k) => <b key={k} />)}</div>
    <div className="rec"><div className="rmid"><div className="pagew"><Skel n={7} /></div></div></div></>;
  const staff = r.is_staff, th = threads.data || [];
  const reload = () => { room.reload(); threads.reload(); onChanged?.(); };
  const open = (fileId: string, page?: number, side?: string, name?: string) => {
    const f = r.files.find((x: any) => x.id === fileId) || (name && { id: fileId, name });
    if (f && side === "edit") openDoc(editDoc(f, roomId));      // editing opens its own document tab (Editor.tsx)
    else if (f) openDoc({ id: f.id, name: f.name, roomId, pages: f.pages, page, tab: side });
  };
  const t = tab || (staff ? "overview" : "files");
  // a link to a file or folder this person cannot see: the No access page, with Request access
  if (!staff && t === "files" && item && !r.files.some((f: any) => f.id === item) && !r.folders.some((f: any) => f.id === item)) return <NoAccess id={item} />;
  const rq = r.request_counts || { total: 0, waiting: 0 };
  const tabs: [string, string, number?][] = staff
    ? [["overview", "Overview"], ["files", "Files", r.files.filter((f: any) => f.status === "review").length], ["requests", "Requests", rq.waiting], ["people", "People", (r.open_requests || []).length], ["access", "Access"],
      ["comments", "Comments", th.filter(needsReply).length], ...(may(r.can, "oversight.activity") ? [["activity", "Activity"] as [string, string]] : []), ["settings", "Settings"]]
    : [["files", "Files"], ...(rq.total || r.room.outside_requests ? [["requests", "Requests", rq.waiting] as [string, string, number]] : []), ["comments", "Questions", th.length]];
  const onUpload = (folderId: string) => { pickTo.current = folderId; picker.current?.click(); };
  const onInvite = () => setInvite(true);
  const filesHere = t === "files" || !(staff ? ["overview", "requests", "people", "access", "comments", "activity", "settings", ...(phone ? ["more"] : [])] : ["requests", "comments"]).includes(t);
  const side = filesHere && details ? "files" : t === "requests" && details ? "requests" : staff && t === "overview" ? "overview" : null;
  if (side) lastSide.current = side;
  const shownSide = side || lastSide.current;
  const body = t === "overview" && staff ? <OverviewTab r={r} threads={th} firms={firms.data} open={open} loading={threads.data === null} reload={reload} />
    : t === "people" && staff ? <PeopleTab room={r} reload={reload} onInvite={g => setInvite(g || true)} onPreview={setPreview} />
      : t === "access" && staff ? <AccessTab room={r} reload={reload} onPreview={setPreview} />
        : t === "comments" ? <CommentsTab loading={threads.data === null} room={r} me={me} threads={th} reload={threads.reload} openDoc={(id, p) => open(id, p, "comments")} focus={item} />
          : t === "requests" ? <RequestsTab room={r} side={sideEl} onSide={onSide} focus={item} openFile={(id, name) => open(id, undefined, undefined, name)} reloadRoom={() => room.reload()} />
          : t === "activity" && staff && may(r.can, "oversight.activity") ? <ActivityTab room={r} focus={item} nav={navEl} openFile={(id, p) => open(id, p)} />
          : t === "settings" && staff ? <RoomSettings roomId={roomId} room={r} onChanged={reload} />
            : <FilesTab room={r} threads={th} reload={reload} open={open} openDoc={openDoc} side={sideEl} pending={pending} focus={item} onSide={onSide} viewAsFirst={viewAs} />;
  const picks = <>
    <input ref={picker} type="file" multiple hidden onChange={e => { const fs = [...(e.target.files || [])]; e.target.value = "";
      if (fs.length) { setPending({ folder: pickTo.current, files: fs, n: Date.now() }); if (!filesHere) go(`room/${roomId}/files`); } }} />
    {invite && <InviteModal room={r} group={typeof invite === "string" ? invite : undefined} onClose={() => setInvite(false)} onDone={() => { setInvite(false); reload(); go(`room/${roomId}/people`); }} />}
  </>;
  if (phone) {
    // A room on a phone (docs/PHONE.md section 1): the room's own tab bar replaces the app's; People,
    // Access, Activity and Settings live under More; the room's actions sit in the nav bar's ⋯ and in More.
    const can = (p: string) => may(r.can, p);
    const upFolders = r.folders.filter((f: any) => staff ? can("files.upload") : f.can_upload);
    const copyLink = () => navigator.clipboard?.writeText(`${location.origin}/#/room/${roomId}`).then(() => toast("Link copied. Only people with access to this room can open it."));
    const under = ["people", "access", "activity", "settings"].includes(t), inMore = under || t === "more";
    const tabItem = (k: string, label: string, icon: string, badge?: number | boolean): TabItem =>
      ({ key: k, label, icon, badge, on: k === "more" ? inMore : t === k || (k === "files" && filesHere && !inMore), onPress: () => replaceRoute(`room/${roomId}/${k}`) });
    const roomTabs = staff ? [tabItem("overview", "Overview", "dash"), tabItem("files", "Files", "folder", r.files.filter((f: any) => f.status === "review").length),
      tabItem("requests", "Requests", "checklist", rq.waiting), tabItem("comments", "Q&A", "msg", th.filter(needsReply).length), tabItem("more", "More", "dots", (r.open_requests || []).length > 0)]
      : [tabItem("files", "Files", "folder"), ...(rq.total || r.room.outside_requests ? [tabItem("requests", "Requests", "checklist", rq.waiting)] : []), tabItem("comments", "Questions", "msg", th.filter(isUnread).length)];
    const preview = { label: "Preview as a bidder", icon: "eye", fn: () => setSheet("preview") };
    const settingsItem = { label: "Room settings", icon: "gear", fn: () => go(`room/${roomId}/settings`) };
    // Figma group 4: the Overview's ⋯ holds the room's facts and the two room actions; Files keeps + (upload)
    // and a ⋯ of its own; Requests and Q&A put their own buttons in the nav bar (NavSlot), so the room adds none there.
    const ovItems: MenuItem[] = [{ label: "About this room", icon: "info", fn: () => setOvPage("about") }, { label: "Protection", icon: "shield", fn: () => setOvPage("protect") },
      { label: "Room rules", icon: "checklist", fn: () => setOvPage("rules") }, preview, settingsItem];
    const filesItems = [
      can("people.invite") && { label: "Invite people", icon: "userplus", fn: onInvite }, preview,
      { label: "Copy link to this room", icon: "link", fn: copyLink },
      can("oversight.trace") && { label: "Trace a leaked copy", icon: "scan", fn: () => go("trace") }, settingsItem,
    ].filter(Boolean) as MenuItem[];
    const label = (k: string) => ({ files: "Files", requests: "Requests", comments: staff ? "Q&A" : "Questions", more: "More", people: "People", access: "Access", activity: "Activity", settings: "Room settings" } as any)[k] || "Files";
    const navActs = !staff ? undefined
      : t === "overview" ? <MenuButton className="nb" label="Room actions" sheetTitle={r.room.name} items={ovItems}><I n="more" /></MenuButton>
      : filesHere && !inMore ? <>{upFolders.length > 0 && <NavButton icon="plus" label="Upload" onClick={() => setSheet("upload")} />}
          <MenuButton className="nb" label="Room actions" sheetTitle={r.room.name} items={filesItems}><I n="more" /></MenuButton></>
      : t === "people" && can("people.invite") ? <NavButton icon="plus" label="Invite people" onClick={onInvite} />
      : t === "activity" ? <span ref={setNavEl} className="pnav" />
      : undefined;
    // Files draws its own screens on a phone (FilesPhone.tsx: "Files" or the folder as the large title, back to the parent)
    if (filesHere) return <>{body}<TabBar items={roomTabs} />{picks}</>;
    const own = staff && (t === "overview" || under);    // pages drawn for the phone by their own code, not the desktop columns
    // the Overview's title is the room; every other tab's title is its section, with the room under it
    const title = staff && t === "overview" ? r.room.name : label(t);
    const subline = staff && t === "overview" ? [KINDS_OF(r.room.kind), r.room.stage].filter(Boolean).join(" · ")
      : t === "access" ? "Who can open which folders"
      : staff ? r.room.name : `${r.room.name}${r.access_ends_at ? ` · access ends ${fmtDate(r.access_ends_at)}` : ""}`;
    return <>
      <Screen key={t} title={title} large grouped={["overview", "more", "access", "settings"].includes(t)} sub={subline}
        className={"proom" + (t === "overview" ? " pov" : "") + (own ? " pown p-" + t : "")}
        back={under ? { label: "More", to: `room/${roomId}/more`, exact: true } : { label: staff ? "Rooms" : "Home", to: "", exact: true }} actions={navActs}>
        {staff && t === "more" ? <PhoneMore r={r} onPreview={() => setSheet("preview")} />
        : staff && t === "overview" ? <PhoneOverview r={r} threads={th} firms={firms.data} open={open} loading={threads.data === null} reload={reload} page={ovPage} setPage={setOvPage} />
        : own ? body : <div className="rec">
          <div className="rmid"><div className="rbody">{body}</div></div>
          <aside className={"rcol r " + (staff ? "" : "out ") + (shownSide === "files" ? "files " : shownSide === "requests" ? "files reqs " : "") + (side ? "" : "off")} aria-hidden={!side}><div className="rin">
            {side === "overview" && <Associations r={r} threads={th} firms={firms.data} open={open} onInvite={onInvite} onPreview={setPreview} onUpload={onUpload} />}
            {(side === "files" || side === "requests") && <div ref={setSideEl} />}
          </div></aside>
        </div>}
      </Screen>
      <TabBar items={roomTabs} />
      {sheet === "upload" && <ActionSheet title="Upload to" onClose={() => setSheet(null)}
        items={upFolders.map((f: any) => ({ label: f.name, icon: f.is_inbox ? "inbox" : "folder", fn: () => onUpload(f.id) }))} />}
      {sheet === "preview" && <ActionSheet title="See the room as" onClose={() => setSheet(null)}
        items={r.groups.length ? r.groups.map((g: any) => ({ label: g.name, icon: "eye", sub: `${g.people} ${g.people === 1 ? "person" : "people"}`, fn: () => setPreview(g) }))
          : [{ note: "No groups yet. Invite people first." }, can("people.invite") && { label: "Invite people", icon: "userplus", fn: onInvite }]} />}
      {picks}
    </>;
  }
  const tabRow = <div className="rtabs" role="tablist">{tabs.map(([k, l, n]) => <button key={k} className={t === k ? "on" : ""} onClick={() => go(`room/${roomId}/${k}`)}>{l}{n ? <span className="n">{n}</span> : null}</button>)}</div>;
  return <>
    {!staff && <div className="ohead">
      <span className={"rchip t" + tone(r.room.name)}>{initials(r.room.name)}</span>
      <div className="ohl"><h1 className="ell">{r.room.name}</h1><span className="ell">Shared by Surge{r.access_ends_at ? ` · Your access ends ${fmtDate(r.access_ends_at)}` : ""}</span></div>
      {r.can_ask !== false && <button className="btn" onClick={() => go(`room/${roomId}/comments`)}><I n="msg" />Ask Surge</button>}
    </div>}
    {tabRow}
    <div className="rec">
      {staff && <RecordCard r={r} reload={reload} onInvite={onInvite} onPreview={setPreview} onUpload={onUpload} shown={t === "overview"} />}
      <div className="rmid">
        <div className="rbody" key={t}>{body}</div>
      </div>
      {/* Linked firms, groups, files and questions sit beside the Overview only, and Files keeps a details
          panel for the selected file. Other tabs use the full width. The column slides rather than jumps, and
          keeps what it showed while it closes. */}
      <aside className={"rcol r " + (staff ? "" : "out ") + (shownSide === "files" ? "files " : shownSide === "requests" ? "files reqs " : "") + (side ? "" : "off")} aria-hidden={!side}><div className="rin">
        {shownSide === "overview" && <Associations r={r} threads={th} firms={firms.data} open={open} onInvite={onInvite} onPreview={setPreview} onUpload={onUpload} />}
        {(shownSide === "files" || shownSide === "requests") && <div ref={setSideEl} />}
      </div></aside>
    </div>
    {picks}
  </>;
}

/** The room's More tab on a phone (Figma group 4): People, Access, Activity, then Preview as a bidder and Room settings. */
function PhoneMore({ r, onPreview }: { r: any; onPreview: () => void }) {
  const rid = r.room.id, oversee = may(r.can, "oversight.activity");
  const acts = useLoad<any[]>(() => oversee ? api.get(`/rooms/${rid}/activity`) : Promise.resolve([]), [rid, oversee], oversee ? `/rooms/${rid}/activity` : null);
  const today = isoDay(new Date().toISOString()), n = (acts.data || []).filter((a: any) => isoDay(a.at) === today).length;
  const people = r.groups.reduce((k: number, g: any) => k + (g.people || 0), 0);
  return <div className="pmore">
    <ListGroup>
      <ListRow icon="users" title="People" value={String(people)} badge={(r.open_requests || []).length || undefined} chevron onClick={() => go(`room/${rid}/people`)} />
      <ListRow icon="key" title="Access" chevron onClick={() => go(`room/${rid}/access`)} />
      {oversee && <ListRow icon="activity" title="Activity" value={acts.data ? `${n} today` : undefined} chevron onClick={() => go(`room/${rid}/activity`)} />}
    </ListGroup>
    <ListGroup>
      <ListRow icon="eye" title="Preview as a bidder" chevron onClick={onPreview} />
      <ListRow icon="gear" title="Room settings" chevron onClick={() => go(`room/${rid}/settings`)} />
    </ListGroup>
  </div>;
}
