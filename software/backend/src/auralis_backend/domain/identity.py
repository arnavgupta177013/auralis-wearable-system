"""Device identity as declared in DEVICE_INFO, and the gateway's registered-device view.

Identity limits of protocol v1 (minors 1.0 to 1.3; ble-session-compatibility.md, "Identity limits"):

* DEVICE_INFO carries no device-unique hardware identifier. The gateway binds a device to its bonded BLE peer
  (the identity address the operating system reports for the bond). Two units with identical firmware are
  distinguishable only by that bond.
* ``boot_id`` is a 32-bit random value drawn at each power-on; it separates boots, it does not identify a device.
* ``fw_version`` is free text. It is recorded and displayed, never used to infer capabilities.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from .common import ContractModel, DataOrigin, DeviceId, Hex32, UtcTimestamp
from .sessions import CompatibilityReport, ConnectionState

Board = Literal[
    "esp32_devkit",
    "xiao_esp32c3",
    "xiao_esp32c3_revc",
    "xiao_esp32c3_p1",
    "xiao_esp32c3_p4",
    "xiao_esp32c3_p4_as_built",
]
HwRevision = Literal["breadboard_v0.3", "generic", "rev_c", "perfboard_p1", "perfboard_p4", "perfboard_p4_as_built"]
CapabilityName = Literal[
    "inference",
    "device_status",
    "hardware_status",
    "events",
    "comm_diag",
    "cmd_query",
    "cmd_recalibrate",
    "cmd_dismiss_alert",
    "skin_temperature_uncalibrated",
    "motion_diagnostic",
    "battery_voltage",
    "event_button",
    "finger_eda",
    "raw_ppg_stream",
    "le_secure_connections",
    "bonding_window",
    "synthetic_source",
]


class DeviceInfo(ContractModel):
    """DEVICE_INFO content, field for field (constant for one boot)."""

    protocol_major: int = Field(ge=0, le=255)
    protocol_minor: int = Field(ge=0, le=255)
    build: Literal["normal", "diagnostic"]
    security_level: Literal["lesc_just_works_bonded", "lesc_mitm_bonded"]
    capabilities: tuple[CapabilityName, ...]
    capabilities_raw: int = Field(ge=0, le=0xFFFFFFFF)
    max_message: int = Field(ge=0, le=0xFFFF)
    max_fragments: int = Field(ge=0, le=255)
    source_digest32: Hex32 = Field(
        description="First 32 bits of the firmware source SHA-256; 00000000 = unknown "
        "build (not made by the build tool)."
    )
    model_digest: Hex32
    boot_id: Hex32
    reset_reason: str = Field(pattern=r"^[a-z_]+$")
    board: Board
    hw_revision: HwRevision
    window_s: int = Field(ge=0, le=255)
    step_s: int = Field(ge=0, le=255)
    status_period_s: int = Field(ge=0, le=255)
    diag_period_s: int = Field(ge=0, le=255)
    calibration_duration_s: int = Field(ge=0, le=0xFFFF)
    fw_name: str = Field(max_length=24)
    fw_version: str = Field(max_length=16, description="Free text; never used to infer capabilities.")
    model_config_id: str = Field(max_length=4, alias="model_config")
    feature_spec: str = Field(max_length=16)
    pin_profile: str = Field(max_length=40)
    synthetic_flag: bool
    diagnostic_flag: bool

    model_config = ContractModel.model_config | {
        "validate_by_name": True,
        "validate_by_alias": True,
        "serialize_by_alias": True,
    }


class RegisteredDevice(ContractModel):
    """Planned API view of a device known to the gateway (application-api-contract.md, devices)."""

    device_id: DeviceId
    display_name: str | None = Field(max_length=64, description="User-chosen label; personal data.")
    hardware_line: str | None
    connection_state: ConnectionState
    data_origin: DataOrigin
    last_device_info: DeviceInfo | None
    last_compatibility: CompatibilityReport | None
    registered_at: UtcTimestamp
    last_seen_at: UtcTimestamp | None = Field(description="Last record admitted from the device; null if none.")
    revoked: bool
    reauthorisation_required: bool = Field(
        description=(
            "True when a backup restore brought this registration back and the device must be scanned and registered "
            "again before it may connect; false otherwise, including for a revoked device (revoked stays "
            "authoritative). Response-only presentation hint: the backend enforces eligibility independently and the "
            "value never implies verified pairing or hardware compatibility."
        )
    )
