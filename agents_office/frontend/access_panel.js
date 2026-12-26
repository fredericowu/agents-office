// Settings > The AW Office: roles, the buildings each role may see, and the tokens bound to them.
//
// Only a client of the server's routes (api/access*): every rule is enforced there, this page decides nothing. DOM is built with
// createElement + textContent (never innerHTML). A minted token exists in exactly one place, the `reveal` object, from the mint
// response until the user closes the box; it is never written to storage, the console, the URL or the page state of the lists.

export const DAY = 86400;
export const EXPIRING_DAYS = 14;
export const EXPIRY_CHOICES = [['30', '30 days'], ['90', '90 days (default)'], ['180', '180 days'], ['365', '1 year'], ['never', 'Never expires']];
export const VAULT_LINE = 'Store it now in the vault under the stream\'s page key secret (OBS Studio settings panel or Secrets), then run obs_stream_sync_secrets <stream>. It is shown once and cannot be read again.';

// Seconds-epoch (core's float) or ISO text -> epoch seconds or null.
function secs(v) {
  if (typeof v === 'number' && isFinite(v)) return v;
  const t = typeof v === 'string' ? Date.parse(v) : NaN;
  return isNaN(t) ? null : t / 1000;
}

// 'never' | 'expired' | 'soon' | 'ok', plus a short phrase.
export function expiryOf(expiresAt, nowS) {
  const e = secs(expiresAt);
  if (e === null) return { state: 'never', text: 'never expires' };
  const days = Math.floor((e - nowS) / DAY);
  if (e <= nowS) return { state: 'expired', text: 'expired' };
  if (days <= EXPIRING_DAYS) return { state: 'soon', text: days <= 0 ? 'expires today' : `expires in ${days} day${days === 1 ? '' : 's'}` };
  return { state: 'ok', text: 'expires ' + new Date(e * 1000).toISOString().slice(0, 10) };
}

export function lastUse(lastUsedAt, nowS) {
  const l = secs(lastUsedAt);
  if (l === null) return 'never used';
  const d = Math.max(0, nowS - l);
  if (d < 90) return 'used just now';
  if (d < 5400) return `used ${Math.round(d / 60)} min ago`;
  if (d < 2 * DAY) return `used ${Math.round(d / 3600)} h ago`;
  return `used ${Math.round(d / DAY)} days ago`;
}

