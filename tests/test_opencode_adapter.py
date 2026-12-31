"""The OpenCode adapter (``agents_office.opencode``): an OpenCode plugin file feeds the same emitter, privacy rules and hub.

The forwarded events below have the shape the generated plugin file sends from a real OpenCode 1.19 session (recorded from a
scripted session against a mock model; every value replaced by a canary, plus fields the plugin file never sends, to prove the
adapter drops them too). Covered: the privacy canary over a whole session (adapter side, and the plugin file itself run under
Node), the event each OpenCode event becomes (subagents, MCP tool names), BLOCKED on a permission prompt in a self-hosted office
and cleared by a refusal, install/uninstall/status, and the hook command staying silent and exiting 0.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from agents_office import emitter, local, opencode

from test_plugin_emitter import CANARIES, PLUGIN, _capture, _opened, home  # noqa: F401 - the fixture is used by name
from agents_office.hub import Hub
from agents_office.push import PushSource
from test_push_waits import Clock, occ, settle


T0_US = 1_800_000_000_000_000
SID = "ses_SESSION-CANARY-01"
CHILD = "ses_AGENTID-CANARY-02"


def fwd(event, i, **extra):
    base = {"type": event, "session_id": SID, "parent_id": "", "cwd": "/home/u/SECRETDIR-CANARY/myproj", "ts_us": T0_US + i * 1000,
            # never sent by the plugin file; here to prove the adapter would drop them anyway
            "prompt": "PROMPT-CANARY", "args": {"command": "INPUT-CANARY"}, "output": "OUTPUT-CANARY", "error": "ERROR-CANARY",
            "transcript_path": "/x/TRANSCRIPT-CANARY.jsonl"}
    return {**base, **extra}


SESSION = [
    fwd("session.created", 0),
    fwd("chat.message", 1),
    fwd("tool.execute.before", 2, tool="bash", call_id="call_TOOLUSE-CANARY"),
    fwd("permission.asked", 3, tool="bash", call_id="call_TOOLUSE-CANARY"),
    fwd("tool.execute.after", 4, tool="bash", call_id="call_TOOLUSE-CANARY"),
    fwd("session.created", 5, session_id=CHILD, parent_id=SID),
    fwd("tool.execute.before", 6, session_id=CHILD, parent_id=SID, tool="grep", call_id="call_TOOLUSE-CANARY-2"),
    fwd("tool.error", 7, session_id=CHILD, parent_id=SID, tool="srv_do_it", call_id="call_TOOLUSE-CANARY-2"),
    fwd("session.idle", 8, session_id=CHILD, parent_id=SID),
    fwd("session.idle", 9),
    fwd("session.error", 10),
    fwd("session.end", 11),
]
KINDS = ["session_start", "prompt", "tool_start", "permission", "notification", "tool_end", "subagent_start", "tool_start", "tool_fail",
         "subagent_stop", "stop", "stop_fail", "session_end"]


@pytest.mark.parametrize("level", ["labels", "metadata"])
def test_privacy_canary_over_an_opencode_session(home, monkeypatch, level):  # noqa: F811
    cfg = emitter.load_config(home)
    cfg["privacy"]["level"] = level
    emitter.save_config(home, cfg)
    sent = _capture(monkeypatch)
    assert all(o == "ok" for o in opencode.hook_batch({"events": SESSION}))
    batches = _opened(home, sent)
    raw = b"".join(json.dumps(b).encode() for b in batches)
    for c in CANARIES:
        assert c.encode() not in raw, c
    events = [b["events"][0] for b in batches]
    assert [e["kind"] for e in events] == KINDS
    assert [e["seq"] for e in events] == sorted(e["seq"] for e in events)   # the plugin's stamps, in order
    sub = [e for e in events if e.get("subagent")]
    assert len(sub) == 4 and all(e["session"] == events[0]["session"] for e in sub)   # a subagent shows on its root session
    assert [e.get("tool") for e in events if e["kind"] == "tool_fail"] == ["mcp" if level == "metadata" else "mcp__opencode__srv_do_it"]


def test_each_opencode_event_maps_onto_a_claude_hook():
    assert {h for h in list(opencode.EVENTS.values()) + list(opencode.SUBAGENT_EVENTS.values())} <= set(emitter.KIND_OF)
    assert opencode.translate("permission.replied", fwd("permission.replied", 0)) == []
    assert opencode.translate("message.updated", fwd("message.updated", 0)) == []
    assert opencode.translate("chat.message", fwd("chat.message", 0, session_id=CHILD, parent_id=SID)) == []   # a subagent's prompt
    assert opencode.translate("session.end", fwd("session.end", 0, session_id=CHILD, parent_id=SID)) == []
    assert opencode.translate("session.created", fwd("session.created", 0, session_id="../x y")) == []        # not an OpenCode id
    (h1, p1), (h2, p2) = opencode.translate("permission.asked", fwd("permission.asked", 0, tool="bash", call_id="call_1"))
    assert (h1, h2) == ("PermissionRequest", "Notification") and p2["notification_type"] == "permission_prompt"
    assert p1["tool_name"] == "Bash" and p1["tool_use_id"] == "call_1"
    assert set(p1) == {"session_id", "cwd", "hook_event_name", "tool_name", "tool_use_id"}   # a fresh dict: nothing else carried
    ((h, p),) = opencode.translate("session.created", fwd("session.created", 0, session_id=CHILD, parent_id=SID))
    assert h == "SubagentStart" and p["session_id"] == SID and p["agent_id"] == CHILD
    ((h, p),) = opencode.translate("tool.execute.after", fwd("tool.execute.after", 0, tool="todowrite"))
    assert (h, p["tool_name"]) == ("PostToolUse", "TodoWrite")


def _office(home, events, monkeypatch):  # noqa: F811
    sent = _capture(monkeypatch)
    opencode.hook_batch({"events": events})
    evs = [e for b in _opened(home, sent) for e in b["events"]]
    clock = Clock(evs[-1]["ts"] / 1000)
    store = local.LocalPushState(clock=clock)   # the self-hosted hub's own ingest: it drops ``permission``
    hub = Hub([PushSource(store)], clock=clock)
    assert store.ingest(evs)["rejected"] == 1
    settle(hub, clock)
    return occ(hub, "cc:myproj")["state"]


def test_a_permission_prompt_is_blocked_in_a_self_hosted_office(home, monkeypatch):  # noqa: F811
    """The local hub drops ``permission``; the notification the adapter adds is what paints BLOCKED."""
    assert _office(home, SESSION[:4], monkeypatch) == "blocked"


def test_a_refused_permission_clears_blocked(home, monkeypatch):  # noqa: F811
    """OpenCode marks the tool part ``error`` when the user says no: the figure goes back to work instead of staying BLOCKED."""
    refused = fwd("tool.error", 4, tool="bash", call_id="call_TOOLUSE-CANARY")
    assert _office(home, SESSION[:4] + [refused], monkeypatch) != "blocked"


def test_nothing_runs_before_setup(tmp_path, monkeypatch):
    sent = _capture(monkeypatch)
    assert opencode.hook_batch({"events": SESSION}, env={"AGENTS_OFFICE_HOME": str(tmp_path)}) == []
    assert sent == [] and not (tmp_path / "run").exists()


def test_junk_batches_send_nothing(home, monkeypatch):  # noqa: F811
    sent = _capture(monkeypatch)
    for doc in ({}, {"events": "x"}, {"events": [1, None, {"type": 3}, {"no": "type"}]}):
        assert opencode.hook_batch(doc) == []
    assert sent == []


def test_install_status_uninstall(tmp_path):
    cdir = tmp_path / "opencode"
    office = Path('/opt/x y/plugins/agents-office/hooks/off"ice')
    path = opencode.install(cdir, office)
    assert opencode.install(cdir, office) == path == cdir / "plugins" / "agents-office.js"
    src = path.read_text()
    assert src.startswith(opencode.MARK + "\n") and "__OFFICE__" not in src
    assert opencode.wired(cdir) == str(office)   # the launcher path, JSON-quoted in the file
    mine = cdir / "plugins" / "mine.js"
    mine.write_text("export const Mine = async () => ({})\n")
    assert opencode.uninstall(cdir) is True and not path.exists() and mine.exists()
    assert opencode.uninstall(cdir) is False and opencode.wired(cdir) is None
    path.write_text("// someone else's file\n")
    with pytest.raises(ValueError):
        opencode.install(cdir, office)
    assert opencode.uninstall(cdir) is False and path.read_text() == "// someone else's file\n"


def test_config_dir_follows_opencode():
    assert opencode.config_dir("/a") == Path("/a")
    assert opencode.config_dir(None, {"OPENCODE_CONFIG_DIR": "/b", "XDG_CONFIG_HOME": "/c"}) == Path("/b")
    assert opencode.config_dir(None, {"XDG_CONFIG_HOME": "/c"}) == Path("/c/opencode")
    assert opencode.config_dir(None, {}) == Path.home() / ".config" / "opencode"


def test_install_refuses_without_a_plugin_launcher(tmp_path, monkeypatch):
    """From the source package or a pip install there is no ``hooks/office`` next to the module: wiring it would be a dead plugin."""
    monkeypatch.setattr(opencode, "launcher", lambda: tmp_path / "no" / "hooks" / "office")
    with pytest.raises(ValueError):
        opencode.install(tmp_path)
    assert not (tmp_path / "plugins").exists()


def test_the_plugins_own_copy_finds_its_launcher():
    r = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); from agents_office import opencode; "
                        "print(opencode.launcher())", str(PLUGIN / "lib")], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and Path(r.stdout.strip()) == (PLUGIN / "hooks" / "office").resolve()


def test_the_hook_command_prints_nothing_and_exits_0(home):  # noqa: F811
    for stdin in (json.dumps({"events": SESSION[:2]}), "not json", ""):
        r = subprocess.run(["sh", str(PLUGIN / "hooks" / "office"), "opencode", "hook"], input=stdin.encode(), capture_output=True,
                           timeout=30, env={"AGENTS_OFFICE_HOME": str(home), "AGENTS_OFFICE_INLINE": "1", "PATH": "/usr/bin:/bin",
                                            "AGENTS_OFFICE_PYTHON": sys.executable})
        assert r.returncode == 0 and r.stdout == b""


def test_what_the_emitter_prints_never_reaches_opencode(home, monkeypatch, capsys):  # noqa: F811
    import io

    from agents_office import plugin
    monkeypatch.setattr(emitter, "run", lambda *a, **k: print('{"systemMessage": "LEAK"}') or "ok")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"events": SESSION[:1]})))
    assert plugin.main(["opencode", "hook"]) == 0
    assert capsys.readouterr().out == ""


NODE = shutil.which("node")
DRIVE = r"""
const [file, dir] = process.argv.slice(2);
const { AgentsOffice } = await import("file://" + file);
const h = await AgentsOffice({ directory: dir, project: { worktree: "INPUT-CANARY" } });
const ev = (type, properties) => h.event({ event: { type, properties } });
const S = "ses_root1", C = "ses_child1";
await ev("session.created", { info: { id: S, title: "PROMPT-CANARY", directory: dir } });
await h["chat.message"]({ sessionID: S, agent: "build" }, { message: { id: "m" }, parts: [{ type: "text", text: "PROMPT-CANARY" }] });
await h["tool.execute.before"]({ tool: "bash", sessionID: S, callID: "call_1" }, { args: { command: "INPUT-CANARY" } });
await ev("permission.asked", { id: "per_1", sessionID: S, permission: "bash", patterns: ["INPUT-CANARY"],
                               metadata: { command: "INPUT-CANARY" }, always: ["INPUT-CANARY"], tool: { messageID: "m", callID: "call_1" } });
