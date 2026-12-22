"""The ``reauthorisation_required`` response field of ``RegisteredDevice`` and ``DiscoveredCandidate``
(devices/service.py ``needs_reauthorisation``, ``view`` and ``discovery_state``; application-api-contract.md section
1.2 "Restore and device trust").

The value is derived from the registry's existing ``reauthorisation_required_at`` column and never stored on its own:
true only for an unrevoked registration that a backup restore marked for renewed trust and that the caller may see;
false for ordinary, disconnected, reauthorised and revoked registrations and for unregistered candidates. It is a
presentation hint: the connection refusal (409) is enforced independently, revocation stays authoritative, and the
field is refused in requests. Everything is synthetic: the scripted transport, golden-vector wearables and an
encrypted temporary store.
"""

from __future__ import annotations

import json
import re
import threading
from datetime import UTC, datetime
from typing import Any

import jsonschema
import pytest
from sqlalchemy import func, select

import _wire as W
from _devices import KEY, OTHER_KEY, bearer, device_client, enrol, headers, register, restrict, scan, wait_state
from auralis_backend.auth.policy import ResourceAccess
from auralis_backend.ble.compatibility import TransportKind
from auralis_backend.contracts.device_models import DiscoveredCandidate
from auralis_backend.devices.service import needs_reauthorisation
from auralis_backend.domain.identity import RegisteredDevice
from auralis_backend.persistence.devices import DeviceRow
from auralis_backend.persistence.schema import devices, recording_sessions, records
from test_device_restore import (
    ALL,
    REAUTHORISE,
    backup,
    connect,
    offline,
    refusal,
    registered_and_streamed,
    reregister,
    restore,
    transport,  # noqa: F401 - the shared two-wearable fixture
)

FIELD = "reauthorisation_required"
SCHEMAS = W.REPO / "software" / "backend" / "contracts" / "schemas"
GUIDE = W.REPO / "documentation" / "system-architecture" / "frontend-device-integration.md"


def device(c, s, dev: str) -> dict[str, Any]:
    r = c.get(f"/api/v1/devices/{dev}", headers=bearer(s))
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


def listed(c, s) -> dict[str, dict[str, Any]]:
    return {d["device_id"]: d for d in c.get("/api/v1/devices", headers=bearer(s)).json()["items"]}


def candidate_of(c, s, dev: str) -> dict[str, Any]:
    (candidate,) = [x for x in scan(c, s) if x["already_registered_device_id"] == dev]
    return candidate


def stored_counts(tmp_path) -> tuple[int, int]:
    store = offline(tmp_path)
    try:
        with store.transaction() as conn:
            n_records = conn.execute(select(func.count()).select_from(records)).scalar_one()
            n_sessions = conn.execute(select(func.count()).select_from(recording_sessions)).scalar_one()
            return int(n_records), int(n_sessions)
    finally:
        store.close()


def restored(tmp_path, transport, capsys) -> str:  # noqa: F811 - the fixture value, not the fixture
    """A streamed device whose registration a restore brought back (marked for renewed trust)."""
    dev = registered_and_streamed(tmp_path, transport)
    restore(tmp_path, capsys, backup(tmp_path, capsys))
    return dev


# --------------------------------------------------------------------------------------------- derivation
def row(*, marked: bool, revoked: bool) -> DeviceRow:
    at = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
    return DeviceRow(
        pk=1,
        device_id="dev_" + "a" * 26,
        transport_kind=TransportKind.SIMULATED,
        peer_ref="syn-1",
        display_name=None,
        registered_at=at,
        last_seen_at=None,
        revoked_at=at if revoked else None,
        last_identity=None,
        reauthorisation_required_at=at if marked else None,
    )


@pytest.mark.parametrize(
    ("marked", "revoked", "expected"),
    [(False, False, False), (True, False, True), (True, True, False), (False, True, False)],
)
def test_the_value_is_the_restore_mark_of_an_unrevoked_registration(marked, revoked, expected):
    assert needs_reauthorisation(row(marked=marked, revoked=revoked)) is expected


# ---------------------------------------------------------------------------------------- ordinary states
def test_a_fresh_registration_reports_false_everywhere(tmp_path, transport):  # noqa: F811
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        created = register(c, s, name="Wrist", key=KEY)
        dev = created["device_id"]
        assert created[FIELD] is False
        wait_state(c, s, dev, "streaming")
        assert device(c, s, dev)[FIELD] is False
        assert listed(c, s)[dev][FIELD] is False
        r = c.patch(f"/api/v1/devices/{dev}", json={"display_name": "Left"}, headers=bearer(s))
        assert (r.status_code, r.json()[FIELD]) == (200, False)
        assert candidate_of(c, s, dev)[FIELD] is False
        free = [x for x in scan(c, s) if x["already_registered_device_id"] is None]
        assert free
        assert all(x[FIELD] is False for x in free)  # an unregistered candidate never requires reauthorisation


