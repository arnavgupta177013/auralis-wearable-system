"""Schema versioning with Alembic (one linear history, forward only).

``upgrade_to_head`` runs every pending revision in **one transaction** on the encrypted writer connection: SQLite DDL
is transactional, so a failing revision leaves the database exactly at its previous revision. A database whose
revision this code does not know (written by a newer release) is refused, never downgraded or rewritten.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, Engine

MIGRATIONS: Final = Path(__file__).resolve().parent / "migrations"


class SchemaTooNewError(RuntimeError):
    code = "schema_newer_than_code"


def _config() -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS))
    return cfg


def head_revision() -> str:
    head = ScriptDirectory.from_config(_config()).get_current_head()
    if head is None:
        raise RuntimeError("the migration history is empty")
    return head


def known_revisions() -> set[str]:
    return {s.revision for s in ScriptDirectory.from_config(_config()).walk_revisions()}


def current_revision(conn: Connection) -> str | None:
    return MigrationContext.configure(conn).get_current_revision()


def pending(engine: Engine) -> tuple[str | None, str]:
    """(current revision, head revision). Raises ``SchemaTooNewError`` for an unknown current revision."""
    with engine.connect() as conn:
        current = current_revision(conn)
    head = head_revision()
    if current is not None and current not in known_revisions():
        raise SchemaTooNewError("the database was written by a newer release of the backend")
    return current, head


def upgrade_to_head(engine: Engine) -> None:
    cfg = _config()
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
