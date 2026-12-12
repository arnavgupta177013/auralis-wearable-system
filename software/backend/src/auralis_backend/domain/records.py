"""Admitted records: the output of the BLE session gate and the input of ingestion.

A record exists in this form only after its connection passed compatibility and identity checks and the record
itself passed protocol and contract validation. Each carries its ``RecordProvenance``.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from .common import ContractModel, TimeEstimate
from .device_status import DeviceStatus
from .events import DeviceEvent
from .identity import DeviceInfo
from .sessions import BleSessionStart, LinkDiagnostics, RecordProvenance
from .telemetry import InferenceWindow


class CommandResponse(ContractModel):
    request_id: int = Field(ge=0, le=0xFFFF)
    cmd: str = Field(max_length=40)
    result: str = Field(max_length=40)
    detail: int = Field(ge=0, le=255)
    reliability_state: str = Field(max_length=40)
    alert_state: str = Field(max_length=40)


class InferenceWindowRecord(ContractModel):
    record: Literal["inference_window"] = "inference_window"
    provenance: RecordProvenance
    window: InferenceWindow
    window_end: TimeEstimate = Field(description="UTC bounds of the window end (receipt-bounded).")


class DeviceStatusRecord(ContractModel):
    record: Literal["device_status"] = "device_status"
    provenance: RecordProvenance
    status: DeviceStatus
    built: TimeEstimate = Field(description="UTC bounds of the instant the device built the status.")


class DeviceEventRecord(ContractModel):
    record: Literal["device_event"] = "device_event"
    provenance: RecordProvenance
    event: DeviceEvent
    occurred: TimeEstimate = Field(
        description="UTC bounds of the transition; earliest is null when the device's queueing delay is unbounded."
    )


class SessionStartRecord(ContractModel):
    record: Literal["session_start"] = "session_start"
    provenance: RecordProvenance
    session_start: BleSessionStart


class DeviceInfoRecord(ContractModel):
    record: Literal["device_info"] = "device_info"
    provenance: RecordProvenance
    device_info: DeviceInfo


class LinkDiagnosticsRecord(ContractModel):
    record: Literal["link_diagnostics"] = "link_diagnostics"
    provenance: RecordProvenance
    diagnostics: LinkDiagnostics


class CommandResponseRecord(ContractModel):
    record: Literal["command_response"] = "command_response"
    provenance: RecordProvenance
    response: CommandResponse


AdmittedRecord = Annotated[
    InferenceWindowRecord
    | DeviceStatusRecord
    | DeviceEventRecord
    | SessionStartRecord
    | DeviceInfoRecord
    | LinkDiagnosticsRecord
    | CommandResponseRecord,
    Field(discriminator="record"),
]
