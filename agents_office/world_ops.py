"""Edit operations on a world document, the building blocks of the MCP write tools.

Every operation is ``op(doc, args) -> doc``: it receives a private copy, edits it and returns it. It never
validates the whole world and never stores anything; ``world.DbStore.change`` / ``MemoryStore.change`` do both
(one validation, one version). An operation raises ``WorldError`` for a problem of its own: a missing id, a
refusal named in section 10.2 of the design, a malformed argument.

``apply_edit`` is the one door the tools use to write: it runs the change through the store and adds the version
ids to the answer, so every mutating tool reports ``version_id`` (the version this call created, or null) and
``previous_version_id`` (the version it was applied on top of).
"""

from __future__ import annotations

import copy
from typing import Any, Callable

from . import world
from .world import WorldError

MODES = ("upsert", "create", "update")


# ---------------------------------------------------------------- argument helpers
def _need(args: dict, key: str, kind: type | tuple) -> Any:
    v = args.get(key)
    if not isinstance(v, kind) or isinstance(v, bool) and kind is not bool:
        raise WorldError("invalid", f"{key} is required", [{"path": key, "message": "missing or of the wrong type"}])
    return v


def _mode(args: dict) -> str:
    mode = args.get("mode", "upsert")
    if mode not in MODES:
        raise WorldError("invalid", "mode is upsert, create or update", [{"path": "mode", "message": "upsert, create or update"}])
    return mode


def _position(args: dict, limit: int) -> int | None:
    pos = args.get("position")
    if pos is None:
        return None
    if not isinstance(pos, int) or isinstance(pos, bool) or not 0 <= pos <= limit:
        raise WorldError("invalid", f"position is a whole number from 0 to {limit}", [{"path": "position", "message": f"0 to {limit}"}])
    return pos


def _find(items: list, ident: str) -> int:
    for i, it in enumerate(items):
        if isinstance(it, dict) and it.get("id") == ident:
            return i
    return -1


def _building(doc: dict, bid: Any) -> dict:
    if not isinstance(bid, str):
        raise WorldError("invalid", "building is an id", [{"path": "building", "message": "a building id"}])
    i = _find(doc.get("buildings", []), bid)
    if i < 0:
        raise WorldError("not_found", f"no building {bid}")
    return doc["buildings"][i]


def _floor(doc: dict, bid: Any, fid: Any) -> tuple[dict, dict]:
    b = _building(doc, bid)
    if not isinstance(fid, str):
        raise WorldError("invalid", "floor is an id", [{"path": "floor", "message": "a floor id"}])
    i = _find(b["floors"], fid)
    if i < 0:
        raise WorldError("not_found", f"no floor {fid} in building {bid}")
    return b, b["floors"][i]


def _gate(mode: str, exists: bool, what: str) -> None:
    if mode == "create" and exists:
        raise WorldError("exists", f"{what} already exists")
    if mode == "update" and not exists:
        raise WorldError("not_found", f"{what} does not exist")


def _place(items: list, item: dict, idx: int, pos: int | None) -> None:
    """Replace in place, or append; ``position`` moves it (an existing one is moved, a new one inserted)."""
    if idx >= 0:
        items[idx] = item
        if pos is not None and pos != idx:
            items.insert(min(pos, len(items) - 1), items.pop(idx))
    elif pos is None:
        items.append(item)
    else:
        items.insert(pos, item)


def _targeted(doc: dict, building: str, floor: str | None = None) -> list[str]:
    """Rules (and the fallback) that point at a building, or at one floor of it."""
    out = []
    for r in doc.get("rules", []):
        pl = r.get("place") or {}
        if pl.get("building") == building and (floor is None or pl.get("floor") == floor):
            out.append(f"rules/{r.get('id')}")
    fb = doc.get("fallback") or {}
    if fb.get("mode") == "floor" and fb.get("building") == building and (floor is None or fb.get("floor") == floor):
        out.append("fallback")
    return out


def _template_objects(doc: dict, ref: Any) -> list[dict]:
    if not isinstance(ref, str) or "/" not in ref:
        raise WorldError("invalid", "template is <catalogue>/<name>", [{"path": "template", "message": "<catalogue>/<name>"}])
    cat, _, name = ref.partition("/")
    source = world.core_catalogue() if cat == "core" else (doc.get("catalogues") or {}).get(cat)
    objs = (source or {}).get("templates", {}).get(name)
    if objs is None:
        raise WorldError("not_found", f"no template {ref}")
    return copy.deepcopy(objs)


