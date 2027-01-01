"""Push events: the state a push ingest builds, and the ``Source`` that feeds it to a hub.

A hook emitter (the Claude plugin) posts batches of small events to ``POST /ingest/v1/events`` (``ingest.py``). They land in
a ``PushState``: one per scope, held by a process-level ``PushRegistry``, so it outlives the hub that draws it (a hosted hub
entry is evicted after a while with no viewer; the next event or viewer gets a new hub over the same state).

The event schema is privacy-minimal and default deny (``normalize``): a session handle, a per-session sequence number, a
time, a kind from a fixed set, and a few names and opaque ids. Nothing else in the posted object is ever read, so a prompt,
tool input or output, an error, assistant text, a transcript path, a cwd or a notification text can never reach the state,
whatever the emitter sends. The session handle is hashed again here, so a raw session id (a resume handle) is never held.

Order and duplicates:

- every event has a deterministic id (a hash of its session, sequence number and identifying fields), so a batch posted twice
  or an event delivered live and from the spool is counted once;
- an event is held ``reorder_s`` (250 ms) before it is applied, so batches that cross on the wire are applied in order;
- what the office shows of a session is a fold of ALL its events sorted by (seq, id), recomputed when one arrives, so the runs,
  their states and the open permission prompts are the same whatever order the events came in. Tool animations are the one
  transient part: a tool event older than one already fed for its run is not replayed.

How a session maps onto the reducer: a turn (``prompt`` to ``stop``) is one run of the session's agent; a subagent is a run of
its own (its own session key) handed off from the turn. A hub that starts mid-turn (a restart, an evicted state) opens the run on
the first activity event, so the figure is back on the next event.

Waits (BLOCKED). Claude asks its human (a permission prompt, or an AskUserQuestion, which goes through the same hook) right
after the ``tool_start`` of the tool it asks about: the ``permission`` event names no tool use, so it is bound to the newest
open tool of its scope (the main turn, or one subagent). A bound wait ends the current run segment, so the reducer, which
paints BLOCKED only for a session with no active run, shows the figure waiting; when the session goes on, a new segment of the
same turn starts. A ``notification`` of type ``permission_prompt`` or ``elicitation_dialog`` is the late fallback (about 6 s
after, only while the prompt is open); ``idle_prompt`` never starts a wait (no BLOCKED after a finished turn).

A wait clears on, and only on:

- the end of the tool use it waits on, or a new tool start, in its own scope ("Yes" or an answer); the turn goes on in a new
  segment. A parallel tool of the same scope finishing does not clear it;
- ``wait_end`` for its tool use (Esc or "No": no hook fires, so the emitter's transcript watcher reports the refused tool use,
  see ``transcript.py``); the turn is over;
- a turn or session event (``prompt``, ``stop``, ``stop_fail``, ``session_end``);
- ``WAIT_TTL_S`` (24 h) with no event: the session is dropped.

Events of another scope never clear it: a subagent's tool calls do not unblock its parent. How each wait closed is kept, so
the source names it in ``answered`` or ``dismissed`` and a capped list elsewhere never reads it as displaced. A ``permission``
with no open tool to bind to (an emitter that missed the ``tool_start``) stays what it was before waits: a pending question of
the running turn, closed by the next event of the session.

CLIs (multi-CLI S1). An event may name its CLI (``cli``, free text kept to ``[a-z0-9_-]``, so a new CLI needs no hub release;
not part of the event id; no schema bump). Claude names none, or ``claude``: its slugs stay ``cc:<project>``. Any other CLI's
session is its own figure, ``cc:<cli>.<project>`` (``cc:<cli>`` when it names no project), its subagents ``cc:<cli>.<type>``,
and its roster row carries ``cli`` for the inspect panel.

Pure engine: standard library only.
"""

from __future__ import annotations

import copy
import hashlib
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from . import sanitize
from .hub import PUSH_PREFIX, ReducerPort, push_id

