"""The contract tests. ``from agents_office.testing.suite import *`` in a consumer's test module collects them there; the
fixtures they use come from the ``agents_office.testing`` plugin and are overridden by the consumer (see its docstring)."""
from __future__ import annotations

import asyncio
import inspect
import json
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import pytest

from .. import static, views, world
from ..hub import Hub, ReducerPort, Source, SourceAuthError, SourceError, _Merge
from ..reducer import SNAPSHOT_VERSION
from ..seal import KeyStore, Receiver, Sealer, SealError, Spool, envelope
from . import vectors


@dataclass(frozen=True)
class _Full:
    """The access of a viewer who sees every building."""
    kind: str = "full"
    buildings: frozenset | None = None

    @property
    def empty(self) -> bool:
        return False

    @property
    def is_full(self) -> bool:
        return True


FULL = _Full()


async def _wrap_value(v):
    return v


def _maybe(value):
    return asyncio.run(_wrap(value)) if inspect.isawaitable(value) else value


async def _wrap(awaitable):
    return await awaitable


def _shape(case):
    """What the tower shows, free of clocks and counters: agents and occupants by slug."""
    r = case.hub.reducer.snapshot()
    return (sorted(a["slug"] for a in r["agents"]), sorted((o["slug"], o["state"], o["runs"]) for o in r["occupants"]))


# ---------------------------------------------------------------- Source


def test_source_has_the_declared_members(source_factory):
    case = source_factory()
    src = case.source
    assert isinstance(src, Source)
    assert isinstance(src.name, str) and src.name
    assert isinstance(src.needs_viewer, bool)
    assert isinstance(src.state, str)
    assert inspect.iscoroutinefunction(src.feed)
    tailed, untailed = src.tail_counts()
    assert isinstance(tailed, int) and isinstance(untailed, int) and tailed >= 0 and untailed >= 0


def test_feed_returns_a_bool_and_puts_the_upstream_in_the_tower(source_factory):
    case = source_factory()
    slug = case.populate()
    fed = asyncio.run(case.source.feed(case.hub.port_for(case.source), case.hub._clock()))
    assert fed is True
    assert slug in case.hub.reducer.roster


def test_feed_is_idempotent(source_factory):
    case = source_factory()
    case.populate()
    case.poll()
    first = _shape(case)
    case.poll()
    case.poll()
    assert _shape(case) == first and first[0]


def test_a_second_feed_does_not_duplicate_the_agent(source_factory):
    case = source_factory()
    slug = case.populate()
    case.poll()
    case.poll()
    assert sorted(a["slug"] for a in case.hub.reducer.snapshot()["agents"]).count(slug) == 1


def test_reset_clears_what_the_source_kept_and_the_next_feed_restores_it(source_factory):
    case = source_factory()
    case.populate()
    case.poll()
    before = _shape(case)
    case.hub._flush()   # a flush resets every source and the reducer
    assert not case.hub.reducer.roster
    case.poll()
    assert _shape(case) == before


def test_reset_is_safe_on_a_source_that_never_fed(source_factory):
    case = source_factory()
    case.source.reset()
    case.source.reset()
    assert case.source.tail_counts()[0] >= 0


@pytest.mark.parametrize("kind,error", [("down", SourceError), ("auth", SourceAuthError)])
def test_an_upstream_failure_is_typed_and_nothing_else_escapes(source_factory, kind, error):
    """A failing feed either raises the typed error (``SourceAuthError`` for a refused credential) or returns False after
    setting the upstream state itself (the next test checks what the hub shows). It never raises anything else."""
    case = source_factory()
    case.populate()
    if not case.fail(kind):
        pytest.skip(f"this source cannot fail with {kind!r}")
    try:
        fed = asyncio.run(case.source.feed(case.hub.port_for(case.source), case.hub._clock()))
    except SourceError as exc:  # pragma: no cover
        assert isinstance(exc, error) or (error is SourceError)
    else:
        assert fed is False


