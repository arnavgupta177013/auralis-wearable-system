"""The scheduled retention job (privacy/retention.py): when it runs, what stops it, and that everything else goes on
beside it. The clocks are set by the tests; the order of events is forced with gates, never with waiting times."""

from __future__ import annotations

import asyncio
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from _harness import Clock
from _sessions import Recorder
from auralis_backend.lifecycle import TaskSupervisor
from auralis_backend.persistence.store import StorageError
from auralis_backend.privacy import retention as job_module
from auralis_backend.privacy.retention import RetentionJob
from auralis_backend.sessions.service import SessionNotFoundError
from test_analytics_lifecycle import Analytics
from test_device_cancellation import principal
from test_session_reads import TIMEOUT, Gate, System, hold_in_snapshot, scenario, until

NOW = datetime(2027, 2, 1, tzinfo=UTC)


@pytest.fixture(autouse=True)
def no_pauses(monkeypatch):
    monkeypatch.setattr(job_module, "PAUSE_S", 0.0)
    monkeypatch.setattr(job_module, "REST", 0.0)


class Job:
    """The job of a running system in which two more devices have an old session each."""

    def __init__(self, system: System, days: int | None = 30, now: datetime = NOW) -> None:
        self.system, self.store = system, system.store
        self.wall, self.mono = Clock(now), 0.0
        self.others = []
        for i in range(2):
            rec = Recorder(self.store, f"old-{i}", start=datetime(2026, 12, 2 + i, tzinfo=UTC))
            rec.boot().windows(3).disconnect()
            self.others.append(rec.session_id)
        self.store.replace_retention(days, 14)
        self.job = RetentionJob(utc_now=lambda: self.wall.now, monotonic=lambda: self.mono)
        self.job.start(self.store, system.ingestion)

    def later(self, seconds: float) -> None:
        self.wall.now += timedelta(seconds=seconds)
        self.mono += seconds

    def sessions(self) -> int:
        with self.store.reader().snapshot() as conn:
            q = "SELECT count(*) FROM recording_sessions WHERE expiring_at IS NULL"
            return int(conn.exec_driver_sql(q).scalar_one())

    def rows(self) -> int:
        with self.store.reader().snapshot() as conn:
            return int(conn.exec_driver_sql("SELECT count(*) FROM records").scalar_one())

    def before_step(self, monkeypatch: Any, number: int, act: Any) -> None:
        """Do ``act`` on the writer thread directly before the ``number``-th step (from 1)."""
        real, calls = self.store.retention_step, [0]

        def step(now: datetime, *, limit: int) -> Any:
            calls[0] += 1
            if calls[0] == number:
                act()
            return real(now, limit=limit)

        monkeypatch.setattr(self.store, "retention_step", step)


# ------------------------------------------------------------------------------------------------- the run
def test_a_run_deletes_every_expired_session_in_small_steps(tmp_path, monkeypatch):
    monkeypatch.setattr(job_module, "STEP_ROWS", 2)

    async def body(system: System) -> None:
        j, steps = Job(system), []
        real = j.store.retention_step
        monkeypatch.setattr(j.store, "retention_step", lambda *a, **k: steps.append(real(*a, **k)) or steps[-1])
        run = await j.job.apply()
        assert (run.outcome, run.expired, run.erased) == ("completed", 3, 3)
        assert max(step.rows for step in steps) == 2
        assert run.steps > 6
        assert (j.sessions(), j.rows()) == (0, 0)
        again = await j.job.apply()
        assert (again.outcome, again.expired, again.erased) == ("completed", 0, 0)

    scenario(tmp_path, body)


def test_every_step_is_written_by_the_writer_thread(tmp_path, monkeypatch):
    """Neither the event loop nor a second connection writes: the store has one writer."""

    async def body(system: System) -> None:
        j, threads = Job(system), set()
        real = j.store.retention_step

        def step(now: datetime, *, limit: int) -> Any:
            threads.add(threading.current_thread().name)
            return real(now, limit=limit)

        monkeypatch.setattr(j.store, "retention_step", step)
        assert (await j.job.apply()).expired == 3
        assert len(threads) == 1
        assert threads.pop().startswith("auralis-writer")

    scenario(tmp_path, body)


