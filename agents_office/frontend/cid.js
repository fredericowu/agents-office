// Per-tab client id (inert: no network, safe to import in every mode). It lives in sessionStorage so a reload keeps it, but a tab
// opened by another tab (window.open without noopener) starts with a COPY of its opener's sessionStorage. That tab is a fresh
// navigation that has an opener, so it must not keep the inherited id: two tabs would hash to one player.
export const CID_KEY = 'office.cid';
const OK = /^[A-Za-z0-9]{8,32}$/;
const mem = { cid: '', checked: false };

function fresh() {
  const a = new Uint8Array(12);
  (globalThis.crypto || { getRandomValues: (x) => x.map(() => Math.floor(Math.random() * 256)) }).getRandomValues(a);
  return Array.from(a, (b) => b.toString(36).padStart(2, '0')).join('').slice(0, 24);
}

function pageEnv() {
  try {
    const nav = performance.getEntriesByType('navigation')[0];
    return { opener: !!window.opener, navType: nav ? nav.type : 'navigate' };
  } catch (e) { return { opener: false, navType: 'reload' }; }
}

export function clientId(storage, env) {
  let s = storage;
  if (s === undefined) { try { s = window.sessionStorage; } catch (e) { s = null; } }
  let v = mem.cid;
  try { v = (s && s.getItem(CID_KEY)) || v; } catch (e) { /* none */ }
  if (!mem.checked) {
    mem.checked = true;
    const e = env || pageEnv();
    if (OK.test(v) && e.opener && e.navType === 'navigate') v = '';   // inherited from the opener's copy of the storage
  }
  if (OK.test(v)) { mem.cid = v; return v; }
  v = fresh();
  mem.cid = v;
  try { if (s) s.setItem(CID_KEY, v); } catch (e) { /* memory only */ }
  return v;
}
