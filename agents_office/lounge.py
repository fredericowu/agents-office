"""The rooftop lounge as server state: which idle session sits in which huddle seat.

The browser used to allocate these seats in arrival order, so a tab that joined from a snapshot could seat people differently
from one that watched them arrive (design office-sync-players-v1, section 2.4). The reducer now owns the allocation and every
idle occupant carries ``spot = {h, k}`` (huddle index, seat index in the huddle). The browser derives the coordinates from its
own copy of the world structure, exactly as it did for the seat it picked itself.

The preferred group size by huddle index comes from the world file (``behavior.lounge.sizes``). The rules are the ones ``frontend/app.js`` ``takeSlot`` applied, so the picture does not change: fill a huddle that has someone
in it up to its preferred size, else open an empty one, else (every roof huddle is open) top up any huddle, else grow past the
back of the file's huddles in groups of four. Pure: no IO, no clock.
"""

from __future__ import annotations

from typing import Any

MAX_SEATS = 4
OVERFLOW_CAP = 4                    # a group past the roof's own huddles takes four


def huddle_caps(doc: dict | None) -> dict[str, list[int]]:
    """Seats per roof huddle, in file order, for each building of a world document (``{building id: [seats, ...]}``).

    The roof is the building's last floor and a huddle is an object whose type gives ``idle`` (``frontend/layout.js``
    ``buildModel`` reads the same two things). A type the document cannot resolve counts for nothing.
    """
    out: dict[str, list[int]] = {}
    if not isinstance(doc, dict):
        return out
    try:   # the type lookup lives with the validator; import late, world.py is large and this module must stay cheap to test
        from . import world as world_mod
        ctx = world_mod._Ctx(doc, world_mod.Report())
    except Exception:  # noqa: BLE001 - no resolver: every building simply has no named huddle
        return out
    for b in doc.get("buildings") or []:
        if not isinstance(b, dict) or not isinstance(b.get("id"), str):
            continue
        floors = [f for f in (b.get("floors") or []) if isinstance(f, dict)]
        caps: list[int] = []
        for o in (floors[-1].get("objects") or []) if floors else []:
            t = ctx.type_of(o.get("type")) if isinstance(o, dict) else None
            if isinstance(t, dict) and t.get("gives") == "idle":
                try:
                    n = int(t.get("seats") or MAX_SEATS)
                except (TypeError, ValueError):
                    n = MAX_SEATS
                caps.append(max(1, min(MAX_SEATS, n)))
        out[b["id"]] = caps
    return out


class Lounge:
    """Seat book of every building: ``take`` / ``release`` by occupant key."""

    def __init__(self) -> None:
        from . import world as world_mod   # late: world.py imports placement, which imports this module
        self.sizes: list[int] = list(world_mod.BEHAVIOR_DEFAULTS["lounge"]["sizes"])   # preferred group size by huddle index, until a world installs its own
        self.caps: dict[str, list[int]] = {}
        self._rooms: dict[str, list[list[str | None]]] = {}   # building -> huddle -> [key | None] * 4
        self._held: dict[str, tuple[str, int, int]] = {}      # key -> (building, huddle, seat)

    def clear(self) -> None:
        self._rooms.clear()
        self._held.clear()

    def set_caps(self, caps: dict[str, list[int]], sizes: list[int] | None = None) -> None:
        """A new world: the huddles may have moved, so every seat is given up. The caller seats the idle ones again.
        ``sizes``: the world's ``behavior.lounge.sizes`` (kept as it was when not given)."""
        self.caps = dict(caps)
        if sizes:
            self.sizes = [int(n) for n in sizes]
        self.clear()

    def spot(self, key: str) -> dict | None:
        s = self._held.get(key)
        return None if s is None else {"h": s[1], "k": s[2]}

    def building_of(self, key: str) -> str | None:
        s = self._held.get(key)
        return None if s is None else s[0]

    def _cap(self, building: str, h: int) -> int:
        caps = self.caps.get(building) or []
        return caps[h] if h < len(caps) else OVERFLOW_CAP

    def take(self, building: str, key: str) -> dict:
        """The seat of ``key`` in ``building`` (kept if it already holds one there)."""
        held = self._held.get(key)
        if held is not None:
            if held[0] == building:
                return {"h": held[1], "k": held[2]}
            self.release(key)
        rooms = self._rooms.setdefault(building, [])
        n_file = len(self.caps.get(building) or [])
        occ = lambda i: sum(1 for x in rooms[i] if x is not None)   # noqa: E731
        h = next((i for i in range(len(rooms)) if 0 < occ(i) < min(self._cap(building, i), self.sizes[i % len(self.sizes)])), -1)
        if h < 0:
            h = next((i for i in range(len(rooms)) if occ(i) == 0), -1)
        if h < 0 and len(rooms) >= n_file:   # every roof huddle is open: grow the groups
            h = next((i for i in range(len(rooms)) if occ(i) < self._cap(building, i)), -1)
        if h < 0:
            h = len(rooms)
            rooms.append([None] * MAX_SEATS)
        k = rooms[h].index(None)
        rooms[h][k] = key
        self._held[key] = (building, h, k)
        return {"h": h, "k": k}

    def release(self, key: str) -> bool:
        s = self._held.pop(key, None)
        if s is None:
            return False
        rooms = self._rooms.get(s[0])
        if rooms and s[1] < len(rooms) and rooms[s[1]][s[2]] == key:
            rooms[s[1]][s[2]] = None
        return True

    def rename(self, old: str, new: str) -> None:
        s = self._held.pop(old, None)
        if s is None:
            return
        self._held[new] = s
        rooms = self._rooms.get(s[0])
        if rooms and s[1] < len(rooms) and rooms[s[1]][s[2]] == old:
            rooms[s[1]][s[2]] = new

    def transfer(self, old: str, new: str) -> None:
        """``new`` takes over the seat of ``old`` (a newcomer reusing an idle session's character)."""
        if old != new:
            self.rename(old, new)

    def keys(self) -> set[str]:
        return set(self._held)

    def huddles(self, building: str) -> dict[int, list[int]]:
        """Occupied seat indexes per huddle with at least two sitting (the ones that can talk), ascending."""
        out: dict[int, list[int]] = {}
        for h, room in enumerate(self._rooms.get(building) or []):
            seated = [k for k, x in enumerate(room) if x is not None]
            if len(seated) >= 2:
                out[h] = seated
        return out

    def buildings(self) -> list[str]:
        return sorted(self._rooms)


def summary(lounge: Lounge, floors: dict[str, int]) -> dict[str, Any]:
    """The world summary ``ambient.plan`` reads: per building its floor count and the huddles that can talk."""
    names = sorted(set(floors) | set(lounge.buildings()))
    return {b: {"floors": int(floors.get(b, 0)), "huddles": lounge.huddles(b)} for b in names}
