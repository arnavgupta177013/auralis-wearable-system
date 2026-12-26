"""Telemetry ingestion: the path from admitted gate output to durable storage and committed-record publication.

    gateway (per device) --submit--> bounded queue --> batcher --> single writer thread --> TelemetryStore.write_batch
                                                                                  |
                                     acknowledgement futures <-- commit ----------+--> CommittedRecordBus

* **Bounded memory.** The queue holds at most ``queue_capacity`` envelopes. ``submit`` waits for space
  (backpressure to the producer); ``try_submit`` does not wait and reports saturation instead.
* **Batching.** A batch closes at ``batch_max_records`` items or ``flush_interval_s`` after its first item.
* **One writer.** Every write (batches and device registration) runs on one dedicated thread, so SQLite sees a
  single writer and the event loop never blocks on the database.
* **Durability before acknowledgement.** An envelope's future resolves only after the transaction holding it has
  committed; consumers receive records only after that commit.
* **Idempotent retries.** A failed batch is retried with the same ``batch_id`` (bounded attempts, backoff). If the
  commit happened but its result was lost, the retry finds the batch marker and changes nothing.
* **Accounted loss.** When storage cannot take a batch, its records are dropped and counted, and a
  ``gateway_ingestion_loss`` gap per (device, boot, connection) is written as soon as storage accepts writes again.
  Connection events, gaps, boot evidence and identity of a failed batch are carried forward rather than dropped.
  A batch that fails for a reason a retry cannot fix (a data error) is split so one bad envelope does not cost
  the others.
* **Bounded carry.** What is carried is bounded per (device, origin), however long storage refuses writes: at most
  ``LOSS_KEY_LIMIT`` exact loss counts per (boot, generation, connection), then per (boot, generation) with the
  connection not distinguished (one boot is one recording session), then one count for the device and origin with
  the boot not retained. Counts stay exact; only their attribution becomes coarser, and each such gap says so.
  Gaps and connection events beyond ``CARRY_LIMIT`` are dropped, counted, and recorded as one gap with an unknown
  count. Evidence is never merged across devices, origins, boots or sessions.
* **Frozen recovery batch.** Carried evidence is written in a batch of its own before newer data. The batch is
  built once, at its first attempt, and re-sent unchanged with the same batch id until it commits, so repeated
  recovery attempts neither grow memory nor can store a loss twice (a commit whose result was lost is found by
  its batch marker). Loss accounted meanwhile is carried for the next recovery batch.
* **Consent.** An envelope is stored only while the consent to local storage it was recorded under is in force
  (``DeviceRef.storage_grant``). One that is not permitted any more is refused before it reaches the writer, and the
  transaction of each batch decides again (``TelemetryStore.write_batch``), so the place of a withdrawal in the writer's
  queue is the boundary: what was written before it stays, nothing is written after it. A refusal is not a storage
  failure and not a loss: it is counted, the envelope's future fails, and nothing of it is retried or carried. What was
  carried for a consent that has ended is dropped and counted too, also when the user has consented again since.
* **Bounded shutdown.** ``stop(timeout_s=...)`` returns within its deadline, whatever the queue, the producers or
  the writer are doing (see ``stop``).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import logging
import queue
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final, TypeVar, cast

from sqlalchemy.exc import DBAPIError, OperationalError

from ..ble.gate import BootSnapshot
from ..domain.application import ConsentPurpose
from ..domain.common import DataOrigin
from ..domain.identity import DeviceInfo
from ..domain.sessions import DataGap, GapKind
from ..observability import OperationalEvent, log_event
from ..persistence.batches import BatchOutcome, ConnectionEvent, DeviceRef, IngestEnvelope, WriteBatch
from ..persistence.store import CapacityExceededError, StorageConsentError, StorageError, TelemetryStore, new_id
from .bus import CommittedRecordBus
from .metrics import Counters, LatencyWindow

T = TypeVar("T")
_log = logging.getLogger("auralis_backend.ingestion")

COUNTER_NAMES: Final = (
    "envelopes_received",
    "records_received",
    "records_committed",
    "records_duplicate",
    "records_conflict",
    "records_origin_violation",
    "records_lost",
    "gaps_committed",
    "gaps_lost",
    "events_lost",
    "batches_committed",
    "batches_already_committed",
    "batch_retries",
    "batch_failures",
    "batches_split",
    "queue_saturation",
    "storage_errors",
    "recovery_attempts",
    "recoveries",
    "loss_attribution_reduced",
    "records_refused",
    "evidence_refused",
)

#: Carried-forward items (gaps and connection events) kept per device and origin while storage refuses writes.
CARRY_LIMIT: Final = 1024
#: Distinct loss counts kept per (device, origin) at each level of attribution (see the module docstring).
LOSS_KEY_LIMIT: Final = 256
#: Polling step while waiting for the writer thread to end at shutdown.
_JOIN_STEP_S: Final = 0.01


class IngestionStoppedError(RuntimeError):
    """The ingestion service is stopped or stopping."""


class IngestionLossError(RuntimeError):
    """The envelope's records could not be stored; the loss is counted and recorded as a gap."""


