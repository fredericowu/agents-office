"""The core hub: subscribers, views, the tick loop and the loop tail, fed by one or more ``Source`` objects.

A ``Source`` turns some upstream (the Agents Platform poll, a push ingest) into reducer calls through a ``ReducerPort``. The hub
owns everything that does not depend on where the records came from: the views and their cursors, fan-out to subscribers, the
world version, the ambient clock, and the loop tail that runs once every source has fed (prime, sweep, drain, fan-out).

Lifecycle: the loop starts on the first subscriber (or ``wake()``) and stops ``IDLE_STOP_S`` after the last viewer left, but only
when every source ``needs_viewer``. A push source does not, so a hub fed by pushes keeps its state while nobody watches.

Nothing here knows the Agents Platform, the access documents or the play channel: the hosted ``OfficeHub`` subclass adds those
through the hooks ``_pre_tick``, ``_extra_ticks``, ``_status_extra``, ``_on_flush``, ``_on_world_doc`` and ``_viewers``.
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Iterable, Protocol, runtime_checkable

from . import placement, sanitize
from . import scope as scope_mod
from .ambient_feed import AmbientFeed
from .reducer import Reducer
from .scope import Scope
from .views import View

log = logging.getLogger("agents_office.hub")

TICK_S = 2.0
IDLE_STOP_S = 60.0
QUEUE_MAX = 2000
MAX_VIEWS = 32            # distinct visible sets kept at once (one projection each)
ID_PATTERN = r"^[A-Za-z0-9_.:-]{1,64}$"   # the id charset and length every route accepts
ID_MAX = 64
PUSH_PREFIX = "cc:"       # ids and slugs a push source mints: never collide with a platform id


class SourceError(Exception):
    """The upstream could not be read this tick (unreachable, a bad answer). The hub shows ``down`` and tries again next tick."""


class SourceAuthError(SourceError):
    """The upstream refused the credential. The hub shows ``unauthorized``."""


@runtime_checkable
class Source(Protocol):
    """One upstream of the hub.

    ``feed`` returns True when it fed the reducer this tick (the loop tail then runs), False when it had nothing to feed; it raises
    ``SourceAuthError`` or ``SourceError``. ``state`` is the upstream state to show after a False return ("" leaves it as is).
    ``needs_viewer`` says the source only runs for a viewer (a poll that costs the upstream), so the hub may stop without one.
    A source that holds occupants (a push source with open sessions) returns True on its first feed and on every tick while it
    holds them, so the loop tail (idle sessions go home, lingering ends clear) keeps running.
    ``reset`` drops what the source keeps for the reducer (another tenant); ``tail_counts`` is (tailed, untailed) runs.
    """

    name: str
    needs_viewer: bool
    state: str

    async def feed(self, port: "ReducerPort", now: float) -> bool: ...

    def reset(self) -> None: ...

    def tail_counts(self) -> tuple[int, int]: ...


def push_id(raw: Any) -> str:
    """The id (or slug) a push source uses for ``raw``: ``cc:`` prefixed, inside ``ID_PATTERN``. Idempotent; an id that had to be
    cleaned or cut keeps a readable head and a hash of the raw id, so two raw ids never collide on one push id."""
    if not isinstance(raw, str):
        return ""
    body = raw[len(PUSH_PREFIX):] if raw.startswith(PUSH_PREFIX) else raw
    clean = sanitize.ident(body, max_len=10_000)
    if not clean:
        return ""
    room = ID_MAX - len(PUSH_PREFIX)
    if clean != body or len(clean) > room:   # cleaned or cut: the hash keeps two raw ids from landing on one id
        digest = hashlib.sha256(body.encode()).hexdigest()[:12]
        clean = f"{clean[: room - len(digest) - 1]}-{digest}"
    return PUSH_PREFIX + clean


class _Merge:
    """What each source last said about the roster, the questions and the wakeups, kept across ticks: a source reports on its own
    schedule, so another source's last answer must still count."""

    def __init__(self) -> None:
        self.rosters: dict[str, tuple[list, list, list]] = {}
        self.questions: dict[str, tuple[list, bool]] = {}
        self.wakeups: dict[str, list] = {}
        self.roster_changed = False
        self.version = 0

    def clear(self) -> None:
        self.rosters.clear()
        self.questions.clear()
        self.wakeups.clear()


