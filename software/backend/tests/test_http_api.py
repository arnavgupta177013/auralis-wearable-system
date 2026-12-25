"""HTTP surface of this release: health endpoints, error envelope, security headers, host and size limits."""

from __future__ import annotations

import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from auralis_backend.app import create_app
from auralis_backend.contracts.api_models import EMITTED_ERROR_CODES, ErrorCode, ErrorResponse
from auralis_backend.lifecycle import ComponentStatus
from auralis_backend.settings import Settings

EXPECTED_SECURITY_HEADERS = {
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "x-frame-options": "DENY",
    "cache-control": "no-store",
    "cross-origin-resource-policy": "same-origin",
}


def assert_envelope(resp, status: int, code: ErrorCode) -> dict:
    assert resp.status_code == status
    body = ErrorResponse.model_validate(resp.json())
    assert body.error.code is code
    assert code in EMITTED_ERROR_CODES
    assert body.error.correlation_id == resp.headers["x-request-id"]
    return resp.json()


def test_liveness(client):
    r = client.get("/health/live")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "alive"
    assert body["service"] == "auralis-backend"
    assert set(body) == {"status", "service", "version", "uptime_s"}


def test_readiness_lists_planned_components_as_not_implemented(client):
    """Authentication is implemented (required, volatile while storage is disabled); device management is reported
    and never required (disabled without storage); the other planned components stay not_implemented."""
    r = client.get("/health/ready")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ready"
    assert body["application_api"] == "partial"
    states = {c["name"]: c for c in body["components"]}
    assert states["configuration"]["status"] == "ready"
    assert states["ble_compatibility_policy"]["status"] == "ready"
    for name in ("application_api", "realtime_events", "simulator"):
        assert states[name]["status"] == "not_implemented"
        assert states[name]["required"] is False
    assert (states["device_management"]["status"], states["device_management"]["required"]) == ("disabled", False)
    assert (states["authentication"]["status"], states["authentication"]["required"]) == ("ready", True)
    assert states["authentication"]["state"] == "volatile"
    # Implemented, but off by default: storage is not enabled, physical collection is not authorised.
    for name in ("persistence", "telemetry_ingestion", "synchronisation"):
        assert (states[name]["status"], states[name]["required"], states[name]["state"]) == (
            "disabled",
            False,
            "disabled",
        )
    assert states["ble_transport"]["status"] == "disabled"
    assert states["ble_transport"]["state"] == "physical_collection_not_authorised"
    assert states["ble_transport"]["required"] is False


def test_readiness_is_503_while_shutting_down_or_when_a_required_component_fails(client):
    runtime = client.app.state.runtime
    runtime.shutting_down = True
    r = client.get("/health/ready")
    assert r.status_code == 503
    assert r.json()["status"] == "not_ready"
    runtime.shutting_down = False
    runtime.components.set("configuration", ComponentStatus.NOT_READY, required=True, detail="test")
    assert client.get("/health/ready").status_code == 503


def test_every_response_carries_the_security_headers(client):
    for path in ("/health/live", "/health/ready", "/missing"):
        r = client.get(path)
        for k, v in EXPECTED_SECURITY_HEADERS.items():
            assert r.headers[k] == v, (path, k)
        assert "default-src 'none'" in r.headers["content-security-policy"]
        assert "server" not in r.headers


def test_request_id_is_echoed_only_when_safe(client):
    assert client.get("/health/live", headers={"X-Request-ID": "abc-123_XYZ.9"}).headers["x-request-id"] == (
        "abc-123_XYZ.9"
    )
    unsafe = client.get("/health/live", headers={"X-Request-ID": "<script>alert(1)</script>"})
    assert re.fullmatch(r"[0-9a-f]{32}", unsafe.headers["x-request-id"])


def test_unknown_route_and_method(client):
    """Outside /api/ an unknown path is 404. Under /api/ every request is authenticated before routing, so an
    unknown or planned path answers 401 to an anonymous caller (test_auth_http.py covers the authenticated case)."""
    assert_envelope(client.get("/unknown"), 404, ErrorCode.NOT_FOUND)
    assert_envelope(client.get("/api/v1/devices"), 401, ErrorCode.UNAUTHENTICATED)
    assert_envelope(client.post("/health/live"), 405, ErrorCode.METHOD_NOT_ALLOWED)


def test_untrusted_host_is_refused():
    with TestClient(create_app(Settings(environment="test")), base_url="http://attacker.example") as c:
        body = assert_envelope(c.get("/health/live"), 400, ErrorCode.UNTRUSTED_HOST)
        assert "attacker" not in str(body)


