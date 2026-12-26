"""E9: Claude waits on its human as run segments, so the office paints BLOCKED; clearing on the next event of the same scope,
on the transcript watcher's ``wait_end`` (Esc and "No" fire no hook) or on the 24 h TTL.

Acceptance: the recorded s2, s3 and s6 runs (tests/fixtures/push_waits.json) give BLOCKED while the prompt is open and clear it
the way the session really went; Esc clears; no BLOCKED for an idle prompt after a finished turn (Q8); a subagent never
unblocks its parent; no question text anywhere; cleared questions are named in ``answered``/``dismissed`` (N6).
"""
import asyncio
import json
from pathlib import Path

import pytest

from agents_office import placement, push, world
from agents_office.hub import Hub
from agents_office.push import PushSource, PushState
from agents_office.reducer import ASKER_GRACE_S, STALE_AFTER_S
from agents_office.transcript import MAX_LINE, TranscriptWatcher

T0 = 1_800_000_000.0
FIX = json.loads((Path(__file__).parent / "fixtures" / "push_waits.json").read_text())


class Clock:
    def __init__(self, t: float = T0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def make(clock=None, extra=()):
    clock = clock or Clock()
    store = PushState(clock=clock)
    hub = Hub([PushSource(store), *extra], clock=clock)
    return hub, store, clock


def settle(hub, clock, dt=push.REORDER_S + 0.01):
    """One tick. Returns what the reducer emitted (the hub drains it to its viewers; the ring keeps it)."""
    n = len(hub.reducer.ring)
    clock.t += dt
    asyncio.run(hub.poll_once())
    return list(hub.reducer.ring)[n:]


def ev(seq, kind, session="w", at=None, **kw):
    return {"session": session, "seq": seq, "ts": int((T0 + (seq if at is None else at)) * 1000), "kind": kind,
            "agent": "proj", **kw}


def occ(hub, slug="cc:proj"):
    (o,) = [o for o in hub.reducer.snapshot()["occupants"] if o["slug"] == slug]
    return o


def texts(evs):
    return [e.get("text") for e in evs]


def statuses(hub):
    return sorted(r["status"] for r in hub.reducer.runs.values())


class Replay:
    """Feeds one recorded run event by event, on its own clock, and drains the reducer after each step."""

    def __init__(self, name):
        self.steps = FIX["runs"][name]
        self.hub, self.store, self.clock = make()
        self.i = 0
        self.ring = []

    def to(self, at):
        """Deliver every event up to ``at`` seconds (each at its own time), then let the reorder buffer release."""
        while self.i < len(self.steps) and self.steps[self.i]["at"] <= at:
            s = self.steps[self.i]
            self.clock.t = T0 + s["at"]
            self.store.ingest([{**s["event"], "ts": int((T0 + s["at"]) * 1000)}])
            self.i += 1
        self.clock.t = max(self.clock.t, T0 + at)
        out = settle(self.hub, self.clock)
        self.ring += out
        return out

    def state(self):
        return occ(self.hub)["state"]

    def questions(self):
        return list(self.hub.reducer.questions.values())


def _canary_free(replay):
    blob = json.dumps([replay.hub.reducer.snapshot(), replay.ring, replay.store.view(),
                       [s.events for s in replay.store.sessions.values()]], default=str)
    for word in FIX["canary"]:
        assert word not in blob, word


# ---------------------------------------------------------------- the recorded runs


def test_s2_yes_after_15_s_then_esc_and_exit():
    r = Replay("s2")
    r.to(4.6)
    assert r.state() in ("working", "thinking")
    out = r.to(4.7)                                   # PermissionRequest: the segment ends, the figure waits
    assert r.state() == "blocked" and "Waiting for a human" in texts(out)
    assert len(r.questions()) == 1 and statuses(r.hub) == ["success"]
    first = r.questions()
    out = r.to(10.7)                                  # the Notification 6 s later is the same prompt: one wait
    assert r.state() == "blocked" and r.questions() == first and "Waiting for a human" not in texts(out)
    out = r.to(19.8)                                  # Yes: PostToolUse, the turn goes on in a new segment
    assert r.questions() == [] and r.state() in ("working", "thinking") and "Got an answer" in texts(out)
    assert statuses(r.hub) == ["running", "success"]
    r.to(21.9)
    assert statuses(r.hub) == ["success", "success"] and r.questions() == []
    r.to(36.8)                                        # the second prompt: blocked again
    assert r.state() == "blocked" and len(r.questions()) == 1
    r.to(45.0)                                        # Esc fires no hook and this run has no transcript: still waiting
    assert r.state() == "blocked"
    out = r.to(47.2)                                  # /exit: the wait closes unanswered
    assert r.questions() == [] and "Question dismissed" in texts(out) and "running" not in statuses(r.hub)
    _canary_free(r)


def test_s3_esc_cleared_by_the_next_prompt_then_an_answered_question():
    r = Replay("s3")
    r.to(4.9)
    assert r.state() == "blocked"
    r.to(18.0)                                        # Esc after 2 s, nothing reported: the prompt is still drawn
    assert r.state() == "blocked"
    out = r.to(19.0)                                  # the user typed a new prompt: the old one was refused
    assert "Question dismissed" in texts(out) and r.state() in ("working", "thinking")
    out = r.to(20.3)                                  # AskUserQuestion goes through PermissionRequest too
    assert r.state() == "blocked" and len(r.questions()) == 1 and "Waiting for a human" in texts(out)
    r.to(26.3)
    assert len(r.questions()) == 1
    out = r.to(30.3)                                  # answered: PostToolUse (its answers never reach the office)
    assert r.questions() == [] and "Got an answer" in texts(out) and r.state() in ("working", "thinking")
    r.to(46.0)
    assert "running" not in statuses(r.hub)
    _canary_free(r)


def test_s6_esc_reported_by_the_transcript_watcher_clears_and_ends_the_turn():
    r = Replay("s6")
    r.to(10.8)
    assert r.state() == "blocked" and len(r.questions()) == 1
    out = r.to(12.9)                                  # wait_end: Esc. The turn is over, no new segment starts
    assert r.questions() == [] and "Question dismissed" in texts(out)
    assert "running" not in statuses(r.hub) and r.state() != "blocked"
    assert len(r.hub.reducer.runs) == 1
    r.to(19.9)
    assert r.questions() == [] and "running" not in statuses(r.hub)
    _canary_free(r)


# ---------------------------------------------------------------- clearing rules


def test_no_blocked_for_an_idle_prompt_after_a_finished_turn():
    hub, store, clock = make()
    store.ingest([ev(1, "prompt"), ev(2, "stop"), ev(3, "notification", notification_type="idle_prompt")])
    settle(hub, clock)
    assert hub.reducer.questions == {} and occ(hub)["state"] != "blocked"
    clock.t += 120
    store.ingest([ev(4, "notification", notification_type="permission_prompt")])   # nothing open to wait on
    settle(hub, clock)
    assert hub.reducer.questions == {}


def test_a_late_notification_alone_starts_the_wait():
    hub, store, clock = make()
    store.ingest([ev(1, "prompt"), ev(2, "tool_start", tool="Bash", tool_use="t1"),
                  ev(3, "notification", notification_type="elicitation_dialog")])
    settle(hub, clock)
    assert occ(hub)["state"] == "blocked"
    store.ingest([ev(4, "notification", notification_type="nope")])
    settle(hub, clock)
    assert push.normalize(ev(4, "notification", notification_type="nope"), T0)["note"] == ""


def test_a_subagent_never_unblocks_its_parent():
    hub, store, clock = make()
    store.ingest([ev(1, "prompt"), ev(2, "tool_start", tool="Task", tool_use="task"),
                  ev(3, "subagent_start", subagent="sub", agent_type="Explore"),
                  ev(4, "tool_start", tool="Bash", tool_use="t1"), ev(5, "permission", tool="Bash")])
    settle(hub, clock)
    assert occ(hub)["state"] == "blocked"
    store.ingest([ev(6, "tool_start", tool="Grep", tool_use="g1", subagent="sub"),
                  ev(7, "tool_end", tool="Grep", tool_use="g1", subagent="sub"),
                  ev(8, "wait_end", tool_use="g1"),
                  ev(9, "subagent_stop", subagent="sub", agent_type="Explore")])
    settle(hub, clock)
    assert occ(hub)["state"] == "blocked" and len(hub.reducer.questions) == 1
    store.ingest([ev(10, "tool_end", tool="Bash", tool_use="t1")])
    settle(hub, clock)
    assert hub.reducer.questions == {} and occ(hub)["state"] in ("working", "thinking")


def test_a_waiting_subagent_is_not_cleared_by_the_turn_and_resumes_it():
    hub, store, clock = make()
    store.ingest([ev(1, "prompt"), ev(2, "subagent_start", subagent="sub", agent_type="Explore"),
                  ev(3, "tool_start", tool="Bash", tool_use="b1", subagent="sub"),
                  ev(4, "permission", tool="Bash", subagent="sub")])
    settle(hub, clock)
    assert occ(hub)["state"] == "blocked"
    store.ingest([ev(5, "tool_end", tool="Read", tool_use="other")])   # the turn's own scope: not the asking one
    settle(hub, clock)
    assert len(hub.reducer.questions) == 1
    store.ingest([ev(6, "tool_end", tool="Bash", tool_use="b1", subagent="sub")])
    settle(hub, clock)
    assert hub.reducer.questions == {} and occ(hub)["state"] in ("working", "thinking")


def test_wait_end_for_another_tool_use_is_ignored_and_stop_answers():
    hub, store, clock = make()
    store.ingest([ev(1, "prompt"), ev(2, "tool_start", tool="Bash", tool_use="t1"), ev(3, "permission", tool="Bash"),
                  ev(4, "wait_end", tool_use="t-other"), ev(5, "wait_end")])
    settle(hub, clock)
    assert len(hub.reducer.questions) == 1
    store.ingest([ev(6, "stop")])   # a hook denied it, or Claude went on: the turn finished
    out = settle(hub, clock)
    assert hub.reducer.questions == {} and "Got an answer" in texts(out)


def test_wait_end_with_nothing_waiting_changes_nothing():
    hub, store, clock = make()
    store.ingest([ev(1, "prompt"), ev(2, "tool_start", tool="Bash", tool_use="t1"), ev(3, "tool_end", tool="Bash",
                                                                                          tool_use="t1"),
                  ev(4, "wait_end", tool_use="t1")])
    settle(hub, clock)
    assert statuses(hub) == ["running"]


def test_blocked_turns_parked_after_an_hour_and_is_dropped_at_24_h():
    hub, store, clock = make()
    store.ingest([ev(1, "prompt"), ev(2, "tool_start", tool="Bash", tool_use="t1"), ev(3, "permission", tool="Bash")])
    settle(hub, clock)
    assert occ(hub)["state"] == "blocked"
    clock.t += push.TURN_STALE_S + 1                 # a wait is silent by nature: no turn timeout while it is open
    asyncio.run(hub.poll_once())
    assert len(hub.reducer.questions) == 1 and occ(hub)["state"] == "blocked"
    clock.t = T0 + 3 + ASKER_GRACE_S + 5
    asyncio.run(hub.poll_once())
    assert occ(hub)["state"] == "parked"
    clock.t = T0 + 3 + push.SESSION_TTL_S + 5        # past the session TTL, still kept while it waits
    asyncio.run(hub.poll_once())
    assert len(store.sessions) == 1 and len(hub.reducer.questions) == 1
    clock.t = T0 + 3 + push.WAIT_TTL_S + 1
    asyncio.run(hub.poll_once())
    assert store.sessions == {} and hub.reducer.questions == {}
    assert push.WAIT_TTL_S == STALE_AFTER_S


def test_a_waiting_session_is_not_the_first_dropped_by_the_session_cap():
    clock = Clock()
    store = PushState(clock=clock, max_sessions=2)
    hub, _, _ = make(clock=clock)
    store.ingest([ev(1, "prompt", "a"), ev(2, "tool_start", "a", tool="Bash", tool_use="t"), ev(3, "permission", "a", tool="Bash"),
                  ev(1, "prompt", "b"), ev(2, "stop", "b")])
    clock.t += 1
    store.release()
    store.ingest([ev(1, "prompt", "c")])
    clock.t += 1
    store.release()
    assert len(store.sessions) == 2 and any(s.fold["wait"] for s in store.sessions.values())


def test_the_wait_survives_compaction():
    clock = Clock()
    store = PushState(clock=clock, max_events_per_session=6)
    hub, _, _ = make(clock=clock)
    hub = Hub([PushSource(store)], clock=clock)
    store.ingest([ev(1, "prompt"), ev(2, "tool_start", tool="Bash", tool_use="t1"), ev(3, "permission", tool="Bash")]
                 + [ev(4 + i, "notification", notification_type="permission_prompt") for i in range(6)])
    settle(hub, clock)
    assert len(hub.reducer.questions) == 1
    store.ingest([ev(20, "tool_end", tool="Bash", tool_use="t1")])
    settle(hub, clock)
    assert hub.reducer.questions == {} and occ(hub)["state"] in ("working", "thinking")


# ---------------------------------------------------------------- N6: named clears with another, capped source


class CappedSource:
    """Another source whose question list is capped (complete=False), like the platform's newest-rows list."""

    name = "capped"
    needs_viewer = False
    state = ""

    async def feed(self, port, now):
        port.apply_questions([], False)
        return True

    def reset(self):
        pass

    def tail_counts(self):
        return 0, 0


def test_a_cleared_wait_is_named_so_a_capped_source_does_not_read_it_as_displaced():
    hub, store, clock = make(extra=[CappedSource()])
    store.ingest([ev(1, "prompt"), ev(2, "tool_start", tool="Bash", tool_use="t1"), ev(3, "permission", tool="Bash")])
    settle(hub, clock)
    assert occ(hub)["state"] == "blocked" and hub.reducer.queue_overflow
    store.ingest([ev(4, "tool_end", tool="Bash", tool_use="t1")])
    out = settle(hub, clock)
    assert "Got an answer" in texts(out)
    assert hub.reducer.occupants[next(iter(store.sessions))]["answered_at"] == clock.t


def test_dismissed_and_answered_ids_reach_the_port():
    store = PushState(clock=Clock())
    src = PushSource(store)
    calls = []

    class Port:
        class reducer:
            apply_runs = staticmethod(lambda rows: None)
            apply_run_events = staticmethod(lambda rid, evs: None)

        def set_roster(self, *a):
            return False

        def apply_questions(self, rows, complete=True, dismissed=frozenset(), answered=frozenset()):
            calls.append(({q["id"] for q in rows}, dismissed, answered))

    def step(*events):
        store.ingest(list(events))
        store.clock.t += 1
        asyncio.run(src.feed(Port(), store.clock.t))

    step(ev(1, "prompt"), ev(2, "tool_start", tool="Bash", tool_use="a"), ev(3, "permission", tool="Bash"))
    (qa,) = calls[-1][0]
    step(ev(4, "tool_end", tool="Bash", tool_use="a"))
    assert calls[-1] == (set(), frozenset(), frozenset({qa}))
    step(ev(5, "tool_start", tool="Bash", tool_use="b"), ev(6, "permission", tool="Bash"))
    (qb,) = calls[-1][0]
    step(ev(7, "wait_end", tool_use="b"))
    assert calls[-1] == (set(), frozenset({qb}), frozenset())
    src.reset()
    assert src._qids == set()


# ---------------------------------------------------------------- the waiting floor


def test_a_blocked_push_session_goes_to_the_waiting_floor_rule():
    hub, store, clock = make()
    doc = world.seed_doc()
    (nh,) = [r for r in doc["rules"] if r["match"].get("state") == ["blocked", "parked"]]
    hub.reducer.set_world(placement.compile(doc))
    store.ingest([ev(1, "prompt"), ev(2, "tool_start", tool="Bash", tool_use="t1")])
    settle(hub, clock)
    assert occ(hub).get("f") != nh["place"]["floor"]
    store.ingest([ev(3, "permission", tool="Bash")])
    settle(hub, clock)
    assert (occ(hub)["b"], occ(hub)["f"]) == (nh["place"]["building"], nh["place"]["floor"])
    store.ingest([ev(4, "tool_end", tool="Bash", tool_use="t1")])
    settle(hub, clock)
    assert occ(hub)["f"] != nh["place"]["floor"]


# ---------------------------------------------------------------- the transcript watcher


def _line(**kw):
    return json.dumps(kw) + "\n"


def _refusal(tool_use, stamp="2026-12-26T10:00:05.000Z", text="The user doesn't want to proceed with this tool use."):
    return _line(type="user", timestamp=stamp, message={"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": tool_use, "is_error": True, "content": text}]})


