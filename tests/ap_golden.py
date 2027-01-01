"""The scripted Agents Platform and the recorder behind ``test_ap_source_golden.py``.

``run(make_hub)`` drives a hub through a fixed script of ticks against a fake platform (``httpx.MockTransport``) and returns
what happened, in order: every request the hub made (method, path, params, and which tenant's credential it carried, never the
token), every reducer call with its arguments, every event the reducer emitted, the upstream state, the tenant and a compact
snapshot after each tick. ``make_hub(credentials, http_factory, clock, extra_sources)`` builds the hub under test, so the same
script runs against any implementation of the platform poll. The clock is fixed, so the record is the same on every run.

Every row carries a canary in each field the office must drop; the test checks none reaches the record.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import parse_qsl

import httpx

from agents_office import placement, sanitize, static

T0 = 1_800_000_000.0
CANARY = "CANARY-DO-NOT-LEAK"
TOKENS = {"tok-A": "A", "tok-B": "B"}   # bearer -> tenant, resolved "server side" like the real platform
RECORDED = ("reset", "set_roster", "apply_runs", "forget_run", "add_lineage", "apply_questions", "apply_wakeups",
            "apply_run_events")


def iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def agent(slug: str, group: str = "devteam") -> dict:
    return {"slug": slug, "name": slug.title(), "group_slug": group, "color": "#58a6ff", "icon": "bot", "model_slug": "m1",
            "system_prompt": CANARY, "mcp_config": {"k": CANARY}, "deleted_at": None}


def run(rid: str, who: str, status: str = "running", started: float = T0 - 30, ended: float | None = None,
        parent: str | None = None, kind: str = "agent", session: str | None = None) -> dict:
    return {"id": rid, "source_slug": who, "kind": kind, "status": status, "category": "work", "initiator_kind": "agent",
            "parent_run_id": parent, "session_id": session if session is not None else "sess-" + rid,
            "workspace": "ws1", "target_slug": "card-x", "started_at": iso(started),
            "ended_at": iso(ended) if ended is not None else None, "input": CANARY, "output": CANARY, "error": CANARY}


def tool_call(eid: str, ts: float, name: str, use: str) -> dict:
    return {"id": eid, "ts": iso(ts), "kind": "tool_call", "payload": {"name": name, "id": use, "input": {"q": CANARY}}}


def tool_result(eid: str, ts: float, use: str, error: bool = False) -> dict:
    return {"id": eid, "ts": iso(ts), "kind": "tool_result",
            "payload": {"tool_use_id": use, "is_error": error, "content": CANARY}}


def question(qid: str, who: str, rid: str, created: float) -> dict:
    return {"id": qid, "agent_slug": who, "session_id": "sess-" + rid, "run_id": rid, "workspace_slug": "ws1", "kind": "ask",
            "status": "pending", "created_at": iso(created), "question": CANARY, "token": CANARY}


def wakeup(wid: str, who: str, kind: str = "wakeup") -> dict:
    return {"id": wid, "kind": kind, "origin": {"agent_slug": who}, "prompt": CANARY, "destination": CANARY}


def lineage_world() -> dict:
    """The bundled seed plus one rule on the workflow above a run, so ``missing_ancestors`` has something to ask for."""
    doc = json.loads((static.bundled_dir() / "world_and_rules.json").read_text(encoding="utf-8"))
    rule = {"id": "ship-lab", "name": "Ship runs in the lab", "enabled": True, "match": {"workflow": {"glob": "ship"}},
            "place": {"building": "main", "floor": "c"}}
    return {**doc, "rules": [rule, *doc["rules"]]}


class Platform:
    """Answers like the Agents Platform REST API for the tenant of the bearer it is sent. ``tenants[t]`` is mutated by the script
    between ticks; ``fail`` makes the next requests whose path starts with a prefix answer a status (or not connect at all)."""

    def __init__(self) -> None:
        self.tenants: dict[str, dict] = {}
        self.fail: dict[str, int | str] = {}
        self.log: list[list] = []

    def world(self, tenant: str) -> dict:
        return self.tenants.setdefault(tenant, {"agents": [], "groups": [], "workflows": [], "recent": [], "running": [],
                                                "rows": {}, "questions": [], "wakeups": [], "events": {}})

    def _answer(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        params = dict(parse_qsl(req.url.query.decode()))
        bearer = req.headers.get("authorization", "").removeprefix("Bearer ")
        tenant = TOKENS.get(bearer)
        self.log.append([req.method, path, sorted(params.items()), tenant or "?"])
        for prefix, how in self.fail.items():
            if path.startswith(prefix):
                if how == "connect":
                    raise httpx.ConnectError("scripted outage", request=req)
                return httpx.Response(int(how), json={"detail": CANARY})
        if tenant is None:
            return httpx.Response(401, json={"detail": "no"})
        w = self.world(tenant)
        if path == "/api/me":
            return httpx.Response(200, json={"tenant_id": tenant, "email": CANARY})
        if path == "/api/agents":
            return httpx.Response(200, json=w["agents"])
        if path == "/api/agent-groups":
            return httpx.Response(200, json=w["groups"])
        if path == "/api/workflows":
            return httpx.Response(200, json=w["workflows"])
        if path == "/api/runs":
            rows = w["running"] if params.get("status") == "running" else w["recent"]
            return httpx.Response(200, json=rows[: int(params["limit"])])
        if path == "/api/human-questions":
            return httpx.Response(200, json=w["questions"][: int(params["limit"])])
        if path == "/api/wakeups/scheduled":
            return httpx.Response(200, json={"wakeups": w["wakeups"]})
        if path.startswith("/api/runs/") and path.endswith("/events"):
            rid = path.split("/")[3]
            cur = (params.get("after_ts", ""), params.get("after_id", ""))
            evs = [e for e in w["events"].get(rid, []) if (sanitize.timestamp(e["ts"]), e["id"]) > cur]
            return httpx.Response(200, json=evs[: int(params["limit"])])
        if path.startswith("/api/runs/"):
            row = w["rows"].get(path.split("/")[3])
            return httpx.Response(200, json=row) if row else httpx.Response(404, json={"detail": "not found"})
        return httpx.Response(404, json={"detail": "not found"})

    def factory(self) -> Callable[[], httpx.AsyncClient]:
        return lambda: httpx.AsyncClient(transport=httpx.MockTransport(self._answer))


def _plain(x: Any) -> Any:
    return json.loads(json.dumps(x, default=lambda o: sorted(o) if isinstance(o, (set, frozenset)) else repr(o)))


def _compact(snap: dict) -> dict:
    return {"agents": [a["slug"] for a in snap["agents"]], "occupants": snap["occupants"], "stats": snap["stats"],
            "queue": snap["queue"]}


class FakePush:
    """A second source minting ``cc:`` ids, as a push source does: its runs share the hub but are never the platform's."""

    name = "push"
    needs_viewer = False

    def __init__(self) -> None:
        self.state = ""

    async def feed(self, port, now) -> bool:
        port.set_roster([{"slug": "cc:alpha", "name": "alpha", "group": "", "color": ""}], [], [])
        port.reducer.apply_runs([sanitize.run(run("cc:run-1", "cc:alpha", session="cc:s1"))])
        port.apply_questions([], True)
        return True

    def reset(self) -> None:
        pass

    def tail_counts(self) -> tuple[int, int]:
        return 0, 0