def test_a_disconnected_registration_reports_false(tmp_path, transport):  # noqa: F811
    from _devices import on_loop  # noqa: PLC0415

    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        dev = register(c, s)["device_id"]
        wait_state(c, s, dev, "streaming")
        transport.faults["syn-1"].connect_failures = 100
        on_loop(c, transport.active["syn-1"].drop_link)
        wait_state(c, s, dev, "disconnected", timeout=10)
        got = device(c, s, dev)
        assert (got["connection_state"], got[FIELD], got["revoked"]) == ("disconnected", False, False)


def test_a_restart_without_a_restore_keeps_false(tmp_path, transport):  # noqa: F811
    dev = registered_and_streamed(tmp_path, transport)
    for _ in range(2):
        with device_client(tmp_path, transport) as c:
            s = enrol(c, scopes=ALL)
            assert device(c, s, dev)[FIELD] is False
            assert listed(c, s)[dev][FIELD] is False
            assert candidate_of(c, s, dev)[FIELD] is False


# ------------------------------------------------------------------------------------------- restore
def test_a_restored_registration_reports_true_and_stays_refused(tmp_path, transport, capsys):  # noqa: F811
    dev = restored(tmp_path, transport, capsys)
    for _ in range(2):  # survives restarts
        with device_client(tmp_path, transport) as c:
            s = enrol(c, scopes=ALL)
            got = device(c, s, dev)
            assert (got[FIELD], got["revoked"], got["connection_state"]) == (True, False, "disconnected")
            assert got["last_compatibility"] is None or got["last_compatibility"]["physical_verification"] == (
                "not_verified"
            )  # the hint never implies verified pairing
            assert listed(c, s)[dev][FIELD] is True
            assert candidate_of(c, s, dev)[FIELD] is True
            assert refusal(connect(c, s, dev)) == (409, "conflict", REAUTHORISE)  # enforced independently
            r = c.patch(f"/api/v1/devices/{dev}", json={"display_name": "Renamed"}, headers=bearer(s))
            assert (r.status_code, r.json()[FIELD]) == (200, True)  # a rename is not a reauthorisation


def test_reauthorising_the_same_device_clears_it_and_keeps_identity_and_history(
    tmp_path,
    transport,  # noqa: F811
    capsys,
):
    dev = registered_and_streamed(tmp_path, transport)
    before = stored_counts(tmp_path)
    assert before[0] > 0
    assert before[1] > 0
    restore(tmp_path, capsys, backup(tmp_path, capsys))
    assert stored_counts(tmp_path) == before
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        r = reregister(c, s, dev, key=KEY)
        assert (r.status_code, r.json()["device_id"], r.json()[FIELD]) == (201, dev, False)
        assert device(c, s, dev)[FIELD] is False
        assert listed(c, s)[dev][FIELD] is False
        assert candidate_of(c, s, dev)[FIELD] is False
        wait_state(c, s, dev, "streaming")
    n_records, n_sessions = stored_counts(tmp_path)
    assert n_records >= before[0]
    assert n_sessions >= before[1]
    with device_client(tmp_path, transport) as c:  # after a restart
        s = enrol(c, scopes=ALL)
        assert device(c, s, dev)[FIELD] is False
        assert connect(c, s, dev).status_code == 202


def test_a_registration_revoked_before_the_backup_reports_false_and_revoked(
    tmp_path,
    transport,  # noqa: F811
    capsys,
):
    dev = registered_and_streamed(tmp_path, transport)
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        r = c.post(f"/api/v1/devices/{dev}/revocation", headers=bearer(s))
        assert (r.json()["revoked"], r.json()[FIELD]) == (True, False)
    restore(tmp_path, capsys, backup(tmp_path, capsys))
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        got = device(c, s, dev)
        assert (got["revoked"], got[FIELD]) == (True, False)
        assert candidate_of(c, s, dev)[FIELD] is False
        assert reregister(c, s, dev).json()["error"]["code"] == "device_revoked"  # never offered the recovery path


