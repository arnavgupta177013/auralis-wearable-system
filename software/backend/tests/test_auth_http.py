"""Authentication and authorisation over HTTP (api/auth.py, api/security.py): deny by default before routing, the
operation matrix (401 vs 403), browser protections (Origin, custom header, media type, cookie attributes, CORS),
rate limits, the concurrency bound, and the route verification that keeps the matrix complete."""

from __future__ import annotations

import asyncio
from http.cookies import SimpleCookie

import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from _auth import (
    BASE_URL,
    BROWSER,
    FOREIGN_ORIGIN,
    ORIGIN,
    OTHER_ORIGIN,
    Clocks,
    Console,
    auth_client,
    auth_settings,
    bearer,
    enrol,
    make_service,
    refresh,
    refresh_cookie,
    request_code,
)
from auralis_backend.api import security as SEC
from auralis_backend.api.errors import install_exception_handlers
from auralis_backend.app import create_app
from auralis_backend.auth.credentials import AuthPolicy, Scope
from auralis_backend.auth.policy import OPERATION_POLICIES, Authentication, RateClass
from auralis_backend.auth.ratelimit import Limit, RateLimiter
from auralis_backend.auth.service import AuthenticationFailedError, AuthUnavailableError
from auralis_backend.contracts.api_models import ErrorCode, ErrorResponse
from auralis_backend.contracts.planned_api import planned_openapi


def error_code(r) -> ErrorCode:
    body = ErrorResponse.model_validate(r.json())
    assert body.error.correlation_id == r.headers["x-request-id"]
    return body.error.code


def set_cookie(r) -> SimpleCookie:
    jar: SimpleCookie = SimpleCookie()
    jar.load(r.headers["set-cookie"])
    return jar


# ------------------------------------------------------------------------------------------- deny by default
def planned_requests() -> list[tuple[str, str]]:
    out = []
    for path, methods in planned_openapi()["paths"].items():
        concrete = path
        for name, value in (
            ("{device_id}", "dev_" + "a" * 20),
            ("{session_id}", "ses_" + "a" * 20),
            ("{notification_id}", "ntf_" + "a" * 20),
            ("{purpose}", "analytics"),
            ("{export_id}", "exp_" + "a" * 20),
            ("{deletion_id}", "del_" + "a" * 20),
            ("{run_id}", "sim_" + "a" * 20),
        ):
            concrete = concrete.replace(name, value)
        out += [(m.upper(), concrete) for m in methods]
    return out


def test_every_operation_except_the_public_ones_refuses_an_anonymous_caller():
    requests = [
        *planned_requests(),
        ("GET", "/api/v1/identity"),
        ("POST", "/api/v1/realtime/tickets"),
        ("GET", "/api/v1/auth/clients"),
        ("POST", "/api/v1/auth/clients/cli_" + "0" * 24 + "/revocation"),
        ("GET", "/api/v1/unknown"),
        ("GET", "/api/v2/identity"),
        ("GET", "/api/"),
        ("GET", "/api"),
        ("OPTIONS", "/api/v1/identity"),
        ("GET", "/api/v1/auth/enrolment-codes/"),  # not the exact public path
        ("DELETE", "/api/v1/auth/clients"),
    ]
    with auth_client() as c:
        for method, path in requests:
            r = c.request(method, path)
            assert r.status_code == 401, (method, path, r.status_code)
            assert error_code(r) is ErrorCode.UNAUTHENTICATED
            assert r.headers["www-authenticate"] == 'Bearer realm="auralis"'
            assert r.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "header",
    [
        "Bearer",
        "Bearer ",
        "Basic dXNlcjpwYXNz",
        "Bearer aur_at_short",
        "Bearer  aur_at_" + "A" * 43,
        "Bearer aur_at_" + "A" * 43 + " extra",
        "Bearer " + "A" * 5000,
        "Token aur_at_" + "A" * 43,
        "Bearer aur_rt_" + "A" * 43,
    ],
)
def test_malformed_or_foreign_bearer_credentials_are_refused(header):
    with auth_client() as c:
        r = c.get("/api/v1/identity", headers={"Authorization": header})
        assert r.status_code == 401
        assert error_code(r) is ErrorCode.UNAUTHENTICATED


