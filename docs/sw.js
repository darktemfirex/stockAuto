const CACHE = 'stockauto-mobile-v1';
const shell = ['./','./index.html','./app.js','./app.css','./manifest.webmanifest','./icon-192.png','./icon-512.png','./icon-maskable-512.png','./apple-touch-icon.png'];
const assets = new Set(shell.map(path => new URL(path,self.registration.scope).href));
self.addEventListener('install',event => event.waitUntil(
  caches.open(CACHE).then(cache => cache.addAll(shell)).then(() => self.skipWaiting())
));
self.addEventListener('activate',event => event.waitUntil(self.clients.claim()));
self.addEventListener('fetch',event => {
  if(event.request.method !== 'GET' || !assets.has(event.request.url)) return;
  event.respondWith((async () => {
    const cache = await caches.open(CACHE);
    try {
      const response = await fetch(event.request,{cache:'no-cache'});
      if(response.ok) await cache.put(event.request,response.clone());
      return response;
    } catch { return await cache.match(event.request) || Response.error(); }
  })());
});
