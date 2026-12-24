"""Session history (application API): user annotations, the coverage totals of a recording session and the indexes of
the history queries.

Static DDL, written once from ``persistence/schema.py``; like the earlier revisions it never changes, and
tests/test_persistence_migrations.py checks that the migrated database equals the metadata. Additive only:

* two tables: ``user_annotations``, and ``annotation_usage`` with the storage charged to annotations. Four triggers keep
  the charge, so every statement that adds or removes an annotation or the idempotency record of one (creation,
  retention, purge, the reset after a restore) changes it in its own transaction, or not at all;
* seven columns appended to ``recording_sessions`` (and one to ``deletion_audit``). The totals are derived from rows
  that are already stored, so existing sessions are filled in here, in the same transaction, by the same rules the
  ingestion transaction applies from now on (``persistence/store.py``). No record, gap or change row is modified;
* four indexes: connections by session, gaps by session (in commit order), inference windows by session and state,
  status records by session and device time.

The store writes an encrypted backup before it applies this revision to an existing database, and the revision runs in
one transaction (SQLite DDL is transactional): a failure leaves the database at its previous revision.

Revision ID: 0004_session_history
Revises: 0003_device_management
"""

from __future__ import annotations

from alembic import op

revision = "0004_session_history"
down_revision = "0003_device_management"
branch_labels = None
depends_on = None

STATEMENTS = (
    """CREATE TABLE user_annotations (
    id INTEGER NOT NULL,
    annotation_id VARCHAR(48) NOT NULL,
    recording_session_pk INTEGER NOT NULL,
    created_at VARCHAR(40) NOT NULL,
    occurred_at VARCHAR(40),
    category VARCHAR(16) NOT NULL,
    text TEXT NOT NULL,
    CONSTRAINT pk_user_annotations PRIMARY KEY (id),
    CONSTRAINT ck_user_annotations_category CHECK (category IN ('note', 'activity', 'context')),
    CONSTRAINT ck_user_annotations_text CHECK (length(text) BETWEEN 1 AND 500),
    CONSTRAINT uq_user_annotations_annotation_id UNIQUE (annotation_id),
    CONSTRAINT fk_user_annotations_recording_session_pk_recording_sessions FOREIGN KEY(recording_session_pk)
        REFERENCES recording_sessions (id) ON DELETE CASCADE
)""",
    "CREATE INDEX ix_user_annotations_recording_session_pk ON user_annotations (recording_session_pk)",
    """CREATE TABLE annotation_usage (
    id INTEGER NOT NULL,
    charged_bytes INTEGER NOT NULL,
    CONSTRAINT pk_annotation_usage PRIMARY KEY (id),
    CONSTRAINT ck_annotation_usage_single_row CHECK (id = 1),
    CONSTRAINT ck_annotation_usage_charged_bytes CHECK (charged_bytes >= 0)
)""",
    "INSERT INTO annotation_usage (id, charged_bytes) SELECT 1, 1024 * count(*) FROM idempotency_records "
    "WHERE operation_id = 'create_session_annotation'",
    # The charge of a row (persistence/schema.py explains the figures); the same expression adds and removes it.
    """CREATE TRIGGER tr_user_annotations_insert AFTER INSERT ON user_annotations FOR EACH ROW BEGIN
    UPDATE annotation_usage SET charged_bytes = charged_bytes + 400 + length(CAST(NEW.text AS BLOB)) * 21 / 10;
END""",
    """CREATE TRIGGER tr_user_annotations_delete AFTER DELETE ON user_annotations FOR EACH ROW BEGIN
    UPDATE annotation_usage SET charged_bytes = charged_bytes - 400 - length(CAST(OLD.text AS BLOB)) * 21 / 10;
END""",
    """CREATE TRIGGER tr_idempotency_records_insert AFTER INSERT ON idempotency_records FOR EACH ROW
WHEN NEW.operation_id = 'create_session_annotation' BEGIN
    UPDATE annotation_usage SET charged_bytes = charged_bytes + 1024;
END""",
    """CREATE TRIGGER tr_idempotency_records_delete AFTER DELETE ON idempotency_records FOR EACH ROW
WHEN OLD.operation_id = 'create_session_annotation' BEGIN
    UPDATE annotation_usage SET charged_bytes = charged_bytes - 1024;
END""",
    "ALTER TABLE recording_sessions ADD COLUMN windows_valid INTEGER DEFAULT 0 NOT NULL",
    "ALTER TABLE recording_sessions ADD COLUMN windows_withheld INTEGER DEFAULT 0 NOT NULL",
    "ALTER TABLE recording_sessions ADD COLUMN windows_not_ready INTEGER DEFAULT 0 NOT NULL",
    "ALTER TABLE recording_sessions ADD COLUMN windows_missing INTEGER DEFAULT 0 NOT NULL",
    "ALTER TABLE recording_sessions ADD COLUMN unobserved_ms INTEGER",
    "ALTER TABLE recording_sessions ADD COLUMN first_window_ms INTEGER",
    "ALTER TABLE recording_sessions ADD COLUMN last_window_ms INTEGER",
    "ALTER TABLE deletion_audit ADD COLUMN annotations_deleted INTEGER DEFAULT 0 NOT NULL",
    "CREATE INDEX ix_connections_recording_session_pk ON connections (recording_session_pk)",
    "CREATE INDEX ix_gaps_recording_session_pk ON gaps (recording_session_pk)",
    "CREATE INDEX ix_records_inference_state ON records (recording_session_pk, inference_state, device_seq) "
    "WHERE record_type = 'inference'",
    "CREATE INDEX ix_records_status_time ON records (recording_session_pk, device_time_unwrapped_ms) "
    "WHERE record_type = 'device_status'",
    # Totals of the windows already stored (conflicting re-deliveries are not further windows). A window's end on the
    # unwrapped device clock is the message's unwrapped build time less its age (u32 arithmetic); an age of half the
    # clock range or more means the window claims to end after its message was built, which places it nowhere.
    """UPDATE recording_sessions SET
    windows_valid = w.valid, windows_withheld = w.withheld, windows_not_ready = w.not_ready,
    first_window_ms = w.first_ms, last_window_ms = w.last_ms
FROM (
    SELECT recording_session_pk AS pk,
        sum(inference_state = 'valid') AS valid,
        sum(inference_state = 'withheld') AS withheld,
        sum(inference_state = 'not_ready') AS not_ready,
        min(CASE WHEN age < 2147483648 THEN device_time_unwrapped_ms - age END) AS first_ms,
        max(CASE WHEN age < 2147483648 THEN device_time_unwrapped_ms - age END) AS last_ms
    FROM (
        SELECT recording_session_pk, inference_state, device_time_unwrapped_ms,
            (device_built_ms - json_extract(payload_json, '$.window.window_end_device_ms')) & 4294967295 AS age
        FROM records WHERE record_type = 'inference' AND is_conflict = 0
    ) GROUP BY recording_session_pk
) AS w WHERE w.pk = recording_sessions.id""",
    """UPDATE recording_sessions SET windows_missing = coalesce((
    SELECT sum(records_missing) FROM gaps WHERE gaps.recording_session_pk = recording_sessions.id
        AND record_type = 'inference' AND kind IN ('device_reported_missed', 'inference_sequence_gap')), 0)""",
    """UPDATE recording_sessions SET unobserved_ms = (
    SELECT sum(json_extract(payload_json, '$.device_duration_ms')) FROM gaps
        WHERE gaps.recording_session_pk = recording_sessions.id AND kind = 'disconnected_interval')""",
)


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    raise RuntimeError("downgrade is not supported: user data is never migrated backwards (restore a backup)")
