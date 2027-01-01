"""What only the Codex adapter (``agents_office.adapters.codex``) does; the shared contract (privacy canary over the recorded session,
silence before setup, the hook entry, the four verbs) runs in ``tests/test_adapter_contract.py`` over ``tests/fixtures/adapters/codex``.

Covered here: the native hook table, the BLOCKED wait a self-hosted office shows for a Codex approval prompt, the ``hooks.json``
wiring (the user's own hooks kept, idempotent, pointing at the stable copy, a PoC #38 install cleaned up) and the declared gaps.
Every config home is a throwaway folder under ``tmp_path``: nothing here reads or writes a real ``~/.codex``.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from agents_office import adapters, bundle, emitter, events, local, plugin
from agents_office.hub import Hub
from agents_office.push import PushSource
from test_plugin_emitter import PLUGIN, _capture, _opened, home  # noqa: F401 - home is a fixture
from test_push_waits import Clock, occ, settle

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "adapters" / "codex" / "session.json"
T0_US = 1_800_000_000_000_000
CODEX = adapters.get("codex") if "codex" in adapters.NAMES else None
LAUNCHER = Path("/opt/x y/.agents-office/bundle/hooks/office")


def session() -> list:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["events"]


def test_codex_is_registered_after_claude():
    assert adapters.NAMES[0] == "claude" and "codex" in adapters.NAMES
    a = adapters.get("codex")
    assert a.name == "codex" and a.label == "Codex CLI" and a.hook_reply == ""   # Codex reads a hook's stdout: print nothing


def test_each_codex_hook_becomes_its_canonical_kind():
    p = {"session_id": "s", "cwd": "/w/proj", "tool_name": "Bash", "tool_use_id": "call_1", "agent_id": "a1", "agent_type": "worker"}
    table = {name: [e.kind for e in CODEX.translate(name, p)] for name in CODEX.HOOKS}
    assert table == {"SessionStart": ["session_start"], "UserPromptSubmit": ["prompt"], "PreToolUse": ["tool_start"],
                     "PermissionRequest": ["permission", "notification"], "PostToolUse": ["tool_end"],
                     "SubagentStart": ["subagent_start"], "SubagentStop": ["subagent_stop"], "Stop": ["stop"],
                     "Interrupt": ["stop"], "SessionEnd": ["session_end"]}
    assert CODEX.translate("PreCompact", p) == [] and CODEX.translate("PostCompact", p) == []


def test_a_permission_request_also_raises_the_permission_prompt_notification():
    perm, note = CODEX.translate("PermissionRequest", {"session_id": "s", "cwd": "/w/proj", "tool_name": "Bash"})
    assert (perm.kind, perm.tool) == ("permission", "Bash")
    assert (note.kind, note.notification_type, note.session, note.cwd) == ("notification", "permission_prompt", "s", "/w/proj")


def test_a_codex_approval_prompt_is_blocked_in_a_self_hosted_office(home, monkeypatch):  # noqa: F811
    """A self-hosted hub drops ``permission`` (approvals off); the notification the adapter adds is what paints BLOCKED, on the
    figure of its own CLI: ``cc:codex.<project>``, not the Claude figure of the same project."""
    sent = _capture(monkeypatch)
    for i, (name, p) in enumerate(session()[:4]):   # one process per hook in real life: each has its own start time
        CODEX.run(name, p, now_us=T0_US + i * 1000)
    evs = [e for b in _opened(home, sent) for e in b["events"]]
    assert [e["kind"] for e in evs] == ["session_start", "prompt", "tool_start", "permission", "notification"]
    assert {e["cli"] for e in evs} == {"codex"}
    assert evs[3]["seq"] + 1 == evs[4]["seq"]   # the two events of one hook keep the order Codex fired them in
    clock = Clock(evs[-1]["ts"] / 1000)
    store = local.LocalPushState(clock=clock)
    hub = Hub([PushSource(store)], clock=clock)
    assert store.ingest(evs)["rejected"] == 1
    settle(hub, clock)
    assert occ(hub, "cc:codex.myproj")["state"] == "blocked"


def test_no_transcript_is_watched_for_a_codex_session(home, monkeypatch):  # noqa: F811
    """The transcript watcher reads Claude's transcript format; a Codex rollout path never reaches it."""
    _capture(monkeypatch)
    spawned = []
    monkeypatch.setattr(emitter, "spawn_watch", lambda *a, **k: spawned.append(a))
    name, p = session()[3]
    assert name == "PermissionRequest" and "transcript_path" in p
    CODEX.run(name, p, now_us=T0_US)
    assert spawned == [] and not list((home / "run").rglob("transcript"))


