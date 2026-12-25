"""Cancellation, concurrency and shutdown of the analytics operations. Their reads belong to the session service
(``read_snapshot``): a worker stays accounted for until it has finished, whoever asked for it.

Real encrypted temporary stores with synthetic records. Workers are held with events, so every interleaving is
deterministic; no test depends on how long anything takes.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from _analytics import Consent, analytics_client, play, summary, trends
from _devices import enrol, on_loop
from _sessions import T0, Recorder, get, live_recorder, recording, refusal
from auralis_backend.analytics import service as analytics_module
from auralis_backend.analytics.service import AnalyticsService, ConsentRequiredError, TrendQuery
from auralis_backend.domain.application import SessionAnalytics
from auralis_backend.persistence.store import StorageError, StorageState
from auralis_backend.sessions.service import HistoryUnavailableError
from test_device_cancellation import cancel, principal, start
from test_session_reads import TIMEOUT, UNFINISHED, Gate, System, cancelled, scenario, until

UNAVAILABLE = (503, "service_unavailable")


class Analytics:
    """The analytics of a running system, and a request of each operation."""

    def __init__(self, system: System, consent: Any = None) -> None:
        self.svc = AnalyticsService(system.svc, consent or Consent())
        with system.store.reader().snapshot() as conn:
            self.device = conn.exec_driver_sql("SELECT device_id FROM devices").scalar_one()
        self.sid = system.sid

    def ask(self, operation: str) -> asyncio.Task[bytes]:
        if operation == "summary":
            return asyncio.create_task(self.svc.session_summary(principal(), self.sid))
        day = TrendQuery(self.device, datetime(2026, 12, 1, tzinfo=UTC), datetime(2026, 12, 2, tzinfo=UTC), "hour")
        return asyncio.create_task(self.svc.trends(principal(), day))


def hold(monkeypatch: Any, a: Analytics, operation: str, stage: str, failure: Exception | None = None) -> Gate:
    """Hold the worker of ``operation`` in its snapshot (``read``) or while it builds the answer (``render``)."""
    gate = Gate()

    def holding(real: Callable[..., Any]) -> Callable[..., Any]:
        def held(*args: Any, **kw: Any) -> Any:
            value = real(*args, **kw)
            gate.hold()
            gate.completed += 1
            if failure is not None:
                raise failure
            return value

        return held

    if stage == "read":
        name = "gaps" if operation == "summary" else "windows_in"
        monkeypatch.setattr(a.svc.repo, name, holding(getattr(a.svc.repo, name)))
    elif operation == "summary":
        monkeypatch.setattr(SessionAnalytics, "model_dump_json", holding(SessionAnalytics.model_dump_json))
    else:
        monkeypatch.setattr(analytics_module, "_bucket", holding(analytics_module._bucket))
    return gate


both = pytest.mark.parametrize("operation", ["summary", "trend"])
stages = pytest.mark.parametrize("stage", ["read", "render"])


@both
@stages
def test_a_cancelled_request_ends_at_once_and_its_worker_is_waited_for(tmp_path, monkeypatch, operation, stage):
    async def body(system: System) -> None:
        a = Analytics(system)
        gate = hold(monkeypatch, a, operation, stage)
        system.gates = [gate]  # type: ignore[attr-defined]
        task = a.ask(operation)
        await gate.entered()
        for _ in range(3):  # repeated cancellation releases nothing
            task.cancel()
            await asyncio.sleep(0)
        await cancelled(task)
        assert await system.svc.stop(0.05) == UNFINISHED
        with pytest.raises(HistoryUnavailableError):  # and nothing new begins
            await a.ask(operation)
        if stage == "read":
            assert await system.telemetry.stop() == ["persistence"]
            with pytest.raises(StorageError):
                system.store.close()
        else:  # the snapshot ended before the answer was built, so it does not keep the store open
            assert await system.telemetry.stop() == []
            assert system.store.state is StorageState.CLOSED
        gate.release.set()
        assert await system.svc.stop(TIMEOUT) == []
        assert system.svc.counters.get("reads_completed_after_cancellation") == 1
        assert a.svc.counters.get("session_summaries") + a.svc.counters.get("trend_queries") == 0

    scenario(tmp_path, body)


@both
def test_a_request_cancelled_before_its_worker_starts_reads_nothing(tmp_path, monkeypatch, operation):
    async def body(system: System) -> None:
        a, gate, ran = Analytics(system), Gate(), []
        system.gates = [gate]  # type: ignore[attr-defined]
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(1))
        busy = loop.run_in_executor(None, gate.hold)
        await gate.entered()
        monkeypatch.setattr(system.svc.repo, "snapshot", lambda: ran.append(1))
        task = a.ask(operation)
        await until(lambda: system.svc.in_flight == 1)
        await cancelled(task)
        assert await system.svc.stop(TIMEOUT) == []
        gate.release.set()
        await busy
        await loop.run_in_executor(None, lambda: None)
        assert ran == []

    scenario(tmp_path, body)


@both
def test_a_shutdown_lets_a_running_request_finish(tmp_path, monkeypatch, operation):
    async def body(system: System) -> None:
        a = Analytics(system)
        gate = hold(monkeypatch, a, operation, "read")
        system.gates = [gate]  # type: ignore[attr-defined]
        task = a.ask(operation)
        await gate.entered()
        stopping = asyncio.create_task(system.svc.stop(TIMEOUT))
        await until(lambda: a.svc.readiness()[2] == "stopping")
        assert not stopping.done()
        gate.release.set()
        assert await stopping == []
        assert len(await task) > 0

    scenario(tmp_path, body)


@both
@stages
def test_a_worker_that_fails_is_a_refusal_and_is_counted_once(tmp_path, monkeypatch, caplog, operation, stage):
    async def body(system: System) -> None:
        a = Analytics(system)
        gate = hold(monkeypatch, a, operation, stage, OSError("disk I/O error at C:/secret"))
        gate.release.set()
        with pytest.raises(HistoryUnavailableError) as e:
            await a.ask(operation)
        assert e.value.reason == "storage_read_failed"
        assert system.svc.counters.get("persistence_failures") == 1
        assert await system.svc.stop(TIMEOUT) == []

    scenario(tmp_path, body)
    assert "secret" not in caplog.text


def test_a_store_that_closed_or_never_opened_refuses(tmp_path):
    async def body(system: System) -> None:
        a = Analytics(system)
        assert await system.telemetry.stop() == []
        for operation in ("summary", "trend"):
            with pytest.raises(HistoryUnavailableError) as e:
                await a.ask(operation)
            assert e.value.reason == "storage_unavailable"
        assert a.svc.readiness()[0] == "not_ready"

    scenario(tmp_path, body)


@both
def test_consent_is_asked_before_the_store_and_again_with_the_result(tmp_path, monkeypatch, operation):
    async def body(system: System) -> None:
        consent = Consent("withdrawn")
        a = Analytics(system, consent)
        with monkeypatch.context() as m:
            opened: list[int] = []
            m.setattr(system.svc.repo, "snapshot", lambda: opened.append(1))
            with pytest.raises(ConsentRequiredError):
                await a.ask(operation)
        assert (consent.asked, opened) == (1, [])
        consent.value = "granted"
        gate = hold(monkeypatch, a, operation, "render")
        system.gates = [gate]  # type: ignore[attr-defined]
        task = a.ask(operation)
        await gate.entered()
        consent.value = "withdrawn"
        gate.release.set()
        with pytest.raises(ConsentRequiredError):
            await task
        assert a.svc.counters.get("consent_refusals") == 2

    scenario(tmp_path, body)


# ---------------------------------------------------------------------------------- beside the other operations
def consistent(body: dict[str, Any]) -> int:
    windows = body["coverage"]["windows"]
    assert sum(e["windows"] for e in body["alert_episodes"]) == body["positive_smoothed_windows"]
    valid: int = windows["valid"]
    assert body["positive_fraction_of_valid"] == (body["positive_smoothed_windows"] / valid if valid else None)
    # the pattern below: two of every three windows are positive, committed three at a time
    assert body["positive_smoothed_windows"] * 3 == valid * 2
    return valid


def test_every_answer_during_ingestion_describes_one_committed_state(tmp_path):
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        rec = live_recorder(c, "peer-live", origin="device_live")
        play(rec.boot(), "PPN")
        sid, device, done = rec.session_id, rec.device_id, threading.Event()

        def ingest() -> None:
            try:
                for _ in range(40):
                    play(rec, "PPN")
            finally:
                done.set()

        def read(ask: Callable[[], int]) -> list[int]:
            seen = [ask()]
            while not done.is_set():
                seen.append(ask())
            return seen

        def day() -> int:
            (b,) = trends(c, s, device, "2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z").json()
            assert b["positive_smoothed_windows"] * 3 == b["windows"]["valid"] * 2
            valid: int = b["windows"]["valid"]
            return valid

        with ThreadPoolExecutor(6) as pool:
            writer = pool.submit(ingest)
            readers = [pool.submit(read, lambda: consistent(summary(c, s, sid).json())) for _ in range(2)]
            readers += [pool.submit(read, day) for _ in range(2)]
            readers.append(pool.submit(read, lambda: len(get(c, s, f"/{sid}/inferences", limit=500).json()["items"])))
            writer.result()
            for seen in (r.result() for r in readers):
                assert seen == sorted(seen)  # committed windows never disappear again
        assert consistent(summary(c, s, sid).json()) == day() == 41 * 3
        assert c.app.state.runtime.telemetry.ingestion.counters.get("records_lost") == 0


def test_a_session_deleted_during_the_requests_is_whole_or_gone(tmp_path):
    with recording(tmp_path) as store:
        d = Recorder(store)
        sessions = [play(d.boot(), "PPN").session_id for _ in range(12)]
        d.later(days=10).boot().disconnect()
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        telemetry = c.app.state.runtime.telemetry

        def ask(sid: str) -> int:
            r = summary(c, s, sid)
            if r.status_code == 404:
                assert refusal(r) == (404, "session_not_found")
                return 0
            return consistent(r.json())

        with ThreadPoolExecutor(5) as pool:
            before = [pool.submit(ask, sid) for sid in sessions]
            deletion = pool.submit(
                on_loop, c, telemetry.ingestion.call_writer, telemetry.store.apply_retention, T0 + timedelta(days=5)
            )
            during = [pool.submit(ask, sid) for sid in sessions * 2]
            assert deletion.result()["sessions"] == 12
            assert {f.result() for f in before + during} <= {0, 3}
        assert [ask(sid) for sid in sessions] == [0] * 12


def test_the_application_reports_an_analytics_read_it_could_not_wait_for(tmp_path: Path, monkeypatch: Any) -> None:
    with recording(tmp_path) as store:
        sid = play(Recorder(store).boot(), "PPN").session_id
    gate = Gate()
    with analytics_client(tmp_path, shutdown_timeout_s=0.2) as c:
        runtime = c.app.state.runtime  # type: ignore[attr-defined]
        svc = runtime.analytics
        real = svc.repo.gaps

        def held(*a: Any) -> Any:
            gate.hold()
            return real(*a)

        monkeypatch.setattr(svc.repo, "gaps", held)
        task = start(c, svc.session_summary, principal(), sid)
        assert gate.started.wait(TIMEOUT)
        cancel(c, task)
        ended = runtime.telemetry.stop

        async def stop() -> Any:
            try:
                return await ended()
            finally:
                gate.release.set()

        monkeypatch.setattr(runtime.telemetry, "stop", stop)
    assert runtime.unfinished_at_shutdown == ["session_reads", "persistence"]
    assert runtime.shutdown_completed is True
    store = runtime.telemetry.store
    deadline = time.monotonic() + TIMEOUT
    while store.stop_reading() and time.monotonic() < deadline:
        time.sleep(0.01)
    store.close()  # the read has ended now, so it closes


def test_a_failing_query_is_a_retryable_refusal_without_detail(tmp_path, monkeypatch):
    with recording(tmp_path) as store:
        d = play(Recorder(store, origin="device_live").boot(), "PPN")
        sid, device = d.session_id, d.device_id
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        repo = c.app.state.runtime.analytics.repo

        def broken(*_: Any) -> Any:
            raise OSError("cannot read C:/secret/gateway.db")

        with monkeypatch.context() as m:
            m.setattr(repo, "conflicts", broken)
            m.setattr(repo, "windows_in", broken)
            for r in (summary(c, s, sid), trends(c, s, device, "2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z")):
                assert refusal(r) == UNAVAILABLE
                assert r.json()["error"]["retryable"] is True
                assert r.headers["retry-after"] == "5"
                assert "secret" not in r.text
        assert summary(c, s, sid).status_code == 200
