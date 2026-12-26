#!/usr/bin/env python3
"""Record the looping demo clip (docs/img/demo.gif, docs/img/demo.webm) from a local office fed by synthetic sessions.

    .venv/bin/python scripts/record_demo.py            # needs playwright, pillow, opencv-python-headless and an ffmpeg on PATH (or FFMPEG=/path)

Same rules as screenshots.py: throwaway data directory, loopback port, invented project names, no prompts or paths.
The GIF is re-saved from raw pixels, so it carries no text chunks or comments.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import screenshots as S  # noqa: E402

OUT = S.ROOT / "docs" / "img"
FPS = 6
SECONDS = 16
WIDTH = 640


def script(env: dict, t: float, state: dict) -> None:
    """Synthetic events released on a timeline so figures visibly move: start, work, block, unblock, finish."""
    steps = [
        (0.0, "s-orchard", "UserPromptSubmit", {}),
        (1.0, "s-lantern", "PreToolUse", {"tool_name": "Write", "tool_use_id": "l2"}),
        (3.0, "s-compass", "PreToolUse", {"tool_name": "Bash", "tool_use_id": "c2"}),
        (3.2, "s-compass", "Notification", {"notification_type": "permission_prompt"}),
        (6.0, "s-quartz", "SubagentStart", {"agent_id": "q-a9", "agent_type": "Explore"}),
        (9.0, "s-compass", "PostToolUse", {"tool_name": "Bash", "tool_use_id": "c2"}),
        (11.0, "s-orchard", "PostToolUse", {"tool_name": "Edit", "tool_use_id": "s-orchard-t1"}),
        (12.0, "s-orchard", "Stop", {}),
    ]
    project = {sid: p for sid, p, _ in S.SESSIONS}
    for i, (at, sid, hook, extra) in enumerate(steps):
        if t >= at and i not in state:
            state[i] = True
            S.feed(env, hook, sid, project[sid], **extra)


def main() -> int:
    from playwright.sync_api import sync_playwright
    from PIL import Image

    ffmpeg = os.environ.get("FFMPEG") or shutil.which("ffmpeg")
    port = S.free_port()
    frames: list[Image.Image] = []
    with tempfile.TemporaryDirectory(prefix="agents-office-demo-") as home:
        env = {**os.environ, "AGENTS_OFFICE_HOME": home, "AGENTS_OFFICE_KEYRING": "0", "AGENTS_OFFICE_INLINE": "1",
               "PYTHONPATH": os.pathsep.join(filter(None, [str(S.ROOT), os.environ.get("PYTHONPATH", "")]))}
        subprocess.run([sys.executable, "-m", "agents_office.plugin", "setup", "--mode", "local", "--name", S.NAME,
                        "--port", str(port), "--no-start"], env=env, check=True, cwd=S.ROOT, stdout=subprocess.DEVNULL)
        hub = subprocess.Popen([sys.executable, "-m", "agents_office", "hub", "--data-dir", home, "--port", str(port), "serve"],
                               env=env, cwd=S.ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                try:
                    S.get(f"http://127.0.0.1:{port}/api/status")
                    break
                except OSError:
                    time.sleep(0.2)
            else:
                raise SystemExit("the local hub did not start")
            S.synthetic_day(env)   # the base day, then the timeline below adds motion
            with sync_playwright() as pw:
                browser = pw.chromium.launch(args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
                                                   "--ignore-gpu-blocklist"])
                vdir = Path(home) / "video"
                ctx = browser.new_context(viewport=S.SIZE, record_video_dir=str(vdir), record_video_size={"width": WIDTH, "height": WIDTH * 5 // 8})
                page = ctx.new_page()
                t_page = time.time()
                page.goto(f"http://127.0.0.1:{port}/")
                page.wait_for_timeout(8000)
                start, state, lab = time.time(), {}, False
                offset = start - t_page   # the video starts with the page: skip the warm-up
                while (t := time.time() - start) < SECONDS:
                    script(env, t, state)
                    if t > 7 and not lab:
                        page.click('#floors .fl[data-lvl="2"]')   # the Lab: desks, one finished, subagents
                        lab = True
                    page.wait_for_timeout(100)
                ctx.close()
                src = next(vdir.glob("*.webm"))
                import cv2
                cap = cv2.VideoCapture(str(src))
                vfps = cap.get(cv2.CAP_PROP_FPS) or 25
                i = 0
                while True:
                    ok, bgr = cap.read()
                    if not ok:
                        break
                    ts = i / vfps - offset
                    i += 1
                    if ts < 0 or len(frames) >= ts * FPS + 1:
                        continue
                    frames.append(Image.fromarray(bgr[:, :, ::-1]))
                cap.release()
                browser.close()
        finally:
            hub.terminate()
            hub.wait(timeout=10)

    real_fps = FPS
    dur = int(1000 / real_fps)
    pal = frames[0].quantize(colors=64, method=Image.Quantize.MEDIANCUT)
    q = [f.quantize(palette=pal, dither=Image.Dither.NONE) for f in frames]
    q[0].save(OUT / "demo.gif", save_all=True, append_images=q[1:], duration=dur, loop=0, optimize=True)
    if ffmpeg:
        w, h = frames[0].size
        enc = subprocess.Popen([ffmpeg, "-y", "-loglevel", "error", "-f", "image2pipe", "-c:v", "mjpeg",
                                "-framerate", str(FPS), "-i", "pipe:0", "-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "38",
                                "-pix_fmt", "yuv420p", "-map_metadata", "-1", str(OUT / "demo.webm")], stdin=subprocess.PIPE)
        for f in frames:
            f.save(enc.stdin, "JPEG", quality=92)
        enc.stdin.close()
        if enc.wait():
            raise SystemExit("ffmpeg failed")
    print(f"{len(frames)} frames, {real_fps:.1f} fps;", ", ".join(f"{p.name} {p.stat().st_size // 1024} KB" for p in OUT.glob("demo.*")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
