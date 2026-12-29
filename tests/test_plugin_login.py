"""``agents-office-plugin login`` and the first-run SessionStart offer, against a fake office.

Nothing here touches a real office: ``plugin._office_call`` is replaced by ``FakeOffice``, and every value is obviously fake. The
default office address is read from the plugin's shim, never written in this file."""

import base64
import json
import os
import re
import socket
import stat
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from agents_office import emitter, login, plugin
from agents_office.seal import KeyStore

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugins" / "agents-office"
URL = "https://OFFICE.example.com"
DEVICE = "awod_FAKEID_" + "F" * 40
USER = "BCDF-GHJK"
TOKEN = "awoi_FAKETOKEN_FAKESECRETFAKESECRET"


@pytest.fixture
def key(tmp_path):
    return KeyStore(tmp_path / "k", use_keyring=False).public_key()


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "office"
    monkeypatch.setenv("AGENTS_OFFICE_HOME", str(h))
    monkeypatch.setenv("AGENTS_OFFICE_INLINE", "1")
    for k in ("CLAUDE_PLUGIN_OPTION_CLOUD_TOKEN", "CLAUDE_PLUGIN_OPTION_MODE", "CLAUDE_PLUGIN_OPTION_CLOUD_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("AGENTS_OFFICE_DEFAULT_URL", URL)
    monkeypatch.setattr(login.time, "sleep", lambda s: None)
    return h


class FakeOffice:
    """Stands in for ``_office_call``. ``pending`` token polls answer authorization_pending, then the token answer."""

    def __init__(self, key, pending=0, start=None, token=None, uri=None, rename=(200, {"name": "ok"})):
        self.key, self.pending, self.calls = key, pending, []
        self._start, self._token, self._uri, self._rename = start, token, uri, rename

    def __call__(self, method, url, body=None, token="", timeout=15.0):
        self.calls.append((method, url, body))
        if url.endswith("/ingest/v1/office"):
            assert method == "PUT" and token == TOKEN
            return self._rename
        if url.endswith("/device/start"):
            if self._start is not None:
                return self._start
            return 200, {"device_code": DEVICE, "user_code": USER, "verification_uri": URL + "/connect.html",
                         "verification_uri_complete": self._uri or f"{URL}/connect.html?code={USER}", "expires_in": 600, "interval": 3}
        assert url.endswith("/device/token") and body == {"device_code": DEVICE}
        if self._token is not None:
            return self._token
        if self.pending > 0:
            self.pending -= 1
            return 400, {"error": "authorization_pending"}
        return 200, {"token": TOKEN, "token_id": "t1", "install": "laptop", "expires_at": time.time() + 90 * 86400,
                     "key_id": "ab", "public_key": base64.b64encode(self.key).decode(), "accepted": ["ab"],
                     "office_url": URL + "/"}

    def renames(self):
        return [c for c in self.calls if c[1].endswith("/ingest/v1/office")]

    def starts(self):
        return [c for c in self.calls if c[1].endswith("/device/start")]

    def polls(self):
        return [c for c in self.calls if c[1].endswith("/device/token")]


def run(argv):
    out = []
    return plugin.main(argv, out=out.append), out


def tree_text(h):
    return {str(p): p.read_bytes() for p in h.rglob("*") if p.is_file()}


def nothing_written(h):
    assert not (h / "cloud_token").exists() and not (h / "config.json").exists()


def payload(**extra):
    return {"session_id": "SESSION-0001", "cwd": "/home/u/proj", "source": "startup", **extra}


# ------------------------------------------------------------------------------------------------ the command


def test_login_happy_path_pending_then_approved(home, key, monkeypatch):
    office = FakeOffice(key, pending=3)
    monkeypatch.setattr(plugin, "_office_call", office)
    sleeps = []
    monkeypatch.setattr(login.time, "sleep", sleeps.append)
    monkeypatch.setattr(socket, "gethostname", lambda: "my laptop.local")
    opened = []
    monkeypatch.setattr(login.webbrowser, "open", lambda u: opened.append(u) or True)
    rc, out = run(["login", URL + "/", "--name", "Desk"])
    assert rc == 0
    assert office.starts()[0][2] == {"install": "my laptop.local"}
    assert len(office.polls()) == 4 and sleeps == [3.0] * 4   # never faster than the interval the office gave
    assert opened == [f"{URL}/connect.html?code={USER}"]
    text = "\n".join(out)
    assert USER in text and f"{URL}/connect.html" in text and "approve only if you just started" in text
    assert "connected  " + URL in text
    f = home / "cloud_token"
    assert f.read_text() == TOKEN and (os.name == "nt" or stat.S_IMODE(f.stat().st_mode) == 0o600)
    cfg = emitter.load_config(home)
    assert cfg["mode"] == "cloud" and cfg["cloud"]["url"] == URL and cfg["office"]["name"] == "Desk"
    assert [t.target for t in emitter.targets(home, cfg, {})] == ["cloud"]


def test_the_device_code_and_the_token_never_leave_memory_except_the_token_file(home, key, monkeypatch, caplog):
    monkeypatch.setattr(plugin, "_office_call", FakeOffice(key, pending=1))
    monkeypatch.setattr(login.webbrowser, "open", lambda u: True)
    with caplog.at_level("DEBUG"):
        rc, out = run(["login", URL])
    assert rc == 0
    blob = "\n".join(out) + caplog.text
    for secret in (DEVICE, TOKEN, "FAKESECRET", "FFFFFFFF"):
        assert secret not in blob
    for path, data in tree_text(home).items():
        assert DEVICE.encode() not in data and b"FFFFFFFF" not in data, path
        if not path.endswith("cloud_token"):
            assert TOKEN.encode() not in data and b"FAKESECRET" not in data, path


def test_login_without_a_browser_prints_the_address_and_code_only(home, key, monkeypatch):
    monkeypatch.setattr(plugin, "_office_call", FakeOffice(key))
    monkeypatch.setattr(login.webbrowser, "open", lambda u: pytest.fail("a browser was opened"))
    rc, out = run(["login", "--no-browser"])   # the address comes from the shim's default
    assert rc == 0 and any(USER in line for line in out) and not any("opened" in line for line in out)


def test_login_expired_saves_nothing(home, key, monkeypatch):
    monkeypatch.setattr(plugin, "_office_call", FakeOffice(key, token=(400, {"error": "expired_token"})))
    rc, out = run(["login", URL, "--no-browser"])
    assert rc == 1 and any("expired" in line for line in out)
    nothing_written(home)


def test_login_denied_stops_at_once(home, key, monkeypatch):
    office = FakeOffice(key, token=(400, {"error": "access_denied"}))
    monkeypatch.setattr(plugin, "_office_call", office)
    rc, out = run(["login", URL, "--no-browser"])
    assert rc == 1 and any("denied" in line for line in out) and len(office.polls()) == 1
    nothing_written(home)


def test_a_400_slow_down_backs_the_interval_off(key):
    answers = iter([(400, {"error": "slow_down"}), (400, {"error": "slow_down"}), (200, {"token": TOKEN})])
    sleeps = []
    st = login.Started(DEVICE, USER, URL + "/connect.html", 3.0, 600.0)
    got, _ = login.poll(URL, st, lambda *a, **k: next(answers), sleeps.append, lambda: 0.0)
    assert got == "ok" and sleeps == [3.0, 6.0, 12.0]


def test_an_offered_stamp_with_no_live_child_becomes_a_reminder(home, key, monkeypatch, said):
    office = FakeOffice(key)
    monkeypatch.setattr(plugin, "_office_call", office)
    login._claim(home, time.time() - login.MAX_WAIT_S - login.OFFER_GRACE_S - 5)   # the child died: nothing moved it on
    assert emitter.run("SessionStart", payload(), {**os.environ}) == "login_hint"
    assert len(said) == 1 and "/agents-office:office login" in said[0] and not office.calls
    assert stamp(home)["state"] == "pending"


def test_a_fresh_offered_stamp_is_left_alone(home, key, monkeypatch, said):
    monkeypatch.setattr(plugin, "_office_call", FakeOffice(key))
    login._claim(home, time.time())
    assert emitter.run("SessionStart", payload(), {**os.environ}) == "no_setup" and not said


@pytest.mark.parametrize("answer,words", [
    ((404, {}), "cloud connect turned on"), ((429, {"error": "slow_down"}), "too many logins"),
    ((503, {"error": "busy"}), "busy or unavailable"), ((0, {}), "did not answer"), ((403, {"error": "origin_refused"}), "403"),
    ((400, {"error": "invalid_request"}), "not a valid login"),
])
def test_start_failures_are_one_readable_line_and_never_poll(home, key, monkeypatch, answer, words):
    office = FakeOffice(key, start=answer)
    monkeypatch.setattr(plugin, "_office_call", office)
    rc, out = run(["login", URL, "--no-browser"])
    assert rc == 1 and len(out) == 1 and words in out[0] and office.polls() == []
    nothing_written(home)


def test_a_poll_with_no_answer_or_a_503_is_a_retry_not_a_failure(home, key, monkeypatch):
    seq = iter([(0, {}), (503, {"error": "token_store_unavailable"}), (0, {})])
    office = FakeOffice(key)
    real = office.__call__

    def flaky(method, url, body=None, token="", timeout=15.0):
        if url.endswith("/device/token"):
            nxt = next(seq, None)
            if nxt is not None:
                office.calls.append((method, url, body))
                return nxt
        return real(method, url, body, token, timeout)

    monkeypatch.setattr(plugin, "_office_call", flaky)
    rc, _ = run(["login", URL, "--no-browser"])
    assert rc == 0 and (home / "cloud_token").is_file()


def test_the_poll_stops_when_the_office_turns_cloud_connect_off_or_keeps_answering_oddly(home, key, monkeypatch):
    monkeypatch.setattr(plugin, "_office_call", FakeOffice(key, token=(404, {})))
    rc, out = run(["login", URL, "--no-browser"])
    assert rc == 1 and any("cloud connect turned on" in line for line in out)
    office = FakeOffice(key, token=(418, {}))
    monkeypatch.setattr(plugin, "_office_call", office)
    assert run(["login", URL, "--no-browser"])[0] == 1 and len(office.polls()) == login.BAD_ANSWERS_MAX
    nothing_written(home)


def test_the_poll_gives_up_at_the_deadline(home, key):
    office = FakeOffice(key, token=(400, {"error": "authorization_pending"}))
    now = [1000.0]

    def sleep(s):
        now[0] += s

    out = []
    rc, outcome = login.run_flow(home, URL, type("A", (), {"name": None, "privacy": None})(), out.append, open_browser=False,
                                 call=office, sleep=sleep, clock=lambda: now[0])
    assert (rc, outcome) == (1, "timeout") and now[0] - 1000.0 <= 603 and any("10 minutes" in line for line in out)
    nothing_written(home)


@pytest.mark.parametrize("uri", [
    "https://evil.example.net/connect.html?code=BCDF-GHJK", "http://OFFICE.example.com/connect.html?code=BCDF-GHJK",
    "https://OFFICE.example.com.evil.net/x", "https://user@OFFICE.example.com/x", "javascript:alert(1)", "https://OFFICE.example.com:8443/x", "connect.html",
])
def test_an_address_on_another_origin_or_over_http_opens_and_prints_nothing(home, key, monkeypatch, uri):
    office = FakeOffice(key, uri=uri)
    monkeypatch.setattr(plugin, "_office_call", office)
    monkeypatch.setattr(login.webbrowser, "open", lambda u: pytest.fail("opened " + u))
    rc, out = run(["login", URL])
    assert rc == 1 and office.polls() == [] and len(out) == 1 and "not a valid login" in out[0]
    assert USER not in out[0] and "evil" not in out[0]
    nothing_written(home)


def test_a_redirect_is_not_followed(tmp_path):
    hits = []

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            hits.append(self.path)
            self.rfile.read(int(self.headers.get("Content-Length") or 0))   # drain the body: closing on unread data resets the socket
            self.send_response(302 if self.path == "/ingest/v1/device/start" else 200)
            if self.path == "/ingest/v1/device/start":
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/elsewhere")
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        st, status, reason = login.start(f"http://127.0.0.1:{srv.server_port}", plugin._office_call)
    finally:
        srv.shutdown()
    assert st is None and status == 302 and reason == "unexpected" and hits == ["/ingest/v1/device/start"]


def test_login_needs_an_https_address_and_names_the_way_to_pass_one(home, monkeypatch):
    office = FakeOffice(b"")
    monkeypatch.setattr(plugin, "_office_call", office)
    assert run(["login", "http://OFFICE.example.com"])[0] == 2
    monkeypatch.delenv("AGENTS_OFFICE_DEFAULT_URL")
    rc, out = run(["login"])
    assert rc == 2 and "login https://" in out[0] and office.calls == []


def test_the_cloud_url_option_beats_the_default(home, key, monkeypatch):
    office = FakeOffice(key)
    monkeypatch.setattr(plugin, "_office_call", office)
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_CLOUD_URL", URL)
    monkeypatch.setenv("AGENTS_OFFICE_DEFAULT_URL", "https://other.example.org")
    assert run(["login", "--no-browser"])[0] == 0
    assert office.calls[0][1].startswith(URL)


def test_a_second_login_while_one_waits_is_refused_in_one_line(home, monkeypatch):
    lock = emitter._lock(home / "run" / login.LOCK)
    try:
        monkeypatch.setattr(plugin, "_office_call", lambda *a, **k: pytest.fail("called the office"))
        rc, out = run(["login", URL])
        assert rc == 1 and len(out) == 1 and "still waiting" in out[0]
    finally:
        os.close(lock)


def test_install_label_is_reduced_to_what_the_office_accepts():
    assert login.install_label("Fred's MacBook.local") == "Fred-s MacBook.local"
    assert login.install_label("a" * 200) == "a" * 64
    assert login.install_label("---") == "" and login.install_label("") == "" and login.install_label("é") == ""
    assert re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}", login.install_label())


