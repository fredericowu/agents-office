"""The world as one document, ``world_and_rules.json``: format, validator, seed, versions.

The document holds town, defaults, catalogues, buildings, floors, objects, rules and a fallback (design
``office-world-spec-v3``, section 5). This module owns four things and nothing else:

* ``validate`` - strict, whole-document, with JSON paths. Errors refuse a write; warnings never do.
* ``seed_doc`` / ``core_catalogue`` - today's tower as data, read from ``frontend/``. With nothing stored a tenant
  reads the seed at version 0; the first accepted change stores seed-plus-change as version 1.
* ``MemoryStore`` / ``DbStore`` - one row per tenant (the live world) plus one row per version, written together in
  one transaction. The key is the tenant alone and nothing here ever reads another one.
* ``canonical`` - the form two documents are compared in: a change that changes nothing writes nothing.

There is no route, tool or drawing code here. The caller passes the tenant of its credential on every call; an empty
tenant is refused with ``unavailable`` and nothing is read or stored.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import math
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import models, placement, shapes
from .static import bundled_dir

log = logging.getLogger("agents_office.world")

FRONTEND = bundled_dir()
SEED_PATH = FRONTEND / "world_and_rules.json"
CORE_PATH = FRONTEND / "catalogues" / "core.json"
DOC_VERSION = 5
READABLE_VERSIONS = (4, 5)   # a v4 document is a valid v5 document with no areas; the store writes DOC_VERSION

# Caps live in code, never in the file: a document that could raise its own caps has none.
CAPS = {
    "document_bytes": 1_000_000,
    "buildings": 8,
    "areas": 16,
    "floors_per_building": 15,
    "office_floors": 12,
    "floor_height_min": 4.8,
    "floor_height_max": 19.2,
    "building_height": 160,
    "objects_per_floor": 400,
    "objects_per_world": 6000,
    "parts": 64,
    "instances": 30_000,
    "special_materials": 64,
    "text_parts": 200,
    "catalogues": 16,
    "assets": 100,
    "types_per_catalogue": 200,
    "templates_per_catalogue": 50,
    "template_objects": 400,
    "rules": 200,
    "town_objects": 400,
    "text_lines": 60,
}
KEEP_UNPINNED = 200      # versions kept besides the pinned ones
MAX_PINNED = 50
TOL = 0.001
AT_MAX = 2000.0          # a building stands within this of the town origin
ROOF_MARGIN = 2.0        # a roof object may stand this far past the footprint
ROOF_MAX_TOP = 12.0
KEEP_OUT_WEST = 6.5      # elevator core and its lobby, from the west edge of an indoor floor
KEEP_OUT_FRONT = 3.6     # the front aisle, from the front edge
LOW_CLEARANCE = 0.8

BUILTIN_DEFAULTS = {"floor_height": 6.4, "footprint": {"w": 44, "d": 26}, "wall": "#fbe8d0", "floor": "#f6dcc4", "building_gap": 30}
PART_SIZE_MAX = 700.0   # a part's side: the town's ground plates are 640 wide, its tallest city block 96
OPS_BOARDS = ("incidents", "health", "traffic", "tools")   # the `board` prop of an ops_board / ops_watcher fixture (frontend/ops.js draws them)
FIXTURES = ("server_rack", "glossy_car", "dj_booth", "ops_board", "ops_watcher")   # the drawing code's own fixtures: custom types and assets may name one of these, nothing else

# Resolved values of the v4 blocks a document may leave out. They equal what ``frontend/app.js`` has drawn and simulated so far (design
# ``office-blank-boot-v1``, section 5: a missing ``behavior`` key or ``shell.style`` takes today's value), so the structure answer carries
# them resolved and the browser holds no fallback numbers of its own.
SMALL_TALK = ["Nice view up here", "Coffee is good today", "How is your day going?", "Did you see the sunset?", "Quiet round, huh?",
              "Love this breeze", "Almost the weekend", "Need a refill?", "Great spot, this", "Long day, right?",
              "Have you tried the espresso?", "Lovely evening"]
REACTIONS = ["Ha, true!", "Mm-hm", "Right?", "Same here", "Ha!", "Totally"]
BEHAVIOR_DEFAULTS = {
    "walk_speed": 10, "lift_speed": 2.8, "idle_home_min": 25,
    "lounge": {"sizes": [2, 3, 2, 4, 2, 3], "ring": 0.85, "gap": 1.2},
    "talk": {"lines": SMALL_TALK, "reactions": REACTIONS, "turn_ms": 3800},
    "standing": {"dx": 1.6, "dz": 1.7},
}
SHELL_STYLES = ("sunset-deco", "open")
SHELL_DEFAULTS = {
    "band": False, "sign": None, "style": "sunset-deco", "floor_signs": True,
    "colors": {"wall": "#ffc2d6", "trim": ["#ff4fa3", "#2ee6d6"], "fin": "#fff4ea", "glass": "#bfe6ff"},
}
SKY_MODES = ("cycle", "golden", "dusk")
PALETTE_COLORS = ("sky0", "sky1", "sky2", "sun", "sunEdge", "sea0", "sea1", "city", "win", "leaf", "trunk", "ground", "walk", "light",
                  "hemiS", "hemiG", "fog", "wall")
PALETTE_NUMBERS = ("shade", "neon", "lightI", "hemiI")
TOWN_BLOCKS = ("ground", "sky", "water", "traffic", "objects")   # what ``v3_to_v4`` writes from the seed

ASSET_NS = "@asset"     # a type ref ``@asset/<id>`` (not a valid catalogue slug, so no saved world can collide) names an entry of the world's own ``assets`` library
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
WORKSPACE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")   # an execution workspace slug as the platform names it
TYPE_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
PARAM = re.compile(r"^[a-z][a-z0-9_]{0,15}$")
COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
FLOOR_KINDS = ("basement", "lobby", "office", "roof")
GIVES = ("seat", "idle", "spot")
MATCHERS = ("agent", "kind", "group", "workflow", "caller", "workspace", "state")
WAIT_STATES = ("blocked", "parked")
SCENES = ("sunset-coast", "plain")
MAX_PATTERN = 200
MAX_PARAMS = 16
MAX_TAGS = 8

try:  # RE2 is the only regex engine rules may use; without it regex matchers are refused (there is no fallback to ``re``)
    import re2 as _re2  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - depends on the image
    _re2 = None


class WorldError(Exception):
    """A refused call. ``code``: invalid, limit, conflict, not_found, not_stored, unavailable."""

    def __init__(self, code: str, message: str = "", errors: list[dict] | None = None, rev: int | None = None):
        super().__init__(message or code)
        self.code = code
        self.errors = errors or []
        self.rev = rev

    def as_dict(self) -> dict:
        return {"ok": False, "code": self.code, "message": str(self), "errors": self.errors, "rev": self.rev}


class StoreUnavailable(WorldError):
    def __init__(self, message: str = "store failed"):
        super().__init__("unavailable", message)


# ---------------------------------------------------------------- seed, core catalogue, canonical form
_cache: dict[str, Any] = {}


def _load(path: Path) -> Any:
    key = str(path)
    if key not in _cache:
        _cache[key] = json.loads(path.read_text(encoding="utf-8"))
    return _cache[key]


def configure(seed_path: Path | str, core_path: Path | str | None = None) -> None:
    """Point the seed (and optionally the core catalogue) at other files and drop every cached read.

    Without a call the module defaults (the bundled ``frontend/`` files) are served. ``core_path=None`` leaves the
    catalogue path as it is."""
    global SEED_PATH, CORE_PATH
    SEED_PATH = Path(seed_path)
    if core_path is not None:
        CORE_PATH = Path(core_path)
    _cache.clear()


def seed_doc() -> dict:
    """A fresh copy of the seed: today's tower, version 0 for every tenant that never edited."""
    return copy.deepcopy(_load(SEED_PATH))


def core_catalogue() -> dict:
    """The read-only built-in catalogue (``types`` and ``templates``). Never copied into a world file."""
    return _load(CORE_PATH)


def canonical(doc: Any) -> str:
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


# ---------------------------------------------------------------- the validator
class Report:
    def __init__(self) -> None:
        self.errors: list[dict] = []
        self.warnings: list[dict] = []
        self.cost = shapes.Cost()

    @property
    def ok(self) -> bool:
        return not self.errors

    def err(self, path: str, message: str, kind: str = "invalid") -> None:
        self.errors.append({"path": path, "message": message, "kind": kind})

    def warn(self, code: str, path: str, message: str) -> None:
        self.warnings.append({"code": code, "path": path, "message": message})

    @property
    def code(self) -> str:
        return "limit" if any(e["kind"] == "limit" for e in self.errors) else "invalid"

    def result(self) -> dict:
        return {"valid": self.ok, "errors": self.errors, "warnings": self.warnings, "cost": self.cost.as_dict()}


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _one_decimal(v: float) -> bool:
    return abs(v * 10 - round(v * 10)) < 1e-6


def _legacy_text_clean(v: str) -> bool:
    """The text rule every world document was validated with before the tower-name hardening: trimmed, non-empty,
    no Cc/Cs/Zl/Zp. Deliberately NOT ``tower.clean_tower_name``: a stored world holding U+200D or ``<`` must stay valid."""
    return bool(v) and v == v.strip() and not any(unicodedata.category(ch) in ("Cc", "Cs", "Zl", "Zp") for ch in v)


def _text_ok(v: Any, lo: int = 1, hi: int = 40) -> bool:
    return isinstance(v, str) and lo <= len(v) <= hi and _legacy_text_clean(v)


def _keys(obj: Any, path: str, required: tuple, optional: tuple, rep: Report) -> bool:
    """Shape check shared by every object-like node: a dict, no unknown key, every required key present."""
    if not isinstance(obj, dict):
        rep.err(path, "must be an object")
        return False
    good = True
    for k in obj:
        if k not in required and k not in optional:
            rep.err(f"{path}.{k}" if path else k, "unknown key")
            good = False
    for k in required:
        if k not in obj:
            rep.err(f"{path}.{k}" if path else k, "required")
            good = False
    return good


