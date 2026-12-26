"""E8: PushSource, PushState and ``POST /ingest/v1/events``.

Acceptance: any batch permutation gives the same snapshot; duplicates count once; events that arrive with no viewer show on
connect; a hub restart mid-turn rebuilds the figure from the next event. Plus the privacy canary (nothing but the allowlisted
fields is ever held) and the route's refusals.
"""
import asyncio
import json
import random
from dataclasses import dataclass

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agents_office import push
from agents_office.hub import Hub, Source
from agents_office.ingest import PATH, IngestLimits, PushTarget, build_ingest_router
from agents_office.push import PushRegistry, PushSource, PushState, normalize
from agents_office.seal import KeyStore, Receiver, Sealer

T0 = 1_800_000_000.0
CANARY = "CANARY-do-not-store-7f3a"


class Clock:
    def __init__(self, t: float = T0):
        self.t = t

    def __call__(self) -> float:
        return self.t


@dataclass(frozen=True)
class _Access:
    kind: str = "full"
    buildings: frozenset | None = None

    @property
    def empty(self) -> bool:
        return False

    @property
    def is_full(self) -> bool:
        return True


FULL = _Access()


def ev(seq, kind, session="sess-1", **kw):
    return {"session": session, "seq": seq, "ts": int((T0 - 100 + seq) * 1000), "kind": kind, **kw}


def turn(session="sess-1", agent="proj"):
    """One Claude turn with tools, a permission prompt and a subagent."""
    a = {"agent": agent, "name": "My Project"}
    return [
        ev(0, "session_start", session, **a),
        ev(1, "prompt", session, **a),
        ev(2, "tool_start", session, tool="Read", tool_use="t1", **a),
        ev(3, "tool_end", session, tool="Read", tool_use="t1", **a),
        ev(4, "permission", session, tool="Bash", **a),
        ev(5, "tool_start", session, tool="Bash", tool_use="t2", **a),
        ev(6, "tool_fail", session, tool="Bash", tool_use="t2", **a),
        ev(7, "subagent_start", session, subagent="sub-1", agent_type="Explore", **a),
        ev(8, "tool_start", session, tool="Grep", tool_use="t3", subagent="sub-1", **a),
        ev(9, "tool_end", session, tool="Grep", tool_use="t3", subagent="sub-1", **a),
        ev(10, "subagent_stop", session, subagent="sub-1", agent_type="Explore", **a),
        ev(11, "tool_start", session, tool="mcp__aw-gateway__aw__kb__search", tool_use="t4", **a),
    ]


def make(clock=None, store=None):
    clock = clock or Clock()
    store = store or PushState(clock=clock)
    src = PushSource(store)
    hub = Hub([src], clock=clock)
    return hub, src, store, clock


def settle(hub, clock, dt=push.REORDER_S + 0.01):
    clock.t += dt
    asyncio.run(hub.poll_once())


def run_states(hub):
    return {rid: r["status"] for rid, r in hub.reducer.runs.items()}


# ---------------------------------------------------------------- the Source


def test_push_source_is_a_source_that_needs_no_viewer():
    src = PushSource(PushState())
    assert isinstance(src, Source)
    assert src.needs_viewer is False and src.configured()


def test_a_turn_becomes_a_working_figure_with_a_subagent_handed_off():
    hub, src, store, clock = make()
    store.ingest(turn())
    settle(hub, clock)
    snap = hub.reducer.snapshot()
    slugs = {a["slug"] for a in snap["agents"]}
    assert slugs == {"cc:proj", "cc:Explore"}
    assert {a["name"] for a in snap["agents"]} == {"My Project", "Explore"}
    occ = [o for o in snap["occupants"] if o["slug"] == "cc:proj"]
    assert len(occ) == 1 and occ[0]["state"] == "working" and occ[0]["runs"] == 1
    runs = list(hub.reducer.runs.values())
    main = next(r for r in runs if r["agent"] == "cc:proj")
    sub = next(r for r in runs if r["agent"] == "cc:Explore")
    assert main["status"] == "running" and main["initiator_kind"] == "human"
    assert sub["status"] == "success" and sub["parent_run_id"] == main["id"]
    assert sub["session_id"] != main["session_id"]
    assert "kb__search" in main["tool_names"] and "Grep" in sub["tool_names"]
    assert src.tail_counts() == (1, 0)
    assert hub.upstream == "ok"


