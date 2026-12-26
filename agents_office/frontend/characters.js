// Agent looks: the catalog (characters.json, shared with the server validator), the saved-look map and the look resolver.
// Pure data + fetch; the 3D builder is app.js makeChar, the box tables it dresses the rig with are wardrobe.js (no THREE, node-testable).
// Saved looks never travel in the activity feed: this map comes from api/appearance and is refreshed when the status frame's
// appearance_rev changes. No profile, or an unusable one, resolves to the default look (the hash-derived cast colours).

import { LEGACY, SLOT_IDS } from './wardrobe.js';

const CSRF = { 'X-Office-Request': '1', 'Content-Type': 'application/json' };

export const store = { catalog: null, rev: 0, profiles: new Map(), canEdit: false, loaded: false };
let inflight = null;

export async function loadCatalog(getJson = (u) => fetch(u).then((r) => r.json())) {
  if (store.catalog) return store.catalog;
  try { store.catalog = await getJson('characters.json'); } catch { store.catalog = null; }
  return store.catalog;
}

const hexOf = (cat, slot, id) => { const c = cat && cat.colors[slot] && cat.colors[slot].find((x) => x.id === id); return c ? c.hex : null; };
const slotOf = (cat, id) => (cat && cat.slots || []).find((s) => s.id === id);
const variantOk = (slot, id) => typeof id === 'string' && ((id === 'none' && slot.optional) || slot.variants.some((v) => v.id === id));

// Role from the agent slug (R2: computed here, never stored). Tokens split on - _ . : and the first role with a matching token wins;
// anything else is the catalog's default role, whose outfit is the v0.17 look.
export function roleOf(slug, cat = store.catalog) {
  if (!cat || !Array.isArray(cat.roles)) return null;
  const tokens = String(slug || '').toLowerCase().split(/[-_.:]+/).filter(Boolean);
  return cat.roles.find((r) => r.match.some((m) => tokens.includes(m))) || cat.roles.find((r) => r.id === cat.default_role) || null;
}

// What a slot shows for this profile. Order: the profile's own part, else (profile exists ? v0.17 look : role outfit) with the old
// glasses / cap accessories read as parts, else the v0.17 look.
function partsOf(cat, profile, role, accessories) {
  const out = {}, own = (profile && profile.parts) || {}, fromRole = (role && role.outfit.parts) || {};
  for (const id of SLOT_IDS) {
    const slot = slotOf(cat, id);
    if (!slot) { out[id] = LEGACY.parts[id]; continue; }
    if (variantOk(slot, own[id])) { out[id] = own[id]; continue; }
    if (profile) {
      const acc = Array.isArray(profile.accessories) ? profile.accessories : [];
      out[id] = id === 'glasses' && acc.includes('glasses') ? 'classic' : id === 'hat' && acc.includes('cap') ? 'cap' : slot.legacy;
    } else out[id] = variantOk(slot, fromRole[id]) ? fromRole[id] : slot.legacy;
  }
  return out;
}

// defaults: the cast entry {color, skin, hair, shades}. Unknown ids fall back per slot; an unknown base falls back whole.
// An absent profile (or an unusable one) is the role outfit for `slug`; with no catalog (broadcast) it is the v0.17 look.
export function resolveLook(defaults, profile, cat = store.catalog, slug = '') {
  const usable = !!(cat && profile && cat.bases.some((b) => b.id === profile.base));
  const role = cat ? roleOf(slug, cat) : null, src = usable ? profile : null;
  const colors = (src && src.colors) || {}, fromRole = (!src && role && role.outfit.colors) || {};
  const accessories = usable ? (Array.isArray(profile.accessories) ? profile.accessories : []).filter((a) => cat.accessories.some((x) => x.id === a)).slice(0, cat.max_accessories) : [];
  const parts = cat ? partsOf(cat, src, role, accessories) : { ...LEGACY.parts };
  const pal = {};
  for (const s of ['bottom', 'shoes', 'hat', 'glasses']) pal[s] = hexOf(cat, s, colors[s]) || hexOf(cat, s, fromRole[s]) || LEGACY.colors[s];
  const hair = hexOf(cat, 'hair', colors.hair);
  return {
    base: usable ? profile.base : 'classic',
    shirt: hexOf(cat, 'shirt', colors.shirt) || defaults.color,
    skin: hexOf(cat, 'skin', colors.skin) || defaults.skin,
    hair: hair || defaults.hair,
    hairExplicit: !!(hair && src.parts && src.parts.hair !== undefined),      // a bot keeps metal hair unless a colour was picked in the wardrobe
    shades: !!defaults.shades && parts.glasses === 'none',
    accessories: accessories.filter((a) => a !== 'glasses' && a !== 'cap'),
    parts, pal,
    tag: usable && typeof profile.tag === 'string' ? profile.tag.trim().slice(0, cat.tag_max) : '',
  };
}
export const lookSig = (look) => [look.base, look.shirt, look.skin, look.hair, look.hairExplicit ? 1 : 0, look.shades ? 1 : 0, look.accessories.join('+'),
  SLOT_IDS.map((s) => look.parts[s]).join('+'), ['bottom', 'shoes', 'hat', 'glasses'].map((s) => look.pal[s]).join('+')].join('|');
