"""Relational schema of the gateway store (SQLAlchemy Core). The Alembic history in ``migrations/`` creates it; a
test compares the migrated database with this metadata so the two cannot drift.

Identity (backend-data-contracts.md section 4.1): a device record is identified by ``(device, record_key)``, and its
content by ``content_digest`` (SHA-256 of the canonical device-reported content; provenance and the gateway's
receipt-derived time bounds are excluded, because they differ between deliveries of one record).

* ``UNIQUE (device_pk, record_key, content_digest)``: an identical re-delivery inserts nothing.
* the same ``record_key`` with another digest is inserted as well, with ``is_conflict = 1`` and ``conflict_of`` naming
  the first row of that key: kept, flagged, never overwritten.

Every row that the synchronisation feed exposes is announced by a ``change_log`` row written in the same transaction,
so the feed never names an uncommitted record. ``change_seq`` is ``INTEGER PRIMARY KEY AUTOINCREMENT``: strictly
increasing and never reused, and with the single writer, assigned in commit order.

Indexes serve the documented queries only: history pages by session and sequence, session lists by device and time,
the feed by sequence (overall, per device and per origin), gaps by session and kind, annotations and connections by
session, record identity lookups, and the counts of the analytics (outcome of a window, reasons of a withheld one).
"""

from __future__ import annotations

from typing import Final

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    text,
)

#: SQL ``IN`` list of the data origins (DataOrigin).
_ORIGINS: Final = "('device_live', 'device_synthetic', 'simulated')"

#: The smoothed alert of an inference window (1, 0, or null for a window without a decision) and the reason bits of its
#: inference state, read from its payload. SQLite uses an index on an expression only for the same expression, so the
#: indexes below and the queries of ``persistence/analytics.py`` share these texts.
SMOOTHED_ALERT_SQL: Final = "json_extract(payload_json, '$.window.decision.smoothed_alert')"
REASON_BITS_SQL: Final = "json_extract(payload_json, '$.window.inference.reasons_raw')"

metadata = MetaData(
    naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_N_name)s",
        "uq": "uq_%(table_name)s_%(column_0_N_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        "pk": "pk_%(table_name)s",
    }
)

#: Store-level values: schema identity, cursor epoch, synchronisation feed floor.
storage_metadata = Table(
    "storage_metadata",
    metadata,
    Column("name", String(64), primary_key=True),
    Column("value", Text, nullable=False),
)

#: Audit trail of storage operations (no physiological values, no keys).
storage_events = Table(
    "storage_events",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("at", String(40), nullable=False),
    Column("kind", String(48), nullable=False),
    Column("detail", Text, nullable=False),
)

devices = Table(
    "devices",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("device_id", String(48), nullable=False, unique=True),
    Column("transport_kind", String(24), nullable=False),
    Column("peer_ref", String(128), nullable=False),
    Column("registered_at", String(40), nullable=False),
    Column("last_seen_at", String(40), nullable=True),
    #: The last compatible DEVICE_INFO (JSON), restored into the gate so a same-boot identity conflict is still refused
    #: after a gateway restart.
    Column("last_identity_json", Text, nullable=True),
    #: User-chosen label (personal data; application API). Null: no name. Added by 0003_device_management.
    Column("display_name", String(64), nullable=True),
    #: When the device was revoked through the application API; null while it is not. A revoked device keeps its
    #: records; the gateway refuses its connections. Added by 0003_device_management.
    Column("revoked_at", String(40), nullable=True),
    #: Set when a backup restore brought the registration back: its trust as of now cannot be established (the device
    #: may have been revoked after the backup was written), so it is not connected until an operator registers it
    #: again (``register_device`` for the same peer), which clears this. Null: trusted. Added by 0003_device_management.
    Column("reauthorisation_required_at", String(40), nullable=True),
    UniqueConstraint("transport_kind", "peer_ref"),
    CheckConstraint("transport_kind IN ('physical_ble', 'simulated')", name="transport_kind"),
)

