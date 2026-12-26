"""Device management, discovery and live telemetry operations over HTTP (api/devices.py, devices/service.py).

Every test runs the real application with an encrypted temporary store and a scripted, simulated transport (no
physical adapter); the wearables send synthetic golden-vector messages. Covered per operation: authentication,
scope, object-level and data-origin access, validation, conflicts, storage failures and the response contract.
"""

from __future__ import annotations

import dataclasses
import logging
import time
from typing import Any

import pytest

from _devices import (
    KEY,
    OTHER_KEY,
    AdvertisingTransport,
    bearer,
    device_client,
    emit,
    enrol,
    headers,
    on_loop,
    register,
    restrict,
    scan,
    state,
    wait_for,
    wait_state,
)
from auralis_backend.auth.policy import ResourceAccess
from auralis_backend.domain.common import DataOrigin
from auralis_backend.gateway.service import GatewayRefusedError
from auralis_backend.gateway.transport import DiscoveredPeer, TransportError

ALL = ["read", "write", "admin"]
DEVICE = "dev_" + "0" * 24
OPERATIONS = [
    ("GET", "/api/v1/features"),
    ("GET", "/api/v1/discovery"),
    ("POST", "/api/v1/discovery/scans"),
    ("POST", "/api/v1/devices"),
    ("GET", "/api/v1/devices"),
    ("GET", f"/api/v1/devices/{DEVICE}"),
    ("PATCH", f"/api/v1/devices/{DEVICE}"),
    ("POST", f"/api/v1/devices/{DEVICE}/revocation"),
    ("POST", f"/api/v1/devices/{DEVICE}/connection-attempts"),
    ("GET", f"/api/v1/devices/{DEVICE}/status"),
    ("GET", f"/api/v1/devices/{DEVICE}/capabilities"),
    ("GET", f"/api/v1/devices/{DEVICE}/compatibility"),
    ("GET", f"/api/v1/devices/{DEVICE}/live"),
]


def code(r) -> str:
    return r.json()["error"]["code"]


@pytest.fixture
def transport() -> AdvertisingTransport:
    t = AdvertisingTransport()
    t.add("syn-1")
    return t


# ------------------------------------------------------------------------------------- authentication, scope
@pytest.mark.parametrize(("method", "path"), OPERATIONS)
def test_every_device_operation_requires_a_credential(tmp_path, transport, method, path):
    with device_client(tmp_path, transport) as c:
        r = c.request(method, path, json={})
        assert r.status_code == 401
        assert code(r) == "unauthenticated"
        assert r.headers["WWW-Authenticate"].startswith("Bearer")


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/api/v1/discovery/scans", {}),
        ("POST", "/api/v1/devices", {"candidate_id": "cnd_" + "0" * 24}),
        ("PATCH", f"/api/v1/devices/{DEVICE}", {"display_name": None}),
        ("POST", f"/api/v1/devices/{DEVICE}/connection-attempts", None),
        ("POST", f"/api/v1/devices/{DEVICE}/revocation", None),
    ],
)
def test_writes_need_the_write_scope_and_revocation_needs_admin(tmp_path, transport, method, path, body):
    with device_client(tmp_path, transport) as c:
        reader = enrol(c, scopes=["read"])
        r = c.request(method, path, json=body, headers=bearer(reader))
        assert (r.status_code, code(r)) == (403, "forbidden")
    if path.endswith("/revocation"):
        with device_client(tmp_path, transport) as c:
            writer = enrol(c, scopes=["read", "write"])
            r = c.post(path, headers=bearer(writer))
            assert (r.status_code, code(r)) == (403, "forbidden")


def test_reads_need_only_the_read_scope(tmp_path, transport):
    with device_client(tmp_path, transport) as c:
        reader = enrol(c, scopes=["read"])
        for method, path in OPERATIONS:
            if method == "GET":
                r = c.get(path, headers=bearer(reader))
                assert r.status_code in (200, 404), path
                if r.status_code == 404:
                    assert code(r) == "device_not_found"


# -------------------------------------------------------------------------------------------------- features
def test_feature_availability_reflects_the_running_configuration(tmp_path, transport):
    with device_client(None) as c:  # storage disabled, no transport
        s = enrol(c)
        features = {f["feature"]: f["status"] for f in c.get("/api/v1/features", headers=bearer(s)).json()}
    assert features["devices.registration"] == "requires_backend"
    assert features["live.snapshot"] == "requires_backend"
    assert features["sessions.history"] == "requires_backend"
    assert features["devices.discovery"] == "requires_physical_verification"
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        features = {f["feature"]: f["status"] for f in c.get("/api/v1/features", headers=bearer(s)).json()}
    for name in ("devices.discovery", "devices.registration", "devices.management", "live.snapshot"):
        assert features[name] == "available", name
    # as-built hardware facts: no battery sensing, no finger EDA, no physiological claims beyond the firmware
    assert features["device.battery_voltage"] == "roadmap"
    assert features["device.finger_eda"] == "roadmap"
    assert features["device.monitoring"] == "requires_physical_verification"
    assert features["device.hrv"] == "requires_firmware"
    for name in ("sessions.history", "sessions.gaps", "sessions.annotations"):
        assert features[name] == "available", name
    assert features["analytics.session_summary"] == "requires_backend"
    assert all(f.replace(".", "").replace("_", "").isalpha() for f in features)


def test_without_a_transport_the_registry_works_but_discovery_does_not(tmp_path):
    with device_client(tmp_path) as c:
        s = enrol(c, scopes=ALL)
        features = {f["feature"]: f["status"] for f in c.get("/api/v1/features", headers=bearer(s)).json()}
        assert features["devices.management"] == "available"
        assert features["devices.discovery"] == "requires_physical_verification"
        d = c.get("/api/v1/discovery", headers=bearer(s)).json()
        assert (d["adapter"], d["scanning"], d["candidates"]) == ("unavailable", False, [])
        assert d["guidance"]
        r = c.post("/api/v1/discovery/scans", json={}, headers=bearer(s))
        assert (r.status_code, code(r)) == (409, "conflict")
        assert c.get("/api/v1/devices", headers=bearer(s)).json()["items"] == []


