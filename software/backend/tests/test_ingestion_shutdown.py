"""Ingestion shutdown within its deadline, and loss evidence that stays bounded and exactly counted through a
prolonged storage outage (ingestion/service.py).

Shutdown: a full queue, a writer blocked inside a database operation, a consumer that already ended unexpectedly,
producers blocked on queue space (racing the stop, or cancelled while waiting), a batch in progress and repeated
stop requests. In every case ``stop`` returns within ``timeout_s``, no future is left pending, and none reports a
commit that was not confirmed. A write that cannot finish is abandoned, never cancelled underneath the store:
the store is then not closed, and the process still exits (the writer is a daemon thread).

Outage: every batch fails for longer than the carry limits. Memory stays bounded (one frozen recovery batch, re-sent
unchanged, plus bounded counts), ``carried_loss`` equals the records whose loss is not yet committed, and once
storage returns the committed loss gaps add up to exactly the records lost, never merged across devices, origins
or boots.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError

from _store import SIM, FakeProtector, Session, device, make_store
from auralis_backend.domain.common import DataOrigin
from auralis_backend.domain.sessions import GapKind
from auralis_backend.ingestion import service as M
from auralis_backend.ingestion.service import (
    IngestionConfig,
    IngestionLossError,
    IngestionService,
    IngestionStoppedError,
)
from auralis_backend.persistence.batches import IngestEnvelope
from auralis_backend.persistence.schema import gaps
from auralis_backend.persistence.store import StorageConfig, TelemetryStore

TESTS = Path(__file__).resolve().parent
SLACK_S = 0.5  # scheduling slack on a loaded Windows host (15.6 ms timer resolution)


def run(coro: Coroutine[Any, Any, Any]) -> Any:
    return asyncio.run(coro)


def cfg(**kw: Any) -> IngestionConfig:
    base: dict[str, Any] = {"flush_interval_s": 0.0, "retry_backoff_s": 0.001, "batch_max_records": 1}
    base.update(kw)
    return IngestionConfig(**base)


@pytest.fixture
def store(tmp_path):
    s = make_store(tmp_path / "store")
    yield s
    if s.state.value != "closed":
        s.close()


async def until(pred: Callable[[], bool], timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not pred():
        assert loop.time() < end, "condition not reached"
        await asyncio.sleep(0.002)


def block_writes(store: TelemetryStore) -> tuple[threading.Event, threading.Event]:
    """Make the next write block inside the database call until ``release`` is set; ``entered`` is set once a
    write is blocked."""
    release, entered = threading.Event(), threading.Event()
    real = store.write_batch

    def stuck(b):
        entered.set()
        release.wait(30)
        return real(b)

    store.write_batch = stuck
    return release, entered


async def timed_stop(ing: IngestionService, timeout_s: float) -> float:
    t0 = time.monotonic()
    # The outer bound only turns a stop that would never return into a failure (instead of a hung test run).
    await asyncio.wait_for(ing.stop(timeout_s=timeout_s), timeout_s + 10)
    return time.monotonic() - t0


def settled(fut: asyncio.Future[Any]) -> BaseException | None:
    assert fut.done(), "a future was left pending"
    return None if fut.cancelled() else fut.exception()


# ============================================================================================== shutdown
def test_stop_returns_within_its_deadline_with_a_full_queue_and_a_writer_blocked_in_the_database(store):
    async def go():
        release, entered = block_writes(store)
        ing = IngestionService(store, cfg(queue_capacity=2))
        ing.start()
        sess = Session(device(store))
        in_flight = await ing.submit(sess.start())
        await until(entered.is_set)
        queued = [await ing.submit(sess.windows(1)) for _ in range(2)]
        assert ing.queue_depth == 2  # full: stop() cannot queue its marker
        elapsed = await timed_stop(ing, 0.2)
        assert elapsed < 0.2 + SLACK_S
        assert not ing.stopped_cleanly
        e = settled(in_flight)
        assert isinstance(e, IngestionStoppedError)
        assert "may or may not be stored" in str(e)  # never reported as committed, nor as a recorded loss
        assert all(isinstance(settled(f), IngestionStoppedError) for f in queued)
        assert ing.writer_active  # the write could not be cancelled: the store must stay open
        release.set()
        await until(lambda: not ing.writer_active)

    run(go())


def test_producers_blocked_on_a_full_queue_are_released_by_stop(store):
    async def go():
        release, entered = block_writes(store)
        ing = IngestionService(store, cfg(queue_capacity=1))
        ing.start()
        sess = Session(device(store))
        await ing.submit(sess.start())
        await until(entered.is_set)
        await ing.submit(sess.windows(1))  # the queue is full
        producers = [asyncio.ensure_future(ing.submit(sess.windows(1))) for _ in range(5)]
        await asyncio.sleep(0.02)
        assert not any(p.done() for p in producers)  # all waiting for space
        assert await timed_stop(ing, 0.2) < 0.2 + SLACK_S
        await asyncio.wait_for(asyncio.gather(*producers, return_exceptions=True), 1)
        for p in producers:  # each producer got its future back, failed: nothing waits forever
            fut = p.result()
            assert isinstance(settled(fut), IngestionStoppedError)
        with pytest.raises(IngestionStoppedError):
            await ing.submit(sess.windows(1))
        release.set()

    run(go())


def test_a_producer_cancelled_while_waiting_for_space_leaves_nothing_behind(store):
    async def go():
        release, entered = block_writes(store)
        ing = IngestionService(store, cfg(queue_capacity=1))
        ing.start()
        sess = Session(device(store))
        await ing.submit(sess.start())
        await until(entered.is_set)
        await ing.submit(sess.windows(1))
        received = ing.counters.snapshot()["envelopes_received"]
        waiting = asyncio.ensure_future(ing.submit(sess.windows(1)))
        await asyncio.sleep(0.02)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert ing.queue_depth == 1  # the cancelled envelope was never queued
        assert ing.counters.snapshot()["envelopes_received"] == received
        release.set()
        await ing.stop(timeout_s=2)
        assert ing.stopped_cleanly

    run(go())


def test_shutdown_racing_many_producers_never_reports_an_unconfirmed_commit(store):
    async def go():
        ing = IngestionService(store, cfg(queue_capacity=4, batch_max_records=8, flush_interval_s=0.002))
        ing.start()
        sess = Session(device(store))
        await (await ing.submit(sess.start()))

        async def produce() -> list[asyncio.Future[Any]]:
            futures = []
            for _ in range(20):
                try:
                    futures.append(await ing.submit(sess.windows(1)))
                except IngestionStoppedError:
                    break
            return futures

        producers = [asyncio.ensure_future(produce()) for _ in range(6)]
        await asyncio.sleep(0.01)
        await ing.stop(timeout_s=2)
        results = await asyncio.wait_for(asyncio.gather(*producers), 2)
        futures = [f for fs in results for f in fs]
        committed = sum(1 for f in futures if settled(f) is None)
        assert all(isinstance(settled(f), IngestionStoppedError) for f in futures if settled(f) is not None)
        # Exactly the acknowledged envelopes are stored: nothing acknowledged is missing, nothing unacknowledged
        # was reported as committed.
        assert store.reader().record_counts(origins=SIM)["inference"] == committed
        assert ing.stopped_cleanly

    run(go())


def test_a_batch_in_progress_is_committed_when_it_finishes_within_the_deadline(store):
    async def go():
        release, entered = block_writes(store)
        ing = IngestionService(store, cfg())
        ing.start()
        sess = Session(device(store))
        fut = await ing.submit(sess.start())
        await until(entered.is_set)
        threading.Timer(0.05, release.set).start()
        await ing.stop(timeout_s=5)
        assert settled(fut) is None
        assert fut.result().inserted == 1
        assert ing.stopped_cleanly
        assert not ing.writer_active

    run(go())


def test_a_consumer_that_ended_unexpectedly_fails_everything_and_stop_is_prompt(store, caplog):
    async def go():
        ing = IngestionService(store, cfg(queue_capacity=4))

        async def defect(items):
            raise RuntimeError("defect in the consumer")

        ing._commit = defect  # type: ignore[method-assign]
        ing.start()
        sess = Session(device(store))
        first = await ing.submit(sess.start())
        await until(lambda: ing._task is not None and ing._task.done())
        e = settled(first)
        assert isinstance(e, IngestionStoppedError)
        assert "before the records were written; they are not stored" in str(e)  # the defect preceded any write
        with pytest.raises(IngestionStoppedError):
            await ing.submit(sess.windows(1))  # refused at once, never left waiting in a queue nobody reads
        assert await timed_stop(ing, 1) < SLACK_S
        assert not ing.stopped_cleanly

    with caplog.at_level(logging.ERROR, logger="auralis_backend.ingestion"):
        run(go())
    assert any("task.failed" in r.getMessage() for r in caplog.records)


def test_repeated_and_concurrent_stop_requests_share_one_shutdown(store):
    async def go():
        release, entered = block_writes(store)
        ing = IngestionService(store, cfg())
        ing.start()
        sess = Session(device(store))
        await ing.submit(sess.start())
        await until(entered.is_set)
        threading.Timer(0.05, release.set).start()
        stops = [asyncio.ensure_future(ing.stop(timeout_s=5)) for _ in range(3)]
        await asyncio.wait_for(asyncio.gather(*stops), 6)
        first = ing._stop_task
        await ing.stop(timeout_s=5)  # after completion: returns at once, nothing runs twice
        assert ing._stop_task is first
        assert ing.stopped_cleanly

    run(go())


def test_a_second_stop_with_a_shorter_timeout_returns_within_its_own_deadline(store):
    async def go():
        release, entered = block_writes(store)
        ing = IngestionService(store, cfg())
        ing.start()
        await ing.submit(Session(device(store)).start())
        await until(entered.is_set)
        first = asyncio.ensure_future(ing.stop(timeout_s=0.5))
        await asyncio.sleep(0)
        assert await timed_stop(ing, 0.05) < 0.05 + SLACK_S
        await first
        release.set()

    run(go())


def test_stop_before_start_and_on_an_idle_service_is_clean(store):
    async def go():
        ing = IngestionService(store, cfg())
        await ing.stop(timeout_s=1)
        assert ing.stopped_cleanly
        assert not ing.writer_active
        ing2 = IngestionService(store, cfg())
        ing2.start()
        await ing2.stop(timeout_s=1)
        assert ing2.stopped_cleanly

    run(go())


def test_the_writer_thread_refuses_work_after_stop(store):
    async def go():
        ing = IngestionService(store, cfg())
        ing.start()
        assert await ing.call_writer(lambda: 41 + 1) == 42
        await ing.stop(timeout_s=1)
        with pytest.raises(IngestionStoppedError):
            await ing.call_writer(lambda: 1)

    run(go())


def test_a_writer_job_that_raises_reports_to_its_caller_and_the_writer_keeps_serving(store):
    def fail() -> None:
        raise OSError("synthetic job failure")

    async def go():
        ing = IngestionService(store, cfg())
        ing.start()
        with pytest.raises(OSError, match="synthetic job failure"):
            await ing.call_writer(fail)
        assert await ing.call_writer(lambda: 6 * 7) == 42  # the thread survived the failed job
        await ing.stop(timeout_s=1)
        assert ing.stopped_cleanly

    run(go())


def test_a_writer_job_cancelled_before_it_started_never_runs(store):
    async def go():
        release, entered = block_writes(store)
        ing = IngestionService(store, cfg())
        ing.start()
        await ing.submit(Session(device(store)).start())
        await until(entered.is_set)
        ran = []
        job = asyncio.ensure_future(ing.call_writer(ran.append, 1))
        await asyncio.sleep(0.01)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        release.set()
        await ing.stop(timeout_s=2)
        assert ran == []

    run(go())


STUCK_PROCESS = textwrap.dedent(
    """
    import asyncio, pathlib, sys, threading
    from _store import Session, device, make_store
    from auralis_backend.ingestion.service import IngestionConfig, IngestionService
    from auralis_backend.services.telemetry import TelemetryServices

    async def main():
        store = make_store(pathlib.Path(sys.argv[1]))
        ing = IngestionService(store, IngestionConfig(flush_interval_s=0, batch_max_records=1))
        ing.start()
        sess = Session(device(store))
        await (await ing.submit(sess.start()))
        entered = threading.Event()
        real = store.write_batch
        def stuck(b):  # a write that never returns (a hung disk): it can only be abandoned
            entered.set()
            threading.Event().wait()
            return real(b)
        store.write_batch = stuck
        await ing.submit(sess.windows(2))
        while not entered.is_set():
            await asyncio.sleep(0.005)
        services = TelemetryServices.__new__(TelemetryServices)
        services.ingestion, services.store = ing, store
        services.settings = type("S", (), {"shutdown_timeout_s": 0.3})()
        unfinished = await services.stop()
        print("UNFINISHED", ",".join(unfinished), ing.writer_active, store.state.value, flush=True)

    asyncio.run(main())  # returns normally: the interpreter must still exit with the writer thread stuck
    """
)


@pytest.mark.skipif(sys.platform != "win32", reason="the store's process-level behaviour is verified on Windows")
def test_a_process_exits_with_a_stuck_writer_and_the_next_start_records_the_unclean_shutdown(tmp_path):
    root = tmp_path / "store"
    proc = subprocess.run(  # noqa: S603 - the test's own interpreter and script
        [sys.executable, "-c", STUCK_PROCESS, str(root)],
        capture_output=True,
        text=True,
        timeout=60,
        env=dict(os.environ, PYTHONPATH=os.pathsep.join([str(TESTS), os.environ.get("PYTHONPATH", "")])),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    # The store was deliberately not closed under the active writer, and the process still ended.
    assert "UNFINISHED telemetry_ingestion,persistence True healthy" in proc.stdout
    store = TelemetryStore(StorageConfig(root), FakeProtector())
    report = store.open()
    try:
        assert report.unclean_shutdown
        assert store.reader().record_counts(origins=SIM) == {"session_start": 1}  # the stuck batch never committed
        with store._tx() as conn:
            [gap] = conn.execute(select(gaps)).all()
        assert (gap.kind, gap.records_missing) == (GapKind.GATEWAY_INTERRUPTED.value, None)
    finally:
        store.close()


# ======================================================================================= bounded outage
def storage_down(store: TelemetryStore) -> dict[str, bool]:
    """Every write fails with a storage I/O error until ``state['down']`` is False."""
    real = store.write_batch
    state = {"down": True}

    def write(b):
        if state["down"]:
            raise OperationalError("INSERT", {}, Exception("disk I/O error"))
        return real(b)

    store.write_batch = write
    return state


async def submit_and_settle(ing: IngestionService, env: IngestEnvelope) -> BaseException | None:
    fut = await ing.submit(env)
    try:
        await fut
    except (IngestionLossError, IngestionStoppedError) as e:
        return e
    return None


def loss_gaps(store: TelemetryStore) -> list[Any]:
    with store._tx() as conn:
        return list(
            conn.execute(select(gaps).where(gaps.c.kind == GapKind.GATEWAY_INGESTION_LOSS.value).order_by(gaps.c.id))
        )


def carried_gap_objects(ing: IngestionService) -> int:
    frozen = 0 if ing._frozen is None else sum(len(e.gaps) for e in ing._frozen.envelopes)
    return frozen + sum(len(c.gaps) for c in ing._carry.values())


def test_a_prolonged_outage_keeps_one_frozen_recovery_batch_and_counts_every_record_once(store):
    async def go():
        ing = IngestionService(store, cfg(retry_attempts=1, recovery_interval_s=0))
        ing.start()
        sess = Session(device(store))
        await (await ing.submit(sess.start()))
        state = storage_down(store)
        outage = M.CARRY_LIMIT + 76  # beyond every limit
        batch_ids = set()
        for _ in range(outage):
            assert isinstance(await submit_and_settle(ing, sess.windows(1)), IngestionLossError)
            if ing._frozen is not None:
                batch_ids.add(ing._frozen.batch_id)
            assert carried_gap_objects(ing) <= 1  # one connection: one loss gap, however long the outage
        assert len(batch_ids) == 1  # the recovery batch is re-sent unchanged, never rebuilt
        assert ing.carried_loss == outage == ing.counters.snapshot()["records_lost"]
        assert ing.counters.snapshot()["recovery_attempts"] >= outage - 1
        state["down"] = False
        assert await submit_and_settle(ing, sess.windows(1)) is None  # storage is back: carried evidence first
        assert ing.carried_loss == 0
        found = loss_gaps(store)
        assert sum(g.records_missing for g in found) == outage  # exact, never twice
        assert all(g.recording_session_pk is not None for g in found)
        await ing.stop(timeout_s=2)
        assert ing.stopped_cleanly

    run(go())


def _varied(env: IngestEnvelope, *, boot_id: str, connection_id: str) -> IngestEnvelope:
    """The envelope's records attributed to another boot and connection (as after reconnections and reboots)."""
    recs = tuple(
        r.model_copy(update={"provenance": r.provenance.model_copy(update={"boot_id": boot_id, "connection_id": c})})
        for r, c in ((r, connection_id) for r in env.records)
    )
    return dataclasses.replace(env, records=recs, gaps=(), events=())