#: The gate's per-boot evidence (backend-data-contracts.md section 4.1, rule 6), restored at start-up.
boots = Table(
    "boots",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("device_pk", Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=False),
    Column("boot_id", String(8), nullable=False),
    Column("generation", Integer, nullable=False),
    Column("had_session", Boolean, nullable=False),
    Column("inference_floor", Integer, nullable=False),
    Column("event_floor", Integer, nullable=False),
    Column("max_device_ms", Integer, nullable=True),
    #: Order of last use (the gate forgets the least recently seen boot first).
    Column("touched_seq", Integer, nullable=False),
    UniqueConstraint("device_pk", "boot_id"),
    CheckConstraint("generation >= 0 AND inference_floor >= 0 AND event_floor >= 0", name="non_negative"),
)

recording_sessions = Table(
    "recording_sessions",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("session_id", String(48), nullable=False, unique=True),
    Column("device_pk", Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=False),
    Column("boot_id", String(8), nullable=False),
    Column("boot_generation", Integer, nullable=False),
    Column("origin", String(24), nullable=False),
    Column("state", String(16), nullable=False),
    Column("termination_cause", String(48), nullable=True),
    Column("first_received_at", String(40), nullable=False),
    Column("last_received_at", String(40), nullable=False),
    Column("closed_at", String(40), nullable=True),
    Column("local_utc_offset_minutes", Integer, nullable=True),
    Column("protocol_minor", Integer, nullable=False),
    Column("hardware_line", String(48), nullable=True),
    Column("board", String(40), nullable=True),
    Column("hw_revision", String(40), nullable=True),
    Column("fw_version", String(16), nullable=True),
    Column("source_digest32", String(8), nullable=True),
    Column("model_identity", String(40), nullable=True),
    Column("diagnostic_build", Boolean, nullable=False),
    #: Device-time unwrapping state (u32 milliseconds wrap after 49.7 days).
    Column("last_device_ms", Integer, nullable=True),
    Column("device_ms_wraps", Integer, nullable=False, default=0),
    #: Records that arrived after the session was closed (kept; counted).
    Column("late_records", Integer, nullable=False, default=0),
    #: Coverage totals of the session, updated in the transaction that stores the window or gap they count (so a list
    #: of sessions never counts records). Windows by inference state, conflicting re-deliveries not counted again.
    #: Added by 0004_session_history, like the four columns after them.
    Column("windows_valid", Integer, nullable=False, server_default=text("0")),
    Column("windows_withheld", Integer, nullable=False, server_default=text("0")),
    Column("windows_not_ready", Integer, nullable=False, server_default=text("0")),
    #: Sum of the known inference counts of device-reported and sequence gaps.
    Column("windows_missing", Integer, nullable=False, server_default=text("0")),
    #: Sum of the device-reported durations without a session; null while the device has reported none.
    Column("unobserved_ms", Integer, nullable=True),
    #: Earliest and latest window end on the unwrapped device clock; null before the first window.
    Column("first_window_ms", Integer, nullable=True),
    Column("last_window_ms", Integer, nullable=True),
    #: Records of every type stored for the session, conflicting re-deliveries included (the privacy summary adds them
    #: up). Added by 0006_consent_privacy, like the column after it.
    Column("stored_records", Integer, nullable=False, server_default=text("0")),
    #: When the session expired (``persistence/retention.py``); null for every session that exists for a reader. The
    #: rest of a marked session is being erased, and no query may return anything of it (``KEPT``).
    Column("expiring_at", String(40), nullable=True),
    UniqueConstraint("device_pk", "boot_id", "boot_generation"),
    CheckConstraint(f"origin IN {_ORIGINS}", name="origin"),
    CheckConstraint("state IN ('active', 'idle', 'closed')", name="state"),
    CheckConstraint("(state = 'closed') = (termination_cause IS NOT NULL)", name="termination"),
    Index(None, "device_pk", "first_received_at"),
    Index(None, "origin", "first_received_at"),
)

