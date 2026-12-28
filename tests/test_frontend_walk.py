"""An idle session on the roof that is called back WALKS to its desk; it never jumps (needs playwright + chromium, skipped without)."""
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "agents_office" / "frontend" / "app.js").read_text()


def test_resnapshot_and_sync_route_through_backToDesk():
    # source-level guard that runs everywhere: the three entry points all end in a walk
    assert "const was = new Map(); for (const a of agents.values()) was.set(a.name" in JS
    assert "a.route = []; a.seatRoute = null; backToDesk(a); } }" in JS
    assert "if (a.state === 'working') { releaseSlot(a); backToDesk(a); } }" in JS


@pytest.fixture(scope="module")
def office():
    pytest.importorskip("playwright.sync_api"); pytest.importorskip("fastapi"); pytest.importorskip("uvicorn")
    spec = importlib.util.spec_from_file_location("walk_harness", ROOT / "scripts" / "walk_harness.py")
    mod = importlib.util.module_from_spec(spec); sys.modules["walk_harness"] = mod; spec.loader.exec_module(mod)
    hub, url = mod.start_hub()
    try:
        yield mod, url
    finally:
        hub.terminate()


@pytest.mark.parametrize("name", ["task_assigned", "sync", "resnapshot"])
def test_called_back_idle_agent_walks(office, name):
    mod, url = office
    try:
        r = mod.run_scenarios(url, [name])[name]
    except Exception as e:  # no chromium installed: nothing to measure
        if "Executable doesn't exist" in str(e) or "playwright install" in str(e):
            pytest.skip("chromium not installed")
        raise
    assert r["moved"] > 1.5, "the agent never left the roof"
    assert r["max_step"] < 2.0, f"teleported: {r['max_step']:.2f} units in one frame"
