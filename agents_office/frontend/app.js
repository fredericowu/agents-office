// The AW Office (Sunset Tower 3D) — a watch-only viewer of this workspace's Agents Platform: a 3D Miami-style office
// tower with a GTA-flavoured look. Ported from the UX-Proto prototype agent-office-gta-3d.
// Sources: LIVE (this app's own SSE stream, fed server side from the workspace's own credential), DEMO (the bundled
// 20-event replay, fiction) and STRESS (server-generated fictional agents through the same pipeline as LIVE).
// three.js 0.160.0 is vendored (vendor/three.module.js): a private workspace window must not depend on a CDN.
import { probe, GATES } from './gate.js';
import { connectSource, ago } from './live.js';
import { createGestures } from './gestures.js';
import { planLabels, attention } from './tidy.js';
import { createDrawer, hudFlag, loadTowerName, sessionLabel, isTypingTarget } from './inspect.js';
import { store as lookStore, loadCatalog, fetchLooks, noteRev, resolveLook, lookSig, profileOf, saveLook, resetLook } from './characters.js';
import { createEditor } from './editor.js';
import { createCleanup } from './cleanup.js';
import { reconcileFollow, leftMessage, dismissedMessage } from './selection.js';
import { dressChar } from './wardrobe.js';
import { waitRect, slotPoint, wanderAt, demoteOrder, snapshotPromotions, crowdWaiters } from './waitroom.js';   // the waiting room: slot -> home point, wander from world time
import { SHELL_DEFAULTS, makeStack, buildModel, typeResolver, expandObject, objectBBox, buildingOrigins, carvePlates, wedgeGeometry, domeGeometry, levelOfFloor, pickFloorSeat, pickRigFill, pickRigDrop } from './layout.js';
import { createWorldSync } from './worldsync.js';
import { pickStructure, bootPill, BOOT_PILLS } from './worldboot.js';
import { createModelLayer, creditLines } from './models.js';
import { clientId } from './cid.js';
// Dynamic and best-effort: a streamer key that does not list /reload.js yet must not stop the scene from loading.
let noteReload = () => {};
let shouldReloadFor = (v, mine) => v > mine;
import('./worldrev.js').then((m) => { shouldReloadFor = m.shouldReloadFor; }).catch(() => {});
import('./reload.js').then((m) => { noteReload = m.noteReload; }).catch(() => {});
// The world clock and the ambient helpers (worldclock.js, ambient.js): dynamic and best-effort for the same reason. Without them
// the scene runs on the local clock, as before, and plays no backend-decided ambient (a lift idles, nobody makes small talk).
let clockApi = null, AMBM = null, ambQ = null, AMB_SEED = '', ambLocalSlot = -1;
Promise.all([import('./worldclock.js'), import('./ambient.js')]).then(([c, a]) => { clockApi = c.createWorldClock(); AMBM = a; ambQ = a.createAmbientQueue(); }).catch(() => {});
// World time in server UTC ms. Only a LIVE source follows the server's clock and seed; demo and stress run on the local clock with a fixed seed.
const worldNow = () => (clockApi && MODE === 'live' ? clockApi.worldNow() : Date.now());
const ambSeed = () => (MODE === 'live' && AMB_SEED ? AMB_SEED : 'a0ff1ce5');
function noteClock(now) { if (clockApi && MODE === 'live') clockApi.observe(now); }
// Players (presence.js, player.js): best-effort like reload.js, never in broadcast mode. The client id is per tab and also rides on the
// stream and poll URLs; the same sessionStorage key as presence.js, so both agree before the module has loaded.
const officeCid = () => { try { return clientId(); } catch (e) { return ''; } };
let presenceOn = false;

// Broadcast mode (broadcast.html): the page is fed by broadcast.js from coarse activity bands only. No request leaves
// this page except its own static files and `state`: no tower name, no looks, no drawer or editor, no source menu,
// no demo, no outage text, no raw error text, no window.__office.
const BROADCAST = document.documentElement.dataset.broadcast === '1';
export let broadcastHooks = null;
// Viewer permissions for the banner (card 4385bf3b). A hint only: every write is decided again by the server. Never in broadcast mode.
const ME = { canWrite: false };
if (!BROADCAST) fetch('api/me', { cache: 'no-store', headers: { 'x-office-request': '1' } }).then((r) => (r.ok ? r.json() : null)).then((d) => { if (d && d.can_write === true) { ME.canWrite = true; const w = document.getElementById('roErrWrap'); if (w) { w.classList.add('can'); w.setAttribute('role', 'button'); w.setAttribute('tabindex', '0'); w.title = 'Retry what can be retried, hide the rest'; } } }).catch(() => {});
// Feature flags sent by the server. A server that has no such route (older, or the broadcast process) keeps every feature on.
const FEATURES = BROADCAST ? Promise.resolve({ dj: true, cinematic: false }) : fetch('api/features', { cache: 'no-store', headers: { 'x-office-request': '1' } }).then((r) => (r.ok ? r.json() : null)).then((d) => ({ dj: !(d && d.dj === false), cinematic: !!(d && d.cinematic === true) })).catch(() => ({ dj: true, cinematic: false }));
// Controls hidden for now (card 4445bf3b): WALK, CINEMA and the SOURCE picker. Set a flag to true (and drop the matching rule in style.css) to bring one back.
// The /broadcast/ page is never gated: it keeps the cinematic view.
const OFFER = { walk: BROADCAST, cinema: BROADCAST };
let resolveBroadcast;
// Rooftop DJ (dj.js): loaded dynamically after the scene is up; a broadcast `dj` key that arrives earlier is held here.
let djApi = null, djPending = null;
export function djPush(d) { djPending = d; if (djApi) djApi.setBroadcast(d); }
export const broadcastReady = new Promise((r) => { resolveBroadcast = r; });

// Embedded copy of events.json (used only if fetching the file fails).
const FALLBACK_EVENTS = [
  { id: 'event-01', t_ms: 0, type: 'agent_spawn', agent: 'Mira', text: 'Mira clocks in' },
  { id: 'event-02', t_ms: 0, type: 'agent_spawn', agent: 'Theo', text: 'Theo opens the studio' },
  { id: 'event-03', t_ms: 0, type: 'agent_spawn', agent: 'Jules', text: 'Jules boots a workstation' },
  { id: 'event-04', t_ms: 0, type: 'agent_spawn', agent: 'Nia', text: 'Nia opens the test lab' },
  { id: 'event-05', t_ms: 0, type: 'agent_spawn', agent: 'Sol', text: 'Sol checks the server room' },
  { id: 'event-06', t_ms: 0, type: 'agent_spawn', agent: 'Bea', text: 'Bea opens the library' },
  { id: 'event-07', t_ms: 1600, type: 'task_assigned', agent: 'Mira', task: 'Release brief', text: 'Draft the morning release brief' },
  { id: 'event-08', t_ms: 3100, type: 'thinking', agent: 'Theo', task: 'Release layout', text: 'Sketching the release layout' },
  { id: 'event-09', t_ms: 4400, type: 'agent_call', agent: 'Mira', target: 'Theo', task: 'Release layout', text: 'Bring the brief to the design studio' },
  { id: 'event-10', t_ms: 6300, type: 'tool_call', agent: 'Sol', task: 'Sync health', tool: 'Log viewer', text: 'Inspect the sync queue' },
  { id: 'event-11', t_ms: 8300, type: 'error', agent: 'Sol', task: 'Sync health', text: 'The queue stopped sending heartbeats' },
  { id: 'event-12', t_ms: 9700, type: 'tool_call', agent: 'Jules', task: 'Release build', tool: 'Build runner', text: 'Compile the release candidate' },
  { id: 'event-13', t_ms: 11500, type: 'agent_reply', agent: 'Theo', target: 'Mira', task: 'Release layout', text: 'Send the reviewed layout upstairs' },
  { id: 'event-14', t_ms: 13200, type: 'blocked', agent: 'Nia', task: 'Smoke test', text: 'Waiting for the release candidate' },
  { id: 'event-15', t_ms: 15100, type: 'tool_result', agent: 'Jules', task: 'Release build', tool: 'Build runner', text: 'Release candidate is ready' },
  { id: 'event-16', t_ms: 17000, type: 'agent_call', agent: 'Jules', target: 'Nia', task: 'Smoke test', text: 'Deliver the candidate to the test lab' },
  { id: 'event-17', t_ms: 20500, type: 'tool_result', agent: 'Sol', task: 'Sync health', tool: 'Log viewer', text: 'Heartbeat restored after worker restart' },
  { id: 'event-18', t_ms: 22500, type: 'task_done', agent: 'Nia', task: 'Smoke test', text: 'Smoke test passed' },
  { id: 'event-19', t_ms: 24400, type: 'task_done', agent: 'Bea', task: 'Release notes', text: 'Publish the release notes' },
  { id: 'event-20', t_ms: 26900, type: 'agent_idle', agent: 'Mira', task: 'Release brief', text: 'Coffee break in the lounge' },
];

// ---------------------------------------------------------------- basics
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
const lerp = (a, b, t) => a + (b - a) * t;
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
function hashStr(s) { let h = 7; for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0; return Math.abs(h); }
function mulberry(a) { return function () { a |= 0; a = a + 0x6D2B79F5 | 0; let t = Math.imul(a ^ a >>> 15, 1 | a); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; }; }
const hexCache = {};
function hex(h) { if (hexCache[h]) return hexCache[h]; const s = h.replace('#', ''); return (hexCache[h] = [parseInt(s.slice(0, 2), 16), parseInt(s.slice(2, 4), 16), parseInt(s.slice(4, 6), 16)]); }
function mixc(a, b, t) { const A = hex(a), B = hex(b); return '#' + [0, 1, 2].map((i) => Math.round(lerp(A[i], B[i], t)).toString(16).padStart(2, '0')).join(''); }
function rgba(h, a) { const c = hex(h); return `rgba(${c[0]},${c[1]},${c[2]},${a})`; }
function fmtT(ms) { const neg = ms < 0; ms = Math.abs(ms); const s = Math.floor(ms / 1000), m = Math.floor(s / 60); return (neg ? '-' : '') + String(m).padStart(2, '0') + ':' + String(s % 60).padStart(2, '0') + '.' + Math.floor((ms % 1000) / 100); }

// SVG icon set: drawn as strokes so nothing depends on an emoji font being installed.
const ICON = {
  phone: '<rect x="7" y="2" width="10" height="20" rx="2"/><path d="M11 18h2"/>',
  call: '<path d="M5 4h4l2 5-3 2a11 11 0 0 0 5 5l2-3 5 2v4a2 2 0 0 1-2 2A17 17 0 0 1 3 6a2 2 0 0 1 2-2z"/>',
  reply: '<path d="M9 14L4 9l5-5"/><path d="M4 9h10a6 6 0 0 1 6 6v5"/>',
  coffee: '<path d="M5 9h11v6a4 4 0 0 1-4 4H9a4 4 0 0 1-4-4z"/><path d="M16 11h2a2 2 0 0 1 0 4h-2"/><path d="M8 2c0 2 2 2 2 4M12 2c0 2 2 2 2 4"/>',
  lounge: '<path d="M11 22c0-6 1-10 4-13"/><path d="M15 9c-3-3-8-3-11 0M15 9c2-4 6-5 8-3M15 9c4 0 6 3 6 6M15 9c-1 4-4 6-8 6"/>',
  walk: '<circle cx="13" cy="4" r="2"/><path d="M12 7l-2 6 3 3 1 6M10 13l-3 4M12 8l4 3 3-1"/>',
  hourglass: '<path d="M6 3h12M6 21h12M7 3c0 6 10 6 10 9s-10 3-10 9M17 3c0 6-10 6-10 9s10 3 10 9"/>',
  keys: '<rect x="2" y="7" width="20" height="10" rx="2"/><path d="M6 11h1M10 11h1M14 11h1M18 11h1M7 14h10"/>',
  log: '<path d="M6 3h10l3 3v15H6z"/><path d="M9 9h7M9 13h7M9 17h5"/>',
  build: '<path d="M14 3l7 7-3 3-7-7zM11 6l-8 8 3 3 8-8"/>',
  test: '<path d="M9 3h6M10 3v6l-5 10a2 2 0 0 0 2 3h10a2 2 0 0 0 2-3l-5-10V3"/>',
  search: '<circle cx="10" cy="10" r="6"/><path d="M15 15l6 6"/>',
  doc: '<path d="M6 3h9l4 4v14H6z"/><path d="M14 3v5h5M9 13h7M9 17h7"/>',
  gear: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M5 5l2 2M17 17l2 2M5 19l2-2M17 7l2-2"/>',
};
const svg = (k) => `<svg viewBox="0 0 24 24">${ICON[k] || ICON.gear}</svg>`;
const STAR = '<path d="M12 2l3 7h7l-5.5 4.5 2 7.5L12 17l-6.5 4 2-7.5L2 9h7z"/>';
const starSvg = (on) => `<svg viewBox="0 0 24 24" class="${on ? 'on' : 'off'}">${STAR}</svg>`;
function toolInfo(t) {
  const s = (t || '').toLowerCase();
  if (/log/.test(s)) return { icon: 'log', short: 'LOGS' };
  if (/build|compile/.test(s)) return { icon: 'build', short: 'BUILD' };
  if (/test/.test(s)) return { icon: 'test', short: 'TEST' };
  if (/search|find|explore/.test(s)) return { icon: 'search', short: 'SEARCH' };
  if (/doc|write|edit/.test(s)) return { icon: 'doc', short: 'EDIT' };
  if (!s) return { icon: 'keys', short: 'TYPING' };
  return { icon: 'gear', short: s.split(/\s+/)[0].slice(0, 7).toUpperCase() };
}

// ---------------------------------------------------------------- world layout (3D units)
let BW = 44, BD = 26, HX = BW / 2, HZ = BD / 2;   // the first building's shell: setModel sets it from its footprint (the interior stays 44 x 26 and at the origin)
let FH = 6.4;                               // the world's default floor height; a floor's own is LEVELS[i].h
const LOD_MID = 115, LOD_FAR = 175, R_MIN = 8;
const PAN = { x0: 200, x1: 200, z0: 200, z1: 200, y: 60 };   // how far the camera target may roam: the town incl. its other buildings (setModel)
let R_MAX = 340;                            // the camera's far limit grows with the building (setModel)
// The floors, bottom -> top, filled from the world file by setModel() and filled again whenever a new version is drawn: the array
// object stays the same so every reader keeps working. `w` weights the demo crowd only: the floor's `crowd` in the world file.
const LEVELS = [];
let TOP = 0, LOBBY = 0, MODEL = null, CORE = null;
// One NON-LEVEL sign band sits between the last floor and the rooftop (walls only: no agents, no rooms, not selectable).
// Overview pose (idle Director, Whole tower, first frame): the camera must sit above the roof slab (y=TOP) or the parapet hides the booth,
// yet stay shallow enough that the open-front floors (Test Lab back wall) are not foreshortened away.
const OVERVIEW_PITCH = 0.25;
const SIGN_BAND_H = 5.2;   // its share of the stack: the band's walls plus the 0.4 rooftop slab it carries
// The stack (layout.js makeStack): levelY(i) is the slab of floor i, continuous for a lift between floors; lvlOfY inverts it.
let levelY = (i) => (i - 1) * FH, lvlOfY = (y) => y / FH + 1, bandY0 = 0, bandY1 = 0;
const overviewY = () => levelY(TOP * 0.625) + 2;   // the overview target: floor 5 of today's 9
// A working agent types at its own desk (its home seat) in every state: the back wall carries bookshelves and props, so no state may
// move an agent off its seat.
const seatOf = (a) => a.home;
// Make a structure the current world: the floors, the stack, the room order, the rooftop huddles. Nothing is drawn here.
function setModel(model) {
  if (FIRST) { BW = FIRST.w; BD = FIRST.d; HX = BW / 2; HZ = BD / 2; }
  MODEL = model; FH = model.defaults.floor_height;
  LEVELS.length = 0;
  model.floors.forEach((f, i) => LEVELS.push({ i, code: f.code, name: f.name, kind: f.kind, wall: f.wall, floor: f.floor, w: f.crowd, h: f.h || FH, f }));
  TOP = LEVELS.length - 1; LOBBY = model.ground;
  ({ levelY, lvlOfY, bandY0, bandY1 } = makeStack(model.floors.map((f) => f.h), model.ground, model.layout.shell.band ? SIGN_BAND_H : 0));
  R_MAX = Math.max(340, 5.4 * (levelY(TOP) - levelY(0) + FH), 3 * EXTRA.reduce((m, e) => Math.max(m, Math.abs(e.o.x) + e.o.w, Math.abs(e.o.z) + e.o.d), 0));
  PAN.x0 = PAN.x1 = PAN.z0 = PAN.z1 = 200; PAN.y = 60;
  for (const e of EXTRA) {
    PAN.x0 = Math.max(PAN.x0, -(e.o.x - e.o.w / 2) + 10); PAN.x1 = Math.max(PAN.x1, e.o.x + e.o.w / 2 + 10);
    PAN.z0 = Math.max(PAN.z0, -(e.o.z - e.o.d / 2) + 10); PAN.z1 = Math.max(PAN.z1, e.o.z + e.o.d / 2 + 10);
    PAN.y = Math.max(PAN.y, e.model.floors.reduce((a, f) => a + f.h, 0) + 10);
  }
  // rooms: office floors bottom to top, then the basement; a world without office floors falls back to the lobby, then any floor
  const idx = (kinds) => LEVELS.filter((L) => kinds.includes(L.kind)).map((L) => L.i);
  let rf = [...idx(['office']), ...idx(['basement'])];
  if (!rf.length) rf = idx(['lobby']);
  if (!rf.length) rf = LEVELS.filter((L) => L.kind !== 'roof').map((L) => L.i);
  if (!rf.length) rf = [0];
  ROOM_ORDER.length = 0; for (const i of rf) for (let w = 0; w < 2; w++) ROOM_ORDER.push({ i, w });
  for (const n in CAST) CAST[n].home.i = Math.min(CAST[n].home.i, TOP);   // a smaller world: the demo cast stays inside it
  HUDDLES.length = 0; HUDDLES.push(...(LEVELS[TOP].f.idle || []));
  buildBlds();
}
// ---- the per-building runtime. Every building of the world has the same things for its agents: a stack of floors, a lift pair, two
// rooms per office floor, huddles on the roof and a front door. BLD[0] wraps the globals above; every building takes its lifts, rooms, street
// and shell from its own blocks of the world file (a block left out is derived from the footprint: layout.js buildingLayout). Agent positions are building-local: the scene adds `org` (the building's place on the town ground).
const BLD = [];
const bld = (ix) => BLD[ix] || BLD[0];
function roomOrderOf(levels) {
  const idx = (kinds) => levels.filter((L) => kinds.includes(L.kind)).map((L) => L.i);
  let rf = [...idx(['office']), ...idx(['basement'])];
  if (!rf.length) rf = idx(['lobby']);
  if (!rf.length) rf = levels.filter((L) => L.kind !== 'roof').map((L) => L.i);
  if (!rf.length) rf = [0];
  return rf.flatMap((i) => [{ i, w: 0 }, { i, w: 1 }]);
}
// One building's runtime from its model: the footprint, the stack and the layout blocks of the world file (lifts, rooms, street, shell).
function makeBld(ix, org, w, d, model, levels, st, slice, name) {
  const L = model.layout, hx = w / 2, hz = d / 2, top = levels.length - 1, R = L.rooms, wing = R.wing_x;
  return { ix, id: model.id, name, area: model.area || null, org: { x: org.x, z: org.z }, o: { x: org.x, z: org.z, w, d }, hx, hz, levels, top, lobby: model.ground, levelY: st.levelY, lvlOfY: st.lvlOfY, bandY0: st.bandY0, bandY1: st.bandY1,
    carX: L.lifts.x, carsZ: L.lifts.cars, lobbyX: L.lifts.lobby_x, aisleZ: R.aisle_z, rooms: [{ x0: R.x0, x1: wing }, { x0: wing, x1: R.x1 }], wing, shell: L.shell,
    roomOrder: roomOrderOf(levels), huddles: levels[top].f.idle || [], lounge: [], slots: null, slice, streetZ: L.street.z, doorZ: L.street.door_z, lv: [], rec: null };
}
function buildBlds() {
  BLD.length = 0;
  const st0 = { levelY, lvlOfY, bandY0, bandY1 };
  const b0 = makeBld(0, { x: 0, z: 0 }, BW, BD, MODEL, LEVELS, st0, () => sliceTop, MODEL.name);
  b0.roomOrder = ROOM_ORDER; b0.huddles = HUDDLES; b0.lounge = lounge; b0.lv = LV;   // the first building's lists are the ones the rest of the file already holds
  BLD.push(b0);
  EXTRA.forEach((E, k) => {
    const m = E.model, levels = m.floors.map((f) => ({ i: f.i, code: f.code, name: f.name, kind: f.kind, h: f.h, wall: f.wall, floor: f.floor, w: f.crowd, f }));
    BLD.push(makeBld(k + 1, { x: E.o.x, z: E.o.z }, E.o.w, E.o.d, m, levels, E.st, () => (XB[k] ? XB[k].slice : levels.length - 1), E.b.name));
  });
}
const SHIRTS = ['#ff4fa3', '#ff9f1c', '#22d3ee', '#7cff6b', '#b48bff', '#ffe14d', '#ff6b6b', '#2ee6d6', '#f8f8f8', '#5b8cff', '#ff7a3d', '#e879f9'];
const SKINS = ['#f3d1b5', '#e8b894', '#c98d6a', '#8d5a3b', '#6b4430', '#f1c6a0'];
const HAIRS = ['#141414', '#3b2416', '#5a3a1a', '#c0392b', '#d9d9d9', '#e6b450', '#2b1a12'];
// The demo replay's named agents (Mira, Theo...) live in demo_cast.json, fetched only for the demo (loadEvents). Any other name gets a
// hash-derived look and seat in castOf, so a world without the file still draws.
const CAST = {};
const LIVE_HOME = {};   // live/stress occupants: slug -> cast entry with a home seat from the group layout
function castOf(name) {
  if (LIVE_HOME[name]) return LIVE_HOME[name];
  if (CAST[name]) return CAST[name];
  const h = hashStr(name);
  return (CAST[name] = { color: SHIRTS[h % SHIRTS.length], hair: HAIRS[h % HAIRS.length], skin: SKINS[h % SKINS.length], role: 'Agent', home: { i: 1 + (h % 7), x: -10 + (h >> 3) % 26, z: 2 } });
}

// A look = the default (hash-derived) cast colours, overridden by the saved profile for this agent slug. While the editor is
// open its unsaved draft overrides the saved one in the scene (live preview); Cancel and a failed save drop it.
const DRAFTS = new Map();
let editor = null;
function lookOf(slug) { const d = DRAFTS.get(slug); return resolveLook(castOf(slug), d || profileOf(slug), lookStore.catalog, slug); }

// ---- rooftop lounge: idle agents sit in small huddles, each with its own seat (no two agents ever share a spot).
// A huddle is up to 4 seats on a ring around a centre, everyone facing it: seats 0 and 1 are opposite (a pair), 2 and 3 join
// as a group. Seats on a ring are >= behavior.lounge.gap apart and neighbouring rings stay > 2 units apart. Allocation is deterministic
// (lowest free seat, huddle order fixed) and a seat is held from the agent_idle event until the agent stops being idle.
// The numbers (`behavior.lounge` ring and sizes, `behavior.talk`, `behavior.standing`, the speeds) are the world file's: `BEH`, set by setTown from the structure the server
// sent resolved (the bundled seed when there is none). This file holds no copy of them.
const SEAT_DIR = [[1, 0], [-1, 0], [0, 1], [0, -1]];
const HUDDLES = [];                           // the rooftop's `idle` objects in file order, set by setModel
const lounge = [];                            // huddle index -> [name|null x4]
function huddleCentre(B, h) {
  const HU = B.huddles;
  if (h < HU.length) return HU[h];
  // the roof is full: extra rows continue past the back of the file's huddles, same spacing
  const o = h - HU.length;
  if (!HU.length) return { x: -6 + (o % 4) * 4, z: -4 * Math.floor(o / 4) };
  return { x: HU[o % HU.length].x, z: Math.min(...HU.map((c) => c.z)) - 4 * (Math.floor(o / HU.length) + 1) };
}
const loungeOcc = (B, h) => B.lounge[h].filter(Boolean).length;
const huddleCap = (B, h) => (h < B.huddles.length ? Math.max(1, Math.min(4, B.huddles[h].seats || 4)) : 4);   // the file's seat count for a roof huddle; overflow groups take four
function takeSlot(a) {
  if (a.slot) return a.slot;
  const B = bld(a.b | 0), lounge = B.lounge, sp = a.spot;
  if (sp && Number.isInteger(sp.h) && Number.isInteger(sp.k) && sp.h >= 0 && sp.h < 200 && sp.k >= 0 && sp.k < SEAT_DIR.length) {
    // the backend seated this session (reducer.py + lounge.py): every tab draws the same seat. A snapshot without `spot` (an older server) falls through to the local allocation below.
    while (lounge.length <= sp.h) lounge.push([null, null, null, null]);
    const c = huddleCentre(B, sp.h), d = SEAT_DIR[sp.k], x = c.x + d[0] * BEH.lounge.ring, z = c.z + d[1] * BEH.lounge.ring;
    lounge[sp.h][sp.k] = a.name;
    return (a.slot = { b: B.ix, h: sp.h, k: sp.k, x, z, cx: c.x, cz: c.z, ry: Math.atan2(c.x - x, c.z - z) });
  }
  let h = lounge.findIndex((_, i) => loungeOcc(B, i) > 0 && loungeOcc(B, i) < Math.min(huddleCap(B, i), BEH.lounge.sizes[i % BEH.lounge.sizes.length]));
  if (h < 0) h = lounge.findIndex((_, i) => loungeOcc(B, i) === 0);
  if (h < 0 && lounge.length >= B.huddles.length) h = lounge.findIndex((_, i) => loungeOcc(B, i) < huddleCap(B, i));   // every roof huddle is open: grow the groups
  if (h < 0) { h = lounge.length; lounge.push([null, null, null, null]); }
  const k = lounge[h].indexOf(null), c = huddleCentre(B, h), d = SEAT_DIR[k];
  lounge[h][k] = a.name;
  const x = c.x + d[0] * BEH.lounge.ring, z = c.z + d[1] * BEH.lounge.ring;
  return (a.slot = { b: B.ix, h, k, x, z, cx: c.x, cz: c.z, ry: Math.atan2(c.x - x, c.z - z) });
}
function dropLounge(e) {
  const s = e.lounge, hm = e.home, lounge = bld(s.b | 0).lounge;
  if (lounge[s.h] && lounge[s.h][s.k] === e.occ) lounge[s.h][s.k] = null;
  e.lounge = null; e.i = hm.i; e.x = hm.x; e.z = hm.z;
}
function releaseSlot(a) {
  if (!a.slot) return;
  const B = bld(a.b | 0), lounge = B.lounge;
  // work arrived while walking to the roof: drop the lounge trip (a lift ride in progress is re-aimed at the home floor)
  if (a.route.length) {
    if (a.route[0].t === 'lift') a.route = [{ t: 'lift', i: a.home.i }, { t: 'walk', x: B.lobbyX, z: B.carsZ[a.shaft], direct: true }, { t: 'walk', x: seatOf(a).x, z: seatOf(a).z }];
    else a.route = [];
  }
  if (lounge[a.slot.h] && lounge[a.slot.h][a.slot.k] === a.name) lounge[a.slot.h][a.slot.k] = null;
  a.slot = null; a.chat = null; a.look = null;
}
// fake socialising: generic small talk only, never anything from a real run
const talkPlay = new Map();                    // huddle key -> { ev, said } : the backend's `talk` event being played
const bldOf = (id) => BLD.find((x) => x.id === id) || (id ? null : BLD[0] || null);
// Small talk and lift trips are decided by the backend (ambient.py) and arrive as `ambient` frames; this tab only starts each one when
// its world time is reached. Demo and stress have no such frames: they plan their own with ambient.js `localPlan` (fiction).
function playAmbient() {
  if (!AMBM || !ambQ) return;
  const wn = worldNow();
  if (MODE !== 'live') ambLocal(wn);
  for (const e of ambQ.due(wn)) {
    const B = bldOf(e.b); if (!B) continue;
    if (e.k === 'lift_trip') { const car = shafts.find((c) => c.B === B && c.k === e.shaft); if (car && car.goal === null) car.goal = clamp(e.to | 0, 0, B.levels.length - 1); }
    else if (e.k === 'talk') talkPlay.set(B.ix * 1000 + e.huddle, { ev: e, said: 0 });
  }
}
function ambLocal(wn) {
  const slot = Math.floor(wn / AMBM.SLOT_MS) + 1;
  if (slot <= ambLocalSlot) return;
  ambLocalSlot = slot;
  const summary = {};
  for (const B of BLD) {
    const huddles = {};
    B.lounge.forEach((g, h) => { const ks = g.map((n, k) => (n ? k : -1)).filter((k) => k >= 0); if (ks.length >= 2) huddles[h] = ks; });
    summary[String(B.id ?? '')] = { floors: B.levels.length, huddles };
  }
  ambQ.push({ slot, events: AMBM.localPlan(ambSeed(), slot, summary) });
}
function socialTick() {
  const groups = new Map();
  for (const a of agents.values()) {
    if (a.slot && a.state !== 'idle') releaseSlot(a);
    a.chat = null; a.look = null;
    if (!a.slot || !a.spawned || a.route.length || a.phone || a.i !== bld(a.b | 0).top) continue;
    if (Math.hypot(a.x - a.slot.x, a.z - a.slot.z) > 0.05) continue;
    const gk = (a.slot.b | 0) * 1000 + a.slot.h;   // one talking group per huddle of each building
    if (!groups.has(gk)) groups.set(gk, []);
    groups.get(gk).push(a);
  }
  const wn = worldNow();
  for (const [h, list] of groups) {
    const pl = talkPlay.get(h);
    if (list.length < 2 || !pl || wn < pl.ev.at || wn > pl.ev.at + BEH.talk.turn_ms) continue;
    const sp = list.find((a) => a.slot.k === pl.ev.speaker), ls = list.find((a) => a.slot.k === pl.ev.listener);
    if (!sp || !ls || sp === ls) continue;   // the planned pair is not both sitting here yet: nothing is said
    for (const a of list) { a.chat = a === sp ? 'talk' : 'listen'; a.look = a === sp ? Math.atan2(ls.x - sp.x, ls.z - sp.z) : Math.atan2(sp.x - a.x, sp.z - a.z); }
    const free = (a) => !a.bubble || simTime >= a.bubble.until || a.bubble.social;
    if (pl.said < 1) { pl.said = 1; if (free(sp)) { say(sp, BEH.talk.lines[pl.ev.phrase % BEH.talk.lines.length], 2300); if (sp.bubble) sp.bubble.social = true; } }
    if (pl.said < 2 && wn >= pl.ev.at + BEH.talk.turn_ms / 2) { pl.said = 2; if (free(ls)) { say(ls, BEH.talk.reactions[pl.ev.reply % BEH.talk.reactions.length], 2300); if (ls.bubble) ls.bubble.social = true; } }
  }
}
const angLerp = (a, b, k) => a + Math.atan2(Math.sin(b - a), Math.cos(b - a)) * k;

const STATE = {
  idle: { c: '#8fd3ff', label: 'IDLE', heat: 0 },
  working: { c: '#3ddc84', label: 'WORKING', heat: 1 },
  thinking: { c: '#b18cff', label: 'THINKING', heat: 1 },
  reconnecting: { c: '#ffc857', label: 'RECONNECTING', heat: 0 },   // amber, at the desk: the platform is re-posting the run to its runner; nothing to do
  blocked: { c: '#ffb020', label: 'BLOCKED', heat: 3 },
  parked: { c: '#8793a3', label: 'PARKED', heat: 0 },   // a question older than a day: seated, no alarm, no floor heat
  error: { c: '#ff3b5c', label: 'ERROR', heat: 5 },
  done: { c: '#ffe35a', label: 'DONE', heat: 0 },
};
const STATES = Object.keys(STATE);
const PHONE_C = '#ff6ec7', REPLY_C = '#40e0ff';
const TYPE = {
  agent_spawn: { label: 'SPAWN', c: '#8fd3ff' }, task_assigned: { label: 'MISSION', c: '#ff9f1c' },
  thinking: { label: 'THINK', c: '#b18cff' }, tool_call: { label: 'TOOL', c: '#3ddc84' },
  tool_result: { label: 'RESULT', c: '#2ee6a6' }, agent_call: { label: 'CALL', c: '#ff6ec7' },
  agent_reply: { label: 'REPLY', c: '#40e0ff' }, blocked: { label: 'BLOCKED', c: '#ffb020' },
  error: { label: 'ERROR', c: '#ff3b5c' }, task_done: { label: 'DONE', c: '#ffe35a' }, agent_idle: { label: 'IDLE', c: '#9fb3c8' },
  agent_home: { label: 'HOME', c: '#9fb3c8' }, wakeup: { label: 'WAKEUP', c: '#ffd166' }, supervise: { label: 'WATCH', c: '#40e0ff' },
};

// ---------------------------------------------------------------- palette / time of day
// The palettes are the world file's (town.sky.palettes, read by townOf/setTown): no colour of the sky is a literal in this file.
let PALS = null;
let skyMode = 'cycle', tod = 0.35, P = null;
function pal() { if (!PALS) return P; const A = PALS.golden, B = PALS.dusk, o = {}; for (const k in A) o[k] = typeof A[k] === 'number' ? lerp(A[k], B[k], tod) : mixc(A[k], B[k], tod); return o; }

// ---------------------------------------------------------------- three.js scene
let THREE, scene, camera, renderer, BOX, raycaster;
const cvs = $('#stage');
const LV = [];               // per level runtime
const amb = { cars: [], leds: [], clouds: [] };
const shafts = [];           // elevator cars
const W = {};                // misc world handles (sky, sun, sea, lights, ...)
const matCache = new Map();
const plainCol = new Map();   // plain (option-less) cached materials → their colour, so Batch can merge them
let PLAIN = null;             // shared white Lambert used with per-instance colours
let towerBuilding = false;    // while the tower is being built, every cached material it creates is the tower's to release on a rebuild
const towerMats = new Set();
function mat(c, o) { const k = c + (o ? JSON.stringify(o) : ''); if (!matCache.has(k)) { const m = new THREE.MeshLambertMaterial({ color: c, ...o }); matCache.set(k, m); if (!o) plainCol.set(m, c); if (towerBuilding) towerMats.add(m); } return matCache.get(k); }
const M = (m) => (typeof m === 'string' ? mat(m) : m);
function blk(w, h, d, m, x, yb, z, parent, cast) {
  const me = new THREE.Mesh(BOX, M(m)); me.scale.set(w, h, d); me.position.set(x, yb + h / 2, z);
  me.receiveShadow = true; if (cast) me.castShadow = true; (parent || scene).add(me); return me;
}
// Batches static solids: every plain-colour one of a shape shares ONE InstancedMesh (per-instance colour);
// ones with special materials (emissive, transparent, animated) get one InstancedMesh per material. Shapes are the unit solids of
// the world file (box, cylinder, sphere, cone, wedge, dome), scaled per instance. `mark()` after each floor records how many instances
// of every mesh belong to the floors so far, so one mesh can serve the whole tower and the slice still hides the upper floors.
const GEO = {};
function geoOf(g) {
  if (g === 'box') return BOX;
  if (!GEO[g]) GEO[g] = g === 'cylinder' ? new THREE.CylinderGeometry(0.5, 0.5, 1, 20) : g === 'sphere' ? new THREE.SphereGeometry(0.5, 16, 12)
    : g === 'cone' ? new THREE.ConeGeometry(0.5, 1, 20) : g === 'dome' ? domeGeometry(THREE) : wedgeGeometry(THREE);
  return GEO[g];
}
class Batch {
  constructor() { this.m = new Map(); this.marks = []; }
  add(w, h, d, m, x, yb, z, ry = 0, rx = 0, rz = 0, g = 'box', yaw = 0) {
    m = M(m); const col = plainCol.get(m); const key = col ? (PLAIN || (PLAIN = new THREE.MeshLambertMaterial({ color: '#ffffff' }))) : m;
    let gs = this.m.get(key); if (!gs) this.m.set(key, gs = new Map());
    let arr = gs.get(g); if (!arr) gs.set(g, arr = []);
    arr.push([w, h, d, x, yb + h / 2, z, ry, rx, rz, col, yaw]);
  }
  mark() { this.marks.push(new Map([...this.m].map(([m, gs]) => [m, new Map([...gs].map(([g, a]) => [g, a.length]))]))); }
  build(parent, opts = {}) {
    const q = new THREE.Quaternion(), qy = new THREE.Quaternion(), up = new THREE.Vector3(0, 1, 0), e = new THREE.Euler(), mx = new THREE.Matrix4(), out = [];
    const pos = new THREE.Vector3(), scl = new THREE.Vector3();
    for (const [m, gs] of this.m) for (const [g, arr] of gs) {
      const im = new THREE.InstancedMesh(geoOf(g), m, arr.length);
      const c = new THREE.Color();
      arr.forEach((a, k) => {
        e.set(a[7], a[6], a[8]); q.setFromEuler(e);
        if (a[10]) { qy.setFromAxisAngle(up, a[10]); q.premultiply(qy); }
        mx.compose(pos.set(a[3], a[4], a[5]), q, scl.set(a[0], a[1], a[2])); im.setMatrixAt(k, mx); if (m === PLAIN) im.setColorAt(k, c.set(a[9]));
      });
      im.computeBoundingSphere();
      im.receiveShadow = true; im.castShadow = !!opts.cast; parent.add(im); out.push(im);
      if (this.marks.length) im.userData.marks = this.marks.map((mk) => (mk.get(m) && mk.get(m).get(g)) || 0);
    }
    return out;
  }
}
function canvasTex(w, h, draw) { const c = document.createElement('canvas'); c.width = w; c.height = h; draw(c.getContext('2d'), w, h); const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; t.anisotropy = 4; return t; }
function neonTex(text, c1, c2, { w = 1024, h = 160, size = 96, bg = null } = {}) {
  return canvasTex(w, h, (g) => {
    if (bg) { g.fillStyle = bg; g.fillRect(0, 0, w, h); }
    g.font = `italic 900 ${size}px "Arial Black", Impact, sans-serif`; g.textAlign = 'center'; g.textBaseline = 'middle';
    g.shadowColor = c2; g.shadowBlur = size * 0.4; g.lineWidth = size * 0.1; g.strokeStyle = c2; g.strokeText(text, w / 2, h / 2 + 4);
    g.shadowBlur = size * 0.15; g.fillStyle = c1; g.fillText(text, w / 2, h / 2 + 4);
  });
}
function plane(w, h, tex, parent, x, y, z, ry = 0, extra = {}) {
  const m = new THREE.Mesh(new THREE.PlaneGeometry(w, h), new THREE.MeshBasicMaterial({ map: tex, transparent: true, ...extra }));
  m.position.set(x, y, z); m.rotation.y = ry; parent.add(m); return m;
}

