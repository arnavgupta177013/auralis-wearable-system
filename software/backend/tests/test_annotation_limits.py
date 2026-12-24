"""The limits of user annotations: rows per session and the storage charged to annotations and to the idempotency
records of their creation (persistence/sessions.py ``create_annotation``, persistence/schema.py ``annotation_usage``).

Most tests reduce the limits; those named ``..._default_...`` run the real ones. The expected charge is computed here
from the stored rows, independently of the triggers that maintain it.
"""

from __future__ import annotations

import asyncio
import dataclasses
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest

from _devices import KEY, OTHER_KEY, enrol, headers, on_loop
from _sessions import (
    API,
    T0,
    Recorder,
    annotate,
    get,
    history_client,
    live_recorder,
    recording,
    refusal,
    service,
    store_dir,
    walk,
)
from _store import make_store, undo_session_history
from auralis_backend.contracts.session_models import AnnotationCreate
from auralis_backend.domain.events import UserAnnotation
from auralis_backend.persistence.devices import DeviceRepository, IdempotencyWrite
from auralis_backend.persistence.sessions import AnnotationLimitError, SessionRepository
from auralis_backend.persistence.store import CapacityExceededError, StorageConfig, TelemetryStore, new_id
from test_device_cancellation import Held, cancel, outcome, principal, start
from test_device_restore import backup, restore

SESSION_LIMIT = (409, "annotation_session_limit_reached")
STORAGE_LIMIT = (409, "annotation_storage_limit_reached")
OPERATION = "create_session_annotation"
KEYED = 1024
WIDEST = "\U0001f9ea" * 500  # 500 characters, 2000 bytes: the largest text


def charge(text: str) -> int:
    return 400 + len(text.encode()) * 21 // 10


def limit(store: TelemetryStore, **limits: int) -> None:
    store.config = dataclasses.replace(store.config, **limits)


def expected(store: TelemetryStore) -> int:
    with store.reader().snapshot() as conn:
        texts = conn.exec_driver_sql("SELECT text FROM user_annotations").scalars().all()
        keyed = conn.exec_driver_sql("SELECT operation_id FROM idempotency_records").scalars().all()
    return sum(charge(t) for t in texts) + KEYED * keyed.count(OPERATION)


def used(store: TelemetryStore) -> int:
    """The maintained charge, checked against the stored rows."""
    with store.reader().snapshot() as conn:
        value = SessionRepository.annotation_bytes(conn)
    assert value == expected(store)
    return value


def write(store: TelemetryStore, sid: str, text: str = "x", key: str | None = None, *, at: Any = T0) -> bool:
    a = UserAnnotation(
        annotation_id=new_id("ann"), session_id=sid, created_at=at, occurred_at=at, category="activity", text=text
    )
    idem = None
    if key is not None:
        digest = key.encode().hex().rjust(64, "0")
        idem = IdempotencyWrite("cli_x", OPERATION, digest, "0" * 64, 201, at + timedelta(hours=24))
    return SessionRepository(store).create_annotation(sid, a, idem)


def refused(store: TelemetryStore, sid: str, *a: Any, **k: Any) -> str:
    with pytest.raises(AnnotationLimitError) as e:
        write(store, sid, *a, **k)
    return e.value.code


def count(store: TelemetryStore, table: str = "user_annotations") -> int:
    with store.reader().snapshot() as conn:
        return int(conn.exec_driver_sql(f"SELECT count(*) FROM {table}").scalar_one())  # noqa: S608


def allocated(store: TelemetryStore) -> int:
    """Bytes of the database pages in use."""
    with store.reader().snapshot() as conn:
        pages, free, size = (
            int(conn.exec_driver_sql(f"PRAGMA {p}").scalar_one()) for p in ("page_count", "freelist_count", "page_size")
        )
    return (pages - free) * size


@pytest.fixture
def one(tmp_path):
    with recording(tmp_path) as store:
        d = Recorder(store)
        d.boot().windows(2).disconnect()
        sid = d.session_id
    return tmp_path, sid


@pytest.fixture
def opened(tmp_path):
    """An open store with two sessions, 30 days apart."""
    with recording(tmp_path) as store:
        d = Recorder(store)
        d.boot().windows(1).disconnect()
        old = d.session_id
        d.later(days=30).boot().windows(1).disconnect()
        yield store, old, d.session_id


# --------------------------------------------------------------------------------------------- boundaries
def test_a_session_holds_exactly_its_limit_and_other_sessions_are_unaffected(opened):
    store, a, b = opened
    limit(store, max_annotations_per_session=3)
    for _ in range(3):
        assert write(store, a)
    before = used(store)
    assert refused(store, a, key="k") == "annotation_session_limit_reached"
    assert (count(store), count(store, "idempotency_records"), used(store)) == (3, 0, before)
    assert write(store, b)


