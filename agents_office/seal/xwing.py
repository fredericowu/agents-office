"""X-Wing hybrid KEM (X25519 + ML-KEM-768, SHA3-256 combiner), draft-connolly-cfrg-xwing-kem.

A 32 byte seed is the whole private key; the 1216 byte encapsulation key is ``pk_M || pk_X``. ML-KEM comes from
``cryptography>=47`` (no separate ML-KEM dependency).
"""
from __future__ import annotations

import hashlib

from cryptography.hazmat.primitives.asymmetric import mlkem, x25519
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

SEED_LEN = 32
PK_M_LEN = 1184
CT_M_LEN = 1088
PK_LEN = PK_M_LEN + 32
CT_LEN = CT_M_LEN + 32
LABEL = bytes.fromhex("5c2e2f2f5e5c")  # the 6 ASCII bytes  \.//^\


def _raw(pub: x25519.X25519PublicKey) -> bytes:
    return pub.public_bytes(Encoding.Raw, PublicFormat.Raw)


def _expand(seed: bytes) -> tuple[mlkem.MLKEM768PrivateKey, x25519.X25519PrivateKey]:
    if len(seed) != SEED_LEN:
        raise ValueError(f"X-Wing seed must be {SEED_LEN} bytes")
    expanded = hashlib.shake_256(seed).digest(96)
    return mlkem.MLKEM768PrivateKey.from_seed_bytes(expanded[:64]), x25519.X25519PrivateKey.from_private_bytes(
        expanded[64:]
    )


def _combine(ss_m: bytes, ss_x: bytes, ct_x: bytes, pk_x: bytes) -> bytes:
    return hashlib.sha3_256(ss_m + ss_x + ct_x + pk_x + LABEL).digest()


def public_key(seed: bytes) -> bytes:
    """The 1216 byte encapsulation key for ``seed``."""
    sk_m, sk_x = _expand(seed)
    return sk_m.public_key().public_bytes_raw() + _raw(sk_x.public_key())


def encapsulate(pk: bytes) -> tuple[bytes, bytes]:
    """Returns ``(shared_secret, ciphertext)`` for an encapsulation key; needs no private material."""
    if len(pk) != PK_LEN:
        raise ValueError(f"X-Wing public key must be {PK_LEN} bytes")
    pk_m, pk_x = pk[:PK_M_LEN], pk[PK_M_LEN:]
    ek_x = x25519.X25519PrivateKey.generate()
    ct_x = _raw(ek_x.public_key())
    ss_x = ek_x.exchange(x25519.X25519PublicKey.from_public_bytes(pk_x))
    ss_m, ct_m = mlkem.MLKEM768PublicKey.from_public_bytes(pk_m).encapsulate()
    return _combine(ss_m, ss_x, ct_x, pk_x), ct_m + ct_x


def decapsulate(seed: bytes, ct: bytes) -> bytes:
    if len(ct) != CT_LEN:
        raise ValueError(f"X-Wing ciphertext must be {CT_LEN} bytes")
    sk_m, sk_x = _expand(seed)
    ct_m, ct_x = ct[:CT_M_LEN], ct[CT_M_LEN:]
    ss_m = sk_m.decapsulate(ct_m)
    ss_x = sk_x.exchange(x25519.X25519PublicKey.from_public_bytes(ct_x))
    return _combine(ss_m, ss_x, ct_x, _raw(sk_x.public_key()))
