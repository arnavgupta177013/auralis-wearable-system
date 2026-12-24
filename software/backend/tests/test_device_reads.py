"""Ownership of the reads of the device service (services/reads.py; devices/service.py ``_read``, ``_view``, ``stop``).

Python cannot stop a running thread. A cancelled device request therefore ends at once while the read it submitted runs
to its end, and the service accounts for that worker: a shutdown waits for it within its deadline and names it if it
is still there. "Worker" is the thread that runs a read, "snapshot" the read transaction it may hold at that moment; the
tests hold each of them separately.

Real encrypted temporary stores with synthetic records and a simulated transport. Everything that must happen in some
order is ordered by events and barriers; no test depends on how long anything takes.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from _devices import KEY, AdvertisingTransport, bearer, device_client, enrol, headers, register, scan
from _sessions import Recorder, store_dir
from _store import make_store
from auralis_backend.devices.service import DeviceService, RegistryUnavailableError
from auralis_backend.gateway.transport import DiscoveredPeer
from auralis_backend.ingestion.service import IngestionService
from auralis_backend.persistence.store import StorageError, StorageState
from auralis_backend.services.reads import OwnedReads, ReadFailedError
from auralis_backend.services.telemetry import TelemetryServices
from auralis_backend.sessions.service import SessionService
from auralis_backend.settings import Settings
from test_device_cancellation import cancel, outcome, principal, start
from test_session_reads import TIMEOUT, Gate, cancelled, until

ALL = ["read", "write", "admin"]
UNFINISHED = ["device_reads"]
SECRET = "disk I/O error at C:/secret"


class System:
    """The store, its writer, and the device and session services as the application runs them."""

    def __init__(self, tmp_path: Path) -> None:
        self.root = store_dir(tmp_path)
        self.store = make_store(self.root)
        rec = Recorder(self.store, "syn-1")
        rec.boot().windows(3).status(1).disconnect()
        self.dev, self.sid = rec.device_id, rec.session_id
        self.ingestion = IngestionService(self.store)
        self.ingestion.start()
        self.svc = DeviceService(storage_enabled=True)
        self.svc.start(self.store, self.ingestion, None)
        self.sessions = SessionService(storage_enabled=True)
        self.sessions.start(self.store, self.ingestion)
        self.telemetry = TelemetryServices(
            Settings(environment="test", shutdown_timeout_s=1.0), store=self.store, ingestion=self.ingestion
        )
        self.gates: list[Gate] = []

    @property
    def snapshots(self) -> int:
        return self.store._snapshots.active

    def gate(self) -> Gate:
        self.gates.append(Gate())
        return self.gates[-1]

    def read(self) -> asyncio.Task[Any]:
        return asyncio.create_task(self.svc.get(principal(), self.dev))

    def hold(self, monkeypatch: Any, *, snapshot: bool = True, failure: Exception | None = None) -> Gate:
        """Hold every lookup of a device on its worker: with its snapshot open, or after its database work."""
        gate, real = self.gate(), self.svc.repo.get  # type: ignore[union-attr]

        def held(device_id: str) -> Any:
            if snapshot:
                with self.store.reader().snapshot() as conn:
                    gate.hold()
                    assert conn.exec_driver_sql("SELECT count(*) FROM devices").scalar_one() == 1  # it still works
                row = real(device_id)
            else:
                row = real(device_id)
                gate.hold()
            gate.completed += 1
            if failure is not None:
                raise failure
            return row

        monkeypatch.setattr(self.svc.repo, "get", held)
        return gate


def scenario(tmp_path: Path, body: Callable[[System], Awaitable[None]]) -> None:
    """Run ``body`` on a running system. Whatever happens, held workers are released before the loop ends."""

    @contextlib.asynccontextmanager
    async def running() -> AsyncIterator[System]:
        system = System(tmp_path)
        try:
            yield system
        finally:
            for g in system.gates:
                g.release.set()
            await system.telemetry.stop()

    async def main() -> None:
        async with running() as system:
            await body(system)

    asyncio.run(main())


# ------------------------------------------------------------------------------------- a read and its worker
def test_a_read_that_succeeds_leaves_nothing_behind(tmp_path):
    async def body(system: System) -> None:
        assert (await system.read()).device_id == system.dev
        await until(lambda: not system.svc._reads)
        assert (system.svc.in_flight, system.svc._reads.abandoned) == (0, 0)
        assert await system.svc.stop(TIMEOUT) == []
        assert system.svc.counters.get("reads_completed_after_cancellation") == 0

    scenario(tmp_path, body)


def test_a_read_that_fails_is_reported_to_its_caller_and_leaves_nothing_behind(tmp_path, monkeypatch, caplog):
    async def body(system: System) -> None:
        def broken(_: str) -> Any:
            raise OSError(SECRET)

        monkeypatch.setattr(system.svc.repo, "get", broken)
        with pytest.raises(RegistryUnavailableError) as failed:
            await system.read()
        assert failed.value.reason == "storage_read_failed"
        assert isinstance(failed.value.__cause__, OSError)
        assert system.svc.counters.get("persistence_failures") == 1
        assert await system.svc.stop(TIMEOUT) == []

    scenario(tmp_path, body)
    assert "secret" not in caplog.text


def test_a_read_cancelled_before_its_worker_starts_never_runs(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        busy_gate = system.gate()
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(1))
        busy = loop.run_in_executor(None, busy_gate.hold)  # the only worker is taken
        await busy_gate.entered()
        ran: list[str] = []
        monkeypatch.setattr(system.svc.repo, "get", ran.append)
        task = system.read()
        await until(lambda: len(system.svc._reads) == 1)
        await cancelled(task)
        assert await system.svc.stop(TIMEOUT) == []  # nothing to wait for: it is certain that it will never run
        busy_gate.release.set()
        await busy
        await loop.run_in_executor(None, lambda: None)  # the queue behind the busy worker has been worked off
        assert ran == []
        assert system.svc.counters.get("reads_completed_after_cancellation") == 0

    scenario(tmp_path, body)


def test_a_read_cancelled_inside_its_snapshot_is_held_until_its_worker_ends(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        gate = system.hold(monkeypatch)
        task = system.read()
        await gate.entered()
        await cancelled(task)  # at once: the worker has not moved
        assert (gate.completed, system.snapshots, system.svc.in_flight) == (0, 1, 0)
        assert (len(system.svc._reads), system.svc._reads.abandoned) == (1, 1)
        assert await system.svc.stop(0.05) == UNFINISHED
        gate.release.set()
        assert await system.svc.stop(TIMEOUT) == []  # returns once the worker has ended
        assert (gate.completed, len(system.svc._reads)) == (1, 0)
        assert system.svc.counters.get("reads_completed_after_cancellation") == 1

    scenario(tmp_path, body)


def test_a_read_cancelled_after_its_database_work_is_held_until_its_worker_ends(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        gate = system.hold(monkeypatch, snapshot=False)
        task = system.read()
        await gate.entered()
        await cancelled(task)
        assert system.snapshots == 0  # no transaction is open, the worker still runs
        assert await system.svc.stop(0.05) == UNFINISHED
        assert await system.telemetry.stop() == []  # and the store is free to close
        assert system.store.state is StorageState.CLOSED
        gate.release.set()
        assert await system.svc.stop(TIMEOUT) == []

    scenario(tmp_path, body)


@pytest.mark.parametrize("fails", [False, True])
def test_a_cancellation_that_races_the_end_of_the_worker_observes_it_once(tmp_path, monkeypatch, fails):
    """The worker has ended and is settled, but the request has not run again when it is cancelled."""

    async def body(system: System) -> None:
        if fails:
            monkeypatch.setattr(system.svc.repo, "get", lambda _: (_ for _ in ()).throw(OSError(SECRET)))
        ended = system.svc._reads._ended

        def ended_then_cancelled(work: Any) -> None:
            ended(work)
            task.cancel()

        monkeypatch.setattr(system.svc._reads, "_ended", ended_then_cancelled)
        task = system.read()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert system.svc.counters.get("reads_completed_after_cancellation") == 1
        assert system.svc.counters.get("persistence_failures") == int(fails)
        assert (len(system.svc._reads), await system.svc.stop(TIMEOUT)) == (0, [])

    scenario(tmp_path, body)


def test_a_failure_nobody_waits_for_is_counted_and_logged_without_its_message(tmp_path, monkeypatch, caplog):
    reported: list[Any] = []

    async def body(system: System) -> None:
        asyncio.get_running_loop().set_exception_handler(lambda _, context: reported.append(context))
        gate = system.hold(monkeypatch, failure=OSError(SECRET))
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
    failed = [r for r in caplog.records if r.getMessage() == "device.persistence_failed"]
    assert len(failed) == 1
    assert "secret" not in caplog.text + repr([vars(r) for r in failed])


def test_repeated_cancellation_neither_releases_nor_counts_the_worker_twice(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        gate = system.hold(monkeypatch)
        task = system.read()
        await gate.entered()
        for _ in range(3):
            task.cancel()
            await asyncio.sleep(0)
        await cancelled(task)
        assert await system.svc.stop(0.05) == UNFINISHED
        gate.release.set()
        assert await system.svc.stop(TIMEOUT) == []
        assert system.svc.counters.get("reads_completed_after_cancellation") == 1

    scenario(tmp_path, body)


def test_device_and_session_reads_run_at_the_same_time_and_are_owned_separately(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        together = threading.Barrier(4, timeout=TIMEOUT)  # the four pooled read connections of the store
        meeting = threading.Event()
        meeting.set()
        get, records = system.svc.repo.get, system.sessions.repo.records  # type: ignore[union-attr]

        def meet_device(device_id: str) -> Any:
            if meeting.is_set():
                with system.store.reader().snapshot():
                    together.wait()  # passes only when four snapshots are open at once
            return get(device_id)

        def meet_session(*a: Any, **k: Any) -> Any:
            if meeting.is_set():
                together.wait()
            return records(*a, **k)

        monkeypatch.setattr(system.svc.repo, "get", meet_device)
        monkeypatch.setattr(system.sessions.repo, "records", meet_session)

        def history() -> asyncio.Task[bytes]:
            return asyncio.create_task(system.sessions.inferences(principal(), system.sid, None, None, 10))

        await asyncio.gather(system.read(), system.read(), history(), history())
        meeting.clear()
        gate = system.hold(monkeypatch)
        task = system.read()
        await gate.entered()
        await cancelled(task)
        assert len(await history()) > 0  # a held device read keeps no session read from running
        assert await system.sessions.stop(TIMEOUT) == []  # and is not theirs
        assert await system.svc.stop(0.05) == UNFINISHED

    scenario(tmp_path, body)


def test_a_read_for_which_no_worker_can_be_had_is_refused(tmp_path):
    async def body(system: System) -> None:
        workers = ThreadPoolExecutor(1)
        asyncio.get_running_loop().set_default_executor(workers)
        workers.shutdown()
        with pytest.raises(RegistryUnavailableError) as refused:
            await system.read()
        assert refused.value.reason == "storage_read_failed"
        assert await system.svc.stop(TIMEOUT) == []
        assert len(system.svc._reads) == 0
        assert system.svc.counters.get("persistence_failures") == 1

    scenario(tmp_path, body)


class _QueuedThenFailed(ThreadPoolExecutor):
    """What an executor does that cannot start another thread: the work is queued, then ``submit`` raises. Here a
    worker that was already there has even begun it."""

    begun: Callable[[], object]

    def submit(self, fn: Any, /, *args: Any, **kwargs: Any) -> Future[Any]:
        super().submit(fn, *args, **kwargs)
        self.begun()
        raise RuntimeError("can't start new thread")


def test_a_worker_that_runs_although_its_submission_failed_is_still_owned():
    async def main() -> None:
        gate, abandoned, idle = Gate(), [], asyncio.Event()
        reads = OwnedReads(abandoned.append, idle.set)
        workers = _QueuedThenFailed(1)
        workers.begun = lambda: gate.started.wait(TIMEOUT)
        asyncio.get_running_loop().set_default_executor(workers)
        try:
            with pytest.raises(ReadFailedError) as failed:
                await reads.run(gate.hold)
            assert isinstance(failed.value.failure, RuntimeError)
            assert (len(reads), reads.abandoned) == (1, 1)
        finally:
            gate.release.set()
        async with asyncio.timeout(TIMEOUT):
            await idle.wait()
        assert (len(reads), abandoned) == (0, [None])

    asyncio.run(main())


# --------------------------------------------------------------------------------------- shutdown of the service
def test_a_shutdown_waits_for_an_abandoned_worker_and_refuses_every_new_operation(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        gate = system.hold(monkeypatch)
        task = system.read()
        await gate.entered()
        await cancelled(task)
        stopping = asyncio.create_task(system.svc.stop(TIMEOUT))
        await until(lambda: system.svc.readiness()[2] == "stopping")
        for _ in range(20):
            await asyncio.sleep(0)
        assert not stopping.done()
        svc, who, dev = system.svc, principal(), system.dev
        refused: list[Callable[[], Awaitable[Any]]] = [
            lambda: svc.list_devices(who, None, 5),
            lambda: svc.get(who, dev),
            lambda: svc.discovery_state(who),
            lambda: svc.capabilities(who, dev),
            lambda: svc.compatibility(who, dev),
            lambda: svc.live(who, dev),
            lambda: svc.health(who, dev),
            lambda: svc.update(who, dev, "x"),
            lambda: svc.revoke(who, dev, KEY),
            lambda: svc.request_connection(who, dev),
            lambda: svc.register(who, "cnd_" + "0" * 24, None, KEY),
            lambda: svc.start_scan(who, 1, lambda *_: pytest.fail("a scan started")),
        ]
        for operation in refused:
            with pytest.raises(RegistryUnavailableError) as e:
                await operation()
            assert e.value.reason == "stopping"
        assert svc.counters.get("operations_refused_stopping") == len(refused)
        assert len(svc._reads) == 1  # none of them submitted a read
        gate.release.set()
        assert await stopping == []
        assert gate.completed == 1

    scenario(tmp_path, body)


def test_a_reading_request_that_is_still_running_is_an_unfinished_operation(tmp_path, monkeypatch):
    """Not cancelled: its worker is reported through the request that waits for it. It is allowed to finish."""

    async def body(system: System) -> None:
        gate = system.hold(monkeypatch)
        task = system.read()
        await gate.entered()
        assert system.svc.in_flight == 1
        assert await system.svc.stop(0.05) == ["device_operations"]
        abandoned = system.read  # both kinds at once
        monkeypatch.setattr(system.svc, "_closed", False)
        other = abandoned()
        await until(lambda: len(system.svc._reads) == 2)
        await cancelled(other)
        assert await system.svc.stop(0.05) == ["device_operations", "device_reads"]
        gate.release.set()
        assert (await task).device_id == system.dev
        assert await system.svc.stop(TIMEOUT) == []

    scenario(tmp_path, body)


def test_a_request_between_two_of_its_reads_is_waited_for(tmp_path, monkeypatch):
    """A live view makes several reads; the shutdown begins during the first and covers the ones that follow."""

    async def body(system: System) -> None:
        gate = system.hold(monkeypatch)
        task = asyncio.create_task(system.svc.live(principal(), system.dev))
        await gate.entered()
        stopping = asyncio.create_task(system.svc.stop(TIMEOUT))
        await until(lambda: system.svc.readiness()[2] == "stopping")
        gate.release.set()
        assert await stopping == []
        assert task.done()
        assert task.result().inference is not None

    scenario(tmp_path, body)


@pytest.mark.parametrize("operation", ["update", "revoke", "request_connection"])
def test_the_read_of_a_cancelled_write_request_is_owned_and_nothing_is_written(tmp_path, monkeypatch, operation):
    async def body(system: System) -> None:
        gate = system.hold(monkeypatch)
        svc, who = system.svc, principal()
        call = {
            "update": lambda: svc.update(who, system.dev, "New name"),
            "revoke": lambda: svc.revoke(who, system.dev, KEY),
            "request_connection": lambda: svc.request_connection(who, system.dev),
        }[operation]
        task = asyncio.create_task(call())
        await gate.entered()
        await cancelled(task)
        assert await svc.stop(0.05) == UNFINISHED
        gate.release.set()
        assert await svc.stop(TIMEOUT) == []
        row = await asyncio.to_thread(svc.repo.get, system.dev)  # type: ignore[union-attr]
        assert (row.display_name, row.revoked) == (None, False)
        assert [svc.counters.get(n) for n in ("updates", "revocations", "connection_requests")] == [0, 0, 0]

    scenario(tmp_path, body)


def test_a_hanging_read_takes_no_time_from_discovery_and_the_gateway(tmp_path, monkeypatch):
    """They end first, each with the whole of what is left; the reads are waited for afterwards, within the same
    deadline."""
    order: list[Any] = []

    async def body(system: System) -> None:
        gate = system.hold(monkeypatch)
        task = system.read()
        await gate.entered()
        running = system.read()  # one request is cancelled, one still waits
        await until(lambda: len(system.svc._reads) == 2)
        await cancelled(task)

        async def scan_ends(timeout_s: float) -> bool:
            order.append(("discovery", timeout_s > 0.4))
            return True

        class Gateway:
            async def stop(self, timeout_s: float) -> list[str]:
                order.append(("gateway", timeout_s > 0.4))
                return []

        monkeypatch.setattr(system.svc.discovery, "stop", scan_ends)
        system.svc.gateway = Gateway()  # type: ignore[assignment]
        loop = asyncio.get_running_loop()
        began = loop.time()
        assert await system.svc.stop(0.5) == ["device_operations", "device_reads"]
        assert loop.time() - began < 5.0  # bounded by the one deadline (generous: a busy machine)
        system.svc.gateway = None
        gate.release.set()
        await running

    scenario(tmp_path, body)
    assert order == [("discovery", True), ("gateway", True)]


def test_a_drained_service_is_reported_as_drained_even_when_no_time_is_left(tmp_path):
    async def body(system: System) -> None:
        await system.read()
        await until(lambda: not system.svc._reads)
        assert await system.svc.stop(0.0) == []

    scenario(tmp_path, body)


def test_the_store_stays_open_under_an_abandoned_snapshot(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        gate = system.hold(monkeypatch)
        task = system.read()
        await gate.entered()
        await cancelled(task)
        assert await system.svc.stop(0.05) == UNFINISHED
        assert await system.telemetry.stop() == ["persistence"]
        assert system.store.state is not StorageState.CLOSED
        with pytest.raises(StorageError) as locked:
            make_store(system.root)
        assert locked.value.code == "storage_locked"
        monkeypatch.setattr(system.svc.repo, "get", lambda _: None)
        gate.release.set()
        assert await system.svc.stop(TIMEOUT) == []
        assert await system.telemetry.stop() == []
        assert system.store.state is StorageState.CLOSED

    scenario(tmp_path, body)


# ----------------------------------------------------------------------------------------------- the application
@pytest.fixture
def transport() -> AdvertisingTransport:
    t = AdvertisingTransport()
    t.add("syn-1")
    return t


@contextlib.contextmanager
def hold_lookup(c: Any, monkeypatch: Any, *, inside: bool) -> Iterator[Gate]:
    """Hold every device lookup of a running application, inside or outside a snapshot."""
    runtime = c.app.state.runtime
    gate, real = Gate(), runtime.devices.repo.get

    def held(device_id: str) -> Any:
        if inside:
            with runtime.telemetry.store.reader().snapshot():
                gate.hold()
            return None
        gate.hold()
        return real(device_id)

    monkeypatch.setattr(runtime.devices.repo, "get", held)
    try:
        yield gate
    finally:
        gate.release.set()


def test_the_application_names_a_device_read_it_could_not_wait_for(tmp_path, transport, monkeypatch):
    """With an active snapshot, a connected device and a deadline that passes: the gateway still ends cleanly, the store
    is not closed under the snapshot, and the shutdown is not reported as complete (the process then exits with 1,
    ``__main__.serve_exit_status``)."""
    from auralis_backend.__main__ import serve_exit_status  # noqa: PLC0415 - the command line, for this one rule

    with contextlib.ExitStack() as held, device_client(tmp_path, transport, shutdown_timeout_s=0.3) as c:
        s = enrol(c, scopes=ALL)
        dev = register(c, s)["device_id"]
        runtime = c.app.state.runtime
        gate = held.enter_context(hold_lookup(c, monkeypatch, inside=True))
        task = start(c, runtime.devices.get, principal(), dev)
        assert gate.started.wait(TIMEOUT)
        cancel(c, task)
        assert isinstance(outcome(c, task), asyncio.CancelledError)
    assert runtime.shutdown_completed
    assert runtime.unfinished_at_shutdown == ["device_reads", "persistence"]
    assert transport.active == {}
    assert serve_exit_status(started=True, shutdown_completed=True, unfinished_tasks=2) == 1
    store = runtime.telemetry.store
    assert store.state is not StorageState.CLOSED
    done = threading.Event()
    for _ in range(1000):
        if not store.stop_reading():
            break
        done.wait(0.01)
    store.close()


def test_the_application_waits_for_a_device_read_that_ends_in_time(tmp_path, transport, monkeypatch):
    with device_client(tmp_path, transport, shutdown_timeout_s=TIMEOUT) as c:
        s = enrol(c, scopes=ALL)
        dev = register(c, s)["device_id"]
        runtime = c.app.state.runtime
        with contextlib.ExitStack() as held:
            gate = held.enter_context(hold_lookup(c, monkeypatch, inside=True))
            task = start(c, runtime.devices.get, principal(), dev)
            assert gate.started.wait(TIMEOUT)
            cancel(c, task)
            held.pop_all()  # still held when the shutdown begins ...
        real = runtime.devices.gateway.stop

        async def stop_then_release(**kw: Any) -> Any:
            try:
                return await real(**kw)
            finally:
                gate.release.set()  # ... and until the gateway has ended

        monkeypatch.setattr(runtime.devices.gateway, "stop", stop_then_release)
    assert runtime.unfinished_at_shutdown == []
    assert runtime.devices.counters.get("reads_completed_after_cancellation") == 1
    assert runtime.telemetry.store.state is StorageState.CLOSED


def test_a_normal_shutdown_after_every_kind_of_device_read_leaves_nothing(tmp_path, transport):
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        dev = register(c, s)["device_id"]
        for path in ("", f"/{dev}", f"/{dev}/status", f"/{dev}/capabilities", f"/{dev}/compatibility", f"/{dev}/live"):
            assert c.get("/api/v1/devices" + path, headers=bearer(s)).status_code in (200, 404)
        assert len(scan(c, s)) == 1
        runtime = c.app.state.runtime
    assert runtime.unfinished_at_shutdown == []
    assert (len(runtime.devices._reads), runtime.devices.in_flight) == (0, 0)
    assert runtime.telemetry.store.state is StorageState.CLOSED


def test_cancelling_requests_neither_starts_nor_repeats_a_write(tmp_path, transport, monkeypatch):
    """A frontend that gives up on a request and sends it again with the same key: one registration."""
    transport.others = [DiscoveredPeer("other-1", "Headphones", -30)]
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        candidate = scan(c, s)[0]["candidate_id"]
        devices = c.app.state.runtime.devices
        gate, real = Gate(), devices.repo.idempotency

        def held(*a: Any) -> Any:
            gate.hold()
            return real(*a)

        monkeypatch.setattr(devices.repo, "idempotency", held)
        who = principal()
        first = start(c, devices.register, who, candidate, None, KEY)
        assert gate.started.wait(TIMEOUT)  # in its first read, before anything is written
        cancel(c, first)
        assert isinstance(outcome(c, first), asyncio.CancelledError)
        gate.release.set()
        assert devices.counters.get("registrations") == 0
        assert c.get("/api/v1/devices", headers=bearer(s)).json()["items"] == []
        for _ in range(2):  # sent again: created once, then replayed
            r = c.post("/api/v1/devices", json={"candidate_id": candidate}, headers=headers(s, KEY))
            assert r.status_code == 201
        assert devices.counters.get("registrations") == 1
        assert devices.counters.get("idempotency_replays") == 1
        assert len(c.get("/api/v1/devices", headers=bearer(s)).json()["items"]) == 1
