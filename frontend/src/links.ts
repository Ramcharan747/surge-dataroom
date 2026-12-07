import type { Doc } from "./App";
import { api } from "./api";
/* Small helpers that open documents, apart from Editor.tsx and Compare.tsx so the list screens can use
   them without loading the editor or the comparison (both load when first opened). */
export const editable = (f: any) => !["blocked", "checking", "removed"].includes(f.status);
/** The document tab of the editor for a file. */
export const editDoc = (f: { id: string; name: string }, roomId: string): Doc => ({ id: "edit:" + f.id, fileId: f.id, name: f.name, roomId, mode: "edit" });
export const SHEET_KINDS = ["xlsx", "xlsm", "xltx", "xls", "xlt", "ods", "csv", "tsv"];
export const comparable = (f: { kind?: string; name?: string; version?: number }) =>
  (f.version || 0) > 1 && !SHEET_KINDS.includes((f.kind || f.name?.split(".").pop() || "").toLowerCase());

/** Ask the app to open the comparison of a file in its own tab (App.tsx listens). */
export const openCompare = (f: { id: string; name: string; roomId: string }, from?: number, to?: number) =>
  window.dispatchEvent(new CustomEvent("vdr:compare", { detail: { ...f, from, to } }));

/* Work prepared the moment someone shows they are about to edit or redact (backend warm.py): the pointer
   on Edit or Redact asks the server to decrypt the file (and for a PDF to make its editable drawing), and
   loads the editor's code. At most once a minute per file and action; a failure only means the real action
   does that work itself. */
const warmed = new Map<string, number>();
const once = (k: string) => { const now = Date.now(); if ((warmed.get(k) || 0) > now - 60000) return false; warmed.set(k, now); return true; };
const post = (p: string) => fetch("/api" + p, { method: "POST", credentials: "same-origin", headers: { "x-requested-with": "dataroom" } }).catch(() => {});
export const officeKind = (name: string) => !["md", "markdown", "txt"].includes((name.split(".").pop() || "").toLowerCase());
const isPdf = (name: string) => /\.pdf$/i.test(name);
export function warmEdit(f: { id: string; name: string }) {
  // A PDF opens in the box editor (editors/PdfBoxEditor.tsx): its code and its open answer (the server
  // decrypts the file and maps page 1 for it) are fetched now. Where the server has no box engine yet (503)
  // the tab falls back to the drawing editor, so that one is warmed instead, as before.
  if (isPdf(f.name)) {
    if (once("box:" + f.id)) import("./editors/PdfBoxEditor").then(m => m.warmBoxEdit(f.id, () => { post(`/files/${f.id}/edit/warm`); warmOffice(f); })).catch(() => {});
    warmInfo(f.id);
    return;
  }
  if (once("edit:" + f.id)) {
    void (officeKind(f.name) ? import("./editors/OfficeEditor") : f.name.toLowerCase().endsWith(".txt") ? import("./editors/TextEditor") : import("./editors/MarkdownEditor")).catch(() => {});
    void post(`/files/${f.id}/edit/warm`);
  }
  warmInfo(f.id);
  if (officeKind(f.name)) warmOffice(f);
}
/** The Office editor itself is opened now, out of sight (editors/OfficeEditor.tsx, preopen): its page, its
 *  files and the document load while the pointer rests on Edit, and the tab shows it when it opens. Where the
 *  frame goes is known once any file's details have come back; before that, from this file's details. */
function warmOffice(f: { id: string; name: string }) {
  const at = frameAt(f.id);
  if (at) { preopen(f.id, at); return; }
  const info = infos.get(f.id)?.p || api.get(`/files/${f.id}/edit`);
  info.then(i => { if (i?.frame) { learnFrame(f.id, i.frame); preopen(f.id, i.frame); } }).catch(() => {});
}
/** What the editor tab asks for first, asked now: its details. Kept a short while and taken once. */
function warmInfo(id: string): Promise<any> {
  const had = infos.get(id);
  if (had && had.at >= Date.now() - 15000) return had.p;
  const p = api.get(`/files/${id}/edit`);
  p.catch(() => {});
  infos.set(id, { at: Date.now(), p });
  return p;
}
const infos = new Map<string, { at: number; p: Promise<any> }>();
/** The editor's details fetched by warmEdit in the last 15 s, taken once; null when there are none. */
export function editInfo(fileId: string): Promise<any> | null {
  const hit = infos.get(fileId);
  infos.delete(fileId);
  return hit && hit.at > Date.now() - 15000 ? hit.p : null;
}
export function warmRedact(fileId: string, force = false) {
  if (!once("redact:" + fileId) && !force) return;
  void post(`/files/${fileId}/redact/warm`);
}

/* Where the Office editor's frame is posted: the same page for every file, the file named in its WOPISrc
   (backend editing.frame_src). Learned from the first file's details, then made for any file without asking. */
let frameTpl: { page: string; id: string } | null = null;
export function learnFrame(fileId: string, frame: string) {
  if (frame.includes(fileId)) frameTpl = { page: frame, id: fileId };
  prefetchEditor(frame);
}
export function frameAt(fileId: string): string | null {
  return frameTpl ? frameTpl.page.split(frameTpl.id).join(fileId) : null;
}
function preopen(fileId: string, frame: string) {
  import("./editors/OfficeEditor").then(m => m.preopen(fileId, frame)).catch(() => {});
}

/* The Office editor's own files, asked for once per editor version as soon as its address is known. The
   editor fetches them one after another (its language files take eight round trips), so the first time
   someone opens it in a browser they otherwise cost seconds; it marks them cacheable, and after this they
   come from the browser's cache. The list is what the editor asked for when measured (16 Nov 2026); a
   name it no longer uses costs one wasted request. */
const EDITOR_FILES = ["bundle.js", "bundle.css", "global.js", "branding.js", "branding.css", "templates/templates.js", "device-desktop.css",
  "branding-desktop.css", "l10n/uno-localizations.json", "l10n/help-localizations.json", "l10n/localizations.json", "l10n/uno/en-GB.json",
  "l10n/help-en_GB.json", "l10n/ui-en_GB.json"];
const prefetched = new Set<string>();
function prefetchEditor(action: string) {
  const base = action.split("?")[0].replace(/cool\.html$/, "");
  if (!/^\/office\/browser\/[^/]+\/$/.test(base) || prefetched.has(base)) return;
  prefetched.add(base);
  for (const f of EDITOR_FILES) {
    const l = document.createElement("link");
    l.rel = "prefetch"; l.href = base + f;
    document.head.appendChild(l);
  }
}
