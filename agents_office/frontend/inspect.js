// Inspection drawer + tower name. Metadata only: everything shown here comes from /api/inspect/* and /api/tower,
// which never carry prompts, outputs or question text. The one exception is the reply panel below: the question text
// is fetched on demand from /api/question/<id> (and the session chat from /api/thread/<occ>) while the drawer is open, held only in
// that DOM node and removed on close, on resolution and when the feed reports the question closed. Rendered with textContent / createElement, never innerHTML.
// Agent-authored text (the pending question, the agent's reply turns, the streaming partial) is shown as safe Markdown by
// md.js (DOM nodes only, http(s) links only). Human text (queue rows, `in` turns, drafts) stays plain textContent.
import { renderMarkdown } from './md.js';

const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };

export function fmtDuration(s) {
  if (s == null) return '—';
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}
// Name shown on an avatar: the session tag is added only while two or more sessions of that agent are present.
// What the drawer says when nothing holds a run. A session whose only blocker is a pending question holds no run
// (the asking run already ended), so that is waiting, not "no runs".
// True when keystrokes belong to a text-entry control (textarea, contenteditable) and must not reach the camera hotkeys.
/** URL HUD flag: `?hud=0` (`false|off|no`) starts with the HUD hidden, `?hud=1` (`true|on|yes`) forces it shown; null = no flag (stored choice applies). */
export function hudFlag(search) {
  let q; try { q = new URLSearchParams(search || ''); } catch { return null; }
  const raw = q.get('hud'), v = raw == null ? '' : raw.trim().toLowerCase();
  return ['1', 'true', 'on', 'yes'].includes(v) ? 1 : ['0', 'false', 'off', 'no'].includes(v) ? 0 : null;
}
export function isTypingTarget(el) {
  return !!el && (el.tagName === 'TEXTAREA' || el.isContentEditable === true || el.contentEditable === 'true');
}
export function noRunsText(waitingSince) {
  return waitingSince ? 'Waiting for a human.' : 'No runs held right now.';
}

export function sessionLabel(name, stag, siblings) { return siblings > 1 && stag ? `${name} ·${stag}` : name; }
export function since(iso, now = Date.now()) {
  const t = Date.parse(iso); if (!t) return '';
  return fmtDuration(Math.max(0, Math.floor((now - t) / 1000))) + ' ago';
}

export function days(iso, now = Date.now()) {
  const t = Date.parse(iso); if (!t) return '';
  const n = Math.max(1, Math.floor((now - t) / 86400000));
  return `${n} day${n === 1 ? '' : 's'}`;
}

const RECHECK_MS = 5000;
const OFFICE_HDR = { 'X-Office-Request': '1' };
const readQuestion = (id) => fetch(`api/question/${encodeURIComponent(id)}`, { cache: 'no-store', headers: OFFICE_HDR })
  .then((r) => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); });
const mdBox = (cls, text) => { const b = el('div', cls); b.appendChild(renderMarkdown(text)); return b; };
const sendAnswer = (id, answer, proof) => fetch(`api/question/${encodeURIComponent(id)}/answer`, {
  method: 'POST', cache: 'no-store', headers: { ...OFFICE_HDR, 'Content-Type': 'application/json' }, body: JSON.stringify({ answer, proof }),
}).then((r) => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); });

const sendDismiss = (id, proof) => fetch(`api/question/${encodeURIComponent(id)}/dismiss`, {
  method: 'POST', cache: 'no-store', headers: { ...OFFICE_HDR, 'Content-Type': 'application/json' }, body: JSON.stringify({ proof }),
}).then((r) => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); });
// "since 5h 3m ago" while the wait is under a day, "for 2 days" after.
export function waitAge(iso, now = Date.now()) { const t = Date.parse(iso); return t && now - t >= 86400000 ? `for ${days(iso, now)}` : `since ${since(iso, now)}`; }

// Reply panel for ONE pending question. The proof lives in this closure only; the answer is sent in a POST body.
export function createQuestionPanel(qid, { read = readQuestion, send = sendAnswer, dismiss = sendDismiss, onDismissed = () => {} } = {}) {
  const box = el('div', 'dq');
  let proof = '', form = null, gone = false, busy = false;
  const note = (t) => { busy = false; box.replaceChildren(el('div', 'dsub', t)); form = null; proof = ''; };
  const resolved = (d) => note(d.answered_via === 'office' ? 'Answered from the Office.' : `Already answered${d.answered_via ? ' (' + d.answered_via + ')' : ''}.`);
  function show(d) {
    proof = d.proof; busy = false;
    const text = mdBox('dqtext', d.question), ta = el('textarea', 'dqa'), btn = el('button', 'dedit dsend', 'Send answer'), msg = el('div', 'dsub');
    ta.rows = 4; ta.maxLength = 8000; ta.setAttribute('aria-label', 'Your answer'); btn.type = 'button';
    btn.addEventListener('click', async () => {
      const v = ta.value.trim(); if (!v || gone || busy) return;
      busy = true; btn.disabled = ta.disabled = dbtn.disabled = true; msg.textContent = 'Sending…';
      try {
        const r = await send(qid, v, proof); if (gone) return;
        if (r.outcome === 'accepted') note('Answered. The agent will carry on.'); else resolved(r);
      } catch (e) {
        if (gone) return;
        // No retry loop: re-read first, and show what is true now.
        try { const d2 = await read(qid); if (gone) return; if (d2.status === 'pending' && d2.question != null && d2.proof) { show(d2); form.msg.textContent = 'Could not send. Try again.'; } else resolved(d2); }
        catch { if (!gone) note('This question is no longer waiting for an answer.'); }
      }
    });
    form = { ta, msg };
    // Dismiss: two steps inline (no window.confirm). The agent gets no answer.
    const dbtn = el('button', 'dedit ddismiss', 'Dismiss'), ask = el('div', 'dconfirm'); dbtn.type = 'button';
    const yes = el('button', 'dedit ddanger', 'Yes, dismiss'), keep = el('button', 'dedit', 'Keep'); yes.type = keep.type = 'button';
    ask.append(el('div', 'dsub', 'Dismiss this question? The agent gets no answer. This cannot be undone.'), yes, keep);
    const tail = () => box.replaceChildren(el('div', 'dsub', 'Question'), text, ta, btn, dbtn, msg);
    dbtn.addEventListener('click', () => { if (!gone) box.replaceChildren(el('div', 'dsub', 'Question'), text, ta, btn, ask, msg); });
    keep.addEventListener('click', () => { if (!gone) tail(); });
    yes.addEventListener('click', async () => {
      if (gone || busy) return;
      busy = true; yes.disabled = keep.disabled = btn.disabled = ta.disabled = true; msg.textContent = 'Dismissing…';
      try {
        const r = await dismiss(qid, proof); if (gone) return;
        if (r.outcome === 'dismissed') { note('Dismissed. The agent will not get an answer.'); onDismissed(); } else resolved(r);
      } catch (e) {
        if (gone) return;
        try { const d2 = await read(qid); if (gone) return; if (d2.status === 'pending' && d2.question != null && d2.proof) { show(d2); form.msg.textContent = 'Could not dismiss. Try again.'; } else resolved(d2); }
        catch { if (!gone) note('Could not verify whether the question was dismissed. Reopen the panel to check.'); }
      }
    });
    tail();
  }
  box.append(el('div', 'dsub', 'Loading question…'));
  read(qid).then((d) => { if (gone) return; if (d.status === 'pending' && d.question != null && d.proof) show(d); else resolved(d); })
    .catch(() => { if (!gone) note('This question is no longer waiting for an answer.'); });
  return {
    node: box,
    closed() { if (!gone) { note('This question was answered.'); gone = true; } },   // gone: a read still in flight cannot bring the form back
    _unused: 0,   // the feed reports it closed: drop the text node and the form
    destroy() { gone = true; box.replaceChildren(); proof = ''; form = null; },
  };
}

