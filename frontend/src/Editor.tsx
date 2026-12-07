// Editing a file in the browser. Surge staff only: the server refuses every route here to anyone
// else, and outside people are never shown the Edit action.
//
// One document tab per file being edited, next to the viewer tabs. Our own bar on top (name,
// save state, "Save as new version" with a note, Close); the editor for the file's type below:
//   Word, Excel, PowerPoint  -> Collabora Online in a frame served from our own origin (/office/)
//   Markdown                 -> TipTap, rich editing that keeps the file as Markdown
//   Text                     -> CodeMirror
//   PDF                      -> pdf.js editor layer: add text, highlight, draw, add an image
// Saving always makes a new version on the server (backend/dataroom/editing.py).
import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import type { Doc } from "./App";
import { api, ApiError } from "./api";
import "./editor.css";
export { editable, editDoc } from "./links";
import { editInfo, frameAt, officeKind } from "./links";
import { Empty, I, MenuButton, MenuItem, Modal, useAct, useToast } from "./ui";

const MarkdownEditor = lazy(() => import("./editors/MarkdownEditor"));
const TextEditor = lazy(() => import("./editors/TextEditor"));
const PdfEditor = lazy(() => import("./editors/PdfEditor"));
const PdfBoxEditor = lazy(() => import("./editors/PdfBoxEditor"));
const OfficeEditor = lazy(() => import("./editors/OfficeEditor"));

/** What an editor gives the bar: how to save, and whether there is anything to save. */
export type EditorHandle = {
  /** Make a new version. Returns its number, or null when there was nothing new to save. */
  save: (note: string, baseVersion: number) => Promise<number | null>;
  /** Office only: changes already kept in the private working copy, not yet a version. */
  discardDraft?: () => Promise<void>;
  /** Office only: write pending changes to the working copy now. */
  flush?: () => Promise<boolean>;
};
export type EditorProps = {
  accountId: string; fileId: string; name: string; kind: string; version: number; draft: any;
  /** Office only: where the editor's frame is posted (backend editing.frame_src). */
  frame?: string | null;
  register: (h: EditorHandle) => void; onDirty: (dirty: boolean) => void; onDraft?: (has: boolean) => void;
};

/** Files that can be opened in an editor (staff only). */
/** The document tab for editing a file. Its id is separate from the viewer tab of the same file. */

/** Keep the session alive while someone is working in the editor (the session ends after 15 idle
 *  minutes, and typing in an editor makes no request of its own). Only counts real activity:
 *  keys and clicks in the editor, or focus inside the Office frame. */
function useKeepAlive(active: boolean, box: React.RefObject<HTMLElement>) {
  const last = useRef(0);
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const mark = () => { last.current = Date.now(); };
    el.addEventListener("keydown", mark, true); el.addEventListener("pointerdown", mark, true);
    const t = setInterval(() => {
      // The Office frame is laid over the tab from a layer of its own (editors/OfficeEditor.tsx), so it is not inside el.
      const ae = document.activeElement as HTMLElement | null;
      const inFrame = ae?.tagName === "IFRAME" && (el.contains(ae) || ae.dataset.vdrEditor === "1");
      if (active && (inFrame || Date.now() - last.current < 5 * 60e3)) api.get("/me").catch(() => { /* signed out: the app shows sign-in */ });
    }, 4 * 60e3);
    return () => { clearInterval(t); el.removeEventListener("keydown", mark, true); el.removeEventListener("pointerdown", mark, true); };
  }, [active, box]);
}

