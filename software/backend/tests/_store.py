"""Test support for the store, ingestion and gateway tests: a deterministic key protector and batch builders.

``FakeProtector`` stands in for DPAPI where a test needs determinism or a failure mode (wrong secret, unavailable
protector). It is a test fixture only: it lives in ``tests/`` and the application never uses it. The real DPAPI
protector is exercised by ``test_security_keys.py`` and by the end-to-end encryption tests.
"""

from __future__ import annotations

import hashlib
import hmac
import itertools
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from auralis_ble import protocol as P
from sqlalchemy import Connection

import _wire as W
from _harness import Clock, new_harness
from auralis_backend.ble.compatibility import CompatibilityPolicy, TransportKind
from auralis_backend.ble.gate import GateResult
from auralis_backend.ble.mapping import to_device_info
from auralis_backend.domain.application import ConsentPurpose
from auralis_backend.domain.common import DataOrigin
from auralis_backend.persistence.batches import ConnectionEvent, DeviceRef, IngestEnvelope, WriteBatch
from auralis_backend.persistence.store import StorageConfig, TelemetryStore
from auralis_backend.security.keys import KEY_PROTECTOR_UNAVAILABLE, KEY_UNAVAILABLE, KeyManagementError

SYN = P.F_SYNTHETIC
SIM = frozenset({DataOrigin.SIMULATED})
LIVE = frozenset({DataOrigin.DEVICE_LIVE})


class FakeProtector:
    """Reversible, authenticated stand-in for DPAPI (XOR with a SHAKE-256 stream; HMAC-SHA256 tag)."""

    name = "test_fake_protector"

    def __init__(self, secret: bytes = b"test-secret", *, available: bool = True) -> None:
        self._secret = secret
        self.available = available
        self.calls = 0

    def _stream(self, n: int) -> bytes:
        return hashlib.shake_256(self._secret).digest(n)

    def protect(self, plaintext: bytes) -> bytes:
        self.calls += 1
        if not self.available:
            raise KeyManagementError(KEY_PROTECTOR_UNAVAILABLE, "fake protector unavailable")
        body = bytes(a ^ b for a, b in zip(plaintext, self._stream(len(plaintext)), strict=True))
        return hmac.new(self._secret, body, hashlib.sha256).digest() + body

    def unprotect(self, blob: bytes) -> bytes:
        self.calls += 1
        if not self.available:
            raise KeyManagementError(KEY_PROTECTOR_UNAVAILABLE, "fake protector unavailable")
        tag, body = blob[:32], blob[32:]
        if not hmac.compare_digest(tag, hmac.new(self._secret, body, hashlib.sha256).digest()):
            raise KeyManagementError(KEY_UNAVAILABLE, "fake protector refused the blob")
        return bytes(a ^ b for a, b in zip(body, self._stream(len(body)), strict=True))


def make_store(
    directory: Path, protector: FakeProtector | None = None, *, consent: bool = True, **config: object
) -> TelemetryStore:
    """An open store. ``consent``: the synthetic user has consented to local storage, through the same call the
    application makes; without it the store refuses every record."""
    store = TelemetryStore(
        StorageConfig(directory, **config),  # type: ignore[arg-type]
        protector or FakeProtector(),
        clock=Clock(datetime(2026, 12, 1, 12, 0, tzinfo=UTC)),
    )
    store.open()
    if consent:
        store.change_consent(ConsentPurpose.LOCAL_STORAGE, "granted")
    return store


_batch_ids = itertools.count(1)


def batch(*envelopes: IngestEnvelope, batch_id: str | None = None) -> WriteBatch:
    return WriteBatch(batch_id or f"bat_{next(_batch_ids):024x}", envelopes)


class Session:
    """Drives a simulated DeviceLink (synthetic records) and packages its output as envelopes for one device."""

    def __init__(self, ref: DeviceRef, *, info: W.Info | None = None, clock: Clock | None = None) -> None:
        self.ref = ref
        self.clock = clock or Clock()
        # A physical-transport device carrying SYNTHETIC-flagged records yields device_synthetic data (the policy
        # must allow it); a simulated transport yields simulated data.
        physical = ref.transport_kind is TransportKind.PHYSICAL_BLE
        self.origin = DataOrigin.DEVICE_SYNTHETIC if physical else DataOrigin.SIMULATED
        self.h = new_harness(
            self.clock,
            transport=ref.transport_kind,
            policy=CompatibilityPolicy(allow_synthetic_device_data=True) if physical else None,
        )
        self.info = info or W.Info()
        self.seq = 0
        self.event_seq = 0

    @property
    def connection_id(self) -> str:
        assert self.h.link.conn is not None
        return self.h.link.conn.connection_id

    def envelope(self, r: GateResult, *events: ConnectionEvent) -> IngestEnvelope:
        ident = self.h.link.assessed_identity()
        report = self.h.link.compatibility
        return IngestEnvelope(
            self.ref,
            self.origin,
            tuple(r.admitted),
            tuple((f"gap_{i:08x}_{id(g):016x}", g) for i, g in enumerate(r.gaps)),
            tuple(events),
            self.h.link.boot_snapshot(),
            to_device_info(ident) if ident is not None and report and report.verdict == "compatible" else None,
            60,
        )

    def start(self, *, info: W.Info | None = None, **session: object) -> IngestEnvelope:
        """Connect, read DEVICE_INFO, SESSION_START; returns the envelope with opened/assessed events."""
        if info is not None:
            self.info = info
        r = self.h.connect()
        cid = self.connection_id
        r.extend(self.h.read_info(self.info, flags=SYN))
        r.extend(self.h.send(P.T_SESSION_START, W.session_start_body(**session), flags=SYN))  # type: ignore[arg-type]
        now = self.clock.now
        return self.envelope(
            r,
            ConnectionEvent("opened", cid, now),
            ConnectionEvent("assessed", cid, now, self.h.link.compatibility),
        )

    def windows(self, n: int, *, start: int | None = None) -> IngestEnvelope:
        r = GateResult()
        if start is not None:
            self.seq = start
        for _ in range(n):
            self.h.now_ms += 5000
            r.extend(self.h.send(P.T_INFERENCE, W.inference_body(seq=self.seq, window_end_ms=self.h.now_ms), flags=SYN))
            self.seq += 1
        return self.envelope(r)

    def send(self, type_: int, body: bytes, *, t_ms: int | None = None) -> IngestEnvelope:
        return self.envelope(self.h.send(type_, body, flags=SYN, t_ms=t_ms))

    def stop(self, cause: str = "link_lost") -> IngestEnvelope:
        cid = self.connection_id
        r = self.h.link.disconnected(cause)
        return self.envelope(r, ConnectionEvent("closed", cid, self.clock.now, cause=cause))


