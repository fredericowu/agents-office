"""glTF/GLB models for the asset library: the byte validator, the licence record and the per-tenant blob store.

A model is imported once (``office_import_asset``): the bytes are checked here, copied into this tenant's own blob
rows and never fetched from anywhere again. The asset JSON keeps only a reference (``model``: sha256, size, triangle
count) and the licence; the bytes are served to that tenant's viewers by ``GET /api/world/assets/<id>/model.glb``.

No IO except ``MemoryBlobs`` / ``DbBlobs``; every blob call is keyed by the tenant first and never reads another one.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import struct
import threading
from typing import Any

log = logging.getLogger("agents_office.models")

# Caps live in code, never in the file.
LIMITS = {
    "glb_bytes": 2 * 1024 * 1024,       # one model
    "tenant_bytes": 24 * 1024 * 1024,   # all of one tenant's models
    "tenant_models": 40,
    "triangles": 30_000,                # one model
    "json_bytes": 512 * 1024,
    "nodes": 1000, "meshes": 200, "materials": 64, "textures": 16, "images": 8, "primitives": 400,
    "height_min": 0.05, "height_max": 50.0,
}
# Optional-for-the-reader extensions are fine; anything that needs a decoder this viewer does not ship (draco, meshopt, basis) is refused.
OK_REQUIRED = re.compile(r"^KHR_(materials_[a-z_]+|texture_transform|mesh_quantization)$")
IMAGE_TYPES = ("image/png", "image/jpeg")

SOURCES = ("kenney", "quaternius", "poly-pizza", "sketchfab", "polyhaven", "khronos-samples", "own", "other")
# Licences taken in: no NonCommercial, no NoDerivatives, no ShareAlike (the world is edited and shown inside a product).
LICENSES = {"CC0-1.0": False, "CC-BY-4.0": True, "CC-BY-3.0": True, "MIT": True, "Apache-2.0": True}   # value: needs author + attribution
SHA = re.compile(r"^[0-9a-f]{64}$")
_COMPONENTS = {5120: 1, 5121: 1, 5122: 2, 5123: 2, 5125: 4, 5126: 4}
_TYPES = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT2": 4, "MAT3": 9, "MAT4": 16}


class ModelError(Exception):
    def __init__(self, message: str, path: str = "glb", code: str = "invalid"):
        super().__init__(message)
        self.path, self.code = path, code


def _fail(msg: str, path: str = "glb"):
    raise ModelError(msg, path)


def _list(j: dict, key: str, cap: int | None = None) -> list:
    v = j.get(key, [])
    if not isinstance(v, list) or not all(isinstance(x, dict) for x in v):
        _fail(f"{key} must be a list of objects")
    if cap is not None and len(v) > cap:
        raise ModelError(f"at most {cap} {key}", code="limit")
    return v


def _mat_mul(a: list[float], b: list[float]) -> list[float]:      # column-major 4x4, a . b
    return [sum(a[k * 4 + r] * b[c * 4 + k] for k in range(4)) for c in range(4) for r in range(4)]


def _node_matrix(n: dict) -> list[float]:
    m = n.get("matrix")
    if m is not None:
        if not (isinstance(m, list) and len(m) == 16 and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in m)):
            _fail("a node matrix is 16 numbers", "glb.nodes")
        return [float(x) for x in m]
    t, r, s = n.get("translation", [0, 0, 0]), n.get("rotation", [0, 0, 0, 1]), n.get("scale", [1, 1, 1])
    if not (len(t) == 3 and len(r) == 4 and len(s) == 3 and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in [*t, *r, *s])):
        _fail("a node translation, rotation or scale is malformed", "glb.nodes")
    x, y, z, w = r
    nrm = (x * x + y * y + z * z + w * w) ** 0.5 or 1.0
    x, y, z, w = x / nrm, y / nrm, z / nrm, w / nrm
    return [(1 - 2 * (y * y + z * z)) * s[0], (2 * (x * y + z * w)) * s[0], (2 * (x * z - y * w)) * s[0], 0,
            (2 * (x * y - z * w)) * s[1], (1 - 2 * (x * x + z * z)) * s[1], (2 * (y * z + x * w)) * s[1], 0,
            (2 * (x * z + y * w)) * s[2], (2 * (y * z - x * w)) * s[2], (1 - 2 * (x * x + y * y)) * s[2], 0,
            t[0], t[1], t[2], 1]


def _idx(v: Any, n: int, path: str) -> int:
    if not (isinstance(v, int) and not isinstance(v, bool) and 0 <= v < n):
        _fail("an index points at nothing", path)
    return v


def parse_glb(data: bytes) -> dict:
    """Check one binary glTF and measure it. Returns ``{sha256, bytes, tris, size, offset}`` (size and offset in the model's own units,
    the bounding box taken over the default scene's node tree; offset is the bottom-centre of the box). Raises ``ModelError``."""
    if not isinstance(data, (bytes, bytearray)):
        _fail("the model is not bytes")
    data = bytes(data)
    if len(data) > LIMITS["glb_bytes"]:
        raise ModelError(f"a model is at most {LIMITS['glb_bytes'] // 1024} KiB", code="limit")
    if len(data) < 28 or data[:4] != b"glTF":
        _fail("not a binary glTF (.glb): the file does not start with 'glTF'")
    version, length = struct.unpack_from("<II", data, 4)
    if version != 2 or length != len(data):
        _fail("only glTF 2.0 and a header length equal to the file are accepted")
    chunks, pos = [], 12
    while pos < len(data):
        if pos + 8 > len(data):
            _fail("a chunk header is cut off")
        clen, ctype = struct.unpack_from("<II", data, pos)
        if clen % 4 or pos + 8 + clen > len(data):
            _fail("a chunk is cut off or not 4-byte aligned")
        chunks.append((ctype, data[pos + 8:pos + 8 + clen]))
        pos += 8 + clen
    if not chunks or chunks[0][0] != 0x4E4F534A or len(chunks) > 2 or (len(chunks) == 2 and chunks[1][0] != 0x004E4942):
        _fail("a .glb is one JSON chunk, then at most one BIN chunk")
    if len(chunks[0][1]) > LIMITS["json_bytes"]:
        raise ModelError("the JSON chunk is too large", code="limit")
    binlen = len(chunks[1][1]) if len(chunks) == 2 else 0
    try:
        j = json.loads(chunks[0][1].decode("utf-8").rstrip(" \x00"))
    except (UnicodeDecodeError, ValueError):
        _fail("the JSON chunk is not JSON")
    if not isinstance(j, dict) or not isinstance((j.get("asset") or {}).get("version"), str) or not j["asset"]["version"].startswith("2"):
        _fail("asset.version must be 2.x")
    req = j.get("extensionsRequired", [])
    if not isinstance(req, list) or any(not (isinstance(e, str) and OK_REQUIRED.match(e)) for e in req):
        _fail("a required extension needs a decoder this viewer does not have (draco, meshopt, basis are refused): " + ", ".join(map(str, req)), "glb.extensionsRequired")

    used = j.get("extensionsUsed", [])
    if not isinstance(used, list) or "EXT_mesh_gpu_instancing" in used or any("EXT_mesh_gpu_instancing" in (n.get("extensions") or {}) for n in j.get("nodes", []) if isinstance(n, dict)):
        _fail("EXT_mesh_gpu_instancing is refused: its instances would multiply the triangle count past the budget", "glb.extensionsUsed")
    buffers, views = _list(j, "buffers", 1), _list(j, "bufferViews")
    accessors, meshes, nodes = _list(j, "accessors"), _list(j, "meshes", LIMITS["meshes"]), _list(j, "nodes", LIMITS["nodes"])
    _list(j, "materials", LIMITS["materials"]), _list(j, "textures", LIMITS["textures"])
    images = _list(j, "images", LIMITS["images"])
    for b in buffers:
        if "uri" in b:
            _fail("a buffer with a uri is refused: the model must be self-contained (no external file, no data: URI)", "glb.buffers")
        if not isinstance(b.get("byteLength"), int) or b["byteLength"] > binlen:
            _fail("a buffer is longer than the BIN chunk", "glb.buffers")
    if buffers and binlen == 0:
        _fail("buffers need a BIN chunk", "glb.buffers")
    for im in images:
        if "uri" in im or im.get("mimeType") not in IMAGE_TYPES or "bufferView" not in im:
            _fail("an image must sit inside the file (bufferView) as image/png or image/jpeg: no uri", "glb.images")
    for i, v in enumerate(views):
        o, n = v.get("byteOffset", 0), v.get("byteLength")
        if v.get("buffer", 0) != 0 or not all(isinstance(x, int) and not isinstance(x, bool) and x >= 0 for x in (o, n)) or o + n > binlen:
            _fail("a bufferView reaches outside the BIN chunk", f"glb.bufferViews[{i}]")
    for im in images:
        _idx(im["bufferView"], len(views), "glb.images")
    for i, a in enumerate(accessors):
        ncomp, comps = _TYPES.get(a.get("type")), _COMPONENTS.get(a.get("componentType"))
        cnt = a.get("count")
        if not (ncomp and comps and isinstance(cnt, int) and not isinstance(cnt, bool) and 0 < cnt <= 5_000_000):
            _fail("an accessor is malformed", f"glb.accessors[{i}]")
        if "bufferView" in a:
            v = views[_idx(a["bufferView"], len(views), f"glb.accessors[{i}]")]
            stride = v.get("byteStride") or ncomp * comps
            need = a.get("byteOffset", 0) + stride * (cnt - 1) + ncomp * comps
            if not isinstance(need, int) or need > v["byteLength"]:
                _fail("an accessor reaches past its bufferView", f"glb.accessors[{i}]")
        if "sparse" in a:
            _fail("sparse accessors are not supported", f"glb.accessors[{i}]")

    # per-mesh triangles and local box
    mesh_info: list[tuple[int, list[float] | None, list[float] | None]] = []
    nprim = 0
    for mi, m in enumerate(meshes):
        tris, lo, hi = 0, None, None
        prims = m.get("primitives")
        if not isinstance(prims, list) or not prims or not all(isinstance(p, dict) for p in prims):
            _fail("a mesh needs primitives", f"glb.meshes[{mi}]")
        for p in prims:
            nprim += 1
            if nprim > LIMITS["primitives"]:
                raise ModelError(f"at most {LIMITS['primitives']} primitives", code="limit")
            mode = p.get("mode", 4)
            attrs = p.get("attributes")
            if mode not in (4, 5, 6) or not isinstance(attrs, dict) or "POSITION" not in attrs:
                _fail("only triangle meshes with POSITION are accepted (no points, no lines)", f"glb.meshes[{mi}]")
            pos = accessors[_idx(attrs["POSITION"], len(accessors), f"glb.meshes[{mi}]")]
            count = accessors[_idx(p["indices"], len(accessors), f"glb.meshes[{mi}]")]["count"] if "indices" in p else pos["count"]
            tris += count // 3 if mode == 4 else max(count - 2, 0)
            mn, mx = pos.get("min"), pos.get("max")
            if not (isinstance(mn, list) and isinstance(mx, list) and len(mn) == 3 and len(mx) == 3
                    and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (*mn, *mx))):
                _fail("a POSITION accessor needs min and max", f"glb.meshes[{mi}]")
            lo = list(mn) if lo is None else [min(a, b) for a, b in zip(lo, mn)]
            hi = list(mx) if hi is None else [max(a, b) for a, b in zip(hi, mx)]
        mesh_info.append((tris, lo, hi))

    # walk the default scene: instances count once per node (a glTF node has one parent, so the walk is finite)
    scenes = _list(j, "scenes")
    roots = (scenes[j.get("scene", 0)] if scenes and isinstance(j.get("scene", 0), int) and 0 <= j.get("scene", 0) < len(scenes) else {}).get("nodes")
    if roots is None:
        children = {c for n in nodes for c in (n.get("children") or []) if isinstance(c, int)}
        roots = [i for i in range(len(nodes)) if i not in children]
    total, blo, bhi, seen = 0, [float("inf")] * 3, [float("-inf")] * 3, set()
    eye = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
    stack = [(_idx(r, len(nodes), "glb.scenes"), eye, 0) for r in roots]
    while stack:
        ni, parent, depth = stack.pop()
        if ni in seen or depth > 64:
            _fail("the node tree repeats a node or is deeper than 64", "glb.nodes")
        seen.add(ni)
        n = nodes[ni]
        world = _mat_mul(parent, _node_matrix(n))
        if "mesh" in n:
            tris, lo, hi = mesh_info[_idx(n["mesh"], len(meshes), "glb.nodes")]
            total += tris
            if lo is not None:
                for cx in (lo[0], hi[0]):
                    for cy in (lo[1], hi[1]):
                        for cz in (lo[2], hi[2]):
                            for k in range(3):
                                v = world[k] * cx + world[4 + k] * cy + world[8 + k] * cz + world[12 + k]
                                blo[k], bhi[k] = min(blo[k], v), max(bhi[k], v)
        for c in n.get("children") or []:
            stack.append((_idx(c, len(nodes), "glb.nodes"), world, depth + 1))
    if total == 0 or blo[0] == float("inf"):
        _fail("the default scene draws nothing")
    if total > LIMITS["triangles"]:
        raise ModelError(f"at most {LIMITS['triangles']} triangles (this has {total})", code="limit")
    size = [bhi[k] - blo[k] for k in range(3)]
    if not all(0 < s < 1e6 for s in size):
        _fail("the model has no volume")
    return {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data), "tris": total,
            "size": size, "offset": [(blo[0] + bhi[0]) / 2, blo[1], (blo[2] + bhi[2]) / 2]}


