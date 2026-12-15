/* Owner dashboard: installable, opens offline with a clear "no connection" state.
   Figures are never cached -- a stale number shown as live would be worse than none. */
const CACHE = 'rizq-owner-v1';
const SHELL = ['/owner/', '/owner/owner.js', '/owner/owner.css', '/owner/owner.webmanifest', '/owner/icon-192.png'];
self.addEventListener('install', e => e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting())));
self.addEventListener('activate', e => e.waitUntil((async () => {
  for (const k of await caches.keys()) if (k !== CACHE) await caches.delete(k);
  await self.clients.claim();
})()));
self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.origin !== location.origin || !url.pathname.startsWith('/owner/')) return;
  e.respondWith(fetch(e.request).then(r => {
    if (r.ok) caches.open(CACHE).then(c => c.put(e.request, r.clone()));
    return r;
  }).catch(() => caches.match(e.request, {ignoreSearch: true}).then(r => r || caches.match('/owner/'))));
});