@pytest.mark.parametrize("kind,upstream", [("down", "down"), ("auth", "unauthorized")])
def test_the_hub_turns_a_typed_failure_into_the_upstream_state_and_recovers(source_factory, kind, upstream):
    case = source_factory()
    case.populate()
    if not case.fail(kind):
        pytest.skip(f"this source cannot fail with {kind!r}")
    case.poll()   # never raises
    assert case.hub.upstream == upstream
    case.heal()
    case.advance(5)
    case.poll()
    assert case.hub.upstream == "ok"


# ---------------------------------------------------------------- merge: sources never erase one another


class _Spy:
    def __init__(self):
        self.calls = []
        self.roster_version = 0

    def set_roster(self, *a):
        self.calls.append(("roster", a))
        return False

    def apply_questions(self, rows, complete, dismissed=frozenset(), answered=frozenset()):
        self.calls.append(("questions", rows, complete))

    def apply_wakeups(self, rows):
        self.calls.append(("wakeups", rows))


def _ports():
    spy, merge = _Spy(), _Merge()
    return spy, ReducerPort(spy, "one", merge), ReducerPort(spy, "two", merge)


def test_merge_keeps_both_rosters_when_either_source_reports_again():
    spy, one, two = _ports()
    one.set_roster(["a1"], ["g1"], ["w1"])
    two.set_roster(["a2"], ["g2"], [])
    assert spy.calls[-1] == ("roster", (["a1", "a2"], ["g1", "g2"], ["w1"]))
    one.set_roster(["a1", "a3"], ["g1"], ["w1"])
    assert spy.calls[-1] == ("roster", (["a1", "a3", "a2"], ["g1", "g2"], ["w1"]))
    two.set_roster([], [], [])
    assert spy.calls[-1] == ("roster", (["a1", "a3"], ["g1"], ["w1"]))


def test_merge_keeps_both_questions_and_completeness_is_the_and():
    spy, one, two = _ports()
    one.apply_questions(["q1"], True)
    two.apply_questions(["q2"], False)
    assert spy.calls[-1] == ("questions", ["q1", "q2"], False)
    one.apply_questions([], True)   # an empty answer from one source drops only its own rows
    assert spy.calls[-1] == ("questions", ["q2"], False)
    two.apply_questions([], True)
    assert spy.calls[-1] == ("questions", [], True)


def test_merge_keeps_both_wakeup_sets():
    spy, one, two = _ports()
    one.apply_wakeups(["w1"])
    two.apply_wakeups(["w2"])
    assert spy.calls[-1] == ("wakeups", ["w1", "w2"])
    two.apply_wakeups([])
    assert spy.calls[-1] == ("wakeups", ["w1"])


def test_merge_clear_forgets_every_source():
    spy, one, two = _ports()
    merge = one._m
    one.set_roster(["a1"], [], [])
    two.apply_questions(["q"], True)
    merge.clear()
    two.set_roster(["a2"], [], [])
    assert spy.calls[-1] == ("roster", (["a2"], [], []))


def test_two_sources_of_one_name_are_refused():
    class Named:
        name, needs_viewer, state = "same", False, ""

    with pytest.raises(ValueError):
        Hub([Named(), Named()])


def test_another_source_does_not_erase_the_source_under_test(source_factory):
    case = source_factory()
    slug = case.populate()

    class Other:
        name, needs_viewer, state = "contract-other", False, ""

        async def feed(self, port, now):
            port.set_roster([{"slug": "cc:other", "name": "Other", "group": "", "color": ""}], [], [])
            port.apply_questions([], True)
            port.apply_wakeups([])
            return True

        def reset(self):
            pass  # pragma: no cover

        def tail_counts(self):
            return 0, 0  # pragma: no cover

    case.hub.sources.append(Other())
    case.poll()
    case.poll()
    roster = set(case.hub.reducer.roster)
    assert {slug, "cc:other"} <= roster


# ---------------------------------------------------------------- ingest authentication


def test_an_unknown_or_empty_token_is_no_identity(ingest_authenticator):
    assert _maybe(ingest_authenticator.authenticate("no-such-token-0f3a")) is None
    assert _maybe(ingest_authenticator.authenticate("")) is None


