"""Session history, historical telemetry and annotations: the domain behind ``api/sessions.py``.

A recording session is one boot of one device as the gateway observed it. It is created, extended and closed only by
the ingestion of device records (``persistence/store.py``); nothing here changes one. The operations read what was
committed: no window is classified again, no value derived or filled in, no gap merged, positioned or interpolated.

Ownership. ``SessionService`` belongs to the application runtime and uses the open encrypted store. Each read is one
function on a worker thread inside one snapshot (access decision, cursor epoch, page); the response body is also
built there, so neither the queries nor the validation of up to 500 records hold the event loop that serves the
gateway. The one write (an annotation) runs on the store's single writer thread between ingestion batches.

Resource access (conditions 5-6). ``list_sessions`` filters in SQL, before ordering and limiting. Every operation on a
session resolves it first and decides on its device **and** its origin; a session the credential may not see is
answered exactly like one that does not exist, before the cursor, the filters or any record is looked at.

Cursors are bound to the client, its device and origin access, the operation, the session and the filters: a cursor
used with any other is ``cursor_invalid``; after 24 hours, a restore or a cursor-key rotation it is ``cursor_expired``.

Consistency. A page is one snapshot; a traversal is not. Rows committed behind the position of a running traversal (a
record that arrives late, a session whose start sorts before it) are not returned by it; rows present throughout are
returned exactly once.

Reads outlive their callers. Python cannot stop a thread, so a cancelled request ends at once but the read it submitted
runs to its end. ``SessionService`` accounts for the worker, not for the caller: ``stop`` waits for both and names what
did not finish, and the store stays open under a read that is left (``persistence/snapshots.py``). A read that has not
started when its request is cancelled never runs.

Consent. Reading what is stored needs none beyond the one it was stored under. A new annotation is stored data like a
recording and needs the consent to local storage, in force when it is asked for and still when its transaction runs.

Annotations are written once and never changed. Their text is personal data: never logged, counted by content or put
in an idempotency record.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final, TypeVar

from pydantic import BaseModel
from sqlalchemy import Connection

from ..auth.policy import Principal
from ..contracts.api_models import Page, PageInfo
from ..contracts.session_models import AnnotationCreate
from ..devices import cursor as keyset
from ..domain.application import ConsentPurpose, Coverage, RecordingSession, WindowCounts
from ..domain.common import DataOrigin
from ..domain.events import UserAnnotation
from ..domain.records import DeviceEventRecord, DeviceStatusRecord, InferenceWindowRecord
from ..domain.sessions import DataGap
from ..ingestion.metrics import Counters
from ..ingestion.service import IngestionService
from ..observability import OperationalEvent, log_event
from ..persistence.consent import Admission, ConsentUnavailableError
from ..persistence.devices import IdempotencyWrite, SortKey
from ..persistence.sessions import (
    AnnotationLimitError,
    Position,
    RecordKind,
    SessionFilter,
    SessionRef,
    SessionRepository,
    SessionRow,
)
from ..persistence.store import CapacityExceededError, StorageConsentError, TelemetryStore, new_id
from ..services.idempotency import IDEMPOTENCY_WINDOW, ScopedLocks, key_digest, owned_write, request_digest
from ..services.reads import OwnedReads, ReadFailedError

_log = logging.getLogger("auralis_backend.sessions")
T = TypeVar("T")

#: Device time between two inference windows (the frozen pipeline's step; ``Coverage.expected_windows``).
WINDOW_STEP_MS: Final = 5000
#: ``RecordingSession`` has no null for these; a session stored without the device's identity says so.
UNKNOWN_IDENTITY: Final = "unknown"

SESSION_COUNTERS: Final = (
    "session_pages",
    "record_pages",
    "access_refusals",
    "annotations_created",
    "annotations_refused_capacity",
    "annotations_refused_consent",
    "annotations_refused_session_limit",
    "annotations_refused_storage_limit",
    "idempotency_replays",
    "idempotency_conflicts",
    "persistence_failures",
    "writes_completed_after_cancellation",
    "reads_completed_after_cancellation",
    "operations_refused_stopping",
)

_RECORD_MODELS: Final[dict[RecordKind, type[BaseModel]]] = {
    "inference": InferenceWindowRecord,
    "device_status": DeviceStatusRecord,
    "event": DeviceEventRecord,
}


# ------------------------------------------------------------------------------------------------ refusals
class SessionHistoryError(Exception):
    """A refusal with a stable ``reason`` (never an identifier, a value or annotation text)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class SessionNotFoundError(SessionHistoryError):
    """No such session, or not accessible to the principal (answered alike)."""


