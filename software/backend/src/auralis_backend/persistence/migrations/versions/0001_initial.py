"""Initial schema of the gateway store.

Static DDL: this revision never changes, whatever later revisions do to the schema. It was generated once from
``persistence/schema.py`` at the time of writing; tests/test_persistence_migrations.py checks that the migrated
database equals the current metadata (tables, columns, constraints, indexes), so a later schema change without a
new revision fails the tests.

Revision ID: 0001_initial
Revises: (none)
"""

from __future__ import annotations

from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None

STATEMENTS = (
    """CREATE TABLE deletion_audit (
    id INTEGER NOT NULL,
    at VARCHAR(40) NOT NULL,
    reason VARCHAR(32) NOT NULL,
    sessions_deleted INTEGER NOT NULL,
    records_deleted INTEGER NOT NULL,
    gaps_deleted INTEGER NOT NULL,
    CONSTRAINT pk_deletion_audit PRIMARY KEY (id),
    CONSTRAINT ck_deletion_audit_reason CHECK (reason IN ('retention', 'deletion_request'))
)""",
    """CREATE TABLE devices (
    id INTEGER NOT NULL,
    device_id VARCHAR(48) NOT NULL,
    transport_kind VARCHAR(24) NOT NULL,
    peer_ref VARCHAR(128) NOT NULL,
    registered_at VARCHAR(40) NOT NULL,
    last_seen_at VARCHAR(40),
    last_identity_json TEXT,
    CONSTRAINT pk_devices PRIMARY KEY (id),
    CONSTRAINT uq_devices_transport_kind_peer_ref UNIQUE (transport_kind, peer_ref),
    CONSTRAINT ck_devices_transport_kind CHECK (transport_kind IN ('physical_ble', 'simulated')),
    CONSTRAINT uq_devices_device_id UNIQUE (device_id)
)""",
    """CREATE TABLE ingest_batches (
    batch_id VARCHAR(48) NOT NULL,
    committed_at VARCHAR(40) NOT NULL,
    records_inserted INTEGER NOT NULL,
    duplicates INTEGER NOT NULL,
    conflicts INTEGER NOT NULL,
    gaps_inserted INTEGER NOT NULL,
    CONSTRAINT pk_ingest_batches PRIMARY KEY (batch_id)
)""",
    """CREATE TABLE ingest_counters (
    name VARCHAR(48) NOT NULL,
    value INTEGER NOT NULL,
    CONSTRAINT pk_ingest_counters PRIMARY KEY (name)
)""",
    """CREATE TABLE storage_events (
    id INTEGER NOT NULL,
    at VARCHAR(40) NOT NULL,
    kind VARCHAR(48) NOT NULL,
    detail TEXT NOT NULL,
    CONSTRAINT pk_storage_events PRIMARY KEY (id)
)""",
    """CREATE TABLE storage_metadata (
    name VARCHAR(64) NOT NULL,
    value TEXT NOT NULL,
    CONSTRAINT pk_storage_metadata PRIMARY KEY (name)
)""",
    """CREATE TABLE sync_checkpoints (
    consumer_id VARCHAR(64) NOT NULL,
    scope_digest VARCHAR(32) NOT NULL,
    position INTEGER NOT NULL,
    updated_at VARCHAR(40) NOT NULL,
    CONSTRAINT pk_sync_checkpoints PRIMARY KEY (consumer_id, scope_digest),
    CONSTRAINT ck_sync_checkpoints_position CHECK (position >= 0)
)""",
    """CREATE TABLE boots (
    id INTEGER NOT NULL,
    device_pk INTEGER NOT NULL,
    boot_id VARCHAR(8) NOT NULL,
    generation INTEGER NOT NULL,
    had_session BOOLEAN NOT NULL,
    inference_floor INTEGER NOT NULL,
    event_floor INTEGER NOT NULL,
    max_device_ms INTEGER,
    touched_seq INTEGER NOT NULL,
    CONSTRAINT pk_boots PRIMARY KEY (id),
    CONSTRAINT uq_boots_device_pk_boot_id UNIQUE (device_pk, boot_id),
    CONSTRAINT ck_boots_non_negative CHECK (generation >= 0 AND inference_floor >= 0 AND event_floor >= 0),
    CONSTRAINT fk_boots_device_pk_devices FOREIGN KEY(device_pk) REFERENCES devices (id) ON DELETE CASCADE
)""",
    """CREATE TABLE change_log (
    change_seq INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    device_pk INTEGER NOT NULL,
    origin VARCHAR(24) NOT NULL,
    kind VARCHAR(16) NOT NULL,
    entity_ref VARCHAR(64) NOT NULL,
    session_id VARCHAR(48),
    committed_at VARCHAR(40) NOT NULL,
    CONSTRAINT ck_change_log_origin CHECK (origin IN ('device_live', 'device_synthetic', 'simulated')),
    CONSTRAINT ck_change_log_kind CHECK (kind IN ('record', 'gap', 'session', 'tombstone')),
    CONSTRAINT fk_change_log_device_pk_devices FOREIGN KEY(device_pk) REFERENCES devices (id) ON DELETE CASCADE
)""",
    """CREATE INDEX ix_change_log_device_pk_change_seq ON change_log (device_pk, change_seq)""",
    """CREATE INDEX ix_change_log_origin_change_seq ON change_log (origin, change_seq)""",
    """CREATE INDEX ix_change_log_session_id ON change_log (session_id)""",
    """CREATE TABLE recording_sessions (
    id INTEGER NOT NULL,
    session_id VARCHAR(48) NOT NULL,
    device_pk INTEGER NOT NULL,
    boot_id VARCHAR(8) NOT NULL,
    boot_generation INTEGER NOT NULL,
    origin VARCHAR(24) NOT NULL,
    state VARCHAR(16) NOT NULL,
    termination_cause VARCHAR(48),
    first_received_at VARCHAR(40) NOT NULL,
    last_received_at VARCHAR(40) NOT NULL,
    closed_at VARCHAR(40),
    local_utc_offset_minutes INTEGER,
    protocol_minor INTEGER NOT NULL,
    hardware_line VARCHAR(48),
    board VARCHAR(40),
    hw_revision VARCHAR(40),
    fw_version VARCHAR(16),
    source_digest32 VARCHAR(8),
    model_identity VARCHAR(40),
    diagnostic_build BOOLEAN NOT NULL,
    last_device_ms INTEGER,
    device_ms_wraps INTEGER NOT NULL,
    late_records INTEGER NOT NULL,
    CONSTRAINT pk_recording_sessions PRIMARY KEY (id),
    CONSTRAINT uq_recording_sessions_device_pk_boot_id_boot_generation UNIQUE (device_pk, boot_id, boot_generation),
    CONSTRAINT ck_recording_sessions_origin CHECK (origin IN ('device_live', 'device_synthetic', 'simulated')),
    CONSTRAINT ck_recording_sessions_state CHECK (state IN ('active', 'idle', 'closed')),
    CONSTRAINT ck_recording_sessions_termination CHECK ((state = 'closed') = (termination_cause IS NOT NULL)),
    CONSTRAINT uq_recording_sessions_session_id UNIQUE (session_id),
    CONSTRAINT fk_recording_sessions_device_pk_devices FOREIGN KEY(device_pk) REFERENCES devices (id) ON DELETE CASCADE
)""",
    """CREATE INDEX ix_recording_sessions_device_pk_first_received_at
    ON recording_sessions (device_pk, first_received_at)""",
    """CREATE INDEX ix_recording_sessions_origin_first_received_at ON recording_sessions (origin, first_received_at)""",
    """CREATE TABLE connections (
    id INTEGER NOT NULL,
    connection_id VARCHAR(48) NOT NULL,
    device_pk INTEGER NOT NULL,
    recording_session_pk INTEGER,
    opened_at VARCHAR(40) NOT NULL,
    closed_at VARCHAR(40),
    close_cause VARCHAR(64),
    verdict VARCHAR(16),
    boot_transition VARCHAR(32),
    compatibility_json TEXT,
    CONSTRAINT pk_connections PRIMARY KEY (id),
    CONSTRAINT ck_connections_verdict CHECK (verdict IS NULL OR verdict IN ('compatible', 'incompatible')),
    CONSTRAINT uq_connections_connection_id UNIQUE (connection_id),
    CONSTRAINT fk_connections_device_pk_devices FOREIGN KEY(device_pk) REFERENCES devices (id) ON DELETE CASCADE,
    CONSTRAINT fk_connections_recording_session_pk_recording_sessions FOREIGN KEY(recording_session_pk)
        REFERENCES recording_sessions (id) ON DELETE SET NULL
)""",
    """CREATE INDEX ix_connections_device_pk_opened_at ON connections (device_pk, opened_at)""",
    """CREATE TABLE gaps (
    id INTEGER NOT NULL,
    gap_id VARCHAR(48) NOT NULL,
    device_pk INTEGER NOT NULL,
    recording_session_pk INTEGER,
    connection_pk INTEGER,
    kind VARCHAR(40) NOT NULL,
    record_type VARCHAR(24),
    records_missing INTEGER,
    detected_at VARCHAR(40) NOT NULL,
    payload_json TEXT NOT NULL,
    CONSTRAINT pk_gaps PRIMARY KEY (id),
    CONSTRAINT ck_gaps_records_missing CHECK (records_missing IS NULL OR records_missing >= 0),
    CONSTRAINT uq_gaps_gap_id UNIQUE (gap_id),
    CONSTRAINT fk_gaps_device_pk_devices FOREIGN KEY(device_pk) REFERENCES devices (id) ON DELETE CASCADE,
    CONSTRAINT fk_gaps_recording_session_pk_recording_sessions FOREIGN KEY(recording_session_pk)
        REFERENCES recording_sessions (id) ON DELETE CASCADE,
    CONSTRAINT fk_gaps_connection_pk_connections FOREIGN KEY(connection_pk)
        REFERENCES connections (id) ON DELETE SET NULL
)""",
    """CREATE INDEX ix_gaps_device_pk_detected_at ON gaps (device_pk, detected_at)""",
    """CREATE INDEX ix_gaps_recording_session_pk_kind ON gaps (recording_session_pk, kind)""",
    """CREATE TABLE records (
    id INTEGER NOT NULL,
    device_pk INTEGER NOT NULL,
    recording_session_pk INTEGER NOT NULL,
    connection_pk INTEGER,
    record_type VARCHAR(24) NOT NULL,
    record_key VARCHAR(160) NOT NULL,
    content_digest VARCHAR(64) NOT NULL,
    origin VARCHAR(24) NOT NULL,
    boot_id VARCHAR(8) NOT NULL,
    boot_generation INTEGER NOT NULL,
    device_seq INTEGER,
    device_built_ms INTEGER NOT NULL,
    device_time_unwrapped_ms INTEGER NOT NULL,
    received_at VARCHAR(40) NOT NULL,
    protocol_minor INTEGER NOT NULL,
    snapshot BOOLEAN NOT NULL,
    inference_state VARCHAR(16),
    is_conflict BOOLEAN NOT NULL,
    conflict_of INTEGER,
    payload_json TEXT NOT NULL,
    CONSTRAINT pk_records PRIMARY KEY (id),
    CONSTRAINT uq_records_device_pk_record_key_content_digest UNIQUE (device_pk, record_key, content_digest),
    CONSTRAINT ck_records_origin CHECK (origin IN ('device_live', 'device_synthetic', 'simulated')),
    CONSTRAINT ck_records_conflict CHECK (is_conflict = (conflict_of IS NOT NULL)),
    CONSTRAINT ck_records_inference_state CHECK (inference_state IS NULL
        OR (record_type = 'inference' AND inference_state IN ('valid', 'withheld', 'not_ready'))),
    CONSTRAINT fk_records_device_pk_devices FOREIGN KEY(device_pk) REFERENCES devices (id) ON DELETE CASCADE,
    CONSTRAINT fk_records_recording_session_pk_recording_sessions FOREIGN KEY(recording_session_pk)
        REFERENCES recording_sessions (id) ON DELETE CASCADE,
    CONSTRAINT fk_records_connection_pk_connections FOREIGN KEY(connection_pk)
        REFERENCES connections (id) ON DELETE SET NULL,
    CONSTRAINT fk_records_conflict_of_records FOREIGN KEY(conflict_of) REFERENCES records (id) ON DELETE CASCADE
)""",
    """CREATE INDEX ix_records_recording_session_pk_record_type_device_seq
    ON records (recording_session_pk, record_type, device_seq)""",
)


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    raise RuntimeError("downgrade is not supported: user data is never migrated backwards (restore a backup)")
