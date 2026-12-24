"""Session history over HTTP: listing, retrieval, stored records, gaps, filters, pagination and isolation
(application-api-contract.md section 1.3; api/sessions.py, sessions/service.py, persistence/sessions.py).

Synthetic recordings in an encrypted temporary store (``_sessions.Recorder``); no transport, no device.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from auralis_ble import protocol as P
from jsonschema import Draft202012Validator

import _wire as W
from _auth import BROWSER
from _devices import KEY, bearer, enrol, headers, restrict
from _sessions import (
    API,
    CHILDREN,
    NOTE,
    T0,
    Recorder,
    annotate,
    get,
    history_client,
    live_recorder,
    pages,
    recording,
    refusal,
    service,
    walk,
)
from auralis_backend.auth.policy import OPERATION_POLICIES, ResourceAccess
from auralis_backend.contracts.api_models import EMITTED_ERROR_CODES, ErrorCode
from auralis_backend.domain.common import DataOrigin
from auralis_backend.persistence.store import iso

UNKNOWN = "ses_" + "0" * 24
CONTRACTS = Path(__file__).resolve().parents[1] / "contracts"
NOT_FOUND = (404, "session_not_found")
SIM = {"origin": "simulated"}


def z(dt: datetime) -> str:
    return iso(dt)


def conforms(schema: str, value: Any) -> None:
    Draft202012Validator(json.loads((CONTRACTS / "schemas" / f"{schema}.schema.json").read_text("utf-8"))).validate(
        value
    )


@pytest.fixture
def full(tmp_path):
    """One closed and one open session of a simulated device with every kind of record, a loss and a reconnection."""
    with recording(tmp_path) as store:
        d = Recorder(store)
        d.boot().windows(3).windows(2, "withheld").windows(1, "not_ready").status(2).event()
        d.lose(4).windows(2).event("event_alert_activated").disconnect()
        first = d.session_id
        d.later(hours=1).h.now_ms += 60_000
        d.seq += 12  # produced while no session was open: the device counts them
        d.connect(disconnected_ms=60_000, inference_missed=12).windows(1).disconnect()
        d.later(hours=1).boot().windows(2)
        second = d.session_id
    return tmp_path, first, second, d.device_id


# -------------------------------------------------------------------------------------------- what is served
def test_every_operation_serves_what_was_recorded_and_conforms_to_its_schema(full):
    tmp_path, first, second, device_id = full
    with history_client(tmp_path) as c:
        s = enrol(c)
        listed = walk(c, s, **SIM)
        assert [x["session_id"] for x in listed] == [second, first]
        for x in listed:
            conforms("RecordingSession", x)
            assert get(c, s, f"/{x['session_id']}").json() == x
        one = listed[1]
        assert (one["device_id"], one["origin"], one["open"], one["connections"]) == (device_id, "simulated", False, 2)
        assert (one["firmware_version"], one["protocol_version"]) == (W.Info().fw_version, "1.3")
        assert one["hardware_line"] == "perfboard_p4_as_built"
        assert one["model_identity"].endswith("/f52d357a")
        assert one["local_utc_offset_minutes"] == 60
        assert listed[0]["open"] is True
        for child, schema in {
            "inferences": "InferenceWindowRecord",
            "device-status": "DeviceStatusRecord",
            "events": "DeviceEventRecord",
            "gaps": "DataGap",
        }.items():
            items = walk(c, s, f"/{first}/{child}")
            assert items, child
            for item in items:
                conforms(schema, item)


def test_the_payloads_are_the_committed_ones(full):
    tmp_path, first, second, _ = full
    with history_client(tmp_path) as c:
        s = enrol(c)
        store = service(c).store
        for child, kind in (("inferences", "inference"), ("device-status", "device_status"), ("events", "event")):
            with store.reader().snapshot() as conn:
                stored = conn.exec_driver_sql(
                    "SELECT payload_json FROM records r JOIN recording_sessions s ON s.id = r.recording_session_pk "
                    "WHERE s.session_id = ? AND record_type = ? ORDER BY r.id",
                    (first, kind),
                ).scalars()
                expected = [json.loads(p) for p in stored]
            assert walk(c, s, f"/{first}/{child}") == expected
        for sid in (first, second):
            with store.reader().snapshot() as conn:
                stored = conn.exec_driver_sql(
                    "SELECT payload_json FROM gaps g JOIN recording_sessions s ON s.id = g.recording_session_pk "
                    "WHERE s.session_id = ? ORDER BY g.id",
                    (sid,),
                ).scalars()
                expected = [json.loads(p) for p in stored]
            assert walk(c, s, f"/{sid}/gaps") == expected


def test_coverage_counts_what_was_received_and_what_was_reported_missing(full):
    tmp_path, first, second, _ = full
    with history_client(tmp_path) as c:
        s = enrol(c)
        assert get(c, s, f"/{first}").json()["coverage"] == {
            "windows": {"observed": 9, "valid": 6, "withheld": 2, "not_ready": 1},
            "expected_windows": 25,  # 6 + 4 lost + 2 + 12 missed + 1
            "missing_windows_reported": 16,
            "unobserved_ms": 60_000,
            "valid_fraction_of_observed": 6 / 9,
        }
        assert get(c, s, f"/{second}").json()["coverage"] == {
            "windows": {"observed": 2, "valid": 2, "withheld": 0, "not_ready": 0},
            "expected_windows": 2,
            "missing_windows_reported": 0,
            "unobserved_ms": None,  # the device has reported no duration: unknown, not zero
            "valid_fraction_of_observed": 1.0,
        }


def test_gaps_are_listed_as_detected_with_unknown_positions_left_null(full):
    tmp_path, first, _, _ = full
    with history_client(tmp_path) as c:
        gaps = walk(c, enrol(c), f"/{first}/gaps")
    seen = [(g["kind"], g["records_missing"], g["first_missing_seq"], g["last_missing_seq"]) for g in gaps]
    assert ("inference_sequence_gap", 4, 6, 9) in seen
    assert ("device_reported_missed", 12, None, None) in seen  # a count without a position is not given one
    (away,) = [g for g in gaps if g["kind"] == "disconnected_interval"]
    assert (away["records_missing"], away["device_duration_ms"], away["interval"]) == (None, 60_000, None)


def test_a_withheld_value_is_null_never_zero(full):
    tmp_path, first, _, _ = full
    with history_client(tmp_path) as c:
        s = enrol(c)
        windows = {st: walk(c, s, f"/{first}/inferences", state=st) for st in ("valid", "withheld", "not_ready")}
        assert refusal(get(c, s, f"/{first}/inferences", state="suppressed")) == (422, "request_validation_failed")
    assert {k: len(v) for k, v in windows.items()} == {"valid": 6, "withheld": 2, "not_ready": 1}
    for state, items in windows.items():
        for item in items:
            w = item["window"]
            assert w["inference"]["state"] == state
            assert (w["score"]["logit"] is None) == (state != "valid")
            assert (w["decision"]["window_alert"] is None) == (state != "valid")
    # the filter keeps the device order
    assert [w["window"]["device_seq"] for w in windows["valid"]] == [0, 1, 2, 10, 11, 24]


def test_events_are_filtered_by_kind(full):
    tmp_path, first, _, _ = full
    with history_client(tmp_path) as c:
        s = enrol(c)
        assert [e["event"]["payload"]["kind"] for e in walk(c, s, f"/{first}/events")] == ["button", "alert_state"]
        assert [e["event"]["event_seq"] for e in walk(c, s, f"/{first}/events", kind="alert_state")] == [1]
        assert walk(c, s, f"/{first}/events", kind="no_such_kind") == []
        assert refusal(get(c, s, f"/{first}/events", kind="Button!")) == (422, "request_validation_failed")


# --------------------------------------------------------------------------------------------- incomplete sessions
def test_sessions_without_windows_and_an_empty_history(tmp_path):
    with recording(tmp_path) as store:
        d = Recorder(store)
        d.boot()
        bare = d.session_id
        d.boot().status().event()
        partial = d.session_id
    with history_client(tmp_path) as c:
        s = enrol(c)
        empty = {"items": [], "page": {"next_cursor": None, "has_more": False, "limit": 50}}
        assert get(c, s).json() == empty  # nothing is device_live
        for child in CHILDREN:
            assert get(c, s, f"/{bare}/{child}").json()["items"] == [], child
        for sid in (bare, partial):
            assert get(c, s, f"/{sid}").json()["coverage"] == {
                "windows": {"observed": 0, "valid": 0, "withheld": 0, "not_ready": 0},
                "expected_windows": None,
                "missing_windows_reported": 0,
                "unobserved_ms": None,
                "valid_fraction_of_observed": None,
            }
        assert get(c, s, f"/{partial}/inferences").json()["items"] == []
        assert len(walk(c, s, f"/{partial}/device-status")) == len(walk(c, s, f"/{partial}/events")) == 1


def test_a_session_keeps_its_identity_through_reconnections_restarts_and_long_absence(tmp_path):
    with recording(tmp_path) as store:
        d = Recorder(store)
        d.boot().windows(2).disconnect()
        first = d.session_id
        other = Recorder(store, "peer-synthetic-02")
        other.boot().windows(1)
    with history_client(tmp_path) as c:
        s = enrol(c)
        before = get(c, s, f"/{first}").json()
        assert before["open"] is True  # disconnected, but the boot can still resume: no end is invented
    with recording(tmp_path) as store:  # a restart; the device returns three days later in the same boot
        d2 = Recorder(store, start=T0 + timedelta(days=3))
        d2.info, d2.seq, d2.ble_session, d2.h.now_ms = d.info, d.seq, d.ble_session, d.h.now_ms
        known = store.ensure_device(d2.ref.transport_kind, "peer-synthetic-01")
        d2.h.link.restore(last_compatible_identity=None, boots=known.boots)
        d2.connect().windows(1)
        assert d2.session_id == first
    with history_client(tmp_path) as c:
        s = enrol(c)
        after = get(c, s, f"/{first}").json()
        assert after["first_received_at"] == before["first_received_at"]
        assert (after["connections"], after["coverage"]["windows"]["observed"]) == (2, 3)
        assert {x["device_id"] for x in walk(c, s, **SIM)} == {d.device_id, other.device_id}
        assert len(walk(c, s, **SIM)) == 2


def test_a_revoked_device_keeps_its_history_but_its_session_is_not_open(tmp_path):
    with recording(tmp_path) as store:
        d = Recorder(store)
        d.boot().windows(1)
        sid, dev = d.session_id, d.device_id
    with history_client(tmp_path) as c:
        s = enrol(c, scopes=["read", "write", "admin"])
        assert get(c, s, f"/{sid}").json()["open"] is True
        assert c.post(f"/api/v1/devices/{dev}/revocation", headers=bearer(s)).status_code == 200
        assert get(c, s, f"/{sid}").json()["open"] is False
        assert [x["session_id"] for x in walk(c, s, **SIM)] == [sid]
        assert len(walk(c, s, f"/{sid}/inferences")) == 1
        assert annotate(c, s, sid).status_code == 201


def test_a_conflicting_redelivery_is_listed_beside_the_record_and_not_counted_twice(tmp_path):
    with recording(tmp_path) as store:
        d = Recorder(store)
        d.boot().windows(2)
        d.seq, t = 1, d.h.now_ms
        r = d.send(P.T_INFERENCE, W.withheld_body(seq=1, window_end_ms=t))
        d.commit(r)
        d.seq = 2
        d.windows(1)
        sid = d.session_id
    with history_client(tmp_path) as c:
        s = enrol(c)
        items = walk(c, s, f"/{sid}/inferences", limit=1)
        assert [i["window"]["device_seq"] for i in items] == [0, 1, 1, 2]
        assert items[1]["provenance"]["record_key"] == items[2]["provenance"]["record_key"]
        assert [items[1]["window"]["inference"]["state"], items[2]["window"]["inference"]["state"]] == [
            "valid",
            "withheld",
        ]
        assert get(c, s, f"/{sid}").json()["coverage"]["windows"] == {
            "observed": 3,
            "valid": 3,
            "withheld": 0,
            "not_ready": 0,
        }


# -------------------------------------------------------------------------------------------- listing filters
@pytest.fixture
def many(tmp_path):
    """Seven sessions of two devices, starting one hour apart; the third and fourth start at one instant."""
    with recording(tmp_path) as store:
        a = Recorder(store, "peer-a")
        b = Recorder(store, "peer-b")
        started = []
        for i, d in enumerate((a, b, a, b, a, a, b)):
            d.clock.now = T0 + timedelta(hours=min(i, 2) if i < 4 else i)
            d.boot().windows(1)
            started.append(d.session_id)
        with store.transaction() as conn:
            conn.exec_driver_sql(
                "UPDATE recording_sessions SET first_received_at = "
                "(SELECT first_received_at FROM recording_sessions WHERE session_id = ?) WHERE session_id = ?",
                (started[2], started[3]),
            )
    return tmp_path, started, a.device_id, b.device_id


@pytest.mark.parametrize("limit", [1, 2, 3, 7, 500])
def test_sessions_are_listed_newest_first_exactly_once_for_every_page_size(many, limit):
    tmp_path, started, _, _ = many
    with history_client(tmp_path) as c:
        s = enrol(c)
        got = pages(c, s, limit=limit, **SIM)
        assert [x["session_id"] for p in got for x in p] == started[::-1]  # equal starts: the later row first
        assert all(len(p) == limit for p in got[:-1])
        assert len(got) == -(-len(started) // limit)


def test_sessions_are_filtered_by_device_and_half_open_interval(many):
    tmp_path, started, a, b = many
    with history_client(tmp_path) as c:
        s = enrol(c)

        def ids(**params: Any) -> list[str]:
            return [x["session_id"] for x in walk(c, s, limit=2, **SIM, **params)]

        assert ids(device_id=a) == [started[i] for i in (5, 4, 2, 0)]
        assert ids(device_id=b) == [started[i] for i in (6, 3, 1)]
        assert ids(device_id="dev_" + "0" * 24) == []
        boundary = get(c, s, f"/{started[4]}").json()["first_received_at"]
        assert ids(started_after=boundary) == started[:3:-1]  # inclusive
        assert ids(started_before=boundary) == started[3::-1]  # exclusive: the two intervals partition the list
        same = get(c, s, f"/{started[2]}").json()["first_received_at"]
        assert ids(started_after=same, started_before=boundary) == [started[3], started[2]]
        assert ids(started_after=z(T0 + timedelta(days=9))) == []


@pytest.mark.parametrize(
    ("params", "issue"),
    [
        ({"started_after": "2026-12-02T00:00:00Z", "started_before": "2026-12-01T00:00:00Z"}, "invalid_range"),
        ({"started_after": "2026-12-01T00:00:00Z", "started_before": "2026-12-01T00:00:00Z"}, "invalid_range"),
        ({"started_after": "2026-12-01T00:00:00"}, "value_error"),
        ({"started_after": "2026-12-01T02:00:00+02:00"}, "value_error"),
        ({"started_after": "2026-12-01T00:00:00+00:00"}, "value_error"),
        ({"started_before": "1764547200"}, "value_error"),
        ({"started_before": "2026-12-01"}, "value_error"),
        ({"started_before": "2026-02-30T00:00:00Z"}, "datetime_from_date_parsing"),
        ({"origin": "live"}, "literal_error"),
        ({"device_id": "peer-a"}, "string_pattern_mismatch"),
        ({"limit": 0}, "greater_than_equal"),
        ({"limit": 501}, "less_than_equal"),
        ({"cursor": "short"}, "string_too_short"),
        ({"started_afer": "2026-12-01T00:00:00Z"}, "extra_forbidden"),
        ({"origin": ["simulated", "device_live"]}, "repeated_parameter"),
    ],
)
def test_invalid_filters_are_refused_without_echoing_them(tmp_path, params, issue):
    with history_client(tmp_path) as c:
        r = get(c, enrol(c), **params)
        assert refusal(r) == (422, "request_validation_failed")
        issues = [d["issue"] for d in r.json()["error"]["details"]]
        assert issues == [issue] or issue in ("datetime_from_date_parsing", "string_too_short")
        for submitted in ("+02:00", "1764547200", "2026-02-30", "peer-a", "started_afer"):
            assert submitted not in r.text


def test_unknown_parameters_are_refused_on_every_operation_after_authorisation(full):
    tmp_path, first, _, _ = full
    with history_client(tmp_path) as c:
        s = enrol(c)
        for path in ("", f"/{first}", *(f"/{first}/{child}" for child in CHILDREN)):
            assert refusal(get(c, s, path, page=2)) == (422, "request_validation_failed"), path
            assert c.get(API + path, params={"page": 2}).status_code == 401, path
        r = c.post(f"{API}/{first}/annotations", params={"page": 2}, json=NOTE, headers=bearer(s))
        assert refusal(r) == (422, "request_validation_failed")
        exporter = enrol(c, scopes=["export"])
        assert refusal(get(c, exporter, page=2)) == (403, "forbidden")


def test_origins_are_never_mixed_and_default_to_live(tmp_path):
    with recording(tmp_path) as store:
        ids = {}
        for origin in ("device_live", "device_synthetic", "simulated"):
            d = Recorder(store, f"peer-{origin}", origin=origin)
            d.boot().windows(1)
            ids[origin] = d.session_id
    with history_client(tmp_path) as c:
        s = enrol(c)
        assert [x["session_id"] for x in walk(c, s)] == [ids["device_live"]]
        for origin, sid in ids.items():
            (only,) = walk(c, s, origin=origin)
            assert (only["session_id"], only["origin"]) == (sid, origin)
            assert walk(c, s, f"/{sid}/inferences")[0]["provenance"]["origin"] == origin


def test_a_clock_set_back_changes_the_list_position_but_not_the_order_inside_a_session(tmp_path):
    """Sessions are ordered by the gateway clock as it was; records by the device. Neither is corrected."""
    with recording(tmp_path) as store:
        d = Recorder(store)
        d.boot().windows(2)
        first = d.session_id
        d.clock.now -= timedelta(days=1)
        d.windows(2).boot().windows(1)
        second = d.session_id
    with history_client(tmp_path) as c:
        s = enrol(c)
        assert [x["session_id"] for x in walk(c, s, **SIM)] == [first, second]
        windows = walk(c, s, f"/{first}/inferences")
        assert [w["window"]["device_seq"] for w in windows] == [0, 1, 2, 3]
        assert windows[2]["provenance"]["received_at"] < windows[1]["provenance"]["received_at"]
        session = get(c, s, f"/{first}").json()
        assert session["last_received_at"] == windows[1]["provenance"]["received_at"]


# ------------------------------------------------------------------------------------------------ pagination
@pytest.fixture
def paged(tmp_path):
    with recording(tmp_path) as store:
        d = Recorder(store)
        d.boot()
        for i in range(5):
            d.windows(1, "valid" if i % 2 == 0 else "withheld").status().event()
            d.lose(1)
        d.windows(1)
        sid = d.session_id
    return tmp_path, sid


@pytest.mark.parametrize("child", CHILDREN[:4])
def test_pages_of_every_list_partition_it(paged, child):
    tmp_path, sid = paged
    with history_client(tmp_path) as c:
        s = enrol(c)
        whole = get(c, s, f"/{sid}/{child}").json()
        assert whole["page"] == {"next_cursor": None, "has_more": False, "limit": 200}
        items = whole["items"]
        assert len(items) >= 5
        for limit in (1, 2, len(items) - 1, len(items), 500):
            got = pages(c, s, f"/{sid}/{child}", limit=limit)
            assert [i for p in got for i in p] == items, limit
            assert len(got) == -(-len(items) // limit)


def test_status_records_with_one_build_time_are_paged_by_their_row(tmp_path):
    with recording(tmp_path) as store:
        d = Recorder(store)
        d.boot()
        t = d.h.now_ms
        for name in ("status_battery_not_fitted", "status_power_interlock"):  # one build time, two records
            d.commit(d.send(P.T_DEVICE_STATUS, W.status_body(name), t_ms=t))
        d.commit(d.send(P.T_DEVICE_STATUS, W.status_body(), t_ms=t - 500))  # built earlier, received last
        sid = d.session_id
    with history_client(tmp_path) as c:
        s = enrol(c)
        built = [i["provenance"]["device_built_ms"] for i in walk(c, s, f"/{sid}/device-status", limit=1)]
        assert built == [t - 500, t, t]
        assert walk(c, s, f"/{sid}/device-status", limit=1) == walk(c, s, f"/{sid}/device-status")


def test_status_order_follows_the_device_clock_across_its_wraparound(tmp_path):
    with recording(tmp_path) as store:
        d = Recorder(store)
        d.boot()
        d.h.now_ms = 2**32 - 6000
        d.windows(1).status()
        before = d.h.now_ms
        for t in (4000, 9000):
            d.commit(d.send(P.T_DEVICE_STATUS, W.status_body(), t_ms=t))
        d.commit(d.send(P.T_INFERENCE, W.inference_body(seq=1, window_end_ms=4000), t_ms=9001))
        sid = d.session_id
    with history_client(tmp_path) as c:
        s = enrol(c)
        built = [i["provenance"]["device_built_ms"] for i in walk(c, s, f"/{sid}/device-status", limit=1)]
        assert built == [before, 4000, 9000]
        assert get(c, s, f"/{sid}").json()["coverage"]["expected_windows"] == 2  # 5 s apart across the wrap


def test_a_running_traversal_misses_nothing_present_and_repeats_nothing(paged):
    """Pages are not one snapshot: records appended meanwhile are reached, a session that starts meanwhile sorts
    before the traversal's first page and is not returned by it."""
    tmp_path, sid = paged
    with history_client(tmp_path) as c:
        s = enrol(c)
        rec = live_recorder(c, "peer-new")
        rec.boot().windows(3)
        path = f"/{rec.session_id}/inferences"
        first = get(c, s, path, limit=2).json()
        rec.windows(2)
        got, cursor = first["items"], first["page"]["next_cursor"]
        while cursor:
            page = get(c, s, path, limit=2, cursor=cursor).json()
            got, cursor = got + page["items"], page["page"]["next_cursor"]
        assert [w["window"]["device_seq"] for w in got] == [0, 1, 2, 3, 4]

        listing = get(c, s, limit=1, **SIM).json()
        newer = live_recorder(c, "peer-newer", start=T0 + timedelta(days=1))
        newer.boot()
        second = get(c, s, limit=1, cursor=listing["page"]["next_cursor"], **SIM).json()
        ids = {x["session_id"] for x in listing["items"] + second["items"]}
        assert ids == {sid, rec.session_id}
        assert second["page"]["next_cursor"] is None


