"""The Antigravity CLI adapter (proof of concept): ``agy`` sessions in the same office, through the same emitter as the Claude plugin.

    office antigravity install [--config-dir DIR]     add the agents-office hooks to DIR/hooks.json (default ~/.gemini/config)
    office antigravity uninstall [--config-dir DIR]   remove them, leaving every other hook as it was
    office antigravity status [--config-dir DIR]      say which Antigravity events are wired

Antigravity CLI (``agy`` 1.6) reads its user lifecycle hooks from ``~/.gemini/config/hooks.json``, the file its ``/hooks`` command
writes and its backend shares. Unlike Claude Code the file is keyed by a hook NAME, each name holding its events; ours is the
``agents-office`` entry, so install and uninstall touch that key only. Each command gets one camelCase JSON payload on stdin
(``conversationId``, ``cwd``, ``hookEventName``, ``toolCall.{id,name,args}``, ``result``, ``lastUserInput``, ...) and must answer
one JSON object on stdout; hooks run synchronously and block the agent loop.

What the adapter does (``hook``): a FRESH Claude-shaped payload is built from the four fields the emitter reads (``session_id``
from ``conversationId``, ``cwd``, ``tool_name`` and ``tool_use_id`` from ``toolCall``) and handed to ``emitter.run`` under the
Claude hook name it maps to. Nothing else of the Antigravity payload is copied, so the prompt (``lastUserInput``), tool arguments,
tool results, errors and the transcript path never reach the emitter, whatever its own rules. Sealing, spool, privacy levels and
the hub start apply unchanged.

Event map (Antigravity -> Claude hook name):

- ``SessionStart`` -> ``SessionStart``; ``PreInvocation`` with ``invocationNum == 0`` (the first model call of a turn) ->
  ``UserPromptSubmit``; later ``PreInvocation`` and every ``PostInvocation`` are not sent (they fire around every model call);
- ``PreToolUse`` -> ``PreToolUse``; ``PostToolUse`` -> ``PostToolUse``, or ``PostToolUseFailure`` when ``error`` is set;
- ``Stop`` -> ``Stop``, or ``StopFailure`` when ``terminationReason`` is ``ERROR``.

Not available from Antigravity hooks: a session end, a permission prompt, a notification and subagent start/stop (see the PR).

The hook prints ``{}`` (a valid answer for every Antigravity hook contract: allow, inject nothing, let the agent stop) and nothing
else, exits 0, and does nothing before ``office setup`` (no first-run login offer from an Antigravity session).

Standard library only; the plugin ships this module in its own copy (``plugins/agents-office/lib``), so it must run on Python 3.9.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
import sys
from pathlib import Path

from . import emitter

HOOKS_FILE = "hooks.json"
NAME = "agents-office"   # our named entry in hooks.json

# Antigravity hook event -> timeout in seconds. Grouped events take a matcher (``*``: every tool); the others are flat lists.
EVENTS = {"SessionStart": 5, "PreInvocation": 5, "PreToolUse": 5, "PostToolUse": 5, "Stop": 5}
GROUPED = frozenset({"PreToolUse", "PostToolUse"})


def config_dir(arg: str | None = None, env: dict | None = None) -> Path:
    env = os.environ if env is None else env
    return Path(arg or Path(env.get("HOME") or Path.home()) / ".gemini" / "config").expanduser()


def launcher() -> Path:
    """The plugin's ``hooks/office`` next to this copy of the package (``plugins/agents-office/lib/agents_office`` -> ``../../hooks``)."""
    return Path(__file__).resolve().parent.parent.parent / "hooks" / "office"


def command(office: Path, event: str) -> str:
    return f"sh {shlex.quote(str(office))} antigravity hook {event}"


def _s(v: object) -> str:
    return v if isinstance(v, str) else ""


def translate(event: str, payload: dict) -> list[tuple[str, dict]]:
    """The (Claude hook name, payload) pairs one Antigravity hook becomes; empty for an event that is not sent."""
    sid = _s(payload.get("conversationId"))
    if not sid:
        return []
    if event == "SessionStart":
        hook = "SessionStart"
    elif event == "PreInvocation":
        if payload.get("invocationNum", 0) != 0:
            return []
        hook = "UserPromptSubmit"
    elif event == "PreToolUse":
        hook = "PreToolUse"
    elif event == "PostToolUse":
        hook = "PostToolUseFailure" if _s(payload.get("error")) else "PostToolUse"
    elif event == "Stop":
        hook = "StopFailure" if payload.get("terminationReason") == "ERROR" else "Stop"
    else:
        return []
    p = {"session_id": sid, "cwd": _s(payload.get("cwd")), "hook_event_name": hook}
    tc = payload.get("toolCall")
    if hook.startswith(("PreToolUse", "PostToolUse")) and isinstance(tc, dict):
        if _s(tc.get("name")):
            p["tool_name"] = tc["name"]
        if _s(tc.get("id")):
            p["tool_use_id"] = tc["id"]
    return [(hook, p)]


