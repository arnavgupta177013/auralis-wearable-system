"""Application runtime: the dependency-injection boundary between the HTTP layer and backend services.

``AppRuntime`` is created by the application factory, stored on ``app.state.runtime`` and handed to route handlers
through ``get_runtime``. Services (telemetry storage and ingestion, authentication, device management with its gateway,
session history, analytics) live here, so routes never construct services or reach module globals.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Final

from auralis_ble import __version__ as BLE_CLIENT_VERSION
from auralis_ble import protocol as P
from fastapi import Request

from .analytics.consent import AnalyticsConsent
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
from .gateway.service import GatewayConfig
from .gateway.transport import BleTransport
from .lifecycle import ComponentRegistry, ComponentStatus, TaskSupervisor
from .security.keys import KeyProtector
from .services.telemetry import TelemetryServices
from .sessions.service import SessionService
from .settings import Settings

#: The reference-client release whose code tables this gateway's policy was written against.
EXPECTED_BLE_CLIENT_VERSION: Final = "1.3.0"

#: Components planned for later milestones: listed, never reported ready.
PLANNED_COMPONENTS: Final = {
    "application_api": "planned: alert, export and deletion operations (authentication, identity, real-time ticket, "
    "device management, live snapshot, session history, annotation, session analytics and trend operations are served)",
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
        analytics_consent: AnalyticsConsent | None = None,
    ) -> AppRuntime:
        """``transport`` is the BLE transport of the device gateway. The production entry point passes none (physical
        collection is not authorised); tests and the synthetic demonstration inject a simulated transport.
        ``analytics_consent`` answers for the local user's consent to analytics; without it there is none."""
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
        runtime = cls(
            settings=settings,
            components=reg,
            supervisor=TaskSupervisor(),
            compatibility_policy=CompatibilityPolicy.from_settings(settings),
            telemetry=telemetry,
            auth=auth or AuthService(allowed_origins=settings.cors_allowed_origins, console=enrolment_console),
            devices=DeviceService(
                transport=transport,
                storage_enabled=settings.storage_enabled,
                gateway_config=gateway_config,
                gate_limits=gate_limits,
            ),
            sessions=sessions,
            analytics=AnalyticsService(sessions, analytics_consent),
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
            store.transaction, ingestion.call_writer, CredentialAnchor(store.config.directory / ANCHOR_NAME)
        )

    def start_devices(self) -> None:
        """Bind device management and session history to the open encrypted store (unavailable, with no fallback,
        otherwise) and start the gateway when a transport is configured."""
        self.sessions.start(self.telemetry.store, self.telemetry.ingestion)
        self.devices.start(self.telemetry.store, self.telemetry.ingestion, self.compatibility_policy)

    def refresh_components(self) -> None:
        """Re-read the states that change at run time (storage, ingestion, authentication, device management)."""
        self.telemetry.report(self.components)
        if self.devices.transport is not None:
            # Only code-level injection (tests, the synthetic demonstration) supplies a transport; never ``serve``.
            self.components.set(
                "ble_transport",
                ComponentStatus.READY,
                required=False,
                detail=f"{self.devices.transport.kind.value} transport injected (no physical BLE)",
                state=self.devices.transport.kind.value,
            )
        status, detail, state = self.devices.readiness()
        self.components.set("device_management", ComponentStatus(status), required=False, detail=detail, state=state)
        status, detail, state = self.sessions.readiness()
        self.components.set("session_history", ComponentStatus(status), required=False, detail=detail, state=state)
        status, detail, state = self.analytics.readiness()
        self.components.set("session_analytics", ComponentStatus(status), required=False, detail=detail, state=state)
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
