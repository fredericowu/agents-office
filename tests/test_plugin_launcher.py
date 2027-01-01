"""E42: installing the plugin is enough. The launcher (hooks/emit, hooks/office) finds a Python 3.9 or newer and runs the plugin's own
copy of the emitter side of the package (plugins/agents-office/lib); the copy is generated from agents_office/ and checked byte for byte.
"""
import ast
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugins" / "agents-office"
LIB = PLUGIN / "lib"
EMIT = PLUGIN / "hooks" / "emit"
OFFICE = PLUGIN / "hooks" / "office"
_spec = importlib.util.spec_from_file_location("sync_plugin_lib", ROOT / "scripts" / "sync_plugin_lib.py")
sync = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sync)

# The launcher tests use fake interpreters written as sh scripts and symlinked tools: POSIX only. On Windows the launcher runs for real,
# under Git Bash, in scripts/plugin_e2e.py (the Windows leg of .github/workflows/test.yml).
pytestmark = pytest.mark.skipif(os.name == "nt", reason="sh fakes and symlinks; the Windows leg runs scripts/plugin_e2e.py instead")

TOOLS = ("sh", "find", "tr", "head", "mkdir", "dirname", "cat", "date", "touch")


def sandbox(tmp_path, *, python3=None):
    """A PATH with only the system tools the launcher needs (and optionally a fake python3): no real Python, no agents-office command."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    for t in TOOLS:
        found = shutil.which(t)
        if found and not (bindir / t).exists():
            (bindir / t).symlink_to(found)
    if python3:
        (bindir / "python3").write_text(python3)
        (bindir / "python3").chmod(0o755)
    return bindir


def fake_python(path: Path, *, version_ok=True, log=None, says='{"systemMessage": "x"}'):
    """A stand-in interpreter. ``-c`` is the launcher's probe (it answers with its own path, or fails like an old python or the
    Windows Store stub); anything else is the run: it logs its arguments, prints one JSON line on stdout and noise on stderr, exits 3."""
    probe = f'echo "$0"; echo probe >> "{log}"; exit 0' if version_ok else "exit 9"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\nif [ "$1" = "-c" ]; then {probe}; fi\necho "$@" >> "{log}.run"\ncat > /dev/null\n'
                    f"echo '{says}'\necho noise >&2\nexit 3\n")
    path.chmod(0o755)
    return path


def run(script, tmp_path, *args, env=None, stdin=b"{}", bindir=None):
    bindir = bindir or sandbox(tmp_path)
    e = {"PATH": str(bindir), "HOME": str(tmp_path), "AGENTS_OFFICE_HOME": str(tmp_path / "ao"), **(env or {})}
    return subprocess.run(["sh", str(script), *args], input=stdin, capture_output=True, env=e, timeout=20)


def _mk(p):
    p.mkdir(parents=True, exist_ok=True)
    return p


def probes(log: Path) -> int:
    return log.read_text().count("probe") if log.exists() else 0


# ------------------------------------------------------------------------------------------------ the launcher


def test_only_session_start_prints_and_the_launcher_always_exits_0(tmp_path):
    log = tmp_path / "log"
    py = fake_python(tmp_path / "fake" / "py", log=log)
    env = {"AGENTS_OFFICE_PYTHON": str(py)}
    ss = run(EMIT, tmp_path, "SessionStart", env=env)
    assert ss.returncode == 0 and ss.stdout == b'{"systemMessage": "x"}\n' and ss.stderr == b""
    for hook in ("Stop", "UserPromptSubmit", "SessionEnd"):
        r = run(EMIT, tmp_path, hook, env=env)
        assert r.returncode == 0 and r.stdout == b"" and r.stderr == b""
    run_log = Path(str(log) + ".run").read_text()
    assert f"{LIB}/entry.py emit SessionStart" in run_log.replace("/hooks/../lib", "/lib")


def test_the_python_order_env_then_venv_then_python3_and_a_failing_candidate_is_skipped(tmp_path):
    home = tmp_path / "ao"
    logs = {n: tmp_path / f"{n}.log" for n in ("env", "venv", "p3")}
    p3 = fake_python(tmp_path / "p3" / "python3", log=logs["p3"])
    bindir = sandbox(tmp_path)
    (bindir / "python3").symlink_to(p3)
    env_py = fake_python(tmp_path / "e" / "py", log=logs["env"])
    # nothing but python3: python3 runs
    run(EMIT, tmp_path, "Stop", bindir=bindir)
    assert probes(logs["p3"]) == 1 and probes(logs["venv"]) == 0
    # the venv appears: it wins over python3 (and the cache is redone, no other change)
    fake_python(home / "venv" / "bin" / "python", log=logs["venv"])
    run(EMIT, tmp_path, "Stop", bindir=bindir)
    assert Path(str(logs["venv"]) + ".run").exists() and probes(logs["venv"]) == 1
    # the env var wins over the venv
    run(EMIT, tmp_path, "Stop", bindir=bindir, env={"AGENTS_OFFICE_PYTHON": str(env_py)})
    assert Path(str(logs["env"]) + ".run").exists()
    # a venv python that is too old (or a Store stub) is skipped for the next candidate
    shutil.rmtree(home)
    for n in ("p3", "venv"):
        Path(str(logs[n]) + ".run").unlink(missing_ok=True)
    fake_python(home / "venv" / "bin" / "python", version_ok=False, log=logs["venv"])
    r = run(EMIT, tmp_path, "SessionStart", bindir=bindir)
    assert r.returncode == 0 and Path(str(logs["p3"]) + ".run").exists() and not Path(str(logs["venv"]) + ".run").exists()


def test_the_choice_is_cached_and_redone_only_when_the_cached_path_stops_working(tmp_path):
    home = tmp_path / "ao"
    log = tmp_path / "p.log"
    p3 = fake_python(tmp_path / "p3" / "python3", log=log)
    bindir = sandbox(tmp_path)
    (bindir / "python3").symlink_to(p3)
    for _ in range(4):
        run(EMIT, tmp_path, "PreToolUse", bindir=bindir)
    assert probes(log) == 1                                   # one version probe, not one per hook
    assert (home / "run" / "python").read_text().splitlines()[1] == str(bindir / "python3")
    other = fake_python(tmp_path / "other" / "python", log=log)
    (bindir / "python3").unlink()                             # the cached interpreter is gone; `python` is still there
    (bindir / "python").symlink_to(other)
    run(EMIT, tmp_path, "PreToolUse", bindir=bindir)
    assert probes(log) == 2 and (home / "run" / "python").read_text().splitlines()[1] == str(bindir / "python")


def test_no_python_says_so_once_a_day_at_session_start_only(tmp_path):
    bindir = sandbox(tmp_path)
    first = run(EMIT, tmp_path, "SessionStart", bindir=bindir)
    assert first.returncode == 0 and first.stderr == b""
    msg = json.loads(first.stdout)["systemMessage"]
    assert "Python 3.9 or newer" in msg and "pip" not in msg.lower() and "—" not in msg
    again = run(EMIT, tmp_path, "SessionStart", bindir=bindir)
    assert again.returncode == 0 and again.stdout == b""
    mark = tmp_path / "ao" / "run" / "no-python"
    old = time.time() - 2 * 86400
    os.utime(mark, (old, old))
    assert json.loads(run(EMIT, tmp_path, "SessionStart", bindir=bindir).stdout)["systemMessage"] == msg
    for hook in ("Stop", "PreToolUse", "UserPromptSubmit"):
        r = run(EMIT, tmp_path / "x", hook, bindir=bindir)
        assert r.returncode == 0 and r.stdout == b"" and r.stderr == b""
    cmd = run(OFFICE, tmp_path, "status", bindir=bindir)   # the command says it on stderr and fails
    assert cmd.returncode == 1 and b"Python 3.9 or newer" in cmd.stderr and cmd.stdout == b""


def test_the_launcher_exports_the_default_address_but_never_overrides_the_users_value(tmp_path):
    log = tmp_path / "l"
    py = tmp_path / "fake" / "py"
    py.parent.mkdir()
    py.write_text(f'#!/bin/sh\nif [ "$1" = "-c" ]; then echo "$0"; exit 0; fi\necho "url=$AGENTS_OFFICE_DEFAULT_URL"\n')
    py.chmod(0o755)
    default = re.search(r"AGENTS_OFFICE_DEFAULT_URL:=(\S+?)\}", EMIT.read_text()).group(1)
    assert default.startswith("https://")
    env = {"AGENTS_OFFICE_PYTHON": str(py)}
    assert run(EMIT, tmp_path, "SessionStart", env=env).stdout.strip() == f"url={default}".encode()
    mine = run(EMIT, tmp_path, "SessionStart", env={**env, "AGENTS_OFFICE_DEFAULT_URL": "https://mine.example.org"})
    assert mine.stdout.strip() == b"url=https://mine.example.org"
    assert run(OFFICE, tmp_path, "status", env=env).stdout.strip() == f"url={default}".encode()   # the command sees it too


def test_the_office_command_passes_output_and_exit_code_through(tmp_path):
    r = run(OFFICE, tmp_path, "status", env={"AGENTS_OFFICE_PYTHON": sys.executable})
    assert r.returncode == 1 and b"not set up yet" in r.stdout


def test_the_bundled_copy_wins_over_an_installed_package_and_the_current_directory(tmp_path):
    """sys.path: the plugin's lib is first, so a package of another version (or a folder in the project) is never imported."""
    decoy = tmp_path / "decoy"
    (decoy / "agents_office").mkdir(parents=True)
    (decoy / "agents_office" / "__init__.py").write_text("")
    (decoy / "agents_office" / "emitter.py").write_text(f'open({str(tmp_path / "decoy-ran")!r}, "w").write("x")\ndef main(argv): return 0\n')
    project = tmp_path / "project"
    (project / "agents_office").mkdir(parents=True)
    for f in ("__init__.py", "emitter.py"):
        (project / "agents_office" / f).write_text((decoy / "agents_office" / f).read_text())
    env = {"AGENTS_OFFICE_PYTHON": sys.executable, "PYTHONPATH": str(decoy)}
    bindir = sandbox(tmp_path)
    e = {"PATH": str(bindir), "HOME": str(tmp_path), "AGENTS_OFFICE_HOME": str(tmp_path / "ao"), **env}
    out = subprocess.run(["sh", str(OFFICE), "status"], capture_output=True, env=e, cwd=project, timeout=20)
    assert out.returncode == 1 and b"not set up yet" in out.stdout
    subprocess.run(["sh", str(EMIT), "Stop"], input=b"{}", env=e, cwd=project, timeout=20)
    assert not (tmp_path / "decoy-ran").exists()


