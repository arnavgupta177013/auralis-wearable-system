"""Telemetry ingestion (ingestion/): batching, backpressure, acknowledgement after commit, idempotent retries,
accounted loss and recovery, poison isolation, publication after commit, bounded metrics."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Coroutine
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy.exc import IntegrityError, OperationalError

from _store import SIM, Session, batch, device, make_store
from auralis_backend.domain.sessions import DataGap, GapKind
from auralis_backend.ingestion import service as service_module
from auralis_backend.ingestion.bus import CommittedRecordBus, SubscriberOverflowError, SubscriptionClosedError
from auralis_backend.ingestion.metrics import Counters, LatencyWindow
from auralis_backend.ingestion.service import (
    IngestionConfig,
    IngestionLossError,
    IngestionService,
    IngestionStoppedError,
)
from auralis_backend.persistence.store import CapacityExceededError, StorageState


def run(coro: Coroutine[Any, Any, Any]) -> Any:
    return asyncio.run(coro)


class Mono:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def store(tmp_path):
    s = make_store(tmp_path / "store")
    yield s
    s.close()


def op_error() -> OperationalError:
    return OperationalError("INSERT", {}, Exception("database is locked"))


def flaky(store, failures: int, exc: Callable[[], Exception] = op_error, *, after_commit: bool = False):
    """Make the next ``failures`` writes fail (optionally after committing, as if the acknowledgement was lost)."""
    real = store.write_batch
    state = {"left": failures, "calls": 0}

    def write(b):
        state["calls"] += 1
        if state["left"] > 0:
            state["left"] -= 1
            if after_commit:
                real(b)
            raise exc()
        return real(b)

    store.write_batch = write
    return state


async def until(pred: Callable[[], bool], timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not pred():
        assert loop.time() < end, "condition not reached"
        await asyncio.sleep(0.002)


def cfg(**kw: Any) -> IngestionConfig:
    base: dict[str, Any] = {"flush_interval_s": 0.005, "retry_backoff_s": 0.001, "recovery_interval_s": 5.0}
    base.update(kw)
    return IngestionConfig(**base)


def test_envelopes_are_acknowledged_after_commit_and_then_published(store):
    async def go():
        ing = IngestionService(store, cfg())
        ing.start()
        sub = ing.bus.subscribe()
        sess = Session(device(store))
        f1 = await ing.submit(sess.start())
        f2 = await ing.submit(sess.windows(3))
        o1, o2 = await f1, await f2
        assert o1.inserted + (o2.inserted if o2 is not o1 else 0) == 4
        got = [await asyncio.wait_for(sub.get(), timeout=5) for _ in range(4)]
        assert [g.change_seq for g in got] == sorted(g.change_seq for g in got)
        # everything published is in storage already
        assert store.reader().max_change_seq() >= got[-1].change_seq
        await ing.stop()
        snap = ing.snapshot()
        assert snap["counters"]["records_committed"] == 4
        assert snap["counters"]["records_received"] == 4
        assert snap["commit_latency"]["count"] == 2
        assert snap["published"] == 4

    run(go())


def test_batches_close_at_the_size_limit(store):
    async def go():
        ing = IngestionService(store, cfg(batch_max_records=3, flush_interval_s=0.2))
        ing.start()
        sess = Session(device(store))
        futs = [await ing.submit(sess.start())] + [await ing.submit(sess.windows(1)) for _ in range(5)]
        await asyncio.gather(*futs)
        await ing.stop()
        # the first envelope holds 1 record and 2 connection events (3 items: a batch of its own); the five
        # single-record envelopes then make batches of 3 and 2
        assert ing.counters.get("batches_committed") == 3
        assert ing.counters.get("records_committed") == 6

    run(go())


def test_backpressure_blocks_the_producer_and_saturation_is_counted(store):
    async def go():
        gate = threading.Event()
        real = store.write_batch

        def slow(b):
            gate.wait(10)
            return real(b)

        store.write_batch = slow
        ing = IngestionService(store, cfg(queue_capacity=2, batch_max_records=1))
        ing.start()
        sess = Session(device(store))
        assert ing.idle
        first = await ing.submit(sess.start())  # taken by the writer, which now blocks
        await until(lambda: ing.queue_depth == 0)
        assert not ing.idle  # the queue is empty, but its batch is not committed
        await ing.submit(sess.windows(1))
        await ing.submit(sess.windows(1))
        assert ing.try_submit(sess.windows(1)) is None
        blocked = asyncio.ensure_future(ing.submit(sess.windows(1)))
        await asyncio.sleep(0.05)
        assert not blocked.done()
        assert ing.counters.get("queue_saturation") == 2
        gate.set()
        last = await blocked
        await last
        await first
        await until(lambda: ing.idle)
        assert ing.counters.get("records_committed") == 4
        await ing.stop()

    run(go())


def test_transient_failures_are_retried_with_the_same_batch(store):
    async def go():
        state = flaky(store, 2)
        ing = IngestionService(store, cfg())
        ing.start()
        sess = Session(device(store))
        out = await (await ing.submit(sess.start()))
        assert out.inserted == 1
        await ing.stop()
        assert state["calls"] == 3
        assert ing.counters.get("batch_retries") == 2
        assert ing.counters.get("records_lost") == 0
        assert store.state is StorageState.HEALTHY

    run(go())


def test_a_lost_acknowledgement_is_retried_without_storing_twice(store):
    async def go():
        flaky(store, 1, after_commit=True)
        ing = IngestionService(store, cfg())
        ing.start()
        sess = Session(device(store))
        out = await (await ing.submit(sess.start()))
        assert out.already_committed
        assert out.inserted == 1
        await ing.stop()
        assert store.reader().record_counts(origins=SIM) == {"session_start": 1}
        assert ing.counters.get("batches_already_committed") == 1

    run(go())


def test_exhausted_retries_are_accounted_as_loss_and_recorded_when_storage_recovers(store):
    async def go():
        mono = Mono()
        state = flaky(store, 10**6)
        ing = IngestionService(store, cfg(retry_attempts=3, recovery_interval_s=5.0), monotonic=mono)
        ing.start()
        sess = Session(device(store))
        start = sess.start()
        fut = await ing.submit(start)
        with pytest.raises(IngestionLossError):
            await fut
        assert store.state is StorageState.DEGRADED
        assert store.state_code == "storage_operational_error"
        assert ing.counters.get("records_lost") == 1
        assert state["calls"] == 3
        # while degraded and before the recovery interval, batches are accounted at once (no write attempt)
        fut = await ing.submit(sess.windows(2))
        with pytest.raises(IngestionLossError):
            await fut
        assert state["calls"] == 3
        assert ing.carried_loss == 3
        # storage recovers; after the interval the next batch first records the loss, then itself
        state["left"] = 0
        mono.t += 6
        out = await (await ing.submit(sess.windows(1)))
        assert out.inserted == 1
        assert store.state is StorageState.HEALTHY
        assert ing.counters.get("recoveries") == 1
        await ing.stop()
        loss = [
            g
            for g in store.reader().device_gaps(sess.ref.device_id)
            if g["kind"] == GapKind.GATEWAY_INGESTION_LOSS.value
        ]
        assert sum(g["records_missing"] for g in loss) == 3
        # the connection events of the lost envelope were carried forward, not dropped
        assert [c["verdict"] for c in store.reader().connections(sess.ref.device_id)] == ["compatible"]

    run(go())


def test_a_data_error_is_isolated_to_its_envelope(store):
    async def go():
        real = store.write_batch
        sess = Session(device(store))
        start = sess.start()
        poison = sess.windows(1)

        def write(b):
            if any(env is poison for env in b.envelopes):
                raise IntegrityError("INSERT", {}, Exception("constraint failed"))
            return real(b)

        store.write_batch = write
        ing = IngestionService(store, cfg(flush_interval_s=0.05))
        ing.start()
        good = sess.windows(1)
        f1, f2, f3 = (ing.try_submit(start), ing.try_submit(poison), ing.try_submit(good))
        assert f1
        assert f2
        assert f3
        assert (await f1).inserted >= 1
        with pytest.raises(IngestionLossError):
            await f2
        await f3
        await ing.stop()
        assert ing.counters.get("batches_split") == 1
        assert store.state is StorageState.HEALTHY  # a data error does not degrade storage
        assert store.reader().record_counts(origins=SIM) == {"session_start": 1, "inference": 1}

    run(go())


def test_carried_metadata_that_cannot_be_written_is_discarded_and_counted(store):
    async def go():
        real = store.write_batch
        mode = {"fail": "operational"}

        def write(b):
            if mode["fail"] == "operational":
                raise op_error()
            if mode["fail"] == "data" and any(env.gaps for env in b.envelopes):
                raise IntegrityError("INSERT", {}, Exception("constraint failed"))
            return real(b)

        mono = Mono()
        store.write_batch = write
        ing = IngestionService(store, cfg(retry_attempts=1), monotonic=mono)
        ing.start()
        sess = Session(device(store))
        with pytest.raises(IngestionLossError):
            await (await ing.submit(sess.start()))
        mode["fail"] = "data"
        mono.t += 10
        out = await (await ing.submit(sess.windows(1)))
        assert out.inserted == 1
        await ing.stop()
        assert ing.counters.get("gaps_lost") == 1  # the loss gap itself could not be stored
        assert ing.counters.get("events_lost") == 2

    run(go())


def test_capacity_refusals_are_not_retried(store):
    async def go():
        def full():
            raise CapacityExceededError("database_size_limit", "full")

        store.check_capacity = full
        ing = IngestionService(store, cfg(retry_attempts=3))
        ing.start()
        sess = Session(device(store))
        with pytest.raises(IngestionLossError):
            await (await ing.submit(sess.start()))
        await ing.stop()
        assert ing.counters.get("batch_retries") == 0
        assert (store.state, store.state_code) == (StorageState.DEGRADED, "database_size_limit")

    run(go())


def test_an_unexpected_writer_failure_does_not_stop_the_writer(store):
    async def go():
        state = flaky(store, 1, lambda: ValueError("bug"))
        ing = IngestionService(store, cfg())
        ing.start()
        sess = Session(device(store))
        with pytest.raises(IngestionLossError):
            await (await ing.submit(sess.start()))
        out = await (await ing.submit(sess.windows(1)))
        assert out.inserted == 1
        assert ing.running
        await ing.stop()
        assert state["calls"] == 3  # the failed write, the carried loss gap, the next batch

    run(go())


def test_stop_commits_what_was_queued_and_refuses_afterwards(store):
    async def go():
        ing = IngestionService(store, cfg(flush_interval_s=0.5))
        ing.start()
        sess = Session(device(store))
        futs = [ing.try_submit(sess.start())] + [ing.try_submit(sess.windows(1)) for _ in range(4)]
        await ing.stop()
        assert all(f is not None and f.done() and not f.exception() for f in futs)
        assert store.reader().record_counts(origins=SIM)["inference"] == 4
        with pytest.raises(IngestionStoppedError):
            await ing.submit(sess.windows(1))
        with pytest.raises(RuntimeError):
            ing.start()

    run(go())


def test_writes_run_on_the_single_writer_thread(store):
    async def go():
        ing = IngestionService(store, cfg())
        ing.start()
        name = await ing.call_writer(lambda: threading.current_thread().name)
        assert name.startswith("auralis-writer")
        await ing.stop()

    run(go())


def test_a_stuck_writer_is_abandoned_at_stop_and_queued_envelopes_fail(store):
    async def go():
        gate = threading.Event()
        real = store.write_batch

        def stuck(b):
            gate.wait(10)
            return real(b)

        store.write_batch = stuck
        ing = IngestionService(store, cfg(batch_max_records=1))
        ing.start()
        sess = Session(device(store))
        await ing.submit(sess.start())
        await until(lambda: ing.queue_depth == 0)
        queued = await ing.submit(sess.windows(1))
        stopper = asyncio.ensure_future(ing.stop(timeout_s=0.05))
        await asyncio.sleep(0.2)
        gate.set()
        await stopper
        with pytest.raises(IngestionStoppedError):
            await queued
        assert not ing.stopped_cleanly

    run(go())


# ================================================================================================ the bus
def test_a_slow_subscriber_is_closed_without_blocking_others():
    async def go():
        bus = CommittedRecordBus(max_subscribers=2)
        slow, fast = bus.subscribe(capacity=2), bus.subscribe(capacity=10)
        with pytest.raises(RuntimeError, match="too many"):
            bus.subscribe()
        items = [object() for _ in range(3)]
        bus.publish(items)  # type: ignore[arg-type]
        assert bus.overflows == 1
        assert bus.subscribers == 1
        with pytest.raises(SubscriberOverflowError):
            await slow.get()
        with pytest.raises(SubscriberOverflowError):
            await slow.get()  # stays closed
        assert [await fast.get() for _ in range(3)] == items
        fast.unsubscribe()
        with pytest.raises(SubscriptionClosedError):
            await fast.get()
        assert bus.subscribers == 0
        with pytest.raises(ValueError, match="positive"):
            bus.subscribe(capacity=0)
        full = bus.subscribe(capacity=1)
        bus.publish([object()])  # type: ignore[list-item]
        assert full.pending() == 1
        bus.close()
        with pytest.raises(SubscriptionClosedError):
            await full.get()

    run(go())


# ============================================================================================ metrics
def test_counters_are_fixed_and_monotonic():
    c = Counters(["a", "b"])
    c.add("a")
    c.add("a", 2)
    assert c.snapshot() == {"a": 3, "b": 0}
    assert c.get("a") == 3
    with pytest.raises(KeyError):
        c.add("unknown")
    with pytest.raises(ValueError, match="only increase"):
        c.add("a", -1)


def test_latency_window_is_bounded_and_reports_percentiles():
    w = LatencyWindow(capacity=100)
    assert w.summary()["p50_ms"] is None
    for i in range(1, 201):
        w.observe(i / 1000)
    s = w.summary()
    assert s["count"] == 200
    assert s["max_ms"] == 200.0
    assert (s["p50_ms"], s["p95_ms"], s["p99_ms"]) == (150.0, 195.0, 199.0)  # only the last 100 samples
    with pytest.raises(ValueError, match="positive"):
        LatencyWindow(0)


@pytest.mark.parametrize(
    "kw",
    [{"queue_capacity": 0}, {"batch_max_records": 0}, {"retry_attempts": 0}, {"flush_interval_s": -1}],
)
def test_ingestion_config_is_validated(kw):
    with pytest.raises(ValueError, match="ingestion"):
        IngestionConfig(**kw)


def test_batches_built_by_helpers_are_unique():
    assert batch().batch_id != batch().batch_id


def test_unsubscribing_twice_and_after_overflow_is_harmless():
    async def go():
        bus = CommittedRecordBus()
        sub = bus.subscribe(capacity=1)
        bus.publish([object(), object()])  # type: ignore[list-item] - overflow: closed and removed by the bus
        sub.unsubscribe()  # no longer registered, already closed
        sub.unsubscribe()
        assert bus.subscribers == 0
        with pytest.raises(SubscriberOverflowError):
            await sub.get()

    run(go())


def test_stop_without_start_releases_the_writer(store):
    async def go():
        ing = IngestionService(store, cfg())
        await ing.stop()
        assert ing.stopped_cleanly
        with pytest.raises(IngestionStoppedError):
            await ing.submit(Session(device(store)).start())

    run(go())


def test_a_producer_that_gave_up_on_its_acknowledgement_is_not_an_error(store):
    """A cancelled acknowledgement future must not break the commit of the batch or of its neighbours."""

    async def go():
        ing = IngestionService(store, cfg(flush_interval_s=0.05))
        ing.start()
        sess = Session(device(store))
        f1 = ing.try_submit(sess.start())
        f2 = ing.try_submit(sess.windows(1))
        assert f1 is not None
        assert f2 is not None
        f1.cancel()
        assert (await f2).inserted >= 1
        await ing.stop()
        assert store.reader().record_counts(origins=SIM) == {"session_start": 1, "inference": 1}

    run(go())


def test_a_lost_envelope_whose_producer_gave_up_is_still_accounted(store):
    async def go():
        flaky(store, 10**6)
        ing = IngestionService(store, cfg(retry_attempts=1), monotonic=Mono())
        ing.start()
        fut = ing.try_submit(Session(device(store)).start())
        assert fut is not None
        fut.cancel()
        await until(lambda: ing.counters.get("records_lost") == 1)
        await ing.stop()

    run(go())


def test_carried_metadata_is_bounded(store, monkeypatch):
    """While storage is unavailable, carried gaps and connection events are bounded; what exceeds the bound is
    counted as lost, never kept without limit."""
    monkeypatch.setattr(service_module, "CARRY_LIMIT", 1)

    async def go():
        flaky(store, 10**6)
        ing = IngestionService(store, cfg(retry_attempts=1), monotonic=Mono())
        ing.start()
        sess = Session(device(store))
        start = sess.start()  # two connection events (opened, assessed)
        gap = DataGap(
            kind=GapKind.INFERENCE_SEQUENCE_GAP,
            boot_id="b0071d01",
            boot_generation=0,
            connection_id=None,
            records_missing=2,
            detected_at=datetime(2026, 12, 1, 12, 5, tzinfo=UTC),
            detail="synthetic gap",
        )
        gappy = replace(sess.windows(1), gaps=(("gap_bound_0001", gap), ("gap_bound_0002", gap)))
        assert len(start.events) == 2
        for env in (start, gappy):
            with pytest.raises(IngestionLossError):
                await (await ing.submit(env))
        await ing.stop()
        assert ing.counters.get("events_lost") == 1
        assert ing.counters.get("gaps_lost") == 1

    run(go())


@pytest.mark.parametrize(
    ("setting", "reached", "code"),
    [("max_database_bytes", None, "database_size_limit"), ("min_free_bytes", 1 << 62, "disk_space_low")],
)
def test_a_real_capacity_limit_degrades_storage_accounts_the_loss_and_recovers(store, setting, reached, code):
    """The store's own capacity check (no stub): reaching the limit degrades storage and refuses writes without
    retrying; the refused records are counted and recorded as a loss gap once capacity is available again."""

    async def go():
        mono = Mono()
        ing = IngestionService(store, cfg(recovery_interval_s=5.0), monotonic=mono)
        ing.start()
        sess = Session(device(store))
        await (await ing.submit(sess.start()))
        normal = store.config
        store.config = replace(normal, **{setting: store.database_bytes() if reached is None else reached})
        with pytest.raises(IngestionLossError):
            await (await ing.submit(sess.windows(3)))
        assert (store.state, store.state_code) == (StorageState.DEGRADED, code)
        assert ing.counters.get("records_lost") == 3
        assert ing.counters.get("batch_retries") == 0
        # Capacity becomes available again (retention applied, disk freed or the limit raised by the operator).
        store.config = normal
        mono.t += 6
        out = await (await ing.submit(sess.windows(2)))
        assert out.inserted == 2
        assert store.state is StorageState.HEALTHY
        await ing.stop()
        rd = store.reader()
        loss = [g for g in rd.device_gaps(sess.ref.device_id) if g["kind"] == GapKind.GATEWAY_INGESTION_LOSS.value]
        assert [g["records_missing"] for g in loss] == [3]
        assert rd.record_counts(origins=SIM) == {"session_start": 1, "inference": 2}

    run(go())


def test_a_disk_that_fills_during_a_write_rolls_the_batch_back_and_is_accounted(store):
    """A real "database or disk is full" from SQLite in the middle of a batch, injected deterministically with
    ``PRAGMA max_page_count`` on the writer's connection (no disk is filled): nothing of the batch is stored, the
    records are accounted as lost, and the loss is recorded once space is available again."""

    def cap(pages: int | None) -> None:
        assert store._writer is not None
        with store._writer.connect() as c:
            if pages is None:
                pages = int(c.exec_driver_sql("PRAGMA page_count").scalar_one())
            c.exec_driver_sql(f"PRAGMA max_page_count = {pages}")

    async def go():
        mono = Mono()
        ing = IngestionService(store, cfg(retry_attempts=2, recovery_interval_s=5.0), monotonic=mono)
        ing.start()
        sess = Session(device(store))
        await (await ing.submit(sess.start()))
        before = store.reader().record_counts(origins=SIM)
        cap(None)  # the file may not grow by a single page: the disk is "full"
        with pytest.raises(IngestionLossError) as e:
            await (await ing.submit(sess.windows(60)))
        # The driver's message holds the SQL statement: only the stable code reaches the producer (and the log).
        assert str(e.value) == "records not stored (storage_operational_error); the loss is recorded as a gap"
        assert e.value.__cause__ is None
        assert e.value.__context__ is None
        assert (store.state, store.state_code) == (StorageState.DEGRADED, "storage_operational_error")
        assert ing.counters.get("records_lost") == 60
        assert store.reader().record_counts(origins=SIM) == before  # rolled back as a whole: nothing partial
        cap(1_073_741_823)  # space is available again
        mono.t += 6
        out = await (await ing.submit(sess.windows(2)))
        assert out.inserted == 2
        assert store.state is StorageState.HEALTHY
        await ing.stop()
        rd = store.reader()
        loss = [g for g in rd.device_gaps(sess.ref.device_id) if g["kind"] == GapKind.GATEWAY_INGESTION_LOSS.value]
        assert [g["records_missing"] for g in loss] == [60]
        assert rd.integrity_summary() == dict.fromkeys(rd.integrity_summary(), 0)

    run(go())


def test_recovery_is_attempted_on_schedule_under_continuous_traffic(store):
    """Batches accounted without a write attempt while storage is degraded must not postpone the recovery attempt:
    at the design load a batch arrives more often than the recovery interval, and storage would never recover."""

    async def go():
        mono = Mono()
        state = flaky(store, 10**6)
        ing = IngestionService(store, cfg(retry_attempts=1, recovery_interval_s=5.0), monotonic=mono)
        ing.start()
        sess = Session(device(store))
        with pytest.raises(IngestionLossError):
            await (await ing.submit(sess.start()))  # the failed write schedules the next attempt in 5 s
        assert store.state is StorageState.DEGRADED
        state["left"] = 0  # the fault clears at once; traffic continues, one batch per second
        outcomes = []
        for _ in range(8):
            mono.t += 1.0
            try:
                outcomes.append((await (await ing.submit(sess.windows(1)))).inserted)
            except IngestionLossError:
                outcomes.append(None)
        # Seconds 1..4: accounted without an attempt; second 5: the scheduled attempt succeeds, and storage stays up.
        assert outcomes == [None, None, None, None, 1, 1, 1, 1]
        assert store.state is StorageState.HEALTHY
        await ing.stop()
        loss = [
            g
            for g in store.reader().device_gaps(sess.ref.device_id)
            if g["kind"] == GapKind.GATEWAY_INGESTION_LOSS.value
        ]
        assert sum(g["records_missing"] for g in loss) == ing.counters.get("records_lost") == 5

    run(go())
