"""Write (or check) the plugin's bundled copy of the emitter side of the package.

The Claude plugin runs its own copy of these modules, so installing the plugin is enough for a cloud-hosted office. ``agents_office/``
stays the source of truth; ``plugins/agents-office/lib/agents_office/`` is generated from it, byte for byte.

    python scripts/sync_plugin_lib.py            write the copy
    python scripts/sync_plugin_lib.py --check    exit 1 when the copy differs (CI and tests/test_release_consistency.py)

Standard library only, so it runs on any Python 3.9 or newer.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "agents_office"
DEST = ROOT / "plugins" / "agents-office" / "lib" / "agents_office"
MODULES = ("emitter.py", "events.py", "plugin.py", "login.py", "transcript.py", "tower.py", "bundle.py")
SEAL = "seal"   # the whole sub-package: it is the part that needs the optional cryptography library
PACKAGES = (SEAL, "adapters")   # copied whole (every .py), so adding a CLI adapter needs no change here


def wanted(src: Path = SRC) -> dict[str, bytes]:
    """Relative path (posix) -> the bytes the copy must hold. The top ``__init__.py`` is empty on purpose: the bundle is not the
    package. A sub-package's ``__init__.py`` is copied as it is (``adapters/__init__.py`` holds the registry)."""
    out = {"__init__.py": b""}
    for name in MODULES:
        out[name] = (src / name).read_bytes()
    for pkg in PACKAGES:
        for f in sorted((src / pkg).glob("*.py")):
            out[f"{pkg}/{f.name}"] = f.read_bytes()
    return out


def present(dest: Path = DEST) -> dict[str, bytes]:
    if not dest.is_dir():
        return {}
    return {p.relative_to(dest).as_posix(): p.read_bytes() for p in sorted(dest.rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts}


def problems(src: Path = SRC, dest: Path = DEST) -> list[str]:
    want, have = wanted(src), present(dest)
    out = [f"{n}: missing from the copy" for n in want if n not in have]
    out += [f"{n}: not in the copy's list (delete it)" for n in have if n not in want]
    out += [f"{n}: differs from agents_office/{n}" for n in want if n in have and have[n] != want[n]]
    return out


def write(src: Path = SRC, dest: Path = DEST) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    for rel, data in wanted(src).items():
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def main(argv: list[str]) -> int:
    if argv[1:] == ["--check"]:
        found = problems()
        for line in found:
            print(f"plugin lib: {line}", file=sys.stderr)
        if found:
            print("plugin lib: run `python scripts/sync_plugin_lib.py` and commit the result", file=sys.stderr)
        else:
            print("plugin lib: ok")
        return 1 if found else 0
    if len(argv) > 1:
        print(__doc__, file=sys.stderr)
        return 2
    write()
    print(f"plugin lib: wrote {len(wanted())} files to {DEST.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
