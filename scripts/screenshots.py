#!/usr/bin/env python3
"""Regenerate the README screenshots from a real local office fed by synthetic sessions.

    python -m venv .venv && .venv/bin/pip install -e ".[local]" playwright pillow
    .venv/bin/python -m playwright install chromium
    .venv/bin/python scripts/screenshots.py            # writes docs/img/*.png

Nothing private goes in: the office runs from a throwaway data directory on a free loopback port, the sessions are
made up here (invented project names, no prompts or paths), and every PNG is re-saved without any metadata chunk.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "img"
NAME = "Demo Office"
SIZE = {"width": 1440, "height": 900}

# (session id, invented project folder, what it is doing)
SESSIONS = [
    ("s-orchard", "orchard-api", "working"),
    ("s-lantern", "lantern-docs", "working"),
    ("s-compass", "compass-cli", "blocked"),
    ("s-meadow", "meadow-web", "blocked"),
    ("s-quartz", "quartz-sdk", "subagents"),
    ("s-harbor", "harbor-infra", "done"),
]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get(url: str, timeout: float = 2.0) -> bytes:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read()


def feed(env: dict, hook: str, sid: str, project: str, **extra) -> None:
    """One hook payload through the real emitter, exactly as Claude Code would run it."""
    payload = {"session_id": sid, "cwd": f"/work/{project}", **extra}
    subprocess.run([sys.executable, "-m", "agents_office.emitter", hook], input=json.dumps(payload).encode(), env=env,
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=ROOT)
    time.sleep(0.02)   # the emitter orders events by the microsecond it starts at


def synthetic_day(env: dict) -> None:
    for sid, project, state in SESSIONS:
        feed(env, "SessionStart", sid, project)
        feed(env, "UserPromptSubmit", sid, project)
        feed(env, "PreToolUse", sid, project, tool_name="Edit", tool_use_id=f"{sid}-t1")
        if state == "working":
            continue
        if state == "blocked":
            feed(env, "PreToolUse", sid, project, tool_name="Bash", tool_use_id=f"{sid}-t2")
            feed(env, "Notification", sid, project, notification_type="permission_prompt")   # a local office drops `permission`; the notification is the fallback that paints BLOCKED
        elif state == "subagents":
            for n, kind in enumerate(("Explore", "general-purpose")):
                feed(env, "SubagentStart", sid, project, agent_id=f"{sid}-a{n}", agent_type=kind)
        elif state == "done":
            feed(env, "PostToolUse", sid, project, tool_name="Edit", tool_use_id=f"{sid}-t1")
            feed(env, "Stop", sid, project)


def main() -> int:
    from playwright.sync_api import sync_playwright
    from PIL import Image

    OUT.mkdir(parents=True, exist_ok=True)
    port = free_port()
    with tempfile.TemporaryDirectory(prefix="agents-office-shots-") as home:
        env = {**os.environ, "AGENTS_OFFICE_HOME": home, "AGENTS_OFFICE_KEYRING": "0", "AGENTS_OFFICE_INLINE": "1",
               "PYTHONPATH": str(ROOT)}  # a stray PYTHONPATH must not shadow the venv
        run = lambda *a: subprocess.run([sys.executable, "-m", *a], env=env, check=True, cwd=ROOT, stdout=subprocess.DEVNULL)  # noqa: E731
        run("agents_office.plugin", "setup", "--mode", "local", "--name", NAME, "--port", str(port), "--no-start")
        hub = subprocess.Popen([sys.executable, "-m", "agents_office", "hub", "--data-dir", home, "--port", str(port), "serve"],
                               env=env, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                try:
                    get(f"http://127.0.0.1:{port}/api/status")
                    break
                except OSError:
                    time.sleep(0.2)
            else:
                raise SystemExit("the local hub did not start")
            synthetic_day(env)
            time.sleep(3)
            url = f"http://127.0.0.1:{port}/"
            with sync_playwright() as pw:
                browser = pw.chromium.launch(args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
                                                   "--ignore-gpu-blocklist"])
                page = browser.new_page(viewport=SIZE)
                page.goto(url)
                page.wait_for_timeout(14000)   # the first frames, and the blocked fallback (about 6 s after the prompt)
                page.screenshot(path=str(OUT / "tower.png"))
                for lvl, name in ((1, "concierge"), (2, "lab"), (3, "rooftop")):
                    page.click(f'#floors .fl[data-lvl="{lvl}"]')
                    page.wait_for_timeout(4000)
                    page.screenshot(path=str(OUT / f"floor-{name}.png"))
                browser.close()
        finally:
            hub.terminate()
            hub.wait(timeout=10)

    for png in OUT.glob("*.png"):   # re-save pixels only: no text chunks, no EXIF, no ICC
        im = Image.open(png).convert("RGB")
        clean = Image.new("RGB", im.size)
        clean.paste(im)
        clean.save(png, optimize=True)
    print("wrote", ", ".join(sorted(p.name for p in OUT.glob("*.png"))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
