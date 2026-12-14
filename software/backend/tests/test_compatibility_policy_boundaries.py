"""Boundaries of the compatibility policy: the retired identity codes 2 and 3, and the opt-in newer-minor policy.

* Code 2 (``xiao_esp32c3_revc`` / ``rev_c``) is the retired provisional perfboard profile. Its records stay decodable
  as what they are (historical interpretation is unchanged), but live admission refuses them, and nothing maps them
  to the P4 perfboard or to the future custom PCB, which has no identity code yet.
* Code 3 (``xiao_esp32c3_p1`` / ``perfboard_p1``) is the retired P1 perfboard, superseded by P4 (code 4). The same
  rule applies: decodable as what it is, refused at admission, never relabelled as P4.
* ``allow_newer_minor`` admits a newer minor only through the known 1.2 layouts. A record that carries a value the
  gateway cannot interpret is refused, never guessed; every admitted record keeps its true protocol minor.
"""

from __future__ import annotations

from auralis_ble import protocol as P

import _wire as W
from _harness import new_harness
from auralis_backend.ble.compatibility import (
    IDENTITY_PAIRS,
    KNOWN_PROTOCOL_MINORS,
    CompatibilityPolicy,
    Finding,
    HardwareLine,
    TransportKind,
    assess_device_info,
)
from auralis_backend.ble.gate import ConnectionState, RejectionReason

RETIRED = {"board": 2, "hw_revision": 2}
RETIRED_P1 = {"board": 3, "hw_revision": 3, "pin_profile": "perfboard_p1_wiring_confirmed"}
NEWER = CompatibilityPolicy(minor_version_policy="allow_newer_minor")
INF_STATE_OFFSET = 14  # tm_seq 4 + window_index 4 + window_end 4 + phase 1 + cal_state 1 (decode_inference)


# ------------------------------------------------------------------------------------------------ code 2
def test_code_2_still_decodes_as_the_retired_profile() -> None:
    """Historical interpretation is untouched: the reference client's tables are what they were."""
    assert (P.BOARD[2], P.HW_REVISION[2]) == ("xiao_esp32c3_revc", "rev_c")
    d = P.decode(P.parse_message(W.Info(minor=0, **RETIRED).message()))
    assert (d["board"], d["hw_revision"]) == ("xiao_esp32c3_revc", "rev_c")


def test_code_2_is_refused_at_admission_and_never_classified_as_p4_or_a_future_board() -> None:
    for minor in KNOWN_PROTOCOL_MINORS:
        a = assess_device_info(W.Info(minor=minor, **RETIRED).message(), transport=TransportKind.PHYSICAL_BLE)
        assert not a.compatible
        assert Finding.RETIRED_HARDWARE_PROFILE in {f.code for f in a.rejections}
        assert a.hardware_line in (None, HardwareLine.RETIRED_REV_C_PROVISIONAL)
    # Only 1.0 defined code 2; no table maps it to the current line, and the future PCB has no member at all.
    assert ("xiao_esp32c3_revc", "rev_c") not in IDENTITY_PAIRS[1]
    assert ("xiao_esp32c3_revc", "rev_c") not in IDENTITY_PAIRS[2]
    assert ("xiao_esp32c3_revc", "rev_c") not in IDENTITY_PAIRS[3]
    assert IDENTITY_PAIRS[0][("xiao_esp32c3_revc", "rev_c")] is HardwareLine.RETIRED_REV_C_PROVISIONAL
    assert {line.value for line in HardwareLine} == {
        "perfboard_p4_as_built",
        "generic_xiao_esp32c3",
        "devkit_breadboard_v0_3",
        "retired_rev_c_provisional",
        "retired_perfboard_p1",
        "retired_perfboard_p4",
    }


def test_code_3_still_decodes_as_the_retired_p1_profile() -> None:
    assert (P.BOARD[3], P.HW_REVISION[3]) == ("xiao_esp32c3_p1", "perfboard_p1")
    d = P.decode(P.parse_message(W.Info(minor=1, **RETIRED_P1).message()))
    assert (d["board"], d["hw_revision"]) == ("xiao_esp32c3_p1", "perfboard_p1")


def test_code_3_is_refused_at_admission_and_never_classified_as_p4() -> None:
    for minor in KNOWN_PROTOCOL_MINORS:
        a = assess_device_info(W.Info(minor=minor, **RETIRED_P1).message(), transport=TransportKind.PHYSICAL_BLE)
        assert not a.compatible
        assert Finding.RETIRED_HARDWARE_PROFILE in {f.code for f in a.rejections}
        assert a.hardware_line is HardwareLine.RETIRED_PERFBOARD_P1
    assert ("xiao_esp32c3_p1", "perfboard_p1") not in IDENTITY_PAIRS[2]
    assert ("xiao_esp32c3_p1", "perfboard_p1") not in IDENTITY_PAIRS[3]
    assert HardwareLine.PERFBOARD_P4_AS_BUILT not in IDENTITY_PAIRS[1].values()


