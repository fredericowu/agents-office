"""Characterization of what a Claude Code hook sends: the wire bytes, the detached job and what the hook prints, pinned byte for byte.

The golden file was written from master before the adapters refactor (slice S0 of the multi-CLI design). A change to the event a
Claude hook produces, to the job it hands a detached child, to what it prints, or to when it starts the local hub fails here.

    AGENTS_OFFICE_WRITE_GOLDEN=1 python -m pytest tests/test_claude_golden.py    rewrite the file (only for an intended change)

Everything that varies between runs is fixed: the salt, the event order stamp, the ports and URLs. Sealing is random, so the bytes
pinned are the plain batch handed to ``deliver`` (``emitter.batch``), which is exactly what gets sealed.
"""
import base64
import io
import json
import os
from pathlib import Path

import pytest

from agents_office import emitter

GOLDEN = Path(__file__).resolve().parent / "fixtures" / "adapters" / "claude" / "golden.json"
SALT = bytes(range(32))
T0 = 1_800_000_000_000_000
PORT = 9440
HUB_KEY = base64.b64encode(b"fake hub public key").decode()   # not a real key: nothing is sealed here


def payload(**extra):
    base = {"session_id": "SESSION-CANARY-0001", "cwd": "/home/u/SECRETDIR-CANARY/myproj",
            "transcript_path": "/home/u/.claude/TRANSCRIPT-CANARY.jsonl", "prompt_id": "p1", "permission_mode": "default"}
    return {**base, **extra}


# A whole Claude session (the privacy-canary session of test_plugin_emitter.py) plus every hook that must send nothing.
SESSION = [
    ("SessionStart", payload(source="startup", model="m")),
    ("UserPromptSubmit", payload(prompt="PROMPT-CANARY")),
    ("PreToolUse", payload(tool_name="Bash", tool_use_id="TOOLUSE-CANARY", tool_input={"command": "INPUT-CANARY"})),
    ("PermissionRequest", payload(tool_name="Bash", tool_input={"command": "INPUT-CANARY"},
                                  permission_suggestions=[{"x": "INPUT-CANARY"}])),
    ("Notification", payload(notification_type="permission_prompt", message="NOTE-CANARY")),
    ("PostToolUse", payload(tool_name="AskUserQuestion", tool_use_id="TOOLUSE-CANARY",
                            tool_input={"answers": {"q": "ANSWER-CANARY"}}, tool_response={"answers": "ANSWER-CANARY",
                                                                                              "out": "OUTPUT-CANARY"})),
    ("PreToolUse", payload(tool_name="mcp__srv__do_it", tool_use_id="TOOLUSE-CANARY-3")),
    ("PostToolUseFailure", payload(tool_name="mcp__srv__do_it", tool_use_id="TOOLUSE-CANARY-3", error="ERROR-CANARY")),
    ("SubagentStart", payload(agent_id="AGENTID-CANARY", agent_type="Explore")),
    ("PreToolUse", payload(tool_name="Grep", tool_use_id="TOOLUSE-CANARY-2", agent_id="AGENTID-CANARY", agent_type="Explore",
                           tool_input={"pattern": "INPUT-CANARY"})),
    ("PostToolUse", payload(tool_name="Grep", tool_use_id="TOOLUSE-CANARY-2", agent_id="AGENTID-CANARY", agent_type="Explore")),
    ("SubagentStop", payload(agent_id="AGENTID-CANARY", agent_type="Explore", agent_transcript_path="/x/TRANSCRIPT-CANARY",
                             last_assistant_message="ASSISTANT-CANARY")),
    ("SubagentStop", payload(agent_type="")),                                   # the ghost Claude sends after every Stop
    ("Notification", payload(notification_type="idle_prompt", message="NOTE-CANARY")),
    ("Notification", payload(notification_type="other", message="NOTE-CANARY")),
    ("Notification", payload(notification_type="elicitation_dialog")),
    ("Interrupt", payload()),                                                   # not a hook the office knows
    ("Stop", {"cwd": "/x"}),                                                    # no session id
    ("UserPromptSubmit", payload(cwd="C:\\Users\\x\\winproj", session_id="S2")),
    ("UserPromptSubmit", payload(cwd="/a/hidden", session_id="S3")),            # excluded in the aliases scenario
    ("UserPromptSubmit", payload(cwd="/a/aliased", session_id="S4")),
    ("UserPromptSubmit", payload(cwd="", session_id="S5")),
    ("UserPromptSubmit", payload(cwd="/a/we!rd~name  with   spaces", session_id="S6")),
    ("Stop", payload(last_assistant_message="ASSISTANT-CANARY", stop_hook_active=False)),
    ("StopFailure", payload(error="ERROR-CANARY", error_details="ERROR-CANARY")),
    ("SessionStart", payload(source="resume")),
    ("SessionStart", payload(source="compact")),
    ("SessionEnd", payload(reason="prompt_input_exit")),
]


