"""The hook emitter of the Claude plugin: one hook payload in, at most one privacy-minimal event out, sealed, delivered or spooled.

    python -m agents_office.emitter <HookEvent>      # the hook payload (JSON) on stdin; always exits 0, prints nothing

Each Claude Code hook runs this once. The payload is read, reduced to the ``push.normalize`` schema and sealed to the hub's public
key (``seal.Sealer``). Delivery is one ``POST /ingest/v1/events``; when it fails the same sealed bytes go to the write-only spool
(``seal.Spool``) and a detached drainer re-posts them, oldest first, once the hub answers again. The emitter holds no private key, so
it can write the spool but never read what it wrote.

Privacy (default deny). Of the payload only these are read: ``session_id`` (hashed with this install's salt, never sent raw),
``cwd`` (its basename at privacy ``labels``, a salted hash at ``metadata``; the full path is never sent), ``tool_name`` (MCP tool names
collapse to ``mcp`` at ``metadata``), ``tool_use_id`` and ``agent_id`` (salted hashes), ``agent_type`` and ``notification_type``. A
prompt, tool input or output, an error, assistant text, the transcript path, a notification's text and a raw session id are never
put in an event, at any privacy level. ``transcript_path`` is used locally only, by the transcript watcher (``transcript.py``), to see
an Esc or "No" on a prompt (neither fires a hook); the path never leaves this machine.

Hooks and how they return:

- hot hooks (prompt, tools, permission, notification, subagent start) are registered async: Claude never waits on them;
- terminal hooks (``Stop``, ``StopFailure``, ``SubagentStop``, ``SessionEnd``) and ``SessionStart`` are sync with a short timeout.
  The process reads the payload, builds the event, then starts a detached child of the same interpreter (``--job``; the built
  events go to it on stdin) that seals and delivers it, and returns at once: an async hook is killed when Claude exits, a detached child is not.

Order: an event's ``seq`` is the wall clock in microseconds taken as this module is imported (before anything else), so the hub
sorts a session's events in the order Claude fired the hooks, across the separate processes.

Files, all under ``$AGENTS_OFFICE_HOME`` (default ``~/.agents-office``, dir 0700, files 0600): ``config.json`` (no secrets),
``salt``, ``ingest_token``, ``cloud_token`` (optional, 0600) and ``hub_public.key`` (written by the local hub), ``spool/<target>/``
(sealed batches of the local and cloud targets), ``run/`` (``status.json``: per target ok/down/unauthorized, no secrets; locks, the
hub log, and per session the open tool uses the watcher needs; removed at the end of the turn or session).

Pure standard library plus ``agents_office.seal`` (imported only in the process that seals, and it needs the optional ``cryptography``
library): no hub, no FastAPI. The plugin ships this module as its own copy (``plugins/agents-office/lib``), so it must run on Python 3.9.
"""

from __future__ import annotations

import time

T0_US = time.time_ns() // 1000   # first: the order of the hooks is the order of the processes that run them

import base64  # noqa: E402
import hashlib  # noqa: E402
import importlib  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import secrets  # noqa: E402
import shutil  # noqa: E402
import socket  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import urllib.error  # noqa: E402
import urllib.request  # noqa: E402
import uuid  # noqa: E402
from dataclasses import dataclass, field  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any, Callable  # noqa: E402

CONFIG_VERSION = 1
DEFAULT_NAME = "AW's Office"
DEFAULT_PORT = 9440
INGEST_PATH = "/ingest/v1/events"
SCHEMA_VERSION = 1
MODES = ("local", "cloud", "off")
PRIVACY = ("labels", "metadata")
POST_TIMEOUT_S = 2.0
DRAIN_DEADLINE_S = 20.0           # a drainer gives up after this long without the hub answering (the next hook starts another)
HUB_SPAWN_EVERY_S = 10.0          # at most one hub start attempt per this many seconds
WATCH_POLL_S = 0.5
WATCH_MAX_S = 3600.0              # a transcript watcher never outlives this
SESSION_STALE_S = 24 * 3600.0     # a session's local state with no hook for this long is pruned (its CLI died without SessionEnd)
WATCH_GRACE_S = 1.0               # an errored result is a refusal only if no PostToolUse(Failure) removed the tool use meanwhile
MAX_STDIN = 4 * 1024 * 1024       # a larger payload (huge tool output) is cut: only its first keys are needed, never its content
TERMINAL = frozenset({"Stop", "StopFailure", "SubagentStop", "SessionEnd", "SessionStart"})

# Hook event -> push kind (push.KINDS). Any other hook name emits nothing.
KIND_OF = {
    "SessionStart": "session_start",
    "UserPromptSubmit": "prompt",
    "PreToolUse": "tool_start",
    "PostToolUse": "tool_end",
    "PostToolUseFailure": "tool_fail",
    "PermissionRequest": "permission",
    "Notification": "notification",
    "SubagentStart": "subagent_start",
    "SubagentStop": "subagent_stop",
    "Stop": "stop",
    "StopFailure": "stop_fail",
    "SessionEnd": "session_end",
}
NOTE_TYPES = frozenset({"permission_prompt", "elicitation_dialog", "idle_prompt"})
_TOOL_RE = re.compile(r"[^A-Za-z0-9_.:-]")
_LABEL_RE = re.compile(r"[^\w .,()&/+-]", re.UNICODE)
_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


# ------------------------------------------------------------------------------------------------ config and files


def home(env: dict | None = None) -> Path:
    env = os.environ if env is None else env
    return Path(env.get("AGENTS_OFFICE_HOME") or (Path.home() / ".agents-office"))


