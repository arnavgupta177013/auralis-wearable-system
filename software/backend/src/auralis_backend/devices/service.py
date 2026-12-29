"""Device management, discovery, connection requests and live views: the domain behind ``api/devices.py``.

Ownership. ``DeviceService`` belongs to the application runtime. It owns the discovery state, the live tracker and,
when a BLE transport is configured and the encrypted store is open, the one ``GatewayService`` of the process (the
gateway owns connections and sessions; this service only asks it to add or withdraw a device). Every registry write
runs on the store's single writer thread (``IngestionService.call_writer``) in one transaction; reads run on worker
threads, never on the event loop; no transaction is held across a transport operation.

Physical BLE is not authorised in this release: the production configuration passes no transport, so discovery
reports its adapter as unavailable and no connection can be requested. Tests and the synthetic demonstration inject
a simulated transport through ``create_app`` (code-level dependency injection; no setting or route enables it).

Resource access (ADR-B11 conditions 5-6). Every operation that names a device resolves it through the principal's
``ResourceAccess`` first; an inaccessible device is answered exactly like an unknown one. Lists filter in SQL before
ordering and limiting. Stored and live values of an origin the principal may not read are treated as absent.
A principal restricted to some devices cannot register one (the new device would be outside its grant).

Idempotency (``register_device``, ``revoke_device``): see ``Idempotency`` below and application-api-contract.md.

Lifecycle. ``stop`` refuses new operations, waits for the running ones that change something up to the deadline, ends
a scan, withdraws the gateway's workers (their connections are recorded closed with ``gateway_shutdown``), waits in what
is left of the same deadline for the requests that only read and for every read whose caller is gone
(``services/reads.py``), and reports what did not finish. The reads come last because nothing depends on them: one that
hangs takes no time from the gateway. It runs before authentication and telemetry stop, so the writer is still available
to the work it drains.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Concatenate, Final, Literal, ParamSpec, TypeVar

from ..auth.policy import Principal
from ..ble.compatibility import (
    CAPABILITY_CLASSES,
    IDENTITY_PAIRS,
    NO_BATTERY_SENSE_LINES,
    CapabilityClass,
    HardwareLine,
)
from ..ble.gate import GateLimits
from ..ble.mapping import to_device_info
from ..contracts.device_models import (
    CapabilityView,
    ConnectionAttempt,
    DiscoveredCandidate,
    DiscoveryState,
    FeatureAvailability,
    UsbPort,
    UsbPortList,
    UsbRawSample,
    UsbRawSamples,
)
from ..domain.application import ConsentPurpose, DeviceHealth, LiveSnapshot
from ..domain.common import DataOrigin, Freshness
from ..domain.device_status import DeviceStatus
from ..domain.identity import DeviceInfo, RegisteredDevice
from ..domain.records import DeviceStatusRecord, InferenceWindowRecord
from ..domain.sessions import CompatibilityReport, ConnectionState, DataGap
from ..gateway.service import GatewayConfig, GatewayRefusedError, GatewayService
from ..gateway.transport import BleTransport
from ..ingestion.metrics import Counters
from ..ingestion.service import IngestionService
from ..observability import OperationalEvent, log_event
from ..persistence.consent import Admission, ConsentUnavailableError
from ..persistence.devices import (
    DeviceAlreadyRegisteredError,
    DeviceRepository,
    DeviceRow,
    IdempotencyCollisionError,
    IdempotencyWrite,
    OpenSession,
    RegistryFullError,
    SortKey,
    StoredRecord,
)
from ..persistence.store import TelemetryStore
from ..services.idempotency import IDEMPOTENCY_WINDOW, ScopedLocks, key_digest, owned_write, request_digest
from ..services.reads import OwnedReads, ReadFailedError
from . import cursor as device_cursor
from .discovery import GUIDANCE, DiscoveryService, DiscoveryUnavailableError, ScanInProgressError
from .features import DeploymentFacts, feature_matrix
from .live import LiveTracker, Observed, freshness, inference_limit_s, status_limit_s

_log = logging.getLogger("auralis_backend.devices")
T = TypeVar("T")
P = ParamSpec("P")

#: How often expired idempotency records are deleted and expired candidates forgotten.
CLEANUP_INTERVAL_S: Final = 3600.0
#: Minimum time between two manual connection attempts for one device (repeated requests cannot hammer a device
#: or bypass the gateway's own reconnect back-off).
MANUAL_CONNECT_COOLDOWN_S: Final = 5.0

DEVICE_COUNTERS: Final = (
    "registrations",
    "registrations_refused",
    "registrations_duplicate",
    "reauthorisations",
    "updates",
    "revocations",
    "revocations_repeated",
    "withdrawals_unfinished",
    "connection_requests",
    "connection_requests_accepted",
    "connection_requests_refused",
    "connection_requests_deferred",
    "disconnections",
    "bench_port_selections",
    "idempotency_replays",
    "idempotency_conflicts",
    "idempotency_records_purged",
    "access_refusals",
    "live_snapshots",
    "live_values_stale",
    "live_values_unavailable",
    "live_reads_repeated",
    "persistence_failures",
    "writes_completed_after_cancellation",
    "reads_completed_after_cancellation",
    "operations_refused_stopping",
)

_ADMITTING: Final = frozenset({ConnectionState.COMPATIBLE, ConnectionState.STREAMING})
_BATTERY_MEASURED: Final = frozenset({"ok", "low", "recovering"})


# ------------------------------------------------------------------------------------------------ refusals
class DeviceError(Exception):
    """A refusal with a stable ``reason`` (never a value, path or peer reference)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class DeviceNotFoundError(DeviceError):
    """No such device, or not accessible to the principal (answered alike)."""


class DeviceRevokedError(DeviceError):
    pass


class DeviceConflictError(DeviceError):
    pass


class AssessmentMissingError(DeviceError):
    """The device exists but has never been assessed."""


class RegistryUnavailableError(DeviceError):
    """The registry cannot be used (storage disabled, the store not open, a failed write, or stopping)."""


class StorageConsentRequiredError(DeviceError):
    """The user has not consented to local storage, so nothing the device sends could be stored."""


class IdempotencyKeyReusedError(DeviceError):
    pass


class RegistrationForbiddenError(DeviceError):
    pass


class CursorRefusedError(DeviceError):
    """``cursor_invalid`` or ``cursor_expired``."""


@dataclass(frozen=True)
class Outcome:
    status_code: int
    device: RegisteredDevice


