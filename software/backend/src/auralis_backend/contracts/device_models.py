"""Request and view models of the device management, discovery, feature and live operations (served; application-api-
contract.md section 1.2). They were published in the planned contract first and keep their names, fields and
constraints; the display-name rule below is the validation the planned contract left open.

Display names (``DeviceRegistration.display_name``, ``DeviceUpdate.display_name``) are personal data chosen by the
user. They are normalised to Unicode NFC with surrounding white space removed, must keep at least one character
(``null`` clears the name), at most 64, and must not contain control, format, surrogate, private-use or unassigned
characters or line and paragraph separators (they are shown in lists and logs-free views; invisible characters would
let two names look identical).
"""

from __future__ import annotations

import unicodedata
from typing import Annotated, Literal

from pydantic import AfterValidator, Field

from ..domain.common import ContractModel, DeviceId, UtcTimestamp

DISPLAY_NAME_MAX: int = 64
#: Unicode general categories refused in a display name: control, format, surrogate, private use, unassigned,
#: line and paragraph separators.
_REFUSED_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})


def normalise_display_name(value: str | None) -> str | None:
    if value is None:
        return None
    text = unicodedata.normalize("NFC", value).strip()
    if not text:
        raise ValueError("a display name needs at least one visible character (use null to clear it)")
    if len(text) > DISPLAY_NAME_MAX:
        raise ValueError(f"a display name has at most {DISPLAY_NAME_MAX} characters")
    if any(unicodedata.category(c) in _REFUSED_CATEGORIES for c in text):
        raise ValueError("a display name must not contain control, format or invisible characters")
    return text


DisplayName = Annotated[str | None, AfterValidator(normalise_display_name)]


class DiscoveredCandidate(ContractModel):
    candidate_id: str = Field(pattern=r"^cnd_[0-9a-z]{20,40}$", description="Valid for the current scan only.")
    advertised_name: Literal["Auralis"]
    service_uuid_present: bool
    rssi_dbm: int | None = Field(ge=-127, le=20)
    already_registered_device_id: DeviceId | None
    reauthorisation_required: bool = Field(
        description=(
            "True when the candidate is an accessible, unrevoked registration that a backup restore marked for "
            "renewed trust (registering it again keeps its device_id); false for unregistered, ordinary and revoked "
            "registrations. Response-only presentation hint; the backend enforces eligibility independently."
        )
    )
    first_seen_at: UtcTimestamp


class DiscoveryState(ContractModel):
    scanning: bool
    scan_ends_at: UtcTimestamp | None
    candidates: list[DiscoveredCandidate]
    adapter: Literal["available", "unavailable", "permission_denied"]
    guidance: list[str] = Field(description="Pairing steps (open the pairing window on the device, keep it close).")


class ScanRequest(ContractModel):
    duration_s: int = Field(default=10, ge=1, le=30)


class DeviceRegistration(ContractModel):
    candidate_id: str = Field(pattern=r"^cnd_[0-9a-z]{20,40}$")
    display_name: DisplayName = Field(default=None, max_length=DISPLAY_NAME_MAX)


class DeviceUpdate(ContractModel):
    display_name: DisplayName = Field(max_length=DISPLAY_NAME_MAX)


class ConnectionAttempt(ContractModel):
    device_id: DeviceId
    accepted: bool
    state: str
    reason: str | None = Field(description="Why the attempt was not started (revoked, incompatible, busy).")


class CapabilityView(ContractModel):
    """Capabilities as assessed by the gateway policy. ``negotiated`` is always false in protocol v1.1."""

    device_id: DeviceId
    negotiated: Literal[False]
    declared: list[str]
    supported_by_gateway: dict[str, Literal["mandatory", "optional", "state_command", "not_supported", "provenance"]]
    refused: list[str]
    record_types: list[Literal["inference", "device_status", "event", "comm_diag", "cmd_response"]]
    assessed_at: UtcTimestamp | None


class FeatureAvailability(ContractModel):
    feature: str = Field(pattern=r"^[a-z_.]+$")
    status: Literal["available", "requires_backend", "requires_firmware", "requires_physical_verification", "roadmap"]
    detail: str


