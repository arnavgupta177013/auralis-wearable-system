"""The gateway store (persistence/store.py): fail-closed opening, identity and idempotency rules, sessions and
gaps, atomic batches, recovery after an unclean stop, backups, key rotation, retention and restore.

All records are synthetic (tests/_wire.py golden bodies over a SIMULATED link: origin ``simulated``)."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from auralis_ble import protocol as P
from sqlalchemy import func, select

import _wire as W
from _store import SIM, FakeProtector, Session, batch, device, make_store
from _synthetic import event_button_body
from auralis_backend.ble.compatibility import TransportKind
from auralis_backend.domain.common import DataOrigin
from auralis_backend.domain.sessions import DataGap, GapKind, RecordType
from auralis_backend.persistence import engine as E
from auralis_backend.persistence import migrate
from auralis_backend.persistence import store as ST
from auralis_backend.persistence.batches import IngestEnvelope
from auralis_backend.persistence.engine import StorageOpenError, open_encrypted
from auralis_backend.persistence.schema import change_log, records
from auralis_backend.persistence.store import (
    CapacityExceededError,
    RecoveryRequiredError,
    StorageConfig,
    StorageError,
    StorageState,
    TelemetryStore,
    restore_backup,
    write_checkpoint,
)
from auralis_backend.security.keys import KeyRing

PIN_PROFILE = W.Info().pin_profile.encode()  # appears in the stored identity: a plaintext marker for the canary


@pytest.fixture
def root(tmp_path) -> Path:
    return tmp_path / "store"


@pytest.fixture
def store(root):
    s = make_store(root)
    yield s
    s.close()


def reopen(root: Path, protector: FakeProtector | None = None, **config: object) -> TelemetryStore:
    return make_store(root, protector, **config)


def failing_open(root: Path, protector: FakeProtector | None = None) -> tuple[TelemetryStore, StorageError]:
    s = TelemetryStore(StorageConfig(root), protector or FakeProtector())
    with pytest.raises(StorageError) as e:
        s.open()
    return s, e.value


def stream(store: TelemetryStore, n: int = 5) -> tuple[Session, object]:
    ref = device(store)
    s = Session(ref)
    out = store.write_batch(batch(s.start(), s.windows(n)))
    return s, out


# ================================================================================================ opening
def test_a_new_store_is_created_encrypted_and_closes_cleanly(root):
    s = make_store(root)
    assert s.state is StorageState.HEALTHY
    assert s.schema_revision() == migrate.head_revision()
    meta = s.reader().metadata()
    assert {"created_at", "cursor_epoch", "feed_floor", "clean_shutdown"} <= set(meta)
    assert meta["clean_shutdown"] == "false"  # open: an unclean stop from here on is detectable
    assert sorted(p.name for p in root.iterdir()) == [
        "gateway.db",
        "gateway.db-shm",
        "gateway.db-wal",
        "gateway.lock",
        "keys",
    ]
    s.close()
    assert s.state is StorageState.CLOSED
    assert not (root / "gateway.db").read_bytes().startswith(b"SQLite format 3")
    again = reopen(root)
    assert again.reader().metadata()["clean_shutdown"] == "false"
    assert [e["kind"] for e in again.reader().storage_events()] == ["database_created"]
    again.close()


def test_a_database_without_its_key_ring_is_never_recreated(root):
    make_store(root).close()
    before = (root / "gateway.db").read_bytes()
    ring = root / "keys" / "key-ring.json"
    saved = ring.read_bytes()
    ring.unlink()
    s, err = failing_open(root)
    assert isinstance(err, RecoveryRequiredError)
    assert (err.code, s.state) == ("key_ring_missing", StorageState.RECOVERY_REQUIRED)
    assert (root / "gateway.db").read_bytes() == before
    assert not ring.exists()  # no new ring was made either
    ring.write_bytes(saved)  # restoring the ring recovers the store; the failed attempt left no lock behind
    reopen(root).close()


def test_journal_files_without_their_database_require_recovery(root):
    make_store(root).close()
    (root / "gateway.db").unlink()
    (root / "gateway.db-wal").write_bytes(b"\x00" * 32)
    _, err = failing_open(root)
    assert err.code == "database_missing_with_journal"
    assert not (root / "gateway.db").exists()


def test_a_missing_database_with_an_existing_ring_is_created_with_the_ring_keys(root):
    s = make_store(root)
    active = s._ring.active("database").key_id
    s.close()
    for p in root.glob("gateway.db*"):
        p.unlink()
    again = reopen(root)
    assert again._key.key_id == active
    again.close()


@pytest.mark.parametrize(
    ("damage", "expected_state", "expected_code"),
    [
        (
            lambda root: (root / "keys" / "key-ring.json").write_text("{", encoding="utf-8"),
            "recovery_required",
            "key_ring_corrupted",
        ),
        (None, "recovery_required", "key_unavailable"),  # another user's secret
    ],
)
def test_unusable_key_rings_fail_closed(root, damage, expected_state, expected_code):
    make_store(root).close()
    before = (root / "gateway.db").read_bytes()
    protector = FakeProtector()
    if damage is None:
        protector = FakeProtector(b"someone-else")
    else:
        damage(root)
    s, err = failing_open(root, protector)
    assert (s.state.value, err.code) == (expected_state, expected_code)
    assert (root / "gateway.db").read_bytes() == before


def test_an_unavailable_key_protector_makes_storage_unavailable(root):
    s, err = failing_open(root, FakeProtector(available=False))
    assert (s.state, err.code) == (StorageState.UNAVAILABLE, "key_protector_unavailable")
    assert not (root / "gateway.db").exists()


def test_another_stores_key_ring_is_rejected_and_nothing_is_rewritten(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    make_store(a).close()
    make_store(b).close()
    before = (a / "gateway.db").read_bytes()
    shutil.copyfile(b / "keys" / "key-ring.json", a / "keys" / "key-ring.json")
    s, err = failing_open(a)
    assert (s.state, err.code) == (StorageState.RECOVERY_REQUIRED, "key_rejected")
    assert (a / "gateway.db").read_bytes() == before


def test_one_process_at_a_time(root):
    first = make_store(root)
    s, err = failing_open(root)
    assert (s.state, err.code) == (StorageState.UNAVAILABLE, "storage_locked")
    first.close()
    reopen(root).close()


def test_unsafe_locations_are_refused():
    repo_dir = Path(__file__).resolve().parents[1] / "never-a-store"
    s, err = failing_open(repo_dir)
    assert (s.state, err.code) == (StorageState.UNAVAILABLE, "storage_dir_in_working_tree")
    assert not repo_dir.exists()


def test_a_damaged_database_requires_recovery_and_is_not_repaired(root):
    s = make_store(root)
    stream(s, 40)
    s.close()
    db = root / "gateway.db"
    data = bytearray(db.read_bytes())
    page = 4096
    assert len(data) >= 3 * page
    off = len(data) - page + 100  # inside the last page
    data[off : off + 16] = bytes(16)
    db.write_bytes(bytes(data))
    damaged = bytes(data)
    s2, err = failing_open(root)
    assert s2.state is StorageState.RECOVERY_REQUIRED
    assert err.code in ("integrity_check_failed", "key_rejected")
    assert db.read_bytes() == damaged


def test_a_schema_from_a_newer_release_is_refused(root):
    s = make_store(root)
    with s._tx() as conn:
        conn.exec_driver_sql("UPDATE alembic_version SET version_num = '0099_future'")
    s.close()
    s2, err = failing_open(root)
    assert (s2.state, err.code) == (StorageState.RECOVERY_REQUIRED, "schema_newer_than_code")


def test_tables_without_a_schema_revision_are_refused(root):
    s = make_store(root)
    with s._tx() as conn:
        conn.exec_driver_sql("DROP TABLE alembic_version")
    s.close()
    s2, err = failing_open(root)
    assert (s2.state, err.code) == (StorageState.RECOVERY_REQUIRED, "schema_unversioned")


def test_a_pending_migration_is_preceded_by_an_encrypted_backup(root, monkeypatch):
    make_store(root).close()
    head = migrate.head_revision()
    monkeypatch.setattr(migrate, "pending", lambda engine: ("0000_previous", head))
    monkeypatch.setattr(migrate, "upgrade_to_head", lambda engine: None)
    s = TelemetryStore(StorageConfig(root), FakeProtector())
    report = s.open()
    assert report.migrated_from == "0000_previous"
    assert report.backup_before_migration is not None
    assert [b["reason"] for b in s.list_backups()] == ["before_migration"]
    assert "migration_applied" in [e["kind"] for e in s.reader().storage_events()]
    s.close()


# ======================================================================================= identity rules
def test_records_are_stored_once_and_a_committed_batch_is_never_applied_twice(store):
    ref = device(store)
    s = Session(ref)
    env = (s.start(), s.windows(5))
    b = batch(*env)
    first = store.write_batch(b)
    assert (first.inserted, first.duplicates, first.conflicts, first.already_committed) == (6, 0, 0, False)
    assert first.first_change_seq is not None
    assert first.last_change_seq is not None
    # the acknowledgement was lost after the commit: the retry finds the batch and changes nothing
    retry = store.write_batch(b)
    assert retry.already_committed
    assert (retry.inserted, retry.duplicates) == (6, 0)
    assert retry.committed == []
    # the same records delivered again in a new batch are re-deliveries: counted, not stored
    again = store.write_batch(batch(*env))
    assert (again.inserted, again.duplicates) == (0, 6)
    rd = store.reader()
    assert rd.record_counts(origins=SIM) == {"session_start": 1, "inference": 5}
    c = rd.counters()
    assert (c["records_persisted"], c["records_duplicate"]) == (6, 6)
    assert rd.integrity_summary() == dict.fromkeys(rd.integrity_summary(), 0)


def test_a_different_content_under_a_known_key_is_kept_as_a_conflict(store):
    sess, _ = stream(store, 3)
    alt = sess.send(P.T_INFERENCE, W.inference_body(seq=2, window_end_ms=999_999))
    out = store.write_batch(batch(alt))
    assert (out.inserted, out.conflicts) == (1, 1)
    assert out.committed[0].is_conflict
    with store._tx() as conn:
        rows = conn.execute(
            select(records.c.id, records.c.is_conflict, records.c.conflict_of).where(records.c.device_seq == 2)
        ).all()
    first, second = sorted(rows)
    assert (first.is_conflict, first.conflict_of) == (False, None)
    assert (second.is_conflict, second.conflict_of) == (True, first.id)
    # the conflicting content delivered again is a duplicate of the conflict row
    assert store.write_batch(batch(alt)).duplicates == 1
    assert store.reader().counters()["records_conflict"] == 1


def test_gateway_derived_times_do_not_create_conflicts(store):
    """The same device record received at another instant has other receipt-bounded time estimates: still the
    same content (only device-reported fields are compared)."""
    sess, _ = stream(store, 1)
    sess.h.link.conn  # noqa: B018 - still connected
    sess.clock.now += timedelta(minutes=5)
    again = sess.send(P.T_INFERENCE, W.inference_body(seq=0, window_end_ms=5000))
    out = store.write_batch(batch(again))
    assert (out.inserted, out.duplicates, out.conflicts) == (0, 1, 0)


def test_origins_are_isolated_at_the_persistence_boundary(store):
    sim = device(store)
    sess = Session(sim)
    env = sess.start()
    physical = store.ensure_device(TransportKind.PHYSICAL_BLE, "peer-physical").ref
    wrong = IngestEnvelope(physical, DataOrigin.DEVICE_LIVE, env.records)
    out = store.write_batch(batch(wrong))
    assert (out.inserted, out.origin_violations) == (0, len(env.records))
    rd = store.reader()
    assert rd.record_counts(origins=frozenset(DataOrigin)) == {}
    assert rd.counters()["origin_violations"] == len(env.records)
    store.write_batch(batch(env))
    assert rd.record_counts(origins=SIM) == {"session_start": 1}
    assert rd.record_counts(origins=frozenset({DataOrigin.DEVICE_LIVE, DataOrigin.DEVICE_SYNTHETIC})) == {}
    with pytest.raises(ValueError, match="at least one origin"):
        rd.record_counts(origins=frozenset())
    # a record whose origin differs from its recording session's origin is refused too
    forged = env.records[0].model_copy(
        update={"provenance": env.records[0].provenance.model_copy(update={"origin": DataOrigin.DEVICE_LIVE})}
    )
    out = store.write_batch(batch(IngestEnvelope(sim, DataOrigin.SIMULATED, (forged,))))
    assert out.origin_violations == 1


# ============================================================================== sessions, connections, gaps
def test_connection_lifecycle_and_session_state(store):
    sess, _ = stream(store, 2)
    rd = store.reader()
    dev = sess.ref.device_id
    [conn] = rd.connections(dev)
    assert (conn["verdict"], conn["closed_at"]) == ("compatible", None)
    assert json.loads(conn["compatibility_json"])["verdict"] == "compatible"
    [ses] = rd.sessions(device_id=dev, origins=SIM)
    assert (ses["state"], ses["origin"], ses["local_utc_offset_minutes"]) == ("active", "simulated", 60)
    assert ses["model_identity"] == "D/stepc-1/" + format(W.MODEL_D_DIGEST, "08x")
    store.write_batch(batch(sess.stop("link_lost")))
    [conn] = rd.connections(dev)
    assert conn["close_cause"] == "link_lost"
    [ses] = rd.sessions(device_id=dev, origins=SIM)
    assert ses["state"] == "idle"
    assert rd.sessions(device_id=dev, origins=frozenset({DataOrigin.DEVICE_LIVE})) == []


def test_a_new_boot_closes_the_previous_session_and_late_records_are_kept(store):
    sess, _ = stream(store, 2)
    late = sess.windows(1)  # produced before the reboot, delivered after it
    store.write_batch(batch(sess.stop()))
    store.write_batch(batch(sess.start(info=W.Info(boot_id=0xB0071D02)), sess.windows(1, start=0)))
    rd = store.reader()
    first, second = rd.sessions(device_id=sess.ref.device_id, origins=SIM)
    assert first["boot_id"] == "b0071d01"
    assert second["boot_id"] == "b0071d02"
    assert first["state"] == "closed"
    assert first["termination_cause"] in ("device_rebooted", "superseded_by_new_boot")
    assert second["state"] == "active"
    out = store.write_batch(batch(late))
    assert out.inserted == 1
    [first, _] = rd.sessions(device_id=sess.ref.device_id, origins=SIM)
    assert first["late_records"] == 1
    assert first["state"] == "closed"
    assert rd.counters()["late_records"] == 1
    kinds = [
        r["kind"]
        for r in [dict(c.__dict__) for c in rd.changes(after=0, up_to=10**9, origins=SIM, device_id=None, limit=500)]
    ]
    assert kinds.count("session") == 3  # created, created, closed


def test_records_lost_before_a_reconnection_are_measured_at_session_start(store):
    """The device reports what it produced and what it knows it missed; whatever else is absent from storage was
    lost after sending (in transit or by the gateway before commit)."""
    sess, _ = stream(store, 5)  # seq 0..4 stored
    store.write_batch(batch(sess.stop()))
    # The device sent 5..9 (lost before commit), then missed 10..11 while disconnected; next is 12.
    sess.seq = 12
    env = sess.start(
        first_session=False, session_id=2, next_inference_seq=12, inference_missed=2, disconnected_ms=60_000
    )
    store.write_batch(batch(env))
    gaps = store.reader().device_gaps(sess.ref.device_id)
    unaccounted = [g for g in gaps if g["kind"] == GapKind.INFERENCE_SEQUENCE_GAP.value]
    assert [g["records_missing"] for g in unaccounted] == [5]
    assert "absent from storage" in json.loads(unaccounted[0]["payload_json"])["detail"]
    assert any(g["kind"] == GapKind.DEVICE_REPORTED_MISSED.value and g["records_missing"] == 2 for g in gaps)


def test_gaps_are_stored_once_by_id(store):
    sess, _ = stream(store, 1)
    env = sess.stop()
    gap_env = IngestEnvelope(sess.ref, DataOrigin.SIMULATED, gaps=(("gap_fixed_identifier_0001", _a_gap(sess)),))
    assert store.write_batch(batch(env, gap_env)).gaps_inserted == 1
    assert store.write_batch(batch(gap_env)).gaps_inserted == 0
    [g] = [g for g in store.reader().device_gaps(sess.ref.device_id) if g["gap_id"] == "gap_fixed_identifier_0001"]
    assert g["recording_session_pk"] is not None


def _a_gap(sess: Session):
    return DataGap(
        kind=GapKind.GATEWAY_INGESTION_LOSS,
        boot_id="b0071d01",
        boot_generation=0,
        connection_id=None,
        records_missing=3,
        detected_at=datetime(2026, 12, 1, 12, 5, tzinfo=UTC),
        detail="synthetic loss",
    )


def test_a_gap_before_any_session_takes_the_envelope_origin(store):
    ref = device(store)
    gap = _a_gap(None)  # type: ignore[arg-type]
    store.write_batch(batch(IngestEnvelope(ref, DataOrigin.SIMULATED, gaps=(("gap_orphan_000000000001", gap),))))
    [g] = store.reader().device_gaps(ref.device_id)
    assert g["recording_session_pk"] is None
    [row] = store.reader().changes(after=0, up_to=10**9, origins=SIM, device_id=ref.device_id, limit=10)
    assert (row.kind, row.origin) == ("gap", "simulated")


@pytest.mark.parametrize(
    ("last", "wraps", "t", "expected"),
    [
        (None, 0, 5, (5, 0, 5)),
        (1000, 0, 2000, (2000, 0, 2000)),
        (2000, 0, 1000, (1000, 0, 2000)),  # a late record within the same lap
        (0xFFFFFF00, 0, 0x10, ((1 << 32) + 0x10, 1, 0x10)),  # wraparound
        (0x10, 1, 0xFFFFFF00, (0xFFFFFF00, 1, 0x10)),  # a record from before the newest wrap
    ],
)
def test_device_time_is_unwrapped_monotonically(last, wraps, t, expected):
    row = SimpleNamespace(last_device_ms=last, device_ms_wraps=wraps)
    assert ST._EnvelopeWriter._unwrap(row, t) == expected  # type: ignore[arg-type]


# ============================================================================================ atomicity
def test_a_batch_that_fails_half_way_leaves_no_trace(store, monkeypatch):
    sess = Session(device(store))
    env = (sess.start(), sess.windows(3))
    stop = sess.stop()
    real = ST._EnvelopeWriter._connection_event

    def fail_at_close(self, ev):
        if ev.kind == "closed":
            raise RuntimeError("injected failure inside the transaction")
        return real(self, ev)

    monkeypatch.setattr(ST._EnvelopeWriter, "_connection_event", fail_at_close)
    b = batch(*env, stop)
    with pytest.raises(RuntimeError, match="injected"):
        store.write_batch(b)
    rd = store.reader()
    assert rd.record_counts(origins=SIM) == {}
    assert rd.max_change_seq() == 0
    assert rd.connections(sess.ref.device_id) == []
    assert rd.counters()["records_persisted"] == 0
    monkeypatch.setattr(ST._EnvelopeWriter, "_connection_event", real)
    out = store.write_batch(b)  # the same batch id commits now, completely
    assert (out.already_committed, out.inserted) == (False, 4)


def test_change_sequence_follows_commit_order_and_announces_every_row(store):
    sess, first = stream(store, 3)
    second = store.write_batch(batch(sess.windows(2)))
    assert first.last_change_seq < second.first_change_seq
    rows = store.reader().changes(after=0, up_to=10**9, origins=SIM, device_id=None, limit=100)
    seqs = [r.change_seq for r in rows]
    assert seqs == sorted(seqs) == list(range(1, len(seqs) + 1))
    assert all(r.payload_json for r in rows if r.kind == "record")
    assert [c.change_seq for c in second.committed] == seqs[-2:]
    assert store.reader().integrity_summary() == dict.fromkeys(store.reader().integrity_summary(), 0)


# ================================================================================== restart and recovery
def test_boot_history_and_identity_are_restored_after_a_restart(root):
    s = make_store(root)
    sess, _ = stream(s, 4)
    s.close()
    s2 = reopen(root)
    reg = s2.ensure_device(TransportKind.SIMULATED, "peer-synthetic-01")
    assert reg.ref == sess.ref
    assert reg.last_identity is not None
    assert reg.last_identity.boot_id == "b0071d01"
    [boot] = reg.boots
    assert (boot.boot_id, boot.had_session, boot.inference_floor) == ("b0071d01", True, 4)
    s2.close()


def test_an_unclean_stop_is_detected_and_open_connections_are_closed(root):
    s = make_store(root)
    sess, _ = stream(s, 2)
    s._dispose()  # the process ended without close()
    s._lock.release()
    s2 = TelemetryStore(StorageConfig(root), FakeProtector())
    report = s2.open()
    assert report.unclean_shutdown
    assert report.connections_closed_at_recovery == 1
    rd = s2.reader()
    [conn] = rd.connections(sess.ref.device_id)
    assert conn["close_cause"] == "gateway_unclean_shutdown"
    [ses] = rd.sessions(device_id=sess.ref.device_id, origins=SIM)
    assert ses["state"] == "idle"
    assert rd.counters()["recoveries"] == 1
    assert "unclean_shutdown_detected" in [e["kind"] for e in rd.storage_events()]
    s2.close()
    s3 = TelemetryStore(StorageConfig(root), FakeProtector())
    assert not s3.open().unclean_shutdown
    s3.close()


def test_a_clean_close_records_the_shutdown_cause(root):
    s = make_store(root)
    sess, _ = stream(s, 1)
    s.close()
    s2 = reopen(root)
    [conn] = s2.reader().connections(sess.ref.device_id)
    assert conn["close_cause"] == "gateway_shutdown"
    s2.close()


# ================================================================================== backups and keys
def test_backups_are_encrypted_verified_and_rotated(root):
    s = make_store(root, backup_count=2)
    stream(s, 3)
    names = [s.backup(reason=f"r{i}").name for i in range(3)]
    kept = [b["name"] for b in s.list_backups()]
    assert kept == names[1:]
    for name in kept:
        data = (root / "backups" / f"{name}.db").read_bytes()
        assert not data.startswith(b"SQLite format 3")
        assert PIN_PROFILE not in data
        assert ST.verify_database_file(root / "backups" / f"{name}.db", s._key) == migrate.head_revision()
        manifest = json.loads((root / "backups" / f"{name}.json").read_text(encoding="utf-8"))
        assert manifest["key_id"] == s._key.key_id
        assert set(manifest) == {
            "format",
            "version",
            "name",
            "created_at",
            "reason",
            "key_id",
            "schema_revision",
            "sha256",
            "bytes",
        }
    # positive control: the marker is in the data, so its absence from the files means encryption
    assert (
        s.ensure_device(TransportKind.SIMULATED, "peer-synthetic-01").last_identity.pin_profile.encode() == PIN_PROFILE
    )
    assert PIN_PROFILE not in (root / "gateway.db").read_bytes()
    s.close()


def test_a_damaged_copy_fails_verification(root, tmp_path):
    """Wherever the damage is: in the first page or a page of the schema, which already opening the copy reads, or
    behind them, where only the integrity checks find it."""
    s = make_store(root)
    stream(s, 1)
    info = s.backup()
    damaged = tmp_path / "damaged.db"
    whole = info.path.read_bytes()
    page = 4096
    assert len(whole) % page == 0
    try:
        for at in range(page // 2, len(whole), page):
            data = bytearray(whole)
            data[at] ^= 0xFF
            damaged.write_bytes(bytes(data))
            with pytest.raises(ST.StorageError) as e:
                ST.verify_database_file(damaged, s._key)
            assert e.value.code == "backup_verification_failed", at // page
    finally:
        s.close()


def test_database_key_rotation_re_encrypts_and_keeps_backups_openable(root):
    s = make_store(root)
    stream(s, 3)
    old_key = s._key
    old_backup = s.backup()
    new_id = s.rotate_database_key()
    assert new_id != old_key.key_id
    assert s.reader().record_counts(origins=SIM) == {"session_start": 1, "inference": 3}
    s.close()
    with pytest.raises(StorageOpenError):
        open_encrypted(root / "gateway.db", old_key)
    ring = KeyRing.load(root / "keys" / "key-ring.json", FakeProtector())
    assert ring.key_ids("database")[old_key.key_id] == "retired"  # still needed by the backup
    assert ST.verify_database_file(old_backup.path, ring.by_id(old_key.key_id))
    again = reopen(root)
    assert again.reader().record_counts(origins=SIM)["inference"] == 3
    assert "database_key_rotated" in [e["kind"] for e in again.reader().storage_events()]
    again.close()


def test_an_interrupted_rotation_is_abandoned_before_the_rekey(root):
    s = make_store(root)
    active = s._key.key_id
    s._ring.begin_rotation("database")  # crash right after the pending key was written
    s.close()
    s2 = TelemetryStore(StorageConfig(root), FakeProtector())
    report = s2.open()
    assert report.rotation_abandoned
    assert not report.rotation_completed
    assert s2._key.key_id == active
    assert s2._ring.pending("database") is None
    s2.close()


def test_an_interrupted_rotation_is_completed_after_the_rekey(root):
    s = make_store(root)
    stream(s, 2)
    new = s._ring.begin_rotation("database")
    raw = s._writer.raw_connection()
    raw.driver_connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    raw.driver_connection.execute(f"PRAGMA rekey = {new.sql_literal()}")
    raw.close()
    s._dispose()  # crash before the ring was updated
    s._lock.release()
    s2 = TelemetryStore(StorageConfig(root), FakeProtector())
    report = s2.open()
    assert report.rotation_completed
    assert s2._key.key_id == new.key_id
    assert s2.reader().record_counts(origins=SIM)["inference"] == 2
    assert "key_rotation_completed_at_open" in [e["kind"] for e in s2.reader().storage_events()]
    s2.close()


def test_cursor_key_rotation_changes_the_epoch(store):
    before_key = store.cursor_key().material
    before = store.reader().metadata()["cursor_epoch"]
    store.rotate_cursor_key()
    assert store.cursor_key().material != before_key
    assert store.reader().metadata()["cursor_epoch"] != before
    assert list(store._ring.key_ids("cursor").values()) == ["active"]


def test_backups_and_key_rotations_are_logged_without_key_material(root, caplog):
    s = make_store(root)
    stream(s, 1)
    with caplog.at_level("INFO", logger="auralis_backend.persistence"):
        info = s.backup(reason="on_request")
        s.rotate_database_key()
        s.rotate_cursor_key()
    events = [(r.getMessage(), r.fields) for r in caplog.records]
    assert events == [
        ("storage.backup_written", {"reason": "on_request", "bytes": info.bytes, "schema": info.schema_revision}),
        ("storage.key_rotated", {"purpose": "database"}),
        ("storage.key_rotated", {"purpose": "cursor"}),
    ]
    secrets_ = [s._key.material.hex(), s.cursor_key().material.hex(), s._key.key_id]
    s.close()
    text = repr([r.__dict__ for r in caplog.records])
    assert not any(x in text for x in secrets_)


# ======================================================================== retention, deletion, capacity
def test_deleting_sessions_leaves_tombstones_and_raises_the_feed_floor(store):
    sess, _ = stream(store, 3)
    store.write_batch(batch(sess.stop()))
    rd = store.reader()
    [ses] = rd.sessions(device_id=sess.ref.device_id, origins=SIM)
    top = rd.max_change_seq()
    counts = store.delete_sessions([ses["session_id"], "ses_unknown"], reason="deletion_request")
    assert counts == {"sessions": 1, "records": 4, "gaps": 0, "annotations": 0}
    assert rd.record_counts(origins=SIM) == {}
    rows = rd.changes(after=0, up_to=10**9, origins=SIM, device_id=None, limit=50)
    assert [(r.kind, r.entity_ref) for r in rows] == [("tombstone", ses["session_id"])]
    assert rows[0].change_seq > top
    assert int(rd.metadata()["feed_floor"]) >= top - 1
    with store._tx() as conn:
        audit = conn.exec_driver_sql("SELECT reason, sessions_deleted, records_deleted FROM deletion_audit").all()
    assert [tuple(a) for a in audit] == [("deletion_request", 1, 4)]


def test_retention_deletes_old_sessions_without_an_open_connection(store):
    sess, _ = stream(store, 1)
    store.write_batch(batch(sess.stop()))
    store.write_batch(batch(sess.start(info=W.Info(boot_id=0xB0071D02)), sess.windows(1, start=0)))
    cutoff = datetime(2027, 1, 1, tzinfo=UTC)
    assert store.apply_retention(datetime(2020, 1, 1, tzinfo=UTC))["sessions"] == 0  # nothing that old
    counts = store.apply_retention(cutoff)
    assert counts["sessions"] == 1  # the closed first boot; the active second one is kept
    [remaining] = store.reader().sessions(device_id=sess.ref.device_id, origins=SIM)
    assert (remaining["boot_id"], remaining["state"]) == ("b0071d02", "active")
    store.write_batch(batch(sess.stop()))  # now idle: its device may never return
    assert store.reader().sessions(device_id=sess.ref.device_id, origins=SIM)[0]["state"] == "idle"
    assert store.apply_retention(cutoff)["sessions"] == 1
    assert store.reader().sessions(device_id=sess.ref.device_id, origins=SIM) == []
    # the boot history survives retention: reconstruction after a restart still knows both boots
    assert {b.boot_id for b in store.ensure_device(TransportKind.SIMULATED, "peer-synthetic-01").boots} == {
        "b0071d01",
        "b0071d02",
    }


def test_capacity_limits_refuse_writes(root, monkeypatch):
    s = make_store(root, max_database_bytes=1)
    with pytest.raises(CapacityExceededError) as e:
        s.check_capacity()
    assert e.value.code == "database_size_limit"
    s.close()
    s = reopen(root, min_free_bytes=1 << 62)
    with pytest.raises(CapacityExceededError) as e:
        s.check_capacity()
    assert e.value.code == "disk_space_low"
    s.close()


# =============================================================================================== restore
def test_restore_replaces_the_database_with_a_verified_backup(root):
    s = make_store(root)
    stream(s, 2)
    info = s.backup()
    epoch = s.reader().metadata()["cursor_epoch"]
    sess2 = Session(device(s, "peer-synthetic-02"))
    s.write_batch(batch(sess2.start(), sess2.windows(4)))  # after the backup: not in it
    with pytest.raises(StorageError) as e:
        restore_backup(StorageConfig(root), FakeProtector(), info.name)
    assert e.value.code == "storage_locked"
    s.close()
    out = restore_backup(StorageConfig(root), FakeProtector(), info.name)
    assert out["restored"] == info.name
    assert out["replaced"]
    assert (root / out["replaced"]).exists()  # the replaced database is kept
    r = reopen(root)
    rd = r.reader()
    assert rd.record_counts(origins=SIM) == {"session_start": 1, "inference": 2}
    assert rd.metadata()["cursor_epoch"] != epoch  # issued cursors expire
    assert "backup_restored" in [ev["kind"] for ev in rd.storage_events()]
    # The backup was taken while the first device's connection was open: what followed is not in the restored
    # store, so that connection's tail is marked uncertain (a possible loss, count unknown), never complete.
    [ses] = rd.sessions(device_id=device(r).device_id, origins=SIM)
    assert ses["state"] == "idle"
    [gap] = rd.session_gaps(ses["session_id"], origins=SIM)
    assert (gap["kind"], gap["records_missing"]) == (GapKind.GATEWAY_INTERRUPTED.value, None)
    assert "restored backup" in json.loads(gap["payload_json"])["detail"]
    r.close()


def test_restore_re_encrypts_a_backup_made_under_a_retired_key(root):
    s = make_store(root)
    stream(s, 1)
    info = s.backup()
    s.rotate_database_key()
    active = s._key.key_id
    s.close()
    restore_backup(StorageConfig(root), FakeProtector(), info.name)
    r = reopen(root)
    assert r._key.key_id == active
    assert r.reader().record_counts(origins=SIM)["inference"] == 1
    r.close()


@pytest.mark.parametrize("damage", ["missing", "manifest", "not_json", "not_object", "sha", "key"])
def test_restore_refuses_unusable_backups(root, damage):
    s = make_store(root)
    stream(s, 1)
    info = s.backup()
    s.close()
    manifest = root / "backups" / f"{info.name}.json"
    doc = json.loads(manifest.read_text(encoding="utf-8"))
    name = info.name
    text = None
    if damage == "missing":
        name = "backup-20261201T120000000000Z-abcdef"  # well-formed, absent
    elif damage == "manifest":
        doc["format"] = "other"
    elif damage == "not_json":
        text = "{not json"
    elif damage == "not_object":
        text = "[1, 2]"
    elif damage == "sha":
        doc["sha256"] = "0" * 64
    else:
        doc["key_id"] = "key_" + "f" * 24
    manifest.write_text(text if text is not None else json.dumps(doc), encoding="utf-8")
    before = (root / "gateway.db").read_bytes()
    with pytest.raises(Exception) as e:  # noqa: PT011 - StorageError or KeyManagementError, both with a code
        restore_backup(StorageConfig(root), FakeProtector(), name)
    assert (
        e.value.code
        in {
            "missing": {"backup_not_found"},
            "manifest": {"backup_manifest_invalid"},
            "not_json": {"backup_manifest_invalid"},
            "not_object": {"backup_manifest_invalid"},
            "sha": {"backup_corrupted"},
            "key": {"key_not_found"},
        }[damage]
    )
    assert (root / "gateway.db").read_bytes() == before


# ============================================================================================ checkpoints
def test_consumer_checkpoints_only_move_forward(store):
    write_checkpoint(store, "consumer-a", "0" * 32, 5)
    write_checkpoint(store, "consumer-a", "0" * 32, 3)
    assert store.reader().checkpoint("consumer-a", "0" * 32) == 5
    write_checkpoint(store, "consumer-a", "0" * 32, 9)
    assert store.reader().checkpoint("consumer-a", "0" * 32) == 9
    assert store.reader().checkpoint("consumer-b", "0" * 32) is None


def test_operations_on_a_closed_store_are_refused(root):
    s = make_store(root)
    s.close()
    for op in (s.reader, lambda: s.write_batch(batch()), s.backup, s.cursor_key):
        with pytest.raises(StorageError) as e:
            op()
        assert e.value.code == "storage_not_open"
    s.mark_degraded("x")  # no effect on a closed store
    assert s.state is StorageState.CLOSED


def test_degraded_and_healthy_marks(store):
    store.mark_degraded("storage_operational_error")
    assert (store.state, store.state_code) == (StorageState.DEGRADED, "storage_operational_error")
    store.mark_healthy()
    assert (store.state, store.state_code) == (StorageState.HEALTHY, "healthy")


def test_change_rows_reference_existing_entities(store):
    stream(store, 2)
    with store._tx() as conn:
        n = conn.execute(select(func.count()).select_from(change_log)).scalar_one()
    assert n == 4  # session + 3 records


@pytest.mark.parametrize(
    "name",
    ["../gateway", "..\\gateway", "backup-x", "gateway", "backup-20261201T120000000000Z-ABCDEF", "/abs/backup", ""],
)
def test_restore_refuses_names_that_are_not_backup_names(root, name):
    """A backup name never becomes a path outside the backup directory: anything not shaped like a name the store
    writes is refused before a file is touched."""
    s = make_store(root)
    stream(s, 1)
    s.close()
    before = (root / "gateway.db").read_bytes()
    with pytest.raises(ST.StorageError) as e:
        restore_backup(StorageConfig(root), FakeProtector(), name)
    assert e.value.code == "backup_not_found"
    assert (root / "gateway.db").read_bytes() == before


def test_a_consistent_backup_outside_the_backup_directory_is_not_restored(root):
    """A planted copy of a real backup outside ``backups/``, with a manifest naming it, matches its manifest in
    every respect: only the name check stops ``../escaped`` from being restored."""
    s = make_store(root)
    stream(s, 1)
    info = s.backup()
    s.close()
    manifest = json.loads((root / "backups" / f"{info.name}.json").read_text(encoding="utf-8"))
    manifest["name"] = "../escaped"
    (root / "escaped.json").write_text(json.dumps(manifest), encoding="utf-8")
    shutil.copyfile(info.path, root / "escaped.db")
    before = (root / "gateway.db").read_bytes()
    with pytest.raises(ST.StorageError) as e:
        restore_backup(StorageConfig(root), FakeProtector(), "../escaped")
    assert e.value.code == "backup_not_found"
    assert (root / "gateway.db").read_bytes() == before
    # Refused before anything moved: nothing set aside, no restore recorded as in progress.
    assert not (root / ST.REPLACED_DIR).exists()
    assert not (root / ST.RESTORE_INTENT).exists()
    assert not (root / "gateway.db.restoring").exists()


def test_an_insert_without_a_primary_key_is_an_internal_error():
    assert ST._pk((7,)) == 7
    with pytest.raises(ST.StorageError) as e:
        ST._pk(None)
    assert e.value.code == "storage_internal_error"


def test_backup_names_match_the_restore_pattern(root):
    s = make_store(root)
    names = [s.backup().name for _ in range(2)]
    s.close()
    assert all(ST.BACKUP_NAME.fullmatch(n) for n in names)


def test_a_restore_that_fails_while_preparing_leaves_the_database(root, monkeypatch):
    s = make_store(root)
    stream(s, 1)
    info = s.backup()
    s.close()
    before = (root / "gateway.db").read_bytes()

    def broken(*_a, **_k):
        raise ST.DRIVER_ERRORS[0]("injected")

    monkeypatch.setattr(ST, "_prepare_restored_copy", broken)
    with pytest.raises(ST.StorageError) as e:
        restore_backup(StorageConfig(root), FakeProtector(), info.name)
    assert e.value.code == "restore_failed"
    assert (root / "gateway.db").read_bytes() == before


# ================================================================================== session boundaries
def _causes(store: TelemetryStore, sess: Session) -> list[tuple[int, str, str | None]]:
    return [
        (s["boot_generation"], s["state"], s["termination_cause"])
        for s in store.reader().sessions(device_id=sess.ref.device_id, origins=SIM)
    ]


def test_a_reused_boot_id_closes_the_earlier_session_as_reused(store):
    sess, _ = stream(store, 2)
    store.write_batch(batch(sess.stop()))
    # the device restarted with the same boot_id: its SESSION_START reports the first session since boot
    store.write_batch(batch(sess.start(first_session=True), sess.windows(1, start=0)))
    assert _causes(store, sess) == [(0, "closed", "boot_id_reused"), (1, "active", None)]


def test_device_time_going_back_closes_the_earlier_session_as_regressed(store):
    sess, _ = stream(store, 3)
    store.write_batch(batch(sess.stop()))
    sess.h.now_ms = 2000  # device time far below what this boot already reported, sequences continue
    env = sess.start(first_session=False, next_inference_seq=3)
    store.write_batch(batch(env, sess.windows(1, start=3)))
    assert _causes(store, sess) == [(0, "closed", "device_time_regressed"), (1, "active", None)]


def test_a_record_whose_origin_differs_from_its_session_is_refused(store):
    """On a physical transport both device_live and device_synthetic are possible origins, but one recording session
    never mixes them."""
    ref = store.ensure_device(TransportKind.PHYSICAL_BLE, "peer-physical")
    sess = Session(ref.ref)
    env = sess.start()
    assert store.write_batch(batch(env)).inserted == 1
    win = sess.windows(1)
    live = win.records[0].model_copy(
        update={"provenance": win.records[0].provenance.model_copy(update={"origin": DataOrigin.DEVICE_LIVE})}
    )
    out = store.write_batch(batch(IngestEnvelope(ref.ref, DataOrigin.DEVICE_SYNTHETIC, (live,))))
    assert (out.inserted, out.origin_violations) == (0, 1)
    assert store.reader().record_counts(origins=frozenset({DataOrigin.DEVICE_LIVE})) == {}


def test_device_events_are_stored_with_their_sequence(store):
    sess, _ = stream(store, 1)
    out = store.write_batch(batch(sess.send(P.T_EVENT, event_button_body(0, 7000))))
    assert out.inserted == 1
    [ses] = store.reader().sessions(device_id=sess.ref.device_id, origins=SIM)
    [ev] = store.reader().session_records(ses["session_id"], origins=SIM, record_type=RecordType.EVENT)
    assert (ev["record_type"], ev["device_seq"]) == ("event", 0)


def test_inference_states_and_the_as_built_power_semantics_survive_persistence_unchanged(store):
    """A valid window keeps its uncalibrated logit (never a probability); a withheld window keeps no logit and its
    reasons; the as-built DEVICE_STATUS keeps battery voltage null (not fitted, never fabricated) with the interlock
    held. Stored states are read back as stored, not re-derived."""
    sess = Session(device(store))
    store.write_batch(
        batch(
            sess.start(),
            sess.send(P.T_INFERENCE, W.inference_body(seq=0)),
            sess.send(P.T_INFERENCE, W.withheld_body(seq=1)),
            sess.send(P.T_DEVICE_STATUS, W.status_body()),
        )
    )
    [ses] = store.reader().sessions(device_id=sess.ref.device_id, origins=SIM)
    rd = store.reader()
    valid, withheld = rd.session_records(ses["session_id"], origins=SIM, record_type=RecordType.INFERENCE)
    assert (valid["inference_state"], withheld["inference_state"]) == ("valid", "withheld")
    v, w = (json.loads(r["payload_json"])["window"] for r in (valid, withheld))
    assert v["score"]["kind"] == w["score"]["kind"] == "uncalibrated_logit"
    assert isinstance(v["score"]["logit"], float)
    assert v["inference"]["reasons"] == []
    assert w["score"]["logit"] is None
    assert w["inference"]["reasons"] != []
    assert "probability" not in json.dumps(v) + json.dumps(w)
    [status] = rd.session_records(ses["session_id"], origins=SIM, record_type=RecordType.DEVICE_STATUS)
    assert status["inference_state"] is None
    power = json.loads(status["payload_json"])["status"]["hardware"]["power"]
    assert (power["battery_mv"], power["battery_state"]) == (None, "not_fitted")
    assert power["interlock_active"] is True
    assert "battery_not_fitted" in power["interlock"]


def test_session_records_and_gaps_are_paged_in_insertion_order(store):
    sess, _ = stream(store, 5)
    store.write_batch(batch(sess.windows(2, start=8)))  # sequences 5..7 missing: a gap
    [ses] = store.reader().sessions(device_id=sess.ref.device_id, origins=SIM)
    rd = store.reader()
    first = rd.session_records(ses["session_id"], origins=SIM, record_type=RecordType.INFERENCE, limit=3)
    rest = rd.session_records(
        ses["session_id"], origins=SIM, record_type=RecordType.INFERENCE, after_id=first[-1]["id"]
    )
    assert [r["device_seq"] for r in first + rest] == [0, 1, 2, 3, 4, 8, 9]
    assert len(rd.session_records(ses["session_id"], origins=SIM)) == 1 + 7
    assert rd.session_records(ses["session_id"], origins=frozenset({DataOrigin.DEVICE_LIVE})) == []
    gaps = rd.session_gaps(ses["session_id"], origins=SIM)
    assert [(g["kind"], g["records_missing"]) for g in gaps] == [("inference_sequence_gap", 3)]
    assert rd.session_gaps(ses["session_id"], origins=frozenset({DataOrigin.DEVICE_LIVE})) == []


# ======================================================================================= edge conditions
def test_a_failed_close_still_releases_the_lock_and_says_so(root, monkeypatch):
    s = make_store(root)
    stream(s, 1)

    def broken(sql: str) -> None:
        raise OSError("disk went away")

    monkeypatch.setattr(s, "_outside_transaction", broken)
    s.close()
    assert (s.state, s.state_code) == (StorageState.CLOSED, "close_incomplete")
    monkeypatch.undo()
    s2 = reopen(root)  # the lock was released; the unclean stop is detected
    assert s2.reader().metadata()["clean_shutdown"] == "false"
    s2.close()


def test_mark_healthy_does_nothing_on_a_closed_store(root):
    s = make_store(root)
    s.close()
    s.mark_healthy()
    s.mark_degraded("disk_space_low")
    assert s.state is StorageState.CLOSED


def test_a_pending_rotation_without_a_database_is_abandoned(root):
    """A ring without a database and without backups: the first open stopped before the database was created. The
    store is created under the active key and the unused pending key is dropped."""
    s = make_store(root)
    active = s._key.key_id
    s.close()
    ring = KeyRing.load(root / "keys" / "key-ring.json", FakeProtector())
    ring.begin_rotation("database")
    for f in root.glob("gateway.db*"):
        f.unlink()
    s2 = TelemetryStore(StorageConfig(root), FakeProtector())
    report = s2.open()
    assert report.rotation_abandoned
    assert s2._key.key_id == active
    s2.close()


def test_a_missing_database_with_backups_requires_recovery(root):
    s = make_store(root)
    stream(s, 1)
    s.backup()
    s.close()
    for f in root.glob("gateway.db*"):
        f.unlink()
    s2, e = failing_open(root)
    assert (s2.state, e.code) == (StorageState.RECOVERY_REQUIRED, "database_missing")
    assert not (root / "gateway.db").exists()  # never recreated


def test_restore_into_a_directory_without_a_database(root):
    s = make_store(root)
    stream(s, 1)
    info = s.backup()
    s.close()
    for f in root.glob("gateway.db*"):
        f.unlink()
    out = restore_backup(StorageConfig(root), FakeProtector(), info.name)
    assert out["replaced"] is None
    r = reopen(root)
    assert r.reader().record_counts(origins=SIM)["inference"] == 1
    r.close()


def test_an_unreadable_database_at_open_requires_recovery(root, monkeypatch):
    make_store(root).close()

    def unreadable(engine):
        raise ST.DBAPIError("SELECT", {}, Exception("file is not a database"))

    monkeypatch.setattr(ST.migrate, "pending", unreadable)
    s, e = failing_open(root)
    assert (s.state, e.code) == (StorageState.RECOVERY_REQUIRED, "database_unreadable")


def test_metadata_written_for_the_first_time_is_inserted(store):
    with store._tx() as conn:
        store._set_meta(conn, "test_marker", "1")
        store._set_meta(conn, "test_marker", "2")
    assert store.reader().metadata()["test_marker"] == "2"


def test_record_counts_can_be_limited_to_one_device(store):
    a = Session(device(store, "peer-synthetic-01"))
    b = Session(device(store, "peer-synthetic-02"))
    store.write_batch(batch(a.start(), a.windows(2)))
    store.write_batch(batch(b.start(), b.windows(5)))
    rd = store.reader()
    assert rd.record_counts(origins=SIM, device_id=a.ref.device_id) == {"session_start": 1, "inference": 2}
    assert rd.record_counts(origins=SIM, device_id=b.ref.device_id) == {"session_start": 1, "inference": 5}
    assert rd.record_counts(origins=SIM) == {"session_start": 2, "inference": 7}


def test_an_interrupted_backup_never_breaks_listing_pruning_or_the_next_backup(root):
    s = make_store(root, backup_count=2)
    stream(s, 1)
    good = s.backup()
    bdir = root / "backups"
    # What interruptions leave behind: an export that never finished, a manifest torn while being written, a
    # verified copy whose manifest was never written, and a manifest whose database is gone.
    (bdir / "backup-20261201T000000000000Z-aaaaaa.partial").write_bytes(b"\x00" * 64)
    (bdir / "backup-20261201T000000000000Z-bbbbbb.json").write_text('{"format": "auralis-ba', encoding="utf-8")
    shutil.copyfile(good.path, bdir / "backup-20261201T000000000000Z-cccccc.db")
    (bdir / "backup-20261201T000000000000Z-dddddd.json").write_text(
        (bdir / f"{good.name}.json")
        .read_text(encoding="utf-8")
        .replace(good.name, "backup-20261201T000000000000Z-dddddd"),
        encoding="utf-8",
    )
    assert [b["name"] for b in s.list_backups()] == [good.name]
    assert s.incomplete_backups() == [
        "backup-20261201T000000000000Z-aaaaaa.partial",
        "backup-20261201T000000000000Z-bbbbbb.json",
        "backup-20261201T000000000000Z-cccccc.db",
        "backup-20261201T000000000000Z-dddddd.json",
    ]
    second = s.backup()
    third = s.backup()  # prunes to two complete backups without touching anything incomplete
    assert [b["name"] for b in s.list_backups()] == [second.name, third.name]
    # Only the interrupted export (never usable) is removed, and the removal is recorded; nothing else is deleted.
    assert s.incomplete_backups() == [
        "backup-20261201T000000000000Z-bbbbbb.json",
        "backup-20261201T000000000000Z-cccccc.db",
        "backup-20261201T000000000000Z-dddddd.json",
    ]
    assert "backup_partial_removed" in [e["kind"] for e in s.reader().storage_events()]
    s.close()
    with pytest.raises(StorageError) as e:
        restore_backup(StorageConfig(root), FakeProtector(), "backup-20261201T000000000000Z-cccccc")
    assert e.value.code == "backup_not_found"  # a database without its manifest is never restored


def test_a_backup_is_refused_without_enough_free_space_and_nothing_is_written(root, monkeypatch):
    s = make_store(root)
    stream(s, 2)
    monkeypatch.setattr(ST.shutil, "disk_usage", lambda p: SimpleNamespace(free=s.database_bytes()))
    with pytest.raises(CapacityExceededError) as e:
        s.backup()
    assert e.value.code == "disk_space_low"
    assert list((root / "backups").iterdir()) == []
    monkeypatch.undo()
    assert s.write_batch(batch(Session(device(s, "peer-synthetic-02")).start())).inserted == 1  # still writable
    s.close()


def test_a_backup_that_fails_while_writing_leaves_nothing_and_the_database_unchanged(root, monkeypatch):
    s = make_store(root)
    stream(s, 2)
    real = ST.os.replace

    def disk_full(src, dst):
        if str(src).endswith(".partial") and str(dst).endswith(".db"):
            raise OSError(28, "No space left on device")
        return real(src, dst)

    monkeypatch.setattr(ST.os, "replace", disk_full)
    with pytest.raises(StorageError) as e:
        s.backup()
    assert e.value.code == "backup_failed"
    assert list((root / "backups").iterdir()) == []  # the partial copy is removed at once
    assert s.reader().record_counts(origins=SIM) == {"session_start": 1, "inference": 2}
    assert s.state is StorageState.HEALTHY
    s.close()


def test_a_backup_copy_that_fails_verification_is_removed_and_reported(root, monkeypatch):
    s = make_store(root)
    stream(s, 2)

    def damaged(path, key):
        raise StorageError("backup_verification_failed", "the copy failed its integrity check")

    monkeypatch.setattr(ST, "verify_database_file", damaged)
    with pytest.raises(StorageError) as e:
        s.backup()
    assert e.value.code == "backup_verification_failed"
    assert list((root / "backups").iterdir()) == []  # never renamed into place, never listed
    assert s.list_backups() == []
    assert s.state is StorageState.HEALTHY
    s.close()


def test_a_migration_whose_backup_cannot_be_written_is_not_applied(root, monkeypatch):
    make_store(root).close()
    head = migrate.head_revision()
    applied: list[object] = []
    monkeypatch.setattr(migrate, "pending", lambda engine: ("0000_previous", head))
    monkeypatch.setattr(migrate, "upgrade_to_head", applied.append)
    monkeypatch.setattr(ST.shutil, "disk_usage", lambda p: SimpleNamespace(free=0))
    s, e = failing_open(root)
    assert (s.state, e.code) == (StorageState.UNAVAILABLE, "disk_space_low")
    assert "not migrated" in str(e)
    assert applied == []
    assert not s.is_open
    monkeypatch.undo()
    reopen(root).close()  # the lock was released: the same process can open the store once space is available


def test_capacity_reports_the_headroom_and_counts_backups_separately(root):
    store = make_store(root, max_database_bytes=64 * 1024**2)
    try:
        before = store.capacity()
        assert before["max_database_bytes"] == 64 * 1024**2
        assert before["database_bytes"] == store.database_bytes()
        assert before["backup_bytes"] == 0
        info = store.backup(reason="on_request")
        after = store.capacity()
        assert after["backup_bytes"] >= info.bytes > 0  # the copy and its manifest, outside the limit
        assert after["database_bytes"] == store.database_bytes()
    finally:
        store.close()


def test_the_wal_counts_towards_capacity_and_shrinks_after_a_blocked_checkpoint(root, monkeypatch):
    """A reader that holds an old snapshot blocks checkpoints, so the WAL grows (and counts towards the capacity
    limit); once the snapshot ends, the next checkpoint truncates the WAL file back to the configured size."""
    limit = 512 * 1024  # above what one of the batches below writes (about 260 KiB with every index)
    monkeypatch.setattr(E, "WAL_SIZE_LIMIT_BYTES", limit)
    s = make_store(root)
    sess, _ = stream(s, 1)
    wal = root / "gateway.db-wal"
    with s.reader().snapshot() as c:
        c.execute(select(func.count()).select_from(records)).scalar_one()
        for _ in range(60):
            s.write_batch(batch(sess.windows(16)))
        grown = wal.stat().st_size
        assert grown > 4 * 1024 * 1024  # past the automatic checkpoint size: the checkpoint could not complete
        assert s.database_bytes() >= (root / "gateway.db").stat().st_size + grown
    for _ in range(3):
        s.write_batch(batch(sess.windows(16)))
    assert wal.stat().st_size <= limit
    s.close()


# ------------------------------------------------------------------- credential state of a restored copy
def test_the_restored_copy_s_credential_revision_is_advanced_or_left_for_validation():
    """Edge cases of the restore's invalidation: no revision recorded yet (it starts at 1), and a malformed one,
    which is left as it is for the start-up validation to refuse (nothing is repaired)."""
    from datetime import UTC, datetime  # noqa: PLC0415

    from auralis_backend.auth import repository as R  # noqa: PLC0415
    from auralis_backend.persistence import store as store_module  # noqa: PLC0415

    now = datetime(2026, 12, 1, tzinfo=UTC)
    for stored_revision, expected in ((None, "1"), ("forged", "forged")):
        engine = R.volatile_engine()
        raw = engine.raw_connection().driver_connection
        raw.execute(
            "INSERT INTO auth_clients (client_id, label, scopes, origin, created_at, refreshed_at, "
            "absolute_expires_at, refresh_generation) "
            "VALUES (?, 'Browser', 'read', 'http://127.0.0.1:5173', ?, ?, ?, 1)",
            ("cli_" + "1" * 24, *(["2026-11-01T00:00:00.000000Z"] * 3)),
        )
        if stored_revision is not None:
            raw.execute(
                "INSERT INTO storage_metadata (name, value) VALUES ('credential_revision', ?)", (stored_revision,)
            )
        assert store_module._revoke_restored_clients(raw, now) == 1
        value = raw.execute("SELECT value FROM storage_metadata WHERE name = 'credential_revision'").fetchone()[0]
        assert value == expected
        reason = raw.execute("SELECT revoke_reason FROM auth_clients").fetchone()[0]
        assert reason == "state_rollback"
        raw.close()


def test_a_restored_copy_keeps_only_the_last_digest_of_each_ended_family():
    from datetime import UTC, datetime  # noqa: PLC0415

    from auralis_backend.auth import repository as R  # noqa: PLC0415
    from auralis_backend.persistence import store as store_module  # noqa: PLC0415

    engine = R.volatile_engine()
    raw = engine.raw_connection().driver_connection
    for pk, generation in ((1, 3), (2, 1)):
        raw.execute(
            "INSERT INTO auth_clients (id, client_id, label, scopes, origin, created_at, refreshed_at, "
            "absolute_expires_at, refresh_generation) "
            "VALUES (?, ?, 'Browser', 'read', 'http://127.0.0.1:5173', ?, ?, ?, ?)",
            (pk, f"cli_{pk}" + "1" * 23, *(["2026-11-01T00:00:00.000000Z"] * 3), generation),
        )
        for g in range(1, generation + 1):
            raw.execute(
                "INSERT INTO auth_refresh_tokens (token_hash, client_pk, generation, state, issued_at) "
                "VALUES (?, ?, ?, ?, '2026-11-01T00:00:00.000000Z')",
                (f"{pk}{g}".ljust(64, "0"), pk, g, "current" if g == generation else "retired"),
            )
    assert store_module._revoke_restored_clients(raw, datetime(2026, 12, 1, tzinfo=UTC)) == 2
    rows = raw.execute("SELECT client_pk, generation, state FROM auth_refresh_tokens ORDER BY client_pk").fetchall()
    assert [tuple(r) for r in rows] == [(1, 3, "retired"), (2, 1, "retired")]
    raw.close()