def _script(p: Platform, creds: list) -> list[tuple[float, str, Callable[[], None]]]:
    """(seconds after T0, label, change made before that tick)."""
    a = p.world("A")

    def first():
        creds[:] = ["http://ap", "tok-A"]
        a["agents"] = [agent("coder"), agent("reviewer"), agent("gone") | {"deleted_at": iso(T0)}]
        a["groups"] = [{"slug": "devteam", "name": "Dev Team", "secret": CANARY}]
        a["workflows"] = [{"slug": "ship", "name": "Ship", "steps": CANARY}]
        a["recent"] = [run("r1", "coder"), run("r2", "reviewer", "success", T0 - 90, T0 - 60)]
        a["running"] = [run("r1", "coder"), run("r3", "coder", parent="p9", started=T0 - 20)]
        a["rows"] = {"p9": run("p9", "ship", kind="workflow", started=T0 - 40)}
        a["questions"] = [question("q1", "coder", "r1", T0 - 10)]
        a["wakeups"] = [wakeup("w1", "reviewer"), wakeup("w2", "coder", "supervision")]
        a["events"] = {"r1": [tool_call("e1", T0 - 5, "Bash", "u1")], "r3": [tool_call("e2", T0 - 4, "Read", "u2")]}

    def r1_done_r3_gone():
        a["recent"] = [run("r2", "reviewer", "success", T0 - 90, T0 - 60)]
        a["running"] = []
        a["rows"]["r1"] = run("r1", "coder", "success", ended=T0 + 1)
        a["events"]["r1"].append(tool_result("e3", T0 + 1, "u1"))

    def r4_starts():
        a["recent"] = [run("r4", "reviewer", started=T0 + 3), run("r2", "reviewer", "success", T0 - 90, T0 - 60)]
        a["running"] = [run("r4", "reviewer", started=T0 + 3)]
        a["events"]["r4"] = [tool_call("e4", T0 + 3, "Grep", "u4"), tool_result("e5", T0 + 3.5, "u4", error=True)]

    def q1_answered():
        a["questions"] = []
        a["events"]["r4"].append(tool_call("e6", T0 + 11, "Edit", "u6"))

    def wakeups_fire():
        a["wakeups"] = [wakeup("w2", "coder", "supervision")]

    def outage():
        p.fail = {"/api/runs": 500}

    def refused():
        p.fail = {"/api/runs": 401}

    def recovered():
        p.fail = {}

    def roster_grows():
        a["agents"] = a["agents"] + [agent("tester", "qa")]
        a["groups"] = a["groups"] + [{"slug": "qa", "name": "QA"}]

    def tenant_b():
        b = p.world("B")
        creds[:] = ["http://ap", "tok-B"]
        b["agents"] = [agent("writer", "docs")]
        b["groups"] = [{"slug": "docs", "name": "Docs"}]
        b["recent"] = b["running"] = [run("b1", "writer", started=T0 + 60)]
        b["events"] = {"b1": [tool_call("e9", T0 + 61, "Write", "u9")]}

    def no_credential():
        creds[:] = ["", ""]

    def back_to_a():
        creds[:] = ["http://ap", "tok-A"]

    def bad_token():
        creds[:] = ["http://ap", "tok-unknown"]

    def platform_unreachable():
        creds[:] = ["http://ap", "tok-B"]
        p.fail = {"/api/me": "connect"}

    def reachable():
        p.fail = {}

    nothing = lambda: None  # noqa: E731
    return [(0, "first", first), (2, "r1 done, r3 gone", r1_done_r3_gone), (4, "r4 starts", r4_starts),
            (12, "q1 answered", q1_answered), (16, "wakeups fire", wakeups_fire), (18, "outage", outage),
            (20, "refused", refused), (22, "recovered", recovered), (62, "roster grows", roster_grows),
            (64, "tenant B", tenant_b), (66, "tenant B again", nothing), (68, "no credential", no_credential),
            (70, "still none", nothing), (72, "back to A", back_to_a), (74, "bad token", bad_token),
            (76, "platform unreachable", platform_unreachable), (78, "reachable", reachable)]


