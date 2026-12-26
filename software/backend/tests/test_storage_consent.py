"""Nothing is recorded without the consent to local storage: the store refuses it in the transaction of the batch, the
ingestion neither retries nor carries it, and the gateway does not connect a device. The boundary of a withdrawal is its
place in the queue of the single writer; the tests order the two sides with events, never with time."""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import pytest

from _harness import Clock
from _store import SIM, Session, batch, device, make_store
from _synthetic import ScriptedTransport
from auralis_backend.ble.compatibility import TransportKind
from auralis_backend.domain.application import ConsentPurpose
from auralis_backend.gateway.service import GatewayRefusedError
from auralis_backend.ingestion.service import (
    IngestionConfig,
    IngestionLossError,
    IngestionService,
    RecordingRefusedError,
)
from auralis_backend.persistence.store import StorageConsentError, StorageState
from test_gateway import Rig, run, until
from test_ingestion import cfg, flaky

STORAGE = ConsentPurpose.LOCAL_STORAGE


@pytest.fixture
def store(tmp_path):
    s = make_store(tmp_path / "store")
    yield s
    s.close()


def stored(store) -> int:
    return sum(store.reader().record_counts(origins=SIM).values())


def refused(ing: IngestionService) -> dict[str, int]:
    c = ing.counters.snapshot()
    return {k: c[k] for k in ("records_refused", "records_lost", "storage_errors", "batch_failures")}


class Blocker:
    """Holds the writer thread, so that jobs line up behind it in a known order."""

    def __init__(self, ing: IngestionService) -> None:
        self.go, self.held = threading.Event(), threading.Event()
        self.job = ing._writer.submit(self._hold)
        assert self.held.wait(10)

    def _hold(self) -> None:
        self.held.set()
        assert self.go.wait(10)

    async def release(self) -> None:
        self.go.set()
        await asyncio.wrap_future(self.job)


# ------------------------------------------------------------------------------------------------- the store
@pytest.mark.parametrize("history", [(), ("withdrawn",), ("granted", "withdrawn")])
def test_a_batch_without_consent_is_refused_whole(tmp_path, history):
    store = make_store(tmp_path, consent=False)
    for decision in history:
        store.change_consent(STORAGE, decision)
    s = Session(device(store))
    with pytest.raises(StorageConsentError):
        store.write_batch(batch(s.start(), s.windows(2)))
    with store.reader().snapshot() as conn:
        for table in ("records", "gaps", "connections", "recording_sessions", "boots", "change_log", "ingest_batches"):
            assert conn.exec_driver_sql(f"SELECT count(*) FROM {table}").scalar_one() == 0, table  # noqa: S608
    store.close()


def test_a_reference_taken_before_a_withdrawal_records_nothing_after_a_new_grant(store):
    s = Session(device(store))
    first = batch(s.start(), s.windows(2))
    store.write_batch(first)
    store.change_consent(STORAGE, "withdrawn")
    store.change_consent(STORAGE, "granted")
    with pytest.raises(StorageConsentError):
        store.write_batch(batch(s.windows(1)))
    assert stored(store) == 3
    assert store.write_batch(first).already_committed  # what was committed under the consent stays acknowledged


def test_one_envelope_of_another_grant_refuses_the_batch(store):
    old, new = Session(device(store, "a")), None
    store.change_consent(STORAGE, "withdrawn")
    store.change_consent(STORAGE, "granted")
    new = Session(device(store, "b"))
    with pytest.raises(StorageConsentError):
        store.write_batch(batch(new.start(), old.start()))
    assert stored(store) == 0


# ------------------------------------------------------------------------------------------------- ingestion
def test_the_order_in_the_writer_queue_decides(store):
    """A batch handed to the writer before the withdrawal is stored; one handed over after it is not, although it was
    received before."""

    async def go() -> None:
        ing = IngestionService(store, cfg())
        ing.start()
        s = Session(device(store))
        blocker = Blocker(ing)
        before = await ing.submit(s.start())
        while ing._writer._jobs.qsize() < 1:  # the batch is lined up behind the blocker
            await asyncio.sleep(0)
        withdrawal = ing._writer.submit(store.change_consent, STORAGE, "withdrawn")
        after = await ing.submit(s.windows(3))
        await blocker.release()
        await asyncio.wrap_future(withdrawal)
        assert (await before).inserted == 1
        with pytest.raises(RecordingRefusedError):
            await after
        assert stored(store) == 1
        assert refused(ing) == {"records_refused": 3, "records_lost": 0, "storage_errors": 0, "batch_failures": 0}
        assert store.state is StorageState.HEALTHY  # nothing is wrong with the storage
        assert ing.carried_loss == 0
        await ing.stop()
        assert ing.stopped_cleanly

    run(go())