def test_code_4_still_decodes_as_the_retired_as_designed_p4() -> None:
    assert (P.BOARD[4], P.HW_REVISION[4]) == ("xiao_esp32c3_p4", "perfboard_p4")
    d = P.decode(P.parse_message(W.Info(minor=2, board=4, hw_revision=4).message()))
    assert (d["board"], d["hw_revision"]) == ("xiao_esp32c3_p4", "perfboard_p4")


def test_code_4_is_refused_at_admission_and_never_classified_as_as_built() -> None:
    """Firmware 0.6.0 (as-designed pin map) is refused in every minor, never mapped to the as-built line."""
    for minor in KNOWN_PROTOCOL_MINORS:
        info = W.Info(
            minor=minor, board=4, hw_revision=4, fw_version="0.6.0", pin_profile="perfboard_p4_wiring_confirmed"
        )
        a = assess_device_info(info.message(), transport=TransportKind.PHYSICAL_BLE)
        assert not a.compatible
        assert Finding.RETIRED_HARDWARE_PROFILE in {f.code for f in a.rejections}
        assert a.hardware_line is HardwareLine.RETIRED_PERFBOARD_P4
    assert ("xiao_esp32c3_p4", "perfboard_p4") not in IDENTITY_PAIRS[3]
    assert HardwareLine.PERFBOARD_P4_AS_BUILT not in IDENTITY_PAIRS[2].values()


def test_a_retired_p1_device_admits_nothing() -> None:
    h = new_harness()
    h.connect()
    h.read_info(W.Info(minor=1, fw_version="0.5.0", **RETIRED_P1))
    assert h.link.state is ConnectionState.INCOMPATIBLE
    r = h.send(P.T_INFERENCE, W.inference_body(seq=0), minor=1)
    assert r.admitted == []


def test_a_retired_device_admits_nothing() -> None:
    h = new_harness()
    h.connect()
    h.read_info(W.Info(minor=0, **RETIRED))
    assert h.link.state is ConnectionState.INCOMPATIBLE
    r = h.send(P.T_INFERENCE, W.inference_body(seq=0), minor=0)
    assert r.admitted == []


# ---------------------------------------------------------------------------------------- newer minor
def _newer_minor_stream():
    h = new_harness(policy=NEWER)
    h.connect()
    h.read_info(W.Info(minor=4, trailing=b"\x00\x00"))
    h.send(P.T_SESSION_START, W.session_start_body(), minor=4)
    assert h.link.state is ConnectionState.STREAMING
    return h


def test_newer_minor_records_keep_their_true_minor_and_the_warning() -> None:
    h = _newer_minor_stream()
    (rec,) = h.send(P.T_INFERENCE, W.inference_body(seq=0), minor=4).admitted
    assert rec.provenance.protocol_minor == 4
    report = h.link.compatibility
    assert Finding.NEWER_MINOR_VERSION_ACCEPTED.value in {f.code for f in report.findings if f.severity == "warning"}


def test_newer_minor_appended_fields_are_ignored_not_interpreted() -> None:
    h = _newer_minor_stream()
    (rec,) = h.send(P.T_INFERENCE, W.inference_body(seq=0) + b"\x7f" * 8, minor=4).admitted
    baseline = new_harness()
    baseline.stream_up()
    (ref,) = baseline.send(P.T_INFERENCE, W.inference_body(seq=0)).admitted
    assert rec.window == ref.window


def test_a_value_the_gateway_cannot_interpret_is_refused_not_guessed() -> None:
    h = _newer_minor_stream()
    body = bytearray(W.inference_body(seq=0))
    body[INF_STATE_OFFSET] = len(P.INF_STATE)  # an inference state 1.3 does not define
    r = h.send(P.T_INFERENCE, bytes(body), minor=4)
    assert r.admitted == []
    assert r.rejections
    assert h.link.state is ConnectionState.STREAMING


def test_a_newer_record_type_is_skipped_never_admitted() -> None:
    h = _newer_minor_stream()
    r = h.send(0x3E, b"\x00" * 16, minor=4)
    assert r.admitted == []
    assert [x.reason for x in r.rejections] == [RejectionReason.UNKNOWN_RECORD_TYPE]


def test_the_newer_minor_policy_is_never_the_default() -> None:
    assert CompatibilityPolicy().minor_version_policy == "known_only"
    a = assess_device_info(W.Info(minor=4).message(), transport=TransportKind.PHYSICAL_BLE)
    assert {f.code for f in a.rejections} == {Finding.UNSUPPORTED_MINOR_VERSION}
