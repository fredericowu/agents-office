// Platform Ops wall boards (design office-platform-ops-v1, slices 2 and 3). Loaded by dynamic import from app.js when a world draws an `ops_board`
// fixture; a module that fails to load leaves the rest of the Office as it was. Self-contained: it owns its poll of `api/ops` and draws each
// board to a canvas texture on a wall panel. app.js has two hooks only (mount, dispose).
//
// Every board is text that reads without colour or motion: title, the feed state in words, "as of HH:MM:SS UTC", the window, and for a stale
// feed the last good time. An unavailable or off feed shows its reason and NO numbers. A reading the source did not give (null) is "no
// reading", never 0; a verified zero is 0. Boards render absolute values from the latest body only: nothing accumulates here.
//
// Slice 3: `ops_watcher` figures (scenery, never agents: no roster, no seat, no count, no label, no click target) whose pose is a pure function
// of the body (`watcherPose`), and call pulses on the traffic board when an edge's `last_at` advances between two bodies (`pulseStep`).

export const BOARDS = ['incidents', 'health', 'traffic', 'tools'];
export const TITLES = { incidents: 'Incident Watch', health: 'Infrastructure health', traffic: 'Agent traffic', tools: 'Tool calls' };
export const POLL_MS = 10000;
export const MAX_BACKOFF_MS = 60000;
export const DENIED = 'Not available for this view';
export const REASONS = {
  not_configured: 'not configured', unauthorized: 'not authorised', unreachable: 'unreachable', warming: 'warming up', bad_answer: 'bad answer',
};
const NO_READING = 'no reading';
const MAX_ROWS = 8;
export const MAX_LINES = 18;     // what one panel can paint (see paint): title, then 44 px lines down to the bottom edge
export const FRESH_S = 30, DEAD_S = 600;   // the backend's own thresholds (ops.py): a client that cannot reach it applies them to what it holds
export const FETCH_TIMEOUT_MS = 8000;

const isNum = (v) => typeof v === 'number' && Number.isFinite(v);
const pad = (n) => String(n).padStart(2, '0');
// A number the source gave, or "no reading": null / missing is never turned into 0.
export const num = (v) => (isNum(v) ? String(v) : NO_READING);

export function clock(ms) {
  if (!isNum(ms)) return NO_READING;
  const d = new Date(ms);
  return `${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())} UTC`;
}
export function windowText(s) {
  if (!isNum(s) || s <= 0) return '';
  if (s % 3600 === 0) return `last ${s / 3600} h`;
  if (s >= 120 && s % 60 === 0) return `last ${s / 60} min`;
  return `last ${s} s`;
}
export function ageText(s) {
  if (!isNum(s) || s < 0) return NO_READING;
  if (s < 90) return `${Math.round(s)} s`;
  if (s < 5400) return `${Math.round(s / 60)} min`;
  return `${Math.round(s / 3600)} h`;
}
export function reasonText(r) { return REASONS[r] || REASONS.unreachable; }

const L = (text, role = 'row', pin = false, key = null) => ({ text: String(text), role, pin, key });

// A feed the client has not heard about for a while is aged here with the backend's own thresholds: fresh past FRESH_S is stale, past DEAD_S
// it is dropped (unavailable, no numbers). `estNow` is the server's clock as estimated from the last answer.
export function ageFeed(feed, estNow) {
  if (!feed || typeof feed !== 'object' || !isNum(estNow) || !isNum(feed.as_of) || (feed.state !== 'fresh' && feed.state !== 'stale')) return feed;
  const age = (estNow - feed.as_of) / 1000;
  if (age > DEAD_S) return { state: 'unavailable', as_of: null, last_good: feed.as_of, window_s: feed.window_s, reason: feed.reason || 'unreachable', data: null };
  if (age > FRESH_S && feed.state === 'fresh') return { ...feed, state: 'stale', reason: 'unreachable' };
  return feed;
}

// The head every board shares. Returns { lines, show }: show is true only when the feed holds numbers worth drawing.
function head(board, feed) {
  const lines = [L(TITLES[board] || board, 'title')];
  if (!feed || typeof feed !== 'object') { lines.push(L('Feed: unavailable', 'state'), L(`Reason: ${reasonText('bad_answer')}`, 'warn')); return { lines, show: false }; }
  const st = feed.state;
  if (st === 'fresh') {
    const w = windowText(feed.window_s);
    lines.push(L('Feed: fresh', 'state'), L(`as of ${clock(feed.as_of)}${w ? ` · ${w}` : ''}`, 'dim'));
    return { lines, show: true };
  }
  if (st === 'stale') {
    const w = windowText(feed.window_s);
    lines.push(L('Feed: STALE', 'state'), L(`as of ${clock(feed.as_of)}${w ? ` · ${w}` : ''}`, 'dim'), L(`last good ${clock(feed.last_good)}`, 'warn'));
    if (feed.reason) lines.push(L(`Reason: ${reasonText(feed.reason)}`, 'warn'));
    return { lines, show: feed.data != null };
  }
  if (st === 'off') { lines.push(L('Feed: off', 'state'), L(`Reason: ${reasonText(feed.reason || 'not_configured')}`, 'warn')); return { lines, show: false }; }
  lines.push(L('Feed: unavailable', 'state'), L(`Reason: ${reasonText(feed.reason || 'unreachable')}`, 'warn'));
  if (isNum(feed.last_good)) lines.push(L(`last good ${clock(feed.last_good)}`, 'dim'));
  return { lines, show: false };
}