class ReducerPort:
    """A source's handle on the reducer. ``set_roster``, ``apply_questions`` and ``apply_wakeups`` merge with what the other sources
    said (rows concatenated in source order, ``complete`` AND-ed) and apply the merge at once; everything else goes straight to
    ``reducer``. With one source every call reaches the reducer unchanged."""

    def __init__(self, reducer: Reducer, name: str, merge: _Merge):
        self.reducer = reducer
        self.name = name
        self._m = merge

    def set_roster(self, agents: list[dict], groups: list[dict], workflows: list[dict]) -> bool:
        self._m.rosters[self.name] = (agents, groups, workflows)
        parts = list(self._m.rosters.values())
        changed = self.reducer.set_roster([a for p in parts for a in p[0]], [g for p in parts for g in p[1]],
                                          [w for p in parts for w in p[2]])
        self._m.roster_changed = self._m.roster_changed or changed
        return changed

    def apply_questions(self, rows: list[dict], complete: bool = True, dismissed: frozenset = frozenset(),
                        answered: frozenset = frozenset()) -> None:
        self._m.questions[self.name] = (rows, complete)
        parts = list(self._m.questions.values())
        self.reducer.apply_questions([q for p in parts for q in p[0]], all(p[1] for p in parts),
                                     dismissed=dismissed, answered=answered)

    def apply_wakeups(self, rows: list[dict]) -> None:
        self._m.wakeups[self.name] = rows
        self.reducer.apply_wakeups([w for p in self._m.wakeups.values() for w in p])


@dataclass
class _Sub:
    queue: asyncio.Queue
    access: Any            # the caller's access (``empty``, ``buildings``, ``kind``, ``is_full``); the hosted app defines it
    view: View | None      # None: nothing visible
    opened: float
    player_id: str = ""    # the player this stream belongs to (a tab with a client id); "" = not a player, never gets a command
    sent: set = field(default_factory=set)   # command ids already put on this connection
    person: str = ""       # the account's id in this room (players.person_id): its own avatar is never listed to it, whichever tab drew it
    players_sent: list | None = None   # the last ``players`` list put on this connection (None: none yet); a frame goes out only when it changes


