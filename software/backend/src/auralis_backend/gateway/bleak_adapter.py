"""Physical BLE transport over ``bleak`` (the library the reference client uses).

Status: written against bleak 0.22's public API (``BleakScanner.discover(return_adv=True)``, ``BleakClient`` with
``disconnected_callback``, ``services``, ``read_gatt_char``, ``start_notify``/``stop_notify``, ``mtu_size``) and
verified only with a substitute module in the test suite. It has not been run against a device, and it is not
reachable in this release: the gateway service refuses physical transports (``PHYSICAL_COLLECTION_AUTHORISED``).
``bleak`` is not a backend dependency; the import happens only when an adapter is constructed without an injected
module.

The adapter never pairs, never writes the command characteristic and never initiates bonding: an already bonded
device is re-encrypted by the operating system when the encrypted DEVICE_INFO characteristic is read.
"""

from __future__ import annotations

import asyncio
import importlib
from collections.abc import Callable, Iterable
from types import ModuleType
from typing import Any

from auralis_ble import protocol as P

from ..ble.compatibility import GattProfile, TransportKind
from .transport import BleConnection, DiscoveredPeer, TransportError

_GATT_ERRORS = (OSError, asyncio.TimeoutError, RuntimeError, ValueError)


def _load_bleak() -> ModuleType:
    try:
        return importlib.import_module("bleak")
    except ImportError as e:
        raise TransportError("ble_library_unavailable", "the bleak library is not installed") from e


class BleakConnection:
    def __init__(self, client: Any, errors: tuple[type[BaseException], ...]) -> None:
        self._client = client
        self._errors = errors
        self._notifying = False

    @property
    def is_connected(self) -> bool:
        return bool(self._client.is_connected)

    @property
    def mtu(self) -> int:
        return int(getattr(self._client, "mtu_size", 0) or P.ATT_MTU_MIN)

    async def gatt_profile(self) -> GattProfile:
        services = list(self._client.services)
        chars: dict[str, Iterable[str]] = {}
        for service in services:
            for ch in service.characteristics:
                chars[str(ch.uuid)] = [str(p) for p in ch.properties]
        return GattProfile.of([str(s.uuid) for s in services], chars)

    async def read_info(self) -> bytes:
        try:
            return bytes(await self._client.read_gatt_char(P.UUID_INFO))
        except self._errors as e:
            raise TransportError("info_read_failed", "reading DEVICE_INFO failed") from e

    async def start_notifications(self, on_notification: Callable[[bytes], None]) -> None:
        def handler(_sender: Any, data: bytearray) -> None:
            on_notification(bytes(data))

        try:
            await self._client.start_notify(P.UUID_DATA, handler)
        except self._errors as e:
            raise TransportError("subscribe_failed", "subscribing to DATA notifications failed") from e
        self._notifying = True

    async def stop_notifications(self) -> None:
        if self._notifying and self._client.is_connected:
            self._notifying = False
            try:
                await self._client.stop_notify(P.UUID_DATA)
            except self._errors as e:
                raise TransportError("unsubscribe_failed", "stopping DATA notifications failed") from e

    async def disconnect(self) -> None:
        try:
            await self._client.disconnect()
        except self._errors as e:
            raise TransportError("disconnect_failed", "disconnecting failed") from e


class BleakTransport:
    """``bleak_module`` replaces the library (tests); by default bleak is imported on construction."""

    def __init__(self, bleak_module: ModuleType | Any | None = None) -> None:
        self._bleak = bleak_module if bleak_module is not None else _load_bleak()
        #: bleak raises BleakError (exported by the package) besides OS and timeout errors.
        self._errors: tuple[type[BaseException], ...] = (*_GATT_ERRORS, self._bleak.BleakError)

    @property
    def kind(self) -> TransportKind:
        return TransportKind.PHYSICAL_BLE

    async def discover(self, timeout_s: float) -> list[DiscoveredPeer]:
        try:
            found = await self._bleak.BleakScanner.discover(timeout=timeout_s, return_adv=True)
        except self._errors as e:
            raise TransportError("discovery_failed", "scanning failed") from e
        out = []
        for device, adv in found.values():
            uuids = [str(u).lower() for u in (adv.service_uuids or [])]
            if P.UUID_SERVICE in uuids:
                out.append(DiscoveredPeer(str(device.address), adv.local_name or device.name, adv.rssi))
        return out

    async def connect(self, peer_ref: str, *, on_disconnect: Callable[[], None], timeout_s: float) -> BleConnection:
        client = self._bleak.BleakClient(
            peer_ref, disconnected_callback=lambda _client: on_disconnect(), timeout=timeout_s
        )
        try:
            await asyncio.wait_for(client.connect(), timeout_s)
        except TimeoutError as e:
            raise TransportError("connect_timeout", "the connection attempt timed out") from e
        except self._errors as e:
            raise TransportError("connect_failed", "the connection attempt failed") from e
        return BleakConnection(client, self._errors)
