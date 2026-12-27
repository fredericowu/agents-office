"""E39: the emitter sends to every configured target (self-hosted and cloud-hosted), each with its own privacy level, seal, spool
and drainer; a refused token is recorded and shown once; a self-hosted hub that is not running is never spooled for unless
auto-start is on."""
import base64
import json
import socket
import time
from pathlib import Path
import urllib.request

import pytest

from agents_office import emitter
from agents_office.seal import KeyStore, Receiver

from test_plugin_emitter import home, payload  # noqa: F401 - the fixture


TOKEN = "TOKEN-CANARY-0123456789"


@pytest.fixture
def both(home, tmp_path, monkeypatch):
    """The local install plus a cloud target (its own key store, a token in the plugin option)."""
    ks = KeyStore(tmp_path / "cloudkeys", use_keyring=False)
    cfg = emitter.load_config(home)
    cfg["cloud"] = {"url": "https://office.example", "hub_key": base64.b64encode(ks.public_key()).decode(), "enabled": True}
    cfg["local"]["enabled"] = True
    emitter.save_config(home, cfg)
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_CLOUD_TOKEN", TOKEN)
    return home, ks


def _fake_post(monkeypatch, answers):
    sent = []

    def fake(s, body, timeout=2.0):
        sent.append((s.target, s.privacy, body))
        return answers[s.target]
    monkeypatch.setattr(emitter, "post", fake)
    monkeypatch.setattr(emitter, "hub_up", lambda port, timeout=0.2: True)
    monkeypatch.setattr(emitter, "ensure_hub", lambda s: False)
    return sent


def test_an_old_config_gives_the_one_target_it_always_had(home):
    cfg = emitter.load_config(home)
    assert [(t.target, t.privacy, t.autostart) for t in emitter.targets(home, cfg, {})] == [("local", "labels", True)]
    cfg["mode"] = "cloud"
    cfg["privacy"]["level"] = "metadata"
    assert [(t.target, t.privacy) for t in emitter.targets(home, cfg, {})] == [("cloud", "metadata")]
    cfg["mode"] = "off"
    assert emitter.targets(home, cfg, {}) == []


def test_both_targets_get_one_sealed_batch_each_with_their_own_privacy(both, monkeypatch):
    h, ks = both
    sent = _fake_post(monkeypatch, {"local": "ok", "cloud": "ok"})
    assert emitter.run("UserPromptSubmit", payload()) == "ok"
    assert [(t, p) for t, p, _ in sent] == [("local", "labels"), ("cloud", "metadata")]
    local_ev = json.loads(Receiver(KeyStore(h / "keys", use_keyring=False)).accept(sent[0][2]).payload)["events"][0]
    cloud_ev = json.loads(Receiver(ks).accept(sent[1][2]).payload)["events"][0]
    assert local_ev["name"] == "myproj" and cloud_ev["name"].startswith("project-") and "myproj" not in json.dumps(cloud_ev)


def test_one_failing_target_never_affects_the_other(both, monkeypatch):
    h, _ = both
    _fake_post(monkeypatch, {"local": "retry", "cloud": "ok"})
    assert emitter.run("UserPromptSubmit", payload()) == "spooled"
    assert len(emitter.spooled(h, "local")) == 1 and emitter.spooled(h, "cloud") == []


