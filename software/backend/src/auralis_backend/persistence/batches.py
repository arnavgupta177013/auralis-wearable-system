"""Units of work handed to the store's single writer, and what one commit reports back.

An ``IngestEnvelope`` carries everything one gate step produced for one device: admitted records, gaps, connection
lifecycle events, the boot evidence of the connection and its assessed identity. The writer applies a
``WriteBatch`` (several envelopes) in **one transaction**: records, gaps, sessions, boot history, change-log rows,
counters and the batch marker commit together or not at all.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from ..ble.compatibility import TransportKind
from ..ble.gate import BootSnapshot
from ..domain.common import DataOrigin
from ..domain.identity import DeviceInfo
from ..domain.records import AdmittedRecord
from ..domain.sessions import CompatibilityReport, DataGap


@dataclass(frozen=True)
class DeviceRef:
    device_pk: int
    device_id: str
    transport_kind: TransportKind
    #: The revision of the consent to local storage under which this reference was taken from the store, and so of
    #: everything recorded through it. None: no consent, nothing of the device may be stored.
    storage_grant: int | None = None


@dataclass(frozen=True)
class ConnectionEvent:
    kind: Literal["opened", "assessed", "closed"]
    connection_id: str
    at: datetime
    report: CompatibilityReport | None = None
    cause: str | None = None


@dataclass(frozen=True)
class IngestEnvelope:
    device: DeviceRef
    #: Origin of the gaps of this envelope: the connection's assessed origin, or the transport's default before an
    #: assessment exists (physical: device_live; simulated: simulated). Records carry their own origin.
    gap_origin: DataOrigin
    records: tuple[AdmittedRecord, ...] = ()
    #: (gap_id, gap): the id is assigned once, so a retried batch never inserts a gap twice.
    gaps: tuple[tuple[str, DataGap], ...] = ()
    events: tuple[ConnectionEvent, ...] = ()
    boot: BootSnapshot | None = None
    identity: DeviceInfo | None = None
    local_utc_offset_minutes: int | None = None
    #: The gateway's monotonic instant at which the records of this envelope were received (process-local: carried
    #: to the committed-record bus for the live views' freshness, never stored). None: no trustworthy instant.
    received_mono: float | None = None

    @property
    def size(self) -> int:
        return len(self.records) + len(self.gaps) + len(self.events)


@dataclass(frozen=True)
class WriteBatch:
    batch_id: str
    envelopes: tuple[IngestEnvelope, ...]


@dataclass(frozen=True)
class CommittedRecord:
    """A record visible to consumers: published only after the transaction that stored it has committed."""

    change_seq: int
    device_id: str
    session_id: str
    is_conflict: bool
    record: AdmittedRecord
    #: The envelope's monotonic receipt instant (``IngestEnvelope.received_mono``); never stored.
    received_mono: float | None = None


@dataclass
class BatchOutcome:
    batch_id: str
    already_committed: bool = False
    inserted: int = 0
    duplicates: int = 0
    conflicts: int = 0
    gaps_inserted: int = 0
    origin_violations: int = 0
    committed: list[CommittedRecord] = field(default_factory=list)
    first_change_seq: int | None = None
    last_change_seq: int | None = None