def test_install_keeps_the_users_hooks_is_idempotent_and_uninstall_restores_the_file(tmp_path):
    ch = tmp_path / "codex"
    ch.mkdir()
    mine = {"hooks": [{"type": "command", "command": "my-linter"}]}
    original = {"hooks": {"PreToolUse": [mine]}, "other": 1}
    (ch / "hooks.json").write_text(json.dumps(original))
    assert CODEX.install(ch, LAUNCHER) == list(CODEX.HOOKS)
    CODEX.install(ch, LAUNCHER)
    doc = json.loads((ch / "hooks.json").read_text())
    assert doc["other"] == 1 and doc["hooks"]["PreToolUse"][0] == mine and len(doc["hooks"]["PreToolUse"]) == 2
    cmd = doc["hooks"]["Stop"][0]["hooks"][0]
    assert cmd == {"type": "command", "command": 'sh "/opt/x y/.agents-office/bundle/hooks/office" codex hook Stop', "timeout": 2}
    assert CODEX.wired(ch).wired == tuple(CODEX.HOOKS) and CODEX.wired(ch).missing == ()
    assert CODEX.uninstall(ch) == len(CODEX.HOOKS)
    assert json.loads((ch / "hooks.json").read_text()) == original
    assert CODEX.uninstall(ch) == 0


def test_install_creates_the_config_folder_and_a_private_file(tmp_path):
    ch = tmp_path / "new" / "codex"
    CODEX.install(ch, LAUNCHER)
    assert (ch / "hooks.json").is_file()
    if sys.platform != "win32":
        assert (ch / "hooks.json").stat().st_mode & 0o077 == 0


def test_a_hooks_file_it_does_not_understand_is_left_alone(tmp_path):
    ch = tmp_path / "codex"
    ch.mkdir()
    for junk in ("[]", '{"hooks": []}', "not json"):
        (ch / "hooks.json").write_text(junk)
        with pytest.raises(ValueError):
            CODEX.install(ch, LAUNCHER)
        with pytest.raises(ValueError):
            CODEX.uninstall(ch)
        assert (ch / "hooks.json").read_text() == junk
        assert CODEX.wired(ch).wired == ()


def test_install_replaces_a_proof_of_concept_install(tmp_path):
    """PoC #38 wired ``sh '<plugin cache>/hooks/office' codex hook <Event>  # agents-office``: a path that dies on the next Claude
    plugin update. Installing the adapter replaces those entries, and uninstall removes them too."""
    ch = tmp_path / "codex"
    ch.mkdir()
    old = "sh '/home/u/.claude/plugins/cache/m/agents-office/0.4.3/hooks/office' codex hook Stop  # agents-office"
    (ch / "hooks.json").write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": old}]}]}}))
    CODEX.install(ch, LAUNCHER)
    stops = json.loads((ch / "hooks.json").read_text())["hooks"]["Stop"]
    assert [g["hooks"][0]["command"] for g in stops] == ['sh "/opt/x y/.agents-office/bundle/hooks/office" codex hook Stop']
    (ch / "hooks.json").write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": old}]}]}}))
    assert CODEX.uninstall(ch) == 1 and json.loads((ch / "hooks.json").read_text()) == {"hooks": {}}


def test_a_foreign_hook_that_merely_mentions_codex_is_not_ours(tmp_path):
    ch = tmp_path / "codex"
    ch.mkdir()
    theirs = [{"hooks": [{"type": "command", "command": 'sh "/usr/local/bin/other" codex hook Stop'}]},
              {"hooks": [{"type": "command", "command": "echo codex hook Stop # agents-office fan"}]}]
    (ch / "hooks.json").write_text(json.dumps({"hooks": {"Stop": theirs}}))
    assert CODEX.uninstall(ch) == 0 and CODEX.wired(ch).wired == ()


