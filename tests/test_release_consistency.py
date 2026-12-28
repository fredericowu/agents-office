"""The release metadata (pyproject, plugin manifest, marketplace) agrees on one version."""
import importlib.util
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("check_release", ROOT / "scripts" / "check_release.py")
check_release = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_release)


def test_repo_is_consistent():
    assert check_release.problems() == []


def test_matching_tag_passes_and_wrong_tag_fails():
    version = json.loads((ROOT / "plugins/agents-office/.claude-plugin/plugin.json").read_text())["version"]
    assert check_release.problems(tag=f"refs/tags/v{version}") == []
    assert any("tag" in p for p in check_release.problems(tag="v99.0.0"))


def test_plugin_version_drift_is_caught(tmp_path):
    for rel in ("pyproject.toml", ".claude-plugin/marketplace.json", "plugins/agents-office/.claude-plugin/plugin.json"):
        dst = tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, dst)
    manifest = tmp_path / "plugins/agents-office/.claude-plugin/plugin.json"
    data = json.loads(manifest.read_text())
    data["version"] = "9.9.9"
    manifest.write_text(json.dumps(data))
    assert any("plugin.json" in p for p in check_release.problems(root=tmp_path))


def test_marketplace_source_must_be_the_plugin_folder(tmp_path):
    for rel in ("pyproject.toml", ".claude-plugin/marketplace.json", "plugins/agents-office/.claude-plugin/plugin.json"):
        dst = tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, dst)
    market = tmp_path / ".claude-plugin/marketplace.json"
    data = json.loads(market.read_text())
    data["plugins"][0]["source"] = "./"
    market.write_text(json.dumps(data))
    assert any("source" in p for p in check_release.problems(root=tmp_path))


def test_release_wheel_url_drift_is_caught(tmp_path):
    rels = ("pyproject.toml", ".claude-plugin/marketplace.json", "plugins/agents-office/.claude-plugin/plugin.json",
            "plugins/agents-office/commands/office.md")
    for rel in rels:
        dst = tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, dst)
    assert check_release.problems(root=tmp_path) == []
    cmd = tmp_path / "plugins/agents-office/commands/office.md"
    cmd.write_text(cmd.read_text() + "\n    releases/download/v0.0.1/agents_office-0.0.1-py3-none-any.whl\n")
    assert any("office.md" in p and "wheel URL" in p for p in check_release.problems(root=tmp_path))


def test_the_plugin_lib_copy_matches_the_package():
    """plugins/agents-office/lib/agents_office is generated from agents_office/ (python scripts/sync_plugin_lib.py); a changed byte fails."""
    sync_spec = importlib.util.spec_from_file_location("sync_plugin_lib", ROOT / "scripts" / "sync_plugin_lib.py")
    sync = importlib.util.module_from_spec(sync_spec)
    sync_spec.loader.exec_module(sync)
    assert sync.problems() == [], "run `python scripts/sync_plugin_lib.py` and commit the result"
