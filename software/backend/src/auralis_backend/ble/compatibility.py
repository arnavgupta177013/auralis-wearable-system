"""Session-level BLE compatibility assessment (ble-session-compatibility.md).

Protocol v1 (minors 1.0 to 1.3) has no negotiation: the device states what it is and what it sends in one
DEVICE_INFO message (INFO characteristic, and again at the start of every session). This module decides, from that
message alone and an explicit gateway policy, whether the gateway understands the device well enough to admit its
physiological records. The result is a **policy assessment of the declared identity**, not a negotiated agreement:
the device is never told the outcome and nothing is inferred from the free-text firmware version.

Decoding is delegated to the reference client (``auralis_ble.protocol``); this module adds no second decoder.

Fail-closed rules:

* anything not positively understood (unknown major or, by default, newer minor version, unknown identity code,
  undefined capability bit, unknown security level, unexpected firmware or model identity) is a rejection;
* a combination of known values that the firmware cannot produce (a board with another board's revision, a code
  that did not exist in the declared protocol minor) is a rejection;
* an unknown feature never becomes a supported one: unknown capability bits of a newer minor are ignored, and
  known capabilities the gateway has no contract for are never surfaced.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Literal

from auralis_ble import protocol as P

from .. import model_d
from ..domain.common import DataOrigin

if TYPE_CHECKING:
    from ..settings import Settings

#: Protocol major version this gateway implements.
GATEWAY_PROTOCOL_MAJOR: Final = 1
#: Protocol minor versions whose every code and field this gateway knows.
KNOWN_PROTOCOL_MINORS: Final = (0, 1, 2, 3)
#: Number of capability bits defined by each known minor (1.1 to 1.3 changed only code tables: the identity codes, and
#: in 1.3 also the battery state code 5 "not_fitted" and the interlock bit 6 "battery_not_fitted").
DEFINED_CAPABILITY_BITS: Final = {0: 17, 1: 17, 2: 17, 3: 17}
EXPECTED_FIRMWARE_NAME: Final = "auralis_model_d"
UNKNOWN_SOURCE_DIGEST: Final = "00000000"
#: Pin profiles that the firmware reports only when the wiring was confirmed at build time (board_config.h).
CONFIRMED_PIN_PROFILES: Final = frozenset({"perfboard_p4_as_built_wiring_confirmed", "perfboard_confirmed"})


class TransportKind(StrEnum):
    PHYSICAL_BLE = "physical_ble"
    SIMULATED = "simulated"


class HardwareLine(StrEnum):
    """Hardware identity classes known to this gateway (protocol board / hw_revision code pairs)."""

    PERFBOARD_P4_AS_BUILT = "perfboard_p4_as_built"  # xiao_esp32c3_p4_as_built / perfboard_p4_as_built: current target
    GENERIC_XIAO_ESP32C3 = "generic_xiao_esp32c3"  # xiao_esp32c3 / generic: compile-test profile
    DEVKIT_BREADBOARD_V0_3 = "devkit_breadboard_v0_3"  # esp32_devkit / breadboard_v0.3: legacy backup target
    RETIRED_REV_C_PROVISIONAL = "retired_rev_c_provisional"  # xiao_esp32c3_revc / rev_c: superseded EDA topology
    RETIRED_PERFBOARD_P1 = "retired_perfboard_p1"  # xiao_esp32c3_p1 / perfboard_p1: superseded by the P4 perfboard
    RETIRED_PERFBOARD_P4 = "retired_perfboard_p4"  # xiao_esp32c3_p4 / perfboard_p4: as-designed pin map, superseded


#: Valid (board, hw_revision) pairs per protocol minor. Code 2 was produced only by 1.0 firmware, code 3 only by
#: 1.1 firmware, code 4 only by 1.2 firmware and code 5 only from 1.3. Checked against
#: firmware/esp32/auralis_model_d/board_config.h by tests/test_ble_compatibility.py. A retired pair stays listed in
#: the minor that produced it so that it is refused as retired (RETIRED_PAIRS), never mistaken for an invalid
#: combination.
IDENTITY_PAIRS: Final[dict[int, dict[tuple[str, str], HardwareLine]]] = {
    0: {
        ("esp32_devkit", "breadboard_v0.3"): HardwareLine.DEVKIT_BREADBOARD_V0_3,
        ("xiao_esp32c3", "generic"): HardwareLine.GENERIC_XIAO_ESP32C3,
        ("xiao_esp32c3_revc", "rev_c"): HardwareLine.RETIRED_REV_C_PROVISIONAL,
    },
    1: {
        ("esp32_devkit", "breadboard_v0.3"): HardwareLine.DEVKIT_BREADBOARD_V0_3,
        ("xiao_esp32c3", "generic"): HardwareLine.GENERIC_XIAO_ESP32C3,
        ("xiao_esp32c3_p1", "perfboard_p1"): HardwareLine.RETIRED_PERFBOARD_P1,
    },
    2: {
        ("esp32_devkit", "breadboard_v0.3"): HardwareLine.DEVKIT_BREADBOARD_V0_3,
        ("xiao_esp32c3", "generic"): HardwareLine.GENERIC_XIAO_ESP32C3,
        ("xiao_esp32c3_p4", "perfboard_p4"): HardwareLine.RETIRED_PERFBOARD_P4,
    },
    3: {
        ("esp32_devkit", "breadboard_v0.3"): HardwareLine.DEVKIT_BREADBOARD_V0_3,
        ("xiao_esp32c3", "generic"): HardwareLine.GENERIC_XIAO_ESP32C3,
        ("xiao_esp32c3_p4_as_built", "perfboard_p4_as_built"): HardwareLine.PERFBOARD_P4_AS_BUILT,
    },
}
#: Hardware lines without a battery-voltage divider: a declared battery_voltage capability cannot be true.
NO_BATTERY_SENSE_LINES: Final = frozenset({HardwareLine.PERFBOARD_P4_AS_BUILT})
#: Retired hardware identities: refused in every protocol minor, whatever else the record declares.
RETIRED_PAIRS: Final[dict[tuple[str, str], tuple[HardwareLine, str]]] = {
    ("xiao_esp32c3_revc", "rev_c"): (
        HardwareLine.RETIRED_REV_C_PROVISIONAL,
        "the retired provisional Rev C profile assumed a superseded EDA topology; its EDA values are not interpretable",
    ),
    ("xiao_esp32c3_p1", "perfboard_p1"): (
        HardwareLine.RETIRED_PERFBOARD_P1,
        "the perfboard P1 profile is retired and superseded by the P4 perfboard; P1 firmware is not a supported "
        "configuration (rebuild for xiao_esp32c3_p4_as_built and confirm the as-built wiring)",
    ),
    ("xiao_esp32c3_p4", "perfboard_p4"): (
        HardwareLine.RETIRED_PERFBOARD_P4,
        "the as-designed perfboard P4 pin map is retired: the assembled board uses other I2C and LED pins and has no "
        "battery divider; firmware built for it is not a supported configuration "
        "(rebuild for xiao_esp32c3_p4_as_built)",
    ),
}


class CapabilityClass(StrEnum):
    MANDATORY = "mandatory"  # required before any physiological record is admitted
    OPTIONAL = "optional"  # used when declared, tolerated when absent
    STATE_COMMAND = "state_command"  # never used by the gateway; must agree with the security level
    REFUSED = "refused"  # declares a configuration the gateway must not accept
    NOT_SUPPORTED = "not_supported"  # known, but no record contract exists: never surfaced
    PROVENANCE = "provenance"  # changes the data origin (synthetic source)


#: Classification of every capability defined by protocol 1.3 (tests require it to cover CAP_NAMES exactly).
CAPABILITY_CLASSES: Final[dict[str, CapabilityClass]] = {
    "inference": CapabilityClass.MANDATORY,
    "device_status": CapabilityClass.MANDATORY,
    "events": CapabilityClass.MANDATORY,
    "le_secure_connections": CapabilityClass.MANDATORY,
    "hardware_status": CapabilityClass.OPTIONAL,
    "comm_diag": CapabilityClass.OPTIONAL,
    "cmd_query": CapabilityClass.OPTIONAL,
    "skin_temperature_uncalibrated": CapabilityClass.OPTIONAL,
    "motion_diagnostic": CapabilityClass.OPTIONAL,
    "battery_voltage": CapabilityClass.OPTIONAL,
    "event_button": CapabilityClass.OPTIONAL,
    "bonding_window": CapabilityClass.OPTIONAL,
    "cmd_recalibrate": CapabilityClass.STATE_COMMAND,
    "cmd_dismiss_alert": CapabilityClass.STATE_COMMAND,
    "finger_eda": CapabilityClass.REFUSED,
    "raw_ppg_stream": CapabilityClass.NOT_SUPPORTED,
    "synthetic_source": CapabilityClass.PROVENANCE,
}
MANDATORY_CAPABILITIES: Final = frozenset(k for k, v in CAPABILITY_CLASSES.items() if v is CapabilityClass.MANDATORY)


class Finding(StrEnum):
    """Machine-readable assessment findings. Values are stable API codes (never renamed or reused)."""

    # rejections
    DEVICE_INFO_MALFORMED = "device_info_malformed"
    DEVICE_INFO_TIMEOUT = "device_info_timeout"
    UNSUPPORTED_MAJOR_VERSION = "unsupported_major_version"
    UNSUPPORTED_MINOR_VERSION = "unsupported_minor_version"
    VERSION_HEADER_MISMATCH = "version_header_mismatch"
    UNKNOWN_IDENTITY_CODE = "unknown_identity_code"
    INVALID_IDENTITY_COMBINATION = "invalid_identity_combination"
    RETIRED_HARDWARE_PROFILE = "retired_hardware_profile"
    UNDEFINED_CAPABILITY_BITS = "undefined_capability_bits"
    MISSING_MANDATORY_CAPABILITY = "missing_mandatory_capability"
    UNSUPPORTED_CONFIGURATION = "unsupported_configuration"
    UNKNOWN_SECURITY_LEVEL = "unknown_security_level"
    INCONSISTENT_SECURITY_DECLARATION = "inconsistent_security_declaration"
    MESSAGE_LIMITS_EXCEED_GATEWAY = "message_limits_exceed_gateway"
    UNEXPECTED_FIRMWARE = "unexpected_firmware"
    MODEL_IDENTITY_MISMATCH = "model_identity_mismatch"
    WINDOW_CONTRACT_MISMATCH = "window_contract_mismatch"
    BUILD_FLAG_MISMATCH = "build_flag_mismatch"
    BUILD_IDENTITY_REQUIRED = "build_identity_required"
    SYNTHETIC_DATA_ON_PHYSICAL_TRANSPORT = "synthetic_data_on_physical_transport"
    SIMULATOR_RECORD_NOT_SYNTHETIC = "simulator_record_not_synthetic"
    IDENTITY_CONFLICT = "identity_conflict"
    GATT_SERVICE_MISSING = "gatt_service_missing"
    GATT_CHARACTERISTIC_MISSING = "gatt_characteristic_missing"
    GATT_PROPERTY_MISSING = "gatt_property_missing"
    # warnings
    GATT_COMMAND_CHANNEL_UNAVAILABLE = "gatt_command_channel_unavailable"
    LEGACY_PROTOCOL_MINOR = "legacy_protocol_minor"
    NEWER_MINOR_VERSION_ACCEPTED = "newer_minor_version_accepted"
    UNKNOWN_CAPABILITY_BITS_IGNORED = "unknown_capability_bits_ignored"
    CAPABILITY_NOT_SUPPORTED_IGNORED = "capability_not_supported_ignored"
    SECURITY_LEVEL_NOT_VERIFIABLE = "security_level_not_verifiable"
    BUILD_IDENTITY_UNKNOWN = "build_identity_unknown"
    DIAGNOSTIC_BUILD = "diagnostic_build"
    PIN_PROFILE_PROVISIONAL = "pin_profile_provisional"
    LEGACY_HARDWARE_TARGET = "legacy_hardware_target"
    SYNTHETIC_DEVICE_DATA = "synthetic_device_data"
    BOOT_ID_REUSE_DETECTED = "boot_id_reuse_detected"
    DEVICE_TIME_REGRESSED = "device_time_regressed"


Severity = Literal["rejection", "warning"]


@dataclass(frozen=True)
class FindingRecord:
    code: Finding
    severity: Severity
    detail: str


@dataclass(frozen=True)
class CompatibilityPolicy:
    """Gateway admission policy (configured through ``Settings``; defaults are the strict values)."""

    minor_version_policy: Literal["known_only", "allow_newer_minor"] = "known_only"
    require_build_identity: bool = False
    allow_synthetic_device_data: bool = False

    @classmethod
    def from_settings(cls, settings: Settings) -> CompatibilityPolicy:
        return cls(
            minor_version_policy=settings.ble_minor_version_policy,
            require_build_identity=settings.ble_require_build_identity,
            allow_synthetic_device_data=settings.ble_allow_synthetic_device_data,
        )


@dataclass(frozen=True)
class DeviceIdentity:
    """Everything DEVICE_INFO declares. Every field is constant for one boot of the device; any change within a
    connection means the stream is not what was assessed."""

    protocol_major: int
    protocol_minor: int
    build: str
    security_level: str
    capabilities: tuple[str, ...]
    capabilities_raw: int
    max_message: int
    max_fragments: int
    source_digest32: str
    model_digest: str
    boot_id: str
    reset_reason: str
    board: str
    hw_revision: str
    window_s: int
    step_s: int
    status_period_s: int
    diag_period_s: int
    calibration_duration_s: int
    fw_name: str
    fw_version: str
    model_config: str
    feature_spec: str
    pin_profile: str
    synthetic_flag: bool
    diagnostic_flag: bool

    @classmethod
    def from_decoded(cls, msg: P.Message, d: dict[str, object]) -> DeviceIdentity:
        def i(k: str) -> int:
            v = d[k]
            if not isinstance(v, int) or isinstance(v, bool):
                raise P.ProtocolError("length", f"{k} is not an integer")
            return v

        def s(k: str) -> str:
            v = d[k]
            if not isinstance(v, str):
                raise P.ProtocolError("length", f"{k} is not a string")
            return v

        caps = d["capabilities"]
        if not isinstance(caps, list):
            raise P.ProtocolError("length", "capabilities is not a list")
        major_s, minor_s = s("protocol").split(".")
        return cls(
            protocol_major=int(major_s),
            protocol_minor=int(minor_s),
            build=s("build"),
            security_level=s("security_level"),
            capabilities=tuple(str(c) for c in caps),
            capabilities_raw=i("capabilities_raw"),
            max_message=i("max_message"),
            max_fragments=i("max_fragments"),
            source_digest32=s("source_digest32"),
            model_digest=s("model_digest"),
            boot_id=s("boot_id"),
            reset_reason=s("reset_reason"),
            board=s("board"),
            hw_revision=s("hw_revision"),
            window_s=i("window_s"),
            step_s=i("step_s"),
            status_period_s=i("status_period_s"),
            diag_period_s=i("diag_period_s"),
            calibration_duration_s=i("calibration_duration_s"),
            fw_name=s("fw_name"),
            fw_version=s("fw_version"),
            model_config=s("model_config"),
            feature_spec=s("feature_spec"),
            pin_profile=s("pin_profile"),
            synthetic_flag=bool(msg.synthetic),
            diagnostic_flag=bool(msg.flags & P.F_DIAG_BUILD),
        )

    def same_boot_identity(self, other: DeviceIdentity) -> bool:
        """True when ``other`` describes the same boot of the same firmware (every declared field equal)."""
        return self == other


@dataclass(frozen=True)
class CompatibilityAssessment:
    """Outcome of one assessment. ``negotiated`` is always False: protocol v1 has no negotiation."""

    findings: tuple[FindingRecord, ...]
    identity: DeviceIdentity | None
    hardware_line: HardwareLine | None
    data_origin: DataOrigin | None
    capability_support: dict[str, CapabilityClass] = field(default_factory=dict)
    negotiated: bool = False
    physical_verification: Literal["not_verified"] = "not_verified"

    @property
    def compatible(self) -> bool:
        return not self.rejections

    @property
    def verdict(self) -> Literal["compatible", "incompatible"]:
        return "compatible" if self.compatible else "incompatible"

    @property
    def rejections(self) -> tuple[FindingRecord, ...]:
        return tuple(f for f in self.findings if f.severity == "rejection")

    @property
    def warnings(self) -> tuple[FindingRecord, ...]:
        return tuple(f for f in self.findings if f.severity == "warning")

    def codes(self) -> set[Finding]:
        return {f.code for f in self.findings}


def _incompatible(code: Finding, detail: str) -> CompatibilityAssessment:
    return CompatibilityAssessment(
        findings=(FindingRecord(code, "rejection", detail),), identity=None, hardware_line=None, data_origin=None
    )


def _classify_decode_error(err: P.ProtocolError) -> Finding:
    text = str(err)
    if err.kind == "length" and ("board code" in text or "hw revision code" in text):
        return Finding.UNKNOWN_IDENTITY_CODE
    return Finding.DEVICE_INFO_MALFORMED


def assess_device_info(
    message: bytes, *, transport: TransportKind, policy: CompatibilityPolicy | None = None
) -> CompatibilityAssessment:
    """Assess one complete DEVICE_INFO message (header, body and CRC). Pure and deterministic."""
    policy = policy or CompatibilityPolicy()
    try:
        msg = P.parse_message(bytes(message))
    except P.ProtocolError as e:
        if e.kind == "unsupported_version":
            return _incompatible(Finding.UNSUPPORTED_MAJOR_VERSION, str(e))
        return _incompatible(Finding.DEVICE_INFO_MALFORMED, f"message rejected: {e}")
    if msg.type != P.T_DEVICE_INFO:
        return _incompatible(Finding.DEVICE_INFO_MALFORMED, f"expected DEVICE_INFO, got {msg.type_name}")

    findings: list[FindingRecord] = []

    def reject(code: Finding, detail: str) -> None:
        findings.append(FindingRecord(code, "rejection", detail))

    def warn(code: Finding, detail: str) -> None:
        findings.append(FindingRecord(code, "warning", detail))

    known_minor = msg.minor in KNOWN_PROTOCOL_MINORS
    if not known_minor:
        if policy.minor_version_policy == "known_only":
            newest = KNOWN_PROTOCOL_MINORS[-1]
            return _incompatible(
                Finding.UNSUPPORTED_MINOR_VERSION,
                f"protocol 1.{msg.minor} is newer than the gateway knows (1.{newest})",
            )
        warn(
            Finding.NEWER_MINOR_VERSION_ACCEPTED,
            f"protocol 1.{msg.minor}: only the fields of 1.{KNOWN_PROTOCOL_MINORS[-1]} are interpreted",
        )
    try:
        d = P.decode(msg)
    except P.ProtocolError as e:
        return _incompatible(_classify_decode_error(e), str(e))

    ident = DeviceIdentity.from_decoded(msg, d)
    if known_minor:
        expected = P.MIN_BODY[P.T_DEVICE_INFO] + sum(
            len(s) for s in (ident.fw_name, ident.fw_version, ident.model_config, ident.feature_spec, ident.pin_profile)
        )
        if len(msg.body) != expected:
            reject(
                Finding.DEVICE_INFO_MALFORMED,
                f"body is {len(msg.body)} bytes, protocol 1.{msg.minor} defines {expected}",
            )
    if (ident.protocol_major, ident.protocol_minor) != (msg.major, msg.minor):
        reject(
            Finding.VERSION_HEADER_MISMATCH,
            f"body declares {ident.protocol_major}.{ident.protocol_minor}, header {msg.major}.{msg.minor}",
        )

    # ---- hardware identity
    pair = (ident.board, ident.hw_revision)
    table = IDENTITY_PAIRS[msg.minor if known_minor else KNOWN_PROTOCOL_MINORS[-1]]
    line = table.get(pair)
    retired = RETIRED_PAIRS.get(pair)
    if retired is not None:
        line, why = retired
        reject(Finding.RETIRED_HARDWARE_PROFILE, why)
    elif line is None:
        reject(
            Finding.INVALID_IDENTITY_COMBINATION,
            f"board {ident.board!r} with revision {ident.hw_revision!r} is not a valid identity in protocol "
            f"1.{msg.minor}",
        )
    elif line in (HardwareLine.GENERIC_XIAO_ESP32C3, HardwareLine.DEVKIT_BREADBOARD_V0_3):
        warn(
            Finding.LEGACY_HARDWARE_TARGET,
            f"{line.value} is a development or legacy target, not the as-built P4 prototype",
        )

    # ---- capabilities
    defined = DEFINED_CAPABILITY_BITS[msg.minor] if known_minor else DEFINED_CAPABILITY_BITS[KNOWN_PROTOCOL_MINORS[-1]]
    undefined = ident.capabilities_raw >> defined
    if undefined:
        bits = [b + defined for b in range(32 - defined) if undefined >> b & 1]
        if known_minor:
            reject(Finding.UNDEFINED_CAPABILITY_BITS, f"bits {bits} are not defined in protocol 1.{msg.minor}")
        else:
            warn(Finding.UNKNOWN_CAPABILITY_BITS_IGNORED, f"bits {bits} are unknown to the gateway and ignored")
    declared = {c for c in ident.capabilities if c in CAPABILITY_CLASSES}
    support = {c: CAPABILITY_CLASSES[c] for c in sorted(declared)}
    missing = sorted(MANDATORY_CAPABILITIES - declared)
    if missing:
        reject(Finding.MISSING_MANDATORY_CAPABILITY, f"mandatory capabilities not declared: {missing}")
    refused = sorted(c for c in declared if CAPABILITY_CLASSES[c] is CapabilityClass.REFUSED)
    if refused:
        reject(
            Finding.UNSUPPORTED_CONFIGURATION,
            f"declares {refused}: outside the configuration the gateway "
            "accepts (finger EDA is disabled on the supported profiles)",
        )
    if line in NO_BATTERY_SENSE_LINES and "battery_voltage" in declared:
        reject(
            Finding.UNSUPPORTED_CONFIGURATION,
            f"declares battery_voltage on {line.value}, which has no battery divider: the firmware never does this",
        )
    for c in sorted(c for c in declared if CAPABILITY_CLASSES[c] is CapabilityClass.NOT_SUPPORTED):
        warn(Finding.CAPABILITY_NOT_SUPPORTED_IGNORED, f"{c}: no record contract exists; never surfaced")

    # ---- security declaration
    state_cmds = sorted(c for c in declared if CAPABILITY_CLASSES[c] is CapabilityClass.STATE_COMMAND)
    if ident.security_level not in P.SECURITY_NAMES.values():
        reject(Finding.UNKNOWN_SECURITY_LEVEL, f"security level {ident.security_level!r}")
    elif ident.security_level == "lesc_just_works_bonded" and state_cmds:
        reject(
            Finding.INCONSISTENT_SECURITY_DECLARATION,
            f"declares {state_cmds} on an unauthenticated (Just Works) link; the firmware never does this",
        )
    elif ident.security_level == "lesc_mitm_bonded":
        warn(
            Finding.SECURITY_LEVEL_NOT_VERIFIABLE,
            "MITM-protected bonding is declared; the gateway cannot verify it and grants nothing on that basis",
        )

    # ---- transport limits
    if ident.max_message > P.MAX_MESSAGE or ident.max_fragments > P.MAX_FRAGMENTS:
        reject(
            Finding.MESSAGE_LIMITS_EXCEED_GATEWAY,
            f"device limits {ident.max_message} B / {ident.max_fragments} fragments exceed the gateway's "
            f"{P.MAX_MESSAGE} B / {P.MAX_FRAGMENTS}",
        )

    # ---- firmware and frozen model identity
    if ident.fw_name != EXPECTED_FIRMWARE_NAME:
        reject(Finding.UNEXPECTED_FIRMWARE, f"firmware {ident.fw_name!r}")
    model = (ident.model_config, ident.feature_spec, ident.model_digest)
    if model != (model_d.MODEL_CONFIG, model_d.FEATURE_SPEC_VERSION, model_d.MODEL_DIGEST):
        reject(
            Finding.MODEL_IDENTITY_MISMATCH,
            f"model {model} is not the frozen Model D "
            f"{(model_d.MODEL_CONFIG, model_d.FEATURE_SPEC_VERSION, model_d.MODEL_DIGEST)}",
        )
    window = (ident.window_s, ident.step_s, ident.calibration_duration_s)
    if window != (model_d.WINDOW_S, model_d.STEP_S, model_d.CALIBRATION_DURATION_S):
        reject(Finding.WINDOW_CONTRACT_MISMATCH, f"window / step / calibration {window} s")

    # ---- build
    if ident.diagnostic_flag != (ident.build == "diagnostic"):
        reject(Finding.BUILD_FLAG_MISMATCH, "DIAG_BUILD header flag and declared build disagree")
    if ident.build == "diagnostic":
        warn(Finding.DIAGNOSTIC_BUILD, "diagnostic firmware: the alert actuator is held off")
    if ident.source_digest32 == UNKNOWN_SOURCE_DIGEST:
        if policy.require_build_identity:
            reject(Finding.BUILD_IDENTITY_REQUIRED, "source digest 0: firmware not built by the build tool")
        else:
            warn(Finding.BUILD_IDENTITY_UNKNOWN, "source digest 0: the firmware cannot be tied to a build manifest")
    if ident.pin_profile not in CONFIRMED_PIN_PROFILES:
        warn(Finding.PIN_PROFILE_PROVISIONAL, f"pin profile {ident.pin_profile!r} is not a confirmed wiring")
    if msg.minor == 0:
        warn(Finding.LEGACY_PROTOCOL_MINOR, "protocol 1.0 firmware (predates the perfboard profiles)")

    # ---- data origin (synthetic records are never mixed with physical observations)
    synthetic = ident.synthetic_flag or "synthetic_source" in declared
    origin: DataOrigin | None
    if transport is TransportKind.SIMULATED:
        origin = DataOrigin.SIMULATED
        if not ident.synthetic_flag:
            reject(Finding.SIMULATOR_RECORD_NOT_SYNTHETIC, "simulated records must carry the SYNTHETIC flag")
    elif synthetic:
        origin = DataOrigin.DEVICE_SYNTHETIC
        if policy.allow_synthetic_device_data:
            warn(Finding.SYNTHETIC_DEVICE_DATA, "the device declares synthetic data; kept apart from observations")
        else:
            reject(
                Finding.SYNTHETIC_DATA_ON_PHYSICAL_TRANSPORT,
                "a physical transport delivered synthetic data and the policy does not admit it",
            )
    else:
        origin = DataOrigin.DEVICE_LIVE

    return CompatibilityAssessment(
        findings=tuple(findings), identity=ident, hardware_line=line, data_origin=origin, capability_support=support
    )


# ------------------------------------------------------------------------------------------------- GATT profile
#: Characteristics the gateway needs, with the properties it uses (ble-gatt-registry-v1.json). INFO is read once
#: per connection; DATA carries every record. COMMAND is used only for read-only queries, so it is optional.
REQUIRED_CHARACTERISTICS: Final = {P.UUID_INFO: frozenset({"read"}), P.UUID_DATA: frozenset({"notify"})}
OPTIONAL_CHARACTERISTICS: Final = {P.UUID_COMMAND: frozenset({"write"})}


@dataclass(frozen=True)
class GattProfile:
    """What GATT discovery found on the peer: service UUIDs and, per characteristic UUID, its properties."""

    services: frozenset[str]
    characteristics: dict[str, frozenset[str]]

    @classmethod
    def of(cls, services: Iterable[str], characteristics: dict[str, Iterable[str]]) -> GattProfile:
        return cls(
            frozenset(s.lower() for s in services),
            {u.lower(): frozenset(p.lower() for p in props) for u, props in characteristics.items()},
        )

    @classmethod
    def documented(cls) -> GattProfile:
        """The profile current firmware exposes (the simulator presents exactly this one)."""
        return cls.of(
            [P.UUID_SERVICE],
            {P.UUID_INFO: ["read"], P.UUID_DATA: ["notify"], P.UUID_COMMAND: ["write"]},
        )


def assess_gatt(profile: GattProfile) -> tuple[FindingRecord, ...]:
    """GATT prerequisites, checked when the link is up and before anything is read. A rejection here means the
    peer is not an AURALIS device the gateway can talk to, whatever it declares later."""
    findings: list[FindingRecord] = []
    if P.UUID_SERVICE not in profile.services:
        findings.append(FindingRecord(Finding.GATT_SERVICE_MISSING, "rejection", "the AURALIS service is absent"))
    for uuid, needed in REQUIRED_CHARACTERISTICS.items():
        props = profile.characteristics.get(uuid)
        if props is None:
            findings.append(FindingRecord(Finding.GATT_CHARACTERISTIC_MISSING, "rejection", f"{uuid} is absent"))
        elif not needed <= props:
            findings.append(
                FindingRecord(Finding.GATT_PROPERTY_MISSING, "rejection", f"{uuid} lacks {sorted(needed - props)}")
            )
    for uuid, needed in OPTIONAL_CHARACTERISTICS.items():
        if not needed <= profile.characteristics.get(uuid, frozenset()):
            findings.append(
                FindingRecord(
                    Finding.GATT_COMMAND_CHANNEL_UNAVAILABLE,
                    "warning",
                    "no writable COMMAND characteristic: read-only queries are unavailable",
                )
            )
    return tuple(findings)


#: Capability a device must declare before records of each type are admitted (SESSION_START and DEVICE_INFO are
#: part of the protocol itself).
RECORD_TYPE_CAPABILITY: Final = {
    P.T_INFERENCE: "inference",
    P.T_DEVICE_STATUS: "device_status",
    P.T_EVENT: "events",
    P.T_COMM_DIAG: "comm_diag",
    P.T_CMD_RESPONSE: "cmd_query",
}


def identity_conflict(previous: DeviceIdentity, current: DeviceIdentity) -> FindingRecord | None:
    """Same boot identifier but a different declaration: impossible for a conforming device (identity fields are
    constant for a boot), so the second declaration is refused."""
    if previous.boot_id == current.boot_id and previous != current:
        changed = sorted(k for k in previous.__dataclass_fields__ if getattr(previous, k) != getattr(current, k))
        return FindingRecord(
            Finding.IDENTITY_CONFLICT, "rejection", f"boot {current.boot_id} re-declared with different {changed}"
        )
    return None
