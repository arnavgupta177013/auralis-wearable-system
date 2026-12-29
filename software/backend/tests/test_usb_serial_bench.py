"""The USB serial bench transport (gateway/usb_serial_bench.py): device identification, the bench-only admission rules,
the link lifecycle (open, subscribe, unplug, device restart, silence), malformed input, and the path from the cable
into storage through the real gate, ingestion and encrypted store.

The device is the firmware's link layer as tests/_usb_bench.py emulates it, over a substitute pyserial or a real
pseudo-terminal with real pyserial. Every record is synthetic: nothing here is evidence about the wearable, its USB
port or its sensors (physical steps: documentation/setup-guides/usb-bench-link.md).
"""

from __future__ import annotations

import asyncio
import os
import random
import threading
import time
from collections.abc import Callable
from typing import Any

import pytest

from _store import make_store
from _usb_bench import BenchFirmware, FakeListPorts, FakePort, FakeSerial, PtyDevice
from auralis_backend.ble.compatibility import CompatibilityPolicy
from auralis_backend.ble.reconnect import ReconnectPolicy
from auralis_backend.domain.common import DataOrigin
from auralis_backend.domain.sessions import ConnectionState
from auralis_backend.gateway import usb_serial_bench as U
from auralis_backend.gateway.bleak_adapter import BleakTransport
from auralis_backend.gateway.service import GatewayConfig, GatewayRefusedError, GatewayService
from auralis_backend.gateway.transport import TransportError
from auralis_backend.ingestion.service import IngestionConfig, IngestionService
from auralis_backend.settings import Settings

FAST = ReconnectPolicy(base_delay_s=0.01, max_delay_s=0.05, max_attempts=50, jitter_fraction=0.0)
SYNTHETIC_OK = CompatibilityPolicy(allow_synthetic_device_data=True)
DEVICE_ORIGINS = frozenset({DataOrigin.DEVICE_LIVE, DataOrigin.DEVICE_SYNTHETIC})


def run(coro: Any) -> Any:
    return asyncio.run(coro)


