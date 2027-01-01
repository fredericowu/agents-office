"""Characterization of the Agents Platform poll: the library's ``AgentsPlatformSource`` must do exactly what the hosted office's
poll did before it moved into the library (slice S7 of the one-office design).

The golden file was recorded from the hosted office's own ``ApSource`` driving the script in ``ap_golden.py``, before this
package existed. It pins, tick by tick: every request made of the platform (path, params, and whose credential), every reducer
call and its arguments in order, the events emitted, the upstream state, the tenant, the tail counts and a compact snapshot.
Two scenarios: the platform alone, and the platform beside a push source (``cc:`` ids, never asked of the platform).

Do not rewrite the file from the library source: that would make the test pin itself. An intended behaviour change is recorded
from the hosted office again, and the change is reviewed there first.
"""
import json
from pathlib import Path

import pytest

import ap_golden
from agents_office.hub import Hub
from agents_office.sources import AgentsPlatformSource

GOLDEN = Path(__file__).resolve().parent / "fixtures" / "ap_source" / "golden.json"


def make_hub(credentials, http_factory, clock, extra):
    return Hub([AgentsPlatformSource(credentials=credentials, http_factory=http_factory), *extra], clock=clock, tick_s=0.01)


def _golden() -> dict:
    return json.loads(GOLDEN.read_text(encoding="utf-8"))


def _first_difference(want: list, got: list) -> str:
    for w, g in zip(want, got):
        if w != g:
            keys = [k for k in w if w[k] != g.get(k)]
            return f"tick at +{w['at']}s ({w['label']}) differs in {keys}"
    return f"tick count {len(want)} != {len(got)}"


@pytest.mark.parametrize("scenario", ["ap", "ap_and_push"])
def test_the_library_source_reproduces_the_hosted_poll(scenario):
    want = _golden()[scenario]["ticks"]
    got = json.loads(json.dumps(ap_golden.run_script(make_hub, push=scenario == "ap_and_push")))["ticks"]
    assert got == want, _first_difference(want, got)


def test_the_golden_holds_no_canary_and_no_token():
    text = GOLDEN.read_text(encoding="utf-8")
    assert ap_golden.CANARY not in text
    for token in ap_golden.TOKENS:
        assert token not in text


def test_the_golden_covers_every_branch_of_the_poll():
    ticks = _golden()["ap"]["ticks"]
    states = {t["upstream"] for t in ticks}
    assert {"ok", "down", "unauthorized", "unconfigured"} <= states
    calls = {c[0] for t in ticks for c in t["reducer"]}
    assert set(ap_golden.RECORDED) <= calls
    assert {t["tenant"] for t in ticks} >= {"tenant:A", "tenant:B", ""}


def test_a_push_run_is_never_asked_of_the_platform():
    for scenario in _golden().values():
        for t in scenario["ticks"]:
            assert not [r for r in t["requests"] if "cc:" in r[1] or "cc%3A" in r[1]], t["label"]
