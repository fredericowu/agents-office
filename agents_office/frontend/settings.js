// Settings > The AW Office: mounts the access panel. Same-origin calls to this app's own routes; the headers are the write
// edge's (X-Office-Request + JSON), nothing else is sent, and nothing is logged or stored.
import { createAccessPanel } from './access_panel.js';

async function api(method, path, body) {
  try {
    const r = await fetch(path, {
      method, cache: 'no-store', credentials: 'same-origin',
      headers: { 'X-Office-Request': '1', ...(body ? { 'Content-Type': 'application/json' } : {}) },
      ...(body ? { body: JSON.stringify(body) } : {}),
    });
    let b = null;
    try { b = await r.json(); } catch (e) { b = null; }
    return { status: r.status, body: b };
  } catch (e) { return { status: 0, body: null }; }
}

const panel = createAccessPanel({ doc: document, api, copy: (t) => navigator.clipboard.writeText(t) });
document.getElementById('app').append(panel.node);
panel.draw();
panel.load();

// Tenant world: which of the two levels of right this login holds (the tenant owner's own login, or the owner or admin of a workspace).
api('GET', '/api/me').then(({ body }) => {
  const r = body && body.rights;
  if (!r) return;
  const line = document.createElement('p');
  line.textContent = r.level === 'tenant' ? 'You hold the tenant right: you arrange the whole world and moderate players.'
    : r.level === 'area' ? 'You hold the area right: you edit the area of ' + r.areas.join(', ') + ' only.' : 'You can look, not change.';
  document.getElementById('app').prepend(line);
});