def test_no_label_means_an_empty_start_body(home, key, monkeypatch):
    office = FakeOffice(key)
    monkeypatch.setattr(plugin, "_office_call", office)
    monkeypatch.setattr(socket, "gethostname", lambda: "---")
    assert run(["login", URL, "--no-browser"])[0] == 0 and office.starts()[0][2] == {}


def test_connect_and_login_save_the_same_thing(home, key, tmp_path, monkeypatch):
    doc = {"token": TOKEN, "token_id": "t1", "install": "laptop", "expires_at": 4102444800.0, "key_id": "ab",
           "public_key": base64.b64encode(key).decode(), "accepted": ["ab"]}
    monkeypatch.setattr(plugin, "_office_call", lambda m, u, b=None, token="", timeout=15.0: (200, doc))
    assert run(["connect", URL, "awoc_FAKE_FAKE"])[0] == 0
    a = emitter.load_config(home)
    token_a = (home / "cloud_token").read_text()
    other = tmp_path / "other"
    monkeypatch.setenv("AGENTS_OFFICE_HOME", str(other))
    monkeypatch.setattr(plugin, "_office_call", FakeOffice(key))
    monkeypatch.setattr(FakeOffice, "__call__", FakeOffice.__call__)
    assert run(["login", URL, "--no-browser"])[0] == 0
    b = emitter.load_config(other)
    for cfg in (a, b):
        cfg.pop("install_id"), cfg["cloud"].pop("token_expires")
    assert a == b and token_a == (other / "cloud_token").read_text()


