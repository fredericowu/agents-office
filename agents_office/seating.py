"""Where every avatar stands, as building-local tile coordinates: the server's port of the browser's seating.

The browser draws each avatar from its own copy of the world structure: ``layoutLive`` gives every roster agent a home desk by group,
``addOcc`` seats a session (waiting slot, else the floor a rule named, else its agent's desk), and ``takeSlot`` puts an idle session on
its lounge seat. This module is those functions in Python, over the same world document, in the same order, with the same float
arithmetic, so ``office_list_agents`` can say where an avatar is. ``tests/test_seating_parity.py`` runs the browser's own functions
(extracted from ``frontend/app.js``) over a fixture world and requires the same numbers.

Coordinates are building-local, as in the browser: ``x`` east, ``y`` the browser's ``z`` (towards the open front), origin the floor
centre. A session is placed as a fresh tab joining from the snapshot would place it (occupants in arrival order). Pure: no IO, no clock.
"""

from __future__ import annotations

import math
from typing import Any

SEAT_DIR = ((1, 0), (-1, 0), (0, 1), (0, -1))
WANDER_R = 0.85
CELL_X = CELL_Z = 2.6


def hash_str(s: str) -> int:
    """``hashStr`` of ``app.js``: a 32-bit string hash over UTF-16 code units."""
    h = 7
    data = s.encode("utf-16-le")
    for i in range(0, len(data), 2):
        h = _i32(h * 31 + (data[i] | data[i + 1] << 8))
    return abs(h)


def _i32(v: int) -> int:
    v &= 0xFFFFFFFF
    return v - 0x100000000 if v & 0x80000000 else v


def _round(v: float) -> int:
    return math.floor(v + 0.5)   # JS Math.round: halves go up


def seat_key(i: int, x: float, z: float, b: int = 0) -> str:
    return f"{str(b) + '/' if b else ''}{i}:{_round(x * 10)},{_round(z * 10)}"


# ------------------------------------------------------------------------------------------------ the world's geometry


def _num(v: Any, default: float) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else default


def geometry(doc: dict | None) -> list[dict] | None:
    """The buildings of a world document as the seating needs them (``None``: not a usable document). The browser reads the same fields
    through ``layout.js buildModel`` / ``buildingLayout``; a building without floors is not a building there either (except the first)."""
    if not isinstance(doc, dict) or not isinstance(doc.get("buildings"), list):
        return None
    from . import world as world_mod   # late: world.py imports placement, which imports this module
    try:
        ctx = world_mod._Ctx(doc, world_mod.Report())
    except Exception:  # noqa: BLE001 - no resolver: the browser's own answer is the only one
        return None
    out: list[dict] = []
    for k, b in enumerate(doc["buildings"]):
        floors = [f for f in (b.get("floors") or []) if isinstance(f, dict)] if isinstance(b, dict) else []
        if not floors or not isinstance(b.get("id"), str):
            if k == 0:
                return None   # the first building is the anchor of the layout (rooms, desks, ring): without it nothing can be placed
            continue
        fp = {**ctx.defaults["footprint"], **(b.get("footprint") if isinstance(b.get("footprint"), dict) else {})}
        lay = world_mod.building_layout(b, fp)
        levels = []
        for i, f in enumerate(floors):
            seats, idle = [], []
            for o in f.get("objects") or []:
                t = ctx.type_of(o.get("type")) if isinstance(o, dict) and "type" in o else None
                g = t.get("gives") if isinstance(t, dict) else None
                if g == "seat":
                    seats.append({"x": _num(o.get("x"), 0.0), "z": _num(o.get("z"), 0.0)})
                elif g == "idle":
                    idle.append({"x": _num(o.get("x"), 0.0), "z": _num(o.get("z"), 0.0), "seats": _num(t.get("seats"), 4.0)})
            levels.append({"i": i, "id": f.get("id"), "kind": f.get("kind"), "seats": seats, "idle": idle})
        w, d = float(fp["w"]), float(fp["d"])
        r = lay["rooms"]
        out.append({"id": b["id"], "hx": w / 2, "hz": d / 2, "levels": levels, "top": len(levels) - 1,
                    "rooms": [{"x0": r["x0"], "x1": r["wing_x"]}, {"x0": r["wing_x"], "x1": r["x1"]}], "wing": r["wing_x"],
                    "aisle_z": r["aisle_z"], "room_order": _room_order(levels), "slots": None})
    return out or None