// Software-render mode. On a software GL stack (SwiftShader / llvmpipe, e.g. the YouTube stream browser) MSAA and an
// uncapped frame loop only burn CPU, so 'lite' starts at MEDIUM quality, drops antialiasing and caps the frame rate.
// ?render=full|lite forces either mode; ?fps=N overrides the cap (0 = uncapped).
const RENDER = { lite: false, auto: true, cap: 0, gl: '' };
function softwareGLRenderer() {
  try {
    const c = document.createElement('canvas'), gl = c.getContext('webgl2') || c.getContext('webgl');
    if (!gl) return '';
    const ext = gl.getExtension('WEBGL_debug_renderer_info');
    const name = String((ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER)) || '');
    const lose = gl.getExtension('WEBGL_lose_context'); if (lose) lose.loseContext();
    return name;
  } catch (e) { return ''; }
}
function initRenderMode() {
  const q = new URLSearchParams(location.search), force = q.get('render'), fpsQ = q.get('fps');
  RENDER.gl = softwareGLRenderer();
  const soft = /swiftshader|llvmpipe|software/i.test(RENDER.gl);
  RENDER.auto = force !== 'full' && force !== 'lite';
  RENDER.lite = force === 'lite' || (RENDER.auto && soft);
  RENDER.cap = RENDER.lite ? 30 : 0;
  if (fpsQ !== null && fpsQ !== '' && Number.isFinite(Number(fpsQ))) RENDER.cap = clamp(Math.round(Number(fpsQ)), 0, 120);
}
// The stage: renderer, camera, sky colour, lights. No world yet: it is drawn once, empty, while the structure is fetched.
function buildStage() {
  initRenderMode();
  scene = new THREE.Scene();
  camera = new THREE.PerspectiveCamera(45, innerWidth / innerHeight, 0.5, 2200);
  renderer = new THREE.WebGLRenderer({ canvas: cvs, antialias: !RENDER.lite, powerPreference: 'high-performance' });
  renderer.setPixelRatio(Math.min(2, devicePixelRatio)); renderer.shadowMap.enabled = true; renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  BOX = new THREE.BoxGeometry(1, 1, 1); raycaster = new THREE.Raycaster();
  // sky: a tiny gradient canvas redrawn as the time of day drifts
  W.skyCanvas = document.createElement('canvas'); W.skyCanvas.width = 2; W.skyCanvas.height = 256;
  W.skyTex = new THREE.CanvasTexture(W.skyCanvas); W.skyTex.colorSpace = THREE.SRGBColorSpace; scene.background = W.skyTex;
  scene.background = new THREE.Color('#171b2e');   // until the world is populated and the sky gradient takes over
  scene.fog = new THREE.Fog('#ffc79a', 280, 1100);
  W.hemi = new THREE.HemisphereLight('#ffe3cf', '#7a5a5a', 1.0); scene.add(W.hemi);
  W.sunL = new THREE.DirectionalLight('#ffd9a8', 1.5); W.sunL.position.set(60, 90, -120); W.sunL.castShadow = true;
  W.sunL.shadow.mapSize.set(2048, 2048); Object.assign(W.sunL.shadow.camera, { left: -70, right: 70, top: 70, bottom: -70, near: 10, far: 400 }); W.sunL.shadow.bias = -0.0006;
  scene.add(W.sunL);
  W.fill = new THREE.DirectionalLight('#ffffff', 0.35); W.fill.position.set(-40, 50, 120); scene.add(W.fill);   // keeps the open front readable
  renderer.setSize(innerWidth, innerHeight, false); renderer.render(scene, camera);
  if (!BROADCAST) setBootPill(BOOT_PILLS.loading);
}
// The world: the town and every building, built once from the structure that was fetched (setTown and setModel have run).
function buildWorld() {
  scene.background = W.skyTex;
  buildTowerScene();
}

// ---- the town, drawn from the world file (TOWN, read by townOf). It hangs under TM.root, a child of the tower's root, so a new version
// disposes the town with the tower and builds it again. Rules (design office-blank-boot-v1): every block is optional and an absent one draws
// nothing and throws nothing; `town.scene: "plain"` draws the ground and the sky only; an object of a type the browser does not know is skipped.
const TM = { root: null, ground: null, sun: null, sunGlow: null, stars: null, cloudMat: null, sea: null, glintMat: null, glint: null, leaf: null, trunk: null, lamps: [], wins: [], drawn: 0, skipped: 0 };
let TOWN = null, STRUCT = null, BEH = null;   // BEH: the world file's `behavior` block, resolved (see setTown)
function resetTM() {
  Object.assign(TM, { root: null, ground: null, sun: null, sunGlow: null, stars: null, cloudMat: null, sea: null, glintMat: null, glint: null, leaf: null, trunk: null, lamps: [], wins: [], drawn: 0, skipped: 0 });
  amb.cars = []; amb.clouds = [];
}
// A world's town, with what it leaves out resolved: the sky (and any sky field) it does not state is the bundled seed's, the water, the
// traffic and the objects it does not state are none. `plain` is the sky and the ground alone. A stated ground colour is the day colour of the palette.
function townOf(st) {
  const t = st && st.town && typeof st.town === 'object' ? st.town : {}, d = (SEED && SEED.town) || {}, ds = d.sky || {}, ts = t.sky && typeof t.sky === 'object' ? t.sky : {};
  const plain = t.scene === 'plain', pals = { ...(ds.palettes || {}), ...(ts.palettes || {}) };
  const gc = t.ground && typeof t.ground === 'object' ? t.ground.color : null;
  if (!pals.golden) pals.golden = pals.dusk || {};
  if (!pals.dusk) pals.dusk = pals.golden;
  const golden = gc ? { ...pals.golden, ground: gc } : pals.golden;
  const sky = { ...ds, ...ts }, n = (v, hi) => Math.max(0, Math.min(hi, Math.floor(Number(v) || 0)));
  const tr = !plain && t.traffic && Array.isArray(t.traffic.lanes) && t.traffic.lanes.length ? { ...(d.traffic || {}), ...t.traffic } : null;
  const traffic = tr && { lanes: tr.lanes.filter((l) => l && Number.isFinite(l.z)), cars: n(tr.cars, 40), speed: Array.isArray(tr.speed) && tr.speed.length === 2 ? tr.speed.map(Number) : [1, 1], colors: Array.isArray(tr.colors) && tr.colors.length ? tr.colors : ['#ffffff'] };
  return {
    scene: plain ? 'plain' : (t.scene || 'sunset-coast'),
    sky: { mode: ['cycle', 'golden', 'dusk'].includes(sky.mode) ? sky.mode : 'cycle', period: Number(sky.period_s) > 0 ? Number(sky.period_s) : null, sun: sky.sun !== false, stars: n(sky.stars, 2000), clouds: n(sky.clouds, 40) },
    pals: { golden, dusk: { ...golden, ...pals.dusk } },
    water: !plain && t.water && Number.isFinite(t.water.edge_z) ? { edge_z: t.water.edge_z } : null,
    traffic: traffic && traffic.lanes.length ? traffic : null,
    objects: !plain && Array.isArray(t.objects) ? t.objects : [],
  };
}
let TOWN_MODE = null;
function setTown(structure) {
  STRUCT = structure; BEH = structure.behavior || SEED.behavior; TOWN = townOf(structure); PALS = TOWN.pals; skyT = 0;
  if (TOWN_MODE !== TOWN.sky.mode) { TOWN_MODE = TOWN.sky.mode; skyMode = TOWN.sky.mode; const el = $('#skySel'); if (el) el.value = skyMode; }   // the world's mode, until the viewer picks another
}
function buildTown(structure) {
  const T = TOWN; TM.root = new THREE.Group(); W.towerRoot.add(TM.root);
  ensureShared();   // the unit plane the lettering is drawn on
  TM.ground = new THREE.MeshLambertMaterial({ color: T.pals.golden.ground });
  buildSkyDeco(TM.root, T.sky);
  if (T.water) buildWater(TM.root, T.water);
  const r = drawTownObjects(TM.root, T.objects, typeResolver(structure, CORE));
  TM.drawn = r.drawn; TM.skipped = r.skipped;
  if (T.traffic) buildTraffic(TM.root, T.traffic);
}
function buildSkyDeco(root, S) {
  if (S.sun) {
    // synthwave-striped sun (original art) low over the sea behind the tower
    const tex = canvasTex(256, 256, (g) => {
      const gr = g.createLinearGradient(0, 0, 0, 256); gr.addColorStop(0, '#ffffff'); gr.addColorStop(1, '#ffffff');
      g.fillStyle = gr; g.beginPath(); g.arc(128, 128, 120, 0, 7); g.fill();
      g.globalCompositeOperation = 'destination-out';
      for (let i = 0; i < 6; i++) g.fillRect(0, 150 + i * 18, 256, 3 + i * 1.5);
    });
    TM.sun = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, fog: false, depthWrite: false }));
    TM.sun.scale.set(150, 150, 1); root.add(TM.sun);
    const glow = canvasTex(128, 128, (g) => { const r = g.createRadialGradient(64, 64, 4, 64, 64, 64); r.addColorStop(0, 'rgba(255,255,255,.8)'); r.addColorStop(1, 'rgba(255,255,255,0)'); g.fillStyle = r; g.fillRect(0, 0, 128, 128); });
    TM.sunGlow = new THREE.Sprite(new THREE.SpriteMaterial({ map: glow, fog: false, depthWrite: false, transparent: true, opacity: 0.6 }));
    TM.sunGlow.scale.set(520, 520, 1); root.add(TM.sunGlow);
  }
  if (S.stars > 0) {   // stars for the neon dusk
    const pts = new Float32Array(S.stars * 3), r = mulberry(5);
    for (let k = 0; k < S.stars; k++) { const a = r() * Math.PI * 2, e = 0.12 + r() * 1.2, R = 1500; pts.set([Math.cos(a) * Math.cos(e) * R, Math.sin(e) * R, Math.sin(a) * Math.cos(e) * R], k * 3); }
    const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.BufferAttribute(pts, 3));
    TM.stars = new THREE.Points(g, new THREE.PointsMaterial({ color: '#ffffff', size: 2.2, sizeAttenuation: false, transparent: true, opacity: 0, fog: false, depthWrite: false }));
    root.add(TM.stars);
  }
  if (S.clouds > 0) {   // clouds: soft flattened blobs, spread along x
    TM.cloudMat = new THREE.MeshBasicMaterial({ transparent: true, opacity: 0.55, fog: false, depthWrite: false });
    const cr = mulberry(11), step = 1100 / S.clouds;
    for (let k = 0; k < S.clouds; k++) {
      const cl = new THREE.Group(); cl.position.set(-500 + k * step + cr() * 40, 110 + cr() * 70, -500 - cr() * 300); root.add(cl);
      const im = new THREE.InstancedMesh(BOX, TM.cloudMat, 4), mx = new THREE.Matrix4();
      for (let j = 0; j < 4; j++) { mx.makeScale(30 + cr() * 30, 5 + cr() * 4, 12); mx.setPosition(j * 22 - 33, cr() * 5, 0); im.setMatrixAt(j, mx); }
      im.computeBoundingSphere(); cl.add(im);
      amb.clouds.push({ g: cl, v: 2 + cr() * 3, x0: cl.position.x });
    }
  }
}
// The sea starts at `edge_z` and runs away behind the town; the sun's glint lies on it.
function buildWater(root, Wt) {
  TM.sea = new THREE.MeshPhongMaterial({ shininess: 90, specular: '#ffffff' });
  const sea = new THREE.Mesh(new THREE.PlaneGeometry(2600, 1200), TM.sea); sea.rotation.x = -Math.PI / 2; sea.position.set(0, -0.35, Wt.edge_z - 600); root.add(sea);
  TM.glintMat = new THREE.MeshBasicMaterial({ transparent: true, opacity: 0.25, blending: THREE.AdditiveBlending, depthWrite: false, fog: false });
  TM.glint = new THREE.Mesh(new THREE.PlaneGeometry(26, 800), TM.glintMat); TM.glint.rotation.x = -Math.PI / 2; TM.glint.position.set(0, -0.2, Wt.edge_z - 420); root.add(TM.glint);
}
// What a town part is drawn with. `lamp` and `windows` are the effects of the world file; a plain colour that is the golden palette's own
// leaf or trunk follows the palette through the day (that is what the palms did when they were code).
function townMat(p, k) {
  if (p.fx === 'lamp') {
    let m = TM.lamps.find((x) => x.userData.color === p.color && x.userData.glow === p.glow);
    if (!m) { m = new THREE.MeshLambertMaterial({ color: p.color, emissive: p.color, emissiveIntensity: p.glow }); m.userData = { color: p.color, glow: p.glow }; TM.lamps.push(m); }
    return m;
  }
  if (p.fx === 'windows') {
    const r = mulberry(99 + k);
    const tex = canvasTex(64, 128, (cg) => { cg.fillStyle = '#000'; cg.fillRect(0, 0, 64, 128); for (let yy = 4; yy < 124; yy += 8) for (let xx = 4; xx < 60; xx += 8) { const q = r(); cg.fillStyle = q < 0.4 ? '#ffd76a' : q < 0.55 ? '#ff7ab8' : '#000'; cg.fillRect(xx, yy, 5, 5); } });
    tex.magFilter = THREE.NearestFilter;
    const m = new THREE.MeshLambertMaterial({ color: p.color, emissive: '#ffffff', emissiveMap: tex, emissiveIntensity: 0.1 });
    TM.wins.push(m); return m;
  }
  if (p.glow > 0 || p.opacity < 1) {
    const o = {};
    if (p.glow > 0) { o.emissive = p.color; o.emissiveIntensity = p.glow; }
    if (p.opacity < 1) { o.transparent = true; o.opacity = p.opacity; }
    return mat(p.color, o);
  }
  const c = String(p.color).toLowerCase(), g = PALS && PALS.golden;
  if (g && c === String(g.leaf).toLowerCase()) return TM.leaf || (TM.leaf = new THREE.MeshLambertMaterial({ color: p.color }));
  if (g && c === String(g.trunk).toLowerCase()) return TM.trunk || (TM.trunk = new THREE.MeshLambertMaterial({ color: p.color }));
  return p.color;
}
// The town's objects (the floor's own format, in town coordinates) into two batches: tall slender ones (palms) cast shadows, the rest do not;
// text parts (signs) go to drawTexts.
// An object that cannot be drawn (a type this browser does not know, a model or a fixture, a part that throws) is skipped, never thrown.
function drawTownObjects(parent, objects, typeOf) {
  const TB = new Batch(), TC = new Batch(), texts = []; let drawn = 0, skipped = 0;
  (objects || []).forEach((o, k) => {
    try {
      const type = o && 'type' in o ? typeOf(o.type) : null;
      if (!o || ('type' in o && (!type || type.model || type.fixture))) { skipped++; return; }
      const prims = expandObject(o, type);
      const bb = objectBBox(prims);
      if (!bb) { skipped++; return; }
      const B = (bb[1][1] >= 8 && Math.max(bb[1][0] - bb[0][0], bb[1][2] - bb[0][2]) <= 12) ? TC : TB;
      for (const p of prims) if (p.p === 'text') texts.push(p); else B.add(p.size[0], p.size[1], p.size[2], townMat(p, k), p.at[0], p.at[1], p.at[2], rad(p.rot[1]), rad(p.rot[0]), rad(p.rot[2]), p.p, rad(p.yaw));
      drawn++;
    } catch (e) { skipped++; }
  });
  TB.build(parent); TC.build(parent, { cast: true });
  if (texts.length) drawTexts({ texts, y0: 0, group: parent });   // signs: the same lettering as a floor's
  return { drawn, skipped, texts: texts.length };
}
// Cars on the lanes of the world file, from the world's clock (ambient.js wrapAt), spaced along x and dealt to the lanes in turn.
function buildTraffic(root, T) {
  const r = mulberry(99), n = T.lanes.length, [lo, hi] = T.speed;
  for (let k = 0; k < T.cars; k++) {
    const lane = T.lanes[(k + n - 1) % n], dir = lane.dir > 0 ? 1 : -1;
    const c = glossyCar(T.colors[k % T.colors.length], root);
    c.position.set(-300 + ((k * 70 + 40) % 600), 0.15, lane.z); c.rotation.y = dir * Math.PI / 2;
    amb.cars.push({ g: c, v: dir * (lo + r() * (hi - lo)), x0: c.position.x });
  }
}

// The ground plates [w, h, d, x, yb, z] of the town (top at y = 0). A building whose lobby is at street level has its slab top at y = 0
// too: left under the plates, the two coplanar faces z-fight (stripes across the lobby floor). So every building, the first included, cuts
// its own hole out of the plates: its footprint, plus the pit and front margin when it has a basement, and a footing under a street-level lobby slab (0.1 below it, so the two never share a plane).
// How far the pit and its bridge reach in front of a basement building: 7, cut short where another building's footprint starts in front of it
// (its lobby slab top is at y = 0 too, so a bridge over it would share a plane with it).
function pitDepth(B) {
  let gap = 7;
  for (const O of BLD) {
    if (O === B || O.o.x - O.hx >= B.o.x + B.hx + 0.6 || O.o.x + O.hx <= B.o.x - B.hx - 0.6) continue;
    const g = O.o.z - O.hz - (B.o.z + B.hz);
    if (g >= 0 && g < gap) gap = g;
  }
  return gap;
}
// The z where an agent crosses from the street to the bridge: the door line, but never inside the pit.
function outZ(B) { return -B.levelY(0) > 0 ? Math.max(B.doorZ, B.hz + pitDepth(B) + 0.6) : B.doorZ; }
function groundHole(B) {
  const d = -B.levelY(0), hx = B.hx + (d > 0 ? 0.6 : 0), z0 = -B.hz - (d > 0 ? 0.6 : 0), z1 = B.hz + (d > 0 ? pitDepth(B) : 0);
  return { x0: B.org.x - hx, x1: B.org.x + hx, z0: B.org.z + z0, z1: B.org.z + z1, footing: d <= 0 };
}
// The plates before any building cuts its hole. With a basement under the first building the town keeps the sunken strip behind it
// and four plates around its pit (the shape the scene always had, now taken from the first building's own footprint); without one
// the ground is a single plate and the first building is cut like every other (footprint hole plus footing).
function townPlates() {
  const S = 640, B0 = BLD[0];
  // The ground's back edge follows the shoreline: it runs SHORE_RUN past the water's edge_z (the sand and paving; the seed's -100 gives the -290 it always had).
  const SHORE_RUN = 190, zb = TOWN && TOWN.water ? TOWN.water.edge_z - SHORE_RUN : 30 - S / 2;
  if (-B0.levelY(0) <= 0) { const z0 = zb - 30; return [[S, 1, S / 2 - z0, 0, -1, (S / 2 + z0) / 2]]; }
  const hx = B0.hx + 0.6, hzB = -B0.hz - 0.6, hzF = B0.hz + pitDepth(B0);
  return [
    [S, 1, hzB - 30 - zb, 0, -1, (zb + hzB - 30) / 2],                              // back (to the beach)
    [S, 1, S / 2 - hzF, 0, -1, (S / 2 + hzF) / 2],                                   // front
    [S / 2 - hx, 1, hzF - hzB + 60, -(S / 2 + hx) / 2, -1, (hzF + hzB - 60) / 2],   // left
    [S / 2 - hx, 1, hzF - hzB + 60, (S / 2 + hx) / 2, -1, (hzF + hzB - 60) / 2],    // right
    [2 * hx, 0.3, 60, 0, -1, hzB - 30],
  ];
}
function groundPlates(parent, holes) {
  let plates = townPlates();
  for (const hole of holes) plates = carvePlates(plates, hole);
  const B = new Batch();
  for (const [w, h, d, x, yb, z] of plates) B.add(w, h, d, TM.ground, x, yb, z);
  for (const hole of holes) if (hole.footing) B.add(hole.x1 - hole.x0, 0.5, hole.z1 - hole.z0, TM.ground, (hole.x0 + hole.x1) / 2, -1, (hole.z0 + hole.z1) / 2);
  B.build(parent);
}
function glossyCar(color, g) {
  const c = new THREE.Group(); g.add(c);
  const paint = new THREE.MeshPhongMaterial({ color, shininess: 140, specular: '#ffffff' });
  W.carGlass = W.carGlass || new THREE.MeshPhongMaterial({ color: '#1e1440', shininess: 160, specular: '#ffffff' });
  const B = new Batch();
  B.add(2.2, 0.8, 4.6, paint, 0, 0.35, 0); B.add(1.9, 0.6, 2.2, paint, 0, 1.15, -0.3);
  B.add(1.95, 0.45, 2.0, W.carGlass, 0, 1.2, -0.3);
  B.add(2.25, 0.08, 4.0, '#ffffff', 0, 1.13, 0);                                   // chrome belt line
  for (const [a, b] of [[-1.05, 1.5], [1.05, 1.5], [-1.05, -1.5], [1.05, -1.5]]) B.add(0.4, 0.7, 0.7, '#141020', a, 0, b);
  const head = W.carHead || (W.carHead = new THREE.MeshLambertMaterial({ color: '#fff3b0', emissive: '#fff3b0', emissiveIntensity: 0.3 }));
  B.add(0.5, 0.25, 0.1, head, -0.7, 0.75, 2.32); B.add(0.5, 0.25, 0.1, head, 0.7, 0.75, 2.32);
  const tail = mat('#ff3355', { emissive: '#ff3355', emissiveIntensity: 0.6 }); B.add(0.5, 0.2, 0.1, tail, -0.7, 0.75, -2.32); B.add(0.5, 0.2, 0.1, tail, 0.7, 0.75, -2.32);
  B.build(c, { cast: true });
  c.userData.head = head; return c;
}
// ---- the tower, drawn from the world file (MODEL). Everything of it hangs under W.towerRoot, so a new version is
// "dispose the root, build again": nothing of the old tower stays on the GPU, and nothing outside it is touched.
const rad = (d) => (d * Math.PI) / 180;
function waterMat(p) {
  const k = p.color + '|' + p.opacity;
  if (!W.waters) W.waters = new Map();
  if (!W.waters.has(k)) W.waters.set(k, new THREE.MeshPhongMaterial({ color: p.color, emissive: '#1b6fa8', emissiveIntensity: 0.35, shininess: 120, specular: '#ffffff', transparent: true, opacity: p.opacity }));
  return W.waters.get(k);
}
// What a primitive is drawn with: a plain colour (merged), a named effect, or a cached special material.
function partMat(p, rt) {
  if (p.fx === 'screen') return rt.scrMat;
  if (p.fx === 'water') return waterMat(p);
  if (p.glow > 0 || p.opacity < 1) {
    const o = {};
    if (p.glow > 0) { o.emissive = p.color; o.emissiveIntensity = p.glow; }
    if (p.opacity < 1) { o.transparent = true; o.opacity = p.opacity; }
    return mat(p.color, o);
  }
  return p.color;
}
// A floor shows exactly its objects: each one's primitives go to the shared batch, the screens to the floor's own (their glow follows its activity).
function drawFloor(rt, T, D, fm) {
  const y0 = rt.y0;
  for (const { prims, type } of fm.objects) for (const p of prims) {
    if (type && type.model) continue;          // a model asset is drawn by drawModels (its parts are only the stand-in)
    if (p.p === 'text') { rt.texts.push(p); continue; }
    const m = partMat(p, rt);
    (m === rt.scrMat ? D : T).add(p.size[0], p.size[1], p.size[2], m, p.at[0], y0 + p.at[1], p.at[2], rad(p.rot[1]), rad(p.rot[0]), rad(p.rot[2]), p.p, rad(p.yaw));
  }
}
function drawTexts(rt) {
  const cache = new Map(), q = new THREE.Quaternion(), qy = new THREE.Quaternion(), e = new THREE.Euler();
  for (const p of rt.texts) {
    const k = p.text + '|' + p.color; let m = cache.get(k);
    if (!m) {
      const size = clamp(Math.floor(660 / Math.max(6, p.text.length)), 24, 72);
      m = new THREE.MeshBasicMaterial({ map: neonTex(p.text, '#ffffff', p.color, { w: 512, h: 128, size }), transparent: true, depthWrite: false }); cache.set(k, m);
    }
    const me = new THREE.Mesh(W.unitPlane, m);
    me.scale.set(p.size[0], p.size[1], 1); me.position.set(p.at[0], rt.y0 + p.at[1] + p.size[1] / 2, p.at[2]);
    e.set(rad(p.rot[0]), rad(p.rot[1]), rad(p.rot[2])); q.setFromEuler(e); qy.setFromAxisAngle(new THREE.Vector3(0, 1, 0), rad(p.yaw)); me.quaternion.copy(q.premultiply(qy));
    me.renderOrder = 2; rt.group.add(me);
  }
}
// glTF models of the asset library: one holder per object on the floor's own group, so a sliced-away floor hides them too.
function drawModels(rt, fm) {
  for (const { o, type } of fm.objects) {
    if (!type || !type.model || typeof o.type !== 'string' || !o.type.startsWith('@asset/')) continue;
    (W.models || (W.models = createModelLayer(THREE))).attach(rt.group, { aid: o.type.slice(7), ref: type.model, o, y0: rt.y0, rev: PREVIEW && !PREVIEW.failed ? PREVIEW.rev : null });
  }
}
// The credit line of every model that is drawn (the licences ask for it): one quiet line, bottom left.
function showCredits(structure) {
  const el = document.getElementById('credits');
  if (!el) return;
  const lines = creditLines(structure);
  el.textContent = lines.length ? 'Models: ' + lines.join(' · ') : '';
  el.hidden = !lines.length;
}
// Fixtures: things the file names but a part list cannot draw. The server racks blink, the garage cars are glossy models; the DJ booth is dj.js's.
function drawFixtures(rt, fm) {
  const racks = fm.objects.filter((x) => x.type && x.type.fixture === 'server_rack');
  if (racks.length) {
    const n = racks.length * 6, im = new THREE.InstancedMesh(BOX, new THREE.MeshBasicMaterial({ color: '#ffffff' }), n), mx = new THREE.Matrix4(), state = []; let k = 0;
    for (const { o } of racks) for (let j = 0; j < 6; j++) {
      mx.makeScale(1.4, 0.1, 0.05); mx.setPosition(o.x, rt.y0 + (o.y || 0) + 0.5 + j * 0.5, o.z + 0.85); im.setMatrixAt(k, mx); im.setColorAt(k, new THREE.Color('#3ddc84'));
      state.push({ key: `${o.x},${o.y || 0},${o.z}:${j}`, j, cyan: j % 4 === 0 }); k++;
    }
    im.count = k; rt.group.add(im); amb.leds.push({ im, state });
  }
  for (const { o, type } of fm.objects) {
    if (!type || type.fixture !== 'glossy_car') continue;
    const car = glossyCar((o.props && o.props.paint) || (type.params && type.params.paint) || '#ff4fa3', rt.group);
    car.position.set(o.x, rt.y0 + (o.y || 0), o.z); car.rotation.y = rad(o.rot || 0); if (o.scale) car.scale.setScalar(o.scale);
  }
  const boards = fm.objects.filter((x) => x.type && x.type.fixture === 'ops_board' && x.o.props);
  const watchers = fm.objects.filter((x) => x.type && x.type.fixture === 'ops_watcher' && x.o.props);
  if (boards.length || watchers.length) mountOpsBoards(boards, watchers, rt);
}
// Platform Ops boards (ops.js): loaded on first use; a module that fails to load leaves every other thing drawn. disposeTower releases them.
// The boards of one wall are sized and laid out together (planWall) from the floor height and the room the wall leaves clear of the lift
// shaft and the corner pillars; the rectangle they cover is kept on the floor (`rt.opsRect`) for the arrival camera (arriveOnFloor).
let OPS_MOUNTS = [], OPS_GEN = 0, OPS_MOD = null, ARRIVE = null, OPS_AT = null;
function opsWalls(boards, rt) {
  const { hx, hz, lift } = rt.wall, walls = new Map();
  for (const b of boards) {
    const rot = (((b.o.rot || 0) % 360) + 360) % 360, onX = rot === 0 || rot === 180, depth = onX ? b.o.z : b.o.x, k = `${rot}|${depth}`;
    if (!walls.has(k)) walls.set(k, { rot, onX, depth, items: [], lo: (onX ? -hx : -hz) + 1.2, hi: (onX ? hx : hz) - 1.2 });
    walls.get(k).items.push(b);
  }
  for (const w of walls.values()) if (w.onX && Number.isFinite(lift)) { if (lift <= 0) w.lo = Math.max(w.lo, lift + 3.2); else w.hi = Math.min(w.hi, lift - 3.2); }   // the 5-wide shaft
  return [...walls.values()];
}
function mountOpsBoards(boards, watchers, rt) {
  const gen = OPS_GEN; rt.opsPending = !!boards.length;
  import('./ops.js').then((m) => {
    if (gen !== OPS_GEN) return;   // the tower was rebuilt while the module loaded
    OPS_MOD = m; const lite = () => RENDER.lite, atOf = (o) => ({ x: o.x, y: rt.y0 + (o.y || 0), z: o.z, rot: o.rot || 0 });
    const rects = [];
    for (const w of opsWalls(boards, rt).sort((a, b) => b.items.length - a.items.length)) {
      const plan = m.planWall({ h: rt.h, lo: w.lo, hi: w.hi, xs: w.items.map((b) => (w.onX ? b.o.x : b.o.z)), frame: (ww, wh) => opsView({ w: ww, h: wh }).free });
      w.items.forEach(({ o }, i) => {
        const at = atOf(o), p = plan[i]; if (w.onX) at.x = p.u; else at.z = p.u;
        OPS_MOUNTS.push(m.mount({ THREE, group: rt.group, board: o.props.board, at, h: rt.h, lite, size: p, camera }));
        rects.push({ x: at.x, y: at.y + p.cy, z: at.z, w: p.w, h: p.h, rot: w.rot, onX: w.onX });
      });
    }
    // the camera frames the wall that carries the most boards (the first when equal), every board of it whole
    const main = rects.length ? rects.filter((r) => r.rot === rects[0].rot && Math.abs((r.onX ? r.z : r.x) - (rects[0].onX ? rects[0].z : rects[0].x)) < 0.01) : [];
    if (main.length) {
      const lo = (r) => (r.onX ? r.x : r.z) - r.w / 2, hi = (r) => (r.onX ? r.x : r.z) + r.w / 2, a = Math.min(...main.map(lo)), b = Math.max(...main.map(hi));
      const y0 = Math.min(...main.map((r) => r.y - r.h / 2)), y1 = Math.max(...main.map((r) => r.y + r.h / 2)), r0 = main[0];
      rt.opsRect = { x: r0.onX ? (a + b) / 2 : r0.x, y: (y0 + y1) / 2, z: r0.onX ? r0.z : (a + b) / 2, w: b - a, h: y1 - y0, rot: r0.rot };
    }
    rt.opsPending = false;
    if (ARRIVE && ARRIVE.rt === rt) { const A = ARRIVE; ARRIVE = null; if (rt.opsRect && lastUserRt === A.since) opsFly(A.B, rt); }
    // scenery figures: built with makeChar, never an agent (no roster, seat, count, label or pick target)
    watchers.forEach(({ o }, index) => OPS_MOUNTS.push(m.mountWatcher({ THREE, group: rt.group, board: o.props.board, at: atOf(o), makeChar, index, lite, look: (i) => ({ ...lookOf('visitor'), shirt: SHIRTS[i % SHIRTS.length] }) })));
  }).catch((e) => { rt.opsPending = false; console.warn('ops boards unavailable', e && e.message); });
}
// The camera pose that frames a floor's wall of boards (floor `rt` of building `B`, in the town's space), inside the part of the screen no HUD block covers.
function opsPose(B, rt) { const p = OPS_MOD.focusPose(rt.opsRect, camera.fov, camera.aspect, opsView(rt.opsRect)); return { ...p, t: new THREE.Vector3(p.t.x + B.org.x, p.t.y, p.t.z + B.org.z) }; }
// Fly to the ops wall and remember where, so a later resize can tell whether the camera is still the arrival's (see onResize).
function opsFly(B, rt) { const g = opsPose(B, rt); flyTo(g); OPS_AT = { B, rt, goal: g, fly }; }
// True while the camera is still at (or flying to) the pose the arrival set: any pan, orbit, zoom or key since then moves it away.
function opsUntouched(A) { const c = fly === A.fly && fly ? fly : cam; return OPS_MOD.poseUntouched({ t: c.t, yaw: c.yaw, pitch: c.pitch, dist: c.dist }, A.goal); }
// The canvas and what is free on it, measured now from the visible HUD blocks (the right agent list, the floor rail, the minimap, the dock and the rest).
const OPS_HUD = ['#floors', '#minimapWrap', '#campad', '#dock', '#brand', '#phones', '#ticker', '#drawer'];
function opsView(fit) {
  const w = innerWidth, h = innerHeight, seen = (e) => { const c = getComputedStyle(e); return c.display !== 'none' && c.visibility !== 'hidden'; };
  const box = (r) => ({ l: r.left, t: r.top, r: r.right, b: r.bottom }), blocks = [];
  for (const q of OPS_HUD) { const e = document.querySelector(q); if (e && seen(e)) blocks.push(box(e.getBoundingClientRect())); }
  const kids = [...document.querySelectorAll('#hudTR > *')].filter(seen).map((e) => e.getBoundingClientRect()).filter((r) => r.width > 0 && r.height > 0);
  if (kids.length) blocks.push({ l: Math.min(...kids.map((r) => r.left)), t: Math.min(...kids.map((r) => r.top)), r: Math.max(...kids.map((r) => r.right)), b: Math.max(...kids.map((r) => r.bottom)) });
  return { w, h, free: OPS_MOD.freeRect(w, h, blocks, fit) };
}
// Arrival on a floor: when it carries ops boards the camera settles facing their wall, the whole wall in frame; anything else gets `pose` as before.
// Boards still loading (the module is imported on first use) take the camera there as soon as they are placed, unless the user has moved it by then.
function arriveOnFloor(B, k, pose) {
  const rt = B.lv && B.lv[k]; ARRIVE = null; OPS_AT = null;
  if (rt && rt.opsRect && OPS_MOD) { opsFly(B, rt); return; }
  flyTo(pose);
  if (rt && rt.opsPending) ARRIVE = { rt, B, since: lastUserRt };   // navigate() just stamped lastUserRt: any later takeCamera() moves it on
}
// Materials every building shares; the palette animates them. Made once.
function ensureShared() {
  if (W.wallMat) return;
  W.wallMat = new THREE.MeshLambertMaterial({ color: '#ffc2d6' });
  W.neonPink = new THREE.MeshLambertMaterial({ color: '#ff4fa3', emissive: '#ff4fa3', emissiveIntensity: 0.4 });
  W.neonTeal = new THREE.MeshLambertMaterial({ color: '#2ee6d6', emissive: '#2ee6d6', emissiveIntensity: 0.4 });
  // side walls (x edges) are glass: translucent, lightly tinted, never written to the depth buffer so the avatars behind
  // them are not occluded; renderOrder keeps the panes drawn after every opaque mesh and the other transparents
  W.sideGlass = new THREE.MeshLambertMaterial({ color: '#bfe6ff', emissive: '#6fb8e8', emissiveIntensity: 0.12, transparent: true, opacity: 0.2, depthWrite: false });
  W.unitPlane = new THREE.PlaneGeometry(1, 1);
}
function buildPit(B, parent) {
  const d = -B.levelY(0), hx = B.hx + 0.6, hz = B.hz, hzF = hz + pitDepth(B), P = new Batch();
  if (d > 0) {
    P.add(2 * hx, 0.3, hzF - hz, '#4a3050', 0, -d - 0.65, (hzF + hz) / 2);                              // pit floor
    P.add(2 * hx, d, 0.3, '#6a4a6a', 0, -d - 0.35, hzF);                                                 // pit front wall
    for (const s of [-1, 1]) P.add(0.3, d, hzF - hz, '#6a4a6a', s * hx, -d - 0.35, (hzF + hz) / 2);
    P.add(7, 0.4, hzF - hz, '#f4e6d4', 0, -0.4, (hzF + hz) / 2);   // the entrance bridge over the pit
    for (const s of [-1, 1]) P.add(0.2, 0.9, hzF - hz, '#ff4fa3', s * 3.4, 0, (hzF + hz) / 2);
  }
  P.build(parent);
}
// One building: its floors (slab, shell, lifts doors, objects, texts, fixtures), the sign (band or lobby plane), the ghost of its sliced-away
// floors, its lift shafts and its room heat slabs. Everything comes from `B` (BLD: the footprint, the lifts / rooms / street / shell blocks
// of the world file and the stack), so the first building and every other one are the same code.
function drawBuilding(B) {
  const root = new THREE.Group(); root.position.set(B.org.x, 0, B.org.z); W.towerRoot.add(root);
  const hx = B.hx, hz = B.hz, BW2 = 2 * hx, BD2 = 2 * hz;
  const dark = mat('#231d36');
  // The shell's look comes from this building's `shell` block of the world file. The default colours keep the shared palette-driven
  // materials (mesh-identical to before); any other colour is this building's own material, released with the tower on a redraw.
  const SH0 = B.shell, open = SH0.style === 'open', C = SH0.colors, DC = SHELL_DEFAULTS.colors;
  const neonOf = (c, shared) => { if (c === shared.color) return shared.m; const m = new THREE.MeshLambertMaterial({ color: c, emissive: c, emissiveIntensity: 0.4 }); (W.neonOwn || (W.neonOwn = [])).push(m); return m; };
  const wallM = C.wall === DC.wall ? W.wallMat : mat(C.wall), finM = mat(C.fin);
  const pinkM = neonOf(C.trim[0], { color: DC.trim[0], m: W.neonPink }), tealM = neonOf(C.trim[1], { color: DC.trim[1], m: W.neonTeal });
  const glassM = C.glass === DC.glass ? W.sideGlass : new THREE.MeshLambertMaterial({ color: C.glass, emissive: C.glass, emissiveIntensity: 0.12, transparent: true, opacity: 0.2, depthWrite: false });
  const T = new Batch(), GT = new Batch();   // the whole building's static solids: one mesh per material and shape, sliced by `count`
  const lv = B.ix ? [] : LV; B.lv = lv;
  const rec = { id: B.id, ix: B.ix, root, groups: [], cross: [], top: B.top, slice: B.top, sliceN: -1, o: B.o, ys: B.levels.map((L) => B.levelY(L.i)), band: null, ghost: null };
  B.rec = rec;
  for (const L of B.levels) {
    const i = L.i, y0 = B.levelY(i), h = L.h, fm = L.f, g = new THREE.Group(); g.userData.lvl = i; root.add(g); rec.groups.push(g);
    const base = new THREE.Color(L.floor);
    const rt = {
      L, i, y0, h, group: g, base, wall: { hx, hz, lift: B.carX }, light: 0.5, flash: 0, desks: fm.seats.map((d) => ({ x: d.x, z: d.z })), spots: fm.spots.map((d) => ({ x: d.x, z: d.z })), texts: [],
      floorMat: new THREE.MeshLambertMaterial({ color: base.clone() }),
      winMat: new THREE.MeshLambertMaterial({ color: '#2a1840', emissive: '#9ad8ff', emissiveIntensity: 0.4 }),
      scrMat: new THREE.MeshLambertMaterial({ color: '#0f172a', emissive: '#60a5fa', emissiveIntensity: 0.4 }),
    };
    lv.push(rt);
    const D = new Batch();   // what moves with this floor's own activity: slab colour, window glow, screen glow
    const sy = y0 - 0.4, st = 0.4;
    D.add(BW2, st, BD2, rt.floorMat, 0, sy, 0);
    T.add(BW2 + 0.4, 0.18, 0.2, i % 2 ? tealM : pinkM, 0, sy + 0.05, hz + 0.1);          // neon trim on the slab edge
    T.add(BW2 + 0.4, 0.12, 0.2, i % 2 ? pinkM : tealM, 0, sy + 0.3, hz + 0.1);
    if (open) {
      // open style: slabs, columns and the floor's contents only; no facade, glass, fins or parapet
      for (const s of [-1, 1]) T.add(1.0, h, 1.0, finM, s * (hx - 0.2), y0, hz - 0.2);
    } else if (L.kind !== 'roof') {
      if (L.kind === 'basement') { T.add(BW2, h, 0.5, L.wall, 0, y0, -hz + 0.25); for (const s of [-1, 1]) { T.add(0.5, 1.0, BD2, L.wall, s * (hx - 0.25), y0, 0); T.add(0.5, 0.8, BD2, L.wall, s * (hx - 0.25), y0 + h - 0.8, 0); } }
      else {
        // pink art-deco shell: back + side walls with ribbon windows and white fins
        T.add(BW2, 1.0, 0.5, wallM, 0, y0, -hz + 0.25); T.add(BW2, 0.8, 0.5, wallM, 0, y0 + h - 0.8, -hz + 0.25);
        for (const s of [-1, 1]) { T.add(0.5, 1.0, BD2, wallM, s * (hx - 0.25), y0, 0); T.add(0.5, 0.8, BD2, wallM, s * (hx - 0.25), y0 + h - 0.8, 0); }
        for (let x = -hx + 1.6; x < hx - 1; x += 3.3) { D.add(2.6, h - 1.8, 0.4, rt.winMat, x + 1.3, y0 + 1, -hz + 0.25); T.add(0.7, h - 1.8, 0.7, finM, x - 0.05, y0 + 1, -hz + 0.1); }
        for (const s of [-1, 1]) for (let z = -hz + 1.6; z < hz - 1; z += 3.3) T.add(0.7, h - 1.8, 0.7, finM, s * (hx - 0.1), y0 + 1, z - 0.05);   // fins stay as the glass mullions
        T.add(BW2 - 1, h - 1.9, 0.1, L.wall, 0, y0 + 1, -hz + 0.55);                                  // inner back wall colour
      }
      for (const s of [-1, 1]) T.add(1.0, h, 1.0, finM, s * (hx - 0.2), y0, hz - 0.2);                       // front corner pillars
      for (const s of [-1, 1]) GT.add(0.12, h - 1.8, BD2 - 1.5, glassM, s * (hx - 0.25), y0 + 1, (-hz + 0.5 + hz - 0.7) / 2);   // one glass pane per side wall, between the pink frame strips
    } else {
      T.add(BW2, 1.3, 0.5, wallM, 0, y0, -hz + 0.25); T.add(BW2, 0.7, 0.5, wallM, 0, y0, hz - 0.25);
      for (const s of [-1, 1]) T.add(0.5, 1.3, BD2, wallM, s * (hx - 0.25), y0, 0);
      T.add(BW2 + 0.6, 0.15, 0.2, pinkM, 0, y0 + 0.75, hz);
    }
    // elevator doors
    for (const zc of B.carsZ) { T.add(0.4, 3.8, 0.5, dark, B.carX + 2.6, y0, zc - 2.25); T.add(0.4, 3.8, 0.5, dark, B.carX + 2.6, y0, zc + 2.25); T.add(0.4, 0.5, 5, dark, B.carX + 2.6, y0 + 3.8, zc); T.add(0.3, 0.12, 3.6, '#ffd166', B.carX + 3.1, y0 + 0.01, zc); }
    drawFloor(rt, T, D, fm);
    T.mark(); GT.mark();
    for (const m of D.build(g)) m.castShadow = m.material === rt.floorMat;   // only the slab casts: without it the sun passes through every ceiling and agents shadow the floor below
    drawTexts(rt); drawFixtures(rt, fm); drawModels(rt, fm);
    // floor code painted on the side of the slab
    if (SH0.floor_signs) {
      const sign = plane(6.2, 1.0, neonTex(`${L.code} · ${L.name.toUpperCase()}`, '#ffffff', i % 2 ? C.trim[1] : C.trim[0], { w: 1024, h: 160, size: 70, bg: 'rgba(20,10,40,.85)' }), g, hx + 3.3, y0 + Math.min(3.8, h - 1), hz - 0.6);
      sign.userData.lvl = i;
    }
    // room heat: one translucent slab per room, shown by the heat map and the far zoom
    rt.heatSlabs = B.rooms.map((R) => {
      const m = new THREE.Mesh(BOX, new THREE.MeshBasicMaterial({ color: '#2ee6d6', transparent: true, opacity: 0.3, depthWrite: false }));
      m.scale.set(R.x1 - R.x0 - 0.4, h - 0.7, BD2 - 2); m.position.set((R.x0 + R.x1) / 2, y0 + (h - 0.7) / 2 + 0.05, 0); m.visible = false; m.renderOrder = 3; root.add(m); return m;
    });
  }
  rec.cross = [...T.build(root)];
  for (const m of GT.build(root)) { m.renderOrder = 2; m.castShadow = false; m.receiveShadow = false; rec.cross.push(m); }
  const text = ((B.area && !B.shell.sign ? `${B.area} · ` : '') + (B.shell.sign || B.name || B.id)).toUpperCase();   // a building of a workspace area carries the area's name
  if (B.shell.band && !open) {
    // sign band: a walls-only block under the rooftop slab. The name goes on its four faces, so nothing stands on the roof
    // in front of the booth, the decks or the agents, from any camera. Not a level: no LV entry, no floor code, no agents.
    const band = new THREE.Group(); root.add(band); rec.band = band;
    const bh = B.bandY1 - B.bandY0, bm = wallM, SH = 3.7, SW = 21;
    blk(BW2, bh, 0.5, bm, 0, B.bandY0, hz - 0.25, band); blk(BW2, bh, 0.5, bm, 0, B.bandY0, -hz + 0.25, band);
    for (const s of [-1, 1]) blk(0.5, bh, BD2 - 1, bm, s * (hx - 0.25), B.bandY0, 0, band);
    let signMat;
    if (B.ix) signMat = new THREE.MeshBasicMaterial({ map: neonTex(text, '#ffe8f3', '#ff2f92', { w: 1024, h: 180, size: 120 }), transparent: true, depthWrite: false });
    else {   // the first building's sign follows the tower name setting (applyTowerName): one material, kept across redraws
      if (!W.signMat) W.signMat = new THREE.MeshBasicMaterial({ map: neonTex(text, '#ffe8f3', '#ff2f92', { w: 1024, h: 180, size: 120 }), transparent: true, depthWrite: false });
      signMat = W.signMat;
    }
    const cy = B.bandY0 + bh / 2;
    for (const [ry, x, z, w] of [[0, 0, hz, SW], [Math.PI, 0, -hz, SW], [Math.PI / 2, hx, 0, SW], [-Math.PI / 2, -hx, 0, SW]]) {
      const o = new THREE.Group(); o.position.set(x, cy, z); o.rotation.y = ry; band.add(o);
      blk(w + 0.5, SH + 0.6, 0.3, '#140a28', 0, -(SH + 0.6) / 2, 0.15, o);
      const sm = new THREE.Mesh(new THREE.PlaneGeometry(w, SH), signMat); sm.position.set(0, 0, 0.35); o.add(sm);
    }
  } else if (!B.shell.band) {
    const lob = B.levels[B.lobby], ly = B.levelY(B.lobby) + lob.h;
    plane(Math.min(BW2 - 4, 22), 2.4, neonTex(text, '#ffe8f3', '#ff2f92', { w: 1024, h: 180, size: 110 }), root, 0, ly + 1.4, hz + 0.6);
  }
  // ghost silhouette for sliced-away floors
  const gm = new THREE.Mesh(BOX, new THREE.MeshBasicMaterial({ color: '#ffd1e3', transparent: true, opacity: 0.07, depthWrite: false }));
  const ge = new THREE.LineSegments(new THREE.EdgesGeometry(BOX), new THREE.LineBasicMaterial({ color: '#ff9fd0', transparent: true, opacity: 0.5 }));
  rec.ghost = new THREE.Group(); rec.ghost.add(gm, ge); root.add(rec.ghost);
  buildElevators(B, root);
  buildPit(B, root);   // the ground's cutout: the scene's own for the first building, this building's own (groundHole) for the others
  if (B.ix) XB.push(rec);
}