async def until(pred: Callable[[], bool], timeout: float = 8.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not pred():
        assert loop.time() < end, "condition not reached"
        await asyncio.sleep(0.02)


def transport(*ports: FakePort, port: str | None = None) -> U.UsbSerialBenchTransport:
    serial, listing = FakeSerial(list(ports)), FakeListPorts(list(ports))
    return U.UsbSerialBenchTransport(port, serial_module=serial, list_ports_module=listing)


# ----------------------------------------------------------------------------------------------- identification
def test_discovery_lists_only_ports_that_answer_with_a_valid_device_info():
    auralis = FakePort("COM5", firmware=BenchFirmware())
    silent_espressif = FakePort("COM6", serial_number="AA", firmware=None)  # an Espressif board running something else
    other_vendor = FakePort("COM7", vid=0x2341, serial_number="BB", firmware=BenchFirmware())  # never opened
    busy = FakePort("COM8", serial_number="CC", firmware=BenchFirmware(), busy=True)  # held by a serial monitor
    t = transport(auralis, silent_espressif, other_vendor, busy)
    peers = run(t.discover(1.0))
    assert [(p.peer_ref, p.name) for p in peers] == [("usb-sn:64E8333F2A10", "Auralis")]
    assert other_vendor.opened == 0  # a non-Espressif port is never touched
    assert t.counters == {"probes": 3, "ports_busy": 1, "ports_not_auralis": 1}
    assert all(lines == (False, False) for lines in auralis.control_lines_at_open)  # no DTR / RTS reset pulse


def test_a_configured_port_is_the_only_one_probed():
    a = FakePort("COM5", firmware=BenchFirmware())
    b = FakePort("COM9", serial_number="ZZ", firmware=BenchFirmware())
    peers = run(transport(a, b, port="COM9").discover(1.0))
    assert [p.peer_ref for p in peers] == ["usb-port:COM9"]
    assert a.opened == 0


def test_garbage_and_lookalike_lines_do_not_identify_a_device():
    for bad in ("AURL I zz", "AURL I 0102", "AURL I " + BenchFirmware().info_message()[:-1].hex(), "AURL Ix"):
        assert U.parse_info(bad) is None
    assert U.parse_info("AURL I " + BenchFirmware().info_message().hex()) is not None


# ----------------------------------------------------------------------------------------------- bench-only rules
def test_only_the_diagnostic_bench_firmware_is_admitted():
    async def go() -> None:
        for diagnostic, expected in ((True, None), (False, "bench_firmware_required")):
            fw = BenchFirmware(diagnostic=diagnostic)
            t = transport(FakePort("COM5", firmware=fw))
            conn = await t.connect("usb-port:COM5", on_disconnect=lambda: None, timeout_s=1)
            if expected is None:
                assert U.is_bench_firmware(await conn.read_info())
            else:
                with pytest.raises(TransportError) as e:
                    await conn.read_info()
                assert e.value.code == expected
            await conn.disconnect()
            assert fw.lines_seen[-1] == "AURL CLOSE"

    run(go())


def test_the_gateway_admits_the_bench_transport_only_with_the_explicit_bench_authorisation(tmp_path):
    async def go() -> None:
        store = make_store(tmp_path / "s")
        ing = IngestionService(store)
        t = transport(FakePort("COM5", firmware=BenchFirmware()))
        with pytest.raises(GatewayRefusedError) as e:
            GatewayService(t, store, ing)
        assert e.value.code == "physical_collection_not_authorised"
        GatewayService(t, store, ing, bench_authorised=True)  # admitted

        class FakeBleakModule:
            BleakError = RuntimeError

        with pytest.raises(GatewayRefusedError):  # physical BLE stays refused, bench setting or not
            GatewayService(BleakTransport(bleak_module=FakeBleakModule()), store, ing, bench_authorised=True)

        class Impostor:  # a transport that claims to be physical without being the bench transport
            kind = t.kind
            bench_usb_serial = "yes"

        with pytest.raises(GatewayRefusedError):
            GatewayService(Impostor(), store, ing, bench_authorised=True)  # type: ignore[arg-type]
        store.close()

    run(go())


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"bench_usb_serial_port": "COM5"}, "bench_usb_serial is not enabled"),
        ({"bench_usb_serial": True}, "needs the encrypted store"),
        ({"bench_usb_serial": True, "storage_enabled": True, "bench_usb_serial_port": "COM 5"}, "port name"),
    ],
)
def test_bench_settings_are_validated(kwargs: dict[str, Any], message: str):
    with pytest.raises(ValueError, match=message):
        Settings(**kwargs)
    assert Settings().bench_usb_serial is False  # off by default


# ----------------------------------------------------------------------------------------------- link lifecycle
def test_fragments_arrive_byte_for_byte_and_console_and_malformed_lines_are_ignored():
    async def go() -> None:
        fw = BenchFirmware()
        port = FakePort("COM5", firmware=fw)
        t = transport(port)
        got: list[bytes] = []
        conn = await t.connect("usb-sn:64E8333F2A10", on_disconnect=lambda: None, timeout_s=1)
        await conn.read_info()
        await conn.start_notifications(got.append)
        fw._send("AURL F zz\nAURL F 0\nrandom console text\nAURL S unknown\n")
        fw.tick(3)
        await until(lambda: len(got) >= len(fw.sent_fragments) >= 4)
        assert got == fw.sent_fragments  # byte for byte, in order: SESSION_START first, then the windows
        assert conn.counters["bad_lines"] == 2  # type: ignore[attr-defined]  # bad hex, odd length: never decoded
        assert conn.counters["console_lines"] >= 2  # type: ignore[attr-defined]  # console and evidence text
        assert conn.mtu == 247
        await conn.stop_notifications()
        await conn.disconnect()

    run(go())


