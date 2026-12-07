// Every call goes to our own API, with the header it requires on anything that changes data.
// A 401 means the session ended (signed out, or 15 minutes idle): the app shows sign-in and keeps your place.
export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

// A risky action (a role change, unlocking sign-in) needs a right emailed code within 10 minutes. The server
// answers 428; the app's Recheck dialog (Devices.tsx) asks for a code, and the request is sent again once.
type RecheckAsk = (done: (ok: boolean) => void) => void;
let recheckAsk: RecheckAsk | null = null;
export function onRecheck(f: RecheckAsk) { recheckAsk = f; return () => { if (recheckAsk === f) recheckAsk = null; }; }
const recheck = () => new Promise<boolean>(res => recheckAsk ? recheckAsk(res) : res(false));

async function req(method: string, path: string, body?: any, again = true): Promise<any> {
  const form = body instanceof FormData;
  const res = await fetch("/api" + path, {
    method, credentials: "same-origin",
    headers: { "x-requested-with": "dataroom", ...(body && !form ? { "content-type": "application/json" } : {}) },
    body: body ? (form ? body : JSON.stringify(body)) : undefined,
  });
  const data = res.headers.get("content-type")?.includes("json") ? await res.json() : null;
  if (res.status === 401 && !path.startsWith("/auth/")) window.dispatchEvent(new Event("vdr:signedout"));
  if (res.status === 428 && again && await recheck()) return req(method, path, body, false);
  if (!res.ok) {
    const d = data?.detail;
    throw new ApiError(res.status, typeof d === "string" ? d : res.status === 422 ? "Check what you entered" : "Something went wrong");
  }
  return data;
}

export const api = {
  get: (p: string) => req("GET", p),
  post: (p: string, b?: any) => req("POST", p, b ?? undefined),
  put: (p: string, b?: any) => req("PUT", p, b),
  patch: (p: string, b?: any) => req("PATCH", p, b),
  del: (p: string) => req("DELETE", p),
  upload: (p: string, field: string, file: File) => { const f = new FormData(); f.append(field, file); return req("POST", p, f); },
};

/** One page image of a visit. "preparing" means that person's copy is still being marked.
 *  A page is one lossless WebP with every mark inside it (see backend copies.serve_image). It is
 *  drawn onto a canvas without colour conversion, so the pixels on screen are the pixels sent. */
export async function fetchPage(sid: string, n: number): Promise<{ status: "ready"; canvas: HTMLCanvasElement } | { status: "preparing" } | { status: "gone" } | { status: "updated" }> {
  const res = await fetch(`/api/sessions/${sid}/pages/${n}`, { credentials: "same-origin", headers: { "x-requested-with": "dataroom" } });
  if (res.status === 202) return { status: "preparing" };
  if (res.status === 409) return { status: "updated" };            // a newer version replaced the one this visit was showing
  if (res.status === 401) window.dispatchEvent(new Event("vdr:signedout"));
  if (res.status === 429) { await new Promise(r => setTimeout(r, 1500)); return { status: "preparing" }; }   // asked to slow down; try again shortly
  if (!res.ok) return { status: "gone" };
  const bmp = await createImageBitmap(await res.blob(), { colorSpaceConversion: "none", premultiplyAlpha: "none" });
  const canvas = document.createElement("canvas");
  canvas.width = bmp.width; canvas.height = bmp.height;
  canvas.getContext("2d")!.drawImage(bmp, 0, 0);
  bmp.close();
  return { status: "ready", canvas };
}

/** Download a file. Surge staff get the file as uploaded; outside people a PDF of their own marked copy,
 *  which is made like any opening: 202 means it is still being made, so ask again with its session.
 *  Pass the viewer's session to download the copy already on screen instead of making another. */
export async function downloadFile(fileId: string, session?: string, onWait?: () => void): Promise<void> {
  let waited = false;
  for (let k = 0; k < 240; k++) {
    const res = await fetch(`/api/files/${fileId}/download${session ? `?session=${encodeURIComponent(session)}` : ""}`,
      { credentials: "same-origin", headers: { "x-requested-with": "dataroom" } });
    if (res.status === 401) { window.dispatchEvent(new Event("vdr:signedout")); throw new ApiError(401, "Signed out"); }
    if (res.status === 202) {
      const d = await res.json().catch(() => ({}));
      session = d.session || session;
      if (!waited) { waited = true; onWait?.(); }
      await new Promise(r => setTimeout(r, 1500));
      continue;
    }
    if (res.status === 409) throw new ApiError(409, "This file was updated. Open it again to download the new version.");
    if (!res.ok) {
      const d = res.headers.get("content-type")?.includes("json") ? await res.json().catch(() => null) : null;
      throw new ApiError(res.status, typeof d?.detail === "string" ? d.detail : res.status === 404 ? "Downloads are off for this file" : "Something went wrong");
    }
    const cd = res.headers.get("content-disposition") || "";
    const star = /filename\*=UTF-8''([^;]+)/i.exec(cd), plain = /filename="([^"]+)"/i.exec(cd);
    const name = star ? decodeURIComponent(star[1]) : plain ? plain[1] : "download";
    const url = URL.createObjectURL(await res.blob());
    const a = document.createElement("a");
    a.href = url; a.download = name; document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
    return;
  }
  throw new ApiError(504, "The marked copy is taking too long. Try again in a minute.");
}

/** Open tabs name files: they leave this browser with the sign-out (security review L10). */
export function forgetTabs(): void {
  try { for (const k of Object.keys(localStorage)) if (k.startsWith("vdr:tabs:")) localStorage.removeItem(k); } catch { /* private window */ }
}
