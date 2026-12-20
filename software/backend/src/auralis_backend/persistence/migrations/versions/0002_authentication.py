"""Application authentication state (ADR-B11): enrolled clients and the digests of their refresh credentials.

Static DDL, written once from ``persistence/schema.py`` (``auth_clients``, ``auth_refresh_tokens``); like
``0001_initial`` it never changes, and tests/test_persistence_migrations.py checks that the migrated database equals
the metadata. Additive only: no existing table, row or index is touched, so telemetry, gaps, the change log, cursors
and counters written under ``0001_initial`` are preserved unchanged. The store writes an encrypted backup before it
applies this revision to an existing database, and the revision runs in one transaction (SQLite DDL is
transactional): a failure leaves the database at ``0001_initial``.

Revision ID: 0002_authentication
Revises: 0001_initial
"""

from __future__ import annotations

from alembic import op

revision = "0002_authentication"
down_revision = "0001_initial"
branch_labels = None
depends_on = None

STATEMENTS = (
    """CREATE TABLE auth_clients (
    id INTEGER NOT NULL,
    client_id VARCHAR(48) NOT NULL,
    label VARCHAR(64) NOT NULL,
    scopes VARCHAR(64) NOT NULL,
    origin VARCHAR(255) NOT NULL,
    created_at VARCHAR(40) NOT NULL,
    refreshed_at VARCHAR(40) NOT NULL,
    absolute_expires_at VARCHAR(40) NOT NULL,
    refresh_generation INTEGER NOT NULL,
    revoked_at VARCHAR(40),
    revoke_reason VARCHAR(32),
    CONSTRAINT pk_auth_clients PRIMARY KEY (id),
    CONSTRAINT ck_auth_clients_refresh_generation CHECK (refresh_generation >= 1),
    CONSTRAINT ck_auth_clients_revoke_reason CHECK (revoke_reason IS NULL OR revoke_reason IN ('logout',
        'refresh_reuse', 'admin_revocation', 'expired', 'state_rollback', 'state_unverified')),
    CONSTRAINT ck_auth_clients_revocation_complete CHECK ((revoked_at IS NULL) = (revoke_reason IS NULL)),
    CONSTRAINT uq_auth_clients_client_id UNIQUE (client_id)
)""",
    """CREATE TABLE auth_refresh_tokens (
    token_hash VARCHAR(64) NOT NULL,
    client_pk INTEGER NOT NULL,
    generation INTEGER NOT NULL,
    state VARCHAR(8) NOT NULL,
    issued_at VARCHAR(40) NOT NULL,
    CONSTRAINT pk_auth_refresh_tokens PRIMARY KEY (token_hash),
    CONSTRAINT ck_auth_refresh_tokens_state CHECK (state IN ('current', 'retired')),
    CONSTRAINT ck_auth_refresh_tokens_token_hash CHECK (length(token_hash) = 64),
    CONSTRAINT uq_auth_refresh_tokens_client_pk_generation UNIQUE (client_pk, generation),
    CONSTRAINT fk_auth_refresh_tokens_client_pk_auth_clients FOREIGN KEY(client_pk)
        REFERENCES auth_clients (id) ON DELETE CASCADE
)""",
    """CREATE UNIQUE INDEX ix_auth_refresh_tokens_one_current
    ON auth_refresh_tokens (client_pk) WHERE state = 'current'""",
)


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    raise RuntimeError("downgrade is not supported: user data is never migrated backwards (restore a backup)")
