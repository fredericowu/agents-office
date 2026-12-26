"""Key custody for the receiving side (the hub). The emitter never imports this: it only needs the public key.

The private material is a 32 byte X-Wing seed per key. It goes to the OS keychain (``keyring``) when a real backend is
available, else a 0600 file; either way ``meta.json`` records which, plus when a key was retired. Rotation keeps the
retired key readable for ``GRACE_SECONDS`` (24 h) so batches sealed or spooled before the switch still open; after that
the seed is deleted. There is no escrow: a lost seed means those batches are gone.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from . import xwing
from .envelope import key_id_of

GRACE_SECONDS = 24 * 3600
SERVICE = "agents-office-seal"


class KeyUnavailable(Exception):
    """The current key's seed cannot be read (deleted file, locked or emptied keychain)."""


@dataclass(frozen=True)
class KeyInfo:
    key_id: str  # hex
    created: float
    retired_at: float | None
    where: str  # "keyring" | "file"


def _default_keyring() -> Any | None:
    try:
        import keyring
        from keyring.backends import fail
    except Exception:
        return None
    return None if isinstance(keyring.get_keyring(), fail.Keyring) else keyring


class KeyStore:
    def __init__(
        self,
        directory: str | os.PathLike,
        keyring_backend: Any | None = None,
        use_keyring: bool = True,
        clock: Callable[[], float] = time.time,
    ):
        self.dir = Path(directory)
        self._kr = keyring_backend if keyring_backend is not None else (_default_keyring() if use_keyring else None)
        self._clock = clock
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.dir, 0o700)

    # -- metadata ---------------------------------------------------------------------------------------------
    def _load(self) -> list[dict]:
        p = self.dir / "meta.json"
        return json.loads(p.read_text())["keys"] if p.is_file() else []

    def _save(self, keys: list[dict]) -> None:
        tmp = self.dir / "meta.json.tmp"
        tmp.write_text(json.dumps({"keys": keys}, indent=1))
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.dir / "meta.json")

    # -- seed storage -----------------------------------------------------------------------------------------
    def _put_seed(self, key_id: str, seed: bytes) -> str:
        if self._kr is not None:
            try:
                self._kr.set_password(SERVICE, key_id, seed.hex())
                return "keyring"
            except Exception:
                pass  # a locked or absent keychain falls back to the file, not to no key
        path = self.dir / f"{key_id}.seed"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(seed.hex())
        return "file"

    def _get_seed(self, entry: dict) -> bytes | None:
        try:
            if entry["where"] == "keyring":
                raw = self._kr.get_password(SERVICE, entry["key_id"]) if self._kr is not None else None
            else:
                raw = (self.dir / f"{entry['key_id']}.seed").read_text()
        except OSError:
            raw = None
        return bytes.fromhex(raw) if raw else None

    def _drop_seed(self, entry: dict) -> None:
        if entry["where"] == "keyring" and self._kr is not None:
            try:
                self._kr.delete_password(SERVICE, entry["key_id"])
            except Exception:
                pass
        (self.dir / f"{entry['key_id']}.seed").unlink(missing_ok=True)

    # -- public API -------------------------------------------------------------------------------------------
    def _expire(self, keys: list[dict]) -> list[dict]:
        now = self._clock()
        live = []
        for e in keys:
            if e["retired_at"] is not None and now - e["retired_at"] >= GRACE_SECONDS:
                self._drop_seed(e)
            else:
                live.append(e)
        return live

    def ensure(self) -> KeyInfo:
        """The current key, generated on first call (install time)."""
        keys = self._expire(self._load())
        cur = next((e for e in keys if e["retired_at"] is None), None)
        if cur is None:
            seed = os.urandom(xwing.SEED_LEN)
            key_id = key_id_of(xwing.public_key(seed)).hex()
            cur = {"key_id": key_id, "created": self._clock(), "retired_at": None, "where": self._put_seed(key_id, seed)}
            keys.append(cur)
        self._save(keys)
        return KeyInfo(**cur)

    def rotate(self) -> KeyInfo:
        """Retire the current key (kept 24 h) and generate a new one."""
        keys = self._load()
        for e in keys:
            if e["retired_at"] is None:
                e["retired_at"] = self._clock()
        self._save(keys)
        return self.ensure()

    def public_key(self) -> bytes:
        entry = self._current_entry()
        seed = self._get_seed(entry)
        if seed is None:
            raise KeyUnavailable(f"seed for key {entry['key_id']} is missing or the keychain is locked")
        return xwing.public_key(seed)

    def export_public(self, path: str | os.PathLike) -> bytes:
        """Write the public key where the emitter reads it; the seed is never written there."""
        pk = self.public_key()
        Path(path).write_bytes(pk)
        return pk

    def _current_entry(self) -> dict:
        self.ensure()
        return next(e for e in self._load() if e["retired_at"] is None)

    def seed_for(self, key_id: bytes) -> bytes | None:
        """The seed that opens batches sealed to ``key_id``: current, or retired within the grace window."""
        want = key_id.hex()
        keys = self._expire(self._load())
        self._save(keys)
        entry = next((e for e in keys if e["key_id"] == want), None)
        return self._get_seed(entry) if entry else None

    def keys(self) -> list[KeyInfo]:
        return [KeyInfo(**e) for e in self._load()]