await ev("permission.replied", { sessionID: S, requestID: "per_1", reply: "reject" });
await ev("message.part.updated", { part: { type: "tool", sessionID: S, callID: "call_1", tool: "bash",
                                           state: { status: "error", error: "ERROR-CANARY", input: { command: "INPUT-CANARY" } } } });
await ev("session.created", { info: { id: C, parentID: S, title: "PROMPT-CANARY" } });
await h["tool.execute.after"]({ tool: "read", sessionID: C, callID: "call_2", args: { filePath: "INPUT-CANARY" } },
                              { title: "OUTPUT-CANARY", output: "OUTPUT-CANARY", metadata: { output: "OUTPUT-CANARY" } });
await ev("session.idle", { sessionID: C });
await ev("message.updated", { info: { id: "m2", text: "ASSISTANT-CANARY" } });
await ev("session.idle", { sessionID: S });
// exit now: the plugin file sends what is left, then session.end, before the process is gone
"""


@pytest.mark.skipif(NODE is None or os.name == "nt" or shutil.which("sh") is None, reason="needs node and sh")
def test_the_plugin_file_forwards_only_its_fields(tmp_path, home, monkeypatch):  # noqa: F811
    """Run the generated plugin file under Node with canary-laden OpenCode events and a stand-in launcher that records stdin:
    only ids, the directory, tool names and stamps come out, every event arrives (the last ones at exit), and the batches
    become the expected office events through the real adapter."""
    out = tmp_path / "forwarded.jsonl"
    stub = tmp_path / "stub-launcher"
    stub.write_text(f'cat >> "{out}"\necho >> "{out}"\n')
    js = tmp_path / "agents-office.mjs"
    js.write_text(opencode.plugin_source(stub))
    driver = tmp_path / "drive.mjs"
    driver.write_text(DRIVE)
    r = subprocess.run([NODE, str(driver), str(js), "/home/u/SECRETDIR-CANARY/myproj"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    batches = [json.loads(line) for line in out.read_text().splitlines() if line.strip()]
    fwds = [e for b in batches for e in b["events"]]
    raw = json.dumps(fwds)
    for c in CANARIES:
        if c != "SECRETDIR-CANARY":   # the session's directory is forwarded (locally) on purpose: the emitter labels or hashes it
            assert c not in raw, c
    assert {k for e in fwds for k in e} <= {"type", "session_id", "parent_id", "cwd", "ts_us", "tool", "call_id"}
    assert [e["type"] for e in fwds] == ["session.created", "chat.message", "tool.execute.before", "permission.asked", "tool.error",
                                         "session.created", "tool.execute.after", "session.idle", "session.idle", "session.end"]
    assert [e["ts_us"] for e in fwds] == sorted({e["ts_us"] for e in fwds})
    sent = _capture(monkeypatch)
    for b in batches:
        opencode.hook_batch(b)
    kinds = [b["events"][0]["kind"] for b in _opened(home, sent)]
    assert kinds == ["session_start", "prompt", "tool_start", "permission", "notification", "tool_fail", "subagent_start", "tool_end",
                     "subagent_stop", "stop", "session_end"]


def test_every_event_is_sent_inline(home, monkeypatch):  # noqa: F811
    """Never the emitter's detached sender: a SessionStart or Stop sent from a second process would reach the hub after the
    next event (OpenCode fires them milliseconds apart), so the office would show the run end and restart."""
    monkeypatch.delenv("AGENTS_OFFICE_INLINE")
    seen = []
    monkeypatch.setattr(emitter, "run", lambda hook, p, env, now_us=None, inline=None: seen.append((hook, inline)) or "ok")
    opencode.hook_batch({"events": [SESSION[0], SESSION[9]]})
    assert seen == [("SessionStart", True), ("Stop", True)]
