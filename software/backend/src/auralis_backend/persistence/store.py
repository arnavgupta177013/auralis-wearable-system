"""The gateway store: the single authoritative persistence layer (encrypted SQLite through SQLAlchemy Core).

Files in the storage directory (``security.paths`` refuses unsafe locations)::

    gateway.db, gateway.db-wal, gateway.db-shm   SQLCipher-encrypted database, WAL and WAL index
    keys/key-ring.json                           DPAPI-protected keys (security.keys)
    backups/backup-*.db, backup-*.json           encrypted backups and their manifests (no physiological values)
    gateway.lock                                 single-instance lock
    replaced/<time>/gateway.db[-wal|-shm|...]    databases displaced by a restore, each group kept together
    restore-intent.json                          present only while a restore is incomplete

Opening (``open``) is fail-closed and never destructive:

1. take the single-instance lock;
2. load the key ring. A database without its key ring, an unreadable ring or a key that does not decrypt the
   database puts the store in ``recovery_required``: the database is never recreated, replaced or opened in clear;
3. complete or abandon an interrupted key rotation (the pending key is tried only when the active key fails);
4. migrate: an encrypted backup is written before an existing database is migrated; a database from a newer
   release is refused;
5. check integrity (``quick_check``, ``foreign_key_check`` and SQLCipher's page authentication check) and stop at
   ``recovery_required`` on any failure; nothing is repaired automatically;
6. detect an unclean previous shutdown, record it, and continue. Connections left open are closed with
   ``gateway_unclean_shutdown`` (``gateway_restart`` after a clean close that could not commit them) and each gets a
   ``gateway_interrupted`` gap with a null count: records received after the last commit may be lost, which is
   possible, not confirmed. Active recording sessions become ``idle``. A later SESSION_START of the same boot
   measures any actual loss (``_unaccounted_loss``).

Writing (``write_batch``) runs on one thread only (the ingestion writer). One batch is one transaction. A record is
durable, and may be reported or published, only after ``write_batch`` has returned.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import logging
import os
import re
import secrets
import shutil
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Final

from sqlalchemy import Connection, Engine, Row, delete, func, insert, not_, or_, select, text, update
from sqlalchemy.exc import DBAPIError

from ..ble.compatibility import TransportKind
from ..ble.gate import BootSnapshot
from ..ble.mapping import device_age_ms
from ..domain.application import ConsentPurpose
from ..domain.common import DataOrigin
from ..domain.identity import DeviceInfo
from ..domain.records import (
    AdmittedRecord,
    DeviceEventRecord,
    InferenceWindowRecord,
    SessionStartRecord,
)
from ..domain.sessions import DataGap, GapKind, RecordType
from ..observability import OperationalEvent, log_event
from ..security.keys import KEY_PROTECTOR_UNAVAILABLE, KeyManagementError, KeyProtector, KeyRing, SecretKey
from ..security.paths import (
    UnsafeStoragePathError,
    atomic_write_bytes,
    check_file,
    check_storage_dir,
    is_link_or_reparse_point,
)
from . import migrate, retention
from . import withdrawals as outstanding
from .batches import BatchOutcome, CommittedRecord, ConnectionEvent, DeviceRef, IngestEnvelope, WriteBatch
from .consent import ConsentRegister, ConsentState, Decision, decide, end_grants, read_consents
from .engine import DRIVER_ERRORS, KEY_REJECTED, StorageOpenError, open_encrypted, reader_engine, writer_engine
from .identity import content_digest
from .lock import StorageLockedError, StoreLock
from .schema import (
    KEPT,
    boots,
    change_log,
    connections,
    deletion_audit,
    devices,
    gaps,
    idempotency_records,
    ingest_batches,
    ingest_counters,
    recording_sessions,
    records,
    storage_events,
    storage_metadata,
    sync_checkpoints,
    user_annotations,
)
from .snapshots import SnapshotGate, SnapshotsRefusedError

_log = logging.getLogger("auralis_backend.persistence")

DB_NAME: Final = "gateway.db"
KEY_RING_NAME: Final = "keys/key-ring.json"
BACKUP_DIR: Final = "backups"
LOCK_NAME: Final = "gateway.lock"
#: Written before a restore moves any file and removed once the restored copy is in place: while it exists the
#: store refuses to open and a repeated restore completes the same sequence (``restore_backup``).
RESTORE_INTENT: Final = "restore-intent.json"
#: ``storage_metadata`` name of a restore's pending device-trust reset (the restore time), applied at the next open.
DEVICE_TRUST_RESET: Final = "device_trust_reset"
#: Databases displaced by a restore, each with its journal files in a directory of its own (never deleted).
REPLACED_DIR: Final = "replaced"
U32: Final = 1 << 32
HALF_U32: Final = 1 << 31

#: Origins a transport may produce. A record can never be stored under an origin its transport cannot produce,
#: whatever its payload says (origin isolation at the persistence boundary).
ALLOWED_ORIGINS: Final = {
    TransportKind.PHYSICAL_BLE: frozenset({DataOrigin.DEVICE_LIVE, DataOrigin.DEVICE_SYNTHETIC}),
    TransportKind.SIMULATED: frozenset({DataOrigin.SIMULATED}),
}

#: Gaps whose inference counts are "reported missing" in a session's coverage: counted by the device or shown by its
#: sequence numbers. Gateway-side losses are listed as gaps of their own and are not part of that total.
MISSING_WINDOW_KINDS: Final = frozenset({GapKind.DEVICE_REPORTED_MISSED, GapKind.INFERENCE_SEQUENCE_GAP})

#: Persistent counters (exact across retries and restarts: updated in the transaction of the change they count).
COUNTERS: Final = (
    "records_persisted",
    "records_duplicate",
    "records_conflict",
    "gaps_persisted",
    "origin_violations",
    "late_records",
    "recoveries",
)


#: The first bytes of an SQLite database that is not encrypted.
PLAINTEXT_HEADER: Final = b"SQLite format 3\x00"

#: Rows one transaction of the manual retention erases of a session the scheduled job had marked.
ERASE_ROWS: Final = 500

#: Why sessions were deleted (recorded in the deletion audit; the schema checks the same set).
DELETION_REASONS: Final = frozenset({"retention", "deletion_request"})


class StorageState(StrEnum):
    DISABLED = "disabled"
    INITIALIZING = "initializing"
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNAVAILABLE = "unavailable"
    RECOVERY_REQUIRED = "recovery_required"
    CLOSED = "closed"


class StorageError(RuntimeError):
    """A storage operation failed. ``code`` is stable; the message never contains data, keys or driver text."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code


class RecoveryRequiredError(StorageError):
    """The store must not be used until a person has acted (restore a backup, restore the key ring, ...)."""


#: The share of ``max_database_bytes`` that only telemetry may still use (``check_optional_capacity``).
OPTIONAL_WRITE_RESERVE: Final = 32


#: Close cause of a connection ended by the withdrawal of the consent to local storage.
CONSENT_WITHDRAWN: Final = "storage_consent_withdrawn"


class StorageConsentError(RuntimeError):
    """The batch or annotation was made without the consent to local storage that is in force now. Nothing of it was
    stored, and nothing is wrong with the store: this is not a ``StorageError``, and repeating it cannot succeed."""


class CapacityExceededError(StorageError):
    """The configured database size or free-space limit would be crossed."""


@dataclass(frozen=True)
class StorageConfig:
    directory: Path
    #: Upper bound of the database file plus its WAL (capacity guard; documented retention strategy).
    max_database_bytes: int = 2 * 1024**3
    #: Writes stop while the volume has less free space than this.
    min_free_bytes: int = 512 * 1024**2
    backup_count: int = 3
    #: Annotations one recording session holds at most (an exact number of rows).
    max_annotations_per_session: int = 1000
    #: Storage allocated to annotations and the idempotency records of their creation, as charged by
    #: ``annotation_usage`` (persistence/schema.py): a conservative budget, not a file size.
    max_annotation_bytes: int = 64 * 1024**2
    #: Verify the authentication code of every page at start-up (``PRAGMA cipher_integrity_check``).
    verify_pages_at_open: bool = True


@dataclass(frozen=True)
class DeviceRegistration:
    ref: DeviceRef
    last_identity: DeviceInfo | None
    boots: list[BootSnapshot]
    #: The device was revoked through the application API: the gateway must not connect it.
    revoked: bool = False
    #: A restore brought the registration back and it was not registered again since: the gateway must not connect it.
    reauthorisation_required: bool = False


@dataclass(frozen=True)
class BackupInfo:
    name: str
    path: Path
    key_id: str
    schema_revision: str
    sha256: str
    bytes: int
    created_at: str


@dataclass
class OpenReport:
    created: bool = False
    migrated_from: str | None = None
    backup_before_migration: str | None = None
    unclean_shutdown: bool = False
    connections_closed_at_recovery: int = 0
    rotation_completed: bool = False
    rotation_abandoned: bool = False
    events: list[str] = field(default_factory=list)


def iso(dt: datetime) -> str:
    """Fixed-width UTC text (lexical order is chronological)."""
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _utc_now() -> datetime:
    return datetime.now(UTC)


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(12)}"


