// Uploads that never make anyone wait. A file is sent in parts (8 MB by default, the server says): a
// dropped connection only re-sends the parts that did not arrive. The request that sends the last
// part returns at once; the scan, the checks and the pages are made in the background, and this
// panel follows each file through its stages (Uploading 40%, Scanning, Checking, Preparing pages,
// Ready, or Held with the reason). The panel lists this session's uploads and can be minimised.
//
// Before a batch is sent (one file, a pick of many, a folder), each file's sha256 is worked out here
// and the server is asked once which are already in the room, byte for byte, or have the same name in
// the folder they go to. It only names files the person can see. Those wait in the panel with one
// question for the batch, as Drive asks: keep both, skip, or upload as a new version.
// Archives (.zip, .7z, .rar, .tar.gz ...) are never sent: they are listed as not sent, with the reason.
import { useEffect, useState, useSyncExternalStore } from "react";
import { createPortal } from "react-dom";
import { ApiError, api } from "./api";
import { go } from "./App";
import { TypeIcon } from "./fileicons";
import { Check, I, ListGroup, ListRow, MenuButton, MenuItem, MidName, plural, Sheet, size, usePhone } from "./ui";

/** A file already in the room, as the person asking can see it (path through the folders they can see). */
export type Twin = { id: string; name: string; path: string };
export type Ask = { same: Twin[]; sameName: { id: string; name: string; can_version: boolean } | null; free: string };
export type UpItem = {
  key: string; name: string; bytes: number; sent: number; roomId: string; kind: "file" | "version";
  uploadId?: string; fileId?: string; stage: string; reason?: string; at: number;
  staff: boolean; canPublish: boolean; canShare: boolean; publish: boolean; notify: boolean;
  file?: File; to?: string; batch?: string; ask?: Ask;          // a batch file not sent yet: where it goes, and the question about it
};
const DONE = new Set(["ready", "held", "failed", "cancelled", "refused", "skipped"]);
const WAITING = new Set(["looking", "asking", "queued"]);      // in this page only: nothing sent yet
const POLL_MS = 1500;
const PARALLEL = 3;              // parts in flight at once
const TRIES = 6;                 // per part, with growing waits between: about a minute in all

// ------------------------------------------------------------------------------- the store
let items: UpItem[] = [];
const subs = new Set<() => void>();
const emit = () => { items = [...items]; subs.forEach(f => f()); };
const set = (key: string, patch: Partial<UpItem>) => {
  const i = items.findIndex(x => x.key === key); if (i < 0) return;
  const before = items[i];
  items[i] = { ...before, ...patch };
  emit();
  if (patch.stage && patch.stage !== before.stage && (DONE.has(patch.stage) || patch.stage === "scanning"))
    window.dispatchEvent(new CustomEvent("vdr:uploads", { detail: { roomId: before.roomId, fileId: items[i].fileId, stage: patch.stage } }));
};
export function useUploads() {
  return useSyncExternalStore(f => { subs.add(f); return () => subs.delete(f); }, () => items);
}
const sending = () => items.some(x => (x.stage === "uploading" && x.uploadId) || WAITING.has(x.stage));
const newKey = () => Math.random().toString(36).slice(2);
window.addEventListener("beforeunload", e => { if (sending()) { e.preventDefault(); e.returnValue = ""; } });

const aborts = new Map<string, Set<XMLHttpRequest>>();

/** Send one file. `path` starts it: /folders/{id}/uploads or /files/{id}/uploads. Resolves when the
 *  bytes are in (the background stages follow in the panel), with the upload's answer or null. */