def area_map(doc: dict) -> dict:
    """``{building id: workspace slug or None}`` of a world document: a building of an area belongs to that area's workspace, every other
    building is the commons. A building naming an area the document does not hold counts as hidden-from-all-but-the-owner (an
    unknown workspace no caller is a member of), never as commons."""
    areas = doc.get("areas") if isinstance(doc.get("areas"), dict) else {}
    out: dict = {}
    for b in doc.get("buildings") or []:
        if not isinstance(b, dict) or not isinstance(b.get("id"), str):
            continue
        a = b.get("area")
        out[b["id"]] = None if a is None else ((areas.get(a) or {}).get("workspace") or "\0unknown")
    return out


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class Hub:
    log = log   # a subclass logs under its own name (the broadcast process silences the hosted loggers)

    def __init__(
        self,
        sources: Iterable[Source] = (),
        *,
        scope: Scope | None = None,
        clock: Callable[[], float] = time.time,
        tick_s: float = TICK_S,
        world_source: Callable[[str], Awaitable[int]] | None = None,
        world_doc_source: Callable[[str], Awaitable[dict]] | None = None,
    ):
        self.scope = scope
        self._clock = clock
        self.tick_s = tick_s
        self.sources: list[Source] = list(sources)
        if len({s.name for s in self.sources}) != len(self.sources):
            raise ValueError("every source of a hub needs its own name: the ReducerPort merges by it")
        for s in self.sources:   # a source that acts on the hub itself (the platform poll flushes it) is handed the hub
            bind = getattr(s, "bind", None)
            if callable(bind):
                bind(self)
        self._merge = _Merge()
        self._ports: dict[str, ReducerPort] = {}
        self.reducer = Reducer(now=clock)
        self.ambient = AmbientFeed(self)   # the world clock and the ambient frames (ambient_feed.py)
        self.tenant = scope.tenant if scope is not None else ""    # a scoped hub knows its verified tenant from birth
        self.reducer.salt = self.tenant
        if scope is not None:
            self.reducer.workspace_slug = scope.workspace.strip()
            self.reducer.tenant_world = scope.workspace == scope_mod.TENANT_WS
        self.upstream = "connecting"
        self.upstream_since = self._iso_now()
        self.last_ok = ""
        self.polled_at = 0.0   # when the last tick fed the reducer
        self.access_rev = 0
        self.area_map: dict | None = None   # {building id: workspace slug | None (the commons)} of the live world; None until it is read
        self.heartbeat_workspace: Callable[[], str] = lambda: ""   # the workspace this hub draws (the ambient seed reads it)
        self._subs: dict[asyncio.Queue, _Sub] = {}
        self._views: OrderedDict[frozenset | None, View] = OrderedDict()
        self._task: asyncio.Task | None = None
        self._wake: asyncio.Event | None = None
        self._last_sub_left = 0.0
        self.closing = False
        # The tenant's world version (world.py), read once per tick. ``None`` until read once: a status must not claim a version
        # before that. ``world_doc_source`` reads ``{rev, doc}`` together, only when the version changed.
        self.world_rev: int | None = None
        self.world_source = world_source
        self.world_doc_source = world_doc_source
        self.world_compiled_rev: int | None = None

    # ---------------------------------------------------------------- seams for a subclass

    def _limit(self, name: str) -> Any:
        """A module tunable, read at call time (a subclass reads its own module's, so a test that patches it there is honoured)."""
        return globals()[name]

    def _iso_now(self) -> str:
        return _now_iso()

    async def _pre_tick(self) -> None:
        """Before the sources feed."""

    async def _extra_ticks(self) -> None:
        """After the sources fed and the loop tail ran, before the world is read."""

    def _status_extra(self, access: Any, out: dict) -> None:
        """Add fields to a visible caller's status frame."""

    def _on_flush(self) -> None:
        """Drop the subclass's per-tenant state; runs inside ``_flush`` before the subscribers move to fresh views."""

    def _on_world_doc(self, doc: dict) -> None:
        """A new world document was compiled."""

    def _viewers(self) -> bool:
        return bool(self._subs)

    def port_for(self, source: Source) -> ReducerPort:
        p = self._ports.get(source.name)
        if p is None:
            p = self._ports[source.name] = ReducerPort(self.reducer, source.name, self._merge)
        return p

    # ---------------------------------------------------------------- subscribers

    def view_for(self, access: Any) -> View | None:
        """The projection of this visible set (created on first use), or ``None`` when nothing is visible."""
        if access.empty:
            return None
        key = access.buildings
        v = self._views.get(key)
        if v is None:
            cap = self._limit("MAX_VIEWS")
            if len(self._views) >= cap:
                held = {id(s.view) for s in self._subs.values() if s.view is not None}
                for k, old in list(self._views.items()):   # least recently used first
                    if id(old) not in held:
                        del self._views[k]
                        break
            if len(self._views) >= cap:
                self.log.warning("office views at capacity (%d); a new visible set sees nothing", cap)
                return None
            v = self._views[key] = View(self.tenant, key, self.access_rev)
        v.used = time.monotonic()
        self._views.move_to_end(key)
        return v

    def subscribe(self, access: Any, cursor: str | None = None, player_id: str = "", person: str = "") -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=self._limit("QUEUE_MAX"))
        view = self.view_for(access)
        self._subs[q] = _Sub(q, access, view, time.monotonic(), player_id, person=person)
        q.put_nowait(("status", self.status(access)))
        if view is not None and self.reducer.primed:
            missed = view.since(cursor)
            if missed is None:
                q.put_nowait(("snapshot", view.snapshot(self)))
            else:
                for ev in missed:
                    q.put_nowait(("delta", ev))
            for fr in self.ambient.frames_for(view):   # the current and the next slot of small talk and lift trips
                try:
                    q.put_nowait(("ambient", fr))
                except asyncio.QueueFull:   # ambient is best effort: a full queue is closed by the next _put, not here
                    break
        self._ensure_running()
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.pop(q, None)
        if not self._subs:
            self._last_sub_left = time.monotonic()

    def keepalive(self) -> None:
        """Count as a viewer for the idle-stop timer and make sure the loop runs.
        Must be called from the event loop (it may start the loop task)."""
        self._last_sub_left = time.monotonic()
        self._ensure_running()

    def wake(self) -> None:
        """New input arrived (an ingest): restart the idle timer, start the loop if it stopped, and cut its current sleep short.
        Must be called from the event loop."""
        self.keepalive()
        if self._wake is not None:
            self._wake.set()

    def poll(self, access: Any, cursor: str | None) -> dict:
        """Long-poll fallback for clients whose path buffers SSE (a buffering
        proxy never flushes an endless response). Same frames, pulled: a
        snapshot when ``cursor`` is unknown (another view, another access revision, the old numeric form) or outside the
        view's ring, else the deltas after it. Counts as a viewer for the idle-stop timer."""
        self.keepalive()
        out: dict = {"status": self.status(access)}
        view = self.view_for(access)
        if view is None:
            return out
        out["now"] = self.ambient.now_ms()   # nothing visible gets the status alone
        out["ambient"] = self.ambient.frames_for(view)
        missed = view.since(cursor) if cursor else None
        if not self.reducer.primed:
            if self.upstream == "unconfigured" and missed is None:
                out["snapshot"] = view.snapshot(self)  # an empty tower: nothing kept from before
                out["seq"], out["cursor"] = view.seq, view.cursor()
            return out
        if missed is None:
            out["snapshot"] = view.snapshot(self)
        else:
            out["deltas"] = missed
        out["stats"] = view.stats(self)
        out["seq"], out["cursor"] = view.seq, view.cursor()
        return out

    @property
    def subscribers(self) -> int:
        return len(self._subs)

    def _put(self, sub: _Sub, kind: str, payload: dict) -> None:
        try:
            sub.queue.put_nowait((kind, payload))
        except asyncio.QueueFull:
            # A client this far behind is closed; its EventSource
            # reconnects with a Last-Event-ID the ring no longer holds
            # and gets a fresh snapshot.
            self._subs.pop(sub.queue, None)
            while not sub.queue.empty():
                sub.queue.get_nowait()
            sub.queue.put_nowait(("close", {}))

    def _put_close(self, sub: _Sub) -> None:
        try:
            sub.queue.put_nowait(("close", {}))
        except asyncio.QueueFull:
            while not sub.queue.empty():
                sub.queue.get_nowait()
            sub.queue.put_nowait(("close", {}))

    def _deliver(self, view: View, frames: list[tuple[str, dict]]) -> None:
        for sub in list(self._subs.values()):
            if sub.view is view:
                for kind, payload in frames:
                    self._put(sub, kind, payload)

    def _broadcast_status(self) -> None:
        for sub in list(self._subs.values()):
            self._put(sub, "status", self.status(sub.access))

    def _broadcast_snapshots(self, rebase: bool) -> None:
        """A fresh snapshot of every view. ``rebase`` starts a new cursor epoch first, so every earlier cursor gets it too."""
        held = {id(s.view) for s in self._subs.values() if s.view is not None}
        for view in list(self._views.values()):
            if rebase:
                view.rebase()
            if id(view) in held:
                self._deliver(view, [("snapshot", view.snapshot(self))])

    def _fanout(self, ev: dict) -> None:
        for view in list(self._views.values()):
            frames = view.ingest(ev, lambda v: v.snapshot(self))
            if frames:
                self._deliver(view, frames)

    def _push_stats(self) -> None:
        for view in list(self._views.values()):
            st = view.stats(self)
            if st != view.last_stats:
                view.last_stats = st
                self._deliver(view, [("stats", st)])

    def tail_counts(self, view: View) -> tuple[int, int]:
        """Runs whose tool events are followed / left unfollowed, over every source."""
        tailed = untailed = 0
        for s in self.sources:
            t, u = s.tail_counts()
            tailed, untailed = tailed + t, untailed + u
        return tailed, untailed

    def _reattach(self) -> None:
        """Every subscriber moves to a fresh view of its set (the views were dropped: tenant or access revision changed)."""
        for sub in self._subs.values():
            sub.view = self.view_for(sub.access)

    def _resolve_sub(self, sub: _Sub) -> None:
        """The views were dropped (the world's areas moved): this subscriber gets a view of its set again."""
        self._resolve_after(sub)

    def _resolve_after(self, sub: _Sub, was_empty: bool = False) -> None:
        sub.view = self.view_for(sub.access)
        if sub.access.empty and was_empty:
            return
        self._put(sub, "status", self.status(sub.access))
        if sub.access.empty:
            self._subs.pop(sub.queue, None)
            self._put_close(sub)
        elif sub.view is not None and self.reducer.primed:
            self._put(sub, "snapshot", sub.view.snapshot(self))

    def status(self, access: Any) -> dict:
        """The status frame for this caller. Nothing visible: ``access: none`` and nothing else."""
        view = self.view_for(access)
        if view is None:
            return {"access": "none"}
        tailed, untailed = self.tail_counts(view)
        out = {
            "upstream": self.upstream,
            "since": self.upstream_since,
            "last_ok": self.last_ok,
            "tailed": tailed,
            "untailed": untailed,
            "now": self.ambient.now_ms(),            # the world clock: server UTC ms (frontend/worldclock.js)
            "ambient": {"seed": self.ambient.seed()},
        }
        self._status_extra(access, out)
        if self.world_rev is not None:
            out["world"] = {"rev": self.world_rev}
        return out

    def _set_upstream(self, state: str) -> None:
        if state == "ok":
            self.last_ok = self._iso_now()
        if state != self.upstream:
            self.upstream = state
            self.upstream_since = self._iso_now()
            self._broadcast_status()

    # ---------------------------------------------------------------- the world

    def set_areas(self, areas: dict | None) -> None:
        """The building -> workspace map of the live world. When it changed (a building reassigned, added, removed), every
        subscriber is resolved again: views dropped, the snapshot of the new set follows, and a caller left with nothing is closed."""
        if areas == self.area_map:
            return
        self.area_map = areas
        self._views.clear()
        for sub in list(self._subs.values()):   # every subscription: each held a view that was just dropped
            self._resolve_sub(sub)

    async def _refresh_world(self) -> None:
        src = self.world_source
        if src is None or not self.tenant:
            return
        try:
            rev = await src(self.tenant)
            if self.world_doc_source is not None and rev != self.world_compiled_rev:
                await self.load_world()
                return
        except Exception:  # noqa: BLE001 - a store hiccup keeps the last known version
            self.log.info("world revision read failed", exc_info=True)
            return
        self.set_world_rev(rev)

    async def load_world(self) -> None:
        """Read the live world, compile its rules, re-resolve every occupant, then announce the version."""
        src = self.world_doc_source
        if src is None or not self.tenant:
            return
        tenant = self.tenant
        try:
            cur = await src(tenant)
            compiled = placement.compile(cur["doc"])
        except Exception:  # noqa: BLE001 - keep the last compiled world; the next tick tries again
            self.log.info("world read failed", exc_info=True)
            return
        if tenant != self.tenant:   # the credential moved to another tenant while reading: this world is not ours
            return
        rev = cur["rev"]
        if not isinstance(rev, int) or (self.world_rev is not None and rev < self.world_rev):
            return   # a read older than a version already announced: the next tick reads again
        self.reducer.set_world(compiled)
        self._on_world_doc(cur["doc"])
        self.world_compiled_rev = rev
        self.set_areas(area_map(cur["doc"]))
        if self.reducer.primed:
            # the snapshot of this version replaces every cursor: relocations queued by the re-resolve are inside it
            self.reducer.drain()
            self.reducer.rebase()
            for v in self._views.values():
                v.rebase()
        before = self.world_rev
        self.set_world_rev(rev)   # the status frame, and the snapshot when this is a newer version than the one announced
        if self.reducer.primed and (before is None or rev <= before):
            self._broadcast_snapshots(False)   # first compile of a version already announced: placements are new

    async def world_changed(self, rev: int) -> None:
        """A write on this worker: read the version and tell the viewers at once (other workers learn it on their tick)."""
        if self.world_doc_source is not None and self.tenant:
            await self.load_world()
        else:
            self.set_world_rev(rev)

    def set_world_rev(self, rev: int) -> None:
        """Called by the tick and, on the worker that took a write, at once. A new version is announced on the
        status frame and, once the tower is primed, with exactly one fresh snapshot (it carries ``world.rev``)."""
        # Versions only go up within a tenant (a flush clears the cached one): a late tick must not roll an announced one back.
        if not isinstance(rev, int) or (self.world_rev is not None and rev <= self.world_rev):
            return
        first = self.world_rev is None
        self.world_rev = rev
        self._broadcast_status()
        if not first and self.reducer.primed:
            self._broadcast_snapshots(False)

    # ---------------------------------------------------------------- lifecycle

    def _ensure_running(self) -> None:
        if self._task is None or self._task.done():
            # The loop outlives the request that started it: run it in a context bound to the hub's own (token-free) scope,
            # never the starting viewer's.
            ctx = contextvars.copy_context()
            ctx.run(scope_mod._current.set, self.scope)
            self._task = asyncio.get_running_loop().create_task(self._run(), context=ctx)

    def _idle(self) -> bool:
        """Stop now: nobody watched for ``IDLE_STOP_S`` and every source only runs for a viewer."""
        return (not self._viewers() and time.monotonic() - self._last_sub_left > self._limit("IDLE_STOP_S")
                and all(s.needs_viewer for s in self.sources))

    async def _sleep(self) -> None:
        if self._wake is None:
            self._wake = asyncio.Event()
        try:
            await asyncio.wait_for(self._wake.wait(), self.tick_s)
        except asyncio.TimeoutError:
            pass
        self._wake.clear()

    async def _run(self) -> None:
        try:
            while True:
                await self._pre_tick()
                try:
                    await self.poll_once()
                except Exception:  # noqa: BLE001 - never let the loop die silently
                    self.log.exception("office hub poll failed")
                    self._set_upstream("down")
                await self._extra_ticks()
                await self._refresh_world()
                self.ambient.tick()
                await self._sleep()
                if self._idle():
                    self.log.info("office hub idle, stopping poller")
                    return
        finally:
            self._task = None

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None

    async def shutdown(self) -> None:
        """Drain hook: end every open stream now so an unload or hot upgrade does not wait out the drain timeout, then stop."""
        self.closing = True
        for q in list(self._subs):
            self._subs.pop(q, None)
            while not q.empty():
                q.get_nowait()
            q.put_nowait(("close", {}))
        await self.stop()

    def _flush(self) -> None:
        """Another tenant (or none): drop every piece of state, the sources' included, before anything of the new one is shown."""
        self.reducer.reset()
        self._merge.clear()
        for s in self.sources:
            s.reset()
        self.polled_at = 0.0
        self.world_rev = None   # another tenant's version means nothing here
        self.area_map = None
        self.ambient.reset()
        self.world_compiled_rev = None
        self._views.clear()
        self._on_flush()
        self._reattach()

    # ---------------------------------------------------------------- one tick

    async def poll_once(self) -> None:
        """Every source feeds, then the loop tail runs once (only when one of them fed)."""
        now = self._clock()
        r = self.reducer
        self._merge.roster_changed, self._merge.version = False, r.roster_version
        fed, failed = False, ""
        for src in self.sources:
            try:
                fed = await src.feed(self.port_for(src), now) or fed
            except SourceAuthError:
                failed = "unauthorized"
            except SourceError as exc:
                self.log.info("%s source unreachable: %s", src.name, exc)
                failed = failed or "down"
        if not fed:
            state = failed or next((s.state for s in self.sources if s.state), "")
            if state:
                self._set_upstream(state)
            return
        first = not r.primed
        if first:
            r.prime()
        r.sweep()
        if first or self._merge.roster_changed or self._merge.version != r.roster_version:
            r.drain()
            if not first:
                r.rebase()
            self._broadcast_snapshots(not first)
        else:
            for ev in r.drain():
                self._fanout(ev)
        self._push_stats()
        if failed:
            self._set_upstream(failed)
            return
        self._set_upstream("ok")
        self.polled_at = now
