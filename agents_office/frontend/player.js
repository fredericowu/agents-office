// The player: one small object saying which device, view and mode are in use, where the player is and what they look at, in the
// PlayerState v1 vocabulary (design office-sync-players-v1 section 4; the server validates the same enums). Pure (no DOM, no THREE).
//   input       { device: keyboard_mouse | touch | gamepad, gamepad: null | { family: xbox | playstation | generic, connected } }
//   view        orbit | first_person | third_person     (watch modes: orbit; FLY: first_person; WALK: first_person or third_person)
//   camera_mode director | free | follow                (meaningful when view = orbit; FLY and WALK report free)
//   mode        fly | character                         (character while WALK; fly otherwise, the watch modes included)
//   position    { building, floor (level index), x, y, z }: building-local x and z, scene y. The camera, the body in fly; the character's feet in WALK.
//   heading     yaw radians (the character's in WALK). camera { pos, target, fov }. follow: null | occupant id.
// The raw Gamepad.id never enters it, only the family; a Switch pad reports as generic outside the browser.
export const FAMILIES = ['xbox', 'playstation', 'switch', 'generic'];   // what the browser can tell us; 'switch' leaves as 'generic'
export const WIRE_FAMILIES = ['xbox', 'playstation', 'generic'];
export const INPUTS = ['gamepad', 'keyboard_mouse', 'touch'];
export const MODES = ['fly', 'character'];
export const CAMERA_MODES = ['director', 'free', 'follow'];
export const VIEWS = ['orbit', 'first_person', 'third_person'];
export const SET_MODES = [...CAMERA_MODES, 'fly', 'character'];   // what set_mode accepts
export const MAX_RATE = 5;   // onChange calls per second
// The commands a tab can be sent (the server's `office_*_player` tools): the op name and the hook that carries it out. A missing hook means
// "unsupported" in the acknowledgement, a hook that says no means "refused".
export const OP_HOOKS = { look_at: 'lookAt', follow: 'follow', set_mode: 'setMode', teleport: 'teleport', notify: 'notify', kick: 'kick', mute: 'mute',
  set_view: 'setView', fx: 'fx', sound: 'sound', hud: 'hud', reload: 'reload', capture: 'capture' };
export const FX_NAMES = ['confetti', 'sparks'];
export const MAX_NOTE = 200;

const r1 = (v) => Math.round((Number(v) || 0) * 10) / 10;
const r2 = (v) => Math.round((Number(v) || 0) * 100) / 100;
const vec = (p) => (Array.isArray(p) ? [r1(p[0]), r1(p[1]), r1(p[2])] : [0, 0, 0]);
const where = (p) => {
  const o = { building: p && p.building != null ? String(p.building) : '', floor: Number.isInteger(p && p.floor) ? p.floor : 0, x: r1(p && p.x), y: r1(p && p.y), z: r1(p && p.z) };
  return o;
};
const fin = (v) => typeof v === 'number' && Number.isFinite(v);