// A session that waits for a human but has no reply box (a stalled flow, a row with no run, a question this building cannot answer) still
// needs a way out. Two inline steps, no window.confirm. First the platform: the same relay as the reply panel's Dismiss, no proof (there
// was no read to mint one). When the relay refuses it (404: not held here, or already gone) the Office hides the session on its own
// (api/session/<occ>/dismiss, a flag of this Office, nothing is sent to the platform). Any other failure is shown and can be retried.
const sendWaitDismiss = (qid) => fetch(`api/question/${encodeURIComponent(qid)}/dismiss`, {
  method: 'POST', cache: 'no-store', headers: { ...OFFICE_HDR, 'Content-Type': 'application/json' }, body: JSON.stringify({ proof: '' }),
}).then(async (r) => { if (!r.ok) throw Object.assign(new Error('HTTP ' + r.status), { status: r.status }); return r.json(); });
export function createWaitDismissPanel(qid, occ, { dismiss = sendWaitDismiss, hide = postDismiss, onDismissed = () => {} } = {}) {
  const box = el('div', 'dq dwaitdismiss'); let gone = false, busy = false;
  const dbtn = el('button', 'dedit ddismiss', 'Dismiss'), ask = el('div', 'dconfirm'), msg = el('div', 'dsub', ''); dbtn.type = 'button';
  const yes = el('button', 'dedit ddanger', 'Yes, dismiss'), keep = el('button', 'dedit', 'Keep'); yes.type = keep.type = 'button';
  ask.append(el('div', 'dsub', 'Dismiss this wait? The agent gets no answer. This cannot be undone.'), yes, keep);
  const idle = () => box.replaceChildren(dbtn, msg);
  const done = (t) => { busy = false; box.replaceChildren(el('div', 'dsub', t)); onDismissed(t); };
  dbtn.addEventListener('click', () => { if (!gone && !busy) box.replaceChildren(ask, msg); });
  keep.addEventListener('click', () => { if (!gone && !busy) { msg.textContent = ''; idle(); } });
  const fail = (t) => { if (gone) return; busy = false; yes.disabled = keep.disabled = false; msg.textContent = t; };
  yes.addEventListener('click', async () => {
    if (gone || busy) return; busy = true; yes.disabled = keep.disabled = true; msg.textContent = 'Dismissing…';
    let viaPlatform = false;
    if (qid) {
      try { const r = await dismiss(qid); if (gone) return; if (r && (r.outcome === 'dismissed' || r.outcome === 'already_resolved')) viaPlatform = true; else return fail('Could not dismiss. Try again.'); }
      catch (e) { if (gone) return; if (!(e && e.status === 404 && occ)) return fail('Could not dismiss. Try again.'); }
    }
    if (viaPlatform) return done('Dismissed. The agent will not get an answer.');
    if (!occ) return fail('Could not dismiss. Try again.');
    try { await hide(occ); if (gone) return; done('Removed from this office. The agent is not told.'); }
    catch (e) { fail(e && e.status === 404 ? 'This session cannot be dismissed (it is working again, or you cannot change it).' : 'Could not dismiss. Try again.'); }
  });
  idle();
  return { node: box, destroy() { gone = true; box.replaceChildren(); } };
}

// Retry button for ONE errored session. The browser sends the occupant id only; the hub resolves the run. The preflight
// decides whether the button exists at all (a watch-only viewer gets a 404 and sees nothing). Reasons are codes, never text.
const readRetry = (occ) => fetch(`api/session/${encodeURIComponent(occ)}/retry`, { cache: 'no-store', headers: OFFICE_HDR })
  .then((r) => { if (!r.ok) throw Object.assign(new Error('HTTP ' + r.status), { status: r.status }); return r.json(); });
