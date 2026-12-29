"""``agents-office-plugin connect`` and the key fetch of ``setup --mode cloud-hosted``, against a fake office.

Every value here is obviously fake: a code and a token that match no real shape of a secret."""

import base64
import json
import os
import stat
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from agents_office import emitter, plugin
from agents_office.seal import KeyStore

URL = "https://OFFICE.example.com"
CODE = "awoc_FAKEID_FAKESECRETFAKESECRET"
TOKEN = "awoi_FAKETOKEN_FAKESECRETFAKESECRET"
ENV_TOKEN = "env-token-FAKE"


@pytest.fixture
def key(tmp_path):
    return KeyStore(tmp_path / "k", use_keyring=False).public_key()


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "office"
    monkeypatch.setenv("AGENTS_OFFICE_HOME", str(h))
    monkeypatch.delenv("CLAUDE_PLUGIN_OPTION_CLOUD_TOKEN", raising=False)
    return h


class Office:
    """Stands in for ``_office_call``: records every request, answers from ``routes``."""

    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def __call__(self, method, url, body=None, token="", timeout=15.0):
        self.calls.append((method, url, body, token))
        return self.routes.get((method, url.removeprefix(URL)), (0, {}))


def connect_ok(key, **extra):
    return {"token": TOKEN, "token_id": "t1", "install": "laptop", "expires_at": time.time() + 90 * 86400,
            "key_id": "ab", "public_key": base64.b64encode(key).decode(), "accepted": ["ab"], **extra}


def run(argv, capsys_out=None):
    out = []
    rc = plugin.main(argv, out=out.append)
    return rc, out


def nothing_written(h):
    assert not (h / "cloud_token").exists() and not (h / "config.json").exists()


def test_connect_happy_path_writes_a_private_token_and_enables_cloud(home, key, monkeypatch):
    office = Office({("POST", "/ingest/v1/connect"): (200, connect_ok(key)), ("PUT", "/ingest/v1/office"): (200, {"name": "Desk"})})
    monkeypatch.setattr(plugin, "_office_call", office)
    rc, out = run(["connect", URL + "/", CODE, "--name", "Desk"])
    assert rc == 0
    assert office.calls == [("POST", URL + "/ingest/v1/connect", {"code": CODE}, ""),
                            ("PUT", URL + "/ingest/v1/office", {"name": "Desk"}, TOKEN)]   # the name reaches the hosted office with the new token
    f = home / "cloud_token"
    assert f.read_text() == TOKEN and (os.name == "nt" or stat.S_IMODE(f.stat().st_mode) == 0o600)
    cfg = emitter.load_config(home)
    assert cfg["mode"] == "cloud" and cfg["cloud"]["enabled"] is True and cfg["cloud"]["url"] == URL
    assert cfg["cloud"]["privacy"] == "metadata" and cfg["office"]["name"] == "Desk"
    assert len(base64.b64decode(cfg["cloud"]["hub_key"])) == 1216 and cfg["cloud"]["token_expires"] > time.time()
    assert TOKEN not in (home / "config.json").read_text()
    text = "\n".join(out)
    assert "laptop" in text and "start a Claude Code session" in text and "OFFICE.example.com" in text
    assert TOKEN not in text and CODE not in text and "FAKESECRET" not in text
    s = emitter.targets(home, cfg, {})
    assert [t.target for t in s] == ["cloud"] and s[0].token == TOKEN and len(s[0].public_key) == 1216


def test_connect_keeps_a_self_hosted_target_that_was_on(home, key, monkeypatch):
    monkeypatch.setattr(plugin, "_office_call", Office({("POST", "/ingest/v1/connect"): (200, connect_ok(key))}))
    assert plugin.main(["setup", "--no-start"], out=lambda _l: None) == 0
    rc, out = run(["connect", URL, CODE, "--privacy", "labels"])
    assert rc == 0 and any("self-hosted target stays on" in line for line in out)
    cfg = emitter.load_config(home)
    assert cfg["local"]["enabled"] is True and cfg["cloud"]["enabled"] is True and cfg["cloud"]["privacy"] == "labels"
    assert sorted(t.target for t in emitter.targets(home, cfg, {})) == ["cloud", "local"]


def test_the_env_token_still_wins_over_the_file(home, key, monkeypatch):
    monkeypatch.setattr(plugin, "_office_call", Office({("POST", "/ingest/v1/connect"): (200, connect_ok(key))}))
    assert run(["connect", URL, CODE])[0] == 0
    assert emitter.cloud_token(home, {}) == TOKEN
    assert emitter.cloud_token(home, {"CLAUDE_PLUGIN_OPTION_CLOUD_TOKEN": ENV_TOKEN}) == ENV_TOKEN


@pytest.mark.parametrize("url", ["http://OFFICE.example.com", "OFFICE.example.com", "ftp://OFFICE.example.com", "https://"])
def test_a_non_https_address_is_refused_before_any_request(home, monkeypatch, url):
    office = Office({})
    monkeypatch.setattr(plugin, "_office_call", office)
    rc, out = run(["connect", url, CODE])
    assert rc == 2 and office.calls == [] and len(out) == 1 and CODE not in out[0]
    nothing_written(home)