# ---------------------------------------------------------------------------------------------------- cursors
def test_a_cursor_is_valid_only_for_the_list_it_came_from(full):
    tmp_path, first, second, device_id = full
    with history_client(tmp_path) as c:
        s = enrol(c)
        for _ in range(4):
            assert annotate(c, s, first).status_code == 201
        path = f"/{first}/inferences"
        cursor = get(c, s, path, limit=1).json()["page"]["next_cursor"]
        assert 16 <= len(cursor) <= 128
        assert get(c, s, path, limit=3, cursor=cursor).status_code == 200  # the page size may change
        invalid = (400, "cursor_invalid")
        others = [
            (f"/{first}/inferences", {"state": "valid"}),
            (f"/{second}/inferences", {}),
            (f"/{first}/events", {}),
            (f"/{first}/device-status", {}),
            (f"/{first}/gaps", {}),
            (f"/{first}/annotations", {}),
            ("", SIM),
        ]
        for other, params in others:
            assert refusal(get(c, s, other, cursor=cursor, **params)) == invalid, other
        listing = get(c, s, limit=1, **SIM).json()["page"]["next_cursor"]
        assert get(c, s, limit=1, cursor=listing, **SIM).status_code == 200
        for params in (
            {},
            {"origin": "device_synthetic"},
            SIM | {"device_id": device_id},
            SIM | {"started_after": "2026-01-01T00:00:00Z"},
            SIM | {"started_before": "2027-01-01T00:00:00Z"},
        ):
            assert refusal(get(c, s, cursor=listing, **params)) == invalid, params
        events = get(c, s, f"/{first}/events", limit=1).json()["page"]["next_cursor"]
        assert refusal(get(c, s, f"/{first}/events", kind="button", cursor=events)) == invalid
        flipped = ("A" if cursor[20] != "A" else "B").join((cursor[:20], cursor[21:]))
        assert refusal(get(c, s, path, cursor=flipped)) == invalid
        assert refusal(get(c, s, path, cursor=cursor[:-4])) == invalid