def test_the_bearer_scheme_is_case_insensitive_and_the_credential_is_not():
    with auth_client() as c:
        s = enrol(c)
        assert c.get("/api/v1/identity", headers={"Authorization": "bearer " + s["access_token"]}).status_code == 200
        assert c.get("/api/v1/identity", headers={"Authorization": "BEARER " + s["access_token"]}).status_code == 200
        swapped = s["access_token"][:7] + s["access_token"][7:].swapcase()
        assert c.get("/api/v1/identity", headers=bearer(swapped)).status_code == 401


def test_a_credential_in_the_url_is_never_accepted():
    with auth_client() as c:
        s = enrol(c)
        for params in (
            {"access_token": s["access_token"]},
            {"token": s["access_token"]},
            {"ticket": s["access_token"]},
        ):
            assert c.get("/api/v1/identity", params=params).status_code == 401


# ------------------------------------------------------------------------------------------------ the matrix
def test_401_means_no_credential_and_403_means_a_credential_without_the_scope():
    with auth_client() as c:
        reader = enrol(c, scopes=["read"])
        writer = enrol(c, scopes=["write"])
        admin = enrol(c, scopes=["admin"])
        assert c.get("/api/v1/identity", headers=bearer(reader)).status_code == 200
        r = c.get("/api/v1/identity", headers=bearer(writer))
        assert (r.status_code, error_code(r)) == (403, ErrorCode.FORBIDDEN)
        assert c.post("/api/v1/realtime/tickets", headers=bearer(writer)).status_code == 403
        for s in (reader, writer):
            assert c.get("/api/v1/auth/clients", headers=bearer(s)).status_code == 403
        listed = c.get("/api/v1/auth/clients", headers=bearer(admin))
        assert listed.status_code == 200
        assert {x["client_id"] for x in listed.json()} == {reader["client_id"], writer["client_id"], admin["client_id"]}
        for x in listed.json():
            assert set(x) == {
                "client_id",
                "label",
                "scopes",
                "origin",
                "created_at",
                "refreshed_at",
                "refresh_expires_at",
                "state",
                "revoke_reason",
            }
        # a refusal is never turned into an empty success
        assert c.get("/api/v1/auth/clients", headers=bearer(reader)).json().get("error") is not None


def test_console_enrolment_binds_exactly_the_scopes_and_origin_shown_on_the_console():
    with auth_client() as c:
        admin = enrol(c, label="Admin console", scopes=["admin"], origin=OTHER_ORIGIN)
        message = c.app.state.console.messages[-1]  # type: ignore[attr-defined]
        assert f"from page   : {OTHER_ORIGIN}\n" in message
        assert "scopes      : admin\n" in message
        default = enrol(c, label="Default browser")
        assert "scopes      : export, read, write" in c.app.state.console.messages[-1]  # type: ignore[attr-defined]
        listed = {x["client_id"]: x for x in c.get("/api/v1/auth/clients", headers=bearer(admin)).json()}
        assert (listed[admin["client_id"]]["scopes"], listed[admin["client_id"]]["origin"]) == (["admin"], OTHER_ORIGIN)
        assert (listed[default["client_id"]]["scopes"], listed[default["client_id"]]["origin"]) == (
            ["export", "read", "write"],
            ORIGIN,
        )
        assert admin["scopes"] == ["admin"]
        # an administrator enrolled without read cannot read; the default client cannot administer
        assert c.get("/api/v1/identity", headers=bearer(admin)).status_code == 403
        assert c.get("/api/v1/auth/clients", headers=bearer(default)).status_code == 403


@pytest.mark.parametrize(
    "operation",
    sorted(
        op
        for op, policy in OPERATION_POLICIES.items()
        if policy.status == "implemented" and policy.authentication is Authentication.BEARER
    ),
)
def test_every_served_bearer_operation_refuses_a_client_without_its_scope(operation):
    policy = OPERATION_POLICIES[operation]
    assert policy.scope is not None
    others = sorted(s.value for s in Scope if s is not policy.scope)
    with auth_client() as c:
        holder = enrol(c, scopes=others)
        path = "/api/v1" + policy.path.replace("{client_id}", holder["client_id"])
        r = c.request(policy.method, path, headers=bearer(holder))
        assert (r.status_code, error_code(r)) == (403, ErrorCode.FORBIDDEN)
        listed = c.get("/api/v1/auth/clients", headers=bearer(enrol(c, scopes=["admin"]))).json()
        assert {x["client_id"]: x["state"] for x in listed}[holder["client_id"]] == "active"  # nothing changed


def test_identity_reports_the_credential_and_its_scopes():
    with auth_client() as c:
        s = enrol(c)
        body = c.get("/api/v1/identity", headers=bearer(s)).json()
        assert body == {
            "mode": "local_single_user",
            "authenticated": True,
            "token_expires_at": s["expires_at"],
            "scopes": ["export", "read", "write"],
        }