// One building's lift pair: glass shafts with pillars and two cars. `parent` is the building's own group.
function buildElevators(B, parent) {
  const yb = B.levelY(0) - 0.4, yt = B.levelY(B.top) + 3.6;
  const glass = new THREE.MeshLambertMaterial({ color: '#ffd1e3', transparent: true, opacity: 0.14, depthWrite: false });
  const PB = new Batch();
  B.carsZ.forEach((zc, k) => {
    const sh = blk(5, yt - yb, 5, glass, B.carX, yb, zc, parent); sh.renderOrder = 2;
    for (const [a, b] of [[-2.5, -2.5], [-2.5, 2.5], [2.5, -2.5], [2.5, 2.5]]) PB.add(0.3, yt - yb, 0.3, '#3a2a5a', B.carX + a, yb, zc + b);
    const g = new THREE.Group(); parent.add(g);
    const body = new THREE.MeshLambertMaterial({ color: '#f4e6d4', emissive: '#ffd166', emissiveIntensity: 0.2 });
    blk(4.2, 0.25, 4.2, body, 0, 0, 0, g); blk(4.2, 0.25, 4.2, body, 0, 3.6, 0, g);
    blk(0.2, 3.6, 4.2, body, -2.0, 0, 0, g); blk(4.2, 3.6, 0.2, body, 0, 0, -2.0, g); blk(4.2, 3.6, 0.2, body, 0, 0, 2.0, g);
    blk(1.2, 0.2, 1.2, mat('#fffbe6', { emissive: '#fff1a8', emissiveIntensity: 1 }), 0, 3.4, 0, g);
    const car = { g, body, zc, B, k, y: B.levelY(B.lobby), goal: null, idleT: 2 + shafts.length * 3 };
    g.position.set(B.carX, car.y, zc); shafts.push(car);
  });
  PB.build(parent);
}
// ---- the other buildings of the town (building 2 onwards). Each is drawn static, from its own model, under one group of the tower root
// at the building's place on the town ground: slabs, shell, glass, objects, text, fixtures, lifts, a name sign. Agents sit, ride and huddle
// in every building (BLD above), and every building is drawn by the same function (drawBuilding) from its own layout blocks.
let FIRST = null;        // the first building's footprint { w, d } (at the origin)
let EXTRA = [];          // [{ b: {id, name}, o: {x, z, w, d}, model }] for buildings 1.. of the structure
const XB = [];           // per drawn extra building: { id, groups: [floor group], cross: [InstancedMesh], top, slice }
function setExtra(structure) {
  showCredits(structure);
  const org = buildingOrigins(structure); FIRST = org[0] || null;
  EXTRA = (structure.buildings || []).slice(1).map((b, k) => ({ b, o: org[k + 1], model: buildModel(structure, CORE, k + 1) })).filter((e) => e.model && e.model.floors.length);
  for (const E of EXTRA) E.st = makeStack(E.model.floors.map((f) => f.h), E.model.ground, E.model.layout.shell.band ? SIGN_BAND_H : 0);
}
// Hide the floors above `n` of one extra building (the same slice the first building has): instances are in floor order.
function sliceBuilding(rec, n) {
  n = clamp(n, 0, rec.top); rec.slice = n;
  rec.groups.forEach((g, i) => { g.visible = i <= n; });
  for (const m of rec.cross) m.count = m.userData.marks ? m.userData.marks[n] : m.count;
}
// Frame a building (and one floor of it): a pose the camera flies to. `floor` is a floor id or code; none = the whole building.
function lookAt(buildingId, floor) {
  const ix = buildingId ? (MODEL && MODEL.id === buildingId ? -1 : XB.findIndex((r) => r.id === buildingId)) : -1;
  if (buildingId && ix < 0 && !(MODEL && MODEL.id === buildingId)) return false;
  if (ix < 0) { if (floor == null) { navigate(); goHome(); return true; } const k = LEVELS.findIndex((L) => L.f.id === floor || L.code === floor); if (k < 0) return false; navigate(); focusFloor(k); return true; }
  const B = BLD[ix + 1], k = floor == null ? -1 : B.levels.findIndex((L) => L.f.id === floor || L.code === floor);
  if (floor != null && k < 0) return false;
  navigate();
  lookFloor(B, k);
  return true;
}
// `?look=<building>[:<floor>]` flies the camera there once that building is drawn (a live tab draws a stored world after the first frame).
let LOOK = BROADCAST ? null : (new URLSearchParams(location.search).get('look') || '').split(/:(.*)/s).map((s) => s.trim());
if (LOOK && !LOOK[0]) LOOK = null;
function applyLook() { if (LOOK && lookAt(LOOK[0], LOOK[1] || null)) LOOK = null; }
function buildTowerScene() {
  towerBuilding = true; towerMats.clear();
  W.towerRoot = new THREE.Group(); scene.add(W.towerRoot);
  amb.leds = []; W.waters = new Map();
  buildTown(STRUCT);
  ensureShared(); for (const B of BLD) drawBuilding(B);
  groundPlates(W.towerRoot, BLD.map(groundHole));   // after the buildings: levelY is known for every one
  towerBuilding = false;
}
// Release everything the current tower owns: geometry, per-instance buffers, textures and the materials only it uses. The shared
// unit solids (BOX, GEO, W.unitPlane) and the shared materials (W.*, PLAIN, the cache outside this tower) stay.
function disposeTower() {
  const root = W.towerRoot; if (!root) return;
  OPS_GEN++; OPS_AT = null; for (const b of OPS_MOUNTS) b.dispose(); OPS_MOUNTS = [];
  const keepGeo = new Set([BOX, W.unitPlane, ...Object.values(GEO)]), geos = new Set(), mats = new Set(), shared = new Set(Object.values(W));
  root.traverse((o) => {
    if (o.isInstancedMesh) o.dispose();
    if (o.geometry && !keepGeo.has(o.geometry)) geos.add(o.geometry);
    if (o.material) for (const m of [].concat(o.material)) mats.add(m);
  });
  for (const g of geos) g.dispose();
  const cached = new Set(matCache.values());
  for (const m of mats) {
    if (m === PLAIN || shared.has(m) || (cached.has(m) && !towerMats.has(m))) continue;
    if (m.map) m.map.dispose();
    m.dispose();
  }
  for (const m of TM.wins) if (m.emissiveMap) m.emissiveMap.dispose();
  for (const m of towerMats) { matCache.forEach((v, k) => { if (v === m) matCache.delete(k); }); plainCol.delete(m); }
  towerMats.clear();
  scene.remove(root); W.towerRoot = null; resetTM();
  XB.length = 0; LV.length = 0; shafts.length = 0; amb.leds = []; W.waters = null; W.neonOwn = [];
}

// ---------------------------------------------------------------- blocky characters (story agents)
// Four bases share one joint set (the handle returned below), so poseFor/renderAgents animate every base unchanged. They differ in
// proportions only; "bot" also swaps skin and hair for metal. Accessories hang off head or torso and leave the siren slot on the
// head and the phone and cup on the right arm free (head hats hide while the sirens flash: the error state wins).
const BASE_SHAPE = { classic: [1, 1, 1], sturdy: [1.2, 0.94, 1.15], slim: [0.82, 1.07, 0.9], bot: [1.04, 1, 1.04] };
function makeChar(look) {
  const own = [];                                          // materials/geometry this character created: disposed with it, never the shared cache
  const ownMat = (m) => { own.push(m); return m; };
  const g = new THREE.Group(), rig = new THREE.Group(); g.add(rig);
  const sh0 = BASE_SHAPE[look.base] || BASE_SHAPE.classic; rig.scale.set(sh0[0], sh0[1], sh0[2]);
  // the joints; the wardrobe (wardrobe.js) dresses them, every garment is a child of the joint it covers
  const hip = (s) => { const p = new THREE.Group(); p.position.set(s * 0.21, 0.78, 0); rig.add(p); return p; };
  const legL = hip(-1), legR = hip(1);
  const shirtM = ownMat(new THREE.MeshLambertMaterial({ color: look.shirt }));
  const sh = (s) => { const p = new THREE.Group(); p.position.set(s * 0.62, 1.55, 0); rig.add(p); return p; };
  const armL = sh(-1), armR = sh(1);
  const head = new THREE.Group(); head.position.set(0, 1.63, 0); rig.add(head);
  const hat = [], crown = [], bag = [];                    // hat boxes hide while the sirens flash; hair crown boxes show only then (under a hat); the bag shows while the session waits on a human
  dressChar(look, { blk, basic: (c) => ownMat(new THREE.MeshBasicMaterial({ color: c })), shirtM, rig, head, armL, armR, legL, legR, hat, crown, bag });
  const shirt = look.shirt;
  // props
  const phone = blk(0.12, 0.34, 0.2, '#111111', 0, -1.1, 0.12, armR); blk(0.02, 0.26, 0.15, mat('#ff6ec7', { emissive: '#ff6ec7', emissiveIntensity: 0.8 }), 0.07, -1.1, 0.12, armR); phone.visible = false;
  const pgrp = phone; const pscr = armR.children[armR.children.length - 1]; pscr.visible = false;
  const cup = blk(0.22, 0.26, 0.22, '#ffffff', 0, -1.18, 0.16, armR); cup.visible = false;
  const sirenR = blk(0.18, 0.16, 0.18, ownMat(new THREE.MeshBasicMaterial({ color: '#ff3b5c' })), -0.13, 0.62, 0, head), sirenB = blk(0.18, 0.16, 0.18, ownMat(new THREE.MeshBasicMaterial({ color: '#3b6bff' })), 0.13, 0.62, 0, head);
  sirenR.visible = sirenB.visible = false;
  const ringGeo = new THREE.RingGeometry(0.8, 1.02, 28); own.push(ringGeo);
  const ring = new THREE.Mesh(ringGeo, ownMat(new THREE.MeshBasicMaterial({ color: '#ffffff', transparent: true, opacity: 0.9, side: THREE.DoubleSide, depthWrite: false })));
  ring.rotation.x = -Math.PI / 2; ring.position.y = 0.06; g.add(ring);
  const beacon = blk(0.5, 14, 0.5, ownMat(new THREE.MeshBasicMaterial({ color: shirt, transparent: true, opacity: 0.55, depthWrite: false })), 0, 2.5, 0, g); beacon.visible = false;
  const orb = blk(1.6, 1.6, 1.6, ownMat(new THREE.MeshBasicMaterial({ color: shirt })), 0, 16.5, 0, g); orb.visible = false;
  return { g, rig, legL, legR, armL, armR, head, phone: pgrp, pscr, cup, sirenR, sirenB, ring, beacon, orb, hat, crown, bag, own };
}
const charPool = new Map();
// ---- editor preview: the real character builder drawn into a small off-screen target by the scene's own renderer (no second
// WebGL context), then copied into the drawer's plain canvas whenever the draft changes. Read-back rows come out bottom-up.
let pv = null;
function renderLookPreview(look, kind, canvas, turned) {
  if (!renderer) return;
  const W = canvas.width, H = canvas.height;
  if (!pv) {
    const sc = new THREE.Scene(); sc.add(new THREE.HemisphereLight('#ffffff', '#8a7a7a', 1.7)); const dl = new THREE.DirectionalLight('#fff0dd', 1.6); dl.position.set(3, 6, 8); sc.add(dl);
    const rt = new THREE.WebGLRenderTarget(W, H); rt.texture.colorSpace = THREE.SRGBColorSpace;
    pv = { sc, rt, cam: new THREE.PerspectiveCamera(28, W / H, 0.1, 100), buf: new Uint8Array(W * H * 4), group: null };
  }
  if (pv.group) { pv.sc.remove(pv.group); for (const o of pv.group.userData.own || []) o.dispose(); pv.group = null; }
  let grp, aim;
  {
    const c = makeChar(look); c.ring.visible = false; c.g.userData.own = c.own; grp = c.g; aim = 1.3;
  }
  grp.rotation.y = 0.5 + (turned ? Math.PI : 0); pv.sc.add(grp); pv.group = grp;
  pv.cam.position.set(0, aim + 0.3, 9.5); pv.cam.lookAt(0, aim, 0);
  const prevRT = renderer.getRenderTarget(), prevClear = renderer.getClearAlpha();
  renderer.setRenderTarget(pv.rt); renderer.setClearColor('#241a3c', 1); renderer.clear(); renderer.render(pv.sc, pv.cam);
  renderer.readRenderTargetPixels(pv.rt, 0, 0, W, H, pv.buf);
  renderer.setRenderTarget(prevRT); renderer.setClearAlpha(prevClear);
  const ctx = canvas.getContext('2d'), img = ctx.createImageData(W, H);
  for (let y = 0; y < H; y++) img.data.set(pv.buf.subarray((H - 1 - y) * W * 4, (H - y) * W * 4), y * W * 4);
  ctx.putImageData(img, 0, 0);
}
// One marker follows whichever session is followed: a white chevron above the head, drawn without depth test so floors and
// neighbours cannot hide it at any zoom. It is the only selection cue that does not depend on colour.
let marker = null;
function updateMarker() {
  const a = mode === 'follow' ? agents.get(followName) : null;
  if (!a || !a.spawned || !a.rpos || agentHidden(a)) { if (marker) marker.visible = false; return; }
  if (!marker) {
    marker = new THREE.Mesh(new THREE.ConeGeometry(0.42, 0.8, 4), new THREE.MeshBasicMaterial({ color: '#ffffff', depthTest: false, transparent: true }));
    marker.rotation.x = Math.PI; marker.renderOrder = 999; scene.add(marker);
  }
  // sized with the camera distance so it stays a few pixels tall at every zoom level
  const k = clamp(camera.position.distanceTo(a.rpos) / 20, 1, 3.5); marker.visible = true; marker.scale.setScalar(k);
  marker.position.set(a.rpos.x, a.rpos.y + (lod === 'far' ? 6.4 : 4.1) * Math.max(1, k * 0.7) + Math.sin(rt * 4) * 0.15 * k, a.rpos.z);
}
function charFor(a) {
  let c = charPool.get(a.name);
  if (!c) { c = makeChar(a.lk || lookOf(a.slug)); c.g.traverse((o) => { if (o.isMesh) o.userData.agent = a.name; }); scene.add(c.g); charPool.set(a.name, c); }
  return c;
}

// ---------------------------------------------------------------- replay engine (deterministic in sim time)
let EVENTS = [], SOURCE = '';
const START = -2500;   // pre-roll: the tower starts with only ambient life
let END = 32000;
let simTime = START, evIdx = 0, playing = true, speed = 1, loop = true, liveFX = true, endHoldUntil = 0, seekTarget = 0;
const agents = new Map();
let calls = [], sched = [], logged = [];
let rt = 0;            // real seconds since boot
let shipped = 0;

function newAgent(name, slug) {
  const c = castOf(slug || name), look = lookOf(slug || name);
  return { name, slug: slug || name, lk: look, color: look.shirt, hair: look.hair, skin: look.skin, role: c.role, shades: look.shades, home: { ...c.home }, shaft: hashStr(name) % 2, b: 0,
    spawned: false, i: LOBBY, lf: LOBBY, x: -30, z: 24, ry: 0, route: [], state: 'idle', idleVar: 'phone',
    task: null, tool: null, text: '', since: 0, sinceRt: 0, bubble: null, phone: null, walkPhase: 0, inLift: false, resultRt: -99, moving: false, lastAct: -1e9, label: null, bub: null };
}
function getAgent(name, slug) { let a = agents.get(name); if (!a) { a = newAgent(name, slug); agents.set(name, a); } return a; }
function nowRt() { return liveFX ? rt : rt - (seekTarget - simTime) / 1000; }
function ensureSpawned(a) { if (a.spawned) return; a.spawned = true; a.b = a.home.b | 0; a.i = a.lf = a.home.i; a.x = a.home.x; a.z = a.home.z; rosterAdd(a); }
// route plan: optional elevator trip (walk to the shaft, ride, step out), then walk to the target spot
function planTo(a, fromI, i, x, z) {
  const r = [], B = bld(a.b | 0);
  if (fromI !== i) { const cz = B.carsZ[a.shaft]; r.push({ t: 'walk', x: B.lobbyX, z: cz }, { t: 'walk', x: B.carX, z: cz, direct: true }, { t: 'lift', i }, { t: 'walk', x: B.lobbyX, z: cz, direct: true }); }
  r.push({ t: 'walk', x, z });
  return r;
}
function goTo(a, i, x, z) { a.route = planTo(a, a.lf, i, x, z); a.seatRoute = null; }
function stepAgent(a, s) {
  a.inLift = false; a.moving = false;
  let st = a.route[0];
  if (!st) { if (a.seatRoute) { a.seatRoute = null; backToDesk(a); } return; }   // a walk that ended (or finished a lift) for a stale seat is re-aimed
  if (st.t === 'walk') {
    if (!st.r) {
      const az = bld(a.b | 0).aisleZ, far = Math.abs(a.z - az) > 2 && Math.abs(st.z - az) > 2 && Math.abs(a.x - st.x) > 2.5;
      st.r = far && !st.direct ? [{ x: a.x, z: az }, { x: st.x, z: az }, { x: st.x, z: st.z }] : [{ x: st.x, z: st.z }];
    }
    const w = st.r[0], dx = w.x - a.x, dz = w.z - a.z, d = Math.hypot(dx, dz), v = BEH.walk_speed * s;
    if (d <= v) { a.x = w.x; a.z = w.z; st.r.shift(); if (!st.r.length) a.route.shift(); }
    else { a.x += dx / d * v; a.z += dz / d * v; a.ry = Math.atan2(dx, dz); }
    a.moving = true; a.walkPhase += s * 11;
  } else {
    a.inLift = true; a.moving = false;
    const d = st.i - a.lf, v = BEH.lift_speed * s;
    if (Math.abs(d) <= v) { a.lf = st.i; a.i = st.i; a.route.shift(); a.inLift = false; } else { a.lf += Math.sign(d) * v; a.i = Math.round(a.lf); }
    a.ry = Math.PI / 2;
  }
  if (!a.route.length) a.ry = a.slot && a.state === 'idle' ? a.slot.ry : 0;
}
function setState(a, s, ev) {
  a.state = s; a.since = simTime; a.sinceRt = nowRt();
  if (s !== 'idle') releaseSlot(a);
  if (ev) { if (ev.task) a.task = ev.task; if (ev.text) a.text = ev.text; }
  if (s !== 'working') a.tool = null;
}
function say(a, text, ms = 3800, kind = '') { if (text) a.bubble = { text, until: simTime + ms, kind, at: simTime }; }
function at(t, fn) { sched.push({ at: t, fn }); sched.sort((p, q) => p.at - q.at); }
function backToDesk(a) {
  const t = seatOf(a), sr = a.seatRoute;
  if ((a.b | 0) !== (a.home.b | 0)) {   // a placement rule moved it to another building: no street between them, it appears at the new seat
    releaseSlot(a); a.b = a.home.b | 0; a.route = []; a.seatRoute = null; a.i = a.lf = a.home.i; a.x = t.x; a.z = t.z; return;
  }
  // a seat walk already under way for the other seat is re-aimed (not mid-lift); any other route is left alone
  if (a.route.length && sr && (sr.x !== t.x || sr.z !== t.z) && a.route[0].t !== 'lift' && !a.inLift) a.route = [];
  if (!a.route.length && (a.i !== a.home.i || Math.hypot(a.x - t.x, a.z - t.z) > 0.3)) { goTo(a, a.home.i, t.x, t.z); a.seatRoute = { x: t.x, z: t.z }; }
}

function applyEvent(ev) {
  const a = getAgent(ev.agent);
  if (ev.type !== 'agent_spawn') ensureSpawned(a);
  const tgt = ev.target ? getAgent(ev.target) : null;
  if (tgt) ensureSpawned(tgt);
  a.lastAct = simTime;
  switch (ev.type) {
    case 'agent_spawn': {
      if (ev.taken) { setState(a, 'idle', ev); break; }   // took over an idle avatar: it is already on the roof, no street walk
      // arrive from the street: cross the plaza, enter the lobby, ride the elevator to the home floor
      const k = hashStr(a.name) % 6, B = bld(a.home.b | 0);
      a.spawned = true; a.b = B.ix; a.i = a.lf = B.lobby; a.x = -10 + k * 4; a.z = outZ(B) + (k % 2) * 1.6; a.route = [];
      setState(a, 'idle', ev); a.idleVar = ['phone', 'coffee', 'phone'][hashStr(a.name) % 3];
      a.route = [{ t: 'walk', x: (k - 2.5) * 0.5, z: outZ(B), direct: true }, { t: 'walk', x: (k - 2.5) * 0.5, z: B.streetZ, direct: true }, { t: 'walk', x: (k - 2.5) * 0.5, z: B.aisleZ, direct: true }, ...planTo(a, B.lobby, a.home.i, a.home.x, a.home.z)];
      rosterAdd(a);
      break;
    }
    case 'task_assigned':
      setState(a, 'working', ev); backToDesk(a);
      mission('NEW MISSION', ev.task || 'Task', `${dispOf(a.name)}: ${ev.text || ''}`, '#ffd166');
      break;
    case 'thinking': setState(a, 'thinking', ev); backToDesk(a); if (ev.text === 'Got an answer') drawer.recheck(); break;
    case 'tool_call': setState(a, 'working', ev); a.tool = ev.tool; backToDesk(a); fx('sparks', a, ev.fx || ev.id); break;
    case 'tool_result': setState(a, 'working', ev); a.tool = ev.tool; a.resultRt = nowRt(); backToDesk(a); break;
    case 'agent_call': startCall(a, tgt || a, ev, 'call'); break;
    case 'agent_reply': startCall(a, tgt || a, ev, 'reply'); break;
    case 'blocked': setState(a, 'blocked', ev); backToDesk(a); break;
    case 'error':
      setState(a, 'error', ev); backToDesk(a); fx('smoke', a, ev.fx || ev.id); { const hl = bld(a.home.b | 0).lv; if (liveFX && hl && hl[a.home.i]) hl[a.home.i].flash = 2.2; }
      mission('SYSTEM FAULT', `${dispOf(a.name).toUpperCase()} IS DOWN`, ev.text || '', '#ff3b5c');
      break;
    case 'task_done':
      setState(a, 'done', ev); shipped++; fx('confetti', a, ev.fx || ev.id);
      mission('MISSION PASSED', ev.task || 'Done', `${dispOf(a.name)}: ${ev.text || ''}  ·  +1 SHIPPED`, '#ffe35a');
      break;
    case 'agent_idle':
      setState(a, 'idle', ev); a.idleVar = 'coffee'; if (!ev.state || ev.state === 'idle') { const sl = takeSlot(a); goTo(a, bld(a.b | 0).top, sl.x, sl.z); }   // ev.state = aggregate: another run may still be active
      if (ev.text === 'Got an answer') drawer.recheck();
      break;
    default: break;
  }
  say(a, ev.text);
  logged.push(ev);
  if (liveFX) {
    appendLog(ev, true);
    directorCut([ev.agent, ev.target].filter(Boolean));
    tick(`${TYPE[ev.type] ? TYPE[ev.type].label : ev.type}: ${ev.who || ev.agent}${ev.target ? ' → ' + (ev.twho || ev.target) : ''} — ${ev.text || ''}`);
  }
}

// agent-to-agent calls: dial → ring (~1.7 s) → pick up → talk → the target acts on it
const DIAL = 900, PICK = 2600, HANG = 4900;
function startCall(from, to, ev, kind) {
  const c = { id: ev.id, from, to, kind, ev, start: simTime, phase: 'dial', endAt: 0, gfx: null };
  calls.push(c);
  from.phone = { mode: 'calling', peer: to.name, call: c, kind };
  backToDesk(from);
  phonePop({ kind: kind === 'call' ? 'call' : 'reply', app: kind === 'call' ? 'OUTGOING CALL' : 'REPLY', from: dispOf(from.name), color: from.color, title: `${dispOf(from.name)} → ${dispOf(to.name)}`, text: ev.text });
  at(simTime + DIAL, () => { c.phase = 'ring'; if (!to.phone || to.phone.call !== c) to.phone = { mode: 'ringing', peer: from.name, call: c, kind }; });
  at(simTime + PICK, () => {
    c.phase = 'talk';
    from.phone = { mode: 'talking', peer: to.name, call: c, kind };
    to.phone = { mode: 'talking', peer: from.name, call: c, kind };
    say(to, kind === 'call' ? `Hey ${dispOf(from.name)}, go ahead.` : `${dispOf(from.name)}! Talk to me.`, 1800, kind);
    phonePop({ kind: 'ok', app: 'CONNECTED', from: dispOf(to.name), color: to.color, title: `${dispOf(to.name)} picked up`, text: ev.task ? `Re: ${ev.task}` : 'Line open' });
    if (liveFX) directorCut([from.name, to.name]);
  });
  at(simTime + HANG, () => {
    c.phase = 'end'; c.endAt = simTime;
    if (from.phone && from.phone.call === c) from.phone = null;
    if (to.phone && to.phone.call === c) to.phone = null;
    if (kind === 'call') { setState(to, 'working', { task: ev.task, text: `On it: ${ev.task || ''}` }); say(to, `On it — ${ev.task || 'right away'}`, 3800, 'reply'); }
    else { setState(to, 'working', { task: ev.task, text: `Reviewing: ${ev.task || ''}` }); say(to, `Got it, thanks ${dispOf(from.name)}`, 3800, 'reply'); }
    to.lastAct = simTime; backToDesk(to);
  });
}

function advance(ms) {
  simTime += ms;
  while (MODE === 'demo' && evIdx < EVENTS.length && EVENTS[evIdx].t_ms <= simTime) applyEvent(EVENTS[evIdx++]);
  while (sched.length && sched[0].at <= simTime) sched.shift().fn();
  const s = ms / 1000;
  for (const a of agents.values()) if (a.spawned) stepAgent(a, s);
  for (const a of [...agents.values()]) if (a.leaving && !a.route.length) finishLeave(a);
  playAmbient(); socialTick();
  if (calls.length) calls = calls.filter((c) => { const keep = !(c.phase === 'end' && simTime - c.endAt > 1100); if (!keep) disposeCallGfx(c); return keep; });
}
function resetReplay() {
  for (const a of agents.values()) { if (a.label) a.label.remove(); if (a.bub) a.bub.remove(); if (a.lead) a.lead.remove(); }
  for (const c of charPool.values()) c.g.visible = false;
  for (const c of calls) disposeCallGfx(c);
  agents.clear(); lounge.length = 0; talkPlay.clear(); calls = []; sched = []; logged = []; evIdx = 0; simTime = START; shipped = 0;
  rosterEl.innerHTML = ''; rosterCards.clear(); logList.innerHTML = '';
  missionQ.length = 0; endHoldUntil = 0;
}
function seek(t) {
  t = clamp(t, START, END);
  seekTarget = t; resetReplay(); liveFX = false;
  let guard = 0;
  while (simTime < t - 0.001 && guard++ < 5000) advance(Math.min(50, t - simTime));
  liveFX = true;
  for (const ev of logged) appendLog(ev, false);
  markLatest(); syncFollowOptions();
}

// ---------------------------------------------------------------- synthetic crowd (scale demo, instanced)
const CROWD_MAX = 2500;
let synth = [];
const INIT_W = [['idle', 0.5], ['working', 0.28], ['thinking', 0.1], ['blocked', 0.06], ['error', 0.02], ['done', 0.04]];
const NEXT = {
  idle: [['working', 0.55], ['thinking', 0.3], ['idle', 0.15]],
  working: [['thinking', 0.25], ['done', 0.3], ['blocked', 0.12], ['error', 0.04], ['working', 0.29]],
  thinking: [['working', 0.7], ['blocked', 0.12], ['idle', 0.18]],
  blocked: [['working', 0.7], ['error', 0.08], ['blocked', 0.22]],
  error: [['working', 0.8], ['error', 0.2]],
  done: [['idle', 0.85], ['working', 0.15]],
};
function pickW(list, r) { for (const [k, w] of list) { r -= w; if (r <= 0) return k; } return list[0][0]; }
function setCrowd(n) {
  const r = mulberry(4242 + n); synth = [];
  const tot = LEVELS.reduce((s, l) => s + l.w, 0);
  const used = LV.map(() => 0);
  for (let k = 0; k < (tot > 0 ? n : 0); k++) {   // every floor weighted 0: the world file asks for no synthetic crowd
    let q = r() * tot, i = TOP; for (const L of LEVELS) { q -= L.w; if (q <= 0) { i = L.i; break; } }
    const lv = LV[i]; let x, z, desk = false;
    if (used[i] < lv.desks.length) { const d = lv.desks[used[i]++]; x = d.x; z = d.z; desk = true; }
    else { const B0 = BLD[0], r0 = B0.rooms[0].x0, r1 = B0.rooms[1].x1; x = r0 + 1.5 + r() * (r1 - 1 - (r0 + 1.5)); z = -B0.hz + 3 + r() * (2 * B0.hz - 7.5); if (Math.abs(z - B0.aisleZ) < 1) z -= 1.5; }
    const sh = new THREE.Color(SHIRTS[(r() * SHIRTS.length) | 0]);
    synth.push({ id: k + 1, i, x, z, desk, ry: desk ? 0 : (r() - 0.5) * 2.4, state: pickW(INIT_W, r()), next: rt + 1 + r() * 14, ph: r() * 6.28, shirt: sh, skin: new THREE.Color(SKINS[(r() * SKINS.length) | 0]), dirty: true });
  }
  computeStats(); buildFloors();
  const cs = $('#crowdSel'); if (cs && [...cs.options].some((o) => o.value === String(n))) cs.value = String(n);
}
function updateSynth() {
  if (MODE !== 'demo') return;   // live/stress crowd members carry real (or server-generated) state, never random walks
  for (let k = 0; k < synth.length; k++) {
    const s = synth[k];
    if (rt > s.next) { s.state = pickW(NEXT[s.state], Math.random()); s.next = rt + 3 + Math.random() * 16; s.dirty = true; }
  }
}

