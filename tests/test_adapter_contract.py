"""The contract every CLI adapter passes (``agents_office.adapters.NAMES``), run once per registered adapter.

Each adapter brings one fixture, ``tests/fixtures/adapters/<name>/session.json``: a recorded native session with a canary planted in
every field that must never leave this machine, and the canonical kinds it must produce, in order. A new adapter gets every test
here by adding its name to the registry and its fixture; its own test file keeps only what is unique to its CLI.

The last tests drive the shared base class (``adapters.base``) with a fake CLI, so the generic path (hook reply, detaching by kind,
the ``office <cli>`` command) is covered before a second real adapter exists.
"""
import dataclasses
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agents_office import adapters, emitter, events, plugin, push
from agents_office.adapters.base import Adapter, Capabilities, Wiring
from test_plugin_emitter import _capture, _opened, home  # noqa: F401 - home is a fixture

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "adapters"
ROOT = Path(__file__).resolve().parent.parent
ALLOWED = {"kind", "session", "seq", "ts", "agent", "name", "tool", "tool_use", "subagent", "agent_type", "notification_type",
           "cli"}


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / name / "session.json").read_text(encoding="utf-8"))


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """Every config home a CLI could default to points inside tmp_path: an adapter can never touch the real ones."""
    fake = tmp_path / "fakehome"
    fake.mkdir()
    for var, sub in (("HOME", ""), ("USERPROFILE", ""), ("XDG_CONFIG_HOME", ".config"), ("CODEX_HOME", ".codex"),
                     ("CLAUDE_CONFIG_DIR", ".claude"), ("OPENCODE_CONFIG_DIR", ".config/opencode"), ("GEMINI_CLI_HOME", ".gemini")):
        monkeypatch.setenv(var, str(fake / sub) if sub else str(fake))
    return fake


# ------------------------------------------------------------------------------------------------ registry


def test_the_registry_is_explicit_and_every_entry_has_a_fixture():
    assert len(set(adapters.NAMES)) == len(adapters.NAMES) and adapters.NAMES[0] == "claude"
    assert sorted(p.name for p in FIXTURES.iterdir() if p.is_dir()) == sorted(adapters.NAMES)
    with pytest.raises(KeyError):
        adapters.get("nope")
    files = {p.stem for p in (ROOT / "agents_office" / "adapters").glob("*.py")} - {"__init__", "base"}
    assert files == set(adapters.NAMES)   # a module that is not registered would ship without a contract


def test_the_canonical_kinds_are_the_hubs_wire_kinds():
    assert events.KINDS == push.KINDS


def test_importing_the_registry_or_the_emitter_loads_no_adapter():
    """A hook must not import every adapter on its hot path, and the emitter stays the first module a hook imports."""
    code = ("import sys\n"
            "import agents_office.emitter, agents_office.adapters\n"
            "print(sorted(m for m in sys.modules if m.startswith('agents_office.adapters.')))\n")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0 and r.stdout.strip() == "[]", r.stderr


# ------------------------------------------------------------------------------------------------ per adapter


@pytest.mark.parametrize("name", adapters.NAMES)
def test_the_adapter_declares_itself(name):
    a = adapters.get(name)
    assert isinstance(a, Adapter) and a.name == name and a.label and a.binary and "/" not in a.binary
    assert isinstance(a.caps, Capabilities) and a.caps.session_end in ("yes", "partial", "no")
    assert a.hook_reply in ("", "{}")
    assert isinstance(a.caps.gaps(), list)


@pytest.mark.parametrize("name", adapters.NAMES)
def test_the_fixture_maps_to_exactly_its_kinds_in_order(name):
    a, fx = adapters.get(name), fixture(name)
    got = [e.kind for ev_name, p in fx["events"] for e in a.translate(ev_name, p)]
    assert got == fx["kinds"]
    assert set(got) <= events.KINDS


@pytest.mark.parametrize("name", adapters.NAMES)
def test_translate_builds_fresh_events_and_copies_no_unknown_key(name):
    a, fx = adapters.get(name), fixture(name)
    for ev_name, p in fx["events"]:
        for e in a.translate(ev_name, {**p, "EXTRA-CANARY": "EXTRA-CANARY", "extra": {"EXTRA-CANARY": 1}}):
            assert isinstance(e, events.Event)
            assert "EXTRA-CANARY" not in repr(dataclasses.astuple(e))
    assert a.translate("NotAnEvent-CANARY", {"session_id": "s", "cwd": "/p"}) == []


