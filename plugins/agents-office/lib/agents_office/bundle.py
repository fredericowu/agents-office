"""The stable copy of the plugin that other coding CLIs run: ``$AGENTS_OFFICE_HOME/bundle`` (default ``~/.agents-office/bundle``).

``office <cli> install`` wires a CLI such as Codex to a launcher. That launcher must not be the one the command ran from: Claude Code
keeps a plugin under a folder named after its version (``~/.claude/plugins/cache/<marketplace>/<plugin>/<version>/``) and deletes
it on update, so a path into it goes stale on the next plugin update and the other CLI's hooks stop silently. So ``install`` copies
the running plugin's two launchers (``hooks/emit``, ``hooks/office``), its bundled code (``lib/``) and its ``LICENSE`` here, and
wires the CLI to ``bundle/hooks/office``. Nothing is downloaded and nothing is built: it is the same files, copied.

- Refresh. A ``STAMP`` file holds a hash of what was copied. ``install`` copies again only when the running plugin differs, and any
  other ``office`` command run from a plugin copy refreshes an existing stable copy (``refresh``), so a Claude plugin update reaches
  the other CLIs the next time the office command runs. A hook never refreshes: hooks stay as fast as before. The last plugin copy
  that ran wins, including an older one.
- Swap. A new copy is written next to the old one and renamed into place; the old one is renamed away first, then deleted. A hook
  that is running keeps the files it already opened. It is two renames, not one: a hook that starts between them finds no launcher
  and that one event is lost (milliseconds; longer on Windows, where a rename waits while a file is open). When the second rename
  fails the old copy is put back and the command says so.
- Users. ``bundle-users.json`` lists the (CLI, config folder) pairs wired to it. ``uninstall`` drops its pair and deletes the copy
  when no pair is left.

Standard library only; the plugin ships this module, so it must run on Python 3.9.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
from pathlib import Path

from . import emitter

NAME = "bundle"
STAMP = "STAMP"
USERS = "bundle-users.json"
PARTS = ("hooks/emit", "hooks/office", "lib", "LICENSE")   # what is copied; hooks/hooks.json and commands/ are Claude's only
NEEDED = ("hooks/emit", "hooks/office", "lib/entry.py")   # a folder with these is a plugin copy
# A hook command is read by sh, cmd.exe or PowerShell depending on the CLI and the system: inside double quotes none of these may
# appear, or one of the three would expand or end the quoted path.
_UNSAFE = re.compile(r'["$`%!\r\n]')
_WORD = re.compile(r"[A-Za-z0-9_.-]+")


def source(start: Path | None = None) -> Path | None:
    """The plugin folder this copy of the package runs from (``<plugin>/lib/agents_office/bundle.py``), or ``None`` for the source
    package or a pip install, which have no launcher next to them."""
    top = (start or Path(__file__)).resolve().parent.parent.parent
    return top if all((top / p).is_file() for p in NEEDED) else None


def dest(root: Path) -> Path:
    return root / NAME


def launcher(root: Path) -> Path:
    """What an installed CLI runs: the stable copy's ``hooks/office``."""
    return dest(root) / "hooks" / "office"


def files(src: Path) -> list[tuple[str, Path]]:
    """(relative posix path, file) for everything that is copied, sorted. Caches and compiled files are left out."""
    out = []
    for part in PARTS:
        p = src / part
        if p.is_file():
            out.append((part, p))
        elif p.is_dir():
            out += [(f.relative_to(src).as_posix(), f) for f in p.rglob("*")
                    if f.is_file() and "__pycache__" not in f.parts and f.suffix not in (".pyc", ".pyo")]
    return sorted(out)


def stamp(src: Path) -> str:
    h = hashlib.sha256()
    for rel, f in files(src):
        data = f.read_bytes()
        h.update(f"{rel}\0{len(data)}\0".encode())
        h.update(data)
    return h.hexdigest()


def _read_stamp(root: Path) -> str:
    try:
        return (dest(root) / STAMP).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _present(root: Path) -> bool:
    return launcher(root).is_file() and (dest(root) / "hooks" / "emit").is_file() and (dest(root) / "lib" / "entry.py").is_file()


def state(root: Path, src: Path | None = None) -> str:
    """``missing`` (no usable stable copy), ``stale`` (it differs from the running plugin), ``ok``, or ``unknown`` (it exists, and
    this copy of the package is not a plugin to compare it with)."""
    if not _present(root):
        return "missing"
    src = src or source()
    if src is None:
        return "unknown"
    return "ok" if _read_stamp(root) == stamp(src) else "stale"


def _rename(a: Path, b: Path, tries: int = 8) -> None:
    """``os.replace`` of a folder, waiting a moment while Windows reports it open elsewhere."""
    for i in range(tries):
        try:
            os.replace(a, b)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.05 * (i + 1))