def test_an_unauthorized_cloud_is_recorded_asked_every_five_minutes_at_most_and_hinted_once(both, monkeypatch, capsys):
    h, _ = both
    sent = _fake_post(monkeypatch, {"local": "ok", "cloud": "unauthorized"})
    assert emitter.run("UserPromptSubmit", payload()) == "unauthorized"
    assert emitter.run("UserPromptSubmit", payload()) == "unauthorized"
    assert [t for t, _, _ in sent].count("cloud") == 1          # the second hook did not ask again
    assert emitter.spooled(h, "cloud") == []
    st = emitter.read_status(h)["targets"]
    assert st["cloud"]["state"] == "unauthorized" and st["cloud"]["origin"] == "https://office.example" and st["local"]["state"] == "ok"
    capsys.readouterr()
    emitter.run("UserPromptSubmit", payload())
    assert capsys.readouterr().out == ""                         # every other hook is silent
    emitter.run("SessionStart", payload(source="startup"))
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1 and list(json.loads(lines[0])) == ["systemMessage"]
    assert "https://office.example" in lines[0] and TOKEN not in lines[0]
    emitter.run("SessionStart", payload(source="resume"))
    assert capsys.readouterr().out == ""                         # once per 24 h
    st = emitter.read_status(h)
    st["hint_at"] = time.time() - 25 * 3600
    emitter.write_private(emitter.status_path(h), json.dumps(st))
    emitter.run("SessionStart", payload(source="clear"))
    assert capsys.readouterr().out == ""                         # clear and compact never print
    emitter.run("SessionStart", payload(source="resume"))
    assert len(capsys.readouterr().out.splitlines()) == 1
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 400)     # past the retry interval: asked again
    emitter.run("UserPromptSubmit", payload())
    assert [t for t, _, _ in sent].count("cloud") == 2


def test_a_recovered_cloud_clears_the_state(both, monkeypatch, capsys):
    h, _ = both
    _fake_post(monkeypatch, {"local": "ok", "cloud": "unauthorized"})
    emitter.run("UserPromptSubmit", payload())
    st = emitter.read_status(h)
    st["targets"]["cloud"]["last_attempt"] = 0
    emitter.write_private(emitter.status_path(h), json.dumps(st))
    _fake_post(monkeypatch, {"local": "ok", "cloud": "ok"})
    emitter.run("UserPromptSubmit", payload())
    assert emitter.read_status(h)["targets"]["cloud"]["state"] == "ok"
    capsys.readouterr()
    emitter.run("SessionStart", payload(source="startup"))
    assert capsys.readouterr().out == ""


def test_local_without_autostart_and_no_hub_never_spools_or_spawns_and_delivers_once_up(home, monkeypatch):
    cfg = emitter.load_config(home)
    cfg["local"]["autostart"] = False
    emitter.save_config(home, cfg)
    spawned = []
    monkeypatch.setattr(emitter, "_spawn", lambda *a, **k: spawned.append(a))
    posts = []
    monkeypatch.setattr(emitter, "post", lambda s, b, timeout=2.0: posts.append(b) or "ok")
    assert emitter.run("SessionStart", payload(source="startup")) == "down"
    assert emitter.run("UserPromptSubmit", payload()) == "down"
    assert posts == [] and spawned == [] and emitter.spooled(home) == []
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", cfg["local"]["port"]))
        srv.listen()
        assert emitter.run("UserPromptSubmit", payload()) == "ok"
    assert len(posts) == 1


def test_autostart_on_keeps_todays_behaviour(home, monkeypatch):
    started = []
    monkeypatch.setattr(emitter, "ensure_hub", lambda s: started.append(1))
    monkeypatch.setattr(emitter, "post", lambda s, b, timeout=2.0: "retry")
    assert emitter.run("UserPromptSubmit", payload()) == "spooled" and started == [1]


