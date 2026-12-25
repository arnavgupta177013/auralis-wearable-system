"""Ownership of the database reads a service submits to worker threads.

Python cannot stop a running thread: cancelling a request ends the request, never the read it submitted. ``OwnedReads``
therefore accounts for the worker, not for the caller. A read is held from its submission until its worker has finished
or, if it was cancelled while it still waited for a worker, until it is certain that it will never run. The service that
owns the reads decides what a failure means to its callers, what is counted, and how long a shutdown waits.

Used on the event loop only; the worker touches nothing but its own future.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import contextvars
from collections.abc import Callable
from typing import Any, TypeVar

T = TypeVar("T")
#: What a worker produced: its value, or the exception it ended with.
_Outcome = tuple[Any, BaseException | None]


class ReadFailedError(Exception):
    """The read ended with ``failure``, or no worker could be given to it."""

    def __init__(self, failure: BaseException) -> None:
        super().__init__(type(failure).__name__)
        self.failure = failure


class OwnedReads:
    """``on_abandoned`` receives the failure (or None) of every read that ran to its end after its caller had been
    cancelled: nobody else will look at it. ``on_ended`` is called whenever a read is no longer held, after the callback
    that was given with the read."""

    def __init__(self, on_abandoned: Callable[[BaseException | None], None], on_ended: Callable[[], None]) -> None:
        self._on_abandoned, self._on_ended = on_abandoned, on_ended
        #: The submitted reads whose worker has not finished, and whether the caller is gone.
        self._held: dict[concurrent.futures.Future[_Outcome], bool] = {}
        self._then: dict[concurrent.futures.Future[_Outcome], Callable[[], None]] = {}

    def __len__(self) -> int:
        return len(self._held)

    @property
    def abandoned(self) -> int:
        """How many of the held reads have no caller any more."""
        return sum(self._held.values())

    async def run(self, fn: Callable[[], T], then: Callable[[], None] | None = None) -> T:
        """Run ``fn`` on a worker thread. A cancellation of the caller propagates at once and leaves a read that is
        already running to its end. Raises ``ReadFailedError`` if ``fn`` does. ``then`` is called exactly once, when the
        read is no longer held: what the worker uses is free again only then."""
        loop = asyncio.get_running_loop()
        work: concurrent.futures.Future[_Outcome] = concurrent.futures.Future()

        def run() -> None:
            if not work.set_running_or_notify_cancel():
                return  # cancelled while it waited for a worker
            try:
                work.set_result((fn(), None))
            except BaseException as e:  # noqa: BLE001 - handed to the caller or, if there is none left, to _observe
                work.set_result((None, e))

        def ended(_: Any) -> None:
            with contextlib.suppress(RuntimeError):  # the loop closed without waiting: nobody is left to tell
                loop.call_soon_threadsafe(self._ended, work)

        self._held[work] = False
        if then is not None:
            self._then[work] = then
        work.add_done_callback(ended)
        try:
            loop.run_in_executor(None, contextvars.copy_context().run, run)
        except RuntimeError as e:  # the executor is shut down, or could not start a thread
            if not work.cancel():
                self._abandon(work)  # it was queued all the same, and another thread has taken it
            raise ReadFailedError(e) from e
        try:
            value, failure = await asyncio.wrap_future(work)
        except asyncio.CancelledError:
            self._abandon(work)
            raise
        if failure is not None:
            raise ReadFailedError(failure) from failure
        return value  # type: ignore[no-any-return]

    def _abandon(self, work: concurrent.futures.Future[_Outcome]) -> None:
        if work in self._held:
            self._held[work] = True
        else:  # it ended in the same turn of the loop
            self._observe(work)

    def _ended(self, work: concurrent.futures.Future[_Outcome]) -> None:
        if self._held.pop(work):
            self._observe(work)
        if (then := self._then.pop(work, None)) is not None:
            then()
        self._on_ended()

    def _observe(self, work: concurrent.futures.Future[_Outcome]) -> None:
        if not work.cancelled():
            self._on_abandoned(work.result()[1])