// The rows the backend left out (`overflow`) plus the rows this board does not have room for, so the totals still add up.
function overflowLine(lines, ov, what, dropped, calls) {
  const o = ov && typeof ov === 'object' ? ov : {};
  const n = (isNum(o[what]) ? o[what] : 0) + dropped.length;
  if (!n) return;
  const c = (isNum(o.calls) ? o.calls : 0) + dropped.reduce((a, r) => a + (isNum(calls(r)) ? calls(r) : 0), 0);
  lines.push(L(`+ ${n} more ${what} (${c} calls) not shown`, 'dim'));
}
function more(lines, n, what) { if (isNum(n) && n > 0) lines.push(L(`+ ${n} more ${what} not shown`, 'dim')); }

function incidentLines(d, now) {
  const out = [];
  const open = Array.isArray(d.open) ? d.open.slice() : [];
  const rank = (s) => (s === 'critical' ? 0 : s === 'warning' ? 1 : 2);
  open.sort((a, b) => rank(a.severity) - rank(b.severity) || (a.opened_at || 0) - (b.opened_at || 0));
  const sev = d.by_severity || {};
  out.push(L(`Open: ${open.length} · critical ${num(sev.critical)} · warning ${num(sev.warning)}`, 'row'));
  if (!open.length) out.push(L('No open incidents', 'row'));
  for (const r of open.slice(0, MAX_ROWS)) {
    const age = isNum(now) && isNum(r.opened_at) ? ageText((now - r.opened_at) / 1000) : NO_READING;
    out.push(L(`${String(r.severity || '?').toUpperCase()}  ${r.key}  (${age})`, r.severity === 'critical' ? 'warn' : 'row'));
  }
  more(out, open.length - MAX_ROWS, 'open');
  const rec = Array.isArray(d.recovered) ? d.recovered : [];
  out.push(L(`Recovered: ${rec.length}`, 'row'));
  for (const r of rec.slice(0, 4)) out.push(L(`${r.key}  cleared ${clock(r.cleared_at)}`, 'dim'));
  more(out, rec.length - 4, 'recovered');
  const src = d.sources && typeof d.sources === 'object' ? Object.keys(d.sources).sort() : [];
  out.push(L(`Sources: ${src.length ? src.map((k) => `${k} ${d.sources[k]}`).join(' · ') : NO_READING}`, 'dim', true));
  if (d.sources && d.sources.signoz === 'off') out.push(L('SigNoz feed is off: its incidents are not included', 'dim', true));
  return out;
}

function healthLines(d) {
  const out = [L(`Status: ${d.status === 'ok' ? 'ok' : d.status === 'degraded' ? 'DEGRADED' : NO_READING}`, d.status === 'ok' ? 'row' : 'warn')];
  out.push(L(`Core version: ${d.version || NO_READING}`), L(`Up since: ${isNum(d.up_since) ? clock(d.up_since) : NO_READING}`));
  const deg = Array.isArray(d.degraded) ? d.degraded : [];
  out.push(L(`Degraded components: ${deg.length}`, deg.length ? 'warn' : 'row'));
  for (const c of deg.slice(0, MAX_ROWS)) out.push(L(`  ${c.key}`, 'warn'));
  more(out, deg.length - MAX_ROWS, 'components');
  return out;
}

function trafficLines(d) {
  const out = [];
  const edges = Array.isArray(d.edges) ? d.edges : [];
  out.push(L('from > to · calls · failed · active', 'dim'));
  if (!edges.length) out.push(L('No agent-to-agent calls in the window'));
  for (const e of edges.slice(0, MAX_ROWS)) out.push(L(`${e.from} > ${e.to} · ${num(e.calls)} · ${num(e.failed)} · ${num(e.active)}`, 'row', false, edgeKey(e)));
  overflowLine(out, d.overflow, 'edges', edges.slice(MAX_ROWS), (e) => e.calls);
  const r = d.runs || {};
  out.push(L(`Runs: active ${num(r.active)} · finished 5 min ${num(r.finished_5m)} · failed 5 min ${num(r.failed_5m)}`));
  const ent = d.entries && typeof d.entries === 'object' ? Object.keys(d.entries).sort() : [];
  out.push(L(`Entries: ${ent.length ? ent.map((k) => `${k} ${num(d.entries[k])}`).join(' · ') : 'none'}`));
  out.push(L(`Unknown caller: ${num(d.unknown_caller)}`));
  return out;
}

function toolLines(d) {
  const out = [L('tool · calls · failed · p95', 'dim')];
  const rows = Array.isArray(d.rows) ? d.rows : [];
  if (!rows.length) out.push(L('No tool calls in the window'));
  for (const r of rows.slice(0, MAX_ROWS)) out.push(L(`${r.tool} · ${num(r.calls)} · ${num(r.failed)} · ${isNum(r.p95_ms) ? `${r.p95_ms} ms` : NO_READING}`));
  const s = d.sample || {};
  out.push(L(`p95 and failures over ${num(s.calls)} of ${num(s.of)} calls`, 'dim'));
  overflowLine(out, d.overflow, 'tools', rows.slice(MAX_ROWS), (r) => r.calls);
  out.push(L(`Total calls: ${num(d.total)}`));
  return out;
}

