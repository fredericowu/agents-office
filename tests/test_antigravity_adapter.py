"""The Antigravity CLI adapter (``agents_office.antigravity``): ``agy`` hooks feed the same emitter, privacy rules and hub.

The payloads below have the shape a real ``agy`` 1.6.4 headless session sent to a logging hook in ``~/.gemini/config/hooks.json``
(recorded 2026-12-31; every value replaced by a canary). Covered: the privacy canary over a whole Antigravity session (the payload
carries the prompt, tool arguments and tool output, so this is the test that matters), the event each Antigravity hook becomes, the
office state the hub derives, install/uninstall keeping the user's own named hooks, and the hook command answering exactly ``{}``.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from agents_office import antigravity, emitter, local
from agents_office.hub import Hub
from agents_office.push import PushSource

from test_plugin_emitter import CANARIES, PLUGIN, _capture, _opened, home  # noqa: F401 - the fixture is used by name
from test_push_waits import Clock, occ, settle

CONV = "SESSION-CANARY-ee9b5bfc"


def apayload(event, **extra):
    brain = f"/home/u/.gemini/antigravity-cli/brain/{CONV}"
    base = {"artifactDirectoryPath": brain, "conversationId": CONV, "rootConversationId": CONV,
            "cwd": "/home/u/SECRETDIR-CANARY/myproj", "hookEventName": event, "lastUserInput": "PROMPT-CANARY",
            "modelName": "gemini-x", "transcriptPath": f"{brain}/TRANSCRIPT-CANARY.jsonl",
            "workspacePaths": ["/home/u/SECRETDIR-CANARY/myproj"]}
    return {**base, **extra}


TOOL = {"args": {"CommandLine": "INPUT-CANARY", "toolSummary": "INPUT-CANARY"}, "id": "call_TOOLUSE-CANARY", "name": "run_command"}


@pytest.fixture(autouse=True)
def _no_hub(monkeypatch):
    """A SessionStart starts the self-hosted hub; these tests capture the post instead, so no hub process is left behind."""
    monkeypatch.setattr(emitter, "ensure_hub", lambda s: False)


SESSION = [
    ("SessionStart", apayload("SessionStart")),
    ("PreInvocation", apayload("PreInvocation", invocationNum=0, initialNumSteps=1)),
    ("PreToolUse", apayload("PreToolUse", stepIdx=2, toolCall=TOOL)),
    ("PostToolUse", apayload("PostToolUse", stepIdx=2, toolCall=TOOL, error="", result="OUTPUT-CANARY")),
    ("PostInvocation", apayload("PostInvocation", invocationNum=0, initialNumSteps=1)),
    ("PreInvocation", apayload("PreInvocation", invocationNum=1, initialNumSteps=3)),
    ("PostInvocation", apayload("PostInvocation", invocationNum=1, initialNumSteps=3)),
    ("Stop", apayload("Stop", executionNum=0, terminationReason="NO_TOOL_CALL", error="", fullyIdle=True,
                      continuationActive=False)),
]


@pytest.mark.parametrize("level", ["labels", "metadata"])
def test_privacy_canary_over_an_antigravity_session(home, monkeypatch, level):  # noqa: F811
    cfg = emitter.load_config(home)
    cfg["privacy"]["level"] = level
    emitter.save_config(home, cfg)
    sent = _capture(monkeypatch)
    for event, p in SESSION:
        assert all(o == "ok" for o in antigravity.hook(event, p))
    raw = b"".join(json.dumps(b).encode() for b in _opened(home, sent))
    for c in CANARIES:
        assert c.encode() not in raw, c
    kinds = [b["events"][0]["kind"] for b in _opened(home, sent)]
    assert kinds == ["session_start", "prompt", "tool_start", "tool_end", "stop"]


def test_each_antigravity_hook_maps_onto_a_claude_hook():
    assert antigravity.translate("PostInvocation", apayload("PostInvocation", invocationNum=0)) == []
    assert antigravity.translate("PreInvocation", apayload("PreInvocation", invocationNum=2)) == []
    assert antigravity.translate("SessionStart", {"cwd": "/x"}) == []   # no conversation id: nothing to attribute
    (h, p), = antigravity.translate("PostToolUse", apayload("PostToolUse", toolCall=TOOL, error="ERROR-CANARY"))
    assert h == "PostToolUseFailure" and p == {"session_id": CONV, "cwd": "/home/u/SECRETDIR-CANARY/myproj",
                                               "hook_event_name": h, "tool_name": "run_command",
                                               "tool_use_id": "call_TOOLUSE-CANARY"}
    (h, p), = antigravity.translate("Stop", apayload("Stop", terminationReason="ERROR", error="ERROR-CANARY"))
    assert h == "StopFailure" and "error" not in p
    (h, _), = antigravity.translate("Stop", apayload("Stop", terminationReason="USER_CANCELED"))
    assert h == "Stop"
    for event in antigravity.EVENTS:
        for name, _ in antigravity.translate(event, apayload(event, invocationNum=0, toolCall=TOOL)):
            assert name in emitter.KIND_OF


def test_the_office_shows_the_session_working_then_done(home, monkeypatch):  # noqa: F811
    """Each hook is its own process in real use, so its own ``seq``; here they share one, so step the clock between hooks."""
    sent = _capture(monkeypatch)

    def run(steps):
        for event, p in steps:
            monkeypatch.setattr(emitter, "T0_US", emitter.T0_US + 1000)
            antigravity.hook(event, p)
    run(SESSION[:3])
    events = [e for b in _opened(home, sent) for e in b["events"]]
    clock = Clock(events[-1]["ts"] / 1000)
    store = local.LocalPushState(clock=clock)
    hub = Hub([PushSource(store)], clock=clock)
    assert store.ingest(events)["rejected"] == 0
    settle(hub, clock)
    assert occ(hub, "cc:myproj")["state"] == "working"
    n = len(sent)
    run(SESSION[3:])
    clock.t += 1
    store.ingest([e for b in _opened(home, sent[n:]) for e in b["events"]])
    settle(hub, clock)
    assert occ(hub, "cc:myproj")["state"] == "done"


def test_nothing_runs_before_setup(tmp_path, monkeypatch):
    sent = _capture(monkeypatch)
    assert antigravity.hook("SessionStart", apayload("SessionStart"), env={"AGENTS_OFFICE_HOME": str(tmp_path)}) == []
    assert sent == [] and not (tmp_path / "run").exists()


def test_install_keeps_the_users_hooks_and_is_idempotent(tmp_path):
    cd = tmp_path / "config"
    cd.mkdir()
    mine = {"PostToolUse": [{"matcher": "run_command", "hooks": [{"command": "./lint.sh"}]}]}
    (cd / "hooks.json").write_text(json.dumps({"lint-checker": mine}))
    office = tmp_path / "x y" / "hooks" / "office"
    with pytest.raises(ValueError):   # no launcher there yet: refuse rather than wire hooks to nothing
        antigravity.install(cd, office)
    assert json.loads((cd / "hooks.json").read_text()) == {"lint-checker": mine}
    office.parent.mkdir(parents=True)
    office.write_text("")
    antigravity.install(cd, office)
    antigravity.install(cd, office)
    doc = json.loads((cd / "hooks.json").read_text())
    assert doc["lint-checker"] == mine and set(doc) == {"lint-checker", "agents-office"}
    assert antigravity.wired(cd) == list(antigravity.EVENTS)
    ours = doc["agents-office"]
    assert ours["Stop"][0]["command"] == f"sh '{office}' antigravity hook Stop"
    assert ours["PreToolUse"][0]["matcher"] == "*" and ours["PreToolUse"][0]["hooks"][0]["timeout"] == 5
    assert antigravity.uninstall(cd) is True and antigravity.uninstall(cd) is False
    assert json.loads((cd / "hooks.json").read_text()) == {"lint-checker": mine}
    (cd / "hooks.json").write_text("[]")
    with pytest.raises(ValueError):
        antigravity.install(cd, office)
    assert (cd / "hooks.json").read_text() == "[]"


def test_install_from_outside_the_plugin_copy_refuses(tmp_path, monkeypatch):
    """The pip package has no ``hooks/office`` next to it: ``install`` must say so, not write hooks that fail on every event."""
    monkeypatch.setattr(antigravity, "launcher", lambda: tmp_path / "missing" / "hooks" / "office")
    with pytest.raises(ValueError, match="no plugin launcher"):
        antigravity.install(tmp_path)
    assert not (tmp_path / "hooks.json").exists()


def test_the_hook_command_answers_an_empty_object_and_exits_0(home):  # noqa: F811
    """Antigravity parses a hook's stdout strictly (protojson): exactly one ``{}``, even on junk and before any hub is up."""
    for stdin in (json.dumps(apayload("SessionStart")), "not json", ""):
        r = subprocess.run(["sh", str(PLUGIN / "hooks" / "office"), "antigravity", "hook", "SessionStart"], input=stdin.encode(),
                           capture_output=True, timeout=30, env={"AGENTS_OFFICE_HOME": str(home), "AGENTS_OFFICE_INLINE": "1",
                                                                 "PATH": "/usr/bin:/bin", "AGENTS_OFFICE_PYTHON": sys.executable})
        assert r.returncode == 0 and r.stdout == b"{}\n"


def test_what_the_emitter_prints_never_reaches_antigravity(home, monkeypatch, capsys):  # noqa: F811
    import io

    from agents_office import plugin
    monkeypatch.setattr(emitter, "run", lambda *a, **k: print('{"systemMessage": "LEAK"}') or "ok")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(apayload("SessionStart"))))
    assert plugin.main(["antigravity", "hook", "SessionStart"]) == 0
    assert capsys.readouterr().out == "{}\n"
