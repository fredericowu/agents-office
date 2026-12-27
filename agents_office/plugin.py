"""``/agents-office:office``: the plugin's command, the ``agents-office-plugin`` console script of this package.

The Claude plugin (``plugins/agents-office``) installs nothing: the user installs this package once
(``uv tool install "agents-office[local] @ <release wheel URL>"``, see ``release_wheel_url``), and the plugin calls ``agents-office-plugin`` and ``agents-office-emit``
on PATH.

    agents-office-plugin [open]                    print the office URL (``--open``: also open a browser)
    agents-office-plugin setup --mode self-hosted [--name N] [--privacy labels|metadata] [--port P] [--dj] [--open]
    agents-office-plugin setup --mode cloud-hosted --cloud-url https://... --hub-key <base64> [--name N]
    agents-office-plugin status [--json]
    agents-office-plugin pause | resume
    agents-office-plugin doctor                    exits 1 when anything is broken, naming it
    agents-office-plugin clear                     end every session this machine still shows (stuck figures)
    agents-office-plugin key rotate

Setup writes ``config.json`` (0600, no secrets), makes the salt, and in self-hosted (local) mode prepares the hub's key and ingest token, starts
the hub on 127.0.0.1 and sends a sealed, empty self-test batch through the same path the hooks use. A cloud-hosted token is never an
argument: it is the plugin's sensitive ``cloud_token`` option (``claude plugin configure``), which reaches the hooks only.

Nothing here prints a token, a seed or a salt.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import sys
import time
import urllib.error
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

READY_WAIT_S = 10.0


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


def cmd_setup(root: Path, args, out: Callable[[str], None]) -> int:
    cfg = _cfg_or_default(root)
    name = clean_tower_name(args.name) if args.name is not None else ""
    if args.name is not None and not name:
        out(f"office name refused (1-40 characters, no markup or control characters); using {emitter.DEFAULT_NAME!r}")
    cfg["office"] = {"name": name or (cfg.get("office") or {}).get("name") or emitter.DEFAULT_NAME}
    cfg["mode"] = args.mode
    if args.privacy:
        cfg.setdefault("privacy", {})["level"] = args.privacy
    elif args.mode == "cloud" and not emitter.load_config(root):
        cfg.setdefault("privacy", {})["level"] = "metadata"   # Cloud default: hashed projects, collapsed MCP tool names
    if args.port:
        cfg.setdefault("local", {})["port"] = args.port
    if args.dj is not None:
        cfg["dj"] = {"enabled": bool(args.dj)}
    cfg["paused"] = False
    if args.mode == "cloud":
        if not (args.cloud_url or "").startswith("https://"):
            out("cloud-hosted mode needs --cloud-url https://... (plain http is refused)")
            return 2
        try:
            key = base64.b64decode(args.hub_key or "", validate=True)
        except (ValueError, TypeError):
            key = b""
        if len(key) != 1216:   # an X-Wing encapsulation key
            out("cloud-hosted mode needs --hub-key: the hub's public key, base64 (1216 bytes decoded)")
            return 2
        cfg["cloud"] = {"url": args.cloud_url.rstrip("/"), "hub_key": base64.b64encode(key).decode()}
    emitter.save_config(root, cfg)
    emitter.salt(root)
    out(f"office  {cfg['office']['name']}   mode {cfg['mode']}   privacy {cfg['privacy']['level']}")
    if args.mode == "cloud":
        out("cloud-hosted   set the token with `claude plugin configure agents-office` (cloud_token); it is never typed in chat")
        return 0
    from . import cli
    cli.prepare(_local_cfg(root))
    s = emitter.settings(root, cfg, {})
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


def self_test(s: emitter.Settings) -> str:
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
    body = _status_body(s.port) if s.mode == "local" else None
    sessions = root / "run" / "sessions"
    return {
        "setup": True, "home": str(root), "mode": s.mode, "office": (cfg.get("office") or {}).get("name", ""), "privacy": s.privacy,
        "paused": s.paused, "url": _url(cfg), "hub": "running" if body is not None else ("n/a" if s.mode != "local" else "down"),
        "token": "present" if s.token else "absent", "public_key": "present" if s.public_key else "absent",
        "spooled": len(emitter.spooled(root)), "sessions": len(list(sessions.iterdir())) if sessions.is_dir() else 0,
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
    out(f"hub      {info['hub']}   {info['url']}")
    out(f"emitter  token {info['token']}, public key {info['public_key']}, {info['spooled']} batch(es) spooled, "
        f"{info['sessions']} open session(s)")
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
    checks.append(("python", sys.version_info >= (3, 11), sys.version.split()[0]))
    try:
        from importlib import metadata
        ver = metadata.version("agents-office")
        checks.append(("package", True, f"agents-office {ver}"))
    except Exception:  # noqa: BLE001 - running from a source tree
        checks.append(("package", True, "agents_office from a source tree"))
    try:
        from .seal import xwing   # noqa: F401 - needs cryptography with ML-KEM
        checks.append(("crypto", True, "X-Wing available"))
    except Exception as exc:  # noqa: BLE001
        checks.append(("crypto", False, f"cannot seal: {type(exc).__name__}"))
    emit = shutil.which("agents-office-emit")
    checks.append(("hooks", emit is not None, emit or "agents-office-emit is not on PATH, so the hooks send nothing: "
                   "add the uv/pipx bin folder (usually ~/.local/bin) to PATH"))
    old_venv = root / "venv"
    if old_venv.is_dir():
        checks.append(("old venv", True, f"{old_venv} is left from an older plugin and no longer used; you can delete it"))
    cfg = emitter.load_config(root)
    checks.append(("config", cfg is not None, str(root / "config.json") if cfg else "missing: run setup"))
    if cfg is None:
        return checks
    mode = cfg.get("mode")
    try:
        st = (root / "config.json").stat().st_mode & 0o777
        checks.append(("permissions", st == 0o600, f"config.json {oct(st)}"))
    except OSError:
        pass
    s = emitter.settings(root, cfg, os.environ)
    checks.append(("public key", s.public_key is not None, "present" if s.public_key else "missing (start the hub, or setup)"))
    checks.append(("token", bool(s.token), "present" if s.token else
                   ("missing: start the hub" if mode == "local" else "missing: `claude plugin configure agents-office`")))
    if mode == "local":
        try:
            import fastapi  # noqa: F401
            import uvicorn  # noqa: F401
            checks.append(("hub deps", True, "fastapi, uvicorn"))
        except ImportError:
            checks.append(("hub deps", False, f"fastapi/uvicorn missing: uv tool install --force \"agents-office[local] @ {release_wheel_url()}\""))
        body = _status_body(s.port)
        checks.append(("hub", body is not None, f"127.0.0.1:{s.port} {'answers' if body is not None else 'does not answer'}"))
        if body is not None and s.public_key is not None and s.token:
            got = self_test(s)
            checks.append(("ingest", got == "ok", f"sealed self-test: {got}"))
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


def cmd_key_rotate(root: Path, args, out) -> int:
    cfg = emitter.load_config(root)
    if cfg is None or cfg.get("mode") != "local":
        out("key rotation is for a self-hosted office (a cloud-hosted hub rotates its own key)")
        return 1
    from . import cli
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
    st.set_defaults(fn=cmd_setup)
    s2 = sub.add_parser("status")
    s2.add_argument("--json", action="store_true")
    s2.set_defaults(fn=cmd_status)
    sub.add_parser("pause").set_defaults(fn=cmd_pause)
    sub.add_parser("resume").set_defaults(fn=cmd_resume)
    sub.add_parser("doctor").set_defaults(fn=cmd_doctor)
    sub.add_parser("clear").set_defaults(fn=cmd_clear)
    k = sub.add_parser("key").add_subparsers(dest="key_cmd", required=True)
    k.add_parser("rotate").set_defaults(fn=cmd_key_rotate)
    return ap


def main(argv: list[str] | None = None, out: Callable[[str], None] = print, env: dict | None = None) -> int:
    args = parser().parse_args(argv)
    if getattr(args, "fn", None) is None:
        args = parser().parse_args(["open", *([] if argv is None else argv)])
    if args.cmd == "setup":   # user-facing names map onto the stored config values
        args.mode = {"self-hosted": "local", "cloud-hosted": "cloud"}.get(args.mode, args.mode)
    if args.cmd == "setup" and args.port is not None and not 1 <= args.port <= 65535:
        out("--port must be 1-65535")
        return 2
    return args.fn(emitter.home(env), args, out)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