// per-room aggregate stats → heatmap, clusters, floor density, HUD counters
let roomStats = {}, floorStats = {}, totals = {};
function blankStats() { const o = { n: 0 }; for (const k of STATES) o[k] = 0; return o; }
function computeStats() {
  const rs = {}, fs = {}, tt = blankStats();
  const add = (b, i, x, state) => {
    tt.n++; tt[state]++;   // the HUD counters cover every building
    const k = b + ':' + i + ':' + (x < bld(b).wing ? 0 : 1), fk = b + ':' + i;   // per building: the heat map, the floor list and the minimap each read their own
    const o = rs[k] || (rs[k] = blankStats()); const f = fs[fk] || (fs[fk] = blankStats()); o.n++; o[state]++; f.n++; f[state]++;
  };
  for (const s of synth) add(s.b | 0, s.i, s.x, s.state);
  for (const a of agents.values()) if (a.spawned) add(a.b | 0, a.i, a.x, a.state);
  roomStats = rs; floorStats = fs; totals = tt;
}
function troubleOf(o) { return o.n ? clamp((o.blocked * 1.5 + o.error * 3) / o.n * 2.2, 0, 1) : 0; }
function troubleColor(tr) { return tr < 0.5 ? mixc('#2ee6d6', '#ff4fa3', tr * 2) : mixc('#ff4fa3', '#ff3b1f', (tr - 0.5) * 2); }

// ---------------------------------------------------------------- building life
let heatOn = false, sliceTop = TOP, lod = 'near';
const _c = {};
function updateBuilding(dt) {
  if (!_c.red) { _c.red = new THREE.Color('#ff3b5c'); _c.tmp = new THREE.Color(); }
  let maxN = 1; for (const k in roomStats) maxN = Math.max(maxN, roomStats[k].n);
  const showHeat = heatOn || lod === 'far';
  for (const B of BLD) {
    const sl = B.slice();
    for (const r of B.lv) {
      const fsx = floorStats[B.ix + ':' + r.i] || blankStats();
      const want = fsx.n ? 0.55 + 0.45 * Math.min(1, fsx.n / 30) : 0.25;
      r.light = lerp(r.light, want, 1 - Math.exp(-dt * 2));
      r.flash = Math.max(0, r.flash - dt);
      r.floorMat.color.copy(r.base).multiplyScalar(lerp(1, 0.62, P.shade) * (0.85 + 0.15 * r.light));
      r.winMat.emissive.set(r.flash > 0 ? '#ff3b5c' : P.win); r.winMat.emissiveIntensity = (0.15 + tod * 0.9) * r.light + (r.flash > 0 ? (Math.sin(rt * 14) * 0.5 + 0.5) : 0);
      r.scrMat.emissiveIntensity = 0.3 + r.light * 0.9;
      if (r.flash > 0) r.floorMat.color.lerp(_c.red, (Math.sin(rt * 14) * 0.5 + 0.5) * 0.55);
      const vis = r.i <= sl; r.group.visible = vis; if (r.i === B.top) { if (B.rec.band) B.rec.band.visible = vis; if (!B.ix && W.djGroup) W.djGroup.visible = vis && W.djHas; }
      for (let w = 0; w < 2; w++) {
        const o = roomStats[B.ix + ':' + r.i + ':' + w], hs = r.heatSlabs[w];
        hs.visible = showHeat && vis && !!o && o.n > 0;
        if (hs.visible) { const tr = troubleOf(o); hs.material.color.set(troubleColor(tr)); hs.material.opacity = 0.1 + 0.5 * (o.n / maxN) + (tr > 0.6 && Math.sin(rt * 8) > 0 ? 0.15 : 0); }
      }
    }
    const rec = B.rec;
    if (rec.sliceN !== sl) { rec.sliceN = sl; for (const m of rec.cross) if (m.userData.marks) m.count = m.userData.marks[Math.min(sl, B.top)]; }   // the cross-floor meshes hold every floor in floor order: floors 0..n are their first marks[n]
    if (sl < B.top) { const yb = B.shell.band && sl === B.top - 1 ? B.bandY0 : B.levelY(sl + 1) - 0.4, yt = B.levelY(B.top) + 1.3; rec.ghost.visible = true; rec.ghost.scale.set(2 * B.hx, yt - yb, 2 * B.hz); rec.ghost.position.set(0, (yb + yt) / 2, 0); }
    else rec.ghost.visible = false;
  }
  // elevators: a car carries any story agent riding its shaft, otherwise wanders
  for (const car of shafts) {
    const B = car.B, k = car.k;
    const wk = walkS && walkS.ride && walkB === B.ix && walkS.ride.k === k;   // the walking character rides this car: the car goes where it goes
    if (wk) { car.y = walkS.pos.y; car.goal = null; car.g.position.y = car.y; car.g.visible = true; car.body.emissive.set('#ffd166'); car.body.emissiveIntensity = 0.5; continue; }
    const rider = [...agents.values()].find((a) => a.spawned && (a.b | 0) === B.ix && a.shaft === k && (a.inLift || (a.route[0] && a.route[0].t === 'walk' && a.route[1] && a.route[1].t === 'lift') || (a.route[0] && a.route[0].t === 'lift')));
    if (rider) car.goal = rider.lf;
    if (rider && rider.inLift) { car.y = B.levelY(rider.lf); car.g.position.y = car.y; car.g.visible = B.lvlOfY(car.y) <= B.slice() + 0.5; car.body.emissive.set(rider.color); car.body.emissiveIntensity = 0.5 + Math.sin(rt * 8) * 0.2; continue; }   // riding: the car is exactly where the rider is, at any lift_speed
    // an idle car makes the trips the backend plans (`lift_trip`, playAmbient); it never picks a floor itself
    if (car.goal !== null) { const gy = B.levelY(car.goal), d = gy - car.y, sp = (rider ? 40 * (FH + (B.ix ? 0 : SIGN_BAND_H)) / FH : 12) * dt; if (Math.abs(d) <= sp) { car.y = gy; if (!rider) car.goal = null; } else car.y += Math.sign(d) * sp; }
    car.g.position.y = car.y; car.g.visible = B.lvlOfY(car.y) <= B.slice() + 0.5;
    car.body.emissive.set(rider ? rider.color : '#ffd166'); car.body.emissiveIntensity = rider ? 0.5 + Math.sin(rt * 8) * 0.2 : 0.15;
  }
}
let ledT = 0;
function updateAmbient(dt) {
  // traffic, clouds and the sky are functions of WORLD time and the workspace seed (ambient.js): every viewer draws the same phase
  const wn = worldNow();
  for (const c of amb.cars) { if (AMBM) c.g.position.x = AMBM.wrapAt(c.x0, c.v, wn, -300, 300); else { c.g.position.x += c.v * dt; if (c.g.position.x > 300) c.g.position.x = -300; if (c.g.position.x < -300) c.g.position.x = 300; } }
  for (const c of amb.clouds) { if (AMBM) c.g.position.x = AMBM.wrapAt(c.x0, c.v, wn, -700, 700); else { c.g.position.x += c.v * dt; if (c.g.position.x > 700) c.g.position.x = -700; } }
  if (skyMode === 'cycle') tod = AMBM ? AMBM.skyTod(wn, ambSeed(), TOWN && TOWN.sky.period) : (Math.sin(rt * (TOWN && TOWN.sky.period ? 2 * Math.PI / TOWN.sky.period : 0.045) - 1.2) + 1) / 2;
  else tod += ((skyMode === 'dusk' ? 1 : 0) - tod) * Math.min(1, dt * 1.5);
  ledT -= dt;
  if (ledT <= 0 && amb.leds.length) {
    ledT = 0.12; const on = new THREE.Color('#3ddc84'), cy = new THREE.Color('#40e0ff'), off = new THREE.Color('#2a2a3a');
    const sd = ambSeed();
    for (const L of amb.leds) {
      L.state.forEach((l, k) => {
        if (l.seed !== sd) { Object.assign(l, AMBM ? AMBM.ledOf(sd, l.key, l.j) : { ph: (hashStr(l.key) % 100) / 10, f: 2 + (hashStr(l.key + 'f') % 40) / 10 }); l.seed = sd; }   // from the seed and the LED's own place in the world file
        L.im.setColorAt(k, (AMBM ? AMBM.ledOn(l, wn) : Math.sin(rt * l.f + l.ph) > 0.1) ? (l.cyan ? cy : on) : off);
      });
      L.im.instanceColor.needsUpdate = true;
    }
  }
  if (W.waters) for (const m of W.waters.values()) m.emissiveIntensity = 0.3 + Math.sin(rt * 2) * 0.08;
}
let skyT = 0;
function applyPalette(dt) {
  skyT -= dt; if (skyT > 0) return; skyT = 0.15;
  if (!P || !W.skyCanvas) return;
  // every handle below is absent in some world (no sun, no water, a plain scene, no sign band, no lamps): each is checked
  const g = W.skyCanvas.getContext('2d'), gr = g.createLinearGradient(0, 0, 0, 256);
  gr.addColorStop(0, P.sky0); gr.addColorStop(0.55, P.sky1); gr.addColorStop(0.82, P.sky2); gr.addColorStop(1, P.sky2);
  g.fillStyle = gr; g.fillRect(0, 0, 2, 256); W.skyTex.needsUpdate = true;
  scene.fog.color.set(P.fog);
  W.hemi.color.set(P.hemiS); W.hemi.groundColor.set(P.hemiG); W.hemi.intensity = P.hemiI;
  W.sunL.color.set(P.light); W.sunL.intensity = P.lightI;
  const sy = 70 - tod * 52;
  if (TM.sun) { TM.sun.material.color.set(P.sun); TM.sun.position.set(90, sy, -780); }
  if (TM.sunGlow) { TM.sunGlow.material.color.set(P.sunEdge); TM.sunGlow.position.set(90, sy, -790); }
  W.sunL.position.set(60, 40 + 60 * (1 - tod), -120);
  if (TM.glintMat) { TM.glint.position.x = 60; TM.glintMat.color.set(P.sun); TM.glintMat.opacity = 0.18 + 0.12 * (1 - tod); }
  if (TM.sea) { TM.sea.color.set(P.sea1); TM.sea.emissive.set(P.sea0); TM.sea.emissiveIntensity = 0.18 + 0.2 * tod; }
  if (TM.stars) TM.stars.material.opacity = clamp((tod - 0.5) * 1.6, 0, 0.9);
  if (TM.cloudMat) TM.cloudMat.color.set(mixc('#ffe3d2', '#c25b9a', tod));
  if (TM.ground) TM.ground.color.set(P.ground);
  if (W.wallMat) W.wallMat.color.set(P.wall);
  if (TM.leaf) TM.leaf.color.set(P.leaf);
  if (TM.trunk) TM.trunk.color.set(P.trunk);
  const n = 0.35 + P.neon * 1.2; if (W.neonPink) W.neonPink.emissiveIntensity = n; if (W.neonTeal) W.neonTeal.emissiveIntensity = n;
  if (W.neonOwn) for (const m of W.neonOwn) m.emissiveIntensity = n;   // trim colours a world file sets: the same glow
  for (const m of TM.lamps) m.emissiveIntensity = m.userData.glow + tod * 1.4;
  for (const m of TM.wins) m.emissiveIntensity = 0.05 + tod * 0.9;
  for (const c of amb.cars) if (c.g.userData.head) c.g.userData.head.emissiveIntensity = 0.3 + tod * 1.5;
  if (W.signMat) W.signMat.opacity = 0.75 + 0.25 * P.neon;   // absent until a stored world draws a sign band
}

// ---------------------------------------------------------------- camera (orbit / pan / zoom, director + follow + free)
const cam = { t: null, yaw: 0.35, pitch: 0.2, dist: 110 };
let fly = null, mode = 'director', followName = '', focusList = [], shotRt = -99, lastUserRt = -99, cine = false;
function camPos() { const { t, yaw, pitch, dist } = cam; return new THREE.Vector3(t.x + dist * Math.sin(yaw) * Math.cos(pitch), t.y + dist * Math.sin(pitch), t.z + dist * Math.cos(yaw) * Math.cos(pitch)); }
function flyTo(g) { fly = { t: (g.t || cam.t).clone(), yaw: g.yaw ?? cam.yaw, pitch: g.pitch ?? cam.pitch, dist: g.dist ?? cam.dist, k: g.k || 4 }; }
// An agent's place in the scene: its building-local x and z plus the building's origin, y from the building's own stack.
function worldOf(a) { const B = bld(a.b | 0); return { x: a.x + B.org.x, y: B.levelY(a.lf), z: a.z + B.org.z }; }
const agentHidden = (a) => a.lf > bld(a.b | 0).slice() + 0.35;   // above its own building's slice
// Show the floor an agent is on in its own building (the first building's slice, or that extra building's cutaway).
function sliceFor(a, n) { if (a.b | 0) { const rec = XB[(a.b | 0) - 1]; if (rec) sliceBuilding(rec, clamp(n, 0, rec.top)); } else setSlice(clamp(n, 0, TOP)); }
function agentPos(a) { const w = worldOf(a); return new THREE.Vector3(w.x, w.y, w.z); }
function directorCut(names) { focusList = names; shotRt = rt; }
const frontYaw = (y) => (Math.abs(Math.atan2(Math.sin(y), Math.cos(y))) > 1.0 ? 0.35 : y);
function updateCamera(dt) {
  if (mode === 'fly' && flyS) { updateFlyCamera(); return; }
  if (mode === 'walk' && walkS) { updateWalkCamera(); return; }
  if (mode === 'director') {
    const list = focusList.map((n) => agents.get(n)).filter((a) => a && a.spawned);
    if (list.length && rt - shotRt < 6.5) {
      const ps = list.map(agentPos); const c = ps.reduce((s, p) => s.add(p), new THREE.Vector3()).multiplyScalar(1 / ps.length);
      let spread = 0; for (const p of ps) spread = Math.max(spread, p.distanceTo(c));
      fly = { t: c.setY(c.y + 1.6), yaw: 0.28 * Math.sin(rt * 0.12) + 0.12, pitch: 0.16 + 0.05 * Math.sin(rt * 0.17), dist: clamp(20 + spread * 2.1, 22, 95), k: 1.6 };
      setSlice(TOP);   // the open cutaway front shows every floor at this low pitch, so the director never peels
    } else {
      fly = { t: new THREE.Vector3(0, overviewY(), 0), yaw: 0.45 * Math.sin(rt * 0.05), pitch: OVERVIEW_PITCH + 0.02 * Math.sin(rt * 0.037), dist: innerWidth < 760 ? 165 : 118, k: 0.7 };
      setSlice(TOP);
    }
  } else if (mode === 'follow') {
    const a = agents.get(followName);
    if (a && a.spawned) { const p = agentPos(a); p.y += 1.4; if (fly) fly.t.copy(p); else cam.t.lerp(p, 1 - Math.exp(-dt * 5)); sliceFor(a, Math.ceil(a.lf - 0.05)); }
  }
  if (fly) {
    const k = 1 - Math.exp(-dt * fly.k);
    cam.t.lerp(fly.t, k); let dy = fly.yaw - cam.yaw; dy = Math.atan2(Math.sin(dy), Math.cos(dy)); cam.yaw += dy * k; cam.pitch = lerp(cam.pitch, fly.pitch, k); cam.dist = lerp(cam.dist, fly.dist, k);
    if (mode !== 'director' && cam.t.distanceTo(fly.t) < 0.05 && Math.abs(dy) < 0.003 && Math.abs(cam.dist - fly.dist) < 0.1) fly = null;
  }
  cam.t.x = clamp(cam.t.x, -PAN.x0, PAN.x1); cam.t.z = clamp(cam.t.z, -PAN.z0, PAN.z1); cam.t.y = clamp(cam.t.y, -8, PAN.y);
  camera.position.copy(camPos()); camera.lookAt(cam.t);
  updateLod();
}
function updateLod() {
  const nl = cam.dist > LOD_FAR ? 'far' : cam.dist > LOD_MID ? 'mid' : 'near';
  if (nl !== lod) { lod = nl; for (const a of agents.values()) a.lkey = ''; }
}
// ---- FLY (rigs.js): a drone camera, first person. flyS is the rig state while mode === 'fly'. rigs.js loads with input.js, never on /broadcast/.
const FLY_MIN_Y = 1, FLY_EXIT_DIST = 30;   // leaving FLY: the orbit target is this far ahead of the camera, so the view does not jump
let RIGS = null, flyS = null, liftAt = () => -1, boardLift = (s) => s;
// The town incl. its other buildings, plus PAN's margin; inset by R_MIN so the orbit target of a landing (>= R_MIN away) is inside PAN too.
const flyBounds = () => ({ minX: R_MIN - PAN.x0, maxX: PAN.x1 - R_MIN, minZ: R_MIN - PAN.z0, maxZ: PAN.z1 - R_MIN, maxY: PAN.y });
const orbitBounds = () => ({ minX: -PAN.x0, maxX: PAN.x1, minZ: -PAN.z0, maxZ: PAN.z1, minY: -8 });   // what updateCamera clamps cam.t to
// How far the camera is from the nearest building (0 inside one): what the level of detail reads in FLY, where cam.dist has no orbit meaning.
function nearestBuildingDist() {
  let best = Infinity;
  for (const B of BLD) {
    const p = camera.position, top = B.levelY(B.top) + ((B.levels[B.top] || {}).h || 6);
    best = Math.min(best, Math.hypot(Math.max(Math.abs(p.x - B.org.x) - B.hx, 0), Math.max(p.y - top, 0), Math.max(Math.abs(p.z - B.org.z) - B.hz, 0)));
  }
  return best === Infinity ? 0 : best;
}
function updateFlyCamera() {
  const P = RIGS.fly.pose(flyS);
  camera.position.set(P.pos.x, P.pos.y, P.pos.z); cam.t.set(P.target.x, P.target.y, P.target.z); cam.yaw = flyS.yaw;   // cam.t: the point ahead, the focus everything else reads
  camera.lookAt(cam.t);
  cam.dist = nearestBuildingDist(); updateLod();
}
function enterFly() { if (mode === 'fly') return true; setMode('fly'); return mode === 'fly'; }
function toggleFly() { if (mode === 'fly') { setMode('free'); toast('Free camera — press G to fly'); } else if (enterFly()) toast('Fly camera — G lands, Shift sprints, drag looks'); }
// A command from outside (player.apply set_mode): true when the mode is now the one asked for.
function remoteMode(m) {
  if (m === 'fly') return enterFly();
  if (m === 'character') return enterWalk();
  if (m === 'follow') { const n = followName || [...agents.keys()][0]; if (!n) return false; setMode('follow', n); return true; }
  setMode(m); return true;
}
// player.apply teleport: fly to a building-local x, z on a floor (level index or floor id); y defaults to eye height on that floor.
function teleportTo({ b, f, x, y, z }) {
  const B = BLD.find((q) => q.id === b); if (!B || !RIGS) return false;
  let k = null;
  if (f != null) { k = typeof f === 'number' ? f : B.levels.findIndex((L) => L.f.id === f || L.code === f); if (!Number.isInteger(k) || k < 0 || k > B.top) return false; }
  if (mode === 'walk' && walkS) {   // WALK: the character goes there, onto that floor (this one when none is named) and inside the footprint
    const lf = k != null ? k : B.ix === walkB ? Math.round(walkS.lf) : B.lobby;
    placeWalk(B, lf, x + B.org.x, z + B.org.z, walkS.yaw, walkS.pitch); walkMenu = null; closeLiftMenu(); return true;
  }
  const wy = y != null ? y : k != null ? B.levelY(k) + 1.7 : camera.position.y;
  if (y == null && wy < FLY_MIN_Y) return false;   // a floor below the ground (basement): FLY never goes under it, so refuse rather than land on another floor
  if (!enterFly()) return false;
  flyS = RIGS.fly.clamp({ ...flyS, pos: { x: x + B.org.x, y: wy, z: z + B.org.z } }, flyBounds());
  return true;
}
function setMode(m, name) {
  if (m === 'fly' && !RIGS) { toast('Fly camera is not available here'); return; }
  if (m === 'walk' && !RIGS) { toast('Walking is not available here'); return; }
  if (m === 'walk' && !OFFER.walk) return;
  if (m === 'walk' && mode !== 'walk') { spawnWalk(); fly = null; }   // before the FLY exit below: spawning from FLY consumes flyS
  if (mode === 'walk' && m !== 'walk') leaveWalk();
  if (m === 'fly' && mode !== 'fly') { flyS = RIGS.fly.fromPose({ pos: camera.position, target: cam.t }, { bounds: flyBounds() }); fly = null; }   // from where the camera is, looking where it looks
  if (mode === 'fly' && m !== 'fly' && flyS) { const o = RIGS.orbit.fromPose(RIGS.fly.pose(flyS), { dist: FLY_EXIT_DIST, rMin: R_MIN, rMax: R_MAX, bounds: orbitBounds() }); cam.t.set(o.t.x, o.t.y, o.t.z); cam.yaw = o.yaw; cam.pitch = o.pitch; cam.dist = o.dist; fly = null; flyS = null; }
  if (m === 'follow') {
    if (!name) name = followName || (agents.size ? [...agents.keys()][0] : '');
    if (name && MODE !== 'demo' && !agents.has(name) && LIVE.roster.has(name)) promote(name);
    if (!name) { toast('No agents on duty yet'); return; }
    followName = name; followDisp = ''; fly = null;
    const a = agents.get(name); if (a && a.spawned) flyTo({ t: agentPos(a).setY(agentPos(a).y + 1.4), dist: innerWidth < 760 ? 34 : 24, pitch: 0.42, yaw: frontYaw(cam.yaw) });
  }
  if (m === 'free' && mode === 'director') fly = null;
  if (mode === 'follow' || mode === 'walk') restoreSlices();   // follow's and WALK's per-frame floor cut end here; nothing else would put the floors back
  mode = m;
  $$('#toolbar .mode').forEach((b) => b.classList.toggle('on', b.dataset.mode === m));
  followSel.value = m === 'follow' ? followName : '';
  document.body.classList.toggle('cine', cine && m === 'director');
  rosterCards.forEach((el, n) => el.classList.toggle('followed', m === 'follow' && n === followName));
  for (const a of agents.values()) a.lkey = '';
}
// In FLY the user already holds the camera: nothing here may drop them out of it. Handlers that deliberately move the camera elsewhere
// (floor jump, whole tower, a log entry, look_at) call navigate() instead, which lands first.
function takeCamera() { if (mode === 'fly' || mode === 'walk') { lastUserRt = rt; return; } if (mode !== 'free') { setMode('free'); toast('Free camera — press D for the auto-director'); } lastUserRt = rt; }
// The followed agent went away: only a user in FOLLOW is affected, and they land in Free (camera stays put). The auto-director is entered by the user alone.
let followDisp = '';   // the display name of the followed occupant, kept when it leaves the roster so the notice can name it
function followLost() { if (mode !== 'follow') return; const d = followDisp || dispOf(followName); setMode('free'); toast(leftMessage(d)); }
function navigate() { if (mode === 'fly' || mode === 'walk') setMode('free'); takeCamera(); }
// ---- WALK (rigs.js first / third): a character of your own, local to this tab. It is built with makeChar but never enters `agents`, the roster,
// charPool (so nothing can pick it) or any count, and it is not sent anywhere except as the player state. walkS is the walker state while mode === 'walk'.
let walkS = null, walkC = null, walkB = 0, walkView = 'third', walkMenu = null;
const walkRig = () => RIGS[walkView];
// the walker's world: the footprint of the building, the slab and ceiling of the floor it stands on (open while in the lift) and its lift cars
function walkEnv(B, s) {
  const i = clamp(Math.round(s.lf), 0, B.top), y0 = B.levelY(i), h = (B.levels[i] || {}).h || 6;
  return { walkSpeed: BEH.walk_speed, liftSpeed: BEH.lift_speed, levelY: B.levelY, top: B.top, lifts: { x: B.org.x + B.carX, cars: B.carsZ.map((z) => z + B.org.z), lobbyX: B.org.x + B.lobbyX },
    box: { minX: B.org.x - B.hx, maxX: B.org.x + B.hx, minZ: B.org.z - B.hz, maxZ: B.org.z + B.hz, ...(s.ride ? {} : { minY: y0, maxY: y0 + h }) } };
}
const NOACT = { move: { x: 0, y: 0 }, look: { x: 0, y: 0 }, held: {} };
// Put the walker at a building-local or world spot on a floor and keep it inside the footprint.
function placeWalk(B, lf, x, z, yaw, pitch = 0) {
  const e = walkEnv(B, { lf });
  walkB = B.ix; walkS = RIGS.first.step(RIGS.first.init({ pos: { x, y: 0, z }, yaw, pitch, lf }, e), NOACT, 0, e);
}
// From an orbit mode: at the lift lobby of the building and floor in view. From FLY: on the floor under the camera, in the nearest building.
function spawnWalk() {
  if (mode === 'fly' && flyS) { const p = camera.position, B = bld(pickView(p)); placeWalk(B, clamp(Math.floor(B.lvlOfY(p.y)), 0, B.top), p.x, p.z, flyS.yaw); flyS = null; }
  else { const B = bld(viewIx), sl = B.slice(), c = B.carsZ; placeWalk(B, sl < B.top ? sl : B.lobby, B.org.x + B.lobbyX, B.org.z + (c[0] + c[c.length - 1]) / 2, -Math.PI / 2); }
  walkC = makeChar(lookOf('visitor')); walkC.ring.visible = false; scene.add(walkC.g); walkMenu = null;
  document.body.classList.add('walking'); syncWalkUi();
}
// Leaving: Free, the camera exactly where it was (the orbit that has this pose; in third person it looks at where the character stood).
function leaveWalk() {
  const P = walkRig().pose(walkS), dist = walkView === 'third' ? Math.hypot(P.pos.x - P.target.x, P.pos.y - P.target.y, P.pos.z - P.target.z) : FLY_EXIT_DIST;
  const o = RIGS.orbit.fromPose(P, { dist, rMin: R_MIN, rMax: R_MAX, bounds: orbitBounds() }); cam.t.set(o.t.x, o.t.y, o.t.z); cam.yaw = o.yaw; cam.pitch = o.pitch; cam.dist = o.dist; fly = null;
  scene.remove(walkC.g); for (const o2 of walkC.own) o2.dispose && o2.dispose();
  walkS = walkC = walkMenu = null; closeLiftMenu(); document.body.classList.remove('walking');
}
function updateWalkCamera() {
  const B = bld(walkB), P = walkRig().pose(walkS);
  camera.position.set(P.pos.x, P.pos.y, P.pos.z); camera.lookAt(P.target.x, P.target.y, P.target.z);
  cam.t.set(walkS.pos.x, walkS.pos.y + 1.4, walkS.pos.z); cam.yaw = walkS.yaw;   // cam.t: the character, the reference of the floor list, the minimap and the rig fill
  cam.dist = nearestBuildingDist(); updateLod();
  sliceFor({ b: B.ix }, Math.ceil(walkS.lf - 0.05));
}
function renderWalker(dt) {
  if (!walkC || !walkS) return;
  const s = walkS, c = walkC, k = 1 - Math.exp(-dt * 14), sw = s.moving ? Math.sin(s.phase) * 0.7 : 0;
  c.g.visible = walkView === 'third';   // first person: the own body is not drawn
  c.g.position.set(s.pos.x, s.pos.y, s.pos.z); c.g.rotation.y = s.yaw + Math.PI;
  c.legL.rotation.x = lerp(c.legL.rotation.x, sw, k); c.legR.rotation.x = lerp(c.legR.rotation.x, -sw, k);
  c.armL.rotation.x = lerp(c.armL.rotation.x, -sw * 0.85, k); c.armR.rotation.x = lerp(c.armR.rotation.x, sw * 0.85, k);
  c.rig.position.y = s.moving ? Math.abs(Math.cos(s.phase)) * 0.08 : 0;
}
// ---- the other players of the workspace (the server's `players` frame, others.js): a character where one walks, a small marker where one flies, a name
// tag when the server sent a name (a scoped view gets none). Scenery only: never an occupant, so nothing here enters the roster, seeingNow(), a seat or an
// ambient plan. LOW quality draws the marker only. Not on /broadcast/ (there is no player there).
let OTHERS = null, lastPlayers = null;
const otherMeshes = new Map(), otherPlayerMarker = { geo: null, mat: null };
if (!BROADCAST) import('./others.js').then((m) => { OTHERS = m.createOthers(); if (lastPlayers) OTHERS.update(lastPlayers, performance.now()); }).catch(() => {});
// The play socket (play.js) carries positions at 10 Hz while it is open; the slow `players` frame stays the fallback (kept, applied only when the socket is not).
let playApi = null, playOpen = false;
function onPlayers(list) { lastPlayers = Array.isArray(list) ? list : []; if (OTHERS && !playOpen) OTHERS.update(lastPlayers, performance.now()); }
function onPlayState(st) {
  playOpen = st === 'open';
  if (OTHERS) { OTHERS.setTickMs(playOpen ? 100 : 2000); if (!playOpen && lastPlayers) OTHERS.update(lastPlayers, performance.now()); }   // back on the slow list: who it names is who is here
}
function onPlaySnap(players, left, full) {
  if (!OTHERS || MODE !== 'live' || BROADCAST) return;
  if (full) OTHERS.update(players, performance.now()); else OTHERS.merge(players, left, performance.now());
}
// The server refused a pose (outside the building, too fast, a building this role cannot see): put the tab back where the server last had it. Only while the
// player flies or walks: a watch camera (director, orbit, follow) is a report, not a body, and teleporting it would pull the tab out of its mode.
// A player's look (catalogue ids, validated by the server): sent once when the person appears and again only when it changes. No look = the default one.
const playerLooks = new Map();
function onPlayLook(looks) {
  for (const [id, l] of Object.entries(looks || {})) { playerLooks.delete(id); playerLooks.set(id, l && typeof l === 'object' ? l : null); }
  while (playerLooks.size > 200) playerLooks.delete(playerLooks.keys().next().value);   // bounded: the oldest is re-sent by the server when its person shows up again
}
function otherLook(id) { return resolveLook(castOf('player:' + id), playerLooks.get(id) || null, lookStore.catalog, ''); }
function onPlaySys(code, m) {
  if (code === 'spectator') toast(m && m.reason === 'degraded' ? 'The room is busy: you are watching, not drawn. Reload in a moment to join.' : `The room is full (${(m && m.cap) || 32} people): you are watching, not drawn. Reload when someone leaves.`);
  else if (code === 'busy') toast('Live positions are busy: updates every 2 seconds for now.');
}
function onPlayFix(pose) { if (pose && (mode === 'walk' || mode === 'fly')) teleportTo({ b: pose.b, f: pose.f, x: pose.x, y: pose.y, z: pose.z }); }
function playPose() {
  if (!player || MODE !== 'live') return null;
  const s = player.state(), p = s.position;
  return p.building ? { b: p.building, f: p.floor, x: p.x, y: p.y, z: p.z, heading: s.heading, mode: s.mode, view: s.view, anim: false } : null;
}
function dropOther(id) {
  const o = otherMeshes.get(id); if (!o) return;
  scene.remove(o.g); if (o.c) for (const x of o.c.own) x.dispose && x.dispose();
  if (o.label) o.label.remove();
  otherMeshes.delete(id);
}
function renderOthers(dt) {
  const now = performance.now(), live = OTHERS && MODE === 'live' && !BROADCAST;
  if (OTHERS && !live && lastPlayers) { OTHERS.clear(); lastPlayers = null; }   // demo / stress / broadcast: nobody of the live workspace is drawn
  const poses = live ? OTHERS.poses(now) : [];
  const seen = new Set(), Wd = innerWidth, Hd = innerHeight;
  if (!_p) _p = new THREE.Vector3();
  for (const p of poses) {
    const B = bldOf(p.b); if (!B) continue;
    seen.add(p.id);
    const wantChar = p.mode === 'character' && perf.level < 2 && !RENDER.lite;
    let o = otherMeshes.get(p.id);
    const look = wantChar ? otherLook(p.id) : null, sig = look ? lookSig(look) : '';
    if (o && (o.char !== wantChar || o.sig !== sig)) { dropOther(p.id); o = null; }   // a look that changed redraws the body (the label is kept by dropOther's removal and rebuilt)
    if (!o) {
      o = { char: wantChar, c: null, g: null, label: null, lkey: '', sig };
      if (wantChar) { o.c = makeChar(look); o.c.ring.visible = false; o.g = o.c.g; }
      else {
        if (!otherPlayerMarker.geo) { otherPlayerMarker.geo = new THREE.OctahedronGeometry(0.35); otherPlayerMarker.mat = new THREE.MeshBasicMaterial({ color: '#2ee6d6' }); }
        o.g = new THREE.Mesh(otherPlayerMarker.geo, otherPlayerMarker.mat);
      }
      scene.add(o.g); otherMeshes.set(p.id, o);
    }
    const x = B.org.x + p.x, z = B.org.z + p.z;
    o.g.position.set(x, p.y, z); o.g.scale.setScalar(Math.max(0.01, p.alpha));
    if (o.char) o.g.rotation.y = p.heading + Math.PI; else o.g.rotation.y += dt * 1.5;
    // name tag (a full view only): the existing tag look, not clickable, hidden when off screen or far
    if (!p.name) { if (o.label) o.label.style.display = 'none'; continue; }
    if (!o.label) { o.label = document.createElement('div'); o.label.className = 'al'; o.label.style.pointerEvents = 'none'; o.label.style.setProperty('--c', '#2ee6d6'); labelsEl.appendChild(o.label); }
    if (o.lkey !== p.name) { o.lkey = p.name; o.label.innerHTML = `<div class="tag"><span class="n">${esc(p.name)}</span></div>`; }
    _p.set(x, p.y + (o.char ? 2.4 : 0.9), z); _p.project(camera);
    const sx = (_p.x + 1) / 2 * Wd, sy = (1 - _p.y) / 2 * Hd;
    if (_p.z >= 1 || sx < -80 || sx > Wd + 80 || sy < -80 || sy > Hd + 80) { o.label.style.display = 'none'; continue; }
    o.label.style.display = 'flex'; o.label.style.opacity = String(p.alpha);
    o.label.style.transform = `translate(${sx}px,${sy}px) translate(-50%,-100%)`;
  }
  for (const id of [...otherMeshes.keys()]) if (!seen.has(id)) dropOther(id);
}
function walkFrame(A, dt) {
  const B = bld(walkB), a = walkMenu ? { ...A, move: { x: 0, y: 0 } } : A, was = walkS.ride;
  walkS = walkRig().step(walkS, a, dt, walkEnv(B, walkS));
  if (was && !walkS.ride) { walkS = walkRig().step(walkS, NOACT, 0, walkEnv(B, walkS)); toast(`Floor ${B.levels[Math.round(walkS.lf)].code}`); }   // arrived: the destination floor's box, before the first frame is drawn
}
function toggleWalkView() { walkView = walkView === 'third' ? 'first' : 'third'; syncWalkUi(); toast(walkView === 'third' ? 'Third person' : 'First person'); }
function syncWalkUi() { const b = $('#btnView'); if (b) b.textContent = walkView === 'third' ? '3P' : '1P'; }   // the button itself shows only under body.walking
// ---- the lift choice: stand at a lift, press the interact action, pick a floor, confirm. The character changes floor only this way.
function closeLiftMenu() { walkMenu = null; const el = $('#liftMenu'); if (el) el.hidden = true; }
function renderLiftMenu() {
  const el = $('#liftMenu'); if (!el) return; const B = bld(walkB); el.hidden = !walkMenu; if (!walkMenu) return;
  el.textContent = '';
  const h = document.createElement('div'); h.className = 'lmh'; h.textContent = 'LIFT: pick a floor'; el.appendChild(h);
  for (let i = B.top; i >= 0; i--) {
    const r = document.createElement('div'); r.className = 'lmr' + (i === walkMenu.sel ? ' on' : '') + (i === Math.round(walkS.lf) ? ' here' : '');
    r.textContent = `${B.levels[i].code}  ${B.levels[i].name || ''}`; r.addEventListener('click', () => { walkMenu.sel = i; walkMenuInput(0, true, false); }); el.appendChild(r);
  }
}
function openLiftMenu() {
  if (!walkS || walkMenu || liftAt(walkS, walkEnv(bld(walkB), walkS)) < 0) return false;
  walkMenu = { sel: Math.round(walkS.lf) }; renderLiftMenu(); return true;
}
// up: +1 / -1 floors; ok: confirm; no: cancel
function walkMenuInput(up, ok, no) {
  if (!walkMenu) return;
  const B = bld(walkB);
  if (no) { closeLiftMenu(); return; }
  if (up) walkMenu.sel = clamp(walkMenu.sel + up, 0, B.top);
  if (ok) { const t = walkMenu.sel, n = boardLift(walkS, t, walkEnv(B, walkS)); if (n !== walkS) { walkS = n; for (const car of shafts) if (car.B === B && car.k === n.ride.k) { car.y = n.pos.y; car.goal = null; } toast(`Going to ${B.levels[t].code}`); } closeLiftMenu(); return; }
  renderLiftMenu();
}
function interactWalk() { if (!openLiftMenu()) { const r = cvs.getBoundingClientRect(); pick(r.left + r.width / 2, r.top + r.height / 2); } }   // at a lift the lift wins
function enterWalk() { if (mode === 'walk') return true; setMode('walk'); return mode === 'walk'; }
function toggleWalk() { if (mode === 'walk') { setMode('free'); toast('Free camera — press G to fly'); } else if (enterWalk()) toast('Walk — W/S move, A / → strafe, Q / E or drag look, V 1P / 3P, I at a lift, Shift sprints'); }
// G / pad Y / Triangle: Free (or any watch mode) -> FLY -> WALK -> Free
function cycleMode() { if (mode === 'fly') { if (OFFER.walk) toggleWalk(); } else if (mode === 'walk') toggleWalk(); else toggleFly(); }
// Show every floor of every building again (undoes follow's auto-peel; manual peels re-apply after takeCamera).
function restoreSlices() { setSlice(TOP); for (const r of XB) sliceBuilding(r, r.top); }
function setSlice(n) { n = clamp(n, 0, TOP); if (n !== sliceTop) { sliceTop = n; } }
// Peel the floors above `n` of one building (the first building's slice is sliceTop, every other one's lives on its drawn record).
function sliceOf(ix, n) { const B = bld(ix); n = clamp(n, 0, B.top); if (B.ix) sliceBuilding(B.rec, n); else setSlice(n); }
// Is the user already on floor i of building ix? WALK: the character's own floor in its own building; FLY: the floor the camera is on.
function onFloor(i, ix) {
  if (mode === 'walk' && walkS) return walkB === ix && Math.round(walkS.lf) === i;
  if (mode === 'fly') { const p = camera.position; return pickView(p) === ix && clamp(Math.round(bld(ix).lvlOfY(p.y)), 0, bld(ix).top) === i; }
  return false;
}
function focusFloor(i, ix = 0) {
  if (onFloor(i, ix)) return;   // a jump to where you already are goes nowhere: WALK and FLY stay
  navigate();
  const B = bld(ix); if (B.ix) { lookFloor(B, i); return; }
  setSlice(i);
  arriveOnFloor(B, i, { t: new THREE.Vector3(2, levelY(i) + LV[i].h * 0.3, 1), dist: innerWidth < 760 ? 74 : 54, pitch: 0.62, yaw: frontYaw(cam.yaw) });
}
function goHome(ix = 0) {
  navigate();
  const B = bld(ix); if (B.ix) { lookFloor(B, -1); return; }
  setSlice(TOP); flyTo({ t: new THREE.Vector3(0, overviewY(), 0), dist: innerWidth < 760 ? 165 : 118, yaw: 0.35, pitch: OVERVIEW_PITCH });
}
// Frame a building other than the first (k < 0: the whole building, else its floor k with the floors above peeled).
function lookFloor(B, k) {
  const rec = B.rec, top = rec.ys[rec.top];
  for (const r of XB) sliceBuilding(r, r.top);
  if (k < 0) flyTo({ t: new THREE.Vector3(rec.o.x, top * 0.5 + 2, rec.o.z), dist: Math.max(rec.o.w * 1.5, top * 2.2, 60), yaw: 0.35, pitch: 0.25 });
  else { sliceBuilding(rec, k); arriveOnFloor(B, k, { t: new THREE.Vector3(rec.o.x + 2, rec.ys[k] + B.levels[k].h * 0.3, rec.o.z + 1), dist: Math.max(rec.o.w * 1.1, 54), yaw: 0.3, pitch: 0.62 }); }
}
function panScreen(dx, dy) {
  const k = cam.dist * 0.0017, r = new THREE.Vector3(Math.cos(cam.yaw), 0, -Math.sin(cam.yaw)), f = new THREE.Vector3(-Math.sin(cam.yaw), 0, -Math.cos(cam.yaw));
  cam.t.addScaledVector(r, -dx * k); cam.t.y += dy * k * Math.cos(cam.pitch); cam.t.addScaledVector(f, dy * k * Math.sin(cam.pitch)); fly = null;
}
function zoomBy(f) { if (mode === 'walk') return; if (mode === 'fly') { flyS = RIGS.fly.dolly(flyS, (1 - f) * 40, { bounds: flyBounds() }); return; } cam.dist = clamp(cam.dist * f, R_MIN, R_MAX); if (fly) fly.dist = clamp(fly.dist * f, R_MIN, R_MAX); }

