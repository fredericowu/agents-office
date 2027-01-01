"""What is unique to the OpenCode adapter (``agents_office.adapters.opencode``); the shared contract (privacy canary over a whole
session, silent before setup, the hook entry, the ``office opencode`` verbs) runs over its fixture in ``test_adapter_contract.py``.

OpenCode has no command hooks: ``install`` writes one JS plugin file that forwards a fixed handful of fields to ``office opencode
hook`` as a batch on stdin. Covered here: the event each forwarded OpenCode event becomes (subagents on their root session, MCP
tool names, the permission prompt's notification), the plugin's own stamps as ``seq``, every send inline, BLOCKED on a permission
prompt in a self-hosted office and cleared by a refusal, one ``cc:opencode.<project>`` figure, install/status/uninstall in a
throwaway config folder, the hook through the launcher staying silent, and the generated plugin file run under Node.

Translated from the OpenCode proof of concept (draft PR #40) onto the adapter base class.
"""
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from agents_office import adapters, emitter, local, plugin
from agents_office.hub import Hub
from agents_office.push import PushSource

from test_plugin_emitter import CANARIES, PLUGIN, _capture, _opened, home  # noqa: F401 - the fixture is used by name
from test_push_waits import Clock, occ, settle

FIX = json.loads((Path(__file__).parent / "fixtures" / "adapters" / "opencode" / "session.json").read_text(encoding="utf-8"))
SESSION = [p for _, p in FIX["events"]]
SID, CHILD = SESSION[0]["session_id"], SESSION[5]["session_id"]


@pytest.fixture
def oc():
    return adapters.get("opencode")


def fwd(i, **extra):
    return {**SESSION[i], **extra}


def batch(events) -> io.StringIO:
    return io.StringIO(json.dumps({"events": events}))


def test_it_is_registered_with_its_gaps(oc):
    assert "opencode" in adapters.NAMES and oc.name == "opencode" and oc.label == "OpenCode"
    assert oc.hook_reply == "" and oc.inline is True and not oc.self_wired
    assert oc.caps.gaps() == ["session end on a clean exit only"]


def test_each_forwarded_event_becomes_its_canonical_kinds(oc):
    assert oc.translate("permission.replied", fwd(0, type="permission.replied")) == []
    assert oc.translate("message.updated", fwd(0, type="message.updated")) == []
    assert oc.translate("chat.message", fwd(1, session_id=CHILD, parent_id=SID)) == []    # a subagent's prompt is not an event
    assert oc.translate("session.end", fwd(11, session_id=CHILD, parent_id=SID)) == []
    assert oc.translate("session.created", fwd(0, session_id="../x y")) == []           # not an OpenCode id
    p, n = oc.translate("permission.asked", fwd(3, tool="bash", call_id="call_1"))
    assert (p.kind, n.kind, n.notification_type) == ("permission", "notification", "permission_prompt")
    assert p.tool == "Bash" and p.tool_use == "call_1" and n.tool_use == "call_1"
    (e,) = oc.translate("session.created", fwd(5))
    assert (e.kind, e.session, e.subagent) == ("subagent_start", SID, CHILD)   # a subagent shows on its root session
    (e,) = oc.translate("session.error", fwd(10, session_id=CHILD, parent_id=SID))
    assert e.kind == "subagent_stop"
    (e,) = oc.translate("tool.execute.after", fwd(4, tool="todowrite"))
    assert (e.kind, e.tool) == ("tool_end", "TodoWrite")
    (e,) = oc.translate("tool.error", fwd(7))
    assert e.tool == "mcp__opencode__srv_do_it"   # any other tool is an MCP tool: collapsed to ``mcp`` at privacy metadata


def test_a_batch_on_stdin_is_one_hook_process(oc, home, monkeypatch, capsys):  # noqa: F811
    sent = _capture(monkeypatch)
    assert oc.hook([], batch(SESSION)) == 0
    assert capsys.readouterr().out == ""
    evs = [e for b in _opened(home, sent) for e in b["events"]]
    assert [e["kind"] for e in evs] == FIX["kinds"]
    assert {e["cli"] for e in evs} == {"opencode"}
    seqs = [e["seq"] for e in evs]
    assert seqs == sorted(set(seqs)) and seqs[0] == SESSION[0]["ts_us"]   # the plugin's own stamps, in order
    assert [e.get("tool") for e in evs if e["kind"] == "tool_fail"] == ["mcp__opencode__srv_do_it"]
    raw = json.dumps(evs)
    for c in CANARIES:
        assert c not in raw, c