def run_script(make_hub: Callable, push: bool = False) -> dict:
    p = Platform()
    creds = ["", ""]
    t = [T0]
    hub = make_hub(lambda: (creds[0], creds[1]), p.factory(), lambda: t[0], (FakePush(),) if push else ())
    calls: list = []
    r = hub.reducer
    r.set_world(placement.compile(lineage_world()))   # a rule that reads lineage: the poll then reads missing ancestors
    for name in RECORDED:
        orig = getattr(r, name)

        def rec(*a, _n=name, _o=orig, **kw):
            calls.append([_n, _plain(list(a)), _plain(kw)])
            return _o(*a, **kw)
        setattr(r, name, rec)
    drained: list = []
    orig_drain = r.drain

    def drain():
        out = orig_drain()
        drained.extend(out)
        return out
    r.drain = drain

    ticks = []

    async def go():
        for at, label, change in _script(p, creds):
            change()
            t[0] = T0 + at
            calls.clear(), drained.clear(), p.log.clear()
            await hub.poll_once()
            tail = [list(s.tail_counts()) for s in hub.sources]
            ticks.append({"at": at, "label": label, "requests": list(p.log), "reducer": list(calls),
                          "events": _plain(drained), "upstream": hub.upstream, "tenant": hub.tenant, "tail": tail,
                          "snapshot": _compact(r.snapshot())})
    asyncio.run(go())
    return {"ticks": ticks}
