"""
Deterministic SYNTHETIC reference data for the on-device verification harness
(firmware/esp32/auralis_model_d/device_verification.h).

Run from software/ml-models/wesad_edge_model:
    python -m src.device_reference_vectors --write     regenerate the header, the reference JSON and the fixtures
    python -m src.device_reference_vectors --check     regenerate in memory and compare with the committed files

Writes (all synthetic and redistributable; no WESAD signal, participant-derived value or restricted prediction):
    firmware/esp32/auralis_model_d/device_reference_vectors.h   tables, vectors, cases and scenarios for the firmware
    firmware/esp32/verification/device_reference_v1.json        the same inputs, the independent Python expectations,
                                                                design expectations and the host-golden e2e outputs
    documentation/system-architecture/telemetry/fixtures/*.jsonl synthetic telemetry v1 records (frontend fixtures)

Independence of the expectations:
  * model vectors: z and the decision are computed in float64 from models/stress_lr_D_w30.json (not from the C header);
  * gate, alert and calibration cases: a Python re-implementation of the documented rules
    (documentation/system-architecture/embedded-signal-quality-pipeline.md; constants from src/features.py,
    src/predict.py and the model JSON);
  * end-to-end: the grid scenario is generated here with the same integer arithmetic as the firmware and compared
    with the Python streaming reference src/stream_ref.py (float32) using the established tolerances; every scenario
    is checked against design expectations derived from its fault schedule (withholding horizons, reason codes,
    recovery, alert behaviour). The acquisition scenarios pass through the C resampler, which has no Python port:
    their window-level values are HOST-GOLDEN outputs of the same production C code, used for device-vs-host parity.

Tolerances (fixed before this harness was first run; the established float32 parity tolerances of
tests/test_synthetic_parity.py FirmwareFrontEndParity and src/firmware_pipeline_parity.py):
    hr_mean 1e-3 bpm, eda_slope_rel 1e-4, scr_count_rel exact, z 1e-4.
A decision is "threshold-ambiguous" when the reference z lies within 1e-4 of the logit threshold: it is reported,
never silently excluded, and only its exact-classification requirement is waived.
"""

import argparse
import hashlib
import json
import math
import subprocess
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[2]
FIRMWARE = REPO / "firmware" / "esp32" / "auralis_model_d"
HEADER = FIRMWARE / "device_reference_vectors.h"
REFERENCE = REPO / "firmware" / "esp32" / "verification" / "device_reference_v1.json"
FIXTURES = REPO / "documentation" / "system-architecture" / "telemetry" / "fixtures"
TOOLS = REPO / "firmware" / "esp32" / "tools"
MODEL_JSON = ROOT / "models" / "stress_lr_D_w30.json"

Z_TOL = 1e-4
TOLERANCES = {"hr_mean_bpm": 1e-3, "eda_slope_rel": 1e-4, "scr_count_rel": 0.0, "logit": 1e-4,
              "threshold_ambiguity_logit": 1e-4}

# ---------------------------------------------------------------- interface vocabulary (inference_status.h order)
REASONS = ["not_calibrated", "calibrating", "ppg_insufficient_data", "ppg_contact", "ppg_saturated",
           "ppg_discontinuity", "ppg_stale", "ppg_flat_railed", "ppg_low_quality", "hr_missing",
           "eda_insufficient_data", "eda_invalid_sample", "eda_flat", "eda_low", "nonfinite_feature",
           "ppg_rate_implausible", "ppg_clock_unlocked",
           "ppg_no_pulse_evidence"]
R = {n: 1 << i for i, n in enumerate(REASONS)}
CAL = {"sigma_invalid": 1 << 0, "eda_flat": 1 << 1, "eda_low": 1 << 2, "ppg_poor": 1 << 3, "motion": 1 << 4,
       "sigma_out_of_range": 1 << 5, "warn_sigma_outside_wesad": 1 << 16, "warn_motion_unchecked": 1 << 17}
WAIT, WARMUP, CALIBRATING, RUNNING = 0, 1, 2, 3
NOT_READY, WITHHELD, VALID = 0, 1, 2
A_NONE, A_ACTIVE, A_SUSPENDED = 0, 1, 2
CATEGORIES = ["normal", "boundary", "extreme", "nonfinite"]
EVENT_KINDS = ["", "stress", "ppg_no_contact", "ppg_saturate", "ppg_flat", "ppg_silent", "ppg_corrupt", "fifo_stall",
               "ppg_i2c_fail", "eda_disconnect", "eda_short", "eda_rail", "eda_frame_errors", "eda_flat", "loop_stall"]
EV = {n: i for i, n in enumerate(EVENT_KINDS) if n}
STEP_CODES = ["valid_low", "valid_high", "withheld_high", "withheld_low", "not_ready_high"]

# training-pipeline constants (the C copies are asserted equal by tests/test_embedded_pipeline.py ContractConstants)
PPG_QUALITY_MIN, MIN_BEATS = 0.5, 15
EDA_FLAT_RANGE_US, EDA_MIN_US = 0.005, 0.05
CAL_PPG_BAD_MAX_FRAC, CAL_MOTION_MAX_FRAC, SIGMA_FAR = 0.5, 0.25, 10.0


def f32(x) -> np.float32:
    return np.float32(x)


def bits(x) -> int:
    return int(np.array([x], dtype=np.float32).view(np.uint32)[0])


def from_bits(u: int) -> float:
    return float(np.array([u], dtype=np.uint32).view(np.float32)[0])


def jnum(x):
    """JSON-safe float (non-finite as strings, as in the evidence records)."""
    x = float(x)
    if math.isnan(x):
        return "nan"
    if math.isinf(x):
        return "inf" if x > 0 else "-inf"
    return x


def fnv1a(data: bytes, h: int = 2166136261) -> int:
    for b in data:
        h = ((h ^ b) * 16777619) & 0xFFFFFFFF
    return h


class Lcg:
    """uint32 LCG, identical to dv_lcg (device_verification.h)."""

    def __init__(self, seed: int):
        self.s = seed & 0xFFFFFFFF

    def next(self) -> int:
        self.s = (self.s * 1664525 + 1013904223) & 0xFFFFFFFF
        return self.s

    def noise(self, amp: int) -> int:
        if amp <= 0:
            return 0
        return ((self.next() >> 16) % (2 * amp + 1)) - amp


# ---------------------------------------------------------------- model reference (float64, from the model JSON)
def load_model() -> dict:
    return json.loads(MODEL_JSON.read_text(encoding="utf-8"))


