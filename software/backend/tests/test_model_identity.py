"""auralis_backend.model_d restates the frozen Model D identity. Recompute every value from the frozen artifacts.

The digest is recomputed independently here (FNV-1a over the float32 constants and the window contract, the
algorithm of firmware_identity.h and src/device_reference_vectors.py). The research package is not imported, so
running these tests writes nothing into the research workspace.
"""

from __future__ import annotations

import json
import re
import struct

import _wire as W
from auralis_backend import model_d

MODEL_JSON = W.REPO / "software" / "ml-models" / "wesad_edge_model" / "models" / "stress_lr_D_w30.json"
DEVICE_REFERENCE = W.REPO / "firmware" / "esp32" / "verification" / "device_reference_v1.json"
FIRMWARE_DIR = W.REPO / "firmware" / "esp32" / "auralis_model_d"


def _fnv1a(data: bytes, h: int = 2166136261) -> int:
    for b in data:
        h = ((h ^ b) * 16777619) & 0xFFFFFFFF
    return h


def _f32_bits(x: float) -> int:
    return int(struct.unpack("<I", struct.pack("<f", x))[0])


def _digest(m: dict) -> str:
    h = 2166136261
    for v in [*m["weights_folded"], m["bias_folded"], *m["imputer_medians"], m["logit_threshold_op1"]]:
        h = _fnv1a(_f32_bits(float(v)).to_bytes(4, "little"), h)
    ints = [
        len(m["feature_order"]),
        m["window_s"],
        m["step_s"],
        m["input_rates_hz"]["BVP"],
        m["input_rates_hz"]["EDA"],
        m["smoothing"]["m"],
        m["smoothing"]["n"],
        m["calibration"]["duration_s"],
    ]
    for v in ints:
        h = _fnv1a(int(v).to_bytes(4, "little"), h)
    return f"{_fnv1a(','.join(m['feature_order']).encode('ascii'), h):08x}"


FROZEN = json.loads(MODEL_JSON.read_text(encoding="utf-8"))


def test_digest_recomputed_from_the_frozen_model():
    assert _digest(FROZEN) == model_d.MODEL_DIGEST


def test_digest_matches_the_device_reference_vectors():
    ref = json.loads(DEVICE_REFERENCE.read_text(encoding="utf-8"))
    assert ref["model_digest"] == model_d.MODEL_DIGEST
    assert ref["logit_threshold"] == model_d.LOGIT_THRESHOLD_OP1


def test_identity_constants_equal_the_frozen_model():
    assert FROZEN["config"] == model_d.MODEL_CONFIG
    assert FROZEN["feature_spec_version"] == model_d.FEATURE_SPEC_VERSION
    assert tuple(FROZEN["feature_order"]) == model_d.FEATURE_ORDER
    assert FROZEN["window_s"] == model_d.WINDOW_S
    assert FROZEN["step_s"] == model_d.STEP_S
    assert FROZEN["calibration"]["duration_s"] == model_d.CALIBRATION_DURATION_S
    assert FROZEN["logit_threshold_op1"] == model_d.LOGIT_THRESHOLD_OP1
    assert (FROZEN["smoothing"]["m"], FROZEN["smoothing"]["n"]) == (model_d.SMOOTHING_M, model_d.SMOOTHING_N)


def test_firmware_model_header_declares_the_same_identity():
    """The frozen model header compiled into the firmware (read, never modified)."""
    header = (FIRMWARE_DIR / "stress_lr_D_w30.h").read_text(encoding="utf-8")

    def define(name: str) -> str:
        m = re.search(rf"^#define {name}\s+(\S+)", header, re.MULTILINE)
        assert m, name
        return m[1].strip('"')

    assert define("AURALIS_MODEL_CONFIG") == model_d.MODEL_CONFIG
    assert define("AURALIS_FEATURE_SPEC_VERSION") == model_d.FEATURE_SPEC_VERSION
    assert int(define("AURALIS_WINDOW_S")) == model_d.WINDOW_S
    assert int(define("AURALIS_STEP_S")) == model_d.STEP_S
    assert int(define("AURALIS_CAL_DURATION_S")) == model_d.CALIBRATION_DURATION_S


def test_the_operating_point_round_trips_through_float32():
    assert model_d.f32(W.OP1_THRESHOLD) == model_d.LOGIT_THRESHOLD_OP1_F32
    assert model_d.f32(model_d.LOGIT_THRESHOLD_OP1_F32) == model_d.LOGIT_THRESHOLD_OP1_F32
    assert model_d.SCORE_KIND == "uncalibrated_logit"