def test_the_sessionstart_parent_makes_no_socket_call(both, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network in the process Claude waits on")
    monkeypatch.setattr(socket, "create_connection", boom)
    monkeypatch.setattr(urllib.request, "urlopen", boom)
    monkeypatch.setattr(emitter, "detach", lambda: False)
    assert emitter.run("SessionStart", payload(source="startup"), inline=False) == "detached"


def test_flat_spool_files_of_an_older_version_move_once_to_the_legacy_target(home, monkeypatch):
    d = emitter.spool_dir(home)
    d.mkdir(parents=True, exist_ok=True)
    (d / "00000000000000000001-aa.aos").write_bytes(b"old")
    posted = []
    monkeypatch.setattr(emitter, "post", lambda s, b, timeout=2.0: posted.append(b) or "ok")
    emitter.run("UserPromptSubmit", payload())
    assert not list(d.glob("*.aos")) and b"old" in posted   # moved into spool/local/, then drained


def test_the_cloud_token_file_is_read_only_when_private(home):
    p = home / "cloud_token"
    p.write_text(TOKEN + "\n")
    p.chmod(0o644)
    assert emitter.cloud_token(home, {}) == ""
    p.chmod(0o600)
    assert emitter.cloud_token(home, {}) == TOKEN
    assert emitter.cloud_token(home, {"CLAUDE_PLUGIN_OPTION_CLOUD_TOKEN": " opt "}) == "opt"


def test_the_token_never_reaches_stdout_status_hub_log_or_spool_names(both, monkeypatch, capsys):
    h, _ = both
    _fake_post(monkeypatch, {"local": "retry", "cloud": "unauthorized"})
    emitter.run("SessionStart", payload(source="startup"))
    emitter.run("UserPromptSubmit", payload())
    emitter.run("SessionStart", payload(source="startup"))
    seen = capsys.readouterr().out
    names = " ".join(str(p.relative_to(h)) for p in h.rglob("*"))
    texts = [p.read_text(errors="ignore") for p in h.rglob("*.json")] + [p.read_text(errors="ignore") for p in (h / "run").glob("*.log")]
    assert TOKEN not in seen + names + "".join(texts)
    assert oct(emitter.status_path(h).stat().st_mode & 0o777) == "0o600"


def test_a_target_uses_its_own_privacy_whether_or_not_it_is_the_legacy_mode(both):
    h, _ = both
    cfg = emitter.load_config(h)
    cfg["mode"], cfg["privacy"]["level"], cfg["cloud"]["privacy"] = "cloud", "labels", "metadata"
    assert {t.target: t.privacy for t in emitter.targets(h, cfg, {})} == {"local": "labels", "cloud": "metadata"}
    assert {t.target: t.privacy for t in emitter.targets(h, cfg, {"CLAUDE_PLUGIN_OPTION_PRIVACY": "labels"})}["cloud"] == "labels"


def test_clear_ends_the_sessions_on_every_target(both, monkeypatch):
    from agents_office import plugin
    h, _ = both
    sent = _fake_post(monkeypatch, {"local": "ok", "cloud": "ok"})
    emitter.run("UserPromptSubmit", payload())
    sent.clear()
    out = []
    assert plugin.main(["clear"], out=out.append) == 0
    assert sorted(t for t, _, _ in sent) == ["cloud", "local"]


def test_a_flat_spool_is_not_moved_when_nothing_is_connected(home):
    d = emitter.spool_dir(home)
    d.mkdir(parents=True, exist_ok=True)
    (d / "1-aa.aos").write_bytes(b"x")
    assert emitter.migrate_spool(home, "off") == 0 and (d / "1-aa.aos").exists()

# ------------------------------------------------------------------------------------------------ the surface (plugin command, shim)


def _plugin(args, home):
    from agents_office import plugin
    out = []
    return plugin.main(args, out=out.append), out


def test_setup_keeps_the_other_target_and_disconnect_stops_one(home, tmp_path, monkeypatch):
    ks = KeyStore(tmp_path / "ck", use_keyring=False)
    key = base64.b64encode(ks.public_key()).decode()
    cfg = emitter.load_config(home)
    assert _plugin(["setup", "--mode", "cloud-hosted", "--cloud-url", "https://office.example", "--hub-key", key], home)[0] == 0
    cfg = emitter.load_config(home)
    assert cfg["mode"] == "cloud" and cfg["local"]["enabled"] is True and cfg["cloud"]["enabled"] is True
    assert cfg["local"]["privacy"] == "labels"          # the local target keeps the level it had
    got = {t.target: t.privacy for t in emitter.targets(home, cfg, {})}
    assert got == {"local": "labels", "cloud": "metadata"}
    code, out = _plugin(["disconnect", "cloud-hosted"], home)
    cfg = emitter.load_config(home)
    assert code == 0 and cfg["mode"] == "local" and [t.target for t in emitter.targets(home, cfg, {})] == ["local"]
    assert _plugin(["disconnect", "self-hosted"], home)[0] == 0
    assert emitter.targets(home, emitter.load_config(home), {}) == [] and emitter.load_config(home)["mode"] == "off"


def test_setup_no_autostart_and_a_fresh_cloud_install_has_no_local_target(tmp_path, monkeypatch):
    h = tmp_path / "fresh"
    monkeypatch.setenv("AGENTS_OFFICE_HOME", str(h))
    key = base64.b64encode(KeyStore(tmp_path / "k2", use_keyring=False).public_key()).decode()
    assert _plugin(["setup", "--mode", "cloud-hosted", "--cloud-url", "https://office.example", "--hub-key", key], h)[0] == 0
    assert [t.target for t in emitter.targets(h, emitter.load_config(h), {})] == ["cloud"]
    assert _plugin(["setup", "--mode", "self-hosted", "--no-autostart", "--no-start"], h)[0] == 0
    cfg = emitter.load_config(h)
    assert cfg["local"]["autostart"] is False
    assert {t.target: t.autostart for t in emitter.targets(h, cfg, {})} == {"local": False, "cloud": False}
    assert sorted(t.target for t in emitter.targets(h, cfg, {})) == ["cloud", "local"]


def test_status_and_doctor_show_each_target_and_a_refused_token(both, monkeypatch):
    from agents_office import plugin
    h, _ = both
    _fake_post(monkeypatch, {"local": "ok", "cloud": "unauthorized"})
    emitter.run("UserPromptSubmit", payload())
    monkeypatch.setattr(plugin, "_status_body", lambda port, timeout=1.5: None)
    info = plugin.status_info(h)
    assert info["targets"]["cloud"]["state"] == "unauthorized" and info["targets"]["local"]["hub"] == "down"
    assert info["targets"]["cloud"]["token"] == "present"
    out = []
    plugin.cmd_status(h, type("A", (), {"json": False})(), out.append)
    assert any("refused" in line for line in out) and TOKEN not in "\n".join(out)
    checks = {name: ok for name, ok, _ in plugin.doctor(h)}
    assert checks["cloud connection"] is False


def test_the_shim_passes_stdout_for_sessionstart_only(tmp_path):
    import subprocess
    from test_plugin_emitter import PLUGIN
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "agents-office-emit"
    fake.write_text('#!/bin/sh\necho \'{"systemMessage": "x"}\'\necho err >&2\nexit 3\n')
    fake.chmod(0o755)
    env = {"HOME": str(tmp_path), "PATH": f"{bindir}:/usr/bin:/bin"}
    ss = subprocess.run([str(PLUGIN / "hooks" / "emit"), "SessionStart"], input=b"{}", capture_output=True, timeout=10, env=env)
    assert ss.returncode == 0 and ss.stdout == b'{"systemMessage": "x"}\n' and ss.stderr == b""
    for hook in ("Stop", "UserPromptSubmit", "SessionEnd"):
        r = subprocess.run([str(PLUGIN / "hooks" / "emit"), hook], input=b"{}", capture_output=True, timeout=10, env=env)
        assert r.returncode == 0 and r.stdout == b"" and r.stderr == b""


def test_hook_shim_passes_stdout_for_sessionstart_only(tmp_path):
    import os
    import subprocess
    bindir = tmp_path / "bin"
    bindir.mkdir()
    stub = bindir / "agents-office-emit"
    stub.write_text('#!/bin/sh\necho \'{"systemMessage":"x"}\'\necho err >&2\n')
    stub.chmod(0o755)
    shim = Path(__file__).resolve().parents[1] / "plugins" / "agents-office" / "hooks" / "emit"
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"}

    def run(hook):
        r = subprocess.run(["sh", str(shim), hook], capture_output=True, text=True, env=env)
        return r.returncode, r.stdout, r.stderr
    assert run("SessionStart") == (0, '{"systemMessage":"x"}\n', "")
    assert run("UserPromptSubmit") == (0, "", "")