// The headline band: the few numbers a person looks for first, drawn large above the detail rows. Same rules as the rows: a reading the source
// did not give is "no reading", never 0. A time is split into value and unit so the value stays short enough to draw big.
const C = (cap, value) => ({ cap, value: String(value) });
const WORST = ['critical', 'warning'];
function incidentHeadline(d, now) {
  const open = Array.isArray(d.open) ? d.open : [];
  const sevs = open.map((r) => String((r && r.severity) || 'unknown'));
  const worst = !open.length ? 'none' : WORST.find((w) => sevs.includes(w)) || sevs[0];
  const times = open.map((r) => r && r.opened_at).filter(isNum);
  const oldest = !open.length ? 'none' : isNum(now) && times.length ? ageText((now - Math.min(...times)) / 1000) : NO_READING;
  return [C('open incidents', open.length), C('worst severity', worst), C('oldest open', oldest)];
}
function healthHeadline(d) {
  const deg = Array.isArray(d.degraded) ? d.degraded : [];
  const up = isNum(d.up_since) ? clock(d.up_since).replace(' UTC', '') : NO_READING;
  return [C('status', d.status === 'ok' ? 'ok' : d.status === 'degraded' ? 'DEGRADED' : NO_READING), C('degraded components', deg.length), C(isNum(d.up_since) ? 'up since (UTC)' : 'up since', up)];
}
function trafficHeadline(d) {
  const r = d.runs || {}, edges = Array.isArray(d.edges) ? d.edges : [], ov = d.overflow && typeof d.overflow === 'object' ? d.overflow : {};
  const calls = Array.isArray(d.edges) && edges.every((e) => e && isNum(e.calls)) ? edges.reduce((a, e) => a + e.calls, 0) + (isNum(ov.calls) ? ov.calls : 0) : null;
  return [C('active runs', num(r.active)), C('failed, 5 min', num(r.failed_5m)), C('calls in window', num(calls))];
}
function toolHeadline(d) {
  const rows = Array.isArray(d.rows) ? d.rows : [];
  const failed = rows.every((r) => r && isNum(r.failed)) ? rows.reduce((a, r) => a + r.failed, 0) : null;
  const slow = rows.filter((r) => r && isNum(r.p95_ms)).sort((a, b) => b.p95_ms - a.p95_ms)[0];
  const tool = slow ? String(slow.tool) : '';
  // the backend lists only the busiest tools and reads failures and p95 over a sample: when the list or the sample is partial, the captions say so
  const ov = d.overflow && typeof d.overflow === 'object' ? d.overflow : {}, s = d.sample && typeof d.sample === 'object' ? d.sample : {};
  const partial = (isNum(ov.tools) && ov.tools > 0) || (isNum(s.calls) && isNum(s.of) && s.calls < s.of);
  return [C('total calls', num(d.total)), C(partial ? 'failed, listed tools' : 'failed calls', num(failed)),
    C(`${partial ? 'slowest listed' : 'slowest p95'}${tool ? ` · ${tool.length > 16 ? `${tool.slice(0, 15)}…` : tool}` : ''}`, slow ? `${slow.p95_ms} ms` : NO_READING)];
}
const HEADLINE = { incidents: incidentHeadline, health: healthHeadline, traffic: trafficHeadline, tools: toolHeadline };

const BODY = { incidents: incidentLines, health: healthLines, traffic: trafficLines, tools: toolLines };

// Pure: one api/ops body (or null) to the lines of one board. `access` is 'ok' or 'denied' (the 404 case).
// denied draws the one line and nothing else, whatever body is passed.
// A board never has more lines than the panel can paint; the lines marked `pin` (the head, source coverage) are kept and the rows before them give way.
export function fit(lines, max = MAX_LINES) {
  if (lines.length <= max) return lines;
  const drop = lines.length - max + 1;     // one line is spent on the notice
  const keep = lines.map(() => true);
  let n = 0;
  for (let i = lines.length - 1; i >= 0 && n < drop; i--) if (!lines[i].pin) { keep[i] = false; n++; }
  const out = [], at = keep.lastIndexOf(false);
  lines.forEach((ln, i) => { if (keep[i]) out.push(ln); else if (i === at) out.push(L(`+ ${n} more lines not shown`, 'dim')); });
  return out;
}

// Pure: the three parts of one board. `head` is the pinned top (title, feed state, as-of, window), `headline` the few numbers a person looks
// for first ({ label, value } cells, none unless the feed holds numbers), `rows` the detail lines. denied / waiting / unknown give a head only.
export function boardPlan(board, body, access = 'ok', estNow, marks) {
  if (access === 'denied') return { head: [L(TITLES[board] || board, 'title'), L(DENIED, 'warn')], headline: [], rows: [] };
  if (!BODY[board]) return { head: [L(String(board), 'title'), L('Unknown board', 'warn')], headline: [], rows: [] };
  if (!body || typeof body !== 'object' || body.v !== 1 || !body.feeds || typeof body.feeds !== 'object') {
    return { head: [L(TITLES[board], 'title'), L('Waiting for the first reading', 'state')], headline: [], rows: [] };
  }
  const feed = ageFeed(body.feeds[board], estNow);
  const h = head(board, feed);
  h.lines.forEach((ln) => { ln.pin = true; });
  const live = h.show && feed.data && typeof feed.data === 'object';
  const now = isNum(estNow) ? estNow : body.now;
  const rows = live ? BODY[board](feed.data, now) : [];
  // static marker (reduced motion / lite): the row that just had a call says so in words
  if (marks && marks.size) for (const ln of rows) if (ln.key && marks.has(ln.key)) ln.text += ' · new';
  return { head: h.lines, headline: live ? HEADLINE[board](feed.data, now) : [], rows };
}

export function boardLines(board, body, access = 'ok', estNow, marks) {
  const p = boardPlan(board, body, access, estNow, marks);
  return fit([...p.head, ...p.rows]);
}

// The poll's state machine, pure so it is tested without a network: what to do with one answer.
export function nextState(prev, res) {
  if (res.status === 404 || res.status === 401 || res.status === 403) return { access: 'denied', body: null, failures: 0, stop: true };
  if (res.ok && res.body && res.body.v === 1) return { access: 'ok', body: res.body, at: res.at, failures: 0, stop: false };
  return { access: prev.access === 'denied' ? 'ok' : prev.access, body: prev.body, at: prev.at, failures: prev.failures + 1, stop: false };
}
export function delay(failures) { return Math.min(MAX_BACKOFF_MS, POLL_MS * 2 ** Math.min(failures, 3)); }


// ---------------------------------------------------------------- watchers (slice 3)
export const POSES = ['stand', 'lean', 'crossed', 'seated'];