def test_stop_finishes_the_turn_and_stop_fail_errors_it():
    hub, src, store, clock = make()
    store.ingest(turn() + [ev(12, "stop")])
    settle(hub, clock)
    assert set(run_states(hub).values()) == {"success"}
    store.ingest([ev(13, "prompt"), ev(14, "tool_start", tool="Read"), ev(15, "stop_fail")])
    settle(hub, clock)
    states = sorted(run_states(hub).values())
    assert states.count("error") == 1
    store.ingest([ev(16, "prompt"), ev(17, "prompt"), ev(18, "session_end")])
    settle(hub, clock)
    states = sorted(run_states(hub).values())
    assert states.count("cancelled") == 1 and "running" not in states


def test_permission_is_a_pending_question_until_the_next_event():
    hub, src, store, clock = make()
    store.ingest(turn()[:5])
    settle(hub, clock)
    qs = list(hub.reducer.questions.values())
    assert len(qs) == 1 and qs[0]["agent"] == "cc:proj" and qs[0]["status"] == "pending"
    assert qs[0]["run_id"] in hub.reducer.runs
    store.ingest([turn()[5]])
    settle(hub, clock)
    assert hub.reducer.questions == {}


def test_ghost_subagent_stop_and_unknown_subagent_are_ignored():
    hub, src, store, clock = make()
    store.ingest([ev(1, "prompt"), ev(2, "stop"), ev(3, "subagent_stop"), ev(4, "subagent_stop", subagent="never")])
    settle(hub, clock)
    assert list(run_states(hub).values()) == ["success"]


def test_feed_without_any_event_leaves_the_tower_alone():
    hub, src, store, clock = make()
    asyncio.run(hub.poll_once())
    assert src.state == "idle" and not hub.reducer.primed and hub.upstream == "idle"


def test_quiet_ticks_still_run_the_loop_tail_and_feed_nothing_new():
    hub, src, store, clock = make()
    store.ingest(turn())
    settle(hub, clock)
    calls = []
    hub.reducer.apply_runs = lambda rows: calls.append(rows)
    settle(hub, clock)
    assert calls == [] and hub.polled_at == clock.t


def test_reset_feeds_everything_again():
    hub, src, store, clock = make()
    store.ingest(turn())
    settle(hub, clock)
    hub._flush()
    assert hub.reducer.runs == {}
    settle(hub, clock)
    assert len(hub.reducer.runs) == 2


# ---------------------------------------------------------------- acceptance: order and duplicates


def _snapshot_after(batches):
    hub, src, store, clock = make()
    for b in batches:
        store.ingest(b)
    settle(hub, clock)
    return hub.reducer.snapshot(), run_states(hub)


def test_any_batch_permutation_gives_the_same_snapshot():
    events = turn("sess-1") + turn("sess-2", agent="other") + [ev(12, "stop", "sess-1")]
    want = _snapshot_after([events])
    rng = random.Random(8)
    for _ in range(25):
        shuffled = events[:]
        rng.shuffle(shuffled)
        cuts = sorted(rng.sample(range(1, len(shuffled)), 4))
        batches = [shuffled[i:j] for i, j in zip([0, *cuts], [*cuts, len(shuffled)])]
        rng.shuffle(batches)
        assert _snapshot_after(batches) == want


def test_late_events_beyond_the_window_still_fold_to_the_same_runs():
    events = turn() + [ev(12, "stop")]
    _, want = _snapshot_after([events])
    hub, src, store, clock = make()
    rev = list(reversed(events))
    for e in rev:   # one per tick, newest first: every one arrives after the buffer let the previous ones through
        store.ingest([e])
        settle(hub, clock)
    got = run_states(hub)
    assert {k: got[k] for k in want} == want
    assert "running" not in {v for k, v in got.items() if k not in want}   # provisional runs of the partial folds are closed
    occ = [o for o in hub.reducer.snapshot()["occupants"] if o["slug"] == "cc:proj"]
    assert [o["state"] for o in occ] == ["done"]


def test_duplicates_are_counted_once():
    hub, src, store, clock = make()
    events = turn()
    first = store.ingest(events)
    assert first == {"accepted": len(events), "duplicates": 0, "rejected": 0}
    again = store.ingest(events + events[:3])   # still in the buffer
    assert again == {"accepted": 0, "duplicates": len(events) + 3, "rejected": 0}
    settle(hub, clock)
    snap = hub.reducer.snapshot()
    third = store.ingest(events)   # already applied
    assert third["duplicates"] == len(events)
    settle(hub, clock)
    assert hub.reducer.snapshot()["occupants"] == snap["occupants"]
    assert store.counts["accepted"] == len(events)


