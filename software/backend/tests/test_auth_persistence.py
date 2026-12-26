"""Credential state in the encrypted gateway store (storage enabled): restart, migration from the previous schema,
interrupted migration, unavailable and degraded storage, corrupted credential rows, restoration of an older
database (never reactivates a credential), missing or corrupted anchor, key rotation and abrupt termination."""

from __future__ import annotations

import argparse
import json
import shutil

import pytest
from alembic import command
from alembic.operations import Operations
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from _auth import BROWSER, auth_client, auth_settings, bearer, enrol, refresh, refresh_cookie
from _store import FakeProtector, Session, batch, device, make_store, undo_session_history
from auralis_backend import __main__ as cli
from auralis_backend import cli_auth, cli_storage
from auralis_backend.auth import repository as R
from auralis_backend.persistence import migrate
from auralis_backend.persistence.engine import writer_engine
from auralis_backend.persistence.schema import SCHEMA_REVISION
from auralis_backend.persistence.store import DB_NAME, StorageError, TelemetryStore
from auralis_backend.security.keys import SecretKey
from auralis_backend.services.telemetry import storage_config

PROTECTOR = FakeProtector()


def client(tmp_path, protector: FakeProtector = PROTECTOR):
    return auth_client(auth_settings(tmp_path), key_protector=protector)


def auth_component(c) -> dict:
    return {x["name"]: x for x in c.get("/health/ready").json()["components"]}["authentication"]


def refresh_with(c, cookie: str):
    c.cookies.clear()
    return c.post("/api/v1/auth/session/refresh", headers={**BROWSER, "Cookie": f"auralis_refresh={cookie}"})


def offline_store(tmp_path) -> TelemetryStore:
    store = TelemetryStore(storage_config(auth_settings(tmp_path)), PROTECTOR)
    store.open()
    return store


def storage_cli(tmp_path, capsys, cmd: str, **args) -> tuple[int, dict]:
    code = cli_storage.run_storage_command(
        cmd, auth_settings(tmp_path), argparse.Namespace(**args), protector=PROTECTOR
    )
    out, _ = capsys.readouterr()
    return code, (json.loads(out) if out.strip() else {})


def auth_cli(tmp_path, capsys, cmd: str, **args) -> tuple[int, str, str]:
    code = cli_auth.run_auth_command(cmd, auth_settings(tmp_path), argparse.Namespace(**args), protector=PROTECTOR)
    out, err = capsys.readouterr()
    return code, out, err


# ------------------------------------------------------------------------------------------- restart
def test_sessions_survive_a_restart_but_access_credentials_do_not(tmp_path):
    with client(tmp_path) as c:
        assert auth_component(c)["state"] == "persistent"
        session = enrol(c)
        cookie = refresh_cookie(c)
        assert (tmp_path / "store" / R.ANCHOR_NAME).exists()
    with client(tmp_path) as c:
        assert c.get("/api/v1/identity", headers=bearer(session)).status_code == 401
        r = refresh_with(c, cookie)
        assert r.status_code == 200
        assert r.json()["client_id"] == session["client_id"]
        assert c.get("/api/v1/identity", headers=bearer(r.json())).status_code == 200


def test_a_revocation_survives_a_restart(tmp_path):
    with client(tmp_path) as c:
        enrol(c)
        cookie = refresh_cookie(c)
        assert c.post("/api/v1/auth/session/logout", headers=BROWSER).status_code == 204
    with client(tmp_path) as c:
        assert refresh_with(c, cookie).status_code == 401


def test_only_digests_reach_the_database(tmp_path):
    with client(tmp_path) as c:
        session = enrol(c)
        cookie = refresh_cookie(c)
    store = offline_store(tmp_path)
    try:
        with store.transaction() as conn:
            rows = [tuple(r) for r in conn.execute(text("SELECT * FROM auth_refresh_tokens")).all()]
            rows += [tuple(r) for r in conn.execute(text("SELECT * FROM auth_clients")).all()]
    finally:
        store.close()
    dump = repr(rows)
    assert cookie is not None
    assert cookie not in dump
    assert session["access_token"] not in dump
    assert "aur_" not in dump
    raw = (tmp_path / "store" / DB_NAME).read_bytes()
    assert cookie.encode() not in raw
    assert b"auralis_refresh" not in raw


