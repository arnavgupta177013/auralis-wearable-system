"""Consent, privacy summary and retention operations (application-api-contract.md section 1.5).

Bearer operations of the authorisation matrix, like the others. A decision belongs to the local user and not to the
client that sends it: every client of this gateway sees the same state, and revoking or renewing a client changes none.
``PrivacyService`` decides, stores and enforces (``privacy/service.py``).
"""

from __future__ import annotations

from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Path, Request, Response, status
from fastapi.exceptions import RequestValidationError

from ..auth.policy import Principal
from ..contracts.api_models import ErrorCode, ErrorResponse
from ..contracts.privacy_models import ConsentChange
from ..domain.application import ConsentPurpose, ConsentRecord, PrivacySummary, RetentionSettings
from ..privacy.service import (
    GrantNotConfirmedError,
    PolicyVersionError,
    PrivacyForbiddenError,
    PrivacyService,
    WithdrawalNotStoredError,
)
from ..sessions.service import SessionHistoryError
from .auth import ERRORS
from .errors import ApiError
from .security import PREFIX, KnownParameters, authorized, openapi_extra

router = APIRouter(prefix=PREFIX, tags=["privacy"])

_JSON: Final = "application/json"
_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    **ERRORS,
    503: {"model": ErrorResponse, "description": "service_unavailable (storage disabled or unavailable)"},
}
_GRANT_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    **_RESPONSES,
    503: {
        "model": ErrorResponse,
        "description": "service_unavailable: the consent is not known to be stored, and may be in force. Read "
        "list_consents.",
    },
}
_WITHDRAWAL_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    **_RESPONSES,
    503: {
        "model": ErrorResponse,
        "description": "service_unavailable: the withdrawal is not known to be stored. It may not have begun (too many "
        "requests in progress, authentication or storage unavailable); processing then goes on. Read list_consents.",
    },
}


def _service(request: Request) -> PrivacyService:
    service: PrivacyService = request.app.state.runtime.privacy
    return service


def _fail(e: SessionHistoryError) -> Exception:
    if isinstance(e, PrivacyForbiddenError):
        return ApiError(403, ErrorCode.FORBIDDEN, "This credential may not decide this for the whole gateway.")
    if isinstance(e, PolicyVersionError):
        return RequestValidationError(
            [
                {
                    "type": e.reason,
                    "loc": ("body", "policy_version"),
                    "msg": "is not the version of the notice in force; list_consents names it",
                }
            ]
        )
    if e.reason == "storage_disabled":
        message = "Consent and retention are kept in the encrypted store, which is disabled."
        return ApiError(503, ErrorCode.SERVICE_UNAVAILABLE, message)
    message = "Privacy settings are temporarily unavailable."
    if isinstance(e, WithdrawalNotStoredError):
        message = "The withdrawal is in force but not stored yet. " + (
            "A restart keeps it." if e.protected else "It could not be stored in any way: a restart would undo it."
        )
    elif isinstance(e, GrantNotConfirmedError):
        message = (
            "The consent was not stored. Nothing has changed."
            if e.failed
            else "It is not known whether the consent was stored. It may be in force: read the consents."
        )
    return ApiError(
        503,
        ErrorCode.SERVICE_UNAVAILABLE,
        message,
        retryable=True,
        headers={"Retry-After": "5"},
    )


@router.get(
    "/privacy",
    operation_id="get_privacy_summary",
    summary="What the gateway holds, retention, encryption at rest and consents",
    response_model=PrivacySummary,
    responses=_RESPONSES,
    openapi_extra=openapi_extra("get_privacy_summary"),
)
async def get_privacy_summary(
    request: Request,
    principal: Annotated[Principal, Depends(authorized("get_privacy_summary"))],
    _known: KnownParameters,
) -> Response:
    """Counts what the active store holds, of the devices and origins the credential may access: registrations
    (revoked ones included), recording sessions and device records of every origin. Backups are not counted: they keep
    what they held when they were written until they are replaced. ``storage_bytes`` is the size of the database files,
    which do not shrink when data are deleted; for a credential with limited access it is an estimate from the records
    it may see. ``logs_days`` is stored for the deployment that keeps logs: this backend writes none to files."""
    try:
        body = await _service(request).summary(principal)
    except SessionHistoryError as e:
        raise _fail(e) from None
    return Response(body, media_type=_JSON)


