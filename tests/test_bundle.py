"""S2: ``office <cli> install`` wires another CLI to a stable copy of the plugin (``$AGENTS_OFFICE_HOME/bundle``), never to the folder
the command ran from.

Claude Code keeps a plugin under a folder named after its version (``~/.claude/plugins/cache/<marketplace>/<plugin>/<version>/``)
and deletes it on update. A launcher path into that folder, written into Codex, Antigravity or OpenCode, goes stale on the next
Claude plugin update, silently: the other CLI runs a hook command whose script is gone. Every test here uses a throwaway HOME.
"""
import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugins" / "agents-office"
SH = shutil.which("sh")
needs_sh = pytest.mark.skipif(SH is None, reason="needs a POSIX sh (Git Bash on Windows)")

# A CLI adapter written the way the three PoCs (#38, #39, #40) wrote theirs: with no launcher handed to ``install``, it wires the
# launcher next to the running copy of the package.
FAKE = textwrap.dedent('''
    import argparse, json, sys
    from pathlib import Path
    sys.path.insert(0, sys.argv[1])
    from agents_office.adapters import base

    class Fake(base.Adapter):
        name = "fake"
        label = "Fake CLI"

        def config_home(self, arg=None, env=None):
            return Path(arg)

        def install(self, home, launcher=None):
            if launcher is None:   # what every PoC did: the launcher of the running copy
                launcher = Path(base.__file__).resolve().parents[3] / "hooks" / "office"
            home.mkdir(parents=True, exist_ok=True)
            (home / "hooks.json").write_text(json.dumps({"command": str(launcher)}))
            return ["begin"]

        def uninstall(self, home):
            (home / "hooks.json").unlink()
            return 1

        def wired(self, home):
            return base.Wiring(wired=("begin",) if (home / "hooks.json").exists() else ())

    ap = argparse.ArgumentParser()
    Fake().add_parser(ap.add_subparsers(dest="cmd"))
    sys.exit(Fake().command(Path(sys.argv[2]), ap.parse_args(sys.argv[3:]), print))
''')


@pytest.fixture
def sandbox(tmp_path):
    """A throwaway HOME, data dir and Claude plugin cache holding a copy of this plugin under a versioned folder."""
    home = tmp_path / "home"
    home.mkdir()
    cache = home / ".claude" / "plugins" / "cache" / "agents-office" / "agents-office" / "0.4.2"
    shutil.copytree(PLUGIN, cache, ignore=shutil.ignore_patterns("__pycache__"))
    data = home / ".agents-office"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AGENTS_OFFICE_", "CLAUDE_", "CODEX_", "GEMINI_", "OPENCODE_"))}
    env.update(HOME=str(home), USERPROFILE=str(home), AGENTS_OFFICE_HOME=str(data), AGENTS_OFFICE_PYTHON=sys.executable)
    script = tmp_path / "fake_cli.py"
    script.write_text(FAKE)
    return {"home": home, "cache": cache, "data": data, "env": env, "script": script, "cfg": home / ".fake"}


def fake(sb, *argv, lib=None):
    lib = lib or sb["cache"] / "lib"
    return subprocess.run([sys.executable, str(sb["script"]), str(lib), str(sb["data"]), "fake", *argv, "--config-dir", str(sb["cfg"])],
                          capture_output=True, text=True, env=sb["env"], timeout=60)


def wired_launcher(sb) -> Path:
    return Path(json.loads((sb["cfg"] / "hooks.json").read_text())["command"])


@needs_sh
def test_the_wired_launcher_survives_a_claude_plugin_update(sandbox):
    r = fake(sandbox, "install")
    assert r.returncode == 0, r.stdout + r.stderr
    launcher = wired_launcher(sandbox)
    assert sandbox["cache"] not in launcher.parents, launcher   # never the versioned plugin folder
    shutil.rmtree(sandbox["cache"])   # the Claude plugin updates: its old version folder is deleted
    assert launcher.is_file(), launcher
    got = subprocess.run([SH, str(launcher), "claude", "status"], capture_output=True, text=True, env=sandbox["env"], timeout=60)
    assert got.stdout.startswith("Claude Code:"), got.stdout + got.stderr   # the stable copy still runs the plugin's code
