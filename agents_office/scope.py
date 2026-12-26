"""The scope seam: which (tenant, workspace) a piece of code is acting for.

One process may serve several scopes. Nothing here reads a process global:

- a request handler binds its scope for the duration of the call (``bind``) and
  the helpers that need it (``viewer.workspace_slug``, ``ap_client.read_credentials``)
  read it back with ``current``, the same pattern as AP-MT's ``core/tenant_ctx.py``;
- the hub's poll loop runs outside any request, so a hub is constructed WITH its
  scope and never reads the context variable;
- ``tenant`` is the id the Agents Platform answered for the credential
  (``GET /api/me``), never a claim read out of the token without verifying it.

The hosted ``the_aw_office_app.scope`` re-exports these names and adds ``ScopeRegistry``, which hands every scope its own
``MembershipLookup`` (an httpx client, so it stays out of the engine). ``_current`` exists once, here.
"""

from __future__ import annotations

import contextlib
import contextvars
from dataclasses import dataclass
from typing import Any, Iterator


TENANT_WS = "*"        # the workspace of a tenant world (OFFICE_TENANT_WORLD): one scope (tenant, "*") holds every workspace of the tenant


@dataclass(frozen=True)
class Scope:
    tenant: str            # verified AP-MT tenant id ("" = not resolved yet)
    workspace: str
    base: str = ""         # Agents Platform base URL
    token: str = ""        # credential of this scope
    acting: str = ""       # tenant world only: the workspace the caller acts in (a verified membership). Never part of ``key``.

    @property
    def key(self) -> tuple[str, str]:
        return (self.tenant, self.workspace)

    def credentials(self) -> tuple[str, str]:
        return (self.base, self.token) if self.base and self.token else ("", "")


_current: contextvars.ContextVar[Scope | None] = contextvars.ContextVar("aw_office_scope", default=None)


def current() -> Scope | None:
    return _current.get()


@contextlib.contextmanager
def bind(scope: Scope | None) -> Iterator[Scope | None]:
    token = _current.set(scope)
    try:
        yield scope
    finally:
        _current.reset(token)


class Settings:
    """The one provider every setting is read through (instead of the core app-config dict)."""

    def __init__(self, values: Any = None):
        self._values = values if values is not None else {}

    def get(self, key: str, default: Any = None) -> Any:
        try:
            return self._values.get(key, default)
        except Exception:  # noqa: BLE001 - an unreadable config means defaults
            return default

    def raw(self) -> Any:
        return self._values


def settings_of(config: Any) -> Settings:
    return config if isinstance(config, Settings) else Settings(config)