def model_digest(M: dict) -> int:
    """FNV-1a over the float32 constants and the window contract (= dv_model_digest in the firmware)."""
    h = 2166136261
    vals = list(M["weights_folded"]) + [M["bias_folded"]] + list(M["imputer_medians"]) + [M["logit_threshold_op1"]]
    for v in vals:
        h = fnv1a(bits(v).to_bytes(4, "little"), h)
    ints = [len(M["feature_order"]), M["window_s"], M["step_s"], M["input_rates_hz"]["BVP"], M["input_rates_hz"]["EDA"],
            M["smoothing"]["m"], M["smoothing"]["n"], M["calibration"]["duration_s"]]
    for v in ints:
        h = fnv1a(int(v).to_bytes(4, "little"), h)
    return fnv1a(",".join(M["feature_order"]).encode("ascii"), h)


def z_ref(M: dict, x) -> float:
    z = float(M["bias_folded"])
    for w, med, xi in zip(M["weights_folded"], M["imputer_medians"], x):
        xi = float(xi)
        z = z + float(w) * (float(med) if math.isnan(xi) else xi)
    return z


def model_vectors(M: dict) -> list:
    thr = float(M["logit_threshold_op1"])
    w, b = [float(v) for v in M["weights_folded"]], float(M["bias_folded"])
    out = []

    def add(x, cat):
        x32 = [f32(v) for v in x]
        z = z_ref(M, x32)
        amb = bool(math.isfinite(z) and abs(z - thr) <= Z_TOL)
        out.append({"x": [bits(v) for v in x32], "z_ref": z, "d_ref": int(z >= thr), "ambiguous": amb,
                    "category": cat})

    g = Lcg(20261206)
    u = lambda: ((g.next() >> 8) & 0xFFFFFF) / 16777216.0
    for _ in range(120):                                       # normal operating ranges
        add([50.0 + 100.0 * u(), -1.0 + 3.3 * u(), float(int(9 * u()))], 0)
    for s, c in [(0.0, 0.0), (0.5, 2.0), (1.5, 1.0), (-0.5, 4.0), (0.2, 3.0)]:   # threshold boundary
        for d in (-1e-2, -1e-3, -2e-4, -1e-4, -5e-5, -1e-5, 0.0, 1e-5, 5e-5, 1e-4, 2e-4, 1e-3, 1e-2):
            add([(thr + d - b - w[1] * s - w[2] * c) / w[0], s, c], 1)
    for x in ([50.193352, -0.924785, 0.0], [152.995839, 2.320958, 23.0], [25.0, 0.0, 0.0], [240.0, 20.0, 60.0],
              [240.0, -20.0, 0.0], [25.0, 20.0, 60.0], [152.995839, -0.924785, 0.0], [50.193352, 2.320958, 23.0],
              [0.0, 0.0, 0.0], [100.0, 0.0, 0.0], [72.0, 1e-7, 1.0], [180.0, -5.0, 10.0]):
        add(x, 2)
    nan, inf = float("nan"), float("inf")
    for x in ([nan, 0.5, 2.0], [100.0, nan, 2.0], [100.0, 0.5, nan], [nan, nan, nan], [inf, 0.0, 0.0],
              [-inf, 0.0, 0.0], [100.0, inf, 0.0], [100.0, 0.0, -inf], [inf, -inf, 0.0], [nan, inf, 0.0]):
        add(x, 3)
    for v in out:
        v["category"] = CATEGORIES[v["category"]]
    return out


# ---------------------------------------------------------------- gate cases and their reference
BASE_GATE = {"phase": RUNNING, "calibrated": 1, "hr": 72.0, "slope": 0.1, "scr": 1.0, "quality": 0.9, "n_beats": 36,
             "eda_range": 0.3, "eda_mean": 2.0, "bvp_full": 1, "eda_level": 2, "contact": 0, "saturation": 0,
             "discontinuity": 0, "stale": 0, "flat_railed": 0, "clock_locked": 1, "rate_plausible": 1,
             "eda_invalid_recent": 0}


def gate_reference(M: dict, c: dict) -> dict:
    thr = float(M["logit_threshold_op1"])
    r = 0
    if c["phase"] == CALIBRATING:
        r |= R["calibrating"]
    elif not c["calibrated"]:
        r |= R["not_calibrated"]
    if not c["bvp_full"]:
        r |= R["ppg_insufficient_data"]
    for k, name in (("contact", "ppg_contact"), ("saturation", "ppg_saturated"), ("discontinuity", "ppg_discontinuity"),
                    ("stale", "ppg_stale"), ("flat_railed", "ppg_flat_railed")):
        if c[k]:
            r |= R[name]
    if not c["clock_locked"]:
        r |= R["ppg_clock_unlocked"]
    if not c["rate_plausible"]:
        r |= R["ppg_rate_implausible"]
    hr, sl, sc = (float(f32(c[k])) for k in ("hr", "slope", "scr"))
    q, rng, mean = (float(f32(c[k])) for k in ("quality", "eda_range", "eda_mean"))
    if math.isnan(hr):
        r |= R["hr_missing"]
    elif not math.isfinite(hr):
        r |= R["nonfinite_feature"]
    elif q < PPG_QUALITY_MIN or c["n_beats"] < MIN_BEATS:
        r |= R["ppg_low_quality"]
    if c["eda_level"] < 2:
        r |= R["eda_insufficient_data"]
    if c["eda_invalid_recent"]:
        r |= R["eda_invalid_sample"]
    if c["eda_level"] >= 1:
        if rng < EDA_FLAT_RANGE_US:
            r |= R["eda_flat"]
        if mean < EDA_MIN_US:
            r |= R["eda_low"]
        if c["calibrated"] and (not math.isfinite(sl) or not math.isfinite(sc)):
            r |= R["nonfinite_feature"]
    inf_state = NOT_READY if c["phase"] != RUNNING else (WITHHELD if r else VALID)
    wa = int(inf_state == VALID and z_ref(M, [hr, sl, sc]) >= thr)
    return {"inference": inf_state, "reasons": 0 if inf_state == VALID else r, "window_alert": wa}


