"""The discrete ambient life of the office, decided by the backend (design office-sync-players-v1, section 2.3).

``plan(seed, slot, summary)`` is a pure function: the same three inputs give the same events on every worker, with no leader and
no store. A slot is ``SLOT_MS`` of world time (the server's UTC clock in ms). The hub sends the plan one slot ahead as an
``ambient`` frame, so a tab starts each action at its own ``at`` (world ms) and every viewer sees the same lift trips and the
same small talk at the same moment. The browser only plays what it receives; it never chooses.

Events (``k`` names the kind; every ``at`` is an absolute world time in ms):

* ``lift_trip``  ``{b, shaft, to, at}``: an idle elevator car of building ``b`` goes to floor index ``to``.
* ``talk``       ``{b, huddle, speaker, listener, phrase, reply, at}``: in a rooftop huddle the seat ``speaker`` says phrase number
  ``phrase`` and, ``talk.turn_ms / 2`` (the world file's, played by the browser) later, ``listener`` answers with reaction number ``reply``. Seats are the lounge seat indexes
  of ``lounge.py``; phrases are indexes into the world file's ``behavior.talk`` tables (the plan draws from their lengths), never text.

Effects of a real event (confetti, sparks, smoke) are not planned: the browser seeds each burst from the event's own id, which every
viewer receives, so every tab draws the same one.

The ``summary`` is ``{building id: {"floors": n, "huddles": {huddle: [occupied seats]}}}`` (``lounge.summary``). Pure: no IO, no clock.
"""

from __future__ import annotations

import hashlib
from typing import Any, Callable

SLOT_MS = 10_000
SHAFTS = 2                 # lift cars per building
LIFT_CHANCE = 0.55         # per car per slot: an idle car makes a trip about every 3-9 s in the old browser code
TALK_BEATS = (0, 5_000)    # offsets of the two exchanges a huddle has in one slot


def seed_for(tenant: str, workspace: str) -> str:
    """First 8 hex of sha256(tenant, workspace, "ambient-v1"): the same on every worker and every viewer of this workspace."""
    return hashlib.sha256(f"{tenant}\0{workspace}\0ambient-v1".encode()).hexdigest()[:8]


class _Rng:
    """Deterministic draws for one (seed, slot, tag): sha256 blocks read 4 bytes at a time."""

    def __init__(self, seed: str, slot: int, tag: str):
        self._base = f"{seed}\0{slot}\0{tag}".encode()
        self._block = b""
        self._n = 0
        self._i = 0

    def _u32(self) -> int:
        if self._i + 4 > len(self._block):
            self._block = hashlib.sha256(self._base + self._n.to_bytes(4, "big")).digest()
            self._n += 1
            self._i = 0
        v = int.from_bytes(self._block[self._i:self._i + 4], "big")
        self._i += 4
        return v

    def unit(self) -> float:
        return self._u32() / 4294967296

    def below(self, n: int) -> int:
        return self._u32() % n if n > 0 else 0


def slot_of(world_ms: int | float) -> int:
    return int(world_ms // SLOT_MS)


def plan(seed: str, slot: int, summary: dict[str, Any], phrases: int | None = None, reactions: int | None = None) -> list[dict]:
    """Every ambient event that starts inside ``slot``, ordered by ``at`` then building. ``phrases`` / ``reactions``: how many lines
    the tenant's ``behavior.talk`` holds (the world defaults when not given)."""
    if phrases is None or reactions is None:
        from . import world as world_mod   # late: keeps this module cheap to import
        talk = world_mod.BEHAVIOR_DEFAULTS["talk"]
        phrases = len(talk["lines"]) if phrases is None else phrases
        reactions = len(talk["reactions"]) if reactions is None else reactions
    start = slot * SLOT_MS
    out: list[dict] = []
    for b in sorted(summary):
        info = summary[b] or {}
        floors = int(info.get("floors") or 0)
        if floors > 0:
            for shaft in range(SHAFTS):
                r = _Rng(seed, slot, f"lift\0{b}\0{shaft}")
                if r.unit() < LIFT_CHANCE:
                    out.append({"k": "lift_trip", "b": b, "shaft": shaft, "to": r.below(floors),
                                "at": start + r.below(SLOT_MS - 1_000)})
        for h in sorted(info.get("huddles") or {}):
            seats = sorted(info["huddles"][h])
            n = len(seats)
            if n < 2:
                continue
            for beat, off in enumerate(TALK_BEATS):
                r = _Rng(seed, slot, f"talk\0{b}\0{h}\0{beat}")
                si = r.below(n)
                li = (si + 1 + r.below(n - 1)) % n
                out.append({"k": "talk", "b": b, "huddle": int(h), "speaker": seats[si], "listener": seats[li],
                            "phrase": r.below(phrases), "reply": r.below(reactions), "at": start + off + (int(h) * 370) % 1_500})
    out.sort(key=lambda e: (e["at"], e["b"], e["k"]))
    return out


def frame(seed: str, slot: int, summary: dict[str, Any], phrases: int | None = None, reactions: int | None = None) -> dict:
    return {"slot": slot, "start": slot * SLOT_MS, "events": plan(seed, slot, summary, phrases, reactions)}


def project(fr: dict, visible: Callable[[Any], bool]) -> dict | None:
    """The frame as a restricted view may see it: only the events of buildings it can see (``None`` when nothing is left).

    Built from the two public keys of the frame and a fixed key list per event kind, so a field added to ``plan`` later is not
    sent to a restricted viewer until it is listed here (the same rule as ``views.PUBLIC_*``).
    """
    events = [{k: e[k] for k in _PUBLIC[e["k"]]} for e in fr["events"] if visible(e["b"])]
    return {"slot": fr["slot"], "start": fr["start"], "events": events} if events else None


_PUBLIC = {
    "lift_trip": ("k", "b", "shaft", "to", "at"),
    "talk": ("k", "b", "huddle", "speaker", "listener", "phrase", "reply", "at"),
}
