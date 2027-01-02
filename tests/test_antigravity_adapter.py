"""What only the Antigravity CLI adapter (``agents_office.adapters.antigravity``) has; the shared contract is in
``tests/test_adapter_contract.py`` and runs over its fixture (``tests/fixtures/adapters/antigravity/session.json``).

Covered here: the event map (the first model call of a turn is the prompt, later ones are not sent, a failed tool or turn), the
office figure the hub derives (``cc:antigravity.<project>``, working then done), the named ``agents-office`` entry in
``hooks.json`` (the user's own named hooks kept, idempotent, wired to the stable copy), reading the event name from the camelCase
payload, and the launcher answering exactly ``{}``. Every config folder is a throwaway one under ``tmp_path``: the real
``~/.gemini`` is never read or written.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

import pytest

from agents_office import adapters, bundle, emitter, local
from agents_office.adapters import antigravity
from agents_office.hub import Hub
from agents_office.push import PushSource

from test_plugin_emitter import PLUGIN, _capture, _opened, home  # noqa: F401 - the fixture is used by name
from test_push_waits import Clock, occ, settle

ROOT = Path(__file__).resolve().parent.parent
FX = json.loads((ROOT / "tests" / "fixtures" / "adapters" / "antigravity" / "session.json").read_text(encoding="utf-8"))
A = adapters.get("antigravity")


def payload(event: str, **extra) -> dict:
    """The fixture's first payload of ``event``, with ``extra`` on top."""
    return {**next(p for n, p in FX["events"] if n == event), **extra}


@pytest.fixture(autouse=True)
def _no_hub(monkeypatch):
    """A SessionStart starts the self-hosted hub; these tests capture the post instead, so no hub process is left behind."""
    monkeypatch.setattr(emitter, "ensure_hub", lambda s: False)


def test_it_is_registered_and_declares_its_gaps():
    assert "antigravity" in adapters.NAMES and A is antigravity.ADAPTER
    assert A.hook_reply == "{}" and not A.self_wired
    assert A.caps.gaps() == ["no session end", "no waiting state", "no subagents"]


def test_each_antigravity_hook_maps_onto_a_canonical_kind():
    kind = lambda n, p: [e.kind for e in A.translate(n, p)]  # noqa: E731
    assert kind("PreInvocation", payload("PreInvocation", invocationNum=0)) == ["prompt"]
    assert kind("PreInvocation", payload("PreInvocation", invocationNum=2)) == []   # every model call of a turn fires one
    assert kind("PostInvocation", payload("PostInvocation")) == []
    assert kind("SessionStart", {"cwd": "/x", "hookEventName": "SessionStart"}) == []   # no conversation: nothing to attribute
    assert kind("PostToolUse", payload("PostToolUse", error="x")) == ["tool_fail"]
    assert kind("PostToolUse", payload("PostToolUse", error="")) == ["tool_end"]
    assert kind("Stop", payload("Stop", terminationReason="ERROR", error="x")) == ["stop_fail"]
    assert kind("Stop", payload("Stop", terminationReason="USER_CANCELED")) == ["stop"]
    (e,) = A.translate("PreToolUse", payload("PreToolUse"))
    assert (e.session, e.cwd, e.tool, e.tool_use) == (payload("PreToolUse")["conversationId"], "/home/u/SECRETDIR-CANARY/myproj",
                                                      "run_command", "call_TOOLUSE-CANARY-1")
    (e,) = A.translate("PreToolUse", payload("PreToolUse", toolCall="junk"))
    assert e.tool == "" and e.tool_use == ""


def test_the_event_name_comes_from_argv_or_the_camelcase_payload():
    import io
    doc = payload("Stop")
    assert A.read_input(["Stop"], io.StringIO(json.dumps(doc))) == [("Stop", doc)]
    assert A.read_input([], io.StringIO(json.dumps(doc))) == [("Stop", doc)]
    assert A.read_input([], io.StringIO("{}")) == []


def test_the_office_shows_an_antigravity_figure_working_then_done(home, monkeypatch):  # noqa: F811
    sent = _capture(monkeypatch)
    steps = FX["events"]
    t0 = 1_800_000_000_000_000

    def run(part, start):
        for i, (n, p) in enumerate(part):
            A.run(n, p, now_us=t0 + (start + i) * 1000)
    run(steps[:3], 0)
    evs = [e for b in _opened(home, sent) for e in b["events"]]
    assert {e["cli"] for e in evs} == {"antigravity"}
    clock = Clock(evs[-1]["ts"] / 1000)
    store = local.LocalPushState(clock=clock)
    hub = Hub([PushSource(store)], clock=clock)
    assert store.ingest(evs)["rejected"] == 0
    settle(hub, clock)
    assert occ(hub, "cc:antigravity.myproj")["state"] == "working"
    n = len(sent)
    run(steps[3:], 3)
    clock.t += 1
    store.ingest([e for b in _opened(home, sent[n:]) for e in b["events"]])
    settle(hub, clock)
    assert occ(hub, "cc:antigravity.myproj")["state"] == "done"


