"""The supported-feature matrix served by ``list_feature_availability``: what this deployment can do now.

Each entry is computed from the running configuration, never from the existence of a schema, a planned endpoint,
another hardware revision or a frontend screen:

* an operation that is not served is ``requires_backend``;
* a served operation whose dependency is off or unavailable (storage disabled, the encrypted store not open, no BLE
  transport, no consent of the user) is not ``available``: ``requires_backend``, or ``requires_physical_verification``
  for physical BLE, which this release refuses in code;
* a capability the current hardware (the as-built P4 perfboard, BLE protocol 1.3, hardware code 5) lacks or holds
  inhibited is never ``available``, whatever the backend implements.

Details are plain text for the frontend. They name no path, credential, key or host-specific value.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

FeatureStatus = Literal[
    "available", "requires_backend", "requires_firmware", "requires_physical_verification", "roadmap"
]


@dataclass(frozen=True)
class DeploymentFacts:
    storage_enabled: bool
    store_open: bool
    #: "none": no transport (the default deployment: physical BLE is not authorised); "simulated": a synthetic
    #: transport injected by the test or demonstration harness.
    #: "usb_serial_bench": the USB serial bench transport (explicit bench setting, diagnostic bench firmware only).
    transport: Literal["none", "simulated", "usb_serial_bench"]
    #: Whether the local user consents to local storage, and to analytics. A consent that cannot be established is none.
    storage_consent: bool = False
    analytics_consent: bool = False


@dataclass(frozen=True)
class Feature:
    feature: str
    status: FeatureStatus
    detail: str


NOT_SERVED: Final = "The backend does not serve this yet (planned operation)."
NO_TRANSPORT: Final = (
    "Physical BLE discovery, pairing and connection are not authorised in this release; no transport is configured."
)
SIMULATED_TRANSPORT: Final = "Runs over a synthetic transport: every record is labelled simulated, never device data."
BENCH_TRANSPORT: Final = (
    "BENCH ONLY: the wearable's USB bench link with the diagnostic bench firmware and test fixtures, never a person. "
    "Physical BLE stays refused."
)

#: Session history, served whenever the encrypted store is open.
_HISTORY: Final = (
    ("sessions.history", "Served: recording sessions and the inference, status and event records stored for them."),
    ("sessions.gaps", "Served: what the gateway did not observe, as recorded; never filled or interpolated."),
    ("sessions.annotations", "Served: user notes on a session; they cannot be changed or deleted singly."),
)

#: Session analytics, served whenever the encrypted store is open and the local user has consented to them.
_ANALYTICS: Final = (
    ("analytics.session_summary", "Served: coverage-aware session summaries; model outputs, never a diagnosis."),
    ("analytics.trends", "Served: coverage-aware hourly and daily trends of a device, one data origin at a time."),
)
NO_CONSENT: Final = "Served, but refused with consent_required until the user consents to analytics (grant_consent)."
NO_STORAGE_CONSENT: Final = (
    "Served, but refused with consent_required until the user consents to local storage (grant_consent)."
)

#: Consent, the privacy summary and retention, served whenever the encrypted store is open.
_PRIVACY: Final = (
    ("privacy.summary", "Served: what the gateway holds, its encryption at rest, and the retention settings."),
    ("privacy.consent", "Served: the user's consent to local storage, analytics and export, each on its own."),
)

#: Operations not yet served, by feature (application-api-contract.md section 4).
_PLANNED: Final = (
    ("sync.changes", "Incremental change feed (planned: get_sync_changes; the internal feed exists)."),
    ("sync.status", "Synchronisation status of a device (planned: get_sync_status)."),
    ("realtime.stream", "WebSocket stream (planned; tickets are served, the stream is not)."),
    ("preferences", "Display and notification preferences (planned)."),
    ("notifications", "Application notifications (planned)."),
    ("privacy.export", "Exports of personal data (planned)."),
    ("privacy.deletion", "Deletion requests (planned)."),
    ("simulator", "Simulator profile (planned)."),
)

#: What the current hardware does not provide, whatever the backend implements (perfboard-p4-as-built-hardware-
#: reconciliation.md; ble-session-compatibility.md).
_HARDWARE: Final[tuple[tuple[str, FeatureStatus, str], ...]] = (
    (
        "device.battery_voltage",
        "roadmap",
        "Not available on the as-built P4 perfboard: it has no battery divider (battery_state not_fitted). Never "
        "shown as a percentage, zero or full.",
    ),
    (
        "device.monitoring",
        "requires_physical_verification",
        "On the as-built P4 perfboard monitoring, normal-build excitation and the motor are held by the "
        "battery_not_fitted interlock; nothing has been flashed or measured on hardware.",
    ),
    (
        "device.haptic_alert",
        "requires_physical_verification",
        "Motor operation is not confirmed on the P4 perfboard; the backend never controls the actuator.",
    ),
    ("device.finger_eda", "roadmap", "Finger EDA is refused by the gateway policy and not fitted on P4."),
    ("device.raw_ppg_stream", "requires_firmware", "Raw signals are not transmitted (no record contract)."),
    ("device.hrv", "requires_firmware", "Heart-rate variability is not computed or transmitted."),
    ("device.oxygen_saturation", "requires_firmware", "Blood oxygen saturation is not computed or transmitted."),
    (
        "device.history_recovery",
        "requires_firmware",
        "Protocol v1 devices keep no history while disconnected: intervals without a session are permanent gaps.",
    ),
)


def feature_matrix(facts: DeploymentFacts) -> list[Feature]:
    registry: tuple[FeatureStatus, str]
    if not facts.storage_enabled:
        registry = ("requires_backend", "Needs the encrypted gateway store, which is not enabled in this deployment.")
    elif not facts.store_open:
        registry = ("requires_backend", "The encrypted gateway store is not available; see /health/ready.")
    else:
        registry = ("available", "Served; registered devices are kept in the encrypted gateway store.")

    transport: tuple[FeatureStatus, str] = (
        ("available", SIMULATED_TRANSPORT)
        if facts.transport == "simulated"
        else ("available", BENCH_TRANSPORT)
        if facts.transport == "usb_serial_bench"
        else ("requires_physical_verification", NO_TRANSPORT)
    )
    connection = transport if registry[0] == "available" else registry
    recording = connection
    if connection[0] == "available" and not facts.storage_consent:
        recording = ("requires_backend", NO_STORAGE_CONSENT)

    out = [
        Feature("devices.discovery", *transport),
        Feature("devices.registration", *(connection if transport[0] != "available" else registry)),
        Feature("devices.management", *registry),
        Feature("devices.revocation", *registry),
        Feature("devices.connection", *recording),
        Feature("devices.health", *registry),
        Feature("devices.capabilities", *registry),
        Feature("devices.compatibility", *registry),
        Feature(
            "live.snapshot",
            registry[0],
            registry[1]
            if registry[0] != "available"
            else "Served (polling). Values are model outputs of a research prototype, not a diagnosis.",
        ),
    ]
    out += [
        Feature(name, registry[0], registry[1] if registry[0] != "available" else detail) for name, detail in _HISTORY
    ]
    analytics = registry if registry[0] != "available" or facts.analytics_consent else ("requires_backend", NO_CONSENT)
    out += [
        Feature(name, analytics[0], analytics[1] if analytics[0] != "available" else detail)
        for name, detail in _ANALYTICS
    ]
    out += [
        Feature(name, registry[0], registry[1] if registry[0] != "available" else detail) for name, detail in _PRIVACY
    ]
    out += [Feature(name, "requires_backend", detail) for name, detail in _PLANNED]
    out += [Feature(name, status, detail) for name, status, detail in _HARDWARE]
    return out