export async function startUpload(path: string, file: File, o: { roomId: string; kind: "file" | "version"; staff: boolean; canPublish?: boolean;
  canShare?: boolean; note?: string; publish?: boolean; notify?: boolean; onBegun?: (r: any) => void;
  key?: string; name?: string; duplicateOf?: string }): Promise<any | null> {
  const name = o.name || file.name;
  const row = { name, bytes: file.size, sent: 0, roomId: o.roomId, kind: o.kind, stage: "uploading", staff: o.staff,
    canPublish: !!o.canPublish && o.kind === "file", canShare: !!o.canShare, publish: !!o.publish, notify: !!o.notify };
  const key = o.key && items.some(x => x.key === o.key) ? o.key : newKey();
  if (key === o.key) set(key, row);                            // a batch file that waited for its turn or its question
  else { items = [{ key, at: Date.now(), ...row }, ...items]; emit(); }
  let begun: any;
  try {
    begun = await api.post(path, { name, bytes: file.size, note: o.note || null, publish: !!o.publish, notify: !!o.notify, duplicate_of: o.duplicateOf || null, mime: file.type || null });
  } catch (e) {
    set(key, { stage: "refused", reason: e instanceof Error ? e.message : "The file was not sent" });
    return null;
  }
  set(key, { uploadId: begun.upload_id, fileId: begun.id });
  const chosen = items.find(x => x.key === key);              // "when ready" picked while the upload was being started
  if (chosen && (chosen.publish !== !!o.publish || chosen.notify !== !!o.notify)) setWhen(chosen, chosen.publish, chosen.notify);
  o.onBegun?.(begun);
  try {
    await sendParts(key, file, begun);
  } catch (e) {
    if ((items.find(x => x.key === key)?.stage) === "cancelled") return null;
    set(key, { stage: "failed", reason: e instanceof Error ? e.message : "The connection was lost. Try the upload again." });
    return null;
  }
  return begun;
}

async function sendParts(key: string, file: File, begun: any) {
  const size: number = begun.part_size, parts: number = begun.parts, id: string = begun.upload_id;
  const loaded = new Map<number, number>();
  const progress = () => set(key, { sent: Math.min(file.size, [...loaded.values()].reduce((s, x) => s + x, 0)) });
  let have = new Set<number>();
  for (let round = 0; round < 3; round++) {
    const todo = Array.from({ length: parts }, (_, n) => n).filter(n => !have.has(n));
    for (const n of have) loaded.set(n, partLen(n, size, parts, file.size));
    progress();
    let next = 0;
    const worker = async () => {
      while (next < todo.length) {
        const n = todo[next++];
        await putPart(key, id, n, file.slice(n * size, Math.min(file.size, (n + 1) * size)), b => { loaded.set(n, b); progress(); });
        loaded.set(n, partLen(n, size, parts, file.size)); progress();
      }
    };
    await Promise.all(Array.from({ length: Math.min(PARALLEL, todo.length) }, worker));
    try {
      const r = await api.post(`/uploads/${id}/complete`);
      set(key, { stage: r.stage, sent: file.size });
      return;
    } catch (e) {
      if (!(e instanceof ApiError && e.status === 409)) throw e;
      const u = await api.get(`/uploads/${id}`);          // some part did not arrive after all: send only those
      if (u.stage !== "uploading") { set(key, { stage: u.stage, sent: file.size }); return; }
      have = new Set(u.received);
    }
  }
  throw new Error("Some parts did not arrive. Try the upload again.");
}
const partLen = (n: number, size: number, parts: number, total: number) => n < parts - 1 ? size : total - size * (parts - 1);

/** One part, with progress. A dropped connection or a server hiccup is tried again after a wait;
 *  the server keeps every part it has, so nothing already sent goes again. */
async function putPart(key: string, id: string, n: number, blob: Blob, onProgress: (bytes: number) => void) {
  for (let k = 0; ; k++) {
    const status = await new Promise<number>(resolve => {
      const x = new XMLHttpRequest();
      const live = aborts.get(key) || new Set(); live.add(x); aborts.set(key, live);
      x.open("PUT", `/api/uploads/${id}/parts/${n}`);
      x.withCredentials = true;
      x.setRequestHeader("x-requested-with", "dataroom");
      x.upload.onprogress = e => onProgress(e.loaded);
      x.onload = () => { live.delete(x); resolve(x.status); };
      x.onerror = () => { live.delete(x); resolve(0); };
      x.onabort = () => { live.delete(x); resolve(-1); };
      x.send(blob);
    });
    if (status >= 200 && status < 300) return;
    if (status === -1) throw new Error("Cancelled");
    if (status === 401) { window.dispatchEvent(new Event("vdr:signedout")); throw new Error("Signed out. Sign in and upload it again."); }
    if (status === 409) return;                           // complete already (sent from another tab): nothing left to send
    if (status && status < 500 && status !== 408 && status !== 429) throw new Error("The server refused part of the file. Try the upload again.");
    if (k + 1 >= TRIES) throw new Error("The connection was lost. Try the upload again.");
    onProgress(0);
    await new Promise(r => setTimeout(r, Math.min(15000, 1000 * 2 ** k)));
  }
}

