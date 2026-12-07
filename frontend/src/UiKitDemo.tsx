// The UI kit on one page, for building and checking screens (docs/UI_KIT.md). Development only:
// main.tsx loads it at #/uikit when import.meta.env.DEV is true, so the production build never contains it.
// Demo data only (Project Cedar names from the prototype); nothing here talks to the server.
import { useState } from "react";
import "./uikit-demo.css";
import {
  Act, ActionBar, FilterMenu, FilterValue, I, PageSearch, SelectionBar, ShortcutsSheet, StayToast, ToastProvider, Toggle,
  ViewSwitch, ViewTabs, confirmBox, focusPageSearch, useEscape, usePageKeys, usePhone, useRowMenu, useToast,
} from "./ui";

type F = { n: string; num: string; st: string; size: string; mod: string; upd?: boolean };
const FILES: F[] = [
  { n: "Financial statements FY2022-FY2024.pdf", num: "1.2", st: "Published", size: "212 KB", mod: "14 Nov", upd: true },
  { n: "Quality of earnings summary.pdf", num: "1.3", st: "Published", size: "215 KB", mod: "13 Nov", upd: true },
  { n: "Monthly P&L September 2025.xlsx", num: "1.4", st: "Unpublished", size: "48 KB", mod: "12 Nov" },
];
const GROUPS = ["Halcyon Capital", "Bluestem Partners", "Lattice Industrial"];
let said: (s: string) => void = () => {};

function Row({ f, checked, onCheck }: { f: F; checked: boolean; onCheck: (on: boolean) => void }) {
  const items: Act[] = [
    { label: "Open", icon: "pdf", keys: "↵", run: () => said(`Open ${f.n}`) },
    { label: "Download original", icon: "download", run: () => said(`Download ${f.n}`) },
    { label: "Share", icon: "userplus", run: () => said(`Share ${f.n}`) },
    { label: "Rename", icon: "edit", keys: "F2", group: "view", run: () => said(`Rename ${f.n}`) },
    { label: "Move to", icon: "move", group: "view", run: () => said(`Move ${f.n}`) },
    { label: "Notify people", icon: "bell", group: "view", run: () => said(`Notify about ${f.n}`) },
    { label: f.st === "Published" ? "Unpublish" : "Publish", icon: f.st === "Published" ? "eyeoff" : "eye", group: "out", run: () => said(`Publish toggled on ${f.n}`) },
    { label: "Delete", icon: "trash", danger: true, keys: "⌫", run: async () => { if (await confirmBox({ title: `Delete ${f.n}?`, ok: "Delete", danger: true })) said(`Deleted ${f.n}`); } },
  ];
  const rm = useRowMenu(items, { label: f.n });
  return <tr className={"vkrow" + (checked ? " sel" : "")} tabIndex={0} data-row={f.num} {...rm.rowProps}>
    <td style={{ width: 44 }}><input type="checkbox" className="ck" checked={checked} aria-label={`Select ${f.n}`} onChange={e => onCheck(e.target.checked)} /></td>
    <td className="faint num" style={{ width: 56 }}>{f.num}</td>
    <td><span className="vknm"><I n="pdf" /><span className="ell">{f.n}</span>{f.upd && <small className="mute" style={{ fontWeight: 500 }}>Updated</small>}<span className="grow" />{rm.button}</span></td>
    <td className={f.st === "Unpublished" ? "mute" : ""} style={{ width: 120 }}>{f.st}</td>
    <td className="mute num" style={{ width: 90 }}>{f.size}</td>
    <td className="mute" style={{ width: 90 }}>{f.mod}</td>
  </tr>;
}

