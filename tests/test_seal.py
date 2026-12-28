"""agents_office.seal: X-Wing vectors, the sealed batch, key custody and rotation, the write-only spool."""
import hashlib
import json
import os
import random
import stat
import sys
import types
from pathlib import Path

import pytest

from agents_office import seal
from agents_office.seal import envelope, xwing
from agents_office.seal import keys as keys_mod

VECTORS = json.loads((Path(__file__).parent / "fixtures" / "xwing_vectors.json").read_text())["vectors"]


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class FakeKeyring:
    def __init__(self, fail=False):
        self.items, self.fail = {}, fail

    def set_password(self, service, name, value):
        if self.fail:
            raise RuntimeError("keychain locked")
        self.items[(service, name)] = value

    def get_password(self, service, name):
        return self.items.get((service, name))

    def delete_password(self, service, name):
        if self.fail:
            raise RuntimeError("keychain locked")
        self.items.pop((service, name), None)


@pytest.fixture
def store(tmp_path):
    return seal.KeyStore(tmp_path / "keys", use_keyring=False)


# -- X-Wing known answers ----------------------------------------------------------------------------------------
@pytest.mark.parametrize("v", VECTORS)
def test_xwing_public_key_and_decapsulation_match_the_draft_vectors(v):
    seed = bytes.fromhex(v["seed"])
    assert xwing.public_key(seed) == bytes.fromhex(v["pk"])
    assert xwing.decapsulate(seed, bytes.fromhex(v["ct"])) == bytes.fromhex(v["ss"])


@pytest.mark.parametrize("v", VECTORS)
def test_xwing_combiner_binds_every_component_to_the_vector_secret(v):
    ct = bytes.fromhex(v["ct"])
    pk_x = bytes.fromhex(v["pk"])[xwing.PK_M_LEN :]
    ct_x = ct[xwing.CT_M_LEN :]
    assert xwing.LABEL == b"\\.//^\\"
    # a different ct_x or pk_x must change the secret: the combiner is not just ss_M || ss_X
    seed = bytes.fromhex(v["seed"])
    other = bytearray(ct)
    other[-1] ^= 1
    assert xwing.decapsulate(seed, bytes(other)) != bytes.fromhex(v["ss"])
    assert len(pk_x) == len(ct_x) == 32


def test_xwing_encapsulate_decapsulate_roundtrip_and_fresh_each_time():
    seed = os.urandom(32)
    pk = xwing.public_key(seed)
    ss1, ct1 = xwing.encapsulate(pk)
    ss2, ct2 = xwing.encapsulate(pk)
    assert xwing.decapsulate(seed, ct1) == ss1 and xwing.decapsulate(seed, ct2) == ss2
    assert ss1 != ss2 and ct1 != ct2
    assert (len(pk), len(ct1), len(ss1)) == (xwing.PK_LEN, xwing.CT_LEN, 32)


def test_xwing_rejects_wrong_lengths():
    with pytest.raises(ValueError):
        xwing.public_key(b"short")
    with pytest.raises(ValueError):
        xwing.encapsulate(b"x" * 10)
    with pytest.raises(ValueError):
        xwing.decapsulate(os.urandom(32), b"x" * 10)


# -- the sealed batch --------------------------------------------------------------------------------------------
def test_seal_open_roundtrip_with_exact_wire_layout():
    seed = os.urandom(32)
    pk, sid = xwing.public_key(seed), b"S" * 16
    blob = envelope.seal(pk, sid, 7, b"hello")
    assert blob[:4] == b"AOS1" and len(blob) == envelope.HEADER_LEN + 5 + 16
    head, payload = envelope.open_sealed(seed, blob)
    assert (head.stream_id, head.seq, head.key_id, payload) == (sid, 7, envelope.key_id_of(pk), b"hello")


def test_an_empty_payload_seals_and_opens():
    seed = os.urandom(32)
    blob = envelope.seal(xwing.public_key(seed), b"S" * 16, 0, b"")
    assert len(blob) == envelope.MIN_LEN
    assert envelope.open_sealed(seed, blob)[1] == b""


