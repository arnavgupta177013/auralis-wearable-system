"""The DEVICE_STATUS hardware rules: interlock, EDA excitation, actuator and indicator permissions.

No telemetry fixture carries a ``hardware`` block, so the bases here are golden DEVICE_STATUS vectors decoded by the
reference client (one restated to be coherent, see ``_coherent_devkit``). The battery-measuring P4 base comes from the
byte-exact protocol 1.2 vectors (retired as-designed P4, firmware 0.6.0): no current board measures its battery, and
the rules for such records must keep holding for earlier logs. The as-built bases (no battery divider) are current.
Each targeted case breaks one rule and requires that the domain model names that rule and that the firmware's
reference validator also refuses the record; the property test requires the two to agree on random hardware
mutations in both directions.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest
from auralis_ble import protocol as P
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

import _wire as W
from auralis_backend.ble.mapping import device_status_from_serial
from test_domain_contracts import _set, domain_accepts_status, reference_accepts_status

VECTORS = W.load_vectors()


def _serial(name: str, vectors: dict[str, dict[str, Any]] = VECTORS) -> dict[str, Any]:
    m = P.parse_message(bytes.fromhex(vectors[name]["hex"]))
    return P.to_device_status(m, P.decode(m), 0)


def _coherent_devkit() -> dict[str, Any]:
    """The latched-fault vector reports ``startup`` beside a latched reset; restate it as ``latched_fault``."""
    r = _serial("status_faults_latched")
    r["reliability"]["state"] = "latched_fault"
    return r


P4, INTERLOCK, AS_BUILT, DEVKIT = (
    "p4_v1_2_calibrating",
    "status_power_interlock",
    "status_battery_not_fitted",
    "devkit_latched_fault",
)
BASES = {
    P4: _serial("status_calibrating", W.load_vectors(W.VECTORS_V1_2)),
    INTERLOCK: _serial(INTERLOCK),
    AS_BUILT: _serial(AS_BUILT),
    DEVKIT: _coherent_devkit(),
}


def test_bases_carry_hardware_and_are_accepted_by_both():
    assert {b["hardware"]["board"] for b in BASES.values()} == {
        "xiao_esp32c3_p4",
        "xiao_esp32c3_p4_as_built",
        "esp32_devkit",
    }
    assert BASES[INTERLOCK]["hardware"]["power"]["interlock_active"] is True
    for name in (INTERLOCK, AS_BUILT):
        pw = BASES[name]["hardware"]["power"]
        assert (pw["battery_state"], pw["battery_mv"], pw["interlock_active"]) == ("not_fitted", None, True)
        assert "battery_not_fitted" in pw["interlock"]
    for name, r in BASES.items():
        assert reference_accepts_status(r), name
        assert domain_accepts_status(r), name


@pytest.mark.parametrize("name", ["status_faults_latched", "status_maximum_size"])
def test_codec_extreme_vectors_are_refused_by_both_as_records(name):
    """These vectors exercise the decoder's field ranges; as status records their states contradict each other."""
    r = _serial(name)
    assert not reference_accepts_status(r)
    assert not domain_accepts_status(r)


CASES = [
    (P4, {"hardware.power.interlock_raw": 1 << 7}, "interlock_raw has unknown bits"),
    (P4, {"hardware.power.interlock": ["usb_present"]}, "interlock does not equal the bits of interlock_raw"),
    (P4, {"hardware.power.interlock_active": True}, "interlock_active inconsistent with the power_interlock fault"),
    (INTERLOCK, {"hardware.eda.excitation": "wrist"}, "EDA excited while the power interlock is active"),
    (INTERLOCK, {"alert.actuator_commanded": True}, "actuator commanded while the power interlock is active"),
    (INTERLOCK, {"reliability.state": "monitoring_ready"}, "monitoring_ready while the power interlock is active"),
    (INTERLOCK, {"alert.inhibit": []}, "power interlock active without the power_interlock alert inhibit"),
    (P4, {"hardware.power.battery_mv": None}, "battery_mv must be null exactly when"),
    (P4, {"hardware.power.sensed": False}, "power.sensed inconsistent with usb"),
    (
        P4,
        {"hardware.power.sensed": False, "hardware.power.usb": "not_sensed"},
        "power.sensed inconsistent with battery_state",
    ),
    (
        AS_BUILT,
        {"hardware.board": "xiao_esp32c3_p4"},
        "battery_state not_fitted must be reported exactly by the boards",
    ),
    (
        AS_BUILT,
        {"hardware.power.interlock": [], "hardware.power.interlock_raw": 0},
        "battery_not_fitted interlock reason inconsistent with battery_state",
    ),
    (
        AS_BUILT,
        {"hardware.power.interlock": ["battery_unknown", "battery_not_fitted"], "hardware.power.interlock_raw": 0x50},
        "a board without a battery divider reported a battery reading failure",
    ),
    (
        AS_BUILT,
        {"hardware.power.interlock_active": False},
        "power interlock released without a battery measurement outside the bench configuration",
    ),
    (P4, {"hardware.permissions.bench_only": True}, "bench_only configuration in a build that is not diagnostic"),
    (P4, {"hardware.permissions.power_sense": False}, "EDA excitation permitted without power sensing"),
    (DEVKIT, {"hardware.permissions.finger_eda": True}, "finger EDA permitted without EDA excitation"),
    (P4, {"hardware.eda.topology": "fixed_divider"}, "EDA topology and excitation state disagree"),
    (P4, {"hardware.permissions.eda_excitation": False}, "EDA excited without the eda_excitation permission"),
    (P4, {"hardware.eda.excitation": "finger"}, "finger EDA excited without the finger_eda permission"),
    (P4, {"hardware.eda.excitation_fault": "gpio_error"}, "excitation fault without idle excitation"),
    (DEVKIT, {"hardware.eda.finger": "not_permitted"}, "finger channel reported on the fixed-divider board"),
    (P4, {"hardware.actuator.backend": "none"}, "actuator configured without a backend"),
    (DEVKIT, {"alert.actuator_commanded": True}, "actuator commanded but not configured"),
    (DEVKIT, {"hardware.permissions.motor": True}, "motor permission without the PWM backend"),
    (DEVKIT, {"hardware.status_led": "ready"}, "status LED pattern reported without the status_led permission"),
]