def _check_pattern(m: Any, path: str, rep: Report) -> None:
    if not _keys(m, path, (), ("glob", "regex"), rep):
        return
    if len(m) != 1:
        rep.err(path, "give exactly one of glob and regex")
        return
    kind, pat = next(iter(m.items()))
    if not isinstance(pat, str) or not 1 <= len(pat) <= MAX_PATTERN:
        rep.err(f"{path}.{kind}", f"must be 1 to {MAX_PATTERN} characters")
        return
    if kind == "glob":
        depth = 0
        for ch in pat:
            depth += (ch == "{") - (ch == "}")
            if depth < 0 or depth > 1:
                break
        if depth != 0 or pat.count("[") != pat.count("]"):
            rep.err(f"{path}.glob", "unbalanced braces or brackets")
        elif placement.Matcher({"glob": pat}).ok is False:
            rep.err(f"{path}.glob", f"at most {placement.MAX_BRACE_ALTERNATIVES} alternatives from braces, and well formed")
    elif _re2 is None:
        rep.err(f"{path}.regex", "regex matchers need RE2, which is not installed here; use glob")
    else:
        try:
            _re2.compile(pat)
        except Exception:  # noqa: BLE001 - RE2 raises its own error type
            rep.err(f"{path}.regex", "does not compile")


class _Ctx:
    """What the checks of one document share: defaults, the type lookup, running totals."""

    def __init__(self, doc: dict, rep: Report) -> None:
        self.rep = rep
        d = dict(BUILTIN_DEFAULTS)
        if isinstance(doc.get("defaults"), dict):
            d.update({k: v for k, v in doc["defaults"].items() if k in BUILTIN_DEFAULTS})
        # a malformed default is reported by _check_defaults; the geometry pass uses the built-in one meanwhile
        fp = d.get("footprint")
        if not (isinstance(fp, dict) and _is_num(fp.get("w")) and _is_num(fp.get("d"))):
            d["footprint"] = BUILTIN_DEFAULTS["footprint"]
        if not _is_num(d.get("floor_height")):
            d["floor_height"] = BUILTIN_DEFAULTS["floor_height"]
        if not _is_num(d.get("building_gap")):
            d["building_gap"] = BUILTIN_DEFAULTS["building_gap"]
        self.defaults = d
        self.bad_types: set = set()   # (catalogue, name) of custom types that failed their own checks
        self.core = core_catalogue()["types"]
        cats = doc.get("catalogues")
        self.custom = cats if isinstance(cats, dict) else {}
        assets = doc.get("assets")
        self.assets = assets if isinstance(assets, dict) else {}
        areas = doc.get("areas")
        self.areas = areas if isinstance(areas, dict) else {}
        self.objects_total = 0
        self.dj = 0
        self.over = set()   # caps already reported once

    def type_of(self, ref: Any) -> dict | None:
        if not isinstance(ref, str) or ref.count("/") != 1:
            return None
        cat, name = ref.split("/")
        if cat == "core":
            return self.core.get(name)
        if cat == ASSET_NS:
            a = self.assets.get(name)
            return a if isinstance(a, dict) and (ASSET_NS, name) not in self.bad_types else None
        types = (self.custom.get(cat) or {}).get("types") if isinstance(self.custom.get(cat), dict) else None
        t = types.get(name) if isinstance(types, dict) else None
        return t if isinstance(t, dict) and (cat, name) not in self.bad_types else None


def _check_part(part: Any, path: str, params: dict | None, rep: Report) -> bool:
    if not _keys(part, path, ("p", "at", "size", "color"), ("rot", "glow", "opacity", "fx", "text"), rep):
        return False
    ok = True
    p = part["p"]
    if p not in shapes.PRIMITIVES:
        rep.err(f"{path}.p", f"must be one of {', '.join(shapes.PRIMITIVES)}")
        return False
    at = part["at"]
    if not (isinstance(at, list) and len(at) == 3 and all(_is_num(v) and abs(v) <= 500 for v in at)):
        rep.err(f"{path}.at", "must be [x, y, z], numbers within 500")
        ok = False
    n = 2 if p == "text" else 3
    size = part["size"]
    if not (isinstance(size, list) and len(size) == n and all(_is_num(v) and 0.02 <= v <= PART_SIZE_MAX for v in size)):
        rep.err(f"{path}.size", f"must be {n} numbers from 0.02 to {PART_SIZE_MAX:g}")
        ok = False
    if "rot" in part:
        rot = part["rot"]
        if not (isinstance(rot, list) and len(rot) == 3 and all(_is_num(v) and -360 <= v <= 360 for v in rot)):
            rep.err(f"{path}.rot", "must be [rx, ry, rz] in degrees, within 360")
            ok = False
    color = part["color"]
    if isinstance(color, str) and color.startswith("$"):
        if params is None or color[1:] not in params:
            rep.err(f"{path}.color", f"{color} is not a param of this type")
            ok = False
    elif not (isinstance(color, str) and COLOR.match(color)):
        rep.err(f"{path}.color", "must be #rrggbb or $param")
        ok = False
    if "glow" in part and not (_is_num(part["glow"]) and 0 <= part["glow"] <= 1):
        rep.err(f"{path}.glow", "must be 0 to 1")
        ok = False
    if "opacity" in part and not (_is_num(part["opacity"]) and 0.2 <= part["opacity"] <= 1):
        rep.err(f"{path}.opacity", "must be 0.2 to 1")
        ok = False
    if part.get("fx") not in (None, *shapes.FX):
        rep.err(f"{path}.fx", f"must be null or one of {', '.join(shapes.FX)}")
        ok = False
    if p == "text":
        if not _text_ok(part.get("text")):
            rep.err(f"{path}.text", "text parts need 1 to 40 characters of plain text")
            ok = False
    elif "text" in part:
        rep.err(f"{path}.text", "only text parts carry text")
        ok = False
    return ok


def _check_parts(parts: Any, path: str, params: dict | None, rep: Report, *, minimum: int = 1) -> bool:
    if not isinstance(parts, list):
        rep.err(path, "must be a list of parts")
        return False
    if len(parts) > CAPS["parts"]:
        rep.err(path, f"at most {CAPS['parts']} parts", "limit")
        return False
    if len(parts) < minimum:
        rep.err(path, f"at least {minimum} part")
        return False
    ok = True
    for i, part in enumerate(parts):
        ok = _check_part(part, f"{path}[{i}]", params, rep) and ok
    return ok


def _check_type(t: Any, path: str, rep: Report, *, core: bool = False, asset: bool = False) -> bool:
    """Check one type (or one asset, which is a type plus library metadata); True when it is sound enough to expand."""
    before = len(rep.errors)
    optional = ("gives", "params", "seats", "fixture") + (("name", "description", "tags", "version", "model", "license") if asset else ())
    if not _keys(t, path, ("parts",), optional, rep):
        return False
    params = t.get("params", {})
    if not (isinstance(params, dict) and len(params) <= MAX_PARAMS
            and all(PARAM.match(k) and isinstance(v, str) and COLOR.match(v) for k, v in params.items())):
        rep.err(f"{path}.params", f"at most {MAX_PARAMS} names, each lower-case, with a #rrggbb default")
        params = {}
    _check_parts(t["parts"], f"{path}.parts", params, rep, minimum=0 if core else 1)
    gives = t.get("gives")
    if gives is not None and gives not in GIVES:
        rep.err(f"{path}.gives", f"must be one of {', '.join(GIVES)}")
    seats = t.get("seats")
    if gives == "idle":
        if not (isinstance(seats, int) and not isinstance(seats, bool) and 1 <= seats <= 4):
            rep.err(f"{path}.seats", "an idle type needs seats from 1 to 4")
    elif seats is not None:
        rep.err(f"{path}.seats", "only an idle type has seats")
    if "fixture" in t and not (isinstance(t["fixture"], str) and (core or t["fixture"] in FIXTURES)):
        rep.err(f"{path}.fixture", "must be text" if core else f"must be one of {', '.join(FIXTURES)}")
    if t.get("fixture") == "ops_watcher" and gives is not None:
        rep.err(f"{path}.gives", "an ops_watcher is scenery: it gives no seat, spot, idle point or huddle")
    if asset:
        if "name" in t and not _text_ok(t["name"], 1, 60):
            rep.err(f"{path}.name", "1 to 60 characters of plain text")
        if "description" in t and not _text_ok(t["description"], 1, 300):
            rep.err(f"{path}.description", "1 to 300 characters of plain text")
        tags = t.get("tags", [])
        if not (isinstance(tags, list) and len(tags) <= MAX_TAGS and len(set(map(str, tags))) == len(tags)
                and all(isinstance(x, str) and TYPE_NAME.fullmatch(x) for x in tags)):
            rep.err(f"{path}.tags", f"at most {MAX_TAGS} distinct lower-case tags")
        v = t.get("version", 1)
        if not (isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 1_000_000):
            rep.err(f"{path}.version", "a whole number from 1")
        if ("model" in t) != ("license" in t):
            rep.err(f"{path}.license" if "model" in t else f"{path}.model", "a model and its licence come together")
        if "model" in t:
            errs: list[tuple[str, str]] = []
            models.check_model_ref(t["model"], f"{path}.model", errs)
            try:
                if "license" in t and models.check_license(t["license"]) != t["license"]:
                    errs.append((f"{path}.license", "not in its clean form"))
            except models.ModelError as e:
                errs.append((f"{path}.{e.path}" if e.path != "license" else f"{path}.license", str(e)))
            for pth, msg in errs:
                rep.err(pth, msg)
    return len(rep.errors) == before