def _merge_objects(floor: dict, objs: list[dict]) -> None:
    items = floor.setdefault("objects", [])
    for o in objs:
        if not isinstance(o, dict) or not isinstance(o.get("id"), str):
            raise WorldError("invalid", "every object has an id", [{"path": "objects", "message": "each object needs a string id"}])
        i = _find(items, o["id"])
        if i >= 0:
            items[i] = o
        else:
            items.append(o)


# ---------------------------------------------------------------- whole world
def op_put_world(_doc: dict, args: dict) -> dict:
    return world.upgrade_fit(copy.deepcopy(_need(args, "doc", dict)))     # an older file is a v4 document from here on, so the ops after it and the preview see what the store stores


def op_update_world(doc: dict, args: dict) -> dict:
    given = [k for k in ("town", "behavior", "defaults", "fallback") if k in args]
    if not given:
        raise WorldError("invalid", "give at least one of town, behavior, defaults, fallback")
    for k in given:
        v = args[k]
        if not isinstance(v, dict):
            raise WorldError("invalid", f"{k} is an object", [{"path": k, "message": "must be an object"}])
        # town, behavior and defaults change the fields given (a block of them, such as behavior.talk, is replaced whole); the fallback is one decision, so it is replaced
        doc[k] = {**(doc.get(k) or {}), **v} if k in ("town", "behavior", "defaults") else v
    return doc


# ---------------------------------------------------------------- buildings and floors
def _blank_floors() -> list[dict]:
    return [{"id": "l", "code": "L", "name": "Lobby", "kind": "lobby", "objects": []},
            {"id": "1", "code": "1", "name": "Office", "kind": "office", "objects": []},
            {"id": "rf", "code": "RF", "name": "Roof", "kind": "roof", "objects": []}]


def op_upsert_building(doc: dict, args: dict) -> dict:
    spec = copy.deepcopy(_need(args, "building", dict))
    bid = spec.get("id")
    if not isinstance(bid, str):
        raise WorldError("invalid", "building.id is required", [{"path": "building.id", "message": "required"}])
    blds = doc.setdefault("buildings", [])
    i = _find(blds, bid)
    _gate(_mode(args), i >= 0, f"building {bid}")
    pos = _position(args, len(blds) - (1 if i >= 0 else 0))
    if i >= 0:
        spec = {**blds[i], **spec}      # fields given change; floors stay unless the caller sends them
    else:
        spec.setdefault("floors", _blank_floors())
    _place(blds, spec, i, pos)
    return doc


def op_delete_building(doc: dict, args: dict) -> dict:
    bid = args.get("building")
    b = _building(doc, bid)
    if doc["buildings"][0] is b:
        raise WorldError("invalid", "the first building cannot be deleted", [{"path": f"buildings/{bid}", "message": "first building"}])
    hit = _targeted(doc, bid)
    if hit:
        raise WorldError("invalid", "a rule targets this building", [{"path": p, "message": f"targets {bid}"} for p in hit])
    doc["buildings"].remove(b)
    return doc


def op_upsert_floor(doc: dict, args: dict) -> dict:
    b = _building(doc, args.get("building"))
    spec = copy.deepcopy(_need(args, "floor", dict))
    fid = spec.get("id")
    if not isinstance(fid, str):
        raise WorldError("invalid", "floor.id is required", [{"path": "floor.id", "message": "required"}])
    floors = b["floors"]
    i = _find(floors, fid)
    _gate(_mode(args), i >= 0, f"floor {fid}")
    pos = _position(args, len(floors) - (1 if i >= 0 else 0))
    if i >= 0:
        if "objects" in spec:       # objects are upserted by id: the ones omitted stay
            sent = spec.pop("objects")
            if not isinstance(sent, list):
                raise WorldError("invalid", "objects is a list", [{"path": "floor.objects", "message": "must be a list"}])
            ids = [o.get("id") for o in sent if isinstance(o, dict)]
            if len(ids) != len(set(ids)):
                raise WorldError("invalid", "duplicate object id", [{"path": "floor.objects", "message": "object ids must be unique"}])
            spec["objects"] = copy.deepcopy(floors[i].get("objects", []))
            _merge_objects(spec, sent)
        spec = {**floors[i], **spec}
    else:
        spec.setdefault("kind", "office")
        spec.setdefault("name", fid)
        spec.setdefault("code", fid[:3].upper())
        spec.setdefault("objects", [])
    if "template" in args:
        _merge_objects(spec, _template_objects(doc, args["template"]))
    if "objects" in spec and not isinstance(spec["objects"], list):
        raise WorldError("invalid", "objects is a list", [{"path": "floor.objects", "message": "must be a list"}])
    if i < 0 and pos is None:
        # a floor sent without a position goes just under the roof (a basement goes first): the order the validator wants
        kind = spec.get("kind")
        pos = 0 if kind == "basement" else next((n for n, x in enumerate(floors) if x.get("kind") == "roof"), None) if kind != "roof" else None
    _place(floors, spec, i, pos)
    return doc