def test_a_cursor_belongs_to_one_client_and_its_access(full, monkeypatch):
    tmp_path, first, _, device_id = full
    path = f"/{first}/inferences"
    with history_client(tmp_path) as c:
        s = enrol(c)
        cursors = {
            path: get(c, s, path, limit=1).json()["page"]["next_cursor"],
            "": get(c, s, limit=1, **SIM).json()["page"]["next_cursor"],
        }
        other = enrol(c, "Second browser")
        for p, cursor in cursors.items():
            params = SIM if p == "" else {}
            assert refusal(get(c, other, p, cursor=cursor, **params)) == (400, "cursor_invalid")
        for access in (
            ResourceAccess(devices=frozenset({device_id})),
            ResourceAccess(origins=frozenset({DataOrigin.SIMULATED})),
        ):
            with monkeypatch.context() as m:
                restrict(c, m, access)
                assert get(c, s, path, limit=1).status_code == 200  # still visible, but another access
                for p, cursor in cursors.items():
                    params = SIM if p == "" else {}
                    assert refusal(get(c, s, p, cursor=cursor, **params)) == (400, "cursor_invalid")


def test_a_cursor_expires_after_a_day_and_with_the_cursor_epoch(full, monkeypatch):
    tmp_path, first, _, _ = full
    path = f"/{first}/inferences"
    with history_client(tmp_path) as c:
        s = enrol(c)
        svc = service(c)
        cursors = [
            (path, {}, get(c, s, path, limit=1).json()["page"]["next_cursor"]),
            ("", SIM, get(c, s, limit=1, **SIM).json()["page"]["next_cursor"]),
        ]
        real = svc._utc
        for hours, status in ((23, 200), (25, 410)):
            monkeypatch.setattr(svc, "_utc", lambda h=hours: real() + timedelta(hours=h))
            for p, params, cursor in cursors:
                assert get(c, s, p, cursor=cursor, **params).status_code == status
        monkeypatch.setattr(svc, "_utc", real)
        with svc.store.transaction() as conn:
            conn.exec_driver_sql("UPDATE storage_metadata SET value = '7' WHERE name = 'cursor_epoch'")
        for p, params, cursor in cursors:
            assert refusal(get(c, s, p, cursor=cursor, **params)) == (410, "cursor_expired")