def test_the_transaction_refuses_a_batch_that_passed_every_earlier_check(store):
    """The withdrawal is committed while the batch waits for the writer."""

    async def go() -> None:
        ing = IngestionService(store, cfg())
        ing.start()
        s = Session(device(store))
        blocker = Blocker(ing)
        withdrawal = ing._writer.submit(store.change_consent, STORAGE, "withdrawn")
        future = await ing.submit(s.start())
        while ing._writer._jobs.qsize() < 2:
            await asyncio.sleep(0)
        await blocker.release()
        await asyncio.wrap_future(withdrawal)
        with pytest.raises(RecordingRefusedError):
            await future
        assert stored(store) == 0
        assert refused(ing) == {"records_refused": 1, "records_lost": 0, "storage_errors": 0, "batch_failures": 0}
        await ing.stop()

    run(go())


def test_a_withdrawal_in_progress_already_refuses(store):
    async def go() -> None:
        ing = IngestionService(store, cfg())
        ing.start()
        s = Session(device(store))
        store.consent.withdrawing(STORAGE)
        with pytest.raises(RecordingRefusedError):
            await (await ing.submit(s.start()))
        assert ing.write_duration.summary()["count"] == 0  # not even handed to the writer
        await ing.stop()

    run(go())


def test_a_mixed_queue_stores_what_is_permitted_and_refuses_the_rest(store):
    async def go() -> None:
        old = Session(device(store, "a"))
        store.change_consent(STORAGE, "withdrawn")
        store.change_consent(STORAGE, "granted")
        new = Session(device(store, "b"))
        ing = IngestionService(store, IngestionConfig(flush_interval_s=0.2))
        ing.start()
        blocked, kept = await ing.submit(old.start()), await ing.submit(new.start())
        assert (await kept).inserted == 1
        with pytest.raises(RecordingRefusedError):
            await blocked
        await ing.stop()

    run(go())


@pytest.mark.parametrize("frozen", [False, True])
def test_loss_evidence_of_a_withdrawn_consent_is_never_written(store, frozen):
    """Records were lost while the storage failed; then the user withdrew, and later consented again. The evidence of
    the earlier recording belongs to the withdrawn consent, whether or not a recovery had already been attempted."""

    async def go() -> None:
        mono = [0.0]
        ing = IngestionService(store, cfg(recovery_interval_s=1.0, retry_attempts=1), monotonic=lambda: mono[0])
        ing.start()
        old = Session(device(store))
        real = store.write_batch
        state = flaky(store, 1 + frozen)
        with pytest.raises(IngestionLossError):
            await (await ing.submit(old.start()))
        if frozen:
            mono[0] += 2
            with pytest.raises(IngestionLossError):
                await (await ing.submit(old.windows(1)))
        assert state["left"] == 0
        assert ing.carried_loss == 1 + frozen
        store.write_batch = real
        store.change_consent(STORAGE, "withdrawn")
        store.change_consent(STORAGE, "granted")
        new = Session(device(store, "other"))
        mono[0] += 2
        assert (await (await ing.submit(new.start()))).inserted == 1
        assert ing.carried_loss == 0
        assert ing.counters.get("evidence_refused") > 0
        assert store.reader().device_gaps(old.ref.device_id) == []
        assert store.state is StorageState.HEALTHY
        await ing.stop()
        assert ing.stopped_cleanly

    run(go())


def test_evidence_of_a_withdrawn_consent_does_not_take_later_evidence_along(store):
    """Both wait for the recovery of the storage: what was lost under the consent in force is still recorded."""

    async def go() -> None:
        mono = [0.0]
        ing = IngestionService(store, cfg(recovery_interval_s=60.0, retry_attempts=1), monotonic=lambda: mono[0])
        ing.start()
        old = Session(device(store))
        flaky(store, 1)
        with pytest.raises(IngestionLossError):
            await (await ing.submit(old.start()))
        store.change_consent(STORAGE, "withdrawn")
        store.change_consent(STORAGE, "granted")
        new = Session(device(store, "other"))
        with pytest.raises(IngestionLossError):  # the storage is not tried again yet
            await (await ing.submit(new.start()))
        assert ing.carried_loss == 2
        mono[0] += 61
        await (await ing.submit(new.windows(1)))
        assert store.reader().device_gaps(old.ref.device_id) == []
        assert store.reader().device_gaps(new.ref.device_id) != []
        assert (ing.carried_loss, ing.counters.get("evidence_refused")) == (0, 1)
        await ing.stop()

    run(go())