def op_delete_floor(doc: dict, args: dict) -> dict:
    b, f = _floor(doc, args.get("building"), args.get("floor"))
    if f.get("kind") in ("lobby", "roof"):
        raise WorldError("invalid", f"a {f['kind']} cannot be deleted", [{"path": f"buildings/{b['id']}/floors/{f['id']}", "message": f["kind"]}])
    if f.get("kind") == "office" and sum(1 for x in b["floors"] if x.get("kind") == "office") == 1:
        raise WorldError("invalid", "the last office floor cannot be deleted", [{"path": f"buildings/{b['id']}/floors/{f['id']}", "message": "last office floor"}])
    hit = _targeted(doc, b["id"], f["id"])
    if hit:
        raise WorldError("invalid", "a rule targets this floor", [{"path": p, "message": "targets this floor"} for p in hit])
    b["floors"].remove(f)
    return doc


# ---------------------------------------------------------------- objects
TOWN = "@town"   # ``building: "@town"`` names the scenery on the town ground instead of a floor


def _object_holder(doc: dict, args: dict) -> dict:
    """The dict whose ``objects`` list an object operation edits: a floor, or the town for ``building: "@town"``."""
    if args.get("building") == TOWN:
        if args.get("floor") is not None:
            raise WorldError("invalid", "the town has no floors", [{"path": "floor", "message": "leave floor out for @town"}])
        town = doc.setdefault("town", {})
        if not isinstance(town, dict):
            raise WorldError("invalid", "town is not an object", [{"path": "town", "message": "must be an object"}])
        return town
    return _floor(doc, args.get("building"), args.get("floor"))[1]


def op_upsert_objects(doc: dict, args: dict) -> dict:
    f = _object_holder(doc, args)
    objs = args.get("objects")
    if not isinstance(objs, list) or not 1 <= len(objs) <= 100:
        raise WorldError("invalid", "objects is a list of 1 to 100", [{"path": "objects", "message": "1 to 100 objects"}])
    _merge_objects(f, copy.deepcopy(objs))      # an object sent replaces the stored one with that id
    return doc


def op_delete_objects(doc: dict, args: dict) -> dict:
    f = _object_holder(doc, args)
    ids = args.get("ids")
    if not isinstance(ids, list) or not ids or not all(isinstance(x, str) for x in ids):
        raise WorldError("invalid", "ids is a list of object ids", [{"path": "ids", "message": "a non-empty list of strings"}])
    gone = set(ids)
    f["objects"] = [o for o in f.get("objects", []) if o.get("id") not in gone]
    return doc


# ---------------------------------------------------------------- catalogues
def _uses(doc: dict, cat: str, kind: str, names: list[str]) -> list[str]:
    """Where the types ``cat/<name>`` are used by an object, in the floors or in a template."""
    wanted = {f"{cat}/{n}" for n in names} if kind == "types" else set()
    out = []
    for b in doc.get("buildings", []):
        for f in b["floors"]:
            for o in f.get("objects", []):
                if o.get("type") in wanted:
                    out.append(f"buildings/{b['id']}/floors/{f['id']}/objects/{o['id']}")
    for cname, c in (doc.get("catalogues") or {}).items():
        for tname, objs in (c.get("templates") or {}).items():
            for o in objs:
                if o.get("type") in wanted:
                    out.append(f"catalogues/{cname}/templates/{tname}/{o.get('id')}")
    town = doc.get("town") if isinstance(doc.get("town"), dict) else {}
    out += [f"town/objects/{o.get('id')}" for o in town.get("objects") or [] if isinstance(o, dict) and o.get("type") in wanted]
    return out