const postRetry = (occ, proof) => fetch(`api/session/${encodeURIComponent(occ)}/retry`, {
  method: 'POST', cache: 'no-store', headers: { ...OFFICE_HDR, 'Content-Type': 'application/json' }, body: JSON.stringify({ proof }),
}).then(async (r) => { if (!r.ok) { const j = await r.json().catch(() => ({})); throw Object.assign(new Error('HTTP ' + r.status), { status: r.status, detail: j && j.detail }); } return r.json(); });
// "OK, dismiss from office": a flag of this Office only (api/session/<occ>/dismiss), nothing is sent to the platform.
const postDismiss = (occ) => fetch(`api/session/${encodeURIComponent(occ)}/dismiss`, {
  method: 'POST', cache: 'no-store', headers: { ...OFFICE_HDR, 'Content-Type': 'application/json' }, body: '{}',
}).then(async (r) => { if (!r.ok) { const j = await r.json().catch(() => ({})); throw Object.assign(new Error('HTTP ' + r.status), { status: r.status, detail: j && j.detail }); } return r.json(); });
const WHY_RETRY = {
  not_error: 'This run did not end in an error, so there is nothing to retry.',
  live_on_session: 'This session already has a run going.',
  not_retryable: 'This run cannot be retried.',
  superseded: 'A newer message already continued this session.',
};
// The one line that says what the platform's automatic retry is doing (errored-agents 6/7). `ar` is the reducer's
// {origin, state, fire_at, running}; `sessionState` is the session's drawer state. Returns '' when there is nothing to say.
export function autoRetryLine(ar, sessionState) {
  if (!ar) return '';
  if (sessionState === 'error') {
    if (ar.state === 'pending') {
      const t = ar.fire_at ? new Date(ar.fire_at) : null;
      return t && !isNaN(t) ? `Retrying automatically at ${String(t.getHours()).padStart(2, '0')}:${String(t.getMinutes()).padStart(2, '0')}` : 'Retrying automatically soon';
    }
    // A fired claim with no retry run yet is the dispatch still under way (it can even fall back to pending): not a failure.
    if (ar.state === 'fired' && ar.origin !== 'auto') return 'Retrying automatically';
    return ar.origin === 'auto' || ar.state === 'skipped' || ar.state === 'cancelled' ? 'Automatic retry did not help, needs you' : '';
  }
  return ar.origin === 'auto' && ar.running ? 'Retried automatically' : '';
}
// Same-run runner recovery (errored-agents 6a). `dp` is the reducer's {since, elapsed_s, attempts, queued, next_attempt_at, expired}.
// Not an error and not an auto-retry: the platform is re-posting the SAME run, and there is nothing for the operator to do.
// First 90 s: "reconnecting"; after that, "queued", with the next-try time only when the platform sent a usable one.
export const RECONNECT_S = 90;
const hhmm = (iso) => { const t = iso ? new Date(iso) : null; return t && !isNaN(t) ? `${String(t.getHours()).padStart(2, '0')}:${String(t.getMinutes()).padStart(2, '0')}` : ''; };
export function dispatchPhase(dp) { return !dp ? '' : (dp.elapsed_s != null ? dp.elapsed_s >= RECONNECT_S : dp.queued) ? 'queued' : 'reconnecting'; }
export function dispatchLine(dp) {
  const ph = dispatchPhase(dp);
  if (!ph) return '';
  if (ph === 'reconnecting') {
    const n = dp.attempts > 0 ? `attempt ${dp.attempts}, ` : '', s = dp.elapsed_s != null ? `${dp.elapsed_s} s` : '';
    const inner = [n.replace(/, $/, ''), s].filter(Boolean).join(', ');
    return `Reconnecting to runner. Waiting for the workspace runner${inner ? ` (${inner})` : ''}. Nothing to do.`;
  }
  const t = dp.expired ? '' : hhmm(dp.next_attempt_at);
  return `Queued for runner${t ? `, next try ${t}` : ''}. Nothing to do.`;
}
// A refusal that can never clear (the server already hid the session's error): the panel says so, then lets the drawer drop the avatar.
export const GIVE_UP = new Set(['not_retryable', 'superseded', 'bad_request']);
export const DISMISS_MS = 1500;
export function createRetryPanel(occ, { read = readRetry, post = postRetry, dismissPost = postDismiss, onRetried = () => {}, onDismissed = () => {}, dismissMs = DISMISS_MS, autoPending = false } = {}) {
  const box = el('div', 'dretry'); let gone = false, sending = false, proof = '';
  // The dismiss button is always there for an errored session, whatever the platform says about Retry (it is not a platform action).
  const dismissRow = () => {
    const b = el('button', 'dchip ddismissbtn', 'OK, dismiss from office'); b.type = 'button'; const note = el('div', 'dsub', '');
    b.addEventListener('click', async () => {
      if (sending || gone) return;
      sending = true; b.disabled = true; note.textContent = 'Dismissing…';
      try { await dismissPost(occ); if (gone) return; onDismissed(true); }
      catch (e) { if (gone) return; b.disabled = false; note.textContent = e && e.status === 404 ? 'This session cannot be dismissed (it is not in an error any more, or you cannot change it).' : 'Could not dismiss. Try again.'; }
      finally { sending = false; }
    });
    const row = el('div', 'ddismiss'); row.append(b, note); return row;
  };
  const say = (t) => box.replaceChildren(el('div', 'dsub', t), dismissRow());
  const giveUp = () => { say('This run cannot be retried, so it is leaving the office.'); setTimeout(() => { if (!gone) onDismissed(); }, dismissMs); };
  // (Re)load the preflight. The proof it returns expires, so a refused write loads it again and asks for a fresh click.
  function load(notice = '') {
    return read(occ).then((d) => {
      if (gone) return;
      proof = '';
      if (!d || !d.proof) { if (notice) say(notice); else box.replaceChildren(dismissRow()); return; }
      if (d.dismissed) { giveUp(); return; }
      if (!d.can_retry) { say(d.reason_code ? (WHY_RETRY[d.reason_code] || 'Retry is not available for this run.') : notice); return; }
      proof = d.proof;
      const b = el('button', 'dchip dretrybtn', autoPending ? 'Retry now' : 'Retry'); b.type = 'button';
      const note = el('div', 'dsub', notice);
      b.addEventListener('click', async () => {
        if (sending || gone) return;
        sending = true; b.disabled = true; note.textContent = 'Sending…';
        let again = false;
        try { await post(occ, proof); if (gone) return; box.replaceChildren(el('div', 'dsub', 'Retry started.')); onRetried(); }
        catch (e) {
          if (gone) return;
          const code = e && e.detail;
          if (e && e.status === 403) again = true;       // the proof expired: never resend it
          else if (e && (e.status === 409 && GIVE_UP.has(code))) giveUp();
          else { note.textContent = e && e.status === 409 ? (WHY_RETRY[code] || 'Retry is not available for this run.') : 'Could not start the retry. Try again.'; b.disabled = e && e.status === 409; }
        } finally { sending = false; }
        if (again) await load('This panel was out of date and has been refreshed. Click Retry again to confirm.');
      });
      box.replaceChildren(b, note, dismissRow());
    }).catch((e) => { if (gone) return; if (e && e.status === 410) giveUp(); else if (e && e.status === 404) say('Retry is not available for this run: it is not in an error, or you do not have access to it.'); else box.replaceChildren(dismissRow()); });      // 410: the run was dismissed (leave the office); 404 (not in error, or watch-only) and any other failure: no button
  }
  load();
  return { node: box, destroy() { gone = true; proof = ''; box.replaceChildren(); } };
}