def gate_cases(M: dict) -> list:
    nan, inf = float("nan"), float("inf")
    below = lambda v: float(np.nextafter(f32(v), f32(-1)))
    above = lambda v: float(np.nextafter(f32(v), f32(10)))
    variants = [("valid_rest", {}), ("valid_high_score", {"hr": 140.0, "slope": 1.0, "scr": 6.0}),
                ("calibrating", {"phase": CALIBRATING, "calibrated": 0}),
                ("warmup_not_calibrated", {"phase": WARMUP, "calibrated": 0}),
                ("running_without_calibration", {"calibrated": 0}),
                ("ppg_insufficient", {"bvp_full": 0}), ("ppg_contact", {"contact": 1}),
                ("ppg_saturation", {"saturation": 1}), ("ppg_discontinuity", {"discontinuity": 1}),
                ("ppg_stale", {"stale": 1}), ("ppg_flat_railed", {"flat_railed": 1}),
                ("ppg_clock_unlocked", {"clock_locked": 0}), ("ppg_rate_implausible", {"rate_plausible": 0}),
                ("hr_missing", {"hr": nan}), ("hr_missing_high_eda", {"hr": nan, "slope": 2.0, "scr": 12.0}),
                ("hr_infinite", {"hr": inf}), ("quality_at_limit", {"quality": 0.5}),
                ("quality_below_limit", {"quality": below(0.5)}), ("beats_at_limit", {"n_beats": 15}),
                ("beats_below_limit", {"n_beats": 14}), ("eda_insufficient", {"eda_level": 1}),
                ("eda_recovering_short", {"eda_level": 0, "eda_range": 0.0, "eda_mean": 0.0}),
                ("eda_invalid_recent", {"eda_invalid_recent": 1}), ("eda_flat_float32_limit", {"eda_range": 0.005}),
                ("eda_flat_above_limit", {"eda_range": above(0.005)}), ("eda_low", {"eda_mean": 0.04}),
                ("eda_low_float32_limit", {"eda_mean": 0.05}), ("slope_nonfinite", {"slope": nan}),
                ("scr_nonfinite", {"scr": inf}), ("withheld_high_score", {"hr": 140.0, "slope": 1.0, "scr": 6.0, "contact": 1}),
                ("not_ready_high_score", {"phase": CALIBRATING, "calibrated": 0, "hr": 140.0, "slope": 1.0, "scr": 6.0}),
                ("many_failures", {"contact": 1, "stale": 1, "hr": nan, "eda_invalid_recent": 1, "eda_level": 1,
                                   "eda_range": 0.001, "eda_mean": 0.01})]
    out = []
    for name, v in variants:
        c = dict(BASE_GATE, **v)
        c["name"] = name
        c["expected"] = gate_reference(M, c)
        out.append(c)
    return out


# ---------------------------------------------------------------- alert sequences (smoother + alert state machine)
ALERT_SEQS = [
    ("rise_to_active", "VH VH VH VH VH VH"),
    ("suspend_and_resolve", "VH VH VH VH VH WH WH WH VL VL VH VH VH VH"),
    ("not_ready_suspends", "VH VH VH VH NR NR VL VL"),
    ("alternating_never_active", "VH VL VH VL VH VL VH VL VH VL"),
    ("withheld_counts_negative", "VH VH VH WH VH VH VH"),
    ("withheld_history_cleared", "WH WH WH WH WH VH VH VH VH VH"),
    ("reactivation_after_suspension", "VH VH VH VH WL VH VH VL VL VL VL"),
]
STEP_OF = {"VL": 0, "VH": 1, "WH": 2, "WL": 3, "NR": 4}


def alert_reference(M: dict, steps: list) -> list:
    thr = float(M["logit_threshold_op1"])
    z_hi, z_lo = z_ref(M, [140.0, 1.0, 6.0]), z_ref(M, [60.0, 0.0, 0.0])
    assert z_hi >= thr + 0.1 and z_lo <= thr - 0.1
    hist, alert, out = [], A_NONE, []
    for code in steps:
        valid = code in (0, 1)
        wa = int(valid and code == 1)
        hist = (hist + [wa])[-M["smoothing"]["n"]:]
        sm = int(sum(hist) >= M["smoothing"]["m"])
        if valid:
            alert = A_ACTIVE if sm else A_NONE
        else:
            alert = A_NONE if alert == A_NONE else A_SUSPENDED
        out.append({"window_alert": wa, "smoothed_alert": sm if valid else 0, "alert": alert,
                    "actuator": int(alert == A_ACTIVE)})
    return out


# ---------------------------------------------------------------- calibration cases
def cal_reference(M: dict, c: dict) -> int:
    ref = M["calibration"]["wesad_reference_values_uS"]
    r = 0
    if not c["cal_ok"]:
        r |= CAL["sigma_invalid"]
    n = c["raw_n"]
    rng = float(f32(c["raw_max"])) - float(f32(c["raw_min"])) if n else 0.0
    mean = (float(f32(c["raw_mean"])) * n) / n if n else float("nan")
    if rng < EDA_FLAT_RANGE_US:
        r |= CAL["eda_flat"]
    if not mean >= EDA_MIN_US:
        r |= CAL["eda_low"]
    fppg = c["ppg_bad"] / c["windows"] if c["windows"] else 1.0
    if fppg > CAL_PPG_BAD_MAX_FRAC:
        r |= CAL["ppg_poor"]
    if not c["imu_present"] or c["motion_unknown"]:
        r |= CAL["warn_motion_unchecked"]
    if c["imu_present"] and c["windows"] and c["motion"] / c["windows"] > CAL_MOTION_MAX_FRAC:
        r |= CAL["motion"]
    if c["cal_ok"]:
        for k in ("sigma_lp", "sigma_ph"):
            s = float(f32(c[k]))
            lo, hi = ref[f"{k}_cal_min"], ref[f"{k}_cal_max"]
            if not lo / SIGMA_FAR <= s <= hi * SIGMA_FAR:
                r |= CAL["sigma_out_of_range"]
            elif not lo <= s <= hi:
                r |= CAL["warn_sigma_outside_wesad"]
    return r


def cal_cases(M: dict) -> list:
    ref = M["calibration"]["wesad_reference_values_uS"]
    base = {"cal_ok": 1, "sigma_lp": 0.05, "sigma_ph": 0.01, "raw_min": 1.8, "raw_max": 2.3, "raw_mean": 2.0,
            "raw_n": 1200, "windows": 55, "ppg_bad": 0, "motion": 0, "motion_unknown": 0, "imu_present": 1}
    variants = [("accepted", {}), ("sigma_invalid", {"cal_ok": 0}),
                ("eda_flat", {"raw_min": 2.0, "raw_max": 2.004}), ("eda_flat_float32_limit", {"raw_min": 0.0, "raw_max": 0.005}),
                ("eda_range_above_limit", {"raw_min": 2.0, "raw_max": 2.0051}), ("eda_low", {"raw_mean": 0.04}),
                ("eda_mean_float32_limit", {"raw_mean": 0.05}), ("ppg_poor", {"ppg_bad": 28}),
                ("ppg_half_not_rejected", {"windows": 54, "ppg_bad": 27}), ("motion", {"motion": 14}),
                ("motion_quarter_not_rejected", {"windows": 52, "motion": 13}),
                ("no_imu_warning", {"imu_present": 0, "motion": 40}), ("motion_unknown_warning", {"motion_unknown": 3}),
                ("sigma_lp_above_wesad_warning", {"sigma_lp": 1.5}),
                ("sigma_lp_far_above_rejected", {"sigma_lp": 14.1}),
                ("sigma_ph_far_below_rejected", {"sigma_ph": 0.0001}),
                ("sigma_lp_at_wesad_max", {"sigma_lp": ref["sigma_lp_cal_max"]}),
                ("sigma_ph_at_wesad_min", {"sigma_ph": ref["sigma_ph_cal_min"]}),
                ("many_failures", {"raw_min": 2.0, "raw_max": 2.001, "raw_mean": 0.01, "ppg_bad": 40, "motion": 30}),
                ("no_samples", {"raw_n": 0})]
    out = []
    for name, v in variants:
        c = dict(base, **v)
        c["name"] = name
        c["expected_bits"] = cal_reference(M, c)
        out.append(c)
    return out


