"""``agents-office hub``: look after the local hub from a terminal.

    agents-office hub serve               run the local office on 127.0.0.1
    agents-office hub status [--json]     is it running, which keys it holds, where its data lives
    agents-office hub key rotate          retire the sealing key (kept 24 h) and mint a new one
    agents-office hub clear --yes         delete the keys and the ingest token (a fresh install; restart a running hub)

Nothing here prints the ingest token or a seed. ``status`` only says whether they exist.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Callable

from . import local


def _iso(ts: float | None) -> str:
    return "" if ts is None else datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def _probe(cfg: local.LocalConfig, timeout: float = 1.5) -> dict:
    """Ask a running hub for its status over loopback, with the Host header it expects."""
    req = urllib.request.Request(f"http://{local.HOST}:{cfg.port}/api/status", headers={"Host": f"{local.HOST}:{cfg.port}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = json.loads(r.read())
        return {"running": True, "upstream": (body.get("hub") or {}).get("upstream", ""), "subscribers": body.get("subscribers", 0)}
    except (urllib.error.URLError, OSError, ValueError):
        return {"running": False}


def cmd_status(cfg: local.LocalConfig, args, out: Callable[[str], None]) -> int:
    keys = local.key_store(cfg).keys() if (cfg.data_dir / local.KEYS_DIR / "meta.json").is_file() else []
    info = {
        "data_dir": str(cfg.data_dir), "address": f"http://{local.HOST}:{cfg.port}", "name": cfg.name, "dj": cfg.dj,
        "ingest_token": "present" if local.ingest_token(cfg, create=False) else "absent",
        "keys": [{"key_id": k.key_id, "created": _iso(k.created), "retired": _iso(k.retired_at), "stored_in": k.where} for k in keys],
        **_probe(cfg),
    }
    if args.json:
        out(json.dumps(info, indent=2))
    else:
        out(f"hub     {'running' if info['running'] else 'not running'}  {info['address']}")
        out(f"name    {info['name']}   dj {'on' if cfg.dj else 'off'}")
        out(f"data    {info['data_dir']}")
        out(f"token   {info['ingest_token']}")
        for k in info["keys"]:
            out(f"key     {k['key_id'][:16]}  created {k['created']}  {'retired ' + k['retired'] if k['retired'] else 'current'}  ({k['stored_in']})")
        if not info["keys"]:
            out("key     none yet (created on first start or `hub key rotate`)")
    return 0


def cmd_rotate(cfg: local.LocalConfig, args, out) -> int:
    store = local.key_store(cfg)
    info = store.rotate()
    path = cfg.data_dir / local.PUBLIC_KEY_FILE
    store.export_public(path)
    out(f"new key {info.key_id[:16]} ({info.where}); the previous one opens batches for 24 h")
    out(f"public key written to {path}")
    return 0


def cmd_clear(cfg: local.LocalConfig, args, out) -> int:
    if not args.yes:
        out("this deletes the sealing keys and the ingest token under " + str(cfg.data_dir) + "; run again with --yes")
        return 2
    gone = []
    for rel in (local.KEYS_DIR,):
        p = cfg.data_dir / rel
        if p.is_dir():
            ks = local.key_store(cfg)
            for e in ks._load():   # a keychain entry is removed with its file
                ks._drop_seed(e)
            shutil.rmtree(p)
            gone.append(rel)
    for rel in (local.INGEST_TOKEN_FILE, local.PUBLIC_KEY_FILE):
        p = cfg.data_dir / rel
        if p.is_file():
            p.unlink()
            gone.append(rel)
    out("cleared: " + (", ".join(gone) if gone else "nothing to clear") + ". Restart a running hub.")
    return 0


def prepare(cfg: local.LocalConfig) -> None:
    """Everything an emitter needs before the first event: the key, its public half where the emitter reads it, the token."""
    store = local.key_store(cfg)
    store.ensure()
    store.export_public(cfg.data_dir / local.PUBLIC_KEY_FILE)
    local.ingest_token(cfg)


def cmd_serve(cfg: local.LocalConfig, args, out) -> int:  # pragma: no cover - blocks
    prepare(cfg)
    out(f"serving {cfg.name} on http://{local.HOST}:{cfg.port}")
    local.serve(cfg)
    return 0


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="agents-office")
    sub = ap.add_subparsers(dest="group", required=True)
    hub = sub.add_parser("hub", help="the local hub")
    hub.add_argument("--data-dir", help="default: $AGENTS_OFFICE_HOME or ~/.agents-office")
    hub.add_argument("--port", type=int)
    hub.add_argument("--name", help="office name (default: AW's Office)")
    hub.add_argument("--dj", action="store_true", default=None, help="turn the rooftop DJ on (off by default)")
    h = hub.add_subparsers(dest="cmd", required=True)
    h.add_parser("serve").set_defaults(fn=cmd_serve)
    st = h.add_parser("status")
    st.add_argument("--json", action="store_true")
    st.set_defaults(fn=cmd_status)
    key = h.add_parser("key").add_subparsers(dest="key_cmd", required=True)
    key.add_parser("rotate").set_defaults(fn=cmd_rotate)
    cl = h.add_parser("clear")
    cl.add_argument("--yes", action="store_true")
    cl.set_defaults(fn=cmd_clear)
    return ap


def main(argv: list[str] | None = None, out: Callable[[str], None] = print, env=None) -> int:
    args = parser().parse_args(argv)
    try:
        cfg = local.config_from_env(env if env is not None else os.environ, data_dir=args.data_dir, port=args.port, name=args.name,
                                    dj=True if args.dj else None)
    except ValueError as exc:
        print(f"agents-office: {exc}", file=sys.stderr)
        return 2
    return args.fn(cfg, args, out)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
