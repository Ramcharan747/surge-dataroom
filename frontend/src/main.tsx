import { createRoot } from "react-dom/client";
import "./styles.css";
import "./share.css";      // kept in the first stylesheet, in the order they always had, though their code now loads later
import "./editor.css";
import "./phone-files.css";   // phone stopgap: Files, viewer, Share, uploads, search
import "./phone-talk.css";    // phone stopgap: Requests, Q&A, Questions inbox, comments
import "./phone-room.css";    // phone stopgap: Overview, People, Access, Activity, Settings, Trace
import { App } from "./App";
import { seedHistory } from "./ui";

// iOS Safari zooms the page when a field under 16 px takes focus; our inputs are 14 px (the type scale).
// maximum-scale=1 stops that jump on iPhone and iPad only (pinch zoom still works there since iOS 10).
// Android keeps the plain viewport and full pinch zoom; Chrome on Android does not zoom on focus.
if (/iP(hone|ad|od)/.test(navigator.userAgent) || (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1))
  document.querySelector('meta[name="viewport"]')?.setAttribute("content", "width=device-width, initial-scale=1, maximum-scale=1, viewport-fit=cover");
// Development only: the UI kit page (docs/UI_KIT.md). The production build drops this branch and the demo with it.
if ((import.meta as any).env.DEV && location.hash.startsWith("#/uikit"))
  import("./UiKitDemo").then(m => { document.getElementById("boot")?.remove(); createRoot(document.getElementById("root")!).render(<m.UiKitDemo />); });
else {
  seedHistory();          // phone: a link straight into a room gets Rooms under it in history (ui.tsx)
  createRoot(document.getElementById("root")!).render(<App />);
}

// The browser bar follows the app's own light or dark choice, not only the system's.
const syncBar = () => {
  const c = getComputedStyle(document.documentElement).getPropertyValue("--surface").trim();
  if (c) document.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]').forEach(m => { m.content = c; });
};
syncBar();
new MutationObserver(syncBar).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });

// A small service worker keeps the built files (hashed names, never data) for the next visit: public/sw.js.
if ((import.meta as any).env?.PROD && "serviceWorker" in navigator && window.isSecureContext)
  window.addEventListener("load", () => { navigator.serviceWorker.register("/sw.js").catch(() => { /* the app works without it */ }); });
