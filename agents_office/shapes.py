"""Pure geometry for the world file: expand an object into primitives, bound it, count what it costs.

No IO. The browser's expansion (card 4) must agree with this one: one shared fixture file will guard that.

Conventions (three.js, so the drawing code can reuse them as they are):

* Floor-local axes: ``+x`` east, ``+y`` up, ``+z`` the open front. The origin is the floor centre, ``y = 0`` the slab.
* A part's ``at`` is the centre of its base. It turns about its own bounding-box centre (``at`` + half its height),
  the way ``Batch.add`` has always turned a box. Euler order is XYZ (``R = Rx . Ry . Rz``), angles in degrees.
* An object's ``scale`` multiplies every ``at`` and ``size``; its ``rot`` turns the whole object about the vertical
  axis through its origin (``x' = x cos + z sin``, ``z' = -x sin + z cos``, three.js ``rotation.y``).
* A ``text`` part is a flat plane ``size = [w, h]`` standing at ``at``: it has no depth.
"""

from __future__ import annotations

import math
from typing import Any

PRIMITIVES = ("box", "cylinder", "sphere", "cone", "wedge", "dome", "text")
FX = ("screen", "water", "lamp", "windows")


def _rot_matrix(rx: float, ry: float, rz: float) -> list[list[float]]:
    """``Rx . Ry . Rz`` for angles in degrees."""
    ax, ay, az = (math.radians(a) for a in (rx, ry, rz))
    cx, sx, cy, sy, cz, sz = math.cos(ax), math.sin(ax), math.cos(ay), math.sin(ay), math.cos(az), math.sin(az)
    return [
        [cy * cz, -cy * sz, sy],
        [cx * sz + sx * sy * cz, cx * cz - sx * sy * sz, -sx * cy],
        [sx * sz - cx * sy * cz, sx * cz + cx * sy * sz, cx * cy],
    ]


def _apply(m: list[list[float]], v: tuple[float, float, float]) -> tuple[float, float, float]:
    return tuple(m[r][0] * v[0] + m[r][1] * v[1] + m[r][2] * v[2] for r in range(3))  # type: ignore[return-value]


def resolve_color(color: str, props: dict[str, str] | None, params: dict[str, str] | None) -> str:
    """``$name`` -> the object's prop, else the type's default; anything else is returned as is."""
    if isinstance(color, str) and color.startswith("$"):
        name = color[1:]
        if props and name in props:
            return props[name]
        return (params or {}).get(name, "#000000")
    return color


def expand_object(obj: dict, type_def: dict | None) -> list[dict]:
    """The primitives of one object in floor-local coordinates, in the order the file lists them.

    Each primitive: ``p, at, size, rot, color, glow, opacity, fx, text`` (all resolved, nothing optional left out).
    Rotation is the part's own ``rot`` composed with the object's ``rot`` about the vertical axis.
    """
    parts = obj["shape"] if "shape" in obj else (type_def or {}).get("parts", [])
    params = (type_def or {}).get("params") if "shape" not in obj else None
    props = obj.get("props") if "shape" not in obj else None
    s = float(obj.get("scale", 1))
    oy = math.radians(float(obj.get("rot", 0)))
    c, sn = math.cos(oy), math.sin(oy)
    ox, oyy, oz = float(obj["x"]), float(obj.get("y", 0)), float(obj["z"])
    out = []
    for part in parts:
        ax, ay, az = (float(v) * s for v in part["at"])
        out.append({
            "p": part["p"],
            "at": [ox + ax * c + az * sn, oyy + ay, oz - ax * sn + az * c],
            "size": [float(v) * s for v in part["size"]],
            "rot": [float(v) for v in part.get("rot", [0, 0, 0])],
            "yaw": float(obj.get("rot", 0)),
            "color": resolve_color(part["color"], props, params),
            "glow": float(part.get("glow", 0)),
            "opacity": float(part.get("opacity", 1)),
            "fx": part.get("fx"),
            "text": part.get("text"),
        })
    return out


