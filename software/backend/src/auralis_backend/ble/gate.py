"""BLE session gate: the only path by which device records enter application processing.

One ``DeviceLink`` per BLE peer. Each connection gets a fresh ``_Connection`` (stream, assessment, counters); nothing
learnt on one connection is trusted on the next, so stale compatibility state cannot survive a reconnect, a
reboot or a different device. The link keeps the last *compatible* identity, to classify the next connection
(same boot, reboot, firmware change), and a bounded history of the boots it has seen, to keep the records of
different boots apart (record identity, below); neither is ever used to admit anything.

Admission rules (ble-session-compatibility.md):

0. A peer without the AURALIS GATT service and its required characteristics is incompatible before anything is
   read from it.
1. Before an assessment exists (``compatibility_checking``), decoded records are held in a bounded buffer; they
   are released only if the assessment is compatible and discarded otherwise. Overflow drops the oldest, counted.
2. After a compatible assessment, records are admitted only within a BLE session (after SESSION_START).
3. Every admitted message must match the assessment: same protocol minor, same SYNTHETIC and DIAG_BUILD flags;
   an in-stream DEVICE_INFO must equal the assessed identity; a status hardware object must name the assessed
   board and revision. A mismatch faults the connection: nothing further is admitted.
4. A record type is admitted only if the device declared its capability (an INFERENCE from a device without
   ``inference`` is refused, never interpreted).
5. Records must pass the domain contract (``InferenceWindow`` / ``DeviceStatus`` / ...). A violation rejects the
   record; protocol errors and rejections are bounded per connection, after which the connection faults.
6. A COMM_DIAG reporting an unencrypted link faults the connection.

Record identity. Each admitted record carries a ``record_key``, its identity within the device: a device sequence
where the protocol has one (inference ``device_seq``, ``event_seq``), the session counter and the connection for
SESSION_START, the build time and a body digest for records without a sequence (status, link diagnostics), the
request id within its connection and session for command responses. Keys are scoped by a *boot reference*: the
``boot_id`` and, when this gateway has evidence that the boot_id was reused (the device drew the same random
32-bit value in a later boot) or that device time went back, a boot generation. Equal keys are a candidate
re-delivery, never proof: the persistence layer compares content and keeps both records of a key whose content
differs (backend-data-contracts.md, "Record identity").

The gate is synchronous and deterministic (time is injected), so it is tested exhaustively without a radio.
"""

from __future__ import annotations

import secrets
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from typing import Final

from auralis_ble import protocol as P
from pydantic import ValidationError

from ..domain.records import (
    AdmittedRecord,
    CommandResponseRecord,
    DeviceEventRecord,
    DeviceInfoRecord,
    DeviceStatusRecord,
    InferenceWindowRecord,
    LinkDiagnosticsRecord,
    SessionStartRecord,
)
from ..domain.sessions import (
    BleSessionStart,
    BootTransition,
    CompatibilityFindingModel,
    CompatibilityReport,
    ConnectionState,
    DataGap,
    GapKind,
    RecordProvenance,
    RecordType,
)
from . import mapping as M
from .compatibility import (
    RECORD_TYPE_CAPABILITY,
    CompatibilityAssessment,
    CompatibilityPolicy,
    DeviceIdentity,
    Finding,
    FindingRecord,
    GattProfile,
    TransportKind,
    assess_device_info,
    assess_gatt,
    identity_conflict,
)
from .stream import GatewayStream, StreamMessage


class FaultReason(StrEnum):
    """Why a connection was faulted after (or during) admission. Stable codes."""

    PROTOCOL_MAJOR_CHANGED = "protocol_major_changed"
    PROTOCOL_MINOR_CHANGED = "protocol_minor_changed"
    DATA_ORIGIN_CHANGED = "data_origin_changed"
    BUILD_CHANGED = "build_changed"
    IDENTITY_CHANGED_MID_CONNECTION = "identity_changed_mid_connection"
    IDENTITY_INCONSISTENT_ACROSS_RECORDS = "identity_inconsistent_across_records"
    LINK_NOT_ENCRYPTED = "link_not_encrypted"
    SESSION_START_TIMEOUT = "session_start_timeout"
    PROTOCOL_ERROR_BUDGET_EXCEEDED = "protocol_error_budget_exceeded"
    REJECTED_RECORD_BUDGET_EXCEEDED = "rejected_record_budget_exceeded"


class RejectionReason(StrEnum):
    """Why one record or fragment was not admitted. Stable codes."""

    PROTOCOL_ERROR = "protocol_error"
    UNKNOWN_RECORD_TYPE = "unknown_record_type"
    UNEXPECTED_RECORD_TYPE = "unexpected_record_type"
    UNDECLARED_RECORD_TYPE = "undeclared_record_type"
    CONTRACT_VIOLATION = "contract_violation"
    RECORD_BEFORE_SESSION_START = "record_before_session_start"
    NOT_ADMITTING = "not_admitting"
    PRE_ADMISSION_DISCARDED = "pre_admission_discarded"


