// Remote reload: the server puts the newest reload signal ({nonce, reason}) on every status frame (SSE and poll).
// A level, not an event, so a reconnect replays it; the guard below makes that harmless:
//  - a tab that has handled nothing yet only records the nonce it first sees (a new tab never reloads for an old signal);
//  - a later, different nonce is written to sessionStorage BEFORE navigating, so the reloaded page finds it handled.
// Reloading clears Cache Storage and service workers, re-fetches this page's own files past the HTTP cache, then
// replaces the URL with the same URL plus a changed `_r` (every other query flag and the hash are kept).
export const KEY = 'office.reload.handled';
const mem = { v: null };

function store() {
  try { const s = window.sessionStorage; s.getItem(KEY); return s; } catch (e) { return null; }
}
const read = () => { const s = store(); return mem.v ?? (s ? s.getItem(KEY) : null); };
const write = (v) => { const s = store(); try { if (s) s.setItem(KEY, v); else mem.v = v; } catch (e) { mem.v = v; } };

export function reloadUrl(href, nonce) {
  const u = new URL(href);
  u.searchParams.set('_r', String(nonce).slice(0, 12));
  return u.toString();
}

// Only what the Office owns: cache entries under this app's own path, and service workers scoped to it. Other apps
// on the same origin keep their caches and workers.
const OWN = () => new URL('.', location.href);
async function purge() {
  const own = OWN();
  const jobs = [];
  if (typeof caches !== 'undefined' && caches.keys) {
    jobs.push(caches.keys().then((ks) => Promise.all(ks.map(async (k) => {
      const c = await caches.open(k);
      for (const req of await c.keys()) if (req.url.startsWith(own.href)) await c.delete(req);
    }))));
  }
  if (navigator.serviceWorker && navigator.serviceWorker.getRegistrations) {
    jobs.push(navigator.serviceWorker.getRegistrations().then((rs) => Promise.all(rs.filter((r) => r.scope.startsWith(own.href)).map((r) => r.unregister()))));
  }
  // Refresh the HTTP cache entries of what this page loaded, so the reload below cannot be served stale files.
  const urls = new Set([location.href]);
  try { for (const e of performance.getEntriesByType('resource')) if (e.name.startsWith(own.href)) urls.add(e.name); } catch (e) { /* none */ }
  for (const url of [...urls].slice(0, 60)) jobs.push(fetch(url, { cache: 'reload' }).catch(() => {}));
  await Promise.race([Promise.allSettled(jobs), new Promise((r) => setTimeout(r, 4000))]);
}

// Returns 'unknown' | 'none' | 'baseline' | 'seen' | 'reload'. `go` is injectable for tests.
export function noteReload(sig, go = doReload) {
  if (!sig || typeof sig !== 'object') return 'unknown';   // the server has not read its signal yet: says nothing about "none"
  const nonce = typeof sig.nonce === 'string' ? sig.nonce : '';
  const handled = read();
  if (handled === null) { write(nonce); return nonce ? 'baseline' : 'none'; }
  if (!nonce) return 'none';
  if (nonce === handled) return 'seen';
  write(nonce);
  console.info('[office] reload requested' + (sig.reason ? ': ' + sig.reason : ''));
  go(nonce);
  return 'reload';
}

async function doReload(nonce) {
  try { await purge(); } catch (e) { /* reload anyway */ }
  location.replace(reloadUrl(location.href, nonce));
}