# ------------------------------------------------------------------------------------------- migration
SCHEMA_SQL = text("SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name")


def downgrade_to_previous_schema(directory) -> list[tuple]:
    """Turn a current database into exactly what the release before authentication wrote (0001): undo the session
    history revision, the device management revision (three added columns, one table) and then the authentication
    revision (tables only). Returns the resulting schema, read before anything reopens (and so re-migrates) the
    database."""
    store = TelemetryStore(storage_config(auth_settings(directory)), PROTECTOR)
    store.open()
    with store.transaction() as conn:
        undo_session_history(conn)
        conn.execute(text("DROP INDEX ix_idempotency_records_expires_at"))
        conn.execute(text("DROP TABLE idempotency_records"))
        conn.execute(text("ALTER TABLE devices DROP COLUMN reauthorisation_required_at"))
        conn.execute(text("ALTER TABLE devices DROP COLUMN revoked_at"))
        conn.execute(text("ALTER TABLE devices DROP COLUMN display_name"))
        conn.execute(text("DROP INDEX ix_auth_refresh_tokens_one_current"))
        conn.execute(text("DROP TABLE auth_refresh_tokens"))
        conn.execute(text("DROP TABLE auth_clients"))
        conn.execute(text("DELETE FROM storage_metadata WHERE name = 'credential_revision'"))
        conn.execute(text("UPDATE alembic_version SET version_num = '0001_initial'"))
    with store.transaction() as conn:
        schema = [tuple(r) for r in conn.execute(SCHEMA_SQL).all()]
    store.close()
    return schema


def populate(tmp_path) -> None:
    store = make_store(tmp_path / "store", PROTECTOR)
    s = Session(device(store))
    store.write_batch(batch(s.start(), s.windows(3), s.stop()))
    store.close()


def test_a_database_of_the_previous_schema_is_migrated_with_its_telemetry_intact(tmp_path, capsys):
    populate(tmp_path)
    before = storage_cli(tmp_path, capsys, "storage-status")[1]  # opening migrates, so read before the downgrade
    schema = downgrade_to_previous_schema(tmp_path)
    assert not any(name.startswith("auth_") for _, name, _ in schema)
    with client(tmp_path) as c:
        assert auth_component(c)["status"] == "ready"
        enrol(c)
        store = c.app.state.runtime.telemetry.store
        assert store.schema_revision() == SCHEMA_REVISION
    after = storage_cli(tmp_path, capsys, "storage-status")[1]
    assert after["records_by_origin"] == before["records_by_origin"]
    assert after["counters"] == before["counters"]
    assert any(b["reason"] == "before_migration" and b["schema_revision"] == "0001_initial" for b in after["backups"])
    assert any(f"0001_initial -> {SCHEMA_REVISION}" in e["detail"] for e in after["recent_storage_events"])


