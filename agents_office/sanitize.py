"""The one allowlist every upstream field passes through. Default deny.

Agents Platform responses carry a lot this app must never hold, let alone
send to a browser: run ``input`` / ``output`` / ``error`` text, the agent's
``system_prompt`` (``GET /api/runs`` returns it even with ``summary=true``),
tool-call arguments, tool-result content, human question text, its answer
and the live bearer ``token`` the human-questions list returns per row,
wakeup ``prompt_preview`` / ``destination`` / ``reason``, and agent
``mcp_config`` / ``params`` / ``permissions``.

So every ``ap_client`` fetch is reduced HERE, at the boundary, before
anything reaches hub state: each function below builds a fresh dict naming
the fields it keeps, and nothing is copied wholesale. A field the platform
adds tomorrow is dropped by construction.

Identifiers and slugs are additionally charset/length-limited, so a slug
field can never smuggle free text either. All on-screen prose comes from the
fixed phrase table in ``hub.py``, never from upstream text.
"""

from __future__ import annotations

import re
from typing import Any

_ID_RE = re.compile(r"[^A-Za-z0-9_.:-]")
_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_ICON_RE = re.compile(r"[^A-Za-z0-9_-]")

RUN_STATUSES = frozenset({"pending", "queued", "running", "success", "error", "cancelled"})
RUN_KINDS = frozenset({"agent", "workflow"})
FAILURE_CLASSES = frozenset({"producer_died", "runner_unreachable", "server_restart"})
# Auto-retry (errored-agents 5/7): who started a retry run, and the claim state of an errored run. Enums only, no reason text.
RETRY_ORIGINS = frozenset({"runs_ui", "office", "auto"})
AUTO_RETRY_STATES = frozenset({"pending", "fired", "skipped", "cancelled"})
DISPATCH_QUEUE_STATES = frozenset({"pending", "delivered", "dead"})
INITIATOR_KINDS = frozenset(
    {
        "agent_run",
        "wakeup",
        "telegram",
        "workflow_run",
        "auto_compact",
        "plan_cadence",
        "human",
        "api",
        "schedule",
        "kanban",
        "github",
        "callback",
        "chat",
        "mcp",
        "telegram_system",
        "pending_compact",
    }
)
WAKEUP_KINDS = frozenset({"callback", "armed_callback", "supervision", "scheduled", "wakeup"})


def ident(value: Any, max_len: int = 64) -> str:
    """A slug / id: printable identifier charset only, bounded length."""
    if not isinstance(value, str):
        return ""
    return _ID_RE.sub("", value.strip())[:max_len]


def name(value: Any, max_len: int = 48) -> str:
    """A display name (agent / group / workflow name). Letters, digits, spaces
    and light punctuation only; no markup, no control characters."""
    if not isinstance(value, str):
        return ""
    cleaned = re.sub(r"[^\w .,()&/+-]", "", value, flags=re.UNICODE)
    return re.sub(r"\s+", " ", cleaned).strip()[:max_len]


def color(value: Any) -> str:
    return value if isinstance(value, str) and _HEX_RE.match(value) else ""


