"""Ownership of a history read (sessions/service.py ``_read``, ``stop``; persistence/store.py ``reader``, ``close``).

Python cannot stop a running thread. Cancelling a request therefore never ends the database read it submitted: the
read stays accounted for until its worker has finished, a shutdown that cannot wait for it says so, and the store is
not closed (its instance lock not released, its keys not forgotten) under an open snapshot.

Real encrypted temporary stores with synthetic records. Reads are held inside their snapshot with events, so every
interleaving is deterministic; no test depends on how long anything takes.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import threading
import time
from collections.abc import AsyncIterator, Callable, Coroutine
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from _devices import enrol
from _sessions import NOTE, Recorder, annotate, get, history_client, recording, service, store_dir
from _store import make_store
from auralis_backend.contracts.session_models import AnnotationCreate
from auralis_backend.ingestion.service import IngestionService
from auralis_backend.persistence.store import StorageError, StorageState
from auralis_backend.services.telemetry import TelemetryServices
from auralis_backend.sessions import service as session_module
from auralis_backend.sessions.service import HistoryUnavailableError, SessionService
from auralis_backend.settings import Settings
from test_device_cancellation import cancel, principal, start

TIMEOUT = 10.0
UNFINISHED = ["session_reads"]


class System:
    """The store, its writer and the session service as the application runs them."""

    def __init__(self, tmp_path: Path) -> None:
        self.root = store_dir(tmp_path)
        self.store = make_store(self.root)
        rec = Recorder(self.store)
        rec.boot().windows(3).disconnect()
        self.sid = rec.session_id
        self.ingestion = IngestionService(self.store)
        self.ingestion.start()
        self.svc = SessionService(storage_enabled=True)
        self.svc.start(self.store, self.ingestion)
        self.telemetry = TelemetryServices(
            Settings(environment="test", shutdown_timeout_s=1.0), store=self.store, ingestion=self.ingestion
        )

    def read(self) -> asyncio.Task[bytes]:
        return asyncio.create_task(self.svc.inferences(principal(), self.sid, None, None, 10))

    def write(self) -> asyncio.Task[Any]:
        return asyncio.create_task(self.svc.create_annotation(principal(), self.sid, AnnotationCreate(**NOTE), None))


class Gate:
    """Holds whoever passes ``hold`` until released, and counts who came (``waiting``) and who completed."""

    def __init__(self) -> None:
        self.started, self.release = threading.Event(), threading.Event()
        self.completed = 0
        self.waiting, self._lock = 0, threading.Lock()

    def hold(self) -> None:
        with self._lock:
            self.waiting += 1
        self.started.set()
        assert self.release.wait(TIMEOUT)

    async def entered(self) -> None:
        await until(self.started.is_set)


async def until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(TIMEOUT):
        while not condition():
            await asyncio.sleep(0.001)


def hold_in_snapshot(monkeypatch: Any, system: System, failure: Exception | None = None) -> Gate:
    """Hold every page read after its query ran, with its snapshot open."""
    gate, real = Gate(), system.svc.repo.records  # type: ignore[union-attr]

    def held(conn: Any, *a: Any, **k: Any) -> Any:
        rows = real(conn, *a, **k)
        gate.hold()
        assert conn.exec_driver_sql("SELECT count(*) FROM records").scalar_one() > 0  # the snapshot still works
        gate.completed += 1
        if failure is not None:
            raise failure
        return rows

    monkeypatch.setattr(system.svc.repo, "records", held)
    return gate


def scenario(tmp_path: Path, body: Callable[[System], Coroutine[Any, Any, None]]) -> None:
    """Run ``body`` on a running system. Whatever happens, held readers are released before the loop ends."""

    @contextlib.asynccontextmanager
    async def running() -> AsyncIterator[System]:
        system = System(tmp_path)
        try:
            yield system
        finally:
            for g in system.__dict__.get("gates", ()):
                g.release.set()
            await system.telemetry.stop()

    async def main() -> None:
        async with running() as system:
            await body(system)

    asyncio.run(main())


async def cancelled(task: asyncio.Task[Any]) -> None:
    """Cancel ``task``; its caller sees the cancellation at once, not when the worker is done."""
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        async with asyncio.timeout(TIMEOUT):
            await task


# --------------------------------------------------------------------------------------- the session service
def test_a_read_cancelled_while_it_runs_is_accounted_for_until_its_worker_ends(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        gate = hold_in_snapshot(monkeypatch, system)
        system.gates = [gate]  # type: ignore[attr-defined]
        task = system.read()
        await gate.entered()
        await cancelled(task)
        assert gate.completed == 0
        assert await system.svc.stop(0.05) == UNFINISHED  # cancellation followed by an immediate shutdown
        gate.release.set()
        assert await system.svc.stop(TIMEOUT) == []  # returns once the worker has ended, and says so
        assert gate.completed == 1

    scenario(tmp_path, body)


def test_shutdown_waits_for_the_worker_of_a_cancelled_read(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        gate = hold_in_snapshot(monkeypatch, system)
        system.gates = [gate]  # type: ignore[attr-defined]
        task = system.read()
        await gate.entered()
        await cancelled(task)
        stopping = asyncio.create_task(system.svc.stop(TIMEOUT))
        await until(lambda: system.svc.readiness()[2] == "stopping")
        for _ in range(20):
            await asyncio.sleep(0)
        assert not stopping.done()
        with pytest.raises(HistoryUnavailableError):  # nothing new is admitted meanwhile
            await system.svc.inferences(principal(), system.sid, None, None, 10)
        gate.release.set()
        assert await stopping == []
        assert gate.completed == 1

    scenario(tmp_path, body)


def test_repeated_cancellation_does_not_release_the_worker(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        gate = hold_in_snapshot(monkeypatch, system)
        system.gates = [gate]  # type: ignore[attr-defined]
        task = system.read()
        await gate.entered()
        for _ in range(3):
            task.cancel()
            await asyncio.sleep(0)
        await cancelled(task)
        assert await system.svc.stop(0.05) == UNFINISHED
        gate.release.set()
        assert await system.svc.stop(TIMEOUT) == []

    scenario(tmp_path, body)


def test_a_read_cancelled_while_its_page_is_serialised_is_accounted_for(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        gate, real = Gate(), session_module._body
        system.gates = [gate]  # type: ignore[attr-defined]

        def held(*a: Any) -> bytes:
            gate.hold()
            return real(*a)

        monkeypatch.setattr(session_module, "_body", held)
        task = system.read()
        await gate.entered()
        await cancelled(task)
        assert await system.svc.stop(0.05) == UNFINISHED
        # its snapshot has ended: the store is free to close although the worker still builds the answer
        assert await system.telemetry.stop() == []
        assert system.store.state is StorageState.CLOSED
        gate.release.set()
        assert await system.svc.stop(TIMEOUT) == []

    scenario(tmp_path, body)


def test_a_read_cancelled_before_its_worker_starts_never_runs(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        gate = Gate()
        system.gates = [gate]  # type: ignore[attr-defined]
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(1))
        busy = loop.run_in_executor(None, gate.hold)  # the only worker is taken
        await gate.entered()
        ran: list[int] = []
        monkeypatch.setattr(system.svc.repo, "find", lambda *a: ran.append(1))
        task = system.read()
        await until(lambda: system.svc.in_flight == 1)
        await cancelled(task)
        assert await system.svc.stop(TIMEOUT) == []  # nothing is left behind, and nothing had to be waited for
        gate.release.set()
        await busy
        await loop.run_in_executor(None, lambda: None)  # the queue behind the busy worker has been worked off
        assert ran == []

    scenario(tmp_path, body)


def test_a_worker_that_fails_after_its_caller_was_cancelled_is_observed(tmp_path, monkeypatch, caplog):
    reported: list[Any] = []

    async def body(system: System) -> None:
        asyncio.get_running_loop().set_exception_handler(lambda _, context: reported.append(context))
        gate = hold_in_snapshot(monkeypatch, system, OSError("disk I/O error at C:/secret"))
        system.gates = [gate]  # type: ignore[attr-defined]
        task = system.read()
        await gate.entered()
        await cancelled(task)
        assert system.svc.counters.get("persistence_failures") == 0
        gate.release.set()
        assert await system.svc.stop(TIMEOUT) == []
        assert system.svc.counters.get("persistence_failures") == 1
        assert system.svc.counters.get("reads_completed_after_cancellation") == 1
        gc.collect()

    scenario(tmp_path, body)
    assert reported == []  # no "exception was never retrieved"
    assert "secret" not in caplog.text


def test_a_cancellation_that_arrives_after_the_worker_has_ended_still_observes_its_outcome(tmp_path, monkeypatch):
    """The worker is done and settled, but the request has not run again yet when it is cancelled."""

    async def body(system: System) -> None:
        def broken(*_: Any) -> Any:
            raise OSError("disk I/O error")

        monkeypatch.setattr(system.svc.repo, "find", broken)
        ended = system.svc._reads._ended

        def ended_then_cancelled(work: Any) -> None:
            ended(work)
            task.cancel()

        monkeypatch.setattr(system.svc._reads, "_ended", ended_then_cancelled)
        task = system.read()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert system.svc.counters.get("reads_completed_after_cancellation") == 1
        assert system.svc.counters.get("persistence_failures") == 1
        assert await system.svc.stop(TIMEOUT) == []

    scenario(tmp_path, body)


def test_a_read_without_an_executor_is_refused_and_leaves_nothing_behind(tmp_path):
    async def body(system: System) -> None:
        workers = ThreadPoolExecutor(1)
        asyncio.get_running_loop().set_default_executor(workers)
        workers.shutdown()
        with pytest.raises(HistoryUnavailableError) as refused:
            await system.read()
        assert refused.value.reason == "storage_read_failed"
        assert await system.svc.stop(TIMEOUT) == []

    scenario(tmp_path, body)


def test_reads_and_writes_running_at_shutdown_all_complete(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        gate = hold_in_snapshot(monkeypatch, system)
        system.gates = [gate]  # type: ignore[attr-defined]
        reads = [system.read() for _ in range(3)]
        await gate.entered()
        writes = [system.write() for _ in range(3)]
        dropped = system.read()
        await until(lambda: system.svc.in_flight >= 4)
        stopping = asyncio.create_task(system.svc.stop(TIMEOUT))
        await asyncio.sleep(0)
        dropped.cancel()
        gate.release.set()
        assert await stopping == []
        assert [len(b) > 0 for b in await asyncio.gather(*reads)] == [True] * 3
        assert [o.status_code for o in await asyncio.gather(*writes)] == [201] * 3
        assert await system.telemetry.stop() == []
        assert system.store.state is StorageState.CLOSED

    scenario(tmp_path, body)


def test_reads_do_not_wait_for_each_other(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        gate, real = Gate(), system.svc.repo.records  # type: ignore[union-attr]
        system.gates = [gate]  # type: ignore[attr-defined]
        together = threading.Barrier(3, timeout=TIMEOUT)

        def meet(*a: Any, **k: Any) -> Any:
            together.wait()  # passes only when three snapshots are open at once
            return real(*a, **k)

        monkeypatch.setattr(system.svc.repo, "records", meet)
        pages = await asyncio.gather(*(system.read() for _ in range(3)))
        assert len({bytes(p) for p in pages}) == 1
        assert await system.svc.stop(TIMEOUT) == []

    scenario(tmp_path, body)


# ----------------------------------------------------------------------------------------------- the store
def test_the_store_is_not_closed_under_a_read_that_outlived_the_shutdown(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        gate = hold_in_snapshot(monkeypatch, system)
        system.gates = [gate]  # type: ignore[attr-defined]
        task = system.read()
        await gate.entered()
        await cancelled(task)
        assert await system.svc.stop(0.05) == UNFINISHED
        assert await system.telemetry.stop() == ["persistence"]
        assert system.store.state is not StorageState.CLOSED
        with pytest.raises(StorageError) as refused:  # the instance lock is still held
            make_store(system.root)
        assert refused.value.code == "storage_locked"
        with pytest.raises(StorageError) as late:  # and no further read may begin
            system.store.reader().max_change_seq()
        assert late.value.code == "storage_not_open"
        gate.release.set()
        assert await system.svc.stop(TIMEOUT) == []
        assert await system.telemetry.stop() == []  # now it closes
        assert system.store.state is StorageState.CLOSED

    scenario(tmp_path, body)
    make_store(store_dir(tmp_path)).close()  # and opens again


def test_a_statement_that_outlives_the_shutdown_is_interrupted(tmp_path):
    """A running statement (here one of many seconds) holds the snapshot; SQLite can stop it, so the store closes and
    the process can end."""
    long = "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n LIMIT 80000000) SELECT count(*) FROM n"

    async def body(system: System) -> None:
        begun = threading.Event()

        def query() -> None:
            with system.store.reader().snapshot() as conn:
                begun.set()
                conn.exec_driver_sql(long).scalar_one()

        async def operation() -> None:
            async with system.svc._operation():
                await system.svc._read(query)

        task = asyncio.create_task(operation())
        await until(begun.is_set)
        await cancelled(task)
        assert await system.svc.stop(0.05) == UNFINISHED
        assert await system.telemetry.stop() == []
        assert system.store.state is StorageState.CLOSED
        assert await system.svc.stop(TIMEOUT) == []
        assert system.svc.counters.get("persistence_failures") == 1

    scenario(tmp_path, body)


def test_closing_a_store_with_an_open_snapshot_is_refused(tmp_path):
    store = make_store(store_dir(tmp_path))
    with store.reader().snapshot() as conn:
        with pytest.raises(StorageError) as e:
            store.close()
        assert e.value.code == "readers_active"
        assert conn.exec_driver_sql("SELECT count(*) FROM storage_metadata").scalar_one() > 0
    store.close()
    assert store.state is StorageState.CLOSED


# ----------------------------------------------------------------------------------------- the application
def test_the_application_reports_a_read_it_could_not_wait_for(tmp_path, monkeypatch):
    with recording(tmp_path) as store:
        rec = Recorder(store)
        rec.boot().windows(3).disconnect()
        sid = rec.session_id
    gate = Gate()
    with history_client(tmp_path, shutdown_timeout_s=0.2) as c:
        s = enrol(c)
        runtime, svc = c.app.state.runtime, service(c)
        assert get(c, s, f"/{sid}/inferences").status_code == 200
        real = svc.repo.records

        def held(*a: Any, **k: Any) -> Any:
            gate.hold()
            return real(*a, **k)

        monkeypatch.setattr(svc.repo, "records", held)
        task = start(c, svc.inferences, principal(), sid, None, None, 10)
        assert gate.started.wait(TIMEOUT)
        cancel(c, task)
        # Released only when the shutdown has run to its end: whatever it reports, it did not wait for this read.
        ended = runtime.telemetry.stop

        async def stop_then_release() -> list[str]:
            try:
                return await ended()
            finally:
                gate.release.set()

        monkeypatch.setattr(runtime.telemetry, "stop", stop_then_release)
    assert runtime.shutdown_completed
    assert runtime.unfinished_at_shutdown == ["session_reads", "persistence"]
    store = runtime.telemetry.store
    assert store.state is not StorageState.CLOSED
    deadline = time.monotonic() + TIMEOUT
    while store.stop_reading() and time.monotonic() < deadline:
        time.sleep(0.01)
    store.close()  # the read has ended now, so it closes


def test_a_normal_shutdown_after_reads_and_writes_leaves_nothing(tmp_path):
    with recording(tmp_path) as store:
        rec = Recorder(store)
        rec.boot().windows(3).disconnect()
        sid = rec.session_id
    with history_client(tmp_path) as c:
        s = enrol(c)
        runtime = c.app.state.runtime
        assert get(c, s, f"/{sid}/inferences").status_code == 200
        assert annotate(c, s, sid).status_code == 201
    assert runtime.unfinished_at_shutdown == []
    assert runtime.telemetry.store.state is StorageState.CLOSED