def test_the_payload_is_not_visible_in_the_blob():
    seed = os.urandom(32)
    blob = envelope.seal(xwing.public_key(seed), b"S" * 16, 0, b"PLAINTEXT-CANARY" * 4)
    assert b"PLAINTEXT-CANARY" not in blob


def test_every_header_and_body_byte_is_authenticated():
    seed = os.urandom(32)
    blob = envelope.seal(xwing.public_key(seed), b"S" * 16, 3, b"payload")
    for i in (envelope.HEADER_LEN - 1, envelope.HEADER_LEN, len(blob) - 1, 13, 29, 36, 200):
        bad = bytearray(blob)
        bad[i] ^= 1
        with pytest.raises(seal.SealError):
            envelope.open_sealed(seed, bytes(bad))


def test_a_batch_for_another_key_is_refused_by_name():
    a, b = os.urandom(32), os.urandom(32)
    blob = envelope.seal(xwing.public_key(a), b"S" * 16, 0, b"x")
    with pytest.raises(seal.SealError, match="different key"):
        envelope.open_sealed(b, blob)


def test_malformed_blobs_are_refused():
    seed = os.urandom(32)
    with pytest.raises(seal.SealError, match="too short"):
        envelope.parse(b"AOS1")
    blob = envelope.seal(xwing.public_key(seed), b"S" * 16, 0, b"x")
    with pytest.raises(seal.SealError, match="unknown batch format"):
        envelope.parse(b"XXXX" + blob[4:])
    with pytest.raises(seal.SealError, match="unknown batch format"):
        envelope.parse(blob[:4] + b"\x09" + blob[5:])


def test_seal_requires_a_16_byte_stream_id():
    with pytest.raises(ValueError):
        envelope.seal(xwing.public_key(os.urandom(32)), b"short", 0, b"x")


def test_golden_batch_from_a_fixed_seed_opens():
    """A batch sealed once and pinned: any change to the wire format, KDF or AEAD breaks this."""
    golden = json.loads((Path(__file__).parent / "fixtures" / "seal_golden.json").read_text())
    seed = bytes.fromhex(golden["seed"])
    head, payload = envelope.open_sealed(seed, bytes.fromhex(golden["blob"]))
    assert (head.stream_id.hex(), head.seq, payload) == (golden["stream_id"], golden["seq"], golden["payload"].encode())


# -- duplicates and reordering -----------------------------------------------------------------------------------
def test_sealer_numbers_batches_and_never_repeats_a_ciphertext(store):
    s = seal.Sealer(store.public_key())
    a, b = s.seal(b"same"), s.seal(b"same")
    assert a != b
    assert (envelope.parse(a).seq, envelope.parse(b).seq) == (0, 1)


def test_a_duplicate_batch_is_applied_once(store):
    rx = seal.Receiver(store)
    blob = seal.Sealer(store.public_key()).seal(b"once")
    first = rx.accept(blob)
    assert first.payload == b"once" and first.seq == 0
    assert rx.accept(blob) is None and rx.accept(blob) is None


def test_reordered_batches_all_apply_exactly_once_and_the_ledger_compacts(store):
    rx = seal.Receiver(store)
    s = seal.Sealer(store.public_key(), first_seq=0)
    blobs = [s.seal(f"b{i}".encode()) for i in range(20)]
    order = list(range(20))
    random.Random(7).shuffle(order)
    got = [rx.accept(blobs[i]).payload for i in order]
    assert sorted(got) == sorted(f"b{i}".encode() for i in range(20))
    assert all(rx.accept(b) is None for b in blobs)
    assert rx._floor[s.stream_id] == 20 and not rx._above[s.stream_id]  # compacted to a watermark


def test_a_gap_keeps_later_seqs_without_blocking_them(store):
    rx = seal.Receiver(store)
    s = seal.Sealer(store.public_key())
    b0, b1, b2 = s.seal(b"0"), s.seal(b"1"), s.seal(b"2")
    assert rx.accept(b2).payload == b"2"
    assert rx.accept(b0).payload == b"0"
    assert rx._floor[s.stream_id] == 1 and rx._above[s.stream_id] == {2}
    assert rx.accept(b1).payload == b"1" and rx._floor[s.stream_id] == 3