# ------------------------------------------------------------------------------------------------ discovery
def test_a_scan_lists_only_auralis_advertisers_strongest_first(tmp_path, transport):
    transport.add("syn-2")
    transport.others = [DiscoveredPeer("other-1", "Headphones", -30), DiscoveredPeer("other-2", None, -40)]
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        r = c.post("/api/v1/discovery/scans", json={"duration_s": 2}, headers=bearer(s))
        assert r.status_code == 202
        assert set(r.json()) == {"scanning", "scan_ends_at", "candidates", "adapter", "guidance"}
        candidates = scan(c, s)
        assert [x["rssi_dbm"] for x in candidates] == [-50, -51]
        assert {x["advertised_name"] for x in candidates} == {"Auralis"}
        assert all(x["candidate_id"].startswith("cnd_") and x["service_uuid_present"] for x in candidates)
        assert all(x["already_registered_device_id"] is None for x in candidates)
        assert "syn-1" not in r.text
        assert "syn-1" not in str(candidates)
        counters = c.app.state.runtime.devices.discovery.counters
        assert counters.get("candidates_unsupported") == 4  # two foreign advertisers in each of two scans


def test_only_one_scan_runs_at_a_time(tmp_path, transport):
    transport.scan_delay_s = 0.5
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        assert c.post("/api/v1/discovery/scans", json={"duration_s": 1}, headers=bearer(s)).status_code == 202
        assert c.get("/api/v1/discovery", headers=bearer(s)).json()["scanning"] is True
        r = c.post("/api/v1/discovery/scans", json={"duration_s": 1}, headers=bearer(s))
        assert (r.status_code, code(r)) == (409, "conflict")
        wait_for(lambda: not c.get("/api/v1/discovery", headers=bearer(s)).json()["scanning"])
        assert transport.scans == 1


@pytest.mark.parametrize("body", [{"duration_s": 0}, {"duration_s": 31}, {"duration_s": "x"}, {"extra": 1}])
def test_scan_requests_are_validated(tmp_path, transport, body):
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        r = c.post("/api/v1/discovery/scans", json=body, headers=bearer(s))
        assert (r.status_code, code(r)) == (422, "request_validation_failed")
        assert transport.scans == 0


@pytest.mark.parametrize(
    ("error", "adapter"), [("permission_denied", "permission_denied"), ("adapter_off", "unavailable")]
)
def test_a_failed_scan_reports_the_adapter_and_lists_nothing(tmp_path, transport, error, adapter):
    transport.scan_error = TransportError(error, "synthetic scan failure")
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        assert scan(c, s) == []
        assert c.get("/api/v1/discovery", headers=bearer(s)).json()["adapter"] == adapter


def test_a_new_scan_invalidates_earlier_candidates(tmp_path, transport):
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        first = scan(c, s)[0]["candidate_id"]
        second = scan(c, s)[0]["candidate_id"]
        assert first != second
        r = c.post("/api/v1/devices", json={"candidate_id": first}, headers=bearer(s))
        assert (r.status_code, code(r)) == (409, "conflict")
        assert c.post("/api/v1/devices", json={"candidate_id": second}, headers=bearer(s)).status_code == 201


# --------------------------------------------------------------------------------------------- registration
def test_registration_answers_201_with_location_and_connects(tmp_path, transport):
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        candidates = scan(c, s)
        r = c.post(
            "/api/v1/devices",
            json={"candidate_id": candidates[0]["candidate_id"], "display_name": "  Left wrist "},
            headers=bearer(s),
        )
        assert r.status_code == 201
        d = r.json()
        assert r.headers["Location"] == f"/api/v1/devices/{d['device_id']}"
        assert d["device_id"].startswith("dev_")
        assert (d["display_name"], d["revoked"], d["data_origin"]) == ("Left wrist", False, "simulated")
        wait_state(c, s, d["device_id"], "streaming")
        got = c.get(r.headers["Location"], headers=bearer(s)).json()
        assert got["hardware_line"] == "perfboard_p4_as_built"
        assert got["last_device_info"]["fw_version"] == "0.7.0"
        assert got["last_compatibility"]["verdict"] == "compatible"
        assert got["registered_at"] == d["registered_at"]
        # the candidate now names its device
        again = scan(c, s)
        assert again[0]["already_registered_device_id"] == d["device_id"]
        r = c.post("/api/v1/devices", json={"candidate_id": again[0]["candidate_id"]}, headers=bearer(s))
        assert (r.status_code, code(r)) == (409, "conflict")


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"candidate_id": "nope"},
        {"candidate_id": "cnd_" + "0" * 24, "display_name": "x" * 65},
        {"candidate_id": "cnd_" + "0" * 24, "display_name": "bad\u0007name"},
        {"candidate_id": "cnd_" + "0" * 24, "display_name": "   "},
        {"candidate_id": "cnd_" + "0" * 24, "unexpected": True},
    ],
)
def test_registration_requests_are_validated(tmp_path, transport, body):
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        r = c.post("/api/v1/devices", json=body, headers=bearer(s))
        assert (r.status_code, code(r)) == (422, "request_validation_failed")
        assert "bad\u0007name" not in r.text  # validation errors never echo the input


def test_an_unknown_candidate_is_a_conflict(tmp_path, transport):
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        r = c.post("/api/v1/devices", json={"candidate_id": "cnd_" + "1" * 24}, headers=bearer(s))
        assert (r.status_code, code(r)) == (409, "conflict")
        assert c.get("/api/v1/devices", headers=bearer(s)).json()["items"] == []


def test_a_restricted_credential_cannot_register(tmp_path, transport, monkeypatch):
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        candidates = scan(c, s)
        restrict(c, monkeypatch, ResourceAccess(devices=frozenset({DEVICE})))
        r = c.post("/api/v1/devices", json={"candidate_id": candidates[0]["candidate_id"]}, headers=bearer(s))
        assert (r.status_code, code(r)) == (403, "forbidden")


