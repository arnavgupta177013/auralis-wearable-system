"""Application runtime: the dependency-injection boundary between the HTTP layer and backend services.

``AppRuntime`` is created by the application factory, stored on ``app.state.runtime`` and handed to route handlers
through ``get_runtime``. Later milestones add their services (gateway, ingestion, repositories, realtime hub) here,
so routes never construct services or reach module globals.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Final

from auralis_ble import __version__ as BLE_CLIENT_VERSION
from auralis_ble import protocol as P
from fastapi import Request

from .ble.compatibility import (
    CAPABILITY_CLASSES,
    GATEWAY_PROTOCOL_MAJOR,
    KNOWN_PROTOCOL_MINORS,
    CompatibilityPolicy,
)
from .lifecycle import ComponentRegistry, ComponentStatus, TaskSupervisor
from .security.keys import KeyProtector
from .services.telemetry import TelemetryServices
from .settings import Settings

#: The reference-client release whose code tables this gateway's policy was written against.
EXPECTED_BLE_CLIENT_VERSION: Final = "1.3.0"

#: Components planned for later milestones: listed, never reported ready.
PLANNED_COMPONENTS: Final = {
    "application_api": "planned: application API and analytics milestone",
    "realtime_events": "planned: application API and analytics milestone",
    "authentication": "planned: application API milestone, before any operation is served (ADR-B11)",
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
    #: Key protector for the store (None: the operating system's, DPAPI). Tests substitute failing protectors.
    key_protector: KeyProtector | None = None
    started_monotonic: float = field(default_factory=time.monotonic)
    shutting_down: bool = False
    #: Set by the application lifespan when its shutdown has run to the end (read by the CLI for the exit status).
    shutdown_completed: bool = False
    unfinished_at_shutdown: list[str] = field(default_factory=list)

    @classmethod
    def create(cls, settings: Settings, *, key_protector: KeyProtector | None = None) -> AppRuntime:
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
        return cls(
            settings=settings,
            components=reg,
            supervisor=TaskSupervisor(),
            compatibility_policy=CompatibilityPolicy.from_settings(settings),
            telemetry=telemetry,
            key_protector=key_protector,
        )

    def refresh_components(self) -> None:
        """Re-read the states that change at run time (storage, ingestion)."""
        self.telemetry.report(self.components)


def get_runtime(request: Request) -> AppRuntime:
    runtime = getattr(request.app.state, "runtime", None)
    if runtime is None:
        raise RuntimeError("application runtime is not initialised")
    if not isinstance(runtime, AppRuntime):
        raise TypeError("application state holds an unexpected runtime object")
    return runtime
