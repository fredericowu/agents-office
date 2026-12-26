"""What one request may see: the base ``Access`` and ``FULL``.

``buildings`` is ``None`` for every building, else the visible set (possibly empty). ``kind`` is ``full`` (a member, the workspace key,
a local viewer) or ``key`` / ``member`` in the hosted app. The hosted ``the_aw_office_app.access.Access`` extends this class with
``reresolve`` and ``sees_session``, which call hosted resolvers; the engine and the local app only need what is here.

Pure engine: standard library only.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Access:
    kind: str
    buildings: frozenset | None
    key_id: str = ""
    workspaces: frozenset = frozenset()   # kind ``member`` (tenant world): the workspaces the caller is a live member of
    sees_all: bool = False                # kind ``member``: the tenant owner, who sees every area

    @property
    def empty(self) -> bool:
        return self.buildings is not None and not self.buildings

    @property
    def is_full(self) -> bool:
        """Sees every building and holds the tenant right (members-only routes). A member of a tenant world is full only when
        no building is hidden from them."""
        return self.kind in ("full", "member") and self.buildings is None


FULL = Access("full", None)