def hook(event: str, payload: dict, env: dict | None = None) -> list[str]:
    """Run one Antigravity hook through the emitter. Prints nothing; returns the emitter's outcome per event (for tests)."""
    env = os.environ if env is None else env
    if emitter.load_config(emitter.home(env)) is None:
        return []
    now = emitter.T0_US
    return [emitter.run(name, p, env, now_us=now + i) for i, (name, p) in enumerate(translate(event, payload))]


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


def entry(office: Path) -> dict:
    out: dict = {}
    for name, timeout in EVENTS.items():
        h = {"type": "command", "command": command(office, name), "timeout": timeout}
        out[name] = [{"matcher": "*", "hooks": [h]}] if name in GROUPED else [h]
    return out


def install(cdir: Path, office: Path | None = None) -> list[str]:
    """Write our named entry (an earlier one is replaced); every other named hook in the file is kept. Returns the events."""
    office = office or launcher()
    if not office.is_file():   # e.g. run from the pip package, which ships no hooks/office: hooks would point at nothing
        raise ValueError(f"no plugin launcher at {office}; run `office antigravity install` from the agents-office plugin; nothing changed")
    path = cdir / HOOKS_FILE
    doc = _load(path)
    doc[NAME] = entry(office)
    _save(path, doc)
    return list(EVENTS)


def uninstall(cdir: Path) -> bool:
    path = cdir / HOOKS_FILE
    if not path.exists():
        return False
    doc = _load(path)
    if NAME not in doc:
        return False
    del doc[NAME]
    _save(path, doc)
    return True


def wired(cdir: Path) -> list[str]:
    try:
        ours = _load(cdir / HOOKS_FILE).get(NAME)
    except ValueError:
        return []
    if not isinstance(ours, dict) or ours.get("enabled", True) is False:
        return []
    return [n for n in EVENTS if isinstance(ours.get(n), list) and ours[n]]


def cmd_antigravity(root: Path, args, out) -> int:
    if args.agy_cmd == "hook":   # an Antigravity hook: never fails the session; stdout is exactly one JSON object
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                hook(args.event, emitter.read_payload(sys.stdin))
        except Exception:  # noqa: BLE001
            pass
        sys.stdout.write("{}\n")
        sys.stdout.flush()
        return 0
    cdir = config_dir(getattr(args, "config_dir", None))
    try:
        if args.agy_cmd == "install":
            names = install(cdir)
            out(f"Antigravity: agents-office hooks added to {cdir / HOOKS_FILE} ({', '.join(names)}).")
            if emitter.load_config(root) is None:
                out("No office is set up on this machine yet: run `office setup` first, or the hooks send nothing.")
            return 0
        if args.agy_cmd == "uninstall":
            gone = uninstall(cdir)
            out(f"Antigravity: agents-office hooks {'removed from' if gone else 'were not in'} {cdir / HOOKS_FILE}.")
            return 0
        names = wired(cdir)
        missing = [n for n in EVENTS if n not in names]
        out(f"Antigravity hooks file: {cdir / HOOKS_FILE}")
        out(f"wired: {', '.join(names) or 'none'}")
        if missing:
            out(f"not wired: {', '.join(missing)}")
        return 0 if not missing else 1
    except (OSError, ValueError) as exc:
        out(f"Antigravity: {exc}")
        return 1


def add_parser(sub) -> None:
    ag = sub.add_parser("antigravity", help="send Antigravity CLI (agy) sessions to the same office (proof of concept)")
    cs = ag.add_subparsers(dest="agy_cmd", required=True)
    for name in ("install", "uninstall", "status"):
        p = cs.add_parser(name)
        p.add_argument("--config-dir", help="default: ~/.gemini/config")
    cs.add_parser("hook", help="run by Antigravity: one hook payload on stdin").add_argument("event")
    ag.set_defaults(fn=cmd_antigravity)