def test_many_reconnections_and_reboots_coarsen_attribution_but_never_the_counts(store, monkeypatch):
    monkeypatch.setattr(M, "LOSS_KEY_LIMIT", 2)
    ing = IngestionService(store, cfg())
    sess = Session(device(store))
    sess.start()
    plan = [  # (boot, connection, records)
        ("b0000001", "con_00000001", 1),
        ("b0000001", "con_00000002", 2),
        ("b0000001", "con_00000003", 3),  # exact keys full: kept per boot, connection not distinguished
        ("b0000001", "con_00000004", 4),
        ("b0000002", "con_00000005", 5),  # a second boot, also per boot
        ("b0000003", "con_00000006", 6),  # boot keys full too: device level, boot not retained
        ("b0000001", "con_00000001", 7),  # a key already held stays exact
    ]
    for boot, con, n in plan:
        ing._carry_envelope(_varied(sess.windows(n), boot_id=boot, connection_id=con))
    [carry] = ing._carry.values()
    assert carry.lost == {("b0000001", 0, "con_00000001"): 8, ("b0000001", 0, "con_00000002"): 2}
    assert carry.boot_lost == {("b0000001", 0): 7, ("b0000002", 0): 5}
    assert carry.device_lost == 6
    assert ing.carried_loss == sum(n for _, _, n in plan) == ing.counters.snapshot()["records_lost"]
    assert ing.counters.snapshot()["loss_attribution_reduced"] == 3 + 4 + 5 + 6
    ing._freeze()
    assert ing.carried_loss == sum(n for _, _, n in plan)  # moved into the frozen batch, not lost, not doubled
    [env] = ing._frozen.envelopes
    gaps_ = [g for _, g in env.gaps]
    assert sum(g.records_missing for g in gaps_) == sum(n for _, _, n in plan)
    assert {(g.boot_id, g.connection_id, g.records_missing) for g in gaps_} == {
        ("b0000001", "con_00000001", 8),
        ("b0000001", "con_00000002", 2),
        ("b0000001", None, 7),
        ("b0000002", None, 5),
        (None, None, 6),
    }
    for g in gaps_:  # the reduced attribution is stated, never implied
        assert ("not distinguished" in g.detail) == (g.boot_id is not None and g.connection_id is None)
        assert ("not retained" in g.detail) == (g.boot_id is None)


