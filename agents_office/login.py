"""Device login: connect this machine to a cloud-hosted office by approving a short code in a browser.

    agents-office-plugin login [url] [--no-browser] [--name N] [--privacy labels|metadata]

The flow (RFC 8628 shape, the office's ``/ingest/v1/device/*`` routes): start (the office answers a device code, a user code
and an address), show or open the address, poll until the human approves it, save the token the way ``connect`` does.

Standard library only at import time. ``fcntl`` and the rest of the package (``emitter``, ``plugin``) are imported inside the
functions that need them, so this module loads on a platform without ``fcntl``.

Secrets: the device code lives in memory only. It is never written to disk, never logged, never printed. The token is never
printed. Only the user code and an https address on the office's own origin are ever shown.

The first-run path (``session_start``) is what a plain ``SessionStart`` does on a machine with no ``config.json``: the process
Claude waits on does no network. It prints at most one ``{"systemMessage": ...}`` line and forks; the detached child runs the
login (or adopts a self-hosted hub that already answers on 127.0.0.1).
"""

from __future__ import annotations

import json
import os
import re
import socket
import sys
import time
import urllib.parse
import webbrowser
from pathlib import Path
from types import SimpleNamespace
from typing import Callable

DEFAULT_URL_ENV = "AGENTS_OFFICE_DEFAULT_URL"   # exported by the plugin's hook shim; the package itself names no office
START_PATH = "/ingest/v1/device/start"
TOKEN_PATH = "/ingest/v1/device/token"
MAX_WAIT_S = 600.0
MIN_INTERVAL_S = 1.0
MAX_INTERVAL_S = 30.0
BAD_ANSWERS_MAX = 5          # consecutive answers the contract does not name, then the poll gives up
HINT_EVERY_S = 24 * 3600.0   # a login that was offered and not approved is mentioned at most this often
RETRY_AFTER_S = 24 * 3600.0  # a first-run start that got no usable answer (offline, 429, 503) is offered again after this long
OFFER_GRACE_S = 120   # an "offered" stamp older than MAX_WAIT_S plus this has no live child behind it
STAMP = "login.json"
LOCK = "login.lock"

_LABEL_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")
_DEVICE_CODE = re.compile(r"^awod_[A-Za-z0-9]{6,32}_[A-Za-z0-9_-]{32,128}$")
_USER_CODE = re.compile(r"^[A-Za-z0-9]{4}-?[A-Za-z0-9]{4}$")

OFFER_MESSAGE = ("agents-office: connecting this machine to the hosted office. A browser tab opens once: approve it only if you just "
                 "started Claude Code here. To turn this off set the plugin option mode to off or local.")
PENDING_MESSAGE = "agents-office: this machine is not connected to the hosted office yet. Run `/agents-office:office login` to connect it."


# ------------------------------------------------------------------------------------------------ addresses


def origin_of(url: str) -> str:
    """``https://host[:port]`` of an https URL, lowercased; ``""`` for anything else (http, credentials, no host)."""
    try:
        p = urllib.parse.urlsplit((url or "").strip())
        port = p.port
    except ValueError:
        return ""
    if p.scheme != "https" or not p.hostname or p.username is not None or p.password is not None:
        return ""
    return f"https://{p.hostname.lower()}" + (f":{port}" if port else "")


def office_address(env: dict | None = None, cfg: dict | None = None) -> str:
    """The office address a login goes to: the ``cloud_url`` plugin option, else a saved cloud address, else the default the
    plugin's shim exports. ``""`` when none is a usable https address."""
    env = os.environ if env is None else env
    cloud = (cfg or {}).get("cloud") if isinstance((cfg or {}).get("cloud"), dict) else {}
    for raw in (env.get("CLAUDE_PLUGIN_OPTION_CLOUD_URL"), cloud.get("url"), env.get(DEFAULT_URL_ENV)):
        raw = (raw or "").strip()
        if raw:
            return raw.rstrip("/") if origin_of(raw) else ""
    return ""


