"""Cross-version compatibility matrix for the DEVICE_INFO policy assessment (ble-session-compatibility.md)."""

from __future__ import annotations

import re
import struct

import pytest
from auralis_ble import protocol as P
from hypothesis import given, settings
from hypothesis import strategies as st

import _wire as W
from auralis_backend.ble.compatibility import (
    CAPABILITY_CLASSES,
    DEFINED_CAPABILITY_BITS,
    IDENTITY_PAIRS,
    KNOWN_PROTOCOL_MINORS,
    MANDATORY_CAPABILITIES,
    RETIRED_PAIRS,
    CapabilityClass,
    CompatibilityPolicy,
    Finding,
    HardwareLine,
    TransportKind,
    assess_device_info,
    identity_conflict,
)
from auralis_backend.domain.common import DataOrigin

PHYS = TransportKind.PHYSICAL_BLE
SIM = TransportKind.SIMULATED
FIRMWARE_DIR = W.REPO / "firmware" / "esp32" / "auralis_model_d"


def assess(info: W.Info | bytes, transport=PHYS, policy=None, **kw):
    raw = info if isinstance(info, bytes) else info.message(**kw)
    return assess_device_info(raw, transport=transport, policy=policy)


def rejections(a) -> set[Finding]:
    return {f.code for f in a.rejections}


def warnings(a) -> set[Finding]:
    return {f.code for f in a.warnings}


# ----------------------------------------------------------------------------------------- current firmware
def test_current_as_built_firmware_is_compatible_without_findings():
    a = assess(W.Info())
    assert a.compatible, a.findings
    assert a.findings == ()
    assert a.hardware_line is HardwareLine.PERFBOARD_P4_AS_BUILT
    assert a.data_origin is DataOrigin.DEVICE_LIVE
    assert a.negotiated is False
    assert a.physical_verification == "not_verified"
    assert a.verdict == "compatible"


def test_assessment_reports_only_known_capabilities_with_their_class():
    a = assess(W.Info())
    assert set(a.capability_support) == set(W.FIRMWARE_CAPS)
    assert {c for c, k in a.capability_support.items() if k is CapabilityClass.MANDATORY} == MANDATORY_CAPABILITIES


def test_minimum_firmware_capabilities_are_compatible():
    """No optional peripheral present: motion, battery and button capabilities absent."""
    minimal = W.caps(*(c for c in W.FIRMWARE_CAPS if c not in ("motion_diagnostic", "battery_voltage", "event_button")))
    assert assess(W.Info(capabilities=minimal)).compatible


def test_provisional_pin_profile_is_admitted_with_a_warning():
    a = assess(W.Info(pin_profile="perfboard_p4_as_built_provisional"))
    assert a.compatible
    assert warnings(a) == {Finding.PIN_PROFILE_PROVISIONAL}


def test_assessment_is_deterministic():
    raw = W.Info().message()
    assert assess(raw) == assess(raw)


# ------------------------------------------------------------------------------------------- golden vectors
@pytest.mark.parametrize(
    "path", [W.VECTORS_V1_3, W.VECTORS_V1_2, W.VECTORS_V1_1, W.VECTORS_V1_0], ids=["v1.3", "v1.2", "v1.1", "v1.0"]
)
def test_golden_device_info_vectors_are_synthetic_fixtures_and_fail_closed(path):
    """The golden vectors carry a placeholder model digest and no LE Secure Connections bit: the policy must refuse
    them rather than treat a decoder fixture as a device."""
    raw = bytes.fromhex(W.load_vectors(path)["device_info"]["hex"])
    physical = assess(raw)
    assert rejections(physical) == {
        Finding.MISSING_MANDATORY_CAPABILITY,
        Finding.MODEL_IDENTITY_MISMATCH,
        Finding.SYNTHETIC_DATA_ON_PHYSICAL_TRANSPORT,
    }
    simulated = assess(raw, SIM)
    assert rejections(simulated) == {Finding.MISSING_MANDATORY_CAPABILITY, Finding.MODEL_IDENTITY_MISMATCH}
    assert simulated.data_origin is DataOrigin.SIMULATED