connections = Table(
    "connections",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("connection_id", String(48), nullable=False, unique=True),
    Column("device_pk", Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=False),
    Column("recording_session_pk", Integer, ForeignKey("recording_sessions.id", ondelete="SET NULL"), nullable=True),
    Column("opened_at", String(40), nullable=False),
    Column("closed_at", String(40), nullable=True),
    Column("close_cause", String(64), nullable=True),
    Column("verdict", String(16), nullable=True),
    Column("boot_transition", String(32), nullable=True),
    Column("compatibility_json", Text, nullable=True),
    CheckConstraint("verdict IS NULL OR verdict IN ('compatible', 'incompatible')", name="verdict"),
    Index(None, "device_pk", "opened_at"),
    Index(None, "recording_session_pk"),
)

records = Table(
    "records",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("device_pk", Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=False),
    Column("recording_session_pk", Integer, ForeignKey("recording_sessions.id", ondelete="CASCADE"), nullable=False),
    Column("connection_pk", Integer, ForeignKey("connections.id", ondelete="SET NULL"), nullable=True),
    Column("record_type", String(24), nullable=False),
    Column("record_key", String(160), nullable=False),
    Column("content_digest", String(64), nullable=False),
    Column("origin", String(24), nullable=False),
    Column("boot_id", String(8), nullable=False),
    Column("boot_generation", Integer, nullable=False),
    #: inference device_seq or event event_seq (null for records without a device sequence)
    Column("device_seq", Integer, nullable=True),
    Column("device_built_ms", Integer, nullable=False),
    Column("device_time_unwrapped_ms", Integer, nullable=False),
    Column("received_at", String(40), nullable=False),
    Column("protocol_minor", Integer, nullable=False),
    Column("snapshot", Boolean, nullable=False),
    #: inference.state for inference windows (valid / withheld / not_ready); never inferred for other types
    Column("inference_state", String(16), nullable=True),
    Column("is_conflict", Boolean, nullable=False),
    Column("conflict_of", Integer, ForeignKey("records.id", ondelete="CASCADE"), nullable=True),
    Column("payload_json", Text, nullable=False),
    UniqueConstraint("device_pk", "record_key", "content_digest"),
    CheckConstraint(f"origin IN {_ORIGINS}", name="origin"),
    CheckConstraint("is_conflict = (conflict_of IS NOT NULL)", name="conflict"),
    CheckConstraint(
        "inference_state IS NULL OR (record_type = 'inference' AND inference_state IN ('valid', 'withheld', "
        "'not_ready'))",
        name="inference_state",
    ),
    # Identity lookups by (device_pk, record_key) use the unique index above (its leading columns).
    Index(None, "recording_session_pk", "record_type", "device_seq"),
    # History pages that the index above cannot serve in order: windows of one state, and status records (which have
    # no device sequence) by device time. Partial, so other record types do not maintain them.
    Index(
        "ix_records_inference_state",
        "recording_session_pk",
        "inference_state",
        "device_seq",
        sqlite_where=text("record_type = 'inference'"),
    ),
    Index(
        "ix_records_status_time",
        "recording_session_pk",
        "device_time_unwrapped_ms",
        sqlite_where=text("record_type = 'device_status'"),
    ),
    # Analytics: windows by outcome and receipt time (cut ends of a trend) with their sequence numbers (episodes), and
    # the reason bits of the withheld windows. Added by 0005_session_analytics.
    Index(
        "ix_records_window_outcome",
        "recording_session_pk",
        "is_conflict",
        "inference_state",
        text(SMOOTHED_ALERT_SQL),
        "received_at",
        "device_seq",
        sqlite_where=text("record_type = 'inference'"),
    ),
    Index(
        "ix_records_withheld_reasons",
        "recording_session_pk",
        text(REASON_BITS_SQL),
        sqlite_where=text("inference_state = 'withheld' AND is_conflict = 0"),
    ),
    # The foreign key ``conflict_of``: without an index SQLite reads every record for each one it deletes. Added by
    # 0006_consent_privacy.
    Index(None, "conflict_of", sqlite_where=text("conflict_of IS NOT NULL")),
)

#: Restricts a query on ``recording_sessions`` to the sessions that exist for a reader: not expired ones.
KEPT: Final = recording_sessions.c.expiring_at.is_(None)