def test_the_address_and_code_reach_a_pipe_before_the_wait_ends(tmp_path):
    """Over a pipe stdout is block-buffered: without a flush the user sees nothing until the 10 minutes are over."""
    code = (
        "import sys; from agents_office import plugin\n"
        f"def fake(m, u, b=None, token='', timeout=15.0):\n"
        f"    if u.endswith('/device/start'): return 200, {{'device_code': {DEVICE!r}, 'user_code': {USER!r}, 'expires_in': 600, 'interval': 3,\n"
        f"        'verification_uri_complete': {URL + '/connect.html?code=' + USER!r}}}\n"
        "    import time; time.sleep(60)\n"
        "plugin._office_call = fake\n"
        f"sys.exit(plugin.main(['login', {URL!r}, '--no-browser']))\n")
    env = {**os.environ, "PYTHONPATH": str(ROOT), "AGENTS_OFFICE_HOME": str(tmp_path / "h")}
    env.pop("PYTHONUNBUFFERED", None)
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, text=True)
    try:
        seen = ""
        deadline = time.time() + 10
        while "waiting" not in seen and time.time() < deadline:
            seen += p.stdout.readline()
    finally:
        p.kill()
        p.wait()
    assert USER in seen and "connect.html" in seen and "waiting" in seen and DEVICE not in seen


