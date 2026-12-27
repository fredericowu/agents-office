"""E13: the Claude plugin's emitter, its commands and its manifest.

Acceptance covered here: the privacy canary (no prompt, tool input or output, error, assistant text, transcript path, full cwd,
notification text or raw session id in any batch, at either privacy level); a hub killed mid-session loses no event (the spool,
then the drainer, against a real local hub on a socket); terminal hooks return at once and deliver from a detached child; the
transcript watcher reports an Esc; the manifest's hooks and launchers. ``claude plugin validate --strict`` runs in CI.
"""
import base64
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path

import pytest

from agents_office import emitter, local, plugin
from agents_office.seal import KeyStore, Receiver

ROOT = Path(__file__).resolve().parent.parent
# The agents-office repo is this root, or export/agents-office/ in the repo that exports it. The plugin is its own folder.
REPO = ROOT if (ROOT / ".claude-plugin" / "marketplace.json").is_file() else ROOT / "export" / "agents-office"
PLUGIN = REPO / "plugins" / "agents-office"
INSTALL_LINE = 'uv tool install "agents-office[local] @ https://github.com/fredericowu/agents-office/releases/download/v0.4.0/agents_office-0.4.0-py3-none-any.whl"'

CANARIES = ("PROMPT-CANARY", "INPUT-CANARY", "OUTPUT-CANARY", "ERROR-CANARY", "ASSISTANT-CANARY", "NOTE-CANARY",
            "TRANSCRIPT-CANARY", "SECRETDIR-CANARY", "SESSION-CANARY", "AGENTID-CANARY", "TOOLUSE-CANARY", "ANSWER-CANARY")


def payload(**extra):
    base = {"session_id": "SESSION-CANARY-0001", "cwd": "/home/u/SECRETDIR-CANARY/myproj",
            "transcript_path": "/home/u/.claude/TRANSCRIPT-CANARY.jsonl", "prompt_id": "p1", "permission_mode": "default"}
    return {**base, **extra}


