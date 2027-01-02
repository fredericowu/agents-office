"""``/agents-office:office``: the plugin's command, also the ``agents-office-plugin`` console script of this package.

The Claude plugin (``plugins/agents-office``) downloads and installs no code and needs no package for a cloud-hosted office (``office
<cli> install`` only copies the plugin's own files to ``$AGENTS_OFFICE_HOME/bundle``, see ``bundle.py``): it runs its own copy of
this module (``plugins/agents-office/lib``, written by ``scripts/sync_plugin_lib.py``) through ``hooks/office``. Only a self-hosted hub
needs the package (the install guide, docs/INSTALL.md, has the command). The lines below use the
console script's name; the plugin command is the same words after ``/agents-office:office``.

    agents-office-plugin [open]                    print the office URL (``--open``: also open a browser)
    agents-office-plugin setup --mode self-hosted [--name N] [--privacy labels|metadata] [--port P] [--dj] [--open]
    agents-office-plugin login [https://OFFICE.example.com] [--no-browser] [--name N] [--privacy labels|metadata]
    agents-office-plugin connect https://OFFICE.example.com <connect code> [--name N] [--privacy labels|metadata]
    agents-office-plugin setup --mode cloud-hosted --cloud-url https://... [--hub-key <base64>] [--name N]
    agents-office-plugin setup --mode self-hosted --no-autostart   # the hub is used only when it is already running
    agents-office-plugin disconnect self-hosted|cloud-hosted      # stop sending to one target, keep the other
    agents-office-plugin status [--json]
    agents-office-plugin pause | resume
    agents-office-plugin doctor                    exits 1 when anything is broken, naming it
    agents-office-plugin clear                     end every session this machine still shows (stuck figures)
    agents-office-plugin key rotate
    agents-office-plugin clis [--json]             every registered CLI: on PATH or not, wired or not, capabilities and gaps
    agents-office-plugin <cli> install|uninstall|status [--config-dir DIR]   wire one coding CLI (agents_office.adapters.NAMES)
    agents-office-plugin <cli> hook [<event>]      what that CLI runs per hook: payload on stdin, always exits 0

Setup writes ``config.json`` (0600, no secrets), makes the salt, and in self-hosted (local) mode prepares the hub's key and ingest token, starts
the hub on 127.0.0.1 and sends a sealed, empty self-test batch through the same path the hooks use. A cloud-hosted token is never an
argument: ``connect`` redeems a single-use connect code from the office's connect page into the 0600 ``cloud_token`` file, or the
token is the plugin's sensitive ``cloud_token`` option (``claude plugin configure``), which reaches the hooks only.

Nothing here prints a token, a connect code, a seed or a salt.
"""

from __future__ import annotations

import argparse
import base64
import http.client
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from importlib import metadata
from pathlib import Path
from typing import Callable

from . import emitter
from .tower import clean_tower_name


def release_wheel_url(version: str | None = None) -> str:
    """The GitHub Release wheel of this version: the working install source until the package is on PyPI."""
    if version is None:
        try:
            version = metadata.version("agents-office")
        except metadata.PackageNotFoundError:
            return "https://github.com/fredericowu/agents-office/releases/latest"
    return f"https://github.com/fredericowu/agents-office/releases/download/v{version}/agents_office-{version}-py3-none-any.whl"

_INSTALL_GUIDE = "https://github.com/fredericowu/agents-office/blob/master/docs/INSTALL.md"


_BROAD_ACL = ("Everyone", "BUILTIN\\Users", "NT AUTHORITY\\Authenticated Users", "Authenticated Users")


