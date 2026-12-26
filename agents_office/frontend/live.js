// Live data-source layer for The AW Office.
//
// One EventSource on this app's own stream route. The browser never talks to the Agents Platform, never holds a
// token and never names a tenant: the server picks the data from the workspace's own credential. This module only
// tracks the connection and hands frames to the engine.
//
// Frames: status {upstream, since, last_ok, tailed, untailed} · snapshot {seq, groups, agents, stats, recent}
//         delta {id, seq, type, agent, target?, task?, tool?, text?, state, runs} · stats {...} · heartbeat {}
//         command {id, op, ...} (only this tab's own player; at least once, the tab applies an id once)
//         players {players: [...]} (the other online players this tab may see, filtered by the server; sent when the list changes, never replayed)

const RECONNECT_MS = 5000, FIRST_FRAME_MS = 6000, POLL_MS = 2000;

// The server writes a status frame the moment a stream opens. If none arrives, something between us and the server
// is buffering the endless response (a buffering proxy does exactly that), so fall back to pulling the same frames
// from the poll route. Same data, same handlers, about the same 2 s latency.
export function connectSource({ url, pollUrl, onSnapshot, onDelta, onStatus, onStats, onChange, onClock, onAmbient, onCommand, onPlayers, onClosed }) {
  let es = null, closed = false, retryT = 0, firstT = 0, polling = false, haveSeq = false, needSnap = false, snapRev = null;
  const st = { conn: 'connecting', upstream: 'connecting', since: '', lastOk: '', lastFrame: 0, lastEvent: 0, seq: 0, cursor: '', tailed: 0, untailed: 0, transport: 'sse' };
  const changed = () => onChange && onChange(view());

  function view() {
    let pill;
    if (st.conn !== 'open') pill = st.seq || st.lastOk ? 'reconnecting' : 'connecting';
    else if (st.upstream === 'ok') pill = 'live';
    else if (st.upstream === 'unconfigured') pill = 'unconfigured';
    else if (st.upstream === 'down' || st.upstream === 'unauthorized') pill = 'unreachable';
    else pill = 'connecting';
    return { ...st, pill };
  }

  function handle(kind, fn) {
    es.addEventListener(kind, (e) => {
      st.lastFrame = Date.now();
      let data = {};
      try { data = JSON.parse(e.data || '{}'); } catch (err) { console.warn('[office] bad frame', kind, err.message); return; }
      fn(data);
    });
  }

  function applyStatus(d) { onClock && onClock(d.now); st.upstream = d.upstream || 'connecting'; st.since = d.since || ''; st.lastOk = d.last_ok || st.lastOk; st.tailed = d.tailed || 0; st.untailed = d.untailed || 0; onStatus && onStatus(d); }

  async function pollLoop() {
    while (!closed) {
      try {
        // live frames carry an opaque per-view cursor; the fictional stress source has none and keeps its plain counter
        const q = haveSeq && !needSnap ? `&since=${encodeURIComponent(st.cursor || st.seq)}` : '';
        needSnap = false;   // consumed by this request; a resync asked for while it is in flight sets it again and survives
        const r = await fetch(pollUrl + q, { cache: 'no-store' });
        if (!r.ok) { if (r.status === 403 && onClosed) onClosed(); throw new Error('HTTP ' + r.status); }
        const d = await r.json();
        if (closed) return;
        st.conn = 'open'; st.lastFrame = Date.now();
        if (d.status) applyStatus(d.status);
        if (d.snapshot) { st.seq = d.snapshot.seq || 0; st.cursor = d.snapshot.cursor || ''; haveSeq = true; st.lastEvent = Date.now(); if (st.upstream === 'connecting') st.upstream = 'ok'; snapRev = d.snapshot.world && typeof d.snapshot.world.rev === 'number' ? d.snapshot.world.rev : null; onSnapshot && onSnapshot(d.snapshot); }
        // the poll route sends a snapshot only to a cursorless request, so a world edit shows up as a new rev in the status alone: ask for one
        if (d.status && d.status.world && typeof d.status.world.rev === 'number' && snapRev !== null && d.status.world.rev !== snapRev) needSnap = true;
        for (const ev of d.deltas || []) { st.seq = ev.seq || st.seq; st.cursor = ev.cursor || st.cursor; st.lastEvent = Date.now(); onDelta && onDelta(ev); }
        if (typeof d.seq === 'number' && (d.snapshot || d.deltas)) { st.seq = d.seq; st.cursor = d.cursor || st.cursor; haveSeq = true; }
        if (d.now) onClock && onClock(d.now);
        if (Array.isArray(d.players)) onPlayers && onPlayers(d.players);   // a poll states the whole list every time
        for (const fr of d.ambient || []) onAmbient && onAmbient(fr);
        for (const c of d.commands || []) onCommand && onCommand(c);
        if (d.stats) { st.tailed = d.stats.tailed ?? st.tailed; st.untailed = d.stats.untailed ?? st.untailed; onStats && onStats(d.stats); }
      } catch (err) {
        st.conn = 'reconnecting';
      }
      changed();
      await new Promise((r) => setTimeout(r, POLL_MS));
    }
  }

  function fallBackToPolling() {
    if (closed || polling || !pollUrl) return;
    polling = true; st.transport = 'poll';
    console.warn('[office] no stream frames within', FIRST_FRAME_MS, 'ms: a proxy is buffering SSE; switching to polling');
    if (es) { es.close(); es = null; }
    clearTimeout(retryT);
    pollLoop();
  }

  function open() {
    if (closed || polling) return;
    es = new EventSource(url);
    clearTimeout(firstT);
    if (!st.lastFrame) firstT = setTimeout(() => { if (!st.lastFrame) fallBackToPolling(); }, FIRST_FRAME_MS);
    st.conn = st.conn === 'open' ? 'reconnecting' : st.conn;
    es.onopen = () => { st.conn = 'open'; changed(); };
    es.onerror = () => {
      if (closed) return;
      // CONNECTING: the browser retries by itself (with Last-Event-ID). CLOSED: it gave up (e.g. an auth refusal on
      // reconnect), so open a fresh stream ourselves; a fresh stream starts with a snapshot.
      st.conn = 'reconnecting'; changed();
      if (es && es.readyState === EventSource.CLOSED) { clearTimeout(retryT); retryT = setTimeout(open, RECONNECT_MS); onClosed && onClosed(); }   // a closed stream may be a kick (403): the app asks the server
    };
    handle('status', (d) => { applyStatus(d); changed(); });
    handle('snapshot', (d) => { st.seq = d.seq || 0; st.lastEvent = Date.now(); if (st.upstream === 'connecting') st.upstream = 'ok'; onSnapshot && onSnapshot(d); changed(); });
    handle('delta', (d) => { st.seq = d.seq || st.seq; st.lastEvent = Date.now(); onDelta && onDelta(d); });
    handle('stats', (d) => { st.tailed = d.tailed ?? st.tailed; st.untailed = d.untailed ?? st.untailed; onClock && onClock(d.now); onStats && onStats(d); });
    handle('heartbeat', (d) => { onClock && onClock(d.now); });
    handle('command', (d) => { onCommand && onCommand(d); });
    handle('players', (d) => { onPlayers && onPlayers(d.players); });   // this tab's own list of the other players: outside the cursor, never replayed, sent when it changes
    handle('ambient', (d) => { onAmbient && onAmbient(d); });   // the backend's plan for a coming 10 s slot: outside the cursor, never replayed
  }

  // Ask for a fresh snapshot: poll mode sends the next request without `since`; stream mode opens a new EventSource, which
  // carries no Last-Event-ID and so starts with a snapshot. Nothing else about the connection changes.
  function resync() {
    if (closed) return;
    if (polling) { needSnap = true; return; }
    clearTimeout(retryT);
    if (es) { es.onerror = null; es.close(); es = null; }
    open();
  }

  open();
  return {
    view, resync,
    close() { closed = true; clearTimeout(retryT); clearTimeout(firstT); if (es) es.close(); es = null; },
  };
}

// "12s" / "3m 04s" / "1h 02m"
export function ago(ms) {
  if (!(ms >= 0)) return '';
  const s = Math.floor(ms / 1000);
  if (s < 60) return s + 's';
  const m = Math.floor(s / 60);
  if (m < 60) return m + 'm ' + String(s % 60).padStart(2, '0') + 's';
  return Math.floor(m / 60) + 'h ' + String(m % 60).padStart(2, '0') + 'm';
}