def test_unplugging_reports_a_lost_link_once():
    async def go() -> None:
        fw = BenchFirmware()
        port = FakePort("COM5", firmware=fw)
        lost = threading.Event()
        calls: list[int] = []
        t = transport(port)
        conn = await t.connect("usb-port:COM5", on_disconnect=lambda: (calls.append(1), lost.set()), timeout_s=1)
        await conn.read_info()
        await conn.start_notifications(lambda _f: None)
        port.present = False
        await asyncio.to_thread(lost.wait, 3)
        await asyncio.sleep(0.3)
        assert calls == [1]
        assert not conn.is_connected
        with pytest.raises(TransportError):
            await t.connect("usb-sn:64E8333F2A10", on_disconnect=lambda: None, timeout_s=1)  # not plugged in
        port.present = True
        conn2 = await t.connect("usb-sn:64E8333F2A10", on_disconnect=lambda: None, timeout_s=1)  # plugged back
        await conn2.read_info()
        await conn2.disconnect()

    run(go())


def test_a_device_restart_or_a_silent_device_is_a_lost_link(monkeypatch):
    monkeypatch.setattr(U, "KEEPALIVE_S", 0.1)
    monkeypatch.setattr(U, "DEVICE_SILENCE_S", 0.6)

    async def go() -> None:
        fw = BenchFirmware(boot_id=0x11111111)
        lost = threading.Event()
        t = transport(FakePort("COM5", firmware=fw))
        conn = await t.connect("usb-port:COM5", on_disconnect=lost.set, timeout_s=1)
        await conn.read_info()
        fw.reboot(0x22222222)  # restarted behind the open port: the next keep-alive answer has a new boot id
        assert await asyncio.to_thread(lost.wait, 3)

        fw2 = BenchFirmware()
        lost2 = threading.Event()
        t2 = transport(FakePort("COM5", firmware=fw2))
        conn2 = await t2.connect("usb-port:COM5", on_disconnect=lost2.set, timeout_s=1)
        await conn2.read_info()
        fw2.silent = True
        assert await asyncio.to_thread(lost2.wait, 3)
        del conn, conn2

    run(go())


def test_the_link_needs_the_open_acknowledgement():
    async def go() -> None:
        t = transport(FakePort("COM5", firmware=None))  # an Espressif port that never answers
        with pytest.raises(TransportError) as e:
            await t.connect("usb-port:COM5", on_disconnect=lambda: None, timeout_s=1)
        assert e.value.code == "connect_failed"

    run(go())


# ----------------------------------------------------------------------------------------------- into storage
class BenchRig:
    """Store + ingestion + the gateway with the bench authorisation, over the bench transport."""

    def __init__(self, root: Any, t: U.UsbSerialBenchTransport) -> None:
        self.root, self.t = root, t

    async def __aenter__(self) -> BenchRig:
        self.store = make_store(self.root)
        self.ing = IngestionService(self.store, IngestionConfig(flush_interval_s=0.002, retry_backoff_s=0.001))
        self.ing.start()
        cfg = GatewayConfig(tick_interval_s=0.05, reconnect=FAST, connect_timeout_s=2)
        self.gw = GatewayService(
            self.t, self.store, self.ing, config=cfg, policy=SYNTHETIC_OK, rng=random.Random(1), bench_authorised=True
        )
        self.gw.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.gw.stop(timeout_s=3)
        await self.ing.stop()
        self.store.close()


def _pump(fw: BenchFirmware, stop: threading.Event, every_s: float = 0.05) -> threading.Thread:
    def loop() -> None:
        while not stop.is_set():
            fw.tick(1)
            stop.wait(every_s)

    th = threading.Thread(target=loop, daemon=True)
    th.start()
    return th


