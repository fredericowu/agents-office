"""Turns sanitized Agents Platform records into office events.

IO-free on purpose: the live hub feeds it from polls, the stress source feeds
it fabricated rows, and the tests feed it fixtures, all through the same
code path.

Output is the prototype's replay schema ``{id, t_ms, type, agent, target?,
task?, tool?, text?}`` plus two optional fields the live viewer reads and the
demo JSON simply does not have: ``state`` (the agent's aggregate state after
the event) and ``runs`` (its active run count). Every ``text`` comes from the
fixed phrase tables below, never from upstream free text.

OCCUPANT = SESSION, not agent and not run. Every session present in the
building is its own character with its own state (the worst of ITS runs,
ranked error > blocked > working > thinking > done > idle), so one session
waiting on a human no longer paints BLOCKED on another session of the same
agent. The wire id of an occupant is a hash of tenant + session id, never the
session id itself (a session id is a resume handle). A run that has no
session yet is keyed provisionally by its run id and re-keyed once the
platform reports the session.

An agent with no session in the building has no avatar. A session leaves
(``agent_home``) when it has been idle ``behavior.idle_home_min`` since its last run ended (a
blocked, parked or errored session is never idle, so it stays), when the
office forgets its last run (``HOME_AFTER_S``), when a newcomer of the same
agent takes over its idle avatar (``reuses``), or when idle occupants exceed
``IDLE_PER_AGENT_CAP`` (per agent) or ``IDLE_CAP`` (overall).
"""

from __future__ import annotations

import os

import hashlib
import time
from collections import OrderedDict, deque
from datetime import datetime, timezone

from . import placement, world as world_mod
from .lounge import Lounge
from .waiting import Waiting

STATE_RANK = {"idle": 0, "parked": 1, "done": 2, "thinking": 3, "working": 4, "reconnecting": 4.5, "blocked": 5, "error": 6}
ACTIVE = frozenset({"pending", "queued", "running"})
TERMINAL_LINGER_S = 60.0
# A pending question older than this is "parked" (seated, no alarm), not blocked. A look, never a filter: every pending row is shown.
STALE_AFTER_S = 24 * 3600
# A question is an alarm only while its asker can still act: the session has an active run, or the asking run ended less than
# this long ago. A pending row whose run is long over (or forgotten) is parked: still seated, listed and answerable.
ASKER_GRACE_S = 3600
# An errored session stays visible this long, or until its session moves on (a newer run), whichever comes first.
ERROR_WINDOW_S = 24 * 3600
AUTO_RETRY_KEYS = ("retry_origin", "auto_retry_state", "auto_retry_fire_at")
# Same-run runner recovery (platform R1/R1a): the run stays running, the runner is unreachable and the platform keeps re-posting it.
# Not an error and not an auto-retry; it moves on its own between polls, so every poll's value is taken.
DISPATCH_KEYS = ("dispatch_recovering_since", "dispatch_attempts", "dispatch_queue")
# A pending ask whose asker is gone for good is closed after this long (the hub does it, and records why).
ORPHAN_CLOSE_S = 7 * 24 * 3600
# Run retention: after this long without a run the office forgets it (and a session with nothing left goes home).
HOME_AFTER_S = 6 * 3600
# An IDLE session goes home ``behavior.idle_home_min`` of the tenant's world file (``Reducer.idle_home_s``) after its last run
# ended. Bulk agents open one session per run, so keeping every finished one for the full retention piled up hundreds of idle
# ghosts. A session that runs again is simply admitted again. blocked / parked / error are never idle, so they are exempt by construction.
# At most this many idle occupants of one agent stay; the longest idle of the rest go home (labels stop overlapping).
IDLE_PER_AGENT_CAP = 3
# Idle occupants the roof seats readably (10 huddles of 4 of the roof's 22): more than that and the longest idle go home.
IDLE_CAP = 40
# 3: the snapshot names the world version it was made for (`world.rev`). A tab running older code cannot draw the structure, so it
# reloads once on the first v3 snapshot; the viewer that draws it (frontend VIEWER_V = 3) ships in the same release.
# 4: an idle occupant carries `spot` ({h, k}: the lounge huddle and seat the server gave it), and the event that moved it there too.
# A viewer that still reads a v3 snapshot seats itself, as before (the browser keeps that path for one release).
# 5: an occupant that waits on a human carries `wait` ({k}: its waiting slot on the floor a state rule gave it), and so does its event.
SNAPSHOT_VERSION = 5
RING_SIZE = 500
MAX_EVENTS_PER_RUN_PER_POLL = 3
MAX_TOOL_NAMES = 8
MAX_INSPECT_RUNS = 10
MAX_DEPARTED = 300
DEPARTED_TTL_S = 7 * 86400
MAX_RECENT_SESSIONS = 5
# Placement (design section 9): ancestors of deciding runs that the run list does not hold are fetched by the hub into a
# lineage-only cache. It never goes through ``apply_runs``, so a fetched ancestor can never create an occupant.
LINEAGE_CAP = 2000

STARTED_BY = {
    "agent_run": "Dispatched by {parent}",
    "wakeup": "Woken by a wakeup",
    "telegram": "Started from Telegram",
    "telegram_system": "Started from Telegram",
    "workflow_run": "Workflow step",
    "plan_cadence": "Plan cadence",
    "chat": "Started from chat",
    "mcp": "Started by a tool call",
    "callback": "Called back",
    "kanban": "Picked up from the board",
    "github": "Started by GitHub",
    "schedule": "Scheduled run",
    "pending_compact": "Compacting memory",
    "auto_compact": "Compacting memory",
}
STARTED_DEFAULT = "New run"


def parse_ts(value: str) -> float | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _key(rec: dict) -> str:
    """The occupant key of a run: its session, else a provisional run key."""
    return rec["session_id"] or "run:" + rec["id"]


