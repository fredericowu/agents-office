"""Pure read-side views of a world document: elevations, seat lists, a text plan, a diff. No IO, never writes.

These are what an agent reasons on (there is no picture of an unsaved document): numbers, a character plan and a diff.
"""

from __future__ import annotations

from . import shapes, world

PLAN_CELL = 2.0     # one character per 2 units
ROOM_WEST_MARGIN = 6.5   # today's west wing starts past the elevator core
WING_SPLIT = 2.0
SIGN_BAND_H = 5.2   # the sign band's share of the stack (same number as frontend/app.js): added to the roof's base


def _defaults(doc: dict) -> dict:
    d = dict(world.BUILTIN_DEFAULTS)
    d.update(doc.get("defaults") or {})
    return d


def _type(doc: dict, ref: str) -> dict | None:
    cat, _, name = ref.partition("/")
    if cat == "core":
        return world.core_catalogue()["types"].get(name)
    if cat == world.ASSET_NS:
        return (doc.get("assets") or {}).get(name)
    return ((doc.get("catalogues") or {}).get(cat) or {}).get("types", {}).get(name)


def floor_height(doc: dict, floor: dict) -> float:
    return 0.0 if floor["kind"] == "roof" else float(floor.get("height", _defaults(doc)["floor_height"]))


def elevations(doc: dict, building: dict) -> list[dict]:
    """Per floor, bottom to top: the base height of its slab and its own height. The roof has none."""
    band = SIGN_BAND_H if (building.get("shell") or {}).get("band") else 0.0
    y, out, top = 0.0, [], len(building["floors"]) - 1
    for k, f in enumerate(building["floors"]):
        h = floor_height(doc, f)
        out.append({"floor": f["id"], "base": round(y + (band if k == top and top >= 1 else 0.0), 3), "height": h})
        y += h
    return out


def seat_list(doc: dict, floor: dict, footprint: dict | None = None) -> list[dict]:
    """Working seats in the order the browser fills them: ``seat`` objects, then ``spot`` objects, then a standing grid
    that keeps clear of the seat objects (today's ``roomSlots`` rule)."""
    fp = footprint or _defaults(doc)["footprint"]
    seats, spots = [], []
    for o in floor.get("objects", []):
        gives = (_type(doc, o["type"]) or {}).get("gives") if "type" in o else None
        if gives == "seat":
            seats.append({"kind": "seat", "x": o["x"], "z": o["z"], "object": o["id"]})
        elif gives == "spot":
            spots.append({"kind": "spot", "x": o["x"], "z": o["z"], "object": o["id"]})
    grid = []
    if floor["kind"] != "roof":
        hx = fp["w"] / 2
        wings = [(-hx + world.KEEP_OUT_WEST, WING_SPLIT), (WING_SPLIT, hx - 1)]
        for x0, x1 in wings:
            z = -8.6
            while z <= 8.2 + 1e-9:
                x = x0 + 1.2
                while x <= x1 - 1.2 + 1e-9:
                    if not any(abs(s["x"] - x) < 1.5 and abs(s["z"] - z) < 1.9 for s in seats):
                        grid.append({"kind": "stand", "x": round(x, 2), "z": round(z, 2)})
                    x += 1.6
                z += 1.7
    return seats + spots + grid


def idle_seats(doc: dict, floor: dict) -> list[dict]:
    """Idle seats of a roof: the ``idle`` objects in document order, each with its ring size."""
    out = []
    for o in floor.get("objects", []):
        t = _type(doc, o["type"]) if "type" in o else None
        if t and t.get("gives") == "idle":
            out.append({"object": o["id"], "x": o["x"], "z": o["z"], "seats": t["seats"]})
    return out


def summary(doc: dict) -> list[dict]:
    """Per building: heights and, per floor, the seat count. The footprint is the default until card 7 opens it."""
    out = []
    for b in doc["buildings"]:
        floors = []
        for f, e in zip(b["floors"], elevations(doc, b)):
            seats = [s for s in seat_list(doc, f) if s["kind"] != "stand"]
            floors.append({**e, "code": f["code"], "kind": f["kind"], "objects": len(f.get("objects", [])), "seats": len(seats)})
        fp = {**_defaults(doc)["footprint"], **(b.get("footprint") or {})}
        out.append({"building": b["id"], "height": round(sum(e["height"] for e in floors) + (floors[-1]["base"] - sum(e["height"] for e in floors[:-1]) if floors else 0.0), 3), "layout": world.building_layout(b, fp), "floors": floors})
    return out


