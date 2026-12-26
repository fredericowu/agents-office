"""The extracted ``agents_office`` package is a pure engine: it imports nothing from the_aw_office_app, httpx or sqlalchemy.

Skipped until the package exists (``agents_office/`` at the repo root, or under ``src/``). Same shape as
test_broadcast_import_graph.py: walk every module's imports statically and fail naming the offender.
"""
import ast
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FORBIDDEN = ("the_aw_office_app", "httpx", "sqlalchemy")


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
        for mod in sorted(_imports(f)):
            if mod.split(".")[0] in FORBIDDEN:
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


def test_the_real_package_dir_is_found_when_present(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, __name__, sys.modules[__name__])
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    assert _package_dir() is None
    (tmp_path / "src" / "agents_office").mkdir(parents=True)
    (tmp_path / "src" / "agents_office" / "__init__.py").write_text("")
    assert _package_dir() == tmp_path / "src" / "agents_office"