// createPlayer({ now, setTimer, clearTimer, lookAt, follow, teleport, setMode, notify, kick, mute, setView, fx, sound, hud, reload, capture }): the clock
// hooks default to Date.now / setTimeout / clearTimeout (tests inject fakes); the command hooks are what the app does for each op (each returns
// false to refuse; one that is not given makes its op "unsupported").
export function createPlayer(h = {}) {
  const now = h.now || (() => Date.now()), setT = h.setTimer || ((f, ms) => setTimeout(f, ms)), clrT = h.clearTimer || ((t) => clearTimeout(t));
  const s = { input: 'keyboard_mouse', gamepad: null, watch: 'director', flying: false, walk: null, position: where(), heading: 0, camera: { pos: [0, 0, 0], target: [0, 0, 0], fov: 50 }, follow: null };
  const subs = new Set();
  let lastSig = '', lastEmit = -1e9, timer = null;
  const build = () => ({
    v: 1,
    input: { device: s.input, gamepad: s.gamepad ? { family: s.gamepad.family === 'switch' ? 'generic' : s.gamepad.family, connected: true } : null },
    view: s.walk || (s.flying ? 'first_person' : 'orbit'), camera_mode: s.flying || s.walk ? 'free' : s.watch, mode: s.walk ? 'character' : 'fly',
    position: where(s.position), heading: r2(s.heading), camera: { pos: vec(s.camera.pos), target: vec(s.camera.target), fov: r1(s.camera.fov) },
    follow: s.follow || null,
  });
  const emit = () => { timer = null; lastEmit = now(); const st = build(); for (const cb of [...subs]) { try { cb(st); } catch (_) { /* a listener must not break the loop */ } } };
  const changed = () => {
    const sig = JSON.stringify(build());
    if (sig === lastSig) return; lastSig = sig;
    if (!subs.size || timer) return;
    const wait = 1000 / MAX_RATE - (now() - lastEmit);
    if (wait <= 0) emit(); else timer = setT(emit, wait);   // coalesced: one trailing call carries the latest state
  };
  return {
    state: build,
    // The app reports what it knows each frame; unknown keys are ignored, bad enum values are dropped.
    //   input, gamepad {family}, watch (director | follow | free), flying (FLY: first person), walk (WALK: null | first_person | third_person), position {building, floor, x, y, z},
    //   heading, camera {pos: [x,y,z], target: [x,y,z], fov}, follow
    update(p = {}) {
      if (INPUTS.includes(p.input)) s.input = p.input;
      if ('gamepad' in p) s.gamepad = p.gamepad && FAMILIES.includes(p.gamepad.family) ? { family: p.gamepad.family } : null;
      if (CAMERA_MODES.includes(p.watch)) s.watch = p.watch;
      if ('flying' in p) s.flying = p.flying === true;
      if ('walk' in p) s.walk = p.walk === 'first_person' || p.walk === 'third_person' ? p.walk : null;
      if (p.position) s.position = where(p.position);
      if (fin(p.heading)) s.heading = p.heading;
      if (p.camera) s.camera = { pos: p.camera.pos, target: p.camera.target, fov: fin(p.camera.fov) ? p.camera.fov : s.camera.fov };
      if ('follow' in p) s.follow = p.follow || null;
      changed();
    },
    onChange(cb) { subs.add(cb); return () => { subs.delete(cb); if (!subs.size && timer) { clrT(timer); timer = null; } }; },
    supports(op) { return typeof OP_HOOKS[op] === 'string' && typeof h[OP_HOOKS[op]] === 'function'; },
    // Commands from outside: look_at {b, f}, follow {occ}, set_mode {mode: director | follow | free | fly | character}, teleport {building, floor?, x, y?, z},
    // notify {text, level}, kick {until, reason?}, mute {until}, set_view {view}, fx {name}, sound {on}, hud {on}, reload, capture {id}
    // (the app supplies what they do). Anything else, or a malformed one, is refused: returns false, never throws.
    apply(cmd) {
      if (!cmd || typeof cmd !== 'object') return false;
      try {
        if (cmd.op === 'look_at' && h.lookAt && typeof cmd.b === 'string') return h.lookAt(cmd.b, typeof cmd.f === 'string' ? cmd.f : null) !== false;
        if (cmd.op === 'follow' && h.follow && typeof cmd.occ === 'string' && cmd.occ) return h.follow(cmd.occ) !== false;
        if (cmd.op === 'set_mode' && h.setMode && SET_MODES.includes(cmd.mode)) return h.setMode(cmd.mode) === true;
        if (cmd.op === 'teleport' && h.teleport && typeof cmd.building === 'string' && cmd.building && fin(cmd.x) && fin(cmd.z)
          && (cmd.floor == null || (Number.isInteger(cmd.floor) && cmd.floor >= 0) || (typeof cmd.floor === 'string' && cmd.floor)) && (cmd.y == null || fin(cmd.y))) {
          return h.teleport({ b: cmd.building, f: cmd.floor ?? null, x: cmd.x, y: cmd.y ?? null, z: cmd.z }) === true;
        }
        if (cmd.op === 'notify' && h.notify && typeof cmd.text === 'string' && cmd.text && cmd.text.length <= MAX_NOTE) return h.notify(cmd.text, cmd.level === 'warn' ? 'warn' : 'info') !== false;
        if ((cmd.op === 'kick' || cmd.op === 'mute') && h[cmd.op]) return h[cmd.op](cmd) !== false;
        if (cmd.op === 'set_view' && h.setView && VIEWS.includes(cmd.view)) return h.setView(cmd.view) === true;
        if (cmd.op === 'fx' && h.fx && FX_NAMES.includes(cmd.name)) return h.fx(cmd.name) === true;
        if ((cmd.op === 'sound' || cmd.op === 'hud') && h[cmd.op] && typeof cmd.on === 'boolean') return h[cmd.op](cmd.on) === true;
        if (cmd.op === 'reload' && h.reload) return h.reload() !== false;
        if (cmd.op === 'capture' && h.capture && typeof cmd.id === 'string' && cmd.id) return h.capture(cmd.id) === true;
      } catch (_) { /* a failing handler is a refused command */ }
      return false;
    },
  };
}

