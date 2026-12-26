"""The consent, privacy and retention operations over HTTP, through the application as it is built for ``serve``: states
and transitions, notice versions, who may decide what, what the summary counts and to whom, and the effect of a decision
on recording and analytics. Synthetic data in encrypted temporary stores only."""

from __future__ import annotations

import inspect
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest

from _analytics import summary as analytics
from _analytics import trends
from _auth import BROWSER
from _devices import (
    AdvertisingTransport,
    bearer,
    emit,
    enrol,
    headers,
    on_loop,
    register,
    restrict,
    wait_for,
    wait_state,
)
from _privacy import (
    CONSENTS,
    FORBIDDEN,
    INVALID,
    PRIVACY,
    REQUIRED,
    RETENTION,
    UNAVAILABLE,
    consents,
    grant,
    privacy_client,
    set_retention,
    statuses,
    store_of,
    summary,
    withdraw,
)
from _sessions import Recorder, annotate, get, history_client, recording, refusal
from auralis_backend import __main__ as cli
from auralis_backend.app import create_app
from auralis_backend.auth.policy import ResourceAccess
from auralis_backend.domain import notices
from auralis_backend.domain.application import ConsentPurpose
from auralis_backend.domain.common import DataOrigin
from auralis_backend.persistence.privacy import BYTES_PER_RECORD
from auralis_backend.privacy import retention as job_module
from auralis_backend.privacy import service as privacy_module
from auralis_backend.settings import Settings

ALL = ("local_storage", "analytics", "export")
ADMIN = ["read", "write", "admin"]
UNKNOWN_DEVICE = "dev_" + "0" * 24


# ------------------------------------------------------------------------------------------------ the states
def test_nothing_is_consented_to_after_an_installation(tmp_path):
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        r = c.get(CONSENTS, headers=headers(s))
        assert r.json() == [
            {
                "purpose": p,
                "status": "not_asked",
                "policy_version": notices.current_version(ConsentPurpose(p)),
                "changed_at": None,
            }
            for p in ALL
        ]


def test_a_decision_is_for_one_purpose_and_reported_with_its_time(tmp_path):
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        r = grant(c, s, "analytics")
        assert r.status_code == 201
        assert r.headers["location"] == CONSENTS
        assert (r.json()["status"], r.json()["policy_version"]) == ("granted", "analytics-1")
        assert consents(c, s)["analytics"] == r.json()
        assert statuses(c, s) == {"local_storage": "not_asked", "analytics": "granted", "export": "not_asked"}
        w = withdraw(c, s, "analytics")
        assert w.status_code == 200
        assert w.json()["status"] == "withdrawn"
        assert w.json()["changed_at"] > r.json()["changed_at"]


def test_repeating_a_decision_answers_the_same_record(tmp_path):
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        first = grant(c, s, "export")
        again = grant(c, s, "export")
        assert (again.status_code, again.json()) == (201, first.json())
        first = withdraw(c, s, "export")
        assert withdraw(c, s, "export").json() == first.json()


def test_a_refusal_can_be_recorded_before_anything_was_granted(tmp_path):
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        assert withdraw(c, s, "analytics").json()["status"] == "withdrawn"


def test_decisions_belong_to_the_user_and_not_to_a_client(tmp_path):
    with privacy_client(tmp_path) as c:
        admin = enrol(c, scopes=ADMIN)
        first = enrol(c)
        granted = grant(c, first, "analytics").json()
        second = enrol(c, "Another browser")
        assert consents(c, second)["analytics"] == granted  # enrolling neither gives consent nor ends it
        renewed = c.post("/api/v1/auth/session/refresh", headers={**bearer(second), **BROWSER})
        assert renewed.status_code == 200
        assert consents(c, renewed.json())["analytics"] == granted
        withdrawn = withdraw(c, first, "analytics").json()
        again = c.post("/api/v1/auth/session/refresh", headers={**bearer(renewed.json()), **BROWSER})
        assert consents(c, again.json())["analytics"] == withdrawn  # a renewed credential renews no consent
        granted = grant(c, first, "analytics").json()
        path = f"/api/v1/auth/clients/{first['client_id']}/revocation"
        assert c.post(path, headers=bearer(admin)).status_code == 200
        assert consents(c, admin)["analytics"] == granted


