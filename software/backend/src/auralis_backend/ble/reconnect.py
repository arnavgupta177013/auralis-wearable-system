"""Bounded reconnection policy: exponential back-off with a cap and a maximum number of attempts.

Reconnecting never continues indefinitely: after ``max_attempts`` the link stays disconnected until the user (or a
new discovery) starts it again, so a device that is out of range does not cost gateway resources or device battery
forever. An incompatible device is never reconnected automatically (its declaration will not change by itself).
Values are provisional (backend-architecture.md, "Resource limits") until the physical reconnect benchmark.
"""

from __future__ import annotations

import random
from dataclasses import dataclass


@dataclass(frozen=True)
class ReconnectPolicy:
    base_delay_s: float = 1.0
    factor: float = 2.0
    max_delay_s: float = 60.0
    max_attempts: int = 8
    jitter_fraction: float = 0.1

    def __post_init__(self) -> None:
        if (
            not (0 < self.base_delay_s <= self.max_delay_s)
            or self.factor < 1
            or self.max_attempts < 1
            or not 0 <= self.jitter_fraction < 1
        ):
            raise ValueError("invalid reconnect policy")

    def delay_s(self, attempt: int, rng: random.Random | None = None) -> float | None:
        """Delay before attempt number ``attempt`` (1-based), or None when the attempts are exhausted.
        ``rng`` makes the jitter deterministic in tests and in the simulator."""
        if attempt < 1:
            raise ValueError("attempt numbers start at 1")
        if attempt > self.max_attempts:
            return None
        delay = min(self.base_delay_s * self.factor ** (attempt - 1), self.max_delay_s)
        if rng is not None and self.jitter_fraction:
            delay *= 1 + rng.uniform(-self.jitter_fraction, self.jitter_fraction)
        return min(delay, self.max_delay_s)
