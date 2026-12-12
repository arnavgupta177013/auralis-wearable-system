"""Device events (EVENT records): state transitions observed by the firmware, and the physical button marker.

Each event is numbered by the device (``event_seq``, since boot) and timed on the device clock. The button event is a
generic, timestamped marker pressed by the wearer; it carries no command semantics and does not label stress.
User annotations entered in the application are a separate, application-level record (``UserAnnotation``).
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from .common import U32, ContractModel, UtcTimestamp

RelState = Literal[
    "startup",
    "calibration_required",
    "calibrating",
    "calibration_rejected",
    "warmup",
    "monitoring_ready",
    "degraded_signal",
    "sensor_fault",
    "recovery",
    "latched_fault",
]
AmState = Literal["idle", "active", "inhibited", "dismissed", "cooldown"]


class ReliabilityStateChanged(ContractModel):
    kind: Literal["reliability_state"]
    from_state: RelState
    to_state: RelState


class AlertStateChanged(ContractModel):
    kind: Literal["alert_state"]
    from_state: AmState
    to_state: AmState


class FaultsChanged(ContractModel):
    kind: Literal["faults"]
    raised: list[str]
    cleared: list[str]
    faults: list[str] = Field(description="Active faults after the change.")


class CalibrationFinished(ContractModel):
    kind: Literal["calibration"]
    outcome: Literal["none", "accepted", "rejected", "interrupted"]
    flags: list[str]


class CalibrationInvalidated(ContractModel):
    kind: Literal["calibration_invalidated"]
    reason: Literal["none", "manual_request", "prolonged_eda_loss", "pipeline_restart", "latch_cleared"]


class PowerInterlockChanged(ContractModel):
    kind: Literal["power_interlock"]
    active: bool
    reasons: list[str]


class ButtonMarker(ContractModel):
    kind: Literal["button"]
    press: bool = Field(description="True for a press, false for a release.")
    button_seq: U32
    semantics: Literal["generic_marker_no_command"] = "generic_marker_no_command"


class ActuatorFaultRaised(ContractModel):
    kind: Literal["actuator_fault"]
    fault: Literal["none", "timer_create", "timer_start", "timer_stop", "output_init"]


EventPayload = Annotated[
    ReliabilityStateChanged
    | AlertStateChanged
    | FaultsChanged
    | CalibrationFinished
    | CalibrationInvalidated
    | PowerInterlockChanged
    | ButtonMarker
    | ActuatorFaultRaised,
    Field(discriminator="kind"),
]


class DeviceEvent(ContractModel):
    event_seq: U32 = Field(description="Event counter since boot (identity within a boot).")
    event_device_ms: U32 = Field(description="Device monotonic time of the transition, ms since boot.")
    payload: EventPayload


class UserAnnotation(ContractModel):
    """Planned application-level annotation entered by the user (application-api-contract.md). Not a label used
    by the device or the model; never a diagnosis."""

    annotation_id: str = Field(pattern=r"^ann_[0-9a-z]{20,40}$")
    session_id: str | None = Field(default=None, pattern=r"^ses_[0-9a-z]{20,40}$")
    created_at: UtcTimestamp
    occurred_at: UtcTimestamp | None = Field(
        description="When the annotated moment happened, as the user states it; null if not stated."
    )
    category: Literal["note", "activity", "context"]
    text: str = Field(max_length=500)