# --------------------------------------------------------------------------------------------- idempotency
def test_a_repeated_registration_with_the_same_key_creates_one_device(tmp_path, transport):
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        candidate = scan(c, s)[0]["candidate_id"]
        body = {"candidate_id": candidate, "display_name": "Wrist"}
        first = c.post("/api/v1/devices", json=body, headers=headers(s, KEY))
        again = c.post("/api/v1/devices", json=body, headers=headers(s, KEY))
        assert (first.status_code, again.status_code) == (201, 201)
        assert first.json()["device_id"] == again.json()["device_id"]
        assert again.headers["Location"] == first.headers["Location"]
        assert len(c.get("/api/v1/devices", headers=bearer(s)).json()["items"]) == 1
        # same key, another request: refused, nothing changes
        r = c.post("/api/v1/devices", json={**body, "display_name": "Other"}, headers=headers(s, KEY))
        assert (r.status_code, code(r)) == (422, "idempotency_key_reused")
        # a replay still answers after the candidate has expired (a new scan replaced it)
        scan(c, s)
        assert c.post("/api/v1/devices", json=body, headers=headers(s, KEY)).status_code == 201
        counters = c.app.state.runtime.devices.counters
        assert (counters.get("idempotency_replays"), counters.get("idempotency_conflicts")) == (2, 1)


def test_idempotency_keys_are_bound_to_the_client_and_the_operation(tmp_path, transport):
    transport.add("syn-2")
    with device_client(tmp_path, transport) as c:
        a, b = enrol(c, scopes=ALL), enrol(c, "Second browser", scopes=ALL)
        candidates = scan(c, a)
        ra = c.post("/api/v1/devices", json={"candidate_id": candidates[0]["candidate_id"]}, headers=headers(a, KEY))
        rb = c.post("/api/v1/devices", json={"candidate_id": candidates[1]["candidate_id"]}, headers=headers(b, KEY))
        assert (ra.status_code, rb.status_code) == (201, 201)
        assert ra.json()["device_id"] != rb.json()["device_id"]
        # the same key on another operation is independent
        r = c.post(f"/api/v1/devices/{ra.json()['device_id']}/revocation", headers=headers(a, KEY))
        assert r.status_code == 200


@pytest.mark.parametrize("key", ["short", "x" * 65, "has space in it!!", "key/0123456789abcdef"])
def test_malformed_idempotency_keys_are_refused(tmp_path, transport, key):
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        candidate = scan(c, s)[0]["candidate_id"]
        r = c.post("/api/v1/devices", json={"candidate_id": candidate}, headers={**bearer(s), "Idempotency-Key": key})
        assert (r.status_code, code(r)) == (422, "request_validation_failed")


def test_idempotency_values_are_never_logged_or_stored(tmp_path, transport, caplog):
    caplog.set_level(logging.DEBUG)
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        d = register(c, s, key=KEY)
        c.post(f"/api/v1/devices/{d['device_id']}/revocation", headers=headers(s, OTHER_KEY))
        store = c.app.state.runtime.telemetry.store
        with store.transaction() as conn:
            from sqlalchemy import text  # noqa: PLC0415

            rows = [tuple(r) for r in conn.execute(text("SELECT * FROM idempotency_records")).all()]
    assert len(rows) == 2
    assert KEY not in str(rows)
    assert OTHER_KEY not in str(rows)
    assert KEY not in caplog.text
    assert OTHER_KEY not in caplog.text
    assert "syn-1" not in caplog.text  # nor the transport's peer reference


def test_an_expired_idempotency_record_no_longer_replays(tmp_path, transport, monkeypatch):
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        candidate = scan(c, s)[0]["candidate_id"]
        assert c.post("/api/v1/devices", json={"candidate_id": candidate}, headers=headers(s, KEY)).status_code == 201
        devices = c.app.state.runtime.devices
        real = devices._utc
        monkeypatch.setattr(devices, "_utc", lambda: real() + __import__("datetime").timedelta(hours=24, seconds=1))
        r = c.post("/api/v1/devices", json={"candidate_id": candidate}, headers=headers(s, KEY))
        assert (r.status_code, code(r)) == (409, "conflict")  # executed again: the device is already registered
        assert on_loop(c, devices.purge_idempotency) is None or True
        wait_for(lambda: devices.counters.get("idempotency_records_purged") >= 1)


# ----------------------------------------------------------------------------------------- list and read
def test_devices_are_listed_most_recently_registered_first_in_pages(tmp_path, transport):
    for ref in ("syn-2", "syn-3"):
        transport.add(ref)
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        ids = [register(c, s, name=f"Device {i}")["device_id"] for i in range(3)]
        for i in ids:
            wait_state(c, s, i, "streaming")
        page = c.get("/api/v1/devices", params={"limit": 2}, headers=bearer(s)).json()
        assert page["page"]["has_more"] is True
        assert page["page"]["limit"] == 2
        rest = c.get(
            "/api/v1/devices", params={"limit": 2, "cursor": page["page"]["next_cursor"]}, headers=bearer(s)
        ).json()
        assert rest["page"] == {"next_cursor": None, "has_more": False, "limit": 2}
        assert [d["device_id"] for d in page["items"] + rest["items"]] == ids[::-1]


def test_device_activity_while_a_client_pages_never_hides_or_repeats_a_device(tmp_path, transport):
    """The order is fixed at registration: records admitted between two pages (which change ``last_seen_at``) do not
    move a device across the cursor."""
    for ref in ("syn-2", "syn-3"):
        transport.add(ref)
    transport.faults["syn-3"].connect_failures = 1  # the newest device is first seen while the client pages
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        ids = [register(c, s)["device_id"] for _ in range(3)]
        wait_state(c, s, ids[0], "streaming")
        listed: list[str] = []
        cursor = None
        for ref in ("syn-1", "syn-2", "syn-3"):
            params: dict[str, Any] = {"limit": 1} | ({"cursor": cursor} if cursor else {})
            page = c.get("/api/v1/devices", params=params, headers=bearer(s)).json()
            listed += [d["device_id"] for d in page["items"]]
            cursor = page["page"]["next_cursor"]
            wait_state(c, s, ids[int(ref[-1]) - 1], "streaming", timeout=10)
            emit(c, transport, ref)  # this device is now the most recently seen
        assert cursor is None
        assert listed == ids[::-1]


