#!/usr/bin/env python3
"""Bounded automatic re-attempt of a Test run whose ONLY failure is a hosted macOS runner never acquired.

Stdlib only; talks to GitHub through the `gh` CLI (GH_TOKEN from the environment).

  classify  REPO RUN_ID [ATTEMPT]   print the verdict for one attempt; exit 0 only for `acquisition_only`
  reattempt REPO RUN_ID             re-run the failed jobs, at most MAX_EXTRA times, within BUDGET_SECONDS
  note      REPO RUN_ID ATTEMPT     print the "auto re-attempts exhausted" line when it applies (never fails)

A job counts as "never acquired" only when it is a macOS job that ended cancelled/skipped with no runner and no step.
Anything that ran and failed, a non-macOS job that did not pass, or a failure we cannot explain is a real failure.
"""
import json
import subprocess
import sys
import time

MAX_EXTRA = 2  # extra attempts after the first one
BUDGET_SECONDS = 60 * 60  # added wall time for all extra attempts together
POLL_SECONDS = 30
GATE_JOB = "test"  # the aggregate job in test.yml; its failure is explained by the other jobs

ACQUISITION_ONLY = "acquisition_only"
REAL_FAILURE = "real_failure"
NOT_RETRYABLE = "not_retryable"


def classify(jobs, gate_running=False):
    """Verdict for the jobs of one attempt of the Test workflow. `gate_running`: called from inside the gate job itself, whose
    conclusion is not written yet (it is about to fail), so only its presence is required."""
    gate = [j for j in jobs if j.get("name") == GATE_JOB]
    if not gate or (not gate_running and gate[0].get("conclusion") != "failure"):
        return NOT_RETRYABLE  # nothing red to explain
    unacquired = 0
    for job in jobs:
        if job.get("name") == GATE_JOB or job.get("conclusion") in ("success", "neutral"):
            continue
        ran = bool(job.get("runner_id")) or bool(job.get("steps"))
        if job.get("conclusion") in ("cancelled", "skipped") and not ran and "macos" in job.get("name", "").lower():
            unacquired += 1
            continue
        if job.get("conclusion") in ("cancelled", "skipped") and not ran:
            return NOT_RETRYABLE  # a non-macOS job that never ran: not ours to retry
        return REAL_FAILURE  # failure/timed_out, or cancelled after it started
    return ACQUISITION_ONLY if unacquired else NOT_RETRYABLE


def gh_json(*args):
    out = subprocess.run(["gh", "api", *args], check=True, capture_output=True, text=True).stdout
    return json.loads(out)


def get_run(repo, run_id):
    return gh_json(f"repos/{repo}/actions/runs/{run_id}")


def get_jobs(repo, run_id, attempt):
    jobs, page = [], 1
    while True:
        data = gh_json(f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100&page={page}")
        jobs += data["jobs"]
        if len(jobs) >= data["total_count"] or not data["jobs"]:
            return jobs
        page += 1


def verdict_for(repo, run_id, attempt, gate_running=False):
    return classify(get_jobs(repo, run_id, attempt), gate_running)


def reattempt(repo, run_id, now=time.time, sleep=time.sleep):
    deadline = now() + BUDGET_SECONDS
    while True:
        run = get_run(repo, run_id)
        attempt = run["run_attempt"]
        if run["status"] != "completed":
            print(f"attempt {attempt} is still {run['status']}: another re-attempt loop owns it, stopping")
            return "in_flight"
        if run["conclusion"] != "failure":
            print(f"attempt {attempt} concluded {run['conclusion']}: nothing to re-attempt")
            return "done"
        verdict = verdict_for(repo, run_id, attempt)
        if verdict != ACQUISITION_ONLY:
            print(f"attempt {attempt}: {verdict}, NOT re-attempting")
            return verdict
        if attempt > MAX_EXTRA:
            print(f"attempt {attempt}: macOS runner still not acquired, {MAX_EXTRA} auto re-attempts exhausted")
            return "exhausted"
        if now() >= deadline:
            print(f"attempt {attempt}: the {BUDGET_SECONDS // 60} min budget is spent, stopping")
            return "budget"
        print(f"attempt {attempt}: only macOS runner acquisition failed, re-running the failed jobs (extra {attempt} of {MAX_EXTRA})")
        subprocess.run(["gh", "run", "rerun", str(run_id), "--repo", repo, "--failed"], check=True)
        while True:
            sleep(POLL_SECONDS)
            nxt = get_run(repo, run_id)
            if nxt["run_attempt"] > attempt and nxt["status"] == "completed":
                break
            if now() >= deadline + 25 * 60:  # a stalled attempt must not hold this job forever
                print("gave up waiting for the re-attempt to finish")
                return "budget"


def exhausted_note(repo, run_id, attempt):
    try:
        if attempt > MAX_EXTRA and verdict_for(repo, run_id, attempt, gate_running=True) == ACQUISITION_ONLY:
            return (f"::error::macOS runner acquisition still failing after {MAX_EXTRA} automatic re-attempts: "
                    "auto re-attempts exhausted, re-run by hand once GitHub capacity recovers")
    except Exception as exc:  # the note is a courtesy: never change the verdict of the gate
        print(f"(could not classify for the exhausted note: {exc})")
    return ""


def main(argv):
    cmd, repo, run_id = argv[1], argv[2], argv[3]
    if cmd == "classify":
        attempt = int(argv[4]) if len(argv) > 4 else get_run(repo, run_id)["run_attempt"]
        verdict = verdict_for(repo, run_id, attempt)
        print(verdict)
        return 0 if verdict == ACQUISITION_ONLY else 1
    if cmd == "reattempt":
        print("result:", reattempt(repo, run_id))
        return 0
    if cmd == "note":
        line = exhausted_note(repo, run_id, int(argv[4]))
        if line:
            print(line)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
