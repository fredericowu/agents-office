"""The Codex CLI adapter (proof of concept): Codex sessions in the same office, through the same emitter as the Claude plugin.

    office codex install [--codex-home DIR]     add the agents-office hooks to $CODEX_HOME/hooks.json (default ~/.codex)
    office codex uninstall [--codex-home DIR]   remove them, leaving every other hook as it was
    office codex status [--codex-home DIR]      say which Codex events are wired
    office codex hook <Event>                   what each Codex hook runs (the payload on stdin; silent, always exits 0)

Codex (0.16x) has lifecycle hooks with the Claude Code shape: a ``hooks.json`` in ``$CODEX_HOME`` maps an event name to command hooks,
and each command gets one JSON payload on stdin carrying ``session_id``, ``cwd``, ``hook_event_name`` and, for the tool events,
``tool_name`` (``Bash`` for a shell command) and ``tool_use_id``. That is what ``emitter.build_event`` reads, so there is no
Codex-specific event code: each hook runs ``office codex hook <Event>`` through the plugin's own launcher, which hands the payload
to ``emitter.run`` under the Claude hook name it maps to. The emitter's default-deny privacy rules, sealing, spool and hub start
apply unchanged; nothing leaves the machine that the Claude plugin does not send.

What the adapter changes on the way (``hook``):

- ``PermissionRequest`` also sends the ``Notification`` of type ``permission_prompt`` Claude Code sends a few seconds later:
  Codex has no Notification hook, and a self-hosted office (approvals off) paints BLOCKED from that notification only;
- ``Interrupt`` ends the turn like ``Stop``; compaction events are not wired (the office has no state for them);
- ``transcript_path`` is dropped: the transcript watcher reads Claude's transcript format, not a Codex rollout;
- nothing runs before ``office setup`` (no first-run login offer from a Codex session) and nothing is printed (Codex would read a
  hook's stdout as a decision or as model context).

Codex reviews new hooks before it runs them (``hooks.state`` in its ``config.toml``): this module never writes that trust, the user
approves the hooks in Codex once.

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
MARK = "agents-office"   # an entry whose command names our launcher and carries this word is ours (install/uninstall)

# Codex hook event -> (the Claude hook name given to the emitter, timeout in seconds). Same timeouts as the Claude plugin.
EVENTS = {
    "SessionStart": ("SessionStart", 5),
    "UserPromptSubmit": ("UserPromptSubmit", 10),
    "PreToolUse": ("PreToolUse", 10),
    "PermissionRequest": ("PermissionRequest", 10),
    "PostToolUse": ("PostToolUse", 10),
    "SubagentStart": ("SubagentStart", 10),
    "SubagentStop": ("SubagentStop", 2),
    "Stop": ("Stop", 2),
    "Interrupt": ("Stop", 2),
    "SessionEnd": ("SessionEnd", 2),
}
DROP = ("transcript_path", "agent_transcript_path")


def codex_home(arg: str | None = None, env: dict | None = None) -> Path:
    env = os.environ if env is None else env
    return Path(arg or env.get("CODEX_HOME") or (Path.home() / ".codex")).expanduser()


def launcher() -> Path:
    """The plugin's ``hooks/office`` next to this copy of the package (``plugins/agents-office/lib/agents_office`` -> ``../../hooks``)."""
    return Path(__file__).resolve().parent.parent.parent / "hooks" / "office"


def command(office: Path, event: str) -> str:
    return f"sh {shlex.quote(str(office))} codex hook {event}  # {MARK}"


def translate(event: str, payload: dict) -> list[tuple[str, dict]]:
    """The (Claude hook name, payload) pairs one Codex hook becomes; empty for an event that is not wired."""
    if event not in EVENTS:
        return []
    p = {k: v for k, v in payload.items() if k not in DROP}
    hook = EVENTS[event][0]
    out = [(hook, p)]
    if event == "PermissionRequest":
        out.append(("Notification", {**p, "hook_event_name": "Notification", "notification_type": "permission_prompt"}))
    return out


def hook(event: str, payload: dict, env: dict | None = None, now_us: int | None = None) -> list[str]:
    """Run one Codex hook through the emitter. Prints nothing; returns the emitter's outcome per event (for tests). ``seq`` is
    the hook process's start time (``emitter.T0_US``), plus one per extra event, so the hub keeps them in the order Codex fired."""
    env = os.environ if env is None else env
    if emitter.load_config(emitter.home(env)) is None:
        return []
    out = []
    now = emitter.T0_US if now_us is None else now_us
    for i, (name, p) in enumerate(translate(event, payload)):
        out.append(emitter.run(name, p, env, now_us=now + i))
    return out


