"""Session history, historical telemetry and annotation operations (application-api-contract.md section 1.3).

Every operation is a bearer operation of the authorisation matrix (``auth/policy.py``): the scope and rate limit are
checked by ``authorized`` before the handler runs, the device and data-origin checks by ``SessionService`` (an
inaccessible session is answered exactly like an unknown one, ``404 session_not_found``).

Lists answer the page the service already validated and serialised on its worker thread. Unknown and repeated query
parameters are refused: a misspelt filter must not silently return more than was asked for.
"""

from __future__ import annotations

from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter, Depends, Path, Query, Request, Response, status
from fastapi.exceptions import RequestValidationError

from ..auth.policy import Principal
from ..contracts.api_models import ErrorCode, ErrorResponse, Page
from ..contracts.session_models import AnnotationCreate, SubmittedTimestamp
from ..domain.application import RecordingSession
from ..domain.common import DataOrigin
from ..domain.events import UserAnnotation
from ..domain.records import DeviceEventRecord, DeviceStatusRecord, InferenceWindowRecord
from ..domain.sessions import DataGap
from ..sessions.service import (
    AnnotationKeyReusedError,
    AnnotationLimitReachedError,
    ConsentRequiredError,
    HistoryCursorError,
    HistoryUnavailableError,
    SessionHistoryError,
    SessionNotFoundError,
    SessionQuery,
    SessionService,
)
from .auth import ERRORS
from .devices import DEVICE_ID_PATTERN, Cursor, IdempotencyKey, Limit
from .errors import ApiError
from .security import PREFIX, KnownParameters, authorized, openapi_extra

router = APIRouter(prefix=PREFIX, tags=["sessions"])

SessionPath = Annotated[str, Path(pattern=r"^ses_[0-9a-z]{20,40}$", description="Recording session identifier.")]
_JSON: Final = "application/json"


def _service(request: Request) -> SessionService:
    service: SessionService = request.app.state.runtime.sessions
    return service


#: Refusals with one fixed answer: type -> (status, code, message).
_REFUSALS: Final[dict[type[SessionHistoryError], tuple[int, ErrorCode, str]]] = {
    SessionNotFoundError: (404, ErrorCode.SESSION_NOT_FOUND, "No such recording session."),
    ConsentRequiredError: (
        403,
        ErrorCode.CONSENT_REQUIRED,
        "The local user has not consented to local storage. Nothing was stored.",
    ),
    AnnotationKeyReusedError: (
        422,
        ErrorCode.IDEMPOTENCY_KEY_REUSED,
        "This Idempotency-Key was used with a different request.",
    ),
}


def history_error(e: SessionHistoryError) -> ApiError:
    """The HTTP form of a refusal by the session service."""
    fixed = _REFUSALS.get(type(e))
    if fixed is not None:
        return ApiError(*fixed)
    if isinstance(e, AnnotationLimitReachedError):
        message = {
            "annotation_session_limit_reached": "This session holds the maximum number of annotations.",
            "annotation_storage_limit_reached": "The storage allocated to annotations is used up.",
        }[e.reason]
        return ApiError(409, ErrorCode(e.reason), f"{message} Nothing was stored.")
    if isinstance(e, HistoryCursorError):
        return (
            ApiError(410, ErrorCode.CURSOR_EXPIRED, "The cursor has expired; start from the first page.")
            if e.reason == "cursor_expired"
            else ApiError(400, ErrorCode.CURSOR_INVALID, "The cursor is not valid.")
        )
    if isinstance(e, HistoryUnavailableError):
        permanent = {
            "storage_disabled": "Session history requires the encrypted store, which is disabled.",
            "storage_full": "The gateway's storage limit is reached; nothing was stored.",
        }.get(e.reason)
        if permanent is not None:
            return ApiError(503, ErrorCode.SERVICE_UNAVAILABLE, permanent)
        return ApiError(
            503,
            ErrorCode.SERVICE_UNAVAILABLE,
            "Session history is temporarily unavailable.",
            retryable=True,
            headers={"Retry-After": "5"},
        )
    raise e  # pragma: no cover - every SessionHistoryError subtype is mapped above


def _doc(description: str) -> dict[str, Any]:
    return {"model": ErrorResponse, "description": description}


COMMON_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    **ERRORS,
    503: _doc("service_unavailable (storage disabled, full or unavailable)"),
}
NOT_FOUND_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {404: _doc("session_not_found")}
_PAGED: Final[dict[int | str, dict[str, Any]]] = {
    400: _doc("malformed_request, untrusted_host, cursor_invalid"),
    410: _doc("cursor_expired"),
}


