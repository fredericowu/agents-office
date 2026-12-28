"""Transcript watcher: the one way to see that a Claude prompt was refused with Esc or "No".

Neither key fires a hook. What does happen is that the session's transcript (the JSONL file every hook names in
``transcript_path``) gets a ``tool_result`` for the tool use the prompt was about, flagged ``is_error``, at the keypress. The
watcher tails that file and, for a tool use it was told is waiting (``expect``), reports a ``wait_end`` event in the ingest
schema (``push.normalize``). It runs where the transcript is (beside the emitter); the transcript path never reaches a hub.

Metadata only: of each line it reads the entry type, and of each content block its type, ``tool_use_id`` and ``is_error``,
plus the line's timestamp. The text of a result, a prompt or an answer is never read into anything it returns or keeps.

A transcript may be missing (saving can be turned off), truncated or replaced; the watcher then reports nothing and the hub's
own clearing (next prompt, Stop, session end, the 24 h wait TTL) still applies. Pure engine: standard library only.
"""

from __future__ import annotations

import json
import os
import time
from collections import OrderedDict
from datetime import datetime
from typing import Callable

MAX_LINE = 4 * 1024 * 1024      # a longer line (a huge tool output) is skipped, never parsed
MAX_READ = 8 * 1024 * 1024      # bytes read per poll
MAX_EXPECTED = 64               # tool uses watched at once; the oldest beyond it is dropped


def _ms(stamp: object, fallback: float) -> int:
    if isinstance(stamp, str):
        try:
            return int(datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() * 1000)
        except ValueError:
            pass
    return int(fallback * 1000)


class TranscriptWatcher:
    """Tails one transcript. ``expect(tool_use)`` when a wait opens on that tool use; ``poll()`` returns the ``wait_end`` events
    seen since the last call (each tool use at most once). ``next_seq()`` gives the emitter's next sequence number for the
    session, so the events sort with its hook events."""

    def __init__(self, path: str | os.PathLike, session: str, next_seq: Callable[[], int],
                 clock: Callable[[], float] = time.time):
        self.path = os.fspath(path)
        self.session = session
        self._next_seq = next_seq
        self._clock = clock
        self._offset = 0
        self._ino: int | None = None
        self._partial = b""
        self._skipping = False      # inside a line longer than MAX_LINE: drop bytes up to its newline
        self._expected: OrderedDict[str, None] = OrderedDict()

    def expect(self, tool_use: str) -> None:
        if not isinstance(tool_use, str) or not tool_use:
            return
        self._expected[tool_use] = None
        self._expected.move_to_end(tool_use)
        while len(self._expected) > MAX_EXPECTED:
            self._expected.popitem(last=False)

    def forget(self, tool_use: str) -> None:
        """The wait closed another way (the tool ran): stop watching that tool use."""
        self._expected.pop(tool_use, None)

    def _read(self) -> bytes:
        try:
            st = os.stat(self.path)
        except OSError:
            return b""
        if self._ino is not None and (st.st_ino != self._ino or st.st_size < self._offset):
            self._offset, self._partial, self._skipping = 0, b"", False   # replaced or truncated: start over
        self._ino = st.st_ino
        if st.st_size <= self._offset:
            return b""
        try:
            with open(self.path, "rb") as f:
                f.seek(self._offset)
                data = f.read(MAX_READ)
        except OSError:
            return b""
        self._offset += len(data)
        return data

    def _lines(self, data: bytes) -> list[bytes]:
        out = []
        buf = self._partial + data
        self._partial = b""
        while buf:
            nl = buf.find(b"\n")
            if nl < 0:
                if self._skipping or len(buf) > MAX_LINE:
                    self._skipping = True
                else:
                    self._partial = buf
                break
            line, buf = buf[:nl], buf[nl + 1:]
            if self._skipping:
                self._skipping = False
                continue
            if len(line) <= MAX_LINE:
                out.append(line)
        return out

    def poll(self) -> list[dict]:
        events: list[dict] = []
        lines = self._lines(self._read())   # read even with nothing expected: a result from before the wait is not its answer
        if not self._expected:
            return events
        for line in lines:
            for tool_use, stamp in _refused(line):
                if tool_use not in self._expected:
                    continue
                del self._expected[tool_use]
                events.append({"kind": "wait_end", "session": self.session, "seq": self._next_seq(),
                               "ts": _ms(stamp, self._clock()), "tool_use": tool_use})
        return events


def _refused(line: bytes) -> list[tuple[str, object]]:
    """``(tool_use_id, timestamp)`` of every errored ``tool_result`` block of one transcript line. Reads no text."""
    try:
        doc = json.loads(line)
    except (ValueError, UnicodeDecodeError):
        return []
    if not isinstance(doc, dict) or doc.get("type") != "user":
        return []
    msg = doc.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    if not isinstance(content, list):
        return []
    out = []
    for block in content:
        if (isinstance(block, dict) and block.get("type") == "tool_result" and block.get("is_error") is True
                and isinstance(block.get("tool_use_id"), str) and block["tool_use_id"]):
            out.append((block["tool_use_id"], doc.get("timestamp")))
    return out