def test_decisions_survive_a_restart(tmp_path):
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        granted = grant(c, s, "analytics").json()
        withdrawn = withdraw(c, s, "export").json()
        limit = set_retention(c, enrol(c, scopes=ADMIN), 30, 7).json()
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        now = consents(c, s)
        assert (now["analytics"], now["export"], now["local_storage"]["status"]) == (granted, withdrawn, "not_asked")
        assert summary(c, s)["retention"] == limit


# ------------------------------------------------------------------------------------------- notice versions
@pytest.mark.parametrize(
    "version",
    [
        None,
        "",
        " ",
        " analytics-1",
        "analytics-1 ",
        "analytics-1\n",
        "analytics-1\u0000",
        "ANALYTICS-1",
        "analytics-0",
        "analytics-2",
        "local-storage-1",
        "x" * 33,
        1,
        True,
        ["analytics-1"],
    ],
)
def test_a_grant_names_exactly_the_notice_in_force(tmp_path, version):
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        r = c.post(CONSENTS, json={"purpose": "analytics", "policy_version": version}, headers=headers(s))
        assert refusal(r) == INVALID
        assert "analytics-1" not in r.text.replace('"analytics-1"', "")
        assert statuses(c, s)["analytics"] == "not_asked"


def test_the_refusal_of_a_version_says_where_and_why_but_not_what_was_sent(tmp_path):
    with privacy_client(tmp_path) as c:
        r = grant(c, enrol(c), "analytics", "a-version-nobody-published")
        assert refusal(r) == INVALID
        [detail] = r.json()["error"]["details"]
        assert detail["location"] == ["body", "policy_version"]
        assert detail["issue"] == "unsupported_policy_version"
        assert "nobody" not in r.text


@pytest.mark.parametrize(
    "body",
    [{}, {"purpose": "analytics"}, {"policy_version": "analytics-1"}, {"purpose": "marketing", "policy_version": "x"}],
)
def test_an_incomplete_grant_is_refused(tmp_path, body):
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        assert refusal(c.post(CONSENTS, json=body, headers=headers(s))) == INVALID
        extra = {"purpose": "analytics", "policy_version": "analytics-1", "status": "granted"}
        assert refusal(c.post(CONSENTS, json=extra, headers=headers(s))) == INVALID
        assert refusal(withdraw(c, s, "marketing")) == INVALID


def test_a_new_notice_has_to_be_agreed_to_again(tmp_path, monkeypatch):
    with privacy_client(tmp_path) as c:
        assert grant(c, enrol(c), "analytics").status_code == 201
    new = notices.Notice(ConsentPurpose.ANALYTICS, "analytics-2", "another text")
    monkeypatch.setitem(notices.NOTICES, ConsentPurpose.ANALYTICS, new)
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        record = consents(c, s)["analytics"]
        assert (record["status"], record["policy_version"]) == ("not_asked", "analytics-2")
        assert record["changed_at"] is not None  # the grant ended, it was not forgotten
        assert refusal(trends(c, s, UNKNOWN_DEVICE, *SPAN)) == REQUIRED
        assert refusal(grant(c, s, "analytics", "analytics-1")) == INVALID
        assert grant(c, s, "analytics", "analytics-2").status_code == 201
        assert trends(c, s, UNKNOWN_DEVICE, *SPAN).status_code == 200


# --------------------------------------------------------------------------------------------- who may do what
def test_each_operation_needs_its_scope(tmp_path):
    with privacy_client(tmp_path) as c:
        reader, writer = enrol(c, scopes=["read"]), enrol(c, scopes=["write"])
        assert c.get(CONSENTS, headers=headers(reader)).status_code == 200
        assert c.get(PRIVACY, headers=headers(reader)).status_code == 200
        for r in (grant(c, reader, "analytics"), withdraw(c, reader, "analytics"), set_retention(c, reader)):
            assert refusal(r) == FORBIDDEN
        for r in (c.get(CONSENTS, headers=headers(writer)), c.get(PRIVACY, headers=headers(writer))):
            assert refusal(r) == FORBIDDEN
        assert refusal(set_retention(c, writer, 30)) == FORBIDDEN  # the limit deletes: only an administrator sets it
        assert grant(c, writer, "analytics").status_code == 201
        assert refusal(c.get(PRIVACY)) == (401, "unauthenticated")
        assert statuses(c, reader)["analytics"] == "granted"