def test_the_same_event_with_another_time_is_a_duplicate():
    a = ev(3, "tool_start", tool="Read", tool_use="t1")
    b = {**a, "ts": a["ts"] + 5000}
    assert normalize(a, T0)["id"] == normalize(b, T0)["id"]
    store = PushState(clock=Clock())
    assert store.ingest([a, b])["duplicates"] == 1


# ---------------------------------------------------------------- acceptance: no viewer, restart


def test_events_with_no_viewer_wake_the_hub_and_show_on_connect():
    clock = Clock()
    store = PushState(clock=clock)
    hub = Hub([PushSource(store)], clock=clock, tick_s=0.05)
    app = FastAPI()
    app.include_router(build_ingest_router(lambda ident: PushTarget(store, hub.wake), _Auth({"tok": "A"}),
                                           _NoKeys(), IngestLimits(allow_plain=True)))

    async def go():
        assert hub._task is None
        import httpx
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://hub") as c:
            r = await c.post(PATH, content=json.dumps({"v": 1, "events": turn()}),
                             headers={"authorization": "Bearer tok", "content-type": "application/json"})
        assert r.status_code == 200 and r.json()["accepted"] == len(turn())
        assert hub._task is not None and hub.subscribers == 0   # woken by the ingest, nobody watching
        clock.t += 1
        for _ in range(100):
            await asyncio.sleep(0.02)
            if hub.reducer.primed:
                break
        q = hub.subscribe(FULL)
        frames = [q.get_nowait() for _ in range(q.qsize())]
        await hub.stop()
        return frames

    frames = asyncio.run(go())
    snap = next(p for k, p in frames if k == "snapshot")
    assert any(o["slug"] == "cc:proj" and o["state"] == "working" for o in snap["occupants"])


def test_a_hub_restart_mid_turn_rebuilds_the_figure_from_the_next_event():
    hub, src, store, clock = make()
    store.ingest(turn()[:4])
    settle(hub, clock)
    # the process restarted: state and hub are both new; the session is mid-turn
    hub2, src2, store2, clock2 = make(clock=clock)
    store2.ingest([ev(40, "tool_start", tool="Edit", tool_use="t9", agent="proj")])
    settle(hub2, clock2)
    occ = [o for o in hub2.reducer.snapshot()["occupants"] if o["slug"] == "cc:proj"]
    assert len(occ) == 1 and occ[0]["state"] == "working"
    run = next(iter(hub2.reducer.runs.values()))
    assert run["status"] == "running" and run["initiator_kind"] == "other"
    # and the turn then ends normally
    store2.ingest([ev(41, "stop", agent="proj")])
    settle(hub2, clock2)
    assert run_states(hub2) == {run["id"]: "success"}


def test_a_new_hub_over_the_registry_state_shows_the_figure_at_once():
    clock = Clock()
    reg = PushRegistry(clock=clock)
    st = reg.state_for(("t1", "ws"))
    hub, src, _, _ = make(clock=clock, store=st)
    st.ingest(turn())
    settle(hub, clock)
    # the hosted entry holding ``hub`` was evicted; a new hub over the same scope's state
    assert reg.state_for(("t1", "ws")) is st
    hub2, _, _, _ = make(clock=clock, store=st)
    asyncio.run(hub2.poll_once())
    assert any(o["slug"] == "cc:proj" and o["state"] == "working" for o in hub2.reducer.snapshot()["occupants"])


# ---------------------------------------------------------------- privacy


def test_privacy_canary_nothing_but_allowlisted_fields_is_held():
    hub, src, store, clock = make()
    leak = {"prompt": CANARY, "tool_input": {"command": CANARY}, "tool_response": CANARY, "error": CANARY,
            "last_assistant_message": CANARY, "transcript_path": f"/home/u/.claude/{CANARY}.jsonl",
            "cwd": f"/home/u/{CANARY}", "message": CANARY, "session_id": CANARY}
    raw_session = "5b0e8f4e-raw-session-" + CANARY
    events = [{**e, **leak, "session": raw_session} for e in turn()]
    store.ingest(events)
    settle(hub, clock)
    blobs = [repr(store.sessions), repr(store.view()), json.dumps(hub.reducer.snapshot()), repr(hub.reducer.runs),
             repr(hub.reducer.questions), repr(list(hub.reducer.ring))]
    for b in blobs:
        assert CANARY not in b and "raw-session" not in b