// ------------------------------------------------------------------------------- batches
export const ARCHIVE_REFUSED = "ZIP and other archive files can't be uploaded. Upload the files inside it instead.";
const ARCHIVE_EXT = new Set(["zip", "zipx", "7z", "rar", "tar", "gz", "gzip", "tgz", "bz2", "bzip2", "tbz", "tbz2", "xz", "txz", "lz", "lzma",
  "tlz", "zst", "tzst", "z", "taz", "cab", "arj", "lzh", "lha", "ace", "sit", "sitx", "cpio", "jar", "war", "apk"]);   // as pipeline.ARCHIVE_EXT
export const isArchive = (name: string) => { const i = name.lastIndexOf("."); return i >= 0 && ARCHIVE_EXT.has(name.slice(i + 1).toLowerCase()); };
/** Archives are listed as not sent, with the reason; the server refuses them too, by name and by content. */
export function refuseArchives(files: File[], roomId: string, staff: boolean) {
  if (!files.length) return;
  const at = Date.now();
  items = [...files.map(f => ({ key: newKey(), name: f.name, bytes: f.size, sent: 0, roomId, kind: "file" as const, stage: "refused", reason: ARCHIVE_REFUSED,
    at, staff, canPublish: false, canShare: false, publish: false, notify: false })), ...items];
  emit();
}

type BatchOpts = { roomId: string; staff: boolean; canPublish?: boolean; canShare?: boolean; canVersion?: boolean; onBegun?: (r: any) => void };
const batches = new Map<string, BatchOpts>();
const HASH_MAX = 512 * 1024 * 1024;

async function sha256Hex(f: File): Promise<string | null> {
  try {
    if (!globalThis.crypto?.subtle || f.size > HASH_MAX) return null;
    const d = new Uint8Array(await crypto.subtle.digest("SHA-256", await f.arrayBuffer()));
    return Array.from(d, b => b.toString(16).padStart(2, "0")).join("");
  } catch { return null; }
}

/** Send files into folders of one room: archives are refused here, the rest are compared with the room
 *  first (one request for the whole batch), then go two at a time. Files already in the room wait for
 *  the person's answer in the panel. If the comparison cannot run, the files go as they are: the check
 *  is a courtesy and never stops an upload. */
export async function uploadBatch(list: { file: File; to: string }[], o: BatchOpts) {
  refuseArchives(list.filter(x => isArchive(x.file.name)).map(x => x.file), o.roomId, o.staff);
  const good = list.filter(x => !isArchive(x.file.name));
  if (!good.length) return;
  const batch = newKey(), at = Date.now();
  batches.set(batch, o);
  const rows: UpItem[] = good.map(x => ({ key: newKey(), name: x.file.name, bytes: x.file.size, sent: 0, roomId: o.roomId, kind: "file", stage: "looking", at,
    staff: o.staff, canPublish: !!o.canPublish, canShare: !!o.canShare, publish: false, notify: false, file: x.file, to: x.to, batch }));
  items = [...rows, ...items]; emit();
  const shas: (string | null)[] = rows.map(() => null);
  let next = 0;
  await Promise.all([0, 1].map(async () => { while (next < rows.length) { const k = next++; shas[k] = await sha256Hex(rows[k].file!); } }));
  let answers: any[] = [];
  try {
    for (let i = 0; i < rows.length; i += 1000)
      answers.push(...(await api.post(`/rooms/${o.roomId}/uploads/check`, {
        items: rows.slice(i, i + 1000).map((x, k) => ({ name: x.name, folder_id: x.to, sha256: shas[i + k] })) })).items);
  } catch { answers = []; }
  rows.forEach((x, k) => {
    if (items.find(y => y.key === x.key)?.stage !== "looking") return;      // cancelled meanwhile
    const a = answers[k];
    if (a && (a.same.length || a.same_name)) set(x.key, { stage: "asking", ask: { same: a.same, sameName: a.same_name, free: a.free_name } });
    else { set(x.key, { stage: "queued" }); enqueue(x.key, { path: `/folders/${x.to}/uploads`, kind: "file", name: x.name }); }
  });
}

