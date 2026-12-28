#!/usr/bin/env python3
"""Replay frames through the real frontend (headless Chromium) and log an avatar's x/z per frame.

    python scripts/walk_harness.py            # starts a throwaway local hub, prints the per-scenario frame log

An idle session on the rooftop lounge that goes to work must WALK to its desk, never jump. `run_scenarios()` returns the largest
per-frame step for each scenario; tests/test_frontend_walk.py asserts it. Needs fastapi, uvicorn, playwright and a chromium.
"""
from __future__ import annotations

import math
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OCC = "sOCC1"
FAKE = """
window.__es = null; window.__log = []; window.__watch = null;
class FakeES { constructor(u){ this.l = {}; window.__es = this; setTimeout(() => this.onopen && this.onopen(), 0); }
  addEventListener(k, f){ (this.l[k] = this.l[k] || []).push(f); } close(){}
  emit(k, d){ (this.l[k] || []).forEach((f) => f({ data: JSON.stringify(d) })); } }
window.EventSource = FakeES;
requestAnimationFrame(function f(t){ if (window.__watch && window.__office) { const a = window.__office.state.agents.find((x) => x.name === window.__watch);
  window.__log.push(a ? { t: Math.round(t), x: a.x, z: a.z, lvl: a.lvl, st: a.state, mv: a.moving } : { none: 1 }); } requestAnimationFrame(f); });
"""


def snap(state: str, spot: dict | None = None, seq: int = 0) -> dict:
    o = {"occ": OCC, "slug": "cc:proj-a", "stag": "6d9", "state": state, "runs": 0, "task": "", "tool": "", "b": "main", "f": "lab"}
    if spot:
        o["spot"] = spot
    return {"version": 5, "seq": seq, "cursor": f"c{seq}", "groups": [], "agents": [{"slug": "cc:proj-a", "name": "proj-a", "group": "", "color": "", "kind": "agent"}],
            "occupants": [o], "stats": {"present": 1}, "queue": [], "recent": [], "source": "live", "world": {"rev": 1}}


def delta(typ: str, state: str, seq: int, **kw) -> dict:
    return {"type": typ, "occ": OCC, "agent": "cc:proj-a", "state": state, "runs": 1, "seq": seq, "cursor": f"c{seq}", **kw}


# name -> what to send once the idle session sits on the roof with a full rig
SCENARIOS = {
    "task_assigned": lambda: ("delta", delta("task_assigned", "working", 1, task="t")),
    "sync": lambda: ("delta", delta("sync", "working", 1)),
    "resnapshot": lambda: ("snapshot", snap("working", None, 5)),   # SSE reconnect / world edit while it was on the roof
}


def run_scenarios(url: str, names=None) -> dict:
    from playwright.sync_api import sync_playwright
    out = {}
    with sync_playwright() as pw:
        b = pw.chromium.launch(args=["--no-sandbox", "--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"])
        ctx = b.new_context(bypass_csp=True, viewport={"width": 1000, "height": 700})
        ctx.add_init_script(FAKE)
        page = ctx.new_page()
        for name in names or SCENARIOS:
            page.goto(url)
            page.wait_for_function("window.__office && window.__es", timeout=60000)
            page.wait_for_timeout(1500)
            page.evaluate("s=>{window.__es.emit('status',{upstream:'ok',now:Date.now(),world:{rev:1}}); window.__es.emit('snapshot',s)}", snap("idle", {"h": 0, "k": 0}))
            page.wait_for_timeout(300)
            page.evaluate("o=>window.__office.promote(o)", OCC)   # a full rig on its lounge seat
            page.evaluate("n=>{window.__watch=n; window.__log=[]}", OCC)
            page.wait_for_timeout(400)
            kind, frame = SCENARIOS[name]()
            page.evaluate("([k,f])=>window.__es.emit(k,f)", [kind, frame])
            page.wait_for_timeout(2500)
            pts = [r for r in page.evaluate("window.__log") if "x" in r]
            steps = [math.hypot(q["x"] - p["x"], q["z"] - p["z"]) for p, q in zip(pts, pts[1:])]
            out[name] = {"max_step": max(steps, default=0.0), "moved": math.hypot(pts[-1]["x"] - pts[0]["x"], pts[-1]["z"] - pts[0]["z"]), "frames": pts}
        b.close()
    return out


def start_hub():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    home = tempfile.mkdtemp(prefix="ao-walk-")
    env = {**os.environ, "AGENTS_OFFICE_HOME": home, "AGENTS_OFFICE_KEYRING": "0", "AGENTS_OFFICE_INLINE": "1", "PYTHONPATH": str(ROOT)}
    subprocess.run([sys.executable, "-m", "agents_office.plugin", "setup", "--mode", "local", "--name", "Walk", "--port", str(port), "--no-start"],
                   env=env, check=True, cwd=ROOT, stdout=subprocess.DEVNULL)
    hub = subprocess.Popen([sys.executable, "-m", "agents_office", "hub", "--data-dir", home, "--port", str(port), "serve"], env=env, cwd=ROOT,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=2).read(); return hub, f"http://127.0.0.1:{port}/"
        except OSError:
            time.sleep(0.2)
    hub.terminate(); raise SystemExit("the local hub did not start")


if __name__ == "__main__":
    hub, url = start_hub()
    try:
        for n, r in run_scenarios(url).items():
            print(f"{n}: max per-frame step {r['max_step']:.2f}, moved {r['moved']:.1f}")
            for p in r["frames"][:6]:
                print("   ", p)
    finally:
        hub.terminate()