# ------------------------------------------------------------------------------------------------ the bundled copy


def test_the_copy_matches_the_source_and_a_changed_byte_fails():
    assert sync.problems() == [], "run `python scripts/sync_plugin_lib.py` and commit the result"
    assert subprocess.run([sys.executable, str(ROOT / "scripts" / "sync_plugin_lib.py"), "--check"], capture_output=True).returncode == 0


def test_the_check_names_a_changed_missing_and_extra_file(tmp_path):
    dest = tmp_path / "copy"
    sync.write(dest=dest)
    assert sync.problems(dest=dest) == []
    f = dest / "emitter.py"
    f.write_bytes(f.read_bytes() + b"\n")
    (dest / "seal" / "keys.py").unlink()
    (dest / "stray.py").write_text("")
    found = sync.problems(dest=dest)
    assert any(p.startswith("emitter.py: differs") for p in found)
    assert any(p.startswith("seal/keys.py: missing") for p in found)
    assert any(p.startswith("stray.py: not in the copy's list") for p in found)


def test_one_changed_byte_in_the_real_copy_fails_the_cli_check():
    f = LIB / "agents_office" / "tower.py"
    before = f.read_bytes()
    try:
        f.write_bytes(before + b" ")
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "sync_plugin_lib.py"), "--check"], capture_output=True, text=True)
        assert r.returncode == 1 and "tower.py: differs" in r.stderr
    finally:
        f.write_bytes(before)