# ---------------------------------------------------------------------------------------- protocol versions
def test_v1_0_firmware_identity_is_compatible_with_a_legacy_warning():
    info = W.Info(minor=0, board=1, hw_revision=1, pin_profile="perfboard_confirmed", fw_version="0.4.0")
    a = assess(info)
    assert a.compatible, a.findings
    assert warnings(a) == {Finding.LEGACY_PROTOCOL_MINOR, Finding.LEGACY_HARDWARE_TARGET}


@pytest.mark.parametrize("major", [0, 2, 255])
def test_unknown_major_version_is_rejected(major):
    a = assess(P.build_message(P.T_DEVICE_INFO, W.Info(major=major).body(), 0, 0, 1, major))
    assert rejections(a) == {Finding.UNSUPPORTED_MAJOR_VERSION}
    assert a.identity is None


def test_newer_minor_is_rejected_by_default():
    a = assess(W.Info(minor=4))
    assert rejections(a) == {Finding.UNSUPPORTED_MINOR_VERSION}
    assert a.identity is None


def test_newer_minor_with_opt_in_interprets_known_fields_only():
    policy = CompatibilityPolicy(minor_version_policy="allow_newer_minor")
    newer = W.Info(minor=4, capabilities=W.caps(*W.FIRMWARE_CAPS) | 1 << 20, trailing=b"\x01\x02\x03")
    a = assess(newer, policy=policy)
    assert a.compatible, a.findings
    assert warnings(a) == {Finding.NEWER_MINOR_VERSION_ACCEPTED, Finding.UNKNOWN_CAPABILITY_BITS_IGNORED}
    assert set(a.capability_support) == set(W.FIRMWARE_CAPS)  # bit 20 never becomes a capability


def test_newer_minor_with_opt_in_still_applies_every_other_rule():
    policy = CompatibilityPolicy(minor_version_policy="allow_newer_minor")
    a = assess(W.Info(minor=4, model_digest=1), policy=policy)
    assert Finding.MODEL_IDENTITY_MISMATCH in rejections(a)


def test_header_and_body_versions_must_agree():
    a = assess(W.Info(minor=2), header_minor=1)
    assert Finding.VERSION_HEADER_MISMATCH in rejections(a)


# ---------------------------------------------------------------------------------------- hardware identity
def _pairs_valid_in(minor: int) -> dict[tuple[int, int], HardwareLine]:
    return {(P.BOARD.index(b), P.HW_REVISION.index(h)): line for (b, h), line in IDENTITY_PAIRS[minor].items()}


@pytest.mark.parametrize("minor", KNOWN_PROTOCOL_MINORS)
@pytest.mark.parametrize("board", range(len(P.BOARD)))
@pytest.mark.parametrize("hw", range(len(P.HW_REVISION)))
def test_identity_pair_matrix(minor, board, hw):
    info = W.Info(minor=minor, board=board, hw_revision=hw)
    a = assess(info)
    codes = rejections(a)
    expected = _pairs_valid_in(minor).get((board, hw))
    retired = RETIRED_PAIRS.get((P.BOARD[board], P.HW_REVISION[hw]))
    if retired is not None:
        assert Finding.RETIRED_HARDWARE_PROFILE in codes
        assert a.hardware_line is retired[0]
    elif expected is None:
        assert Finding.INVALID_IDENTITY_COMBINATION in codes
        assert a.hardware_line is None
    else:
        assert not codes & {Finding.INVALID_IDENTITY_COMBINATION, Finding.RETIRED_HARDWARE_PROFILE}
        assert a.hardware_line is expected