def test_cursors_are_bound_to_the_client_and_expire(tmp_path, transport, monkeypatch):
    transport.add("syn-2")
    with device_client(tmp_path, transport) as c:
        a, b = enrol(c), enrol(c, "Second browser")
        register(c, a)
        register(c, a)
        cursor = c.get("/api/v1/devices", params={"limit": 1}, headers=bearer(a)).json()["page"]["next_cursor"]
        r = c.get("/api/v1/devices", params={"cursor": cursor}, headers=bearer(b))
        assert (r.status_code, code(r)) == (400, "cursor_invalid")
        tampered = cursor[:-2] + ("AA" if cursor[-2:] != "AA" else "BB")
        r = c.get("/api/v1/devices", params={"cursor": tampered}, headers=bearer(a))
        assert (r.status_code, code(r)) == (400, "cursor_invalid")
        r = c.get("/api/v1/devices", params={"cursor": "A" * 40}, headers=bearer(a))
        assert (r.status_code, code(r)) == (400, "cursor_invalid")
        devices = c.app.state.runtime.devices
        real = devices._utc
        monkeypatch.setattr(devices, "_utc", lambda: real() + __import__("datetime").timedelta(hours=25))
        r = c.get("/api/v1/devices", params={"cursor": cursor}, headers=bearer(a))
        assert (r.status_code, code(r)) == (410, "cursor_expired")


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 501}, {"cursor": "short"}, {"cursor": "a" * 129}])
def test_list_parameters_are_validated(tmp_path, transport, params):
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        r = c.get("/api/v1/devices", params=params, headers=bearer(s))
        assert (r.status_code, code(r)) == (422, "request_validation_failed")


@pytest.mark.parametrize("suffix", ["", "/status", "/capabilities", "/compatibility", "/live"])
def test_unknown_and_malformed_device_identifiers(tmp_path, transport, suffix):
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        r = c.get(f"/api/v1/devices/{DEVICE}{suffix}", headers=bearer(s))
        assert (r.status_code, code(r)) == (404, "device_not_found")
        r = c.get(f"/api/v1/devices/dev_UPPER{suffix}", headers=bearer(s))
        assert (r.status_code, code(r)) == (422, "request_validation_failed")


def test_a_restricted_credential_sees_only_its_devices_and_others_as_unknown(tmp_path, transport, monkeypatch):
    transport.add("syn-2")
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        mine = register(c, s)["device_id"]
        other = register(c, s)["device_id"]
        restrict(c, monkeypatch, ResourceAccess(devices=frozenset({mine})))
        assert [d["device_id"] for d in c.get("/api/v1/devices", headers=bearer(s)).json()["items"]] == [mine]
        assert c.get(f"/api/v1/devices/{mine}", headers=bearer(s)).status_code == 200
        for method, suffix in [
            ("GET", ""),
            ("PATCH", ""),
            ("POST", "/revocation"),
            ("POST", "/connection-attempts"),
            ("GET", "/status"),
            ("GET", "/capabilities"),
            ("GET", "/compatibility"),
            ("GET", "/live"),
        ]:
            r = c.request(method, f"/api/v1/devices/{other}{suffix}", json={"display_name": "x"}, headers=bearer(s))
            assert (r.status_code, code(r)) == (404, "device_not_found"), suffix
        # the other device is not disclosed as a nearby registered device either
        assert all(x["already_registered_device_id"] in (None, mine) for x in scan(c, s))
        assert c.app.state.runtime.devices.counters.get("access_refusals") >= 8
        assert state(c, s, mine)


# --------------------------------------------------------------------------------------------------- update
def test_renaming_normalises_and_clearing_works(tmp_path, transport):
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        d = register(c, s)
        path = f"/api/v1/devices/{d['device_id']}"
        r = c.patch(path, json={"display_name": "Cafe\u0301 \u2013 left"}, headers=bearer(s))
        assert r.status_code == 200
        assert r.json()["display_name"] == "Caf\u00e9 \u2013 left"  # NFC
        assert c.patch(path, json={"display_name": None}, headers=bearer(s)).json()["display_name"] is None
        for bad in ({"display_name": "a\u200bb"}, {"display_name": "x" * 65}, {}, {"display_name": "ok", "x": 1}):
            r = c.patch(path, json=bad, headers=bearer(s))
            assert (r.status_code, code(r)) == (422, "request_validation_failed"), bad


# ----------------------------------------------------------------------------------------------- revocation
def test_revocation_disconnects_persists_and_is_idempotent(tmp_path, transport):
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        d = register(c, s)
        dev = d["device_id"]
        wait_state(c, s, dev, "streaming")
        r = c.post(f"/api/v1/devices/{dev}/revocation", headers=bearer(s))
        assert r.status_code == 200
        assert (r.json()["revoked"], r.json()["connection_state"]) == (True, "disconnected")
        assert "syn-1" not in transport.active
        assert c.post(f"/api/v1/devices/{dev}/revocation", headers=bearer(s)).status_code == 200
        r = c.post(f"/api/v1/devices/{dev}/connection-attempts", headers=bearer(s))
        assert (r.status_code, code(r)) == (409, "device_revoked")
        candidate = scan(c, s)[0]
        assert candidate["already_registered_device_id"] == dev
        r = c.post("/api/v1/devices", json={"candidate_id": candidate["candidate_id"]}, headers=bearer(s))
        assert (r.status_code, code(r)) == (409, "device_revoked")
        # a revoked device can still be renamed and read
        assert c.patch(f"/api/v1/devices/{dev}", json={"display_name": "Old"}, headers=bearer(s)).status_code == 200
        connects = transport.connects
    with device_client(tmp_path, transport) as c:  # after a restart: still revoked, never connected
        s = enrol(c, scopes=ALL)
        got = c.get(f"/api/v1/devices/{dev}", headers=bearer(s)).json()
        assert (got["revoked"], got["connection_state"], got["display_name"]) == (True, "disconnected", "Old")
        time.sleep(0.2)
        assert transport.connects == connects