@router.get(
    "/sessions",
    operation_id="list_sessions",
    summary="Recording sessions (one per observed device boot), newest first",
    response_model=Page[RecordingSession],
    responses={**COMMON_RESPONSES, **_PAGED},
    openapi_extra=openapi_extra("list_sessions"),
)
async def list_sessions(
    *,
    request: Request,
    principal: Annotated[Principal, Depends(authorized("list_sessions"))],
    _known: KnownParameters,
    device_id: Annotated[str | None, Query(pattern=DEVICE_ID_PATTERN)] = None,
    started_after: Annotated[
        SubmittedTimestamp | None, Query(description="Sessions whose first record was received at or after this.")
    ] = None,
    started_before: Annotated[
        SubmittedTimestamp | None,
        Query(description="Sessions whose first record was received before this; later than started_after."),
    ] = None,
    origin: Annotated[
        Literal["device_live", "device_synthetic", "simulated"] | None,
        Query(description="Omitted: device_live only. Synthetic and simulated sessions are listed only if named."),
    ] = None,
    cursor: Cursor = None,
    limit: Limit = 50,
) -> Response:
    """Ordered by ``first_received_at`` (gateway clock), newest first. Only sessions of devices and origins the
    credential may access; a device it may not access yields an empty page, like an unknown one."""
    if started_after is not None and started_before is not None and started_after >= started_before:
        loc, msg = ("query", "started_before"), "must be later than started_after"
        raise RequestValidationError([{"type": "invalid_range", "loc": loc, "msg": msg}])
    query = SessionQuery(device_id, started_after, started_before, None if origin is None else DataOrigin(origin))
    try:
        body = await _service(request).list_sessions(principal, query, cursor, limit)
    except SessionHistoryError as e:
        raise history_error(e) from None
    return Response(body, media_type=_JSON)


@router.get(
    "/sessions/{session_id}",
    operation_id="get_session",
    summary="One recording session with its coverage",
    response_model=RecordingSession,
    responses={**COMMON_RESPONSES, **NOT_FOUND_RESPONSES},
    openapi_extra=openapi_extra("get_session"),
)
async def get_session(
    *,
    request: Request,
    session_id: SessionPath,
    principal: Annotated[Principal, Depends(authorized("get_session"))],
    _known: KnownParameters,
) -> RecordingSession:
    """``open`` says whether records of this boot can still arrive, not that the device is connected. A session has
    no recorded end: ``last_received_at`` is the last record the gateway received."""
    try:
        return await _service(request).get_session(principal, session_id)
    except SessionHistoryError as e:
        raise history_error(e) from None


@router.get(
    "/sessions/{session_id}/inferences",
    operation_id="list_session_inferences",
    summary="Inference windows in device sequence order (features, score, decision, signal quality, validity)",
    response_model=Page[InferenceWindowRecord],
    responses={**COMMON_RESPONSES, **_PAGED, **NOT_FOUND_RESPONSES},
    openapi_extra=openapi_extra("list_session_inferences"),
)
async def list_session_inferences(
    *,
    request: Request,
    session_id: SessionPath,
    principal: Annotated[Principal, Depends(authorized("list_session_inferences"))],
    _known: KnownParameters,
    state: Annotated[Literal["valid", "withheld", "not_ready"] | None, Query()] = None,
    cursor: Cursor = None,
    limit: Limit = 200,
) -> Response:
    """As the device reported them: nothing is recomputed, and a value the device withheld is null, never zero. Two
    windows with the same ``record_key`` are a conflicting re-delivery the gateway kept."""
    try:
        body = await _service(request).inferences(principal, session_id, state, cursor, limit)
    except SessionHistoryError as e:
        raise history_error(e) from None
    return Response(body, media_type=_JSON)


@router.get(
    "/sessions/{session_id}/device-status",
    operation_id="list_session_status",
    summary="Device status records (reliability, calibration, sensors, alert manager, power)",
    response_model=Page[DeviceStatusRecord],
    responses={**COMMON_RESPONSES, **_PAGED, **NOT_FOUND_RESPONSES},
    openapi_extra=openapi_extra("list_session_status"),
)
async def list_session_status(
    *,
    request: Request,
    session_id: SessionPath,
    principal: Annotated[Principal, Depends(authorized("list_session_status"))],
    _known: KnownParameters,
    cursor: Cursor = None,
    limit: Limit = 200,
) -> Response:
    """Ordered by the device time at which each status was built (status records have no device sequence)."""
    try:
        body = await _service(request).status(principal, session_id, cursor, limit)
    except SessionHistoryError as e:
        raise history_error(e) from None
    return Response(body, media_type=_JSON)


