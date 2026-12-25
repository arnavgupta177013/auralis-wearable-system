"""Telemetry services in the application: readiness is truthful about storage, ingestion, synchronisation and the
transport; storage failures make the backend not ready (never unhealthy, never plaintext); shutdown closes the
store; the storage maintenance commands work offline and fail with stable codes."""

from __future__ import annotations

import argparse
import asyncio
import json
import os

import pytest
from fastapi.testclient import TestClient

from _store import FakeProtector, Session, batch, device, make_store
from auralis_backend import __main__ as cli
from auralis_backend import cli_storage
from auralis_backend.app import create_app
from auralis_backend.lifecycle import ComponentRegistry
from auralis_backend.persistence.schema import SCHEMA_REVISION
from auralis_backend.persistence.store import DB_NAME, KEY_RING_NAME, TelemetryStore
from auralis_backend.services.telemetry import TelemetryServices
from auralis_backend.settings import Settings

URL = "http://127.0.0.1"


def settings(tmp_path, **kw) -> Settings:
    return Settings(environment="test", storage_enabled=True, storage_dir=tmp_path / "store", **kw)


def components(body: dict) -> dict[str, dict]:
    return {c["name"]: c for c in body["components"]}


# --------------------------------------------------------------------------------------------- readiness
def test_storage_enabled_and_healthy_is_ready(tmp_path):
    app = create_app(settings(tmp_path), key_protector=FakeProtector())
    with TestClient(app, base_url=URL) as c:
        r = c.get("/health/ready")
        assert r.status_code == 200, r.text
        comp = components(r.json())
        assert comp["persistence"]["status"] == "ready"
        assert comp["persistence"]["required"] is True
        assert comp["persistence"]["state"] == "healthy"
        assert comp["telemetry_ingestion"]["status"] == "ready"
        assert comp["telemetry_ingestion"]["state"] == "running"
        assert comp["synchronisation"]["state"] == "internal_only"
        assert comp["synchronisation"]["required"] is False
        assert comp["ble_transport"]["status"] == "disabled"
        assert comp["ble_transport"]["state"] == "physical_collection_not_authorised"
        store = app.state.runtime.telemetry.store
        assert store is not None
        assert store.is_open
    # shutdown committed what was queued and closed the store cleanly
    assert store.state.value == "closed"
    assert (tmp_path / "store" / DB_NAME).exists()


def test_an_unopenable_store_is_not_ready_but_alive(tmp_path):
    root = tmp_path / "store"
    make_store(root).close()
    (root / KEY_RING_NAME).unlink()  # the key ring is gone: never recreate, never fall back to plaintext
    app = create_app(settings(tmp_path), key_protector=FakeProtector())
    with TestClient(app, base_url=URL) as c:
        assert c.get("/health/live").status_code == 200
        r = c.get("/health/ready")
        assert r.status_code == 503
        comp = components(r.json()["error"]["details"] if "error" in r.json() else r.json())
        assert comp["persistence"]["status"] == "not_ready"
        assert comp["persistence"]["state"] == "recovery_required"
        assert "key_ring_missing" in comp["persistence"]["detail"]
        assert comp["telemetry_ingestion"]["status"] == "not_ready"
    # the database was neither replaced nor touched
    assert (root / DB_NAME).exists()
    assert not (root / KEY_RING_NAME).exists()


def test_a_wrong_key_is_not_ready(tmp_path):
    make_store(tmp_path / "store").close()
    app = create_app(settings(tmp_path), key_protector=FakeProtector(b"another-secret"))
    with TestClient(app, base_url=URL) as c:
        comp = components(_ready_body(c))
        assert comp["persistence"]["state"] == "recovery_required"


def test_an_unavailable_key_protector_is_unavailable_not_recovery(tmp_path):
    make_store(tmp_path / "store").close()
    app = create_app(settings(tmp_path), key_protector=FakeProtector(available=False))
    with TestClient(app, base_url=URL) as c:
        comp = components(_ready_body(c))
        assert comp["persistence"]["state"] == "unavailable"