def test_evidence_is_never_merged_across_devices_or_origins(store):
    ing = IngestionService(store, cfg())
    a, b = Session(device(store, "peer-synthetic-0a")), Session(device(store, "peer-synthetic-0b"))
    a.start()
    b.start()
    ing._carry_envelope(a.windows(2))
    ing._carry_envelope(b.windows(3))
    other_origin = dataclasses.replace(a.windows(4), gap_origin=DataOrigin.DEVICE_SYNTHETIC)
    ing._carry_envelope(other_origin)
    keys = {(dev.device_pk, origin.value): c.records for (dev, origin), c in ing._carry.items()}
    assert keys == {
        (a.ref.device_pk, "simulated"): 2,
        (b.ref.device_pk, "simulated"): 3,
        (a.ref.device_pk, "device_synthetic"): 4,
    }


def test_gaps_and_events_beyond_the_carry_limit_are_recorded_as_one_gap_of_unknown_count(store, monkeypatch):
    monkeypatch.setattr(M, "CARRY_LIMIT", 2)
    ing = IngestionService(store, cfg())
    sess = Session(device(store))
    env = sess.start()  # opened + assessed events
    for _ in range(2):
        ing._carry_envelope(env)  # four events: two kept, two dropped
    [carry] = ing._carry.values()
    assert (len(carry.events), carry.events_dropped) == (2, 2)
    assert ing.counters.snapshot()["events_lost"] == 2
    ing._freeze()
    [frozen] = ing._frozen.envelopes
    [marker] = [g for _, g in frozen.gaps if g.records_missing is None]
    assert marker.kind is GapKind.GATEWAY_INGESTION_LOSS
    assert "0 gap reports and 2 connection events" in marker.detail


