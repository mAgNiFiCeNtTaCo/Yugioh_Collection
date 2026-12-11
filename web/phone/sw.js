// Service worker for the phone page. It keeps the page's own files only, so the page opens when the PC is
// not reachable. It never keeps API answers, card pictures or photos. It also shows the price alert
// notifications the PC sends (Web Push, ygocol/notify.py).
//
// Change ANY phone page file -> give VERSION a new number, then run
//   python tools/phone_setup.py --stamp-shell
// (tests/test_phone_shell.py fails when files changed under the same version).
const VERSION = 'ygocol-phone-v13';

const SHELL = [
  '/',
  '/phone/phone.css',
  '/phone/manifest.webmanifest',
  '/phone/icon-180.png',
  '/phone/icon-192.png',
  '/phone/icon-512.png',
  '/js/phone.js',
  '/js/phone-api.js',
  '/js/phone-cards.js',
  '/js/phone-check.js',
  '/js/phone-lookup.js',
  '/js/phone-queue.js',
  '/js/phone-review.js',
];

self.addEventListener('install', (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(VERSION);
    await cache.addAll(SHELL.map((url) => new Request(url, { cache: 'reload' })));
    await self.skipWaiting();
  })());
});

self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    for (const name of await caches.keys()) {
      if (name !== VERSION) await caches.delete(name);
    }
    await self.clients.claim();
  })());
});

self.addEventListener('push', (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch (e) {
    data = { body: event.data ? event.data.text() : '' };
  }
  event.waitUntil(self.registration.showNotification(data.title || 'Yu-Gi-Oh! Collection', {
    body: data.body || '',
    icon: '/phone/icon-192.png',
  }));
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  event.waitUntil((async () => {
    for (const client of await self.clients.matchAll({ type: 'window', includeUncontrolled: true })) {
      if ('focus' in client) return client.focus();
    }
    return self.clients.openWindow('/');
  })());
});

function timeout(ms) {
  return new Promise((_, reject) => setTimeout(() => reject(new Error('timeout')), ms));
}

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin || !SHELL.includes(url.pathname)) return;   // the network, untouched
  event.respondWith((async () => {
    const cache = await caches.open(VERSION);
    try {
      const fresh = await Promise.race([fetch(url.pathname, { cache: 'no-store' }), timeout(3500)]);
      if (fresh && fresh.ok) {
        cache.put(url.pathname, fresh.clone());
        return fresh;
      }
    } catch (e) {
      // the PC is not reachable: use the kept copy
    }
    const kept = await cache.match(url.pathname);
    return kept || new Response('The PC is not reachable.', { status: 503, headers: { 'Content-Type': 'text/plain' } });
  })());
});