def acl_report(root: Path) -> tuple[bool, str]:
    """Windows: is the data dir readable by anyone but its owner? Reads ``icacls``; True (ok) when no broad group is in the ACL."""
    try:
        got = subprocess.run(["icacls", str(root)], capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return True, "ACL not readable (icacls did not run)"
    broad = [b for b in _BROAD_ACL if b.lower() in got.lower()]
    if broad:
        return False, f"{root} is readable by {', '.join(broad)}: run `icacls \"{root}\" /inheritance:r /grant:r \"%USERNAME%:(OI)(CI)F\"`"
    return True, f"{root} is private to this user (ACL)"


def sealing_commands(root: Path, windows: bool | None = None) -> list[str]:
    """The two commands that make ``<root>/venv`` hold the cryptography library. Printed for the user to run; the plugin never runs them."""
    win = (os.name == "nt") if windows is None else windows
    lib = "cryptography>=47,<49"
    if win:
        venv = str(root / "venv")
        return [f'py -3 -m venv "{venv}"', f'"{venv}\\Scripts\\python.exe" -m pip install "{lib}"']
    venv = str(root / "venv")
    return [f'python3 -m venv "{venv}"', f'"{venv}/bin/python" -m pip install "{lib}"']


def _need_package(out: Callable[[str], None]) -> int:
    out("a self-hosted office needs the agents-office package (the hub is in it); the plugin never installs it. Install it once, "
        f"following the install guide: {_INSTALL_GUIDE}")
    return 1


_ARGV: list[str] = []   # what main() was called with: the bundled copy hands a self-hosted command on, unchanged


def _hand_to_package(out: Callable[[str], None]) -> int:
    """The plugin's own copy has no hub. When the package is installed its ``agents-office-plugin`` runs the same command (in its own
    interpreter, without the plugin's folder on the path); otherwise say what to install."""
    exe = shutil.which("agents-office-plugin")
    if exe is None:
        return _need_package(out)
    try:
        return subprocess.run([exe, *_ARGV], env=emitter._env_without_bundle()).returncode
    except OSError:
        return _need_package(out)


READY_WAIT_S = 10.0
CONNECT_PATH = "/ingest/v1/connect"
KEY_PATH = "/ingest/v1/key"
OFFICE_PATH = "/ingest/v1/office"


def _cfg_or_default(root: Path) -> dict:
    return emitter.load_config(root) or emitter.default_config()


def _url(cfg: dict) -> str:
    if cfg.get("mode") == "cloud":
        return str((cfg.get("cloud") or {}).get("url") or "")
    return f"http://127.0.0.1:{(cfg.get('local') or {}).get('port', emitter.DEFAULT_PORT)}/"


def _local_cfg(root: Path):
    from . import local   # the hub side: FastAPI comes with the [local] extra, never imported by the emitter
    return local.config_from_env({}, data_dir=str(root))


def _status_body(port: int, timeout: float = 1.5) -> dict | None:
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/status", headers={"Host": f"127.0.0.1:{port}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except (urllib.error.URLError, OSError, ValueError):
        return None


def wait_ready(port: int, timeout: float = READY_WAIT_S, sleep: Callable[[float], None] = time.sleep) -> bool:
    end = time.time() + timeout
    while True:
        if _status_body(port, timeout=0.5) is not None:
            return True
        if time.time() >= end:
            return False
        sleep(0.2)


def _enabled(cfg: dict, target: str) -> bool:
    sec = cfg.get(target) if isinstance(cfg.get(target), dict) else {}
    return sec["enabled"] if isinstance(sec.get("enabled"), bool) else cfg.get("mode") == target


def _switch_mode(cfg: dict, new: str) -> None:
    """Make ``new`` the legacy mode without changing what the other target does: its enabled flag and privacy level are written
    down first, because the legacy ``mode`` and ``privacy.level`` no longer decide them."""
    old = cfg.get("mode")
    priv = cfg.setdefault("privacy", {})
    for tg in ("local", "cloud"):
        sec = cfg.setdefault(tg, {})
        if "enabled" not in sec:
            sec["enabled"] = old == tg
    if old in ("local", "cloud") and old != new and "privacy" not in cfg[old]:
        cfg[old]["privacy"] = priv.get("level", "labels")
    if new in ("local", "cloud") and cfg[new].get("privacy") in emitter.PRIVACY and old != new:
        priv["level"] = cfg[new]["privacy"]
    cfg["mode"] = new


def _office_name(cfg: dict, args, out: Callable[[str], None]) -> None:
    name = clean_tower_name(args.name) if args.name is not None else ""
    if args.name is not None and not name:
        out(f"office name refused (1-40 characters, no markup or control characters); using {emitter.DEFAULT_NAME!r}")
    cfg["office"] = {"name": name or (cfg.get("office") or {}).get("name") or emitter.DEFAULT_NAME}


def _push_office_name(base: str, token: str, args, out: Callable[[str], None]) -> None:
    """Tell the hosted office the name the user chose (``PUT /ingest/v1/office``), so its page shows it. Only a name given on the command
    line is sent, never the default. The local name is already saved; this adds one line saying whether the hosted office took it."""
    name = clean_tower_name(args.name) if getattr(args, "name", None) is not None else ""
    if not name or not token:
        return
    status, _ = _office_call("PUT", base + OFFICE_PATH, {"name": name}, token=token)
    if status == 200:
        out(f"renamed    the hosted office is now called {name!r}")
    elif status == 403:
        out("name       kept on this machine only: this hosted office is shared, so its name is set by its owner in the office settings")
    elif status in (404, 405):
        out("name       kept on this machine only: this hosted office does not support naming from the plugin yet")
    else:
        out(f"name       kept on this machine only: the hosted office was not told ({_refused(status, 'rename')}); run `/agents-office:office setup` again to retry")


def _enable_target(cfg: dict, mode: str, privacy: str | None) -> None:
    """Turn the ``local`` or ``cloud`` target on and make it the legacy mode; the other target keeps its state. Cloud defaults to
    ``metadata`` (hashed projects, collapsed MCP tool names); the self-hosted level was saved on its own target by ``_switch_mode``."""
    _switch_mode(cfg, mode)
    cfg[mode]["enabled"] = True
    if privacy:
        cfg.setdefault("privacy", {})["level"] = privacy
        cfg[mode]["privacy"] = privacy
    elif mode == "cloud" and cfg["cloud"].get("privacy") not in emitter.PRIVACY:
        cfg["cloud"]["privacy"] = cfg.setdefault("privacy", {})["level"] = "metadata"


def _hub_key(raw) -> bytes:
    try:
        key = base64.b64decode(raw or "", validate=True)
    except (ValueError, TypeError):
        return b""
    return key if len(key) == 1216 else b""   # an X-Wing encapsulation key


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None   # a redirect could carry the code or the token to another host, or down to http


def _office_call(method: str, url: str, body: dict | None = None, token: str = "", timeout: float = 15.0) -> tuple[int, dict]:
    """One JSON call to the office, no Origin header, no redirects. ``(status, body)``; a status of 0 means no answer."""
    headers = {"User-Agent": "agents-office-plugin", "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout) as r:
            status, raw = r.status, r.read(65536)
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            raw = exc.read(65536)
        except (OSError, http.client.HTTPException):   # the peer dropped the connection after the status line
            raw = b""
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException):
        return 0, {}
    try:
        doc = json.loads(raw)
    except ValueError:
        doc = {}
    return status, doc if isinstance(doc, dict) else {}


def _refused(status: int, what: str) -> str:
    """One readable line for a failed office call. ``what`` names the step."""
    if status == 0:
        return f"{what}: the office did not answer (check the address and your network), try again"
    if status == 401:
        return f"{what}: the office refused it"
    if status == 403:
        return f"{what}: the office refused this request (HTTP 403)"
    if status == 404:
        return f"{what}: this office does not have cloud connect turned on (HTTP 404)"
    if status >= 500:
        return f"{what}: the office is busy or unavailable (HTTP {status}), try again"
    return f"{what}: unexpected answer from the office (HTTP {status})"


def _printable(v, cap: int = 60) -> str:
    return "".join(c for c in str(v) if c.isprintable())[:cap]


def cmd_connect(root: Path, args, out: Callable[[str], None]) -> int:
    """Redeem a connect code from the office's connect page: store the token (0600), the key, and turn the cloud target on."""
    url = (args.url or "").strip()
    if not url.startswith("https://") or not emitter.origin(url):
        out("connect needs an https:// address (plain http is refused); nothing was sent")
        return 2
    base = url.rstrip("/")
    status, doc = _office_call("POST", base + CONNECT_PATH, {"code": (args.code or "").strip()})
    if status == 401:
        out("connect: the code was refused: it is wrong, already used or older than 10 minutes. Make a new one on the office's connect page")
        return 1
    if status != 200:
        out(_refused(status, "connect") + (" (if it is refused next time, make a new code)" if status >= 500 else ""))
        return 1
    return _store_connection(root, args, base, doc, out, "connect")


def _store_connection(root: Path, args, base: str, doc: dict, out: Callable[[str], None], what: str) -> int:
    """The saving half of ``connect`` and ``login``: validate the office's token answer, then write the token (0600), the key and
    the cloud target. ``what`` prefixes the messages. One copy, so both commands leave the same files."""
    token, key = doc.get("token"), _hub_key(doc.get("public_key"))
    if not isinstance(token, str) or not token.startswith("awoi_") or not key:
        out(f"{what}: the office's answer was not a valid token and key; nothing was saved")
        return 1
    cfg = _cfg_or_default(root)
    _office_name(cfg, args, out)
    if not emitter.load_config(root):
        cfg["mode"] = "cloud"   # nothing was connected before: no other target to keep
    _enable_target(cfg, "cloud", args.privacy)
    cfg["paused"] = False
    exp = doc.get("expires_at")
    cfg["cloud"] = {**cfg["cloud"], "url": base, "hub_key": base64.b64encode(key).decode(), "plain": doc.get("plain") is True}
    if isinstance(exp, (int, float)) and not isinstance(exp, bool):
        cfg["cloud"]["token_expires"] = float(exp)   # a date, not a secret: lets doctor warn before the token lapses
    else:
        cfg["cloud"].pop("token_expires", None)
    try:
        emitter.write_private(root / "cloud_token", token)
        emitter.save_config(root, cfg)
        emitter.salt(root)
    except OSError as exc:
        out(f"{what}: cannot write under {root} ({type(exc).__name__}); fix the folder and try again with a new "
            + ("connect code" if what == "connect" else "login"))
        return 1
    when = time.strftime("%Y-%m-%d", time.gmtime(exp)) if isinstance(exp, (int, float)) and not isinstance(exp, bool) else "unknown"
    out(f"connected  {emitter.origin(base)}   install {_printable(doc.get('install')) or 'unnamed'}   token valid until {when}")
    out(f"office     {cfg['office']['name']}   privacy {cfg['cloud']['privacy']}")
    _push_office_name(base, token, args, out)
    if _enabled(cfg, "local"):
        out("kept       the self-hosted target stays on; every launch sends to both")
    out("next       start a Claude Code session")
    return 0


def _fetch_key(base: str, token: str) -> tuple[bytes | None, str, bool]:
    """The office's public key and whether it accepts unsealed JSON (``plain``), read with the stored token.
    ``(key, "", plain)`` or ``(None, one readable line, False)``."""
    if not token:
        return None, ("cloud-hosted mode needs --hub-key, or a token to fetch it with: run `/agents-office:office connect <url> <code>` "
                      "first (code from the office's connect page)"), False
    status, doc = _office_call("GET", base + KEY_PATH, token=token)
    if status == 401:
        return None, ("cloud-hosted mode: the office refused the stored token (expired or revoked): make a new connect code and run "
                      "`/agents-office:office connect <url> <code>`"), False
    if status != 200:
        return None, _refused(status, "cloud-hosted mode"), False
    key = _hub_key(doc.get("public_key"))
    return (key, "", doc.get("plain") is True) if key else (None, "cloud-hosted mode: the office's answer had no valid public key; nothing was saved", False)


def cmd_setup(root: Path, args, out: Callable[[str], None]) -> int:
    if args.mode == "local" and emitter.bundled():   # nothing is saved here: the package's own command does the whole setup
        return _hand_to_package(out)
    cfg = _cfg_or_default(root)
    connected = (cfg.get("cloud") or {}).get("url")   # the office the stored token belongs to, before this run rewrites it
    fresh = not emitter.load_config(root)
    key = b""
    plain = None   # unchanged unless the hub's key answer says
    if args.mode == "cloud":
        if not (args.cloud_url or "").startswith("https://"):
            out("cloud-hosted mode needs --cloud-url https://... (plain http is refused)")
            return 2
        if args.hub_key:
            key = _hub_key(args.hub_key)
            if not key:
                out("cloud-hosted mode needs --hub-key: the hub's public key, base64 (1216 bytes decoded)")
                return 2
        else:
            saved = (cfg.get("cloud") or {}).get("url")
            if not saved or emitter.origin(args.cloud_url) != emitter.origin(saved):
                out("cloud-hosted setup without --hub-key only talks to the office you connected; "
                    "run `/agents-office:office connect <url> <code>` for this one, or pass --hub-key")
                return 2
            got, err, plain = _fetch_key(args.cloud_url.rstrip("/"), emitter.cloud_token(root, os.environ))
            if got is None:
                out(err)
                return 2
            key = got
    _office_name(cfg, args, out)
    if fresh:
        cfg["mode"] = args.mode   # nothing was connected before: no other target to keep
    _enable_target(cfg, args.mode, args.privacy)
    if args.port:
        cfg.setdefault("local", {})["port"] = args.port
    if args.dj is not None:
        cfg["dj"] = {"enabled": bool(args.dj)}
    cfg["paused"] = False
    if args.mode == "local":
        cfg["local"]["autostart"] = True if args.autostart is None else bool(args.autostart)
    elif args.autostart is not None:
        cfg.setdefault("local", {})["autostart"] = bool(args.autostart)
    if args.mode == "cloud":
        cfg["cloud"] = {**cfg["cloud"], "url": args.cloud_url.rstrip("/"), "hub_key": base64.b64encode(key).decode()}
        if plain is not None:
            cfg["cloud"]["plain"] = plain
    emitter.save_config(root, cfg)
    emitter.salt(root)
    out(f"office  {cfg['office']['name']}   mode {cfg['mode']}   privacy {cfg['privacy']['level']}")
    other = "local" if args.mode == "cloud" else "cloud"
    if _enabled(cfg, other):
        out(f"kept    the {'self-hosted' if other == 'local' else 'cloud-hosted'} target stays on; every launch sends to both")
    if args.mode == "cloud":
        tok = emitter.cloud_token(root, os.environ)
        if tok:
            out("cloud-hosted   a token is stored; start a Claude Code session")
            if connected and emitter.origin(args.cloud_url) == emitter.origin(connected):   # never hand the token to another origin
                _push_office_name(args.cloud_url.rstrip("/"), tok, args, out)
        else:
            out("cloud-hosted   no token yet: run `/agents-office:office connect <url> <code>` (code from the office's connect page), "
                "or set it with `claude plugin configure agents-office` (cloud_token); it is never typed in chat")
        return 0
    from . import cli
    cli.prepare(_local_cfg(root))
    s = emitter.settings(root, cfg, {})
    out(f"launch  {'the hub starts by itself when a session starts' if s.autostart else 'the hub is used only when it is already running (--autostart to change)'}")
    if args.no_start:
        out(f"hub     not started (--no-start); run `python -m agents_office hub --data-dir {root} serve`")
        return 0
    emitter.ensure_hub(s)
    if not wait_ready(s.port):
        out(f"hub     did not answer on 127.0.0.1:{s.port} within {READY_WAIT_S:.0f} s; see {root / 'run' / 'hub.log'}")
        return 1
    got = self_test(s)
    out(f"test    sealed self-test batch: {got}")
    out(f"open    {_url(cfg)}")
    if args.open:
        webbrowser.open(_url(cfg))
    return 0 if got == "ok" else 1


def cmd_login(root: Path, args, out) -> int:
    from . import login
    return login.cmd_login(root, args, out)


def cmd_disconnect(root: Path, args, out) -> int:
    cfg = emitter.load_config(root)
    if cfg is None:
        out("not set up yet: run `/agents-office:office setup`")
        return 1
    target = {"self-hosted": "local", "cloud-hosted": "cloud"}[args.target]
    if not _enabled(cfg, target):
        out(f"{args.target} is not connected")
        return 0
    rest = "cloud" if target == "local" else "local"
    _switch_mode(cfg, rest if _enabled(cfg, rest) else "off")
    cfg[target]["enabled"] = False
    if target == "cloud":
        (root / "cloud_token").unlink(missing_ok=True)
        cfg["cloud"].pop("token_expires", None)
    emitter.save_config(root, cfg)
    out(f"disconnected {args.target}; " + (f"events still go to {'cloud-hosted' if rest == 'cloud' else 'self-hosted'}"
                                          if cfg["mode"] != "off" else "nothing is sent now (mode off)"))
    if target == "cloud":
        out("a token set with `claude plugin configure agents-office` stays in Claude's storage: clear cloud_token there")
    return 0


def self_test(s: emitter.Settings) -> str:
    """A sealed, empty batch through the hooks' path. ``unsealed`` (skipped, nothing is sent) when the sealing library is missing."""
    if not emitter.sealing_available():
        return "unsealed"
    blob = emitter.seal_batch(s, [])
    return "no_key" if blob is None else emitter.post(s, blob)


def cmd_open(root: Path, args, out) -> int:
    cfg = emitter.load_config(root)
    if cfg is None:
        out("not set up yet: run `/agents-office:office setup`")
        return 1
    if cfg.get("mode") == "local":
        s = emitter.settings(root, cfg, {})
        emitter.ensure_hub(s)
    out(_url(cfg))
    if getattr(args, "open", False):
        webbrowser.open(_url(cfg))
    return 0


def status_info(root: Path) -> dict:
    cfg = emitter.load_config(root)
    if cfg is None:
        return {"setup": False, "home": str(root)}
    s = emitter.settings(root, cfg, os.environ)
    tgs = emitter.targets(root, cfg, os.environ)
    state = emitter.read_status(root).get("targets") or {}
    per = {}
    sealed = emitter.sealing_available()
    for t in tgs:
        st = state.get(t.target) if isinstance(state.get(t.target), dict) else {}
        body = _status_body(t.port) if t.target == "local" else None
        per[t.target] = {
            "privacy": t.privacy, "state": st.get("state", "unknown"), "last_ok": st.get("last_ok"),
            "origin": st.get("origin") or (emitter.origin(t.url) if t.target == "cloud" else f"http://127.0.0.1:{t.port}"),
            "autostart": t.autostart if t.target == "local" else None,
            "hub": ("running" if body is not None else "down") if t.target == "local" else "n/a",
            # the plugin option exists only in hook processes: a token seen working there is "accepted"
            "token": "present" if t.token else ("accepted" if st.get("state") == "ok" and t.target == "cloud" else
                                                 ("n/a" if t.target == "local" else "absent")),
            "public_key": "present" if t.public_key else "absent", "sealed": sealed, "spooled": len(emitter.spooled(root, t.target)),
        }
    sessions = root / "run" / "sessions"
    body = _status_body(s.port) if s.mode == "local" else None
    return {
        "setup": True, "home": str(root), "mode": s.mode, "office": (cfg.get("office") or {}).get("name", ""), "privacy": s.privacy,
        "paused": s.paused, "url": _url(cfg), "hub": "running" if body is not None else ("n/a" if s.mode != "local" else "down"),
        "token": "present" if s.token else "absent", "public_key": "present" if s.public_key else "absent",
        "spooled": len(emitter.spooled(root)), "sessions": len(list(sessions.iterdir())) if sessions.is_dir() else 0,
        "sealed": sealed, "targets": per,
    }


def cmd_status(root: Path, args, out) -> int:
    info = status_info(root)
    if args.json:
        out(json.dumps(info, indent=2))
        return 0
    if not info["setup"]:
        out("not set up yet: run `/agents-office:office setup`")
        return 1
    out(f"office   {info['office']}   mode {info['mode']}   privacy {info['privacy']}{'   PAUSED' if info['paused'] else ''}")
    names = {"local": "self-hosted", "cloud": "cloud-hosted"}
    for tg, v in info["targets"].items():
        line = f"{names[tg]:<13}{v['state']}   {v['origin']}   privacy {v['privacy']}   {v['spooled']} batch(es) spooled"
        if tg == "local":
            line += f"   hub {v['hub']}   autostart {'on' if v['autostart'] else 'off'}"
        else:
            line += f"   token {v['token']}"
        line += f"   sealed {'yes' if v['sealed'] else 'no'}"
        out(line)
        if v["state"] == "seal_required":
            out("             nothing is sent: this office accepts only sealed events and the cryptography library is missing "
                "(`/agents-office:office doctor` shows how to turn sealing on)")
        if v["state"] == "unauthorized":
            out("             the token was refused: run `/agents-office:office login` (or `/agents-office:office connect <url> <code>` "
                "with a new code from the office's connect page)"
                if tg == "cloud" else "             the hub refused the token: run `/agents-office:office setup`")
    if not info["targets"]:
        out("targets  none: nothing is sent (mode off)")
    out(f"emitter  {info['sessions']} open session(s)")
    return 0


def _set_paused(root: Path, value: bool, out) -> int:
    cfg = emitter.load_config(root)
    if cfg is None:
        out("not set up yet: run `/agents-office:office setup`")
        return 1
    cfg["paused"] = value
    emitter.save_config(root, cfg)
    out("paused: hooks send nothing until `resume`" if value else "resumed: hooks send events again")
    return 0


def cmd_pause(root, args, out) -> int:
    return _set_paused(root, True, out)


def cmd_resume(root, args, out) -> int:
    return _set_paused(root, False, out)


def doctor(root: Path) -> list[tuple[str, bool, str]]:
    """``(check, ok, detail)`` for each thing the plugin needs."""
    checks: list[tuple[str, bool, str]] = []
    checks.append(("python", sys.version_info >= (3, 9), f"{sys.version.split()[0]} ({sys.executable})"))
    if emitter.bundled():
        checks.append(("package", True, "the plugin's own copy is running (no package needed for a cloud-hosted office)"))
    else:
        try:
            checks.append(("package", True, f"agents-office {metadata.version('agents-office')}"))
        except Exception:  # noqa: BLE001 - running from a source tree
            checks.append(("package", True, "agents_office from a source tree"))
    try:
        from .seal import xwing   # noqa: F401 - needs cryptography with ML-KEM
        checks.append(("crypto", True, "X-Wing available"))
    except Exception as exc:  # noqa: BLE001
        checks.append(("crypto", True, "sealing is off: the Python cryptography library (with ML-KEM) is not available to this Python, so "
                       "batches are not sealed; a self-hosted hub gets nothing, a cloud-hosted office gets events only if it accepts "
                       f"unsealed ones, hashed and over https ({type(exc).__name__}). Turn sealing on with these two commands "
                       f"(the plugin never runs them): {' then '.join(sealing_commands(root))}"))
    checks.append(("hooks", True, "the plugin's launcher runs the bundled emitter; nothing needs to be on PATH"))
    cfg = emitter.load_config(root)
    checks.append(("config", cfg is not None, str(root / "config.json") if cfg else "missing: run setup"))
    if cfg is None:
        return checks
    mode = cfg.get("mode")
    if os.name == "nt":   # mode bits mean nothing on Windows: report who the data dir's ACL lets in
        ok, detail = acl_report(root)
        checks.append(("permissions", ok, detail))
    else:
        try:
            st = (root / "config.json").stat().st_mode & 0o777
            checks.append(("permissions", st == 0o600, f"config.json {oct(st)}"))
        except OSError:
            pass
    s = emitter.settings(root, cfg, os.environ)
    tgs = emitter.targets(root, cfg, os.environ)
    state = emitter.read_status(root).get("targets") or {}
    for tg in tgs:
        pre = f"{tg.target} " if len(tgs) > 1 else ""
        checks.append((pre + "public key", tg.public_key is not None,
                       "present" if tg.public_key else "missing (start the hub, or setup)"))
        st = state.get(tg.target) if isinstance(state.get(tg.target), dict) else {}
        if tg.target == "cloud":
            tok_ok = bool(tg.token) or st.get("state") == "ok"
            checks.append((pre + "token", tok_ok, "present" if tg.token else ("accepted by the hub" if tok_ok else
                           "missing: `/agents-office:office connect <url> <code>` (or `claude plugin configure agents-office`)")))
            exp = (cfg.get("cloud") or {}).get("token_expires")
            if isinstance(exp, (int, float)) and not isinstance(exp, bool) and (root / "cloud_token").is_file():
                left = (exp - time.time()) / 86400
                if left <= 0:
                    detail = "the stored token expired: make a new connect code"
                elif left <= 7:
                    detail = f"the stored token expires in {left:.0f} day(s): make a new connect code"
                else:
                    detail = f"the stored token is valid for {left:.0f} more day(s)"
                checks.append((pre + "expiry", left > 7, detail))
            f = root / "cloud_token"
            if os.name != "nt" and f.is_file() and f.stat().st_mode & 0o077:
                checks.append(("cloud_token", False, f"{f} must be 0600 (it is ignored until then)"))
            checks.append((pre + "connection", st.get("state") != "unauthorized", "the hub refused the token: run "
                           "`/agents-office:office connect <url> <code>` with a new code (or `claude plugin configure agents-office`)" if st.get("state") == "unauthorized" else
                           f"{st.get('state', 'no send recorded yet')} ({st.get('origin') or emitter.origin(tg.url)})"))
        else:
            checks.append((pre + "token", bool(tg.token), "present" if tg.token else "missing: start the hub"))
    if any(tg.target == "local" for tg in tgs):
        ls = next(tg for tg in tgs if tg.target == "local")
        if emitter.bundled():   # the hub is the installed package's job
            exe = shutil.which("agents-office")
            checks.append(("hub package", exe is not None, exe or f"a self-hosted office needs the package, install guide: {_INSTALL_GUIDE}"))
        else:
            try:
                import fastapi  # noqa: F401
                import uvicorn  # noqa: F401
                checks.append(("hub deps", True, "fastapi, uvicorn"))
            except ImportError:
                checks.append(("hub deps", False, f"fastapi/uvicorn missing: reinstall the package with the [local] extra, install guide: {_INSTALL_GUIDE}"))
        body = _status_body(ls.port)
        checks.append(("hub", body is not None, f"127.0.0.1:{ls.port} {'answers' if body is not None else 'does not answer'}"
                       + ("" if ls.autostart or body is not None else " (autostart off: start it with `agents-office hub serve`)")))
        if body is not None and ls.public_key is not None and ls.token and emitter.sealing_available():
            got = self_test(ls)
            checks.append(("ingest", got == "ok", f"sealed self-test: {got}"))
        elif body is not None and not emitter.sealing_available():
            checks.append(("ingest", False, "sealed self-test skipped: sealing is off, so a self-hosted hub receives nothing"))
    n = len(emitter.spooled(root))
    checks.append(("spool", n == 0, f"{n} batch(es) waiting" if n else "empty"))
    checks.append(("paused", not s.paused, "paused" if s.paused else "sending"))
    return checks


def cmd_doctor(root: Path, args, out) -> int:
    bad = 0
    for name, ok, detail in doctor(root):
        out(f"{'ok  ' if ok else 'FAIL'}  {name:<11} {detail}")
        bad += 0 if ok else 1
    return 1 if bad else 0


def cmd_clear(root: Path, args, out) -> int:
    """End every session this machine still tracks: the hub drops their figures and open waits."""
    cfg = emitter.load_config(root)
    if cfg is None:
        out("not set up yet")
        return 1
    tgs = emitter.targets(root, cfg, os.environ)
    s = tgs[0] if tgs else emitter.settings(root, cfg, os.environ)
    d = root / "run" / "sessions"
    names = sorted(p.name for p in d.iterdir()) if d.is_dir() else []
    now = time.time_ns() // 1000
    events = [{"kind": "session_end", "session": n, "seq": now + i, "ts": now // 1000} for i, n in enumerate(names)]
    if events:
        got = "; ".join(f"{x.target}: {emitter.deliver(x, events)}" for x in tgs) if len(tgs) > 1 else emitter.deliver(s, events)
        for n in names:
            emitter.track(s, "SessionEnd", {}, {"kind": "session_end", "session": n})
        out(f"cleared {len(names)} session(s): {got}")
    else:
        out("no open sessions on this machine")
    return 0


def clis(env: dict | None = None) -> list[dict]:
    """One entry per registered CLI adapter (``agents_office.adapters.NAMES``): where its command is on PATH, whether its hooks are
    wired to this office in its default config folder, what it can report (``Capabilities``) and what the office will not show."""
    from dataclasses import asdict

    from . import adapters
    env = os.environ if env is None else env
    rows = []
    for a in adapters.each():
        try:
            home = a.config_home(None, env)
            w = a.wired(home)
            wired = "yes" if w.wired and not w.missing else "partial" if w.wired else "no"
        except (OSError, ValueError) as exc:
            home, wired = None, f"unknown ({exc})"
        rows.append({"cli": a.name, "label": a.label, "binary": a.binary,
                     "path": shutil.which(a.binary, path=env.get("PATH")) if a.binary else None,
                     "wired": wired, "wired_by": "plugin" if a.self_wired else "office", "config_dir": str(home) if home else None,
                     "capabilities": asdict(a.caps), "gaps": a.caps.gaps(), "note": a.note})
    return rows


def cmd_clis(root: Path, args, out) -> int:
    """``office clis``: every CLI the office can show, whether it is installed and wired, and its declared gaps. Reads only."""
    rows = clis()
    if getattr(args, "json", False):
        out(json.dumps(rows, indent=2))
        return 0
    for r in rows:
        found = r["path"] or f"not found ({r['binary']} is not on PATH)"
        where = f" in {r['config_dir']}" if r["wired_by"] == "office" and r["config_dir"] else ""
        how = ("the running copy's plugin manifest; Claude Code runs it only when the plugin is installed and enabled"
               if r["wired_by"] == "plugin" else f"`office {r['cli']} install` wires it")
        out(f"{r['cli']:<12} {r['label']}")
        out(f"  installed: {found}")
        out(f"  wired:     {r['wired']}{where} ({how})")
        c = r["capabilities"]
        flags = [f"session_end={c['session_end']}"] + [f"{k}={'yes' if v else 'no'}" for k, v in c.items() if k != "session_end"]
        out(f"  reports:   {' '.join(flags)}")
        out(f"  not shown: {', '.join(r['gaps']) or 'nothing (reports everything the office shows)'}")
        if r["note"]:
            out(f"  note:      {r['note']}")
    return 0


def cmd_key_rotate(root: Path, args, out) -> int:
    cfg = emitter.load_config(root)
    if cfg is None or cfg.get("mode") != "local":
        out("key rotation is for a self-hosted office (a cloud-hosted hub rotates its own key)")
        return 1
    try:
        from . import cli
    except ImportError:
        return _hand_to_package(out)
    return cli.cmd_rotate(_local_cfg(root), args, out)


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="office")
    sub = ap.add_subparsers(dest="cmd")
    o = sub.add_parser("open")
    o.add_argument("--open", action="store_true")
    o.set_defaults(fn=cmd_open)
    st = sub.add_parser("setup")
    st.add_argument("--mode", choices=("local", "cloud", "self-hosted", "cloud-hosted"), default="local",
                    help="self-hosted (alias: local) or cloud-hosted (alias: cloud)")
    st.add_argument("--name")
    st.add_argument("--privacy", choices=emitter.PRIVACY)
    st.add_argument("--port", type=int)
    st.add_argument("--dj", action="store_true", default=None)
    st.add_argument("--cloud-url")
    st.add_argument("--hub-key")
    st.add_argument("--open", action="store_true")
    st.add_argument("--no-start", action="store_true")
    st.add_argument("--autostart", action=argparse.BooleanOptionalAction, default=None,
                    help="self-hosted: start the hub when a session starts and it is not running (default: on)")
    st.set_defaults(fn=cmd_setup)
    cn = sub.add_parser("connect", help="redeem a connect code from the office's connect page")
    cn.add_argument("url", help="the office's https:// address")
    cn.add_argument("code", help="the single-use connect code")
    cn.add_argument("--name")
    cn.add_argument("--privacy", choices=emitter.PRIVACY)
    cn.set_defaults(fn=cmd_connect)
    lg = sub.add_parser("login", help="connect to a cloud-hosted office by approving a code in a browser")
    lg.add_argument("url", nargs="?", default="", help="the office's https:// address (default: the hosted office)")
    lg.add_argument("--name")
    lg.add_argument("--privacy", choices=emitter.PRIVACY)
    lg.add_argument("--no-browser", action="store_true", help="only print the address and the code")
    lg.set_defaults(fn=cmd_login)
    dc = sub.add_parser("disconnect")
    dc.add_argument("target", choices=("self-hosted", "cloud-hosted"))
    dc.set_defaults(fn=cmd_disconnect)
    s2 = sub.add_parser("status")
    s2.add_argument("--json", action="store_true")
    s2.set_defaults(fn=cmd_status)
    sub.add_parser("pause").set_defaults(fn=cmd_pause)
    sub.add_parser("resume").set_defaults(fn=cmd_resume)
    sub.add_parser("doctor").set_defaults(fn=cmd_doctor)
    sub.add_parser("clear").set_defaults(fn=cmd_clear)
    cl = sub.add_parser("clis", help="every coding CLI the office can show: installed, wired, and what it cannot report")
    cl.add_argument("--json", action="store_true")
    cl.set_defaults(fn=cmd_clis)
    k = sub.add_parser("key").add_subparsers(dest="key_cmd", required=True)
    k.add_parser("rotate").set_defaults(fn=cmd_key_rotate)
    from . import adapters
    for adapter in adapters.each():   # office <cli> install|uninstall|status|hook, one per registered CLI
        adapter.add_parser(sub)
    return ap


def main(argv: list[str] | None = None, out: Callable[[str], None] = print, env: dict | None = None) -> int:
    global _ARGV
    _ARGV = list(sys.argv[1:] if argv is None else argv)
    args = parser().parse_args(argv)
    if getattr(args, "fn", None) is None:
        args = parser().parse_args(["open", *([] if argv is None else argv)])
    if getattr(args, "cli_cmd", None) != "hook":   # never on a hook: an installed CLI's stable copy follows a plugin update
        from . import bundle
        bundle.refresh(emitter.home(env))
    if args.cmd == "setup":   # user-facing names map onto the stored config values
        args.mode = {"self-hosted": "local", "cloud-hosted": "cloud"}.get(args.mode, args.mode)
    if args.cmd == "setup" and args.port is not None and not 1 <= args.port <= 65535:
        out("--port must be 1-65535")
        return 2
    return args.fn(emitter.home(env), args, out)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
