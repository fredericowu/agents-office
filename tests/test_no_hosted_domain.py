"""The public repo names the hosted domain only as the two owner-approved hosts (plus the one contact address), only in eight files.

Everything else that carries the organisation word (any other host, or either host in any
other tracked file, tests and the package included) must fail. The allowed files are kept in
step with the allowlist of the `denylist-org-name` rule in .gitleaks.toml.

The literals are built from parts so this file does not contain the word itself.
"""
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WORD = "tek" + "flox"
DOMAIN = "aw." + WORD + ".com"
ALLOWED_HOSTS = {"office." + DOMAIN, "agents-office." + DOMAIN}
CONTACT = ("info@" + WORD + ".com").encode()  # the public privacy and support contact
ALLOWED_FILES = {
    "PRIVACY.md",
    "README.md",
    "SECURITY.md",
    "docs/INSTALL.md",
    "plugins/agents-office/.claude-plugin/plugin.json",
    "plugins/agents-office/README.md",
    "plugins/agents-office/commands/office.md",
    "plugins/agents-office/hooks/emit",
}
# A host-like token around the word: letters, digits, dots and hyphens on both sides.
TOKEN = re.compile(rb"[a-z0-9.-]*" + WORD.encode() + rb"[a-z0-9.-]*")


def _tracked():
    if shutil.which("git") is None:
        pytest.skip("git not available")
    proc = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True)
    if proc.returncode != 0:
        pytest.skip("not a git checkout")
    return [n.decode() for n in proc.stdout.split(b"\0") if n]


def violations(files, root=ROOT):
    bad = []
    for name in files:
        path = root / name
        if not path.is_file():
            continue
        for tok in TOKEN.findall(path.read_bytes().lower().replace(CONTACT, b"")):
            host = tok.decode().strip(".-")
            if name not in ALLOWED_FILES:
                bad.append(f"{name}: {host} (file is not on the allowed list)")
            elif host not in ALLOWED_HOSTS:
                bad.append(f"{name}: {host} (not one of the two allowed hosts)")
    return bad


def test_only_the_two_allowed_hosts_in_the_allowed_files():
    bad = violations(_tracked())
    assert not bad, bad


def test_the_allowed_files_match_the_gitleaks_allowlist():
    cfg = tomllib.loads((ROOT / ".gitleaks.toml").read_text())
    rule = next(r for r in cfg["rules"] if r["id"] == "denylist-org-name")
    paths = {p for al in rule["allowlists"] for p in al["paths"]}
    unescaped = {p.removeprefix("^").removesuffix("$").replace("\\", "") for p in paths}
    assert unescaped == ALLOWED_FILES


def test_the_guard_catches_a_third_host_and_an_allowed_host_elsewhere(tmp_path):
    (tmp_path / "README.md").write_text(f"see https://office.{DOMAIN} now\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/INSTALL.md").write_text(f"https://other.{DOMAIN}\n")
    (tmp_path / "x.py").write_text(f"U = 'https://office.{DOMAIN}'\n")
    (tmp_path / "bare.md").write_text(f"the {WORD} company\n")
    (tmp_path / "PRIVACY.md").write_text(CONTACT.decode() + "\n")
    (tmp_path / "y.md").write_text(CONTACT.decode() + f" and the {WORD} company\n")
    got = violations(["README.md", "docs/INSTALL.md", "x.py", "bare.md", "PRIVACY.md", "y.md"], root=tmp_path)
    assert len(got) == 4
    assert not any(g.startswith("README.md") for g in got)