def test_stop_writes_carried_evidence_once_storage_accepts_it(store):
    async def go():
        ing = IngestionService(store, cfg(retry_attempts=1, recovery_interval_s=0))
        ing.start()
        sess = Session(device(store))
        await (await ing.submit(sess.start()))
        state = storage_down(store)
        for _ in range(5):
            await submit_and_settle(ing, sess.windows(2))
        assert ing.carried_loss == 10
        state["down"] = False  # storage is back, but no further traffic arrives
        await ing.stop(timeout_s=2)
        assert ing.stopped_cleanly
        assert ing.carried_loss == 0
        assert sum(g.records_missing for g in loss_gaps(store)) == 10

    run(go())


def test_stop_with_storage_still_refusing_reports_the_unwritten_evidence(store, caplog):
    async def go():
        ing = IngestionService(store, cfg(retry_attempts=1, recovery_interval_s=0))
        ing.start()
        sess = Session(device(store))
        await (await ing.submit(sess.start()))
        storage_down(store)
        for _ in range(3):
            await submit_and_settle(ing, sess.windows(2))
        await ing.stop(timeout_s=1)
        assert not ing.stopped_cleanly
        assert ing.carried_loss == 6
        return sess

    with caplog.at_level(logging.ERROR, logger="auralis_backend.ingestion"):
        run(go())
    [rec] = [r for r in caplog.records if r.getMessage() == "persist.carry_discarded"]
    assert rec.fields == {"code": "stopped_before_storage_accepted_writes", "records": 6}
    # The connection's end was never committed: closing the store records the uncertainty durably.
    del store.write_batch
    store.close()
    reopened = make_store(store.config.directory)
    try:
        with reopened._tx() as conn:
            kinds = [(g.kind, g.records_missing) for g in conn.execute(select(gaps))]
        assert (GapKind.GATEWAY_INTERRUPTED.value, None) in kinds
    finally:
        reopened.close()


