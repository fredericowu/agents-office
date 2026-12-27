"""E43: the emitter, the login child and the hook launcher on native Windows (and the same code paths on every other system).

Most tests run everywhere: the code they cover has no Windows-only branch. The few that need a real Windows are marked and skipped
elsewhere; they run on the Windows leg of .github/workflows/test.yml.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agents_office import emitter, plugin

ROOT = Path(__file__).resolve().parent.parent
NT = pytest.mark.skipif(os.name != "nt", reason="needs native Windows (runs on the Windows CI leg)")


def _settings(**kw):
    return emitter.Settings(root=Path("/x"), mode="cloud", privacy="labels", paused=False, url="", token="", public_key=None, port=1, **kw)


# ------------------------------------------------------------------------------------------------ paths and payloads


@pytest.mark.parametrize("cwd,label", [
    ("/home/u/proj", "proj"),
    ("C:\\Users\\x\\proj", "proj"),
    ("C:\\Users\\x\\proj\\", "proj"),
    ("C:/Users/x/proj", "proj"),
    ("\\\\server\\share\\proj", "proj"),
    ("\\\\server\\share\\My Project", "My Project"),
    ("C:\\Users\\x\\proj/sub", "sub"),
])
def test_project_label_takes_the_last_folder_of_a_posix_windows_or_unc_path(cwd, label):
    assert emitter.project_label(cwd, _settings(), b"k" * 32) == label


def test_a_hashed_label_is_the_same_for_the_same_windows_path():
    s = _settings()
    s.privacy = "metadata"
    a = emitter.project_label("C:\\Users\\x\\proj", s, b"k" * 32)
    assert a.startswith("project-") and a == emitter.project_label("C:\\Users\\x\\proj", s, b"k" * 32) and "proj" not in a[8:]


class _Stream:
    def __init__(self, raw):
        import io
        self.buffer = io.BytesIO(raw)


def test_the_payload_may_carry_a_utf8_bom_and_crlf():
    doc = '{\r\n  "session_id": "s1",\r\n  "cwd": "C:\\\\Users\\\\x\\\\proj"\r\n}\r\n'
    assert emitter.read_payload(_Stream(b"\xef\xbb\xbf" + doc.encode()))["cwd"] == "C:\\Users\\x\\proj"
    assert emitter.read_payload(_Stream(doc.encode()))["session_id"] == "s1"
    assert emitter.read_payload(_Stream(b"\xef\xbb\xbfnot json")) == {}


# ------------------------------------------------------------------------------------------------ locks


def test_a_lock_is_exclusive_and_released_on_close(tmp_path):
    p = tmp_path / "x.lock"
    a = emitter._lock(p)
    assert a is not None
    assert emitter._lock(p) is None   # held: the second taker is told so, without waiting
    os.close(a)
    b = emitter._lock(p)
    assert b is not None
    os.close(b)


def test_a_lock_is_exclusive_across_processes(tmp_path):
    p = tmp_path / "x.lock"
    held = emitter._lock(p)
    code = "import sys; from pathlib import Path; from agents_office import emitter; sys.exit(0 if emitter._lock(Path(sys.argv[1])) is None else 1)"
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    assert subprocess.run([sys.executable, "-c", code, str(p)], env=env, timeout=30).returncode == 0
    os.close(held)
    assert subprocess.run([sys.executable, "-c", code, str(p)], env=env, timeout=30).returncode == 1   # free now: it took the lock


def test_many_hooks_at_once_never_corrupt_status_json(tmp_path):
    code = ("import sys, time; from pathlib import Path; from agents_office import emitter\n"
            "root = Path(sys.argv[1]); n = sys.argv[2]\n"
            "for i in range(15): emitter.update_status(root, lambda d: d.setdefault('t', {}).__setitem__(f'{n}-{i}', i))\n")
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    root = tmp_path / "ao"
    emitter._private_dir(root)
    procs = [subprocess.Popen([sys.executable, "-c", code, str(root), str(k)], env=env) for k in range(6)]
    assert [p.wait(timeout=120) for p in procs] == [0] * 6
    doc = json.loads(emitter.status_path(root).read_text())   # valid JSON, and no update was lost
    assert len(doc["t"]) == 6 * 15


# ------------------------------------------------------------------------------------------------ files


def test_replace_waits_for_a_target_that_is_open_elsewhere(tmp_path, monkeypatch):
    real = os.replace
    calls = []

    def flaky(a, b):
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError("in use")
        real(a, b)

    monkeypatch.setattr(emitter.os, "replace", flaky)
    (tmp_path / "a").write_text("1")
    emitter.replace_file(tmp_path / "a", tmp_path / "b")
    assert len(calls) == 3 and (tmp_path / "b").read_text() == "1"
    monkeypatch.setattr(emitter.os, "replace", lambda a, b: (_ for _ in ()).throw(PermissionError("always")))
    with pytest.raises(PermissionError):
        emitter.replace_file(tmp_path / "b", tmp_path / "c", tries=3)


def test_the_spool_write_waits_too(tmp_path, monkeypatch):
    from agents_office.seal import Spool
    real, calls = os.replace, []

    def flaky(a, b):
        calls.append(1)
        if len(calls) < 2:
            raise PermissionError("in use")
        real(a, b)

    monkeypatch.setattr(os, "replace", flaky)
    f = Spool(tmp_path / "sp").write(b"blob")
    assert f.read_bytes() == b"blob" and len(calls) == 2


def test_the_token_a_login_saved_is_read_back_by_a_hook(tmp_path):
    root = tmp_path / "ao"
    emitter.write_private(root / "cloud_token", "awoi_TOKEN\n")
    assert emitter.cloud_token(root, {}) == "awoi_TOKEN"
    assert emitter.cloud_token(tmp_path / "none", {}) == ""


def test_the_data_dir_gets_a_user_only_acl_once_when_it_is_first_made(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(emitter.subprocess, "run", lambda cmd, **k: calls.append(cmd))
    monkeypatch.setattr(emitter, "_windows", lambda: True)
    monkeypatch.setenv("USERNAME", "me")
    top = tmp_path / "new"
    monkeypatch.setenv("AGENTS_OFFICE_HOME", str(top))
    emitter._private_dir(top / "run" / "sessions")
    assert [c[0] for c in calls] == ["icacls"] and calls[0][1] == str(top)   # the first folder made, once; the rest inherit
    assert calls[0][2:] == ["/inheritance:r", "/grant:r", "me:(OI)(CI)F"]
    emitter._private_dir(top / "run" / "sessions")   # already there: nothing runs on the hook path
    emitter._private_dir(top / "spool")
    assert len(calls) == 1


def test_doctor_reports_the_acl_on_windows_and_never_the_mode_bits(tmp_path, monkeypatch):
    class R:
        stdout = "C:\\x me:(OI)(CI)(F)\n"

    monkeypatch.setattr(plugin.subprocess, "run", lambda *a, **k: R)
    assert plugin.acl_report(tmp_path)[0] is True
    R.stdout = "C:\\x me:(F)\n BUILTIN\\Users:(RX)\n"
    ok, detail = plugin.acl_report(tmp_path)
    assert ok is False and "BUILTIN\\Users" in detail and "icacls" in detail


@NT
def test_on_windows_the_data_dir_is_private_to_the_user(tmp_path):
    root = tmp_path / "ao"
    emitter.write_private(root / "run" / "x.json", "{}")
    out = subprocess.run(["icacls", str(root)], capture_output=True, text=True).stdout
    assert os.environ["USERNAME"].lower() in out.lower()
    assert not any(b.lower() in out.lower() for b in ("Everyone", "BUILTIN\\Users", "Authenticated Users")), out
    assert plugin.acl_report(root)[0] is True
    f = root / "run" / "x.json"   # a file made later inherits it
    assert "Everyone" not in subprocess.run(["icacls", str(f)], capture_output=True, text=True).stdout


# ------------------------------------------------------------------------------------------------ the detached child


def test_a_detached_child_starts_without_a_session_on_posix_and_with_flags_on_windows(monkeypatch):
    got = emitter._popen_kwargs()
    if os.name == "nt":
        assert got["creationflags"] & 0x8 and got["creationflags"] & 0x200 and got["creationflags"] & 0x08000000
    else:
        assert got == {"start_new_session": True, "close_fds": True}
    monkeypatch.setattr(emitter, "_windows", lambda: True)
    assert emitter._popen_kwargs()["creationflags"] == 0x8 | 0x200 | 0x08000000 and "start_new_session" not in emitter._popen_kwargs()


def test_the_events_go_to_the_child_on_stdin_never_on_the_command_line(tmp_path, monkeypatch):
    seen = {}

    class P:
        class stdin:
            written = b""

            @classmethod
            def write(cls, b):
                cls.written += b

            @classmethod
            def close(cls):
                seen["closed"] = True

    def popen(cmd, **k):
        seen["cmd"], seen["kw"] = cmd, k
        return P

    monkeypatch.setattr(emitter.subprocess, "Popen", popen)
    monkeypatch.setenv("AGENTS_OFFICE_HOME", str(tmp_path))
    assert emitter.spawn_job({"kind": "send", "events": [["cloud", {"kind": "stop", "session": "SECRET-CANARY"}]]}) is True
    assert seen["cmd"][1:] == ["-m", "agents_office.emitter", "--job"] and "SECRET-CANARY" not in " ".join(seen["cmd"])
    assert json.loads(P.stdin.written)["events"][0][1]["session"] == "SECRET-CANARY" and seen["closed"]
    assert seen["kw"]["stdin"] == subprocess.PIPE and seen["kw"]["stdout"] == subprocess.DEVNULL
    monkeypatch.setattr(emitter.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(OSError("no")))
    assert emitter.spawn_job({"kind": "send"}) is False


def test_when_no_child_can_start_the_hook_still_delivers_in_process(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(emitter, "spawn_job", lambda *a, **k: False)
    monkeypatch.setattr(emitter, "_send_all", lambda evs, hook, legacy="": sent.append(hook) or "ok")
    monkeypatch.setenv("AGENTS_OFFICE_HOME", str(tmp_path))
    cfg = emitter.default_config()
    cfg["local"]["autostart"] = False
    emitter.save_config(tmp_path, cfg)
    assert emitter.run("Stop", {"session_id": "s", "cwd": "/p"}, {**os.environ}, inline=False) == "ok" and sent == ["Stop"]


def test_a_stop_hook_returns_before_the_send_ends_and_the_event_still_arrives(tmp_path):
    """A hub that answers after 2 s: the hook process exits first; the detached child then delivers."""
    import http.server
    import threading
    got = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("content-length") or 0))
            time.sleep(1.5)
            got.append(body)
            self.send_response(200)
            self.send_header("content-length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    home = tmp_path / "ao"
    cfg = emitter.default_config()
    cfg["mode"] = "local"
    cfg["local"] = {"port": srv.server_address[1], "autostart": False}
    emitter.save_config(home, cfg)
    emitter.write_private(home / "ingest_token", "tok")
    from agents_office.seal import KeyStore
    emitter.write_private(home / "hub_public.key", KeyStore(tmp_path / "keys", use_keyring=False).public_key())
    env = {**os.environ, "AGENTS_OFFICE_HOME": str(home), "PYTHONPATH": str(ROOT)}
    env.pop("AGENTS_OFFICE_INLINE", None)
    t0 = time.monotonic()
    r = subprocess.run([sys.executable, "-m", "agents_office.emitter", "Stop"], input=b'{"session_id":"s1","cwd":"/p"}',
                       capture_output=True, env=env, timeout=30)
    took = time.monotonic() - t0
    assert r.returncode == 0 and r.stdout == b""
    assert took < 1.4 and not got   # back before the hub's answer
    for _ in range(100):
        if got:
            break
        time.sleep(0.1)
    srv.shutdown()
    assert len(got) == 1


def test_a_job_child_that_cannot_read_or_run_its_job_leaves_a_line_in_the_log(tmp_path):
    home = tmp_path / "ao"
    (home / "run").mkdir(parents=True)
    env = {**os.environ, "AGENTS_OFFICE_HOME": str(home), "PYTHONPATH": str(ROOT)}
    for data in (b"garbage", b"{\"kind\": \"login\"}"):   # unreadable stdin; a login job with no base address
        r = subprocess.run([sys.executable, "-m", "agents_office.emitter", "--job"], input=data, capture_output=True, env=env, timeout=30)
        assert r.returncode == 0 and r.stdout == b""
        assert b"job" in r.stderr and b"garbage" not in r.stderr
    # through spawn_job: the child's stderr lands in run/job.log, a private file next to the other logs
    emitter_home = emitter._root_of_env
    try:
        emitter._root_of_env = lambda: home
        assert emitter.spawn_job({"kind": "nope"}, env=env) is True
    finally:
        emitter._root_of_env = emitter_home
    assert (home / "run" / emitter.JOB_LOG).is_file()
    r = subprocess.run([sys.executable, "-m", "agents_office.emitter", "--job"], input=b"garbage", env=env, timeout=30,
                       stderr=open(home / "run" / emitter.JOB_LOG, "ab"))
    assert b"no readable job" in (home / "run" / emitter.JOB_LOG).read_bytes()


def test_batches_written_within_one_clock_tick_keep_their_order(tmp_path, monkeypatch):
    """Windows' clock ticks in ~16 ms steps: the spool names must still sort in the order the batches were written."""
    from agents_office.seal import Spool
    monkeypatch.setattr(time, "time_ns", lambda: 1_700_000_000_000_000_000)
    sp = Spool(tmp_path / "sp")
    for i in range(6):
        sp.write(bytes([9 - i]) * 8)   # content that sorts opposite to the write order
    assert [f.read_bytes()[0] for f in sp.files()] == [9, 8, 7, 6, 5, 4]
