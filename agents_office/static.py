"""The viewer's files as package data, and the chain they are served through.

``bundled_dir()`` is the ``frontend/`` directory that ships inside this package, resolved with ``importlib.resources`` so it
works wherever the package is installed. ``static_chain(dirs)`` is an ordered list of directories where the FIRST hit wins:
a host puts its own files (its seed world, say) in front of the bundled ones, and the same chain answers both the page's
static fetches and ``world.configure(seed_path, core_path)``, so the page and the server always agree on the world.

Pure engine: standard library only.
"""
from __future__ import annotations

from importlib import resources
from pathlib import Path


def bundled_dir() -> Path:
    """The frontend directory inside the package (``agents_office/frontend``)."""
    return Path(str(resources.files(__package__) / "frontend"))


class StaticChain:
    """Ordered directories; the first one that holds a relative path answers it."""

    def __init__(self, dirs) -> None:
        self.dirs: tuple[Path, ...] = tuple(Path(d) for d in dirs)
        if not self.dirs:
            raise ValueError("a static chain needs at least one directory")

    def _inside(self, root: Path, rel: str) -> Path | None:
        try:
            base = root.resolve()
            cand = (root / rel.lstrip("/")).resolve()
            cand.relative_to(base)
        except (OSError, ValueError):
            return None   # a path that leaves its directory is never a hit
        return cand

    def locate(self, rel: str) -> Path | None:
        """The file for ``rel`` (a directory answers with its ``index.html``), or ``None``."""
        for root in self.dirs:
            cand = self._inside(root, rel)
            if cand is None:
                continue
            if cand.is_dir():
                cand = cand / "index.html"
            if cand.is_file():
                return cand
        return None

    def root_of(self, rel: str) -> Path | None:
        """The chain directory that answers ``rel``, or ``None``."""
        hit = self.locate(rel)
        if hit is None:
            return None
        for root in self.dirs:
            try:
                hit.relative_to(root.resolve())
                return root
            except ValueError:
                continue
        return None   # pragma: no cover - locate() only returns files under a chain directory


def static_chain(dirs) -> StaticChain:
    return StaticChain(dirs)
