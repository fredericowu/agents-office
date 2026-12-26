// Pointer-gesture recogniser for the stage canvas. Pure (no DOM, no THREE) so node can drive it with synthetic events.
// One finger / mouse drag pans (shift / right / middle button orbits). Two fingers pick ONE gesture and keep it until
// both lift: a pinch only zooms, a two-finger drag (or twist) only orbits. Joins and leaves rebase the baseline,
// so a finger landing or lifting never produces a jump.
export const TAP_SLOP = 5;        // px of travel before a press stops being a tap
export const PINCH_LOCK = 0.06;   // |ln(dist / startDist)| that locks the pinch gesture
export const ORBIT_LOCK = 14;     // px of midpoint travel (without a pinch) that locks the two-finger orbit
export const TWIST_LOCK = 0.12;   // rad of twist (without a pinch) that locks the two-finger orbit

export function createGestures(cb) {
  const ptrs = new Map();
  let g = null;
  const pts = () => [...ptrs.values()];
  const pair = () => {
    const [a, b] = pts();
    return { d: Math.max(Math.hypot(a.x - b.x, a.y - b.y), 1), mx: (a.x + b.x) / 2, my: (a.y + b.y) / 2, ang: Math.atan2(b.y - a.y, b.x - a.x) };
  };
  const rebase = () => {
    if (ptrs.size === 1) {
      const p = pts()[0];
      g = { mode: 'pan', x: p.x, y: p.y, moved: 99, live: true };
    } else if (ptrs.size === 2) {
      const s = pair();
      g = { mode: 'two', lock: null, d0: s.d, d: s.d, mx0: s.mx, my0: s.my, mx: s.mx, my: s.my, ang: s.ang, moved: 99, n: {} };
    } else g = null;
  };
  return {
    down(id, x, y, o = {}) {
      ptrs.set(id, { x, y });
      if (ptrs.size === 1) { g = { mode: o.orbit ? 'orbit' : 'pan', x, y, moved: 0 }; return; }
      if (ptrs.size > 2) { ptrs.delete(id); return; }   // a third finger is ignored
      rebase();
    },
    move(id, x, y) {
      if (!ptrs.has(id) || !g) return;
      ptrs.set(id, { x, y });
      if (g.mode === 'two') {
        if (ptrs.size !== 2) return;
        const s = pair();
        let dAng = s.ang - g.ang; dAng = Math.atan2(Math.sin(dAng), Math.cos(dAng));
        if (!g.lock) {
          // judge a paired snapshot: with interleaved events one finger's half-step looks like a pinch. Wait until both
          // fingers have reported, or one has reported 3 times alone (the other is genuinely still).
          g.n[id] = (g.n[id] || 0) + 1;
          const both = ptrs.size === 2 && [...ptrs.keys()].every((k) => g.n[k] > 0);
          if (!both && Math.max(...Object.values(g.n)) < 3) return;
          g.n = {};
          const zoomed = Math.abs(Math.log(s.d / g.d0)), travel = Math.hypot(s.mx - g.mx0, s.my - g.my0), twist = Math.abs(dAng);
          if (zoomed > PINCH_LOCK) g.lock = 'pinch';
          else if (travel > ORBIT_LOCK || twist > TWIST_LOCK) g.lock = 'orbit';
          if (g.lock) { g.d = s.d; g.mx = s.mx; g.my = s.my; g.ang = s.ang; }   // the dead zone is swallowed, not replayed
          return;
        }
        if (g.lock === 'pinch') cb.zoom(g.d / s.d, s.mx, s.my);
        else cb.orbit(s.mx - g.mx, s.my - g.my, dAng);
        g.d = s.d; g.mx = s.mx; g.my = s.my; g.ang = s.ang;
        return;
      }
      const dx = x - g.x, dy = y - g.y;
      g.moved += Math.abs(dx) + Math.abs(dy); g.x = x; g.y = y;   // advance the baseline first: a repeated position adds no travel
      if (g.moved < TAP_SLOP) return;
      if (!g.live) { g.live = true; return; }   // swallow the slop so the first frame does not lurch
      if (g.mode === 'pan') cb.pan(dx, dy); else cb.orbit(dx, dy, 0);
    },
    up(id, x, y) {
      if (!ptrs.has(id)) return;
      const tap = g && g.mode !== 'two' && g.moved < TAP_SLOP && ptrs.size === 1;
      ptrs.delete(id);
      if (ptrs.size) rebase(); else g = null;
      if (tap) cb.tap(x, y);
    },
    cancel(id) { if (!ptrs.has(id)) return; ptrs.delete(id); if (ptrs.size) rebase(); else g = null; },
    reset() { ptrs.clear(); g = null; },
    get active() { return ptrs.size; },
  };
}