# ---------------------------------------------------------------- scenarios
SC_DEFAULT = {"path": 1, "seed": 1, "t0_us": 1_000_000_000, "duration_s": 600, "ppg_rate_mhz": 100000, "read_ms": 20,
              "read_jitter_us": 3000, "ppg_dc": 30000, "ppg_ac": 600, "ppg_noise": 3, "hr_rest_mbpm": 72000,
              "hr_stress_mbpm": 112000, "eda_rest_ns": 2000, "eda_stress_ns": 2600, "scr_period_rest_s": 30,
              "scr_period_stress_s": 6, "scr_amp_rest_ns": 50, "scr_amp_stress_ns": 200, "eda_noise_ns": 1,
              "node_noise_lsb": 2, "imu_present": 1}
SCENARIO_FIELDS = ["path", "seed", "t0_hi", "t0_lo", "duration_s", "ppg_rate_mhz", "read_ms", "read_jitter_us",
                   "ppg_dc", "ppg_ac", "ppg_noise", "hr_rest_mbpm", "hr_stress_mbpm", "eda_rest_ns", "eda_stress_ns",
                   "scr_period_rest_s", "scr_period_stress_s", "scr_amp_rest_ns", "scr_amp_stress_ns", "eda_noise_ns",
                   "node_noise_lsb", "imu_present"]


def scenarios() -> list:
    def sc(name, events, **kw):
        d = dict(SC_DEFAULT, **kw)
        d["name"] = name
        d["events"] = [{"kind": k, "start_ms": s, "end_ms": e} for k, s, e in events]
        return d

    rep = [("stress", k * 600_000 + 420_000, k * 600_000 + 540_000) for k in range(4)]
    rep += [("ppg_no_contact", 480_000 + 240_000 * j, 485_000 + 240_000 * j) for j in range(8)]
    rep += [("eda_disconnect", 700_000 + 600_000 * j, 701_000 + 600_000 * j) for j in range(3)]
    return [
        sc("grid_reference", [("stress", 480_000, 600_000)], path=0, seed=11, duration_s=660),
        sc("nominal_acquisition", [("stress", 480_000, 600_000)], seed=12, duration_s=660),
        sc("rate_offset_and_read_jitter", [("stress", 420_000, 540_000)], seed=13, ppg_rate_mhz=103000,
           read_jitter_us=8000),
        sc("calibration_rejected_flat_eda", [("eda_flat", 0, 420_000)], seed=14, duration_s=420, node_noise_lsb=0),
        sc("calibration_interrupted", [("eda_disconnect", 200_000, 202_000)], seed=15, duration_s=720),
        sc("ppg_contact_loss_during_alert", [("stress", 420_000, 600_000), ("ppg_no_contact", 500_000, 510_000)],
           seed=16, duration_s=660),
        sc("ppg_saturation", [("ppg_saturate", 450_000, 455_000)], seed=17),
        sc("fifo_overflow", [("fifo_stall", 450_000, 450_500)], seed=18),
        sc("ppg_i2c_failure_and_silence", [("ppg_i2c_fail", 450_000, 451_000), ("ppg_silent", 500_000, 503_000)],
           seed=19, duration_s=660),
        sc("eda_faults", [("eda_disconnect", 420_000, 422_000), ("eda_short", 520_000, 521_000),
                          ("eda_rail", 620_000, 621_000), ("eda_frame_errors", 720_000, 721_000)], seed=20,
           duration_s=820),
        sc("loop_stall_and_skipped_ticks", [("loop_stall", 450_000, 453_000), ("loop_stall", 560_000, 572_000)],
           seed=21, duration_s=700),
        sc("flat_ppg", [("ppg_flat", 450_000, 490_000)], seed=22),
        sc("corrupted_ppg_samples", [("ppg_corrupt", 450_000, 455_000)], seed=23, duration_s=560),
        sc("repeated_fault_cycles", rep, seed=24, duration_s=2400),
        sc("large_timestamp_offset", [("stress", 480_000, 600_000)], seed=12, duration_s=660, t0_us=4_295_000_000_000),
        sc("benchmark_workload", [("stress", 600_000 + 900_000 * k, 720_000 + 900_000 * k) for k in range(6)], seed=31,
           duration_s=5600),
    ]


N_E2E = 15            # scenarios 0..14 are parity scenarios; the last one is the benchmark workload
BENCH_SCENARIO = 15

PPG_FAULT_REASON = {"ppg_no_contact": "ppg_contact", "ppg_saturate": "ppg_saturated", "fifo_stall": "ppg_discontinuity",
                    "ppg_i2c_fail": "ppg_discontinuity", "ppg_silent": "ppg_discontinuity",
                    "ppg_corrupt": "ppg_saturated", "ppg_flat": "ppg_flat_railed"}
EDA_FAULTS = ("eda_disconnect", "eda_short", "eda_rail", "eda_frame_errors")
PPG_HORIZON_MS, EDA_HORIZON_MS, RECOVERY_SLACK_MS = 36_000, 70_000, 20_000   # settle + 30 s (signal_quality_checks.h)
FIRST_CAL_END_MS, RECAL_MS = 360_000, 360_000        # 60 s warm-up + 300 s calibration (inference_pipeline.h)
PPGI_BLOCK_MS = 2_500                                 # pulse-evidence block (ppg_integrity.h PPGI_BLOCK_EDA_N)