def _room_order(levels: list[dict]) -> list[dict]:
    def idx(kind):
        return [L["i"] for L in levels if L["kind"] == kind]
    rf = idx("office") + idx("basement") or idx("lobby") or [L["i"] for L in levels if L["kind"] != "roof"] or [0]
    return [{"i": i, "w": w} for i in rf for w in (0, 1)]


def room_slots(B: dict, standing: dict) -> list[list[dict]]:
    """Every seat a room offers: its desks first, then a standing grid, aisle and desks kept clear (``roomSlots``)."""
    if B["slots"] is not None:
        return B["slots"]
    out = []
    for ro in B["room_order"]:
        R = B["rooms"][ro["w"]]
        desks = [{"x": d["x"], "z": d["z"], "desk": True} for d in B["levels"][ro["i"]]["seats"]
                 if (0 if d["x"] < B["wing"] else 1) == ro["w"] and R["x0"] < d["x"] < R["x1"]]
        stand = []
        z = -B["hz"] + 4.4
        while z <= B["hz"] - 4.8 + 1e-6:
            x = R["x0"] + 1.2
            while x <= R["x1"] - 1.2 + 1e-6:
                if not any(abs(d["x"] - x) < 1.5 and abs(d["z"] - z) < 1.9 for d in desks):
                    stand.append({"x": x, "z": z, "desk": False})
                x += standing["dx"]
            z += standing["dz"]
        out.append(desks + stand)
    B["slots"] = out
    return out


def desk_fallback(ri: int, B: dict, standing: dict) -> list[dict]:
    i = B["room_order"][ri]["i"]
    slots = room_slots(B, standing)
    return [s for rj, r in enumerate(B["room_order"]) if rj != ri and r["i"] == i for s in slots[rj] if s["desk"]]


def huddle_centre(B: dict, h: int) -> dict:
    HU = B["levels"][B["top"]]["idle"]
    if h < len(HU):
        return HU[h]
    o = h - len(HU)
    if not HU:
        return {"x": -6 + (o % 4) * 4, "z": -4 * math.floor(o / 4)}
    return {"x": HU[o % len(HU)]["x"], "z": min(c["z"] for c in HU) - 4 * (math.floor(o / len(HU)) + 1)}


def lounge_point(B: dict, spot: dict, ring: float) -> tuple[float, float] | None:
    """The seat of a huddle (``takeSlot`` with the backend's ``spot``)."""
    h, k = spot.get("h"), spot.get("k")
    if not (isinstance(h, int) and isinstance(k, int) and 0 <= h < 200 and 0 <= k < len(SEAT_DIR)):
        return None
    c, d = huddle_centre(B, h), SEAT_DIR[k]
    return c["x"] + d[0] * ring, c["z"] + d[1] * ring


# ---- the waiting room (waitroom.js)


def wait_rect(B: dict) -> dict:
    r = B["rooms"]
    x0 = r[0]["x0"] + 1.2 + WANDER_R
    x1 = r[-1]["x1"] - 1.2 - WANDER_R
    z0 = -B["hz"] + 3.4 + WANDER_R
    z1 = B["aisle_z"] - 1.2 - WANDER_R
    return {"x0": x0, "x1": max(x0, x1), "z0": z0, "z1": max(z0, z1)}


def slot_point(k: Any, rect: dict) -> tuple[float, float]:
    cols = max(1, math.floor((rect["x1"] - rect["x0"]) / CELL_X) + 1)
    rows = max(1, math.floor((rect["z1"] - rect["z0"]) / CELL_Z) + 1)
    n = cols * rows
    k = max(0, math.floor(k)) if isinstance(k, (int, float)) and not isinstance(k, bool) else 0
    stride = max(1, _round(n * 0.618))
    while math.gcd(stride, n) != 1:
        stride += 1
    lap, cell = k // n, ((k % n) * stride) % n
    c, r = cell % cols, cell // cols
    gx = (rect["x1"] - rect["x0"]) / (cols - 1) if cols > 1 else 0
    gz = (rect["z1"] - rect["z0"]) / (rows - 1) if rows > 1 else 0
    ox = (min(0.5 * lap, 1) * (1 if lap % 2 else -1)) if lap else 0
    oz = (min(0.4 * lap, 0.8) * (1 if lap % 3 else -1)) if lap else 0
    return (max(rect["x0"], min(rect["x1"], rect["x0"] + c * gx + ox)), max(rect["z0"], min(rect["z1"], rect["z0"] + r * gz + oz)))


