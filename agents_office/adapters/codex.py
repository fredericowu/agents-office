"""Codex CLI: its lifecycle hooks (``$CODEX_HOME/hooks.json``) feed the office through the shared emitter.

Codex (0.16x) has command hooks with Claude Code's shape: ``hooks.json`` maps a hook name to groups of commands, and each command
gets one JSON payload on stdin carrying ``session_id``, ``cwd``, ``hook_event_name`` and, for the tool hooks, ``tool_name`` (``Bash``
for a shell command) and ``tool_use_id``. ``install`` wires each hook in ``HOOKS`` to ``sh "<stable copy>/hooks/office" codex hook
<Hook>`` (``bundle.launcher``); the shared ``office codex install|uninstall|status|hook`` does the rest.

What is Codex's own, and lives here:

- ``PermissionRequest`` becomes ``permission`` and the ``notification`` of type ``permission_prompt`` Claude Code sends on its own:
  Codex has no notification hook, and a self-hosted office (approvals off) shows BLOCKED from that notification only;
- ``Interrupt`` ends the turn like ``Stop``; compaction hooks are not wired (the office has no state for them);
- no transcript watcher: it reads Claude's transcript format, not a Codex rollout, so a refused prompt clears on the next prompt;
- the hook prints nothing (``hook_reply``): Codex reads a hook's stdout as a decision or as model context.

Codex asks the user to review new hooks before it runs them (its ``config.toml``): this module never writes that trust.

Standard library only; the plugin ships this folder, so it must run on Python 3.9.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .. import emitter
from ..events import Event
from .base import Adapter, Capabilities, Wiring

HOOKS_FILE = "hooks.json"
# Codex hook -> the canonical kinds it becomes (events.KINDS). Any other hook name emits nothing.
HOOKS = {
    "SessionStart": ("session_start",),
    "UserPromptSubmit": ("prompt",),
    "PreToolUse": ("tool_start",),
    "PermissionRequest": ("permission", "notification"),
    "PostToolUse": ("tool_end",),
    "SubagentStart": ("subagent_start",),
    "SubagentStop": ("subagent_stop",),
    "Stop": ("stop",),
    "Interrupt": ("stop",),
    "SessionEnd": ("session_end",),
}
# Seconds Codex gives each hook: the Claude plugin's own timeouts (the terminal hooks only hand the send to a detached child).
TIMEOUTS = {"SessionStart": 5, "SubagentStop": 2, "Stop": 2, "Interrupt": 2, "SessionEnd": 2}
# A command of ours: what ``install`` writes, or what the PoC (PR #38) wrote before the stable copy existed.
_OURS = re.compile(r'sh "[^"]*/hooks/office" codex hook [A-Za-z]+')
_POC = re.compile(r"sh \S.*/hooks/office'? codex hook [A-Za-z]+  # agents-office")


def _str(payload: dict, key: str) -> str:
    v = payload.get(key)
    return v if isinstance(v, str) else ""


def _is_ours(h: object) -> bool:
    c = h.get("command") if isinstance(h, dict) else None
    return isinstance(c, str) and bool(_OURS.fullmatch(c) or _POC.fullmatch(c))


def _ours(group: object) -> bool:
    hooks = group.get("hooks") if isinstance(group, dict) else None
    return isinstance(hooks, list) and any(_is_ours(h) for h in hooks)


def _load(path: Path) -> dict:
    """The hooks file as a dict with a ``hooks`` dict; ``ValueError`` for one this module does not understand (left untouched)."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"hooks": {}}
    except ValueError:
        raise ValueError(f"{path} is not valid JSON; nothing changed") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("hooks", {}), dict):
        raise ValueError(f"{path} is not a hooks file this command understands; nothing changed")
    doc.setdefault("hooks", {})
    return doc


def _strip(doc: dict) -> int:
    """Drop every command of ours. A group left with no command goes, and so does a hook left with no group; anything else in a
    group (the user's own command, a matcher) stays. Returns how many commands went."""
    n = 0
    for name in list(doc["hooks"]):
        groups = doc["hooks"][name]
        if not isinstance(groups, list):
            continue
        kept = []
        for g in groups:
            if not _ours(g):
                kept.append(g)
                continue
            rest = [h for h in g["hooks"] if not _is_ours(h)]
            n += len(g["hooks"]) - len(rest)
            if rest:
                kept.append({**g, "hooks": rest})
        if kept:
            doc["hooks"][name] = kept
        elif groups:
            del doc["hooks"][name]
    return n


class Codex(Adapter):
    name = "codex"
    label = "Codex CLI"
    binary = "codex"
    note = "Codex asks you to review new hooks before it runs them: approve the agents-office hooks once in Codex"
    caps = Capabilities(refusal=False, tool_failure=False, turn_failure=False)
    hook_reply = ""
    HOOKS = HOOKS

    def translate(self, name: str, payload: dict) -> list[Event]:
        kinds = HOOKS.get(name)
        if kinds is None:
            return []
        session, cwd = _str(payload, "session_id"), _str(payload, "cwd")
        out = []
        for kind in kinds:
            if kind == "notification":
                out.append(Event(kind=kind, session=session, cwd=cwd, notification_type="permission_prompt"))
            else:
                out.append(Event(kind=kind, session=session, cwd=cwd, tool=_str(payload, "tool_name"),
                                 tool_use=_str(payload, "tool_use_id"), subagent=_str(payload, "agent_id"),
                                 agent_type=_str(payload, "agent_type")))
        return out

    def config_home(self, arg=None, env=None) -> Path:
        env = os.environ if env is None else env
        return Path(arg or env.get("CODEX_HOME") or (Path.home() / ".codex")).expanduser()

    def install(self, home: Path, launcher: Path) -> list[str]:
        path = home / HOOKS_FILE
        doc = _load(path)
        cmds = {name: self.hook_command(launcher, name) for name in HOOKS}   # a path no shell can quote raises before any write
        _strip(doc)
        for name in HOOKS:
            entry = {"type": "command", "command": cmds[name], "timeout": TIMEOUTS.get(name, 10)}
            doc["hooks"].setdefault(name, []).append({"hooks": [entry]})
        emitter.write_private(path, json.dumps(doc, indent=2) + "\n")
        return list(HOOKS)

    def uninstall(self, home: Path) -> int:
        path = home / HOOKS_FILE
        if not path.exists():
            return 0
        doc = _load(path)
        n = _strip(doc)
        if n:
            emitter.write_private(path, json.dumps(doc, indent=2) + "\n")
        return n

    def wired(self, home: Path) -> Wiring:
        path = home / HOOKS_FILE
        try:
            doc = _load(path)
        except (OSError, ValueError) as exc:
            return Wiring(missing=tuple(HOOKS), notes=(str(exc),))
        hooks = doc["hooks"]
        names = tuple(n for n in HOOKS if isinstance(hooks.get(n), list) and any(_ours(g) for g in hooks[n]))
        return Wiring(wired=names, missing=tuple(n for n in HOOKS if n not in names),
                      notes=(f"hooks file {path}",
                             self.note))


ADAPTER = Codex()
