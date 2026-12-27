"""Write-only spool for the emitter, and the draining receiver on the hub side.

The emitter appends the very bytes it would have delivered (one file per sealed batch, created 0600 in a 0700 dir). It
can add files but, holding only the public key, cannot read one back. The hub drains the directory: every file is
authenticated and opened with the key store, duplicates (the same stream and seq delivered live and spooled) are
dropped, and files are applied in (stream, seq) order whatever order they were written or listed in.
"""
from __future__ import annotations

import hashlib
import os
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

from . import envelope
from .envelope import SealError
from .keys import KeyStore

SUFFIX = ".aos"


@dataclass(frozen=True)
class Opened:
    stream_id: bytes
    seq: int
    payload: bytes
    paths: tuple[Path, ...] = ()  # spool files carrying this batch; set by drain, removed by ack


class Sealer:
    """Emitter side: public key in, sealed bytes out. No private key, no key store."""

    def __init__(self, pk: bytes, stream_id: bytes | None = None, first_seq: int = 0):
        self._pk = pk
        self.stream_id = stream_id or envelope.new_stream_id()
        self._seq = first_seq

    def seal(self, payload: bytes) -> bytes:
        blob = envelope.seal(self._pk, self.stream_id, self._seq, payload)
        self._seq += 1
        return blob


_last_ns = 0


def _stamp() -> int:
    """The name's clock, strictly increasing within a process: Windows' clock ticks in ~16 ms steps, and batches written within one tick
    must still sort in the order they were written."""
    global _last_ns
    _last_ns = max(time.time_ns(), _last_ns + 1)
    return _last_ns


class Spool:
    def __init__(self, directory: str | os.PathLike):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)

    def write(self, blob: bytes) -> Path:
        name = f"{_stamp():020d}-{hashlib.sha3_256(blob).hexdigest()[:16]}{SUFFIX}"
        final, tmp = self.dir / name, self.dir / (name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(blob)
        for i in range(8):   # a reader never sees half a batch; Windows refuses the rename while a scanner or the drainer has the file open
            try:
                os.replace(tmp, final)
                break
            except PermissionError:
                if i == 7:
                    raise
                time.sleep(0.02 * (i + 1))
        return final

    def files(self) -> list[Path]:
        return sorted(self.dir.glob("*" + SUFFIX))


class Receiver:
    """Hub side: opens batches with the key store and refuses to apply the same (stream, seq) twice."""

    def __init__(self, keys: KeyStore, max_streams: int = 65536):
        self._keys = keys
        # Bounded to the max_streams most recently used streams: an emitter that seals one batch per process opens a
        # new stream per event, so an unbounded map grows for the life of the hub. An evicted stream is one that has
        # not delivered for max_streams newer streams, while a spooled copy of a timed-out post is re-sent by the next
        # hook's drain, so dropping its floor costs no dedupe in practice.
        self.max_streams = max_streams
        self._floor: OrderedDict[bytes, int] = OrderedDict()  # every seq below this was seen
        self._above: dict[bytes, set[int]] = {}

    def _seen(self, stream: bytes, seq: int) -> bool:
        return seq < self._floor.get(stream, 0) or seq in self._above.get(stream, ())

    def _mark(self, stream: bytes, seq: int) -> None:
        above = self._above.setdefault(stream, set())
        above.add(seq)
        floor = self._floor.get(stream, 0)
        while floor in above:  # compact the contiguous prefix so the set stays small
            above.discard(floor)
            floor += 1
        self._floor[stream] = floor
        self._floor.move_to_end(stream)
        while len(self._floor) > self.max_streams:
            evicted, _ = self._floor.popitem(last=False)
            self._above.pop(evicted, None)

    def peek(self, blob: bytes) -> Opened | None:
        """Open a batch without recording it. None means (stream, seq) was already acked; SealError means it is
        not ours, was tampered with, or carries an invalid ciphertext."""
        head = envelope.parse(blob)
        seed = self._keys.seed_for(head.key_id)
        if seed is None:
            raise SealError("no key for this batch (unknown or past the 24 h rotation grace)")
        head, payload = envelope.open_sealed(seed, blob)
        if self._seen(head.stream_id, head.seq):
            return None
        return Opened(head.stream_id, head.seq, payload)

    def accept(self, blob: bytes) -> Opened | None:
        """peek + ack, for a caller that applies the batch itself with nothing that can fail in between."""
        opened = self.peek(blob)
        if opened is not None:
            self.ack(opened)
        return opened

    def ack(self, opened: Opened) -> None:
        """Record a batch as applied and remove its spool files. Call only after it has really been applied."""
        self._mark(opened.stream_id, opened.seq)
        for path in opened.paths:
            path.unlink(missing_ok=True)

    def drain(self, spool: Spool) -> tuple[list[Opened], list[Path]]:
        """Open every spooled batch, ordered by (stream, seq), without recording or deleting the new ones: the caller
        applies each and then calls ack, so a crash or error in between leaves the batch in the spool. Files already
        applied (duplicates) are removed here. Returns (to apply, rejected files left in place)."""
        found: dict[tuple[bytes, int], Opened] = {}
        rejected: list[Path] = []
        for path in spool.files():
            try:
                opened = self.peek(path.read_bytes())
            except SealError:
                rejected.append(path)
                continue
            if opened is None:
                path.unlink(missing_ok=True)
                continue
            key = (opened.stream_id, opened.seq)
            prev = found.get(key)
            found[key] = Opened(opened.stream_id, opened.seq, opened.payload, (prev.paths if prev else ()) + (path,))
        return [found[k] for k in sorted(found)], rejected