class HistoryUnavailableError(SessionHistoryError):
    """The history cannot be used (storage disabled, not open, full, a failed read or write, or stopping)."""


class ConsentRequiredError(SessionHistoryError):
    """The local user has not consented to what the operation would do, or has withdrawn the consent."""


class AnnotationKeyReusedError(SessionHistoryError):
    """The ``Idempotency-Key`` was used with another request."""


class AnnotationLimitReachedError(SessionHistoryError):
    """``annotation_session_limit_reached`` or ``annotation_storage_limit_reached``: nothing was stored, and nothing
    already stored is affected."""


class HistoryCursorError(SessionHistoryError):
    """``cursor_invalid`` or ``cursor_expired``."""


@dataclass(frozen=True)
class SessionQuery:
    device_id: str | None = None
    started_after: datetime | None = None
    started_before: datetime | None = None
    origin: DataOrigin | None = None


@dataclass(frozen=True)
class AnnotationOutcome:
    status_code: int
    annotation: UserAnnotation


def scope_digest(principal: Principal, operation_id: str, session_id: str | None, filters: dict[str, Any]) -> bytes:
    """What a cursor is valid for: the client, what it may see, the operation, the session and the filters."""
    access = principal.access
    doc = {
        "list": "session-history-v1",
        "operation": operation_id,
        "client": principal.client_id,
        "devices": None if access.devices is None else sorted(access.devices),
        "origins": sorted(o.value for o in access.origins),
        "session": session_id,
        "filters": filters,
    }
    return hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()).digest()[:16]


def coverage(row: Any) -> Coverage:
    """The coverage of a stored session from the totals its ingestion maintains.

    ``expected_windows`` counts the steps from the first to the last window received, both included: a session
    without loss expects exactly what was observed. ``unobserved_ms`` stays null until the device has reported a
    duration without a session: that it reported none does not say there was none."""
    observed = row.windows_valid + row.windows_withheld + row.windows_not_ready
    expected = None
    if row.first_window_ms is not None and row.last_window_ms is not None:
        expected = round((row.last_window_ms - row.first_window_ms) / WINDOW_STEP_MS) + 1
    return Coverage(
        windows=WindowCounts(
            observed=observed,
            valid=row.windows_valid,
            withheld=row.windows_withheld,
            not_ready=row.windows_not_ready,
        ),
        expected_windows=expected,
        missing_windows_reported=row.windows_missing,
        unobserved_ms=row.unobserved_ms,
        valid_fraction_of_observed=row.windows_valid / observed if observed else None,
    )


def session_view(s: SessionRow) -> RecordingSession:
    r = s.row
    return RecordingSession(
        session_id=r.session_id,
        device_id=s.device_id,
        boot_id=r.boot_id,
        boot_generation=r.boot_generation,
        origin=DataOrigin(r.origin),
        firmware_version=r.fw_version if r.fw_version is not None else UNKNOWN_IDENTITY,
        protocol_version=f"1.{r.protocol_minor}",
        hardware_line=r.hardware_line,
        model_identity=r.model_identity if r.model_identity is not None else UNKNOWN_IDENTITY,
        first_received_at=r.first_received_at,
        last_received_at=r.last_received_at,
        local_utc_offset_minutes=r.local_utc_offset_minutes,
        connections=s.connections,
        # The gateway refuses a revoked device for good, so no record of its last boot can still arrive.
        open=r.state != "closed" and not s.device_revoked,
        coverage=coverage(r),
    )


def _body(model: type[BaseModel], items: list[Any], next_cursor: str | None, limit: int) -> bytes:
    """The JSON of one page, validated against the contract model."""
    page = PageInfo(next_cursor=next_cursor, has_more=next_cursor is not None, limit=limit)
    # The generic page is parametrised at run time, one class per record model (cached by pydantic).
    page_model: Any = Page[model]  # type: ignore[valid-type]
    text: str = page_model(items=items, page=page).model_dump_json()
    return text.encode("utf-8")


