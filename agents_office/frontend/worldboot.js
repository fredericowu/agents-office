// Which structure is drawn FIRST, and why. Pure: no DOM, no clock of its own (fetch and timers are injected), so `node` tests it.
//
// The page used to draw the bundled seed tower and swap to the stored world once the live status frame named its version. Now the first
// draw is the structure the store answers (`api/world/structure`), on an empty stage while it loads. The bundled seed is drawn only
// when it is the right thing: the broadcast page (no API), or the store cannot answer (3 failed tries inside about 10 s), and then
// it is labelled. The answer says where the structure came from:
//   'bundled'       /broadcast/: the seed, no API request at all
//   'version'       ?version=N: that stored version, structure only
//   'store'         the tenant's world as the store has it (`notice: 'invalid'` when the stored document fails validation and the
//                   server stands the seed in for it: shown to full-access viewers only)
//   'seed-fallback' the store could not answer: the bundled seed, `reason` says why; `drawn` stays 0 so the real world replaces it
//   'gate'          the server refused (404: no role that sees a building; 401/403: sign in): nothing is drawn, `gate` names the screen

export const TRIES = 3, TRY_MS = 2800, RETRY_MS = 1000;

const wait = (ms, setTimer) => new Promise((res) => setTimer(res, ms));

async function once(fetchFn, url, setTimer, clearTimer) {
  const ac = typeof AbortController === 'function' ? new AbortController() : null;
  let t = null;
  const over = new Promise((_, rej) => { t = setTimer(() => { ac && ac.abort(); rej(new Error('timeout')); }, TRY_MS); });
  try {
    const r = await Promise.race([fetchFn(url, { cache: 'no-store', credentials: 'same-origin', signal: ac ? ac.signal : undefined }), over]);
    if (r.status === 404) return { gate: 'no-access' };
    if (r.status === 401 || r.status === 403) return { gate: 'login' };
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const st = await Promise.race([r.json(), over]);
    if (!st || typeof st.rev !== 'number' || !Array.isArray(st.buildings)) throw new Error('bad structure');
    return { st };
  } finally { clearTimer(t); }
}

// -> { source, structure, drawn, view, notice?, reason?, gate?, preview? }
export async function pickStructure({ fetchFn, seed, broadcast = false, version = null, setTimer = setTimeout, clearTimer = clearTimeout }) {
  if (broadcast) return { source: 'bundled', structure: seed, drawn: 0, view: null };
  let preview = null;
  if (version !== null && /^\d+$/.test(String(version))) {
    try {
      const a = await once(fetchFn, 'api/world/structure?rev=' + version, setTimer, clearTimer);
      if (a.gate) throw new Error('version not available');   // a missing/pruned version is a 404 too: the live request decides on access
      return { source: 'version', structure: a.st, drawn: Number(version), view: a.st.view || null, preview: { rev: Number(version) } };
    } catch (e) { preview = { rev: Number(version), failed: true }; }   // not available: the live world is drawn instead, as for a plain load
  }
  let reason = 'unreachable';
  for (let i = 0; i < TRIES; i++) {
    try {
      const a = await once(fetchFn, 'api/world/structure', setTimer, clearTimer);
      if (a.gate) return { source: 'gate', gate: a.gate, structure: null, drawn: null, view: null };
      const st = a.st, view = typeof st.view === 'string' ? st.view : null;
      return { source: 'store', structure: st, drawn: st.rev, view, notice: st.valid === false && !view ? 'invalid' : null, ...(preview ? { preview } : {}) };
    } catch (e) { reason = String((e && e.message) || e); }
    if (i < TRIES - 1) await wait(RETRY_MS, setTimer);
  }
  return { source: 'seed-fallback', structure: seed, drawn: 0, view: null, reason, ...(preview ? { preview } : {}) };
}

// The pill text for the first-draw state; null when the normal connection pill applies.
export const BOOT_PILLS = {
  loading: 'LOADING WORLD',
  'seed-fallback': 'BUILT-IN WORLD: store unavailable',
  invalid: 'BUILT-IN WORLD: the saved world is invalid',
};
export function bootPill(pick) {
  if (!pick) return null;
  if (pick.source === 'seed-fallback') return BOOT_PILLS['seed-fallback'];
  if (pick.notice === 'invalid') return BOOT_PILLS.invalid;
  return null;
}
