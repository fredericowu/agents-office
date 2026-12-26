// The play channel client (the service design, section 5): a WebSocket to `api/play` that carries this tab's pose out at up to
// 10 per second and the other players' poses back as `snap` frames. Pure (no DOM): the socket, the timers and the clock are injected.
//   out   { t:'pose', seq, building, floor, x, y, z, heading, mode, view?, anim }   only when the pose changed, and once a second while standing still
//   in    hello { id, person, look, tick_ms } | snap { players, left } | look { looks: { person id: catalogue look } } | fix { reason, pose } | sys { code, retry_s | reason, cap }   (code: flood | kicked | spectator (the room is full or overloaded: you watch, you are not drawn) | busy (the process is at its socket cap: slow frame only))
// `id` is this tab's connection id, `person` the account's avatar id (every tab of one account is one avatar: the id other players see). A `look` frame
// arrives before the first snap that lists a person and again only when that person's look changes: it never rides on a pose.
// The first `snap` after a `hello` states the whole room (full: true); later ones carry only the players that changed plus the ids that left.
// A tab that cannot open the socket (blocked, refused, a proxy in the way) simply never reports `open`: the app keeps the slow `players` frame.
export const POSE_MS = 100;
export const KEEPALIVE_MS = 1000;
export const BACKOFF_MS = [1000, 2000, 4000, 8000, 15000];
export const REFUSED_MS = 60000;   // closed by the server on purpose (refused, flooded, kicked, replaced): do not hammer it

export function playUrl(base, cid) {
  const u = new URL('api/play', base);
  u.protocol = u.protocol === 'https:' ? 'wss:' : 'ws:';
  u.search = '';
  u.hash = '';
  u.searchParams.set('cid', cid);
  return u.toString();
}

const same = (a, b) => !!b && a.b === b.b && a.f === b.f && a.mode === b.mode && a.view === b.view && Math.abs(a.x - b.x) < 0.01 && Math.abs(a.y - b.y) < 0.01
  && Math.abs(a.z - b.z) < 0.01 && Math.abs(a.heading - b.heading) < 0.001;
const fin = (v) => typeof v === 'number' && Number.isFinite(v);

// getPose() -> null | { b, f, x, y, z, heading, mode, view, anim }   (building-local, as player.state() reports it)
export function createPlay({ url, getPose, onSnap, onFix, onState, onLook, onSys, wsFactory = (u) => new WebSocket(u), setTimer = setInterval, clearTimer = clearInterval,
  setLater = setTimeout, clearLater = clearTimeout, now = () => Date.now() } = {}) {
  let ws = null, st = 'down', seq = 0, last = null, lastAt = -Infinity, full = true, tries = 0, retryT = null, stopped = false, id = '', person = '', watching = false;
  const set = (s) => { if (s !== st) { st = s; try { onState && onState(s); } catch (_) { /* a listener must not break the socket */ } } };

  function send(p) {
    seq += 1;
    const msg = { t: 'pose', seq, building: p.b, floor: p.f, x: p.x, y: p.y, z: p.z, heading: p.heading, mode: p.mode, anim: p.anim === true };
    if (p.view === 'orbit' || p.view === 'first_person' || p.view === 'third_person') msg.view = p.view;
    try { ws.send(JSON.stringify(msg)); } catch (_) { return false; }
    last = p; lastAt = now();
    return true;
  }

  function tick() {
    if (st !== 'open' || !ws || watching) return 'idle';   // a spectator (or a watch key) only receives
    let p = null;
    try { p = getPose(); } catch (_) { p = null; }
    if (!p || typeof p.b !== 'string' || !p.b || !fin(p.x) || !fin(p.y) || !fin(p.z) || !Number.isInteger(p.f)) return 'skip';
    p = { ...p, heading: fin(p.heading) ? p.heading : 0, mode: p.mode === 'character' ? 'character' : 'fly' };
    if (same(p, last) && now() - lastAt < KEEPALIVE_MS) return 'same';
    return send(p) ? 'sent' : 'error';
  }

  function schedule(ms) {
    if (stopped) return;
    clearLater(retryT);
    retryT = setLater(connect, ms);
  }

  function connect() {
    if (stopped || ws) return;
    let sock;
    try { sock = wsFactory(url); } catch (_) { tries += 1; schedule(BACKOFF_MS[Math.min(tries, BACKOFF_MS.length) - 1]); return; }
    ws = sock;
    set('connecting');
    sock.onmessage = (ev) => {
      let m = null;
      try { m = JSON.parse(typeof ev.data === 'string' ? ev.data : ''); } catch (_) { return; }
      if (!m || typeof m.t !== 'string') return;
      if (m.t === 'hello') { id = typeof m.id === 'string' ? m.id : ''; person = typeof m.person === 'string' ? m.person : ''; watching = m.watch === true; full = true; last = null; tries = 0; set('open'); return; }
      if (m.t === 'snap') {
        const f = full; full = false;
        onSnap && onSnap(Array.isArray(m.players) ? m.players : [], Array.isArray(m.left) ? m.left : [], f);
        return;
      }
      if (m.t === 'look') { if (m.looks && typeof m.looks === 'object' && !Array.isArray(m.looks)) { try { onLook && onLook(m.looks); } catch (_) { /* a listener must not break the socket */ } } return; }
      if (m.t === 'fix') { onFix && onFix(m.pose || null, m.reason || ''); return; }
      if (m.t === 'sys') { try { onSys && onSys(m.code, m); } catch (_) { /* a listener must not break the socket */ } }
      if (m.t === 'sys' && m.code === 'flood') tries = BACKOFF_MS.length + 99;   // the close that follows is a cooldown, not an outage
    };
    sock.onclose = (ev) => {
      if (ws !== sock) return;
      ws = null; last = null;
      set('down');
      const code = ev && ev.code;
      const purposeful = code === 1008 || code === 1013 || (code >= 4000 && code < 5000);
      tries += 1;
      schedule(purposeful || tries > BACKOFF_MS.length ? REFUSED_MS : BACKOFF_MS[tries - 1]);
    };
    sock.onerror = () => { /* the close that follows decides */ };
  }

  const timer = setTimer(tick, POSE_MS);
  connect();
  return {
    state: () => st, id: () => id, person: () => person, tick,
    stop() {
      stopped = true;
      if (timer != null) clearTimer(timer);
      clearLater(retryT);
      const s = ws; ws = null;
      if (s) { try { s.close(1000); } catch (_) { /* gone */ } }
      set('down');
    },
  };
}
