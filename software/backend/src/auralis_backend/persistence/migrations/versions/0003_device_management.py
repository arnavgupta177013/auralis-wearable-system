"""Device management (application API): the display name and revocation of a registered device, and the records
that make state-changing requests replay-safe (``Idempotency-Key``).

Static DDL, written once from ``persistence/schema.py``; like the earlier revisions it never changes, and
tests/test_persistence_migrations.py checks that the migrated database equals the metadata. Additive only: three
nullable columns are appended to ``devices`` (existing rows keep their values; their display name, revocation and
reauthorisation marker are null, which means "no name", "not revoked" and "trusted") and one table is created.
Telemetry, gaps, sessions, the change log, cursors, counters and the authentication tables are not touched. The
store writes an encrypted backup before it applies this revision to an existing database, and the revision runs in
one transaction (SQLite DDL is transactional): a failure leaves the database at its previous revision.

Revision ID: 0003_device_management
Revises: 0002_authentication
"""

from __future__ import annotations

from alembic import op

revision = "0003_device_management"
down_revision = "0002_authentication"
branch_labels = None
depends_on = None

STATEMENTS = (
    "ALTER TABLE devices ADD COLUMN display_name VARCHAR(64)",
    "ALTER TABLE devices ADD COLUMN revoked_at VARCHAR(40)",
    "ALTER TABLE devices ADD COLUMN reauthorisation_required_at VARCHAR(40)",
    """CREATE TABLE idempotency_records (
    id INTEGER NOT NULL,
    client_id VARCHAR(48) NOT NULL,
    operation_id VARCHAR(64) NOT NULL,
    key_digest VARCHAR(64) NOT NULL,
    request_digest VARCHAR(64) NOT NULL,
    resource_id VARCHAR(48) NOT NULL,
    status_code INTEGER NOT NULL,
    created_at VARCHAR(40) NOT NULL,
    expires_at VARCHAR(40) NOT NULL,
    CONSTRAINT pk_idempotency_records PRIMARY KEY (id),
    CONSTRAINT ck_idempotency_records_key_digest CHECK (length(key_digest) = 64),
    CONSTRAINT ck_idempotency_records_request_digest CHECK (length(request_digest) = 64),
    CONSTRAINT ck_idempotency_records_status_code CHECK (status_code >= 200 AND status_code < 300),
    CONSTRAINT uq_idempotency_records_client_id_operation_id_key_digest UNIQUE (client_id, operation_id, key_digest)
)""",
    "CREATE INDEX ix_idempotency_records_expires_at ON idempotency_records (expires_at)",
)


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    raise RuntimeError("downgrade is not supported: user data is never migrated backwards (restore a backup)")
