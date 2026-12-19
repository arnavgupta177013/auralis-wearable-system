"""Key management: key ring life cycle, binding, rotation, fail-closed loading and leakage (security/keys.py)."""

from __future__ import annotations

import base64
import json
import pickle
import sys

import pytest

from _store import FakeProtector
from auralis_backend.security import keys as K
from auralis_backend.security.keys import DpapiProtector, KeyManagementError, KeyRing, SecretKey

pytestmark = pytest.mark.filterwarnings("error")


@pytest.fixture
def ring_path(tmp_path):
    return tmp_path / "keys" / "key-ring.json"


def code(excinfo: pytest.ExceptionInfo[KeyManagementError]) -> str:
    return excinfo.value.code


def test_initialise_creates_one_active_key_per_purpose_and_never_replaces(ring_path):
    p = FakeProtector()
    ring = KeyRing.initialise(ring_path, p)
    assert set(ring.key_ids("database").values()) == {"active"}
    assert set(ring.key_ids("cursor").values()) == {"active"}
    db, cur = ring.active("database"), ring.active("cursor")
    assert len(db.material) == len(cur.material) == K.KEY_BYTES
    assert db.material != cur.material
    with pytest.raises(KeyManagementError) as e:
        KeyRing.initialise(ring_path, p)
    assert code(e) == K.KEY_RING_EXISTS
    again = KeyRing.load(ring_path, p)
    assert again.active("database").material == db.material
    assert again.by_id(db.key_id).material == db.material


def test_key_ring_file_holds_no_key_material(ring_path):
    p = FakeProtector()
    ring = KeyRing.initialise(ring_path, p)
    text = ring_path.read_bytes()
    for purpose in K.PURPOSES:
        material = ring.active(purpose).material
        assert material not in text
        assert material.hex().encode() not in text
        assert base64.b64encode(material) not in text


def test_missing_ring_and_unknown_key(ring_path):
    with pytest.raises(KeyManagementError) as e:
        KeyRing.load(ring_path, FakeProtector())
    assert code(e) == K.KEY_RING_MISSING
    ring = KeyRing.initialise(ring_path, FakeProtector())
    with pytest.raises(KeyManagementError) as e:
        ring.by_id("key_" + "0" * 24)
    assert code(e) == K.KEY_NOT_FOUND


def _doc(ring_path):
    return json.loads(ring_path.read_text(encoding="utf-8"))


def _write(ring_path, doc):
    ring_path.write_text(json.dumps(doc), encoding="utf-8")


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(format="other"),
        lambda d: d.update(version=2),
        lambda d: d.update(extra=1),
        lambda d: d.update(entries="x"),
        lambda d: d["entries"].append(dict(d["entries"][0])),  # duplicate key id
        lambda d: d["entries"][0].update(state="retired"),  # no active database key
        lambda d: d["entries"][0].update(key_id="not-a-key-id"),
        lambda d: d["entries"][0].update(purpose="other"),
        lambda d: d["entries"][0].update(protected="***not base64***"),
        lambda d: d["entries"][0].update(created_at=5),
        lambda d: d["entries"][0].pop("state"),
        lambda d: d["entries"].__setitem__(0, "x"),
    ],
)
def test_corrupted_rings_are_refused(ring_path, mutate):
    p = FakeProtector()
    KeyRing.initialise(ring_path, p)
    doc = _doc(ring_path)
    mutate(doc)
    _write(ring_path, doc)
    with pytest.raises(KeyManagementError) as e:
        KeyRing.load(ring_path, p)
    assert code(e) == K.KEY_RING_CORRUPTED


def test_two_pending_keys_are_refused(ring_path):
    p = FakeProtector()
    ring = KeyRing.initialise(ring_path, p)
    ring.begin_rotation("database")
    doc = _doc(ring_path)
    pending = next(e for e in doc["entries"] if e["state"] == "pending")
    doc["entries"].append(dict(pending, key_id="key_" + "a" * 24))
    _write(ring_path, doc)
    with pytest.raises(KeyManagementError) as e:
        KeyRing.load(ring_path, p)
    assert code(e) == K.KEY_RING_CORRUPTED


