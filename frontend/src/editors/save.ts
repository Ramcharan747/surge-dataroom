// Saving from an editor that runs in our own page: send the edited file, get a new version back.
export async function saveContent(fileId: string, content: Blob, note: string, baseVersion: number): Promise<number> {
  const f = new FormData();
  f.append("content", content, "edited");
  f.append("note", note);
  f.append("base_version", String(baseVersion));
  const res = await fetch(`/api/files/${fileId}/edit/save`, { method: "POST", credentials: "same-origin", headers: { "x-requested-with": "dataroom" }, body: f });
  const data = res.headers.get("content-type")?.includes("json") ? await res.json() : null;
  if (res.status === 401) window.dispatchEvent(new Event("vdr:signedout"));
  if (!res.ok) throw new Error(typeof data?.detail === "string" ? data.detail : "Not saved");
  return data.version;
}

export async function loadSource(fileId: string): Promise<Response> {
  const res = await fetch(`/api/files/${fileId}/edit/source`, { credentials: "same-origin", headers: { "x-requested-with": "dataroom" } });
  if (res.status === 401) window.dispatchEvent(new Event("vdr:signedout"));
  if (!res.ok) throw new Error("The file could not be loaded");
  return res;
}
