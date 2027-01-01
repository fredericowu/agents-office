"""The CLI adapters: one module per coding CLI that can feed the office, and the explicit registry of them.

Adding a CLI is one module here (``<name>.py`` exposing ``ADAPTER``, an ``base.Adapter``), one entry in ``NAMES`` and one fixture
(``tests/fixtures/adapters/<name>/session.json``). Nothing else: ``office <name> install|uninstall|status|hook`` comes from the
registry (``plugin.parser``), the plugin's copy takes this folder whole (``scripts/sync_plugin_lib.py``) and the contract tests
(``tests/test_adapter_contract.py``) run over ``NAMES``.

The list is explicit on purpose: the plugin's copy runs unpackaged (no entry points), and the set of modules it ships is pinned by a
test. Imports are lazy: a Claude hook loads ``claude`` only, and ``agents_office.emitter`` stays the first module a hook imports
(it stamps the event order at import).

Standard library only; the plugin ships this folder, so it must run on Python 3.9.
"""

from __future__ import annotations

import importlib

NAMES = ("claude", "antigravity", "opencode", "codex")


def get(name: str):
    """The adapter registered as ``name`` (``KeyError`` for any other name)."""
    if name not in NAMES:
        raise KeyError(name)
    return importlib.import_module(f"{__name__}.{name}").ADAPTER


def each() -> list:
    """Every registered adapter, in ``NAMES`` order."""
    return [get(n) for n in NAMES]
