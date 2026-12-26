#!/usr/bin/env python3
"""Record the looping demo clip (docs/img/demo.mp4, demo.webm, demo.gif, demo-poster.png) from a local office fed by synthetic sessions.

    .venv/bin/python scripts/record_demo.py            # needs playwright and an ffmpeg with libx264 + libvpx-vp9 on PATH (or FFMPEG=/path)

Frames are screenshots at device scale factor 1.5 (1920x1200), not Playwright's low-bitrate video, so the clip stays sharp. The page's animation clock is stepped by hand (1/FPS s per frame), so every one of the 30 fps frames is a distinct paint.

Same rules as screenshots.py: throwaway data directory, loopback port, invented project names, no prompts or paths.
Every output is encoded with -map_metadata -1, so none carries tags, comments or timestamps.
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
FPS = 30
SECONDS = 16
VIEW = {"width": 1280, "height": 800}   # CSS px; device scale factor 1.5 gives 1920x1200 frames
MP4_SIZE = "1728:1080"
GIF_WIDTH = 720
GIF_FPS = 15   # the GIF is the no-video fallback; 30 fps would be ~3x the size budget, the MP4 and WebM carry the full rate
GIF_MAX = 10_000_000   # bytes


# A software-rendered page paints only a few frames a second in real time, so a live screencast repeats each one many times over.
# Instead the page's requestAnimationFrame and clock are replaced by a manual one: each output frame advances the animation by exactly 1/FPS s, then is screenshotted.
CLOCK_JS = """() => {
  let v = performance.now() + 1000, q = [];
  performance.now = () => v;
  window.requestAnimationFrame = (cb) => (q.push(cb), q.length);
  window.__stepClock = (ms) => { v += ms; const run = q; q = []; run.forEach((cb) => cb(v)); };
}"""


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


def encode(ff: str, frames: Path, out: Path) -> None:
    """frames/f%05d.jpg at FPS -> mp4 (H.264), webm (VP9), gif (palettegen/paletteuse) and a poster still."""
    base = [ff, "-y", "-loglevel", "error", "-framerate", str(FPS), "-i", str(frames / "f%05d.jpg"), "-map_metadata", "-1", "-fflags", "+bitexact", "-flags:v", "+bitexact"]
    rng = f"scale={MP4_SIZE}:flags=lanczos:in_range=pc:out_range=tv,format=yuv420p"   # jpeg frames are full range
    subprocess.run([*base, "-vf", rng, "-c:v", "libx264", "-preset", "slow", "-crf", "18",
                    "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an", str(out / "demo.mp4")], check=True)
    subprocess.run([*base, "-vf", rng, "-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "30",
                    "-pix_fmt", "yuv420p", "-an", str(out / "demo.webm")], check=True)
    for dither in ("bayer:bayer_scale=5", "bayer:bayer_scale=3"):   # ordered dither: error diffusion on moving frames costs ~2x the bytes
        gif_vf = (f"fps={GIF_FPS},scale={GIF_WIDTH}:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=128:stats_mode=diff[p];"
                  f"[b][p]paletteuse=dither={dither}:diff_mode=rectangle")
        subprocess.run([*base, "-vf", gif_vf, "-loop", "0", str(out / "demo.gif")], check=True)
        if (out / "demo.gif").stat().st_size <= GIF_MAX:
            break
    subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(frames / f"f{FPS * 9:05d}.jpg"), "-map_metadata", "-1", "-fflags", "+bitexact",
                    "-vf", f"scale={GIF_WIDTH}:-1:flags=lanczos", "-frames:v", "1", str(out / "demo-poster.png")], check=True)


def main() -> int:
    from playwright.sync_api import sync_playwright

    ffmpeg = os.environ.get("FFMPEG") or shutil.which("ffmpeg")
    if not ffmpeg:
        raise SystemExit("an ffmpeg with libx264 and libvpx-vp9 is needed: put it on PATH or set FFMPEG=/path")
    port = S.free_port()
    with tempfile.TemporaryDirectory(prefix="agents-office-demo-") as home:
        env = {**os.environ, "AGENTS_OFFICE_HOME": home, "AGENTS_OFFICE_KEYRING": "0", "AGENTS_OFFICE_INLINE": "1",
               "PYTHONPATH": os.pathsep.join(filter(None, [str(S.ROOT), os.environ.get("PYTHONPATH", "")]))}
        subprocess.run([sys.executable, "-m", "agents_office.plugin", "setup", "--mode", "local", "--name", S.NAME,
                        "--port", str(port), "--no-start"], env=env, check=True, cwd=S.ROOT, stdout=subprocess.DEVNULL)
        hub = subprocess.Popen([sys.executable, "-m", "agents_office", "hub", "--data-dir", home, "--port", str(port), "serve"],
                               env=env, cwd=S.ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        frames = Path(home) / "frames"
        frames.mkdir()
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
                page = browser.new_context(viewport=VIEW, device_scale_factor=1.5).new_page()
                page.goto(f"http://127.0.0.1:{port}/")
                page.wait_for_timeout(8000)
                page.evaluate(CLOCK_JS)   # from here the page's animation clock only moves when we step it
                page.wait_for_timeout(300)
                n, state, lab = SECONDS * FPS, {}, False
                for i in range(n):
                    t = i / FPS
                    script(env, t, state)
                    if t > 7 and not lab:
                        page.click('#floors .fl[data-lvl="2"]')   # the Lab: desks, one finished, subagents
                        lab = True
                    page.evaluate(f"window.__stepClock({1000 / FPS})")
                    (frames / f"f{i + 1:05d}.jpg").write_bytes(page.screenshot(type="jpeg", quality=95))
                browser.close()
            encode(ffmpeg, frames, OUT)
        finally:
            hub.terminate()
            hub.wait(timeout=10)
    print(f"{n} frames at {FPS} fps (one painted frame per output frame);", ", ".join(f"{p.name} {p.stat().st_size // 1024} KB" for p in sorted(OUT.glob("demo*"))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