type Plan = { path: string; kind: "file" | "version"; name: string; dup?: string };
const waiting: (Plan & { key: string })[] = [];
let running = 0;
function enqueue(key: string, p: Plan) { waiting.push({ key, ...p }); pump(); }
function pump() {
  while (running < 2 && waiting.length) {
    const j = waiting.shift()!, it = items.find(x => x.key === j.key);
    if (!it || it.stage !== "queued" || !it.file) continue;
    const o = batches.get(it.batch!) || { roomId: it.roomId, staff: it.staff };
    running++;
    startUpload(j.path, it.file, { key: j.key, name: j.name, roomId: it.roomId, kind: j.kind, staff: it.staff, canPublish: o.canPublish, canShare: o.canShare,
      publish: j.kind === "file" && it.publish, notify: it.notify, duplicateOf: j.dup, onBegun: o.onBegun })
      .finally(() => { running--; set(j.key, { file: undefined }); pump(); });
  }
}

/** The file a "new version" goes to without asking which: the one of the same name in that folder, or
 *  the only identical one. */
export const versionTarget = (a: Ask) => a.sameName?.can_version ? a.sameName.id : a.same.length === 1 ? a.same[0].id : undefined;

/** The person's answer for these waiting files. */
export function decide(keys: string[], how: "skip" | "both" | "version", target?: string) {
  for (const key of keys) {
    const it = items.find(x => x.key === key);
    if (!it?.ask || it.stage !== "asking") continue;
    const a = it.ask, vt = how === "version" ? target || versionTarget(a) : undefined;
    if (how === "skip") set(key, { stage: "skipped", ask: undefined, file: undefined });
    else if (vt) { set(key, { stage: "queued", kind: "version", canPublish: false }); enqueue(key, { path: `/files/${vt}/uploads`, kind: "version", name: it.name }); }
    else {
      const name = a.sameName ? a.free : it.name;
      set(key, { stage: "queued", name });
      enqueue(key, { path: `/folders/${it.to}/uploads`, kind: "file", name, dup: a.same[0]?.id });
    }
  }
}

export async function cancelUpload(it: UpItem) {
  aborts.get(it.key)?.forEach(x => x.abort());
  set(it.key, { stage: "cancelled" });
  if (it.uploadId) await api.del(`/uploads/${it.uploadId}`).catch(() => {});
  window.dispatchEvent(new CustomEvent("vdr:uploads", { detail: { roomId: it.roomId, fileId: it.fileId, stage: "cancelled" } }));
}
export async function retryUpload(id: string) {
  const r = await api.post(`/uploads/${id}/retry`);
  const it = items.find(x => x.uploadId === id);
  if (it) set(it.key, { stage: r.stage, reason: undefined });
  else window.dispatchEvent(new CustomEvent("vdr:uploads", { detail: { stage: r.stage } }));
  ensurePolling(id);
  return r;
}
/** Follow an upload this session did not start (a retry from the file's details). */
const extra = new Set<string>();
function ensurePolling(id: string) { extra.add(id); }

// ------------------------------------------------------------------------------- polling
async function poll() {
  const live = items.filter(x => x.uploadId && !DONE.has(x.stage) && x.stage !== "uploading");
  const ids = [...new Set([...live.map(x => x.uploadId!), ...extra])];
  if (!ids.length) return;
  try {
    const rows: any[] = await api.get(`/uploads?ids=${ids.join(",")}`);
    for (const r of rows) {
      const it = items.find(x => x.uploadId === r.id);
      if (it && (it.stage !== r.stage || it.reason !== (r.reason || undefined) || it.publish !== r.then_publish || it.notify !== r.then_notify))
        set(it.key, { stage: r.stage, reason: r.reason || undefined, publish: r.then_publish, notify: r.then_notify });
      if (!it && extra.has(r.id)) {
        if (DONE.has(r.stage)) { extra.delete(r.id); window.dispatchEvent(new CustomEvent("vdr:uploads", { detail: { roomId: r.room_id, fileId: r.file_id, stage: r.stage } })); }
      }
    }
  } catch { /* the next tick tries again */ }
}
setInterval(() => { if (document.visibilityState === "visible" || sending()) poll(); }, POLL_MS);

