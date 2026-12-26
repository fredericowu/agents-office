// Broadcast feed for broadcast.html. The only input is GET `state`: four band indexes (0-5), never a name, id or
// string from the platform. A fictional cast is built here from those bands and fed through the same
// applySnapshot / liveApply the live viewer uses.
import { broadcastReady } from './app.js';

const POLL_MS = 5000, FRESH_MS = 15000, BEAT_MS = 2000;
const REP = [0, 2, 4, 8, 15, 28];          // people shown for band 0..5
const GROUPS = [['atelier', 'Atelier'], ['foundry', 'Foundry'], ['observatory', 'Observatory'], ['workshop', 'Workshop']];
const NAMES = ('Ada Bo Cy Di Eli Fay Gus Hal Ivy Jo Kit Lu Mo Ned Oz Pia Quin Rae Sol Tess Uma Vic Wes Xan Yui Zed ' +
  'Abe Bea Cal Dee Eve Flo Gil Hugo Ida Jax Kai Lea Max Nia Oli Pam Ray Sue Tom Una Val Wyn Yara Zoe').split(' ');
const COLORS = ['#58a6ff', '#3ddc84', '#ff6ec7', '#ffb020', '#b18cff', '#40e0ff'];
const CAST = [];
for (let i = 0; i < 120; i++) {
  const g = GROUPS[i % GROUPS.length];
  CAST.push({ slug: 'cast-' + String(i).padStart(2, '0'), name: NAMES[i % NAMES.length] + (i >= NAMES.length ? ' ' + (1 + Math.floor(i / NAMES.length)) : ''), group: g[0], color: COLORS[i % COLORS.length], kind: 'agent' });
}
const EV = {
  working: ['task_assigned', { task: 'Task', text: 'Working' }],
  thinking: ['thinking', { text: 'Thinking' }],
  blocked: ['blocked', { text: 'Waiting' }],
  idle: ['agent_idle', { text: 'Idle' }],
};

let last = null, lastOkAt = 0, seq = 0, bands = null, cur = new Map();
const ok = (d) => d && d.v === 1 && d.status === 'ok' && d.bands && ['working', 'thinking', 'waiting', 'idle'].every((k) => Number.isInteger(d.bands[k]) && d.bands[k] >= 0 && d.bands[k] <= 5);

// who is in which state: each state owns a fixed slice of the cast, so a band change moves only people at its edge
const SLICE = { working: 0, thinking: 30, blocked: 60, idle: 90 };
function plan(b) {
  const want = new Map();
  for (const [k, st] of [['working', 'working'], ['thinking', 'thinking'], ['waiting', 'blocked'], ['idle', 'idle']]) {
    for (let n = 0; n < REP[b[k]]; n++) want.set(CAST[SLICE[st] + n].slug, st);
  }
  return want;
}
const occ = (slug) => 'o-' + slug;
const view = (slug, state) => ({ occ: occ(slug), slug, stag: 'x', state, runs: state === 'working' || state === 'thinking' ? 1 : 0, task: '', tool: '' });

function snapshot(want) {
  return { version: 2, seq: ++seq, groups: GROUPS.map(([slug, name]) => ({ slug, name })), agents: CAST,
    occupants: [...want].map(([slug, st]) => view(slug, st)), stats: {}, recent: [] };
}

function delta(hooks, want) {
  for (const [slug, st] of want) {
    const had = cur.get(slug);
    if (had === st) continue;
    const base = { seq: ++seq, occ: occ(slug), agent: slug, state: st, runs: st === 'working' || st === 'thinking' ? 1 : 0 };
    if (!had) hooks.liveApply({ ...base, type: 'agent_spawn', stag: 'x', state: 'idle', runs: 0, text: 'Arrives' });
    if (st !== 'idle' || had) { const [type, extra] = EV[st]; hooks.liveApply({ ...base, type, ...extra }); }
  }
  for (const slug of cur.keys()) if (!want.has(slug)) hooks.liveApply({ seq: ++seq, type: 'agent_home', occ: occ(slug), agent: slug, state: 'idle', quiet: true });
}

function apply(hooks, d) {
  const key = ['working', 'thinking', 'waiting', 'idle'].map((k) => d.bands[k]).join('.');
  if (key === bands) return;
  const want = plan(d.bands), first = bands === null;
  if (first) hooks.applySnapshot(snapshot(want)); else delta(hooks, want);
  bands = key; cur = want;
}

let ticket = 0;
async function tick(hooks) {
  const mine = ++ticket;  // a response that a newer poll has superseded is dropped
  try {
    const r = await fetch('state', { cache: 'no-store', signal: AbortSignal.timeout(4000) });
    const d = r.ok ? await r.json() : null;
    if (mine !== ticket) return;
    last = d;
    if (ok(d)) { lastOkAt = Date.now(); apply(hooks, d); }
    if (d && hooks.djPush) hooks.djPush(d.dj);   // optional: {on: 0|1, title}; dj.js validates it again
  } catch { if (mine === ticket) last = null; }
}

broadcastReady.then((hooks) => {
  tick(hooks); setInterval(() => tick(hooks), POLL_MS);
  // the shell lifts its cover only while these arrive: last answer ok, under 15 s old, and the scene has drawn
  setInterval(() => {
    if (ok(last) && Date.now() - lastOkAt < FRESH_MS && hooks.drawn()) parent.postMessage({ aw: 'heartbeat' }, '*');
  }, BEAT_MS);
});
