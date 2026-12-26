// The wardrobe: how every slot variant (hair, glasses, top, bottom, shoes, hat) turns into boxes on the character's joints.
// No THREE import: the builders only call the `blk`/`basic` hooks makeChar hands in, so this file runs under node with a stub
// (tests/js). Coordinates are joint-local and match the v0.17 rig. Rules (docs/the-aw-office.md, "Agent characters"):
//   R1  the "legacy" variant of each slot reproduces the v0.17 geometry box for box;
//   R3  every box is a child of the joint it covers: nothing parented to the torso (rig) reaches below the hip pivot (y 0.78),
//       so legs, skirts and shorts follow the leg joints when an agent sits or walks;
//   overlays sit >= 0.02 proud of what they cover (PR #7 was a z-fighting fix).

export const LEGACY = {
  parts: { hair: 'short', glasses: 'none', top: 'shirt', bottom: 'pants', shoes: 'sneakers', hat: 'none' },
  colors: { bottom: '#2b2d52', shoes: '#f8f8f8', hat: '#2d3a8c', glasses: '#111111' },
};
export const METAL = { skin: '#9fb0c0', hair: '#56606b' };
export const HIP_Y = 0.78;
export const SLOT_IDS = ['hair', 'glasses', 'top', 'bottom', 'shoes', 'hat'];

export function shade(hex, f) {
  const n = parseInt(String(hex).slice(1), 16);
  const ch = (v) => Math.max(0, Math.min(255, Math.round(v * f))).toString(16).padStart(2, '0');
  return '#' + ch((n >> 16) & 255) + ch((n >> 8) & 255) + ch(n & 255);
}

const LENS = '#7fd4ff';
const DARK = '#2b2b33';

// ---- tops: torso (rig) and both sleeves (arm joints)
const TOPS = {
  shirt(k, look, skin) {                                   // legacy: open-collar shirt, long sleeves
    k.blk(0.9, 0.85, 0.5, k.shirtM, 0, 0.78, 0, k.rig, true);
    k.blk(0.25, 0.6, 0.04, '#ffffff', -0.2, 0.95, 0.26, k.rig);
    for (const a of [k.armL, k.armR]) { k.blk(0.32, 0.8, 0.36, k.shirtM, 0, -0.78, 0, a, true); k.blk(0.3, 0.2, 0.32, skin, 0, -0.98, 0, a); }
  },
  tee(k, look, skin) {                                     // short sleeves, bare forearms, a small neckline
    k.blk(0.9, 0.85, 0.5, k.shirtM, 0, 0.78, 0, k.rig, true);
    k.blk(0.24, 0.14, 0.04, skin, 0, 1.47, 0.26, k.rig);
    for (const a of [k.armL, k.armR]) { k.blk(0.32, 0.32, 0.36, k.shirtM, 0, -0.3, 0, a, true); k.blk(0.3, 0.48, 0.32, skin, 0, -0.78, 0, a, true); k.blk(0.3, 0.2, 0.32, skin, 0, -0.98, 0, a); }
  },
  hoodie(k, look, skin) {                                  // a touch roomier, pocket, hood behind the neck (not with long hair)
    k.blk(0.94, 0.85, 0.54, k.shirtM, 0, 0.78, 0, k.rig, true);
    k.blk(0.5, 0.2, 0.04, shade(look.shirt, 0.82), 0, 0.9, 0.29, k.rig);
    if (look.parts.hair !== 'long') k.blk(0.6, 0.3, 0.2, shade(look.shirt, 0.88), 0, 1.4, -0.3, k.rig);
    for (const a of [k.armL, k.armR]) { k.blk(0.35, 0.8, 0.39, k.shirtM, 0, -0.78, 0, a, true); k.blk(0.3, 0.2, 0.32, skin, 0, -0.98, 0, a); }
  },
};

// ---- bottoms: one garment per leg joint; skirt and shorts split the leg into garment (upper) and skin (lower) parts
const BOTTOMS = {
  pants(k, look, skin, c) { for (const p of [k.legL, k.legR]) k.blk(0.38, 0.78, 0.4, c, 0, -0.78, 0, p, true); },
  shorts(k, look, skin, c) {
    for (const p of [k.legL, k.legR]) { k.blk(0.4, 0.4, 0.42, c, 0, -0.4, 0, p, true); k.blk(0.34, 0.4, 0.36, skin, 0, -0.78, 0, p, true); }
  },
  skirt(k, look, skin, c) {
    for (const p of [k.legL, k.legR]) { k.blk(0.44, 0.36, 0.46, c, 0, -0.36, 0, p, true); k.blk(0.34, 0.44, 0.36, skin, 0, -0.78, 0, p, true); }
    const w = look.parts.top === 'hoodie' ? 0.98 : 0.94;   // hem band on the torso, above the hip pivot, proud of whatever top it overlaps
    k.blk(w, 0.2, w === 0.98 ? 0.58 : 0.54, c, 0, HIP_Y, 0, k.rig, true);
  },
};