def test_revoking_a_restored_registration_reports_false_and_stays_revoked(
    tmp_path,
    transport,  # noqa: F811
    capsys,
):
    """The stored mark stays on the revoked row; revocation wins in every representation and after a restart."""
    dev = restored(tmp_path, transport, capsys)
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        r = c.post(f"/api/v1/devices/{dev}/revocation", headers=headers(s, KEY))
        assert (r.status_code, r.json()["revoked"], r.json()[FIELD]) == (200, True, False)
        again = c.post(f"/api/v1/devices/{dev}/revocation", headers=headers(s, KEY))  # replay
        assert (again.status_code, again.json()["revoked"], again.json()[FIELD]) == (200, True, False)
        assert listed(c, s)[dev][FIELD] is False
        assert candidate_of(c, s, dev)[FIELD] is False
    store = offline(tmp_path)
    try:
        with store.transaction() as conn:
            stored = conn.execute(select(devices).where(devices.c.device_id == dev)).one()
            assert stored.revoked_at is not None
            assert stored.reauthorisation_required_at is not None  # derived, not a second source of truth
    finally:
        store.close()
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        assert (device(c, s, dev)["revoked"], device(c, s, dev)[FIELD]) == (True, False)
        assert reregister(c, s, dev).json()["error"]["code"] == "device_revoked"


# ---------------------------------------------------------------------------------------- idempotency
def test_replays_answer_the_current_value_before_and_after_reauthorisation(
    tmp_path,
    transport,  # noqa: F811
    capsys,
):
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        body = {"candidate_id": scan(c, s)[0]["candidate_id"]}
        first = c.post("/api/v1/devices", json=body, headers=headers(s, KEY))
        dev = first.json()["device_id"]
        assert (first.status_code, first.json()[FIELD]) == (201, False)
        replay = c.post("/api/v1/devices", json=body, headers=headers(s, KEY))
        assert (replay.status_code, replay.json()["device_id"], replay.json()[FIELD]) == (201, dev, False)
    restore(tmp_path, capsys, backup(tmp_path, capsys))
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        assert device(c, s, dev)[FIELD] is True
        # the backup's key record was dropped: the key starts a new request, which reauthorises
        candidate = candidate_of(c, s, dev)
        assert candidate[FIELD] is True
        body = {"candidate_id": candidate["candidate_id"]}
        r = c.post("/api/v1/devices", json=body, headers=headers(s, OTHER_KEY))
        assert (r.status_code, r.json()["device_id"], r.json()[FIELD]) == (201, dev, False)
        again = c.post("/api/v1/devices", json=body, headers=headers(s, OTHER_KEY))
        assert (again.status_code, again.json()["device_id"], again.json()[FIELD]) == (201, dev, False)
        # a replay after a later revocation answers the first status with the current representation
        assert c.post(f"/api/v1/devices/{dev}/revocation", headers=bearer(s)).status_code == 200
        late = c.post("/api/v1/devices", json=body, headers=headers(s, OTHER_KEY))
        assert (late.status_code, late.json()["revoked"], late.json()[FIELD]) == (201, True, False)


# ---------------------------------------------------------------------------------------- visibility
def test_a_restricted_principal_never_learns_of_an_inaccessible_mark(
    tmp_path,
    transport,  # noqa: F811
    capsys,
    monkeypatch,
):
    dev = restored(tmp_path, transport, capsys)
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        restrict(c, monkeypatch, ResourceAccess(devices=frozenset()))
        cands = scan(c, s)
        assert all(x["already_registered_device_id"] is None for x in cands)
        assert all(x[FIELD] is False for x in cands)  # the marked peer is not disclosed, nor its mark
        assert dev not in listed(c, s)
        assert c.get(f"/api/v1/devices/{dev}", headers=bearer(s)).status_code == 404
        restrict(c, monkeypatch, ResourceAccess(devices=frozenset({dev})))
        assert candidate_of(c, s, dev)[FIELD] is True
        assert device(c, s, dev)[FIELD] is True


# ---------------------------------------------------------------------------------------- response-only
@pytest.mark.parametrize("value", [True, False])
def test_clients_cannot_supply_the_field(tmp_path, transport, value):  # noqa: F811
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        candidate = scan(c, s)[0]
        r = c.post("/api/v1/devices", json={"candidate_id": candidate["candidate_id"], FIELD: value}, headers=bearer(s))
        assert (r.status_code, r.json()["error"]["code"]) == (422, "request_validation_failed")
        assert c.get("/api/v1/devices", headers=bearer(s)).json()["items"] == []  # nothing was registered
        dev = register(c, s)["device_id"]
        r = c.patch(f"/api/v1/devices/{dev}", json={"display_name": "x", FIELD: value}, headers=bearer(s))
        assert (r.status_code, r.json()["error"]["code"]) == (422, "request_validation_failed")
        assert device(c, s, dev)[FIELD] is False