def test_records_from_the_cable_are_stored_through_the_gate_and_survive_an_unplug(tmp_path):
    async def go() -> None:
        fw = BenchFirmware()
        port = FakePort("COM5", firmware=fw)
        t = transport(port)
        stop = threading.Event()
        async with BenchRig(tmp_path / "s", t) as r:
            from auralis_backend.devices.discovery import DiscoveryService  # noqa: PLC0415

            ds = DiscoveryService(t)
            tasks: list[asyncio.Task[None]] = []
            ds.start(2, lambda _name, coro: tasks.append(asyncio.ensure_future(coro)) or tasks[-1])
            await asyncio.gather(*tasks)
            [cand] = ds.snapshot().candidates  # admitted by the discovery service, as the API lists it
            worker = await r.gw.add_device(cand.peer_ref)
            await until(lambda: worker.link.state is ConnectionState.STREAMING)
            _pump(fw, stop)
            rd = r.store.reader
            await until(lambda: rd().record_counts(origins=DEVICE_ORIGINS).get("inference", 0) >= 5)
            [conn] = rd().connections(worker.ref.device_id)
            assert conn["verdict"] == "compatible"
            counts = rd().record_counts(origins=frozenset({DataOrigin.DEVICE_SYNTHETIC}))
            assert counts["inference"] >= 5  # SYNTHETIC-flagged fixture data: never stored as device_live
            assert rd().record_counts(origins=frozenset({DataOrigin.DEVICE_LIVE})) == {}
            assert counts.get("device_status", 0) >= 1  # the diagnostic build's status records pass the status rules
            port.present = False  # unplugged
            await until(lambda: worker.link.state is not ConnectionState.STREAMING)
            await asyncio.sleep(0.3)
            port.present = True  # plugged back: the gateway's reconnection policy takes the link again
            await until(lambda: worker.link.state is ConnectionState.STREAMING, timeout=10)
            before = rd().record_counts(origins=DEVICE_ORIGINS)["inference"]
            await until(lambda: rd().record_counts(origins=DEVICE_ORIGINS)["inference"] > before + 2)
            assert len(rd().connections(worker.ref.device_id)) >= 2
            assert "COM5" not in repr(r.gw.status())  # the port name is never reported
            stop.set()

    run(go())


def test_diagnostic_records_without_the_synthetic_flag_are_device_live(tmp_path):
    async def go() -> None:
        fw = BenchFirmware(synthetic=False)
        t = transport(FakePort("COM5", firmware=fw))
        stop = threading.Event()
        async with BenchRig(tmp_path / "s", t) as r:
            worker = await r.gw.add_device("usb-port:COM5")
            await until(lambda: worker.link.state is ConnectionState.STREAMING)
            _pump(fw, stop)
            only_live = frozenset({DataOrigin.DEVICE_LIVE})
            await until(lambda: r.store.reader().record_counts(origins=only_live).get("inference", 0) >= 3)
            [conn] = r.store.reader().connections(worker.ref.device_id)
            assert "diagnostic_build" in conn["compatibility_json"]  # the diagnostic build is recorded as such
            stop.set()

    run(go())


@pytest.mark.skipif(os.name != "posix", reason="pseudo-terminals are POSIX")
def test_real_pyserial_over_a_pseudo_terminal(tmp_path):
    pytest.importorskip("serial")

    async def go() -> None:
        fw = BenchFirmware()
        dev = PtyDevice(fw)
        stop = threading.Event()
        try:
            t = U.UsbSerialBenchTransport(dev.path)
            async with BenchRig(tmp_path / "s", t) as r:
                [peer] = await t.discover(1.0)
                assert peer.peer_ref == f"usb-port:{dev.path}"
                worker = await r.gw.add_device(peer.peer_ref)
                await until(lambda: worker.link.state is ConnectionState.STREAMING)
                _pump(fw, stop)
                await until(lambda: r.store.reader().record_counts(origins=DEVICE_ORIGINS).get("inference", 0) >= 3)
                stop.set()
        finally:
            stop.set()
            dev.close()

    run(go())


