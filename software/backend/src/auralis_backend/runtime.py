"""Application runtime: the dependency-injection boundary between the HTTP layer and backend services.

``AppRuntime`` is created by the application factory, stored on ``app.state.runtime`` and handed to route handlers
through ``get_runtime``. Services (telemetry storage and ingestion, authentication, device management with its gateway,
session history, analytics, consent and retention) live here, so routes never construct services or reach module
globals.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Final

from auralis_ble import __version__ as BLE_CLIENT_VERSION
from auralis_ble import protocol as P
from fastapi import Request

from .analytics.service import AnalyticsService
from .auth.repository import ANCHOR_NAME, CredentialAnchor
from .auth.service import AuthService, ConsoleSink
from .ble.compatibility import (
    CAPABILITY_CLASSES,
    GATEWAY_PROTOCOL_MAJOR,
    KNOWN_PROTOCOL_MINORS,
    CompatibilityPolicy,
)
from .ble.gate import GateLimits
from .devices.service import DeviceService
from .domain.application import ConsentPurpose
from .gateway.service import GatewayConfig
from .gateway.transport import BleTransport
from .lifecycle import ComponentRegistry, ComponentStatus, TaskSupervisor
from .observability import OperationalEvent, log_event
from .privacy.retention import RetentionJob
from .privacy.service import PrivacyService
from .security.keys import KeyProtector
from .services.telemetry import TelemetryServices
from .sessions.service import SessionService
from .settings import Settings

_log = logging.getLogger("auralis_backend.runtime")

#: The reference-client release whose code tables this gateway's policy was written against.
EXPECTED_BLE_CLIENT_VERSION: Final = "1.3.0"

#: Components planned for later milestones: listed, never reported ready.
PLANNED_COMPONENTS: Final = {
    "application_api": "planned: alert, export and deletion operations (authentication, identity, real-time ticket, "
    "device management, live snapshot, session history, annotation, session analytics, trend, consent, privacy and "
    "retention operations are served)",
    "realtime_events": "planned: the WebSocket stream (ticket admission is implemented; the stream is not served)",
    "simulator": "planned: simulator and frontend handoff milestone",
}


def ble_policy_self_check() -> list[str]:
    """Problems that make the compatibility policy unusable with the installed reference client."""
    problems: list[str] = []
    if BLE_CLIENT_VERSION != EXPECTED_BLE_CLIENT_VERSION:
        problems.append(f"reference client {BLE_CLIENT_VERSION}, policy written for {EXPECTED_BLE_CLIENT_VERSION}")
    if P.PROTO_MAJOR != GATEWAY_PROTOCOL_MAJOR or KNOWN_PROTOCOL_MINORS[-1] != P.PROTO_MINOR:
        problems.append(f"reference client speaks {P.PROTO_MAJOR}.{P.PROTO_MINOR}")
    if set(P.CAP_NAMES) != set(CAPABILITY_CLASSES):
        problems.append("capability names differ from the policy's classification")
    return problems


@dataclass
class AppRuntime:
    settings: Settings
    components: ComponentRegistry
    supervisor: TaskSupervisor
    compatibility_policy: CompatibilityPolicy
    telemetry: TelemetryServices
    auth: AuthService
    devices: DeviceService
    sessions: SessionService
    analytics: AnalyticsService
    privacy: PrivacyService
    retention: RetentionJob
    #: Key protector for the store (None: the operating system's, DPAPI). Tests substitute failing protectors.
    key_protector: KeyProtector | None = None
    started_monotonic: float = field(default_factory=time.monotonic)
    shutting_down: bool = False
    #: Set by the application lifespan when its shutdown has run to the end (read by the CLI for the exit status).
    shutdown_completed: bool = False
    unfinished_at_shutdown: list[str] = field(default_factory=list)

    @classmethod
    def create(
        cls,
        settings: Settings,
        *,
        key_protector: KeyProtector | None = None,
        auth: AuthService | None = None,
        enrolment_console: ConsoleSink | None = None,
        transport: BleTransport | None = None,
        gateway_config: GatewayConfig | None = None,
        gate_limits: GateLimits | None = None,
    ) -> AppRuntime:
        """``transport`` is the BLE transport of the device gateway. The production entry point passes none (physical
        collection is not authorised); tests and the synthetic demonstration inject a simulated transport."""
        reg = ComponentRegistry()
        reg.set("configuration", ComponentStatus.READY, required=True, detail="validated at start-up")
        problems = ble_policy_self_check()
        reg.set(
            "ble_compatibility_policy",
            ComponentStatus.NOT_READY if problems else ComponentStatus.READY,
            required=True,
            detail="; ".join(problems)
            if problems
            else f"protocol {GATEWAY_PROTOCOL_MAJOR}.x, known minors {list(KNOWN_PROTOCOL_MINORS)}, "
            f"minor policy {settings.ble_minor_version_policy}",
        )
        for name, detail in PLANNED_COMPONENTS.items():
            reg.set(name, ComponentStatus.NOT_IMPLEMENTED, required=False, detail=detail)
        telemetry = TelemetryServices.create(settings)
        telemetry.report(reg)
        sessions = SessionService(storage_enabled=settings.storage_enabled)
        devices = DeviceService(
            transport=transport,
            storage_enabled=settings.storage_enabled,
            bench_usb_serial=settings.bench_usb_serial,
            gateway_config=gateway_config,
            gate_limits=gate_limits,
        )
        runtime = cls(
            settings=settings,
            components=reg,
            supervisor=TaskSupervisor(),
            compatibility_policy=CompatibilityPolicy.from_settings(settings),
            telemetry=telemetry,
            auth=auth or AuthService(allowed_origins=settings.cors_allowed_origins, console=enrolment_console),
            devices=devices,
            sessions=sessions,
            analytics=AnalyticsService(sessions),
            privacy=PrivacyService(sessions, devices),
            retention=RetentionJob(),
            key_protector=key_protector,
        )
        runtime.refresh_components()
        return runtime

    async def start_auth(self) -> None:
        """Start authentication on the credential store that matches the storage configuration: the encrypted store
        when storage is enabled (unavailable, with no fallback, when it could not be opened), memory otherwise."""
        if not self.settings.storage_enabled:
            await self.auth.start_volatile()
            return
        store, ingestion = self.telemetry.store, self.telemetry.ingestion
        if store is None or ingestion is None or not store.is_open:
            self.auth.mark_unavailable(self.telemetry.open_error or "storage_unavailable")
            return
        await self.auth.start_persistent(
            store.transaction,
            ingestion.call_writer,
            CredentialAnchor(store.config.directory / ANCHOR_NAME),
            store.distrust,
        )
        try:
            await ingestion.call_writer(store.refresh_consent)  # what the start-up transaction may have ended
        except Exception as e:  # noqa: BLE001 - without it nothing is permitted; the maintenance reads it again
            for purpose in ConsentPurpose:
                store.consent.unsettle(purpose)
            log_event(
                _log,
                OperationalEvent.PRIVACY_PERSISTENCE_FAILED,
                logging.ERROR,
                operation="start",
                exception_type=type(e).__name__,
            )

    def start_devices(self) -> None:
        """Bind device management, session history, consent and retention to the open encrypted store
        (unavailable, with no fallback, otherwise) and start the gateway when a transport is configured."""
        self.sessions.start(self.telemetry.store, self.telemetry.ingestion)
        self.devices.start(self.telemetry.store, self.telemetry.ingestion, self.compatibility_policy)
        self.privacy.start(self.telemetry.store, self.telemetry.ingestion)
        self.retention.start(self.telemetry.store, self.telemetry.ingestion)

    def start_tasks(self) -> None:
        """The supervised tasks of the services that were started."""
        spawn = self.supervisor.spawn
        spawn("auth-cleanup", self.auth.run_cleanup())
        if self.devices.tracker is not None:
            spawn("device-live-tracker", self.devices.tracker.run())
            spawn("device-cleanup", self.devices.run_cleanup())
        if self.privacy.store is not None:
            spawn("privacy-maintenance", self.privacy.run_maintenance())
            spawn("privacy-retention", self.retention.run())

    def refresh_components(self) -> None:
        """Re-read the states that change at run time (storage, ingestion, authentication, device management)."""
        self.telemetry.report(self.components)
        if self.devices.transport is not None:
            # Code-level injection (tests, the synthetic demonstration) supplies a transport; ``serve`` only the USB
            # serial bench transport, and only with the explicit bench setting.
            link = getattr(self.devices.transport, "link", None)
            bench = link == "usb_serial_bench"
            self.components.set(
                "ble_transport",
                ComponentStatus.READY,
                required=False,
                detail="BENCH: USB serial bench link (diagnostic bench firmware only; physical BLE not authorised)"
                if bench
                else f"{self.devices.transport.kind.value} transport injected (no physical BLE)",
                state="usb_serial_bench" if bench else self.devices.transport.kind.value,
            )
        status, detail, state = self.devices.readiness()
        self.components.set("device_management", ComponentStatus(status), required=False, detail=detail, state=state)
        status, detail, state = self.sessions.readiness()
        self.components.set("session_history", ComponentStatus(status), required=False, detail=detail, state=state)
        status, detail, state = self.analytics.readiness()
        self.components.set("session_analytics", ComponentStatus(status), required=False, detail=detail, state=state)
        status, detail, state = self.privacy.readiness()
        self.components.set("privacy_management", ComponentStatus(status), required=False, detail=detail, state=state)
        ready, detail, state = self.auth.readiness()
        self.components.set(
            "authentication",
            ComponentStatus.READY if ready else ComponentStatus.NOT_READY,
            required=True,
            detail=detail,
            state=state,
        )


def get_runtime(request: Request) -> AppRuntime:
    runtime = getattr(request.app.state, "runtime", None)
    if runtime is None:
        raise RuntimeError("application runtime is not initialised")
    if not isinstance(runtime, AppRuntime):
        raise TypeError("application state holds an unexpected runtime object")
    return runtime