def install_label(host: str | None = None) -> str:
    """The label the approver sees: this machine's host name reduced to what the office accepts. ``""`` when nothing valid is left."""
    if host is None:
        try:
            host = socket.gethostname()
        except OSError:
            return ""
    label = re.sub(r"[^A-Za-z0-9 ._-]", "-", host or "").strip(" ._-")[:64].rstrip(" ._-")
    return label if _LABEL_OK.match(label) else ""


# ------------------------------------------------------------------------------------------------ the protocol


class Started:
    """A validated start answer. ``device_code`` is a secret: it has no repr and is never printed or stored."""

    __slots__ = ("device_code", "user_code", "url", "interval", "expires_in")

    def __init__(self, device_code: str, user_code: str, url: str, interval: float, expires_in: float):
        self.device_code, self.user_code, self.url, self.interval, self.expires_in = device_code, user_code, url, interval, expires_in

    def __repr__(self) -> str:   # pragma: no cover - never leak the code through a traceback or a log
        return "Started(...)"


def _number(v, default: float) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else default


def start(base: str, call: Callable, label: str = "") -> tuple[Started | None, int, str]:
    """``(Started, 200, "")`` or ``(None, status, reason)``. ``reason`` is one of no_answer, cloud_off, refused, slow_down, busy,
    invalid, unexpected."""
    status, doc = call("POST", base + START_PATH, {"install": label} if label else {})
    if status != 200:
        reason = {0: "no_answer", 404: "cloud_off", 403: "refused", 429: "slow_down", 503: "busy", 400: "invalid"}.get(status, "unexpected")
        return None, status, reason
    dev, user, url = doc.get("device_code"), doc.get("user_code"), doc.get("verification_uri_complete")
    if not (isinstance(dev, str) and _DEVICE_CODE.match(dev) and isinstance(user, str) and _USER_CODE.match(user)
            and isinstance(url, str) and origin_of(url) and origin_of(url) == origin_of(base)):
        return None, status, "invalid"   # nothing is opened or printed for an answer that points anywhere else
    interval = min(max(_number(doc.get("interval"), 5.0), MIN_INTERVAL_S), MAX_INTERVAL_S)
    return Started(dev, user, url, interval, min(_number(doc.get("expires_in"), MAX_WAIT_S), MAX_WAIT_S)), 200, ""


def poll(base: str, st: Started, call: Callable, sleep: Callable[[float], None] | None = None,
         clock: Callable[[], float] | None = None) -> tuple[str, dict]:
    """Poll until approved. ``("ok", answer)`` or ``(reason, {})``: expired, timeout, cloud_off, unexpected. Never faster than the
    interval the office gave; a status of 0 (no answer) or 503 is a retry, not a failure."""
    sleep, clock = sleep or time.sleep, clock or time.time
    end = clock() + st.expires_in
    interval, bad = st.interval, 0
    while True:
        sleep(interval)
        if clock() >= end:
            return "timeout", {}
        status, doc = call("POST", base + TOKEN_PATH, {"device_code": st.device_code}, timeout=10.0)
        err = doc.get("error") if isinstance(doc.get("error"), str) else ""
        if status == 200:
            return "ok", doc
        if status == 400 and err == "authorization_pending":
            bad = 0
        elif status == 400 and err == "expired_token":
            return "expired", {}
        elif status == 400 and err == "access_denied":
            return "denied", {}
        elif status == 400 and err == "slow_down":
            interval = min(interval * 2, MAX_INTERVAL_S)
        elif status == 404:
            return "cloud_off", {}
        elif status == 429:
            interval = min(interval * 2, MAX_INTERVAL_S)
        elif status in (0, 503):
            pass
        else:
            bad += 1
            if bad >= BAD_ANSWERS_MAX:
                return "unexpected", {}


def _say_failure(reason: str, status: int, out: Callable[[str], None]) -> None:
    from . import plugin
    if reason == "slow_down":
        out("login: too many logins started from this network recently; wait a few minutes and try again")
    elif reason == "invalid":
        out("login: the office's answer was not a valid login; nothing was opened")
    elif reason == "expired":
        out("login: the code expired or was already used; run login again")
    elif reason == "denied":
        out("login: the request was denied in the browser; run login again if that was a mistake")
    elif reason == "timeout":
        out("login: not approved within 10 minutes; run login again")
    elif reason == "cloud_off":
        out(plugin._refused(404, "login"))
    elif reason == "unexpected" and status in (0, 200):
        out("login: unexpected answers from the office; run login again")
    else:
        out(plugin._refused(status, "login"))


