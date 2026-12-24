"""Device trust after an offline restore (persistence/store.py ``restore_backup`` and ``_apply_device_trust_reset``,
persistence/devices.py ``register``, devices/service.py ``request_connection``, gateway/service.py ``add_device``).

A backup knows the registry as it was when it was written: a device revoked since then reads as trusted in it. A
restore therefore never brings back permission to connect: every restored registration that is not revoked requires
reauthorisation (registering the same device again keeps its identifier and history), revoked registrations stay
revoked, restored idempotency records are dropped and nothing reconnects by itself. Everything is synthetic: the
scripted transport, golden-vector wearables and an encrypted temporary store.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from typing import Any

import pytest
from sqlalchemy import select, text

from _auth import auth_settings
from _devices import (
    KEY,
    PROTECTOR,
    AdvertisingTransport,
    bearer,
    device_client,
    emit,
    enrol,
    headers,
    on_loop,
    register,
    scan,
    wait_state,
)
from _store import undo_session_history
from auralis_backend import cli_storage
from auralis_backend.gateway.service import GatewayRefusedError
from auralis_backend.persistence.schema import devices, idempotency_records, records, storage_events, storage_metadata
from auralis_backend.persistence.store import TelemetryStore
from auralis_backend.services.telemetry import storage_config

ALL = ["read", "write", "admin"]


@pytest.fixture
def transport() -> AdvertisingTransport:
    t = AdvertisingTransport()
    t.add("syn-1")
    t.add("syn-2")
    return t


def storage_cli(tmp_path, capsys, cmd: str, **args: Any) -> tuple[int, dict[str, Any]]:
    code = cli_storage.run_storage_command(
        cmd, auth_settings(tmp_path), argparse.Namespace(**args), protector=PROTECTOR
    )
    out, _ = capsys.readouterr()
    return code, (json.loads(out) if out.strip() else {})


def backup(tmp_path, capsys) -> str:
    code, out = storage_cli(tmp_path, capsys, "storage-backup")
    assert code == 0, out
    name: str = out["backup"]
    return name


def restore(tmp_path, capsys, name: str) -> dict[str, Any]:
    code, out = storage_cli(tmp_path, capsys, "storage-restore", backup=name)
    assert code == 0, out
    return out


def offline(tmp_path) -> TelemetryStore:
    store = TelemetryStore(storage_config(auth_settings(tmp_path)), PROTECTOR)
    store.open()
    return store


REAUTHORISE = "A restore brought this registration back; scan and register the device again."
ALREADY = "This device is already registered."


def code(r: Any) -> str:
    value: str = r.json()["error"]["code"]
    return value


def refusal(r: Any) -> tuple[int, str, str]:
    """Status, error code and message (conflicts share the code ``conflict``; the message names the reason)."""
    return r.status_code, r.json()["error"]["code"], r.json()["error"]["message"]


def connect(c, s, dev: str):
    return c.post(f"/api/v1/devices/{dev}/connection-attempts", headers=bearer(s))


def reregister(c, s, dev: str, *, key: str | None = None, name: str | None = None):
    """Register the candidate of an already registered device (the scan reports it as such)."""
    (candidate,) = [x for x in scan(c, s) if x["already_registered_device_id"] == dev]
    body: dict[str, Any] = {"candidate_id": candidate["candidate_id"]}
    if name is not None:
        body["display_name"] = name
    return c.post("/api/v1/devices", json=body, headers=headers(s, key))


def registered_and_streamed(tmp_path, transport) -> str:
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        dev: str = register(c, s, name="Wrist", key=KEY)["device_id"]
        wait_state(c, s, dev, "streaming")
        emit(c, transport, "syn-1", 2)
    return dev


def record_count(tmp_path) -> int:
    store = offline(tmp_path)
    try:
        with store.transaction() as conn:
            value: int = conn.execute(text("SELECT count(*) FROM records")).scalar_one()
            return value
    finally:
        store.close()


# ------------------------------------------------------------------------------------------- policy
def test_a_device_revoked_after_the_backup_is_never_trusted_again_by_the_restore(tmp_path, transport, capsys):
    """The backup still holds the device as trusted; after the restore it neither reconnects by itself nor accepts a
    connection request until it is registered again."""
    dev = registered_and_streamed(tmp_path, transport)
    name = backup(tmp_path, capsys)
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        assert c.post(f"/api/v1/devices/{dev}/revocation", headers=bearer(s)).status_code == 200
    restore(tmp_path, capsys, name)
    connects = transport.connects
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        got = c.get(f"/api/v1/devices/{dev}", headers=bearer(s)).json()
        assert (got["revoked"], got["connection_state"], got["display_name"]) == (False, "disconnected", "Wrist")
        r = connect(c, s, dev)
        assert refusal(r) == (409, "conflict", REAUTHORISE)
        time.sleep(0.2)
        assert transport.connects == connects  # nothing connected by itself
        gateway = c.app.state.runtime.devices.gateway  # type: ignore[attr-defined]
        with pytest.raises(GatewayRefusedError) as e:  # the gateway checks the store itself
            on_loop(c, gateway.add_device, "syn-1")
        assert e.value.code == "reauthorisation_required"
        assert transport.connects == connects


def test_registering_the_device_again_reauthorises_it_with_its_identity_and_history(tmp_path, transport, capsys):
    dev = registered_and_streamed(tmp_path, transport)
    stored = record_count(tmp_path)
    assert stored > 0
    restore(tmp_path, capsys, backup(tmp_path, capsys))
    assert record_count(tmp_path) == stored  # the restore keeps the telemetry exactly
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        r = reregister(c, s, dev, name="Left wrist")
        assert r.status_code == 201, r.text
        assert (r.json()["device_id"], r.json()["display_name"]) == (dev, "Left wrist")
        assert r.headers["Location"] == f"/api/v1/devices/{dev}"
        wait_state(c, s, dev, "streaming")  # reauthorisation connects as a registration does
        devices_service = c.app.state.runtime.devices  # type: ignore[attr-defined]
        assert devices_service.counters.get("reauthorisations") == 1
        # registering it a second time is the ordinary duplicate
        r = reregister(c, s, dev)
        assert refusal(r) == (409, "conflict", ALREADY)
        page = c.get("/api/v1/devices", headers=bearer(s)).json()
        assert [d["device_id"] for d in page["items"]] == [dev]  # one device, never a second row for the peer
    assert record_count(tmp_path) >= stored


def test_a_device_revoked_before_the_backup_stays_revoked(tmp_path, transport, capsys):
    dev = registered_and_streamed(tmp_path, transport)
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        assert c.post(f"/api/v1/devices/{dev}/revocation", headers=bearer(s)).status_code == 200
    restore(tmp_path, capsys, backup(tmp_path, capsys))
    store = offline(tmp_path)
    try:
        with store.transaction() as conn:
            row = conn.execute(select(devices).where(devices.c.device_id == dev)).one()
            assert row.revoked_at is not None
            assert row.reauthorisation_required_at is None
    finally:
        store.close()
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        assert c.get(f"/api/v1/devices/{dev}", headers=bearer(s)).json()["revoked"] is True
        r = connect(c, s, dev)
        assert (r.status_code, code(r)) == (409, "device_revoked")
        r = reregister(c, s, dev)
        assert (r.status_code, code(r)) == (409, "device_revoked")  # revocation stays permanent


def test_a_device_registered_after_the_backup_is_absent_and_can_be_registered_anew(tmp_path, transport, capsys):
    first = registered_and_streamed(tmp_path, transport)
    name = backup(tmp_path, capsys)
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        later = register(c, s)["device_id"]
    restore(tmp_path, capsys, name)
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        assert c.get(f"/api/v1/devices/{later}", headers=bearer(s)).status_code == 404
        fresh = register(c, s)  # the peer is unregistered in the restored registry: an ordinary registration
        assert fresh["device_id"] not in (first, later)
        wait_state(c, s, fresh["device_id"], "streaming")
        r = connect(c, s, first)
        assert refusal(r) == (409, "conflict", REAUTHORISE)


def test_restored_idempotency_records_never_replay_and_credentials_end(tmp_path, transport, capsys):
    """A replay of a key the backup recorded is a new request after the restore: its record is gone, and the
    credential that used it no longer authenticates."""
    with device_client(tmp_path, transport) as c:
        old = enrol(c, scopes=ALL)
        dev = register(c, old, key=KEY)["device_id"]
    restore(tmp_path, capsys, backup(tmp_path, capsys))
    store = offline(tmp_path)
    try:
        with store.transaction() as conn:
            assert conn.execute(select(idempotency_records)).all() == []
            marker = select(storage_metadata).where(storage_metadata.c.name == "device_trust_reset")
            assert conn.execute(marker).all() == []  # applied once, at the first open after the restore
            details = [r.detail for r in conn.execute(select(storage_events)) if r.kind == "device_trust_reset"]
            assert len(details) == 1
            assert "1 device(s) require reauthorisation; 1 idempotency record(s) dropped" in details[0]
    finally:
        store.close()
    with device_client(tmp_path, transport) as c:
        assert c.get(f"/api/v1/devices/{dev}", headers=bearer(old)).status_code == 401
        s = enrol(c, scopes=ALL)
        r = connect(c, s, dev)
        assert refusal(r) == (409, "conflict", REAUTHORISE)
        r = reregister(c, s, dev, key=KEY)
        assert (r.status_code, r.json()["device_id"]) == (201, dev)


def test_the_requirement_survives_restarts_and_ends_only_with_reauthorisation(tmp_path, transport, capsys):
    dev = registered_and_streamed(tmp_path, transport)
    restore(tmp_path, capsys, backup(tmp_path, capsys))
    for _ in range(2):
        with device_client(tmp_path, transport) as c:
            s = enrol(c, scopes=ALL)
            r = connect(c, s, dev)
            assert refusal(r) == (409, "conflict", REAUTHORISE)
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        assert reregister(c, s, dev).status_code == 201
        wait_state(c, s, dev, "streaming")
    with device_client(tmp_path, transport) as c:  # after a restart it is an ordinary trusted device again
        s = enrol(c, scopes=ALL)
        r = connect(c, s, dev)
        assert r.status_code == 202
        assert r.json()["accepted"] is True
        wait_state(c, s, dev, "streaming")
        # and it can be revoked as any other
        assert c.post(f"/api/v1/devices/{dev}/revocation", headers=bearer(s)).json()["revoked"] is True


def test_repeating_a_restore_marks_the_registry_again(tmp_path, transport, capsys):
    dev = registered_and_streamed(tmp_path, transport)
    name = backup(tmp_path, capsys)
    restore(tmp_path, capsys, name)
    restore(tmp_path, capsys, name)
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        assert reregister(c, s, dev).status_code == 201
    restore(tmp_path, capsys, name)  # the same backup again, after the reauthorisation
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        r = connect(c, s, dev)
        assert refusal(r) == (409, "conflict", REAUTHORISE)


def test_an_interrupted_restore_never_opens_and_its_repetition_marks_the_registry(
    tmp_path, transport, capsys, monkeypatch
):
    dev = registered_and_streamed(tmp_path, transport)
    name = backup(tmp_path, capsys)
    real = os.replace
    calls = {"n": 0}

    def interrupted(src, dst):
        if str(src).endswith(".restoring"):
            calls["n"] += 1
            raise OSError("interrupted before the copy was moved into place")
        return real(src, dst)

    monkeypatch.setattr(os, "replace", interrupted)
    with pytest.raises(OSError, match="interrupted before the copy"):
        cli_storage.run_storage_command(
            "storage-restore", auth_settings(tmp_path), argparse.Namespace(backup=name), protector=PROTECTOR
        )
    capsys.readouterr()
    assert calls["n"] == 1
    monkeypatch.setattr(os, "replace", real)
    restore(tmp_path, capsys, name)
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        r = connect(c, s, dev)
        assert refusal(r) == (409, "conflict", REAUTHORISE)


def test_a_backup_of_an_older_schema_is_marked_after_its_migration(tmp_path, transport, capsys):
    """A backup written before the device management revision (no reauthorisation column yet): the marker is applied
    once the restored copy is migrated."""
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        dev = register(c, s)["device_id"]
    store = offline(tmp_path)
    with store.transaction() as conn:
        undo_session_history(conn)
        conn.execute(text("DROP INDEX ix_idempotency_records_expires_at"))
        conn.execute(text("DROP TABLE idempotency_records"))
        conn.execute(text("ALTER TABLE devices DROP COLUMN reauthorisation_required_at"))
        conn.execute(text("ALTER TABLE devices DROP COLUMN revoked_at"))
        conn.execute(text("ALTER TABLE devices DROP COLUMN display_name"))
        conn.execute(text("UPDATE alembic_version SET version_num = '0002_authentication'"))
    store.close()
    store = offline(tmp_path)  # migrates, writing a backup of the older schema first
    (older,) = [b["name"] for b in store.list_backups() if b.get("schema_revision") == "0002_authentication"]
    store.close()
    restore(tmp_path, capsys, older)
    store = offline(tmp_path)
    try:
        with store.transaction() as conn:
            row = conn.execute(select(devices).where(devices.c.device_id == dev)).one()
            assert row.revoked_at is None
            assert row.reauthorisation_required_at is not None
    finally:
        store.close()
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        r = connect(c, s, dev)
        assert refusal(r) == (409, "conflict", REAUTHORISE)
        assert reregister(c, s, dev).status_code == 201


def test_an_ordinary_restart_never_requires_reauthorisation(tmp_path, transport):
    dev = registered_and_streamed(tmp_path, transport)
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        r = connect(c, s, dev)
        assert r.status_code == 202
        assert r.json()["accepted"] is True
    store = offline(tmp_path)
    try:
        with store.transaction() as conn:
            assert conn.execute(select(devices.c.reauthorisation_required_at)).scalars().all() == [None]
            assert conn.execute(select(records.c.id)).first() is not None
    finally:
        store.close()