@pytest.mark.parametrize(
    "access",
    [ResourceAccess(devices=frozenset({UNKNOWN_DEVICE})), ResourceAccess(origins=frozenset({DataOrigin.SIMULATED}))],
)
def test_a_restricted_client_can_stop_processing_but_not_start_it(tmp_path, monkeypatch, access):
    """A consent covers every device and origin, so a client that may see some of them cannot give it."""
    with privacy_client(tmp_path) as c:
        s = enrol(c, scopes=ADMIN)
        assert grant(c, s, "analytics").status_code == 201
        restrict(c, monkeypatch, access)
        assert refusal(grant(c, s, "export")) == FORBIDDEN
        assert refusal(set_retention(c, s, 1)) == FORBIDDEN
        assert withdraw(c, s, "analytics").status_code == 200
        assert statuses(c, s) == {"local_storage": "not_asked", "analytics": "withdrawn", "export": "not_asked"}


# ------------------------------------------------------------------------------------------------- retention
def test_recordings_are_kept_until_a_limit_is_set(tmp_path):
    with privacy_client(tmp_path) as c:
        s = enrol(c, scopes=ADMIN)
        assert summary(c, s)["retention"] == {"records_days": None, "logs_days": 14}
        r = set_retention(c, s, 365, 30)
        assert (r.status_code, r.json()) == (200, {"records_days": 365, "logs_days": 30})
        assert summary(c, s)["retention"] == r.json()
        assert set_retention(c, s, None, 30).json() == {"records_days": None, "logs_days": 30}


@pytest.mark.parametrize("value", [1, 3650])
def test_the_bounds_of_the_limit_are_included(tmp_path, value):
    with privacy_client(tmp_path) as c:
        assert set_retention(c, enrol(c, scopes=ADMIN), value, 90 if value > 1 else 1).status_code == 200


@pytest.mark.parametrize(
    "body",
    [{"records_days": v, "logs_days": 14} for v in (0, -1, 3651, True, False, "30", 30.0, 1.5, [30], 10**30)]
    + [{"records_days": None, "logs_days": v} for v in (0, -1, 91, True, "7", 7.0, None)]
    + [{}, {"records_days": 30}, {"logs_days": 14}, {"records_days": 30, "logs_days": 14, "backups_days": 3}, None],
)
def test_anything_but_whole_days_in_range_is_refused(tmp_path, body):
    with privacy_client(tmp_path) as c:
        s = enrol(c, scopes=ADMIN)
        assert refusal(c.put(RETENTION, json=body, headers=headers(s))) == INVALID
        assert summary(c, s)["retention"] == {"records_days": None, "logs_days": 14}


# ------------------------------------------------------------------------------------------------ the summary
SPAN = ("2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z")
LATER = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


@pytest.fixture
def held(tmp_path):
    """Two devices: one with live records in two sessions (one conflicting re-delivery), one simulated."""
    with recording(tmp_path) as store:
        live = Recorder(store, "live-1", origin="device_live")
        live.boot().windows(3).disconnect()
        first = live.session_id
        live.clock.now = LATER
        live.boot().windows(2).status(1).event().disconnect()
        other = Recorder(store, "syn-1", start=LATER + timedelta(days=1))
        other.boot().windows(4).disconnect()
        store.ensure_device(live.ref.transport_kind, "never-connected")
    return tmp_path, live, other, first


def test_an_empty_store_is_summarised_as_empty(tmp_path):
    with privacy_client(tmp_path) as c:
        body = summary(c, enrol(c))
        assert (body["devices"], body["sessions"], body["records"], body["oldest_record_at"]) == (0, 0, 0, None)
        assert body["storage_bytes"] > 0  # the file exists
        assert body["encryption_at_rest"] == "application_encrypted"
        assert [x["purpose"] for x in body["consents"]] == list(ALL)


