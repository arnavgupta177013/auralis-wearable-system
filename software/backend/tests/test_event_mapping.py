"""EVENT records: every kind and every code the reference decoder produces maps to the canonical DeviceEvent.

The reference decoder (auralis_ble.protocol.decode_event) is the source of the field names and code tables; the
mapping must accept every value it can produce for a known kind and must refuse unknown kinds. Bodies are synthetic.
"""

from __future__ import annotations

import pytest
from auralis_ble import protocol as P
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

import _wire as W
from auralis_backend.ble.mapping import to_device_event
from auralis_backend.domain.events import DeviceEvent

KIND = {name: code for code, name in enumerate(P.EVENT_NAMES)}


def _decode(kind: str, *, a: int = 0, b: int = 0, detail: int = 0, seq: int = 7, t_ms: int = 123_456) -> dict:
    return P.decode_event(W.event_body(seq=seq, kind=KIND[kind], a=a, b=b, detail=detail, t_ms=t_ms))


def _map(d: dict) -> dict:
    ev = to_device_event(d)
    assert isinstance(ev, DeviceEvent)
    assert ev.event_seq == d["event_seq"]
    assert ev.event_device_ms == d["event_t_ms"]
    return ev.payload.model_dump()


def test_every_known_event_kind_has_a_mapping_case() -> None:
    covered = {"reliability_state", "alert_state", "faults", "calibration", "calibration_invalidated"}
    covered |= {"power_interlock", "button", "actuator_fault"}
    assert covered == set(P.EVENT_NAMES) - {"invalid"}


@pytest.mark.parametrize("a", range(len(P.REL_STATE)))
@pytest.mark.parametrize("b", [0, len(P.REL_STATE) - 1])
def test_reliability_state_transitions(a: int, b: int) -> None:
    d = _decode("reliability_state", a=a, b=b)
    assert _map(d) == {"kind": "reliability_state", "from_state": P.REL_STATE[a], "to_state": P.REL_STATE[b]}


@pytest.mark.parametrize("a", range(len(P.AM_STATE)))
def test_alert_state_transitions(a: int) -> None:
    d = _decode("alert_state", a=a, b=(a + 1) % len(P.AM_STATE))
    assert _map(d) == {"kind": "alert_state", "from_state": d["from"], "to_state": d["to"]}


def test_faults_raised_and_cleared() -> None:
    old, new = 0b0000_0011, 0b1000_0001  # ppg_sensor kept, eda_sensor cleared, power_interlock raised
    d = _decode("faults", detail=(old << 16) | new)
    assert _map(d) == {
        "kind": "faults",
        "raised": ["power_interlock"],
        "cleared": ["eda_sensor"],
        "faults": ["ppg_sensor", "power_interlock"],
    }


@pytest.mark.parametrize("a", range(len(P.CAL_OUTCOME)))
def test_calibration_outcomes(a: int) -> None:
    d = _decode("calibration", a=a, detail=0b11 | (1 << 16))
    assert _map(d) == {
        "kind": "calibration",
        "outcome": P.CAL_OUTCOME[a],
        "flags": ["sigma_invalid", "eda_flat", "warn_sigma_outside_wesad"],
    }


@pytest.mark.parametrize("a", range(len(P.INVALIDATION)))
def test_calibration_invalidation_reasons(a: int) -> None:
    assert _map(_decode("calibration_invalidated", a=a)) == {
        "kind": "calibration_invalidated",
        "reason": P.INVALIDATION[a],
    }


@pytest.mark.parametrize("active", [0, 1])
def test_power_interlock(active: int) -> None:
    d = _decode("power_interlock", a=active, detail=0b100010)  # usb_present, battery_low
    assert _map(d) == {"kind": "power_interlock", "active": bool(active), "reasons": ["usb_present", "battery_low"]}


@pytest.mark.parametrize(("a", "press"), [(1, True), (0, False)])
def test_button_marker_has_no_command_semantics(a: int, press: bool) -> None:
    d = _decode("button", a=a, detail=42)
    assert _map(d) == {"kind": "button", "press": press, "button_seq": 42, "semantics": "generic_marker_no_command"}


@pytest.mark.parametrize("a", range(len(P.ACT_FAULT)))
def test_actuator_faults(a: int) -> None:
    assert _map(_decode("actuator_fault", a=a)) == {"kind": "actuator_fault", "fault": P.ACT_FAULT[a]}


@pytest.mark.parametrize("kind_code", [0, len(P.EVENT_NAMES), 255])
def test_invalid_and_unknown_kinds_are_refused(kind_code: int) -> None:
    d = P.decode_event(W.event_body(seq=1, kind=kind_code))
    with pytest.raises(ValidationError):
        to_device_event(d)


@given(
    kind=st.sampled_from(["faults", "calibration", "power_interlock"]),
    detail=st.integers(min_value=0, max_value=0xFFFFFFFF),
    seq=st.integers(min_value=0, max_value=0xFFFFFFFF),
    t_ms=st.integers(min_value=0, max_value=0xFFFFFFFF),
)
def test_bit_set_events_map_whatever_bits_the_decoder_reports(kind: str, detail: int, seq: int, t_ms: int) -> None:
    """Undefined bits are reported by the decoder as 'bitN' and kept: nothing the firmware sends is dropped."""
    d = _decode(kind, detail=detail, seq=seq, t_ms=t_ms, a=1)
    payload = _map(d)
    for key, decoded in {"faults": "faults", "flags": "flags", "reasons": "interlock"}.items():
        if key in payload:
            assert payload[key] == d[decoded]