// playerState(env): the wire shape a tab POSTs to /api/presence, PlayerState v1 plus seeing and client (the vocabulary above)
// PlayerState v1: the one shape a tab reports about itself (design office-sync-players-v1 section 4). Pure: no DOM, no network.
// The gamepad card extends these two functions; the server accepts the full enum set from day one, so either card can merge first.
//   view        orbit | first_person | third_person       (today: orbit)
//   camera_mode director | free | follow                  (meaningful when view = orbit)
//   mode        fly | character                           (today: fly)
//   input       { device: keyboard_mouse | touch | gamepad, gamepad: null | { family, connected } }
export const V = 1;   // the wire version createPlayer().state() also reports as v

const pnum = (v, d = 0) => (typeof v === 'number' && Number.isFinite(v) ? v : d);
const pvec = (p) => (p && [pnum(p.x), pnum(p.y), pnum(p.z)]) || [0, 0, 0];

// `env` is a plain object the host fills in: { source, touch, camMode, pos, target, fov, heading, follow, building, floor,
// seeing, viewport, dpr, gfx, transport, fps, hud, sound }. Anything missing gets a neutral default.
export function playerState(env = {}) {
  const touch = env.touch === true;
  const cam = ['director', 'free', 'follow'].includes(env.camMode) ? env.camMode : 'free';
  const p = pvec(env.pos);
  const position = { x: p[0], y: p[1], z: p[2] };
  if (typeof env.building === 'string' && env.building) position.building = env.building;
  if (Number.isFinite(env.floor)) position.floor = env.floor;
  const s = env.seeing || {};
  const seeing = { occupants: Array.isArray(s.occupants) ? s.occupants.slice(0, 12) : [] };
  if (typeof s.building === 'string' && s.building) seeing.building = s.building;
  if (Number.isFinite(s.floor)) seeing.floor = s.floor;
  return {
    v: V,
    source: ['live', 'demo', 'stress'].includes(env.source) ? env.source : 'live',
    input: { device: env.device || (touch ? 'touch' : 'keyboard_mouse'), gamepad: env.gamepad || null },
    view: env.view || 'orbit',
    camera_mode: cam,
    mode: env.mode || 'fly',
    position,
    heading: pnum(env.heading),
    camera: { pos: pvec(env.pos), target: pvec(env.target), fov: pnum(env.fov, 50) },
    follow: typeof env.follow === 'string' && env.follow ? env.follow : null,
    seeing,
    client: {
      viewport: [Math.round(pnum(env.viewport && env.viewport[0])), Math.round(pnum(env.viewport && env.viewport[1]))],
      dpr: pnum(env.dpr, 1), touch, gfx: env.gfx === 'low' ? 'low' : 'high', transport: env.transport === 'poll' ? 'poll' : 'sse',
      fps: Math.round(pnum(env.fps)), hud: env.hud !== false, sound: env.sound === true,
    },
  };
}