# ------------------------------------------------------------------------------------- authorisation, isolation
OPERATIONS = [
    ("list_sessions", "GET", ""),
    ("get_session", "GET", "/{sid}"),
    *((f"list_session_{op}", "GET", "/{sid}/" + child) for op, child in zip(
        ("inferences", "status", "events", "gaps", "annotations"), CHILDREN, strict=True
    )),
    ("create_session_annotation", "POST", "/{sid}/annotations"),
]  # fmt: skip


@pytest.mark.parametrize(("operation", "method", "path"), OPERATIONS)
def test_every_operation_needs_a_credential_and_its_scope(full, operation, method, path):
    tmp_path, first, _, _ = full
    url = API + path.format(sid=first)
    body = NOTE if method == "POST" else None
    needed = "write" if operation == "create_session_annotation" else "read"
    policy = OPERATION_POLICIES[operation]
    assert (policy.status, policy.method, policy.scope.value) == ("implemented", method, needed)
    with history_client(tmp_path) as c:
        assert c.request(method, url, json=body).status_code == 401
        lacking = [x for x in ("read", "write", "export") if x != needed]
        r = c.request(method, url, json=body, headers=bearer(enrol(c, scopes=lacking)))
        assert refusal(r) == (403, "forbidden")
        r = c.request(method, url, json=body, headers=bearer(enrol(c, scopes=[needed])))
        assert r.status_code == (201 if method == "POST" else 200)


