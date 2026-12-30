// Minimal network-first service worker: makes the site installable and keeps
// the last-seen pages available offline. Audio streams are never cached.
const CACHE = 'ffr-v5';

self.addEventListener('install', () => self.skipWaiting());

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  const url = new URL(req.url);
  // Only same-origin GET pages and assets; never audio streams or third parties.
  if (req.method !== 'GET' || url.origin !== self.location.origin) return;
  if (url.pathname.startsWith('/api/')) return; // version checks must come from the network
  event.respondWith(
    fetch(req)
      .then((res) => {
        if (res.ok && res.type === 'basic') {
          const copy = res.clone();
          caches.open(CACHE).then(async (c) => {
            // A new ?v= of a script or style replaces the old one
            if (url.searchParams.has('v')) await c.delete(req, { ignoreSearch: true });
            await c.put(req, copy);
          });
        }
        return res;
      })
      .catch(async () => (await caches.match(req)) || caches.match(req, { ignoreSearch: true }))
  );
});
