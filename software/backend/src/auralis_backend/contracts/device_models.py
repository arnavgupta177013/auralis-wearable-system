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
