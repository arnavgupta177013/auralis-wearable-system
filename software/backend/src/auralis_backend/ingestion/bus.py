"""Publication of committed records to in-process consumers.

Only ``CommittedRecord`` values reach the bus, and only after the transaction that stored them has committed, so a
consumer never observes a record that could still be rolled back. Publishing never blocks the writer: each
subscriber has a bounded queue, and a subscriber that falls behind is closed with ``SubscriberOverflowError``
(it then resynchronises from the change feed, which is the authoritative, replayable source).
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable

from ..persistence.batches import CommittedRecord


class SubscriberOverflowError(RuntimeError):
    """The subscriber fell behind and was closed; resume from the change feed."""


class SubscriptionClosedError(RuntimeError):
    """The subscription was closed (unsubscribed or the bus stopped)."""


class Subscription:
    def __init__(self, bus: CommittedRecordBus, capacity: int) -> None:
        self._bus = bus
        self._queue: asyncio.Queue[CommittedRecord | None] = asyncio.Queue(maxsize=capacity)
        self.overflowed = False
        self.closed = False

    def _offer(self, item: CommittedRecord) -> bool:
        try:
            self._queue.put_nowait(item)
        except asyncio.QueueFull:
            self.overflowed = True
            self._drain()
            self.closed = True
            self._queue.put_nowait(None)
            return False
        return True

    def _drain(self) -> None:
        while not self._queue.empty():
            self._queue.get_nowait()

    def _close(self) -> None:
        if not self.closed:
            self.closed = True
            if self._queue.full():
                self._drain()
            self._queue.put_nowait(None)

    async def get(self) -> CommittedRecord:
        item = await self._queue.get()
        if item is None:
            self._queue.put_nowait(None)  # keep reporting the end to later calls
            if self.overflowed:
                raise SubscriberOverflowError("subscriber fell behind; resynchronise from the change feed")
            raise SubscriptionClosedError("subscription closed")
        return item

    def pending(self) -> int:
        return self._queue.qsize()

    def unsubscribe(self) -> None:
        self._bus._remove(self)
        self._close()


class CommittedRecordBus:
    def __init__(self, *, max_subscribers: int = 16) -> None:
        self._subs: list[Subscription] = []
        self._max = max_subscribers
        self.published = 0
        self.overflows = 0

    def subscribe(self, capacity: int = 1024) -> Subscription:
        if capacity < 1:
            raise ValueError("capacity must be positive")
        if len(self._subs) >= self._max:
            raise RuntimeError("too many subscribers")
        sub = Subscription(self, capacity)
        self._subs.append(sub)
        return sub

    def _remove(self, sub: Subscription) -> None:
        if sub in self._subs:
            self._subs.remove(sub)

    @property
    def subscribers(self) -> int:
        return len(self._subs)

    def publish(self, items: Iterable[CommittedRecord]) -> None:
        """Offer committed records to every subscriber (event-loop thread only; never blocks)."""
        for item in items:
            self.published += 1
            for sub in list(self._subs):
                if not sub._offer(item):
                    self.overflows += 1
                    self._remove(sub)

    def close(self) -> None:
        for sub in list(self._subs):
            sub._close()
        self._subs.clear()