def _windows() -> bool:
    return os.name == "nt"


def _private_dir(p: Path) -> Path:
    """Make ``p`` (0700 on POSIX). On Windows the mode bits mean nothing: when this call is the one that creates the data dir, the
    dir gets a user-only ACL, once (its files and sub-folders inherit it). A folder made later inside it, or a data dir that
    already exists, is left alone: nothing slow runs on a hook that finds the data dir there."""
    top = None
    q = p
    while not q.exists() and q != q.parent:
        top, q = q, q.parent
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    if top is not None and _windows() and (top == _root_of_env() or top in _root_of_env().parents):   # the data dir itself, once
        _user_only_acl(top)
    return p


def _user_only_acl(d: Path) -> None:
    """Windows: remove the inherited permissions of ``d`` and grant the current user alone full control, inherited by what it
    holds. Best effort and run once, when the directory is first created (never on a hook that finds it there)."""
    user = os.environ.get("USERNAME", "")
    if not user:
        return
    try:
        subprocess.run(["icacls", str(d), "/inheritance:r", "/grant:r", f"{user}:(OI)(CI)F"], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        pass


def replace_file(src: Path, dst: Path, tries: int = 8) -> None:
    """``os.replace`` that waits a moment when the target is open elsewhere (Windows raises PermissionError then; POSIX never does)."""
    for i in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.02 * (i + 1))


def write_private(path: Path, data: bytes | str) -> None:
    """Atomically write a 0600 file."""
    _private_dir(path.parent)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data.encode() if isinstance(data, str) else data)
    replace_file(tmp, path)


def default_config() -> dict:
    return {
        "version": CONFIG_VERSION, "mode": "local", "install_id": str(uuid.uuid4()),
        "office": {"name": DEFAULT_NAME},
        "local": {"port": DEFAULT_PORT},
        "cloud": {"url": "", "hub_key": ""},
        "privacy": {"level": "labels", "aliases": {}, "exclude_projects": []},
        "dj": {"enabled": False},
        "approvals": {"enabled": False},
        "spool": {"max_mb": 10, "max_age_h": 24},
        "paused": False,
    }


