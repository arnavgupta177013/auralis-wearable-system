"""Encrypted SQLite connections (SQLCipher 4 through the ``sqlcipher3`` driver) and the SQLAlchemy engines on them.

Every connection is opened by ``open_encrypted`` and, before any statement of the application runs:

1. silences SQLCipher's own diagnostic log (it writes to standard error by default);
2. applies the raw 256-bit key with ``PRAGMA key`` on the **driver connection**, never through SQLAlchemy (whose
   errors quote the statement) and never in a URL;
3. proves that encryption is active (``PRAGMA cipher_version`` is non-empty: a plain SQLite build would ignore the key
   and write plaintext; the store refuses that) and that the key decrypts the file (reading ``sqlite_master`` fails
   with a wrong key, because SQLCipher authenticates every page with HMAC-SHA512);
4. sets the connection pragmas: WAL journal (file truncated to 16 MiB after a checkpoint), ``synchronous=FULL``,
   foreign keys enforced, busy timeout, temporary storage in memory, untrusted schema off, ``secure_delete``,
   SQLCipher memory security.

The WAL file holds pages encrypted with the database key; temporary tables and sorts stay in memory
(``temp_store=MEMORY``; the driver is also built with ``SQLITE_TEMP_STORE=2``), so no transient file holds
plaintext. Extension loading is never enabled.

Driver errors are converted to ``StorageOpenError`` with a stable code and **no message from the driver**: a
message could carry a statement, and the key statement must never be repeated anywhere.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Final

import sqlcipher3
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.pool import QueuePool

from ..security.keys import SecretKey

BUSY_TIMEOUT_MS: Final = 5000


class StorageOpenError(RuntimeError):
    """The database could not be opened safely. ``code`` is stable; the message never quotes the driver."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code


ENCRYPTION_UNAVAILABLE: Final = "encryption_unavailable"
KEY_REJECTED: Final = "key_rejected"
PRAGMA_REFUSED: Final = "pragma_refused"


def _scalar(conn: Any, sql: str) -> Any:
    row = conn.execute(sql).fetchone()
    return None if row is None else row[0]


#: Size the WAL file is truncated to after a checkpoint (the automatic checkpoint runs every 1000 pages, about 4 MB).
WAL_SIZE_LIMIT_BYTES: Final = 16 * 1024 * 1024

#: Errors the SQLCipher driver raises (for callers that use driver connections directly).
DRIVER_ERRORS: Final = (sqlcipher3.Error,)


def open_encrypted(path: Path, key: SecretKey, *, read_only: bool = False) -> Any:
    """A driver connection to the encrypted database at ``path`` (created empty if absent and not read-only)."""
    try:
        conn = sqlcipher3.connect(
            str(path), timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None, check_same_thread=False
        )
    except sqlcipher3.Error as e:
        raise StorageOpenError("open_failed", "the database file could not be opened") from _driver(e)
    try:
        conn.execute("PRAGMA cipher_log_level = NONE")
        conn.execute(f"PRAGMA key = {key.sql_literal()}")
        _require_cipher(conn)
        try:
            _scalar(conn, "SELECT count(*) FROM sqlite_master")
        except sqlcipher3.DatabaseError as e:
            raise StorageOpenError(KEY_REJECTED, "the key does not decrypt this database") from _driver(e)
        _apply_pragmas(conn, read_only=read_only)
    except StorageOpenError:
        conn.close()
        raise
    except sqlcipher3.Error as e:
        conn.close()
        raise StorageOpenError(PRAGMA_REFUSED, "the database refused a required setting") from _driver(e)
    return conn


def _require_cipher(conn: Any) -> None:
    """Refuse a driver without the SQLCipher codec: the database would otherwise be written in clear."""
    if not _scalar(conn, "PRAGMA cipher_version"):
        raise StorageOpenError(ENCRYPTION_UNAVAILABLE, "the database driver does not provide encryption")


def _apply_pragmas(conn: Any, *, read_only: bool) -> None:
    conn.execute("PRAGMA cipher_memory_security = ON")
    mode = _scalar(conn, "PRAGMA journal_mode = WAL")
    if str(mode).lower() != "wal":
        raise StorageOpenError(PRAGMA_REFUSED, "write-ahead logging could not be enabled")
    conn.execute("PRAGMA synchronous = FULL")
    # After a checkpoint the WAL file is truncated back to this size, so a WAL that grew while a reader held an old
    # snapshot does not keep occupying the capacity budget (the WAL counts towards ``max_database_bytes``).
    conn.execute(f"PRAGMA journal_size_limit = {WAL_SIZE_LIMIT_BYTES}")
    conn.execute("PRAGMA foreign_keys = ON")
    if _scalar(conn, "PRAGMA foreign_keys") != 1:
        raise StorageOpenError(PRAGMA_REFUSED, "foreign keys could not be enforced")
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA temp_store = MEMORY")
    conn.execute("PRAGMA trusted_schema = OFF")
    conn.execute("PRAGMA secure_delete = ON")
    conn.execute("PRAGMA cell_size_check = ON")
    if read_only:
        conn.execute("PRAGMA query_only = ON")


class _DriverError(Exception):
    """Stands in for a driver exception as ``__cause__``: keeps the type name, drops the message."""


def _driver(e: BaseException) -> _DriverError:
    return _DriverError(type(e).__name__)


def _engine(creator: Callable[[], Any], *, pool_size: int, begin: str) -> Engine:
    engine = create_engine(
        "sqlite+pysqlite://",
        module=sqlcipher3,
        creator=creator,
        poolclass=QueuePool,
        pool_size=pool_size,
        max_overflow=0,
        pool_timeout=30,
        pool_pre_ping=False,
    )

    # The driver runs in autocommit mode (isolation_level=None); SQLAlchemy's transaction boundaries are made
    # explicit so that DDL (migrations) and DML are transactional (SQLAlchemy's documented SQLite recipe).
    @event.listens_for(engine, "begin")
    def _begin(conn: Any) -> None:
        conn.exec_driver_sql(begin)

    return engine


def writer_engine(path: Path, key: SecretKey) -> Engine:
    """The single writer: one connection; transactions take the write lock at BEGIN (IMMEDIATE), so a second writer
    process waits for the busy timeout and then fails instead of interleaving."""
    return _engine(lambda: open_encrypted(path, key), pool_size=1, begin="BEGIN IMMEDIATE")


def reader_engine(path: Path, key: SecretKey, *, pool_size: int = 4) -> Engine:
    """Concurrent readers (WAL snapshot isolation); every connection is query-only."""
    return _engine(lambda: open_encrypted(path, key, read_only=True), pool_size=pool_size, begin="BEGIN")