const SHOES = {
  sneakers(k, c) { for (const p of [k.legL, k.legR]) k.blk(0.4, 0.16, 0.5, c, 0, -0.8, 0.05, p); },
  boots(k, c) { for (const p of [k.legL, k.legR]) k.blk(0.42, 0.36, 0.52, c, 0, -0.8, 0.04, p); },
  loafers(k, c) { for (const p of [k.legL, k.legR]) k.blk(0.4, 0.11, 0.54, c, 0, -0.8, 0.07, p); },
};

// ---- hair: `fall` boxes always show; `crown` boxes (above the hat line, y 0.68) are hidden while a hat is worn
const HAIR = {
  short(k, c, look) { k.blk(0.7, 0.2, 0.68, c, 0, 0.55, -0.01, k.head); k.blk(0.72, 0.45, 0.14, c, 0, 0.2, -0.3, k.head); return []; },
  long(k, c, look) {
    k.blk(0.7, 0.2, 0.68, c, 0, 0.55, -0.01, k.head); k.blk(0.72, 0.95, 0.14, c, 0, -0.4, -0.33, k.head);
    if (look.base !== 'bot') for (const s of [-1, 1]) k.blk(0.08, 0.62, 0.46, c, s * 0.37, 0, -0.06, k.head);   // the bot's ear bolts sit there
    return [];
  },
  bun(k, c, look) {
    k.blk(0.7, 0.2, 0.68, c, 0, 0.55, -0.01, k.head); k.blk(0.72, 0.45, 0.14, c, 0, 0.2, -0.3, k.head);
    return [k.blk(0.28, 0.28, 0.28, c, 0, 0.75, -0.24, k.head)];
  },
};

const GLASSES = {
  classic(k, c) {                                           // legacy geometry
    k.blk(0.62, 0.05, 0.05, c, 0, 0.36, 0.33, k.head); k.blk(0.22, 0.15, 0.04, LENS, -0.15, 0.29, 0.34, k.head); k.blk(0.22, 0.15, 0.04, LENS, 0.15, 0.29, 0.34, k.head);
  },
  round(k, c) {
    for (const s of [-1, 1]) { k.blk(0.24, 0.24, 0.04, c, s * 0.15, 0.24, 0.335, k.head); k.blk(0.18, 0.14, 0.05, LENS, s * 0.15, 0.28, 0.345, k.head); k.blk(0.04, 0.04, 0.3, c, s * 0.35, 0.34, 0.18, k.head); }
    k.blk(0.1, 0.04, 0.05, c, 0, 0.36, 0.335, k.head);
  },
  shades(k, c) {
    k.blk(0.68, 0.18, 0.06, c, 0, 0.3, 0.335, k.head);
    for (const s of [-1, 1]) k.blk(0.04, 0.04, 0.3, c, s * 0.35, 0.36, 0.18, k.head);
  },
};

// returns the boxes that belong to the hat (hidden with it while the error sirens show)
const HATS = {
  cap(k, c) { return [k.blk(0.78, 0.18, 0.76, c, 0, 0.68, -0.02, k.head), k.blk(0.6, 0.04, 0.3, c, 0, 0.66, 0.42, k.head)]; },   // legacy geometry
  beanie(k, c, look) {
    const out = [k.blk(0.76, 0.28, 0.74, c, 0, 0.6, -0.02, k.head), k.blk(0.8, 0.1, 0.78, shade(c, 0.8), 0, 0.58, -0.02, k.head)];
    if (!(look.accessories || []).includes('antenna')) out.push(k.blk(0.16, 0.16, 0.16, shade(c, 1.2), 0, 0.88, -0.02, k.head));
    return out;
  },
};

// The paper bag worn by a session that waits on a human: a kraft box over the head, a darker folded top, two dark eye holes. Every box is a child
// of the head joint and hidden here; the scene shows them. It reaches past the long hair's side panels (x .41) and back fall (z -.40), and a
// bun stands under its top, so no base or hair pokes through; a bot's ear bolts (x .32..0.52) stay outside as ears. The caller hides hat and crown.
function paperBag(k, bun) {
  const top = bun ? 1.12 : 0.84, out = [
    k.blk(0.92, top + 0.1, 0.86, '#b98a52', 0, -0.1, -0.01, k.head, true),
    k.blk(0.94, 0.07, 0.88, '#9c6f3c', 0, top - 0.04, -0.01, k.head),
    k.blk(0.12, 0.14, 0.04, '#1a1008', -0.16, 0.26, 0.435, k.head), k.blk(0.12, 0.14, 0.04, '#1a1008', 0.16, 0.26, 0.435, k.head),
  ];
  for (const b of out) b.visible = false;
  return out;
}