def test_a_plaintext_database_is_never_reported_as_encrypted(tmp_path, monkeypatch):
    plain = tmp_path / "plain.db"
    with closing(sqlite3.connect(plain)) as db:
        db.execute("CREATE TABLE t (x)")
        db.commit()
    with privacy_client(tmp_path / "app") as c:
        s = enrol(c)
        assert summary(c, s)["encryption_at_rest"] == "application_encrypted"
        monkeypatch.setattr(type(store_of(c)), "db_path", property(lambda _: plain))
        assert summary(c, s)["encryption_at_rest"] == "none"
        monkeypatch.undo()


def test_the_summary_counts_what_is_held(held):
    tmp_path, live, _, first = held
    with history_client(tmp_path) as c:
        s = enrol(c)
        body = summary(c, s)
        records = 0
        with store_of(c).reader().snapshot() as conn:
            records = conn.exec_driver_sql("SELECT count(*) FROM records").scalar_one()
        assert (body["devices"], body["sessions"], body["records"]) == (3, 3, records)
        assert records == (1 + 3) + (1 + 2 + 1 + 1) + (1 + 4)
        assert body["oldest_record_at"] == get(c, s, f"/{first}").json()["first_received_at"]
        assert body["consents"] == list(consents(c, s).values())
        assert body["storage_bytes"] == store_of(c).database_bytes()
        assert live.device_id not in json.dumps(body)


@pytest.mark.parametrize("scope", ["device", "origin", "nothing"])
def test_a_restricted_client_learns_nothing_about_the_rest(held, monkeypatch, scope):
    """Not even through the size of the database, which every record of the others changes."""
    tmp_path, _, other, _ = held
    access, expected = {
        "device": (ResourceAccess(devices=frozenset({other.device_id})), (1, 1, 5)),
        "origin": (ResourceAccess(origins=frozenset({DataOrigin.DEVICE_LIVE})), (3, 2, 9)),
        "nothing": (ResourceAccess(devices=frozenset()), (0, 0, 0)),
    }[scope]
    with history_client(tmp_path) as c:
        s = enrol(c)
        restrict(c, monkeypatch, access)
        body = summary(c, s)
        assert (body["devices"], body["sessions"], body["records"]) == expected
        assert body["storage_bytes"] == expected[2] * BYTES_PER_RECORD
        if scope == "device":
            assert body["oldest_record_at"].startswith("2026-12-06")
        if scope == "nothing":
            assert body["oldest_record_at"] is None

        def more() -> None:
            hidden = Recorder(store_of(c), "hidden", start=LATER - timedelta(days=30))
            hidden.origin = DataOrigin.SIMULATED
            hidden.boot().windows(20).disconnect()

        on_loop(c, c.app.state.runtime.telemetry.ingestion.call_writer, more)
        if scope != "origin":
            assert summary(c, s) == body


def test_an_expired_session_is_not_counted(held):
    tmp_path = held[0]
    with history_client(tmp_path) as c:
        s = enrol(c, scopes=ADMIN)
        assert set_retention(c, s, 1).status_code == 200
        store, writer = store_of(c), c.app.state.runtime.telemetry.ingestion.call_writer
        now = LATER + timedelta(days=1, hours=23)
        for sessions in (2, 1):
            assert on_loop(c, writer, lambda: store.retention_step(now, limit=1000)).expired is not None
            assert summary(c, s)["sessions"] == sessions
            on_loop(c, writer, lambda: [store.retention_step(now, limit=1000) for _ in range(2)])
        body = summary(c, s)
        assert (body["records"], body["devices"]) == (5, 3)
        assert body["oldest_record_at"].startswith("2026-12-06")
        [left] = get(c, s, origin="simulated").json()["items"]
        assert get(c, s, f"/{left['session_id']}").status_code == 200


