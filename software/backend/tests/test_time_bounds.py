"""Device time -> UTC bounds (backend-data-contracts.md, "Time semantics"): intervals, never invented precision."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

from auralis_backend.ble import mapping as M

RECEIPT = datetime(2026, 12, 12, 12, 0, 0, tzinfo=UTC)
TOL = M.CLOCK_RATE_TOLERANCE


def test_the_delivery_limit_is_named_provisional_wherever_it_is_used():
    bounded = M.receipt_bounded(RECEIPT, 50_000, 40_000, bounded_delivery=True)
    open_ended = M.receipt_bounded(RECEIPT, 50_000, 40_000, bounded_delivery=False)
    assert bounded.method == "receipt_bounded_provisional_delivery_limit"
    assert open_ended.method == "receipt_upper_bound_only"
    assert open_ended.earliest is None


def test_bounds_are_widened_by_the_clock_tolerance_and_rounded_outward():
    age = 10_000
    est = M.receipt_bounded(RECEIPT, 50_000, 50_000 - age, bounded_delivery=True)
    assert est.latest == RECEIPT - timedelta(milliseconds=9_990)  # 10 s less 1,000 ppm
    assert est.earliest == RECEIPT - timedelta(milliseconds=10_010 + M.MAX_LATEST_VALUE_DELIVERY_MS)
    odd = M.receipt_bounded(RECEIPT, 1_001, 0, bounded_delivery=True)  # 1,001 ms: 999.999 and 1,002.001
    assert odd.latest == RECEIPT - timedelta(milliseconds=999)  # rounded towards receipt (later)
    assert odd.earliest == RECEIPT - timedelta(milliseconds=1_003 + M.MAX_LATEST_VALUE_DELIVERY_MS)  # earlier


def test_bounds_are_whole_milliseconds():
    est = M.receipt_bounded(RECEIPT, 123_457, 3, bounded_delivery=True)
    assert est.latest.microsecond % 1000 == 0
    assert est.earliest is not None
    assert est.earliest.microsecond % 1000 == 0


def test_an_age_across_the_device_counter_wraparound_is_the_short_one():
    est = M.receipt_bounded(RECEIPT, 500, (1 << 32) - 1_500, bounded_delivery=False)
    assert est.latest == RECEIPT - timedelta(milliseconds=1_998)  # 2,000 ms less 1,000 ppm


@given(
    true_age=st.integers(0, 6 * 3_600_000),
    delay=st.integers(0, M.MAX_LATEST_VALUE_DELIVERY_MS),
    rate_error=st.floats(-TOL, TOL),
)
def test_the_true_instant_lies_within_the_bounds(true_age: int, delay: int, rate_error: float):
    """Whatever the delivery delay (within the assumed limit) and the device clock rate (within the tolerance)."""
    event_at = RECEIPT - timedelta(milliseconds=true_age + delay)
    device_age = round(true_age * (1 + rate_error))
    est = M.receipt_bounded(RECEIPT, 1_000_000_000, 1_000_000_000 - device_age, bounded_delivery=True)
    assert est.earliest is not None
    # the device counts whole milliseconds: allow its 1 ms resolution
    assert est.earliest - timedelta(milliseconds=1) <= event_at <= est.latest + timedelta(milliseconds=1)