def test_retired_rev_c_profile_is_rejected_in_every_minor():
    for minor in KNOWN_PROTOCOL_MINORS:
        a = assess(W.Info(minor=minor, board=2, hw_revision=2))
        assert Finding.RETIRED_HARDWARE_PROFILE in rejections(a)


@pytest.mark.parametrize("minor", KNOWN_PROTOCOL_MINORS)
def test_retired_p1_profile_is_rejected_in_every_minor(minor):
    """Code 3 stays decodable (records of P1 firmware are interpreted as what they are) but is never admitted."""
    a = assess(W.Info(minor=minor, board=3, hw_revision=3, pin_profile="perfboard_p1_wiring_confirmed"))
    assert Finding.RETIRED_HARDWARE_PROFILE in rejections(a)
    assert Finding.INVALID_IDENTITY_COMBINATION not in rejections(a)
    assert a.hardware_line is HardwareLine.RETIRED_PERFBOARD_P1
    assert not a.compatible
    detail = next(f.detail for f in a.rejections if f.code is Finding.RETIRED_HARDWARE_PROFILE)
    assert "P4" in detail
    assert "P1" in detail


def test_a_retired_p1_record_otherwise_perfect_is_still_refused():
    """The exact identity P1 firmware 0.5.0 declared under protocol 1.1: only the retirement refuses it."""
    a = assess(W.Info(minor=1, board=3, hw_revision=3, fw_version="0.5.0", pin_profile="perfboard_p1_wiring_confirmed"))
    assert rejections(a) == {Finding.RETIRED_HARDWARE_PROFILE}


@pytest.mark.parametrize("minor", [0, 1, 2])
def test_as_built_codes_did_not_exist_before_v1_3(minor):
    a = assess(W.Info(minor=minor))
    assert Finding.INVALID_IDENTITY_COMBINATION in rejections(a)
    assert a.hardware_line is None


def test_as_built_p4_is_the_only_perfboard_line_of_the_current_minor():
    current = IDENTITY_PAIRS[P.PROTO_MINOR]
    assert current[("xiao_esp32c3_p4_as_built", "perfboard_p4_as_built")] is HardwareLine.PERFBOARD_P4_AS_BUILT
    assert not set(current) & set(RETIRED_PAIRS)
    assert set(current.values()) == {
        HardwareLine.PERFBOARD_P4_AS_BUILT,
        HardwareLine.GENERIC_XIAO_ESP32C3,
        HardwareLine.DEVKIT_BREADBOARD_V0_3,
    }


@pytest.mark.parametrize(("board", "hw"), [(6, 5), (5, 6), (255, 5), (5, 255)])
def test_unknown_identity_codes_are_rejected(board, hw):
    a = assess(W.Info(board=board, hw_revision=hw))
    assert rejections(a) == {Finding.UNKNOWN_IDENTITY_CODE}
    assert a.identity is None


def test_identity_tables_match_the_firmware_sources():
    """Board / revision name tables and the per-profile pairs are read from the firmware headers."""
    proto_h = (FIRMWARE_DIR / "ble_protocol.h").read_text(encoding="utf-8")
    board_h = (FIRMWARE_DIR / "board_config.h").read_text(encoding="utf-8")

    def table(name: str) -> list[str]:
        m = re.search(name + r"\[(?:\d+|BLP_BOARD_CODES)\]\s*=\s*\{([^}]*)\}", proto_h)
        assert m, name
        return re.findall(r'"([^"]+)"', m[1])

    assert table("BLP_BOARD_NAMES") == P.BOARD
    assert table("BLP_HW_REVISION_NAMES") == P.HW_REVISION
    boards = re.findall(r'#define AURALIS_BOARD_ID\s+"([^"]+)"', board_h)
    revisions = re.findall(r'#define AURALIS_HW_REVISION\s+"([^"]+)"', board_h)
    assert set(zip(boards, revisions, strict=True)) == set(IDENTITY_PAIRS[P.PROTO_MINOR])


