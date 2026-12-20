"""Bounded token-bucket rate limits (auth/ratelimit.py): monotonic time, a Retry-After for every refusal, no lockout
that outlives the refill, bounded memory."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from auralis_backend.auth.policy import RateClass
from auralis_backend.auth.ratelimit import DEFAULT_LIMITS, Limit, RateLimiter, retry_after_header


class Mono:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


def test_the_contract_limits_are_the_defaults():
    assert DEFAULT_LIMITS[RateClass.READ] == Limit(20.0, 40)
    assert DEFAULT_LIMITS[RateClass.WRITE] == Limit(2.0, 4)
    assert DEFAULT_LIMITS[RateClass.TICKET].rate == pytest.approx(10 / 60)
    assert set(DEFAULT_LIMITS) == set(RateClass)


def test_a_burst_is_allowed_then_refused_with_the_time_to_wait_then_allowed_again():
    clock = Mono()
    rl = RateLimiter(clock, {RateClass.WRITE: Limit(2.0, 4)})
    assert [rl.take(RateClass.WRITE, "a") for _ in range(4)] == [0.0] * 4
    wait = rl.take(RateClass.WRITE, "a")
    assert wait == pytest.approx(0.5)
    clock.t += 0.5
    assert rl.take(RateClass.WRITE, "a") == 0.0
    clock.t += 3600  # a long pause refills to the burst, never beyond
    assert [rl.take(RateClass.WRITE, "a") for _ in range(4)] == [0.0] * 4
    assert rl.take(RateClass.WRITE, "a") > 0


def test_keys_and_classes_are_independent():
    clock = Mono()
    rl = RateLimiter(clock, {RateClass.WRITE: Limit(1.0, 1), RateClass.READ: Limit(1.0, 1)})
    assert rl.take(RateClass.WRITE, "a") == 0.0
    assert rl.take(RateClass.WRITE, "a") > 0
    assert rl.take(RateClass.WRITE, "b") == 0.0
    assert rl.take(RateClass.READ, "a") == 0.0


def test_a_clock_that_goes_backwards_neither_unlocks_nor_locks():
    clock = Mono()
    rl = RateLimiter(clock, {RateClass.WRITE: Limit(1.0, 1)})
    assert rl.take(RateClass.WRITE, "a") == 0.0
    clock.t -= 1000
    assert rl.take(RateClass.WRITE, "a") == pytest.approx(1.0)
    clock.t += 1
    assert rl.take(RateClass.WRITE, "a") == 0.0


def test_memory_is_bounded_and_forgetting_only_relaxes():
    clock = Mono()
    rl = RateLimiter(clock, {RateClass.WRITE: Limit(1.0, 1)}, max_keys=3)
    for key in "abcdef":
        rl.take(RateClass.WRITE, key)
    assert rl.size() == 3
    assert rl.take(RateClass.WRITE, "a") == 0.0  # evicted earlier: a fresh bucket
    assert rl.take(RateClass.WRITE, "f") > 0  # most recent: still limited
    rl.forget("f")
    assert rl.take(RateClass.WRITE, "f") == 0.0
    rl.forget("unknown")


def test_invalid_limits_are_refused():
    with pytest.raises(ValueError, match="positive rate"):
        Limit(0.0, 1)
    with pytest.raises(ValueError, match="positive rate"):
        Limit(1.0, 0.5)
    with pytest.raises(ValueError, match="max_keys"):
        RateLimiter(Mono(), max_keys=0)


@pytest.mark.parametrize(
    ("seconds", "header"),
    [
        (0.0, "1"),
        (0.2, "1"),
        (1.0, "1"),
        (1.01, "2"),
        (59.5, "60"),
        ((1e6 + 300) - 1e6 + 1e-9, "300"),
        (300.002, "301"),
    ],
)
def test_retry_after_is_whole_seconds_rounded_up(seconds, header):
    assert retry_after_header(seconds) == header


@given(st.lists(st.floats(min_value=0, max_value=5, allow_nan=False), max_size=200))
def test_never_more_than_the_burst_plus_the_refill_is_allowed(gaps):
    clock = Mono()
    limit = Limit(2.0, 4)
    rl = RateLimiter(clock, {RateClass.WRITE: limit})
    allowed = 0
    for gap in gaps:
        clock.t += gap
        if rl.take(RateClass.WRITE, "k") == 0.0:
            allowed += 1
    assert allowed <= limit.burst + sum(gaps) * limit.rate + 1e-9
