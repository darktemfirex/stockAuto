// stockAuto 서비스 워커: 설치 가능하게 하고, 서버에 연결할 수 없을 때 안내 화면만 보여줍니다.
// 계좌 정보가 담긴 화면은 절대 캐시하지 않습니다(항상 서버에서 새로 받음).
const CACHE = "stockauto-shell-v1";
const SHELL = ["/stockauto/offline", "/stockauto/icons/icon-192.png"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((key) => key !== CACHE).map((key) => caches.delete(key))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  if (event.request.mode === "navigate") {
    event.respondWith(fetch(event.request).catch(() => caches.match("/stockauto/offline")));
  }
});