@pytest.mark.parametrize("status,words", [
    (401, "older than 10 minutes"), (403, "403"), (404, "cloud connect turned on"), (503, "make a new code"),
    (500, "try again"), (0, "did not answer"), (418, "unexpected answer"),
])
def test_each_failure_is_one_readable_line_and_writes_nothing(home, monkeypatch, status, words):
    monkeypatch.setattr(plugin, "_office_call", Office({("POST", "/ingest/v1/connect"): (status, {"error": "x"})}))
    rc, out = run(["connect", URL, CODE])
    assert rc == 1 and len(out) == 1 and words in out[0]
    assert CODE not in out[0] and "Traceback" not in out[0]
    nothing_written(home)


@pytest.mark.parametrize("doc", [
    {}, {"token": "nope_xxx", "public_key": "AAAA"}, {"token": TOKEN, "public_key": "!!"},
    {"token": TOKEN, "public_key": base64.b64encode(b"short").decode()}, {"token": 5, "public_key": ""},
])
def test_a_malformed_reply_saves_nothing(home, monkeypatch, doc):
    monkeypatch.setattr(plugin, "_office_call", Office({("POST", "/ingest/v1/connect"): (200, doc)}))
    rc, out = run(["connect", URL, CODE])
    assert rc == 1 and len(out) == 1 and "not a valid token" in out[0] and TOKEN not in out[0]
    nothing_written(home)


def test_an_unwritable_folder_is_one_line_not_a_traceback(home, key, monkeypatch):
    monkeypatch.setattr(plugin, "_office_call", Office({("POST", "/ingest/v1/connect"): (200, connect_ok(key))}))

    def boom(*a, **k):
        raise PermissionError("x")
    monkeypatch.setattr(emitter, "write_private", boom)
    rc, out = run(["connect", URL, CODE])
    assert rc == 1 and len(out) == 1 and "cannot write" in out[0] and TOKEN not in out[0]


def test_disconnect_drops_the_token_and_its_expiry(home, key, monkeypatch):
    monkeypatch.setattr(plugin, "_office_call", Office({("POST", "/ingest/v1/connect"): (200, connect_ok(key))}))
    run(["connect", URL, CODE])
    assert run(["disconnect", "cloud-hosted"])[0] == 0
    assert not (home / "cloud_token").exists() and "token_expires" not in emitter.load_config(home)["cloud"]


def test_doctor_names_connect_and_warns_before_the_token_lapses(home, key, monkeypatch):
    monkeypatch.setattr(plugin, "_office_call", Office({("POST", "/ingest/v1/connect"): (200, connect_ok(key))}))
    run(["connect", URL, CODE])
    checks = {name: (ok, d) for name, ok, d in plugin.doctor(home)}
    assert checks["expiry"][0] is True
    cfg = emitter.load_config(home)
    cfg["cloud"]["token_expires"] = time.time() + 2 * 86400
    emitter.save_config(home, cfg)
    assert {n: ok for n, ok, _d in plugin.doctor(home)}["expiry"] is False
    (home / "cloud_token").unlink()
    detail = {n: d for n, _ok, d in plugin.doctor(home)}["token"]
    assert "/agents-office:office connect" in detail


def test_status_hint_for_a_refused_token_names_connect(home, key, monkeypatch):
    monkeypatch.setattr(plugin, "_office_call", Office({("POST", "/ingest/v1/connect"): (200, connect_ok(key))}))
    run(["connect", URL, CODE])
    emitter.update_status(home, lambda d: d.setdefault("targets", {}).__setitem__("cloud", {"state": "unauthorized"}))
    rc, out = run(["status"])
    assert any("/agents-office:office connect" in line for line in out)


# ---- setup --mode cloud-hosted without --hub-key

def setup_argv(*extra):
    return ["setup", "--mode", "cloud-hosted", "--cloud-url", URL, *extra]


def saved_office(home, url=URL):
    home.mkdir(parents=True, exist_ok=True)
    cfg = plugin._cfg_or_default(home)
    cfg.setdefault("cloud", {})["url"] = url
    emitter.save_config(home, cfg)


def test_setup_never_sends_the_stored_token_to_a_different_office(home, monkeypatch):
    saved_office(home)
    emitter.write_private(home / "cloud_token", TOKEN)
    office = Office({})
    monkeypatch.setattr(plugin, "_office_call", office)
    rc, out = run(["setup", "--mode", "cloud-hosted", "--cloud-url", "https://other.example.com"])
    assert rc == 2 and office.calls == [] and len(out) == 1 and TOKEN not in out[0] and "connect" in out[0]


