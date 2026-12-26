// The world file, as the browser needs it. Pure: no DOM, no three.js, so `node` can test it.
//
// * `makeStack`: the vertical stack from a list of floor heights (continuous for a fractional floor index, and inverted).
// * `expandObject`: the browser twin of `shapes.expand_object` (the Python side). tests/test_layout_expand.py runs both over
//   one fixture file and requires the same primitives and the same bounding boxes.
// * `buildModel`: one building of a structure response -> floors with their expanded objects, seats, spots and huddles.
//
// Conventions (three.js; see shapes.py): floor-local axes +x east, +y up, +z the open front, origin the floor centre, y = 0 the slab.
// A part's `at` is the centre of its base; it turns about its own bounding-box centre (at + h/2), Euler order XYZ, degrees. An
// object's `scale` multiplies every `at` and `size`, its `rot` turns the whole object about the vertical axis through its origin.
// `wedge`: a box w x h x d whose top slopes from full height at the back (-z) down to the slab at the front (+z).
// `text`: a flat plane [w, h] standing at `at`, facing +z.

const rad = (d) => (d * Math.PI) / 180;

export function resolveColor(color, props, params) {
  if (typeof color === 'string' && color.startsWith('$')) {
    const n = color.slice(1);
    if (props && n in props) return props[n];
    return (params && params[n]) || '#000000';
  }
  return color;
}

// One object -> its primitives in floor-local coordinates, in the order the file lists them. Same fields as shapes.expand_object.
export function expandObject(obj, type) {
  const inline = 'shape' in obj;
  const parts = inline ? obj.shape : (type && type.parts) || [];
  const params = inline ? null : type && type.params;
  const props = inline ? null : obj.props;
  const s = Number(obj.scale ?? 1), yaw = Number(obj.rot ?? 0), oy = rad(yaw), c = Math.cos(oy), sn = Math.sin(oy);
  const ox = Number(obj.x), oyy = Number(obj.y ?? 0), oz = Number(obj.z);
  return parts.map((part) => {
    const [ax, ay, az] = part.at.map((v) => Number(v) * s);
    return {
      p: part.p,
      at: [ox + ax * c + az * sn, oyy + ay, oz - ax * sn + az * c],
      size: part.size.map((v) => Number(v) * s),
      rot: (part.rot || [0, 0, 0]).map(Number),
      yaw,
      color: resolveColor(part.color, props, params),
      glow: Number(part.glow ?? 0),
      opacity: Number(part.opacity ?? 1),
      fx: part.fx ?? null,
      text: part.text ?? null,
    };
  });
}

function rotMatrix(rx, ry, rz) {
  const [ax, ay, az] = [rad(rx), rad(ry), rad(rz)];
  const cx = Math.cos(ax), sx = Math.sin(ax), cy = Math.cos(ay), sy = Math.sin(ay), cz = Math.cos(az), sz = Math.sin(az);
  return [
    [cy * cz, -cy * sz, sy],
    [cx * sz + sx * sy * cz, cx * cz - sx * sy * sz, -sx * cy],
    [sx * sz - cx * sy * cz, sx * cz + cx * sy * sz, cx * cy],
  ];
}

// Axis-aligned bounds [min, max] of one expanded primitive, rotation included.
export function partBBox(prim) {
  const [w, h] = prim.size, d = prim.p === 'text' ? 0 : prim.size[2];
  const cx = prim.at[0], cy = prim.at[1] + h / 2, cz = prim.at[2];
  const m = rotMatrix(...prim.rot), yaw = rad(prim.yaw), cyw = Math.cos(yaw), syw = Math.sin(yaw);
  const lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
  for (const sx of [-0.5, 0.5]) for (const sy of [-0.5, 0.5]) for (const sz of [-0.5, 0.5]) {
    const v = [sx * w, sy * h, sz * d];
    let vx = m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2];
    const vy = m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2];
    let vz = m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2];
    [vx, vz] = [vx * cyw + vz * syw, -vx * syw + vz * cyw];
    const p = [cx + vx, cy + vy, cz + vz];
    for (let i = 0; i < 3; i++) { lo[i] = Math.min(lo[i], p[i]); hi[i] = Math.max(hi[i], p[i]); }
  }
  return [lo, hi];
}