def test_streams_are_independent(store):
    rx = seal.Receiver(store)
    one, two = seal.Sealer(store.public_key()), seal.Sealer(store.public_key())
    assert rx.accept(one.seal(b"a")).seq == 0 and rx.accept(two.seal(b"b")).seq == 0


def test_the_replay_ledger_keeps_only_the_most_recent_streams(store):
    rx = seal.Receiver(store, max_streams=3)
    pk = store.public_key()
    sealers = [seal.Sealer(pk) for _ in range(5)]
    blobs = [s.seal(b"x") for s in sealers]   # one batch per stream, as the plugin's emitter sends
    for b in blobs:
        rx.accept(b)
    assert len(rx._floor) == 3 and len(rx._above) == 3   # bounded, not one entry per event for the hub's lifetime
    assert set(rx._floor) == {s.stream_id for s in sealers[2:]}
    assert all(rx.accept(b) is None for b in blobs[2:])   # the recent streams still refuse a re-send


def test_receiver_refuses_a_batch_with_no_key_and_a_tampered_one(store, tmp_path):
    rx = seal.Receiver(store)
    foreign = seal.KeyStore(tmp_path / "other", use_keyring=False)
    with pytest.raises(seal.SealError, match="no key"):
        rx.accept(seal.Sealer(foreign.public_key()).seal(b"x"))
    blob = bytearray(seal.Sealer(store.public_key()).seal(b"x"))
    blob[-1] ^= 1
    with pytest.raises(seal.SealError):
        rx.accept(bytes(blob))


# -- the spool ---------------------------------------------------------------------------------------------------
@pytest.mark.skipif(os.name == "nt", reason="mode bits mean nothing on Windows: the data dir's ACL guards the files")
def test_spool_holds_the_same_bytes_with_private_permissions(tmp_path, store):
    spool = seal.Spool(tmp_path / "spool")
    blob = seal.Sealer(store.public_key()).seal(b"x")
    path = spool.write(blob)
    assert path.read_bytes() == blob
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(spool.dir.stat().st_mode) == 0o700
    assert not list(spool.dir.glob("*.tmp"))


def test_drain_applies_in_stream_seq_order_dedupes_and_keeps_rejects(tmp_path, store):
    spool, rx = seal.Spool(tmp_path / "spool"), seal.Receiver(store)
    s = seal.Sealer(store.public_key())
    blobs = [s.seal(f"b{i}".encode()) for i in range(5)]
    for i in (3, 0, 4, 1, 1, 2):  # written out of order, one written twice
        spool.write(blobs[i])
    junk = spool.dir / ("0" * 20 + "-junk" + ".aos")
    junk.write_bytes(b"not a batch")
    applied, rejected = rx.drain(spool)
    assert [o.payload for o in applied] == [f"b{i}".encode() for i in range(5)]
    assert rejected == [junk] and len(spool.files()) == 7  # nothing is removed until the caller acks
    assert [len(o.paths) for o in applied] == [1, 2, 1, 1, 1]  # the batch written twice carries both files
    for o in applied:
        rx.ack(o)
    assert spool.files() == [junk]
    assert rx.drain(spool) == ([], [junk])


def test_a_batch_that_was_not_acked_stays_in_the_spool_and_drains_again(tmp_path, store):
    spool = seal.Spool(tmp_path / "spool")
    s = seal.Sealer(store.public_key())
    for i in range(2):
        spool.write(s.seal(f"b{i}".encode()))
    first, _ = seal.Receiver(store).drain(spool)
    assert len(first) == 2  # the applier "crashes" here: no ack
    restarted = seal.Receiver(store)
    again, _ = restarted.drain(spool)
    assert [o.payload for o in again] == [b"b0", b"b1"]
    restarted.ack(again[0])  # a failure after applying b0 only loses nothing for b1
    rest, _ = seal.Receiver(store).drain(spool)
    assert [o.payload for o in rest] == [b"b1"]


