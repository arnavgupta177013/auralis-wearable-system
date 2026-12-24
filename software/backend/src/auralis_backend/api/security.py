"""Deny-by-default protection of the application API (``/api/``), applied before routing.

``ApiSecurityMiddleware``
    * bounds the number of application requests in progress (503 ``service_unavailable`` with ``Retry-After``
      beyond it), so a flood of slow requests cannot exhaust the gateway; health endpoints are not counted, so
      readiness stays observable under load;
    * authenticates every ``/api/`` request with an ``Authorization: Bearer`` access credential, except the exact
      paths of the public bootstrap and refresh-cookie operations (``policy.PUBLIC_PATHS``), which check their own
      Origin, custom header and cookie. Authentication happens before routing, so an unknown path, a forgotten
      dependency or a route added later is never reachable anonymously: it answers 401, never 404 or 200;
    * repeated presentations of wrong credentials are throttled (429), without a lockout that outlives the
      bucket's refill (a request without any credential is refused with 401 and not counted);
    * WebSocket upgrades under ``/api/`` are refused except on the real-time path, whose handler admits them only
      with a single-use ticket (``auth.websocket``).

``authorized(operation_id)``
    Route dependency: the operation's scope from the matrix (``policy.OPERATION_POLICIES``) and its rate limit.
    ``verify_routes`` refuses to start an application in which any route under ``/api/`` lacks it, or any route
    outside ``/api/`` is not a known public endpoint.

``KnownParameters``
    Route dependency of every operation: a query parameter the operation does not declare, and one given twice, are
    refused (422) before anything happens, instead of being ignored. It is the last dependency of a route, so a
    request that may not use the operation at all is still answered 401, 403, 415 or 429 (section 2 of
    application-api-contract.md). ``verify_routes`` refuses a route without it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Annotated, Any, Final

from fastapi import Depends, FastAPI, Request, params
from fastapi._compat import field_annotation_is_sequence
from fastapi.dependencies.utils import get_flat_params
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute, iter_route_contexts
from starlette.routing import BaseRoute, Mount, WebSocketRoute

from ..auth.credentials import MAX_CREDENTIAL_CHARS
from ..auth.policy import (
    OPERATION_POLICIES,
    PUBLIC_PATHS,
    Authentication,
    AuthorizationRefusedError,
    Principal,
    RateClass,
    authorize,
)
from ..auth.ratelimit import retry_after_header
from ..auth.service import AuthenticationFailedError, AuthService, AuthUnavailableError
from ..contracts.api_models import API_VERSION, ErrorCode
from ..observability import OperationalEvent, get_logger, log_event
from .errors import ApiError
from .middleware import ASGIApp, Receive, Scope, Send, _header, error_payload

_log = get_logger(__name__)

API_ROOT: Final = "/api/"
PREFIX: Final = f"/api/{API_VERSION}"
REALTIME_PATH: Final = f"{PREFIX}/ws"
PRINCIPAL_KEY: Final = "auralis_principal"
#: Paths outside /api/ that may be served (anything else stops the application from starting).
PUBLIC_NON_API_PATHS: Final = frozenset(
    {"/health/live", "/health/ready", "/docs", "/docs/oauth2-redirect", "/openapi.json"}
)
#: Application requests in progress at once; more are refused with 503 rather than queued.
DEFAULT_MAX_IN_FLIGHT: Final = 32
#: Longest Authorization header considered ("Bearer " and one credential); anything longer is refused unparsed.
MAX_AUTHORIZATION_CHARS: Final = len("Bearer ") + MAX_CREDENTIAL_CHARS
AUTH_FAILURE_KEY: Final = "all_clients"
WWW_AUTHENTICATE: Final = b'Bearer realm="auralis"'
_POLICY_ATTR: Final = "_auralis_operation"


def _auth_service(scope: Scope) -> AuthService | None:
    app = scope.get("app")
    runtime = getattr(getattr(app, "state", None), "runtime", None)
    service = getattr(runtime, "auth", None)
    return service if isinstance(service, AuthService) else None


def bearer_token(header: str | None) -> str | None:
    """The credential of an ``Authorization: Bearer`` header; None when absent. Raises ``AuthenticationFailedError`` for
    a header that is present but not a single bearer credential of plausible length."""
    if header is None:
        return None
    if len(header) > MAX_AUTHORIZATION_CHARS:
        raise AuthenticationFailedError("malformed")
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not value or " " in value:
        raise AuthenticationFailedError("malformed")
    return value


async def _send(send: Send, status: int, code: ErrorCode, message: str, headers: list[tuple[bytes, bytes]]) -> None:
    payload = error_payload(code, message, retryable=code in (ErrorCode.RATE_LIMITED, ErrorCode.SERVICE_UNAVAILABLE))
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(payload)).encode()),
                *headers,
            ],
        }
    )
    await send({"type": "http.response.body", "body": payload})


class ApiSecurityMiddleware:
    def __init__(self, app: ASGIApp, *, max_in_flight: int = DEFAULT_MAX_IN_FLIGHT) -> None:
        if max_in_flight < 1:
            raise ValueError("max_in_flight must be positive")
        self.app = app
        self.max_in_flight = max_in_flight
        self.in_flight = 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if not (path.startswith(API_ROOT) or path == API_ROOT.rstrip("/")):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            if path != REALTIME_PATH:
                await send({"type": "websocket.close", "code": 4003})
                return
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":  # pragma: no cover - only http and websocket scopes reach /api/
            await self.app(scope, receive, send)
            return
        if self.in_flight >= self.max_in_flight:
            log_event(_log, OperationalEvent.AUTH_OVERLOADED, logging.WARNING, limit=self.max_in_flight)
            await _send(
                send,
                503,
                ErrorCode.SERVICE_UNAVAILABLE,
                "Too many requests in progress; retry shortly.",
                [(b"retry-after", b"1")],
            )
            return
        self.in_flight += 1
        try:
            await self._dispatch(scope, receive, send, path)
        finally:
            self.in_flight -= 1

    async def _dispatch(self, scope: Scope, receive: Receive, send: Send, path: str) -> None:
        if path.removeprefix(PREFIX) in PUBLIC_PATHS and path.startswith(PREFIX + "/"):
            await self.app(scope, receive, send)
            return
        service = _auth_service(scope)
        if service is None:  # pragma: no cover - the factory always installs the service
            await _send(send, 503, ErrorCode.SERVICE_UNAVAILABLE, "Authentication is not available.", [])
            return
        try:
            token = bearer_token(_header(scope, b"authorization"))
            principal = service.authenticate(token)
        except AuthUnavailableError as e:
            log_event(_log, OperationalEvent.AUTH_DENIED, logging.WARNING, reason=e.reason, status=503)
            await _send(
                send,
                503,
                ErrorCode.SERVICE_UNAVAILABLE,
                "Authentication is temporarily unavailable.",
                [(b"retry-after", b"5")],
            )
            return
        except AuthenticationFailedError as e:
            service.counters.add("authentications_refused")
            # Only a presented, wrong credential counts towards the throttle (guessing); a missing one cannot guess.
            wait = 0.0 if e.reason == "missing" else service.limiter.take(RateClass.AUTH_FAILURE, AUTH_FAILURE_KEY)
            if wait:
                service.counters.add("rate_limited")
                log_event(_log, OperationalEvent.AUTH_RATE_LIMITED, logging.WARNING, rate_class="auth_failure")
                await _send(
                    send,
                    429,
                    ErrorCode.RATE_LIMITED,
                    "Too many failed authentications; retry later.",
                    [(b"retry-after", retry_after_header(wait).encode())],
                )
                return
            log_event(_log, OperationalEvent.AUTH_DENIED, reason=e.reason, status=401)
            await _send(
                send,
                401,
                ErrorCode.UNAUTHENTICATED,
                "A valid access credential is required (Authorization: Bearer).",
                [(b"www-authenticate", WWW_AUTHENTICATE)],
            )
            return
        scope.setdefault("state", {})[PRINCIPAL_KEY] = principal
        await self.app(scope, receive, send)


def current_principal(request: Request) -> Principal | None:
    principal = request.scope.get("state", {}).get(PRINCIPAL_KEY)
    return principal if isinstance(principal, Principal) else None


def authorized(operation_id: str) -> Callable[[Request], Principal]:
    """Dependency for a bearer operation: the authenticated principal, once the scope from the matrix and the rate
    limit allow the call (403 ``forbidden``; 429 ``rate_limited`` with ``Retry-After``)."""
    policy = OPERATION_POLICIES[operation_id]
    if policy.authentication is not Authentication.BEARER:
        raise ValueError(f"{operation_id} is not a bearer operation")

    def dependency(request: Request) -> Principal:
        principal = current_principal(request)
        if principal is None:  # the middleware authenticates every bearer path; never reached unauthenticated
            raise ApiError(401, ErrorCode.UNAUTHENTICATED, "A valid access credential is required.")
        service: AuthService = request.app.state.runtime.auth
        try:
            authorize(principal, policy)
        except AuthorizationRefusedError as e:
            log_event(
                _log,
                OperationalEvent.AUTH_DENIED,
                logging.WARNING if policy.sensitive else logging.INFO,
                reason=e.reason,
                operation=operation_id,
                client=principal.client_id,
                status=403,
            )
            raise ApiError(403, ErrorCode.FORBIDDEN, "The credential does not grant this operation.") from None
        wait = service.limiter.take(policy.rate_class, principal.client_id)
        if wait:
            service.counters.add("rate_limited")
            log_event(
                _log,
                OperationalEvent.AUTH_RATE_LIMITED,
                logging.WARNING,
                rate_class=policy.rate_class.value,
                operation=operation_id,
                client=principal.client_id,
            )
            raise ApiError(
                429,
                ErrorCode.RATE_LIMITED,
                "Rate limit reached; retry later.",
                retryable=True,
                headers={"Retry-After": retry_after_header(wait)},
            )
        return principal

    setattr(dependency, _POLICY_ATTR, operation_id)
    return dependency


async def known_parameters(request: Request) -> None:
    """Refuse a query parameter the operation does not declare, and one given twice unless it is declared as a list.
    What is declared is read from the route itself. The name is the client's input, so the error does not repeat
    it."""
    several = {
        p.alias: field_annotation_is_sequence(p.field_info.annotation)
        for p in request.scope["route"].dependant.query_params
    }
    names = [name for name, _ in request.query_params.multi_items()]
    errors = []
    if not several.keys() >= set(names):
        errors.append({"type": "extra_forbidden", "loc": ("query",), "msg": "Unknown query parameter"})
    single = [name for name in names if not several.get(name)]
    if len(single) != len(set(single)):
        errors.append({"type": "repeated_parameter", "loc": ("query",), "msg": "Query parameter given twice"})
    if errors:
        raise RequestValidationError(errors)


#: Declared after the dependency that admits the request (``authorized``, or the browser protections).
KnownParameters = Annotated[None, Depends(known_parameters)]


def _query_problems(route: APIRoute) -> list[str]:
    """Every operation checks its query, as its last dependency, and declares its parameters where the check sees
    them: one by one, on the handler."""
    dependant = route.dependant
    problems = []
    if not dependant.dependencies or dependant.dependencies[-1].call is not known_parameters:
        problems.append(f"{route.operation_id} does not check its query parameters last")
    # What FastAPI reads from the query, those of dependencies included; a model is replaced by its fields.
    read = [p for p in get_flat_params(dependant) if isinstance(p.field_info, params.Query)]
    if {id(p) for p in read} != {id(p) for p in dependant.query_params}:
        problems.append(f"{route.operation_id} declares query parameters outside its handler")
    return problems


def _route_operation(route: APIRoute) -> str | None:
    for dep in route.dependant.dependencies:
        op = getattr(dep.call, _POLICY_ATTR, None)
        if op is not None:
            return str(op)
    return None


class RouteSecurityError(RuntimeError):
    """A served route is not covered by the authorisation matrix; the application does not start."""


def verify_routes(app: FastAPI) -> None:
    """Every route under /api/ must be an implemented operation of the matrix, with matching method and path, and
    every bearer operation must carry its ``authorized`` dependency; every operation must check its query parameters.
    Routes outside /api/ must be known public endpoints. Raises ``RouteSecurityError``."""
    problems: list[str] = []
    # Included routers are resolved lazily by FastAPI; the route contexts are the routes as they are served
    # (prefix applied), whatever the nesting.
    for context in iter_route_contexts(app.routes):
        problems += _route_problems(context.original_route, context.path or "")
    if problems:
        raise RouteSecurityError("; ".join(problems))


def _route_problems(route: BaseRoute, path: str) -> list[str]:
    if isinstance(route, Mount):
        return [f"mounted application at {path} is not allowed"]
    if not path.startswith(API_ROOT):
        return [] if path in PUBLIC_NON_API_PATHS else [f"{path} is not a known public endpoint"]
    if isinstance(route, WebSocketRoute):
        return [] if path == REALTIME_PATH else [f"websocket {path} is not the real-time path"]
    if not isinstance(route, APIRoute):
        return [f"{path} is not an API route"]
    policy = OPERATION_POLICIES.get(route.operation_id or "")
    if policy is None:
        return [f"{path} has no operation policy"]
    problems: list[str] = []
    if policy.status != "implemented":
        problems.append(f"{policy.operation_id} is served but marked planned")
    if PREFIX + policy.path != path or route.methods != {policy.method}:
        problems.append(f"{policy.operation_id} is served at {sorted(route.methods or ())} {path}")
    guarded = _route_operation(route)
    if policy.authentication is Authentication.BEARER and guarded != policy.operation_id:
        problems.append(f"{policy.operation_id} lacks its authorisation dependency")
    if policy.authentication is not Authentication.BEARER and guarded is not None:
        problems.append(f"{policy.operation_id} is public but carries a bearer dependency")
    return problems + _query_problems(route)


def openapi_extra(operation_id: str) -> dict[str, Any]:
    """OpenAPI markers of a served operation (status, authentication, required scope)."""
    policy = OPERATION_POLICIES[operation_id]
    extra: dict[str, Any] = {
        "x-implementation-status": "implemented",
        "x-authentication": policy.authentication.value,
        "x-rate-class": policy.rate_class.value,
    }
    if policy.scope is not None:
        extra["x-required-scope"] = policy.scope.value
        extra["security"] = [{"localBearer": [policy.scope.value]}]
    elif policy.authentication is Authentication.REFRESH_COOKIE:
        extra["security"] = [{"refreshCookie": []}]
    else:
        extra["security"] = []
    return extra
