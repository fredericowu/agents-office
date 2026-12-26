"""STRESS source: N fictional agents in M fictional groups, driven through the
SAME pipeline as live data.

It fabricates rows shaped like the Agents Platform's own responses (agents,
groups, runs, tool events, questions, wakeups), passes every one of them
through ``sanitize`` and feeds the result to a private ``Reducer``. So a
1,000+ agent session exercises the real sanitizer, reducer and
snapshot/delta contract end to end, not a client-only crowd.

It never reads hub state, never holds a credential and never talks to the
platform: every name in it is invented. One instance per connection.
"""

from __future__ import annotations

import asyncio
import math
import random
import time
import uuid
from datetime import datetime, timezone
from typing import AsyncIterator

from . import sanitize
from .reducer import ACTIVE, Reducer

MAX_AGENTS = 5000
GROUP_NAMES = [
    "Night Shift", "Harbor Crew", "Neon Desk", "Palm Court", "Signal Room", "Tide Team",
    "Flamingo Ops", "Coral Lab", "Sunset Crew", "Boardwalk", "Lighthouse", "Breakers",
    "Marina", "Causeway", "Dune Squad", "Lagoon",
]
COLORS = ["#ff4fa3", "#ff9f1c", "#22d3ee", "#7cff6b", "#b48bff", "#ffe14d", "#ff6b6b", "#2ee6d6"]
TOOLS = ["Read", "Edit", "Bash", "Grep", "search_docs", "run_tests", "open_pr", "build_image"]
TARGETS = ["release-train", "docs-refresh", "ops-sweep", "billing-fix", "ui-polish", "data-sync"]


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()