class RecordingRefusedError(RuntimeError):
    """The envelope was recorded without the consent to local storage that is in force; nothing of it is stored."""


@dataclass(frozen=True)
class IngestionConfig:
    queue_capacity: int = 1024
    batch_max_records: int = 64
    flush_interval_s: float = 0.25
    retry_attempts: int = 3
    retry_backoff_s: float = 0.05
    #: While storage is degraded, a write is attempted at most this often; in between, batches are accounted as
    #: lost immediately so the producers keep flowing and memory stays bounded.
    recovery_interval_s: float = 5.0

    def __post_init__(self) -> None:
        if self.queue_capacity < 1 or self.batch_max_records < 1 or self.retry_attempts < 1:
            raise ValueError("ingestion limits must be positive")
        if self.flush_interval_s < 0 or self.retry_backoff_s < 0 or self.recovery_interval_s < 0:
            raise ValueError("ingestion intervals must not be negative")


@dataclass
class _Item:
    env: IngestEnvelope
    future: asyncio.Future[BatchOutcome]
    enqueued: float
    #: A write holding this envelope was handed to the writer thread and its result has not been received: if the
    #: batch is interrupted now, the records may or may not be stored. False before the first write and after each
    #: failed one (a write that returned an error committed nothing): an interruption leaves them not stored.
    writing: bool = False


@dataclass
class _Carry:
    """What failed batches leave for one (device, origin): loss counts plus the metadata to re-apply. Bounded:
    ``lost`` and ``boot_lost`` hold at most ``LOSS_KEY_LIMIT`` keys, ``gaps`` and ``events`` at most
    ``CARRY_LIMIT`` items; what does not fit is counted, never silently dropped."""

    device: DeviceRef
    gap_origin: DataOrigin
    #: Exact attribution: (boot id, boot generation, connection id) -> records lost.
    lost: dict[tuple[str, int, str], int] = field(default_factory=dict)
    #: The connection not distinguished (``lost`` was full): (boot id, boot generation) -> records lost.
    boot_lost: dict[tuple[str, int], int] = field(default_factory=dict)
    #: Neither boot nor connection retained (both maps were full): records lost for this device and origin.
    device_lost: int = 0
    gaps: list[tuple[str, DataGap]] = field(default_factory=list)
    events: list[ConnectionEvent] = field(default_factory=list)
    gaps_dropped: int = 0
    events_dropped: int = 0
    boot: BootSnapshot | None = None
    identity: DeviceInfo | None = None

    @property
    def records(self) -> int:
        return sum(self.lost.values()) + sum(self.boot_lost.values()) + self.device_lost


class _Writer:
    """The single writer thread.

    A daemon thread with a queue of jobs. Python cannot interrupt a running thread: a write that is stuck (a hung
    disk, a lock held elsewhere) cannot be cancelled, only abandoned. Being a daemon thread, an abandoned write does
    not keep the process alive at exit (a ``ThreadPoolExecutor`` worker would: the interpreter joins its workers at
    exit). The process then ends as if killed: the uncommitted transaction is discarded by SQLite and the next
    start detects the unclean shutdown. While the thread is alive the store must not be closed, because its
    connection may still be in use (``IngestionService.writer_active``)."""

    def __init__(self, name: str) -> None:
        self._name = name
        self._jobs: queue.SimpleQueue[
            tuple[Callable[..., Any], tuple[Any, ...], concurrent.futures.Future[Any]] | None
        ] = queue.SimpleQueue()
        self._thread: threading.Thread | None = None
        self._closed = False

    def submit(self, fn: Callable[..., T], *args: Any) -> concurrent.futures.Future[T]:
        if self._closed:
            raise IngestionStoppedError("the writer thread is stopped")
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name=self._name, daemon=True)
            self._thread.start()
        fut: concurrent.futures.Future[T] = concurrent.futures.Future()
        self._jobs.put((fn, args, fut))
        return fut

    def _loop(self) -> None:
        while (job := self._jobs.get()) is not None:
            fn, args, fut = job
            if not fut.set_running_or_notify_cancel():
                continue  # cancelled before it started: never run
            try:
                fut.set_result(fn(*args))
            except BaseException as e:  # noqa: BLE001 - handed to the waiting coroutine
                fut.set_exception(e)

    def close(self) -> None:
        """No more jobs; the thread ends after the jobs already queued."""
        self._closed = True
        self._jobs.put(None)

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()


