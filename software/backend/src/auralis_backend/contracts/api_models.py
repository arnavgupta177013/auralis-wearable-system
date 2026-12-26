"""Transport-level API models shared by every endpoint: error envelope, health, pagination and the real-time
envelope. Domain payloads live in ``auralis_backend.domain``.

These models are the machine-readable contract (``software/backend/contracts/``); changing a field is a contract
change (application-api-contract.md, "Compatibility and deprecation").
"""

from __future__ import annotations

from enum import StrEnum
from typing import Generic, Literal, TypeVar

from pydantic import Field

from ..domain.common import ContractModel

API_VERSION = "v1"


class ErrorCode(StrEnum):
    """Machine-readable error codes. Codes are never renamed or reused; new codes are appended.

    The codes are listed in the order they were defined, so clients can be written against the complete catalogue
    (application-api-contract.md, "Error codes"). Which of them this release emits is ``EMITTED_ERROR_CODES``; the
    others are reserved for the planned application API."""

    REQUEST_VALIDATION_FAILED = "request_validation_failed"
    MALFORMED_REQUEST = "malformed_request"
    UNTRUSTED_HOST = "untrusted_host"
    NOT_FOUND = "not_found"
    METHOD_NOT_ALLOWED = "method_not_allowed"
    PAYLOAD_TOO_LARGE = "payload_too_large"
    NOT_READY = "not_ready"
    INTERNAL_ERROR = "internal_error"
    UNAUTHENTICATED = "unauthenticated"
    FORBIDDEN = "forbidden"
    UNSUPPORTED_MEDIA_TYPE = "unsupported_media_type"
    RATE_LIMITED = "rate_limited"
    CONFLICT = "conflict"
    PRECONDITION_FAILED = "precondition_failed"
    IDEMPOTENCY_KEY_REUSED = "idempotency_key_reused"
    CURSOR_INVALID = "cursor_invalid"
    CURSOR_EXPIRED = "cursor_expired"
    DEVICE_NOT_FOUND = "device_not_found"
    DEVICE_INCOMPATIBLE = "device_incompatible"
    DEVICE_REVOKED = "device_revoked"
    SESSION_NOT_FOUND = "session_not_found"
    CONSENT_REQUIRED = "consent_required"
    EXPORT_NOT_READY = "export_not_ready"
    EXPORT_EXPIRED = "export_expired"
    DELETION_IN_PROGRESS = "deletion_in_progress"
    SUBSCRIPTION_LIMIT_REACHED = "subscription_limit_reached"
    SERVICE_UNAVAILABLE = "service_unavailable"
    ANNOTATION_SESSION_LIMIT_REACHED = "annotation_session_limit_reached"
    ANNOTATION_STORAGE_LIMIT_REACHED = "annotation_storage_limit_reached"
    ANALYTICS_EPISODE_LIMIT_REACHED = "analytics_episode_limit_reached"


#: Error codes this release can emit (asserted by the tests).
EMITTED_ERROR_CODES = frozenset(
    {
        ErrorCode.REQUEST_VALIDATION_FAILED,
        ErrorCode.MALFORMED_REQUEST,
        ErrorCode.UNTRUSTED_HOST,
        ErrorCode.NOT_FOUND,
        ErrorCode.METHOD_NOT_ALLOWED,
        ErrorCode.PAYLOAD_TOO_LARGE,
        ErrorCode.NOT_READY,
        ErrorCode.INTERNAL_ERROR,
        # authentication and authorisation (ADR-B11)
        ErrorCode.UNAUTHENTICATED,
        ErrorCode.FORBIDDEN,
        ErrorCode.UNSUPPORTED_MEDIA_TYPE,
        ErrorCode.RATE_LIMITED,
        ErrorCode.CONFLICT,
        ErrorCode.SERVICE_UNAVAILABLE,
        # device management and live telemetry
        ErrorCode.IDEMPOTENCY_KEY_REUSED,
        ErrorCode.CURSOR_INVALID,
        ErrorCode.CURSOR_EXPIRED,
        ErrorCode.DEVICE_NOT_FOUND,
        ErrorCode.DEVICE_REVOKED,
        # session history and annotations
        ErrorCode.SESSION_NOT_FOUND,
        # analytics
        ErrorCode.CONSENT_REQUIRED,
        ErrorCode.ANALYTICS_EPISODE_LIMIT_REACHED,
        ErrorCode.ANNOTATION_SESSION_LIMIT_REACHED,
        ErrorCode.ANNOTATION_STORAGE_LIMIT_REACHED,
    }
)


class ErrorDetail(ContractModel):
    location: list[str | int] = Field(description="Path of the offending input, e.g. ['query', 'limit'].")
    issue: str = Field(description="Machine-readable issue type (pydantic error type).")
    message: str = Field(description="Human-readable description. Never echoes the submitted value.")


class ErrorBody(ContractModel):
    code: ErrorCode
    message: str = Field(description="Human-readable summary; not for programmatic matching (use code).")
    correlation_id: str | None = Field(description="Same value as the X-Request-ID response header.")
    retryable: bool = Field(description="True when repeating the identical request later may succeed.")
    details: list[ErrorDetail] = Field(default_factory=list)


class ErrorResponse(ContractModel):
    """Body of every non-2xx response."""

    error: ErrorBody


class LivenessResponse(ContractModel):
    status: Literal["alive"] = Field(
        description="The process is running and serving HTTP. Says nothing about devices, storage or data."
    )
    service: Literal["auralis-backend"]
    version: str
    uptime_s: float = Field(ge=0)


class ComponentStatusName(StrEnum):
    READY = "ready"
    NOT_READY = "not_ready"
    NOT_IMPLEMENTED = "not_implemented"
    DISABLED = "disabled"


class ComponentReadiness(ContractModel):
    name: str
    status: ComponentStatusName
    required: bool = Field(description="Whether overall readiness depends on this component.")
    detail: str
    state: str | None = Field(
        default=None,
        pattern=r"^[a-z_]+$",
        description="Machine-readable sub-state when the status alone is not enough (for example storage "
        "recovery_required, degraded or initializing; transport physical_collection_not_authorised).",
    )


class ReadinessResponse(ContractModel):
    status: Literal["ready", "not_ready"]
    components: list[ComponentReadiness] = Field(
        description="Every backend component, including planned ones (status not_implemented). A planned "
        "component is never reported ready."
    )
    application_api: Literal["not_available", "partial"] = Field(
        description="``partial``: authentication, identity, real-time ticket, device management, live snapshot, "
        "session history, annotation, session analytics, trend, consent, privacy and retention operations are served "
        "(recording and analytics only with the user's consent); alert, export and deletion operations are not. "
        "``not_available`` is no longer emitted (kept so that earlier clients still validate)."
    )


T = TypeVar("T")


class PageInfo(ContractModel):
    next_cursor: str | None = Field(description="Opaque cursor for the next page; null on the last page.")
    has_more: bool
    limit: int = Field(ge=1, le=500)


class Page(ContractModel, Generic[T]):
    """Cursor-paginated collection."""

    items: list[T]
    page: PageInfo