@pytest.mark.parametrize("hidden_by", ["device", "origin", "both"])
def test_an_inaccessible_session_is_answered_exactly_like_an_unknown_one(full, monkeypatch, hidden_by):
    tmp_path, first, _, _ = full
    other = frozenset({"dev_" + "0" * 24})
    access = ResourceAccess(
        devices=other if hidden_by != "origin" else None,
        origins=frozenset({DataOrigin.DEVICE_LIVE}) if hidden_by != "device" else frozenset(DataOrigin),
    )
    with history_client(tmp_path) as c:
        s = enrol(c)
        cursor = get(c, s, f"/{first}/inferences", limit=1).json()["page"]["next_cursor"]
        assert annotate(c, s, first, KEY).status_code == 201
        restrict(c, monkeypatch, access)

        def answer(r: Any) -> Any:
            body = r.json()
            body["error"].pop("correlation_id")
            return r.status_code, body, sorted(set(r.headers) - {"x-request-id"})

        for path in ("", *(f"/{child}" for child in CHILDREN)):
            hidden, unknown = get(c, s, f"/{first}{path}"), get(c, s, f"/{UNKNOWN}{path}")
            assert refusal(hidden) == NOT_FOUND
            assert answer(hidden) == answer(unknown), path
        # the access decision comes before the cursor, and before a replay
        assert refusal(get(c, s, f"/{first}/inferences", cursor=cursor)) == NOT_FOUND
        assert refusal(annotate(c, s, first, KEY)) == NOT_FOUND
        assert answer(annotate(c, s, first)) == answer(annotate(c, s, UNKNOWN))
        assert walk(c, s, **SIM) == []
        assert service(c).counters.get("access_refusals") >= 8