#: The windows of each session by the UTC hour of their receipt (the first 13 characters of ``received_at``): what a
#: trend adds up instead of every window. Counted like the coverage of the session, without conflicting re-deliveries.
#: The trigger ``tr_records_window_hours`` (revision 0005) adds a window in the statement that stores it, records are
#: never changed, and a session is only ever deleted whole, with its hours: the counts always equal the records.
window_hours = Table(
    "window_hours",
    metadata,
    Column("recording_session_pk", Integer, ForeignKey("recording_sessions.id", ondelete="CASCADE"), primary_key=True),
    Column("hour", String(13), primary_key=True),
    Column("windows_valid", Integer, nullable=False),
    Column("windows_withheld", Integer, nullable=False),
    Column("windows_not_ready", Integer, nullable=False),
    #: Valid windows with a positive smoothed alert.
    Column("windows_positive", Integer, nullable=False),
    CheckConstraint("windows_positive BETWEEN 0 AND windows_valid", name="windows_positive"),
    CheckConstraint("windows_withheld >= 0 AND windows_not_ready >= 0", name="windows"),
    sqlite_with_rowid=False,
)

gaps = Table(
    "gaps",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("gap_id", String(48), nullable=False, unique=True),
    Column("device_pk", Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=False),
    Column("recording_session_pk", Integer, ForeignKey("recording_sessions.id", ondelete="CASCADE"), nullable=True),
    Column("connection_pk", Integer, ForeignKey("connections.id", ondelete="SET NULL"), nullable=True),
    Column("kind", String(40), nullable=False),
    Column("record_type", String(24), nullable=True),
    Column("records_missing", Integer, nullable=True),
    Column("detected_at", String(40), nullable=False),
    Column("payload_json", Text, nullable=False),
    CheckConstraint("records_missing IS NULL OR records_missing >= 0", name="records_missing"),
    Index(None, "recording_session_pk", "kind"),
    Index(None, "recording_session_pk"),  # a session's gaps in commit order (history pages), without a sort
    Index(None, "device_pk", "detected_at"),
)

#: Annotations the user adds to a recording session (application API; encrypted at rest like every table). They are
#: application data: never part of the device's records or the change feed, and deleted with their session.
user_annotations = Table(
    "user_annotations",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("annotation_id", String(48), nullable=False, unique=True),
    Column("recording_session_pk", Integer, ForeignKey("recording_sessions.id", ondelete="CASCADE"), nullable=False),
    #: Gateway clock at the commit.
    Column("created_at", String(40), nullable=False),
    #: When the annotated moment happened, as the user states it; null if not stated.
    Column("occurred_at", String(40), nullable=True),
    Column("category", String(16), nullable=False),
    Column("text", Text, nullable=False),
    CheckConstraint("category IN ('note', 'activity', 'context')", name="category"),
    CheckConstraint("length(text) BETWEEN 1 AND 500", name="text"),
    Index(None, "recording_session_pk"),
)

#: The storage charged to user annotations and to the idempotency records of their creation: one row, kept by triggers
#: (revision 0004) in the transaction of whatever adds or removes such a row, compared with
#: ``StorageConfig.max_annotation_bytes`` by the transaction that adds one.
#:
#: The charge is a budget, not a measurement. SQLite allocates pages of 4096 bytes, 4016 of them usable under SQLCipher,
#: and a row that does not fit the rest of a page leaves that rest empty: up to about 2.05 times the cell for rows of
#: the size of an annotation. An annotation is therefore charged 400 bytes (2.1 times its fixed columns and its two
#: index entries, and its share of the interior pages) and 2.1 bytes per byte of its UTF-8 text; an idempotency record
#: 1024 bytes (about 485 measured). Not covered: the write-ahead log, and pages that deletions without a ``VACUUM``
#: leave partly filled (the store-wide limit counts both).
annotation_usage = Table(
    "annotation_usage",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("charged_bytes", Integer, nullable=False),
    CheckConstraint("id = 1", name="single_row"),
    CheckConstraint("charged_bytes >= 0", name="charged_bytes"),
)

