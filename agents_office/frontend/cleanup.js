// Errored cleanup (design office-errored-triage-v1): the ERRORS readout, for a writing viewer, retries what is fresh and hides the rest.
// The browser sends no ids: it reads a dry run, asks "Retry N, hide M", runs it, then offers to undo the batch it was handed.
// Reasons are codes, never text. A watch-only viewer gets a 404 from the hub and sees nothing happen.
const HDR = { 'X-Office-Request': '1' };
const fail = (r) => Object.assign(new Error('HTTP ' + r.status), { status: r.status });
export const readCleanup = () => fetch('api/errors/cleanup', { cache: 'no-store', headers: HDR })
  .then((r) => { if (!r.ok) throw fail(r); return r.json(); });
const post = (url, body) => fetch(url, { method: 'POST', cache: 'no-store', headers: { ...HDR, 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
  .then((r) => { if (!r.ok) throw fail(r); return r.json(); });
export const runCleanup = (proof) => post('api/errors/cleanup', { proof });
export const undoCleanup = (batch, proof) => post('api/errors/cleanup/undo', { batch, proof });

const num = (v) => (Number.isInteger(v) && v > 0 ? v : 0);
export const confirmText = (d) => `Retry ${num(d.retry)}, hide ${num(d.dismiss)}?`;
export const doneText = (d) => `Retried ${num(d.retried)}, hid ${num(d.hidden)}.`;

// ``confirm(text) -> Promise<bool>``, ``say(text)``, ``offerUndo(text, undo)`` are the page's toast helpers (no browser dialogs: the
// office can run inside a frame). One click at a time: a second click while one is in flight does nothing.
export function createCleanup({ canWrite = () => false, confirm, say, offerUndo, read = readCleanup, run = runCleanup, undo = undoCleanup, onChanged = () => {} } = {}) {
  let busy = false;
  async function back(batch, proof) {
    if (busy) return;
    busy = true;
    try { const d = await undo(batch, proof); say(`Restored ${num(d.restored)}.`); onChanged(); }
    catch (e) { say('Could not undo. Try again.'); }
    finally { busy = false; }
  }
  async function click() {
    if (busy || !canWrite()) return;
    busy = true;
    try {
      let d;
      try { d = await read(); } catch (e) { if (!(e && e.status === 404)) say('Could not read the errors. Try again.'); return; }
      if (num(d.retry) + num(d.dismiss) === 0) { say('Nothing to clean up.'); return; }
      if (!(await confirm(confirmText(d)))) return;
      let out;
      try { out = await run(d.proof); } catch (e) { say(e && e.status === 403 ? 'This was out of date. Click ERRORS again.' : 'Could not clean up. Try again.'); return; }
      onChanged();
      if (out.batch && out.undo_proof) offerUndo(doneText(out), () => back(out.batch, out.undo_proof));
      else say(doneText(out));
    } finally { busy = false; }
  }
  return { click };
}
