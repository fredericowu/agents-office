#!/usr/bin/env python3
"""Per-CLI smoke: one non-Claude CLI adapter, end to end, in a throwaway HOME, against a real local office. No credentials.

    python scripts/cli_smoke.py --list                       the CLIs this smokes, and whether this build has each adapter
    python scripts/cli_smoke.py <cli> [--out DIR] [--screenshot]
    python scripts/cli_smoke.py <cli> --real-session         the real-binary leg (see below)

For ``<cli>`` (codex, antigravity, opencode) it:

1. makes a throwaway HOME (every config folder a CLI could default to points inside it, so the real ``~/.codex``, ``~/.gemini`` and
   OpenCode config are never read or written) and seeds a config file of the user's own there;
2. runs ``office setup --mode self-hosted --no-start`` and starts the local office (``agents-office hub serve``) on a free port;
3. runs ``office <cli> install`` through the plugin's own ``hooks/office`` (as a user does) and checks that every wired command runs
   the stable copy ``$AGENTS_OFFICE_HOME/bundle/hooks/office``, and that the file is there;
4. feeds the adapter's recorded session (``tests/fixtures/adapters/<cli>/session.json``) through that stable launcher, the way the
   CLI runs it, and checks each hook answers exactly the adapter's ``hook_reply``;
5. checks the events reached the office sealed (a self-hosted office takes sealed batches only, the emitter recorded the local target
   ``ok`` and the spool is empty) and that the office shows the figure ``cc:<cli>.<project>`` with ``cli=<cli>``;
6. runs ``office <cli> status`` (exit 0), then ``office <cli> uninstall`` and checks every file under the throwaway HOME is byte for
   byte what it was before the install, and the stable copy is gone;
7. with ``--screenshot`` (needs ``playwright`` and its chromium) saves ``<out>/<cli>-office.png`` of the office, after checking the
   page shows neither the ingest token nor a seed.

Exit 0 when every check passed, 1 when one failed, 3 when this build has no adapter for ``<cli>`` (skipped, never a pass). A JSON
report goes to ``<out>/<cli>-report.json`` and, under GitHub Actions, a summary to ``$GITHUB_STEP_SUMMARY``.

``--real-session`` runs the same leg with the CLI's real binary instead of the recorded session: the committed mock model
(``scripts/mock_model.py``: deterministic, local, no key) is the CLI's model provider, set in the throwaway HOME before the install
(Codex: a ``model_providers`` entry in ``config.toml``; OpenCode: an OpenAI-compatible provider in ``opencode.json``; Antigravity:
its Gemini API-key mode pointed at the mock). One real prompt runs in a project folder outside HOME; the mock answers with one
shell tool call, then a reply. On top of the checks above it checks the CLI exited 0, the mock served a tool call and the final
reply, and that the real hooks reached the office; it records which hook names the CLI actually fired (``AGENTS_OFFICE_HOOK_TRACE``,
names only) in the report as ``fired`` and ``not_fired``. The byte for byte check covers the files there before the install and the
ones the install wrote; files the CLI itself created while it ran (its logs, session store) are listed, not compared. Binary absent:
exit 3 (skipped, with the reason), or 1 with ``--require-binary`` (a leg the workflow installs the binary for must not go grey).

Nothing here contacts the network, and every value in the fixtures is a canary.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugins" / "agents-office"
OFFICE = PLUGIN / "hooks" / "office"
FIXTURES = ROOT / "tests" / "fixtures" / "adapters"

PASS, FAIL, SKIP = 0, 1, 3
PROJECT = "agents-office-smoke"   # the real session's project folder: the figure is cc:<cli>.agents-office-smoke
PROMPT = "Run the shell command `echo agents-office-smoke`, then say done."
MOCK_KEY = "mock-model-accepts-any-key"   # not a secret: the mock model takes any key, and nothing else is ever dialled

# Per CLI: the real binary, how the CLI hands a hook its payload ("argv": one process per event, the event name in argv, the payload on
# stdin; "batch": one process, {"events": [{"type": <name>, ...}]} on stdin), and a config file of the user's own, written before the
# install (relative to HOME), in a formatting the adapter would not write itself (tabs and CRLF; indent 4, no trailing newline, raw
# non-ASCII): the uninstall must give it back byte for byte. Only keys the CLI itself accepts: Codex 0.180 drops a hooks.json with
# an unknown top-level key as a whole, so the real session would fire nothing (key order is covered by test_hooks_file_format).
CLIS = {
    "codex": {
        "binary": "codex", "feed": "argv",
        # A provider named mock on the Responses API, the key from an env var; hook trust is bypassed for this run only (the flag).
        "config": (".codex/config.toml", 'model = "mock-model"\nmodel_provider = "mock"\n\n[model_providers.mock]\nname = "mock"\n'
                   'base_url = "{url}/v1"\nenv_key = "AGENTS_OFFICE_MOCK_KEY"\nwire_api = "responses"\n'
                   'request_max_retries = 0\nstream_max_retries = 0\n'),
        "argv": ["exec", "--skip-git-repo-check", "--ephemeral", "--dangerously-bypass-approvals-and-sandbox",
                 "--dangerously-bypass-hook-trust", "{prompt}"],
        "env": {"AGENTS_OFFICE_MOCK_KEY": MOCK_KEY},
        "seed": (".codex/hooks.json", json.dumps({"hooks": {"PostToolUse": [
            {"matcher": "shell", "hooks": [{"type": "command", "command": "./lint.sh"}]}]}},
            indent="\t").replace("\n", "\r\n") + "\r\n"),
    },
    "antigravity": {
        "binary": "agy", "feed": "argv",
        # Antigravity's Gemini API-key mode (modelProvider "gemini", for this run only) with the Gemini base URL on the mock.
        "config": None,
        "argv": ["-p", "{prompt}", "--settings", '{"modelProvider": "gemini"}', "--dangerously-skip-permissions", "--no-server",
                 "--print-timeout", "90s"],
        "env": {"GEMINI_API_KEY": MOCK_KEY, "GOOGLE_GEMINI_BASE_URL": "{url}", "AGY_CLI_DISABLE_AUTO_UPDATE": "1"},
        "seed": (".gemini/config/hooks.json", json.dumps({"lint-checker": {"PostToolUse": [
            {"matcher": "run_command", "hooks": [{"type": "command", "command": "./lint-é.sh"}]}]}}, indent=4, ensure_ascii=False)),
    },
    "opencode": {
        "binary": "opencode", "feed": "batch",
        # An OpenAI-compatible provider named mock, every tool allowed, no sharing and no self-update.
        "config": (".config/opencode/opencode.json", json.dumps({
            "$schema": "https://opencode.ai/config.json", "model": "mock/mock-model", "share": "disabled", "autoupdate": False,
            "permission": {"bash": "allow", "edit": "allow"},
            "provider": {"mock": {"npm": "@ai-sdk/openai-compatible", "name": "mock",
                                  "options": {"baseURL": "{url}/v1", "apiKey": MOCK_KEY},
                                  "models": {"mock-model": {"name": "mock-model", "tool_call": True}}}}}, indent=2) + "\n"),
        "argv": ["run", "{prompt}"],
        "env": {},
        "seed": (".config/opencode/plugins/mine.js", "export const Mine = async () => ({});\n"),
    },
}

# Every config home a CLI could default to, inside the throwaway HOME (the same set tests/test_adapter_contract.py isolates).
HOME_VARS = (("HOME", ""), ("USERPROFILE", ""), ("XDG_CONFIG_HOME", ".config"), ("CODEX_HOME", ".codex"),
             ("CLAUDE_CONFIG_DIR", ".claude"), ("OPENCODE_CONFIG_DIR", ".config/opencode"), ("GEMINI_CLI_HOME", ".gemini"))


def registered() -> tuple:
    sys.path.insert(0, str(ROOT))
    from agents_office import adapters
    return adapters.NAMES


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def snapshot_files(top: Path, skip: Path) -> dict:
    """Every file under ``top`` (not under ``skip``): relative posix path -> bytes."""
    out = {}
    for p in sorted(top.rglob("*")):
        if p.is_file() and skip not in p.parents:
            out[p.relative_to(top).as_posix()] = p.read_bytes()
    return out


def read_snapshot(port: int, timeout: float = 10.0) -> dict:
    """The first ``snapshot`` frame of the office's live stream (``/api/stream``)."""
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/stream", headers={"Host": f"127.0.0.1:{port}"})
    deadline = time.time() + timeout
    with urllib.request.urlopen(req, timeout=timeout) as r:
        event, data = "", []
        while time.time() < deadline:
            line = r.readline().decode("utf-8", "replace")
            if not line:
                break
            line = line.rstrip("\r\n")
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].lstrip())
            elif line == "":
                if event == "snapshot" and data:
                    return json.loads("\n".join(data))
                event, data = "", []
    raise RuntimeError("no snapshot frame on /api/stream")