// ------------------------------------------------------------------------------- words
export const STAGE: Record<string, string> = {
  looking: "Looking for copies", queued: "Waiting", asking: "Waiting for you", skipped: "Skipped, already in this room",
  uploading: "Uploading", scanning: "Scanning", checking: "Checking", preparing: "Preparing pages", ocr: "Reading text",
  indexing: "Indexing", ready: "Ready", held: "Held", failed: "Failed", cancelled: "Cancelled", refused: "Not sent",
};
export function stageText(it: { stage: string; reason?: string; sent?: number; bytes?: number; ask?: Ask }, staff: boolean): string {
  if (it.stage === "asking" && it.ask) return it.ask.same.length ? `Already in this room: ${it.ask.same[0].path}` : "Same name in this folder";
  if (it.stage === "uploading") return it.bytes ? `Uploading ${Math.floor(100 * (it.sent || 0) / it.bytes)}%` : "Uploading";
  // outsiders are only sent a held stage with a reason they can act on (a wrong type, a damaged file); otherwise "Checking"
  if (it.stage === "held") return staff ? `Held: ${it.reason || "it failed the checks"}` : `Not accepted. ${it.reason || "It failed the checks."}`;
  if (it.stage === "failed") return it.reason || "Something went wrong. Staff can try again.";
  if (it.stage === "refused") return it.reason || "Not sent";
  return STAGE[it.stage] || it.stage;
}