def test_the_limit_counts_from_the_last_record_to_the_day(tmp_path):
    async def body(system: System) -> None:
        # 60 days after the second session began, a little less after it ended
        j = Job(system, days=60, now=datetime(2027, 1, 31, tzinfo=UTC))
        await j.job.apply()
        assert j.sessions() == 2
        j.later(3600.0)
        await j.job.apply()
        assert j.sessions() == 1

    scenario(tmp_path, body)


def test_without_a_limit_nothing_is_deleted_however_old_or_full(tmp_path):
    async def body(system: System) -> None:
        j = Job(system, days=None)
        j.wall.now += timedelta(days=9000)
        j.job.start(system.store, system.ingestion)
        object.__setattr__(j.store.config, "max_database_bytes", 1)  # the limit of the database is far exceeded
        assert (await j.job.apply()).expired == 0
        assert j.sessions() == 3

    scenario(tmp_path, body)


@pytest.mark.parametrize("days", [None, 3650])
def test_a_limit_removed_or_extended_during_a_run_holds_at_once(tmp_path, monkeypatch, days):
    """The session that was already deleted for its readers is erased to its end; no other is touched."""

    async def body(system: System) -> None:
        j = Job(system)
        j.before_step(monkeypatch, 2, lambda: j.store.replace_retention(days, 14))
        run = await j.job.apply()
        assert (run.expired, run.erased) == (1, 1)
        assert j.sessions() == 2

    scenario(tmp_path, body)


def test_the_job_runs_by_itself_and_ends_with_the_application(tmp_path, monkeypatch):
    monkeypatch.setattr(job_module, "FIRST_RUN_S", 0.0)
    monkeypatch.setattr(job_module, "INTERVAL_S", 0.0)

    async def body(system: System) -> None:
        j = Job(system)
        tasks = TaskSupervisor()
        tasks.spawn("privacy-retention", j.job.run())
        await until(lambda: j.rows() == 0 and j.job.counters.get("runs") > 3)
        with pytest.raises(ValueError, match="already running"):
            tasks.spawn("privacy-retention", j.job.run())
        assert await tasks.shutdown(TIMEOUT) == []
        assert tasks.failures == []

    scenario(tmp_path, body)