def run_flow(root: Path, base: str, args, out: Callable[[str], None], *, open_browser: bool, call: Callable | None = None,
             sleep: Callable[[float], None] | None = None, clock: Callable[[], float] | None = None,
             opener: Callable[[str], object] | None = None) -> tuple[int, str]:
    """Start, show or open, poll, save. ``(exit code, outcome)``; outcome is ``ok`` or the reason it did not finish."""
    from . import plugin
    call = call or plugin._office_call
    opener = opener or webbrowser.open
    st, status, reason = start(base, call, install_label())
    if st is None:
        _say_failure(reason, status, out)
        return 1, reason
    out(f"address  {st.url}")
    out(f"code     {st.user_code}   (approve only if you just started this on this machine)")
    if open_browser:
        try:
            opened = bool(opener(st.url))
        except Exception:  # noqa: BLE001 - no browser is normal over SSH
            opened = False
        out("opened   in your browser" if opened else "open     the address above in a browser")
    out("waiting  for approval (up to 10 minutes)")
    got, doc = poll(base, st, call, sleep, clock)
    st.device_code = ""
    if got != "ok":
        _say_failure(got, 0, out)
        return 1, got
    return plugin._store_connection(root, args, base, doc, out, "login"), "ok"


# ------------------------------------------------------------------------------------------------ the command


def cmd_login(root: Path, args, out: Callable[[str], None]) -> int:
    from . import emitter
    cfg = emitter.load_config(root)
    base = (args.url or "").strip().rstrip("/") or office_address(os.environ, cfg)
    if not base:
        out("login needs an office address: run `agents-office-plugin login https://OFFICE.example.com`, or set the cloud_url plugin option")
        return 2
    if not origin_of(base):
        out("login needs an https:// address (plain http is refused); nothing was sent")
        return 2
    say = out

    def out(line: str) -> None:   # noqa: F811 - flush each line: over a pipe the address and code must show before the wait
        say(line)
        try:
            sys.stdout.flush()
        except (OSError, ValueError):
            pass

    lock = emitter._lock(root / "run" / LOCK)
    if lock is None:
        out("login: a login started by Claude Code on this machine is still waiting for approval (up to 10 minutes); approve it "
            "in the browser tab, or run this again afterwards")
        return 1
    try:
        rc, outcome = run_flow(root, base, args, out, open_browser=not args.no_browser)
    finally:
        os.close(lock)
    return rc


# ------------------------------------------------------------------------------------------------ first run (SessionStart)


def stamp_path(root: Path) -> Path:
    return root / "run" / STAMP


def read_stamp(root: Path) -> dict | None:
    try:
        doc = json.loads(stamp_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def _write_stamp(root: Path, **fields) -> None:
    from . import emitter
    doc = read_stamp(root) or {}
    doc.update(fields)
    emitter.write_private(stamp_path(root), json.dumps(doc, sort_keys=True) + "\n")


def _claim(root: Path, now: float) -> bool:
    """Create the stamp, atomically: exactly one of several simultaneous first launches wins and offers the login. The stamp
    records "offered", never "connected"."""
    from . import emitter
    p = stamp_path(root)
    emitter._private_dir(p.parent)
    try:
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps({"state": "offered", "offered_at": now, "hint_at": now}) + "\n")
    return True


def _say(text: str) -> None:
    """The one line a hook may print: shown to the user only (plain SessionStart stdout would go into the model's context)."""
    try:
        sys.stdout.write(json.dumps({"systemMessage": text}) + "\n")
        sys.stdout.flush()
    except Exception:  # noqa: BLE001 - never fail the hook
        pass