def test_a_restricted_list_never_reveals_hidden_sessions_through_pages_or_filters(many, monkeypatch):
    tmp_path, started, a, b = many
    with history_client(tmp_path) as c:
        s = enrol(c)
        restrict(c, monkeypatch, ResourceAccess(devices=frozenset({a})))
        got = pages(c, s, limit=2, **SIM)
        # full pages of accessible sessions: hidden ones neither shorten a page nor announce a further one
        assert [[x["session_id"] for x in p] for p in got] == [[started[5], started[4]], [started[2], started[0]]]
        assert get(c, s, device_id=b, **SIM).json() == get(c, s, device_id="dev_" + "0" * 24, **SIM).json()
        assert [x["session_id"] for x in walk(c, s, device_id=a, **SIM)] == [started[i] for i in (5, 4, 2, 0)]


def test_a_principal_without_live_access_gets_an_empty_default_list(tmp_path, monkeypatch):
    with recording(tmp_path) as store:
        Recorder(store, "peer-live", origin="device_live").boot()
        Recorder(store, "peer-sim").boot()
    with history_client(tmp_path) as c:
        s = enrol(c)
        restrict(c, monkeypatch, ResourceAccess(origins=frozenset({DataOrigin.SIMULATED})))
        assert walk(c, s) == []
        assert len(walk(c, s, **SIM)) == 1
        restrict(c, monkeypatch, ResourceAccess(devices=frozenset()))
        assert walk(c, s, **SIM) == []