export function objectBBox(prims) {
  if (!prims.length) return null;
  const lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
  for (const p of prims) { const [a, b] = partBBox(p); for (let i = 0; i < 3; i++) { lo[i] = Math.min(lo[i], a[i]); hi[i] = Math.max(hi[i], b[i]); } }
  return [lo, hi];
}

// A floor's own height. The roof has none (it sits on the stack): the same rule as preview.floor_height.
export function floorHeight(floor, defaults) {
  return floor.kind === 'roof' ? 0 : Number(floor.height ?? (defaults && defaults.floor_height) ?? 6.4);
}

// The stack. `heights[k]` is the slab-to-slab height of floor k; the floor at index `ground` stands at y = 0 (today: the lobby).
// The sign band sits between the last two floors and is added to the last floor's base. Continuous in a fractional index
// (a lift between floors stays on the line); lvlOfY is its inverse. With equal heights this is exactly today's numbers.
export function makeStack(heights, ground, band) {
  const n = heights.length, top = n - 1;
  const ys = new Array(n);
  ys[ground] = 0;
  for (let k = ground + 1; k < n; k++) ys[k] = ys[k - 1] + heights[k - 1];
  for (let k = ground - 1; k >= 0; k--) ys[k] = ys[k + 1] - heights[k];
  if (top >= 1) ys[top] += band;
  const hAt = (k) => { const j = Math.min(Math.max(k, 0), n - 2 < 0 ? 0 : n - 2); return heights[j] || heights[0] || 6.4; };
  const levelY = (i) => {
    if (n === 1) return ys[0] + (i - 0) * (heights[0] || 6.4);
    if (i <= 0) return ys[0] + i * (ys[1] - ys[0]);
    if (i >= top) return ys[top] + (i - top) * hAt(top - 1);
    const k = Math.floor(i);
    return ys[k] + (i - k) * (ys[k + 1] - ys[k]);
  };
  const lvlOfY = (y) => {
    if (n === 1) return (y - ys[0]) / (heights[0] || 6.4);
    if (y <= ys[0]) return (y - ys[0]) / (ys[1] - ys[0]);
    if (y >= ys[top]) return top + (y - ys[top]) / hAt(top - 1);
    let k = 0; while (k < top - 1 && y > ys[k + 1]) k++;
    return k + (y - ys[k]) / (ys[k + 1] - ys[k]);
  };
  const yb = top >= 1 ? ys[top - 1] : ys[0], yt = ys[top];
  return { levelY, lvlOfY, ys, bandY0: yb + (heights[top - 1] || 0), bandY1: yt - 0.4, band };
}

// Resolve 'cat/name' against the core catalogue and the world's own. Returns null for anything unknown.
export function typeResolver(structure, core) {
  const custom = (structure && structure.catalogues) || {};
  const assets = (structure && structure.assets) || {};
  return (ref) => {
    if (typeof ref !== 'string') return null;
    const [cat, name, extra] = ref.split('/');
    if (extra !== undefined || !name) return null;
    if (cat === 'core') return (core.types || {})[name] || null;
    if (cat === '@asset') return assets[name] || null;
    const c = custom[cat];
    return (c && c.types && c.types[name]) || null;
  };
}

// Where every building stands on the town ground: [{x, z, w, d}] centred. A building with `at` stands there; one without stands to the
// east of the one before it, `building_gap` away, on the z = 0 line; the first is centred on the origin. The twin of
// `world.building_rect` (tests/test_world.py and tests/test_layout_expand.py hold both to the same numbers).
export function buildingOrigins(structure) {
  const defaults = { footprint: { w: 44, d: 26 }, building_gap: 30, ...(structure.defaults || {}) };
  const out = [];
  let right = null;
  (structure.buildings || []).forEach((b, i) => {
    const fp = { ...defaults.footprint, ...(b.footprint || {}) };
    const at = b.at && Number.isFinite(b.at.x) && Number.isFinite(b.at.z) ? b.at : null;
    const x = i === 0 ? 0 : at ? at.x : right + Number(defaults.building_gap) + fp.w / 2;
    const z = i === 0 || !at ? 0 : at.z;
    right = x + fp.w / 2;
    out.push({ x, z, w: fp.w, d: fp.d });
  });
  return out;
}