def device(store: TelemetryStore, peer: str = "peer-synthetic-01") -> DeviceRef:
    return store.ensure_device(TransportKind.SIMULATED, peer).ref


#: What 0004_session_history added, in the order that undoes it.
UNDO_SESSION_HISTORY = (
    "DROP TRIGGER tr_idempotency_records_insert",
    "DROP TRIGGER tr_idempotency_records_delete",
    "DROP TABLE user_annotations",
    "DROP TABLE annotation_usage",
    "DROP INDEX ix_connections_recording_session_pk",
    "DROP INDEX ix_gaps_recording_session_pk",
    "DROP INDEX ix_records_inference_state",
    "DROP INDEX ix_records_status_time",
    "ALTER TABLE deletion_audit DROP COLUMN annotations_deleted",
    *(
        f"ALTER TABLE recording_sessions DROP COLUMN {column}"
        for column in (
            "last_window_ms",
            "first_window_ms",
            "unobserved_ms",
            "windows_missing",
            "windows_not_ready",
            "windows_withheld",
            "windows_valid",
        )
    ),
    "UPDATE alembic_version SET version_num = '0003_device_management'",
)


#: What 0005_session_analytics added.
UNDO_SESSION_ANALYTICS = (
    "DROP TRIGGER tr_records_window_hours",
    "DROP TABLE window_hours",
    "DROP INDEX ix_records_window_outcome",
    "DROP INDEX ix_records_withheld_reasons",
    "UPDATE alembic_version SET version_num = '0004_session_history'",
)


#: What 0006_consent_privacy added.
UNDO_CONSENT_PRIVACY = (
    "DROP TABLE consent_records",
    "DROP TABLE privacy_events",
    "DROP TABLE retention_settings",
    "DROP INDEX ix_records_conflict_of",
    "ALTER TABLE recording_sessions DROP COLUMN expiring_at",
    "ALTER TABLE recording_sessions DROP COLUMN stored_records",
    "UPDATE alembic_version SET version_num = '0005_session_analytics'",
)


def hours_counted_from_records(conn: Connection) -> list[tuple[Any, ...]]:
    """What ``window_hours`` must hold, counted from the payloads of the stored windows without SQL arithmetic."""
    hours: dict[tuple[int, str], list[int]] = {}
    for pk, at, payload in conn.exec_driver_sql(
        "SELECT recording_session_pk, received_at, payload_json FROM records "
        "WHERE record_type = 'inference' AND is_conflict = 0"
    ):
        window = json.loads(payload)["window"]
        counts = hours.setdefault((pk, at.partition(":")[0]), [0, 0, 0, 0])
        counts[("valid", "withheld", "not_ready").index(window["inference"]["state"])] += 1
        counts[3] += window["inference"]["state"] == "valid" and window["decision"]["smoothed_alert"]
    return sorted((*key, *counts) for key, counts in hours.items())


def stored_hours(conn: Connection) -> list[tuple[Any, ...]]:
    columns = "recording_session_pk, hour, windows_valid, windows_withheld, windows_not_ready, windows_positive"
    return [tuple(r) for r in conn.exec_driver_sql(f"SELECT {columns} FROM window_hours ORDER BY 1, 2")]  # noqa: S608


def undo_consent_privacy(conn: Connection) -> None:
    """Turn a current database into what the release before consent and retention wrote (0005), rows kept."""
    for statement in UNDO_CONSENT_PRIVACY:
        conn.exec_driver_sql(statement)


def undo_session_analytics(conn: Connection) -> None:
    """Turn a current database into what the release before session analytics wrote (0004), rows kept."""
    undo_consent_privacy(conn)
    for statement in UNDO_SESSION_ANALYTICS:
        conn.exec_driver_sql(statement)


def undo_session_history(conn: Connection) -> None:
    """Turn a current database into what the release before session history wrote (0003), rows kept."""
    undo_session_analytics(conn)
    for statement in UNDO_SESSION_HISTORY:
        conn.exec_driver_sql(statement)


def later(dt: datetime, **kw: float) -> datetime:
    return dt + timedelta(**kw)


def no_secret_in(blob: bytes, *secrets: bytes) -> bool:
    return not any(s in blob for s in secrets)


Predicate = Callable[[], bool]
