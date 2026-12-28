"""A1: sealing is optional. Without the cryptography library (simulated by making the seal import fail) a self-hosted target sends
nothing; a cloud target sends nothing unless the hub advertised ``plain``, and then one JSON batch at privacy metadata, never
spooled, dropped on failure. With the library nothing is ever sent as JSON."""
import base64
import json
import sys
import time
import urllib.error

import pytest

from agents_office import emitter, plugin

from test_plugin_emitter import home, payload  # noqa: F401 - the fixture

TOKEN = "TOKEN-CANARY-0123456789"
ORIGIN = "https://office.example.org"


class Office:
    """Stands in for the network: every request the emitter makes lands in ``log``."""

    def __init__(self):
        self.log = []
        self.fail = None   # an exception to raise instead of answering

    def urlopen(self, req, timeout=None):
        self.log.append({"url": req.full_url, "ctype": req.get_header("Content-type"), "body": req.data})
        if self.fail:
            raise self.fail

        class R:
            status = 200

            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n=-1): return b""
        return R()


@pytest.fixture
def office(monkeypatch):
    o = Office()
    monkeypatch.setattr(emitter.urllib.request, "urlopen", o.urlopen)
    return o


@pytest.fixture
def no_library(monkeypatch):
    monkeypatch.setitem(sys.modules, "agents_office.seal", None)
    assert not emitter.sealing_available()


def _cloud(home, monkeypatch, *, plain=None, local_on=False, level="labels"):
    cfg = emitter.load_config(home)
    cfg["mode"] = "cloud"
    cfg["cloud"] = {"url": ORIGIN, "hub_key": base64.b64encode(b"k" * 32).decode(), "enabled": True, "privacy": level}
    if plain is not None:
        cfg["cloud"]["plain"] = plain
    cfg["local"]["enabled"] = local_on
    emitter.save_config(home, cfg)
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_CLOUD_TOKEN", TOKEN)
    return cfg


def _hook(hook="UserPromptSubmit", **extra):
    return emitter.run(hook, payload(**extra))


def test_local_without_the_library_sends_nothing(home, office, no_library):
    assert _hook() == "seal_required"
    assert office.log == [] and emitter.spooled(home) == []
    assert emitter.read_status(home)["targets"]["local"]["state"] == "seal_required"


def test_cloud_without_plain_makes_no_request_at_all(home, monkeypatch, office, no_library):
    _cloud(home, monkeypatch)                      # no "plain" in the config: every hub today
    assert _hook() == "seal_required"
    assert _hook("SessionStart", source="startup") == "seal_required"
    assert office.log == [] and emitter.spooled(home) == []
    _cloud(home, monkeypatch, plain=False)
    assert _hook() == "seal_required" and office.log == []


def test_cloud_with_plain_posts_json_at_metadata_even_when_the_config_says_labels(home, monkeypatch, office, no_library):
    _cloud(home, monkeypatch, plain=True, level="labels")
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_PRIVACY", "labels")   # the plugin option cannot lift it either
    assert _hook("SubagentStart", agent_id="AGENTID-CANARY", agent_type="MyRealType") == "unsealed"
    assert len(office.log) == 1
    req = office.log[0]
    assert req["url"] == ORIGIN + emitter.INGEST_PATH and req["ctype"] == "application/json"
    body = req["body"].decode()
    assert "myproj" not in body and "SECRETDIR" not in body and "MyRealType" not in body and "AGENTID-CANARY" not in body
    ev = json.loads(body)["events"][0]
    assert ev["name"].startswith("project-") and ev["agent_type"] == "subagent"
    assert emitter.spooled(home) == []
    assert emitter.read_status(home)["targets"]["cloud"]["state"] == "unsealed"


def test_a_failed_unsealed_send_is_dropped_never_spooled(home, monkeypatch, office, no_library):
    _cloud(home, monkeypatch, plain=True)
    office.fail = urllib.error.URLError("down")
    assert _hook() == "dropped"
    assert len(office.log) == 1 and emitter.spooled(home) == []
    assert not (home / "spool").exists() or not list((home / "spool").rglob("*"))
    office.fail = urllib.error.HTTPError(ORIGIN, 400, "bad", {}, None)
    assert _hook() == "dropped" and emitter.spooled(home) == []


def test_an_unsealed_send_that_is_refused_is_recorded_as_a_refused_token(home, monkeypatch, office, no_library):
    _cloud(home, monkeypatch, plain=True)
    office.fail = urllib.error.HTTPError(ORIGIN, 401, "no", {}, None)
    assert _hook() == "unauthorized"
    assert emitter.read_status(home)["targets"]["cloud"]["state"] == "unauthorized"
    assert _hook() == "unauthorized" and len(office.log) == 1   # not asked again within the retry interval