class Seq:
    def __init__(self):
        self.n = 100

    def __call__(self):
        self.n += 1
        return self.n


def test_the_watcher_reports_a_refused_tool_use_once_and_reads_no_text(tmp_path):
    p = tmp_path / "t.jsonl"
    p.write_text(_refusal("early") + _line(type="assistant", message={"content": [{"type": "text", "text": "hi"}]}))
    w = TranscriptWatcher(p, "sess-1", Seq(), clock=lambda: T0)
    assert w.poll() == []                              # nothing expected: a result from before any wait is skipped
    w.expect("early")
    assert w.poll() == []                              # and is not read again
    w.expect("tu-1")
    w.expect("")
    with p.open("a") as f:
        f.write(_line(type="user", message={"content": [{"type": "tool_result", "tool_use_id": "tu-1", "content": "ok"}]}))
        f.write("not json\n" + _line(type="user", message={"content": "plain"}) + _line(type="user", message=[]))
        f.write(_refusal("tu-1", text="SECRET-TEXT"))
    (out,) = w.poll()
    assert out == {"kind": "wait_end", "session": "sess-1", "seq": 101, "ts": 1798279205000, "tool_use": "tu-1"}
    assert "SECRET-TEXT" not in json.dumps(out)
    with p.open("a") as f:
        f.write(_refusal("tu-1"))
    assert w.poll() == []
    ev_ = push.normalize(out, T0)
    assert ev_["kind"] == "wait_end" and ev_["tool_use"] == push.normalize(ev(1, "tool_start", tool_use="tu-1"), T0)["tool_use"]