def test_the_previous_schema_is_exactly_the_first_revision(tmp_path):
    """The downgrade helper reproduces the previous release's schema exactly (compared with a database migrated to
    0001 only), so the migration test starts from a faithful copy; 0002 only adds its own objects, and 0003 adds
    its own table and index and three nullable columns of ``devices``, and 0004 its own tables, triggers, indexes and
    columns of ``recording_sessions`` and ``deletion_audit``, and 0005 and 0006 their own tables, trigger, indexes and
    two more columns of ``recording_sessions``."""

    populate(tmp_path)
    downgraded = downgrade_to_previous_schema(tmp_path)
    key = SecretKey(b"\x42" * 32, "key_" + "4" * 24, "database")
    engine = writer_engine(tmp_path / "fresh.db", key)
    cfg = migrate._config()
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0001_initial")
    with engine.connect() as conn:
        fresh = [tuple(r) for r in conn.execute(SCHEMA_SQL).all()]
    migrate.upgrade_to_head(engine)
    with engine.connect() as conn:
        head = [tuple(r) for r in conn.execute(SCHEMA_SQL).all()]
    engine.dispose()
    assert downgraded == fresh
    added = {
        "auth_clients",
        "auth_refresh_tokens",
        "ix_auth_refresh_tokens_one_current",
        "idempotency_records",
        "ix_idempotency_records_expires_at",
        "user_annotations",
        "ix_user_annotations_recording_session_pk",
        "annotation_usage",
        "tr_user_annotations_insert",
        "tr_user_annotations_delete",
        "tr_idempotency_records_insert",
        "tr_idempotency_records_delete",
        "ix_connections_recording_session_pk",
        "ix_gaps_recording_session_pk",
        "ix_records_inference_state",
        "ix_records_status_time",
        "ix_records_window_outcome",
        "ix_records_withheld_reasons",
        "window_hours",
        "tr_records_window_hours",
        "consent_records",
        "privacy_events",
        "ix_privacy_events_topic_id",
        "retention_settings",
        "ix_records_conflict_of",
    }
    extended = {"devices", "recording_sessions", "deletion_audit"}
    assert set(head) - set(fresh) == {r for r in head if r[1] in added | extended}
    assert {r for r in fresh if r[1] not in extended} <= set(head)
    (devices_head,) = [r[2] for r in head if r[1] == "devices"]
    (devices_fresh,) = [r[2] for r in fresh if r[1] == "devices"]
    # SQLite records ADD COLUMN by appending the column definitions to the stored CREATE statement
    added_columns = (
        ", display_name VARCHAR(64)",
        ", revoked_at VARCHAR(40)",
        ", reauthorisation_required_at VARCHAR(40)",
    )
    for column in added_columns:
        devices_head = devices_head.replace(column, "")
    assert devices_head == devices_fresh


def test_an_interrupted_migration_leaves_the_previous_schema_and_can_be_repeated(tmp_path, monkeypatch, capsys):
    populate(tmp_path)
    downgrade_to_previous_schema(tmp_path)
    real = Operations.execute

    def fail_on_auth_tokens(self, sqltext, *a, **k):
        if "CREATE TABLE auth_refresh_tokens" in str(sqltext):
            raise OperationalError("CREATE TABLE", {}, Exception("disk I/O error"))
        return real(self, sqltext, *a, **k)

    monkeypatch.setattr(Operations, "execute", fail_on_auth_tokens)
    store = TelemetryStore(storage_config(auth_settings(tmp_path)), PROTECTOR)
    with pytest.raises(StorageError):
        store.open()
    monkeypatch.setattr(Operations, "execute", real)
    status = storage_cli(tmp_path, capsys, "storage-status")[1]  # opening again completes the migration
    assert status["schema_revision"] == SCHEMA_REVISION
    assert status["records_by_origin"]["simulated"] == {"session_start": 1, "inference": 3}


# ------------------------------------------------------------------------------- restoration and rollback
def test_restoring_an_older_database_never_reactivates_a_credential(tmp_path, capsys, caplog):
    with client(tmp_path) as c:
        enrol(c)
        old_cookie = refresh_cookie(c)
    code, backup = storage_cli(tmp_path, capsys, "storage-backup")
    assert code == 0
    with client(tmp_path) as c:
        r = refresh_with(c, old_cookie)
        assert r.status_code == 200
        current_cookie = refresh_cookie(c)
    code, restored = storage_cli(tmp_path, capsys, "storage-restore", backup=backup["backup"])
    assert (code, restored["credential_clients_revoked"]) == (0, 1)  # the restore ends the restored clients itself
    with client(tmp_path) as c:
        assert auth_component(c)["status"] == "ready"
        # neither the credential the backup knew as current nor the newer one works
        assert refresh_with(c, old_cookie).status_code == 401
        assert refresh_with(c, current_cookie).status_code == 401
        enrol(c)  # a new enrolment works