// ------------------------------------------------------------------------------- the panel
export function UploadsPanel() {
  const all = useUploads();
  const [min, setMin] = useState(false);
  const [closed, setClosed] = useState<number>(0);          // uploads started before this were closed away
  const shown = all.filter(x => x.at > closed);
  const busy = shown.filter(x => !DONE.has(x.stage));
  useEffect(() => { if (busy.length && min && shown.length === 1) setMin(false); }, [shown.length]);   // eslint-disable-line
  const askingN = all.filter(x => x.at > closed && x.stage === "asking").length;
  useEffect(() => { if (askingN) setMin(false); }, [askingN]);           // a question never hides in a minimised panel
  // Phone (PHONE_SPEC 5): a pill above the tab bar ("Uploading 1 of 2"); a tap opens the uploads in a sheet,
  // which opens by itself when a file needs an answer. All done and nothing wrong: the pill goes after 4 s.
  const phone = usePhone(), [sheetOn, setSheetOn] = useState(false);
  const stoppedN = shown.filter(x => ["held", "failed", "refused"].includes(x.stage)).length;
  useEffect(() => { if (phone && askingN) setSheetOn(true); }, [phone, askingN]);
  useEffect(() => {
    if (!phone || !shown.length || busy.length || stoppedN || sheetOn) return;
    const t = setTimeout(() => setClosed(Date.now()), 4000); return () => clearTimeout(t);
  }, [phone, shown.length, busy.length, stoppedN, sheetOn]);
  if (!shown.length) return null;
  const asking = shown.filter(x => x.stage === "asking");
  const sendingN = busy.filter(x => x.stage === "uploading").length;
  const ready = shown.filter(x => x.stage === "ready").length, stopped = shown.filter(x => ["held", "failed", "refused"].includes(x.stage)).length;
  const title = asking.length ? "Upload options" : sendingN ? `Uploading ${plural(sendingN, "file")}` : busy.length ? `Preparing ${plural(busy.length, "file")}`
    : stopped ? `${ready} ready, ${stopped} not` : `${plural(ready, "upload")} complete`;
  const moving = busy.filter(x => x.stage !== "asking");
  const bytes = moving.reduce((s, x) => s + x.bytes, 0), sent = moving.reduce((s, x) => s + (x.stage === "uploading" ? x.sent : WAITING.has(x.stage) ? 0 : x.bytes), 0);
  const q = asking[0], qBatch = q ? asking.filter(x => x.batch === q.batch) : [];
  if (phone) {
    const pct = moving.length && bytes ? Math.round(100 * sent / bytes) : 0;
    const pill = asking.length ? "Upload options" : busy.length ? `Uploading ${Math.min(shown.length, shown.length - busy.length + 1)} of ${shown.length}`
      : stopped && !ready ? `${plural(stopped, "file")} not uploaded` : title;
    const going = shown.filter(x => !DONE.has(x.stage) && x.stage !== "asking");
    const stuck = shown.filter(x => ["held", "failed", "refused"].includes(x.stage));
    const done = shown.filter(x => x.stage === "ready" || x.stage === "skipped");
    return <>
      {createPortal(<button className={"pupl" + (stopped && !busy.length ? " bad" : "")} onClick={() => setSheetOn(true)} aria-label={`${pill}. Show uploads`}>
        <I n={busy.length ? "upload" : stopped ? "alert" : "check"} /><span className="ell" aria-live="polite">{pill}</span>
        {moving.length > 0 && <span className="puplb" aria-hidden><i style={{ width: `${pct}%` }} /></span>}</button>, document.getElementById("papp") || document.body)}
      {sheetOn && <Sheet onClose={() => setSheetOn(false)} title={`Uploads · ${done.length} of ${shown.length}`} cancel={false} primary={{ label: "Done", onClick: () => {} }}
        detents={["large", "medium"]} className="pups">
        {going.length > 0 && <ListGroup head="Uploading">{going.map(it => <PhoneUpRow key={it.key} it={it} />)}</ListGroup>}
        {(q || stuck.length > 0) && <ListGroup head="Needs you">
          {q && <PhoneQuestion key={q.batch} it={q} batch={qBatch} />}
          {stuck.map(it => <PhoneUpRow key={it.key} it={it} />)}
        </ListGroup>}
        {done.length > 0 && <ListGroup head="Done" foot={busy.length ? "Uploads keep going while you use the room. The pill above the tab bar shows progress." : undefined}>
          {done.map(it => <PhoneUpRow key={it.key} it={it} />)}</ListGroup>}
        {!busy.length && <button className="link pupclr" onClick={() => { setClosed(Date.now()); setSheetOn(false); }}>Clear this list</button>}
      </Sheet>}
    </>;
  }
  return createPortal(<section className={"upp" + (min ? " min" : "")} aria-label="Uploads">
    <header className="upph">
      <b className="ell" aria-live="polite">{title}</b>
      <button className="uppb" aria-label={min ? "Show uploads" : "Minimise uploads"} title={min ? "Show" : "Minimise"} onClick={() => setMin(m => !m)}><I n={min ? "up" : "down"} /></button>
      {!busy.length && <button className="uppb" aria-label="Close uploads" title="Close" onClick={() => { setClosed(Date.now()); setMin(false); }}><I n="x" /></button>}
    </header>
    <div className="uppbar" aria-hidden={!moving.length}><i style={{ width: moving.length && bytes ? `${Math.round(100 * sent / bytes)}%` : "0%" }} /></div>
    <div className={"upqw" + (q && !min ? " on" : "")}><div>{q && <Question key={q.batch} it={q} batch={qBatch} />}</div></div>
    <div className="uppl"><div>{shown.map(it => <UploadRow key={it.key} it={it} />)}</div></div>
  </section>, document.body);
}

