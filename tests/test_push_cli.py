"""Multi-CLI slice S1: the optional ``cli`` field on a pushed event, from ``push.normalize`` to the inspect panel.

A Claude event names no CLI (its bytes are the S0 golden output) and keeps the slug ``cc:<project>``. Another CLI names itself
(``"cli": "codex"``) and gets ``cc:<cli>.<project>``: the same project in two CLIs is two figures. The field is free text kept to
a safe charset, so a new CLI needs no hub release; it is not part of the dedupe id and there is no schema bump (a hub that does
not know it ignores it, like any unknown key).
"""
import asyncio

from agents_office import push
from agents_office.hub import Hub
from agents_office.local import LocalPushState
from agents_office.push import PushSource, PushState, normalize
from agents_office.views import View
from test_plugin_emitter import home  # noqa: F401 - a fixture

T0 = 1_800_000_000.0


class Clock:
    def __init__(self, t: float = T0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def ev(seq, kind, session="sess-1", **kw):
    return {"session": session, "seq": seq, "ts": int((T0 - 100 + seq) * 1000), "kind": kind, **kw}


def turn(session, cli=None, agent="proj"):
    a = {"agent": agent, "name": "My Project", **({"cli": cli} if cli is not None else {})}
    return [
        ev(0, "session_start", session, **a),
        ev(1, "prompt", session, **a),
        ev(2, "tool_start", session, tool="Read", tool_use="t1", **a),
        ev(3, "subagent_start", session, subagent="sub-1", agent_type="Explore", **a),
        ev(4, "subagent_stop", session, subagent="sub-1", agent_type="Explore", **a),
        ev(5, "tool_start", session, tool="Grep", tool_use="t2", **a),
    ]


def make(cls=PushState, **kw):
    clock = Clock()
    store = cls(clock=clock, **kw)
    hub = Hub([PushSource(store)], clock=clock)
    return hub, store, clock


def settle(hub, clock):
    clock.t += push.REORDER_S + 0.01
    asyncio.run(hub.poll_once())


def agents(snap):
    return {a["slug"]: a for a in snap["agents"]}


# ---------------------------------------------------------------- normalize


def test_a_claude_event_is_the_same_with_no_cli_or_cli_claude():
    plain = normalize(ev(0, "prompt", agent="proj"), T0)
    assert plain["agent"] == "cc:proj" and plain["cli"] == ""
    assert normalize(ev(0, "prompt", agent="proj", cli="claude"), T0) == plain
    assert normalize(ev(0, "prompt", agent="proj", cli="Claude"), T0) == plain


def test_another_cli_gets_its_own_slug_and_the_same_dedupe_id():
    plain = normalize(ev(0, "prompt", agent="proj"), T0)
    other = normalize(ev(0, "prompt", agent="proj", cli="codex"), T0)
    assert other["agent"] == "cc:codex.proj" and other["cli"] == "codex"
    assert other["id"] == plain["id"]   # the cli is not part of the id (the session hash already differs per CLI)


def test_the_cli_is_kept_to_a_safe_charset_and_never_splits_the_slug():
    e = normalize(ev(0, "prompt", agent="proj", cli="Open.Code:<script>"), T0)
    assert e["cli"] == "opencodescript" and e["agent"] == "cc:opencodescript.proj"
    for junk in (None, 7, ["codex"], {"x": 1}, "", "..::", "<>"):
        assert normalize(ev(0, "prompt", agent="proj", cli=junk), T0)["agent"] == "cc:proj", junk
    assert len(normalize(ev(0, "prompt", agent="proj", cli="x" * 500), T0)["cli"]) == 32


# ---------------------------------------------------------------- end to end through the hub


def test_the_same_project_in_two_clis_is_two_figures():
    hub, store, clock = make()
    store.ingest(turn("claude-sess") + turn("codex-sess", cli="codex"))
    settle(hub, clock)
    snap = hub.reducer.snapshot()
    rows = agents(snap)
    assert {"cc:proj", "cc:codex.proj"} <= set(rows)
    assert rows["cc:codex.proj"]["cli"] == "codex" and rows["cc:codex.proj"]["name"] == "My Project"
    assert "cli" not in rows["cc:proj"]   # a Claude roster row is unchanged
    seated = [o for o in snap["occupants"] if o["slug"] in ("cc:proj", "cc:codex.proj")]
    assert sorted(o["slug"] for o in seated) == ["cc:codex.proj", "cc:proj"]


def test_a_subagent_of_another_cli_is_named_for_its_cli():
    hub, store, clock = make()
    store.ingest(turn("claude-sess") + turn("codex-sess", cli="codex"))
    settle(hub, clock)
    rows = agents(hub.reducer.snapshot())
    assert "cli" not in rows["cc:Explore"]
    assert rows["cc:codex.Explore"]["cli"] == "codex"


def test_a_session_of_another_cli_that_names_no_project_is_its_cli():
    hub, store, clock = make()
    store.ingest([ev(0, "session_start", "s", cli="codex"), ev(1, "prompt", "s", cli="codex")])
    settle(hub, clock)
    rows = agents(hub.reducer.snapshot())
    assert rows["cc:codex"]["cli"] == "codex" and "cc:claude" not in rows


def test_the_inspect_panel_data_names_the_cli():
    hub, store, clock = make()
    store.ingest(turn("claude-sess") + turn("codex-sess", cli="codex"))
    settle(hub, clock)
    r = hub.reducer
    assert r.inspect_agent("cc:codex.proj")["cli"] == "codex"
    assert "cli" not in r.inspect_agent("cc:proj")
    occ = next(o["occ"] for o in r.occupants.values() if o["slug"] == "cc:codex.proj")
    assert r.inspect_session(occ)["agent"]["cli"] == "codex"
    occ = next(o["occ"] for o in r.occupants.values() if o["slug"] == "cc:proj")
    assert "cli" not in r.inspect_session(occ)["agent"]


def test_a_view_snapshot_carries_the_cli():
    hub, store, clock = make()
    store.ingest(turn("claude-sess") + turn("codex-sess", cli="codex"))
    settle(hub, clock)
    rows = agents(View("t", None, 0).snapshot(hub))
    assert rows["cc:codex.proj"]["cli"] == "codex" and "cli" not in rows["cc:proj"]


def test_the_cli_survives_compaction():
    hub, store, clock = make(max_events_per_session=4)
    store.ingest([ev(0, "session_start", "s", agent="proj", cli="codex")]
                 + [ev(i, "tool_start", "s", tool="Read", tool_use=f"t{i}") for i in range(1, 12)])
    settle(hub, clock)
    assert agents(hub.reducer.snapshot())["cc:codex.proj"]["cli"] == "codex"


def test_the_local_hub_carries_the_cli():
    hub, store, clock = make(LocalPushState)
    out = store.ingest(turn("codex-sess", cli="codex"))
    assert out["rejected"] == 0
    settle(hub, clock)
    assert agents(hub.reducer.snapshot())["cc:codex.proj"]["cli"] == "codex"


def test_the_inspect_panel_shows_the_cli_as_text():
    """The viewer side: the agent and session drawers append the CLI, as text (``el`` sets textContent), only when one is named."""
    from pathlib import Path
    js = (Path(__file__).resolve().parents[1] / "agents_office" / "frontend" / "inspect.js").read_text()
    assert "const cliText = (cli) => (cli ? ` · CLI: ${cli}` : '');" in js
    assert "${d.state}${cliText(d.cli)}`)];" in js                 # the agent drawer
    assert "+ cliText(d.agent.cli))];" in js                          # the session drawer
    assert "innerHTML" not in js.split("const cliText", 1)[1].split("\n", 2)[0]


def test_a_claude_and_another_cli_session_through_the_real_local_hub(home, monkeypatch):  # noqa: F811 - the home fixture
    """End to end: the real emitter (sealed, over a socket) into the real local app, one project in Claude and in a fake CLI."""
    import time

    from agents_office import emitter
    from agents_office.adapters import claude
    from test_adapter_contract import Fake
    from test_plugin_emitter import _Hub

    class Codexish(Fake):
        name = "codexish"

    monkeypatch.setattr(emitter, "ensure_hub", lambda s: False)
    port = emitter.load_config(home)["local"]["port"]
    cwd = "/home/u/SECRET-CANARY/proj"
    T0_US = int(time.time() * 1_000_000)
    with _Hub(home, port) as h:
        assert claude.ADAPTER.run("SessionStart", {"session_id": "c1", "cwd": cwd, "source": "startup"}, now_us=T0_US + 1) == "ok"
        assert claude.ADAPTER.run("UserPromptSubmit", {"session_id": "c1", "cwd": cwd}, now_us=T0_US + 2) == "ok"
        assert Codexish().run("begin", {"sid": "x1", "dir": cwd}, now_us=T0_US + 3) == "ok"
        assert Codexish().run("ask", {"sid": "x1", "dir": cwd}, now_us=T0_US + 4) == "ok"
        assert h.app.state.push.counts["rejected"] == 0
        time.sleep(push.REORDER_S + 0.1)
        asyncio.run(h.app.state.hub.poll_once())
        r = h.app.state.hub.reducer
        rows = agents(r.snapshot())
        assert rows["cc:proj"]["name"] == rows["cc:codexish.proj"]["name"] == "proj"
        assert "cli" not in rows["cc:proj"] and rows["cc:codexish.proj"]["cli"] == "codexish"
        assert {o["slug"] for o in r.occupants.values()} >= {"cc:proj", "cc:codexish.proj"}
        assert r.inspect_agent("cc:codexish.proj")["cli"] == "codexish"


def test_a_session_of_another_cli_that_names_no_display_name_drops_the_cli_prefix():
    """Review-1 follow-up: the session's own figure is named like its subagents (``proj``, not ``codex.proj``); the CLI shows apart."""
    hub, store, clock = make()
    store.ingest([ev(0, "session_start", "s", agent="proj", cli="codex"), ev(1, "prompt", "s", agent="proj", cli="codex")])
    settle(hub, clock)
    row = agents(hub.reducer.snapshot())["cc:codex.proj"]
    assert row["name"] == "proj" and row["cli"] == "codex"


def test_the_emitter_and_the_hub_name_a_cli_the_same_way():
    """The two copies of ``cli_name`` (the stdlib-only emitter's and the hub's) must agree, or the two sides disagree on slugs."""
    from agents_office import events
    for raw in ("codex", "Codex", "claude", "CLAUDE", "Open.Code:<script>", "a_b-c9", "x" * 500, "", "..::", "<>", " gemini ",
                None, 7, ["codex"], {"x": 1}):
        assert events.cli_name(raw) == push.cli_name(raw), raw
    assert events.CLI_MAX == push.CLI_MAX and events._CLI_RE.pattern == push._CLI_RE.pattern