def check_license(lic: Any) -> dict:
    """The licence record an asset carries: where it came from, under what terms, and the credit line those terms need."""
    if not isinstance(lic, dict):
        _fail("license is required: {spdx, source, source_url, author?, attribution?}", "license")
    extra = sorted(set(lic) - {"spdx", "source", "source_url", "author", "attribution", "title"})
    if extra:
        _fail("unknown license fields: " + ", ".join(extra), "license")
    spdx = lic.get("spdx")
    if spdx not in LICENSES:
        _fail("the licence must be one of " + ", ".join(LICENSES) + " (NonCommercial, NoDerivatives and ShareAlike are not taken in)", "license.spdx")
    if lic.get("source") not in SOURCES:
        _fail("source must be one of " + ", ".join(SOURCES), "license.source")
    url = lic.get("source_url")
    if not (isinstance(url, str) and re.fullmatch(r"https://[^\s<>\"']{4,300}", url)):
        _fail("source_url is the https page the model came from", "license.source_url")
    out = {"spdx": spdx, "source": lic["source"], "source_url": url}
    for k, cap in (("author", 100), ("attribution", 300), ("title", 100)):
        v = lic.get(k)
        if v is not None:
            if not (isinstance(v, str) and 1 <= len(v) <= cap and v == " ".join(v.split()) and v.isprintable() and "<" not in v and ">" not in v):
                _fail(f"{k} is 1 to {cap} characters of plain text", f"license.{k}")
            out[k] = v
    if LICENSES[spdx] and not (out.get("author") and out.get("attribution")):
        _fail(f"{spdx} requires the author and the attribution line to be recorded", "license.attribution")
    return out