HOOKS = [
    ("SessionStart", payload(source="startup", model="m")),
    ("UserPromptSubmit", payload(prompt="PROMPT-CANARY")),
    ("PreToolUse", payload(tool_name="Bash", tool_use_id="TOOLUSE-CANARY", tool_input={"command": "INPUT-CANARY"})),
    ("PermissionRequest", payload(tool_name="Bash", tool_input={"command": "INPUT-CANARY"},
                                  permission_suggestions=[{"x": "INPUT-CANARY"}])),
    ("Notification", payload(notification_type="permission_prompt", message="NOTE-CANARY")),
    ("PostToolUse", payload(tool_name="AskUserQuestion", tool_use_id="TOOLUSE-CANARY",
                            tool_input={"answers": {"q": "ANSWER-CANARY"}}, tool_response={"answers": "ANSWER-CANARY",
                                                                                              "out": "OUTPUT-CANARY"})),
    ("PostToolUseFailure", payload(tool_name="mcp__srv__do_it", tool_use_id="TOOLUSE-CANARY", error="ERROR-CANARY")),
    ("SubagentStart", payload(agent_id="AGENTID-CANARY", agent_type="Explore")),
    ("PreToolUse", payload(tool_name="Grep", tool_use_id="TOOLUSE-CANARY-2", agent_id="AGENTID-CANARY", agent_type="Explore",
                           tool_input={"pattern": "INPUT-CANARY"})),
    ("SubagentStop", payload(agent_id="AGENTID-CANARY", agent_type="Explore", agent_transcript_path="/x/TRANSCRIPT-CANARY",
                             last_assistant_message="ASSISTANT-CANARY")),
    ("Stop", payload(last_assistant_message="ASSISTANT-CANARY", stop_hook_active=False)),
    ("StopFailure", payload(error="ERROR-CANARY", error_details="ERROR-CANARY")),
    ("SessionEnd", payload(reason="prompt_input_exit")),
]


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A set-up Local install with its key, token and public key, no hub running. ``AGENTS_OFFICE_INLINE`` keeps every send in
    this process."""
    h = tmp_path / "office"
    monkeypatch.setenv("AGENTS_OFFICE_HOME", str(h))
    monkeypatch.setenv("AGENTS_OFFICE_INLINE", "1")
    for k in [k for k in os.environ if k.startswith("CLAUDE_PLUGIN_OPTION_")]:
        monkeypatch.delenv(k)
    cfg = emitter.default_config()
    cfg["local"]["port"] = _free_port()
    emitter.save_config(h, cfg)
    from agents_office import cli
    cli.prepare(local.LocalConfig(h, port=cfg["local"]["port"], use_keyring=False))
    return h


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _opened(h: Path, blobs: list[bytes]) -> list[dict]:
    r = Receiver(KeyStore(h / "keys", use_keyring=False))
    return [json.loads(r.accept(b).payload) for b in blobs]


def _capture(monkeypatch, answer="ok"):
    sent = []

    def fake_post(s, body, timeout=emitter.POST_TIMEOUT_S):
        sent.append(body)
        return answer
    monkeypatch.setattr(emitter, "post", fake_post)
    return sent


# ------------------------------------------------------------------------------------------------ privacy


@pytest.mark.parametrize("level", ["labels", "metadata"])
def test_privacy_canary_no_hook_field_ever_reaches_a_batch(home, monkeypatch, level):
    cfg = emitter.load_config(home)
    cfg["privacy"]["level"] = level
    emitter.save_config(home, cfg)
    sent = _capture(monkeypatch)
    for i, (hook, p) in enumerate(HOOKS):
        assert emitter.run(hook, p, now_us=1_800_000_000_000_000 + i) in ("ok", "ignored")
    plain = _opened(home, sent)
    text = json.dumps(plain)
    assert len(plain) == len(HOOKS)
    for c in CANARIES:
        assert c not in text, c
    assert "/home/u" not in text and "myproj" in text if level == "labels" else "myproj" not in text
    allowed = {"kind", "session", "seq", "ts", "agent", "name", "tool", "tool_use", "subagent", "agent_type", "notification_type"}
    for b in plain:
        assert set(b) == {"v", "events"} and b["v"] == 1
        for ev in b["events"]:
            assert set(ev) <= allowed
    # nothing on disk either: the spool is sealed, the run dir holds only opaque names and the local transcript path
    for f in home.rglob("*"):
        if f.is_file() and "venv" not in f.parts and f.name not in ("transcript",):
            data = f.read_bytes()
            for c in CANARIES:
                if c in ("TOOLUSE-CANARY",):   # the raw tool use id names the open-tool file the watcher matches; local only
                    continue
                assert c.encode() not in data, (c, f)


def test_metadata_hashes_the_project_and_collapses_mcp_tools(home, monkeypatch):
    cfg = emitter.load_config(home)
    cfg["privacy"]["level"] = "metadata"
    emitter.save_config(home, cfg)
    sent = _capture(monkeypatch)
    emitter.run("PostToolUseFailure", payload(tool_name="mcp__srv__do_it", tool_use_id="t1"))
    emitter.run("SubagentStart", payload(agent_id="a1", agent_type="Explore"))
    a, b = (p["events"][0] for p in _opened(home, sent))
    assert a["tool"] == "mcp" and a["name"].startswith("project-") and b["agent_type"] == "subagent"


def test_labels_alias_exclude_and_the_stricter_level_for_an_unknown_one(home, monkeypatch):
    cfg = emitter.load_config(home)
    cfg["privacy"].update(aliases={"myproj": "Nice Name"}, exclude_projects=["hidden"])
    emitter.save_config(home, cfg)
    sent = _capture(monkeypatch)
    emitter.run("UserPromptSubmit", payload())
    assert emitter.run("UserPromptSubmit", payload(cwd="/a/hidden")) == "ignored"
    ev = _opened(home, sent)[0]["events"][0]
    assert ev["name"] == "Nice Name" and ev["agent"] == "Nice-Name"
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_PRIVACY", "loose")
    assert emitter.settings(home, cfg).privacy == "metadata"


def test_events_map_one_per_hook_and_ignore_what_is_not_an_event(home, monkeypatch):
    sent = _capture(monkeypatch)
    assert emitter.run("SubagentStop", payload(agent_type="")) == "ignored"           # the ghost after every Stop
    assert emitter.run("Notification", payload(notification_type="other")) == "ignored"
    assert emitter.run("Interrupt", payload()) == "ignored"
    assert emitter.run("Stop", {"cwd": "/x"}) == "ignored"                              # no session id
    assert emitter.run("Notification", payload(notification_type="idle_prompt")) == "ok"
    ev = _opened(home, sent)[0]["events"][0]
    assert ev["kind"] == "notification" and ev["notification_type"] == "idle_prompt"
    assert set(emitter.KIND_OF.values()) <= __import__("agents_office.push", fromlist=["KINDS"]).KINDS


def test_silent_without_setup_when_paused_and_when_off(tmp_path, monkeypatch, home):
    sent = _capture(monkeypatch)
    assert emitter.run("Stop", payload(), env={"AGENTS_OFFICE_HOME": str(tmp_path / "none")}) == "no_setup"
    assert emitter.run("Stop", payload(), env={"AGENTS_OFFICE_HOME": str(home), "CLAUDE_PLUGIN_OPTION_MODE": "off"}) == "off"
    cfg = emitter.load_config(home)
    cfg["paused"] = True
    emitter.save_config(home, cfg)
    assert emitter.run("Stop", payload()) == "off"
    assert sent == []
    (home / "config.json").write_text("[]")
    assert emitter.load_config(home) is None


def test_files_are_private(home):
    assert (home.stat().st_mode & 0o777) == 0o700
    for name in ("config.json", "ingest_token"):
        assert ((home / name).stat().st_mode & 0o777) == 0o600
    emitter.salt(home)
    assert ((home / "salt").stat().st_mode & 0o777) == 0o600 and len((home / "salt").read_bytes()) == 32
    (home / "salt").write_bytes(b"short")
    assert len(emitter.salt(home)) == 32   # an unusable salt is replaced


# ------------------------------------------------------------------------------------------------ spool, drain, a real hub


def test_no_answer_spools_the_same_sealed_bytes_and_drain_sends_them(home, monkeypatch):
    sent = _capture(monkeypatch, answer="retry")
    assert emitter.run("UserPromptSubmit", payload()) == "spooled"
    files = emitter.spooled(home)
    assert len(files) == 1 and files[0].read_bytes() == sent[0] and (files[0].stat().st_mode & 0o777) == 0o600
    _capture(monkeypatch, answer="ok")
    s = emitter.settings(home, emitter.load_config(home))
    assert emitter.drain(s, deadline_s=0) == {"sent": 1, "dropped": 0, "expired": 0, "left": 0}


def test_drain_drops_refused_and_expired_batches_backs_off_and_runs_once(home, monkeypatch):
    s = emitter.settings(home, emitter.load_config(home))
    for i in range(3):
        emitter.spool_write(s, b"blob%d" % i)
    old = emitter.spooled(home)[0]
    os.utime(old, (1, 1))
    answers = iter(["drop", "retry", "ok"])
    monkeypatch.setattr(emitter, "post", lambda s, b, timeout=0: next(answers))
    t, now = [0.0], time.time()
    naps = []
    got = emitter.drain(s, deadline_s=5, clock=lambda: t[0] + now, sleep=lambda d: naps.append(d))
    assert got == {"sent": 1, "dropped": 1, "expired": 1, "left": 0} and naps == [0.25]
    emitter.spool_write(s, b"x")
    monkeypatch.setattr(emitter, "post", lambda s, b, timeout=0: "retry")
    assert emitter.drain(s, deadline_s=0)["left"] == 1
    held = emitter._lock(home / "run" / "drain-local.lock")
    try:
        assert emitter.drain(s).get("busy") is True
    finally:
        os.close(held)


def test_the_spool_keeps_under_its_cap_dropping_the_oldest(home):
    s = emitter.settings(home, emitter.load_config(home))
    s.max_bytes = 25
    for i in range(4):
        emitter.spool_write(s, b"0123456789" + bytes([i]))
    left = [f.read_bytes()[-1] for f in emitter.spooled(home)]
    assert left == [2, 3]


def test_no_public_key_means_no_send(home, monkeypatch):
    (home / "hub_public.key").unlink()
    sent = _capture(monkeypatch)
    assert emitter.run("Stop", payload()) == "no_key" and sent == []


class _Hub:
    """The real local app on a real socket, in a thread."""

    def __init__(self, h: Path, port: int):
        import uvicorn
        self.app = local.build_local_app(local.LocalConfig(h, port=port, use_keyring=False))
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=port, log_level="error", lifespan="on"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        for _ in range(200):
            if self.server.started:
                return self
            time.sleep(0.02)
        raise RuntimeError("hub did not start")

    def __exit__(self, *exc):
        self.server.should_exit = True
        self.thread.join(5)


def test_hub_killed_mid_session_loses_no_event(home, monkeypatch):
    """Events emitted while the hub is down are spooled; once it is back, the drainer delivers every one, sealed, in order."""
    cfg = emitter.load_config(home)
    port = cfg["local"]["port"]
    monkeypatch.setattr(emitter, "ensure_hub", lambda s: False)
    t0 = 1_800_000_000_000_000
    with _Hub(home, port) as hub:
        assert emitter.run("SessionStart", payload(), now_us=t0) == "ok"
        assert emitter.run("UserPromptSubmit", payload(), now_us=t0 + 1) == "ok"
        accepted_before = hub.app.state.push.counts["accepted"]
    # the hub is gone: everything is spooled
    seq = [("PreToolUse", payload(tool_name="Read", tool_use_id="t1")), ("PostToolUse", payload(tool_name="Read", tool_use_id="t1")),
           ("Stop", payload())]
    for i, (hook, p) in enumerate(seq):
        assert emitter.run(hook, p, now_us=t0 + 10 + i) == "spooled"
    assert len(emitter.spooled(home)) == 3
    with _Hub(home, port) as hub2:
        s = emitter.settings(home, emitter.load_config(home))
        got = emitter.drain(s, deadline_s=2)
        assert got["sent"] == 3 and got["left"] == 0
        assert accepted_before == 2 and hub2.app.state.push.counts["accepted"] == 3
        assert hub2.app.state.push.counts["rejected"] == 0


def test_setup_status_doctor_against_a_real_hub(home, monkeypatch):
    port = emitter.load_config(home)["local"]["port"]
    out = []
    monkeypatch.setattr(emitter, "ensure_hub", lambda s: False)
    monkeypatch.setattr(plugin.shutil, "which", lambda name: f"/x/bin/{name}")   # the console script is on PATH
    with _Hub(home, port):
        assert plugin.main(["setup", "--mode", "local", "--name", "My <b>Office</b>", "--port", str(port)], out=out.append) == 0
        assert any("refused" in line for line in out) and any("self-test batch: ok" in line for line in out)
        assert emitter.load_config(home)["office"]["name"] == "AW's Office"
        out.clear()
        assert plugin.main(["status"], out=out.append) == 0 and "running" in out[1]
        out.clear()
        code = plugin.main(["doctor"], out=out.append)
        assert code == 0, out
        assert any("ingest" in line and "ok" in line for line in out)
        info = plugin.status_info(home)
        assert info["hub"] == "running" and info["token"] == "present"
    out.clear()
    assert plugin.main(["doctor"], out=out.append) == 1 and any(line.startswith("FAIL") and "hub" in line for line in out)


# ------------------------------------------------------------------------------------------------ commands


def test_setup_local_without_starting_writes_config_and_keys(tmp_path, monkeypatch):
    h = tmp_path / "fresh"
    monkeypatch.setenv("AGENTS_OFFICE_HOME", str(h))
    monkeypatch.setenv("AGENTS_OFFICE_KEYRING", "0")
    out = []
    assert plugin.main(["setup", "--name", "Lab 7", "--port", "9555", "--dj", "--privacy", "metadata", "--no-start"],
                       out=out.append) == 0
    cfg = emitter.load_config(h)
    assert cfg["office"]["name"] == "Lab 7" and cfg["local"]["port"] == 9555 and cfg["dj"] == {"enabled": True}
    assert cfg["privacy"]["level"] == "metadata"
    assert (h / "hub_public.key").stat().st_size == 1216 and (h / "ingest_token").is_file()
    lc = local.config_from_env({}, data_dir=str(h))   # the hub reads the same name, port and DJ flag
    assert (lc.name, lc.port, lc.dj) == ("Lab 7", 9555, True)
    assert "token" not in json.dumps(cfg).lower()
    assert plugin.main(["setup", "--port", "70000"], out=out.append) == 2


def test_setup_when_the_hub_never_answers(home, monkeypatch):
    monkeypatch.setattr(emitter, "ensure_hub", lambda s: False)
    monkeypatch.setattr(plugin, "READY_WAIT_S", 0.0)
    out = []
    assert plugin.main(["setup"], out=out.append) == 1 and any("did not answer" in line for line in out)


def test_setup_cloud_is_https_only_and_never_takes_a_token(tmp_path, monkeypatch):
    h = tmp_path / "cloud"
    monkeypatch.setenv("AGENTS_OFFICE_HOME", str(h))
    out = []
    key = base64.b64encode(KeyStore(tmp_path / "k", use_keyring=False).public_key()).decode()
    assert plugin.main(["setup", "--mode", "cloud", "--cloud-url", "http://hub.example", "--hub-key", key], out=out.append) == 2
    assert plugin.main(["setup", "--mode", "cloud", "--cloud-url", "https://hub.example", "--hub-key", "!!"], out=out.append) == 2
    assert plugin.main(["setup", "--mode", "cloud", "--cloud-url", "https://hub.example/", "--hub-key", key], out=out.append) == 0
    cfg = emitter.load_config(h)
    assert cfg["mode"] == "cloud" and cfg["privacy"]["level"] == "metadata" and cfg["cloud"]["url"] == "https://hub.example"
    s = emitter.settings(h, cfg, {"CLAUDE_PLUGIN_OPTION_CLOUD_TOKEN": " tok "})
    assert s.url == "https://hub.example/ingest/v1/events" and s.token == "tok" and len(s.public_key) == 1216
    cfg["cloud"]["url"] = "http://plain.example"
    assert emitter.settings(h, cfg, {}).url == ""
    cfg["cloud"]["hub_key"] = "@@"
    assert emitter.settings(h, cfg, {}).public_key is None
    with pytest.raises(SystemExit):
        plugin.main(["setup", "--cloud-token", "x"], out=out.append)
    assert plugin.main(["key", "rotate"], out=out.append) == 1
    out.clear()
    assert plugin.main(["open"], out=out.append) == 0 and out == ["https://hub.example"]
    assert emitter.post(emitter.settings(h, cfg, {}), b"x") == "retry"   # no URL, no token: never sent


def test_pause_resume_clear_open_and_key_rotate(home, monkeypatch):
    out = []
    sent = _capture(monkeypatch)
    monkeypatch.setattr(emitter, "ensure_hub", lambda s: False)
    assert plugin.main(["pause"], out=out.append) == 0 and emitter.load_config(home)["paused"] is True
    assert plugin.main(["status"], out=out.append) == 0 and "PAUSED" in out[-3]
    assert plugin.main(["resume"], out=out.append) == 0 and emitter.load_config(home)["paused"] is False
    emitter.run("UserPromptSubmit", payload())
    emitter.run("UserPromptSubmit", payload(session_id="other"))
    assert plugin.main(["clear"], out=out.append) == 0 and "cleared 2" in out[-1]
    ends = _opened(home, sent)[-1]["events"]
    assert [e["kind"] for e in ends] == ["session_end", "session_end"]
    assert plugin.main(["clear"], out=out.append) == 0 and out[-1] == "no open sessions on this machine"
    before = (home / "hub_public.key").read_bytes()
    assert plugin.main(["key", "rotate"], out=out.append) == 0
    assert (home / "hub_public.key").read_bytes() != before
    out.clear()
    assert plugin.main([], out=out.append) == 0 and out[0].startswith("http://127.0.0.1:")
    assert plugin.main(["status", "--json"], out=out.append) == 0 and json.loads(out[-1])["setup"] is True


def test_commands_before_setup(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTS_OFFICE_HOME", str(tmp_path / "none"))
    out = []
    for argv in (["open"], ["status"], ["pause"], ["resume"], ["clear"], ["key", "rotate"]):
        assert plugin.main(argv, out=out.append) == 1, argv
    assert plugin.main(["status", "--json"], out=out.append) == 0 and json.loads(out[-1])["setup"] is False
    assert plugin.main(["doctor"], out=out.append) == 1


# ------------------------------------------------------------------------------------------------ detached sends, the hub start


def _env(h: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if k != "AGENTS_OFFICE_INLINE"}
    env["AGENTS_OFFICE_HOME"] = str(h)
    env["PYTHONPATH"] = str(ROOT)
    return env


def test_a_terminal_hook_returns_at_once_and_its_detached_child_delivers(home):
    """With no hub the child spools: the batch exists, the hook process printed nothing and exited 0."""
    cfg = emitter.load_config(home)
    cfg["local"]["port"] = _free_port()
    emitter.save_config(home, cfg)
    (home / "run").mkdir(exist_ok=True)
    (home / "run" / "hub.spawn").write_text("x")   # a fresh start stamp: the child does not start a hub
    r = subprocess.run([sys.executable, "-m", "agents_office.emitter", "Stop"], input=json.dumps(payload()).encode(),
                       capture_output=True, env=_env(home), timeout=20)
    assert r.returncode == 0 and r.stdout == b"" and r.stderr == b""
    for _ in range(200):
        if emitter.spooled(home):
            break
        time.sleep(0.05)
    assert len(emitter.spooled(home)) == 1


def test_the_entry_point_never_fails_and_never_prints(home):
    for argv, data in ((["PreToolUse"], b"not json"), (["--drain"], b""), (["--watch", "../../etc"], b""), ([], b"")):
        r = subprocess.run([sys.executable, "-m", "agents_office.emitter", *argv], input=data, capture_output=True,
                           env={**_env(home), "AGENTS_OFFICE_INLINE": "1"}, timeout=30)
        assert r.returncode == 0 and r.stdout == b"" and r.stderr == b"", argv
    assert emitter.main(["PreToolUse"]) == 0   # stdin is pytest's: unreadable, still 0
    assert emitter.main(["--watch", "0123456789abcdef"]) == 0
    assert emitter.main(["--drain"]) == 0


def test_ensure_hub_starts_one_at_most_every_few_seconds(home, monkeypatch):
    calls = []
    monkeypatch.setattr(emitter, "_spawn", lambda args, log=None: calls.append(args))
    s = emitter.settings(home, emitter.load_config(home))
    assert emitter.ensure_hub(s) is True and emitter.ensure_hub(s) is False
    assert calls == [["-m", "agents_office", "hub", "--data-dir", str(home), "serve"]]
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", s.port))
        srv.listen()
        assert emitter.hub_up(s.port) and emitter.ensure_hub(s) is False


def test_spawned_helpers_run_detached(home, monkeypatch):
    monkeypatch.delenv("AGENTS_OFFICE_INLINE")
    calls = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: calls.append((a, k)))
    s = emitter.settings(home, emitter.load_config(home))
    emitter.spawn_drain(s)
    emitter.spawn_watch(s, "abc")
    emitter._spawn(["-c", "pass"], log=home / "run" / "x.log")
    assert [a[0][1:] for a, k in calls] == [["-m", "agents_office.emitter", "--drain", "local"],
                                             ["-m", "agents_office.emitter", "--watch", "abc"], ["-c", "pass"]]
    assert all(k["start_new_session"] for a, k in calls)


def test_a_failed_post_in_local_mode_restarts_the_hub(home, monkeypatch):
    _capture(monkeypatch, answer="retry")
    starts = []
    monkeypatch.setattr(emitter, "ensure_hub", lambda s: starts.append(1))
    emitter.run("UserPromptSubmit", payload())
    emitter.run("SessionStart", payload())
    assert starts == [1, 1, 1]   # after the failed prompt; at SessionStart, and after its failed post
    _capture(monkeypatch, answer="drop")
    assert emitter.run("Stop", payload()) == "dropped"


def test_post_maps_answers(home, monkeypatch):
    s = emitter.settings(home, emitter.load_config(home))
    import urllib.error
    import urllib.request

    class R:
        def __init__(self, status):
            self.status = status

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n):
            return b""

    for result, want in ((R(200), "ok"), (R(302), "retry"), (urllib.error.HTTPError("u", 401, "", {}, None), "unauthorized"),
                         (urllib.error.HTTPError("u", 403, "", {}, None), "unauthorized"),
                         (urllib.error.HTTPError("u", 400, "", {}, None), "drop"),
                         (urllib.error.HTTPError("u", 429, "", {}, None), "retry"),
                         (urllib.error.HTTPError("u", 503, "", {}, None), "retry"), (OSError("refused"), "retry")):
        def fake(req, timeout, _r=result):
            assert req.get_header("Authorization").startswith("Bearer ") and req.get_header("Content-type") == \
                "application/octet-stream"
            if isinstance(_r, Exception):
                raise _r
            return _r
        monkeypatch.setattr(urllib.request, "urlopen", fake)
        assert emitter.post(s, b"x") == want


# ------------------------------------------------------------------------------------------------ the transcript watcher


def _refusal(tool_use: str) -> str:
    return json.dumps({"type": "user", "timestamp": "2026-12-26T00:00:00Z", "message": {"content": [
        {"type": "tool_result", "tool_use_id": tool_use, "is_error": True, "content": "The user doesn't want to proceed"}]}}) + "\n"


def test_watcher_reports_an_esc_once_and_lets_a_tool_that_ran_go(home, monkeypatch, tmp_path):
    sent = _capture(monkeypatch)
    tr = tmp_path / "t.jsonl"
    tr.write_text("")
    p = payload(transcript_path=str(tr))
    emitter.run("PreToolUse", {**p, "tool_name": "Bash", "tool_use_id": "toolu_A"})
    emitter.run("PreToolUse", {**p, "tool_name": "Bash", "tool_use_id": "toolu_B"})
    emitter.run("PermissionRequest", {**p, "tool_name": "Bash"})
    sessions = list((home / "run" / "sessions").iterdir())
    assert len(sessions) == 1
    session = sessions[0].name
    assert (sessions[0] / "transcript").read_text() == str(tr)
    t = [1000.0]

    def nap(d):
        t[0] += d
        if t[0] < 1001:
            with tr.open("a") as f:   # toolu_B ran and failed (its PostToolUseFailure removes it); toolu_A was refused
                f.write(_refusal("toolu_B") + _refusal("toolu_A"))
            emitter.run("PostToolUseFailure", {**p, "tool_name": "Bash", "tool_use_id": "toolu_B"})
    n_before = len(sent)
    assert emitter.watch(emitter.settings(home, emitter.load_config(home)), session, emitter.salt(home), clock=lambda: t[0],
                         sleep=nap, max_s=10) == 1
    waits = [ev for b in _opened(home, sent)[n_before:] for ev in b["events"] if ev["kind"] == "wait_end"]
    assert len(waits) == 1 and waits[0]["session"] == session and "toolu_A" not in json.dumps(waits)
    assert not (sessions[0] / "tools" / "toolu_A").exists()


def test_watcher_without_a_transcript_or_when_busy(home):
    s = emitter.settings(home, emitter.load_config(home))
    assert emitter.watch(s, "nosuch", b"k") == 0
    d = home / "run" / "sessions" / "abc"
    d.mkdir(parents=True)
    (d / "transcript").write_text("/nonexistent")
    assert emitter.watch(s, "abc", b"k", max_s=0) == 0
    held = emitter._lock(d / "watch.lock")
    try:
        assert emitter.watch(s, "abc", b"k") == 0
    finally:
        os.close(held)


def test_session_end_removes_the_session_state(home, monkeypatch):
    _capture(monkeypatch)
    emitter.run("PreToolUse", payload(tool_name="Bash", tool_use_id="toolu_A"))
    d = next((home / "run" / "sessions").iterdir())
    assert (d / "tools" / "toolu_A").is_file()
    emitter.run("Stop", payload())
    assert list((d / "tools").iterdir()) == []
    emitter.run("SessionEnd", payload())
    assert not d.exists()


# ------------------------------------------------------------------------------------------------ the plugin files


def test_manifest_hooks_and_launchers():
    pj = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
    assert pj["name"] == "agents-office"
    assert set(pj["userConfig"]) == {"mode", "office_name", "cloud_url", "cloud_token", "privacy", "dj_enabled"}
    assert pj["userConfig"]["cloud_token"]["sensitive"] is True
    assert sum(1 for v in pj["userConfig"].values() if v.get("sensitive")) == 1
    pyver = next(line for line in (REPO / "pyproject.toml").read_text().splitlines() if line.startswith("version"))
    assert pyver == f'version = "{pj["version"]}"'
    mk = json.loads((REPO / ".claude-plugin" / "marketplace.json").read_text())
    assert mk["plugins"][0]["name"] == "agents-office" and mk["plugins"][0]["source"] == "./plugins/agents-office"
    hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]
    assert set(hooks) == set(emitter.KIND_OF)
    for event, entries in hooks.items():
        (h,) = entries[0]["hooks"]
        assert h["command"] == "${CLAUDE_PLUGIN_ROOT}/hooks/emit" and h["args"] == [event]
        assert h.get("async", False) is (event not in emitter.TERMINAL), event
        assert h["timeout"] <= (5 if event == "SessionStart" else 10)
    assert sorted(p.name for p in (PLUGIN / "hooks").iterdir()) == ["emit", "hooks.json"]
    f = PLUGIN / "hooks" / "emit"
    assert os.access(f, os.X_OK) and f.read_text().startswith("#!/bin/sh\n")
    assert not (REPO / "hooks").exists() and not (REPO / ".claude-plugin" / "plugin.json").exists()
    for name in ("README.md", "LICENSE", ".claude-plugin/icon.png", "commands/office.md"):
        assert (PLUGIN / name).is_file(), name
    assert (PLUGIN / "commands" / "office.md").read_text().startswith("---\ndescription:")


def test_the_plugin_installs_nothing():
    """The directory refuses plugin code that installs packages: no install command, no venv, no home-dir paths."""
    bad = re.compile(r"pip install|uv pip|uv venv|-m venv|pipx install|AGENTS_OFFICE_HOME|\$HOME|\.agents-office/venv")
    for f in PLUGIN.rglob("*"):
        if f.is_file() and f.suffix != ".png":
            for n, line in enumerate(f.read_text().splitlines(), 1):
                # the command and the README may SHOW the install line to the user, quoted, never run it
                if f.name in ("office.md", "README.md") and "install" in line and "$HOME" not in line:
                    continue
                # the shim keeps one stamp file (at most one install line a day) under the data dir, and only prints the install line
                if f.name == "emit" and ("missing-package" in line or "systemMessage" in line or line.startswith("#")):
                    continue
                assert not bad.search(line), f"{f.relative_to(PLUGIN)}:{n}: {line}"
    emit = (PLUGIN / "hooks" / "emit").read_text()
    code = [ln for ln in emit.splitlines() if not ln.startswith("#") and "systemMessage" not in ln]
    assert "agents-office-emit" in emit and not any("install" in ln for ln in code)   # the install line is only ever printed, never run


def test_the_command_prints_the_install_line_and_never_runs_it():
    cmd = (PLUGIN / "commands" / "office.md").read_text()
    assert "command -v agents-office-plugin" in cmd and INSTALL_LINE in cmd
    assert "Never run that install command yourself" in cmd
    assert "hooks/office" not in cmd and "venv" not in cmd
    for listing in (PLUGIN / "README.md", REPO / "README.md", REPO / "docs" / "INSTALL.md"):
        assert INSTALL_LINE in listing.read_text(), listing


def test_console_scripts_the_plugin_calls():
    scripts = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["scripts"]
    assert scripts["agents-office-emit"] == "agents_office.emitter:main"
    assert scripts["agents-office-plugin"] == "agents_office.plugin:main"


def _shim(tmp_path, with_emitter: bool):
    """Run the real hooks/emit with a PATH that has (or lacks) a fake agents-office-emit recording its argv and stdin."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "called"
    if with_emitter:
        fake = bindir / "agents-office-emit"
        fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" > "{log}"\ncat >> "{log}"\necho noisy\necho noisy >&2\nexit 3\n')
        fake.chmod(0o755)
    r = subprocess.run([str(PLUGIN / "hooks" / "emit"), "Stop"], input=b'{"hook_event_name": "Stop"}', capture_output=True,
                       timeout=10, env={"HOME": str(tmp_path), "PATH": f"{bindir}:/usr/bin:/bin"})
    return r, (log.read_text() if log.exists() else None)