def test_history_access_ends_with_the_credential(full):
    tmp_path, first, _, _ = full
    with history_client(tmp_path) as c:
        s = enrol(c)
        assert get(c, s, f"/{first}").status_code == 200
        assert c.post("/api/v1/auth/session/logout", headers=BROWSER).status_code in (200, 204)
        assert get(c, s, f"/{first}").status_code == 401
        assert annotate(c, s, first).status_code == 401


# --------------------------------------------------------------------------------------- limits and availability
def test_the_read_and_write_rate_limits_apply(full):
    tmp_path, first, _, _ = full
    with history_client(tmp_path, strict_limits=True) as c:
        s = enrol(c)
        writes = [annotate(c, s, first) for _ in range(8)]
        assert 429 in {r.status_code for r in writes}
        limited = next(r for r in writes if r.status_code == 429)
        assert "retry-after" in limited.headers
        # a malformed request is not a way around the limit
        reads = [get(c, s, f"/{first}", page=1).status_code for _ in range(80)]
        assert set(reads) == {422, 429}


def test_without_storage_the_history_is_unavailable_and_says_so():
    with history_client(None) as c:
        s = enrol(c)
        for r in (get(c, s), get(c, s, f"/{UNKNOWN}/gaps"), annotate(c, s, UNKNOWN)):
            assert refusal(r) == (503, "service_unavailable")
            assert r.json()["error"]["retryable"] is False
        ready = c.get("/health/ready").json()
        (comp,) = [x for x in ready["components"] if x["name"] == "session_history"]
        assert (comp["status"], comp["state"], comp["required"]) == ("disabled", "disabled", False)