SCHEMA_VERSION = 1
REORDER_S = 0.25                 # an event waits this long before it is applied, so crossed batches apply in order
MAX_EVENTS_PER_BATCH = 500
MAX_SESSIONS = 256               # per scope; the least recently active beyond it are dropped
MAX_EVENTS_PER_SESSION = 2048    # past it the oldest events are folded into the session's base and dropped
SESSION_TTL_S = 6 * 3600         # a session with no event for this long is forgotten (the reducer's own retention, HOME_AFTER_S)
TURN_STALE_S = 1800              # an open turn with no event for this long ended without a Stop (the CLI died): it is closed
WAIT_TTL_S = 24 * 3600           # a session waiting on its human with no event for this long is dropped (the reducer's STALE_AFTER_S)
MAX_RUNS_PER_SESSION = 32        # finished runs of a session kept for the reducer (the newest)
FUTURE_SKEW_S = 60               # an event time further ahead of the hub clock than this is taken as the hub clock
DEFAULT_AGENT = "claude"
CLI_MAX = 32
_CLI_RE = re.compile(r"[^a-z0-9_-]")

# Hook events, by the name the emitter sends. Anything else is rejected.
KINDS = frozenset({
    "session_start",   # SessionStart
    "prompt",          # UserPromptSubmit: a turn starts (the prompt itself is never sent)
    "tool_start",      # PreToolUse
    "tool_end",        # PostToolUse
    "tool_fail",       # PostToolUseFailure
    "permission",      # PermissionRequest: the turn waits on its human
    "notification",    # Notification (its text is never sent)
    "subagent_start",  # SubagentStart
    "subagent_stop",   # SubagentStop
    "stop",            # Stop: the turn finished
    "stop_fail",       # StopFailure
    "session_end",     # SessionEnd
    "wait_end",        # not a hook: the transcript watcher saw the open tool use refused (Esc or "No" fire no hook)
})
NOTE_WAITS = frozenset({"permission_prompt", "elicitation_dialog"})   # Notification types that mean "waiting on the human"
NOTE_TYPES = NOTE_WAITS | {"idle_prompt"}
MAX_OPEN_TOOLS = 64              # per scope; the oldest open tool use beyond it is forgotten
MAX_CLOSED = 64                  # closed waits remembered per session (how each closed)
ACTIVITY = frozenset({"tool_start", "tool_end", "tool_fail", "permission", "subagent_start", "subagent_stop"})
_CLOSERS = frozenset({"tool_start", "tool_end", "tool_fail", "prompt", "stop", "stop_fail", "session_end"})


def _h(*parts: str, n: int = 20) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:n]


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def cli_name(value: Any) -> str:
    """The CLI an event names, kept to ``[a-z0-9_-]`` (a ``.`` or ``:`` would split the slug); "" for Claude or none."""
    name = _CLI_RE.sub("", value.lower())[:CLI_MAX] if isinstance(value, str) else ""
    return "" if name == DEFAULT_AGENT else name


def cli_slug(cli: str, name: str) -> str:
    """The push slug of ``name`` (a project, a subagent type) in ``cli``: ``cc:<name>`` for Claude, else ``cc:<cli>.<name>``."""
    if not cli:
        return push_id(name)
    return push_id(f"{cli}.{name}" if name else cli)


def _bare_name(slug: str, cli: str) -> str:
    """The display name a slug falls back to: ``cc:codex.proj`` in Codex is ``proj`` (the CLI is shown apart), ``cc:proj`` is ``proj``."""
    bare = slug[len(PUSH_PREFIX):]
    return bare[len(cli) + 1:] if cli and bare.startswith(cli + ".") else bare