def check_model_ref(m: Any, path: str, errs: list[tuple[str, str]]) -> None:
    """The shape of the ``model`` block an asset keeps (the bytes are elsewhere)."""
    keys = {"sha256", "bytes", "tris", "size", "offset", "scale"}
    if not isinstance(m, dict) or set(m) != keys:
        errs.append((path, "model is {sha256, bytes, tris, size, offset, scale}"))
        return
    nums = lambda v, n: isinstance(v, list) and len(v) == n and all(isinstance(x, (int, float)) and not isinstance(x, bool) and abs(x) < 1e7 for x in v)   # noqa: E731
    if not (isinstance(m["sha256"], str) and SHA.match(m["sha256"])):
        errs.append((f"{path}.sha256", "a lower-case hex sha-256"))
    if not (isinstance(m["bytes"], int) and 0 < m["bytes"] <= LIMITS["glb_bytes"]):
        errs.append((f"{path}.bytes", "a whole number within the model cap"))
    if not (isinstance(m["tris"], int) and 0 < m["tris"] <= LIMITS["triangles"]):
        errs.append((f"{path}.tris", "a whole number within the triangle cap"))
    if not (nums(m["size"], 3) and all(x > 0 for x in m["size"])):
        errs.append((f"{path}.size", "[w, h, d], positive"))
    if not nums(m["offset"], 3):
        errs.append((f"{path}.offset", "[x, y, z]"))
    if not (isinstance(m["scale"], (int, float)) and not isinstance(m["scale"], bool) and 0 < m["scale"] <= 1e4):
        errs.append((f"{path}.scale", "a positive number"))


