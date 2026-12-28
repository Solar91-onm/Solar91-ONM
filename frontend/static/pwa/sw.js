// Solar91 service worker.
//
// It caches the static app shell -- the CSS, JS and icons under /assets/ and /static/pwa/ --
// so the portal paints at a plant with a weak signal instead of waiting on the network for
// every file. It stores NOTHING ELSE: no API response, no page carrying plant or user data,
// no photo, nothing bearing a token. Those are all same-origin too, so the rule here is a
// path allow-list rather than a block-list -- anything not explicitly listed goes to the
// network untouched and is never written to a cache. A shared phone therefore still cannot
// reveal one engineer's data to the next.
const CACHE = 's91-shell-v3';
const OFFLINE = '<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><title>Offline</title>' +
  '<body style="font-family:system-ui;display:grid;place-items:center;min-height:100vh;margin:0;background:#009710;color:#fff;text-align:center">' +
  '<div><h2>No internet connection</h2><p>Solar91 needs the internet to show live plant data.<br>Please reconnect and try again.</p>' +
  '<button onclick="location.reload()" style="padding:10px 22px;border:0;border-radius:8px;font-size:16px">Try again</button></div>';

// The only things that may ever be stored. Both are public static files: no request to them
// carries an Authorization header, and no response from them is specific to a signed-in user.
function isShellAsset(url) {
  return url.origin === self.location.origin &&
    (url.pathname.startsWith('/assets/') || url.pathname.startsWith('/static/pwa/'));
}

self.addEventListener('message', e => {
  if (e.data && e.data.type === 'SKIP_WAITING') self.skipWaiting();
});

self.addEventListener('activate', e => e.waitUntil((async () => {
  // Navigation preload lets the browser start fetching the page AT THE SAME TIME as it wakes this
  // worker up, instead of after. A stopped worker takes a moment to boot, and on a field phone on
  // a weak signal that delay was being added to every cold open for no benefit: the navigate
  // handler below is network-first anyway, so the preloaded response is exactly what it would
  // have asked for. Not supported everywhere, hence the guard.
  if (self.registration.navigationPreload) {
    try { await self.registration.navigationPreload.enable(); } catch (err) { /* older browser */ }
  }
  // Remove only caches owned by this app; another same-origin app may own its own caches.
  const names = await caches.keys();
  await Promise.all(names.filter(name => name.startsWith('s91-shell-') && name !== CACHE)
    .map(name => caches.delete(name)));
  await self.clients.claim();
})()));

// Tapping a Solar91 notification brings the open portal to the front, or opens it.
self.addEventListener('notificationclick', e => {
  e.notification.close();
  e.waitUntil(self.clients.matchAll({type: 'window', includeUncontrolled: true}).then(list => {
    const open = list.find(c => new URL(c.url).origin === self.location.origin);
    return open ? open.focus() : self.clients.openWindow('/');
  }));
});

self.addEventListener('fetch', e => {
  const request = e.request;
  if (request.mode === 'navigate') {
    // Network-first: a page carries live plant data, so a stale copy must never be shown. The
    // preloaded response is used when there is one; it is the same request, started earlier.
    e.respondWith((async () => {
      try {
        const preloaded = await e.preloadResponse;
        if (preloaded) return preloaded;
        return await fetch(request);
      } catch (err) {
        return new Response(OFFLINE, {headers: {'Content-Type': 'text/html; charset=utf-8'}});
      }
    })());
    return;
  }
  if (request.method !== 'GET') return;
  let url;
  try { url = new URL(request.url); } catch (err) { return; }
  if (!isShellAsset(url)) return;
  // Cache-first with a background refresh. app/core/assets.py already appends a content hash
  // as ?v=<hash>, so a changed file arrives as a different cache key and the stored copy of
  // the old one simply stops being asked for.
  e.respondWith((async () => {
    const cache = await caches.open(CACHE);
    const hit = await cache.match(request);
    const fresh = fetch(request).then(response => {
      if (response && response.ok && response.type === 'basic') cache.put(request, response.clone());
      return response;
    }).catch(() => hit);
    // Served from cache: keep the worker alive until the refresh has actually been written,
    // otherwise the browser may terminate it mid-put and the entry never updates.
    if (hit) { e.waitUntil(fresh); return hit; }
    return fresh;
  })());
});
