"""Consent, retention and the privacy summary (application API): the consent of the local user, the retention setting,
the audit of their changes, two columns of ``recording_sessions`` and one index on the stored records.

Static DDL, written once from ``persistence/schema.py``; like the earlier revisions it never changes, and
tests/test_persistence_migrations.py checks that the migrated database equals the metadata. Additive only: no record,
gap, annotation, device or credential is modified.

* ``consent_records`` starts empty: nobody has consented to anything, whatever the database already holds. Until the
  user grants ``local_storage`` nothing further is recorded; what is stored stays;
* ``retention_settings`` starts with "keep the recordings", so upgrading deletes nothing;
* ``stored_records`` is counted here for the sessions already stored, in the same transaction;
* ``ix_records_conflict_of`` serves the foreign key of the conflicting records. Without it SQLite read every record for
  each record it deleted, so deleting a long session did not end in a reasonable time.

The store writes an encrypted backup before it applies this revision to an existing database, and the revision runs in
one transaction (SQLite DDL is transactional): a failure leaves the database at its previous revision.

Revision ID: 0006_consent_privacy
Revises: 0005_session_analytics
"""

from __future__ import annotations

from alembic import op

revision = "0006_consent_privacy"
down_revision = "0005_session_analytics"
branch_labels = None
depends_on = None

STATEMENTS = (
    """CREATE TABLE consent_records (
    subject VARCHAR(32) NOT NULL,
    purpose VARCHAR(24) NOT NULL,
    status VARCHAR(12) NOT NULL,
    policy_version VARCHAR(32),
    changed_at VARCHAR(40) NOT NULL,
    revision INTEGER NOT NULL,
    CONSTRAINT pk_consent_records PRIMARY KEY (subject, purpose),
    CONSTRAINT ck_consent_records_purpose CHECK (purpose IN ('local_storage', 'analytics', 'export')),
    CONSTRAINT ck_consent_records_status CHECK (status IN ('granted', 'withdrawn', 'not_asked')),
    CONSTRAINT ck_consent_records_policy_version CHECK ((status = 'granted') = (policy_version IS NOT NULL)),
    CONSTRAINT ck_consent_records_revision CHECK (revision >= 1)
)""",
    """CREATE TABLE privacy_events (
    id INTEGER NOT NULL,
    at VARCHAR(40) NOT NULL,
    subject VARCHAR(32) NOT NULL,
    topic VARCHAR(24) NOT NULL,
    change VARCHAR(32) NOT NULL,
    detail VARCHAR(64),
    CONSTRAINT pk_privacy_events PRIMARY KEY (id)
)""",
    "CREATE INDEX ix_privacy_events_topic_id ON privacy_events (topic, id)",
    """CREATE TABLE retention_settings (
    id INTEGER NOT NULL,
    records_days INTEGER,
    logs_days INTEGER NOT NULL,
    changed_at VARCHAR(40),
    CONSTRAINT pk_retention_settings PRIMARY KEY (id),
    CONSTRAINT ck_retention_settings_single_row CHECK (id = 1),
    CONSTRAINT ck_retention_settings_records_days CHECK (records_days IS NULL OR records_days BETWEEN 1 AND 3650),
    CONSTRAINT ck_retention_settings_logs_days CHECK (logs_days BETWEEN 1 AND 90)
)""",
    "INSERT INTO retention_settings (id, records_days, logs_days, changed_at) VALUES (1, NULL, 14, NULL)",
    "ALTER TABLE recording_sessions ADD COLUMN stored_records INTEGER DEFAULT 0 NOT NULL",
    "ALTER TABLE recording_sessions ADD COLUMN expiring_at VARCHAR(40)",
    "UPDATE recording_sessions SET stored_records = "
    "(SELECT count(*) FROM records WHERE records.recording_session_pk = recording_sessions.id)",
    "CREATE INDEX ix_records_conflict_of ON records (conflict_of) WHERE conflict_of IS NOT NULL",
)


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    raise RuntimeError("downgrade is not supported: user data is never migrated backwards (restore a backup)")
