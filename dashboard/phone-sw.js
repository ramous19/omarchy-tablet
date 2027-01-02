// Keeps a copy of the Desk phone app, so it still opens while the PC is off or asleep.
const FILES = ["/", "/manifest.webmanifest", "/icon.png", "/font", "/font-bold"];
const CACHE = "desk-phone";
// An off PC on Tailscale doesn't refuse the connection, it just never answers.
const WAIT = 4000;

self.addEventListener("install", e => {
  self.skipWaiting();
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(FILES)));
});
self.addEventListener("activate", e => e.waitUntil(self.clients.claim()));

self.addEventListener("fetch", e => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin || !FILES.includes(url.pathname)) return;
  e.respondWith((async () => {
    const cache = await caches.open(CACHE);
    try {
      const response = await Promise.race([
        fetch(e.request),
        new Promise((_, no) => setTimeout(() => no(new Error("timeout")), WAIT)),
      ]);
      if (response.ok) e.waitUntil(cache.put(url.pathname, response.clone()));
      return response;
    } catch (error) {
      return (await cache.match(url.pathname)) || Response.error();
    }
  })());
});

// Notifications from the PC. The PC encrypts each one for this phone; the browser decrypts it.
self.addEventListener("push", e => {
  let message = {};
  try { message = e.data ? e.data.json() : {}; } catch (error) {}
  e.waitUntil(self.registration.showNotification(message.title || "Desk", {
    body: message.body || "",
    tag: message.tag || undefined,
    icon: "/icon.png",
    badge: "/icon.png",
  }));
});
self.addEventListener("notificationclick", e => {
  e.notification.close();
  e.waitUntil((async () => {
    const open = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    if (open.length) return open[0].focus();
    return self.clients.openWindow("/");
  })());
});
