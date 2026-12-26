"""Pins the interfaces-v0 signatures of the agents_office core. A change to this file needs its own card.

Names the core does not have yet are skipped until their module exists (same pattern as test_agents_office_import_boundary.py).
"""
import importlib
import inspect

import pytest

from agents_office import hub as core
from agents_office import static, world

P = inspect.Parameter


def _params(fn):
    return [(n, p.kind) for n, p in inspect.signature(fn).parameters.items()]


def _member_names(cls):
    return {n for n in vars(cls) if not n.startswith("_") or n in {"__init__"}}


def test_source_members():
    ann = set(getattr(core.Source, "__annotations__", {}))
    methods = {n for n, v in vars(core.Source).items() if inspect.isfunction(v) and not n.startswith("_")}
    assert ann == {"name", "needs_viewer", "state"}
    assert methods == {"feed", "reset", "tail_counts"}
    assert inspect.iscoroutinefunction(core.Source.feed)
    assert _params(core.Source.feed) == [("self", P.POSITIONAL_OR_KEYWORD), ("port", P.POSITIONAL_OR_KEYWORD),
                                         ("now", P.POSITIONAL_OR_KEYWORD)]


def test_reducer_port_merged_methods_and_reducer_attribute():
    for name in ("set_roster", "apply_questions", "apply_wakeups"):
        assert callable(getattr(core.ReducerPort, name))
    assert [n for n, _ in _params(core.ReducerPort.set_roster)] == ["self", "agents", "groups", "workflows"]
    assert [n for n, _ in _params(core.ReducerPort.apply_questions)] == ["self", "rows", "complete", "dismissed", "answered"]
    assert [n for n, _ in _params(core.ReducerPort.apply_wakeups)] == ["self", "rows"]
    assert [n for n, _ in _params(core.ReducerPort.__init__)][:2] == ["self", "reducer"]
    assert "self.reducer = reducer" in inspect.getsource(core.ReducerPort.__init__)


def test_hub_init_parameters_and_kinds():
    got = _params(core.Hub.__init__)
    assert got == [
        ("self", P.POSITIONAL_OR_KEYWORD),
        ("sources", P.POSITIONAL_OR_KEYWORD),
        ("scope", P.KEYWORD_ONLY),
        ("clock", P.KEYWORD_ONLY),
        ("tick_s", P.KEYWORD_ONLY),
        ("world_source", P.KEYWORD_ONLY),
        ("world_doc_source", P.KEYWORD_ONLY),
    ]


def test_hub_wake_and_hooks():
    assert _params(core.Hub.wake) == [("self", P.POSITIONAL_OR_KEYWORD)]
    for name in ("_limit", "_iso_now", "_status_extra", "_on_flush", "_on_world_doc", "_viewers"):
        assert callable(getattr(core.Hub, name)), name
    assert [n for n, _ in _params(core.Hub._limit)] == ["self", "name"]
    assert [n for n, _ in _params(core.Hub._status_extra)] == ["self", "access", "out"]
    assert [n for n, _ in _params(core.Hub._on_world_doc)] == ["self", "doc"]


def test_push_id_and_constants():
    assert core.PUSH_PREFIX == "cc:"
    assert core.ID_PATTERN == r"^[A-Za-z0-9_.:-]{1,64}$"
    assert [n for n, _ in _params(core.push_id)] == ["raw"]
    assert core.push_id("x") == "cc:x" and core.push_id(core.push_id("x")) == "cc:x"


def test_world_configure_and_static():
    assert [n for n, _ in _params(world.configure)] == ["seed_path", "core_path"]
    assert [n for n, _ in _params(static.static_chain)] == ["dirs"]
    assert _params(static.bundled_dir) == []


def _need(module, name):
    try:
        mod = importlib.import_module(module)
    except ImportError:
        pytest.skip(f"{module} does not exist yet")
    if not hasattr(mod, name):
        pytest.skip(f"{module}.{name} does not exist yet")
    return getattr(mod, name)


def test_ingest_principal_names_the_token_not_the_key():
    cls = _need("agents_office.ingest", "IngestPrincipal")
    fields = set(getattr(cls, "__dataclass_fields__", {}) or getattr(cls, "__annotations__", {}))
    assert "token_id" in fields and "key_id" not in fields


def test_ingest_authenticator_and_key_provider():
    _need("agents_office.ingest", "IngestAuthenticator")
    kp = _need("agents_office.ingest", "KeyProvider")
    if not hasattr(kp, "seed_for"):
        pytest.skip("KeyProvider.seed_for does not exist yet")
    assert [n for n, _ in _params(kp.seed_for)] == ["self", "principal", "key_id"]
    assert inspect.signature(kp.seed_for).parameters["key_id"].annotation in (bytes, "bytes")


def test_later_names_when_they_exist():
    _need("agents_office.ingest", "build_ingest_router")
    _need("agents_office.local", "build_local_app")
    _need("agents_office.views", "ViewAuth")
