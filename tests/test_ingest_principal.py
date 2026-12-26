"""E9 (from the E6 freeze): ``IngestPrincipal`` names the token by ``token_id``, and ``KeyProvider.seed_for(principal, key_id)``
is the key seam; ``PrincipalKeys`` builds one ``seal.Receiver`` per principal on top of it."""
import dataclasses
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agents_office.ingest import PATH, IngestPrincipal, KeyProvider, PrincipalKeys, PushTarget, build_ingest_router
from agents_office.push import PushRegistry
from agents_office.seal import KeyStore, Sealer

A = IngestPrincipal("tenant-a", "ws", "install-1", "tok-1")
B = IngestPrincipal("tenant-b", "ws", "install-2", "tok-2")
SEALED = {"content-type": "application/octet-stream"}


def test_the_principal_is_frozen_hashable_and_names_the_token_id():
    assert [f.name for f in dataclasses.fields(IngestPrincipal)] == ["tenant", "workspace", "install", "token_id"]
    with pytest.raises(dataclasses.FrozenInstanceError):
        A.tenant = "x"
    assert {A: 1}[IngestPrincipal("tenant-a", "ws", "install-1", "tok-1")] == 1


def test_principal_keys_is_a_key_provider_with_one_receiver_per_principal():
    seen = []
    keys = PrincipalKeys(lambda p, kid: seen.append((p, kid)) or b"s" * 32)
    assert isinstance(keys, KeyProvider)
    ra = keys.receiver_for(A)
    assert keys.receiver_for(A) is ra and keys.receiver_for(B) is not ra
    assert keys.seed_for(A, b"k" * 8) == b"s" * 32 and seen == [(A, b"k" * 8)]
    assert PrincipalKeys().seed_for(A, b"k" * 8) is None


def test_principal_keys_keeps_the_most_recently_used_receivers():
    keys = PrincipalKeys(lambda p, kid: None, max_principals=2)
    ra = keys.receiver_for(A)
    keys.receiver_for(B)
    keys.receiver_for(A)                                  # A is the most recent now
    keys.receiver_for(IngestPrincipal("c", "ws", "i", "t"))
    assert keys.receiver_for(A) is ra and len(keys._receivers) == 2


def _client(tmp_path, seed_for):
    reg = PushRegistry()
    app = FastAPI()
    app.include_router(build_ingest_router(lambda p: PushTarget(reg.state_for((p.tenant, p.workspace))),
                                           type("Auth", (), {"authenticate": lambda self, t: {"ta": A, "tb": B}.get(t)})(),
                                           PrincipalKeys(seed_for)))
    return TestClient(app), reg


def _batch(sealer, n=1):
    return sealer.seal(json.dumps({"v": 1, "events": [
        {"kind": "prompt", "session": "s", "seq": i, "ts": 1_800_000_000_000 + i} for i in range(n)]}).encode())


def test_a_sealed_batch_opens_through_seed_for_and_replays_are_per_principal(tmp_path):
    store = KeyStore(tmp_path / "keys", use_keyring=False)
    store.ensure()
    asked = []

    def seed_for(principal, key_id):
        asked.append(principal)
        return store.seed_for(key_id) if principal.tenant == "tenant-a" else None

    client, reg = _client(tmp_path, seed_for)
    blob = _batch(Sealer(store.public_key()))
    r = client.post(PATH, content=blob, headers={**SEALED, "authorization": "Bearer ta"})
    assert r.status_code == 200 and r.json()["accepted"] == 1
    again = client.post(PATH, content=blob, headers={**SEALED, "authorization": "Bearer ta"})
    assert again.json()["duplicate_batch"] is True        # the receiver of A remembers the batch
    other = client.post(PATH, content=blob, headers={**SEALED, "authorization": "Bearer tb"})
    assert other.status_code == 400 and other.json() == {"error": "bad_seal"}   # B has no seed for that key
    assert set(asked) == {A, B} and reg.get(("tenant-b", "ws")) is None
