"""End to end, with only the plugin folder: the launcher, the bundled emitter, the first-run login and a delivery, against a fake office.

    python scripts/plugin_e2e.py [--sealed [--real-venv]] [--skip-if-no-openssl]

Standard library only, Python 3.9 or newer, nothing installed with pip, no ``agents-office-*`` command on PATH. A fake office on
127.0.0.1 (https, a throwaway certificate made with the ``openssl`` command) answers the device login, approves it at once and
advertises ``plain``. The script runs the plugin's ``hooks/emit`` the way Claude Code does:

1. ``SessionStart`` prints the offer and the detached login child connects this machine;
2. a later hook delivers one unsealed JSON batch (the fake advertised ``plain`` and this Python has no cryptography).

With ``--sealed`` the script then makes ``$AGENTS_OFFICE_HOME/venv/bin/python`` (a small wrapper around the interpreter that runs this
script, which must have the ``agents_office`` package and ``cryptography``) and runs one more hook: the batch must now be sealed, with
no other change (``--real-venv`` makes that venv with ``python -m venv`` and ``pip install cryptography``, which needs network). Nothing real is contacted; every value is fake. Exit 0 and ``e2e: ok`` on success.
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EMIT = ROOT / "plugins" / "agents-office" / "hooks" / "emit"
TOKEN = "awoi_FAKETOKEN_FAKESECRETFAKESECRET"
DEVICE = "awod_FAKEID_" + "F" * 40
USER = "BCDF-GHJK"


class Office(BaseHTTPRequestHandler):
    log: list = []
    key: bytes = b"k" * 1216
    base = ""

    def _json(self, status, doc):
        body = json.dumps(doc).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        data = self.rfile.read(int(self.headers.get("content-length") or 0))
        path = self.path
        if path == "/ingest/v1/device/start":
            self._json(200, {"device_code": DEVICE, "user_code": USER, "verification_uri_complete": f"{self.base}/connect.html?code={USER}",
                             "interval": 1, "expires_in": 600})
        elif path == "/ingest/v1/device/token":
            self._json(200, {"token": TOKEN, "public_key": base64.b64encode(self.key).decode(), "install": "e2e", "plain": True,
                             "expires_at": time.time() + 86400})
        elif path == "/ingest/v1/events":
            Office.log.append({"ctype": self.headers.get("content-type"), "auth": self.headers.get("authorization"), "body": data})
            self._json(200, {})
        else:
            self._json(404, {})

    def log_message(self, *a):
        pass


CN = "agents-office-e2e-" + os.urandom(4).hex()   # unique per run: two roots with one subject in the Windows store confuse the chain lookup


def _cert(d: Path) -> tuple[Path, Path]:
    key, crt = d / "k.pem", d / "c.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key), "-out", str(crt), "-days", "1",
                    "-subj", f"/CN={CN}", "-addext", "subjectAltName=IP:127.0.0.1"], check=True, capture_output=True)
    return key, crt


WINDOWS = os.name == "nt"


def _hook(env: dict, name: str, extra: dict | None = None, cwd: str | None = None) -> subprocess.CompletedProcess:
    """Run the hook the way Claude Code does. On Windows that is a shell-form command under Git Bash, with the plugin folder as a native
    path (backslashes, here with a space in it): ``sh "<root>\\hooks\\emit" <Hook>``; a UTF-8 BOM and CRLF in the payload are part of the test."""
    doc = {"hook_event_name": name, "session_id": "e2e-session-0001", "cwd": "C:\\Users\\e2e\\e2e-project" if WINDOWS else "/work/e2e-project",
           **(extra or {})}
    if WINDOWS:
        data = b"\xef\xbb\xbf" + json.dumps(doc, indent=1).replace("\n", "\r\n").encode()
        bash = Path(shutil.which("sh")).with_name("bash.exe")   # Git Bash next to Git's sh: a bare `bash` can be the WSL stub in System32
        return subprocess.run([str(bash), "-c", f'sh "{EMIT}" {name}'], input=data, capture_output=True, env=env, cwd=cwd or tempfile.gettempdir(), timeout=60)
    return subprocess.run(["sh", str(EMIT), name], input=json.dumps(doc).encode(), capture_output=True, env=env, cwd=cwd or "/tmp", timeout=20)


def _wait(cond, what: str, seconds: float = 45.0):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return
        time.sleep(0.2)
    raise AssertionError(f"timed out waiting for {what}")


def main(argv: list[str]) -> int:
    sealed = "--sealed" in argv
    tmp = Path(tempfile.mkdtemp(prefix="plugin-e2e-"))
    try:
        try:
            key, crt = _cert(tmp)
        except (OSError, subprocess.CalledProcessError) as exc:   # no openssl command, or one without -addext (an old LibreSSL)
            if "--skip-if-no-openssl" in argv:
                print(f"e2e: skipped (cannot make a throwaway certificate: {type(exc).__name__})")
                return 0
            raise
        if sealed:
            sys.path.insert(0, str(ROOT))
            from agents_office.seal import KeyStore
            Office.key = KeyStore(tmp / "keys", use_keyring=False).public_key()
        srv = HTTPServer(("127.0.0.1", 0), Office)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(crt), str(key))
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
        Office.base = f"https://127.0.0.1:{srv.server_address[1]}"
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        py = shutil.which("python3") or shutil.which("python") or sys.executable
        home = tmp / "home"
        global EMIT
        if WINDOWS:   # run a copy of the plugin from a folder with a space in its name, as a profile path can have
            copy = tmp / "plugin root" / "agents-office"
            shutil.copytree(EMIT.parent.parent, copy, ignore=shutil.ignore_patterns("__pycache__"))
            EMIT = copy / "hooks" / "emit"
        if WINDOWS:   # the real machine: Git Bash and the Python on PATH; Python trusts the Windows certificate store, not SSL_CERT_FILE
            bindir = Path(py).parent
            subprocess.run(["certutil", "-addstore", "-f", "Root", str(crt)], check=True, capture_output=True)
            env = {**os.environ, "AGENTS_OFFICE_HOME": home.as_posix(), "AGENTS_OFFICE_DEFAULT_URL": Office.base}
            if os.environ.get("AGENTS_OFFICE_PYTHON"):   # pin the interpreter the launcher must pick (the no-cryptography leg)
                py = os.environ["AGENTS_OFFICE_PYTHON"]
        else:
            bindir = tmp / "bin"   # the system tools the launcher needs, and no agents-office command
            bindir.mkdir()
            for tool in ("sh", "find", "tr", "head", "mkdir", "dirname", "cat"):
                found = shutil.which(tool)
                if found:
                    (bindir / tool).symlink_to(found)
            (bindir / "python3").symlink_to(py)
            env = {"PATH": str(bindir), "HOME": str(tmp), "AGENTS_OFFICE_HOME": str(home), "SSL_CERT_FILE": str(crt),
                   "AGENTS_OFFICE_DEFAULT_URL": Office.base}
            assert shutil.which("agents-office-emit", path=env["PATH"]) is None

        r = _hook(env, "SessionStart", {"source": "startup"})
        assert r.returncode == 0, r
        line = json.loads(r.stdout.decode().strip().splitlines()[0])
        assert "systemMessage" in line and "hosted office" in line["systemMessage"], r.stdout
        try:
            _wait(lambda: (home / "cloud_token").is_file() and (home / "config.json").is_file(), "the login child to connect this machine")
        except AssertionError:   # say what the child saw: its stdio is /dev/null by design, so run its job here, in the foreground
            print("e2e: the login child did not connect; files under the data dir:", sorted(str(x.relative_to(home)) for x in home.rglob("*")))
            job = {"kind": "login", "base": Office.base, "hook": "SessionStart", "payload": {"session_id": "e2e-session-0001", "cwd": "/p", "source": "startup"}, "now_us": 1}
            code = "import json, sys; from agents_office import emitter; emitter.run_job(json.load(sys.stdin))"
            for name in ("run/job.log", "run/login.json"):
                f = home / name
                print(f"e2e: {name}:", f.read_text(errors="replace")[-1500:] if f.is_file() else "(missing)")
            r2 = subprocess.run([py, "-c", code], input=json.dumps(job).encode(), capture_output=True, timeout=120,
                                env={**env, "PYTHONPATH": str(EMIT.parent.parent / "lib"), "AGENTS_OFFICE_PYTHON": py})
            print("e2e: foreground run:", r2.returncode, r2.stdout.decode(errors="replace")[-800:], r2.stderr.decode(errors="replace")[-1500:])
            raise
        print("e2e: 1 ok  SessionStart printed the offer and the login connected this machine (no package, no pip)")

        r = _hook(env, "UserPromptSubmit")
        assert r.returncode == 0 and r.stdout == b"" and r.stderr == b"", r
        _wait(lambda: Office.log, "a delivered batch")
        got = Office.log[-1]
        has_crypto = subprocess.run([py, "-c", "import cryptography"], capture_output=True).returncode == 0
        if has_crypto:   # a Python that already has the library (a test machine): the batch is sealed from the start
            assert sealed and got["ctype"] == "application/octet-stream", got["ctype"]
            print("e2e: 2 ok  this machine's python3 already has cryptography: the delivered batch is sealed")
        else:
            assert got["ctype"] == "application/json" and got["auth"] == f"Bearer {TOKEN}", got["ctype"]
            events = json.loads(got["body"])["events"]
            assert events and events[0]["kind"] == "prompt", events
            assert "e2e-project" not in got["body"].decode() and "e2e-session-0001" not in got["body"].decode()   # hashed at privacy metadata
            print("e2e: 2 ok  a later hook delivered one unsealed JSON batch (the office advertised plain)")

        if sealed:
            venv = home / "venv" / ("Scripts" if WINDOWS else "bin")
            if "--real-venv" in argv:   # the two commands `doctor` prints, run by this script (the plugin never runs them); needs network
                subprocess.run([py, "-m", "venv", str(home / "venv")], check=True, capture_output=True)
                subprocess.run([str(venv / ("python.exe" if WINDOWS else "python")), "-m", "pip", "install", "-q", "cryptography>=47,<49"], check=True, capture_output=True)
            else:   # a stand-in: a wrapper around the interpreter that runs this script, which has cryptography
                venv.mkdir(parents=True)
                if WINDOWS:   # a venv layout the launcher accepts: Scripts/python.exe is a copy of this interpreter
                    shutil.copy(sys.executable, venv / "python.exe")
                else:
                    (venv / "python").write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
                    (venv / "python").chmod(0o755)
            n = len(Office.log)
            r = _hook(env, "PostToolUse", {"tool_name": "Bash", "tool_use_id": "t1"})
            assert r.returncode == 0 and r.stdout == b"" and r.stderr == b"", r
            _wait(lambda: len(Office.log) > n, "a sealed batch")
            got = Office.log[-1]
            assert got["ctype"] == "application/octet-stream" and len(got["body"]) > 1000 and b"tool" not in got["body"][:200], got["ctype"]
            print("e2e: 3 ok  after the sealing venv exists the next hook delivered a sealed batch, with no other change")
        n = len(Office.log)
        for name, extra in (("PreToolUse", {"tool_name": "Bash", "tool_use_id": "t2"}), ("Stop", {})):   # a tool hook, then a terminal one
            t0 = time.monotonic()
            r = _hook(env, name, extra)
            took = time.monotonic() - t0
            assert r.returncode == 0 and r.stdout == b"" and r.stderr == b"", r
            print(f"e2e:   {name} returned in {took * 1000:.0f} ms")
        _wait(lambda: len(Office.log) >= n + 2, "the tool and Stop batches")
        if not sealed and not has_crypto:
            kinds = [e["kind"] for b in Office.log[n:] for e in json.loads(b["body"])["events"]]
            assert sorted(kinds) == ["stop", "tool_start"], kinds
        print("e2e: 4 ok  a tool hook and a Stop hook each delivered their event")
        print("e2e: ok")
        return 0
    finally:
        if WINDOWS:   # take the throwaway root out of the certificate store again
            subprocess.run(["certutil", "-delstore", "Root", CN], capture_output=True)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