def test_a_failed_revocation_write_is_reported_and_never_claimed(tmp_path, transport, monkeypatch):
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        dev = register(c, s)["device_id"]
        wait_state(c, s, dev, "streaming")
        repo = c.app.state.runtime.devices.repo

        def broken(*a, **k):
            raise OSError("disk I/O error")

        monkeypatch.setattr(repo, "revoke", broken)
        r = c.post(f"/api/v1/devices/{dev}/revocation", headers=headers(s, KEY))
        assert (r.status_code, code(r)) == (503, "service_unavailable")
        assert r.json()["error"]["retryable"] is True
        assert r.headers["Retry-After"] == "5"
        monkeypatch.undo()
        got = c.get(f"/api/v1/devices/{dev}", headers=bearer(s)).json()
        assert got["revoked"] is False  # disconnected, not revoked
        # the failure recorded nothing for the key: the retry runs the revocation
        r = c.post(f"/api/v1/devices/{dev}/revocation", headers=headers(s, KEY))
        assert (r.status_code, r.json()["revoked"]) == (200, True)


# ---------------------------------------------------------------------------------------------- connection
def test_connection_requests_respect_the_gateway(tmp_path, transport, monkeypatch):
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        dev = register(c, s)["device_id"]
        wait_state(c, s, dev, "streaming")
        path = f"/api/v1/devices/{dev}/connection-attempts"
        r = c.post(path, headers=bearer(s))
        assert r.status_code == 202
        assert r.json() == {"device_id": dev, "accepted": False, "state": "streaming", "reason": "busy"}
        # link loss: the gateway's reconnect policy runs; a request does not bypass it
        transport.faults["syn-1"].connect_failures = 100
        on_loop(c, transport.active["syn-1"].drop_link)
        wait_state(c, s, dev, "reconnecting", "connecting")
        r = c.post(path, headers=bearer(s)).json()
        assert r["accepted"] is False
        assert r["reason"] in ("reconnect_scheduled", "busy")
        # the policy gives up; once the cooldown since the registration's attempt has passed, a manual request
        # starts a new attempt
        wait_state(c, s, dev, "disconnected", timeout=10)
        transport.faults["syn-1"].connect_failures = 0
        r = c.post(path, headers=bearer(s)).json()
        assert (r["accepted"], r["reason"]) == (False, "cooldown")
        devices = c.app.state.runtime.devices
        real = devices._mono
        monkeypatch.setattr(devices, "_mono", lambda: real() + 6)
        r = c.post(path, headers=bearer(s)).json()
        assert (r["accepted"], r["reason"]) == (True, None), r
        wait_state(c, s, dev, "streaming")


def test_the_manual_cooldown_limits_repeated_requests(tmp_path, transport):
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        dev = register(c, s)["device_id"]
        wait_state(c, s, dev, "streaming")
        devices = c.app.state.runtime.devices
        on_loop(c, transport.active["syn-1"].drop_link)
        transport.faults["syn-1"].connect_failures = 100
        wait_state(c, s, dev, "disconnected", timeout=10)
        # the registration's own attempt counts: a request within 5 s of it is deferred
        devices._last_manual[dev] = devices._mono()
        r = c.post(f"/api/v1/devices/{dev}/connection-attempts", headers=bearer(s)).json()
        assert (r["accepted"], r["reason"]) == (False, "cooldown")


# ------------------------------------------------------------------------------------- health and live views
def test_health_capabilities_and_compatibility_follow_the_as_built_hardware(tmp_path, transport):
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        dev = register(c, s)["device_id"]
        wait_state(c, s, dev, "streaming")
        emit(c, transport, "syn-1", 2)  # two windows: one status
        h = c.get(f"/api/v1/devices/{dev}/status", headers=bearer(s)).json()
        assert h["connection_state"] == "streaming"
        assert h["freshness"] == "current"
        assert h["battery_mv_uncalibrated"] is None  # no battery divider on the as-built board
        assert h["status"]["hardware"]["power"]["battery_state"] == "not_fitted"
        assert "battery_not_fitted" in h["status"]["hardware"]["power"]["interlock"]
        assert h["compatibility"]["hardware_line"] == "perfboard_p4_as_built"
        cap = c.get(f"/api/v1/devices/{dev}/capabilities", headers=bearer(s)).json()
        assert cap["negotiated"] is False
        assert cap["assessed_at"] is not None
        assert "battery_voltage" not in cap["supported_by_gateway"]
        assert "finger_eda" not in cap["declared"]
        assert {"inference", "device_status"} <= set(cap["record_types"])
        comp = c.get(f"/api/v1/devices/{dev}/compatibility", headers=bearer(s)).json()
        assert (comp["verdict"], comp["negotiated"], comp["data_origin"]) == ("compatible", False, "simulated")


def test_a_device_never_assessed_has_no_capabilities_or_compatibility(tmp_path, transport):
    transport.faults["syn-1"].connect_failures = 100
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        dev = register(c, s)["device_id"]
        cap = c.get(f"/api/v1/devices/{dev}/capabilities", headers=bearer(s)).json()
        assert (cap["declared"], cap["supported_by_gateway"], cap["record_types"], cap["assessed_at"]) == (
            [],
            {},
            [],
            None,
        )
        r = c.get(f"/api/v1/devices/{dev}/compatibility", headers=bearer(s))
        assert (r.status_code, code(r)) == (404, "not_found")
        h = c.get(f"/api/v1/devices/{dev}/status", headers=bearer(s)).json()
        assert (h["freshness"], h["status"], h["battery_mv_uncalibrated"], h["compatibility"]) == (
            "unavailable",
            None,
            None,
            None,
        )
        live = c.get(f"/api/v1/devices/{dev}/live", headers=bearer(s)).json()
        assert (live["session_id"], live["inference"], live["inference_freshness"]) == (None, None, "unavailable")
        assert (live["status"], live["status_freshness"], live["open_gap"]) == (None, "unavailable", None)


