"""Domain models agree with the repository's telemetry contract validator (firmware/esp32/tools/telemetry_contract.py).

The validator is the reference for telemetry v1 and device_status v1; the domain models restate its rules so the
gateway can enforce them on every admitted record. These tests check the two agree on every fixture record and on
generated mutations of them, and that the domain adds exactly one rule: the frozen Model D operating point.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import math
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

import _wire as W
from auralis_backend import model_d
from auralis_backend.ble.mapping import device_status_from_serial, inference_window_from_serial
from auralis_backend.domain import device_status as D
from auralis_backend.domain.telemetry import REASON_NAMES as DOMAIN_REASONS
from auralis_backend.domain.telemetry import Features, InferenceWindow, Score

FIXTURES = W.REPO / "documentation" / "system-architecture" / "telemetry" / "fixtures"


def _load_validator() -> ModuleType:
    path = W.REPO / "firmware" / "esp32" / "tools" / "telemetry_contract.py"
    spec = importlib.util.spec_from_file_location("telemetry_contract_reference", path)
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


TC = _load_validator()
SCHEMA, REASON_NAMES = TC.load_contract()
STATUS_SCHEMA = TC.load_status_schema()


def _records(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


TELEMETRY = [r for p in sorted(FIXTURES.glob("*.jsonl")) for r in _records(p)]
STATUS = [r for p in sorted((FIXTURES / "device_status").glob("*.jsonl")) for r in _records(p)]


def reference_accepts_telemetry(r: dict[str, Any]) -> bool:
    return not TC.check_schema(r, SCHEMA, SCHEMA) and not TC.check_rules(r, REASON_NAMES)


def reference_accepts_status(r: dict[str, Any]) -> bool:
    return not TC.check_schema(r, STATUS_SCHEMA, STATUS_SCHEMA) and not TC.check_status_rules(r, STATUS_SCHEMA)


def domain_accepts_telemetry(r: dict[str, Any]) -> bool:
    try:
        inference_window_from_serial(r)
    except ValidationError:
        return False
    return True


def domain_accepts_status(r: dict[str, Any]) -> bool:
    try:
        device_status_from_serial(r)
    except ValidationError:
        return False
    return True


# ----------------------------------------------------------------------------------------------- fixtures
def test_fixture_corpus_is_present():
    assert len(TELEMETRY) == 333  # calibration_rejected 79 + nominal_session 127 + signal_loss_during_alert 127
    assert len(STATUS) > 0


def test_every_telemetry_fixture_is_accepted_by_both():
    assert all(reference_accepts_telemetry(r) for r in TELEMETRY)
    rejected = [r["seq"] for r in TELEMETRY if not domain_accepts_telemetry(r)]
    assert rejected == []


def test_every_status_fixture_is_accepted_by_both():
    assert all(reference_accepts_status(r) for r in STATUS)
    rejected = [r["seq"] for r in STATUS if not domain_accepts_status(r)]
    assert rejected == []


def test_reference_reason_names_equal_the_domain_table():
    assert list(DOMAIN_REASONS) == REASON_NAMES


def test_reference_status_bit_tables_equal_the_domain_tables():
    props = STATUS_SCHEMA["properties"]
    assert list(D.FAULT_NAMES) == props["reliability"]["properties"]["faults"]["items"]["enum"]
    assert list(D.INHIBIT_NAMES) == props["alert"]["properties"]["inhibit"]["items"]["enum"]
    hw = props["hardware"]["properties"]["power"]["properties"]["interlock"]["items"]["enum"]
    assert list(D.INTERLOCK_NAMES) == hw
    assert TC.AM_PERMISSION_MASK == D.ALERT_PERMISSION_MASK


# -------------------------------------------------------------------------------------- mutation agreement
VALID = [r for r in TELEMETRY if r["inference"]["state"] == "valid"]
NOT_VALID = [r for r in TELEMETRY if r["inference"]["state"] != "valid"]


def _set(r: dict[str, Any], path: str, value: Any) -> None:
    *head, last = path.split(".")
    for k in head:
        r = r[k]
    r[last] = value


TELEMETRY_MUTATIONS = st.lists(
    st.one_of(
        st.tuples(st.just("inference.state"), st.sampled_from(["not_ready", "withheld", "valid"])),
        st.tuples(st.just("score.logit"), st.one_of(st.none(), st.floats(-5, 5))),
        st.tuples(st.just("decision.window_alert"), st.sampled_from([None, True, False])),
        st.tuples(st.just("decision.smoothed_alert"), st.sampled_from([None, True, False])),
        st.tuples(st.just("alert.actuator_requested"), st.booleans()),
        st.tuples(st.just("alert.state"), st.sampled_from(["none", "active", "suspended_signal_loss"])),
        st.tuples(st.just("inference.reasons_raw"), st.integers(0, 1 << 20)),
        st.tuples(st.just("inference.reasons"), st.sampled_from([[], ["ppg_contact"], ["not_calibrated"]])),
        st.tuples(st.just("calibration.flags_raw"), st.integers(0, 1 << 12)),
        st.tuples(st.just("calibration.state"), st.sampled_from(["none", "in_progress", "valid", "rejected"])),
        st.tuples(st.just("phase"), st.sampled_from(["wait_signal", "warmup", "calibrating", "running"])),
        st.tuples(st.just("health.windows_total"), st.integers(0, 500)),
    ),
    min_size=1,
    max_size=4,
)


@settings(max_examples=600, deadline=None)
@given(base=st.sampled_from(VALID + NOT_VALID[:40]), mutations=TELEMETRY_MUTATIONS)
def test_property_domain_and_reference_agree_on_telemetry_mutations(base, mutations):
    r = copy.deepcopy(base)
    for path, value in mutations:
        _set(r, path, value)
    assert domain_accepts_telemetry(r) == reference_accepts_telemetry(r), mutations


STATUS_MUTATIONS = st.lists(
    st.one_of(
        st.tuples(st.just("reliability.inference_eligible"), st.booleans()),
        st.tuples(st.just("reliability.faults_raw"), st.integers(0, 1 << 16)),
        st.tuples(st.just("alert.inhibit_raw"), st.integers(0, 1 << 12)),
        st.tuples(st.just("alert.actuator_permitted"), st.booleans()),
        st.tuples(st.just("alert.actuator_commanded"), st.booleans()),
        st.tuples(st.just("alert.policy_output"), st.booleans()),
        st.tuples(st.just("alert.cooldown_remaining_ms"), st.one_of(st.none(), st.integers(0, 60_000))),
        st.tuples(st.just("reset.latched"), st.booleans()),
        st.tuples(st.just("calibration.progress_permille"), st.one_of(st.none(), st.integers(-5, 1200))),
        st.tuples(st.just("calibration.warmup_permille"), st.integers(-5, 1200)),
        st.tuples(st.just("calibration.valid"), st.booleans()),
        st.tuples(st.just("watchdog.timeout_s"), st.one_of(st.none(), st.integers(1, 30))),
        st.tuples(st.just("motion_quality"), st.sampled_from(["unvalidated", "unavailable"])),
        st.tuples(st.just("build"), st.sampled_from(["normal", "diagnostic", "host"])),
    ),
    min_size=1,
    max_size=3,
)


@settings(max_examples=600, deadline=None)
@given(base=st.sampled_from(STATUS), mutations=STATUS_MUTATIONS)
def test_property_domain_and_reference_agree_on_status_mutations(base, mutations):
    r = copy.deepcopy(base)
    for path, value in mutations:
        _set(r, path, value)
    assert domain_accepts_status(r) == reference_accepts_status(r), mutations


# ---------------------------------------------------------------------------------------- domain semantics
def test_operating_point_is_the_one_rule_the_domain_adds():
    r = copy.deepcopy(VALID[0])
    r["score"]["threshold"] = 0.25
    assert reference_accepts_telemetry(r)
    assert not domain_accepts_telemetry(r)


def test_printed_operating_point_is_the_same_float32_value():
    assert model_d.f32(0.0643876046) == model_d.LOGIT_THRESHOLD_OP1_F32
    assert model_d.f32(0.0643877) != model_d.LOGIT_THRESHOLD_OP1_F32


def test_missing_values_stay_null_and_never_become_zero():
    nulls = next(r for r in NOT_VALID if r["features"]["hr_mean_bpm"] is None)
    w = inference_window_from_serial(nulls)
    dumped = w.model_dump(mode="json")
    assert dumped["features"]["hr_mean_bpm"] is None
    assert dumped["score"]["logit"] is None
    assert dumped["decision"] == {"window_alert": None, "smoothed_alert": None}


def test_withheld_window_is_not_a_negative_decision():
    withheld = next(r for r in TELEMETRY if r["inference"]["state"] == "withheld")
    w = inference_window_from_serial(withheld)
    assert w.decision.window_alert is None
    assert w.inference.reasons
    forced = copy.deepcopy(withheld)
    forced["decision"]["window_alert"] = False
    assert not domain_accepts_telemetry(forced)


def test_score_is_an_uncalibrated_logit_not_a_probability():
    with pytest.raises(ValidationError):
        Score(logit=0.1, threshold=model_d.LOGIT_THRESHOLD_OP1, kind="probability")
    schema = Score.model_json_schema()
    assert schema["properties"]["kind"]["const"] == "uncalibrated_logit"


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_non_finite_numbers_are_rejected(bad):
    with pytest.raises(ValidationError):
        Features(hr_mean_bpm=bad, eda_slope_rel=None, scr_count_rel=None)


def test_unknown_fields_are_rejected_and_models_are_immutable():
    r = copy.deepcopy(VALID[0])
    r["features"]["probability"] = 0.9
    assert not domain_accepts_telemetry(r)
    w = inference_window_from_serial(VALID[0])
    with pytest.raises(ValidationError):
        w.phase = "warmup"  # type: ignore[misc]


def test_inference_window_has_no_envelope_fields():
    fields = set(InferenceWindow.model_fields)
    assert {"schema", "v", "provenance", "seq", "t_ms"}.isdisjoint(fields)
    assert {"device_seq", "window_end_device_ms"} <= fields