def test_stop_past_its_deadline_never_writes_carried_evidence_beside_a_busy_writer(store, caplog):
    """The recovery write blocks in the database past the stop deadline: stop must not queue a second write behind
    it, must report the unwritten evidence, and must leave a future its producer cancelled as cancelled."""

    async def go():
        ing = IngestionService(store, cfg(retry_attempts=1, recovery_interval_s=0))
        ing.start()
        sess = Session(device(store))
        await (await ing.submit(sess.start()))
        state = storage_down(store)
        for _ in range(2):
            await submit_and_settle(ing, sess.windows(1))
        assert ing.carried_loss == 2
        state["down"] = False
        release, entered = block_writes(store)  # the next write (the recovery batch) blocks
        calls = {"n": 0}
        blocked = store.write_batch

        def counted(b):
            calls["n"] += 1
            return blocked(b)

        store.write_batch = counted
        in_flight = await ing.submit(sess.windows(1))
        await until(entered.is_set)
        in_flight.cancel()  # the producer gave up on its own
        writes_before_stop = calls["n"]
        await timed_stop(ing, 0.2)
        assert not ing.stopped_cleanly
        assert calls["n"] == writes_before_stop  # nothing queued behind the blocked write
        assert in_flight.cancelled()
        assert ing.carried_loss == 2  # still reported, neither written nor dropped
        release.set()
        await until(lambda: not ing.writer_active)

    with caplog.at_level(logging.ERROR, logger="auralis_backend.ingestion"):
        run(go())
    [rec] = [r for r in caplog.records if r.getMessage() == "persist.carry_discarded"]
    assert rec.fields == {"code": "stopped_before_storage_accepted_writes", "records": 2}


