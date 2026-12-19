"""Connection, session, provenance, gap and synchronisation records.

Identity hierarchy (backend-data-contracts.md, "Identity"):

    device (gateway device_id, bound to the bonded BLE peer)  >  boot (device boot_id, random per power-on)
      >  connection (gateway connection_id, one per link)  >  BLE session (device session_id, one per subscription)

Record identity within a boot: inference ``device_seq``, event ``event_seq``. Device status and link diagnostics have
no device sequence; they are identified by boot, device build time and a digest of the body. A boot is the
``boot_id`` and the gateway's boot generation, which separates a later boot that drew the same random ``boot_id``
(backend-data-contracts.md, "Record identity and duplicates").
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import Field

from .common import U32, ContractModel, DataOrigin, Hex32, TimeEstimate, UtcTimestamp


class ConnectionState(StrEnum):
    """Gateway view of one device link (ble-session-compatibility.md, "Session states")."""

    DISCOVERED = "discovered"
    CONNECTING = "connecting"
    COMPATIBILITY_CHECKING = "compatibility_checking"
    COMPATIBLE = "compatible"
    STREAMING = "streaming"
    INCOMPATIBLE = "incompatible"
    RECONNECTING = "reconnecting"
    DISCONNECTED = "disconnected"
    FAULTED = "faulted"


class BootTransition(StrEnum):
    """How a newly assessed connection relates to the previous one on the same device link."""

    FIRST_CONNECTION = "first_connection"
    SAME_BOOT_RECONNECT = "same_boot_reconnect"
    DEVICE_REBOOTED = "device_rebooted"
    FIRMWARE_CHANGED = "firmware_changed"
    HARDWARE_IDENTITY_CHANGED = "hardware_identity_changed"


class RecordType(StrEnum):
    SESSION_START = "session_start"
    DEVICE_INFO = "device_info"
    INFERENCE = "inference"
    DEVICE_STATUS = "device_status"
    EVENT = "event"
    COMM_DIAG = "comm_diag"
    CMD_RESPONSE = "cmd_response"


class RecordProvenance(ContractModel):
    """Where and how one admitted record was received. Gateway-derived except the device fields named so."""

    origin: DataOrigin
    record_type: RecordType
    record_key: str = Field(
        description="Identity of the record within the device. Equal keys with equal content are one record "
        "delivered more than once; equal keys with different content are a conflict, kept and flagged, never merged."
    )
    boot_id: Hex32 = Field(description="Device boot identifier (DEVICE_INFO) the record belongs to.")
    boot_generation: int = Field(
        ge=0,
        description="0, or how many times this gateway has seen the boot_id reused by a later boot (or device time "
        "go back under it). Part of the record identity; assigned by the gateway.",
    )
    connection_id: str = Field(pattern=r"^con_[0-9a-z]{8,40}$")
    ble_session_id: int | None = Field(ge=0, le=0xFFFF, description="Device session counter since boot.")
    transport_seq: int = Field(ge=0, le=0xFFFF, description="Per-session message sequence (transport).")
    protocol_minor: int = Field(ge=0, le=255)
    device_built_ms: U32 = Field(description="Device time at which the message was built (message header).")
    received_at: UtcTimestamp = Field(description="Gateway receipt instant (UTC).")
    snapshot: bool = Field(description="Re-sent current state at session start, not a new observation.")
    diagnostic_build: bool


class BleSessionStart(ContractModel):
    """SESSION_START: what the device reports about the time it had no session."""

    session_id: int = Field(ge=0, le=0xFFFF)
    first_session: bool
    next_event_seq: U32
    next_inference_seq: U32
    disconnected_ms: U32 | None = Field(description="Device time without a session; null for the first session.")
    events_missed: U32 = Field(
        description="Events produced but never delivered (no session, or queued at the end of the previous session)."
    )
    inference_missed: U32


class LinkDiagnostics(ContractModel):
    """COMM_DIAG: the device's view of the BLE link and its communication counters."""

    state: Literal["off", "init_failed", "advertising", "connected", "secured", "active", "advertising_backoff"]
    mtu: int = Field(ge=23, le=517)
    subscribed: bool
    encrypted: bool
    bonded: bool
    mitm: bool
    pairing_window_open: bool
    counters: dict[str, int]


class GapKind(StrEnum):
    TRANSPORT_SEQUENCE_GAP = "transport_sequence_gap"  # messages missing between two received sequence numbers
    DEVICE_REPORTED_MISSED = "device_reported_missed"  # SESSION_START: produced while no session / not delivered
    INFERENCE_SEQUENCE_GAP = "inference_sequence_gap"  # tm_seq jumped within a boot
    EVENT_SEQUENCE_GAP = "event_sequence_gap"  # event_seq jumped within a boot
    DISCONNECTED_INTERVAL = "disconnected_interval"  # the device had no session for a reported duration
    PRE_ADMISSION_DROPPED = "pre_admission_dropped"  # records discarded before compatibility was established
    REJECTED_RECORDS = "rejected_records"  # records refused by protocol or contract validation
    #: received by the gateway but not durably stored (notification queue saturated, storage unavailable); the count
    #: is null when the gateway cannot know it. Never a device-side or radio loss.
    GATEWAY_INGESTION_LOSS = "gateway_ingestion_loss"
    #: the gateway stopped while this connection was open (process killed, or a shutdown that could not commit
    #: everything): records received after the last commit MAY be lost. Possible, not confirmed loss: the count is
    #: always null. A later SESSION_START of the same boot measures any actual loss as a sequence gap.
    GATEWAY_INTERRUPTED = "gateway_interrupted"


class DataGap(ContractModel):
    """An interval or count of data that the gateway did not observe. Gaps are never filled or interpolated."""

    kind: GapKind
    boot_id: Hex32 | None
    boot_generation: int | None = Field(
        default=None, ge=0, description="Boot generation of boot_id (RecordProvenance); null when boot_id is null."
    )
    connection_id: str | None = Field(default=None, pattern=r"^con_[0-9a-z]{8,40}$")
    records_missing: int | None = Field(ge=0, description="Count of missing records when known; null if unknown.")
    record_type: RecordType | None = None
    first_missing_seq: int | None = Field(default=None, ge=0)
    last_missing_seq: int | None = Field(default=None, ge=0)
    device_duration_ms: U32 | None = Field(default=None, description="Device-reported duration, when known.")
    interval: TimeEstimate | None = Field(default=None, description="UTC bounds of the gap, when derivable.")
    detected_at: UtcTimestamp
    detail: str = Field(max_length=200)


class SyncCursor(ContractModel):
    """Planned: an opaque, stable position in the gateway's ordered change log.

    See offline-synchronization-architecture.md.
    """

    cursor: str = Field(pattern=r"^[A-Za-z0-9_-]{16,128}$")
    issued_at: UtcTimestamp


class CompatibilityFindingModel(ContractModel):
    code: str = Field(pattern=r"^[a-z_]+$")
    severity: Literal["rejection", "warning"]
    detail: str


class CompatibilityReport(ContractModel):
    """Application-visible result of the compatibility assessment of one connection."""

    verdict: Literal["compatible", "incompatible"]
    negotiated: Literal[False] = Field(
        description="Protocol v1 has no negotiation: this is a gateway policy "
        "assessment of the device's declared identity."
    )
    findings: list[CompatibilityFindingModel]
    hardware_line: str | None
    data_origin: DataOrigin | None
    physical_verification: Literal["not_verified"]
    boot_transition: BootTransition | None
    assessed_at: UtcTimestamp