def test_two_tokens_are_two_identities(ingest_authenticator, ingest_tokens):
    a, b = (_maybe(ingest_authenticator.authenticate(t)) for t in ingest_tokens)
    assert a is not None and b is not None and a != b
    assert _maybe(ingest_authenticator.authenticate(ingest_tokens[0])) == a   # the same token, the same identity


def test_the_key_provider_gives_one_stable_receiver_per_identity(ingest_authenticator, ingest_tokens, key_provider):
    a, b = (_maybe(ingest_authenticator.authenticate(t)) for t in ingest_tokens)
    ra, rb = key_provider.receiver_for(a), key_provider.receiver_for(b)
    assert ra is not None and rb is not None and ra is not rb
    assert key_provider.receiver_for(a) is ra


def _ingest_app(ingest_authenticator, key_provider):
    from fastapi import FastAPI

    from .. import push as push_mod
    from ..ingest import IngestLimits, PushTarget, build_ingest_router

    states: dict = {}

    def push_for(identity):
        return PushTarget(states.setdefault(identity, push_mod.PushState()))

    app = FastAPI()
    app.include_router(build_ingest_router(push_for, ingest_authenticator, key_provider, IngestLimits(allow_plain=True)))
    return app, states


def _batch(session):
    return {"v": 1, "events": [{"session": session, "seq": 0, "ts": 1_800_000_000_000, "kind": "session_start",
                                 "agent": "proj", "name": "Proj"}]}


def test_a_token_only_ever_adds_to_its_own_identitys_sessions(ingest_authenticator, ingest_tokens, key_provider):
    from fastapi.testclient import TestClient

    from ..ingest import PATH

    app, states = _ingest_app(ingest_authenticator, key_provider)
    a, b = (_maybe(ingest_authenticator.authenticate(t)) for t in ingest_tokens)
    with TestClient(app) as client:
        assert client.post(PATH, json=_batch("only-a"), headers={"authorization": f"Bearer {ingest_tokens[0]}"}).status_code == 200
        assert states[a].counts["accepted"] == 1 and b not in states
        assert client.post(PATH, json=_batch("only-b"), headers={"authorization": f"Bearer {ingest_tokens[1]}"}).status_code == 200
    assert states[a].counts["accepted"] == 1 and states[b].counts["accepted"] == 1   # each batch landed in its own scope only


def test_an_unknown_token_is_refused_and_touches_nothing(ingest_authenticator, key_provider):
    from fastapi.testclient import TestClient

    from ..ingest import PATH

    app, states = _ingest_app(ingest_authenticator, key_provider)
    with TestClient(app) as client:
        r = client.post(PATH, json=_batch("x"), headers={"authorization": "Bearer no-such-token-0f3a"})
        assert r.status_code == 401
        assert client.post(PATH, json=_batch("x")).status_code == 401
    assert not states


# ---------------------------------------------------------------- the sealed envelope


def test_the_golden_batch_opens_to_its_payload_and_header():
    head, payload = envelope.open_sealed(vectors.SEED, vectors.BLOB)
    assert payload == vectors.PAYLOAD
    assert head.stream_id == vectors.STREAM_ID and head.seq == vectors.SEQ
    assert envelope.parse(vectors.BLOB).seq == vectors.SEQ


def test_the_golden_batch_is_refused_when_any_byte_moves():
    for pos in (0, 4, 5, 20, 40, 100, len(vectors.BLOB) - 1):
        bad = bytearray(vectors.BLOB)
        bad[pos] ^= 1
        with pytest.raises(SealError):
            envelope.open_sealed(vectors.SEED, bytes(bad))


def test_the_golden_batch_is_refused_by_another_key(tmp_path):
    other = KeyStore(tmp_path / "k", use_keyring=False)
    other.ensure()
    with pytest.raises(SealError):
        Receiver(other).peek(vectors.BLOB)


def _receiver(tmp_path):
    store = KeyStore(tmp_path / "keys", use_keyring=False)
    store.ensure()
    return store, Receiver(store)


def test_a_batch_delivered_twice_applies_once(tmp_path):
    store, rx = _receiver(tmp_path)
    blob = Sealer(store.public_key()).seal(b"one")
    first = rx.accept(blob)
    assert first is not None and first.payload == b"one"
    assert rx.accept(blob) is None
    assert rx.peek(blob) is None


