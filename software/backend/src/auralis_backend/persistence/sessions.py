"""Recording sessions, their stored records and gaps, and user annotations: the queries of the application API.

Every read of one request runs on one connection inside one snapshot (``SessionRepository.snapshot``), so the session,
the access decision, the cursor epoch and the page describe one committed state. Callers run it on a worker thread.
The one write (``create_annotation``) is a transaction on the store's single writer thread.

Access (ADR-B11 conditions 5-6) is part of the queries: a list takes the accessible devices and exactly one accessible
origin and applies them before ordering and limiting; everything below a session starts from ``find``, which returns
the session's device and origin for the caller's decision before anything else is read.

Pages are keysets on (order key, row id), both immutable once a row is stored:

========================  =============================================  =================================
list                      order                                          index
========================  =============================================  =================================
sessions                  ``first_received_at`` desc, id desc            (origin | device, first_received_at)
inference windows         ``device_seq``, id                             (session, type, seq); with ``state``:
                                                                         (session, state, seq)
events                    ``device_seq``, id                             (session, type, seq)
status records            unwrapped device build time, id                (session, build time)
gaps, annotations         id (commit order)                              (session, ...)
========================  =============================================  =================================

Nothing here changes, merges or fills in a record: a payload is returned as it was committed, and a conflicting
re-delivery (same record key, other content) is returned beside the record it conflicts with.
"""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Literal

from sqlalchemy import Connection, Row, func, insert, literal_column, or_, select, union_all

from ..domain.common import DataOrigin
from ..domain.events import UserAnnotation
from .devices import DeviceRepository, IdempotencyRecord, IdempotencyWrite, parse_time
from .schema import (
    KEPT,
    annotation_usage,
    connections,
    devices,
    gaps,
    recording_sessions,
    records,
    storage_metadata,
    user_annotations,
)
from .store import StorageConsentError, TelemetryStore, iso

RecordKind = Literal["inference", "device_status", "event"]
#: (order key, row id) of the last row of a page.
Position = tuple[int, int]


@dataclass(frozen=True)
class SessionFilter:
    """What ``list_sessions`` lists. ``devices`` None means every device; ``started_after`` is inclusive and
    ``started_before`` exclusive, so consecutive intervals neither repeat nor lose a session."""

    origin: DataOrigin
    devices: frozenset[str] | None
    started_after: datetime | None = None
    started_before: datetime | None = None


@dataclass(frozen=True)
class SessionRow:
    """A stored session with the device it belongs to and its number of connections."""

    row: Row[Any]
    device_id: str
    device_revoked: bool
    connections: int

    @property
    def pk(self) -> int:
        return int(self.row.id)


@dataclass(frozen=True)
class SessionRef:
    pk: int
    session_id: str
    device_id: str
    origin: DataOrigin


def _after(key: Any, pk: Any, position: Position | None) -> list[Any]:
    """Rows after ``position`` in ascending (key, id) order. The first term alone bounds the index range."""
    if position is None:
        return []
    major, last = position
    return [key >= major, or_(key > major, pk > last)]