def test_administrative_revocation_takes_effect_on_the_next_request():
    with auth_client() as c:
        victim = enrol(c)
        admin = enrol(c, scopes=["admin", "read"])
        url = f"/api/v1/auth/clients/{victim['client_id']}/revocation"
        r = c.post(url, headers=bearer(admin))
        assert r.status_code == 200
        assert (r.json()["state"], r.json()["revoke_reason"]) == ("revoked", "admin_revocation")
        assert c.get("/api/v1/identity", headers=bearer(victim)).status_code == 401
        assert c.post(url, headers=bearer(admin)).status_code == 200  # idempotent
        assert c.post("/api/v1/auth/clients/cli_" + "f" * 24 + "/revocation", headers=bearer(admin)).status_code == 404
        assert c.post("/api/v1/auth/clients/../revocation", headers=bearer(admin)).status_code in (401, 404, 422)
        assert c.post("/api/v1/auth/clients/not-an-id/revocation", headers=bearer(admin)).status_code == 422


# --------------------------------------------------------------------------------------- browser protections
@pytest.mark.parametrize(
    ("headers", "status", "code"),
    [
        ({"X-Auralis-Request": "1"}, 403, ErrorCode.FORBIDDEN),  # no Origin
        ({"Origin": FOREIGN_ORIGIN, "X-Auralis-Request": "1"}, 403, ErrorCode.FORBIDDEN),
        ({"Origin": "null", "X-Auralis-Request": "1"}, 403, ErrorCode.FORBIDDEN),
        ({"Origin": ORIGIN + "/", "X-Auralis-Request": "1"}, 403, ErrorCode.FORBIDDEN),
        ({"Origin": ORIGIN}, 403, ErrorCode.FORBIDDEN),  # no custom header
        ({"Origin": ORIGIN, "X-Auralis-Request": "true"}, 403, ErrorCode.FORBIDDEN),
        ({**BROWSER, "Sec-Fetch-Site": "cross-site"}, 403, ErrorCode.FORBIDDEN),
    ],
)
def test_bootstrap_operations_require_the_exact_origin_and_the_custom_header(headers, status, code):
    with auth_client() as c:
        for path, body in (
            ("/api/v1/auth/enrolment-codes", {"label": "Browser"}),
            ("/api/v1/auth/enrolment", {"code": "aur_ec_" + "A" * 43}),
            ("/api/v1/auth/session/refresh", None),
            ("/api/v1/auth/session/logout", None),
        ):
            r = c.post(path, json=body, headers=headers)
            assert (r.status_code, error_code(r)) == (status, code), path
        assert c.app.state.console.messages == []  # type: ignore[attr-defined]


def test_bootstrap_bodies_must_be_json():
    with auth_client() as c:
        r = c.post("/api/v1/auth/enrolment-codes", content=b'{"label": "Browser"}', headers=BROWSER)
        assert (r.status_code, error_code(r)) == (415, ErrorCode.UNSUPPORTED_MEDIA_TYPE)
        r = c.post(
            "/api/v1/auth/enrolment-codes",
            content=b"label=Browser",
            headers={**BROWSER, "Content-Type": "application/x-www-form-urlencoded"},
        )
        assert r.status_code == 415
        r = c.post(
            "/api/v1/auth/enrolment-codes",
            content=b'{"label": "Browser"}',
            headers={**BROWSER, "Content-Type": "application/json; charset=utf-8"},
        )
        assert r.status_code == 202


def test_code_requests_are_validated_without_echoing_input():
    with auth_client() as c:
        for body in ({"label": "<img src=x>"}, {"label": ""}, {"label": "a" * 65}, {"label": "B", "scopes": []},
                     {"label": "B", "scopes": ["root"]}, {"label": "B", "extra": 1}):  # fmt: skip
            r = c.post("/api/v1/auth/enrolment-codes", json=body, headers=BROWSER)
            assert r.status_code == 422, body
            assert "<img" not in r.text
            assert "root" not in r.text.replace("request_validation_failed", "")
        r = c.post("/api/v1/auth/enrolment", json={"code": "not-a-code"}, headers=BROWSER)
        assert r.status_code == 422
        assert "not-a-code" not in r.text