class TelemetryStore:
    def __init__(
        self,
        config: StorageConfig,
        protector: KeyProtector,
        *,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.config = config
        self._protector = protector
        self._clock = clock
        self.state = StorageState.INITIALIZING
        self.state_code = "initializing"
        self._lock: StoreLock | None = None
        self._ring: KeyRing | None = None
        self._key: SecretKey | None = None
        self._writer: Engine | None = None
        self._reader: Engine | None = None
        self._snapshots = SnapshotGate()
        #: What the user has consented to, as committed. Empty (nothing permitted) while the store is not open.
        self.consent = ConsentRegister()
        #: What the user has withdrawn and the database does not hold yet.
        self.withdrawals = outstanding.OutstandingWithdrawals(config.directory / outstanding.FILE_NAME)

    # ---------------------------------------------------------------------------------------- paths
    @property
    def db_path(self) -> Path:
        return self.config.directory / DB_NAME

    @property
    def ring_path(self) -> Path:
        return self.config.directory / KEY_RING_NAME

    @property
    def backup_dir(self) -> Path:
        return self.config.directory / BACKUP_DIR

    def _sidecars(self) -> list[Path]:
        return [self.db_path.with_name(DB_NAME + s) for s in ("-wal", "-shm", "-journal")]

    # ------------------------------------------------------------------------------------- open/close
    def _fail(
        self, state: StorageState, code: str, detail: str, exc: type[StorageError] = StorageError
    ) -> StorageError:
        self.state, self.state_code = state, code
        self._release()
        return exc(code, detail)

    def open(self) -> OpenReport:
        report = OpenReport()
        try:
            check_storage_dir(self.config.directory)
            check_file(self.db_path)
            check_file(self.config.directory / RESTORE_INTENT)
            check_file(self.withdrawals.path)
        except UnsafeStoragePathError as e:
            raise self._fail(StorageState.UNAVAILABLE, e.code, str(e)) from None
        self._lock = StoreLock(self.config.directory / LOCK_NAME)
        try:
            self._lock.acquire()
        except StorageLockedError as e:
            self._lock = None
            raise self._fail(StorageState.UNAVAILABLE, e.code, str(e)) from None
        try:
            self._open_locked(report)
        except StorageError:
            raise
        except KeyManagementError as e:
            if e.code == KEY_PROTECTOR_UNAVAILABLE:  # the operating system cannot protect keys: nothing to recover
                raise self._fail(StorageState.UNAVAILABLE, e.code, str(e)) from None
            raise self._fail(StorageState.RECOVERY_REQUIRED, e.code, str(e), RecoveryRequiredError) from None
        except StorageOpenError as e:
            state = StorageState.RECOVERY_REQUIRED if e.code == KEY_REJECTED else StorageState.UNAVAILABLE
            raise self._fail(state, e.code, str(e), RecoveryRequiredError) from None
        except migrate.SchemaTooNewError as e:
            raise self._fail(StorageState.RECOVERY_REQUIRED, e.code, str(e), RecoveryRequiredError) from None
        except DBAPIError:
            raise self._fail(
                StorageState.RECOVERY_REQUIRED,
                "database_unreadable",
                "the database could not be read; it is not repaired automatically (restore a backup)",
                RecoveryRequiredError,
            ) from None
        self.state, self.state_code = StorageState.HEALTHY, "healthy"
        return report

    def _refuse_unsafe_layout(self, db_exists: bool, ring_exists: bool) -> None:
        """Files that show a database existed, or is half-replaced, without one that can be opened: starting empty
        (or pairing an old journal with another database) would hide a loss."""
        if (self.config.directory / RESTORE_INTENT).exists():
            raise self._fail(
                StorageState.RECOVERY_REQUIRED,
                "restore_incomplete",
                "a restore was interrupted; repeat storage-restore (the replaced database is kept under replaced/)",
                RecoveryRequiredError,
            )
        if db_exists and not ring_exists:
            raise self._fail(
                StorageState.RECOVERY_REQUIRED,
                "key_ring_missing",
                "the database exists but its key ring does not; restore the key ring (the database is never recreated)",
                RecoveryRequiredError,
            )
        if not db_exists and any(p.exists() for p in self._sidecars()):
            raise self._fail(
                StorageState.RECOVERY_REQUIRED,
                "database_missing_with_journal",
                "write-ahead log or journal files exist without their database",
                RecoveryRequiredError,
            )
        if not db_exists and any((self.config.directory / BACKUP_DIR).glob("*.json")):
            raise self._fail(
                StorageState.RECOVERY_REQUIRED,
                "database_missing",
                "the database is missing but backups exist; restore one (storage-restore), it is never recreated",
                RecoveryRequiredError,
            )

    def _open_locked(self, report: OpenReport) -> None:
        db_exists = self.db_path.exists()
        ring_exists = KeyRing.exists(self.ring_path)
        self._refuse_unsafe_layout(db_exists, ring_exists)
        self._ring = (
            KeyRing.load(self.ring_path, self._protector)
            if ring_exists
            else KeyRing.initialise(self.ring_path, self._protector)
        )
        self._key = self._resolve_key(db_exists, report)
        self._writer = writer_engine(self.db_path, self._key)
        current, head = migrate.pending(self._writer)
        if current is None and db_exists and self._has_tables():
            raise self._fail(
                StorageState.RECOVERY_REQUIRED,
                "schema_unversioned",
                "the database has tables but no schema revision",
                RecoveryRequiredError,
            )
        if current is not None and current != head:
            report.backup_before_migration = self._backup_before_migration()
            report.migrated_from = current
        if current != head:
            migrate.upgrade_to_head(self._writer)
        report.created = current is None
        self._check_integrity()
        withdrawn, certain = self._withdrawn_beside()
        with self._tx() as conn:
            now = iso(self._clock())
            meta = self._metadata(conn)
            if "created_at" not in meta:
                for name, value in (
                    ("created_at", now),
                    ("cursor_epoch", str(secrets.randbits(32))),
                    ("feed_floor", "0"),
                    ("clean_shutdown", "true"),
                ):
                    conn.execute(insert(storage_metadata).values(name=name, value=value))
                self._event(conn, "database_created", f"schema {head}")
                meta = self._metadata(conn)
            if report.migrated_from is not None:
                self._event(conn, "migration_applied", f"{report.migrated_from} -> {head}")
            if report.rotation_completed:
                self._event(conn, "key_rotation_completed_at_open", "a pending database key was promoted")
            self._complete_withdrawals(conn, withdrawn, now)  # first: they end what was being recorded
            report.unclean_shutdown = meta.get("clean_shutdown") != "true"
            dangling = self._open_connections(conn)
            cause = "gateway_unclean_shutdown" if report.unclean_shutdown else "gateway_restart"
            if dangling:
                conn.execute(
                    update(connections)
                    .where(connections.c.closed_at.is_(None))
                    .values(closed_at=now, close_cause=cause)
                )
                self._interruption_gaps(conn, dangling, now, unclean=report.unclean_shutdown)
            conn.execute(update(recording_sessions).where(recording_sessions.c.state == "active").values(state="idle"))
            report.connections_closed_at_recovery = len(dangling)
            self._apply_device_trust_reset(conn, meta, now)
            consents = self._establish_consents(conn, now, DEVICE_TRUST_RESET in meta, not certain)
            if report.unclean_shutdown:
                self._event(
                    conn,
                    "unclean_shutdown_detected",
                    f"{len(dangling)} connections closed at recovery, each with a gateway_interrupted gap",
                )
                self._count(conn, "recoveries", 1)
            self._set_meta(conn, "clean_shutdown", "false")
        self._reader, self._snapshots = reader_engine(self.db_path, self._key), SnapshotGate()
        self.consent.load(consents.values())
        self.withdrawals.settle_all()

    def _establish_consents(
        self, conn: Connection, now: str, restored: bool, unreadable: bool
    ) -> dict[ConsentPurpose, ConsentState]:
        """The consents this process starts with, after those that no longer hold were ended."""
        if unreadable:
            self._event(conn, "withdrawals_unreadable", "every consent must be asked again")
        if ended := end_grants(conn, now, restored=restored or unreadable):
            self._event(conn, "consent_ended", f"{ended} consent(s) must be asked again")
        if restored:
            retention.clear_limit(conn, now)
        return read_consents(conn)

    def _withdrawn_beside(self) -> tuple[dict[ConsentPurpose, int], bool]:
        """The withdrawals an earlier process could not store (``persistence/withdrawals.py``), and whether it is
        certain that there were no others."""
        try:
            return self.withdrawals.load()
        except (OSError, UnsafeStoragePathError):
            raise self._fail(
                StorageState.UNAVAILABLE,
                "withdrawals_unavailable",
                "the withdrawals kept beside the database cannot be read now",
            ) from None

    def _complete_withdrawals(self, conn: Connection, entries: dict[ConsentPurpose, int], now: str) -> None:
        missing = outstanding.apply(conn, entries, now)
        if missing:
            self._event(conn, "withdrawal_completed", f"{len(missing)} withdrawal(s) stored late")
        if ConsentPurpose.LOCAL_STORAGE in missing:
            self._end_recording(conn, now)

    @staticmethod
    def _end_recording(conn: Connection, now: str) -> None:
        """The user withdrew the consent to local storage: that is why the open connections end."""
        conn.execute(
            update(connections)
            .where(connections.c.closed_at.is_(None))
            .values(closed_at=now, close_cause=CONSENT_WITHDRAWN)
        )
        conn.execute(update(recording_sessions).where(recording_sessions.c.state == "active").values(state="idle"))

    def _apply_device_trust_reset(self, conn: Connection, meta: dict[str, str], now: str) -> None:
        """After a restore (``DEVICE_TRUST_RESET`` recorded in the restored copy, applied here once the copy has its
        current schema, so a backup of an older schema is covered too): every restored registration that is not
        revoked requires reauthorisation before it is connected again, and the restored idempotency records are
        dropped (a replay must never re-grant what the restore made uncertain). Revoked registrations stay revoked;
        telemetry, sessions, gaps and device metadata are untouched. One transaction with the rest of the start."""
        marker = meta.get(DEVICE_TRUST_RESET)
        if marker is None:
            return
        marked = conn.execute(
            update(devices)
            .where(devices.c.revoked_at.is_(None), devices.c.reauthorisation_required_at.is_(None))
            .values(reauthorisation_required_at=marker)
        ).rowcount
        dropped = conn.execute(delete(idempotency_records)).rowcount
        conn.execute(delete(storage_metadata).where(storage_metadata.c.name == DEVICE_TRUST_RESET))
        self._event(
            conn,
            "device_trust_reset",
            f"restored on {marker}: {marked} device(s) require reauthorisation; "
            f"{dropped} idempotency record(s) dropped",
        )

    def _backup_before_migration(self) -> str:
        """An existing database is migrated only after an encrypted backup of it was written and verified."""
        try:
            return self._backup_locked(reason="before_migration").name
        except StorageError as e:
            raise self._fail(
                StorageState.UNAVAILABLE,
                e.code,
                f"no backup could be written before the migration, so the database was not migrated: {e}",
            ) from None

    @staticmethod
    def _open_connections(conn: Connection) -> list[Any]:
        """Connections whose end was never committed (rows: id, connection_id, device_pk, recording_session_pk,
        compatibility_json)."""
        return list(
            conn.execute(
                select(
                    connections.c.id,
                    connections.c.connection_id,
                    connections.c.device_pk,
                    connections.c.recording_session_pk,
                    connections.c.compatibility_json,
                ).where(connections.c.closed_at.is_(None))
            ).all()
        )

    def _interruption_gaps(self, conn: Connection, dangling: list[Any], now: str, *, unclean: bool) -> None:
        """Durable evidence for every connection that was still open when the gateway stopped: a
        ``gateway_interrupted`` gap (count null: loss possible, not confirmed), attached to the connection's recording
        session when one was committed, and announced in the change log like every other gap. Nothing is invented:
        no count, no interval, no boot the store does not already hold."""
        for row in dangling:
            sess = None
            if row.recording_session_pk is not None:
                sess = conn.execute(
                    select(
                        recording_sessions.c.session_id,
                        recording_sessions.c.boot_id,
                        recording_sessions.c.boot_generation,
                        recording_sessions.c.origin,
                    ).where(recording_sessions.c.id == row.recording_session_pk)
                ).one()
            gap = DataGap(
                kind=GapKind.GATEWAY_INTERRUPTED,
                boot_id=None if sess is None else sess.boot_id,
                boot_generation=None if sess is None else sess.boot_generation,
                connection_id=row.connection_id,
                records_missing=None,
                detected_at=datetime.fromisoformat(now),
                detail=(
                    "the gateway stopped uncleanly while this connection was open"
                    if unclean
                    else "this connection's end was never committed (incomplete shutdown, or a restored backup)"
                )
                + "; records received after the last commit may be lost (possible, not confirmed; count unknown)",
            )
            gap_id = new_id("gap")
            conn.execute(
                insert(gaps).values(
                    gap_id=gap_id,
                    device_pk=row.device_pk,
                    recording_session_pk=row.recording_session_pk,
                    connection_pk=row.id,
                    kind=gap.kind.value,
                    record_type=None,
                    records_missing=None,
                    detected_at=now,
                    payload_json=gap.model_dump_json(),
                )
            )
            conn.execute(
                insert(change_log).values(
                    device_pk=row.device_pk,
                    origin=sess.origin if sess is not None else self._connection_origin(conn, row),
                    kind="gap",
                    entity_ref=gap_id,
                    session_id=None if sess is None else sess.session_id,
                    committed_at=now,
                )
            )
            self._count(conn, "gaps_persisted", 1)

    @staticmethod
    def _connection_origin(conn: Connection, row: Any) -> str:
        """The origin of a connection that committed no record: its assessed data origin when it has one, otherwise
        the only origin its transport can produce by default (the same rule as the gateway's own gap origin)."""
        if row.compatibility_json is not None:
            origin = json.loads(row.compatibility_json).get("data_origin")
            if origin is not None:
                return str(origin)
        kind = conn.execute(select(devices.c.transport_kind).where(devices.c.id == row.device_pk)).scalar_one()
        return DataOrigin.SIMULATED.value if kind == TransportKind.SIMULATED.value else DataOrigin.DEVICE_LIVE.value

    def _resolve_key(self, db_exists: bool, report: OpenReport) -> SecretKey:
        ring = self._require_ring()
        active = ring.active("database")
        pending = ring.pending("database")
        if not db_exists:
            if pending is not None:
                ring.abandon_rotation("database")
                report.rotation_abandoned = True
            open_encrypted(self.db_path, active).close()
            return active
        try:
            open_encrypted(self.db_path, active).close()
        except StorageOpenError as e:
            if e.code != KEY_REJECTED or pending is None:
                raise
            open_encrypted(self.db_path, pending).close()  # raises KEY_REJECTED again if neither key works
            ring.complete_rotation("database")
            report.rotation_completed = True
            return ring.active("database")
        if pending is not None:
            ring.abandon_rotation("database")
            report.rotation_abandoned = True
        return active

    def _has_tables(self) -> bool:
        with self._require_writer().connect() as conn:
            n = conn.exec_driver_sql("SELECT count(*) FROM sqlite_master WHERE type = 'table'").scalar_one()
        return bool(n)

    def _check_integrity(self) -> None:
        try:
            quick, fk, pages = self._integrity_rows()
        except DBAPIError:  # a damaged page fails its authentication check while being read
            quick, fk, pages = ["unreadable"], [], []
        if quick != ["ok"] or fk or pages:
            raise self._fail(
                StorageState.RECOVERY_REQUIRED,
                "integrity_check_failed",
                "the database failed its integrity check; it is not repaired automatically (restore a backup)",
                RecoveryRequiredError,
            )

    def _integrity_rows(self) -> tuple[list[Any], list[Any], list[Any]]:
        with self._require_writer().connect() as conn:
            quick = [r[0] for r in conn.exec_driver_sql("PRAGMA quick_check").all()]
            fk = list(conn.exec_driver_sql("PRAGMA foreign_key_check").all())
            pages = (
                list(conn.exec_driver_sql("PRAGMA cipher_integrity_check").all())
                if self.config.verify_pages_at_open
                else []
            )
        return quick, fk, pages

    def close(self) -> None:
        """Mark a clean shutdown, checkpoint the WAL into the database and release the store. Refused
        (``readers_active``, nothing changed but that no read can begin) while a read snapshot is open. A withdrawal
        that is still missing is stored first: what ended with it was not interrupted by the shutdown."""
        if self.stop_reading():
            raise StorageError("readers_active", "a read is still using the store")
        if self._writer is not None and self.state in (StorageState.HEALTHY, StorageState.DEGRADED):
            try:
                with self._tx() as conn:
                    now = iso(self._clock())
                    self._complete_withdrawals(conn, self.withdrawals.outstanding(), now)
                    # A connection still open here never had its end committed (the gateway closes its
                    # connections before ingestion drains; a drain that timed out drops what was queued): its tail
                    # is uncertain, which is recorded, never hidden behind a clean close.
                    dangling = self._open_connections(conn)
                    conn.execute(
                        update(connections)
                        .where(connections.c.closed_at.is_(None))
                        .values(closed_at=now, close_cause="gateway_shutdown")
                    )
                    self._interruption_gaps(conn, dangling, now, unclean=False)
                    conn.execute(
                        update(recording_sessions).where(recording_sessions.c.state == "active").values(state="idle")
                    )
                    self._set_meta(conn, "clean_shutdown", "true")
                self.withdrawals.settle_all()
                self._outside_transaction("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:  # noqa: BLE001 - closing must release the lock whatever happened
                self.state_code = "close_incomplete"
        self._release()
        self.state = StorageState.CLOSED

    def _release(self) -> None:
        """The store is not used any more: nothing is permitted, and another process may open it."""
        self.consent.clear()
        self._dispose()
        self._forget_keys()
        if self._lock is not None:
            self._lock.release()
            self._lock = None

    def _dispose(self) -> None:
        for e in (self._reader, self._writer):
            if e is not None:
                e.dispose()
        self._reader = self._writer = None

    def _forget_keys(self) -> None:
        self._key = None
        self._ring = None

    # ----------------------------------------------------------------------------------- run state
    @property
    def is_open(self) -> bool:
        return self._writer is not None and self.state in (StorageState.HEALTHY, StorageState.DEGRADED)

    def mark_degraded(self, code: str) -> None:
        """Writes are failing (the ingestion writer records the loss); reads may still work."""
        if self.is_open:
            self.state, self.state_code = StorageState.DEGRADED, code

    def mark_healthy(self) -> None:
        if self.is_open:
            self.state, self.state_code = StorageState.HEALTHY, "healthy"

    # --------------------------------------------------------------------------------------- helpers
    def _require_writer(self) -> Engine:
        if self._writer is None:
            raise StorageError("storage_not_open", "the store is not open")
        return self._writer

    def _require_reader(self) -> Engine:
        if self._reader is None:
            raise StorageError("storage_not_open", "the store is not open")
        return self._reader

    def _require_ring(self) -> KeyRing:
        if self._ring is None:
            raise StorageError("storage_not_open", "the key ring is not loaded")
        return self._ring

    def _outside_transaction(self, sql: str) -> None:
        """Run a statement that SQLite refuses inside a transaction (VACUUM, a full WAL checkpoint) on the writer's
        driver connection, bypassing the engine's automatic BEGIN."""
        raw = self._require_writer().raw_connection()
        try:
            drv: Any = raw.driver_connection
            drv.execute(sql).fetchall()
        finally:
            raw.close()

    @contextmanager
    def _tx(self) -> Iterator[Connection]:
        with self._require_writer().begin() as conn:
            yield conn

    @contextmanager
    def transaction(self) -> Iterator[Connection]:
        """One write transaction (``BEGIN IMMEDIATE``) on the writer engine, for another component's tables in this
        database (the credential state). Like every write it must run on the single writer thread
        (``IngestionService.call_writer``). Refused unless the store is open."""
        if not self.is_open:
            raise StorageError("storage_not_open", "the store is not open")
        with self._tx() as conn:
            yield conn

    @staticmethod
    def _metadata(conn: Connection) -> dict[str, str]:
        return {r.name: r.value for r in conn.execute(select(storage_metadata))}

    @staticmethod
    def _set_meta(conn: Connection, name: str, value: str) -> None:
        if conn.execute(update(storage_metadata).where(storage_metadata.c.name == name).values(value=value)).rowcount:
            return
        conn.execute(insert(storage_metadata).values(name=name, value=value))

    def _event(self, conn: Connection, kind: str, detail: str) -> None:
        conn.execute(insert(storage_events).values(at=iso(self._clock()), kind=kind, detail=detail[:200]))

    @staticmethod
    def _count(conn: Connection, name: str, n: int) -> None:
        if not n:
            return
        done = conn.execute(
            update(ingest_counters).where(ingest_counters.c.name == name).values(value=ingest_counters.c.value + n)
        ).rowcount
        if not done:
            conn.execute(insert(ingest_counters).values(name=name, value=n))

    def schema_revision(self) -> str | None:
        with self.reader().snapshot() as conn:
            return migrate.current_revision(conn)

    def database_bytes(self) -> int:
        return sum(p.stat().st_size for p in (self.db_path, *self._sidecars()) if p.exists())

    def encrypted_on_disk(self) -> bool:
        """What the file itself shows: a plaintext database begins with a fixed text, an encrypted one with its salt."""
        with self.db_path.open("rb") as f:
            head = f.read(len(PLAINTEXT_HEADER))
        return len(head) == len(PLAINTEXT_HEADER) and head != PLAINTEXT_HEADER

    def capacity(self) -> dict[str, int]:
        """The figures the capacity check compares (the database with its WAL and journal files; free disk space),
        and the size of the backups, which the limit does not include: for operators to see the remaining headroom."""
        backups = sorted(self.backup_dir.glob("backup-*")) if self.backup_dir.is_dir() else []
        return {
            "database_bytes": self.database_bytes(),
            "max_database_bytes": self.config.max_database_bytes,
            "free_disk_bytes": shutil.disk_usage(self.config.directory).free,
            "min_free_bytes": self.config.min_free_bytes,
            "backup_bytes": sum(b.stat().st_size for b in backups if b.is_file()),
        }

    def check_capacity(self) -> None:
        """Refuse a write that would cross the configured limits (the caller records the loss as a gap)."""
        if self.database_bytes() >= self.config.max_database_bytes:
            raise CapacityExceededError("database_size_limit", "the database reached its configured size limit")
        if shutil.disk_usage(self.config.directory).free < self.config.min_free_bytes:
            raise CapacityExceededError("disk_space_low", "free disk space is below the configured minimum")

    def check_optional_capacity(self) -> None:
        """``check_capacity`` for a write that must not compete with telemetry: refused while a last share of the
        database size (1/32) or of the free disk space (the same amount) is still left for ingestion."""
        reserve = self.config.max_database_bytes // OPTIONAL_WRITE_RESERVE
        if self.database_bytes() >= self.config.max_database_bytes - reserve:
            raise CapacityExceededError("database_size_limit", "the rest of the database size is kept for telemetry")
        if shutil.disk_usage(self.config.directory).free < self.config.min_free_bytes + reserve:
            raise CapacityExceededError("disk_space_low", "the rest of the free disk space is kept for telemetry")

    # ------------------------------------------------------------------------------------- devices
    def ensure_device(self, transport_kind: TransportKind, peer_ref: str) -> DeviceRegistration:
        """The device registered for this transport peer (created on first use) and its persisted gate history."""
        with self._tx() as conn:
            grant = storage_grant(conn)
            row = conn.execute(
                select(devices).where(devices.c.transport_kind == transport_kind.value, devices.c.peer_ref == peer_ref)
            ).one_or_none()
            if row is None:
                device_id = new_id("dev")
                pk = conn.execute(
                    insert(devices).values(
                        device_id=device_id,
                        transport_kind=transport_kind.value,
                        peer_ref=peer_ref,
                        registered_at=iso(self._clock()),
                    )
                ).inserted_primary_key
                return DeviceRegistration(DeviceRef(_pk(pk), device_id, transport_kind, grant), None, [])
            history = conn.execute(select(boots).where(boots.c.device_pk == row.id).order_by(boots.c.touched_seq)).all()
            identity = (
                None if row.last_identity_json is None else DeviceInfo.model_validate_json(row.last_identity_json)
            )
            return DeviceRegistration(
                DeviceRef(row.id, row.device_id, transport_kind, grant),
                identity,
                [
                    BootSnapshot(
                        b.boot_id, b.generation, b.had_session, b.inference_floor, b.event_floor, b.max_device_ms
                    )
                    for b in history
                ],
                revoked=row.revoked_at is not None,
                reauthorisation_required=row.reauthorisation_required_at is not None,
            )

    # --------------------------------------------------------------------------------------- writing
    def write_batch(self, batch: WriteBatch) -> BatchOutcome:
        """Apply one batch in one transaction. A batch already committed (same ``batch_id``) changes nothing and
        reports what its commit stored, so a retry after a commit whose acknowledgement was lost is harmless.

        Every envelope must have been recorded under the consent to local storage that is in force in this very
        transaction (``DeviceRef.storage_grant``); otherwise nothing of the batch is stored (``StorageConsentError``).
        Whoever queued the batch before a withdrawal therefore cannot have it written after the withdrawal, nor after
        one that began and is not stored (``permitted_storage_grant``)."""
        out = BatchOutcome(batch.batch_id)
        with self._tx() as conn:
            if (done := _committed(conn, batch.batch_id)) is not None:
                return done
            grant = self.permitted_storage_grant(conn)
            if grant is None or any(env.device.storage_grant != grant for env in batch.envelopes):
                raise StorageConsentError("no consent to local storage is in force for this batch")
            for env in batch.envelopes:
                _EnvelopeWriter(self, conn, env, out).apply()
            conn.execute(
                insert(ingest_batches).values(
                    batch_id=batch.batch_id,
                    committed_at=iso(self._clock()),
                    records_inserted=out.inserted,
                    duplicates=out.duplicates,
                    conflicts=out.conflicts,
                    gaps_inserted=out.gaps_inserted,
                )
            )
            for name, n in (
                ("records_persisted", out.inserted),
                ("records_duplicate", out.duplicates),
                ("records_conflict", out.conflicts),
                ("gaps_persisted", out.gaps_inserted),
                ("origin_violations", out.origin_violations),
            ):
                self._count(conn, name, n)
        return out

    def committed_batch(self, batch_id: str) -> BatchOutcome | None:
        """What the commit of this batch stored, or None if it did not take place (writer thread)."""
        with self._require_writer().connect() as conn:
            return _committed(conn, batch_id)

    # ------------------------------------------------------------------------------- consent, retention
    def permitted_storage_grant(self, conn: Connection) -> int | None:
        """The revision of the consent under which this transaction may store what a device sent or the user wrote, or
        None. Both the row and the register are asked: from the moment a withdrawal begins (``withdrawing``) the row
        alone permits nothing, also when the withdrawal could not be stored. A transaction that has asked already is
        completed; the writer runs one job at a time, so the withdrawal is stored, or fails, after it."""
        grant = storage_grant(conn)
        return grant if self.consent.permits(ConsentPurpose.LOCAL_STORAGE, grant) else None

    def protect_withdrawal(self, purpose: ConsentPurpose) -> bool:
        """Keep a withdrawal that has begun beside the database until the database holds it
        (``persistence/withdrawals.py``). Any thread: it does not wait for the writer. Whether a restart now keeps the
        withdrawal. It covers one change after the last that was published, which is the most that can have been
        committed without anybody knowing."""
        revision = self.consent.last_revision(purpose) + 1
        return self.withdrawals.add(purpose, revision, lambda: not self.consent.settled(purpose))

    def change_consent(self, purpose: ConsentPurpose, decision: Decision) -> ConsentState:
        """Record the user's decision and publish what is committed (writer thread). Withdrawing the consent to local
        storage also ends what is being recorded, in the same transaction: the open connections are closed with that
        cause and their sessions become ``idle``; stored records stay.

        A withdrawal is kept beside the database before it is written, and until it is (``protect_withdrawal``).

        If the transaction reports a failure, nothing is permitted until the row was read back: a commit whose result
        was lost did take place. Otherwise the failure is raised. The register then says what is stored after a failed
        grant, and nothing after a failed withdrawal: the stored grant must not be used against the user's decision."""
        least = 0
        if decision == "granted":
            least = self.withdrawals.above(purpose)
        else:
            self.consent.withdrawing(purpose)
            if not self.withdrawals.protected(purpose) and not self.protect_withdrawal(purpose):
                log_event(_log, OperationalEvent.PRIVACY_WITHDRAWAL_UNPROTECTED, logging.WARNING, purpose=purpose.value)
        try:
            with self._tx() as conn:
                now = iso(self._clock())
                state, changed = decide(conn, purpose, decision, now, least)
                if changed and purpose is ConsentPurpose.LOCAL_STORAGE and decision == "withdrawn":
                    self._end_recording(conn, now)
        except Exception:
            self.consent.unsettle(purpose)
            state = self.stored_consent(purpose)
            if not (state.in_force if decision == "granted" else state.status == decision):
                if decision == "granted":
                    self.consent.publish(state)
                raise
        self.consent.publish(state)
        self.withdrawals.settle(purpose)
        return state

    def stored_consent(self, purpose: ConsentPurpose) -> ConsentState:
        """What the database holds now (writer thread)."""
        with self._require_writer().connect() as conn:
            return read_consents(conn)[purpose]

    def refresh_consent(self, purposes: Iterable[ConsentPurpose] = ConsentPurpose) -> None:
        """Publish what the database holds now (writer thread)."""
        for purpose in purposes:
            self.consent.publish(self.stored_consent(purpose))

    def distrust(self, conn: Connection) -> None:
        """This database may be older than decisions made since: treat it like a restored one, in the caller's
        transaction (``refresh_consent`` after its commit)."""
        now = iso(self._clock())
        end_grants(conn, now, restored=True)
        retention.clear_limit(conn, now)

    @staticmethod
    def retention_settings(conn: Connection) -> retention.StoredRetention:
        return retention.read_settings(conn)

    def replace_retention(self, records_days: int | None, logs_days: int) -> retention.StoredRetention:
        """Store the setting (writer thread). It deletes nothing itself: the scheduled job applies it."""
        with self._tx() as conn:
            return retention.replace_settings(conn, records_days, logs_days, iso(self._clock()))

    def retention_step(self, now: datetime, *, limit: int) -> retention.RetentionStep:
        """One bounded transaction of the stored retention (writer thread; ``persistence/retention.py``)."""
        with self._tx() as conn:
            return retention.step(conn, lambda days: iso(now - timedelta(days=days)), iso(self._clock()), limit)

    # --------------------------------------------------------------------------------------- reading
    def reader(self) -> StoreReader:
        return StoreReader(self._require_reader(), self._snapshots)

    def stop_reading(self) -> int:
        """Refuse new read snapshots (``storage_not_open``); returns how many are still open."""
        return self._snapshots.refuse()

    def interrupt_reads(self) -> int:
        """Stop the statements that open snapshots are running; returns how many snapshots are open."""
        self._snapshots.interrupt()
        return self._snapshots.active

    # ------------------------------------------------------------------------------- backup / restore
    def backup(self, reason: str = "on_request") -> BackupInfo:
        return self._backup_locked(reason=reason)

    def _backup_locked(self, *, reason: str) -> BackupInfo:
        key = self._key
        if key is None:
            raise StorageError("storage_not_open", "the store is not open")
        self.backup_dir.mkdir(mode=0o700, exist_ok=True)
        self._remove_partial_backups()
        stamp = self._clock().astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        name = f"backup-{stamp}-{secrets.token_hex(3)}"
        target = check_file(self.backup_dir / f"{name}.db")
        partial = check_file(self.backup_dir / f"{name}.partial")
        # A backup is about the size of the database: refuse before writing rather than fill the disk.
        if shutil.disk_usage(self.backup_dir).free < self.database_bytes() + self.config.min_free_bytes:
            raise CapacityExceededError(
                "disk_space_low", "not enough free disk space for a backup; nothing was written"
            )
        try:
            raw = self._require_writer().raw_connection()
            try:
                drv: Any = raw.driver_connection
                drv.execute("PRAGMA wal_checkpoint(PASSIVE)")
                drv.execute("ATTACH DATABASE ? AS backup_target KEY ?", (str(partial), key.raw_key_text()))
                try:
                    drv.execute("SELECT sqlcipher_export('backup_target')")
                finally:
                    drv.execute("DETACH DATABASE backup_target")
            finally:
                raw.close()
            revision = verify_database_file(partial, key)
            os.replace(partial, target)
        except StorageError:
            partial.unlink(missing_ok=True)
            raise
        except (*DRIVER_ERRORS, DBAPIError, OSError):
            partial.unlink(missing_ok=True)
            raise StorageError(
                "backup_failed", "the backup could not be written (disk full or I/O error); the database is unchanged"
            ) from None
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        info = BackupInfo(name, target, key.key_id, revision, digest, target.stat().st_size, iso(self._clock()))
        manifest = {
            "format": "auralis-backup",
            "version": 1,
            "name": name,
            "created_at": info.created_at,
            "reason": reason,
            "key_id": info.key_id,
            "schema_revision": revision,
            "sha256": digest,
            "bytes": info.bytes,
        }
        # The manifest makes the backup usable; it is written whole or not at all (a torn manifest must never stop
        # listing, pruning or the next backup).
        manifest_partial = check_file(self.backup_dir / f"{name}.json.partial")
        manifest_partial.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        os.replace(manifest_partial, self.backup_dir / f"{name}.json")
        self._prune_backups()
        log_event(_log, OperationalEvent.STORAGE_BACKUP_WRITTEN, reason=reason, bytes=info.bytes, schema=revision)
        return info

    def list_backups(self) -> list[dict[str, Any]]:
        """Complete backups: a valid manifest and its database file. Anything else in the backup directory is listed
        by ``incomplete_backups`` and never used, pruned or deleted here."""
        if not self.backup_dir.exists():
            return []
        out = []
        for p in sorted(self.backup_dir.glob("backup-*.json")):
            doc = _manifest(p)
            if doc is not None and (self.backup_dir / f"{doc['name']}.db").is_file():
                out.append(doc)
        return out

    def incomplete_backups(self) -> list[str]:
        """Files in the backup directory that are not part of a complete backup (an interrupted backup, a manifest
        without its database or a database without a valid manifest), for the operator to inspect. Never restored."""
        if not self.backup_dir.exists():
            return []
        complete = {f"{doc['name']}{suffix}" for doc in self.list_backups() for suffix in (".db", ".json")}
        return sorted(p.name for p in self.backup_dir.iterdir() if p.name not in complete)

    def _remove_partial_backups(self) -> None:
        """Remove the temporary files of earlier backups that were interrupted before they became usable
        (``*.partial``: never verified, never listed, never restorable; still encrypted). Complete backups and
        anything else are left alone."""
        removed = [p for p in self.backup_dir.glob("backup-*.partial") if p.is_file()]
        for p in removed:
            p.unlink()
        if removed:
            with self._tx() as conn:
                self._event(conn, "backup_partial_removed", f"{len(removed)} interrupted backup files removed")

    def _prune_backups(self) -> None:
        manifests = self.list_backups()
        for doc in manifests[: max(0, len(manifests) - self.config.backup_count)]:
            for suffix in (".db", ".json"):
                (self.backup_dir / f"{doc['name']}{suffix}").unlink(missing_ok=True)
        keep = {doc["key_id"] for doc in self.list_backups()}
        self._require_ring().drop_retired("database", keep)

    # ---------------------------------------------------------------------------------- key rotation
    def rotate_database_key(self) -> str:
        """Re-encrypt the database with a new key. Crash-safe: the new key is written (pending) before the database
        changes, and promoted only after; ``open`` resolves an interruption at either point."""
        ring = self._require_ring()
        new = ring.begin_rotation("database")
        raw = self._require_writer().raw_connection()
        try:
            drv: Any = raw.driver_connection
            drv.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            drv.execute(f"PRAGMA rekey = {new.sql_literal()}")
        finally:
            raw.close()
        ring.complete_rotation("database")
        self._dispose()
        self._key = ring.active("database")
        self._writer = writer_engine(self.db_path, self._key)
        self._reader = reader_engine(self.db_path, self._key)
        with self._tx() as conn:
            self._event(conn, "database_key_rotated", f"active key {self._key.key_id}")
        log_event(_log, OperationalEvent.STORAGE_KEY_ROTATED, purpose="database")
        return self._key.key_id

    def rotate_cursor_key(self) -> None:
        """Replace the cursor key; every issued cursor becomes invalid (clients resynchronise)."""
        ring = self._require_ring()
        ring.begin_rotation("cursor")
        ring.complete_rotation("cursor")
        ring.drop_retired("cursor", set())
        with self._tx() as conn:
            self._set_meta(conn, "cursor_epoch", str(secrets.randbits(32)))
            self._event(conn, "cursor_key_rotated", "issued cursors invalidated")
        log_event(_log, OperationalEvent.STORAGE_KEY_ROTATED, purpose="cursor")

    def cursor_key(self) -> SecretKey:
        return self._require_ring().active("cursor")

    # ---------------------------------------------------------------------------- retention / deletion
    def delete_sessions(self, session_ids: list[str], *, reason: str) -> dict[str, int]:
        """Delete recording sessions with their records, gaps and annotations in one transaction, append a tombstone
        per session to the change feed and raise the feed floor so older cursors expire. Then ``VACUUM`` so freed
        pages do not keep the data (backups keep it until they rotate out; the caller says so to the user)."""
        if reason not in DELETION_REASONS:
            raise ValueError(f"deletion reason must be one of {sorted(DELETION_REASONS)}")
        counts = {"sessions": 0, "records": 0, "gaps": 0, "annotations": 0}
        with self._tx() as conn:
            now = iso(self._clock())
            for sid in session_ids:
                s = conn.execute(select(recording_sessions).where(recording_sessions.c.session_id == sid)).one_or_none()
                if s is None:
                    continue
                counts["records"] += conn.execute(
                    records.delete().where(records.c.recording_session_pk == s.id)
                ).rowcount
                counts["gaps"] += conn.execute(gaps.delete().where(gaps.c.recording_session_pk == s.id)).rowcount
                counts["annotations"] += conn.execute(
                    user_annotations.delete().where(user_annotations.c.recording_session_pk == s.id)
                ).rowcount
                retention.leave_feed(conn, s, now)
                conn.execute(change_log.delete().where(change_log.c.session_id == sid))
                conn.execute(recording_sessions.delete().where(recording_sessions.c.id == s.id))
                counts["sessions"] += 1
            conn.execute(
                insert(deletion_audit).values(
                    at=now,
                    reason=reason,
                    sessions_deleted=counts["sessions"],
                    records_deleted=counts["records"],
                    gaps_deleted=counts["gaps"],
                    annotations_deleted=counts["annotations"],
                )
            )
        self._outside_transaction("VACUUM")
        return counts

    def apply_retention(self, older_than: datetime) -> dict[str, int]:
        """Delete recording sessions whose last record is older than ``older_than`` (whole sessions only). A session
        with an open connection (``active``) is never deleted; an ``idle`` one is: its device may never return, and
        if it does, its records start a new session row (boot history is kept, so reconstruction is unaffected).

        This is the manual command for a stopped gateway, with a limit of its own; the stored setting is applied by the
        scheduled job (``retention_step``). What that job had begun to erase is finished first."""
        with self._require_writer().connect() as conn:
            expiring = conn.execute(select(func.count()).select_from(recording_sessions).where(not_(KEPT))).scalar_one()
        while expiring:
            with self._tx() as conn:
                expiring -= retention.erase_marked(conn, ERASE_ROWS).erased is not None
        with self._require_writer().connect() as conn:
            ids = [
                r[0]
                for r in conn.execute(
                    select(recording_sessions.c.session_id).where(
                        recording_sessions.c.state != "active",
                        recording_sessions.c.last_received_at < iso(older_than),
                    )
                )
            ]
        return self.delete_sessions(ids, reason="retention")


def _committed(conn: Connection, batch_id: str) -> BatchOutcome | None:
    done = conn.execute(select(ingest_batches).where(ingest_batches.c.batch_id == batch_id)).one_or_none()
    if done is None:
        return None
    out = BatchOutcome(batch_id, already_committed=True)
    out.inserted, out.duplicates = done.records_inserted, done.duplicates
    out.conflicts, out.gaps_inserted = done.conflicts, done.gaps_inserted
    return out


def storage_grant(conn: Connection) -> int | None:
    """The revision of the consent to local storage in force in this transaction, or None."""
    state = read_consents(conn)[ConsentPurpose.LOCAL_STORAGE]
    return state.revision if state.in_force else None


def _pk(key: Row[Any] | None) -> int:
    """The integer primary key of a single-row INSERT (SQLAlchemy returns one for every such INSERT on SQLite)."""
    if key is None:
        raise StorageError("storage_internal_error", "an insert returned no primary key")
    return int(key[0])


def verify_database_file(path: Path, key: SecretKey) -> str:
    """Open an encrypted database file read-only, check its integrity and return its schema revision.

    ``key`` is the key the file was written with. If it does not open the file, a page read on opening is damaged."""
    try:
        conn = open_encrypted(path, key, read_only=True)
    except StorageOpenError as e:
        if e.code != KEY_REJECTED:
            raise
        raise StorageError("backup_verification_failed", "the database copy could not be read") from None
    try:
        quick = [r[0] for r in conn.execute("PRAGMA quick_check").fetchall()]
        pages = conn.execute("PRAGMA cipher_integrity_check").fetchall()
        row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
    except DRIVER_ERRORS:
        # A damaged page fails its authentication before the checks can report it.
        raise StorageError("backup_verification_failed", "the database copy could not be read") from None
    finally:
        conn.close()
    if quick != ["ok"] or pages or row is None:
        raise StorageError("backup_verification_failed", "the database copy failed its integrity check")
    return str(row[0])


class _EnvelopeWriter:
    """Applies one envelope inside the batch transaction."""

    def __init__(self, store: TelemetryStore, conn: Connection, env: IngestEnvelope, out: BatchOutcome) -> None:
        self.s, self.conn, self.env, self.out = store, conn, env, out
        self.now = iso(store._clock())
        self.allowed = ALLOWED_ORIGINS[env.device.transport_kind]

    def apply(self) -> None:
        env = self.env
        for ev in env.events:
            if ev.kind != "closed":
                self._connection_event(ev)
        for rec in env.records:
            self._record(rec)
        for gap_id, gap in env.gaps:
            self._gap(gap_id, gap)
        for ev in env.events:
            if ev.kind == "closed":
                self._connection_event(ev)
        if env.boot is not None:
            self._boot(env.boot)
        if env.identity is not None:
            self.conn.execute(
                update(devices)
                .where(devices.c.id == env.device.device_pk)
                .values(last_identity_json=env.identity.model_dump_json(by_alias=True))
            )

    # --------------------------------------------------------------------------------- connections
    def _connection_pk(self, connection_id: str, at: str) -> int:
        row = self.conn.execute(
            select(connections.c.id).where(connections.c.connection_id == connection_id)
        ).one_or_none()
        if row is not None:
            return int(row.id)
        pk = self.conn.execute(
            insert(connections).values(connection_id=connection_id, device_pk=self.env.device.device_pk, opened_at=at)
        ).inserted_primary_key
        return _pk(pk)

    def _connection_event(self, ev: ConnectionEvent) -> None:
        at = iso(ev.at)
        pk = self._connection_pk(ev.connection_id, at)
        if ev.kind == "assessed" and ev.report is not None:
            self.conn.execute(
                update(connections)
                .where(connections.c.id == pk)
                .values(
                    verdict=ev.report.verdict,
                    boot_transition=None if ev.report.boot_transition is None else ev.report.boot_transition.value,
                    compatibility_json=ev.report.model_dump_json(),
                )
            )
        elif ev.kind == "closed":
            self.conn.execute(
                update(connections)
                .where(connections.c.id == pk, connections.c.closed_at.is_(None))
                .values(closed_at=at, close_cause=(ev.cause or "link_lost")[:64])
            )
            sess = self.conn.execute(
                select(connections.c.recording_session_pk).where(connections.c.id == pk)
            ).scalar_one_or_none()
            if sess is not None:
                self.conn.execute(
                    update(recording_sessions)
                    .where(recording_sessions.c.id == sess, recording_sessions.c.state == "active")
                    .values(state="idle")
                )

    # ------------------------------------------------------------------------------------ sessions
    def _session(self, rec: AdmittedRecord) -> Row[Any]:
        p = rec.provenance
        dev = self.env.device.device_pk
        row = self.conn.execute(
            select(recording_sessions).where(
                recording_sessions.c.device_pk == dev,
                recording_sessions.c.boot_id == p.boot_id,
                recording_sessions.c.boot_generation == p.boot_generation,
            )
        ).one_or_none()
        if row is not None:
            return row
        cause = self._termination_cause(p.connection_id)
        previous = self.conn.execute(
            select(recording_sessions.c.id, recording_sessions.c.session_id, recording_sessions.c.origin).where(
                recording_sessions.c.device_pk == dev, recording_sessions.c.state != "closed"
            )
        ).all()
        for prev in previous:
            self.conn.execute(
                update(recording_sessions)
                .where(recording_sessions.c.id == prev.id)
                .values(state="closed", termination_cause=cause, closed_at=self.now)
            )
            self._change("session", prev.session_id, prev.origin, prev.session_id)
        ident = self.env.identity
        session_id = new_id("ses")
        self.conn.execute(
            insert(recording_sessions).values(
                session_id=session_id,
                device_pk=dev,
                boot_id=p.boot_id,
                boot_generation=p.boot_generation,
                origin=p.origin.value,
                state="active",
                first_received_at=iso(p.received_at),
                last_received_at=iso(p.received_at),
                local_utc_offset_minutes=self.env.local_utc_offset_minutes,
                protocol_minor=p.protocol_minor,
                hardware_line=self._hardware_line(p.connection_id),
                board=None if ident is None else ident.board,
                hw_revision=None if ident is None else ident.hw_revision,
                fw_version=None if ident is None else ident.fw_version,
                source_digest32=None if ident is None else ident.source_digest32,
                model_identity=None
                if ident is None
                else f"{ident.model_config_id}/{ident.feature_spec}/{ident.model_digest}",
                diagnostic_build=p.diagnostic_build,
                device_ms_wraps=0,
                late_records=0,
            )
        )
        self._change("session", session_id, p.origin.value, session_id)
        return self.conn.execute(select(recording_sessions).where(recording_sessions.c.session_id == session_id)).one()

    def _report(self, connection_id: str) -> dict[str, Any] | None:
        raw = self.conn.execute(
            select(connections.c.compatibility_json).where(connections.c.connection_id == connection_id)
        ).scalar_one_or_none()
        return None if raw is None else dict(json.loads(raw))

    def _hardware_line(self, connection_id: str) -> str | None:
        report = self._report(connection_id)
        return None if report is None else report.get("hardware_line")

    def _termination_cause(self, connection_id: str) -> str:
        report = self._report(connection_id) or {}
        codes = {f.get("code") for f in report.get("findings", [])}
        if "boot_id_reuse_detected" in codes:
            return "boot_id_reused"
        if "device_time_regressed" in codes:
            return "device_time_regressed"
        transition = report.get("boot_transition")
        if transition in ("device_rebooted", "firmware_changed", "hardware_identity_changed"):
            return str(transition)
        return "superseded_by_new_boot"

    # ------------------------------------------------------------------------------------- records
    def _record(self, rec: AdmittedRecord) -> None:
        p = rec.provenance
        if p.origin not in self.allowed:
            self.out.origin_violations += 1
            return
        sess = self._session(rec)
        if sess.origin != p.origin.value:
            self.out.origin_violations += 1
            return
        digest = content_digest(rec)
        dev = self.env.device.device_pk
        same_key = self.conn.execute(
            select(records.c.id, records.c.content_digest, KEPT.label("kept"))
            .join(recording_sessions, recording_sessions.c.id == records.c.recording_session_pk)
            .where(records.c.device_pk == dev, records.c.record_key == p.record_key)
            .order_by(records.c.id)
        ).all()
        if any(r.content_digest == digest for r in same_key):
            self.out.duplicates += 1
            return
        if isinstance(rec, SessionStartRecord):
            self._unaccounted_loss(sess, rec)
        # A row of an expired session is about to be erased, and would take a record that refers to it along.
        conflict_of = next((r.id for r in same_key if r.kept), None)
        unwrapped, wraps, last_ms = self._unwrap(sess, p.device_built_ms)
        seq: int | None = None
        state: str | None = None
        if isinstance(rec, InferenceWindowRecord):
            seq, state = rec.window.device_seq, rec.window.inference.state
        elif isinstance(rec, DeviceEventRecord):
            seq = rec.event.event_seq
        conn_pk = self._connection_pk(p.connection_id, iso(p.received_at))
        pk = self.conn.execute(
            insert(records).values(
                device_pk=dev,
                recording_session_pk=sess.id,
                connection_pk=conn_pk,
                record_type=p.record_type.value,
                record_key=p.record_key,
                content_digest=digest,
                origin=p.origin.value,
                boot_id=p.boot_id,
                boot_generation=p.boot_generation,
                device_seq=seq,
                device_built_ms=p.device_built_ms,
                device_time_unwrapped_ms=unwrapped,
                received_at=iso(p.received_at),
                protocol_minor=p.protocol_minor,
                snapshot=p.snapshot,
                inference_state=state,
                is_conflict=conflict_of is not None,
                conflict_of=conflict_of,
                payload_json=rec.model_dump_json(),
            )
        ).inserted_primary_key
        record_pk = _pk(pk)
        late = sess.state == "closed"
        values: dict[str, Any] = {
            "last_received_at": max(sess.last_received_at, iso(p.received_at)),
            "last_device_ms": last_ms,
            "device_ms_wraps": wraps,
            "stored_records": sess.stored_records + 1,
        }
        if isinstance(rec, InferenceWindowRecord) and conflict_of is None:
            values |= self._window_totals(sess, rec, unwrapped)
        if late:
            values["late_records"] = sess.late_records + 1
        elif self._connection_open(conn_pk):
            values["state"] = "active"
        self.conn.execute(update(recording_sessions).where(recording_sessions.c.id == sess.id).values(**values))
        self.conn.execute(
            update(connections)
            .where(connections.c.id == conn_pk, connections.c.recording_session_pk.is_(None))
            .values(recording_session_pk=sess.id)
        )
        self.conn.execute(update(devices).where(devices.c.id == dev).values(last_seen_at=iso(p.received_at)))
        seq_no = self._change("record", str(record_pk), p.origin.value, sess.session_id)
        self.out.inserted += 1
        if late:
            TelemetryStore._count(self.conn, "late_records", 1)
        if conflict_of is not None:
            self.out.conflicts += 1
        self.out.committed.append(
            CommittedRecord(
                seq_no,
                self.env.device.device_id,
                sess.session_id,
                conflict_of is not None,
                rec,
                received_mono=self.env.received_mono,
            )
        )

    @staticmethod
    def _window_totals(sess: Row[Any], rec: InferenceWindowRecord, built_unwrapped: int) -> dict[str, Any]:
        """The session's coverage totals after one further window (0004_session_history applies the same rules to the
        rows it finds). The window's end on the unwrapped device clock is the build time less the window's age; a
        window that claims to end after its message was built is counted but does not extend the span."""
        column = f"windows_{rec.window.inference.state.value}"
        values = {column: getattr(sess, column) + 1}
        age = device_age_ms(rec.provenance.device_built_ms, rec.window.window_end_device_ms)
        if age < HALF_U32:
            end = built_unwrapped - age
            values["first_window_ms"] = end if sess.first_window_ms is None else min(sess.first_window_ms, end)
            values["last_window_ms"] = end if sess.last_window_ms is None else max(sess.last_window_ms, end)
        return values

    def _connection_open(self, conn_pk: int) -> bool:
        closed = self.conn.execute(select(connections.c.closed_at).where(connections.c.id == conn_pk)).scalar_one()
        return closed is None

    @staticmethod
    def _unwrap(sess: Row[Any], t: int) -> tuple[int, int, int]:
        """Extend a u32 device time monotonically within one boot generation: a decrease of more than 2**31 ms is a
        wraparound; a later record from before the newest wrap (an increase of more than 2**31) belongs to the
        previous lap. Returns (unwrapped ms, wraps, last raw ms)."""
        wraps, last = int(sess.device_ms_wraps), sess.last_device_ms
        if last is None:
            return t, wraps, t
        if t < last and last - t > HALF_U32:
            wraps += 1
            return wraps * U32 + t, wraps, t
        if t > last and t - last > HALF_U32 and wraps > 0:
            return (wraps - 1) * U32 + t, wraps, last
        return wraps * U32 + t, wraps, max(last, t) if (t >= last or last - t <= HALF_U32) else last

    def _unaccounted_loss(self, sess: Row[Any], rec: SessionStartRecord) -> None:
        """At a SESSION_START of a boot the gateway already knows: records the device produced before this session,
        did not report as missed, and that are not accounted for were lost after the device sent them (in transit,
        or received but not committed before a gateway interruption). Recorded as a sequence gap.

        The boot is known when records of the type are stored for its generation, or when the persisted boot
        evidence of the same generation includes an earlier SESSION_START (``boots.had_session``): that session
        start stated the next sequence numbers, so the floor is a boundary even with nothing of the type stored
        yet (a floor of zero then means the device had produced none). On a first observation of a boot (no such
        evidence) nothing is counted: what the device produced before the gateway first heard of it is not a loss
        the gateway can show.

        Accounted for is everything up to the larger of the highest stored sequence and the boot generation's
        persisted sequence floor (``boots``, written with every envelope and with the ingestion recovery batch:
        each record the gateway saw, stored or recorded as an ingestion loss, and each earlier SESSION_START, which
        accounted for its own range). Records are applied before the envelope's boot evidence, so the floor read
        here predates this SESSION_START. The device's missed count covers only the time since its previous session
        ended, which lies above that boundary. So a range is counted once, whatever the number of reconnections,
        gateway restarts or ingestion losses in between.

        Positions are recorded only when they are exact (the device reported nothing missed: every sequence number
        in the range is absent); otherwise only the count. A record restated later inside the range (a snapshot of
        the last window) leaves the gap as detected; its exact positions let a consumer reconcile."""
        ss = rec.session_start
        p = rec.provenance
        boot = self.conn.execute(
            select(boots.c.generation, boots.c.had_session, boots.c.inference_floor, boots.c.event_floor).where(
                boots.c.device_pk == self.env.device.device_pk, boots.c.boot_id == p.boot_id
            )
        ).one_or_none()
        floors: dict[RecordType, int] = {}
        earlier_session = False
        if boot is not None and boot.generation == p.boot_generation:
            floors = {RecordType.INFERENCE: boot.inference_floor, RecordType.EVENT: boot.event_floor}
            earlier_session = bool(boot.had_session)
        for rtype, kind, nxt, missed in (
            (RecordType.INFERENCE, GapKind.INFERENCE_SEQUENCE_GAP, ss.next_inference_seq, ss.inference_missed),
            (RecordType.EVENT, GapKind.EVENT_SEQUENCE_GAP, ss.next_event_seq, ss.events_missed),
        ):
            stored_max = self.conn.execute(
                select(func.max(records.c.device_seq)).where(
                    records.c.recording_session_pk == sess.id, records.c.record_type == rtype.value
                )
            ).scalar_one_or_none()
            if stored_max is None and not earlier_session:
                continue  # first observation: no boundary to count from
            accounted = max(-1 if stored_max is None else int(stored_max), floors.get(rtype, 0) - 1)
            unaccounted = (nxt - 1) - accounted - missed
            if unaccounted > 0:
                exact = missed == 0
                gap = DataGap(
                    kind=kind,
                    boot_id=p.boot_id,
                    boot_generation=p.boot_generation,
                    connection_id=p.connection_id,
                    records_missing=unaccounted,
                    record_type=rtype,
                    first_missing_seq=accounted + 1 if exact else None,
                    last_missing_seq=nxt - 1 if exact else None,
                    detected_at=p.received_at,
                    detail="sent before this session, not reported missed by the device, absent from storage "
                    "(lost in transit or not committed before a gateway interruption)",
                )
                self._gap(new_id("gap"), gap)

    # ----------------------------------------------------------------------------------------- gaps
    def _gap(self, gap_id: str, gap: DataGap) -> None:
        if self.conn.execute(select(gaps.c.id).where(gaps.c.gap_id == gap_id)).one_or_none() is not None:
            return
        dev = self.env.device.device_pk
        sess = None
        if gap.boot_id is not None and gap.boot_generation is not None:
            sess = self.conn.execute(
                select(recording_sessions.c.id, recording_sessions.c.session_id, recording_sessions.c.origin).where(
                    recording_sessions.c.device_pk == dev,
                    recording_sessions.c.boot_id == gap.boot_id,
                    recording_sessions.c.boot_generation == gap.boot_generation,
                )
            ).one_or_none()
        conn_pk = None if gap.connection_id is None else self._connection_pk(gap.connection_id, iso(gap.detected_at))
        origin = sess.origin if sess is not None else self.env.gap_origin.value
        self.conn.execute(
            insert(gaps).values(
                gap_id=gap_id,
                device_pk=dev,
                recording_session_pk=None if sess is None else sess.id,
                connection_pk=conn_pk,
                kind=gap.kind.value,
                record_type=None if gap.record_type is None else gap.record_type.value,
                records_missing=gap.records_missing,
                detected_at=iso(gap.detected_at),
                payload_json=gap.model_dump_json(),
            )
        )
        if sess is not None:
            self._gap_totals(sess.id, gap)
        self._change("gap", gap_id, origin, None if sess is None else sess.session_id)
        self.out.gaps_inserted += 1

    def _gap_totals(self, session_pk: int, gap: DataGap) -> None:
        """Add a gap to its session's coverage totals: the known inference counts the device or the sequence numbers
        report, and the durations the device reports. An unknown count or duration adds nothing (it is never 0)."""
        c = recording_sessions.c
        values: dict[str, Any] = {}
        if gap.kind in MISSING_WINDOW_KINDS and gap.record_type is RecordType.INFERENCE and gap.records_missing:
            values["windows_missing"] = c.windows_missing + gap.records_missing
        if gap.kind is GapKind.DISCONNECTED_INTERVAL and gap.device_duration_ms is not None:
            values["unobserved_ms"] = func.coalesce(c.unobserved_ms, 0) + gap.device_duration_ms
        if values:
            self.conn.execute(update(recording_sessions).where(c.id == session_pk).values(**values))

    # ----------------------------------------------------------------------------------------- boots
    def _boot(self, b: BootSnapshot) -> None:
        dev = self.env.device.device_pk
        touched = (
            self.conn.execute(
                select(func.coalesce(func.max(boots.c.touched_seq), 0)).where(boots.c.device_pk == dev)
            ).scalar_one()
            + 1
        )
        values = {
            "generation": b.generation,
            "had_session": b.had_session,
            "inference_floor": b.inference_floor,
            "event_floor": b.event_floor,
            "max_device_ms": b.max_device_ms,
            "touched_seq": touched,
        }
        if not self.conn.execute(
            update(boots).where(boots.c.device_pk == dev, boots.c.boot_id == b.boot_id).values(**values)
        ).rowcount:
            self.conn.execute(insert(boots).values(device_pk=dev, boot_id=b.boot_id, **values))

    # ------------------------------------------------------------------------------------ change log
    def _change(self, kind: str, entity_ref: str, origin: str, session_id: str | None) -> int:
        pk = self.conn.execute(
            insert(change_log).values(
                device_pk=self.env.device.device_pk,
                origin=origin,
                kind=kind,
                entity_ref=entity_ref,
                session_id=session_id,
                committed_at=self.now,
            )
        ).inserted_primary_key
        seq = _pk(pk)
        if self.out.first_change_seq is None:
            self.out.first_change_seq = seq
        self.out.last_change_seq = seq
        return seq


@dataclass(frozen=True)
class ChangeRow:
    change_seq: int
    device_id: str
    origin: str
    kind: str
    entity_ref: str
    session_id: str | None
    committed_at: str
    payload_json: str | None


@dataclass(frozen=True)
class FeedView:
    """One page of the change feed with the state it must be checked against, all read in one snapshot: a
    deletion commits either wholly before it (the raised floor is in ``feed_floor``) or wholly after it (the rows
    are those before the deletion)."""

    cursor_epoch: int
    feed_floor: int
    high_watermark: int
    rows: list[ChangeRow]


class StoreReader:
    """Read-only queries. Every query names the origins it may return: there is no query that mixes origins by
    default (origin isolation at retrieval)."""

    def __init__(self, engine: Engine, snapshots: SnapshotGate) -> None:
        self._engine = engine
        self._snapshots = snapshots

    @contextmanager
    def snapshot(self) -> Iterator[Connection]:
        """One read transaction: a consistent snapshot while the writer continues (WAL). The store cannot close
        before it has ended."""
        try:
            with self._snapshots.snapshot(self._engine) as conn:
                yield conn
        except SnapshotsRefusedError:
            raise StorageError("storage_not_open", "the store is closing") from None

    @staticmethod
    def _origins(origins: frozenset[DataOrigin]) -> list[str]:
        if not origins:
            raise ValueError("a query must name at least one origin")
        return sorted(o.value for o in origins)

    def metadata(self) -> dict[str, str]:
        with self.snapshot() as conn:
            return {r.name: r.value for r in conn.execute(select(storage_metadata))}

    def counters(self) -> dict[str, int]:
        with self.snapshot() as conn:
            found = {r.name: int(r.value) for r in conn.execute(select(ingest_counters))}
        return {name: found.get(name, 0) for name in COUNTERS}

    def max_change_seq(self) -> int:
        with self.snapshot() as conn:
            return self._max_change_seq(conn)

    @staticmethod
    def _max_change_seq(conn: Connection) -> int:
        return int(conn.execute(select(func.coalesce(func.max(change_log.c.change_seq), 0))).scalar_one())

    def feed_view(
        self,
        *,
        after: int,
        high_watermark: int,
        origins: frozenset[DataOrigin],
        device_id: str | None,
        limit: int,
    ) -> FeedView:
        """The cursor epoch, the feed floor, the traversal's watermark (``high_watermark``, or the current end when
        it is 0) and up to ``limit`` changes after ``after``, from one read snapshot."""
        with self.snapshot() as conn:
            meta = {r.name: r.value for r in conn.execute(select(storage_metadata))}
            hw = high_watermark or self._max_change_seq(conn)
            rows = self._changes(conn, after=after, up_to=hw, origins=origins, device_id=device_id, limit=limit)
        return FeedView(int(meta["cursor_epoch"]), int(meta["feed_floor"]), hw, rows)

    def changes(
        self,
        *,
        after: int,
        up_to: int,
        origins: frozenset[DataOrigin],
        device_id: str | None,
        limit: int,
    ) -> list[ChangeRow]:
        """Change-log rows with ``after < change_seq <= up_to`` in the scope, in commit order, at most ``limit``."""
        with self.snapshot() as conn:
            return self._changes(conn, after=after, up_to=up_to, origins=origins, device_id=device_id, limit=limit)

    def _changes(
        self,
        conn: Connection,
        *,
        after: int,
        up_to: int,
        origins: frozenset[DataOrigin],
        device_id: str | None,
        limit: int,
    ) -> list[ChangeRow]:
        q = (
            select(
                change_log,
                devices.c.device_id,
                records.c.payload_json.label("record_json"),
                gaps.c.payload_json.label("gap_json"),
            )
            .join(devices, devices.c.id == change_log.c.device_pk)
            .outerjoin(
                records,
                (change_log.c.kind == "record")
                & (records.c.id == func.cast(change_log.c.entity_ref, records.c.id.type)),
            )
            .outerjoin(gaps, (change_log.c.kind == "gap") & (gaps.c.gap_id == change_log.c.entity_ref))
            .where(
                change_log.c.change_seq > after,
                change_log.c.change_seq <= up_to,
                change_log.c.origin.in_(self._origins(origins)),
                or_(
                    change_log.c.session_id.is_(None),
                    change_log.c.session_id.not_in(select(recording_sessions.c.session_id).where(not_(KEPT))),
                ),
            )
            .order_by(change_log.c.change_seq)
            .limit(limit)
        )
        if device_id is not None:
            q = q.where(devices.c.device_id == device_id)
        rows = conn.execute(q).all()
        return [
            ChangeRow(
                r.change_seq,
                r.device_id,
                r.origin,
                r.kind,
                r.entity_ref,
                r.session_id,
                r.committed_at,
                r.record_json if r.kind == "record" else r.gap_json if r.kind == "gap" else None,
            )
            for r in rows
        ]

    def sessions(self, *, device_id: str, origins: frozenset[DataOrigin]) -> list[dict[str, Any]]:
        q = (
            select(recording_sessions, devices.c.device_id)
            .join(devices, devices.c.id == recording_sessions.c.device_pk)
            .where(devices.c.device_id == device_id, recording_sessions.c.origin.in_(self._origins(origins)), KEPT)
            .order_by(recording_sessions.c.first_received_at, recording_sessions.c.id)
        )
        with self.snapshot() as conn:
            return [dict(r._mapping) for r in conn.execute(q)]

    def session_records(
        self,
        session_id: str,
        *,
        origins: frozenset[DataOrigin],
        record_type: RecordType | None = None,
        after_id: int = 0,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """Keyset pagination by row id (insertion order); within a boot the device sequence orders windows."""
        q = (
            select(records)
            .join(recording_sessions, recording_sessions.c.id == records.c.recording_session_pk)
            .where(
                recording_sessions.c.session_id == session_id,
                records.c.origin.in_(self._origins(origins)),
                records.c.id > after_id,
                KEPT,
            )
            .order_by(records.c.id)
            .limit(limit)
        )
        if record_type is not None:
            q = q.where(records.c.record_type == record_type.value)
        with self.snapshot() as conn:
            return [dict(r._mapping) for r in conn.execute(q)]

    def session_gaps(self, session_id: str, *, origins: frozenset[DataOrigin]) -> list[dict[str, Any]]:
        q = (
            select(gaps)
            .join(recording_sessions, recording_sessions.c.id == gaps.c.recording_session_pk)
            .where(
                recording_sessions.c.session_id == session_id,
                recording_sessions.c.origin.in_(self._origins(origins)),
                KEPT,
            )
            .order_by(gaps.c.id)
        )
        with self.snapshot() as conn:
            return [dict(r._mapping) for r in conn.execute(q)]

    def device_gaps(self, device_id: str) -> list[dict[str, Any]]:
        q = (
            select(gaps)
            .join(devices, devices.c.id == gaps.c.device_pk)
            .where(devices.c.device_id == device_id)
            .order_by(gaps.c.id)
        )
        with self.snapshot() as conn:
            return [dict(r._mapping) for r in conn.execute(q)]

    def connections(self, device_id: str) -> list[dict[str, Any]]:
        q = (
            select(connections)
            .join(devices, devices.c.id == connections.c.device_pk)
            .where(devices.c.device_id == device_id)
            .order_by(connections.c.id)
        )
        with self.snapshot() as conn:
            return [dict(r._mapping) for r in conn.execute(q)]

    def record_counts(self, *, origins: frozenset[DataOrigin], device_id: str | None = None) -> dict[str, int]:
        q = (
            select(records.c.record_type, func.count())
            .join(recording_sessions, recording_sessions.c.id == records.c.recording_session_pk)
            .where(records.c.origin.in_(self._origins(origins)), KEPT)
            .group_by(records.c.record_type)
        )
        if device_id is not None:
            q = q.join(devices, devices.c.id == records.c.device_pk).where(devices.c.device_id == device_id)
        with self.snapshot() as conn:
            return {r[0]: int(r[1]) for r in conn.execute(q)}

    def checkpoint(self, consumer_id: str, scope_digest: str) -> int | None:
        with self.snapshot() as conn:
            return conn.execute(
                select(sync_checkpoints.c.position).where(
                    sync_checkpoints.c.consumer_id == consumer_id, sync_checkpoints.c.scope_digest == scope_digest
                )
            ).scalar_one_or_none()

    def storage_events(self) -> list[dict[str, Any]]:
        with self.snapshot() as conn:
            return [dict(r._mapping) for r in conn.execute(select(storage_events).order_by(storage_events.c.id))]

    def integrity_summary(self) -> dict[str, int]:
        """Invariants that must hold for every committed state (used by tests, the demonstration and benchmarks)."""
        with self.snapshot() as conn:
            dup_rows = conn.execute(
                text(
                    "SELECT count(*) FROM (SELECT device_pk, record_key, content_digest FROM records "
                    "GROUP BY 1, 2, 3 HAVING count(*) > 1)"
                )
            ).scalar_one()
            orphan_changes = conn.execute(
                text(
                    "SELECT count(*) FROM change_log c WHERE (c.kind = 'record' AND NOT EXISTS "
                    "(SELECT 1 FROM records r WHERE r.id = CAST(c.entity_ref AS INTEGER))) OR (c.kind = 'gap' AND "
                    "NOT EXISTS (SELECT 1 FROM gaps g WHERE g.gap_id = c.entity_ref))"
                )
            ).scalar_one()
            unannounced = conn.execute(
                text(
                    "SELECT count(*) FROM records r WHERE NOT EXISTS (SELECT 1 FROM change_log c WHERE "
                    "c.kind = 'record' AND CAST(c.entity_ref AS INTEGER) = r.id)"
                )
            ).scalar_one()
            mixed_origin = conn.execute(
                text(
                    "SELECT count(*) FROM records r JOIN recording_sessions s ON s.id = r.recording_session_pk "
                    "WHERE r.origin <> s.origin"
                )
            ).scalar_one()
        return {
            "duplicate_identity_rows": int(dup_rows),
            "change_rows_without_entity": int(orphan_changes),
            "records_without_change_row": int(unannounced),
            "records_with_mixed_origin": int(mixed_origin),
        }


def write_checkpoint(store: TelemetryStore, consumer_id: str, scope_digest: str, position: int) -> None:
    """Durably record that ``consumer_id`` has applied the feed up to ``position`` (never moves backwards)."""
    with store._tx() as conn:
        row = conn.execute(
            select(sync_checkpoints.c.position).where(
                sync_checkpoints.c.consumer_id == consumer_id, sync_checkpoints.c.scope_digest == scope_digest
            )
        ).scalar_one_or_none()
        now = iso(store._clock())
        if row is None:
            conn.execute(
                insert(sync_checkpoints).values(
                    consumer_id=consumer_id, scope_digest=scope_digest, position=position, updated_at=now
                )
            )
        elif position > row:
            conn.execute(
                update(sync_checkpoints)
                .where(sync_checkpoints.c.consumer_id == consumer_id, sync_checkpoints.c.scope_digest == scope_digest)
                .values(position=position, updated_at=now)
            )


#: Backup names as ``TelemetryStore.backup`` writes them; anything else (a path, ``..``) is refused before any file
#: is touched.
BACKUP_NAME: Final = re.compile(r"backup-\d{8}T\d{12}Z-[0-9a-f]{6}")


def restore_backup(
    config: StorageConfig,
    protector: KeyProtector,
    name: str,
    *,
    clock: Callable[[], datetime] = _utc_now,
) -> dict[str, Any]:
    """Offline restore (the store must not be open in any process): verify the backup against its manifest, copy it,
    re-encrypt the copy with the active database key if it was written under an older one, give it a new cursor
    epoch (every issued cursor expires: consumers resynchronise), revoke every application client it holds
    (``state_rollback``: a backup knows credentials that were rotated out or revoked since it was written, and the
    rollback anchor may be behind; telemetry, devices and sessions are kept as they are), then swap it in.

    A database and its journal files cannot be replaced in one atomic step, so the swap is a recorded sequence:

    1. the verified copy is prepared as ``gateway.db.restoring``, in one transaction (nothing else is touched yet), so
       an interruption at any later step never puts a copy with active clients in place;
    2. a new directory ``replaced/<time>`` is created exclusively (a second restore in the same instant gets
       ``<time>-2``: an earlier displaced database is never overwritten) and ``restore-intent.json`` records it;
    3. the database, then each journal file, moves into that directory under its own name. A file that would land
       on an existing one stops the restore (``restore_conflict``), so nothing is overwritten and no journal file
       is left beside the database path: an old write-ahead log is never paired with the restored database;
    4. the copy is moved into place and the intent record is removed.

    While the intent record exists the store refuses to open (``restore_incomplete``). Repeating the restore after
    an interruption at any step reuses the recorded directory, so the displaced database and its journal files stay
    together. The displaced files are never deleted automatically."""
    if not BACKUP_NAME.fullmatch(name):
        raise StorageError("backup_not_found", "no backup with that name")
    directory = check_storage_dir(config.directory)
    lock = StoreLock(directory / LOCK_NAME)
    try:
        lock.acquire()
    except StorageLockedError as e:
        raise StorageError(e.code, "the store is open in another process; stop the gateway first") from None
    try:
        intent = pending_restore(directory)
        source, manifest, backup_key, active = _verified_backup(directory, name, protector)
        staging = check_file(directory / f"{DB_NAME}.restoring")
        for p in (staging, *_sidecars(staging)):
            p.unlink(missing_ok=True)
        shutil.copyfile(source, staging)
        try:
            revoked, consents = _prepare_restored_copy(staging, backup_key, active, f"restored {name}", clock)
        except DRIVER_ERRORS:
            raise StorageError("restore_failed", "the restored copy could not be prepared") from None
        verify_database_file(staging, active)
        group = _set_aside_group(directory, intent, name, clock)
        replaced = _set_aside(directory, group)
        for p in _sidecars(staging):
            p.unlink(missing_ok=True)
        os.replace(staging, directory / DB_NAME)
        (directory / RESTORE_INTENT).unlink()
        return {
            "restored": name,
            "schema_revision": manifest.get("schema_revision"),
            "replaced": replaced,
            "credential_clients_revoked": revoked,
            "consents_to_renew": consents,
        }
    finally:
        lock.release()


def _manifest(path: Path) -> dict[str, Any] | None:
    """A backup manifest, or None when it is not a valid one (torn, foreign or renamed)."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    if (
        not isinstance(doc, dict)
        or doc.get("format") != "auralis-backup"
        or doc.get("version") != 1
        or not isinstance(doc.get("name"), str)
        or not BACKUP_NAME.fullmatch(doc["name"])
        or path.name != f"{doc['name']}.json"
    ):
        return None
    return doc


def _sidecars(db: Path) -> list[Path]:
    return [db.with_name(db.name + s) for s in ("-wal", "-shm", "-journal")]


def _verified_backup(
    directory: Path, name: str, protector: KeyProtector
) -> tuple[Path, dict[str, Any], SecretKey, SecretKey]:
    """The backup file, its manifest, the key it was written with and the active database key, once the file
    matches its manifest and passes the integrity checks."""
    backups = directory / BACKUP_DIR
    manifest_path = check_file(backups / f"{name}.json")
    source = check_file(backups / f"{name}.db")
    if not manifest_path.exists() or not source.exists():
        raise StorageError("backup_not_found", "no backup with that name")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise StorageError("backup_manifest_invalid", "the backup manifest is not valid") from None
    if (
        not isinstance(manifest, dict)
        or manifest.get("format") != "auralis-backup"
        or manifest.get("version") != 1
        or manifest.get("name") != name
    ):
        raise StorageError("backup_manifest_invalid", "the backup manifest is not valid")
    if hashlib.sha256(source.read_bytes()).hexdigest() != manifest.get("sha256"):
        raise StorageError("backup_corrupted", "the backup does not match its manifest")
    ring = KeyRing.load(directory / KEY_RING_NAME, protector)
    backup_key = ring.by_id(str(manifest.get("key_id")))
    verify_database_file(source, backup_key)
    return source, manifest, backup_key, ring.active("database")


#: The credential tables' time format (``auth/repository.py``, ``ts``): fixed-width UTC to the microsecond.
CREDENTIAL_TIME_FORMAT: Final = "%Y-%m-%dT%H:%M:%S.%fZ"


def _prepare_restored_copy(
    staging: Path, backup_key: SecretKey, active: SecretKey, detail: str, clock: Callable[[], datetime]
) -> tuple[int, int]:
    """Re-encrypt the copy with the active key if needed, expire every cursor, revoke every application client and
    record the restore, in one transaction. Returns the number of clients revoked, and of the consents that end when the
    copy is next opened (``persistence/consent.py``)."""
    conn = open_encrypted(staging, backup_key)
    try:
        if backup_key.key_id != active.key_id:
            conn.execute(f"PRAGMA rekey = {active.sql_literal()}")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE storage_metadata SET value = ? WHERE name = 'cursor_epoch'", (str(secrets.randbits(32)),))
        conn.execute("UPDATE storage_metadata SET value = 'true' WHERE name = 'clean_shutdown'")
        revoked = _revoke_restored_clients(conn, clock())
        consents = _restored_grants(conn)
        # Device trust is reset when the copy is next opened, after its schema is current (an older backup may have
        # no column to mark): the marker travels inside the restored copy, so it is applied exactly once, with it.
        conn.execute("DELETE FROM storage_metadata WHERE name = ?", (DEVICE_TRUST_RESET,))
        conn.execute("INSERT INTO storage_metadata (name, value) VALUES (?, ?)", (DEVICE_TRUST_RESET, iso(clock())))
        conn.execute(
            "INSERT INTO storage_events (at, kind, detail) VALUES (?, 'backup_restored', ?)",
            (iso(clock()), f"{detail}; {revoked} application client(s) revoked, {consents} consent(s) to renew"),
        )
        conn.execute("COMMIT")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()
    return revoked, consents


def _restored_grants(conn: Any) -> int:
    """The grants a restored copy holds (none before the schema that stores them)."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'consent_records'").fetchone():
        return 0
    return int(conn.execute("SELECT count(*) FROM consent_records WHERE status = 'granted'").fetchone()[0])


def _revoke_restored_clients(conn: Any, now: datetime) -> int:
    """Revoke every active application client of a restored copy (a backup written before the authentication schema
    has none) and advance the credential revision, as ``auth/repository.py`` would (``revoke_all``)."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'auth_clients'").fetchone():
        return 0
    revoked = int(
        conn.execute(
            "UPDATE auth_clients SET revoked_at = ?, revoke_reason = 'state_rollback' WHERE revoked_at IS NULL",
            (now.astimezone(UTC).strftime(CREDENTIAL_TIME_FORMAT),),
        ).rowcount
    )
    conn.execute("UPDATE auth_refresh_tokens SET state = 'retired' WHERE state = 'current'")
    # an ended family keeps only its last digest, as auth/repository.py does when it ends one
    conn.execute(
        "DELETE FROM auth_refresh_tokens WHERE generation < "
        "(SELECT refresh_generation FROM auth_clients WHERE auth_clients.id = auth_refresh_tokens.client_pk)"
    )
    if revoked:
        row = conn.execute("SELECT value FROM storage_metadata WHERE name = 'credential_revision'").fetchone()
        if row is None:
            conn.execute("INSERT INTO storage_metadata (name, value) VALUES ('credential_revision', '1')")
        elif str(row[0]).isdigit():  # a malformed revision is left for the start-up validation to refuse
            conn.execute(
                "UPDATE storage_metadata SET value = ? WHERE name = 'credential_revision'", (str(int(row[0]) + 1),)
            )
    return revoked


#: A displaced-database directory: the restore's time to the microsecond, and a counter when that name exists.
SET_ASIDE_NAME: Final = re.compile(r"\d{8}T\d{12}Z(?:-\d{1,9})?")


def pending_restore(directory: Path) -> dict[str, Any] | None:
    """The record of an interrupted restore, or None. A record that cannot be read is an error: guessing which
    directory holds the displaced database could separate it from its journal files."""
    path = check_file(directory / RESTORE_INTENT)
    if not path.exists():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        doc = None
    if (
        not isinstance(doc, dict)
        or doc.get("format") != "auralis-restore-intent"
        or doc.get("version") != 1
        or not isinstance(doc.get("set_aside"), str)
        or not SET_ASIDE_NAME.fullmatch(doc["set_aside"])
        or not isinstance(doc.get("backup"), str)
        or not BACKUP_NAME.fullmatch(doc["backup"])
    ):
        raise StorageError(
            "restore_intent_invalid", "an interrupted restore left a record that cannot be read; inspect replaced/"
        )
    return doc


def _private_dir(path: Path) -> Path:
    if is_link_or_reparse_point(path):
        raise StorageError("storage_file_is_link", f"{path.name} is a link or reparse point")
    path.mkdir(mode=0o700, exist_ok=True)
    return path


def _set_aside_group(directory: Path, intent: dict[str, Any] | None, name: str, clock: Callable[[], datetime]) -> Path:
    """The directory that receives the displaced database: the recorded one when an earlier attempt was
    interrupted, otherwise a new one created exclusively and recorded before any file moves."""
    parent = _private_dir(directory / REPLACED_DIR)
    if intent is not None:
        return _private_dir(parent / intent["set_aside"])
    stamp = clock().astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    for n in itertools.count(1):
        group = parent / (stamp if n == 1 else f"{stamp}-{n}")
        try:
            group.mkdir(mode=0o700)  # exclusive: an existing directory is never reused
        except FileExistsError:
            continue
        break
    doc = {"format": "auralis-restore-intent", "version": 1, "backup": name, "set_aside": group.name}
    try:
        atomic_write_bytes(directory / RESTORE_INTENT, json.dumps(doc, sort_keys=True).encode("utf-8"))
    except BaseException:
        if not (directory / RESTORE_INTENT).exists():  # nothing recorded, nothing moved: the directory is empty
            group.rmdir()  # (after a hard crash at this point it stays behind, empty and never reused)
        raise
    return group


def _set_aside(directory: Path, group: Path) -> str | None:
    """Move the database, then each journal file, into ``group`` (kept, never deleted, never written over).

    Returns the group's path relative to the storage directory, or None when there was nothing to move. A database
    already in the group means an earlier attempt moved it: a database at the main path is then the copy that
    attempt installed (the store refuses to open while the restore is incomplete, so nothing was written to it)
    and the caller replaces it."""
    db = directory / DB_NAME
    for cur in (db, *_sidecars(db)):
        dst = check_file(group / cur.name)
        if not cur.exists():
            continue
        if dst.exists():
            if cur == db and not any(p.exists() for p in _sidecars(db)):
                continue
            raise StorageError("restore_conflict", f"{cur.name} exists in both places; nothing is overwritten")
        os.replace(cur, dst)
    if not any(group.iterdir()):
        group.rmdir()  # an empty directory: nothing was displaced
        return None
    return f"{REPLACED_DIR}/{group.name}"