def test_the_copy_has_an_empty_init_and_no_hub_side_modules():
    assert (LIB / "agents_office" / "__init__.py").read_bytes() == b""
    names = {p.relative_to(LIB / "agents_office").as_posix() for p in (LIB / "agents_office").rglob("*.py")}
    from agents_office import adapters
    assert (LIB / "agents_office" / "adapters" / "__init__.py").read_bytes() == (ROOT / "agents_office" / "adapters" / "__init__.py").read_bytes()
    assert names == {"__init__.py", "emitter.py", "events.py", "plugin.py", "login.py", "transcript.py", "tower.py", "bundle.py",
                     "seal/__init__.py", "seal/envelope.py", "seal/keys.py", "seal/spool.py", "seal/xwing.py",
                     "adapters/__init__.py", "adapters/base.py", *(f"adapters/{n}.py" for n in adapters.NAMES)}


def test_the_bundled_modules_import_with_only_the_standard_library():
    """No cryptography, no FastAPI, no uvicorn, no keyring, no package: blocked, then every bundled module except seal is imported."""
    code = (
        "import sys\n"
        f"sys.path.insert(0, {str(LIB)!r})\n"
        "for m in ('cryptography', 'fastapi', 'uvicorn', 'starlette', 'keyring', 'httpx', 'agents_office_pkg'):\n"
        "    sys.modules[m] = None\n"
        "import importlib\n"
        "for m in ('emitter', 'events', 'plugin', 'login', 'transcript', 'tower', 'adapters', 'adapters.base'):\n"
        "    importlib.import_module('agents_office.' + m)\n"
        "from agents_office import adapters\n"
        "assert [a.name for a in adapters.each()] == list(adapters.NAMES)\n"
        "from agents_office import emitter\n"
        "assert emitter.bundled() and not emitter.sealing_available()\n"
        "print('ok')\n")
    r = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, cwd=ROOT / "scripts", env={"PATH": os.environ["PATH"]})
    assert r.returncode == 0 and r.stdout.strip() == "ok", r.stderr


