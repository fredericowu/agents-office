"""The hub's side of the synchronized world: the world clock and the ambient frames (design office-sync-players-v1, section 2).

Kept out of ``hub.py`` on purpose (the hub is large and shared with other slices): the hub holds one ``AmbientFeed`` and calls
four small seams, ``now_ms``/``seed`` for the status frame, ``frames_for`` after a snapshot, ``tick`` on its own loop.

The plan comes from ``ambient.plan``, a pure function, so two workers with the same lounge produce the same frame with nothing
shared between them. A frame is sent one slot ahead, outside every view's ring and without a sequence number: a tab that
misses one only misses one 10 s slot of small talk, never state, so nothing is replayed for it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from . import ambient, lounge as lounge_mod

if TYPE_CHECKING:  # pragma: no cover
    from .hub import Hub   # never imported at runtime


class AmbientFeed:
    def __init__(self, hub: "Hub"):
        self.hub = hub
        self.sent_slot = -1   # the newest slot a frame was pushed for, so each slot goes out once
        self._plans: dict[int, dict] = {}   # slot -> the frame as first planned; every viewer of a slot gets this one

    # ---------------------------------------------------------------- clock and seed

    def now_ms(self) -> int:
        return int(self.hub._clock() * 1000)

    def seed(self) -> str:
        return ambient.seed_for(self.hub.tenant, self.hub.heartbeat_workspace() or "")

    # ---------------------------------------------------------------- plan

    def _summary(self) -> dict:
        r = self.hub.reducer
        world = r.world
        floors = {b: len(fl) for b, fl in world.buildings.items()} if world is not None else {}
        return lounge_mod.summary(r.lounge, floors)

    def frame(self, slot: int) -> dict:
        """The plan of ``slot``, computed once. The lounge changes while a slot is already published, and a tab ignores a second
        frame for a slot it holds, so a viewer connecting later must get the frame the others got, empty or not."""
        fr = self._plans.get(slot)
        if fr is None:
            talk = self.hub.reducer.behavior["talk"]   # the tenant's own tables: the plan draws indexes from their lengths
            fr = self._plans[slot] = ambient.frame(self.seed(), slot, self._summary(), len(talk["lines"]), len(talk["reactions"]))
            for old in [k for k in self._plans if k < slot - 2]:
                del self._plans[old]
        return fr

    def frames_for(self, view, slots: tuple[int, ...] | None = None) -> list[dict]:
        """What a connecting viewer gets after its snapshot: the current and the next slot, through its visibility rule."""
        if view is None or not self.hub.tenant:
            return []
        cur = ambient.slot_of(self.now_ms())
        out = []
        for s in slots or (cur, cur + 1):
            fr = self.frame(s)
            proj = fr if view.buildings is None else ambient.project(fr, view.vis)
            if proj and proj["events"]:
                out.append(proj)
        return out

    def tick(self) -> None:
        """On the hub's own loop: when the next slot has not gone out yet, plan it and hand it to every view's subscribers."""
        hub = self.hub
        if not hub.tenant or not hub._subs:
            return
        nxt = ambient.slot_of(self.now_ms()) + 1
        if nxt <= self.sent_slot:
            return
        self.sent_slot = nxt
        fr = self.frame(nxt)
        if not fr["events"]:
            return
        for view in list(hub._views.values()):
            proj = fr if view.buildings is None else ambient.project(fr, view.vis)
            if proj and proj["events"]:
                hub._deliver(view, [("ambient", proj)])

    def reset(self) -> None:
        self.sent_slot = -1
        self._plans.clear()