def test_a_stop_does_not_write_evidence_of_a_withdrawn_consent(store):
    async def go() -> None:
        ing = IngestionService(store, cfg(retry_attempts=1))
        ing.start()
        s = Session(device(store))
        flaky(store, 1)
        with pytest.raises(IngestionLossError):
            await (await ing.submit(s.start()))
        store.change_consent(STORAGE, "withdrawn")
        await ing.stop()
        assert ing.carried_loss == 0
        assert ing.stopped_cleanly
        assert store.reader().device_gaps(s.ref.device_id) == []

    run(go())


# --------------------------------------------------------------------------------------------------- gateway
class Unconsented(Rig):
    async def __aenter__(self) -> Unconsented:
        await super().__aenter__()
        self.store.change_consent(STORAGE, "withdrawn")
        return self


def test_no_device_is_connected_without_consent(tmp_path):
    async def go() -> None:
        async with Unconsented(tmp_path) as r:
            r.t.add("syn-1")
            with pytest.raises(GatewayRefusedError) as e:
                await r.gw.add_device("syn-1")
            assert e.value.code == "storage_consent_required"
            assert r.gw.workers == {}
            assert r.c("connect_attempts") == 0

    run(go())


@pytest.mark.parametrize("ending", ["withdrawn", "withdrawing", "granted_again"])
def test_a_consent_that_ends_while_a_device_is_added_stops_it(tmp_path, monkeypatch, ending):
    async def go() -> None:
        async with Rig(tmp_path) as r:
            r.t.add("syn-1")
            real = r.store.ensure_device

            def ensure(kind: TransportKind, peer: str) -> Any:
                reg = real(kind, peer)  # read under the consent
                if ending == "withdrawing":
                    r.store.consent.withdrawing(STORAGE)
                else:
                    r.store.change_consent(STORAGE, "withdrawn")
                if ending == "granted_again":
                    r.store.change_consent(STORAGE, "granted")
                return reg

            monkeypatch.setattr(r.store, "ensure_device", ensure)
            with pytest.raises(GatewayRefusedError) as e:
                await r.gw.add_device("syn-1")
            assert e.value.code == "storage_consent_required"
            assert r.gw.workers == {}

    run(go())


def test_ending_the_recording_disconnects_every_device(tmp_path):
    async def go() -> None:
        transport = ScriptedTransport()
        async with Rig(tmp_path, transport) as r:
            for peer in ("syn-1", "syn-2"):
                transport.add(peer)
                await r.gw.add_device(peer)
            await until(lambda: len(transport.active) == 2)
            await until(lambda: r.committed() >= 2)
            r.gw.request_stop_all("storage_consent_withdrawn")
            r.store.consent.withdrawing(STORAGE)
            await r.ing.call_writer(r.store.change_consent, STORAGE, "withdrawn")
            before = stored(r.store)
            assert await r.gw.withdraw_all("storage_consent_withdrawn", timeout_s=5) == []
            assert r.gw.workers == {}
            assert transport.active == {}
            await r.settle()
            assert stored(r.store) == before
            causes = {
                x["close_cause"]
                for d in ("syn-1", "syn-2")
                for x in r.store.reader().connections(device_id(r.store, d))
            }
            assert causes == {"storage_consent_withdrawn"}

    run(go())


def device_id(store, peer: str) -> str:
    with store.reader().snapshot() as conn:
        value: str = conn.exec_driver_sql("SELECT device_id FROM devices WHERE peer_ref = ?", (peer,)).scalar_one()
        return value


def test_a_synthetic_device_needs_the_same_consent(tmp_path):
    store = make_store(tmp_path, consent=False)
    for kind in TransportKind:
        assert store.ensure_device(kind, "peer").ref.storage_grant is None
    s = Session(store.ensure_device(TransportKind.SIMULATED, "peer").ref, clock=Clock())
    with pytest.raises(StorageConsentError):
        store.write_batch(batch(s.start()))
    store.close()
