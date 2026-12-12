"""Canonical inference-window record: one per 30 s window of the frozen Model D pipeline, every 5 s.

Semantics are those of telemetry contract v1 (documentation/system-architecture/telemetry/telemetry-contract-v1.md)
and are enforced here exactly as ``firmware/esp32/tools/telemetry_contract.py`` enforces them
(tests/test_domain_contract_agreement.py checks the two agree):

* ``score.logit`` and ``decision`` are null unless ``inference.state`` is ``valid``; a withheld or not-ready window
  is never a non-stress window;
* the logit is an **uncalibrated** logistic-regression logit compared with the frozen operating point; it is not a
  probability, a stress level or a clinical score;
* ``reasons`` explain every window that is not valid and are exactly the bits of ``reasons_raw``;
* features are the device's own values; the gateway applies no plausibility thresholds (gating belongs to the
  frozen embedded pipeline) and only refuses non-finite numbers.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import Field, model_validator

from .. import model_d
from .common import U32, ContractModel, OptionalFinite


class Phase(StrEnum):
    WAIT_SIGNAL = "wait_signal"
    WARMUP = "warmup"
    CALIBRATING = "calibrating"
    RUNNING = "running"


class CalibrationState(StrEnum):
    NONE = "none"
    IN_PROGRESS = "in_progress"
    VALID = "valid"
    REJECTED = "rejected"


class InferenceState(StrEnum):
    NOT_READY = "not_ready"
    WITHHELD = "withheld"
    VALID = "valid"


class WindowAlertState(StrEnum):
    NONE = "none"
    ACTIVE = "active"
    SUSPENDED_SIGNAL_LOSS = "suspended_signal_loss"


#: Bit order of ``reasons_raw`` (AURALIS_REASON_NAMES, inference_status.h).
REASON_NAMES: tuple[str, ...] = (
    "not_calibrated",
    "calibrating",
    "ppg_insufficient_data",
    "ppg_contact",
    "ppg_saturated",
    "ppg_discontinuity",
    "ppg_stale",
    "ppg_flat_railed",
    "ppg_low_quality",
    "hr_missing",
    "eda_insufficient_data",
    "eda_invalid_sample",
    "eda_flat",
    "eda_low",
    "nonfinite_feature",
    "ppg_rate_implausible",
    "ppg_clock_unlocked",
    "ppg_no_pulse_evidence",
)
#: Bit positions of ``calibration.flags_raw`` (telemetry v1 schema; bits 6-15 unused).
CAL_FLAG_BITS: dict[int, str] = {
    0: "sigma_invalid",
    1: "eda_flat",
    2: "eda_low",
    3: "ppg_poor",
    4: "motion",
    5: "sigma_out_of_range",
    16: "warn_sigma_outside_wesad",
    17: "warn_motion_unchecked",
}


def bit_names(raw: int, names: tuple[str, ...]) -> list[str]:
    return [names[b] for b in range(len(names)) if raw >> b & 1]


class CalibrationSummary(ContractModel):
    state: CalibrationState
    flags: list[str] = Field(description="Names of the flags_raw bits (rejection reasons and warnings).")
    flags_raw: int = Field(ge=0, le=0xFFFFFFFF)


class InferenceValidity(ContractModel):
    state: InferenceState
    reasons: list[str] = Field(description="Why the window was not valid; empty exactly when valid.")
    reasons_raw: int = Field(ge=0, le=0xFFFFFFFF)


class Score(ContractModel):
    logit: OptionalFinite = Field(description="Uncalibrated logit z; null unless the window is valid.")
    threshold: float = Field(description="Frozen operating point OP1 on the logit scale (float32 as sent).")
    kind: Literal["uncalibrated_logit"] = Field(description="Not a probability and not a clinical score.")


class Features(ContractModel):
    """The three Model D inputs as computed by the device; null when not computable."""

    hr_mean_bpm: OptionalFinite = Field(
        description="Mean heart rate over the window, beats per minute, "
        "estimated by the device from fingertip/wrist PPG."
    )
    eda_slope_rel: OptionalFinite = Field(
        description="Least-squares slope (per s) of low-passed EDA over the "
        "window divided by the calibration sigma; dimensionless."
    )
    scr_count_rel: OptionalFinite = Field(
        description="Number of phasic EDA peaks with prominence >= the calibration sigma in the window."
    )


class Decision(ContractModel):
    window_alert: bool | None = Field(description="Window decision (logit >= threshold); null unless valid.")
    smoothed_alert: bool | None = Field(description="4-of-5 smoothed decision; null unless valid.")


class WindowAlert(ContractModel):
    state: WindowAlertState
    actuator_requested: bool = Field(
        description="The frozen policy's request before the reliability layer; not "
        "the device's actuator command (device_status.alert)."
    )


class SignalQuality(ContractModel):
    ppg_quality: OptionalFinite = Field(description="Training PPG quality statistic of the window (device).")
    ppg_beats: int | None = Field(ge=0, description="Detected beats in the window; null when unknown.")
    ppg_rate_hz: OptionalFinite = Field(description="Measured PPG sample rate; null when unknown.")
    eda_mean_us: OptionalFinite = Field(description="Mean raw EDA conductance in the window, microsiemens.")
    eda_range_us: OptionalFinite = Field(description="Range of raw EDA conductance, microsiemens.")
    motion_sd_g: OptionalFinite = Field(
        description="SD of |acceleration| in g; diagnostic only, never gates; null without an IMU."
    )


class WindowHealth(ContractModel):
    windows_total: U32
    windows_valid: U32
    windows_withheld: U32
    windows_not_ready: U32
    alerts_raised: U32
    ppg_invalid_samples: U32
    eda_invalid_samples: U32
    bvp_filter_resets: U32
    eda_filter_resets: U32
    cal_attempts: U32
    cal_rejections: U32
    cal_interruptions: U32


class InferenceWindow(ContractModel):
    """Device-reported content of one window (telemetry v1 semantics; device fields only)."""

    device_seq: U32 = Field(description="tm_seq: inference record counter since boot (identity within a boot).")
    window_index: U32 = Field(description="Window counter since power-on.")
    window_end_device_ms: U32 = Field(
        description="Window end on the device's monotonic clock (ms since boot, wraps after 49.7 days)."
    )
    phase: Phase
    calibration: CalibrationSummary
    inference: InferenceValidity
    score: Score
    features: Features
    decision: Decision
    alert: WindowAlert
    signal: SignalQuality
    health: WindowHealth

    @model_validator(mode="after")
    def _contract_rules(self) -> InferenceWindow:
        errors = inference_rule_violations(self)
        if errors:
            raise ValueError("; ".join(errors))
        return self


def inference_rule_violations(w: InferenceWindow) -> list[str]:
    """Telemetry v1 rules (the same checks as telemetry_contract.check_rules) plus the frozen operating point."""
    err: list[str] = []
    valid = w.inference.state is InferenceState.VALID
    if not valid:
        if w.score.logit is not None:
            err.append("score.logit present on a window that is not valid")
        if w.decision.window_alert is not None or w.decision.smoothed_alert is not None:
            err.append("decision present on a window that is not valid")
        if w.alert.actuator_requested:
            err.append("actuator requested on a window that is not valid")
        if w.alert.state is WindowAlertState.ACTIVE:
            err.append("alert state active on a window that is not valid")
        if not w.inference.reasons:
            err.append("window not valid but no reason given")
    else:
        if w.score.logit is None:
            err.append("valid window without a score")
        if w.decision.window_alert is None or w.decision.smoothed_alert is None:
            err.append("valid window without a decision")
        if w.inference.reasons or w.inference.reasons_raw:
            err.append("valid window with reasons")
        if w.alert.state is WindowAlertState.SUSPENDED_SIGNAL_LOSS:
            err.append("alert suspended on a valid window")
        if w.calibration.state is not CalibrationState.VALID or w.phase is not Phase.RUNNING:
            err.append("valid window outside the running phase with a valid calibration")
    if w.alert.actuator_requested != (w.alert.state is WindowAlertState.ACTIVE):
        err.append("actuator_requested inconsistent with alert.state")
    raw = w.inference.reasons_raw
    if raw >> len(REASON_NAMES):
        err.append(f"reasons_raw has unknown bits: {raw:#x}")
    if bit_names(raw, REASON_NAMES) != w.inference.reasons:
        err.append("reasons do not equal the bits of reasons_raw")
    cr = w.calibration.flags_raw
    if cr & ~sum(1 << b for b in CAL_FLAG_BITS):
        err.append(f"flags_raw has unknown bits: {cr:#x}")
    if [n for b, n in sorted(CAL_FLAG_BITS.items()) if cr >> b & 1] != w.calibration.flags:
        err.append("calibration flags do not equal the bits of flags_raw")
    h = w.health
    if h.windows_valid + h.windows_withheld + h.windows_not_ready != h.windows_total:
        err.append("health window counters do not add up")
    # Compared as float32 values, as the device holds them.
    if model_d.f32(w.score.threshold) != model_d.LOGIT_THRESHOLD_OP1_F32:
        err.append("threshold is not the frozen Model D operating point OP1")
    return err
