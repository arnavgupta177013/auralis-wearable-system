"""Boundary paths of the HTTP layer, the error envelope, the time and number primitives, and logging.

The middleware tests drive the ASGI callables directly, so the client-side cases a test client cannot produce
(missing Host header, disconnect while sending a body, chunked bodies) are exercised exactly.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import math
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from auralis_ble import protocol as P
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

import _wire as W
from auralis_backend.api.errors import ApiError
from auralis_backend.api.middleware import BodySizeLimitMiddleware, RequestContextMiddleware, TrustedHostMiddleware
from auralis_backend.app import create_app
from auralis_backend.ble.mapping import inference_window_from_serial
from auralis_backend.contracts.api_models import ErrorCode, ErrorResponse
from auralis_backend.domain.common import TimeEstimate
from auralis_backend.domain.telemetry import InferenceWindow
from auralis_backend.observability import ROOT_LOGGER_NAME, configure_logging, get_logger
from auralis_backend.settings import Settings

Message = dict[str, Any]


def _scope(headers: list[tuple[bytes, bytes]]) -> dict[str, Any]:
    return {"type": "http", "method": "POST", "path": "/x", "headers": headers, "query_string": b""}


def _run(app: Any, scope: dict[str, Any], incoming: list[Message]) -> list[Message]:
    sent: list[Message] = []
    queue = list(incoming)

    async def receive() -> Message:
        return queue.pop(0) if queue else {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    return sent


def _status(sent: list[Message]) -> int | None:
    starts = [m for m in sent if m["type"] == "http.response.start"]
    assert len(starts) <= 1
    return starts[0]["status"] if starts else None


def _error_code(sent: list[Message]) -> str:
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return str(ErrorResponse.model_validate_json(body).error.code)


class _Echo:
    """Reads the whole body as the application would and answers 200 with its length."""

    def __init__(self) -> None:
        self.bodies: list[bytes] = []

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        chunks = []
        while True:
            m = await receive()
            chunks.append(m.get("body", b""))
            if not m.get("more_body", False):
                break
        self.bodies.append(b"".join(chunks))
        after = await receive()  # a second receive after the body must reach the server again
        assert after["type"] == "http.disconnect"
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


# ------------------------------------------------------------------------------------------------- trusted hosts
@pytest.mark.parametrize("headers", [[], [(b"host", b"")], [(b"host", b"   ")]])
def test_a_request_without_a_host_is_refused(headers: list[tuple[bytes, bytes]]) -> None:
    app = TrustedHostMiddleware(_Echo(), ["127.0.0.1"])
    sent = _run(app, _scope(headers), [{"type": "http.request", "body": b""}])
    assert _status(sent) == 400
    assert _error_code(sent) == "untrusted_host"


@pytest.mark.parametrize(
    ("host", "ok"),
    [(b"[::1]:8765", True), (b"[::1]", True), (b"[::1", False), (b"127.0.0.1:1:2", False), (b"LOCALHOST", True)],
)
def test_host_forms(host: bytes, ok: bool) -> None:
    app = TrustedHostMiddleware(_Echo(), ["127.0.0.1", "[::1]", "localhost"])
    sent = _run(app, _scope([(b"host", host)]), [{"type": "http.request", "body": b""}])
    assert (_status(sent) == 200) is ok


# ------------------------------------------------------------------------------------------------- body limit
def test_a_chunked_body_within_the_limit_is_replayed_once_and_whole() -> None:
    echo = _Echo()
    app = BodySizeLimitMiddleware(echo, max_bytes=10)
    chunks = [
        {"type": "http.request", "body": b"abcd", "more_body": True},
        {"type": "http.request", "body": b"efgh", "more_body": True},
        {"type": "http.request", "body": b"ij", "more_body": False},
    ]
    sent = _run(app, _scope([]), chunks)
    assert _status(sent) == 200
    assert echo.bodies == [b"abcdefghij"]


def test_a_chunked_body_over_the_limit_is_refused_before_the_application_runs() -> None:
    echo = _Echo()
    app = BodySizeLimitMiddleware(echo, max_bytes=10)
    chunks = [
        {"type": "http.request", "body": b"abcdef", "more_body": True},
        {"type": "http.request", "body": b"ghijk", "more_body": True},
    ]
    sent = _run(app, _scope([]), chunks)
    assert _status(sent) == 413
    assert _error_code(sent) == "payload_too_large"
    assert echo.bodies == []


def test_a_client_that_disconnects_while_sending_gets_nothing_and_reaches_nothing() -> None:
    echo = _Echo()
    app = BodySizeLimitMiddleware(echo, max_bytes=10)
    sent = _run(app, _scope([]), [{"type": "http.request", "body": b"abc", "more_body": True}])
    assert sent == []
    assert echo.bodies == []


# ----------------------------------------------------------------------------------- containment after start
def test_a_failure_after_the_response_started_sends_no_second_response(capfd: pytest.CaptureFixture[str]) -> None:
    async def half(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        raise RuntimeError("score=88.25")  # not part of any time of day

    configure_logging("INFO", "json")
    sent = _run(RequestContextMiddleware(half), _scope([(b"host", b"127.0.0.1")]), [])
    assert _status(sent) == 200
    assert not [m for m in sent if m["type"] == "http.response.body"]
    logged = capfd.readouterr().err
    assert "app.unhandled_exception" in logged
    assert "88.25" not in logged


# ------------------------------------------------------------------------------------------------ error envelope
def _app_with_error_routes() -> Any:
    app = create_app(Settings())

    async def conflict() -> None:
        raise ApiError(409, ErrorCode.CONFLICT, "Already exists.", retryable=False)

    async def odd_status() -> None:
        raise StarletteHTTPException(status_code=599)

    app.add_api_route("/test/conflict", conflict)
    app.add_api_route("/test/odd", odd_status)
    return app


def test_api_errors_use_the_envelope_and_the_correlation_identifier() -> None:
    with TestClient(_app_with_error_routes(), base_url="http://127.0.0.1") as c:
        r = c.get("/test/conflict", headers={"X-Request-ID": "corr-0001"})
        assert r.status_code == 409
        err = ErrorResponse.model_validate(r.json()).error
        assert (err.code, err.message, err.retryable, err.correlation_id) == (
            ErrorCode.CONFLICT,
            "Already exists.",
            False,
            "corr-0001",
        )


def test_a_status_without_a_standard_phrase_is_an_internal_error_with_a_generic_message() -> None:
    with TestClient(_app_with_error_routes(), base_url="http://127.0.0.1") as c:
        r = c.get("/test/odd")
        assert r.status_code == 599
        err = ErrorResponse.model_validate(r.json()).error
        assert err.code is ErrorCode.INTERNAL_ERROR
        assert err.message == "Request failed."


# --------------------------------------------------------------------------------------------- time and numbers
NOW = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "value",
    # the naive value is the input under test
    [
        datetime(2026, 12, 12, 10, 0),  # noqa: DTZ001
        datetime(2026, 12, 12, 15, 30, tzinfo=timezone(timedelta(hours=5, minutes=30))),
    ],
    ids=["naive", "offset"],
)
def test_timestamps_must_be_utc(value: datetime) -> None:
    with pytest.raises(ValidationError, match="timezone-aware UTC"):
        TimeEstimate(earliest=None, latest=value, method="receipt_upper_bound_only")


def test_a_lower_bound_after_the_upper_bound_is_refused() -> None:
    with pytest.raises(ValidationError, match="earliest must not be after latest"):
        TimeEstimate(
            earliest=NOW + timedelta(seconds=1), latest=NOW, method="receipt_bounded_provisional_delivery_limit"
        )
    ok = TimeEstimate(earliest=NOW, latest=NOW, method="receipt_bounded_provisional_delivery_limit")
    assert ok.earliest == ok.latest


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_a_non_finite_optional_value_is_refused_not_read_as_missing(bad: float) -> None:
    msg = P.parse_message(W.message(P.T_INFERENCE, W.inference_body(seq=3)))
    tm = P.to_telemetry(msg, P.decode(msg))
    tm["features"] = dict(tm["features"], hr_mean_bpm=bad)
    with pytest.raises(ValidationError, match="finite"):
        inference_window_from_serial(tm)
    assert isinstance(inference_window_from_serial(P.to_telemetry(msg, P.decode(msg))), InferenceWindow)


# --------------------------------------------------------------------------------------------------- logging
def test_loggers_always_live_under_the_backend_tree() -> None:
    assert get_logger("x.y").name == f"{ROOT_LOGGER_NAME}.x.y"
    assert get_logger(f"{ROOT_LOGGER_NAME}.app").name == f"{ROOT_LOGGER_NAME}.app"


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_a_record_without_fields_or_correlation_is_formatted(fmt: str) -> None:
    stream = io.StringIO()
    configure_logging("INFO", fmt, stream=stream)
    get_logger("plain").info("started")
    line = stream.getvalue().strip()
    assert "started" in line
    if fmt == "json":
        doc = json.loads(line)
        assert "fields" not in doc
    configure_logging("INFO", "json")


def test_a_non_mapping_fields_attribute_is_passed_through_untouched() -> None:
    stream = io.StringIO()
    configure_logging("INFO", "text", stream=stream)
    get_logger("odd").info("x", extra={"fields": None})
    assert "x" in stream.getvalue()
    configure_logging("INFO", "json")
    assert logging.getLogger(ROOT_LOGGER_NAME).handlers