# -------------------------------------------------------------------------- USB bench link (bench mode only)
class UsbPortProbe(ContractModel):
    outcome: Literal["auralis", "busy", "not_auralis"] = Field(
        description=(
            "auralis: the port answered with the bench firmware's DEVICE_INFO; busy: it could not be opened (another "
            "program holds it, or it vanished); not_auralis: it opened but did not answer as the bench link."
        )
    )
    at: UtcTimestamp


class UsbPort(ContractModel):
    """A serial port as the operating system lists it, with what the USB bench transport knows about it. Listing
    opens nothing; a port is probed only by a discovery scan."""

    device: str = Field(min_length=1, max_length=64, description="The OS name of the port, for example COM5.")
    description: str | None = Field(max_length=120)
    manufacturer: str | None = Field(max_length=120)
    serial_number: str | None = Field(max_length=120)
    vid: int | None = Field(ge=0, le=0xFFFF)
    pid: int | None = Field(ge=0, le=0xFFFF)
    espressif: bool = Field(description="USB vendor 0x303A (the XIAO ESP32-C3's own USB): probed by a scan.")
    selected: bool = Field(description="Discovery is restricted to this port.")
    in_use_by_gateway: bool = Field(description="The gateway holds the port open for a connection.")
    last_probe: UsbPortProbe | None


class UsbPortList(ContractModel):
    enabled: bool = Field(description="False unless the gateway runs the USB bench link (bench mode).")
    selected_port: str | None = Field(description="null: a scan probes every Espressif USB port.")
    ports: list[UsbPort]
    guidance: list[str]


class UsbPortSelection(ContractModel):
    port: str | None = Field(
        min_length=1,
        max_length=64,
        description="A port from the list, or null to probe every Espressif USB port again. Not kept across restarts.",
    )


class UsbRawSample(ContractModel):
    """One bench raw-sample line of the diagnostic firmware (serial_link_codec.h ``AURL R``): the latest values its
    acquisition already held, once a second. Diagnostic copies for the bench operator: never part of a record, never
    stored, never a model input. null: a value the firmware did not hold."""

    received_at: UtcTimestamp
    uptime_ms: int = Field(ge=0)
    ir_last: int = Field(ge=0, le=0xFFFF, description="MAX30100 infrared raw count; 0 when no sample arrived.")
    ir_min: int = Field(ge=0, le=0xFFFF)
    ir_max: int = Field(ge=0, le=0xFFFF)
    ir_samples: int = Field(ge=0, description="Infrared samples since the previous line. No red value is acquired.")
    node_v: float | None = Field(description="ADS1115 EDA node voltage of the last frame (V).")
    ref_v: float | None = Field(description="ADS1115 reference (AIN3) voltage of the last frame (V).")
    raw_us: float | None = Field(description="Divider conductance before the zero step (uS).")
    eda_us: float | None = Field(
        description="Skin conductance as fed to the model (uS); null when the frame is invalid."
    )
    eda_invalid: int = Field(ge=0, description="EDA_INVALID_* bits of the last frame; 0: valid.")
    eda_frames: int = Field(ge=0)
    temp_c: float | None = Field(description="NTC thermistor temperature, uncalibrated beta (degrees C).")
    supply_v: float | None = Field(description="Supply voltage on AIN3 (V).")
    motion_g: float | None = Field(description="Accelerometer magnitude (g). No axis or gyroscope value is acquired.")
    motion_samples: int = Field(ge=0)
    beat_bpm: float | None = Field(
        description="Bench beat rate over 30 s (per minute); null: no contact or refused. Not validated."
    )
    beat_quality: float | None = Field(description="Regularity of those beats, 0 to 1.")
    beats_30s: int = Field(ge=0, description="Beats found in the last 30 s.")


class UsbRawSamples(ContractModel):
    enabled: bool = Field(description="False unless the gateway runs the USB bench link (bench mode).")
    connected: bool = Field(description="The gateway holds the port open for a connection now.")
    synthetic: bool = Field(description="The device declared SYNTHETIC data (an emulator or test firmware).")
    port: str | None = Field(max_length=64)
    samples: list[UsbRawSample] = Field(description="The current connection's lines, oldest first (at most 120).")