def design_expectations(sc: dict) -> dict:
    """What the documented rules require of this fault schedule (independent of any C output)."""
    withhold, reasons, recover = [], [], []
    beat_s = 60_000.0 / sc["hr_rest_mbpm"]
    for e in sc["events"]:
        k, s, t = e["kind"], e["start_ms"], e["end_ms"]
        if k == "ppg_flat":
            # Flat codes at a mid-range level are VALID samples: G1 flags the window only when all of its raw samples
            # are flat (or repeat the window's own max / min), and the beat-count rule withholds a window once fewer
            # than MIN_BEATS (15) beats remain in its 30 s. At the scenario's resting HR that needs 15 beat periods of
            # pulse in the window (5 s slack for the band-pass transient on recovery).
            # PPG acquisition integrity (ppg_integrity.h): constant codes carry no broadband noise and no pulse-band
            # power, so every 2.5 s block inside the segment lacks pulse evidence (detected within 3 blocks of the
            # onset, reported by the next window); windows stay withheld for the PPG event horizon after the last failed
            # block, which ends within one block of the segment end.
            need = int(MIN_BEATS * beat_s * 1000)
            detect = 3 * PPGI_BLOCK_MS + 5000
            hold = max(need, PPG_HORIZON_MS - PPGI_BLOCK_MS)
            withhold.append([s + min(30_000 - need, detect), t + hold])
            reasons += [["ppg_flat_railed", s + 29_000, t + 1000], ["ppg_no_pulse_evidence", s, s + detect + 1]]
            recover.append([t + hold, t + max(need, PPG_HORIZON_MS + PPGI_BLOCK_MS) + 5000 + RECOVERY_SLACK_MS])
        elif k in PPG_FAULT_REASON:
            lo, hi, rec = s, t + PPG_HORIZON_MS, t + PPG_HORIZON_MS
            withhold.append([lo, hi]); reasons.append([PPG_FAULT_REASON[k], s, hi]); recover.append([rec, rec + RECOVERY_SLACK_MS])
        elif k in EDA_FAULTS:
            withhold.append([s, t + EDA_HORIZON_MS]); reasons.append(["eda_invalid_sample", s, t + EDA_HORIZON_MS])
            if t < FIRST_CAL_END_MS:      # interrupted calibration: 60 s warm-up and a new 300 s calibration first
                recover.append([t + RECAL_MS, t + RECAL_MS + 5000 + RECOVERY_SLACK_MS])
            else:
                recover.append([t + EDA_HORIZON_MS, t + EDA_HORIZON_MS + RECOVERY_SLACK_MS])
        elif k == "loop_stall":
            withhold.append([s, t + EDA_HORIZON_MS])
            reasons += [["eda_invalid_sample", s, t + EDA_HORIZON_MS], ["ppg_discontinuity", s, t + PPG_HORIZON_MS]]
            recover.append([t + EDA_HORIZON_MS, t + EDA_HORIZON_MS + RECOVERY_SLACK_MS])
    stress = [[e["start_ms"], e["end_ms"] + 25_000] for e in sc["events"] if e["kind"] == "stress"]
    d = {"withhold_ms": withhold, "reason_in_ms": reasons, "valid_again_in_ms": recover, "active_only_in_ms": stress,
         "active_required_in_ms": stress if sc["name"] not in ("calibration_rejected_flat_eda",) else [],
         "first_window_ms": 30_000, "no_actuation_on_non_valid": True}
    if sc["name"] == "calibration_rejected_flat_eda":
        d["never_valid"] = True
        d["calibration_rejected_with"] = "eda_flat"
    if sc["name"] == "calibration_interrupted":
        d["cal_interruptions_min"] = 1
    if sc["name"] == "ppg_contact_loss_during_alert":
        d["suspension_required"] = True
    if sc["name"] == "loop_stall_and_skipped_ticks":
        d["ticks_missed_min"], d["ticks_skipped_min"] = 1, 1
    if sc["name"] == "large_timestamp_offset":
        d["identical_to"] = "nominal_acquisition"
    return d


# ---------------------------------------------------------------- tables
def pulse_table() -> list:
    out = []
    for i in range(256):
        ph = i / 256.0
        d = ph - 0.2
        v = math.exp(-0.5 * (d / 0.06) ** 2) if ph < 0.2 else math.exp(-0.5 * (d / 0.2) ** 2)
        out.append(int(round(1000 * v)))
    return out


def scr_table() -> list:
    raw = [(1 - math.exp(-(i / 4) / 0.7)) * math.exp(-(i / 4) / 3.0) for i in range(64)]
    m = max(raw)
    return [int(round(1000 * v / m)) for v in raw]


# ---------------------------------------------------------------- the grid scenario in Python (integer-exact)
def _active(sc, kind, rel_ms):
    return any(e["kind"] == kind and e["start_ms"] <= rel_ms < e["end_ms"] for e in sc["events"])