// Which feed a board shows, aged exactly as the board ages it. `access` 'denied' or no body gives null (nothing to read).
export function feedOf(board, body, access = 'ok', estNow) {
  if (access === 'denied' || !body || typeof body !== 'object' || body.v !== 1 || !body.feeds || typeof body.feeds !== 'object') return null;
  const f = ageFeed(body.feeds[board], estNow);
  return f && typeof f === 'object' ? f : null;
}

// Pure: the pose of the figure that watches `board`, from the feed that board draws (null: denied, nothing read yet or a bad answer).
//   fresh and quiet -> stand · fresh with an open incident (incidents) or a degraded component (health) -> lean in, one arm raised toward the board
//   stale -> arms crossed · unavailable, off, denied, nothing read -> seated, head down.
// `index` only shifts the facing by a few degrees so a row of watchers does not look cloned; it never changes the pose. Same input, same output.
export function watcherPose(board, feed, index = 0) {
  const yaw = (((Math.trunc(index) % 5) + 5) % 5 - 2) * 0.06;
  const mk = (pose, extra = {}) => ({ pose, armRaised: false, headDown: false, yaw, ...extra });
  if (!feed || typeof feed !== 'object') return mk('seated', { headDown: true });
  if (feed.state === 'stale') return mk('crossed');
  if (feed.state !== 'fresh') return mk('seated', { headDown: true });
  const d = feed.data && typeof feed.data === 'object' ? feed.data : {};
  const concern = (board === 'incidents' && Array.isArray(d.open) && d.open.length > 0)
    || (board === 'health' && (d.status === 'degraded' || (Array.isArray(d.degraded) && d.degraded.length > 0)));
  return concern ? mk('lean', { armRaised: true }) : mk('stand');
}

// ---------------------------------------------------------------- call pulses (slice 3)
export const MAX_PULSES = 8;        // per poll, and so per frame: the board has MAX_ROWS rows
export const PULSE_MS = 1200;
export const MAX_SEEN = 256;
export const edgeKey = (e) => `${e.from} > ${e.to}`;

// Pure: the last_at of every edge of a FRESH traffic feed, or null when the feed cannot be trusted to say what is new.
export function edgeTimes(feed) {
  if (!feed || typeof feed !== 'object' || feed.state !== 'fresh' || !feed.data || !Array.isArray(feed.data.edges)) return null;
  const m = new Map();
  for (const e of feed.data.edges) if (e && isNum(e.last_at) && typeof e.from === 'string' && typeof e.to === 'string') m.set(edgeKey(e), e.last_at);
  return m;
}

// Pure: one poll's pulse decision. `prev` is { seen: Map(key -> last_at), asOf } or null (no baseline: first body, reconnect, failed or denied read,
// tab resumed). Returns { next, pulses }: the new baseline and the keys to pulse (at most `cap`, newest first). Nothing is ever synthesised:
// a key pulses only if its last_at is later than what was seen for it, or (a key not seen at all) later than the previous body's as_of.
// `seen` keeps the largest last_at ever seen per key, so an edge that drops out of the ranking and returns does not pulse twice.
export function pulseStep(prev, feed, cap = MAX_PULSES) {
  const times = edgeTimes(feed);
  if (!times) return { next: null, pulses: [] };
  const asOf = isNum(feed.as_of) ? feed.as_of : null;
  const seen = new Map(prev ? prev.seen : []);
  const hits = [];
  const shown = new Set(feed.data.edges.slice(0, MAX_ROWS).filter((e) => e && typeof e.from === 'string' && typeof e.to === 'string').map(edgeKey));   // only rows the board draws
  if (prev) for (const [k, t] of times) {
    if (!shown.has(k)) continue;
    const was = seen.get(k);
    if (was === undefined ? (isNum(prev.asOf) && t > prev.asOf) : t > was) hits.push([k, t]);
  }
  for (const [k, t] of times) if (!(seen.get(k) >= t)) seen.set(k, t);
  if (seen.size > MAX_SEEN) {
    const keep = [...seen].sort((a, b) => b[1] - a[1]).slice(0, MAX_SEEN);
    seen.clear(); for (const [k, t] of keep) seen.set(k, t);
  }
  hits.sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1));
  return { next: { seen, asOf }, pulses: hits.slice(0, cap).map((h) => h[0]) };
}

// Pure: strength 1 -> 0 over PULSE_MS.
export const pulseStrength = (ageMs) => (ageMs >= 0 && ageMs < PULSE_MS ? 1 - ageMs / PULSE_MS : 0);

// ---------------------------------------------------------------- size, layout and arrival (pure)
// A board is drawn on a fixed design canvas (DESIGN, 16:9) and the plane it is painted on is as large as the wall allows, so a board reads the same
// at any floor height: only its world size changes. Type sizes are design pixels; at the arrival distance of a two-board wall (about 0.37 screen
// pixels per design pixel at 1280 x 800) the detail text is ~13 px and the headline digits ~26 px tall.
export const DESIGN = { W: 1536, H: 864 };
export const ASPECT = DESIGN.W / DESIGN.H;
export const TEXTURE = { W: 2048, H: 1152 };          // what the canvas really holds: the design, drawn 4/3 larger so the text stays sharp
export const FONT = { title: 56, row: 36, cap: 34, value: 104 };
export const STEP = { title: 76, head: 44, row: 46, cap: 40, value: 108 };
export const FILL = 0.75, WALL_GAP = 1, CEILING = 0.9, MIN_ROOM = 0.5;

// Pure: the largest 16:9 board a wall of height `h` gives, no wider than `room` (world units).
export function boardSize(h, room = Infinity) {
  const hh = Math.max(0.5, Math.min(h * FILL, h - CEILING - 0.8, Math.max(MIN_ROOM, room) / ASPECT));   // clear of the floor and of the ceiling band
  return { w: hh * ASPECT, h: hh };
}