def _check_object(obj: Any, path: str, ctx: _Ctx) -> tuple[dict | None, list[dict]] | None:
    """Shape and references of one object. Returns its (type, primitives), or None when it cannot be expanded."""
    rep = ctx.rep
    if not _keys(obj, path, ("id", "x", "z"), ("type", "shape", "y", "rot", "scale", "props"), rep):
        return None
    ok = True
    if not (isinstance(obj["id"], str) and SLUG.match(obj["id"])):
        rep.err(f"{path}.id", "must match ^[a-z0-9][a-z0-9-]{0,31}$")
        ok = False
    for axis in ("x", "z"):
        v = obj[axis]
        if not (_is_num(v) and abs(v) <= 500 and _one_decimal(v)):
            rep.err(f"{path}.{axis}", "must be a number with at most one decimal, within 500")
            ok = False
    if "y" in obj and not (_is_num(obj["y"]) and abs(obj["y"]) <= 500):
        rep.err(f"{path}.y", "must be a number")
        ok = False
    if "rot" in obj and not (isinstance(obj["rot"], int) and not isinstance(obj["rot"], bool) and 0 <= obj["rot"] <= 359):
        rep.err(f"{path}.rot", "must be an integer from 0 to 359")
        ok = False
    if "scale" in obj and not (_is_num(obj["scale"]) and 0.25 <= obj["scale"] <= 4):
        rep.err(f"{path}.scale", "must be 0.25 to 4")
        ok = False
    if ("type" in obj) == ("shape" in obj):
        rep.err(path, "give exactly one of type and shape")
        return None
    t = None
    if "type" in obj:
        t = ctx.type_of(obj["type"])
        if t is None:
            rep.err(f"{path}.type", "unknown catalogue or type")
            return None
        props = obj.get("props", {})
        params = t.get("params", {})
        if not isinstance(props, dict):
            rep.err(f"{path}.props", "must be an object")
            return None
        if t.get("fixture") in ("ops_board", "ops_watcher"):     # its one prop is a board name, not a colour
            board = props.get("board")
            if board not in OPS_BOARDS or set(props) != {"board"}:
                rep.err(f"{path}.props.board", f"an {t.get('fixture')} needs board: one of {', '.join(OPS_BOARDS)}")
                return None
            props = {}
        for k, v in props.items():
            if k not in params:
                rep.err(f"{path}.props.{k}", "the type declares no such param")
                ok = False
            elif not (isinstance(v, str) and COLOR.match(v)):
                rep.err(f"{path}.props.{k}", "must be #rrggbb")
                ok = False
    else:
        if "props" in obj:
            rep.err(f"{path}.props", "not allowed with a shape")
            ok = False
        ok = _check_parts(obj["shape"], f"{path}.shape", None, rep) and ok
    if not ok:
        return None
    return t, shapes.expand_object(obj, t)


def _check_assets(assets: Any, ctx: _Ctx) -> None:
    """The per-tenant asset library: one definition per object kind, objects reference it as ``@asset/<id>``."""
    rep = ctx.rep
    if not isinstance(assets, dict):
        rep.err("assets", "must be an object")
        return
    if len(assets) > CAPS["assets"]:
        rep.err("assets", f"at most {CAPS['assets']} assets", "limit")
    for aid, a in assets.items():
        path = f"assets.{aid}"
        if not TYPE_NAME.fullmatch(aid):
            rep.err(path, "an asset id is lower-case letters, digits, - and _")
            ctx.bad_types.add((ASSET_NS, aid))
        elif not _check_type(a, path, rep, asset=True):
            ctx.bad_types.add((ASSET_NS, aid))


def _check_catalogues(cats: Any, ctx: _Ctx) -> None:
    rep = ctx.rep
    if not isinstance(cats, dict):
        rep.err("catalogues", "must be an object")
        return
    if len(cats) > CAPS["catalogues"]:
        rep.err("catalogues", f"at most {CAPS['catalogues']} catalogues", "limit")
    pending: list[tuple[str, dict]] = []   # templates are checked once every catalogue's types are known
    for name, cat in cats.items():
        path = f"catalogues.{name}"
        if not SLUG.match(name) or name == "core":
            rep.err(path, "a catalogue name is a slug and 'core' is reserved")
            continue
        if not _keys(cat, path, (), ("types", "templates"), rep):
            continue
        types, templates = cat.get("types", {}), cat.get("templates", {})
        if not isinstance(types, dict) or not isinstance(templates, dict):
            rep.err(path, "types and templates must be objects")
            continue
        if len(types) > CAPS["types_per_catalogue"]:
            rep.err(f"{path}.types", f"at most {CAPS['types_per_catalogue']} types", "limit")
        if len(templates) > CAPS["templates_per_catalogue"]:
            rep.err(f"{path}.templates", f"at most {CAPS['templates_per_catalogue']} templates", "limit")
        for tname, t in types.items():
            if not TYPE_NAME.match(tname):
                rep.err(f"{path}.types.{tname}", "a type name is lower-case letters, digits, - and _")
                ctx.bad_types.add((name, tname))
                continue
            if not _check_type(t, f"{path}.types.{tname}", rep):
                ctx.bad_types.add((name, tname))
        pending.append((name, templates))
    for name, templates in pending:
        path = f"catalogues.{name}"
        for tname, objs in templates.items():
            tpath = f"{path}.templates.{tname}"
            if not TYPE_NAME.match(tname):
                rep.err(tpath, "a template name is lower-case letters, digits, - and _")
                continue
            if not isinstance(objs, list):
                rep.err(tpath, "must be a list of objects")
                continue
            if len(objs) > CAPS["template_objects"]:
                rep.err(tpath, f"at most {CAPS['template_objects']} objects", "limit")
                continue
            seen: set = set()
            for i, o in enumerate(objs):
                _check_object(o, f"{tpath}[{i}]", ctx)
                if isinstance(o, dict) and isinstance(o.get("id"), str):
                    if o["id"] in seen:
                        rep.err(f"{tpath}[{i}].id", "duplicate id")
                    seen.add(o["id"])


def _check_rules(doc: dict, floors_by_building: dict, rep: Report) -> None:
    rules = doc.get("rules", [])
    if not isinstance(rules, list):
        rep.err("rules", "must be a list")
        return
    if len(rules) > CAPS["rules"]:
        rep.err("rules", f"at most {CAPS['rules']} rules", "limit")
        return
    seen: set = set()
    for i, r in enumerate(rules):
        path = f"rules[{i}]"
        if not _keys(r, path, ("id", "match", "place"), ("name", "enabled"), rep):
            continue
        if not (isinstance(r["id"], str) and SLUG.match(r["id"])):
            rep.err(f"{path}.id", "must match ^[a-z0-9][a-z0-9-]{0,31}$")
        elif r["id"] in seen:
            rep.err(f"{path}.id", "duplicate id")
        if isinstance(r["id"], str):
            seen.add(r["id"])
        if "name" in r and not _text_ok(r["name"]):
            rep.err(f"{path}.name", "1 to 40 characters of plain text")
        if "enabled" in r and not isinstance(r["enabled"], bool):
            rep.err(f"{path}.enabled", "must be true or false")
        m = r["match"]
        if _keys(m, f"{path}.match", (), MATCHERS, rep):
            if not m:
                rep.err(f"{path}.match", "name at least one matcher")
            for k, v in m.items():
                if k == "kind":
                    if v not in ("agent", "workflow"):
                        rep.err(f"{path}.match.kind", "must be agent or workflow")
                elif k == "state":
                    if not (isinstance(v, list) and 1 <= len(v) <= len(WAIT_STATES) and len(set(map(str, v))) == len(v)
                            and all(isinstance(x, str) and x in WAIT_STATES for x in v)):
                        rep.err(f"{path}.match.state", "a list of 1 or 2 different values out of blocked, parked")
                else:
                    _check_pattern(v, f"{path}.match.{k}", rep)
        pl = r["place"]
        if _keys(pl, f"{path}.place", ("building",), ("floor",), rep):
            _check_place(pl, f"{path}.place", floors_by_building, rep, kinds=("office", "basement"))
    _shadowed(rules, rep)
    _state_order(rules, rep)


def _state_order(rules: list, rep: Report) -> None:
    """First match wins: a state rule below an enabled rule that does not read the state is reached only by sessions that rule left alone."""
    plain = None
    for i, r in enumerate(rules):
        if not (isinstance(r, dict) and isinstance(r.get("match"), dict) and r["match"]) or r.get("enabled", True) is False:
            continue
        if "state" not in r["match"]:
            plain = i if plain is None else plain
        elif plain is not None:
            rep.warn("state_rule_after_plain_rule", f"rules[{i}]",
                     f"rules[{plain}] has no state matcher and comes first, so sessions it matches never reach this rule; move this rule above it")


def _check_place(pl: dict, path: str, floors_by_building: dict, rep: Report, kinds: tuple) -> None:
    b = pl.get("building")
    if not isinstance(b, str) or b not in floors_by_building:
        rep.err(f"{path}.building", "no such building")
        return
    if "floor" in pl:
        fid = pl["floor"]
        kind = floors_by_building[b].get(fid) if isinstance(fid, str) else None
        if kind is None:
            rep.err(f"{path}.floor", "no such floor in that building")
        elif kind not in kinds:
            rep.err(f"{path}.floor", f"a floor of kind {kind} cannot be targeted here")


def _shadowed(rules: list, rep: Report) -> None:
    """Warn on a rule an earlier enabled rule always shadows: the earlier one asks for a subset of what this one asks."""
    def constraints(r: dict) -> frozenset:
        return frozenset(canonical([k, v]) for k, v in r["match"].items() if v != {"glob": "*"})

    live: list[tuple[int, frozenset]] = []
    for i, r in enumerate(rules):
        if not (isinstance(r, dict) and isinstance(r.get("match"), dict) and r["match"]):
            continue
        if r.get("enabled", True) is False:
            continue
        cs = constraints(r)
        for j, earlier in live:
            if earlier <= cs:
                rep.warn("rule_shadowed", f"rules[{i}]", f"rules[{j}] matches everything this rule matches and comes first")
                break
        live.append((i, cs))