def test_the_config_folder_defaults_to_home_gemini_config(tmp_path):
    assert A.config_home(None, {"HOME": str(tmp_path)}) == tmp_path / ".gemini" / "config"
    assert A.config_home(str(tmp_path / "c"), {"HOME": "/nowhere"}) == tmp_path / "c"


def test_install_keeps_the_users_hooks_and_is_idempotent(tmp_path):
    cd = tmp_path / "config"
    cd.mkdir()
    mine = {"PostToolUse": [{"matcher": "run_command", "hooks": [{"command": "./lint.sh"}]}]}
    (cd / "hooks.json").write_text(json.dumps({"lint-checker": mine}))
    office = tmp_path / "x y" / "bundle" / "hooks" / "office"
    assert A.install(cd, office) == list(antigravity.EVENTS)
    assert A.install(cd, office) == list(antigravity.EVENTS)
    doc = json.loads((cd / "hooks.json").read_text())
    assert doc["lint-checker"] == mine and set(doc) == {"lint-checker", "agents-office"}
    ours = doc["agents-office"]
    assert ours["Stop"][0]["command"] == f'sh "{office.as_posix()}" antigravity hook Stop'
    assert ours["PreToolUse"][0]["matcher"] == "*" and ours["PreToolUse"][0]["hooks"][0]["timeout"] == 5
    w = A.wired(cd)
    assert w.wired == tuple(antigravity.EVENTS) and w.missing == ()
    assert A.uninstall(cd) == 1 and A.uninstall(cd) == 0
    assert json.loads((cd / "hooks.json").read_text()) == {"lint-checker": mine}
    assert A.wired(cd).wired == () and A.wired(cd).missing == tuple(antigravity.EVENTS)


def test_a_disabled_or_partial_entry_is_reported(tmp_path):
    A.install(tmp_path, tmp_path / "office")
    doc = json.loads((tmp_path / "hooks.json").read_text())
    del doc["agents-office"]["Stop"]
    (tmp_path / "hooks.json").write_text(json.dumps(doc))
    assert A.wired(tmp_path).missing == ("Stop",)
    doc["agents-office"]["enabled"] = False
    (tmp_path / "hooks.json").write_text(json.dumps(doc))
    w = A.wired(tmp_path)
    assert w.wired == () and any("disabled" in n for n in w.notes)


def test_a_hooks_file_it_does_not_understand_is_left_alone(tmp_path):
    (tmp_path / "hooks.json").write_text("[]")
    with pytest.raises(ValueError):
        A.install(tmp_path, tmp_path / "office")
    with pytest.raises(ValueError):
        A.uninstall(tmp_path)
    assert (tmp_path / "hooks.json").read_text() == "[]"
    assert A.uninstall(tmp_path / "absent") == 0 and not (tmp_path / "absent").exists()


def test_office_antigravity_install_wires_the_stable_copy(home, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(bundle, "source", lambda start=None: PLUGIN)   # run as the plugin's copy
    ap = argparse.ArgumentParser()
    A.add_parser(ap.add_subparsers(dest="cmd"))
    cd = tmp_path / "gemini-config"
    lines: list[str] = []
    run = lambda *argv: A.command(home, ap.parse_args(["antigravity", *argv, "--config-dir", str(cd)]), lines.append)  # noqa: E731
    assert run("install") == 0
    cmd = json.loads((cd / "hooks.json").read_text())["agents-office"]["SessionStart"][0]["command"]
    assert cmd == f'sh "{bundle.launcher(home).as_posix()}" antigravity hook SessionStart'
    assert bundle.launcher(home).is_file()
    lines.clear()
    assert run("status") == 0
    assert lines[0].startswith("Antigravity CLI: wired: SessionStart")
    assert lines[-1] == "Antigravity CLI: the office will not show: no session end, no waiting state, no subagents"
    assert run("uninstall") == 0 and not bundle.dest(home).exists()
    assert not (cd / "hooks.json").exists() and list(cd.iterdir()) == []   # there was no hooks file before the install


def test_the_launcher_answers_an_empty_object_and_exits_0(home):  # noqa: F811
    """Antigravity parses a hook's stdout strictly (protojson): exactly ``{}``, even on junk and before any hub is up."""
    for stdin in (json.dumps(payload("SessionStart")), "not json", ""):
        r = subprocess.run(["sh", str(PLUGIN / "hooks" / "office"), "antigravity", "hook", "SessionStart"], input=stdin.encode(),
                           capture_output=True, timeout=30, env={"AGENTS_OFFICE_HOME": str(home), "AGENTS_OFFICE_INLINE": "1",
                                                                 "PATH": "/usr/bin:/bin", "AGENTS_OFFICE_PYTHON": sys.executable})
        assert r.returncode == 0 and r.stdout == b"{}", (r.stdout, r.stderr)