def needs_reauthorisation(row: DeviceRow) -> bool:
    """The ``reauthorisation_required`` presentation value: a restore marked this registration for renewed trust and
    it is not revoked. Revocation is permanent and stays the authoritative state; a revoked registration is never
    offered the re-registration path. Eligibility is enforced separately when a connection is requested."""
    return row.reauthorisation_required and not row.revoked


def _view(
    method: Callable[Concatenate[DeviceService, P], Awaitable[T]],
) -> Callable[Concatenate[DeviceService, P], Coroutine[Any, Any, T]]:
    """An operation that only reads (``DeviceService._viewing``)."""

    @functools.wraps(method)
    async def viewing(self: DeviceService, /, *args: P.args, **kwargs: P.kwargs) -> T:
        with self._viewing():
            return await method(self, *args, **kwargs)

    return viewing


class DeviceService:
    def __init__(
        self,
        *,
        transport: BleTransport | None = None,
        storage_enabled: bool,
        bench_usb_serial: bool = False,
        gateway_config: GatewayConfig | None = None,
        gate_limits: GateLimits | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        utc_now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.transport = transport
        self.storage_enabled = storage_enabled
        self.bench_usb_serial = bench_usb_serial
        self.gateway_config = gateway_config
        self.gate_limits = gate_limits
        self._mono = monotonic
        self._utc = utc_now
        self.discovery = DiscoveryService(transport, monotonic=monotonic, utc_now=utc_now)
        self.counters = Counters(DEVICE_COUNTERS)
        self.store: TelemetryStore | None = None
        self.ingestion: IngestionService | None = None
        self.repo: DeviceRepository | None = None
        self.gateway: GatewayService | None = None
        self.tracker: LiveTracker | None = None
        self._registry_lock = asyncio.Lock()
        self._device_locks = ScopedLocks()
        self._idem_locks = ScopedLocks()
        self._last_manual: dict[str, float] = {}
        self._closed = False
        self._in_flight = 0
        self._idle = asyncio.Event()
        self._idle.set()
        #: Requests that only read. They change nothing, so ``stop`` ends the gateway without waiting for them.
        self._viewers = 0
        self._reads = OwnedReads(self._read_abandoned, self._settle)
        self._unread = asyncio.Event()  # no viewer, and no read held
        self._unread.set()

    # ------------------------------------------------------------------------------------------ lifecycle
    def start(self, store: TelemetryStore | None, ingestion: IngestionService | None, policy: Any) -> None:
        """Bind to the open store and its writer; start the gateway when a transport is configured. Without an
        open store the registry is unavailable (no volatile or plaintext fallback)."""
        if store is None or ingestion is None or not store.is_open:
            return
        self.store, self.ingestion = store, ingestion
        self.repo = DeviceRepository(store)
        self.tracker = LiveTracker(ingestion.bus)
        if self.transport is not None:
            self.gateway = GatewayService(
                self.transport,
                store,
                ingestion,
                config=self.gateway_config,
                policy=policy,
                limits=self.gate_limits,
                monotonic=self._mono,
                utc_now=self._utc,
                bench_authorised=self.bench_usb_serial,
            )
            self.gateway.start()

    async def stop(self, timeout_s: float) -> list[str]:
        """Refuse new operations, drain running ones, end discovery and the gateway, then drain the reads. Returns what
        did not finish: ``device_operations`` (a request still runs), ``device_discovery``, ``gateway`` and
        ``device_reads`` (a worker whose caller is gone does)."""
        self._closed = True
        unfinished: list[str] = []
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        if not await _set_by(self._idle, deadline):
            unfinished.append("device_operations")
        if not await self.discovery.stop(max(0.0, deadline - loop.time())):
            unfinished.append("device_discovery")
        if self.gateway is not None and await self.gateway.stop(timeout_s=max(0.01, deadline - loop.time())):
            unfinished.append("gateway")
        if not await _set_by(self._unread, deadline):
            if self._viewers and "device_operations" not in unfinished:
                unfinished.append("device_operations")
            if self._reads.abandoned:
                unfinished.append("device_reads")
        log_event(
            _log,
            OperationalEvent.DEVICE_SERVICE_STOPPED,
            logging.WARNING if unfinished else logging.INFO,
            unfinished=unfinished,
        )
        return unfinished

    def _admit(self) -> None:
        if self._closed:
            self.counters.add("operations_refused_stopping")
            raise RegistryUnavailableError("stopping")

    @contextlib.asynccontextmanager
    async def _operation(self) -> AsyncIterator[None]:
        """A request that may change something."""
        self._admit()
        self._in_flight += 1
        self._idle.clear()
        try:
            yield
        finally:
            self._in_flight -= 1
            if self._in_flight == 0:
                self._idle.set()

    @contextlib.contextmanager
    def _viewing(self) -> Iterator[None]:
        """A request that only reads."""
        self._admit()
        self._viewers += 1
        self._unread.clear()
        try:
            yield
        finally:
            self._viewers -= 1
            self._settle()

    def _settle(self) -> None:
        if self._viewers == 0 and not self._reads:
            self._unread.set()

    def readiness(self) -> tuple[str, str, str]:
        """(component status, detail, state) for ``/health/ready``. Never required: a backend without device
        management still serves authentication and storage."""
        if not self.storage_enabled:
            return "disabled", "device management requires the encrypted store (storage is not enabled)", "disabled"
        if self._closed:
            return "not_ready", "device management is stopping", "stopping"
        if self.repo is None or self.store is None or not self.store.is_open:
            return "not_ready", "the encrypted store is not open", "storage_unavailable"
        if self.gateway is None:
            detail = "registry available; no BLE transport (discovery and connections unavailable)"
            return "ready", detail, "no_transport"
        if self._link() == "usb_serial_bench":
            return "ready", "registry and gateway available; BENCH: USB serial bench link (never a person)", "ready"
        return "ready", "registry and gateway available", "ready"

    def _link(self) -> str | None:
        link = getattr(self.transport, "link", None)
        return link if isinstance(link, str) else None

    @property
    def in_flight(self) -> int:
        """Requests in progress, whether they change something or only read."""
        return self._in_flight + self._viewers

    async def run_cleanup(self, interval_s: float = CLEANUP_INTERVAL_S) -> None:
        """Supervised task: delete expired idempotency records and forget expired candidates, at start and then
        every ``interval_s``."""
        while True:
            self.discovery.expire()
            await self.purge_idempotency()
            await asyncio.sleep(interval_s)

    async def purge_idempotency(self) -> int:
        if self.repo is None or self.ingestion is None or self._closed:
            return 0
        try:
            n = await self.ingestion.call_writer(self.repo.purge_idempotency, self._utc())
        except Exception:  # noqa: BLE001 - retried at the next interval; the window check never returns expired rows
            self.counters.add("persistence_failures")
            log_event(_log, OperationalEvent.DEVICE_PERSISTENCE_FAILED, logging.WARNING, operation="cleanup")
            return 0
        if n:
            self.counters.add("idempotency_records_purged", n)
            log_event(_log, OperationalEvent.IDEMPOTENCY_CLEANUP, deleted=n)
        return n

    # ------------------------------------------------------------------------------------------- helpers
    def _registry(self) -> tuple[DeviceRepository, IngestionService]:
        if not self.storage_enabled:
            raise RegistryUnavailableError("storage_disabled")
        if self.repo is None or self.ingestion is None or self.store is None or not self.store.is_open:
            raise RegistryUnavailableError("storage_unavailable")
        return self.repo, self.ingestion

    async def _read(self, fn: Callable[..., T], *args: Any) -> T:
        """Run ``fn`` on a worker thread, owned until the worker has finished (``services/reads.py``): ``stop`` waits
        for it even if the caller is cancelled. Only inside ``_operation`` or ``_view``."""
        self._unread.clear()
        try:
            return await self._reads.run(functools.partial(fn, *args))
        except ReadFailedError as e:
            self._read_failed("read")
            raise RegistryUnavailableError("storage_read_failed") from e.failure

    def _read_failed(self, operation: str) -> None:
        self.counters.add("persistence_failures")
        log_event(_log, OperationalEvent.DEVICE_PERSISTENCE_FAILED, logging.WARNING, operation=operation)

    def _read_abandoned(self, failure: BaseException | None) -> None:
        """A read whose caller was cancelled has run to its end."""
        self.counters.add("reads_completed_after_cancellation")
        if failure is not None:
            self._read_failed("cancelled")

    async def _owned(self, ingestion: IngestionService, fn: Callable[..., T], *args: Any) -> T:
        """A write owned to its end (``services/idempotency.py``); one that outlived its caller is counted."""

        def on_cancelled(failure: BaseException | None) -> None:
            self.counters.add("writes_completed_after_cancellation")
            if failure is not None:
                self.counters.add("persistence_failures")
                log_event(_log, OperationalEvent.DEVICE_PERSISTENCE_FAILED, logging.WARNING, operation="cancelled")

        return await owned_write(ingestion, on_cancelled, fn, *args)

    async def _write(self, operation: str, fn: Callable[..., T], *args: Any) -> T:
        _, ingestion = self._registry()
        try:
            return await self._owned(ingestion, fn, *args)
        except (DeviceAlreadyRegisteredError, RegistryFullError):
            raise
        except Exception as e:
            self.counters.add("persistence_failures")
            log_event(_log, OperationalEvent.DEVICE_PERSISTENCE_FAILED, logging.ERROR, operation=operation)
            raise RegistryUnavailableError("persistence_failed") from e

    def _refuse_access(self, principal: Principal, operation: str) -> DeviceNotFoundError:
        self.counters.add("access_refusals")
        log_event(
            _log, OperationalEvent.DEVICE_ACCESS_DENIED, operation=operation, client=principal.client_id, status=404
        )
        return DeviceNotFoundError("device_not_found")

    async def _visible(self, principal: Principal, device_id: str, operation: str) -> DeviceRow:
        """The device, if it exists and the principal may see it; otherwise ``DeviceNotFoundError`` (alike)."""
        repo, _ = self._registry()
        if not principal.access.allows_device(device_id):
            raise self._refuse_access(principal, operation)
        row = await self._read(repo.get, device_id)
        if row is None:
            raise DeviceNotFoundError("device_not_found")
        return row

    def _worker(self, row: DeviceRow) -> Any:
        if self.gateway is None:
            return None
        return self.gateway.workers.get(row.peer_ref)

    def connection_state(self, row: DeviceRow) -> ConnectionState:
        """The gateway's view of the device link: no worker means no link (disconnected)."""
        worker = self._worker(row)
        if worker is None:
            return ConnectionState.DISCONNECTED
        if worker.finished_reason == "incompatible":
            return ConnectionState.INCOMPATIBLE
        if worker.finished_reason is not None:
            return ConnectionState.DISCONNECTED
        state: ConnectionState = worker.link.state
        return state

    def _live_boot(self, row: DeviceRow) -> tuple[str, int] | None:
        """(boot id, generation) of an admitting connection, or None."""
        worker = self._worker(row)
        if worker is None or worker.finished_reason is not None or worker.link.state not in _ADMITTING:
            return None
        identity = worker.link.assessed_identity()
        snap = worker.link.boot_snapshot()
        if identity is None or snap is None:
            return None
        return identity.boot_id, snap.generation

    def _live_identity(self, row: DeviceRow) -> DeviceInfo | None:
        """The DEVICE_INFO the device declared most recently (open connection first, then the last compatible)."""
        worker = self._worker(row)
        if worker is not None and worker.finished_reason is None:
            report = worker.link.compatibility
            identity = worker.link.assessed_identity()
            if identity is not None and report is not None and report.verdict == "compatible":
                info: DeviceInfo = to_device_info(identity)
                return info
        return row.last_identity

    def _live_report(self, row: DeviceRow) -> CompatibilityReport | None:
        worker = self._worker(row)
        if worker is not None and worker.finished_reason is None and worker.link.compatibility is not None:
            report: CompatibilityReport = worker.link.compatibility
            return report
        return None

    async def _report(self, row: DeviceRow) -> CompatibilityReport | None:
        report = self._live_report(row)
        if report is not None:
            return report
        repo, _ = self._registry()
        return await self._read(repo.latest_report, row.pk)

    async def view(self, row: DeviceRow) -> RegisteredDevice:
        # The gateway's state, identity and assessment are read together, before any await, so the representation
        # never pairs a link state with an assessment of another moment (a stored report fills in only when the
        # gateway holds none).
        state = self.connection_state(row)
        identity = self._live_identity(row)
        report = self._live_report(row)
        if report is None:
            repo, _ = self._registry()
            report = await self._read(repo.latest_report, row.pk)
        if report is not None and report.data_origin is not None:
            origin = report.data_origin
        else:
            origin = DataOrigin.SIMULATED if row.transport_kind.value == "simulated" else DataOrigin.DEVICE_LIVE
        return RegisteredDevice(
            device_id=row.device_id,
            display_name=row.display_name,
            hardware_line=report.hardware_line if report is not None else None,
            connection_state=state,
            data_origin=origin,
            last_device_info=identity,
            last_compatibility=report,
            registered_at=row.registered_at,
            last_seen_at=row.last_seen_at,
            revoked=row.revoked,
            reauthorisation_required=needs_reauthorisation(row),
        )

    # ------------------------------------------------------------------------------------------ features
    def _storage_consent(self) -> bool:
        try:
            return self.store is not None and self.store.consent.grant(ConsentPurpose.LOCAL_STORAGE) is not None
        except ConsentUnavailableError:
            return False

    def features(self, *, analytics_consent: bool = False) -> list[FeatureAvailability]:
        facts = DeploymentFacts(
            storage_enabled=self.storage_enabled,
            store_open=self.store is not None and self.store.is_open and self.ingestion is not None,
            transport=("usb_serial_bench" if self._link() == "usb_serial_bench" else "simulated")
            if self.transport is not None
            else "none",
            storage_consent=self._storage_consent(),
            analytics_consent=analytics_consent,
        )
        return [FeatureAvailability(feature=f.feature, status=f.status, detail=f.detail) for f in feature_matrix(facts)]

    # ----------------------------------------------------------------------------------------- discovery
    @_view
    async def discovery_state(self, principal: Principal) -> DiscoveryState:
        return await self._discovery_state(principal)

    async def _discovery_state(self, principal: Principal) -> DiscoveryState:
        snap = self.discovery.snapshot()
        registered: dict[str, DeviceRow] = {}
        if self.repo is not None and self.transport is not None and snap.candidates:
            registered = await self._read(
                self.repo.by_peers, self.transport.kind, [c.peer_ref for c in snap.candidates]
            )
        candidates = []
        for c in snap.candidates:
            row = registered.get(c.peer_ref)
            if row is not None and not principal.access.allows_device(row.device_id):
                continue  # a device the principal cannot see is not disclosed as nearby either
            candidates.append(
                DiscoveredCandidate(
                    candidate_id=c.candidate_id,
                    advertised_name="Auralis",
                    service_uuid_present=True,  # the transport reports only advertisers of the AURALIS service
                    rssi_dbm=c.rssi_dbm,
                    already_registered_device_id=row.device_id if row is not None else None,
                    reauthorisation_required=row is not None and needs_reauthorisation(row),
                    first_seen_at=c.first_seen_at,
                )
            )
        return DiscoveryState(
            scanning=snap.scanning,
            scan_ends_at=snap.scan_ends_at,
            candidates=candidates,
            adapter=snap.adapter,
            guidance=list(getattr(self.transport, "guidance", GUIDANCE)),
        )

    async def start_scan(
        self,
        principal: Principal,
        duration_s: int,
        spawn: Callable[[str, Coroutine[Any, Any, None]], asyncio.Task[None]],
    ) -> DiscoveryState:
        async with self._operation():
            try:
                self.discovery.start(duration_s, spawn)
            except ScanInProgressError:
                raise DeviceConflictError("scan_in_progress") from None
            except DiscoveryUnavailableError as e:
                raise DeviceConflictError(e.reason) from None
            return await self._discovery_state(principal)

    # -------------------------------------------------------------------------------------- idempotency
    async def _idempotent(
        self,
        principal: Principal,
        operation_id: str,
        key: str | None,
        digest: str,
        *,
        execute: Callable[[IdempotencyWrite | None], Awaitable[Outcome]],
        status_code: int,
    ) -> Outcome:
        """Run ``execute`` once per (client, operation, key). A replay within the window answers with the recorded
        status and the resource's current representation, after the same access checks as a first request; the
        same key with another request is refused. Requests of one scope are serialised, so concurrent duplicates
        produce one effect."""
        if key is None:
            return await execute(None)
        repo, _ = self._registry()
        kd = key_digest(key)
        async with self._idem_locks.hold((principal.client_id, operation_id, kd)):
            now = self._utc()
            rec = await self._read(repo.idempotency, principal.client_id, operation_id, kd, now)
            if rec is not None:
                if rec.request_digest != digest:
                    self.counters.add("idempotency_conflicts")
                    log_event(_log, OperationalEvent.IDEMPOTENCY_KEY_REUSED, operation=operation_id)
                    raise IdempotencyKeyReusedError("idempotency_key_reused")
                self.counters.add("idempotency_replays")
                log_event(_log, OperationalEvent.IDEMPOTENCY_REPLAYED, operation=operation_id)
                row = await self._visible(principal, rec.resource_id, operation_id)
                return Outcome(rec.status_code, await self.view(row))
            expires = now + IDEMPOTENCY_WINDOW
            write = IdempotencyWrite(principal.client_id, operation_id, kd, digest, status_code, expires)
            try:
                return await execute(write)
            except IdempotencyCollisionError:  # pragma: no cover - excluded by the scope lock and the store lock
                raise RegistryUnavailableError("persistence_failed") from None

    # -------------------------------------------------------------------------------------- registration
    async def register(
        self, principal: Principal, candidate_id: str, display_name: str | None, key: str | None
    ) -> Outcome:
        async with self._operation():
            if principal.access.devices is not None:
                self.counters.add("registrations_refused")
                raise RegistrationForbiddenError("restricted_principal")
            repo, _ = self._registry()
            admitted = self._storage_admission()  # for the first connection: the registration itself needs no consent
            digest = request_digest("register_device", {}, {"candidate_id": candidate_id, "display_name": display_name})

            async def execute(idem: IdempotencyWrite | None) -> Outcome:
                async with self._registry_lock:
                    candidate = self.discovery.resolve(candidate_id)
                    if candidate is None or self.transport is None:
                        self.counters.add("registrations_refused")
                        log_event(_log, OperationalEvent.DEVICE_REGISTRATION_REFUSED, reason="candidate_unavailable")
                        raise DeviceConflictError("candidate_unavailable")
                    try:
                        row, reauthorised = await self._write(
                            "register",
                            repo.register,
                            self.transport.kind,
                            candidate.peer_ref,
                            display_name,
                            idem,
                            self._utc(),
                        )
                    except DeviceAlreadyRegisteredError as e:
                        self.counters.add("registrations_duplicate")
                        log_event(_log, OperationalEvent.DEVICE_REGISTRATION_REFUSED, reason="already_registered")
                        if e.revoked:
                            raise DeviceRevokedError("device_revoked") from None
                        raise DeviceConflictError("already_registered") from None
                    except RegistryFullError:
                        self.counters.add("registrations_refused")
                        log_event(_log, OperationalEvent.DEVICE_REGISTRATION_REFUSED, reason="registry_full")
                        raise DeviceConflictError("registry_full") from None
                self.counters.add("registrations")
                if reauthorised:  # a registration a restore brought back is trusted again (same id and history)
                    self.counters.add("reauthorisations")
                log_event(_log, OperationalEvent.DEVICE_REGISTERED, device_id=row.device_id, reauthorised=reauthorised)
                # The first connection starts after the commit; its outcome is the device's connection state,
                # never part of the registration (a failure to start is logged and leaves the device disconnected).
                async with self._device_locks.hold(row.device_id):
                    await self._start_worker(row, admitted, initial=True)
                return Outcome(201, await self.view(row))

            return await self._idempotent(principal, "register_device", key, digest, execute=execute, status_code=201)

    # ---------------------------------------------------------------------------------------- management
    @_view
    async def list_devices(
        self, principal: Principal, cursor: str | None, limit: int
    ) -> tuple[list[RegisteredDevice], str | None]:
        """One page of the accessible devices, most recently registered first, and the next page's cursor (None at the
        end). The access filter is applied in the query, before ordering and limiting."""
        repo, _ = self._registry()
        store = self.store
        if store is None:  # pragma: no cover - _registry() refuses this
            raise RegistryUnavailableError("storage_unavailable")
        key = store.cursor_key().material
        epoch = int((await self._read(lambda: store.reader().metadata()))["cursor_epoch"])
        scope = device_cursor.scope_digest(principal.client_id, principal.access.devices)
        after: SortKey | None = None
        if cursor is not None:
            try:
                after = device_cursor.decode(key, epoch, cursor, scope, self._utc())
            except device_cursor.DeviceCursorError as e:
                raise CursorRefusedError(e.code) from None
        accessible = principal.access.devices
        rows = await self._read(lambda: repo.page(accessible=accessible, after=after, limit=limit + 1))
        more = len(rows) > limit
        rows = rows[:limit]
        items = [await self.view(r) for r in rows]
        next_cursor = (
            device_cursor.encode(key, epoch, SortKey.of(rows[-1]), scope, self._utc()) if more and rows else None
        )
        return items, next_cursor

    @_view
    async def get(self, principal: Principal, device_id: str) -> RegisteredDevice:
        return await self.view(await self._visible(principal, device_id, "get_device"))

    async def update(self, principal: Principal, device_id: str, display_name: str | None) -> RegisteredDevice:
        async with self._operation():
            row = await self._visible(principal, device_id, "update_device")
            repo, _ = self._registry()
            async with self._device_locks.hold(row.device_id):
                updated = await self._write("update", repo.rename, row.device_id, display_name)
            if updated is None:  # pragma: no cover - rows are never deleted while the service runs
                raise DeviceNotFoundError("device_not_found")
            self.counters.add("updates")
            log_event(_log, OperationalEvent.DEVICE_UPDATED, device_id=row.device_id)
            return await self.view(updated)

    async def revoke(self, principal: Principal, device_id: str, key: str | None) -> Outcome:
        async with self._operation():
            row = await self._visible(principal, device_id, "revoke_device")
            repo, _ = self._registry()
            digest = request_digest("revoke_device", {"device_id": device_id}, None)

            async def execute(idem: IdempotencyWrite | None) -> Outcome:
                async with self._device_locks.hold(row.device_id):
                    current = await self._read(repo.get, row.device_id)
                    if current is None:  # pragma: no cover - rows are never deleted while the service runs
                        raise DeviceNotFoundError("device_not_found")
                    # Withdraw the gateway first: the device is disconnected and its records received so far are
                    # drained before the revocation is recorded. A failed write then leaves it disconnected (never
                    # reported revoked); a later request repeats the revocation. A withdrawal that did not finish in
                    # time is still followed by the revocation (the gateway re-reads it before any connection); the
                    # worker stays tracked, so the reported connection state is the worker's real one meanwhile.
                    withdrawn = await self._withdraw(current, "device_revoked")
                    revoked = await self._write("revoke", repo.revoke, row.device_id, idem, self._utc())
                if revoked is None:  # pragma: no cover - rows are never deleted while the service runs
                    raise DeviceNotFoundError("device_not_found")
                self.counters.add("revocations_repeated" if current.revoked else "revocations")
                log_event(
                    _log,
                    OperationalEvent.DEVICE_REVOKED,
                    logging.INFO if withdrawn else logging.WARNING,
                    device_id=row.device_id,
                    repeated=current.revoked,
                    withdrawn=withdrawn,
                )
                return Outcome(200, await self.view(revoked))

            return await self._idempotent(principal, "revoke_device", key, digest, execute=execute, status_code=200)

    # ---------------------------------------------------------------------------------------- connection
    async def _withdraw(self, row: DeviceRow, cause: str) -> bool:
        """Stop the gateway's worker for the device. True when it ended by itself (or there was none); False when
        it had to be cancelled or is still running (counted; the worker stays visible until it has ended)."""
        if self.gateway is None or row.peer_ref not in self.gateway.workers:
            return True
        timeout = (self.gateway_config or GatewayConfig()).connect_timeout_s
        if await self.gateway.remove_device(row.peer_ref, cause=cause, timeout_s=timeout):
            return True
        self.counters.add("withdrawals_unfinished")
        return False

    async def _start_worker(self, row: DeviceRow, admitted: Admission, *, initial: bool = False) -> ConnectionAttempt:
        """Ask the gateway to manage the device (caller holds the device lock). Refusals are returned as a
        not-accepted attempt with the reason; the gateway checks the store's revocation state itself."""
        if self.gateway is None:
            return ConnectionAttempt(
                device_id=row.device_id, accepted=False, state="disconnected", reason="transport_unavailable"
            )
        worker = self._worker(row)
        if worker is not None and worker.finished_reason is not None:
            await self.gateway.remove_device(row.peer_ref)  # an ended worker: nothing left to stop
        try:
            worker = await self.gateway.add_device(row.peer_ref, admitted=admitted)
        except GatewayRefusedError as e:
            if not initial:
                raise
            log_event(_log, OperationalEvent.DEVICE_CONNECTION_REFUSED, logging.WARNING, reason=e.code)
            return ConnectionAttempt(device_id=row.device_id, accepted=False, state="disconnected", reason=e.code)
        self._last_manual[row.device_id] = self._mono()
        return ConnectionAttempt(device_id=row.device_id, accepted=True, state=worker.link.state.value, reason=None)

    async def request_connection(self, principal: Principal, device_id: str) -> ConnectionAttempt:
        async with self._operation():
            admitted = self._storage_admission()
            row = await self._visible(principal, device_id, "request_connection")
            repo, _ = self._registry()
            self.counters.add("connection_requests")
            async with self._device_locks.hold(row.device_id):
                current = await self._read(repo.get, row.device_id)  # revocation may have committed meanwhile
                if current is None or current.revoked:
                    self._refused_connection("device_revoked")
                    raise DeviceRevokedError("device_revoked")
                if current.reauthorisation_required:
                    self._refused_connection("reauthorisation_required")
                    raise DeviceConflictError("reauthorisation_required")
                if self.gateway is None:
                    self._refused_connection("transport_unavailable")
                    raise DeviceConflictError("transport_unavailable")
                self._require_storage_consent(admitted)
                worker = self._worker(current)
                if worker is not None and worker.finished_reason is None:
                    state: ConnectionState = worker.link.state
                    reason = "reconnect_scheduled" if state is ConnectionState.RECONNECTING else "busy"
                    return self._deferred(current, state, reason)
                last = self._last_manual.get(current.device_id)
                if last is not None and self._mono() - last < MANUAL_CONNECT_COOLDOWN_S:
                    return self._deferred(current, self.connection_state(current), "cooldown")
                try:
                    attempt = await self._start_worker(current, admitted)
                except GatewayRefusedError as e:
                    self._refused_connection(e.code)
                    if e.code == "device_revoked":
                        raise DeviceRevokedError("device_revoked") from None
                    if e.code == "storage_consent_required":  # withdrawn while the gateway read the registration
                        raise StorageConsentRequiredError(e.code) from None
                    raise DeviceConflictError(e.code) from None
            self.counters.add("connection_requests_accepted")
            log_event(_log, OperationalEvent.DEVICE_CONNECTION_REQUESTED, device_id=row.device_id, accepted=True)
            return attempt

    async def disconnect(self, principal: Principal, device_id: str) -> ConnectionAttempt:
        """Close the gateway's connection to the device and stop managing it until a connection is requested again.
        Nothing reconnects by itself afterwards. The registration, records and consent are unchanged; the time while
        disconnected is a gap like any other. Idempotent: a device that is not connected answers the same."""
        async with self._operation():
            row = await self._visible(principal, device_id, "disconnect_device")
            async with self._device_locks.hold(row.device_id):
                ended = await self._withdraw(row, "user_disconnected")
                self._last_manual.pop(row.device_id, None)  # a deliberate disconnect may be followed by Connect at once
            self.counters.add("disconnections")
            log_event(_log, OperationalEvent.DEVICE_DISCONNECTED, device_id=row.device_id, ended=ended)
            current = await self._read(self._registry()[0].get, row.device_id) or row
            return ConnectionAttempt(
                device_id=row.device_id,
                accepted=ended,
                state=self.connection_state(current).value,
                reason=None if ended else "still_closing",
            )

    # ------------------------------------------------------------------------------- USB bench link ports
    def _usb_bench(self) -> Any | None:
        """The USB serial bench transport, when the gateway runs it (bench mode); otherwise None."""
        t = self.transport
        if not self.bench_usb_serial or t is None or getattr(type(t), "bench_usb_serial", False) is not True:
            return None
        return t

    def usb_ports(self, principal: Principal) -> UsbPortList:
        """Every serial port of this computer, for choosing the wearable's port. Reads the OS list; opens nothing."""
        del principal  # ports are not devices: the read scope is the whole guard
        t = self._usb_bench()
        if t is None:
            return UsbPortList(
                enabled=False,
                selected_port=None,
                ports=[],
                guidance=["The gateway is not in bench mode, so it does not use USB serial ports."],
            )
        ports = [UsbPort.model_validate(p) for p in t.ports()]
        guidance = [
            "Close any serial monitor first: the gateway needs the wearable's port to itself.",
            "Scan for devices probes every Espressif USB port (vendor 0x303A), or only the port you select.",
            "Only the diagnostic bench firmware answers. Bench only: connect test fixtures, never a person.",
        ]
        return UsbPortList(enabled=True, selected_port=t.selected_port, ports=ports, guidance=guidance)

    def usb_raw_samples(self, principal: Principal) -> UsbRawSamples:
        """The bench raw-sample lines of the current USB connection (memory only; empty outside bench mode)."""
        del principal
        t = self._usb_bench()
        if t is None:
            return UsbRawSamples(enabled=False, connected=False, synthetic=False, port=None, samples=[])
        port, connected, synthetic, raw = t.raw_samples()
        samples = [
            UsbRawSample(
                received_at=r["received_at"],
                uptime_ms=r["ms"],
                ir_last=r["ir"],
                ir_min=r["ir_min"],
                ir_max=r["ir_max"],
                ir_samples=r["ir_n"],
                node_v=r["node_v"],
                ref_v=r["ref_v"],
                raw_us=r["raw_us"],
                eda_us=r["eda_us"],
                eda_invalid=r["eda_inv"],
                eda_frames=r["eda_n"],
                temp_c=r["temp_c"],
                supply_v=r["supply_v"],
                motion_g=r["motion_g"],
                motion_samples=r["motion_n"],
                beat_bpm=r["hr_bpm"],
                beat_quality=r["hr_q"],
                beats_30s=r["hr_n"],
            )
            for r in raw
        ]
        return UsbRawSamples(enabled=True, connected=connected, synthetic=synthetic, port=port, samples=samples)

    def select_usb_port(self, principal: Principal, port: str | None) -> UsbPortList:
        """Restrict discovery to one listed port (None: every Espressif USB port). Refused outside bench mode and
        for a port the operating system does not list."""
        t = self._usb_bench()
        if t is None:
            if port is None:  # "probe every Espressif port": outside bench mode there is nothing to restrict
                return self.usb_ports(principal)
            raise DeviceConflictError("bench_mode_off")
        if port is not None and port not in {p["device"] for p in t.ports()}:
            raise DeviceNotFoundError("port_not_found")
        t.select_port(port)
        self.counters.add("bench_port_selections")
        log_event(_log, OperationalEvent.BENCH_PORT_SELECTED, automatic=port is None)
        return self.usb_ports(principal)

    def _storage_admission(self) -> Admission:
        """The consent to local storage an operation begins under: taken before the operation waits for anything."""
        if self.store is None:
            return Admission(None, known=False)
        return self.store.consent.admit(ConsentPurpose.LOCAL_STORAGE)

    def _require_storage_consent(self, admitted: Admission) -> None:
        """Connecting is recording: under the consent the request was admitted under, if it is still in force. The
        gateway asks again at the moment it starts the connection."""
        if self.store is None:  # pragma: no cover - the registry was used just before
            raise RegistryUnavailableError("storage_unavailable")
        try:
            grant = admitted.required()
            consented = grant is not None and self.store.consent.grant(ConsentPurpose.LOCAL_STORAGE) == grant
        except ConsentUnavailableError:
            self._refused_connection("consent_unavailable")
            raise RegistryUnavailableError("consent_unavailable") from None
        if not consented:
            self._refused_connection("storage_consent_required")
            raise StorageConsentRequiredError("storage_consent_required")

    def _refused_connection(self, reason: str) -> None:
        self.counters.add("connection_requests_refused")
        log_event(_log, OperationalEvent.DEVICE_CONNECTION_REFUSED, reason=reason)

    def _deferred(self, row: DeviceRow, state: ConnectionState, reason: str) -> ConnectionAttempt:
        self.counters.add("connection_requests_deferred")
        log_event(_log, OperationalEvent.DEVICE_CONNECTION_REQUESTED, device_id=row.device_id, accepted=False)
        return ConnectionAttempt(device_id=row.device_id, accepted=False, state=state.value, reason=reason)

    # ------------------------------------------------------------------------------- assessment views
    @_view
    async def capabilities(self, principal: Principal, device_id: str) -> CapabilityView:
        row = await self._visible(principal, device_id, "get_device_capabilities")
        identity = self._live_identity(row)
        assessed_at: datetime | None = None
        if identity is not None:
            report = await self._report(row)
            if report is not None and report.verdict == "compatible":
                assessed_at = report.assessed_at
            else:
                repo, _ = self._registry()
                assessed_at = await self._read(repo.latest_compatible_assessed_at, row.pk)
        return capability_view(row.device_id, identity, assessed_at)

    @_view
    async def compatibility(self, principal: Principal, device_id: str) -> CompatibilityReport:
        row = await self._visible(principal, device_id, "get_device_compatibility")
        report = await self._report(row)
        if report is None:
            raise AssessmentMissingError("not_assessed")
        return report

    # ------------------------------------------------------------------------------------- live views
    def _limits(self, row: DeviceRow) -> tuple[float | None, float | None]:
        identity = self._live_identity(row)
        if identity is None:
            return None, None
        return inference_limit_s(identity.step_s), status_limit_s(identity.status_period_s)

    def _tracked(self, table: dict[str, Observed] | None, row: DeviceRow, session: OpenSession) -> _Value | None:
        return _Value.pick(table.get(row.device_id) if table is not None else None, session)

    async def _observe(self, principal: Principal, row: DeviceRow, *, gap: bool, report: bool) -> _Observation:
        """Everything a live view shows, as of one observation point.

        The store is read first (the open session of an accessible origin, the stored values the tracker does not
        hold, the open gap, the stored compatibility report the gateway does not hold). Then, **without any await**,
        the tracked values, the connection state, the admitting boot, the freshness limits, the live compatibility
        report and the monotonic "now" are read together: the event loop runs the gateway's workers and the tracker,
        so nothing they own can change inside that block, and the state, boot, report and freshness of the response
        describe one instant. If the tracker no longer holds a value it held before the reads (an overflow
        forgot it), or the gateway no longer holds a report it held, the stored value was not read: the reads are
        repeated once, reading the store unconditionally (bounded: at most two passes). The session is the one open
        when the reads began; values of another session are never shown with it."""
        repo, _ = self._registry()
        origins = principal.access.origins
        inf_table = self.tracker.inference if self.tracker is not None else None
        status_table = self.tracker.status if self.tracker is not None else None
        for force in (False, True):
            session = await self._read(repo.open_session, row.pk, origins) if origins else None
            stored_inf = stored_status = stored_report = None
            read_inf = read_status = read_report = False
            if session is not None:
                if force or self._tracked(inf_table, row, session) is None:
                    stored_inf, read_inf = await self._read(repo.latest_record, session, "inference"), True
                if force or self._tracked(status_table, row, session) is None:
                    stored_status, read_status = await self._read(repo.latest_record, session, "device_status"), True
            open_gap = await self._read(repo.open_gap, session) if gap and session is not None else None
            if report and (force or self._live_report(row) is None):
                stored_report, read_report = await self._read(repo.latest_report, row.pk), True
            # ---- the observation point: no await below this line ----
            tracked_inf = self._tracked(inf_table, row, session) if session is not None else None
            tracked_status = self._tracked(status_table, row, session) if session is not None else None
            live_report = self._live_report(row) if report else None
            missing = session is not None and (
                (tracked_inf is None and not read_inf) or (tracked_status is None and not read_status)
            )
            if not force and (missing or (report and live_report is None and not read_report)):
                self.counters.add("live_reads_repeated")
                continue
            inf_limit, status_limit = self._limits(row)
            return _Observation(
                session=session,
                inference=(tracked_inf or _Value.stored(stored_inf)) if session is not None else _Value.none(),
                status=(tracked_status or _Value.stored(stored_status)) if session is not None else _Value.none(),
                open_gap=open_gap,
                report=live_report or stored_report,
                state=self.connection_state(row),
                live_boot=self._live_boot(row),
                inference_limit_s=inf_limit,
                status_limit_s=status_limit,
                now_mono=self._mono(),
            )
        raise AssertionError("unreachable: the second pass reads everything it needs")  # pragma: no cover

    @_view
    async def live(self, principal: Principal, device_id: str) -> LiveSnapshot:
        row = await self._visible(principal, device_id, "get_live_snapshot")
        o = await self._observe(principal, row, gap=True, report=False)
        inf_fresh = o.inference.freshness(o.inference_limit_s, o.now_mono, o.live_boot)
        status_fresh = o.status.freshness(o.status_limit_s, o.now_mono, o.live_boot)
        self._count_freshness(inf_fresh, status_fresh)
        self.counters.add("live_snapshots")
        inf_record = o.inference.record
        status_record = o.status.record
        return LiveSnapshot(
            device_id=row.device_id,
            session_id=o.session.session_id if o.session is not None else None,
            connection_state=o.state,
            inference=inf_record.window if isinstance(inf_record, InferenceWindowRecord) else None,
            inference_received_at=o.inference.received_at,
            inference_freshness=inf_fresh,
            status=status_record.status if isinstance(status_record, DeviceStatusRecord) else None,
            status_freshness=status_fresh,
            open_gap=o.open_gap,
        )

    def _count_freshness(self, *values: Freshness) -> None:
        for f in values:
            if f is Freshness.STALE:
                self.counters.add("live_values_stale")
            elif f is Freshness.UNAVAILABLE:
                self.counters.add("live_values_unavailable")

    @_view
    async def health(self, principal: Principal, device_id: str) -> DeviceHealth:
        row = await self._visible(principal, device_id, "get_device_health")
        o = await self._observe(principal, row, gap=False, report=True)
        status_fresh = o.status.freshness(o.status_limit_s, o.now_mono, o.live_boot)
        self._count_freshness(status_fresh)
        device_status = o.status.record.status if isinstance(o.status.record, DeviceStatusRecord) else None
        return DeviceHealth(
            device_id=row.device_id,
            connection_state=o.state,
            freshness=status_fresh,
            last_seen_at=row.last_seen_at,
            status=device_status,
            status_received_at=o.status.received_at,
            battery_mv_uncalibrated=battery_mv(device_status, o.report),
            compatibility=o.report,
        )


async def _set_by(event: asyncio.Event, deadline: float) -> bool:
    """Whether ``event`` is set by ``deadline`` (loop time); one that is set already counts whatever the time."""
    if not event.is_set():
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(event.wait(), max(0.0, deadline - asyncio.get_running_loop().time()))
    return event.is_set()


@dataclass(frozen=True)
class _Observation:
    """What a live view shows, read at one observation point (``DeviceService._observe``)."""

    session: OpenSession | None
    inference: _Value
    status: _Value
    open_gap: DataGap | None
    report: CompatibilityReport | None
    state: ConnectionState
    live_boot: tuple[str, int] | None
    inference_limit_s: float | None
    status_limit_s: float | None
    now_mono: float


@dataclass(frozen=True)
class _Value:
    """The value of one stream shown by a live view, with what its freshness depends on."""

    record: InferenceWindowRecord | DeviceStatusRecord | None
    received_at: datetime | None
    boot: tuple[str, int] | None
    received_mono: float | None

    @classmethod
    def none(cls) -> _Value:
        return cls(None, None, None, None)

    @classmethod
    def pick(cls, obs: Observed | None, session: OpenSession) -> _Value | None:
        """The tracked value, if it belongs to the session shown (same session, so same device, boot and origin)."""
        if obs is None or obs.session_id != session.session_id or obs.origin is not session.origin:
            return None
        return cls(obs.record, obs.received_at, (obs.boot_id, obs.boot_generation), obs.received_mono)

    @classmethod
    def stored(cls, rec: StoredRecord | None) -> _Value:
        """A value read from the store: it has no monotonic receipt time, so it can never be current."""
        if rec is None:
            return cls.none()
        return cls(rec.payload, rec.received_at, (rec.boot_id, rec.boot_generation), None)

    def freshness(self, limit_s: float | None, now_mono: float, live_boot: tuple[str, int] | None) -> Freshness:
        return freshness(self.boot, self.received_mono, limit_s, now_mono, live_boot, has_value=self.record is not None)


def battery_mv(status: DeviceStatus | None, report: CompatibilityReport | None) -> int | None:
    """The uncalibrated battery estimate, only when the board has a divider and the device reports a measured state.
    Null (never zero) otherwise: not fitted, not sensed, unknown or no status."""
    if status is None or status.hardware is None:
        return None
    if report is not None and report.hardware_line in {line.value for line in NO_BATTERY_SENSE_LINES}:
        return None
    power = status.hardware.power
    if not power.sensed or power.battery_state not in _BATTERY_MEASURED:
        return None
    return power.battery_mv


RecordTypeName = Literal["inference", "device_status", "event", "comm_diag", "cmd_response"]
_RECORD_TYPES: Final[tuple[tuple[str, RecordTypeName], ...]] = (
    ("inference", "inference"),
    ("device_status", "device_status"),
    ("events", "event"),
    ("comm_diag", "comm_diag"),
    ("cmd_query", "cmd_response"),
)


def capability_view(device_id: str, identity: DeviceInfo | None, assessed_at: datetime | None) -> CapabilityView:
    """The declared capabilities as the gateway policy classifies them. A refused capability is listed as refused,
    never as supported; a capability the policy does not know is not reported as supported."""
    if identity is None:
        return CapabilityView(
            device_id=device_id,
            negotiated=False,
            declared=[],
            supported_by_gateway={},
            refused=[],
            record_types=[],
            assessed_at=None,
        )
    declared = list(identity.capabilities)
    supported: dict[str, Any] = {}
    refused: list[str] = []
    for name in declared:
        cls = CAPABILITY_CLASSES[name]  # every name DeviceInfo accepts is classified (test_device_units)
        if cls is CapabilityClass.REFUSED:
            refused.append(name)
        else:
            supported[name] = cls.value
    hardware_line = _hardware_line(identity)
    if hardware_line in NO_BATTERY_SENSE_LINES and "battery_voltage" in supported:
        # Never reached for an admitted device (the policy rejects the declaration); kept so the view cannot
        # present a capability the hardware line lacks.
        supported.pop("battery_voltage")
        refused.append("battery_voltage")
    record_types: list[RecordTypeName] = [rtype for cap, rtype in _RECORD_TYPES if cap in supported]
    return CapabilityView(
        device_id=device_id,
        negotiated=False,
        declared=list[str](declared),
        supported_by_gateway=supported,
        refused=refused,
        record_types=record_types,
        assessed_at=assessed_at,
    )


def _hardware_line(identity: DeviceInfo) -> HardwareLine | None:
    return IDENTITY_PAIRS.get(identity.protocol_minor, {}).get((identity.board, identity.hw_revision))
