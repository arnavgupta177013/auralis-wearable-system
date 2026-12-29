"""Synthetic wearable and scripted transport for gateway, ingestion and persistence tests.

Every value here is synthetic: message bodies come from the protocol's golden vectors with patched sequence
numbers and device times; nothing is derived from a participant recording. Messages carry the SYNTHETIC flag and
travel over a ``SIMULATED`` transport, so everything they produce is stored with origin ``simulated``.

``SyntheticWearable`` behaves like the firmware where the gateway can observe it: DEVICE_INFO on the info
characteristic, SESSION_START first on every subscription (with the sequence numbers and missed counts since the
last session), inference windows every ``step_s`` of device time, status and link diagnostics periodically, and
no buffering: what is produced while no session is open is counted as missed, never re-sent.

``ScriptedTransport`` implements the gateway's ``BleTransport`` protocol over such wearables, with fault injection
(connect failures, info read failure, subscription failure, link loss, malformed and duplicated fragments,
notifications from a foreign thread, stale callbacks after a disconnect).
"""

from __future__ import annotations

import asyncio
import struct
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from auralis_ble import protocol as P

import _wire as W
from auralis_backend.ble.compatibility import GattProfile, TransportKind
from auralis_backend.gateway.transport import DiscoveredPeer, TransportError

SYN = P.F_SYNTHETIC
EVENT_T_OFFSET = 12


def event_button_body(seq: int, t_ms: int) -> bytes:
    b = bytearray(W.golden_body("event_button_press"))
    struct.pack_into("<I", b, 0, seq)
    struct.pack_into("<I", b, EVENT_T_OFFSET, t_ms)
    return bytes(b)