@pytest.mark.parametrize("text", ["a", "é" * 500, "心" * 500, WIDEST])
@pytest.mark.parametrize("key", [None, "k"])
def test_the_storage_allocation_is_exact_to_the_charged_byte(opened, text, key):
    store, a, b = opened
    cost = charge(text) + (KEYED if key else 0)
    limit(store, max_annotation_bytes=2 * cost - 1)
    assert write(store, a, text, key)
    assert used(store) == cost
    second = None if key is None else "k2"
    assert refused(store, b, text, second) == "annotation_storage_limit_reached"  # one byte short, any session
    assert (count(store), used(store)) == (1, cost)
    limit(store, max_annotation_bytes=2 * cost)
    assert write(store, b, text, second)
    assert used(store) == 2 * cost


def test_a_failed_transaction_reserves_nothing(opened, monkeypatch):
    store, a, _ = opened
    write(store, a, key="k")
    before = used(store)

    def fail(*_: Any) -> None:
        raise RuntimeError("injected")

    with monkeypatch.context() as m:
        m.setattr(DeviceRepository, "record_idempotency", staticmethod(fail))
        with pytest.raises(RuntimeError, match="injected"):
            write(store, a, WIDEST)
    assert (count(store), used(store)) == (1, before)


# ---------------------------------------------------------------------------------------------- accounting
def test_retention_returns_the_annotations_but_orphaned_replay_evidence_stays_charged_until_purged(opened):
    store, old, recent = opened
    limit(store, max_annotation_bytes=2 * (charge(WIDEST) + KEYED))
    write(store, old, WIDEST, "k1")
    write(store, recent, WIDEST, "k2")
    assert refused(store, recent) == "annotation_storage_limit_reached"
    assert store.apply_retention(T0 + timedelta(days=10))["annotations"] == 1
    assert used(store) == charge(WIDEST) + 2 * KEYED  # the record of the deleted annotation is still stored
    assert refused(store, recent, WIDEST, "k3") == "annotation_storage_limit_reached"
    devices = DeviceRepository(store)
    assert devices.purge_idempotency(T0 + timedelta(hours=23, minutes=59)) == 0
    assert used(store) == charge(WIDEST) + 2 * KEYED
    assert devices.purge_idempotency(T0 + timedelta(hours=24)) == 2
    assert used(store) == charge(WIDEST)
    assert write(store, recent, WIDEST, "k3")


def test_an_expired_record_that_is_replaced_is_charged_once(opened):
    store, a, _ = opened
    write(store, a, "x", "k")
    write(store, a, "x", "k", at=T0 + timedelta(hours=25))
    assert count(store, "idempotency_records") == 1
    assert used(store) == 2 * charge("x") + KEYED


def test_the_records_of_other_operations_are_not_charged(opened):
    store, *_ = opened
    other = IdempotencyWrite("cli_x", "register_device", "1" * 64, "0" * 64, 201, T0 + timedelta(hours=24))
    with store.transaction() as conn:
        DeviceRepository.record_idempotency(conn, other, "dev_x", T0)
    assert (count(store, "idempotency_records"), used(store)) == (1, 0)
    DeviceRepository(store).purge_idempotency(T0 + timedelta(days=2))
    assert (count(store, "idempotency_records"), used(store)) == (0, 0)


def test_a_session_deleted_by_the_foreign_key_returns_its_charge(opened):
    store, a, b = opened
    write(store, a, WIDEST)
    write(store, b)
    with store.transaction() as conn:
        conn.exec_driver_sql("DELETE FROM records WHERE recording_session_pk = 1")
        conn.exec_driver_sql("DELETE FROM recording_sessions WHERE id = 1")
    assert used(store) == charge("x")


def test_the_charge_and_the_limits_hold_after_a_restart_a_key_rotation_and_a_vacuum(one):
    tmp_path, sid = one
    store = make_store(store_dir(tmp_path))
    write(store, sid, WIDEST, "k")
    before = used(store)
    store.rotate_database_key()
    assert used(store) == before
    store.delete_sessions([], reason="retention")  # VACUUM rewrites the database
    write(store, sid)
    store.close()
    store = make_store(store_dir(tmp_path), max_annotations_per_session=2)
    try:
        assert used(store) == before + charge("x")
        assert refused(store, sid) == "annotation_session_limit_reached"
        limit(store, max_annotations_per_session=3, max_annotation_bytes=before + 2 * charge("x") - 1)
        assert refused(store, sid) == "annotation_storage_limit_reached"
    finally:
        store.close()