def test_an_older_database_copied_into_place_is_detected_by_the_anchor(tmp_path, caplog):
    """An unexpected replacement (a file copied in, not ``storage-restore``): the anchor detects it."""
    with client(tmp_path) as c:
        enrol(c)
        old_cookie = refresh_cookie(c)
    copy = tmp_path / "older"
    shutil.copytree(tmp_path / "store", copy, ignore=shutil.ignore_patterns("gateway.lock", R.ANCHOR_NAME))
    with client(tmp_path) as c:
        assert refresh_with(c, old_cookie).status_code == 200
        current_cookie = refresh_cookie(c)
    for name in ("gateway.db", "gateway.db-wal", "gateway.db-shm"):
        (tmp_path / "store" / name).unlink(missing_ok=True)
        if (copy / name).exists():
            shutil.copy2(copy / name, tmp_path / "store" / name)
    with client(tmp_path) as c:
        assert auth_component(c)["status"] == "ready"
        assert c.app.state.runtime.auth.counters.get("state_rollbacks") == 1
        assert refresh_with(c, old_cookie).status_code == 401
        assert refresh_with(c, current_cookie).status_code == 401
    assert "auth.state_rollback_detected" in caplog.text


def test_a_missing_anchor_with_active_clients_revokes_them(tmp_path):
    with client(tmp_path) as c:
        enrol(c)
        cookie = refresh_cookie(c)
    (tmp_path / "store" / R.ANCHOR_NAME).unlink()
    with client(tmp_path) as c:
        assert refresh_with(c, cookie).status_code == 401
        assert (tmp_path / "store" / R.ANCHOR_NAME).exists()  # re-established


def test_a_corrupted_anchor_revokes_every_client(tmp_path):
    with client(tmp_path) as c:
        enrol(c)
        cookie = refresh_cookie(c)
    (tmp_path / "store" / R.ANCHOR_NAME).write_text('{"revision": "forged"}', encoding="utf-8")
    with client(tmp_path) as c:
        assert refresh_with(c, cookie).status_code == 401
    assert R.CredentialAnchor(tmp_path / "store" / R.ANCHOR_NAME).read() is not None


def test_a_crash_between_commit_and_anchor_write_keeps_the_session(tmp_path, monkeypatch):
    with client(tmp_path) as c:
        enrol(c)
        monkeypatch.setattr(R.CredentialAnchor, "write", lambda self, value: (_ for _ in ()).throw(OSError("crash")))
        r = refresh(c)
        assert r.status_code == 200  # committed; the anchor is behind
        assert c.app.state.runtime.auth.counters.get("anchor_write_failures") == 1
        cookie = refresh_cookie(c)
    monkeypatch.undo()
    with client(tmp_path) as c:  # the database is ahead of the anchor: accepted
        assert refresh_with(c, cookie).status_code == 200


def test_abrupt_termination_keeps_every_committed_change(tmp_path):
    """The files as a crash would leave them (copied while the gateway runs, journal included) start cleanly."""
    crash = tmp_path / "crash"
    with client(tmp_path) as c:
        enrol(c)
        refresh(c)
        cookie = refresh_cookie(c)
        shutil.copytree(tmp_path / "store", crash / "store", ignore=shutil.ignore_patterns("gateway.lock"))
    with client(crash) as c:
        assert auth_component(c)["status"] == "ready"
        assert refresh_with(c, cookie).status_code == 200


def test_key_rotation_keeps_the_credential_state(tmp_path, capsys):
    with client(tmp_path) as c:
        enrol(c)
        cookie = refresh_cookie(c)
    assert storage_cli(tmp_path, capsys, "storage-rotate-key", purpose="database")[0] == 0
    with client(tmp_path) as c:
        assert refresh_with(c, cookie).status_code == 200


