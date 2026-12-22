"""Transport callbacks from a foreign thread (gateway/service.py, ``DeviceWorker``): a BLE backend may deliver
notifications on its own thread. The hand-off to the event loop is bounded however long the loop is stalled: at
most one scheduled loop callback per worker and at most ``notification_queue_capacity`` buffered notifications;
what does not fit is counted and treated as an overflow of the connection that lost it (the link is dropped and
the loss is measured, as for a full notification queue). Order is kept, stale connections are rejected, and a
callback after the loop has closed is counted, never raised into the transport's thread.

The producer is a synthetic thread calling the sink; no transport, no device.
"""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

from auralis_backend.gateway.service import GATEWAY_COUNTERS, DeviceWorker, GatewayConfig
from auralis_backend.ingestion.metrics import Counters

CAPACITY = 8


def _worker(loop: asyncio.AbstractEventLoop) -> DeviceWorker:
    gw = SimpleNamespace(
        loop=loop,
        loop_thread=threading.get_ident(),
        config=GatewayConfig(notification_queue_capacity=CAPACITY),
        counters=Counters(GATEWAY_COUNTERS),
        monotonic=time.monotonic,
    )
    w = DeviceWorker(gw, "device-1", "peer", None, None)  # type: ignore[arg-type]
    w.epoch = 1
    return w


def _from_thread(fn, items) -> None:
    t = threading.Thread(target=lambda: [fn(i) for i in items])
    t.start()
    t.join()


def _queued(w: DeviceWorker) -> list[bytes]:
    out = []
    while not w._queue.empty():
        out.append(w._queue.get_nowait()[0])  # (notification, arrival instant)
    return out


def test_a_stalled_loop_holds_at_most_one_scheduled_callback_and_a_bounded_buffer():
    async def go():
        loop = asyncio.get_running_loop()
        w = _worker(loop)
        sink = w._notification_sink(1)
        before = len(loop._ready)  # type: ignore[attr-defined]
        # The loop is stalled for the whole burst: this coroutine does not yield while the thread produces.
        _from_thread(sink, [i.to_bytes(4, "big") for i in range(10_000)])
        pending = len(loop._ready) - before  # type: ignore[attr-defined]
        assert pending <= 1, f"{pending} callbacks scheduled for one worker while the loop was stalled"
        assert len(w._handoff._items) <= CAPACITY  # the buffered notifications are bounded too
        await asyncio.sleep(0)  # the loop runs again
        await asyncio.sleep(0)
        got = _queued(w)
        assert got == [i.to_bytes(4, "big") for i in range(len(got))]  # in order, the oldest kept
        assert len(got) <= CAPACITY
        c = w.gw.counters.snapshot()
        assert c["callback_overflows"] == 1  # once per connection
        assert c["notifications_received"] == 10_000  # every notification is accounted for, kept or dropped
        assert w._link_lost.is_set()  # the connection that lost data is dropped; the loss is then measured
        assert w._overflowed

    asyncio.run(go())