# ------------------------------------------------------------------------- port management and disconnection (API)
def test_the_port_list_reads_the_os_list_and_reports_each_ports_last_probe():
    auralis = FakePort("COM5", firmware=BenchFirmware())
    silent = FakePort("COM6", serial_number="AA", firmware=None)
    other = FakePort("COM7", vid=0x2341, serial_number="BB", firmware=BenchFirmware())
    busy = FakePort("COM8", serial_number="CC", firmware=BenchFirmware(), busy=True)
    t = transport(auralis, silent, other, busy)
    before = t.ports()
    assert [p["device"] for p in before] == ["COM5", "COM6", "COM8", "COM7"]  # Espressif first
    assert all(p["last_probe"] is None and not p["in_use_by_gateway"] for p in before)
    assert sum(p.opened for p in (auralis, silent, other, busy)) == 0  # listing opens nothing
    run(t.discover(1.0))
    outcome = {p["device"]: (p["last_probe"] or {}).get("outcome") for p in t.ports()}
    assert outcome == {"COM5": "auralis", "COM6": "not_auralis", "COM7": None, "COM8": "busy"}
    assert {p["device"]: p["espressif"] for p in t.ports()} == {"COM5": True, "COM6": True, "COM7": False, "COM8": True}


def test_selecting_a_port_restricts_discovery_and_names_are_validated():
    a = FakePort("COM5", firmware=BenchFirmware())
    b = FakePort("COM9", serial_number="ZZ", firmware=BenchFirmware())
    t = transport(a, b)
    t.select_port("COM9")
    assert [p.peer_ref for p in run(t.discover(1.0))] == ["usb-port:COM9"]
    assert a.opened == 0
    assert [p["device"] for p in t.ports() if p["selected"]] == ["COM9"]
    t.select_port(None)
    assert len(run(t.discover(1.0))) == 2
    for bad in ("", "COM 5", "COM5\n", "x" * 65):
        with pytest.raises(ValueError, match="port name"):
            t.select_port(bad)


def test_a_port_held_for_a_connection_is_not_probed_again():
    async def go() -> None:
        fw = BenchFirmware()
        port = FakePort("COM5", firmware=fw)
        t = transport(port)
        conn = await t.connect("usb-port:COM5", on_disconnect=lambda: None, timeout_s=2)
        assert [p["in_use_by_gateway"] for p in t.ports()] == [True]
        opened = port.opened
        assert await t.discover(1.0) == []  # the gateway already manages it: a second open would disturb the link
        assert port.opened == opened
        await conn.disconnect()
        assert [p["in_use_by_gateway"] for p in t.ports()] == [False]

    run(go())


def _bench_app(tmp_path: Any, t: U.UsbSerialBenchTransport, **settings: Any) -> Any:
    from _devices import device_client  # noqa: PLC0415

    return device_client(tmp_path / "s", t, bench_usb_serial=True, ble_allow_synthetic_device_data=True, **settings)


def test_the_bench_port_operations_are_served_only_in_bench_mode_and_by_scope(tmp_path):
    from _auth import bearer, enrol  # noqa: PLC0415
    from _devices import device_client  # noqa: PLC0415

    t = transport(FakePort("COM5", firmware=BenchFirmware()), FakePort("COM7", vid=0x2341, serial_number="BB"))
    with _bench_app(tmp_path, t) as c:
        reader = enrol(c, "Reader", scopes=["read"])
        writer = enrol(c, "Writer")
        r = c.get("/api/v1/bench/usb/ports", headers=bearer(reader))
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["enabled"] is True
        assert body["selected_port"] is None
        assert [p["device"] for p in body["ports"]] == ["COM5", "COM7"]
        assert c.put("/api/v1/bench/usb/port", json={"port": "COM5"}, headers=bearer(reader)).status_code == 403
        r = c.put("/api/v1/bench/usb/port", json={"port": "COM5"}, headers=bearer(writer))
        assert r.status_code == 200, r.text
        assert r.json()["selected_port"] == "COM5"
        r = c.put("/api/v1/bench/usb/port", json={"port": "COM99"}, headers=bearer(writer))
        assert (r.status_code, r.json()["error"]["code"]) == (404, "not_found")
        assert c.put("/api/v1/bench/usb/port", json={"port": "COM 5"}, headers=bearer(writer)).status_code == 404
        assert c.put("/api/v1/bench/usb/port", json={"port": ""}, headers=bearer(writer)).status_code == 422
        assert c.get("/api/v1/bench/usb/ports").status_code == 401
    with device_client(tmp_path / "plain") as c:  # not in bench mode
        s = enrol(c, "Writer")
        body = c.get("/api/v1/bench/usb/ports", headers=bearer(s)).json()
        assert body["enabled"] is False
        assert body["ports"] == []
        r = c.put("/api/v1/bench/usb/port", json={"port": "COM5"}, headers=bearer(s))
        assert (r.status_code, r.json()["error"]["code"]) == (409, "conflict")
        assert c.put("/api/v1/bench/usb/port", json={"port": None}, headers=bearer(s)).status_code == 200


