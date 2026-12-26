// Presence beat: every 5 s, and at once (at most once per second) when something worth logging changes, the tab reports its
// PlayerState to this office's own `api/presence` (same origin, never a third party; the local hub accepts it and records nothing). Identity sessions only; a scoped key or an outage just stops it quietly. The client id is made per tab,
// kept in sessionStorage and also sent as `cid` on the stream and poll URLs, so the server can tell tabs apart. Imported best-effort.
import { playerState } from './player.js';
import { CID_KEY, clientId } from './cid.js';

export { CID_KEY, clientId };
export const BEAT_MS = 5000;
const MIN_GAP_MS = 1000;

// What a change is: the same fields the server logs as transitions (view, mode, input device, place, follow, camera mode).
export const signature = (st) => JSON.stringify([st.view, st.mode, st.camera_mode, st.input && st.input.device, st.follow,
  st.position && st.position.building, st.position && st.position.floor]);

// `acks` ({ take(), back(list), pending() }) carries the acknowledgements of commands the tab applied: sent in the next beat, put back when it fails.
export function startPresence(getEnv, { fetchFn = (...a) => fetch(...a), url = 'api/presence', setTimer = setInterval, now = () => Date.now(), acks = null } = {}) {
  const cid = clientId();
  let last = -Infinity, lastSig = '', stopped = false, backoffUntil = 0;
  async function beat(force) {
    const t = now();
    if (stopped || t < backoffUntil || (!force && t - last < BEAT_MS - 200) || t - last < MIN_GAP_MS) return 'skip';
    last = t;
    let st;
    try { st = playerState(getEnv()); } catch (e) { return 'skip'; }
    lastSig = signature(st);
    const out = acks ? acks.take() : [];
    try {
      const r = await fetchFn(url, { method: 'POST', credentials: 'same-origin', keepalive: true,
        headers: { 'content-type': 'application/json', 'x-office-request': '1' }, body: JSON.stringify(out.length ? { ...st, cid, acks: out } : { ...st, cid }) });
      if (r.status === 403 || r.status === 404) { stopped = true; return 'stopped'; }   // a key or a non-member: nothing to report
      if (r.status === 429 || r.status >= 500) { backoffUntil = t + 10000; if (out.length) acks.back(out); }
      else if (!r.ok && out.length) acks.back(out);
      return r.ok ? 'ok' : 'error';
    } catch (e) { backoffUntil = t + 10000; if (out.length) acks.back(out); return 'error'; }
  }
  const timer = setTimer(() => {
    let sig = '';
    try { sig = signature(playerState(getEnv())); } catch (e) { /* skip */ }
    beat(sig !== lastSig || !!(acks && acks.pending()));
  }, MIN_GAP_MS);
  beat(true);
  return { cid, beat, stop() { stopped = true; if (timer && typeof clearInterval === 'function') clearInterval(timer); } };
}