def test_order_is_kept_when_the_loop_keeps_up():
    async def go():
        w = _worker(asyncio.get_running_loop())
        sink = w._notification_sink(1)
        got: list[bytes] = []
        for chunk in range(20):
            _from_thread(sink, [bytes([chunk, i]) for i in range(CAPACITY // 2)])
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            got += _queued(w)
        assert got == [bytes([c, i]) for c in range(20) for i in range(CAPACITY // 2)]
        assert w.gw.counters.snapshot()["callback_overflows"] == 0
        assert not w._link_lost.is_set()

    asyncio.run(go())


def test_notifications_of_a_connection_that_ended_before_the_loop_ran_are_stale():
    async def go():
        w = _worker(asyncio.get_running_loop())
        old = w._notification_sink(1)
        _from_thread(old, [b"a", b"b"] + [b"x"] * (CAPACITY + 5))  # including an overflow of the old connection
        w.epoch = 2  # the connection was replaced before the loop handled them
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert _queued(w) == []
        c = w.gw.counters.snapshot()
        assert c["stale_callbacks"] >= 2
        assert c["callback_overflows"] == 0  # the old connection's overflow does not drop the new one
        assert not w._link_lost.is_set()

    asyncio.run(go())


def test_a_loop_thread_callback_never_overtakes_buffered_ones():
    async def go():
        w = _worker(asyncio.get_running_loop())
        sink = w._notification_sink(1)
        _from_thread(sink, [b"1", b"2"])
        sink(b"3")  # on the loop thread, before the scheduled hand-off ran
        await asyncio.sleep(0)
        assert _queued(w) == [b"1", b"2", b"3"]

    asyncio.run(go())


def test_callbacks_after_the_loop_closed_are_counted_not_raised():
    loop = asyncio.new_event_loop()
    w = _worker(loop)
    sink, lost = w._notification_sink(1), w._disconnect_sink(1)
    loop.close()
    errors: list[BaseException] = []

    def produce() -> None:
        try:
            sink(b"late")
            sink(b"later")
            lost()
        except BaseException as e:  # noqa: BLE001 - the assertion is that nothing reaches the transport's thread
            errors.append(e)

    t = threading.Thread(target=produce)
    t.start()
    t.join()
    assert errors == []
    assert w.gw.counters.snapshot()["callbacks_after_close"] == 3


def test_a_disconnect_from_a_foreign_thread_reaches_the_loop():
    async def go():
        w = _worker(asyncio.get_running_loop())
        _from_thread(lambda _: w._disconnect_sink(1)(), [None])
        await asyncio.sleep(0)
        assert w._link_lost.is_set()

    asyncio.run(go())


# ======================================================================= foreign and loop-thread callbacks mixed
# A backend may call the sink from its own thread and from the loop thread. The loop-thread path empties the
# hand-off synchronously (to keep order with its own notification); that must not count as the scheduled drain
# having run, or every following foreign notification would schedule another callback while the first is still
# pending: one per pair, without bound, while the loop does not yield.


def _pending(loop: asyncio.AbstractEventLoop, before: int) -> int:
    return len(loop._ready) - before  # type: ignore[attr-defined]


def test_alternating_foreign_and_loop_thread_notifications_keep_one_scheduled_drain():
    async def go():
        loop = asyncio.get_running_loop()
        w = _worker(loop)
        sink = w._notification_sink(1)
        before = len(loop._ready)  # type: ignore[attr-defined]
        got: list[bytes] = []
        for i in range(100):  # the loop never yields inside this loop
            _from_thread(sink, [bytes([0, i])])
            sink(bytes([1, i]))  # loop thread: delivers the foreign one first, then its own
            got += _queued(w)  # consumed, so the notification queue never overflows
            assert _pending(loop, before) <= 1, f"{_pending(loop, before)} drains pending after {i + 1} pairs"
        assert got == [bytes([k, i]) for i in range(100) for k in (0, 1)]  # every notification, in order
        await asyncio.sleep(0)  # the one outstanding drain runs and finds nothing left
        assert _pending(loop, before) == 0
        assert _queued(w) == []
        # It cleared the schedule: the next foreign notification schedules a drain again and is delivered.
        _from_thread(sink, [b"after"])
        assert _pending(loop, before) == 1
        await asyncio.sleep(0)
        assert _queued(w) == [b"after"]
        c = w.gw.counters.snapshot()
        assert c["notifications_received"] == 201
        assert c["callback_overflows"] == 0
        assert not w._link_lost.is_set()

    asyncio.run(go())


def test_a_loop_thread_notification_after_a_foreign_overflow_reports_it_once_and_keeps_one_drain():
    async def go():
        loop = asyncio.get_running_loop()
        w = _worker(loop)
        sink = w._notification_sink(1)
        before = len(loop._ready)  # type: ignore[attr-defined]
        _from_thread(sink, [bytes([0, i]) for i in range(CAPACITY + 12)])  # 12 do not fit the hand-off
        sink(b"own")
        assert _pending(loop, before) == 1  # the drain scheduled by the first foreign notification
        assert _queued(w) == [bytes([0, i]) for i in range(CAPACITY)]  # the kept ones, oldest first
        c = w.gw.counters.snapshot()
        assert c["notifications_received"] == CAPACITY + 12 + 1  # kept, dropped and the loop thread's own
        assert c["callback_overflows"] == 1  # the drop, and the full queue for "own", count once per connection
        assert w._link_lost.is_set()
        await asyncio.sleep(0)
        assert _pending(loop, before) == 0
        assert w.gw.counters.snapshot()["notifications_received"] == CAPACITY + 13  # nothing reported twice

    asyncio.run(go())


def test_stale_foreign_notifications_mixed_with_current_loop_thread_ones_are_rejected_in_place():
    async def go():
        loop = asyncio.get_running_loop()
        w = _worker(loop)
        old, cur = w._notification_sink(0), w._notification_sink(1)  # epoch 1: token 0 is a closed connection
        before = len(loop._ready)  # type: ignore[attr-defined]
        got: list[bytes] = []
        for i in range(50):
            _from_thread(old, [bytes([0, i])])
            _from_thread(cur, [bytes([1, i])])
            cur(bytes([2, i]))
            got += _queued(w)
            assert _pending(loop, before) <= 1
        assert got == [bytes([k, i]) for i in range(50) for k in (1, 2)]
        await asyncio.sleep(0)
        c = w.gw.counters.snapshot()
        assert c["stale_callbacks"] == 50
        assert c["notifications_received"] == 100

    asyncio.run(go())