// Builds the whole dressed body on the joints. look: {base, shirt, skin, hair, hairExplicit, shades, accessories, parts, pal}.
// k: {blk, basic, shirtM, rig, head, armL, armR, legL, legR, hat, crown, bag}. `hat`, `crown` and `bag` are arrays this fills; `bag` is optional
// (a caller without it gets the same boxes as before).
export function dressChar(look, k) {
  const parts = { ...LEGACY.parts, ...(look.parts || {}) }, pal = { ...LEGACY.colors, ...(look.pal || {}) };
  look = { ...look, parts };
  const bot = look.base === 'bot', acc = look.accessories || [];
  const skin = bot ? METAL.skin : look.skin, hairC = bot && !look.hairExplicit ? METAL.hair : look.hair;
  const hatOn = parts.hat !== 'none', longHair = parts.hair === 'long';
  // legs, shoes
  (BOTTOMS[parts.bottom] || BOTTOMS.pants)(k, look, skin, pal.bottom);
  (SHOES[parts.shoes] || SHOES.sneakers)(k, pal.shoes);
  // torso, arms
  (TOPS[parts.top] || TOPS.shirt)(k, look, skin);
  // head
  k.blk(0.66, 0.62, 0.62, skin, 0, 0, 0, k.head, true);
  if (parts.hair !== 'none' && HAIR[parts.hair]) {
    for (const b of HAIR[parts.hair](k, hairC, look)) { if (hatOn) { b.visible = false; k.crown.push(b); } }
  }
  if (bot) {
    const eye = k.basic('#40e0ff');
    k.blk(0.14, 0.14, 0.04, eye, -0.14, 0.32, 0.31, k.head); k.blk(0.14, 0.14, 0.04, eye, 0.14, 0.32, 0.31, k.head);
    k.blk(0.2, 0.16, 0.2, '#56606b', -0.42, 0.2, 0, k.head); k.blk(0.2, 0.16, 0.2, '#56606b', 0.42, 0.2, 0, k.head);   // ear bolts
    k.blk(0.28, 0.04, 0.04, '#222a33', 0, 0.14, 0.31, k.head);
  } else {
    if (look.shades) k.blk(0.56, 0.13, 0.05, '#111111', 0, 0.33, 0.32, k.head);
    else { k.blk(0.1, 0.13, 0.04, '#111', -0.14, 0.32, 0.31, k.head); k.blk(0.1, 0.13, 0.04, '#111', 0.14, 0.32, 0.31, k.head); }
    k.blk(0.24, 0.05, 0.04, '#5a2a2a', 0, 0.14, 0.31, k.head);
  }
  if (parts.glasses !== 'none' && GLASSES[parts.glasses]) GLASSES[parts.glasses](k, pal.glasses);
  const beanie = parts.hat === 'beanie';
  if (acc.includes('headset')) {
    if (!beanie) k.hat.push(k.blk(0.76, 0.06, 0.12, DARK, 0, 0.73, -0.02, k.head));
    const x = bot ? 0.5 : longHair ? 0.47 : 0.4;                      // clear of the long hair's side panels and of a bot's ear bolts (x .32..0.52)
    k.blk(0.1, 0.28, 0.22, DARK, -x, 0.15, 0, k.head); k.blk(0.1, 0.28, 0.22, DARK, x, 0.15, 0, k.head); k.blk(0.05, 0.05, 0.3, DARK, -x, 0.12, 0.2, k.head);
  }
  if (hatOn && HATS[parts.hat]) k.hat.push(...HATS[parts.hat](k, pal.hat, look));
  if (acc.includes('antenna')) {
    const y = beanie ? 0.88 : 0.74;
    k.hat.push(k.blk(0.05, 0.32, 0.05, '#aaaaaa', 0, y, 0, k.head), k.blk(0.13, 0.13, 0.13, k.basic('#ff3b5c'), 0, y + 0.3, 0, k.head));
  }
  if (acc.includes('tie')) k.blk(0.12, 0.5, 0.04, '#d93a3a', 0, 1.0, parts.top === 'hoodie' ? 0.32 : 0.27, k.rig);
  if (k.bag) k.bag.push(...paperBag(k, parts.hair === 'bun'));
  if (acc.includes('backpack')) k.blk(0.6, 0.7, 0.22, '#5a4632', 0, 0.9, parts.top === 'hoodie' || longHair ? -0.5 : -0.36, k.rig);
}