def test_an_unsafe_storage_directory_is_not_ready(tmp_path):
    target = tmp_path / "store"
    target.write_text("not a directory")
    app = create_app(settings(tmp_path), key_protector=FakeProtector())
    with TestClient(app, base_url=URL) as c:
        comp = components(_ready_body(c))
        assert comp["persistence"]["state"] == "unavailable"
        assert "storage_dir_not_directory" in comp["persistence"]["detail"]


def test_a_degraded_store_is_reported(tmp_path):
    app = create_app(settings(tmp_path), key_protector=FakeProtector())
    with TestClient(app, base_url=URL) as c:
        app.state.runtime.telemetry.store.mark_degraded("disk_space_low")
        comp = components(_ready_body(c))
        assert comp["persistence"]["state"] == "degraded"
        assert "disk_space_low" in comp["persistence"]["detail"]
        assert c.get("/health/live").status_code == 200
        app.state.runtime.telemetry.store.mark_healthy()
        assert c.get("/health/ready").status_code == 200


def _ready_body(c: TestClient) -> dict:
    r = c.get("/health/ready")
    assert r.status_code == 503
    body = r.json()
    return body["error"]["details"] if "error" in body else body


def test_report_before_the_store_opens_says_initializing(tmp_path):
    services = TelemetryServices.create(settings(tmp_path))
    reg = ComponentRegistry()
    services.report(reg)
    snap = {c.name: c for c in reg.states()}
    assert snap["persistence"].state == "unavailable"
    assert "initializing" in snap["persistence"].detail


def test_stop_reports_an_unclean_writer(tmp_path, monkeypatch):
    async def go():
        services = TelemetryServices.create(settings(tmp_path))
        await services.start(FakeProtector())
        assert services.ingestion is not None

        async def stuck(*, timeout_s: float) -> None:
            services.ingestion.stopped_cleanly = False  # type: ignore[union-attr]

        monkeypatch.setattr(services.ingestion, "stop", stuck)
        unfinished = await services.stop()
        assert unfinished == ["telemetry_ingestion"]
        assert services.store is not None
        assert services.store.state.value == "closed"

    asyncio.run(go())


def test_the_store_is_not_closed_under_a_writer_that_is_still_running(tmp_path, monkeypatch):
    """A write that could not finish within the shutdown deadline cannot be cancelled: closing the store would
    dispose its connection under it and release the single-instance lock while it may still commit."""

    async def go():
        services = TelemetryServices.create(settings(tmp_path))
        await services.start(FakeProtector())
        assert services.ingestion is not None
        assert services.store is not None
        monkeypatch.setattr(type(services.ingestion), "writer_active", property(lambda self: True))
        unfinished = await services.stop()
        assert unfinished == ["persistence"]
        assert services.store.state.value == "healthy"  # left open: the process exit ends the writer
        monkeypatch.undo()
        services.store.close()

    asyncio.run(go())


# ------------------------------------------------------------------------------------------------ CLI
def run_cli(tmp_path, capsys, cmd: str, protector: FakeProtector | None = None, **args) -> tuple[int, str, str]:
    code = cli_storage.run_storage_command(
        cmd, settings(tmp_path), argparse.Namespace(**args), protector=protector or FakeProtector()
    )
    out, err = capsys.readouterr()
    return code, out, err


@pytest.fixture
def populated(tmp_path):
    store = make_store(tmp_path / "store")
    s = Session(device(store))
    store.write_batch(batch(s.start(), s.windows(3), s.stop()))
    store.close()
    return tmp_path


def test_status_of_an_absent_store_creates_nothing(tmp_path, capsys):
    code, out, _ = run_cli(tmp_path, capsys, "storage-status")
    assert code == 0
    assert json.loads(out)["state"] == "absent"
    assert not (tmp_path / "store" / DB_NAME).exists()