@pytest.mark.parametrize("content", [b"\xff\xfe not utf-8", b"{not json", b"[]", b" " * (K.MAX_KEY_RING_BYTES + 1)])
def test_unparseable_or_oversized_rings_are_refused(ring_path, content):
    KeyRing.initialise(ring_path, FakeProtector())
    ring_path.write_bytes(content)
    with pytest.raises(KeyManagementError) as e:
        KeyRing.load(ring_path, FakeProtector())
    assert code(e) == K.KEY_RING_CORRUPTED


def test_swapped_blobs_are_detected_by_the_binding(ring_path):
    """The purpose and key id inside the protected plaintext must match the clear entry."""
    p = FakeProtector()
    KeyRing.initialise(ring_path, p)
    doc = _doc(ring_path)
    a, b = doc["entries"]
    a["protected"], b["protected"] = b["protected"], a["protected"]
    _write(ring_path, doc)
    ring = KeyRing.load(ring_path, p)
    with pytest.raises(KeyManagementError) as e:
        ring.active("database")
    assert code(e) == K.KEY_RING_CORRUPTED


def test_swapped_blobs_of_the_same_purpose_are_detected_by_the_key_id(ring_path):
    """Two database keys have protected plaintexts of equal length, so only the key id binding tells them apart."""
    p = FakeProtector()
    ring = KeyRing.initialise(ring_path, p)
    active = ring.active("database")
    pending = ring.begin_rotation("database")
    doc = _doc(ring_path)
    by_id = {e["key_id"]: e for e in doc["entries"]}
    a, b = by_id[active.key_id], by_id[pending.key_id]
    a["protected"], b["protected"] = b["protected"], a["protected"]
    _write(ring_path, doc)
    reloaded = KeyRing.load(ring_path, p)
    for key_id in (active.key_id, pending.key_id):
        with pytest.raises(KeyManagementError) as e:
            reloaded.by_id(key_id)
        assert code(e) == K.KEY_RING_CORRUPTED


def test_a_truncated_protected_key_is_detected(ring_path):
    p = FakeProtector()
    KeyRing.initialise(ring_path, p)
    doc = _doc(ring_path)
    e0 = doc["entries"][0]
    plain = p.unprotect(base64.b64decode(e0["protected"]))
    e0["protected"] = base64.b64encode(p.protect(plain[:-1])).decode()
    _write(ring_path, doc)
    with pytest.raises(KeyManagementError) as e:
        KeyRing.load(ring_path, p).by_id(e0["key_id"])
    assert code(e) == K.KEY_RING_CORRUPTED


def test_another_protector_or_secret_fails_closed(ring_path):
    KeyRing.initialise(ring_path, FakeProtector(b"one"))
    other = FakeProtector(b"two")
    ring = KeyRing.load(ring_path, other)  # same protector name: the blobs themselves are refused
    with pytest.raises(KeyManagementError) as e:
        ring.active("database")
    assert code(e) == K.KEY_UNAVAILABLE
    doc = _doc(ring_path)
    doc["protector"] = "another_protector"
    _write(ring_path, doc)
    with pytest.raises(KeyManagementError) as e:
        KeyRing.load(ring_path, FakeProtector(b"one"))
    assert code(e) == K.KEY_UNAVAILABLE


def test_unavailable_protector_fails_closed(ring_path):
    with pytest.raises(KeyManagementError) as e:
        KeyRing.initialise(ring_path, FakeProtector(available=False))
    assert code(e) == K.KEY_PROTECTOR_UNAVAILABLE
    assert not ring_path.exists()


