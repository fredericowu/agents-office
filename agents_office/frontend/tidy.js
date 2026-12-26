// Label tidying (card 4375bf3b-9510-81ef). Pure: no DOM, no three.js, no globals, so `node` can test it.
//
// Every agent used to draw a full name tag, so a stack of same-kind agents (a dozen errored Coders on one desk row, a roof full of
// waiters) painted overlapping tags, hourglasses and ERROR pills. `planLabels` decides, per frame and from screen positions only:
//   - the selected (followed) and the hovered agent always keep a full label;
//   - the nearest `maxFull` others keep one too, the rest fade to a small pin (more faded the farther they are);
//   - same-kind agents stacked within `cell` px collapse into ONE counted badge (the nearest leads, the others draw nothing);
//   - errored agents never get a tag each: they collapse into a compact "needs attention" mark (a red `!`, counted when stacked).
// Nobody is removed from the world: this only decides how an agent is *labelled*, never whether it exists.

export const DEFAULTS = { maxFull: 6, cell: 44, hoverR: 46, minOpacity: 0.28, fadeOver: 60 };

// The label kind: the display name with a trailing instance suffix removed ("Coder 3", "coder#7", "Coder-ab12" -> "coder").
export function kindOf(name) {
  return String(name || '').toLowerCase().replace(/[\s#:_-]*(?:[0-9]+|[0-9a-f]{4,})$/, '').trim() || String(name || '').toLowerCase();
}

// The agent under the pointer: the nearest item within `r` px, or null. `ptr` is { x, y } in the same screen space as the items.
export function hoveredId(items, ptr, r = DEFAULTS.hoverR) {
  if (!ptr) return null;
  let best = null, bd = r * r;
  for (const it of items) { const d = (it.x - ptr.x) ** 2 + (it.y - ptr.y) ** 2; if (d <= bd) { bd = d; best = it.id; } }
  return best;
}

// items: [{ id, kind, state, x, y, dist, selected }] (x, y = where the label's anchor is on screen; dist = camera distance).
// Returns Map id -> { mode: 'full' | 'pin' | 'group' | 'attn' | 'hidden', count, opacity }.
//   'group' / 'attn' carry the member count of the badge they lead; a 'hidden' item belongs to a badge some other id leads.
export function planLabels(items, ptr, opts = {}) {
  const o = { ...DEFAULTS, ...opts }, out = new Map();
  const hov = hoveredId(items, ptr, o.hoverR);
  const keep = (it) => it.selected || it.id === hov;   // never collapsed, always a full label
  const byNear = (p, q) => (p.dist - q.dist) || (p.id < q.id ? -1 : 1);
  const classes = new Map();   // same label class; errored agents of any kind are one class
  for (const it of items) {
    if (keep(it)) { out.set(it.id, { mode: 'full', count: 1, opacity: 1 }); continue; }
    const k = it.state === 'error' ? 'E' : `${kindOf(it.kind)}|${it.state}`;
    if (!classes.has(k)) classes.set(k, []);
    classes.get(k).push(it);
  }
  // Greedy clusters by real screen distance (no grid, so nothing splits at a cell edge): the nearest unassigned agent leads and takes
  // every unassigned one of its class within `cell` px of it.
  const buckets = [];
  for (const list of classes.values()) {
    list.sort(byNear);
    let left = list;
    while (left.length) {
      const lead = left[0], near = (it) => Math.hypot(it.x - lead.x, it.y - lead.y) <= o.cell;
      buckets.push(left.filter(near));   // the lead is within 0 px of itself, so it is first (list is nearest-first)
      left = left.filter((it) => !near(it));
    }
  }
  const leads = [];
  for (const list of buckets) {
    const lead = list[0], err = lead.state === 'error';
    if (err) out.set(lead.id, { mode: 'attn', count: list.length, opacity: 1 });
    else if (list.length > 1) out.set(lead.id, { mode: 'group', count: list.length, opacity: 1, lead: true });
    else { out.set(lead.id, { mode: 'full', count: 1, opacity: 1 }); }
    for (let i = 1; i < list.length; i++) out.set(list[i].id, { mode: 'hidden', count: 0, opacity: 0 });
    if (!err) leads.push(lead);
  }
  // Budget: the nearest `maxFull` plain leaders keep their tag (the pinned ones above already count against it); the rest fade by distance.
  let used = items.filter((it) => keep(it)).length;
  leads.sort(byNear);
  const nearest = leads.length ? leads[0].dist : 0;
  for (const it of leads) {
    const p = out.get(it.id);
    if (used < o.maxFull) { used++; continue; }   // groups spend budget too; they stay badges either way
    if (p.mode === 'full') p.mode = 'pin';
    p.opacity = Math.max(o.minOpacity, 1 - Math.max(0, it.dist - nearest) / (o.fadeOver * 2));
  }
  return out;
}

// How many agents sit in the needs-attention state, and the first N ids (nearest first), for the HUD chip. Pure for tests.
export function attention(items) {
  const bad = items.filter((it) => it.state === 'error').sort((p, q) => (p.dist - q.dist) || (p.id < q.id ? -1 : 1));
  return { n: bad.length, ids: bad.map((it) => it.id) };
}