def test_disconnect_stops_the_connection_until_a_connection_is_requested_again(tmp_path):
    from _auth import bearer, enrol  # noqa: PLC0415
    from _devices import register, state, wait_for  # noqa: PLC0415

    fw = BenchFirmware()
    t = transport(FakePort("COM5", firmware=fw))
    stop = threading.Event()
    _pump(fw, stop)
    try:
        with _bench_app(tmp_path, t) as c:
            s = enrol(c, "Writer")
            device = register(c, s)
            dev = device["device_id"]
            wait_for(lambda: state(c, s, dev) == "streaming", timeout=10)
            r = c.post(f"/api/v1/devices/{dev}/disconnection", headers=bearer(s))
            assert r.status_code == 200, r.text
            assert r.json()["accepted"] is True
            wait_for(lambda: state(c, s, dev) == "disconnected", timeout=5)
            assert [
                p["in_use_by_gateway"] for p in c.get("/api/v1/bench/usb/ports", headers=bearer(s)).json()["ports"]
            ] == [False]
            time.sleep(0.6)  # nothing reconnects by itself
            assert state(c, s, dev) == "disconnected"
            assert c.post(f"/api/v1/devices/{dev}/disconnection", headers=bearer(s)).status_code == 200  # idempotent
            r = c.post(f"/api/v1/devices/{dev}/connection-attempts", headers=bearer(s))
            assert (r.status_code, r.json()["accepted"]) == (202, True)  # no cooldown after a deliberate disconnect
            wait_for(lambda: state(c, s, dev) == "streaming", timeout=10)
            reader = enrol(c, "Reader", scopes=["read"])
            assert c.post(f"/api/v1/devices/{dev}/disconnection", headers=bearer(reader)).status_code == 403
            unknown = "dev_" + "0" * 24
            assert c.post(f"/api/v1/devices/{unknown}/disconnection", headers=bearer(s)).status_code == 404
    finally:
        stop.set()


# ------------------------------------------------------------------------------------ bench raw-sample line
RAW_OK = (
    "AURL R ms=5000 ir=51200 ir_min=50500 ir_max=65535 ir_n=4 node_v=1.2345 ref_v=3.2901 raw_us=1.0012 "
    "eda_us=0.9876 eda_inv=4 eda_n=1 temp_c=25.31 supply_v=3.291 motion_g=0.9988 motion_n=2"
)


def test_a_raw_line_is_parsed_exactly_or_refused():
    v = U.parse_raw(RAW_OK)  # the line the firmware's host test prints (serial_link_tests raw_line_carries_the_copies)
    assert v is not None
    assert (v["ir"], v["ir_max"], v["eda_inv"], v["temp_c"], v["motion_n"]) == (51200, 65535, 4, 25.31, 2)
    assert (v["hr_bpm"], v["hr_n"]) == (None, 0)  # firmware from before the beat rate
    beat = " hr_bpm=72.0 hr_q=0.95 hr_n=36"
    w = U.parse_raw(RAW_OK + beat)
    assert w is not None
    assert (w["hr_bpm"], w["hr_q"], w["hr_n"]) == (72.0, 0.95, 36)
    none = U.parse_raw(RAW_OK + " hr_bpm=nan hr_q=nan hr_n=0")
    assert none is not None
    assert none["hr_bpm"] is None
    for cut in (" hr_bpm=72.0", " hr_bpm=72.0 hr_q=0.95", beat.replace("72.0", "900"), beat.replace("0.95", "2.0")):
        assert U.parse_raw(RAW_OK + cut) is None, cut
    nan = U.parse_raw(RAW_OK.replace("node_v=1.2345", "node_v=nan").replace("temp_c=25.31", "temp_c=nan"))
    assert nan is not None
    assert nan["node_v"] is None
    assert nan["temp_c"] is None
    for bad in (
        RAW_OK.replace("ir=51200", "ir=70000"),  # out of the 16-bit range
        RAW_OK.replace(" motion_n=2", ""),  # a key missing
        RAW_OK.replace("ir=51200 ir_min", "ir_min=1 ir=51200 ir_min"),  # order and count
        RAW_OK.replace("temp_c=25.31", "temp_c=inf"),
        RAW_OK.replace("temp_c=25.31", "temp_c=999"),
        RAW_OK.replace("eda_inv=4", "eda_inv=zz"),
        RAW_OK + " extra=1",
        "AURL R",
        "AURL R " + "x" * 400,
    ):
        assert U.parse_raw(bad) is None, bad


