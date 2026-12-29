"""The operational BLE gateway: device workers that drive a transport through the admission gate into ingestion.

One worker per explicitly added device (an allow-list: discovery only reports peers, it never connects). Each
connection follows the documented sequence on every connection, through ``DeviceLink``::

    connecting -> link up + GATT discovery -> DEVICE_INFO read -> compatibility -> notifications -> SESSION_START
    -> streaming ... -> disconnect -> bounded reconnect (never for an incompatible device)

* **Non-blocking callbacks.** The transport's notification callback only appends to a bounded per-connection
  queue (thread-safe). Overflow does not block the transport: the worker closes the connection deliberately
  (``gateway_backpressure``) and records a ``gateway_ingestion_loss`` gap, because dropped fragments break the
  stream and the device restates what it missed at the next SESSION_START.
* **No cross-connection contamination.** Each connection has an epoch token; callbacks carrying an older token
  are dropped and counted. The gate itself discards reassembly and admission state at every disconnect.
* **Backpressure.** Every gate step becomes one ``IngestEnvelope`` submitted with ``await`` (the ingestion queue
  is bounded), so a slow store slows the worker, and the bounded notification queue turns that into a deliberate
  disconnect rather than unbounded memory.
* **Restored history.** A worker's ``DeviceLink`` is restored from the store (boot history, last compatible
  identity) before its first connection, so a gateway restart does not forget reused boot identifiers.
* **Consent.** A device is connected only while the user consents to local storage, and everything its worker records
  carries that consent (``DeviceRef.storage_grant``). It is the consent in force when the connection was asked for
  (``add_device``): one that is given while the attempt waits does not authorise it. A withdrawal stops every worker
  (``request_stop_all``), also one that waits for its turn to connect or whose connection is just opening; a later
  consent starts none: connecting a device again is a decision of its own.
* **Deterministic cleanup.** Stop notifications, disconnect, drain what was received before the disconnect
  through the gate, then record the closed connection. Every await on the transport is time-limited.

Physical collection is not authorised in this release: ``GatewayService`` refuses a physical transport (as
``ble.commands`` refuses actuator commands). Only synthetic transports run, with one bench exception: the USB serial
bench transport (``gateway.usb_serial_bench``), and only when the gateway is built with the explicit bench
authorisation (the ``bench_usb_serial`` setting). That transport admits only the diagnostic bench firmware; physical
BLE stays refused whatever the setting.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Final

from ..ble.compatibility import CompatibilityPolicy, TransportKind
from ..ble.gate import DeviceLink, GateLimits, GateResult, RejectionReason
from ..ble.mapping import identity_from_device_info, to_device_info
from ..ble.reconnect import ReconnectPolicy
from ..domain.application import ConsentPurpose
from ..domain.common import DataOrigin
from ..domain.sessions import ConnectionState, DataGap, GapKind
from ..ingestion.metrics import Counters
from ..ingestion.service import IngestionService, IngestionStoppedError
from ..observability import OperationalEvent, log_event
from ..persistence.batches import ConnectionEvent, DeviceRef, IngestEnvelope
from ..persistence.consent import Admission
from ..persistence.store import TelemetryStore, new_id
from .transport import BleConnection, BleTransport, DiscoveredPeer, TransportError

_log = logging.getLogger("auralis_backend.gateway")

#: Physical discovery, pairing, connection and collection are not authorised in this release. Changing this is a
#: code change with its own review, not a configuration switch.
PHYSICAL_COLLECTION_AUTHORISED: Final = False

GATEWAY_COUNTERS: Final = (
    "connect_attempts",
    "connect_failures",
    "connections_opened",
    "connections_compatible",
    "connections_incompatible",
    "connections_faulted",
    "gatt_discovery_failures",
    "info_read_failures",
    "subscribe_failures",
    "disconnects",
    "deliberate_disconnects",
    "reconnects_scheduled",
    "reconnects_abandoned",
    "notifications_received",
    "callback_overflows",
    "callbacks_after_close",
    "stale_callbacks",
    "records_admitted",
    "records_rejected",
    "gaps_detected",
    "envelopes_submitted",
    "envelopes_unsubmitted",
    "worker_failures",
    "workers_cancelled",
    "withdrawals_unfinished",
    "devices_refused_stopping",
    *(f"rejected_{r.value}" for r in RejectionReason),
)


#: Gate deadlines are seconds long; a shorter tick would be under the event loop's timer resolution on Windows
#: (about 16 ms), where such timers fire at once and the worker would spin.
MIN_TICK_INTERVAL_S: Final = 0.05


class GatewayRefusedError(RuntimeError):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code


class GatewayState(StrEnum):
    STOPPED = "stopped"
    RUNNING = "running"
    STOPPING = "stopping"


@dataclass(frozen=True)
class GatewayConfig:
    connect_timeout_s: float = 15.0
    info_read_timeout_s: float = 10.0
    transport_op_timeout_s: float = 5.0
    tick_interval_s: float = 0.5
    notification_queue_capacity: int = 256
    #: Design limit of simultaneously managed wearables (backend-architecture.md, "Resource limits").
    max_devices: int = 4
    max_pending_connects: int = 4
    reconnect: ReconnectPolicy = field(default_factory=ReconnectPolicy)
    local_utc_offset_minutes: int | None = None

    def __post_init__(self) -> None:
        if min(self.notification_queue_capacity, self.max_devices, self.max_pending_connects) < 1:
            raise ValueError("gateway limits must be positive")
        if (
            min(self.connect_timeout_s, self.info_read_timeout_s, self.transport_op_timeout_s, self.tick_interval_s)
            <= 0
        ):
            raise ValueError("gateway timeouts must be positive")
        if self.tick_interval_s < MIN_TICK_INTERVAL_S:
            raise ValueError("gateway tick interval is below the event loop's timer resolution")


class _Handoff:
    """Bounded hand-off of transport callbacks from a foreign thread to the event loop.

    ``loop.call_soon_threadsafe`` per notification would queue one loop callback per notification, without bound,
    while the loop is stalled. Here a foreign thread appends under a lock and schedules a drain only when none is
    outstanding: at most one scheduled callback per worker and at most ``capacity`` buffered notifications.
    ``_scheduled`` means exactly "a scheduled drain has not run yet": only that callback (``_scheduled_drain``)
    clears it. The loop thread empties the buffer synchronously with ``drain`` (to keep order with a notification
    it delivers itself), which leaves an outstanding callback outstanding: it later runs and finds the buffer
    empty or holding newer notifications, so no second callback is scheduled meanwhile.

    A notification that does not fit is dropped and counted per connection token; the drain reports it
    (``on_overflow``) after delivering, in order, what was kept. A callback after the loop has closed is counted
    (``on_closed``), never raised into the transport's thread."""

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        capacity: int,
        deliver: Callable[[int, bytes, float], None],
        on_overflow: Callable[[int, int], None],
        on_closed: Callable[[], None],
    ) -> None:
        self._loop = loop
        self._capacity = capacity
        self._deliver = deliver
        self._on_overflow = on_overflow
        self._on_closed = on_closed
        self._lock = threading.Lock()
        self._items: deque[tuple[int, bytes, float]] = deque()
        self._dropped: dict[int, int] = {}
        self._scheduled = False

    def put(self, token: int, data: bytes, arrived: float) -> None:
        """Any thread. ``arrived``: the gateway's monotonic instant at which the transport delivered ``data``."""
        with self._lock:
            if len(self._items) < self._capacity:
                self._items.append((token, data, arrived))
            else:
                self._dropped[token] = self._dropped.get(token, 0) + 1
            if self._scheduled:
                return
            self._scheduled = True
        if not self.call(self._scheduled_drain):
            with self._lock:
                self._scheduled = False  # nothing will drain: count every later callback too

    def call(self, fn: Callable[[], None]) -> bool:
        """Run ``fn`` on the loop, from any thread. Once the loop is closed this is counted, never raised into the
        caller's thread, and returns False."""
        try:
            self._loop.call_soon_threadsafe(fn)
        except RuntimeError:  # the loop is closed: nothing can receive it any more
            self._on_closed()
            return False
        return True

    def _scheduled_drain(self) -> None:
        """Loop thread, as the scheduled callback: from now on a foreign thread must schedule a new one."""
        with self._lock:
            self._scheduled = False
        self.drain()

    def drain(self) -> None:
        """Loop thread: deliver what was handed over, in order, then report what was dropped. Called directly, it
        leaves an outstanding scheduled callback outstanding (see the class docstring)."""
        with self._lock:
            items, self._items = self._items, deque()
            dropped, self._dropped = self._dropped, {}
        for token, data, arrived in items:
            self._deliver(token, data, arrived)
        for token, n in dropped.items():
            self._on_overflow(token, n)


