// Camera rigs: a rig turns one frame's actions (input.js) into a camera pose. Pure (no DOM, no THREE), so node can drive it.
// A rig is { id, init(p), step(state, actions, dt, opts) -> state, pose(state) -> { pos, target }, fromPose({ pos, target }, opts) -> state }.
// State and results are plain {x, y, z} objects; step never mutates its input. `orbit` and `fly` live here; `first` and `third`
// (character rigs, the walking character of WALK mode) join RIGS with the same four functions, nothing else in the contract changes.
// Yaw: forward on the ground plane is (-sin yaw, -cos yaw), right is (cos yaw, -sin yaw): the same basis the orbit camera pans with.
export const PITCH_MIN = 0.1;       // orbit: keeps the camera above the horizon line
export const PITCH_MAX = 1.45;
export const FLY_SPEED = 14;        // scene units per second at full stick
export const FLY_SPRINT = 3;        // sprint multiplies the speed
export const FLY_PITCH = 1.5;       // rad, up and down
export const FLY_FOCUS = 12;        // the point "ahead of the camera" that the rest of the app reads as the focus
export const FLY_MIN_Y = 1;         // never below the ground

const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const num = (v, d = 0) => (Number.isFinite(v) ? v : d);
const P3 = (p = {}) => ({ x: num(p.x), y: num(p.y), z: num(p.z) });
// yaw and pitch (looking up = +) of the direction from `a` to `b`; no direction at all keeps yaw 0, level
const anglesTo = (a, b) => {
  const dx = b.x - a.x, dy = b.y - a.y, dz = b.z - a.z, h = Math.hypot(dx, dz);
  return { yaw: h > 1e-9 ? Math.atan2(-dx, -dz) : 0, pitch: Math.atan2(dy, h) };
};

export const orbit = {
  id: 'orbit',
  init: (p = {}) => ({ t: P3(p.t), yaw: num(p.yaw, 0.35), pitch: num(p.pitch, 0.2), dist: num(p.dist, 110) }),
  // the camera sits `dist` from the target, on the yaw side, raised by pitch (today's camPos in app.js)
  pose(s) {
    const { t, yaw, pitch, dist } = s;
    return { pos: { x: t.x + dist * Math.sin(yaw) * Math.cos(pitch), y: t.y + dist * Math.sin(pitch), z: t.z + dist * Math.cos(yaw) * Math.cos(pitch) }, target: { ...t } };
  },
  // today's inputFrame maths: a stick or keys pan on the look plane (speed grows with distance), rise lifts the target, the right stick
  // orbits, the triggers zoom. a.rise includes RT - LT on a pad, so the keyboard share is rise - zoom.
  step(s, a, dt, o = {}) {
    const k = s.dist * 0.9 * dt, m = a.move || { x: 0, y: 0 }, l = a.look || { x: 0, y: 0 }, zoom = a.zoom || 0, rise = (a.rise || 0) - zoom;
    const t = { ...s.t };
    t.x += -Math.sin(s.yaw) * k * m.y + Math.cos(s.yaw) * k * m.x;
    t.z += -Math.cos(s.yaw) * k * m.y - Math.sin(s.yaw) * k * m.x;
    t.y += k * 0.6 * rise;
    const dist = zoom ? clamp(s.dist * Math.exp(-zoom * dt * 1.6), num(o.rMin, 8), num(o.rMax, 400)) : s.dist;
    return { t, yaw: s.yaw - dt * l.x, pitch: l.y ? clamp(s.pitch - dt * l.y, PITCH_MIN, PITCH_MAX) : s.pitch, dist };
  },
  // The orbit that frames what `pose` sees: same camera position, target `dist` ahead. Pitch is held to the orbit's own range
  // (looking level or up tilts the view down to PITCH_MIN), and the target is recomputed from the clamped pitch so the position never moves.
  fromPose({ pos, target }, o = {}) {
    const p = P3(pos), g = anglesTo(p, P3(target));
    const dist = clamp(num(o.dist, 30), num(o.rMin, 8), num(o.rMax, 400)), yaw = g.yaw, pitch = clamp(-g.pitch, PITCH_MIN, PITCH_MAX);
    // o.bounds {minX, maxX, minZ, maxZ, minY}: the box the app clamps the orbit target to. Shorten the orbit (down to rMin) until the target
    // is inside it, so the first frame after landing does not clamp the target and drag the camera along.
    const c = { x: Math.sin(yaw) * Math.cos(pitch), y: Math.sin(pitch), z: Math.cos(yaw) * Math.cos(pitch) }, bd = o.bounds || {};
    let reach = dist;
    for (const [ax, lo, hi] of [['x', bd.minX, bd.maxX], ['y', bd.minY, null], ['z', bd.minZ, bd.maxZ]]) {   // t = p - dist * c
      if (c[ax] > 1e-9 && Number.isFinite(lo)) reach = Math.min(reach, (p[ax] - lo) / c[ax]);
      if (c[ax] < -1e-9 && Number.isFinite(hi)) reach = Math.min(reach, (hi - p[ax]) / -c[ax]);
    }
    const d = clamp(reach, num(o.rMin, 8), dist);
    return { t: { x: p.x - d * c.x, y: p.y - d * c.y, z: p.z - d * c.z }, yaw, pitch, dist: d };
  },
};

