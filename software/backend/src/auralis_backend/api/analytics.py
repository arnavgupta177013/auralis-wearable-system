"""Session analytics and trend operations (application-api-contract.md section 1.4).

Bearer operations of the authorisation matrix, like the session operations (``api/sessions.py``). Both need the local
user's consent to analytics (``analytics/consent.py``) and answer 403 ``consent_required`` without it. This release
records no consent, so an application as it is served refuses both.
"""

from __future__ import annotations

from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.exceptions import RequestValidationError

from ..analytics.rules import MAX_BUCKETS, MAX_EPISODES, Bucket, bucket_count
from ..analytics.service import AnalyticsService, ConsentRequiredError, EpisodeLimitError, TrendQuery
from ..auth.policy import Principal
from ..contracts.api_models import ErrorCode, ErrorResponse
from ..contracts.session_models import SubmittedTimestamp
from ..domain.application import SessionAnalytics, TrendBucket
from ..domain.common import DataOrigin
from ..sessions.service import SessionHistoryError
from .devices import DEVICE_ID_PATTERN
from .errors import ApiError
from .security import PREFIX, KnownParameters, authorized, openapi_extra
from .sessions import COMMON_RESPONSES, NOT_FOUND_RESPONSES, SessionPath, history_error

router = APIRouter(prefix=PREFIX, tags=["analytics"])

_JSON: Final = "application/json"
_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    **COMMON_RESPONSES,
    403: {"model": ErrorResponse, "description": "forbidden, consent_required"},
}


def _service(request: Request) -> AnalyticsService:
    service: AnalyticsService = request.app.state.runtime.analytics
    return service


def _fail(e: SessionHistoryError) -> ApiError:
    if isinstance(e, ConsentRequiredError):
        return ApiError(403, ErrorCode.CONSENT_REQUIRED, "The local user has not consented to analytics.")
    if isinstance(e, EpisodeLimitError):
        return ApiError(
            409,
            ErrorCode.ANALYTICS_EPISODE_LIMIT_REACHED,
            f"This session has more than {MAX_EPISODES} alert episodes, so it has no summary. Its windows can be read.",
        )
    return history_error(e)


def _invalid_range(kind: str, message: str) -> RequestValidationError:
    return RequestValidationError([{"type": kind, "loc": ("query", "to"), "msg": message}])


@router.get(
    "/sessions/{session_id}/analytics",
    operation_id="get_session_analytics",
    summary="Coverage-aware session summary with denominators, alert episodes and limitations",
    response_model=SessionAnalytics,
    responses={
        **_RESPONSES,
        **NOT_FOUND_RESPONSES,
        409: {"model": ErrorResponse, "description": "analytics_episode_limit_reached"},
    },
    openapi_extra=openapi_extra("get_session_analytics"),
)
async def get_session_analytics(
    *,
    request: Request,
    session_id: SessionPath,
    principal: Annotated[Principal, Depends(authorized("get_session_analytics"))],
    _known: KnownParameters,
) -> Response:
    """Counts what the device decided; nothing is classified again. Shares are of valid windows and null without any.
    An alert episode is a run of consecutive windows with a positive smoothed alert, never continued over a window that
    is withheld, not ready or missing. Every episode is returned: a session with more than 20000 of them (none of up to
    27 hours can have so many) is refused with 409 instead. Few summaries are computed at a time and the others wait;
    when too many wait, 503 with Retry-After. Show ``limitations`` with every summary."""
    try:
        body = await _service(request).session_summary(principal, session_id)
    except SessionHistoryError as e:
        raise _fail(e) from None
    return Response(body, media_type=_JSON)


@router.get(
    "/analytics/trends",
    operation_id="get_trends",
    summary="Coverage-aware trend buckets (at most 366)",
    response_model=list[TrendBucket],
    responses=_RESPONSES,
    openapi_extra=openapi_extra("get_trends"),
)
async def get_trends(
    *,
    request: Request,
    principal: Annotated[Principal, Depends(authorized("get_trends"))],
    _known: KnownParameters,
    device_id: Annotated[str, Query(pattern=DEVICE_ID_PATTERN)],
    start: Annotated[SubmittedTimestamp, Query(alias="from", description="Start of the range, included.")],
    end: Annotated[SubmittedTimestamp, Query(alias="to", description="End of the range, excluded; later than from.")],
    bucket: Annotated[Bucket, Query(description="UTC hours or days; at most 366 of them.")] = "day",
    origin: Annotated[
        Literal["device_live", "device_synthetic", "simulated"],
        Query(description="The records counted: those of this origin only. Origins are never added up."),
    ] = "device_live",
) -> Response:
    """Windows by the UTC time at which the gateway received them, of one ``origin``: without it, records of a device's
    own acquisition (``device_live``). The first and the last bucket are cut at ``from`` and ``to``. Every bucket of the
    range is returned: one without valid windows has a null share, never zero. A device or an origin the credential may
    not access yields empty buckets, like an unknown device."""
    if start >= end:
        raise _invalid_range("invalid_range", "must be later than from")
    if bucket_count(start, end, bucket) > MAX_BUCKETS:
        raise _invalid_range("too_many_buckets", f"the range covers more than {MAX_BUCKETS} buckets")
    try:
        body = await _service(request).trends(principal, TrendQuery(device_id, start, end, bucket, DataOrigin(origin)))
    except SessionHistoryError as e:
        raise _fail(e) from None
    return Response(body, media_type=_JSON)
