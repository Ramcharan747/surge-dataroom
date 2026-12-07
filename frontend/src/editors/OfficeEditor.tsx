// Word, Excel and PowerPoint in Collabora Online. The frame is served from our own origin under
// /office/ (the API forwards it to the service on the server), so no other address or tunnel is
// needed and the browser never talks to anything but the data room. The document itself reaches
// the editor server to server over WOPI with a short-lived token tied to this staff session.
//
// Opened before it is asked for (package B, 16 Nov 2026): the frame is posted the moment the pointer
// reaches Edit (links.warmEdit -> preopen), with vdr_open instead of a token, so the server makes the
// token with the page in one request. Until the editor tab takes it, it loads out of sight in a layer of
// its own; then it is laid exactly over the tab's editor area. An iframe that is moved in the page loads
// again from nothing, so it is never moved: it stays in the layer and follows the area.
import { FONT_FACE, FONT_STACK } from "../font";
import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { frameAt, learnFrame } from "../links";
import type { EditorProps } from "../Editor";

type Msg = { MessageId: string; Values?: any };
// Menu entries that lead out of the data room, or duplicate our own bar.
export const HIDE_MENU = ["downloadas", "print", "saveas", "exportas", "exportpdf", "shareas", "rev-history", "insertgraphicremote",
  "insertmultimedia", "remotelink", "remoteaicontent", "about", "feedback", "latestupdates", "online-help", "keyboard-shortcuts",
  "report-an-issue", "signdocument", "zoteroaddeditbibliography", "zoteroSetDocPrefs", "closedocument", "fullscreen", "serveraudit", "togglemenubar"];
// Buttons: those that duplicate our bar (save, close), lead out of the room, or are not needed to
// write (Ram, 12 Nov: keep only what is necessary). What stays: undo, styles, font, size, bold,
// italic, underline, colours, alignment and lists.
export const HIDE_BUTTONS = ["save", "print", "closebutton", "fullscreen", "help", "userlist", "zoteroaddeditcitation", "zoteroaddnote",
  "formatpaintbrush", "reset", "strikeout", "linespacing", "sidebar", "insertannotation", "inserttable", "insertgraphic",
  "inserthyperlink", "insertsymbol", "charmapcontrol", "setborderstyle", "editannotation", "showresolvedannotations"];

// Our look on top of the editor's own: the frame is on our origin, so a stylesheet can be added to it
// without changing Collabora's code. Removes the title row, logo, mode switch, user list and share
// button, and puts the bars in the system font and Surge's colours.
export const SURGE_CSS = `
#document-titlebar,#document-name-input,#document-last-saved,#toolbar-logo,.document-logo,#viewMode,#userListHeader,
#shareAsContainer,#menu-form,#menu-help,#save-toptoolbar,#print-toptoolbar,#closebuttonwrapper,#closebuttonwrapperseparator,
#main-menu,.main-nav,#navigator-floating-icon,#floating-navigator,#breaksidebar,#sidebar-toptoolbar,
[id^=formatpaintbrush],[id^=reset],#breakreset,[id^=strikeout],[id^=linespacing],#breakspacing,[id^=sidebar]{display:none!important}
:root{--cool-font:${FONT_STACK}!important}
body,#main-menu,#toolbar-wrapper,.jsdialog,.ui-combobox,#toolbar-down,.cool-font,#document-container{font-family:${FONT_STACK}!important}
${FONT_FACE}
#main-menu>li>a{font-size:13px!important;color:#08142f}
#document-header{min-height:0!important;height:auto!important}
#toolbar-wrapper{border-bottom:1px solid #e2e5ec!important}
.unotoolbutton.selected,.unotoolbutton.checked,.toolbox .selected{background-color:#e8ecf3!important}
`;
// The editor's first-run tour, once per kind of document, is not needed inside the data room.
export const SEEN = ["text", "spreadsheet", "presentation", "drawing"].map(t => `${t}.onboardingTourSeen`);

// ------------------------------------------------------------------ frames opened ahead, and the one each tab shows
type Slot = {
  fileId: string; frame: HTMLIFrameElement; at: number; timer?: number;
  status: "loading" | "ready" | "failed"; failure: string; styled: boolean;
  owner: ((m: Msg) => void) | null;
  version?: number;          // set when kept after its tab closed: the version it shows
};
const slots = new Map<string, Slot>();   // by file: the frame opened ahead, or the one its tab shows
const live = new Set<Slot>();            // every frame in the page (two tabs of one file each have their own)
const KEEP = 60000;          // a frame opened on the pointer and not taken by a tab is closed after a minute
const KEEP_CLOSED = 120000;  // a tab closed without a change keeps its editor this long, hidden: opening it again is instant
const MAX_AHEAD = 2;         // at most this many waiting, so passing the pointer over a list opens nothing much
let layer: HTMLDivElement | null = null;

