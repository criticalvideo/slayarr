// Keeps the app shell on the device so it still opens offline or on a bad connection.
// Network first (so updates show up right away), cached copy if the network is slow or
// down. The catalogs themselves live in IndexedDB; the APIs are never cached here. The player
// is kept too, so a download plays with no internet.
const CACHE = 'tv-shell-v7';
const SHELL = ['./', './index.html', './engine.js', './qr.js', './sheet.js', './casts.js', './ufuzzy.min.js', './download.js', './manifest.webmanifest', './icon.svg', './player/'];
const NETWORK_WAIT_MS = 1500;

self.addEventListener('install', (e) => {
    e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (e) => {
    e.waitUntil(caches.keys()
        .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
        .then(() => self.clients.claim()));
});

self.addEventListener('fetch', (e) => {
    const url = new URL(e.request.url);
    const scope = new URL(self.registration.scope);
    // Only the app shell and the player: same origin, inside this folder, not the APIs.
    if (e.request.method !== 'GET' || url.origin !== scope.origin || !url.pathname.startsWith(scope.pathname)) return;
    e.respondWith((async () => {
        const cache = await caches.open(CACHE);
        const network = fetch(e.request).then((res) => {
            // Kept by path: every play link is the player with its own query.
            if (res.ok) cache.put(url.origin + url.pathname, res.clone());
            return res;
        });
        const slow = new Promise((resolve) => setTimeout(resolve, NETWORK_WAIT_MS));
        try {
            const first = await Promise.race([network, slow]);
            if (first) return first;
        } catch { /* offline */ }
        // ignoreVary: kept by path alone, the copy has none of this request's headers to compare.
        return (await cache.match(e.request, { ignoreSearch: true, ignoreVary: true })) || network;
    })());
});
