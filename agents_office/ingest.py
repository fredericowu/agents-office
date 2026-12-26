"""``POST /ingest/v1/events``: where a hook emitter delivers its event batches.

``build_ingest_router(push_for, auth, keys, limits)`` returns a FastAPI router with the one route. The host supplies three
seams and keeps everything about identity and key custody to itself:

- ``auth`` (``IngestAuthenticator``) maps the bearer token to an identity, or ``None`` for a token it does not know. The
  identity is an ``IngestPrincipal`` (tenant, workspace, install, token id); the router only ever passes it back to the host;
- ``keys`` (``KeyProvider``) gives the ``seal.Receiver`` that opens that identity's sealed batches (``None``: it has no key).
  ``KeyProvider.seed_for(principal, key_id)`` is where the private material comes from; ``PrincipalKeys`` builds the one
  ``Receiver`` per principal on top of it, so a host implements ``seed_for`` only;
- ``push_for(identity)`` gives the ``PushTarget`` of that identity's scope: its ``PushState`` and the ``wake`` of the hub that
  draws it. The identity alone decides the scope, so a token can only ever add events to its own scope's sessions.

A batch is sealed (``seal.envelope``, ``application/octet-stream``); plain JSON is accepted only when ``limits.allow_plain``
(a development hub). The payload is ``{"v": 1, "events": [...]}``; every event goes through ``push.normalize`` (default deny).
The answer is the same for a batch posted again: the sealed (stream, seq) and every event id are counted once.

A browser never posts here: a request that carries an ``Origin`` is refused, and the route sends no CORS headers.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Protocol, runtime_checkable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import push as push_mod
from .seal import Receiver, SealError

log = logging.getLogger("agents_office.ingest")

PATH = "/ingest/v1/events"
SEALED_TYPES = frozenset({"application/octet-stream", "application/x-agents-office-sealed"})


@dataclass(frozen=True)
class IngestPrincipal:
    """Who posts: the scope its events belong to, the install that sent them, and the id of the token it used. ``token_id``
    names the bearer token's record, never the token itself, and is unrelated to the seal's ``key_id`` (the 8-byte id of the
    encryption key a batch is sealed to)."""

    tenant: str
    workspace: str
    install: str
    token_id: str


@runtime_checkable
class IngestAuthenticator(Protocol):
    """``authenticate(token)`` -> the identity the token belongs to, or ``None``. May be async."""

    def authenticate(self, token: str) -> Any: ...


@runtime_checkable
class KeyProvider(Protocol):
    """``seed_for(principal, key_id)`` -> the 32-byte seed that opens batches this principal sealed to ``key_id`` (the
    envelope's 8-byte key id), or ``None`` when it has no such key (unknown, or retired past its grace).

    ``receiver_for(identity)`` -> the ``seal.Receiver`` for that identity's batches, or ``None``; the router calls it. The same
    receiver must be returned for the same identity: it remembers which (stream, seq) were applied. ``PrincipalKeys`` gives it
    from ``seed_for``."""

    def seed_for(self, principal: IngestPrincipal, key_id: bytes) -> bytes | None: ...

    def receiver_for(self, identity: Any) -> Receiver | None: ...


class _PrincipalSeeds:
    """The key store a ``Receiver`` reads (``seed_for(key_id)``), bound to one principal."""

    def __init__(self, keys: "PrincipalKeys", principal: Any):
        self._keys, self._principal = keys, principal

    def seed_for(self, key_id: bytes) -> bytes | None:
        return self._keys.seed_for(self._principal, key_id)


class PrincipalKeys:
    """A ``KeyProvider`` over ``seed_for``: one ``Receiver`` per principal, kept (its replay floor is in memory), bounded to the
    ``max_principals`` most recently used. Give it a ``seed_for(principal, key_id)`` callable, or subclass and override
    ``seed_for``. A hosted service with one keypair passes ``lambda principal, key_id: store.seed_for(key_id)``."""

    def __init__(self, seed_for: Callable[[Any, bytes], bytes | None] | None = None, max_principals: int = 4096):
        self._seed_for = seed_for
        self.max_principals = max_principals
        self._receivers: OrderedDict[Any, Receiver] = OrderedDict()
        self._lock = threading.Lock()

    def seed_for(self, principal: IngestPrincipal, key_id: bytes) -> bytes | None:
        return self._seed_for(principal, key_id) if self._seed_for is not None else None

    def receiver_for(self, identity: Any) -> Receiver | None:
        with self._lock:
            r = self._receivers.get(identity)
            if r is None:
                r = self._receivers[identity] = Receiver(_PrincipalSeeds(self, identity))
                while len(self._receivers) > self.max_principals:
                    self._receivers.popitem(last=False)
            self._receivers.move_to_end(identity)
            return r


@dataclass(frozen=True)
class PushTarget:
    state: push_mod.PushState
    wake: Callable[[], None] | None = None   # the hub's ``wake``: start its loop and cut its sleep short


@dataclass(frozen=True)
class IngestLimits:
    max_body: int = 512 * 1024
    max_events: int = push_mod.MAX_EVENTS_PER_BATCH
    allow_plain: bool = False   # accept an unsealed JSON batch (development only)


async def _maybe(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


def _err(status: int, code: str) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status)


def _bearer(request: Request) -> str:
    h = request.headers.get("authorization", "")
    scheme, _, token = h.partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


def _events_of(payload: bytes, limits: IngestLimits) -> list | None:
    try:
        doc = json.loads(payload)
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(doc, dict) or doc.get("v") != push_mod.SCHEMA_VERSION or not isinstance(doc.get("events"), list):
        return None
    if len(doc["events"]) > limits.max_events:
        return None
    return doc["events"]


def _schedule_wake(wake: Callable[[], None] | None, delay: float) -> None:
    if wake is None:
        return
    wake()
    try:
        asyncio.get_running_loop().call_later(delay, wake)   # the reorder buffer releases then: apply without waiting a tick
    except RuntimeError:  # pragma: no cover - always called from the route, inside the loop
        pass


def build_ingest_router(
    push_for: Callable[[Any], PushTarget | None | Awaitable[PushTarget | None]],
    auth: IngestAuthenticator,
    keys: KeyProvider,
    limits: IngestLimits | None = None,
) -> APIRouter:
    lim = limits or IngestLimits()
    router = APIRouter()

    @router.post(PATH)
    async def ingest_events(request: Request):
        if request.headers.get("origin") is not None:
            return _err(403, "origin_refused")   # a page in a browser never posts events
        token = _bearer(request)
        identity = await _maybe(auth.authenticate(token)) if token else None
        if identity is None:
            return _err(401, "unauthorized")
        declared = request.headers.get("content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > lim.max_body):
            return _err(413, "too_large")
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > lim.max_body:
                return _err(413, "too_large")
        ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
        receiver = keys.receiver_for(identity)
        opened = None
        if ctype in SEALED_TYPES:
            if receiver is None:
                return _err(400, "no_key")
            try:
                opened = receiver.peek(bytes(body))
            except SealError:
                return _err(400, "bad_seal")
            if opened is None:
                return JSONResponse({"accepted": 0, "duplicates": 0, "rejected": 0, "duplicate_batch": True})
            payload = opened.payload
        elif ctype == "application/json" and lim.allow_plain:
            payload = bytes(body)
        else:
            return _err(415, "unsupported_media_type")
        events = _events_of(payload, lim)
        if events is None:
            return _err(400, "bad_batch")
        target = await _maybe(push_for(identity))
        if target is None:
            return _err(404, "no_office")
        counts = target.state.ingest(events)
        if opened is not None:
            receiver.ack(opened)   # applied: a re-delivery of this batch is a duplicate from now on
        _schedule_wake(target.wake, target.state.reorder_s + 0.01)
        return JSONResponse(counts)

    return router