def test_junk_batches_send_nothing(oc, home, monkeypatch):  # noqa: F811
    sent = _capture(monkeypatch)
    for doc in ("", "not json", "[1]", '{"events": "x"}', '{"events": [1, null, {"type": 3}, {"no": "type"}]}'):
        assert oc.hook([], io.StringIO(doc)) == 0
    assert sent == []


def test_every_event_is_sent_inline(oc, home, monkeypatch):  # noqa: F811
    """Never the detached sender: OpenCode fires a SessionStart or Stop milliseconds before the next event, and a send from a
    second process would reach the hub after it (the office would show the run end and restart)."""
    monkeypatch.delenv("AGENTS_OFFICE_INLINE")
    _capture(monkeypatch)
    jobs = []
    monkeypatch.setattr(emitter, "spawn_job", lambda job, env=None: jobs.append(job) or True)
    assert oc.run("session.created", SESSION[0]) == "ok"
    assert oc.run("session.idle", SESSION[9]) == "ok"
    assert jobs == []


def test_a_slow_office_hands_the_rest_of_the_batch_to_detached_senders(oc, home, monkeypatch):  # noqa: F811
    """The plugin file kills a hook at 10 s and has already dropped the batch: past the deadline the rest is detached, not lost."""
    from agents_office.adapters import opencode
    monkeypatch.delenv("AGENTS_OFFICE_INLINE")
    sent = _capture(monkeypatch)
    jobs = []
    monkeypatch.setattr(emitter, "spawn_job", lambda job, env=None: jobs.append(job) or True)
    clock = iter([0.0, 0.0, 0.0] + [100.0] * 50)   # the deadline is set, two events are sent inline, then time is up
    monkeypatch.setattr(opencode.time, "monotonic", lambda: next(clock))
    assert oc.hook([], batch(SESSION[:5])) == 0
    assert len(sent) == 2 and [j["events"][0][1]["kind"] for j in jobs] == ["tool_start", "permission", "tool_end"]
    assert oc.detaches("session.idle", []) is False   # the deadline ends with the hook


def _office(home, events, monkeypatch, oc):  # noqa: F811
    sent = _capture(monkeypatch)
    oc.hook([], batch(events))
    evs = [e for b in _opened(home, sent) for e in b["events"]]
    clock = Clock(evs[-1]["ts"] / 1000)
    store = local.LocalPushState(clock=clock)   # the self-hosted hub's own ingest: it drops ``permission``
    hub = Hub([PushSource(store)], clock=clock)
    store.ingest(evs)
    settle(hub, clock)
    return occ(hub, "cc:opencode.myproj")


def test_a_permission_prompt_is_blocked_in_a_self_hosted_office(oc, home, monkeypatch):  # noqa: F811
    """The local hub drops ``permission``; the notification the adapter adds is what paints BLOCKED. One figure per CLI and
    project: ``cc:opencode.<project>``."""
    o = _office(home, SESSION[:4], monkeypatch, oc)
    assert o["state"] == "blocked"


def test_a_refused_permission_clears_blocked(oc, home, monkeypatch):  # noqa: F811
    """OpenCode marks the tool part ``error`` when the user says no: the figure goes back to work instead of staying BLOCKED."""
    refused = fwd(4, type="tool.error")
    assert _office(home, SESSION[:4] + [refused], monkeypatch, oc)["state"] != "blocked"


def test_install_status_uninstall_in_a_throwaway_config_folder(oc, tmp_path):
    cdir = tmp_path / "opencode"
    office = tmp_path / "bundle" / "hooks" / "office"
    office.parent.mkdir(parents=True)
    office.write_text("#!/bin/sh\n")
    names = oc.install(cdir, office)
    assert names and set(names) <= set(oc.FORWARDED)
    assert oc.install(cdir, office) == names   # idempotent
    path = cdir / "plugins" / oc.PLUGIN_FILE
    src = path.read_text(encoding="utf-8")
    assert src.startswith(oc.MARK + "\n") and "__OFFICE__" not in src and json.dumps(str(office)) in src
    w = oc.wired(cdir)
    assert w.wired == tuple(names) and w.missing == () and any(str(office) in n for n in w.notes)
    mine = cdir / "plugins" / "mine.js"
    mine.write_text("export const Mine = async () => ({})\n")
    assert oc.uninstall(cdir) == 1 and not path.exists() and mine.exists()
    assert oc.uninstall(cdir) == 0
    w = oc.wired(cdir)
    assert w.wired == () and w.missing == tuple(oc.FORWARDED)
    path.write_text("// someone else's file\n")
    with pytest.raises(ValueError):
        oc.install(cdir, office)
    assert oc.uninstall(cdir) == 0 and path.read_text() == "// someone else's file\n"


