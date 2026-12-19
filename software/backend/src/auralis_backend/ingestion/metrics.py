"""Bounded in-process metrics: fixed counter sets and fixed-size latency windows (no unbounded labels or series).

Values are operational counts and durations only; no identifiers, addresses, keys or physiological values.
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Iterable


class Counters:
    """A fixed set of named monotonically increasing counters (thread-safe). Unknown names are a programming error."""

    def __init__(self, names: Iterable[str]) -> None:
        self._values = dict.fromkeys(names, 0)
        self._lock = threading.Lock()

    def add(self, name: str, n: int = 1) -> None:
        if n < 0:
            raise ValueError("counters only increase")
        with self._lock:
            if name not in self._values:
                raise KeyError(name)
            self._values[name] += n

    def get(self, name: str) -> int:
        with self._lock:
            return self._values[name]

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return dict(self._values)


class LatencyWindow:
    """The most recent ``capacity`` durations (seconds) with nearest-rank percentiles, plus a lifetime count and
    maximum. Memory is bounded by ``capacity``."""

    def __init__(self, capacity: int = 1024) -> None:
        if capacity < 1:
            raise ValueError("capacity must be positive")
        self._samples: deque[float] = deque(maxlen=capacity)
        self._count = 0
        self._max = 0.0
        self._lock = threading.Lock()

    def observe(self, seconds: float) -> None:
        with self._lock:
            self._samples.append(seconds)
            self._count += 1
            self._max = max(self._max, seconds)

    def summary(self) -> dict[str, float | int | None]:
        with self._lock:
            data = sorted(self._samples)
            count, peak = self._count, self._max
        if not data:
            return {"count": count, "p50_ms": None, "p95_ms": None, "p99_ms": None, "max_ms": None}

        def rank(q: float) -> float:
            return data[min(len(data) - 1, max(0, int(q * len(data) + 0.999999) - 1))] * 1000

        return {
            "count": count,
            "p50_ms": round(rank(0.50), 3),
            "p95_ms": round(rank(0.95), 3),
            "p99_ms": round(rank(0.99), 3),
            "max_ms": round(peak * 1000, 3),
        }
