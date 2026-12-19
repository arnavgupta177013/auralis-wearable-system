"""The single-instance store lock (persistence/lock.py): exclusive, released on close, safe to release twice, and the
POSIX implementation (exercised with a substitute ``fcntl`` on a separate copy of the module loaded as on Linux;
the module the store uses is never reloaded)."""

from __future__ import annotations

import importlib.util
import sys
import types

import pytest

from auralis_backend.persistence import lock as L


def test_the_lock_is_exclusive_and_released(tmp_path):
    a, b = L.StoreLock(tmp_path / "store.lock"), L.StoreLock(tmp_path / "store.lock")
    a.acquire()
    assert a.held
    with pytest.raises(L.StorageLockedError) as e:
        b.acquire()
    assert e.value.code == "storage_locked"
    assert not b.held
    a.release()
    a.release()  # releasing twice is harmless
    assert not a.held
    b.acquire()
    b.release()


def test_a_link_is_refused_as_the_lock_file(tmp_path, monkeypatch):
    monkeypatch.setattr(L, "check_file", lambda p: (_ for _ in ()).throw(OSError("refused")))
    with pytest.raises(OSError, match="refused"):
        L.StoreLock(tmp_path / "store.lock").acquire()


def test_the_posix_implementation_uses_an_exclusive_non_blocking_flock(tmp_path, monkeypatch):
    calls: list[tuple[int, int]] = []
    fake = types.ModuleType("fcntl")
    fake.LOCK_EX, fake.LOCK_NB, fake.LOCK_UN = 2, 4, 8  # type: ignore[attr-defined]
    held: set[int] = set()

    def flock(fd: int, op: int) -> None:
        calls.append((fd, op))
        if op & fake.LOCK_EX:  # type: ignore[attr-defined]
            if held:
                raise BlockingIOError("locked")
            held.add(fd)
        else:
            held.discard(fd)

    fake.flock = flock  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fcntl", fake)
    monkeypatch.setattr(sys, "platform", "linux")
    spec = importlib.util.spec_from_file_location("auralis_backend.persistence._lock_posix_probe", L.__file__)
    assert spec is not None
    assert spec.loader is not None
    posix = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(posix)
    monkeypatch.undo()
    assert posix._lock.__code__.co_filename == L._lock.__code__.co_filename
    a, b = posix.StoreLock(tmp_path / "store.lock"), posix.StoreLock(tmp_path / "store.lock")
    a.acquire()
    with pytest.raises(posix.StorageLockedError):
        b.acquire()
    a.release()
    lock_nb = fake.LOCK_EX | fake.LOCK_NB  # type: ignore[attr-defined]
    assert [op for _, op in calls] == [lock_nb, lock_nb, fake.LOCK_UN]  # type: ignore[attr-defined]
    assert "auralis_backend.persistence._lock_posix_probe" not in sys.modules
