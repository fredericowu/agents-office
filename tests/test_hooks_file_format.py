"""The antigravity and codex adapters give a user's hooks.json back byte for byte, whatever its formatting.

``office <cli> install`` edits the CLI's own hooks file. Uninstall must leave the user's file exactly as it was: same content and the
same bytes (tabs, indent 4, no trailing newline, CRLF, compact separators, key order, raw non-ASCII). After a user edit made while
installed, the edit stays, our entries go, and the file keeps the user's formatting.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from agents_office import adapters
from agents_office.adapters import base

LAUNCHER = Path("/opt/x y/.agents-office/bundle/hooks/office")
CLIS = [n for n in ("codex", "antigravity") if n in adapters.NAMES]

# The user's own hooks file per CLI, keys in a non-sorted order on purpose.
USER = {
    "codex": {"zz": 1, "hooks": {"PostToolUse": [{"matcher": "shell", "hooks": [{"type": "command", "command": "./lint-é.sh"}]}]},
              "aa": []},
    "antigravity": {"lint-checker": {"PostToolUse": [{"matcher": "run_command",
                                                      "hooks": [{"type": "command", "command": "./lint-é.sh"}]}]},
                    "alpha": {"Stop": []}},
}

# Formats json.dumps can write: the user-edit path re-serialises in these and must land on the same bytes.
FORMATS = {
    "tabs-crlf": lambda d: json.dumps(d, indent="\t").replace("\n", "\r\n") + "\r\n",
    "indent4-no-newline": lambda d: json.dumps(d, indent=4),
    "compact": lambda d: json.dumps(d, separators=(",", ":")) + "\n",
    "one-line": lambda d: json.dumps(d),
    "raw-non-ascii": lambda d: json.dumps(d, indent=2, ensure_ascii=False) + "\n",
    "indent2": lambda d: json.dumps(d, indent=2) + "\n",
}
# A hand-written file no serialiser produces: only the untouched install/uninstall round trip can give it back.
ODD = {
    "codex": '{ "zz" : 1,\n   "hooks":{"PostToolUse" :[ {"matcher":"shell", "hooks":[{"type":"command","command":"./lint.sh"}]}]},\n'
             '"aa":[ ]}\n\n',
    "antigravity": '﻿'[:0] + '{\r\n  "lint-checker" : {"PostToolUse": [ ]} , "alpha":{}\r\n}',
}


def _files(d: Path) -> dict:
    return {p.name: p.read_bytes() for p in sorted(d.iterdir())}


def _ours_present(cli: str, doc: dict) -> bool:
    if cli == "antigravity":
        return "agents-office" in doc
    return any("codex hook" in h.get("command", "") for gs in doc["hooks"].values() for g in gs for h in g.get("hooks", []))


@pytest.mark.parametrize("cli", CLIS)
@pytest.mark.parametrize("fmt", sorted(FORMATS))
def test_uninstall_gives_the_users_bytes_back(tmp_path, cli, fmt):
    a = adapters.get(cli)
    original = FORMATS[fmt](USER[cli]).encode("utf-8")
    (tmp_path / "hooks.json").write_bytes(original)
    before = _files(tmp_path)
    a.install(tmp_path, LAUNCHER)
    assert _ours_present(cli, json.loads((tmp_path / "hooks.json").read_bytes()))
    a.install(tmp_path, LAUNCHER)   # installed twice: still the first bytes that come back
    assert a.uninstall(tmp_path) > 0
    assert _files(tmp_path) == before   # same bytes, and no sidecar left behind


@pytest.mark.parametrize("cli", CLIS)
@pytest.mark.parametrize("fmt", sorted(FORMATS))
def test_install_writes_in_the_users_formatting(tmp_path, cli, fmt):
    a = adapters.get(cli)
    (tmp_path / "hooks.json").write_bytes(FORMATS[fmt](USER[cli]).encode("utf-8"))
    a.install(tmp_path, LAUNCHER)
    now = (tmp_path / "hooks.json").read_bytes()
    assert now == FORMATS[fmt](json.loads(now)).encode("utf-8")


@pytest.mark.parametrize("cli", CLIS)
def test_a_hand_formatted_file_comes_back_byte_for_byte(tmp_path, cli):
    a = adapters.get(cli)
    (tmp_path / "hooks.json").write_bytes(ODD[cli].encode("utf-8"))
    before = _files(tmp_path)
    a.install(tmp_path, LAUNCHER)
    assert a.uninstall(tmp_path) > 0 and _files(tmp_path) == before


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
@pytest.mark.parametrize("cli", CLIS)
def test_the_files_mode_comes_back_too(tmp_path, cli):
    a = adapters.get(cli)
    (tmp_path / "hooks.json").write_text(json.dumps(USER[cli]))
    (tmp_path / "hooks.json").chmod(0o644)
    a.install(tmp_path, LAUNCHER)
    assert (tmp_path / "hooks.json").stat().st_mode & 0o077 == 0
    assert (tmp_path / ".hooks.json.agents-office").stat().st_mode & 0o077 == 0
    a.uninstall(tmp_path)
    assert (tmp_path / "hooks.json").stat().st_mode & 0o777 == 0o644


@pytest.mark.parametrize("cli", CLIS)
@pytest.mark.parametrize("fmt", sorted(FORMATS))
def test_a_user_edit_made_after_install_stays_in_the_users_formatting(tmp_path, cli, fmt):
    a = adapters.get(cli)
    (tmp_path / "hooks.json").write_bytes(FORMATS[fmt](USER[cli]).encode("utf-8"))
    a.install(tmp_path, LAUNCHER)
    doc = json.loads((tmp_path / "hooks.json").read_bytes())
    doc["added-later"] = {"by": "the user"}   # edited by hand while installed, in the file's own formatting
    (tmp_path / "hooks.json").write_bytes(FORMATS[fmt](doc).encode("utf-8"))
    assert a.uninstall(tmp_path) > 0
    want = dict(USER[cli], **{"added-later": {"by": "the user"}})
    assert (tmp_path / "hooks.json").read_bytes() == FORMATS[fmt](want).encode("utf-8")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["hooks.json"]


@pytest.mark.parametrize("cli", CLIS)
def test_a_cli_rewrite_after_install_keeps_its_new_formatting(tmp_path, cli):
    """The CLI itself (Antigravity's /hooks) may rewrite the file at indent 2: uninstall then keeps that, not the old bytes."""
    a = adapters.get(cli)
    (tmp_path / "hooks.json").write_text(json.dumps(USER[cli], indent="\t"))
    a.install(tmp_path, LAUNCHER)
    doc = json.loads((tmp_path / "hooks.json").read_bytes())
    (tmp_path / "hooks.json").write_text(json.dumps(doc, indent=2) + "\n")
    a.uninstall(tmp_path)
    assert (tmp_path / "hooks.json").read_text() == json.dumps(USER[cli], indent=2) + "\n"


@pytest.mark.parametrize("cli", CLIS)
def test_no_hooks_file_before_means_none_after(tmp_path, cli):
    a = adapters.get(cli)
    a.install(tmp_path / "cfg", LAUNCHER)
    assert (tmp_path / "cfg" / "hooks.json").is_file()
    assert a.uninstall(tmp_path / "cfg") > 0
    assert list((tmp_path / "cfg").iterdir()) == []


@pytest.mark.parametrize("cli", CLIS)
def test_an_older_install_in_the_file_is_not_brought_back(tmp_path, cli):
    """A file that already held our entries (an older install) is not the user's to restore: uninstall strips them."""
    a = adapters.get(cli)
    a.install(tmp_path, Path("/old/.agents-office/bundle/hooks/office"))
    (tmp_path / ".hooks.json.agents-office").unlink()   # as an install from before this sidecar existed
    a.install(tmp_path, LAUNCHER)
    a.uninstall(tmp_path)
    doc = json.loads((tmp_path / "hooks.json").read_bytes())
    assert not _ours_present(cli, doc) and "/old/" not in (tmp_path / "hooks.json").read_text()


@pytest.mark.parametrize("cli", CLIS)
def test_a_stale_sidecar_is_ignored_and_removed(tmp_path, cli):
    a = adapters.get(cli)
    (tmp_path / "hooks.json").write_text(json.dumps(USER[cli]))
    a.install(tmp_path, LAUNCHER)
    (tmp_path / ".hooks.json.agents-office").write_text('{"original": "bm90IHRoZSB1c2Vy", "written": "00"}\n')
    a.uninstall(tmp_path)
    assert (tmp_path / "hooks.json").read_text() == json.dumps(USER[cli])
    assert sorted(p.name for p in tmp_path.iterdir()) == ["hooks.json"]


def test_dumps_defaults_to_indent_2_with_a_newline():
    assert base.dumps({"a": 1}, None) == base.dumps({"a": 1}, "") == '{\n  "a": 1\n}\n'


def test_separators_inside_string_values_do_not_count():
    like = json.dumps({"k": 'v": x, y', "z": 1}, separators=(",", ":"))
    assert base.dumps({"a": "x", "b": 1}, like) == '{"a":"x","b":1}'
    like = json.dumps({"k": 'v":x,y', "z": 1})
    assert base.dumps({"a": "x", "b": 1}, like) == '{"a": "x", "b": 1}'
