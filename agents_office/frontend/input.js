// Input layer: a gamepad snapshot plus the held keys become one actions object per frame. Pure (no DOM, no THREE), so node can
// drive it with fake pads. Standard gamepad layout (Xbox and PlayStation pads both report it); only the button NAMES differ per family.
export const DEAD_ZONE = 0.15;      // radial, rescaled so movement starts from zero
export const LOOK_YAW = 2.2;        // rad/s at full stick, sideways
export const LOOK_PITCH = 1.6;      // rad/s at full stick, up and down
export const KEY_TURN = 1.6;        // rad/s of Q / E (today's keyboard turn)

// Standard-layout button indexes.
export const BTN = { A: 0, B: 1, X: 2, Y: 3, LB: 4, RB: 5, LT: 6, RT: 7, VIEW: 8, MENU: 9, L3: 10, R3: 11, UP: 12, DOWN: 13, LEFT: 14, RIGHT: 15 };
// Action -> button index. Every one is an edge ("pressed this frame"); sprint is also reported as held.
export const ACTION_BUTTON = {
  interact: BTN.A, back: BTN.B, toggle_view: BTN.X, toggle_mode: BTN.Y, floor_down: BTN.LB, floor_up: BTN.RB,
  hud: BTN.VIEW, help: BTN.MENU, sprint: BTN.L3, home: BTN.R3, unpeel: BTN.UP, peel: BTN.DOWN, prev_agent: BTN.LEFT, next_agent: BTN.RIGHT,
};
export const ACTIONS = Object.keys(ACTION_BUTTON);

const NAMES = {
  xbox: ['A', 'B', 'X', 'Y', 'LB', 'RB', 'LT', 'RT', 'View', 'Menu', 'L3', 'R3'],
  playstation: ['Cross', 'Circle', 'Square', 'Triangle', 'L1', 'R1', 'L2', 'R2', 'Share', 'Options', 'L3', 'R3'],
  switch: ['B', 'A', 'Y', 'X', 'L', 'R', 'ZL', 'ZR', '-', '+', 'Left stick click', 'Right stick click'],
  generic: ['Button 1', 'Button 2', 'Button 3', 'Button 4', 'Button 5', 'Button 6', 'Button 7', 'Button 8', 'Button 9', 'Button 10', 'Left stick click', 'Right stick click'],
};
const DPAD = ['D-pad up', 'D-pad down', 'D-pad left', 'D-pad right'];
export function buttonName(family, index) {
  if (index >= 12 && index <= 15) return DPAD[index - 12];
  return (NAMES[family] || NAMES.generic)[index] || `Button ${index + 1}`;
}
export const actionName = (family, action) => buttonName(family, ACTION_BUTTON[action]);

// Family from the pad's name (Gamepad.id). Only the family leaves this module, never the raw name.
export function familyOf(id) {
  const s = String(id || '').toLowerCase();
  if (/xbox|xinput|microsoft|045e/.test(s)) return 'xbox';   // first: "Xbox Wireless Controller" also contains "wireless controller"
  if (/playstation|dualshock|dualsense|sony|054c|wireless controller/.test(s)) return 'playstation';
  if (/nintendo|switch|pro controller|joy-?con|057e/.test(s)) return 'switch';
  return 'generic';
}

// Radial dead zone, rescaled to 0..1 (direction kept).
export function deadZone(x, y, dz = DEAD_ZONE) {
  const m = Math.hypot(x, y);
  if (!(m > dz)) return { x: 0, y: 0 };
  const k = (Math.min(m, 1) - dz) / (1 - dz) / m;
  return { x: x * k, y: y * k };
}

const btn = (pad, i) => { const b = pad.buttons && pad.buttons[i]; return !!b && (b.pressed === true || b.value > 0.5); };
const val = (pad, i) => { const b = pad.buttons && pad.buttons[i]; return b ? (typeof b.value === 'number' ? b.value : b.pressed ? 1 : 0) : 0; };
const axis = (pad, i) => { const v = pad.axes && pad.axes[i]; return Number.isFinite(v) ? v : 0; };

// createInput() -> { poll(pad, keys, opts), note(kind), device(), pad() }
//   pad: a Gamepad-like snapshot ({id, mapping, buttons:[{pressed,value}], axes:[]}) or null; keys: Set of lowercase held keys.
//   opts.invertLook: flip the up/down look. opts.sprint: a keyboard sprint (Shift) held; L3 held on a pad also sprints.
// actions: move {x: right+, y: forward+} -1..1, look {x: turn right+, y: look up+} rad/s, rise (keyboard up/down plus zoom) -1..1,
//   zoom (RT in, LT out: RT - LT) -1..1, held {sprint}, pressed {<14 action names>}: true only on the poll the button went down.
export function createInput() {
  let device = 'keyboard_mouse', prev = null, padKey = null, info = null;
  const none = () => Object.fromEntries(ACTIONS.map((a) => [a, false]));
  return {
    note(kind) { if (kind === 'gamepad' || kind === 'keyboard_mouse' || kind === 'touch') device = kind; },
    device: () => device,
    pad: () => info,   // { family, standard } of the pad read last, or null
    poll(pad, keys = new Set(), opts = {}) {
      const a = { move: { x: 0, y: 0 }, look: { x: 0, y: 0 }, rise: 0, zoom: 0, held: { sprint: !!opts.sprint }, pressed: none(), pad: false };
      const k = (n) => keys.has(n);
      // keyboard: W S forward / back, A and the arrows strafe, Up / Down rise, Q / E turn (today's keyMove, as actions)
      a.move.y = (k('w') ? 1 : 0) - (k('s') ? 1 : 0);
      a.move.x = (k('arrowright') ? 1 : 0) - (k('a') || k('arrowleft') ? 1 : 0);
      a.rise = (k('arrowup') ? 1 : 0) - (k('arrowdown') ? 1 : 0);
      a.look.x = (k('e') ? KEY_TURN : 0) - (k('q') ? KEY_TURN : 0);
      if (!pad || pad.connected === false) { prev = null; padKey = null; info = null; return a; }
      const key = `${pad.index ?? 0}|${pad.id}`;
      info = { family: familyOf(pad.id), standard: pad.mapping === 'standard' };
      const down = ACTIONS.filter((n) => btn(pad, ACTION_BUTTON[n]));
      const now = Object.fromEntries(ACTIONS.map((n) => [n, down.includes(n)]));
      if (key !== padKey || !prev) prev = now;   // a pad that just appeared: what it already holds is not a press
      padKey = key;
      for (const n of ACTIONS) a.pressed[n] = now[n] && !prev[n];
      prev = now;
      a.held.sprint = now.sprint || a.held.sprint;
      const L = deadZone(axis(pad, 0), axis(pad, 1)), R = deadZone(axis(pad, 2), axis(pad, 3));
      const zoom = val(pad, BTN.RT) - val(pad, BTN.LT);
      const sign = opts.invertLook ? -1 : 1;
      const active = L.x || L.y || R.x || R.y || zoom || down.length || (pad.buttons || []).some((b, i) => i < 16 && b && b.pressed);
      if (active) device = 'gamepad';
      a.pad = device === 'gamepad';
      if (a.pad) {
        a.move.x = clamp1(a.move.x + L.x); a.move.y = clamp1(a.move.y - L.y);
        a.look.x += R.x * LOOK_YAW; a.look.y = -R.y * LOOK_PITCH * sign;
        a.zoom = zoom; a.rise = a.rise + zoom;
      }
      return a;
    },
  };
}
const clamp1 = (v) => Math.max(-1, Math.min(1, v));