def test_after_a_consumer_defect_stop_writes_no_carried_evidence_and_the_close_records_the_interruption(store, caplog):
    """Storage accepts writes again, but the consumer ended with a defect: counts derived from its carried state
    are not trusted, so nothing is written; the store's close records the open connection as interrupted, count
    unknown, instead of a count that could be wrong."""

    async def go():
        ing = IngestionService(store, cfg(retry_attempts=1, recovery_interval_s=0))
        ing.start()
        sess = Session(device(store))
        await (await ing.submit(sess.start()))
        state = storage_down(store)
        for _ in range(2):
            await submit_and_settle(ing, sess.windows(1))
        assert ing.carried_loss == 2
        state["down"] = False
        calls = {"n": 0}
        accepting = store.write_batch

        def counted(b):
            calls["n"] += 1
            return accepting(b)

        store.write_batch = counted

        async def defect(items):
            raise RuntimeError("defect in the consumer")

        ing._commit = defect  # type: ignore[method-assign]
        await submit_and_settle(ing, sess.windows(1))
        await until(lambda: ing._task is not None and ing._task.done())
        await timed_stop(ing, 1)
        assert not ing.stopped_cleanly
        assert calls["n"] == 0  # storage would have accepted it: the defect alone keeps the evidence unwritten
        assert ing.carried_loss == 2

    with caplog.at_level(logging.ERROR, logger="auralis_backend.ingestion"):
        run(go())
    [rec] = [r for r in caplog.records if r.getMessage() == "persist.carry_discarded"]
    assert rec.fields == {"code": "stopped_before_storage_accepted_writes", "records": 2}
    del store.write_batch
    store.close()
    reopened = make_store(store.config.directory)
    try:
        with reopened._tx() as conn:
            kinds = [(g.kind, g.records_missing) for g in conn.execute(select(gaps))]
        assert (GapKind.GATEWAY_INTERRUPTED.value, None) in kinds
        assert GapKind.GATEWAY_INGESTION_LOSS.value not in {k for k, _ in kinds}  # no count written from it
    finally:
        reopened.close()


def test_a_data_error_in_the_frozen_batch_discards_it_counted_and_the_next_carry_is_written(store):
    async def go():
        ing = IngestionService(store, cfg(retry_attempts=1, recovery_interval_s=0))
        ing.start()
        sess = Session(device(store))
        await (await ing.submit(sess.start()))
        state = storage_down(store)
        await submit_and_settle(ing, sess.windows(1))  # carried
        await submit_and_settle(ing, sess.windows(1))  # the first carry is frozen and fails with the outage
        frozen = ing._frozen
        assert frozen is not None

        def reject_frozen(b, _real=store.write_batch):
            if b.batch_id == frozen.batch_id:
                raise IntegrityError("INSERT", {}, Exception("constraint"))
            return _real(b)

        state["down"] = False
        store.write_batch = reject_frozen
        assert await submit_and_settle(ing, sess.windows(1)) is None
        assert ing._frozen is None
        assert ing.carried_loss == 0
        assert ing.counters.snapshot()["gaps_lost"] >= 1  # the discarded evidence is counted
        assert sum(g.records_missing for g in loss_gaps(store)) == 1  # the later carry was still written
        await ing.stop(timeout_s=2)

    run(go())


