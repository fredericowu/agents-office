"""The extracted ``agents_office`` package is a pure engine: it imports nothing from the_aw_office_app, httpx or sqlalchemy.

One exception: the Agents Platform source (``sources/agents_platform/``, the ``ap`` extra) is an HTTP poll and may import httpx.
Nothing else may, and nothing outside it imports that subpackage at module level, so the engine still loads without httpx.

Skipped until the package exists (``agents_office/`` at the repo root, or under ``src/``). Same shape as
test_broadcast_import_graph.py: walk every module's imports statically and fail naming the offender.
"""
import ast
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FORBIDDEN = ("the_aw_office_app", "httpx", "sqlalchemy")
HTTP_OK = ("sources", "agents_platform")   # the one subpackage that may import httpx (the ``ap`` extra)


def _package_dir() -> Path | None:
    for base in (ROOT, ROOT / "src"):
        p = base / "agents_office"
        if (p / "__init__.py").is_file():
            return p
    return None


def _imports(path: Path) -> set[str]:
    """Absolute top-level module names a source file imports (relative imports stay inside the package)."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(), str(path))):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module)
    return found


def _violations(pkg: Path) -> list[str]:
    out = []
    for f in sorted(pkg.rglob("*.py")):
        http_ok = f.relative_to(pkg).parts[: len(HTTP_OK)] == HTTP_OK
        for mod in sorted(_imports(f)):
            top = mod.split(".")[0]
            if top in FORBIDDEN and not (top == "httpx" and http_ok):
                out.append(f"{f.relative_to(pkg.parent)} imports {mod}")
    return out


def test_agents_office_imports_nothing_from_the_app_httpx_or_sqlalchemy():
    pkg = _package_dir()
    if pkg is None:
        pytest.skip("agents_office does not exist yet")
    bad = _violations(pkg)
    assert not bad, f"agents_office must stay a pure engine: {bad}"


def test_the_walk_flags_each_forbidden_import(tmp_path):
    pkg = tmp_path / "agents_office"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("from . import ok\nimport json\n")
    (pkg / "ok.py").write_text("from .sub import x\n")
    assert _violations(pkg) == []
    (pkg / "a.py").write_text("import httpx\n")
    (pkg / "b.py").write_text("from sqlalchemy.orm import Session\n")
    (pkg / "c.py").write_text("from the_aw_office_app.hub import OfficeHub\n")
    (pkg / "d.py").write_text("import the_aw_office_app\n")
    assert len(_violations(pkg)) == 4
    src = pkg / "sources" / "agents_platform"
    src.mkdir(parents=True)
    (src / "client.py").write_text("import httpx\n")                       # the ap extra: allowed here only
    (src / "bad.py").write_text("from sqlalchemy import x\n")              # still forbidden here
    (pkg / "sources" / "other.py").write_text("import httpx\n")            # a sibling is not the ap source
    assert len(_violations(pkg)) == 6


def test_the_real_package_dir_is_found_when_present(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, __name__, sys.modules[__name__])
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    assert _package_dir() is None
    (tmp_path / "src" / "agents_office").mkdir(parents=True)
    (tmp_path / "src" / "agents_office" / "__init__.py").write_text("")
    assert _package_dir() == tmp_path / "src" / "agents_office"


# The Claude plugin runs its own copy of these modules (plugins/agents-office/lib, written by scripts/sync_plugin_lib.py) on a bare
# Python 3.9 with no pip packages, so at module level they may import the standard library and nothing else.
BUNDLED = ("emitter", "plugin", "login", "transcript", "tower")


def _top_level_imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.parse(path.read_text(), str(path)).body:   # module level only: lazy imports inside functions are guarded
        if isinstance(node, ast.Import):
            found.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module.split(".")[0])
    return found


def _bundled_violations(pkg: Path) -> list[str]:
    std = sys.stdlib_module_names
    out = []
    for name in BUNDLED:
        out += [f"{name}.py imports {m} at module level" for m in sorted(_top_level_imports(pkg / f"{name}.py") - std)]
    for f in sorted((pkg / "seal").glob("*.py")):   # the optional extra: cryptography, and nothing else
        out += [f"seal/{f.name} imports {m} at module level" for m in sorted(_top_level_imports(f) - std - {"cryptography"})]
    return out


def test_the_bundled_modules_import_only_the_standard_library_at_module_level():
    pkg = _package_dir()
    if pkg is None:
        pytest.skip("agents_office does not exist yet")
    bad = _bundled_violations(pkg)
    assert not bad, f"these modules ship inside the plugin and must run with no pip packages: {bad}"


def test_the_bundled_walk_flags_a_third_party_import(tmp_path):
    pkg = tmp_path / "agents_office"
    (pkg / "seal").mkdir(parents=True)
    for name in BUNDLED:
        (pkg / f"{name}.py").write_text("import json\nfrom . import x\n")
    (pkg / "seal" / "a.py").write_text("from cryptography.hazmat import x\nimport json\n")
    assert _bundled_violations(pkg) == []
    (pkg / "emitter.py").write_text("import json\nimport fastapi\n")
    (pkg / "login.py").write_text("from cryptography.hazmat import x\n")   # allowed only inside seal/
    (pkg / "seal" / "b.py").write_text("import keyring\n")                  # keyring is a lazy import in keys.py, never module level
    assert len(_bundled_violations(pkg)) == 3
