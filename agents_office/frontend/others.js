// The other players of the workspace, as the server's `players` frame lists them (design office-sync-players-v1, slice D). Pure (no DOM, no THREE).
// Keeps the last two samples of every id, answers an interpolated pose for a render time, fades a player in when it appears and out when a frame
// no longer lists it. The server samples at most every TICK_MS, so the tab renders one tick behind and never extrapolates past the last sample.
// A sample is stamped with the time it arrived here (client clock): the server's own clock is never compared with this one.
// An unchanged sample is "standing", never "gone": a player leaves only by being absent from a frame.
export const TICK_MS = 2000;
export const FADE_MS = 400;
export const KEYS = ['id', 'name', 'role', 'view', 'mode', 'b', 'f', 'x', 'y', 'z', 'heading', 'at'];

const fin = (v) => typeof v === 'number' && Number.isFinite(v);
const lerp = (a, b, k) => a + (b - a) * k;
// shortest way round for a yaw
const lerpAngle = (a, b, k) => { let d = (b - a) % (2 * Math.PI); if (d > Math.PI) d -= 2 * Math.PI; else if (d < -Math.PI) d += 2 * Math.PI; return a + d * k; };

export function createOthers({ tickMs: tickMs0 = TICK_MS, fadeMs = FADE_MS } = {}) {
  let tickMs = tickMs0;   // 2000 on the slow `players` frame, 100 while the play socket is open (setTickMs)
  const m = new Map();   // id -> { prev, last, since, gone: null | time it was dropped, meta }

  const sample = (e, t) => ({ t, b: e.b, f: e.f, x: e.x, y: e.y, z: e.z, heading: fin(e.heading) ? e.heading : 0 });

  // One listed player: new, back from gone, standing still or moved. ``seen`` collects the ids a whole-list update names.
  function upsert(e, now, seen) {
    if (!e || typeof e.id !== 'string' || !e.b || !fin(e.x) || !fin(e.y) || !fin(e.z)) return;   // nowhere to draw it
    if (seen) seen.add(e.id);
    const meta = { name: typeof e.name === 'string' ? e.name : '', role: typeof e.role === 'string' ? e.role : '', mode: e.mode === 'character' ? 'character' : 'fly', view: e.view || '' };
    const cur = m.get(e.id);
    if (!cur) { m.set(e.id, { prev: null, last: sample(e, now), since: now, gone: null, meta }); return; }
    cur.meta = meta;
    if (cur.gone !== null) { cur.gone = null; cur.since = now; cur.prev = null; cur.last = sample(e, now); return; }   // came back: fresh, no glide from where it left
    const same = cur.last.b === e.b && cur.last.f === e.f && cur.last.x === e.x && cur.last.y === e.y && cur.last.z === e.z && cur.last.heading === (fin(e.heading) ? e.heading : 0);
    if (same) { cur.rest = now; return; }   // standing still: keep the samples (the pose just holds), remember when it was last seen standing
    // A move after standing still starts from the latest standing observation, not from when the pose first arrived: otherwise the tab,
    // rendering one tick behind, would already be most of the way along. Only once the render time passed the last sample (no glide in progress).
    const from = cur.rest !== undefined && cur.rest - tickMs >= cur.last.t ? { ...cur.last, t: cur.rest } : cur.last;
    cur.prev = from; cur.last = sample(e, now); cur.rest = undefined;
  }

  // frame: the entries of a `players` frame (the whole list: whoever is not in it is gone). now: ms.
  function update(list, now) {
    const seen = new Set();
    for (const e of Array.isArray(list) ? list : []) upsert(e, now, seen);
    for (const [id, o] of m) if (!seen.has(id) && o.gone === null) o.gone = now;
  }

  // A play-socket `snap`: only the players that changed, plus the ids that left. Absence means nothing here: a player leaves only by being listed in `left`.
  function merge(changed, left, now) {
    for (const e of Array.isArray(changed) ? changed : []) upsert(e, now, null);
    for (const id of Array.isArray(left) ? left : []) { const o = m.get(id); if (o && o.gone === null) o.gone = now; }
  }

  // The poses to draw at `now` (ms): [{ id, name, role, mode, view, b, f, x, y, z, heading, alpha }]. Faded-out players are dropped here.
  function poses(now) {
    const out = [], rt = now - tickMs;
    for (const [id, o] of m) {
      let alpha = Math.min(1, Math.max(0, (now - o.since) / fadeMs));
      if (o.gone !== null) { alpha = Math.min(alpha, 1 - (now - o.gone) / fadeMs); if (alpha <= 0) { m.delete(id); continue; } }
      const a = o.prev, b = o.last;
      let p;
      if (!a || a.b !== b.b || rt >= b.t) p = b;             // one sample, a building change, or past the last sample: hold it (never extrapolate)
      else if (rt <= a.t) p = a;
      else { const k = (rt - a.t) / (b.t - a.t); p = { b: b.b, f: b.f, x: lerp(a.x, b.x, k), y: lerp(a.y, b.y, k), z: lerp(a.z, b.z, k), heading: lerpAngle(a.heading, b.heading, k) }; }
      out.push({ id, ...o.meta, b: p.b, f: p.f, x: p.x, y: p.y, z: p.z, heading: p.heading, alpha });
    }
    return out;
  }

  const clear = () => m.clear();
  return { update, merge, poses, clear, size: () => m.size, setTickMs(ms) { if (fin(ms) && ms > 0) tickMs = ms; } };
}
