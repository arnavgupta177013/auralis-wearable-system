"""The summary of a recording session (get_session_analytics): what it counts and what it leaves out, where an alert
episode begins and ends, and how it agrees with the session's coverage and its stored windows.

Synthetic recordings through the real gate, store and application (tests/_analytics.py explains the patterns).
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from typing import Any

import pytest
from auralis_ble import protocol as P
from jsonschema import Draft202012Validator

from _analytics import (
    CALIBRATION_OUTCOMES,
    Consent,
    analytics_client,
    calibration,
    play,
    redeliver,
    summary,
    trends,
    window_body,
)
from _devices import enrol
from _sessions import STEP_MS, T0, Recorder, get, recording, walk
from _store import make_store
from auralis_backend.analytics.service import AnalyticsService
from auralis_backend.contracts.generate import documents
from auralis_backend.domain.application import SessionAnalytics
from auralis_backend.sessions.service import SessionService
from test_device_cancellation import principal

SIM = {"origin": "simulated"}


def analyse(tmp_path: Any, sid: str) -> dict[str, Any]:
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        r = summary(c, s, sid)
        assert r.status_code == 200, r.text
        body: dict[str, Any] = r.json()
        # whatever the recording: the summary agrees with the session, its windows and itself
        assert body["coverage"] == get(c, s, f"/{sid}").json()["coverage"]
        SessionAnalytics.model_validate_json(r.content)
        windows = body["coverage"]["windows"]
        positive = body["positive_smoothed_windows"]
        assert sum(e["windows"] for e in body["alert_episodes"]) == positive <= windows["valid"]
        assert body["positive_fraction_of_valid"] == (positive / windows["valid"] if windows["valid"] else None)
        return body


def recorded(tmp_path: Any, pattern: str, **kw: Any) -> str:
    with recording(tmp_path) as store:
        rec = play(Recorder(store, **kw).boot(), pattern)
        rec.disconnect()
        return rec.session_id


def episodes(body: dict[str, Any]) -> list[tuple[int, int, str]]:
    return [(e["first_device_seq"], e["last_device_seq"], e["interrupted_by"]) for e in body["alert_episodes"]]


def episodes_of(store: Any, sid: str) -> list[tuple[int, int, str]]:
    """The episodes of a session that is still being recorded, asked for without HTTP."""
    sessions = SessionService(storage_enabled=True)
    sessions.start(store, object())  # type: ignore[arg-type] - no annotation is written
    return episodes(json.loads(asyncio.run(AnalyticsService(sessions, Consent()).session_summary(principal(), sid))))


# --------------------------------------------------------------------------------------- the whole summary
def test_the_summary_states_every_number_with_its_denominator(tmp_path):
    with recording(tmp_path) as store:
        d = Recorder(store).boot()
        play(d, "RRNNPPPNWwNPP")
        calibration(calibration(calibration(d, "rejected"), "accepted"), "accepted")
        d.event().status().disconnect()
        d.lose(4)
        d.connect(inference_missed=4, disconnected_ms=20_000)
        play(d, "NN").disconnect()
        sid = d.session_id
    body = analyse(tmp_path, sid)
    schema = json.loads(documents()["openapi/implemented-v1.json"])
    Draft202012Validator(
        {"$ref": "#/components/schemas/SessionAnalytics", "components": schema["components"]}
    ).validate(body)
    assert body["session_id"] == sid
    assert body["coverage"] == {
        "windows": {"observed": 15, "valid": 11, "withheld": 2, "not_ready": 2},
        "expected_windows": 19,
        "missing_windows_reported": 4,
        "unobserved_ms": 20_000,
        "valid_fraction_of_observed": 11 / 15,
    }
    assert body["positive_smoothed_windows"] == 5
    assert body["positive_fraction_of_valid"] == 5 / 11  # not 5/15 and not 5/19
    assert episodes(body) == [(4, 6, "none"), (11, 12, "data_gap")]
    for e in body["alert_episodes"]:
        assert (e["session_id"], e["kind"]) == (sid, "smoothed_model_alert")
        assert e["interpretation"] == "pattern_resembling_laboratory_stressor_response"
    assert body["withheld_reasons"] == [
        {"reason": "ppg_contact", "windows": 2},  # one window carries both reasons
        {"reason": "eda_flat", "windows": 1},
    ]
    assert body["calibration_outcomes"] == {"accepted": 2, "rejected": 1}
    assert body["gaps"] == 2
    text = " ".join(body["limitations"])
    assert "4 of 15 observed windows were not valid, 4 were reported missing" in text
    assert "20 s without a connection were not observed" in text
    assert "does not diagnose" in text
    assert "(simulated)" in text


@pytest.mark.parametrize(
    ("pattern", "positive", "share", "valid"),
    [
        ("", 0, None, 0),
        ("WWw", 0, None, 0),
        ("RRR", 0, None, 0),
        ("WRx", 0, None, 0),
        ("NNN", 0, 0.0, 3),
        ("PPP", 3, 1.0, 3),
        ("PWRN", 1, 0.5, 2),
    ],
)
def test_a_share_is_of_valid_windows_and_null_without_any(tmp_path, pattern, positive, share, valid):
    body = analyse(tmp_path, recorded(tmp_path, pattern))
    assert body["coverage"]["windows"]["valid"] == valid
    assert body["positive_smoothed_windows"] == positive
    assert body["positive_fraction_of_valid"] == share
    assert (body["positive_fraction_of_valid"] is None) == (valid == 0)


# ------------------------------------------------------------------------------------------------ episodes
@pytest.mark.parametrize(
    ("pattern", "expected"),
    [
        ("NNNN", []),
        ("NPN", [(1, 1, "none")]),
        ("NPPPN", [(1, 3, "none")]),
        ("PNPPNP", [(0, 0, "none"), (2, 3, "none"), (5, 5, "session_end")]),
        ("PPWPP", [(0, 1, "withheld_window"), (3, 4, "session_end")]),
        ("PPwN", [(0, 1, "withheld_window")]),
        ("PRP", [(0, 0, "not_ready"), (2, 2, "session_end")]),
        # what follows directly decides, whatever comes after it
        ("PRWP", [(0, 0, "not_ready"), (3, 3, "session_end")]),
        ("PWRP", [(0, 0, "withheld_window"), (3, 3, "session_end")]),
        ("PRxPxRP", [(0, 0, "not_ready"), (3, 3, "data_gap"), (6, 6, "session_end")]),
        ("PRPRPWPN", [(0, 0, "not_ready"), (2, 2, "not_ready"), (4, 4, "withheld_window"), (6, 6, "none")]),
        ("PPxPP", [(0, 1, "data_gap"), (3, 4, "session_end")]),
        ("PxxxN", [(0, 0, "data_gap")]),
        ("PxW", [(0, 0, "data_gap")]),
        ("WWPW", [(2, 2, "withheld_window")]),
        ("WWWW", []),
        ("PPPP", [(0, 3, "session_end")]),
    ],
)
def test_an_episode_is_an_unbroken_run_of_positive_windows(tmp_path, pattern, expected):
    assert episodes(analyse(tmp_path, recorded(tmp_path, pattern))) == expected


def test_the_smoothed_decision_counts_and_not_that_of_the_window_alone(tmp_path):
    with recording(tmp_path) as store:
        d = play(Recorder(store, origin="device_live").boot(), "ppPnnp").disconnect()
        sid = d.session_id
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        body = summary(c, s, sid).json()
        (day,) = trends(c, s, d.device_id, "2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z").json()
    assert [(e["first_device_seq"], e["last_device_seq"]) for e in body["alert_episodes"]] == [(2, 4)]
    assert body["positive_smoothed_windows"] == day["positive_smoothed_windows"] == 3
    assert body["positive_fraction_of_valid"] == day["positive_fraction_of_valid"] == 0.5


def test_a_reconnection_without_a_missing_window_does_not_end_an_episode(tmp_path):
    with recording(tmp_path) as store:
        d = play(Recorder(store).boot(), "NPP")
        d.disconnect().later(seconds=3).connect()
        play(d, "PPN").disconnect()
        sid = d.session_id
    assert episodes(analyse(tmp_path, sid)) == [(1, 4, "none")]


def test_an_episode_never_continues_over_windows_nobody_received(tmp_path):
    with recording(tmp_path) as store:
        d = play(Recorder(store).boot(), "PP")
        d.disconnect().lose(1).connect(inference_missed=1, disconnected_ms=5000)
        play(d, "PP").disconnect()
        sid = d.session_id
    body = analyse(tmp_path, sid)
    assert episodes(body) == [(0, 1, "data_gap"), (3, 4, "session_end")]
    assert body["coverage"]["missing_windows_reported"] == 1


def test_a_loss_the_device_reported_ends_the_last_episode_before_a_later_window_arrives(tmp_path):
    """Nothing is stored after the run, but the next session start states that windows followed it."""
    with recording(tmp_path) as store:
        d = play(Recorder(store).boot(), "PP")
        d.disconnect().lose(3).connect(inference_missed=3, disconnected_ms=15_000)
        d.disconnect()
        sid = d.session_id
    assert episodes(analyse(tmp_path, sid)) == [(0, 1, "data_gap")]


def test_the_end_of_an_episode_stays_what_it_was_when_the_boot_identifier_is_used_again(tmp_path):
    """What followed the run is read from the session's own records, which never change, and not from what the gateway
    remembers about the boot identifier, which a later boot replaces."""
    with recording(tmp_path) as store:
        d = play(Recorder(store).boot(), "PP")
        sid = d.session_id
        d.disconnect().lose(3).connect(inference_missed=3, disconnected_ms=15_000)
        d.disconnect()
        d.seq = d.event_seq = d.ble_session = 0
        d.h.now_ms = 1000
        play(d.connect(), "N").disconnect()
        assert d.session_id != sid
    assert episodes(analyse(tmp_path, sid)) == [(0, 1, "data_gap")]


def test_episodes_never_cross_a_boot_a_generation_or_a_device(tmp_path):
    with recording(tmp_path) as store:
        a, b = Recorder(store, "peer-a"), Recorder(store, "peer-b")
        play(a.boot(), "NPP")
        first = a.session_id
        play(b.boot(), "PPPP")
        a.disconnect()
        a.seq = a.event_seq = a.ble_session = 0  # the same boot identifier with a clock that starts again
        a.h.now_ms = 1000
        a.connect()
        play(a, "PPN")
        second = a.session_id
        play(a.boot(), "P")
        third, other = a.session_id, b.session_id
        a.disconnect()
        b.disconnect()
    assert len({first, second, third, other}) == 4
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        assert len({x["boot_id"] for x in walk(c, s, **SIM)}) == 3
        got = {sid: episodes(summary(c, s, sid).json()) for sid in (first, second, third, other)}
    assert got[second] == [(0, 1, "none")]
    assert got[third] == [(0, 0, "session_end")]
    assert got[other] == [(0, 3, "session_end")]
    assert [e[:2] for e in got[first]] == [(1, 2)]


def test_a_late_window_closes_the_gap_it_belongs_to(tmp_path):
    with recording(tmp_path) as store:
        d = play(Recorder(store).boot(), "PPxPPN")
        before = d.session_id
        end = d.h.now_ms - 3 * STEP_MS
        d.h.now_ms += 1
        redeliver(d, 2, "P", end)
        d.disconnect()
        with store.reader().snapshot() as conn:
            assert conn.exec_driver_sql("SELECT count(*) FROM records WHERE record_type = 'inference'").scalar() == 6
    assert episodes(analyse(tmp_path, before)) == [(0, 4, "none")]


def test_an_open_session_that_ends_in_an_alert_says_that_it_can_still_change(tmp_path):
    with recording(tmp_path) as store:
        d = play(Recorder(store).boot(), "NPP")
        sid = d.session_id
    body = analyse(tmp_path, sid)
    assert episodes(body) == [(1, 2, "session_end")]
    assert "still open" in body["limitations"][-1]
    store = make_store(tmp_path / "store")
    try:
        d2 = Recorder(store)
        d2.boot().disconnect()  # a new boot closes the earlier session
    finally:
        store.close()
    body = analyse(tmp_path, sid)
    assert episodes(body) == [(1, 2, "session_end")]
    assert not any("still open" in x for x in body["limitations"])


def test_an_episode_is_dated_by_the_bounds_of_its_first_and_last_window(tmp_path):
    with recording(tmp_path) as store:
        d = play(Recorder(store).boot(), "NPPPN", step_s=5)
        d.disconnect()
        sid = d.session_id
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        records = walk(c, s, f"/{sid}/inferences")
        interval = summary(c, s, sid).json()["alert_episodes"][0]["interval"]
    assert interval == {
        "earliest": records[1]["window_end"]["earliest"],
        "latest": records[3]["window_end"]["latest"],
        "method": "receipt_bounded_provisional_delivery_limit",
    }
    assert datetime.fromisoformat(interval["latest"]) - datetime.fromisoformat(interval["earliest"]) >= timedelta(
        seconds=10
    )


def test_a_gateway_clock_set_back_inside_an_episode_claims_no_lower_bound(tmp_path):
    with recording(tmp_path) as store:
        d = play(Recorder(store).boot(), "PP", step_s=5)
        d.later(hours=-2)
        play(d, "PPN", step_s=5).disconnect()
        sid = d.session_id
    body = analyse(tmp_path, sid)
    (episode,) = body["alert_episodes"]
    assert episodes(body) == [(0, 3, "none")]
    assert episode["interval"]["earliest"] is None
    assert episode["interval"]["method"] == "receipt_upper_bound_only"
    assert datetime.fromisoformat(episode["interval"]["latest"]) >= T0 + timedelta(seconds=5)


def test_many_episodes_are_all_returned_in_device_order(tmp_path):
    pattern = "PNPWPxPR" * 130  # 520 episodes: more than one batch of the query that dates them
    body = analyse(tmp_path, recorded(tmp_path, pattern))
    expected = []
    for i in range(0, len(pattern), 8):
        expected += [(i, i, "none"), (i + 2, i + 2, "withheld_window")]
        expected += [(i + 4, i + 4, "data_gap"), (i + 6, i + 6, "not_ready")]
    assert episodes(body) == expected


@pytest.mark.parametrize(("letter", "reason"), [("R", "not_ready"), ("W", "withheld_window"), ("N", "none")])
def test_what_ended_an_episode_is_what_was_stored_first_whenever_it_arrived(tmp_path, letter, reason):
    """Late, after a reconnection, delivered again with another content, with the gateway clock set back, and before
    another boot whose first window has the same number."""
    with recording(tmp_path) as store:
        d = play(Recorder(store).boot(), "PPxP")
        sid, late = d.session_id, d.h.now_ms - STEP_MS
        assert episodes_of(store, sid) == [(0, 1, "data_gap"), (3, 3, "session_end")]
        d.disconnect().later(hours=-3).connect()
        d.h.now_ms += 1
        redeliver(d, 2, letter, late)
        for other in "RWN":
            redeliver(d, 2, other, d.h.now_ms + 1)
        play(d.boot(), "PPRP").disconnect()
        second = d.session_id
        assert episodes_of(store, sid) == [(0, 1, reason), (3, 3, "session_end")]
        assert episodes_of(store, second) == [(0, 1, "not_ready"), (3, 3, "session_end")]
    assert episodes(analyse(tmp_path, sid)) == [(0, 1, reason), (3, 3, "session_end")]


def test_an_open_episode_ends_when_the_device_is_not_ready_any_more(tmp_path):
    with recording(tmp_path) as store:
        d = play(Recorder(store).boot(), "NPP")
        assert episodes_of(store, d.session_id) == [(1, 2, "session_end")]
        play(d, "R")
        assert episodes_of(store, d.session_id) == [(1, 2, "not_ready")]
        play(d, "PP")
        assert episodes_of(store, d.session_id) == [(1, 2, "not_ready"), (4, 5, "session_end")]
        d.disconnect()


# ---------------------------------------------------------------------------------- duplicates and conflicts
def test_an_identical_redelivery_changes_nothing(tmp_path):
    with recording(tmp_path) as store:
        d = play(Recorder(store).boot(), "NP")
        body = window_body("P", 1, d.h.now_ms)
        d.commit(d.send(P.T_INFERENCE, body))
        play(d, "PN").disconnect()
        sid = d.session_id
    got = analyse(tmp_path, sid)
    assert got["coverage"]["windows"]["observed"] == 4
    assert episodes(got) == [(1, 2, "none")]


@pytest.mark.parametrize("letter", ["P", "N", "W", "R"])
def test_a_conflicting_redelivery_is_disclosed_and_the_first_delivery_counts(tmp_path, letter):
    with recording(tmp_path) as store:
        d = play(Recorder(store).boot(), "NPWP")
        end = d.h.now_ms
        for seq in range(4):
            redeliver(d, seq, letter, end + 1)
        d.disconnect()
        with store.reader().snapshot() as conn:
            assert conn.exec_driver_sql("SELECT sum(is_conflict) FROM records").scalar() == 4
        sid = d.session_id
    got = analyse(tmp_path, sid)
    assert got["coverage"]["windows"] == {"observed": 4, "valid": 3, "withheld": 1, "not_ready": 0}
    assert episodes(got) == [(1, 1, "withheld_window"), (3, 3, "session_end")]
    assert got["withheld_reasons"] == [{"reason": "ppg_contact", "windows": 1}]
    assert any(x.startswith("4 conflicting re-deliveries") for x in got["limitations"])


def test_every_calibration_outcome_is_counted_under_its_own_name(tmp_path):
    with recording(tmp_path) as store:
        d = Recorder(store).boot()
        for i, outcome in enumerate(sorted(CALIBRATION_OUTCOMES), 1):
            for _ in range(i):
                calibration(d, outcome)
        d.event(n=3).disconnect()
        sid = d.session_id
    got = analyse(tmp_path, sid)
    assert got["calibration_outcomes"] == {o: i for i, o in enumerate(sorted(CALIBRATION_OUTCOMES), 1)}


@pytest.mark.parametrize(
    ("origin", "sentence"),
    [
        ("device_live", "has not been verified for this record set."),
        ("device_synthetic", "synthetic test data"),
        ("simulated", "(simulated)"),
    ],
)
def test_the_limitations_name_the_origin_of_the_records(tmp_path, origin, sentence):
    body = analyse(tmp_path, recorded(tmp_path, "NP", origin=origin))
    assert sum(sentence in x for x in body["limitations"]) == 1
