"""The rules of the session analytics that need no store (analytics/rules.py): shares, runs of positive windows, what
ends a run, the bounds of an episode, reason counts and the buckets of a trend."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from itertools import pairwise

import pytest
from pydantic import ValidationError

from auralis_backend.analytics import rules
from auralis_backend.analytics.rules import Follower
from auralis_backend.ble.mapping import METHOD_PROVISIONAL_DELIVERY_LIMIT as BOUNDED
from auralis_backend.ble.mapping import METHOD_UPPER_BOUND_ONLY as UPPER_ONLY
from auralis_backend.domain.application import WindowCounts, WithheldReasonCount
from auralis_backend.domain.common import TimeEstimate
from auralis_backend.domain.telemetry import REASON_NAMES

T = datetime(2028, 2, 28, 22, 0, tzinfo=UTC)
HOUR, DAY = timedelta(hours=1), timedelta(days=1)


def utc(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)  # type: ignore[misc]


# -------------------------------------------------------------------------------------------------- shares
def test_a_share_of_nothing_is_null_and_not_zero():
    assert rules.fraction(0, 0) is None
    assert rules.fraction(0, 4) == 0.0
    assert rules.fraction(1, 4) == 0.25
    assert rules.fraction(4, 4) == 1.0


# ---------------------------------------------------------------------------------------------------- runs
@pytest.mark.parametrize(
    ("seqs", "runs"),
    [
        ([], []),
        ([0], [(0, 0)]),
        ([7, 8, 9], [(7, 9)]),
        ([1, 3], [(1, 1), (3, 3)]),
        ([1, 2, 4, 5, 6, 9], [(1, 2), (4, 6), (9, 9)]),
        ([0, 2**32 - 2, 2**32 - 1], [(0, 0), (2**32 - 2, 2**32 - 1)]),
    ],
)
def test_runs_are_maximal_and_never_bridge_a_missing_sequence_number(seqs, runs):
    got = rules.positive_runs(iter(seqs))
    assert [(r.first, r.last) for r in got] == runs
    assert sum(r.windows for r in got) == len(seqs)


@pytest.mark.parametrize(
    ("follower", "ends"),
    [
        (Follower(state="valid"), "none"),
        (Follower(state="withheld"), "withheld_window"),
        (Follower(state="not_ready"), "not_ready"),
        (Follower(state=None, later_window=True), "data_gap"),
        (Follower(state=None, later_window=False), "session_end"),
    ],
)
def test_what_follows_the_last_positive_window_ends_the_episode(follower, ends):
    assert rules.interrupted_by(follower) == ends


# ------------------------------------------------------------------------------------------------ interval
def bounds(earliest: int | None, latest: int, method: str = BOUNDED) -> TimeEstimate:
    return TimeEstimate(
        earliest=None if earliest is None else T + timedelta(seconds=earliest),
        latest=T + timedelta(seconds=latest),
        method=method,
    )


def test_an_episode_lies_between_the_first_lower_and_the_last_upper_bound():
    assert rules.episode_interval(bounds(0, 15), bounds(40, 55)) == bounds(0, 55)
    assert rules.episode_interval(bounds(3, 9), bounds(3, 9)) == bounds(3, 9)


def test_an_episode_without_a_lower_bound_claims_none():
    assert rules.episode_interval(bounds(None, 15, UPPER_ONLY), bounds(40, 55)) == bounds(None, 55, UPPER_ONLY)
    # the first window's lower bound still holds when only the last one's is unknown
    assert rules.episode_interval(bounds(0, 15), bounds(None, 55, UPPER_ONLY)) == bounds(0, 55)


def test_bounds_that_a_clock_step_put_in_the_wrong_order_claim_no_lower_bound():
    assert rules.episode_interval(bounds(100, 115), bounds(20, 35)) == bounds(None, 115, UPPER_ONLY)


# ------------------------------------------------------------------------------------------------- reasons
def test_reasons_are_counted_per_window_most_frequent_first_and_ties_in_device_order():
    contact, flat, stale = 1 << 3, 1 << 12, 1 << 6
    got = rules.withheld_reasons({contact: 2, contact | flat: 1, flat | stale: 1})
    assert [(r.reason, r.windows) for r in got] == [("ppg_contact", 3), ("eda_flat", 2), ("ppg_stale", 1)]
    tied = rules.withheld_reasons({flat: 1, stale: 1, contact: 1})
    assert [r.reason for r in tied] == ["ppg_contact", "ppg_stale", "eda_flat"]
    assert rules.withheld_reasons({}) == []
    everything = rules.withheld_reasons({(1 << len(REASON_NAMES)) - 1: 5})
    assert [r.reason for r in everything] == list(REASON_NAMES)


# ------------------------------------------------------------------------------------------------- buckets
def test_buckets_are_aligned_to_utc_and_cut_at_the_requested_bounds():
    got = rules.trend_buckets(utc(2026, 12, 31, 22, 30), utc(2027, 1, 1, 1, 15), "hour")
    assert got == [
        (utc(2026, 12, 31, 22, 30), utc(2026, 12, 31, 23)),
        (utc(2026, 12, 31, 23), utc(2027, 1, 1)),
        (utc(2027, 1, 1), utc(2027, 1, 1, 1)),
        (utc(2027, 1, 1, 1), utc(2027, 1, 1, 1, 15)),
    ]


def test_a_leap_day_is_a_day_of_its_own():
    got = rules.trend_buckets(utc(2028, 2, 28), utc(2028, 3, 1), "day")
    assert got == [(utc(2028, 2, 28), utc(2028, 2, 29)), (utc(2028, 2, 29), utc(2028, 3, 1))]
    assert rules.bucket_count(utc(2028, 1, 1), utc(2029, 1, 1), "day") == 366
    assert rules.bucket_count(utc(2027, 1, 1), utc(2028, 1, 1), "day") == 365


@pytest.mark.parametrize("bucket", ["hour", "day"])
def test_buckets_partition_the_range(bucket):
    step = {"hour": HOUR, "day": DAY}[bucket]
    for start in (T, T + timedelta(minutes=17, microseconds=1)):
        for length in (timedelta(microseconds=1), step - timedelta(microseconds=1), step, 5 * step + HOUR / 2):
            got = rules.trend_buckets(start, start + length, bucket)
            assert (got[0][0], got[-1][1]) == (start, start + length)
            assert all(a[1] == b[0] for a, b in pairwise(got))
            assert all(timedelta(0) < e - s <= step for s, e in got)
            assert len(got) == rules.bucket_count(start, start + length, bucket)


def test_an_end_on_a_boundary_opens_no_further_bucket():
    assert rules.bucket_count(utc(2026, 1, 1), utc(2026, 1, 2), "day") == 1
    assert rules.bucket_count(utc(2026, 1, 1), utc(2026, 1, 2, 0, 0, 0, 1), "day") == 2
    assert rules.bucket_count(utc(2026, 1, 1, 23, 59), utc(2026, 1, 2, 0, 1), "day") == 2


def test_a_range_is_its_whole_hours_and_what_is_left_at_its_ends():
    rnd = random.Random(3)
    for _ in range(4_000):
        start = T + timedelta(microseconds=rnd.randrange(0, 4 * 3_600_000_000))
        if rnd.random() < 0.3:
            start = start.replace(minute=0, second=0, microsecond=0)
        end = start + timedelta(microseconds=int(4 * 3_600_000_000 * rnd.random() ** 3) + 1)
        if rnd.random() < 0.3:
            end = max(end.replace(minute=0, second=0, microsecond=0), start + timedelta(microseconds=1))
        whole, rest = rules.whole_hours((start, end))
        parts = sorted([*rest, *([whole] if whole else [])])
        assert (parts[0][0], parts[-1][1]) == (start, end)  # nothing left out, nothing added
        assert all(a[1] == b[0] for a, b in pairwise(parts))
        assert all(a < b for a, b in parts)
        if whole:
            assert all((t.minute, t.second, t.microsecond) == (0, 0, 0) for t in whole)
        # the rest never covers an hour that could have been taken whole, and each part lies in one hour
        assert all(b - a < HOUR and a.replace(minute=0, second=0, microsecond=0) + HOUR >= b for a, b in rest)


def test_whole_hours_at_the_ends_of_the_calendar():
    first, last = datetime.min.replace(tzinfo=UTC), datetime.max.replace(tzinfo=UTC)
    assert rules.whole_hours((first, first + HOUR)) == ((first, first + HOUR), [])
    assert rules.whole_hours((last - timedelta(minutes=1), last)) == (None, [(last - timedelta(minutes=1), last)])


def test_the_ends_of_the_calendar_neither_overflow_nor_loop():
    first, last = datetime.min.replace(tzinfo=UTC), datetime.max.replace(tzinfo=UTC)
    assert rules.bucket_count(first, last, "hour") > 80_000_000  # counted, not enumerated
    got = rules.trend_buckets(last - timedelta(minutes=90), last, "hour")
    assert [e for _, e in got] == [last - timedelta(hours=1, microseconds=-1), last]
    assert rules.trend_buckets(first, first + HOUR, "day") == [(first, first + HOUR)]


# ------------------------------------------------------------------------------------------------- models
def test_the_models_refuse_counts_that_do_not_add_up_and_reasons_nobody_defined():
    assert WindowCounts(observed=4, valid=1, withheld=2, not_ready=1).observed == 4
    with pytest.raises(ValidationError, match="observed must equal"):
        WindowCounts(observed=5, valid=1, withheld=2, not_ready=1)
    assert WithheldReasonCount(reason=REASON_NAMES[0], windows=1).reason == REASON_NAMES[0]
    with pytest.raises(ValidationError, match="not a telemetry v1 reason name"):
        WithheldReasonCount(reason="stress", windows=1)