def op_upsert_catalogue(doc: dict, args: dict) -> dict:
    name = _need(args, "catalogue", str)
    types, templates = args.get("types"), args.get("templates")
    for k, v in (("types", types), ("templates", templates)):
        if v is not None and not isinstance(v, dict):
            raise WorldError("invalid", f"{k} is an object keyed by name", [{"path": k, "message": "must be an object"}])
    cat = doc.setdefault("catalogues", {}).setdefault(name, {})
    for k, v in (("types", types), ("templates", templates)):
        if v:
            cat.setdefault(k, {}).update(copy.deepcopy(v))
    return doc


def op_delete_catalogue_entries(doc: dict, args: dict) -> dict:
    name = _need(args, "catalogue", str)
    cat = (doc.get("catalogues") or {}).get(name)
    if cat is None:
        raise WorldError("not_found", f"no catalogue {name}")
    if args.get("all") is True:
        types, templates = list(cat.get("types", {})), list(cat.get("templates", {}))
    else:
        types, templates = args.get("types") or [], args.get("templates") or []
        if not (isinstance(types, list) and isinstance(templates, list)) or not (types or templates):
            raise WorldError("invalid", "give types, templates or all", [{"path": "types", "message": "a list of names"}])
    users = [p for p in _uses(doc, name, "types", types) if not any(p.startswith(f"catalogues/{name}/templates/{t}/") for t in templates)]
    if users:
        raise WorldError("invalid", "objects still use these types", [{"path": p, "message": "uses a type being deleted"} for p in users])
    for t in types:
        cat.get("types", {}).pop(t, None)
    for t in templates:
        cat.get("templates", {}).pop(t, None)
    if args.get("all") is True:
        del doc["catalogues"][name]
    return doc


# ---------------------------------------------------------------- assets
ASSET_KEYS = ("parts", "gives", "params", "seats", "name", "description", "tags")


def _asset_users(doc: dict, aid: str) -> list[str]:
    return _uses(doc, world.ASSET_NS, "types", [aid])


def op_upsert_asset(doc: dict, args: dict) -> dict:
    """Create or change one asset. The definition sent replaces the stored one; ``version`` counts accepted changes."""
    aid = _need(args, "asset", str)
    spec = copy.deepcopy(_need(args, "definition", dict))
    bad = sorted(set(spec) - set(ASSET_KEYS))
    if bad:      # version is the library's own count: a caller cannot set it
        raise WorldError("invalid", f"unknown or reserved asset fields: {', '.join(bad)}", [{"path": f"definition.{k}", "message": "not allowed"} for k in bad])
    assets = doc.setdefault("assets", {})
    old = assets.get(aid)
    _gate(_mode(args), old is not None, f"asset {aid}")
    kept = {k: old[k] for k in ("model", "license") if old is not None and k in old}
    if old is not None and world.canonical({k: v for k, v in old.items() if k != "version"}) == world.canonical({**spec, **kept}):
        return doc      # nothing changed: no new version of the asset, no new version of the world
    if old is not None:      # a model and its licence are set only by office_import_asset: a redefinition keeps them
        spec.update({k: copy.deepcopy(old[k]) for k in ("model", "license") if k in old})
    spec["version"] = (old.get("version", 1) + 1) if old is not None else 1
    assets[aid] = spec
    return doc


def op_import_asset(doc: dict, args: dict) -> dict:
    """Not in ``OPS`` (so not reachable from office_apply): only ``office_import_asset`` calls it, after the bytes are checked and stored. Set one asset from an already-checked model: ``definition`` carries parts (the stand-in drawn until the model loads), model and license."""
    aid = _need(args, "asset", str)
    spec = copy.deepcopy(_need(args, "definition", dict))
    assets = doc.setdefault("assets", {})
    old = assets.get(aid)
    _gate(_mode(args), old is not None, f"asset {aid}")
    spec["version"] = (old.get("version", 1) + 1) if old is not None else 1
    if old is not None and world.canonical({k: v for k, v in old.items() if k != "version"}) == world.canonical({k: v for k, v in spec.items() if k != "version"}):
        return doc
    assets[aid] = spec
    return doc