# ----------------------------------------------------------------------------------- unavailable storage
def test_an_unopenable_store_makes_authentication_unavailable_without_fallback(tmp_path):
    with client(tmp_path) as c:
        enrol(c)
    with client(tmp_path, FakeProtector(b"another secret")) as c:
        comp = auth_component(c)
        assert (comp["status"], comp["state"]) == ("not_ready", "storage_unavailable")
        assert comp["required"] is True
        r = c.post("/api/v1/auth/enrolment-codes", json={"label": "Browser"}, headers=BROWSER)
        assert r.status_code == 503
        assert c.get("/api/v1/identity", headers=bearer("aur_at_" + "A" * 43)).status_code == 503
        assert c.app.state.runtime.auth.mode is None  # no volatile fallback
        assert c.get("/health/live").status_code == 200


def test_a_degraded_store_is_reported_truthfully_while_authentication_works(tmp_path):
    with client(tmp_path) as c:
        enrol(c)
        c.app.state.runtime.telemetry.store.mark_degraded("write_failed")
        ready = c.get("/health/ready")
        assert ready.status_code == 503
        comps = {x["name"]: x for x in ready.json()["components"]}
        assert comps["persistence"]["state"] == "degraded"
        assert comps["authentication"]["status"] == "ready"
        assert refresh(c).status_code == 200


def test_a_failing_store_write_is_unavailable_and_reported_until_it_recovers(tmp_path, monkeypatch):
    with client(tmp_path) as c:
        session = enrol(c)
        backend = c.app.state.runtime.auth._backend
        real = backend._transaction

        def broken():
            raise StorageError("storage_not_open", "the store is not open")

        monkeypatch.setattr(backend, "_transaction", broken)
        r = refresh(c)
        assert r.status_code == 503
        assert auth_component(c)["state"] == "persistence_failed"
        assert c.get("/api/v1/identity", headers=bearer(session)).status_code == 200
        monkeypatch.setattr(backend, "_transaction", real)
        assert refresh(c).status_code == 200
        assert auth_component(c)["state"] == "persistent"


# ------------------------------------------------------------------------------- corrupted credential state
def corrupt_a_client_row(tmp_path) -> None:
    store = offline_store(tmp_path)
    with store.transaction() as conn:
        conn.execute(text("PRAGMA ignore_check_constraints = ON"))
        conn.execute(text("UPDATE auth_clients SET scopes = 'read,root'"))
    store.close()


def test_a_corrupted_credential_row_disables_authentication_until_reset(tmp_path, capsys):
    with client(tmp_path) as c:
        enrol(c)
        cookie = refresh_cookie(c)
    corrupt_a_client_row(tmp_path)
    with client(tmp_path) as c:
        comp = auth_component(c)
        assert (comp["status"], comp["state"]) == ("not_ready", "credential_state_invalid")
        assert refresh_with(c, cookie).status_code == 503
    code, out, _ = auth_cli(tmp_path, capsys, "auth-status")
    assert code == 1
    assert json.loads(out)["state"] == "credential_state_invalid"
    code, _, err = auth_cli(tmp_path, capsys, "auth-reset")
    assert code == 1
    assert err.startswith("confirmation_required")
    code, out, _ = auth_cli(tmp_path, capsys, "auth-reset", confirm=True)
    assert code == 0
    assert json.loads(out)["deleted_clients"] == 1
    with client(tmp_path) as c:
        assert auth_component(c)["status"] == "ready"
        assert refresh_with(c, cookie).status_code == 401
        enrol(c)