# ------------------------------------------------------------------------------------------------ the seating of a snapshot


def _homes(B0: dict, roster: dict, groups: dict, standing: dict) -> dict[str, dict]:
    """``layoutLive``: slug -> {i, x, z, desk, ri}, the home desk of every roster agent (first building)."""
    names = set(groups)
    members: dict[str, list[dict]] = {}
    for slug, a in roster.items():
        g = "~workflows" if a.get("kind") == "workflow" else a["group"] if a.get("group") and a["group"] in names else "~unassigned"
        members.setdefault(g, []).append({"slug": slug})
    order = sorted(members, key=lambda g: (-len(members[g]), g))
    order_rooms = B0["room_order"]
    n_r = len(order_rooms)
    rooms: dict[str, list[int]] = {}
    if len(order) >= n_r:
        for k, g in enumerate(order):
            rooms[g] = [k if k < n_r else hash_str(g) % n_r]
    else:
        cnt = {g: 1 for g in order}
        for _ in range(n_r - len(order)):
            best = order[0]
            for g in order:
                if len(members[g]) / cnt[g] > len(members[best]) / cnt[best]:
                    best = g
            cnt[best] += 1
        k = 0
        for g in order:
            rooms[g] = list(range(k, k + cnt[g]))
            k += cnt[g]
    slots = room_slots(B0, standing)
    entries = []
    for g in order:
        lst = sorted(members[g], key=lambda a: a["slug"])
        rs = rooms[g]
        entries.extend({"a": a, "ri": rs[k % len(rs)], "s": None, "lap": 0} for k, a in enumerate(lst))
    claimed: set[str] = set()

    def first_free(ri, lst):
        return next((sl for sl in lst if seat_key(order_rooms[ri]["i"], sl["x"], sl["z"]) not in claimed), None)

    def claim(e, s, lap):
        e["s"], e["lap"] = s, lap
        claimed.add(seat_key(order_rooms[e["ri"]]["i"], s["x"], s["z"]))

    for e in entries:
        s = first_free(e["ri"], [sl for sl in slots[e["ri"]] if sl["desk"]])
        if s:
            claim(e, s, 0)
    for e in entries:
        if e["s"]:
            continue
        s = first_free(e["ri"], desk_fallback(e["ri"], B0, standing))
        if s:
            claim(e, s, 0)
    used: dict[int, int] = {}
    for e in entries:
        if e["s"]:
            continue
        stand = [sl for sl in slots[e["ri"]] if not sl["desk"]]
        pool = stand or slots[e["ri"]]
        u = used.get(e["ri"], 0)
        used[e["ri"]] = u + 1
        e["s"], e["lap"] = pool[u % len(pool)], u // len(pool)
    homes = {}
    for e in entries:
        s, lap, slug = e["s"], e["lap"], e["a"]["slug"]
        x = s["x"] + (0.8 if lap == 1 else ((hash_str(slug) % 7) - 3) * 0.18 if lap else 0)
        z = s["z"] + (0.85 if lap == 1 else ((hash_str(slug + ".") % 5) - 2) * 0.22 if lap else 0)
        homes[slug] = {"i": order_rooms[e["ri"]]["i"], "x": x, "z": z, "desk": bool(s["desk"]) and not lap, "ri": e["ri"]}
    return homes