@pytest.mark.parametrize("name", adapters.NAMES)
@pytest.mark.parametrize("level", ["labels", "metadata"])
def test_privacy_canary_over_the_whole_session(name, level, home, monkeypatch):  # noqa: F811 - the home fixture
    cfg = emitter.load_config(home)
    cfg["privacy"]["level"] = level
    emitter.save_config(home, cfg)
    sent = _capture(monkeypatch)
    monkeypatch.setattr(emitter, "ensure_hub", lambda s: False)   # no hub process left behind
    a, fx = adapters.get(name), fixture(name)
    for i, (ev_name, p) in enumerate(fx["events"]):
        a.run(ev_name, p, now_us=1_800_000_000_000_000 + i * 10)
    plain = _opened(home, sent)
    kinds = [ev["kind"] for b in plain for ev in b["events"]]
    assert kinds == fx["kinds"]
    text = json.dumps(plain)
    for c in fx["canaries"]:
        assert c not in text, c
    for b in plain:
        assert set(b) == {"v", "events"} and b["v"] == emitter.SCHEMA_VERSION
        for ev in b["events"]:
            assert set(ev) <= ALLOWED, set(ev) - ALLOWED
            # S1: a non-Claude adapter names its CLI on every event; Claude never does (its bytes are the S0 golden output)
            assert ev.get("cli") == (None if name == "claude" else name), ev


@pytest.mark.parametrize("name", adapters.NAMES)
@pytest.mark.parametrize("state", ["no_setup", "paused", "off"])
def test_silent_before_setup_when_paused_and_when_off(name, state, home, monkeypatch, capsys):  # noqa: F811
    monkeypatch.delenv("AGENTS_OFFICE_DEFAULT_URL", raising=False)   # no office to offer a first-run login to
    if state == "no_setup":
        (home / "config.json").unlink()
    else:
        cfg = emitter.load_config(home)
        cfg.update({"paused": True} if state == "paused" else {"mode": "off"})
        emitter.save_config(home, cfg)
    sent = _capture(monkeypatch)
    jobs = []
    monkeypatch.setattr(emitter, "spawn_job", lambda job, env=None: jobs.append(job) or True)
    a, fx = adapters.get(name), fixture(name)
    for ev_name, p in fx["events"]:
        assert a.run(ev_name, p) in ("no_setup", "off")
    assert sent == [] and jobs == [] and not (home / "spool").exists() and capsys.readouterr().out == ""


@pytest.mark.parametrize("name", adapters.NAMES)
@pytest.mark.parametrize("stdin", ["", "not json", "[1, 2]", '{"session_id": 5}', "﻿{}"])
def test_the_hook_entry_never_fails_and_prints_exactly_its_reply(name, stdin, home, monkeypatch, capsys):  # noqa: F811
    a, fx = adapters.get(name), fixture(name)
    ev_name = next(n for n, _ in fx["events"] if n != "SessionStart")
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    assert a.hook([ev_name]) == 0
    assert capsys.readouterr().out == a.hook_reply


@pytest.mark.parametrize("name", adapters.NAMES)
def test_the_office_command_has_the_four_verbs(name, home, isolated, monkeypatch, capsys):  # noqa: F811
    a = adapters.get(name)
    lines: list[str] = []
    rc = plugin.main([name, "status"], out=lines.append)
    assert rc in (0, 1) and lines and all(line.startswith(a.label + ":") for line in lines)
    monkeypatch.setattr("sys.stdin", io.StringIO("junk"))
    assert plugin.main([name, "hook", "Whatever"], out=lines.append) == 0
    assert capsys.readouterr().out == a.hook_reply
    for verb in ("install", "uninstall"):
        lines.clear()
        assert plugin.main([name, verb], out=lines.append) in (0, 1) and lines
    home_dir = a.config_home(None)
    assert isolated in home_dir.parents or home_dir == isolated, home_dir   # never the real config folder


EXE = ".cmd" if sys.platform == "win32" else ""   # Windows finds a command on PATH by its PATHEXT extension only


def _on_path(tmp_path, *names):
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    for n in names:
        f = d / (n + EXE)
        f.write_text("#!/bin/sh\n")
        f.chmod(0o755)
    return str(d)


def _same(a, b) -> bool:
    return os.path.normcase(str(a)) == os.path.normcase(str(b))