def _config(scenario: str) -> dict | None:
    if scenario == "no-setup":
        return None
    cfg = emitter.default_config()
    cfg["install_id"] = "00000000-0000-4000-8000-000000000000"
    cfg["local"]["port"] = PORT
    if scenario == "metadata":
        cfg["privacy"]["level"] = "metadata"
    if scenario == "aliases":
        cfg["privacy"]["aliases"] = {"aliased": "My Alias"}
        cfg["privacy"]["exclude_projects"] = ["hidden"]
    if scenario in ("local-and-cloud", "refused-hint", "refused-hint-resume"):
        cfg["cloud"] = {"url": "https://office.example.test", "hub_key": HUB_KEY, "enabled": True}
        cfg["local"]["enabled"] = True
    if scenario == "cloud-only":
        cfg["mode"] = "cloud"
        cfg["cloud"] = {"url": "https://office.example.test", "hub_key": HUB_KEY}
    if scenario == "paused":
        cfg["paused"] = True
    if scenario == "off":
        cfg["mode"] = "off"
    return cfg


SCENARIOS = ["labels", "metadata", "aliases", "local-and-cloud", "cloud-only", "refused-hint", "refused-hint-resume", "paused",
             "off", "no-setup", "detached"]


def record(scenario: str, tmp_path: Path, monkeypatch, capsys) -> list[str]:
    """Run the whole session once and return every observable effect, in order, as text."""
    h = tmp_path / "office"
    h.mkdir()
    for k in [k for k in os.environ if k.startswith("CLAUDE_PLUGIN_OPTION_")]:
        monkeypatch.delenv(k)
    monkeypatch.setenv("AGENTS_OFFICE_HOME", str(h))
    monkeypatch.delenv("AGENTS_OFFICE_INLINE", raising=False)
    monkeypatch.setenv("AGENTS_OFFICE_DEFAULT_URL", "https://office.example.test")
    cfg = _config(scenario)
    if cfg is not None:
        emitter.save_config(h, cfg)
        emitter.write_private(h / "salt", SALT)
        emitter.write_private(h / "ingest_token", "tok")
        emitter.write_private(h / "cloud_token", "ctok")
        emitter.write_private(h / "hub_public.key", b"local-public-key")
    if scenario in ("refused-hint", "refused-hint-resume"):
        emitter.write_private(emitter.status_path(h), json.dumps({"targets": {
            "cloud": {"state": "unauthorized", "origin": "https://office.example.test", "last_attempt": 0, "since": 0}}}))
    log: list[str] = []

    def fake_deliver(s, events, *, ensure=None):
        log.append(f"  deliver {s.target} {s.privacy} {emitter.batch(events).decode()}")
        return "ok"

    def fake_job(job, env=None):
        log.append(f"  job {json.dumps(job)}")
        return True

    monkeypatch.setattr(emitter, "deliver", fake_deliver)
    monkeypatch.setattr(emitter, "spawn_job", fake_job)
    monkeypatch.setattr(emitter, "ensure_hub", lambda s: log.append(f"  ensure_hub {s.target}") or False)
    monkeypatch.setattr(emitter, "spawn_watch", lambda s, session: log.append(f"  watch {session}"))
    monkeypatch.setattr(emitter, "sealing_available", lambda: True)
    inline = scenario != "detached" and scenario != "no-setup"
    session = SESSION if scenario != "refused-hint-resume" else [("SessionStart", payload(source="resume"))] + SESSION[1:]
    for i, (hook, p) in enumerate(session):
        got = emitter.run(hook, json.loads(json.dumps(p)), now_us=T0 + i, inline=inline)
        log.append(f"{hook} -> {got}")
        out = capsys.readouterr().out
        if out:
            log.append(f"  stdout {out!r}")
    sessions = sorted(p.relative_to(h).as_posix() for p in (h / "run" / "sessions").rglob("*")) if (h / "run" / "sessions").is_dir() else []
    log.append(f"sessions {sessions}")
    return log


def test_the_main_hook_entry_reads_the_hook_name_from_argv_or_the_payload(tmp_path, monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(emitter, "run", lambda hook, p, *a, **k: seen.append((hook, p.get("x"))) or "ok")
    for argv, stdin in ((["Stop"], '{"x": 1}'), ([], '{"hook_event_name": "PreToolUse", "x": 2}'), ([], "not json")):
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
        assert emitter.main(argv) == 0
    assert seen == [("Stop", 1), ("PreToolUse", 2)] and capsys.readouterr().out == ""


def _golden() -> dict:
    return json.loads(GOLDEN.read_text(encoding="utf-8")) if GOLDEN.is_file() else {}


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_claude_hook_output_is_byte_identical_to_the_golden_file(scenario, tmp_path, monkeypatch, capsys):
    got = record(scenario, tmp_path, monkeypatch, capsys)
    if os.environ.get("AGENTS_OFFICE_WRITE_GOLDEN") == "1":
        doc = _golden()
        doc[scenario] = got
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        pytest.skip("golden file written")
    want = _golden().get(scenario)
    assert want is not None, f"no golden entry for {scenario}: run with AGENTS_OFFICE_WRITE_GOLDEN=1 on master"
    assert got == want
