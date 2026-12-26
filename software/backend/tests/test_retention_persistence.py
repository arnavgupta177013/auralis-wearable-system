"""Retention in the store (persistence/retention.py): the stored setting, which sessions expire and when, and their
deletion in bounded transactions that hides a session at once and can be interrupted anywhere. Synthetic, encrypted
temporary stores only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from auralis_ble import protocol as P
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

import _wire as W
from _harness import Clock
from _store import FakeProtector, Session, batch, device, make_store
from auralis_backend.persistence.analytics import AnalyticsRepository
from auralis_backend.persistence.sessions import SessionFilter, SessionRepository
from auralis_backend.persistence.store import StorageConfig, TelemetryStore, iso, new_id

START = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
BOOTS = iter(range(0x1000, 0xFFFF))


def session(ref, **kw) -> Session:
    """A device session whose connections have ids of their own (the harness counts from one for each session)."""
    s = Session(ref, **kw)
    s.h.link._new_id = new_id
    return s


def recorded(store, *, peer: str = "peer-synthetic-01", at: datetime = START, windows: int = 3, stop: bool = True):
    """One session of ``peer`` whose records were received at ``at``."""
    s = session(device(store, peer), clock=Clock(at), info=W.Info(boot_id=next(BOOTS)))
    envelopes = [s.start(), s.windows(windows)]
    store.write_batch(batch(*envelopes, *([s.stop()] if stop else [])))
    return s


def count(store, table: str) -> int:
    with store.reader().snapshot() as conn:
        return int(conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one())  # noqa: S608


def sessions(store, s) -> list[dict]:
    return store.reader().sessions(device_id=s.ref.device_id, origins=frozenset({s.origin}))


def run(store, now: datetime, *, limit: int = 100) -> list:
    steps = []
    while (step := store.retention_step(now, limit=limit)).worked:
        steps.append(step)
        assert len(steps) < 1000
    return steps


# -------------------------------------------------------------------------------------------------- settings
def test_nothing_expires_until_a_limit_is_set(tmp_path):
    store = make_store(tmp_path)
    s = recorded(store)
    assert run(store, START + timedelta(days=4000)) == []
    assert len(sessions(store, s)) == 1
    store.close()


def test_a_setting_is_durable_and_only_a_change_is_audited(tmp_path):
    store = make_store(tmp_path)
    first = store.replace_retention(30, 7)
    store._clock.now += timedelta(hours=1)  # type: ignore[attr-defined]
    assert store.replace_retention(30, 7) == first
    second = store.replace_retention(None, 7)
    assert (second.records_days, second.logs_days) == (None, 7)
    store.close()
    store = TelemetryStore(StorageConfig(tmp_path), FakeProtector())
    store.open()
    with store.reader().snapshot() as conn:
        assert store.retention_settings(conn) == second
        rows = conn.execute(text("SELECT change, detail FROM privacy_events WHERE topic = 'retention'")).all()
    assert [tuple(r) for r in rows] == [
        ("replaced", "records_days=30 logs_days=7"),
        ("replaced", "records_days=none logs_days=7"),
    ]
    store.close()


@pytest.mark.parametrize(("records_days", "logs_days"), [(0, 7), (3651, 7), (30, 0), (30, 91)])
def test_the_database_itself_refuses_a_setting_out_of_range(tmp_path, records_days, logs_days):
    store = make_store(tmp_path)
    with pytest.raises(IntegrityError):
        store.replace_retention(records_days, logs_days)
    store.close()


# ----------------------------------------------------------------------------------------------- the boundary
def test_a_session_expires_when_its_last_record_is_older_than_the_limit(tmp_path):
    store = make_store(tmp_path)
    s = recorded(store)
    store.replace_retention(1, 14)
    [row] = sessions(store, s)
    last = datetime.fromisoformat(row["last_received_at"])
    assert run(store, last + timedelta(days=1)) == []  # exactly one day old: not older
    assert run(store, last + timedelta(days=1, microseconds=1)) != []
    assert sessions(store, s) == []
    store.close()


def test_an_active_session_never_expires(tmp_path):
    store = make_store(tmp_path)
    s = recorded(store, stop=False)
    store.replace_retention(1, 14)
    assert run(store, START + timedelta(days=100)) == []
    assert [r["state"] for r in sessions(store, s)] == ["active"]
    store.close()


def test_the_oldest_session_expires_first_and_only_expired_ones(tmp_path):
    store = make_store(tmp_path)
    old = recorded(store, peer="a", at=START)
    older = recorded(store, peer="b", at=START - timedelta(days=5))
    new = recorded(store, peer="c", at=START + timedelta(days=9))
    store.replace_retention(3, 14)
    step = store.retention_step(START + timedelta(days=10), limit=1000)
    assert step.expired == session_id(store, older)
    run(store, START + timedelta(days=10))
    assert [len(sessions(store, s)) for s in (old, older, new)] == [0, 0, 1]
    store.close()


def session_id(store, s) -> str:
    with store._tx() as conn:
        return conn.execute(
            text("SELECT session_id FROM recording_sessions WHERE device_pk = :d"), {"d": s.ref.device_pk}
        ).scalar_one()


# ------------------------------------------------------------------------------------- bounded, hidden, complete
def test_an_expiring_session_is_hidden_at_once_and_erased_in_bounded_steps(tmp_path):
    store = make_store(tmp_path)
    s = recorded(store, windows=60)
    [row] = sessions(store, s)
    with store._tx() as conn:
        for _ in range(25):
            note = "INSERT INTO user_annotations (annotation_id, recording_session_pk, created_at, category, text) "
            conn.execute(
                text(note + "VALUES (:id, :pk, :at, 'note', 'synthetic')"),
                {"id": new_id("ann"), "pk": row["id"], "at": iso(START)},
            )
    records, floor = count(store, "records"), store.reader().max_change_seq()
    store.replace_retention(1, 14)
    now = START + timedelta(days=9)
    first = store.retention_step(now, limit=10)
    assert first.expired == row["session_id"]
    reader = store.reader()
    origins = frozenset({s.origin})
    assert count(store, "records") == records  # nothing erased yet, and nothing visible any more
    assert sessions(store, s) == []
    assert reader.session_records(row["session_id"], origins=origins) == []
    assert reader.session_gaps(row["session_id"], origins=origins) == []
    assert reader.record_counts(origins=origins) == {}
    view = reader.feed_view(after=0, high_watermark=0, origins=origins, device_id=None, limit=500)
    assert [(c.kind, c.entity_ref) for c in view.rows] == [("tombstone", row["session_id"])]
    assert view.feed_floor == floor
    steps = run(store, now, limit=10)
    assert all(step.rows <= 10 for step in steps)
    assert sum(step.rows for step in steps) == records + 25
    assert steps[-1].erased == row["session_id"]
    for table in ("records", "window_hours", "recording_sessions", "user_annotations"):
        assert count(store, table) == 0, table
    assert count(store, "change_log") == 1  # the tombstone
    assert set(reader.integrity_summary().values()) == {0}
    with reader.snapshot() as conn:
        rows = conn.execute(
            text("SELECT reason, sessions_deleted, records_deleted, annotations_deleted a FROM deletion_audit")
        ).all()
    assert [tuple(r) for r in rows] == [("retention", 1, records, 25)]
    store.close()


def test_history_and_trends_do_not_see_an_expired_session(tmp_path):
    """Neither the whole hours of a trend nor its cut ends, nor the history by id or as a list."""
    store = make_store(tmp_path)
    s = recorded(store, windows=12)
    [row] = sessions(store, s)
    history, analytics = SessionRepository(store), AnalyticsRepository()
    hour = (START.replace(minute=0), START.replace(minute=0) + timedelta(hours=1))
    cut = (START - timedelta(minutes=10), START + timedelta(minutes=10))

    def seen() -> tuple[bool, int, list[int]]:
        with history.snapshot() as conn:
            found = history.find(conn, row["session_id"]) is not None
            page = history.page(conn, SessionFilter(s.origin, None), None, 10)
            counts = [analytics.windows_in(conn, s.ref.device_id, s.origin, [part])[0].valid for part in (hour, cut)]
        return found, len(page), counts

    assert seen() == (True, 1, [12, 12])
    store.replace_retention(1, 14)
    store.retention_step(START + timedelta(days=9), limit=5)
    assert count(store, "records") > 0
    assert seen() == (False, 0, [0, 0])
    store.close()


def test_an_interrupted_deletion_is_finished_after_a_restart_whatever_the_setting_is_now(tmp_path):
    store = make_store(tmp_path)
    s = recorded(store, windows=30)
    store.replace_retention(1, 14)
    now = START + timedelta(days=9)
    store.retention_step(now, limit=10)
    store.retention_step(now, limit=10)
    store.replace_retention(None, 14)
    store.close()
    store = TelemetryStore(StorageConfig(tmp_path), FakeProtector())
    store.open()
    assert sessions(store, s) == []
    run(store, now)
    assert count(store, "records") == 0
    assert count(store, "recording_sessions") == 0
    store.close()


def test_a_limit_removed_during_a_run_protects_what_has_not_expired_yet(tmp_path):
    store = make_store(tmp_path)
    recorded(store, peer="a", at=START - timedelta(days=1))
    kept = recorded(store, peer="b")
    store.replace_retention(1, 14)
    now = START + timedelta(days=9)
    store.retention_step(now, limit=1000)
    store.replace_retention(None, 14)
    run(store, now)
    assert len(sessions(store, kept)) == 1
    assert count(store, "recording_sessions") == 1
    store.close()


def test_the_same_boot_can_record_again_while_its_expired_session_is_erased(tmp_path):
    """Also for a record under the same key with other content: it must not hang on a row that is being erased."""
    store = make_store(tmp_path)
    ref = device(store)
    info = W.Info(boot_id=0x77)
    s = session(ref, info=info)
    store.write_batch(batch(s.start(), s.windows(4), s.stop()))
    store.replace_retention(1, 14)
    now = START + timedelta(days=9)
    store.retention_step(now, limit=2)
    again = session(ref, info=info, clock=Clock(now))
    again.h.now_ms += 1  # the same sequence numbers, other content
    store.write_batch(batch(again.start(), again.windows(4)))
    [row] = sessions(store, again)
    before = store.reader().session_records(row["session_id"], origins=frozenset({s.origin}))
    assert [r["conflict_of"] for r in before] == [None] * len(before)
    assert len(before) == 5
    run(store, now)
    assert store.reader().session_records(row["session_id"], origins=frozenset({s.origin})) == before
    store.close()


def test_conflicting_records_are_deleted_through_an_index(tmp_path):
    """Without one, the foreign key ``conflict_of`` makes SQLite read every record for each one it deletes."""
    store = make_store(tmp_path)
    with store.reader().snapshot() as conn:
        plan = conn.execute(
            text("EXPLAIN QUERY PLAN SELECT id FROM records WHERE conflict_of = 1 AND conflict_of IS NOT NULL")
        ).all()
    assert "ix_records_conflict_of" in plan[0].detail
    store.close()


def test_the_manual_command_also_finishes_what_the_schedule_began(tmp_path):
    store = make_store(tmp_path)
    recorded(store, peer="a", windows=30)
    keep = recorded(store, peer="b", at=START + timedelta(days=20))
    store.replace_retention(1, 14)
    store.retention_step(START + timedelta(days=9), limit=10)
    counts = store.apply_retention(START + timedelta(days=9))
    assert counts["sessions"] == 0  # already counted when it expired
    assert count(store, "recording_sessions") == 1
    assert len(sessions(store, keep)) == 1
    with store.reader().snapshot() as conn:
        assert conn.execute(text("SELECT count(*) FROM change_log WHERE kind = 'tombstone'")).scalar_one() == 1
    store.close()


def test_the_records_of_a_session_are_counted_where_they_are_stored(tmp_path):
    store = make_store(tmp_path)
    s = recorded(store, windows=7)
    [row] = sessions(store, s)
    assert row["stored_records"] == count(store, "records") == 8
    other = session(device(store, "other"), clock=Clock(START), info=W.Info(boot_id=next(BOOTS)))
    store.write_batch(batch(other.start(), other.windows(3)))
    changed = other.send(P.T_INFERENCE, W.inference_body(seq=2, window_end_ms=999_999))
    assert store.write_batch(batch(changed)).conflicts == 1  # stored beside the first, and it counts
    assert store.write_batch(batch(changed)).duplicates == 1  # not stored again
    [row] = sessions(store, other)
    assert row["stored_records"] == count(store, "records") - 8 == 5
    store.close()


def test_the_cutoff_is_computed_in_utc():
    assert iso(START.astimezone()) == iso(START)