def normalize(raw: Any, now: float) -> dict | None:
    """One posted event reduced to the fields the office uses, or ``None`` when it is not a valid event. Default deny: a fresh
    dict naming each kept field; every other key of ``raw`` is never read."""
    if not isinstance(raw, dict):
        return None
    kind = raw.get("kind")
    handle = raw.get("session")
    seq, ts = _int(raw.get("seq")), _int(raw.get("ts"))
    if kind not in KINDS or not isinstance(handle, str) or not handle or len(handle) > 256:
        return None
    if seq is None or seq < 0 or ts is None or ts <= 0:
        return None
    # Compared before dividing: an int too large for a float (json allows thousands of digits) is clamped, never divided.
    t = now + FUTURE_SKEW_S if ts > (now + FUTURE_SKEW_S) * 1000.0 else ts / 1000.0
    cli = cli_name(raw.get("cli"))
    agent = sanitize.ident(raw.get("agent"))
    ev = {
        "session": PUSH_PREFIX + _h("session", handle),   # hashed here as well: a raw session id is never held
        "seq": seq,
        "t": t,
        "kind": kind,
        "agent": cli_slug(cli, agent) if agent else "",   # "" when the event names none
        "name": sanitize.name(raw.get("name")),
        "tool": sanitize.tool_name(raw.get("tool")) if kind in ("tool_start", "tool_end", "tool_fail", "permission") else "",
        "tool_use": _h("tool", raw["tool_use"]) if isinstance(raw.get("tool_use"), str) and raw["tool_use"] else "",
        "subagent": _h("sub", raw["subagent"]) if isinstance(raw.get("subagent"), str) and raw["subagent"] else "",
        "agent_type": sanitize.ident(raw.get("agent_type")),
        # A fixed set, never the notification's text.
        "note": raw.get("notification_type") if kind == "notification" and raw.get("notification_type") in NOTE_TYPES else "",
        "cli": cli,   # not part of the id
    }
    # Deterministic id: the same event, posted twice or from the spool, has the same id. The time is not part of it.
    ev["id"] = _h(ev["session"], str(seq), kind, ev["tool_use"], ev["subagent"], ev["tool"], n=24)
    return ev


# ---------------------------------------------------------------- the fold of one session


def _new_base() -> dict:
    return {"runs": OrderedDict(), "cur": "", "children": {}, "perm": None, "turn": 0,
            "wait": None, "open": {}, "closed": {}}


def _row(run_id: str, agent: str, session: str, t: float, initiator: str, parent: str = "") -> dict:
    return {"id": run_id, "agent": agent, "session": session, "status": "running", "started": t, "ended": None,
            "initiator": initiator, "parent": parent, "last": t}


def _end(fold: dict, run_id: str, status: str, t: float) -> None:
    r = fold["runs"].get(run_id)
    if r is not None and r["status"] == "running":
        r["status"], r["ended"] = status, max(t, r["started"])


def _end_children(fold: dict, t: float, status: str = "success") -> None:
    for sub, rid in list(fold["children"].items()):
        _end(fold, rid, status, t)
        del fold["children"][sub]


def _closed(fold: dict, qid: str, how: str) -> None:
    fold["closed"][qid] = how
    while len(fold["closed"]) > MAX_CLOSED:
        del fold["closed"][next(iter(fold["closed"]))]


def _bind(fold: dict, scope: str, tool: str) -> str:
    """The tool use a wait of ``scope`` is about: its newest open tool (of the same tool name when the event names one)."""
    open_ = list(fold["open"].get(scope, {}).items())
    for tu, name in reversed(open_):
        if not tool or name == tool:
            return tu
    return ""


def _wait_clear(w: dict, ev: dict) -> str:
    """How ``ev`` closes the open wait ``w``: "answered", "dismissed" or "" (it does not)."""
    kind = ev["kind"]
    if kind in ("prompt", "session_end"):
        return "dismissed"   # a new prompt instead of an answer: the prompt was refused with Esc
    if kind in ("stop", "stop_fail"):
        return "answered"
    if kind == "wait_end":
        return "dismissed" if ev["tool_use"] and ev["tool_use"] == w["tool_use"] else ""
    if ev["subagent"] != w["scope"]:
        return ""   # another scope (a subagent of a waiting turn, or the turn of a waiting subagent): never clears it
    if kind == "tool_start":
        return "answered"   # a new tool of the same scope: the session went on, so the human answered
    if kind in ("tool_end", "tool_fail") and ev["tool_use"] and ev["tool_use"] == w["tool_use"]:
        return "answered"   # the tool it waited on ran; a parallel tool of the same scope finishing is not an answer
    return ""   # another scope (a subagent of a waiting turn, or the turn of a waiting subagent): never clears it