function Demo() {
  const toast = useToast(), phone = usePhone();
  const [last, setLast] = useState("");
  said = s => { setLast(s); toast(s); };
  const [view, setView] = useState<"list" | "grid">("list"), [details, setDetails] = useState(false);
  const [checked, setChecked] = useState<Set<string>>(new Set());
  const [viewAs, setViewAs] = useState<string | null>(null);
  const [tab, setTab] = useState("open"), [q, setQ] = useState(""), [flt, setFlt] = useState<FilterValue>({});
  const [stay, setStay] = useState(true), [keys, setKeys] = useState(false);
  const [buyer, setBuyer] = useState(false);
  useEscape(details, () => setDetails(false), "panel");
  useEscape(!!viewAs, () => setViewAs(null), "viewas");
  usePageKeys({ search: focusPageSearch, help: () => setKeys(true), go: { f: () => said("Go to Files"), r: () => said("Go to Requests"), o: () => said("Go to Overview") } });

  const filesMenu: Act[] = [
    { label: "Rename folder", icon: "edit", keys: "F2", run: () => said("Rename folder") },
    { label: "Folder details", icon: "info", run: () => setDetails(true) },
    viewAs ? { label: `Stop viewing as ${viewAs}`, icon: "eyeoff", group: "view", keys: "⇧V", run: () => setViewAs(null) }
      : { label: "View as", icon: "eye", group: "view", keys: "⇧V", items: GROUPS.map(g => ({ label: g, icon: "building", run: () => { setViewAs(g); said(`Viewing as ${g}`); } })) },
    { label: "Select all", icon: "select", group: "view", keys: "⌘A", run: () => setChecked(new Set(FILES.map(f => f.n))) },
    { label: "Duplicates", icon: "copy", group: "view", run: () => said("Duplicates") },
    { label: "Copy link to this folder", icon: "link", group: "out", run: () => said("Link copied") },
    { label: "Invite people", icon: "userplus", group: "room", run: () => said("Invite people") },
    { label: "Room settings", icon: "gear", group: "room", run: () => said("Room settings") },
    { label: "Trace a leaked copy", icon: "scan", group: "room", hidden: buyer, run: () => said("Trace") },
    { label: "Delete folder", icon: "trash", danger: true, off: "Not empty", run: () => said("Delete folder") },
  ];
  const crumbs = <nav className="vkcrb" aria-label="Where you are"><button onClick={() => said("Project Cedar")}>Project Cedar</button><I n="chev" s /><b>01 Financials</b></nav>;
  const toggles = <><ViewSwitch<"list" | "grid"> label="View" value={view} onPick={setView} options={[["list", "List", "list"], ["grid", "Grid", "grid"]]} />
    <Toggle icon="info" label="Details" on={details} onClick={() => setDetails(d => !d)} /></>;
  const n = checked.size;
  return <div className="vkdemo">
    <div className="vkhead"><h1 className="title">UI kit</h1><span className="mute">Development only. Demo data.</span><span className="grow" />
      <label className="vkrole"><input type="checkbox" checked={buyer} onChange={e => setBuyer(e.target.checked)} /> Buyer</label>
      <span className="vklast" aria-live="polite" data-last="">{last}</span></div>

    <section className="vksec" data-demo="files">
      <div className="vkcap">Files: page bar and selection bar</div>
      {n > 0
        ? <SelectionBar count={n} noun="file" onClear={() => setChecked(new Set())}
          menu={[{ label: "Move to", icon: "move", run: () => said(`Move ${n}`) }, { label: "Notify people", icon: "bell", run: () => said(`Notify ${n}`) },
            { label: "Publish", icon: "eye", run: () => said(`Publish ${n}`) }, { label: "Unpublish", icon: "eyeoff", run: () => said(`Unpublish ${n}`) },
            { label: "Delete", icon: "trash", danger: true, keys: "⌫", run: () => said(`Delete ${n}`) }]}
          secondary={[{ label: "Share", icon: "userplus", run: () => said(`Share ${n}`) }]}
          primary={{ label: "Download", icon: "download", run: () => said(`Download ${n}`) }} />
        : buyer
          ? <ActionBar scope={crumbs} toggles={toggles} sheetTitle="01 Financials"
            menu={[{ label: "Request edit access", icon: "edit", run: () => said("Request edit access") }, { label: "Ask for the whole folder", icon: "folder", run: () => said("Ask for the folder") }, { label: "Add to starred", icon: "star", run: () => said("Starred") }]}
            primary={{ label: "Upload", icon: "upload", keys: "U", run: () => said("Upload") }} />
          : <ActionBar scope={crumbs} toggles={toggles} menu={filesMenu} sheetTitle="01 Financials"
            secondary={[{ label: "Share", icon: "userplus", keys: "⇧S", run: () => said("Share folder") }]}
            primary={{ label: "New", icon: "plus", keys: "N", items: [
              { label: "Upload files", icon: "upload", keys: "U", run: () => said("Upload files") },
              { label: "Upload folder", icon: "folder", run: () => said("Upload folder") },
              { label: "New folder", icon: "folderplus", keys: "⇧N", run: () => said("New folder") },
              { label: "Word document", icon: "word", group: "view", run: () => said("New Word document") },
              { label: "Excel workbook", icon: "grid", group: "view", run: () => said("New Excel workbook") },
              { label: "PowerPoint presentation", icon: "pages", group: "view", run: () => said("New PowerPoint presentation") }] }} />}
      {viewAs && <div className="vkline"><I n="eye" /><b>Viewing as {viewAs}</b><span className="grow" /><button className="abtn ab-sec" onClick={() => setViewAs(null)}>Exit</button></div>}
      <div className="vkbody">
        <table className="vktable"><tbody>{FILES.map(f => <Row key={f.n} f={f} checked={checked.has(f.n)}
          onCheck={on => setChecked(s => { const x = new Set(s); if (on) x.add(f.n); else x.delete(f.n); return x; })} />)}</tbody></table>
        {details && !phone && <aside className="vkside"><div className="h2">01 Financials</div><div className="mute">3 files</div></aside>}
      </div>
    </section>

    <section className="vksec" data-demo="requests">
      <div className="vkcap">Requests: view tabs, search and Filter</div>
      <ActionBar scope={<button className="abtn ab-ghost" onClick={() => said("Bidder")}>All bidders<I n="down" s /></button>}
        menu={[{ label: "Import a list", icon: "upload", run: () => said("Import") }, { label: "Download the template", icon: "download", run: () => said("Template") },
          { label: "Export to Excel", icon: "export", keys: "⇧E", group: "out", run: () => said("Export") }]}
        primary={{ label: "New request", icon: "plus", keys: "N", run: () => said("New request") }} keys={false} />
      <ViewTabs value={tab} onChange={setTab} label="Requests" tabs={[{ key: "open", label: "Open", count: 17 }, { key: "overdue", label: "Overdue", count: 2, urgent: true }, { key: "done", label: "Done", count: 3 }, { key: "all", label: "All", count: 26 }]}
        right={<><PageSearch value={q} onChange={setQ} placeholder="Find a request" /><FilterMenu value={flt} onChange={setFlt} groups={[
          { key: "status", label: "Status", multi: true, options: [["open", "Open"], ["progress", "In progress"], ["submitted", "Submitted"]] },
          { key: "owner", label: "Owner", any: "Anyone", options: [["me", "Mine"], ["none", "No owner"]] }]} /></>} />
      <div className="vkbody vkpad mute">Tab {tab}{q && `, search "${q}"`}{Object.keys(flt).length ? `, filters ${JSON.stringify(flt)}` : ""}</div>
    </section>

    <section className="vksec" data-demo="rooms">
      <div className="vkcap">Rooms: a page title, one menu item shown as a button</div>
      <ActionBar title="Rooms" scope={null} keys={false} menu={[{ label: "Import rooms", icon: "upload", run: () => said("Import rooms") }]}
        primary={{ label: "New room", icon: "plus", keys: "N", run: () => said("New room") }} />
    </section>

    <section className="vksec" data-demo="viewer">
      <div className="vkcap">Viewer: Comments with its count, Tools, Edit, Download, Share</div>
      <ActionBar scope={<b className="ell">Quality of earnings summary.pdf</b>} keys={false} menuLabel="Tools"
        toggles={<Toggle icon="msg" label="Comments" count={4} onClick={() => said("Comments")} />}
        menu={[{ label: "Redact", icon: "redact", keys: "⇧R", run: () => said("Redact") }, { label: "Compare versions", icon: "compare", keys: "⇧C", run: () => said("Compare") },
          { label: "Who has read it", icon: "activity", keys: "⇧A", group: "view", run: () => said("Who has read it") }, { label: "About this view", icon: "info", group: "out", run: () => said("About this view") }]}
        secondary={[{ label: "Edit", icon: "edit", fold: true, run: () => said("Edit") }, { label: "Download", icon: "download", fold: true, run: () => said("Download") }]}
        primary={{ label: "Share", icon: "userplus", fold: true, run: () => said("Share") }} />
      <div className="vkbody vkpad"><button className="abtn ab-sec" onClick={() => setStay(true)}>Show the version notice</button></div>
    </section>
    {stay && <StayToast msg="Version 4 is out" action={{ label: "Open it", run: () => said("Opened version 4") }} onClose={() => setStay(false)} />}
    {keys && <ShortcutsSheet onClose={() => setKeys(false)} rows={[["Open the page's More or Tools menu", "."], ["Run a menu item with the menu closed", "⇧V · ⇧S"], ["Search on this page", "/"],
      ["Go to a room tab", "G"], ["Primary action", "N · U"], ["Close a menu, then a panel, then the selection, then View as", "Esc"], ["This list", "?"]]} />}
  </div>;
}
export function UiKitDemo() { return <ToastProvider><Demo /></ToastProvider>; }
