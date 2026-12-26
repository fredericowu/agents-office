"""Placement rules: which building and floor an occupant gets (design section 9). Pure: no IO, no clock.

``compile(doc)`` -> ``Compiled`` once per world version; ``resolve(compiled, ctx)`` decides one occupant;
``explain(compiled, ctx)`` does the same and keeps a per-rule trace.

A rule matches when every matcher it names matches (AND), always a FULL match, case sensitive. A matcher is
``{"glob": ...}`` or ``{"regex": ...}``. Unknown context (a missing or empty value) never matches, and evaluation
continues down the list: first match wins, no scoring. Regex runs on RE2 only; when it is not installed a regex
matcher never matches (the validator refuses to store one) and there is no fallback to ``re``. Globs run on a small
matcher of our own (``*``, ``?``, ``[...]``, one level of ``{a,b}``) that is linear in the input, so a pattern an
agent wrote cannot make it backtrack.
"""

from __future__ import annotations

import logging
from typing import Any

from .lounge import huddle_caps as lounge_huddles

log = logging.getLogger(__name__)

try:  # the only regex engine rules may use
    import re2 as _re2  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - depends on the image
    _re2 = None

CTX_KEYS = ("agent", "kind", "group", "workflow", "caller", "workspace", "state")
MAX_BRACE_ALTERNATIVES = 64
MAX_LINEAGE_HOPS = 16


# ---------------------------------------------------------------- globs
def _expand_braces(pat: str) -> list[str] | None:
    """``a{b,c}d`` -> ``["abd", "acd"]``. ``None`` when it would give more than MAX_BRACE_ALTERNATIVES or is unbalanced."""
    out = [""]
    i = 0
    while i < len(pat):
        ch = pat[i]
        if ch == "\\" and i + 1 < len(pat):
            out = [o + pat[i:i + 2] for o in out]
            i += 2
        elif ch == "{":
            j = pat.find("}", i)
            if j < 0:
                return None
            alts = pat[i + 1:j].split(",")
            if len(out) * len(alts) > MAX_BRACE_ALTERNATIVES:
                return None
            out = [o + a for o in out for a in alts]
            i = j + 1
        elif ch == "}":
            return None
        else:
            out = [o + ch for o in out]
            i += 1
    return out


def _tokens(pat: str) -> list[tuple] | None:
    """A brace-free glob -> tokens: ``("lit", c)``, ``("any",)``, ``("star",)``, ``("cls", negated, set, ranges)``."""
    out: list[tuple] = []
    i = 0
    while i < len(pat):
        ch = pat[i]
        if ch == "\\" and i + 1 < len(pat):
            out.append(("lit", pat[i + 1]))
            i += 2
        elif ch == "*":
            if not out or out[-1] != ("star",):
                out.append(("star",))
            i += 1
        elif ch == "?":
            out.append(("any",))
            i += 1
        elif ch == "[":
            j = i + 1
            neg = j < len(pat) and pat[j] in "!^"
            if neg:
                j += 1
            start, chars, ranges = j, set(), []
            while j < len(pat) and (pat[j] != "]" or j == start):
                if j + 2 < len(pat) and pat[j + 1] == "-" and pat[j + 2] != "]":
                    ranges.append((pat[j], pat[j + 2]))
                    j += 3
                else:
                    chars.add(pat[j])
                    j += 1
            if j >= len(pat):
                return None
            out.append(("cls", neg, frozenset(chars), tuple(ranges)))
            i = j + 1
        else:
            out.append(("lit", ch))
            i += 1
    return out


def _one(tok: tuple, c: str) -> bool:
    kind = tok[0]
    if kind == "lit":
        return tok[1] == c
    if kind == "any":
        return True
    hit = c in tok[2] or any(lo <= c <= hi for lo, hi in tok[3])
    return hit != tok[1]