@router.get(
    "/sessions/{session_id}/events",
    operation_id="list_session_events",
    summary="Device events (reliability, alert, faults, calibration, power interlock, button marker)",
    response_model=Page[DeviceEventRecord],
    responses={**COMMON_RESPONSES, **_PAGED, **NOT_FOUND_RESPONSES},
    openapi_extra=openapi_extra("list_session_events"),
)
async def list_session_events(
    *,
    request: Request,
    session_id: SessionPath,
    principal: Annotated[Principal, Depends(authorized("list_session_events"))],
    _known: KnownParameters,
    kind: Annotated[str | None, Query(pattern=r"^[a-z_]+$")] = None,
    cursor: Cursor = None,
    limit: Limit = 200,
) -> Response:
    """In device event sequence order. ``kind`` is an event payload kind; one no event has yields an empty page."""
    try:
        body = await _service(request).events(principal, session_id, kind, cursor, limit)
    except SessionHistoryError as e:
        raise history_error(e) from None
    return Response(body, media_type=_JSON)


@router.get(
    "/sessions/{session_id}/gaps",
    operation_id="list_session_gaps",
    summary="Intervals and counts the gateway did not observe; never filled or interpolated",
    response_model=Page[DataGap],
    responses={**COMMON_RESPONSES, **_PAGED, **NOT_FOUND_RESPONSES},
    openapi_extra=openapi_extra("list_session_gaps"),
)
async def list_session_gaps(
    *,
    request: Request,
    session_id: SessionPath,
    principal: Annotated[Principal, Depends(authorized("list_session_gaps"))],
    _known: KnownParameters,
    cursor: Cursor = None,
    limit: Limit = 200,
) -> Response:
    """In the order the gateway detected and committed them. A null count, sequence bound or duration is unknown."""
    try:
        body = await _service(request).gaps(principal, session_id, cursor, limit)
    except SessionHistoryError as e:
        raise history_error(e) from None
    return Response(body, media_type=_JSON)


@router.get(
    "/sessions/{session_id}/annotations",
    operation_id="list_session_annotations",
    summary="User annotations of a session",
    response_model=Page[UserAnnotation],
    responses={**COMMON_RESPONSES, **_PAGED, **NOT_FOUND_RESPONSES},
    openapi_extra=openapi_extra("list_session_annotations"),
)
async def list_session_annotations(
    *,
    request: Request,
    session_id: SessionPath,
    principal: Annotated[Principal, Depends(authorized("list_session_annotations"))],
    _known: KnownParameters,
    cursor: Cursor = None,
    limit: Limit = 200,
) -> Response:
    """In the order they were added. The text is exactly what the user entered: display it as text, never as HTML."""
    try:
        body = await _service(request).annotations(principal, session_id, cursor, limit)
    except SessionHistoryError as e:
        raise history_error(e) from None
    return Response(body, media_type=_JSON)


@router.post(
    "/sessions/{session_id}/annotations",
    operation_id="create_session_annotation",
    summary="Add a user annotation (context, never a label for the model)",
    status_code=status.HTTP_201_CREATED,
    response_model=UserAnnotation,
    responses={
        **COMMON_RESPONSES,
        **NOT_FOUND_RESPONSES,
        403: _doc("forbidden, consent_required"),
        409: _doc("annotation_session_limit_reached, annotation_storage_limit_reached"),
        422: _doc("request_validation_failed, idempotency_key_reused"),
    },
    openapi_extra=openapi_extra("create_session_annotation"),
)
async def create_session_annotation(
    *,
    request: Request,
    response: Response,
    session_id: SessionPath,
    body: AnnotationCreate,
    principal: Annotated[Principal, Depends(authorized("create_session_annotation"))],
    _known: KnownParameters,
    idempotency_key: IdempotencyKey = None,
) -> UserAnnotation:
    """Needs the user's consent to local storage. Answers 201; ``Location`` is the session's annotation list (an
    annotation has no resource of its own). The gateway assigns ``annotation_id`` and ``created_at``. Annotations cannot
    be changed or deleted singly.
    A session holds at most 1000 annotations, and all annotations share a fixed storage allocation: when either is
    used up the request is refused with 409, a repeat of an earlier request (same key) is still answered."""
    try:
        outcome = await _service(request).create_annotation(principal, session_id, body, idempotency_key)
    except SessionHistoryError as e:
        raise history_error(e) from None
    response.status_code = outcome.status_code
    response.headers["Location"] = f"{PREFIX}/sessions/{session_id}/annotations"
    return outcome.annotation
