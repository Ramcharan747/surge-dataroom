// Word, Excel and PowerPoint for an outside person given Edit (db/migrations/013_office_editors_only.sql).
// The same Office service as Surge's editor, opened for one visit: the pages carry their email and code,
// painted in by the service; print, download and the clipboard are off; they save their changes as a new
// version. Readers never come here: they read the marked copy in the viewer, like every other file.
import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { HIDE_BUTTONS, HIDE_MENU, SEEN, SURGE_CSS } from "./OfficeEditor";

// Comments live in the data room's own panel beside the document, so the comment cards saved inside a Word
// file are not shown here (the server holds them back as well, editing.py guest_down).
const EDITOR_CSS = `#comment-container,.cool-annotation,.cool-annotation-content-wrapper,#document-name-input{display:none!important}`;
type Msg = { MessageId: string; Values?: any };
export type OfficeHandle = { save: (note: string) => Promise<number | null> };

export default function OfficeView({ sid, name, onLost, onDirty, register }: {
  sid: string; name: string; onLost: () => void; onDirty?: (d: boolean) => void; register?: (h: OfficeHandle) => void;
}) {
  const frame = useRef<HTMLIFrameElement>(null);
  const [target] = useState(() => "co_" + Math.random().toString(36).slice(2));
  const [state, setState] = useState<"loading" | "ready" | "failed">("loading");
  const [failure, setFailure] = useState("");
  const grant = useRef<{ id: string } | null>(null);
  const modified = useRef(false), pending = useRef<((ok: boolean) => void) | null>(null);
  const post = (MessageId: string, Values: any = {}) =>
    frame.current?.contentWindow?.postMessage(JSON.stringify({ MessageId, SendTime: Date.now(), Values }), location.origin);

  useEffect(() => {
    register?.({
      save: async note => {
        const flushed = modified.current;
        if (flushed) {
          const ok = await new Promise<boolean>(resolve => {
            const t = setTimeout(() => { pending.current = null; resolve(false); }, 60000);
            pending.current = ok => { clearTimeout(t); pending.current = null; resolve(ok); };
            post("Action_Save", { DontTerminateEdit: true, DontSaveIfUnmodified: true, Notify: true });
          });
          if (!ok) throw new Error("Your changes did not finish saving. Try again.");
        }
        // The service can report the save a moment before the copy it sent is stored, so a just-flushed save
        // gets a few short retries before it counts as "no changes".
        for (let i = 0; ; i++) {
          try { return (await api.post(`/office/${grant.current!.id}/commit`, { note: note || null })).version as number; }
          catch (e: any) {
            if (!(e?.status === 400 && /no changes/i.test(e.message))) throw e;
            if (!flushed || i >= 6) return null;
            await new Promise(r => setTimeout(r, 500));
          }
        }
      },
    });
  });

  useEffect(() => {
    let gone = false;
    const onMsg = (e: MessageEvent) => {
      if (e.source !== frame.current?.contentWindow || e.origin !== location.origin) return;
      let m: Msg;
      try { m = typeof e.data === "string" ? JSON.parse(e.data) : e.data; } catch { return; }
      const v = m?.Values || {};
      switch (m?.MessageId) {
        case "App_LoadingStatus":
          if (v.Status === "Frame_Ready") HIDE_BUTTONS.forEach(id => post("Remove_Button", { id }));
          if (v.Status === "Document_Loaded") {
            post("Host_PostmessageReady");
            try {
              const d = frame.current!.contentDocument!, sheet = new (frame.current!.contentWindow as any).CSSStyleSheet();
              sheet.replaceSync(SURGE_CSS + EDITOR_CSS);
              d.adoptedStyleSheets = [...d.adoptedStyleSheets, sheet];
            } catch { /* still readable with the service's own look */ }
            HIDE_MENU.forEach(id => post("Hide_Menu_Item", { id }));
            post("Hide_Menubar");
            HIDE_BUTTONS.forEach(id => post("Remove_Button", { id }));
            setState("ready");
          }
          if (v.Status === "Failed") { setState("failed"); setFailure("This document could not be opened."); }
          break;
        case "Doc_ModifiedStatus":
          modified.current = !!v.Modified; onDirty?.(!!v.Modified);
          break;
        case "Action_Save_Resp":
          pending.current?.(v.success !== false);
          break;
      }
    };
    window.addEventListener("message", onMsg);
    try { SEEN.forEach(k => localStorage.setItem(k, "true")); } catch { /* private window */ }
    // The page loads into the frame by a form post, so the token is never in an address.
    api.post(`/sessions/${sid}/office`).then(g => {
      if (gone) return;
      grant.current = { id: g.id };
      const dark = document.documentElement.dataset.theme === "dark";
      const form = document.createElement("form");
      form.method = "post"; form.action = `${g.action}&darkTheme=${dark}`; form.target = target; form.style.display = "none";
      for (const [k, val] of Object.entries({ access_token: g.access_token, access_token_ttl: String(g.access_token_ttl),
        ui_defaults: g.ui_defaults, css_variables: g.css_variables, theme: dark ? "dark" : "light" })) {
        const i = document.createElement("input"); i.type = "hidden"; i.name = k; i.value = val as string; form.appendChild(i);
      }
      document.body.appendChild(form); form.submit(); form.remove();
    }).catch(e => { if (gone) return; if (e.status === 403) onLost(); else { setState("failed"); setFailure(e.status === 404 ? "You no longer have access to this document." : e.message); } });
    // Edit taken away (or the sign-in ended): the server closes the document; the page reopens in the viewer.
    const check = setInterval(() => {
      if (grant.current) api.get(`/office/${grant.current.id}`).catch(e => { if (!gone && (e.status === 404 || e.status === 403)) onLost(); });
    }, 15000);
    return () => { gone = true; clearInterval(check); window.removeEventListener("message", onMsg); };
  }, [sid, target]);  // eslint-disable-line

  return <div className="vwoffice">
    {state === "loading" && <div className="edload"><span className="spin" /> Opening {name}</div>}
    {state === "failed" && <div className="edload">{failure}</div>}
    <iframe ref={frame} name={target} title={name} style={{ visibility: state === "ready" ? "visible" : "hidden" }} />
  </div>;
}