def _glob_match(tokens: list[tuple], s: str) -> bool:
    """Full match with the classic two-pointer star backtrack: O(len(s) * len(tokens)), never exponential."""
    t = i = 0
    star_t = star_i = -1
    while i < len(s):
        if t < len(tokens) and tokens[t][0] != "star" and _one(tokens[t], s[i]):
            t += 1
            i += 1
        elif t < len(tokens) and tokens[t][0] == "star":
            star_t, star_i = t, i
            t += 1
        elif star_t >= 0:
            star_i += 1
            i = star_i
            t = star_t + 1
        else:
            return False
    while t < len(tokens) and tokens[t][0] == "star":
        t += 1
    return t == len(tokens)


class Matcher:
    """One compiled matcher. ``ok`` is False when it can never match (RE2 missing, a pattern that does not compile)."""

    __slots__ = ("kind", "pattern", "ok", "_alts", "_re")

    def __init__(self, spec: dict):
        self.kind, self.pattern = next(iter(spec.items()))
        self.ok, self._alts, self._re = True, [], None
        if self.kind == "glob":
            alts = _expand_braces(self.pattern)
            toks = [_tokens(a) for a in alts] if alts is not None else [None]
            if any(t is None for t in toks):
                self.ok = False
            else:
                self._alts = toks
        elif _re2 is None:
            self.ok = False
        else:
            try:
                self._re = _re2.compile(self.pattern)
            except Exception:  # noqa: BLE001 - RE2 raises its own error type
                self.ok = False

    def match(self, value: Any) -> bool:
        if not self.ok or not isinstance(value, str) or not value:
            return False
        if self.kind == "glob":
            return any(_glob_match(t, value) for t in self._alts)
        return self._re.fullmatch(value) is not None


# ---------------------------------------------------------------- compile / resolve
class Rule:
    __slots__ = ("id", "name", "enabled", "matchers", "place", "waiting")

    def __init__(self, raw: dict):
        self.id = raw["id"]
        self.name = raw.get("name") or raw["id"]
        self.enabled = raw.get("enabled", True) is not False
        self.matchers = {k: (v if k in ("kind", "state") else Matcher(v)) for k, v in raw["match"].items()}
        self.place = dict(raw["place"])
        self.waiting = "state" in raw["match"]   # a hit from a state rule hands the occupant a waiting slot

    def failed(self, ctx: dict) -> list[str]:
        """The matchers that do not match this context, in the rule's own order."""
        bad = []
        for k, m in self.matchers.items():
            v = ctx.get(k)
            if k == "kind":
                if not (isinstance(v, str) and v == m):
                    bad.append(k)
            elif k == "state":   # an enum list, membership: a context with no state never matches
                if not (isinstance(v, str) and isinstance(m, (list, tuple)) and v in m):
                    bad.append(k)
            elif not m.match(v):
                bad.append(k)
        return bad


class Compiled:
    """One world version, ready to resolve contexts. Immutable after ``compile``."""

    __slots__ = ("rules", "fallback", "first_building", "buildings", "sealed", "uses_lineage", "huddles", "uses_state", "behavior", "geom")

    def __init__(self, doc: dict):
        self.rules = [Rule(r) for r in doc.get("rules", []) if isinstance(r, dict) and isinstance(r.get("match"), dict)
                      and isinstance(r.get("place"), dict) and isinstance(r.get("id"), str)]
        self.fallback = dict(doc.get("fallback") or {"mode": "auto"})
        blds = [b for b in doc.get("buildings", []) if isinstance(b, dict) and isinstance(b.get("id"), str)]
        self.buildings = {b["id"]: [f["id"] for f in b.get("floors", []) if isinstance(f, dict) and "id" in f] for b in blds}
        # A building of an area seats only that area's workspace (``sealed``: building -> workspace; "" = an area that names nobody, so nobody).
        areas = doc.get("areas") if isinstance(doc.get("areas"), dict) else {}
        def _area_ws(b: dict) -> str:
            a = areas.get(b["area"]) if isinstance(b["area"], str) else None
            return (a.get("workspace") or "") if isinstance(a, dict) and isinstance(a.get("workspace"), str) else ""
        self.sealed = {b["id"]: _area_ws(b) for b in blds if "area" in b}
        commons = [b["id"] for b in blds if b["id"] not in self.sealed]
        self.first_building = (commons or [b["id"] for b in blds] or [""])[0]   # the auto fallback is the first COMMONS building
        from . import world as world_mod   # late: world.py imports this module
        self.behavior = world_mod.resolve_behavior(doc)   # the tenant's pace, lounge and talk numbers, resolved: the reducer and the ambient plan read this, never a constant
        from . import seating   # late, like world_mod: where avatars stand (office_list_agents) comes from the same document
        try:
            self.geom = seating.geometry(doc)
        except Exception:  # noqa: BLE001 - a document the layout cannot read must never stop the world from compiling: rows say drawn_by_browser
            log.warning("seating geometry failed; tiles fall back to drawn_by_browser", exc_info=True)
            self.geom = None
        self.huddles = lounge_huddles(doc)   # seats per roof huddle of each building: the lounge allocator reads it
        # does any live rule read the ancestors of a run? the hub only fetches missing ones when this is true
        self.uses_lineage = any(r.enabled and ("workflow" in r.matchers or "caller" in r.matchers) for r in self.rules)
        # does any live rule read the wait state? when false the reducer skips the wait re-settle entirely
        self.uses_state = any(r.enabled and "state" in r.matchers for r in self.rules)


