"""What every state-changing application request with an ``Idempotency-Key`` shares: the replay window, the digests of
the key and of the request, the locks that serialise the requests of one scope, and the ownership of a submitted
store write. The records themselves are written by ``persistence/devices.py`` (``record_idempotency``) in the
transaction of the change they describe; each service decides access and what a replay answers with.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
from collections.abc import AsyncIterator, Callable
from datetime import timedelta
from typing import Any, Final, TypeVar

from ..ingestion.service import IngestionService

T = TypeVar("T")

#: Replay window of an ``Idempotency-Key`` (application-api-contract.md section 2).
IDEMPOTENCY_WINDOW: Final = timedelta(hours=24)
#: Domain separation of the key digest (the key itself is never stored or logged).
_KEY_DOMAIN: Final = b"auralis-idempotency-key-v1\x00"


def key_digest(key: str) -> str:
    return hashlib.sha256(_KEY_DOMAIN + key.encode("ascii")).hexdigest()


def request_digest(operation_id: str, path: dict[str, str], body: dict[str, Any] | None) -> str:
    """Deterministic equivalence of two requests: the operation, its path parameters and its body after
    validation and normalisation (canonical JSON)."""
    doc = {"operation": operation_id, "path": path, "body": body}
    return hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


class ScopedLocks:
    """One asyncio lock per key, removed when no one holds or waits for it (bounded by the requests in flight)."""

    def __init__(self) -> None:
        self._locks: dict[Any, tuple[asyncio.Lock, int]] = {}

    @contextlib.asynccontextmanager
    async def hold(self, key: Any) -> AsyncIterator[None]:
        lock, users = self._locks.get(key, (asyncio.Lock(), 0))
        self._locks[key] = (lock, users + 1)
        try:
            async with lock:
                yield
        finally:
            lock, users = self._locks[key]
            if users <= 1:
                del self._locks[key]
            else:
                self._locks[key] = (lock, users - 1)

    def __len__(self) -> int:
        return len(self._locks)


async def owned_write(
    ingestion: IngestionService,
    on_cancelled: Callable[[BaseException | None], None],
    fn: Callable[..., T],
    *args: Any,
) -> T:
    """Run a store write on the writer thread and own it to its end: once submitted it is never abandoned. If
    the caller is cancelled meanwhile, the write is still awaited (it may commit), and only then does the
    cancellation propagate, so the caller's locks and the in-flight accounting cover the whole write and a
    committed effect is never followed by a concurrent request that cannot see it. ``on_cancelled`` receives the
    write's failure, or None, before the cancellation propagates: nobody else will retrieve it."""
    write = asyncio.ensure_future(ingestion.call_writer(fn, *args))
    cancelled = False
    while not write.done():
        try:
            await asyncio.wait({write})  # a cancelled wait leaves the write running
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        on_cancelled(None if write.cancelled() else write.exception())
        raise asyncio.CancelledError
    return write.result()
