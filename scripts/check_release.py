"""Release consistency check: one version everywhere, and it matches the tag.

Single source of truth is ``[project].version`` in pyproject.toml. The Claude plugin manifest
(plugins/agents-office/.claude-plugin/plugin.json) must carry the same version, and the marketplace
entry must point at that folder and not pin a different version.

Usage: python scripts/check_release.py [TAG]   (TAG like v0.1.2 or refs/tags/v0.1.2)
Exit code 0 when consistent, 1 otherwise.
"""
from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = "agents-office"
PLUGIN_DIR = Path("plugins") / PLUGIN
SEMVER = re.compile(r"^\d+\.\d+\.\d+$")
# Until the package is on PyPI these files name the release wheel by version; drop this when PyPI is the install path.
INSTALL_DOCS = ("README.md", "docs/INSTALL.md", "plugins/agents-office/README.md", "plugins/agents-office/commands/office.md", "plugins/agents-office/hooks/emit")
WHEEL_URL = re.compile(r"releases/download/v(\d+\.\d+\.\d+)/agents_office-(\d+\.\d+\.\d+)-")


def problems(root: Path = ROOT, tag: str | None = None) -> list[str]:
    out: list[str] = []
    version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
    if not SEMVER.match(version):
        out.append(f"pyproject version {version!r} is not X.Y.Z (PyPI release versions only)")

    manifest = json.loads((root / PLUGIN_DIR / ".claude-plugin" / "plugin.json").read_text())
    if manifest.get("version") != version:
        out.append(f"plugin.json version {manifest.get('version')!r} != pyproject {version!r}")

    market = json.loads((root / ".claude-plugin" / "marketplace.json").read_text())
    entries = [p for p in market.get("plugins", []) if p.get("name") == PLUGIN]
    if len(entries) != 1:
        out.append(f"marketplace.json must list {PLUGIN!r} exactly once, found {len(entries)}")
    elif "version" in entries[0] and entries[0]["version"] != version:
        out.append(f"marketplace entry version {entries[0]['version']!r} != pyproject {version!r}")
    if len(entries) == 1 and entries[0].get("source") != f"./{PLUGIN_DIR.as_posix()}":
        out.append(f"marketplace entry source {entries[0].get('source')!r} != './{PLUGIN_DIR.as_posix()}'")

    for rel in INSTALL_DOCS:
        doc = root / rel
        if doc.is_file():
            for m in WHEEL_URL.finditer(doc.read_text()):
                if m.groups() != (version, version):
                    out.append(f"{rel}: release wheel URL names v{m[1]}/{m[2]} != pyproject {version!r}")

    if tag is not None:
        want = tag.removeprefix("refs/tags/")
        if want != f"v{version}":
            out.append(f"tag {want!r} != v{version} (pyproject)")
    return out


def main(argv: list[str]) -> int:
    found = problems(tag=argv[1] if len(argv) > 1 else None)
    for line in found:
        print(f"release check: {line}", file=sys.stderr)
    if not found:
        print("release check: ok")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