const ACT_SLOW_MS = 10000, ACT_FAST_MS = 2000, AUTO_RETRY_MS = 8000, TOOL_FOLD = 6;
const readActivity = (occ) => fetch(`api/activity/${encodeURIComponent(occ)}`, { cache: 'no-store', headers: OFFICE_HDR })
  .then((r) => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); });

// Live activity of ONE session (replaces the read-only thread): header (status, task, card link), then the turns and tool steps oldest to
// newest, newest at the bottom. Text lives in this DOM node only (textContent / mdBox), is re-read every 2 s while a run is active
// (10 s otherwise) and is dropped on destroy. A chat-started run's live text belongs to the chat panel, so no second working row here.
export function createActivityPanel(occ, { read = readActivity, every = ACT_SLOW_MS, fast = ACT_FAST_MS, onStale = null } = {}) {
  const box = el('div', 'dthread dactivity'), head = el('div', 'dahead'), list = el('div', 'dtlist');
  let gone = false, first = true, timer = null, busy = false, prevSig = '', stamps = [], bodies = [];
  box.append(head, list);
  const note = (t) => list.replaceChildren(el('div', 'dsub', t));
  const stampOf = (it) => `${it.k === 'in' ? 'In' + (it.from ? ' · ' + it.from : '') : it.k === 'agent' ? 'Reply' + (it.status ? ' · ' + it.status : '') : 'Tool'}${it.at ? ' · ' + since(it.at) : ''}`;
  function toolRow(it) {
    const r = el('div', 'dtool'); r.dataset.state = it.state || 'running';
    r.append(el('b', null, it.name || 'tool'), el('span', 'dsub', ` ${it.summary || ''}`), el('span', 'dsub', ` · ${it.state || 'running'}`));
    return r;
  }
  function renderHead(d) {
    const s = d.session || {}, kids = [el('div', 'dsub', `${s.status || 'idle'}${s.task ? ' · ' + s.task : ''}`)];
    if (s.card_url) { const a = el('a', 'dlink', 'Open card'); a.href = s.card_url; a.target = '_blank'; a.rel = 'noopener noreferrer'; kids.push(a); }
    head.replaceChildren(...kids);
  }
  function render(d) {
    renderHead(d);
    const items = Array.isArray(d.items) ? d.items : [], act = d.active || null;
    const live = act && !act.chat && act.text ? act.text : '';
    const top = list.scrollTop || 0, atBottom = first || (top + (list.clientHeight || 0) >= (list.scrollHeight || 0) - 4);
    const sig = JSON.stringify([!!d.more, live, items.map((it) => [it.k, it.from, it.status, it.name, it.summary, it.state, it.text == null ? '' : String(it.text), !!it.truncated])]);
    if (!first && sig === prevSig && stamps.length === items.length) { items.forEach((it, i) => { if (stamps[i]) stamps[i].textContent = stampOf(it); }); return; }
    prevSig = sig;
    const kids = [], nextBodies = []; stamps = [];
    if (d.more) kids.push(el('div', 'dsub', 'Older activity is not shown.'));
    if (!items.length && !live) kids.push(el('div', 'dsub', 'No activity yet.'));
    for (let i = 0; i < items.length; i++) {
      const it = items[i];
      if (it.k === 'tool') {
        let j = i; while (j < items.length && items[j].k === 'tool') j++;
        const run = items.slice(i, j), fold = run.length > TOOL_FOLD ? run.length - TOOL_FOLD : 0;
        if (fold) kids.push(el('div', 'dsub dfold', `… ${fold} earlier tool steps`));
        run.slice(fold).forEach((x) => kids.push(toolRow(x)));
        for (let k = i; k < j; k++) stamps[k] = null;
        i = j - 1; continue;
      }
      const agent = it.k === 'agent', txt = it.text == null ? '' : String(it.text);
      const c = el('div', 'dturn'); c.dataset.role = agent ? 'agent' : 'in';
      const h = el('div', 'dsub', stampOf(it)); stamps[i] = h;
      let bodyNode;
      if (agent) {   // the rendered Markdown body is reused while its text is unchanged
        const key = JSON.stringify([txt, !!it.truncated]), old = bodies[i];
        bodyNode = old && old.key === key ? old.node : mdBox('dttext', txt); nextBodies[i] = { key, node: bodyNode };
      } else bodyNode = el('div', 'dttext', txt);
      c.append(h, bodyNode);
      if (it.truncated) c.append(el('div', 'dsub', '… truncated'));
      kids.push(c);
    }
    if (live) { const c = el('div', 'dturn dlive'); c.dataset.role = 'agent'; c.append(el('div', 'dsub', 'Working…'), mdBox('dttext', live)); kids.push(c); }
    bodies = nextBodies;
    list.replaceChildren(...kids);
    list.scrollTop = atBottom ? (list.scrollHeight || 0) : top;
    first = false;
  }
  function arm(d) { if (gone) return; clearTimeout(timer); timer = setTimeout(refresh, d && d.active ? fast : every); }
  async function refresh() {
    if (gone || busy) return;
    busy = true; let d = null;
    try { d = await read(occ); if (!gone) render(d); }
    catch (e) {   // a later failure keeps what is shown; an occupant that vanished after it loaded (session re-keyed) asks its owner to re-resolve
      if (gone) return;
      if (first) note(/HTTP 404\b/.test((e && e.message) || '') ? 'No activity is available for this run. It may belong to another workspace, or the platform no longer holds it.' : 'The activity could not be loaded.'); else if (onStale) onStale();
    }
    finally { busy = false; arm(d); }
  }
  note('Loading activity…');
  refresh();
  return {
    node: box, refresh,
    destroy() { gone = true; clearTimeout(timer); timer = null; list.replaceChildren(); head.replaceChildren(); stamps = []; bodies = []; prevSig = ''; },
  };
}