// Pure: the boards that hang on one wall. `xs` are the positions the world file gave along the wall, `lo`..`hi` the room the wall leaves (clear of
// the lift shaft and the corner pillars), `h` the floor height. Every board gets the same size; two or more are laid side by side in the order
// of `xs`, WALL_GAP apart and centred in the room, so they can never overlap each other or leave the room; a lone board keeps its place, clamped
// to the room. Returns [{ u, w, h, cy }] in the order of `xs`: u the centre along the wall, cy the centre above the floor top.
export function planWall({ h, lo, hi, xs, aspect, frame }) {
  const n = xs.length;
  if (!n) return [];
  const room = Math.max(0, hi - lo), order = xs.map((x, i) => i).sort((a, b) => xs[a] - xs[b] || a - b), out = new Array(n);
  const cols = aspect > 0 || frame ? bestColumns({ h, room, n, aspect, frame }) : n;   // without a viewing rectangle the boards stand side by side, as they always did
  const rows = Math.ceil(n / cols), sz = gridSize(h, room, cols, rows);
  const stackH = rows * sz.h + (rows - 1) * WALL_GAP, mid = Math.max(stackH / 2 + 0.4, Math.min(h * 0.5, h - CEILING - stackH / 2));
  if (n === 1) { const half = sz.w / 2 + WALL_GAP; out[0] = { u: lo + half <= hi - half ? Math.min(Math.max(xs[0], lo + half), hi - half) : (lo + hi) / 2, ...sz, cy: mid }; return out; }
  order.forEach((i, k) => {
    const row = Math.floor(k / cols), col = k % cols, inRow = Math.min(cols, n - row * cols), total = inRow * sz.w + (inRow - 1) * WALL_GAP;
    out[i] = { u: lo + (room - total) / 2 + sz.w / 2 + col * (sz.w + WALL_GAP), ...sz, cy: mid + ((rows - 1) / 2 - row) * (sz.h + WALL_GAP) };
  });
  return out;
}
// Pure: the size of every board of a `cols` x `rows` grid on a wall of height `h` whose room is `room` wide. One row is boardSize(h, per) exactly.
function gridSize(h, room, cols, rows) {
  const sz = boardSize(h, (room - (cols + 1) * WALL_GAP) / cols);
  if (rows < 2) return sz;
  const hh = Math.max(0.5, Math.min(sz.h, (h - CEILING - 0.8 - (rows - 1) * WALL_GAP) / rows));
  return { w: hh * ASPECT, h: hh };
}
// Pure: how many boards go in a row (the rest stack) so that each board is largest on screen when the whole wall is framed in a viewing rectangle
// `aspect` wide (width / height, pixels), or in the rectangle `frame(wallW, wallH)` gives for a wall of that size (world units). Side by side wins every tie, so a wide rectangle keeps the old arrangement.
export function bestColumns({ h, room, n, aspect, frame }) {
  let best = n, score = -1;
  for (let c = n; c >= 1; c--) {
    const rows = Math.ceil(n / c), sz = gridSize(h, room, c, rows), w = c * sz.w + (c - 1) * WALL_GAP, hh = rows * sz.h + (rows - 1) * WALL_GAP;
    const f = frame ? frame(w, hh) : { l: 0, t: 0, r: aspect, b: 1 };
    const s = sz.w * Math.min((f.r - f.l) / w, (f.b - f.t) / hh);
    if (s > score + 1e-9) { score = s; best = c; }
  }
  return best;
}

// Pure: the camera pose that frames a rectangle of boards `rect` ({ x, y, z, w, h, rot }: its centre, size and the way it faces) whole, with a
// margin, for a vertical field of view of `fov` degrees at `aspect`. Looks straight at it, a little above level.
export const FRAME_MARGIN = 1.08, FRAME_PITCH = 0.06;
// `view` ({ w, h, free: { l, t, r, b } }, pixels) is the part of a w x h canvas that nothing covers: the wall is framed whole inside it and its
// centre lands on the centre of it. Without a view the whole canvas is free (the pose is the same as it always was).
export function focusPose(rect, fov = 45, aspect = 1.6, view = null) {
  const tv = Math.tan((Math.max(1, fov) * Math.PI) / 360), th = tv * Math.max(0.2, aspect);
  const f = freeFraction(view), yaw = rad(rect.rot);
  const dist = Math.max((rect.w / 2) * FRAME_MARGIN / (th * f.w), (rect.h / 2) * FRAME_MARGIN / (tv * f.h)) + 0.5;
  const nx = f.cx * 2 - 1, ny = 1 - f.cy * 2;                      // where the centre of the free rectangle sits on screen, -1..1, y up
  const sx = -nx * dist * th, sy = -ny * dist * tv, sp = Math.sin(FRAME_PITCH), cp = Math.cos(FRAME_PITCH);
  const rx = Math.cos(yaw), rz = -Math.sin(yaw), fx = -Math.sin(yaw), fz = -Math.cos(yaw);       // the camera's right and forward, on the floor
  return { t: { x: rect.x + rx * sx + fx * sp * sy, y: rect.y + cp * sy, z: rect.z + rz * sx + fz * sp * sy }, yaw, pitch: FRAME_PITCH, dist };
}
function freeFraction(view) {
  const ok = view && view.w > 0 && view.h > 0 && view.free && view.free.r - view.free.l > 1 && view.free.b - view.free.t > 1;
  if (!ok) return { w: 1, h: 1, cx: 0.5, cy: 0.5 };
  const { l, t, r, b } = view.free;
  return { w: (r - l) / view.w, h: (b - t) / view.h, cx: (l + r) / 2 / view.w, cy: (t + b) / 2 / view.h };
}

