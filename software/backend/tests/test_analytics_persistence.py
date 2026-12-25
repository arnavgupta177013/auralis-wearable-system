"""Storage of the session analytics: revision 0005 on a populated database, the query plans and the number of queries,
and what retention, purge and restore leave of a summary (persistence/analytics.py,
migrations/versions/0005_session_analytics.py). Synthetic records, encrypted temporary stores."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from alembic.operations import Operations
from sqlalchemy import event as sa_event

from _analytics import analytics_client, calibration, play, redeliver, summary, trends
from _devices import enrol, on_loop
from _sessions import T0, Recorder, live_recorder, recording, refusal, store_dir
from _store import (
    FakeProtector,
    hours_counted_from_records,
    make_store,
    stored_hours,
    undo_session_analytics,
)
from auralis_backend.analytics.rules import trend_buckets
from auralis_backend.domain.common import DataOrigin
from auralis_backend.persistence.analytics import LOOKUP_BATCH, AnalyticsRepository, BucketCounts
from auralis_backend.persistence.schema import SCHEMA_REVISION, records
from auralis_backend.persistence.store import StorageConfig, TelemetryStore
from test_device_restore import backup, restore

CONTENT = (
    "window_hours",
    "records",
    "gaps",
    "change_log",
    "connections",
    "devices",
    "boots",
    "recording_sessions",
    "ingest_batches",
)
REPO = AnalyticsRepository()


def content(store: TelemetryStore) -> dict[str, list[Any]]:
    with store.reader().snapshot() as conn:
        return {t: list(conn.exec_driver_sql(f"SELECT * FROM {t}").all()) for t in CONTENT}  # noqa: S608


def results(store: TelemetryStore) -> list[Any]:
    """Every query of the analytics for every session, and a trend of every device."""
    out: list[Any] = []
    with store.reader().snapshot() as conn:
        for pk in conn.exec_driver_sql("SELECT id FROM recording_sessions ORDER BY id").scalars().all():
            sequence = list(REPO.positive_sequence(conn, pk))
            out += [sequence, REPO.window_ends(conn, pk, sequence), REPO.window_states(conn, pk, range(20))]
            out.append(REPO.next_sequence(conn, pk))
            out += [REPO.withheld_reason_bits(conn, pk), REPO.calibration_outcomes(conn, pk)]
            out += [REPO.gaps(conn, pk), REPO.conflicts(conn, pk)]
        for device in conn.exec_driver_sql("SELECT device_id FROM devices ORDER BY id").scalars().all():
            out.append(REPO.windows_in(conn, device, DataOrigin.DEVICE_LIVE, trend_buckets(T0, T0 + DAY, "hour")))
    return out


DAY = timedelta(days=1)


def assert_hours(store: TelemetryStore) -> None:
    """The hour counts are exactly those of the stored records."""
    with store.reader().snapshot() as conn:
        assert stored_hours(conn) == hours_counted_from_records(conn)


def populate(store: TelemetryStore) -> Recorder:
    d = Recorder(store, "peer-live", origin="device_live").boot()
    play(d, "RNPPPWwNPxPP", step_s=900)
    calibration(d, "accepted")
    redeliver(d, 2, "N", d.h.now_ms + 1)
    d.disconnect().lose(2).connect(inference_missed=2, disconnected_ms=10_000)
    play(d.boot(), "PNW", step_s=60)
    d.disconnect()
    play(Recorder(store).boot(), "PPN").disconnect()
    return d


# ---------------------------------------------------------------------------------------------- migration
def test_upgrading_a_populated_store_adds_the_indexes_and_changes_no_row(tmp_path):
    with recording(tmp_path) as store:
        populate(store)
        rows, before = content(store), results(store)
        assert any(before)
        assert len(rows["window_hours"]) > 3
        assert_hours(store)
        with store.transaction() as conn:
            undo_session_analytics(conn)
        backups = len(store.list_backups())
    store = make_store(store_dir(tmp_path))
    try:
        assert store.schema_revision() == SCHEMA_REVISION
        assert content(store) == rows
        assert results(store) == before
        assert len(store.list_backups()) == backups + 1
        assert "0004_session_history" in {b.get("schema_revision") for b in store.list_backups()}
        with store.reader().snapshot() as conn:
            assert conn.exec_driver_sql("PRAGMA integrity_check").scalar() == "ok"
    finally:
        store.close()


@pytest.mark.parametrize(
    "statement",
    ["CREATE TABLE window_hours", "INDEX ix_records_window_outcome", "INSERT INTO window_hours", "CREATE TRIGGER"],
)
def test_an_upgrade_that_fails_or_is_interrupted_leaves_the_store_at_its_revision(tmp_path, monkeypatch, statement):
    with recording(tmp_path) as store:
        populate(store)
        before = results(store)
        rows = content(store)
        with store.transaction() as conn:
            undo_session_analytics(conn)
    real = Operations.execute

    def fail(self: Any, sql: Any, *a: Any, **k: Any) -> Any:
        real(self, sql, *a, **k)
        if statement in str(sql):  # after it has run: what it did must be undone
            raise RuntimeError("injected migration failure")

    with monkeypatch.context() as m:
        m.setattr(Operations, "execute", fail)
        failing = TelemetryStore(StorageConfig(store_dir(tmp_path)), FakeProtector())
        with pytest.raises(Exception, match="migration"):
            failing.open()
        failing.close()
    seen: list[Any] = []

    def look(self: Any, sql: Any, *a: Any, **k: Any) -> Any:
        if not seen:
            bind = self.get_bind()
            names = bind.exec_driver_sql("SELECT name FROM sqlite_master").scalars().all()
            seen.append(bind.exec_driver_sql("SELECT version_num FROM alembic_version").scalar())
            seen.append([n for n in names if n in ADDED])
        return real(self, sql, *a, **k)

    monkeypatch.setattr(Operations, "execute", look)
    store = make_store(store_dir(tmp_path))
    try:
        assert seen == ["0004_session_history", []]
        assert store.schema_revision() == SCHEMA_REVISION
        assert content(store) == rows
        assert results(store) == before
    finally:
        store.close()


def test_a_restored_backup_of_the_previous_revision_is_upgraded_and_answers_alike(tmp_path, capsys):
    with recording(tmp_path) as store:
        populate(store)
        before = results(store)
        with store.transaction() as conn:
            undo_session_analytics(conn)
    make_store(store_dir(tmp_path)).close()
    store = make_store(store_dir(tmp_path))
    try:
        play(Recorder(store, "peer-later").boot(), "PPPP").disconnect()
        assert results(store) != before
        (old,) = [b["name"] for b in store.list_backups() if b.get("schema_revision") == "0004_session_history"]
    finally:
        store.close()
    restore(tmp_path, capsys, old)
    store = make_store(store_dir(tmp_path))
    try:
        assert_hours(store)
        assert store.schema_revision() == SCHEMA_REVISION
        assert results(store) == before
    finally:
        store.close()


# -------------------------------------------------------------------------------------- plans and statements
def plans(store: TelemetryStore, run: Any) -> list[str]:
    seen: list[tuple[str, Any]] = []
    with store.reader().snapshot() as conn:

        def note(_c: Any, _cur: Any, statement: str, params: Any, *_: Any) -> None:
            seen.append((statement, params))

        sa_event.listen(conn.engine, "before_cursor_execute", note)
        try:
            run(conn)
        finally:
            sa_event.remove(conn.engine, "before_cursor_execute", note)
        return [
            "\n".join(r[3] for r in conn.exec_driver_sql("EXPLAIN QUERY PLAN " + sql, params).all())
            for sql, params in seen
        ]


#: What revision 0005 creates.
ADDED = ("window_hours", "ix_records_window_outcome", "ix_records_withheld_reasons", "tr_records_window_hours")
OUTCOME = "INDEX ix_records_window_outcome (recording_session_pk=? AND is_conflict=? AND inference_state=? AND <expr>=?"


@pytest.fixture
def planned(tmp_path):
    with recording(tmp_path) as store:
        yield store, populate(store)


def test_no_query_of_a_summary_reads_more_than_an_index_range(planned):
    store, _ = planned
    expected = {
        OUTCOME + ")": lambda c: list(REPO.positive_sequence(c, 1)),
        "INDEX ix_records_withheld_reasons (recording_session_pk=?)": lambda c: REPO.withheld_reason_bits(c, 1),
        "ix_records_window_outcome (recording_session_pk=? AND is_conflict=?)": lambda c: REPO.conflicts(c, 1),
        "ix_records_recording_session_pk_record_type_device_seq (recording_session_pk=? AND record_type=?": (
            lambda c: REPO.calibration_outcomes(c, 1)
        ),
        "ix_gaps_recording_session_pk": lambda c: REPO.gaps(c, 1),
    }
    for index, run in expected.items():
        (one,) = plans(store, run)
        assert index in one, one
        assert "SCAN" not in one, one
    for one in plans(store, lambda c: REPO.next_sequence(c, 1)):
        assert one.startswith("SEARCH")
        assert "SCAN" not in one


@pytest.mark.parametrize("look_up", [REPO.window_ends, REPO.window_states])
def test_a_look_up_searches_by_sequence_number_and_never_reads_the_whole_session(planned, look_up):
    """Every index of the windows of a session begins with the session. The one to use is the one that also holds the
    number: with another, each batch costs as much as the session is long."""
    store, _ = planned
    with store.reader().snapshot() as conn:  # nothing collects statistics, so the choice is the same at every size
        assert conn.exec_driver_sql("SELECT count(*) FROM sqlite_master WHERE name = 'sqlite_stat1'").scalar() == 0
    for wanted in (range(1), range(9), range(LOOKUP_BATCH)):
        (one,) = plans(store, lambda c, w=wanted: look_up(c, 1, w))
        assert "SCAN" not in one, one
        assert "device_seq (recording_session_pk=? AND record_type=? AND device_seq=?)" in one, one


HOURS = "PRIMARY KEY (recording_session_pk=? AND hour"


@pytest.mark.parametrize(("bucket", "counts"), [("hour", (1, 24, 366)), ("day", (1, 30, 366))])
def test_a_trend_of_whole_hours_reads_no_record(planned, bucket, counts):
    store, d = planned
    midnight = T0.replace(hour=0, minute=0, second=0, microsecond=0)
    for count in counts:
        intervals = trend_buckets(midnight, midnight + count * timedelta(**{f"{bucket}s": 1}), bucket)
        (one,) = plans(store, lambda c, i=intervals: REPO.windows_in(c, d.device_id, DataOrigin.DEVICE_LIVE, i))
        assert "records" not in one, one
        assert "SCAN recording_sessions" not in one, one
        assert f"{HOURS}>? AND hour<?)" in one, one


def test_the_cut_ends_of_a_trend_are_counted_in_an_index_range_of_their_sessions(planned):
    store, d = planned
    intervals = trend_buckets(T0 + timedelta(minutes=7), T0 + timedelta(hours=9, minutes=1), "hour")
    hours, ends = plans(store, lambda c: REPO.windows_in(c, d.device_id, DataOrigin.DEVICE_LIVE, intervals))
    assert "records" not in hours
    assert "SCAN records" not in ends
    assert "SCAN recording_sessions" not in ends
    assert f"{HOURS}=?)" in ends  # only sessions with a window in that very hour
    assert ends.count("records USING") == ends.count(OUTCOME + " AND received_at>? AND received_at<?)") == 4


def test_the_number_of_statements_does_not_follow_the_number_of_episodes(tmp_path):
    from auralis_backend.analytics.service import AnalyticsService  # noqa: PLC0415 - only this test needs it
    from auralis_backend.sessions.service import SessionService  # noqa: PLC0415

    with recording(tmp_path) as store:
        few, many = Recorder(store, "peer-a"), Recorder(store, "peer-b")
        play(few.boot(), "PN" * 2)
        play(many.boot(), "PN" * (LOOKUP_BATCH + 1))  # one episode more than a batch holds
        sessions = SessionService(storage_enabled=True)
        sessions.start(store, object())  # type: ignore[arg-type]
        svc = AnalyticsService(sessions)
        small = plans(store, lambda c: svc._summarise(c, 1))
        large = plans(store, lambda c: svc._summarise(c, 2))
        with store.reader().snapshot() as conn:
            assert len(list(svc._summarise(conn, 2).episodes)) == LOOKUP_BATCH + 1
    assert len(large) == len(small) + 2


# ---------------------------------------------------------------------------------------------- hour counts
def store_another_window_and_fail(store: TelemetryStore) -> None:
    other = {"id": "NULL", "content_digest": "'other'"}
    values = ", ".join(other.get(c.name, c.name) for c in records.c)
    with store.transaction() as conn:
        committed = stored_hours(conn)
        conn.exec_driver_sql(
            f"INSERT INTO records SELECT {values} FROM records WHERE record_type = 'inference' LIMIT 1"  # noqa: S608
        )
        assert stored_hours(conn) == hours_counted_from_records(conn) != committed  # one transaction for both
        raise RuntimeError("interrupted")


def test_the_hour_counts_follow_the_records_through_everything_that_changes_them(tmp_path):
    with recording(tmp_path) as store:
        d = populate(store)
        assert_hours(store)
        redeliver(d, 0, "N", d.h.now_ms + 1)  # another content for a window that is stored: a conflict
        assert_hours(store)
        d.clock.now -= timedelta(hours=5)  # a step of the gateway clock
        play(d.boot(), "PRNWpn", step_s=1_800)
        assert_hours(store)
        d.disconnect()
        with pytest.raises(RuntimeError, match="interrupted"):
            store_another_window_and_fail(store)
        assert_hours(store)
        store.delete_sessions([content(store)["recording_sessions"][0][1]], reason="deletion_request")
        assert_hours(store)
    store = make_store(store_dir(tmp_path))  # and after a restart
    try:
        assert_hours(store)
        play(Recorder(store, "peer-later", origin="device_live").boot(), "PNPW").disconnect()
        assert_hours(store)
        with store.reader().snapshot() as conn:
            assert len(stored_hours(conn)) > 3
    finally:
        store.close()


# -------------------------------------------------------------------------------------- retention and restore
def test_a_deleted_session_leaves_nothing_in_a_summary_or_a_trend(tmp_path):
    with recording(tmp_path) as store:
        d = play(Recorder(store, origin="device_live").boot(), "PPN")
        old = d.session_id
        d.later(days=5)
        play(d.boot(), "NP")
        recent = d.session_id
        d.disconnect()
        device = d.device_id
    span = ("2026-12-01T00:00:00Z", "2026-12-08T00:00:00Z")
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        assert [b["windows"]["valid"] for b in trends(c, s, device, *span).json()] == [3, 0, 0, 0, 0, 2, 0]
        kept = summary(c, s, recent).content
        telemetry = c.app.state.runtime.telemetry
        on_loop(c, telemetry.ingestion.call_writer, telemetry.store.apply_retention, T0 + timedelta(days=3))
        assert refusal(summary(c, s, old)) == (404, "session_not_found")
        assert summary(c, s, recent).content == kept
        assert [b["windows"]["valid"] for b in trends(c, s, device, *span).json()] == [0, 0, 0, 0, 0, 2, 0]


def test_a_restore_brings_back_the_summary_of_what_the_backup_holds(tmp_path, capsys):
    with recording(tmp_path) as store:
        d = play(Recorder(store).boot(), "NPP")
        sid = d.session_id
    saved = backup(tmp_path, capsys)
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        before = summary(c, s, sid).json()
        rec = live_recorder(c, "peer-synthetic-02")
        play(rec.boot(), "PP")
        later = rec.session_id
        assert summary(c, s, later).json()["positive_smoothed_windows"] == 2
    restore(tmp_path, capsys, saved)
    store = make_store(store_dir(tmp_path))
    assert_hours(store)
    store.close()
    with analytics_client(tmp_path) as c:
        s = enrol(c)
        after = summary(c, s, sid).json()
        assert after["alert_episodes"] == before["alert_episodes"]
        assert after["coverage"] == before["coverage"]
        assert refusal(summary(c, s, later)) == (404, "session_not_found")


def test_an_interval_without_sessions_and_an_unknown_device_count_nothing(planned):
    store, d = planned
    empty = BucketCounts(0, 0, 0, 0)
    intervals = trend_buckets(datetime(2027, 5, 1, tzinfo=UTC), datetime(2027, 5, 4, tzinfo=UTC), "day")
    with store.reader().snapshot() as conn:
        assert REPO.windows_in(conn, d.device_id, DataOrigin.DEVICE_LIVE, intervals) == [empty] * 3
        assert REPO.windows_in(conn, "dev_none", DataOrigin.DEVICE_LIVE, intervals) == [empty] * 3
        # reading from a session that does not exist is not an error of these queries
        assert (list(REPO.positive_sequence(conn, 99)), REPO.next_sequence(conn, 99)) == ([], 0)


def test_the_indexes_hold_no_text_the_payload_does_not(planned):
    """They repeat states, counters and receipt times, all of them inside the encrypted database file."""
    store, _ = planned
    raw = b"".join(p.read_bytes() for p in store.config.directory.glob("gateway.db*"))
    with store.reader().snapshot() as conn:
        (at,) = conn.exec_driver_sql("SELECT received_at FROM records LIMIT 1").one()
        payload = json.loads(conn.exec_driver_sql("SELECT payload_json FROM records LIMIT 1").scalar_one())
    assert payload["record"] == "session_start"
    assert at.encode() not in raw
    assert b"not_ready" not in raw
