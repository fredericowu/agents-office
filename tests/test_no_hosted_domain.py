"""The public repo must never name the hosted domain (placeholder only)."""
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Built from parts so this file does not contain the word itself.
FORBIDDEN = "tek" + "flox"


def test_no_tracked_file_names_the_hosted_domain():
    files = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True
    ).stdout.split(b"\0")
    hits = []
    for name in filter(None, files):
        path = ROOT / name.decode()
        if path.is_file() and FORBIDDEN.encode() in path.read_bytes().lower():
            hits.append(name.decode())
    assert not hits, f"{FORBIDDEN!r} found in tracked files: {hits}"