const dirOf = (s) => ({ x: -Math.sin(s.yaw) * Math.cos(s.pitch), y: Math.sin(s.pitch), z: -Math.cos(s.yaw) * Math.cos(s.pitch) });
// bounds { minX, maxX, minZ, maxZ, minY, maxY } (any missing side is open); y never goes below FLY_MIN_Y
const within = (p, b = {}) => ({
  x: clamp(p.x, num(b.minX, -Infinity), num(b.maxX, Infinity)), z: clamp(p.z, num(b.minZ, -Infinity), num(b.maxZ, Infinity)),
  y: clamp(p.y, Math.max(FLY_MIN_Y, num(b.minY, FLY_MIN_Y)), num(b.maxY, Infinity)),
});

export const fly = {
  id: 'fly',
  init: (p = {}) => ({ pos: P3(p.pos), yaw: num(p.yaw), pitch: clamp(num(p.pitch), -FLY_PITCH, FLY_PITCH) }),
  pose(s) { const d = dirOf(s); return { pos: { ...s.pos }, target: { x: s.pos.x + d.x * FLY_FOCUS, y: s.pos.y + d.y * FLY_FOCUS, z: s.pos.z + d.z * FLY_FOCUS } }; },
  // A free drone: the left stick / WASD moves along the look direction (forward) and across it (strafe), the right stick / drag looks,
  // rise (arrows, RT - LT) goes straight up or down, sprint (held) multiplies the speed.
  step(s, a, dt, o = {}) {
    const m = a.move || { x: 0, y: 0 }, l = a.look || { x: 0, y: 0 }, v = dt * FLY_SPEED * (a.held && a.held.sprint ? FLY_SPRINT : 1);
    const yaw = s.yaw - dt * (l.x || 0), pitch = clamp(s.pitch + dt * (l.y || 0), -FLY_PITCH, FLY_PITCH), d = dirOf({ yaw, pitch });
    return {
      pos: within({ x: s.pos.x + d.x * v * m.y + Math.cos(yaw) * v * m.x, y: s.pos.y + d.y * v * m.y + v * (a.rise || 0), z: s.pos.z + d.z * v * m.y - Math.sin(yaw) * v * m.x }, o.bounds),
      yaw, pitch,
    };
  },
  // a drag or a pinch: turn by dYaw (left +) and dPitch (up +) radians
  turn(s, dYaw, dPitch, o = {}) { return { ...s, yaw: s.yaw + num(dYaw), pitch: clamp(s.pitch + num(dPitch), -FLY_PITCH, FLY_PITCH) }; },
  // the wheel: `d` units along the look direction (negative backs off)
  dolly(s, d, o = {}) { const v = dirOf(s), k = num(d); return { ...s, pos: within({ x: s.pos.x + v.x * k, y: s.pos.y + v.y * k, z: s.pos.z + v.z * k }, o.bounds) }; },
  clamp(s, bounds) { return { ...s, pos: within(s.pos, bounds) }; },
  // the drone that has this camera: same position, looking the same way
  fromPose({ pos, target }, o = {}) {
    const p = P3(pos), g = anglesTo(p, P3(target));
    return fly.clamp({ pos: p, yaw: g.yaw, pitch: clamp(g.pitch, -FLY_PITCH, FLY_PITCH) }, o.bounds);
  },
};

