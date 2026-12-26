// The waiting room (design office-need-human-floor-v1, section 3.3). Pure: no DOM, no three.js, no timers, no globals, so `node` can test it.
//
// A session that waits on a human holds a numbered waiting slot `k` on the Need Human floor (the server's `wait: {k}`). It holds no desk:
// `slotPoint` turns `k` into a home point on a grid over the floor's walkable rectangle, and `wanderAt` walks a small loop around that
// point. The loop reads WORLD time (worldclock.js), never the local render clock, so two tabs opened at different moments draw the
// same character at the same place. Coordinates are building-local, like every agent position in app.js.

export const CELL_X = 2.6, CELL_Z = 2.6;   // grid spacing: wider than twice the loop radius, so two neighbours never overlap
export const WANDER_R = 0.85;              // the loop's largest reach from the home point

export function hashStr(s) { let h = 7; for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0; return Math.abs(h); }

// The floor's walkable rectangle from the building the browser already has: the rooms' span in x, the back wall to the aisle in z,
// inset by the loop's reach. The lift lobby lies left of `rooms[0].x0`, so it is never inside.
export function waitRect(B) {
  const x0 = B.rooms[0].x0 + 1.2 + WANDER_R, x1 = B.rooms[B.rooms.length - 1].x1 - 1.2 - WANDER_R;
  const z0 = -B.hz + 3.4 + WANDER_R, z1 = B.aisleZ - 1.2 - WANDER_R;
  return { x0, x1: Math.max(x0, x1), z0, z1: Math.max(z0, z1) };
}

function gcd(a, b) { while (b) { [a, b] = [b, a % b]; } return a; }

export function gridOf(rect) {
  const cols = Math.max(1, Math.floor((rect.x1 - rect.x0) / CELL_X) + 1), rows = Math.max(1, Math.floor((rect.z1 - rect.z0) / CELL_Z) + 1);
  return { cols, rows, n: cols * rows };
}

// Slot index -> home point. The first `n` slots take distinct grid cells, spread over the floor (a stride coprime to `n`, so the
// first few waiters are not all in one corner). Past `n` the cells repeat with a small offset per lap: nobody is ever refused.
export function slotPoint(k, rect) {
  const { cols, rows, n } = gridOf(rect);
  k = Math.max(0, Math.floor(Number(k)) || 0);
  let stride = Math.max(1, Math.round(n * 0.618)); while (gcd(stride, n) !== 1) stride++;
  const lap = Math.floor(k / n), cell = ((k % n) * stride) % n, c = cell % cols, r = Math.floor(cell / cols);
  const gx = cols > 1 ? (rect.x1 - rect.x0) / (cols - 1) : 0, gz = rows > 1 ? (rect.z1 - rect.z0) / (rows - 1) : 0;
  const ox = lap ? Math.min(0.5 * lap, 1) * (lap % 2 ? 1 : -1) : 0, oz = lap ? Math.min(0.4 * lap, 0.8) * (lap % 3 ? 1 : -1) : 0;
  return { x: clampTo(rect.x0 + c * gx + ox, rect.x0, rect.x1), z: clampTo(rect.z0 + r * gz + oz, rect.z0, rect.z1) };
}
const clampTo = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

// Where the occupant is `worldTimeMs` after the epoch: a slow figure-of-eight around `home`, phase and size from a hash of `occ`.
// Returns the building-local x, z, the heading `ry` (atan2(dx, dz), as the walk code uses) and `moving` (always: it never stands).
export function wanderAt(home, occ, worldTimeMs) {
  const h = hashStr(String(occ)), period = 16 + (h % 9);                 // 16..24 s a lap
  const rx = 0.55 + ((h >> 4) % 4) * 0.1, rz = 0.35 + ((h >> 6) % 4) * 0.1, ph = ((h >> 8) % 628) / 100;
  const w = (2 * Math.PI) / period, t = worldTimeMs / 1000;
  const x = home.x + rx * Math.sin(w * t + ph), z = home.z + rz * Math.sin(2 * w * t + 2 * ph);
  const dx = rx * w * Math.cos(w * t + ph), dz = rz * 2 * w * Math.cos(2 * w * t + 2 * ph);
  return { x, z, ry: Math.atan2(dx, dz), moving: true };
}

// ---- who is drawn, and where (card 4375bf3b-9510-81a7: parked waiters vanished when they lost their character rig)
// A waiter is drawn on its slot whether it holds a rig or not. Both paths take the SAME home point and the SAME world-time wander, so a
// figure does not jump when it gains or loses a rig and two tabs agree. Entries are { occ, wait, b, i, x, z } with x, z = the slot's home.
export const isWaiter = (o) => !!(o && o.wait);

// Rig demotion order, first = demoted first: a non-waiter before any waiter, then the coolest, then the least recently active.
// `heat` and `lastAct` are the caller's. A waiter is only demoted when every rig is a waiter, and the crowd path still draws it.
export function demoteOrder(p, q) { return (isWaiter(p) - isWaiter(q)) || ((p.heat || 0) - (q.heat || 0)) || ((p.lastAct || 0) - (q.lastAct || 0)); }

// Snapshot promotion: the busy ones (already sorted worst first) take the budget, then waiters by slot while any is left.
export function snapshotPromotions(busy, occupants, max) {
  const picks = busy.slice(0, max), have = new Set(picks.map((a) => a.occ));
  const waiters = occupants.filter((a) => isWaiter(a) && !have.has(a.occ)).sort((p, q) => (p.wait.k - q.wait.k) || (p.occ < q.occ ? -1 : 1));
  for (const w of waiters) { if (picks.length >= max) break; picks.push(w); }
  return picks;
}

// Every waiter that holds no rig, with the position it is drawn at (building-local x, z, heading, floor index i, building b).
export function crowdWaiters(entries, worldTimeMs) {
  const out = [];
  for (const e of entries) if (isWaiter(e)) { const w = wanderAt({ x: e.x, z: e.z }, e.occ, worldTimeMs); out.push({ occ: e.occ, b: e.b | 0, i: e.i, x: w.x, z: w.z, ry: w.ry }); }
  return out;
}