def test_capability_classification_covers_the_protocol_exactly():
    assert set(CAPABILITY_CLASSES) == set(P.CAP_NAMES)
    assert DEFINED_CAPABILITY_BITS[P.PROTO_MINOR] == len(P.CAP_NAMES)
    proto_h = (FIRMWARE_DIR / "ble_protocol.h").read_text(encoding="utf-8")
    assert int(re.search(r"#define BLP_CAP_COUNT (\d+)", proto_h)[1]) == len(P.CAP_NAMES)


# --------------------------------------------------------------------------------------------- capabilities
@pytest.mark.parametrize("bit", [17, 20, 31])
def test_undefined_capability_bits_of_a_known_minor_are_rejected(bit):
    a = assess(W.Info(capabilities=W.caps(*W.FIRMWARE_CAPS) | 1 << bit))
    assert Finding.UNDEFINED_CAPABILITY_BITS in rejections(a)


@pytest.mark.parametrize("missing", sorted(MANDATORY_CAPABILITIES))
def test_each_mandatory_capability_is_required(missing):
    a = assess(W.Info(capabilities=W.caps(*(c for c in W.FIRMWARE_CAPS if c != missing))))
    assert rejections(a) == {Finding.MISSING_MANDATORY_CAPABILITY}


@pytest.mark.parametrize("minor", KNOWN_PROTOCOL_MINORS)
def test_retired_as_designed_p4_profile_is_rejected_in_every_minor(minor):
    """Code 4 stays decodable (records of firmware 0.6.0 are interpreted as what they are) but is never admitted."""
    a = assess(W.Info(minor=minor, board=4, hw_revision=4, pin_profile="perfboard_p4_wiring_confirmed"))
    assert Finding.RETIRED_HARDWARE_PROFILE in rejections(a)
    assert Finding.INVALID_IDENTITY_COMBINATION not in rejections(a)
    assert a.hardware_line is HardwareLine.RETIRED_PERFBOARD_P4
    detail = next(f.detail for f in a.rejections if f.code is Finding.RETIRED_HARDWARE_PROFILE)
    assert "xiao_esp32c3_p4_as_built" in detail


def test_a_retired_p4_record_otherwise_perfect_is_still_refused():
    """The exact identity firmware 0.6.0 declared under protocol 1.2 (with battery_voltage): only the retirement."""
    info = W.Info(
        minor=2,
        board=4,
        hw_revision=4,
        fw_version="0.6.0",
        pin_profile="perfboard_p4_wiring_confirmed",
        capabilities=W.caps(*W.FIRMWARE_CAPS, "battery_voltage"),
    )
    assert rejections(assess(info)) == {Finding.RETIRED_HARDWARE_PROFILE}


def test_battery_voltage_declared_by_the_as_built_board_is_refused():
    """The as-built board has no battery divider: a declared battery_voltage capability is a configuration the
    firmware cannot produce, so the device is refused rather than trusted."""
    a = assess(W.Info(capabilities=W.caps(*W.FIRMWARE_CAPS, "battery_voltage")))
    assert rejections(a) == {Finding.UNSUPPORTED_CONFIGURATION}
    assert "battery" in a.rejections[0].detail
    # the same capability on a line that may have a divider is not refused by this rule
    devkit = W.Info(
        board=0,
        hw_revision=0,
        pin_profile="breadboard_schematic_v0.3",
        capabilities=W.caps(*W.FIRMWARE_CAPS, "battery_voltage"),
    )
    assert Finding.UNSUPPORTED_CONFIGURATION not in rejections(assess(devkit))


def test_finger_eda_configuration_is_refused():
    a = assess(W.Info(capabilities=W.caps(*W.FIRMWARE_CAPS, "finger_eda")))
    assert rejections(a) == {Finding.UNSUPPORTED_CONFIGURATION}