def test_status_names_a_launcher_that_is_gone(oc, tmp_path):
    cdir = tmp_path / "opencode"
    oc.install(cdir, tmp_path / "gone" / "hooks" / "office")
    assert any("missing" in n for n in oc.wired(cdir).notes)


def test_config_home_follows_opencode(oc):
    assert oc.config_home("/a") == Path("/a")
    assert oc.config_home(None, {"OPENCODE_CONFIG_DIR": "/b", "XDG_CONFIG_HOME": "/c"}) == Path("/b")
    assert oc.config_home(None, {"XDG_CONFIG_HOME": "/c"}) == Path("/c/opencode")
    assert oc.config_home(None, {}) == Path.home() / ".config" / "opencode"


def test_office_opencode_install_wires_the_stable_copy_not_this_folder(oc, home, tmp_path, monkeypatch):  # noqa: F811
    """Through the real command: the plugin file runs ``~/.agents-office/bundle/hooks/office`` (S2), never the plugin folder the
    command ran from (its path carries the Claude plugin's version)."""
    from agents_office import bundle
    monkeypatch.setattr(bundle, "source", lambda start=None: PLUGIN)
    cdir = tmp_path / "oc"
    lines: list[str] = []
    assert plugin.main(["opencode", "install", "--config-dir", str(cdir)], out=lines.append) == 0
    src = (cdir / "plugins" / oc.PLUGIN_FILE).read_text(encoding="utf-8")
    assert json.dumps(str(bundle.launcher(home))) in src and str(PLUGIN) not in src
    lines.clear()
    assert plugin.main(["opencode", "status", "--config-dir", str(cdir)], out=lines.append) == 0, lines
    assert lines[-1] == "OpenCode: the office will not show: session end on a clean exit only"
    assert plugin.main(["opencode", "uninstall", "--config-dir", str(cdir)], out=lines.append) == 0
    assert not (cdir / "plugins" / oc.PLUGIN_FILE).exists() and not bundle.dest(home).exists()


def test_the_hook_through_the_launcher_prints_nothing_and_exits_0(home):  # noqa: F811
    for stdin in (json.dumps({"events": SESSION[:2]}), "not json", ""):
        r = subprocess.run(["sh", str(PLUGIN / "hooks" / "office"), "opencode", "hook"], input=stdin.encode(), capture_output=True,
                           timeout=30, env={"AGENTS_OFFICE_HOME": str(home), "AGENTS_OFFICE_INLINE": "1", "PATH": "/usr/bin:/bin",
                                            "AGENTS_OFFICE_PYTHON": sys.executable})
        assert r.returncode == 0 and r.stdout == b""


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
def test_the_plugin_file_forwards_only_its_fields(oc, tmp_path, home, monkeypatch):  # noqa: F811
    """Run the generated plugin file under Node with canary-laden OpenCode events and a stand-in launcher that records stdin:
    only ids, the directory, tool names and stamps come out, every event arrives (the last ones at exit), and the batches
    become the expected office events through the real adapter."""
    out = tmp_path / "forwarded.jsonl"
    stub = tmp_path / "stub-launcher"
    stub.write_text(f'cat >> "{out}"\necho >> "{out}"\n')
    js = tmp_path / "agents-office.mjs"
    js.write_text(oc.plugin_source(stub))
    driver = tmp_path / "drive.mjs"
    driver.write_text(DRIVE)
    r = subprocess.run([NODE, str(driver), str(js), "/home/u/SECRETDIR-CANARY/myproj"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    batches = [line for line in out.read_text().splitlines() if line.strip()]
    fwds = [e for b in batches for e in json.loads(b)["events"]]
    raw = json.dumps(fwds)
    for c in CANARIES:
        if c != "SECRETDIR-CANARY":   # the session's directory is forwarded (locally) on purpose: the emitter labels or hashes it
            assert c not in raw, c
    assert {k for e in fwds for k in e} <= {"type", "session_id", "parent_id", "cwd", "ts_us", "tool", "call_id"}
    assert [e["type"] for e in fwds] == ["session.created", "chat.message", "tool.execute.before", "permission.asked", "tool.error",
                                         "session.created", "tool.execute.after", "session.idle", "session.idle", "session.end"]
    stamps = [e["ts_us"] for e in fwds]
    assert all(b - a >= 2 for a, b in zip(stamps, stamps[1:])), stamps   # a permission's notification (stamp + 1) never ties
    sent = _capture(monkeypatch)
    for b in batches:
        oc.hook([], io.StringIO(b))
    kinds = [e["kind"] for b in _opened(home, sent) for e in b["events"]]
    assert kinds == ["session_start", "prompt", "tool_start", "permission", "notification", "tool_fail", "subagent_start", "tool_end",
                     "subagent_stop", "stop", "session_end"]