// Pure: is the camera `cur` ({ t, yaw, pitch, dist }) still at the pose `goal` that the arrival set? Any pan, orbit or zoom since then says no.
export function poseUntouched(cur, goal) {
  const d = (a, b) => Math.hypot(a.x - b.x, a.y - b.y, a.z - b.z), dy = Math.atan2(Math.sin(cur.yaw - goal.yaw), Math.cos(cur.yaw - goal.yaw));
  return d(cur.t, goal.t) < 0.5 && Math.abs(dy) < 0.01 && Math.abs(cur.pitch - goal.pitch) < 0.01 && Math.abs(cur.dist - goal.dist) < 0.5;
}

// Pure: the rectangle of a w x h canvas that none of the `blocks` ({ l, t, r, b }, pixels) covers. Each block that still overlaps the rectangle is cut
// away from the side that leaves the most room, the largest block first. With `fit` ({ w, h }, the world size of the wall to be framed) "room" is the
// scale the wall can be drawn at (pixels per world unit), so a block is cut from the side that lets the wall be largest, not the side with most area;
// without it, room is area. Blocks that miss the rectangle, or are empty, change nothing.
export function freeRect(w, h, blocks, fit = null) {
  let q = { l: 0, t: 0, r: w, b: h };
  const area = (k) => Math.max(0, k.r - k.l) * Math.max(0, k.b - k.t);
  const room = (k) => (fit && fit.w > 0 && fit.h > 0 ? Math.min(Math.max(0, k.r - k.l) / fit.w, Math.max(0, k.b - k.t) / fit.h) : area(k));
  const better = (o, best) => room(o) > room(best) + 1e-9 || (Math.abs(room(o) - room(best)) <= 1e-9 && area(o) > area(best));
  for (const k of blocks.filter((x) => x && area(x) > 0).sort((a, b) => area(b) - area(a))) {
    if (k.l >= q.r || k.r <= q.l || k.t >= q.b || k.b <= q.t) continue;
    const opts = [{ ...q, r: Math.max(q.l, k.l) }, { ...q, l: Math.min(q.r, k.r) }, { ...q, b: Math.max(q.t, k.t) }, { ...q, t: Math.min(q.b, k.b) }];
    q = opts.reduce((best, o) => (better(o, best) ? o : best));
  }
  return q;
}

// Pure: where everything on a board is drawn, in design pixels, and how many detail rows fit. Items: { text, x, y, px, role, bold, key }.
export function layoutBoard(plan) {
  const { W, H } = DESIGN, items = [], pad = 40, bottom = H - 26;
  let y = 12;
  const put = (text, role, px, step, extra = {}) => { y += step; items.push({ text, x: pad, y, px, role, bold: false, key: null, ...extra }); };
  const [title, ...rest] = plan.head;
  if (title) put(title.text, 'title', FONT.title, STEP.title - 14, { bold: true });
  for (const ln of rest) put(ln.text, ln.role, FONT.row, STEP.head);
  if (plan.headline.length) {
    const n = plan.headline.length, cw = (W - 2 * pad) / n;
    y += 14;
    plan.headline.forEach((c, i) => {
      const x = pad + i * cw, cap = c.cap.length > 26 ? `${c.cap.slice(0, 25)}…` : c.cap;
      const px = Math.min(FONT.value, Math.floor((cw - 24) / (0.62 * Math.max(1, c.value.length))));
      items.push({ text: cap, x, y: y + STEP.cap, px: FONT.cap, role: 'dim', bold: false, key: null, band: 'cap' });
      items.push({ text: c.value, x, y: y + STEP.cap + STEP.value - 18, px, role: c.value === NO_READING ? 'dim' : 'value', bold: true, key: null, band: 'value' });
    });
    y += STEP.cap + STEP.value;
  }
  const cap = Math.max(0, Math.floor((bottom - y) / STEP.row));
  const rows = plan.rows.length > cap ? fit(plan.rows, Math.max(1, cap)) : plan.rows;
  for (const ln of rows.slice(0, cap)) { put(ln.text, ln.role, FONT.row, STEP.row, { key: ln.key }); }
  return { items, capacity: cap, rows: Math.min(rows.length, cap) };
}

// ---------------------------------------------------------------- drawing (browser only)
const COLORS = { title: '#ffd166', state: '#8fe3ff', row: '#f4f1ff', dim: '#b8b2d6', warn: '#ff9aa8', value: '#ffffff' };
const MONO = 'ui-monospace, Menlo, Consolas, monospace';

function paint(ctx, plan, pulses, nowMs) {
  const { W, H } = DESIGN, k = TEXTURE.W / W;
  ctx.setTransform(k, 0, 0, k, 0, 0);
  ctx.fillStyle = '#14101f'; ctx.fillRect(0, 0, W, H);
  ctx.fillStyle = '#2b2442'; ctx.fillRect(0, 0, W, 12); ctx.fillRect(0, H - 12, W, 12);
  const lay = layoutBoard(plan);
  ctx.textBaseline = 'alphabetic';
  for (const it of lay.items) {
    const s = it.key && pulses && pulses.has(it.key) ? pulseStrength(nowMs - pulses.get(it.key)) : 0;
    if (s > 0) { ctx.fillStyle = `rgba(255,209,102,${(0.12 + 0.4 * s).toFixed(2)})`; ctx.fillRect(20, it.y - 34, W - 40, 46); ctx.fillStyle = '#ffd166'; ctx.fillRect(20, it.y - 34, 10, 46); }
    ctx.font = `${it.bold ? 'bold ' : ''}${it.px}px ${MONO}`;
    ctx.fillStyle = COLORS[it.role] || COLORS.row;
    const room = Math.floor((W - 40 - it.x) / (it.px * 0.6));
    ctx.fillText(it.text.length > room ? it.text.slice(0, Math.max(1, room - 1)) + '…' : it.text, it.x, it.y);
  }
}