def grid_signals(sc: dict, pulse: list, scr: list) -> tuple:
    """BVP (64 Hz) and EDA (4 Hz, uS) exactly as dv_run_scenario's grid path produces them (float32 values)."""
    g_ppg, g_eda = Lcg(sc["seed"]), Lcg(sc["seed"] ^ 0x85EBCA6B)
    phase, bvp, eda = 0, [], []

    def pv(ph):
        i, fr = ph >> 24, (ph >> 8) & 0xFFFF
        return (pulse[i] * (65536 - fr) + pulse[(i + 1) & 255] * fr) >> 16

    for k in range(sc["duration_s"] * 4):
        for j in range(16):
            nb = k * 16 + j
            rel_ms = (nb * 15625) // 1000
            stress = _active(sc, "stress", rel_ms)
            v = (sc["ppg_ac"] * pv(phase)) // 1000 + g_ppg.noise(sc["ppg_noise"])
            hr = sc["hr_stress_mbpm"] if stress else sc["hr_rest_mbpm"]
            phase = (phase + ((hr << 32) // (60 * 64 * 1000))) & 0xFFFFFFFF
            bvp.append(f32(v))
        rel_ms = ((k + 1) * 250000) // 1000
        stress = _active(sc, "stress", rel_ms)
        gns = sc["eda_stress_ns"] if stress else sc["eda_rest_ns"]
        if not _active(sc, "eda_flat", rel_ms):
            period = sc["scr_period_stress_s"] if stress else sc["scr_period_rest_s"]
            amp = sc["scr_amp_stress_ns"] if stress else sc["scr_amp_rest_ns"]
            if period > 0:
                idx = (rel_ms // 250) % (period * 4)
                if idx < 64:
                    gns += (amp * scr[idx]) // 1000
            gns += g_eda.noise(sc["eda_noise_ns"])
        eda.append(f32(gns) / f32(1000.0))
    return np.array(bvp, dtype=np.float32), np.array(eda, dtype=np.float32)


# ---------------------------------------------------------------- assembling the inputs and the header
def make_inputs() -> dict:
    M = load_model()
    gc = gate_cases(M)
    assert gc[0]["expected"]["inference"] == VALID, "gate case 0 must be a fully valid window (alert sequences use it)"
    seqs = []
    for name, s in ALERT_SEQS:
        steps = [STEP_OF[t] for t in s.split()]
        seqs.append({"name": name, "steps": steps, "expected": alert_reference(M, steps)})
    scs = scenarios()
    for s in scs:
        s["design"] = design_expectations(s)
    d = {"model_digest": f"{model_digest(M):08x}", "logit_threshold": float(M["logit_threshold_op1"]),
         "tolerances": TOLERANCES, "pulse_table": pulse_table(), "scr_table": scr_table(),
         "model_vectors": model_vectors(M), "gate_cases": gc, "alert_seqs": seqs, "cal_cases": cal_cases(M),
         "scenarios": scs, "n_e2e": N_E2E, "bench_scenario": BENCH_SCENARIO, "reason_names": REASONS,
         "event_kinds": EVENT_KINDS}
    d["digest"] = f"{fnv1a(json.dumps(_jsonable(d), sort_keys=True, separators=(',', ':')).encode()):08x}"
    return d


def _jsonable(o):
    if isinstance(o, dict):
        return {k: _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonable(v) for v in o]
    if isinstance(o, (float, np.floating)):
        return jnum(o)
    if isinstance(o, np.integer):
        return int(o)
    return o


def _h(u: int) -> str:
    return f"0x{u:08X}u"


def render_header(d: dict) -> str:
    L = []
    w = L.append
    w("/*")
    w(" * device_reference_vectors.h - GENERATED by software/ml-models/wesad_edge_model/src/device_reference_vectors.py.")
    w(" * DO NOT EDIT BY HAND. Synthetic, deterministic, redistributable: no WESAD signal, participant-derived value or")
    w(" * restricted prediction. Floats are stored as IEEE-754 float32 bit patterns. Included by device_verification.h.")
    w(" */")
    w("#ifndef AURALIS_DEVICE_REFERENCE_VECTORS_H")
    w("#define AURALIS_DEVICE_REFERENCE_VECTORS_H")
    w("")
    w(f"#define DV_REFERENCE_DIGEST 0x{d['digest'].upper()}u")
    w(f"#define DV_Z_TOL {Z_TOL!r}   /* logit tolerance and threshold-ambiguity band (established float32 parity) */")
    w(f"#define DV_N_MODEL_VECTORS {len(d['model_vectors'])}")
    w(f"#define DV_N_GATE_CASES {len(d['gate_cases'])}")
    w(f"#define DV_N_ALERT_SEQS {len(d['alert_seqs'])}")
    w(f"#define DV_N_ALERT_STEPS {sum(len(s['steps']) for s in d['alert_seqs'])}")
    w(f"#define DV_N_CAL_CASES {len(d['cal_cases'])}")
    w(f"#define DV_N_SCENARIOS {len(d['scenarios'])}")
    w(f"#define DV_N_E2E {d['n_e2e']}")
    w(f"#define DV_BENCH_SCENARIO {d['bench_scenario']}")
    w("")
    for name, tab in (("DV_PULSE_TABLE", d["pulse_table"]), ("DV_SCR_TABLE", d["scr_table"])):
        w(f"static const int16_t {name}[{len(tab)}] = {{")
        for i in range(0, len(tab), 16):
            w("    " + ", ".join(str(v) for v in tab[i:i + 16]) + ",")
        w("};")
    w("")
    w("/* { x[3] bits, z_ref bits (float32 of the float64 reference), d_ref, ambiguous, category } */")
    w("static const dv_model_vector DV_MODEL_VECTORS[DV_N_MODEL_VECTORS] = {")
    for v in d["model_vectors"]:
        x = ", ".join(_h(u) for u in v["x"])
        w(f"    {{ {{ {x} }}, {_h(bits(v['z_ref']))}, {v['d_ref']}, {int(v['ambiguous'])}, {CATEGORIES.index(v['category'])} }},")
    w("};")
    w("")
    w("/* phase, calibrated, hr, slope, scr, quality, n_beats, eda_range, eda_mean, bvp_full, eda_level, contact,")
    w("   saturation, discontinuity, stale, flat_railed, clock_locked, rate_plausible, eda_invalid_recent,")
    w("   expected inference, expected reasons, expected window alert */")
    w("static const dv_gate_case DV_GATE_CASES[DV_N_GATE_CASES] = {")
    for c in d["gate_cases"]:
        e = c["expected"]
        f = ", ".join(_h(bits(c[k])) for k in ("hr", "slope", "scr", "quality"))
        w(f"    {{ {c['phase']}, {c['calibrated']}, {f}, {c['n_beats']}, {_h(bits(c['eda_range']))}, {_h(bits(c['eda_mean']))}, "
          f"{c['bvp_full']}, {c['eda_level']}, {c['contact']}, {c['saturation']}, {c['discontinuity']}, {c['stale']}, "
          f"{c['flat_railed']}, {c['clock_locked']}, {c['rate_plausible']}, {c['eda_invalid_recent']}, "
          f"{e['inference']}, {_h(e['reasons'])}, {e['window_alert']} }},   /* {c['name']} */")
    w("};")
    w("")
    steps, exp, seqs, first = [], [], [], 0
    for s in d["alert_seqs"]:
        seqs.append(f"{{ {first}, {len(s['steps'])} }}")
        first += len(s["steps"])
        steps += s["steps"]
        exp += [e["window_alert"] | (e["smoothed_alert"] << 1) | (e["alert"] << 2) | (e["actuator"] << 4) for e in s["expected"]]
    w("static const dv_alert_seq DV_ALERT_SEQS[DV_N_ALERT_SEQS] = { " + ", ".join(seqs) + " };")
    w("static const uint8_t DV_ALERT_STEPS[DV_N_ALERT_STEPS] = { " + ", ".join(map(str, steps)) + " };")
    w("/* expected: window_alert | smoothed_alert << 1 | alert_state << 2 | actuator << 4 */")
    w("static const uint8_t DV_ALERT_EXPECT[DV_N_ALERT_STEPS] = { " + ", ".join(map(str, exp)) + " };")
    w("")
    w("/* cal_ok, sigma_lp, sigma_ph, raw_min, raw_max, raw_mean, raw_n, windows, ppg_bad, motion, motion_unknown,")
    w("   imu_present, expected bits */")
    w("static const dv_cal_case DV_CAL_CASES[DV_N_CAL_CASES] = {")
    for c in d["cal_cases"]:
        f = ", ".join(_h(bits(c[k])) for k in ("sigma_lp", "sigma_ph", "raw_min", "raw_max", "raw_mean"))
        w(f"    {{ {c['cal_ok']}, {f}, {c['raw_n']}, {c['windows']}, {c['ppg_bad']}, {c['motion']}, {c['motion_unknown']}, "
          f"{c['imu_present']}, {_h(c['expected_bits'])} }},   /* {c['name']} */")
    w("};")
    w("")
    ev, first, rows = [], 0, []
    for s in d["scenarios"]:
        t0 = s["t0_us"]
        vals = dict(s, t0_hi=t0 >> 32, t0_lo=t0 & 0xFFFFFFFF)
        rows.append(f"    {{ \"{s['name']}\", " + ", ".join(
            (f"{vals[k]}u" if k in ("seed", "t0_hi", "t0_lo") else str(vals[k])) for k in SCENARIO_FIELDS)
            + f", {first}, {len(s['events'])} }},")
        for e in s["events"]:
            ev.append(f"    {{ {EV[e['kind']]}, {e['start_ms']}, {e['end_ms']} }},   /* {s['name']}: {e['kind']} */")
        first += len(s["events"])
    w(f"static const dv_event DV_EVENTS[{len(ev)}] = {{")
    L.extend(ev)
    w("};")
    w("/* name, path, seed, t0_hi, t0_lo, " + ", ".join(SCENARIO_FIELDS[4:]) + ", first_event, n_events */")
    w("static const dv_scenario DV_SCENARIOS[DV_N_SCENARIOS] = {")
    L.extend(rows)
    w("};")
    w("")
    w("#endif /* AURALIS_DEVICE_REFERENCE_VECTORS_H */")
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------- host-golden run and checks
def load_parser():
    import importlib.util
    spec = importlib.util.spec_from_file_location("device_evidence", TOOLS / "device_evidence.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["device_evidence"] = mod
    spec.loader.exec_module(mod)
    return mod


def build_host():
    from tests import embedded_build
    return embedded_build.compile_c(FIRMWARE / "test" / "device_verification_host.c", "device_verification_host")


def run_host(exe: Path, *args) -> list:
    r = subprocess.run([str(exe), *args], capture_output=True, text=True, timeout=1800)
    if r.returncode not in (0,) and args[:1] != ("telemetry",):
        raise RuntimeError(f"host harness exit {r.returncode}:\n{r.stdout[-3000:]}\n{r.stderr[-2000:]}")
    return r.stdout.splitlines()


def _cols() -> dict:
    return {c: i for i, c in enumerate(load_parser().WINDOW_COLUMNS)}


def _num(v):
    return float("nan") if v == "nan" else float("inf") if v == "inf" else float("-inf") if v == "-inf" else float(v)


def check_design(sc: dict, golden: dict, by_name: dict) -> list:
    """Design expectations of one scenario against its window table. Returns a list of failure strings."""
    d, cols = sc["design"], _cols()
    W, S = golden["windows"], golden["summary"]
    t = [w[cols["t_ms"]] for w in W]
    inf = [w[cols["inference"]] for w in W]
    reasons = [w[cols["reasons"]] for w in W]
    alert = [w[cols["alert"]] for w in W]
    act = [w[cols["actuator"]] for w in W]
    fails = []
    if not W or t[0] != d["first_window_ms"]:
        fails.append(f"first window at {t[0] if W else None} ms")
    if any(b <= a for a, b in zip(t, t[1:])):
        fails.append("window timestamps not strictly increasing")
    if not S.get("ticks_skipped"):
        if any(b - a != 5000 for a, b in zip(t, t[1:])):
            fails.append("window stride not 5000 ms")
    for i in range(len(W)):
        if inf[i] != VALID and (act[i] or alert[i] == A_ACTIVE or W[i][cols["window_alert"]]):
            fails.append(f"actuation on a non-VALID window at {t[i]} ms")
    for lo, hi in d["withhold_ms"]:
        bad = [t[i] for i in range(len(W)) if lo < t[i] < hi and inf[i] == VALID]
        if bad:
            fails.append(f"VALID window inside the withholding interval ({lo}, {hi}): {bad[:3]}")
    for name, lo, hi in d["reason_in_ms"]:
        if not any(lo < t[i] < hi and reasons[i] & R[name] for i in range(len(W))):
            fails.append(f"reason {name} never reported in ({lo}, {hi})")
    for lo, hi in d["valid_again_in_ms"]:
        if not any(lo <= t[i] <= hi and inf[i] == VALID for i in range(len(W))):
            fails.append(f"no VALID window in [{lo}, {hi}] (recovery)")
    for lo, hi in d["active_required_in_ms"]:
        if not any(lo <= t[i] <= hi and alert[i] == A_ACTIVE for i in range(len(W))):
            fails.append(f"no ACTIVE alert in [{lo}, {hi}]")
    for i in range(len(W)):
        if alert[i] == A_ACTIVE and not any(lo <= t[i] <= hi for lo, hi in d["active_only_in_ms"]):
            fails.append(f"ACTIVE alert outside the stress segments at {t[i]} ms")
            break
    if d.get("never_valid") and any(v == VALID for v in inf):
        fails.append("VALID window although calibration can never be accepted")
    if d.get("calibration_rejected_with"):
        bit = CAL[d["calibration_rejected_with"]]
        if not any(w[cols["cal"]] == 3 and w[cols["cal_bits"]] & bit for w in W):
            fails.append("calibration never rejected with the expected flag")
    if S["cal_interruptions"] < d.get("cal_interruptions_min", 0):
        fails.append("calibration interruption not counted")
    if d.get("suspension_required") and not any(a == A_SUSPENDED and not x for a, x in zip(alert, act)):
        fails.append("alert never suspended on signal loss")
    if S["ticks_missed"] < d.get("ticks_missed_min", 0) or S["ticks_skipped"] < d.get("ticks_skipped_min", 0):
        fails.append("missed / skipped EDA ticks not exercised")
    if S["actuated_invalid"] != 0:
        fails.append("harness counted actuation on non-VALID windows")
    if d.get("identical_to"):
        other = by_name[d["identical_to"]]["windows"]
        if json.dumps(other) != json.dumps(W):
            fails.append(f"windows differ from {d['identical_to']} (time offset changed behaviour)")
    return fails


def check_grid_parity(sc: dict, golden: dict, d: dict) -> dict:
    """Grid scenario: C pipeline (host or device) vs src/stream_ref.py float32 on identical integer-exact inputs."""
    from src import stream_ref as S
    bvp, eda = grid_signals(sc, d["pulse_table"], d["scr_table"])
    ref, _, _ = S.run_stream(bvp, eda, 240, 1440, S.design_constants(), load_model(), T=np.float32)
    ref_t = {int(round((r + 30.0) * 1000)): i for i, r in enumerate(ref["t_start_s"])}
    cols = _cols()
    thr = d["logit_threshold"]
    out = {"windows_compared": 0, "max_abs": {"hr_mean_bpm": 0.0, "eda_slope_rel": 0.0, "scr_count_rel": 0.0, "logit": 0.0},
           "nan_pattern_mismatches": 0, "decision_mismatches": 0, "ambiguous": 0, "valid_windows": 0, "missing_reference": 0}
    for w in golden["windows"]:
        i = ref_t.get(w[cols["t_ms"]])
        if i is None:
            out["missing_reference"] += 1
            continue
        r = ref.iloc[i]
        out["windows_compared"] += 1
        for col, key, rk in (("hr", "hr_mean_bpm", "hr_mean"), ("slope", "eda_slope_rel", "eda_slope_rel"),
                             ("scr", "scr_count_rel", "scr_count_rel")):
            a, b = _num(w[cols[col]]), float(r[rk])
            if math.isnan(a) != math.isnan(b):
                out["nan_pattern_mismatches"] += 1
            elif not math.isnan(a):
                out["max_abs"][key] = max(out["max_abs"][key], abs(a - b))
        z = _num(w[cols["z"]])
        if not math.isnan(z):
            out["max_abs"]["logit"] = max(out["max_abs"]["logit"], abs(z - float(r["z"])))
        if w[cols["inference"]] == VALID:
            out["valid_windows"] += 1
            if abs(float(r["z"]) - thr) <= Z_TOL:
                out["ambiguous"] += 1
            elif w[cols["window_alert"]] != int(float(r["z"]) >= float(f32(thr))):
                out["decision_mismatches"] += 1
    out["pass"] = (out["windows_compared"] > 0 and out["missing_reference"] == 0 and out["nan_pattern_mismatches"] == 0
                   and out["decision_mismatches"] == 0 and out["valid_windows"] > 0
                   and all(out["max_abs"][k] <= TOLERANCES[k] for k in out["max_abs"]))
    return out


def verify_host(d: dict, records: list) -> tuple:
    """Host run vs the Python expectations. Returns (golden, report, failures)."""
    P = load_parser()
    ref_like = {"model_vectors": d["model_vectors"], "gate_cases": d["gate_cases"], "alert_seqs": d["alert_seqs"],
                "cal_cases": d["cal_cases"], "tolerances": TOLERANCES, "logit_threshold": d["logit_threshold"]}
    fails = []
    for name, res in (("model_parity", P.eval_model_parity(records, ref_like)), ("gate_cases", P.eval_gate_cases(records, ref_like)),
                      ("alert_seqs", P.eval_alert_seqs(records, ref_like)), ("cal_cases", P.eval_cal_cases(records, ref_like))):
        if res["status"] != "PASS":
            fails.append(f"{name}: {res['status']} {res.get('details', '')}")
    golden = P.extract_e2e(records)
    by_name = {sc["name"]: g for sc, g in zip(d["scenarios"], golden["scenarios"])}
    report = {"design": {}, "grid_parity": None}
    for sc, g in zip(d["scenarios"][:d["n_e2e"]], golden["scenarios"]):
        f = check_design(sc, g, by_name)
        report["design"][sc["name"]] = f or "PASS"
        fails += [f"{sc['name']}: {x}" for x in f]
    gp = check_grid_parity(d["scenarios"][0], golden["scenarios"][0], d)
    report["grid_parity"] = gp
    if not gp["pass"]:
        fails.append(f"grid_reference parity vs stream_ref: {gp}")
    return golden, report, fails


def telemetry_fixtures(exe: Path) -> dict:
    out = {}
    for name, idx in (("nominal_session", 1), ("signal_loss_during_alert", 5), ("calibration_rejected", 3)):
        P = load_parser()
        recs, _ = P.parse_lines(run_host(exe, "telemetry", str(idx)))
        lines = [json.dumps(r["tm"], separators=(",", ":")) for r in recs if r["type"] == "telemetry"]
        out[name] = "\n".join(lines) + "\n"
    return out


def dump_reference(ref: dict) -> str:
    """Deterministic, diff-friendly layout: one line per list item for the long lists, compact JSON inside."""
    c = lambda v: json.dumps(v, separators=(",", ":"))
    out = ["{"]
    keys = list(ref)
    for n, k in enumerate(keys):
        v, end = ref[k], "," if n < len(keys) - 1 else ""
        if isinstance(v, list) and v and isinstance(v[0], dict):
            out.append(f" {c(k)}:[")
            out += [f"  {c(x)}" + ("," if i < len(v) - 1 else "") for i, x in enumerate(v)]
            out.append(" ]" + end)
        elif k == "e2e_host_golden":
            out.append(f" {c(k)}:{{\"columns\":{c(v['columns'])},\"indices\":{c(v['indices'])},\"scenarios\":[")
            for i, g in enumerate(v["scenarios"]):
                out.append(f"  {{\"summary\":{c(g['summary'])},\"windows\":[")
                out += [f"   {c(w)}" + ("," if j < len(g["windows"]) - 1 else "") for j, w in enumerate(g["windows"])]
                out.append("  ]}" + ("," if i < len(v["scenarios"]) - 1 else ""))
            out.append(" ]}" + end)
        else:
            out.append(f" {c(k)}:{c(v)}{end}")
    out.append("}")
    text = "\n".join(out) + "\n"
    assert json.loads(text) == json.loads(json.dumps(ref))
    return text


def generate(write: bool) -> dict:
    d = make_inputs()
    header = render_header(d)
    problems = []
    if write:
        HEADER.write_text(header, encoding="utf-8", newline="\n")
    elif HEADER.read_text(encoding="utf-8") != header:
        problems.append(f"{HEADER.name} is not up to date")
        return {"problems": problems}
    exe = build_host()
    P = load_parser()
    recs, stats = P.parse_lines(run_host(exe, "all"))
    if stats["malformed"] or stats["crc_errors"]:
        problems.append(f"host output malformed: {stats}")
    golden, report, fails = verify_host(d, recs)
    problems += fails
    ref = _jsonable(dict(d, schema="auralis.device-reference", version=1, synthetic=True,
                         generated_by="software/ml-models/wesad_edge_model/src/device_reference_vectors.py",
                         note="Synthetic reference for device verification. Not evidence about sensors or physiology.",
                         e2e_host_golden=golden, host_checks=report))
    text = dump_reference(ref)
    fixtures = telemetry_fixtures(exe)
    if write and not problems:
        REFERENCE.parent.mkdir(parents=True, exist_ok=True)
        REFERENCE.write_text(text, encoding="utf-8", newline="\n")
        FIXTURES.mkdir(parents=True, exist_ok=True)
        for name, body in fixtures.items():
            (FIXTURES / f"{name}.jsonl").write_text(body, encoding="utf-8", newline="\n")
    elif not write:
        committed = json.loads(REFERENCE.read_text(encoding="utf-8"))
        for k in d:
            if json.dumps(_jsonable(d[k]), sort_keys=True) != json.dumps(committed.get(k), sort_keys=True):
                problems.append(f"reference JSON field {k} differs from the regenerated inputs")
        cmp = P.compare_e2e(golden, committed["e2e_host_golden"], committed["scenarios"][:N_E2E], TOLERANCES,
                            committed["logit_threshold"])
        if cmp["status"] != "PASS":
            problems.append(f"host-golden e2e differs from the committed reference: {cmp['details']}")
        for name, body in fixtures.items():
            p = FIXTURES / f"{name}.jsonl"
            if not p.exists() or p.read_text(encoding="utf-8") != body:
                problems.append(f"telemetry fixture {p.name} is not up to date")
    return {"problems": problems, "report": report, "digest": d["digest"], "n_records": len(recs)}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--write", action="store_true")
    g.add_argument("--check", action="store_true")
    a = ap.parse_args()
    r = generate(write=a.write)
    for p in r["problems"]:
        print("PROBLEM:", p)
    if "report" in r:
        print(json.dumps({"digest": r["digest"], "records": r["n_records"], "grid_parity": r["report"]["grid_parity"]}, indent=1))
    print("RESULT:", "PASS" if not r["problems"] else "FAIL")
    return 0 if not r["problems"] else 1


if __name__ == "__main__":
    sys.exit(main())
