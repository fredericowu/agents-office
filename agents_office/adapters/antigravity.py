"""Antigravity CLI (``agy``): its user lifecycle hooks feed the same emitter, privacy rules and hub as Claude Code.

    office antigravity install [--config-dir DIR]     add the agents-office entry to DIR/hooks.json (default ~/.gemini/config)
    office antigravity uninstall [--config-dir DIR]   remove it, leaving every other named hook as it was
    office antigravity status [--config-dir DIR]      say which Antigravity events are wired, and what the office cannot show

``agy`` 1.6 reads its user hooks from ``~/.gemini/config/hooks.json``, the file its ``/hooks`` command writes. Unlike Claude Code
the file is keyed by a hook NAME, each name holding its events; ours is ``agents-office``, so install and uninstall touch that key
only. Each command gets one camelCase JSON payload on stdin (``conversationId``, ``cwd``, ``hookEventName``,
``toolCall.{id,name,args}``, ``result``, ``error``, ``lastUserInput``, ...), runs synchronously in the agent loop and must answer
one JSON object on stdout: the hook prints ``{}`` (allow, inject nothing, let the agent stop) and nothing else.

Event map (Antigravity -> canonical kind); ``translate`` reads ``conversationId``, ``cwd`` and ``toolCall.{id,name}`` only, so the
prompt, tool arguments and results, errors and the transcript path never reach an ``Event``:

- ``SessionStart`` -> ``session_start``;
- ``PreInvocation`` with ``invocationNum == 0`` (the first model call of a turn) -> ``prompt``; a later ``PreInvocation`` and
  every ``PostInvocation`` are not sent (they fire around every model call);
- ``PreToolUse`` -> ``tool_start``; ``PostToolUse`` -> ``tool_end``, or ``tool_fail`` when ``error`` is set;
- ``Stop`` -> ``stop``, or ``stop_fail`` when ``terminationReason`` is ``ERROR``.

Gaps (``caps``): Antigravity has no hook for a session end, a permission prompt or notification (no waiting state), or a subagent.

Before ``office setup`` a hook sends nothing (no first-run login offer from an Antigravity session).

Standard library only; the plugin ships this folder, so it must run on Python 3.9.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from .. import emitter
from ..events import Event
from .base import Adapter, Capabilities, Wiring

HOOKS_FILE = "hooks.json"
ENTRY = "agents-office"   # our named entry in hooks.json
# Antigravity hook event -> timeout in seconds. Grouped events take a matcher (``*``: every tool); the others are flat lists.
EVENTS = {"SessionStart": 5, "PreInvocation": 5, "PreToolUse": 5, "PostToolUse": 5, "Stop": 5}
GROUPED = frozenset({"PreToolUse", "PostToolUse"})


def _s(v: object) -> str:
    return v if isinstance(v, str) else ""


def _load(path: Path) -> dict:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(doc, dict):
        raise ValueError(f"{path} is not a hooks file this command understands; nothing changed")
    return doc


def _save(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    emitter.write_private(path, json.dumps(doc, indent=2) + "\n")


class Antigravity(Adapter):
    name = "antigravity"
    label = "Antigravity CLI"
    binary = "agy"
    caps = Capabilities(session_end="no", blocked=False, subagents=False)
    hook_reply = "{}"

    def translate(self, name: str, payload: dict) -> list[Event]:
        sid = _s(payload.get("conversationId"))
        if not sid:
            return []
        if name == "SessionStart":
            kind = "session_start"
        elif name == "PreInvocation":
            if payload.get("invocationNum", 0) != 0:
                return []
            kind = "prompt"
        elif name == "PreToolUse":
            kind = "tool_start"
        elif name == "PostToolUse":
            kind = "tool_fail" if _s(payload.get("error")) else "tool_end"
        elif name == "Stop":
            kind = "stop_fail" if payload.get("terminationReason") == "ERROR" else "stop"
        else:
            return []
        tc = payload.get("toolCall")
        tc = tc if isinstance(tc, dict) and kind.startswith("tool_") else {}
        return [Event(kind=kind, session=sid, cwd=_s(payload.get("cwd")), tool=_s(tc.get("name")), tool_use=_s(tc.get("id")))]

    def read_input(self, argv, stdin):
        """One payload on stdin; the event name from ``argv`` (the wired command names it), else the payload's ``hookEventName``."""
        payload = emitter.read_payload(stdin)
        name = argv[0] if argv else payload.get("hookEventName")
        return [(name, payload)] if isinstance(name, str) and name else []

    def config_home(self, arg=None, env=None) -> Path:
        env = os.environ if env is None else env
        return Path(arg).expanduser() if arg else Path(env.get("HOME") or Path.home()).expanduser() / ".gemini" / "config"

    def install(self, home: Path, launcher: Path) -> list[str]:
        """Write our named entry (an earlier one is replaced); every other named hook in the file is kept."""
        path = home / HOOKS_FILE
        doc = _load(path)
        entry: dict = {}
        for event, timeout in EVENTS.items():
            h = {"type": "command", "command": self.hook_command(launcher, event), "timeout": timeout}
            entry[event] = [{"matcher": "*", "hooks": [h]}] if event in GROUPED else [h]
        doc[ENTRY] = entry
        _save(path, doc)
        return list(EVENTS)

    def uninstall(self, home: Path) -> int:
        path = home / HOOKS_FILE
        if not path.exists():
            return 0
        doc = _load(path)
        if ENTRY not in doc:
            return 0
        del doc[ENTRY]
        _save(path, doc)
        return 1

    def wired(self, home: Path) -> Wiring:
        path = home / HOOKS_FILE
        notes = [f"hooks file {path}"]
        try:
            ours = _load(path).get(ENTRY)
        except (OSError, ValueError) as exc:
            return Wiring(missing=tuple(EVENTS), notes=(str(exc),))
        if isinstance(ours, dict) and ours.get("enabled", True) is False:
            notes.append(f"the {ENTRY} entry is disabled in Antigravity's /hooks: enable it, or run `office antigravity install`")
            ours = None
        ours = ours if isinstance(ours, dict) else {}
        names = tuple(n for n in EVENTS if isinstance(ours.get(n), list) and ours[n])
        return Wiring(wired=names, missing=tuple(n for n in EVENTS if n not in names), notes=tuple(notes))


ADAPTER = Antigravity()