def test_enrolment_from_the_requesting_page_only():
    with auth_client() as c:
        receipt = request_code(c, origin=ORIGIN)
        assert receipt.status_code == 202
        assert set(receipt.json()) == {"code_ref", "expires_at", "delivery"}
        assert receipt.json()["delivery"] == "gateway_console"
        assert receipt.json()["code_ref"] == c.app.state.console.last_ref()  # type: ignore[attr-defined]
        code = c.app.state.console.last_code()  # type: ignore[attr-defined]
        assert code not in receipt.text
        r = c.post("/api/v1/auth/enrolment", json={"code": code}, headers={**BROWSER, "Origin": OTHER_ORIGIN})
        assert (r.status_code, error_code(r)) == (401, ErrorCode.UNAUTHENTICATED)
        r = c.post("/api/v1/auth/enrolment", json={"code": code}, headers=BROWSER)
        assert r.status_code == 401  # spent by the other page


def test_the_refresh_cookie_is_httponly_strict_and_path_restricted():
    with auth_client() as c:
        request_code(c)
        r = c.post("/api/v1/auth/enrolment", json={"code": c.app.state.console.last_code()}, headers=BROWSER)
        morsel = set_cookie(r)["auralis_refresh"]
        assert morsel.value.startswith("aur_rt_")
        assert morsel["httponly"] is True
        assert morsel["samesite"].lower() == "strict"
        assert morsel["path"] == "/api/v1/auth/session"
        assert morsel["max-age"] == str(30 * 86400)
        assert not morsel["secure"]  # no TLS configured; Secure is set when it is (next test)
        assert not morsel["domain"]
        assert morsel.value not in r.text  # never in the body
        assert r.json()["token_type"] == "Bearer"
        assert set(r.json()) == {
            "access_token",
            "token_type",
            "expires_at",
            "expires_in_s",
            "scopes",
            "client_id",
            "refresh_expires_at",
        }


def test_the_cookie_is_secure_when_tls_is_configured(tmp_path):
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert.write_text("placeholder", encoding="utf-8")
    key.write_text("placeholder", encoding="utf-8")
    with auth_client(auth_settings(tls_certfile=cert, tls_keyfile=key)) as c:
        request_code(c)
        r = c.post("/api/v1/auth/enrolment", json={"code": c.app.state.console.last_code()}, headers=BROWSER)
        assert set_cookie(r)["auralis_refresh"]["secure"] is True


def test_refresh_rotates_the_cookie_and_a_replayed_cookie_ends_the_session():
    with auth_client() as c:
        first = enrol(c)
        old_cookie = refresh_cookie(c)
        r = refresh(c)
        assert r.status_code == 200
        assert refresh_cookie(c) not in (None, old_cookie)
        second = r.json()
        assert second["client_id"] == first["client_id"]
        assert c.get("/api/v1/identity", headers=bearer(second)).status_code == 200
        # an attacker replays the stolen, rotated-out cookie
        c.cookies.clear()
        r = c.post("/api/v1/auth/session/refresh", headers={**BROWSER, "Cookie": f"auralis_refresh={old_cookie}"})
        assert (r.status_code, error_code(r)) == (401, ErrorCode.UNAUTHENTICATED)
        assert set_cookie(r)["auralis_refresh"]["max-age"] == "0"
        for s in (first, second):
            assert c.get("/api/v1/identity", headers=bearer(s)).status_code == 401


def test_refresh_needs_the_cookie_and_the_enrolling_origin():
    with auth_client() as c:
        assert refresh(c).status_code == 401  # no cookie
        enrol(c)
        r = refresh(c, origin=OTHER_ORIGIN)  # allowed origin, but not the client's
        assert (r.status_code, error_code(r)) == (403, ErrorCode.FORBIDDEN)
        assert "set-cookie" not in r.headers
        assert refresh(c).status_code == 200


def test_logout_clears_the_cookie_and_ends_every_credential():
    with auth_client() as c:
        s = enrol(c)
        r = c.post("/api/v1/auth/session/logout", headers=BROWSER)
        assert r.status_code == 204
        assert r.content == b""
        assert set_cookie(r)["auralis_refresh"]["max-age"] == "0"
        assert c.get("/api/v1/identity", headers=bearer(s)).status_code == 401
        assert refresh(c).status_code == 401
        assert c.post("/api/v1/auth/session/logout", headers=BROWSER).status_code == 204  # idempotent


def test_tickets_are_issued_to_a_reader():
    with auth_client() as c:
        s = enrol(c)
        r = c.post("/api/v1/realtime/tickets", headers=bearer(s))
        assert r.status_code == 201
        assert set(r.json()) == {"ticket", "expires_at"}
        assert r.json()["ticket"].startswith("aur_wt_")