# ---------------------------------------------------------------------------------------- concurrency
def test_concurrent_reauthorisation_reads_and_revocation_converge(tmp_path, transport, capsys):  # noqa: F811
    """Two re-registrations race with readers and a revocation: exactly one reauthorises, no reader sees the mark
    return once it has seen it cleared, and the revocation leaves false."""
    dev = restored(tmp_path, transport, capsys)
    with device_client(tmp_path, transport) as c:
        s = enrol(c, scopes=ALL)
        candidate = candidate_of(c, s, dev)
        body = {"candidate_id": candidate["candidate_id"]}
        start = threading.Barrier(4)
        answers: list[Any] = []
        seen: list[list[bool]] = [[], []]

        def registrar() -> None:
            start.wait()
            answers.append(c.post("/api/v1/devices", json=body, headers=bearer(s)))

        def reader(i: int) -> None:
            start.wait()
            for _ in range(15):
                seen[i].append(device(c, s, dev)[FIELD])

        threads = [threading.Thread(target=registrar) for _ in range(2)]
        threads += [threading.Thread(target=reader, args=(i,)) for i in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        statuses = sorted(a.status_code for a in answers)
        assert statuses == [201, 409], [a.text for a in answers]
        assert [a.json()[FIELD] for a in answers if a.status_code == 201] == [False]
        for values in seen:
            if False in values:
                assert True not in values[values.index(False) :]  # never back to true
        assert device(c, s, dev)[FIELD] is False
        revoke = threading.Thread(
            target=lambda: answers.append(c.post(f"/api/v1/devices/{dev}/revocation", headers=bearer(s)))
        )
        revoke.start()
        renamed = c.patch(f"/api/v1/devices/{dev}", json={"display_name": "Racing"}, headers=bearer(s))
        revoke.join(30)
        assert renamed.json()[FIELD] is False
        final = device(c, s, dev)
        assert (final["revoked"], final[FIELD]) == (True, False)


# ----------------------------------------------------------------------------------------- contracts
def schema(name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((SCHEMAS / f"{name}.schema.json").read_text(encoding="utf-8"))
    return loaded


def test_the_schemas_publish_a_required_response_boolean():
    registered = schema("RegisteredDevice")
    assert registered["additionalProperties"] is False
    assert registered["properties"][FIELD]["type"] == "boolean"
    assert FIELD in registered["required"]
    cand = schema("DiscoveryState")["$defs"]["DiscoveredCandidate"]
    assert cand["additionalProperties"] is False
    assert cand["properties"][FIELD]["type"] == "boolean"
    assert FIELD in cand["required"]
    for request in ("DeviceRegistration", "DeviceUpdate"):
        path = SCHEMAS / f"{request}.schema.json"
        if path.exists():
            body = json.loads(path.read_text(encoding="utf-8"))
            assert FIELD not in body.get("properties", {})
            assert body["additionalProperties"] is False
    # the models agree with the published schemas
    assert RegisteredDevice.model_fields[FIELD].is_required()
    assert DiscoveredCandidate.model_fields[FIELD].is_required()


def guide_examples() -> dict[str, Any]:
    text = GUIDE.read_text(encoding="utf-8")
    found = re.findall(r"<!-- reauthorisation-example: ([a-z-]+) -->\s*```json\n(.*?)\n```", text, re.S)
    return {name: json.loads(body) for name, body in found}


EXPECTED = {
    "normal-device": ("RegisteredDevice", False, False),
    "disconnected-device": ("RegisteredDevice", False, False),
    "restored-device": ("RegisteredDevice", True, False),
    "reauthorised-device": ("RegisteredDevice", False, False),
    "revoked-device": ("RegisteredDevice", False, True),
    "discovery-candidate": ("DiscoveryState", True, None),
}


def test_the_frontend_examples_validate_and_show_the_documented_values():
    examples = guide_examples()
    assert set(examples) == set(EXPECTED)
    for name, (schema_name, required, revoked) in EXPECTED.items():
        doc = examples[name]
        jsonschema.Draft202012Validator(schema(schema_name)).validate(doc)
        if schema_name == "RegisteredDevice":
            assert (doc[FIELD], doc["revoked"]) == (required, revoked), name
            if name == "disconnected-device":
                assert doc["connection_state"] == "disconnected"
        else:
            flags = {c["already_registered_device_id"]: c[FIELD] for c in doc["candidates"]}
            assert None in flags
            assert flags[None] is False  # an unregistered candidate
            assert True in flags.values()
            marked = [d for d, v in flags.items() if v]
            assert all(d is not None for d in marked)
    assert examples["restored-device"]["device_id"] == examples["reauthorised-device"]["device_id"]
