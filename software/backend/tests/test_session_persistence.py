"""Storage of the session history: revision 0004 on a populated database, the coverage totals ingestion maintains,
the query plans of the history, retention and the constraints of ``user_annotations`` (persistence/sessions.py,
persistence/store.py, migrations/versions/0004_session_history.py). Synthetic records, encrypted temporary stores.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from alembic.operations import Operations
from auralis_ble import protocol as P
from sqlalchemy import event as sa_event
from sqlalchemy.exc import IntegrityError

import _wire as W
from _sessions import T0, Recorder, recording, store_dir
from _store import FakeProtector, make_store, undo_session_history
from auralis_backend.domain.common import DataOrigin
from auralis_backend.domain.events import UserAnnotation
from auralis_backend.persistence.schema import SCHEMA_REVISION
from auralis_backend.persistence.sessions import SessionFilter, SessionRepository
from auralis_backend.persistence.store import StorageConfig, TelemetryStore, new_id
from auralis_backend.sessions.service import UNKNOWN_IDENTITY, coverage, session_view

TOTALS = "windows_valid, windows_withheld, windows_not_ready, windows_missing, unobserved_ms, first_window_ms, last_window_ms"  # noqa: E501
CONTENT = ("records", "gaps", "change_log", "connections", "devices", "boots", "ingest_batches")


def q(store: TelemetryStore, sql: str, *args: Any) -> list[tuple[Any, ...]]:
    with store.reader().snapshot() as conn:
        return [tuple(r) for r in conn.exec_driver_sql(sql, args).all()]


def totals(store: TelemetryStore) -> list[tuple[Any, ...]]:
    return q(store, f"SELECT session_id, {TOTALS} FROM recording_sessions ORDER BY id")  # noqa: S608


def add(store: TelemetryStore, session_id: str, text: str = "note") -> str:
    a = UserAnnotation(
        annotation_id=new_id("ann"), session_id=session_id, created_at=T0, occurred_at=None, category="note", text=text
    )
    assert SessionRepository(store).create_annotation(session_id, a, None) is True
    return a.annotation_id


def populate(store: TelemetryStore) -> Recorder:
    """Sessions that exercise every rule of the totals, among them the ones a naive backfill gets wrong."""
    d = Recorder(store)
    d.boot().windows(3).windows(1, "withheld").lose(5).windows(1, "not_ready").windows(2)
    t = d.h.now_ms
    d.commit(d.send(P.T_INFERENCE, W.withheld_body(seq=d.seq - 1, window_end_ms=t)))  # a conflicting re-delivery
    d.disconnect()
    d.seq += 6
    d.h.now_ms += 30_000
    d.event_seq += 2
    d.connect(disconnected_ms=30_000, inference_missed=6, events_missed=2).windows(1).disconnect()
    d.h.now_ms += 7_000
    d.connect(disconnected_ms=7_000).windows(1)
    d.boot().status().event()  # no window
    d.boot()
    d.h.now_ms = 2**32 - 7000  # the device clock wraps within this session
    d.windows(4)
    d.boot().windows(1)
    # a window that claims to end after its message was built: counted, but placed nowhere
    d.commit(d.send(P.T_INFERENCE, W.inference_body(seq=1, window_end_ms=d.h.now_ms + 60_000)))
    d.disconnect()
    Recorder(store, "peer-live", origin="device_live").boot().windows(2).disconnect()
    return d


# ---------------------------------------------------------------------------------------------- migration
def test_ingestion_keeps_the_totals(tmp_path):
    with recording(tmp_path) as store:
        populate(store)
        got = [row[1:] for row in totals(store)]
    first, last = got[0][5], got[0][6]
    assert got[0][:5] == (7, 1, 1, 11, 37_000)
    assert last - first == (3 + 1 + 5 + 1 + 2 + 6 + 1 + 1 - 1) * 5000 + 7_000
    assert got[1] == (0, 0, 0, 0, None, None, None)
    assert got[2][:5] == (4, 0, 0, 0, None)
    assert got[2][6] - got[2][5] == 15_000
    assert got[3][0] == 2
    assert got[3][5] == got[3][6]
    assert got[4][0] == 2


def test_upgrading_a_populated_store_fills_in_exactly_what_ingestion_would_have_kept(tmp_path):
    with recording(tmp_path) as store:
        populate(store)
        kept = totals(store)
        content = {t: q(store, f"SELECT * FROM {t}") for t in CONTENT}  # noqa: S608
        with store.transaction() as conn:
            undo_session_history(conn)
        backups = len(store.list_backups())
    store = make_store(store_dir(tmp_path))
    try:
        assert q(store, "SELECT version_num FROM alembic_version") == [(SCHEMA_REVISION,)]
        assert totals(store) == kept
        assert {t: q(store, f"SELECT * FROM {t}") for t in CONTENT} == content  # noqa: S608
        before = store.list_backups()
        assert len(before) == backups + 1
        assert "0003_device_management" in {b.get("schema_revision") for b in before}
    finally:
        store.close()


def test_a_failing_upgrade_leaves_the_populated_store_at_its_revision(tmp_path, monkeypatch):
    with recording(tmp_path) as store:
        populate(store)
        kept = totals(store)
        with store.transaction() as conn:
            undo_session_history(conn)
    real = Operations.execute

    def fail_in_the_backfill(self: Any, sql: Any, *a: Any, **k: Any) -> Any:
        if "SET unobserved_ms" in str(sql):  # the last statement: everything before it has run
            raise RuntimeError("injected migration failure")
        return real(self, sql, *a, **k)

    with monkeypatch.context() as m:
        m.setattr(Operations, "execute", fail_in_the_backfill)
        failing = TelemetryStore(StorageConfig(store_dir(tmp_path)), FakeProtector())
        with pytest.raises(Exception, match="migration"):
            failing.open()
        failing.close()
    store = make_store(store_dir(tmp_path))  # nothing half-applied stands in the way of the next attempt
    try:
        assert totals(store) == kept
    finally:
        store.close()


# ------------------------------------------------------------------------------------------- query plans
def plan(store: TelemetryStore, run: Any) -> list[str]:
    """The query plans of every SELECT ``run(conn)`` executes."""
    seen: list[tuple[str, Any]] = []
    repo = SessionRepository(store)
    with repo.snapshot() as conn:

        def note(_c: Any, _cur: Any, statement: str, params: Any, *_: Any) -> None:
            seen.append((statement, params))

        sa_event.listen(conn.engine, "before_cursor_execute", note)
        try:
            run(repo, conn)
        finally:
            sa_event.remove(conn.engine, "before_cursor_execute", note)
        return [
            " | ".join(r[3] for r in conn.exec_driver_sql("EXPLAIN QUERY PLAN " + sql, params).all())
            for sql, params in seen
        ]


@pytest.fixture
def planned(tmp_path):
    with recording(tmp_path) as store:
        d = Recorder(store)
        for _ in range(3):
            d.boot().windows(4).windows(2, "withheld").status(3).event(n=3).lose(1).windows(1)
        add(store, d.session_id)
        yield store, d


@pytest.mark.parametrize("position", [None, (0, 1)])
def test_every_page_below_a_session_is_an_index_range_without_a_sort(planned, position):
    store, d = planned
    repo = SessionRepository(store)
    with repo.snapshot() as conn:
        ref = repo.find(conn, d.session_id)
    assert ref is not None
    expected = {
        "ix_records_inference_state": lambda r, c: r.records(c, ref, "inference", position, 10, state="valid"),
        "ix_records_status_time": lambda r, c: r.records(c, ref, "device_status", position, 10),
        "_record_type_device_seq": lambda r, c: r.records(c, ref, "inference", position, 10),
        "ix_gaps_recording_session_pk ": lambda r, c: r.gaps(c, ref, position, 10),
        "user_annotations": lambda r, c: r.annotations(c, ref, position, 10),
    }
    for index, run in expected.items():
        (one,) = plan(store, run)
        assert index in one, one
        assert one.startswith("SEARCH"), one
        assert "TEMP B-TREE" not in one, (index, one)
    (events,) = plan(store, lambda r, c: r.records(c, ref, "event", position, 10, event_kind="button"))
    assert events.startswith("SEARCH")
    assert "TEMP B-TREE" not in events


@pytest.mark.parametrize("after", [None, ("2026-12-02T00:00:00.000000Z", 99)])
def test_the_session_list_reads_an_index_in_order_and_a_fixed_number_of_queries(planned, after):
    store, d = planned
    for devices in (None, frozenset({d.device_id})):
        which = SessionFilter(DataOrigin.SIMULATED, devices)
        for limit in (1, 3):
            plans = plan(store, lambda r, c, w=which, n=limit: r.page(c, w, after, n))
            assert len(plans) == (3 if devices is None else 4)  # not one per session
            listing = plans[0 if devices is None else 1]
            assert listing.startswith("SEARCH recording_sessions USING INDEX"), listing
            assert "TEMP B-TREE" not in listing
            assert not any("SCAN records" in p or "SCAN connections" in p for p in plans)


# ----------------------------------------------------------------------------------- sessions and connections
def test_connections_are_counted_once_each_including_one_shared_by_two_boots(tmp_path):
    with recording(tmp_path) as store:
        d = Recorder(store)
        d.boot().windows(1).disconnect().connect(disconnected_ms=0).windows(1).disconnect()
        d.connect(disconnected_ms=0)
        first = d.session_id
        repo = SessionRepository(store)
        with repo.snapshot() as conn:
            (row,) = repo.page(conn, SessionFilter(DataOrigin.SIMULATED, None), None, 10)
            assert row.connections == 3
        # a later boot whose SESSION_START arrives over a connection the store linked to the first
        d.boot()
        second = d.session_id
        with store.transaction() as conn:
            conn.exec_driver_sql(
                "UPDATE connections SET recording_session_pk = "
                "(SELECT id FROM recording_sessions WHERE session_id = ?) WHERE recording_session_pk = "
                "(SELECT id FROM recording_sessions WHERE session_id = ?)",
                (first, second),
            )
        with repo.snapshot() as conn:
            rows = repo.page(conn, SessionFilter(DataOrigin.SIMULATED, None), None, 10)
        assert [(r.row.session_id, r.connections) for r in rows] == [(second, 1), (first, 4)]
        with store.transaction() as conn:
            conn.exec_driver_sql("UPDATE connections SET recording_session_pk = NULL")
            conn.exec_driver_sql("UPDATE records SET connection_pk = NULL")
        with repo.snapshot() as conn:
            rows = repo.page(conn, SessionFilter(DataOrigin.SIMULATED, None), None, 10)
        assert [r.connections for r in rows] == [1, 1]  # a session exists because something was received


def test_a_session_stored_without_an_identity_says_unknown(tmp_path):
    with recording(tmp_path) as store:
        d = Recorder(store)
        d.boot()
        with store.transaction() as conn:
            conn.exec_driver_sql("UPDATE recording_sessions SET fw_version = NULL, model_identity = NULL")
        repo = SessionRepository(store)
        with repo.snapshot() as conn:
            ref = repo.find(conn, d.session_id)
            view = session_view(repo.session(conn, ref.pk))
    assert (view.firmware_version, view.model_identity) == (UNKNOWN_IDENTITY, UNKNOWN_IDENTITY)


@pytest.mark.parametrize(("span", "expected"), [(0, 1), (5000, 2), (7400, 2), (7600, 3), (15_000, 4)])
def test_expected_windows_count_both_ends(span, expected):
    class Row:
        windows_valid, windows_withheld, windows_not_ready, windows_missing = 1, 0, 1, 3
        unobserved_ms = 0
        first_window_ms, last_window_ms = 2**32, 2**32 + span

    c = coverage(Row)
    assert (c.expected_windows, c.windows.observed, c.missing_windows_reported) == (expected, 2, 3)
    assert (c.unobserved_ms, c.valid_fraction_of_observed) == (0, 0.5)  # a reported zero stays zero


# ----------------------------------------------------------------------------------- annotations, retention
def test_annotation_constraints_hold_in_the_database(tmp_path):
    with recording(tmp_path) as store:
        d = Recorder(store)
        d.boot()
        existing = add(store, d.session_id)
        insert = (
            "INSERT INTO user_annotations (annotation_id, recording_session_pk, created_at, category, text) "
            "VALUES (?, ?, 'now', ?, ?)"
        )
        for values in (
            (existing, 1, "note", "duplicate identifier"),
            ("ann_a", 999, "note", "no such session"),
            ("ann_b", 1, "label", "no such category"),
            ("ann_c", 1, "note", ""),
            ("ann_d", 1, "note", "x" * 501),
        ):
            with pytest.raises(IntegrityError), store.transaction() as conn:
                conn.exec_driver_sql(insert, values)
        assert q(store, "SELECT annotation_id FROM user_annotations") == [(existing,)]
        assert q(store, "PRAGMA foreign_key_check") == []


def test_an_annotation_is_found_only_under_its_own_session(tmp_path):
    with recording(tmp_path) as store:
        d = Recorder(store)
        d.boot()
        first = d.session_id
        d.boot()
        second = d.session_id
        made = add(store, first)
        repo = SessionRepository(store)
        with repo.snapshot() as conn:
            assert repo.annotation(conn, repo.find(conn, first), made).annotation_id == made
            assert repo.annotation(conn, repo.find(conn, second), made) is None


def test_an_annotation_for_a_session_that_does_not_exist_is_not_stored(tmp_path):
    with recording(tmp_path) as store:
        a = UserAnnotation(
            annotation_id=new_id("ann"),
            session_id=new_id("ses"),
            created_at=T0,
            occurred_at=None,
            category="note",
            text="x",
        )
        assert SessionRepository(store).create_annotation(a.session_id, a, None) is False
        assert q(store, "SELECT count(*) FROM user_annotations") == [(0,)]


def test_retention_deletes_annotations_with_their_session_only_and_audits_them(tmp_path):
    with recording(tmp_path) as store:
        d = Recorder(store)
        d.boot().windows(2).disconnect()
        old = d.session_id
        d.later(days=30).boot().windows(1).disconnect()
        recent = d.session_id
        add(store, old, "one")
        add(store, old, "two")
        kept = add(store, recent, "three")
        counts = store.apply_retention(T0 + timedelta(days=10))
        assert (counts["sessions"], counts["annotations"]) == (1, 2)
        assert q(store, "SELECT annotation_id, text FROM user_annotations") == [(kept, "three")]
        assert q(store, "SELECT reason, annotations_deleted FROM deletion_audit") == [("retention", 2)]
        repo = SessionRepository(store)
        with repo.snapshot() as conn:
            assert repo.find(conn, old) is None
            assert repo.find(conn, recent) is not None