def test_the_login_module_loads_without_fcntl():
    code = "import sys; sys.modules['fcntl'] = None; import agents_office.login as m; print(m.install_label('h'))"
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(ROOT)})
    assert r.returncode == 0 and r.stdout.strip() == "h", r.stderr


def test_the_package_names_no_office_host():
    shim = (PLUGIN / "hooks" / "emit").read_text()
    default = re.search(r"AGENTS_OFFICE_DEFAULT_URL:=(\S+?)\}", shim).group(1)
    host = default.removeprefix("https://")
    assert host.count(".") >= 2
    for folder in ("agents_office", "tests", "plugins/agents-office/lib"):
        for f in (ROOT / folder).rglob("*"):
            if f.suffix in (".py", ".js", ".json", ".md") and f.is_file() and "vendor" not in f.parts:
                assert host not in f.read_text(errors="ignore"), f


# ------------------------------------------------------------------------------------------------ first run (SessionStart)


@pytest.fixture
def said(monkeypatch):
    lines = []
    monkeypatch.setattr(login, "_say", lines.append)
    return lines


def stamp(h):
    return json.loads((h / "run" / login.STAMP).read_text())


def test_a_waited_session_start_does_no_network_and_prints_one_line(home, monkeypatch, capsys):
    def no_net(*a, **k):
        raise AssertionError("network in the process Claude waits on")

    monkeypatch.setattr(plugin, "_office_call", no_net)
    monkeypatch.setattr(socket, "create_connection", no_net)
    monkeypatch.setattr(emitter, "hub_up", no_net)
    monkeypatch.setattr(emitter, "spawn_job", lambda *a, **k: True)   # the caller side of the fork: the child never runs here
    t0 = time.monotonic()
    got = emitter.run("SessionStart", payload(), {**os.environ}, inline=False)
    assert got == "detached" and time.monotonic() - t0 < 1.0
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert len(lines) == 1 and set(lines[0]) == {"systemMessage"} and "browser" in lines[0]["systemMessage"]
    assert stamp(home)["state"] == "offered"
    assert not (home / "config.json").exists()