// Remote control enters here only (the gamepad card treats a command as one more input source): the single entry that wraps player.apply
// and answers with the acknowledgement the tab sends back in its next beat. Never throws.
export function applyCommand(cmd, player) {
  const id = cmd && typeof cmd.id === 'string' ? cmd.id : '';
  if (!cmd || typeof cmd.op !== 'string' || !player || typeof player.apply !== 'function' || !player.supports || !player.supports(cmd.op)) return { ok: false, error: 'unsupported', id };
  let ok = false;
  try { ok = player.apply(cmd) === true; } catch (_) { ok = false; }
  return ok ? { ok: true, error: '', id } : { ok: false, error: 'refused', id };
}

// The tab's side of "at least once": a command id is applied once (a repeat is ignored), and its acknowledgement waits for the next beat.
// `store` (sessionStorage) keeps the ids across a reload, so a `reload` command cannot run again when the server sends it again.
export const MAX_ACKS = 8;
const SEEN_MAX = 200, RESEND_AFTER_MS = 8000, SEEN_KEY = 'office.cmds';
export function createInbox(player, { now = () => Date.now(), store = null } = {}) {
  const seen = new Map();   // id -> { ack, sentAt }   sentAt 0 = the ack still waits for a beat
  if (store) {
    try { for (const [id, ok] of JSON.parse(store.getItem(SEEN_KEY) || '[]').slice(-20)) if (typeof id === 'string') seen.set(id, { ack: { id, ok: ok === true, error: ok === true ? '' : 'refused' }, sentAt: 0 }); } catch (_) { /* no storage */ }
  }
  const save = () => { if (store) { try { store.setItem(SEEN_KEY, JSON.stringify([...seen].slice(-20).map(([id, e]) => [id, e.ack.ok]))); } catch (_) { /* private mode */ } } };
  return {
    // The command from the stream or a poll. Returns the acknowledgement it queued, or null for a repeat (a repeat whose ack went out long ago asks for it again).
    receive(cmd) {
      const id = cmd && typeof cmd.id === 'string' ? cmd.id : '';
      if (!id) return null;
      const e = seen.get(id);
      if (e) { if (e.sentAt && now() - e.sentAt > RESEND_AFTER_MS) e.sentAt = 0; return null; }
      const ack = applyCommand(cmd, player);
      seen.set(id, { ack, sentAt: 0 });
      while (seen.size > SEEN_MAX) seen.delete(seen.keys().next().value);
      save();
      return ack;
    },
    pending() { let n = 0; for (const e of seen.values()) if (!e.sentAt) n++; return n; },
    // Up to MAX_ACKS acknowledgements for the next beat; `back` returns them when the beat did not go through.
    take() { const out = []; for (const e of seen.values()) { if (!e.sentAt && out.length < MAX_ACKS) { e.sentAt = now(); out.push(e.ack); } } return out; },
    back(acks) { for (const a of acks || []) { const e = seen.get(a.id); if (e) e.sentAt = 0; } },
  };
}

// A canvas as a JPEG within `maxBytes`: `encode(quality)` resolves a Blob (or null); the first quality that fits wins, null when none does.
export async function fitJpeg(encode, maxBytes, qualities = [0.8, 0.65, 0.5, 0.35, 0.2]) {
  for (const q of qualities) {
    let b = null;
    try { b = await encode(q); } catch (_) { b = null; }
    if (b && b.size <= maxBytes) return b;
  }
  return null;
}