_STOP: Final = object()


class IngestionService:
    def __init__(
        self,
        store: TelemetryStore,
        config: IngestionConfig | None = None,
        *,
        bus: CommittedRecordBus | None = None,
        utc_now: Callable[[], datetime] = lambda: datetime.now(UTC),
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.store = store
        self.config = config or IngestionConfig()
        self.bus = bus or CommittedRecordBus()
        self.counters = Counters(COUNTER_NAMES)
        self.commit_latency = LatencyWindow()
        self.write_duration = LatencyWindow()
        self._utc_now = utc_now
        self._mono = monotonic
        self._queue: asyncio.Queue[_Item | object] = asyncio.Queue(maxsize=self.config.queue_capacity)
        self._wakeup = asyncio.Event()
        self._writer = _Writer("auralis-writer")
        self._task: asyncio.Task[None] | None = None
        self._stop_task: asyncio.Task[None] | None = None
        self.stopped_cleanly = True
        self._accepting = False
        self._stopping = False
        #: The consumer has ended: anything queued from now on is failed, never left waiting.
        self._closed = False
        self._carry: dict[tuple[DeviceRef, DataOrigin], _Carry] = {}
        self._frozen: WriteBatch | None = None
        self._frozen_loss = 0
        self._next_attempt = 0.0
        self._failing = False
        self._writing = False
        #: The consent whose refusal was logged last: one line for each withdrawal, not for each batch.
        self._refusal_logged: int | None = 0

    # ---------------------------------------------------------------------------------- lifecycle
    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def queue_depth(self) -> int:
        return self._queue.qsize()

    @property
    def idle(self) -> bool:
        """Nothing queued and no batch being written: everything submitted so far has been committed or accounted
        for. (A batch leaves the queue before its transaction runs, so an empty queue alone does not say this.)"""
        return not self._writing and self._queue.empty()

    @property
    def carried_loss(self) -> int:
        """Records lost whose loss evidence is not yet committed: carried counts plus those in the frozen recovery
        batch (each record counted once)."""
        return sum(c.records for c in self._carry.values()) + self._frozen_loss

    @property
    def writer_active(self) -> bool:
        """The writer thread is still running (after ``stop``: a write it could not finish in time). The store
        must not be closed while this is true."""
        return self._writer.alive

    def start(self) -> None:
        if self._task is not None:
            raise RuntimeError("ingestion already started")
        self._accepting = True
        self._task = asyncio.get_running_loop().create_task(self._run(), name="auralis-ingestion")
        self._task.add_done_callback(self._consumer_ended)

    def _consumer_ended(self, task: asyncio.Task[None]) -> None:
        """Whatever ended the consumer (the stop marker, cancellation or a defect), nothing queued after this point
        can be committed: producers are refused and anything queued is failed. Only the stop marker (or the stop
        flag on a drained queue) ends it cleanly: a cancellation, by ``stop`` past its deadline or by anyone else,
        interrupted it, so the stop is not clean."""
        self._accepting = False
        self._closed = True
        if task.cancelled():
            self.stopped_cleanly = False
            if not self._stopping:  # stop() cancels only past its deadline, and says so itself
                log_event(_log, OperationalEvent.TASK_FAILED, level=logging.ERROR, task="ingestion", cause="cancelled")
        elif task.exception() is not None:
            self.stopped_cleanly = False
            log_event(_log, OperationalEvent.TASK_FAILED, level=logging.ERROR, task="ingestion")
        self._fail_queued(IngestionStoppedError("ingestion stopped"))

    async def stop(self, *, timeout_s: float = 10.0) -> None:
        """Stop accepting, commit what is queued, write carried loss evidence, then end the writer thread, all
        within ``timeout_s`` (every step uses what is left of the same deadline).

        * The consumer is signalled without waiting for queue space (a full queue needs no marker: the consumer
          sees the stop flag once it has drained it).
        * Past the deadline the consumer is cancelled. The envelopes of the batch it was writing fail with
          ``IngestionStoppedError`` saying the outcome is unknown (the write may still commit; a re-delivery is
          idempotent). Queued envelopes, and those of producers still waiting for space, fail with
          ``IngestionStoppedError``. No future is left pending and none reports a commit that was not confirmed.
        * Carried loss evidence is written if storage accepts it in time. It is not written when the consumer missed
          the deadline (the writer is still busy with its write) or ended with a defect (its carried state is not
          trusted, and a count derived from it could be wrong). Unwritten evidence has its size logged and the stop
          is not clean (the store then records each connection still open as interrupted, count unknown).
        * A write that is still running cannot be cancelled (see ``_Writer``): ``stopped_cleanly`` is False and
          ``writer_active`` stays True until it ends; the caller must not close the store meanwhile.

        Repeated or concurrent calls wait for the first one, each at most its own ``timeout_s``."""
        if self._stop_task is None:
            # Every step of _stop is bounded by the same deadline, so the first caller waits for it to finish.
            self._stop_task = asyncio.get_running_loop().create_task(self._stop(timeout_s), name="ingestion-stop")
            await asyncio.shield(self._stop_task)
        else:
            await asyncio.wait({self._stop_task}, timeout=timeout_s)

    async def _stop(self, timeout_s: float) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s

        def remaining() -> float:
            return max(0.0, deadline - loop.time())

        self._accepting = False
        self._stopping = True
        task = self._task
        if task is not None and not task.done():
            with contextlib.suppress(asyncio.QueueFull):
                self._queue.put_nowait(_STOP)  # wakes a consumer waiting on an empty queue
            self._wakeup.set()
            await asyncio.wait({task}, timeout=remaining())
            if not task.done():
                self.stopped_cleanly = False
                log_event(_log, OperationalEvent.TASK_CANCELLED_AT_SHUTDOWN, level=logging.WARNING, task="ingestion")
                task.cancel()  # the consumer awaits only futures and events: it ends at once
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        self._closed = True
        self._fail_queued(IngestionStoppedError("ingestion stopped"))
        await self._write_carry_at_stop(remaining)
        self.bus.close()
        self._writer.close()
        while self._writer.alive and remaining() > 0:
            await asyncio.sleep(min(_JOIN_STEP_S, remaining()))
        if self._writer.alive:
            self.stopped_cleanly = False
            log_event(_log, OperationalEvent.TASK_CANCELLED_AT_SHUTDOWN, level=logging.WARNING, task="writer")

    async def _write_carry_at_stop(self, remaining: Callable[[], float]) -> None:
        if self._frozen is None and not self._carry:
            return
        if self.stopped_cleanly:  # otherwise the writer is busy with a write that did not finish in time
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._flush_carry(), remaining())
        if self._frozen is None and not self._carry:
            return
        self.stopped_cleanly = False
        log_event(
            _log,
            OperationalEvent.PERSIST_CARRY_DISCARDED,
            level=logging.ERROR,
            code="stopped_before_storage_accepted_writes",
            records=self.carried_loss,
        )

    def _fail_queued(self, exc: Exception) -> None:
        while not self._queue.empty():
            item = self._queue.get_nowait()
            if isinstance(item, _Item) and not item.future.done():
                item.future.set_exception(exc)
                item.future.exception()  # retrieved here: a producer that does not await it is not an error

    # ------------------------------------------------------------------------------------ writing
    async def call_writer(self, fn: Callable[..., T], *args: Any) -> T:
        """Run a store write (device registration, backup, retention) on the single writer thread."""
        return await asyncio.wrap_future(self._writer.submit(fn, *args))

    def _accept(self, env: IngestEnvelope) -> _Item:
        if not self._accepting:
            raise IngestionStoppedError("ingestion is not accepting envelopes")
        fut: asyncio.Future[BatchOutcome] = asyncio.get_running_loop().create_future()
        return _Item(env, fut, self._mono())

    def _received(self, env: IngestEnvelope) -> None:
        self.counters.add("envelopes_received")
        self.counters.add("records_received", len(env.records))
        self._wakeup.set()

    async def submit(self, env: IngestEnvelope) -> asyncio.Future[BatchOutcome]:
        """Queue an envelope, waiting for space (backpressure). The returned future resolves after the commit."""
        item = self._accept(env)
        if self._queue.full():
            self.counters.add("queue_saturation")
            log_event(_log, OperationalEvent.QUEUE_SATURATED, level=logging.WARNING, queue="ingestion")
        try:
            await self._queue.put(item)
        except asyncio.CancelledError:
            item.future.cancel()  # never queued: nothing to commit or account
            raise
        self._received(env)
        if self._closed:  # the consumer ended while this producer waited for space
            self._fail_queued(IngestionStoppedError("ingestion stopped"))
        return item.future

    def try_submit(self, env: IngestEnvelope) -> asyncio.Future[BatchOutcome] | None:
        """Queue an envelope without waiting; None (and a saturation count) when the queue is full."""
        item = self._accept(env)
        try:
            self._queue.put_nowait(item)
        except asyncio.QueueFull:
            self.counters.add("queue_saturation")
            return None
        self._received(env)
        return item.future

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        stopping = False
        while not stopping:
            if self._stopping and self._queue.empty():
                break  # stop() could not queue its marker (the queue was full) and everything queued is done
            first = await self._queue.get()
            if first is _STOP:
                break
            first = cast("_Item", first)  # the queue holds items and the stop marker only
            self._writing = True  # set before the next await: no observer sees an empty queue and no batch
            batch = [first]
            # From here every dequeued envelope is in ``batch``: whatever interrupts collecting or committing it
            # (cancellation, a defect) completes each future still pending, and the batch is no longer in progress.
            try:
                stopping = await self._collect(batch, loop)
                await self._commit(batch)
            except BaseException as e:
                _unconfirmed(batch, e)
                raise
            finally:
                self._writing = False

    async def _collect(self, batch: list[_Item], loop: asyncio.AbstractEventLoop) -> bool:
        """Add queued envelopes to ``batch`` until it is full, the flush interval has passed, or a stop is
        requested; True when the stop marker was taken. Once stopping, nothing more is awaited: what is queued is
        taken and the batch is committed at once (with a full queue no marker could be queued, and waiting for the
        flush interval would spend the stop deadline)."""
        size = sum(i.env.size for i in batch)
        deadline = loop.time() + self.config.flush_interval_s
        while size < self.config.batch_max_records:
            try:
                nxt = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                remaining = deadline - loop.time()
                if remaining <= 0 or self._stopping:
                    break
                self._wakeup.clear()
                if not self._queue.empty():
                    continue
                try:
                    await asyncio.wait_for(self._wakeup.wait(), remaining)
                except TimeoutError:
                    break
                continue
            if nxt is _STOP:
                return True
            nxt = cast("_Item", nxt)
            batch.append(nxt)
            size += nxt.env.size
        return False

    def _permitted(self, device: DeviceRef) -> bool:
        return self.store.consent.permits(ConsentPurpose.LOCAL_STORAGE, device.storage_grant)

    async def _commit(self, items: list[_Item]) -> None:
        permitted: list[_Item] = []
        refused: list[_Item] = []
        for item in items:
            (permitted if self._permitted(item.env.device) else refused).append(item)
        if refused:
            self._refuse(refused)
        if not permitted:
            return
        items = permitted
        if self._failing and self._mono() < self._next_attempt:
            # No write was attempted: the recovery attempt stays where the last failed write scheduled it (traffic
            # arriving more often than the recovery interval must not postpone it indefinitely).
            self._account_loss(items, "storage_degraded", attempted=False)
            return
        if self._carry or self._frozen is not None:
            error = await self._flush_carry()
            if error is not None:
                self._account_loss(items, _code(error))
                return
        batch = WriteBatch(new_id("bat"), tuple(i.env for i in items))
        outcome, error = await self._write_with_retry(batch, retries=not self._failing, items=items)
        if outcome is not None:
            self._committed(items, outcome)
            return
        if isinstance(error, StorageConsentError):
            self._refuse(items)
            return
        if not _retryable(error) and len(items) > 1:
            self.counters.add("batches_split")
            for item in items:
                await self._commit([item])
            return
        self._account_loss(items, _code(error), degrade=_storage_condition(error))

    async def _flush_carry(self) -> BaseException | None:
        """Write what earlier failed batches left (loss gaps, gaps, connection events, boot evidence) before newer
        data: first the frozen recovery batch, unchanged, then (frozen in its turn) whatever was carried since.
        Returns the error that keeps storage unavailable, or None."""
        while self._frozen is not None or self._carry:
            if self._frozen is None:
                self._drop_refused_carry()
                if not self._carry:
                    return None
                self._freeze()
            frozen = cast("WriteBatch", self._frozen)
            outcome, error = await self._write_with_retry(frozen, retries=not self._failing)
            if outcome is not None:
                self._frozen, self._frozen_loss = None, 0
                self._committed([], outcome)
                continue
            if isinstance(error, StorageConsentError):
                self.counters.add("evidence_refused", len(frozen.envelopes))
                self._frozen, self._frozen_loss = None, 0
                continue
            if _retryable(error) or isinstance(error, CapacityExceededError):
                return error
            # A data error inside carried metadata would otherwise block every later batch: discard it, counted.
            self.counters.add("gaps_lost", sum(len(e.gaps) for e in frozen.envelopes))
            self.counters.add("events_lost", sum(len(e.events) for e in frozen.envelopes))
            self._frozen, self._frozen_loss = None, 0
            log_event(_log, OperationalEvent.PERSIST_CARRY_DISCARDED, level=logging.ERROR, code=_code(error))
        return None

    async def _write_with_retry(
        self, batch: WriteBatch, *, retries: bool, items: Sequence[_Item] = ()
    ) -> tuple[BatchOutcome | None, BaseException | None]:
        """Write ``batch``, retrying transient failures. ``items`` (the envelopes ``batch`` holds) are marked
        ``writing`` exactly while an attempt is with the writer thread."""
        attempts = self.config.retry_attempts if retries else 1
        error: BaseException | None = None
        if self._failing:
            self.counters.add("recovery_attempts")
        for attempt in range(attempts):
            if attempt:
                self.counters.add("batch_retries")
                await asyncio.sleep(self.config.retry_backoff_s * (2 ** (attempt - 1)))
            started = self._mono()
            job = self._writer.submit(self._write, batch, attempt + 1 == attempts)
            for item in items:
                item.writing = True
            outcome = await asyncio.wrap_future(job)  # interrupted here: the outcome stays unknown (``writing``)
            for item in items:
                item.writing = False
            if isinstance(outcome, StorageConsentError):
                return None, outcome  # the store works; the batch is not permitted, and never will be
            if isinstance(outcome, Exception):
                error = outcome
                self.counters.add("storage_errors")
                if not _retryable(outcome):
                    break
                continue
            self.write_duration.observe(self._mono() - started)
            if self._failing:
                self._failing = False
                self.counters.add("recoveries")
                self.store.mark_healthy()
                log_event(_log, OperationalEvent.PERSIST_RECOVERED, level=logging.INFO)
            return outcome, None
        return None, error

    def _write(self, batch: WriteBatch, last: bool) -> BatchOutcome | Exception:
        """Writer thread: refuse a batch that would cross the capacity limits, otherwise commit it. A failure is
        returned, not raised: the event loop classifies it, and the writer survives any failure.

        Before a failure that is not tried again (``last``), the store is asked whether it holds the batch: an attempt
        may have committed although its result was lost, and what is stored must not be reported as lost."""
        try:
            self.store.check_capacity()
            return self.store.write_batch(batch)
        except Exception as e:  # noqa: BLE001 - classified by the caller (retryable, capacity, data or defect)
            if last or not _retryable(e):
                return self._stored_before(batch) or e
            return e

    def _stored_before(self, batch: WriteBatch) -> BatchOutcome | None:
        try:
            return self.store.committed_batch(batch.batch_id)
        except Exception:  # noqa: BLE001 - it cannot be established: the loss is reported rather than overlooked
            return None

    def _committed(self, items: list[_Item], outcome: BatchOutcome) -> None:
        c = self.counters
        c.add("batches_already_committed" if outcome.already_committed else "batches_committed")
        c.add("records_committed", outcome.inserted)
        c.add("records_duplicate", outcome.duplicates)
        c.add("records_conflict", outcome.conflicts)
        c.add("records_origin_violation", outcome.origin_violations)
        c.add("gaps_committed", outcome.gaps_inserted)
        now = self._mono()
        for item in items:
            self.commit_latency.observe(now - item.enqueued)
            if not item.future.done():
                item.future.set_result(outcome)
        # Published only now: the transaction holding these records has committed.
        self.bus.publish(outcome.committed)

    # --------------------------------------------------------------------------------- consent
    def _refuse(self, items: list[_Item]) -> None:
        """Nothing of ``items`` is stored, retried or carried: the user has not consented to storing it."""
        self.counters.add("records_refused", sum(len(i.env.records) for i in items))
        if self._refusal_logged != (grant := items[-1].env.device.storage_grant):
            self._refusal_logged = grant
            log_event(_log, OperationalEvent.RECORDING_REFUSED, logging.WARNING, cause="storage_consent_required")
        exc = RecordingRefusedError("no consent to local storage is in force for these records; they are not stored")
        for item in items:
            if not item.future.done():
                item.future.set_exception(exc)
                item.future.exception()  # retrieved here: a producer that does not await it is not an error

    def _drop_refused_carry(self) -> None:
        for key in [k for k in self._carry if not self._permitted(k[0])]:
            self.counters.add("evidence_refused")
            del self._carry[key]

    # ------------------------------------------------------------------------------------ loss
    def _account_loss(self, items: list[_Item], code: str, *, degrade: bool = True, attempted: bool = True) -> None:
        """Count and carry the loss. ``degrade`` is False for an error confined to the data of these items (the
        store itself still accepts writes). ``attempted`` is False when the items were accounted without a write
        attempt (storage degraded, recovery attempt not yet due): only a failed attempt schedules the next one."""
        self.counters.add("batch_failures")
        if degrade:
            if not self._failing:
                self._failing = True
                self.store.mark_degraded(code)
                log_event(_log, OperationalEvent.PERSIST_FAILED, level=logging.ERROR, code=code)
            if attempted:
                self._next_attempt = self._mono() + self.config.recovery_interval_s
        else:
            log_event(_log, OperationalEvent.PERSIST_FAILED, level=logging.ERROR, code=code, scope="batch")
        exc = IngestionLossError(f"records not stored ({code}); the loss is recorded as a gap")
        for item in items:
            self._carry_envelope(item.env)
            if not item.future.done():
                item.future.set_exception(exc)
                item.future.exception()  # retrieved here: a producer that does not await it is not an error

    def _carry_envelope(self, env: IngestEnvelope) -> None:
        key = (env.device, env.gap_origin)
        carry = self._carry.get(key)
        if carry is None:
            carry = self._carry[key] = _Carry(env.device, env.gap_origin)
        for rec in env.records:
            p = rec.provenance
            exact = (p.boot_id, p.boot_generation, p.connection_id)
            boot = (p.boot_id, p.boot_generation)
            if exact in carry.lost or len(carry.lost) < LOSS_KEY_LIMIT:
                carry.lost[exact] = carry.lost.get(exact, 0) + 1
            elif boot in carry.boot_lost or len(carry.boot_lost) < LOSS_KEY_LIMIT:
                carry.boot_lost[boot] = carry.boot_lost.get(boot, 0) + 1
                self.counters.add("loss_attribution_reduced")
            else:
                carry.device_lost += 1
                self.counters.add("loss_attribution_reduced")
        self.counters.add("records_lost", len(env.records))
        for g in env.gaps:
            if len(carry.gaps) < CARRY_LIMIT:
                carry.gaps.append(g)
            else:
                carry.gaps_dropped += 1
                self.counters.add("gaps_lost")
        for e in env.events:
            if len(carry.events) < CARRY_LIMIT:
                carry.events.append(e)
            else:
                carry.events_dropped += 1
                self.counters.add("events_lost")
        carry.boot = env.boot or carry.boot
        carry.identity = env.identity or carry.identity

    def _freeze(self) -> None:
        """Turn everything carried into the recovery batch (ids fixed now, so re-sending it can never store a gap
        twice) and start an empty carry."""
        now = self._utc_now()
        envelopes = []
        loss = 0
        for carry in self._carry.values():
            gaps = list(carry.gaps)
            for (boot_id, generation, connection_id), n in carry.lost.items():
                gaps.append(
                    _loss_gap(
                        now, n, boot_id=boot_id, generation=generation, connection_id=connection_id, detail=_EXACT
                    )
                )
            for (boot_id, generation), n in carry.boot_lost.items():
                gaps.append(
                    _loss_gap(
                        now,
                        n,
                        boot_id=boot_id,
                        generation=generation,
                        connection_id=None,
                        detail=_CONNECTION_NOT_RETAINED,
                    )
                )
            if carry.device_lost:
                gaps.append(
                    _loss_gap(
                        now,
                        carry.device_lost,
                        boot_id=None,
                        generation=None,
                        connection_id=None,
                        detail=_BOOT_NOT_RETAINED,
                    )
                )
            if carry.gaps_dropped or carry.events_dropped:
                detail = (
                    f"evidence not retained while storage refused writes: {carry.gaps_dropped} gap reports and "
                    f"{carry.events_dropped} connection events beyond the carry limit"
                )
                gaps.append(_loss_gap(now, None, boot_id=None, generation=None, connection_id=None, detail=detail))
            loss += carry.records
            envelopes.append(
                IngestEnvelope(
                    carry.device,
                    carry.gap_origin,
                    gaps=tuple(gaps),
                    events=tuple(carry.events),
                    boot=carry.boot,
                    identity=carry.identity,
                )
            )
        self._carry = {}
        self._frozen, self._frozen_loss = WriteBatch(new_id("bat"), tuple(envelopes)), loss

    # --------------------------------------------------------------------------------- reporting
    def snapshot(self) -> dict[str, Any]:
        return {
            "counters": self.counters.snapshot(),
            "queue_depth": self.queue_depth,
            "queue_capacity": self.config.queue_capacity,
            "carried_loss_records": self.carried_loss,
            "commit_latency": self.commit_latency.summary(),
            "write_duration": self.write_duration.summary(),
            "subscribers": self.bus.subscribers,
            "published": self.bus.published,
            "subscriber_overflows": self.bus.overflows,
        }