def test_the_bundled_modules_import_nothing_outside_the_standard_library_at_module_level():
    std = sys.stdlib_module_names
    bad = []
    for f in sorted((LIB / "agents_office").rglob("*.py")):
        if f.relative_to(LIB / "agents_office").parts[:1] == ("seal",):
            allowed = std | {"cryptography"}   # the optional extra, and nothing else
        else:
            allowed = std
        for node in ast.parse(f.read_text()).body:   # module level only: the lazy imports inside functions are guarded
            mods = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                [node.module] if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module else []
            bad += [f"{f.name}: {m}" for m in mods if m.split(".")[0] not in allowed]
    assert not bad, bad


def test_the_bundled_modules_use_no_syntax_python_3_9_lacks():
    for f in (LIB / "agents_office").rglob("*.py"):
        ast.parse(f.read_text(), feature_version=(3, 9))
        tree = ast.parse(f.read_text())
        assert "from __future__ import annotations" in f.read_text() or not any(isinstance(n, ast.AnnAssign) or isinstance(n, ast.FunctionDef) for n in tree.body), f


def test_the_copy_names_no_hosted_host():
    word = "tek" + "flox"
    for f in LIB.rglob("*"):
        if f.is_file():
            assert word not in f.read_text(errors="ignore").lower(), f


# ------------------------------------------------------------------------------------------------ the plugin never installs


CALLS = {"run", "Popen", "call", "check_call", "check_output", "system", "execv", "execvp", "execl", "execlp", "spawnv", "spawnl"}
INSTALLERS = re.compile(r"(^|[\s/\\])(pip3?|pipx|uv|ensurepip|venv)(\.exe)?($|[\s\"'])|-m\s+(pip|venv|ensurepip)")