export const profileOf = (slug) => store.profiles.get(slug) || null;

// Refetch the saved-look map; the committed map only ever changes from a server response.
export async function fetchLooks(onChange, getJson = (u) => fetch(u, { cache: 'no-store' }).then((r) => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })) {
  if (inflight) return inflight;
  inflight = (async () => {
    try {
      const d = await getJson('api/appearance');
      store.rev = d.rev || 0; store.canEdit = !!d.can_edit; store.loaded = true;
      store.profiles = new Map(Object.entries(d.profiles || {}));
      onChange && onChange();
    } catch { /* keep what we have; the next status or snapshot retries */ }
    finally { inflight = null; }
  })();
  return inflight;
}
export function noteRev(rev, onChange) { if (typeof rev === 'number' && rev !== store.rev) return fetchLooks(onChange); }

async function send(method, slug, body, fetcher) {
  const r = await fetcher(`api/appearance/${encodeURIComponent(slug)}`, { method, headers: CSRF, body: body ? JSON.stringify(body) : undefined, cache: 'no-store' });
  if (!r.ok) throw new Error(r.status === 503 ? 'Could not check your access right now. Try again.' : r.status === 404 ? 'You can no longer edit looks in this workspace.' : r.status === 422 ? 'That look is not allowed.' : 'Could not save (HTTP ' + r.status + ').');
  return r.json();
}
export async function saveLook(slug, profile, onChange, fetcher = fetch) {
  const d = await send('PUT', slug, profile, fetcher);
  store.profiles.set(slug, d.profile); onChange && onChange(slug);
  // The response proves only this slug: the map revision advances from a complete refetch, never from the response.
  if (inflight) await inflight;
  await fetchLooks(onChange);
  return d.profile;
}
export async function resetLook(slug, onChange, fetcher = fetch) {
  const d = await send('DELETE', slug, null, fetcher);
  store.profiles.delete(slug); onChange && onChange(slug);
  if (inflight) await inflight;
  await fetchLooks(onChange);
}

// A draft is a profile in progress; this turns picker state into the profile the server validates. It always names all six parts and
// carries glasses / cap as parts, never as accessories, so a v0.17 row and the same look saved from here compare equal.
export function draftToProfile(d) {
  const colors = {}; for (const s of Object.keys(COLOR_SLOTS_ALL)) if (d.colors && d.colors[s]) colors[s] = d.colors[s];
  const parts = {}; for (const s of SLOT_IDS) parts[s] = (d.parts && d.parts[s]) || LEGACY.parts[s];
  return { base: d.base, colors, parts, accessories: (d.accessories || []).filter((a) => a !== 'glasses' && a !== 'cap'), tag: (d.tag || '').trim() };
}
const COLOR_SLOTS_ALL = { shirt: 1, skin: 1, hair: 1, bottom: 1, shoes: 1, hat: 1, glasses: 1 };

// The picker state an agent opens with: its saved profile read through the same rules as resolveLook, or (nothing saved) its role outfit.
export function draftFor(slug, profile, cat = store.catalog) {
  const role = roleOf(slug, cat), usable = !!(profile && cat.bases.some((b) => b.id === profile.base));
  const acc = usable && Array.isArray(profile.accessories) ? profile.accessories : [];
  const colors = {};
  const src = usable ? (profile.colors || {}) : (role && role.outfit.colors) || {};
  for (const s of Object.keys(COLOR_SLOTS_ALL)) if (hexOf(cat, s, src[s])) colors[s] = src[s];
  // a v0.17 bot row ignored its hair swatch (metal hair): opening it must not turn that stale swatch into a colour choice
  if (usable && profile.base === 'bot' && !(profile.parts && profile.parts.hair !== undefined)) delete colors.hair;
  // a v0.17 bot row never showed its saved hair swatch (metal hair); opening it must not turn that swatch into a pick
  if (usable && profile.base === 'bot' && !(profile.parts && profile.parts.hair !== undefined)) delete colors.hair;
  return { base: usable ? profile.base : 'classic', colors, parts: partsOf(cat, usable ? profile : null, role, acc),
    accessories: acc.filter((a) => a !== 'glasses' && a !== 'cap'), tag: usable && profile.tag ? profile.tag : '' };
}

// A random outfit for the draft: the six parts and their six colours. Never touches base, skin, tag or accessories.
export function randomOutfit(cat, rng = Math.random) {
  const pick = (a) => a[Math.min(a.length - 1, Math.floor(rng() * a.length))];
  const parts = {}, colors = {};
  for (const slot of cat.slots) {
    const ids = slot.variants.map((v) => v.id); if (slot.optional) ids.push('none');
    parts[slot.id] = pick(ids);
    colors[slot.color] = pick(cat.colors[slot.color]).id;
  }
  return { parts, colors };
}