const send = (s: Slot, MessageId: string, Values: any = {}) =>
  s.frame.contentWindow?.postMessage(JSON.stringify({ MessageId, SendTime: Date.now(), Values }), location.origin);

function style(s: Slot) {
  // Our look, added to the frame as soon as it has a document (Frame_Ready), so it is in before anything shows.
  if (s.styled) return;
  try {
    const w = s.frame.contentWindow as any, d = s.frame.contentDocument!;
    const sheet = new w.CSSStyleSheet();
    sheet.replaceSync(SURGE_CSS); d.adoptedStyleSheets = [...d.adoptedStyleSheets, sheet];
    s.styled = true;
  } catch { /* the editor still works with its own look */ }
}

function route(e: MessageEvent) {
  if (e.origin !== location.origin) return;
  let s: Slot | undefined;
  for (const x of live) if (x.frame.contentWindow === e.source) { s = x; break; }
  if (!s) return;
  let m: Msg;
  try { m = typeof e.data === "string" ? JSON.parse(e.data) : e.data; } catch { return; }
  if (!m?.MessageId) return;
  const v = m.Values || {};
  if (m.MessageId === "App_LoadingStatus") {
    if (v.Status === "Frame_Ready") {
      // Strip what Surge does not need before the document even shows.
      HIDE_BUTTONS.forEach(id => send(s!, "Remove_Button", { id }));
      style(s);
    }
    if (v.Status === "Document_Loaded" && s.status !== "ready") {
      send(s, "Host_PostmessageReady");
      style(s);
      HIDE_MENU.forEach(id => send(s!, "Hide_Menu_Item", { id }));
      send(s, "Hide_Menubar");
      HIDE_BUTTONS.forEach(id => send(s!, "Remove_Button", { id }));
      s.status = "ready";
    }
    if (v.Status === "Failed") { s.status = "failed"; s.failure = "The editor could not open this file."; }
  }
  s.owner?.(m);
}

function layerEl(): HTMLDivElement {
  if (!layer) {
    layer = document.createElement("div");
    layer.className = "officelayer";
    // Painted above the app's own panes (z-index auto) and below its menus, dialogs and toasts (z-index 50 and up).
    Object.assign(layer.style, { position: "fixed", left: "0", top: "0", width: "0", height: "0", zIndex: "0" });
    document.body.appendChild(layer);
    window.addEventListener("message", route);
  }
  return layer;
}

function hide(f: HTMLIFrameElement) {
  // Out of sight but where, and as large as, the editor area will be (below the tabs and the editor's bar), so the
  // editor lays out its page and asks for its tiles once, for the size it will be shown at.
  const m = document.getElementById("mainw")?.getBoundingClientRect();
  const r = m && m.width > 0 ? { left: m.left, top: m.top + 40 + 49, width: m.width, height: Math.max(200, m.height - 40 - 49) }
    : { left: 0, top: 0, width: 1200, height: 800 };
  Object.assign(f.style, { visibility: "hidden", pointerEvents: "none", left: `${r.left}px`, top: `${r.top}px`, width: `${r.width}px`, height: `${r.height}px` });
}

/** A tab closed with nothing changed: its editor stays open, hidden, for the next opening of the file (measured
 *  16 Nov: closing and opening again within about 3 s otherwise meets Collabora still unloading the document,
 *  which refuses it and the page connects again, about 1.1 s more). Any change, save or discard closes it instead. */
function release(s: Slot, version: number) {
  s.owner = null; s.version = version;
  delete s.frame.dataset.vdrEditor;
  hide(s.frame);
  if (slots.get(s.fileId) && slots.get(s.fileId) !== s) { close(s); return; }
  slots.set(s.fileId, s);
  const waiting = [...slots.values()].filter(x => !x.owner && x !== s).sort((a, b) => a.at - b.at);
  while (waiting.length >= MAX_AHEAD) close(waiting.shift()!);
  clearTimeout(s.timer);
  s.timer = window.setTimeout(() => close(s), KEEP_CLOSED);
}

function close(s: Slot) {
  clearTimeout(s.timer);
  s.owner = null;
  s.frame.remove();                 // the editor's session ends: as closing the tab always did
  live.delete(s);
  if (slots.get(s.fileId) === s) slots.delete(s.fileId);
}