def test_the_client_limit_is_a_conflict(monkeypatch):

    with auth_client() as c:
        monkeypatch.setattr(c.app.state.runtime.auth, "policy", AuthPolicy(max_clients=1))
        enrol(c)
        request_code(c)
        r = c.post("/api/v1/auth/enrolment", json={"code": c.app.state.console.last_code()}, headers=BROWSER)
        assert (r.status_code, error_code(r)) == (409, ErrorCode.CONFLICT)


def test_without_configured_origins_no_browser_can_enrol():
    with auth_client(auth_settings(cors_allowed_origins=())) as c:
        r = request_code(c)
        assert r.status_code == 403
        assert "access-control-allow-origin" not in r.headers


# ----------------------------------------------------------------------------------------------------- CORS
def test_credentialed_cors_for_the_exact_origins_only():
    pre = {
        "Origin": ORIGIN,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "authorization, content-type, x-auralis-request",
    }
    with auth_client() as c:
        ok = c.options("/api/v1/auth/session/refresh", headers=pre)
        assert ok.status_code == 200
        assert ok.headers["access-control-allow-origin"] == ORIGIN
        assert ok.headers["access-control-allow-credentials"] == "true"
        assert "x-auralis-request" in ok.headers["access-control-allow-headers"].lower()
        refused = c.options("/api/v1/auth/session/refresh", headers={**pre, "Origin": FOREIGN_ORIGIN})
        assert "access-control-allow-origin" not in refused.headers
        assert refused.status_code == 400
        # a 401 is readable by the allowed page: CORS headers on refusals, Retry-After and WWW-Authenticate exposed
        r = c.get("/api/v1/identity", headers={"Origin": ORIGIN})
        assert r.status_code == 401
        assert r.headers["access-control-allow-origin"] == ORIGIN
        exposed = r.headers["access-control-expose-headers"].lower()
        assert "www-authenticate" in exposed
        assert "retry-after" in exposed
        assert "*" not in r.headers["access-control-allow-origin"]


# ------------------------------------------------------------------------------------------------ rate limits
def test_code_requests_are_rate_limited_with_retry_after():
    with auth_client() as c:
        statuses = [request_code(c).status_code for _ in range(4)]
        assert statuses == [202, 202, 202, 429]
        r = request_code(c)
        assert error_code(r) is ErrorCode.RATE_LIMITED
        assert int(r.headers["retry-after"]) >= 1
        assert ErrorResponse.model_validate(r.json()).error.retryable is True


def test_outstanding_codes_and_tickets_are_bounded_with_retry_after(monkeypatch):

    with auth_client() as c:
        service = c.app.state.runtime.auth
        monkeypatch.setattr(service, "policy", AuthPolicy(max_enrolment_codes=1, max_tickets=1))
        s = enrol(c)
        assert c.post("/api/v1/realtime/tickets", headers=bearer(s)).status_code == 201
        r = c.post("/api/v1/realtime/tickets", headers=bearer(s))
        assert (r.status_code, error_code(r)) == (429, ErrorCode.RATE_LIMITED)
        assert 1 <= int(r.headers["retry-after"]) <= 30
        assert request_code(c).status_code == 202
        r = request_code(c)
        assert r.status_code == 429
        assert 1 <= int(r.headers["retry-after"]) <= 300


def test_ticket_rate_limit_per_client():
    with auth_client() as c:
        s = enrol(c)
        statuses = [c.post("/api/v1/realtime/tickets", headers=bearer(s)).status_code for _ in range(11)]
        assert statuses[:10] == [201] * 10
        assert statuses[10] == 429
        other = enrol(c)
        assert c.post("/api/v1/realtime/tickets", headers=bearer(other)).status_code == 201


def test_repeated_failed_authentication_is_throttled_without_lockout(monkeypatch):
    with auth_client() as c:
        service = c.app.state.runtime.auth
        s = enrol(c)
        clock = {"t": 0.0}

        monkeypatch.setattr(
            service,
            "limiter",
            RateLimiter(lambda: clock["t"], {RateClass.AUTH_FAILURE: Limit(1.0, 3), RateClass.READ: Limit(20.0, 40)}),
        )
        wrong = bearer("aur_at_" + "Z" * 43)
        assert [c.get("/api/v1/identity", headers=wrong).status_code for _ in range(4)] == [401, 401, 401, 429]
        r = c.get("/api/v1/identity", headers=wrong)
        assert error_code(r) is ErrorCode.RATE_LIMITED
        assert r.headers["retry-after"] == "1"
        assert c.get("/api/v1/identity", headers=bearer(s)).status_code == 200  # valid credentials are unaffected
        clock["t"] += 1.0
        assert c.get("/api/v1/identity", headers=wrong).status_code == 401  # the bucket refilled: no lockout