def op_delete_asset(doc: dict, args: dict) -> dict:
    aid = _need(args, "asset", str)
    if aid not in (doc.get("assets") or {}):
        raise WorldError("not_found", f"no asset {aid}")
    users = _asset_users(doc, aid)
    if users:
        raise WorldError("invalid", "objects still use this asset", [{"path": p, "message": "uses the asset being deleted"} for p in users])
    del doc["assets"][aid]
    if not doc["assets"]:
        del doc["assets"]
    return doc


def op_instantiate_asset(doc: dict, args: dict) -> dict:
    """Put copies of an asset on a floor: each placement is an object {id, x, z, y?, rot?, scale?, props?} of type ``@asset/<id>``."""
    aid = _need(args, "asset", str)
    if aid not in (doc.get("assets") or {}):
        raise WorldError("not_found", f"no asset {aid}")
    _b, f = _floor(doc, args.get("building"), args.get("floor"))
    placements = args.get("placements")
    if not isinstance(placements, list) or not 1 <= len(placements) <= 100 or not all(isinstance(p, dict) for p in placements):
        raise WorldError("invalid", "placements is a list of 1 to 100 objects", [{"path": "placements", "message": "1 to 100 placements"}])
    objs = []
    for i, p in enumerate(placements):
        if "type" in p or "shape" in p:
            raise WorldError("invalid", "a placement does not name a type", [{"path": f"placements[{i}]", "message": "the type is the asset"}])
        objs.append({**copy.deepcopy(p), "type": f"{world.ASSET_NS}/{aid}"})
    _merge_objects(f, objs)
    return doc


# ---------------------------------------------------------------- rules
def op_upsert_rule(doc: dict, args: dict) -> dict:
    spec = copy.deepcopy(_need(args, "rule", dict))
    rid = spec.get("id")
    if not isinstance(rid, str):
        raise WorldError("invalid", "rule.id is required", [{"path": "rule.id", "message": "required"}])
    rules = doc.setdefault("rules", [])
    i = _find(rules, rid)
    _gate(_mode(args), i >= 0, f"rule {rid}")
    pos = _position(args, len(rules) - (1 if i >= 0 else 0))
    if i >= 0:
        spec = {**rules[i], **spec}     # fields given change; a rule sent whole replaces what it names
    _place(rules, spec, i, pos)
    return doc


def op_delete_rule(doc: dict, args: dict) -> dict:
    rid = _need(args, "rule", str)
    rules = doc.get("rules", [])
    i = _find(rules, rid)
    if i < 0:
        raise WorldError("not_found", f"no rule {rid}")
    del rules[i]
    return doc


def op_reorder_rules(doc: dict, args: dict) -> dict:
    ids = args.get("ids")
    rules = doc.get("rules", [])
    have = [r.get("id") for r in rules]
    if not isinstance(ids, list) or any(not isinstance(i, str) for i in ids) or sorted(map(str, ids)) != sorted(map(str, have)) or len(set(ids)) != len(ids):
        raise WorldError("invalid", "ids must list exactly the current rule ids, each once",
                         [{"path": "ids", "message": "exactly the current ids: " + ", ".join(map(str, have))}])
    by_id = {r["id"]: r for r in rules}
    doc["rules"] = [by_id[i] for i in ids]
    return doc


# ---------------------------------------------------------------- areas (world v5)
# An area id is a document id like a building id. No operation takes a tenant, and a workspace is only DATA of an area (what its building
# seats); who may call these is the world-write right of the tool surface (W5 narrows it).
def _area_id(args: dict, key: str = "area") -> str:
    aid = args.get(key)
    if not isinstance(aid, str) or not aid:
        raise WorldError("invalid", f"{key} is an area id", [{"path": key, "message": "an area id"}])
    return aid


def op_upsert_area(doc: dict, args: dict) -> dict:
    spec = copy.deepcopy(_need(args, "area", dict))
    aid = spec.pop("id", None)
    if not isinstance(aid, str):
        raise WorldError("invalid", "area.id is required", [{"path": "area.id", "message": "required"}])
    areas = doc.setdefault("areas", {})
    _gate(_mode(args), aid in areas, f"area {aid}")
    areas[aid] = {**areas.get(aid, {}), **spec}     # fields given change; workspace and name are both needed for a new one (the validator says which)
    doc["v"] = world.DOC_VERSION
    return doc


def op_rename_area(doc: dict, args: dict) -> dict:
    aid = _area_id(args)
    if aid not in doc.get("areas", {}):
        raise WorldError("not_found", f"no area {aid}")
    doc["areas"][aid]["name"] = _need(args, "name", str)
    return doc