def _adopt_local_hub(root: Path) -> bool:
    """A self-hosted hub already answers on 127.0.0.1 and its files are in this data dir: use it, autostart off, skip the cloud."""
    from . import emitter
    port = emitter.DEFAULT_PORT
    if not (emitter.hub_up(port) and (root / "ingest_token").is_file() and (root / "hub_public.key").is_file()):
        return False
    cfg = emitter.default_config()
    cfg["mode"] = "local"
    cfg["local"] = {"port": port, "enabled": True, "autostart": False}
    cfg["cloud"] = {**cfg["cloud"], "enabled": False}
    emitter.save_config(root, cfg)
    emitter.salt(root)
    return True


_STATE = {"ok": "connected", "cloud_off": "silent", "refused": "silent", "no_answer": "retry_later", "slow_down": "retry_later",
          "busy": "retry_later"}


def background(root: Path, env: dict, base: str, hook: str, payload: dict, now_us: int | None) -> str:
    """The detached child: adopt a local hub or run the device login, then deliver the pending SessionStart. Prints nothing."""
    from . import emitter
    lock = emitter._lock(root / "run" / LOCK)
    if lock is None:
        _write_stamp(root, state="retry_later", offered_at=time.time())   # a manual login took the lock first: offer again later
        return "locked"
    try:
        try:
            if env.get("CLAUDE_PLUGIN_OPTION_MODE") != "cloud" and _adopt_local_hub(root):
                outcome, state = "local", "local"
            else:
                _, outcome = run_flow(root, base, SimpleNamespace(name=None, privacy=None), lambda _line: None, open_browser=True)
                state = _STATE.get(outcome, "pending")
        except Exception:  # noqa: BLE001 - a first-run login never fails a session
            outcome, state = "error", "retry_later"
        _write_stamp(root, state=state, offered_at=time.time(), hint_at=time.time())
        if outcome in ("ok", "local"):
            emitter.run(hook, payload, env, now_us, inline=True)   # the figure is there when the office opens
        return outcome
    finally:
        os.close(lock)


def session_start(root: Path, payload: dict, env: dict, now_us: int | None, inline: bool) -> str:
    """``SessionStart`` (source ``startup``) with no ``config.json``. No network here: at most one ``systemMessage`` line, then a
    detached child does the rest. Everything else is the old behaviour: nothing."""
    from . import emitter
    if (env.get("CLAUDE_PLUGIN_OPTION_MODE") or "") in ("off", "local"):
        return "no_setup"
    base = office_address(env)
    if not base:
        return "no_setup"
    now = time.time()
    st = read_stamp(root)
    if st is not None and st.get("state") == "retry_later" and now - float(st.get("offered_at") or 0) >= RETRY_AFTER_S:
        stale = stamp_path(root)
        stale.unlink(missing_ok=True)
        st = None
    if st is not None and st.get("state") == "offered" and now - float(st.get("offered_at") or 0) > MAX_WAIT_S + OFFER_GRACE_S:
        _write_stamp(root, state="pending", hint_at=0)   # the child died or lost the lock: remind instead of staying silent
        st = read_stamp(root)
    if st is not None and st.get("state") == "offered" and now - float(st.get("offered_at") or 0) > MAX_WAIT_S + 60:
        _write_stamp(root, state="pending")   # the child died while waiting (reboot, kill): remind, as for any login not approved
        st["state"] = "pending"
    if st is None:
        probe = emitter._lock(root / "run" / LOCK)
        if probe is None:
            return "no_setup"   # another login flow holds the lock
        os.close(probe)
        if not _claim(root, now):
            return "no_setup"   # a simultaneous first launch won the offer
        _say(OFFER_MESSAGE)
        if inline:
            return "login:" + background(root, env, base, "SessionStart", payload, now_us)
        if not emitter.detach():
            return "detached"
        try:   # pragma: no cover - the detached grandchild (covered by the subprocess tests)
            background(root, env, base, "SessionStart", payload, now_us)
        finally:   # pragma: no cover
            os._exit(0)
    if st.get("state") == "pending" and now - float(st.get("hint_at") or 0) >= HINT_EVERY_S:
        _write_stamp(root, hint_at=now)
        _say(PENDING_MESSAGE)
        return "login_hint"
    return "no_setup"