# --------------------------------------------------------------------------------------- effects: analytics
def test_an_application_as_served_gives_analytics_after_consent_and_only_then(held):
    tmp_path, live, _, first = held
    with history_client(tmp_path) as c:
        s = enrol(c)

        def ask() -> list:
            return [analytics(c, s, first), trends(c, s, live.device_id, *SPAN)]

        assert [refusal(r) for r in ask()] == [REQUIRED] * 2
        assert grant(c, s, "export").status_code == 201  # a consent for another purpose
        assert [refusal(r) for r in ask()] == [REQUIRED] * 2
        assert grant(c, s, "analytics").status_code == 201
        answers = [r.json() for r in ask()]
        assert answers[0]["coverage"]["windows"]["observed"] == 3
        assert sum(b["windows"]["observed"] for b in answers[1]) == 3
        features = {f["feature"]: f["status"] for f in c.get("/api/v1/features", headers=headers(s)).json()}
        assert features["analytics.trends"] == features["privacy.consent"] == features["privacy.summary"] == "available"
        assert features["privacy.export"] == "requires_backend"
        assert withdraw(c, s, "analytics").status_code == 200
        assert [refusal(r) for r in ask()] == [REQUIRED] * 2
        assert get(c, s, f"/{first}").status_code == 200  # the history is stored data, not analytics
        assert grant(c, s, "analytics").status_code == 201
        assert [r.json() for r in ask()] == answers
    with history_client(tmp_path) as c:
        assert analytics(c, enrol(c), first).json() == answers[0]


# --------------------------------------------------------------------------------------- effects: recording
def peers() -> AdvertisingTransport:
    transport = AdvertisingTransport()
    transport.add("syn-1")
    return transport


def connect(c, s, device_id: str):
    return c.post(f"/api/v1/devices/{device_id}/connection-attempts", headers=headers(s))


def test_a_registered_device_records_only_with_consent(tmp_path):
    transport = peers()
    with privacy_client(tmp_path, transport) as c:
        s = enrol(c)
        d = register(c, s)  # a registration names a device; it records nothing
        assert d["connection_state"] == "disconnected"
        r = connect(c, s, d["device_id"])
        assert refusal(r) == REQUIRED
        assert transport.connects == 0
        assert grant(c, s, "local_storage").status_code == 201
        assert transport.connects == 0  # the consent alone connects nothing
        assert connect(c, s, d["device_id"]).status_code == 202
        wait_state(c, s, d["device_id"], "streaming")
        emit(c, transport, "syn-1", 2)
        before = summary(c, s)
        assert before["records"] > 2
        assert withdraw(c, s, "local_storage").status_code == 200
        assert transport.active == {}  # the connection has ended before the answer
        wait_state(c, s, d["device_id"], "disconnected")
        after = summary(c, s)
        assert (after["records"], after["sessions"]) == (before["records"], before["sessions"])
        assert refusal(connect(c, s, d["device_id"])) == REQUIRED
        [session] = get(c, s, origin="simulated").json()["items"]
        note = annotate(c, s, session["session_id"])
        assert refusal(note) == REQUIRED  # a note is stored data too
        assert grant(c, s, "local_storage").status_code == 201
        assert transport.active == {}
        assert annotate(c, s, session["session_id"]).status_code == 201


def test_a_note_that_was_stored_is_answered_again_after_a_withdrawal(held):
    tmp_path, _, _, first = held
    with history_client(tmp_path) as c:
        s = enrol(c)
        stored = annotate(c, s, first, "key-0123456789abcdef")
        assert stored.status_code == 201
        assert withdraw(c, s, "local_storage").status_code == 200
        again = annotate(c, s, first, "key-0123456789abcdef")
        assert (again.status_code, again.json()) == (201, stored.json())  # nothing further is stored
        assert refusal(annotate(c, s, first, "key-aaaaaaaaaaaaaaaa")) == REQUIRED
        assert refusal(annotate(c, s, "ses_" + "0" * 24)) == (404, "session_not_found")