def part_bbox(prim: dict) -> tuple[list[float], list[float]]:
    """Axis-aligned bounds ``(min, max)`` of one expanded primitive, rotation included."""
    size = prim["size"]
    w, h, d = (size[0], size[1], 0.0) if prim["p"] == "text" else (size[0], size[1], size[2])
    cx, cy, cz = prim["at"][0], prim["at"][1] + h / 2, prim["at"][2]
    rx, ry, rz = prim["rot"]
    m = _rot_matrix(rx, ry, rz)
    lo = [math.inf] * 3
    hi = [-math.inf] * 3
    yaw = math.radians(prim["yaw"])
    cyw, syw = math.cos(yaw), math.sin(yaw)
    for sx in (-0.5, 0.5):
        for sy in (-0.5, 0.5):
            for sz in (-0.5, 0.5):
                vx, vy, vz = _apply(m, (sx * w, sy * h, sz * d))
                # the object's own turn (yaw) acts on the part's orientation too, about the vertical axis
                vx, vz = vx * cyw + vz * syw, -vx * syw + vz * cyw
                p = (cx + vx, cy + vy, cz + vz)
                for i in range(3):
                    lo[i] = min(lo[i], p[i])
                    hi[i] = max(hi[i], p[i])
    return lo, hi


def object_bbox(prims: list[dict]) -> tuple[list[float], list[float]] | None:
    """Union of the primitives' bounds, or ``None`` for an object that draws nothing (a seat, a spot, a huddle)."""
    if not prims:
        return None
    lo = [math.inf] * 3
    hi = [-math.inf] * 3
    for prim in prims:
        a, b = part_bbox(prim)
        for i in range(3):
            lo[i] = min(lo[i], a[i])
            hi[i] = max(hi[i], b[i])
    return lo, hi


def is_special(prim: dict) -> bool:
    """A primitive that cannot share the one plain-colour mesh: emissive, translucent or animated (``text`` never does)."""
    return prim["p"] != "text" and (prim["glow"] > 0 or prim["opacity"] < 1 or prim["fx"] is not None)


def special_key(prim: dict) -> tuple:
    return (prim["color"], round(prim["glow"], 4), round(prim["opacity"], 4), prim["fx"])


class Cost:
    """What a world costs to draw: instances, special materials, text parts and bytes (the caps are in ``world.py``)."""

    def __init__(self) -> None:
        self.instances = 0
        self.text = 0
        self.specials: set[tuple] = set()
        self.bytes = 0

    def add(self, prims: list[dict]) -> None:
        for prim in prims:
            self.instances += 1
            if prim["p"] == "text":
                self.text += 1
            elif is_special(prim):
                self.specials.add(special_key(prim))

    def as_dict(self) -> dict[str, int]:
        return {"instances": self.instances, "special_materials": len(self.specials), "text": self.text, "bytes": self.bytes}


def type_bbox(type_def: dict) -> tuple[list[float], list[float]] | None:
    """Bounds of a catalogue type at its own origin, scale 1, no rotation."""
    return object_bbox(expand_object({"x": 0, "z": 0}, type_def))


def as_box_record(prim: dict, y0: float = 0.0) -> dict[str, Any]:
    """The comparison record the seed proof uses: what ``Batch.add`` was given, in the recorder's vocabulary."""
    if prim["yaw"]:
        raise ValueError("a rotated object has no Batch.add equivalent")
    return {
        "w": prim["size"][0], "h": prim["size"][1], "d": prim["size"][2],
        "color": prim["color"], "glow": prim["glow"], "opacity": prim["opacity"], "fx": prim["fx"],
        "x": prim["at"][0], "y": prim["at"][1] - y0, "z": prim["at"][2],
        "rx": math.radians(prim["rot"][0]), "ry": math.radians(prim["rot"][1]), "rz": math.radians(prim["rot"][2]),
    }