def test_a_peeked_batch_counts_only_once_it_is_acked(tmp_path):
    store, rx = _receiver(tmp_path)
    blob = Sealer(store.public_key()).seal(b"one")
    opened = rx.peek(blob)
    assert rx.peek(blob) is not None   # not applied yet: still new
    rx.ack(opened)
    assert rx.peek(blob) is None


def test_reordered_batches_all_apply_once_and_the_spool_drains_in_order(tmp_path):
    store, rx = _receiver(tmp_path)
    sealer = Sealer(store.public_key())
    blobs = [sealer.seal(f"b{i}".encode()) for i in range(4)]
    spool = Spool(tmp_path / "spool")
    for i in (2, 0, 3, 1):
        spool.write(blobs[i])
    spool.write(blobs[2])   # a duplicate of one already spooled
    opened, rejected = rx.drain(spool)
    assert not rejected
    assert [o.payload for o in opened] == [b"b0", b"b1", b"b2", b"b3"]
    for o in opened:
        rx.ack(o)
    assert rx.drain(spool) == ([], [])
    live = Sealer(store.public_key())
    out_of_order = [live.seal(b"x0"), live.seal(b"x1"), live.seal(b"x2")]
    got = [rx.accept(out_of_order[i]) for i in (2, 0, 1, 2, 0)]
    assert [o.payload if o else None for o in got] == [b"x2", b"x0", b"x1", None, None]


def test_a_spooled_file_that_is_not_ours_is_left_rejected(tmp_path):
    store, rx = _receiver(tmp_path)
    spool = Spool(tmp_path / "spool")
    spool.write(vectors.BLOB)   # sealed to another key
    opened, rejected = rx.drain(spool)
    assert opened == [] and len(rejected) == 1


# ---------------------------------------------------------------- the world seed


def test_the_seed_validates_with_zero_errors(seed_doc):
    report = world.validate(seed_doc)
    assert report.errors == []


def _places(doc):
    out = {}
    for b in doc.get("buildings") or []:
        out[b["id"]] = {f["id"] for f in b.get("floors") or []}
    return out


def test_every_rule_and_the_fallback_name_a_building_and_floor_that_exist(seed_doc):
    places = _places(seed_doc)
    ids = []
    for rule in seed_doc.get("rules") or []:
        ids.append(rule["id"])
        place = rule.get("place") or {}
        assert place.get("building") in places, rule
        if place.get("floor") is not None:
            assert place["floor"] in places[place["building"]], rule
    assert len(ids) == len(set(ids)), "rule ids must be unique"
    fb = seed_doc.get("fallback") or {}
    place = fb.get("place") or fb
    if place.get("building") is not None:
        assert place["building"] in places, fb  # pragma: no cover
        if place.get("floor") is not None:
            assert place["floor"] in places[place["building"]], fb  # pragma: no cover


def test_the_seed_survives_a_json_round_trip_unchanged(seed_doc):
    assert world.validate(json.loads(world.canonical(seed_doc))).errors == []


# ---------------------------------------------------------------- the wire shape

BASE_EVENT_KEYS = {"id", "seq", "t_ms", "type", "agent", "target", "task", "tool", "text", "state", "runs", "occ"}
BASE_OCCUPANT_KEYS = {"occ", "slug", "state", "runs", "task", "tool"}
BASE_STAT_KEYS = {"runs_active", "wakeups_armed", "supervising", "waiting_human", "present", "shipped"}
BASE_QUEUE_KEYS = {"occ", "kind", "since", "stale", "busy"}
BASE_SNAPSHOT_KEYS = {"version", "seq", "cursor", "groups", "agents", "occupants", "stats", "queue", "recent", "source"}
BASE_STATUS_KEYS = {"upstream", "since", "last_ok", "tailed", "untailed", "now", "ambient"}