// ---------------------------------------------------------------- story agents: pose + render
function poseFor(a) {
  if (a.inLift) return { pose: 'stand', arm: a.phone ? 'phone' : 'none' };
  if (a.route.length) return { pose: 'walk', arm: a.phone ? 'phone' : 'none' };
  const st = seatOf(a), atDesk = a.i === a.home.i && (a.b | 0) === (a.home.b | 0) && Math.hypot(a.x - st.x, a.z - st.z) < 0.4;
  if (a.phone) return { pose: atDesk && a.state !== 'working' && a.state !== 'blocked' && a.state !== 'error' ? 'sit' : 'stand', arm: 'phone' };
  if (a.wait && a.home.wait) return { pose: 'wander', arm: 'cross' };   // holds a waiting slot (blocked and parked alike): walks its slot, no desk
  switch (a.state) {
    case 'working': return { pose: atDesk && a.home.desk !== false ? 'sit' : 'stand', arm: 'type' };
    case 'thinking': return { pose: atDesk ? 'sit' : 'stand', arm: 'chin' };
    case 'reconnecting': return { pose: atDesk ? 'sit' : 'stand', arm: 'none' };
    case 'blocked': return { pose: 'pace', arm: 'cross' };
    case 'parked': return { pose: atDesk ? 'sit' : 'stand', arm: 'none' };
    case 'error': return { pose: 'stand', arm: 'head' };
    case 'done': return { pose: 'stand', arm: rt - a.sinceRt < 3.5 ? 'up' : 'coffee' };
    default:
      if (a.chat) return { pose: 'stand', arm: a.chat === 'talk' ? 'talk' : a.idleVar === 'coffee' ? 'coffee' : 'none' };
      return a.idleVar === 'lounge' ? { pose: 'lounge', arm: 'none' } : { pose: 'stand', arm: a.idleVar };
  }
}
// Waiters without a rig (the rig budget is STORY_MAX; pending questions can far exceed it): four instanced boxes per figure, one draw call per part
// for ALL of them. Position, bag and wander are the rig's own (waitroom.js crowdWaiters), so the figure does not jump when it gains or loses a rig.
const WAITER_MAX = 600;
let waiterGfx = null;
function waiterParts() {
  const mk = (color) => { const m = new THREE.InstancedMesh(BOX, new THREE.MeshLambertMaterial({ color: '#ffffff' }), WAITER_MAX); m.count = 0; m.frustumCulled = false; m.userData.base = new THREE.Color(color); m.instanceMatrix.setUsage(THREE.DynamicDrawUsage); scene.add(m); return m; };
  // [mesh, size, local centre]: legs, torso (the shirt), the kraft bag and its two eye holes, the rig's own proportions (makeChar, wardrobe.js paperBag)
  return [
    { m: mk('#2b2f3a'), s: [0.5, 0.78, 0.34], c: [0, 0.39, 0] },
    { m: mk('#ffffff'), s: [0.9, 0.82, 0.46], c: [0, 1.19, 0], shirt: true },
    { m: mk('#b98a52'), s: [0.92, 0.94, 0.86], c: [0, 1.99, -0.01] },
    { m: mk('#1a1008'), s: [0.4, 0.14, 0.04], c: [0, 1.89, 0.44] },
  ];
}
function renderWaiters() {
  if (MODE === 'demo') { if (waiterGfx) for (const p of waiterGfx.parts) p.m.count = 0; return; }   // live figures must not stay frozen in the replay
  const list = crowdWaiters(synth, worldNow());
  if (!list.length && !waiterGfx) return;
  if (!waiterGfx) waiterGfx = { parts: waiterParts(), dummy: new THREE.Object3D(), local: new THREE.Matrix4(), mx: new THREE.Matrix4(), col: new THREE.Color() };
  const { parts, dummy, local, mx, col } = waiterGfx, shirts = new Map(synth.map((s) => [s.occ, s.shirt]));
  let n = 0;
  for (const w of list) {
    if (n >= WAITER_MAX) break;
    const B = bld(w.b); if (w.i > B.slice() + 0.35) continue;   // above its building's slice, like a rig
    dummy.position.set(w.x + B.org.x, B.levelY(w.i) + Math.abs(Math.cos(rt * 11 + n)) * 0.08, w.z + B.org.z); dummy.rotation.set(0, w.ry, 0); dummy.updateMatrix();
    for (const p of parts) {
      local.makeScale(p.s[0], p.s[1], p.s[2]); local.setPosition(p.c[0], p.c[1], p.c[2]); mx.multiplyMatrices(dummy.matrix, local);
      p.m.setMatrixAt(n, mx); p.m.setColorAt(n, p.shirt ? col.copy(shirts.get(w.occ) || p.m.userData.base) : p.m.userData.base);
    }
    n++;
  }
  for (const p of parts) { p.m.count = n; p.m.instanceMatrix.needsUpdate = true; if (p.m.instanceColor) p.m.instanceColor.needsUpdate = true; }
}
function renderAgents(dt) {
  const far = lod === 'far';
  for (const a of agents.values()) {
    const c = charFor(a);
    if (!a.spawned) { c.g.visible = false; continue; }
    const vis = !agentHidden(a);
    c.g.visible = vis; if (!vis) continue;
    const p = poseFor(a), t = rt + (hashStr(a.name) % 100), wp = worldOf(a);
    let x = wp.x, y = wp.y, z = wp.z, ry = a.ry, bob = 0, shake = 0, lean = 0;
    let lL = 0, lR = 0, aLx = 0, aLz = 0, aRx = 0, aRz = 0, hx = 0, walk = p.pose === 'walk';
    if (p.pose === 'pace') { x += Math.sin(rt * 1.3) * 1.6; ry = Math.cos(rt * 1.3) > 0 ? Math.PI / 2 : -Math.PI / 2; walk = true; }
    if (p.pose === 'wander') {   // the slot's loop, a function of WORLD time (waitroom.js): every tab draws the same spot; eased in from where the walk ended
      const w = wanderAt(a.home, a.name, worldNow()), bl = Math.min(1, (rt - (a.wIn === undefined ? (a.wIn = rt) : a.wIn)) / 1.2);
      x += (w.x - a.x) * bl; z += (w.z - a.z) * bl; ry = bl < 1 ? angLerp(ry, w.ry, bl) : w.ry; walk = true;
    } else a.wIn = undefined;
    if (walk) { const s = Math.sin(t * 11); lL = s * 0.7; lR = -s * 0.7; aLx = -s * 0.6; aRx = s * 0.6; bob = Math.abs(Math.cos(t * 11)) * 0.08; }
    if (p.pose === 'sit' || p.pose === 'lounge') { lL = lR = -Math.PI / 2; bob = -0.32; if (p.pose === 'lounge') lean = -0.35; }
    switch (p.arm) {
      case 'type': aLx = -1.25 + Math.sin(t * 22) * 0.12; aRx = -1.25 + Math.cos(t * 19) * 0.12; break;
      case 'chin': aRx = -2.35; aRz = -0.4; hx = -0.18 + Math.sin(t * 2) * 0.04; break;
      case 'cross': aLx = aRx = -1.0; aLz = 0.75; aRz = -0.75; hx = 0.3; break;
      case 'head': aLx = aRx = -2.8; aLz = 0.35; aRz = -0.35; shake = Math.sin(t * 40) * 0.07; break;
      case 'up': aLx = aRx = -2.9; aLz = -0.3; aRz = 0.3; bob = Math.abs(Math.sin(t * 8)) * 0.55; break;
      case 'talk': aRx = -1.1 + Math.sin(t * 5.5) * 0.55; aRz = -0.35 + Math.sin(t * 2.7) * 0.2; aLx = -0.4 + Math.sin(t * 4.1 + 1) * 0.3; hx = Math.sin(t * 3) * 0.08; break;
      case 'phone': aRx = -2.55; aRz = -0.55; hx = 0.08; break;
      case 'coffee': aRx = (t % 7) > 5.5 ? -1.95 : -1.2; aRz = -0.15; break;
    }
    if (a.chat === 'listen') hx = -0.05 + Math.sin(t * 2.6) * 0.1;   // nodding along
    if (a.slot && !a.route.length) { a.ryR = a.ryR === undefined ? ry : angLerp(a.ryR, a.look != null ? a.look : a.slot.ry, 1 - Math.exp(-dt * 6)); ry = a.ryR; } else a.ryR = undefined;
    const k = 1 - Math.exp(-dt * 14);
    c.legL.rotation.x = lerp(c.legL.rotation.x, lL, k); c.legR.rotation.x = lerp(c.legR.rotation.x, lR, k);
    c.armL.rotation.x = lerp(c.armL.rotation.x, aLx, k); c.armR.rotation.x = lerp(c.armR.rotation.x, aRx, k);
    c.armL.rotation.z = lerp(c.armL.rotation.z, aLz, k); c.armR.rotation.z = lerp(c.armR.rotation.z, aRz, k);
    c.head.rotation.x = lerp(c.head.rotation.x, hx, k);
    c.rig.position.y = bob; c.rig.position.x = shake; c.rig.rotation.x = lerp(c.rig.rotation.x, lean, k);
    c.g.position.set(x, y, z); c.g.rotation.y = ry;
    c.phone.visible = c.pscr.visible = p.arm === 'phone'; c.cup.visible = p.arm === 'coffee';
    const err = a.state === 'error' && !a.phone; const bagOn = a.state !== 'error' && (a.state === 'blocked' || !!a.wait);   // the paper bag: stuck or waiting on a human; the sirens win
    c.sirenR.visible = c.sirenB.visible = err; for (const h of c.hat) h.visible = !err && !bagOn; for (const h of c.crown) h.visible = err; for (const h of c.bag) h.visible = bagOn;
    if (err) { const on = Math.sin(rt * 14) > 0; c.sirenR.material.color.set(on ? '#ff3b5c' : '#5a1020'); c.sirenB.material.color.set(on ? '#1a2a6a' : '#3b6bff'); }
    const ringC = a.phone ? (a.phone.kind === 'reply' ? REPLY_C : PHONE_C) : STATE[a.state].c;
    c.ring.material.color.set(ringC); c.ring.material.opacity = a.state === 'error' ? 0.5 + 0.5 * Math.sin(rt * 10) : 0.9;
    c.ring.scale.setScalar(mode === 'follow' && followName === a.name ? 1.35 : 1);
    c.beacon.visible = c.orb.visible = far;
    a.rpos = new THREE.Vector3(x, y, z);
  }
  updateMarker();
}

// ---------------------------------------------------------------- calls: 3D arcs (call = pink, reply = cyan)
function callGfx(c) {
  if (c.gfx) return c.gfx;
  const col = c.kind === 'call' ? PHONE_C : REPLY_C, N = 48;
  const geo = new THREE.BufferGeometry(); geo.setAttribute('position', new THREE.BufferAttribute(new Float32Array((N + 1) * 3), 3));
  const line = new THREE.Line(geo, new THREE.LineDashedMaterial({ color: col, dashSize: 0.7, gapSize: 0.45, transparent: true, depthTest: false }));
  line.renderOrder = 10; scene.add(line);
  const solid = new THREE.Line(geo, new THREE.LineBasicMaterial({ color: col, transparent: true, depthTest: false })); solid.renderOrder = 10; scene.add(solid);
  const pk = new THREE.Mesh(new THREE.SphereGeometry(0.55, 14, 10), new THREE.MeshBasicMaterial({ color: col, depthTest: false, transparent: true })); pk.renderOrder = 11; scene.add(pk);
  const halo = new THREE.Mesh(new THREE.SphereGeometry(1.0, 14, 10), new THREE.MeshBasicMaterial({ color: col, transparent: true, opacity: 0.3, depthTest: false })); halo.renderOrder = 11; pk.add(halo);
  const dots = []; for (let k = 0; k < 4; k++) { const d = new THREE.Mesh(new THREE.SphereGeometry(0.2, 8, 6), new THREE.MeshBasicMaterial({ color: '#ffffff', depthTest: false, transparent: true })); d.renderOrder = 11; scene.add(d); dots.push(d); }
  const lbl = document.createElement('div'); lbl.className = 'cl'; lbl.style.setProperty('--c', col); labelsEl.appendChild(lbl);
  return (c.gfx = { line, solid, pk, dots, lbl, N, col, curve: new THREE.QuadraticBezierCurve3(new THREE.Vector3(), new THREE.Vector3(), new THREE.Vector3()) });
}
function disposeCallGfx(c) {
  if (!c.gfx) return; const g = c.gfx;
  for (const o of [g.line, g.solid, g.pk, ...g.dots]) { scene.remove(o); o.geometry.dispose?.(); }
  g.lbl.remove(); c.gfx = null;
}
const _v = {};
function renderCalls() {
  for (const c of calls) {
    if (!c.from.spawned || !c.to.spawned) continue;
    const g = callGfx(c);
    const A = (c.from.rpos || agentPos(c.from)).clone(), B = (c.to.rpos || agentPos(c.to)).clone(); A.y += 2.6; B.y += 2.6;
    const mid = A.clone().add(B).multiplyScalar(0.5), len = A.distanceTo(B);
    const side = new THREE.Vector3(B.z - A.z, 0, -(B.x - A.x)); if (side.lengthSq() < 0.01) side.set(1, 0, 0); side.normalize();
    mid.addScaledVector(side, (c.kind === 'call' ? 1 : -1) * Math.min(8, 2 + len * 0.15)); mid.y += 3 + len * 0.25; mid.z += 4;
    g.curve.v0.copy(A); g.curve.v1.copy(mid); g.curve.v2.copy(B);
    const el = simTime - c.start; let prog = 1, alpha = 1;
    if (c.phase === 'dial') prog = clamp(el / DIAL, 0, 1);
    if (c.phase === 'end') alpha = clamp(1 - (simTime - c.endAt) / 1100, 0, 1);
    const pos = g.line.geometry.attributes.position; const n = Math.max(1, Math.round(g.N * prog));
    for (let k = 0; k <= g.N; k++) { const p = g.curve.getPoint(Math.min(k, n) / g.N); pos.setXYZ(k, p.x, p.y, p.z); }
    pos.needsUpdate = true; g.line.geometry.setDrawRange(0, n + 1); g.line.computeLineDistances();
    const dashed = c.phase === 'dial' || c.phase === 'ring';
    g.line.visible = dashed; g.solid.visible = !dashed;
    g.line.material.opacity = alpha * (c.phase === 'ring' ? 0.45 + 0.55 * Math.abs(Math.sin(rt * 8)) : 1);
    g.line.material.dashSize = 0.7; g.line.material.gapSize = 0.45; g.solid.material.opacity = alpha;
    const talk = c.phase === 'talk';
    g.pk.visible = talk; for (const d of g.dots) d.visible = talk;
    if (talk) {
      const tt = clamp((simTime - c.start - PICK) / (HANG - PICK), 0, 1); g.pk.position.copy(g.curve.getPoint(tt)); g.pk.children[0].scale.setScalar(1 + Math.sin(rt * 12) * 0.2);
      g.dots.forEach((d, k) => d.position.copy(g.curve.getPoint((rt * 0.7 + k / 4) % 1)));
    }
    // mid label in screen space
    const L = g.curve.getPoint(0.5).project(camera);
    const sx = (L.x + 1) / 2 * innerWidth, sy = (1 - L.y) / 2 * innerHeight;
    const txt = (c.kind === 'call' ? 'CALL' : 'REPLY') + (c.phase === 'ring' ? ' · RINGING…' : c.phase === 'dial' ? ' · DIALING' : c.phase === 'talk' ? ' · ' + (c.ev.task || 'connected') : ' · ENDED');
    if (g.lbl.textContent !== txt) g.lbl.textContent = txt;
    g.lbl.style.display = L.z < 1 && lod !== 'far' ? 'block' : 'none';
    g.lbl.style.opacity = alpha; g.lbl.style.transform = `translate(${sx}px,${sy}px) translate(-50%,-50%)`;
  }
}

// ---------------------------------------------------------------- world-anchored DOM labels (+ speech bubbles without overlap)
const labelsEl = $('#labels');
// The waiting list (server-computed, one entry per pending row; no question id on this wire): the chip counts all of it.
function waitingTotal() {
  const n = LIVE.stats && LIVE.stats.waiting_human;
  return MODE === 'live' && typeof n === 'number' ? n + (LIVE.stats.waiting_overflow ? '+' : '') : totals.blocked || 0;
}
function setQueue(list) {
  LIVE.queue = Array.isArray(list) ? list : [];
  LIVE.queueSince = new Map();
  try { if (drawer.current && drawer.current.kind === 'waiting') drawer.open('waiting', ''); } catch { /* the drawer is not built yet */ }   // an answered row leaves the open list
  for (const e of LIVE.queue) { const t = Date.parse(e.since); if (t && (!LIVE.queueSince.has(e.occ) || t < LIVE.queueSince.get(e.occ))) LIVE.queueSince.set(e.occ, t); }
}
function parkedDays(occ) { const t = LIVE.queueSince && LIVE.queueSince.get(occ); return t ? Math.max(1, Math.floor((Date.now() - t) / 86400000)) : 1; }
function badgeHTML(a) {
  if (a.phone) {
    const m = a.phone.mode, rep = a.phone.kind === 'reply';
    return `<div class="badge phone ${m === 'ringing' ? 'ringing' : m === 'calling' ? 'calling' : ''} ${rep ? 'reply' : ''}">${svg(rep && m !== 'ringing' ? 'reply' : 'call')}</div>`;
  }
  if (a.route.length) return `<div class="badge walk">${svg('walk')}</div>`;
  switch (a.state) {
    case 'working': { const ti = toolInfo(a.tool); return `<div class="badge working ${rt - a.resultRt < 2.2 ? 'result' : ''}">${svg(ti.icon)}<span class="tl">${rt - a.resultRt < 2.2 ? 'RESULT' : ti.short}</span></div>`; }
    case 'thinking': return '<div class="badge thinking"><i></i><i></i><i></i></div>';
    case 'reconnecting': return '<div class="badge reconnecting"><i></i><i></i><i></i></div>';
    case 'blocked': return `<div class="badge blocked">${svg('hourglass')}</div>`;
    case 'parked': return `<div class="badge parked">${svg('hourglass')}<span class="tl">${parkedDays(a.name)}d</span></div>`;
    case 'error': return '<div class="badge error"><i></i><i></i></div>';
    case 'done': return '<div class="badge done"></div>';
    default: return `<div class="badge idle">${svg(a.idleVar === 'lounge' ? 'lounge' : a.idleVar === 'coffee' ? 'coffee' : 'phone')}</div>`;
  }
}
function statusOf(a) {
  if (a.phone) return { label: a.phone.mode === 'ringing' ? 'RINGING' : a.phone.mode === 'calling' ? 'DIALING' : 'ON CALL', c: a.phone.kind === 'reply' ? REPLY_C : PHONE_C, heat: 2 };
  if (a.route.length) return { label: a.inLift || (a.route[0] && a.route[0].t === 'lift') ? 'ELEVATOR' : 'WALKING', c: STATE[a.state].c, heat: STATE[a.state].heat };
  if (a.chat) return { label: 'CHATTING', c: STATE.idle.c, heat: 0 };
  return { label: STATE[a.state].label, c: STATE[a.state].c, heat: STATE[a.state].heat };
}
function ensureLabel(a) {
  if (a.label) return;
  const el = document.createElement('div'); el.className = 'al'; el.onclick = () => { setMode('follow', a.name); toast(`Following ${dispOf(a.name)}`); };
  labelsEl.appendChild(el); a.label = el; a.lkey = '';
  const b = document.createElement('div'); b.className = 'bub'; labelsEl.appendChild(b); a.bub = b; a.bkey = '';
  const l = document.createElement('div'); l.className = 'bubleader'; labelsEl.appendChild(l); a.lead = l;
}
let _p = null;
// Where the pointer is over the page (label tidying reads it to keep the hovered agent's full tag).
const PTR = { x: -1e4, y: -1e4 };
addEventListener('pointermove', (e) => { PTR.x = e.clientX; PTR.y = e.clientY; }, { passive: true });
// The "needs attention" chip: errored agents get no tag each, they are counted here (click: follow the nearest one).
let attnEl = null, attnIds = [], attnKey = '';
function updateAttention(att) {
  if (!attnEl) {
    attnEl = document.createElement('div'); attnEl.id = 'attn'; attnEl.className = 'attn'; labelsEl.appendChild(attnEl);
    attnEl.onclick = () => { if (!attnIds.length) return; const i = Math.max(0, attnIds.indexOf(followName)) + (attnIds.includes(followName) ? 1 : 0); const id = attnIds[i % attnIds.length]; setMode('follow', id); toast(`Following ${dispOf(id)}`); };
  }
  attnIds = att.ids;
  const key = String(att.n);
  if (key !== attnKey) { attnKey = key; attnEl.style.display = att.n ? 'block' : 'none'; attnEl.innerHTML = `<b>!</b> NEEDS ATTENTION <i>${att.n}</i>`; }
}
function updateLabels() {
  if (!_p) _p = new THREE.Vector3();
  const Wd = innerWidth, Hd = innerHeight, bubs = [], tags = [];
  // pass 1: where every drawn agent's label would sit, then one plan for the frame (who keeps a full tag, who is grouped or faded)
  const items = [], where = new Map();
  for (const a of agents.values()) {
    if (!a.spawned || !a.rpos || agentHidden(a)) continue;
    _p.copy(a.rpos); _p.y += lod === 'far' ? 3.2 : 2.55; _p.project(camera);
    const x = (_p.x + 1) / 2 * Wd, y = (1 - _p.y) / 2 * Hd;
    if (_p.z >= 1 || x < -80 || x > Wd + 80 || y < -80 || y > Hd + 80) continue;
    where.set(a, { x, y });
    items.push({ id: a.name, kind: dispOf(a.name), state: a.state, x, y, dist: camera.position.distanceTo(a.rpos), selected: mode === 'follow' && followName === a.name });
  }
  const plan = planLabels(items, PTR, lod === 'far' ? { maxFull: 0 } : {});
  updateAttention(attention(items));
  for (const a of agents.values()) {
    ensureLabel(a);
    const el = a.label;
    const pos = where.get(a), pl = pos && plan.get(a.name);
    if (!pos || !pl || pl.mode === 'hidden') { el.style.display = 'none'; a.bub.style.display = 'none'; a.lead.style.display = 'none'; continue; }
    const { x, y } = pos;
    el.style.display = 'flex';
    const st = statusOf(a), followed = mode === 'follow' && followName === a.name;
    const dn = dispOf(a.name), tg = (a.lk && a.lk.tag) || '', pin = pl.mode !== 'full';   // the followed / hovered one keeps its full label in every view
    el.style.opacity = pin ? String(pl.opacity) : '';
    const key = pin ? `${pl.mode}|${pl.count}|${dn}` : [badgeHTML(a), st.label, st.c, st.heat, followed, lod, a.runs || 0, dn, tg].join('|');
    if (key !== a.lkey) {
      a.lkey = key; a.lw = 0;
      if (pin) {
        const cnt = pl.count > 1 ? `<span class="cnt">×${pl.count}</span>` : '';
        el.className = 'al pin' + (pl.mode === 'attn' ? ' attn-pin' : '') + (pl.mode === 'group' ? ' grp' : '');
        el.style.setProperty('--c', pl.mode === 'attn' ? STATE.error.c : a.color);
        el.innerHTML = `<div class="pinb">${pl.mode === 'attn' ? '!' : esc(dn[0])}${cnt}</div>`;
      }
      else {
        el.className = 'al' + (followed ? ' sel' : '') + (st.heat >= 3 ? ' hot' : '');
        el.style.setProperty('--c', a.color);
        let stars = ''; if (st.heat > 0) { stars = '<div class="st5">'; for (let k = 0; k < 5; k++) stars += starSvg(k < st.heat); stars += '</div>'; }
        a.lw = 0; el.innerHTML = badgeHTML(a) + `<div class="tag">${tg ? `<span class="nn"><span class="n tg">${esc(tg)}</span><span class="n n2">${esc(dn)}${a.runs > 1 ? `<b class="rc">×${a.runs}</b>` : ''}</span></span>` : `<span class="n">${esc(dn)}${a.runs > 1 ? `<b class="rc">×${a.runs}</b>` : ''}</span>`}<span class="s" style="color:${st.c}">${st.label}</span></div>` + stars;
      }
    }
    const dist = camera.position.distanceTo(a.rpos), sc = lod === 'far' ? 1 : clamp(46 / Math.max(10, dist), 0.62, 1.08);
    el.style.transform = `translate(${x}px,${y}px) translate(-50%,-100%) scale(${sc})`;
    if (!a.lw) { a.lw = el.offsetWidth; a.lh = el.offsetHeight; }
    tags.push({ a, x: x - a.lw * sc / 2, y: y - a.lh * sc, w: a.lw * sc, h: a.lh * sc });
    // speech bubble (anchored above the label, laid out below to avoid overlaps)
    const quiet = lod === 'far' || (lod === 'mid' && synth.length > 0);   // crowd view: only calls / trouble talk
    const b = !pin && a.bubble && simTime < a.bubble.until && (!quiet || a.phone || a.state === 'error' || a.state === 'blocked') ? a.bubble : null;
    if (!b) { a.bub.style.display = 'none'; a.lead.style.display = 'none'; continue; }
    const bk = b.text + '|' + b.kind;
    if (bk !== a.bkey) { a.bkey = bk; const col = b.kind === 'reply' ? REPLY_C : b.kind === 'call' ? PHONE_C : a.color; a.bub.style.setProperty('--c', col); a.bub.className = 'bub' + (b.kind ? ' lead' : ''); a.bub.innerHTML = `${b.text.startsWith(dispOf(a.name)) ? '' : `<span class="who">${esc(dispOf(a.name))}</span>`}${esc(b.text.length > 60 ? b.text.slice(0, 58) + '…' : b.text)}`; a.bub.style.display = 'block'; a.bw = a.bub.offsetWidth; a.bh = a.bub.offsetHeight; }
    a.bub.style.display = 'block'; a.bub.style.opacity = clamp((b.until - simTime) / 400, 0, 1);
    const labelH = (lod === 'far' ? 22 : 58) * sc;
    bubs.push({ a, ax: x, ay: y - labelH - 8, w: a.bw || 160, h: a.bh || 24, pri: b.at });
  }
  // greedy de-overlap: newest bubble keeps its anchor, older ones are pushed upward; leader lines show the owner
  // other agents' name tags are obstacles too, so a bubble never covers someone else's label
  bubs.sort((p, q) => q.pri - p.pri);
  const placed = [];
  for (const B of bubs) {
    let bx = clamp(B.ax - B.w / 2, 6, Wd - B.w - 6), by = B.ay - B.h;
    const obst = placed.concat(tags.filter((t) => t.a !== B.a), clusterRects);
    for (let guard = 0; guard < 16; guard++) {
      const hit = obst.find((r) => bx < r.x + r.w + 4 && bx + B.w + 4 > r.x && by < r.y + r.h + 4 && by + B.h + 4 > r.y);
      if (!hit) break; by = hit.y - B.h - 6;
    }
    placed.push({ x: bx, y: by, w: B.w, h: B.h });
    const tx = clamp(B.ax - bx, 10, B.w - 10);
    B.a.bub.style.setProperty('--tx', tx + 'px');
    B.a.bub.style.transform = `translate(${bx}px,${by}px)`;
    const gap = B.ay - (by + B.h);
    if (gap > 8) { B.a.lead.style.display = 'block'; B.a.lead.style.height = gap + 'px'; B.a.lead.style.transform = `translate(${B.ax}px,${by + B.h + 2}px)`; }
    else B.a.lead.style.display = 'none';
  }
}
// room clusters: head count + state bar per room for the crowd
const clusterEls = new Map(), clusterRects = [];   // last frame's cluster pill rects, obstacles for speech bubbles
function updateClusters() {
  clusterRects.length = 0;
  const show = synth.length && (heatOn || lod !== 'near');
  for (const B of BLD) for (const r of B.lv) for (let w = 0; w < 2; w++) {
    const k = B.ix + ':' + r.i + ':' + w; let el = clusterEls.get(k);
    const o = roomStats[k];
    if (!show || !o || o.n < 2 || r.i > B.slice()) { if (el) el.style.display = 'none'; continue; }
    if (!el) { el = document.createElement('div'); el.className = 'cluster'; labelsEl.appendChild(el); clusterEls.set(k, el); }
    const R = B.rooms[w]; _p.set(B.org.x + (R.x0 + R.x1) / 2, B.levelY(r.i) + r.h - 0.9, B.org.z + B.hz - 1).project(camera);
    if (_p.z >= 1) { el.style.display = 'none'; continue; }
    const tr = troubleOf(o), key = [o.n, o.idle, o.working, o.thinking, o.blocked, o.parked, o.error, o.done, tr > 0.6, tr > 0.25].join(',');
    if (el._k !== key) {
      el._k = key; el._w = 0;
      el.innerHTML = `${tr > 0.25 ? `<span class="warn ${tr > 0.6 ? 'err' : 'blk'}"></span>` : ''}${o.n} AGENTS<div class="bar">${STATES.map((s) => `<i style="width:${(o[s] / o.n * 100).toFixed(1)}%;background:${STATE[s].c}"></i>`).join('')}</div>`;
    }
    if (el.style.display !== 'block') { el.style.display = 'block'; el._w = 0; }
    if (!el._w) { el._w = el.offsetWidth; el._h = el.offsetHeight; }
    const cx = (_p.x + 1) / 2 * innerWidth, cy = (1 - _p.y) / 2 * innerHeight;
    el.style.transform = `translate(${cx}px,${cy}px) translate(-50%,-50%)`;
    clusterRects.push({ x: cx - el._w / 2, y: cy - el._h / 2, w: el._w, h: el._h });
  }
}

// ---------------------------------------------------------------- 3D effects (confetti, sparks, smoke)
let fxR = mulberry(1);
const fxList = [], FX_MAX = 240;   // hard cap on live particles: at live/stress event rates they would otherwise pile up
function fx(kind, a, id) {
  if (!liveFX || !scene || fxList.length > FX_MAX) return;
  if (MODE !== 'demo' && agentHidden(a)) return;
  const p = agentPos(a);
  fxR = mulberry(hashStr(String(id || kind)));   // the burst is a function of the event's id: every tab draws the same one
  if (kind === 'confetti') burst(p, SHIRTS, 70, 5.5, 1.8);
  else if (kind === 'sparks') burst(p.clone().setZ(p.z + 1.4), ['#fde047', '#3ddc84', '#40e0ff'], 18, 2.2, 0.9);
  else if (kind === 'smoke') for (let k = 0; k < 10; k++) {
    const m = new THREE.Mesh(BOX, new THREE.MeshLambertMaterial({ color: k % 2 ? '#ff3b5c' : '#57534e', transparent: true, opacity: 0.85 })); m.scale.setScalar(0.5);
    m.position.set(p.x + (fxR() - 0.5), p.y + 2.3, p.z + (fxR() - 0.5)); scene.add(m); let life = 1.6 + k * 0.12;
    fxList.push({ obj: m, update(dt) { life -= dt; m.position.y += dt * 1.3; m.scale.multiplyScalar(1 + dt * 0.6); m.material.opacity = Math.max(0, life / 2); return life > 0; } });
  }
}
function burst(p, colors, n, power, yOff) {
  const floorY = p.y + 0.05;
  for (let k = 0; k < n; k++) {
    const col = colors[k % colors.length], m = new THREE.Mesh(BOX, mat(col, { emissive: col, emissiveIntensity: 0.5 })); const s = 0.12 + fxR() * 0.14; m.scale.set(s, s * 0.4, s);
    m.position.set(p.x, p.y + yOff + 1, p.z); scene.add(m);
    const v = new THREE.Vector3((fxR() - 0.5) * power, 2 + fxR() * power, (fxR() - 0.5) * power); let life = 1.6 + fxR() * 1;
    fxList.push({ obj: m, update(dt) { life -= dt; v.y -= 9 * dt; m.position.addScaledVector(v, dt); m.rotation.x += dt * 7; m.rotation.z += dt * 5; if (m.position.y < floorY) { m.position.y = floorY; v.set(0, 0, 0); } return life > 0; } });
  }
}
function updateFx(dt) { for (let k = fxList.length - 1; k >= 0; k--) if (!fxList[k].update(dt)) { scene.remove(fxList[k].obj); fxList.splice(k, 1); } }

// ---------------------------------------------------------------- minimap (round, front elevation of the tower)
const mm = $('#minimap'), mctx = mm.getContext('2d');
const MM = { sc: 0, ox: 0, oy: 0 };
// The minimap, the floor list and the heat read the building under the camera (viewIx): the one whose footprint the camera target is in,
// else the nearest. It switches as the camera moves between buildings.
let viewIx = 0;
function pickView(p = cam.t) {
  let best = 0, bd = Infinity;
  for (const B of BLD) {
    const dx = Math.max(Math.abs(p.x - B.org.x) - B.hx, 0), dz = Math.max(Math.abs(p.z - B.org.z) - B.hz, 0), d = dx * dx + dz * dz;
    if (d < bd - 1e-6) { bd = d; best = B.ix; }
  }
  return best;
}
function drawMinimap() {
  const B = bld(viewIx), BW2 = 2 * B.hx, S = mm.width, c = mctx, fh = B.levels[0].h;
  c.setTransform(1, 0, 0, 1, 0, 0); c.clearRect(0, 0, S, S);
  c.save(); c.beginPath(); c.arc(S / 2, S / 2, S / 2, 0, 7); c.clip();
  const bg = c.createRadialGradient(S / 2, S / 2, 10, S / 2, S / 2, S / 2); bg.addColorStop(0, '#24124a'); bg.addColorStop(1, '#0d0a24'); c.fillStyle = bg; c.fillRect(0, 0, S, S);
  const totalH = B.levelY(B.top) - B.levelY(0) + fh + 8, sc = (S * 0.8) / Math.max(BW2 + 26, totalH);
  const ox = S / 2, oy = S / 2 + (B.levelY(B.top / 2) + 2) * sc; MM.sc = sc; MM.ox = ox; MM.oy = oy; MM.B = B;
  const m = (x, y) => [ox + x * sc, oy - y * sc];
  c.strokeStyle = 'rgba(255,255,255,.05)'; c.lineWidth = 1; for (let k = 0; k < S; k += 22) { c.beginPath(); c.moveTo(k, 0); c.lineTo(k, S); c.moveTo(0, k); c.lineTo(S, k); c.stroke(); }
  const [, gy] = m(0, 0);
  c.fillStyle = 'rgba(27,111,168,.45)'; c.fillRect(0, gy - 30, S, 30);
  c.fillStyle = '#2a1430'; c.fillRect(0, gy, S, S - gy); c.fillStyle = '#f4d6b8'; c.fillRect(0, gy - 2, S, 3);
  let maxN = 1; for (const k in roomStats) maxN = Math.max(maxN, roomStats[k].n);
  const sl = B.slice();
  for (const L of B.levels) {
    const [bx, by] = m(-B.hx, B.levelY(L.i) + L.h), h = L.h * sc;
    c.fillStyle = L.i > sl ? 'rgba(255,255,255,.03)' : L.i === sl && sl !== B.top ? 'rgba(255,79,163,.45)' : 'rgba(255,255,255,.08)';
    c.fillRect(bx, by, BW2 * sc, h - 2);
    for (let w = 0; w < 2; w++) {
      const o = roomStats[B.ix + ':' + L.i + ':' + w]; if (!o || L.i > sl) continue;
      const tr = troubleOf(o), d = o.n / maxN, R = B.rooms[w];
      c.fillStyle = rgba(tr > 0.4 ? '#ff3b5c' : '#2ee6d6', 0.1 + d * 0.5); c.fillRect(ox + R.x0 * sc, by + 1, (R.x1 - R.x0) * sc, h - 4);
    }
    c.fillStyle = '#ffe8f3'; c.font = 'bold 13px system-ui'; c.textAlign = 'right'; c.textBaseline = 'middle'; c.fillText(L.code, bx - 5, by + h / 2);
  }
  c.strokeStyle = '#ff6ec7'; c.lineWidth = 2; const [tx0, ty0] = m(-B.hx, B.levelY(B.top) + 1.4); c.strokeRect(tx0, ty0, BW2 * sc, (B.levelY(B.top) + 1.4 - B.levelY(0)) * sc);
  c.fillStyle = 'rgba(255,209,102,.5)'; { const [ex, ey] = m(B.carX, B.levelY(B.top)); c.fillRect(ex - 3, ey, 6, (B.levelY(B.top) - B.levelY(0)) * sc); }
  for (const cl of calls) {
    if (!cl.from.spawned || !cl.to.spawned || (cl.from.b | 0) !== B.ix || (cl.to.b | 0) !== B.ix) continue;
    const [ax, ay] = m(cl.from.x, B.levelY(cl.from.lf) + 1), [bx, by] = m(cl.to.x, B.levelY(cl.to.lf) + 1);
    c.strokeStyle = cl.kind === 'call' ? PHONE_C : REPLY_C; c.lineWidth = 2; c.setLineDash([4, 3]); c.beginPath(); c.moveTo(ax, ay); c.lineTo(bx, by); c.stroke(); c.setLineDash([]);
  }
  for (const a of agents.values()) {
    if (!a.spawned || (a.b | 0) !== B.ix) continue;   // the minimap draws the building under the camera
    const [x, y] = m(a.x, B.levelY(a.lf) + 1.2), hot = a.state === 'error' || a.state === 'blocked';
    if (hot && Math.sin(rt * 10) > 0) { c.fillStyle = rgba(STATE[a.state].c, 0.5); c.beginPath(); c.arc(x, y, 11, 0, 7); c.fill(); }
    c.fillStyle = a.color; c.beginPath(); c.arc(x, y, 6, 0, 7); c.fill();
    c.strokeStyle = mode === 'follow' && followName === a.name ? '#fff' : '#1b0830'; c.lineWidth = 2; c.stroke();
  }
  // camera target + view direction
  const flying = mode === 'fly' || mode === 'walk', T = mode === 'walk' && walkS ? { x: walkS.pos.x, y: walkS.pos.y + 1.2 } : flying ? camera.position : cam.t;   // FLY: the marker is the camera itself, WALK the character; small, pointing where it looks
  const [cx, cy] = m(T.x - B.org.x, T.y), vr = flying ? 12 : clamp(cam.dist * sc * 0.25, 10, 60), ys = flying ? -1 : 1;
  c.strokeStyle = '#fff'; c.lineWidth = 2; c.beginPath(); c.arc(cx, cy, vr, 0, 7); c.stroke();
  c.beginPath(); c.moveTo(cx, cy); c.lineTo(cx + ys * Math.sin(cam.yaw) * vr, cy - Math.cos(cam.yaw) * vr * 0.3); c.stroke();
  c.restore();
  c.fillStyle = '#ffd166'; c.beginPath(); c.moveTo(S / 2, 8); c.lineTo(S / 2 - 8, 22); c.lineTo(S / 2 + 8, 22); c.fill();
}
mm.addEventListener('click', (e) => {
  const B = MM.B || bld(0), r = mm.getBoundingClientRect(), px = (e.clientX - r.left) * (mm.width / r.width), py = (e.clientY - r.top) * (mm.height / r.height);
  const wx = (px - MM.ox) / MM.sc, wy = (MM.oy - py) / MM.sc;
  const i = clamp(Math.floor(B.lvlOfY(wy)), 0, B.top);
  focusFloor(i, B.ix); if (fly) fly.t.x = B.org.x + clamp(wx, -B.hx, B.hx);
});

