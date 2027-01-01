// Keeps a copy of the dashboard on the tablet, so it still opens while the PC is off.
const PAGES = ["/", "/font", "/font-bold"];

self.addEventListener("install", e => {
  self.skipWaiting();
  e.waitUntil(caches.open("desk").then(c => c.addAll(PAGES)));
});
self.addEventListener("activate", e => e.waitUntil(self.clients.claim()));

self.addEventListener("fetch", e => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin || !PAGES.includes(url.pathname)) return;
  e.respondWith((async () => {
    const cache = await caches.open("desk");
    try {
      const response = await fetch(e.request);
      if (response.ok) e.waitUntil(cache.put(url.pathname, response.clone()));
      return response;
    } catch (error) {
      return (await cache.match(url.pathname)) || Response.error();
    }
  })());
});
