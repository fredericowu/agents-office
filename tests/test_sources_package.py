"""The ``sources`` package: where the Agents Platform source lives, what it needs, and what it leaves to a host."""
import asyncio
import importlib.util
import subprocess
import sys
from pathlib import Path

import ap_golden
from agents_office.hub import Hub
from agents_office.push import PushSource
from agents_office.scope import Scope

ROOT = Path(__file__).resolve().parent.parent


def test_the_engine_and_the_sources_package_load_without_httpx():
    """``httpx`` is the ``ap`` extra: the hub, the push source and ``agents_office.sources`` load without it; only the platform
    source itself needs it."""
    code = ("import sys; sys.modules['httpx'] = None\n"
            "import agents_office, agents_office.hub, agents_office.local, agents_office.sources as s\n"
            "assert s.PushSource is not None and s.KINDS == ('push', 'ap')\n"
            "try:\n    s.AgentsPlatformSource\nexcept ImportError:\n    print('needs httpx')\n")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "needs httpx"


def test_the_push_source_is_the_same_class_under_sources():
    from agents_office import sources
    assert sources.PushSource is PushSource


def test_the_plugin_bundle_never_copies_the_sources_package():
    spec = importlib.util.spec_from_file_location("sync_plugin_lib", ROOT / "scripts" / "sync_plugin_lib.py")
    sync = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sync)
    assert "sources" not in sync.PACKAGES
    assert not [n for n in sync.wanted() if n.startswith("sources/")]
    assert not (sync.DEST / "sources").exists()


def _hub(source, scope=None):
    return Hub([source], scope=scope, clock=lambda: ap_golden.T0, tick_s=0.01)


def test_the_hub_hands_itself_to_the_source():
    from agents_office.sources import AgentsPlatformSource
    src = AgentsPlatformSource(credentials=lambda: ("", ""))
    hub = _hub(src)
    assert src.hub is hub


def test_a_scoped_hub_never_asks_the_platform_who_the_tenant_is():
    from agents_office.sources import AgentsPlatformSource
    plat = ap_golden.Platform()
    plat.world("A")["agents"] = [ap_golden.agent("coder")]
    src = AgentsPlatformSource(credentials=lambda: ("http://ap", "tok-A"), http_factory=plat.factory())
    hub = _hub(src, scope=Scope("tenant:A", "ws1", "http://ap", "tok-A"))
    asyncio.run(hub.poll_once())
    assert hub.upstream == "ok" and hub.tenant == "tenant:A"
    assert "/api/me" not in [r[1] for r in plat.log]


def test_the_host_hooks_run_in_place():
    """A host adds its own upkeep through the hooks: paused says idle and asks nothing; extra questions are listed beside the
    platform's; upkeep runs with the same client after questions and wakeups, before the tool tail."""
    from agents_office.sources import AgentsPlatformSource
    seen = []

    class Hosted(AgentsPlatformSource):
        hold = True

        def paused(self):
            return self.hold

        def _took_credentials(self):
            seen.append("creds")

        async def _extra_questions(self, now):
            seen.append("extra")
            return [{"id": "fx1", "agent": "coder", "session_id": "", "run_id": "", "workspace": "ws1", "kind": "ask",
                     "stalled": False, "status": "pending", "created_at": ap_golden.iso(now - 5)}], frozenset(), frozenset()

        async def _upkeep(self, api, now):
            seen.append(("upkeep", len(plat.log)))

    plat = ap_golden.Platform()
    plat.world("A")["agents"] = [ap_golden.agent("coder")]
    src = Hosted(credentials=lambda: ("http://ap", "tok-A"), http_factory=plat.factory())
    hub = _hub(src)
    asyncio.run(hub.poll_once())
    assert hub.upstream == "idle" and plat.log == [] and seen == []
    src.hold = False
    asyncio.run(hub.poll_once())
    paths = [r[1] for r in plat.log]
    assert seen[:2] == ["creds", "extra"] and seen[2] == ("upkeep", paths.index("/api/wakeups/scheduled") + 1)
    assert "fx1" in hub.reducer.questions
