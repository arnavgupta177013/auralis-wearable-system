"""Machine-readable contracts: generated files are current, planned operations are never served, examples conform."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as SchemaError

from _auth import auth_client, bearer, enrol
from auralis_backend.api.errors import STATUS_CODES
from auralis_backend.app import create_app
from auralis_backend.auth.policy import OPERATION_POLICIES
from auralis_backend.contracts import realtime as RT
from auralis_backend.contracts.api_models import EMITTED_ERROR_CODES, ErrorCode
from auralis_backend.contracts.generate import ERROR_STATUS, documents, write_contracts
from auralis_backend.contracts.planned_api import build_planned_app
from auralis_backend.settings import Settings

CONTRACTS = Path(__file__).resolve().parents[1] / "contracts"
DOCS = documents()


def load(rel: str) -> dict[str, Any]:
    return json.loads((CONTRACTS / rel).read_text(encoding="utf-8"))


def test_committed_contracts_equal_the_generated_ones():
    """Regenerate with: python -m auralis_backend export-contracts"""
    assert write_contracts(CONTRACTS, check=True) == []


def test_generation_is_deterministic():
    assert documents() == DOCS


def test_the_generator_writes_what_differs_and_removes_what_is_stale(tmp_path):
    assert write_contracts(tmp_path) == sorted(DOCS)
    assert write_contracts(tmp_path, check=True) == []
    changed, missing = tmp_path / "schemas/TrendBucket.schema.json", tmp_path / "openapi/implemented-v1.json"
    stale = tmp_path / "schemas/Removed.schema.json"
    changed.write_text("{}", encoding="utf-8")
    missing.unlink()
    stale.write_text("{}", encoding="utf-8")
    differing = {p.relative_to(tmp_path).as_posix() for p in (changed, missing, stale)}

    assert set(write_contracts(tmp_path, check=True)) == differing
    assert changed.read_text(encoding="utf-8") == "{}"
    assert stale.exists()
    assert not missing.exists()

    assert set(write_contracts(tmp_path)) == differing
    written = {p.relative_to(tmp_path).as_posix(): p.read_text(encoding="utf-8") for p in tmp_path.rglob("*.*")}
    assert written == DOCS


# --------------------------------------------------------------------------------------- implemented vs planned
def test_implemented_document_contains_only_the_served_operations():
    doc = load("openapi/implemented-v1.json")
    assert set(doc["paths"]) == {
        "/health/live",
        "/health/ready",
        "/api/v1/auth/enrolment-codes",
        "/api/v1/auth/enrolment",
        "/api/v1/auth/session/refresh",
        "/api/v1/auth/session/logout",
        "/api/v1/auth/clients",
        "/api/v1/auth/clients/{client_id}/revocation",
        "/api/v1/identity",
        "/api/v1/realtime/tickets",
        "/api/v1/features",
        "/api/v1/discovery",
        "/api/v1/discovery/scans",
        "/api/v1/devices",
        "/api/v1/devices/{device_id}",
        "/api/v1/devices/{device_id}/revocation",
        "/api/v1/devices/{device_id}/connection-attempts",
        "/api/v1/devices/{device_id}/disconnection",
        "/api/v1/bench/usb/ports",
        "/api/v1/bench/usb/port",
        "/api/v1/bench/usb/raw",
        "/api/v1/devices/{device_id}/status",
        "/api/v1/devices/{device_id}/capabilities",
        "/api/v1/devices/{device_id}/compatibility",
        "/api/v1/devices/{device_id}/live",
        "/api/v1/sessions",
        "/api/v1/sessions/{session_id}",
        "/api/v1/sessions/{session_id}/inferences",
        "/api/v1/sessions/{session_id}/device-status",
        "/api/v1/sessions/{session_id}/events",
        "/api/v1/sessions/{session_id}/gaps",
        "/api/v1/sessions/{session_id}/annotations",
        "/api/v1/sessions/{session_id}/analytics",
        "/api/v1/analytics/trends",
        "/api/v1/privacy",
        "/api/v1/privacy/retention",
        "/api/v1/consents",
        "/api/v1/consents/{purpose}/withdrawal",
    }
    assert doc["x-implementation-status"] == "implemented"
    assert set(doc["components"]["securitySchemes"]) == {"localBearer", "refreshCookie"}
    for path, ops in doc["paths"].items():
        for o in ops.values():
            if path.startswith("/api/"):
                assert o["x-implementation-status"] == "implemented"
                policy = OPERATION_POLICIES[o["operationId"]]
                assert o["x-authentication"] == policy.authentication.value
                assert o.get("x-required-scope") == (policy.scope.value if policy.scope else None)


def test_every_planned_operation_is_marked_and_scoped():
    doc = load("openapi/planned-v1.json")
    ops = [(p, m, o) for p, d in doc["paths"].items() for m, o in d.items()]
    assert len(ops) == 14
    for path, method, o in ops:
        assert path.startswith("/api/v1/"), path
        assert o["x-implementation-status"] == "planned", o["operationId"]
        assert o["x-milestone"]
        assert o["security"] == [{"localBearer": [o["x-required-scope"]]}]
        assert "500" in o["responses"]
        assert method in {"get", "post", "put", "patch"}
    assert len({o["operationId"] for _, _, o in ops}) == len(ops)


def test_planned_operations_are_not_served():
    """No planned path is routed. Included routers are resolved lazily, so the served routes are read from their
    route contexts (a plain ``app.routes`` walk would see no paths at all). Anonymous requests to planned paths are
    refused before routing (401); with a valid credential they are not found (404)."""
    served = create_app(Settings(environment="test"))
    served_paths = {c.path for c in iter_route_contexts(served.routes)}
    planned_paths = {c.path for c in iter_route_contexts(build_planned_app().routes) if "/api/" in (c.path or "")}
    assert len(planned_paths) == 13
    assert "/health/ready" in served_paths
    assert not served_paths & planned_paths
    with auth_client() as c:
        session = enrol(c)
        for p in ("/api/v1/preferences", "/api/v1/sync/status", "/api/v1/ws", "/api/v1/exports"):
            assert c.get(p).status_code == 401
            assert c.get(p, headers=bearer(session)).status_code == 404


def test_planned_handlers_refuse_to_run():
    with TestClient(build_planned_app(), raise_server_exceptions=True) as c, pytest.raises(NotImplementedError):
        c.get("/api/v1/preferences")


def test_no_operation_controls_the_device():
    """No remote calibration, alert dismissal, actuator, acquisition or firmware operation exists in any contract."""
    doc = load("openapi/planned-v1.json")
    forbidden = re.compile(r"(actuator|motor|recalibrat|calibration-request|dismiss|firmware|/ota\b|/commands?\b)")
    for path, d in doc["paths"].items():
        assert not forbidden.search(path), path
        for o in d.values():
            assert not forbidden.search(o["operationId"]), o["operationId"]
    client_types = {m.model_fields["type"].default for m in RT.CLIENT_MESSAGES}
    assert client_types == {"subscribe", "unsubscribe", "ping"}


# ------------------------------------------------------------------------------------------------ error codes
def test_error_catalogue_covers_every_code_once():
    cat = load("catalogue/error-codes.json")["codes"]
    assert [c["code"] for c in cat] == [c.value for c in ErrorCode]
    emitted = {c["code"] for c in cat if c["emitted_by_this_release"]}
    assert emitted == {c.value for c in EMITTED_ERROR_CODES}


def test_emitted_codes_have_the_status_the_server_uses():
    for status, (code, _) in STATUS_CODES.items():
        assert ERROR_STATUS[code] == status, code
    assert ERROR_STATUS[ErrorCode.UNTRUSTED_HOST] == 400


def test_every_planned_error_status_has_a_catalogued_code():
    """A client must be able to map every error status the contract declares to at least one stable code."""
    catalogued = set(ERROR_STATUS.values())
    for path, ops in load("openapi/planned-v1.json")["paths"].items():
        for method, o in ops.items():
            for status in o["responses"]:
                if int(status) >= 400:
                    assert int(status) in catalogued, (method, path, status)


# --------------------------------------------------------------------------------------------- schemas/examples
def _validator_for(ref: str) -> Draft202012Validator:
    if "#" not in ref:
        return Draft202012Validator(load(ref))
    doc, pointer = ref.split("#", 1)
    root = load(doc)
    return Draft202012Validator({"$ref": f"#{pointer}", "components": root["components"]})


EXAMPLES = load("examples/index.json")


@pytest.mark.parametrize("example", sorted(EXAMPLES))
def test_every_example_conforms_to_its_published_schema(example):
    _validator_for(EXAMPLES[example]).validate(load(example))


def test_every_schema_is_a_valid_2020_12_schema():
    for rel in DOCS:
        if rel.startswith("schemas/"):
            Draft202012Validator.check_schema(load(rel))


@pytest.mark.parametrize(
    ("example", "mutate"),
    [
        ("examples/records/inference-valid.json", lambda d: d["window"]["score"].__setitem__("kind", "probability")),
        ("examples/records/inference-valid.json", lambda d: d["window"]["features"].__setitem__("stress_level", 3)),
        ("examples/records/inference-valid.json", lambda d: d["provenance"].__setitem__("origin", "unknown")),
        ("examples/records/inference-valid.json", lambda d: d["provenance"].__setitem__("received_at", "yesterday")),
        ("examples/rest/compatibility-compatible.json", lambda d: d.__setitem__("negotiated", True)),
        ("examples/rest/session-analytics.json", lambda d: d.__setitem__("positive_fraction_of_valid", 1.5)),
        ("examples/realtime/snapshot.json", lambda d: d.__setitem__("v", 2)),
        ("examples/realtime/heartbeat.json", lambda d: d.__setitem__("seq", 0)),
    ],
    ids=["probability", "unknown_field", "origin", "time", "negotiated", "share", "version", "seq"],
)
def test_published_schemas_reject_contract_violations(example, mutate):
    doc = copy.deepcopy(load(example))
    mutate(doc)
    with pytest.raises(SchemaError):
        _validator_for(EXAMPLES[example]).validate(doc)


def test_nullable_measurements_are_nullable_in_the_published_schema():
    schema = load("schemas/InferenceWindow.schema.json")
    feats = schema["$defs"]["Features"]["properties"]
    for name in ("hr_mean_bpm", "eda_slope_rel", "scr_count_rel"):
        types = {s.get("type") for s in feats[name]["anyOf"]}
        assert types == {"number", "null"}, name
    validator = Draft202012Validator(schema)
    example = load("examples/records/inference-withheld.json")["window"]
    assert example["score"]["logit"] is None
    validator.validate(example)


def test_examples_are_synthetic():
    for rel in EXAMPLES:
        text = (CONTRACTS / rel).read_text(encoding="utf-8")
        assert '"device_live"' not in text or "incompatible" in rel, rel
        if '"origin"' in text:
            assert '"origin": "simulated"' in text, rel


# ---------------------------------------------------------------------------------------------------- realtime
def test_asyncapi_document_lists_every_message_with_its_schema():
    doc = load("asyncapi/realtime-v1.json")
    assert doc["asyncapi"] == "3.0.0"
    names = set(doc["components"]["messages"])
    assert names == {m.__name__ for m in (*RT.CLIENT_MESSAGES, *RT.SERVER_MESSAGES)}
    for name in names:
        assert name in doc["components"]["schemas"]
    assert doc["channels"]["realtime"]["address"] == "/api/v1/ws"
    assert doc["x-limits"]["client_queue_limit"] == RT.CLIENT_QUEUE_LIMIT


def test_server_messages_share_the_envelope():
    for m in RT.SERVER_MESSAGES:
        assert {"v", "seq", "sent_at", "type"} <= set(m.model_fields), m.__name__
    types = [m.model_fields["type"].default for m in RT.SERVER_MESSAGES]
    assert len(types) == len(set(types))
    assert {"inference_window", "device_status", "link_diagnostics"} == RT.COALESCIBLE
    assert set(types) >= RT.COALESCIBLE