@dataclass(frozen=True)
class GateLimits:
    """Provisional per-connection bounds (backend-architecture.md, "Resource limits")."""

    device_info_timeout_ms: int = 10_000
    session_start_timeout_ms: int = 10_000
    pre_admission_capacity: int = 16
    max_protocol_errors: int = 32
    max_rejected_records: int = 32
    #: Boots remembered per link to detect a reused boot_id; the least recently seen is forgotten first.
    boot_history: int = 256


@dataclass(frozen=True)
class Rejection:
    reason: RejectionReason
    detail: str
    record_type: str | None = None


@dataclass(frozen=True)
class Transition:
    from_state: ConnectionState
    to_state: ConnectionState
    reason: str
    connection_id: str | None


@dataclass
class GateResult:
    admitted: list[AdmittedRecord] = field(default_factory=list)
    rejections: list[Rejection] = field(default_factory=list)
    gaps: list[DataGap] = field(default_factory=list)
    transitions: list[Transition] = field(default_factory=list)

    def extend(self, other: GateResult) -> None:
        self.admitted += other.admitted
        self.rejections += other.rejections
        self.gaps += other.gaps
        self.transitions += other.transitions


class IllegalTransitionError(RuntimeError):
    """A caller asked for a state change the state machine does not allow (programming error)."""


S = ConnectionState
ALLOWED: Final[dict[ConnectionState, frozenset[ConnectionState]]] = {
    S.DISCOVERED: frozenset({S.CONNECTING}),
    S.CONNECTING: frozenset({S.COMPATIBILITY_CHECKING, S.DISCONNECTED}),
    S.COMPATIBILITY_CHECKING: frozenset({S.COMPATIBLE, S.INCOMPATIBLE, S.FAULTED, S.DISCONNECTED}),
    S.COMPATIBLE: frozenset({S.STREAMING, S.FAULTED, S.DISCONNECTED}),
    S.STREAMING: frozenset({S.FAULTED, S.DISCONNECTED}),
    S.INCOMPATIBLE: frozenset({S.DISCONNECTED}),
    S.FAULTED: frozenset({S.DISCONNECTED}),
    S.DISCONNECTED: frozenset({S.CONNECTING, S.RECONNECTING, S.DISCOVERED}),
    S.RECONNECTING: frozenset({S.CONNECTING, S.DISCONNECTED}),
}
#: States in which a connection exists (a stream is open).
CONNECTED_STATES: Final = frozenset({S.COMPATIBILITY_CHECKING, S.COMPATIBLE, S.STREAMING, S.INCOMPATIBLE, S.FAULTED})


@dataclass(frozen=True)
class BootSnapshot:
    """The persisted form of one ``_BootTrack`` (backend-data-contracts.md section 4.1, rule 6): what a gateway restart
    must remember so that a reused ``boot_id`` still starts a new boot generation instead of merging two boots."""

    boot_id: str
    generation: int
    had_session: bool
    inference_floor: int
    event_floor: int
    max_device_ms: int | None


@dataclass
class _BootTrack:
    """What this gateway has seen of one boot_id. A device sequence or session counter that goes back, or a
    SESSION_START reporting the first session since boot, shows that the boot_id was drawn again by a later boot."""

    generation: int = 0
    had_session: bool = False
    inference_floor: int = 0  # every later inference seq of this boot is at least this
    event_floor: int = 0
    max_device_ms: int | None = None

    def snapshot(self, boot_id: str) -> BootSnapshot:
        return BootSnapshot(
            boot_id, self.generation, self.had_session, self.inference_floor, self.event_floor, self.max_device_ms
        )

    def observe(self, t_ms: int, *, inference_seq: int | None = None, event_seq: int | None = None) -> None:
        self.max_device_ms = t_ms if self.max_device_ms is None else max(self.max_device_ms, t_ms)
        if inference_seq is not None:
            self.inference_floor = max(self.inference_floor, inference_seq + 1)
        if event_seq is not None:
            self.event_floor = max(self.event_floor, event_seq + 1)

    def next_generation(self) -> None:
        self.generation += 1
        self.had_session = False
        self.inference_floor = self.event_floor = 0
        self.max_device_ms = None