def _sweep(root: Path) -> None:
    """Delete the old or half-written copies a Windows-blocked or crashed swap left behind, after ten minutes, so a swap still
    running in another process keeps its own (its old copy is its rollback)."""
    for p in root.glob(f".{NAME}.*"):
        try:
            if p.is_dir() and time.time() - p.stat().st_mtime > 600:
                shutil.rmtree(p, ignore_errors=True)
        except OSError:
            pass


def ensure(root: Path, src: Path | None = None) -> Path:
    """Make the stable copy match the running plugin (copying only when it differs) and return its launcher. ``ValueError`` when
    this copy of the package is not a plugin; ``OSError`` when the copy cannot be written (the old one is then left as it was)."""
    src = src or source()
    if src is None:
        raise ValueError("this copy of agents-office is not the plugin (no hooks/office next to it): run the command through the "
                         "plugin's hooks/office; nothing changed")
    d = dest(root)
    want = stamp(src)
    if src.resolve() == d.resolve() or (_read_stamp(root) == want and _present(root)):
        return launcher(root)
    emitter._private_dir(root)
    _sweep(root)
    new, old = root / f".{NAME}.{os.getpid()}.new", root / f".{NAME}.{os.getpid()}.old"
    try:
        for rel, f in files(src):
            target = new / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(f, target)
            shutil.copymode(f, target)
        (new / STAMP).write_text(want + "\n", encoding="utf-8")
        if d.exists():
            _rename(d, old)
        try:
            _rename(new, d)
        except OSError:
            if old.exists() and not d.exists():
                _rename(old, d)   # put the old copy back: a failed refresh leaves a working launcher
            raise
    finally:
        shutil.rmtree(new, ignore_errors=True)
        shutil.rmtree(old, ignore_errors=True)   # on Windows a file still open keeps it; the next swap sweeps it
    return launcher(root)


def refresh(root: Path) -> bool:
    """Bring an existing stable copy up to the running plugin, for the ``office`` command (never a hook). True when it copied.
    Never raises: a refresh that fails leaves the old copy, and ``office <cli> status`` names it."""
    try:
        src = source()
        if src is None or not dest(root).is_dir() or src.resolve() == dest(root).resolve() or state(root, src) == "ok":
            return False
        ensure(root, src)
        return True
    except (OSError, ValueError):
        return False


def command(path: Path, *words: str) -> str:
    """The hook command a CLI runs: ``sh "<path>" <words>``. The path is written with forward slashes (Git Bash's ``sh`` on Windows
    takes ``C:/Users/...``) inside double quotes, which sh, cmd.exe and PowerShell all read the same way. ``ValueError`` for a
    path or word that none of them would pass through unchanged."""
    p = path.as_posix()
    if _UNSAFE.search(p):
        raise ValueError(f"the path {p} has a character a hook command cannot quote safely; set AGENTS_OFFICE_HOME to another folder")
    bad = [w for w in words if not _WORD.fullmatch(w)]
    if bad:
        raise ValueError(f"not a safe hook command word: {bad[0]!r}")
    return " ".join([f'sh "{p}"', *words])


# ------------------------------------------------------------------------------------------ who uses it


def _key(home: Path) -> str:
    return str(Path(home).expanduser().resolve())


def users(root: Path) -> list[dict]:
    try:
        got = json.loads((root / USERS).read_text(encoding="utf-8")).get("users")
    except (OSError, ValueError, AttributeError):
        return []
    return [u for u in got if isinstance(u, dict) and isinstance(u.get("cli"), str) and isinstance(u.get("config"), str)] \
        if isinstance(got, list) else []


def _save_users(root: Path, rows: list[dict]) -> None:
    emitter.write_private(root / USERS, json.dumps({"users": rows}, indent=2) + "\n")


def add_user(root: Path, cli: str, home: Path) -> None:
    row = {"cli": cli, "config": _key(home)}
    rows = users(root)
    if row not in rows:
        _save_users(root, rows + [row])


def remove_user(root: Path, cli: str, home: Path) -> list[dict]:
    """Drop one (CLI, config folder) pair. Returns the pairs left."""
    row = {"cli": cli, "config": _key(home)}
    rows = users(root)
    left = [u for u in rows if u != row]
    if left != rows:
        _save_users(root, left)
    return left


def remove(root: Path) -> bool:
    """Delete the stable copy and its users file. True when there was a copy."""
    had = dest(root).exists()
    shutil.rmtree(dest(root), ignore_errors=True)
    try:
        (root / USERS).unlink()
    except OSError:
        pass
    _sweep(root)
    return had and not dest(root).exists()