def test_normalize_rejects_what_is_not_an_event():
    good = ev(1, "prompt")
    assert normalize(good, T0) is not None
    bad = [None, [], {**good, "kind": "Other"}, {**good, "session": ""}, {**good, "session": 7},
           {**good, "session": "x" * 300}, {**good, "seq": -1}, {**good, "seq": True}, {**good, "seq": "1"},
           {**good, "ts": 0}, {**good, "ts": 1.5}]
    assert all(normalize(b, T0) is None for b in bad)
    store = PushState()
    assert store.ingest(bad) == {"accepted": 0, "duplicates": 0, "rejected": len(bad)}


def test_normalize_clamps_a_future_time_and_shortens_tool_names():
    e = normalize({**ev(1, "tool_start"), "ts": int((T0 + 9999) * 1000), "tool": "mcp__aw-gateway__aw__kb__q"}, T0)
    assert e["t"] == T0 + push.FUTURE_SKEW_S and e["tool"] == "kb__q"
    assert normalize({**ev(1, "prompt"), "tool": "Read"}, T0)["tool"] == ""
    assert normalize(ev(1, "prompt"), T0)["agent"] == ""


def test_normalize_clamps_a_timestamp_too_large_for_a_float():
    e = normalize({**ev(1, "prompt"), "ts": int("9" * 400)}, T0)
    assert e is not None and e["t"] == T0 + push.FUTURE_SKEW_S


def test_a_session_with_no_agent_label_is_the_default_agent():
    hub, src, store, clock = make()
    store.ingest([ev(1, "prompt"), ev(2, "tool_start", tool="Read")])
    settle(hub, clock)
    assert [o["slug"] for o in hub.reducer.snapshot()["occupants"]] == ["cc:claude"]


# ---------------------------------------------------------------- bounds


def test_a_turn_with_no_event_for_half_an_hour_is_closed():
    hub, src, store, clock = make()
    store.ingest(turn()[:5])
    settle(hub, clock)
    assert hub.reducer.questions
    clock.t += push.TURN_STALE_S + 1
    asyncio.run(hub.poll_once())
    assert "running" not in run_states(hub).values() and hub.reducer.questions == {}
    store.ingest([ev(20, "tool_start", tool="Read")])   # it was alive after all
    settle(hub, clock)
    assert "running" in run_states(hub).values()


def test_old_sessions_are_forgotten_and_open_runs_are_closed_on_drop():
    clock = Clock()
    store = PushState(clock=clock, max_sessions=2)
    hub, src, _, _ = make(clock=clock, store=store)
    store.ingest([ev(1, "prompt", "a"), ev(2, "stop", "a"), ev(1, "prompt", "b"), ev(1, "prompt", "c")])
    settle(hub, clock)
    assert len(store.sessions) == 2          # "a" (finished) went first
    store.ingest([ev(1, "prompt", "d")])
    settle(hub, clock)
    assert len(store.sessions) == 2   # every one open: the oldest went, and the source closes its run
    assert sorted(run_states(hub).values()).count("cancelled") == 1
    clock.t += push.SESSION_TTL_S + 1
    assert store.release() and store.sessions == {}


def test_clear_forgets_every_session_and_the_buffer():
    hub, src, store, clock = make()
    store.ingest(turn())
    settle(hub, clock)
    store.ingest([ev(50, "tool_start", tool="Read")])
    store.clear()
    assert store.sessions == {} and store.pending() == 0
    asyncio.run(hub.poll_once())
    assert "running" not in run_states(hub).values()


def test_stop_ends_an_open_subagent_too():
    hub, src, store, clock = make()
    store.ingest(turn()[:8] + [ev(12, "stop")])
    settle(hub, clock)
    assert set(run_states(hub).values()) == {"success"}


def test_open_runs_are_never_dropped_by_the_run_cap():
    store = PushState(clock=Clock())
    n = push.MAX_RUNS_PER_SESSION + 3
    store.ingest([ev(0, "prompt")] + [ev(i + 1, "subagent_start", subagent=f"s{i}", agent_type="Explore") for i in range(n)])
    store.clock.t += 1
    store.release()
    assert len(store.view()["runs"]) == n + 1