# ---------------------------------------------------------------- the blobs: one row per (tenant, sha256)
class _BlobBase:
    async def put(self, tenant: str, sha: str, data: bytes) -> None: ...
    async def get(self, tenant: str, sha: str) -> bytes | None: ...
    async def usage(self, tenant: str) -> tuple[int, int]: ...
    async def delete(self, tenant: str, sha: str) -> None: ...
    async def shas(self, tenant: str) -> list[str]: ...


def _quota(count_other: int, bytes_other: int, size: int) -> None:
    if count_other + 1 > LIMITS["tenant_models"]:
        raise ModelError(f"at most {LIMITS['tenant_models']} models per workspace", code="limit")
    if bytes_other + size > LIMITS["tenant_bytes"]:
        raise ModelError(f"models take at most {LIMITS['tenant_bytes'] // (1024 * 1024)} MiB per workspace", code="limit")


class MemoryBlobs(_BlobBase):
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: dict[str, dict[str, bytes]] = {}

    async def put(self, tenant, sha, data):
        with self._lock:
            rows = self._rows.setdefault(tenant, {})
            if sha not in rows:
                _quota(len(rows), sum(map(len, rows.values())), len(data))
                rows[sha] = bytes(data)

    async def get(self, tenant, sha):
        with self._lock:
            return self._rows.get(tenant, {}).get(sha)

    async def usage(self, tenant):
        with self._lock:
            rows = self._rows.get(tenant, {})
            return len(rows), sum(map(len, rows.values()))

    async def delete(self, tenant, sha):
        with self._lock:
            self._rows.get(tenant, {}).pop(sha, None)

    async def shas(self, tenant):
        with self._lock:
            return list(self._rows.get(tenant, {}))