export function Editor({ doc, me, active, onClose }: { doc: Doc; me: any; active: boolean; onClose: () => void }) {
  const fileId = doc.fileId || doc.id.replace(/^edit:/, "");
  const [info, setInfo] = useState<any>(null);
  const [error, setError] = useState<string | null>(null);
  const [dirty, setDirty] = useState(false);
  const [hasDraft, setHasDraft] = useState(false);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [closing, setClosing] = useState(false);
  const [epoch, setEpoch] = useState(0);              // bumped to reload the editor (after discarding a draft)
  // A PDF: change its text as boxes (editors/PdfBoxEditor.tsx, the default), fill in and sign (pdf.js), or the
  // drawing editor (Office), kept until the box editor has replaced it everywhere. No box engine on the
  // server (503): the tab switches to the drawing editor by itself.
  const [tool, setTool] = useState<"box" | "edit" | "sign">(() => isPdf(doc.name) ? "box" : "edit");
  const handle = useRef<EditorHandle | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const toast = useToast();
  useKeepAlive(active, box);

  const load = useCallback(() => (editInfo(fileId) ?? api.get(`/files/${fileId}/edit`)).then(i => { setInfo(i); setHasDraft(!!i.draft); setError(i.editor ? null : i.reason); })
    .catch(e => setError(e instanceof ApiError && e.status === 404 ? "This file is not available any more." : e.message)), [fileId]);
  useEffect(() => { load(); }, [load, epoch]);
  // Word, Excel, PowerPoint and PDF open in the Office editor: when its frame was not opened on the pointer (a key,
  // a touch), it is opened now, alongside the editor's details, instead of after them.
  useEffect(() => {
    if (!officeKind(doc.name) || isPdf(doc.name)) return;
    const at = frameAt(fileId);
    import("./editors/OfficeEditor").then(m => { if (at) m.preopen(fileId, at); }).catch(() => {});
  }, [fileId, doc.name]);

  // Leaving the page with unsaved work asks first. Office changes are kept as a draft anyway.
  useEffect(() => {
    if (!dirty) return;
    const h = (e: BeforeUnloadEvent) => { e.preventDefault(); };
    window.addEventListener("beforeunload", h); return () => window.removeEventListener("beforeunload", h);
  }, [dirty]);

  const save = async () => {
    if (!handle.current || !info) return;
    setBusy(true);
    try {
      const v = await handle.current.save(note.trim(), info.version);
      if (v === null) { toast("There are no changes to save."); return; }
      setNote(""); setDirty(false); setHasDraft(false);
      setInfo((i: any) => ({ ...i, version: v, draft: null }));
      window.dispatchEvent(new CustomEvent("vdr:changed", { detail: { roomId: doc.roomId, fileId } }));
      toast(`Saved as version ${v}`);
      return true;
    } catch (e) {
      toast(e instanceof Error ? e.message : "Not saved", { bad: true });
    } finally { setBusy(false); }
  };
  const discard = async () => {
    if (handle.current?.discardDraft) await handle.current.discardDraft();
    else await api.del(`/files/${fileId}/edit/draft`).catch(() => {});
    setDirty(false); setHasDraft(false); setClosing(false);
  };
  const askClose = () => { if (dirty || hasDraft) setClosing(true); else onClose(); };

  if (error) return <div className="pagew"><Empty title="This file cannot be edited here">{error}
    <div style={{ marginTop: 12 }}><button className="btn" onClick={onClose}>Close</button></div></Empty></div>;
  // The bar is drawn at once, with the name the tab already has; the rest follows the details.
  if (!info) return <div className="ed" ref={box}>
    <div className="vbar edbar"><span className="ttl ell" title={doc.name}>{doc.name}</span><span className="edstate">Opening…</span>
      <span className="grow" /><button className="btn sm dark" disabled>Save as new version</button><button className="btn sm" onClick={onClose}>Close</button></div>
    <div className="edbody"><div className="edload"><span className="spin" /> Opening {doc.name}</div></div>
  </div>;

  // Saved or Saving, like Google Docs; the version number is in the tooltip
  const state = busy ? "Saving…" : dirty || hasDraft ? "Unsaved changes" : "Saved";
  const unavailable = () => { setTool("edit"); const at = frameAt(fileId); if (at) import("./editors/OfficeEditor").then(m => m.preopen(fileId, at)).catch(() => {}); };
  const props: EditorProps = { accountId: me.account.id, fileId, name: info.name, kind: info.kind, version: info.version, draft: info.draft,
    frame: info.frame, register: h => { handle.current = h; }, onDirty: setDirty, onDraft: setHasDraft };

  return <div className="ed" ref={box}>
    <div className="vbar edbar">
      <span className="ttl ell" title={info.name}>{info.name}</span>
      <span className="edstate" aria-live="polite" title={`Version ${info.version}`}>{state}</span>
      {info.sign && <select className="inp sm edtool" aria-label="Tool" value={tool} disabled={dirty || hasDraft}
        title={dirty || hasDraft ? "Save or discard your changes first" : undefined}
        onChange={e => setTool(e.target.value as "box" | "edit" | "sign")}>
        <option value="box">Edit text</option>
        <option value="edit">Drawing editor</option>
        <option value="sign">Fill in and sign</option>
      </select>}
      <span className="grow" />
      <input className="inp sm ednote" placeholder="What changed (optional)" maxLength={300} value={note} onChange={e => setNote(e.target.value)}
        onKeyDown={e => { if (e.key === "Enter") save(); }} aria-label="Version note" />
      <button className="btn sm dark" disabled={busy} onClick={save}>Save as new version</button>
      <button className="btn sm" onClick={askClose}>Close</button>
    </div>
    <div className="edbody">
      <Suspense fallback={<div className="pagew"><span className="spin" /></div>}>
        {info.sign && tool === "box" ? <PdfBoxEditor key={`${epoch}-box`} {...props} onUnavailable={unavailable} />
          : info.editor === "office" && !(info.sign && tool === "sign") ? <OfficeEditor key={`${epoch}-${tool}`} {...props} />
          : info.editor === "markdown" ? <MarkdownEditor key={epoch} {...props} />
            : info.editor === "text" ? <TextEditor key={epoch} {...props} />
              : <PdfEditor key={`${epoch}-${tool}`} {...props} />}
      </Suspense>
    </div>
    {closing && <Modal title="Close the editor?" onClose={() => setClosing(false)} footer={<>
      <button className="btn danger" onClick={async () => { await discard(); onClose(); }}>Discard changes</button><span className="grow" />
      {info.editor === "office" && tool === "edit" && <button className="btn" onClick={async () => { await handle.current?.flush?.(); onClose(); }}>Keep for later</button>}
      <button className="btn dark" disabled={busy} onClick={async () => { if (await save()) onClose(); }}>Save as new version</button></>}>
      <p style={{ margin: 0 }}>Readers still see version {info.version} until you save.</p>
    </Modal>}
  </div>;
}