// ---- WALK: a character on foot. `first` and `third` share one walker (pure, world coordinates) and differ only in where the camera sits.
// State { pos {x, y, z} (the feet), yaw, pitch (look up = +), lf (float floor: moves only in a lift), ride: null | { to }, moving, phase, box }.
// Options o: { walkSpeed, liftSpeed (the world file's `behavior`: scene units per second, floors per second; the same numbers the agents move at),  box {minX, maxX, minZ, maxZ, minY, maxY} (the building shell: floor slab and ceiling of the floor the character is on),
// levelY(i) (the building's stack), top (last floor index), lifts { x (car), cars [z], lobbyX } }. All in world units.
export const WALK_SPRINT = 1.8;     // sprint multiplies it
export const WALK_PITCH = 1.2;      // rad, up and down
export const WALK_MARGIN = 0.8;     // how close to an outer wall the feet go
export const LIFT_REACH = 3;        // standing this close to the lobby or the cars (x past lobbyX, z from a car's centre) is "at a lift"
export const EYE_Y = 1.75;          // first person: just above the head joint of makeChar (1.63)
export const TP_DIST = 6;           // third person: the camera this far behind the pivot, at most
export const TP_BASE = 0.3;         // ... raised by this elevation (rad) when looking level
export const TP_MIN = 0.4;          // ... and never closer than this; below WALK_MARGIN - TP_MARGIN, so the wall clearance always wins at the walking limit
export const TP_MARGIN = 0.3;       // ... and this far from every face of the shell
export const TP_PIVOT = 1.7;        // the point the third-person camera looks at, above the feet

