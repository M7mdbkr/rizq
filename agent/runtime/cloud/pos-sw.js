/* Rizq cashier offline shell. The till keeps its own database in the browser, so once
   these files are cached it opens and sells with no internet at all. Sync calls
   (/cloud/api/*) are never cached: they either reach the hub or wait for the next try. */
const CACHE = 'rizq-pos-v2';
const CORE = ['/', '/sql-wasm.wasm', '/web/pos-cloud.js', '/manifest.webmanifest', '/icon-192.png', '/icon-512.png', '/favicon.svg', '/icons.svg'];

self.addEventListener('install', event => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE);
    await cache.addAll(CORE);
    // The bundle's file names change with every build; read them from the page itself, and
    // follow small loader scripts (rizq-boot.js imports the real bundle) one hop at a time.
    const html = await (await cache.match('/')).text();
    const queue = [...html.matchAll(/(?:src|href)="(\/assets\/[^"]+)"/g)].map(m => m[1]);
    const seen = new Set();
    while (queue.length) {
      const url = queue.shift();
      if (seen.has(url)) continue;
      seen.add(url);
      const res = await fetch(url, {cache: 'no-cache'});
      if (!res.ok) throw new Error('could not cache ' + url);
      await cache.put(url, res.clone());
      if (url.endsWith('.js') && Number(res.headers.get('Content-Length') || 0) < 20000) {
        const text = await res.text();
        for (const m of text.matchAll(/['"`](\/assets\/[^'"`?#]+)['"`]/g)) queue.push(m[1]);
      }
    }
    await self.skipWaiting();
  })());
});

self.addEventListener('activate', event => {
  event.waitUntil((async () => {
    for (const key of await caches.keys()) if (key !== CACHE) await caches.delete(key);
    await self.clients.claim();
  })());
});

self.addEventListener('fetch', event => {
  const url = new URL(event.request.url);
  if (event.request.method !== 'GET' || url.origin !== location.origin || url.pathname.startsWith('/cloud/api/')
      || url.pathname.startsWith('/owner')) return;
  // Network first so an update shows up when online; the cache when offline.
  event.respondWith((async () => {
    const cache = await caches.open(CACHE);
    try {
      const fresh = await fetch(event.request);
      if (fresh.ok) cache.put(event.request, fresh.clone());
      return fresh;
    } catch (e) {
      return (await cache.match(event.request, {ignoreSearch: true})) || (await cache.match('/')) || Response.error();
    }
  })());
});
