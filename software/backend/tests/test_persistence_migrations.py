"""Schema versioning (persistence/migrate.py and migrations/): the migrated schema equals the code's metadata, a
failed migration leaves the database unchanged, and a schema from a newer release is refused."""

from __future__ import annotations

import re

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text
from sqlalchemy.schema import CreateIndex

from auralis_backend.persistence import migrate
from auralis_backend.persistence.engine import writer_engine
from auralis_backend.persistence.schema import SCHEMA_REVISION, metadata
from auralis_backend.security.keys import SecretKey

KEY = SecretKey(b"\x42" * 32, "key_" + "4" * 24, "database")


@pytest.fixture
def engine(tmp_path):
    e = writer_engine(tmp_path / "gateway.db", KEY)
    yield e
    e.dispose()


def test_head_is_the_schema_revision_the_code_writes():
    assert migrate.head_revision() == SCHEMA_REVISION
    assert migrate.known_revisions() == {
        "0001_initial",
        "0002_authentication",
        "0003_device_management",
        "0004_session_history",
        "0005_session_analytics",
        SCHEMA_REVISION,
    }


def _index_ddl(statement: str) -> str:
    return re.sub(r"\s+", " ", statement).strip()


def test_every_index_is_the_one_the_metadata_describes(engine):
    """Read from the stored DDL: the comparison below cannot see an index on an expression."""
    migrate.upgrade_to_head(engine)
    with engine.connect() as conn:
        rows = conn.exec_driver_sql("SELECT name, sql FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL")
        stored = {name: _index_ddl(sql) for name, sql in rows}
        described = {
            str(i.name): _index_ddl(str(CreateIndex(i).compile(conn)))
            for t in metadata.sorted_tables
            for i in t.indexes
        }
    assert stored == described


# SQLAlchemy and Alembic say so for each of the two indexes on an expression; the test above compares them.
@pytest.mark.filterwarnings("ignore:Skipped unsupported reflection of expression-based index:sqlalchemy.exc.SAWarning")
@pytest.mark.filterwarnings("ignore:autogenerate skipping metadata-specified expression-based index:UserWarning")
def test_migrated_database_equals_the_metadata(engine):
    assert migrate.pending(engine) == (None, SCHEMA_REVISION)
    migrate.upgrade_to_head(engine)
    assert migrate.pending(engine) == (SCHEMA_REVISION, SCHEMA_REVISION)
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), metadata)
        assert diff == []
        insp = inspect(conn)
        # constraints and indexes the comparison does not cover in full on SQLite
        for table in metadata.sorted_tables:
            db_uniques = {tuple(u["column_names"]) for u in insp.get_unique_constraints(table.name)}
            meta_uniques = {
                tuple(c.name for c in uc.columns)
                for uc in table.constraints
                if uc.__class__.__name__ == "UniqueConstraint"
            } | {(c.name,) for c in table.columns if c.unique}
            assert meta_uniques <= db_uniques, table.name
            db_checks = {c["name"] for c in insp.get_check_constraints(table.name)}
            meta_checks = {c.name for c in table.constraints if c.__class__.__name__ == "CheckConstraint" and c.name}
            assert meta_checks <= db_checks, table.name
            db_fks = {(tuple(f["constrained_columns"]), f["referred_table"]) for f in insp.get_foreign_keys(table.name)}
            meta_fks = {
                (tuple(c.name for c in fk.columns), fk.referred_table.name) for fk in table.foreign_key_constraints
            }
            assert meta_fks == db_fks, table.name
        seq = conn.execute(text("SELECT sql FROM sqlite_master WHERE name = 'change_log'")).scalar_one()
        assert "AUTOINCREMENT" in seq


def test_upgrading_twice_changes_nothing(engine):
    migrate.upgrade_to_head(engine)
    migrate.upgrade_to_head(engine)
    with engine.connect() as conn:
        assert migrate.current_revision(conn) == SCHEMA_REVISION


def test_a_failing_migration_leaves_the_database_unchanged(engine, monkeypatch):
    """SQLite DDL is transactional: a revision that fails half-way leaves no table and no revision behind."""
    real = Operations.execute
    calls = {"n": 0}

    def fail_on_tenth(self, sqltext, *a, **k):
        calls["n"] += 1
        if calls["n"] == 10:
            raise RuntimeError("injected migration failure")
        return real(self, sqltext, *a, **k)

    monkeypatch.setattr(Operations, "execute", fail_on_tenth)
    with pytest.raises(RuntimeError, match="injected migration failure"):
        migrate.upgrade_to_head(engine)
    with engine.connect() as conn:
        tables = conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type = 'table'").scalars().all()
        assert tables == []
        assert migrate.current_revision(conn) is None
    monkeypatch.setattr(Operations, "execute", real)
    migrate.upgrade_to_head(engine)  # a later attempt starts from a clean state
    with engine.connect() as conn:
        assert migrate.current_revision(conn) == SCHEMA_REVISION


def test_a_schema_from_a_newer_release_is_refused(engine):
    migrate.upgrade_to_head(engine)
    with engine.begin() as conn:
        conn.exec_driver_sql("UPDATE alembic_version SET version_num = '0099_future'")
    with pytest.raises(migrate.SchemaTooNewError) as e:
        migrate.pending(engine)
    assert e.value.code == "schema_newer_than_code"


def test_migrations_never_run_offline_or_without_the_store_connection():
    cfg = migrate._config()
    with pytest.raises(RuntimeError, match="encrypted connection"):
        command.upgrade(cfg, "head", sql=True)
    with pytest.raises(RuntimeError, match="encrypted connection"):
        command.upgrade(cfg, "head")


def test_downgrade_of_the_first_revision_is_refused_too(engine):
    cfg = migrate._config()
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0001_initial")
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        with pytest.raises(RuntimeError, match="downgrade is not supported"):
            command.downgrade(cfg, "base")
    with engine.connect() as conn:
        assert migrate.current_revision(conn) == "0001_initial"


def test_downgrade_is_refused(engine):
    migrate.upgrade_to_head(engine)
    cfg = migrate._config()
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        with pytest.raises(RuntimeError, match="downgrade is not supported"):
            command.downgrade(cfg, "base")
    with engine.connect() as conn:
        assert migrate.current_revision(conn) == SCHEMA_REVISION


def test_an_empty_migration_history_is_a_packaging_defect(monkeypatch):
    monkeypatch.setattr(migrate.ScriptDirectory, "get_current_head", lambda self: None)
    with pytest.raises(RuntimeError, match="migration history is empty"):
        migrate.head_revision()