def test_setup_without_a_hub_key_fetches_it_with_the_stored_token(home, key, monkeypatch):
    saved_office(home)
    emitter.write_private(home / "cloud_token", TOKEN)
    office = Office({("GET", "/ingest/v1/key"): (200, {"key_id": "ab", "public_key": base64.b64encode(key).decode(), "accepted": []}),
                     ("PUT", "/ingest/v1/office"): (200, {"name": "Desk"})})
    monkeypatch.setattr(plugin, "_office_call", office)
    rc, out = run(setup_argv("--name", "Desk"))
    assert rc == 0 and office.calls == [("GET", URL + "/ingest/v1/key", None, TOKEN), ("PUT", URL + "/ingest/v1/office", {"name": "Desk"}, TOKEN)]
    cfg = emitter.load_config(home)
    assert base64.b64decode(cfg["cloud"]["hub_key"]) == key and cfg["mode"] == "cloud"
    assert TOKEN not in "\n".join(out)


def test_setup_fetch_uses_the_env_token_too(home, key, monkeypatch):
    saved_office(home)
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_CLOUD_TOKEN", ENV_TOKEN)
    office = Office({("GET", "/ingest/v1/key"): (200, {"public_key": base64.b64encode(key).decode()})})
    monkeypatch.setattr(plugin, "_office_call", office)
    assert run(setup_argv())[0] == 0 and office.calls[0][3] == ENV_TOKEN


@pytest.mark.parametrize("status,words", [(401, "refused the stored token"), (403, "403"), (0, "did not answer"), (503, "try again")])
def test_setup_fetch_failures_are_one_line_exit_2_and_save_nothing(home, monkeypatch, status, words):
    saved_office(home)
    emitter.write_private(home / "cloud_token", TOKEN)
    monkeypatch.setattr(plugin, "_office_call", Office({("GET", "/ingest/v1/key"): (status, {})}))
    rc, out = run(setup_argv())
    assert rc == 2 and len(out) == 1 and words in out[0] and TOKEN not in out[0]
    assert emitter.load_config(home)["cloud"].get("hub_key") in (None, "")


def test_setup_without_key_or_token_says_to_connect_and_never_calls_out(home, monkeypatch):
    office = Office({})
    monkeypatch.setattr(plugin, "_office_call", office)
    rc, out = run(setup_argv())
    assert rc == 2 and office.calls == [] and len(out) == 1 and "connect" in out[0]
    assert not (home / "config.json").exists()


def test_setup_fetch_over_plain_http_is_refused(home, monkeypatch):
    office = Office({})
    monkeypatch.setattr(plugin, "_office_call", office)
    rc, out = run(["setup", "--mode", "cloud-hosted", "--cloud-url", "http://OFFICE.example.com"])
    assert rc == 2 and office.calls == [] and len(out) == 1 and "https" in out[0]


def test_setup_with_a_hub_key_never_calls_the_office(home, key, monkeypatch):
    office = Office({})
    monkeypatch.setattr(plugin, "_office_call", office)
    assert run(setup_argv("--hub-key", base64.b64encode(key).decode()))[0] == 0 and office.calls == []
    assert run(setup_argv("--hub-key", "!!"))[0] == 2


# ---- the HTTP helper itself, against a real local server

class _Handler(BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, *a):
        pass

    def _go(self):
        n = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(n) if n else b""
        _Handler.seen.append((self.command, self.path, dict(self.headers), body))
        if self.path == "/redir":
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:1/x")
            self.end_headers()
            return
        out = json.dumps({"ok": True}).encode() if self.path != "/bad" else b"not json"
        self.send_response(200 if self.path != "/401" else 401)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    do_GET = do_POST = _go


@pytest.fixture
def server():
    _Handler.seen = []
    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_office_call_sends_json_without_an_origin_header_and_never_follows_a_redirect(server):
    assert plugin._office_call("POST", server + "/ingest/v1/connect", {"code": CODE}) == (200, {"ok": True})
    method, path, headers, body = _Handler.seen[-1]
    assert (method, path, json.loads(body)) == ("POST", "/ingest/v1/connect", {"code": CODE})
    assert "Origin" not in headers and "Authorization" not in headers and headers["Content-Type"] == "application/json"
    assert plugin._office_call("GET", server + "/ingest/v1/key", token=TOKEN)[0] == 200
    assert _Handler.seen[-1][2]["Authorization"] == f"Bearer {TOKEN}"
    assert plugin._office_call("POST", server + "/redir", {"code": CODE}) == (302, {})
    assert len([s for s in _Handler.seen if s[1] == "/redir"]) == 1
    assert plugin._office_call("GET", server + "/401") == (401, {"ok": True})
    assert plugin._office_call("GET", server + "/bad") == (200, {})
    assert plugin._office_call("GET", "https://127.0.0.1:1/") == (0, {})
    assert plugin._office_call("GET", "https://bad host/") == (0, {})


def test_setup_with_a_hub_key_never_sends_the_stored_token_to_a_different_office(home, key, monkeypatch):
    saved_office(home)
    emitter.write_private(home / "cloud_token", TOKEN)
    office = Office({})
    monkeypatch.setattr(plugin, "_office_call", office)
    rc, out = run(["setup", "--mode", "cloud-hosted", "--cloud-url", "https://other.example.com",
                   "--hub-key", base64.b64encode(key).decode(), "--name", "X"])
    assert rc == 0 and office.calls == [] and TOKEN not in "\n".join(out)