def _check_floor_volume(obj: dict, prims: list[dict], path: str, kind: str, fp: dict, height: float, rep: Report) -> list | None:
    bb = shapes.object_bbox(prims)
    if kind == "roof":
        mx, mz, top = fp["w"] / 2 + ROOF_MARGIN, fp["d"] / 2 + ROOF_MARGIN, ROOF_MAX_TOP
    else:
        mx, mz, top = fp["w"] / 2, fp["d"] / 2, height
    if bb is None:
        # a seat, spot or huddle marker draws nothing: its anchor still has to stand in the room
        if abs(obj["x"]) > mx + TOL or abs(obj["z"]) > mz + TOL:
            rep.err(path, "stands outside the room")
        return None
    lo, hi = bb
    if lo[0] < -mx - TOL or hi[0] > mx + TOL or lo[2] < -mz - TOL or hi[2] > mz + TOL:
        rep.err(path, "reaches outside the room")
    elif lo[1] < -TOL:
        rep.err(path, "starts below the slab")
    elif hi[1] > top + TOL:
        rep.err(path, f"reaches {hi[1]:.2f}, above the {'roof limit' if kind == 'roof' else 'ceiling'} {top:g}")
    return [lo, hi]


def _overlaps(boxes: list[tuple[int, list, list]]) -> list[tuple[int, int]]:
    """Index pairs of boxes that overlap by more than the tolerance on every axis (sweep over x)."""
    order = sorted(boxes, key=lambda b: b[1][0])
    out = []
    for a in range(len(order)):
        ia, lo_a, hi_a = order[a]
        for b in range(a + 1, len(order)):
            ib, lo_b, hi_b = order[b]
            if lo_b[0] >= hi_a[0] - TOL:
                break
            if all(min(hi_a[k], hi_b[k]) - max(lo_a[k], lo_b[k]) > TOL for k in (1, 2)):
                out.append((min(ia, ib), max(ia, ib)))
    return sorted(out)


def _cost_object(prims: list[dict], path: str, ctx: _Ctx) -> None:
    """Add one object's primitives to the world's cost; the first object to cross a cap is the one named."""
    rep = ctx.rep
    rep.cost.add(prims)
    for name, now, cap, label in (("instances", rep.cost.instances, CAPS["instances"], "primitive instances"),
                                  ("text", rep.cost.text, CAPS["text_parts"], "text parts"),
                                  ("special_materials", len(rep.cost.specials), CAPS["special_materials"], "special materials")):
        if now > cap and name not in ctx.over:
            ctx.over.add(name)
            rep.err(path, f"this object takes the world past {cap} {label}", "limit")


def _check_floor_objects(floor: dict, fpath: str, kind: str, fp: dict, height: float, ctx: _Ctx) -> int:
    """Validate and cost one floor's objects; emit volume errors and the advisory warnings. Returns its seat count."""
    rep = ctx.rep
    objs = floor.get("objects", [])
    if not isinstance(objs, list):
        rep.err(f"{fpath}.objects", "must be a list")
        return 0
    if len(objs) > CAPS["objects_per_floor"]:
        rep.err(f"{fpath}.objects", f"at most {CAPS['objects_per_floor']} objects per floor", "limit")
        return 0
    seen: set = set()
    boxes: list[tuple[int, list, list]] = []
    points: list[tuple[int, str, float, float]] = []
    seats = 0
    for i, o in enumerate(objs):
        path = f"{fpath}.objects[{i}]"
        ctx.objects_total += 1
        if ctx.objects_total > CAPS["objects_per_world"] and "objects_world" not in ctx.over:
            ctx.over.add("objects_world")
            rep.err(path, f"at most {CAPS['objects_per_world']} objects in a world", "limit")
        got = _check_object(o, path, ctx)
        if isinstance(o, dict) and isinstance(o.get("id"), str):
            if o["id"] in seen:
                rep.err(f"{path}.id", "duplicate id on this floor")
            seen.add(o["id"])
        if got is None:
            continue
        t, prims = got
        _cost_object(prims, path, ctx)
        fixture = (t or {}).get("fixture")
        if fixture == "dj_booth":
            ctx.dj += 1
            if kind != "roof":
                rep.err(path, "the DJ booth stands on a roof")
            elif ctx.dj > 1:
                rep.err(path, "at most one DJ booth in a world")
        gives = (t or {}).get("gives")
        if gives == "seat":
            seats += 1
        if gives in ("seat", "spot"):
            points.append((i, gives, float(o["x"]), float(o["z"])))
        bb = _check_floor_volume(o, prims, path, kind, fp, height, rep)
        if bb is None:
            continue
        lo, hi = bb
        boxes.append((i, lo, hi))
        if kind != "roof" and (gives not in ("spot", "idle")):
            if lo[0] < -fp["w"] / 2 + KEEP_OUT_WEST - TOL or hi[2] > fp["d"] / 2 - KEEP_OUT_FRONT + TOL:
                rep.warn("keep_out", path, "reaches into the elevator core or the front aisle")
        if kind != "roof" and height - hi[1] < LOW_CLEARANCE - TOL:
            rep.warn("low_clearance", path, "its top is less than 0.8 under the ceiling")
    for a, b in _overlaps(boxes):
        rep.warn("overlap", f"{fpath}.objects[{b}]", f"overlaps objects[{a}]")
    for i, what, x, z in points:
        for j, lo, hi in boxes:
            if j != i and lo[0] + TOL < x < hi[0] - TOL and lo[2] + TOL < z < hi[2] - TOL:
                rep.warn("seat_blocked", f"{fpath}.objects[{i}]", f"a {what} inside objects[{j}]")
                break
    return seats



def building_layout(b: dict, fp: dict) -> dict:
    """The resolved layout blocks of one building: ``lifts``, ``rooms``, ``street`` and ``shell``.

    A field the building leaves out is derived from its footprint, with the formulas the first building's hand-built numbers came from
    (``frontend/layout.js buildingLayout`` is the twin; tests hold both to the same numbers). Only ``rooms.wing_x`` has no formula that
    reproduces today's 2.0, so the seed states it.
    """
    hx, hz = fp["w"] / 2, fp["d"] / 2
    x0, x1 = -hx + 6.5, hx - 1
    base = {
        "lifts": {"x": -hx + 3, "cars": [-hz + 4.5, -hz + 10.5], "lobby_x": -hx + 7.8},
        "rooms": {"x0": x0, "x1": x1, "wing_x": math.floor((x0 + x1) * 5 + 0.5) / 10, "aisle_z": hz - 2.4},
        "street": {"z": hz + 4, "door_z": hz + 10},
    }
    out = {}
    for k, v in base.items():
        given = b.get(k) if isinstance(b.get(k), dict) else {}
        out[k] = {**v, **given}
    out["shell"] = resolve_shell(b.get("shell"))
    return out


def building_rect(blds: list, k: int, defaults: dict) -> tuple[float, float, float, float] | None:
    """``(x0, z0, x1, z1)`` of building ``k`` on the town ground, or ``None`` when its fields are not usable.

    The same rule as ``buildingOrigins`` in ``frontend/layout.js``: a building without ``at`` stands to the east of the
    one before it, ``building_gap`` away, on the town's z = 0 line; the first one is centred on the origin.
    """
    gap = defaults.get("building_gap", 30)
    prev_right = None
    out = None
    for i, b in enumerate(blds[: k + 1]):
        if not isinstance(b, dict):
            return None
        fp = b.get("footprint") if isinstance(b.get("footprint"), dict) else defaults.get("footprint", BUILTIN_DEFAULTS["footprint"])
        w, dd = fp.get("w"), fp.get("d")
        at = b.get("at")
        if not (_is_num(w) and _is_num(dd)):
            return None
        if i == 0:
            cx, cz = 0.0, 0.0   # the first building is the anchor: its agents, lifts and rooms live at the origin, so `at` cannot move it
        elif isinstance(at, dict) and _is_num(at.get("x")) and _is_num(at.get("z")):
            cx, cz = float(at["x"]), float(at["z"])
        elif prev_right is None:
            return None
        else:
            cx, cz = prev_right + float(gap) + w / 2, 0.0
        prev_right = cx + w / 2
        out = (cx - w / 2, cz - dd / 2, cx + w / 2, cz + dd / 2)
    return out


LAYOUT_BLOCKS = ("lifts", "rooms", "street", "shell")


