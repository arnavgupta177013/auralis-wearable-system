"""Replay semantics of ``Idempotency-Key`` (devices/service.py ``_idempotent``; persistence/devices.py records).

The contract: a repeat by the same client, for the same operation and the same request, within 24 hours answers the
first request's status with the device's **current** representation, after the same access checks as a first
request. Nothing of the first response body is stored, so a replay never shows a name, connection or revocation
state that is no longer true, and never discloses a device the credential may no longer see. Synthetic transport,
encrypted temporary store.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import text

from _auth import BROWSER, refresh_cookie
from _devices import (
    KEY,
    OTHER_KEY,
    AdvertisingTransport,
    bearer,
    device_client,
    enrol,
    headers,
    on_loop,
    register,
    restrict,
    scan,
    wait_state,
)
from auralis_backend.auth.policy import ResourceAccess

ALL = ["read", "write", "admin"]


@pytest.fixture
def transport() -> AdvertisingTransport:
    t = AdvertisingTransport()
    t.add("syn-1")
    t.add("syn-2")
    return t


def code(r: Any) -> str:
    value: str = r.json()["error"]["code"]
    return value


def registration(c, s) -> tuple[dict[str, Any], dict[str, Any]]:
    """Register the first candidate with ``KEY``; returns (request body, response body)."""
    body = {"candidate_id": scan(c, s)[0]["candidate_id"], "display_name": "Wrist"}
    r = c.post("/api/v1/devices", json=body, headers=headers(s, KEY))
    assert r.status_code == 201, r.text
    device: dict[str, Any] = r.json()
    return body, device


def replay(c, s, body):
    return c.post("/api/v1/devices", json=body, headers=headers(s, KEY))


def test_a_replay_after_a_rename_answers_the_current_name(tmp_path, transport):
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        body, first = registration(c, s)
        c.patch(f"/api/v1/devices/{first['device_id']}", json={"display_name": "Left wrist"}, headers=bearer(s))
        r = replay(c, s, body)
        assert (r.status_code, r.json()["device_id"], r.json()["display_name"]) == (
            201,
            first["device_id"],
            "Left wrist",
        )


def test_a_replay_answers_the_current_connection_state(tmp_path, transport):
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        body, first = registration(c, s)
        dev = first["device_id"]
        wait_state(c, s, dev, "streaming")
        assert replay(c, s, body).json()["connection_state"] == "streaming"
        transport.faults["syn-1"].connect_failures = 100
        on_loop(c, transport.active["syn-1"].drop_link)
        wait_state(c, s, dev, "disconnected", "reconnecting", timeout=10)
        assert replay(c, s, body).json()["connection_state"] in ("disconnected", "reconnecting")


def test_a_registration_replayed_after_a_revocation_shows_the_device_revoked(tmp_path, transport):
    """The replay never re-registers or re-trusts: it reports the revocation that happened since."""
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        body, first = registration(c, s)
        dev = first["device_id"]
        assert c.post(f"/api/v1/devices/{dev}/revocation", headers=bearer(s)).status_code == 200
        connects = transport.connects
        r = replay(c, s, body)
        assert (r.status_code, r.json()["revoked"], r.json()["connection_state"]) == (201, True, "disconnected")
        assert transport.connects == connects


def test_a_replay_by_a_credential_that_lost_access_answers_like_an_unknown_device(tmp_path, transport, monkeypatch):
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        dev = register(c, s)["device_id"]
        r = c.post(f"/api/v1/devices/{dev}/revocation", headers=headers(s, KEY))
        assert r.status_code == 200
        restrict(c, monkeypatch, ResourceAccess(devices=frozenset()))
        r = c.post(f"/api/v1/devices/{dev}/revocation", headers=headers(s, KEY))
        assert (r.status_code, code(r)) == (404, "device_not_found")
        restrict(c, monkeypatch, ResourceAccess(devices=frozenset(), origins=frozenset()))
        assert c.post(f"/api/v1/devices/{dev}/revocation", headers=headers(s, KEY)).status_code == 404


def test_a_record_survives_a_restart_and_still_replays(tmp_path, transport):
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        dev = register(c, s)["device_id"]
        assert c.post(f"/api/v1/devices/{dev}/revocation", headers=headers(s, KEY)).status_code == 200
        cookie = refresh_cookie(c)
    with device_client(tmp_path, transport) as c:
        # the same client (its session survives a restart) replays: one revocation, answered 200
        c.cookies.clear()
        r = c.post("/api/v1/auth/session/refresh", headers={**BROWSER, "Cookie": f"auralis_refresh={cookie}"})
        assert r.status_code == 200, r.text
        s = r.json()
        r = c.post(f"/api/v1/devices/{dev}/revocation", headers=headers(s, KEY))
        assert (r.status_code, r.json()["revoked"]) == (200, True)
        devices = c.app.state.runtime.devices  # type: ignore[attr-defined]
        assert devices.counters.get("idempotency_replays") == 1
        assert devices.counters.get("revocations") == 0


def test_the_same_key_for_another_device_is_another_request(tmp_path, transport):
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        a = register(c, s)["device_id"]
        b = register(c, s)["device_id"]
        assert c.post(f"/api/v1/devices/{a}/revocation", headers=headers(s, KEY)).status_code == 200
        r = c.post(f"/api/v1/devices/{b}/revocation", headers=headers(s, KEY))
        assert (r.status_code, code(r)) == (422, "idempotency_key_reused")
        assert c.get(f"/api/v1/devices/{b}", headers=bearer(s)).json()["revoked"] is False


@pytest.mark.parametrize(
    ("offset", "replays"), [(timedelta(hours=24) - timedelta(microseconds=1), True), (timedelta(hours=24), False)]
)
def test_the_window_ends_exactly_24_hours_after_the_first_request(tmp_path, transport, monkeypatch, offset, replays):
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        dev = register(c, s)["device_id"]
        devices = c.app.state.runtime.devices  # type: ignore[attr-defined]
        start = devices._utc()
        monkeypatch.setattr(devices, "_utc", lambda: start)
        assert c.post(f"/api/v1/devices/{dev}/revocation", headers=headers(s, KEY)).status_code == 200
        monkeypatch.setattr(devices, "_utc", lambda: start + offset)
        assert c.post(f"/api/v1/devices/{dev}/revocation", headers=headers(s, KEY)).status_code == 200
        assert devices.counters.get("idempotency_replays") == (1 if replays else 0)
        assert devices.counters.get("revocations_repeated") == (0 if replays else 1)


def test_a_lost_response_is_recovered_by_the_replay_with_one_effect(tmp_path, transport, monkeypatch):
    """The first request commits but its answer never reaches the client (the view fails after the commit): the
    retry with the same key is a replay and answers the committed registration."""
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        devices = c.app.state.runtime.devices  # type: ignore[attr-defined]
        body = {"candidate_id": scan(c, s)[0]["candidate_id"]}
        real_view = devices.view
        calls = {"n": 0}

        async def lost(row: Any) -> Any:
            calls["n"] += 1
            if calls["n"] == 1:
                raise ConnectionResetError("the answer was lost")
            return await real_view(row)

        monkeypatch.setattr(devices, "view", lost)
        assert c.post("/api/v1/devices", json=body, headers=headers(s, KEY)).status_code == 500
        r = c.post("/api/v1/devices", json=body, headers=headers(s, KEY))
        assert r.status_code == 201
        assert len(c.get("/api/v1/devices", headers=bearer(s)).json()["items"]) == 1
        assert devices.counters.get("registrations") == 1
        assert devices.counters.get("idempotency_replays") == 1


def test_the_record_and_the_effect_commit_together(tmp_path, transport, monkeypatch):
    """A failure writing the record rolls the registration back: no device without its record, and the retry with the
    same key registers it once."""
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        devices = c.app.state.runtime.devices  # type: ignore[attr-defined]
        body = {"candidate_id": scan(c, s)[0]["candidate_id"]}
        real = devices.repo.record_idempotency

        def broken(*a: Any, **k: Any) -> None:
            raise OSError("disk I/O error")

        monkeypatch.setattr(devices.repo, "record_idempotency", broken)
        r = c.post("/api/v1/devices", json=body, headers=headers(s, KEY))
        assert (r.status_code, code(r)) == (503, "service_unavailable")
        assert c.get("/api/v1/devices", headers=bearer(s)).json()["items"] == []
        monkeypatch.setattr(devices.repo, "record_idempotency", real)
        assert c.post("/api/v1/devices", json=body, headers=headers(s, KEY)).status_code == 201
        assert len(c.get("/api/v1/devices", headers=bearer(s)).json()["items"]) == 1


def test_records_hold_digests_and_identifiers_only(tmp_path, transport):
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        _, first = registration(c, s)
        c.post(f"/api/v1/devices/{first['device_id']}/revocation", headers=headers(s, OTHER_KEY))
        store = c.app.state.runtime.telemetry.store  # type: ignore[attr-defined]
        with store.transaction() as conn:
            columns = [r[1] for r in conn.execute(text("PRAGMA table_info(idempotency_records)")).all()]
            rows = conn.execute(text("SELECT * FROM idempotency_records")).all()
    assert set(columns) == {
        "id",
        "client_id",
        "operation_id",
        "key_digest",
        "request_digest",
        "resource_id",
        "status_code",
        "created_at",
        "expires_at",
    }
    assert len(rows) == 2
    assert "Wrist" not in str(rows)  # no response body