def test_known_capability_without_a_contract_is_ignored_not_surfaced_as_supported():
    a = assess(W.Info(capabilities=W.caps(*W.FIRMWARE_CAPS, "raw_ppg_stream")))
    assert a.compatible
    assert warnings(a) == {Finding.CAPABILITY_NOT_SUPPORTED_IGNORED}
    assert a.capability_support["raw_ppg_stream"] is CapabilityClass.NOT_SUPPORTED


# ------------------------------------------------------------------------------------------------- security
@pytest.mark.parametrize("level", [0, 3, 255])
def test_unknown_security_level_is_rejected(level):
    assert rejections(assess(W.Info(security=level))) == {Finding.UNKNOWN_SECURITY_LEVEL}


@pytest.mark.parametrize("cmd", ["cmd_recalibrate", "cmd_dismiss_alert"])
def test_state_commands_on_just_works_are_an_inconsistent_declaration(cmd):
    a = assess(W.Info(capabilities=W.caps(*W.FIRMWARE_CAPS, cmd)))
    assert rejections(a) == {Finding.INCONSISTENT_SECURITY_DECLARATION}


def test_mitm_declaration_is_not_trusted_but_not_refused():
    a = assess(W.Info(security=2))
    assert a.compatible
    assert warnings(a) == {Finding.SECURITY_LEVEL_NOT_VERIFIABLE}


# ------------------------------------------------------------------------------------- limits and identity
@pytest.mark.parametrize(("size", "frags"), [(321, 20), (320, 21), (0xFFFF, 255)])
def test_limits_beyond_the_gateway_are_rejected(size, frags):
    assert rejections(assess(W.Info(max_message=size, max_fragments=frags))) == {Finding.MESSAGE_LIMITS_EXCEED_GATEWAY}


def test_smaller_limits_are_accepted():
    assert assess(W.Info(max_message=128, max_fragments=8)).compatible


def test_unexpected_firmware_name_is_rejected():
    assert rejections(assess(W.Info(fw_name="other_firmware"))) == {Finding.UNEXPECTED_FIRMWARE}


@pytest.mark.parametrize(
    "change", [{"model_digest": 0xF52D357B}, {"model_config": "E"}, {"feature_spec": "stepc-2"}, {"model_digest": 0}]
)
def test_any_departure_from_frozen_model_d_is_rejected(change):
    assert rejections(assess(W.Info(**change))) == {Finding.MODEL_IDENTITY_MISMATCH}


@pytest.mark.parametrize("change", [{"window_s": 60}, {"step_s": 10}, {"calibration_duration_s": 120}])
def test_window_contract_departures_are_rejected(change):
    assert rejections(assess(W.Info(**change))) == {Finding.WINDOW_CONTRACT_MISMATCH}


def test_free_text_firmware_version_is_not_interpreted():
    assert assess(W.Info(fw_version="9.9.9-anything")).compatible


# ------------------------------------------------------------------------------------------------------ build
def test_diagnostic_build_is_admitted_with_a_warning():
    a = assess(W.Info(diagnostic=1))
    assert a.compatible
    assert warnings(a) == {Finding.DIAGNOSTIC_BUILD}


@pytest.mark.parametrize(("diag", "flags"), [(0, P.F_DIAG_BUILD), (1, 0)])
def test_diagnostic_flag_and_declared_build_must_agree(diag, flags):
    assert Finding.BUILD_FLAG_MISMATCH in rejections(assess(W.Info(diagnostic=diag), flags=flags))


def test_unknown_build_identity_is_a_warning_by_default_and_a_rejection_on_request():
    info = W.Info(source_digest=0)
    assert warnings(assess(info)) == {Finding.BUILD_IDENTITY_UNKNOWN}
    strict = CompatibilityPolicy(require_build_identity=True)
    assert rejections(assess(info, policy=strict)) == {Finding.BUILD_IDENTITY_REQUIRED}