def _check_layout(b: dict, bpath: str, fp: dict, rep: Report) -> None:
    """``lifts``, ``rooms``, ``street`` and ``shell`` of one building: every field optional, checked against the building's own footprint."""
    hx, hz = fp["w"] / 2, fp["d"] / 2
    L = building_layout({k: v for k, v in b.items() if k not in LAYOUT_BLOCKS}, fp)

    def block(name: str, optional: tuple) -> dict | None:
        if name not in b:
            return None
        return b[name] if _keys(b[name], f"{bpath}.{name}", (), optional, rep) else None

    def num(v: Any, lo: float, hi: float) -> bool:
        return _is_num(v) and lo - TOL <= v <= hi + TOL

    g = block("lifts", ("x", "cars", "lobby_x"))
    if g is not None:
        if "x" in g and not num(g["x"], -hx + 2.5, hx - 2.5):
            rep.err(f"{bpath}.lifts.x", f"a number from {-hx + 2.5:g} to {hx - 2.5:g} (the shaft is 5 wide and stays inside the shell)")
        if "lobby_x" in g and not num(g["lobby_x"], -hx, hx):
            rep.err(f"{bpath}.lifts.lobby_x", f"a number from {-hx:g} to {hx:g}")
        if "cars" in g:
            c = g["cars"]
            if not (isinstance(c, list) and len(c) == 2 and all(num(v, -hz + 2.5, hz - 2.5) for v in c)):
                rep.err(f"{bpath}.lifts.cars", f"two numbers (the z of each car), from {-hz + 2.5:g} to {hz - 2.5:g}")
            elif abs(c[0] - c[1]) < 5:
                rep.err(f"{bpath}.lifts.cars", "the two shafts are 5 wide: their z must be at least 5 apart")
    r = block("rooms", ("x0", "x1", "wing_x", "aisle_z"))
    if r is not None:
        for k in ("x0", "x1", "wing_x"):
            if k in r and not num(r[k], -hx, hx):
                rep.err(f"{bpath}.rooms.{k}", f"a number from {-hx:g} to {hx:g}")
        if "aisle_z" in r and not num(r["aisle_z"], -hz, hz):
            rep.err(f"{bpath}.rooms.aisle_z", f"a number from {-hz:g} to {hz:g}")
        m = {**L["rooms"], **{k: v for k, v in r.items() if _is_num(v)}}
        if not m["x0"] < m["wing_x"] < m["x1"]:
            rep.err(f"{bpath}.rooms", "x0 < wing_x < x1 (two rooms side by side)")
    s = block("street", ("z", "door_z"))
    if s is not None:
        if "z" in s and not num(s["z"], hz, hz + 40):
            rep.err(f"{bpath}.street.z", f"a number from {hz:g} to {hz + 40:g} (in front of the building)")
        if "door_z" in s and not num(s["door_z"], hz, hz + 60):
            rep.err(f"{bpath}.street.door_z", f"a number from {hz:g} to {hz + 60:g}")
        m = {**L["street"], **{k: v for k, v in s.items() if _is_num(v)}}
        if m["door_z"] < m["z"]:
            rep.err(f"{bpath}.street", "door_z is at or beyond z (the door is farther from the building than the street line)")
    sh = block("shell", ("band", "sign", "style", "colors", "floor_signs"))
    if sh is not None:
        if "band" in sh and not isinstance(sh["band"], bool):
            rep.err(f"{bpath}.shell.band", "true or false")
        if "sign" in sh and sh["sign"] is not None and not _text_ok(sh["sign"]):
            rep.err(f"{bpath}.shell.sign", "null, or 1 to 40 characters of plain text")
        if "style" in sh and sh["style"] not in SHELL_STYLES:
            rep.err(f"{bpath}.shell.style", f"must be one of {', '.join(SHELL_STYLES)}")
        if "floor_signs" in sh and not isinstance(sh["floor_signs"], bool):
            rep.err(f"{bpath}.shell.floor_signs", "true or false")
        if "colors" in sh and _keys(sh["colors"], f"{bpath}.shell.colors", (), ("wall", "trim", "fin", "glass"), rep):
            c = sh["colors"]
            for k in ("wall", "fin", "glass"):
                if k in c and not (isinstance(c[k], str) and COLOR.match(c[k])):
                    rep.err(f"{bpath}.shell.colors.{k}", "must be #rrggbb")
            if "trim" in c and not (isinstance(c["trim"], list) and len(c["trim"]) == 2 and all(isinstance(v, str) and COLOR.match(v) for v in c["trim"])):
                rep.err(f"{bpath}.shell.colors.trim", "two colours, #rrggbb (the alternating neon strips)")


def _check_buildings(doc: dict, ctx: _Ctx) -> dict:
    rep = ctx.rep
    blds = doc.get("buildings")
    index: dict[str, dict[str, str]] = {}
    if not isinstance(blds, list) or not blds:
        rep.err("buildings", "at least one building")
        return index
    if len(blds) > CAPS["buildings"]:
        rep.err("buildings", f"at most {CAPS['buildings']} buildings", "limit")
        return index
    d = ctx.defaults
    seen_b: set = set()
    rects: list = []
    for bi, b in enumerate(blds):
        bpath = f"buildings[{bi}]"
        if not _keys(b, bpath, ("id", "floors"), ("name", "at", "footprint", "area") + LAYOUT_BLOCKS, rep):
            continue
        if not (isinstance(b["id"], str) and SLUG.match(b["id"])):
            rep.err(f"{bpath}.id", "must match ^[a-z0-9][a-z0-9-]{0,31}$")
        elif b["id"] in seen_b:
            rep.err(f"{bpath}.id", "duplicate id")
        if isinstance(b["id"], str):
            seen_b.add(b["id"])
        if b.get("name") is not None and not _text_ok(b["name"]):
            rep.err(f"{bpath}.name", "null, or 1 to 40 characters of plain text")
        if "area" in b and not (isinstance(b["area"], str) and b["area"] in ctx.areas):
            rep.err(f"{bpath}.area", "the id of an area of this document (leave it out for the commons)")
        if "at" in b:
            at = b["at"]
            if not _keys(at, f"{bpath}.at", ("x", "z"), (), rep):
                pass
            elif not all(_is_num(at[k]) and abs(at[k]) <= AT_MAX for k in ("x", "z")):
                rep.err(f"{bpath}.at", f"x and z are numbers within {AT_MAX:g}")
            elif bi == 0 and (at["x"] or at["z"]):
                rep.warn("anchor_building", f"{bpath}.at", "the first building stays at the origin; its `at` is ignored")
        fp = dict(d["footprint"])
        if "footprint" in b:
            bf = b["footprint"]
            if not _keys(bf, f"{bpath}.footprint", ("w", "d"), (), rep):
                pass
            elif not (_is_num(bf["w"]) and 30 <= bf["w"] <= 80 and _is_num(bf["d"]) and 20 <= bf["d"] <= 40):
                rep.err(f"{bpath}.footprint", "w 30 to 80, d 20 to 40")
            else:
                fp = {"w": bf["w"], "d": bf["d"]}
        _check_layout(b, bpath, fp, rep)
        rects.append((bi, building_rect(blds, bi, d)))
        floors = b["floors"]
        if not isinstance(floors, list) or not floors:
            rep.err(f"{bpath}.floors", "at least one floor")
            continue
        if len(floors) > CAPS["floors_per_building"]:
            rep.err(f"{bpath}.floors", f"at most {CAPS['floors_per_building']} floors", "limit")
            continue
        kinds = [f.get("kind") if isinstance(f, dict) else None for f in floors]
        if kinds.count("lobby") != 1:
            rep.err(f"{bpath}.floors", "exactly one lobby")
        if kinds.count("roof") != 1 or kinds[-1] != "roof":
            rep.err(f"{bpath}.floors", "exactly one roof, and it is last")
        if kinds.count("basement") > 1 or (kinds.count("basement") == 1 and kinds[0] != "basement"):
            rep.err(f"{bpath}.floors", "at most one basement, and it is first")
        if not 1 <= kinds.count("office") <= CAPS["office_floors"]:
            rep.err(f"{bpath}.floors", f"from 1 to {CAPS['office_floors']} office floors")
        fl_index: dict[str, str] = {}
        if isinstance(b["id"], str):
            index[b["id"]] = fl_index
        total, seen_f, huddle = 0.0, set(), False
        for fi, f in enumerate(floors):
            fpath = f"{bpath}.floors[{fi}]"
            if not _keys(f, fpath, ("id", "code", "name", "kind", "objects"), ("height", "wall", "floor", "capacity", "crowd"), rep):
                continue
            if not (isinstance(f["id"], str) and SLUG.match(f["id"])):
                rep.err(f"{fpath}.id", "must match ^[a-z0-9][a-z0-9-]{0,31}$")
            elif f["id"] in seen_f:
                rep.err(f"{fpath}.id", "duplicate id in this building")
            if isinstance(f["id"], str):
                seen_f.add(f["id"])
            if not _text_ok(f["code"], 1, 3):
                rep.err(f"{fpath}.code", "1 to 3 characters of plain text")
            if not _text_ok(f["name"]):
                rep.err(f"{fpath}.name", "1 to 40 characters of plain text")
            if f["kind"] not in FLOOR_KINDS:
                rep.err(f"{fpath}.kind", f"must be one of {', '.join(FLOOR_KINDS)}")
                continue
            kind = f["kind"]
            if isinstance(f["id"], str):
                fl_index[f["id"]] = kind
            height = d["floor_height"]
            if "height" in f:
                h = f["height"]
                if kind == "roof":
                    rep.err(f"{fpath}.height", "a roof has no height")
                elif not (_is_num(h) and _one_decimal(h)):
                    rep.err(f"{fpath}.height", "must be a number with at most one decimal")
                elif not CAPS["floor_height_min"] - TOL <= h <= CAPS["floor_height_max"] + TOL:
                    rep.err(f"{fpath}.height", f"must be {CAPS['floor_height_min']} to {CAPS['floor_height_max']}", "limit")
                else:
                    height = h
            if kind != "roof":
                total += height
            for col in ("wall", "floor"):
                if col in f and not (isinstance(f[col], str) and COLOR.match(f[col])):
                    rep.err(f"{fpath}.{col}", "must be #rrggbb")
            if "capacity" in f and f["capacity"] is not None and not (
                    isinstance(f["capacity"], int) and not isinstance(f["capacity"], bool) and 0 <= f["capacity"] <= 10_000):
                rep.err(f"{fpath}.capacity", "null, or a whole number from 0 to 10000")
            if "crowd" in f and not (_is_num(f["crowd"]) and 0 <= f["crowd"] <= 100):
                rep.err(f"{fpath}.crowd", "a number from 0 to 100 (this floor's share of the demo and stress crowd; default 1)")
            seats = _check_floor_objects(f, fpath, kind, fp, height, ctx)
            if kind == "office" and seats == 0:
                rep.warn("no_seat", fpath, "an office floor with no seat: its agents stand")
            if kind == "roof" and isinstance(f.get("objects"), list):
                huddle = any((ctx.type_of(o.get("type")) or {}).get("gives") == "idle" for o in f["objects"] if isinstance(o, dict))
        if total > CAPS["building_height"] + TOL:
            rep.err(f"{bpath}.floors", f"the floors add up to {total:.1f}, past {CAPS['building_height']}", "limit")
        if not huddle:
            rep.warn("no_huddle", bpath, "no huddle on the roof: idle agents of this building stand in rows at the back of its roof")
    for ia in range(len(rects)):
        for ib in range(ia + 1, len(rects)):
            (a, ra), (b2, rb) = rects[ia], rects[ib]
            if ra and rb and ra[0] < rb[2] - TOL and rb[0] < ra[2] - TOL and ra[1] < rb[3] - TOL and rb[1] < ra[3] - TOL:
                rep.warn("building_overlap", f"buildings[{b2}]", f"stands on top of buildings[{a}]")
    return index