function launch(fileId: string, frame: string): Slot {
  const f = document.createElement("iframe");
  const name = "co_" + Math.random().toString(36).slice(2);
  f.name = name; f.title = "Editor"; f.setAttribute("allow", "clipboard-read; clipboard-write");
  Object.assign(f.style, { position: "fixed", border: "0", background: "transparent" });
  hide(f);
  layerEl().appendChild(f);
  const s: Slot = { fileId, frame: f, at: Date.now(), status: "loading", failure: "", styled: false, owner: null };
  f.addEventListener("load", () => {
    // The server answers with a small page naming the reason when it will not open the editor (editing.frame_error).
    try {
      const err = f.contentDocument?.querySelector('meta[name="vdr-error"]')?.getAttribute("content");
      if (err) { s.status = "failed"; s.failure = err; s.owner?.({ MessageId: "App_LoadingStatus", Values: { Status: "Failed", Reason: err } }); }
    } catch { /* not ours to read */ }
  });
  // The page is posted with a form, so nothing secret is ever in an address; the server adds the token.
  try { SEEN.forEach(k => localStorage.setItem(k, "true")); } catch { /* private window: the tour shows once */ }
  const dark = document.documentElement.dataset.theme === "dark";
  const form = document.createElement("form");
  form.method = "post"; form.action = `${frame}&darkTheme=${dark}`; form.target = name; form.style.display = "none";
  for (const [k, val] of Object.entries({ vdr_open: "1", vdr_origin: location.origin, theme: dark ? "dark" : "light" })) {
    const i = document.createElement("input"); i.type = "hidden"; i.name = k; i.value = val; form.appendChild(i);
  }
  document.body.appendChild(form); form.submit(); form.remove();
  slots.set(fileId, s); live.add(s);
  return s;
}

/** Open the editor for a file out of sight, ahead of the click (links.warmEdit). Does nothing when one is open or opening. */
export function preopen(fileId: string, frame: string) {
  const had = slots.get(fileId);
  if (had && had.status !== "failed") {
    if (!had.owner) { clearTimeout(had.timer); had.timer = window.setTimeout(() => close(had), KEEP); }
    return;
  }
  if (had) close(had);
  const waiting = [...slots.values()].filter(x => !x.owner).sort((a, b) => a.at - b.at);
  while (waiting.length >= MAX_AHEAD) close(waiting.shift()!);
  const s = launch(fileId, frame);
  s.timer = window.setTimeout(() => close(s), KEEP);
}

/** The frame for a tab: the one opened ahead if there is one, else a new one. Nobody else can take it while the tab has it. */
function take(fileId: string, frame: string, version: number): Slot {
  let s = slots.get(fileId);
  // a kept editor showing an older version (someone saved a new one since) is not reused
  const stale = !!s && s.version !== undefined && s.version !== version;
  if (s && (s.owner || s.status === "failed" || stale)) { if (!s.owner) close(s); s = undefined; }
  if (!s) s = launch(fileId, frame);
  clearTimeout(s.timer);
  return s;
}

