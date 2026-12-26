"""Contract test suite for the pieces a consumer of ``agents_office`` plugs in.

Use it from a consumer's ``conftest.py`` and one test module::

    # tests/test_contract.py
    from agents_office.testing import *  # noqa: F401,F403   (the default fixtures)
    from agents_office.testing.suite import *  # noqa: F401,F403   (the tests)

or load the fixtures as a plugin from the top-level ``conftest.py`` (``pytest_plugins = ["agents_office.testing"]``).

The plugin supplies default fixtures that run the suite against the local implementations. A consumer overrides the ones
it replaces, in its own conftest or test module:

- ``source_factory``: a callable returning a ``SourceCase`` (the ``Source`` under test, a hub that runs it, and how to
  fill and break its upstream). Default: a ``PushSource`` over a ``PushState``.
- ``ingest_authenticator`` and ``ingest_tokens``: the ``IngestAuthenticator`` and two tokens it accepts for two different
  identities. Default: an in-memory table.
- ``key_provider``: the ``KeyProvider`` the ingest route opens batches with. Default: one key store per identity.
- ``seed_doc``: the world document the consumer ships. Default: the bundled seed.
- ``static_dirs``: the directories its static chain serves, first hit wins. Default: the bundled frontend.

Nothing here imports the hosting application, ``httpx`` or ``sqlalchemy``; ``pytest`` is only imported by whoever uses it.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Callable

import pytest

from .. import push as push_mod
from .. import static, world
from ..hub import Hub, Source
from ..seal import KeyStore, Receiver

T0 = 1_800_000_000.0


class Clock:
    """A settable clock: ``clock()`` is now, ``clock.advance(s)`` moves it."""

    def __init__(self, t: float = T0):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


@dataclass
class SourceCase:
    """One ``Source`` under test and the means to drive it.

    ``hub`` is a hub that runs ``source`` (a hosted source may need its own hub subclass). ``populate`` makes the upstream
    hold one running agent and returns its slug; ``fail`` makes the next feed fail with ``"down"`` or ``"auth"`` and returns
    False when the source cannot fail that way (the typed-error checks are then skipped); ``heal`` undoes ``fail``.
    """

    source: Source
    hub: Hub
    populate: Callable[[], str]
    fail: Callable[[str], bool] = lambda kind: False
    heal: Callable[[], None] = lambda: None
    advance: Callable[[float], None] = lambda seconds: None   # moves the case's clock, when the upstream needs time to pass
    extras: dict = field(default_factory=dict)

    def poll(self) -> None:
        asyncio.run(self.hub.poll_once())


def _push_case() -> SourceCase:
    clock = Clock()
    state = push_mod.PushState(clock=clock)
    source = push_mod.PushSource(state)
    hub = Hub([source], clock=clock)

    def populate() -> str:
        base = {"session": "contract-1", "agent": "contract", "name": "Contract"}
        events = [{**base, "seq": i, "ts": int((T0 - 100 + i) * 1000), "kind": kind}
                  for i, kind in enumerate(("session_start", "prompt"))]
        state.ingest(events)
        clock.advance(push_mod.REORDER_S + 0.01)   # the reorder buffer releases after this
        return "cc:contract"

    return SourceCase(source=source, hub=hub, populate=populate, advance=clock.advance)


@pytest.fixture
def source_factory() -> Callable[[], SourceCase]:
    return _push_case


class StaticAuthenticator:
    """An ``IngestAuthenticator`` over a fixed token table."""

    def __init__(self, table: dict[str, Any]):
        self.table = dict(table)

    def authenticate(self, token: str) -> Any:
        return self.table.get(token)


@pytest.fixture
def ingest_tokens() -> tuple[str, str]:
    return ("token-a", "token-b")


@pytest.fixture
def ingest_authenticator(ingest_tokens):
    a, b = ingest_tokens
    return StaticAuthenticator({a: "identity-a", b: "identity-b"})


class StaticKeyProvider:
    """A ``KeyProvider``: one key store, and so one stable ``Receiver``, per identity."""

    def __init__(self, root):
        self.root = root
        self._receivers: dict[Any, Receiver] = {}

    def receiver_for(self, identity: Any) -> Receiver | None:
        r = self._receivers.get(identity)
        if r is None:
            r = self._receivers[identity] = Receiver(KeyStore(self.root / str(identity), use_keyring=False))
        return r


@pytest.fixture
def key_provider(tmp_path):
    return StaticKeyProvider(tmp_path / "contract-keys")


@pytest.fixture
def seed_doc() -> dict:
    return world.seed_doc()


@pytest.fixture
def static_dirs() -> list:
    return [static.bundled_dir()]