def test_the_detached_child_finishes_the_login_and_delivers_the_session_start(home, key, monkeypatch, said):
    office = FakeOffice(key, pending=2)
    monkeypatch.setattr(plugin, "_office_call", office)
    opened = []
    monkeypatch.setattr(login.webbrowser, "open", lambda u: opened.append(u) or True)
    sent = []
    monkeypatch.setattr(emitter, "post", lambda s, blob, timeout=2.0: sent.append((s.target, s.url, len(blob))) or "ok")
    got = emitter.run("SessionStart", payload(), {**os.environ}, now_us=1_700_000_000_000_000)
    assert got == "login:ok" and said == [login.OFFER_MESSAGE]
    assert len(office.starts()) == 1 and len(opened) == 1
    assert stamp(home)["state"] == "connected"
    assert os.name == "nt" or stat.S_IMODE((home / "cloud_token").stat().st_mode) == 0o600
    assert sent == [("cloud", URL + emitter.INGEST_PATH, sent[0][2])] and sent[0][2] > 0   # one sealed batch, to the office
    info = plugin.status_info(home)
    assert info["mode"] == "cloud" and info["targets"]["cloud"]["token"] == "present"
    assert run(["doctor"])[1] and any(line.startswith("ok") and "token" in line for line in run(["doctor"])[1])
    nxt = emitter.run("UserPromptSubmit", {"session_id": "SESSION-0001", "cwd": "/home/u/proj"}, {**os.environ})
    assert nxt == "ok" and len(sent) == 2


