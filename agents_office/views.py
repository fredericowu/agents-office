"""One projection of the office per distinct set of visible buildings.

The reducer stays the single global state machine and stamps what it emits with private fields (``_b`` the building of
the occupant, ``_tb`` of the target, ``_lb`` the building a relocation left, ``_ub`` of a reused seat). A ``View``
decides, from those stamps alone, what a viewer of its set may be told, and builds every outgoing frame from a literal
allowlist of public keys, so a stamp (or any field the reducer grows later) can never be serialised by accident.

A view owns its sequence, its ring of 500 frames, its roster set and its shipped counter, so a restricted viewer's
numbers count only what it was sent: no gap in ``seq`` stands for a hidden event. The full view (``buildings is None``)
is the same class with every building visible, so there is one code path to test.

A cursor is ``c1.<view id>.<n>``. The view id hashes the tenant, the visible set and the access revision, so it is the
same on every worker and changes on any access edit; ``n`` counts only the frames this view was sent. The credential
picks the view, the cursor only indexes inside it: a cursor of another view, revision, tenant or the old numeric form
resolves to nothing and the caller gets one snapshot of its own view.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from collections import deque
from typing import Any, Protocol

from .reducer import ACTIVE, RING_SIZE, SNAPSHOT_VERSION, _key

# The only keys an outgoing event may carry. A new reducer field is not sent until someone lists it here.
PUBLIC_EVENT_KEYS = ("id", "seq", "t_ms", "type", "agent", "target", "task", "tool", "text", "state", "runs", "occ", "stag",
                     "target_occ", "target_stag", "b", "f", "reuses", "quiet", "from", "spot", "wait", "fx")
PUBLIC_OCCUPANT_KEYS = ("occ", "slug", "stag", "state", "runs", "task", "tool", "b", "f", "spot", "wait")
# One other player as a viewer sees it (players frame). A scoped view gets none of ``name`` / ``role``. Never the sub, the client block, the access
# role, the block / mute times or the camera target: a new stored field is not sent until someone lists it here.
PUBLIC_PLAYER_KEYS = ("id", "name", "role", "view", "mode", "b", "f", "x", "y", "z", "heading", "at")
SCOPED_PLAYER_DROP = ("name", "role")
MAX_PLAYERS_FRAME = 32
PUBLIC_STAT_KEYS = ("runs_active", "wakeups_armed", "supervising", "waiting_human", "waiting_overflow", "present", "shipped")
PUBLIC_QUEUE_KEYS = ("occ", "kind", "since", "stale", "busy")   # no question id, no text: this wire also feeds restricted viewers
RECENT = 30
HIDDEN_TARGET_TEXT = "Thinking it over"   # the fixed phrase of a call into a building the viewer cannot see


class ViewAuth(Protocol):
    """Turns one request into the ``Access`` that decides which buildings it may see.

    An async callable: ``await auth(request)`` returns an ``agents_office.access.Access``, or raises ``fastapi.HTTPException(404)``
    for a caller that gets nothing at all. A host has exactly one implementation and one place that calls it: the hosted app's
    ``resolve`` (identity, keys, memberships) and, for the local app, ``agents_office.local.build_local_app``.
    """

    async def __call__(self, request: Any) -> Any: ...


def view_id(tenant: str, buildings: frozenset | None, rev: int) -> str:
    key = "*" if buildings is None else ",".join(sorted(buildings))
    return hashlib.sha256(f"{tenant}\0{key}\0{rev}".encode()).hexdigest()[:16]


def _public_event(ev: dict) -> dict:
    return {k: ev[k] for k in PUBLIC_EVENT_KEYS if k in ev}


class View:
    def __init__(self, tenant: str, buildings: frozenset | None, rev: int):
        self.buildings = buildings
        self.vid = view_id(tenant, buildings, rev)
        # The id is the same on every worker; the history is not (each instance counts its own frames). The epoch belongs to this
        # instance alone, so a cursor of another worker's view, or of this view before it was recreated, resolves to a snapshot.
        self.epoch = secrets.token_hex(4)
        self.seq = 0
        self.base_seq = 0
        self.ring: deque[dict] = deque(maxlen=RING_SIZE)
        self.roster: set[str] = set()   # restricted views only: agents that had a visible occupant since this view started
        self.shipped = 0
        self.last_stats: dict | None = None
        self.last_queue: list[dict] | None = None
        self.used = time.monotonic()

    # ---------------------------------------------------------------- visibility

    def vis(self, building) -> bool:
        return self.buildings is None or (building is not None and building in self.buildings)

    # ---------------------------------------------------------------- cursors

    def cursor(self, n: int | None = None) -> str:
        return f"c1.{self.vid}.{self.epoch}.{self.seq if n is None else n}"

    def _parse(self, cursor) -> int | None:
        if not isinstance(cursor, str):
            return None
        parts = cursor.split(".")
        if len(parts) != 4 or parts[0] != "c1" or parts[1] != self.vid or parts[2] != self.epoch:
            return None
        if not (parts[3].isascii() and parts[3].isdecimal()) or len(parts[3]) > 15:
            return None
        return int(parts[3])

    def since(self, cursor) -> list[dict] | None:
        """Frames after ``cursor`` if this view's ring still holds them all, else ``None`` (the caller gets a snapshot)."""
        n = self._parse(cursor)
        if n is None or n < self.base_seq or n > self.seq:
            return None
        if n == self.seq:
            return []
        if not self.ring or self.ring[0]["seq"] > n + 1:
            return None
        return [dict(e, cursor=self.cursor(e["seq"])) for e in self.ring if e["seq"] > n]

    def rebase(self) -> None:
        """Start a new cursor epoch without dropping state: every cursor from before it resolves to a snapshot."""
        self.seq += 1
        self.base_seq = self.seq
        self.ring.clear()

    def _push(self, pub: dict) -> dict:
        self.seq += 1
        pub["seq"], pub["id"] = self.seq, f"live-{self.seq}"
        if pub.get("type") == "task_done":
            self.shipped += 1
        self.ring.append(pub)
        return dict(pub, cursor=self.cursor())

    # ---------------------------------------------------------------- events

    def queue(self, r) -> list[dict]:
        """The waiting list through the allowlist, entries of occupants this view can see."""
        return [{k: e[k] for k in PUBLIC_QUEUE_KEYS} for e in r._queue() if self.vis(e["_b"])]

    def _held_queue(self, r) -> list[dict]:
        self.last_queue = self.queue(r)   # a delta that repeats what the snapshot carried is not sent
        return self.last_queue

    def _project(self, ev: dict) -> list[dict]:
        if ev["type"] == "queue":
            return [{"type": "queue", "t_ms": 0,
                     "queue": [{k: e[k] for k in PUBLIC_QUEUE_KEYS} for e in ev["queue"] if self.vis(e["_b"])]}]
        pub = _public_event(ev)
        if self.buildings is None:
            return [pub]
        vis, b = self.vis, ev.get("_b")
        base = {"agent": ev["agent"], "occ": ev["occ"], "stag": ev["stag"], "t_ms": 0}
        if ev["type"] == "relocate":
            left_vis, now_vis = vis(ev.get("_lb")), vis(b)
            if left_vis and now_vis:
                return [pub]
            if left_vis:   # reads as a session ending
                return [{**base, "type": "agent_home", "text": "Heads home"}]
            if now_vis:    # reads as a session arriving, then its state
                return [{**base, "type": "agent_spawn", "text": "Arrives", "b": ev["b"], "f": ev["f"],
                         **{k: ev[k] for k in ("spot", "wait") if k in ev}},
                        {**base, "type": "sync", "text": "Session updated", "state": ev.get("state"), "runs": ev.get("runs"),
                         **({"wait": ev["wait"]} if "wait" in ev else {})}]
            return []
        if not vis(b):
            return []
        if ev.get("target") and not vis(ev.get("_tb")):   # a call into a hidden building: the target-less form
            return [{**base, "type": "thinking", "text": HIDDEN_TARGET_TEXT, "state": ev.get("state"), "runs": ev.get("runs")}]
        if "reuses" in pub and not vis(ev.get("_ub")):
            del pub["reuses"]
        return [pub]

    def ingest(self, ev: dict, build_snapshot) -> list[tuple[str, dict]]:
        """The frames this view sends for one reducer event. A roster that grows is announced the way the client already
        handles a roster change: with a fresh snapshot, not a delta."""
        pubs = self._project(ev)
        if not pubs:
            return []
        if ev["type"] == "queue":   # whole-list replacement: nothing to send when this view's slice did not change
            if pubs[0]["queue"] == self.last_queue:
                return []
            self.last_queue = pubs[0]["queue"]
        if self.buildings is not None:
            named = {p["agent"] for p in pubs if p.get("agent")} | {p["target"] for p in pubs if p.get("target")}
            if not named <= self.roster:
                self.roster |= named
                self.rebase()
                return [("snapshot", build_snapshot(self))]
        return [("delta", self._push(p)) for p in pubs]

    # ---------------------------------------------------------------- snapshot and stats

    def _visible_occupants(self, r) -> list[dict]:
        return [o for o in sorted(r.occupants.values(), key=lambda o: o["arrival"]) if self.vis(o.get("b"))]

    def snapshot(self, hub) -> dict:
        r = hub.reducer
        occs = [o for o in self._visible_occupants(r) if o["slug"] in r.roster]
        if self.buildings is None:
            slugs = sorted(r.roster)
        else:
            self.roster |= {o["slug"] for o in occs}
            slugs = sorted(s for s in self.roster if s in r.roster)
        agents = [{k: r.roster[s][k] for k in ("slug", "name", "group", "color", "kind", "cli") if k in r.roster[s]} for s in slugs]
        used = {a["group"] for a in agents}
        groups = [g for g in sorted(r.groups.values(), key=lambda g: g["slug"]) if self.buildings is None or g["slug"] in used]
        snap = {
            "version": SNAPSHOT_VERSION,
            "seq": self.seq,
            "cursor": self.cursor(),
            "groups": [{"slug": g["slug"], "name": g["name"]} for g in groups],
            "agents": agents,
            "occupants": [{k: v for k, v in r._occupant_view(o).items() if k in PUBLIC_OCCUPANT_KEYS} for o in occs],
            "stats": self.stats(hub),
            "queue": self._held_queue(r),
            "recent": [dict(e) for e in list(self.ring)[-RECENT:] if e.get("type") != "queue"],
            "source": "live",
        }
        if hub.world_rev is not None:
            snap["world"] = {"rev": hub.world_rev}
            if self.buildings is not None:
                snap["world"]["view"] = self.vid   # the structure of a restricted viewer depends on its view, not on the revision alone
        self.last_stats = snap["stats"]   # the snapshot carries them: a stats frame follows only when they change
        return snap

    def stats(self, hub) -> dict:
        r = hub.reducer
        tailed, untailed = hub.tail_counts(self)
        if self.buildings is None:
            base = r.stats()
        else:
            occs = self._visible_occupants(r)
            keys, agents = {o["key"] for o in occs}, {o["slug"] for o in occs}
            occ_ids = {o["occ"] for o in occs}
            waiting = [e for e in self.queue(r) if e["occ"] in occ_ids]
            base = {
                "runs_active": sum(1 for x in r.runs.values() if x["status"] in ACTIVE and _key(x) in keys),
                "wakeups_armed": sum(1 for w in r.wakeups.values() if w["kind"] != "supervision" and w["agent"] in agents),
                "supervising": sum(1 for w in r.wakeups.values() if w["kind"] == "supervision" and w["agent"] in agents),
                "waiting_human": len(waiting),   # the same rule as the full view, over the occupants this view can see
                "waiting_overflow": False,   # the cap is global: it cannot be established for the visible buildings alone
                "present": len(occs),
                "shipped": self.shipped,
            }
        out = {k: base[k] for k in PUBLIC_STAT_KEYS}
        out.update(tailed=tailed, untailed=untailed)
        return out

    def roster_slugs(self, r) -> set[str] | None:
        """Agents this view may name (``None`` = all): the sticky set plus whoever is visible now."""
        if self.buildings is None:
            return None
        return self.roster | {o["slug"] for o in self._visible_occupants(r)}