def _open_turn(fold: dict, sid: str, agent: str, ev: dict, initiator: str) -> str:
    rid = push_id(f"{sid[len(PUSH_PREFIX):]}.{ev['seq']}")
    fold["runs"][rid] = _row(rid, agent, sid, ev["t"], initiator)
    fold["runs"].move_to_end(rid)
    fold["cur"] = rid
    return rid


def _fold(base: dict, sid: str, agent: str, events: list[dict], tools: dict | None) -> dict:
    """Apply ``events`` (sorted) to a copy of ``base``. ``tools`` collects the tool events per run (None: not wanted)."""
    f = copy.deepcopy(base)
    for ev in events:
        kind, t = ev["kind"], ev["t"]
        cur = f["cur"] if f["cur"] and f["runs"].get(f["cur"], {}).get("status") == "running" else ""
        if kind in _CLOSERS or kind == "permission":
            if f["perm"] is not None:
                _closed(f, f["perm"]["id"], "answered")
            f["perm"] = None   # the next thing the session does answers (or abandons) the prompt
        w = f["wait"]
        how = _wait_clear(w, ev) if w is not None else ""
        if how:
            f["wait"] = None
            _closed(f, w["id"], how)
            if kind == "wait_end":   # Esc or "No": Claude drops the turn and waits for a new prompt
                _end_children(f, t, "cancelled")
                f["open"], f["cur"] = {}, ""
                continue
            if how == "answered" and kind in ("tool_start", "tool_end", "tool_fail") and w["resume"]:
                cur = _open_turn(f, sid, agent, ev, "human")   # the human answered: the turn goes on in a new segment
        if kind in ("permission", "notification"):
            waits = kind == "permission" or ev["note"] in NOTE_WAITS
            tu = _bind(f, ev["subagent"], ev["tool"]) if waits else ""
            if f["wait"] is not None and waits:
                continue   # the same prompt again (the late Notification): one wait
            if tu:
                rid = cur or f["children"].get(ev["subagent"], "") or next(reversed(f["runs"]), "")
                if cur:
                    _end(f, cur, "success", t)   # the segment ends: a session with no active run is painted BLOCKED
                    f["cur"] = ""
                f["wait"] = {"id": push_id("q." + ev["id"]), "scope": ev["subagent"], "tool_use": tu, "run": rid, "t": t,
                             "resume": bool(cur)}
                continue
            if kind == "notification":
                continue
        if kind == "wait_end":
            continue   # nothing waits on that tool use (already answered): ignored
        if kind == "prompt":
            if cur:
                _end_children(f, t)
                _end(f, cur, "success", t)   # a new prompt without a Stop: the previous turn is over
            f["open"] = {}
            _open_turn(f, sid, agent, ev, "human")
            continue
        if kind in ACTIVITY and not cur and not (kind == "subagent_stop") and f["wait"] is None:
            cur = _open_turn(f, sid, agent, ev, "other")   # a hub that came up mid-turn: the next event brings the figure back
        if cur:
            f["runs"][cur]["last"] = t
        if kind in ("tool_start", "tool_end", "tool_fail") and ev["tool_use"]:
            open_ = f["open"].setdefault(ev["subagent"], {})
            if kind == "tool_start":
                open_[ev["tool_use"]] = ev["tool"]
                while len(open_) > MAX_OPEN_TOOLS:
                    del open_[next(iter(open_))]
            else:
                open_.pop(ev["tool_use"], None)
        if kind in ("tool_start", "tool_end", "tool_fail"):
            target = f["children"].get(ev["subagent"], cur) if ev["subagent"] else cur
            if target and tools is not None:
                tools.setdefault(target, []).append(ev)
            if target and target != cur:
                f["runs"][target]["last"] = t
        elif kind == "permission":
            if cur:
                f["perm"] = {"id": push_id("q." + ev["id"]), "run": cur, "t": t}
        elif kind == "subagent_start":
            if ev["subagent"] and ev["subagent"] not in f["children"]:
                key = PUSH_PREFIX + _h(sid, "sub", ev["subagent"])
                rid = push_id(f"{key[len(PUSH_PREFIX):]}.{ev['seq']}")
                slug = cli_slug(ev["cli"], ev["agent_type"] or "subagent")
                f["runs"][rid] = _row(rid, slug, key, t, "agent_run", parent=cur)
                f["children"][ev["subagent"]] = rid
        elif kind == "subagent_stop":
            # Claude sends a ghost SubagentStop with no agent after every Stop: one we never saw start is ignored
            rid = f["children"].pop(ev["subagent"], "") if ev["subagent"] else ""
            if rid:
                _end(f, rid, "success", t)
                f["open"].pop(ev["subagent"], None)
        elif kind in ("stop", "stop_fail", "session_end"):
            _end_children(f, t)
            if cur:
                _end(f, cur, "error" if kind == "stop_fail" else ("cancelled" if kind == "session_end" else "success"), t)
            f["cur"], f["open"] = "", {}
    return f


