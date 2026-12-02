// Auction VIN Finder service worker: shows built-in notifications (Web Push) on this device,
// even when the site isn't open.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("push", (event) => {
  let d = {};
  try { d = event.data ? event.data.json() : {}; } catch (e) { d = { body: event.data ? event.data.text() : "" }; }
  event.waitUntil(self.registration.showNotification(d.title || "Auction VIN Finder", {
    body: d.body || "",
    icon: "/icons/icon-192.png",
    badge: "/icons/icon-192.png",
    tag: d.tag || "avf",
    renotify: true,              // alert again even if an older one with the same tag is showing
    requireInteraction: true,    // stays on screen until you tap or dismiss it (desktop)
    vibrate: [300, 100, 300, 100, 300],
    data: { url: d.url || "/" },
  }));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const url = (event.notification.data && event.notification.data.url) || "/";
  event.waitUntil((async () => {
    const wins = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    const same = new URL(url, self.location.origin).origin === self.location.origin;
    for (const w of wins) {
      if (same && "focus" in w) {
        try { await w.navigate(url); } catch (e) { /* not controlled yet */ }
        return w.focus();
      }
    }
    return self.clients.openWindow(url);
  })());
});