# ----------------------------------------------------------------------------------------------- availability
def test_without_the_store_nothing_can_be_decided_or_reported():
    with privacy_client(None) as c:
        s = enrol(c, scopes=ADMIN)
        answers = [
            c.get(PRIVACY, headers=headers(s)),
            c.get(CONSENTS, headers=headers(s)),
            grant(c, s, "analytics"),
            withdraw(c, s, "analytics"),
            set_retention(c, s),
        ]
        assert [refusal(r) for r in answers] == [UNAVAILABLE] * 5
        assert all("retry-after" not in r.headers for r in answers)
        part = {x["name"]: x for x in c.get("/health/ready").json()["components"]}["privacy_management"]
        assert (part["status"], part["required"]) == ("disabled", False)


def test_there_is_no_way_to_consent_but_the_operation(monkeypatch):
    assert not [name for name in Settings.model_fields if "consent" in name]
    assert not [p for p in inspect.signature(create_app).parameters if "consent" in p]
    assert "change_consent" not in inspect.getsource(cli)


def test_a_database_exchanged_on_disk_does_not_bring_a_grant_back(tmp_path):
    """Files copied back by hand, without ``storage-restore``: the credential anchor shows it, and the consents end with
    the credentials."""
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        assert grant(c, s, "analytics").status_code == 201
    db = tmp_path / "store" / "gateway.db"
    old = db.read_bytes()
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        assert withdraw(c, s, "analytics").status_code == 200
    db.write_bytes(old)
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        assert statuses(c, s)["analytics"] == "not_asked"
        assert refusal(trends(c, s, UNKNOWN_DEVICE, *SPAN)) == REQUIRED


def test_a_store_without_its_anchor_has_no_consent(tmp_path):
    with privacy_client(tmp_path) as c:
        assert grant(c, enrol(c), "analytics").status_code == 201
        assert set_retention(c, enrol(c, scopes=ADMIN), 30).status_code == 200
    (tmp_path / "store" / "auth-anchor.json").unlink()
    with privacy_client(tmp_path) as c:
        s = enrol(c)
        assert statuses(c, s)["analytics"] == "not_asked"
        assert summary(c, s)["retention"]["records_days"] is None


def test_a_consent_withdrawn_while_a_connection_is_prepared_refuses_it(tmp_path, monkeypatch):
    transport = peers()
    with privacy_client(tmp_path, transport) as c:
        s = enrol(c)
        d = register(c, s)
        assert grant(c, s, "local_storage").status_code == 201
        store = store_of(c)
        real = store.ensure_device

        def withdrawn_meanwhile(*a, **k):
            found = real(*a, **k)
            store.consent.withdrawing(ConsentPurpose.LOCAL_STORAGE)
            return found

        with monkeypatch.context() as m:
            m.setattr(store, "ensure_device", withdrawn_meanwhile)
            assert refusal(connect(c, s, d["device_id"])) == REQUIRED
        assert transport.connects == 0
        store.consent.unsettle(ConsentPurpose.LOCAL_STORAGE)
        assert refusal(connect(c, s, d["device_id"])) == UNAVAILABLE


def test_a_missing_anchor_ends_the_consents_also_when_no_client_is_left(tmp_path):
    with privacy_client(tmp_path) as c:
        s = enrol(c, scopes=ADMIN)
        assert grant(c, s, "analytics").status_code == 201
        assert c.post(f"/api/v1/auth/clients/{s['client_id']}/revocation", headers=bearer(s)).status_code == 200
    (tmp_path / "store" / "auth-anchor.json").unlink()
    with privacy_client(tmp_path) as c:
        assert statuses(c, enrol(c))["analytics"] == "not_asked"


# ------------------------------------------------------------------------------------------ the application's tasks
def lose_a_withdrawal(c, s, monkeypatch) -> None:
    """The user withdraws while the disk fails: refused from now on, and not stored."""
    from auralis_backend.persistence.store import StorageError  # noqa: PLC0415

    def fail(*_a, **_k):
        raise StorageError("disk_io", "disk full")

    assert grant(c, s, "analytics").status_code == 201
    with monkeypatch.context() as m:
        m.setattr(store_of(c), "change_consent", fail)
        assert refusal(withdraw(c, s, "analytics")) == UNAVAILABLE
    assert store_of(c).stored_consent(ConsentPurpose.ANALYTICS).status == "granted"