def validate(doc: Any) -> Report:
    """Validate a whole document. Strict: any error refuses the write. Never raises on a bad document."""
    rep = Report()
    if not isinstance(doc, dict):
        rep.err("", "the document must be an object")
        return rep
    try:
        size = len(canonical(doc).encode("utf-8"))
    except (TypeError, ValueError):
        rep.err("", "the document is not JSON")
        return rep
    rep.cost.bytes = size
    if size > CAPS["document_bytes"]:
        rep.err("", f"the document is {size} bytes, past {CAPS['document_bytes']}", "limit")
        return rep
    _keys(doc, "", ("v", "buildings"), ("town", "behavior", "defaults", "catalogues", "assets", "rules", "fallback", "areas"), rep)
    v = doc.get("v")
    if isinstance(v, bool) or v not in READABLE_VERSIONS:
        rep.err("v", f"must be {DOC_VERSION}")
    elif v < DOC_VERSION and ("areas" in doc or any(isinstance(b, dict) and "area" in b for b in (doc.get("buildings") if isinstance(doc.get("buildings"), list) else []))):
        rep.err("v", f"areas need version {DOC_VERSION}")
    _check_town(doc.get("town", {}), rep)
    _check_defaults(doc.get("defaults", {}), rep)
    ctx = _Ctx(doc, rep)
    _check_assets(doc.get("assets", {}), ctx)
    _check_catalogues(doc.get("catalogues", {}), ctx)
    _check_areas(doc, ctx)
    index = _check_buildings(doc, ctx)
    _check_town_objects(doc, ctx)
    _check_behavior(doc.get("behavior", {}), rep)
    _check_rules(doc, index, rep)
    fb = doc.get("fallback", {"mode": "auto"})
    if _keys(fb, "fallback", ("mode",), ("building", "floor"), rep):
        if fb["mode"] == "auto":
            if len(fb) > 1:
                rep.err("fallback", "auto takes no building or floor")
        elif fb["mode"] == "floor":
            if "building" not in fb or "floor" not in fb:
                rep.err("fallback", "mode floor needs a building and a floor")
            else:
                _check_place(fb, "fallback", index, rep, kinds=("office", "basement", "lobby"))
                sealed = next((b.get("area") for b in doc["buildings"] if isinstance(b, dict) and b.get("id") == fb["building"]), None) \
                    if isinstance(doc.get("buildings"), list) else None
                if sealed is not None:
                    rep.err("fallback.building", "the fallback is for every session: it must be a commons building (one with no area)")
        else:
            rep.err("fallback.mode", "must be auto or floor")
    return rep


def _check_areas(doc: dict, ctx: "_Ctx") -> None:
    """``areas``: id -> {workspace, name}. One area per workspace. A building names its area; the commons (no area) must exist."""
    rep = ctx.rep
    areas = doc.get("areas", {})
    if not isinstance(areas, dict):
        rep.err("areas", "an object keyed by area id")
        return
    if len(areas) > CAPS["areas"]:
        rep.err("areas", f"at most {CAPS['areas']} areas", "limit")
        return
    seen: dict[str, str] = {}
    for aid, a in areas.items():
        path = f"areas.{aid}"
        if not (isinstance(aid, str) and SLUG.match(aid)):
            rep.err(path, "the id must match ^[a-z0-9][a-z0-9-]{0,31}$")
        if not _keys(a, path, ("workspace", "name"), (), rep):
            continue
        if not (isinstance(a["workspace"], str) and WORKSPACE.match(a["workspace"])):
            rep.err(f"{path}.workspace", "a workspace slug")
        elif a["workspace"] in seen:
            rep.err(f"{path}.workspace", f"workspace {a['workspace']} already has the area {seen[a['workspace']]}")
        else:
            seen[a["workspace"]] = aid
        if not _text_ok(a["name"]):
            rep.err(f"{path}.name", "1 to 40 characters of plain text")
    blds = doc.get("buildings")
    if isinstance(blds, list) and any(isinstance(b, dict) and "area" in b for b in blds) and all(isinstance(b, dict) and "area" in b for b in blds):
        rep.err("buildings", "at least one building outside every area (the commons): the fallback and sessions of no workspace need one")


def _num_in(v: Any, lo: float, hi: float) -> bool:
    return _is_num(v) and lo - TOL <= v <= hi + TOL