def test_read_rate_limit_per_client():
    # The clock is held, so the bucket does not refill during the burst however slowly the requests run.
    clocks, console = Clocks(), Console()
    with auth_client(console=console, service=make_service(clocks, console)) as c:
        s = enrol(c)
        other = enrol(c)
        statuses = [c.get("/api/v1/identity", headers=bearer(s)).status_code for _ in range(45)]
        assert statuses == [200] * 40 + [429] * 5
        r = c.get("/api/v1/identity", headers=bearer(s))
        assert error_code(r) is ErrorCode.RATE_LIMITED
        assert r.headers["retry-after"] == "1"
        assert c.get("/api/v1/identity", headers=bearer(other)).status_code == 200  # limited per client
        clocks.advance(1.0)
        assert [c.get("/api/v1/identity", headers=bearer(s)).status_code for _ in range(21)] == [200] * 20 + [429]


# ------------------------------------------------------------------------------------- unavailable auth
def test_an_unavailable_authentication_service_refuses_with_503(monkeypatch):
    with auth_client() as c:
        s = enrol(c)
        c.app.state.runtime.auth.mark_unavailable("test")
        r = c.get("/api/v1/identity", headers=bearer(s))
        assert (r.status_code, error_code(r)) == (503, ErrorCode.SERVICE_UNAVAILABLE)
        assert r.headers["retry-after"] == "5"
        r = request_code(c)
        assert r.status_code == 503
        ready = c.get("/health/ready")
        assert ready.status_code == 503
        auth = {x["name"]: x for x in ready.json()["components"]}["authentication"]
        assert (auth["status"], auth["state"]) == ("not_ready", "storage_unavailable")
        assert c.get("/health/live").status_code == 200


# ------------------------------------------------------------------------------------- concurrency bound
def test_the_number_of_application_requests_in_progress_is_bounded():
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_app(scope, receive, send):
        if scope["path"].startswith("/api/"):
            entered.set()
            await release.wait()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    mw = SEC.ApiSecurityMiddleware(slow_app, max_in_flight=1)
    sent: list[dict] = []

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def main() -> None:
        public = {"type": "http", "path": "/api/v1/auth/enrolment", "headers": []}
        first = asyncio.ensure_future(mw(public, receive, send))
        await entered.wait()
        assert mw.in_flight == 1
        # bounded wait: without the limit the second request would wait for the first, and the test must fail, not hang
        await asyncio.wait_for(mw(dict(public), receive, send), timeout=5)
        assert sent[0]["status"] == 503
        assert (b"retry-after", b"1") in sent[0]["headers"]
        await mw({"type": "http", "path": "/health/live", "headers": []}, receive, send)  # not counted
        release.set()
        await first
        assert mw.in_flight == 0

    asyncio.run(main())
    with pytest.raises(ValueError, match="positive"):
        SEC.ApiSecurityMiddleware(slow_app, max_in_flight=0)


def test_websockets_under_api_are_refused_except_the_realtime_path():
    with auth_client() as c:
        with pytest.raises(WebSocketDisconnect) as e, c.websocket_connect("/api/v1/other"):
            pass
        assert e.value.code == 4003  # closed by the security middleware, not by a missing route (1000)
        with pytest.raises(WebSocketDisconnect), c.websocket_connect("/api/v1/ws"):  # not served in this release
            pass


# ------------------------------------------------------------------------------------------ route verification
def app_with(router: APIRouter) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(router)
    return app


def test_route_verification_accepts_the_served_application():
    SEC.verify_routes(create_app(auth_settings(), enrolment_console=Console()))


def test_a_route_outside_the_matrix_stops_the_start():
    r = APIRouter()

    @r.get("/api/v1/devices/{device_id}/raw", operation_id="get_raw")
    async def raw() -> dict:
        return {}

    with pytest.raises(SEC.RouteSecurityError, match="no operation policy"):
        SEC.verify_routes(app_with(r))


