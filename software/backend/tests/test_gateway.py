"""The operational gateway (gateway/service.py) end to end over synthetic transports: connection sequence,
reconnection, incompatible devices, transport failures, backpressure, stale callbacks, restart continuity and
shutdown. Everything below the transport is real: gate, ingestion and the encrypted store."""

from __future__ import annotations

import asyncio
import json
import random
from collections.abc import Callable
from typing import Any

import pytest

import _wire as W
from _fake_bleak import PEER, FakeBleak
from _store import SIM, make_store
from _synthetic import ScriptedTransport, SyntheticWearable
from auralis_backend.ble.compatibility import CompatibilityPolicy, GattProfile, TransportKind
from auralis_backend.ble.reconnect import ReconnectPolicy
from auralis_backend.domain.common import DataOrigin
from auralis_backend.domain.sessions import ConnectionState, GapKind
from auralis_backend.gateway import service as G
from auralis_backend.gateway.bleak_adapter import BleakTransport
from auralis_backend.gateway.service import GatewayConfig, GatewayRefusedError, GatewayService
from auralis_backend.ingestion.service import IngestionConfig, IngestionService

FAST = ReconnectPolicy(base_delay_s=0.01, max_delay_s=0.02, max_attempts=3, jitter_fraction=0.0)


async def until(pred: Callable[[], bool], timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not pred():
        assert loop.time() < end, "condition not reached"
        await asyncio.sleep(0.02)


class Rig:
    """Store + ingestion + gateway over a scripted transport."""

    def __init__(self, root, transport: ScriptedTransport | None = None, **config: Any) -> None:
        self.root = root
        self.t = transport or ScriptedTransport()
        self.config = config

    async def __aenter__(self) -> Rig:
        self.store = make_store(self.root)
        self.ing = IngestionService(self.store, IngestionConfig(flush_interval_s=0.002, retry_backoff_s=0.001))
        self.ing.start()
        cfg: dict[str, Any] = {"tick_interval_s": 0.05, "reconnect": FAST, "connect_timeout_s": 0.2}
        cfg.update(self.config)
        self.gw = GatewayService(self.t, self.store, self.ing, config=GatewayConfig(**cfg), rng=random.Random(1))
        self.gw.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.gw.stop(timeout_s=2)
        await self.ing.stop()
        self.store.close()

    def committed(self) -> int:
        return self.ing.counters.get("records_committed")

    def idle(self) -> bool:
        workers = self.gw.workers.values()
        return self.ing.idle and all(w.status()["pending_notifications"] == 0 for w in workers)

    async def settle(self) -> None:
        """Wait until the workers have fed everything received through the gate and ingestion has committed it."""
        for _ in range(2):
            await until(self.idle)
            await asyncio.sleep(0.02)

    def c(self, name: str) -> int:
        return self.gw.counters.get(name)


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_the_documented_connection_sequence_streams_into_storage(tmp_path):
    async def go():
        async with Rig(tmp_path / "s") as r:
            r.t.add("syn-1")
            worker = await r.gw.add_device("syn-1")
            await until(lambda: "syn-1" in r.t.active)
            await until(lambda: worker.link.state is ConnectionState.STREAMING)
            r.t.emit("syn-1", 12)
            await until(lambda: r.committed() >= 1 + 12 + 6 + 2)
            rd = r.store.reader()
            counts = rd.record_counts(origins=SIM)
            assert counts == {"session_start": 1, "inference": 12, "device_status": 6, "comm_diag": 2}
            [conn] = rd.connections(worker.ref.device_id)
            assert conn["verdict"] == "compatible"
            assert conn["closed_at"] is None
            status = r.gw.status()
            assert status["devices"][0]["state"] == "streaming"
            assert "syn-1" not in json.dumps(status)  # the transport address is never reported
            assert r.c("connections_compatible") == 1
        store = make_store(tmp_path / "s")  # a closed store refuses reads: look at what the shutdown left
        assert [c["close_cause"] for c in store.reader().connections(worker.ref.device_id)] == ["gateway_shutdown"]
        store.close()

    run(go())


def test_connection_failures_are_retried_and_finally_abandoned(tmp_path):
    async def go():
        async with Rig(tmp_path / "s") as r:
            r.t.add("syn-1", connect_failures=1)
            worker = await r.gw.add_device("syn-1")
            await until(lambda: "syn-1" in r.t.active)
            assert r.c("connect_failures") == 1
            assert r.c("reconnects_scheduled") == 1
            r.t.add("syn-2", connect_failures=99)
            w2 = await r.gw.add_device("syn-2")
            await until(lambda: w2.finished_reason is not None)
            assert w2.finished_reason == "reconnect_abandoned"
            assert w2.link.state is ConnectionState.DISCONNECTED
            assert r.c("reconnects_abandoned") == 1
            assert worker.finished_reason is None

    run(go())


def test_a_hanging_connection_attempt_times_out(tmp_path):
    async def go():
        async with Rig(tmp_path / "s", connect_timeout_s=0.02) as r:
            r.t.add("syn-1", connect_hang=True)
            w = await r.gw.add_device("syn-1")
            await until(lambda: w.finished_reason is not None)
            assert w.last_cause == "connect_timeout"
            assert r.c("connect_failures") == FAST.max_attempts + 1

    run(go())


@pytest.mark.parametrize(
    ("wearable", "faults", "finding"),
    [
        # the retired as-designed P4 identity (code 4): decodable, never admitted
        (W.Info(board=4, hw_revision=4), {}, "retired_hardware_profile"),
        (W.Info(minor=9), {}, "unsupported_minor_version"),  # known_only policy
        (W.Info(), {"gatt": GattProfile.of([], {})}, "gatt_service_missing"),
    ],
)
def test_an_incompatible_device_is_recorded_and_never_reconnected(tmp_path, wearable, faults, finding):
    async def go():
        async with Rig(tmp_path / "s") as r:
            r.t.add("syn-1", SyntheticWearable(info=wearable), **faults)
            w = await r.gw.add_device("syn-1")
            await until(lambda: w.finished_reason is not None)
            assert w.finished_reason == "incompatible"
            assert r.t.connects == 1
            assert r.c("connections_incompatible") == 1
            await r.settle()
            [conn] = r.store.reader().connections(w.ref.device_id)
            assert conn["verdict"] == "incompatible"
            assert conn["close_cause"] == "incompatible"
            report = json.loads(conn["compatibility_json"])
            assert finding in {f["code"] for f in report["findings"] if f["severity"] == "rejection"}
            assert r.store.reader().record_counts(origins=SIM) == {}
            # the gateway itself stays healthy: an incompatible wearable is a device state
            assert r.store.state.value == "healthy"

    run(go())


@pytest.mark.parametrize(
    ("fault", "counter", "cause"),
    [
        ("info_failures", "info_read_failures", "info_read_failed"),
        ("subscribe_failures", "subscribe_failures", "subscribe_failed"),
    ],
)
def test_transport_failures_after_connecting_lead_to_a_reconnect(tmp_path, fault, counter, cause):
    async def go():
        async with Rig(tmp_path / "s") as r:
            r.t.add("syn-1", **{fault: 1})
            w = await r.gw.add_device("syn-1")
            await until(lambda: w.link.state is ConnectionState.STREAMING)
            assert r.c(counter) == 1
            assert r.t.connects == 2
            await r.settle()
            causes = [c["close_cause"] for c in r.store.reader().connections(w.ref.device_id)]
            assert causes[:1] == [cause]

    run(go())


def test_a_lost_link_reconnects_and_the_device_reports_what_it_missed(tmp_path):
    async def go():
        async with Rig(tmp_path / "s") as r:
            wear = r.t.add("syn-1", SyntheticWearable(status_every=0, diag_every=0))
            w = await r.gw.add_device("syn-1")
            await until(lambda: w.link.state is ConnectionState.STREAMING)
            r.t.emit("syn-1", 5)
            await until(lambda: r.committed() >= 6)
            r.t.active["syn-1"].drop_link()
            r.t.emit("syn-1", 3)  # produced without a session: counted as missed by the device
            await until(lambda: "syn-1" in r.t.active and w.link.state is ConnectionState.STREAMING)
            r.t.emit("syn-1", 2)
            await until(lambda: r.committed() >= 6 + 1 + 2)
            await r.settle()
            rd = r.store.reader()
            gaps = rd.device_gaps(w.ref.device_id)
            missed = [g for g in gaps if g["kind"] == GapKind.DEVICE_REPORTED_MISSED.value]
            assert [g["records_missing"] for g in missed] == [3]
            assert wear.produced_windows == 10
            assert rd.record_counts(origins=SIM)["inference"] == 7
            causes = [c["close_cause"] for c in rd.connections(w.ref.device_id)]
            assert causes[0] == "link_lost"
            assert r.c("reconnects_scheduled") >= 1

    run(go())


def test_notification_overflow_closes_the_link_and_records_the_loss(tmp_path):
    async def go():
        async with Rig(tmp_path / "s", notification_queue_capacity=4) as r:
            r.t.add("syn-1", SyntheticWearable(att_mtu=23))  # small MTU: many fragments per message
            w = await r.gw.add_device("syn-1")
            await until(lambda: w.link.state is ConnectionState.STREAMING)
            r.t.emit("syn-1", 5)  # delivered synchronously: far more than 4 queued fragments
            await until(lambda: r.c("callback_overflows") == 1)
            await until(lambda: w.link.state is ConnectionState.STREAMING and r.c("disconnects") >= 1)
            await r.settle()
            rd = r.store.reader()
            causes = [c["close_cause"] for c in rd.connections(w.ref.device_id)]
            assert causes[0] == "gateway_backpressure"
            loss = [g for g in rd.device_gaps(w.ref.device_id) if g["kind"] == GapKind.GATEWAY_INGESTION_LOSS.value]
            assert len(loss) == 1
            assert loss[0]["records_missing"] is None
            assert r.c("deliberate_disconnects") >= 1

    run(go())


def test_callbacks_of_an_earlier_connection_are_dropped(tmp_path):
    async def go():
        async with Rig(tmp_path / "s") as r:
            r.t.add("syn-1")
            w = await r.gw.add_device("syn-1")
            await until(lambda: w.link.state is ConnectionState.STREAMING)
            old = r.t.active["syn-1"]
            old_sink = old._sink
            old.drop_link()
            await until(lambda: "syn-1" in r.t.active and w.link.state is ConnectionState.STREAMING)
            before = r.c("notifications_received")
            old_sink(b"\x00" * 8)  # a late notification of the previous connection
            old._on_disconnect()  # and a late disconnect notice
            await asyncio.sleep(0.02)
            assert r.c("stale_callbacks") == 2
            assert r.c("notifications_received") == before
            assert w.link.state is ConnectionState.STREAMING

    run(go())


def test_notifications_from_another_thread_are_accepted(tmp_path):
    async def go():
        async with Rig(tmp_path / "s") as r:
            r.t.add("syn-1", foreign_thread=True)
            w = await r.gw.add_device("syn-1")
            await until(lambda: w.link.state is ConnectionState.STREAMING)
            r.t.emit("syn-1", 4)
            await until(lambda: r.store.reader().record_counts(origins=SIM).get("inference") == 4)

    run(go())


def test_malformed_and_duplicated_fragments_are_rejected_not_stored(tmp_path):
    async def go():
        async with Rig(tmp_path / "s") as r:
            wear = r.t.add("syn-1", SyntheticWearable(status_every=0, diag_every=0))
            w = await r.gw.add_device("syn-1")
            await until(lambda: w.link.state is ConnectionState.STREAMING)
            r.t.send("syn-1", wear.malformed())
            r.t.emit("syn-1", 2)
            await until(lambda: r.store.reader().record_counts(origins=SIM).get("inference") == 2)
            assert r.c("rejected_protocol_error") >= 1
            r.t.faults["syn-1"].duplicate_fragments = True
            r.t.emit("syn-1", 1)
            await r.settle()
            assert r.store.reader().record_counts(origins=SIM)["inference"] in (2, 3)
            assert r.store.reader().integrity_summary()["duplicate_identity_rows"] == 0

    run(go())


def test_a_reboot_starts_a_new_recording_session(tmp_path):
    async def go():
        async with Rig(tmp_path / "s") as r:
            wear = r.t.add("syn-1", SyntheticWearable(status_every=0, diag_every=0))
            w = await r.gw.add_device("syn-1")
            await until(lambda: w.link.state is ConnectionState.STREAMING)
            r.t.emit("syn-1", 3)
            await until(lambda: r.committed() >= 4)
            r.t.active["syn-1"].drop_link()
            wear.reboot(0xB0071D02)
            await until(lambda: "syn-1" in r.t.active and w.link.state is ConnectionState.STREAMING)
            r.t.emit("syn-1", 2)
            await until(lambda: r.committed() >= 4 + 3)
            await r.settle()
            sessions = r.store.reader().sessions(device_id=w.ref.device_id, origins=SIM)
            assert [s["boot_id"] for s in sessions] == ["b0071d01", "b0071d02"]
            assert sessions[0]["state"] == "closed"
            assert sessions[0]["termination_cause"]

    run(go())


def test_boot_history_survives_a_gateway_restart(tmp_path):
    """A boot identifier seen before the restart and reused after it is still recognised (the gate's history is
    restored from storage), so the two boots are never merged into one recording session."""
    root = tmp_path / "s"
    t = ScriptedTransport()
    wear = t.add("syn-1", SyntheticWearable(status_every=0, diag_every=0))

    async def first():
        async with Rig(root, t) as r:
            w = await r.gw.add_device("syn-1")
            await until(lambda: w.link.state is ConnectionState.STREAMING)
            r.t.emit("syn-1", 4)
            await until(lambda: r.committed() >= 5)

    async def second():
        async with Rig(root, t) as r:
            w = await r.gw.add_device("syn-1")
            assert w.link.boots  # restored
            assert w.link.last_compatible_identity is not None
            await until(lambda: w.link.state is ConnectionState.STREAMING)
            r.t.emit("syn-1", 1)
            await r.settle()
            return w, r.store.reader().sessions(device_id=w.ref.device_id, origins=SIM)

    run(first())
    wear.reboot(0xB0071D01)  # the same boot identifier again, counters restarted: a reused boot_id
    _, sessions = run(second())
    assert len(sessions) == 2
    assert [s["boot_generation"] for s in sessions] == [0, 1]


def test_removing_a_device_closes_its_connection(tmp_path):
    async def go():
        async with Rig(tmp_path / "s") as r:
            r.t.add("syn-1")
            w = await r.gw.add_device("syn-1")
            await until(lambda: w.link.state is ConnectionState.STREAMING)
            await r.gw.remove_device("syn-1")
            await r.gw.remove_device("syn-1")  # idempotent
            assert w.finished_reason == "device_removed"
            await r.settle()
            assert [c["close_cause"] for c in r.store.reader().connections(w.ref.device_id)] == ["device_removed"]

    run(go())


def test_device_admission_rules(tmp_path):
    async def go():
        async with Rig(tmp_path / "s", max_devices=2) as r:
            for i in range(3):
                r.t.add(f"syn-{i}")
            peers = await r.gw.discover()
            assert {p.peer_ref for p in peers} == {"syn-0", "syn-1", "syn-2"}
            assert r.t.connects == 0  # discovery never connects
            await r.gw.add_device("syn-0")
            with pytest.raises(GatewayRefusedError) as e:
                await r.gw.add_device("syn-0")
            assert e.value.code == "device_already_added"
            await r.gw.add_device("syn-1")
            with pytest.raises(GatewayRefusedError) as e:
                await r.gw.add_device("syn-2")
            assert e.value.code == "device_limit_reached"
            with pytest.raises(RuntimeError):
                r.gw.start()
        with pytest.raises(GatewayRefusedError) as e:
            await r.gw.add_device("syn-2")
        assert e.value.code == "gateway_not_running"
        await r.gw.stop()  # already stopped: nothing to do

    run(go())


@pytest.mark.parametrize(
    "kw", [{"notification_queue_capacity": 0}, {"tick_interval_s": 0}, {"tick_interval_s": 0.01}, {"max_devices": 0}]
)
def test_gateway_config_is_validated(kw):
    with pytest.raises(ValueError, match="gateway"):
        GatewayConfig(**kw)


def test_a_worker_defect_is_contained_and_reported(tmp_path, monkeypatch):
    async def go():
        async with Rig(tmp_path / "s") as r:
            r.t.add("syn-1")

            async def broken(self):
                raise ZeroDivisionError("defect")

            monkeypatch.setattr(G.DeviceWorker, "_connect_once", broken)
            w = await r.gw.add_device("syn-1")
            await until(lambda: w.finished_reason is not None)
            assert w.finished_reason == "worker_failed"
            assert r.c("worker_failures") == 1

    run(go())


def test_a_gate_that_opens_no_connection_is_a_contained_worker_defect(tmp_path, monkeypatch):
    """A gate that reports a link without opening a connection is a defect: the worker stops, nothing is admitted,
    and the gateway keeps running."""

    async def go():
        async with Rig(tmp_path / "s") as r:
            r.t.add("syn-1")
            monkeypatch.setattr(G.DeviceLink, "connected", lambda self, now_ms, gatt: G.GateResult())
            w = await r.gw.add_device("syn-1")
            await until(lambda: w.finished_reason is not None)
            assert w.finished_reason == "worker_failed"
            assert (r.c("worker_failures"), r.c("records_admitted")) == (1, 0)

    run(go())


# ------------------------------------------------------------------------------- physical adapter path
def test_physical_collection_is_refused(tmp_path):
    async def go():
        store = make_store(tmp_path / "s")
        try:
            with pytest.raises(GatewayRefusedError) as e:
                GatewayService(BleakTransport(bleak_module=FakeBleak()), store, IngestionService(store))
            assert e.value.code == "physical_collection_not_authorised"
        finally:
            store.close()

    assert G.PHYSICAL_COLLECTION_AUTHORISED is False
    run(go())


def test_the_physical_adapter_drives_the_gateway_when_authorised(tmp_path, monkeypatch):
    """Verifies the bleak adapter end to end with a substitute library. Authorisation is a code constant; the test
    patches it only to exercise the adapter path, which no configuration can enable. The synthetic wearable
    declares synthetic data, so the policy must allow it, and it is stored as device_synthetic, never live."""
    monkeypatch.setattr(G, "PHYSICAL_COLLECTION_AUTHORISED", True)
    fake = FakeBleak()

    async def go():
        store = make_store(tmp_path / "s")
        ing = IngestionService(store, IngestionConfig(flush_interval_s=0.002))
        ing.start()
        gw = GatewayService(
            BleakTransport(bleak_module=fake),
            store,
            ing,
            config=GatewayConfig(tick_interval_s=0.05, reconnect=FAST),
            policy=CompatibilityPolicy(allow_synthetic_device_data=True),
        )
        gw.start()
        assert [p.peer_ref for p in await gw.discover(1)] == [PEER, "22:33:44:55:66:77"]
        w = await gw.add_device(PEER)
        await until(lambda: w.link.state is ConnectionState.STREAMING)
        fake.emit(3)
        await until(lambda: ing.counters.get("records_committed") >= 4)
        fake.client.drop_link()  # the OS reports the link lost: the worker reconnects
        await until(lambda: gw.counters.get("reconnects_scheduled") == 1 and w.link.state is ConnectionState.STREAMING)
        await gw.stop()
        await ing.stop()
        rd = store.reader()
        synthetic = rd.record_counts(origins=frozenset({DataOrigin.DEVICE_SYNTHETIC}))
        live = rd.record_counts(origins=frozenset({DataOrigin.DEVICE_LIVE}))
        causes = [c["close_cause"] for c in rd.connections(w.ref.device_id)]
        store.close()
        assert synthetic == {"session_start": 2, "inference": 3}
        assert live == {}
        assert causes == ["link_lost", "gateway_shutdown"]
        assert w.ref.transport_kind is TransportKind.PHYSICAL_BLE

    run(go())


def test_a_gatt_discovery_failure_is_retried(tmp_path):
    async def go():
        async with Rig(tmp_path / "s") as r:
            r.t.add("syn-1", gatt_failures=1)
            w = await r.gw.add_device("syn-1")
            await until(lambda: w.link.state is ConnectionState.STREAMING)
            assert r.c("gatt_discovery_failures") == 1
            assert r.t.connects == 2

    run(go())


def test_a_session_that_faults_is_closed_and_reconnected(tmp_path):
    """A protocol minor that changes mid-connection faults the session; the connection is closed with the fault as
    its cause, and the next connection is assessed afresh (here: the hardware code is invalid for that minor)."""

    async def go():
        async with Rig(tmp_path / "s") as r:
            wear = r.t.add("syn-1", SyntheticWearable(status_every=0, diag_every=0))
            w = await r.gw.add_device("syn-1")
            await until(lambda: w.link.state is ConnectionState.STREAMING)
            r.t.emit("syn-1", 1)
            wear.info = wear.info.with_(minor=2)
            r.t.emit("syn-1", 1)
            await until(lambda: w.finished_reason is not None)
            assert r.c("connections_faulted") == 1
            await r.settle()
            causes = [c["close_cause"] for c in r.store.reader().connections(w.ref.device_id)]
            assert causes == ["faulted_protocol_minor_changed", "incompatible"]
            assert w.finished_reason == "incompatible"

    run(go())


def test_a_link_loss_notice_from_another_thread_is_handled(tmp_path):
    async def go():
        async with Rig(tmp_path / "s") as r:
            r.t.add("syn-1", disconnect_from_thread=True)
            w = await r.gw.add_device("syn-1")
            await until(lambda: w.link.state is ConnectionState.STREAMING)
            r.t.active["syn-1"].drop_link()
            await until(lambda: r.c("reconnects_scheduled") == 1 and w.link.state is ConnectionState.STREAMING)
            assert r.c("stale_callbacks") == 0

    run(go())


def test_stopping_during_a_reconnect_delay_is_immediate(tmp_path):
    slow = ReconnectPolicy(base_delay_s=30.0, max_delay_s=30.0, max_attempts=3, jitter_fraction=0.0)

    async def go():
        async with Rig(tmp_path / "s", reconnect=slow) as r:
            r.t.add("syn-1", connect_failures=5)
            w = await r.gw.add_device("syn-1")
            await until(lambda: r.c("reconnects_scheduled") == 1)
            loop = asyncio.get_running_loop()
            started = loop.time()
            await r.gw.stop(timeout_s=2)
            assert loop.time() - started < 1.0
            assert w.finished_reason == "gateway_shutdown"

    run(go())


def test_envelopes_after_ingestion_stopped_are_counted_not_lost_silently(tmp_path):
    async def go():
        async with Rig(tmp_path / "s") as r:
            r.t.add("syn-1")
            w = await r.gw.add_device("syn-1")
            await until(lambda: w.link.state is ConnectionState.STREAMING)
            await r.ing.stop()  # ingestion ends first (an ordering defect elsewhere must stay visible)
            r.t.emit("syn-1", 2)
            await until(lambda: r.c("envelopes_unsubmitted") >= 1)

    run(go())


def test_a_wait_with_input_already_queued_returns_at_once(tmp_path):
    async def go():
        async with Rig(tmp_path / "s") as r:
            r.t.add("syn-1", connect_hang=True)
            w = await r.gw.add_device("syn-1")
            w._queue.put_nowait((b"\x00", 0.0))  # (notification, arrival instant)
            assert await asyncio.wait_for(w._wait_for_input(10.0), 1.0)
            w._drain()

    run(go())


def test_stop_is_bounded_when_a_worker_does_not_finish(tmp_path):
    async def go():
        async with Rig(tmp_path / "s", connect_timeout_s=60.0) as r:
            r.t.add("syn-1", connect_hang=True)  # the transport ignores cancellation requests until it times out
            w = await r.gw.add_device("syn-1")
            await until(lambda: r.t.connects == 1)
            loop = asyncio.get_running_loop()
            started = loop.time()
            await r.gw.stop(timeout_s=0.1)
            assert loop.time() - started < 2.0
            assert w._task is not None
            assert w._task.done()

    run(go())