def test_the_stamp_stops_a_second_automatic_open_and_the_reminder_is_once_a_day(home, key, monkeypatch, said):
    office = FakeOffice(key, token=(400, {"error": "expired_token"}))
    monkeypatch.setattr(plugin, "_office_call", office)
    opened = []
    monkeypatch.setattr(login.webbrowser, "open", lambda u: opened.append(u) or True)
    env = {**os.environ}
    assert emitter.run("SessionStart", payload(), env) == "login:expired"
    assert stamp(home)["state"] == "pending" and len(opened) == 1 and len(said) == 1
    # a second launch right away: no new start, no new tab, no line
    assert emitter.run("SessionStart", payload(), env) == "no_setup"
    assert len(office.starts()) == 1 and len(opened) == 1 and len(said) == 1
    # a day later: one line, pointing at the command, still no new tab
    doc = stamp(home)
    doc["hint_at"] -= login.HINT_EVERY_S + 1
    (home / "run" / login.STAMP).write_text(json.dumps(doc))
    assert emitter.run("SessionStart", payload(), env) == "login_hint"
    assert len(said) == 2 and "/agents-office:office login" in said[1] and len(opened) == 1 and len(office.starts()) == 1
    assert emitter.run("SessionStart", payload(), env) == "no_setup" and len(said) == 2


@pytest.mark.parametrize("answer", [(404, {}), (429, {"error": "slow_down"}), (503, {"error": "busy"}), (0, {})])
def test_cloud_off_and_unavailable_are_silent_after_the_offer(home, key, monkeypatch, said, answer):
    monkeypatch.setattr(plugin, "_office_call", FakeOffice(key, start=answer))
    monkeypatch.setattr(login.webbrowser, "open", lambda u: pytest.fail("opened"))
    assert emitter.run("SessionStart", payload(), {**os.environ}).startswith("login:")
    assert len(said) == 1 and stamp(home)["state"] in ("silent", "retry_later")
    doc = stamp(home)
    doc["hint_at"] -= 10 * login.HINT_EVERY_S
    (home / "run" / login.STAMP).write_text(json.dumps(doc))
    assert emitter.run("SessionStart", payload(), {**os.environ}) == "no_setup" and len(said) == 1   # never a reminder line


def test_an_offline_first_launch_is_offered_again_after_a_day(home, key, monkeypatch, said):
    office = FakeOffice(key, start=(0, {}))
    monkeypatch.setattr(plugin, "_office_call", office)
    assert emitter.run("SessionStart", payload(), {**os.environ}) == "login:no_answer"
    assert emitter.run("SessionStart", payload(), {**os.environ}) == "no_setup" and len(office.starts()) == 1
    doc = stamp(home)
    doc["offered_at"] -= login.RETRY_AFTER_S + 1
    (home / "run" / login.STAMP).write_text(json.dumps(doc))
    assert emitter.run("SessionStart", payload(), {**os.environ}) == "login:no_answer" and len(office.starts()) == 2


