"""What every CLI adapter is: the ``Adapter`` base class, its ``Capabilities`` and the code written once for all of them.

An adapter does three things and nothing else:

- translate: turn one native hook payload of its CLI into canonical ``events.Event`` objects (``translate``, pure);
- wire: add and remove its CLI's hook wiring (``install``, ``uninstall``, ``wired``, ``config_home``), pointing at the launcher it is
  handed: the stable copy of the plugin (``bundle.launcher``), never the folder the command ran from;
- declare gaps: say what its CLI cannot report (``caps``).

Written once, here and in ``emitter.emit``: the config check, privacy (``events.to_wire``), sealing, delivery and the spool; the
never-fail hook entry with its exact stdout (``hook``); and the ``office <name> install|uninstall|status|hook`` command
(``add_parser``, ``command``); and ``HooksFile``, the JSON hooks file edit that gives the user's bytes back on uninstall.

Standard library only; the plugin ships this folder, so it must run on Python 3.9.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .. import bundle, emitter
from ..events import Event

# Opt-in: a file each hook process appends ``<cli> <native event name>`` to, one line per event it received (the name only, never
# the payload). The real-binary smoke (scripts/cli_smoke.py --real-session) sets it to record which hooks a real CLI fired.
TRACE_ENV = "AGENTS_OFFICE_HOOK_TRACE"
# Canonical kinds whose hook waits for the send to be handed to a detached child: an async hook is killed when its CLI exits.
DETACH_KINDS = frozenset({"stop", "stop_fail", "subagent_stop", "session_end", "session_start"})


@dataclass(frozen=True)
class Capabilities:
    """What a CLI can report. Emitter side only: never on the wire. ``office <name> status`` and ``office clis`` name the gaps to
    the user."""

    session_end: str = "yes"     # "yes" | "partial" | "no"
    blocked: bool = True         # it signals a turn waiting on its human
    refusal: bool = True         # a refused prompt clears BLOCKED without waiting for the next turn
    subagents: bool = True
    tool_failure: bool = True
    turn_failure: bool = True
    interrupt: bool = True

    def gaps(self) -> list[str]:
        """What the office will not show for this CLI, in words, one item per gap."""
        out = []
        if self.session_end != "yes":
            out.append("no session end" if self.session_end == "no" else "session end on a clean exit only")
        for flag, words in (("blocked", "no waiting state"), ("refusal", "a refused prompt clears only on the next prompt"),
                            ("subagents", "no subagents"), ("tool_failure", "no tool failure"),
                            ("turn_failure", "no turn failure"), ("interrupt", "no interrupt")):
            if not getattr(self, flag):
                out.append(words)
        return out


@dataclass(frozen=True)
class Wiring:
    """What ``office <name> status`` reports: the native events wired, the ones that are not, and notes for the user."""

    wired: tuple = ()
    missing: tuple = ()
    notes: tuple = ()


class HooksFile:
    """A CLI's JSON hooks file, edited so the user's own bytes come back on uninstall.

    ``install`` writes the new document in the file's own formatting (indent or tabs, CRLF, trailing newline, separators, raw
    non-ASCII; key order is kept by the dict) and keeps the bytes that were there before in a private sidecar next to it, with a hash
    of what it wrote. ``uninstall`` puts those bytes back as they were (or removes a file that did not exist) when the file is still
    exactly what the install wrote; after any other edit it writes the stripped document in the file's current formatting, so the
    user's edit stays. Either way the sidecar goes.
    """

    def __init__(self, path: Path):
        self.path = path
        self.sidecar = path.with_name(f".{path.name}.agents-office")
        try:
            self.raw: bytes | None = path.read_bytes()
        except FileNotFoundError:
            self.raw = None

    @property
    def text(self) -> str | None:
        """The file as text (``None`` when absent); ``ValueError`` for bytes that are not UTF-8."""
        if self.raw is None:
            return None
        try:
            return self.raw.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError(f"{self.path} is not valid JSON; nothing changed") from None

    def _saved(self) -> dict | None:
        """The sidecar, when it belongs to the file as it is now (the install wrote these exact bytes)."""
        try:
            side = json.loads(self.sidecar.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(side, dict) or self.raw is None or side.get("written") != hashlib.sha256(self.raw).hexdigest():
            return None
        orig = side.get("original")
        if orig is not None and not isinstance(orig, str):
            return None
        return side

    def install(self, doc: dict, pristine: bool = True) -> None:
        """Write ``doc`` (the file with our entries added). ``pristine``: the file held nothing of ours, so its bytes are the ones
        to give back; a file that already did (an older install) is not kept, and uninstall then only strips it."""
        saved = self._saved()
        data = dumps(doc, self.text).encode("utf-8")
        if saved is not None:   # installed again over our own untouched write: the user's bytes are the ones saved the first time
            side: dict | None = {"original": saved["original"], "mode": saved.get("mode")}
        elif pristine:
            side = {"original": None if self.raw is None else base64.b64encode(self.raw).decode("ascii"),
                    "mode": None if self.raw is None else _mode(self.path)}
        else:
            side = None
        emitter.write_private(self.path, data)
        if side is None:
            with contextlib.suppress(FileNotFoundError):
                self.sidecar.unlink()
        else:
            side["written"] = hashlib.sha256(data).hexdigest()
            emitter.write_private(self.sidecar, json.dumps(side) + "\n")
        self.raw = data

    def uninstall(self, doc: dict, changed: bool) -> None:
        """Write ``doc`` (the file with our entries gone) back; ``changed`` says whether anything of ours was removed."""
        saved = self._saved()
        if saved is not None:
            if saved["original"] is None:
                self.path.unlink()
            else:
                emitter.write_private(self.path, base64.b64decode(saved["original"]))
                if isinstance(saved.get("mode"), int):
                    with contextlib.suppress(OSError):
                        os.chmod(self.path, saved["mode"])
        elif changed:
            emitter.write_private(self.path, dumps(doc, self.text).encode("utf-8"))
        with contextlib.suppress(FileNotFoundError):
            self.sidecar.unlink()


def _mode(path: Path) -> int | None:
    try:
        return path.stat().st_mode & 0o777
    except OSError:
        return None


def dumps(doc: object, like: str | None) -> str:
    """``doc`` as JSON text formatted like ``like`` (the file it replaces); indent 2 with a trailing newline when there is none."""
    if not like or not like.strip():
        return json.dumps(doc, indent=2) + "\n"
    nl = "\r\n" if "\r\n" in like else "\n"
    body = like.strip()
    ascii_only = all(ord(c) < 128 for c in like)
    bare = re.sub(r'"(?:[^"\\]|\\.)*"', '""', body)   # separators only: nothing inside a string value counts
    colon = ": " if re.search(r'"\s*:[ \t]', bare) else ":"
    m = re.search(r"\n([ \t]+)\S", body.replace("\r\n", "\n"))
    if m:   # multi-line: the first indented line carries one level of indent
        ws = m.group(1)
        indent: str | int | None = "\t" if ws.startswith("\t") else len(ws)
        out = json.dumps(doc, indent=indent, separators=(",", colon), ensure_ascii=ascii_only)
    elif "\n" in body:   # multi-line with no indent at all
        out = json.dumps(doc, indent=0, separators=(",", colon), ensure_ascii=ascii_only)
    else:
        comma = ", " if re.search(r",[ \t]", bare) else ","
        out = json.dumps(doc, separators=(comma, colon), ensure_ascii=ascii_only)
    out = out.replace("\n", nl)
    lead = like[: len(like) - len(like.lstrip())]
    trail = like[len(like.rstrip()):]
    return lead + out + trail


class Adapter:
    """One coding CLI. Subclass it, set the class attributes, implement the per-CLI methods, register it in ``adapters.NAMES``."""

    name: str = ""                # the registry key and the ``office <name>`` subcommand
    label: str = ""               # what a person calls it ("Claude Code")
    binary: str = ""              # the command that starts the CLI, looked up on PATH by ``office clis`` ("claude", "agy")
    caps: Capabilities = Capabilities()
    hook_reply: str = ""          # what the hook prints on stdout, exactly ("" or "{}"); nothing the emitter prints leaks through
    inline: bool = False          # deliver in the hook process, never detach (a CLI whose next hook may overtake a detached send)
    note: str = ""                # one line ``office clis`` adds: a step the user takes in the CLI itself, not a gap
    self_wired: str = ""          # set when the CLI wires its hooks itself (a plugin manifest): install/uninstall only say this

    # ------------------------------------------------------------------------------------------ per CLI

    def translate(self, name: str, payload: dict) -> list[Event]:
        """The canonical events one native hook becomes; empty for one the office does not use. Pure: builds fresh ``Event``
        objects and copies nothing else of the payload."""
        raise NotImplementedError

    def config_home(self, arg: str | None = None, env: dict | None = None) -> Path:
        """The CLI's config folder: ``--config-dir`` when given, else the CLI's own default (its environment variable first)."""
        raise NotImplementedError

    def install(self, home: Path, launcher: Path) -> list[str]:
        """Wire this CLI's hooks under ``home`` to ``launcher`` (the stable copy's ``hooks/office``; build each command with
        ``hook_command``). Idempotent, foreign entries kept. Returns the native events wired."""
        raise NotImplementedError

    def uninstall(self, home: Path) -> int:
        """Remove only what ``install`` wrote. Returns how many entries went."""
        raise NotImplementedError

    def wired(self, home: Path) -> Wiring:
        raise NotImplementedError

    # ------------------------------------------------------------------------------------------ overridable defaults

    def read_input(self, argv: list[str], stdin) -> list[tuple[str, dict]]:
        """The (native event name, payload) pairs one hook process received: by default one JSON payload on stdin, the name from
        ``argv`` or else the payload's ``hook_event_name``."""
        payload = emitter.read_payload(stdin)
        name = argv[0] if argv else payload.get("hook_event_name")
        return [(name, payload)] if isinstance(name, str) and name else []

    def detaches(self, name: str, events: list[Event]) -> bool:
        """True when this hook's send goes to a detached child (the hook returns at once)."""
        return not self.inline and any(e.kind in DETACH_KINDS for e in events)

    def before_setup(self, name: str, payload: dict, root: Path, env: dict, now_us: int | None, inline: bool | None) -> str:
        """A hook on a machine where setup never ran. Sends nothing."""
        return "no_setup"

    def observe(self, s: emitter.Settings, name: str, payload: dict, e: Event, ev: dict) -> None:
        """Keep the local per-session state (open tool uses; ``emitter.track``) for one event of the local target."""
        emitter.track(s, name, {"tool_use_id": e.tool_use}, ev)

    def before_send(self, name: str, payload: dict, root: Path) -> None:
        """Called once the events are built, before they are sent or handed to a child."""

    # ------------------------------------------------------------------------------------------ written once

    def hook_command(self, launcher: Path, event: str = "") -> str:
        """The command this CLI runs for one hook: ``sh "<launcher>" <name> hook [<event>]`` (``bundle.command``)."""
        return bundle.command(launcher, self.name, "hook", *([event] if event else []))

    def run(self, name: str, payload: dict, env: dict | None = None, now_us: int | None = None, inline: bool | None = None) -> str:
        """One native hook through the shared emitter. Returns what happened (``emitter.emit``)."""
        return emitter.emit(self, name, payload, env, now_us, inline)

    def hook(self, argv: list[str], stdin=None, stdout=None, env: dict | None = None) -> int:
        """What the CLI runs for a hook: never raises, always exits 0, prints exactly ``hook_reply``."""
        stdin = sys.stdin if stdin is None else stdin
        stdout = sys.stdout if stdout is None else stdout
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                for name, payload in self.read_input(list(argv), stdin):
                    self.trace(name, env)
                    self.run(name, payload, env)
        except Exception:  # noqa: BLE001 - a hook never fails the session
            pass
        try:
            stdout.write(self.hook_reply)
            stdout.flush()
        except Exception:  # noqa: BLE001
            pass
        return 0

    def trace(self, name: str, env: dict | None = None) -> None:
        """Append ``<cli> <name>`` to the ``AGENTS_OFFICE_HOOK_TRACE`` file when that is set. Never raises."""
        path = (os.environ if env is None else env).get(TRACE_ENV)
        if not path:
            return
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"{self.name} {str(name)[:64]}\n")
        except Exception:  # noqa: BLE001 - a hook never fails the session
            pass

    def add_parser(self, sub) -> None:
        """``office <name> install|uninstall|status [--config-dir DIR]`` and ``office <name> hook [<event>]``."""
        p = sub.add_parser(self.name, help=f"{self.label}: wire its hooks to this office, remove them, or check them")
        verbs = p.add_subparsers(dest="cli_cmd", required=True)
        for verb in ("install", "uninstall", "status"):
            verbs.add_parser(verb).add_argument("--config-dir", help=f"{self.label}'s config folder (default: its own)")
        verbs.add_parser("hook", help=f"run by {self.label}: one hook payload on stdin").add_argument("event", nargs="?", default="")
        p.set_defaults(fn=self.command)

    def command(self, root: Path, args, out: Callable[[str], None]) -> int:
        """The ``office <name> ...`` command: messages for a person, exit 0 on success, 1 when something is missing or refused."""
        if args.cli_cmd == "hook":
            return self.hook([args.event] if args.event else [])
        try:
            home = self.config_home(getattr(args, "config_dir", None))
            if args.cli_cmd in ("install", "uninstall") and self.self_wired:
                out(f"{self.label}: {self.self_wired}.")
                return 0
            if args.cli_cmd == "install":
                office = bundle.ensure(root)   # copied before anything is wired: a failed copy wires nothing
                try:
                    names = self.install(home, office)
                except BaseException:
                    if not bundle.users(root):
                        bundle.remove(root)   # a copy no CLI is wired to
                    raise
                bundle.add_user(root, self.name, home)
                out(f"{self.label}: agents-office hooks wired in {home} ({', '.join(names) or 'none'}), "
                    f"running the stable copy {office}.")
                if emitter.load_config(root) is None:
                    out("No office is set up on this machine yet: run `office setup` first, or the hooks send nothing.")
                return 0
            if args.cli_cmd == "uninstall":
                n = self.uninstall(home)
                out(f"{self.label}: {n} agents-office hook entr{'y' if n == 1 else 'ies'} removed from {home}.")
                left = bundle.remove_user(root, self.name, home)
                if left:
                    out(f"{self.label}: the stable copy {bundle.dest(root)} stays: "
                        f"{', '.join(sorted({u['cli'] for u in left}))} still run{'s' if len(left) == 1 else ''} it.")
                elif bundle.remove(root):
                    out(f"{self.label}: the stable copy {bundle.dest(root)} was removed: no CLI runs it any more.")
                return 0
            w = self.wired(home)
            out(f"{self.label}: wired: {', '.join(w.wired) or 'none'}")
            if w.missing:
                out(f"{self.label}: not wired: {', '.join(w.missing)}")
            for note in w.notes:
                out(f"{self.label}: {note}")
            broken = False
            if not self.self_wired and w.wired:
                st = bundle.state(root)
                if st == "missing":
                    broken = True
                    out(f"{self.label}: the stable copy {bundle.dest(root)} is missing, so these hooks run nothing: "
                        f"run `office {self.name} install` again")
                elif st == "stale":
                    out(f"{self.label}: the stable copy {bundle.dest(root)} differs from this plugin: "
                        f"run `office {self.name} install` to refresh it")
            gaps = self.caps.gaps()
            if gaps:
                out(f"{self.label}: the office will not show: {', '.join(gaps)}")
            return 1 if w.missing or not w.wired or broken else 0
        except (OSError, ValueError) as exc:
            out(f"{self.label}: {exc}")
            return 1