def test_a_crafted_low_order_ciphertext_is_rejected_and_does_not_abort_the_drain(tmp_path, store):
    spool, rx = seal.Spool(tmp_path / "spool"), seal.Receiver(store)
    s = seal.Sealer(store.public_key())
    evil = bytearray(s.seal(b"x"))
    evil[envelope.HEADER_LEN - 32 : envelope.HEADER_LEN] = b"\x00" * 32  # X25519 ct_x = low-order point
    with pytest.raises(seal.SealError, match="invalid key-agreement"):
        rx.accept(bytes(evil))
    bad = spool.write(bytes(evil))
    good = spool.write(s.seal(b"good"))
    applied, rejected = rx.drain(spool)
    assert [o.payload for o in applied] == [b"good"] and rejected == [bad] and good.exists()


def test_a_missing_seed_for_the_current_key_is_a_clear_error(store):
    info = store.ensure()
    (store.dir / f"{info.key_id}.seed").unlink()
    with pytest.raises(seal.KeyUnavailable, match="missing or the keychain is locked"):
        store.public_key()


def test_a_batch_delivered_live_and_also_spooled_applies_once(tmp_path, store):
    spool, rx = seal.Spool(tmp_path / "spool"), seal.Receiver(store)
    blob = seal.Sealer(store.public_key()).seal(b"live")
    assert rx.accept(blob).payload == b"live"
    spool.write(blob)
    assert rx.drain(spool) == ([], [])
    assert spool.files() == []


