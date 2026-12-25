"""Session analytics (application API): the windows of each hour, and two indexes on the stored records.

Static DDL, written once from ``persistence/schema.py``; like the earlier revisions it never changes, and
tests/test_persistence_migrations.py checks that the migrated database equals the metadata. Additive only: no stored
row is modified.

* ``window_hours``: the windows of a session by the UTC hour of their receipt. Without it a trend has to visit the index
  entry of every window in its range, half a million for 30 days, and decrypt each page of them for every request.
  Existing windows are counted here, in the same transaction; from now on a trigger counts each window in the statement
  that stores it;
* ``ix_records_window_outcome``: the windows of a session by whether they count, their inference state, their smoothed
  alert and the time of their receipt, with their sequence numbers (alert episodes, the cut ends of a trend);
* ``ix_records_withheld_reasons``: the reason bits of the withheld windows of a session.

The store writes an encrypted backup before it applies this revision to an existing database, and the revision runs in
one transaction (SQLite DDL is transactional): a failure leaves the database at its previous revision.

Revision ID: 0005_session_analytics
Revises: 0004_session_history
"""

from __future__ import annotations

from alembic import op

revision = "0005_session_analytics"
down_revision = "0004_session_history"
branch_labels = None
depends_on = None

STATEMENTS = (
    """CREATE TABLE window_hours (
    recording_session_pk INTEGER NOT NULL,
    hour VARCHAR(13) NOT NULL,
    windows_valid INTEGER NOT NULL,
    windows_withheld INTEGER NOT NULL,
    windows_not_ready INTEGER NOT NULL,
    windows_positive INTEGER NOT NULL,
    CONSTRAINT pk_window_hours PRIMARY KEY (recording_session_pk, hour),
    CONSTRAINT ck_window_hours_windows_positive CHECK (windows_positive BETWEEN 0 AND windows_valid),
    CONSTRAINT ck_window_hours_windows CHECK (windows_withheld >= 0 AND windows_not_ready >= 0),
    CONSTRAINT fk_window_hours_recording_session_pk_recording_sessions FOREIGN KEY(recording_session_pk)
        REFERENCES recording_sessions (id) ON DELETE CASCADE
) WITHOUT ROWID""",
    "CREATE INDEX ix_records_window_outcome ON records (recording_session_pk, is_conflict, inference_state, "
    "json_extract(payload_json, '$.window.decision.smoothed_alert'), received_at, device_seq) "
    "WHERE record_type = 'inference'",
    "CREATE INDEX ix_records_withheld_reasons ON records (recording_session_pk, "
    "json_extract(payload_json, '$.window.inference.reasons_raw')) "
    "WHERE inference_state = 'withheld' AND is_conflict = 0",
    # The windows already stored, by the rules the trigger applies from now on.
    """INSERT INTO window_hours
    SELECT recording_session_pk, substr(received_at, 1, 13), sum(inference_state = 'valid'),
        sum(inference_state = 'withheld'), sum(inference_state = 'not_ready'),
        sum(inference_state = 'valid' AND json_extract(payload_json, '$.window.decision.smoothed_alert') IS 1)
    FROM records WHERE record_type = 'inference' AND is_conflict = 0 GROUP BY 1, 2""",
    """CREATE TRIGGER tr_records_window_hours AFTER INSERT ON records FOR EACH ROW
WHEN NEW.record_type = 'inference' AND NEW.is_conflict = 0 BEGIN
    INSERT INTO window_hours VALUES (NEW.recording_session_pk, substr(NEW.received_at, 1, 13),
        NEW.inference_state = 'valid', NEW.inference_state = 'withheld', NEW.inference_state = 'not_ready',
        NEW.inference_state = 'valid' AND json_extract(NEW.payload_json, '$.window.decision.smoothed_alert') IS 1)
    ON CONFLICT (recording_session_pk, hour) DO UPDATE SET
        windows_valid = windows_valid + excluded.windows_valid,
        windows_withheld = windows_withheld + excluded.windows_withheld,
        windows_not_ready = windows_not_ready + excluded.windows_not_ready,
        windows_positive = windows_positive + excluded.windows_positive;
END""",
)


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    raise RuntimeError("downgrade is not supported: user data is never migrated backwards (restore a backup)")
