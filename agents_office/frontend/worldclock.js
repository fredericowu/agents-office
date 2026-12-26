// The world clock (design office-sync-players-v1, section 2.1). Pure: no DOM, no timers, no globals, so `node` can test it.
//
// World time is the server's UTC clock in ms. The server stamps `now` on its status, stats and heartbeat frames and on the poll
// answer; this module turns those stamps into `worldNow()`: the local clock plus an offset.
//
// A stamp is always a little old when it arrives (network, queueing), so `server - local` is smallest for a slow delivery and
// largest for the fastest one. The offset is therefore the LARGEST `server - local` seen (the minimum-lag sample), kept for a
// window and aged slowly so a real change of the host clock is followed instead of pinned forever. The offset shown to the
// scene never jumps once it is running: it slews toward the target at SLEW (a fraction of elapsed local time), so two tabs
// converge on the same world time without a visible skip in the sky or in a car.

export const SLEW = 0.02;        // at most 20 ms of correction per second of local time
export const AGE_MS_PER_S = 2;   // an old best sample loses 2 ms per second, so a clock step is followed within a minute or so

export function createWorldClock({ local = () => performance.timeOrigin + performance.now() } = {}) {   // monotonic: a host clock correction must not move world time
  let best = null;     // the largest server - local seen (minus the aging since)
  let bestAt = 0;      // local time of the sample `best` is measured at
  let offset = 0;      // what worldNow() adds to the local clock right now
  let at = 0;          // local time `offset` was last advanced to
  let synced = false;

  function target(t) { return best === null ? 0 : best - (AGE_MS_PER_S * Math.max(0, t - bestAt)) / 1000; }

  function advance(t) {
    if (!synced) { at = t; return; }
    const dt = Math.max(0, t - at);
    const want = target(t), step = SLEW * dt;
    offset += Math.max(-step, Math.min(step, want - offset));
    at = t;
  }

  return {
    // A stamp from the server: `serverNow` is its `now`, in ms. Frames without a numeric `now` are ignored.
    observe(serverNow, t = local()) {
      if (typeof serverNow !== 'number' || !Number.isFinite(serverNow)) return;
      const sample = serverNow - t;
      if (!synced) { synced = true; best = sample; bestAt = t; offset = sample; at = t; return; }
      advance(t);
      const aged = target(t);
      if (sample >= aged) { best = sample; bestAt = t; }
    },
    // The world time now, in server UTC ms. Before the first stamp it is the local clock (demo, stress and OBS pages).
    worldNow(t = local()) { advance(t); return Math.round(t + (synced ? offset : 0)); },
    get synced() { return synced; },
    get offset() { return offset; },
  };
}