def test_the_emit_shim_is_silent_without_the_package(tmp_path):
    r, called = _shim(tmp_path, with_emitter=False)
    assert r.returncode == 0 and r.stdout == b"" and r.stderr == b"" and called is None
    assert not (tmp_path / ".agents-office").exists()   # built nothing


def test_the_emit_shim_runs_the_console_script_and_hides_its_output(tmp_path):
    r, called = _shim(tmp_path, with_emitter=True)
    assert r.returncode == 0 and r.stdout == b"" and r.stderr == b""
    assert called == 'Stop\n{"hook_event_name": "Stop"}'


def test_the_emitter_takes_the_hook_name_from_the_payload(home, monkeypatch):
    import io
    seen = []
    monkeypatch.setattr(emitter, "run", lambda hook, doc, *a, **k: seen.append((hook, doc.get("session_id"))))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload(hook_event_name="UserPromptSubmit"))))
    assert emitter.main([]) == 0
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload())))   # no name: nothing runs
    assert emitter.main([]) == 0
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload(hook_event_name=7))))
    assert emitter.main([]) == 0
    assert seen == [("UserPromptSubmit", "SESSION-CANARY-0001")]


def test_doctor_reports_the_hook_command_and_an_old_venv(home, monkeypatch):
    monkeypatch.setattr(plugin.shutil, "which", lambda name: None)
    (home / "venv").mkdir()
    checks = {name: (ok, detail) for name, ok, detail in plugin.doctor(home)}
    assert checks["hooks"][0] is False and "PATH" in checks["hooks"][1]
    assert checks["old venv"][0] is True and "no longer used" in checks["old venv"][1]
    monkeypatch.setattr(plugin.shutil, "which", lambda name: "/x/bin/" + name)
    (home / "venv").rmdir()
    checks = {name: (ok, detail) for name, ok, detail in plugin.doctor(home)}
    assert checks["hooks"] == (True, "/x/bin/agents-office-emit") and "old venv" not in checks


