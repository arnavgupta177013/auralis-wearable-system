"""A substitute for the ``bleak`` package (0.22 public API) driving a synthetic wearable, for adapter tests.

Only the names the adapter uses exist: ``BleakError``, ``BleakScanner.discover(timeout, return_adv=True)`` and
``BleakClient(address, disconnected_callback, timeout=...)`` with ``connect``, ``services``, ``mtu_size``,
``read_gatt_char``, ``start_notify``, ``stop_notify``, ``disconnect`` and ``is_connected``. Each operation can be
made to fail with ``BleakError`` (or another exception) through ``fail``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from auralis_ble import protocol as P

from _synthetic import SyntheticWearable

PEER = "AA:BB:CC:DD:EE:FF"


class BleakError(Exception):
    pass


class _Adv:
    def __init__(self, uuids: list[str], local_name: str | None, rssi: int) -> None:
        self.service_uuids, self.local_name, self.rssi = uuids, local_name, rssi


class _Dev:
    def __init__(self, address: str, name: str | None) -> None:
        self.address, self.name = address, name


class _Char:
    def __init__(self, uuid: str, props: list[str]) -> None:
        self.uuid, self.properties = uuid, props


class _Service:
    def __init__(self, uuid: str, chars: list[_Char]) -> None:
        self.uuid, self.characteristics = uuid, chars


def documented_services() -> list[_Service]:
    return [
        _Service(
            P.UUID_SERVICE.upper(),
            [_Char(P.UUID_INFO, ["read"]), _Char(P.UUID_DATA, ["notify"]), _Char(P.UUID_COMMAND, ["write"])],
        )
    ]


class FakeBleak:
    BleakError = BleakError

    def __init__(self, wearable: SyntheticWearable | None = None) -> None:
        self.wearable = wearable or SyntheticWearable(status_every=0, diag_every=0)
        self.fail: dict[str, BaseException] = {}
        self.hang_connect = False
        self.services = documented_services()
        self.mtu_size: int | None = 185
        self.client: Any = None
        self.scan_result: dict[str, tuple[_Dev, _Adv]] = {
            "a": (_Dev(PEER, "dev"), _Adv([P.UUID_SERVICE.upper()], "AURALIS", -40)),
            "b": (_Dev("11:22:33:44:55:66", None), _Adv(["0000180f-0000-1000-8000-00805f9b34fb"], None, -70)),
            "c": (_Dev("22:33:44:55:66:77", "fallback-name"), _Adv([P.UUID_SERVICE], None, -60)),
            "d": (_Dev("33:44:55:66:77:88", None), _Adv(None, None, -80)),  # type: ignore[arg-type]
        }
        fake = self

        class BleakScanner:
            @staticmethod
            async def discover(*, timeout: float, return_adv: bool) -> dict[str, tuple[_Dev, _Adv]]:
                assert return_adv
                assert timeout > 0
                fake._maybe_fail("discover")
                return fake.scan_result

        class BleakClient:
            def __init__(
                self, address: str, disconnected_callback: Callable[[Any], None] | None = None, timeout: float = 10.0
            ) -> None:
                self.address = address
                self.disconnected_callback = disconnected_callback
                self.timeout = timeout
                self.is_connected = False
                self.handler: Callable[[Any, bytearray], None] | None = None
                self.stopped = 0
                fake.client = self

            @property
            def services(self) -> list[_Service]:
                return fake.services

            @property
            def mtu_size(self) -> int | None:
                return fake.mtu_size

            async def connect(self) -> None:
                if fake.hang_connect:
                    await asyncio.sleep(3600)
                fake._maybe_fail("connect")
                self.is_connected = True

            async def read_gatt_char(self, uuid: str) -> bytearray:
                assert uuid == P.UUID_INFO
                fake._maybe_fail("read")
                return bytearray(fake.wearable.info_value())

            async def start_notify(self, uuid: str, handler: Callable[[Any, bytearray], None]) -> None:
                assert uuid == P.UUID_DATA
                fake._maybe_fail("start_notify")
                self.handler = handler
                for f in fake.wearable.subscribe():
                    handler(None, bytearray(f))

            async def stop_notify(self, uuid: str) -> None:
                assert uuid == P.UUID_DATA
                fake._maybe_fail("stop_notify")
                self.stopped += 1
                self.handler = None

            async def disconnect(self) -> None:
                fake._maybe_fail("disconnect")
                self.is_connected = False
                fake.wearable.unsubscribe()

            def drop_link(self) -> None:
                """The operating system reports the link lost (bleak calls the callback with the client)."""
                self.is_connected = False
                fake.wearable.unsubscribe()
                if self.disconnected_callback is not None:
                    self.disconnected_callback(self)

        self.BleakScanner = BleakScanner
        self.BleakClient = BleakClient

    def _maybe_fail(self, op: str) -> None:
        exc = self.fail.pop(op, None)
        if exc is not None:
            raise exc

    def emit(self, windows: int) -> None:
        for f in self.wearable.advance(windows):
            if self.client is not None and self.client.handler is not None:
                self.client.handler(None, bytearray(f))