const upTo = (a, b) => (a > b ? b : a);
const boxOf = (b) => (b && Number.isFinite(b.minX) && Number.isFinite(b.maxX) && Number.isFinite(b.minZ) && Number.isFinite(b.maxZ) ? { ...b } : null);
function walkerInit(p = {}, o = {}) {
  const lf = clamp(num(p.lf), 0, num(o.top, 1e9)), y = o.levelY ? o.levelY(lf) : num(p.pos && p.pos.y);
  return { pos: { x: num(p.pos && p.pos.x), y, z: num(p.pos && p.pos.z) }, yaw: num(p.yaw), pitch: clamp(num(p.pitch), -WALK_PITCH, WALK_PITCH), lf, ride: null, moving: false, phase: num(p.phase), box: boxOf(o.box || p.box) };
}
// The lift car the character stands at (0-based index into o.lifts.cars), or -1: not while riding.
export function liftAt(s, o = {}) {
  const L = o.lifts; if (s.ride || !L || !L.cars || !L.cars.length) return -1;
  if (s.pos.x < L.x - LIFT_REACH || s.pos.x > L.lobbyX + LIFT_REACH) return -1;
  let best = -1, bd = LIFT_REACH + 0.5;
  L.cars.forEach((z, k) => { const d = Math.abs(s.pos.z - z); if (d <= bd) { bd = d; best = k; } });
  return best;
}
// Ride to floor `to` from the car the character stands at; the same state back when there is no lift here or nowhere to go.
export function boardLift(s, to, o = {}) {
  const k = liftAt(s, o), f = Math.round(num(to, -1));
  if (k < 0 || f < 0 || f > num(o.top, 0) || f === Math.round(s.lf)) return s;
  return { ...s, pos: { x: o.lifts.x, y: s.pos.y, z: o.lifts.cars[k] }, ride: { to: f, k }, moving: false };
}
function walkerStep(s, a, dt, o = {}) {
  const l = a.look || { x: 0, y: 0 }, yaw = s.yaw - dt * num(l.x), pitch = clamp(s.pitch + dt * num(l.y), -WALK_PITCH, WALK_PITCH), box = boxOf(o.box) || s.box;
  const top = num(o.top, 1e9), at = (lf) => (o.levelY ? o.levelY(lf) : s.pos.y);
  if (s.ride) {   // in the lift: the floors go by at LIFT_SPEED, nothing else moves; stepping out puts the character in the lobby
    const d = s.ride.to - s.lf, v = num(o.liftSpeed) * dt;
    if (Math.abs(d) <= v) return { ...s, yaw, pitch, box, lf: s.ride.to, ride: null, moving: false, pos: { x: o.lifts ? o.lifts.lobbyX : s.pos.x, y: at(s.ride.to), z: s.pos.z } };
    const lf = clamp(s.lf + Math.sign(d) * v, 0, top);
    return { ...s, yaw, pitch, box, lf, moving: false, pos: { ...s.pos, y: at(lf) } };
  }
  const m = a.move || { x: 0, y: 0 }, mag = Math.hypot(num(m.x), num(m.y)), k = mag > 1 ? 1 / mag : 1, v = dt * num(o.walkSpeed) * (a.held && a.held.sprint ? WALK_SPRINT : 1);
  let x = s.pos.x + (-Math.sin(yaw) * m.y + Math.cos(yaw) * m.x) * k * v, z = s.pos.z + (-Math.cos(yaw) * m.y - Math.sin(yaw) * m.x) * k * v;
  if (box) { x = clamp(x, box.minX + WALK_MARGIN, box.maxX - WALK_MARGIN); z = clamp(z, box.minZ + WALK_MARGIN, box.maxZ - WALK_MARGIN); }   // each axis alone: the character slides along a wall
  const moving = Math.hypot(x - s.pos.x, z - s.pos.z) > 1e-9;
  return { ...s, yaw, pitch, box, moving, phase: moving ? s.phase + dt * 11 : s.phase, pos: { x, y: at(s.lf), z } };
}
// the camera of each rig: { pos, target } from the walker state
const headOf = (s) => ({ x: s.pos.x, y: s.pos.y + EYE_Y, z: s.pos.z });
const firstPose = (s) => { const h = headOf(s), d = dirOf(s); return { pos: h, target: { x: h.x + d.x * FLY_FOCUS, y: h.y + d.y * FLY_FOCUS, z: h.z + d.z * FLY_FOCUS } }; };
const tpElev = (s) => clamp(TP_BASE - s.pitch, -0.4, 1.3);
function thirdPose(s) {
  const t = { x: s.pos.x, y: s.pos.y + TP_PIVOT, z: s.pos.z }, q = tpElev(s), c = { x: Math.sin(s.yaw) * Math.cos(q), y: Math.sin(q), z: Math.cos(s.yaw) * Math.cos(q) }, b = s.box;
  let reach = TP_DIST;
  if (b) {   // pull the camera in along its own ray until it is inside the shell (every face, TP_MARGIN clear of it)
    const lo = { x: b.minX + TP_MARGIN, y: num(b.minY, -Infinity) + TP_MARGIN, z: b.minZ + TP_MARGIN }, hi = { x: b.maxX - TP_MARGIN, y: num(b.maxY, Infinity) - TP_MARGIN, z: b.maxZ - TP_MARGIN };
    for (const ax of ['x', 'y', 'z']) { if (c[ax] > 1e-9) reach = upTo(reach, (hi[ax] - t[ax]) / c[ax]); else if (c[ax] < -1e-9) reach = upTo(reach, (lo[ax] - t[ax]) / c[ax]); }
  }
  const d = clamp(reach, TP_MIN, TP_DIST);
  return { pos: { x: t.x + c.x * d, y: t.y + c.y * d, z: t.z + c.z * d }, target: t };
}
const charRig = (id, poseOf, fromCam) => ({
  id, init: walkerInit, pose: poseOf, step: walkerStep,
  turn(s, dYaw, dPitch) { return { ...s, yaw: s.yaw + num(dYaw), pitch: clamp(s.pitch + num(dPitch), -WALK_PITCH, WALK_PITCH) }; },
  // the character whose camera is this pose (o.lf: the floor it stands on, o.levelY and o.box as above)
  fromPose({ pos, target }, o = {}) { const p = P3(pos), g = anglesTo(p, P3(target)); return fromCam(p, P3(target), g, o); },
});
export const first = charRig('first', firstPose, (p, t, g, o) => walkerInit({ pos: { x: p.x, y: p.y - EYE_Y, z: p.z }, yaw: g.yaw, pitch: g.pitch, lf: o.lf }, { ...o, levelY: null }));
export const third = charRig('third', thirdPose, (p, t, g, o) => {
  const h = Math.hypot(p.x - t.x, p.z - t.z), el = Math.atan2(p.y - t.y, h);   // the camera looks back at the pivot: its yaw is the character's, the elevation says the pitch
  return walkerInit({ pos: { x: t.x, y: t.y - TP_PIVOT, z: t.z }, yaw: h > 1e-9 ? Math.atan2(p.x - t.x, p.z - t.z) : 0, pitch: TP_BASE - el, lf: o.lf }, { ...o, levelY: null });
});

export const RIGS = { orbit, fly, first, third };