function UploadRow({ it }: { it: UpItem }) {
  const live = !DONE.has(it.stage), bad = ["held", "failed", "refused"].includes(it.stage);
  const text = stageText(it, it.staff);
  const when: MenuItem[] = it.staff && live && it.kind === "file" && (it.canPublish || it.canShare) ? [
    { head: "When it is ready" },
    { label: "Leave unpublished", check: !it.publish, fn: () => setWhen(it, false, false) },
    it.canPublish && { label: "Publish", check: it.publish && !it.notify, fn: () => setWhen(it, true, false) },
    it.canPublish && it.canShare && { label: "Publish and notify people", check: it.publish && it.notify, fn: () => setWhen(it, true, true) },
    { note: "People outside Surge never see it before it is ready." },
  ] : [];
  const openIt = () => { if (it.stage === "ready" && it.fileId) go(`room/${it.roomId}/files/${it.fileId}`); };
  return <div className={"uprow " + it.stage}>
    <span className="upi"><TypeIcon name={it.name} size={20} /></span>
    <span className="upt"><button className="upn ell" disabled={it.stage !== "ready"} onClick={openIt} title={it.name}>{it.name}</button>
      <small key={it.stage} className={"ups ell" + (bad ? " bad" : "")} title={text}>{text}{it.staff && live && it.publish ? (it.notify ? " · then publish and notify" : " · then publish") : ""}</small></span>
    <span className="upa">
      {((it.stage === "uploading" && it.uploadId) || it.stage === "queued" || it.stage === "asking") && <button className="uppb" aria-label={`Cancel ${it.name}`} title="Cancel" onClick={() => cancelUpload(it)}><I n="x" /></button>}
      {live && !["uploading", "asking", "queued"].includes(it.stage) && <span className="spin" aria-hidden />}
      {when.length > 0 && <MenuButton className="uppb" label={`When ${it.name} is ready`} title="When it is ready" items={when}><I n="more" /></MenuButton>}
      {it.stage === "ready" && <span className="upok" aria-label="Ready"><I n="check" /></span>}
      {it.stage === "failed" && it.staff && it.uploadId && <button className="link" onClick={() => retryUpload(it.uploadId!).catch(e => set(it.key, { reason: e.message }))}>Try again</button>}
      {bad && it.stage !== "failed" && <span className="upbad" aria-hidden><I n="alert" /></span>}
    </span>
    {it.stage === "uploading" && <span className="uprb"><i style={{ width: `${it.bytes ? Math.round(100 * it.sent / it.bytes) : 0}%` }} /></span>}
  </div>;
}

/** Phone (uploads sheet frame): one row per file, an icon tile saying where it stands, Try again or cancel at the right. */
function PhoneUpRow({ it }: { it: UpItem }) {
  const bad = ["held", "failed", "refused"].includes(it.stage);
  const ico = it.stage === "uploading" ? "upload" : it.stage === "ready" || it.stage === "skipped" ? "check" : bad ? "alert" : "clock";
  const sub = it.stage === "uploading" ? `${it.bytes ? Math.round(100 * it.sent / it.bytes) : 0}% · ${size(it.sent)} of ${size(it.bytes)}`
    : it.stage === "ready" ? (it.staff && it.kind === "file" && !it.publish ? "Ready · not published yet" : "Ready")
    : it.stage === "failed" ? (it.reason || "Could not upload") : stageText(it, it.staff);
  const retry = it.stage === "failed" && it.staff && !!it.uploadId;
  const cancel = (it.stage === "uploading" && !!it.uploadId) || it.stage === "queued";
  const openIt = it.stage === "ready" && it.fileId ? () => go(`room/${it.roomId}/files/${it.fileId}`) : undefined;
  return <ListRow className={"pupr " + it.stage} lead={<span className={"puic" + (bad ? " bad" : "")}><I n={ico} /></span>} title={<MidName name={it.name} />} sub={sub}
    value={retry ? "Try again" : undefined} chevron={retry} onClick={retry ? () => { retryUpload(it.uploadId!).catch(e => set(it.key, { reason: e.message })); } : openIt}>
    {cancel && <button className="pupx" aria-label={`Cancel ${it.name}`} onClick={e => { e.stopPropagation(); cancelUpload(it); }}><I n="x" /></button>}
    {it.stage === "uploading" && <span className="uprb"><i style={{ width: `${it.bytes ? Math.round(100 * it.sent / it.bytes) : 0}%` }} /></span>}
  </ListRow>;
}