def test_an_upgraded_store_starts_with_an_empty_charge_and_accounts_from_then_on(one):
    tmp_path, sid = one
    with recording(tmp_path) as store, store.transaction() as conn:
        undo_session_history(conn)
    store = make_store(store_dir(tmp_path))
    try:
        assert used(store) == 0
        write(store, sid, "after", "k")
        assert used(store) == charge("after") + KEYED
    finally:
        store.close()


def test_a_restore_charges_the_annotations_of_the_backup_and_drops_the_replay_evidence(one, capsys):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        assert annotate(c, s, sid, KEY, text="kept").status_code == 201
    name = backup(tmp_path, capsys)
    with history_client(tmp_path) as c:
        s = enrol(c)
        assert annotate(c, s, sid, OTHER_KEY, text=WIDEST).status_code == 201
        assert used(service(c).store) == charge("kept") + charge(WIDEST) + 2 * KEYED
    restore(tmp_path, capsys, name)
    with history_client(tmp_path) as c:
        store = service(c).store
        assert used(store) == charge("kept")
        limit(store, max_annotation_bytes=charge("kept") + charge("x") - 1)
        s = enrol(c)
        assert refusal(annotate(c, s, sid, text="x")) == STORAGE_LIMIT  # the triggers came with the backup
        assert annotate(c, s, sid, text="x").json()["error"]["retryable"] is False


# ------------------------------------------------------------------------------------------- over the API
@pytest.mark.parametrize(
    ("limits", "answer", "counter"),
    [
        ({"max_annotations_per_session": 1}, SESSION_LIMIT, "annotations_refused_session_limit"),
        ({"max_annotation_bytes": charge("first") + KEYED}, STORAGE_LIMIT, "annotations_refused_storage_limit"),
    ],
)
def test_at_a_limit_replays_conflicts_and_reads_are_answered_and_telemetry_continues(one, limits, answer, counter):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        svc = service(c)
        rec = live_recorder(c, "peer-live-1")
        rec.boot().windows(1)
        first = annotate(c, s, sid, KEY, text="first")
        assert first.status_code == 201
        limit(svc.store, **limits)
        before = used(svc.store)
        r = annotate(c, s, sid, OTHER_KEY, text="second")
        assert refusal(r) == answer
        assert r.json()["error"]["retryable"] is False
        assert "Retry-After" not in r.headers
        assert "second" not in r.text
        for _ in range(3):
            replay = annotate(c, s, sid, KEY, text="first")
            assert (replay.status_code, replay.json()) == (201, first.json())
        assert refusal(annotate(c, s, sid, KEY, text="other")) == (422, "idempotency_key_reused")
        assert walk(c, s, f"/{sid}/annotations") == [first.json()]
        rec.windows(5)
        assert len(walk(c, s, f"/{rec.session_id}/inferences")) == 6
        assert (used(svc.store), svc.counters.get(counter)) == (before, 1)
        assert svc.counters.get("persistence_failures") == 0
        # The refused request left no record: its key works once there is room.
        limit(svc.store, max_annotations_per_session=1000, max_annotation_bytes=64 * 1024**2)
        assert annotate(c, s, sid, OTHER_KEY, text="second").status_code == 201


@pytest.mark.parametrize("which", ["session", "storage"])
def test_concurrent_requests_cannot_exceed_a_limit(one, which):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        store = service(c).store
        room = 5
        if which == "session":
            limit(store, max_annotations_per_session=room)
        else:
            limit(store, max_annotation_bytes=room * (charge("n") + KEYED) + 1)
        with ThreadPoolExecutor(8) as pool:
            done = list(pool.map(lambda i: annotate(c, s, sid, f"key-{i:04}-{KEY}", text="n"), range(24)))
        assert sorted(r.status_code for r in done) == [201] * room + [409] * (24 - room)
        assert (count(store), count(store, "idempotency_records")) == (room, room)
        assert used(store) == room * (charge("n") + KEYED)


def test_a_cancelled_write_is_charged_once_and_its_retry_replays_at_the_limit(one, monkeypatch):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        svc = service(c)
        limit(svc.store, max_annotations_per_session=1)
        body = AnnotationCreate(occurred_at=None, category="note", text="held")
        held = Held(monkeypatch, svc.repo, "create_annotation")
        who = principal()
        task = start(c, svc.create_annotation, who, sid, body, KEY)
        assert held.started.wait(5)
        cancel(c, task)
        held.release.set()
        assert isinstance(outcome(c, task), asyncio.CancelledError)
        assert used(svc.store) == charge("held") + KEYED
        again = on_loop(c, svc.create_annotation, who, sid, body, KEY)
        assert again.annotation.text == "held"
        assert (count(svc.store), refusal(annotate(c, s, sid))) == (1, SESSION_LIMIT)