def test_the_application_repeats_a_withdrawal_that_was_not_stored(tmp_path, monkeypatch):
    monkeypatch.setattr(privacy_module, "MAINTENANCE_INTERVAL_S", 0.2)
    with privacy_client(tmp_path) as c:
        lose_a_withdrawal(c, enrol(c), monkeypatch)
        wait_for(lambda: store_of(c).stored_consent(ConsentPurpose.ANALYTICS).status == "withdrawn", 5.0)


def test_the_application_stores_a_withdrawal_that_is_left_over_when_it_stops(tmp_path, monkeypatch):
    with privacy_client(tmp_path) as c:
        lose_a_withdrawal(c, enrol(c), monkeypatch)
        assert len(list(tmp_path.rglob("consent-withdrawals.json"))) == 1
        store, sessions, seen = store_of(c), c.app.state.runtime.sessions, []
        stop = sessions.stop

        async def next_to_stop(timeout_s: float) -> list[str]:
            seen.append(store.stored_consent(ConsentPurpose.ANALYTICS).status)
            return await stop(timeout_s)

        monkeypatch.setattr(sessions, "stop", next_to_stop)
    # Stored while everything else still runs; neither the closing store nor the next start has to complete it.
    assert seen == ["withdrawn"]
    assert list(tmp_path.rglob("consent-withdrawals.json")) == []
    with privacy_client(tmp_path) as c:
        assert statuses(c, enrol(c))["analytics"] == "withdrawn"


def test_the_application_applies_the_limit_without_being_asked(held, monkeypatch):
    tmp_path, *_ = held
    monkeypatch.setattr(job_module, "FIRST_RUN_S", 0.0)
    monkeypatch.setattr(job_module, "INTERVAL_S", 0.01)
    monkeypatch.setattr(job_module.RetentionJob, "start", in_2027(job_module.RetentionJob.start))
    with history_client(tmp_path) as c:
        s = enrol(c, scopes=ADMIN)
        assert summary(c, s)["sessions"] == 3
        assert set_retention(c, s, 30).status_code == 200
        wait_for(lambda: summary(c, s)["sessions"] == 0, 5.0)


def in_2027(start):
    """The job of the application with its clock in 2027, whenever the test runs."""

    def started(job, store, ingestion):
        began = datetime.now(UTC)
        job._utc = lambda: datetime(2027, 6, 1, tzinfo=UTC) + (datetime.now(UTC) - began)
        start(job, store, ingestion)

    return started


def test_nothing_is_permitted_when_the_consents_cannot_be_read_at_the_start(tmp_path, monkeypatch):
    with privacy_client(tmp_path) as c:
        assert grant(c, enrol(c), "analytics").status_code == 201
    from auralis_backend.persistence.store import StorageError, TelemetryStore  # noqa: PLC0415

    def fail(*_a, **_k):
        raise StorageError("disk_io", "unreadable")

    with monkeypatch.context() as m:
        m.setattr(TelemetryStore, "refresh_consent", fail)
        with privacy_client(tmp_path) as c:
            s = enrol(c)
            assert refusal(trends(c, s, UNKNOWN_DEVICE, *SPAN)) == UNAVAILABLE
            assert refusal(c.get(CONSENTS, headers=headers(s))) == UNAVAILABLE
            m.undo()
            assert statuses(c, s)["analytics"] == "granted"
            assert trends(c, s, UNKNOWN_DEVICE, *SPAN).status_code == 200


def test_nothing_personal_is_logged(tmp_path, capfd):
    with privacy_client(tmp_path) as c:
        s = enrol(c, scopes=ADMIN)
        grant(c, s, "analytics")
        grant(c, s, "analytics", "not-a-version")
        withdraw(c, s, "analytics")
        set_retention(c, s, 30)
        summary(c, s)
    err = capfd.readouterr().err
    assert "privacy.consent_changed" in err
    assert "privacy.retention_replaced" in err
    assert "not-a-version" not in err
    assert s["access_token"] not in err
