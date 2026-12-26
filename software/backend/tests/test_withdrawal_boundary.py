"""The boundary of a withdrawal, also of one the database does not take: from the moment it begins, no transaction that
starts on the writer thread stores anything under the withdrawn consent, although the stored row may still say
"granted". What had been committed before is reported as committed. Real encrypted stores; the order is forced on the
writer thread, never with time."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from typing import Any

import pytest

from _harness import Clock
from _store import SIM, Session, batch, device, make_store
from auralis_backend.domain.application import ConsentPurpose
from auralis_backend.ingestion.service import (
    IngestionLossError,
    IngestionService,
    RecordingRefusedError,
)
from auralis_backend.persistence.batches import BatchOutcome
from auralis_backend.persistence.store import (
    CapacityExceededError,
    StorageConsentError,
    StorageError,
    StorageState,
    TelemetryStore,
)
from auralis_backend.sessions.service import ConsentRequiredError, HistoryUnavailableError
from test_gateway import run
from test_ingestion import cfg, flaky, op_error
from test_privacy_service import Privacy
from test_session_reads import System, scenario, until
from test_storage_consent import Blocker

STORAGE = ConsentPurpose.LOCAL_STORAGE


@pytest.fixture
def store(tmp_path):
    s = make_store(tmp_path / "store")
    yield s
    s.close()


def stored(store: TelemetryStore) -> int:
    return sum(store.reader().record_counts(origins=SIM).values())


def events(store: TelemetryStore, s: Session) -> int:
    return len(store.reader().connections(s.ref.device_id))


class Unwritable:
    """The transactions of the store fail before their commit while this is in effect; reads work."""

    def __init__(self, store: TelemetryStore) -> None:
        self.store, self.real = store, store._tx

    def __enter__(self) -> None:
        def tx() -> Any:
            raise StorageError("disk_io", "disk full")

        self.store._tx = tx  # type: ignore[method-assign]

    def __exit__(self, *_: object) -> None:
        self.store._tx = self.real  # type: ignore[method-assign]


def withdraw_unstored(store: TelemetryStore) -> None:
    """The user withdraws, and the database does not take it: its row still says "granted"."""
    store.consent.withdrawing(STORAGE)
    with Unwritable(store), pytest.raises(StorageError):
        store.change_consent(STORAGE, "withdrawn")
    assert store.stored_consent(STORAGE).in_force


def failing_once(then: Callable[[], None], *, after_commit: bool, store: TelemetryStore) -> None:
    """The next write fails, after its commit or before it, and ``then`` happens before anything is tried again."""
    real = store.write_batch

    def write(b: Any) -> BatchOutcome:
        store.write_batch = real  # type: ignore[method-assign]
        if after_commit:
            real(b)
        then()
        raise op_error()

    store.write_batch = write  # type: ignore[method-assign]


# ------------------------------------------------------------------------------------------------- the store
@pytest.mark.parametrize("state", ["being_written", "failed"])
def test_the_store_refuses_a_batch_of_a_consent_that_is_withdrawn_but_not_stored(store, state):
    s = Session(device(store))
    first = batch(s.start())
    assert store.write_batch(first).inserted == 1
    if state == "failed":
        withdraw_unstored(store)
    else:
        store.consent.withdrawing(STORAGE)
    for envelope in (s.windows(2), s.stop()):  # records; and only the end of the connection
        with pytest.raises(StorageConsentError):
            store.write_batch(batch(envelope))
    assert stored(store) == 1
    again = store.write_batch(first)  # what was stored before is answered as stored
    assert (again.already_committed, again.inserted) == (True, 1)


def test_a_transaction_that_runs_when_the_withdrawal_begins_ends_before_the_withdrawal_is_answered(store, monkeypatch):
    """It has asked before the user withdrew. Its commit comes first, and whoever is told of the withdrawal, or of its
    failure, is told after it."""

    async def go() -> None:
        ing = IngestionService(store, cfg())
        ing.start()
        s = Session(device(store))
        inside, resume = threading.Event(), threading.Event()
        real = store._count

        def count(*args: Any) -> None:
            inside.set()
            assert resume.wait(10)
            real(*args)

        monkeypatch.setattr(store, "_count", count)
        future = await ing.submit(s.start())
        await until(inside.is_set)
        store.consent.withdrawing(STORAGE)
        order: list[str] = []
        future.add_done_callback(lambda _: order.append("batch"))
        withdrawal = asyncio.wrap_future(ing._writer.submit(store.change_consent, STORAGE, "withdrawn"))
        withdrawal.add_done_callback(lambda _: order.append("withdrawal"))
        resume.set()
        assert (await withdrawal).status == "withdrawn"
        assert (await future).inserted == 1
        assert order == ["batch", "withdrawal"]
        await ing.stop()

    run(go())


# ------------------------------------------------------------------------------------------------- ingestion
def test_a_batch_that_waits_for_the_writer_is_not_stored_after_a_withdrawal_that_failed(store):
    async def go() -> None:
        ing = IngestionService(store, cfg())
        ing.start()
        s = Session(device(store))
        blocker = Blocker(ing)
        future = await ing.submit(s.start())
        await until(lambda: ing._writer._jobs.qsize() == 1)
        store.consent.withdrawing(STORAGE)  # the change itself is queued behind the batch, and fails
        failed = ing._writer.submit(withdraw_unstored, store)
        await blocker.release()
        with pytest.raises(RecordingRefusedError):
            await future
        await asyncio.wrap_future(failed)
        assert stored(store) == 0
        assert ing.counters.get("records_refused") == 1
        assert (ing.counters.get("records_lost"), ing.carried_loss) == (0, 0)
        assert store.state is StorageState.HEALTHY
        await ing.stop()
        assert ing.stopped_cleanly

    run(go())


@pytest.mark.parametrize("withdrawal", ["being_written", "failed", "stored", "granted_again"])
def test_a_retry_does_not_store_what_was_withdrawn_since_the_first_attempt(store, withdrawal):
    def withdrawn() -> None:
        if withdrawal == "being_written":
            store.consent.withdrawing(STORAGE)
        elif withdrawal == "failed":
            withdraw_unstored(store)
        else:
            store.change_consent(STORAGE, "withdrawn")
            if withdrawal == "granted_again":
                store.change_consent(STORAGE, "granted")

    async def go() -> None:
        ing = IngestionService(store, cfg(retry_attempts=3))
        ing.start()
        s = Session(device(store))
        failing_once(withdrawn, after_commit=False, store=store)
        with pytest.raises(RecordingRefusedError):
            await (await ing.submit(s.start()))
        assert ing.counters.get("batch_retries") == 1
        assert stored(store) == 0
        assert events(store, s) == 0
        assert (ing.counters.get("records_refused"), ing.counters.get("records_lost")) == (1, 0)
        await ing.stop()

    run(go())


@pytest.mark.parametrize("withdrawal", ["failed", "stored"])
def test_a_batch_whose_commit_was_not_acknowledged_is_reported_as_stored_after_a_withdrawal(store, withdrawal):
    async def go() -> None:
        ing = IngestionService(store, cfg())
        ing.start()
        s = Session(device(store))

        def withdrawn() -> None:
            if withdrawal == "failed":
                withdraw_unstored(store)
            else:
                store.change_consent(STORAGE, "withdrawn")

        failing_once(withdrawn, after_commit=True, store=store)
        outcome = await (await ing.submit(s.start()))
        assert (outcome.already_committed, outcome.inserted) == (True, 1)
        assert stored(store) == 1
        assert (ing.counters.get("records_refused"), ing.counters.get("records_lost")) == (0, 0)
        await ing.stop()

    run(go())


def test_a_batch_whose_commit_was_not_acknowledged_is_reported_as_stored_although_the_store_is_full(store, monkeypatch):
    """The batch itself may be what fills it: nothing is lost, and no loss is recorded."""

    async def go() -> None:
        ing = IngestionService(store, cfg())
        ing.start()
        s = Session(device(store))

        def full() -> None:
            def refuse() -> None:
                raise CapacityExceededError("storage_full", "full")

            monkeypatch.setattr(store, "check_capacity", refuse)

        failing_once(full, after_commit=True, store=store)
        outcome = await (await ing.submit(s.start()))
        assert (outcome.already_committed, outcome.inserted) == (True, 1)
        assert (ing.counters.get("records_lost"), ing.carried_loss) == (0, 0)
        with pytest.raises(IngestionLossError):  # a new batch is still refused for the space
            await (await ing.submit(s.windows(1)))
        monkeypatch.undo()
        await ing.stop()

    run(go())


@pytest.mark.parametrize("withdrawn", [False, True])
def test_a_batch_whose_commit_was_not_acknowledged_is_never_reported_as_lost(store, withdrawn):
    """Every repetition fails as well: the store is asked once what it holds before a loss is recorded."""

    async def go() -> None:
        ing = IngestionService(store, cfg(retry_attempts=2))
        ing.start()
        s = Session(device(store))
        real, calls = store.write_batch, 0

        def write(b: Any) -> BatchOutcome:
            nonlocal calls
            calls += 1
            if calls == 1:
                real(b)
                if withdrawn:
                    withdraw_unstored(store)
            raise op_error()

        store.write_batch = write
        outcome = await (await ing.submit(s.start()))
        store.write_batch = real
        assert calls == 2
        assert (outcome.already_committed, outcome.inserted) == (True, 1)
        assert (ing.counters.get("records_lost"), ing.carried_loss) == (0, 0)
        assert store.state is StorageState.HEALTHY
        await ing.stop()
        assert store.reader().device_gaps(s.ref.device_id) == []

    run(go())


def test_a_batch_of_which_the_store_can_say_nothing_is_reported_as_lost(store, monkeypatch):
    """Whether it was stored cannot be established. A gap that is not needed is preferred to a loss nobody sees."""

    async def go() -> None:
        ing = IngestionService(store, cfg(retry_attempts=1))
        ing.start()
        s = Session(device(store))

        def unreadable(_: str) -> None:
            raise op_error()

        monkeypatch.setattr(store, "committed_batch", unreadable)
        flaky(store, 1, after_commit=True)
        with pytest.raises(IngestionLossError):
            await (await ing.submit(s.start()))
        assert ing.counters.get("records_lost") == 1
        await ing.stop()
        assert len(store.reader().device_gaps(s.ref.device_id)) == 1

    run(go())


@pytest.mark.parametrize("frozen", [False, True])
def test_carried_evidence_is_not_stored_after_a_withdrawal_that_failed(store, frozen):
    """Neither by the shutdown, which writes what is carried, nor under a consent given later."""

    async def go() -> None:
        mono = [0.0]
        ing = IngestionService(store, cfg(recovery_interval_s=1.0, retry_attempts=1), monotonic=lambda: mono[0])
        ing.start()
        s = Session(device(store))
        real = store.write_batch
        flaky(store, 1 + frozen)
        with pytest.raises(IngestionLossError):
            await (await ing.submit(s.start()))
        if frozen:
            mono[0] += 2
            with pytest.raises(IngestionLossError):
                await (await ing.submit(s.windows(1)))
            assert ing._frozen is not None
        store.write_batch = real
        withdraw_unstored(store)
        await ing.stop()
        assert ing.stopped_cleanly
        assert ing.carried_loss == 0
        assert ing.counters.get("evidence_refused") == 1 + frozen
        assert store.reader().device_gaps(s.ref.device_id) == []
        assert events(store, s) == 0

    run(go())


@pytest.mark.parametrize("readable", [True, False])
def test_a_recovery_batch_whose_commit_was_not_acknowledged_is_not_counted_as_refused(store, monkeypatch, readable):
    async def go() -> None:
        mono = [0.0]
        ing = IngestionService(store, cfg(recovery_interval_s=1.0, retry_attempts=1), monotonic=lambda: mono[0])
        ing.start()
        s = Session(device(store))
        flaky(store, 1)
        with pytest.raises(IngestionLossError):
            await (await ing.submit(s.start()))
        mono[0] += 2
        if not readable:

            def unreadable(_: str) -> None:
                monkeypatch.undo()
                raise op_error()

            monkeypatch.setattr(store, "committed_batch", unreadable)
        failing_once(lambda: withdraw_unstored(store), after_commit=True, store=store)  # the recovery batch
        with pytest.raises(RecordingRefusedError if readable else IngestionLossError):
            await (await ing.submit(s.windows(1)))
        assert (ing._frozen is None) is readable  # what is not known yet is asked again with the next write
        gaps = store.reader().device_gaps(s.ref.device_id)
        assert len(gaps) == 1
        await ing.stop()
        assert ing.stopped_cleanly
        assert store.reader().device_gaps(s.ref.device_id) == gaps
        # Not known: the loss of the window is noted, after the withdrawal, and not written.
        assert ing.counters.get("evidence_refused") == (0 if readable else 1)
        assert ing.counters.get("gaps_committed") == 1

    run(go())


def test_what_was_queued_before_a_failed_withdrawal_is_not_stored_under_the_next_consent(tmp_path, monkeypatch):
    async def body(system: System) -> None:
        p = Privacy(system)
        s = Session(await system.ingestion.call_writer(device, system.store, "other"), clock=Clock())
        envelope = s.start()
        p.fail(monkeypatch)
        with pytest.raises(HistoryUnavailableError):
            await p.withdraw(STORAGE)
        assert (await p.grant(STORAGE)).status == "granted"  # writes the withdrawal first
        with pytest.raises(RecordingRefusedError):
            await (await system.ingestion.submit(envelope))
        assert events(system.store, s) == 0

    scenario(tmp_path, body)


# ----------------------------------------------------------------------------------------------- annotations
@pytest.mark.parametrize("withdrawal", ["being_written", "failed"])
def test_a_note_that_waits_for_the_writer_is_not_stored_after_a_withdrawal_that_is_not(tmp_path, withdrawal):
    async def body(system: System) -> None:
        p = Privacy(system)
        go = p.hold_writer()
        note = system.write()
        await until(lambda: system.ingestion._writer._jobs.qsize() == 1)
        system.store.consent.withdrawing(STORAGE)
        if withdrawal == "failed":
            system.store.consent.unsettle(STORAGE)
        go.set()
        with pytest.raises(ConsentRequiredError):
            await note
        assert system.svc.counters.get("annotations_refused_consent") == 1
        with system.store.reader().snapshot() as conn:
            assert conn.exec_driver_sql("SELECT count(*) FROM user_annotations").scalar_one() == 0

    scenario(tmp_path, body)


# ------------------------------------------------------------------------------------------ closing the store
def test_closing_the_store_stores_a_withdrawal_that_is_missing_and_invents_no_gap(tmp_path):
    """The recording ended because the user withdrew, not because the gateway stopped."""
    store = make_store(tmp_path / "store")
    s = Session(device(store))
    store.write_batch(batch(s.start(), s.windows(2)))
    withdraw_unstored(store)
    store.close()
    store = make_store(tmp_path / "store", consent=False)
    assert store.stored_consent(STORAGE).status == "withdrawn"
    (connection,) = store.reader().connections(s.ref.device_id)
    assert connection["close_cause"] == "storage_consent_withdrawn"
    assert store.reader().device_gaps(s.ref.device_id) == []
    store.close()