def test_readiness_names_the_history_when_it_is_served(tmp_path):
    with history_client(tmp_path) as c:
        ready = c.get("/health/ready").json()
        (comp,) = [x for x in ready["components"] if x["name"] == "session_history"]
        assert (comp["status"], comp["state"]) == ("ready", "ready")


def test_a_failed_read_is_a_retryable_refusal_without_detail(full, monkeypatch):
    tmp_path, first, _, _ = full
    with history_client(tmp_path) as c:
        s = enrol(c)
        svc = service(c)

        def broken(*a: Any, **k: Any) -> Any:
            raise OSError("disk I/O error at C:/secret")

        monkeypatch.setattr(svc.repo, "find", broken)
        r = get(c, s, f"/{first}/gaps")
        assert refusal(r) == (503, "service_unavailable")
        assert (r.json()["error"]["retryable"], r.headers["retry-after"]) == (True, "5")
        assert "secret" not in r.text
        assert svc.counters.get("persistence_failures") == 1
        assert svc.in_flight == 0


def test_a_store_that_closed_makes_the_history_unavailable(full):
    tmp_path, _, _, _ = full
    with history_client(tmp_path) as c:
        s = enrol(c)
        svc = service(c)
        state, svc.store.state = svc.store.state, type(svc.store.state).RECOVERY_REQUIRED
        try:
            r = get(c, s, **SIM)
            status = svc.readiness()
        finally:
            svc.store.state = state
        assert r.json()["error"]["retryable"] is True
        assert status[2] == "storage_unavailable"


def test_reading_writes_nothing(full):
    tmp_path, first, _, _ = full
    with history_client(tmp_path) as c:
        s = enrol(c)
        store = service(c).store

        def version() -> Any:
            with store.reader().snapshot() as conn:
                tables = ("records", "gaps", "change_log", "recording_sessions", "user_annotations", "storage_events")
                counts = [conn.exec_driver_sql(f"SELECT count(*) FROM {t}").scalar_one() for t in tables]  # noqa: S608
                return conn.exec_driver_sql("PRAGMA data_version").scalar_one(), counts

        before = version()[1]
        for path in ("", f"/{first}", *(f"/{first}/{child}" for child in CHILDREN)):
            assert get(c, s, path).status_code == 200
        assert version()[1] == before


def test_session_not_found_is_an_emitted_code():
    assert ErrorCode.SESSION_NOT_FOUND in EMITTED_ERROR_CODES


def test_a_malformed_session_identifier_is_a_validation_error(tmp_path):
    with history_client(tmp_path) as c:
        s = enrol(c)
        for bad in ("ses_short", "dev_" + "0" * 24, "SES_" + "0" * 24):
            assert refusal(get(c, s, f"/{bad}")) == (422, "request_validation_failed")
        assert c.delete(f"{API}/{UNKNOWN}", headers=headers(s)).status_code == 405