# ------------------------------------------------------------------------------------------------ data origin
def test_synthetic_flag_on_a_physical_transport_is_rejected_by_default():
    a = assess(W.Info(), flags=P.F_SYNTHETIC)
    assert rejections(a) == {Finding.SYNTHETIC_DATA_ON_PHYSICAL_TRANSPORT}


def test_synthetic_source_capability_on_a_physical_transport_is_rejected_by_default():
    a = assess(W.Info(capabilities=W.caps(*W.FIRMWARE_CAPS, "synthetic_source")))
    assert rejections(a) == {Finding.SYNTHETIC_DATA_ON_PHYSICAL_TRANSPORT}


def test_synthetic_device_data_can_be_admitted_but_is_labelled():
    a = assess(W.Info(), flags=P.F_SYNTHETIC, policy=CompatibilityPolicy(allow_synthetic_device_data=True))
    assert a.compatible
    assert a.data_origin is DataOrigin.DEVICE_SYNTHETIC
    assert warnings(a) == {Finding.SYNTHETIC_DEVICE_DATA}


def test_simulator_records_must_be_flagged_synthetic():
    assert rejections(assess(W.Info(), SIM)) == {Finding.SIMULATOR_RECORD_NOT_SYNTHETIC}
    a = assess(W.Info(), SIM, flags=P.F_SYNTHETIC)
    assert a.compatible
    assert a.data_origin is DataOrigin.SIMULATED


# --------------------------------------------------------------------------------------------------- malformed
def _info_raw(body: bytes, **kw) -> bytes:
    return P.build_message(P.T_DEVICE_INFO, body, kw.get("t_ms", 0), kw.get("flags", 0), kw.get("minor", 1))


def test_trailing_bytes_on_a_known_minor_are_rejected():
    a = assess(W.Info(trailing=b"\x00"))
    assert rejections(a) == {Finding.DEVICE_INFO_MALFORMED}


@pytest.mark.parametrize("cut", [1, 10, 44])
def test_truncated_body_is_rejected(cut):
    body = W.Info().body()
    a = assess(_info_raw(body[: len(body) - cut]))
    assert rejections(a) == {Finding.DEVICE_INFO_MALFORMED}


def test_bad_crc_short_message_and_wrong_type_are_rejected():
    raw = bytearray(W.Info().message())
    raw[-1] ^= 0xFF
    assert rejections(assess(bytes(raw))) == {Finding.DEVICE_INFO_MALFORMED}
    assert rejections(assess(b"\x01\x01")) == {Finding.DEVICE_INFO_MALFORMED}
    status = P.build_message(P.T_DEVICE_STATUS, W.status_body(), 0, 0, 1)
    assert rejections(assess(status)) == {Finding.DEVICE_INFO_MALFORMED}


@pytest.mark.parametrize(
    "change",
    [{"fw_name": "x" * 25}, {"pin_profile": "p" * 41}, {"reset_reason": 200}],
)
def test_out_of_range_fields_are_rejected(change):
    a = assess(W.Info(**change))
    assert rejections(a) == {Finding.DEVICE_INFO_MALFORMED}


def test_non_ascii_string_is_rejected():
    body = bytearray(W.Info().body())
    body[-1] = 0xE9
    assert rejections(assess(_info_raw(bytes(body)))) == {Finding.DEVICE_INFO_MALFORMED}


# -------------------------------------------------------------------------------------------- identity changes
def test_identity_conflict_requires_the_same_boot_and_a_different_declaration():
    a = assess(W.Info()).identity
    same = assess(W.Info()).identity
    rebooted = assess(W.Info(boot_id=0x1)).identity
    altered = assess(W.Info(fw_version="0.5.1")).identity
    assert identity_conflict(a, same) is None
    assert identity_conflict(a, rebooted) is None
    conflict = identity_conflict(a, altered)
    assert conflict is not None
    assert conflict.code is Finding.IDENTITY_CONFLICT
    assert "fw_version" in conflict.detail