def test_the_watcher_handles_partial_lines_truncation_and_a_missing_file(tmp_path):
    p = tmp_path / "t.jsonl"
    w = TranscriptWatcher(p, "s", Seq(), clock=lambda: T0)
    w.expect("a")
    assert w.poll() == []                              # missing (saving turned off)
    line = _refusal("a", stamp="bad")
    p.write_text(line[:20])
    assert w.poll() == []
    with p.open("a") as f:
        f.write(line[20:])
    (out,) = w.poll()
    assert out["ts"] == int(T0 * 1000)                 # an unreadable time is the clock's
    w.expect("b")
    p.write_text(_refusal("b")[:30])                   # truncated: read from the start
    assert w.poll() == []
    new = tmp_path / "new.jsonl"
    new.write_text(_refusal("b") * 3)
    new.replace(p)                                     # replaced by another file: read from its start
    assert [e["tool_use"] for e in w.poll()] == ["b"]
    w.forget("zzz")
    w.expect("c")
    w.forget("c")
    with p.open("a") as f:
        f.write(_refusal("c"))
    assert w.poll() == []


def test_the_watcher_skips_a_huge_line_and_bounds_what_it_expects(tmp_path, monkeypatch):
    from agents_office import transcript
    monkeypatch.setattr(transcript, "MAX_LINE", 400)
    p = tmp_path / "t.jsonl"
    p.write_text("")
    w = TranscriptWatcher(p, "s", Seq(), clock=lambda: T0)
    for i in range(transcript.MAX_EXPECTED + 5):
        w.expect(f"x{i}")
    assert len(w._expected) == transcript.MAX_EXPECTED and "x0" not in w._expected
    big = _refusal("x10", text="y" * 1000)
    with p.open("a") as f:
        f.write(big[:500])
    assert w.poll() == []
    with p.open("a") as f:
        f.write(big[500:] + _refusal("x11"))
    assert [e["tool_use"] for e in w.poll()] == ["x11"]
    assert MAX_LINE > 400