@pytest.mark.parametrize(("base", "changes", "rule"), CASES, ids=[c[2] for c in CASES])
def test_each_hardware_rule_is_enforced_and_agrees_with_the_reference(base, changes, rule):
    r = copy.deepcopy(BASES[base])
    for path, value in changes.items():
        _set(r, path, value)
    with pytest.raises(ValidationError) as caught:
        device_status_from_serial(r)
    assert rule in str(caught.value)
    assert not reference_accepts_status(r)


def test_every_hardware_rule_has_a_targeted_case():
    """A rule added to the domain without a case here would be enforced by nothing but the property test."""
    source = (W.REPO / "software/backend/src/auralis_backend/domain/device_status.py").read_text(encoding="utf-8")
    body = source.split("def _battery_capability_violations", 1)[1]  # battery rules, then the other hardware rules
    assert body.count("err.append(") == len(CASES)


HARDWARE_MUTATIONS = st.lists(
    st.one_of(
        st.tuples(st.just("hardware.power.interlock_active"), st.booleans()),
        st.tuples(st.just("hardware.power.interlock_raw"), st.integers(0, 1 << 8)),
        st.tuples(st.just("hardware.power.battery_mv"), st.one_of(st.none(), st.integers(2800, 4300))),
        st.tuples(
            st.just("hardware.power.battery_state"),
            st.sampled_from(["not_sensed", "unknown", "ok", "low", "not_fitted"]),
        ),
        st.tuples(
            st.just("hardware.board"), st.sampled_from(["esp32_devkit", "xiao_esp32c3_p4", "xiao_esp32c3_p4_as_built"])
        ),
        st.tuples(st.just("hardware.power.usb"), st.sampled_from(["not_sensed", "unknown", "absent", "present"])),
        st.tuples(st.just("hardware.power.sensed"), st.booleans()),
        st.tuples(st.just("hardware.permissions.eda_excitation"), st.booleans()),
        st.tuples(st.just("hardware.permissions.finger_eda"), st.booleans()),
        st.tuples(st.just("hardware.permissions.power_sense"), st.booleans()),
        st.tuples(st.just("hardware.permissions.bench_only"), st.booleans()),
        st.tuples(st.just("hardware.permissions.motor"), st.booleans()),
        st.tuples(st.just("hardware.permissions.status_led"), st.booleans()),
        st.tuples(st.just("hardware.eda.topology"), st.sampled_from(["fixed_divider", "switched"])),
        st.tuples(st.just("hardware.eda.excitation"), st.sampled_from(["not_present", "idle", "wrist", "finger"])),
        st.tuples(st.just("hardware.eda.excitation_fault"), st.sampled_from(["none", "gpio_error"])),
        st.tuples(st.just("hardware.actuator.backend"), st.sampled_from(["none", "gpio", "pwm"])),
        st.tuples(st.just("hardware.actuator.configured"), st.booleans()),
        st.tuples(st.just("hardware.status_led"), st.sampled_from(["not_configured", "off", "ready"])),
        st.tuples(st.just("alert.actuator_commanded"), st.booleans()),
        st.tuples(st.just("build"), st.sampled_from(["normal", "diagnostic"])),
    ),
    min_size=1,
    max_size=3,
)

VERDICTS: dict[bool, int] = {True: 0, False: 0}


@settings(max_examples=600, deadline=None)
@given(base=st.sampled_from(sorted(BASES)), mutations=HARDWARE_MUTATIONS)
def test_property_domain_and_reference_agree_on_hardware_mutations(base, mutations):
    r = copy.deepcopy(BASES[base])
    for path, value in mutations:
        _set(r, path, value)
    verdict = reference_accepts_status(r)
    VERDICTS[verdict] += 1
    assert domain_accepts_status(r) == verdict, mutations


def test_hardware_property_exercised_both_verdicts():
    """Runs after the property test in file order; an all-reject run would prove nothing about agreement."""
    if sum(VERDICTS.values()) == 0:
        pytest.skip("property test not run in this selection")
    assert VERDICTS[True] > 0
    assert VERDICTS[False] > 0