def eligible_players(rows: list[dict], now: float, online_s: float) -> list[dict]:
    """The stored players that may be drawn at all: online, a real tab (source ``live``), not blocked. Newest sample first."""
    out = [r for r in rows if now - r.get("last_seen", 0) <= online_s and r.get("source") == "live" and not r.get("blocked_until", 0) > now]
    out.sort(key=lambda r: (-r["last_seen"], r["player_id"]))
    return out


def public_player(row: dict, scoped: bool) -> dict:
    st = row.get("state") or {}
    pos = st.get("position") or {}
    full = {"id": row.get("person") or row["player_id"], "name": row.get("name"), "role": row.get("role"), "view": st.get("view"), "mode": st.get("mode"),
            "b": pos.get("building"), "f": pos.get("floor"), "x": pos.get("x"), "y": pos.get("y"), "z": pos.get("z"),
            "heading": st.get("heading"), "at": row["last_seen"]}
    return {k: full[k] for k in PUBLIC_PLAYER_KEYS if not (scoped and k in SCOPED_PLAYER_DROP)}


def public_players(rows: list[dict], buildings: frozenset | None, own_id: str = "", own_person: str = "") -> list[dict]:
    """What one subscription may see of ``rows`` (already ``eligible_players``): never itself, only players that report a position,
    and for a scoped view (``buildings`` is a set) only those inside its buildings, without name or role. One entry per PERSON (an account
    with two tabs is one avatar; ``rows`` are newest first, so the freshest tab speaks for it); the id on the wire is the person id."""
    out, seen = [], set()
    for r in rows:
        who = r.get("person") or r["player_id"]
        if (own_id and r["player_id"] == own_id) or (own_person and who == own_person) or who in seen:
            continue
        pos = (r.get("state") or {}).get("position")
        if not isinstance(pos, dict):
            continue
        if buildings is not None and pos.get("building") not in buildings:
            continue
        seen.add(who)
        out.append(public_player(r, buildings is not None))
        if len(out) >= MAX_PLAYERS_FRAME:
            break
    return out