// ---------------------------------------------------------------- DOM HUD (roster, log, missions, phones, ticker, floors)
editor = createEditor({
  store: lookStore, defaultsOf: castOf, resolveLook,
  isLive: () => MODE === 'live',
  setDraft: (slug, profile) => { if (profile) DRAFTS.set(slug, profile); else DRAFTS.delete(slug); applyLooks(); },
  save: (slug, profile) => saveLook(slug, profile, applyLooks),
  reset: (slug) => resetLook(slug, applyLooks),
  preview: renderLookPreview,
});
// The drawer found nothing left to show or do for this session/agent: drop its avatar remnants and selection, then say so once the panel closed.
function sessionGone(kind, id, closed, how = '') {
  if (kind === 'session' && how === 'dismiss') {   // the person asked for it: one plain line, never the "left the office" one
    const disp = followDisp && followName === id ? followDisp : dispOf(id);
    const a = agents.get(id);   // walks out like any departure; an avatar already walking (the agent_home event came first) is left alone
    if (LIVE.roster.has(id)) leaveOcc(id, false); else if (a && !a.leaving) { finishLeave(a); refreshTags(); }
    if (followName === id) { if (mode === 'follow') setMode('free'); if (mode !== 'fly' && mode !== 'walk') followName = ''; }
    toast(dismissedMessage(disp));
    return;
  }
  if (kind === 'session') {
    const a = agents.get(id);   // roster entry and avatar are independent: an exiting avatar outlives its roster entry
    if (LIVE.roster.has(id)) leaveOcc(id, true); else if (a) { finishLeave(a); refreshTags(); }
    if (followName === id) { followLost(); if (mode !== 'fly' && mode !== 'walk') followName = ''; }
  }
  if (closed) toast('Session finished');
}
const drawer = createDrawer($('#drawer'), { editor, onGone: sessionGone });
if (BROADCAST) { drawer.open = () => {}; drawer.recheck = () => {}; }
const rosterEl = $('#roster'), logList = $('#logList'), followSel = $('#followSel');
const rosterCards = new Map();
function rosterAdd(a) {
  if (rosterCards.has(a.name)) return;
  const el = document.createElement('div'); el.className = 'card';
  el.innerHTML = `<div class="bar" style="background:${a.color}"></div><div><div class="nm"><span class="dn">${esc(dispOf(a.name))}</span><small>${esc(a.role)}</small></div><div class="tk"></div></div><div><div class="st"></div><div class="stars"></div><button class="rc run" title="Open this agent's runs"></button><button class="rc q" title="Waiting for a human">?</button></div>`;
  el.addEventListener('click', () => { setMode('follow', a.name); if (MODE === 'live' && LIVE.roster.has(a.name)) drawer.open('session', a.name, '', a.slug); });
  el.querySelector('.rc.run').addEventListener('click', (e) => { e.stopPropagation(); drawer.open('agent', a.slug); });
  el.querySelector('.rc.q').addEventListener('click', (e) => { e.stopPropagation(); drawer.open('waiting', ''); });
  rosterEl.appendChild(el); rosterCards.set(a.name, el); syncFollowOptions();
}
function syncFollowOptions() {
  const names = MODE === 'demo' ? [...agents.keys()] : LIVE.names, cur = [...followSel.options].map((o) => o.value + '|' + o.textContent).filter((x) => x !== '|\u2014');
  const want = names.map((n) => n + '|' + dispOf(n));
  if (want.join() !== cur.join()) followSel.innerHTML = '<option value="">&mdash;</option>' + names.map((n) => `<option value="${esc(n)}">${esc(dispOf(n))}</option>`).join('');
  followSel.value = mode === 'follow' ? followName : '';
}
function updateRoster() {
  for (const [n, el] of rosterCards) {
    const a = agents.get(n); if (!a) continue;
    const dnEl = el.querySelector('.dn'), dn = dispOf(a.name); if (dnEl && dnEl.textContent !== dn) dnEl.textContent = dn;
    const s = statusOf(a), st = el.querySelector('.st'), tk = el.querySelector('.tk'), stars = el.querySelector('.stars');
    if (st.textContent !== s.label) st.textContent = s.label; st.style.background = s.c;
    const t = `${(LEVELS[a.i] || LEVELS[TOP]).code} · ${a.task || (a.state === 'idle' ? 'off the clock' : '')}${a.tool ? ' · ' + a.tool : ''}`; if (tk.textContent !== t) tk.textContent = t;
    const L = MODE === 'live' ? LIVE.roster.get(n) : null, rc = el.querySelector('.rc.run'), qc = el.querySelector('.rc.q');
    rc.classList.toggle('on', !!(L && L.runs)); rc.textContent = L && L.runs ? `▶ ${L.runs}` : '';
    qc.classList.toggle('on', !!(L && (L.state === 'blocked' || L.state === 'parked')));
    const h = String(s.heat); if (stars.dataset.h !== h) { stars.dataset.h = h; let x = ''; for (let k = 0; k < s.heat; k++) x += starSvg(true); stars.innerHTML = x; }
  }
}
function logItemHTML(ev) {
  const T = TYPE[ev.type] || { label: ev.type, c: '#ccc' };
  const who = `<b>${esc(ev.who || ev.agent)}</b>${ev.target ? ' → <b>' + esc(ev.twho || ev.target) + '</b>' : ''}`;
  const when = ev.wall ? new Date(ev.wall).toTimeString().slice(0, 8) : fmtT(ev.t_ms).slice(0, 7);
  return `<span class="t">${when}</span><span class="ty" style="background:${T.c}">${T.label}</span><span class="tx">${who} ${esc(ev.text || '')}${ev.tool ? ' <i>[' + esc(ev.tool) + ']</i>' : ''}</span>`;
}
function appendLog(ev, scroll) {
  const li = document.createElement('li'); li.innerHTML = logItemHTML(ev);
  li.addEventListener('click', () => {
    if (MODE !== 'demo') { if (!agents.has(ev.agent) && LIVE.roster.has(ev.agent)) promote(ev.agent); }
    else seek(ev.t_ms + 1);
    const a = agents.get(ev.agent);
    if (mode === 'director') directorCut([ev.agent, ev.target].filter(Boolean));
    else if (a) { navigate(); flyTo({ t: agentPos(a).setY(agentPos(a).y + 1.4), dist: 28, pitch: 0.35, yaw: frontYaw(cam.yaw) }); sliceFor(a, Math.ceil(a.lf)); }
  });
  logList.appendChild(li);
  if (MODE !== 'demo') while (logList.children.length > LOG_MAX) logList.firstElementChild.remove();
  if (scroll) { markLatest(); logList.scrollTop = logList.scrollHeight; }
}
function markLatest() { logList.querySelectorAll('li.latest').forEach((l) => l.classList.remove('latest')); if (logList.lastElementChild) logList.lastElementChild.classList.add('latest'); logList.scrollTop = logList.scrollHeight; }

const missionEl = $('#mission'), missionQ = []; let missionBusy = false;
function mission(kind, title, sub, color) { if (!liveFX) return; missionQ.push({ kind, title, sub, color }); while (missionQ.length > 3) missionQ.shift(); pumpMission(); }
function pumpMission() {
  if (missionBusy || !missionQ.length) return;
  const m = missionQ.shift(); missionBusy = true;
  missionEl.innerHTML = `<div class="mk">${esc(m.kind)}</div><div class="mt" style="--c:${m.color}">${esc(m.title)}</div>${m.sub ? `<div class="ms">${esc(m.sub)}</div>` : ''}`;
  missionEl.className = 'show';
  setTimeout(() => { missionEl.className = 'hide'; setTimeout(() => { missionBusy = false; pumpMission(); }, 450); }, 2600);
}
const phonesEl = $('#phones');
function phonePop(o) {
  if (!liveFX) return;
  const d = document.createElement('div'); d.className = 'phone ' + (o.kind || '');
  d.innerHTML = `<div class="ph-top"><span>${esc(o.app)}</span><span>${clockStr()}</span></div><div class="ph-body"><div class="av" style="background:${o.color}">${esc(o.from[0])}</div><div><div class="ph-title">${esc(o.title)}</div><div class="ph-text">${esc(o.text || '')}</div></div></div>`;
  phonesEl.prepend(d); while (phonesEl.children.length > 3) phonesEl.lastChild.remove();
  setTimeout(() => d.classList.add('out'), 4300); setTimeout(() => d.remove(), 4800);
}
const tickEl = $('#tickText');
// What the first building is called: its `shell.sign`, else its `name`, else its id (the world file; nothing here names a tower).
function towerTitle() { const b = BLD[0]; return b ? String(b.shell.sign || b.name || b.id).toUpperCase() : 'THE AW OFFICE'; }
const welcome = () => `WELCOME TO ${towerTitle()} 3D — your agents, live from the rooftop to the vault`;
const tickItems = [welcome()];
let tickX = 0;
function tick(line) { if (!liveFX) return; tickItems.push('NEWS FLASH · ' + line); while (tickItems.length > 8) tickItems.shift(); }
function updateTicker(dt) {
  tickX -= dt * 70; const w = tickEl.offsetWidth;
  if (tickX < -w) { tickX = tickEl.parentElement.offsetWidth; tickEl.textContent = tickItems.join('   ///   '); }
  tickEl.style.transform = `translateX(${tickX}px)`;
}
tickEl.textContent = tickItems.join('   ///   ');
function refreshWelcome() {
  if (String(tickItems[0]).startsWith('WELCOME')) tickItems[0] = welcome();
  tickEl.textContent = tickItems.join('   ///   ');
}
function clockStr() { if (MODE !== 'demo') return new Date().toTimeString().slice(0, 5); const mins = 18 * 60 + 40 + Math.floor((simTime - START) / 1000); return String(Math.floor(mins / 60) % 24).padStart(2, '0') + ':' + String(mins % 60).padStart(2, '0'); }
const toastEl = $('#toast'); let toastT = 0;
function applyTowerName(name) {
  // textContent only: the name is a setting, never markup
  $('#towerName').textContent = name.toUpperCase(); $('#towerSub').textContent = '';
  document.title = `${name} — The AW Office`;
  if (W.signMat && W.signName !== name) {
    W.signName = name;
    const size = Math.max(36, Math.min(120, Math.floor(1000 / (name.length * 0.7))));
    if (W.signMat.map) W.signMat.map.dispose();
    W.signMat.map = neonTex(name.toUpperCase(), '#ffe8f3', '#ff2f92', { w: 1024, h: 180, size }); W.signMat.needsUpdate = true;
  }
}
let settleChoice = null;   // the open toastChoice, if any: any other toast cancels it so its caller is never left waiting
function toast(t, ms = 2200) { if (settleChoice) settleChoice(-1); toastEl.classList.remove('act'); toastEl.textContent = t; toastEl.classList.add('show'); clearTimeout(toastT); toastT = setTimeout(() => toastEl.classList.remove('show'), ms); }
// A toast with buttons (no browser dialogs: the office can run inside a frame). Resolves with the index of the one clicked, -1 on timeout.
function toastChoice(t, labels, ms = 12000) {
  return new Promise((res) => {
    if (settleChoice) settleChoice(-1);
    clearTimeout(toastT); toastEl.textContent = t + ' ';
    const done = (i) => { if (settleChoice !== done) return; settleChoice = null; clearTimeout(toastT); toastEl.classList.remove('show', 'act'); res(i); };
    settleChoice = done;
    labels.forEach((l, i) => { const b = document.createElement('button'); b.type = 'button'; b.className = 'tbtn'; b.textContent = l; b.addEventListener('click', () => done(i)); toastEl.append(b); });
    toastEl.classList.add('show', 'act'); toastT = setTimeout(() => done(-1), ms);
  });
}
const cleanup = createCleanup({
  canWrite: () => ME.canWrite,
  confirm: async (q) => (await toastChoice(q, ['Go', 'Cancel'])) === 0,
  say: (t) => toast(t, 4000),
  offerUndo: (t, undo) => toastChoice(t, ['Undo'], 15000).then((i) => { if (i === 0) undo(); }),
});

const floorsEl = $('#floors');
let FLOOR_GROUPS = null, floorsFor = -1;   // the group names per floor of the first building (live seating); the list is rebuilt when the view changes building
function buildFloors() {
  const B = bld(viewIx); floorsFor = B.ix;
  floorsEl.textContent = '';
  const all = document.createElement('button'); all.className = 'fl'; all.dataset.lvl = 'all'; all.innerHTML = `ALL<span class="nm">${B.ix ? 'WHOLE BUILDING' : 'WHOLE TOWER'} (0)</span>`;
  all.addEventListener('click', () => goHome(B.ix)); floorsEl.appendChild(all);
  for (const L of [...B.levels].reverse()) {
    const b = document.createElement('button'); b.className = 'fl'; b.dataset.lvl = L.i;
    b.innerHTML = `${esc(L.code)}<span class="alert"></span><span class="cnt"></span><span class="dens"><i style="width:0"></i></span><span class="nm">${esc(L.name.toUpperCase())}</span>`;
    b.addEventListener('click', () => focusFloor(L.i, B.ix)); floorsEl.appendChild(b);
  }
  relabelFloors(FLOOR_GROUPS);
}
function updateFloors() {
  const B = bld(viewIx), sl = B.slice();
  let maxN = 1; for (const k in floorStats) if (k.startsWith(B.ix + ':')) maxN = Math.max(maxN, floorStats[k].n);
  let activeLvl = null;
  if (mode === 'follow') { const a = agents.get(followName); if (a && (a.b | 0) === B.ix) activeLvl = a.i; }
  else if (mode === 'director' && focusList.length) { const a = agents.get(focusList[0]); if (a && (a.b | 0) === B.ix) activeLvl = a.i; }
  floorsEl.querySelectorAll('.fl').forEach((b) => {
    const v = b.dataset.lvl;
    if (v === 'all') { b.classList.toggle('sel', sl === B.top && mode === 'free'); return; }
    const i = Number(v), o = floorStats[B.ix + ':' + i] || blankStats();
    b.classList.toggle('sel', sl === i && sl !== B.top);
    b.style.opacity = i > sl ? 0.45 : 1;
    b.classList.toggle('active', activeLvl === i);
    b.querySelector('.dens i').style.width = (o.n / maxN * 100).toFixed(0) + '%';
    b.querySelector('.cnt').textContent = o.n ? o.n : '';
    b.querySelector('.alert').className = 'alert' + (o.error ? ' err' : o.blocked ? ' blk' : '');
  });
}
const heatEl = $('#heat'), starsEl = $('#stars'); let heatLast = -1;
function updateHUD() {
  $('#clock').textContent = clockStr();
  $('#roDuty').textContent = String(totals.n || 0).padStart(4, '0');
  $('#roWork').textContent = totals.working || 0; $('#roThink').textContent = totals.thinking || 0;
  $('#roBlock').textContent = waitingTotal(); $('#roErr').textContent = totals.error || 0; $('#roDone').textContent = shipped;
  $('#roLod').textContent = lod.toUpperCase();
  let h = 0; for (const a of agents.values()) if (a.spawned) h += a.state === 'error' ? 3 : a.state === 'blocked' ? 2 : 0;
  if (synth.length) h += Math.round(troubleOf(totals) * 3);
  h = Math.min(5, h);
  if (h !== heatLast) { heatLast = h; let x = ''; for (let k = 0; k < 5; k++) x += starSvg(k < h); starsEl.innerHTML = x; }
  heatEl.classList.toggle('flash', h >= 3);
  if (MODE === 'demo') $('#time').textContent = `${fmtT(simTime)} / ${fmtT(END)}`;
  else liveHUD();
  if (!scrubbing) scrub.value = simTime;
  $('#btnPlay').innerHTML = playing ? '<span class="ic-pause"></span>' : '<span class="ic-play"></span>';
  let lbl = mode === 'director' ? 'AUTO-DIRECTOR' : mode === 'follow' ? `FOLLOW · ${dispOf(followName).toUpperCase()}` : 'FREE CAM';
  { const VB = bld(viewIx); if (VB.slice() !== VB.top) lbl += ` · ${VB.levels[VB.slice()].code}`; }
  $('#mmLabel').textContent = lbl;
  { const v = pickView(); if (v !== viewIx) viewIx = v; if (floorsFor !== viewIx) buildFloors(); }
  updateRoster(); updateFloors();
}

