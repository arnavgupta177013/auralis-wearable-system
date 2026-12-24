"""Registered devices, their latest persisted state and idempotency records: the queries of the application API.

Reads use the store's reader engine (WAL snapshots; callers run them on a worker thread, never on the event loop).
Writes run as one transaction each on the store's single writer thread (``IngestionService.call_writer``), like
every other write: a registration or revocation and its idempotency record commit together or not at all.

Every device row is a registered device: rows are created only by an explicit allow-listing of a transport peer
(``ensure_device`` through the gateway, or ``register`` here). The transport's peer reference stays inside the
encrypted database: it is never returned by these queries' public views, logged or put in an identifier.

Resource access (ADR-B11 conditions 5-6): queries that list or count take the accessible device set and apply it in
SQL before ordering and limiting, so an inaccessible device is never returned, counted or used as a page boundary.
Queries of records and gaps take the accessible origins and never return another origin.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

from sqlalchemy import Connection, and_, delete, func, insert, or_, select, update
from sqlalchemy.exc import IntegrityError

from ..ble.compatibility import TransportKind
from ..domain.common import DataOrigin
from ..domain.identity import DeviceInfo
from ..domain.records import DeviceStatusRecord, InferenceWindowRecord
from ..domain.sessions import CompatibilityReport, DataGap
from .schema import connections, devices, gaps, idempotency_records, recording_sessions, records, storage_events
from .store import TelemetryStore, iso, new_id

#: Device rows (revoked ones included: they keep their history) the registry accepts. Registration beyond it is
#: refused, which also bounds the idempotency records of the device operations (those of annotations are charged
#: to the storage allocated to annotations).
MAX_REGISTERED_DEVICES: Final = 64

TIME_FORMAT: Final = "%Y-%m-%dT%H:%M:%S.%fZ"


def parse_time(text: str) -> datetime:
    return datetime.strptime(text, TIME_FORMAT).replace(tzinfo=UTC)


def _opt_time(text: str | None) -> datetime | None:
    return None if text is None else parse_time(text)


class DeviceAlreadyRegisteredError(Exception):
    def __init__(self, device_id: str, *, revoked: bool) -> None:
        super().__init__("the peer is already registered")
        self.device_id = device_id
        self.revoked = revoked


class RegistryFullError(Exception):
    """The registry holds ``MAX_REGISTERED_DEVICES`` rows."""


class IdempotencyCollisionError(Exception):
    """An idempotency record for this scope was written meanwhile (never expected: requests of one scope are
    serialised in process and the store admits one process)."""


@dataclass(frozen=True)
class DeviceRow:
    pk: int
    device_id: str
    transport_kind: TransportKind
    peer_ref: str
    display_name: str | None
    registered_at: datetime
    last_seen_at: datetime | None
    revoked_at: datetime | None
    last_identity: DeviceInfo | None
    #: A restore brought this registration back and it has not been registered again since (``persistence/store.py``,
    #: ``DEVICE_TRUST_RESET``): it is not connected until it is.
    reauthorisation_required_at: datetime | None = None

    @property
    def revoked(self) -> bool:
        return self.revoked_at is not None

    @property
    def reauthorisation_required(self) -> bool:
        return self.reauthorisation_required_at is not None


@dataclass(frozen=True)
class SortKey:
    """Position in the device list: the most recently registered first, then the row id (unique: a total,
    deterministic order). Both are fixed when the device is registered, so the order never changes while a client
    pages (``last_seen_at`` changes with every admitted record and is deliberately not part of the key)."""

    registered_at: str
    pk: int

    @classmethod
    def of(cls, row: DeviceRow) -> SortKey:
        return cls(iso(row.registered_at), row.pk)


@dataclass(frozen=True)
class IdempotencyWrite:
    client_id: str
    operation_id: str
    key_digest: str
    request_digest: str
    status_code: int
    expires_at: datetime


@dataclass(frozen=True)
class IdempotencyRecord:
    request_digest: str
    resource_id: str
    status_code: int
    created_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class StoredRecord:
    """A persisted record with what the live views need beside its payload."""

    session_id: str
    received_at: datetime
    boot_id: str
    boot_generation: int
    payload: Any


@dataclass(frozen=True)
class OpenSession:
    pk: int
    session_id: str
    origin: DataOrigin
    boot_id: str
    boot_generation: int


def _row(r: Any) -> DeviceRow:
    return DeviceRow(
        pk=r.id,
        device_id=r.device_id,
        transport_kind=TransportKind(r.transport_kind),
        peer_ref=r.peer_ref,
        display_name=r.display_name,
        registered_at=parse_time(r.registered_at),
        last_seen_at=_opt_time(r.last_seen_at),
        revoked_at=_opt_time(r.revoked_at),
        last_identity=None if r.last_identity_json is None else DeviceInfo.model_validate_json(r.last_identity_json),
        reauthorisation_required_at=_opt_time(r.reauthorisation_required_at),
    )


def _access(q: Any, accessible: frozenset[str] | None) -> Any:
    return q if accessible is None else q.where(devices.c.device_id.in_(sorted(accessible)))


def _origins(origins: Iterable[DataOrigin]) -> list[str]:
    values = sorted(o.value for o in origins)
    if not values:
        raise ValueError("a query must name at least one origin")
    return values


class DeviceRepository:
    def __init__(self, store: TelemetryStore) -> None:
        self.store = store

    # ------------------------------------------------------------------------------------------- reads
    def _read(self) -> Any:
        return self.store.reader().snapshot()

    def get(self, device_id: str) -> DeviceRow | None:
        with self._read() as conn:
            r = conn.execute(select(devices).where(devices.c.device_id == device_id)).one_or_none()
        return None if r is None else _row(r)

    def by_peers(self, kind: TransportKind, peer_refs: Iterable[str]) -> dict[str, DeviceRow]:
        refs = sorted(set(peer_refs))
        if not refs:
            return {}
        with self._read() as conn:
            rows = conn.execute(
                select(devices).where(devices.c.transport_kind == kind.value, devices.c.peer_ref.in_(refs))
            ).all()
        return {r.peer_ref: _row(r) for r in rows}

    def page(self, *, accessible: frozenset[str] | None, after: SortKey | None, limit: int) -> list[DeviceRow]:
        """Up to ``limit`` accessible devices after ``after`` in list order."""
        q = _access(select(devices), accessible)
        if after is not None:
            q = q.where(
                or_(
                    devices.c.registered_at < after.registered_at,
                    and_(devices.c.registered_at == after.registered_at, devices.c.id < after.pk),
                )
            )
        q = q.order_by(devices.c.registered_at.desc(), devices.c.id.desc()).limit(limit)
        with self._read() as conn:
            return [_row(r) for r in conn.execute(q)]

    def latest_report(self, device_pk: int) -> CompatibilityReport | None:
        """The compatibility report of the most recently assessed connection."""
        with self._read() as conn:
            text = conn.execute(
                select(connections.c.compatibility_json)
                .where(connections.c.device_pk == device_pk, connections.c.compatibility_json.is_not(None))
                .order_by(connections.c.id.desc())
                .limit(1)
            ).scalar_one_or_none()
        return None if text is None else CompatibilityReport.model_validate_json(text)

    def latest_compatible_assessed_at(self, device_pk: int) -> datetime | None:
        """When the most recent compatible assessment was made (the one ``last_identity`` comes from)."""
        with self._read() as conn:
            text = conn.execute(
                select(connections.c.compatibility_json)
                .where(connections.c.device_pk == device_pk, connections.c.verdict == "compatible")
                .order_by(connections.c.id.desc())
                .limit(1)
            ).scalar_one_or_none()
        return None if text is None else CompatibilityReport.model_validate_json(text).assessed_at

    def open_session(self, device_pk: int, origins: frozenset[DataOrigin]) -> OpenSession | None:
        """The device's most recent recording session if it is not closed (records of its boot can still arrive),
        among the accessible origins."""
        with self._read() as conn:
            r = conn.execute(
                select(recording_sessions)
                .where(recording_sessions.c.device_pk == device_pk)
                .order_by(recording_sessions.c.first_received_at.desc(), recording_sessions.c.id.desc())
                .limit(1)
            ).one_or_none()
        if r is None or r.state == "closed" or r.origin not in _origins(origins):
            return None
        return OpenSession(r.id, r.session_id, DataOrigin(r.origin), r.boot_id, r.boot_generation)

    def latest_record(self, session: OpenSession, record_type: str) -> StoredRecord | None:
        """The latest record of a type in a session (conflicting re-deliveries excluded: they are kept for review,
        never presented as the current value). Inference windows by device sequence; status by receipt."""
        order = (
            (records.c.device_seq.desc(), records.c.id.desc()) if record_type == "inference" else (records.c.id.desc(),)
        )
        with self._read() as conn:
            r = conn.execute(
                select(records)
                .where(
                    records.c.recording_session_pk == session.pk,
                    records.c.record_type == record_type,
                    records.c.is_conflict.is_(False),
                    records.c.origin == session.origin.value,
                )
                .order_by(*order)
                .limit(1)
            ).one_or_none()
        if r is None:
            return None
        model = InferenceWindowRecord if record_type == "inference" else DeviceStatusRecord
        return StoredRecord(
            session.session_id,
            parse_time(r.received_at),
            r.boot_id,
            r.boot_generation,
            model.model_validate_json(r.payload_json),
        )

    def open_gap(self, session: OpenSession) -> DataGap | None:
        """The session's most recent gap if no record of the session was received after it was detected."""
        with self._read() as conn:
            g = conn.execute(
                select(gaps.c.payload_json, gaps.c.detected_at)
                .where(gaps.c.recording_session_pk == session.pk)
                .order_by(gaps.c.id.desc())
                .limit(1)
            ).one_or_none()
            if g is None:
                return None
            newer = conn.execute(
                select(func.count())
                .select_from(records)
                .where(records.c.recording_session_pk == session.pk, records.c.received_at > g.detected_at)
            ).scalar_one()
        return None if newer else DataGap.model_validate_json(g.payload_json)

    def idempotency(
        self, client_id: str, operation_id: str, key_digest: str, now: datetime
    ) -> IdempotencyRecord | None:
        """The unexpired outcome recorded for this scope, if any."""
        with self._read() as conn:
            r = conn.execute(
                select(idempotency_records).where(
                    idempotency_records.c.client_id == client_id,
                    idempotency_records.c.operation_id == operation_id,
                    idempotency_records.c.key_digest == key_digest,
                    idempotency_records.c.expires_at > iso(now),
                )
            ).one_or_none()
        if r is None:
            return None
        return IdempotencyRecord(
            r.request_digest, r.resource_id, r.status_code, parse_time(r.created_at), parse_time(r.expires_at)
        )

    def idempotency_count(self) -> int:
        with self._read() as conn:
            return int(conn.execute(select(func.count()).select_from(idempotency_records)).scalar_one())

    # ------------------------------------------------------------------------------------------ writes
    # Each runs on the writer thread (``IngestionService.call_writer``), in one transaction.
    @staticmethod
    def record_idempotency(conn: Connection, idem: IdempotencyWrite | None, resource_id: str, now: datetime) -> None:
        if idem is None:
            return
        # An expired record of the same scope is replaced: the scope is unique, and its window has ended.
        conn.execute(
            delete(idempotency_records).where(
                idempotency_records.c.client_id == idem.client_id,
                idempotency_records.c.operation_id == idem.operation_id,
                idempotency_records.c.key_digest == idem.key_digest,
                idempotency_records.c.expires_at <= iso(now),
            )
        )
        try:
            conn.execute(
                insert(idempotency_records).values(
                    client_id=idem.client_id,
                    operation_id=idem.operation_id,
                    key_digest=idem.key_digest,
                    request_digest=idem.request_digest,
                    resource_id=resource_id,
                    status_code=idem.status_code,
                    created_at=iso(now),
                    expires_at=iso(idem.expires_at),
                )
            )
        except IntegrityError as e:
            raise IdempotencyCollisionError from e

    @staticmethod
    def _audit(conn: Connection, now: datetime, kind: str, device_id: str) -> None:
        conn.execute(insert(storage_events).values(at=iso(now), kind=kind, detail=device_id))

    def register(
        self, kind: TransportKind, peer_ref: str, display_name: str | None, idem: IdempotencyWrite | None, now: datetime
    ) -> tuple[DeviceRow, bool]:
        """Register the peer; returns the row and whether this re-established a registration a restore brought back
        (same device id, history kept, marker cleared). A revoked or a trusted registered peer is refused."""
        with self.store.transaction() as conn:
            existing = conn.execute(
                select(
                    devices.c.id, devices.c.device_id, devices.c.revoked_at, devices.c.reauthorisation_required_at
                ).where(devices.c.transport_kind == kind.value, devices.c.peer_ref == peer_ref)
            ).one_or_none()
            if (
                existing is not None
                and existing.revoked_at is None
                and existing.reauthorisation_required_at is not None
            ):
                values: dict[str, Any] = {"reauthorisation_required_at": None}
                if display_name is not None:
                    values["display_name"] = display_name
                conn.execute(update(devices).where(devices.c.id == existing.id).values(**values))
                self.record_idempotency(conn, idem, existing.device_id, now)
                self._audit(conn, now, "device_reauthorised", existing.device_id)
                row = conn.execute(select(devices).where(devices.c.id == existing.id)).one()
                return _row(row), True
            if existing is not None:
                raise DeviceAlreadyRegisteredError(existing.device_id, revoked=existing.revoked_at is not None)
            if conn.execute(select(func.count()).select_from(devices)).scalar_one() >= MAX_REGISTERED_DEVICES:
                raise RegistryFullError
            device_id = new_id("dev")
            conn.execute(
                insert(devices).values(
                    device_id=device_id,
                    transport_kind=kind.value,
                    peer_ref=peer_ref,
                    registered_at=iso(now),
                    display_name=display_name,
                )
            )
            self.record_idempotency(conn, idem, device_id, now)
            self._audit(conn, now, "device_registered", device_id)
            row = conn.execute(select(devices).where(devices.c.device_id == device_id)).one()
        return _row(row), False

    def rename(self, device_id: str, display_name: str | None) -> DeviceRow | None:
        with self.store.transaction() as conn:
            done = conn.execute(
                update(devices).where(devices.c.device_id == device_id).values(display_name=display_name)
            ).rowcount
            if not done:
                return None
            row = conn.execute(select(devices).where(devices.c.device_id == device_id)).one()
        return _row(row)

    def revoke(self, device_id: str, idem: IdempotencyWrite | None, now: datetime) -> DeviceRow | None:
        """Record the revocation (the first revocation time is kept when it is repeated)."""
        with self.store.transaction() as conn:
            r = conn.execute(select(devices).where(devices.c.device_id == device_id)).one_or_none()
            if r is None:
                return None
            if r.revoked_at is None:
                conn.execute(update(devices).where(devices.c.id == r.id).values(revoked_at=iso(now)))
                self._audit(conn, now, "device_revoked", device_id)
            self.record_idempotency(conn, idem, device_id, now)
            row = conn.execute(select(devices).where(devices.c.id == r.id)).one()
        return _row(row)

    def purge_idempotency(self, now: datetime) -> int:
        """Delete the records whose replay window has ended."""
        with self.store.transaction() as conn:
            return int(
                conn.execute(delete(idempotency_records).where(idempotency_records.c.expires_at <= iso(now))).rowcount
            )