def test_the_live_snapshot_is_current_only_while_the_link_admits_the_same_boot(tmp_path, transport):
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        dev = register(c, s)["device_id"]
        wait_state(c, s, dev, "streaming")
        emit(c, transport, "syn-1", 2)
        live = c.get(f"/api/v1/devices/{dev}/live", headers=bearer(s)).json()
        assert (live["inference_freshness"], live["status_freshness"]) == ("current", "current")
        assert live["session_id"].startswith("ses_")
        assert live["inference"]["device_seq"] == 1
        assert live["inference_received_at"] is not None
        transport.faults["syn-1"].connect_failures = 100
        on_loop(c, transport.active["syn-1"].drop_link)
        wait_state(c, s, dev, "reconnecting", "connecting", "disconnected")
        live = c.get(f"/api/v1/devices/{dev}/live", headers=bearer(s)).json()
        assert (live["inference_freshness"], live["status_freshness"]) == ("stale", "stale")
        assert live["inference"]["device_seq"] == 1  # the value is kept, marked stale; never invented
    with device_client(tmp_path, transport) as c:  # a value only in the store is never current
        s = enrol(c)
        live = c.get(f"/api/v1/devices/{dev}/live", headers=bearer(s)).json()
        assert live["inference_freshness"] in ("stale", "unavailable")
        assert live["inference_freshness"] != "current"


def test_the_inference_value_expires_by_the_monotonic_clock(tmp_path, transport, monkeypatch):
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        dev = register(c, s)["device_id"]
        wait_state(c, s, dev, "streaming")
        emit(c, transport, "syn-1", 2)
        devices = c.app.state.runtime.devices
        real = devices._mono
        monkeypatch.setattr(devices, "_mono", lambda: real() + 16)  # beyond 3 x step_s (15 s)
        live = c.get(f"/api/v1/devices/{dev}/live", headers=bearer(s)).json()
        assert live["inference_freshness"] == "stale"
        assert live["status_freshness"] == "current"
        monkeypatch.setattr(devices, "_mono", lambda: real() + 21)
        assert c.get(f"/api/v1/devices/{dev}/live", headers=bearer(s)).json()["status_freshness"] == "stale"


def test_values_of_an_origin_the_credential_may_not_read_are_absent(tmp_path, transport, monkeypatch):
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        dev = register(c, s)["device_id"]
        wait_state(c, s, dev, "streaming")
        emit(c, transport, "syn-1", 2)
        restrict(c, monkeypatch, ResourceAccess(origins=frozenset({DataOrigin.DEVICE_LIVE})))
        live = c.get(f"/api/v1/devices/{dev}/live", headers=bearer(s)).json()
        assert (live["session_id"], live["inference"], live["status"]) == (None, None, None)
        assert (live["inference_freshness"], live["status_freshness"]) == ("unavailable", "unavailable")
        h = c.get(f"/api/v1/devices/{dev}/status", headers=bearer(s)).json()
        assert (h["status"], h["freshness"]) == (None, "unavailable")


def test_two_devices_never_mix_their_values(tmp_path, transport):
    transport.add("syn-2")
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        a = register(c, s)["device_id"]
        b = register(c, s)["device_id"]
        for d in (a, b):
            wait_state(c, s, d, "streaming")
        emit(c, transport, "syn-1", 3)
        emit(c, transport, "syn-2", 1)
        la = c.get(f"/api/v1/devices/{a}/live", headers=bearer(s)).json()
        lb = c.get(f"/api/v1/devices/{b}/live", headers=bearer(s)).json()
        assert la["session_id"] != lb["session_id"]
        seqs = {la["inference"]["device_seq"], lb["inference"]["device_seq"]}
        assert seqs == {2, 0}


# ------------------------------------------------------------------------------------------ storage states
def test_without_storage_the_registry_answers_503_not_retryable(transport):
    with device_client(None, transport) as c:
        s = enrol(c, scopes=ALL)
        for method, path in OPERATIONS[3:]:
            body = {"candidate_id": "cnd_" + "0" * 24} if path == "/api/v1/devices" and method == "POST" else None
            if method == "PATCH":
                body = {"display_name": None}
            r = c.request(method, path, json=body, headers=bearer(s))
            assert (r.status_code, code(r)) == (503, "service_unavailable"), path
            assert r.json()["error"]["retryable"] is False
        ready = {x["name"]: x for x in c.get("/health/ready").json()["components"]}
        assert ready["device_management"]["status"] == "disabled"


def test_a_failing_store_read_answers_503_retryable(tmp_path, transport, monkeypatch):
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        dev = register(c, s)["device_id"]
        repo = c.app.state.runtime.devices.repo

        def broken(*a, **k):
            raise OSError("disk I/O error")

        monkeypatch.setattr(repo, "get", broken)
        r = c.get(f"/api/v1/devices/{dev}", headers=bearer(s))
        assert (r.status_code, code(r)) == (503, "service_unavailable")
        assert r.json()["error"]["retryable"] is True
        assert r.headers["Retry-After"] == "5"
        assert "disk I/O" not in r.text


# ---------------------------------------------------------------------------------------- limits, shutdown
def test_device_writes_are_rate_limited(tmp_path, transport):
    with device_client(tmp_path, transport, strict_limits=True) as c:
        s = enrol(c)
        codes = [
            c.post(f"/api/v1/devices/{DEVICE}/connection-attempts", headers=bearer(s)).status_code for _ in range(8)
        ]
        assert codes[0] == 404
        assert 429 in codes
        r = c.post(f"/api/v1/devices/{DEVICE}/connection-attempts", headers=bearer(s))
        assert r.status_code == 429
        assert "Retry-After" in r.headers


def test_shutdown_closes_connections_and_reports_nothing_unfinished(tmp_path, transport):
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        dev = register(c, s)["device_id"]
        wait_state(c, s, dev, "streaming")
        runtime = c.app.state.runtime
    assert runtime.shutdown_completed is True
    assert runtime.unfinished_at_shutdown == []
    assert transport.active == {}
    assert runtime.devices.readiness()[2] == "stopping"