def test_the_config_home_is_codex_home_then_the_default(tmp_path):
    assert CODEX.config_home(str(tmp_path / "a")) == tmp_path / "a"
    assert CODEX.config_home(None, {"CODEX_HOME": str(tmp_path / "b")}) == tmp_path / "b"
    assert CODEX.config_home(None, {}) == Path.home() / ".codex"


def test_the_declared_gaps():
    assert CODEX.caps.gaps() == ["a refused prompt clears only on the next prompt", "no tool failure", "no turn failure"]


def test_office_codex_install_wires_the_stable_copy_and_status_names_the_gaps(home, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(bundle, "source", lambda start=None: PLUGIN)   # run as the plugin's copy
    ch = tmp_path / "codex"
    lines: list[str] = []
    assert plugin.main(["codex", "install", "--config-dir", str(ch)], out=lines.append) == 0
    cmd = json.loads((ch / "hooks.json").read_text())["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    assert cmd == bundle.command(bundle.launcher(home), "codex", "hook", "SessionStart")
    assert (home / "bundle" / "hooks" / "office").is_file()
    lines.clear()
    assert plugin.main(["codex", "status", "--config-dir", str(ch)], out=lines.append) == 0
    assert lines[0].startswith("Codex CLI: wired: SessionStart, UserPromptSubmit")
    assert any("review" in line and "hooks" in line for line in lines)   # Codex asks the user to trust new hooks once
    assert lines[-1] == ("Codex CLI: the office will not show: a refused prompt clears only on the next prompt, no tool failure, "
                         "no turn failure")
    assert plugin.main(["codex", "uninstall", "--config-dir", str(ch)], out=lines.append) == 0
    assert not (ch / "hooks.json").exists() and list(ch.iterdir()) == [] and not (home / "bundle").exists()


def test_the_wired_command_runs_silently_through_the_plugin_launcher(home):  # noqa: F811
    """What Codex runs: ``sh <launcher> codex hook <Event>``, payload on stdin. Exit 0 and empty stdout, even on junk."""
    name, p = session()[0]
    for stdin in (json.dumps(p), "not json", ""):
        r = subprocess.run(["sh", str(PLUGIN / "hooks" / "office"), "codex", "hook", name], input=stdin.encode(),
                           capture_output=True, timeout=30, env={"AGENTS_OFFICE_HOME": str(home), "AGENTS_OFFICE_INLINE": "1",
                                                                 "PATH": "/usr/bin:/bin", "AGENTS_OFFICE_PYTHON": sys.executable})
        assert r.returncode == 0 and r.stdout == b"", r.stderr


def test_every_kind_the_table_names_is_a_wire_kind():
    assert {k for kinds in CODEX.HOOKS.values() for k in kinds} <= events.KINDS


def test_a_users_command_sharing_a_group_with_ours_is_kept(tmp_path):
    """Only our commands go: a group that also holds the user's own command keeps it (and stays)."""
    ch = tmp_path / "codex"
    ch.mkdir()
    mine = {"type": "command", "command": "my-linter"}
    ours = {"type": "command", "command": CODEX.hook_command(LAUNCHER, "Stop"), "timeout": 2}
    (ch / "hooks.json").write_text(json.dumps({"hooks": {"Stop": [{"matcher": "x", "hooks": [ours, mine]}]}}))
    CODEX.install(ch, LAUNCHER)
    stops = json.loads((ch / "hooks.json").read_text())["hooks"]["Stop"]
    assert stops[0] == {"matcher": "x", "hooks": [mine]} and stops[1]["hooks"] == [ours]
    assert CODEX.uninstall(ch) == len(CODEX.HOOKS)
    assert json.loads((ch / "hooks.json").read_text()) == {"hooks": {"Stop": [{"matcher": "x", "hooks": [mine]}]}}