// ── Continuous chat with ONE session (card 4385bf3b) ──────────────────────────────────────────────────────────
// Agents Platform owns the queue; this panel only shows it. The panel closure captures its occupant id and drops every
// async result once destroyed (like the question panel), so switching characters never carries text or replies across.
const CHAT_FAST_MS = 1000, CHAT_SLOW_MS = 10000;
const chatErr = (r) => r.json().catch(() => ({})).then((d) => { throw Object.assign(new Error('HTTP ' + r.status), { status: r.status, detail: d && d.detail }); });
const readChat = (occ) => fetch(`api/chat/${encodeURIComponent(occ)}`, { cache: 'no-store', headers: OFFICE_HDR })
  .then((r) => (r.ok ? r.json() : chatErr(r)));
const postChat = (occ, path, payload) => fetch(`api/chat/${encodeURIComponent(occ)}/${path}`, {
  method: 'POST', cache: 'no-store', headers: { ...OFFICE_HDR, 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
}).then((r) => (r.ok ? r.json() : chatErr(r)));
const newMsgId = () => (globalThis.crypto && crypto.randomUUID ? crypto.randomUUID() : 'm' + Date.now().toString(36) + Math.random().toString(36).slice(2, 12));
const WHY = {
  busy: 'Waiting for the agent to finish its current turn.',
  human_wait: 'Held: the agent is waiting for an answer to its question.',
  needs_confirmation: 'Held: reopen this panel to confirm you are still here.',
  previous_failed: 'Held: the previous chat turn failed.',
  session_reset: 'Held: a reset of this session is pending, so chat waits.',
};
const WHY_OFF = {
  session_retired: 'This session was retired, so it cannot be continued.',
  agent_deleted: 'This agent no longer exists.',
  no_session: 'This character has no session to continue yet.',
  no_target: 'This session has no task to continue.',
  read_only: 'You can watch this agent but not message it.',
  queue_full: 'Too many messages are waiting.',
};
const WHY_REFUSED = { superseded: 'not sent: the session was replaced', membership_revoked: 'not sent: access was removed', agent_deleted: 'not sent: the agent no longer exists', session_retired: 'not sent: the session was retired', session_unavailable: 'not sent: session unavailable', card_held: 'not sent: this task card is held for size, so no new run can start on it', dispatch_failed: 'not sent: it could not be started (see the platform log)' };

export function createChatPanel(occ, { read = readChat, post = postChat, fast = CHAT_FAST_MS, slow = CHAT_SLOW_MS, onTurn = null, newId = newMsgId } = {}) {
  const box = el('div', 'dchat'), list = el('div', 'dclist'), form = el('div', 'dcform'), msg = el('div', 'dsub dcmsg');
  const ta = el('textarea', 'dqa dcta'), btn = el('button', 'dedit dsend', 'Send'), resume = el('button', 'dedit', 'Resume chat');
  ta.rows = 3; ta.maxLength = 8000; ta.setAttribute('aria-label', 'Message to this agent'); btn.type = 'button'; resume.type = 'button'; resume.hidden = true;
  form.append(ta, btn);
  box.append(list, resume, msg, form);
  let gone = false, timer = null, busy = false, sending = false, msgText = '', proof = '', scope = '', msgId = '', seen = new Map(), wasActive = false, canSend = false;
  const wipe = () => { list.replaceChildren(); ta.value = ''; msgId = ''; proof = ''; seen = new Map(); msg.textContent = ''; msg.dataset.kind = ''; };
  // One status slot, four kinds of text: load (first read), net (read failed), off (chat unavailable), send (the last send).
  // A good read clears load/net and sets or clears off; a send message is only cleared by the next send.
  const say = (t, kind = '') => { msg.textContent = t || ''; msg.dataset.kind = t ? kind : ''; };
  const kindOf = () => msg.dataset.kind || '';
  const clear = (...ks) => { if (ks.includes(kindOf())) say(''); };
  function render(d) {
    if (d.scope) { if (scope && scope !== d.scope) wipe(); scope = d.scope; }
    proof = d.proof || '';
    canSend = !!d.can_send;
    form.hidden = !canSend;
    clear('load', 'net', 'off');
    if (!canSend) say(WHY_OFF[d.unavailable_reason] || 'Chat is not available for this character.', 'off');
    const kids = [], queue = Array.isArray(d.queue) ? d.queue : [];
    let turned = false;
    queue.forEach((r) => {
      const prev = seen.get(r.id); seen.set(r.id, r.state);
      if (prev && prev !== 'delivered' && r.state === 'delivered') turned = true;
      if (r.state === 'delivered') return;          // delivered text lives in the thread now
      const c = el('div', 'dturn dcq'); c.dataset.role = 'in'; c.dataset.state = r.state;
      const why = r.state === 'refused' ? (WHY_REFUSED[r.refuse_reason] || 'not sent') : r.state === 'claiming' ? 'sending' : (WHY[r.hold_reason] || 'Queued');
      c.append(el('div', 'dsub', `${r.mine ? 'You' : 'Someone'} · ${r.state === 'queued' ? 'Queued · ' : ''}${why}`));
      if (r.text != null) c.append(el('div', 'dttext', String(r.text)));
      kids.push(c);
    });
    const a = d.active;
    if (a && a.chat && a.partial) { const c = el('div', 'dturn dcpartial'); c.dataset.role = 'agent'; c.append(el('div', 'dsub', 'Reply · streaming'), mdBox('dttext', String(a.partial))); kids.push(c); }
    else if (a && a.chat) { const c = el('div', 'dturn dcpartial'); c.dataset.role = 'agent'; c.append(el('div', 'dsub', 'The agent is working…')); kids.push(c); }
    list.replaceChildren(...kids);
    resume.hidden = !(canSend && queue.some((r) => r.state === 'queued' && r.hold_reason === 'previous_failed'));
    const active = !!(a && a.chat);
    if ((turned || (wasActive && !active)) && onTurn) onTurn();
    wasActive = active;
    return !!queue.some((r) => r.state === 'queued' || r.state === 'claiming') || active;
  }
  async function refresh() {
    if (gone || busy) return false;
    busy = true; let live = false;
    try { const d = await read(occ); if (!gone) live = render(d); }
    catch (e) {
      if (gone) return false;
      if (e && (e.status === 404 || e.status === 401)) { wipe(); canSend = false; form.hidden = true; resume.hidden = true; say('This chat is not available.', 'off'); }
      else if (['', 'load', 'net'].includes(kindOf())) say('Reconnecting…', 'net');   // never over a send error or the unavailable reason
    } finally { busy = false; }
    return live;
  }
  function loop(live) { if (gone) return; clearTimeout(timer); timer = setTimeout(async () => loop(await refresh()), live ? fast : slow); }
  async function send() {
    const text = ta.value.trim();
    if (!text || !canSend || sending) return;     // one send at a time: a second click must not reuse the first one's id
    if (!msgId || msgText !== text) { msgId = newId(); msgText = text; }   // a failed send keeps text AND id; edited text is a new message
    const id = msgId; clear('send'); sending = true;
    try {
      await post(occ, 'messages', { text, client_msg_id: id, proof });
      if (gone) return;
      if (ta.value.trim() === text) ta.value = '';
      msgId = ''; loop(await refresh());
    } catch (e) {
      if (gone) return;
      const d = e && e.detail;
      say(WHY_OFF[d] || (e && e.status === 409 ? String(d || 'Not sent.') : 'Not sent. Your text is kept, try again.'), 'send');
      if (e && e.status === 409 && WHY_OFF[d]) { msgId = ''; refresh(); }
    } finally { sending = false; }
  }
  btn.addEventListener('click', send);
  ta.addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); send(); } });
  resume.addEventListener('click', async () => {
    clear('resume');
    try { await post(occ, 'resume', { proof }); } catch { if (!gone) say('Could not resume.', 'resume'); return; }   // its own kind: only a later resume clears it
    if (!gone) loop(await refresh());
  });
  form.hidden = true;
  say('Loading chat…', 'load');
  refresh().then(loop);
  return { node: box, refresh, destroy() { gone = true; clearTimeout(timer); timer = null; wipe(); } };
}

