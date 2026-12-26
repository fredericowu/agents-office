"""The waiting room as server state: which session holds which waiting slot on a floor (design office-need-human-floor-v1).

A session whose placement came from a rule with a ``state`` matcher (it waits on a human) holds a numbered slot on the floor
that rule names, and every occupant view and event carries ``wait = {k}`` while it does. No desk is used, so there is no
upper bound: ``take`` always gives the lowest free index. The browser turns the index into a point on the floor from its own
copy of the world structure, the same way it does for lounge seats. Pure: no IO, no clock.
"""

from __future__ import annotations


class Waiting:
    """Slot book per (building, floor): ``take`` / ``release`` by occupant key."""

    def __init__(self) -> None:
        self._rooms: dict[tuple[str, str], list[str | None]] = {}   # (building, floor) -> slot index -> key | None
        self._held: dict[str, tuple[str, str, int]] = {}            # key -> (building, floor, k)

    def clear(self) -> None:
        self._rooms.clear()
        self._held.clear()

    def take(self, building: str, floor: str, key: str) -> int:
        """The slot of ``key`` on that floor (kept if it already holds one there), else the lowest free index."""
        held = self._held.get(key)
        if held is not None:
            if held[:2] == (building, floor):
                return held[2]
            self.release(key)
        room = self._rooms.setdefault((building, floor), [])
        k = room.index(None) if None in room else len(room)
        if k == len(room):
            room.append(key)
        else:
            room[k] = key
        self._held[key] = (building, floor, k)
        return k

    def release(self, key: str) -> bool:
        s = self._held.pop(key, None)
        if s is None:
            return False
        room = self._rooms.get(s[:2])
        if room and s[2] < len(room) and room[s[2]] == key:
            room[s[2]] = None
            while room and room[-1] is None:   # trailing holes carry nothing
                room.pop()
        return True

    def rename(self, old: str, new: str) -> None:
        s = self._held.pop(old, None)
        if s is None:
            return
        self._held[new] = s
        room = self._rooms.get(s[:2])
        if room and s[2] < len(room) and room[s[2]] == old:
            room[s[2]] = new

    def transfer(self, old: str, new: str) -> None:
        """``new`` takes over the slot of ``old``."""
        if old != new and old in self._held:
            self.release(new)   # a newcomer that already took a slot of its own gives it back: it inherits this one
            self.rename(old, new)

    def slot(self, key: str) -> dict | None:
        s = self._held.get(key)
        return None if s is None else {"k": s[2]}

    def keys(self) -> set[str]:
        return set(self._held)
