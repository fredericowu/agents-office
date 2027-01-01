"""The canonical event every CLI adapter produces, and the one default-deny function that turns it into what is sent.

An adapter (``agents_office.adapters``) reads its CLI's native hook payload and builds fresh ``Event`` objects holding raw, local
values only. ``to_wire`` is the single place that hashes, labels and drops: it sees the salt and the privacy level, the adapters
never do. What it returns is exactly one event of the ``push.normalize`` schema; every key it sends is named here.

Kinds are the hub's wire kinds (``push.KINDS``): a CLI concept with no kind is dropped by its adapter.

Privacy (default deny). ``session`` is hashed with this install's salt, never sent raw; ``cwd`` is sent as its basename at privacy
``labels`` and as a salted hash at ``metadata`` (the full path never); ``tool`` collapses MCP tool names to ``mcp`` at
``metadata``; ``tool_use`` and ``subagent`` are salted hashes; ``agent_type`` is cut to a safe charset (``subagent`` at
``metadata``); ``notification_type`` must be one the hub knows. Nothing else of a payload can reach the wire, because an ``Event``
has no other field.

``cli`` (multi-CLI S1): the adapter's name, sent only for a CLI other than Claude, so a Claude event is byte for byte what it
was. The hub gives such a session its own figure (``cc:<cli>.<project>``); a hub that does not know the key ignores it.

Pure standard library, no other module of the package: the plugin ships this file in its own copy, so it must run on Python 3.9.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any

# The hub's wire kinds (push.KINDS), kept here so the plugin's copy needs no hub module. tests/test_adapter_contract.py pins the two.
KINDS = frozenset({"session_start", "prompt", "tool_start", "tool_end", "tool_fail", "permission", "notification",
                   "subagent_start", "subagent_stop", "stop", "stop_fail", "session_end", "wait_end"})
NOTE_TYPES = frozenset({"permission_prompt", "elicitation_dialog", "idle_prompt"})
TOOL_KINDS = frozenset({"tool_start", "tool_end", "tool_fail"})
_TOOL_RE = re.compile(r"[^A-Za-z0-9_.:-]")
_LABEL_RE = re.compile(r"[^\w .,()&/+-]", re.UNICODE)
_CLI_RE = re.compile(r"[^a-z0-9_-]")
CLI_MAX = 32
DEFAULT_CLI = "claude"   # never named on the wire


@dataclass(frozen=True)
class Event:
    """One canonical event, as an adapter read it: raw local values, never sent as they are (``to_wire`` decides)."""

    kind: str                     # one of KINDS
    session: str                  # the CLI's own session id (hashed before it leaves)
    cwd: str = ""                 # the session's working folder (its basename or a hash leaves, never the path)
    tool: str = ""                # tool name
    tool_use: str = ""            # the CLI's id of one tool call (hashed)
    subagent: str = ""            # the CLI's id of a subagent (hashed)
    agent_type: str = ""          # the subagent's type
    notification_type: str = ""   # one of NOTE_TYPES, else the notification is dropped


def _hash(key: bytes, kind: str, value: str, n: int = 24) -> str:
    return hashlib.sha256(key + b"\0" + kind.encode() + b"\0" + value.encode("utf-8", "replace")).hexdigest()[:n]


def project_label(cwd: str, s, key: bytes) -> str | None:
    """The project's display label (``None``: the project is excluded). Never the full path. ``s`` is an ``emitter.Settings``."""
    base = re.split(r"[\\/]+", cwd.rstrip("/\\"))[-1] if cwd else ""   # either separator, on any OS (C:\\Users\\x\\proj, \\\\host\\share\\proj)
    if base in s.exclude:
        return None
    if base in s.aliases:
        base = s.aliases[base]
    if s.privacy == "metadata" or not base:
        return "project-" + _hash(key, "project", cwd or "-", 6)
    return re.sub(r"\s+", " ", _LABEL_RE.sub("", base)).strip()[:48] or "project-" + _hash(key, "project", cwd, 6)


def tool_label(name: str, s) -> str:
    name = _TOOL_RE.sub("", name)[:200]
    if s.privacy == "metadata" and name.startswith("mcp__"):
        return "mcp"
    return name


def cli_name(cli) -> str:
    """The CLI as the wire names it: lower case, ``[a-z0-9_-]``, at most ``CLI_MAX``; "" for Claude (or nothing left)."""
    name = _CLI_RE.sub("", cli.lower())[:CLI_MAX] if isinstance(cli, str) else ""
    return "" if name == DEFAULT_CLI else name


def to_wire(e: Event, s, key: bytes, seq: int, ts_ms: int, cli: str = "") -> dict | None:
    """The one event sent for ``e``, or ``None``. Default deny: a fresh dict naming each sent field. ``s`` is an
    ``emitter.Settings`` (its privacy level, aliases and excluded projects). ``cli`` is the adapter's name: sent as ``cli``
    unless it is Claude."""
    kind = e.kind
    if kind not in KINDS or not e.session:
        return None
    label = project_label(e.cwd, s, key)
    if label is None:
        return None
    ev: dict[str, Any] = {"kind": kind, "session": _hash(key, "session", e.session, 32), "seq": seq, "ts": ts_ms,
                          "agent": re.sub(r"[^A-Za-z0-9_.-]", "-", label)[:64], "name": label}
    if kind in TOOL_KINDS or kind == "permission":
        tool = tool_label(e.tool, s)
        if tool:
            ev["tool"] = tool
    if e.tool_use and kind in TOOL_KINDS:
        ev["tool_use"] = _hash(key, "tool_use", e.tool_use)
    if e.subagent:
        ev["subagent"] = _hash(key, "subagent", e.subagent)
    if kind in ("subagent_start", "subagent_stop") and e.agent_type:
        ev["agent_type"] = "subagent" if s.privacy == "metadata" else re.sub(r"[^A-Za-z0-9_.:-]", "", e.agent_type)[:64]
    if kind == "notification":
        if e.notification_type not in NOTE_TYPES:
            return None
        ev["notification_type"] = e.notification_type
    name = cli_name(cli)
    if name:
        ev["cli"] = name
    return ev