def test_a_physical_transport_is_refused_at_start(tmp_path):
    from auralis_backend.ble.compatibility import TransportKind  # noqa: PLC0415
    from auralis_backend.gateway.service import GatewayRefusedError  # noqa: PLC0415

    class Physical(AdvertisingTransport):
        @property
        def kind(self) -> TransportKind:
            return TransportKind.PHYSICAL_BLE

    with pytest.raises(GatewayRefusedError, match="not authorised"), device_client(tmp_path, Physical()):
        pass


# --------------------------------------------------------------------------------------------- concurrency
def _principal(client_id: str = "cli_" + "c" * 24):
    from datetime import UTC, datetime, timedelta  # noqa: PLC0415

    from auralis_backend.auth.credentials import Scope  # noqa: PLC0415
    from auralis_backend.auth.policy import LOCAL_OPERATOR_ACCESS, Principal  # noqa: PLC0415

    return Principal(
        client_id,
        frozenset({Scope.READ, Scope.WRITE, Scope.ADMIN}),
        "http://127.0.0.1:5173",
        LOCAL_OPERATOR_ACCESS,
        datetime.now(UTC) + timedelta(minutes=15),
    )


def test_concurrent_duplicates_with_one_key_have_one_effect(tmp_path, transport):
    import asyncio  # noqa: PLC0415

    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        candidate = scan(c, s)[0]["candidate_id"]
        devices = c.app.state.runtime.devices
        who = _principal()

        async def both():
            return await asyncio.gather(
                *(devices.register(who, candidate, "Wrist", KEY) for _ in range(5)), return_exceptions=True
            )

        outcomes = on_loop(c, both)
        assert all(not isinstance(o, BaseException) for o in outcomes), outcomes
        assert {o.status_code for o in outcomes} == {201}
        assert len({o.device.device_id for o in outcomes}) == 1
        assert len(c.get("/api/v1/devices", headers=bearer(s)).json()["items"]) == 1
        assert devices.counters.get("registrations") == 1
        assert devices.counters.get("idempotency_replays") == 4


def test_a_revocation_racing_a_connection_request_leaves_the_device_revoked_and_unconnected(tmp_path, transport):
    import asyncio  # noqa: PLC0415

    from auralis_backend.devices.service import DeviceError  # noqa: PLC0415

    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        dev = register(c, s)["device_id"]
        wait_state(c, s, dev, "streaming")
        transport.faults["syn-1"].connect_failures = 100
        on_loop(c, transport.active["syn-1"].drop_link)
        wait_state(c, s, dev, "disconnected", timeout=10)
        transport.faults["syn-1"].connect_failures = 0
        devices = c.app.state.runtime.devices
        devices._last_manual.clear()
        who = _principal()

        async def race():
            return await asyncio.gather(
                devices.request_connection(who, dev), devices.revoke(who, dev, None), return_exceptions=True
            )

        attempt, revoked = on_loop(c, race)
        assert not isinstance(revoked, BaseException)
        assert revoked.device.revoked is True
        assert isinstance(attempt, DeviceError) or attempt.accepted in (True, False)
        time.sleep(0.3)
        got = c.get(f"/api/v1/devices/{dev}", headers=bearer(s)).json()
        assert got["revoked"] is True
        assert got["connection_state"] == "disconnected"
        assert "syn-1" not in transport.active


# ------------------------------------------------------------------------------------------- bounded state
def test_the_registry_is_bounded(tmp_path, transport, monkeypatch):
    from auralis_backend.persistence import devices as repository  # noqa: PLC0415

    transport.add("syn-2")
    monkeypatch.setattr(repository, "MAX_REGISTERED_DEVICES", 1)
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        register(c, s)
        candidate = next(x for x in scan(c, s) if x["already_registered_device_id"] is None)
        r = c.post("/api/v1/devices", json={"candidate_id": candidate["candidate_id"]}, headers=bearer(s))
        assert (r.status_code, code(r)) == (409, "conflict")
        assert len(c.get("/api/v1/devices", headers=bearer(s)).json()["items"]) == 1


def test_the_gateway_device_limit_is_reported_not_bypassed(tmp_path, transport):
    from _devices import FAST  # noqa: PLC0415
    from auralis_backend.gateway.service import GatewayConfig  # noqa: PLC0415

    transport.add("syn-2")
    one = GatewayConfig(tick_interval_s=0.05, connect_timeout_s=0.5, reconnect=FAST, max_devices=1)
    with device_client(tmp_path, transport, gateway_config=one) as c:
        s = enrol(c)
        first = register(c, s)["device_id"]
        wait_state(c, s, first, "streaming")
        second = register(c, s)  # registered; its first connection is refused by the gateway's limit
        assert (second["connection_state"], second["revoked"]) == ("disconnected", False)
        c.app.state.runtime.devices._last_manual.clear()
        r = c.post(f"/api/v1/devices/{second['device_id']}/connection-attempts", headers=bearer(s))
        assert (r.status_code, code(r)) == (409, "conflict")
        assert "maximum" in r.json()["error"]["message"]
        assert "syn-2" not in transport.active


def test_the_gateway_itself_refuses_a_revoked_device(tmp_path, transport):
    from auralis_backend.gateway.service import GatewayRefusedError  # noqa: PLC0415

    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        dev = register(c, s)["device_id"]
        assert c.post(f"/api/v1/devices/{dev}/revocation", headers=bearer(s)).status_code == 200
        gateway = c.app.state.runtime.devices.gateway
        with pytest.raises(GatewayRefusedError) as e:
            on_loop(c, gateway.add_device, "syn-1")
        assert e.value.code == "device_revoked"
        assert "syn-1" not in gateway.workers


def test_a_tracker_overflow_falls_back_to_stale_values_until_new_records(tmp_path, transport, monkeypatch):
    from auralis_backend.devices import live  # noqa: PLC0415

    monkeypatch.setattr(live, "SUBSCRIPTION_CAPACITY", 1)
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        dev = register(c, s)["device_id"]
        wait_state(c, s, dev, "streaming")
        tracker = c.app.state.runtime.devices.tracker
        for _ in range(5):
            emit(c, transport, "syn-1", 6)
            if tracker.overflows:
                break
        assert tracker.overflows >= 1
        on_loop(c, tracker.forget_all)  # the state right after an overflow, whatever arrived since
        live_view = c.get(f"/api/v1/devices/{dev}/live", headers=bearer(s)).json()
        assert live_view["inference_freshness"] == "stale"  # from the store: never current
        assert live_view["inference"] is not None