def test_compaction_keeps_the_fold_and_makes_older_events_stale():
    clock = Clock()
    store = PushState(clock=clock, max_events_per_session=8)
    hub, src, _, _ = make(clock=clock, store=store)
    events = [ev(1, "prompt")] + [ev(i, "tool_start" if i % 2 else "tool_end", tool="Read", tool_use=f"t{i // 2}")
                                  for i in range(2, 20)]
    for e in events:
        store.ingest([e])
        clock.t += push.REORDER_S + 0.01
        store.release()
    s = next(iter(store.sessions.values()))
    assert s.floor > 0 and len(s.events) <= 8
    assert store.ingest([events[1]])["duplicates"] == 1     # below the floor
    settle(hub, clock)
    assert list(run_states(hub).values()) == ["running"]
    store.ingest([ev(30, "stop")])
    settle(hub, clock)
    assert list(run_states(hub).values()) == ["success"]


def test_finished_runs_per_session_are_capped():
    store = PushState(clock=Clock())
    n = push.MAX_RUNS_PER_SESSION + 5
    store.ingest([e for i in range(n) for e in (ev(2 * i, "prompt"), ev(2 * i + 1, "stop"))])
    store.clock.t += 1
    store.release()
    assert len(store.view()["runs"]) == push.MAX_RUNS_PER_SESSION


def test_next_due_and_the_buffer_hold():
    clock = Clock()
    store = PushState(clock=clock)
    assert store.next_due() is None
    store.ingest([ev(1, "prompt")])
    assert store.next_due() == pytest.approx(push.REORDER_S)
    assert store.release() is False and store.pending() == 1
    clock.t += push.REORDER_S
    assert store.next_due() == 0.0 and store.release() and store.pending() == 0


def test_an_event_already_applied_that_sits_in_the_buffer_again_is_stale():
    clock = Clock()
    store = PushState(clock=clock)
    e = normalize(ev(1, "prompt"), T0)
    store._buffer[e["id"]] = (clock.t, e)
    clock.t += 1
    store.release()
    store._buffer[e["id"]] = (clock.t, e)
    clock.t += 1
    store.release()
    assert store.counts["stale"] == 1


def test_registry_is_per_scope_and_bounded():
    reg = PushRegistry(max_scopes=2)
    a, b = reg.state_for("a"), reg.state_for("b")
    assert a is not b and reg.state_for("a") is a and reg.get("b") is b
    reg.state_for("c")
    assert len(reg) == 2 and reg.get("b") is None and reg.get("a") is a


# ---------------------------------------------------------------- the route


class _Auth:
    def __init__(self, tokens):
        self.tokens = tokens

    def authenticate(self, token):
        return self.tokens.get(token)


class _AsyncAuth(_Auth):
    async def authenticate(self, token):
        return self.tokens.get(token)


class _NoKeys:
    def receiver_for(self, identity):
        return None


class _Keys:
    def __init__(self, tmp_path):
        self.store = KeyStore(tmp_path / "keys", use_keyring=False)
        self.store.ensure()
        self._r = {}

    def receiver_for(self, identity):
        return self._r.setdefault(identity, Receiver(self.store))


def _app(tmp_path, limits=None, auth=None, keys=None, push_for=None):
    clock = Clock()
    reg = PushRegistry(clock=clock)
    woke = []
    keys = keys or _Keys(tmp_path)

    def default_push_for(identity):
        return PushTarget(reg.state_for(identity), lambda: woke.append(identity))

    app = FastAPI()
    app.include_router(build_ingest_router(push_for or default_push_for, auth or _Auth({"tok-a": "A", "tok-b": "B"}),
                                           keys, limits))
    return TestClient(app), reg, woke, keys, clock


def _sealed(keys, events, sealer=None):
    sealer = sealer or Sealer(keys.store.public_key())
    return sealer.seal(json.dumps({"v": 1, "events": events}).encode())


SEALED = {"authorization": "Bearer tok-a", "content-type": "application/octet-stream"}


def test_route_takes_a_sealed_batch_and_wakes_the_hub(tmp_path):
    client, reg, woke, keys, clock = _app(tmp_path)
    blob = _sealed(keys, turn())
    r = client.post(PATH, content=blob, headers=SEALED)
    assert r.status_code == 200 and r.json() == {"accepted": len(turn()), "duplicates": 0, "rejected": 0}
    assert woke == ["A"] and reg.get("A").pending() == len(turn())
    assert "access-control-allow-origin" not in r.headers
    again = client.post(PATH, content=blob, headers=SEALED)   # the same sealed batch re-delivered
    assert again.status_code == 200 and again.json()["duplicate_batch"] is True
    resealed = client.post(PATH, content=_sealed(keys, turn()), headers=SEALED)   # same events, a new batch
    assert resealed.json() == {"accepted": 0, "duplicates": len(turn()), "rejected": 0}


