"""User annotations: validation, durable creation, idempotent replay, ownership of the write, recovery and what never
leaves the store (sessions/service.py ``create_annotation``, contracts/session_models.py, persistence/sessions.py).

The annotation texts are synthetic. A text used as a canary is searched for in the log, the error responses, the
metadata tables and the files on disk; a positive control shows the search can find it.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import textwrap
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from _auth import BROWSER, refresh_cookie
from _devices import KEY, OTHER_KEY, bearer, enrol, headers, on_loop, restrict, wait_for
from _sessions import (
    API,
    NOTE,
    Recorder,
    annotate,
    get,
    history_client,
    live_recorder,
    pages,
    recording,
    refusal,
    service,
    store_dir,
    walk,
)
from _store import make_store
from auralis_backend.auth.policy import ResourceAccess
from auralis_backend.contracts.session_models import AnnotationCreate
from auralis_backend.ingestion.service import IngestionService
from auralis_backend.persistence.devices import DeviceRepository
from auralis_backend.sessions.service import SESSION_COUNTERS, HistoryUnavailableError, SessionService
from test_device_cancellation import Held, cancel, outcome, principal, start
from test_device_restore import backup, restore

TESTS = Path(__file__).resolve().parent
CANARY = "canary-note-7f3a zażółć 心拍"
KEY_REUSED = (422, "idempotency_key_reused")
INVALID = (422, "request_validation_failed")


@pytest.fixture
def one(tmp_path):
    """A store with one simulated session of two windows; returns its directory and the session."""
    with recording(tmp_path) as store:
        d = Recorder(store)
        d.boot().windows(2)
        sid = d.session_id
    return tmp_path, sid


def listed(c: Any, s: Any, sid: str) -> list[dict[str, Any]]:
    return walk(c, s, f"/{sid}/annotations")


def rows(c: Any, sql: str) -> list[Any]:
    with service(c).store.reader().snapshot() as conn:
        return list(conn.exec_driver_sql(sql).all())


# ------------------------------------------------------------------------------------------------ creation
def test_an_annotation_is_created_with_server_assigned_identity_and_listed(one):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        occurred = "2026-11-30T08:15:00.250000Z"
        r = annotate(c, s, sid, occurred_at=occurred, category="activity", text="Climbed the stairs")
        assert r.status_code == 201
        a = r.json()
        assert set(a) == {"annotation_id", "session_id", "created_at", "occurred_at", "category", "text"}
        assert (a["session_id"], a["category"], a["text"]) == (sid, "activity", "Climbed the stairs")
        # what the user stated is kept apart from when the gateway stored it, even before the session began
        assert a["occurred_at"] == occurred
        assert a["created_at"] > occurred
        assert r.headers["location"] == f"{API}/{sid}/annotations"
        assert listed(c, s, sid) == [a]
        without = annotate(c, s, sid).json()
        assert without["occurred_at"] is None  # not filled in with the creation time
        assert [x["annotation_id"] for x in listed(c, s, sid)] == [a["annotation_id"], without["annotation_id"]]


def test_annotations_change_no_device_record_and_no_session(one):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        before = (get(c, s, f"/{sid}").json(), walk(c, s, f"/{sid}/inferences"), rows(c, "SELECT * FROM change_log"))
        assert annotate(c, s, sid, category="context", text="stressed").status_code == 201
        after = (get(c, s, f"/{sid}").json(), walk(c, s, f"/{sid}/inferences"), rows(c, "SELECT * FROM change_log"))
        assert after == before


@pytest.mark.parametrize("limit", [1, 2, 5, 500])
def test_annotations_are_paged_in_creation_order(one, limit):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        made = [annotate(c, s, sid, text=f"note {i}").json() for i in range(5)]
        got = pages(c, s, f"/{sid}/annotations", limit=limit)
        assert [a for p in got for a in p] == made
        assert len(got) == -(-5 // limit)


def test_an_annotation_belongs_to_its_session_only(one):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        other = live_recorder(c, "peer-synthetic-02")
        other.boot()
        annotate(c, s, sid, text="first session")
        annotate(c, s, other.session_id, text="second session")
        assert [a["text"] for a in listed(c, s, sid)] == ["first session"]
        assert [a["text"] for a in listed(c, s, other.session_id)] == ["second session"]


# ---------------------------------------------------------------------------------------------- validation
@pytest.mark.parametrize(
    "text",
    [
        "x",
        "é" * 500,
        "😀" * 500,  # 500 code points, 2,000 bytes
        "  padded\tand\r\nbroken over lines  ",
        "e\u0301 is not é",  # not normalised
        "<script>alert(1)</script> & 'quotes' \"too\"",
        "\u202eright to left\u202c עברית",
        "\u200b",  # not white space, not a control character
        "'; DROP TABLE user_annotations; --",
    ],
)
def test_text_is_stored_exactly_as_sent(one, text):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        r = annotate(c, s, sid, text=text)
        assert r.status_code == 201, r.text
        assert r.json()["text"] == text
        assert listed(c, s, sid)[0]["text"] == text


@pytest.mark.parametrize(
    "change",
    [
        {"text": ""},
        {"text": " \t\r\n\u00a0\u3000"},
        {"text": "x" * 501},
        {"text": "nul\x00byte"},
        {"text": "escape\x1b[31m"},
        {"text": "c1\x85control"},
        {"text": "delete\x7f"},
        {"text": None},
        {"text": 5},
        {"category": "label"},
        {"category": None},
        {"occurred_at": "yesterday"},
        {"occurred_at": "2026-12-03T07:45:00"},
        {"occurred_at": "2026-12-03T07:45:00+01:00"},
        {"occurred_at": 1764580320},
        {"occurred_at": "2026-13-01T09:12:00Z"},
        # the gateway's own fields, and anything else, are refused rather than ignored
        {"annotation_id": "ann_" + "0" * 24},
        {"created_at": "2026-12-03T07:45:00Z"},
        {"session_id": "ses_" + "0" * 24},
        {"client_id": "cli_" + "0" * 24},
        {"severity": "high"},
    ],
)
def test_invalid_annotations_are_refused_and_not_echoed(one, change):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        r = annotate(c, s, sid, KEY, **change)
        assert refusal(r) == INVALID
        for value in change.values():
            if isinstance(value, str) and len(value.strip()) > 4:
                assert value not in r.text
        assert listed(c, s, sid) == []
        assert annotate(c, s, sid, KEY).status_code == 201  # a refused request does not use up its key


@pytest.mark.parametrize("field", ["occurred_at", "category", "text"])
def test_every_field_is_required(one, field):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        body = {k: v for k, v in NOTE.items() if k != field}
        assert refusal(c.post(f"{API}/{sid}/annotations", json=body, headers=headers(s))) == INVALID


def test_malformed_bodies_are_refused(one):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        json_type = {**headers(s), "Content-Type": "application/json"}
        lone_surrogate = b'{"occurred_at": null, "category": "note", "text": "\\ud800"}'
        for content in (b"{", b"[]", b"null", b'"text"', b"\xff\xfe", lone_surrogate):
            r = c.post(f"{API}/{sid}/annotations", content=content, headers=json_type)
            assert r.status_code in (400, 422), content
        assert listed(c, s, sid) == []


@pytest.mark.parametrize("key", ["short", "k" * 129, "has space 0123456789", "ключ-0123456789abcd".encode()])
def test_malformed_idempotency_keys_are_refused(one, key):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        assert refusal(annotate(c, s, sid, key)) == INVALID
        assert listed(c, s, sid) == []


# --------------------------------------------------------------------------------------------- idempotency
def test_a_retry_answers_the_same_annotation_once(one):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        first = annotate(c, s, sid, KEY)
        again = annotate(c, s, sid, KEY)
        assert (again.status_code, again.json()) == (201, first.json())
        assert again.headers["location"] == first.headers["location"]
        assert listed(c, s, sid) == [first.json()]
        assert service(c).counters.get("idempotency_replays") == 1
        assert service(c).counters.get("annotations_created") == 1
        # without a key, or with another, the same content is another annotation
        assert annotate(c, s, sid).json()["annotation_id"] != first.json()["annotation_id"]
        assert annotate(c, s, sid, OTHER_KEY).json()["annotation_id"] != first.json()["annotation_id"]
        assert len(listed(c, s, sid)) == 3


def test_a_key_is_bound_to_its_content_and_session(one):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        other = live_recorder(c, "peer-synthetic-02")
        other.boot()
        occurred = "2026-12-01T09:12:00Z"
        assert annotate(c, s, sid, KEY, occurred_at=occurred).status_code == 201
        for change in ({"text": "other"}, {"category": "context"}, {"occurred_at": None}):
            assert refusal(annotate(c, s, sid, KEY, **{"occurred_at": occurred} | change)) == KEY_REUSED
        assert refusal(annotate(c, s, other.session_id, KEY, occurred_at=occurred)) == KEY_REUSED
        # the same instant in another spelling is the same request
        assert annotate(c, s, sid, KEY, occurred_at="2026-12-01T09:12:00.000Z").status_code == 201
        assert len(listed(c, s, sid)) == 1
        assert listed(c, s, other.session_id) == []
        assert service(c).counters.get("idempotency_conflicts") == 4


def test_a_key_belongs_to_one_client(one):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        a, b = enrol(c), enrol(c, "Second browser")
        first = annotate(c, a, sid, KEY).json()
        second = annotate(c, b, sid, KEY, text="another person's note")
        assert second.status_code == 201
        assert second.json()["annotation_id"] != first["annotation_id"]


def test_concurrent_identical_requests_create_one_annotation(one):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        barrier = threading.Barrier(8)

        def send(_: int) -> Any:
            barrier.wait(10)
            return annotate(c, s, sid, KEY)

        with ThreadPoolExecutor(8) as pool:
            answers = list(pool.map(send, range(8)))
        assert {r.status_code for r in answers} == {201}
        assert len({r.json()["annotation_id"] for r in answers}) == 1
        assert len(listed(c, s, sid)) == 1
        svc = service(c)
        assert (svc.counters.get("annotations_created"), svc.counters.get("idempotency_replays")) == (1, 7)
        assert len(svc._idem_locks) == 0


@pytest.mark.parametrize(
    ("offset", "replays"), [(timedelta(hours=24) - timedelta(microseconds=1), True), (timedelta(hours=24), False)]
)
def test_the_replay_window_is_24_hours(one, monkeypatch, offset, replays):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        svc = service(c)
        begin = svc._utc()
        monkeypatch.setattr(svc, "_utc", lambda: begin)
        first = annotate(c, s, sid, KEY).json()["annotation_id"]
        monkeypatch.setattr(svc, "_utc", lambda: begin + offset)
        second = annotate(c, s, sid, KEY).json()["annotation_id"]
        assert (second == first) is replays
        assert len(listed(c, s, sid)) == (1 if replays else 2)
        # the expired record was replaced, not kept beside the new one
        assert len(rows(c, "SELECT id FROM idempotency_records")) == 1


def test_a_replay_is_answered_after_the_access_checks(one, monkeypatch):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        assert annotate(c, s, sid, KEY).status_code == 201
        with monkeypatch.context() as m:
            restrict(c, m, ResourceAccess(devices=frozenset()))
            assert refusal(annotate(c, s, sid, KEY)) == (404, "session_not_found")
            # Nor does the refusal of a reused key tell a client without access that there is a note.
            assert refusal(annotate(c, s, sid, KEY, text="another text")) == (404, "session_not_found")
        assert annotate(c, s, sid, KEY).status_code == 201  # access returned: the record is still there
        assert c.post("/api/v1/auth/session/logout", headers=BROWSER).status_code in (200, 204)
        assert annotate(c, s, sid, KEY).status_code == 401
        assert service(c).counters.get("idempotency_replays") == 1


def test_a_replay_after_the_session_was_deleted_is_not_found(one):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        assert annotate(c, s, sid, KEY).status_code == 201
        svc = service(c)
        counts = on_loop(c, svc.ingestion.call_writer, lambda: svc.store.delete_sessions([sid], reason="retention"))
        assert counts["annotations"] == 1
        assert refusal(annotate(c, s, sid, KEY)) == (404, "session_not_found")
        assert rows(c, "SELECT * FROM user_annotations") == []


def test_a_session_deleted_between_the_checks_and_the_write_or_replay_is_not_found(one, monkeypatch):
    """Retention runs between the access check and the store access: nothing is stored without its session."""
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        svc = service(c)
        assert annotate(c, s, sid, KEY).status_code == 201
        real_record, real_create = svc.repo.idempotency, svc.repo.create_annotation

        def deleted_first(*a: Any) -> Any:
            found = real_record(*a)
            on_loop(c, svc.ingestion.call_writer, lambda: svc.store.delete_sessions([sid], reason="retention"))
            return found

        monkeypatch.setattr(svc.repo, "idempotency", deleted_first)
        assert refusal(annotate(c, s, sid, KEY)) == (404, "session_not_found")
        monkeypatch.setattr(svc.repo, "idempotency", real_record)
        assert svc.counters.get("idempotency_replays") == 0

        rec = live_recorder(c, "peer-synthetic-02")
        rec.boot()
        other = rec.session_id

        def deleted_then_create(*a: Any) -> bool:
            svc.store.delete_sessions([other], reason="retention")
            return bool(real_create(*a))

        monkeypatch.setattr(svc.repo, "create_annotation", deleted_then_create)
        assert refusal(annotate(c, s, other, OTHER_KEY)) == (404, "session_not_found")
        assert rows(c, "SELECT * FROM user_annotations") == []
        assert svc.counters.get("annotations_created") == 1
        assert len(rows(c, "SELECT id FROM idempotency_records")) == 1  # only the first request's


def test_a_lost_response_and_a_restart_are_recovered_by_a_retry(one, monkeypatch):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        svc = service(c)
        real = svc.create_annotation

        async def lost(*a: Any) -> Any:
            await real(*a)
            raise ConnectionResetError("the answer was lost")

        monkeypatch.setattr(svc, "create_annotation", lost)
        assert annotate(c, s, sid, KEY).status_code == 500
        (stored,) = listed(c, s, sid)
        cookie = refresh_cookie(c)
    with history_client(tmp_path) as c:
        r = c.post("/api/v1/auth/session/refresh", headers={**BROWSER, "Cookie": f"auralis_refresh={cookie}"})
        s = r.json()
        again = annotate(c, s, sid, KEY)
        assert (again.status_code, again.json()) == (201, stored)
        assert listed(c, s, sid) == [stored]


def test_the_annotation_and_its_idempotency_record_commit_together(one, monkeypatch):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)

        def broken(*a: Any) -> None:
            raise OSError("disk I/O error at C:/secret")

        with monkeypatch.context() as m:
            m.setattr(DeviceRepository, "record_idempotency", staticmethod(broken))
            r = annotate(c, s, sid, KEY)
            assert refusal(r) == (503, "service_unavailable")
            assert r.json()["error"]["retryable"] is True
            assert "secret" not in r.text
        assert listed(c, s, sid) == []
        assert service(c).counters.get("persistence_failures") == 1
        assert annotate(c, s, sid, KEY).status_code == 201
        assert len(listed(c, s, sid)) == 1


# --------------------------------------------------------------------------- ownership, shutdown, contention
NEW = AnnotationCreate(occurred_at=None, category="note", text="held")


def test_a_cancelled_request_still_owns_its_write_and_a_retry_replays(one, monkeypatch):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        svc = service(c)
        who = principal()
        held = Held(monkeypatch, svc.repo, "create_annotation")
        first = start(c, svc.create_annotation, who, sid, NEW, KEY)
        assert held.started.wait(5.0)
        cancel(c, first)
        retry = start(c, svc.create_annotation, who, sid, NEW, KEY)
        wait_for(lambda: svc.in_flight == 2)
        assert not first.done()
        assert not retry.done()
        held.release.set()
        assert isinstance(outcome(c, first), asyncio.CancelledError)
        replayed = outcome(c, retry)
        assert replayed.status_code == 201
        assert [a["annotation_id"] for a in listed(c, s, sid)] == [replayed.annotation.annotation_id]
        assert svc.counters.get("writes_completed_after_cancellation") == 1
        assert svc.counters.get("idempotency_replays") == 1
        assert (svc.in_flight, len(svc._idem_locks)) == (0, 0)


def test_a_cancelled_write_that_fails_is_counted_and_leaves_nothing(one, monkeypatch):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        svc = service(c)
        started, release = threading.Event(), threading.Event()

        def failing(*a: Any) -> bool:
            started.set()
            assert release.wait(10.0)
            raise OSError("disk I/O error")

        monkeypatch.setattr(svc.repo, "create_annotation", failing)
        task = start(c, svc.create_annotation, principal(), sid, NEW, None)
        assert started.wait(5.0)
        cancel(c, task)
        release.set()
        assert isinstance(outcome(c, task), asyncio.CancelledError)
        assert svc.counters.get("persistence_failures") == 1
        assert listed(c, s, sid) == []


def test_stopping_drains_running_requests_and_refuses_new_ones(one, monkeypatch):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        svc = service(c)
        held = Held(monkeypatch, svc.repo, "create_annotation")
        writing = start(c, svc.create_annotation, principal(), sid, NEW, None)
        assert held.started.wait(5.0)
        stopping = start(c, svc.stop, 5.0)
        wait_for(lambda: svc.readiness()[2] == "stopping")
        r = get(c, s, f"/{sid}")
        assert (refusal(r), r.json()["error"]["retryable"]) == ((503, "service_unavailable"), True)
        assert svc.counters.get("operations_refused_stopping") == 1
        assert not stopping.done()  # it waits for the write
        held.release.set()
        assert outcome(c, stopping) == []
        assert outcome(c, writing).status_code == 201


def test_a_shutdown_that_cannot_wait_says_what_did_not_finish(one, monkeypatch):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        svc = service(c)
        held = Held(monkeypatch, svc.repo, "create_annotation")
        writing = start(c, svc.create_annotation, principal(), sid, NEW, None)
        assert held.started.wait(5.0)
        assert on_loop(c, svc.stop, 0.05) == ["session_operations"]
        held.release.set()
        assert outcome(c, writing).status_code == 201


def test_annotations_and_ingestion_interleave_without_loss(one):
    """Both share the writer thread, first come first served: neither starves the other and every write is stored."""
    tmp_path, _ = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        rec = live_recorder(c, "peer-synthetic-02")
        rec.boot()
        target = rec.session_id

        def ingest() -> None:
            for _ in range(30):
                rec.windows(1)

        with ThreadPoolExecutor(5) as pool:
            jobs = [pool.submit(ingest)]
            jobs += [pool.submit(annotate, c, s, target, text=f"n{i}") for i in range(40)]
            done = [j.result(30) for j in jobs]
        assert {r.status_code for r in done[1:]} == {201}
        assert [w["window"]["device_seq"] for w in walk(c, s, f"/{target}/inferences", limit=7)] == list(range(30))
        assert sorted(a["text"] for a in listed(c, s, target)) == sorted(f"n{i}" for i in range(40))


def test_a_full_store_refuses_annotations_but_still_answers_replays_and_reads(one, monkeypatch):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        svc = service(c)
        first = annotate(c, s, sid, KEY).json()
        monkeypatch.setattr(svc.store, "database_bytes", lambda: svc.store.config.max_database_bytes)
        r = annotate(c, s, sid, OTHER_KEY)
        assert refusal(r) == (503, "service_unavailable")
        assert r.json()["error"]["retryable"] is False
        assert svc.counters.get("annotations_refused_capacity") == 1
        assert annotate(c, s, sid, KEY).json() == first
        assert listed(c, s, sid) == [first]


# ------------------------------------------------------------------------------------ recovery after a kill
CHILD = textwrap.dedent(
    """
    import asyncio, os, sys
    from pathlib import Path
    from _devices import KEY
    from _sessions import Recorder
    from _store import make_store
    from test_device_cancellation import principal
    from auralis_backend.contracts.session_models import AnnotationCreate
    from auralis_backend.ingestion.service import IngestionService
    from auralis_backend.persistence.devices import DeviceRepository
    from auralis_backend.sessions.service import SessionService

    async def main(root, point):
        store = make_store(Path(root))
        rec = Recorder(store)
        rec.boot().windows(1)
        ingestion = IngestionService(store)
        ingestion.start()
        svc = SessionService(storage_enabled=True)
        svc.start(store, ingestion)
        print("SESSION", rec.session_id, flush=True)
        if point == "before_commit":  # the annotation row is inserted, its idempotency record is next
            DeviceRepository.record_idempotency = staticmethod(lambda *a: os._exit(17))
        else:  # committed, and the caller never learns it
            real = svc.repo.create_annotation
            def committed_then_killed(*a):
                assert real(*a) is True
                os._exit(17)
            svc.repo.create_annotation = committed_then_killed
        body = AnnotationCreate(occurred_at=None, category="note", text="held")
        await svc.create_annotation(principal(), rec.session_id, body, KEY)

    asyncio.run(main(sys.argv[1], sys.argv[2]))
    """
)


@pytest.mark.parametrize(("point", "committed"), [("before_commit", 0), ("after_commit", 1)])
def test_a_killed_process_leaves_all_or_nothing_and_a_retry_leaves_one_annotation(tmp_path, point, committed):
    root = store_dir(tmp_path)
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(TESTS), os.environ.get("PYTHONPATH", "")]))
    proc = subprocess.run(  # noqa: S603 - the test's own interpreter and script
        [sys.executable, "-c", CHILD, str(root), point],
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
        check=False,
    )
    assert proc.returncode == 17, proc.stderr
    sid = proc.stdout.split()[1]

    async def recover() -> None:
        store = make_store(root)
        ingestion = IngestionService(store)
        ingestion.start()
        svc = SessionService(storage_enabled=True)
        svc.start(store, ingestion)

        def count(table: str) -> int:
            with store.reader().snapshot() as conn:
                return int(conn.exec_driver_sql(f"SELECT count(*) FROM {table}").scalar_one())  # noqa: S608

        try:
            assert count("user_annotations") == count("idempotency_records") == committed
            assert count("records") >= 2  # what ingestion had committed is intact
            answers = [await svc.create_annotation(principal(), sid, NEW, KEY) for _ in range(2)]
            assert answers[0] == answers[1]
            assert count("user_annotations") == count("idempotency_records") == 1
            assert svc.counters.get("annotations_created") == 1 - committed
        finally:
            await svc.stop(1.0)
            await ingestion.stop()
            store.close()

    asyncio.run(recover())


def test_a_restore_brings_back_the_annotations_of_the_backup_and_no_replay(one, capsys):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        kept = annotate(c, s, sid, KEY, text=CANARY).json()
        cursor = get(c, s, f"/{sid}/inferences", limit=1).json()["page"]["next_cursor"]
    name = backup(tmp_path, capsys)
    with history_client(tmp_path) as c:
        s = enrol(c)
        annotate(c, s, sid, text="after the backup")
        assert len(listed(c, s, sid)) == 2
    restore(tmp_path, capsys, name)
    with history_client(tmp_path) as c:
        assert get(c, s, f"/{sid}").status_code == 401  # restored credentials are void
        s = enrol(c)
        assert listed(c, s, sid) == [kept]
        # the device needs reauthorisation; its history stays readable and annotatable, its identity unchanged
        assert get(c, s, f"/{sid}").json()["session_id"] == sid
        assert refusal(get(c, s, f"/{sid}/inferences", cursor=cursor))[0] in (400, 410)
        again = annotate(c, s, sid, KEY, text=CANARY)
        assert again.status_code == 201
        assert again.json()["annotation_id"] != kept["annotation_id"]


# ----------------------------------------------------------------------------------------------- redaction
def test_annotation_text_and_keys_reach_neither_the_log_nor_errors_nor_metadata_nor_the_disk(one, capfd, monkeypatch):
    tmp_path, sid = one
    with history_client(tmp_path, log_level="DEBUG", log_format="json") as c:
        s = enrol(c)
        answers = [
            annotate(c, s, sid, KEY, text=CANARY),
            annotate(c, s, sid, KEY, text=CANARY),
        ]
        assert [r.json()["text"] for r in answers] == [CANARY, CANARY]  # the search below can find it
        errors = [
            annotate(c, s, sid, KEY, text=CANARY + "!"),
            annotate(c, s, sid, text=CANARY + "\x00"),
            annotate(c, s, sid, text=CANARY * 40),
            annotate(c, s, "ses_" + "0" * 24, text=CANARY),
        ]
        with monkeypatch.context() as m:

            def broken(*a: Any) -> bool:
                raise OSError(f"{a}")

            m.setattr(service(c).repo, "create_annotation", broken)
            errors.append(annotate(c, s, sid, text=CANARY))
        assert [r.status_code for r in errors] == [422, 422, 422, 404, 503]
        errors += [c.get("/health/ready"), c.get("/metrics", headers=bearer(s))]
        for table in ("idempotency_records", "change_log", "storage_events", "deletion_audit", "storage_metadata"):
            dump = str(rows(c, f"SELECT * FROM {table}"))  # noqa: S608
            assert "canary-note" not in dump
            assert KEY not in dump
        for f in store_dir(tmp_path).rglob("*"):  # the database, its WAL and shared memory while in use
            if f.is_file() and f.name != "gateway.lock":
                try:
                    data = f.read_bytes()
                except PermissionError:
                    continue
                assert b"canary-note" not in data, f.name
    written = "".join(capfd.readouterr())
    assert '"event": "annotation.created"' in written
    for text in (written, *(r.text for r in errors)):
        assert "canary-note" not in text
        assert KEY not in text


def test_metrics_have_a_fixed_set_of_names(one):
    tmp_path, sid = one
    with history_client(tmp_path) as c:
        s = enrol(c)
        annotate(c, s, sid)
        walk(c, s, origin="simulated")
        snapshot = service(c).counters.snapshot()
        assert set(snapshot) == set(SESSION_COUNTERS)  # no identifier can become a name


def test_the_service_before_and_without_a_store():
    async def scenario() -> None:
        svc = SessionService(storage_enabled=True)
        svc.start(None, None)
        assert svc.readiness()[2] == "storage_unavailable"
        with pytest.raises(HistoryUnavailableError, match="storage_unavailable"):
            await svc.get_session(principal(), "ses_" + "0" * 24)
        assert await svc.stop(0.1) == []

    asyncio.run(scenario())