export function createDrawer(root, { read, send, dismiss, waitDismiss = sendWaitDismiss, waitHide = postDismiss, readActivity: rdActivity = readActivity, activityMs = ACT_SLOW_MS, chatApi = { read: readChat, post: postChat }, retryApi = { read: readRetry, post: postRetry }, chatMs = { fast: CHAT_FAST_MS, slow: CHAT_SLOW_MS }, autoRetryMs = AUTO_RETRY_MS, getJson = (u) => fetch(u, { cache: 'no-store' }).then(async (r) => { if (!r.ok) { const b = await r.json().catch(() => null); throw Object.assign(new Error('HTTP ' + r.status), { status: r.status, detail: b && typeof b.detail === 'string' ? b.detail : '' }); } return r.json(); }), editor = null, onGone = () => {} } = {}) {
  const body = root.querySelector('.dbody'), title = root.querySelector('.dtitle');
  root.querySelector('.dclose').addEventListener('click', close);
  let wpanel = null;
  let current = null, editing = null, qpanel = null, qid = '', qtimer = null, tpanel = null, cpanel = null, rpanel = null, artimer = null;
  const endQ = () => { if (wpanel) { wpanel.destroy(); wpanel = null; } if (qpanel) { qpanel.destroy(); qpanel = null; } qid = ''; clearInterval(qtimer); qtimer = null; };
  const endR = () => { if (rpanel) { rpanel.destroy(); rpanel = null; } clearTimeout(artimer); artimer = null; };
  const endT = () => { if (tpanel) { tpanel.destroy(); tpanel = null; } if (cpanel) { cpanel.destroy(); cpanel = null; } };
  // An agent panel follows its one session by occupant id, which changes when a provisional run key becomes a session: re-open to re-resolve it.
  function threadBlock(occ, agentId) { endT(); tpanel = createActivityPanel(occ, { read: rdActivity, every: activityMs, onStale: agentId ? () => { if (same('agent', agentId)) open('agent', agentId); } : null }); cpanel = createChatPanel(occ, { read: chatApi.read, post: chatApi.post, fast: chatMs.fast, slow: chatMs.slow, onTurn: () => { if (tpanel) tpanel.refresh(); } }); return [el('h4', null, 'Activity and chat'), tpanel.node, cpanel.node]; }
  // An errored session offers one Retry, on whichever panel shows that session; the Doctor's patient opens the same drawer.
  // While the line can still change (pending, dispatching, retry running) read the session again; re-open only when it did,
  // so a half-typed chat message is not thrown away by a poll that found nothing new.
  const autoMoves = (ar, state, dp = null) => !!dp || !!ar && (ar.state === 'pending' || ar.running || (state === 'error' && ar.state === 'fired' && ar.origin !== 'auto'));
  const arOf = (kind, d) => (kind === 'agent' ? (d.sessions && d.sessions.length === 1 ? d.sessions[0] : {}) : d);
  function armAuto(kind, id, ar, state, dp = null) {
    clearTimeout(artimer); artimer = null;
    if (!autoMoves(ar, state, dp)) return;
    artimer = setTimeout(async () => {
      if (!same(kind, id)) return;
      try {
        const d = arOf(kind, await getJson(`api/inspect/${kind}/${encodeURIComponent(id)}`));
        if (!same(kind, id)) return;
        // Recovery: seconds, phase and next-try time update inside the open line (no re-open, a half-typed chat message stays);
        // only the line appearing or disappearing re-opens.
        if (dp || d.dispatch) {
          if (!!d.dispatch !== !!dp || !dpEl) { open(kind, id); return; }
          dpEl.textContent = dispatchLine(d.dispatch);
        }
        if (d.state !== state || autoRetryLine(d.auto_retry, d.state) !== autoRetryLine(ar, state) || (!!d.auto_retry && d.auto_retry.state) !== (!!ar && ar.state)) { open(kind, id); return; }
      } catch (e) { /* try again on the next tick */ }
      if (same(kind, id)) armAuto(kind, id, ar, state, dp);
    }, autoRetryMs);
  }
  function retryBlock(occ, id, kind, ar = null, first = null) {
    endR(); armAuto(kind, id, ar, 'error'); let once = first;
    rpanel = createRetryPanel(occ, { ...retryApi, read: (o) => { if (once) { const d = once; once = null; return Promise.resolve(d); } return retryApi.read(o); }, autoPending: !!(ar && ar.state === 'pending'), onDismissed: (byUser) => { if (current && current.id === id && current.kind === kind) { onGone('session', occ, true, byUser === true ? 'dismiss' : ''); close(); } }, onRetried: () => setTimeout(() => { if (current && current.id === id && current.kind === kind) open(kind, id); }, 1500) });
    const line = autoRetryLine(ar, 'error');
    return line ? [rpanel.node, el('div', 'dsub dautoretry', line)] : [rpanel.node];
  }
  // A session that is running again after an automatic retry has no Retry button; the line alone says why it is busy.
  // The recovery line sits outside the error block: an errored session never shows it (it is only set on an active run).
  let dpEl = null;
  const autoLine = (ar, state, kind = '', id = '', dp = null) => {
    dpEl = null; if (kind) armAuto(kind, id, ar, state, dp);
    const out = [], t = state === 'error' ? '' : autoRetryLine(ar, state);
    if (dp && state !== 'error') { dpEl = el('div', 'dsub ddispatch', dispatchLine(dp)); out.push(dpEl); }
    if (t) out.push(el('div', 'dsub dautoretry', t));
    return out;
  };
  function questionBlock(id) { endQ(); if (!id) return []; qid = id; qpanel = createQuestionPanel(id, { read, send, dismiss, onDismissed: () => { if (current) open(current.kind, current.id, 'Dismissed. The agent will not get an answer.'); } });
    // AP-MT can replace a pending question without any feed event: re-check the id (metadata only) while a panel is open.
    qtimer = setInterval(recheck, RECHECK_MS); return [el('h4', null, 'Reply'), qpanel.node]; }
  // Waiting but nothing to answer: still dismissable (see createWaitDismissPanel). With several sessions on an agent only the platform step is safe.
  function waitBlock(d, occ) { if (!d.waiting_since || d.question_id || (!d.dismiss_id && !occ)) return []; wpanel = createWaitDismissPanel(d.dismiss_id || '', occ, { dismiss: waitDismiss, hide: waitHide, onDismissed: (t) => setTimeout(() => { if (current) open(current.kind, current.id, t); }, 1200) }); return [wpanel.node]; }
  function endEdit() { if (editing) { editing.close(); editing = null; } }
  function close() { endEdit(); endQ(); endR(); endT(); root.hidden = true; current = null; }
  root.classList.toggle('sheet', false);
  function link(href, text) { const a = el('a', 'dlink', text); a.href = href; a.target = '_blank'; a.rel = 'noopener noreferrer'; return a; }
  function agentBtn(who) { const b = el('button', 'dchip', who.name); b.addEventListener('click', () => open('agent', who.slug)); return b; }
  function runCard(r) {
    const c = el('div', 'drun'); c.dataset.status = r.status;
    const head = el('div', 'drow'); head.append(el('b', null, r.status.toUpperCase()), el('span', null, fmtDuration(r.duration_s)));
    c.append(head, el('div', 'dsub', `${r.started_by}${r.task ? ' · ' + r.task : ''}`));
    if (r.tools.length) c.append(el('div', 'dsub', 'Tools: ' + r.tools.join(', ')));
    if (r.handed_off_from) { const row = el('div', 'dsub', 'Handed off by '); row.append(agentBtn(r.handed_off_from)); c.append(row); }
    if (r.handed_off_to.length) { const row = el('div', 'dsub', 'Handed off to '); r.handed_off_to.forEach((w) => row.append(agentBtn(w))); c.append(row); }
    c.append(link(r.link, 'Open in Agents Platform'));
    return c;
  }
  // The look belongs to the agent, so the same button sits on the agent panel and on every session panel of it.
  function lookBlock(slug, kind, id) {
    if (!editor) return [];
    const out = [], tag = editor.shownAs(slug);
    if (tag) out.push(el('div', 'dsub', `Shown as: ${tag}`));
    if (editor.available()) {
      const b = el('button', 'dedit', 'Edit character'); b.type = 'button';
      b.addEventListener('click', () => { endEdit(); editing = editor.mount(body, slug, () => { editing = null; open(kind, id); }); });
      out.push(b, el('div', 'dsub', 'Applies to every session of this agent.'));
    }
    return out;
  }
  // The CLI a push figure runs in (multi-CLI S1): only a CLI other than Claude names one. Text only; no nameplate tag yet.
  const cliText = (cli) => (cli ? ` · CLI: ${cli}` : '');
  async function open(kind, id, notice = '', agentSlug = '') {
    endEdit(); endQ(); endR(); endT();
    const mine = current = { kind, id }; root.hidden = false; const nt = () => (notice ? [el('div', 'dsub dnotice', notice)] : []); body.replaceChildren(...nt(), el('div', 'dsub', 'Loading…'));
    try {
      if (kind === 'agent') {
        const d = await getJson(`api/inspect/agent/${encodeURIComponent(id)}`); if (current !== mine) return;
        title.textContent = d.name;
        const kids = [el('div', 'dsub', `${d.kind === 'workflow' ? 'Workflow' : 'Agent'} · group: ${d.group ? d.group.name : 'none'} · ${d.state}${cliText(d.cli)}`)];
        if (notice) kids.unshift(el('div', 'dsub dnotice', notice));
        kids.push(...lookBlock(id, kind, id));
        if (d.waiting_since) kids.push(el('div', 'dwait', `Waiting for a human ${waitAge(d.waiting_since)}`));
        if (d.question_id) kids.push(...questionBlock(d.question_id));
        else kids.push(...waitBlock(d, d.sessions && d.sessions.length === 1 ? d.sessions[0].occ : ''));
        if (d.sessions && d.sessions.length === 1) { if (d.sessions[0].state === 'error') kids.push(...retryBlock(d.sessions[0].occ, id, 'agent', d.sessions[0].auto_retry)); else kids.push(...autoLine(d.sessions[0].auto_retry, d.sessions[0].state, 'agent', id, d.sessions[0].dispatch)); kids.push(...threadBlock(d.sessions[0].occ, id)); }
        if (d.sessions && d.sessions.length) {
          kids.push(el('h4', null, 'Sessions present'));
          d.sessions.forEach((x) => { const b = el('button', 'dchip', `${d.sessions.length > 1 ? '·' + x.stag + ' · ' : ''}${x.state}`); b.addEventListener('click', () => open('session', x.occ, '', id)); kids.push(b); });
        }
        if (d.recent_sessions && d.recent_sessions.length) {
          kids.push(el('h4', null, 'Recent sessions'));
          d.recent_sessions.forEach((x) => { const b = el('button', 'dchip', `·${x.stag} · left ${since(new Date(x.left_at * 1000).toISOString())}`); b.addEventListener('click', () => open('session', x.occ, '', id)); kids.push(b); });
        }
        kids.push(el('h4', null, 'Current and recent runs'));
        if (!d.runs.length) kids.push(el('div', 'dsub', noRunsText(d.waiting_since)));
        d.runs.forEach((r) => kids.push(runCard(r)));
        body.replaceChildren(...kids);
      } else if (kind === 'session') {
        const d = await getJson(`api/inspect/session/${encodeURIComponent(id)}`); if (current !== mine) return;
        title.textContent = `${d.agent.name} ·${d.stag}`;
        const gone = d.present === false;
        const kids = [el('div', 'dsub', (gone ? `Session · left the office${d.left_at ? ' ' + since(new Date(d.left_at * 1000).toISOString()) : ''}` : `Session · ${d.state}`) + cliText(d.agent.cli))];
        if (notice) kids.unshift(el('div', 'dsub dnotice', notice));
        const ab = el('button', 'dchip', `Agent: ${d.agent.name}`); ab.addEventListener('click', () => open('agent', d.agent.slug)); kids.push(ab);
        kids.push(...lookBlock(d.agent.slug, kind, id));
        if (d.waiting_since) kids.push(el('div', 'dwait', `Waiting for a human ${waitAge(d.waiting_since)}`));
        if (d.question_id) kids.push(...questionBlock(d.question_id));
        else kids.push(...waitBlock(d, gone ? '' : (d.occ || id)));
        if (d.state === 'error' || (gone && d.runs && d.runs[0] && d.runs[0].status === 'error')) kids.push(...retryBlock(d.occ || id, id, 'session', d.auto_retry)); else kids.push(...autoLine(d.auto_retry, d.state, 'session', id, d.dispatch));
        kids.push(...threadBlock(d.occ || id));
        kids.push(el('h4', null, 'This session\'s runs'));
        if (!d.runs.length) kids.push(el('div', 'dsub', noRunsText(d.waiting_since)));
        d.runs.forEach((r) => kids.push(runCard(r)));
        body.replaceChildren(...kids);
      } else if (kind === 'run') {
        const r = await getJson(`api/inspect/run/${encodeURIComponent(id)}`); if (current !== mine) return;
        title.textContent = `Run · ${r.agent.name}`; body.replaceChildren(runCard(r));
      } else {
        const d = await getJson('api/inspect/waiting'); if (current !== mine) return;
        title.textContent = 'Waiting for a human';
        const kids = d.waiting.length ? [] : [el('div', 'dsub', 'Nobody is waiting.')];
        d.waiting.forEach((w) => { const row = el('div', 'drun'); const h = el('div', 'drow');
          const who = w.occ ? (() => { const b = el('button', 'dchip', `${w.agent.name} ·${w.stag}`); b.addEventListener('click', () => open('session', w.occ, '', w.agent.slug)); return b; })() : agentBtn(w.agent);
          const age = w.stale ? (Date.now() - Date.parse(w.since) >= 86400000 ? `parked ${days(w.since)}` : `parked ${since(w.since)}`) : since(w.since);
          h.append(who, el('span', 'dkind', `${w.stalled ? 'Flow stalled' : 'ask'}${w.busy ? ' · running' : ''}`), el('span', null, age)); row.append(h);
          if (!w.question_id) row.append(el('div', 'dsub', w.stalled ? 'The flow stopped without concluding. Nothing to answer; it clears when the card moves on.' : 'No reply from here'));
          row.append(link(w.link, 'Open in Agents Platform')); kids.push(row); });
        body.replaceChildren(...kids);
      }
    } catch (e) {
      if (current !== mine) return;
      if (notFound(e) && (kind === 'session' || kind === 'agent')) {
        // The reducer no longer has it (replaced by a newcomer, sent home, or the app restarted). A session with a known agent shows the
        // agent instead; with nothing left to show, no Retry, chat or question exists, so the panel closes rather than print a dead end.
        // Only the reducer's own 'unknown ...' answer is a confirmed departure: a restricted viewer's blanket 404 says nothing about the session.
        if (!departed(e)) { title.textContent = kind === 'session' ? 'Session' : 'Agent'; body.replaceChildren(...nt(), el('div', 'dsub', 'Details are not available to you.')); return; }
        // An errored session the hub no longer holds can still be retried: the relay resolves the failed run from Agents Platform.
        if (kind === 'session') {
          let pre = null;
          try { pre = await retryApi.read(id); } catch { pre = null; }
          if (current !== mine) return;
          if (pre && pre.proof) {
            title.textContent = 'Errored session';
            body.replaceChildren(...nt(), el('div', 'dsub', 'This session failed and is no longer tracked live.'), ...retryBlock(id, id, 'session', null, pre));
            return;
          }
        }
        if (kind === 'session') onGone('session', id, !agentSlug);
        if (kind === 'session' && agentSlug) { open('agent', agentSlug, 'This session has left the office. Showing the agent instead.'); return; }
        if (kind === 'agent') onGone('agent', id, true);
        close(); return;
      }
      body.replaceChildren(...nt(), el('div', 'dsub', 'Could not load details (' + ((e && e.message) || 'unknown error') + ').'));
    }
  }
  const departed = (e) => /^unknown (session|agent)$/.test((e && e.detail) || '');
  const notFound = (e) => !!e && (e.status === 404 || /HTTP 404\b/.test(e.message || ''));
  const same = (k, i) => current && current.kind === k && current.id === i;
  // Called by the feed on an answer and every few seconds while a reply panel is open: if the open panel's question is no longer pending, drop its text.
  async function recheck() {
    if (!qpanel || !current || !['agent', 'session'].includes(current.kind)) return;
    const { kind, id } = current;
    try { const d = await getJson(`api/inspect/${kind}/${encodeURIComponent(id)}`); if (!same(kind, id) || !qpanel || d.question_id === qid) return;
      if (d.question_id) open(kind, id); else qpanel.closed();   // replaced by a new question: reopen on it
    } catch { /* keep as is */ }
  }
  return { open, close, recheck, get current() { return current; } };
}

// The tower name is text: sign texture, header and document title are all set from this one string.
export async function loadTowerName(apply, getJson = (u) => fetch(u, { cache: 'no-store' }).then((r) => r.json())) {
  try { const d = await getJson('api/tower'); if (d && typeof d.name === 'string' && d.name) apply(d.name); } catch { /* keep default */ }
}