change_log = Table(
    "change_log",
    metadata,
    Column("change_seq", Integer, primary_key=True, autoincrement=True),
    Column("device_pk", Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=False),
    Column("origin", String(24), nullable=False),
    Column("kind", String(16), nullable=False),
    Column("entity_ref", String(64), nullable=False),
    Column("session_id", String(48), nullable=True),
    Column("committed_at", String(40), nullable=False),
    CheckConstraint(f"origin IN {_ORIGINS}", name="origin"),
    CheckConstraint("kind IN ('record', 'gap', 'session', 'tombstone')", name="kind"),
    Index(None, "origin", "change_seq"),
    Index(None, "device_pk", "change_seq"),
    Index(None, "session_id"),
    sqlite_autoincrement=True,
)

#: Committed write batches: a retried batch whose transaction had committed is recognised and not applied twice.
ingest_batches = Table(
    "ingest_batches",
    metadata,
    Column("batch_id", String(48), primary_key=True),
    Column("committed_at", String(40), nullable=False),
    Column("records_inserted", Integer, nullable=False),
    Column("duplicates", Integer, nullable=False),
    Column("conflicts", Integer, nullable=False),
    Column("gaps_inserted", Integer, nullable=False),
)

#: Cumulative counters, updated in the transaction of the change they count (exact across retries and restarts).
ingest_counters = Table(
    "ingest_counters",
    metadata,
    Column("name", String(48), primary_key=True),
    Column("value", Integer, nullable=False),
)

#: Durable positions of internal synchronisation consumers.
sync_checkpoints = Table(
    "sync_checkpoints",
    metadata,
    Column("consumer_id", String(64), primary_key=True),
    Column("scope_digest", String(32), primary_key=True),
    Column("position", Integer, nullable=False),
    Column("updated_at", String(40), nullable=False),
    CheckConstraint("position >= 0", name="position"),
)

#: Deletions and retention runs: request scope, counts and time only.
deletion_audit = Table(
    "deletion_audit",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("at", String(40), nullable=False),
    Column("reason", String(32), nullable=False),
    Column("sessions_deleted", Integer, nullable=False),
    Column("records_deleted", Integer, nullable=False),
    Column("gaps_deleted", Integer, nullable=False),
    Column("annotations_deleted", Integer, nullable=False, server_default=text("0")),
    CheckConstraint("reason IN ('retention', 'deletion_request')", name="reason"),
)

#: Enrolled application clients (ADR-B11): one row per enrolment, which is also one refresh-credential family.
#: Credentials are never stored, only their digests (``auth_refresh_tokens``); a revoked client keeps its row until
#: the retention purge so the operator can see why it ended.
auth_clients = Table(
    "auth_clients",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("client_id", String(48), nullable=False, unique=True),
    Column("label", String(64), nullable=False),
    Column("scopes", String(64), nullable=False),
    Column("origin", String(255), nullable=False),
    Column("created_at", String(40), nullable=False),
    Column("refreshed_at", String(40), nullable=False),
    Column("absolute_expires_at", String(40), nullable=False),
    Column("refresh_generation", Integer, nullable=False),
    Column("revoked_at", String(40), nullable=True),
    Column("revoke_reason", String(32), nullable=True),
    CheckConstraint("refresh_generation >= 1", name="refresh_generation"),
    CheckConstraint(
        "revoke_reason IS NULL OR revoke_reason IN ('logout', 'refresh_reuse', 'admin_revocation', 'expired', "
        "'state_rollback', 'state_unverified')",
        name="revoke_reason",
    ),
    CheckConstraint("(revoked_at IS NULL) = (revoke_reason IS NULL)", name="revocation_complete"),
)

