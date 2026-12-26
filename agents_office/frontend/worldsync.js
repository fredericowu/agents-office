// The gate between the transport (live.js) and the scene. Pure: no DOM, no clock of its own (timers are injected), so `node` tests it.
//
// A snapshot says which world version it was made for (`world.rev`). The scene can only seat the occupants of a snapshot on
// the structure it has drawn. So a snapshot for a version that is not on screen is HELD (newest only) while the structure is
// fetched and drawn, and every delta that arrives meanwhile is QUEUED (the transport's cursor has already moved past it, nothing
// can ask for it again). When the structure is drawn: apply the held snapshot, replay the queued deltas above its `seq`, in order.
// When it cannot replay (queue over the cap, the fetch failing three times, or too long a wait) it drops both and asks the
// transport for a fresh snapshot. The old picture stays on screen meanwhile.
//
// PINNED (`?version=N` preview): the structure on screen is a stored version and stays. The rule lives here, not in the order the live
// frames arrive in: a pinned sync never fetches, redraws, applies or holds anything from the live transport.
//
// `fetchStructure()` resolves with the structure (it carries its own `rev`), `drawStructure(structure)` draws it synchronously.
// A burst of N versions is at most one rebuild at a time: while one is in flight a newer wanted version waits and the next fetch
// asks the server for whatever is newest.

export const QUEUE_CAP = 2000, FETCH_TRIES = 3, HOLD_MS = 10000, RETRY_MS = 1000, FETCH_MS = 8000;

export function createWorldSync({ applySnapshot, applyDelta, fetchStructure, drawStructure, resync, setTimer = setTimeout, clearTimer = clearTimeout, drawn = null, drawnView = null, pinned = false }) {
  let held = null, queue = [], fetching = false, wanted = null, tries = 0, holdT = null, retryT = null, stale = false, closed = false, curAc = null;
  const revOf = (snap) => (snap && snap.world && typeof snap.world.rev === 'number' ? snap.world.rev : null);
  // A restricted viewer's structure depends on its view (visible buildings, access revision) as well as the world version: a role edit
  // changes the first without the second, so a snapshot of another view needs the structure fetched again.
  const viewOf = (snap) => (snap && snap.world && typeof snap.world.view === 'string' ? snap.world.view : null);
  const stats = { rebuilds: 0, resyncs: 0, replayed: 0 };

  function clearHold() { held = null; queue = []; tries = 0; if (holdT !== null) clearTimer(holdT); holdT = null; }
  function giveUp() {
    clearHold();
    stats.resyncs++;
    resync && resync();
  }
  function pump() {
    if (closed || pinned || fetching || ((wanted === null || wanted === drawn) && !stale)) return;
    fetching = true;
    // a stalled request must not pin `fetching`: past FETCH_MS it is abandoned (and aborted when the caller can) so the retry path runs
    const ac = typeof AbortController === 'function' ? new AbortController() : null;
    curAc = ac;
    let deadline = null, over = false;
    const timeout = new Promise((_, rej) => { deadline = setTimer(() => { over = true; ac && ac.abort(); rej(new Error('structure timeout')); }, FETCH_MS); });
    Promise.race([Promise.resolve().then(() => fetchStructure(ac && ac.signal)), timeout]).then((st) => {
      clearTimer(deadline);
      fetching = false;
      if (closed) return;
      if (!st || typeof st.rev !== 'number') throw new Error('bad structure');
      const stView = typeof st.view === 'string' ? st.view : null;
      const progressed = st.rev !== drawn || stView !== drawnView;
      if (progressed) { drawStructure(st); drawn = st.rev; drawnView = stView; stats.rebuilds++; }
      if (wanted !== null && drawn >= wanted) wanted = null;
      if (stale && held && viewOf(held) === drawnView) stale = false;
      if (stale && !held) stale = false;
      if (stale && !progressed) throw new Error('structure behind');
      // the server answered with a version older than the one we are waiting for (another worker not caught up yet): not a
      // success, retry after a pause instead of asking again at once
      if (wanted !== null && !progressed) throw new Error('structure behind');
      tries = 0;
      release();
      pump();
    }).catch(() => {
      clearTimer(deadline);
      fetching = false;
      if (closed) return;
      if (held && ++tries >= FETCH_TRIES) { giveUp(); return; }
      if (retryT === null) retryT = setTimer(() => { retryT = null; pump(); }, RETRY_MS);
    });
  }
  // The structure on screen may now match the held snapshot: apply it and replay what queued behind it.
  function release() {
    if (!held) return;
    const r = revOf(held);
    if (r !== drawn || viewOf(held) !== drawnView) return;   // older than the held snapshot: fetch again; newer: keep holding, that snapshot is on its way
    const snap = held, q = queue;
    clearHold();
    applySnapshot(snap);
    for (const d of q) if ((d.seq || 0) > (snap.seq || 0)) { applyDelta(d); stats.replayed++; }
  }
  function want(rev) {
    if (rev === null || rev === undefined) return;
    if (drawn !== null && rev < drawn) return;   // already drawn something newer: only a newer snapshot can replace a held one
    if (rev !== drawn && (wanted === null || rev > wanted)) wanted = rev;
    pump();
  }

  return {
    stats,
    get drawn() { return drawn; },
    get pinned() { return pinned; },
    // The viewer left the preview for the live world (picked LIVE): from now on live frames are followed like on a plain load.
    unpin() { pinned = false; },
    get held() { return held; },
    get queued() { return queue.length; },
    // Stop for good (the viewer entered a gate screen): no more fetches, retries or applies; an outstanding request is aborted.
    close() { closed = true; clearHold(); if (retryT !== null) clearTimer(retryT); retryT = null; if (curAc) curAc.abort(); },
    // A status frame names the live version: start fetching it. Nothing is held until its snapshot arrives.
    onStatus(world) { if (pinned) return; if (world && typeof world.rev === 'number') want(world.rev); },
    onSnapshot(snap) {
      if (closed || pinned) return;
      const rev = revOf(snap);
      if (rev === null || (rev === drawn && viewOf(snap) === drawnView)) { clearHold(); stale = false; applySnapshot(snap); return; }
      held = snap; queue = []; tries = 0;
      if (rev === drawn) stale = true;   // same version, another view: the structure on screen is not this viewer's any more
      if (holdT !== null) clearTimer(holdT);
      holdT = setTimer(() => { holdT = null; if (held) giveUp(); }, HOLD_MS);
      want(rev);
    },
    onDelta(d) {
      if (closed || pinned) return;
      if (!held) { applyDelta(d); return; }
      queue.push(d);
      if (queue.length > QUEUE_CAP) giveUp();
    },
  };
}