@dataclass
class SyntheticWearable:
    """Device-side state of one synthetic wearable. Device time is advanced explicitly (``advance``)."""

    info: W.Info = field(default_factory=W.Info)
    step_ms: int = 5000
    status_every: int = 2  # windows per status
    diag_every: int = 6  # windows per link diagnostics
    event_every: int = 0  # windows per button event (0: none)
    withheld_every: int = 0  # every n-th window is withheld (0: none)
    t_ms: int = 1000
    next_inference_seq: int = 0
    next_event_seq: int = 0
    session_counter: int = 0
    inference_missed: int = 0
    events_missed: int = 0
    disconnected_at: int | None = None
    produced_windows: int = 0
    att_mtu: int = 185
    tx_seq: int = 0
    subscribed: bool = False
    link_encrypted: bool = True  # what COMM_DIAG reports

    # ---------------------------------------------------------------------------------------- framing
    def _frags(self, type_: int, body: bytes, *, flags: int = SYN) -> list[bytes]:
        msg = P.build_message(type_, body, self.t_ms & 0xFFFFFFFF, flags, self.info.minor)
        out = P.build_fragments(msg, self.tx_seq, self.att_mtu)
        self.tx_seq = (self.tx_seq + 1) & 0xFFFF
        return out

    def info_value(self) -> bytes:
        return self.info.message(t_ms=self.t_ms & 0xFFFFFFFF, flags=SYN)

    # ---------------------------------------------------------------------------------------- session
    def subscribe(self) -> list[bytes]:
        """A new session: SESSION_START with what happened since the previous one."""
        self.subscribed = True
        self.tx_seq = 0
        self.session_counter = (self.session_counter + 1) & 0xFFFF
        first = self.session_counter == 1
        body = W.session_start_body(
            session_id=self.session_counter,
            first_session=first,
            next_event_seq=self.next_event_seq,
            next_inference_seq=self.next_inference_seq,
            disconnected_ms=None if first else max(0, self.t_ms - (self.disconnected_at or self.t_ms)),
            events_missed=self.events_missed,
            inference_missed=self.inference_missed,
        )
        self.inference_missed = self.events_missed = 0
        return self._frags(P.T_SESSION_START, body)

    def unsubscribe(self) -> None:
        if self.subscribed:
            self.subscribed = False
            self.disconnected_at = self.t_ms

    def reboot(self, boot_id: int) -> None:
        """A device reset: new boot identifier, counters restart, the session ends."""
        self.unsubscribe()
        self.info = self.info.with_(boot_id=boot_id)
        self.next_inference_seq = self.next_event_seq = 0
        self.session_counter = 0
        self.inference_missed = self.events_missed = 0
        self.t_ms = 1000
        self.disconnected_at = None

    # ---------------------------------------------------------------------------------------- output
    def advance(self, windows: int = 1) -> list[bytes]:
        """Advance device time by ``windows`` inference steps; return the fragments sent (none without a session:
        the firmware does not buffer)."""
        out: list[bytes] = []
        for _ in range(windows):
            self.t_ms += self.step_ms
            seq = self.next_inference_seq
            self.next_inference_seq += 1
            self.produced_windows += 1
            withheld = self.withheld_every and seq % self.withheld_every == self.withheld_every - 1
            body = (
                W.withheld_body(seq=seq, window_end_ms=self.t_ms & 0xFFFFFFFF)
                if withheld
                else W.inference_body(seq=seq, window_end_ms=self.t_ms & 0xFFFFFFFF)
            )
            event = self.event_every and seq % self.event_every == self.event_every - 1
            if event:
                eseq = self.next_event_seq
                self.next_event_seq += 1
            if not self.subscribed:
                self.inference_missed += 1
                if event:
                    self.events_missed += 1
                continue
            out += self._frags(P.T_INFERENCE, body)
            if event:
                out += self._frags(P.T_EVENT, event_button_body(eseq, self.t_ms & 0xFFFFFFFF))
            if self.status_every and seq % self.status_every == self.status_every - 1:
                out += self._frags(P.T_DEVICE_STATUS, W.status_body())
            if self.diag_every and seq % self.diag_every == self.diag_every - 1:
                out += self._frags(P.T_COMM_DIAG, W.comm_diag_body(mtu=self.att_mtu, encrypted=self.link_encrypted))
        return out

    def comm_diag(self) -> list[bytes]:
        return self._frags(P.T_COMM_DIAG, W.comm_diag_body(mtu=self.att_mtu, encrypted=self.link_encrypted))

    def malformed(self) -> list[bytes]:
        """A frame with a corrupted body CRC (rejected by the gate as a protocol error)."""
        frags = self._frags(P.T_INFERENCE, W.inference_body(seq=self.next_inference_seq))
        last = bytearray(frags[-1])
        last[-1] ^= 0xFF
        frags[-1] = bytes(last)
        return frags


@dataclass
class Faults:
    connect_failures: int = 0  # the next n connection attempts fail
    connect_hang: bool = False  # connection attempts never complete (timeout path)
    info_failures: int = 0
    subscribe_failures: int = 0
    gatt: GattProfile | None = None  # a different GATT profile (e.g. missing service)
    gatt_failures: int = 0  # GATT discovery raises
    disconnect_from_thread: bool = False  # the link-loss notice arrives on another thread
    foreign_thread: bool = False  # deliver notifications from another thread
    duplicate_fragments: bool = False