class SessionRepository:
    def __init__(self, store: TelemetryStore) -> None:
        self.store = store
        self._idempotency = DeviceRepository(store)

    def snapshot(self) -> AbstractContextManager[Connection]:
        return self.store.reader().snapshot()

    @staticmethod
    def cursor_epoch(conn: Connection) -> int:
        q = select(storage_metadata.c.value).where(storage_metadata.c.name == "cursor_epoch")
        return int(conn.execute(q).scalar_one())

    # ---------------------------------------------------------------------------------------- sessions
    @staticmethod
    def find(conn: Connection, session_id: str) -> SessionRef | None:
        r = conn.execute(
            select(
                recording_sessions.c.id,
                recording_sessions.c.session_id,
                recording_sessions.c.origin,
                devices.c.device_id,
            )
            .join(devices, devices.c.id == recording_sessions.c.device_pk)
            .where(recording_sessions.c.session_id == session_id, KEPT)
        ).one_or_none()
        return None if r is None else SessionRef(r.id, r.session_id, r.device_id, DataOrigin(r.origin))

    def session(self, conn: Connection, pk: int) -> SessionRow:
        row = conn.execute(select(recording_sessions).where(recording_sessions.c.id == pk)).one()
        return self._describe(conn, [row])[0]

    def page(
        self, conn: Connection, which: SessionFilter, after: tuple[str, int] | None, limit: int
    ) -> list[SessionRow]:
        """Up to ``limit`` sessions after ``after``, the most recently started first."""
        c = recording_sessions.c
        q = select(recording_sessions).where(c.origin == which.origin.value, KEPT)
        if which.devices is not None:
            pks = conn.execute(select(devices.c.id).where(devices.c.device_id.in_(sorted(which.devices)))).scalars()
            accessible = sorted(pks)
            if not accessible:
                return []
            # one device as an equality: its (device, start) index then yields the order without a sort
            q = q.where(c.device_pk == accessible[0] if len(accessible) == 1 else c.device_pk.in_(accessible))
        if which.started_after is not None:
            q = q.where(c.first_received_at >= iso(which.started_after))
        if which.started_before is not None:
            q = q.where(c.first_received_at < iso(which.started_before))
        if after is not None:
            started, last = after
            q = q.where(c.first_received_at <= started, or_(c.first_received_at < started, c.id < last))
        q = q.order_by(c.first_received_at.desc(), c.id.desc()).limit(limit)
        return self._describe(conn, conn.execute(q).all())

    @staticmethod
    def _describe(conn: Connection, rows: Sequence[Row[Any]]) -> list[SessionRow]:
        """The device and the number of connections of each session, in two queries however long the page is.

        A connection counts for a session when the store linked it (its first stored record belongs to the session)
        or when its SESSION_START does: a boot generation that begins within a connection has only the latter."""
        if not rows:
            return []
        pks = [r.id for r in rows]
        owners = {
            r.id: r
            for r in conn.execute(
                select(devices.c.id, devices.c.device_id, devices.c.revoked_at).where(
                    devices.c.id.in_(sorted({r.device_pk for r in rows}))
                )
            )
        }
        links = union_all(
            select(connections.c.recording_session_pk.label("session"), connections.c.id.label("connection")).where(
                connections.c.recording_session_pk.in_(pks)
            ),
            select(records.c.recording_session_pk, records.c.connection_pk).where(
                records.c.recording_session_pk.in_(pks),
                records.c.record_type == "session_start",
                records.c.connection_pk.is_not(None),
            ),
        ).subquery()
        counted = select(links.c.session, func.count(links.c.connection.distinct())).group_by(links.c.session)
        n = {session: int(count) for session, count in conn.execute(counted)}
        return [
            SessionRow(
                r,
                owners[r.device_pk].device_id,
                owners[r.device_pk].revoked_at is not None,
                max(1, n.get(r.id, 0)),  # a session exists because a record arrived over a connection
            )
            for r in rows
        ]

    # ----------------------------------------------------------------------------------- records and gaps
    @staticmethod
    def records(
        conn: Connection,
        session: SessionRef,
        kind: RecordKind,
        after: Position | None,
        limit: int,
        *,
        state: str | None = None,
        event_kind: str | None = None,
    ) -> list[tuple[Position, str]]:
        """Up to ``limit`` stored payloads of one record type after ``after``, each with its position."""
        c = records.c
        order = c.device_time_unwrapped_ms if kind == "device_status" else c.device_seq
        q = select(order, c.id, c.payload_json).where(
            c.recording_session_pk == session.pk,
            # written out, not bound: SQLite uses a partial index only when it can read the constant
            c.record_type == literal_column(_RECORD_TYPE_SQL[kind]),
            *_after(order, c.id, after),
        )
        if state is not None:
            q = q.where(c.inference_state == state)
        if event_kind is not None:
            q = q.where(func.json_extract(c.payload_json, "$.event.payload.kind") == event_kind)
        rows = conn.execute(q.order_by(order, c.id).limit(limit))
        return [((int(major), int(pk)), payload) for major, pk, payload in rows]

    @staticmethod
    def gaps(conn: Connection, session: SessionRef, after: Position | None, limit: int) -> list[tuple[Position, str]]:
        """The session's gaps in the order the gateway committed them (a gap may have no position of its own)."""
        q = select(gaps.c.id, gaps.c.payload_json).where(gaps.c.recording_session_pk == session.pk)
        if after is not None:
            q = q.where(gaps.c.id > after[1])
        return [((0, int(r.id)), r.payload_json) for r in conn.execute(q.order_by(gaps.c.id).limit(limit))]

    # --------------------------------------------------------------------------------------- annotations
    @staticmethod
    def annotations(
        conn: Connection, session: SessionRef, after: Position | None, limit: int
    ) -> list[tuple[Position, UserAnnotation]]:
        """The session's annotations in the order they were committed."""
        q = select(user_annotations).where(user_annotations.c.recording_session_pk == session.pk)
        if after is not None:
            q = q.where(user_annotations.c.id > after[1])
        rows = conn.execute(q.order_by(user_annotations.c.id).limit(limit))
        return [((0, int(r.id)), _annotation(r, session.session_id)) for r in rows]

    @staticmethod
    def annotation(conn: Connection, session: SessionRef, annotation_id: str) -> UserAnnotation | None:
        r = conn.execute(
            select(user_annotations).where(
                user_annotations.c.annotation_id == annotation_id,
                user_annotations.c.recording_session_pk == session.pk,
            )
        ).one_or_none()
        return None if r is None else _annotation(r, session.session_id)

    def create_annotation(
        self, session_id: str, annotation: UserAnnotation, idem: IdempotencyWrite | None, grant: int | None = None
    ) -> bool:
        """Store an annotation, with its idempotency record in the same transaction. False when the session no longer
        exists (retention may delete it between the caller's access check and this transaction).

        Refused (``StorageConsentError``) unless the user consents to local storage in this transaction; with ``grant``,
        by the very grant the request was admitted under.

        Refused (``AnnotationLimitError``) when the session holds its maximum number of annotations or the storage
        allocated to annotations is used up. Both are decided inside the one writer's transaction, so no number of
        concurrent requests can cross them, and a refusal rolls back whole: it reserves nothing. Refused before
        telemetry is (``CapacityExceededError``) when the store nears its configured size or the disk its reserve."""
        self.store.check_optional_capacity()
        limits = self.store.config
        with self.store.transaction() as conn:
            session = self.find(conn, session_id)
            if session is None:
                return False
            in_force = self.store.permitted_storage_grant(conn)
            if in_force is None or (grant is not None and grant != in_force):
                raise StorageConsentError("no consent to local storage is in force for this annotation")
            held = select(func.count()).where(user_annotations.c.recording_session_pk == session.pk)
            if conn.execute(held).scalar_one() >= limits.max_annotations_per_session:
                raise AnnotationLimitError("annotation_session_limit_reached")
            conn.execute(
                insert(user_annotations).values(
                    annotation_id=annotation.annotation_id,
                    recording_session_pk=session.pk,
                    created_at=iso(annotation.created_at),
                    occurred_at=None if annotation.occurred_at is None else iso(annotation.occurred_at),
                    category=annotation.category,
                    text=annotation.text,
                )
            )
            DeviceRepository.record_idempotency(conn, idem, annotation.annotation_id, annotation.created_at)
            if self.annotation_bytes(conn) > limits.max_annotation_bytes:  # as it would be with this annotation
                raise AnnotationLimitError("annotation_storage_limit_reached")
        return True

    @staticmethod
    def annotation_bytes(conn: Connection) -> int:
        """The storage charged to annotations and their idempotency records."""
        return int(conn.execute(select(annotation_usage.c.charged_bytes)).scalar_one())

    def idempotency(self, client_id: str, operation_id: str, key: str, now: datetime) -> IdempotencyRecord | None:
        return self._idempotency.idempotency(client_id, operation_id, key, now)


class AnnotationLimitError(Exception):
    """A new annotation would exceed ``annotation_session_limit_reached`` or ``annotation_storage_limit_reached``."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


_RECORD_TYPE_SQL: Final[dict[RecordKind, str]] = {
    "inference": "'inference'",
    "device_status": "'device_status'",
    "event": "'event'",
}


def _annotation(r: Row[Any], session_id: str) -> UserAnnotation:
    return UserAnnotation(
        annotation_id=r.annotation_id,
        session_id=session_id,
        created_at=parse_time(r.created_at),
        occurred_at=None if r.occurred_at is None else parse_time(r.occurred_at),
        category=r.category,
        text=r.text,
    )