def test_public_workflows_never_use_pull_request_target():
    wf = REPO / ".github" / "workflows"
    for f in wf.glob("*.yml"):
        code = [ln for ln in f.read_text().splitlines() if not ln.lstrip().startswith("#")]
        assert not any("pull_request_target" in ln for ln in code), f


def test_the_emitter_never_imports_the_hub_or_fastapi():
    code = ("import sys, agents_office.emitter as e; import agents_office.seal; "
            "bad = [m for m in ('fastapi', 'uvicorn', 'agents_office.hub', 'agents_office.local', 'agents_office.reducer') "
            "if m in sys.modules]; print(bad)")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(ROOT)},
                       timeout=30)
    assert r.stdout.strip() == "[]", r.stderr


def test_local_config_reads_the_plugin_config(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"office": {"name": "Den"}, "local": {"port": 9123}, "dj": {"enabled": True}}))
    c = local.config_from_env({}, data_dir=str(tmp_path))
    assert (c.name, c.port, c.dj) == ("Den", 9123, True)
    c = local.config_from_env({"AGENTS_OFFICE_NAME": "Env"}, data_dir=str(tmp_path), port=9200)
    assert (c.name, c.port) == ("Env", 9200)
    (tmp_path / "config.json").write_text("[1]")
    assert local.config_from_env({}, data_dir=str(tmp_path)).name == "AW's Office"
    (tmp_path / "config.json").write_text("{bad")
    assert local.config_from_env({}, data_dir=str(tmp_path)).port == local.DEFAULT_PORT


