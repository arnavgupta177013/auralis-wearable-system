"""Exception handlers: every error leaves the API in the standard envelope (``ErrorResponse``) with a
machine-readable code. Validation errors never echo the submitted input. Unexpected exceptions are contained by
``RequestContextMiddleware`` (generic 500 in the same envelope, logged without the exception message)."""

from __future__ import annotations

from collections.abc import Mapping
from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..contracts.api_models import ErrorBody, ErrorCode, ErrorDetail, ErrorResponse
from ..observability import correlation_id_var

STATUS_CODES: dict[int, tuple[ErrorCode, bool]] = {
    400: (ErrorCode.MALFORMED_REQUEST, False),
    404: (ErrorCode.NOT_FOUND, False),
    405: (ErrorCode.METHOD_NOT_ALLOWED, False),
    413: (ErrorCode.PAYLOAD_TOO_LARGE, False),
    422: (ErrorCode.REQUEST_VALIDATION_FAILED, False),
    503: (ErrorCode.NOT_READY, True),
}


class ApiError(Exception):
    """Raised by route handlers for an expected, documented failure."""

    def __init__(
        self,
        status: int,
        code: ErrorCode,
        message: str,
        *,
        retryable: bool = False,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.retryable = status, code, message, retryable
        self.headers = dict(headers) if headers else None


def _envelope(
    status: int,
    code: ErrorCode,
    message: str,
    *,
    retryable: bool,
    details: list[ErrorDetail] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    body = ErrorResponse(
        error=ErrorBody(
            code=code,
            message=message,
            correlation_id=correlation_id_var.get(),
            retryable=retryable,
            details=details or [],
        )
    )
    return JSONResponse(status_code=status, content=body.model_dump(mode="json"), headers=headers)


async def _api_error(_: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, ApiError):  # registered for ApiError only
        raise TypeError(type(exc).__name__)
    return _envelope(exc.status, exc.code, exc.message, retryable=exc.retryable, headers=exc.headers)


async def _http_error(_: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, StarletteHTTPException):  # registered for StarletteHTTPException only
        raise TypeError(type(exc).__name__)
    code, retryable = STATUS_CODES.get(exc.status_code, (ErrorCode.INTERNAL_ERROR, False))
    try:
        message = HTTPStatus(exc.status_code).phrase
    except ValueError:
        message = "Request failed"
    headers = dict(exc.headers) if exc.headers else None
    return _envelope(exc.status_code, code, message + ".", retryable=retryable, headers=headers)


async def _validation_error(_: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, RequestValidationError):  # registered for RequestValidationError only
        raise TypeError(type(exc).__name__)
    details = [
        ErrorDetail(
            location=[p if isinstance(p, (str, int)) else str(p) for p in e.get("loc", ())],
            issue=str(e.get("type", "invalid")),
            message=str(e.get("msg", "invalid value")),
        )
        for e in exc.errors()
    ]
    return _envelope(
        422,
        ErrorCode.REQUEST_VALIDATION_FAILED,
        "The request did not pass validation.",
        retryable=False,
        details=details,
    )


def install_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, _api_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
