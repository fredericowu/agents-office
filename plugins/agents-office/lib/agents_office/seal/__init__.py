"""Sealed event batches: X-Wing (X25519 + ML-KEM-768) key agreement, ChaCha20-Poly1305 payload, write-only spool."""
from .envelope import SealError, key_id_of, new_stream_id, open_sealed, seal
from .keys import GRACE_SECONDS, KeyInfo, KeyStore, KeyUnavailable
from .spool import Opened, Receiver, Sealer, Spool

__all__ = [
    "GRACE_SECONDS",
    "KeyInfo",
    "KeyStore",
    "KeyUnavailable",
    "Opened",
    "Receiver",
    "SealError",
    "Sealer",
    "Spool",
    "key_id_of",
    "new_stream_id",
    "open_sealed",
    "seal",
]