class Leg:
    def __init__(self, cli: str):
        self.cli, self.checks, self.extra = cli, [], {}

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        self.checks.append({"check": name, "ok": bool(ok), "detail": detail})
        print(f"{'PASS' if ok else 'FAIL'}  {self.cli}: {name}{'  (' + detail + ')' if detail else ''}", flush=True)
        return bool(ok)

    @property
    def ok(self) -> bool:
        return bool(self.checks) and all(c["ok"] for c in self.checks)


def run_leg(cli: str, out: Path, screenshot: bool, binary: str = "") -> Leg:
    """The leg. ``binary`` (the real CLI's path) set: the real session against the mock model instead of the recorded one."""
    from agents_office import adapters, bundle
    a = adapters.get(cli)
    spec = CLIS[cli]
    leg = Leg(cli)
    events = []
    if binary:
        project = PROJECT
    else:
        fx = json.loads((FIXTURES / cli / "session.json").read_text(encoding="utf-8"))
        events = [(n, p) for n, p in fx["events"]]
        cwds = [e.cwd for n, p in events for e in a.translate(n, p) if e.cwd]
        project = PurePosixPath(cwds[0]).name if cwds else ""
    slug = f"cc:{cli}.{project}"
    tag = "-real" if binary else ""

    with tempfile.TemporaryDirectory(prefix=f"agents-office-smoke-{cli}-") as tmp:
        home = Path(tmp) / "home"
        home.mkdir()
        data = home / ".agents-office"
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8", "AGENTS_OFFICE_HOME": str(data),
               "AGENTS_OFFICE_KEYRING": "0", "AGENTS_OFFICE_INLINE": "1", "AGENTS_OFFICE_PYTHON": sys.executable,
               "AGENTS_OFFICE_DEFAULT_URL": "https://office.invalid"}   # nothing may dial a real office
        env.update({var: str(home / sub) if sub else str(home) for var, sub in HOME_VARS})
        rel, text = spec["seed"]
        (home / rel).parent.mkdir(parents=True, exist_ok=True)
        (home / rel).write_bytes(text.encode("utf-8"))   # as it is: no newline translation
        mock = None
        if binary:
            sys.path.insert(0, str(ROOT / "scripts"))
            import mock_model
            mock_log = out / f"{cli}-mock-model.jsonl"   # one line per request: path, protocol, tools offered, answer; no key, no prompt
            mock_log.write_text("", encoding="utf-8")
            mock = mock_model.serve(0, str(mock_log))
            url = f"http://127.0.0.1:{mock.server_address[1]}"
            if spec["config"]:   # the CLI's provider config is the user's own: written before the install, compared after the uninstall
                crel, ctext = spec["config"]
                (home / crel).parent.mkdir(parents=True, exist_ok=True)
                (home / crel).write_text(ctext.replace("{url}", url), encoding="utf-8")
        before = snapshot_files(home, data)

        def office(*argv: str) -> subprocess.CompletedProcess:
            return subprocess.run(["sh", str(OFFICE), *argv], env=env, capture_output=True, text=True, timeout=120)

        port = free_port()
        r = office("setup", "--mode", "self-hosted", "--name", f"Smoke {cli}", "--port", str(port), "--no-start")
        if not leg.check("office setup --mode self-hosted", r.returncode == 0, r.stdout.strip().splitlines()[-1] if r.stdout else r.stderr[-300:]):
            return leg
        hub_log = open(out / f"{cli}-hub.log", "wb")   # uploaded with the artefacts: why a hub did not start (it never logs a token)
        hub = subprocess.Popen([sys.executable, "-m", "agents_office", "hub", "--data-dir", str(data), "--port", str(port), "serve"],
                               env={**env, "PYTHONPATH": str(ROOT)}, cwd=str(ROOT), stdout=hub_log, stderr=subprocess.STDOUT)
        try:
            for _ in range(150):
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=1).read()
                    break
                except OSError:
                    time.sleep(0.2)
            else:
                leg.check("local office answers", False, f"nothing on 127.0.0.1:{port}; see {cli}-hub.log")
                return leg

            r = office(cli, "install")
            leg.check(f"office {cli} install", r.returncode == 0, r.stdout.strip())
            launcher = bundle.launcher(data)
            wired_files = {k: v for k, v in snapshot_files(home, data).items() if before.get(k) != v}
            mentions = [k for k, v in wired_files.items() if launcher.as_posix().encode() in v]
            leg.check("the wiring runs the stable copy", bool(mentions) and launcher.is_file(),
                      f"{launcher.relative_to(home).as_posix()} in {', '.join(mentions) or 'no changed file'}")
            foreign = [k for k, v in wired_files.items() if str(PLUGIN).encode() in v]
            leg.check("no wired command runs the plugin folder itself", not foreign, ", ".join(foreign))

            replies = []
            if binary:
                real_run(leg, cli, a, spec, binary, env, Path(tmp), url, mock_log)
            elif spec["feed"] == "batch":
                body = json.dumps({"events": [{**p, "type": n} for n, p in events]})
                replies.append(subprocess.run(["sh", str(launcher), cli, "hook"], input=body, env=env, capture_output=True,
                                              text=True, timeout=60))
            else:
                for n, p in events:
                    replies.append(subprocess.run(["sh", str(launcher), cli, "hook", n], input=json.dumps(p), env=env,
                                                  capture_output=True, text=True, timeout=60))
            if not binary:
                bad = [r.stdout for r in replies if r.returncode != 0 or r.stdout != a.hook_reply]
                leg.check(f"every hook exits 0 and answers exactly {a.hook_reply!r}", not bad, f"{len(replies)} hook run(s)")

            st = {}
            try:
                st = json.loads((data / "run" / "status.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
            local_state = ((st.get("targets") or st).get("local") or {}).get("state", "")
            spool = [p for p in (data / "spool").rglob("*") if p.is_file()] if (data / "spool").is_dir() else []
            leg.check("delivered sealed to the local office (target ok, spool empty)", local_state == "ok" and not spool,
                      f"local={local_state or 'unknown'}, spooled={len(spool)}")

            occ = agent = None
            deadline = time.time() + 15
            while time.time() < deadline and occ is None:
                try:
                    snap = read_snapshot(port)
                except (OSError, RuntimeError, ValueError) as exc:   # a dead stream is a failed check, the report is still written
                    leg.check("the office live stream answers", False, f"{type(exc).__name__}: {exc}")
                    break
                occ = next((o for o in snap.get("occupants", []) if o.get("slug") == slug), None)
                agent = next((g for g in snap.get("agents", []) if g.get("slug") == slug), None)
                if occ is None:
                    time.sleep(0.5)
            # The figure is an occupant; its CLI is on the roster entry with the same slug (reducer.snapshot).
            leg.check(f"the office shows {slug} with cli={cli}", occ is not None and (agent or {}).get("cli") == cli,
                      f"figure {'present, ' + str(occ.get('state')) if occ else 'absent'}; roster cli={(agent or {}).get('cli')}")

            if screenshot:
                try:
                    shoot(leg, port, data, out / f"{cli}{tag}-office.png")
                except Exception as exc:  # noqa: BLE001 - a browser that cannot start is a failed check, not a lost report
                    leg.check("screenshot", False, f"{type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else ''}"[:200])

            r = office(cli, "status")
            leg.check(f"office {cli} status exits 0", r.returncode == 0, " | ".join(r.stdout.strip().splitlines()))
        finally:
            if mock is not None:
                mock.shutdown()
            hub.terminate()
            try:
                hub.wait(timeout=10)
            except subprocess.TimeoutExpired:
                hub.kill()
            hub_log.close()

        r = office(cli, "uninstall")
        leg.check(f"office {cli} uninstall", r.returncode == 0, " | ".join(r.stdout.strip().splitlines()))
        after = snapshot_files(home, data)
        if binary:   # what the CLI wrote for itself while it ran (logs, its session store) is not config the install touched
            own = sorted(k for k in set(after) - set(before) - set(wired_files))
            tops: dict = {}
            for k in own:   # reported per folder, two levels deep: a CLI's skills or node_modules are thousands of files
                top = "/".join(k.split("/")[:2])
                tops[top] = tops.get(top, 0) + 1
            leg.extra["created_by_the_cli"] = tops
            after = {k: v for k, v in after.items() if k not in own}
        diff = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
        leg.check("the config is byte for byte what it was before the install", not diff, ", ".join(diff))
        leg.check("the stable copy is removed", not bundle.dest(data).exists())
    return leg


def real_run(leg: Leg, cli: str, a, spec: dict, binary: str, env: dict, tmp: Path, url: str, mock_log: Path) -> None:
    """One real session of the CLI in ``tmp/PROJECT``, its model the mock; then what the mock served and which hooks fired."""
    proj = tmp / PROJECT
    proj.mkdir(exist_ok=True)
    trace = tmp / "hook-trace.log"   # outside HOME: it is not config
    run_env = {**env, "AGENTS_OFFICE_HOOK_TRACE": str(trace), "NO_COLOR": "1", "TERM": "dumb",
               "PATH": os.pathsep.join([str(Path(binary).parent), env["PATH"]]),
               **{k: v.replace("{url}", url) for k, v in spec["env"].items()}}
    argv = [binary, *[x.replace("{prompt}", PROMPT) for x in spec["argv"]]]
    t0 = time.time()
    try:
        r = subprocess.run(argv, cwd=str(proj), env=run_env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300)
        code, tail = r.returncode, (r.stdout + r.stderr).strip().splitlines()[-1:] or [""]
    except subprocess.TimeoutExpired:
        code, tail = None, ["timed out after 300 s"]
    leg.check(f"the real {spec['binary']} session exits 0", code == 0, f"exit {code} in {time.time() - t0:.0f} s: {tail[0][:160]}")
    served = []
    for line in mock_log.read_text(encoding="utf-8").splitlines():
        try:
            served.append(json.loads(line))
        except ValueError:
            pass
    answers = [s.get("answer", "") for s in served]
    leg.check("the mock model served the tool call and the final reply",
              any(x.startswith("tool:") for x in answers) and "reply" in answers,
              f"{len(served)} request(s): {', '.join(sorted(set(answers)))}")
    fired: list = []
    try:
        for line in trace.read_text(encoding="utf-8").splitlines():
            c, _, name = line.partition(" ")
            if c == cli and name not in fired:
                fired.append(name)
    except OSError:
        pass
    wired = list(getattr(a, "HOOKS", None) or [])
    if not wired:
        from agents_office.adapters import antigravity, opencode
        wired = list(antigravity.EVENTS) if cli == "antigravity" else list(opencode.FORWARDED) if cli == "opencode" else []
    leg.extra.update({"fired": fired, "not_fired": [n for n in wired if n not in fired], "binary": Path(binary).name,
                      "mock_requests": len(served)})
    leg.check("the real CLI fired the office's hooks", bool(fired), "fired: " + (", ".join(fired) or "none"))


def secret_files(data: Path) -> list:
    """Every secret the office holds on disk: each file of the key store (``keys/``, its ``meta.json`` index aside), the ingest token,
    and any other file named like a token, seed, salt or secret. The hub's public key is not one."""
    keys = data / "keys"
    out = [p for p in keys.rglob("*") if p.is_file() and p.name != "meta.json"] if keys.is_dir() else []
    out += [p for p in data.rglob("*") if p.is_file() and keys not in p.parents and p.name != "hub_public.key"
            and re.search(r"token|seed|salt|secret", p.name, re.I)]
    return sorted(set(out))


def shoot(leg: Leg, port: int, data: Path, png: Path) -> None:
    """The office page with the figure in it. The page must show neither the ingest token nor a seed (checked on its text and HTML)."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        leg.check("screenshot", False, "playwright is not installed")
        return
    secrets = [p.read_text(encoding="utf-8", errors="replace").strip() for p in secret_files(data)]
    secrets = [s for s in secrets if len(s) >= 16]
    png.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
                                           "--ignore-gpu-blocklist"])
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.goto(f"http://127.0.0.1:{port}/")
            page.wait_for_timeout(8000)   # the first frames and the walk to the desk
            shown = page.content() + page.inner_text("body")
            leaked = [s[:4] + "..." for s in secrets if s in shown]
            if not leg.check("no token or seed on the office page", not leaked, f"{len(secrets)} secret value(s) looked for: every key-store file and the ingest token"):
                return
            page.screenshot(path=str(png))
        finally:
            browser.close()
    leg.check("screenshot", png.is_file() and png.stat().st_size > 0, png.name)


def find_binary(cli: str) -> str:
    return shutil.which(CLIS[cli]["binary"]) or ""


def summary(lines: list[str]) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="cli_smoke")
    ap.add_argument("cli", nargs="?", choices=sorted(CLIS))
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--out", default=str(ROOT / "smoke-artefacts"))
    ap.add_argument("--screenshot", action="store_true")
    ap.add_argument("--real-session", action="store_true")
    ap.add_argument("--require-binary", action="store_true", help="with --real-session: an absent binary fails the leg")
    args = ap.parse_args(argv)
    names = registered()
    if args.list:
        print(json.dumps({c: c in names for c in CLIS}))
        return PASS
    if not args.cli:
        ap.error("name a CLI, or pass --list")
    cli = args.cli
    binary = ""
    if args.real_session:
        binary = find_binary(cli)
        if not binary:
            code = FAIL if args.require_binary else SKIP
            why = f"the {CLIS[cli]['binary']} binary is not on PATH" + (" and this leg requires it" if code == FAIL else "")
            print(f"{'FAIL' if code == FAIL else 'SKIPPED'}  {cli}: real session: {why}")
            summary([f"**{cli} real session: {'FAIL' if code == FAIL else 'SKIPPED'}**: {why}"])
            return code
    if cli not in names:
        why = f"this build has no {cli} adapter (agents_office.adapters.NAMES is {', '.join(names)})"
        print(f"SKIPPED  {cli}: {why}")
        summary([f"**{cli}: SKIPPED**: {why}"])
        return SKIP
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    leg = run_leg(cli, out, args.screenshot, binary)
    tag = "-real" if binary else ""
    (out / f"{cli}{tag}-report.json").write_text(json.dumps({"cli": cli, "real_session": bool(binary), "ok": leg.ok,
                                                             "checks": leg.checks, **leg.extra}, indent=2) + "\n", encoding="utf-8")
    title = f"{cli} real session ({leg.extra.get('binary', '')})" if binary else cli
    extra = [f"Hooks the real CLI fired: {', '.join(leg.extra.get('fired') or []) or 'none'}; wired but not fired: "
             f"{', '.join(leg.extra.get('not_fired') or []) or 'none'}", ""] if binary else []
    summary([f"### {title}: {'PASS' if leg.ok else 'FAIL'}", "", "| check | result | detail |", "|---|---|---|",
             *[f"| {c['check']} | {'PASS' if c['ok'] else 'FAIL'} | {c['detail'].replace('|', '/')[:200]} |" for c in leg.checks], "",
             *extra])
    return PASS if leg.ok else FAIL


if __name__ == "__main__":
    raise SystemExit(main())