def test_route_keeps_token_a_out_of_b_scope(tmp_path):
    client, reg, woke, keys, clock = _app(tmp_path)
    client.post(PATH, content=_sealed(keys, turn("shared")), headers=SEALED)
    client.post(PATH, content=_sealed(keys, [ev(99, "prompt", "shared")]),
                headers={**SEALED, "authorization": "Bearer tok-b"})
    clock.t += 1
    a, b = reg.get("A"), reg.get("B")
    a.release(), b.release()
    assert len(a.view()["runs"]) == 2 and len(b.view()["runs"]) == 1
    assert b.counts["accepted"] == 1 and a.counts["accepted"] == len(turn())


def test_route_refusals(tmp_path):
    client, reg, woke, keys, clock = _app(tmp_path, limits=IngestLimits(max_body=4096, max_events=3))
    body = _sealed(keys, turn()[:2])
    assert client.post(PATH, content=body, headers={**SEALED, "origin": "http://evil"}).status_code == 403
    assert client.post(PATH, content=body, headers={"content-type": "application/octet-stream"}).status_code == 401
    assert client.post(PATH, content=body, headers={**SEALED, "authorization": "Bearer nope"}).status_code == 401
    assert client.post(PATH, content=body, headers={**SEALED, "authorization": "Basic tok-a"}).status_code == 401
    assert client.post(PATH, content=b"x" * 5000, headers=SEALED).status_code == 413
    assert client.post(PATH, content=body, headers={**SEALED, "content-length": "abc"}).status_code in (400, 413)
    plain = {"authorization": "Bearer tok-a", "content-type": "application/json"}
    assert client.post(PATH, content=json.dumps({"v": 1, "events": []}), headers=plain).status_code == 415
    assert client.post(PATH, content=b"junk-not-a-seal" * 200, headers=SEALED).json() == {"error": "bad_seal"}
    assert client.post(PATH, content=_sealed(keys, turn()), headers=SEALED).json() == {"error": "bad_batch"}   # > 3
    sealer = Sealer(keys.store.public_key())
    for doc in (b"not json", b"[]", json.dumps({"v": 2, "events": []}).encode(), json.dumps({"v": 1}).encode()):
        r = client.post(PATH, content=sealer.seal(doc), headers=SEALED)
        assert r.status_code == 400 and r.json() == {"error": "bad_batch"}
    assert woke == [] and reg.get("A") is None


def test_route_streamed_body_over_the_limit_is_refused(tmp_path):
    client, *_ = _app(tmp_path, limits=IngestLimits(max_body=100))

    def gen():
        for _ in range(10):
            yield b"x" * 50

    r = client.post(PATH, content=gen(), headers=SEALED)
    assert r.status_code == 413


def test_route_without_a_key_or_an_office(tmp_path):
    client, *_ = _app(tmp_path, keys=_NoKeys())
    assert client.post(PATH, content=b"x" * 2000, headers=SEALED).json() == {"error": "no_key"}
    keys = _Keys(tmp_path)
    client, *_ = _app(tmp_path, keys=keys, push_for=lambda identity: None)
    r = client.post(PATH, content=_sealed(keys, turn()[:1]), headers=SEALED)
    assert r.status_code == 404 and r.json() == {"error": "no_office"}


def test_route_plain_json_when_allowed_and_async_seams(tmp_path):
    clock = Clock()
    state = PushState(clock=clock)

    async def push_for(identity):
        return PushTarget(state)

    app = FastAPI()
    app.include_router(build_ingest_router(push_for, _AsyncAuth({"t": "A"}), _NoKeys(), IngestLimits(allow_plain=True)))
    client = TestClient(app)
    r = client.post(PATH, content=json.dumps({"v": 1, "events": turn() + [{"kind": "nope"}]}),
                    headers={"authorization": "Bearer t", "content-type": "application/json; charset=utf-8"})
    assert r.status_code == 200 and r.json() == {"accepted": len(turn()), "duplicates": 0, "rejected": 1}