export function slug(text) {
  return String(text || '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 32);
}

const ERRORS = {
  conflict: 'The access settings changed somewhere else. They were reloaded and your change was not applied: check and try again.',
  in_use: 'Some tokens still use this role. Move or revoke them first.',
  revoked: 'This key was revoked in the Office and cannot be bound again.',
  not_found: 'That no longer exists.',
  limit: 'A limit was reached (roles, buildings or tokens).',
  invalid: 'That value is not accepted.',
  unavailable: 'The access store is not available right now. Try again in a moment.',
  core_refused: 'Core refused the request: your account may not manage API keys.',
  core_unavailable: 'Core could not be reached.',
  scope_rules_differ: 'A core scope named "office-view" exists with different rules, so no key can be minted on it. Fix or rename that scope first.',
  no_such_key: 'That key is gone or already revoked at core.',
};

export function createAccessPanel({ doc, api, now = () => Date.now() / 1000, copy = null }) {
  const st = { rev: 0, def: { buildings: [] }, roles: {}, tokens: {}, buildings: null, keys: null, keysError: '', mode: 'loading', note: '', noteKind: '' };
  let reveal = null;            // { token, name, role }: the only holder of a token
  const draft = Object.create(null);   // role id (the built-in default is '#default', never a valid role id) -> { name, all, picked:Set } edits not yet saved
  const own = (o, k) => Object.prototype.hasOwnProperty.call(o, k);
  const root = doc.createElement('div');
  root.className = 'ap';

  const h = (tag, props, ...kids) => {
    const el = doc.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) { if (v !== undefined && v !== null && v !== false) el[k] = v; }
    for (const k of kids.flat()) el.append(typeof k === 'string' ? Object.assign(doc.createElement('span'), { textContent: k }) : k);
    return el;
  };
  const on = (el, ev, fn) => { el.addEventListener(ev, fn); return el; };
  const say = (text, kind = 'info') => { st.note = text; st.noteKind = kind; };
  const errText = (r) => (r.status === 0 ? 'The server could not be reached. Nothing was changed that you can rely on: reload and check.' : ERRORS[r.body && r.body.error] || `Request failed (${r.status}).`);
  const failed = (r) => r.status < 200 || r.status >= 300;

  async function loadAll() {
    const a = await api('GET', 'api/access');
    if (a.status === 404) { st.mode = 'readonly'; draw(); return; }
    if (a.status !== 200) { st.mode = 'error'; say(errText(a), 'err'); draw(); return; }
    st.mode = 'manage'; st.rev = a.body.rev; st.def = a.body.default; st.roles = a.body.roles; st.tokens = a.body.tokens;
    if (a.body.valid === false) say('The stored access document is not valid, so scoped keys currently see nothing. Saving a role or the default rewrites it.', 'err');
    const [s, k] = await Promise.all([api('GET', 'api/world/structure'), api('GET', 'api/access/keys')]);
    st.buildings = s.status === 200 && Array.isArray(s.body.buildings) ? s.body.buildings.map((b) => ({ id: b.id, name: b.name || b.id })) : null;
    st.keys = k.status === 200 ? k.body.keys : null;
    st.keysError = k.status === 200 ? '' : errText(k);
    draw();
  }

  // One write: always sends expected_rev; on 409 the whole document is reloaded and the user told.
  async function write(method, path, body, okNote) {
    const r = await api(method, path, body === null ? null : { ...body, expected_rev: st.rev });
    if (r.status === 409 && r.body && r.body.error === 'conflict') { for (const k of Object.keys(draft)) delete draft[k]; await loadAll(); say(ERRORS.conflict, 'err'); draw(); return r; }
    if (failed(r)) { say(errText(r), 'err'); draw(); return r; }
    say(okNote || 'Saved.', 'ok');
    await loadAll();
    return r;
  }

  // ------------------------------------------------------------ roles
  const known = () => new Set((st.buildings || []).map((b) => b.id));
  function draftOf(rid, src) {
    if (!draft[rid]) draft[rid] = { name: src.name, all: src.buildings === 'all', picked: new Set(src.buildings === 'all' ? [] : src.buildings) };
    return draft[rid];
  }
  function checklist(rid, src) {
    const d = draftOf(rid, src), box = h('div', { className: 'checks' });
    const all = h('input', { type: 'checkbox', checked: d.all });
    on(all, 'change', () => { d.all = all.checked; draw(); });
    box.append(h('label', { className: 'all' }, all, 'All buildings, including future ones'));
    if (!d.all) {
      const have = known();
      for (const b of st.buildings || []) {
        const c = h('input', { type: 'checkbox', checked: d.picked.has(b.id) });
        on(c, 'change', () => { if (c.checked) d.picked.add(b.id); else d.picked.delete(b.id); });
        box.append(h('label', {}, c, `${b.name} `, h('code', {}, b.id)));
      }
      for (const id of [...d.picked].filter((x) => !have.has(x))) {   // held by the role, gone from the world
        const c = h('input', { type: 'checkbox', checked: true });
        on(c, 'change', () => { if (c.checked) d.picked.add(id); else d.picked.delete(id); });
        box.append(h('label', { className: 'missing' }, c, h('code', {}, id), ' missing from the world: untick to remove'));
      }
      if (st.buildings === null) box.append(h('p', { className: 'muted' }, 'The list of buildings could not be read; only the ids already held are shown.'));
    }
    return box;
  }
  const valueOf = (d) => (d.all ? 'all' : [...d.picked].sort());
  function usedBy(rid) { return Object.values(st.tokens).filter((t) => t.role === rid && !t.revoked).map((t) => t.name); }

  function roleCard(rid, role, isDefault) {
    const d = draftOf(rid, isDefault ? { name: 'Default', buildings: st.def.buildings } : role);
    const card = h('div', { className: 'card' + (isDefault ? ' default' : '') });
    const name = h('input', { type: 'text', value: d.name, maxLength: 40, disabled: isDefault });
    on(name, 'input', () => { d.name = name.value; });
    card.append(h('div', { className: 'row' }, h('b', {}, isDefault ? 'Default role' : role.name || rid), ' ', h('code', {}, isDefault ? 'default' : rid)));
    if (isDefault) card.append(h('p', { className: 'muted' }, 'Applies to keys that have no role. Empty means they see nothing.'));
    else card.append(h('label', {}, 'Name ', name));
    card.append(checklist(rid, isDefault ? { buildings: st.def.buildings } : role));
    const save = on(h('button', {}, 'Save'), 'click', async () => {
      const body = isDefault ? { buildings: valueOf(d) } : { name: d.name.trim() || rid, buildings: valueOf(d) };
      delete draft[rid];
      await write('PUT', isDefault ? 'api/access/default' : `api/access/roles/${encodeURIComponent(rid)}`, body, 'Saved.');
    });
    card.append(save);
    if (!isDefault) {
      const users = usedBy(rid);
      const del = on(h('button', { className: 'danger', disabled: users.length > 0 }, 'Delete'), 'click', async () => {
        delete draft[rid];
        await write('DELETE', `api/access/roles/${encodeURIComponent(rid)}?expected_rev=${st.rev}`, null, 'Role deleted.');
      });
      card.append(del);
      if (users.length) card.append(h('p', { className: 'muted' }, 'Cannot delete: used by ' + users.join(', ') + '.'));
    }
    return card;
  }

  function newRole() {
    const name = h('input', { type: 'text', placeholder: 'Role name, e.g. Public stream', maxLength: 40 });
    const id = h('input', { type: 'text', placeholder: 'id (a-z, 0-9, -)', maxLength: 32 });
    on(name, 'input', () => { if (!id.touched) id.value = slug(name.value); });
    on(id, 'input', () => { id.touched = true; });
    const add = on(h('button', {}, 'Create role'), 'click', async () => {
      const rid = id.value.trim();
      if (!/^[a-z0-9][a-z0-9_-]{0,31}$/.test(rid)) { say('The role id uses a-z, 0-9, - or _ and starts with a letter or digit.', 'err'); draw(); return; }
      if (own(st.roles, rid)) { say('That role id exists already.', 'err'); draw(); return; }
      await write('PUT', `api/access/roles/${encodeURIComponent(rid)}`, { name: name.value.trim() || rid, buildings: [] }, 'Role created with no buildings: tick the ones it may see.');
    });
    return h('div', { className: 'row new' }, name, id, add);
  }

  // ------------------------------------------------------------ tokens
  const roleOptions = (sel, withBlank) => {
    if (withBlank) sel.append(Object.assign(doc.createElement('option'), { value: '', textContent: 'choose a role' }));
    for (const [rid, r] of Object.entries(st.roles)) sel.append(Object.assign(doc.createElement('option'), { value: rid, textContent: r.name || rid }));
    return sel;
  };

  function keyRow(k) {
    const exp = expiryOf(k.expires_at, now());
    const row = h('div', { className: 'card key' });
    row.append(h('div', { className: 'row' }, h('b', {}, k.name || k.id), ' ', h('code', {}, k.scope_name || ''), ' ',
      h('span', { className: 'exp ' + exp.state }, exp.text), ' ', h('span', { className: 'muted' }, lastUse(k.last_used_at, now()))));
    if (k.role && own(st.roles, k.role)) row.append(h('div', { className: 'row' }, 'Role ', h('b', {}, st.roles[k.role].name || k.role)));
    else if (k.revoked_here) row.append(h('div', { className: 'flag' }, 'Revoked in the Office: sees nothing. Revoke it at core too if it is still listed.'));
    else {
      const sel = roleOptions(h('select', {}), true);
      const adopt = on(h('button', {}, 'Give role'), 'click', async () => {
        if (!sel.value) { say('Choose a role for this key first.', 'err'); draw(); return; }
        await write('PUT', `api/access/tokens/${encodeURIComponent(k.id)}`, { role: sel.value, name: k.name }, 'Key bound to the role.');
      });
      const d = st.def.buildings, empty = Array.isArray(d) && !d.length;
      row.append(h('div', { className: 'flag' }, empty ? 'No role: sees nothing' : 'No role: gets the default role\'s buildings'), h('div', { className: 'row' }, sel, adopt));
    }
    let armed = false;
    const rev = on(h('button', { className: 'danger' }, 'Revoke'), 'click', async () => {
      if (!armed) { armed = true; rev.textContent = 'Click again to revoke'; return; }
      await write('DELETE', `api/access/tokens/${encodeURIComponent(k.id)}`, null, 'Key revoked.');
    });
    row.append(rev);
    return row;
  }

  function mintForm() {
    const name = h('input', { type: 'text', placeholder: 'Key name, e.g. YouTube page', maxLength: 60 });
    const role = roleOptions(h('select', {}), true);
    const exp = h('select', {});
    for (const [v, t] of EXPIRY_CHOICES) exp.append(Object.assign(doc.createElement('option'), { value: v, textContent: t, selected: v === '90' }));
    exp.value = '90';
    const go = on(h('button', {}, 'Mint key'), 'click', async () => {
      if (!role.value || !name.value.trim()) { say('Pick a role and name the key.', 'err'); draw(); return; }
      const body = { role: role.value, name: name.value.trim() };
      if (exp.value !== 'never') body.expires_in_seconds = Number(exp.value) * DAY;
      const r = await api('POST', 'api/access/tokens', { ...body, expected_rev: st.rev });
      if (r.status === 409 && r.body && r.body.error === 'conflict') { for (const k of Object.keys(draft)) delete draft[k]; await loadAll(); say(ERRORS.conflict, 'err'); draw(); return; }
      if (failed(r) || !r.body || typeof r.body.token !== 'string') { say(errText(r), 'err'); draw(); return; }
      reveal = { token: r.body.token, name: r.body.name, role: r.body.role };
      r.body.token = '';
      say('', 'info');
      await loadAll();
    });
    return h('div', { className: 'card mint' }, h('b', {}, 'Mint a key'),
      h('div', { className: 'row' }, name, role, exp, go),
      h('p', { className: 'muted' }, 'The key can only read the Office. The token is shown once, right after minting.'));
  }

  function revealBox() {
    const inp = h('input', { type: 'text', readOnly: true, value: reveal.token, className: 'token' });
    const done = on(h('button', {}, 'I stored it: close'), 'click', () => { reveal = null; draw(); });
    const cp = on(h('button', {}, 'Copy'), 'click', async () => {
      try { if (copy) await copy(reveal.token); else inp.select && inp.select(); cp.textContent = 'Copied'; } catch (e) { cp.textContent = 'Select and copy by hand'; }
    });
    return h('div', { className: 'card reveal' }, h('b', {}, `Token for "${reveal.name}" (role ${reveal.role}). It is shown only now.`),
      h('div', { className: 'row' }, inp, cp), h('p', {}, VAULT_LINE), done);
  }

  // ------------------------------------------------------------ page
  function draw() {
    const kids = [h('h1', {}, 'The AW Office: access')];
    if (st.mode === 'loading') kids.push(h('p', { className: 'muted' }, 'Loading...'));
    else if (st.mode === 'readonly') kids.push(h('p', { className: 'notice' }, 'Only workspace owners and admins can see or change who may view the office.'));
    else if (st.mode === 'error') kids.push(h('p', { className: 'err' }, st.note));
    else {
      if (st.note) kids.push(h('p', { className: 'note ' + st.noteKind, role: 'status' }, st.note));
      if (reveal) kids.push(revealBox());
      kids.push(h('p', { className: 'muted' }, 'Two gates: the viewer must be signed in to this workspace, then needs a role below that lists the buildings it may see. Visibility is enforced by the server.'));
      kids.push(h('h2', {}, 'Roles and the buildings they see'), roleCard('#default', null, true));
      for (const [rid, r] of Object.entries(st.roles)) kids.push(roleCard(rid, r, false));
      kids.push(newRole());
      kids.push(h('h2', {}, 'Tokens'));
      if (st.keys === null) kids.push(h('p', { className: 'err' }, st.keysError || 'Keys could not be listed.'));
      else if (!st.keys.length) kids.push(h('p', { className: 'muted' }, 'No keys can reach the office yet.'));
      else for (const k of st.keys) kids.push(keyRow(k));
      kids.push(Object.keys(st.roles).length ? mintForm() : h('p', { className: 'muted' }, 'Create a role to mint keys for it.'));
    }
    root.replaceChildren(...kids);
  }

  return { node: root, load: loadAll, draw, state: st, get revealing() { return reveal !== null; } };
}