def icon(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return _ICON_RE.sub("", value)[:32]


def timestamp(value: Any) -> str:
    """ISO-8601 timestamps only (``2026-12-07T00:11:41.856105+00:00``)."""
    if not isinstance(value, str):
        return ""
    return value if re.fullmatch(r"[0-9T:.+\-Z]{10,40}", value) else ""


def utc_timestamp(value: Any) -> str:
    """Like ``timestamp``, but a time with no zone is UTC and says so. The dispatch queue is read from naive ``utcnow()`` columns,
    so its times arrive as ``2026-12-16T16:20:00.123456``; a browser would read that as local time and show the wrong hh:mm."""
    t = timestamp(value)
    if t and "T" in t and not re.search(r"(Z|[+\-]\d\d:?\d\d)$", t):
        t += "+00:00"
    return t


def small_count(value: Any, cap: int = 9999) -> int:
    """A non-negative counter (an attempt count), never a bool, a string or a float."""
    return min(value, cap) if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def enum(value: Any, allowed: frozenset[str], default: str = "") -> str:
    return value if isinstance(value, str) and value in allowed else default


def tool_name(value: Any) -> str:
    """A tool name, shortened for display.

    ``mcp__aw-gateway__aw__kb__search_knowledge_base`` -> ``kb__search_knowledge_base``, and the dotted spelling the platform also
    records, ``aw-gateway.aw__kb__search_knowledge_base``, gives the same name (one tool, two spellings).
    Only the name: never the arguments the call carried."""
    raw = ident(value, max_len=200)
    if raw.startswith("mcp__"):
        parts = raw.split("__")
        # mcp__<server>__<tool...>; the gateway server prefixes again with aw__
        rest = parts[2:]
        if rest and rest[0] == "aw":
            rest = rest[1:]
        raw = "__".join(rest) or raw
    elif "." in raw:
        # <server>.<tool...>; the gateway prefixes again with aw__
        head, _, tail = raw.partition(".")
        if head and tail:
            raw = tail[len("aw__"):] if tail.startswith("aw__") and len(tail) > len("aw__") else tail
    return raw[:64]


# ---------------------------------------------------------------- records


def agent(raw: dict) -> dict | None:
    slug = ident(raw.get("slug"))
    if not slug or raw.get("deleted_at"):
        return None
    return {
        "slug": slug,
        "name": name(raw.get("name")) or slug,
        "group": ident(raw.get("group_slug")),
        "color": color(raw.get("color")),
        "icon": icon(raw.get("icon")),
        "model": ident(raw.get("model_slug")),
    }


def group(raw: dict) -> dict | None:
    slug = ident(raw.get("slug"))
    if not slug or raw.get("deleted_at"):
        return None
    return {"slug": slug, "name": name(raw.get("name")) or slug}


def workflow(raw: dict) -> dict | None:
    slug = ident(raw.get("slug"))
    if not slug or raw.get("deleted_at"):
        return None
    return {"slug": slug, "name": name(raw.get("name")) or slug}


def run(raw: dict) -> dict | None:
    """Internal run record. ``session_id``, ``parent_run_id`` and ``workspace`` stay inside
    the hub (lineage, question/wakeup linkage, placement rules); the SSE writer never emits
    them."""
    rid = ident(raw.get("id"))
    if not rid:
        return None
    return {
        "id": rid,
        "agent": ident(raw.get("source_slug")),
        "kind": enum(raw.get("kind"), RUN_KINDS, "agent"),
        "status": enum(raw.get("status"), RUN_STATUSES, "pending"),
        "category": "monitor" if raw.get("category") == "monitor" else "work",
        "initiator_kind": enum(raw.get("initiator_kind"), INITIATOR_KINDS, "other"),
        "parent_run_id": ident(raw.get("parent_run_id")),
        "session_id": ident(raw.get("session_id")),
        "workspace": ident(raw.get("workspace")),
        "target": ident(raw.get("target_slug")),
        "started_at": timestamp(raw.get("started_at")),
        "ended_at": timestamp(raw.get("ended_at")),
        "dismissed": raw.get("dismissed") is True,
        "failure_class": enum(raw.get("failure_class"), FAILURE_CLASSES, ""),
        "retry_origin": enum(raw.get("retry_origin"), RETRY_ORIGINS, ""),
        "auto_retry_state": enum(raw.get("auto_retry_state"), AUTO_RETRY_STATES, ""),
        # When the platform exposes it (RunOut does not yet); only meaningful with a pending claim.
        "auto_retry_fire_at": timestamp(raw.get("auto_retry_fire_at")),
        # Same-run runner recovery (R1 / R1a): the run stays ``running`` while the platform re-posts it to the runner.
        "dispatch_recovering_since": utc_timestamp(raw.get("dispatch_recovering_since")),
        "dispatch_attempts": small_count(raw.get("dispatch_attempts")),
        "dispatch_queue": dispatch_queue(raw.get("dispatch_queue")),
    }


def dispatch_queue(raw: Any) -> dict | None:
    """The durable queue row of a run (list reads only): its state, attempt count and the two times. The row's error text,
    failure class, probe, runner and ids are dropped here."""
    if not isinstance(raw, dict):
        return None
    return {
        "state": enum(raw.get("state"), DISPATCH_QUEUE_STATES, ""),
        "attempts": small_count(raw.get("attempts")),
        "next_attempt_at": utc_timestamp(raw.get("next_attempt_at")),
        "expires_at": utc_timestamp(raw.get("expires_at")),
    }


def run_event(raw: dict) -> dict | None:
    """A run event, reduced to what the office draws: which tool, and whether
    a result was an error. ``tool_call.input`` and ``tool_result.content`` are
    dropped here and never read anywhere else."""
    eid = ident(raw.get("id"))
    kind = raw.get("kind")
    if not eid or kind not in ("tool_call", "tool_result"):
        return None
    payload = raw.get("payload") if isinstance(raw.get("payload"), dict) else {}
    out = {"id": eid, "ts": timestamp(raw.get("ts")), "kind": kind}
    if kind == "tool_call":
        out["tool"] = tool_name(payload.get("name"))
        out["tool_use_id"] = ident(payload.get("id"), max_len=128)
    else:
        out["is_error"] = bool(payload.get("is_error"))
        out["tool_use_id"] = ident(payload.get("tool_use_id"), max_len=128)
    return out


STALLED_PREFIX = "\U0001F198 Agents Flow escalation"


def human_question(raw: dict) -> dict | None:
    """Who is waiting and since when, plus the run and execution workspace the
    question is bound to (ids only). The question, the answer and the per-row
    bearer token never leave this function."""
    qid = ident(raw.get("id"))
    if not qid:
        return None
    is_card = raw.get("kind") in ("card_need_human", "card")
    # The Agents Flow safety net writes its own card comment; only that prefix marks a stalled flow.
    # Any other card row is a real question asked by a person or agent and stays answerable.
    stalled = is_card and isinstance(raw.get("question"), str) and raw["question"].startswith(STALLED_PREFIX)
    return {
        "id": qid,
        "agent": ident(raw.get("agent_slug")),
        "session_id": ident(raw.get("session_id")),
        "run_id": ident(raw.get("run_id")),
        "workspace": ident(raw.get("workspace_slug")),
        "kind": "card" if is_card else "ask",
        "stalled": bool(stalled),
        "status": "pending" if raw.get("status") == "pending" else "closed",
        "created_at": timestamp(raw.get("created_at")),
    }


def wakeup(raw: dict) -> dict | None:
    """An armed wakeup / callback / supervision: its kind and the agent that
    armed it (``origin.agent_slug``). Prompt, destination and reason are
    dropped."""
    wid = ident(raw.get("id"))
    if not wid:
        return None
    origin = raw.get("origin") if isinstance(raw.get("origin"), dict) else {}
    return {
        "id": wid,
        "kind": enum(raw.get("kind"), WAKEUP_KINDS, "wakeup"),
        "agent": ident(origin.get("agent_slug")),
    }