@pytest.mark.parametrize("cmd", ["storage-backup", "storage-retention"])
def test_maintenance_of_an_absent_store_fails(tmp_path, capsys, cmd):
    code, _, err = run_cli(tmp_path, capsys, cmd, older_than_days=1)
    assert code == 1
    assert err.startswith("storage_absent")


def test_status_reports_without_sensitive_content(populated, capsys):
    code, out, _ = run_cli(populated, capsys, "storage-status")
    assert code == 0
    doc = json.loads(out)
    assert doc["state"] == "healthy"
    assert doc["schema_revision"] == SCHEMA_REVISION
    assert doc["records_by_origin"]["simulated"] == {"session_start": 1, "inference": 3}
    assert doc["records_by_origin"]["device_live"] == {}
    assert doc["integrity"]["duplicate_identity_rows"] == 0
    cap = doc["capacity"]  # the headroom before writes stop
    assert cap["database_bytes"] == doc["database_bytes"] > 0
    assert cap["max_database_bytes"] == Settings().storage_max_database_bytes
    assert cap["min_free_bytes"] == Settings().storage_min_free_bytes
    assert cap["free_disk_bytes"] > 0
    assert cap["backup_bytes"] == 0
    ring = (populated / "store" / KEY_RING_NAME).read_bytes()
    assert "peer-synthetic-01" not in out
    assert not any(tok in out for tok in ("material", "x'"))
    assert ring.hex() not in out


def test_backup_rotate_and_restore_round_trip(populated, capsys):
    code, out, _ = run_cli(populated, capsys, "storage-backup")
    assert code == 0
    name = json.loads(out)["backup"]
    code, out, _ = run_cli(populated, capsys, "storage-rotate-key", purpose="database")
    assert code == 0
    assert json.loads(out)["rotated"] == "database"
    code, out, _ = run_cli(populated, capsys, "storage-rotate-key", purpose="cursor")
    assert code == 0
    assert json.loads(out)["rotated"] == "cursor"
    code, out, _ = run_cli(populated, capsys, "storage-restore", backup=name)
    assert code == 0, out
    code, out, _ = run_cli(populated, capsys, "storage-status")
    doc = json.loads(out)
    assert doc["records_by_origin"]["simulated"]["inference"] == 3
    assert any(e["kind"] == "backup_restored" for e in doc["recent_storage_events"])


def test_restore_of_an_unknown_backup_fails_closed(populated, capsys):
    code, _, err = run_cli(populated, capsys, "storage-restore", backup="backup-20261201T120000000000Z-abcdef")
    assert code == 1
    assert err.startswith("backup_not_found")


def test_retention_deletes_only_old_inactive_sessions(populated, capsys):
    code, out, _ = run_cli(populated, capsys, "storage-retention", older_than_days=36500)
    assert code == 0
    assert json.loads(out)["deleted"]["sessions"] == 0
    code, out, _ = run_cli(populated, capsys, "storage-retention", older_than_days=0)
    assert code == 0
    doc = json.loads(out)
    assert doc["deleted"]["sessions"] == 1
    assert set(doc) == {"deleted", "sessions_without_open_connection_last_received_before", "note"}
    assert "backups" in doc["note"]


def test_commands_refuse_a_store_in_use(populated, capsys):
    store = make_store(populated / "store")
    try:
        code, _, err = run_cli(populated, capsys, "storage-status")
        assert code == 1
        assert err.startswith("storage_locked")
        code, _, err = run_cli(populated, capsys, "storage-restore", backup="backup-20261201T120000000000Z-abcdef")
        assert code == 1
        assert err.startswith("storage_locked")
    finally:
        store.close()


