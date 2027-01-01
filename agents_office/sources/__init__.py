"""The server-side sources a hub is built with.

Two kinds, both meeting the hub at its ``ReducerPort``:

- ``push``: ``PushSource`` (``agents_office.push``), the sealed events a CLI adapter sends. Standard library only.
- ``ap``: ``AgentsPlatformSource`` (``agents_office.sources.agents_platform``), a poll of the Agents Platform's REST API with
  one credential. Needs ``httpx`` (the ``ap`` extra), so it is imported on first use: ``import agents_office.sources`` alone
  never needs it.

These are hub side. The plugin bundle (``scripts/sync_plugin_lib.py``) never copies this package.
"""

from __future__ import annotations

from typing import Any

from ..push import PushSource

KINDS = ("push", "ap")

__all__ = ["KINDS", "AgentsPlatformSource", "PushSource"]


def __getattr__(name: str) -> Any:
    if name == "AgentsPlatformSource":
        from .agents_platform import AgentsPlatformSource
        return AgentsPlatformSource
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
