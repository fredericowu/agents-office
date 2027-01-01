"""The per-CLI smoke (``scripts/cli_smoke.py``, run by ``.github/workflows/cli-smoke.yml``) covers every non-Claude adapter.

A newly registered adapter must get a ``CLIS`` entry (its binary, how its CLI feeds a hook, a seed config) or its smoke leg would
have nothing to seed; a ``CLIS`` entry must have a job in the workflow. The leg itself needs the local office and is run by the
workflow, not here.
"""
import importlib.util
import json
from pathlib import Path

from agents_office import adapters

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("cli_smoke", ROOT / "scripts" / "cli_smoke.py")
cli_smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli_smoke)
WORKFLOW = (ROOT / ".github" / "workflows" / "cli-smoke.yml").read_text(encoding="utf-8")


def test_every_non_claude_adapter_has_a_smoke_entry():
    assert set(adapters.NAMES) - {"claude"} <= set(cli_smoke.CLIS)


def test_every_smoke_entry_is_complete_and_has_a_job():
    for cli, spec_ in cli_smoke.CLIS.items():
        assert spec_["binary"] and spec_["feed"] in ("argv", "batch")
        rel, text = spec_["seed"]
        assert not rel.startswith("/") and ".." not in rel and text
        assert f"\n  {cli}:\n" in WORKFLOW and f"fromJSON(needs.plan.outputs.present).{cli}" in WORKFLOW
        assert f"cli: {cli}\n      binary: {spec_['binary']}\n" in WORKFLOW


def test_list_reports_the_registered_adapters(capsys):
    assert cli_smoke.main(["--list"]) == cli_smoke.PASS
    assert json.loads(capsys.readouterr().out) == {c: c in adapters.NAMES for c in cli_smoke.CLIS}


def test_a_cli_without_an_adapter_or_binary_is_skipped_never_passed(monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(cli_smoke, "registered", lambda: ("claude",))
    assert cli_smoke.main(["antigravity"]) == cli_smoke.SKIP
    assert "SKIPPED" in capsys.readouterr().out
    monkeypatch.setattr(cli_smoke.shutil, "which", lambda b: None)
    assert cli_smoke.main(["antigravity", "--real-session"]) == cli_smoke.SKIP
    assert cli_smoke.main(["antigravity", "--real-session", "--require-binary"]) == cli_smoke.FAIL   # required: never grey
    monkeypatch.setattr(cli_smoke.shutil, "which", lambda b: "/usr/bin/" + b)
    assert cli_smoke.main(["antigravity", "--real-session"]) == cli_smoke.SKIP   # a binary, but no adapter in this build


def test_every_smoke_entry_has_a_real_session_recipe():
    for cli, spec_ in cli_smoke.CLIS.items():
        assert "{prompt}" in spec_["argv"] and isinstance(spec_["env"], dict)
        if spec_["config"]:
            rel, text = spec_["config"]
            assert not rel.startswith("/") and ".." not in rel and "{url}" in text
        else:
            assert any("{url}" in v for v in spec_["env"].values())   # the mock's address reaches the CLI one way or the other
    leg = (ROOT / ".github" / "workflows" / "cli-smoke-leg.yml").read_text(encoding="utf-8")
    assert "--real-session --require-binary" in leg and "inputs.require_binary" in leg