def test_a_cancelled_write_that_is_refused_is_not_a_storage_failure(one, monkeypatch):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        enrol(c)
        svc = service(c)
        limit(svc.store, max_annotations_per_session=0)
        held = Held(monkeypatch, svc.repo, "create_annotation")
        body = AnnotationCreate(occurred_at=None, category="note", text="held")
        task = start(c, svc.create_annotation, principal(), sid, body, None)
        assert held.started.wait(5)
        cancel(c, task)
        held.release.set()
        assert isinstance(outcome(c, task), asyncio.CancelledError)
        assert svc.counters.get("writes_completed_after_cancellation") == 1
        assert svc.counters.get("persistence_failures") == 0
        assert count(svc.store) == 0


# ------------------------------------------------------------------------------------- telemetry comes first
def test_annotations_are_refused_while_there_is_still_room_for_telemetry(opened, monkeypatch):
    store, a, _ = opened
    full, reserve = store.config.max_database_bytes, store.config.max_database_bytes // 32
    monkeypatch.setattr(store, "database_bytes", lambda: full - reserve - 1)
    assert write(store, a)
    monkeypatch.setattr(store, "database_bytes", lambda: full - reserve)
    with pytest.raises(CapacityExceededError) as e:
        write(store, a)
    assert e.value.code == "database_size_limit"
    store.check_capacity()  # telemetry is still accepted
    monkeypatch.undo()

    class Disk:
        free = store.config.min_free_bytes + reserve

    monkeypatch.setattr("auralis_backend.persistence.store.shutil.disk_usage", lambda _: Disk)
    assert write(store, a)
    Disk.free -= 1
    with pytest.raises(CapacityExceededError) as e:
        write(store, a)
    assert e.value.code == "disk_space_low"
    store.check_capacity()


def test_a_burst_of_annotations_puts_one_write_at_a_time_in_front_of_telemetry(one, monkeypatch):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        enrol(c)
        svc = service(c)
        waiting: list[int] = []
        submitted = 0
        real = svc.ingestion.call_writer

        async def counted(fn: Any, *args: Any) -> Any:
            nonlocal submitted
            submitted += 1
            waiting.append(submitted)
            try:
                return await real(fn, *args)
            finally:
                submitted -= 1

        monkeypatch.setattr(svc.ingestion, "call_writer", counted)
        body = AnnotationCreate(occurred_at=None, category="note", text="n")
        tasks = [start(c, svc.create_annotation, principal(), sid, body, None) for _ in range(12)]
        assert [outcome(c, t).status_code for t in tasks] == [201] * 12
        assert waiting == [1] * 12


# -------------------------------------------------------------------------------------- the real defaults
def test_the_default_limits():
    config = StorageConfig(directory=None)  # type: ignore[arg-type]
    assert (config.max_annotations_per_session, config.max_annotation_bytes) == (1000, 64 * 1024 * 1024)


def test_the_default_session_limit_admits_1000_and_the_charge_covers_the_pages_they_take(one):
    """1000 annotations of the widest text, each with its idempotency record, through the production write."""
    tmp_path, sid = one
    store = make_store(store_dir(tmp_path))
    before = allocated(store)
    try:
        for i in range(999):
            assert write(store, sid, WIDEST, f"k{i}-{secrets.token_hex(12)}")
        assert write(store, sid, WIDEST, "last")
        assert refused(store, sid) == "annotation_session_limit_reached"
        assert count(store) == 1000
        assert allocated(store) - before <= used(store) == 1000 * (charge(WIDEST) + KEYED)
    finally:
        store.close()


def test_the_default_storage_allocation_refuses_the_annotation_that_would_cross_it(one):
    """The last 5,624 bytes of the real 64 MiB, with the rest of the allocation recorded as used."""
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        store = service(c).store
        cost = charge(WIDEST) + KEYED

        def fill() -> None:
            with store.transaction() as conn:
                conn.exec_driver_sql("UPDATE annotation_usage SET charged_bytes = ?", (64 * 1024**2 - cost,))

        on_loop(c, service(c).ingestion.call_writer, fill)
        assert annotate(c, s, sid, KEY, text=WIDEST).status_code == 201
        assert refusal(annotate(c, s, sid, text="x")) == STORAGE_LIMIT
        assert annotate(c, s, sid, KEY, text=WIDEST).status_code == 201


def test_annotation_operations_still_answer_unknown_sessions_first(one):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        limit(service(c).store, max_annotations_per_session=0)
        assert refusal(annotate(c, s, new_id("ses"))) == (404, "session_not_found")
        assert refusal(annotate(c, s, sid)) == SESSION_LIMIT
        assert get(c, s, f"/{sid}/annotations").json()["items"] == []
        assert c.post(f"{API}/{sid}/annotations", json={}, headers=headers(s)).status_code == 422