def load_config(root: Path) -> dict | None:
    """The config, or ``None`` when setup never ran (the hooks then stay silent) or it is unreadable."""
    try:
        doc = json.loads((root / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def save_config(root: Path, cfg: dict) -> None:
    write_private(root / "config.json", json.dumps(cfg, indent=2, sort_keys=True) + "\n")


def salt(root: Path) -> bytes:
    """This install's pseudonymisation salt: 32 random bytes in a 0600 file, made on first use. Not a content secret."""
    p = root / "salt"
    try:
        raw = p.read_bytes()
        if len(raw) >= 16:
            return raw
    except OSError:
        pass
    raw = secrets.token_bytes(32)
    write_private(p, raw)
    return raw


@dataclass
class Settings:
    """What one hook run needs, resolved from the config and the plugin's userConfig (``CLAUDE_PLUGIN_OPTION_*``)."""

    root: Path
    mode: str
    privacy: str
    paused: bool
    url: str
    token: str
    public_key: bytes | None
    port: int
    aliases: dict = field(default_factory=dict)
    exclude: frozenset = frozenset()
    max_bytes: int = 10 * 1024 * 1024
    max_age_s: float = 24 * 3600.0
    target: str = ""            # "local" or "cloud": the spool folder and the status entry of this destination
    autostart: bool = False     # local only: start the hub when nothing listens (off: the hub is used only when it is already up)
    plain: bool = False         # cloud only: the hub advertised that it accepts unsealed JSON (``cloud.plain``; absent means false)


def settings(root: Path, cfg: dict, env: dict | None = None) -> Settings:
    env = os.environ if env is None else env
    mode = env.get("CLAUDE_PLUGIN_OPTION_MODE") or cfg.get("mode") or "local"
    mode = mode if mode in MODES else "off"
    priv = cfg.get("privacy") if isinstance(cfg.get("privacy"), dict) else {}
    level = env.get("CLAUDE_PLUGIN_OPTION_PRIVACY") or priv.get("level") or "labels"
    level = level if level in PRIVACY else "metadata"   # an unknown level is the stricter one
    local = cfg.get("local") if isinstance(cfg.get("local"), dict) else {}
    port = local.get("port") if isinstance(local.get("port"), int) and 1 <= local.get("port") <= 65535 else DEFAULT_PORT
    spool = cfg.get("spool") if isinstance(cfg.get("spool"), dict) else {}
    pk = None
    plain = False
    if mode == "local":
        url, token = f"http://127.0.0.1:{port}{INGEST_PATH}", _read_text(root / "ingest_token")
        try:
            pk = (root / "hub_public.key").read_bytes() or None
        except OSError:
            pk = None
    else:
        cloud = cfg.get("cloud") if isinstance(cfg.get("cloud"), dict) else {}
        base = str(cloud.get("url") or "").rstrip("/")
        url = base + INGEST_PATH if base.startswith("https://") else ""   # https only: a token never crosses plain http
        plain = cloud.get("plain") is True
        token = cloud_token(root, env)
        try:
            pk = base64.b64decode(cloud.get("hub_key") or "", validate=True) or None
        except (ValueError, TypeError):
            pk = None
    aliases = priv.get("aliases") if isinstance(priv.get("aliases"), dict) else {}
    exclude = priv.get("exclude_projects") if isinstance(priv.get("exclude_projects"), list) else []
    return Settings(root=root, mode=mode, privacy=level, paused=cfg.get("paused") is True, url=url, token=token, public_key=pk,
                    port=port, plain=plain, target=mode if mode in ("local", "cloud") else "", autostart=_autostart(cfg, mode), aliases={str(k): str(v) for k, v in aliases.items()},
                    exclude=frozenset(str(x) for x in exclude),
                    max_bytes=int(spool.get("max_mb", 10) or 10) * 1024 * 1024,
                    max_age_s=float(spool.get("max_age_h", 24) or 24) * 3600.0)


def _autostart(cfg: dict, mode: str) -> bool:
    local = cfg.get("local") if isinstance(cfg.get("local"), dict) else {}
    return local["autostart"] if isinstance(local.get("autostart"), bool) else mode == "local"


def cloud_token(root: Path, env: dict | None = None) -> str:
    """The cloud ingest token: the plugin option (hook processes only), else the 0600 file ``cloud_token`` in the data dir. A file
    readable by group or others is ignored. Standard library only: no keyring on the hook path."""
    env = os.environ if env is None else env
    tok = env.get("CLAUDE_PLUGIN_OPTION_CLOUD_TOKEN", "").strip()
    if tok:
        return tok
    p = root / "cloud_token"
    try:
        st = p.stat()
        if not _windows() and st.st_mode & 0o077:   # mode bits mean nothing on Windows: the data dir's ACL guards the file
            return ""
    except OSError:
        return ""
    return _read_text(p)


def targets(root: Path, cfg: dict, env: dict | None = None) -> list[Settings]:
    """Every destination this install sends to, each with its own privacy level. The legacy ``mode`` decides a target that has no
    ``enabled`` flag: an untouched v0.2.2 config gives exactly the one target it always had. ``mode`` off gives none."""
    env = os.environ if env is None else env
    base = settings(root, cfg, env)
    if base.mode == "off":
        return []
    priv = cfg.get("privacy") if isinstance(cfg.get("privacy"), dict) else {}
    out: list[Settings] = []
    for name in ("local", "cloud"):
        sec = cfg.get(name) if isinstance(cfg.get(name), dict) else {}
        on = sec["enabled"] if isinstance(sec.get("enabled"), bool) else base.mode == name
        if not on:
            continue
        if name == base.mode:
            s = base
            if not env.get("CLAUDE_PLUGIN_OPTION_PRIVACY") and sec.get("privacy") in PRIVACY:
                s.privacy = sec["privacy"]   # its own level beats the legacy global one (the plugin option still overrides)
        else:
            m = {**cfg, "mode": name}
            e = {k: v for k, v in env.items() if k not in ("CLAUDE_PLUGIN_OPTION_MODE", "CLAUDE_PLUGIN_OPTION_PRIVACY")}
            s = settings(root, m, e)
            level = sec.get("privacy") or ("metadata" if name == "cloud" else "labels")
            s.privacy = level if level in PRIVACY else "metadata"
            s.autostart = _autostart(cfg, base.mode)
        s.target = name
        out.append(s)
    return out


def _read_text(p: Path) -> str:
    try:
        return p.read_text().strip()
    except OSError:
        return ""


# ------------------------------------------------------------------------------------------------ the event


def _hash(key: bytes, kind: str, value: str, n: int = 24) -> str:
    return hashlib.sha256(key + b"\0" + kind.encode() + b"\0" + value.encode("utf-8", "replace")).hexdigest()[:n]


def _str(payload: dict, key: str) -> str:
    v = payload.get(key)
    return v if isinstance(v, str) else ""


def project_label(cwd: str, s: Settings, key: bytes) -> str | None:
    """The project's display label (``None``: the project is excluded). Never the full path."""
    base = re.split(r"[\\/]+", cwd.rstrip("/\\"))[-1] if cwd else ""   # either separator, on any OS (C:\\Users\\x\\proj, \\\\host\\share\\proj)
    if base in s.exclude:
        return None
    if base in s.aliases:
        base = s.aliases[base]
    if s.privacy == "metadata" or not base:
        return "project-" + _hash(key, "project", cwd or "-", 6)
    return re.sub(r"\s+", " ", _LABEL_RE.sub("", base)).strip()[:48] or "project-" + _hash(key, "project", cwd, 6)


def tool_label(name: str, s: Settings) -> str:
    name = _TOOL_RE.sub("", name)[:200]
    if s.privacy == "metadata" and name.startswith("mcp__"):
        return "mcp"
    return name


def build_event(hook: str, payload: dict, s: Settings, key: bytes, seq: int, ts_ms: int) -> dict | None:
    """The one event a hook sends, or ``None``. Default deny: a fresh dict naming each sent field."""
    kind = KIND_OF.get(hook)
    sid = _str(payload, "session_id")
    if kind is None or not sid:
        return None
    label = project_label(_str(payload, "cwd"), s, key)
    if label is None:
        return None
    ev: dict[str, Any] = {"kind": kind, "session": _hash(key, "session", sid, 32), "seq": seq, "ts": ts_ms,
                          "agent": re.sub(r"[^A-Za-z0-9_.-]", "-", label)[:64], "name": label}
    if kind in ("tool_start", "tool_end", "tool_fail", "permission"):
        tool = tool_label(_str(payload, "tool_name"), s)
        if tool:
            ev["tool"] = tool
    tu = _str(payload, "tool_use_id")
    if tu and kind in ("tool_start", "tool_end", "tool_fail"):
        ev["tool_use"] = _hash(key, "tool_use", tu)
    sub = _str(payload, "agent_id")
    if sub:
        ev["subagent"] = _hash(key, "subagent", sub)
    if kind in ("subagent_start", "subagent_stop"):
        at = _str(payload, "agent_type")
        if kind == "subagent_stop" and not at and not sub:
            return None   # the ghost SubagentStop Claude sends after every Stop
        if at:
            ev["agent_type"] = "subagent" if s.privacy == "metadata" else re.sub(r"[^A-Za-z0-9_.:-]", "", at)[:64]
    if kind == "notification":
        nt = _str(payload, "notification_type")
        if nt not in NOTE_TYPES:
            return None
        ev["notification_type"] = nt
    return ev


def batch(events: list[dict]) -> bytes:
    return json.dumps({"v": SCHEMA_VERSION, "events": events}, separators=(",", ":")).encode()


# ------------------------------------------------------------------------------------------------ delivery


def post(s: Settings, body: bytes, timeout: float = POST_TIMEOUT_S, content_type: str = "application/octet-stream") -> str:
    """POST one sealed batch. ``"ok"``, ``"unauthorized"`` (401/403: the token is refused), ``"drop"`` (refused for good: bad key
    or batch) or ``"retry"`` (no answer, 429, 5xx)."""
    if not s.url or not s.token:
        return "retry"
    req = urllib.request.Request(s.url, data=body, method="POST", headers={
        "Authorization": f"Bearer {s.token}", "Content-Type": content_type, "User-Agent": "agents-office-emitter"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            r.read(4096)
            return "ok" if 200 <= r.status < 300 else "retry"
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return "unauthorized"
        return "retry" if exc.code in (404, 408, 421, 429) or exc.code >= 500 else "drop"
    except (urllib.error.URLError, OSError, ValueError):
        return "retry"


def sealing_available() -> bool:
    """True when ``agents_office.seal`` imports, which needs the ``cryptography`` library with ML-KEM. Anything else is "no library"."""
    try:
        importlib.import_module(f"{__package__}.seal")
    except Exception:  # noqa: BLE001 - a missing library, an old one without ML-KEM, a broken install: all the same answer
        return False
    return True


def seal_batch(s: Settings, events: list[dict]) -> bytes | None:
    if s.public_key is None:
        return None
    from .seal import Sealer   # imported here only: the parent of a detached send never loads the crypto
    return Sealer(s.public_key).seal(batch(events))


def spool_dir(root: Path, target: str = "") -> Path:
    return root / "spool" / target if target else root / "spool"


def migrate_spool(root: Path, target: str) -> int:
    """Move the flat spool files of an older version into ``spool/<target>/`` (once: afterwards nothing is flat). Returns how many."""
    flat = sorted(spool_dir(root).glob("*.aos")) if spool_dir(root).is_dir() else []
    if not flat or target not in ("local", "cloud"):
        return 0
    dest = spool_dir(root, target)
    _private_dir(dest)
    n = 0
    for f in flat:
        try:
            replace_file(f, dest / f.name)
            n += 1
        except OSError:
            pass
    return n


def spool_write(s: Settings, blob: bytes) -> None:
    from .seal import Spool
    sp = Spool(spool_dir(s.root, s.target))
    sp.write(blob)
    files = sp.files()
    total = sum(_size(f) for f in files)
    for f in files:   # over the cap: the oldest go first
        if total <= s.max_bytes:
            break
        total -= _size(f)
        f.unlink(missing_ok=True)


def _size(p: Path) -> int:
    try:
        return p.stat().st_size
    except OSError:
        return 0


def spooled(root: Path, target: str | None = None) -> list[Path]:
    """The spooled batches of ``target``, or of every target (and any flat file of an older version) when ``None``."""
    if target:
        d = spool_dir(root, target)
        return sorted(d.glob("*.aos")) if d.is_dir() else []
    d = spool_dir(root)
    return sorted(d.glob("*.aos")) + sorted(d.glob("*/*.aos")) if d.is_dir() else []


def deliver(s: Settings, events: list[dict], *, ensure: Callable[[Settings], None] | None = None) -> str:
    """Seal and post ``events``; spool them when the hub does not answer. Returns what happened: ok, spooled, dropped, no_key,
    unauthorized (the token is refused: recorded in ``run/status.json``, not spooled) or down (a local hub that is not running
    and is not auto-started: nothing is sealed, spooled or spawned)."""
    if s.target == "local" and not s.autostart and not hub_up(s.port):
        _record(s, "down")
        return "down"
    if s.target == "cloud" and _cloud_paused(s):
        return "unauthorized"   # refused a moment ago: not asked again before the retry interval is over
    if not sealing_available():
        return _deliver_unsealed(s, events)
    blob = seal_batch(s, events)
    if blob is None:
        return "no_key"
    got = post(s, blob)
    if got == "ok":
        _record(s, "ok")
        if spooled(s.root, s.target):
            spawn_drain(s)
        return "ok"
    if got == "unauthorized":
        _record(s, "unauthorized")
        return "unauthorized"
    if got == "drop":
        return "dropped"
    _record(s, "down")
    spool_write(s, blob)
    if s.target == "local" and s.autostart and ensure is not None:
        ensure(s)
    spawn_drain(s)
    return "spooled"


def _deliver_unsealed(s: Settings, events: list[dict]) -> str:
    """No sealing library. Self-hosted: nothing is sent (``seal_required``: a local hub cannot run without the library). Cloud: only
    when the hub advertised ``plain`` (saved as ``cloud.plain``): one JSON batch over https, never spooled (a spool holds
    ciphertext only), and a failed send is dropped. Otherwise nothing is sent (``seal_required``); the hub is never probed by posting.
    The events were built at privacy ``metadata`` (``run`` forces it before ``build_event``)."""
    if s.target != "cloud" or not s.plain or not s.url or not s.token:
        _record(s, "seal_required")
        return "seal_required"
    if _cloud_paused(s):
        return "unauthorized"
    got = post(s, batch(events), content_type="application/json")
    if got == "ok":
        _record(s, "unsealed")
        return "unsealed"
    if got == "unauthorized":
        _record(s, "unauthorized")
        return "unauthorized"
    if got == "retry":
        _record(s, "down")
    return "dropped"


def drain(s: Settings, deadline_s: float = DRAIN_DEADLINE_S, clock: Callable[[], float] = time.time,
          sleep: Callable[[float], None] = time.sleep) -> dict:
    """Re-post every spooled batch, oldest first, until the spool is empty or the hub stays silent past the deadline. One drainer at
    a time (a lock file): a second one returns at once."""
    counts = {"sent": 0, "dropped": 0, "expired": 0, "left": 0}
    lock = _lock(s.root / "run" / (f"drain-{s.target}.lock" if s.target else "drain.lock"))
    if lock is None:
        return {**counts, "busy": True}
    try:
        end = clock() + deadline_s
        backoff = 0.25
        while True:
            files = spooled(s.root, s.target)
            if not files:
                break
            f = files[0]
            try:
                age = clock() - f.stat().st_mtime
                blob = f.read_bytes()
            except OSError:
                continue
            if age > s.max_age_s:
                f.unlink(missing_ok=True)
                counts["expired"] += 1
                continue
            if s.target == "cloud" and _cloud_paused(s):
                break
            got = post(s, blob)
            if got == "unauthorized":
                _record(s, "unauthorized")
                break   # every batch would be refused: they stay until the token is fixed (or they expire)
            if got in ("ok", "drop"):
                f.unlink(missing_ok=True)
                counts["sent" if got == "ok" else "dropped"] += 1
                backoff = 0.25
                continue
            if clock() >= end:
                break
            sleep(backoff)
            backoff = min(backoff * 2, 2.0)
        counts["left"] = len(spooled(s.root, s.target))
        return counts
    finally:
        os.close(lock)


def _flock(fd: int, wait_s: float | None = 0.0) -> bool:
    """Take an exclusive lock on ``fd``: ``wait_s`` 0 does not wait, ``None`` waits (POSIX: for good; Windows: up to 5 s). True when held.
    POSIX ``fcntl.flock``; Windows ``msvcrt.locking`` on the first byte. Both go with the descriptor: closing it releases the lock."""
    if _windows():
        import msvcrt
        end = time.monotonic() + (5.0 if wait_s is None else wait_s)
        while True:
            try:
                os.lseek(fd, 0, 0)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return True
            except OSError:
                if time.monotonic() >= end:
                    return False
                time.sleep(0.02)
    import fcntl
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | (fcntl.LOCK_NB if wait_s is not None else 0))
        return True
    except OSError:
        return False


def _lock(path: Path) -> int | None:
    _private_dir(path.parent)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
    if not _flock(fd):
        os.close(fd)
        return None
    return fd


# ------------------------------------------------------------------------------------------------ status

STATUS_FILE = "status.json"
CLOUD_RETRY_S = 300.0        # a cloud target whose token was refused is asked again at most this often
HINT_EVERY_S = 24 * 3600.0   # the one-line hint about a refused token is shown at most this often


def status_path(root: Path) -> Path:
    return root / "run" / STATUS_FILE


def read_status(root: Path) -> dict:
    """``run/status.json``: per target ``state`` (ok, down, unauthorized), ``since``, ``last_attempt`` and the ``origin`` of its URL,
    plus ``hint_at``. Never a token."""
    try:
        doc = json.loads(status_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def origin(url: str) -> str:
    """``scheme://host[:port]`` of a URL: what the hint names. Never a path, a query or credentials."""
    m = re.match(r"^(https?)://(?:[^/@]*@)?([^/?#]+)", url or "")
    return f"{m.group(1)}://{m.group(2)}" if m else ""


def update_status(root: Path, fn: Callable[[dict], None]) -> None:
    """Read-modify-write ``run/status.json`` under a lock; best effort (a failure never disturbs a hook)."""
    try:
        _private_dir(root / "run")
        fd = os.open(root / "run" / "status.lock", os.O_WRONLY | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
        try:
            if _flock(fd, None):
                doc = read_status(root)
                fn(doc)
                write_private(status_path(root), json.dumps(doc, indent=2, sort_keys=True) + "\n")
        finally:
            os.close(fd)
    except OSError:
        pass


def _record(s: Settings, state: str) -> None:
    now = time.time()
    shown = origin(s.url) if s.target == "cloud" else f"http://127.0.0.1:{s.port}"

    def apply(doc: dict) -> None:
        tg = doc.setdefault("targets", {})
        cur = tg.get(s.target) if isinstance(tg.get(s.target), dict) else {}
        since = cur.get("since", now) if cur.get("state") == state else now
        tg[s.target] = {"state": state, "since": since, "last_attempt": now, "origin": shown,
                        "last_ok": now if state == "ok" else cur.get("last_ok")}
    update_status(s.root, apply)


def _cloud_paused(s: Settings) -> bool:
    cur = (read_status(s.root).get("targets") or {}).get(s.target)
    if not isinstance(cur, dict) or cur.get("state") != "unauthorized":
        return False
    try:
        return time.time() - float(cur.get("last_attempt", 0)) < CLOUD_RETRY_S
    except (TypeError, ValueError):
        return False


def refused_hint(root: Path, now: float | None = None) -> str | None:
    """The one line for the user when a target's token is refused, or sealing is off, and no hint was shown for 24 h; marks it
    shown (one stamp for every kind of hint). ``None`` otherwise."""
    now = time.time() if now is None else now
    doc = read_status(root)
    tg = [(n, v) for n, v in sorted((doc.get("targets") or {}).items()) if isinstance(v, dict)]
    bad = [(n, v) for n, v in tg if v.get("state") == "unauthorized"]
    unsealed = [(n, v) for n, v in tg if v.get("state") in ("unsealed", "seal_required")]
    if not bad and not unsealed:
        return None
    try:
        if now - float(doc.get("hint_at", 0)) < HINT_EVERY_S:
            return None
    except (TypeError, ValueError):
        pass
    parts = []
    for n, v in bad:
        where = re.sub(r"[^A-Za-z0-9:/._\[\]-]", "", str(v.get("origin") or ""))[:100]
        if n == "cloud":
            parts.append(f"the cloud-hosted office {where} refused the ingest token: run `/agents-office:office login` "
                         "to connect again")
        else:
            parts.append(f"the self-hosted hub {where} refused the ingest token: run `/agents-office:office setup`")
    for n, v in unsealed:
        where = re.sub(r"[^A-Za-z0-9:/._\[\]-]", "", str(v.get("origin") or ""))[:100]
        if v.get("state") == "unsealed":
            parts.append(f"events to {where} are sent without the extra sealing layer because the Python cryptography library is "
                         "not installed; they still travel over https with hashed project names; `/agents-office:office doctor` "
                         "shows how to turn sealing on")
        else:
            parts.append(f"{where} accepts only sealed events and the Python cryptography library is not installed, so nothing is "
                         "sent; `/agents-office:office doctor` shows how to turn sealing on")
    update_status(root, lambda d: d.__setitem__("hint_at", now))
    return "agents-office: " + "; ".join(parts) + ". `/agents-office:office status` shows details."


# ------------------------------------------------------------------------------------------------ detached processes


def _popen_kwargs() -> dict:
    """How every detached child starts, on every OS: no stdio, its own session (POSIX) or its own process group with no console
    (Windows), so it outlives the hook process that started it."""
    if _windows():
        flags = (getattr(subprocess, "DETACHED_PROCESS", 0x8) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
                 | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
        return {"creationflags": flags, "close_fds": True}
    return {"start_new_session": True, "close_fds": True}


JOB_LOG = "job.log"
JOB_LOG_MAX = 64 * 1024


def spawn_job(job: dict, env: dict | None = None) -> bool:
    """Run ``job`` (JSON: what the hook already built) in a detached child of this interpreter and return at once; the child reads
    it from stdin (never a file, never the command line) and does the sealing and delivery. Its stderr goes to ``run/job.log``
    (a child that cannot start or cannot read its job leaves a line there; never a payload). False when the child could not start."""
    try:
        e = dict(os.environ if env is None else env)
        e.pop("AGENTS_OFFICE_INLINE", None)
        e["AGENTS_OFFICE_HOME"] = str(_root_of_env())
        log = _root_of_env() / "run" / JOB_LOG
        _private_dir(log.parent)
        try:
            if log.stat().st_size > JOB_LOG_MAX:
                log.write_bytes(b"")
        except OSError:
            pass
        with open(log, "ab") as out:
            p = subprocess.Popen([sys.executable, "-m", "agents_office.emitter", "--job"], stdin=subprocess.PIPE,
                                 stdout=subprocess.DEVNULL, stderr=out, env=e, **_popen_kwargs())
        try:
            p.stdin.write(json.dumps(job).encode("utf-8"))
            p.stdin.close()
        except OSError:
            return False
        return True
    except OSError:
        return False


def run_job(job: dict, env: dict | None = None) -> None:
    """The detached child: finish what the hook started (``send``: deliver the built events; ``login``: the first-run login)."""
    env = os.environ if env is None else env
    root = home(env)
    if job.get("kind") == "send":
        cfg = load_config(root)
        tg = {t.target: t for t in targets(root, cfg, env)} if cfg is not None else {}
        evs = [(tg[t], ev) for t, ev in job.get("events", []) if t in tg and isinstance(ev, dict)]
        if evs:
            _send_all(evs, str(job.get("hook") or ""), str(job.get("legacy") or ""))
    elif job.get("kind") == "login":
        from . import login
        login.background(root, env, str(job["base"]), str(job["hook"]), job.get("payload") or {}, job.get("now_us"))


def bundled() -> bool:
    """True when this is the plugin's own copy of the emitter side (``plugins/agents-office/lib``): the hub and its CLI are not in it."""
    return not Path(__file__).with_name("local.py").is_file()


def _env_without_bundle() -> dict:
    """The environment for a child that must import the installed package, not the plugin's copy (which has no hub)."""
    env = {**os.environ, "AGENTS_OFFICE_HOME": str(_root_of_env())}
    lib = Path(__file__).resolve().parent.parent
    keep = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p and Path(p).resolve() != lib]
    if keep:
        env["PYTHONPATH"] = os.pathsep.join(keep)
    else:
        env.pop("PYTHONPATH", None)
    return env


def _spawn(args: list[str], log: Path | None = None, *, exe: str | None = None, env: dict | None = None) -> None:
    if log is not None:
        _private_dir(log.parent)
    out = open(log, "ab") if log is not None else subprocess.DEVNULL
    try:
        subprocess.Popen([exe or sys.executable, *args], stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                         env=env or {**os.environ, "AGENTS_OFFICE_HOME": str(_root_of_env())}, **_popen_kwargs())
    finally:
        if log is not None:
            out.close()


def _root_of_env() -> Path:
    return home()


def spawn_drain(s: Settings) -> None:
    if os.environ.get("AGENTS_OFFICE_INLINE"):   # tests: run in this process
        drain(s, deadline_s=0.0)
        return
    _spawn(["-m", "agents_office.emitter", "--drain", s.target] if s.target else ["-m", "agents_office.emitter", "--drain"])


def hub_up(port: int, timeout: float = 0.2) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def ensure_hub(s: Settings) -> bool:
    """Start the local hub when nothing listens on its port. True when a start was attempted."""
    if s.target != "local" or hub_up(s.port):
        return False
    stamp = s.root / "run" / "hub.spawn"
    try:
        if time.time() - stamp.stat().st_mtime < HUB_SPAWN_EVERY_S:
            return False
    except OSError:
        pass
    log = s.root / "run" / "hub.log"
    if bundled():   # the plugin's copy has no hub: the installed package's own command starts it, in its own interpreter
        exe = shutil.which("agents-office")
        if exe is None:
            return False
        write_private(stamp, str(int(time.time())))
        _spawn(["hub", "--data-dir", str(s.root), "serve"], log=log, exe=exe, env=_env_without_bundle())
        return True
    write_private(stamp, str(int(time.time())))
    _spawn(["-m", "agents_office", "hub", "--data-dir", str(s.root), "serve"], log=log)
    return True


# ------------------------------------------------------------------------------------------------ open tool uses, transcript watcher


def _session_dir(s: Settings, session: str) -> Path:
    return s.root / "run" / "sessions" / session


def track(s: Settings, hook: str, payload: dict, ev: dict) -> None:
    """Keep, locally, the raw ids the transcript watcher matches (a file per open tool use; removed when it ends)."""
    d = _session_dir(s, ev["session"])
    tools = d / "tools"
    kind = ev["kind"]
    if kind in ("stop", "stop_fail", "prompt"):
        _clear_tools(tools)
        _private_dir(d)
        return
    if kind == "session_end":
        _clear_tools(tools)
        for p in (d / "watch.lock", d / "transcript"):
            p.unlink(missing_ok=True)
        for p in (tools, d):
            try:
                p.rmdir()
            except OSError:
                pass
        return
    _private_dir(d)
    tu = _str(payload, "tool_use_id")
    if kind == "tool_start" and _SAFE_ID.match(tu):
        write_private(tools / tu, json.dumps({"scope": ev.get("subagent", ""), "t": ev["seq"]}))
    elif kind in ("tool_end", "tool_fail") and _SAFE_ID.match(tu):
        (tools / tu).unlink(missing_ok=True)
    if kind == "permission":
        tp = _str(payload, "transcript_path")
        if tp:
            write_private(d / "transcript", tp)
            spawn_watch(s, ev["session"])


def prune_sessions(root: Path, max_age_s: float = SESSION_STALE_S, now: float | None = None) -> int:
    """Forget the local state of sessions that ended without a ``SessionEnd`` (a killed CLI). Returns how many went."""
    d = root / "run" / "sessions"
    now = time.time() if now is None else now
    gone = 0
    for sd in (list(d.iterdir()) if d.is_dir() else []):
        try:
            if now - sd.stat().st_mtime < max_age_s:
                continue
        except OSError:
            continue
        _clear_tools(sd / "tools")
        for p in (sd / "watch.lock", sd / "transcript"):
            p.unlink(missing_ok=True)
        for p in (sd / "tools", sd):
            try:
                p.rmdir()
            except OSError:
                pass
        gone += 1
    return gone


def _clear_tools(tools: Path) -> None:
    if tools.is_dir():
        for p in tools.iterdir():
            p.unlink(missing_ok=True)


def spawn_watch(s: Settings, session: str) -> None:
    if os.environ.get("AGENTS_OFFICE_INLINE"):
        return
    _spawn(["-m", "agents_office.emitter", "--watch", session])


def watch(s: Settings, session: str, key: bytes, clock: Callable[[], float] = time.time,
          sleep: Callable[[float], None] = time.sleep, max_s: float = WATCH_MAX_S) -> int:
    """Tail the session's transcript while it has open tool uses; send ``wait_end`` for one refused with Esc or "No". One watcher
    per session (a lock). Returns the number of ``wait_end`` events sent."""
    from .transcript import TranscriptWatcher
    d = _session_dir(s, session)
    lock = _lock(d / "watch.lock")
    if lock is None:
        return 0
    sent = 0
    try:
        path = _read_text(d / "transcript")
        if not path:
            return 0
        w = TranscriptWatcher(path, session, next_seq=lambda: time.time_ns() // 1000, clock=clock)
        try:
            w._offset = max(0, os.stat(path).st_size - 64 * 1024)   # the refusal is new: no need to read the whole history
        except OSError:
            pass
        end = clock() + max_s
        held: dict[str, tuple[float, dict]] = {}
        while clock() < end:
            tools = d / "tools"
            open_ = {p.name for p in tools.iterdir()} if tools.is_dir() else set()
            if not open_ and not held:
                break
            for tu in open_:
                w.expect(tu)
            for e in w.poll():
                held[e["tool_use"]] = (clock(), e)
            for tu, (seen, e) in list(held.items()):
                if tu not in open_:
                    del held[tu]   # a PostToolUse(Failure) came: the tool ran (and failed), it was not refused
                elif clock() - seen >= WATCH_GRACE_S:
                    del held[tu]
                    (tools / tu).unlink(missing_ok=True)
                    ev = {**e, "tool_use": _hash(key, "tool_use", tu)}
                    deliver(s, [ev])
                    sent += 1
            sleep(WATCH_POLL_S)
        return sent
    finally:
        os.close(lock)


# ------------------------------------------------------------------------------------------------ entry


def read_payload(stream) -> dict:
    try:
        raw = stream.buffer.read(MAX_STDIN) if hasattr(stream, "buffer") else stream.read(MAX_STDIN)
        doc = json.loads(raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw.lstrip("\ufeff"))   # a BOM and CRLF are fine
    except (ValueError, OSError, UnicodeDecodeError):
        return {}
    return doc if isinstance(doc, dict) else {}


def run(hook: str, payload: dict, env: dict | None = None, now_us: int | None = None, inline: bool | None = None) -> str:
    """One hook. Returns what happened (for tests and ``doctor``); the process entry ignores it and exits 0. With several targets:
    ``ok`` when every one was ok, else the first outcome that was not."""
    env = os.environ if env is None else env
    root = home(env)
    cfg = load_config(root)
    if cfg is None:
        if hook == "SessionStart" and payload.get("source") == "startup":
            from . import login   # first run on this machine: offer the device login (no network in this process)
            return login.session_start(root, payload, env, now_us, bool(env.get("AGENTS_OFFICE_INLINE")) if inline is None else inline)
        return "no_setup"
    base = settings(root, cfg, env)
    if base.mode == "off" or base.paused:
        return "off"
    tgs = targets(root, cfg, env)
    if not tgs:
        return "off"
    key = salt(root)
    seq = now_us if now_us is not None else T0_US
    if any(t.target == "cloud" and t.plain for t in tgs) and not sealing_available():
        for t in tgs:   # unsealed events leave only at privacy metadata, whatever the config or plugin option says: BEFORE build_event
            if t.target == "cloud" and t.plain:
                t.privacy = "metadata"
    evs = [(s, build_event(hook, payload, s, key, seq, seq // 1000)) for s in tgs]
    evs = [(s, ev) for s, ev in evs if ev is not None]
    if not evs:
        return "ignored"
    for s, ev in evs:
        if s.target == "local":
            track(s, hook, payload, ev)
            break
    if hook == "SessionStart" and payload.get("source") in ("startup", "resume"):
        _print_hint(root)   # before the child starts: this is the one line a hook prints, and the only one the user sees
    inline = bool(env.get("AGENTS_OFFICE_INLINE")) if inline is None else inline
    if hook in TERMINAL and not inline:
        if spawn_job({"kind": "send", "hook": hook, "legacy": base.mode, "events": [[s.target, ev] for s, ev in evs]}, env):
            return "detached"   # the child delivers; this process returns at once
    return _send_all(evs, hook, base.mode)


def _print_hint(root: Path) -> None:
    """Print ``{"systemMessage": ...}`` (one JSON object) when a token was refused and no hint was shown for 24 h. SessionStart
    plain stdout would go into the model's context; this field is shown to the user only. Reads one file, no network."""
    try:
        line = refused_hint(root)
        if line:
            sys.stdout.write(json.dumps({"systemMessage": line}) + "\n")
            sys.stdout.flush()
    except Exception:  # noqa: BLE001 - never fail the hook
        pass


def _send_all(evs: list[tuple[Settings, dict]], hook: str, legacy: str = "") -> str:
    outcomes = []
    if legacy:
        migrate_spool(evs[0][0].root, legacy)
    for s, ev in evs:
        try:
            outcomes.append(_send(s, hook, ev))
        except Exception:  # noqa: BLE001 - one failing target never affects the other
            outcomes.append("error")
    return next((o for o in outcomes if o != "ok"), "ok")


def _send(s: Settings, hook: str, ev: dict) -> str:
    if hook == "SessionStart" and s.target == "local":
        prune_sessions(s.root)
        if s.autostart:
            ensure_hub(s)
    return deliver(s, [ev], ensure=ensure_hub)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        if argv[:1] == ["--job"]:
            doc = read_payload(sys.stdin)
            if not doc:
                sys.stderr.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} job: no readable job on stdin, nothing sent\n")
                return 0
            try:
                run_job(doc)
            except Exception as exc:  # noqa: BLE001 - the type only: never a payload, a token or a path
                sys.stderr.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} job failed: {type(exc).__name__}\n")
            return 0
        if argv[:1] == ["--drain"] or argv[:1] == ["--watch"]:
            root = home()
            cfg = load_config(root)
            if cfg is not None:
                s = settings(root, cfg)
                want = argv[1] if len(argv) > 1 and argv[1] in ("local", "cloud") else None
                tg = {x.target: x for x in targets(root, cfg)}
                if want and argv[0] == "--drain":
                    s = tg.get(want, s)
                elif argv[0] == "--watch" and "local" in tg:
                    s = tg["local"]
                if argv[0] == "--drain":
                    migrate_spool(root, settings(root, cfg).mode)
                    drain(s)
                elif len(argv) > 1 and re.fullmatch(r"[0-9a-f]{8,64}", argv[1]):
                    watch(s, argv[1], salt(root))
            return 0
        if len(argv) == 1:
            run(argv[0], read_payload(sys.stdin))
        elif not argv:   # the hook name from the payload itself (every hook event carries hook_event_name)
            doc = read_payload(sys.stdin)
            hook = doc.get("hook_event_name")
            if isinstance(hook, str) and hook:
                run(hook, doc)
    except Exception:  # noqa: BLE001 - a hook never fails the session and never prints
        pass
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