# ============================================================================= a batch interrupted mid-life
# Every envelope taken off the queue belongs to the batch in progress until its future completes: while the batch
# is being collected (waiting up to the flush interval for more), while carried evidence or a retry comes first,
# and while its write is with the writer thread. Whatever interrupts it (a cancellation, a stop past its deadline)
# completes each pending future exactly once and tells the two outcomes apart: records never handed to the writer
# are not stored; records whose write was with the writer may or may not be stored. A cancellation is never a
# clean stop, and ``_writing`` (behind ``idle``) is reset.
NOT_STORED = "before the records were written; they are not stored"
UNKNOWN = "before the commit was confirmed; the records may or may not be stored"


def _collecting(ing: IngestionService) -> Callable[[], bool]:
    """The consumer holds a batch and waits for more: nothing is queued and nothing has been handed to the writer."""
    return lambda: ing._writing and ing._queue.empty()


def _ended(ing: IngestionService) -> Callable[[], bool]:
    """The consumer has ended and its done callback has run (one loop turn after the task is done)."""
    return lambda: ing._closed


class _DeafEvent(asyncio.Event):
    """A wakeup that is lost: holds the consumer in its wait, to exercise a stop deadline expiring there."""

    def set(self) -> None:
        pass


def _message(fut: asyncio.Future[Any]) -> str:
    e = settled(fut)
    assert isinstance(e, IngestionStoppedError), e
    return str(e)


def _stored(store: TelemetryStore) -> int:
    return sum(store.reader().record_counts(origins=SIM).values())


def test_a_consumer_cancelled_while_collecting_a_partial_batch_completes_every_future_and_is_not_clean(store, caplog):
    async def go():
        ing = IngestionService(store, cfg(flush_interval_s=30.0, batch_max_records=64))
        ing.start()
        sess = Session(device(store))
        futs = [await ing.submit(sess.start()), await ing.submit(sess.windows(2)), await ing.submit(sess.windows(1))]
        await until(_collecting(ing))
        futs[1].cancel()  # a producer gave up on one: it is not completed a second time
        ing._task.cancel()  # not by stop(): an unexpected cancellation
        await until(_ended(ing))
        assert futs[1].cancelled()
        assert all(NOT_STORED in _message(f) for f in (futs[0], futs[2]))
        assert not ing.stopped_cleanly
        assert not ing._writing
        assert ing.idle
        assert await timed_stop(ing, 1) < SLACK_S
        assert not ing.stopped_cleanly
        assert not ing.writer_active

    with caplog.at_level(logging.ERROR, logger="auralis_backend.ingestion"):
        run(go())
    assert _stored(store) == 0  # nothing of the batch was written
    assert [r.fields for r in caplog.records if r.getMessage() == "task.failed"] == [  # type: ignore[attr-defined]
        {"task": "ingestion", "cause": "cancelled"}
    ]


def test_a_stop_deadline_that_expires_while_collecting_fails_the_partial_batch_as_not_stored(store, caplog):
    """The consumer is held in its collection wait past the stop deadline (its wakeup is lost and, the queue being
    full, no stop marker can be queued): the envelope it holds was never written, the queued one never taken."""

    async def go():
        ing = IngestionService(store, cfg(queue_capacity=1, flush_interval_s=30.0, batch_max_records=64))
        ing._wakeup = _DeafEvent()
        ing.start()
        sess = Session(device(store))
        held = await ing.submit(sess.start())
        await until(_collecting(ing))
        queued = ing.try_submit(sess.windows(3))
        assert queued is not None
        assert ing._queue.full()
        assert await timed_stop(ing, 0.3) < 0.3 + SLACK_S
        assert NOT_STORED in _message(held)
        assert _message(queued) == "ingestion stopped"
        assert not ing.stopped_cleanly
        assert not ing._writing
        assert ing.idle
        assert not ing.writer_active

    with caplog.at_level(logging.WARNING, logger="auralis_backend.ingestion"):
        run(go())
    assert _stored(store) == 0
    cancelled = [r.fields for r in caplog.records if r.getMessage() == "task.cancelled_at_shutdown"]  # type: ignore[attr-defined]
    assert {"task": "ingestion"} in cancelled
    assert not [r for r in caplog.records if r.getMessage() == "task.failed"]  # stop said why: not a defect