# ------------------------------------------------------------------------------------------------ CLI
def test_auth_status_reports_clients_without_credentials(tmp_path, capsys):
    with client(tmp_path) as c:
        session = enrol(c, label="Lab laptop", scopes=["read"])
        cookie = refresh_cookie(c)
    code, out, _ = auth_cli(tmp_path, capsys, "auth-status")
    assert code == 0
    doc = json.loads(out)
    assert doc["state"] == "valid"
    assert doc["at_next_start"] == "consistent"
    assert doc["anchor_revision"] == doc["credential_revision"] == 1
    [entry] = doc["clients"]
    assert (entry["client_id"], entry["label"], entry["scopes"], entry["state"]) == (
        session["client_id"],
        "Lab laptop",
        ["read"],
        "active",
    )
    assert "aur_" not in out
    assert cookie not in out
    (tmp_path / "store" / R.ANCHOR_NAME).unlink()
    assert "state_unverified" in json.loads(auth_cli(tmp_path, capsys, "auth-status")[1])["at_next_start"]
    R.CredentialAnchor(tmp_path / "store" / R.ANCHOR_NAME).write(50)
    assert "state_rollback" in json.loads(auth_cli(tmp_path, capsys, "auth-status")[1])["at_next_start"]


def test_auth_commands_without_storage_or_store(tmp_path, capsys):
    off = auth_settings()
    code = cli_auth.run_auth_command("auth-status", off, argparse.Namespace(), protector=PROTECTOR)
    out, _ = capsys.readouterr()
    assert code == 0
    assert json.loads(out)["state"] == "volatile"
    code = cli_auth.run_auth_command("auth-reset", off, argparse.Namespace(confirm=True), protector=PROTECTOR)
    assert code == 1
    assert capsys.readouterr().err.startswith("storage_disabled")
    code, out, _ = auth_cli(tmp_path, capsys, "auth-status")
    assert code == 0
    assert json.loads(out)["state"] == "absent"
    code, _, err = auth_cli(tmp_path, capsys, "auth-reset", confirm=True)
    assert code == 1
    assert err.startswith("storage_absent")


def test_auth_commands_refuse_a_store_in_use_and_a_wrong_key(tmp_path, capsys):
    with client(tmp_path) as c:
        enrol(c)
        code, _, err = auth_cli(tmp_path, capsys, "auth-status")
        assert code == 1
        assert "storage_locked: " in err
    code = cli_auth.run_auth_command(
        "auth-status", auth_settings(tmp_path), argparse.Namespace(), protector=FakeProtector(b"wrong")
    )
    assert code == 1


def test_auth_reset_reports_an_anchor_it_cannot_write(tmp_path, capsys, monkeypatch):
    with client(tmp_path) as c:
        enrol(c)
    monkeypatch.setattr(R.CredentialAnchor, "write", lambda self, value: (_ for _ in ()).throw(OSError("read-only")))
    code, out, _ = auth_cli(tmp_path, capsys, "auth-reset", confirm=True)
    assert code == 0
    assert json.loads(out)["anchor"] == "not_written"


def test_main_routes_auth_commands(monkeypatch, tmp_path):

    seen: list[str] = []
    monkeypatch.setattr(cli_auth, "run_auth_command", lambda cmd, settings, args: seen.append(cmd) or 0)
    monkeypatch.setattr(cli_storage, "run_storage_command", lambda cmd, settings, args: seen.append(cmd) or 0)
    assert cli.main(["auth-status"]) == 0
    assert cli.main(["auth-reset", "--confirm"]) == 0
    assert cli.main(["storage-status"]) == 0
    assert seen == ["auth-status", "auth-reset", "storage-status"]


def test_an_anchor_that_cannot_be_written_at_start_is_reported_and_authentication_still_works(tmp_path, monkeypatch):
    with client(tmp_path) as c:
        enrol(c)
    (tmp_path / "store" / R.ANCHOR_NAME).unlink()  # the start must write it again
    monkeypatch.setattr(R.CredentialAnchor, "write", lambda self, value: (_ for _ in ()).throw(OSError("read-only")))
    with client(tmp_path) as c:
        assert c.app.state.runtime.auth.counters.get("anchor_write_failures") == 1
        assert auth_component(c)["status"] == "ready"
        assert enrol(c)["access_token"].startswith("aur_at_")