export default function OfficeEditor({ fileId, name, version, frame, register, onDirty, onDraft }: EditorProps) {
  const area = useRef<HTMLDivElement>(null);
  const slot = useRef<Slot | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "failed">("loading");
  const [failure, setFailure] = useState("");
  const modified = useRef(false);
  const shows = useRef(version);           // the version on screen (a save in this tab moves it on)
  shows.current = version;
  const touched = useRef(false);          // changed, saved or discarded in this tab: the editor is not kept on close
  const pending = useRef<((ok: boolean) => void) | null>(null);

  const post = (MessageId: string, Values: any = {}) => { if (slot.current) send(slot.current, MessageId, Values); };

  // Ask the editor to write its changes to our server (the private working copy) and wait for it.
  const flush = () => new Promise<boolean>(resolve => {
    if (!modified.current) return resolve(true);
    const t = setTimeout(() => { pending.current = null; resolve(false); }, 60000);
    pending.current = ok => { clearTimeout(t); pending.current = null; resolve(ok); };
    post("Action_Save", { DontTerminateEdit: true, DontSaveIfUnmodified: true, Notify: true });
  });

  useEffect(() => {
    register({
      save: async (note, base) => {
        touched.current = true;
        if (!(await flush())) throw new Error("The editor did not finish saving. Try again.");
        try {
          const r = await api.post(`/files/${fileId}/edit/commit`, { note: note || null });
          void base;
          return r.version as number;
        } catch (e: any) {
          if (e?.status === 400) return null;          // nothing new since the last version
          throw e;
        }
      },
      flush,
      discardDraft: async () => {
        // Close the editor first so it cannot write the changes back, then throw them away.
        touched.current = true;
        post("Close_Session");
        await api.del(`/files/${fileId}/edit/draft`);
      },
    });
  });  // re-register every render so the closure sees the current frame

  useEffect(() => {
    const at = frame || frameAt(fileId);
    if (!at) { setState("failed"); setFailure("The editor is not running. Ask whoever looks after the server to start it."); return; }
    if (frame) learnFrame(fileId, frame);
    const s = take(fileId, at, version);
    slot.current = s;
    const f = s.frame;
    f.title = `Editing ${name}`;
    f.dataset.vdrEditor = "1";
    s.owner = m => {
      const v = m.Values || {};
      switch (m.MessageId) {
        case "App_LoadingStatus":
          if (v.Status === "Document_Loaded") setState("ready");
          if (v.Status === "Failed") { setState("failed"); setFailure(s.failure || "The editor could not open this file."); }
          break;
        case "Doc_ModifiedStatus":
          if (modified.current && !v.Modified) onDraft?.(true);      // its changes just reached our server
          modified.current = !!v.Modified; onDirty(!!v.Modified);
          if (v.Modified) touched.current = true;
          break;
        case "Action_Save_Resp":
          if (v.success !== false) onDraft?.(true);
          pending.current?.(v.success !== false);
          break;
        case "UI_Close": case "close":
          break;                                                    // our own bar closes the tab
      }
    };
    if (s.status === "ready") setState("ready");
    if (s.status === "failed") { setState("failed"); setFailure(s.failure); }
    // Lay the frame over this tab's editor area, every frame while the tab exists: the area moves when the
    // sidebar opens or the window changes, and is 0 x 0 while another tab is in front.
    let raf = 0, last = "";
    const follow = () => {
      raf = requestAnimationFrame(follow);
      const el = area.current;
      const r = el?.getBoundingClientRect();
      const shown = !!r && r.width > 0 && r.height > 0 && s.status === "ready";
      const key = shown ? `${r!.left},${r!.top},${r!.width},${r!.height}` : "hidden";
      if (key === last) return;
      last = key;
      if (!shown) { hide(f); return; }
      Object.assign(f.style, { visibility: "visible", pointerEvents: "auto", left: `${r!.left}px`, top: `${r!.top}px`, width: `${r!.width}px`, height: `${r!.height}px` });
    };
    follow();
    return () => {
      cancelAnimationFrame(raf); slot.current = null;
      if (!touched.current && s.status === "ready") release(s, shows.current); else close(s);
    };
  }, [fileId, frame]);

  return <div className="edoffice" ref={area}>
    {state === "loading" && <div className="edload"><span className="spin" /> Opening {name}</div>}
    {state === "failed" && <div className="edload">{failure}</div>}
  </div>;
}

// ------------------------------------------------------------------ fonts (for package W's chooser; no UI here yet)
/** The font at the cursor, the installed fonts, and setting a font, in the Office editor showing a file.
 *  Setting goes through the PostMessage API (Send_UNO_Command), as Collabora's own font box does. Reading
 *  uses Collabora's own state in the frame, which is on our origin: the PostMessage API has no message for
 *  it. Confirmed on CODE 26.04.6 in a running editor on a test instance (package B, 16 Nov 2026): set and read back
 *  in Writer, Calc and Impress, 215 families listed. */
export type OfficeFonts = {
  /** The family at the cursor or selection, "" while the document is loading or for a mixed selection. */
  current(): string;
  /** Every family the editor can draw, by name. */
  list(): string[];
  /** Apply a family to the selection (or to what is typed next). */
  set(family: string): void;
};
export function officeFonts(fileId: string): OfficeFonts | null {
  const s = slots.get(fileId);
  if (!s || s.status !== "ready") return null;
  const map = () => (s.frame.contentWindow as any)?.app?.map;
  return {
    current: () => { try { return String(map()?.stateChangeHandler?.getItemValue(".uno:CharFontName") ?? ""); } catch { return ""; } },
    list: () => { try { return Object.keys(map()?.getToolbarCommandValues(".uno:CharFontName") ?? {}); } catch { return []; } },
    set: family => send(s, "Send_UNO_Command", { Command: ".uno:CharFontName", Args: { "CharFontName.FamilyName": { type: "string", value: family } } }),
  };
}
