// The ambient life of the office as the browser plays it (design office-sync-players-v1, section 2).
//
// Two kinds of ambient, neither of them random in the browser:
//  * continuous: the sky, the traffic and the blinking racks are functions of WORLD time and the workspace seed
//    (`skyTod`, `wrapAt`, `ledOf`), so every viewer draws the same phase at the same world time;
//  * effects of a real event (confetti, sparks, smoke) are seeded by that event's id in app.js, so every tab draws the same burst;
//  * discrete: lift trips and small talk are decided by the backend (`ambient.py`) and arrive as `ambient` frames. The browser
//    only keeps them (`createAmbientQueue`) and starts each one when its `at` world time is reached.
//
// Demo and stress have no server clock to follow and no ambient frames: they run on the local clock with a fixed seed, and demo
// plans its own small talk with `localPlan`, the demo-only twin of the backend's plan (fiction, never sent anywhere).
// Pure: no DOM, no timers, no globals. `node` tests it.

export const SLOT_MS = 10_000;
export const DEMO_SEED = 'a0ff1ce5';
export const SKY_RATE = 0.045, SKY_PHASE = -1.2;   // the sky's angular speed (rad/s) and offset: one day every ~140 s

export function seedInt(seed) {
  let h = 2166136261;
  for (const ch of String(seed)) { h ^= ch.charCodeAt(0); h = Math.imul(h, 16777619); }
  return h >>> 0;
}
export function mulberry(a) { return function () { a |= 0; a = a + 0x6D2B79F5 | 0; let t = Math.imul(a ^ a >>> 15, 1 | a); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; }; }
// A small deterministic generator for one named thing ("led", 7) of one seed.
export function rngFor(seed, ...tags) { return mulberry(seedInt(seed + '\0' + tags.join('\0'))); }

// 0 (day) .. 1 (dusk) from the world time in ms. The workspace seed shifts the phase, so two workspaces are not in lockstep.
export function skyTod(worldMs, seed, periodS) {
  const phase = (seedInt(seed) % 1000) / 1000 * Math.PI * 2, rate = periodS > 0 ? (2 * Math.PI) / periodS : SKY_RATE;   // periodS: the world file's town.sky.period_s
  return (Math.sin((worldMs / 1000) * rate + SKY_PHASE + phase) + 1) / 2;
}

// A position that travels at `v` units/s from `x0` and wraps inside [lo, hi): a car on the street, a cloud in the sky.
export function wrapAt(x0, v, worldMs, lo, hi) {
  const span = hi - lo;
  const x = (x0 - lo + v * (worldMs / 1000)) % span;
  return lo + (x < 0 ? x + span : x);
}

// Phase and rate of one rack LED, from the seed and its index: {ph, f, cyan} (the colour is the index's, as before).
export function ledOf(seed, index, j) {
  const r = rngFor(seed, 'led', index);
  return { ph: r() * 10, f: 2 + r() * 4, cyan: j % 4 === 0 };
}
export const ledOn = (l, worldMs) => Math.sin((worldMs / 1000) * l.f + l.ph) > 0.1;

// The frames the server sends, kept until they are due. `due(worldMs)` returns each event once, in `at` order.
export function createAmbientQueue({ keep = 4 } = {}) {
  const frames = new Map();   // slot -> { events, next }
  return {
    push(fr) {
      if (!fr || typeof fr.slot !== 'number' || !Array.isArray(fr.events) || frames.has(fr.slot)) return;
      frames.set(fr.slot, { events: [...fr.events].sort((a, b) => a.at - b.at), next: 0 });
      for (const s of [...frames.keys()].sort((a, b) => a - b).slice(0, -keep)) frames.delete(s);
    },
    due(worldMs) {
      const out = [];
      for (const s of [...frames.keys()].sort((a, b) => a - b)) {
        const f = frames.get(s);
        while (f.next < f.events.length && f.events[f.next].at <= worldMs) {
          const e = f.events[f.next++];
          if (worldMs - e.at <= SLOT_MS) out.push(e);   // an event more than a slot old is stale (a tab that was asleep): skipped
        }
      }
      return out;
    },
    clear() { frames.clear(); },
    get size() { return frames.size; },
  };
}

// Demo only: the same shape of plan the backend makes, from the demo's own huddles. `summary` is {building: {floors, huddles: {h: [seats]}}}.
export function localPlan(seed, slot, summary) {
  const start = slot * SLOT_MS, out = [];
  for (const b of Object.keys(summary).sort()) {
    const info = summary[b] || {};
    for (let shaft = 0; shaft < 2; shaft++) {
      const r = rngFor(seed, slot, 'lift', b, shaft);
      if (info.floors > 0 && r() < 0.55) out.push({ k: 'lift_trip', b, shaft, to: Math.floor(r() * info.floors), at: start + Math.floor(r() * (SLOT_MS - 1000)) });
    }
    for (const h of Object.keys(info.huddles || {}).map(Number).sort((p, q) => p - q)) {
      const seats = [...info.huddles[h]].sort((p, q) => p - q), n = seats.length;
      if (n < 2) continue;
      [0, 5000].forEach((off, beat) => {
        const r = rngFor(seed, slot, 'talk', b, h, beat), si = Math.floor(r() * n), li = (si + 1 + Math.floor(r() * (n - 1))) % n;
        out.push({ k: 'talk', b, huddle: h, speaker: seats[si], listener: seats[li], phrase: Math.floor(r() * 12), reply: Math.floor(r() * 6), at: start + off + (h * 370) % 1500 });
      });
    }
  }
  return out.sort((p, q) => p.at - q.at);
}