def test_a_new_session_never_shows_the_previous_sessions_values(tmp_path, transport):
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        dev = register(c, s)["device_id"]
        wait_state(c, s, dev, "streaming")
        emit(c, transport, "syn-1", 2)
        before = c.get(f"/api/v1/devices/{dev}/live", headers=bearer(s)).json()
        assert before["inference_freshness"] == "current"
        # the device restarts (a new boot): the reconnection belongs to a new recording session
        wearable = transport.wearables["syn-1"]
        wearable.info = dataclasses.replace(wearable.info, boot_id=0xB0071D02)
        on_loop(c, transport.active["syn-1"].drop_link)
        wait_for(
            lambda: (
                c.get(f"/api/v1/devices/{dev}/live", headers=bearer(s)).json()["session_id"]
                not in (None, before["session_id"])
            )
        )
        wait_state(c, s, dev, "streaming")
        after = c.get(f"/api/v1/devices/{dev}/live", headers=bearer(s)).json()
        assert (after["inference"], after["inference_freshness"]) == (None, "unavailable")
        emit(c, transport, "syn-1")
        after = c.get(f"/api/v1/devices/{dev}/live", headers=bearer(s)).json()
        assert after["inference_freshness"] == "current"
        assert after["session_id"] != before["session_id"]


# ------------------------------------------------------------------------------- less common device states
def test_a_device_that_later_declares_an_incompatible_configuration(tmp_path, transport, monkeypatch):
    """A new boot declaring an unsupported protocol minor: the link ends incompatible; the capabilities still describe
    the last compatible declaration with the time it was assessed; a connection the gateway refuses is a conflict."""
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        dev = register(c, s)["device_id"]
        wait_state(c, s, dev, "streaming")
        first = c.get(f"/api/v1/devices/{dev}/capabilities", headers=bearer(s)).json()
        wearable = transport.wearables["syn-1"]
        wearable.info = dataclasses.replace(wearable.info, minor=9, boot_id=0xB0071D09)
        on_loop(c, transport.active["syn-1"].drop_link)
        wait_state(c, s, dev, "incompatible", timeout=10)
        # the gateway discards a connection's state when it ends; the report is read from the store once committed
        wait_for(
            lambda: (
                c.get(f"/api/v1/devices/{dev}/compatibility", headers=bearer(s)).json().get("verdict") == "incompatible"
            )
        )
        cap = c.get(f"/api/v1/devices/{dev}/capabilities", headers=bearer(s)).json()
        assert cap["declared"] == first["declared"]
        assert cap["assessed_at"] == first["assessed_at"]  # the compatible assessment, not the refused one
        devices = c.app.state.runtime.devices
        devices._last_manual.clear()
        gateway = devices.gateway

        async def refuse(peer_ref, code="device_limit_reached", **_):
            raise GatewayRefusedError(code, "refused")

        monkeypatch.setattr(gateway, "add_device", refuse)
        r = c.post(f"/api/v1/devices/{dev}/connection-attempts", headers=bearer(s))
        assert (r.status_code, code(r)) == (409, "conflict")

        async def revoked(peer_ref, **_):
            raise GatewayRefusedError("device_revoked", "revoked meanwhile")

        monkeypatch.setattr(gateway, "add_device", revoked)  # a revocation committed by another request meanwhile
        r = c.post(f"/api/v1/devices/{dev}/connection-attempts", headers=bearer(s))
        assert (r.status_code, code(r)) == (409, "device_revoked")


def test_without_a_transport_devices_stay_readable_but_cannot_connect(tmp_path, transport):
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        dev = register(c, s)["device_id"]
        wait_state(c, s, dev, "streaming")
    with device_client(tmp_path, None) as c:  # as under serve: no transport is injected
        s = enrol(c)
        assert state(c, s, dev) == "disconnected"
        cap = c.get(f"/api/v1/devices/{dev}/capabilities", headers=bearer(s)).json()
        assert cap["declared"]
        assert cap["assessed_at"] is not None
        r = c.post(f"/api/v1/devices/{dev}/connection-attempts", headers=bearer(s))
        assert (r.status_code, code(r)) == (409, "conflict")
        r = c.post("/api/v1/discovery/scans", json={"duration_s": 1}, headers=bearer(s))
        assert (r.status_code, code(r)) == (409, "conflict")
        live = c.get(f"/api/v1/devices/{dev}/live", headers=bearer(s)).json()
        assert live["inference_freshness"] != "current"


def test_an_open_store_is_required_for_the_registry(tmp_path, transport):
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        devices = c.app.state.runtime.devices
        repo, devices.repo = devices.repo, None  # as while the store is unavailable
        try:
            r = c.get("/api/v1/devices", headers=bearer(s))
            assert (r.status_code, code(r)) == (503, "service_unavailable")
            assert r.json()["error"]["retryable"] is True
        finally:
            devices.repo = repo


def test_a_late_older_window_never_replaces_a_newer_one(tmp_path, transport):
    with device_client(tmp_path, transport) as c:
        s = enrol(c)
        dev = register(c, s)["device_id"]
        wait_state(c, s, dev, "streaming")
        runtime = c.app.state.runtime
        sub = on_loop(c, runtime.telemetry.ingestion.bus.subscribe, 64)
        emit(c, transport, "syn-1", 2)
        items = []
        while sub.pending():
            items.append(on_loop(c, sub.get))
        windows = [i for i in items if getattr(i.record, "window", None) is not None]
        assert [w.record.window.device_seq for w in windows] == [0, 1]
        tracker = runtime.devices.tracker
        on_loop(c, tracker.observe, windows[0])  # a re-delivery of the older window after the newer one
        live = c.get(f"/api/v1/devices/{dev}/live", headers=bearer(s)).json()
        assert live["inference"]["device_seq"] == 1