def test_stop_with_a_full_queue_commits_the_partial_batch_without_waiting_for_the_flush_interval(store):
    """With a full queue stop cannot queue its marker; the consumer, collecting, must not wait out the flush
    interval (longer than the stop deadline here) but commit what it holds at once."""

    async def go():
        ing = IngestionService(store, cfg(queue_capacity=1, flush_interval_s=30.0, batch_max_records=64))
        ing.start()
        sess = Session(device(store))
        first = await ing.submit(sess.start())
        await until(_collecting(ing))
        second = ing.try_submit(sess.windows(2))
        assert second is not None
        assert ing._queue.full()
        assert await timed_stop(ing, 2) < SLACK_S
        assert settled(first) is None
        assert settled(second) is None
        assert ing.stopped_cleanly
        assert not ing._writing
        assert ing.idle

    run(go())
    assert _stored(store) == 3  # session start and two windows


def test_cancelled_while_the_write_is_with_the_writer_the_outcome_is_reported_unknown_and_it_does_commit(store):
    async def go():
        release, entered = block_writes(store)
        ing = IngestionService(store, cfg(flush_interval_s=0.05, batch_max_records=64))
        ing.start()
        sess = Session(device(store))
        fut = await ing.submit(sess.start())
        await until(entered.is_set)
        ing._task.cancel()
        await until(_ended(ing))
        assert UNKNOWN in _message(fut)  # the write cannot be recalled from the writer thread
        assert not ing.stopped_cleanly
        assert not ing._writing
        release.set()
        await until(lambda: _stored(store) == 1)  # it committed after all: "unknown" was the honest answer
        await timed_stop(ing, 2)

    run(go())


def test_cancelled_during_a_retry_backoff_the_records_are_reported_not_stored(store):
    """A write that returned an error committed nothing: while the retry waits, the records are not stored."""

    async def go():
        calls: list[int] = []

        def transient(b):
            calls.append(1)
            raise OperationalError("INSERT", {}, Exception("database is locked"))

        store.write_batch = transient
        ing = IngestionService(store, cfg(retry_backoff_s=30.0, retry_attempts=3))
        ing.start()
        sess = Session(device(store))
        fut = await ing.submit(sess.start())
        await until(lambda: len(calls) == 1)
        await asyncio.sleep(0.05)  # the failed attempt's result is back: the consumer sleeps before the retry
        ing._task.cancel()
        await until(_ended(ing))
        assert NOT_STORED in _message(fut)
        assert len(calls) == 1
        assert not ing._writing
        await timed_stop(ing, 1)

    run(go())


def test_cancelled_while_carried_evidence_is_written_first_the_new_batch_is_reported_not_stored(store):
    """The write with the writer is the recovery batch, not the new envelope's: the new records were never
    handed over."""

    async def go():
        real = store.write_batch

        def down(b):
            raise OperationalError("INSERT", {}, Exception("disk I/O error"))

        store.write_batch = down
        ing = IngestionService(store, cfg(retry_attempts=1, recovery_interval_s=0))
        ing.start()
        sess = Session(device(store))
        with pytest.raises(IngestionLossError):
            await (await ing.submit(sess.start()))
        assert ing.carried_loss == 1
        store.write_batch = real
        release, entered = block_writes(store)
        fut = await ing.submit(sess.windows(1))
        await until(entered.is_set)  # the frozen recovery batch is with the writer
        ing._task.cancel()
        await until(_ended(ing))
        assert NOT_STORED in _message(fut)
        release.set()
        await timed_stop(ing, 2)

    run(go())


def test_after_a_split_an_interruption_tells_the_envelope_being_written_from_those_not_yet_reached(store):
    """A data error in a batch of two splits it; while the first envelope's own write is with the writer, the
    second has not been reached: one outcome is unknown, the other is not stored."""

    async def go():
        real = store.write_batch
        release, entered = threading.Event(), threading.Event()

        def write(b):
            if len(b.envelopes) > 1:
                raise IntegrityError("INSERT", {}, Exception("constraint failed"))
            entered.set()
            release.wait(30)
            return real(b)

        store.write_batch = write
        ing = IngestionService(store, cfg(flush_interval_s=0.2, batch_max_records=64))
        sess = Session(device(store))
        ing.start()
        first = ing.try_submit(sess.start())  # both queued before the consumer first runs: one batch
        second = ing.try_submit(sess.windows(1))
        assert first is not None
        assert second is not None
        await until(entered.is_set)
        ing._task.cancel()
        await until(_ended(ing))
        assert UNKNOWN in _message(first)
        assert NOT_STORED in _message(second)
        assert ing.counters.snapshot()["batches_split"] == 1
        release.set()
        await timed_stop(ing, 2)

    run(go())