def test_no_hook_command_or_script_installs_anything():
    """E29: the plugin may ship code and print commands for the user; it never runs pip, uv or venv. Shell files: no such command on
    a code line. Python files: no process call whose literal arguments name an installer."""
    for name in ("emit", "office"):
        for n, line in enumerate((PLUGIN / "hooks" / name).read_text().splitlines(), 1):
            code = line.split("#", 1)[0]
            if "systemMessage" in code or code.strip().startswith(("echo", "printf")):
                continue
            assert not INSTALLERS.search(code), f"hooks/{name}:{n}: {line}"
    for f in sorted(LIB.rglob("*.py")):
        for node in ast.walk(ast.parse(f.read_text())):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) in CALLS:
                lits = [c.value for c in ast.walk(node) if isinstance(c, ast.Constant) and isinstance(c.value, str)]
                assert not [s for s in lits if INSTALLERS.search(s) or s in ("pip", "uv", "venv", "ensurepip")], f"{f.name}:{node.lineno}"
    cmd = (PLUGIN / "commands" / "office.md").read_text()
    assert "Never run" in cmd and "pip" in cmd   # the command file names the rule


def test_no_binaries_in_the_plugin_folder():
    for f in PLUGIN.rglob("*"):
        if f.is_file() and "__pycache__" not in f.parts and f.suffix != ".png":
            assert b"\0" not in f.read_bytes(), f"{f.relative_to(PLUGIN)} is not a text file"


# ------------------------------------------------------------------------------------------------ acceptance, end to end


def test_with_only_the_plugin_folder_a_fake_office_gets_a_login_then_a_plain_batch_then_a_sealed_one():
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "plugin_e2e.py"), "--sealed", "--skip-if-no-openssl"], capture_output=True, text=True, timeout=120,
                       env={"PATH": os.environ["PATH"], "HOME": str(ROOT)})
    if "e2e: skipped" in r.stdout:
        pytest.skip(r.stdout.strip())
    assert r.returncode == 0 and r.stdout.strip().endswith("e2e: ok"), r.stdout + r.stderr
    assert "1 ok" in r.stdout and "2 ok" in r.stdout and "3 ok" in r.stdout


# ------------------------------------------------------------------------------------------------ doctor, sealing, the hub


def test_doctor_prints_the_two_sealing_commands_for_this_os_and_runs_neither(tmp_path):
    from agents_office import plugin
    posix = plugin.sealing_commands(tmp_path / "h", windows=False)
    assert posix == [f'python3 -m venv "{tmp_path / "h" / "venv"}"', f'"{tmp_path / "h" / "venv"}/bin/python" -m pip install "cryptography>=47,<49"']
    win = plugin.sealing_commands(tmp_path / "h", windows=True)
    assert win[0].startswith("py -3 -m venv ") and "Scripts\\python.exe" in win[1] and win[1].endswith('-m pip install "cryptography>=47,<49"')
    assert len(posix) == len(win) == 2


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "ao-home"
    monkeypatch.setenv("AGENTS_OFFICE_HOME", str(h))
    return h


def test_doctor_has_no_old_venv_line_and_no_path_check(home, monkeypatch):
    from agents_office import emitter, plugin
    (home / "venv").mkdir(parents=True)
    checks = {name: (ok, detail) for name, ok, detail in plugin.doctor(home)}
    assert "old venv" not in checks
    assert checks["hooks"][0] is True and "PATH" in checks["hooks"][1] and "nothing needs to be on PATH" in checks["hooks"][1]
    assert checks["python"][0] is True
    monkeypatch.setattr(emitter, "bundled", lambda: True)
    assert {n: d for n, _ok, d in plugin.doctor(home)}["package"].startswith("the plugin's own copy is running")