@router.put(
    "/privacy/retention",
    operation_id="replace_retention",
    summary="Change retention periods (applied by the retention job)",
    response_model=RetentionSettings,
    responses=_RESPONSES,
    openapi_extra=openapi_extra("replace_retention"),
)
async def replace_retention(
    request: Request,
    body: RetentionSettings,
    principal: Annotated[Principal, Depends(authorized("replace_retention"))],
    _known: KnownParameters,
) -> RetentionSettings:
    """With ``records_days`` recording sessions are **deleted for good** once their last record is older, whole, by a
    job that runs every hour; confirm a shorter period with the user. ``null`` keeps them. A session with an open
    connection is never deleted. Repeating the request changes nothing."""
    try:
        return await _service(request).replace_retention(principal, body)
    except SessionHistoryError as e:
        raise _fail(e) from None


@router.get(
    "/consents",
    operation_id="list_consents",
    summary="Consent status per purpose",
    response_model=list[ConsentRecord],
    responses=_RESPONSES,
    openapi_extra=openapi_extra("list_consents"),
)
async def list_consents(
    request: Request,
    principal: Annotated[Principal, Depends(authorized("list_consents"))],
    _known: KnownParameters,
) -> list[ConsentRecord]:
    """Every purpose, always in the same order. Only ``granted`` permits processing. ``policy_version`` is the version
    in force of the notice to show (``contracts/catalogue/consent-notices.json``). ``not_asked`` with a ``changed_at``
    is an earlier consent that ended because the notice changed or a backup was restored: ask again."""
    try:
        return await _service(request).consents()
    except SessionHistoryError as e:
        raise _fail(e) from None


@router.post(
    "/consents",
    operation_id="grant_consent",
    summary="Grant consent for a purpose",
    status_code=status.HTTP_201_CREATED,
    response_model=ConsentRecord,
    responses=_GRANT_RESPONSES,
    openapi_extra=openapi_extra("grant_consent"),
)
async def grant_consent(
    request: Request,
    response: Response,
    body: ConsentChange,
    principal: Annotated[Principal, Depends(authorized("grant_consent"))],
    _known: KnownParameters,
) -> ConsentRecord:
    """Only after the user has read the notice of ``policy_version`` and agreed. Any other version than the one in
    force is refused (422, ``unsupported_policy_version``). Repeating a grant in force answers the stored record.
    ``Location`` is the list of consents (a consent has no resource of its own). Only 201 says that the consent is
    stored. After 503 or without an answer it may be in force all the same: read ``list_consents`` and show what it
    says. If the consent is not granted there, ask the user again before sending another one."""
    try:
        record = await _service(request).grant(principal, body.purpose, body.policy_version)
    except SessionHistoryError as e:
        raise _fail(e) from None
    response.headers["Location"] = f"{PREFIX}/consents"
    return record


@router.post(
    "/consents/{purpose}/withdrawal",
    operation_id="withdraw_consent",
    summary="Withdraw consent; processing for the purpose stops immediately",
    response_model=ConsentRecord,
    responses=_WITHDRAWAL_RESPONSES,
    openapi_extra=openapi_extra("withdraw_consent"),
)
async def withdraw_consent(
    request: Request,
    purpose: Annotated[ConsentPurpose, Path(description="What the user no longer agrees to.")],
    principal: Annotated[Principal, Depends(authorized("withdraw_consent"))],
    _known: KnownParameters,
) -> ConsentRecord:
    """Stops what the purpose covers; deletes nothing that is stored. For ``local_storage`` the connections of all
    devices are closed and nothing received after the answer is stored. Also records a refusal before any grant.
    Only 200 says that the withdrawal is stored. After 503 or without an answer it may not have begun, be in force
    without being stored, or be stored: read ``list_consents`` and show what it says. If the consent is granted there,
    the withdrawal is not confirmed: ask the user before sending another one. Nothing in the record tells whether it is
    still the same grant, and another client may have sent a newer decision."""
    try:
        return await _service(request).withdraw(principal, purpose)
    except SessionHistoryError as e:
        raise _fail(e) from None
