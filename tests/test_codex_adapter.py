"""The Codex CLI adapter (``agents_office.codex``): Codex hooks feed the same emitter, the same privacy rules and the same hub.

The payloads below have the shape a real Codex 0.162 session sends (recorded from a scripted session against a fake model; every
value replaced by a canary). Covered: the privacy canary over a whole Codex session, the event each Codex hook becomes, the
BLOCKED wait a self-hosted office shows for a Codex approval prompt, install/uninstall keeping the user's own hooks, and the hook
command staying silent and exiting 0.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from agents_office import codex, emitter, local

from test_plugin_emitter import CANARIES, PLUGIN, _capture, _opened, home  # noqa: F401 - the fixture is used by name
from agents_office.hub import Hub
from agents_office.push import PushSource
from test_push_waits import Clock, occ, settle


T0_US = 1_800_000_000_000_000


def cpayload(event, **extra):
    base = {"session_id": "SESSION-CANARY-01a2cd52", "turn_id": "TURN-CANARY", "cwd": "/home/u/SECRETDIR-CANARY/myproj",
            "transcript_path": "/home/u/.codex/sessions/TRANSCRIPT-CANARY.jsonl", "hook_event_name": event, "model": "gpt-x",
            "permission_mode": "default"}
    return {**base, **extra}


SESSION = [
    ("SessionStart", cpayload("SessionStart", source="startup")),
    ("UserPromptSubmit", cpayload("UserPromptSubmit", prompt="PROMPT-CANARY")),
    ("PreToolUse", cpayload("PreToolUse", tool_name="Bash", tool_use_id="call_TOOLUSE-CANARY",
                            tool_input={"command": "INPUT-CANARY"})),
    ("PermissionRequest", cpayload("PermissionRequest", tool_name="Bash", tool_input={"command": "INPUT-CANARY",
                                                                                       "description": "INPUT-CANARY"})),
    ("PostToolUse", cpayload("PostToolUse", tool_name="Bash", tool_use_id="call_TOOLUSE-CANARY",
                             tool_input={"command": "INPUT-CANARY"}, tool_response="OUTPUT-CANARY")),
    ("Stop", cpayload("Stop", stop_hook_active=False, last_assistant_message="ASSISTANT-CANARY")),
    ("SessionEnd", cpayload("SessionEnd", reason="other")),
]


@pytest.mark.parametrize("level", ["labels", "metadata"])
def test_privacy_canary_over_a_codex_session(home, monkeypatch, level):  # noqa: F811
    cfg = emitter.load_config(home)
    cfg["privacy"]["level"] = level
    emitter.save_config(home, cfg)
    sent = _capture(monkeypatch)
    for i, (event, p) in enumerate(SESSION):
        assert all(o == "ok" for o in codex.hook(event, p, now_us=T0_US + i * 1000))
    raw = b"".join(json.dumps(b).encode() for b in _opened(home, sent))
    for c in CANARIES:
        assert c.encode() not in raw, c
    kinds = [b["events"][0]["kind"] for b in _opened(home, sent)]
    assert kinds == ["session_start", "prompt", "tool_start", "permission", "notification", "tool_end", "stop", "session_end"]


def test_each_codex_hook_maps_onto_a_claude_hook():
    assert codex.translate("Compact", cpayload("Compact")) == []
    assert [h for h, _ in codex.translate("Interrupt", cpayload("Interrupt"))] == ["Stop"]
    (h1, p1), (h2, p2) = codex.translate("PermissionRequest", cpayload("PermissionRequest", tool_name="Bash"))
    assert (h1, h2) == ("PermissionRequest", "Notification") and p2["notification_type"] == "permission_prompt"
    assert "transcript_path" not in p1 and "transcript_path" not in p2   # the watcher reads Claude transcripts only
    assert {h for h, _ in codex.EVENTS.values()} <= set(emitter.KIND_OF)


def test_a_codex_approval_prompt_is_blocked_in_a_self_hosted_office(home, monkeypatch):  # noqa: F811
    """The local hub drops ``permission`` (approvals off); the notification the adapter adds is what paints BLOCKED."""
    sent = _capture(monkeypatch)
    for i, (event, p) in enumerate(SESSION[:4]):   # one process per hook in real life: each has its own start time
        codex.hook(event, p, now_us=T0_US + i * 1000)
    events = [e for b in _opened(home, sent) for e in b["events"]]
    clock = Clock(events[-1]["ts"] / 1000)
    store = local.LocalPushState(clock=clock)   # the self-hosted hub's own ingest: it drops ``permission``
    hub = Hub([PushSource(store)], clock=clock)
    assert store.ingest(events)["rejected"] == 1
    settle(hub, clock)
    assert occ(hub, "cc:myproj")["state"] == "blocked"


def test_nothing_runs_before_setup(tmp_path, monkeypatch):
    sent = _capture(monkeypatch)
    assert codex.hook("SessionStart", cpayload("SessionStart", source="startup"), env={"AGENTS_OFFICE_HOME": str(tmp_path)}) == []
    assert sent == [] and not (tmp_path / "run").exists()


def test_install_keeps_the_users_hooks_and_is_idempotent(tmp_path):
    ch = tmp_path / "codex"
    ch.mkdir()
    mine = {"hooks": [{"type": "command", "command": "my-linter"}]}
    (ch / "hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [mine]}, "other": 1}))
    office = Path("/opt/x y/plugins/agents-office/hooks/office")
    codex.install(ch, office)
    codex.install(ch, office)
    doc = json.loads((ch / "hooks.json").read_text())
    assert doc["other"] == 1 and doc["hooks"]["PreToolUse"][0] == mine and len(doc["hooks"]["PreToolUse"]) == 2
    assert sorted(codex.wired(ch)) == sorted(codex.EVENTS)
    cmd = doc["hooks"]["Stop"][0]["hooks"][0]["command"]
    assert cmd == "sh '/opt/x y/plugins/agents-office/hooks/office' codex hook Stop  # agents-office"
    assert codex.uninstall(ch) == len(codex.EVENTS)
    assert json.loads((ch / "hooks.json").read_text()) == {"hooks": {"PreToolUse": [mine]}, "other": 1}
    (ch / "hooks.json").write_text("[]")
    with pytest.raises(ValueError):
        codex.install(ch, office)
    assert (ch / "hooks.json").read_text() == "[]"


def test_the_hook_command_prints_nothing_and_exits_0(home):  # noqa: F811
    """Codex reads a hook's stdout (a decision, or model context): the launcher's command mode must stay silent, even on junk."""
    for stdin in (json.dumps(cpayload("SessionStart", source="startup")), "not json", ""):
        r = subprocess.run(["sh", str(PLUGIN / "hooks" / "office"), "codex", "hook", "SessionStart"], input=stdin.encode(),
                           capture_output=True, timeout=30, env={"AGENTS_OFFICE_HOME": str(home), "AGENTS_OFFICE_INLINE": "1",
                                                                 "PATH": "/usr/bin:/bin", "AGENTS_OFFICE_PYTHON": sys.executable})
        assert r.returncode == 0 and r.stdout == b""


def test_what_the_emitter_prints_never_reaches_codex(home, monkeypatch, capsys):  # noqa: F811
    """The emitter prints a ``systemMessage`` line on some SessionStarts (Claude shows it); Codex would take it as hook output."""
    import io

    from agents_office import plugin
    monkeypatch.setattr(emitter, "run", lambda *a, **k: print('{"systemMessage": "LEAK"}') or "ok")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(cpayload("SessionStart", source="startup"))))
    assert plugin.main(["codex", "hook", "SessionStart"]) == 0
    assert capsys.readouterr().out == ""


def test_install_refuses_without_a_plugin_launcher(tmp_path, monkeypatch):
    """From the source package or a pip install there is no ``hooks/office`` next to the module: wiring it would be a dead hook."""
    monkeypatch.setattr(codex, "launcher", lambda: tmp_path / "no" / "hooks" / "office")
    with pytest.raises(ValueError):
        codex.install(tmp_path)
    assert not (tmp_path / "hooks.json").exists()


def test_the_plugins_own_copy_finds_its_launcher(tmp_path):
    r = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); from agents_office import codex; "
                        "print(codex.launcher())", str(PLUGIN / "lib")], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and Path(r.stdout.strip()) == (PLUGIN / "hooks" / "office").resolve()