def _whole_in(v: Any, lo: int, hi: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def _check_sky(sky: Any, path: str, rep: Report) -> None:
    if not _keys(sky, path, (), ("mode", "period_s", "sun", "stars", "clouds", "palettes"), rep):
        return
    if "mode" in sky and sky["mode"] not in SKY_MODES:
        rep.err(f"{path}.mode", f"must be one of {', '.join(SKY_MODES)}")
    if "period_s" in sky and not _num_in(sky["period_s"], 20, 3600):
        rep.err(f"{path}.period_s", "seconds, 20 to 3600")
    if "sun" in sky and not isinstance(sky["sun"], bool):
        rep.err(f"{path}.sun", "true or false")
    if "stars" in sky and not _whole_in(sky["stars"], 0, 2000):
        rep.err(f"{path}.stars", "a whole number from 0 to 2000")
    if "clouds" in sky and not _whole_in(sky["clouds"], 0, 40):
        rep.err(f"{path}.clouds", "a whole number from 0 to 40")
    pals = sky.get("palettes", {})
    if _keys(pals, f"{path}.palettes", (), ("golden", "dusk"), rep):
        for name, pal in pals.items():
            ppath = f"{path}.palettes.{name}"
            if _keys(pal, ppath, PALETTE_COLORS + PALETTE_NUMBERS, (), rep):
                for k in PALETTE_COLORS:
                    if not (isinstance(pal[k], str) and COLOR.match(pal[k])):
                        rep.err(f"{ppath}.{k}", "must be #rrggbb")
                for k in PALETTE_NUMBERS:
                    if not _num_in(pal[k], 0, 4):
                        rep.err(f"{ppath}.{k}", "a number from 0 to 4")


def _check_traffic(tr: Any, path: str, rep: Report) -> None:
    if not _keys(tr, path, ("lanes",), ("cars", "speed", "colors"), rep):
        return
    lanes = tr["lanes"]
    if not (isinstance(lanes, list) and 1 <= len(lanes) <= 6):
        rep.err(f"{path}.lanes", "a list of 1 to 6 lanes")
    else:
        for i, lane in enumerate(lanes):
            if _keys(lane, f"{path}.lanes[{i}]", ("z", "dir"), (), rep):
                if not _num_in(lane["z"], -500, 500):
                    rep.err(f"{path}.lanes[{i}].z", "a number within 500")
                if lane["dir"] not in (1, -1) or isinstance(lane["dir"], bool):
                    rep.err(f"{path}.lanes[{i}].dir", "1 (east) or -1 (west)")
    if "cars" in tr and not _whole_in(tr["cars"], 0, 40):
        rep.err(f"{path}.cars", "a whole number from 0 to 40")
    if "speed" in tr:
        sp = tr["speed"]
        if not (isinstance(sp, list) and len(sp) == 2 and all(_num_in(v, 1, 60) for v in sp) and sp[0] <= sp[1]):
            rep.err(f"{path}.speed", "[slowest, fastest], each 1 to 60")
    if "colors" in tr:
        cols = tr["colors"]
        if not (isinstance(cols, list) and 1 <= len(cols) <= 16 and all(isinstance(c, str) and COLOR.match(c) for c in cols)):
            rep.err(f"{path}.colors", "1 to 16 colours, #rrggbb")


def _check_town(town: Any, rep: Report) -> None:
    """The town's own fields. Its objects are checked by ``_check_town_objects`` once the buildings are known."""
    if not _keys(town, "town", (), ("name", "scene", "ground", "sky", "water", "traffic", "objects"), rep):
        return
    if town.get("name") is not None and not _text_ok(town["name"]):
        rep.err("town.name", "null, or 1 to 40 characters of plain text")
    if town.get("scene", "sunset-coast") not in SCENES:
        rep.err("town.scene", f"must be one of {', '.join(SCENES)}")
    if "ground" in town and _keys(town["ground"], "town.ground", (), ("color",), rep):
        if "color" in town["ground"] and not (isinstance(town["ground"]["color"], str) and COLOR.match(town["ground"]["color"])):
            rep.err("town.ground.color", "must be #rrggbb")
    if "sky" in town:
        _check_sky(town["sky"], "town.sky", rep)
    water = town.get("water")
    if water is not None and _keys(water, "town.water", ("edge_z",), (), rep) and not _num_in(water["edge_z"], -500, 0):
        rep.err("town.water.edge_z", "a number from -500 to 0 (the z where the sea starts, behind the town)")
    if town.get("traffic") is not None:
        _check_traffic(town["traffic"], "town.traffic", rep)
    if not isinstance(town.get("objects", []), list):
        rep.err("town.objects", "must be a list")


def _footprints(doc: dict, d: dict) -> list[tuple[float, float, float, float]]:
    """Where each building stands on the town ground, and the ground it cuts away: the footprint, plus the pit and its front margin when
    it has a basement (``frontend/app.js groundHole``: 0.6 at the sides and back, 7 in front)."""
    out = []
    blds = doc.get("buildings")
    for k, b in enumerate(blds if isinstance(blds, list) else []):
        r = building_rect(blds, k, d)
        if r is None or not isinstance(b, dict):
            continue
        pit = isinstance(b.get("floors"), list) and any(isinstance(f, dict) and f.get("kind") == "basement" for f in b["floors"])
        x0, z0, x1, z1 = r
        out.append((x0 - 0.6, z0 - 0.6, x1 + 0.6, z1 + 7) if pit else r)
    return out


def _check_town_objects(doc: dict, ctx: _Ctx) -> None:
    """The scenery on the town ground: the same object format as a floor's, in town coordinates, counted against the same caps."""
    rep = ctx.rep
    town = doc.get("town")
    objs = town.get("objects", []) if isinstance(town, dict) else []
    if not isinstance(objs, list) or not objs:
        return
    if len(objs) > CAPS["town_objects"]:
        rep.err("town.objects", f"at most {CAPS['town_objects']} objects on the town ground", "limit")
        return
    rects = _footprints(doc, ctx.defaults)
    seen: set = set()
    for i, o in enumerate(objs):
        path = f"town.objects[{i}]"
        ctx.objects_total += 1
        if ctx.objects_total > CAPS["objects_per_world"] and "objects_world" not in ctx.over:
            ctx.over.add("objects_world")
            rep.err(path, f"at most {CAPS['objects_per_world']} objects in a world", "limit")
        got = _check_object(o, path, ctx)
        if isinstance(o, dict) and isinstance(o.get("id"), str):
            if o["id"] in seen:
                rep.err(f"{path}.id", "duplicate id in the town")
            seen.add(o["id"])
        if got is None:
            continue
        t, prims = got
        _cost_object(prims, path, ctx)
        if (t or {}).get("gives") or (t or {}).get("fixture") in ("dj_booth", "server_rack", "ops_board", "ops_watcher"):
            rep.err(path, "a seat, spot, huddle or floor fixture belongs on a floor, not on the town ground")
            continue
        bb = shapes.object_bbox(prims)
        if bb is None:
            continue
        lo, hi = bb
        for x0, z0, x1, z1 in rects:
            if lo[0] < x1 - TOL and hi[0] > x0 + TOL and lo[2] < z1 - TOL and hi[2] > z0 + TOL:
                rep.warn("town_object_in_building", path, "stands inside a building's footprint or its pit")
                break


def _check_behavior(b: Any, rep: Report) -> None:
    """``behavior``: the pace and the ambient talk of the simulation. Every field optional; a missing one takes ``BEHAVIOR_DEFAULTS``."""
    if not _keys(b, "behavior", (), tuple(BEHAVIOR_DEFAULTS), rep):
        return
    if "walk_speed" in b and not _num_in(b["walk_speed"], 1, 40):
        rep.err("behavior.walk_speed", "units per second, 1 to 40")
    if "lift_speed" in b and not _num_in(b["lift_speed"], 0.5, 20):
        rep.err("behavior.lift_speed", "units per second, 0.5 to 20")
    if "idle_home_min" in b and not _num_in(b["idle_home_min"], 1, 720):
        rep.err("behavior.idle_home_min", "minutes, 1 to 720")
    if "lounge" in b and _keys(b["lounge"], "behavior.lounge", (), ("sizes", "ring", "gap"), rep):
        lo = b["lounge"]
        if "sizes" in lo and not (isinstance(lo["sizes"], list) and 1 <= len(lo["sizes"]) <= 12 and all(_whole_in(v, 1, 4) for v in lo["sizes"])):
            rep.err("behavior.lounge.sizes", "1 to 12 group sizes, each 1 to 4")
        if "ring" in lo and not _num_in(lo["ring"], 0.3, 3):
            rep.err("behavior.lounge.ring", "radius of a huddle, 0.3 to 3")
        if "gap" in lo and not _num_in(lo["gap"], 0.6, 5):
            rep.err("behavior.lounge.gap", "the least distance between two seats, 0.6 to 5")
        # huddle centres are at least 4 apart (the bundled roof, and the overflow rows): two rings and the gap must fit between them
        if isinstance(lo.get("ring", 0.85), (int, float)) and isinstance(lo.get("gap", 1.2), (int, float)) \
                and 2 * lo.get("ring", 0.85) + lo.get("gap", 1.2) > 4 + 1e-9:
            rep.err("behavior.lounge.ring", "2 x ring + gap must be at most 4: neighbouring huddles' seats would overlap")
    if "talk" in b and _keys(b["talk"], "behavior.talk", (), ("lines", "reactions", "turn_ms"), rep):
        tk = b["talk"]
        for k in ("lines", "reactions"):
            if k in tk:
                v = tk[k]
                # the same plain-text rule as a sign: this text is drawn above agents' heads for every viewer
                if not (isinstance(v, list) and 1 <= len(v) <= CAPS["text_lines"]):
                    rep.err(f"behavior.talk.{k}", f"1 to {CAPS['text_lines']} lines")
                else:
                    for i, line in enumerate(v):
                        if not _text_ok(line, 1, 40):
                            rep.err(f"behavior.talk.{k}[{i}]", "1 to 40 characters of plain text")
        if "turn_ms" in tk and not _num_in(tk["turn_ms"], 1000, 5000):
            rep.err("behavior.talk.turn_ms", "milliseconds, 1000 to 5000 (a huddle speaks every 5 s: a longer turn would be cut off by the next one)")
    if "standing" in b and _keys(b["standing"], "behavior.standing", (), ("dx", "dz"), rep):
        for k in ("dx", "dz"):
            if k in b["standing"] and not _num_in(b["standing"][k], 0.8, 6):
                rep.err(f"behavior.standing.{k}", "spacing of the standing grid, 0.8 to 6")


def resolve_behavior(doc: dict) -> dict:
    """The behavior block with every missing field filled from ``BEHAVIOR_DEFAULTS``: what a viewer is given."""
    given = doc.get("behavior") if isinstance(doc.get("behavior"), dict) else {}
    out = copy.deepcopy(BEHAVIOR_DEFAULTS)
    for k, v in given.items():
        if isinstance(out.get(k), dict) and isinstance(v, dict):
            out[k].update(copy.deepcopy(v))
        else:
            out[k] = copy.deepcopy(v)
    return out


def resolve_shell(shell: Any) -> dict:
    """One building's ``shell`` with every missing field filled (``colors`` per key)."""
    given = shell if isinstance(shell, dict) else {}
    out = copy.deepcopy(SHELL_DEFAULTS)
    for k, v in given.items():
        if k == "colors" and isinstance(v, dict):
            out["colors"].update(copy.deepcopy(v))
        else:
            out[k] = copy.deepcopy(v)
    return out


def resolved(doc: dict) -> dict:
    """``doc`` as a viewer is given it: ``behavior`` and each building's ``shell`` resolved. Never mutates ``doc``."""
    out = {**doc, "behavior": resolve_behavior(doc)}
    if isinstance(doc.get("buildings"), list):
        out["buildings"] = [{**b, "shell": resolve_shell(b.get("shell"))} if isinstance(b, dict) else b for b in doc["buildings"]]
    return out


def _check_defaults(d: Any, rep: Report) -> None:
    if not _keys(d, "defaults", (), tuple(BUILTIN_DEFAULTS), rep):
        return
    h = d.get("floor_height", BUILTIN_DEFAULTS["floor_height"])
    if not (_is_num(h) and _one_decimal(h) and CAPS["floor_height_min"] - TOL <= h <= CAPS["floor_height_max"] + TOL):
        rep.err("defaults.floor_height", f"a number from {CAPS['floor_height_min']} to {CAPS['floor_height_max']}, one decimal")
    fp = d.get("footprint", BUILTIN_DEFAULTS["footprint"])
    if _keys(fp, "defaults.footprint", ("w", "d"), (), rep):
        if not (_is_num(fp["w"]) and 30 <= fp["w"] <= 80):
            rep.err("defaults.footprint.w", "30 to 80")
        if not (_is_num(fp["d"]) and 20 <= fp["d"] <= 40):
            rep.err("defaults.footprint.d", "20 to 40")
    for col in ("wall", "floor"):
        if col in d and not (isinstance(d[col], str) and COLOR.match(d[col])):
            rep.err(f"defaults.{col}", "must be #rrggbb")
    if "building_gap" in d and not (_is_num(d["building_gap"]) and 10 <= d["building_gap"] <= 200):
        rep.err("defaults.building_gap", "10 to 200")


def validate_core(core: dict | None = None) -> Report:
    """Check the built-in catalogue itself (used by tests and by ``core_catalogue`` consumers)."""
    rep = Report()
    core = core or core_catalogue()
    ctx = _Ctx({"buildings": []}, rep)
    for name, t in core.get("types", {}).items():
        _check_type(t, f"types.{name}", rep, core=True)
    for name, objs in core.get("templates", {}).items():
        for i, o in enumerate(objs):
            _check_object(o, f"templates.{name}[{i}]", ctx)
    return rep


# ---------------------------------------------------------------- upgrade on read
def v3_to_v4(doc: dict) -> dict:
    """Version 3 -> 4. Pure: no tenant, no I/O, no clock, the argument is never mutated.

    Sets ``v: 4``. A town that is the sunset coast and has no objects (every v3 town: objects were not allowed) gets the seed's town blocks
    (``ground``, ``sky``, ``water``, ``traffic``, ``objects``), so the day the browser stops drawing the town from code a stored world keeps
    its street, palms and city. Buildings are not touched (a missing ``shell.style`` or ``behavior`` already resolves to today's value),
    no rule changes, and a block the town already states is never replaced: nothing a tenant removed comes back.
    """
    out = copy.deepcopy(doc)
    out["v"] = 4
    town = out.get("town", {})
    if isinstance(town, dict) and town.get("scene", "sunset-coast") == "sunset-coast" and not town.get("objects"):
        seed_town = seed_doc().get("town", {})
        out["town"] = town = dict(town)
        for k in TOWN_BLOCKS:   # ``objects`` is empty or missing here, so it is always taken; the other blocks only when the town states none
            if k in seed_town and (k == "objects" or k not in town):
                town[k] = copy.deepcopy(seed_town[k])
    return out


def v4_to_v5(doc: dict) -> dict:
    """Version 4 -> 5. Pure. Both v5 additions (``areas``, a building's ``area``) are optional, so this only sets ``v: 5``:
    nothing is assigned, no area is guessed from data, and a stored v4 row is never rewritten until the next real change."""
    out = copy.deepcopy(doc)
    out["v"] = 5
    return out


UPGRADES: dict[int, Callable[[dict], dict]] = {3: v3_to_v4, 4: v4_to_v5}


def upgrade(doc: Any) -> Any:
    """``doc`` at the current version: each step of ``UPGRADES`` from its own ``v`` up. Anything that is not a document with a known
    older ``v`` comes back as it is (the validator then says what is wrong with it). Never mutates ``doc``; nothing is stored."""
    while isinstance(doc, dict) and type(doc.get("v")) in (int, float) and doc["v"] in UPGRADES:   # 3.0 is the number 3 (JSON Schema, and what v3 accepted)
        doc = UPGRADES[doc["v"]](doc)
    return doc


def upgrade_fit(doc: Any) -> Any:
    """``upgrade``, but never at the price of a world that was valid: when the scenery the upgrade adds would take an old world past a cap
    (special materials, instances, objects, bytes), the old world is carried to the current version as it is, without it. Every v4 and v5 block is
    optional, so a version bump alone is a valid v4 document wherever the old one was valid."""
    up = upgrade(doc)
    if up is doc or validate(up).ok:
        return up
    bare = copy.deepcopy(doc)
    bare["v"] = DOC_VERSION
    return bare if validate(bare).ok else up


# ---------------------------------------------------------------- change pipeline (shared by both stores)
def _tenant(tenant: Any) -> str:
    if not isinstance(tenant, str) or not tenant.strip():
        raise WorldError("unavailable", "no credential: nothing is read or stored")
    return tenant


def _now() -> datetime:
    return datetime.now(timezone.utc)


def read_stored(raw: str | None, tenant: str) -> tuple[dict, bool]:
    """Tolerant read: ``(doc, valid)``. A stored document that no longer validates falls back to the seed, logs once."""
    if raw is None:
        return seed_doc(), True
    try:
        doc = upgrade_fit(json.loads(raw))
        rep = validate(doc)
        if rep.ok:
            return doc, True
        log.warning("stored world for a tenant fails validation (%d errors): serving the seed", len(rep.errors))
    except ValueError:
        log.warning("stored world for a tenant is not JSON: serving the seed")
    return seed_doc(), False


def _decide(cur_rev: int, cur_doc: dict, fn: Callable[[dict], dict], expected_rev: int | None,
            cur_valid: bool = True) -> tuple[dict, Report, bool]:
    if expected_rev is not None and expected_rev != cur_rev:
        raise WorldError("conflict", f"the world is at version {cur_rev}", rev=cur_rev)
    new = upgrade_fit(fn(copy.deepcopy(cur_doc)))     # a v3 file (an upload, a put, a restore) is accepted and stored as v4
    rep = validate(new)
    if not rep.ok:
        raise WorldError(rep.code, "the document is not valid", rep.errors, cur_rev)
    # an invalid stored row is replaced even by the document that is being served in its place (the seed)
    return new, rep, (not cur_valid) or canonical(new) != canonical(cur_doc)


def _clean_actor(actor: Any) -> str:
    text = re.sub(r"[^\w .:@/-]", "", str(actor or ""), flags=re.UNICODE).strip()[:60]
    return text or "unknown"


def _answer(rev: int, changed: bool, rep: Report, old: dict, new: dict, dry_run: bool) -> dict:
    from . import preview
    return {"ok": True, "rev": rev, "changed": changed, "dry_run": dry_run, "warnings": rep.warnings,
            "cost": rep.cost.as_dict(), "diff": preview.diff(old, new) if changed else {"added": [], "removed": [], "changed": []}}


def _label_ok(label: Any) -> bool:
    return label is None or _text_ok(label)


class _StoreBase:
    """What both stores share: the public async API over three primitive operations they implement."""

    writable = True

    async def current(self, tenant: str) -> dict:
        """The live world: ``{rev, doc, valid, op, updated_by, updated_at}``. Version 0 is the seed, never stored."""
        return await asyncio.to_thread(self._current, _tenant(tenant))

    async def revision(self, tenant: str) -> int:
        return await asyncio.to_thread(self._revision, _tenant(tenant))

    async def get_version(self, tenant: str, rev: int) -> dict:
        if rev == 0:
            return {"rev": 0, "doc": seed_doc(), "op": "seed", "label": "built-in tower", "pinned": False,
                    "updated_by": "", "updated_at": None}
        return await asyncio.to_thread(self._get_version, _tenant(tenant), int(rev))

    async def list_versions(self, tenant: str, pinned_only: bool = False) -> list[dict]:
        return await asyncio.to_thread(self._list_versions, _tenant(tenant), pinned_only)

    async def change(self, tenant: str, fn: Callable[[dict], dict], *, actor: str, op: str = "put",
                     expected_rev: int | None = None, dry_run: bool = False) -> dict:
        """Apply ``fn`` (document in, document out) to the live world under the tenant's lock, validate, store one version."""
        return await asyncio.to_thread(self._change, _tenant(tenant), fn, _clean_actor(actor), op, expected_rev, dry_run)

    async def put(self, tenant: str, doc: dict, *, actor: str, expected_rev: int | None = None, dry_run: bool = False) -> dict:
        return await self.change(tenant, lambda _old: doc, actor=actor, op="put", expected_rev=expected_rev, dry_run=dry_run)

    async def restore(self, tenant: str, rev: int, *, actor: str, expected_rev: int | None = None, dry_run: bool = False) -> dict:
        """Write version ``rev`` again as the newest. ``rev`` 0 is the seed."""
        target = (await self.get_version(tenant, rev))["doc"]
        return await self.change(tenant, lambda _old: target, actor=actor, op="restore", expected_rev=expected_rev, dry_run=dry_run)

    async def set_label(self, tenant: str, rev: int, *, label: str | None, pinned: bool = True, actor: str = "") -> dict:
        """Name and pin a stored version. History metadata only: no new version, nothing pruned, no signal."""
        if rev == 0:
            raise WorldError("not_stored", "the built-in tower is always available as version 0; there is nothing to name")
        if not _label_ok(label) or not isinstance(pinned, bool):
            raise WorldError("invalid", "label is 1 to 40 characters of plain text; pinned is true or false")
        return await asyncio.to_thread(self._set_label, _tenant(tenant), int(rev), label, pinned, _clean_actor(actor))


class MemoryStore(_StoreBase):
    """In-process store: the contract of ``DbStore`` without Postgres (tests and the refused-grant fallback)."""

    def __init__(self) -> None:
        import threading
        self._lock = threading.RLock()
        self._rows: dict[str, dict] = {}
        self._versions: dict[str, dict[int, dict]] = {}
        self.blobs = models.MemoryBlobs()

    def _current(self, tenant):
        with self._lock:
            row = self._rows.get(tenant)
            if row is None:
                return {"rev": 0, "doc": seed_doc(), "valid": True, "op": "seed", "updated_by": "", "updated_at": None}
            doc, valid = read_stored(row["doc"], tenant)
            return {"rev": row["rev"], "doc": doc, "valid": valid, "op": row["op"], "updated_by": row["updated_by"], "updated_at": row["updated_at"]}

    def _revision(self, tenant):
        with self._lock:
            return self._rows[tenant]["rev"] if tenant in self._rows else 0

    def _get_version(self, tenant, rev):
        with self._lock:
            v = self._versions.get(tenant, {}).get(rev)
            if v is None:
                raise WorldError("not_found", f"no stored version {rev}")
            doc, _valid = read_stored(v["doc"], tenant)
            return {**{k: v[k] for k in ("op", "label", "pinned", "updated_by", "updated_at")}, "rev": rev, "doc": doc}

    def _list_versions(self, tenant, pinned_only):
        with self._lock:
            rows = sorted(self._versions.get(tenant, {}).items(), reverse=True)
            return [{"rev": r, **{k: v[k] for k in ("op", "label", "pinned", "updated_by", "updated_at")}}
                    for r, v in rows if v["pinned"] or not pinned_only]

    def _change(self, tenant, fn, actor, op, expected_rev, dry_run):
        with self._lock:
            cur = self._current(tenant)
            new, rep, changed = _decide(cur["rev"], cur["doc"], fn, expected_rev, cur["valid"])
            if not changed or dry_run:
                return _answer(cur["rev"], changed, rep, cur["doc"], new, dry_run)
            rev = cur["rev"] + 1
            raw, now = canonical(new), _now().isoformat()
            self._rows[tenant] = {"rev": rev, "doc": raw, "op": op, "updated_by": actor, "updated_at": now}
            vs = self._versions.setdefault(tenant, {})
            vs[rev] = {"doc": raw, "op": op, "label": None, "pinned": False, "updated_by": actor, "updated_at": now}
            unpinned = sorted((r for r, v in vs.items() if not v["pinned"]), reverse=True)
            for r in unpinned[KEEP_UNPINNED:]:
                del vs[r]
            return _answer(rev, True, rep, cur["doc"], new, False)

    def _set_label(self, tenant, rev, label, pinned, actor):
        with self._lock:
            v = self._versions.get(tenant, {}).get(rev)
            if v is None:
                raise WorldError("not_found", f"no stored version {rev}")
            want = v["label"] if label is None else label
            if want == v["label"] and pinned == v["pinned"]:
                return {"ok": True, "rev": rev, "changed": False, "label": v["label"], "pinned": v["pinned"]}
            if pinned and not v["pinned"] and sum(1 for x in self._versions[tenant].values() if x["pinned"]) >= MAX_PINNED:
                raise WorldError("limit", f"at most {MAX_PINNED} pinned versions")
            v["label"], v["pinned"] = want, pinned
            log.info("world version %s relabelled by %s", rev, actor)
            return {"ok": True, "rev": rev, "changed": True, "label": want, "pinned": pinned}