def test_commands_fail_closed_with_the_wrong_key(populated, capsys):
    before = (populated / "store" / DB_NAME).read_bytes()
    code, out, err = run_cli(populated, capsys, "storage-backup", protector=FakeProtector(b"other"))
    assert code == 1
    assert out == ""
    assert err.split(":")[0] in {"key_unavailable", "key_rejected", "key_ring_unreadable"}
    assert (populated / "store" / DB_NAME).read_bytes() == before


def test_an_unsafe_directory_is_a_stable_failure(tmp_path, capsys):
    (tmp_path / "store").write_text("file")
    code, _, err = run_cli(tmp_path, capsys, "storage-status")
    assert code == 1
    assert err.startswith("storage_dir_not_directory")


def test_an_unknown_command_is_a_defect(populated):
    store = TelemetryStore.__new__(TelemetryStore)
    with pytest.raises(ValueError, match="unknown storage command"):
        cli_storage._run_open("storage-explode", store, argparse.Namespace())


def test_main_routes_storage_commands(monkeypatch, tmp_path):
    seen: list[tuple[str, dict]] = []

    def fake(cmd, settings, args, *, protector=None):
        seen.append((cmd, vars(args)))
        return 0

    monkeypatch.setattr(cli_storage, "run_storage_command", fake)
    monkeypatch.setenv("AURALIS_BACKEND_ENVIRONMENT", "test")
    monkeypatch.setenv("AURALIS_BACKEND_STORAGE_DIR", os.fspath(tmp_path))
    assert cli.main(["storage-rotate-key", "--purpose", "cursor"]) == 0
    assert cli.main(["storage-retention", "--older-than-days", "30"]) == 0
    assert cli.main(["storage-restore", "--backup", "b1"]) == 0
    assert [c for c, _ in seen] == ["storage-rotate-key", "storage-retention", "storage-restore"]
    assert seen[0][1]["purpose"] == "cursor"
    assert seen[1][1]["older_than_days"] == 30
    assert seen[2][1]["backup"] == "b1"


def test_an_unavailable_default_storage_location_is_not_ready(tmp_path, monkeypatch):
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    app = create_app(
        Settings(environment="test", storage_enabled=True, storage_dir=None), key_protector=FakeProtector()
    )
    with TestClient(app, base_url=URL) as c:
        comp = components(_ready_body(c))
        assert comp["persistence"]["state"] == "unavailable"
        assert "storage_dir_unavailable" in comp["persistence"]["detail"]


def test_an_unclean_previous_stop_is_reported_at_start(tmp_path, caplog):
    crashed = make_store(tmp_path / "store")
    crashed._dispose()
    crashed._lock.release()  # the process ended without closing the store
    caplog.set_level("INFO")

    async def go():
        services = TelemetryServices.create(settings(tmp_path))
        await services.start(FakeProtector())
        assert services.store is not None
        assert services.store.is_open
        await services.stop()

    asyncio.run(go())
    assert "storage.unclean_shutdown" in caplog.text


def test_an_incomplete_store_close_is_reported(tmp_path, monkeypatch):
    async def go():
        services = TelemetryServices.create(settings(tmp_path))
        await services.start(FakeProtector())
        assert services.store is not None
        monkeypatch.setattr(services.store, "_outside_transaction", lambda sql: (_ for _ in ()).throw(OSError("x")))
        assert await services.stop() == ["persistence"]

    asyncio.run(go())


def test_a_failing_telemetry_stop_is_reported_at_shutdown(tmp_path, monkeypatch):
    async def broken(self):
        raise RuntimeError("defect")

    app = create_app(settings(tmp_path), key_protector=FakeProtector())
    runtime = app.state.runtime
    with TestClient(app, base_url=URL):
        monkeypatch.setattr(TelemetryServices, "stop", broken)
    assert "telemetry" in runtime.unfinished_at_shutdown
    assert runtime.shutdown_completed
    monkeypatch.undo()
    asyncio.run(runtime.telemetry.stop())  # close what the broken stop left open