# -- key custody -------------------------------------------------------------------------------------------------
@pytest.mark.skipif(os.name == "nt", reason="mode bits mean nothing on Windows (the key store belongs to the hub, which is WSL there)")
def test_install_generates_one_key_in_a_0600_file(store):
    info = store.ensure()
    assert store.ensure() == info and info.where == "file"
    seed_file = store.dir / f"{info.key_id}.seed"
    assert stat.S_IMODE(seed_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(store.dir.stat().st_mode) == 0o700
    assert bytes.fromhex(info.key_id) == envelope.key_id_of(store.public_key())


def test_the_exported_public_key_carries_no_seed(store, tmp_path):
    info = store.ensure()
    seed = bytes.fromhex((store.dir / f"{info.key_id}.seed").read_text())
    out = tmp_path / "emitter" / "pub.key"
    out.parent.mkdir()
    pk = store.export_public(out)
    assert out.read_bytes() == pk and len(pk) == xwing.PK_LEN
    assert seed not in out.read_bytes()


def test_the_emitter_side_holds_no_private_key(store, tmp_path):
    """Sealer, Spool and envelope.seal are built from the public key alone and import no key custody."""
    pk = store.public_key()
    sealer = seal.Sealer(pk)
    seed = bytes.fromhex(next(store.dir.glob("*.seed")).read_text())
    spool = seal.Spool(tmp_path / "spool")
    spool.write(sealer.seal(b"x"))
    for held in (vars(sealer), vars(spool)):
        assert seed not in [v for v in held.values() if isinstance(v, bytes)]
    assert not any(seed in p.read_bytes() for p in spool.dir.iterdir())
    src = Path(envelope.__file__).read_text()
    assert "KeyStore" not in src and "decapsulate" not in src.split("def open_sealed")[0]


def test_seed_goes_to_the_keyring_when_one_is_available(tmp_path):
    kr = FakeKeyring()
    s = seal.KeyStore(tmp_path / "k", keyring_backend=kr)
    info = s.ensure()
    assert info.where == "keyring" and not list(s.dir.glob("*.seed"))
    blob = seal.Sealer(s.public_key()).seal(b"x")
    assert seal.Receiver(s).accept(blob).payload == b"x"


def test_a_locked_keychain_falls_back_to_the_file(tmp_path):
    s = seal.KeyStore(tmp_path / "k", keyring_backend=FakeKeyring(fail=True))
    assert s.ensure().where == "file"
    assert seal.Receiver(s).accept(seal.Sealer(s.public_key()).seal(b"x")).payload == b"x"


def test_a_keyring_entry_that_vanished_is_an_error_not_a_new_key(tmp_path):
    kr = FakeKeyring()
    s = seal.KeyStore(tmp_path / "k", keyring_backend=kr)
    info = s.ensure()
    blob = seal.Sealer(s.public_key()).seal(b"x")
    kr.items.clear()
    assert s.seed_for(bytes.fromhex(info.key_id)) is None
    with pytest.raises(seal.SealError, match="no key"):
        seal.Receiver(s).accept(blob)
    s2 = seal.KeyStore(tmp_path / "k", keyring_backend=None, use_keyring=False)
    assert s2.seed_for(bytes.fromhex(info.key_id)) is None  # no backend at all: still None, no crash


def test_a_missing_seed_file_reads_as_no_key(store):
    info = store.ensure()
    (store.dir / f"{info.key_id}.seed").unlink()
    assert store.seed_for(bytes.fromhex(info.key_id)) is None


def test_rotation_keeps_the_old_key_for_24h_then_destroys_it(tmp_path):
    clock = Clock()
    s = seal.KeyStore(tmp_path / "k", use_keyring=False, clock=clock)
    rx = seal.Receiver(s)
    old_info = s.ensure()
    old_blob = seal.Sealer(s.public_key()).seal(b"old")
    new_info = s.rotate()
    assert new_info.key_id != old_info.key_id
    new_blob = seal.Sealer(s.public_key()).seal(b"new")
    assert [k.retired_at is None for k in s.keys()] == [False, True]
    clock.t += seal.GRACE_SECONDS - 1
    assert rx.accept(old_blob).payload == b"old" and rx.accept(new_blob).payload == b"new"
    clock.t += 1
    other = seal.Receiver(s)
    with pytest.raises(seal.SealError, match="no key"):
        other.accept(old_blob)
    assert not (s.dir / f"{old_info.key_id}.seed").exists()
    assert other.accept(new_blob).payload == b"new"
    assert [k.key_id for k in s.keys()] == [new_info.key_id]


def test_expiring_a_keyring_key_deletes_it_from_the_keyring(tmp_path):
    clock, kr = Clock(), FakeKeyring()
    s = seal.KeyStore(tmp_path / "k", keyring_backend=kr, clock=clock)
    old = s.ensure()
    s.rotate()
    assert (keys_mod.SERVICE, old.key_id) in kr.items
    clock.t += seal.GRACE_SECONDS
    s.ensure()
    assert (keys_mod.SERVICE, old.key_id) not in kr.items


def test_expiring_with_a_failing_keychain_still_forgets_the_key(tmp_path):
    clock, kr = Clock(), FakeKeyring()
    s = seal.KeyStore(tmp_path / "k", keyring_backend=kr, clock=clock)
    s.ensure()
    s.rotate()
    kr.fail = True
    clock.t += seal.GRACE_SECONDS
    assert len(s.ensure() and s.keys()) == 1


def test_unknown_key_id_has_no_seed(store):
    store.ensure()
    assert store.seed_for(b"\x00" * 8) is None


# -- default keyring probing -------------------------------------------------------------------------------------
def _fake_keyring_modules(monkeypatch, backend_is_fail):
    pkg = types.ModuleType("keyring")
    fail = types.ModuleType("keyring.backends.fail")

    class FailKeyring:
        pass

    fail.Keyring = FailKeyring
    pkg.get_keyring = lambda: FailKeyring() if backend_is_fail else object()
    backends = types.ModuleType("keyring.backends")
    backends.fail = fail
    monkeypatch.setitem(sys.modules, "keyring", pkg)
    monkeypatch.setitem(sys.modules, "keyring.backends", backends)
    monkeypatch.setitem(sys.modules, "keyring.backends.fail", fail)
    return pkg


def test_default_keyring_is_used_only_when_a_real_backend_exists(monkeypatch):
    pkg = _fake_keyring_modules(monkeypatch, backend_is_fail=False)
    assert keys_mod._default_keyring() is pkg
    _fake_keyring_modules(monkeypatch, backend_is_fail=True)
    assert keys_mod._default_keyring() is None


def test_default_keyring_is_none_when_keyring_is_not_installed(monkeypatch):
    monkeypatch.setitem(sys.modules, "keyring", None)
    assert keys_mod._default_keyring() is None


def test_the_hash_of_the_public_key_is_the_key_id():
    pk = xwing.public_key(os.urandom(32))
    assert envelope.key_id_of(pk) == hashlib.sha3_256(pk).digest()[:8]
