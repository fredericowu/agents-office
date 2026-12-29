"""The decision behind test-reattempt.yml: re-attempt only when macOS runner acquisition is the sole failure, capped."""
import importlib.util
import pathlib

import pytest

_path = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "ci_macos_reattempt.py"
_spec = importlib.util.spec_from_file_location("ci_macos_reattempt", _path)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)


def ok(name):
    return {"name": name, "conclusion": "success", "runner_id": 7, "steps": [{}]}


def unacquired(name="macos-arm64 / pytest on macos-15"):
    return {"name": name, "conclusion": "cancelled", "runner_id": 0, "steps": []}


def gate(conclusion="failure"):
    return {"name": "test", "conclusion": conclusion, "runner_id": 9, "steps": [{}]}


BASE = [ok("linux-x64"), ok("windows-x64"), ok("claude plugin validate --strict")]


def test_arm64_only_is_acquisition():
    assert m.classify(BASE + [unacquired(), unacquired("macos-arm64 (alternate pool) / pytest on macos-26"), gate()]) == m.ACQUISITION_ONLY


def test_x64_only_is_acquisition():
    assert m.classify(BASE + [unacquired("macos-x64"), ok("macos-arm64 / pytest on macos-15"), gate()]) == m.ACQUISITION_ONLY


def test_simulated_skipped_macos_is_acquisition():
    skipped = {"name": "macos-arm64", "conclusion": "skipped", "runner_id": 0, "steps": []}
    assert m.classify(BASE + [skipped, gate()]) == m.ACQUISITION_ONLY


@pytest.mark.parametrize("real", [
    {"name": "linux-x64", "conclusion": "failure", "runner_id": 1, "steps": [{}]},
    {"name": "macos-x64", "conclusion": "failure", "runner_id": 1, "steps": [{}]},
    {"name": "macos-arm64 / pytest on macos-15", "conclusion": "failure", "runner_id": 1, "steps": [{}]},
    {"name": "macos-x64", "conclusion": "timed_out", "runner_id": 1, "steps": [{}]},
    {"name": "macos-x64", "conclusion": "cancelled", "runner_id": 1, "steps": [{}]},  # started, then died
])
def test_real_failure_never_retried(real):
    jobs = [j for j in BASE if j["name"] != real["name"]] + [real, gate()]
    assert m.classify(jobs) == m.REAL_FAILURE


def test_mixed_real_failure_and_acquisition_is_not_retried():
    bad = {"name": "windows-x64", "conclusion": "failure", "runner_id": 1, "steps": [{}]}
    assert m.classify([ok("linux-x64"), bad, unacquired(), gate()]) == m.REAL_FAILURE
    # order must not matter
    assert m.classify([unacquired(), gate(), bad]) == m.REAL_FAILURE


def test_non_macos_unacquired_is_not_retried():
    win = {"name": "windows-x64", "conclusion": "cancelled", "runner_id": 0, "steps": []}
    assert m.classify(BASE[:1] + [win, unacquired(), gate()]) == m.NOT_RETRYABLE


def test_green_or_unexplained_gate_is_not_retried():
    assert m.classify(BASE + [gate("success")]) == m.NOT_RETRYABLE
    assert m.classify(BASE + [gate()]) == m.NOT_RETRYABLE  # red gate, nothing explains it


def test_gate_still_running_is_classified_by_the_other_jobs():
    running = {"name": "test", "conclusion": None, "status": "in_progress", "runner_id": 9, "steps": [{}]}
    jobs = BASE + [unacquired(), running]
    assert m.classify(jobs) == m.NOT_RETRYABLE
    assert m.classify(jobs, gate_running=True) == m.ACQUISITION_ONLY
    bad = {"name": "linux-arm64", "conclusion": "failure", "runner_id": 1, "steps": [{}]}
    assert m.classify(jobs + [bad], gate_running=True) == m.REAL_FAILURE


def test_exhausted_note_prints_only_past_the_cap(monkeypatch):
    running = {"name": "test", "conclusion": None, "runner_id": 9, "steps": [{}]}
    monkeypatch.setattr(m, "get_jobs", lambda *a: BASE + [unacquired(), running])
    assert "auto re-attempts exhausted" in m.exhausted_note("o/r", 1, 3)
    assert m.exhausted_note("o/r", 1, 2) == ""


class FakeGH:
    """Simulates one run whose macOS legs are never acquired, for every attempt."""

    def __init__(self, monkeypatch, verdicts):
        self.attempt, self.reruns, self.verdicts = 1, 0, verdicts
        monkeypatch.setattr(m, "get_run", lambda repo, rid: {"run_attempt": self.attempt, "status": "completed", "conclusion": "failure"})
        monkeypatch.setattr(m, "verdict_for", lambda repo, rid, a: self.verdicts(a))
        monkeypatch.setattr(m.subprocess, "run", self.run)

    def run(self, cmd, **kw):
        assert cmd[:3] == ["gh", "run", "rerun"] and "--failed" in cmd
        self.reruns += 1
        self.attempt += 1


def test_cap_is_two_extra_attempts(monkeypatch):
    gh = FakeGH(monkeypatch, lambda a: m.ACQUISITION_ONLY)
    assert m.reattempt("o/r", 1, now=lambda: 0, sleep=lambda s: None) == "exhausted"
    assert gh.reruns == 2 and gh.attempt == 3


def test_real_failure_means_zero_reruns(monkeypatch):
    gh = FakeGH(monkeypatch, lambda a: m.REAL_FAILURE)
    assert m.reattempt("o/r", 1, now=lambda: 0, sleep=lambda s: None) == m.REAL_FAILURE
    assert gh.reruns == 0


def test_real_failure_on_a_later_attempt_stops(monkeypatch):
    gh = FakeGH(monkeypatch, lambda a: m.ACQUISITION_ONLY if a == 1 else m.REAL_FAILURE)
    assert m.reattempt("o/r", 1, now=lambda: 0, sleep=lambda s: None) == m.REAL_FAILURE
    assert gh.reruns == 1


def test_time_budget_stops(monkeypatch):
    gh = FakeGH(monkeypatch, lambda a: m.ACQUISITION_ONLY)
    clock = iter([0, m.BUDGET_SECONDS + 1] + [m.BUDGET_SECONDS + 1] * 10)
    assert m.reattempt("o/r", 1, now=lambda: next(clock), sleep=lambda s: None) == "budget"
    assert gh.reruns == 0
