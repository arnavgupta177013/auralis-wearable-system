"""Historical trends (get_trends): which windows a bucket counts, its bounds, and what the request may ask for.

A bucket counts the windows of one origin that the gateway received in it (gateway clock, UTC): ``device_live`` unless
the request names another. All records here are synthetic bytes; the origin is a label of the simulated link.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any

import pytest

from _analytics import TRENDS, analytics_client, play, redeliver, trends
from _devices import enrol, headers, restrict
from _sessions import Recorder, get, recording, refusal
from auralis_backend.analytics.service import TrendQuery
from auralis_backend.auth.policy import ResourceAccess
from auralis_backend.domain.common import DataOrigin

LIVE = {"origin": "device_live"}
UNKNOWN = "dev_" + "0" * 24


def z(*a: int) -> str:
    return datetime(*a, tzinfo=UTC).isoformat().replace("+00:00", "Z")  # type: ignore[misc]


def counts(bucket: dict[str, Any]) -> tuple[int, int, int, int]:
    w = bucket["windows"]
    assert w["observed"] == w["valid"] + w["withheld"] + w["not_ready"]
    positive = bucket["positive_smoothed_windows"]
    assert bucket["positive_fraction_of_valid"] == (positive / w["valid"] if w["valid"] else None)
    return w["valid"], w["withheld"], w["not_ready"], positive


def ask(tmp_path: Any, device: str, start: str, end: str, bucket: str | None = None) -> list[dict[str, Any]]:
    with analytics_client(tmp_path) as c:
        r = trends(c, enrol(c), device, start, end, **({} if bucket is None else {"bucket": bucket}))
        assert r.status_code == 200, r.text
        body: list[dict[str, Any]] = r.json()
        assert (body[0]["start"], body[-1]["end"]) == (start, end)
        assert all(a["end"] == b["start"] for a, b in pairwise(body))
        return body


# ---------------------------------------------------------------------------------------------- what counts
def test_a_day_counts_its_windows_by_state_and_only_valid_ones_are_the_denominator(tmp_path):
    with recording(tmp_path) as store:
        d = Recorder(store, start=datetime(2026, 12, 1, 9, tzinfo=UTC), **LIVE).boot()
        play(d, "NPPWwRx")
        d.later(days=1)
        play(d, "WWR")
        d.later(days=2)
        play(d, "NNNP").disconnect()
    got = ask(tmp_path, d.device_id, z(2026, 12, 1), z(2026, 12, 6))
    assert [counts(b) for b in got] == [(3, 2, 1, 2), (0, 2, 1, 0), (0, 0, 0, 0), (4, 0, 0, 1), (0, 0, 0, 0)]
    # null, never zero, where nothing was valid: withheld only, and empty
    assert [b["positive_fraction_of_valid"] for b in got] == [2 / 3, None, None, 0.25, None]
    assert [(b["start"], b["end"]) for b in got] == [(z(2026, 12, i), z(2026, 12, i + 1)) for i in range(1, 6)]


def received(rec: Recorder, letter: str, at: datetime) -> None:
    """One window received at exactly ``at`` (the test clock advances by a millisecond when it is read)."""
    rec.clock.now = at - timedelta(milliseconds=1)
    play(rec, letter)


def test_a_window_on_a_boundary_belongs_to_the_bucket_that_starts_there(tmp_path):
    midnight, tick = datetime(2027, 1, 1, tzinfo=UTC), timedelta(microseconds=1)
    one = midnight + timedelta(hours=1)
    with recording(tmp_path) as store:
        d = Recorder(store, start=midnight - timedelta(minutes=1), **LIVE).boot()
        for letter, at in (("P", midnight - tick), ("N", midnight), ("N", midnight + tick), ("W", one - tick)):
            received(d, letter, at)
        received(d, "R", one)
        with store.reader().snapshot() as conn:
            stored = conn.exec_driver_sql("SELECT received_at FROM records WHERE device_seq = 1").scalar()
        d.disconnect()
    assert stored == "2027-01-01T00:00:00.000000Z"
    hours = ask(tmp_path, d.device_id, z(2026, 12, 31, 23), z(2027, 1, 1, 2), "hour")
    assert [counts(b) for b in hours] == [(1, 0, 0, 1), (2, 1, 0, 0), (0, 0, 1, 0)]
    days = ask(tmp_path, d.device_id, z(2026, 12, 31), z(2027, 1, 2))
    assert [counts(b) for b in days] == [(1, 0, 0, 1), (2, 1, 1, 0)]
    # the end is exclusive and the start inclusive
    assert [counts(b) for b in ask(tmp_path, d.device_id, z(2026, 12, 31), z(2027, 1, 1))] == [(1, 0, 0, 1)]
    assert [counts(b) for b in ask(tmp_path, d.device_id, z(2027, 1, 1), z(2027, 1, 1, 1))] == [(2, 1, 0, 0)]


def test_partial_first_and_last_buckets_state_and_count_only_what_was_asked_for(tmp_path):
    with recording(tmp_path) as store:
        d = Recorder(store, start=datetime(2028, 2, 28, 12, tzinfo=UTC), **LIVE).boot()
        for _ in range(5):
            play(d, "P")
            d.later(hours=12)
        d.disconnect()
    got = ask(tmp_path, d.device_id, z(2028, 2, 28, 12, 0, 1), z(2028, 3, 1, 12))
    assert [(b["start"], b["end"]) for b in got] == [
        (z(2028, 2, 28, 12, 0, 1), z(2028, 2, 29)),
        (z(2028, 2, 29), z(2028, 3, 1)),
        (z(2028, 3, 1), z(2028, 3, 1, 12)),
    ]
    assert [counts(b)[0] for b in got] == [0, 2, 1]  # 28 Feb 12:00 is before the range, 1 Mar 12:00 is its end


@pytest.mark.parametrize("hours", [0, 2])
@pytest.mark.parametrize("origin", ["device_live", "simulated"])
def test_a_range_cut_inside_an_hour_is_half_open_there_too(tmp_path, hours, origin):
    start = datetime(2026, 12, 1, 9, 20, tzinfo=UTC)
    end, tick = start + timedelta(hours=hours, minutes=25), timedelta(microseconds=1)
    with recording(tmp_path) as store:
        d = Recorder(store, start=start - timedelta(minutes=1), origin=origin).boot()
        for letter, at in (("N", start - tick), ("P", start), ("p", start + tick), ("W", start + 2 * tick)):
            received(d, letter, at)
        for letter, at in (("n", end - 2 * tick), ("R", end - tick), ("P", end)):
            received(d, letter, at)
        d.disconnect()
        other = play(Recorder(store, "peer-other", start=start, **LIVE).boot(), "PPP").disconnect()
    assert other.device_id != d.device_id
    span = [at.isoformat().replace("+00:00", "Z") for at in (start, end)]
    for bucket in ("hour", "day"):
        got = [counts(b) for b in ask(tmp_path, d.device_id, *span, bucket)]
        assert tuple(map(sum, zip(*got, strict=True))) == ((3, 1, 1, 2) if origin == "device_live" else (0, 0, 0, 0))


def test_sessions_boots_and_overlaps_add_up_and_other_devices_do_not(tmp_path):
    start = datetime(2026, 12, 1, 23, 59, 30, tzinfo=UTC)
    with recording(tmp_path) as store:
        a = Recorder(store, "peer-a", start=start, **LIVE).boot()
        b = Recorder(store, "peer-b", start=start, **LIVE).boot()
        play(a, "NP", step_s=5)
        play(b, "PPPP", step_s=5)
        a.disconnect().later(seconds=2).connect()
        play(a, "PP", step_s=5)
        a.boot()  # a second session in the same bucket
        play(a, "NNNN", step_s=5)
        a.boot()
        play(a, "W", step_s=5)
        a.disconnect()
        b.disconnect()
    got = ask(tmp_path, a.device_id, z(2026, 12, 1), z(2026, 12, 3))
    assert [counts(x) for x in got] == [(5, 0, 0, 3), (3, 1, 0, 0)]
    assert sum(counts(x)[0] for x in ask(tmp_path, b.device_id, z(2026, 12, 1), z(2026, 12, 3))) == 4


def test_a_late_window_counts_in_the_bucket_of_its_receipt(tmp_path):
    with recording(tmp_path) as store:
        d = play(Recorder(store, start=datetime(2026, 12, 1, 12, tzinfo=UTC), **LIVE).boot(), "NNxN")
        end = d.h.now_ms - 5000
        d.later(days=1)
        d.h.now_ms += 1
        redeliver(d, 2, "P", end)
        d.disconnect()
    got = ask(tmp_path, d.device_id, z(2026, 12, 1), z(2026, 12, 3))
    assert [counts(b) for b in got] == [(3, 0, 0, 0), (1, 0, 0, 1)]


def test_a_gateway_clock_set_back_hides_no_window(tmp_path):
    """The session then holds windows received before its ``first_received_at``."""
    with recording(tmp_path) as store:
        d = play(Recorder(store, start=datetime(2026, 12, 5, 12, tzinfo=UTC), **LIVE).boot(), "N")
        d.later(days=-3)
        play(d, "PP")
        d.later(days=1)
        play(d, "W").disconnect()
    got = ask(tmp_path, d.device_id, z(2026, 12, 2), z(2026, 12, 6))
    assert [counts(b) for b in got] == [(2, 0, 0, 2), (0, 1, 0, 0), (0, 0, 0, 0), (1, 0, 0, 0)]
    assert [counts(b) for b in ask(tmp_path, d.device_id, z(2026, 12, 2), z(2026, 12, 3))] == [(2, 0, 0, 2)]


def test_repeated_and_conflicting_deliveries_are_counted_once(tmp_path):
    with recording(tmp_path) as store:
        d = play(Recorder(store, start=datetime(2026, 12, 1, 12, tzinfo=UTC), **LIVE).boot(), "NPW")
        for letter in "PNR":
            redeliver(d, 1, letter, d.h.now_ms + 1)
        redeliver(d, 1, "P", d.h.now_ms + 1)
        d.disconnect()
    assert [counts(b) for b in ask(tmp_path, d.device_id, z(2026, 12, 1), z(2026, 12, 2))] == [(2, 1, 0, 1)]


# ------------------------------------------------------------------------------------------- origin and access
ORIGINS = ("device_live", "device_synthetic", "simulated")
DAY_1 = (z(2026, 12, 1), z(2026, 12, 2))


@pytest.mark.parametrize("stored", ORIGINS)
def test_a_trend_holds_the_records_of_the_origin_it_names_and_of_no_other(tmp_path, stored):
    with recording(tmp_path) as store:
        d = play(Recorder(store, origin=stored).boot(), "PPNW")
        d.disconnect()
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        for origin in ORIGINS:
            (b,) = trends(c, s, d.device_id, *DAY_1, origin=origin).json()
            assert counts(b) == ((3, 1, 0, 2) if origin == stored else (0, 0, 0, 0))
        unnamed = trends(c, s, d.device_id, *DAY_1)
        assert unnamed.content == trends(c, s, d.device_id, *DAY_1, origin="device_live").content
        assert counts(unnamed.json()[0])[0] == (3 if stored == "device_live" else 0)


def two_origins(store: Any) -> str:
    """One device with overlapping sessions of two origins in the same hours: 5 live windows and 3 synthetic ones."""
    start = datetime(2026, 12, 1, 9, 59, 50, tzinfo=UTC)
    live = Recorder(store, "peer-a", start=start, **LIVE).boot()
    synthetic = Recorder(store, "peer-a", start=start, origin="device_synthetic").boot()
    assert live.device_id == synthetic.device_id
    for a, b in (("PP", "W"), ("NN", "N"), ("R", "P")):
        play(live, a, step_s=5)
        play(synthetic, b, step_s=9)
    live.disconnect()
    synthetic.disconnect()
    return live.device_id


@pytest.mark.parametrize("cut", [False, True])
@pytest.mark.parametrize("bucket", ["hour", "day"])
def test_overlapping_sessions_of_one_device_are_never_mixed_across_origins(tmp_path, bucket, cut):
    with recording(tmp_path) as store:
        device = two_origins(store)
    span = (z(2026, 12, 1, 9, 30), z(2026, 12, 1, 10, 30)) if cut else (z(2026, 12, 1, 9), z(2026, 12, 1, 11))
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        for origin, wanted in (
            ("device_live", (4, 0, 1, 2)),
            ("device_synthetic", (2, 1, 0, 1)),
            ("simulated", (0,) * 4),
        ):
            got = [counts(b) for b in trends(c, s, device, *span, bucket=bucket, origin=origin).json()]
            assert tuple(map(sum, zip(*got, strict=True))) == wanted, origin


@pytest.mark.parametrize("origin", ORIGINS)
def test_an_origin_the_credential_may_not_see_is_answered_like_an_unknown_device(tmp_path, monkeypatch, origin):
    with recording(tmp_path) as store:
        d = play(Recorder(store, origin=origin).boot(), "PPN").disconnect()
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        unknown = trends(c, s, UNKNOWN, *DAY_1, origin=origin)
        assert counts(trends(c, s, d.device_id, *DAY_1, origin=origin).json()[0])[0] == 3
        with monkeypatch.context() as m:  # it may see the two others
            restrict(c, m, ResourceAccess(origins=frozenset(DataOrigin) - {DataOrigin(origin)}))
            refused = trends(c, s, d.device_id, *DAY_1, origin=origin)
        assert (refused.status_code, refused.content) == (200, unknown.content)
        assert set(refused.headers) == set(unknown.headers)
        with monkeypatch.context() as m:  # and with this one alone it sees it
            restrict(c, m, ResourceAccess(origins=frozenset({DataOrigin(origin)})))
            assert counts(trends(c, s, d.device_id, *DAY_1, origin=origin).json()[0])[0] == 3


def test_the_origin_that_is_asked_for_is_the_one_that_is_queried(tmp_path, monkeypatch):
    asked = []
    with analytics_client(tmp_path) as c:
        s, service = enrol(c), c.app.state.runtime.analytics

        async def noted(_principal: Any, query: TrendQuery) -> bytes:
            asked.append(query.origin)
            return b"[]"

        monkeypatch.setattr(service, "trends", noted)
        for named in ({}, *({"origin": o} for o in ORIGINS)):
            assert trends(c, s, UNKNOWN, *DAY_1, **named).status_code == 200
    assert asked == [DataOrigin.DEVICE_LIVE, *map(DataOrigin, ORIGINS)]


def test_an_origin_named_twice_is_refused_whichever_comes_first(tmp_path):
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        for pair in (("device_live", "simulated"), ("simulated", "device_live"), ("simulated", "simulated")):
            r = trends(c, s, UNKNOWN, *DAY_1, origin=list(pair))
            assert refusal(r) == (422, "request_validation_failed")
            assert [d["location"] for d in r.json()["error"]["details"]] == [["query"]]


def test_a_device_the_principal_may_not_see_is_answered_like_an_unknown_one(tmp_path, monkeypatch):
    with recording(tmp_path) as store:
        d = play(Recorder(store, **LIVE).boot(), "PPN")
        other = play(Recorder(store, "peer-b", **LIVE).boot(), "N")
        d.disconnect()
        other.disconnect()
    span = (z(2026, 12, 1), z(2026, 12, 3))
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        assert counts(trends(c, s, d.device_id, *span).json()[0])[0] == 3
        unknown = trends(c, s, UNKNOWN, *span)
        assert [counts(b) for b in unknown.json()] == [(0, 0, 0, 0)] * 2
        for access in (
            ResourceAccess(devices=frozenset({other.device_id})),
            ResourceAccess(devices=frozenset()),
            ResourceAccess(origins=frozenset({DataOrigin.SIMULATED, DataOrigin.DEVICE_SYNTHETIC})),
            ResourceAccess(origins=frozenset()),
        ):
            with monkeypatch.context() as m:
                restrict(c, m, access)
                r = trends(c, s, d.device_id, *span)
                assert (r.status_code, r.content) == (200, unknown.content)
                assert set(r.headers) == set(unknown.headers)


def test_a_revoked_device_keeps_its_trend(tmp_path):
    with recording(tmp_path) as store:
        d = play(Recorder(store, **LIVE).boot(), "PPN")
        d.disconnect()
    with analytics_client(tmp_path) as c:
        s = enrol(c, scopes=["read", "write", "admin"])
        assert c.post(f"/api/v1/devices/{d.device_id}/revocation", headers=headers(s)).status_code == 200
        assert get(c, s, origin="device_live").json()["items"][0]["open"] is False
        assert counts(trends(c, s, d.device_id, z(2026, 12, 1), z(2026, 12, 2)).json()[0]) == (3, 0, 0, 2)


# ------------------------------------------------------------------------------------------------- requests
def _day(i: int) -> str:
    return (datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=i)).isoformat().replace("+00:00", "Z")


def test_at_most_366_buckets_are_answered_and_one_more_is_refused_before_any_work(tmp_path, monkeypatch):
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        assert len(trends(c, s, UNKNOWN, _day(0), _day(366)).json()) == 366
        hours = trends(c, s, UNKNOWN, z(2026, 1, 1, 0, 30), z(2026, 1, 16, 5, 30), bucket="hour")
        assert len(hours.json()) == 366  # 365 hours that touch 366 of them
        service = c.app.state.runtime.analytics

        async def never(*a: Any, **k: Any) -> Any:
            raise AssertionError("work was started for a refused request")

        monkeypatch.setattr(service, "trends", never)
        for start, end, bucket in (
            (_day(0), _day(367), "day"),
            ("2026-01-01T00:00:01Z", "2027-01-02T00:00:01Z", "day"),
            (z(2026, 1, 1, 0, 30), z(2026, 1, 16, 6, 30), "hour"),
            ("0001-01-01T00:00:00Z", "9999-12-31T23:59:59.999999Z", "hour"),
        ):
            r = trends(c, s, UNKNOWN, start, end, bucket=bucket)
            assert refusal(r) == (422, "request_validation_failed"), (start, end)
            assert r.json()["error"]["details"][0] == {
                "location": ["query", "to"],
                "issue": "too_many_buckets",
                "message": "the range covers more than 366 buckets",
            }


def test_the_extremes_of_the_calendar_are_answered(tmp_path):
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        for start, end in (
            ("0001-01-01T00:00:00Z", "0001-01-02T12:00:00Z"),
            ("9999-12-30T12:00:00Z", "9999-12-31T23:59:59.999999Z"),
        ):
            r = trends(c, s, UNKNOWN, start, end)
            assert r.status_code == 200, r.text
            assert (len(r.json()), r.json()[0]["start"], r.json()[-1]["end"]) == (2, start, end)


@pytest.mark.parametrize("year", ["0001", "0099", "0999", "1000", "3000", "9999"])
def test_a_range_far_from_the_records_counts_none_of_them(tmp_path, year):
    """Stored times are compared as text, which is chronological only while every year has four digits."""
    with recording(tmp_path) as store:
        d = play(Recorder(store, **LIVE).boot(), "PPN")
        d.disconnect()
    got = ask(tmp_path, d.device_id, f"{year}-05-01T00:00:00Z", f"{year}-05-03T00:00:00Z")
    assert [counts(b) for b in got] == [(0, 0, 0, 0)] * 2


GOOD = {"device_id": UNKNOWN, "from": "2026-12-01T00:00:00Z", "to": "2026-12-02T00:00:00Z"}


@pytest.mark.parametrize(
    ("change", "location"),
    [
        ({"device_id": None}, "device_id"),
        ({"from": None}, "from"),
        ({"to": None}, "to"),
        ({"device_id": "dev_short"}, "device_id"),
        ({"device_id": UNKNOWN + "' OR 1=1 --"}, "device_id"),
        ({"device_id": "ses_" + "0" * 24}, "device_id"),
        ({"from": "2026-11-01"}, "from"),
        ({"from": "1764547200"}, "from"),
        ({"from": "2026-12-01T00:00:00"}, "from"),
        ({"from": "2026-12-01T00:00:00+01:00"}, "from"),
        ({"to": "2026-02-30T00:00:00Z"}, "to"),
        ({"to": "2026-12-02T24:00:00Z"}, "to"),
        ({"to": ""}, "to"),
        ({"bucket": "week"}, "bucket"),
        ({"bucket": "Day"}, "bucket"),
        ({"bucket": ""}, "bucket"),
        ({"origin": "live"}, "origin"),
        ({"origin": "Simulated"}, "origin"),
        ({"origin": "device_live,simulated"}, "origin"),
        ({"origin": "*"}, "origin"),
        ({"origin": ""}, "origin"),
        ({"to": "2026-12-01T00:00:00Z"}, "to"),  # an empty interval
        ({"to": "2026-11-30T00:00:00Z"}, "to"),
    ],
)
def test_a_request_that_is_not_valid_is_refused_and_not_repeated(tmp_path, change, location):
    query = {k: v for k, v in (GOOD | change).items() if v is not None}
    with analytics_client(tmp_path) as c:
        r = c.get(TRENDS, params=query, headers=headers(enrol(c)))
        assert refusal(r) == (422, "request_validation_failed")
        assert [d["location"] for d in r.json()["error"]["details"]] == [["query", location]]
        for value in change.values():
            assert not value or len(value) < 5 or value not in r.text


def test_the_bucket_is_a_day_unless_an_hour_is_asked_for(tmp_path):
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        assert len(trends(c, s, UNKNOWN, GOOD["from"], GOOD["to"]).json()) == 1
        assert len(trends(c, s, UNKNOWN, GOOD["from"], GOOD["to"], bucket="day").json()) == 1
        assert len(trends(c, s, UNKNOWN, GOOD["from"], GOOD["to"], bucket="hour").json()) == 24