def test_a_planned_operation_cannot_be_served_unmarked():
    r = APIRouter()

    @r.get(
        "/api/v1/privacy",
        operation_id="get_privacy_summary",
        dependencies=[Depends(SEC.authorized("get_privacy_summary"))],
    )
    async def privacy() -> list:
        return []

    with pytest.raises(SEC.RouteSecurityError, match="marked planned"):
        SEC.verify_routes(app_with(r))


def test_a_bearer_operation_without_its_dependency_stops_the_start():
    r = APIRouter()

    @r.get("/api/v1/identity", operation_id="get_local_identity")
    async def identity() -> dict:
        return {}

    with pytest.raises(SEC.RouteSecurityError, match="lacks its authorisation dependency"):
        SEC.verify_routes(app_with(r))


def test_a_route_at_the_wrong_path_or_method_stops_the_start():
    r = APIRouter()

    @r.post(
        "/api/v1/identity",
        operation_id="get_local_identity",
        dependencies=[Depends(SEC.authorized("get_local_identity"))],
    )
    async def identity() -> dict:
        return {}

    with pytest.raises(SEC.RouteSecurityError, match="is served at"):
        SEC.verify_routes(app_with(r))


def test_a_public_operation_with_a_bearer_dependency_stops_the_start():
    r = APIRouter()

    @r.post(
        "/api/v1/auth/enrolment",
        operation_id="enrol_client",
        dependencies=[Depends(SEC.authorized("get_local_identity"))],
    )
    async def enrol_route() -> dict:
        return {}

    with pytest.raises(SEC.RouteSecurityError, match="public but carries"):
        SEC.verify_routes(app_with(r))


def test_unknown_public_paths_mounts_and_websockets_stop_the_start():
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/debug")
    async def debug() -> dict:
        return {}

    app.mount("/static", FastAPI())

    @app.websocket("/api/v1/stream")
    async def stream(ws) -> None:  # pragma: no cover - never served
        await ws.close()

    with pytest.raises(SEC.RouteSecurityError) as e:
        SEC.verify_routes(app)
    message = str(e.value)
    assert "/debug is not a known public endpoint" in message
    assert "mounted application" in message
    assert "websocket /api/v1/stream" in message


def test_authorized_refuses_a_public_operation_and_an_unauthenticated_request():
    with pytest.raises(ValueError, match="not a bearer operation"):
        SEC.authorized("enrol_client")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/x", dependencies=[Depends(SEC.authorized("get_privacy_summary"))])
    async def x() -> dict:
        return {}

    install_exception_handlers(app)
    with TestClient(app, base_url=BASE_URL) as c:  # no middleware: the dependency itself refuses
        assert c.get("/x").status_code == 401


def test_every_served_operation_has_markers_matching_the_matrix():
    for op_id, policy in OPERATION_POLICIES.items():
        extra = SEC.openapi_extra(op_id)
        assert extra["x-authentication"] == policy.authentication.value
        if policy.authentication is Authentication.BEARER:
            assert extra["security"] == [{"localBearer": [policy.scope.value]}]  # type: ignore[union-attr]
        elif policy.authentication is Authentication.REFRESH_COOKIE:
            assert extra["security"] == [{"refreshCookie": []}]
        else:
            assert extra["security"] == []


def test_bearer_token_parsing():
    assert SEC.bearer_token(None) is None
    assert SEC.bearer_token("Bearer abc") == "abc"

    for bad in ("Bearer", "Bearer a b", "Basic abc", "x" * 200):
        with pytest.raises(AuthenticationFailedError):
            SEC.bearer_token(bad)


def test_a_plain_route_under_the_api_stops_the_start():
    app = create_app(auth_settings(), enrolment_console=Console())

    async def plain(_request):  # pragma: no cover - never served
        raise AssertionError

    app.router.add_route("/api/v1/plain", plain)
    with pytest.raises(SEC.RouteSecurityError, match="/api/v1/plain is not an API route"):
        SEC.verify_routes(app)


def test_logout_and_the_client_list_answer_unavailable_when_the_store_fails(monkeypatch):
    with auth_client() as c:
        session = enrol(c, scopes=["read", "admin"])
        service = c.app.state.runtime.auth

        async def unavailable(*_args):
            raise AuthUnavailableError("persistence_failed")

        monkeypatch.setattr(service, "list_clients", unavailable)
        monkeypatch.setattr(service, "end_session", unavailable)
        r = c.get("/api/v1/auth/clients", headers=bearer(session))
        assert (r.status_code, r.json()["error"]["code"], r.headers["retry-after"]) == (503, "service_unavailable", "5")
        r = c.post("/api/v1/auth/session/logout", headers=BROWSER)
        assert (r.status_code, r.json()["error"]["code"]) == (503, "service_unavailable")