def test_a_self_hosted_target_in_a_two_target_install_still_sends_nothing(home, monkeypatch, office, no_library):
    _cloud(home, monkeypatch, plain=True, local_on=True)
    monkeypatch.setattr(emitter, "hub_up", lambda port, timeout=0.2: True)
    assert _hook() == "seal_required"          # the first target that is not ok
    assert len(office.log) == 1 and office.log[0]["ctype"] == "application/json"   # only the cloud one went out
    st = emitter.read_status(home)["targets"]
    assert st["local"]["state"] == "seal_required" and st["cloud"]["state"] == "unsealed"


def test_with_the_library_nothing_is_ever_sent_as_json(home, monkeypatch, office):
    from agents_office.seal import KeyStore
    ks = KeyStore(home.parent / "ck", use_keyring=False)
    cfg = _cloud(home, monkeypatch, plain=True)       # a hub that would accept JSON: the sender still seals
    cfg["cloud"]["hub_key"] = base64.b64encode(ks.public_key()).decode()
    emitter.save_config(home, cfg)
    assert emitter.sealing_available()
    assert _hook() == "ok"
    assert [r["ctype"] for r in office.log] == ["application/octet-stream"]
    assert b'"events"' not in office.log[0]["body"] and b"project-" not in office.log[0]["body"]


# ------------------------------------------------------------------------------------------------ the hint


def test_the_two_hint_wordings_and_the_24h_limit(home, monkeypatch, office, no_library, capsys):
    _cloud(home, monkeypatch, plain=True)
    _hook()
    capsys.readouterr()
    _hook("SessionStart", source="startup")
    out = capsys.readouterr().out.strip().splitlines()
    msg = json.loads(out[0])["systemMessage"]
    assert len(out) == 1 and f"events to {ORIGIN} are sent without the extra sealing layer because the Python cryptography library is not installed" in msg
    assert "still travel over https with hashed project names" in msg and "/agents-office:office doctor" in msg and "—" not in msg
    _hook("SessionStart", source="startup")
    assert capsys.readouterr().out == ""                                   # once per 24 h
    doc = emitter.read_status(home)
    assert emitter.refused_hint(home, now=doc["hint_at"] + emitter.HINT_EVERY_S - 5) is None
    again = emitter.refused_hint(home, now=doc["hint_at"] + emitter.HINT_EVERY_S + 5)
    assert again and "without the extra sealing layer" in again
    _cloud(home, monkeypatch)                                              # now a hub without plain
    _hook()
    msg = emitter.refused_hint(home, now=time.time() + 3 * emitter.HINT_EVERY_S)
    assert f"{ORIGIN} accepts only sealed events and the Python cryptography library is not installed, so nothing is sent" in msg
    assert "/agents-office:office doctor" in msg and "—" not in msg


# ------------------------------------------------------------------------------------------------ doctor, status, self_test, save


def test_doctor_status_and_self_test_without_the_library(home, monkeypatch, office, no_library, capsys):
    _cloud(home, monkeypatch, plain=True)
    _hook()
    crypto = next(c for c in plugin.doctor(home) if c[0] == "crypto")
    assert crypto[1] is True and "sealing is off" in crypto[2] and "-m venv" in crypto[2] and "pip install" in crypto[2] and "cryptography>=47,<49" in crypto[2] \
        and str(home / "venv") in crypto[2] and "\u2014" not in crypto[2]
    info = plugin.status_info(home)
    assert info["sealed"] is False and info["targets"]["cloud"]["sealed"] is False and info["targets"]["cloud"]["state"] == "unsealed"
    assert plugin.main(["status"], out=lambda x: print(x), env={"AGENTS_OFFICE_HOME": str(home)}) == 0
    assert "sealed no" in capsys.readouterr().out
    n = len(office.log)
    assert plugin.self_test(emitter.targets(home, emitter.load_config(home), {})[0]) == "unsealed"
    assert len(office.log) == n                                            # skipped: nothing sent


def test_doctor_and_status_with_the_library_say_sealed_yes(home, monkeypatch, office, capsys):
    _cloud(home, monkeypatch, plain=True)
    crypto = next(c for c in plugin.doctor(home) if c[0] == "crypto")
    assert crypto == ("crypto", True, "X-Wing available")
    assert plugin.status_info(home)["sealed"] is True


@pytest.mark.parametrize("answer, saved", [({"plain": True}, True), ({"plain": False}, False), ({}, False), ({"plain": "yes"}, False)])
def test_the_shared_save_function_stores_plain(home, answer, saved):
    class A:
        name = None
        privacy = None
    key = base64.b64encode(b"k" * 1216).decode()
    from agents_office.seal import KeyStore
    pub = KeyStore(home.parent / "ck2", use_keyring=False).public_key()
    doc = {"token": "awoi_" + "x" * 20, "public_key": base64.b64encode(pub).decode(), "install": "t", **answer}
    assert plugin._store_connection(home, A(), ORIGIN, doc, lambda m: None, "login") == 0
    assert emitter.load_config(home)["cloud"]["plain"] is saved
    assert emitter.settings(home, emitter.load_config(home), {}).plain is saved
