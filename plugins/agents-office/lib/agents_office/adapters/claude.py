"""Claude Code: the adapter behind the plugin's ``hooks/hooks.json`` (``hooks/emit <HookEvent>`` -> ``emitter.run``).

Claude Code's hook names map one to one onto the canonical kinds (``HOOK_KINDS``). What only Claude has lives here, not in the
shared emitter: the first-run device login offer on ``SessionStart`` with no setup, the one ``systemMessage`` hint line a
``SessionStart`` may print, the transcript watcher that sees an Esc or "No" on a permission prompt (it needs the local
``transcript_path``, which never leaves this machine), and the ghost ``SubagentStop`` Claude sends after every ``Stop``.

The hooks are wired by the Claude Code plugin itself (its manifest): ``install`` and ``uninstall`` have nothing to write.

Standard library only; the plugin ships this folder, so it must run on Python 3.9.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from .. import emitter
from ..events import Event
from .base import Adapter, Capabilities, Wiring

# Hook event -> canonical kind (events.KINDS). Any other hook name emits nothing.
HOOK_KINDS = {
    "SessionStart": "session_start",
    "UserPromptSubmit": "prompt",
    "PreToolUse": "tool_start",
    "PostToolUse": "tool_end",
    "PostToolUseFailure": "tool_fail",
    "PermissionRequest": "permission",
    "Notification": "notification",
    "SubagentStart": "subagent_start",
    "SubagentStop": "subagent_stop",
    "Stop": "stop",
    "StopFailure": "stop_fail",
    "SessionEnd": "session_end",
}
# The hooks registered sync in hooks/hooks.json: their send goes to a detached child. Every other hook is async.
TERMINAL = frozenset({"Stop", "StopFailure", "SubagentStop", "SessionEnd", "SessionStart"})
MANIFEST = Path(__file__).resolve().parent.parent.parent.parent / "hooks" / "hooks.json"   # in the plugin's copy only


def _str(payload: dict, key: str) -> str:
    v = payload.get(key)
    return v if isinstance(v, str) else ""


class Claude(Adapter):
    name = "claude"
    label = "Claude Code"
    binary = "claude"
    caps = Capabilities()   # reports everything the office shows
    self_wired = "the Claude Code plugin wires its own hooks (`claude plugin install agents-office`); nothing to write here"

    def translate(self, name: str, payload: dict) -> list[Event]:
        kind = HOOK_KINDS.get(name)
        if kind is None:
            return []
        e = Event(kind=kind, session=_str(payload, "session_id"), cwd=_str(payload, "cwd"), tool=_str(payload, "tool_name"),
                  tool_use=_str(payload, "tool_use_id"), subagent=_str(payload, "agent_id"),
                  agent_type=_str(payload, "agent_type"), notification_type=_str(payload, "notification_type"))
        if kind == "subagent_stop" and not e.agent_type and not e.subagent:
            return []   # the ghost SubagentStop Claude sends after every Stop
        return [e]

    def detaches(self, name: str, events: list[Event]) -> bool:
        return name in TERMINAL

    def before_setup(self, name, payload, root, env, now_us, inline) -> str:
        if name == "SessionStart" and payload.get("source") == "startup":
            from .. import login   # first run on this machine: offer the device login (no network in this process)
            return login.session_start(root, payload, env, now_us, bool(env.get("AGENTS_OFFICE_INLINE")) if inline is None else inline)
        return "no_setup"

    def observe(self, s, name, payload, e, ev) -> None:
        emitter.track(s, name, payload, ev)   # the whole payload: a permission prompt's transcript_path starts the watcher

    def before_send(self, name, payload, root) -> None:
        if name == "SessionStart" and payload.get("source") in ("startup", "resume"):
            emitter._print_hint(root)   # before the child starts: this is the one line a hook prints, and the only one the user sees

    def hook(self, argv, stdin=None, stdout=None, env=None) -> int:
        """The same as ``hooks/emit <HookEvent>``: a ``SessionStart`` may print its one ``systemMessage`` line."""
        return emitter.main(list(argv))

    def config_home(self, arg=None, env=None) -> Path:
        env = os.environ if env is None else env
        return Path(arg or env.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude")).expanduser()

    def wired(self, home: Path) -> Wiring:
        """The hooks of the plugin's own manifest, when this is the plugin's copy; the package alone wires nothing."""
        try:
            hooks = json.loads(MANIFEST.read_text(encoding="utf-8")).get("hooks") or {}
        except (OSError, ValueError, AttributeError):
            return Wiring(notes=("this copy is not the Claude Code plugin: install the plugin to wire the hooks "
                                 "(`claude plugin install agents-office`)",))
        names = tuple(n for n in HOOK_KINDS if n in hooks)
        return Wiring(wired=names, missing=tuple(n for n in HOOK_KINDS if n not in hooks),
                      notes=(f"wired by the plugin's manifest {MANIFEST}",))


ADAPTER = Claude()