# ------------------------------------------------------------------- logout is bound to the client's origin
LOGOUT = "/api/v1/auth/session/logout"


def test_logout_from_another_allowed_origin_neither_ends_the_session_nor_clears_the_cookie():
    """Two configured frontends on one host share the cookie (cookies ignore the port): a page of the other origin
    must not be able to end this origin's session with it."""
    with auth_client() as c:
        session = enrol(c)
        r = c.post(LOGOUT, headers={**BROWSER, "Origin": OTHER_ORIGIN})
        assert r.status_code == 403
        assert error_code(r) == ErrorCode.FORBIDDEN
        assert "set-cookie" not in r.headers
        assert "auralis_refresh" not in r.text
        assert c.get("/api/v1/identity", headers=bearer(session)).status_code == 200
        assert refresh(c).status_code == 200
        assert c.post(LOGOUT, headers=BROWSER).status_code == 204


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({"X-Auralis-Request": "1"}, 403),  # no Origin
        ({"Origin": FOREIGN_ORIGIN, "X-Auralis-Request": "1"}, 403),  # not configured
        ({"Origin": ORIGIN}, 403),  # no custom header
        ({"Origin": ORIGIN, "X-Auralis-Request": "yes"}, 403),  # invalid custom header
        ({**BROWSER, "Sec-Fetch-Site": "cross-site"}, 403),  # cross-site browser request
    ],
)
def test_a_refused_logout_changes_nothing_and_keeps_the_cookie(headers, status):
    with auth_client() as c:
        session = enrol(c)
        r = c.post(LOGOUT, headers=headers)
        assert r.status_code == status
        assert "set-cookie" not in r.headers
        assert c.get("/api/v1/identity", headers=bearer(session)).status_code == 200
        assert refresh(c).status_code == 200


def test_logout_without_a_session_is_idempotent_from_any_allowed_origin():
    with auth_client() as c:
        for origin in (ORIGIN, OTHER_ORIGIN):  # no cookie
            r = c.post(LOGOUT, headers={**BROWSER, "Origin": origin})
            assert r.status_code == 204
        enrol(c)
        stale = refresh_cookie(c)
        assert refresh(c).status_code == 200  # the cookie in the jar is rotated
        assert c.post(LOGOUT, headers=BROWSER).status_code == 204
        for origin in (ORIGIN, OTHER_ORIGIN):  # revoked client: nothing to protect, nothing disclosed
            c.cookies.clear()
            r = c.post(LOGOUT, headers={**BROWSER, "Origin": origin, "Cookie": f"auralis_refresh={stale}"})
            assert r.status_code == 204
            assert set_cookie(r)["auralis_refresh"]["max-age"] == "0"
        c.cookies.clear()
        r = c.post(LOGOUT, headers={**BROWSER, "Cookie": "auralis_refresh=aur_rt_" + "A" * 43})  # unknown
        assert r.status_code == 204


def test_logout_with_a_rotated_out_cookie_is_a_reuse_from_any_origin():
    """Consistent with refresh: a retired credential is evidence of theft and ends the family, whatever the origin."""
    with auth_client() as c:
        session = enrol(c)
        old = refresh_cookie(c)
        renewed = refresh(c).json()
        c.cookies.clear()
        r = c.post(LOGOUT, headers={**BROWSER, "Origin": OTHER_ORIGIN, "Cookie": f"auralis_refresh={old}"})
        assert r.status_code == 204
        assert c.get("/api/v1/identity", headers=bearer(renewed)).status_code == 401
        assert c.get("/api/v1/identity", headers=bearer(session)).status_code == 401
        assert c.app.state.runtime.auth.counters.get("refresh_reuse_detected") == 1


def test_concurrent_logout_and_refresh_leave_no_valid_credential():
    with auth_client() as c:
        enrol(c)
        cookie = refresh_cookie(c)
        service = c.app.state.runtime.auth

        async def both() -> list[object]:
            return await asyncio.gather(
                service.refresh(cookie, ORIGIN), service.end_session(cookie, ORIGIN), return_exceptions=True
            )

        results = c.portal.call(both)
        renewed = results[0]
        assert results[1] is True
        if not isinstance(renewed, BaseException):  # the refresh ran first: the logout ended its client too
            assert c.get("/api/v1/identity", headers=bearer(renewed.access_token)).status_code == 401
        assert refresh(c).status_code == 401