def _ours(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    hooks = entry.get("hooks")
    return isinstance(hooks, list) and any(isinstance(h, dict) and str(h.get("command", "")).endswith(f"# {MARK}") for h in hooks)


def _load(path: Path) -> dict:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"hooks": {}}
    if not isinstance(doc, dict) or not isinstance(doc.get("hooks", {}), dict):
        raise ValueError(f"{path} is not a hooks file this command understands; nothing changed")
    doc.setdefault("hooks", {})
    return doc


def _strip(doc: dict) -> int:
    n = 0
    for name in list(doc["hooks"]):
        groups = doc["hooks"][name]
        if not isinstance(groups, list):
            continue
        kept = [g for g in groups if not _ours(g)]
        n += len(groups) - len(kept)
        if kept:
            doc["hooks"][name] = kept
        else:
            del doc["hooks"][name]
    return n


def _save(path: Path, doc: dict) -> None:
    emitter.write_private(path, json.dumps(doc, indent=2) + "\n")


def install(home: Path, office: Path | None = None) -> list[str]:
    """Wire every event in ``EVENTS``; an earlier install of ours is replaced, anything else in the file is kept. Returns the events."""
    if office is None:
        office = launcher()
        if not office.is_file():   # the source package or a pip install: no plugin launcher next to it for Codex to run
            raise ValueError(f"no plugin launcher at {office}: run `codex install` through the plugin's hooks/office; nothing changed")
    path = home / HOOKS_FILE
    doc = _load(path)
    _strip(doc)
    for name, (_, timeout) in EVENTS.items():
        doc["hooks"].setdefault(name, []).append({"hooks": [{"type": "command", "command": command(office, name), "timeout": timeout}]})
    _save(path, doc)
    return list(EVENTS)


def uninstall(home: Path) -> int:
    path = home / HOOKS_FILE
    if not path.exists():
        return 0
    doc = _load(path)
    n = _strip(doc)
    if n:
        _save(path, doc)
    return n


def wired(home: Path) -> list[str]:
    try:
        doc = _load(home / HOOKS_FILE)
    except ValueError:
        return []
    return [name for name, groups in doc["hooks"].items() if isinstance(groups, list) and any(_ours(g) for g in groups)]


def cmd_codex(root: Path, args, out) -> int:
    if args.codex_cmd == "hook":   # a Codex hook: never fails the session, never prints
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                hook(args.event, emitter.read_payload(sys.stdin))
        except Exception:  # noqa: BLE001
            pass
        return 0
    home = codex_home(getattr(args, "codex_home", None))
    try:
        if args.codex_cmd == "install":
            names = install(home)
            out(f"Codex: agents-office hooks added to {home / HOOKS_FILE} ({', '.join(names)}).")
            out("Codex asks you to review new hooks before it runs them: approve them once in Codex.")
            if emitter.load_config(root) is None:
                out("No office is set up on this machine yet: run `office setup` first, or the hooks send nothing.")
            return 0
        if args.codex_cmd == "uninstall":
            n = uninstall(home)
            out(f"Codex: {n} agents-office hook entr{'y' if n == 1 else 'ies'} removed from {home / HOOKS_FILE}.")
            return 0
        names = wired(home)
        missing = [n for n in EVENTS if n not in names]
        out(f"Codex hooks file: {home / HOOKS_FILE}")
        out(f"wired: {', '.join(names) or 'none'}")
        if missing:
            out(f"not wired: {', '.join(missing)}")
        return 0 if not missing else 1
    except (OSError, ValueError) as exc:
        out(f"Codex: {exc}")
        return 1


def add_parser(sub) -> None:
    cx = sub.add_parser("codex", help="send Codex CLI sessions to the same office (proof of concept)")
    cs = cx.add_subparsers(dest="codex_cmd", required=True)
    for name in ("install", "uninstall", "status"):
        p = cs.add_parser(name)
        p.add_argument("--codex-home", help="default: $CODEX_HOME or ~/.codex")
    cs.add_parser("hook", help="run by Codex: one hook payload on stdin").add_argument("event")
    cx.set_defaults(fn=cmd_codex)