def op_assign_building_area(doc: dict, args: dict) -> dict:
    b = _building(doc, args.get("building"))
    if "area" not in args:
        raise WorldError("invalid", "area is an area id, or null for the commons", [{"path": "area", "message": "an area id or null"}])
    aid = args["area"]
    if aid is None:
        b.pop("area", None)
        return doc
    aid = _area_id(args)
    if aid not in doc.get("areas", {}):
        raise WorldError("not_found", f"no area {aid}")
    b["area"] = aid
    doc["v"] = world.DOC_VERSION
    return doc


def op_delete_area(doc: dict, args: dict) -> dict:
    aid = _area_id(args)
    areas = doc.get("areas", {})
    if aid not in areas:
        raise WorldError("not_found", f"no area {aid}")
    held = [f"buildings/{b['id']}" for b in doc.get("buildings", []) if b.get("area") == aid]
    if held:
        raise WorldError("invalid", "buildings still belong to this area", [{"path": p, "message": f"is in area {aid}"} for p in held])
    del areas[aid]
    if not areas:
        del doc["areas"]
    return doc


# ---------------------------------------------------------------- batch
OPS: dict[str, Callable[[dict, dict], dict]] = {
    "put_world": op_put_world, "update_world": op_update_world,
    "upsert_building": op_upsert_building, "delete_building": op_delete_building,
    "upsert_floor": op_upsert_floor, "delete_floor": op_delete_floor,
    "upsert_objects": op_upsert_objects, "delete_objects": op_delete_objects,
    "upsert_catalogue": op_upsert_catalogue, "delete_catalogue_entries": op_delete_catalogue_entries,
    "upsert_asset": op_upsert_asset, "delete_asset": op_delete_asset, "instantiate_asset": op_instantiate_asset,
    "upsert_rule": op_upsert_rule, "delete_rule": op_delete_rule, "reorder_rules": op_reorder_rules,
    "upsert_area": op_upsert_area, "rename_area": op_rename_area, "assign_building_area": op_assign_building_area, "delete_area": op_delete_area,
}


def op_apply(doc: dict, args: dict) -> dict:
    """Every operation in order on one copy. A failure names the index and the caller gets nothing stored."""
    ops = args.get("ops")
    if not isinstance(ops, list) or not 1 <= len(ops) <= 200:
        raise WorldError("invalid", "ops is a list of 1 to 200", [{"path": "ops", "message": "1 to 200 operations"}])
    for i, o in enumerate(ops):
        name = o.get("op") if isinstance(o, dict) else None
        fn = OPS.get(name) if isinstance(name, str) else None
        if fn is None:
            raise WorldError("invalid", f"ops[{i}]: unknown op", [{"path": f"ops[{i}].op", "message": f"one of {', '.join(sorted(OPS))}"}])
        try:
            doc = fn(doc, {k: v for k, v in o.items() if k != "op"})
        except WorldError as e:
            raise WorldError(e.code, f"ops[{i}]: {e}", [{**x, "path": f"ops[{i}].{x['path']}"} for x in e.errors] or [{"path": f"ops[{i}]", "message": str(e)}]) from e
    return doc


def dry_doc(doc: dict, args: dict) -> dict:
    """The document an ``ops`` list or a ``doc`` would produce, for validate and preview. Never stored."""
    if isinstance(args.get("doc"), dict):
        return world.upgrade_fit(copy.deepcopy(args["doc"]))     # an older file is read the way the store reads it
    return op_apply(copy.deepcopy(doc), args)


# ---------------------------------------------------------------- the one write door
async def apply_edit(store: Any, tenant: str, fn: Callable[[dict], dict], *, actor: str, op: str,
                     expected_rev: int | None = None, dry_run: bool = False) -> dict:
    """Run a change through the store and name the versions in the answer.

    ``version_id`` is the version this call created, null when nothing was stored (nothing changed, or a dry run);
    ``previous_version_id`` is the version it was applied on top of. One accepted change adds exactly one.
    """
    out = await store.change(tenant, fn, actor=actor, op=op, expected_rev=expected_rev, dry_run=dry_run)
    created = bool(out["changed"]) and not dry_run
    out["version_id"] = out["rev"] if created else None
    out["previous_version_id"] = out["rev"] - 1 if created else out["rev"]
    return out