@pytest.mark.parametrize("host", ["localhost:8765", "127.0.0.1", "[::1]:8765", "gateway.local"])
def test_trusted_hosts_are_accepted(host):
    app = create_app(Settings(environment="test", trusted_hosts=("gateway.local",)))
    with TestClient(app, base_url=f"http://{host}") as c:
        assert c.get("/health/live").status_code == 200


def test_declared_oversized_body_is_refused(client):
    r = client.post("/health/live", content=b"x" * (64 * 1024 + 1))
    assert_envelope(r, 413, ErrorCode.PAYLOAD_TOO_LARGE)


def test_streamed_oversized_body_is_refused(client):
    def chunks():
        for _ in range(70):
            yield b"x" * 1024

    assert_envelope(client.post("/health/live", content=chunks()), 413, ErrorCode.PAYLOAD_TOO_LARGE)


def test_non_integer_content_length_is_malformed(client):
    r = client.post("/health/live", content=b"{}", headers={"Content-Length": "abc"})
    assert r.status_code in (400, 413)  # some clients refuse to send it; the server must not accept it
    if r.status_code == 400:
        assert_envelope(r, 400, ErrorCode.MALFORMED_REQUEST)


def _app_with_test_routes() -> FastAPI:
    app = create_app(Settings(environment="test"))

    async def boom() -> None:
        # Must never reach the response or the log. No time of day contains 88, so the log lines cannot by chance.
        raise RuntimeError("logit=88.73 for participant S2")

    async def typed(n: int) -> dict[str, int]:
        return {"n": n}

    app.add_api_route("/test/boom", boom)
    app.add_api_route("/test/typed", typed)
    return app


def test_unhandled_exception_is_contained_without_leaking_its_message(capfd):
    with TestClient(_app_with_test_routes(), base_url="http://127.0.0.1", raise_server_exceptions=False) as c:
        r = c.get("/test/boom")
        body = assert_envelope(r, 500, ErrorCode.INTERNAL_ERROR)
        assert "88.73" not in str(body)
        assert "participant" not in str(body)
        assert c.get("/health/live").status_code == 200
    logged = capfd.readouterr().err
    assert "app.unhandled_exception" in logged
    assert "RuntimeError" in logged
    assert "88.73" not in logged
    assert "participant" not in logged
    assert "test_http_api.py:" in logged  # frame locations are kept
    assert "Users" not in logged  # no local directories
    assert "\\\\" not in logged


def test_validation_errors_do_not_echo_the_input():
    with TestClient(_app_with_test_routes(), base_url="http://127.0.0.1") as c:
        r = c.get("/test/typed", params={"n": "secret-value-123"})
        body = assert_envelope(r, 422, ErrorCode.REQUEST_VALIDATION_FAILED)
        assert "secret-value-123" not in str(body)
        assert body["error"]["details"][0]["location"] == ["query", "n"]


def test_api_documentation_is_off_by_default(client):
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_api_documentation_can_be_enabled():
    with TestClient(create_app(Settings(environment="test", expose_api_docs=True)), base_url="http://127.0.0.1") as c:
        assert c.get("/openapi.json").status_code == 200


def test_cors_is_closed_by_default_and_exact_when_configured(client):
    pre = {"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"}
    assert "access-control-allow-origin" not in client.options("/health/live", headers=pre).headers
    app = create_app(Settings(environment="test", cors_allowed_origins=("http://localhost:5173",)))
    with TestClient(app, base_url="http://127.0.0.1") as c:
        ok = c.options("/health/live", headers=pre)
        assert ok.headers["access-control-allow-origin"] == "http://localhost:5173"
        # Credentialed (the refresh cookie) for the exact configured origin only, never a wildcard.
        assert ok.headers["access-control-allow-credentials"] == "true"
        other = c.options("/health/live", headers={**pre, "Origin": "http://evil.example"})
        assert "access-control-allow-origin" not in other.headers


def test_access_log_has_route_status_and_no_query_string(capfd):
    app = create_app(Settings(environment="test", log_format="json"))
    with TestClient(app, base_url="http://127.0.0.1") as c:
        c.get("/health/live", params={"token": "should-not-appear"})
    err = capfd.readouterr().err
    assert '"event": "http.request"' in err
    assert '"route": "/health/live"' in err
    assert "should-not-appear" not in err


def test_access_log_never_contains_an_unmatched_raw_path(capfd):
    app = create_app(Settings(environment="test", log_format="json"))
    with TestClient(app, base_url="http://127.0.0.1") as c:
        assert c.get("/api/v1/devices/dev_someone-at-example-dot-com").status_code == 401  # before routing
    err = capfd.readouterr().err
    assert '"route": "(unmatched)"' in err
    assert "someone-at-example" not in err