def compile(doc: dict) -> Compiled:  # noqa: A001 - the module's public name (design section 9)
    return Compiled(doc)


def _auto(c: Compiled) -> dict:
    return {"building": c.first_building, "floor": "", "rule": None, "via": "auto"}


def allowed(c: Compiled, building: str, ctx: dict) -> bool:
    """The placement guard: a building of an area seats only sessions whose execution workspace is the area's. Everything else
    (a session of another workspace, one with no workspace at all) is never seated there, whatever a rule says."""
    if building not in c.sealed:
        return True
    ws = c.sealed[building]
    return bool(ws) and ctx.get("workspace") == ws


def _fallback(c: Compiled) -> dict:
    fb = c.fallback
    if fb.get("mode") == "floor" and fb.get("building") in c.buildings and fb.get("building") not in c.sealed and fb.get("floor") in c.buildings[fb["building"]]:
        return {"building": fb["building"], "floor": fb["floor"], "rule": None, "via": "fallback"}
    return _auto(c)


def _placed(c: Compiled, rule: Rule, ctx: dict) -> dict | None:
    b, f = rule.place.get("building"), rule.place.get("floor", "")
    if b not in c.buildings or (f and f not in c.buildings[b]):
        return None  # a rule that points nowhere (a stale document) is skipped
    if not allowed(c, b, ctx):
        return None  # the guard: the rule falls through to the next one, and finally to the fallback
    hit = {"building": b, "floor": f, "rule": rule.id, "via": "rule"}
    if rule.waiting:
        hit["waiting"] = True
    return hit


def resolve(c: Compiled, ctx: dict) -> dict:
    """``{building, floor, rule, via}``. ``floor`` is "" when only the building is decided: the group layout picks the floor."""
    for r in c.rules:
        if r.enabled and not r.failed(ctx):
            hit = _placed(c, r, ctx)
            if hit is not None:
                return hit
    return _fallback(c)


def explain(c: Compiled, ctx: dict) -> dict:
    """The decision plus a trace of every rule: whether it is enabled, whether it matched, which matchers failed."""
    trace, result = [], None
    for r in c.rules:
        failed = r.failed(ctx) if r.enabled else []
        matched = r.enabled and not failed
        entry = {"rule": r.id, "enabled": r.enabled, "matched": matched, "failed": failed}
        if matched and result is None:
            result = _placed(c, r, ctx)
            entry["won"] = result is not None
            if result is None and r.place.get("building") in c.sealed and not allowed(c, r.place["building"], ctx):
                entry["guarded"] = True   # it matched, but the building belongs to another area
        trace.append(entry)
    return {**(result or _fallback(c)), "trace": trace}


def context(raw: dict) -> dict:
    """Keep only the known keys, as plain strings (unknown or non-string values are dropped)."""
    return {k: raw[k] for k in CTX_KEYS if isinstance(raw.get(k), str) and raw[k]}
