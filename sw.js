const CACHE = "flashcard-zh-v31";
const FILES = ["./", "./index.html", "./vocab.js", "./sentences.js", "./syllables.js", "./manifest.webmanifest",
               "./icons/icon-180.png", "./icons/icon-192.png", "./icons/icon-512.png"];

self.addEventListener("install", e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(FILES.map(f => new Request(f, { cache: "reload" })))));
  self.skipWaiting();
});

// từ điển lớn (~10 MB) để bộ nhớ đệm riêng: không tải lại mỗi lần app lên phiên bản; đổi dữ liệu thì tăng số này
const DICT_CACHE = "flashcard-zh-dict-1";

self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(k => k !== CACHE && k !== DICT_CACHE).map(k => caches.delete(k)))));
  self.clients.claim();
});

self.addEventListener("fetch", e => {
  const url = new URL(e.request.url);
  // tiến độ trên máy chủ luôn lấy mới, không qua bộ nhớ đệm
  if (e.request.method !== "GET" || url.origin !== location.origin || url.pathname.startsWith("/api/")) return;
  if (url.pathname.endsWith("/cvdict.txt")) {
    e.respondWith(caches.open(DICT_CACHE).then(async cache => {
      const cached = await cache.match(e.request, { ignoreSearch: true });
      if (cached) return cached;
      const res = await fetch(e.request);
      if (res.ok) cache.put(e.request, res.clone());
      return res;
    }));
    return;
  }
  e.respondWith(caches.open(CACHE).then(async cache => {
    const cached = await cache.match(e.request, { ignoreSearch: true });
    // không truyền thẳng e.request (yêu cầu điều hướng không cho đổi tuỳ chọn cache)
    const fresh = fetch(e.request.url, { cache: "no-cache", credentials: "same-origin" }).then(res => {
      if (res.ok) cache.put(e.request, res.clone());
      return res;
    }).catch(() => cached);
    return cached || fresh;
  }));
});
