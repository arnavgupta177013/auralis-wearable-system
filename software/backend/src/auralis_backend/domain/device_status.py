"""Canonical device-status record (device_status v1 semantics; device-status-v1.schema.json).

What the firmware's reliability layer, alert manager, watchdog, sensors and hardware profile report about the
device. Nothing here is a physical measurement except ``hardware.power.battery_mv`` (an uncalibrated ADC estimate)
and the BLE-only diagnostic measurements (``DiagnosticMeasurements``: uncalibrated NTC skin temperature and supply
voltage, never model inputs and never clinical values). Contract rules that JSON Schema cannot express are checked
exactly as ``telemetry_contract.check_status_rules`` / ``check_hardware_rules`` check them.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import Field, model_validator

from .common import U32, ContractModel, OptionalFinite


class ReliabilityState(StrEnum):
    STARTUP = "startup"
    CALIBRATION_REQUIRED = "calibration_required"
    CALIBRATING = "calibrating"
    CALIBRATION_REJECTED = "calibration_rejected"
    WARMUP = "warmup"
    MONITORING_READY = "monitoring_ready"
    DEGRADED_SIGNAL = "degraded_signal"
    SENSOR_FAULT = "sensor_fault"
    RECOVERY = "recovery"
    LATCHED_FAULT = "latched_fault"


FAULT_NAMES: tuple[str, ...] = (
    "ppg_sensor",
    "eda_sensor",
    "ppg_needs_attention",
    "eda_needs_attention",
    "repeated_reset_latched",
    "signal_loss",
    "progress_stall",
    "power_interlock",
    "eda_excitation_fault",
)
INHIBIT_NAMES: tuple[str, ...] = (
    "no_actuator",
    "diagnostic_build",
    "not_ready",
    "invalid_window",
    "signal_loss",
    "not_calibrated",
    "latched_fault",
    "no_active_alert",
    "pulse_gap",
    "power_interlock",
)
INTERLOCK_NAMES: tuple[str, ...] = (
    "not_sensed",
    "usb_present",
    "usb_unknown",
    "usb_settling",
    "battery_unknown",
    "battery_low",
    "battery_not_fitted",
)
#: Boards without a battery-voltage divider: they report battery_state "not_fitted" (capability absent). Mirrors
#: firmware/esp32/tools/telemetry_contract.py BOARDS_WITHOUT_BATTERY_SENSE.
BOARDS_WITHOUT_BATTERY_SENSE: tuple[str, ...] = ("xiao_esp32c3_p4_as_built",)
#: Alert inhibit bits 0-6 and 9 are permission conditions (alert_manager.h; AM_PERMISSION_MASK).
ALERT_PERMISSION_MASK = 0x27F


def _bits(raw: int, names: tuple[str, ...]) -> list[str]:
    return [names[b] for b in range(len(names)) if raw >> b & 1]


class Reliability(ContractModel):
    state: ReliabilityState
    state_ms: U32 = Field(description="Time in the current state, ms.")
    inference_eligible: bool = Field(description="True exactly in monitoring_ready.")
    faults: list[str]
    faults_raw: int = Field(ge=0, le=0xFFFF)
    transitions: U32
    illegal_transitions: U32


class Calibration(ContractModel):
    valid: bool
    progress_permille: int | None = Field(ge=0, le=1000, description="Null when no calibration is running.")
    warmup_permille: int = Field(ge=0, le=1000)
    last_outcome: Literal["none", "accepted", "rejected", "interrupted"]
    last_rejection_flags_raw: U32
    last_invalidation: Literal["none", "manual_request", "prolonged_eda_loss", "pipeline_restart", "latch_cleared"]
    accepted: U32
    rejected: U32
    interrupted: U32
    invalidations: U32
    recal_requests: U32


SensorStatus = Literal["ok", "fault", "recovering", "not_present", "needs_attention"]


class Sensor(ContractModel):
    status: SensorStatus
    attempts: U32
    recoveries: U32
    faults: U32
    comm_errors: U32


class Imu(ContractModel):
    status: Literal["present_unvalidated", "not_present"]
    read_errors: U32


class Sensors(ContractModel):
    ppg: Sensor
    eda: Sensor
    imu: Imu


class AlertManager(ContractModel):
    state: Literal["idle", "active", "inhibited", "dismissed", "cooldown"]
    inhibit: list[str]
    inhibit_raw: int = Field(ge=0, le=0xFFFF)
    actuator_permitted: bool
    policy_output: bool
    actuator_commanded: bool = Field(description="The device's actuator command (not a measured vibration).")
    cooldown_remaining_ms: U32 | None = Field(description="Present exactly in cooldown.")
    fresh_valid_windows: int = Field(ge=0, le=255)
    started: U32
    ended: U32
    dismissals: U32
    rate_limited: U32
    budget_exhausted: U32
    fault_inhibitions: U32
    activations: U32
    max_on_trips: U32


class Watchdog(ContractModel):
    subscribed: bool
    timeout_s: int | None = Field(ge=1)
    stale_limit_ms: U32
    feeds: U32
    withheld: U32
    stall_events: U32
    max_gap_ppg_ms: U32
    max_gap_eda_ms: U32


ResetReason = Literal[
    "power_on",
    "external_pin",
    "software",
    "panic",
    "interrupt_wdt",
    "task_wdt",
    "other_wdt",
    "deep_sleep",
    "brownout",
    "sdio",
    "usb",
    "jtag",
    "efuse",
    "power_glitch",
    "cpu_lockup",
    "unknown",
    "not_applicable",
]


class Reset(ContractModel):
    reason: ResetReason
    reset_class: Literal["power_on", "abnormal", "other"] = Field(alias="class")
    consecutive_abnormal: U32
    latched: bool

    model_config = ContractModel.model_config | {
        "validate_by_name": True,
        "validate_by_alias": True,
        "serialize_by_alias": True,
    }


class HardwarePermissions(ContractModel):
    eda_excitation: bool
    finger_eda: bool
    power_sense: bool
    status_led: bool
    motor: bool
    bench_only: bool = Field(description="Resistor-fixture bench configuration; never connect a person.")


class EdaFrontEnd(ContractModel):
    topology: Literal["fixed_divider", "switched"]
    excitation: Literal["not_present", "idle", "wrist", "finger"]
    excitation_fault: Literal["none", "gpio_error", "readback_mismatch", "not_permitted"]
    selects: U32
    discarded_conversions: U32
    wrist_last_valid: bool
    finger: Literal["not_present", "not_permitted", "disabled_acquisition_budget"]


class Power(ContractModel):
    sensed: bool
    usb: Literal["not_sensed", "unknown", "absent", "present"]
    battery_mv: int | None = Field(
        ge=0,
        le=0xFFFE,
        description="Uncalibrated divider estimate (mV); not a battery percentage. Null when not sensed, not fitted or "
        "unknown (never a substitute value).",
    )
    battery_state: Literal["not_sensed", "unknown", "ok", "low", "recovering", "not_fitted"] = Field(
        description="not_fitted: the board has no battery divider (capability absent, never a reading); not_sensed: no "
        "power sensing configured; unknown: divider fitted, no valid fresh reading; ok / low / recovering: measured, "
        "uncalibrated."
    )
    interlock_active: bool = Field(description="Monitoring held: battery-only operation not confirmed.")
    interlock: list[str]
    interlock_raw: int = Field(ge=0, le=0xFFFF)
    interlock_epoch: U32


class Actuator(ContractModel):
    backend: Literal["none", "gpio", "pwm"]
    configured: bool
    fault: Literal["none", "timer_create", "timer_start", "timer_stop", "output_init"]
    cap_trips: U32
    stale_callbacks: U32
    output_basis: Literal["commanded_not_measured"]


class EventButton(ContractModel):
    events: int | None = Field(ge=0, description="Generic press/release markers; no command semantics.")
    stuck: bool


class Hardware(ContractModel):
    board: Literal[
        "esp32_devkit",
        "xiao_esp32c3",
        "xiao_esp32c3_revc",
        "xiao_esp32c3_p1",
        "xiao_esp32c3_p4",
        "xiao_esp32c3_p4_as_built",
    ]
    hw_revision: Literal["breadboard_v0.3", "generic", "rev_c", "perfboard_p1", "perfboard_p4", "perfboard_p4_as_built"]
    pin_profile: str = Field(max_length=40)
    pins_confirmed: bool = Field(description="Set at build time by configuration; not a physical verification.")
    physical_verification: Literal["not_verified_by_firmware"]
    permissions: HardwarePermissions
    eda: EdaFrontEnd
    power: Power
    actuator: Actuator
    status_led: Literal[
        "not_configured", "off", "power_inhibit", "fault", "startup", "calibration", "ready", "degraded"
    ]
    event_button: EventButton


class DiagnosticMeasurements(ContractModel):
    """BLE-only diagnostics (not part of the serial ds record). Never model inputs, never clinical values."""

    skin_temp_c: OptionalFinite = Field(
        description="Uncalibrated NTC estimate (assumed beta), degC; null when unavailable. Not a clinical temperature."
    )
    skin_temp_status: Literal["unavailable", "uncalibrated_beta"]
    supply_v: OptionalFinite = Field(description="Supply voltage estimate, V; null when unavailable.")


class DeviceStatus(ContractModel):
    """Device-reported status (device_status v1; ``hardware`` is optional and absent in earlier records)."""

    build: Literal["normal", "diagnostic", "host"]
    window_index: U32 | None
    reliability: Reliability
    calibration: Calibration
    sensors: Sensors
    motion_quality: Literal["unvalidated", "unavailable"] = Field(description="Motion never gates alerts.")
    alert: AlertManager
    watchdog: Watchdog
    reset: Reset
    hardware: Hardware | None = None
    diagnostic_measurements: DiagnosticMeasurements | None = None

    @model_validator(mode="after")
    def _contract_rules(self) -> DeviceStatus:
        errors = status_rule_violations(self)
        if errors:
            raise ValueError("; ".join(errors))
        return self


def status_rule_violations(r: DeviceStatus) -> list[str]:
    """The device_status v1 rules (telemetry_contract.check_status_rules and check_hardware_rules)."""
    err: list[str] = []
    rel, cal, al, rs = r.reliability, r.calibration, r.alert, r.reset
    for raw, names, got, what in (
        (rel.faults_raw, FAULT_NAMES, rel.faults, "faults"),
        (al.inhibit_raw, INHIBIT_NAMES, al.inhibit, "inhibit"),
    ):
        if raw >> len(names):
            err.append(f"{what}_raw has unknown bits")
        if _bits(raw, names) != got:
            err.append(f"{what} do not equal the bits of {what}_raw")
    ready = rel.state is ReliabilityState.MONITORING_READY
    if rel.inference_eligible != ready:
        err.append("inference_eligible must be true exactly in monitoring_ready")
    if ready and (not cal.valid or rel.faults_raw):
        err.append("monitoring_ready without a valid calibration or with a fault")
    if cal.progress_permille is not None and cal.valid:
        err.append("calibration progress present with a valid calibration")
    permitted = not (al.inhibit_raw & ALERT_PERMISSION_MASK)
    if al.actuator_permitted != permitted:
        err.append("actuator_permitted inconsistent with the permission bits of inhibit_raw")
    if al.actuator_commanded and not (permitted and al.policy_output and al.state == "active"):
        err.append("actuator commanded without permission, policy request and an active alert")
    if al.actuator_commanded and not ready:
        err.append("actuator commanded outside monitoring_ready")
    if r.build == "diagnostic" and "diagnostic_build" not in al.inhibit:
        err.append("diagnostic build without the diagnostic_build inhibit")
    if (al.cooldown_remaining_ms is not None) != (al.state == "cooldown"):
        err.append("cooldown_remaining_ms must be present exactly in cooldown")
    if (rel.state is ReliabilityState.LATCHED_FAULT) != rs.latched:
        err.append("reset.latched must hold exactly in latched_fault")
    if rs.latched != ("repeated_reset_latched" in rel.faults):
        err.append("reset.latched inconsistent with the repeated_reset_latched fault")
    if (r.motion_quality == "unavailable") != (r.sensors.imu.status == "not_present"):
        err.append("motion_quality inconsistent with the IMU status")
    if r.watchdog.subscribed and r.watchdog.timeout_s is None:
        err.append("watchdog subscribed without a timeout")
    if ("power_interlock" in rel.faults) != ("power_interlock" in al.inhibit):
        err.append("power_interlock fault and alert inhibit disagree")
    if r.hardware is not None:
        err += _hardware_rule_violations(r, r.hardware)
    return err


def _battery_capability_violations(hw: Hardware) -> list[str]:
    """Battery semantics: absent capability (not_fitted), no sensing (not_sensed), temporary failure (unknown) and a
    measured value are distinct; a missing measurement is never a voltage, never "ok" and never releases the interlock
    outside the bench configuration."""
    err: list[str] = []
    pw, perm, state, reasons = hw.power, hw.permissions, hw.power.battery_state, set(hw.power.interlock)
    if (pw.battery_mv is None) != (state in ("unknown", "not_sensed", "not_fitted")):
        err.append("battery_mv must be null exactly when the battery state is unknown, not sensed or not fitted")
    if pw.sensed != (pw.usb != "not_sensed"):
        err.append("power.sensed inconsistent with usb")
    if state != "not_fitted" and pw.sensed != (state != "not_sensed"):
        err.append("power.sensed inconsistent with battery_state")
    if (state == "not_fitted") != (hw.board in BOARDS_WITHOUT_BATTERY_SENSE):
        err.append("battery_state not_fitted must be reported exactly by the boards without a battery divider")
    if ("battery_not_fitted" in reasons) != (state == "not_fitted"):
        err.append("battery_not_fitted interlock reason inconsistent with battery_state")
    if state == "not_fitted" and reasons & {"battery_unknown", "battery_low"}:
        err.append("a board without a battery divider reported a battery reading failure or a measured low voltage")
    if state == "not_fitted" and not perm.bench_only and not pw.interlock_active:
        err.append("power interlock released without a battery measurement outside the bench configuration")
    return err


def _hardware_rule_violations(r: DeviceStatus, hw: Hardware) -> list[str]:
    err: list[str] = []
    rel, al = r.reliability, r.alert
    pw, eda, perm, act = hw.power, hw.eda, hw.permissions, hw.actuator
    if pw.interlock_raw >> len(INTERLOCK_NAMES):
        err.append("interlock_raw has unknown bits")
    if _bits(pw.interlock_raw, INTERLOCK_NAMES) != pw.interlock:
        err.append("interlock does not equal the bits of interlock_raw")
    if pw.interlock_active != ("power_interlock" in rel.faults):
        err.append("interlock_active inconsistent with the power_interlock fault")
    if pw.interlock_active:
        if eda.excitation not in ("idle", "not_present"):
            err.append("EDA excited while the power interlock is active")
        if al.actuator_commanded:
            err.append("actuator commanded while the power interlock is active")
        if rel.state is ReliabilityState.MONITORING_READY:
            err.append("monitoring_ready while the power interlock is active")
        if "power_interlock" not in al.inhibit:
            err.append("power interlock active without the power_interlock alert inhibit")
    err += _battery_capability_violations(hw)
    if perm.bench_only and r.build != "diagnostic":
        err.append("bench_only configuration in a build that is not diagnostic")
    if perm.eda_excitation and not (perm.power_sense or perm.bench_only):
        err.append("EDA excitation permitted without power sensing outside the bench configuration")
    if perm.finger_eda and not perm.eda_excitation:
        err.append("finger EDA permitted without EDA excitation")
    if (eda.topology == "fixed_divider") != (eda.excitation == "not_present"):
        err.append("EDA topology and excitation state disagree")
    if eda.excitation in ("wrist", "finger") and not perm.eda_excitation:
        err.append("EDA excited without the eda_excitation permission")
    if eda.excitation == "finger" and not perm.finger_eda:
        err.append("finger EDA excited without the finger_eda permission")
    if eda.excitation_fault != "none" and (
        eda.excitation not in ("idle", "not_present") or "eda_excitation_fault" not in rel.faults
    ):
        err.append("excitation fault without idle excitation and the eda_excitation_fault fault")
    if eda.topology == "fixed_divider" and eda.finger != "not_present":
        err.append("finger channel reported on the fixed-divider board")
    if act.configured and act.backend == "none":
        err.append("actuator configured without a backend")
    if al.actuator_commanded and not act.configured:
        err.append("actuator commanded but not configured")
    if perm.motor and act.backend != "pwm":
        err.append("motor permission without the PWM backend")
    if hw.status_led != "not_configured" and not perm.status_led:
        err.append("status LED pattern reported without the status_led permission")
    return err