class _Stop(Exception):  # noqa: N818 - control flow inside a worker, never escapes it
    """The gateway is stopping."""


class DeviceWorker:
    """Owns one peer: its ``DeviceLink``, its connections and its reconnect schedule."""

    def __init__(self, gw: GatewayService, slot: str, peer_ref: str, ref: DeviceRef, link: DeviceLink) -> None:
        self.gw = gw
        self.slot = slot
        self.peer_ref = peer_ref
        self.ref = ref
        self.link = link
        self.epoch = 0
        self.attempt = 0
        self.last_cause: str | None = None
        self.finished_reason: str | None = None
        #: (notification, monotonic arrival instant on the gateway's clock).
        self._queue: asyncio.Queue[tuple[bytes, float]] = asyncio.Queue(maxsize=gw.config.notification_queue_capacity)
        self._handoff = _Handoff(
            gw.loop, gw.config.notification_queue_capacity, self._offer, self._dropped, self._after_close
        )
        self._overflowed = False
        #: Monotonic arrival of the first input fed while the gate may hold records (compatibility checking): a
        #: record the gate releases later was received no later than this. None when nothing can be held.
        self._held_since: float | None = None
        self._link_lost = asyncio.Event()
        self._has_data = asyncio.Event()
        self.stop_event = asyncio.Event()
        self.stop_cause = "gateway_shutdown"
        self._task: asyncio.Task[None] | None = None
        self._conn: BleConnection | None = None

    # ------------------------------------------------------------------------------- callbacks
    def _notification_sink(self, token: int) -> Callable[[bytes], None]:
        def sink(data: bytes) -> None:
            arrived = self.gw.monotonic()  # the receipt instant, before any queueing in the gateway
            if threading.get_ident() == self.gw.loop_thread:
                self._handoff.drain()  # anything a foreign thread handed over first: order is kept
                self._offer(token, data, arrived)
            else:
                self._handoff.put(token, data, arrived)

        return sink

    def _offer(self, token: int, data: bytes, arrived: float) -> None:
        if token != self.epoch:
            self.gw.counters.add("stale_callbacks")
            return
        self.gw.counters.add("notifications_received")
        try:
            self._queue.put_nowait((data, arrived))
            self._has_data.set()
        except asyncio.QueueFull:
            self._overflow()

    def _dropped(self, token: int, n: int) -> None:
        """Notifications the hand-off could not buffer (the loop was stalled)."""
        if token != self.epoch:
            self.gw.counters.add("stale_callbacks", n)
            return
        self.gw.counters.add("notifications_received", n)
        self._overflow()

    def _overflow(self) -> None:
        """Notifications were lost: count it once per connection and drop the link, so the loss is measured."""
        if not self._overflowed:
            self._overflowed = True
            self.gw.counters.add("callback_overflows")
            log_event(_log, OperationalEvent.BLE_CALLBACK_OVERFLOW, level=logging.WARNING, device=self.slot)
        self._link_lost.set()

    def _after_close(self) -> None:
        self.gw.counters.add("callbacks_after_close")

    def _disconnect_sink(self, token: int) -> Callable[[], None]:
        def sink() -> None:
            if threading.get_ident() == self.gw.loop_thread:
                self._lost(token)
            else:
                self._handoff.call(lambda: self._lost(token))  # rare: one per connection

        return sink

    def _lost(self, token: int) -> None:
        if token != self.epoch:
            self.gw.counters.add("stale_callbacks")
            return
        self._link_lost.set()

    def request_stop(self, cause: str) -> None:
        if not self.stop_event.is_set():
            self.stop_cause = cause
            self.stop_event.set()

    async def _wait_or_stop(self, delay_s: float) -> None:
        try:
            await asyncio.wait_for(self.stop_event.wait(), delay_s)
        except TimeoutError:
            return
        raise _Stop

    # -------------------------------------------------------------------------------- emission
    def _now_ms(self) -> int:
        return int(self.gw.monotonic() * 1000)

    def _gap_origin(self) -> DataOrigin:
        report = self.link.compatibility
        if report is not None and report.data_origin is not None:
            return report.data_origin
        return DataOrigin.SIMULATED if self.ref.transport_kind is TransportKind.SIMULATED else DataOrigin.DEVICE_LIVE

    def _receipt(self, arrived: float) -> float:
        """The receipt instant of what the gate admits for input that arrived at ``arrived``: never later than the
        first input fed while the gate could hold records, because held records are released with later input."""
        if self.link.state is ConnectionState.COMPATIBILITY_CHECKING and self._held_since is None:
            self._held_since = arrived
        return arrived if self._held_since is None else min(arrived, self._held_since)

    def _gate_input_done(self) -> None:
        """After a gate step: once nothing can be held any more, later records carry their own arrival."""
        if self.link.state is not ConnectionState.COMPATIBILITY_CHECKING:
            self._held_since = None

    async def _feed(self, data: bytes, arrived: float) -> None:
        received = self._receipt(arrived)
        r = self.link.notification(data, self._now_ms())
        self._gate_input_done()
        await self._emit(r, received_mono=received)

    async def _emit(
        self,
        r: GateResult,
        events: tuple[ConnectionEvent, ...] = (),
        extra_gaps: tuple[DataGap, ...] = (),
        *,
        received_mono: float | None = None,
    ) -> None:
        """``received_mono``: the gateway's monotonic receipt instant of the records in ``r`` (process-local, never
        stored); None when no trustworthy instant exists (a deadline step), which keeps their values stale."""
        c = self.gw.counters
        c.add("records_admitted", len(r.admitted))
        c.add("records_rejected", len(r.rejections))
        for rej in r.rejections:
            c.add(f"rejected_{rej.reason.value}")
        gaps = tuple(r.gaps) + extra_gaps
        c.add("gaps_detected", len(gaps))
        if not (r.admitted or gaps or events):
            return
        identity = self.link.assessed_identity()
        report = self.link.compatibility
        env = IngestEnvelope(
            self.ref,
            self._gap_origin(),
            records=tuple(r.admitted),
            gaps=tuple((new_id("gap"), g) for g in gaps),
            events=events,
            boot=self.link.boot_snapshot(),
            identity=to_device_info(identity)
            if identity is not None and report is not None and report.verdict == "compatible"
            else None,
            local_utc_offset_minutes=self.gw.config.local_utc_offset_minutes,
            received_mono=received_mono,
        )
        try:
            await self.gw.ingestion.submit(env)
        except IngestionStoppedError:
            c.add("envelopes_unsubmitted")
            return
        c.add("envelopes_submitted")

    def _event(self, kind: Any, connection_id: str, **kw: Any) -> ConnectionEvent:
        return ConnectionEvent(kind, connection_id, self.gw.utc_now(), **kw)

    # ------------------------------------------------------------------------------------- run
    async def run(self) -> None:
        try:
            while True:
                incompatible = await self._connect_once()
                if incompatible:
                    self.finished_reason = "incompatible"
                    return
                if self.stop_event.is_set():
                    self.finished_reason = self.stop_cause
                    return
                self.attempt += 1
                delay = self.gw.config.reconnect.delay_s(self.attempt, self.gw.rng)
                if delay is None:
                    # The link is already disconnected (between attempts); abandoning changes no gate state.
                    self.gw.counters.add("reconnects_abandoned")
                    log_event(_log, OperationalEvent.BLE_RECONNECT_ABANDONED, level=logging.WARNING, device=self.slot)
                    self.finished_reason = "reconnect_abandoned"
                    return
                await self._emit(self.link.reconnect_scheduled())
                self.gw.counters.add("reconnects_scheduled")
                log_event(
                    _log,
                    OperationalEvent.BLE_RECONNECT_SCHEDULED,
                    device=self.slot,
                    attempt=self.attempt,
                    delay_s=round(delay, 3),
                )
                await self._wait_or_stop(delay)
        except _Stop:
            self.finished_reason = self.stop_cause
        except Exception:  # noqa: BLE001 - a defect must not pass silently, nor take the other workers down
            self.gw.counters.add("worker_failures")
            self.finished_reason = "worker_failed"
            log_event(_log, OperationalEvent.TASK_FAILED, level=logging.ERROR, exc_info=True, task=self.slot)

    async def _connect_once(self) -> bool:
        """One connection attempt and, if it succeeds, the connection's life. True when the device is
        incompatible (no automatic reconnection)."""
        if self.stop_event.is_set():
            raise _Stop
        await self._emit(self.link.connecting())
        self.gw.counters.add("connect_attempts")
        log_event(_log, OperationalEvent.BLE_CONNECTION_ATTEMPT, device=self.slot, attempt=self.attempt)
        self.epoch += 1
        token = self.epoch
        self._overflowed = False
        self._link_lost.clear()
        conn: BleConnection | None = None
        try:
            async with self.gw.connect_slots:
                if not self.stop_event.is_set():  # it may have been asked to stop while it waited for its turn
                    conn = await self.gw.transport.connect(
                        self.peer_ref,
                        on_disconnect=self._disconnect_sink(token),
                        timeout_s=self.gw.config.connect_timeout_s,
                    )
        except (TransportError, TimeoutError, OSError) as e:
            self.gw.counters.add("connect_failures")
            self.last_cause = getattr(e, "code", "connect_failed")
            await self._emit(self.link.disconnected("connection attempt failed"))
            return False
        if conn is None:
            await self._emit(self.link.disconnected(self.stop_cause))
            return False
        self._conn = conn
        self.gw.counters.add("connections_opened")
        try:
            return await self._connected(conn, token)
        finally:
            self._conn = None

    async def _connected(self, conn: BleConnection, token: int) -> bool:
        cause = "link_lost"
        connection_id: str | None = None
        self._held_since = None  # a new connection holds nothing yet
        try:
            if self.stop_event.is_set():  # while the connection was being opened: nothing is asked of the device
                cause = self.stop_cause
                return False
            try:
                gatt = await self._bounded(conn.gatt_profile(), self.gw.config.transport_op_timeout_s)
            except (TransportError, TimeoutError):
                self.gw.counters.add("gatt_discovery_failures")
                cause = "gatt_discovery_failed"
                return False
            r = self.link.connected(self._now_ms(), gatt)
            if self.link.conn is None:  # connected() always opens one; a gate defect is contained by _run
                raise RuntimeError("the gate opened no connection")
            connection_id = self.link.conn.connection_id
            await self._emit(r, (self._event("opened", connection_id),))
            if self.link.state is not ConnectionState.INCOMPATIBLE:
                try:
                    raw = await self._bounded(conn.read_info(), self.gw.config.info_read_timeout_s)
                except (TransportError, TimeoutError):
                    self.gw.counters.add("info_read_failures")
                    cause = "info_read_failed"
                    return False
                received = self._receipt(self.gw.monotonic())
                r = self.link.info_characteristic(raw, self._now_ms())
                self._gate_input_done()
            else:
                received = None
            report = self.link.compatibility
            await self._emit(
                r, (self._event("assessed", connection_id, report=report),) if report else (), received_mono=received
            )
            if self.link.state is ConnectionState.INCOMPATIBLE:
                self.gw.counters.add("connections_incompatible")
                log_event(_log, OperationalEvent.BLE_COMPATIBILITY_REJECTED, level=logging.WARNING, device=self.slot)
                cause = "incompatible"
                return True
            self.gw.counters.add("connections_compatible")
            log_event(_log, OperationalEvent.BLE_COMPATIBILITY_ASSESSED, device=self.slot)
            try:
                await self._bounded(
                    conn.start_notifications(self._notification_sink(token)), self.gw.config.transport_op_timeout_s
                )
            except (TransportError, TimeoutError):
                self.gw.counters.add("subscribe_failures")
                cause = "subscribe_failed"
                return False
            self.attempt = 0
            cause = await self._stream()
            return False
        finally:
            await self._close(conn, token, connection_id, cause)

    async def _stream(self) -> str:
        """Feed notifications and deadlines into the gate until the link ends; return the close cause."""
        interval = self.gw.config.tick_interval_s
        next_tick = self.gw.monotonic() + interval
        streaming_logged = False
        while True:
            if self.stop_event.is_set():
                return self.stop_cause
            if self._overflowed:
                return "gateway_backpressure"
            if self._link_lost.is_set() and self._queue.empty():
                return "link_lost"
            if self.link.state is ConnectionState.FAULTED:
                self.gw.counters.add("connections_faulted")
                fault = self.link.conn.fault if self.link.conn else None
                log_event(_log, OperationalEvent.BLE_SESSION_FAULTED, level=logging.WARNING, device=self.slot)
                return f"faulted_{fault.value}" if fault is not None else "faulted"
            if not streaming_logged and self.link.state is ConnectionState.STREAMING:
                streaming_logged = True
                log_event(_log, OperationalEvent.BLE_SESSION_STREAMING, device=self.slot)
            try:
                data, arrived = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                now = self.gw.monotonic()
                # A wait that ends without input is the deadline, whatever the clock reads: the event loop fires
                # timers up to one clock resolution early (about 16 ms on Windows), and re-checking the clock
                # here would spin until it ticks over, starving the writer thread of the interpreter lock.
                if now >= next_tick or not await self._wait_for_input(next_tick - now):
                    next_tick = self.gw.monotonic() + interval
                    await self._emit(self.link.tick(self._now_ms()))
                continue
            await self._feed(data, arrived)

    async def _wait_for_input(self, timeout_s: float) -> bool:
        """Sleep until a notification, the end of the link, a stop request or the next deadline. True when
        something other than the deadline ended the wait."""
        self._has_data.clear()
        if not self._queue.empty():
            return True
        events = (self._has_data, self._link_lost, self.stop_event)
        waits = [asyncio.ensure_future(e.wait()) for e in events]
        try:
            await asyncio.wait(waits, timeout=timeout_s, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for f in waits:
                f.cancel()
        return any(e.is_set() for e in events) or not self._queue.empty()

    async def _bounded(self, aw: Any, timeout_s: float) -> Any:
        return await asyncio.wait_for(aw, timeout_s)

    async def _close(self, conn: BleConnection, token: int, connection_id: str | None, cause: str) -> None:
        deliberate = cause not in ("link_lost",)
        if deliberate:
            self.gw.counters.add("deliberate_disconnects")
        with contextlib.suppress(TransportError, TimeoutError, OSError):
            await self._bounded(conn.stop_notifications(), self.gw.config.transport_op_timeout_s)
        with contextlib.suppress(TransportError, TimeoutError, OSError):
            await self._bounded(conn.disconnect(), self.gw.config.transport_op_timeout_s)
        # Later callbacks of this connection are stale from here on.
        if self.epoch == token:
            self.epoch += 1
        # What arrived before the link ended still goes through the gate (unless the queue overflowed: then the
        # stream has a hole and the remainder cannot be trusted to reassemble; it is discarded and accounted).
        extra: tuple[DataGap, ...] = ()
        if self._overflowed:
            extra = (self._overflow_gap(connection_id),)
            self._drain()
        else:
            while not self._queue.empty():
                await self._feed(*self._queue.get_nowait())
        r = self.link.disconnected(cause)
        self.last_cause = cause
        self.gw.counters.add("disconnects")
        log_event(_log, OperationalEvent.BLE_DISCONNECTED, device=self.slot, cause=cause)
        events = (self._event("closed", connection_id, cause=cause),) if connection_id else ()
        await self._emit(r, events, extra)

    def _drain(self) -> None:
        while not self._queue.empty():
            self._queue.get_nowait()

    def _overflow_gap(self, connection_id: str | None) -> DataGap:
        identity = self.link.assessed_identity()
        snap = self.link.boot_snapshot()
        return DataGap(
            kind=GapKind.GATEWAY_INGESTION_LOSS,
            boot_id=identity.boot_id if identity is not None else None,
            boot_generation=snap.generation if snap is not None else None,
            connection_id=connection_id,
            records_missing=None,
            detected_at=self.gw.utc_now(),
            detail="notifications dropped because the gateway could not keep up; the connection was closed",
        )

    def status(self) -> dict[str, Any]:
        return {
            "slot": self.slot,
            "device_id": self.ref.device_id,
            "transport": self.ref.transport_kind.value,
            "state": self.link.state.value,
            "reconnect_attempt": self.attempt,
            "last_cause": self.last_cause,
            "finished": self.finished_reason,
            "pending_notifications": self._queue.qsize(),
        }


class GatewayService:
    def __init__(
        self,
        transport: BleTransport,
        store: TelemetryStore,
        ingestion: IngestionService,
        *,
        config: GatewayConfig | None = None,
        policy: CompatibilityPolicy | None = None,
        limits: GateLimits | None = None,
        rng: random.Random | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        utc_now: Callable[[], datetime] = lambda: datetime.now(UTC),
        bench_authorised: bool = False,
    ) -> None:
        # The bench exception needs both: the explicit bench setting, and a transport that declares itself the USB
        # serial bench transport (a class constant of that transport; no other transport carries it).
        bench = bench_authorised and getattr(transport, "bench_usb_serial", False) is True
        if transport.kind is TransportKind.PHYSICAL_BLE and not PHYSICAL_COLLECTION_AUTHORISED and not bench:
            raise GatewayRefusedError(
                "physical_collection_not_authorised", "physical BLE collection is not authorised in this release"
            )
        self.wired_bench = bench
        self.transport = transport
        self.store = store
        self.ingestion = ingestion
        self.config = config or GatewayConfig()
        self.policy = policy
        self.limits = limits
        self.rng = rng or secrets.SystemRandom()  # reconnect jitter
        self.monotonic = monotonic
        self.utc_now = utc_now
        self.counters = Counters(GATEWAY_COUNTERS)
        self.state = GatewayState.STOPPED
        self.workers: dict[str, DeviceWorker] = {}
        self._slots = 0
        self.connect_slots = asyncio.Semaphore(self.config.max_pending_connects)
        self.loop: asyncio.AbstractEventLoop = asyncio.get_running_loop()
        self.loop_thread = threading.get_ident()

    def start(self) -> None:
        if self.state is not GatewayState.STOPPED:
            raise RuntimeError("gateway already started")
        self.state = GatewayState.RUNNING
        log_event(_log, OperationalEvent.GATEWAY_STARTED, transport=self.transport.kind.value)

    async def discover(self, timeout_s: float = 8.0) -> list[DiscoveredPeer]:
        """Report advertisers of the AURALIS service. Never connects."""
        return await self.transport.discover(timeout_s)

    async def add_device(self, peer_ref: str, *, admitted: Admission | None = None) -> DeviceWorker:
        """Allow one peer and start its worker (explicit selection). ``admitted``: what the caller's operation was
        admitted under, if it began before this call."""
        grant = (admitted or self.store.consent.admit(ConsentPurpose.LOCAL_STORAGE)).grant
        if self.state is not GatewayState.RUNNING:
            raise GatewayRefusedError("gateway_not_running", "the gateway is not running")
        if peer_ref in self.workers:
            raise GatewayRefusedError("device_already_added", "the device is already managed")
        if len(self.workers) >= self.config.max_devices:
            raise GatewayRefusedError("device_limit_reached", "the gateway manages the maximum number of devices")
        reg = await self.ingestion.call_writer(self.store.ensure_device, self.transport.kind, peer_ref)
        if reg.revoked:
            # Checked against the store itself (not a caller's cache): a revoked device is never connected again.
            raise GatewayRefusedError("device_revoked", "the device is revoked")
        if reg.reauthorisation_required:
            # A registration a restore brought back is not connected until an operator registers the device again.
            raise GatewayRefusedError("reauthorisation_required", "the device must be registered again after a restore")
        if reg.ref.storage_grant != grant or not self.store.consent.permits(ConsentPurpose.LOCAL_STORAGE, grant):
            # Nothing the device sends could be stored, or only under a consent given after the connection was asked
            # for. Asked here, not on the writer thread: a withdrawal that began while the registration was read is
            # seen, and nothing else runs from here to the worker's creation.
            raise GatewayRefusedError("storage_consent_required", "the user has not consented to local storage")
        if not self._running():
            # stop() began while the registration was read: a worker started now would outlive the shutdown.
            self.counters.add("devices_refused_stopping")
            raise GatewayRefusedError("gateway_not_running", "the gateway is not running")
        if peer_ref in self.workers:  # added by a concurrent caller while the registration was read
            raise GatewayRefusedError("device_already_added", "the device is already managed")
        if len(self.workers) >= self.config.max_devices:
            raise GatewayRefusedError("device_limit_reached", "the gateway manages the maximum number of devices")
        link = DeviceLink(
            peer_ref,
            transport=self.transport.kind,
            policy=self.policy,
            limits=self.limits,
            wired_bench=self.wired_bench,
            utc_now=self.utc_now,
        )
        if reg.boots or reg.last_identity is not None:
            link.restore(
                last_compatible_identity=None
                if reg.last_identity is None
                else identity_from_device_info(reg.last_identity),
                boots=reg.boots,
            )
        self._slots += 1
        worker = DeviceWorker(self, f"device-{self._slots}", peer_ref, reg.ref, link)
        self.workers[peer_ref] = worker
        worker._task = self.loop.create_task(worker.run(), name=f"auralis-gateway-{worker.slot}")
        return worker

    async def remove_device(self, peer_ref: str, *, timeout_s: float = 10.0, cause: str = "device_removed") -> bool:
        """Close the device's connection (recorded with ``cause``) and stop its worker. True when the worker ended
        by itself within ``timeout_s`` (or there was none); False when it had to be cancelled or is still running.

        The worker stays in ``workers`` until its task has ended, so an unfinished withdrawal remains visible (its
        state, ``status()``, shutdown accounting) and a second worker for the same peer is refused meanwhile. It is
        forgotten when its task ends, also when the caller is cancelled while waiting."""
        worker = self.workers.get(peer_ref)
        if worker is None:
            return True
        worker.request_stop(cause)
        task = worker._task
        if task is None or task.done():
            self._forget(peer_ref, worker)
            return True
        task.add_done_callback(lambda _t: self._forget(peer_ref, worker))
        unfinished = await self._join([worker], timeout_s)
        if task.done():
            self._forget(peer_ref, worker)
        if unfinished:
            self.counters.add("withdrawals_unfinished")
        return not unfinished

    def request_stop_all(self, cause: str) -> None:
        """Ask every worker to close its connection; returns at once."""
        for worker in self.workers.values():
            worker.request_stop(cause)

    async def withdraw_all(self, cause: str, *, timeout_s: float) -> list[str]:
        """Close every connection and stop every worker, like ``remove_device`` for each of them at the same time.
        Returns the peers whose worker did not end by itself in time."""
        peers = list(self.workers)
        ended = await asyncio.gather(*(self.remove_device(p, timeout_s=timeout_s, cause=cause) for p in peers))
        return [p for p, clean in zip(peers, ended, strict=True) if not clean]

    def _running(self) -> bool:
        return self.state is GatewayState.RUNNING

    def _forget(self, peer_ref: str, worker: DeviceWorker) -> None:
        if self.workers.get(peer_ref) is worker:
            del self.workers[peer_ref]

    async def _join(self, workers: list[DeviceWorker], timeout_s: float) -> list[DeviceWorker]:
        """Wait for the workers' tasks; cancel those still running after ``timeout_s`` and wait once more, bounded.
        Returns the workers that did not end by themselves (cancelled, or still running after the cancellation)."""
        running = {w._task: w for w in workers if w._task is not None and not w._task.done()}
        if not running:
            return []
        _, pending = await asyncio.wait(running, timeout=timeout_s)
        for t in pending:
            t.cancel()
        if pending:
            self.counters.add("workers_cancelled", len(pending))
            await asyncio.wait(pending, timeout=timeout_s)
        return [running[t] for t in pending]

    async def stop(self, *, timeout_s: float = 10.0) -> list[str]:
        """Close every connection (recorded with cause ``gateway_shutdown``) and stop the workers. Returns the slots
        of workers that did not end by themselves (cancelled, or still running): an empty list is a clean stop.
        No device is added once the stop has begun."""
        if self.state is GatewayState.STOPPED:
            return self._running_slots()
        self.state = GatewayState.STOPPING
        for w in self.workers.values():
            w.request_stop("gateway_shutdown")
        unfinished = {w.slot for w in await self._join(list(self.workers.values()), timeout_s)}
        unfinished.update(self._running_slots())
        self.state = GatewayState.STOPPED
        log_event(
            _log,
            OperationalEvent.GATEWAY_STOPPED,
            logging.WARNING if unfinished else logging.INFO,
            unfinished=sorted(unfinished),
        )
        return sorted(unfinished)

    def _running_slots(self) -> list[str]:
        return sorted(w.slot for w in self.workers.values() if w._task is not None and not w._task.done())

    def status(self) -> dict[str, Any]:
        return {
            "state": self.state.value,
            "transport": self.transport.kind.value,
            "devices": [w.status() for w in self.workers.values()],
            "counters": self.counters.snapshot(),
        }