_EXACT: Final = "admitted records the gateway could not store (storage unavailable or full)"
_CONNECTION_NOT_RETAINED: Final = (
    "admitted records the gateway could not store; the connections of this boot are not distinguished "
    "(carry limit reached while storage refused writes)"
)
_BOOT_NOT_RETAINED: Final = (
    "admitted records the gateway could not store; their boot and connection were not retained "
    "(carry limit reached while storage refused writes)"
)


def _loss_gap(
    now: datetime,
    records: int | None,
    *,
    boot_id: str | None,
    generation: int | None,
    connection_id: str | None,
    detail: str,
) -> tuple[str, DataGap]:
    return (
        new_id("gap"),
        DataGap(
            kind=GapKind.GATEWAY_INGESTION_LOSS,
            boot_id=boot_id,
            boot_generation=generation,
            connection_id=connection_id,
            records_missing=records,
            detected_at=now,
            detail=detail,
        ),
    )


def _unconfirmed(items: list[_Item], cause: BaseException) -> None:
    """Fail the envelopes still pending in a batch that was interrupted (stop, cancellation, defect) while it was
    being collected or committed. Neither success nor a recorded loss is reported for them:

    * an envelope whose write was with the writer thread may or may not have committed (a re-delivery is
      idempotent);
    * any other (still being collected, waiting for carried evidence or a retry, or not yet reached after a split)
      was never written and is not stored, exactly like an envelope still queued at the stop.

    A future already completed (committed, recorded as lost, cancelled by its producer) is left as it is."""
    reason = "stopped" if isinstance(cause, asyncio.CancelledError) else "failed"
    uncertain = IngestionStoppedError(
        f"ingestion {reason} before the commit was confirmed; the records may or may not be stored"
    )
    unwritten = IngestionStoppedError(f"ingestion {reason} before the records were written; they are not stored")
    for item in items:
        if not item.future.done():
            item.future.set_exception(uncertain if item.writing else unwritten)
            item.future.exception()


def _retryable(error: BaseException | None) -> bool:
    """Transient storage conditions (locked, busy, I/O) are retried; data errors and refusals are not."""
    if isinstance(error, CapacityExceededError):
        return False
    return isinstance(error, OperationalError)


def _storage_condition(error: BaseException | None) -> bool:
    """True when the error is about the store (unavailable, full, I/O), not about the data of one batch."""
    return isinstance(error, (StorageError, OperationalError))


def _code(error: BaseException | None) -> str:
    if isinstance(error, StorageError):
        return error.code
    if isinstance(error, OperationalError):
        return "storage_operational_error"
    if isinstance(error, DBAPIError):
        return "storage_data_error"
    return "storage_internal_error"