/** Phone: the name-clash question as rows: the file, then one row per answer. */
function PhoneQuestion({ it, batch }: { it: UpItem; batch: UpItem[] }) {
  const [every, setEvery] = useState(true);
  const a = it.ask!, many = batch.length > 1, keys = every && many ? batch.map(x => x.key) : [it.key];
  const canVersion = !!batches.get(it.batch!)?.canVersion;
  const targets: Twin[] = !canVersion ? [] : a.sameName?.can_version ? [{ id: a.sameName.id, name: a.sameName.name, path: a.sameName.name }] : a.same;
  const versionAll = every && many ? canVersion && batch.every(x => !!versionTarget(x.ask!)) : targets.length > 0;
  const identical = every && many ? batch.every(x => x.ask!.same.length) : a.same.length > 0;
  const sub = every && many ? `${plural(batch.length, "file")} ${identical ? "already in this room" : "already here"}`
    : a.same.length ? `Already in this room: ${a.same[0].path}` : "A file with this name is already here";
  return <>
    <ListRow className="pupr" lead={<span className="puic warn"><I n="alert" /></span>} title={<MidName name={it.name} />} sub={sub} />
    {many && <label className="pupall"><Check on={every} label="Do this for all" onChange={on => setEvery(on)} />Do this for all {batch.length}</label>}
    {versionAll && (!(every && many) && targets.length > 1
      ? <MenuButton className="pupa" label="Upload as a new version of" items={[{ head: "New version of" }, ...targets.map(t => ({ label: t.path, fn: () => decide(keys, "version", t.id) }))]}>
          <span className="puic"><I n="history" /></span>Upload as a new version</MenuButton>
      : <button className="pupa" onClick={() => decide(keys, "version")}><span className="puic"><I n="history" /></span>{every && many ? "Upload as new versions" : "Upload as a new version"}</button>)}
    <button className="pupa" onClick={() => decide(keys, "both")}><span className="puic"><I n="copy" /></span>Keep both</button>
    {identical && <button className="pupa" onClick={() => decide(keys, "skip")}><span className="puic"><I n="x" /></span>Skip</button>}
  </>;
}

/** One question for a batch, as Drive asks: the first waiting file, where it already is, and what to
 *  do, for that file or for every waiting file of the batch at once. */
function Question({ it, batch }: { it: UpItem; batch: UpItem[] }) {
  const [every, setEvery] = useState(true);
  const a = it.ask!, many = batch.length > 1, keys = every && many ? batch.map(x => x.key) : [it.key];
  const canVersion = !!batches.get(it.batch!)?.canVersion;
  const targets: Twin[] = !canVersion ? [] : a.sameName?.can_version ? [{ id: a.sameName.id, name: a.sameName.name, path: a.sameName.name }] : a.same;
  const versionAll = every && many ? canVersion && batch.every(x => !!versionTarget(x.ask!)) : targets.length > 0;
  const where = a.same.length ? `Already in this room: ${a.same[0].path}${a.same.length > 1 ? ` and ${plural(a.same.length - 1, "other place")}` : ""}`
    : `This folder already has a file named ${a.sameName!.name}`;
  const identical = every && many ? batch.every(x => x.ask!.same.length) : a.same.length > 0;
  // identical bytes: skipping is the likely answer; the same name with other bytes: a new version, as Drive offers first
  const first = identical ? "skip" : versionAll ? "version" : "both";
  const btn = (how: "skip" | "both" | "version", label: string) => <button className={"btn sm" + (first === how ? " dark" : "")} onClick={() => decide(keys, how)}>{label}</button>;
  return <div className="upq" role="group" aria-label="Upload options">
    <b className="ell" title={it.name}>{every && many ? `${plural(batch.length, "file")} ${identical ? "already in this room" : "already here"}` : it.name}</b>
    {!(every && many) && <small title={where}>{where}</small>}
    {many && <label className="ckl"><Check on={every} label="Do this for all" onChange={on => setEvery(on)} />Do this for all {batch.length}</label>}
    <div className="upqa">
      {btn("skip", "Skip")}
      {btn("both", "Keep both")}
      {versionAll && (!(every && many) && targets.length > 1
        ? <MenuButton className={"btn sm" + (first === "version" ? " dark" : "")} label="Upload as a new version of" up
            items={[{ head: "New version of" }, ...targets.map(t => ({ label: t.path, fn: () => decide(keys, "version", t.id) }))]}>Upload as new version<I n="down" s /></MenuButton>
        : btn("version", every && many ? "Upload as new versions" : "Upload as new version"))}
    </div>
  </div>;
}

async function setWhen(it: UpItem, publish: boolean, notify: boolean) {
  if (!it.uploadId) { set(it.key, { publish, notify }); return; }
  try { const r = await api.patch(`/uploads/${it.uploadId}`, { publish, notify }); set(it.key, { publish: r.then_publish, notify: r.then_notify }); }
  catch (e) { set(it.key, { reason: e instanceof Error ? e.message : undefined }); }
}