def test_two_runs_never_overlap(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        j, gate = Job(system), Gate()
        system.gates = [gate]  # type: ignore[attr-defined]
        j.before_step(monkeypatch, 1, gate.hold)
        first = asyncio.create_task(j.job.apply())
        await gate.entered()
        assert (await j.job.apply()).outcome == "running"
        gate.release.set()
        assert (await first).expired == 3

    scenario(tmp_path, body)


# ---------------------------------------------------------------------------------------------------- clocks
@pytest.mark.parametrize("jump", [timedelta(days=400), timedelta(days=-400), timedelta(minutes=6)])
def test_a_changed_clock_deletes_nothing_until_it_has_been_steady(tmp_path, jump):
    async def body(system: System) -> None:
        j = Job(system)
        j.later(3600.0)
        j.wall.now += jump
        assert (await j.job.apply()).outcome == "clock_changed"
        assert j.sessions() == 3
        j.later(3600.0)
        run = await j.job.apply()
        assert (run.outcome, run.expired) == ("completed", 0 if jump.days < 0 else 3)

    scenario(tmp_path, body)


def test_a_small_correction_of_the_clock_is_not_a_change(tmp_path):
    async def body(system: System) -> None:
        j = Job(system)
        for _ in range(100):
            j.later(3600.0)
            j.wall.now += timedelta(seconds=30)
            assert (await j.job.apply()).outcome == "completed"

    scenario(tmp_path, body)


def test_a_clock_changed_during_a_run_ends_it(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        j = Job(system)

        def jump() -> None:
            j.wall.now += timedelta(days=1)

        j.before_step(monkeypatch, 1, jump)
        run = await j.job.apply()
        assert (run.outcome, run.expired) == ("clock_changed", 1)
        assert j.sessions() == 2

    scenario(tmp_path, body)


# -------------------------------------------------------------------------------------------------- failures
def test_a_failed_step_ends_the_run_and_the_next_one_goes_on(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        j = Job(system)

        def fail() -> None:
            raise StorageError("disk_io", "disk full")

        j.before_step(monkeypatch, 3, fail)
        run = await j.job.apply()
        assert (run.outcome, run.expired) == ("failed", 1)
        assert j.job.counters.get("failures") == 1
        assert (await j.job.apply()).expired == 2
        assert j.rows() == 0

    scenario(tmp_path, body)


def test_without_an_open_store_there_is_no_run(tmp_path):
    async def body(system: System) -> None:
        job = RetentionJob()
        assert (await job.apply()).outcome == "unavailable"
        job.start(None, None)
        assert (await job.apply()).outcome == "unavailable"

    scenario(tmp_path, body)


def test_a_cancelled_run_finishes_its_step_and_nothing_more(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        j, gate = Job(system), Gate()
        system.gates = [gate]  # type: ignore[attr-defined]
        j.before_step(monkeypatch, 1, gate.hold)
        tasks = TaskSupervisor()
        tasks.spawn("privacy-retention", j.job.apply())
        await gate.entered()
        assert await tasks.shutdown(0.01) == ["privacy-retention"]  # still owned, and named
        gate.release.set()
        await until(lambda: not tasks.running)
        assert (j.sessions(), j.rows() > 0) == (2, True)
        assert (await j.job.apply()).erased == 3  # the next start goes on where this one stopped

    scenario(tmp_path, body)


# ---------------------------------------------------------------------------------------- beside everything else
def test_an_expired_session_is_gone_for_every_reader_at_once(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        a, gate = Analytics(system), Gate()
        system.gates = [gate]  # type: ignore[attr-defined]
        j = Job(system)
        before = await a.ask("summary")
        assert before
        real, order = j.store.retention_step, []

        def step(now: datetime, *, limit: int) -> Any:
            done = real(now, limit=limit)
            order.append(done)
            if len(order) == 1:
                gate.hold()
            return done

        monkeypatch.setattr(j.store, "retention_step", step)
        run = asyncio.create_task(j.job.apply())
        await gate.entered()
        assert order[0].expired == system.sid
        note = system.write()  # waits behind the step on the writer
        for read in (system.read(), a.ask("summary"), system.svc.get_session(principal(), system.sid)):
            with pytest.raises(SessionNotFoundError):
                await read
        gate.release.set()
        with pytest.raises(SessionNotFoundError):
            await note
        assert (await run).expired == 3

    scenario(tmp_path, body)


def test_a_reading_that_began_before_is_completed(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        gate = hold_in_snapshot(monkeypatch, system)
        system.gates = [gate]  # type: ignore[attr-defined]
        j, reading = Job(system), system.read()
        await gate.entered()
        assert (await j.job.apply()).expired == 3
        gate.release.set()
        assert await reading  # its snapshot still shows the session, whole

    scenario(tmp_path, body)


def test_what_is_being_recorded_meanwhile_is_stored(tmp_path, monkeypatch):
    monkeypatch.setattr(job_module, "STEP_ROWS", 1)

    async def body(system: System) -> None:
        j = Job(system)
        live = Recorder(j.store, "live", start=NOW - timedelta(days=40))
        live.boot()  # connected: old, but never expired
        run = asyncio.create_task(j.job.apply())
        for _ in range(20):
            await system.ingestion.call_writer(lambda: live.windows(1))
        assert (await run).expired == 3
        with j.store.reader().snapshot() as conn:
            q = "SELECT count(*) FROM records WHERE record_type = 'inference'"
            assert conn.exec_driver_sql(q).scalar_one() == 20

    scenario(tmp_path, body)