@dataclass
class _Connection:
    connection_id: str
    stream: GatewayStream
    opened_ms: int
    deadline_ms: int
    assessment: CompatibilityAssessment | None = None
    boot_transition: BootTransition | None = None
    report: CompatibilityReport | None = None
    pending: deque[StreamMessage] = field(default_factory=deque)
    ble_session_id: int | None = None
    protocol_errors: int = 0
    rejected: int = 0
    last_inference_seq: int | None = None
    last_event_seq: int | None = None
    fault: FaultReason | None = None
    gatt_findings: tuple[FindingRecord, ...] = ()
    boot: _BootTrack | None = None

    @property
    def identity(self) -> DeviceIdentity:
        if self.assessment is None or self.assessment.identity is None:
            raise RuntimeError("connection has no assessed identity")
        return self.assessment.identity

    @property
    def boot_track(self) -> _BootTrack:
        if self.boot is None:
            raise RuntimeError("connection has no assessed boot")
        return self.boot

    @property
    def boot_ref(self) -> str:
        """The boot_id, qualified by the boot generation once this gateway has seen the boot_id reused."""
        generation = self.boot_track.generation
        return self.identity.boot_id if generation == 0 else f"{self.identity.boot_id}.{generation}"


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(12)}"


class DeviceLink:
    """Gateway state of one BLE peer (``peer`` is the transport's identifier of the bonded device)."""

    def __init__(
        self,
        peer: str,
        *,
        transport: TransportKind,
        policy: CompatibilityPolicy | None = None,
        limits: GateLimits | None = None,
        wired_bench: bool = False,
        utc_now: Callable[[], datetime],
        id_factory: Callable[[str], str] = _new_id,
    ) -> None:
        self.peer = peer
        self.transport = transport
        self.policy = policy or CompatibilityPolicy()
        self.limits = limits or GateLimits()
        #: The authorised USB bench link: a cable without BLE encryption. Every other link must report encryption.
        self.wired_bench = wired_bench
        self._utc_now = utc_now
        self._new_id = id_factory
        self.state = ConnectionState.DISCOVERED
        self.conn: _Connection | None = None
        self.last_compatible_identity: DeviceIdentity | None = None
        self.history: deque[Transition] = deque(maxlen=64)
        self.boots: dict[str, _BootTrack] = {}  # insertion order = least recently seen first

    # ------------------------------------------------------------------------------------------------ state
    def _check(self, to: ConnectionState, reason: str) -> None:
        if to not in ALLOWED[self.state]:
            raise IllegalTransitionError(f"{self.state.value} -> {to.value} ({reason})")

    def _go(self, to: ConnectionState, reason: str, result: GateResult | None = None) -> Transition:
        self._check(to, reason)
        t = Transition(self.state, to, reason, self.conn.connection_id if self.conn else None)
        self.state = to
        self.history.append(t)
        if result is not None:
            result.transitions.append(t)
        return t

    def _require_conn(self) -> _Connection:
        if self.conn is None:
            raise RuntimeError("no open connection")
        return self.conn

    def restore(self, *, last_compatible_identity: DeviceIdentity | None, boots: list[BootSnapshot]) -> None:
        """Restore what earlier runs of the gateway learnt about this peer (persisted history). Allowed only before
        the first connection: the history classifies and separates connections, it never admits anything, and every
        connection is still assessed from scratch. ``boots`` is ordered least recently seen first; only the most
        recent ``limits.boot_history`` are kept."""
        if self.state is not S.DISCOVERED or self.conn is not None or self.history:
            raise IllegalTransitionError("history can be restored only before the first connection")
        self.last_compatible_identity = last_compatible_identity
        self.boots = {}
        for b in boots[-self.limits.boot_history :]:
            self.boots[b.boot_id] = _BootTrack(
                b.generation, b.had_session, b.inference_floor, b.event_floor, b.max_device_ms
            )

    def assessed_identity(self) -> DeviceIdentity | None:
        """The identity the current connection's DEVICE_INFO was assessed with (None before an assessment)."""
        c = self.conn
        return None if c is None or c.assessment is None else c.assessment.identity

    def boot_snapshot(self) -> BootSnapshot | None:
        """The boot evidence of the current connection (None before a compatible assessment)."""
        c = self.conn
        if c is None or c.boot is None or c.assessment is None or c.assessment.identity is None:
            return None
        return c.boot.snapshot(c.assessment.identity.boot_id)

    @property
    def admitting(self) -> bool:
        return self.state in (S.COMPATIBLE, S.STREAMING)

    @property
    def compatibility(self) -> CompatibilityReport | None:
        return self.conn.report if self.conn else None

    def connecting(self) -> GateResult:
        r = GateResult()
        self._go(S.CONNECTING, "connection attempt", r)
        return r

    def connected(self, now_ms: int, gatt: GattProfile) -> GateResult:
        """The link is up and GATT discovery has completed. A new connection starts with no assessment and empty
        counters; a peer without the required GATT profile is incompatible before anything is read from it."""
        r = GateResult()
        self._check(S.COMPATIBILITY_CHECKING, "link established")  # before any state is replaced
        self.conn = _Connection(
            self._new_id("con"), GatewayStream(), now_ms, now_ms + self.limits.device_info_timeout_ms
        )
        self._go(S.COMPATIBILITY_CHECKING, "link established", r)
        findings = assess_gatt(gatt)
        self.conn.gatt_findings = tuple(f for f in findings if f.severity == "warning")
        rejections = tuple(f for f in findings if f.severity == "rejection")
        if rejections:
            self._reject_connection(rejections, r)
        return r

    def disconnected(self, reason: str = "link lost") -> GateResult:
        """Link lost or closed: the connection, its assessment and anything held are discarded."""
        r = GateResult()
        if self.state in CONNECTED_STATES or self.state is S.CONNECTING:
            if self.conn is not None:
                if self.conn.pending:
                    r.rejections += [
                        Rejection(
                            RejectionReason.PRE_ADMISSION_DISCARDED,
                            "connection ended before compatibility was established",
                            m.message.type_name,
                        )
                        for m in self.conn.pending
                    ]
                self.conn.stream.reset()
            self.conn = None
            self._go(S.DISCONNECTED, reason, r)
        return r

    def reconnect_scheduled(self) -> GateResult:
        r = GateResult()
        self._go(S.RECONNECTING, "reconnect scheduled", r)
        return r

    def reconnect_abandoned(self) -> GateResult:
        r = GateResult()
        self._go(S.DISCONNECTED, "reconnect attempts exhausted", r)
        return r

    def rediscovered(self) -> GateResult:
        r = GateResult()
        self._go(S.DISCOVERED, "advertisement seen", r)
        return r

    def _fault(self, reason: FaultReason, detail: str, r: GateResult) -> None:
        if self.conn is not None:
            self.conn.fault = reason
            self.conn.pending.clear()
        self._go(S.FAULTED, f"{reason.value}: {detail}", r)

    # ------------------------------------------------------------------------------------------- inputs
    def tick(self, now_ms: int) -> GateResult:
        """Deadlines: DEVICE_INFO within ``device_info_timeout_ms`` of connecting; SESSION_START within
        ``session_start_timeout_ms`` of a compatible assessment."""
        r = GateResult()
        c = self.conn
        if c is None:
            return r
        c.stream.tick(now_ms)
        if self.state is S.COMPATIBILITY_CHECKING and now_ms >= c.deadline_ms:
            self._reject_connection(
                (
                    FindingRecord(
                        Finding.DEVICE_INFO_TIMEOUT, "rejection", "no DEVICE_INFO received before the deadline"
                    ),
                ),
                r,
            )
        elif self.state is S.COMPATIBLE and now_ms >= c.deadline_ms:
            self._fault(FaultReason.SESSION_START_TIMEOUT, "no SESSION_START after a compatible assessment", r)
        return r

    def info_characteristic(self, value: bytes, now_ms: int) -> GateResult:
        """Value read from the INFO characteristic (one complete DEVICE_INFO message)."""
        r = GateResult()
        c = self.conn
        if c is None or self.state not in CONNECTED_STATES:
            r.rejections.append(
                Rejection(RejectionReason.NOT_ADMITTING, f"no connection ({self.state.value})", "device_info")
            )
            return r
        if self.state is S.COMPATIBILITY_CHECKING:
            self._assess(bytes(value), now_ms, r)
        elif self.admitting:
            self._check_restated_identity(bytes(value), r)
        return r

    def notification(self, value: bytes, now_ms: int) -> GateResult:
        """Value of one DATA notification."""
        r = GateResult()
        c = self.conn
        if c is None or self.state not in CONNECTED_STATES:
            r.rejections.append(Rejection(RejectionReason.NOT_ADMITTING, f"no connection ({self.state.value})"))
            return r
        out = c.stream.push(bytes(value), now_ms)
        if out.messages_missed:
            r.gaps.append(
                self._gap(
                    GapKind.TRANSPORT_SEQUENCE_GAP, out.messages_missed, "messages missing in the transport sequence"
                )
            )
        for e in out.errors:
            if not (self.state in CONNECTED_STATES and self.state not in (S.INCOMPATIBLE, S.FAULTED)):
                r.rejections.append(Rejection(RejectionReason.NOT_ADMITTING, f"{e.kind} after {self.state.value}"))
                continue
            if e.kind == "unsupported_version" and self.state is S.COMPATIBILITY_CHECKING:
                self._reject_connection((FindingRecord(Finding.UNSUPPORTED_MAJOR_VERSION, "rejection", e.detail),), r)
            elif e.kind == "unsupported_version":
                self._fault(FaultReason.PROTOCOL_MAJOR_CHANGED, e.detail, r)
            elif e.kind == "unknown_type":
                r.rejections.append(Rejection(RejectionReason.UNKNOWN_RECORD_TYPE, e.detail))
            else:
                c.protocol_errors += 1
                r.rejections.append(Rejection(RejectionReason.PROTOCOL_ERROR, f"{e.kind}: {e.detail}"))
                if c.protocol_errors > self.limits.max_protocol_errors:
                    self._fault(
                        FaultReason.PROTOCOL_ERROR_BUDGET_EXCEEDED,
                        f"{c.protocol_errors} protocol errors on this connection",
                        r,
                    )
        for m in out.messages:
            self._on_message(m, now_ms, r)
        return r

    # ------------------------------------------------------------------------------------- assessment
    def _assess(self, raw: bytes, now_ms: int, r: GateResult) -> None:
        c = self._require_conn()
        a = assess_device_info(raw, transport=self.transport, policy=self.policy)
        if c.gatt_findings:
            a = replace(a, findings=(*c.gatt_findings, *a.findings))
        transition: BootTransition | None = None
        if a.compatible:
            transition, conflict = self._classify(a.identity)
            if conflict is not None:
                a = CompatibilityAssessment(
                    findings=(*a.findings, conflict),
                    identity=a.identity,
                    hardware_line=a.hardware_line,
                    data_origin=a.data_origin,
                    capability_support=a.capability_support,
                )
        c.assessment, c.boot_transition = a, transition
        c.report = CompatibilityReport(
            verdict=a.verdict,
            negotiated=False,
            findings=[
                CompatibilityFindingModel(code=f.code.value, severity=f.severity, detail=f.detail) for f in a.findings
            ],
            hardware_line=a.hardware_line.value if a.hardware_line else None,
            data_origin=a.data_origin,
            physical_verification="not_verified",
            boot_transition=transition,
            assessed_at=self._utc_now(),
        )
        if not a.compatible:
            discarded = list(c.pending)
            c.pending.clear()
            r.rejections += [
                Rejection(RejectionReason.PRE_ADMISSION_DISCARDED, "device is incompatible", m.message.type_name)
                for m in discarded
            ]
            self._go(S.INCOMPATIBLE, ",".join(sorted(f.code.value for f in a.rejections)), r)
            return
        if a.identity is None:
            raise RuntimeError("a compatible assessment always carries an identity")
        self.last_compatible_identity = a.identity
        self._enter_boot(c, a.identity.boot_id)
        c.deadline_ms = now_ms + self.limits.session_start_timeout_ms
        self._go(S.COMPATIBLE, transition.value if transition else "compatible", r)
        held = list(c.pending)
        c.pending.clear()
        for m in held:
            if not self.admitting:
                r.rejections.append(
                    Rejection(
                        RejectionReason.NOT_ADMITTING, f"held record after {self.state.value}", m.message.type_name
                    )
                )
                continue
            self._admit(m, now_ms, r)

    def _reject_connection(self, findings: tuple[FindingRecord, ...], r: GateResult) -> None:
        c = self._require_conn()
        findings = (*c.gatt_findings, *findings)
        c.assessment = CompatibilityAssessment(findings=findings, identity=None, hardware_line=None, data_origin=None)
        c.report = CompatibilityReport(
            verdict="incompatible",
            negotiated=False,
            findings=[
                CompatibilityFindingModel(code=f.code.value, severity=f.severity, detail=f.detail) for f in findings
            ],
            hardware_line=None,
            data_origin=None,
            physical_verification="not_verified",
            boot_transition=None,
            assessed_at=self._utc_now(),
        )
        codes = ",".join(sorted(f.code.value for f in findings if f.severity == "rejection"))
        r.rejections += [
            Rejection(RejectionReason.PRE_ADMISSION_DISCARDED, codes, m.message.type_name) for m in c.pending
        ]
        c.pending.clear()
        self._go(S.INCOMPATIBLE, codes, r)

    def _classify(self, ident: DeviceIdentity | None) -> tuple[BootTransition | None, FindingRecord | None]:
        prev = self.last_compatible_identity
        if ident is None:
            return None, None
        if prev is None:
            return BootTransition.FIRST_CONNECTION, None
        conflict = identity_conflict(prev, ident)
        if conflict is not None:
            return None, conflict
        if prev.boot_id == ident.boot_id:
            return BootTransition.SAME_BOOT_RECONNECT, None
        if (prev.board, prev.hw_revision) != (ident.board, ident.hw_revision):
            return BootTransition.HARDWARE_IDENTITY_CHANGED, None
        firmware = (
            "fw_name",
            "fw_version",
            "source_digest32",
            "model_digest",
            "build",
            "capabilities_raw",
            "protocol_minor",
            "pin_profile",
        )
        if any(getattr(prev, k) != getattr(ident, k) for k in firmware):
            return BootTransition.FIRMWARE_CHANGED, None
        return BootTransition.DEVICE_REBOOTED, None

    def _enter_boot(self, c: _Connection, boot_id: str) -> None:
        track = self.boots.pop(boot_id, None) or _BootTrack()
        self.boots[boot_id] = track
        while len(self.boots) > self.limits.boot_history:
            del self.boots[next(iter(self.boots))]
        c.boot = track

    def _check_boot_reuse(self, ss: BleSessionStart, t_ms: int) -> None:
        """Called on SESSION_START, before any key of the session is built. A later boot that drew the same
        boot_id is told apart by its own reports: the first session since boot, or sequences that went back. Device
        time that went back with no such report is the 49.7-day wraparound or a reuse; either way the records are
        given a new generation, so nothing is merged across the boundary (a separation never discards data)."""
        c = self._require_conn()
        track, report = c.boot_track, c.report
        if not track.had_session or report is None:
            track.had_session = True
            return
        evidence = []
        if ss.first_session:
            evidence.append("the device reports its first session since boot")
        if ss.next_inference_seq < track.inference_floor:
            evidence.append("the inference sequence went back")
        if ss.next_event_seq < track.event_floor:
            evidence.append("the event sequence went back")
        rebooted = bool(evidence)
        if track.max_device_ms is not None and t_ms < track.max_device_ms:
            evidence.append("device time went back")
        if not evidence:
            return
        track.next_generation()
        track.had_session = True
        code, transition = (
            (Finding.BOOT_ID_REUSE_DETECTED, BootTransition.DEVICE_REBOOTED)
            if rebooted
            else (Finding.DEVICE_TIME_REGRESSED, report.boot_transition)
        )
        finding = CompatibilityFindingModel(
            code=code.value,
            severity="warning",
            detail=f"boot_id {c.identity.boot_id} seen again, but {'; '.join(evidence)}: its records are kept as "
            f"boot generation {track.generation} and never merged with earlier ones",
        )
        c.report = report.model_copy(update={"findings": [*report.findings, finding], "boot_transition": transition})

    def _check_restated_identity(self, raw: bytes, r: GateResult) -> None:
        c = self._require_conn()
        a = assess_device_info(raw, transport=self.transport, policy=self.policy)
        if a.identity is None or a.identity != c.identity:
            self._fault(
                FaultReason.IDENTITY_CHANGED_MID_CONNECTION,
                "DEVICE_INFO differs from the identity assessed for this connection",
                r,
            )

    # ------------------------------------------------------------------------------------------ records
    def _on_message(self, m: StreamMessage, now_ms: int, r: GateResult) -> None:
        c = self._require_conn()
        if self.state is S.COMPATIBILITY_CHECKING:
            if m.message.type == P.T_DEVICE_INFO:
                c.pending.append(m)  # released (with everything held) if the assessment passes
                self._assess(m.raw, now_ms, r)
                return
            if len(c.pending) >= self.limits.pre_admission_capacity:
                dropped = c.pending.popleft()
                r.rejections.append(
                    Rejection(
                        RejectionReason.PRE_ADMISSION_DISCARDED, "pre-admission buffer full", dropped.message.type_name
                    )
                )
                r.gaps.append(
                    self._gap(
                        GapKind.PRE_ADMISSION_DROPPED,
                        1,
                        "record dropped before compatibility was established",
                        record_type=_record_type(dropped.message.type),
                    )
                )
            c.pending.append(m)
            return
        if not self.admitting:
            r.rejections.append(
                Rejection(RejectionReason.NOT_ADMITTING, f"connection is {self.state.value}", m.message.type_name)
            )
            return
        self._admit(m, now_ms, r)

    def _admit(self, m: StreamMessage, now_ms: int, r: GateResult) -> None:
        c = self._require_conn()
        ident = c.identity
        msg = m.message
        if msg.minor != ident.protocol_minor:
            self._fault(FaultReason.PROTOCOL_MINOR_CHANGED, f"1.{msg.minor} after 1.{ident.protocol_minor}", r)
            return
        if msg.synthetic != ident.synthetic_flag:
            self._fault(FaultReason.DATA_ORIGIN_CHANGED, "SYNTHETIC flag differs from the assessed identity", r)
            return
        if bool(msg.flags & P.F_DIAG_BUILD) != ident.diagnostic_flag:
            self._fault(FaultReason.BUILD_CHANGED, "DIAG_BUILD flag differs from the assessed identity", r)
            return
        rtype = _record_type(msg.type)
        if rtype is None:
            self._reject(
                RejectionReason.UNEXPECTED_RECORD_TYPE, f"{msg.type_name} is not a device record", r, msg.type_name
            )
            return
        needed = RECORD_TYPE_CAPABILITY.get(msg.type)
        if needed is not None and needed not in ident.capabilities:
            self._reject(
                RejectionReason.UNDECLARED_RECORD_TYPE,
                f"{msg.type_name} received but the device did not declare {needed}",
                r,
                msg.type_name,
            )
            return
        if rtype is RecordType.DEVICE_INFO:
            restated = assess_device_info(m.raw, transport=self.transport, policy=self.policy).identity
            if restated is None or restated != ident:
                self._fault(
                    FaultReason.IDENTITY_CHANGED_MID_CONNECTION,
                    "in-stream DEVICE_INFO differs from the assessed identity",
                    r,
                )
                return
        if rtype is RecordType.SESSION_START:
            if self.state is S.COMPATIBLE:
                self._go(S.STREAMING, "session started", r)
        elif self.state is not S.STREAMING:
            self._reject(
                RejectionReason.RECORD_BEFORE_SESSION_START,
                "records are admitted only within a session",
                r,
                msg.type_name,
            )
            return
        try:
            record = self._build(m, rtype, r)
        except (ValidationError, KeyError, TypeError, ValueError) as e:
            self._reject(RejectionReason.CONTRACT_VIOLATION, _summarise(e), r, msg.type_name)
            return
        if record is not None:
            r.admitted.append(record)

    def _reject(self, reason: RejectionReason, detail: str, r: GateResult, record_type: str | None = None) -> None:
        c = self._require_conn()
        c.rejected += 1
        r.rejections.append(Rejection(reason, detail, record_type))
        r.gaps.append(
            self._gap(
                GapKind.REJECTED_RECORDS,
                1,
                f"{reason.value}: {detail}"[:200],
                record_type=_record_type_or_none(record_type),
            )
        )
        if c.rejected > self.limits.max_rejected_records:
            self._fault(FaultReason.REJECTED_RECORD_BUDGET_EXCEEDED, f"{c.rejected} rejected records", r)

    def _provenance(self, m: StreamMessage, rtype: RecordType, key: str) -> RecordProvenance:
        c = self.conn
        if c is None or c.assessment is None or c.assessment.data_origin is None:
            raise RuntimeError("provenance requested without an assessed connection")
        return RecordProvenance(
            origin=c.assessment.data_origin,
            record_type=rtype,
            record_key=key,
            boot_id=c.identity.boot_id,
            connection_id=c.connection_id,
            ble_session_id=c.ble_session_id,
            transport_seq=m.transport_seq,
            boot_generation=c.boot_track.generation,
            protocol_minor=m.message.minor,
            device_built_ms=m.message.t_ms,
            received_at=self._utc_now(),
            snapshot=m.message.snapshot,
            diagnostic_build=c.identity.diagnostic_flag,
        )

    def _build(self, m: StreamMessage, rtype: RecordType, r: GateResult) -> AdmittedRecord | None:
        c = self._require_conn()
        msg, d = m.message, m.data
        ss = M.to_session_start(d) if rtype is RecordType.SESSION_START else None
        if ss is not None:
            self._check_boot_reuse(ss, msg.t_ms)  # before any key of this session is built
        boot, track = c.boot_ref, c.boot_track
        track.observe(msg.t_ms)
        if ss is not None:
            track.inference_floor = max(track.inference_floor, ss.next_inference_seq)
            track.event_floor = max(track.event_floor, ss.next_event_seq)
            c.ble_session_id = ss.session_id
            self._session_gaps(ss.events_missed, ss.inference_missed, ss.disconnected_ms, r)
            c.last_inference_seq = ss.next_inference_seq - 1 if ss.next_inference_seq else None
            c.last_event_seq = ss.next_event_seq - 1 if ss.next_event_seq else None
            return SessionStartRecord(
                provenance=self._provenance(m, rtype, f"ses:{boot}:{ss.session_id}:{c.connection_id}"),
                session_start=ss,
            )
        if rtype is RecordType.DEVICE_INFO:
            return DeviceInfoRecord(
                provenance=self._provenance(m, rtype, f"dvi:{boot}"), device_info=M.to_device_info(c.identity)
            )
        if rtype is RecordType.INFERENCE:
            w = M.to_inference_window(msg, d)
            self._seq_gap(w.device_seq, "inference", msg.snapshot, r)
            track.observe(msg.t_ms, inference_seq=w.device_seq)
            return InferenceWindowRecord(
                provenance=self._provenance(m, rtype, f"inf:{boot}:{w.device_seq}"),
                window=w,
                window_end=M.receipt_bounded(self._utc_now(), msg.t_ms, w.window_end_device_ms, bounded_delivery=True),
            )
        if rtype is RecordType.DEVICE_STATUS:
            st = M.to_device_status(msg, d)
            if st.hardware is not None and (st.hardware.board, st.hardware.hw_revision) != (
                c.identity.board,
                c.identity.hw_revision,
            ):
                self._fault(
                    FaultReason.IDENTITY_INCONSISTENT_ACROSS_RECORDS,
                    "DEVICE_STATUS names another board or revision than DEVICE_INFO",
                    r,
                )
                return None
            return DeviceStatusRecord(
                provenance=self._provenance(m, rtype, f"sts:{boot}:{msg.t_ms}:{M.body_digest(msg.body)}"),
                status=st,
                built=M.receipt_bounded(self._utc_now(), msg.t_ms, msg.t_ms, bounded_delivery=True),
            )
        if rtype is RecordType.EVENT:
            ev = M.to_device_event(d)
            self._seq_gap(ev.event_seq, "event", False, r)
            track.observe(msg.t_ms, event_seq=ev.event_seq)
            return DeviceEventRecord(
                provenance=self._provenance(m, rtype, f"evt:{boot}:{ev.event_seq}"),
                event=ev,
                occurred=M.receipt_bounded(self._utc_now(), msg.t_ms, ev.event_device_ms, bounded_delivery=False),
            )
        if rtype is RecordType.COMM_DIAG:
            diag = M.to_link_diagnostics(d)
            if not diag.encrypted and not self.wired_bench:
                self._fault(FaultReason.LINK_NOT_ENCRYPTED, "the device reports an unencrypted link", r)
                return None
            return LinkDiagnosticsRecord(
                provenance=self._provenance(m, rtype, f"cdg:{boot}:{msg.t_ms}:{M.body_digest(msg.body)}"),
                diagnostics=diag,
            )
        resp = M.to_command_response(d)
        return CommandResponseRecord(
            provenance=self._provenance(m, rtype, f"rsp:{c.connection_id}:{c.ble_session_id}:{resp.request_id}"),
            response=resp,
        )

    # ------------------------------------------------------------------------------------------- gaps
    def _gap(
        self,
        kind: GapKind,
        n: int | None,
        detail: str,
        *,
        record_type: RecordType | None = None,
        first: int | None = None,
        last: int | None = None,
        duration_ms: int | None = None,
    ) -> DataGap:
        c = self.conn
        assessed = c is not None and c.boot is not None and c.assessment is not None and c.assessment.identity
        return DataGap(
            kind=kind,
            boot_id=c.identity.boot_id if c is not None and assessed else None,
            boot_generation=c.boot_track.generation if c is not None and assessed else None,
            connection_id=c.connection_id if c else None,
            records_missing=n,
            record_type=record_type,
            first_missing_seq=first,
            last_missing_seq=last,
            device_duration_ms=duration_ms,
            detected_at=self._utc_now(),
            detail=detail[:200],
        )

    def _session_gaps(
        self, events_missed: int, inference_missed: int, disconnected_ms: int | None, r: GateResult
    ) -> None:
        if inference_missed:
            r.gaps.append(
                self._gap(
                    GapKind.DEVICE_REPORTED_MISSED,
                    inference_missed,
                    "inference windows produced but not delivered",
                    record_type=RecordType.INFERENCE,
                )
            )
        if events_missed:
            r.gaps.append(
                self._gap(
                    GapKind.DEVICE_REPORTED_MISSED,
                    events_missed,
                    "events produced but not delivered",
                    record_type=RecordType.EVENT,
                )
            )
        if disconnected_ms is not None:
            r.gaps.append(
                self._gap(GapKind.DISCONNECTED_INTERVAL, None, "the device had no session", duration_ms=disconnected_ms)
            )

    def _seq_gap(self, seq: int, what: str, snapshot: bool, r: GateResult) -> None:
        c = self._require_conn()
        attr = "last_inference_seq" if what == "inference" else "last_event_seq"
        last: int | None = getattr(c, attr)
        if snapshot:  # a re-sent window: may repeat or precede the next sequence
            return
        if last is not None and seq > last + 1:
            kind = GapKind.INFERENCE_SEQUENCE_GAP if what == "inference" else GapKind.EVENT_SEQUENCE_GAP
            rtype = RecordType.INFERENCE if what == "inference" else RecordType.EVENT
            r.gaps.append(
                self._gap(
                    kind,
                    seq - last - 1,
                    f"{what} sequence jumped within the boot",
                    record_type=rtype,
                    first=last + 1,
                    last=seq - 1,
                )
            )
        if last is None or seq > last:
            setattr(c, attr, seq)


_TYPES: Final = {
    P.T_SESSION_START: RecordType.SESSION_START,
    P.T_DEVICE_INFO: RecordType.DEVICE_INFO,
    P.T_INFERENCE: RecordType.INFERENCE,
    P.T_DEVICE_STATUS: RecordType.DEVICE_STATUS,
    P.T_EVENT: RecordType.EVENT,
    P.T_COMM_DIAG: RecordType.COMM_DIAG,
    P.T_CMD_RESPONSE: RecordType.CMD_RESPONSE,
}


def _record_type(t: int) -> RecordType | None:
    return _TYPES.get(t)


def _record_type_or_none(name: str | None) -> RecordType | None:
    try:
        return RecordType(name) if name else None
    except ValueError:
        return None


def _summarise(e: Exception) -> str:
    """A short, value-free description of a validation failure (never echoes record content)."""
    if isinstance(e, ValidationError):
        parts = [f"{'.'.join(str(p) for p in err['loc'])}: {err['type']}" for err in e.errors()[:3]]
        return "; ".join(parts)[:200]
    return type(e).__name__
