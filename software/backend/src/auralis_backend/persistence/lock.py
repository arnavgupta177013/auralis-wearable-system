"""Single-instance lock of a storage directory.

Only one process may write a store: SQLite would serialise two writers, but two gateways would each keep their own
in-memory admission state and boot history. The lock is an operating-system lock on ``gateway.lock`` held for the
life of the open store; the operating system releases it when the process ends, so a crashed process never leaves
the store locked.

The deployment target is Windows (``msvcrt`` byte-range lock). The POSIX ``flock`` variant keeps the module
importable elsewhere; the Windows test suite does not exercise it.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import IO

from ..security.paths import check_file

if sys.platform == "win32":
    import msvcrt

    def _lock(f: IO[bytes]) -> None:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)

    def _unlock(f: IO[bytes]) -> None:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _lock(f: IO[bytes]) -> None:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(f: IO[bytes]) -> None:
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)


class StorageLockedError(RuntimeError):
    """Another process holds the store."""

    code = "storage_locked"


class StoreLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._f: IO[bytes] | None = None

    def acquire(self) -> None:
        check_file(self.path)
        f = open(self.path, "a+b")  # noqa: SIM115 - held open for the life of the lock
        try:
            _lock(f)
        except OSError as e:
            f.close()
            raise StorageLockedError("the store is in use by another process") from e
        self._f = f

    def release(self) -> None:
        f, self._f = self._f, None
        if f is None:
            return
        try:
            _unlock(f)
        finally:
            f.close()

    @property
    def held(self) -> bool:
        return self._f is not None
