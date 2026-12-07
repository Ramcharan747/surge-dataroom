/* The data room's service worker (docs/PHONE.md section 14, docs/DECISIONS.md "Phone shell").
   Keeps only the built files: /assets/* (hashed names, cache first) and /fonts/* (cache first), and the
   page itself, index.html (network first, the copy is only for when the network is down). Never /api,
   never /office or /wopi, never any data: those requests are not touched at all.
   VERSION is stamped by the build (vite.config.ts), so every deploy installs a new worker, which takes
   over at once and deletes the caches of older versions.
   Kill switch: set KILL = true and deploy. The worker then deletes every cache it made and unregisters
   itself; the next page load runs with no worker at all. */
const VERSION = "__VDR_BUILD__";
const KILL = false;
const CACHE = "vdr-" + VERSION;

self.addEventListener("install", () => { self.skipWaiting(); });
self.addEventListener("activate", event => {
  event.waitUntil((async () => {
    const names = await caches.keys();
    await Promise.all(names.filter(n => n.startsWith("vdr-") && (KILL || n !== CACHE)).map(n => caches.delete(n)));
    if (KILL) { await self.registration.unregister(); return; }
    await self.clients.claim();
  })());
});

const isPage = (req, url) => req.mode === "navigate" && (url.pathname === "/" || url.pathname === "/index.html");
self.addEventListener("fetch", event => {
  if (KILL) return;
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/assets/") || url.pathname.startsWith("/fonts/")) {
    event.respondWith((async () => {
      const cache = await caches.open(CACHE);
      const hit = await cache.match(req);
      if (hit) return hit;
      const res = await fetch(req);
      if (res.ok && res.type === "basic") cache.put(req, res.clone()).catch(() => {});
      return res;
    })());
    return;
  }
  if (isPage(req, url)) {
    event.respondWith((async () => {
      try {
        const res = await fetch(req);
        if (res.ok) { const cache = await caches.open(CACHE); cache.put("/", res.clone()).catch(() => {}); }
        return res;
      } catch (e) {
        const hit = await caches.match("/", { cacheName: CACHE });
        if (hit) return hit;
        throw e;
      }
    })());
  }
});