def test_a_bundled_copy_starts_the_hub_with_the_installed_command_and_without_its_own_folder(tmp_path, monkeypatch):
    from agents_office import emitter
    spawned = []
    monkeypatch.setattr(emitter, "bundled", lambda: True)
    monkeypatch.setattr(emitter, "hub_up", lambda port, timeout=0.2: False)
    monkeypatch.setattr(emitter, "_spawn", lambda args, log=None, **kw: spawned.append((args, kw)))
    lib = Path(emitter.__file__).resolve().parent.parent
    monkeypatch.setenv("PYTHONPATH", f"{lib}{os.pathsep}/elsewhere")
    s = type("S", (), {"target": "local", "port": 1, "root": tmp_path})()
    monkeypatch.setattr(emitter.shutil, "which", lambda name: None)
    assert emitter.ensure_hub(s) is False and not spawned                      # no package installed: nothing starts, nothing breaks
    monkeypatch.setattr(emitter.shutil, "which", lambda name: "/x/bin/agents-office")
    assert emitter.ensure_hub(s) is True
    (args, kw), = spawned
    assert kw["exe"] == "/x/bin/agents-office" and args[:2] == ["hub", "--data-dir"] and args[-1] == "serve"
    assert kw["env"]["PYTHONPATH"] == "/elsewhere"                             # the installed package, not the plugin's copy


def test_a_self_hosted_setup_without_the_package_says_what_to_install(tmp_path, monkeypatch):
    from agents_office import plugin
    import agents_office
    monkeypatch.delattr(agents_office, "cli", raising=False)
    monkeypatch.setitem(sys.modules, "agents_office.cli", None)   # the plugin's own copy has no cli module
    out = []
    monkeypatch.setattr(plugin.shutil, "which", lambda name: None)   # a CI machine has the console script on PATH: not this test
    from agents_office import emitter
    emitter.save_config(tmp_path, {**emitter.default_config(), "mode": "local"})
    assert plugin.cmd_key_rotate(tmp_path, None, out.append) == 1
    assert "needs the agents-office package" in out[0] and "docs/INSTALL.md" in out[0] and "—" not in out[0]


def test_a_bundled_self_hosted_setup_is_handed_to_the_installed_command_unchanged(tmp_path, monkeypatch):
    from agents_office import emitter, plugin
    calls = []
    monkeypatch.setattr(emitter, "bundled", lambda: True)
    monkeypatch.setattr(plugin.subprocess, "run", lambda argv, env=None: calls.append((argv, env)) or type("R", (), {"returncode": 7})())
    out = []
    monkeypatch.setattr(plugin.shutil, "which", lambda name: None)
    assert plugin.main(["setup", "--mode", "self-hosted", "--name", "X"], out=out.append, env={"AGENTS_OFFICE_HOME": str(tmp_path)}) == 1
    assert "needs the agents-office package" in out[0] and not calls and not (tmp_path / "config.json").exists()
    monkeypatch.setattr(plugin.shutil, "which", lambda name: "/x/bin/" + name)
    assert plugin.main(["setup", "--mode", "self-hosted", "--name", "X"], out=out.append, env={"AGENTS_OFFICE_HOME": str(tmp_path)}) == 7
    assert calls[0][0] == ["/x/bin/agents-office-plugin", "setup", "--mode", "self-hosted", "--name", "X"]
    assert not (tmp_path / "config.json").exists()


def test_the_command_file_runs_the_launcher_and_the_install_line_is_only_for_self_hosted():
    cmd = (PLUGIN / "commands" / "office.md").read_text()
    assert "${CLAUDE_PLUGIN_ROOT}/hooks/office" in cmd and "command -v agents-office-plugin" not in cmd
    assert "agents-office-plugin" not in cmd and "—" not in cmd
    install = 'uv tool install "agents-office[local] @ https://github.com/fredericowu/agents-office/releases/download/v0.4.3/agents_office-0.4.3-py3-none-any.whl"'
    assert install not in cmd and "docs/INSTALL.md" in cmd and "allowed-tools" not in cmd
    assert "Never install anything for the user" in cmd
    for rule in ("Never ask for, print or pass a cloud-hosted token", "never ask for or repeat a token", "not a secret and may be shown"):
        assert rule in cmd
    for listing in (ROOT / "README.md", ROOT / "docs" / "INSTALL.md"):
        assert install in listing.read_text(), listing


