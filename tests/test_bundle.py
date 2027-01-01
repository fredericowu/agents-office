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


@needs_sh
def test_a_plugin_update_refreshes_the_stable_copy_on_the_next_office_command_never_on_a_hook(sandbox):
    from agents_office import bundle
    assert fake(sandbox, "install").returncode == 0
    newer = sandbox["cache"].parent / "0.4.3"
    shutil.copytree(sandbox["cache"], newer)
    shutil.rmtree(sandbox["cache"])
    (newer / "LICENSE").write_text((newer / "LICENSE").read_text() + "\nchanged in 0.4.3\n")
    env = sandbox["env"]
    hook = subprocess.run([SH, str(newer / "hooks" / "office"), "claude", "hook", "Stop"], input="{}", capture_output=True, text=True,
                          env=env, timeout=60)
    assert hook.returncode == 0 and bundle.state(sandbox["data"], newer) == "stale"   # a hook copies nothing
    r = subprocess.run([SH, str(newer / "hooks" / "office"), "claude", "status"], capture_output=True, text=True, env=env, timeout=60)
    assert r.stdout.startswith("Claude Code:"), r.stdout + r.stderr
    assert bundle.state(sandbox["data"], newer) == "ok"
    assert "changed in 0.4.3" in (bundle.dest(sandbox["data"]) / "LICENSE").read_text()
    assert not list(sandbox["data"].glob(".bundle.*"))   # no half-written or old copy left behind


def test_install_is_idempotent_and_copies_only_what_another_cli_needs(sandbox):
    from agents_office import bundle
    src, root = sandbox["cache"], sandbox["data"]
    (src / "lib" / "agents_office" / "__pycache__").mkdir(exist_ok=True)
    (src / "lib" / "agents_office" / "__pycache__" / "x.cpython-312.pyc").write_bytes(b"\0")
    office = bundle.ensure(root, src)
    assert office == root / "bundle" / "hooks" / "office" and office.is_file()
    names = {p.relative_to(root / "bundle").as_posix() for p in (root / "bundle").rglob("*") if p.is_file()}
    assert {"hooks/emit", "hooks/office", "lib/entry.py", "LICENSE", "STAMP", "lib/agents_office/bundle.py"} <= names
    assert not any(n.startswith(("hooks/hooks.json", "commands/")) or "__pycache__" in n for n in names)
    before = (root / "bundle" / "STAMP").stat().st_mtime_ns
    assert bundle.ensure(root, src) == office and (root / "bundle" / "STAMP").stat().st_mtime_ns == before   # no second copy
    assert bundle.state(root, src) == "ok"
    bundle.remove(root)
    assert bundle.state(root, src) == "missing" and not (root / "bundle").exists()


def test_the_source_package_is_not_a_plugin_and_copies_nothing(tmp_path):
    from agents_office import bundle
    assert bundle.source() is None   # agents_office/ in a checkout or a pip install: no hooks/office next to it
    with pytest.raises(ValueError, match="not the plugin"):
        bundle.ensure(tmp_path / "data")
    assert not (tmp_path / "data").exists()
    assert bundle.source(PLUGIN / "lib" / "agents_office" / "bundle.py") == PLUGIN.resolve()


def test_a_failed_swap_keeps_the_old_copy(sandbox, monkeypatch):
    from agents_office import bundle
    src, root = sandbox["cache"], sandbox["data"]
    bundle.ensure(root, src)
    (src / "LICENSE").write_text("newer")
    real, calls = bundle._rename, []

    def flaky(a, b, tries=8):
        calls.append(a)
        if len(calls) == 2:   # the new copy into place, as when Windows holds the folder open
            raise PermissionError("in use")
        real(a, b, tries)

    monkeypatch.setattr(bundle, "_rename", flaky)
    with pytest.raises(OSError):
        bundle.ensure(root, src)
    assert bundle.state(root, src) == "stale" and (root / "bundle" / "hooks" / "office").is_file()   # still the old, working copy
    assert not list(root.glob(".bundle.*"))
    assert bundle.refresh(root) is False   # from the source package: nothing to refresh from, and it never raises


def test_leftovers_of_a_crashed_swap_are_swept(sandbox):
    from agents_office import bundle
    root = sandbox["data"]
    root.mkdir(parents=True)
    (root / ".bundle.1.old" / "lib").mkdir(parents=True)
    os.utime(root / ".bundle.1.old", (0, 0))
    stale = root / ".bundle.2.new"
    stale.mkdir()
    os.utime(stale, (0, 0))
    running, rollback = root / ".bundle.3.new", root / ".bundle.3.old"
    running.mkdir()   # another process is swapping right now: its new copy, and its old one it may still put back
    rollback.mkdir()
    bundle.ensure(root, sandbox["cache"])
    assert sorted(p.name for p in root.glob(".bundle.*")) == [".bundle.3.new", ".bundle.3.old"]


# ------------------------------------------------------------------------------------------------ users and the office command


class _Args:
    def __init__(self, verb, cfg):
        self.cli_cmd, self.config_dir = verb, str(cfg)


