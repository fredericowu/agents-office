// glTF models of the asset library. The bytes come from this workspace's own storage (api/world/assets/<id>/model.glb, the
// asset's sha-256 in the query keeps a cached copy tied to its content); nothing is ever fetched from another host.
// The loader is imported on the first model only, so a world without models never downloads it.

const URL_OF = (aid, sha, rev) => `api/world/assets/${encodeURIComponent(aid)}/model.glb?h=${sha}${rev != null ? '&rev=' + rev : ''}`;
const MAX_TRIS = 30000, MAX_BYTES = 2 * 1024 * 1024 + 64;

// The credit lines a viewer shows: one per distinct source page that is drawn, in asset-id order. Pure.
export function creditLines(structure) {
  const used = new Set();
  for (const b of structure.buildings || []) for (const f of b.floors || []) for (const o of f.objects || []) {
    if (typeof o.type === 'string' && o.type.startsWith('@asset/')) used.add(o.type.slice(7));
  }
  const seen = new Set(), out = [];
  for (const [id, a] of Object.entries(structure.assets || {}).sort(([x], [y]) => (x < y ? -1 : 1))) {
    if (!used.has(id) || !a || !a.model || !a.license) continue;
    const l = a.license;
    if (seen.has(l.source_url)) continue;
    seen.add(l.source_url);
    out.push(l.attribution || `${a.name || id} (${l.spdx}) ${l.source_url}`);
  }
  return out;
}

export function createModelLayer(THREE) {
  const cache = new Map();   // sha -> Promise<THREE.Object3D | null> (the template; every use is a clone sharing its geometry and materials)
  let loaderP = null;

  async function template(aid, ref, rev) {
    const res = await fetch(URL_OF(aid, ref.sha256, rev), { credentials: 'same-origin' });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const buf = await res.arrayBuffer();
    if (buf.byteLength > MAX_BYTES) throw new Error('model larger than the cap');
    loaderP = loaderP || import('./vendor/GLTFLoader.js').then((m) => new m.GLTFLoader());
    const loader = await loaderP;
    const gltf = await new Promise((ok, no) => loader.parse(buf, '', ok, no));
    const root = gltf.scene;
    let tris = 0;
    const drop = [];
    root.traverse((n) => {
      if (n.isLight || n.isCamera) drop.push(n);
      else if (n.isMesh || n.isSkinnedMesh) { tris += n.geometry.index ? n.geometry.index.count / 3 : n.geometry.attributes.position.count / 3; n.castShadow = false; n.receiveShadow = false; }
      else if (n.isPoints || n.isLine) drop.push(n);
    });
    for (const n of drop) n.parent && n.parent.remove(n);
    if (!tris || tris > MAX_TRIS * 2) throw new Error('model outside the triangle budget');
    return root;
  }

  function standIn(ref) {
    const m = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), new THREE.MeshLambertMaterial({ color: '#9aa0a6', transparent: true, opacity: 0.55 }));
    m.scale.set(ref.size[0], ref.size[1], ref.size[2]); m.position.y = ref.size[1] / 2;
    return m;
  }

  // Put one model into `group` where the object stands (floor-local x, z; `y0` the slab). Nothing shows while it loads; a missing or
  // broken model becomes the grey stand-in box, so a world never draws nothing for an object it names.
  function attach(group, { aid, ref, o, y0, rev }) {
    const holder = new THREE.Group();
    holder.position.set(o.x, y0 + (o.y || 0), o.z);
    holder.rotation.y = ((o.rot || 0) * Math.PI) / 180;
    if (o.scale) holder.scale.setScalar(o.scale);
    group.add(holder);
    if (!cache.has(ref.sha256)) cache.set(ref.sha256, template(aid, ref, rev).catch((e) => { console.warn('[office] model', aid, 'not drawn:', e.message); return null; }));
    cache.get(ref.sha256).then((root) => {
      if (!holder.parent) return;   // the tower was rebuilt while it loaded
      if (!root) { holder.add(standIn(ref)); return; }
      const inner = root.clone(true), s = ref.scale || 1;
      inner.scale.setScalar(s);
      inner.position.set(-ref.offset[0] * s, -ref.offset[1] * s, -ref.offset[2] * s);
      holder.add(inner);
    });
    return holder;
  }

  return { attach };
}