class SessionService:
    def __init__(self, *, storage_enabled: bool, utc_now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.storage_enabled = storage_enabled
        self._utc = utc_now
        self.counters = Counters(SESSION_COUNTERS)
        self.store: TelemetryStore | None = None
        self.ingestion: IngestionService | None = None
        self.repo: SessionRepository | None = None
        self._idem_locks = ScopedLocks()
        #: At most one annotation write is queued for the writer thread, so that a burst of annotations never puts more
        #: than one small transaction in front of a telemetry batch.
        self._annotation_turn = asyncio.Lock()
        self._closed = False
        self._in_flight = 0
        self._reads = OwnedReads(self._read_abandoned, self._settle)
        self._idle = asyncio.Event()
        self._idle.set()

    # ------------------------------------------------------------------------------------------ lifecycle
    def start(self, store: TelemetryStore | None, ingestion: IngestionService | None) -> None:
        """Bind to the open store and its writer. Without an open store the history is unavailable."""
        if store is None or ingestion is None or not store.is_open:
            return
        self.store, self.ingestion = store, ingestion
        self.repo = SessionRepository(store)

    async def stop(self, timeout_s: float) -> list[str]:
        """Refuse new operations and drain running ones, before the writer stops. Returns what did not finish:
        ``session_operations`` (a request still runs) and ``session_reads`` (a worker whose caller is gone does)."""
        self._closed = True
        unfinished: list[str] = []
        try:
            await asyncio.wait_for(self._idle.wait(), timeout_s)
        except TimeoutError:
            if self._in_flight:
                unfinished.append("session_operations")
            if self._reads.abandoned:
                unfinished.append("session_reads")
        level = logging.WARNING if unfinished else logging.INFO
        log_event(_log, OperationalEvent.SESSION_SERVICE_STOPPED, level, unfinished=unfinished)
        return unfinished

    def readiness(self) -> tuple[str, str, str]:
        """(component status, detail, state) for ``/health/ready``. Never required."""
        if not self.storage_enabled:
            return "disabled", "session history requires the encrypted store (storage is not enabled)", "disabled"
        if self._closed:
            return "not_ready", "session history is stopping", "stopping"
        if self.store is None or not self.store.is_open:
            return "not_ready", "the encrypted store is not open", "storage_unavailable"
        return "ready", "session history and annotations available", "ready"

    @property
    def in_flight(self) -> int:
        return self._in_flight

    def require_available(self) -> tuple[SessionRepository, TelemetryStore, IngestionService]:
        """What an operation works with. Refuses while the service stops and without an open store."""
        if self._closed:
            self.counters.add("operations_refused_stopping")
            raise HistoryUnavailableError("stopping")
        if not self.storage_enabled:
            raise HistoryUnavailableError("storage_disabled")
        if self.repo is None or self.ingestion is None or self.store is None or not self.store.is_open:
            raise HistoryUnavailableError("storage_unavailable")
        return self.repo, self.store, self.ingestion

    @contextlib.asynccontextmanager
    async def _operation(self) -> AsyncIterator[tuple[SessionRepository, TelemetryStore, IngestionService]]:
        bound = self.require_available()
        self._in_flight += 1
        self._idle.clear()
        try:
            yield bound
        finally:
            self._in_flight -= 1
            self._settle()

    def _settle(self) -> None:
        if self._in_flight == 0 and not self._reads:
            self._idle.set()

    # -------------------------------------------------------------------------------------------- helpers
    async def _read(self, fn: Callable[[], T], then: Callable[[], None] | None = None) -> T:
        """Run ``fn`` on a worker thread, owned until the worker has finished (``services/reads.py``): ``stop`` waits
        for it even if the caller is cancelled. Only inside ``_operation``, which has marked the service as busy."""
        try:
            return await self._reads.run(fn, then)
        except ReadFailedError as e:
            if isinstance(e.failure, SessionHistoryError):
                raise e.failure from None
            self._failed("read", logging.WARNING)
            raise HistoryUnavailableError("storage_read_failed") from e.failure

    def _read_abandoned(self, failure: BaseException | None) -> None:
        """A read whose caller was cancelled has run to its end."""
        self.counters.add("reads_completed_after_cancellation")
        if failure is not None and not isinstance(failure, SessionHistoryError):
            self._failed("cancelled", logging.WARNING)

    def _failed(self, operation: str, level: int) -> None:
        self.counters.add("persistence_failures")
        log_event(_log, OperationalEvent.SESSION_PERSISTENCE_FAILED, level, operation=operation)

    def _find(
        self, repo: SessionRepository, conn: Connection, principal: Principal, session_id: str, operation_id: str
    ) -> SessionRef:
        """The session, if it exists and the principal may see its device and origin; otherwise
        ``SessionNotFoundError`` (alike)."""
        session = repo.find(conn, session_id)
        if session is None:
            raise SessionNotFoundError("session_not_found")
        access = principal.access
        if not (access.allows_device(session.device_id) and access.allows_origin(session.origin)):
            self.counters.add("access_refusals")
            log_event(
                _log,
                OperationalEvent.SESSION_ACCESS_DENIED,
                operation=operation_id,
                client=principal.client_id,
                status=404,
            )
            raise SessionNotFoundError("session_not_found")
        return session

    # ---------------------------------------------------------------------- reads of other parts of the backend
    async def read_snapshot(
        self,
        query: Callable[[Connection], T],
        render: Callable[[T], bytes],
        ended: Callable[[], None] | None = None,
    ) -> bytes:
        """Run ``query`` inside one snapshot and ``render`` its result after the snapshot has ended, both on one worker
        thread. It is a read of this service in every respect: refused while it stops, owned until the worker has
        finished, waited for by ``stop``. The session analytics (``analytics/service.py``) read through it.

        ``ended`` is called exactly once: when the worker has finished, however that is and whoever still waits for it,
        or at once if none was asked for."""
        submitted = False
        try:
            async with self._operation() as (repo, _, _):

                def read() -> bytes:
                    with repo.snapshot() as conn:
                        result = query(conn)
                    return render(result)

                submitted = True
                return await self._read(read, ended)
        finally:
            if ended is not None and not submitted:
                ended()

    def visible_session(self, conn: Connection, principal: Principal, session_id: str, operation_id: str) -> SessionRef:
        """``_find`` for a query of ``read_snapshot``."""
        return self._find(self._repository(), conn, principal, session_id, operation_id)

    def stored_session(self, conn: Connection, pk: int) -> SessionRow:
        return self._repository().session(conn, pk)

    def _repository(self) -> SessionRepository:
        if self.repo is None:  # pragma: no cover - read_snapshot has checked it
            raise HistoryUnavailableError("storage_unavailable")
        return self.repo

    # ------------------------------------------------------------------------------------------- sessions
    async def list_sessions(self, principal: Principal, query: SessionQuery, cursor: str | None, limit: int) -> bytes:
        """One page of the accessible sessions of one origin, the most recently started first. A device or origin
        the principal may not see yields what an unknown device yields: an empty page."""
        async with self._operation() as (repo, store, _):
            origin = query.origin or DataOrigin.DEVICE_LIVE
            filters = {
                "device_id": query.device_id,
                "origin": origin.value,
                "started_after": None if query.started_after is None else query.started_after.isoformat(),
                "started_before": None if query.started_before is None else query.started_before.isoformat(),
            }
            scope = scope_digest(principal, "list_sessions", None, filters)
            devices = principal.access.devices
            if query.device_id is not None:
                named = frozenset({query.device_id})
                devices = named if devices is None else named & devices
            which = SessionFilter(origin, devices, query.started_after, query.started_before)

            def read() -> bytes:
                now, key = self._utc(), store.cursor_key().material
                with repo.snapshot() as conn:
                    epoch = repo.cursor_epoch(conn)
                    after = None
                    if cursor is not None:
                        try:
                            position = keyset.decode(key, epoch, cursor, scope, now)
                        except keyset.DeviceCursorError as e:
                            raise HistoryCursorError(e.code) from None
                        after = (position.registered_at, position.pk)
                    if not principal.access.allows_origin(origin):
                        return _body(RecordingSession, [], None, limit)
                    rows = repo.page(conn, which, after, limit + 1)
                next_cursor = None
                if len(rows) > limit:
                    rows = rows[:limit]
                    last = SortKey(rows[-1].row.first_received_at, rows[-1].pk)
                    next_cursor = keyset.encode(key, epoch, last, scope, now)
                return _body(RecordingSession, [session_view(r) for r in rows], next_cursor, limit)

            body = await self._read(read)
            self.counters.add("session_pages")
            return body

    async def get_session(self, principal: Principal, session_id: str) -> RecordingSession:
        async with self._operation() as (repo, _, _):

            def read() -> RecordingSession:
                with repo.snapshot() as conn:
                    session = self._find(repo, conn, principal, session_id, "get_session")
                    return session_view(repo.session(conn, session.pk))

            return await self._read(read)

    # ----------------------------------------------------------------------------- what a session contains
    async def _page(
        self,
        principal: Principal,
        operation_id: str,
        session_id: str,
        *,
        cursor: str | None,
        limit: int,
        model: type[BaseModel],
        fetch: Callable[[SessionRepository, Connection, SessionRef, Position | None], list[tuple[Position, Any]]],
        filters: dict[str, Any] | None = None,
    ) -> bytes:
        """One page of a list below a session. ``fetch`` returns up to ``limit + 1`` rows after a position; a stored
        payload (text) is parsed through ``model``, the contract it was committed under."""
        async with self._operation() as (repo, store, _):
            scope = scope_digest(principal, operation_id, session_id, filters or {})

            def read() -> bytes:
                now, key = self._utc(), store.cursor_key().material
                with repo.snapshot() as conn:
                    session = self._find(repo, conn, principal, session_id, operation_id)
                    epoch = repo.cursor_epoch(conn)
                    after = None
                    if cursor is not None:
                        try:
                            after = keyset.decode_position(key, epoch, cursor, scope, now)
                        except keyset.DeviceCursorError as e:
                            raise HistoryCursorError(e.code) from None
                    rows = fetch(repo, conn, session, after)
                next_cursor = None
                if len(rows) > limit:
                    rows = rows[:limit]
                    next_cursor = keyset.encode_position(key, epoch, rows[-1][0], scope, now)
                items = [model.model_validate_json(v) if isinstance(v, str) else v for _, v in rows]
                return _body(model, items, next_cursor, limit)

            body = await self._read(read)
            self.counters.add("record_pages")
            return body

    async def _records(
        self,
        principal: Principal,
        operation_id: str,
        session_id: str,
        kind: RecordKind,
        *,
        cursor: str | None,
        limit: int,
        state: str | None = None,
        event_kind: str | None = None,
    ) -> bytes:
        return await self._page(
            principal,
            operation_id,
            session_id,
            cursor=cursor,
            limit=limit,
            model=_RECORD_MODELS[kind],
            fetch=lambda repo, conn, session, after: repo.records(
                conn, session, kind, after, limit + 1, state=state, event_kind=event_kind
            ),
            filters={"state": state, "kind": event_kind},
        )

    async def inferences(
        self, principal: Principal, session_id: str, state: str | None, cursor: str | None, limit: int
    ) -> bytes:
        op = "list_session_inferences"
        return await self._records(principal, op, session_id, "inference", cursor=cursor, limit=limit, state=state)

    async def status(self, principal: Principal, session_id: str, cursor: str | None, limit: int) -> bytes:
        return await self._records(
            principal, "list_session_status", session_id, "device_status", cursor=cursor, limit=limit
        )

    async def events(
        self, principal: Principal, session_id: str, kind: str | None, cursor: str | None, limit: int
    ) -> bytes:
        op = "list_session_events"
        return await self._records(principal, op, session_id, "event", cursor=cursor, limit=limit, event_kind=kind)

    async def gaps(self, principal: Principal, session_id: str, cursor: str | None, limit: int) -> bytes:
        return await self._page(
            principal,
            "list_session_gaps",
            session_id,
            cursor=cursor,
            limit=limit,
            model=DataGap,
            fetch=lambda repo, conn, session, after: repo.gaps(conn, session, after, limit + 1),
        )

    async def annotations(self, principal: Principal, session_id: str, cursor: str | None, limit: int) -> bytes:
        return await self._page(
            principal,
            "list_session_annotations",
            session_id,
            cursor=cursor,
            limit=limit,
            model=UserAnnotation,
            fetch=lambda repo, conn, session, after: repo.annotations(conn, session, after, limit + 1),
        )

    # ---------------------------------------------------------------------------------------- annotations
    async def create_annotation(
        self, principal: Principal, session_id: str, body: AnnotationCreate, key: str | None
    ) -> AnnotationOutcome:
        """Add an annotation. With a key, once per (client, operation, key): a repeat within the window answers the
        first status and the stored annotation, after the same access checks as a first request; the same key with
        another session or content is refused. Neither a replay nor that refusal needs room for a new annotation or the
        consent to store one, so both are answered when a limit is reached and after a withdrawal; a request that is
        refused leaves no record, so its key can be used again. Requests of one scope are serialised, and the record is
        written in the annotation's transaction, so concurrent repeats and a lost response produce one annotation."""
        op = "create_session_annotation"
        async with self._operation() as (repo, store, ingestion):
            # A new annotation is stored under the consent in force now, or not at all: one that the user gives while
            # this request waits is for later requests.
            admitted = store.consent.admit(ConsentPurpose.LOCAL_STORAGE)
            bound = (repo, store, ingestion, admitted)

            def visible() -> SessionRef:
                with repo.snapshot() as conn:
                    return self._find(repo, conn, principal, session_id, op)

            await self._read(visible)
            if key is None:
                return AnnotationOutcome(201, await self._store(bound, session_id, body, None))
            kd = key_digest(key)
            digest = request_digest(op, {"session_id": session_id}, body.model_dump(mode="json"))
            async with self._idem_locks.hold((principal.client_id, op, kd)):
                now = self._utc()
                rec = await self._read(lambda: repo.idempotency(principal.client_id, op, kd, now))
                if rec is None:
                    write = IdempotencyWrite(principal.client_id, op, kd, digest, 201, now + IDEMPOTENCY_WINDOW)
                    return AnnotationOutcome(201, await self._store(bound, session_id, body, write))
                if rec.request_digest != digest:
                    self.counters.add("idempotency_conflicts")
                    log_event(_log, OperationalEvent.IDEMPOTENCY_KEY_REUSED, operation=op)
                    raise AnnotationKeyReusedError("idempotency_key_reused")

                def stored() -> UserAnnotation:
                    with repo.snapshot() as conn:  # the session may have been deleted since the access check
                        session = self._find(repo, conn, principal, session_id, op)
                        annotation = repo.annotation(conn, session, rec.resource_id)
                    if annotation is None:  # a note goes with its session; nothing is answered for one that is gone
                        raise SessionNotFoundError("session_not_found")
                    return annotation

                annotation = await self._read(stored)
                self.counters.add("idempotency_replays")
                log_event(_log, OperationalEvent.IDEMPOTENCY_REPLAYED, operation=op)
                return AnnotationOutcome(rec.status_code, annotation)

    def _without_consent(self) -> ConsentRequiredError:
        self.counters.add("annotations_refused_consent")
        log_event(_log, OperationalEvent.ANNOTATION_REFUSED, reason="storage_consent_required")
        return ConsentRequiredError("storage_consent_required")

    async def _store(
        self,
        bound: tuple[SessionRepository, TelemetryStore, IngestionService, Admission],
        session_id: str,
        body: AnnotationCreate,
        idem: IdempotencyWrite | None,
    ) -> UserAnnotation:
        repo, store, ingestion, admitted = bound
        expected = (AnnotationLimitError, CapacityExceededError, StorageConsentError)

        def on_cancelled(failure: BaseException | None) -> None:
            self.counters.add("writes_completed_after_cancellation")
            if failure is not None and not isinstance(failure, expected):
                self._failed("cancelled", logging.WARNING)

        try:
            grant = admitted.required()
            in_force = store.consent.grant(ConsentPurpose.LOCAL_STORAGE)
        except ConsentUnavailableError:
            raise HistoryUnavailableError("consent_unavailable") from None
        if grant is None or in_force != grant:
            raise self._without_consent()

        annotation = UserAnnotation(
            annotation_id=new_id("ann"),
            session_id=session_id,
            created_at=self._utc(),
            occurred_at=body.occurred_at,
            category=body.category,
            text=body.text,
        )
        try:
            async with self._annotation_turn:
                stored = await owned_write(
                    ingestion, on_cancelled, repo.create_annotation, session_id, annotation, idem, grant
                )
        except StorageConsentError:  # withdrawn since: what is asked of the writer later is decided by its transaction
            raise self._without_consent() from None
        except AnnotationLimitError as e:
            which = "session" if e.code == "annotation_session_limit_reached" else "storage"
            self.counters.add(f"annotations_refused_{which}_limit")
            log_event(_log, OperationalEvent.ANNOTATION_REFUSED, logging.WARNING, reason=e.code)
            raise AnnotationLimitReachedError(e.code) from None
        except CapacityExceededError:
            self.counters.add("annotations_refused_capacity")
            log_event(_log, OperationalEvent.ANNOTATION_REFUSED, logging.WARNING, reason="storage_full")
            raise HistoryUnavailableError("storage_full") from None
        except Exception as e:
            self._failed("create_annotation", logging.ERROR)
            raise HistoryUnavailableError("persistence_failed") from e
        if not stored:  # deleted by retention since the access check
            raise SessionNotFoundError("session_not_found")
        self.counters.add("annotations_created")
        log_event(_log, OperationalEvent.ANNOTATION_CREATED, category=body.category)
        return annotation
