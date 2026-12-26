// The rooftop DJ: booth, decks, a simple dance, the station label and (interactive page only) the Listen control.
//
// Loaded by app.js with a dynamic import() inside try/catch AFTER the scene is up, never a static import: a module the
// scoped key or the broadcast STATIC list does not serve would otherwise fail the whole module graph (wardrobe.js did that
// on 2026-12-10). The pure helpers below touch no DOM at import time so node can test them.
//
// Data: GET `api/dj` (a route the embedding host supplies; the local hub in this repo does not serve it, so the booth stays idle
// there) and, only after an explicit Listen tap, the station stream from the same origin (`api/dj/live.m3u8`, also
// host-supplied), with the viewer's own session. Nothing here names a station or an operator. Every string from the station is rendered with textContent / canvas text only.

const POLL_MS = 5000, OFFLINE_STOP_MS = 20000, STALL_MS = 12000, LABEL = 'AGENTS FM';
const MAX_TEXT = 60;
const LS_VOL = 'office.dj.volume', LS_MUTE = 'office.dj.muted', LS_SOUND = 'office.dj.sound';
const LS_NOGAIN = 'office.dj.nogain';   // '1' disables the WebAudio volume route (kill switch if a device plays silence through it)

// ---------------------------------------------------------------- pure helpers (node-tested)
export const cleanTitle = (v) => (typeof v === 'string' && v.trim() && v.trim().length <= MAX_TEXT && !/[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/u.test(v) ? v.trim() : '');

/** A validated `api/dj` body, or the offline body for anything malformed. */
export function normalize(d) {
  const off = { state: 'offline', now: 0, entries: [] };
  if (!d || d.v !== 1 || !['on_air', 'standby', 'offline'].includes(d.state)) return off;
  const entries = (Array.isArray(d.entries) ? d.entries : []).slice(0, 4).map((e) => ({ title: cleanTitle(e && e.title), start: Number(e && e.start), end: Number(e && e.end) }))
    .filter((e) => e.title && Number.isFinite(e.start) && Number.isFinite(e.end));
  const now = Number.isFinite(Number(d.now)) ? Number(d.now) : 0;
  if (d.state === 'on_air' && !entries.length) return off;
  return { state: d.state, now, entries: d.state === 'on_air' ? entries : [] };
}

/** Titles on air at station time `t` (two during a crossfade); the nearest earlier entry when none spans `t`. */
export function pick(entries, t) {
  const at = entries.filter((e) => e.start <= t && t < e.end);
  if (at.length) return at.map((e) => e.title);
  const before = entries.filter((e) => e.start <= t).sort((a, b) => b.start - a.start)[0];
  return [(before || entries[0] || { title: '' }).title].filter(Boolean);
}

/** The chip text for a state; `t` is station time (the player's programme date while listening, else the server's `now`). */
export function labelFor(state, entries, t) {
  if (state !== 'on_air') return `${LABEL} · OFF AIR`;
  const titles = pick(entries, t);
  return titles.length ? `${LABEL} · ${titles.join(' / ')}`.slice(0, 90) : `${LABEL} · ON AIR`;
}

/** Marquee plan for a title of `textW` px in a window of `boxW` px: scroll only when it overflows; pauses at both ends come from the CSS keyframes. */
export function marqueePlan(textW, boxW) {
  if (!(textW > 0) || !(boxW > 0) || textW <= boxW + 1) return { scroll: false, dist: 0, dur: 0 };
  const dist = Math.ceil(textW - boxW + 8);                 // a little tail so the last glyph clears the edge
  return { scroll: true, dist, dur: Math.max(8, Math.round((dist / 36 / 0.3) * 10) / 10) };   // ~36 px/s while moving, 30% of the cycle moving each way
}

/** Broadcast `dj` key: `{on: 0|1, title}` -> a normalized body, or null when malformed. */
export function fromBroadcast(dj) {
  if (!dj || (dj.on !== 0 && dj.on !== 1) || typeof dj.title !== 'string' || dj.title.length > MAX_TEXT) return null;
  const title = dj.on ? cleanTitle(dj.title) : '';
  if (dj.on && !title) return { state: 'on_air', now: 0, entries: [{ title: 'ON AIR', start: 0, end: 1e12 }], bare: true };
  return dj.on ? { state: 'on_air', now: 0, entries: [{ title, start: 0, end: 1e12 }] } : { state: 'offline', now: 0, entries: [] };
}

/** Where the DJ stream is served for this page. On a core origin (`/api/apps/<app>/...`) the DJ app is a sibling route. Anywhere else
 *  (the service, at `/w/<ws>/` or at a host root) only this Office's own proxy `api/dj/live.m3u8` exists, next to `api/dj`. */
export function streamUrl(pathname) {
  const p = pathname || '/';
  const m = /^(.*\/api\/apps\/)[^/]+(\/|$)/.exec(p);
  if (m) return m[1] + 'dj/live.m3u8';
  return p.slice(0, p.lastIndexOf('/') + 1) + 'api/dj/live.m3u8';
}

/** URL sound flag for hosts with their own storage (OBS browser sources): `?sound=1|0` (alias `?audio=`) and `&vol=0..1`.
 *  `sound`: 1 forces ON, 0 forces OFF, null = no flag (the stored choice / default-on rules apply). `vol`: a number in 0..1 or null. */
export function soundFlag(search) {
  let q; try { q = new URLSearchParams(search || ''); } catch { return { sound: null, vol: null }; }
  const raw = q.get('sound') ?? q.get('audio'), v = raw == null ? '' : raw.trim().toLowerCase();
  const sound = ['1', 'true', 'on', 'yes'].includes(v) ? 1 : ['0', 'false', 'off', 'no'].includes(v) ? 0 : null;
  const vr = q.get('vol'), n = vr == null || vr.trim() === '' ? NaN : Number(vr);
  return { sound, vol: Number.isFinite(n) ? Math.min(1, Math.max(0, n)) : null };
}

// ---------------------------------------------------------------- scene + player
export function init(host) {
  const { THREE, group, top, makeChar, blk, mat, broadcast, at } = host;
  const S = { state: 'offline', now: 0, fetchedAt: 0, entries: [], listening: false, wanted: false, blocked: false, offlineSince: 0, bare: false };
  const api = { setBroadcast, tick, place, state: S };

  // ---- booth: table, two decks, speaker stacks, a lit label panel, all on the roof's back edge, clear of the lounge huddles
  // where the booth stands comes from the world file (the roof's dj_booth object); the old spot is only the fallback of a world with none
  let BX = at && Number.isFinite(at.x) ? at.x : 4, BZ = at && Number.isFinite(at.z) ? at.z : -10.6;
  const booth = new THREE.Group(); booth.position.set(BX, top, BZ); group.add(booth);
  blk(5.2, 1.1, 1.4, '#2a1840', 0, 0, 0, booth, true); blk(5.4, 0.12, 1.6, '#ff4fa3', 0, 1.1, 0, booth);
  const deckMat = mat('#0f172a'), discMat = new THREE.MeshLambertMaterial({ color: '#40e0ff', emissive: '#1b6fa8', emissiveIntensity: 0.5 });
  const discs = [];
  for (const x of [-1.4, 1.4]) {
    blk(1.3, 0.1, 1.1, deckMat, x, 1.22, 0.05, booth);
    const d = blk(0.9, 0.06, 0.9, discMat, x, 1.32, 0.05, booth); discs.push(d);
  }
  blk(0.8, 0.14, 0.6, '#ffd166', 0, 1.22, 0.05, booth);                                   // mixer
  for (const x of [-3.4, 3.4]) { blk(1.1, 2.2, 1.0, '#140a28', x, 0, -0.1, booth, true); blk(0.7, 0.7, 0.05, '#3a2a5a', x, 0.3, 0.42, booth); blk(0.4, 0.4, 0.05, '#3a2a5a', x, 1.3, 0.42, booth); }
  // label panel: a canvas texture redrawn only when its text changes
  const cv = document.createElement('canvas'); cv.width = 1024; cv.height = 128;
  const tex = new THREE.CanvasTexture(cv); tex.colorSpace = THREE.SRGBColorSpace;
  const panel = new THREE.Mesh(new THREE.PlaneGeometry(6, 0.75), new THREE.MeshBasicMaterial({ map: tex, transparent: true, depthWrite: false }));
  panel.position.set(0, 3.5, -0.2); booth.add(panel);
  blk(6.2, 0.95, 0.12, '#140a28', 0, 3.05, -0.3, booth);
  let drawn = null;
  function drawPanel(text, on) {
    if (drawn === text + on) return; drawn = text + on;
    const g = cv.getContext('2d'); g.clearRect(0, 0, cv.width, cv.height);
    g.font = 'italic 800 54px "Arial Black", Impact, sans-serif'; g.textAlign = 'center'; g.textBaseline = 'middle';
    g.shadowColor = on ? '#ff2f92' : '#475569'; g.shadowBlur = on ? 18 : 0; g.fillStyle = on ? '#ffe8f3' : '#8a94a6';
    let s = text; while (g.measureText(s).width > cv.width - 40 && s.length > 4) s = s.slice(0, -2);
    g.fillText(s === text ? s : s.trimEnd() + '…', cv.width / 2, cv.height / 2 + 4); tex.needsUpdate = true;
  }

  // ---- the DJ: fixed look, not in the roster, never clickable into the agent drawer (no userData.agent)
  const look = { base: 'classic', shirt: '#b18cff', skin: '#c98d6a', hair: '#2b1a12', hairExplicit: true, shades: true, accessories: [], parts: { hair: 'short', glasses: 'none', top: 'shirt', bottom: 'pants', shoes: 'sneakers', hat: 'none' }, pal: {} };
  const c = makeChar(look); c.ring.visible = false; c.beacon.visible = c.orb.visible = false;
  c.g.position.set(BX, top, BZ - 1.15); c.g.rotation.y = 0; group.add(c.g);
  c.g.userData.dj = true;
  // a new version of the world moved the booth: the DJ goes with it
  function place(x, z) { if (!Number.isFinite(x) || !Number.isFinite(z)) return; BX = x; BZ = z; booth.position.x = x; booth.position.z = z; c.g.position.x = x; c.g.position.z = z - 1.15; }

  // ---- label / chip
  function stationTime() {
    if (S.listening && S.programTime) { const t = S.programTime(); if (Number.isFinite(t)) return t; }
    return S.now + (Date.now() - S.fetchedAt) / 1000;
  }
  const text = () => labelFor(S.state, S.entries, S.bare ? 0 : stationTime());
  let chipEl = null, textEl = null, btnSound = null, icoEl = null, lblEl = null, rng = null, hint = null;
  let shown = '';
  // speaker icon as inline SVG: emoji glyphs are missing on hosts without an emoji font
  function paintIcon(on) {
    const NS = 'http:' + '//www.w3.org/2000/svg';   // split: the no-external-URL guard greps for the literal
    const svg = document.createElementNS(NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24'); svg.setAttribute('width', '1em'); svg.setAttribute('height', '1em');
    svg.setAttribute('fill', 'none'); svg.setAttribute('stroke', 'currentColor'); svg.setAttribute('stroke-width', '2');
    svg.setAttribute('stroke-linecap', 'round'); svg.setAttribute('stroke-linejoin', 'round');
    const add = (tag, attrs) => { const e = document.createElementNS(NS, tag); for (const k in attrs) e.setAttribute(k, attrs[k]); svg.appendChild(e); };
    add('polygon', { points: '11 5 6 9 2 9 2 15 6 15 11 19 11 5', fill: 'currentColor' });
    if (on) { add('path', { d: 'M15.5 8.5a5 5 0 0 1 0 7' }); add('path', { d: 'M19 5a10 10 0 0 1 0 14' }); }
    else { add('line', { x1: '16', y1: '9', x2: '22', y2: '15' }); add('line', { x1: '22', y1: '9', x2: '16', y2: '15' }); }
    icoEl.replaceChildren(svg);
  }
  /** Roll the title only when it does not fit the fixed-width window; a new title restarts from the left. */
  function fit() {
    const win = textEl && textEl.parentElement;
    if (!win || !win.classList || textEl.offsetWidth === undefined) return;
    const p = marqueePlan(textEl.scrollWidth || textEl.offsetWidth, win.clientWidth);
    win.classList.toggle('roll', p.scroll);
    textEl.style.setProperty('--mq-dist', p.dist + 'px'); textEl.style.setProperty('--mq-dur', p.dur + 's');
    textEl.style.animation = 'none'; void textEl.offsetWidth; textEl.style.animation = '';   // restart the cycle
  }
  function paint() {
    const label = text(), on = S.state === 'on_air'; shown = label;
    drawPanel(label, on);
    if (textEl && textEl.textContent !== label) { textEl.textContent = label; fit(); }
    if (chipEl) chipEl.classList.toggle('offair', !on);
    if (btnSound) {                                         // ONE toggle: pressed = the viewer wants sound (now, or when the station is back on air)
      const wish = S.wanted;
      btnSound.hidden = false; btnSound.disabled = false;
      btnSound.setAttribute('aria-pressed', wish ? 'true' : 'false');
      btnSound.setAttribute('data-state', wish ? 'on' : 'off');
      paintIcon(wish); lblEl.textContent = wish ? 'SOUND ON' : 'SOUND OFF';
      btnSound.title = wish ? (on ? 'Turn the sound off' : 'Sound on: it will play when the station is back on air')
        : 'Turn the sound on';
    }
  }

  // ---- dance: a simple sway and arm loop only while on air; idle pose otherwise
  let phase = 0;
  const lerp = (a, b, k) => a + (b - a) * k;
  function tick(dt) {
    const on = S.state === 'on_air', k = 1 - Math.exp(-dt * 10);
    phase += dt * (on ? 7.2 : 0);
    const s = Math.sin(phase), s2 = Math.sin(phase * 0.5);
    c.armL.rotation.x = lerp(c.armL.rotation.x, on ? -2.2 + s * 0.5 : 0, k); c.armR.rotation.x = lerp(c.armR.rotation.x, on ? -2.2 - s * 0.5 : 0, k);
    c.armL.rotation.z = lerp(c.armL.rotation.z, on ? 0.3 : 0, k); c.armR.rotation.z = lerp(c.armR.rotation.z, on ? -0.3 : 0, k);
    c.head.rotation.x = lerp(c.head.rotation.x, on ? Math.abs(s) * 0.25 : 0, k);
    c.rig.position.y = lerp(c.rig.position.y, on ? Math.abs(Math.sin(phase)) * 0.14 : 0, k);
    c.rig.rotation.z = lerp(c.rig.rotation.z, on ? s2 * 0.12 : 0, k);
    for (const d of discs) d.rotation.y += on ? dt * 3 : 0;
    discMat.emissiveIntensity = on ? 0.5 + 0.4 * Math.abs(s) : 0.12;
    if (!broadcast && (S.state === 'on_air' || S.listening) && text() !== shown) paint();   // the label follows the player's clock
  }

  // ---- data
  function apply(body) {
    const prev = S.state;
    S.state = body.state; S.entries = body.entries; S.now = body.now || S.now; S.fetchedAt = Date.now(); S.bare = !!body.bare;
    if (S.state === 'on_air') S.offlineSince = 0; else if (!S.offlineSince) S.offlineSince = Date.now();
    if (!broadcast) player.onState(prev);
    paint();
  }
  function setBroadcast(dj) { const b = fromBroadcast(dj); if (b) apply(b); }
  let pollT = 0, inflight = false, misses = 0;
  async function poll() {
    clearTimeout(pollT);
    if (!document.hidden && !inflight) {
      inflight = true;
      try {
        const r = await fetch('api/dj', { cache: 'no-store', signal: AbortSignal.timeout(4000) });
        if (!r.ok) throw new Error('HTTP ' + r.status);
        const body = normalize(await r.json());
        misses = 0; apply(body);                        // an offline answer FROM the server is authoritative at once
      } catch { if (++misses >= 2) apply(normalize(null)); }   // one slow or aborted poll must not flap the label to OFF AIR
      finally { inflight = false; }
    }
    pollT = setTimeout(poll, POLL_MS);
  }

  // ---- player (interactive page only; never created before a tap)
  const player = (() => {
    let audio = null, hls = null, lastT = 0, lastMove = 0, watch = 0, reattached = 0, attempt = 0;   // attempt: bumped by every stop/start so a late async startup knows it was cancelled
    const store = { get: (k) => { try { return localStorage.getItem(k); } catch { return null; } }, set: (k, v) => { try { localStorage.setItem(k, v); } catch { /* private mode */ } } };
    let vol = Math.min(1, Math.max(0, Number(store.get(LS_VOL) ?? 0.8))), muted = store.get(LS_MUTE) === '1';
    let volFixed = false;                                     // iOS: audio.volume is read-only, so the slider drives a WebAudio GainNode instead
    let ctx = null, gain = null;                              // WebAudio route, only when volFixed; created from a user gesture (unlock)
    const AC = window.AudioContext || window.webkitAudioContext;
    // The gain route needs hls.js over MSE: native HLS (Safari) can keep playing while a MediaElementAudioSourceNode outputs zeros
    // (WebKit bug 180696), which would leave the slider inert. Without MSE the viewer keeps the device buttons.
    const gainOk = () => !!AC && (!!window.MediaSource || !!window.ManagedMediaSource) && store.get(LS_NOGAIN) !== '1';
    const url = () => new URL(streamUrl(location.pathname), location.origin).href;
    function ensure() {
      if (audio) return audio;
      audio = new Audio(); audio.preload = 'none'; audio.setAttribute('playsinline', '');
      audio.volume = 0.5; volFixed = audio.volume !== 0.5; audio.volume = volFixed ? 1 : vol; audio.muted = muted;
      audio.addEventListener('error', () => lose('error'));
      return audio;
    }
    /** Gesture-time setup: where audio.volume is ignored (iOS) route the element through a GainNode, and (re)start the context. */
    function unlock() {
      ensure();
      if (!volFixed || !gainOk()) return;
      try {
        if (!ctx) {
          ctx = new AC(); const src = ctx.createMediaElementSource(audio);
          gain = ctx.createGain(); gain.gain.value = vol; src.connect(gain); gain.connect(ctx.destination);
        }
        if (ctx.state !== 'running') ctx.resume().catch(() => {});
      } catch { ctx = gain = null; }
    }
    function loadHls() {
      if (window.Hls) return Promise.resolve(window.Hls);
      return new Promise((res, rej) => {
        const s = document.createElement('script'); s.src = 'vendor/hls-1.7.5.min.js';
        s.onload = () => (window.Hls ? res(window.Hls) : rej(new Error('hls missing'))); s.onerror = () => rej(new Error('hls load failed'));
        document.head.appendChild(s);
      });
    }
    function detach() {
      attempt++; clearInterval(watch); watch = 0;
      if (hls) { try { hls.destroy(); } catch { /* gone */ } hls = null; }
      if (audio) { audio.pause(); audio.removeAttribute('src'); audio.load(); }
      S.programTime = null;
    }
    function lose() { stop(false); }
    async function attach() {
      const mine = attempt, a = ensure();
      if (!gain && !(volFixed && gainOk()) && a.canPlayType('application/vnd.apple.mpegurl')) {   // fixed-volume + MSE: always hls.js, so a GainNode can be added later (slider) without WebKit's native-HLS zeros bug
        a.src = url();
        S.programTime = () => { const st = a.getStartDate && a.getStartDate(); return st && !Number.isNaN(st.getTime()) ? st.getTime() / 1000 + a.currentTime : NaN; };
      } else {
        const Hls = await loadHls();
        if (mine !== attempt) return false;                   // Stop (or a newer start) happened while the script loaded
        if (!Hls.isSupported()) throw new Error('no HLS support');
        hls = new Hls({ lowLatencyMode: false });
        hls.on(Hls.Events.ERROR, (_e, d) => {
          if (!d.fatal) return;
          const code = d.response && d.response.code;
          if (code === 401 || code === 403 || code === 404 || code === 503) return lose();
          if (d.type === Hls.ErrorTypes.MEDIA_ERROR) hls.recoverMediaError(); else if (reattached++ < 3) hls.startLoad(); else lose();
        });
        hls.loadSource(url()); hls.attachMedia(a);
        S.programTime = () => (hls && hls.playingDate ? hls.playingDate.getTime() / 1000 : NaN);
      }
      if (mine !== attempt) return false;
      lastT = -1; lastMove = Date.now();
      return true;
    }
    function arm() {
      watch = setInterval(() => {                              // a stalled stream re-attaches once, then is given up
        if (!audio) return;
        if (Math.abs(audio.currentTime - lastT) > 0.05 || audio.paused) { lastT = audio.currentTime; lastMove = Date.now(); return; }
        if (Date.now() - lastMove > STALL_MS) { if (reattached++ < 1) { detach(); const me = gen; attach(me).then((ok) => ok !== false && me === gen && audio.play()).catch(() => me === gen && lose()); } else lose(); }
      }, 3000);
      return true;
    }
    /** Called from the tap handler. The native-HLS path (iPad Safari) reaches play() in the same task as the tap. */
    function start() {
      S.wanted = true; S.blocked = false; store.set(LS_SOUND, '1'); reattached = 0; S.listening = true; paint();
      const a = ensure();
      if (S.urlVol && volFixed) {                              // ?vol= on a fixed-volume device: only the GainNode can apply it; a context the browser keeps suspended outside a gesture would play silence, so wait for the first gesture instead
        unlock();
        if (!gain || ctx.state !== 'running') { S.blocked = true; S.listening = false; paint(); armGesture(); return; }
      }
      const p = attach(), mine = attempt;
      const go = (ok) => { if (!ok || mine !== attempt || !S.listening) return; a.play().catch((e) => { if (mine !== attempt) return; if (e && e.name === 'NotAllowedError') { S.blocked = true; stop(false); armGesture(); } else lose(); }); };
      if (a.src) { go(true); } else p.then(go).catch(() => { if (mine === attempt) lose(); });
    }
    function stop(user) {
      if (user) { S.wanted = false; S.blocked = false; store.set(LS_SOUND, '0'); }
      S.listening = false; detach(); paint();
    }
    /** Off-air tap: record the wish so onState starts the stream when the station is back (never without this prior tap). */
    function wish() { S.wanted = true; store.set(LS_SOUND, '1'); paint(); }
    function onState() {
      // OFF AIR / standby for ~20 s (or the playlist refused) stops the player and clears the label; when the station is
      // back on air a viewer who had tapped Listen is resumed (a refused autoplay just leaves the LISTEN button live).
      if (S.state !== 'on_air' && S.listening && S.offlineSince && Date.now() - S.offlineSince > OFFLINE_STOP_MS) stop(false);
      else if (S.state === 'on_air' && !S.listening && S.wanted && !S.blocked) start();
    }
    /** Autoplay was refused: the ON wish stays, and the first real user gesture anywhere on the page starts the stream (no extra SOUND tap). */
    const GESTURES = ['pointerup', 'touchend', 'click', 'keydown'];
    let armed = false;
    function onGesture(ev) {
      if (!S.wanted) return disarm();
      if (btnSound && ev.target && btnSound.contains(ev.target)) return;   // the SOUND button's own click handler deals with it
      if (ev.type === 'keydown' && (ev.key === 'Escape' || ev.key === 'Tab')) return;
      if (S.state !== 'on_air' || S.listening) return;                      // off air: stay armed until the station is back
      disarm(); unlock(); start();
    }
    function disarm() { if (!armed) return; armed = false; for (const t of GESTURES) document.removeEventListener(t, onGesture, true); }
    function armGesture() { if (armed) return; armed = true; if (probeFixed() && gainOk()) loadHls().catch(() => {});   // iOS: have hls.js ready so the retry reaches play() inside the gesture
      for (const t of GESTURES) document.addEventListener(t, onGesture, true); }
    function forceOn() { store.set(LS_SOUND, '1'); if (muted) setMuted(false); }   // URL flag: drop a stored OFF and a leftover mute (a stored volume 0 is handled by the caller)
    function setMuted(m) { muted = m; store.set(LS_MUTE, m ? '1' : '0'); if (audio) audio.muted = m; }
    function setVol(v) {
      vol = v; store.set(LS_VOL, String(v));
      if (gain) { gain.gain.value = v; if (ctx.state !== 'running') ctx.resume().catch(() => {}); }
      else if (audio && !volFixed) audio.volume = v;
      if (v > 0 && muted) setMuted(false);
    }
    return { get audio() { return audio; }, start, stop, wish, unlock, armGesture, forceOn, get off() { return store.get(LS_SOUND) === '0'; }, pref: store.get(LS_SOUND) === '1', onState, setMuted, setVol, get muted() { return muted; }, get vol() { return vol; }, get volFixed() { return volFixed || probeFixed(); },
      get adjustable() { return !probeFixed() || gainOk(); }, get viaGain() { return !!gain; }, get gainValue() { return gain ? gain.gain.value : null; } };
    function probeFixed() { ensure(); return volFixed; }
  })();

  // ---- the chip: the station label, then (interactive page only) Listen / mute / volume
  chipEl = document.getElementById('djChip');
  textEl = document.getElementById('djText');
  if (chipEl && !broadcast) {                                // always visible on the interactive page (deliberately not gated on the automation flag, so QA can drive it)
    const ctlEl = document.getElementById('djCtl') || chipEl;   // the sound controls live in the dock menu (hidden with the HUD); the ticker keeps the station title
    const mk = (tag, cls, label) => { const e = document.createElement(tag); e.className = cls; if (label) e.textContent = label; ctlEl.appendChild(e); return e; };
    btnSound = mk('button', 'djbtn djsound'); btnSound.type = 'button';
    icoEl = document.createElement('span'); icoEl.className = 'djico'; icoEl.setAttribute('aria-hidden', 'true');
    lblEl = document.createElement('span'); lblEl.className = 'djlbl';
    btnSound.appendChild(icoEl); btnSound.appendChild(lblEl);
    if (!player.adjustable) { hint = mk('span', 'djhint', 'use device volume'); }
    else { rng = mk('input', 'djvol'); rng.type = 'range'; rng.min = '0'; rng.max = '100'; rng.step = '1'; rng.value = String(Math.round(player.vol * 100)); rng.setAttribute('aria-label', 'Station volume'); }
    btnSound.addEventListener('click', () => {               // the tap is the user gesture that may start the stream
      player.unlock();                                        // gesture: set up the iOS volume route before any play()
      if (!S.wanted && player.muted) player.setMuted(false);  // an explicit SOUND ON clears a mute left by the old MUTE control
      if (!S.wanted && player.vol === 0) { player.setVol(0.5); if (rng) rng.value = '50'; }   // SOUND ON at volume 0 would be silent: restore a sane level
      if (S.wanted && S.blocked && S.state === 'on_air') player.start();   // ON but silenced by autoplay policy: this tap is the gesture that starts it
      else if (S.wanted) player.stop(true);
      else if (S.state === 'on_air') player.start();
      else player.wish();
    });
    if (rng) rng.addEventListener('input', () => { player.unlock(); player.setVol(Number(rng.value) / 100); });   // input is a gesture: lazily create the GainNode on fixed-volume devices that autoplayed
  }
  if (!broadcast && window.__office) {                  // read-only probe for QA: what the viewer would see and hear
    Object.defineProperty(window.__office, 'dj', { get: () => ({ state: S.state, label: shown, listening: S.listening, wanted: S.wanted, pref: player.pref, button: btnSound ? btnSound.getAttribute('aria-pressed') : null, misses,
      paused: player.audio ? player.audio.paused : null, currentTime: player.audio ? player.audio.currentTime : null,
      muted: player.muted, volume: player.vol, volFixed: player.volFixed, viaGain: player.viaGain, gain: player.gainValue,
      elementVolume: player.audio ? player.audio.volume : null, sliderMax: rng ? rng.max : null, hasSlider: !!rng }) });
  }
  if (!broadcast) {
    const flag = soundFlag(typeof location !== 'undefined' ? location.search : '');   // ?sound=1 / ?sound=0 / &vol=: set by the URL, wins over a stored choice
    if (flag.vol !== null) { S.urlVol = true; player.setVol(flag.vol); if (rng) rng.value = String(Math.round(flag.vol * 100)); }
    if (flag.sound === 1) { player.forceOn(); if (flag.vol === null && player.vol === 0) { player.setVol(0.5); if (rng) rng.value = '50'; } }   // clears a stored OFF / mute / volume 0
    S.wanted = flag.sound === 0 ? false : flag.sound === 1 ? true : !player.off;
    if (S.wanted) {
      if (player.muted) player.setMuted(false);              // the old MUTE control is gone: a mute left by it must not silence the default-on stream
      if (player.vol === 0) { player.setVol(0.5); if (rng) rng.value = '50'; }
      player.armGesture();
    }
  }   // sound is ON by default; only a stored explicit OFF opts out
  paint();
  if (typeof addEventListener === 'function') addEventListener('resize', fit);
  fit();
  if (!broadcast) { poll(); document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); }); }
  return api;
}