// What a building's `shell` takes when the file leaves a field out (the twin of `world.SHELL_DEFAULTS`: the values the shell has always been drawn with).
export const SHELL_DEFAULTS = {
  band: false, sign: null, style: 'sunset-deco', floor_signs: true,
  colors: { wall: '#ffc2d6', trim: ['#ff4fa3', '#2ee6d6'], fin: '#fff4ea', glass: '#bfe6ff' },
};
export function resolveShell(shell) {
  const given = shell || {};
  const out = { ...SHELL_DEFAULTS, ...given, colors: { ...SHELL_DEFAULTS.colors, ...(given.colors || {}) } };
  if (out.style === 'open') out.band = false;   // an open building has no sign band, so the stack reserves no height for one
  return out;
}

// The resolved layout blocks of one building: `lifts`, `rooms`, `street`, `shell`. A field the building leaves out is derived from its
// footprint (the twin of `world.building_layout`; tests/test_world.py holds both to the same numbers).
export function buildingLayout(building, fp) {
  const hx = fp.w / 2, hz = fp.d / 2, x0 = -hx + 6.5, x1 = hx - 1;
  const base = {
    lifts: { x: -hx + 3, cars: [-hz + 4.5, -hz + 10.5], lobby_x: -hx + 7.8 },
    rooms: { x0, x1, wing_x: Math.floor((x0 + x1) * 5 + 0.5) / 10, aisle_z: hz - 2.4 },
    street: { z: hz + 4, door_z: hz + 10 },
  };
  const out = {};
  for (const k in base) out[k] = { ...base[k], ...((building && building[k]) || {}) };
  out.shell = resolveShell(building && building.shell);
  return out;
}

// One building -> what the scene needs. Floors keep the file's order (bottom to top).
export function buildModel(structure, core, buildingIx = 0) {
  const defaults = { floor_height: 6.4, footprint: { w: 44, d: 26 }, wall: '#fbe8d0', floor: '#f6dcc4', ...(structure.defaults || {}) };
  const building = (structure.buildings || [])[buildingIx];
  if (!building) return null;
  const typeOf = typeResolver(structure, core);
  const floors = (building.floors || []).map((f, i) => {
    const objects = [], seats = [], spots = [], idle = [];
    for (const o of f.objects || []) {
      const type = 'type' in o ? typeOf(o.type) : null;
      const prims = expandObject(o, type);
      objects.push({ o, type, prims, bbox: objectBBox(prims) });
      const g = type && type.gives;
      if (g === 'seat') seats.push({ x: o.x, z: o.z });
      else if (g === 'spot') spots.push({ x: o.x, z: o.z });
      else if (g === 'idle') idle.push({ x: o.x, z: o.z, seats: Number(type.seats || 4) });
    }
    return {
      i, id: f.id, code: String(f.code ?? f.id), name: f.name || String(f.code ?? f.id), kind: f.kind,
      wall: f.wall || defaults.wall, floor: f.floor || defaults.floor,
      h: floorHeight(f, defaults), crowd: Number.isFinite(f.crowd) ? f.crowd : 1, objects, seats, spots, idle,
    };
  });
  const ground = Math.max(0, floors.findIndex((f) => f.kind === 'lobby'));
  const footprint = { ...defaults.footprint, ...(building.footprint || {}) };
  const area = building.area && structure.areas && structure.areas[building.area];   // the page draws an area's name only (never its workspace)
  return { id: building.id, name: building.name || null, area: area && area.name ? String(area.name) : null, defaults, footprint, layout: buildingLayout(building, footprint), floors, ground, top: floors.length - 1 };
}

// Seating by floor (placement rules, design section 9). The server names the floor an occupant was placed on (`f`, a floor id);
// these two pure helpers turn that into a level and a seat, so `node` can test them without the scene.

// The level index of the floor with this id, or -1 when this world has no such floor (a stale or empty id: group layout then).
export function levelOfFloor(levels, floorId) {
  if (!floorId) return -1;
  return levels.findIndex((L) => L.f && L.f.id === floorId);
}

// The first slot nobody holds. A full floor gets a standing spot near a slot picked by `hash`, never a seat someone else holds.
export function pickFloorSeat(slots, isTaken, hash) {
  for (const s of slots) if (!isTaken(s)) return { x: s.x, z: s.z, desk: !!s.desk, free: false };
  const b = slots[hash % slots.length];
  return { x: b.x + ((hash % 7) - 3) * 0.25, z: b.z + ((hash % 5) - 2) * 0.3, desk: false, free: true };
}