def test_the_watcher_survives_an_unreadable_file(tmp_path, monkeypatch):
    p = tmp_path / "t.jsonl"
    p.write_text(_refusal("a"))
    w = TranscriptWatcher(p, "s", Seq())
    w.expect("a")
    import builtins
    real = builtins.open

    def boom(*a, **k):
        if str(a[0]) == str(p):
            raise PermissionError("denied")
        return real(*a, **k)

    monkeypatch.setattr(builtins, "open", boom)
    assert w.poll() == []


@pytest.mark.parametrize("kind,tool_use", [("tool_start", "t2"), ("tool_end", "t1"), ("tool_fail", "t1")])
def test_the_waited_tool_ending_or_a_new_tool_starting_answers(kind, tool_use):
    hub, store, clock = make()
    store.ingest([ev(1, "prompt"), ev(2, "tool_start", tool="Bash", tool_use="t1"), ev(3, "permission", tool="Bash"),
                  ev(4, kind, tool="Edit", tool_use=tool_use)])
    settle(hub, clock)
    assert hub.reducer.questions == {} and occ(hub)["state"] in ("working", "thinking")


@pytest.mark.parametrize("kind", ["tool_end", "tool_fail"])
def test_a_parallel_tool_of_the_same_scope_finishing_does_not_answer(kind):
    hub, store, clock = make()
    store.ingest([ev(1, "prompt"), ev(2, "tool_start", tool="Read", tool_use="r"), ev(3, "tool_start", tool="Bash", tool_use="b"),
                  ev(4, "permission", tool="Bash"), ev(5, kind, tool="Read", tool_use="r"), ev(6, kind, tool="Read")])
    settle(hub, clock)
    assert len(hub.reducer.questions) == 1 and occ(hub)["state"] == "blocked"
    (s,) = store.sessions.values()
    assert s.fold["closed"] == {}
    store.ingest([ev(7, "tool_end", tool="Bash", tool_use="b")])
    settle(hub, clock)
    assert hub.reducer.questions == {}