def _adapter(name, fail=False):
    from agents_office.adapters import base

    class A(base.Adapter):
        label = name.title()

        def config_home(self, arg=None, env=None):
            return Path(arg)

        def install(self, home, launcher):
            if fail:
                raise ValueError("refused")
            home.mkdir(parents=True, exist_ok=True)
            (home / "hooks.json").write_text(json.dumps({"command": self.hook_command(launcher, "Stop")}))
            return ["Stop"]

        def uninstall(self, home):
            (home / "hooks.json").unlink()
            return 1

        def wired(self, home):
            return base.Wiring(wired=("Stop",) if (home / "hooks.json").exists() else ())

    A.name = name
    return A()


def test_the_stable_copy_goes_with_the_last_cli_uninstalled(sandbox, monkeypatch):
    from agents_office import bundle
    monkeypatch.setattr(bundle, "source", lambda start=None: sandbox["cache"])
    root, out = sandbox["data"], []
    one, two = _adapter("one"), _adapter("two")
    assert one.command(root, _Args("install", sandbox["home"] / ".one"), out.append) == 0
    assert two.command(root, _Args("install", sandbox["home"] / ".two"), out.append) == 0
    assert "running the stable copy" in out[0] and str(bundle.launcher(root)) in out[0]
    cmd = json.loads((sandbox["home"] / ".one" / "hooks.json").read_text())["command"]
    assert cmd == f'sh "{bundle.launcher(root).as_posix()}" one hook Stop'
    assert [u["cli"] for u in bundle.users(root)] == ["one", "two"]
    link = sandbox["home"] / "link-to-one"
    if hasattr(os, "symlink"):
        try:
            link.symlink_to(sandbox["home"] / ".one", target_is_directory=True)
        except OSError:   # Windows without the symlink privilege
            link = sandbox["home"] / ".one"
    bundle.add_user(root, "one", link)
    assert [u["cli"] for u in bundle.users(root)] == ["one", "two"]   # the same folder by another name is the same user
    out.clear()
    assert one.command(root, _Args("uninstall", sandbox["home"] / ".one"), out.append) == 0
    assert "stays: two still runs it" in out[-1] and bundle.launcher(root).is_file()
    assert two.command(root, _Args("uninstall", sandbox["home"] / ".two"), out.append) == 0
    assert "was removed" in out[-1] and not bundle.dest(root).exists() and not (root / bundle.USERS).exists()


def test_status_names_a_missing_or_stale_stable_copy(sandbox, monkeypatch):
    from agents_office import bundle
    monkeypatch.setattr(bundle, "source", lambda start=None: sandbox["cache"])
    root, cfg, out = sandbox["data"], sandbox["home"] / ".one", []
    a = _adapter("one")
    assert a.command(root, _Args("install", cfg), out.append) == 0
    out.clear()
    assert a.command(root, _Args("status", cfg), out.append) == 0 and not any("stable copy" in line for line in out)
    (sandbox["cache"] / "LICENSE").write_text("newer")
    out.clear()
    assert a.command(root, _Args("status", cfg), out.append) == 0 and any("differs from this plugin" in line for line in out)
    shutil.rmtree(bundle.dest(root))
    out.clear()
    assert a.command(root, _Args("status", cfg), out.append) == 1
    assert any("is missing, so these hooks run nothing" in line for line in out)


def test_a_refused_install_wires_nothing_and_leaves_no_copy(sandbox, monkeypatch):
    from agents_office import bundle
    monkeypatch.setattr(bundle, "source", lambda start=None: sandbox["cache"])
    out = []
    assert _adapter("bad", fail=True).command(sandbox["data"], _Args("install", sandbox["home"] / ".bad"), out.append) == 1
    assert out == ["Bad: refused"] and not bundle.dest(sandbox["data"]).exists() and bundle.users(sandbox["data"]) == []


# ------------------------------------------------------------------------------------------------ the hook command, on every system


def test_the_hook_command_uses_forward_slashes_and_double_quotes_for_a_windows_path():
    from pathlib import PureWindowsPath

    from agents_office import bundle
    p = PureWindowsPath(r"C:\Users\Jane Doe\.agents-office\bundle\hooks\office")
    assert bundle.command(p, "codex", "hook", "Stop") == 'sh "C:/Users/Jane Doe/.agents-office/bundle/hooks/office" codex hook Stop'
    unc = PureWindowsPath(r"\\server\share\ao\bundle\hooks\office")
    assert bundle.command(unc, "codex", "hook").startswith('sh "//server/share/ao/bundle/hooks/office"')


@pytest.mark.parametrize("bad", ['C:\\Users\\a"b', "/home/$USER", "/home/`id`", "C:\\Users\\%USERNAME%", "/home/a!b", "/home/a\nb"])
def test_the_hook_command_refuses_a_path_a_shell_would_expand(bad):
    from agents_office import bundle
    with pytest.raises(ValueError, match="cannot quote safely"):
        bundle.command(Path(bad) / "office", "codex", "hook")
    with pytest.raises(ValueError, match="not a safe hook command word"):
        bundle.command(Path("/x/office"), "codex", "hook; rm -rf ~")


@needs_sh
def test_the_hook_command_runs_from_a_data_dir_with_a_space(sandbox):
    from agents_office import bundle
    root = sandbox["home"] / "My Data" / ".agents-office"
    office = bundle.ensure(root, sandbox["cache"])
    env = {**sandbox["env"], "AGENTS_OFFICE_HOME": str(root)}
    r = subprocess.run(bundle.command(office, "claude", "status"), shell=True, capture_output=True, text=True, env=env, timeout=60)
    assert r.stdout.startswith("Claude Code:"), r.stdout + r.stderr