def test_office_clis_lists_every_registered_cli_with_path_wiring_and_gaps(home, isolated, tmp_path, monkeypatch):  # noqa: F811
    codex = adapters.get("codex")
    monkeypatch.setenv("PATH", _on_path(tmp_path, codex.binary))
    codex.install(codex.config_home(None), tmp_path / "bundle" / "hooks" / "office")   # wired in its default config folder
    lines: list[str] = []
    assert plugin.main(["clis", "--json"], out=lines.append) == 0
    rows = json.loads("\n".join(lines))
    assert [r["cli"] for r in rows] == list(adapters.NAMES)
    by = {r["cli"]: r for r in rows}
    for name in adapters.NAMES:
        a, r = adapters.get(name), by[name]
        assert r["label"] == a.label and r["binary"] == a.binary and r["note"] == a.note
        assert r["capabilities"] == dataclasses.asdict(a.caps) and r["gaps"] == a.caps.gaps()
        assert r["wired_by"] == ("plugin" if a.self_wired else "office")
        assert r["config_dir"] == str(a.config_home(None))
    assert _same(by["codex"]["path"], tmp_path / "bin" / (codex.binary + EXE)) and by["codex"]["wired"] == "yes"
    for name in ("antigravity", "opencode"):
        assert by[name]["path"] is None and by[name]["wired"] == "no"
    assert by["antigravity"]["gaps"] == ["no session end", "no waiting state", "no subagents"]
    assert by["opencode"]["gaps"] == ["session end on a clean exit only"]
    assert "review new hooks" in by["codex"]["note"]