const isPdf = (name: string) => /\.pdf$/i.test(name);

const KINDS: [string, string, string][] = [["docx", "Word document", "Document"], ["xlsx", "Excel workbook", "Workbook"], ["pptx", "PowerPoint presentation", "Presentation"],
  ["md", "Markdown document", "Notes"], ["txt", "Text file", "Notes"]];

/** "New" next to Upload in a folder: an empty document, made on the server and opened for editing. */
export function NewDocument({ roomId, folderId, onMade, before, compact }: { roomId: string; folderId: string; onMade: (f: { id: string; name: string }) => void; before?: MenuItem[]; compact?: boolean }) {
  const [kind, setKind] = useState<[string, string, string] | null>(null);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const act = useAct();
  const make = async () => {
    if (!kind || !name.trim()) return;
    setBusy(true);
    const r = await act(() => api.post(`/rooms/${roomId}/documents`, { folder_id: folderId, name: name.trim(), kind: kind[0] }));
    setBusy(false);
    if (r) { setKind(null); onMade(r); }
  };
  return <>
    <MenuButton className={compact ? "btn ic" : "btn"} label="New" title={compact ? "New" : undefined} items={[...(before || []), ...(before?.length ? ["-" as const] : []),
      ...KINDS.map(k => ({ label: k[1], icon: "pdf", fn: () => { setKind(k); setName(k[2]); } }))]}><I n="plus" />{!compact && "New"}</MenuButton>
    {kind && <Modal title={`New ${kind[1].toLowerCase()}`} onClose={() => setKind(null)} footer={<><span className="grow" />
      <button className="btn" onClick={() => setKind(null)}>Cancel</button>
      <button className="btn dark" disabled={busy || !name.trim()} onClick={make}>{busy ? <><span className="spin" /> Creating</> : "Create and edit"}</button></>}>
      <label className="fld"><span>Name</span><input className="inp" autoFocus value={name} onChange={e => setName(e.target.value)}
        onKeyDown={e => { if (e.key === "Enter") make(); }} onFocus={e => e.target.select()} /></label>
      <div className="note">It starts unpublished, so only Surge can see it. Publish it when it is ready.</div>
    </Modal>}
  </>;
}