// ---------------------------------------------------------------- controls
const scrub = $('#scrub'); let scrubbing = false;
scrub.addEventListener('input', () => { scrubbing = true; seek(Number(scrub.value)); });
scrub.addEventListener('change', () => { scrubbing = false; });
scrub.addEventListener('pointerup', () => { scrubbing = false; });
function buildTicks() {
  const ticks = $('#ticks'); ticks.innerHTML = '';
  for (const ev of EVENTS) { const i = document.createElement('i'); i.style.left = ((ev.t_ms - START) / (END - START) * 100) + '%'; i.style.background = (TYPE[ev.type] || { c: '#fff' }).c; i.title = `${fmtT(ev.t_ms)} ${ev.type} ${ev.agent}`; ticks.appendChild(i); }
  scrub.min = START; scrub.max = END;
}
function togglePlay() { if (MODE !== 'demo') return; if (!playing && simTime >= END) seek(START); playing = !playing; endHoldUntil = 0; }
function restart() { if (MODE !== 'demo') return; seek(START); playing = true; mission('REPLAY', towerTitle(), `${EVENTS.length} events · watch-only`, '#ff9fd0'); }
function initControls() {
  $('#btnPlay').addEventListener('click', togglePlay);
  $('#btnRestart').addEventListener('click', restart);
  $$('.speeds button').forEach((b) => b.addEventListener('click', () => { speed = Number(b.dataset.speed); $$('.speeds button').forEach((x) => x.classList.toggle('on', x === b)); }));
  $('#btnLoop').addEventListener('click', (e) => { loop = !loop; e.currentTarget.classList.toggle('on', loop); });
  $$('#toolbar .mode').forEach((b) => b.addEventListener('click', () => { if (b.dataset.mode === 'free') { setMode('free'); lastUserRt = rt; } else if (b.dataset.mode === 'fly') toggleFly(); else if (b.dataset.mode === 'walk') toggleWalk(); else setMode(b.dataset.mode); }));
  { const v = $('#btnView'); if (v) v.addEventListener('click', toggleWalkView); }
  followSel.addEventListener('change', () => { if (followSel.value) setMode('follow', followSel.value); else setMode('free'); });
  $('#btnHeat').addEventListener('click', toggleHeat);
  $('#crowdSel').addEventListener('change', (e) => {
    const n = Number(e.target.value); setCrowd(n);
    toast(n ? `${n.toLocaleString()} synthetic agents on duty — zoom out to see LOD + heat` : 'Crowd cleared');
    if (n >= 1000 && !heatOn) toggleHeat();
  });
  $('#skySel').addEventListener('change', (e) => { skyMode = e.target.value; });
  $('#btnCine').addEventListener('click', toggleCine);
  initFullscreen();
  initHud();
  $('#btnLog').addEventListener('click', () => toggleLog());
  $('#logClose').addEventListener('click', () => toggleLog(false));
  const helpEl = $('#help');
  $('#btnHelp').addEventListener('click', () => { helpEl.hidden = false; renderHelpPad(INPUT && INPUT.pad() && INPUT.pad().family); });
  $('#helpClose').addEventListener('click', () => { helpEl.hidden = true; });
  helpEl.addEventListener('click', (e) => { if (e.target === helpEl) helpEl.hidden = true; });
  // camera pad (press-and-hold repeats)
  $$('#campad button').forEach((b) => {
    let iv = null;
    const act = () => {
      const c = b.dataset.cam, vs = bld(viewIx).slice();
      if (c === 'home' || c === 'flup' || c === 'fldn') navigate(); else takeCamera();   // vs: the floor on screen, read before leaving follow restores the roof
      if ((mode === 'fly' || mode === 'walk') && (c === 'rotl' || c === 'rotr')) { const r = mode === 'fly' ? RIGS.fly : walkRig(), t = r.turn(mode === 'fly' ? flyS : walkS, c === 'rotl' ? 0.12 : -0.12, 0); if (mode === 'fly') flyS = t; else walkS = t; }
      else if (c === 'rotl') { cam.yaw += 0.12; fly = null; } else if (c === 'rotr') { cam.yaw -= 0.12; fly = null; }
      else if (c === 'in') zoomBy(0.85); else if (c === 'out') zoomBy(1.18); else if (c === 'home') goHome();
      else if (c === 'flup') focusFloor(clamp(vs + 1, 0, bld(viewIx).top), viewIx); else if (c === 'fldn') focusFloor(clamp(vs - 1, 0, bld(viewIx).top), viewIx);
      else if (c === 'peel') sliceOf(viewIx, vs - 1); else if (c === 'unpeel') sliceOf(viewIx, vs + 1);
    };
    const rep = ['rotl', 'rotr', 'in', 'out'].includes(b.dataset.cam);
    b.addEventListener('pointerdown', (e) => { e.preventDefault(); act(); if (rep) iv = setInterval(act, 90); });
    const stop = () => { clearInterval(iv); iv = null; }; b.addEventListener('pointerup', stop); b.addEventListener('pointerleave', stop); b.addEventListener('pointercancel', stop);
  });
  // pointer: drag pan, right/shift drag orbit, wheel/pinch zoom, click to follow
  const gest = createGestures({
    pan: (dx, dy) => { if (mode === 'walk') { walkS = walkRig().turn(walkS, -dx * 0.006, -dy * 0.005); return; } if (mode === 'fly') { flyS = RIGS.fly.turn(flyS, -dx * 0.006, -dy * 0.005); return; } if (mode !== 'free') takeCamera(); panScreen(dx, dy); },   // FLY: a drag looks
    orbit: (dx, dy, twist) => {
      if (mode === 'walk') { walkS = walkRig().turn(walkS, -dx * 0.006 - (twist || 0), -dy * 0.005); return; }
      if (mode === 'fly') { flyS = RIGS.fly.turn(flyS, -dx * 0.006 - (twist || 0), -dy * 0.005); return; }
      if (mode === 'director') takeCamera();
      cam.yaw -= dx * 0.006 + (twist || 0); cam.pitch = clamp(cam.pitch + dy * 0.005, PITCH_MIN, 1.45); if (fly) { fly.yaw = cam.yaw; fly.pitch = cam.pitch; }
    },
    zoom: (f) => { if (mode === 'director') takeCamera(); zoomBy(f); },
    tap: (x, y) => pick(x, y),
  });
  cvs.addEventListener('contextmenu', (e) => e.preventDefault());
  cvs.addEventListener('pointerdown', (e) => {
    try { cvs.setPointerCapture(e.pointerId); } catch (_) { /* pointer already gone */ }
    cvs.focus();
    gest.down(e.pointerId, e.clientX, e.clientY, { orbit: e.button === 2 || e.button === 1 || e.shiftKey });
  });
  cvs.addEventListener('pointermove', (e) => gest.move(e.pointerId, e.clientX, e.clientY));
  cvs.addEventListener('pointerup', (e) => gest.up(e.pointerId, e.clientX, e.clientY));
  cvs.addEventListener('pointercancel', (e) => gest.cancel(e.pointerId));
  cvs.addEventListener('lostpointercapture', (e) => gest.cancel(e.pointerId));
  addEventListener('blur', () => gest.reset());
  // iOS Safari ignores user-scalable=no: block its own page pinch / scroll / rubber-band over the canvas
  for (const t of ['gesturestart', 'gesturechange', 'gestureend']) document.addEventListener(t, (e) => e.preventDefault());
  cvs.addEventListener('touchmove', (e) => e.preventDefault(), { passive: false });
  cvs.addEventListener('wheel', (e) => { if (INPUT) INPUT.note('keyboard_mouse'); e.preventDefault(); if (mode === 'director') takeCamera(); zoomBy(Math.exp(e.deltaY * 0.0012)); }, { passive: false });
  addEventListener('keydown', (e) => {
    if (isTypingTarget(e.target)) return;
    if (e.target && e.target.closest && e.target.closest('#djChip, #djCtl')) return;   // the sound toggle / volume own their keys (Space activates the button natively)
    if (e.target && (e.target.tagName === 'SELECT' || e.target.tagName === 'INPUT') && e.key !== ' ') return;
    const k = e.key;
    if (mode === 'walk' && walkMenu) {   // the lift choice owns the arrows, confirm and cancel while it is open
      const up = k === 'ArrowUp' || k === 'w' || k === 'W' ? 1 : k === 'ArrowDown' || k === 's' || k === 'S' ? -1 : 0;
      if (up || k === 'i' || k === 'I' || k === 'Enter' || k === 'Escape') { e.preventDefault(); if (!e.repeat || up) walkMenuInput(up, k === 'i' || k === 'I' || k === 'Enter', k === 'Escape'); return; }
    }
    if (k === 'Shift') shiftDown = true;
    if (k === ' ') { e.preventDefault(); togglePlay(); return; }
    if (['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'w', 'a', 's', 'W', 'A', 'S', 'q', 'e', 'Q', 'E'].includes(k)) { keys.add(k.toLowerCase()); e.preventDefault(); return; }
    switch (k) {
      case 'd': case 'D': setMode('director'); toast('Auto-director on'); break;
      case 'g': case 'G': if (!e.repeat) cycleMode(); break;   // a held key must not toggle again
      case 'v': case 'V': if (mode === 'walk' && !e.repeat) toggleWalkView(); break;
      case 'i': case 'I': if (mode === 'walk' && !e.repeat) interactWalk(); break;
      case 'f': case 'F': { const names = [...agents.keys()]; if (!names.length) break; const i = (names.indexOf(followName) + 1) % names.length; setMode('follow', names[i]); toast(`Following ${dispOf(names[i])}`); break; }
      case 'Escape': setMode('free'); $('#help').hidden = true; break;
      case 'r': case 'R': restart(); break;
      case 'h': case 'H': toggleHeat(); break;
      case 'l': case 'L': toggleLog(); break;
      case 'c': case 'C': toggleCine(); break;
      case 'u': case 'U': if ($('#btnHud')) toggleHud(); break;   // no toggle on /broadcast/
      case '?': $('#help').hidden = !$('#help').hidden; break;
      case '+': case '=': takeCamera(); zoomBy(0.8); break;
      case '-': case '_': takeCamera(); zoomBy(1.25); break;
      case '0': goHome(); break;
      case 'x': case 'X': { const vs = bld(viewIx).slice(); takeCamera(); sliceOf(viewIx, vs - 1); break; }
      case 'z': case 'Z': { const vs = bld(viewIx).slice(); takeCamera(); sliceOf(viewIx, vs + 1); break; }
      case 'PageUp': { e.preventDefault(); const VB = bld(viewIx); focusFloor(clamp(VB.slice() + (VB.slice() === VB.top ? 0 : 1), 0, VB.top), viewIx); break; }
      case 'PageDown': { e.preventDefault(); const VB = bld(viewIx); focusFloor(clamp(VB.slice() - 1, 0, VB.top), viewIx); break; }
      default: break;
    }
  });
  addEventListener('keyup', (e) => { keys.delete(e.key.toLowerCase()); if (e.key === 'Shift') shiftDown = false; });
  addEventListener('keydown', () => { if (INPUT) INPUT.note('keyboard_mouse'); }, true);
  addEventListener('pointerdown', (e) => { if (INPUT) INPUT.note(e.pointerType === 'touch' ? 'touch' : 'keyboard_mouse'); }, true);
  addEventListener('blur', () => { keys.clear(); shiftDown = false; });
  addEventListener('resize', onResize);
}
const keys = new Set();
let shiftDown = false;   // Shift is not a camera key (Shift+drag orbits), so it is tracked beside keys: it only sprints in FLY
const PITCH_MIN = 0.1;   // keeps the camera above the horizon line, so a drag or a stick can never aim it at the sky
// ---- input layer (input.js): keyboard keys and a gamepad become named actions once per drawn frame; the camera reads actions, not devices.
// input.js and player.js load dynamically and only off /broadcast/: that page has no input, no player and no pad, and its relay serves only
// the broadcast module graph. Until they arrive (and on /broadcast/) the keyboard moves the camera through keyMove, exactly as before.
let INPUT = null, player = null, inbox = null, ACTIONS = [], actionName = () => '';
let MUTED = false;   // set by a `mute` command; nothing in the Office reads it yet (the server keeps muted_until)
const queuedCmds = [];   // commands that arrive before the player module has loaded
let presenceApi = null;
const cmdBeat = () => (presenceApi ? presenceApi.beat(true) : Promise.resolve());
const onCommand = (c) => { if (BROADCAST) return; if (inbox) { if (inbox.receive(c) && presenceApi) presenceApi.beat(true); } else if (queuedCmds.length < 20) queuedCmds.push(c); };
if (!BROADCAST) Promise.all([import('./input.js'), import('./player.js'), import('./rigs.js')]).then(([I, P, R]) => {
  RIGS = R.RIGS; liftAt = R.liftAt; boardLift = R.boardLift; INPUT = I.createInput(); ACTIONS = I.ACTIONS; actionName = I.actionName;
  player = P.createPlayer({
    lookAt: (b, f) => lookAt(b, f),
    follow: (occ) => { if (!agents.has(occ) && !LIVE.roster.has(occ)) return false; setMode('follow', occ); return true; },
    setMode: remoteMode, teleport: teleportTo,
    notify: (text, level) => { toast((level === 'warn' ? '! ' : '') + text, 7000); return true; },
    kick: () => { enterGate('removed'); return true; },
    mute: () => { MUTED = true; toast('An administrator muted you for a while', 5000); return true; },
    setView: (v) => { if (v === 'orbit') { if (mode !== 'free') setMode('free'); return true; } return v === 'first_person' ? enterFly() : false; },
    fx: playerFx,
    hud: (on) => { setHud(!on, false); return true; },
    reload: () => { cmdBeat().finally(() => setTimeout(() => location.reload(), 400)); return true; },   // the ack goes out first
    capture: captureView,
  });
  inbox = P.createInbox(player, { store: (() => { try { return sessionStorage; } catch (_) { return null; } })() });
  for (const c of queuedCmds.splice(0)) inbox.receive(c);
  const inv = $('#invertLook'); if (inv) { inv.checked = invertLook(); inv.addEventListener('change', () => { try { localStorage.setItem(INVERT_KEY, inv.checked ? '1' : '0'); } catch (_) { /* private mode */ } inv.blur(); }); }
  renderHelpPad(null);
}).catch((e) => console.warn('controller support unavailable', e && e.message));
const INVERT_KEY = 'office.pad.invertlook';
const FAMILY_LABEL = { xbox: 'Xbox', playstation: 'PlayStation', switch: 'Switch', generic: 'generic' };
let shownPad = null;
function invertLook() { try { return localStorage.getItem(INVERT_KEY) === '1'; } catch (_) { return false; } }
// The first connected pad, read fresh every frame (getGamepads() returns holes and a new snapshot each call). Never on /broadcast/, without
// focus (a pad used in another window must not move the Office) or while a text field is active.
// getGamepads() throws SecurityError when Permissions Policy denies gamepad: treat that as "no pads", never as a frame-loop exception.
function pads() { try { return navigator.getGamepads ? [...navigator.getGamepads()] : []; } catch { return []; } }
function readPad() {
  if (BROADCAST || !navigator.getGamepads || !document.hasFocus() || isTypingTarget(document.activeElement)) return null;
  for (const g of pads()) if (g && g.connected !== false) return g;
  return null;
}
function renderHelpPad(family) {
  const list = $('#helpPadList'); if (!list) return;
  const f = family || 'xbox', n = (a) => actionName(f, a);
  $('#helpPadName').textContent = family ? FAMILY_LABEL[family] : 'Xbox names; yours show once connected';
  list.textContent = '';
  for (const t of [`<b>Left stick</b> pan &middot; <b>right stick</b> orbit &middot; <b>${f === 'playstation' ? 'R2 / L2' : f === 'switch' ? 'ZR / ZL' : f === 'xbox' ? 'RT / LT' : 'triggers'}</b> zoom in / out`,
    `<b>${n('interact')}</b> follow the agent under the centre dot (opens its panel) &middot; <b>${n('back')}</b> close the panel or help, else Free camera, then auto-director`,
    `<b>${n('floor_down')} / ${n('floor_up')}</b> floor below / above &middot; <b>${n('prev_agent')} / ${n('next_agent')}</b> follow previous / next agent`,
    `<b>${n('peel')} / ${n('unpeel')}</b> peel / unpeel &middot; <b>${n('home')}</b> whole tower &middot; <b>${n('hud')}</b> HUD &middot; <b>${n('help')}</b> this help`,
    `<b>${n('toggle_mode')}</b> fly camera on / off (G, or the FLY button): left stick moves, right stick looks, ${f === 'playstation' ? 'R2 / L2' : f === 'switch' ? 'ZR / ZL' : f === 'xbox' ? 'RT / LT' : 'triggers'} rise / sink, <b>${n('sprint')}</b> sprints`]) {
    const li = document.createElement('li'); li.innerHTML = t; list.appendChild(li);   // static strings and fixed button names only
  }
}
function padEdges(A) {
  const P = A.pressed, helpEl = $('#help'), names = [...agents.keys()];
  if (P.help) { helpEl.hidden = !helpEl.hidden; renderHelpPad(INPUT.pad() && INPUT.pad().family); return; }
  if (mode === 'walk' && walkMenu && helpEl.hidden) { walkMenuInput((P.unpeel ? 1 : 0) - (P.peel ? 1 : 0), P.interact, P.back); return; }   // the lift choice: D-pad, confirm, cancel
  if (P.back) {
    if (!helpEl.hidden) helpEl.hidden = true; else if (drawer.current) drawer.close();
    else if (mode !== 'free') setMode('free'); else { setMode('director'); toast('Auto-director on'); }
    return;
  }
  if (!helpEl.hidden) return;
  const walking = mode === 'walk';   // WALK: the d-pad, bumpers and R3 would move the camera away from the character: they do nothing here
  if (P.interact) { if (walking) interactWalk(); else { const r = cvs.getBoundingClientRect(); pick(r.left + r.width / 2, r.top + r.height / 2); } }
  if ((P.next_agent || P.prev_agent) && names.length && !walking) {
    const i = names.indexOf(followName), j = P.next_agent ? (i + 1) % names.length : (i <= 0 ? names.length - 1 : i - 1);
    setMode('follow', names[j]); toast(`Following ${dispOf(names[j])}`);
  }
  if ((P.floor_up || P.floor_down) && !walking) { const VB = bld(viewIx); focusFloor(clamp(VB.slice() + (P.floor_up ? (VB.slice() === VB.top ? 0 : 1) : -1), 0, VB.top), viewIx); }
  if (P.peel && !walking) { takeCamera(); sliceOf(viewIx, bld(viewIx).slice() - 1); }
  if (P.unpeel && !walking) { takeCamera(); sliceOf(viewIx, bld(viewIx).slice() + 1); }
  if (P.home && !walking) goHome();
  if (P.hud && $('#btnHud')) toggleHud();
  if (P.toggle_mode) cycleMode();
  if (P.toggle_view && walking) toggleWalkView();
}
function keyMove(dt) {   // the keyboard alone: /broadcast/ and the first frames before input.js has loaded
  if (!keys.size) return;
  if (mode !== 'free') takeCamera();
  const s = cam.dist * 0.9 * dt, r = new THREE.Vector3(Math.cos(cam.yaw), 0, -Math.sin(cam.yaw)), f = new THREE.Vector3(-Math.sin(cam.yaw), 0, -Math.cos(cam.yaw));
  if (keys.has('w')) cam.t.addScaledVector(f, s); if (keys.has('s')) cam.t.addScaledVector(f, -s);
  if (keys.has('a') || keys.has('arrowleft')) cam.t.addScaledVector(r, -s); if (keys.has('arrowright')) cam.t.addScaledVector(r, s);
  if (keys.has('arrowup')) cam.t.y += s * 0.6; if (keys.has('arrowdown')) cam.t.y -= s * 0.6;
  if (keys.has('q')) cam.yaw += dt * 1.6; if (keys.has('e')) cam.yaw -= dt * 1.6;
  fly = null;
}
function inputFrame(dt) {
  const pad = readPad();
  const A = INPUT.poll(pad, keys, { invertLook: invertLook(), sprint: shiftDown });
  document.body.classList.toggle('pad-on', !BROADCAST && A.pad);
  const info = INPUT.pad();
  if (info && !shownPad) { shownPad = info; toast(`Controller connected: ${FAMILY_LABEL[info.family]}${info.standard ? '' : ' (non-standard layout, buttons may differ)'}`); renderHelpPad(info.family); }
  else if (!info && pad === null && shownPad && !pads().some(Boolean)) shownPad = null;
  if (pad && ACTIONS.some((n) => A.pressed[n])) padEdges(A);
  if (mode === 'walk' && walkS) { walkFrame(A, dt); return; }   // WALK: the rig reads the actions, nothing below applies
  if (mode === 'fly' && flyS) { flyS = RIGS.fly.step(flyS, A, dt, { bounds: flyBounds() }); return; }   // FLY: the rig reads the actions, nothing below applies
  const m = A.move, moving = m.x || m.y || A.rise || A.look.x || A.look.y || A.zoom;
  if (!keys.size && !moving) return;
  const s = cam.dist * 0.9 * dt, r = new THREE.Vector3(Math.cos(cam.yaw), 0, -Math.sin(cam.yaw)), f = new THREE.Vector3(-Math.sin(cam.yaw), 0, -Math.cos(cam.yaw));
  // keys: any held key takes the camera as before; a stick pans like the keyboard, but orbit and zoom leave Follow alone (as a drag or the wheel do)
  if (mode !== 'free' && (keys.size || m.x || m.y || A.rise - A.zoom || (mode === 'director' && (A.look.x || A.look.y || A.zoom)))) takeCamera();
  if (m.y) cam.t.addScaledVector(f, s * m.y);
  if (m.x) cam.t.addScaledVector(r, s * m.x);
  if (A.rise - A.zoom) cam.t.y += s * 0.6 * (A.rise - A.zoom);
  cam.yaw -= dt * A.look.x;
  if (A.look.y) cam.pitch = clamp(cam.pitch - dt * A.look.y, PITCH_MIN, 1.45);
  if (A.zoom) zoomBy(Math.exp(-A.zoom * dt * 1.6));
  if (keys.size || m.x || m.y || A.rise - A.zoom || A.look.x || A.look.y) fly = null;
}
// The player state (player.js, PlayerState v1 vocabulary), reported once per frame: device, view, mode, where the camera is and what it looks at.
function reportPlayer() {
  if (!player) return;
  if (mode === 'walk' && walkS) {   // WALK: the character is the body (feet), the heading is its own
    const B = bld(walkB), s = walkS, P = walkRig().pose(s);
    player.update({ input: INPUT.device(), gamepad: INPUT.pad(), watch: 'free', flying: false, walk: walkView === 'first' ? 'first_person' : 'third_person',
      position: { building: B.id, floor: clamp(Math.round(s.lf), 0, B.top), x: s.pos.x - B.org.x, y: s.pos.y, z: s.pos.z - B.org.z },
      heading: s.yaw, camera: { pos: [P.pos.x, P.pos.y, P.pos.z], target: [P.target.x, P.target.y, P.target.z], fov: camera.fov }, follow: null });
    return;
  }
  const p = camera.position, B = bld(pickView(p)), flying = mode === 'fly';   // the building the camera is in, not the HUD's (100 ms old, from the target)
  player.update({ input: INPUT.device(), gamepad: INPUT.pad(), watch: flying ? 'free' : mode, flying, walk: null,
    position: { building: B.id, floor: clamp(Math.round(B.lvlOfY(p.y)), 0, B.top), x: p.x - B.org.x, y: p.y, z: p.z - B.org.z },
    heading: cam.yaw, camera: { pos: [p.x, p.y, p.z], target: [cam.t.x, cam.t.y, cam.t.z], fov: camera.fov },
    follow: mode === 'follow' && MODE !== 'demo' ? followName : null });
}
// What a tab reports about itself to api/presence (presence.js turns it into PlayerState v1): the player's own state (device, view, mode, building and
// floor of the camera or of the walking character) plus what the camera is looking at: the building and floor under its target and the occupants
// drawn inside the viewport, nearest first (their ids are the roster ids the server knows: the building filter and the "in view" part of describe_player).
function seeingNow() {
  const B = bld(pickView(cam.t)), out = [], Wd = innerWidth, Hd = innerHeight;
  const v = new THREE.Vector3();
  for (const a of agents.values()) {
    if (!a.occ || !a.spawned || !a.rpos || agentHidden(a)) continue;
    v.copy(a.rpos).project(camera);
    if (v.z >= 1 || Math.abs(v.x) > 1 || Math.abs(v.y) > 1) continue;
    out.push([camera.position.distanceToSquared(a.rpos), a.occ]);
  }
  out.sort((x, y) => x[0] - y[0]);
  return { building: B.id, floor: clamp(Math.round(B.lvlOfY(cam.t.y)), 0, B.top), occupants: out.slice(0, 12).map((e) => e[1]) };
}
function presenceEnv() {
  const ps = player ? player.state() : null, p = camera.position, B = bld(pickView(p));
  const env = {
    source: MODE === 'stress' ? 'stress' : MODE === 'demo' ? 'demo' : 'live', touch: matchMedia('(pointer: coarse)').matches, camMode: mode === 'walk' || mode === 'fly' ? 'free' : mode,
    pos: p, target: cam.t, fov: camera.fov, heading: cam.yaw, follow: mode === 'follow' ? followName : '',
    building: B.id, floor: clamp(Math.round(B.lvlOfY(p.y)), 0, B.top), seeing: seeingNow(),
    viewport: [innerWidth, innerHeight], dpr: devicePixelRatio, transport: LIVE.view && LIVE.view.transport, hud: !document.body.classList.contains('hud-off'),
  };
  if (ps) {   // the controller state wins where it knows better (a WALK character is the body, not the camera)
    env.device = ps.input.device; env.gamepad = ps.input.gamepad; env.view = ps.view; env.mode = ps.mode; env.camMode = ps.camera_mode;
    env.heading = ps.heading; env.building = ps.position.building || env.building; env.floor = ps.position.floor;
    env.pos = { x: ps.camera.pos[0], y: ps.camera.pos[1], z: ps.camera.pos[2] }; env.target = { x: ps.camera.target[0], y: ps.camera.target[1], z: ps.camera.target[2] };
  }
  return env;
}
// HUD toggle: the bottom menu (#dock), the camera navigation keys (#campad) and the floor numbers (#floors) hide together; the minimap,
// the title bar and the ticker (song + sound) never do. Remembered per browser.
const HUD_KEY = 'office.hud.hidden';
function setHud(hidden, save) {
  const btn = $('#btnHud'); document.body.classList.toggle('hud-off', hidden);
  if (btn) { btn.setAttribute('aria-pressed', String(!hidden)); btn.textContent = hidden ? 'SHOW HUD' : 'HUD'; }
  if (save) { try { localStorage.setItem(HUD_KEY, hidden ? '1' : '0'); } catch (_) { /* private mode */ } }
}
function toggleHud() { setHud(!document.body.classList.contains('hud-off'), true); }
function initHud() {
  const btn = $('#btnHud'); if (!btn) return;
  let hidden = false; try { hidden = localStorage.getItem(HUD_KEY) === '1'; } catch (_) { /* private mode */ }
  const flag = hudFlag(location.search); if (flag != null) hidden = flag === 0;   // ?hud=0|1 wins for this load and is never persisted
  setHud(hidden, false);
  btn.addEventListener('keydown', (e) => { if (e.key === ' ') e.stopPropagation(); });   // Space activates the focused button, not replay play/pause
  btn.addEventListener('click', toggleHud);
}
// Fullscreen toggle. Hidden where the Fullscreen API is unavailable or blocked (an iframe without allow=fullscreen, iOS Safari).
function initFullscreen() {
  const btn = $('#btnFull'); const root = document.documentElement;
  const enter = root.requestFullscreen || root.webkitRequestFullscreen;
  const exit = document.exitFullscreen || document.webkitExitFullscreen;
  if (!enter || !exit || !(document.fullscreenEnabled || document.webkitFullscreenEnabled)) return;
  const isFull = () => !!(document.fullscreenElement || document.webkitFullscreenElement);
  const sync = () => { const on = isFull(); btn.textContent = on ? 'EXIT FULLSCREEN' : 'FULLSCREEN'; btn.classList.toggle('on', on); btn.setAttribute('aria-pressed', String(on)); };
  btn.hidden = false; sync();
  btn.addEventListener('click', () => { try { const r = isFull() ? exit.call(document) : enter.call(root); if (r && r.catch) r.catch(() => toast('Fullscreen is blocked here')); } catch (_) { toast('Fullscreen is blocked here'); } });
  document.addEventListener('fullscreenchange', sync); document.addEventListener('webkitfullscreenchange', sync);
}
function toggleHeat() { heatOn = !heatOn; $('#btnHeat').classList.toggle('on', heatOn); }
function toggleCine() { if (!OFFER.cinema) return; cine = !cine; $('#btnCine').classList.toggle('on', cine); document.body.classList.toggle('cine', cine && mode === 'director'); }
function toggleLog(v) { const logEl = $('#log'); const on = v === undefined ? !logEl.classList.contains('open') : v; logEl.classList.toggle('open', on); $('#btnLog').classList.toggle('on', on); }
const slugOf = (n) => { const a = agents.get(n); return (a && a.slug) || ''; };
function pick(cx, cy) {
  const r = cvs.getBoundingClientRect(); const v = new THREE.Vector2((cx - r.left) / r.width * 2 - 1, -(cy - r.top) / r.height * 2 + 1);
  raycaster.setFromCamera(v, camera);
  const objs = []; for (const [n, c] of charPool) if (c.g.visible && (MODE !== 'live' || LIVE.roster.has(n))) objs.push(c.g);   // live: an occupant the reducer sent home (still walking out) is not a click target
  const hits = raycaster.intersectObjects(objs, true);
  for (const h of hits) {
    if (h.object.userData.agent && mode === 'walk') { const n = h.object.userData.agent; toast(dispOf(n)); if (MODE === 'live') drawer.open('session', n, '', slugOf(n)); return; }   // WALK: the panel opens, the user stays on foot
    if (h.object.userData.agent) { const n = h.object.userData.agent; setMode('follow', n); toast(`Following ${dispOf(n)}`); if (MODE === 'live') drawer.open('session', n, '', slugOf(n)); return; }
  }
}
function onResize() {
  renderer.setSize(innerWidth, innerHeight, false); camera.aspect = innerWidth / innerHeight; camera.updateProjectionMatrix();
  if (CIN) CIN.resize(innerWidth, innerHeight, renderer.getPixelRatio());
  // a camera still where the arrival put it follows the screen: the free rectangle changed
  const A = OPS_AT; if (A && OPS_MOD && A.rt.opsRect && opsUntouched(A)) opsFly(A.B, A.rt); else OPS_AT = null;
}

// ---------------------------------------------------------------- live / stress sources (snapshot + deltas)
// MODE: 'live' (this workspace's AP-MT via the app's own stream), 'demo' (the bundled replay, fiction) or 'stress'
// (server-generated fictional agents through the same pipeline as live). Live and stress share every path below.
let MODE = 'demo';
const RIG_FILL_MAX = 64;   // rigs kept for whoever is in view, idle or not (events can still take up to STORY_MAX)
const STORY_MAX = 40;          // full character rigs (~14 draw calls each); everyone else is an instanced crowd member
const LOG_MAX = 200, DWELL = 2600, OUTAGE_DEMO_S = 10;
const LIVE = { roster: new Map(), desks: new Map(), taken: new Map(), primary: new Map(), names: [], groups: [], stats: {}, src: null, view: null, wanted: 'live', stressN: 1200,
  demoReason: '', notLiveSince: 0, seq: 0, lastEvent: 0, rooms: [], snapshots: 0, deltas: 0 };
const ROOM_ORDER = [];   // set by setModel
function roomSlots(B = bld(0)) {
  // every seat a room offers: its desks first (story agents sit there), then a standing grid, aisle and desks kept clear
  if (B.slots) return B.slots;
  const wingOf = (x) => (x < B.wing ? 0 : 1);
  B.slots = B.roomOrder.map(({ i, w }) => {
    const R = B.rooms[w];
    const desks = B.levels[i].f.seats.filter((d) => wingOf(d.x) === w && d.x > R.x0 && d.x < R.x1).map((d) => ({ x: d.x, z: d.z, desk: true }));
    // only desks the world file really draws: the demo cast's legacy homes are not furniture here, a 'desk' slot there is open floor
    const stand = [];
    for (let z = -B.hz + 4.4; z <= B.hz - 4.8 + 1e-6; z += BEH.standing.dz) for (let x = R.x0 + 1.2; x <= R.x1 - 1.2; x += BEH.standing.dx) {
      if (desks.some((d) => Math.abs(d.x - x) < 1.5 && Math.abs(d.z - z) < 1.9)) continue;
      stand.push({ x, z, desk: false });
    }
    return desks.concat(stand);
  });
  return B.slots;
}
// the desks of the other room(s) on this room's floor: what a room with too few desks of its own seats its members at
function deskFallback(ri, B = bld(0)) {
  const i = B.roomOrder[ri].i;
  return B.roomOrder.flatMap((r, rj) => (rj !== ri && r.i === i ? roomSlots(B)[rj].filter((sl) => sl.desk) : []));
}
function layoutLive(snap) {
  // group -> room(s), agent -> seat. Groups sorted by member count fill rooms on levels 1-6 then B1; with more groups
  // than rooms the overflow shares rooms by a stable hash; with fewer, the biggest groups get extra adjacent rooms.
  const groupName = new Map(snap.groups.map((g) => [g.slug, g.name]));
  const members = new Map();
  for (const a of snap.agents) {
    const g = a.kind === 'workflow' ? '~workflows' : (a.group && groupName.has(a.group) ? a.group : '~unassigned');
    if (!members.has(g)) members.set(g, []);
    members.get(g).push(a);
  }
  groupName.set('~workflows', 'Workflows'); groupName.set('~unassigned', 'Unassigned');
  const order = [...members.keys()].sort((p, q) => members.get(q).length - members.get(p).length || (p < q ? -1 : 1));
  const nR = ROOM_ORDER.length, rooms = new Map();
  if (order.length >= nR) order.forEach((g, k) => rooms.set(g, [k < nR ? k : hashStr(g) % nR]));
  else {
    const cnt = new Map(order.map((g) => [g, 1]));
    for (let left = nR - order.length; left > 0; left--) {
      let best = order[0]; for (const g of order) if (members.get(g).length / cnt.get(g) > members.get(best).length / cnt.get(best)) best = g;
      cnt.set(best, cnt.get(best) + 1);
    }
    let k = 0; for (const g of order) { const r = []; for (let j = 0; j < cnt.get(g); j++) r.push(k++); rooms.set(g, r); }
  }
  const slots = roomSlots(bld(0)), used = new Map(), floorGroups = LEVELS.map(() => new Set());
  for (const k of Object.keys(LIVE_HOME)) delete LIVE_HOME[k];
  LIVE.desks.clear(); LIVE.primary.clear();
  // seats: every agent gets a DESK before anyone stands. A room with fewer desks than members (a wing the world file left empty, e.g.
  // floor 6 west) borrows the free desks of the other wing on the same floor; only when the whole floor is full does the standing grid serve.
  const entries = [];
  for (const g of order) { const list = members.get(g).sort((p, q) => (p.slug < q.slug ? -1 : 1)), rs = rooms.get(g); list.forEach((a, k) => entries.push({ g, a, ri: rs[k % rs.length] })); }
  const claimed = new Set(), firstFree = (ri, list) => list.find((sl) => !claimed.has(seatKey(ROOM_ORDER[ri].i, sl.x, sl.z)));
  const claim = (e, s, lap) => { e.s = s; e.lap = lap; claimed.add(seatKey(ROOM_ORDER[e.ri].i, s.x, s.z)); };
  for (const e of entries) { const s = firstFree(e.ri, slots[e.ri].filter((sl) => sl.desk)); if (s) claim(e, s, 0); }
  for (const e of entries) { if (e.s) continue; const s = firstFree(e.ri, deskFallback(e.ri, bld(0))); if (s) claim(e, s, 0); }
  for (const e of entries) {
    if (e.s) continue;
    const stand = slots[e.ri].filter((sl) => !sl.desk), pool = stand.length ? stand : slots[e.ri], u = used.get(e.ri) || 0; used.set(e.ri, u + 1);
    e.s = pool[u % pool.length]; e.lap = Math.floor(u / pool.length);
  }
  for (const { g, a, ri, s, lap } of entries) {
    const room = ROOM_ORDER[ri];
    {
      // a second lap sits in the centre of four seats (>1.1 from each); only a third+ lap, i.e. a crowd, gets the loose jitter
      const x = s.x + (lap === 1 ? 0.8 : lap ? ((hashStr(a.slug) % 7) - 3) * 0.18 : 0), z = s.z + (lap === 1 ? 0.85 : lap ? ((hashStr(a.slug + '.') % 5) - 2) * 0.22 : 0);
      floorGroups[room.i].add(groupName.get(g) || g);
      const h = hashStr(a.slug);
      LIVE_HOME[a.slug] = { color: a.color || SHIRTS[h % SHIRTS.length], hair: HAIRS[h % HAIRS.length], skin: SKINS[h % SKINS.length],
        role: groupName.get(g) || 'Agent', home: { i: room.i, x, z }, shades: h % 5 === 0 };
      LIVE.desks.set(a.slug, { slug: a.slug, name: a.name, group: g, i: room.i, x, z, desk: !!s.desk && !lap, ri });
      LIVE.primary.set(seatKey(room.i, x, z), a.slug);
    }
  }
  LIVE.rooms = order.map((g) => ({ group: groupName.get(g) || g, members: members.get(g).length, rooms: rooms.get(g).map((ri) => LEVELS[ROOM_ORDER[ri].i].code + (ROOM_ORDER[ri].w ? 'E' : 'W')) }));
  relabelFloors(floorGroups);
}
function relabelFloors(floorGroups) {
  FLOOR_GROUPS = floorGroups;
  const B = bld(floorsFor);
  floorsEl.querySelectorAll('.fl').forEach((b) => {
    const v = b.dataset.lvl; if (v === 'all') return;
    const L = B.levels[Number(v)], nm = b.querySelector('.nm'), gs = floorGroups && !B.ix ? [...floorGroups[L.i]] : [];
    nm.textContent = L.name.toUpperCase() + (gs.length ? ' · ' + gs.join(' / ').toUpperCase() : '');
  });
}
// ---- occupants: one avatar per SESSION. The wire id (occ) is a hash made by the server, the slug only picks the look and the desk room.
const seatKey = (i, x, z, b = 0) => `${b ? b + '/' : ''}${i}:${Math.round(x * 10)},${Math.round(z * 10)}`;   // the first building keeps its own keys
const dispOf = (id) => { const e = MODE === 'demo' ? null : LIVE.roster.get(id); return e ? e.disp : id; };
function refreshTags() {
  // the session tag shows only while two or more sessions of the same agent are present
  const n = new Map();
  for (const e of LIVE.roster.values()) n.set(e.slug, (n.get(e.slug) || 0) + 1);
  for (const e of LIVE.roster.values()) e.disp = sessionLabel(e.name, e.stag, n.get(e.slug));
  LIVE.names = [...LIVE.roster.values()].sort((p, q) => (p.disp < q.disp ? -1 : p.disp > q.disp ? 1 : p.occ < q.occ ? -1 : 1)).map((e) => e.occ);
  for (const a of agents.values()) a.lkey = '';
}
// a seat nobody may take: held by a session, or kept for an agent that has a session right now (an agent with none keeps its desk free)
function seatHeld(k) {
  if (LIVE.taken.has(k)) return true;
  const owner = LIVE.primary.get(k);
  return owner !== undefined && [...LIVE.roster.values()].some((e) => e.slug === owner);
}
function allocSeat(slug, occ) {
  // the agent's own desk for its first session; further sessions take the lowest free seat in the same room
  const d = LIVE.desks.get(slug);
  const mine = [...LIVE.roster.values()].some((e) => e.slug === slug && e.occ !== occ && e.seatKey === seatKey(d.i, d.x, d.z));
  if (!mine && !LIVE.taken.has(seatKey(d.i, d.x, d.z))) return { i: d.i, x: d.x, z: d.z, desk: d.desk, key: seatKey(d.i, d.x, d.z) };
  const own = roomSlots(bld(0))[d.ri] || [], slots = own.filter((sl) => sl.desk).concat(deskFallback(d.ri, bld(0)), own.filter((sl) => !sl.desk));   // desks (this wing, then the floor's other wing) before standing
  for (const sl of slots) {
    const k = seatKey(d.i, sl.x, sl.z);
    if (seatHeld(k)) continue;
    return { i: d.i, x: sl.x, z: sl.z, desk: sl.desk, key: k };
  }
  const h = hashStr(occ);   // the room is full: stand close to the desk
  return { i: d.i, x: d.x + ((h % 7) - 3) * 0.25, z: d.z + ((h % 5) - 2) * 0.3, desk: false, key: 'free:' + occ };
}
function placedSeat(o) {
  // a placement rule named a building (`o.b`) and a floor (`o.f`): sit on that floor of that building, at the first seat nobody holds.
  // null = no such building or floor, or one with no rooms to sit in (a lobby, a roof): the group layout seats the occupant as before
  const B = BLD.find((x) => x.id === o.b) || bld(0);
  const i = levelOfFloor(B.levels, o.f); if (i < 0) return null;
  const order = B.roomOrder.map((r, ri) => (r.i === i ? ri : -1)).filter((ri) => ri >= 0);
  const all = order.flatMap((ri) => roomSlots(B)[ri] || []); if (!all.length) return null;
  const slots = all.filter((sl) => sl.desk).concat(all.filter((sl) => !sl.desk));   // every desk on the floor before any standing spot
  const p = pickFloorSeat(slots, (s) => seatHeld(seatKey(i, s.x, s.z, B.ix)), hashStr(o.occ));
  return { b: B.ix, i, x: p.x, z: p.z, desk: p.desk, key: p.free ? 'free:' + o.occ : seatKey(i, p.x, p.z, B.ix) };
}
function waitSeat(o) {
  // a session holding a waiting slot (`wait: {k}`) holds no desk: its home is the slot's point on its floor (waitroom.js). null = no slot, or no such floor
  if (!o.wait) return null;
  const B = BLD.find((x) => x.id === o.b) || bld(0), i = levelOfFloor(B.levels, o.f); if (i < 0) return null;
  if (!B.roomOrder.some((r) => r.i === i)) return null;   // a lobby or a roof has no floor to walk on
  const p = slotPoint(o.wait.k, waitRect(B));
  return { b: B.ix, i, x: p.x, z: p.z, desk: false, wait: true, key: 'wait:' + o.occ };
}
const waitOf = (w) => (w && Number.isFinite(Number(w.k)) ? { k: Math.max(0, Math.floor(Number(w.k))) } : null);
function addOcc(o) {
  if (LIVE.roster.has(o.occ)) return LIVE.roster.get(o.occ);
  const d = LIVE.desks.get(o.slug); if (!d || !LIVE_HOME[o.slug]) return null;
  o = { ...o, wait: waitOf(o.wait) };
  const seat = waitSeat(o) || placedSeat(o) || allocSeat(o.slug, o.occ);
  const e = { occ: o.occ, slug: o.slug, b: o.b || '', f: o.f || '', stag: o.stag || '', name: d.name, disp: d.name, group: d.group, bx: seat.b | 0, i: seat.i, x: seat.x, z: seat.z, desk: !!seat.desk,
    seatKey: seat.key, home: { b: seat.b | 0, i: seat.i, x: seat.x, z: seat.z, desk: !!seat.desk, wait: !!seat.wait }, state: o.state || 'idle', runs: o.runs || 0, task: o.task || '', tool: o.tool || '', crowd: null, lounge: null, spot: o.spot || null, wait: o.wait };
  LIVE.roster.set(e.occ, e); if (!seat.wait) LIVE.taken.set(seat.key, e.occ);
  return e;
}
function relocateOcc(ev) {
  // the rules now put this session on another floor: free its seat, take one on the new floor, and walk there
  const e = LIVE.roster.get(ev.occ); if (!e) return;
  if (LIVE.taken.get(e.seatKey) === e.occ) LIVE.taken.delete(e.seatKey);
  e.b = ev.b || ''; e.f = ev.f || ''; e.wait = waitOf(ev.wait);
  reseat(e);
}
function reseat(e) {
  // free the seat, take the slot point (waiting) or a normal seat on e.b / e.f, and walk there
  if (LIVE.taken.get(e.seatKey) === e.occ) LIVE.taken.delete(e.seatKey);
  e.seatKey = '';
  const seat = waitSeat(e) || placedSeat(e) || allocSeat(e.slug, e.occ);
  Object.assign(e, { bx: seat.b | 0, i: seat.i, x: seat.x, z: seat.z, desk: !!seat.desk, seatKey: seat.key, home: { b: seat.b | 0, i: seat.i, x: seat.x, z: seat.z, desk: !!seat.desk, wait: !!seat.wait } });
  if (!seat.wait) LIVE.taken.set(seat.key, e.occ);
  const a = agents.get(e.occ);
  if (a) { a.wait = e.wait; a.home = { ...e.home }; if (!a.slot || (a.b | 0) !== (a.home.b | 0)) backToDesk(a); }
  crowdDirty = true;
}
function setWait(e, w) {
  // an event or a snapshot says the session's waiting slot changed (taken, moved, released): a new home, or a normal seat again
  w = waitOf(w); if ((w && w.k) === (e.wait && e.wait.k) && !!w === !!e.wait) return;
  e.wait = w; reseat(e);
}
function removeOcc(occ) {
  const e = LIVE.roster.get(occ); if (!e) return;
  if (LIVE.taken.get(e.seatKey) === occ) LIVE.taken.delete(e.seatKey);
  { const lg = e.lounge && bld(e.lounge.b | 0).lounge; if (lg && lg[e.lounge.h] && lg[e.lounge.h][e.lounge.k] === occ) lg[e.lounge.h][e.lounge.k] = null; }
  if (followName === occ) followDisp = e.disp;
  LIVE.roster.delete(occ); crowdDirty = true;
}
function finishLeave(a) {
  if (a.label) a.label.remove(); if (a.bub) a.bub.remove(); if (a.lead) a.lead.remove();
  const card = rosterCards.get(a.name); if (card) { card.remove(); rosterCards.delete(a.name); }
  agents.delete(a.name); dropRig(a.name); crowdDirty = true;
  if (followName === a.name) followLost();   // an agent leaving never changes the mode of a user who is not following it
  focusList = focusList.filter((n) => n !== a.name);
}
function leaveOcc(occ, quiet) {
  const e = LIVE.roster.get(occ); if (!e) return;
  const a = agents.get(occ);
  removeOcc(occ);
  if (!a) { refreshTags(); return; }
  if (quiet || !bld(a.b | 0)) { finishLeave(a); refreshTags(); return; }   // no building to walk out of: gone at once
  // out the way they came in: lounge -> lift -> lobby -> street, then gone
  const k = hashStr(a.name) % 6;
  releaseSlot(a); a.route = []; a.seatRoute = null; a.phone = null; a.leaving = true;
  const B = bld(a.b | 0);
  a.route = [...planTo(a, a.lf, B.lobby, (k - 2.5) * 0.5, B.aisleZ), { t: 'walk', x: (k - 2.5) * 0.5, z: B.streetZ, direct: true }, { t: 'walk', x: (k - 2.5) * 0.5, z: outZ(B), direct: true }, { t: 'walk', x: -10 + k * 4, z: outZ(B) + (k % 2) * 1.6, direct: true }];
  refreshTags();
}
function takeOver(oldOcc, e) {
  // a newcomer takes over the character of an idle same-agent session: rig, position, lounge seat. Everything addressed
  // to the old session is detached with it (callbacks keep pointing at the old object, never at this one).
  const old = agents.get(oldOcc); if (!old) return null;
  const na = getAgent(e.occ, e.slug);
  const rig = charPool.get(oldOcc);
  if (rig) { charPool.delete(oldOcc); charPool.set(e.occ, rig); rig.g.traverse((o) => { if (o.isMesh) o.userData.agent = e.occ; }); }
  na.home = { ...e.home }; na.wait = e.wait || null; na.role = LIVE_HOME[e.slug].role; na.spawned = true;
  na.b = old.b | 0; na.i = old.i; na.lf = old.lf; na.x = old.x; na.z = old.z; na.ry = old.ry; na.route = []; na.state = 'idle'; na.idleVar = old.idleVar;
  releaseSlot(old);
  if (old.label) old.label.remove(); if (old.bub) old.bub.remove(); if (old.lead) old.lead.remove();
  const card = rosterCards.get(oldOcc); if (card) { card.remove(); rosterCards.delete(oldOcc); }
  agents.delete(oldOcc);
  if (followName === oldOcc) { followName = e.occ; followDisp = ''; }
  focusList = focusList.map((n) => (n === oldOcc ? e.occ : n));
  rosterAdd(na);
  return na;
}
function renameOcc(from, to, stag) {
  const e = LIVE.roster.get(from); if (!e || LIVE.roster.has(to)) return;
  LIVE.roster.delete(from); e.occ = to; e.stag = stag || e.stag; LIVE.roster.set(to, e);
  if (LIVE.taken.get(e.seatKey) === from) LIVE.taken.set(e.seatKey, to);
  { const lg = e.lounge && bld(e.lounge.b | 0).lounge; if (lg && lg[e.lounge.h] && lg[e.lounge.h][e.lounge.k] === from) lg[e.lounge.h][e.lounge.k] = to; }
  const a = agents.get(from);
  if (a) {
    agents.delete(from); a.name = to; agents.set(to, a);
    { const lg = a.slot && bld(a.slot.b | 0).lounge; if (lg && lg[a.slot.h] && lg[a.slot.h][a.slot.k] === from) lg[a.slot.h][a.slot.k] = to; }
    const rig = charPool.get(from); if (rig) { charPool.delete(from); charPool.set(to, rig); rig.g.traverse((o) => { if (o.isMesh) o.userData.agent = to; }); }
    const card = rosterCards.get(from); if (card) { rosterCards.delete(from); rosterCards.set(to, card); }
    a.lkey = '';
  }
  if (followName === from) { followName = to; followDisp = ''; }
  focusList = focusList.map((n) => (n === from ? to : n));
  if (drawer.current && drawer.current.kind === 'session' && drawer.current.id === from) drawer.open('session', to, '', e.slug || '');
  refreshTags();
}
function rebuildCrowd() {
  // the instanced crowd = every roster occupant that is not currently a story rig
  synth = [];
  for (const e of LIVE.roster.values()) {
    if (agents.has(e.occ)) continue;
    if (!e.crowd) { const h = hashStr(e.slug); e.crowd = { shirt: new THREE.Color(lookOf(e.slug).shirt), skin: new THREE.Color(lookOf(e.slug).skin), ph: (h % 628) / 100, ry: e.desk ? 0 : ((h % 240) / 100 - 1.2) }; }
    synth.push({ id: synth.length + 1, occ: e.occ, slug: e.slug, b: e.bx | 0, i: e.i, x: e.x, z: e.z, desk: e.desk, ry: e.crowd.ry, state: e.state, ph: e.crowd.ph, shirt: e.crowd.shirt, skin: e.crowd.skin, wait: e.wait && e.home.wait ? e.wait : null, dirty: true });
  }
  if (synth.length > CROWD_MAX) { synth.sort((p, q) => !!q.wait - !!p.wait); synth.length = CROWD_MAX; }   // a waiter is never the one cut
  computeStats();
}
let crowdDirty = false;
function dropRig(name) {
  const c = charPool.get(name); if (!c) return;
  scene.remove(c.g); charPool.delete(name);
  for (const o of c.own || []) o.dispose();     // its own materials and ring geometry only; the shared cache stays
}
// Saved looks changed (or a draft started/ended): rebuild the rigs whose look differs, recolour roster bars and crowd blocks.
function applyLooks() {
  for (const a of agents.values()) {
    const look = lookOf(a.slug), prev = a.lk;
    if (prev && lookSig(prev) === lookSig(look) && prev.tag === look.tag) continue;
    a.lk = look; a.color = look.shirt; a.hair = look.hair; a.skin = look.skin; a.shades = look.shades; a.lkey = ''; a.lw = 0;
    if (!prev || lookSig(prev) !== lookSig(look)) dropRig(a.name);       // charFor rebuilds it next frame
    const card = rosterCards.get(a.name); if (card) card.querySelector('.bar').style.background = a.color;
  }
  for (const e of LIVE.roster.values()) { if (!e.crowd) continue; const look = lookOf(e.slug); e.crowd.shirt = new THREE.Color(look.shirt); e.crowd.skin = new THREE.Color(look.skin); }
  crowdDirty = true; if (editor) editor.refresh();
}
const refreshLooks = () => loadCatalog().then(() => fetchLooks(applyLooks));
function demote(a) {
  const e = LIVE.roster.get(a.name);
  if (e) { e.state = a.state; e.runs = a.runs || 0; }
  if (a.label) a.label.remove(); if (a.bub) a.bub.remove(); if (a.lead) a.lead.remove();
  const card = rosterCards.get(a.name); if (card) { card.remove(); rosterCards.delete(a.name); }
  releaseSlot(a);   // nobody draws a rig-less occupant, so its lounge seat goes back to the next idle rig
  if (e) { e.lounge = null; e.i = e.home.i; e.x = e.home.x; e.z = e.home.z; }
  agents.delete(a.name); dropRig(a.name); crowdDirty = true;
}
function promote(occ, fill) {
  // give an occupant a full character rig; the least recently active quiet rig goes back to the crowd
  let a = agents.get(occ);
  if (a) return a;
  const e = LIVE.roster.get(occ); if (!e) return null;
  const slug = e.slug;
  if (!fill && agents.size >= STORY_MAX) {
    const busy = new Set(); for (const c of calls) { busy.add(c.from.name); busy.add(c.to.name); }
    const free = (x) => x.name !== followName && !x.phone && !busy.has(x.name);
    let pool = [...agents.values()].filter((x) => free(x) && !focusList.includes(x.name));
    if (!pool.length) pool = [...agents.values()].filter(free);
    pool.sort((p, q) => demoteOrder({ wait: p.wait, heat: STATE[p.state].heat, lastAct: p.lastAct }, { wait: q.wait, heat: STATE[q.state].heat, lastAct: q.lastAct }));   // a non-waiter goes first: a waiter is drawn on its slot either way, but only a rig is the full figure
    if (pool.length) demote(pool[0]);
    else if (agents.size >= STORY_MAX + 8) return null;   // every rig is mid-call: this one stays in the crowd
  }
  a = getAgent(occ, slug); a.home = { ...e.home }; a.role = LIVE_HOME[slug].role;
  ensureSpawned(a);
  if (e.lounge && e.state === 'idle') { a.slot = e.lounge; e.lounge = null; a.b = e.bx | 0; a.i = a.lf = bld(a.b).top; a.x = a.slot.x; a.z = a.slot.z; a.ry = a.slot.ry; }
  else if (e.lounge) dropLounge(e);
  else if (e.state === 'idle' && e.spot && !a.slot) { a.spot = e.spot; a.b = e.bx | 0; const sl = takeSlot(a); a.i = a.lf = bld(a.b).top; a.x = sl.x; a.z = sl.z; a.ry = sl.ry; }   // joined from a snapshot: sit where the backend seated it, as every other tab does
  a.wait = e.wait || null; if (a.wait && e.home.wait) a.wIn = rt - 2;   // it was already drawn on its wander as a crowd waiter: no ease-in from the slot centre
  a.state = e.state; a.runs = e.runs; a.task = e.task || null; a.tool = e.tool || null; a.since = simTime; a.sinceRt = rt; a.lastAct = simTime;
  if (a.state === 'working' && !a.slot) { const t = seatOf(a); a.x = t.x; a.z = t.z; }
  if (a.state === 'idle') a.idleVar = ['phone', 'coffee', 'phone'][hashStr(occ) % 3];
  crowdDirty = true;
  return a;
}
function applySnapshot(snap) {
  if (MODE === 'live' && !BROADCAST) refreshLooks();
  LIVE.snapshots++; LIVE.seq = snap.seq || 0; LIVE.stats = snap.stats || {}; LIVE.groups = snap.groups || []; setQueue(snap.queue);
  const was = new Map(); for (const a of agents.values()) was.set(a.name, { b: a.b | 0, i: a.i, lf: a.lf, x: a.x, z: a.z });   // where each rig stood: a re-sent snapshot (SSE reconnect, world edit) must not snap a drawn session to its desk
  resetReplay();
  for (const n of [...charPool.keys()]) dropRig(n);
  for (const n of Object.keys(CAST)) if (CAST[n].role === 'Agent') delete CAST[n];
  layoutLive(snap);
  { const f = followName && LIVE.roster.get(followName); if (f) followDisp = f.disp; }   // the roster is about to be rebuilt: keep the followed name for the notice
  LIVE.roster.clear(); LIVE.taken.clear();
  if (shouldReloadFor(snap.version, VIEWER_V, () => window.sessionStorage)) { location.reload(); return; }
  for (const o of snap.occupants || []) addOcc(o);
  refreshTags();
  // story rigs for whoever is doing something, worst state first
  const busy = (snap.occupants || []).filter((a) => a.state && a.state !== 'idle' && a.state !== 'parked').sort((p, q) => STATE[q.state].heat - STATE[p.state].heat || (q.runs || 0) - (p.runs || 0));
  liveFX = false;
  for (const a of snapshotPromotions(busy, snap.occupants || [], STORY_MAX)) promote(a.occ);   // the busy first, then the parked waiters while the budget lasts; the rest are drawn by renderWaiters
  for (const ev of snap.recent || []) if (ev.occ && ev.type !== 'rekey' && ev.type !== 'relocate') logged.push(viewEvent(ev, true));
  liveFX = true;
  for (const [n, p] of was) { const a = agents.get(n); if (a && !a.slot && a.state === 'working' && (a.b | 0) === p.b) { a.i = p.i; a.lf = p.lf; a.x = p.x; a.z = p.z; a.route = []; a.seatRoute = null; backToDesk(a); } }   // a session drawn elsewhere that is now at work walks to its seat; a first load (nothing drawn) still seats it at once
  for (const ev of logged) appendLog(ev, false); markLatest();
  rebuildCrowd(); crowdDirty = false; syncFollowOptions();
  if (reconcileFollow(mode, followName, (n) => LIVE.roster.has(n)) === 'lost') followLost();
  const n = LIVE.roster.size, act = busy.length;
  mission(MODE === 'stress' ? 'STRESS TEST' : 'LIVE', act ? towerTitle() : `${towerTitle()} · QUIET`,
    `${n.toLocaleString()} ${MODE === 'stress' ? 'fictional ' : ''}${n === 1 ? 'session' : 'sessions'} · ${act ? act + ' busy' : 'nothing running right now'}`, act ? '#3ddc84' : '#8fd3ff');
  updateLiveChrome();
}
const VIEWER_V = 5;   // 5: a session holding a waiting slot carries `wait: {k}` (no desk, wanders, wears the bag); 4: idle occupants carry the lounge `spot`; a snapshot without either still draws, the tab seats itself
function viewEvent(ev, recent) {
  // server frames name the agent (slug) and the occupant (occ); everything below keys avatars by occ
  const e = LIVE.roster.get(ev.occ), t = ev.target_occ ? LIVE.roster.get(ev.target_occ) : null;
  const slugName = (slug) => { const d = LIVE.desks.get(slug); return d ? d.name : slug; };
  return { ...ev, slug: ev.agent, agent: ev.occ, target: ev.target_occ || undefined,
    who: e ? e.disp : slugName(ev.agent) + (ev.stag ? ' ·' + ev.stag : ''), twho: t ? t.disp : ev.target ? slugName(ev.target) + (ev.target_stag ? ' ·' + ev.target_stag : '') : '',
    wall: ev.wall || (recent ? Date.now() : undefined) };
}
function arrive(ev) {
  // a session came into the building: an entry for it, and the avatar of an idle same-agent session when the server named one
  const departing = agents.get(ev.occ);   // the session resumed while walking home: it stays
  if (departing && departing.leaving) finishLeave(departing);
  const e = addOcc({ occ: ev.occ, slug: ev.agent, stag: ev.stag, state: ev.state, runs: ev.runs, b: ev.b, f: ev.f, spot: ev.spot, wait: ev.wait });
  if (!e) return null;
  const old = ev.reuses ? LIVE.roster.get(ev.reuses) : null;
  let taken = null;
  if (old) { taken = takeOver(ev.reuses, e); removeOcc(ev.reuses); }
  refreshTags();
  return { e, taken: !!taken };
}
function liveApply(ev) {
  LIVE.deltas++; LIVE.seq = ev.seq || LIVE.seq; LIVE.lastEvent = Date.now();
  if (ev.type === 'queue') { setQueue(ev.queue); return; }   // the whole waiting list, replaced
  if (!ev.occ) return;
  if (ev.type === 'rekey') { renameOcc(ev.from, ev.occ, ev.stag); return; }
  if (ev.type === 'relocate') { relocateOcc(ev); return; }
  if (ev.type === 'sync') {
    const e = LIVE.roster.get(ev.occ), a = agents.get(ev.occ); if (!e) return;
    if (STATE[ev.state]) e.state = ev.state;
    e.runs = ev.runs || 0;
    if (a) { if (STATE[ev.state]) a.state = ev.state; a.runs = e.runs; a.lkey = ''; if (a.state === 'working') { releaseSlot(a); backToDesk(a); } }   // an idle session on the roof called back by a sync walks to its desk too
    if (ev.state) setWait(e, ev.wait);   // a run absorbed into a waiting session releases (or moves) its slot here too
    crowdDirty = true; return;
  }
  if (ev.type === 'agent_home') {
    const had = LIVE.roster.has(ev.occ), v = viewEvent(ev);
    leaveOcc(ev.occ, !!ev.quiet);
    if (had && !ev.quiet) { v.wall = Date.now(); logged.push(v); appendLog(v, true); }
    return;
  }
  { const e0 = LIVE.roster.get(ev.occ), a0 = agents.get(ev.occ), sp = ev.state === 'idle' && ev.spot ? ev.spot : null;   // the backend's lounge seat (null: not idle, or an older server)
    if (ev.state && ev.type !== 'agent_spawn') { if (e0) e0.spot = sp; if (a0 && !a0.slot) a0.spot = sp; if (e0) setWait(e0, ev.wait); } }   // `wait` rides where `spot` does: absent = released
  let taken = false;
  if (ev.type === 'agent_spawn') { const r = arrive(ev); if (!r) return; taken = r.taken; }
  // an event for a session this viewer does not hold is stale (or from before a re-key): it must not land on anybody else
  if (!LIVE.roster.has(ev.occ) || (ev.target_occ && !LIVE.roster.has(ev.target_occ))) return;
  ev = viewEvent(ev); if (taken) ev.taken = true;
  const a = promote(ev.agent); if (ev.target && !promote(ev.target)) ev = { ...ev, target: undefined, type: ev.type === 'agent_call' || ev.type === 'agent_reply' ? 'thinking' : ev.type };
  if (!a) { const e = LIVE.roster.get(ev.agent); if (ev.state && STATE[ev.state]) { e.state = ev.state; if (e.lounge && e.state !== 'idle') dropLounge(e); crowdDirty = true; } return; }
  ev = { ...ev, t_ms: simTime, wall: Date.now() };
  const ends = ev.type === 'task_done' || ev.type === 'error' || ev.type === 'agent_idle';
  if (ends && a.liveStart && simTime - a.liveStart < DWELL) {
    // a run shorter than a poll arrives already finished: keep it on screen long enough to be seen
    at(a.liveStart + DWELL, () => applyLive(ev)); return;
  }
  if (ev.type === 'task_assigned') a.liveStart = simTime;
  applyLive(ev);
}
function applyLive(ev) {
  const a = agents.get(ev.agent); if (!a) return;
  applyEvent(ev);
  if (ev.state && STATE[ev.state] && ev.state !== a.state) { a.state = ev.state; if (ev.state !== 'working') a.tool = null; }
  if (typeof ev.runs === 'number') a.runs = ev.runs;
  backToDesk(a);   // the aggregate state may differ from the event's own: aim at the seat for the final state
  const e = LIVE.roster.get(ev.agent); if (e) { e.state = a.state; e.runs = a.runs || 0; e.task = a.task || ''; }
  if (logged.length > LOG_MAX * 2) logged.splice(0, logged.length - LOG_MAX);
}
function liveStats(d) { LIVE.stats = { ...LIVE.stats, ...d }; }
// The demo's named agents come from demo_cast.json, fetched the first time the demo starts (not world state, never in the world file).
// castOf already gives any unknown name a hash-derived look and seat, so a failed fetch still plays the replay.
let DEMO_CAST = null;
function loadDemoCast() {
  if (DEMO_CAST) return;
  DEMO_CAST = fetch('demo_cast.json').then((r) => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); }).then((j) => {
    for (const n in j) { CAST[n] = j[n]; CAST[n].home.i = Math.min(CAST[n].home.i, TOP); }
    if (MODE === 'demo') { for (const n of [...charPool.keys()]) dropRig(n); seek(simTime); }   // agents already drawn with a hash look: draw them again as the cast, at the replay position
  }).catch((e) => console.warn('demo cast unavailable, using generated looks', e && e.message));
}
function startSource(kind, why) {
  // kind: 'live' | 'demo' | 'stress'; why: 'user' | 'outage' (an outage demo returns to live by itself)
  if (LIVE.src && !(kind === 'demo' && why === 'outage')) { LIVE.src.close(); LIVE.src = null; }
  MODE = kind; LIVE.demoReason = kind === 'demo' ? why : '';
  if (ambQ) ambQ.clear(); ambLocalSlot = -1; talkPlay.clear();
  document.body.classList.toggle('src-live', kind === 'live'); document.body.classList.toggle('src-stress', kind === 'stress'); document.body.classList.toggle('src-demo', kind === 'demo');
  const sel = $('#srcSel'); if (sel) sel.value = kind === 'stress' ? 'stress-' + LIVE.stressN : kind;
  $('#outage').hidden = true;
  if (kind === 'demo') {
    loadDemoCast();
    for (const n of [...charPool.keys()]) dropRig(n);
    for (const k of Object.keys(LIVE_HOME)) delete LIVE_HOME[k];
    LIVE.roster.clear(); LIVE.desks.clear(); LIVE.taken.clear(); LIVE.names = []; relabelFloors(null);
    END = (EVENTS.length ? EVENTS[EVENTS.length - 1].t_ms : 0) + 6000; buildTicks();
    setCrowd(100); seek(START); playing = true; speed = 1;
    $('#logSrc').textContent = `${EVENTS.length} events · ${SOURCE} · DEMO`;
    mission('DEMO', 'NOT LIVE DATA', `${EVENTS.length} fictional events · ${why === 'outage' ? 'live returns by itself' : 'pick LIVE to go back'}`, '#ff9fd0');
  } else {
    resetReplay(); setCrowd(0); END = Infinity; playing = true; speed = 1;
    LIVE.notLiveSince = Date.now();
    if (kind === 'live' && wsync && wsync.pinned) { wsync.unpin(); PREVIEW = null; }   // picking LIVE leaves a ?version=N preview
    const gated = kind === 'live' && !BROADCAST;   // the world gate: a snapshot for a structure that is not drawn yet waits for it
    const cidQ = kind === 'live' && !BROADCAST && officeCid() ? `cid=${officeCid()}` : '';
    const url = kind === 'stress' ? `api/stream?source=stress&n=${LIVE.stressN}` : `api/stream${cidQ ? '?' + cidQ : ''}`;
    const sid = Math.random().toString(36).slice(2, 12).replace(/[^a-z0-9]/g, '');
    const pollUrl = kind === 'stress' ? `api/poll?source=stress&n=${LIVE.stressN}&sid=${sid}` : `api/poll?source=live${cidQ ? '&' + cidQ : ''}`;
    if (cidQ && !presenceOn) {
      presenceOn = true;
      import('./presence.js').then((m) => { presenceApi = m.startPresence(presenceEnv, { acks: { take: () => (inbox ? inbox.take() : []), back: (a) => inbox && inbox.back(a), pending: () => (inbox ? inbox.pending() : 0) } }); }).catch(() => {});
      if (typeof WebSocket !== 'undefined') import('./play.js').then((m) => { playApi = m.createPlay({ url: m.playUrl(location.href, officeCid()), getPose: playPose, onSnap: onPlaySnap, onFix: onPlayFix, onState: onPlayState, onLook: onPlayLook, onSys: onPlaySys }); }).catch(() => {});
    }
    $('#logSrc').textContent = kind === 'stress' ? `STRESS · ${LIVE.stressN.toLocaleString()} fictional agents` : 'LIVE · Agents Platform';
    LIVE.src = connectSource({ url, pollUrl, onSnapshot: (s) => { if (MODE === kind) (gated ? wsync.onSnapshot(s) : applySnapshot(s)); }, onDelta: (d) => { if (MODE === kind) (gated ? wsync.onDelta(d) : liveApply(d)); },
      onStats: liveStats, onClock: (now) => { if (MODE === kind) noteClock(now); }, onAmbient: (fr) => { if (kind === 'live' && MODE === kind && ambQ) ambQ.push(fr); }, onCommand: (c) => { if (kind === 'live') onCommand(c); }, onPlayers: (list) => { if (kind === 'live' && MODE === kind) onPlayers(list); },
      onClosed: () => { if (kind === 'live' && !BROADCAST) probe(fetch, officeCid()).then((g) => { if (g === 'removed') enterGate('removed'); }).catch(() => {}); },
      onStatus: (d) => { if (kind === 'live') { noteClock(d.now); if (d.ambient && typeof d.ambient.seed === 'string') AMB_SEED = d.ambient.seed; noteRev(d.appearance_rev, applyLooks); noteReload(d.reload); if (d.access === 'none') { for (const occ of [...LIVE.roster.keys()]) leaveOcc(occ, true); enterGate('no-access'); return; } if (gated) wsync.onStatus(d.world); } }, onChange: (v) => { LIVE.view = v; onConnChange(v); } });
  }
  updateLiveChrome();
}
function onConnChange(v) {
  if (v.pill === 'live') {
    LIVE.notLiveSince = 0; $('#outage').hidden = true;
    if (MODE === 'demo' && LIVE.demoReason === 'outage') { toast('Back live'); startSource('live', 'user'); return; }
  } else if (!LIVE.notLiveSince) LIVE.notLiveSince = Date.now();
  updateLiveChrome();
}
const PILL = {
  live: { t: 'LIVE', c: '#3ddc84' }, connecting: { t: 'CONNECTING', c: '#8fd3ff' }, reconnecting: { t: 'RECONNECTING', c: '#ffb020' },
  unreachable: { t: 'AP-MT UNREACHABLE', c: '#ff3b5c' }, unconfigured: { t: 'NOT CONFIGURED', c: '#9fb3c8' },
  demo: { t: 'DEMO · NOT LIVE DATA', c: '#ff9fd0' }, stress: { t: 'STRESS · FICTIONAL', c: '#b18cff' },
};
function pillState() {
  if (MODE === 'demo') return 'demo';
  const v = LIVE.view || { pill: 'connecting' };
  if (MODE === 'stress') return v.pill === 'live' ? 'stress' : v.pill;
  return v.pill;
}
// The first-draw labels (LOADING WORLD, BUILT-IN WORLD: ...). `BOOT.pill` stays until a real structure is drawn.
const BOOT = { pill: null };
function setBootPill(text) {
  BOOT.pill = text;
  const el = $('#conn'); if (!el) return;
  el.innerHTML = `<i style="background:${text === BOOT_PILLS.loading ? PILL.connecting.c : '#ffb020'}"></i><b>${esc(text)}</b><span></span>`; el.dataset.state = text === BOOT_PILLS.loading ? 'connecting' : 'builtin';
}
function updateLiveChrome() {
  if (BROADCAST || GATE.on) return;
  const k = pillState(), P0 = PILL[k] || PILL.connecting, el = $('#conn');
  let sub = '';
  const v = LIVE.view;
  if (k === 'live' || k === 'stress') sub = LIVE.lastEvent ? 'last event ' + ago(Date.now() - LIVE.lastEvent) + ' ago' : 'waiting for activity';
  else if (k === 'unreachable') sub = v && v.lastOk ? 'last update ' + ago(Date.now() - Date.parse(v.lastOk)) + ' ago' : 'no data yet';
  else if (k === 'unconfigured') sub = 'no Agents Platform credential in this workspace';
  else if (k === 'reconnecting') sub = 'stream dropped, retrying';
  else if (k === 'demo') sub = LIVE.demoReason === 'outage' ? 'live returns by itself' : 'fictional replay';
  if (BOOT.pill) sub = BOOT.pill + (sub ? ' · ' + sub : '');
  const html = `<i style="background:${P0.c}"></i><b>${P0.t}</b><span>${esc(sub)}</span>`;
  if (el.innerHTML !== html) el.innerHTML = html;
  el.dataset.state = k;
  $('#brandSub').textContent = MODE === 'live' ? (ME.canWrite ? 'AGENT OPS · LIVE' : 'AGENT OPS · LIVE · WATCH-ONLY') : MODE === 'stress' ? 'AGENT OPS · STRESS TEST · FICTIONAL' : 'AGENT OPS · DEMO REPLAY · NOT LIVE';
  const offer = MODE === 'live' && LIVE.notLiveSince && Date.now() - LIVE.notLiveSince > OUTAGE_DEMO_S * 1000;
  $('#outage').hidden = !offer;
  if (offer) $('#outageMsg').textContent = `${PILL[k].t}: ${sub}`;
}
function liveHUD() {
  const s = LIVE.stats || {};
  $('#time').textContent = MODE === 'stress' ? `${LIVE.roster.size.toLocaleString()} FICTIONAL` : `${LIVE.roster.size} PRESENT`;
  $('#roWake').textContent = s.wakeups_armed || 0; $('#roSup').textContent = s.supervising || 0;
  const note = $('#roUntailed'); const u = (LIVE.view && LIVE.view.untailed) || s.untailed || 0;
  note.hidden = !u; if (u) note.textContent = `${u} runs shown as working without tool detail`;
  updateLiveChrome();
}
let rigFillT = 0; const fillRigs = new Set();
function fillVisibleRigs() {
  // every occupant the camera can see gets a figure, busy or idle: a room that says "6 AGENTS" must show six agents.
  // Budget-bound (RIG_FILL_MAX), nearest to the camera first; nobody is drawn in the far view, where pins stand in.
  if (lod === 'far' || rt < rigFillT) return;
  rigFillT = rt + 0.5;
  // a full budget must not freeze on the floors it was spent on: hand back idle fill rigs whose floor is now peeled away
  const busy = new Set(); for (const c of calls) { busy.add(c.from.name); busy.add(c.to.name); }
  const gone = pickRigDrop([...fillRigs].map((n) => agents.get(n)).filter((x) => x && x.state === 'idle' && !x.phone && x.name !== followName && !busy.has(x.name)), { slice: (b) => bld(b).slice() });
  for (const n of gone) demote(agents.get(n));
  for (const n of [...fillRigs]) if (!agents.has(n) || gone.includes(n)) fillRigs.delete(n);
  if (agents.size >= RIG_FILL_MAX) return;
  const ids = pickRigFill(LIVE.roster.values(), { held: agents, room: RIG_FILL_MAX - agents.size, slice: (b) => bld(b).slice(), org: (b) => bld(b).org, target: cam.t });
  for (const occ of ids) if (promote(occ, true)) fillRigs.add(occ);
}
function liveTick() {
  fillVisibleRigs();
  if (crowdDirty) { crowdDirty = false; rebuildCrowd(); }
}