def test_office_clis_text_names_each_cli_its_state_and_what_it_will_not_show(home, isolated, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("PATH", _on_path(tmp_path, "agy"))
    lines: list[str] = []
    assert plugin.main(["clis"], out=lines.append) == 0
    text = "\n".join(lines)
    for name in adapters.NAMES:
        assert any(line.startswith(name + " ") for line in lines), name
    assert f"installed: {os.path.normcase(str(tmp_path / 'bin' / ('agy' + EXE)))}" in os.path.normcase(text)
    assert "codex is not on PATH" in text
    assert "not shown: no session end, no waiting state, no subagents" in text
    assert "not shown: session end on a clean exit only" in text
    assert "note:      Codex asks you to review new hooks" in text
    assert "wired:     no in " in text and "`office codex install` wires it" in text


def test_office_clis_wires_nothing_and_writes_no_file(home, isolated, monkeypatch):  # noqa: F811
    before = sorted(p for p in isolated.rglob("*"))
    assert plugin.main(["clis"], out=lambda _: None) == 0
    assert sorted(p for p in isolated.rglob("*")) == before


# ------------------------------------------------------------------------------------------------ the shared base, with a fake CLI


class Fake(Adapter):
    name = "fake"
    label = "Fake CLI"
    caps = Capabilities(session_end="no", blocked=False, subagents=False)
    hook_reply = "{}"
    MAP = {"begin": "session_start", "ask": "prompt", "use": "tool_start", "done": "stop"}

    def translate(self, name, payload):
        kind = self.MAP.get(name)
        if kind is None:
            return []
        return [events.Event(kind=kind, session=str(payload.get("sid") or ""), cwd=str(payload.get("dir") or ""),
                             tool=str(payload.get("tool") or ""), tool_use=str(payload.get("call") or ""))]

    def config_home(self, arg=None, env=None):
        return Path(arg or Path.home() / ".fake")

    def install(self, home, launcher):
        return ["begin", "ask"]

    def uninstall(self, home):
        return 1

    def wired(self, home):
        return Wiring(wired=("begin",), missing=("done",))


def test_the_base_delivers_a_fake_clis_events_through_the_shared_path(home, monkeypatch):  # noqa: F811
    sent = _capture(monkeypatch)
    f = Fake()
    assert f.run("begin", {"sid": "SID-CANARY", "dir": "/x/SECRET-CANARY/proj"}, now_us=1) == "ok"
    assert f.run("use", {"sid": "SID-CANARY", "dir": "/x/SECRET-CANARY/proj", "tool": "Bash", "call": "c1"}, now_us=2) == "ok"
    assert f.run("unknown", {"sid": "SID-CANARY"}) == "ignored"
    plain = _opened(home, sent)
    assert [b["events"][0]["kind"] for b in plain] == ["session_start", "tool_start"]
    assert plain[1]["events"][0]["tool"] == "Bash" and "tool_use" in plain[1]["events"][0]
    assert "CANARY" not in json.dumps(plain)
    assert (home / "run" / "sessions").is_dir()   # the local session state is kept for every CLI, not only Claude
    assert [b["events"][0]["cli"] for b in plain] == ["fake", "fake"]   # the shared path names the adapter's CLI (S1)


def test_the_base_detaches_terminal_kinds_unless_the_adapter_is_inline(home, monkeypatch):  # noqa: F811
    _capture(monkeypatch)
    jobs = []
    monkeypatch.setattr(emitter, "spawn_job", lambda job, env=None: jobs.append(job) or True)
    f = Fake()
    assert f.run("done", {"sid": "s", "dir": "/p"}, inline=False) == "detached"
    assert f.run("ask", {"sid": "s", "dir": "/p"}, inline=False) == "ok"
    assert [j["hook"] for j in jobs] == ["done"] and jobs[0]["events"][0][1]["kind"] == "stop"
    f.inline = True
    assert f.run("done", {"sid": "s", "dir": "/p"}, inline=False) == "ok" and len(jobs) == 1


def test_the_base_hook_prints_only_its_reply_even_when_the_emitter_prints(home, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setattr(emitter, "emit", lambda *a, **k: print("LEAK") or 1 / 0)
    f = Fake()
    assert f.hook(["ask"], io.StringIO('{"sid": "s"}')) == 0
    assert f.hook([], io.StringIO('{"hook_event_name": "ask"}')) == 0
    assert capsys.readouterr().out == "{}{}"


def test_the_hook_trace_records_event_names_only_and_only_when_asked(home, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(emitter, "emit", lambda *a, **k: "ok")
    trace = tmp_path / "trace.log"
    f = Fake()
    monkeypatch.delenv("AGENTS_OFFICE_HOOK_TRACE", raising=False)
    assert f.hook(["ask"], io.StringIO('{"sid": "SID-CANARY"}')) == 0 and not trace.exists()
    monkeypatch.setenv("AGENTS_OFFICE_HOOK_TRACE", str(trace))
    assert f.hook(["ask"], io.StringIO('{"sid": "SID-CANARY"}')) == 0
    assert f.hook([], io.StringIO('{"hook_event_name": "begin", "sid": "SID-CANARY"}')) == 0
    assert trace.read_text() == "fake ask\nfake begin\n"   # the name, never the payload
    monkeypatch.setenv("AGENTS_OFFICE_HOOK_TRACE", str(tmp_path / "no" / "such" / "dir" / "t"))
    assert f.hook(["ask"], io.StringIO("{}")) == 0   # an unwritable trace never fails the hook


def test_the_base_command_reports_wiring_gaps_and_exit_codes(home, monkeypatch, tmp_path):  # noqa: F811
    import argparse
    from agents_office import bundle
    monkeypatch.setattr(bundle, "source", lambda start=None: ROOT / "plugins" / "agents-office")   # run as the plugin's copy
    f = Fake()
    ap = argparse.ArgumentParser()
    f.add_parser(ap.add_subparsers(dest="cmd"))
    lines: list[str] = []
    run = lambda *argv: f.command(home, ap.parse_args(list(argv)), lines.append)  # noqa: E731
    assert run("fake", "install", "--config-dir", str(tmp_path / "c")) == 0 and "begin, ask" in lines[0]
    assert run("fake", "uninstall", "--config-dir", str(tmp_path / "c")) == 0 and "1 agents-office hook entry" in lines[-2]
    assert "was removed: no CLI runs it" in lines[-1]
    lines.clear()
    assert run("fake", "status", "--config-dir", str(tmp_path / "c")) == 1
    assert lines[0] == "Fake CLI: wired: begin" and lines[1] == "Fake CLI: not wired: done"
    assert lines[-1] == "Fake CLI: the office will not show: no session end, no waiting state, no subagents"


# ------------------------------------------------------------------------------------------------ the optional ``cli`` field (S1)


def _wire(cli=None):
    s = emitter.Settings(root=Path("."), mode="local", privacy="labels", paused=False, url="", token="", public_key=None, port=0)
    e = events.Event(kind="tool_start", session="sid", cwd="/home/u/proj", tool="Read", tool_use="t1")
    return events.to_wire(e, s, b"k" * 32, 7, 1) if cli is None else events.to_wire(e, s, b"k" * 32, 7, 1, cli=cli)


def test_to_wire_omits_cli_for_claude_and_by_default():
    assert "cli" not in _wire()
    assert _wire("claude") == _wire() == _wire("")


def test_to_wire_adds_only_the_cli_key_for_another_cli():
    other = _wire("codex")
    assert other.pop("cli") == "codex"
    assert other == _wire()   # nothing else of the event changes: the hub builds the slug, not the emitter


def test_to_wire_keeps_the_cli_name_to_a_safe_charset():
    assert _wire("Open Code.<b>:x")["cli"] == "opencodebx"
    assert len(_wire("x" * 200)["cli"]) == 32
    assert "cli" not in _wire("..::")