def test_raw_lines_are_kept_in_memory_only_and_never_reach_the_gate():
    async def go() -> None:
        fw = BenchFirmware()
        port = FakePort("COM5", firmware=fw)
        t = transport(port)
        conn = await t.connect("usb-port:COM5", on_disconnect=lambda: None, timeout_s=2)
        await conn.read_info()
        got: list[bytes] = []
        await conn.start_notifications(got.append)
        for _ in range(3):
            fw.tick(1)  # one raw-sample line per tick here (the firmware sends one a second)
        await until(lambda: len(t.raw_samples()[3]) >= 3)
        port_name, connected, synthetic, samples = t.raw_samples()
        assert (port_name, connected, synthetic) == ("COM5", True, True)
        assert all(s["ir_n"] == 100 and s["eda_n"] == 4 for s in samples)
        assert not any(b"AURL R" in f for f in got)  # only fragments go to the gate
        assert conn.counters["raw_lines"] >= 3
        fw._send("AURL R ms=1 ir=99999\n")  # malformed: counted, not kept
        await until(lambda: conn.counters["bad_lines"] >= 1)
        assert len(t.raw_samples()[3]) == conn.counters["raw_lines"]
        await conn.disconnect()
        assert t.raw_samples()[1] is False

    run(go())


def test_raw_samples_are_served_by_scope_and_only_in_bench_mode(tmp_path):
    from _auth import bearer, enrol  # noqa: PLC0415
    from _devices import device_client, register, state, wait_for  # noqa: PLC0415

    fw = BenchFirmware()
    t = transport(FakePort("COM5", firmware=fw))
    stop = threading.Event()
    _pump(fw, stop)
    try:
        with _bench_app(tmp_path, t) as c:
            reader = enrol(c, "Reader", scopes=["read"])
            writer = enrol(c, "Writer")
            assert c.get("/api/v1/bench/usb/raw", headers=bearer(reader)).json()["samples"] == []
            dev = register(c, writer)["device_id"]
            wait_for(lambda: state(c, writer, dev) == "streaming", timeout=10)
            wait_for(lambda: len(c.get("/api/v1/bench/usb/raw", headers=bearer(reader)).json()["samples"]) >= 2)
            body = c.get("/api/v1/bench/usb/raw", headers=bearer(reader)).json()
            assert (body["enabled"], body["connected"], body["synthetic"], body["port"]) == (True, True, True, "COM5")
            s0 = body["samples"][-1]
            assert s0["ir_samples"] == 100
            assert s0["motion_g"] is not None
            assert c.get("/api/v1/bench/usb/raw").status_code == 401
            store = c.app.state.runtime.telemetry.store  # type: ignore[attr-defined]
            assert not any("ir_samples" in repr(r) for r in store.reader().record_counts(origins=DEVICE_ORIGINS))
    finally:
        stop.set()
    with device_client(tmp_path / "plain") as c:
        s = enrol(c, "Reader", scopes=["read"])
        body = c.get("/api/v1/bench/usb/raw", headers=bearer(s)).json()
        assert (body["enabled"], body["samples"]) == (False, [])
