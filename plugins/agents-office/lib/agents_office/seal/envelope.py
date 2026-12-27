"""The sealed batch: one X-Wing encapsulation per batch, ChaCha20-Poly1305 over the payload.

Wire format (version 1), every field fixed width, big endian::

    magic "AOS1" (4) | suite (1) | key_id (8) | stream_id (16) | seq (8) | xwing ct (1120) | AEAD(payload)

The header is the AEAD associated data, so a reordered, re-keyed or re-streamed batch fails to open. The AEAD key and
nonce are both derived (HKDF-SHA256) from the one-time KEM secret, so no nonce travels or repeats. The same bytes are
delivered to the hub or written to the spool.
"""
from __future__ import annotations

import hashlib
import os
import struct
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from . import xwing

MAGIC = b"AOS1"
SUITE = 1  # X-Wing + HKDF-SHA256 + ChaCha20-Poly1305
HEADER_LEN = 4 + 1 + 8 + 16 + 8 + xwing.CT_LEN
MIN_LEN = HEADER_LEN + 16  # an empty payload still carries the 16 byte tag
_INFO = b"agents-office/seal/v1"
_HEAD = struct.Struct(">4sB8s16sQ")


class SealError(Exception):
    """A batch that is malformed, addressed to another key, or fails authentication."""


@dataclass(frozen=True)
class Header:
    key_id: bytes
    stream_id: bytes
    seq: int
    kem_ct: bytes


def key_id_of(pk: bytes) -> bytes:
    """Public, stable name of a key: the first 8 bytes of SHA3-256 of the encapsulation key."""
    return hashlib.sha3_256(pk).digest()[:8]


def _aead(secret: bytes, header: bytes) -> tuple[ChaCha20Poly1305, bytes]:
    okm = HKDF(algorithm=hashes.SHA256(), length=44, salt=None, info=_INFO + header).derive(secret)
    return ChaCha20Poly1305(okm[:32]), okm[32:]


def seal(pk: bytes, stream_id: bytes, seq: int, payload: bytes) -> bytes:
    """Seal one batch to ``pk``. Holds no private key."""
    if len(stream_id) != 16:
        raise ValueError("stream_id must be 16 bytes")
    secret, kem_ct = xwing.encapsulate(pk)
    header = _HEAD.pack(MAGIC, SUITE, key_id_of(pk), stream_id, seq) + kem_ct
    aead, nonce = _aead(secret, header)
    return header + aead.encrypt(nonce, payload, header)


def parse(blob: bytes) -> Header:
    if len(blob) < MIN_LEN:
        raise SealError("batch too short")
    magic, suite, key_id, stream_id, seq = _HEAD.unpack_from(blob)
    if magic != MAGIC or suite != SUITE:
        raise SealError("unknown batch format")
    return Header(key_id, stream_id, seq, blob[_HEAD.size : HEADER_LEN])


def open_sealed(seed: bytes, blob: bytes) -> tuple[Header, bytes]:
    """Authenticate and decrypt a batch with the private seed. Raises SealError on any failure."""
    head = parse(blob)
    if head.key_id != key_id_of(xwing.public_key(seed)):
        raise SealError("batch sealed to a different key")
    header = blob[:HEADER_LEN]
    try:
        secret = xwing.decapsulate(seed, head.kem_ct)
    except ValueError:  # e.g. a low-order X25519 point in a crafted ciphertext
        raise SealError("batch has an invalid key-agreement ciphertext") from None
    aead, nonce = _aead(secret, header)
    try:
        return head, aead.decrypt(nonce, blob[HEADER_LEN:], header)
    except InvalidTag:
        raise SealError("batch failed authentication") from None


def new_stream_id() -> bytes:
    return os.urandom(16)
