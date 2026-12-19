"""Encryption at rest of the database, its WAL and its transient files (persistence/engine.py).

Canary method: a distinctive synthetic marker is written through the application path; the files on disk are
then searched for it byte by byte. The positive control writes the same marker to a plain SQLite database and
finds it, so a negative result for the encrypted store is meaningful (the search would have found plaintext).
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest
import sqlcipher3
from sqlalchemy import event

from auralis_backend.persistence import engine as E
from auralis_backend.persistence.engine import StorageOpenError, open_encrypted, reader_engine, writer_engine
from auralis_backend.security.keys import SecretKey

CANARY = b"AURALIS-SYNTHETIC-CANARY-7f3a9c"
HEADER = b"SQLite format 3\x00"


def key(n: int = 1) -> SecretKey:
    return SecretKey(bytes([n]) * 32, f"key_{n:024x}", "database")


def files(directory: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in directory.iterdir() if p.is_file()}


def fill(conn, rows: int = 200) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS t (id INTEGER PRIMARY KEY, v TEXT)")
    conn.execute("BEGIN")
    for i in range(rows):
        conn.execute("INSERT INTO t (v) VALUES (?)", (CANARY.decode() + f"-{i}",))
    conn.execute("COMMIT")


def test_positive_control_plain_sqlite_exposes_the_canary(tmp_path):
    conn = sqlite3.connect(tmp_path / "plain.db")
    conn.execute("PRAGMA journal_mode = WAL")
    fill(conn)
    found = files(tmp_path)
    conn.close()
    assert any(CANARY in b for b in found.values())
    assert (tmp_path / "plain.db").read_bytes().startswith(HEADER)


def test_database_wal_and_shm_hold_no_plaintext(tmp_path):
    conn = open_encrypted(tmp_path / "gateway.db", key())
    fill(conn)
    # also force a large sort and a temporary table: they must stay in memory (temp_store=MEMORY)
    conn.execute("CREATE TEMP TABLE scratch AS SELECT v FROM t ORDER BY v DESC")
    assert conn.execute("SELECT count(*) FROM scratch").fetchone()[0] == 200
    on_disk = files(tmp_path)
    assert set(on_disk) == {"gateway.db", "gateway.db-wal", "gateway.db-shm"}
    assert len(on_disk["gateway.db-wal"]) > 0  # the canary pages are in the WAL, not yet checkpointed
    for name, data in on_disk.items():
        assert CANARY not in data, name
        assert HEADER not in data[:16], name
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    for name, data in files(tmp_path).items():
        assert CANARY not in data, name


def test_wrong_key_and_plain_sqlite_cannot_read(tmp_path):
    path = tmp_path / "gateway.db"
    conn = open_encrypted(path, key(1))
    fill(conn, 5)
    conn.close()
    with pytest.raises(StorageOpenError) as e:
        open_encrypted(path, key(2))
    assert e.value.code == E.KEY_REJECTED
    # the driver's message is not carried: only its type name
    assert isinstance(e.value.__cause__, E._DriverError)
    assert str(e.value.__cause__) == "DatabaseError"
    with pytest.raises(sqlite3.DatabaseError):
        sqlite3.connect(path).execute("SELECT count(*) FROM sqlite_master").fetchone()
    again = open_encrypted(path, key(1))
    assert again.execute("SELECT count(*) FROM t").fetchone()[0] == 5
    again.close()


def test_connection_settings_are_enforced(tmp_path):
    conn = open_encrypted(tmp_path / "gateway.db", key())
    q = {
        "journal_mode": "wal",
        "foreign_keys": 1,
        "synchronous": 2,
        "temp_store": 2,
        "trusted_schema": 0,
        "secure_delete": 1,
        "busy_timeout": E.BUSY_TIMEOUT_MS,
        "journal_size_limit": E.WAL_SIZE_LIMIT_BYTES,
    }
    for name, expected in q.items():
        assert conn.execute(f"PRAGMA {name}").fetchone()[0] == expected, name
    assert conn.execute("PRAGMA cipher_version").fetchone()[0]
    assert conn.execute("PRAGMA cipher_integrity_check").fetchall() == []
    conn.close()


def test_readers_are_query_only_and_the_writer_takes_the_write_lock_at_begin(tmp_path):
    path = tmp_path / "gateway.db"
    w = writer_engine(path, key())
    with w.begin() as c:
        c.exec_driver_sql("CREATE TABLE t (id INTEGER PRIMARY KEY)")
    r = reader_engine(path, key(), pool_size=2)
    with r.connect() as c:
        assert c.exec_driver_sql("SELECT count(*) FROM t").scalar_one() == 0
        with pytest.raises(Exception, match=r"readonly|read-only|query_only|attempt to write"):
            c.exec_driver_sql("INSERT INTO t DEFAULT VALUES")
    # a second writer cannot start a transaction while the first holds the write lock
    other = open_encrypted(path, key())
    other.execute("PRAGMA busy_timeout = 50")
    with w.begin() as c:
        c.exec_driver_sql("INSERT INTO t DEFAULT VALUES")
        with pytest.raises(sqlcipher3.OperationalError):
            other.execute("BEGIN IMMEDIATE")
    other.close()
    w.dispose()
    r.dispose()


def test_a_driver_without_encryption_is_refused(tmp_path, monkeypatch):
    """A plain SQLite build would ignore PRAGMA key and write clear text: refused before any write."""
    monkeypatch.setattr(E.sqlcipher3, "connect", sqlite3.connect)
    monkeypatch.setattr(E.sqlcipher3, "Error", sqlite3.Error)
    monkeypatch.setattr(E.sqlcipher3, "DatabaseError", sqlite3.DatabaseError)
    with pytest.raises(StorageOpenError) as e:
        open_encrypted(tmp_path / "gateway.db", key())
    assert e.value.code == E.ENCRYPTION_UNAVAILABLE
    assert not (tmp_path / "gateway.db").exists() or (tmp_path / "gateway.db").stat().st_size == 0


def test_unopenable_paths_and_refused_settings(tmp_path, monkeypatch):
    with pytest.raises(StorageOpenError) as e:
        open_encrypted(tmp_path / "missing-dir" / "gateway.db", key())
    assert e.value.code in ("open_failed", E.PRAGMA_REFUSED, E.KEY_REJECTED)
    # an in-memory database cannot use WAL: the store refuses instead of running without it
    with pytest.raises(StorageOpenError) as e:
        open_encrypted(Path(":memory:"), key())
    assert e.value.code == E.PRAGMA_REFUSED

    real_scalar = E._scalar

    def no_fk(conn, sql):
        return 0 if sql == "PRAGMA foreign_keys" else real_scalar(conn, sql)

    monkeypatch.setattr(E, "_scalar", no_fk)
    with pytest.raises(StorageOpenError) as e:
        open_encrypted(tmp_path / "fk.db", key())
    assert e.value.code == E.PRAGMA_REFUSED
    monkeypatch.setattr(E, "_scalar", real_scalar)

    def refuse(conn, *, read_only):
        raise sqlcipher3.OperationalError("refused: x'00112233'")

    monkeypatch.setattr(E, "_apply_pragmas", refuse)
    with pytest.raises(StorageOpenError) as e:
        open_encrypted(tmp_path / "p.db", key())
    assert e.value.code == E.PRAGMA_REFUSED
    assert "00112233" not in str(e.value)
    assert "00112233" not in str(e.value.__cause__)


def test_connect_failure_is_reported_without_the_driver_message(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise sqlcipher3.OperationalError("unable to open: secret path detail")

    monkeypatch.setattr(E.sqlcipher3, "connect", boom)
    with pytest.raises(StorageOpenError) as e:
        open_encrypted(tmp_path / "gateway.db", key())
    assert e.value.code == "open_failed"
    assert "secret path detail" not in str(e.value) + str(e.value.__cause__)


def test_the_key_statement_never_reaches_sqlalchemy_or_the_logs(tmp_path, caplog):
    """The key is applied on the driver connection; SQLAlchemy never sees (and so never logs or quotes) it."""
    k = key(7)
    w = writer_engine(tmp_path / "gateway.db", k)
    seen: list[str] = []

    @event.listens_for(w, "before_cursor_execute")
    def capture(conn, cursor, statement, params, context, executemany):  # noqa: PLR0917 - SQLAlchemy's signature
        seen.append(statement)

    with caplog.at_level("DEBUG"), w.begin() as c:
        c.exec_driver_sql("CREATE TABLE t (id INTEGER PRIMARY KEY)")
    assert seen
    assert all(k.material.hex() not in s for s in seen)
    assert k.material.hex() not in caplog.text
    w.dispose()
    assert os.path.exists(tmp_path / "gateway.db")
