"""The Agents Platform as a hub ``Source``: the poll, with one credential and the tenant the platform verifies for it.

Poll plan while watched (every read with the credential the source is handed; the platform resolves the tenant from it):

- every tick (2 s): recent runs + running runs; tool events for the newest ``MAX_TAILED`` active runs, ``EVENT_CONCURRENCY``
  at a time
- every 10 s: pending human questions; every 15 s: armed wakeups
- every 60 s: agents, agent groups, workflows

Tenant boundary: the hub keeps the tenant the platform answered for the credential it started with. A credential of another
tenant (or no credential at all) flushes every piece of the hub's state before anything is fetched with the new one, and the
subscribers get a fresh snapshot. Only this source does that: a hub with no platform source is never flushed for want of a
credential. Nothing is persisted.

A host adds what is its own by overriding the hooks (all no-ops here): ``paused`` (no credential may be used right now),
``_took_credentials`` (right after the credential is read), ``_extra_questions`` (rows listed beside the platform's),
``_upkeep`` (writes made with the same client after the questions and wakeups) and ``_limit`` (where the tunables are read).
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Callable

import httpx

from ... import sanitize
from ...hub import PUSH_PREFIX, ReducerPort, SourceAuthError, SourceError
from . import client as ap_client

if TYPE_CHECKING:
    from ...hub import Hub

log = logging.getLogger("agents_office.sources.agents_platform")

TENANT_TTL_S = 300.0   # how long the platform's answer for one credential is trusted before it is asked again
QUESTIONS_EVERY_S = 10.0
WAKEUPS_EVERY_S = 15.0
ROSTER_EVERY_S = 60.0
MAX_TAILED = 60
EVENT_CONCURRENCY = 8
MAX_ANCESTOR_FETCH = 10   # ancestors of deciding runs read per poll
MISSING_FETCH = 20        # active runs that left both lists, read one by one per poll


class AgentsPlatformSource:
    """Polls the Agents Platform into the hub's reducer while somebody is watching.

    ``credentials()`` answers ``(base, token)`` (``("", "")`` when there is none) and is read on every tick, so a host can swap it
    on a live hub. ``http_factory()`` makes the HTTP client of one tick."""

    name = "ap"
    needs_viewer = True     # the poll costs the platform: no viewer, no poll
    client_cls = ap_client.APClient

    def __init__(self, hub: "Hub | None" = None, *, credentials: Callable[[], tuple[str, str]],
                 http_factory: Callable[[], httpx.AsyncClient] = httpx.AsyncClient):
        self.hub = hub
        self.credentials = credentials
        self.http_factory = http_factory
        self.state = ""
        self.port: ReducerPort | None = None
        self.tailed = 0
        self.untailed = 0
        self.active_ids: list[str] = []
        self.due = self._fresh_due()
        self._tenant_fp = ""          # fingerprint of the credential the cached tenant was resolved for
        self._tenant_at = 0.0

    def bind(self, hub: "Hub") -> None:
        self.hub = hub

    # ---------------------------------------------------------------- hooks for a host

    def _limit(self, name: str) -> Any:
        """A tunable, read at call time: a host reads its own module's, so a test that patches it there is honoured."""
        return globals()[name]

    def _fresh_due(self) -> dict:
        return {"questions": 0.0, "wakeups": 0.0, "roster": 0.0}

    def paused(self) -> bool:
        """True while no credential may be used (nobody holds it): the source says ``idle`` and asks nothing."""
        return False

    def _took_credentials(self) -> None:
        """Runs right after the credential of this tick is read, with no await in between."""

    async def _extra_questions(self, now: float) -> tuple[list[dict], frozenset, frozenset]:
        """Rows to list beside the platform's questions, and the ids of those closed with no answer and of those answered."""
        return [], frozenset(), frozenset()

    async def _upkeep(self, api: ap_client.APClient, now: float) -> None:
        """After the questions and wakeups, before the tool tail: the host's own reads and writes with this tick's client."""

    async def _poll(self, api: ap_client.APClient, now: float) -> None:
        await self.fetch(api, now)

    # ---------------------------------------------------------------- Source

    def configured(self) -> bool:
        base, token = self.credentials()
        return bool(base and token)

    def tail_counts(self) -> tuple[int, int]:
        return self.tailed, self.untailed

    def reset(self) -> None:
        self.tailed = self.untailed = 0
        self.active_ids = []
        self.due = self._fresh_due()

    async def feed(self, port: ReducerPort, now: float) -> bool:
        h = self.hub
        self.port, self.state = port, ""
        if self.paused():
            self.state = "idle"
            return False
        base, token = self.credentials()
        self._took_credentials()
        if not (base and token):
            if h.tenant or h.reducer.primed:
                h.tenant = ""
                h._flush()
                h._broadcast_snapshots(False)
            self.state = "unconfigured"
            return False
        if not await self._adopt_tenant(base, token):
            return False     # the upstream state is already set
        now = h._clock()
        async with self.http_factory() as http:
            api = self.client_cls(base, token, http)
            try:
                await self._poll(api, now)
            except ap_client.APAuthError as exc:
                raise SourceAuthError(str(exc)) from exc
            except ap_client.APError as exc:
                raise SourceError(str(exc)) from exc
        return True

    # ---------------------------------------------------------------- tenant

    async def _verified_tenant(self, base: str, token: str) -> str:
        """The tenant id of the hub: the scope's, else what the platform answers for the credential (cached per credential)."""
        h = self.hub
        if h.scope is not None and h.scope.tenant:
            return h.scope.tenant
        fp, now = ap_client.credential_fingerprint(base, token), h._clock()
        if h.tenant and fp == self._tenant_fp and now - self._tenant_at < self._limit("TENANT_TTL_S"):
            return h.tenant
        async with self.http_factory() as http:
            tenant = await ap_client.fetch_tenant(base, token, http)
        self._tenant_fp, self._tenant_at = fp, now
        return tenant

    async def _adopt_tenant(self, base: str, token: str) -> bool:
        """Resolve the verified tenant for this credential and make it the hub's, flushing another tenant's state. False when the
        platform refused or could not be reached (upstream state is set); a refused credential also drops the previous tenant, so
        nothing stays writable under an identity the platform no longer vouches for."""
        h = self.hub
        try:
            tenant = await self._verified_tenant(base, token)
        except ap_client.APAuthError:
            self._tenant_fp, self._tenant_at = "", 0.0
            if h.tenant and (h.scope is None or not h.scope.tenant):
                h.tenant = ""
                h._flush()
                h._broadcast_snapshots(False)
            h._set_upstream("unauthorized")
            return False
        except ap_client.APError as exc:
            log.info("agents platform unreachable: %s", exc)
            h._set_upstream("down")
            return False
        if h.tenant and tenant != h.tenant:
            log.warning("credential now belongs to a different tenant; flushing office state")
            h.tenant = tenant
            h._flush()
            h._broadcast_snapshots(False)
        elif not h.tenant:
            h.tenant = tenant
            h._views.clear()   # views made before the tenant was known hash an empty one
            h._reattach()
        h.tenant = tenant
        h.reducer.salt = tenant   # occupant ids hash tenant + session: same on every worker
        return True

    async def ensure_tenant(self) -> str:
        """The verified tenant, resolved on demand (a hub no viewer has polled yet still answers). "" when there is no credential
        or the platform does not vouch for it."""
        h = self.hub
        if h.tenant:
            return h.tenant
        base, token = self.credentials()
        if base and token:
            await self._adopt_tenant(base, token)
        return h.tenant

    # ---------------------------------------------------------------- one read

    async def fetch(self, api: ap_client.APClient, now: float) -> None:
        """One read of the platform into the reducer: roster, runs, lineage, questions, wakeups, the host's upkeep, tool events."""
        port, r, due, lim = self.port, self.hub.reducer, self.due, self._limit
        if now >= due["roster"] or not r.primed:
            agents, groups, workflows = await asyncio.gather(
                api.agents(), api.groups(), api.workflows()
            )
            port.set_roster(agents, groups, workflows)
            due["roster"] = now + lim("ROSTER_EVERY_S")

        recent, running = await asyncio.gather(
            api.runs(limit=100), api.runs(limit=500, status="running")
        )
        r.apply_runs(recent + running)

        # Active runs that fell out of both lists finished while we were not
        # looking: read their own row for the final status.
        seen = {x["id"] for x in recent} | {x["id"] for x in running}
        # ... and so did a pending auto-retry claim whose run is no longer in the recent page: its claim moves on its own.
        # Runs a push source minted (``cc:``) are not the platform's: it would answer 404 and the run would be cancelled.
        missing = [rid for rid in r.active_run_ids() + r.pending_claim_run_ids()
                   if rid not in seen and not rid.startswith(PUSH_PREFIX)][: lim("MISSING_FETCH")]
        if missing:
            rows = await asyncio.gather(
                *(api.get(f"/api/runs/{sanitize.ident(rid)}", summary="true") for rid in missing)
            )
            for rid, row in zip(missing, rows):
                rec = sanitize.run(row) if isinstance(row, dict) else None
                if rec:
                    r.apply_runs([rec])
                else:
                    r.forget_run(rid)

        # Ancestors of deciding runs that neither list held (a workflow above an agent, the caller): lineage only
        wanted = [rid for rid in r.missing_ancestors(lim("MAX_ANCESTOR_FETCH")) if not rid.startswith(PUSH_PREFIX)]
        if wanted:
            rows = await asyncio.gather(*(api.get(f"/api/runs/{sanitize.ident(rid)}", metadata="true") for rid in wanted),
                                        return_exceptions=True)
            for rid, row in zip(wanted, rows):
                if isinstance(row, ap_client.APAuthError):
                    raise row
                if isinstance(row, Exception):
                    continue   # a hiccup on an ancestor must not fail the poll: it is asked for again next tick
                r.add_lineage(rid, sanitize.run(row) if isinstance(row, dict) else None)

        if now >= due["questions"] or not r.primed:
            rows, complete = await api.human_questions()
            x_rows, x_gone, x_answered = await self._extra_questions(now)
            port.apply_questions(rows + x_rows, complete, dismissed=x_gone, answered=x_answered)
            due["questions"] = now + lim("QUESTIONS_EVERY_S")
        if now >= due["wakeups"] or not r.primed:
            port.apply_wakeups(await api.wakeups())
            due["wakeups"] = now + lim("WAKEUPS_EVERY_S")

        await self._upkeep(api, now)

        active = [rid for rid in r.active_run_ids() if not rid.startswith(PUSH_PREFIX)]   # the platform's own runs only
        tail = active[: lim("MAX_TAILED")]
        self.active_ids = active
        self.tailed, self.untailed = len(tail), max(0, len(active) - lim("MAX_TAILED"))
        sem = asyncio.Semaphore(lim("EVENT_CONCURRENCY"))

        async def one(rid: str) -> tuple[str, list[dict]]:
            async with sem:
                ts, eid = r.run_cursor(rid)
                return rid, await api.run_events(rid, after_ts=ts, after_id=eid)

        for rid, evs in await asyncio.gather(*(one(rid) for rid in tail)):
            r.apply_run_events(rid, evs)