def test_auth_status_reports_an_unreadable_anchor(tmp_path, capsys):
    with client(tmp_path) as c:
        enrol(c)
    (tmp_path / "store" / R.ANCHOR_NAME).write_text("not json", encoding="utf-8")
    code, out, _ = auth_cli(tmp_path, capsys, "auth-status")
    assert code == 0
    doc = json.loads(out)
    assert doc["anchor_revision"] is None
    assert "state_unverified" in doc["at_next_start"]


def test_a_first_start_whose_anchor_cannot_be_written_still_serves(tmp_path, monkeypatch):
    """No client yet: the start changes no revision, so it writes the anchor itself; a failure is counted once."""
    monkeypatch.setattr(R.CredentialAnchor, "write", lambda self, value: (_ for _ in ()).throw(OSError("read-only")))
    with client(tmp_path) as c:
        assert c.app.state.runtime.auth.counters.get("anchor_write_failures") == 1
        assert auth_component(c)["status"] == "ready"
    assert not (tmp_path / "store" / R.ANCHOR_NAME).exists()


def test_the_store_transaction_is_refused_unless_the_store_is_open(tmp_path):
    store = TelemetryStore(storage_config(auth_settings(tmp_path)), PROTECTOR)
    with pytest.raises(StorageError, match="the store is not open"), store.transaction():
        pass


# ------------------------------------------------------------------------- restoration and the anchor
def logout_with(c, cookie: str):
    c.cookies.clear()
    return c.post("/api/v1/auth/session/logout", headers={**BROWSER, "Cookie": f"auralis_refresh={cookie}"})


def fail_anchor_writes(monkeypatch) -> None:
    monkeypatch.setattr(R.CredentialAnchor, "write", lambda self, value: (_ for _ in ()).throw(OSError("read-only")))


def test_a_restore_after_a_failed_anchor_write_never_reactivates_a_credential(tmp_path, capsys, monkeypatch):
    """The backup and the anchor agree (the anchor write of the later logout failed): the restored copy is still not
    trusted, because the restore itself ends every restored client."""
    with client(tmp_path) as c:
        enrol(c)
        cookie = refresh_cookie(c)
    code, backup = storage_cli(tmp_path, capsys, "storage-backup")
    assert code == 0
    with client(tmp_path) as c:
        fail_anchor_writes(monkeypatch)
        assert logout_with(c, cookie).status_code == 204  # committed; the anchor stays behind
        monkeypatch.undo()
    code, restored = storage_cli(tmp_path, capsys, "storage-restore", backup=backup["backup"])
    assert code == 0
    assert restored["credential_clients_revoked"] == 1
    with client(tmp_path) as c:
        assert refresh_with(c, cookie).status_code == 401


def test_a_restore_ends_every_restored_client_and_keeps_the_telemetry(tmp_path, capsys):
    populate(tmp_path)
    with client(tmp_path) as c:
        enrol(c)
        enrol(c, label="Second browser")
        cookie = refresh_cookie(c)
    before = storage_cli(tmp_path, capsys, "storage-status")[1]
    code, backup = storage_cli(tmp_path, capsys, "storage-backup")
    assert code == 0
    code, restored = storage_cli(tmp_path, capsys, "storage-restore", backup=backup["backup"])
    assert code == 0
    assert restored["credential_clients_revoked"] == 2
    after = storage_cli(tmp_path, capsys, "storage-status")[1]
    assert after["records_by_origin"] == before["records_by_origin"]
    store = offline_store(tmp_path)
    try:
        with store.transaction() as conn:
            revision, clients = R.load_state(conn)  # the invalidated state passes validation
    finally:
        store.close()
    assert {c.revoke_reason for c in clients} == {"state_rollback"}
    assert revision >= 3
    with client(tmp_path) as c:
        assert auth_component(c)["status"] == "ready"
        assert refresh_with(c, cookie).status_code == 401
        enrol(c)