const mounts = new Set();       // boards and watchers: { kind: 'board' | 'watcher', panel, ... }
let state = { access: 'ok', body: null, failures: 0 };
let timer = null, inflight = null;
let base = null;                // the pulse baseline (pulseStep); null until a good body has been seen
const pulses = new Map();       // the small list the render loop draws: edge key -> start (clockMs)
let marks = new Set();          // reduced motion / lite: the rows that had a call in the latest poll, drawn as text
let lastPaint = 0, dirty = false, litePref = () => false;
const clockMs = () => (typeof performance !== 'undefined' ? performance.now() : Date.now());
const reduced = () => typeof matchMedia === 'function' && !!matchMedia('(prefers-reduced-motion: reduce)').matches;
export const staticMarkers = () => reduced() || litePref();

function visible(m) { for (let o = m.panel; o; o = o.parent) if (o.visible === false) return false; return inView(m); }
// On screen = inside the camera's view frustum (when app.js gave the camera): a board behind the viewer, or far off to the side, does not poll.
let frustum = null, viewM = null;
function inView(m) {
  const { THREE, camera, panel } = m;
  if (!camera || !THREE || !THREE.Frustum || !THREE.Matrix4) return true;
  try {
    frustum = frustum || new THREE.Frustum(); viewM = viewM || new THREE.Matrix4();
    camera.updateMatrixWorld(); panel.updateWorldMatrix(true, false);
    frustum.setFromProjectionMatrix(viewM.multiplyMatrices(camera.projectionMatrix, camera.matrixWorldInverse));
    return frustum.intersectsObject(panel) !== false;
  } catch (e) { return true; }   // a camera we cannot read must not silence the boards
}
// Boards decide (they have a panel the frustum can test); a watcher is scenery on the same feed. Only a world with watchers and no board falls back to them.
function pollWorthy() { const all = [...mounts], boards = all.filter((m) => m.kind === 'board'); return (boards.length ? boards : all).some(visible); }
function estNow() { return state.body && isNum(state.body.now) && isNum(state.at) ? state.body.now + (Date.now() - state.at) : undefined; }
function drawBoard(m, nowMs) { m.stale = false; paint(m.ctx, boardPlan(m.board, state.body, state.access, estNow(), m.board === 'traffic' ? marks : undefined), m.board === 'traffic' ? pulses : null, nowMs); m.tex.needsUpdate = true; }
function drawWatcher(m) {
  const p = watcherPose(m.board, feedOf(m.board, state.body, state.access, estNow()), m.index), sig = JSON.stringify(p);
  if (sig !== m.sig) { m.sig = sig; applyPose(m, p); }
}
function redraw() { const t = clockMs(); for (const m of mounts) { if (m.kind === 'watcher') drawWatcher(m); else drawBoard(m, t); } }
function wanted() { return mounts.size > 0 && state.access !== 'denied' && !(typeof document !== 'undefined' && document.hidden) && pollWorthy(); }
function schedule(ms) { clearTimeout(timer); timer = null; if (mounts.size && state.access !== 'denied') timer = setTimeout(tick, ms); }
// A baseline is dropped (no pulse for anything already there) whenever the client cannot vouch for continuity: tab hidden, floor sliced away, failed or denied read.
function rebaseline() { if (pulses.size || marks.size) markStale(); base = null; pulses.clear(); marks = new Set(); }
// Traffic canvases that still show a pulse or marker repaint on their next visible frame, even when the floor was hidden while it ended.
function markStale() { dirty = true; for (const m of mounts) if (m.kind === 'board' && m.board === 'traffic') m.stale = true; }
// One answer in: the pulse decision. Failed or denied reads and a feed that is not fresh give no baseline.
function observe(res, st) {
  if (!(res.ok && res.body && res.body.v === 1) || st.access !== 'ok' || !st.body) { rebaseline(); return; }
  const r = pulseStep(base, st.body.feeds && st.body.feeds.traffic, MAX_PULSES);
  base = r.next;
  if (staticMarkers()) { pulses.clear(); marks = new Set(r.pulses); return; }
  marks = new Set();
  const t = clockMs();
  for (const k of r.pulses) pulses.set(k, t);
  while (pulses.size > MAX_PULSES) pulses.delete(pulses.keys().next().value);
}

// app.js hook 3, once per rendered frame: expire and repaint the traffic boards while a pulse is alive. No timers of its own; <= 20 repaints/s.
export function frame(nowMs) {
  if ((!pulses.size && !dirty) || nowMs - lastPaint < 50) return;
  lastPaint = nowMs;
  let ended = false;
  for (const [k, t0] of pulses) if (nowMs - t0 >= PULSE_MS) { pulses.delete(k); ended = true; }
  if (ended) markStale();
  dirty = false;
  for (const m of mounts) if (m.kind === 'board' && m.board === 'traffic') { if ((pulses.size || m.stale) && visible(m)) drawBoard(m, nowMs); else if (m.stale) dirty = true; }
}

async function tick() {
  timer = null;
  if (inflight || !mounts.size || state.access === 'denied') return;
  if (!wanted()) { rebaseline(); schedule(POLL_MS); return; }
  const ctl = new AbortController(); inflight = ctl;
  const guard = setTimeout(() => ctl.abort(), FETCH_TIMEOUT_MS);    // covers the headers and the body: a stalled answer is a failure, not a hang
  let res;
  try {
    const r = await fetch('api/ops', { cache: 'no-store', signal: ctl.signal });
    res = { status: r.status, ok: r.ok, at: Date.now(), body: r.ok ? await r.json().catch(() => null) : null };
  } catch (e) { res = { status: 0, ok: false, body: null }; }
  clearTimeout(guard);
  if (inflight !== ctl) return;   // disposed while in flight
  inflight = null;
  state = nextState(state, res);
  observe(res, state);
  redraw();
  schedule(delay(state.failures));
}
if (typeof document !== 'undefined') document.addEventListener('visibilitychange', () => { rebaseline(); if (!document.hidden && mounts.size && !timer && !inflight) schedule(0); });