// ---------------------------------------------------------------- main loop
let last = performance.now(), statT = 0, hudT = 0, mmT = 0, fpsAcc = 0, fpsN = 0, fps = 60, workMs = 0, jsMs = 0;
// Adaptive quality. level 0 = HIGH (shadows, up to 2x DPR), 1 = MEDIUM (no shadows, 1x), 2 = LOW (no shadows, 0.7x).
// 'auto' starts at HIGH and steps down while the measured fps stays under 22; HIGH/LOW pin a level.
const perf = { level: 0, pref: 'auto' };
const QNAME = ['HIGH', 'MEDIUM', 'LOW'];
function applyQuality(level) {
  perf.level = level;
  const shadows = level === 0;
  if (renderer.shadowMap.enabled !== shadows) { renderer.shadowMap.enabled = shadows; scene.traverse((o) => { if (o.material) [].concat(o.material).forEach((m) => { m.needsUpdate = true; }); }); }
  renderer.setPixelRatio(level === 0 ? Math.min(2, devicePixelRatio) : level === 1 ? 1 : 0.7);
  onResize();
  const q = $('#roQ'); if (q) q.textContent = perf.pref === 'auto' ? 'Auto · ' + QNAME[level][0] + QNAME[level].slice(1).toLowerCase() : 'Auto';
}
function setQuality(pref) {
  perf.pref = pref; fpsAcc = 0; fpsN = 0; cinSeq++;
  leaveCinematic();
  applyQuality(pref === 'low' ? 2 : pref === 'auto' && RENDER.lite ? 1 : 0);
  if (pref === 'cinematic') enterCinematic(cinSeq);
}
// Cinematic GFX tier (cinematic.js, loaded on the first explicit pick). Auto never picks it. Any failure falls back to High with a notice.
let CIN = null, cinSeq = 0;
function leaveCinematic() { if (CIN) { const c = CIN; CIN = null; try { c.exit(); } catch (e) { console.warn('cinematic exit', e); } } }
function cinematicFailed(why) {
  console.warn('cinematic unavailable:', why);
  leaveCinematic(); perf.pref = 'high'; applyQuality(0);
  const sel = $('#qualSel'); if (sel) sel.value = 'high';
  toast('Cinematic is not available on this device. Using High.', 5000);
}
async function enterCinematic(seq) {
  try {
    if (RENDER.lite) { cinematicFailed('lite render'); return; }
    const mod = await import('./cinematic.js');
    if (seq !== cinSeq) return;   // the pick changed while the module loaded
    if (!mod.supported(renderer)) { cinematicFailed('unsupported'); return; }
    CIN = mod.enter({ THREE, renderer, scene, camera, sun: W.sunL, hemi: W.hemi, fill: W.fill, skyTex: W.skyTex, center: () => { const o = bld(viewIx).org; return [o.x, 0, o.z]; } });
    CIN.resize(innerWidth, innerHeight, renderer.getPixelRatio());
  } catch (e) { if (seq === cinSeq) cinematicFailed(e && e.message); }
}
function drawScene(dt) {
  if (CIN) { try { CIN.render(dt); return; } catch (e) { cinematicFailed(e && e.message); } }
  renderer.render(scene, camera);
}
function degrade() {
  applyQuality(perf.level + 1);
  toast(`Slow GPU (${Math.round(fps)} fps): quality lowered to ${QNAME[perf.level]}`);
}
let lastDrawn = 0;
// The 50 ms dt clamp guards against tab-hidden jumps; under a frame cap the normal frame interval can exceed it, which would slow replay time, so it widens to 2.5 cap intervals.
const DT_MAX = () => (RENDER.cap > 0 ? Math.max(0.05, 2.5 / RENDER.cap) : 0.05);
function frame(now) {
  requestAnimationFrame(frame);
  // frame cap: skip the whole update+render until a cap interval has passed (dt keeps accumulating via `last`)
  if (RENDER.cap > 0 && now - lastDrawn < 1000 / RENDER.cap - 2) return;
  lastDrawn = now;
  frameCount++;
  const t0 = performance.now();
  const raw = Math.max(0, (now - last) / 1000), dt = Math.min(DT_MAX(), raw); last = now; rt += dt;
  fpsAcc += raw; fpsN++; if (fpsAcc > 1.5) { fps = fpsN / fpsAcc; if (fps < Math.min(22, RENDER.cap > 0 ? RENDER.cap * 0.75 : 22) && perf.pref === 'auto' && perf.level < 2 && !document.hidden && now > 8000) degrade(); fpsAcc = 0; fpsN = 0; }
  if (playing) {
    if (simTime < END) {
      let ms = dt * 1000 * speed;
      while (ms > 0) { const s = Math.min(ms, 40); advance(s); ms -= s; }
      if (simTime >= END) { simTime = END; endHoldUntil = rt + 4; mission('REPLAY COMPLETE', "THAT'S A WRAP", `${shipped} shipped · ${logged.length} events`, '#2ee6d6'); if (!loop) playing = false; }
    } else if (loop && endHoldUntil && rt > endHoldUntil) restart();
  }
  P = pal();
  updateAmbient(dt); applyPalette(dt); updateSynth(); if (INPUT) inputFrame(dt); else keyMove(dt); updateCamera(dt); reportPlayer();
  if (MODE !== 'demo') liveTick();
  statT -= dt; if (statT <= 0) { computeStats(); statT = 0.25; }
  renderAgents(dt); renderWaiters(); renderWalker(dt); renderOthers(dt); updateBuilding(dt); updateFx(dt); renderCalls();
  const tr0 = performance.now(); drawScene(dt); const trMs = performance.now() - tr0;
  updateLabels(); updateClusters();
  mmT -= dt; if (mmT <= 0) { drawMinimap(); mmT = 1 / 20; }
  hudT -= dt; if (hudT <= 0) { updateHUD(); hudT = 0.1; }
  updateTicker(dt); if (djApi) djApi.tick(dt); if (OPS_MOD) OPS_MOD.frame(now);
  workMs = workMs * 0.95 + (performance.now() - t0) * 0.05; jsMs = jsMs * 0.95 + (performance.now() - t0 - trMs) * 0.05;
}

async function loadThree() {
  try { return await import('./vendor/three.module.js'); }
  catch (e) { throw new Error('Could not load the bundled three.js (vendor/three.module.js): ' + e.message); }
}
async function loadEvents() {
  if (BROADCAST) { SOURCE = 'embedded'; return FALLBACK_EVENTS.slice(); }
  try {
    const r = await fetch('events.json', { cache: 'no-store' }); if (!r.ok) throw new Error('HTTP ' + r.status);
    const j = await r.json(); SOURCE = 'events.json'; return Array.isArray(j) ? j : j.events;
  } catch (err) { console.warn('events.json not reachable, using embedded copy', err.message); SOURCE = 'embedded'; return FALLBACK_EVENTS.slice(); }
}
// ---- the world file: the seed ships with the page (version 0); a live tab fetches whatever version the status frame names.
let SEED = null, PREVIEW = null, wsync = null;
const TOWER = { rebuilds: 0, lastMs: 0 };
// Fetch the catalogue and the bundled seed, then decide what is drawn first (worldboot.js): the tenant's stored structure, or
// (broadcast, store unavailable) the bundled seed. Resolves with the pick; a gate pick sets no model.
async function loadWorldFiles() {
  const get = (u) => fetch(u).then((r) => { if (!r.ok) throw new Error(u + ': HTTP ' + r.status); return r.json(); });
  const [core, seed] = await Promise.all([get('catalogues/core.json'), get('world_and_rules.json')]);
  CORE = core; SEED = seed;
  const v = BROADCAST ? null : new URLSearchParams(location.search).get('version');
  let pick = await pickStructure({ fetchFn: fetch.bind(globalThis), seed, broadcast: BROADCAST, version: v });
  if (pick.source === 'gate') return pick;
  let model = buildModel(pick.structure, core);
  if (!model || !model.floors.length) {
    if (pick.structure === seed) throw new Error('the world file has no floors');
    pick = { source: 'seed-fallback', structure: seed, drawn: 0, view: null, reason: 'the stored structure cannot be drawn' };
    model = buildModel(seed, core);
    if (!model || !model.floors.length) throw new Error('the world file has no floors');
  }
  if (pick.preview) PREVIEW = pick.preview;
  setExtra(pick.structure); setTown(pick.structure); setModel(model);
  refreshWelcome();   // the ticker was written before the world file was read: name the first building now, not at the first redraw
  return pick;
}
// A new version is on its way in: replace the tower in place. Everything of the old one is released first.
// The DJ booth stands where the roof's `dj_booth` object of the world file says (dj.js has no position of its own).
function djSpot() { const b = LEVELS[TOP].f.objects.find((x) => x.type && x.type.fixture === 'dj_booth'); return b ? { x: b.o.x, z: b.o.z } : null; }
function djPlace() { const at = djSpot(); if (djApi && at) djApi.place(at.x, at.z); }
function drawStructure(structure) {
  const model = buildModel(structure, CORE);
  if (!model || !model.floors.length) return false;
  const t0 = performance.now(), wasAll = sliceTop >= TOP;
  disposeTower(); setExtra(structure); setTown(structure); setModel(model); buildTowerScene(); P = pal(); skyT = 0;
  W.djHas = LEVELS[TOP].f.objects.some((x) => x.type && x.type.fixture === 'dj_booth');
  if (W.djGroup && W.djBase != null) W.djGroup.position.y = levelY(TOP) - W.djBase;
  djPlace(); viewIx = Math.min(viewIx, BLD.length - 1);
  sliceTop = wasAll || sliceTop > TOP ? TOP : sliceTop;
  for (const a of agents.values()) { const t = bld(a.b | 0).top; a.i = Math.min(a.i, t); a.lf = Math.min(a.lf, t); }   // the snapshot that follows seats everyone again
  for (const B of BLD) B.lounge.length = 0; FLOOR_GROUPS = null; buildFloors(); relabelFloors(null);
  refreshWelcome();
  TOWER.rebuilds++; TOWER.lastMs = performance.now() - t0; applyLook();
  return true;
}
// The gate screen: nothing of the tower is drawn behind it, and the source is closed. It re-asks the server and reloads once
// the answer is "ok" (a role was given, the user signed in).
const GATE = { on: '', timer: 0 };
// player.apply fx: a burst where the camera looks (the same particles as an agent's, a different place).
function playerFx(name) {
  if (!liveFX || !scene || fxList.length > FX_MAX) return false;
  fxR = mulberry(hashStr(name + Math.floor(Date.now() / 1000)));
  const p = new THREE.Vector3(cam.t.x, cam.t.y, cam.t.z);
  if (name === 'confetti') burst(p, SHIRTS, 70, 5.5, 1.8);
  else if (name === 'sparks') burst(p.clone().setZ(p.z + 1.4), ['#fde047', '#3ddc84', '#40e0ff'], 18, 2.2, 0.9);
  else return false;
  return true;
}
// player.apply capture: the 3D canvas only (no page, no HUD, no other window), scaled to at most 640 px, a JPEG of at most 150 KB, answered to
// api/player/view. The player is told first. The copy is made in the same task as the render: the drawing buffer is not kept between frames.
const VIEW_MAX_PX = 640, VIEW_MAX_BYTES = 150 * 1024;
function captureView(id) {
  if (!renderer || !scene || BROADCAST) return false;
  const cv = renderer.domElement, W = cv.width, H = cv.height;
  if (!W || !H) return false;
  toast('An administrator asked for a picture of your 3D view', 5000);
  drawScene(0);
  const k = Math.min(1, VIEW_MAX_PX / Math.max(W, H)), w = Math.max(1, Math.round(W * k)), h = Math.max(1, Math.round(H * k));
  const c2 = document.createElement('canvas'); c2.width = w; c2.height = h;
  c2.getContext('2d').drawImage(cv, 0, 0, w, h);
  playerMod().then((P) => P.fitJpeg((q) => new Promise((res) => c2.toBlob(res, 'image/jpeg', q)), VIEW_MAX_BYTES)).then(async (blob) => {
    if (!blob) return;
    const bytes = new Uint8Array(await blob.arrayBuffer()); let bin = '';
    for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    await fetch('api/player/view', { method: 'POST', credentials: 'same-origin', headers: { 'content-type': 'application/json', 'x-office-request': '1' },
      body: JSON.stringify({ cid: officeCid(), id, w, h, data: btoa(bin) }) });
  }).catch(() => {});
  return true;
}
const playerMod = () => import('./player.js');
function enterGate(kind) {
  if (BROADCAST || GATE.on === kind) return;
  GATE.on = kind;
  if (LIVE.src) { LIVE.src.close(); LIVE.src = null; }
  if (wsync) wsync.close();   // no structure retry may outlive the gate
  const g = GATES[kind], el = $('#conn');
  el.innerHTML = `<i style="background:#9fb3c8"></i><b>${g.pill}</b><span></span>`; el.dataset.state = kind;
  $('#gateTitle').textContent = g.title; $('#gateText').textContent = g.text; $('#gate').hidden = false;
  clearInterval(GATE.timer);
  GATE.timer = setInterval(async () => { if ((await probe(fetch, BROADCAST ? '' : officeCid())) === 'ok') location.reload(); }, 15000);
}
async function boot() {
  if (!BROADCAST) { const g = await probe(fetch, officeCid()); if (g !== 'ok') { enterGate(g); return; } }
  // the structure request starts now, in parallel with the three.js import; the stage is drawn empty until it answers
  const worldP = loadWorldFiles(); worldP.catch(() => {});
  THREE = await loadThree();
  buildStage();
  const pick = await worldP;
  if (pick.source === 'gate') { enterGate(pick.gate); return; }
  if (!BROADCAST) { const bp = bootPill(pick); if (bp) setBootPill(bp); else { BOOT.pill = null; updateLiveChrome(); } }
  buildWorld();
  sliceTop = TOP;
  W.djGroup = new THREE.Group(); scene.add(W.djGroup); W.djHas = LEVELS[TOP].f.objects.some((x) => x.type && x.type.fixture === 'dj_booth'); W.djBase = null;
  wsync = createWorldSync({
    applySnapshot: (s) => applySnapshot(s), applyDelta: (d) => liveApply(d),
    fetchStructure: (signal) => fetch('api/world/structure', { cache: 'no-store', signal }).then((r) => { if (r.status === 404) enterGate('no-access'); if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); }),
    drawStructure: (st) => { const ok = drawStructure(st); if (ok) { if (st.valid === false && !st.view) setBootPill(BOOT_PILLS.invalid); else BOOT.pill = null; updateLiveChrome(); } return ok; },
    resync: () => LIVE.src && LIVE.src.resync && LIVE.src.resync(), drawn: pick.drawn, drawnView: pick.view,
    pinned: pick.source === 'version',   // a ?version=N preview stays on that version (worldsync.js)
  });
  cam.t = new THREE.Vector3(0, overviewY(), 0); cam.pitch = OVERVIEW_PITCH; cam.dist = innerWidth < 760 ? 165 : 118;
  initControls(); onResize();
  EVENTS = (await loadEvents()).slice().sort((a, b) => a.t_ms - b.t_ms);
  END = (EVENTS.length ? EVENTS[EVENTS.length - 1].t_ms : 0) + 6000;
  buildFloors(); buildTicks(); setMode('director'); applyQuality(RENDER.lite ? 1 : 0); applyLook();
  $('#qualSel').addEventListener('change', (e) => { setQuality(e.target.value); toast(`Quality: ${e.target.value.toUpperCase()}`); e.target.blur(); });
  $('#srcSel').addEventListener('change', (e) => {
    const v = e.target.value; e.target.blur();
    if (v.startsWith('stress-')) { LIVE.stressN = Number(v.slice(7)) || 1200; startSource('stress', 'user'); } else startSource(v, 'user');
  });
  const errWrap = $('#roErrWrap');   // absent from the broadcast page, which has no writer
  if (errWrap) {
    errWrap.addEventListener('click', () => { if (MODE === 'live') cleanup.click(); });
    errWrap.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); e.stopPropagation(); if (MODE === 'live') cleanup.click(); } });   // a div role=button: Enter and Space by hand, Space must not toggle replay
  }
  $('#roBlockWrap').addEventListener('click', () => { if (MODE === 'live') drawer.open('waiting', ''); else toast('Details are available on LIVE data'); });
  if (BROADCAST) applyTowerName('The AW Office'); else { loadTowerName(applyTowerName); setInterval(() => loadTowerName(applyTowerName), 30000); }
  $('#outageDemo').addEventListener('click', () => startSource('demo', 'outage'));
  P = pal(); skyT = 0; applyPalette(1);
  // ?source=demo|stress&n=… only picks which source this window shows; it never selects whose data
  const q = new URLSearchParams(location.search), want = BROADCAST ? null : q.get('source');
  if (BROADCAST) { MODE = 'live'; resetReplay(); setCrowd(0); END = Infinity; playing = true; speed = 1; document.body.classList.add('src-live', 'broadcast'); }
  else if (PREVIEW && !PREVIEW.failed) {
    // a stored version, structure only: no source, no agents
    document.body.classList.add('src-demo'); resetReplay(); setCrowd(0); END = Infinity; playing = false;
    mission('VERSION ' + PREVIEW.rev, 'STRUCTURE ONLY', 'a stored version of the world: no agents are drawn', '#8fd3ff'); updateLiveChrome();
  }
  else if (want === 'stress') { LIVE.stressN = clamp(Number(q.get('n')) || 1200, 0, CROWD_MAX); startSource('stress', 'user'); }
  else if (want === 'demo') startSource('demo', 'user');
  else startSource('live', 'user');
  if (!BROADCAST) window.__office = {
    get state() {
      const v = LIVE.view || {};
      return { source: MODE, connection: pillState(), transport: v.transport || '', upstream: v.upstream || '', lastSeq: LIVE.seq, snapshots: LIVE.snapshots, deltas: LIVE.deltas,
        roster: LIVE.roster.size, story: agents.size, crowd: synth.length, stats: LIVE.stats, rooms: LIVE.rooms,
        town: TOWN ? { scene: TOWN.scene, objects: TM.drawn, skipped: TM.skipped, cars: amb.cars.length, clouds: amb.clouds.length, stars: TM.stars ? TOWN.sky.stars : 0, sun: !!TM.sun, water: !!TM.sea, sky: skyMode } : null,
        world: { drawn: wsync.drawn, rebuilds: TOWER.rebuilds, lastRebuildMs: +TOWER.lastMs.toFixed(1), held: !!wsync.held, queued: wsync.queued, resyncs: wsync.stats.resyncs, preview: PREVIEW ? PREVIEW.rev : null }, gpu: { geometries: renderer.info.memory.geometries, textures: renderer.info.memory.textures, programs: renderer.info.programs ? renderer.info.programs.length : 0 },
        simTime, playing, mode, followName, sliceTop, lod, fps: Math.round(fps), frameWorkMs: +workMs.toFixed(2), jsMsExclRender: +jsMs.toFixed(2), drawCalls: renderer.info.render.calls, tris: renderer.info.render.triangles,
        agents: [...agents.values()].map((a) => ({ name: a.name, slug: a.slug, state: a.state, runs: a.runs || 0, b: a.b | 0, lvl: ((bld(a.b | 0).levels[a.i]) || {}).code, x: +a.x.toFixed(2), z: +a.z.toFixed(2), ry: +(a.ryR ?? a.ry).toFixed(2), chat: a.chat || '', slot: a.slot ? a.slot.h + '.' + a.slot.k : '', say: a.bubble && simTime < a.bubble.until ? a.bubble.text : '', moving: a.route.length > 0, inLift: a.inLift, phone: a.phone && a.phone.mode, task: a.task, tool: a.tool })),
        calls: calls.map((c) => c.id + ':' + c.phase + ':' + c.from.name + '>' + c.to.name), synth: synth.length, camDist: +cam.dist.toFixed(1), events: EVENTS.length, perfLevel: perf.level, quality: perf.pref, renderLite: RENDER.lite, renderMode: RENDER.auto ? 'auto' : RENDER.lite ? 'lite' : 'full', fpsCap: RENDER.cap, glRenderer: RENDER.gl };
    },
    log: () => logged.map((e) => ({ type: e.type, agent: e.agent, target: e.target || '', text: e.text || '', tool: e.tool || '' })),
    get player() { return player; }, startSource, drawStructure, promote, seek, applyEvent, setCrowd, setMode, setQuality, focusFloor, get scene() { return scene; }, setSlice, goHome, lookAt, get buildings() { return XB.map((r) => ({ id: r.id, floors: r.groups.length, slice: r.slice, at: r.o })); }, zoomBy, cam, setSpeed: (s) => { speed = s; }, setPlaying: (p) => { playing = p; }, get renderer() { return renderer; },
  };
  // the rooftop DJ is optional: a module that fails to load leaves the roof and the chip exactly as before. It is also a server-sent flag
  // (api/features): with `dj` off the module is never imported and the chip is hidden.
  // GFX > Cinematic is offered only while the server's `cinematic` flag is on (default off); cinematic.js is a 404 otherwise.
  FEATURES.then((fl) => { if (fl.cinematic) { const qs = $('#qualSel'); if (qs && !qs.querySelector('option[value="cinematic"]')) { const o = document.createElement('option'); o.value = 'cinematic'; o.textContent = 'Cinematic'; qs.appendChild(o); } } });
  FEATURES.then((fl) => {
    if (!fl.dj) { for (const id of ['djChip', 'djCtl']) { const el = document.getElementById(id); if (el) el.style.display = 'none'; } return null; }
    return import('./dj.js').then((m) => { W.djBase = levelY(TOP); W.djGroup.position.y = 0; djApi = m.init({ THREE, group: W.djGroup, top: W.djBase, makeChar, blk, mat, broadcast: BROADCAST, at: djSpot() }); if (djPending) djApi.setBroadcast(djPending); });
  })
    .catch((e) => console.warn('rooftop DJ unavailable', e && e.message));
  console.log('[the-aw-office] ready: source', MODE, '· three r' + THREE.REVISION);
  requestAnimationFrame((t) => { last = t; frame(t); });
  if (BROADCAST) {
    broadcastHooks = { applySnapshot, liveApply, djPush, drawn: () => frameCount > 2 };
    resolveBroadcast(broadcastHooks);
  }
}
let frameCount = 0;
boot().catch((e) => {
  if (BROADCAST) { $('#fatal h2').textContent = 'THE AW OFFICE'; $('#fatalMsg').textContent = 'The broadcast will resume shortly'; $('#fatal').hidden = false; return; }
  console.error(e); $('#fatalMsg').textContent = e.message || String(e); $('#fatal').hidden = false;
});
