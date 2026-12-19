"""The physical BLE adapter (gateway/bleak_adapter.py) against a substitute bleak module: discovery filtering,
GATT profile reading, error translation to stable transport codes, and the lazy library import."""

from __future__ import annotations

import asyncio
import builtins
from typing import Any

import pytest
from auralis_ble import protocol as P

from _fake_bleak import PEER, FakeBleak
from auralis_backend.ble.compatibility import GattProfile, TransportKind
from auralis_backend.gateway import bleak_adapter
from auralis_backend.gateway.bleak_adapter import BleakTransport
from auralis_backend.gateway.transport import TransportError


def run(coro: Any) -> Any:
    return asyncio.run(coro)


async def connected(fake: FakeBleak, on_disconnect: Any = None) -> Any:
    return await BleakTransport(bleak_module=fake).connect(
        PEER, on_disconnect=on_disconnect or (lambda: None), timeout_s=1.0
    )


def test_the_adapter_is_a_physical_transport():
    assert BleakTransport(bleak_module=FakeBleak()).kind is TransportKind.PHYSICAL_BLE


def test_discovery_reports_only_auralis_advertisers_and_never_connects():
    fake = FakeBleak()
    peers = run(BleakTransport(bleak_module=fake).discover(2.0))
    assert [(p.peer_ref, p.name, p.rssi) for p in peers] == [
        (PEER, "AURALIS", -40),
        ("22:33:44:55:66:77", "fallback-name", -60),  # no local name in the advertisement: device name
    ]
    assert fake.client is None


def test_discovery_failure_is_a_transport_error():
    fake = FakeBleak()
    fake.fail["discover"] = FakeBleak.BleakError("adapter off")
    with pytest.raises(TransportError) as e:
        run(BleakTransport(bleak_module=fake).discover(1.0))
    assert e.value.code == "discovery_failed"


def test_connection_reads_the_gatt_profile_and_info():
    async def go():
        fake = FakeBleak()
        conn = await connected(fake)
        assert conn.is_connected
        assert fake.client.timeout == 1.0
        assert conn.mtu == 185
        assert await conn.gatt_profile() == GattProfile.documented()
        assert await conn.read_info() == fake.wearable.info_value()
        got: list[bytes] = []
        await conn.start_notifications(got.append)
        assert got
        assert all(isinstance(b, bytes) for b in got)
        await conn.stop_notifications()
        await conn.stop_notifications()  # only once on the wire
        assert fake.client.stopped == 1
        await conn.disconnect()
        assert not conn.is_connected

    run(go())


def test_mtu_falls_back_to_the_protocol_minimum():
    async def go():
        fake = FakeBleak()
        fake.mtu_size = None
        conn = await connected(fake)
        assert conn.mtu == P.ATT_MTU_MIN

    run(go())


def test_the_disconnect_callback_is_forwarded():
    async def go():
        calls: list[int] = []
        fake = FakeBleak()
        await connected(fake, lambda: calls.append(1))
        fake.client.drop_link()
        assert calls == [1]

    run(go())


@pytest.mark.parametrize(
    ("op", "exc", "code"),
    [
        ("connect", FakeBleak.BleakError("refused"), "connect_failed"),
        ("connect", OSError("radio"), "connect_failed"),
        ("connect", TimeoutError(), "connect_timeout"),
    ],
)
def test_connection_failures_are_translated(op, exc, code):
    fake = FakeBleak()
    fake.fail[op] = exc
    with pytest.raises(TransportError) as e:
        run(connected(fake))
    assert e.value.code == code


def test_a_hanging_connection_attempt_is_bounded():
    async def go():
        fake = FakeBleak()
        fake.hang_connect = True
        with pytest.raises(TransportError) as e:
            await BleakTransport(bleak_module=fake).connect(PEER, on_disconnect=lambda: None, timeout_s=0.05)
        assert e.value.code == "connect_timeout"

    run(go())


def test_cancellation_is_never_translated_into_a_transport_error():
    """A gateway stop cancels a pending connection attempt or scan: the cancellation must propagate as such (a
    translated error would be treated as a failed attempt and retried)."""

    async def go():
        fake = FakeBleak()
        fake.hang_connect = True
        task = asyncio.ensure_future(
            BleakTransport(bleak_module=fake).connect(PEER, on_disconnect=lambda: None, timeout_s=30.0)
        )
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        fake.fail["discover"] = asyncio.CancelledError()
        with pytest.raises(asyncio.CancelledError):
            await BleakTransport(bleak_module=fake).discover(1.0)

    run(go())


@pytest.mark.parametrize(
    ("op", "code"),
    [
        ("read", "info_read_failed"),
        ("start_notify", "subscribe_failed"),
        ("stop_notify", "unsubscribe_failed"),
        ("disconnect", "disconnect_failed"),
    ],
)
def test_operation_failures_are_translated(op, code):
    async def go():
        fake = FakeBleak()
        conn = await connected(fake)
        if op == "stop_notify":
            await conn.start_notifications(lambda _b: None)
        fake.fail[op] = FakeBleak.BleakError("gatt error")
        call = {
            "read": conn.read_info,
            "start_notify": lambda: conn.start_notifications(lambda _b: None),
            "stop_notify": conn.stop_notifications,
            "disconnect": conn.disconnect,
        }[op]
        with pytest.raises(TransportError) as e:
            await call()
        assert e.value.code == code
        assert isinstance(e.value.__cause__, FakeBleak.BleakError)

    run(go())


def test_unexpected_exceptions_are_not_masked():
    """Only the library's and the OS's transport errors are translated; a defect propagates unchanged."""

    async def go():
        fake = FakeBleak()
        conn = await connected(fake)
        fake.fail["read"] = KeyError("defect")
        with pytest.raises(KeyError):
            await conn.read_info()

    run(go())


def test_stop_notifications_is_skipped_when_the_link_is_gone():
    async def go():
        fake = FakeBleak()
        conn = await connected(fake)
        await conn.start_notifications(lambda _b: None)
        fake.client.drop_link()
        await conn.stop_notifications()
        assert fake.client.stopped == 0

    run(go())


def test_a_missing_library_is_a_stable_error(monkeypatch):
    real_import = builtins.__import__

    def no_bleak(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "bleak" or name.startswith("bleak."):
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(bleak_adapter.importlib, "import_module", no_bleak)
    with pytest.raises(TransportError) as e:
        BleakTransport()
    assert e.value.code == "ble_library_unavailable"


def test_the_library_is_imported_only_when_an_adapter_is_built(monkeypatch):
    loaded: list[str] = []
    fake = FakeBleak()

    def fake_import(name: str) -> Any:
        loaded.append(name)
        return fake

    monkeypatch.setattr(bleak_adapter.importlib, "import_module", fake_import)
    assert loaded == []
    transport = BleakTransport()
    assert loaded == ["bleak"]
    assert transport.kind is TransportKind.PHYSICAL_BLE
