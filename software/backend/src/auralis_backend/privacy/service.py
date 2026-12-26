"""Consent, the privacy summary and the retention setting: the domain behind ``api/privacy.py``.

Whose decision. A consent is the local user's, for every device and every origin (``persistence/consent.py``). A client
that may see only some of them can therefore neither give one nor set the retention. It may withdraw one: stopping needs
no wider access than being that user's application.

Order of a change. One change at a time, each a task of this service, so a client that disconnects neither abandons nor
reorders it. A withdrawal takes effect in three steps:

1. on the event loop, before anything is written: nothing is permitted for the purpose any more. Analytics that are
   being computed will be withheld, the gateway refuses connections and closes the open ones;
2. on the store's one writer thread, between two batches: the row, the audit and, for local storage, the end of the
   open recordings, in one transaction. A batch of records that is behind it in the queue is refused by its own
   transaction. From this commit on nothing more is recorded;
3. the answer. It waits a moment for the connections to close; one that hangs is still owned and closed later.

A grant takes effect with its commit, and only for what begins after it (``ConsentState.revision``).

Failure. A withdrawal that could not be stored stays in effect: nothing is processed, the state is reported as
unavailable (never as granted, never as withdrawn), and it is written again before the next operation, by the
maintenance task and at the stop. A file beside the database keeps it across a restart; if that could not be written
either, the readiness, the answer and the log say so (``persistence/withdrawals.py``). A grant that could not be stored
permits nothing.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any, Final, TypeVar

from sqlalchemy import Connection

from ..auth.policy import Principal
from ..devices.service import DeviceService
from ..domain.application import ConsentPurpose, ConsentRecord, PrivacySummary, RetentionSettings
from ..domain.notices import current_version
from ..ingestion.metrics import Counters
from ..ingestion.service import IngestionService
from ..observability import OperationalEvent, log_event
from ..persistence.consent import ConsentState, ConsentUnavailableError, Decision, read_consents
from ..persistence.devices import parse_time
from ..persistence.privacy import BYTES_PER_RECORD, Holdings, holdings
from ..persistence.retention import StoredRetention
from ..persistence.store import CONSENT_WITHDRAWN, TelemetryStore
from ..services.idempotency import owned_write
from ..sessions.service import HistoryUnavailableError, SessionHistoryError, SessionService

_log = logging.getLogger("auralis_backend.privacy")
T = TypeVar("T")

#: How long the answer to a withdrawal waits for the connections of the devices to close.
RECORDING_END_S: Final = 2.0
#: How long a connection may take to close before its worker is cancelled.
CONNECTION_END_S: Final = 10.0
#: How often a summary is read again because a consent changed meanwhile, before it is refused.
SUMMARY_ATTEMPTS: Final = 3
#: How often a change whose outcome is not established is looked at again.
MAINTENANCE_INTERVAL_S: Final = 60.0

PRIVACY_COUNTERS: Final = (
    "consents_granted",
    "consents_withdrawn",
    "decisions_repeated",
    "changes_refused",
    "retention_changes",
    "privacy_summaries",
    "recordings_ended_late",
    "persistence_failures",
    "changes_completed_after_cancellation",
    "operations_refused_stopping",
)


class PrivacyForbiddenError(SessionHistoryError):
    """The client may not decide this: its access is limited to some devices or origins."""


class WithdrawalNotStoredError(HistoryUnavailableError):
    """The withdrawal is in force in this process and not stored. ``protected``: a restart keeps it all the same."""

    def __init__(self, *, protected: bool) -> None:
        super().__init__("persistence_failed")
        self.protected = protected


class GrantNotConfirmedError(HistoryUnavailableError):
    """A grant without a confirmed commit. ``failed``: it is certain that nothing was stored. Otherwise nothing is
    permitted until the row was read again, and then the grant may be in force."""

    def __init__(self, *, failed: bool) -> None:
        super().__init__("persistence_failed")
        self.failed = failed


class PolicyVersionError(SessionHistoryError):
    """The version named is not that of the notice in force."""


def consent_record(state: ConsentState) -> ConsentRecord:
    """``policy_version`` is always the version in force: a grant for another one is no grant, and whoever wants to ask
    the user needs to know which notice to show."""
    return ConsentRecord(
        purpose=state.purpose,
        status=state.status,
        policy_version=current_version(state.purpose),
        changed_at=None if state.changed_at is None else parse_time(state.changed_at),
    )


def retention_settings(stored: StoredRetention) -> RetentionSettings:
    return RetentionSettings(records_days=stored.records_days, logs_days=stored.logs_days)


class PrivacyService:
    def __init__(self, sessions: SessionService, devices: DeviceService) -> None:
        self.sessions, self.devices = sessions, devices
        self.counters = Counters(PRIVACY_COUNTERS)
        self.store: TelemetryStore | None = None
        self.ingestion: IngestionService | None = None
        self._turn = asyncio.Lock()
        self._tasks: set[asyncio.Task[Any]] = set()
        #: Withdrawals the user made and the store does not hold yet.
        self._withdrawals: set[ConsentPurpose] = set()
        self._closed = False

    # ------------------------------------------------------------------------------------------ lifecycle
    def start(self, store: TelemetryStore | None, ingestion: IngestionService | None) -> None:
        if store is not None and ingestion is not None and store.is_open:
            self.store, self.ingestion = store, ingestion

    async def stop(self, timeout_s: float) -> list[str]:
        """Refuse new operations, wait for the running changes and write the withdrawals that are still missing, while
        the gateway and the writer still run. Returns what did not finish: ``privacy_operations``;
        ``privacy_withdrawal_pending`` (a withdrawal is not in the store, and the next start completes it);
        ``privacy_withdrawal`` (nothing durable knows of a withdrawal: unless the store takes it while it closes, the
        next start finds the older grant)."""
        self._closed = True
        deadline = asyncio.get_running_loop().time() + timeout_s
        unfinished: list[str] = []
        if not await _done_by(self._tasks, deadline):
            unfinished.append("privacy_operations")
        elif self._withdrawals:
            await _done_by({self._own(self.settle())}, deadline)
        # Also one that is still being written: the operation is unfinished, and this says what becomes of it.
        missing = self._withdrawals | (self.store.withdrawals.outstanding().keys() if self.store else set())
        if missing:
            unfinished.append("privacy_withdrawal_pending" if self._protected(missing) else "privacy_withdrawal")
        level = logging.WARNING if unfinished else logging.INFO
        log_event(_log, OperationalEvent.PRIVACY_SERVICE_STOPPED, level, unfinished=unfinished)
        return unfinished

    def readiness(self) -> tuple[str, str, str]:
        """(component status, detail, state) for ``/health/ready``. Never required."""
        if self._closed:
            return "not_ready", "privacy management is stopping", "stopping"
        if not self.sessions.storage_enabled:
            return (
                "disabled",
                "consent and retention are kept in the encrypted store (storage is not enabled)",
                "disabled",
            )
        if self.store is None or not self.store.is_open:
            return "not_ready", "the encrypted store is not open", "storage_unavailable"
        if self._withdrawals:
            detail, state = (
                ("a withdrawal is in force but not stored yet; a restart keeps it", "withdrawal_pending")
                if self._protected(self._withdrawals)
                else (
                    "a withdrawal is in force but could not be stored in any way; a restart would undo it",
                    "withdrawal_unprotected",
                )
            )
            return "not_ready", detail, state
        if self.store.consent.unsettled():
            return "not_ready", "a consent cannot be established; nothing is processed under it", "consent_unavailable"
        return "ready", "consent, privacy summary and retention available", "ready"

    def _protected(self, withdrawals: set[ConsentPurpose]) -> bool:
        """Whether every one of these would survive a restart although it is not stored."""
        return self.store is not None and all(self.store.withdrawals.protected(p) for p in withdrawals)

    async def run_maintenance(self) -> None:
        """Supervised task: establish what a failed change left open."""
        while True:
            await asyncio.sleep(MAINTENANCE_INTERVAL_S)
            await asyncio.shield(self._own(self.settle()))

    def _bound(self) -> tuple[TelemetryStore, IngestionService]:
        if self._closed:
            self.counters.add("operations_refused_stopping")
            raise HistoryUnavailableError("stopping")
        self.sessions.require_available()
        if self.store is None or self.ingestion is None:  # pragma: no cover - bound together with the sessions
            raise HistoryUnavailableError("storage_unavailable")
        return self.store, self.ingestion

    def _own(self, work: Coroutine[Any, Any, T]) -> asyncio.Task[T]:
        """Run ``work`` as a task that this service owns until it has ended, whoever waits for it."""
        task = asyncio.get_running_loop().create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._ended)
        return task

    def _ended(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        failure = None if task.cancelled() else task.exception()
        if failure is not None and not isinstance(failure, SessionHistoryError):
            self._failed("unexpected", failure)

    async def _carry_out(self, work: Coroutine[Any, Any, T]) -> T:
        try:
            return await asyncio.shield(task := self._own(work))
        except asyncio.CancelledError:
            if not task.done():
                self.counters.add("changes_completed_after_cancellation")
            raise

    def _failed(self, operation: str, failure: BaseException) -> None:
        self.counters.add("persistence_failures")
        kind = type(failure).__name__
        log_event(
            _log, OperationalEvent.PRIVACY_PERSISTENCE_FAILED, logging.ERROR, operation=operation, exception_type=kind
        )

    # -------------------------------------------------------------------------------------------- consent
    async def consents(self) -> list[ConsentRecord]:
        """Every purpose, asked or not. An answer is what is committed; while that is not established there is none."""
        # May write a withdrawal that is missing, which is noted as done after its commit: a client that disconnects in
        # between must not leave it on the list, or it would be written again in the place of a later decision.
        return await asyncio.shield(self._own(self._listed(*self._bound())))

    async def _listed(self, store: TelemetryStore, ingestion: IngestionService) -> list[ConsentRecord]:
        async with self._turn:
            await self._settle(store, ingestion, ConsentPurpose)
            try:
                return [consent_record(store.consent.state(p)) for p in ConsentPurpose]
            except ConsentUnavailableError:
                raise HistoryUnavailableError("consent_unavailable") from None

    async def grant(self, principal: Principal, purpose: ConsentPurpose, version: str) -> ConsentRecord:
        """The user agrees to the notice ``version`` of ``purpose``."""
        self._require_unrestricted(principal, "grant_consent")
        if version != current_version(purpose):
            self._refused(principal, "grant_consent", "unsupported_policy_version")
            raise PolicyVersionError("unsupported_policy_version")
        self._bound()
        return await self._carry_out(self._decide(principal, purpose, "granted"))

    async def withdraw(self, principal: Principal, purpose: ConsentPurpose) -> ConsentRecord:
        self._bound()
        return await self._carry_out(self._decide(principal, purpose, "withdrawn"))

    async def _decide(self, principal: Principal, purpose: ConsentPurpose, decision: Decision) -> ConsentRecord:
        """One change, in its turn. It was admitted before a stop began, so it is carried out although one has."""
        ending: asyncio.Task[Any] | None = None
        protecting: asyncio.Task[bool] | None = None
        async with self._turn:
            store, ingestion = self._stores()
            if decision == "granted":
                # A withdrawal that is not stored yet comes first: the grant must not take its place.
                await self._settle(store, ingestion, (purpose,))
            before = _revision(store, purpose)
            if decision == "withdrawn":
                store.consent.withdrawing(purpose)
                # Beside the database at once, on a thread of its own: the writer may be busy, or stuck.
                protecting = self._own(asyncio.to_thread(store.protect_withdrawal, purpose))
                if purpose is ConsentPurpose.LOCAL_STORAGE and self.devices.gateway is not None:
                    self.devices.gateway.request_stop_all(CONSENT_WITHDRAWN)
                    ending = self._own(self.devices.gateway.withdraw_all(CONSENT_WITHDRAWN, timeout_s=CONNECTION_END_S))
            try:
                state = await self._change(store, ingestion, purpose, decision)
            except HistoryUnavailableError:
                if protecting is None:
                    raise GrantNotConfirmedError(failed=store.consent.settled(purpose)) from None
                await asyncio.wait({protecting})
                raise WithdrawalNotStoredError(protected=store.withdrawals.protected(purpose)) from None
            if protecting is not None:  # it ends within this turn, so that it never meets a later decision
                await asyncio.wait({protecting})
            if state.revision == before:
                self.counters.add("decisions_repeated")
            else:
                self.counters.add("consents_granted" if decision == "granted" else "consents_withdrawn")
                log_event(
                    _log,
                    OperationalEvent.PRIVACY_CONSENT_CHANGED,
                    purpose=purpose.value,
                    status=state.status,
                    client=principal.client_id,
                )
        if ending is not None and not (await asyncio.wait({ending}, timeout=RECORDING_END_S))[0]:
            self.counters.add("recordings_ended_late")
        return consent_record(state)

    async def _change(
        self, store: TelemetryStore, ingestion: IngestionService, purpose: ConsentPurpose, decision: Decision
    ) -> ConsentState:
        try:
            state = await owned_write(ingestion, _nobody_waits, store.change_consent, purpose, decision)
        except Exception as e:
            if decision == "withdrawn":
                store.consent.unsettle(purpose)
                self._withdrawals.add(purpose)
            self._failed(f"consent_{decision}", e)
            raise HistoryUnavailableError("persistence_failed") from e
        self._withdrawals.discard(purpose)
        return state

    async def settle(self) -> bool:
        """Establish every state a failure left open; whether that succeeded."""
        try:
            store, ingestion = self._stores()
            async with self._turn:
                await self._settle(store, ingestion, ConsentPurpose)
        except HistoryUnavailableError:
            return False
        return True

    async def _settle(self, store: TelemetryStore, ingestion: IngestionService, purposes: Any) -> None:
        """In a turn. Write the withdrawals that are missing, and read again what a failed grant left open."""
        for purpose in store.consent.unsettled():
            if purpose not in purposes:
                continue
            if purpose in self._withdrawals:
                await self._change(store, ingestion, purpose, "withdrawn")
                self.counters.add("consents_withdrawn")
                log_event(
                    _log,
                    OperationalEvent.PRIVACY_CONSENT_CHANGED,
                    purpose=purpose.value,
                    status="withdrawn",
                    client=None,
                )
                continue
            try:
                await owned_write(ingestion, _nobody_waits, store.refresh_consent, (purpose,))
            except Exception as e:
                self._failed("consent_read", e)
                raise HistoryUnavailableError("persistence_failed") from e

    def _stores(self) -> tuple[TelemetryStore, IngestionService]:
        if self.store is None or self.ingestion is None or not self.store.is_open:
            raise HistoryUnavailableError("storage_unavailable")
        return self.store, self.ingestion

    # ------------------------------------------------------------------------------ summary and retention
    async def summary(self, principal: Principal) -> bytes:
        """What the gateway holds, as far as the client may see it, as JSON (``persistence/privacy.py``).

        Holdings, retention and consents come from one snapshot, so they were true together. A consent is what the user
        is promised now, though: if one has changed since the snapshot began, is being changed or cannot be
        established, everything is read again after that change. Only the size of the database files is not part of the
        snapshot: it is measured when the answer is made."""
        store, _ = self._bound()
        access = principal.access
        committed: dict[ConsentPurpose, ConsentState] = {}

        def query(conn: Connection) -> tuple[Holdings, StoredRetention]:
            committed.update(read_consents(conn))
            return holdings(conn, access.devices, access.origins), store.retention_settings(conn)

        def render(found: tuple[Holdings, StoredRetention]) -> bytes:
            held, retention = found
            body = PrivacySummary(
                devices=held.devices,
                sessions=held.sessions,
                records=held.records,
                oldest_record_at=None if held.oldest_record_at is None else parse_time(held.oldest_record_at),
                storage_bytes=store.database_bytes() if access.unrestricted else held.records * BYTES_PER_RECORD,
                retention=retention_settings(retention),
                encryption_at_rest="application_encrypted" if store.encrypted_on_disk() else "none",
                consents=[consent_record(state) for state in committed.values()],
            )
            return body.model_dump_json().encode("utf-8")

        for _ in range(SUMMARY_ATTEMPTS):
            await self.consents()  # in a turn of its own: waits for a change, and stores a withdrawal that is missing
            answer = await self.sessions.read_snapshot(query, render)
            if all(_is_committed(store, state) for state in committed.values()):
                self.counters.add("privacy_summaries")
                return answer
        raise HistoryUnavailableError("consent_changing")

    async def replace_retention(self, principal: Principal, settings: RetentionSettings) -> RetentionSettings:
        """Store both limits. Nothing is deleted here: the scheduled job (``privacy/retention.py``) applies the limit of
        the recordings, and stops applying one that was removed at its next step."""
        self._require_unrestricted(principal, "replace_retention")
        self._bound()
        return await self._carry_out(self._replace(principal, settings))

    async def _replace(self, principal: Principal, settings: RetentionSettings) -> RetentionSettings:
        async with self._turn:
            store, ingestion = self._stores()
            days = (settings.records_days, settings.logs_days)
            try:
                stored = await owned_write(ingestion, _nobody_waits, store.replace_retention, *days)
            except Exception as e:
                self._failed("replace_retention", e)
                raise HistoryUnavailableError("persistence_failed") from e
        self.counters.add("retention_changes")
        log_event(
            _log,
            OperationalEvent.PRIVACY_RETENTION_REPLACED,
            records_days=stored.records_days,
            logs_days=stored.logs_days,
            client=principal.client_id,
        )
        return retention_settings(stored)

    # ------------------------------------------------------------------------------------------- refusals
    def _require_unrestricted(self, principal: Principal, operation_id: str) -> None:
        if not principal.access.unrestricted:
            self._refused(principal, operation_id, "restricted_access")
            raise PrivacyForbiddenError("restricted_access")

    def _refused(self, principal: Principal, operation_id: str, reason: str) -> None:
        self.counters.add("changes_refused")
        log_event(
            _log,
            OperationalEvent.PRIVACY_CHANGE_REFUSED,
            operation=operation_id,
            client=principal.client_id,
            reason=reason,
        )


def _revision(store: TelemetryStore, purpose: ConsentPurpose) -> int | None:
    try:
        return store.consent.state(purpose).revision
    except ConsentUnavailableError:
        return None


def _is_committed(store: TelemetryStore, state: ConsentState) -> bool:
    try:
        return store.consent.state(state.purpose) == state
    except ConsentUnavailableError:
        return False


def _nobody_waits(_: BaseException | None) -> None:
    """The writes of this service run in tasks it owns, or in the maintenance task, whose end nobody reads."""


async def _done_by(tasks: set[asyncio.Task[Any]], deadline: float) -> bool:
    """Whether all of ``tasks`` have ended by ``deadline`` (loop time)."""
    if not tasks:
        return True
    left = max(0.0, deadline - asyncio.get_running_loop().time())
    return not (await asyncio.wait(set(tasks), timeout=left))[1]
