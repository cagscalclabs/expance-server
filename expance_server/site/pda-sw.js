// The PDA's service worker: keeps the app's own files, so that it opens
// without a signal. Nothing a pilot reads or writes goes through it.
'use strict';
const CACHE = 'expance-pda-2';
const SHELL = ['/pda', '/pda.css', '/pda.js', '/pda.webmanifest', '/assets/pda-192.png', '/assets/sky-tall.webp'];
self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k.startsWith('expance-pda-') && k !== CACHE)
    .map(k => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.origin !== location.origin || !SHELL.includes(url.pathname)) return;
  e.respondWith(fetch(e.request, { cache: 'no-cache' }).then(r => {
    if (r.ok) { const copy = r.clone(); e.waitUntil(caches.open(CACHE).then(c => c.put(url.pathname, copy))); }
    return r;
  }).catch(() => caches.match(url.pathname).then(r => r || Response.error())));
});