class Reducer:
    def __init__(self, now=time.time):
        self.now = now
        self.seq = 0
        self.salt = ""
        self.tenant_world = False   # the hub's scope is a tenant world ("*"): a question is answerable by ITS OWN workspace, not the hub's
        self.workspace_slug = ""   # the hub's scope workspace; empty = the process environment (single-workspace app)
        self.reset()

    # ---------------------------------------------------------------- state

    def reset(self) -> None:
        """Drop EVERYTHING. Called on a tenant change and when the credential
        disappears, so no residue of the previous tenant survives."""
        self.roster: dict[str, dict] = {}
        self.groups: dict[str, dict] = {}
        self.runs: dict[str, dict] = {}
        # Sessions that went home (ids and times only, never text): inspect, activity, chat and retry keep resolving them.
        self.departed: OrderedDict[str, dict] = OrderedDict()
        self.questions: dict[str, dict] = {}
        self.queue_overflow = False
        self._queue_sig: list[dict] | None = None
        # Errored sessions (session key -> {agent, run, ended}). Outlives the run list: the heartbeat store restores it on a restart.
        self.errors: dict[str, dict] = {}
        self.errors_rev = 0
        self._refused: dict[str, dict] = {}   # session key -> {run, t}: a retry the platform refused for good; the unchanged run row must not note it again
        self._hidden: dict[str, dict] = {}   # session key -> {run, t}: the platform hid its error (run_dismissals); never noted or restored again
        self._muted: set[str] = set()   # question ids an operator hid from this office (dismissed.py ``qd:`` rows): never admitted again
        self.unrefused: list[str] = []   # session keys whose office dismissal ended on a new error: the hub forgets them in the store
        self._moved: dict[str, float] = {}   # session key -> start of the newest run seen after which an error must not come back
        self.wakeups: dict[str, dict] = {}
        self.occupants: dict[str, dict] = {}   # occupant key -> occupant
        self.lounge = Lounge()   # rooftop seats of the idle ones (lounge.py)
        self.waiting = Waiting()   # waiting slots of the sessions a state rule sent to wait for a human (waiting.py)
        self.arrivals = 0
        self.ring: deque[dict] = deque(maxlen=RING_SIZE)
        # The sequence never restarts: a reset moves it forward and marks the
        # new epoch, so a resume cursor from before the reset (another
        # tenant's view, or none at all) can only ever get a fresh snapshot.
        self.seq += 1
        self.base_seq = self.seq
        self.primed = False
        self.shipped = 0
        self.roster_version = 0
        self._pending: list[dict] = []
        # The compiled world of this tenant (placement rules). ``None`` until the hub installs one: occupants then carry no
        # building or floor and the browser seats them by group, as before. Lineage: run id -> {agent, kind, parent_run_id}.
        self.world: placement.Compiled | None = None
        self.behavior: dict = world_mod.resolve_behavior({})   # the tenant's resolved ``behavior`` block (this tenant's world, never a process-wide value)
        self.lounge.set_caps({}, self.behavior["lounge"]["sizes"])
        self.lineage: OrderedDict[str, dict] = OrderedDict()

    # ---------------------------------------------------------------- roster

    def set_roster(self, agents: list[dict], groups: list[dict], workflows: list[dict]) -> bool:
        roster: dict[str, dict] = {}
        for a in agents:
            roster[a["slug"]] = {
                "slug": a["slug"],
                "name": a["name"],
                "group": a["group"],
                "color": a["color"],
                "kind": "agent",
                **({"cli": a["cli"]} if a.get("cli") else {}),   # a push session of a CLI other than Claude (multi-CLI S1)
            }
        for w in workflows:
            roster.setdefault(
                w["slug"],
                {"slug": w["slug"], "name": w["name"], "group": "", "color": "", "kind": "workflow"},
            )
        # Keep occupants only known from run rows (an agent created since the
        # last roster pull) until the next pull lists them or they go quiet.
        for slug, rec in self.roster.items():
            if slug not in roster and rec.get("adhoc") and (
                self._active_runs(slug) or any(o["slug"] == slug for o in self.occupants.values())
            ):
                roster[slug] = rec
        grp = {g["slug"]: {"slug": g["slug"], "name": g["name"]} for g in groups}
        changed = roster != self.roster or grp != self.groups
        self.roster, self.groups = roster, grp
        if changed:
            self.roster_version += 1
            self.replace_all()
        return changed

    def _ensure_roster(self, slug: str, kind: str) -> bool:
        if not slug or slug in self.roster:
            return False
        self.roster[slug] = {
            "slug": slug,
            "name": slug,
            "group": "",
            "color": "",
            "kind": "workflow" if kind == "workflow" else "agent",
            "adhoc": True,
        }
        self.roster_version += 1
        return True

    # ---------------------------------------------------------------- occupants

    def occ_id(self, key: str) -> str:
        """Wire id of an occupant: the same on every worker (tenant + key
        only), never reused for another session, never the session id."""
        d = hashlib.sha256(f"{self.salt}\0{key}".encode()).hexdigest()
        return ("r" if key.startswith("run:") else "s") + d[:12]

    def _tag(self, key: str, slug: str) -> str:
        """Three characters telling same-agent sessions apart."""
        d = hashlib.sha256(f"{self.salt}\0{key}\0tag".encode()).hexdigest()
        taken = {o["tag"] for o in self.occupants.values() if o["slug"] == slug and o["key"] != key}
        for i in range(0, len(d) - 3):
            if d[i:i + 3] not in taken:
                return d[i:i + 3]
        return d[:3]

    def occupant_by_id(self, occ: str) -> dict | None:
        for o in self.occupants.values():
            if o["occ"] == occ:
                return o
        return None

    def resolve_occ(self, occ: str) -> tuple[dict, bool] | None:
        """``(record, present)``: the live occupant, else a session that went home, else a session still held
        in the run list under that wire id. None when the id was never seen."""
        o = self.occupant_by_id(occ)
        if o is not None:
            return o, True
        cut = self.now() - DEPARTED_TTL_S
        d = self.departed.get(occ)
        if d is not None and d["left_at"] >= cut:
            live = self.occupants.get(d["key"])
            return (live, True) if live is not None else (d, False)
        for r in self.runs.values():
            k = _key(r)
            if self.occ_id(k) == occ:
                return {"key": k, "occ": occ, "slug": r["agent"], "tag": self._tag(k, r["agent"]),
                        "state": "idle", "left_at": None}, False
        return None

    def _note_departed(self, o: dict, state: str) -> None:
        self.departed.pop(o["occ"], None)
        self.departed[o["occ"]] = {"occ": o["occ"], "key": o["key"], "slug": o["slug"], "tag": o["tag"],
                                   "state": state, "left_at": self.now()}
        cut = self.now() - DEPARTED_TTL_S
        while self.departed and (len(self.departed) > MAX_DEPARTED
                                 or next(iter(self.departed.values()))["left_at"] < cut):
            self.departed.popitem(last=False)

    def occupants_of(self, slug: str) -> list[dict]:
        return sorted((o for o in self.occupants.values() if o["slug"] == slug), key=lambda o: o["arrival"])

    def _admit(self, key: str, slug: str, ctx0: dict | None = None) -> dict:
        """The occupant for a session, created (and announced, once the
        office is primed) when it is not in the building yet. A same-agent
        session sitting idle takes the newcomer's place at the lounge: the
        newcomer takes over its character and the idle one goes home."""
        o = self.occupants.get(key)
        if o is not None:
            o["last"] = self.now()
            return o
        self.arrivals += 1
        o = {"key": key, "occ": self.occ_id(key), "slug": slug, "tag": self._tag(key, slug),
             "arrival": self.arrivals, "state": "idle", "task": "", "tool": "",
             "idle_since": None, "answered_at": None, "last": self.now()}
        if ctx0 is not None:
            o["_ctx0"] = ctx0   # what a question knows about where its asker sits, until a run says more
        reused = None
        if self.primed:
            idle = []
            by_key = self._runs_by_key()
            for c in self.occupants.values():
                if c["slug"] == slug and self.state_of(c, by_key.get(c["key"], ())) == "idle":
                    idle.append(c)
            if idle:
                reused = min(idle, key=lambda c: (c["idle_since"] if c["idle_since"] is not None else self.now(), c["arrival"]))
        self.occupants[key] = o
        self.departed.pop(o["occ"], None)
        self._settle(o)
        if self.primed:
            ev = {"type": "agent_spawn", "agent": slug, "text": "Arrives"}
            if o.get("b") is not None:
                ev["b"], ev["f"] = o["b"], o["f"]
            if reused is not None:
                ev["reuses"] = reused["occ"]
                ev["_ub"] = reused.get("b")
                self.lounge.transfer(reused["key"], key)   # the newcomer takes over the seat as well as the character
            self._emit(ev, o)
            if reused is not None:
                self._send_home(reused, "Takes over a lounge seat")
        return o

    def _send_home(self, o: dict, text: str = "Heads home", quiet: bool = False) -> None:
        self._note_departed(o, self.state_of(o))
        self.occupants.pop(o["key"], None)
        self.lounge.release(o["key"])
        self.waiting.release(o["key"])
        if self.primed:
            ev = {"type": "agent_home", "agent": o["slug"], "text": text}
            if quiet:
                ev["quiet"] = True
            self._emit(ev, o)

    def _runs_by_key(self) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {}
        for r in self.runs.values():
            out.setdefault(_key(r), []).append(r)
        return out

    # ---------------------------------------------------------------- runs

    def _active_runs(self, slug: str) -> list[dict]:
        return [r for r in self.runs.values() if r["agent"] == slug and r["status"] in ACTIVE]

    def _active_of(self, key: str) -> list[dict]:
        return [r for r in self.runs.values() if r["status"] in ACTIVE and _key(r) == key]

    def active_run_ids(self) -> list[str]:
        """Active runs, newest first (the hub tails tool events for these)."""
        act = [r for r in self.runs.values() if r["status"] in ACTIVE]
        act.sort(key=lambda r: r.get("started_at") or "", reverse=True)
        return [r["id"] for r in act]

    def _rekey_run(self, rec: dict, session_id: str) -> None:
        """The platform reported the session of a run that had none (or a
        run moved session): re-key its occupant in place, or fold it into the
        occupant that already holds that session (a resumed session)."""
        old = _key(rec)
        rec["session_id"] = session_id
        new = _key(rec)
        if old == new:
            return
        o = self.occupants.get(old)
        if o is None:
            return
        if any(_key(r) == old for r in self.runs.values()):
            return   # other runs still belong to the old occupant
        held = self.occupants.get(new)
        self._note_departed({**o, "key": new}, self.state_of(o))   # the provisional wire id keeps resolving, now to the session
        if held is not None:
            self.occupants.pop(old, None)
            self.lounge.release(old)
            self.waiting.release(old)
            held["last"] = self.now()
            if self.primed:
                self._emit({"type": "agent_home", "agent": o["slug"], "text": "Heads home", "quiet": True}, o)
                # the surviving session now holds this run too: publish its state and run count
                self._emit({"type": "sync", "agent": held["slug"], "text": "Session updated"}, held)
            return
        del self.occupants[old]
        before = o["occ"]
        self.lounge.rename(old, new)
        self.waiting.rename(old, new)
        o["key"], o["occ"] = new, self.occ_id(new)
        o["tag"] = self._tag(new, o["slug"])
        self.occupants[new] = o
        if self.primed:
            self._emit({"type": "rekey", "agent": o["slug"], "from": before, "text": "Session known"}, o)

    def apply_runs(self, rows: list[dict]) -> None:
        self._apply_runs(rows)
        self.replace_all()
        self._sync_queue()   # a session's runs decide "busy"; a re-key changes an entry's character

    def _apply_runs(self, rows: list[dict]) -> None:
        rows = sorted(rows, key=lambda r: r.get("started_at") or "")
        for row in rows:
            if row["category"] == "monitor" or not row["agent"]:
                continue
            prev = self.runs.get(row["id"])
            self._sync_error_claim(row)
            if prev is None:
                self._moved_on(row)
            if prev is None and row["agent"] not in self.roster and row["status"] not in ACTIVE:
                # History of an occupant the roster does not list (a deleted
                # agent): not worth a seat in the tower. A run we already hold as active still gets its end:
                # skipping it left a WORKING ghost for good once its agent left the roster mid-run.
                continue
            if prev is None and row["status"] not in ACTIVE:
                ended = parse_ts(row["ended_at"])
                if ended is not None and self.now() - ended > HOME_AFTER_S:
                    # Past the retention horizon: the platform's run list has no age cutoff, so
                    # this row keeps coming back; it must never be admitted again as news. An error still inside its 24 h
                    # window is the exception: it is recorded (and its session seated) without keeping the run.
                    if row.get("dismissed") is True:
                        if row["status"] == "error":
                            self._hide(_key(row), row["id"])
                        continue
                    self._unhide(_key(row), row["id"])
                    if row["agent"] in self.roster and self._note_error(row):
                        self._admit(_key(row), row["agent"])
                    continue
            self._ensure_roster(row["agent"], row["kind"])
            if prev is not None:
                # AP-MT fills these in after the row first appears (a pre-created run, resolved later)
                for k in ("workspace", "parent_run_id"):
                    if row.get(k) and prev.get(k) != row[k]:
                        prev[k] = row[k]
                self._flip_dismissed(prev, row.get("dismissed") is True)
                # The auto-retry claim moves on its own (pending -> fired) while the run row stays errored: take every poll's value.
                for k in AUTO_RETRY_KEYS:
                    if k in row:
                        prev[k] = row[k]
                was = self._dispatch_view(prev) is not None
                for k in DISPATCH_KEYS:
                    if k in row:
                        prev[k] = row[k]
                if was != (self._dispatch_view(prev) is not None) and prev["status"] in ACTIVE and row["status"] in ACTIVE:
                    self._emit({"type": "thinking", "agent": prev["agent"],
                                "text": "Reached the runner" if was else "Reconnecting to the runner"}, self._occ_of(prev))
            if prev is not None and row["session_id"] and prev["session_id"] != row["session_id"]:
                self._rekey_run(prev, row["session_id"])
            if prev is None:
                rec = dict(row)
                rec.update(
                    run_state=_initial_state(row),
                    ended_mono=None,
                    tools={},
                    tool_names=[],
                    cursor_ts="",
                    cursor_id="",
                )
                self.runs[row["id"]] = rec
                if row["status"] not in ACTIVE:
                    rec["run_state"] = _terminal_state(row["status"])
                    rec["ended_mono"] = self.now()
                    rec["ended_ts"] = parse_ts(row["ended_at"])
                if not self.primed:
                    # Baseline: anything already finished before the first
                    # poll is history, not news.
                    if row["status"] not in ACTIVE:
                        ended = parse_ts(row["ended_at"])
                        rec["ended_mono"] = min(self.now() - TERMINAL_LINGER_S - 1,
                                                ended if ended is not None else self.now())
                        noted = self._note_error(rec)
                        if (noted or self.now() - rec["ended_mono"] <= self.idle_home_s) and not (rec["status"] == "error" and self._dismissed_run(_key(rec), rec)):
                            self._admit(_key(rec), row["agent"])
                    else:
                        rec["cursor_ts"] = _iso(self.now() - 10)
                        o = self._admit(_key(rec), row["agent"])
                        o["task"] = task_label(row["target"]) or "Run"
                    continue
                started = parse_ts(row["started_at"])
                if row["status"] in ACTIVE and started and self.now() - started > 30:
                    # First seen long after it started (it was outside the
                    # list window): tail from now, do not replay its history.
                    rec["cursor_ts"] = _iso(self.now() - 10)
                self._emit_start(rec)
                if row["status"] not in ACTIVE:
                    self._emit_end(rec)
                    self._note_error(rec)
            elif prev["status"] in ACTIVE and row["status"] not in ACTIVE:
                prev.update(status=row["status"], ended_at=row["ended_at"])
                prev["run_state"] = _terminal_state(row["status"])
                prev["ended_mono"] = self.now()
                prev["ended_ts"] = parse_ts(row["ended_at"])
                self._emit_end(prev)
                self._note_error(prev)
            else:
                prev["status"] = row["status"]

    def forget_run(self, run_id: str) -> None:
        """A run the platform no longer returns (404): stop treating it as
        active, without inventing an outcome for it."""
        rec = self.runs.get(run_id)
        if rec and rec["status"] in ACTIVE:
            rec["status"] = "cancelled"
            rec["run_state"] = "idle"
            rec["ended_mono"] = self.now() - TERMINAL_LINGER_S - 1
            self._sync_queue()

    # ---------------------------------------------------------------- errored sessions

    def _moved_on(self, row: dict) -> None:
        """A run of this session that started after the error ended: the session moved on, the error is dropped."""
        key = _key(row)
        started = parse_ts(row.get("started_at"))
        if started is not None and started > self._moved.get(key, 0.0):
            self._moved[key] = started   # an old error row that keeps coming back must not resurrect after its newer run is forgotten
        e = self.errors.get(key)
        if e is None or row["id"] == e["run"]:
            return
        if started is None or started >= e["ended"] - 1:
            del self.errors[key]
            self.errors_rev += 1

    def _note_error(self, rec: dict) -> bool:
        """True when this run became the session's recorded error."""
        if rec["status"] != "error":
            return False
        key = _key(rec)
        if rec.get("dismissed") is True:
            self._hide(key, rec["id"])   # hidden by the platform: never the session's error
            return False
        ended = parse_ts(rec.get("ended_at"))
        ended = self.now() if ended is None else ended
        if self.now() - ended > ERROR_WINDOW_S or self._newer_run(key, rec["id"], ended) or self._moved.get(key, 0.0) >= ended - 1:
            return False
        if self.errors.get(key, {}).get("run") == rec["id"]:
            return False
        d = self._refused.get(key)
        if d is not None:
            if self._dismissed_run(key, rec, ended):
                if d.get("ended") is not None:
                    self._hide(key, rec["id"])   # an avatar this run's row just seated (a restart) goes home again
                return False
            if d.get("ended") is not None:
                del self._refused[key]   # an office dismissal ends only on a NEW error: it is shown again
                self.unrefused.append(key)
        self.errors[key] = {"agent": rec["agent"], "run": rec["id"], "ended": ended, "workspace": rec.get("workspace") or ""}
        ar = self._ar_view(rec)
        if ar:
            self.errors[key]["auto_retry"] = ar
        self.errors_rev += 1
        return True

    def _dismissed_run(self, key: str, rec: dict, ended: float | None = None) -> bool:
        """Is this run the one (or no newer than the one) refused or dismissed for its session?"""
        d = self._refused.get(key)
        if d is None:
            return False
        if ended is None:
            ended = parse_ts(rec.get("ended_at"))
        return d["run"] == rec["id"] or (d.get("ended") is not None and ended is not None and ended <= d["ended"] + 1)

    def _hide(self, key: str, run_id: str, quiet: bool = True) -> None:
        """The platform hid this session's error run: forget the recorded error, and send an occupant with nothing else to do home
        at once. An active run or a pending question keeps it."""
        self._hidden[key] = {"run": run_id, "t": self.now()}
        held = self.runs.get(run_id)
        if held is not None:
            held["dismissed"] = True   # an optimistic hide (the relay) must match the cached run, or an undo before the next poll is never seen as a flip
        e = self.errors.get(key)
        if e is not None and (not run_id or not e["run"] or e["run"] == run_id):
            del self.errors[key]
            self.errors_rev += 1
        o = self.occupants.get(key)
        if o is not None and not self._active_of(key) and not self._wait_state(key):
            self._send_home(o, "Heads home", quiet=quiet)
        elif o is not None:
            self._refresh(o)

    def _unhide(self, key: str, run_id: str) -> None:
        d = self._hidden.get(key)
        if d is not None and (not d["run"] or d["run"] == run_id):
            del self._hidden[key]

    def _flip_dismissed(self, rec: dict, dis: bool) -> None:
        """The flag changed on a run already held: a hide drops the error, a restore notes it again under the 24 h rules."""
        if bool(rec.get("dismissed")) == dis:
            return
        rec["dismissed"] = dis
        if rec["status"] != "error":
            return
        if dis:
            self._hide(_key(rec), rec["id"])
        else:
            self._unhide(_key(rec), rec["id"])
            if rec["ended_mono"] is not None and self._note_error(rec):
                self._admit(_key(rec), rec["agent"])

    def dismiss_errors(self, keys, quiet: bool = True) -> None:
        """Session keys whose errors were just hidden (the cleanup relay, matched on the session key). The next poll carries the flag;
        this makes it immediate. ``quiet=False``: the avatar walks out of the building instead of folding away."""
        for key in set(keys):
            e = self.errors.get(key)
            self._hide(key, e["run"] if e else "", quiet)
        self.replace_all()

    def refuse_error(self, key: str, run_id: str) -> bool:
        """A retry of ``run_id`` can never work: hide the session's error, but only while the recorded error is still that run (a newer
        failure of the same session must stay). Remembered, because the platform row stays unflagged and the next poll carries it again."""
        e = self.errors.get(key)
        if e and e["run"] and e["run"] != run_id:
            return False
        self._refused[key] = {"run": run_id, "t": self.now()}
        self.dismiss_errors([key])
        return True

    def dismissable(self, occ: str) -> tuple[str, str, float] | None:
        """``(session key, error run id or "", error end)`` of the occupant ``occ`` when it may be dismissed from the office: it is in
        error (recorded, or shown in error) and has no active run and no pending question. Anything else (working, blocked, idle) is None."""
        o = self.occupant_by_id(occ)
        if o is None:
            return None
        key = o["key"]
        e = self.errors.get(key)
        if self._active_of(key) or self._wait_state(key) or (e is None and self.state_of(o) != "error"):
            return None
        return key, (e["run"] if e else ""), (e["ended"] if e else self.now())

    def office_dismiss(self, key: str, run_id: str, ended: float) -> None:
        """Hide a session's error for good from this office (independent of the platform). Only a NEW error of the session, or a run
        that starts, brings it back."""
        self._refused[key] = {"run": run_id, "t": self.now(), "ended": ended}
        self.dismiss_errors([key], quiet=False)   # the person clicked: every viewer sees the avatar walk out

    def waiting_question_ids(self, occ: str) -> list[str]:
        """Ids of every open question of the occupant ``occ`` when it may be hidden from this office: it only waits (no active run).
        [] otherwise. The hide is a flag of this Office; nothing is sent to the platform."""
        o = self.occupant_by_id(occ)
        if o is None or self._active_of(o["key"]):
            return []
        return [q["id"] for q in self.questions.values() if q["agent"] in self.roster and self._qkey(q) == o["key"]]

    def mute_questions(self, qids) -> None:
        """Hide these questions from this office for good (until the platform stops listing them): the waiting state ends at once."""
        ids = {i for i in qids if i}
        if not ids:
            return
        self._muted |= ids
        if ids & set(self.questions):
            self.apply_questions(list(self.questions.values()), complete=not self.queue_overflow, dismissed=frozenset(ids), prune_muted=False)

    def restore_dismissed(self, rows: list[dict]) -> None:
        """Office dismissals the store still holds (a restart, or another worker's click). Applied only while the session's recorded error
        is not newer than the dismissed one. ``qd:<id>`` rows are hidden questions, not errors."""
        self.mute_questions(r["key"][3:] for r in rows if r["key"].startswith("qd:"))
        rows = [r for r in rows if not r["key"].startswith("qd:")]
        for row in rows:
            key, ended = row["key"], row["ended"]
            d = self._refused.get(key)
            if d is not None and d.get("ended") is not None and d["ended"] >= ended:
                continue
            e = self.errors.get(key)
            if e is not None and e["ended"] > ended + 1:
                continue
            self._refused[key] = {"run": row["run"], "t": self.now(), "ended": ended}
            if e is not None:
                self.dismiss_errors([key])

    def _newer_run(self, key: str, run_id: str, ended: float) -> bool:
        for r in self.runs.values():
            if r["id"] == run_id or _key(r) != key:
                continue
            started = parse_ts(r.get("started_at"))
            if r["status"] in ACTIVE or started is None or started >= ended - 1:
                return True
        return False

    def _sync_error_claim(self, row: dict) -> None:
        """The claim of the recorded error's own run, kept current even when that run is no longer held."""
        e = self.errors.get(_key(row))
        if e and e.get("run") == row["id"]:
            if row.get("workspace"):
                e["workspace"] = row["workspace"]   # AP-MT may fill the workspace in after the row first appears
            ar = self._ar_view(row)
            if ar:
                e["auto_retry"] = ar
            else:
                e.pop("auto_retry", None)

    @staticmethod
    def _ar_view(r: dict) -> dict | None:
        if not (r.get("retry_origin") or r.get("auto_retry_state")):
            return None
        return {"origin": r.get("retry_origin") or "", "state": r.get("auto_retry_state") or "",
                "fire_at": r.get("auto_retry_fire_at") or "", "running": r["status"] in ACTIVE}

    def auto_retry_of(self, key: str) -> dict | None:
        """What the platform's automatic retry is doing for this session, from its newest run: ``{origin, state, fire_at,
        running}`` (enums and a time, never text), or None when no retry field is set, so a session with none reads exactly as before.
        The recorded error keeps its own copy: the error outlives the run record (24 h against HOME_AFTER_S)."""
        runs = [r for r in self.runs.values() if _key(r) == key]
        if runs:
            v = self._ar_view(max(runs, key=lambda x: x.get("started_at") or ""))
            if v:
                return v
        return (self.errors.get(key) or {}).get("auto_retry")

    def _dispatch_view(self, r: dict) -> dict | None:
        """Same-run recovery of an active run, or None. Recovering = the platform stamped ``dispatch_recovering_since`` or holds a
        pending queue row. Only what the platform sent is returned: no time is ever invented, a missing one stays ''. Past the
        queue row's expiry the next-try time is dropped (the platform is about to settle the run, not try again)."""
        if r["status"] not in ACTIVE:
            return None
        q = r.get("dispatch_queue") or {}
        since = r.get("dispatch_recovering_since") or ""
        queued = q.get("state") == "pending"
        if not since and not queued:
            return None
        now = self.now()
        t0 = parse_ts(since)
        exp = parse_ts(q.get("expires_at") or "")
        expired = queued and exp is not None and now > exp
        return {
            "since": since,
            "elapsed_s": max(0, int(now - t0)) if t0 is not None else None,
            "attempts": r.get("dispatch_attempts") or q.get("attempts") or 0,
            "queued": queued,
            "next_attempt_at": "" if expired or not queued else q.get("next_attempt_at") or "",
            "expires_at": q.get("expires_at") or "" if queued else "",
            "expired": bool(expired),
        }

    def dispatch_of(self, key: str) -> dict | None:
        """The runner recovery of this session's newest recovering run (``_dispatch_view``), or None: a session with none reads as before."""
        best = None
        for r in self.runs.values():
            if _key(r) == key and (v := self._dispatch_view(r)) and (best is None or (r.get("started_at") or "") > best[0]):
                best = (r.get("started_at") or "", v)
        return best[1] if best else None

    def pending_claim_run_ids(self) -> list[str]:
        """Errored runs whose automatic retry is still pending: the hub reads their own row, because a claim moves without the run
        reappearing in the recent list."""
        return [e["run"] for e in self.errors.values() if e.get("run") and (e.get("auto_retry") or {}).get("state") == "pending"]

    def error_rows(self) -> list[dict]:
        return [{"key": k, "agent": e["agent"], "ended": e["ended"], "workspace": e.get("workspace", "")} for k, e in self.errors.items()]

    def restore_errors(self, rows: list[dict]) -> None:
        """Errors the heartbeat store still holds (a restart forgot them). Same rules as a live one: inside the window, session not moved on."""
        for row in rows:
            key, agent, ended = row["key"], row["agent"], row["ended"]
            if key in self.errors or key in self._hidden or key in self._refused or agent not in self.roster or self.now() - ended > ERROR_WINDOW_S:
                continue
            if any(r["status"] in ACTIVE and _key(r) == key for r in self.runs.values()) or self._newer_run(key, "", ended):
                continue
            self.errors[key] = {"agent": agent, "run": "", "ended": ended, "workspace": row.get("workspace") or ""}
            self.errors_rev += 1
            self._admit(key, agent)

    def orphans(self, workspace) -> list[str]:
        """Pending ask rows of THIS workspace whose asker has been gone for ``ORPHAN_CLOSE_S``: oldest first. The asker's absence
        is its run's end when the run is known (a recent end is never an orphan, however old the question); a run the Office has
        forgotten ended more than ``HOME_AFTER_S`` ago, and there the question's age stands in. Card rows are left alone
        (closing one moves its card)."""
        out = []
        for q in self.questions.values():
            created = parse_ts(q["created_at"])
            if q.get("kind") != "ask" or created is None or not workspace:
                continue
            if (q.get("workspace") not in workspace) if isinstance(workspace, (set, frozenset)) else (q.get("workspace") != workspace):
                continue
            if q["id"].startswith("fx-"):   # a fixture row (fixture.py) is local: the platform never knew it
                continue
            if self._active_of(self._qkey(q)):
                continue
            rec = self.runs.get(q.get("run_id") or "")
            if rec is None:
                gone_for = self.now() - created
            elif rec["status"] in ACTIVE:
                continue
            else:
                ended = parse_ts(rec.get("ended_at"))
                gone_for = self.now() - (ended if ended is not None else rec.get("ended_mono") or self.now())
            if gone_for > ORPHAN_CLOSE_S:
                out.append((created, q["id"]))
        return [qid for _, qid in sorted(out)]

    def important(self) -> list[dict]:
        """The agents that matter on a reload, as ids and times only: running, blocked, recently errored."""
        out = []
        by_key = self._runs_by_key()
        for key, runs in by_key.items():
            act = [r for r in runs if r["status"] in ACTIVE]
            if act:
                out.append({"kind": "running", "key": key, "agent": act[0]["agent"],
                            "since": min(parse_ts(r.get("started_at")) or self.now() for r in act)})
        for e in self._entries():
            if not e["busy"] and not e["stale"]:
                out.append({"kind": "blocked", "key": e["key"], "agent": e["agent"], "since": parse_ts(e["since"]) or self.now()})
        for key, e in self.errors.items():
            entry = {"kind": "error", "key": key, "agent": e["agent"], "since": e["ended"], "workspace": e.get("workspace", "")}
            ar = self.auto_retry_of(key)
            if ar:
                entry["auto_retry"] = ar
            out.append(entry)
        return out

    def _parent(self, rec: dict) -> dict | None:
        pid = rec.get("parent_run_id")
        return self.runs.get(pid) if pid else None

    def _occ_of(self, rec: dict) -> dict:
        return self._admit(_key(rec), rec["agent"])

    def _emit_start(self, rec: dict) -> None:
        agent = rec["agent"]
        parent = self._parent(rec)
        phrase = STARTED_BY.get(rec["initiator_kind"], STARTED_DEFAULT)
        text = phrase.format(parent=parent["agent"] if parent else "another agent")
        task = task_label(rec["target"]) or ("Workflow" if rec["kind"] == "workflow" else "Run")
        o = self._occ_of(rec)
        o["task"] = task
        if rec["initiator_kind"] in ("auto_compact", "pending_compact"):
            self._emit({"type": "thinking", "agent": agent, "task": task, "text": text}, o)
        else:
            self._emit({"type": "task_assigned", "agent": agent, "task": task, "text": text}, o)
        if parent and parent["agent"] != agent:
            self._emit(
                {
                    "type": "agent_call",
                    "agent": parent["agent"],
                    "target": agent,
                    "task": task,
                    "text": "Hands off work",
                },
                self._occ_of(parent), o,
            )

    def _emit_end(self, rec: dict) -> None:
        agent = rec["agent"]
        o = self._occ_of(rec)
        task = o["task"] or task_label(rec["target"]) or "Run"
        status = rec["status"]
        if status == "success":
            self.shipped += 1
            self._emit({"type": "task_done", "agent": agent, "task": task, "text": "Run finished"}, o)
        elif status == "error":
            self._emit({"type": "error", "agent": agent, "task": task, "text": "Run failed"}, o)
        else:
            self._emit({"type": "agent_idle", "agent": agent, "task": task, "text": "Cancelled"}, o)
        parent = self._parent(rec)
        if parent and parent["status"] in ACTIVE and parent["agent"] != agent:
            self._emit(
                {
                    "type": "agent_reply",
                    "agent": agent,
                    "target": parent["agent"],
                    "task": task,
                    "text": "Reports back",
                },
                o, self._occ_of(parent),
            )

    def apply_run_events(self, run_id: str, events: list[dict]) -> None:
        rec = self.runs.get(run_id)
        if rec is None or not events:
            return
        last = events[-1]
        rec["cursor_ts"], rec["cursor_id"] = last["ts"], last["id"]
        out = []
        for ev in events:
            if ev["kind"] == "tool_call":
                rec["tools"][ev["tool_use_id"]] = ev["tool"]
                names = rec["tool_names"]
                if ev["tool"] and ev["tool"] not in names:
                    names.append(ev["tool"])
                    del names[:-MAX_TOOL_NAMES]
                if len(rec["tools"]) > 64:
                    rec["tools"].pop(next(iter(rec["tools"])))
                rec["run_state"] = "working"
                out.append({"type": "tool_call", "agent": rec["agent"], "tool": ev["tool"],
                            "text": "Calls a tool"})
            else:
                tool = rec["tools"].pop(ev["tool_use_id"], "")
                rec["run_state"] = "thinking"
                out.append({"type": "tool_result", "agent": rec["agent"], "tool": tool,
                            "text": "Tool error" if ev["is_error"] else "Tool answered"})
        # An event for a run that is no longer active is stale: it must not
        # reach whichever session has since taken over that avatar.
        if not self.primed or rec["status"] not in ACTIVE:
            return
        o = self._occ_of(rec)
        for ev in out[-MAX_EVENTS_PER_RUN_PER_POLL:]:
            ev["task"] = o["task"] or task_label(rec["target"]) or "Run"
            if ev.get("tool"):
                o["tool"] = ev["tool"]
            self._emit(ev, o)

    def run_cursor(self, run_id: str) -> tuple[str, str]:
        rec = self.runs.get(run_id) or {}
        return rec.get("cursor_ts", ""), rec.get("cursor_id", "")

    # ---------------------------------------------------------------- placement (design section 9)

    @property
    def idle_home_s(self) -> float:
        """Seconds an idle session stays after its last run ended: this tenant's ``behavior.idle_home_min``."""
        return self.behavior["idle_home_min"] * 60

    def set_world(self, compiled: "placement.Compiled | None") -> None:
        """Install the compiled world of a new version and re-resolve everybody. The hub rebases and sends a fresh
        snapshot right after, so the ``relocate`` deltas queued here only matter to a caller that keeps them."""
        self.world = compiled
        self.behavior = compiled.behavior if compiled is not None else world_mod.resolve_behavior({})
        self.lounge.set_caps(compiled.huddles if compiled is not None else {}, self.behavior["lounge"]["sizes"])
        self.waiting.clear()   # the floors may have changed: replace_all below takes every slot again
        for o in self.occupants.values():
            o.pop("_sig", None)   # even the same instance again must re-assign, or the cleared slots would never come back
        for o in self.occupants.values():   # the huddles may have moved: everybody idle sits down again, in arrival order
            if o["state"] == "idle":
                self._seat(o, "idle")
        self.replace_all()

    def _run_info(self, rid: str) -> dict | None:
        rec = self.runs.get(rid)
        if rec is not None:
            return rec
        return self.lineage.get(rid)

    def add_lineage(self, run_id: str, rec: dict | None) -> None:
        """Remember an ancestor fetched by the hub (``None``: the platform no longer has it, so it is not asked for again).
        Lineage only: nothing here touches ``runs`` or ``occupants``."""
        info = {"agent": rec["agent"], "kind": rec["kind"], "parent_run_id": rec["parent_run_id"]} if rec else \
            {"agent": "", "kind": "agent", "parent_run_id": ""}
        self.lineage[run_id] = info
        self.lineage.move_to_end(run_id)
        while len(self.lineage) > LINEAGE_CAP:
            self.lineage.popitem(last=False)
        self.replace_all()

    def _deciding(self, o: dict) -> dict | None:
        """The occupant's most recently started active run. With none active the placement it already has stays, so
        ``None``; an occupant not placed yet (it arrived from history) falls back to its newest run of any status."""
        pool = self._active_of(o["key"])
        if not pool and "b" not in o:
            pool = [r for r in self.runs.values() if _key(r) == o["key"]]
        return max(pool, key=lambda r: (r.get("started_at") or "", r["id"]), default=None)

    def _context(self, o: dict, run: dict) -> dict:
        ctx = {"agent": run["agent"], "kind": run["kind"], "workspace": run.get("workspace", "")}
        ctx["group"] = (self.roster.get(o["slug"]) or {}).get("group", "")
        parent = self._run_info(run.get("parent_run_id") or "")
        if parent and parent.get("agent"):
            ctx["caller"] = parent["agent"]
        seen, rid = set(), run.get("parent_run_id") or ""
        for _ in range(placement.MAX_LINEAGE_HOPS):
            info = self._run_info(rid) if rid and rid not in seen else None
            if info is None:
                break
            seen.add(rid)
            if info.get("kind") == "workflow" and info.get("agent"):
                ctx["workflow"] = info["agent"]
                break
            rid = info.get("parent_run_id") or ""
        return ctx

    def missing_ancestors(self, limit: int = 10) -> list[str]:
        """Run ids the hub should fetch: the first unknown ancestor of each deciding run, only while a rule reads lineage."""
        w = self.world
        if w is None or not w.uses_lineage:
            return []
        out: list[str] = []
        for o in self.occupants.values():
            run = self._deciding(o)
            rid = (run or {}).get("parent_run_id") or ""
            for _ in range(placement.MAX_LINEAGE_HOPS):
                if not rid:
                    break
                info = self._run_info(rid)
                if info is None:
                    if rid not in out:
                        out.append(rid)
                    break
                rid = info.get("parent_run_id") or ""
            if len(out) >= limit:
                break
        return out[:limit]

    def _settle(self, o: dict, announce: bool = False) -> None:
        """Decide this occupant's building and floor. Re-run only when what the rules read changed (or the world did).

        With an active run the context is the run's. With none, the last context known stands in (``_ctx``, else what a question
        knew, ``_ctx0``), plus ``state`` while the session waits on a human and a rule reads it. The home floor is never stored:
        it is what the rules give without the state, so it survives world edits and a restart."""
        w = self.world
        if w is None:
            return
        run = self._deciding(o)
        st = self._wait_state(o["key"]) if (w.uses_state or o.get("_wt")) else ""
        if run is None:
            if "b" in o and not st and not o.get("_st"):
                return   # nothing to go on and not waiting: the placement it already has stays
            base = o.get("_ctx") or o.get("_ctx0") or {}
        else:
            base = self._context(o, run)
        ctx = {**base, "state": st} if st else base
        sig = (id(w), tuple(sorted(ctx.items())), run is not None)
        if o.get("_sig") == sig and "b" in o:
            return
        o["_sig"] = sig
        o["_st"] = st
        if run is not None:
            o["_ctx"] = base   # what decided its placement: MCP reads it, never a view or an event
        self._assign(o, placement.resolve(w, ctx), announce)

    def _assign(self, o: dict, hit: dict, announce: bool) -> None:
        b, f = hit["building"], hit["floor"]
        waiting, was = bool(hit.get("waiting")), bool(o.get("_wt"))
        moved = not (o.get("b") == b and o.get("f") == f)
        first = "b" not in o
        left = o.get("b")
        o["b"], o["f"], o["_wt"] = b, f, waiting
        if waiting:
            self.waiting.take(b, f, o["key"])
        else:
            self.waiting.release(o["key"])
        if not (announce and self.primed) or first:
            return
        if moved:
            text = "Goes to wait for a human" if waiting else "Back to work" if was else "Moves to another floor"
            self._emit({"type": "relocate", "agent": o["slug"], "b": b, "f": f, "text": text, "_lb": left}, o)
        elif waiting != was:   # the state rule names the floor it already stands on: no walk, but the look changes
            self._emit({"type": "sync", "agent": o["slug"], "text": "Goes to wait for a human" if waiting else "Back to work"}, o)

    def _resettle_waiting(self, before: dict[str, str]) -> None:
        """Re-settle every occupant whose wait state changed since ``before`` (announced). No timer of its own."""
        w = self.world
        if w is None or not (w.uses_state or any(o.get("_wt") for o in self.occupants.values())):
            return
        after = self._wait_states()
        for k in sorted(k for k in set(before) | set(after) if before.get(k, "") != after.get(k, "")):
            o = self.occupants.get(k)
            if o is not None:
                self._settle(o, announce=True)

    def replace_all(self) -> None:
        """Re-evaluate every occupant: after runs, a roster change, a fetched ancestor or a new world version. Never on a timer."""
        if self.world is None:
            return
        for o in list(self.occupants.values()):
            self._settle(o, announce=True)

    # ---------------------------------------------------------------- questions / wakeups

    def _qkey(self, q: dict) -> str:
        """The occupant a question belongs to: its session, else its run's
        session, else a stand-in keyed on the question itself."""
        if q["session_id"]:
            return q["session_id"]
        rec = self.runs.get(q.get("run_id") or "")
        return _key(rec) if rec else "q:" + q["id"]

    def _is_stale(self, q: dict) -> bool:
        created = parse_ts(q["created_at"])
        return created is not None and self.now() - created > STALE_AFTER_S

    def _asker_gone(self, q: dict) -> bool:
        """The run that asked ended more than ``ASKER_GRACE_S`` ago, or is unknown (forgotten: ended long ago). Only read
        for a session with no active run."""
        rec = self.runs.get(q.get("run_id") or "")
        if rec is None:
            return True
        if rec["status"] in ACTIVE:
            return False
        # The platform's own end time, not when the poll noticed: a delayed poll must not restart the grace.
        ended = parse_ts(rec.get("ended_at"))
        if ended is None:
            ended = rec.get("ended_mono")
        return ended is None or self.now() - ended > ASKER_GRACE_S

    def _is_parked(self, q: dict) -> bool:
        """What the wire calls ``stale``: a look, never a filter. Old, or nobody left to act on it."""
        return self._is_stale(q) or self._asker_gone(q)

    def _entries(self) -> list[dict]:
        """One entry per pending question of a roster agent (identity: the question id). Fresh first, then stale, each oldest
        first. ``busy``: the session has an active run right now."""
        out = []
        for q in self.questions.values():
            if q["agent"] not in self.roster:
                continue
            key = self._qkey(q)
            out.append({"qid": q["id"], "key": key, "agent": q["agent"], "kind": q.get("kind", "ask"), "since": q["created_at"],
                        "stale": self._is_parked(q), "busy": bool(self._active_of(key))})
        out.sort(key=lambda e: (e["stale"], e["since"] or "~", e["qid"]))
        return out

    def _wait_states(self) -> dict[str, str]:
        """Occupant key -> "blocked" (a fresh question whose asker can still act) or "parked" (only old or abandoned ones). A session with an active
        run right now is working, whatever it still has pending."""
        out: dict[str, str] = {}
        for e in self._entries():
            if e["busy"]:
                continue
            st = "parked" if e["stale"] else "blocked"
            if out.get(e["key"]) != "blocked":
                out[e["key"]] = st
        return out

    def _wait_state(self, key: str) -> str:
        """``_wait_states`` for one occupant (the hot path: every state read)."""
        qs = [q for q in self.questions.values() if q["agent"] in self.roster and self._qkey(q) == key]
        if not qs or self._active_of(key):
            return ""
        return "parked" if all(self._is_parked(q) for q in qs) else "blocked"

    def _queue(self) -> list[dict]:
        """The waiting list as the wire carries it: no question id, no text. ``occ`` names the character."""
        out = []
        for e in self._entries():
            o = self.occupants.get(e["key"])
            if o is None:
                continue
            out.append({"occ": o["occ"], "kind": e["kind"], "since": e["since"], "stale": e["stale"], "busy": e["busy"],
                        "_b": o.get("b")})
        return out

    def _sync_queue(self) -> None:
        """Whole-list replacement delta, only when the list actually changed."""
        q = self._queue()
        sig = [{k: v for k, v in e.items()} for e in q]
        if sig == self._queue_sig:
            return
        self._queue_sig = sig
        if not self.primed:
            return
        self.seq += 1
        ev = {"type": "queue", "id": f"live-{self.seq}", "seq": self.seq, "queue": q}
        self.ring.append(ev)
        self._pending.append(ev)

    def _admit_waiting(self) -> None:
        """Every entry's character is in the building: a session, or the stand-in of a row whose run mapping is gone."""
        by_key: dict[str, dict] = {}
        for q in sorted(self.questions.values(), key=lambda q: q["created_at"]):
            if q["agent"] in self.roster:
                by_key.setdefault(self._qkey(q), q)
        for k in sorted(k for k in by_key if k not in self.occupants):
            q = by_key[k]
            self._admit(k, q["agent"], {"agent": q["agent"], "kind": "agent", "workspace": q.get("workspace", ""),
                                        "group": (self.roster.get(q["agent"]) or {}).get("group", "")})

    def apply_questions(self, rows: list[dict], complete: bool = True, dismissed: frozenset = frozenset(),
                        answered: frozenset = frozenset(), prune_muted: bool = True) -> None:
        """``complete=False`` means the upstream list was capped: the newest rows are all we have. The list is REPLACED (a
        merge would keep rows the platform closed), and the overflow flag says the Office shows only the newest."""
        before = self._wait_states()
        keys_before = {self._qkey(q): q["agent"] for q in self.questions.values() if q["agent"] in self.roster}
        gone = {self._qkey(self.questions[i]) for i in dismissed if i in self.questions}   # closed with no answer
        if self._muted:
            if complete and prune_muted:   # only a real platform poll proves an id is gone; a local mute re-applies the loaded rows
                self._muted &= {q["id"] for q in rows}   # the platform stopped listing it: nothing left to hide
            rows = [q for q in rows if q["id"] not in self._muted]
        # Rows a complete source says were answered (fixture rows: their store is not the platform's capped list).
        sure = {self._qkey(self.questions[i]) for i in answered if i in self.questions}
        self.questions = {q["id"]: q for q in rows if q["status"] == "pending" and q["agent"]}
        self.queue_overflow = not complete
        keys_after = {self._qkey(q): q["agent"] for q in self.questions.values() if q["agent"] in self.roster}
        self._admit_waiting()
        if self.primed:
            after = self._wait_states()
            for k in sorted(k for k, st in after.items() if st == "blocked" and before.get(k) != "blocked"):
                o = self.occupants[k]
                self._emit({"type": "blocked", "agent": o["slug"], "task": o["task"] or "Question",
                            "text": "Waiting for a human"}, o)
            # The row left the pending list: only now is it an answer (a run starting is not one).
            for k in sorted(set(keys_before) - set(keys_after)):
                o = self.occupants.get(k)
                if o is None:
                    continue
                if not complete and k not in sure:   # displaced by newer rows in a capped list: not an answer
                    if k.startswith("q:"):
                        self._send_home(o, "Heads home", quiet=True)
                    continue
                why = "Question dismissed" if k in gone else "Got an answer"
                # The idle-home clock restarts here: the asking run may have ended hours ago, and the session's resumed
                # run only shows up a poll or two later. Counting from the old end sent it walking out at once.
                if k not in gone:   # a dismissal is not an answer: nothing resumes the session, keep its expiry clock
                    o["answered_at"] = self.now()
                if self._active_of(k):
                    self._emit({"type": "thinking", "agent": o["slug"], "text": why}, o)
                else:
                    self._emit({"type": "agent_idle", "agent": o["slug"], "text": why}, o)
                if k.startswith("q:"):
                    self._send_home(o, why, quiet=True)
        else:
            for k in set(keys_before) - set(keys_after):
                if k.startswith("q:"):
                    self.occupants.pop(k, None)
                    self.lounge.release(k)
                    self.waiting.release(k)
        self._resettle_waiting(before)
        self._sync_queue()

    def drop_question(self, qid: str) -> None:
        """A dismissed question leaves at once (same path as the row leaving the pending list), not at the next poll."""
        if qid in self.questions:
            self.apply_questions([q for i, q in self.questions.items() if i != qid], complete=not self.queue_overflow,
                                 dismissed=frozenset({qid}))

    def apply_wakeups(self, rows: list[dict]) -> None:
        fresh = {w["id"]: w for w in rows}
        if self.primed:
            for wid, w in fresh.items():
                if wid in self.wakeups or w["agent"] not in self.roster:
                    continue
                # A wakeup names an agent, not a session: it shows on that
                # agent's most recently active session, or nowhere.
                present = self.occupants_of(w["agent"])
                if not present:
                    continue
                o = max(present, key=lambda c: c["last"])
                if w["kind"] == "supervision":
                    self._emit({"type": "supervise", "agent": w["agent"],
                                "text": "Starts supervising a run"}, o)
                else:
                    self._emit({"type": "wakeup", "agent": w["agent"], "text": "Arms a wakeup"}, o)
        self.wakeups = fresh

    # ---------------------------------------------------------------- aggregate

    def state_of(self, o: dict, runs=None) -> str:
        key = o["key"]
        if runs is None:
            runs = [r for r in self.runs.values() if _key(r) == key]
        best = "idle"
        now = self.now()
        for r in runs:
            if r["status"] in ACTIVE:
                st = "reconnecting" if self._dispatch_view(r) else r["run_state"]
            elif r["ended_mono"] is not None and now - r["ended_mono"] <= TERMINAL_LINGER_S:
                st = r["run_state"]
            else:
                continue
            if STATE_RANK[st] > STATE_RANK[best]:
                best = st
        wait = self._wait_state(key)
        if wait and STATE_RANK[wait] > STATE_RANK[best]:
            best = wait
        if key in self.errors:
            best = "error"
        return best

    def _refresh(self, o: dict, runs=None) -> str:
        st = self.state_of(o, runs)
        if st == "idle":
            if o["idle_since"] is None:
                o["idle_since"] = self.now()
        else:
            o["idle_since"] = None
        o["state"] = st
        self._seat(o, st)
        return st

    def _seat(self, o: dict, st: str) -> None:
        """An idle session holds a lounge seat, any other state gives it back (the browser used to decide this alone)."""
        if st == "idle":
            self.lounge.take(o.get("b") or "", o["key"])
        else:
            self.lounge.release(o["key"])

    def _idle_start(self, o: dict, ended_at: dict[str, float]) -> float:
        """When this idle session's idle-home clock started: its last run's end, or the answer that woke it, if later."""
        since = ended_at.get(o["key"], o["idle_since"] if o["idle_since"] is not None else o["last"])
        ans = o.get("answered_at")
        return max(since, ans) if ans is not None else since

    def sweep(self) -> None:
        """Expire lingering terminal states (-> agent_idle after 60 s quiet),
        forget old finished runs so memory stays bounded, and send sessions
        home: those with nothing left, and the longest idle above the cap."""
        now = self.now()
        by_key = self._runs_by_key()
        for key in [k for k, e in self.errors.items()
                    if now - e["ended"] > ERROR_WINDOW_S or any(r["status"] in ACTIVE for r in by_key.get(k, ()))]:
            del self.errors[key]
            self.errors_rev += 1
        for k in [k for k, t in self._moved.items() if now - t > ERROR_WINDOW_S]:
            del self._moved[k]
        for k in [k for k, d in self._refused.items() if now - d["t"] > ERROR_WINDOW_S]:
            del self._refused[k]
        for k in [k for k, d in self._hidden.items() if now - d["t"] > ERROR_WINDOW_S]:
            del self._hidden[k]
        for o in list(self.occupants.values()):
            prev = o["state"]
            cur = self._refresh(o, by_key.get(o["key"], ()))
            if self.primed and prev in ("done", "error") and cur == "idle":
                self._emit({"type": "agent_idle", "agent": o["slug"], "text": "Heads to the lounge"}, o)
            elif self.primed and prev != "parked" and cur == "parked":
                self._emit({"type": "sync", "agent": o["slug"], "text": "Parked"}, o)   # a real crossing of the 24 h line
            if prev != cur and (prev in ("blocked", "parked") or cur in ("blocked", "parked")) and self.world is not None:
                self._settle(o, announce=True)   # the wait state may be one a rule reads (blocked <-> parked crosses here)
        for rid in [
            rid
            for rid, r in self.runs.items()
            if r["status"] not in ACTIVE
            and r["ended_mono"] is not None
            and now - r["ended_mono"] > HOME_AFTER_S
        ]:
            del self.runs[rid]
        live_keys = {_key(r) for r in self.runs.values()}
        for o in list(self.occupants.values()):
            if o["key"] not in live_keys and o["state"] not in ("blocked", "parked", "error") \
                    and now - max(o["last"], o["answered_at"] or 0) > HOME_AFTER_S:
                self._send_home(o)
        ended_at: dict[str, float] = {}
        for r in self.runs.values():
            if r["status"] not in ACTIVE and r["ended_mono"] is not None:
                k = _key(r)
                # the platform's end time when known (a poll that resumed late saw the run end long after it did)
                ended = min(r["ended_mono"], r["ended_ts"]) if r.get("ended_ts") else r["ended_mono"]
                ended_at[k] = max(ended_at.get(k, ended), ended)
        for o in list(self.occupants.values()):
            if o["state"] == "idle":
                since = self._idle_start(o, ended_at)
                if now - since > self.idle_home_s:
                    self._send_home(o)
        idle = sorted((o for o in self.occupants.values() if o["state"] == "idle"),
                      key=lambda o: (max(ended_at.get(o["key"], o["idle_since"] or now), o["answered_at"] or 0), o["arrival"]))
        per_agent: dict[str, list[dict]] = {}
        for o in idle:
            per_agent.setdefault(o["slug"], []).append(o)
        for group in per_agent.values():
            for o in group[: max(0, len(group) - IDLE_PER_AGENT_CAP)]:
                self._send_home(o, "Heads home")
        idle = [o for o in idle if o["key"] in self.occupants]
        for o in idle[: max(0, len(idle) - IDLE_CAP)]:
            self._send_home(o, "Heads home")
        self._admit_waiting()   # a forgotten run can change which occupant a row belongs to
        self._sync_queue()

    def prime(self) -> None:
        self.primed = True
        by_key = self._runs_by_key()
        for o in self.occupants.values():
            self._refresh(o, by_key.get(o["key"], ()))

    # ---------------------------------------------------------------- output

    def _emit(self, ev: dict, o: dict | None = None, target: dict | None = None) -> None:
        if o is None or ev["agent"] not in self.roster or (ev.get("target") and ev["target"] not in self.roster):
            return
        if ev.get("target") and target is None:
            return
        self.seq += 1
        ev["id"] = f"live-{self.seq}"
        ev["seq"] = self.seq
        ev["t_ms"] = 0
        ev["occ"], ev["stag"] = o["occ"], o["tag"]
        # The effect seed (confetti, sparks, smoke), fixed here before any view projection: each view numbers its own frames
        # (``live-N``), so an id-derived seed would differ between a full and a restricted viewer of the same event. It counts only
        # this occupant's own events, never the global sequence, so activity in a hidden building cannot move a visible seed.
        o["fxn"] = o.get("fxn", 0) + 1
        ev["fx"] = hashlib.sha256(f"{o['occ']}\0{ev['type']}\0{o['fxn']}".encode()).hexdigest()[:8]
        # Private stamps (leading underscore): where the occupant and the target stood when this happened. Only the per-view
        # projection (views.py) reads them, and it builds every outgoing event from a literal allowlist, so they never serialise.
        ev["_b"] = o.get("b")
        ev["_at"] = self.now()   # when it happened: office_list_agents tells an avatar still on its way from one seated
        if target is not None:
            ev["target_occ"], ev["target_stag"] = target["occ"], target["tag"]
            ev["_tb"] = target.get("b")
        if ev["type"] not in ("agent_home",):
            st = self._refresh(o)
            ev["state"] = st
            ev["runs"] = len(self._active_of(o["key"]))
            if st == "idle" and (sp := self.lounge.spot(o["key"])) is not None:
                ev["spot"] = sp   # the seat the browser draws this idle session in (lounge.py)
            if (wt := self.waiting.slot(o["key"])) is not None:
                ev["wait"] = wt   # the slot of a session a state rule sent to wait for a human (waiting.py)
        self.ring.append(ev)
        self._pending.append(ev)

    def rebase(self) -> None:
        """Start a new resume epoch without dropping state: used when the
        roster changed and subscribers get a replacement snapshot, so any
        cursor from before it (SSE Last-Event-ID or poll ``since``) gets that
        snapshot too instead of an empty delta list."""
        self.seq += 1
        self.base_seq = self.seq
        self.ring.clear()

    def drain(self) -> list[dict]:
        out, self._pending = self._pending, []
        return out

    def since(self, seq: int) -> list[dict] | None:
        """Deltas after ``seq`` if the ring still holds them all, else None."""
        if seq < self.base_seq or seq > self.seq:
            return None
        if seq == self.seq:
            return []
        if not self.ring or self.ring[0]["seq"] > seq + 1:
            return None
        return [e for e in self.ring if e["seq"] > seq]

    def stats(self) -> dict:
        active = [r for r in self.runs.values() if r["status"] in ACTIVE]
        return {
            "runs_active": len(active),
            "wakeups_armed": sum(1 for w in self.wakeups.values() if w["kind"] != "supervision"),
            "supervising": sum(1 for w in self.wakeups.values() if w["kind"] == "supervision"),
            "waiting_human": len(self._queue()),
            "waiting_overflow": self.queue_overflow,
            "present": len(self.occupants),
            "shipped": self.shipped,
        }

    def _occupant_view(self, o: dict) -> dict:
        n = len(self._active_of(o["key"]))
        return {
            "occ": o["occ"],
            "slug": o["slug"],
            "stag": o["tag"],
            "state": self.state_of(o),
            "runs": n,
            "task": o["task"] if n else "",
            "tool": o["tool"] if n else "",
            **({"b": o["b"], "f": o["f"]} if o.get("b") is not None else {}),
            **({"spot": sp} if (sp := self.lounge.spot(o["key"])) is not None and self.state_of(o) == "idle" else {}),
            **({"wait": wt} if (wt := self.waiting.slot(o["key"])) is not None else {}),
        }

    def snapshot(self) -> dict:
        agents = []
        for slug, rec in sorted(self.roster.items()):
            agents.append(
                {
                    "slug": slug,
                    "name": rec["name"],
                    "group": rec["group"],
                    "color": rec["color"],
                    "kind": rec["kind"],
                    **({"cli": rec["cli"]} if rec.get("cli") else {}),
                }
            )
        occupants = [self._occupant_view(o) for o in sorted(self.occupants.values(), key=lambda o: o["arrival"])
                     if o["slug"] in self.roster]
        return {
            "version": SNAPSHOT_VERSION,
            "seq": self.seq,
            "groups": sorted(self.groups.values(), key=lambda g: g["slug"]),
            "agents": agents,
            "occupants": occupants,
            "stats": self.stats(),
            "queue": [{k: v for k, v in e.items() if not k.startswith("_")} for e in self._queue()],
            "recent": [{k: v for k, v in e.items() if not k.startswith("_")} for e in list(self.ring)[-30:] if e["type"] != "queue"],
        }

    # ---------------------------------------------------------------- inspection (metadata only)

    def _who(self, slug: str) -> dict:
        rec = self.roster.get(slug) or {}
        return {"slug": slug, "name": rec.get("name") or slug, **({"cli": rec["cli"]} if rec.get("cli") else {})}

    def _run_view(self, r: dict) -> dict:
        start, end = parse_ts(r["started_at"]), parse_ts(r["ended_at"])
        active = r["status"] in ACTIVE
        duration = None
        if start is not None:
            duration = max(0, int((self.now() if active or end is None else end) - start))
        parent = self._parent(r)
        children = [c for c in self.runs.values() if c.get("parent_run_id") == r["id"]]
        phrase = STARTED_BY.get(r["initiator_kind"], STARTED_DEFAULT)
        return {
            "id": r["id"],
            "agent": self._who(r["agent"]),
            "status": r["status"],
            "started_at": r["started_at"],
            "ended_at": r["ended_at"],
            "duration_s": duration,
            "started_by": phrase.format(parent=parent["agent"] if parent else "another agent"),
            "task": task_label(r["target"]),
            "tools": list(r.get("tool_names", [])),
            "handed_off_from": ({"run_id": parent["id"], **self._who(parent["agent"])} if parent else None),
            "handed_off_to": [{"run_id": c["id"], **self._who(c["agent"])}
                              for c in sorted(children, key=lambda c: c["started_at"])][:10],
        }

    def _oldest_question(self, match) -> str:
        best = ""
        for q in self.questions.values():
            if q["agent"] in self.roster and match(q) and q["created_at"] and (not best or q["created_at"] < best):
                best = q["created_at"]
        return best

    def waiting_since_key(self, key: str) -> str:
        """ISO time the session's oldest still-open question was asked, or ''."""
        return self._oldest_question(lambda q: self._qkey(q) == key)

    def waiting_since(self, slug: str) -> str:
        """ISO time the agent's oldest still-open question was asked, or ''."""
        return self._oldest_question(lambda q: q["agent"] == slug)

    @property
    def workspace(self) -> str:
        """This building's workspace slug (the one the hub runs in)."""
        return self.workspace_slug or os.environ.get("AW_WORKSPACE", "").strip()

    def _answerable(self, q: dict, workspace: str) -> bool:
        # A stalled-flow escalation (marked upstream by sanitize) is not a question: nothing to answer, no reply box.
        # A card row (card_need_human) is raised by the board and carries no run (AP-MT stores run_id ""); AP-MT's office
        # routes accept that sentinel. Only an agent's own ask needs the run that asked it.
        if self.tenant_world:     # no building workspace to match: the question must carry its own (AP-MT checks the caller's membership)
            workspace = q.get("workspace") or ""
            return bool(workspace and workspace != "*" and not q.get("stalled") and (q.get("run_id") or q.get("kind") == "card"))
        return bool(workspace and not q.get("stalled") and (q.get("run_id") or q.get("kind") == "card")
                    and q.get("workspace") == workspace)

    def session_workspace(self, key: str) -> str:
        """The execution workspace of a session: its newest run's (a runless question stand-in ``q:<id>`` uses the question's). A session
        whose run the office no longer holds (an error older than ``HOME_AFTER_S``) uses the workspace its recorded error kept. '' = none."""
        if key.startswith("q:"):
            return (self.questions.get(key[2:]) or {}).get("workspace") or ""
        best = max((r for r in self.runs.values() if _key(r) == key), key=lambda r: (r.get("started_at") or "", r["id"]), default=None)
        return (best.get("workspace") if best else "") or (self.errors.get(key) or {}).get("workspace") or ""

    def oldest_question_id(self, *, slug: str | None = None, key: str | None = None) -> str:
        """Id of the oldest open question of this agent (or session), answerable or not. An id only: it names what a Dismiss
        would close when no reply box exists (a stalled flow, a row with no run)."""
        best = None
        for q in self.questions.values():
            if q["agent"] not in self.roster or (key is not None and self._qkey(q) != key) or (slug is not None and q["agent"] != slug):
                continue
            if best is None or q["created_at"] < best["created_at"]:
                best = q
        return best["id"] if best else ""

    def pending_question_id(self, *, slug: str | None = None, key: str | None = None, workspace: str = "") -> str:
        """Id of the oldest still-open question of this agent (or session) that
        can be answered from this building: bound to a run and to ``workspace``.
        An id only, never text. '' when there is none."""
        best = None
        for q in self.questions.values():
            if not self._answerable(q, workspace):
                continue
            if key is not None and self._qkey(q) != key:
                continue
            if slug is not None and q["agent"] != slug:
                continue
            if best is None or q["created_at"] < best["created_at"]:
                best = q
        return best["id"] if best else ""

    def _sessions(self, slug: str) -> list[dict]:
        out = []
        for o in self.occupants_of(slug):
            row = {"occ": o["occ"], "stag": o["tag"], "state": self.state_of(o)}
            ar = self.auto_retry_of(o["key"])
            if ar:
                row["auto_retry"] = ar
            if dp := self.dispatch_of(o["key"]):
                row["dispatch"] = dp
            out.append(row)
        return out

    def inspect_agent(self, slug: str) -> dict | None:
        rec = self.roster.get(slug)
        if rec is None:
            return None
        runs = sorted((r for r in self.runs.values() if r["agent"] == slug),
                      key=lambda r: r["started_at"], reverse=True)[:MAX_INSPECT_RUNS]
        gslug = rec.get("group", "")
        group = self.groups.get(gslug)
        sessions = self._sessions(slug)
        recent = sorted((d for d in self.departed.values() if d["slug"] == slug and d["key"] not in self.occupants
                         and d["occ"] == self.occ_id(d["key"])),
                        key=lambda d: d["left_at"], reverse=True)[:MAX_RECENT_SESSIONS]
        best = max((s["state"] for s in sessions), key=lambda s: STATE_RANK[s], default="idle")
        return {
            "slug": slug, "name": rec["name"], "kind": rec["kind"],
            **({"cli": rec["cli"]} if rec.get("cli") else {}),
            "group": ({"slug": gslug, "name": group["name"]} if group else None),
            "state": best,
            "sessions": sessions,
            "recent_sessions": [{"occ": d["occ"], "stag": d["tag"], "state": d["state"], "left_at": d["left_at"]} for d in recent],
            "waiting_since": self.waiting_since(slug),
            "question_id": self.pending_question_id(slug=slug, workspace=self.workspace) if self.waiting_since(slug) else "",
            "dismiss_id": self.oldest_question_id(slug=slug),
            "runs": [self._run_view(r) for r in runs],
        }

    def inspect_session(self, occ: str) -> dict | None:
        res = self.resolve_occ(occ)
        if res is None:
            return None
        o, present = res
        if not present:
            runs = sorted((r for r in self.runs.values() if _key(r) == o["key"]),
                          key=lambda r: r["started_at"], reverse=True)[:MAX_INSPECT_RUNS]
            return {"occ": o["occ"], "agent": self._who(o["slug"]), "stag": o["tag"], "present": False,
                    "state": "departed", "left_at": o.get("left_at"), "waiting_since": None, "question_id": "",
                    "runs": [self._run_view(r) for r in runs]}
        runs = sorted((r for r in self.runs.values() if _key(r) == o["key"]),
                      key=lambda r: r["started_at"], reverse=True)[:MAX_INSPECT_RUNS]
        return {
            "occ": o["occ"], "agent": self._who(o["slug"]), "stag": o["tag"], "present": True,
            "state": self.state_of(o),
            "waiting_since": self.waiting_since_key(o["key"]),
            "question_id": (self.pending_question_id(key=o["key"], workspace=self.workspace)
                            if self.waiting_since_key(o["key"]) else ""),
            "dismiss_id": self.oldest_question_id(key=o["key"]),
            "runs": [self._run_view(r) for r in runs],
            **({"auto_retry": ar} if (ar := self.auto_retry_of(o["key"])) else {}),
            **({"dispatch": dp} if (dp := self.dispatch_of(o["key"])) else {}),
        }

    def inspect_run(self, run_id: str) -> dict | None:
        r = self.runs.get(run_id)
        return self._run_view(r) if r else None

    def inspect_waiting(self) -> list[dict]:
        """Every entry of the waiting list: fresh first, then stale, oldest first. ``question_id`` only on a row that can be
        answered from this building (bound to a run and to this workspace); '' says there is no reply path."""
        out = []
        ws = self.workspace
        for e in self._entries():
            o = self.occupants.get(e["key"])
            if o is None:
                continue
            q = self.questions[e["qid"]]
            out.append({"agent": self._who(e["agent"]), "occ": o["occ"], "stag": o["tag"], "since": e["since"],
                        "kind": e["kind"], "stalled": bool(q.get("stalled")), "stale": e["stale"], "busy": e["busy"],
                        "question_id": e["qid"] if self._answerable(q, ws) else ""})
        return out


def task_label(target: str) -> str:
    """What the office calls a run's work: its Target slug, except Telegram
    chat targets (``tg-<workspace>-<chat id>``), which name a person's chat
    rather than a piece of work."""
    if target.startswith("tg-"):
        return "telegram-chat"
    return target


def _initial_state(row: dict) -> str:
    if row["initiator_kind"] in ("auto_compact", "pending_compact"):
        return "thinking"
    return "working"


def _terminal_state(status: str) -> str:
    return {"success": "done", "error": "error"}.get(status, "idle")


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()