class StressSource:
    def __init__(self, n: int, seed: int = 7, tick_s: float = 0.5, clock=time.time):
        self.n = max(0, min(MAX_AGENTS, int(n)))
        self.rng = random.Random(seed)
        self.tick_s = tick_s
        self.clock = clock
        self.reducer = Reducer(now=clock)
        self.reducer.salt = "stress"
        m = max(3, min(len(GROUP_NAMES), self.n // 70 + 3))
        self.groups = [{"slug": f"squad-{k + 1:02d}", "name": GROUP_NAMES[k]} for k in range(m)]
        self.agents = [
            {
                "slug": f"unit-{k + 1:04d}",
                "name": f"Unit {k + 1:04d}",
                "group_slug": self.groups[self.rng.randrange(m)]["slug"] if self.rng.random() > 0.08
                else None,
                "color": COLORS[k % len(COLORS)],
                "icon": "bot",
                # fields the sanitizer must drop, kept here so stress proves it does
                "system_prompt": "fictional prompt",
                "mcp_config": {"x": 1},
            }
            for k in range(self.n)
        ]
        self.runs: dict[str, dict] = {}
        self.questions: list[dict] = []
        self.wakeups: list[dict] = []

    # ---- fabricated upstream rows ----------------------------------------

    def _new_run(self, agent: str, parent: str | None = None, status: str = "running") -> dict:
        rid = uuid.UUID(int=self.rng.getrandbits(128)).hex
        kinds = ["telegram", "wakeup", "agent_run", "workflow_run", "plan_cadence"]
        row = {
            "id": rid,
            "source_slug": agent,
            "kind": "agent",
            "status": status,
            "category": "work",
            "initiator_kind": "agent_run" if parent else self.rng.choice(kinds),
            "parent_run_id": parent,
            # a small stable set of sessions per fictional agent, so the crowd
            # holds several sessions of one agent at once and they get reused
            "session_id": f"stress-{agent}-{self.rng.randrange(3)}",
            "target_slug": self.rng.choice(TARGETS),
            "started_at": _iso(self.clock()),
            "ended_at": None,
            "input": "fictional input",
            "system_prompt": "fictional prompt",
        }
        self.runs[rid] = row
        return row

    def _step(self) -> tuple[list[dict], dict[str, list[dict]]]:
        rng, r = self.rng, self.reducer
        changed: list[dict] = []
        events: dict[str, list[dict]] = {}
        if not self.n:
            return changed, events
        active = [x for x in self.runs.values() if x["status"] in ACTIVE]
        starts = min(12, max(1, self.n // 400 + (1 if rng.random() < 0.6 else 0)))
        for _ in range(starts):
            agent = self.agents[rng.randrange(self.n)]["slug"]
            parent = rng.choice(active)["id"] if active and rng.random() < 0.35 else None
            changed.append(self._new_run(agent, parent))
        for run in active:
            roll = rng.random()
            if roll < 0.06:
                run["status"] = rng.choices(["success", "error", "cancelled"], [0.82, 0.08, 0.1])[0]
                run["ended_at"] = _iso(self.clock())
                changed.append(run)
            elif roll < 0.3:
                use = uuid.UUID(int=rng.getrandbits(128)).hex
                ts = _iso(self.clock())
                events[run["id"]] = [
                    {"id": use + "a", "ts": ts, "kind": "tool_call",
                     "payload": {"id": use, "name": rng.choice(TOOLS), "input": {"secret": "x"}}},
                    {"id": use + "b", "ts": ts, "kind": "tool_result",
                     "payload": {"tool_use_id": use, "is_error": rng.random() < 0.05,
                                 "content": "fictional output"}},
                ][: 1 if rng.random() < 0.5 else 2]
        if rng.random() < 0.05:
            busy = [x for x in active if x["status"] in ACTIVE]
            run = rng.choice(busy) if busy else None
            a = run["source_slug"] if run else self.agents[rng.randrange(self.n)]["slug"]
            self.questions.append({"id": uuid.uuid4().hex, "agent_slug": a,
                                   "session_id": run["session_id"] if run else "",
                                   "run_id": run["id"] if run else "",
                                   "kind": "card_need_human" if rng.random() < 0.2 else "ask_human",
                                   "status": "pending", "created_at": _iso(self.clock() - (rng.choice((0, 0, 0, 30 * 3600)))),
                                   "question": "fictional", "token": "fictional"})
        if self.questions and rng.random() < 0.04:
            self.questions.pop(0)
        if rng.random() < 0.03:
            a = self.agents[rng.randrange(self.n)]["slug"]
            self.wakeups.append({"id": uuid.uuid4().hex, "kind": rng.choice(["callback", "supervision"]),
                                 "origin": {"agent_slug": a}, "prompt_preview": "fictional"})
        if len(self.wakeups) > 20:
            self.wakeups.pop(0)
        return changed, events

    def _feed(self, changed: list[dict], events: dict[str, list[dict]]) -> None:
        r = self.reducer
        r.apply_runs([x for x in (sanitize.run(c) for c in changed) if x])
        for rid, evs in events.items():
            r.apply_run_events(rid, [x for x in (sanitize.run_event(e) for e in evs) if x])
        r.apply_questions([x for x in (sanitize.human_question(q) for q in self.questions) if x])
        r.apply_wakeups([x for x in (sanitize.wakeup(w) for w in self.wakeups) if x])
        # forget long-finished fabricated runs so a long session stays bounded
        if len(self.runs) > 4 * max(50, self.n):
            for rid in [k for k, v in self.runs.items() if v["status"] not in ACTIVE][: self.n]:
                self.runs.pop(rid, None)

    def prime(self) -> dict:
        r = self.reducer
        r.set_roster(
            [x for x in (sanitize.agent(a) for a in self.agents) if x],
            [x for x in (sanitize.group(g) for g in self.groups) if x],
            [],
        )
        initial = [self._new_run(a["slug"]) for a in self.agents if self.rng.random() < 0.15]
        self._feed(initial, {})
        r.prime()
        r.drain()
        snap = r.snapshot()
        snap["source"] = "stress"
        return snap

    def step(self) -> list[tuple[str, dict]]:
        changed, events = self._step()
        self._feed(changed, events)
        self.reducer.sweep()
        frames: list[tuple[str, dict]] = [("delta", ev) for ev in self.reducer.drain()]
        frames.append(("stats", self.reducer.stats()))
        return frames

    async def frames(self) -> AsyncIterator[tuple[str, dict]]:
        yield "status", {"upstream": "ok", "since": _iso(self.clock()), "last_ok": "",
                         "tailed": 0, "untailed": 0}
        yield "snapshot", self.prime()
        while True:
            await asyncio.sleep(self.tick_s)
            for frame in self.step():
                yield frame


class PlayCrowd:
    """Fictional PLAYERS for the play-channel load harness (``loadtest.py``): the same invented-names rule as ``StressSource``, but each one
    walks a seeded random path inside one building and hands out ready-to-send ``pose`` messages. It never holds a credential and never
    talks to anything: the harness feeds the messages straight into a ``PlayRoom``."""

    def __init__(self, n: int, *, building: str, floors: int, half_x: float, half_z: float, seed: int = 11):
        self.n = max(0, int(n))
        self.building, self.floors = building, max(1, int(floors))
        self.rng = random.Random(seed)
        self.hx, self.hz = max(1.0, half_x * 0.8), max(1.0, half_z * 0.8)
        self.pos = [[self.rng.uniform(-self.hx, self.hx), 3.0, self.rng.uniform(-self.hz, self.hz), self.rng.uniform(0, 6.28)]
                    for _ in range(self.n)]
        self.seq = [0] * self.n

    @staticmethod
    def name(k: int) -> str:
        return f"Guest {k + 1:04d}"

    def pose(self, k: int, step_s: float = 0.1, moving: bool = True) -> str:
        """The next pose message of player ``k``: a walk of about 5 units per second (well under the speed check), or standing still."""
        p = self.pos[k]
        if moving:
            p[3] += self.rng.uniform(-0.4, 0.4)
            p[0] = max(-self.hx, min(self.hx, p[0] + 5.0 * step_s * math.cos(p[3])))
            p[2] = max(-self.hz, min(self.hz, p[2] + 5.0 * step_s * math.sin(p[3])))
        self.seq[k] += 1
        return ('{"t":"pose","seq":%d,"building":"%s","floor":%d,"x":%.3f,"y":%.3f,"z":%.3f,"heading":%.4f,"mode":"character","anim":%s}'
                % (self.seq[k], self.building, k % self.floors, p[0], p[1], p[2], p[3] % 6.2831, "true" if moving else "false"))
