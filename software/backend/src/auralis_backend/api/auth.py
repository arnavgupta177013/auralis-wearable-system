"""Authentication, identity and real-time ticket operations (ADR-B11; application-api-contract.md section 4.1).

Browser protections of the operations that run without a bearer credential (enrolment, refresh, logout):

* ``Origin`` must equal one of the configured origins exactly (no pattern, no ``null``), and a browser's
  ``Sec-Fetch-Site: cross-site`` is refused;
* the custom header ``X-Auralis-Request: 1`` is required: a cross-site form or a simple request cannot set it, and a
  cross-origin script cannot send it without a CORS preflight that only the configured origins pass;
* request bodies must be ``application/json`` (415 otherwise);
* the refresh credential travels only in the ``auralis_refresh`` cookie: ``HttpOnly`` (no script can read it),
  ``SameSite=Strict``, ``Path=/api/v1/auth/session`` (sent to refresh and logout only), ``Secure`` when TLS is
  configured, ``Max-Age`` the session's remaining absolute lifetime.

Responses carry ``Cache-Control: no-store`` (``RequestContextMiddleware``). No response body or header ever carries
the refresh credential or an enrolment code.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Final

from fastapi import APIRouter, Cookie, Depends, Path, Request, Response, status

from ..auth.credentials import Scope
from ..auth.policy import Principal, RateClass
from ..auth.ratelimit import retry_after_header
from ..auth.repository import ClientRecord
from ..auth.service import (
    AuthenticationFailedError,
    AuthError,
    AuthLimitReachedError,
    AuthService,
    AuthUnavailableError,
    ClientNotFoundError,
    EnrolmentRefusedError,
    IssuedSession,
    OriginRefusedError,
    RefreshRefusedError,
)
from ..contracts.api_models import ErrorCode, ErrorResponse
from ..contracts.auth_models import (
    CLIENT_ID_PATTERN,
    AuthClient,
    AuthSession,
    EnrolmentCodeReceipt,
    EnrolmentCodeRequest,
    EnrolmentRequest,
    LocalIdentity,
    RealtimeTicket,
)
from ..observability import OperationalEvent, get_logger, log_event
from .errors import ApiError
from .security import PREFIX, KnownParameters, authorized, openapi_extra

_log = get_logger(__name__)

REFRESH_COOKIE: Final = "auralis_refresh"
REFRESH_COOKIE_PATH: Final = f"{PREFIX}/auth/session"
CSRF_HEADER: Final = "x-auralis-request"
#: The ``token_type`` of every issued session (RFC 6750 scheme name; not a credential).
AUTH_SCHEME: Final = "Bearer"
BOOTSTRAP_KEY: Final = "bootstrap"

router = APIRouter(prefix=PREFIX)

ERRORS: Final[dict[int | str, dict[str, Any]]] = {
    400: {"model": ErrorResponse, "description": "malformed_request, untrusted_host"},
    401: {"model": ErrorResponse, "description": "unauthenticated (WWW-Authenticate: Bearer)"},
    403: {"model": ErrorResponse, "description": "forbidden"},
    413: {"model": ErrorResponse, "description": "payload_too_large"},
    422: {"model": ErrorResponse, "description": "request_validation_failed"},
    429: {"model": ErrorResponse, "description": "rate_limited (Retry-After)"},
    500: {"model": ErrorResponse, "description": "internal_error"},
    503: {"model": ErrorResponse, "description": "service_unavailable (Retry-After)"},
}
BROWSER_ERRORS: Final[dict[int | str, dict[str, Any]]] = {
    **ERRORS,
    415: {"model": ErrorResponse, "description": "unsupported_media_type"},
}
#: Refusal type -> (status, code, message). 503, 429 and 409 are built in ``_fail``.
_REFUSALS: Final[dict[type[AuthError], tuple[int, ErrorCode, str]]] = {
    OriginRefusedError: (403, ErrorCode.FORBIDDEN, "This origin may not use this credential."),
    ClientNotFoundError: (404, ErrorCode.NOT_FOUND, "No such client."),
    RefreshRefusedError: (401, ErrorCode.UNAUTHENTICATED, "The session has ended; enrol again."),
    EnrolmentRefusedError: (401, ErrorCode.UNAUTHENTICATED, "The enrolment code is not valid."),
    AuthenticationFailedError: (401, ErrorCode.UNAUTHENTICATED, "A valid credential is required."),
}


def _service(request: Request) -> AuthService:
    service: AuthService = request.app.state.runtime.auth
    return service


def _fail(e: AuthError) -> ApiError:
    """The HTTP form of a refusal. Messages are generic; the reason is logged (never a credential)."""
    if isinstance(e, AuthUnavailableError):
        return ApiError(
            503,
            ErrorCode.SERVICE_UNAVAILABLE,
            "Authentication is temporarily unavailable.",
            retryable=True,
            headers={"Retry-After": "5"},
        )
    if isinstance(e, AuthLimitReachedError):
        if e.retry_after_s is None:
            return ApiError(409, ErrorCode.CONFLICT, "The limit of enrolled clients is reached; revoke a client first.")
        return ApiError(
            429,
            ErrorCode.RATE_LIMITED,
            "Too many outstanding requests of this kind; retry later.",
            retryable=True,
            headers={"Retry-After": retry_after_header(e.retry_after_s)},
        )
    status_code, code, message = _REFUSALS[type(e)]
    return ApiError(status_code, code, message)


def _refused(operation: str, e: AuthError) -> ApiError:
    error = _fail(e)
    log_event(
        _log,
        OperationalEvent.AUTH_DENIED,
        logging.WARNING if isinstance(e, (RefreshRefusedError, OriginRefusedError)) else logging.INFO,
        operation=operation,
        reason=e.reason,
        status=error.status,
    )
    return error


def browser_origin(request: Request, *, json_body: bool) -> str:
    """The request's exact allowed Origin, once the browser protections pass (403 / 415 otherwise). Used as a
    dependency (``browser_json``, ``browser_request``) so it runs before the body is validated: a cross-site or
    non-JSON request is refused as such, never reported as a validation error."""
    service = _service(request)
    origin = request.headers.get("origin")
    if origin is None or origin not in service.allowed_origins:
        raise ApiError(403, ErrorCode.FORBIDDEN, "The request origin is not allowed.")
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise ApiError(403, ErrorCode.FORBIDDEN, "Cross-site requests are not allowed.")
    if request.headers.get(CSRF_HEADER) != "1":
        raise ApiError(403, ErrorCode.FORBIDDEN, "The X-Auralis-Request: 1 header is required.")
    if json_body:
        media = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if media != "application/json":
            raise ApiError(415, ErrorCode.UNSUPPORTED_MEDIA_TYPE, "The request body must be application/json.")
    return origin


def browser_json(request: Request) -> str:
    return browser_origin(request, json_body=True)


def browser_request(request: Request) -> str:
    return browser_origin(request, json_body=False)


BrowserJson = Annotated[str, Depends(browser_json)]
BrowserRequest = Annotated[str, Depends(browser_request)]


def _throttle(request: Request, rate_class: RateClass, key: str = BOOTSTRAP_KEY) -> None:
    service = _service(request)
    wait = service.limiter.take(rate_class, key)
    if wait:
        service.counters.add("rate_limited")
        log_event(_log, OperationalEvent.AUTH_RATE_LIMITED, logging.WARNING, rate_class=rate_class.value)
        raise ApiError(
            429,
            ErrorCode.RATE_LIMITED,
            "Rate limit reached; retry later.",
            retryable=True,
            headers={"Retry-After": retry_after_header(wait)},
        )


def _secure_cookie(request: Request) -> bool:
    return request.app.state.runtime.settings.tls_certfile is not None


def set_refresh_cookie(request: Request, response: Response, issued: IssuedSession) -> None:
    response.set_cookie(
        REFRESH_COOKIE,
        issued.refresh_token,
        max_age=issued.refresh_cookie_max_age_s,
        path=REFRESH_COOKIE_PATH,
        secure=_secure_cookie(request),
        httponly=True,
        samesite="strict",
    )


def clear_refresh_cookie(request: Request, response: Response) -> None:
    response.delete_cookie(
        REFRESH_COOKIE, path=REFRESH_COOKIE_PATH, secure=_secure_cookie(request), httponly=True, samesite="strict"
    )


def refresh_cookie_cleared(request: Request) -> str:
    """The ``Set-Cookie`` value that removes the refresh cookie (for error responses, built by the handlers)."""
    carrier = Response()
    clear_refresh_cookie(request, carrier)
    return carrier.headers["set-cookie"]


def _scopes(scopes: frozenset[Scope]) -> list[str]:
    return sorted(s.value for s in scopes)


def _session_body(issued: IssuedSession) -> AuthSession:
    return AuthSession.model_validate(
        {
            "access_token": issued.access_token,
            "token_type": AUTH_SCHEME,
            "expires_at": issued.access_expires_at,
            "expires_in_s": issued.access_expires_in_s,
            "scopes": _scopes(issued.client.scopes),
            "client_id": issued.client.client_id,
            "refresh_expires_at": issued.refresh_expires_at,
        }
    )


def _client_view(service: AuthService, rec: ClientRecord) -> AuthClient:
    return AuthClient.model_validate(
        {
            "client_id": rec.client_id,
            "label": rec.label,
            "scopes": _scopes(rec.scopes),
            "origin": rec.origin,
            "created_at": rec.created_at,
            "refreshed_at": rec.refreshed_at,
            "refresh_expires_at": rec.idle_expires_at(service.policy),
            "state": service.client_state(rec),
            "revoke_reason": rec.revoke_reason,
        }
    )


# ----------------------------------------------------------------------------------------- enrolment
@router.post(
    "/auth/enrolment-codes",
    operation_id="request_enrolment_code",
    summary="Show a one-time enrolment code on the gateway console",
    tags=["authentication"],
    status_code=status.HTTP_202_ACCEPTED,
    response_model=EnrolmentCodeReceipt,
    responses=BROWSER_ERRORS,
    openapi_extra=openapi_extra("request_enrolment_code"),
)
async def request_enrolment_code(
    request: Request, origin: BrowserJson, _known: KnownParameters, body: EnrolmentCodeRequest
) -> EnrolmentCodeReceipt:
    """Public bootstrap: requires an allowed Origin, X-Auralis-Request: 1 and a JSON body. The code is written to the
    gateway console only; the response carries a reference to match it."""
    _throttle(request, RateClass.ENROLMENT_CODE)
    scopes = None if body.scopes is None else frozenset(Scope(s) for s in body.scopes)
    try:
        receipt = _service(request).request_enrolment_code(body.label, scopes, origin)
    except AuthError as e:
        raise _refused("request_enrolment_code", e) from None
    return EnrolmentCodeReceipt(code_ref=receipt.code_ref, expires_at=receipt.expires_at, delivery="gateway_console")


@router.post(
    "/auth/enrolment",
    operation_id="enrol_client",
    summary="Exchange an enrolment code for a session",
    tags=["authentication"],
    status_code=status.HTTP_201_CREATED,
    response_model=AuthSession,
    responses={**BROWSER_ERRORS, 409: {"model": ErrorResponse, "description": "conflict (client limit)"}},
    openapi_extra=openapi_extra("enrol_client"),
)
async def enrol_client(
    request: Request, response: Response, origin: BrowserJson, _known: KnownParameters, body: EnrolmentRequest
) -> AuthSession:
    """Public bootstrap: the code must come from the same origin that requested it. Sets the refresh cookie."""
    _throttle(request, RateClass.ENROLMENT)
    try:
        issued = await _service(request).enrol(body.code, origin)
    except AuthError as e:
        raise _refused("enrol_client", e) from None
    set_refresh_cookie(request, response, issued)
    return _session_body(issued)


# ------------------------------------------------------------------------------------------- session
@router.post(
    "/auth/session/refresh",
    operation_id="refresh_session",
    summary="Renew the access credential (rotates the refresh cookie)",
    tags=["authentication"],
    response_model=AuthSession,
    responses=BROWSER_ERRORS,
    openapi_extra=openapi_extra("refresh_session"),
)
async def refresh_session(
    request: Request,
    response: Response,
    origin: BrowserRequest,
    _known: KnownParameters,
    auralis_refresh: Annotated[str | None, Cookie(include_in_schema=False)] = None,
) -> AuthSession:
    """Requires the refresh cookie, the client's own Origin and X-Auralis-Request: 1. A rotated-out refresh
    credential ends the session (theft is assumed); the cookie is then cleared."""
    _throttle(request, RateClass.REFRESH)
    try:
        issued = await _service(request).refresh(auralis_refresh, origin)
    except RefreshRefusedError as e:
        error = _refused("refresh_session", e)
        error.headers = {**(error.headers or {}), "Set-Cookie": refresh_cookie_cleared(request)}
        raise error from None
    except AuthError as e:
        raise _refused("refresh_session", e) from None
    set_refresh_cookie(request, response, issued)
    return _session_body(issued)


@router.post(
    "/auth/session/logout",
    operation_id="end_session",
    summary="End the session (revokes the client; clears the cookie)",
    tags=["authentication"],
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    responses=BROWSER_ERRORS,
    openapi_extra=openapi_extra("end_session"),
)
async def end_session(
    request: Request,
    origin: BrowserRequest,
    _known: KnownParameters,
    auralis_refresh: Annotated[str | None, Cookie(include_in_schema=False)] = None,
) -> Response:
    """Requires the client's own Origin and X-Auralis-Request: 1 (like refresh). Idempotent: answers 204 whether or not
    a session existed, and clears the cookie. From another configured origin it answers 403 and changes nothing, the
    cookie included (two frontends on one host share the cookie). Every credential of the client stops working."""
    _throttle(request, RateClass.REFRESH)
    try:
        await _service(request).end_session(auralis_refresh, origin)
    except AuthError as e:
        raise _refused("end_session", e) from None
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    clear_refresh_cookie(request, response)
    return response


# -------------------------------------------------------------------------------------- administration
@router.get(
    "/auth/clients",
    operation_id="list_auth_clients",
    summary="List enrolled clients",
    tags=["authentication"],
    response_model=list[AuthClient],
    responses=ERRORS,
    openapi_extra=openapi_extra("list_auth_clients"),
)
async def list_auth_clients(
    request: Request, principal: Annotated[Principal, Depends(authorized("list_auth_clients"))], _known: KnownParameters
) -> list[AuthClient]:
    """Requires admin. No credential or digest is returned."""
    service = _service(request)
    try:
        records = await service.list_clients()
    except AuthError as e:
        raise _refused("list_auth_clients", e) from None
    return [_client_view(service, r) for r in records]


@router.post(
    "/auth/clients/{client_id}/revocation",
    operation_id="revoke_auth_client",
    summary="Revoke an enrolled client",
    tags=["authentication"],
    response_model=AuthClient,
    responses={**ERRORS, 404: {"model": ErrorResponse, "description": "not_found"}},
    openapi_extra=openapi_extra("revoke_auth_client"),
)
async def revoke_auth_client(
    request: Request,
    client_id: Annotated[str, Path(pattern=CLIENT_ID_PATTERN)],
    principal: Annotated[Principal, Depends(authorized("revoke_auth_client"))],
    _known: KnownParameters,
) -> AuthClient:
    """Requires admin. Idempotent. Every credential and ticket of the client stops working on its next use."""
    service = _service(request)
    try:
        rec = await service.revoke(client_id, principal)
    except AuthError as e:
        raise _refused("revoke_auth_client", e) from None
    return _client_view(service, rec)


# ------------------------------------------------------------------------------------ identity, realtime
@router.get(
    "/identity",
    operation_id="get_local_identity",
    summary="Local operator identity and credential scopes",
    tags=["identity"],
    response_model=LocalIdentity,
    responses=ERRORS,
    openapi_extra=openapi_extra("get_local_identity"),
)
async def get_local_identity(
    principal: Annotated[Principal, Depends(authorized("get_local_identity"))],
    _known: KnownParameters,
) -> LocalIdentity:
    return LocalIdentity.model_validate(
        {
            "mode": "local_single_user",
            "authenticated": True,
            "token_expires_at": principal.credential_expires_at,
            "scopes": _scopes(principal.scopes),
        }
    )


@router.post(
    "/realtime/tickets",
    operation_id="create_realtime_ticket",
    summary="Single-use ticket for opening the WebSocket (keeps the bearer credential out of URLs)",
    tags=["realtime"],
    status_code=status.HTTP_201_CREATED,
    response_model=RealtimeTicket,
    responses=ERRORS,
    openapi_extra=openapi_extra("create_realtime_ticket"),
)
async def create_realtime_ticket(
    request: Request,
    principal: Annotated[Principal, Depends(authorized("create_realtime_ticket"))],
    _known: KnownParameters,
) -> RealtimeTicket:
    """Valid for 30 s, once, from the client's own origin. The real-time stream itself is not served yet."""
    try:
        issued = _service(request).issue_ticket(principal)
    except AuthError as e:
        raise _refused("create_realtime_ticket", e) from None
    return RealtimeTicket(ticket=issued.ticket, expires_at=issued.expires_at)