class Seating:
    """One snapshot's seating: ``homes`` (``layoutLive``) then ``seat`` / ``place`` per occupant in arrival order (``addOcc``)."""

    def __init__(self, geom: list[dict], behavior: dict, roster: dict, groups: dict) -> None:
        self.B = geom
        self.standing = behavior["standing"]
        self.ring = behavior["lounge"]["ring"]
        self.homes = _homes(geom[0], roster, groups, self.standing)
        self.primary = {seat_key(h["i"], h["x"], h["z"]): slug for slug, h in self.homes.items()}
        self.taken: dict[str, str] = {}
        self.roster: dict[str, dict] = {}   # occ -> {slug, seat_key}: the sessions seated so far (the browser's LIVE.roster)

    def _bld(self, ident: Any) -> dict:
        return next((b for b in self.B if b["id"] == ident), self.B[0])

    def _held(self, k: str) -> bool:
        if k in self.taken:
            return True
        owner = self.primary.get(k)
        return owner is not None and any(e["slug"] == owner for e in self.roster.values())

    def _alloc(self, slug: str, occ: str) -> dict:
        d = self.homes[slug]
        dk = seat_key(d["i"], d["x"], d["z"])
        mine = any(e["slug"] == slug and o != occ and e["key"] == dk for o, e in self.roster.items())
        if not mine and dk not in self.taken:
            return {"b": 0, "i": d["i"], "x": d["x"], "z": d["z"], "desk": d["desk"], "key": dk}
        B0 = self.B[0]
        own = room_slots(B0, self.standing)[d["ri"]]
        for sl in [s for s in own if s["desk"]] + desk_fallback(d["ri"], B0, self.standing) + [s for s in own if not s["desk"]]:
            k = seat_key(d["i"], sl["x"], sl["z"])
            if self._held(k):
                continue
            return {"b": 0, "i": d["i"], "x": sl["x"], "z": sl["z"], "desk": sl["desk"], "key": k}
        h = hash_str(occ)
        return {"b": 0, "i": d["i"], "x": d["x"] + ((h % 7) - 3) * 0.25, "z": d["z"] + ((h % 5) - 2) * 0.3, "desk": False, "key": "free:" + occ}

    def _placed(self, o: dict) -> dict | None:
        B = self._bld(o.get("b"))
        i = next((L["i"] for L in B["levels"] if L["id"] == o.get("f")), -1) if o.get("f") else -1
        if i < 0:
            return None
        allr = [s for ri, r in enumerate(B["room_order"]) if r["i"] == i for s in room_slots(B, self.standing)[ri]]
        if not allr:
            return None
        ix = self.B.index(B)
        slots = [s for s in allr if s["desk"]] + [s for s in allr if not s["desk"]]
        taken = next((s for s in slots if not self._held(seat_key(i, s["x"], s["z"], ix))), None)
        if taken is not None:
            return {"b": ix, "i": i, "x": taken["x"], "z": taken["z"], "desk": taken["desk"], "key": seat_key(i, taken["x"], taken["z"], ix)}
        h = hash_str(o["occ"])
        b = slots[h % len(slots)]
        return {"b": ix, "i": i, "x": b["x"] + ((h % 7) - 3) * 0.25, "z": b["z"] + ((h % 5) - 2) * 0.3, "desk": False, "key": "free:" + o["occ"]}

    def _wait(self, o: dict) -> dict | None:
        if not o.get("wait"):
            return None
        B = self._bld(o.get("b"))
        i = next((L["i"] for L in B["levels"] if L["id"] == o.get("f")), -1) if o.get("f") else -1
        if i < 0 or not any(r["i"] == i for r in B["room_order"]):
            return None
        x, z = slot_point(o["wait"].get("k"), wait_rect(B))
        return {"b": self.B.index(B), "i": i, "x": x, "z": z, "desk": False, "wait": True, "key": "wait:" + o["occ"]}

    def place(self, o: dict) -> dict | None:
        """Seat one occupant view (``occ``, ``slug``, ``state``, ``b``, ``f``, ``spot``, ``wait``): where it is drawn, or ``None``
        when the browser would not draw it (no home desk). ``kind``: ``lounge`` (a huddle seat), ``wait`` (a waiting slot) or ``desk``."""
        if o["slug"] not in self.homes:
            return None
        seat = self._wait(o) or self._placed(o) or self._alloc(o["slug"], o["occ"])
        self.roster[o["occ"]] = {"slug": o["slug"], "key": seat["key"]}
        if not seat.get("wait"):
            self.taken[seat["key"]] = o["occ"]
        out = {"kind": "wait" if seat.get("wait") else "desk", "b": seat["b"], "i": seat["i"], "x": seat["x"], "z": seat["z"], "desk": seat["desk"]}
        sp = o.get("spot") if o.get("state") == "idle" else None
        if isinstance(sp, dict):
            B = self.B[seat["b"]]
            pt = lounge_point(B, sp, self.ring)
            if pt is not None:
                out.update(kind="lounge", i=B["top"], x=pt[0], z=pt[1], desk=False)
        return out
