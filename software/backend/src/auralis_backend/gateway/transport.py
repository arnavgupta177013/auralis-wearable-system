"""The transport boundary of the gateway: what a BLE stack must provide, independent of the library behind it.

The gateway service drives every transport through these protocols, so the physical adapter (``bleak_adapter``)
and the synthetic transports used by tests and the demonstration are interchangeable. A transport delivers raw
bytes only; framing, reassembly, admission and decoding stay in the gate (``ble.gate.DeviceLink``).

Threading: a transport may call ``on_notification`` and ``on_disconnect`` from any thread. The gateway makes both
callbacks non-blocking and thread-safe, and ignores calls that belong to an earlier connection.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from ..ble.compatibility import GattProfile, TransportKind


class TransportError(RuntimeError):
    """A transport operation failed. ``code`` is stable; the message never contains addresses or payloads."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code


@dataclass(frozen=True)
class DiscoveredPeer:
    """An advertiser that exposes the AURALIS service. ``peer_ref`` is the transport's identifier; it is shown to
    the local user to choose a device and stored only inside the encrypted database, never logged."""

    peer_ref: str
    name: str | None
    rssi: int | None


class BleConnection(Protocol):
    @property
    def is_connected(self) -> bool: ...

    @property
    def mtu(self) -> int: ...

    async def gatt_profile(self) -> GattProfile: ...

    async def read_info(self) -> bytes: ...

    async def start_notifications(self, on_notification: Callable[[bytes], None]) -> None: ...

    async def stop_notifications(self) -> None: ...

    async def disconnect(self) -> None: ...


class BleTransport(Protocol):
    @property
    def kind(self) -> TransportKind: ...

    async def discover(self, timeout_s: float) -> list[DiscoveredPeer]: ...

    async def connect(self, peer_ref: str, *, on_disconnect: Callable[[], None], timeout_s: float) -> BleConnection: ...