class SyntheticConnection:
    def __init__(self, transport: ScriptedTransport, peer_ref: str, on_disconnect: Callable[[], None]) -> None:
        self.t = transport
        self.peer_ref = peer_ref
        self.wearable = transport.wearables[peer_ref]
        self.faults = transport.faults.setdefault(peer_ref, Faults())
        self._on_disconnect = on_disconnect
        self._sink: Callable[[bytes], None] | None = None
        self.connected = True
        self.stale_sinks: list[Callable[[bytes], None]] = []

    @property
    def is_connected(self) -> bool:
        return self.connected

    @property
    def mtu(self) -> int:
        return self.wearable.att_mtu

    async def gatt_profile(self) -> GattProfile:
        if self.faults.gatt_failures:
            self.faults.gatt_failures -= 1
            raise TransportError("gatt_discovery_failed", "synthetic GATT discovery failure")
        return self.faults.gatt or GattProfile.documented()

    async def read_info(self) -> bytes:
        if self.faults.info_failures:
            self.faults.info_failures -= 1
            raise TransportError("info_read_failed", "synthetic info read failure")
        return self.wearable.info_value()

    async def start_notifications(self, on_notification: Callable[[bytes], None]) -> None:
        if self.faults.subscribe_failures:
            self.faults.subscribe_failures -= 1
            raise TransportError("subscribe_failed", "synthetic subscription failure")
        self._sink = on_notification
        self.t.active[self.peer_ref] = self
        self.deliver(self.wearable.subscribe())

    async def stop_notifications(self) -> None:
        if self._sink is not None:
            self.stale_sinks.append(self._sink)
        self._sink = None

    async def disconnect(self) -> None:
        self._end(notify=False)

    def _end(self, *, notify: bool) -> None:
        if not self.connected:
            return
        self.connected = False
        self.wearable.unsubscribe()
        if self.t.active.get(self.peer_ref) is self:
            del self.t.active[self.peer_ref]
        if notify:
            if self.faults.disconnect_from_thread:
                th = threading.Thread(target=self._on_disconnect)
                th.start()
                th.join()
            else:
                self._on_disconnect()

    def deliver(self, frags: list[bytes]) -> None:
        sink = self._sink
        if sink is None or not self.connected:
            return
        seq = [f for frag in frags for f in ((frag, frag) if self.faults.duplicate_fragments else (frag,))]
        if self.faults.foreign_thread:
            th = threading.Thread(target=lambda: [sink(f) for f in seq])
            th.start()
            th.join()
        else:
            for f in seq:
                sink(f)

    def drop_link(self) -> None:
        """The radio link is lost (the device notices too)."""
        self._end(notify=True)


class ScriptedTransport:
    """A ``BleTransport`` over synthetic wearables (``TransportKind.SIMULATED``)."""

    def __init__(self) -> None:
        self.wearables: dict[str, SyntheticWearable] = {}
        self.faults: dict[str, Faults] = {}
        self.active: dict[str, SyntheticConnection] = {}
        self.connects = 0
        self.connections: list[SyntheticConnection] = []

    @property
    def kind(self) -> TransportKind:
        return TransportKind.SIMULATED

    def add(self, peer_ref: str, wearable: SyntheticWearable | None = None, **faults: Any) -> SyntheticWearable:
        w = wearable or SyntheticWearable()
        self.wearables[peer_ref] = w
        self.faults[peer_ref] = Faults(**faults)
        return w

    async def discover(self, timeout_s: float) -> list[DiscoveredPeer]:
        return [DiscoveredPeer(ref, "AURALIS-SYN", -50) for ref in self.wearables]

    async def connect(
        self, peer_ref: str, *, on_disconnect: Callable[[], None], timeout_s: float
    ) -> SyntheticConnection:
        self.connects += 1
        if peer_ref not in self.wearables:
            raise TransportError("connect_failed", "no such synthetic peer")
        f = self.faults[peer_ref]
        if f.connect_hang:
            await asyncio.sleep(timeout_s)
            raise TransportError("connect_timeout", "synthetic connection timeout")
        if f.connect_failures:
            f.connect_failures -= 1
            raise TransportError("connect_failed", "synthetic connection failure")
        conn = SyntheticConnection(self, peer_ref, on_disconnect)
        self.connections.append(conn)
        return conn

    # ------------------------------------------------------------------------------- test drivers
    def emit(self, peer_ref: str, windows: int = 1) -> int:
        """Advance a wearable; deliver to its connection if one is subscribed. Returns fragments delivered."""
        frags = self.wearables[peer_ref].advance(windows)
        conn = self.active.get(peer_ref)
        if conn is not None:
            conn.deliver(frags)
        return len(frags)

    def send(self, peer_ref: str, frags: list[bytes]) -> None:
        conn = self.active.get(peer_ref)
        if conn is not None:
            conn.deliver(frags)