def test_wait_ready_gives_up(monkeypatch):
    assert plugin.wait_ready(_free_port(), timeout=0.0) is False


def test_entry_edges(home, monkeypatch):
    import io
    assert emitter.read_payload(io.StringIO('{"a": 1}')) == {"a": 1}
    assert emitter.read_payload(io.StringIO("[1]")) == {}
    assert emitter._size(home / "missing") == 0
    monkeypatch.setattr(emitter, "detach", lambda: False)
    assert emitter.run("Stop", payload(), inline=False) == "detached"
    monkeypatch.setattr(emitter, "run", lambda *a, **k: 1 / 0)
    monkeypatch.setattr(sys, "stdin", io.StringIO("{}"))
    assert emitter.main(["Stop"]) == 0


def test_a_delivered_event_drains_what_was_spooled_before(home, monkeypatch):
    s = emitter.settings(home, emitter.load_config(home))
    emitter.spool_write(s, b"old")
    sent = _capture(monkeypatch)
    assert emitter.run("UserPromptSubmit", payload()) == "ok"
    assert sent[-1] == b"old" and emitter.spooled(home) == []


def test_open_can_open_a_browser(home, monkeypatch):
    opened = []
    monkeypatch.setattr(plugin.webbrowser, "open", opened.append)
    monkeypatch.setattr(emitter, "ensure_hub", lambda s: False)
    assert plugin.main(["open", "--open"], out=lambda line: None) == 0 and opened[0].startswith("http://127.0.0.1:")


