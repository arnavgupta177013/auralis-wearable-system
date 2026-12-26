"""The durable consent of the local user (persistence/consent.py, revision 0006): every transition, what survives a
restart, a changed notice, a restore and a failed write, and the bounded audit of the changes. Synthetic, encrypted
temporary stores only."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from _harness import Clock
from _store import FakeProtector, Session, batch, device, make_store, undo_consent_privacy, undo_session_analytics
from auralis_backend.ble.compatibility import TransportKind
from auralis_backend.domain import notices
from auralis_backend.domain.application import ConsentPurpose
from auralis_backend.persistence.consent import AUDIT_LIMIT, ConsentRegister, ConsentState, ConsentUnavailableError
from auralis_backend.persistence.retention import DEFAULT_LOGS_DAYS
from auralis_backend.persistence.store import StorageConfig, TelemetryStore, restore_backup

STORAGE, ANALYTICS, EXPORT = ConsentPurpose.LOCAL_STORAGE, ConsentPurpose.ANALYTICS, ConsentPurpose.EXPORT
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def reopened(tmp_path, *, at: datetime = T0) -> TelemetryStore:
    store = TelemetryStore(StorageConfig(tmp_path), FakeProtector(), clock=Clock(at))
    store.open()
    return store


def audit(store: TelemetryStore, topic: str | None = None) -> list[tuple[str, str]]:
    with store.reader().snapshot() as conn:
        rows = conn.execute(text("SELECT topic, change FROM privacy_events ORDER BY id")).all()
    return [(t, c) for t, c in rows if topic in (None, t)]


def hour(state: ConsentState) -> str:
    assert state.changed_at is not None
    return state.changed_at[:13]


def advance(store: TelemetryStore, **kw: float) -> None:
    store._clock.now += timedelta(**kw)  # type: ignore[attr-defined]


# ------------------------------------------------------------------------------------------------ transitions
def test_nothing_is_consented_to_in_a_new_store(tmp_path):
    store = make_store(tmp_path, consent=False)
    for purpose in ConsentPurpose:
        state = store.consent.state(purpose)
        assert (state.status, state.changed_at, state.revision) == ("not_asked", None, 0)
        assert store.consent.grant(purpose) is None
    assert audit(store) == []
    store.close()


def test_a_grant_is_for_one_purpose_and_survives_a_restart(tmp_path):
    store = make_store(tmp_path, consent=False)
    granted = store.change_consent(ANALYTICS, "granted")
    assert (granted.status, granted.policy_version) == ("granted", notices.current_version(ANALYTICS))
    assert hour(granted) == "2026-12-01T12"
    store.close()
    store = reopened(tmp_path, at=T0 + timedelta(days=3))
    assert store.consent.state(ANALYTICS) == granted
    assert store.consent.grant(ANALYTICS) == granted.revision
    assert store.consent.grant(STORAGE) is None
    assert store.consent.grant(EXPORT) is None
    store.close()


def test_repeating_a_change_writes_nothing_and_keeps_its_time(tmp_path):
    store = make_store(tmp_path, consent=False)
    first = store.change_consent(ANALYTICS, "granted")
    advance(store, hours=1)
    assert store.change_consent(ANALYTICS, "granted") == first
    withdrawn = store.change_consent(ANALYTICS, "withdrawn")
    advance(store, hours=1)
    assert store.change_consent(ANALYTICS, "withdrawn") == withdrawn
    assert hour(withdrawn) == "2026-12-01T13"
    assert audit(store) == [("analytics", "granted"), ("analytics", "withdrawn")]
    store.close()


def test_a_refusal_before_any_grant_is_recorded_as_withdrawn(tmp_path):
    store = make_store(tmp_path, consent=False)
    assert store.change_consent(EXPORT, "withdrawn").status == "withdrawn"
    store.close()
    store = reopened(tmp_path)
    assert store.consent.state(EXPORT).status == "withdrawn"
    store.close()


def test_a_new_grant_after_a_withdrawal_is_another_grant(tmp_path):
    """Work begun under the first grant must not continue under the second: the revision tells them apart, also after
    a restart."""
    store = make_store(tmp_path, consent=False)
    first = store.change_consent(ANALYTICS, "granted").revision
    store.change_consent(ANALYTICS, "withdrawn")
    store.close()
    store = reopened(tmp_path)
    assert store.consent.grant(ANALYTICS) is None
    second = store.change_consent(ANALYTICS, "granted").revision
    assert second > first
    assert store.consent.grant(ANALYTICS) == second
    assert not store.consent.permits(ANALYTICS, first)
    assert store.consent.permits(ANALYTICS, second)
    assert not store.consent.permits(ANALYTICS, None)
    store.close()


# --------------------------------------------------------------------------------------------- policy versions
def test_a_changed_notice_ends_the_grants_made_under_the_old_one(tmp_path, monkeypatch):
    store = make_store(tmp_path, consent=False)
    store.change_consent(ANALYTICS, "granted")
    store.change_consent(EXPORT, "withdrawn")
    storage = store.change_consent(STORAGE, "granted")
    store.close()
    changed = notices.Notice(ANALYTICS, "analytics-99", "another text")
    monkeypatch.setitem(notices.NOTICES, ANALYTICS, changed)
    monkeypatch.setitem(notices.NOTICES, EXPORT, notices.Notice(EXPORT, "export-99", "another text"))
    store = reopened(tmp_path, at=T0 + timedelta(days=1))
    state = store.consent.state(ANALYTICS)
    assert (state.status, hour(state)) == ("not_asked", "2026-12-02T12")
    assert store.consent.grant(ANALYTICS) is None
    assert store.consent.state(EXPORT).status == "withdrawn"  # a refusal does not depend on the notice
    assert store.consent.state(STORAGE) == storage  # another purpose is untouched
    assert audit(store, "analytics") == [("analytics", "granted"), ("analytics", "ended_by_new_notice")]
    store.close()
    store = reopened(tmp_path, at=T0 + timedelta(days=2))  # applied once
    assert store.consent.state(ANALYTICS) == state
    store.close()


@pytest.mark.parametrize("version", ["analytics-0", "analytics-2", "analytics-10", "export-1"])
def test_the_register_does_not_accept_a_grant_of_another_version(version):
    register = ConsentRegister()
    register.load([ConsentState(ANALYTICS, "granted", version, "2026-12-01T12:00:00.000000Z", 3)])
    assert register.grant(ANALYTICS) is None


# ------------------------------------------------------------------------------------------- the register
def test_a_register_that_was_never_loaded_permits_nothing():
    register = ConsentRegister()
    for ask in (register.state, register.grant):
        with pytest.raises(ConsentUnavailableError):
            ask(ANALYTICS)
    assert not register.permits(ANALYTICS, 1)


def test_the_consent_of_another_subject_is_not_the_users(tmp_path):
    store = make_store(tmp_path, consent=False)
    row = "INSERT INTO consent_records VALUES ('someone_else', 'analytics', 'granted', 'analytics-1', :at, 1)"
    with store._tx() as conn:
        conn.execute(text(row), {"at": T0.isoformat()})
    store.close()
    store = reopened(tmp_path)
    assert store.consent.state(ANALYTICS).status == "not_asked"
    assert store.consent.grant(ANALYTICS) is None
    store.close()


def test_a_withdrawal_in_progress_refuses_before_it_is_durable(tmp_path):
    store = make_store(tmp_path, consent=False)
    revision = store.change_consent(ANALYTICS, "granted").revision
    store.consent.withdrawing(ANALYTICS)
    assert store.consent.grant(ANALYTICS) is None
    assert not store.consent.permits(ANALYTICS, revision)
    with pytest.raises(ConsentUnavailableError):  # not reported as withdrawn before it is
        store.consent.state(ANALYTICS)
    store.change_consent(ANALYTICS, "withdrawn")
    assert store.consent.state(ANALYTICS).status == "withdrawn"
    store.close()


def test_an_unsettled_purpose_is_unavailable_until_it_is_published_again(tmp_path):
    store = make_store(tmp_path, consent=False)
    store.change_consent(ANALYTICS, "granted")
    store.consent.unsettle(ANALYTICS)
    with pytest.raises(ConsentUnavailableError):
        store.consent.grant(ANALYTICS)
    assert store.consent.unsettled() == [ANALYTICS]
    assert store.consent.grant(STORAGE) is None  # the others stay available
    store.change_consent(ANALYTICS, "withdrawn")
    assert store.consent.unsettled() == []
    store.close()


def test_a_closed_store_permits_nothing(tmp_path):
    store = make_store(tmp_path, consent=False)
    store.change_consent(ANALYTICS, "granted")
    store.close()
    with pytest.raises(ConsentUnavailableError):
        store.consent.grant(ANALYTICS)


# -------------------------------------------------------------------------------------------- failed writes
def failing(store: TelemetryStore, monkeypatch, *, after_commit: bool) -> None:
    """The next transaction fails: before its commit (rolled back), or after it (its result is lost)."""
    real = store._tx

    @contextmanager
    def tx():
        monkeypatch.setattr(store, "_tx", real)
        with real() as conn:
            yield conn
            if not after_commit:
                raise RuntimeError("disk full")
        raise RuntimeError("result lost")

    monkeypatch.setattr(store, "_tx", tx)


@pytest.mark.parametrize("status", ["granted", "withdrawn"])
def test_a_change_that_was_not_committed_is_not_reported(tmp_path, monkeypatch, status):
    store = make_store(tmp_path, consent=False)
    before = store.change_consent(ANALYTICS, "withdrawn" if status == "granted" else "granted")
    failing(store, monkeypatch, after_commit=False)
    with pytest.raises(RuntimeError, match="disk full"):
        store.change_consent(ANALYTICS, status)
    assert store.stored_consent(ANALYTICS) == before
    store.close()


@pytest.mark.parametrize("status", ["granted", "withdrawn"])
def test_a_change_whose_commit_lost_its_result_is_found(tmp_path, monkeypatch, status):
    store = make_store(tmp_path, consent=False)
    store.change_consent(ANALYTICS, "withdrawn" if status == "granted" else "granted")
    failing(store, monkeypatch, after_commit=True)
    state = store.change_consent(ANALYTICS, status)
    assert state.status == status
    assert store.consent.state(ANALYTICS) == state
    store.close()


# ------------------------------------------------------------------------------------------------- audit
def test_the_audit_is_bounded_and_keeps_the_newest_changes(tmp_path):
    store = make_store(tmp_path, consent=False)
    store.change_consent(EXPORT, "granted")
    for i in range(AUDIT_LIMIT + 6):
        store.change_consent(ANALYTICS, "withdrawn" if i % 2 else "granted")
    assert len(audit(store, "analytics")) == AUDIT_LIMIT
    assert audit(store, "analytics")[-1] == ("analytics", "withdrawn")
    assert audit(store, "export") == [("export", "granted")]  # one topic never displaces another
    store.close()


# ------------------------------------------------------------------------------------------- recording consent
def test_withdrawing_storage_consent_ends_the_open_recording_in_the_same_transaction(tmp_path):
    store = make_store(tmp_path)
    s = Session(device(store))
    store.write_batch(batch(s.start(), s.windows(3)))
    store.change_consent(STORAGE, "withdrawn")
    reader = store.reader()
    [row] = reader.sessions(device_id=s.ref.device_id, origins=frozenset({s.origin}))
    assert row["state"] == "idle"
    [connection] = reader.connections(s.ref.device_id)
    assert connection["close_cause"] == "storage_consent_withdrawn"
    assert connection["closed_at"] is not None
    assert reader.record_counts(origins=frozenset({s.origin}))["inference"] == 3  # nothing is deleted
    store.close()


def test_a_device_is_taken_up_with_the_grant_in_force(tmp_path):
    store = make_store(tmp_path, consent=False)
    kind = TransportKind.SIMULATED
    assert store.ensure_device(kind, "peer").ref.storage_grant is None
    revision = store.change_consent(STORAGE, "granted").revision
    assert store.ensure_device(kind, "peer").ref.storage_grant == revision
    store.change_consent(STORAGE, "withdrawn")
    assert store.ensure_device(kind, "peer").ref.storage_grant is None
    store.close()


# -------------------------------------------------------------------------------------------------- restore
def test_a_restored_backup_does_not_bring_a_grant_back(tmp_path):
    store = make_store(tmp_path, consent=False)
    store.change_consent(ANALYTICS, "granted")
    store.change_consent(STORAGE, "granted")
    store.change_consent(EXPORT, "withdrawn")
    store.replace_retention(30, 7)
    name = store.backup().name
    store.change_consent(ANALYTICS, "withdrawn")
    store.close()
    result = restore_backup(StorageConfig(tmp_path), FakeProtector(), name)
    assert result["consents_to_renew"] == 2
    store = reopened(tmp_path, at=T0 + timedelta(days=1))
    assert [store.consent.state(p).status for p in (STORAGE, ANALYTICS, EXPORT)] == [
        "not_asked",
        "not_asked",
        "withdrawn",
    ]
    assert audit(store, "analytics")[-1] == ("analytics", "ended_by_restore")
    with store.reader().snapshot() as conn:
        settings = store.retention_settings(conn)
    assert (settings.records_days, settings.logs_days) == (None, 7)  # a limit from an old copy deletes nothing
    assert audit(store, "retention")[-1] == ("retention", "cleared_by_restore")
    renewed = store.change_consent(ANALYTICS, "granted")
    store.close()
    store = reopened(tmp_path, at=T0 + timedelta(days=2))  # applied once: the new grant stands
    assert store.consent.state(ANALYTICS) == renewed
    store.close()


def test_a_restored_backup_of_an_older_schema_has_no_consent(tmp_path):
    store = make_store(tmp_path, consent=False)
    with store._tx() as conn:
        undo_session_analytics(conn)
    name = store.backup().name
    store.close()
    assert restore_backup(StorageConfig(tmp_path), FakeProtector(), name)["consents_to_renew"] == 0
    store = reopened(tmp_path)
    assert all(store.consent.state(p).status == "not_asked" for p in ConsentPurpose)
    store.close()


# ------------------------------------------------------------------------------------------------- migration
def test_the_migration_keeps_every_row_and_consents_to_nothing(tmp_path):
    store = make_store(tmp_path)
    s = Session(device(store))
    store.write_batch(batch(s.start(), s.windows(5)))
    store.close()
    store = reopened(tmp_path)
    unchanged = ("devices", "connections", "records", "gaps", "change_log", "user_annotations", "auth_clients")
    with store._tx() as conn:
        undo_consent_privacy(conn)
        before = {t: conn.exec_driver_sql(f"SELECT * FROM {t}").all() for t in unchanged}  # noqa: S608
        sessions = conn.exec_driver_sql("SELECT * FROM recording_sessions").all()
    store.close()
    store = TelemetryStore(StorageConfig(tmp_path), FakeProtector(), clock=Clock(T0))
    report = store.open()
    assert report.migrated_from == "0005_session_analytics"
    assert report.backup_before_migration is not None
    with store.reader().snapshot() as conn:
        assert {t: conn.exec_driver_sql(f"SELECT * FROM {t}").all() for t in unchanged} == before  # noqa: S608
        rows = conn.exec_driver_sql("SELECT * FROM recording_sessions").all()
        assert [tuple(r)[: len(sessions[0])] for r in rows] == [tuple(r) for r in sessions]
        records = conn.exec_driver_sql("SELECT count(*) FROM records").scalar_one()
        assert conn.exec_driver_sql("SELECT stored_records, expiring_at FROM recording_sessions").all() == [
            (records, None)
        ]
        settings = store.retention_settings(conn)
    assert (settings.records_days, settings.logs_days, settings.changed_at) == (None, DEFAULT_LOGS_DAYS, None)
    assert all(store.consent.state(p).status == "not_asked" for p in ConsentPurpose)
    store.close()