#: SHA-256 digests of every refresh credential a client was issued. ``current`` is the one that may be exchanged;
#: ``retired`` ones are kept for reuse detection (a retired digest presented again revokes the client).
auth_refresh_tokens = Table(
    "auth_refresh_tokens",
    metadata,
    Column("token_hash", String(64), primary_key=True),
    Column("client_pk", Integer, ForeignKey("auth_clients.id", ondelete="CASCADE"), nullable=False),
    Column("generation", Integer, nullable=False),
    Column("state", String(8), nullable=False),
    Column("issued_at", String(40), nullable=False),
    CheckConstraint("state IN ('current', 'retired')", name="state"),
    CheckConstraint("length(token_hash) = 64", name="token_hash"),
    UniqueConstraint("client_pk", "generation"),
    # At most one current refresh credential per client.
    Index("ix_auth_refresh_tokens_one_current", "client_pk", unique=True, sqlite_where=text("state = 'current'")),
)

#: Outcomes of state-changing application requests that carried an ``Idempotency-Key`` (application-api-contract.md,
#: "idempotency"): scoped by client, operation and the key's SHA-256 (the key itself is never stored), with the
#: digest of the request it answered. Only successful outcomes are recorded, in the transaction of the change they
#: describe; no response body is kept (a replay answers with the resource's current representation). Rows expire
#: after the replay window and are deleted by the cleanup task.
idempotency_records = Table(
    "idempotency_records",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("client_id", String(48), nullable=False),
    Column("operation_id", String(64), nullable=False),
    Column("key_digest", String(64), nullable=False),
    Column("request_digest", String(64), nullable=False),
    Column("resource_id", String(48), nullable=False),
    Column("status_code", Integer, nullable=False),
    Column("created_at", String(40), nullable=False),
    Column("expires_at", String(40), nullable=False),
    UniqueConstraint("client_id", "operation_id", "key_digest"),
    CheckConstraint("length(key_digest) = 64", name="key_digest"),
    CheckConstraint("length(request_digest) = 64", name="request_digest"),
    CheckConstraint("status_code >= 200 AND status_code < 300", name="status_code"),
    Index(None, "expires_at"),
)

#: The consent of the local user for each purpose (``persistence/consent.py``). One row per purpose at most; no row
#: means never asked. It names no client, token or device.
consent_records = Table(
    "consent_records",
    metadata,
    Column("subject", String(32), primary_key=True),
    Column("purpose", String(24), primary_key=True),
    Column("status", String(12), nullable=False),
    #: The version of the notice the user agreed to; null unless granted.
    Column("policy_version", String(32), nullable=True),
    Column("changed_at", String(40), nullable=False),
    #: Raised by every change, never lowered: tells a grant from one that followed a withdrawal.
    Column("revision", Integer, nullable=False),
    CheckConstraint("purpose IN ('local_storage', 'analytics', 'export')", name="purpose"),
    CheckConstraint("status IN ('granted', 'withdrawn', 'not_asked')", name="status"),
    CheckConstraint("(status = 'granted') = (policy_version IS NOT NULL)", name="policy_version"),
    CheckConstraint("revision >= 1", name="revision"),
)

#: What actually changed in the consents and the retention setting, the newest changes of each topic only
#: (``persistence/consent.py``, ``AUDIT_LIMIT``). No client, credential, address or measurement.
privacy_events = Table(
    "privacy_events",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("at", String(40), nullable=False),
    Column("subject", String(32), nullable=False),
    #: A purpose, or ``retention``.
    Column("topic", String(24), nullable=False),
    Column("change", String(32), nullable=False),
    #: The version of the notice, or the new setting.
    Column("detail", String(64), nullable=True),
    Index(None, "topic", "id"),
)

#: The retention setting: one row, written by revision 0006 with the defaults (recordings are kept).
retention_settings = Table(
    "retention_settings",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("records_days", Integer, nullable=True),
    Column("logs_days", Integer, nullable=False),
    Column("changed_at", String(40), nullable=True),
    CheckConstraint("id = 1", name="single_row"),
    CheckConstraint("records_days IS NULL OR records_days BETWEEN 1 AND 3650", name="records_days"),
    CheckConstraint("logs_days BETWEEN 1 AND 90", name="logs_days"),
)

#: The schema revision this code writes (Alembic head).
SCHEMA_REVISION: Final = "0006_consent_privacy"