def test_restoring_a_backup_from_before_the_authentication_schema(tmp_path, capsys):
    populate(tmp_path)
    downgrade_to_previous_schema(tmp_path)
    code, _backup = storage_cli(tmp_path, capsys, "storage-backup")  # opening migrates: back up the old schema
    assert code == 0
    downgrade_to_previous_schema(tmp_path)
    store = offline_store(tmp_path)  # migrates again; a backup of the previous schema is written first
    pre_migration = [b for b in store.list_backups() if b.get("schema_revision") == "0001_initial"]
    store.close()
    assert pre_migration
    code, restored = storage_cli(tmp_path, capsys, "storage-restore", backup=pre_migration[-1]["name"])
    assert code == 0
    assert restored["credential_clients_revoked"] == 0
    with client(tmp_path) as c:
        assert auth_component(c)["status"] == "ready"
        enrol(c)


def test_an_interrupted_restore_repeated_still_ends_the_restored_clients(tmp_path, capsys, monkeypatch):
    from auralis_backend.persistence import store as store_module  # noqa: PLC0415 - patched for one call only

    with client(tmp_path) as c:
        enrol(c)
        cookie = refresh_cookie(c)
    code, backup = storage_cli(tmp_path, capsys, "storage-backup")
    assert code == 0
    real = store_module._set_aside
    monkeypatch.setattr(store_module, "_set_aside", lambda d, g: (_ for _ in ()).throw(OSError("interrupted")))
    config = storage_config(auth_settings(tmp_path))
    with pytest.raises(OSError, match="interrupted"):
        store_module.restore_backup(config, PROTECTOR, backup["backup"])
    assert store_module.pending_restore(config.directory) is not None
    monkeypatch.setattr(store_module, "_set_aside", real)
    result = store_module.restore_backup(config, PROTECTOR, backup["backup"])
    assert result["credential_clients_revoked"] == 1
    with client(tmp_path) as c:
        assert refresh_with(c, cookie).status_code == 401


def test_repeated_restoration_of_an_older_backup_never_reactivates(tmp_path, capsys):
    with client(tmp_path) as c:
        enrol(c)
        cookie = refresh_cookie(c)
    code, backup = storage_cli(tmp_path, capsys, "storage-backup")
    assert code == 0
    for _ in range(2):
        assert storage_cli(tmp_path, capsys, "storage-restore", backup=backup["backup"])[0] == 0
        with client(tmp_path) as c:
            assert refresh_with(c, cookie).status_code == 401
            enrol(c)


def test_an_anchor_behind_the_store_is_reported_and_repaired_by_the_cleanup(tmp_path, capsys, monkeypatch):
    with client(tmp_path) as c:
        enrol(c)
        fail_anchor_writes(monkeypatch)
        assert refresh(c).status_code == 200
        component = auth_component(c)
        assert (component["status"], component["state"]) == ("ready", "anchor_stale")
        assert "rollback detection" in component["detail"]
        monkeypatch.undo()
        c.portal.call(c.app.state.runtime.auth.cleanup)  # on the application's event loop
        assert auth_component(c)["state"] == "persistent"
        assert c.app.state.runtime.auth.counters.get("anchor_write_failures") == 1
    _code, out, _ = auth_cli(tmp_path, capsys, "auth-status")
    assert json.loads(out)["anchor_behind"] is False


def test_auth_status_reports_an_anchor_behind_the_store(tmp_path, capsys, monkeypatch):
    with client(tmp_path) as c:
        enrol(c)
        fail_anchor_writes(monkeypatch)
        assert refresh(c).status_code == 200
        monkeypatch.undo()
        # stopped before the cleanup repaired it
        monkeypatch.setattr(R.CredentialBackend, "retry_anchor", lambda self: False)
    _code, out, _ = auth_cli(tmp_path, capsys, "auth-status")
    doc = json.loads(out)
    assert doc["anchor_behind"] is True
    assert doc["anchor_revision"] < doc["credential_revision"]
