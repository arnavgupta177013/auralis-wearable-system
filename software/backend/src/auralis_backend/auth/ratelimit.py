"""Bounded token-bucket rate limits (application-api-contract.md section 2, provisional values).

Buckets are keyed by rate class and by client (or one shared key for unauthenticated bootstrap requests: every
caller is on loopback, so an address would not tell callers apart). Time is the monotonic clock, so a wall-clock
change neither unlocks nor locks anything. A refused request is told when to retry (``Retry-After``); there is no
lockout that outlives the bucket's refill, so a legitimate user is never shut out permanently.

Memory is bounded: at most ``max_keys`` buckets per class, the least recently used being forgotten first. Forgetting a
bucket can only make a limit more lenient for that key, never stricter; the number of keys is itself bounded by the
number of active clients (``AuthPolicy.max_clients``) plus the shared key.
"""

from __future__ import annotations

import math
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Final

from .policy import RateClass


@dataclass(frozen=True)
class Limit:
    """``rate`` tokens per second, at most ``burst`` tokens saved up."""

    rate: float
    burst: float

    def __post_init__(self) -> None:
        if self.rate <= 0 or self.burst < 1:
            raise ValueError("a limit needs a positive rate and a burst of at least one request")


#: Provisional limits: reads 20/s (burst 40), writes 2/s, tickets 10/min (contract); bootstrap and refresh limits
#: bound what an anonymous local caller can make the gateway do.
DEFAULT_LIMITS: Final[Mapping[RateClass, Limit]] = {
    RateClass.READ: Limit(20.0, 40),
    RateClass.WRITE: Limit(2.0, 4),
    RateClass.TICKET: Limit(10 / 60, 10),
    RateClass.ENROLMENT_CODE: Limit(3 / 60, 3),
    RateClass.ENROLMENT: Limit(10 / 60, 5),
    RateClass.REFRESH: Limit(30 / 60, 10),
    RateClass.AUTH_FAILURE: Limit(1.0, 30),
}


class _Bucket:
    __slots__ = ("tokens", "updated")

    def __init__(self, tokens: float, updated: float) -> None:
        self.tokens = tokens
        self.updated = updated


class RateLimiter:
    def __init__(
        self,
        clock: Callable[[], float],
        limits: Mapping[RateClass, Limit] = DEFAULT_LIMITS,
        *,
        max_keys: int = 64,
    ) -> None:
        if max_keys < 1:
            raise ValueError("max_keys must be positive")
        self._clock = clock
        self._limits = dict(limits)
        self._max_keys = max_keys
        self._buckets: dict[RateClass, OrderedDict[str, _Bucket]] = {c: OrderedDict() for c in self._limits}

    def take(self, rate_class: RateClass, key: str) -> float:
        """Spend one token. Returns 0.0 when the request may proceed, otherwise the seconds until a token is free."""
        limit = self._limits[rate_class]
        buckets = self._buckets[rate_class]
        now = self._clock()
        bucket = buckets.get(key)
        if bucket is None:
            bucket = _Bucket(limit.burst, now)
            buckets[key] = bucket
            while len(buckets) > self._max_keys:
                buckets.popitem(last=False)
        else:
            buckets.move_to_end(key)
            elapsed = max(0.0, now - bucket.updated)  # monotonic; guarded anyway
            bucket.tokens = min(limit.burst, bucket.tokens + elapsed * limit.rate)
            bucket.updated = now
        if bucket.tokens >= 1.0:
            bucket.tokens -= 1.0
            return 0.0
        return (1.0 - bucket.tokens) / limit.rate

    def forget(self, key: str) -> None:
        """Drop every bucket of ``key`` (a revoked client)."""
        for buckets in self._buckets.values():
            buckets.pop(key, None)

    def size(self) -> int:
        return sum(len(b) for b in self._buckets.values())


def retry_after_header(seconds: float) -> str:
    """``Retry-After`` value: whole seconds, rounded up, at least 1. Rounded to the millisecond first: the waits are
    differences of monotonic floats, and ``(t + 300) - t`` can exceed 300 by a rounding error."""
    return str(max(1, math.ceil(round(seconds, 3))))
