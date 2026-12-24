"""Accounting of the open read snapshots of a store.

A snapshot lives on a worker thread that nobody can stop. The store therefore counts snapshots from the moment one is
requested (it may still wait for a pooled connection) until its transaction has ended. Closing first refuses new ones;
while any is left the store stays open, because closing would release the instance lock and forget the keys under a
connection that is still in use. SQLite can stop a *statement* that is running (``interrupt``, the one call that is
safe from another thread), so a long query does not have to run to its end.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import Connection, Engine


class SnapshotsRefusedError(RuntimeError):
    """The store is closing."""


class SnapshotGate:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active = 0
        self._refusing = False
        self._drivers: list[Any] = []

    @property
    def active(self) -> int:
        with self._lock:
            return self._active

    def refuse(self) -> int:
        """Admit no further snapshot; returns how many are left. No snapshot can begin once this has returned 0."""
        with self._lock:
            self._refusing = True
            return self._active

    def interrupt(self) -> None:
        """Make the statements running in open snapshots fail (``interrupted``)."""
        with self._lock:  # a connection leaves the list, under this lock, before it returns to the pool
            for driver in self._drivers:
                driver.interrupt()

    @contextmanager
    def snapshot(self, engine: Engine) -> Iterator[Connection]:
        """One read transaction: a consistent snapshot while the writer continues (WAL)."""
        with self._lock:
            if self._refusing:
                raise SnapshotsRefusedError
            self._active += 1
        try:
            with engine.begin() as conn:
                driver = conn.connection.driver_connection
                with self._lock:
                    self._drivers.append(driver)
                try:
                    yield conn
                finally:
                    with self._lock:
                        self._drivers.remove(driver)
        finally:
            with self._lock:
                self._active -= 1
