"""Application-level domain models (backend-data-contracts.md, "Application records").

This release produces ``SessionAnalytics`` and ``TrendBucket`` (``analytics/``) and the records of a session's history.
The others fix the shape of the planned application API so the frontend contract can be reviewed and generated now.
Their rules follow the device contract:

* a **recording session** is one boot of one device as observed by the gateway (``device_id``, ``boot_id``):
  device counters and the calibration state restart with every boot, so a boot is the unit inside which device
  records are ordered and comparable. A session spans any number of BLE connections;
* every summary carries its **denominator**: windows observed, valid, withheld and not ready, and the time the
  gateway did not observe at all. A share is always "of valid windows", never of wall-clock time;
* the only stress-related output is the device's own Model D decision. An **alert episode** is a run of windows
  whose smoothed alert was positive; it is a pattern resembling the WESAD laboratory stressor response, not a
  diagnosis and not evidence of panic, anxiety or any clinical condition. No probability is ever derived from the
  uncalibrated logit;
* preferences, consent and exports are personal data of the local user.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import Field, model_validator

from .common import ContractModel, DataOrigin, DeviceId, Freshness, Hex32, SessionId, TimeEstimate, UtcTimestamp
from .device_status import DeviceStatus
from .sessions import CompatibilityReport, ConnectionState, DataGap
from .telemetry import REASON_NAMES, InferenceWindow

EXPORT_ID_PATTERN = r"^exp_[0-9a-z]{20,40}$"
NOTIFICATION_ID_PATTERN = r"^ntf_[0-9a-z]{20,40}$"
DELETION_ID_PATTERN = r"^del_[0-9a-z]{20,40}$"


# ------------------------------------------------------------------------------------------- recording sessions
class WindowCounts(ContractModel):
    """Windows the gateway received in an interval, by inference state. ``observed`` = valid + withheld + not_ready."""

    observed: int = Field(ge=0)
    valid: int = Field(ge=0)
    withheld: int = Field(ge=0)
    not_ready: int = Field(ge=0)

    @model_validator(mode="after")
    def _adds_up(self) -> WindowCounts:
        if self.valid + self.withheld + self.not_ready != self.observed:
            raise ValueError("observed must equal valid + withheld + not_ready")
        return self


class Coverage(ContractModel):
    """How much of an interval the gateway can account for. Nothing is interpolated."""

    windows: WindowCounts
    expected_windows: int | None = Field(
        ge=0,
        description="Windows the device would have produced over the observed device time (step 5 s); null when "
        "the device time span is unknown.",
    )
    missing_windows_reported: int = Field(ge=0, description="Sum of device-reported and sequence-gap counts.")
    unobserved_ms: int | None = Field(ge=0, description="Device-reported time without a session; null if unknown.")
    valid_fraction_of_observed: float | None = Field(
        ge=0, le=1, description="valid / observed; null when nothing was observed. Not a share of wall-clock time."
    )


class RecordingSession(ContractModel):
    """One boot of one device as observed by the gateway."""

    session_id: SessionId
    device_id: DeviceId
    boot_id: Hex32
    boot_generation: int = Field(ge=0, description="With boot_id, the boot this session covers (RecordProvenance).")
    origin: DataOrigin
    firmware_version: str
    protocol_version: str = Field(pattern=r"^1\.\d+$")
    hardware_line: str | None
    model_identity: str = Field(description="model_config/feature_spec/model_digest, e.g. 'D/stepc-1/f52d357a'.")
    first_received_at: UtcTimestamp
    last_received_at: UtcTimestamp
    local_utc_offset_minutes: int | None = Field(
        ge=-840,
        le=840,
        description="UTC offset of the gateway host's local time at the first record, from its operating system; "
        "null when not available. Kept for interpretation (time of day); never used to convert device times, and a "
        "change during the session (daylight saving) is not reflected.",
    )
    connections: int = Field(ge=1)
    open: bool = Field(description="True while records of this boot can still arrive.")
    coverage: Coverage


class AlertEpisode(ContractModel):
    """A run of consecutive valid windows whose smoothed (4-of-5) Model D alert was positive."""

    session_id: SessionId
    first_device_seq: int = Field(ge=0)
    last_device_seq: int = Field(ge=0)
    windows: int = Field(ge=1)
    interval: TimeEstimate
    kind: Literal["smoothed_model_alert"] = "smoothed_model_alert"
    interpretation: Literal["pattern_resembling_laboratory_stressor_response"] = (
        "pattern_resembling_laboratory_stressor_response"
    )
    interrupted_by: Literal["none", "withheld_window", "not_ready", "data_gap", "session_end"] = Field(
        description="What directly follows the last window: none, a negative smoothed alert (the end was observed); "
        "withheld_window or not_ready, a window without a decision; data_gap, a window that was never received; "
        "session_end, nothing yet."
    )


class WithheldReasonCount(ContractModel):
    reason: str = Field(description="A telemetry v1 reason name (reasons of the INFERENCE record).")
    windows: int = Field(ge=1)

    @model_validator(mode="after")
    def _known_reason(self) -> WithheldReasonCount:
        if self.reason not in REASON_NAMES:
            raise ValueError("reason is not a telemetry v1 reason name")
        return self


class SessionAnalytics(ContractModel):
    """Coverage-aware summary of one recording session. Every share names its denominator."""

    session_id: SessionId
    coverage: Coverage
    positive_smoothed_windows: int = Field(ge=0, description="Valid windows with smoothed_alert true.")
    positive_fraction_of_valid: float | None = Field(
        ge=0, le=1, description="positive_smoothed_windows / valid windows; null when no window was valid."
    )
    alert_episodes: list[AlertEpisode]
    withheld_reasons: list[WithheldReasonCount] = Field(description="Why windows were withheld, most frequent first.")
    calibration_outcomes: dict[str, int] = Field(description="Calibration events in the session by outcome.")
    gaps: int = Field(ge=0)
    limitations: list[str] = Field(
        description="Plain-language limitations shown with the summary (model scope, coverage, verification)."
    )


class TrendBucket(ContractModel):
    """One time bucket of a trend. Buckets without valid windows have null shares, never zero."""

    start: UtcTimestamp
    end: UtcTimestamp
    windows: WindowCounts
    positive_smoothed_windows: int = Field(ge=0)
    positive_fraction_of_valid: float | None = Field(ge=0, le=1)


# -------------------------------------------------------------------------------------------- device views
class DeviceHealth(ContractModel):
    """Planned GET /devices/{device_id}/status: everything the device-health screen shows."""

    device_id: DeviceId
    connection_state: ConnectionState
    freshness: Freshness
    last_seen_at: UtcTimestamp | None
    status: DeviceStatus | None = Field(description="Latest admitted DEVICE_STATUS; null before the first.")
    status_received_at: UtcTimestamp | None
    battery_mv_uncalibrated: int | None = Field(
        ge=0,
        description="Uncalibrated ADC estimate in mV; never a percentage. Null when not sensed, not fitted (no "
        "battery divider on the board) or unknown; null is never zero, full or healthy.",
    )
    compatibility: CompatibilityReport | None


class LiveSnapshot(ContractModel):
    """Planned GET /devices/{device_id}/live and the WebSocket snapshot: latest state with its freshness."""

    device_id: DeviceId
    session_id: SessionId | None
    connection_state: ConnectionState
    inference: InferenceWindow | None
    inference_received_at: UtcTimestamp | None
    inference_freshness: Freshness
    status: DeviceStatus | None
    status_freshness: Freshness
    open_gap: DataGap | None = Field(description="The gap in progress, if records are currently not arriving.")


# --------------------------------------------------------------------------------------------- synchronisation
class SyncState(ContractModel):
    """What the frontend needs to show the synchronisation status of a device."""

    device_id: DeviceId
    transport: Literal["streaming", "connecting", "disconnected", "incompatible", "faulted", "not_registered"]
    gateway_persistence: Literal["durable", "degraded", "unavailable"]
    last_admitted_at: UtcTimestamp | None
    last_change_cursor: str | None = Field(pattern=r"^[A-Za-z0-9_-]{16,128}$")
    device_history_recoverable: Literal[False] = Field(
        description="Protocol v1 devices do not buffer records while disconnected: intervals without a session "
        "are permanent gaps."
    )


# ----------------------------------------------------------------------------------- preferences and consent
class NotificationKind(StrEnum):
    CONNECTION = "connection"  # lost, recovered, incompatible device
    CALIBRATION = "calibration"  # calibration required, accepted, rejected
    SIGNAL_QUALITY = "signal_quality"  # withheld windows, signal loss
    DEVICE_HEALTH = "device_health"  # faults, power interlock, battery low (uncalibrated)
    MODEL_ALERT = "model_alert"  # device smoothed alert started (not a medical alert)


class NotificationPreferences(ContractModel):
    """Application notifications only. The wearable's own alert actuator is governed by its firmware and is never
    configured through these preferences."""

    enabled: dict[NotificationKind, bool]
    quiet_hours: tuple[str, str] | None = Field(
        default=None, description="Local times 'HH:MM' (start, end) during which notifications are held."
    )


class DisplayPreferences(ContractModel):
    temperature_unit: Literal["celsius", "fahrenheit"] = Field(
        description="Only for the uncalibrated diagnostic skin temperature, which is labelled as such."
    )
    time_format: Literal["24h", "12h"]
    timezone: str | None = Field(
        max_length=64, description="IANA zone for presentation. Device times are never converted with it."
    )


class Preferences(ContractModel):
    notifications: NotificationPreferences
    display: DisplayPreferences
    revision: int = Field(ge=0, description="Incremented on every change; sent as ETag for conflict detection.")


class ConsentPurpose(StrEnum):
    LOCAL_STORAGE = "local_storage"  # store admitted device records on this gateway
    ANALYTICS = "analytics"  # derive session summaries and trends
    EXPORT = "export"  # allow exports of personal data


class ConsentRecord(ContractModel):
    purpose: ConsentPurpose
    status: Literal["granted", "withdrawn", "not_asked"]
    policy_version: str = Field(
        max_length=32, description="Version in force of the notice for this purpose: shown to the user, and granted."
    )
    changed_at: UtcTimestamp | None


class RetentionSettings(ContractModel):
    records_days: int | None = Field(
        ge=1, le=3650, strict=True, description="Delete device records older than this; null keeps."
    )
    logs_days: int = Field(ge=1, le=90, strict=True, description="Operational log retention.")


class PrivacySummary(ContractModel):
    """What the gateway holds about the local user (data-access view)."""

    devices: int = Field(ge=0)
    sessions: int = Field(ge=0)
    records: int = Field(ge=0)
    oldest_record_at: UtcTimestamp | None
    storage_bytes: int = Field(ge=0)
    retention: RetentionSettings
    encryption_at_rest: Literal["none", "os_volume_encryption_reported", "application_encrypted"]
    consents: list[ConsentRecord]


# ------------------------------------------------------------------------------------- exports and deletion
class ExportJob(ContractModel):
    export_id: str = Field(pattern=EXPORT_ID_PATTERN)
    status: Literal["queued", "running", "ready", "failed", "expired"]
    format: Literal["jsonl", "csv"]
    scope_device_id: DeviceId | None
    scope_from: UtcTimestamp | None
    scope_to: UtcTimestamp | None
    include_synthetic: bool = Field(description="Synthetic and simulated records are exported only on request.")
    records: int | None = Field(ge=0)
    sha256: str | None = Field(pattern=r"^[0-9a-f]{64}$", description="Digest of the export file when ready.")
    created_at: UtcTimestamp
    expires_at: UtcTimestamp | None


class DeletionRequest(ContractModel):
    deletion_id: str = Field(pattern=DELETION_ID_PATTERN)
    scope: Literal["device", "session", "all_personal_data"]
    target_id: str | None
    status: Literal["accepted", "running", "completed", "failed"]
    requested_at: UtcTimestamp
    completed_at: UtcTimestamp | None
    note: Literal["deleted_from_gateway_storage_and_derived_data; backups age out per retention"] = (
        "deleted_from_gateway_storage_and_derived_data; backups age out per retention"
    )


# ------------------------------------------------------------------------------------------------ notifications
class AppNotification(ContractModel):
    notification_id: str = Field(pattern=NOTIFICATION_ID_PATTERN)
    kind: NotificationKind
    code: str = Field(pattern=r"^[a-z_.]+$", description="Stable machine-readable cause, e.g. 'connection.lost'.")
    device_id: DeviceId | None
    session_id: SessionId | None
    created_at: UtcTimestamp
    acknowledged_at: UtcTimestamp | None
    severity: Literal["info", "attention"] = Field(description="Never 'emergency': AURALIS is not a medical device.")