// A board is a plane the world file puts at the wall's face, so its depth matched the wall's and the two z-fought (dither, hatching). It stands
// BOARD_GAP clear of the wall along its own normal (the camera's 24-bit depth resolves ~0.014 at its far end, 0.1 is well past that) and carries a
// polygon offset toward the camera for the grazing angles the gap alone does not cover. Pure: the plane's position from `at` ({x, y, z, rot}).
export const BOARD_GAP = 0.1;
export function panelPosition(at, h = 16, cy) {
  const r = rad(at.rot);
  return { x: at.x + Math.sin(r) * BOARD_GAP, y: at.y + (isNum(cy) ? cy : Math.min(h * 0.45, 7.5)), z: at.z + Math.cos(r) * BOARD_GAP };
}

// app.js hook 1: draw one board. `at` is {x, y, z, rot} in `group`'s space (y = floor top), `h` the floor height. `lite` (optional) says whether the
// lite render mode is on. Returns { dispose }.
export function mount({ THREE, group, board, at, h = 16, lite, size, camera }) {
  if (!BOARDS.includes(board)) return { dispose() {} };
  if (typeof lite === 'function') litePref = lite;
  const sz = size && isNum(size.w) && isNum(size.h) ? size : { ...boardSize(h, 12), cy: undefined };
  const canvas = document.createElement('canvas'); canvas.width = TEXTURE.W; canvas.height = TEXTURE.H;
  const ctx = canvas.getContext('2d'), tex = new THREE.CanvasTexture(canvas);
  if (THREE.SRGBColorSpace) tex.colorSpace = THREE.SRGBColorSpace;
  // sharp at a distance: mipmaps between sizes and anisotropic filtering at the grazing angles (the renderer clamps it to what the GPU has)
  if (THREE.LinearMipmapLinearFilter) { tex.generateMipmaps = true; tex.minFilter = THREE.LinearMipmapLinearFilter; tex.magFilter = THREE.LinearFilter; }
  tex.anisotropy = 16;
  const geo = new THREE.PlaneGeometry(sz.w, sz.h), mat = new THREE.MeshBasicMaterial({ map: tex, toneMapped: false, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2 });
  const panel = new THREE.Mesh(geo, mat);
  { const q = panelPosition(at, h, sz.cy); panel.position.set(q.x, q.y, q.z); } panel.rotation.y = ((at.rot || 0) * Math.PI) / 180;
  group.add(panel);
  const m = { kind: 'board', board, ctx, tex, panel, THREE, camera };
  mounts.add(m);
  drawBoard(m, clockMs());
  if (!timer && !inflight) schedule(0);
  return { dispose() { mounts.delete(m); group.remove(panel); geo.dispose(); mat.dispose(); tex.dispose(); idle(); } };
}

// The last mount gone: stop polling and forget the body (a body fetched with one key is never shown under another).
function idle() {
  if (mounts.size) return;
  clearTimeout(timer); timer = null; if (inflight) { inflight.abort(); inflight = null; }
  state = { access: 'ok', body: null, failures: 0 }; rebaseline();
}

// ---------------------------------------------------------------- watcher figures (browser only)
const rad = (d) => ((d || 0) * Math.PI) / 180;
// Joint angles for a pose. The figure faces +z of its group (its `rot` says where that is), rotation.x > 0 tips a part forward.
export function jointsFor(p) {
  const z = { rigX: 0, rigY: 0, armL: [0, 0], armR: [0, 0], legX: 0, headX: 0, stool: false };   // arm: [x, z]
  if (p.pose === 'lean') return { ...z, rigX: 0.28, headX: -0.1, armR: p.armRaised ? [-2.0, 0] : [0, 0] };
  if (p.pose === 'crossed') return { ...z, armL: [-1.0, 0.6], armR: [-1.0, -0.6] };
  if (p.pose === 'seated') return { ...z, rigY: -0.33, legX: -1.45, headX: p.headDown ? 0.55 : 0, armL: [-0.6, 0], armR: [-0.6, 0], stool: true };
  return z;
}
function applyPose(m, p) {
  const j = jointsFor(p), c = m.c;
  c.rig.rotation.x = j.rigX; c.rig.position.y = j.rigY; c.head.rotation.x = j.headX;
  c.legL.rotation.x = c.legR.rotation.x = j.legX;
  c.armL.rotation.set(j.armL[0], 0, j.armL[1]); c.armR.rotation.set(j.armR[0], 0, j.armR[1]);
  m.stool.visible = j.stool;
  c.g.rotation.y = m.rotY + p.yaw;
}

// app.js hook 1b: one watcher. Scenery: `makeChar` builds the body only; nothing is registered anywhere (no roster, no seat, no label, no
// `userData.agent`, so nothing can pick it). `look(index)` gives its outfit. Returns { dispose }.
export function mountWatcher({ THREE, group, board, at, makeChar, look, index = 0, lite }) {
  if (!BOARDS.includes(board) || typeof makeChar !== 'function') return { dispose() {} };
  if (typeof lite === 'function') litePref = lite;
  const c = makeChar(look(index));
  c.ring.visible = false; c.beacon.visible = false; c.orb.visible = false;
  c.g.position.set(at.x, at.y, at.z);
  const geo = new THREE.BoxGeometry(0.9, 0.44, 0.9), mat = new THREE.MeshLambertMaterial({ color: '#4a3a5e' });
  const stool = new THREE.Mesh(geo, mat); stool.position.set(0, 0.22, 0); stool.visible = false; c.g.add(stool);
  group.add(c.g);
  const m = { kind: 'watcher', board, index, c, stool, rotY: rad(at.rot), sig: '', panel: c.g };
  mounts.add(m);
  drawWatcher(m);
  if (!timer && !inflight) schedule(0);
  return { dispose() { mounts.delete(m); group.remove(c.g); geo.dispose(); mat.dispose(); for (const o of c.own || []) o.dispose(); idle(); } };
}