def test_open_tools_and_closed_waits_are_bounded(monkeypatch):
    monkeypatch.setattr(push, "MAX_OPEN_TOOLS", 2)
    monkeypatch.setattr(push, "MAX_CLOSED", 2)
    hub, store, clock = make()
    evs = [ev(1, "prompt")] + [ev(2 + i, "tool_start", tool="Read", tool_use=f"r{i}") for i in range(4)]
    seq = 10
    for i in range(3):
        evs += [ev(seq, "tool_start", tool="Bash", tool_use=f"b{i}"), ev(seq + 1, "permission", tool="Bash"),
                ev(seq + 2, "tool_end", tool="Bash", tool_use=f"b{i}")]
        seq += 3
    store.ingest(evs)
    settle(hub, clock)
    (s,) = store.sessions.values()
    assert len(s.fold["open"][""]) <= 2 and len(s.fold["closed"]) == 2
    assert set(s.fold["closed"].values()) == {"answered"}


def test_the_watcher_ignores_entries_that_are_not_user_results(tmp_path):
    p = tmp_path / "t.jsonl"
    w = TranscriptWatcher(p, "s", Seq(), clock=lambda: T0)
    w.expect("a")
    p.write_text(_line(type="assistant", message={"content": [{"type": "tool_result", "tool_use_id": "a", "is_error": True}]})
                 + json.dumps([1]) + "\n")
    assert w.poll() == []