def test_two_simultaneous_first_launches_offer_one_login(home, monkeypatch, said):
    monkeypatch.setattr(emitter, "spawn_job", lambda *a, **k: True)
    barrier = threading.Barrier(8)
    results = []

    def go():
        barrier.wait()
        results.append(emitter.run("SessionStart", payload(), {**os.environ}, inline=False))

    ts = [threading.Thread(target=go) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(results) == ["detached"] + ["no_setup"] * 7 and len(said) == 1


def test_a_held_login_lock_means_silence(home, monkeypatch, said):
    lock = emitter._lock(home / "run" / login.LOCK)
    try:
        monkeypatch.setattr(emitter, "spawn_job", lambda *a, **k: pytest.fail("spawned"))
        assert emitter.run("SessionStart", payload(), {**os.environ}, inline=False) == "no_setup"
        assert said == [] and not (home / "run" / login.STAMP).exists()
    finally:
        os.close(lock)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def local_hub(home, monkeypatch):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen()
    monkeypatch.setattr(emitter, "DEFAULT_PORT", srv.getsockname()[1])
    home.mkdir(parents=True, exist_ok=True)
    (home / "ingest_token").write_text("fake")
    (home / "hub_public.key").write_bytes(b"fake")
    yield srv
    srv.close()


def test_a_local_hub_that_answers_is_adopted_and_the_cloud_is_never_called(home, local_hub, monkeypatch, said):
    monkeypatch.setattr(plugin, "_office_call", lambda *a, **k: pytest.fail("called the office"))
    monkeypatch.setattr(emitter, "post", lambda *a, **k: "ok")
    assert emitter.run("SessionStart", payload(), {**os.environ}) == "login:local"
    cfg = emitter.load_config(home)
    assert cfg["mode"] == "local" and cfg["local"]["autostart"] is False and cfg["cloud"].get("enabled") is False
    assert [t.target for t in emitter.targets(home, cfg, {})] == ["local"] and stamp(home)["state"] == "local"


def test_mode_cloud_forces_the_cloud_login_even_with_a_hub_up(home, key, local_hub, monkeypatch, said):
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_MODE", "cloud")
    office = FakeOffice(key)
    monkeypatch.setattr(plugin, "_office_call", office)
    monkeypatch.setattr(login.webbrowser, "open", lambda u: True)
    monkeypatch.setattr(emitter, "post", lambda *a, **k: "ok")
    assert emitter.run("SessionStart", payload(), {**os.environ}) == "login:ok" and len(office.starts()) == 1
    assert emitter.load_config(home)["mode"] == "cloud"


@pytest.mark.parametrize("mode", ["off", "local"])
def test_mode_off_or_local_never_offers_a_login(home, monkeypatch, said, mode):
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_MODE", mode)
    monkeypatch.setattr(plugin, "_office_call", lambda *a, **k: pytest.fail("called the office"))
    assert emitter.run("SessionStart", payload(), {**os.environ}) == "no_setup"
    assert said == [] and not (home / "run" / login.STAMP).exists()


@pytest.mark.parametrize("hook,extra", [("SessionStart", {"source": "resume"}), ("SessionStart", {"source": "clear"}),
                                        ("UserPromptSubmit", {}), ("Stop", {})])
def test_only_a_startup_session_start_offers_a_login(home, monkeypatch, said, hook, extra):
    monkeypatch.setattr(plugin, "_office_call", lambda *a, **k: pytest.fail("called the office"))
    assert emitter.run(hook, payload(**extra), {**os.environ}) == "no_setup" and said == []


def test_no_default_and_no_option_means_no_offer(home, monkeypatch, said):
    monkeypatch.delenv("AGENTS_OFFICE_DEFAULT_URL")
    assert emitter.run("SessionStart", payload(), {**os.environ}) == "no_setup" and said == []
    monkeypatch.setenv("AGENTS_OFFICE_DEFAULT_URL", "http://OFFICE.example.com")   # plain http is never an office
    assert emitter.run("SessionStart", payload(), {**os.environ}) == "no_setup" and said == []


def test_an_existing_config_behaves_exactly_as_before(home, monkeypatch, said):
    assert plugin.main(["setup", "--no-start"], out=lambda _l: None) == 0
    before = tree_text(home)
    monkeypatch.setattr(plugin, "_office_call", lambda *a, **k: pytest.fail("called the office"))
    monkeypatch.setattr(emitter, "deliver", lambda s, evs, **k: "spooled")
    emitter.run("SessionStart", payload(), {**os.environ})
    assert said == [] and not (home / "run" / login.STAMP).exists()
    assert {k: v for k, v in tree_text(home).items() if not k.startswith(str(home / "run"))} == \
           {k: v for k, v in before.items() if not k.startswith(str(home / "run"))}


def test_a_real_fork_returns_fast_with_one_line_and_leaves_a_stamp(tmp_path):
    h = tmp_path / "forked"
    env = {**os.environ, "AGENTS_OFFICE_HOME": str(h), "PYTHONPATH": str(ROOT), "AGENTS_OFFICE_DEFAULT_URL": "https://127.0.0.1:9"}
    env.pop("AGENTS_OFFICE_INLINE", None)
    t0 = time.monotonic()
    r = subprocess.run([sys.executable, "-m", "agents_office.emitter", "SessionStart"], input=json.dumps(payload()).encode(),
                       capture_output=True, env=env, timeout=20)
    assert r.returncode == 0 and time.monotonic() - t0 < 5 and r.stderr == b""
    lines = r.stdout.decode().splitlines()
    assert len(lines) == 1 and "systemMessage" in json.loads(lines[0])
    for _ in range(100):   # the child: no office answers on that port, so it records a retry and exits
        if (h / "run" / login.STAMP).is_file() and json.loads((h / "run" / login.STAMP).read_text())["state"] != "offered":
            break
        time.sleep(0.1)
    assert json.loads((h / "run" / login.STAMP).read_text())["state"] == "retry_later"
    assert not (h / "config.json").exists()


# ------------------------------------------------------------------------------------------------ the name reaches the hosted office


def test_login_sends_the_chosen_name_to_the_hosted_office(home, key, monkeypatch):
    office = FakeOffice(key)
    monkeypatch.setattr(plugin, "_office_call", office)
    monkeypatch.setattr(login.webbrowser, "open", lambda u: True)
    rc, out = run(["login", URL, "--name", "Mac Mini"])
    assert rc == 0
    assert office.renames() == [("PUT", URL + "/ingest/v1/office", {"name": "Mac Mini"})]
    assert any("the hosted office is now called 'Mac Mini'" in line for line in out)
    assert emitter.load_config(home)["office"]["name"] == "Mac Mini"


def test_login_without_a_name_never_renames(home, key, monkeypatch):
    office = FakeOffice(key)
    monkeypatch.setattr(plugin, "_office_call", office)
    monkeypatch.setattr(login.webbrowser, "open", lambda u: True)
    rc, out = run(["login", URL])
    assert rc == 0 and office.renames() == []


def test_a_refused_name_is_not_sent(home, key, monkeypatch):
    office = FakeOffice(key)
    monkeypatch.setattr(plugin, "_office_call", office)
    monkeypatch.setattr(login.webbrowser, "open", lambda u: True)
    rc, out = run(["login", URL, "--name", "a<b>"])
    assert rc == 0 and office.renames() == []
    assert any("office name refused" in line for line in out)


@pytest.mark.parametrize("answer,words", [((403, {"error": "not_personal"}), "shared"), ((404, {}), "does not support"),
                                          ((405, {}), "does not support"), ((0, {}), "did not answer"), ((503, {}), "unavailable")])
def test_a_hosted_office_that_cannot_take_the_name_leaves_the_login_connected(home, key, monkeypatch, answer, words):
    office = FakeOffice(key, rename=answer)
    monkeypatch.setattr(plugin, "_office_call", office)
    monkeypatch.setattr(login.webbrowser, "open", lambda u: True)
    rc, out = run(["login", URL, "--name", "Mac Mini"])
    text = "\n".join(out)
    assert rc == 0 and "kept on this machine only" in text and words in text and "connected  " + URL in text
    assert (home / "cloud_token").read_text() == TOKEN and emitter.load_config(home)["office"]["name"] == "Mac Mini"
    assert TOKEN not in text


def test_connect_sends_the_name_too(home, key, monkeypatch):
    calls = []

    def office(method, url, body=None, token="", timeout=15.0):
        calls.append((method, url, body))
        if url.endswith("/ingest/v1/office"):
            return 200, {}
        return 200, {"token": TOKEN, "install": "laptop", "expires_at": time.time() + 86400, "public_key": base64.b64encode(key).decode()}
    monkeypatch.setattr(plugin, "_office_call", office)
    rc, out = run(["connect", URL, "CODE-1", "--name", "Desk"])
    assert rc == 0 and ("PUT", URL + "/ingest/v1/office", {"name": "Desk"}) in calls


def test_setup_cloud_with_a_stored_token_sends_the_name(home, key, monkeypatch):
    office = FakeOffice(key)
    monkeypatch.setattr(plugin, "_office_call", office)
    monkeypatch.setattr(login.webbrowser, "open", lambda u: True)
    assert run(["login", URL])[0] == 0
    seen = []

    def call(method, url, body=None, token="", timeout=15.0):
        seen.append((method, url, body))
        return 200, {}
    monkeypatch.setattr(plugin, "_office_call", call)
    rc, out = run(["setup", "--mode", "cloud-hosted", "--cloud-url", URL, "--hub-key", base64.b64encode(key).decode(), "--name", "Studio"])
    assert rc == 0 and ("PUT", URL + "/ingest/v1/office", {"name": "Studio"}) in seen


def test_the_command_file_passes_the_name_to_login():
    text = (PLUGIN / "commands" / "office.md").read_text(encoding="utf-8")
    assert "run `login --name '<name>'`" in text and "login [url] [--name N]" in text