@dataclass
class PushSession:
    sid: str
    agent: str
    name: str = ""
    cli: str = ""           # the CLI this session runs in ("" for Claude): the first event (by seq) that names one
    events: dict = field(default_factory=dict)   # id -> event, not yet folded into ``base``
    base: dict = field(default_factory=_new_base)
    floor: int = 0          # every seq below this is folded into ``base``: a later one is stale
    last_rx: float = 0.0    # hub clock of the last accepted event
    last_t: float = 0.0     # newest event time
    stale: bool = False     # an open turn timed out
    fold: dict | None = None
    tools: dict = field(default_factory=dict)

    def ordered(self) -> list[dict]:
        return sorted(self.events.values(), key=lambda e: (e["seq"], e["id"]))

    def refold(self) -> None:
        evs = self.ordered()
        # Who the session is: the first event (by seq) that names an agent, the latest that names a display name. From the
        # sorted events, so the order they arrived in never decides it. The CLI the same way, as the first that names one.
        self.cli = self.base.get("cli") or next((e["cli"] for e in evs if e["cli"]), "")
        self.agent = (self.base.get("agent") or next((e["agent"] for e in evs if e["agent"]), "")
                      or (cli_slug(self.cli, "") if self.cli else push_id(DEFAULT_AGENT)))
        self.name = next((e["name"] for e in reversed(evs) if e["name"]), "") or self.base.get("name", "")
        tools: dict = {}
        f = _fold(self.base, self.sid, self.agent, evs, tools)
        if self.stale:
            for r in f["runs"].values():
                if r["status"] == "running":
                    r["status"], r["ended"] = "cancelled", max(r["last"], r["started"])
            f["perm"], f["cur"], f["children"] = None, "", {}
        while len(f["runs"]) > MAX_RUNS_PER_SESSION:
            oldest = next((k for k, r in f["runs"].items() if r["status"] != "running"), None)
            if oldest is None:
                break
            del f["runs"][oldest]
        self.fold, self.tools = f, tools

    def compact(self) -> None:
        """Too many events: fold the oldest half into ``base`` and drop them. Later events below the new floor are stale."""
        self.refold()   # who the session is, from every event it still holds
        evs = self.ordered()
        cut = evs[: len(evs) // 2]
        self.base = _fold(self.base, self.sid, self.agent, cut, None)
        self.base["agent"], self.base["name"], self.base["cli"] = self.agent, self.name, self.cli
        for e in cut:
            del self.events[e["id"]]
        self.floor = cut[-1]["seq"] + 1


class PushState:
    """The push events of one scope. Thread safe: the ingest route and the hub loop may run on different threads."""

    def __init__(self, clock: Callable[[], float] = time.time, reorder_s: float = REORDER_S,
                 max_sessions: int = MAX_SESSIONS, max_events_per_session: int = MAX_EVENTS_PER_SESSION):
        self.clock = clock
        self.reorder_s = reorder_s
        self.max_sessions = max_sessions
        self.max_events_per_session = max_events_per_session
        self._lock = threading.Lock()
        self.sessions: OrderedDict[str, PushSession] = OrderedDict()
        self._buffer: dict[str, tuple[float, dict]] = {}   # event id -> (received at, event)
        self.version = 0
        self.ever = False
        self.counts = {"accepted": 0, "duplicates": 0, "rejected": 0, "stale": 0}

    # ---------------------------------------------------------------- ingest

    def ingest(self, raw_events: list) -> dict:
        """Take one batch. Returns ``{accepted, duplicates, rejected}`` for this batch. Nothing is applied until ``release``."""
        now = self.clock()
        out = {"accepted": 0, "duplicates": 0, "rejected": 0}
        with self._lock:
            for raw in raw_events:
                ev = normalize(raw, now)
                if ev is None:
                    out["rejected"] += 1
                    continue
                s = self.sessions.get(ev["session"])
                if ev["id"] in self._buffer or (s is not None and (ev["id"] in s.events or ev["seq"] < s.floor)):
                    out["duplicates"] += 1   # a re-sent event (or one already folded away) counts once
                    continue
                self._buffer[ev["id"]] = (now, ev)
                out["accepted"] += 1
            for k, v in out.items():
                self.counts[k] += v
        return out

    def pending(self) -> int:
        return len(self._buffer)

    def next_due(self) -> float | None:
        """Seconds until the oldest held event may be applied (None: nothing held)."""
        with self._lock:
            if not self._buffer:
                return None
            oldest = min(rx for rx, _ in self._buffer.values())
        return max(0.0, oldest + self.reorder_s - self.clock())

    def release(self) -> bool:
        """Apply every event held at least ``reorder_s``, time out stale turns, forget old sessions. True when anything changed."""
        now = self.clock()
        changed = False
        with self._lock:
            due = [ev for rx, ev in self._buffer.values() if now - rx >= self.reorder_s]
            touched: set[str] = set()
            for ev in sorted(due, key=lambda e: (e["session"], e["seq"], e["id"])):
                del self._buffer[ev["id"]]
                s = self.sessions.get(ev["session"])
                if s is None:
                    s = self.sessions[ev["session"]] = PushSession(ev["session"], push_id(DEFAULT_AGENT))
                if ev["seq"] < s.floor or ev["id"] in s.events:
                    self.counts["stale"] += 1
                    continue
                s.events[ev["id"]] = ev
                s.last_rx = now
                s.last_t = max(s.last_t, ev["t"])
                s.stale = False
                self.sessions.move_to_end(s.sid)
                touched.add(s.sid)
                if len(s.events) > self.max_events_per_session:
                    s.compact()
            for sid in touched:
                self.sessions[sid].refold()
            changed = bool(touched)
            for s in list(self.sessions.values()):
                waiting = self._waiting(s)
                if now - s.last_rx >= (WAIT_TTL_S if waiting else SESSION_TTL_S):
                    self._drop(s)
                    changed = True
                elif not waiting and not s.stale and now - s.last_rx >= TURN_STALE_S and self._open(s):
                    s.stale = True
                    s.refold()
                    changed = True
            while len(self.sessions) > self.max_sessions:
                victim = next((s for s in self.sessions.values() if not self._open(s) and not self._waiting(s)), None)
                self._drop(victim or next(iter(self.sessions.values())))
                changed = True
            if changed:
                self.ever = True
                self.version += 1
        return changed

    @staticmethod
    def _open(s: PushSession) -> bool:
        return s.fold is not None and any(r["status"] == "running" for r in s.fold["runs"].values())

    @staticmethod
    def _waiting(s: PushSession) -> bool:
        """The session waits on its human: no turn timeout, and it is kept ``WAIT_TTL_S``."""
        return s.fold is not None and s.fold.get("wait") is not None

    def _drop(self, s: PushSession) -> None:
        self.sessions.pop(s.sid, None)   # its runs leave the view: the PushSource closes the open ones

    def clear(self) -> None:
        """Forget every session of this scope (the user cleared the office)."""
        with self._lock:
            for s in list(self.sessions.values()):
                self._drop(s)
            self._buffer.clear()
            self.version += 1

    # ---------------------------------------------------------------- what the reducer is fed

    def view(self) -> dict:
        """``{agents, runs, tools, questions, closed}`` in the reducer's shapes, from every session's fold. ``closed``: question
        id -> "answered" or "dismissed", for the waits that closed."""
        with self._lock:
            agents: dict[str, str] = {}
            clis: dict[str, str] = {}   # slug -> the CLI it runs in, for a CLI other than Claude
            runs: list[dict] = []
            tools: dict[str, list[dict]] = {}
            questions: list[dict] = []
            closed: dict[str, str] = {}
            for s in self.sessions.values():   # every session in the map was folded when its first event was applied
                agents.setdefault(s.agent, s.name or _bare_name(s.agent, s.cli))
                for r in s.fold["runs"].values():
                    agents.setdefault(r["agent"], _bare_name(r["agent"], s.cli))
                    if s.cli:
                        clis.setdefault(r["agent"], s.cli)
                    runs.append(_run_row(r))
                if s.cli:
                    clis.setdefault(s.agent, s.cli)
                for rid, evs in s.tools.items():
                    tools[rid] = list(evs)
                for p in (s.fold["perm"], s.fold.get("wait")):
                    if p is not None:
                        questions.append({"id": p["id"], "agent": s.agent, "session_id": s.sid, "run_id": p["run"],
                                          "workspace": "", "kind": "ask", "stalled": False, "status": "pending",
                                          "created_at": _iso(p["t"])})
                closed.update(s.fold.get("closed") or {})
            roster = [{"slug": slug, "name": sanitize.name(name) or slug, "group": "", "color": "",
                       **({"cli": clis[slug]} if slug in clis else {})}
                      for slug, name in sorted(agents.items())]
            return {"agents": roster, "runs": runs, "tools": tools, "questions": questions, "closed": closed}


def _run_row(r: dict) -> dict:
    """A run in the shape ``sanitize.run`` gives the reducer (built through it, so the two can never drift)."""
    return sanitize.run({
        "id": r["id"], "source_slug": r["agent"], "kind": "agent", "status": r["status"], "category": "work",
        "initiator_kind": r["initiator"], "parent_run_id": r["parent"] or None, "session_id": r["session"],
        "started_at": _iso(r["started"]), "ended_at": _iso(r["ended"]) if r["ended"] is not None else None,
    })


class PushRegistry:
    """Process-level push state, one ``PushState`` per scope key. Never tied to a hub: a hub (or a hosted registry entry)
    that is dropped and built again finds the same state. Bounded: the least recently used scope beyond ``max_scopes`` goes."""

    def __init__(self, clock: Callable[[], float] = time.time, max_scopes: int = 1024, **state_kw: Any):
        self.clock = clock
        self.max_scopes = max_scopes
        self._kw = state_kw
        self._states: OrderedDict[Any, PushState] = OrderedDict()
        self._lock = threading.Lock()

    def state_for(self, key: Any) -> PushState:
        with self._lock:
            st = self._states.get(key)
            if st is None:
                st = self._states[key] = PushState(clock=self.clock, **self._kw)
                while len(self._states) > self.max_scopes:
                    self._states.popitem(last=False)
            self._states.move_to_end(key)
            return st

    def get(self, key: Any) -> PushState | None:
        with self._lock:
            return self._states.get(key)

    def __len__(self) -> int:
        return len(self._states)


class PushSource:
    """A hub ``Source`` over one ``PushState``. Needs no viewer: pushed events keep the office current while nobody watches,
    and they are there when somebody connects."""

    name = "push"
    needs_viewer = False

    def __init__(self, store: PushState):
        self.store = store
        self.state = ""
        self._fed = -1
        self._tool_hw: dict[str, int] = {}   # run id -> seq of the newest tool event fed
        self._open: dict[str, dict] = {}     # run id -> the row last fed while it was running
        self._seen: set[str] = set()         # run ids of the last view fed
        self._qids: set[str] = set()         # question ids of the last view fed

    def configured(self) -> bool:
        return True

    def reset(self) -> None:
        """The hub flushed its reducer: everything is fed again on the next tick (the push state itself belongs to the scope)."""
        self._fed = -1
        self._tool_hw.clear()
        self._open.clear()
        self._seen = set()
        self._qids = set()

    def tail_counts(self) -> tuple[int, int]:
        """Every open push run reports its tools: all tailed, none untailed."""
        n = 0
        for s in list(self.store.sessions.values()):
            if s.fold is not None:
                n += sum(1 for r in s.fold["runs"].values() if r["status"] == "running")
        return n, 0

    async def feed(self, port: ReducerPort, now: float) -> bool:
        self.store.release()
        if not self.store.ever:
            self.state = "idle"     # nothing pushed yet: leave the tower to the other sources
            return False
        self.state = ""
        if self.store.version == self._fed:
            return True             # nothing new, but the loop tail still runs (idle sessions go home, lingering ends clear)
        view = self.store.view()
        rows = view["runs"]
        ids = {r["id"] for r in rows}
        # A run fed open that is no longer in the view: its session was dropped, or a late event moved the start of its turn
        # (the provisional run of a mid-turn start). It is closed, never left working.
        for rid in [k for k in self._open if k not in ids]:
            gone = self._open.pop(rid)
            rows.append({**gone, "status": "cancelled", "ended_at": gone["started_at"]})
        # Tool events go to a run that is open, or that this source sees for the first time (a subagent that started and
        # finished inside one batch): that one is fed open first, then its tools, then its end. A run already fed finished
        # gets none: the reducer would paint it working again.
        tools: dict[str, list[dict]] = {}
        for rid, evs in view["tools"].items():
            if rid not in self._open and rid in self._seen:
                continue
            fresh = [e for e in evs if e["seq"] > self._tool_hw.get(rid, -1)]
            if fresh:
                tools[rid] = fresh
        pre = [{**r, "status": "running", "ended_at": ""} for r in rows
               if r["id"] in tools and r["id"] not in self._open]
        port.set_roster(view["agents"], [], [])
        if pre:
            port.reducer.apply_runs(pre)
        for rid, fresh in tools.items():
            self._tool_hw[rid] = fresh[-1]["seq"]
            port.reducer.apply_run_events(rid, [_tool_event(e) for e in fresh])
        port.reducer.apply_runs(rows)
        for r in rows:
            if r["id"] in ids and r["status"] == "running":
                self._open[r["id"]] = r
            else:
                self._open.pop(r["id"], None)
        self._seen = ids
        for rid in [r for r in self._tool_hw if r not in ids]:
            del self._tool_hw[rid]
        # A question that left is named: answered, else dismissed (Esc, "No", a dropped session). Another source's capped
        # list makes the merge incomplete, and the reducer would read an unnamed row as displaced, not closed.
        qids = {q["id"] for q in view["questions"]}
        gone = self._qids - qids
        answered = frozenset(q for q in gone if view["closed"].get(q) == "answered")
        port.apply_questions(view["questions"], True, dismissed=frozenset(gone - answered), answered=answered)
        self._qids = qids
        self._fed = self.store.version
        return True


def _tool_event(e: dict) -> dict:
    """A push tool event in the shape ``sanitize.run_event`` gives the reducer."""
    if e["kind"] == "tool_start":
        return {"id": e["id"], "ts": _iso(e["t"]), "kind": "tool_call", "tool": e["tool"], "tool_use_id": e["tool_use"]}
    return {"id": e["id"], "ts": _iso(e["t"]), "kind": "tool_result", "is_error": e["kind"] == "tool_fail",
            "tool_use_id": e["tool_use"]}