// The unit dome: the upper half of a sphere of diameter 1, standing on the slab. Its box is w x h x d with the base on the floor of
// the box, so `size [w, h, d]` is the dome's width, height and depth (an ellipsoid when they differ). Open underneath.
export function domeGeometry(THREE) {
  const g = new THREE.SphereGeometry(0.5, 32, 12, 0, Math.PI * 2, 0, Math.PI / 2);
  g.scale(1, 2, 1);          // the half sphere is 0.5 tall: stretch it to the unit height
  g.translate(0, -0.5, 0);   // and centre the box on the origin like the other unit solids
  return g;
}

// The unit wedge (a box centred on the origin, the top sloping from the back edge down to the front edge at the slab). Flat
// shaded, every face wound to look outward whatever order the corners are listed in. `THREE` is passed in: this file never imports it.
export function wedgeGeometry(THREE) {
  const A = [-0.5, -0.5, -0.5], B = [0.5, -0.5, -0.5], C = [0.5, 0.5, -0.5], D = [-0.5, 0.5, -0.5], E = [-0.5, -0.5, 0.5], F = [0.5, -0.5, 0.5];
  const out = [];
  const tri = (a, b, c, n) => {
    const u = [b[0] - a[0], b[1] - a[1], b[2] - a[2]], v = [c[0] - a[0], c[1] - a[1], c[2] - a[2]];
    const x = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]];
    out.push(...(x[0] * n[0] + x[1] * n[1] + x[2] * n[2] >= 0 ? [...a, ...b, ...c] : [...a, ...c, ...b]));
  };
  const quad = (a, b, c, d, n) => { tri(a, b, c, n); tri(a, c, d, n); };
  quad(A, B, C, D, [0, 0, -1]); quad(A, B, F, E, [0, -1, 0]); quad(D, C, F, E, [0, 1, 1]);
  tri(A, D, E, [-1, 0, 0]); tri(B, C, F, [1, 0, 0]);
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(out, 3));
  g.computeVertexNormals();
  return g;
}

// Cuts the rectangle `hole` {x0, x1, z0, z1} out of ground plates [w, h, d, x, yb, z] (axis-aligned boxes, centre x/z): a plate it crosses
// becomes the up-to-four plates around the hole, each keeping the plate's height and base; a plate it misses is returned as is.
export function carvePlates(plates, hole) {
  const out = [];
  for (const [w, h, d, x, yb, z] of plates) {
    const ax0 = x - w / 2, ax1 = x + w / 2, az0 = z - d / 2, az1 = z + d / 2;
    if (hole.x1 <= ax0 || hole.x0 >= ax1 || hole.z1 <= az0 || hole.z0 >= az1) { out.push([w, h, d, x, yb, z]); continue; }
    const piece = (x0, x1, z0, z1) => { if (x1 - x0 > 1e-6 && z1 - z0 > 1e-6) out.push([x1 - x0, h, z1 - z0, (x0 + x1) / 2, yb, (z0 + z1) / 2]); };
    const cx0 = Math.max(ax0, hole.x0), cx1 = Math.min(ax1, hole.x1);
    piece(ax0, cx0, az0, az1); piece(cx1, ax1, az0, az1);                       // left and right of the hole, full depth
    piece(cx0, cx1, az0, Math.max(az0, hole.z0)); piece(cx0, cx1, Math.min(az1, hole.z1), az1);   // behind and in front of it
  }
  return out;
}

// Which rig-less occupants deserve a full character right now: those on a floor at or below their building's slice,
// nearest to the camera target first (busy agents get rigs from events; this fills the rest of the budget with whoever is in view).
export function pickRigFill(entries, { held, room, slice, org, target, maxDist = 95 }) {
  if (room <= 0) return [];
  const out = [];
  for (const e of entries) {
    if (held.has(e.occ)) continue;
    const b = e.bx | 0;
    if (e.i > slice(b) + 0.35) continue;                 // its floor is peeled away
    const o = org(b), d = Math.hypot(e.x + o.x - target.x, e.z + o.z - target.z);
    if (d <= maxDist) out.push({ occ: e.occ, d });
  }
  out.sort((p, q) => p.d - q.d || (p.occ < q.occ ? -1 : 1));
  return out.slice(0, room).map((p) => p.occ);
}
// Fill rigs whose floor was peeled away: give the budget back so the floor now in view can fill. `rigs` = [{ name, lf, b }].
export function pickRigDrop(rigs, { slice }) {
  return rigs.filter((r) => r.lf > slice(r.b | 0) + 0.35).map((r) => r.name);
}