def text_plan(doc: dict, floor: dict, footprint: dict | None = None) -> list[str]:
    """Top-down plan, one character per 2 units, north (back wall) first: ``#`` solid, ``s`` seat, ``o`` spot, ``h`` huddle,
    ``.`` empty. Later objects draw over earlier ones; seats and spots always show."""
    fp = footprint or _defaults(doc)["footprint"]
    cols, rows = int(fp["w"] // PLAN_CELL), int(fp["d"] // PLAN_CELL)
    grid = [["."] * cols for _ in range(rows)]

    def cell(x, z):
        return int((x + fp["w"] / 2) // PLAN_CELL), int((z + fp["d"] / 2) // PLAN_CELL)

    marks = []
    for o in floor.get("objects", []):
        t = _type(doc, o["type"]) if "type" in o else None
        prims = shapes.expand_object(o, t)
        bb = shapes.object_bbox(prims)
        if bb:
            (x0, _, z0), (x1, _, z1) = bb
            (c0, r0), (c1, r1) = cell(x0 + 0.01, z0 + 0.01), cell(x1 - 0.01, z1 - 0.01)
            for r in range(max(r0, 0), min(r1, rows - 1) + 1):
                for c in range(max(c0, 0), min(c1, cols - 1) + 1):
                    grid[r][c] = "#"
        gives = (t or {}).get("gives")
        if gives:
            marks.append((o["x"], o["z"], {"seat": "s", "spot": "o", "idle": "h"}[gives]))
    for x, z, ch in marks:
        c, r = cell(x, z)
        if 0 <= c < cols and 0 <= r < rows:
            grid[r][c] = ch
    return ["".join(row) for row in grid]


def _index(doc: dict) -> dict[str, str]:
    """Every addressable thing in a document -> its canonical JSON, so two documents can be compared by path."""
    town = doc.get("town") if isinstance(doc.get("town"), dict) else {}
    out: dict[str, str] = {"town": world.canonical({k: v for k, v in town.items() if k != "objects"}), "defaults": world.canonical(doc.get("defaults")),
                           "behavior": world.canonical(doc.get("behavior")), "fallback": world.canonical(doc.get("fallback"))}
    for o in town.get("objects") or []:
        if isinstance(o, dict):
            out[f"town/objects/{o.get('id')}"] = world.canonical(o)
    for b in doc.get("buildings", []):
        bp = f"buildings/{b['id']}"
        out[bp] = world.canonical({k: v for k, v in b.items() if k != "floors"})
        for f in b["floors"]:
            fp = f"{bp}/floors/{f['id']}"
            out[fp] = world.canonical({k: v for k, v in f.items() if k != "objects"})
            for o in f.get("objects", []):
                out[f"{fp}/objects/{o['id']}"] = world.canonical(o)
    for cname, cat in (doc.get("catalogues") or {}).items():
        for kind in ("types", "templates"):
            for name, v in (cat.get(kind) or {}).items():
                out[f"catalogues/{cname}/{kind}/{name}"] = world.canonical(v)
    for aid, a in (doc.get("assets") or {}).items():
        out[f"assets/{aid}"] = world.canonical(a)
    for r in doc.get("rules", []):
        out[f"rules/{r['id']}"] = world.canonical(r)
    # first match wins, so the order is part of the document
    out["rules/@order"] = world.canonical([r["id"] for r in doc.get("rules", [])])
    return out


def diff(old: dict, new: dict) -> dict:
    """What a change touches, by path: ``added``, ``removed`` and ``changed``, each sorted."""
    a, b = _index(old), _index(new)
    return {"added": sorted(set(b) - set(a)), "removed": sorted(set(a) - set(b)),
            "changed": sorted(k for k in set(a) & set(b) if a[k] != b[k])}