# ------------------------------------------------------------------------------------------------- properties
info_fields = st.builds(
    W.Info,
    major=st.integers(0, 3),
    minor=st.integers(0, 4),
    diagnostic=st.integers(0, 2),
    security=st.integers(0, 3),
    capabilities=st.integers(0, 2**32 - 1),
    max_message=st.integers(0, 0xFFFF),
    max_fragments=st.integers(0, 255),
    source_digest=st.sampled_from([0, 0x2DC81DF1]),
    model_digest=st.sampled_from([W.MODEL_D_DIGEST, 0x12345678]),
    board=st.integers(0, 5),
    hw_revision=st.integers(0, 5),
    window_s=st.sampled_from([30, 31]),
    pin_profile=st.sampled_from(["perfboard_p4_as_built_wiring_confirmed", "compile_test"]),
)


@settings(max_examples=400, deadline=None)
@given(info=info_fields, flags=st.integers(0, 7), sim=st.booleans(), newer=st.booleans())
def test_property_compatible_implies_every_admission_invariant(info, flags, sim, newer):
    policy = CompatibilityPolicy(minor_version_policy="allow_newer_minor" if newer else "known_only")
    a = assess(info, SIM if sim else PHYS, policy, flags=flags)
    if not a.compatible:
        return
    ident = a.identity
    assert ident is not None
    assert ident.protocol_major == 1
    assert set(ident.capabilities) >= MANDATORY_CAPABILITIES
    assert (ident.board, ident.hw_revision) in IDENTITY_PAIRS[min(ident.protocol_minor, KNOWN_PROTOCOL_MINORS[-1])]
    assert (ident.board, ident.hw_revision) not in RETIRED_PAIRS
    assert (ident.model_digest, ident.window_s) == (f"{W.MODEL_D_DIGEST:08x}", 30)
    assert ident.max_message <= P.MAX_MESSAGE
    assert ident.max_fragments <= P.MAX_FRAGMENTS
    assert ident.security_level in P.SECURITY_NAMES.values()
    assert "finger_eda" not in ident.capabilities
    assert a.data_origin is (DataOrigin.SIMULATED if sim else DataOrigin.DEVICE_LIVE)
    assert ident.diagnostic_flag == (ident.build == "diagnostic")
    if ident.protocol_minor not in KNOWN_PROTOCOL_MINORS:
        assert newer


@settings(max_examples=400, deadline=None)
@given(data=st.binary(max_size=330))
def test_property_arbitrary_bytes_never_raise_and_never_pass(data):
    a = assess_device_info(data, transport=PHYS)
    assert not a.compatible


@settings(max_examples=300, deadline=None)
@given(pos=st.integers(0, 200), value=st.integers(0, 255))
def test_property_body_corruption_with_valid_crc_is_assessed_without_error(pos, value):
    body = bytearray(W.Info().body())
    body[pos % len(body)] = value
    a = assess(_info_raw(bytes(body)))
    if a.compatible:  # only a byte the policy does not interpret (reserved, a digest, a free-text field) may change
        assert a.identity is not None


def test_reserved_bytes_are_not_interpreted():
    """Reserved fields are ignored by the decoder; non-zero values do not change the assessment."""
    a = assess(W.Info(reserved_a=7, reserved_b=7, reserved_c=7, reserved_d=7))
    assert a.compatible


def test_struct_layout_of_the_writer_is_45_bytes_plus_strings():
    info = W.Info()
    texts = (info.fw_name, info.fw_version, info.model_config, info.feature_spec, info.pin_profile)
    strings = sum(len(s) for s in texts)
    assert len(info.body()) == P.MIN_BODY[P.T_DEVICE_INFO] + strings
    assert struct.calcsize("<BBBBIHBBIIIBBBBBBBBHHI") + 5 == P.MIN_BODY[P.T_DEVICE_INFO]