def test_rotation_complete_abandon_and_retired_keys(ring_path):
    p = FakeProtector()
    ring = KeyRing.initialise(ring_path, p)
    old = ring.active("database")
    new = ring.begin_rotation("database")
    assert ring.pending("database").material == new.material
    with pytest.raises(KeyManagementError) as e:
        ring.begin_rotation("database")
    assert code(e) == K.ROTATION_STATE_INVALID
    # the pending key is on disk before it is used anywhere
    assert KeyRing.load(ring_path, p).pending("database").key_id == new.key_id
    ring.complete_rotation("database")
    assert ring.active("database").key_id == new.key_id
    assert ring.key_ids("database") == {old.key_id: "retired", new.key_id: "active"}
    assert ring.pending("database") is None
    with pytest.raises(KeyManagementError) as e:
        ring.complete_rotation("database")
    assert code(e) == K.ROTATION_STATE_INVALID
    # retired keys still open old backups until nothing references them
    assert ring.by_id(old.key_id).material == old.material
    assert ring.drop_retired("database", {old.key_id}) == []
    assert ring.drop_retired("database", set()) == [old.key_id]
    assert KeyRing.load(ring_path, p).key_ids("database") == {new.key_id: "active"}
    # abandoning leaves the active key in place
    ring.begin_rotation("cursor")
    cursor = ring.active("cursor")
    ring.abandon_rotation("cursor")
    reloaded = KeyRing.load(ring_path, p)
    assert reloaded.pending("cursor") is None
    assert reloaded.active("cursor").material == cursor.material
    # the cursor purpose is independent of the database purpose
    assert reloaded.active("database").key_id == new.key_id


def test_an_in_memory_ring_without_an_active_key_refuses(ring_path):
    ring = KeyRing(ring_path, FakeProtector(), [])
    with pytest.raises(KeyManagementError) as e:
        ring.active("database")
    assert code(e) == K.KEY_RING_CORRUPTED


def test_secret_key_never_shows_its_material():
    material = bytes(range(32))
    k = SecretKey(material, "key_" + "1" * 24, "database")
    for text in (repr(k), str(k), f"{k}", f"{k!r}"):
        assert material.hex() not in text
        assert "redacted" in text
    with pytest.raises(TypeError):
        pickle.dumps(k)
    assert k.sql_literal() == f"\"x'{material.hex()}'\""
    assert k.raw_key_text() == f"x'{material.hex()}'"
    with pytest.raises(KeyManagementError) as e:
        SecretKey(b"short", "key_" + "1" * 24, "database")
    assert code(e) == K.KEY_RING_CORRUPTED


def test_errors_do_not_carry_key_material(ring_path):
    p = FakeProtector()
    ring = KeyRing.initialise(ring_path, p)
    material = ring.active("database").material
    doc = _doc(ring_path)
    doc["entries"][0]["state"] = "retired"
    _write(ring_path, doc)
    with pytest.raises(KeyManagementError) as e:
        KeyRing.load(ring_path, p)
    assert material.hex() not in str(e.value)
    assert material.hex() not in repr(e.value)


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI exists on Windows only")
def test_dpapi_protects_round_trips_and_binds_entropy(ring_path):
    """The real operating-system protector: a round trip works, the blob is not the plaintext, and another
    application entropy (another application of the same user) cannot unprotect it."""
    p = DpapiProtector()
    secret = b"synthetic-canary-" + bytes(range(16))
    blob = p.protect(secret)
    assert secret not in blob
    assert p.unprotect(blob) == secret
    with pytest.raises(KeyManagementError) as e:
        DpapiProtector(entropy=b"another-application").unprotect(blob)
    assert code(e) == K.KEY_UNAVAILABLE
    with pytest.raises(KeyManagementError) as e:
        p.unprotect(blob[:-1] + bytes([blob[-1] ^ 1]))
    assert code(e) == K.KEY_UNAVAILABLE
    ring = KeyRing.initialise(ring_path, p)
    assert KeyRing.load(ring_path, DpapiProtector()).active("database").material == ring.active("database").material


def test_dpapi_is_refused_off_windows(monkeypatch):
    monkeypatch.setattr(K.sys, "platform", "linux")
    with pytest.raises(KeyManagementError) as e:
        DpapiProtector()
    assert code(e) == K.KEY_PROTECTOR_UNAVAILABLE