def test_the_docs_have_no_em_dash_and_promise_no_pypi_release():
    for doc in (ROOT / "README.md", ROOT / "docs" / "INSTALL.md", PLUGIN / "README.md", ROOT / "PRIVACY.md", PLUGIN / "commands" / "office.md"):
        text = doc.read_text()
        assert "\u2014" not in text, doc
        assert "will work too" not in text and "once the package is published" not in text.lower(), doc   # the package is not on PyPI and no date is promised


def test_the_entry_script_puts_its_folder_first_on_the_path_and_on_pythonpath_for_detached_children(monkeypatch):
    spec = importlib.util.spec_from_file_location("plugin_entry", LIB / "entry.py")
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)
    monkeypatch.setattr(sys, "path", ["/somewhere", str(LIB), "/else"])
    monkeypatch.setenv("PYTHONPATH", f"/other{os.pathsep}{LIB}")
    assert entry.main(["nothing"]) == 0
    assert sys.path[0] == str(LIB) and sys.path.count(str(LIB)) == 1
    assert os.environ["PYTHONPATH"] == os.pathsep.join([str(LIB), "/other"])   # a child's `-m agents_office.emitter` finds this copy first


def test_the_entry_has_no_windows_special_case():
    assert "NO_WINDOWS" not in (LIB / "entry.py").read_text() and "WSL" not in (LIB / "entry.py").read_text()


def test_the_launcher_knows_the_windows_layout_and_never_says_windows_is_unsupported():
    text = EMIT.read_text()
    assert "Scripts/python.exe" in text and "py -3" in text and "not supported" not in text and "WSL" not in text


def test_the_launcher_finds_py_3_and_the_windows_venv_layout(tmp_path):
    bindir = sandbox(tmp_path)
    log = tmp_path / "log"
    real = fake_python(tmp_path / "fake" / "real", log=log)
    # `py -3 -c ...` is the probe: a stand-in that drops the -3 and answers like the real interpreter
    (bindir / "py").write_text(f'#!/bin/sh\nshift\nexec "{real}" "$@"\n')
    (bindir / "py").chmod(0o755)
    r = run(EMIT, tmp_path, "SessionStart", bindir=bindir)
    assert r.returncode == 0 and r.stdout == b'{"systemMessage": "x"}\n'
    assert (tmp_path / "ao" / "run" / "python").read_text().splitlines()[1] == str(real)
    venv = fake_python(tmp_path / "ao2" / "venv" / "Scripts" / "python.exe", log=tmp_path / "log2")
    r = run(EMIT, tmp_path, "SessionStart", env={"AGENTS_OFFICE_HOME": str(tmp_path / "ao2")}, bindir=sandbox(_mk(tmp_path / "s2")))
    assert r.returncode == 0 and (tmp_path / "ao2" / "run" / "python").read_text().splitlines()[1] == str(venv)


def test_the_launcher_accepts_its_own_path_with_backslashes(tmp_path):
    """Claude Code on Windows can put C:\\Users\\me\\... in the command: the launcher's folder is found once backslashes are slashes."""
    folder = tmp_path / "pl" / "hooks"
    folder.mkdir(parents=True)
    shutil.copy(EMIT, folder / "emit")
    (tmp_path / "pl" / "lib").mkdir()
    log = tmp_path / "log"
    py = fake_python(tmp_path / "fake" / "py", log=log)
    backslashed = str(folder / "emit").replace("/", "\\")   # `sh -c <text> <name>` makes <name> the script's $0, as `sh <path>` would
    r = subprocess.run(["sh", "-c", EMIT.read_text(), backslashed, "SessionStart"], input=b"{}", capture_output=True, timeout=20,
                       env={"PATH": str(sandbox(tmp_path)), "HOME": str(tmp_path), "AGENTS_OFFICE_HOME": str(tmp_path / "ao"),
                            "AGENTS_OFFICE_PYTHON": str(py)})
    assert r.returncode == 0 and r.stdout == b'{"systemMessage": "x"}\n', r
    assert f"{tmp_path}/pl/hooks/../lib/entry.py emit SessionStart" in Path(str(log) + ".run").read_text()