def test_stale_session_state_is_pruned(home, monkeypatch):
    _capture(monkeypatch)
    emitter.run("PreToolUse", payload(tool_name="Bash", tool_use_id="toolu_A"))
    emitter.run("UserPromptSubmit", payload(session_id="fresh"))
    old, fresh = sorted((home / "run" / "sessions").iterdir(), key=lambda p: (p / "tools").exists(), reverse=True)
    os.utime(old, (1, 1))
    assert emitter.prune_sessions(home) == 1 and not old.exists() and fresh.exists()
    assert emitter.prune_sessions(home / "nowhere") == 0


def test_install_docs_show_the_release_wheel_of_the_current_version_not_bare_pypi():
    from agents_office.plugin import release_wheel_url
    version = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["version"]
    wheel = release_wheel_url(version)
    assert wheel.endswith(f"/v{version}/agents_office-{version}-py3-none-any.whl")
    for doc in (PLUGIN / "README.md", PLUGIN / "commands" / "office.md", REPO / "README.md", REPO / "docs" / "INSTALL.md"):
        text = doc.read_text()
        assert wheel in text, f"{doc}: the wheel URL is stale or missing (bump it with the version)"
        # a bare PyPI install command fails until the package is published, so it must never be the line a user is told to run
        for line in text.splitlines():
            if re.search(r'uv tool install (--force )?("?agents-office(\[local\])?"?)\s*(#.*)?$', line.strip().strip("`")):
                assert "PyPI" in line or "published" in line, f"{doc}: bare PyPI install line: {line}"


def test_doctor_hub_deps_hint_prints_the_release_wheel(monkeypatch):
    from agents_office import plugin
    assert plugin.release_wheel_url("1.2.3") == "https://github.com/fredericowu/agents-office/releases/download/v1.2.3/agents_office-1.2.3-py3-none-any.whl"
    src = Path(plugin.__file__).read_text()
    assert 'install --force \\"agents-office[local]\\""' not in src and "release_wheel_url()" in src