@pytest.mark.parametrize("name,base", [
    ("PUBLIC_EVENT_KEYS", BASE_EVENT_KEYS), ("PUBLIC_OCCUPANT_KEYS", BASE_OCCUPANT_KEYS),
    ("PUBLIC_STAT_KEYS", BASE_STAT_KEYS), ("PUBLIC_QUEUE_KEYS", BASE_QUEUE_KEYS),
])
def test_the_public_key_lists_never_lose_a_key(name, base):
    keys = getattr(views, name)
    assert len(keys) == len(set(keys)) and all(isinstance(k, str) for k in keys)
    assert base <= set(keys)


def test_the_snapshot_version_is_an_int():
    assert isinstance(SNAPSHOT_VERSION, int) and SNAPSHOT_VERSION >= 5


def test_a_snapshot_and_status_carry_the_pinned_shape_and_may_only_add(source_factory):
    case = source_factory()
    case.populate()
    case.poll()
    hub = case.hub
    snap = hub.view_for(FULL).snapshot(hub)
    assert BASE_SNAPSHOT_KEYS <= set(snap) and snap["version"] == SNAPSHOT_VERSION
    for o in snap["occupants"]:
        assert set(o) <= set(views.PUBLIC_OCCUPANT_KEYS)
    assert BASE_STAT_KEYS <= set(snap["stats"])
    for ev in snap["recent"]:
        assert set(ev) <= set(views.PUBLIC_EVENT_KEYS)  # pragma: no cover
    for q in snap["queue"]:
        assert set(q) <= set(views.PUBLIC_QUEUE_KEYS)  # pragma: no cover
    assert BASE_STATUS_KEYS <= set(hub.status(FULL))
    assert hub.status(FULL)["upstream"] == "ok"


# ---------------------------------------------------------------- the static chain

_REF = re.compile(r"""(?:\bsrc|\bhref)\s*=\s*["']([^"']+)["']""")
_IMPORT = re.compile(r"""(?:^|[\s;])(?:import\s+(?:[^'"()]*?\bfrom\s+)?|export\s+[^'"()]*?\bfrom\s+)["']([^"']+)["']""", re.M)


def _local(ref: str) -> str | None:
    parts = urlsplit(ref)
    if parts.scheme or parts.netloc or not parts.path or ref.startswith("data:"):
        return None
    return parts.path


def test_every_module_the_index_page_imports_resolves(static_dirs):
    chain = static.static_chain(static_dirs)
    index = chain.locate("index.html")
    assert index is not None, "no index.html in the static chain"
    todo = [(("index.html"), p) for p in (_local(r) for r in _REF.findall(index.read_text())) if p]
    seen, missing = set(), []
    while todo:
        origin, rel = todo.pop()
        rel = rel.lstrip("/") if rel.startswith("/") else rel
        key = (origin, rel)
        if key in seen:
            continue
        seen.add(key)
        hit = chain.locate(rel)
        if hit is None:
            missing.append(f"{origin} -> {rel}")  # pragma: no cover
            continue
        if hit.suffix == ".js":
            base = rel.rsplit("/", 1)[0] + "/" if "/" in rel else ""
            for ref in _IMPORT.findall(hit.read_text()):
                p = _local(ref)
                if p and (p.startswith(".") or not p.startswith("/")):
                    todo.append((rel, _normal(base + p)))
    assert not missing, missing


def _normal(path: str) -> str:
    out: list[str] = []
    for part in path.split("/"):
        if part == "..":
            if out:
                out.pop()
        elif part not in ("", "."):
            out.append(part)
    return "/".join(out)


def test_the_import_scan_finds_a_planted_missing_module(tmp_path):
    (tmp_path / "index.html").write_text('<script type="module" src="app.js"></script>')
    (tmp_path / "app.js").write_text("import { x } from './gone.js';\nexport * from './here.js';\n")
    (tmp_path / "here.js").write_text("import './sub/deep.js';\n")
    chain = static.static_chain([tmp_path])
    assert chain.locate("here.js") and chain.locate("sub/deep.js") is None
    assert _IMPORT.findall((tmp_path / "app.js").read_text()) == ["./gone.js", "./here.js"]
    assert _normal("a/b/../c/./d.js") == "a/c/d.js"
    assert _maybe(_wrap_value(3)) == 3 and _maybe(3) == 3
    assert _local("https://x/y.js") is None and _local("data:abc") is None and _local("a.js?v=2") == "a.js"
