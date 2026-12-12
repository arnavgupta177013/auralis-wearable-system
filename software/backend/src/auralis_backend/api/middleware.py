"""ASGI middleware: correlation identifiers, access logging, trusted-host enforcement, request-size limits and
security headers. Implemented as plain ASGI so every response, including errors raised before routing, carries
the same headers and error envelope.
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable, MutableMapping
from typing import Any

from ..contracts.api_models import ErrorBody, ErrorCode, ErrorResponse
from ..observability import OperationalEvent, correlation_id_var, exception_frames, get_logger, log_event

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

_log = get_logger(__name__)

REQUEST_ID_HEADER = "x-request-id"
#: Logged in place of the path for requests that match no route.
UNMATCHED_ROUTE = "(unmatched)"
#: An incoming X-Request-ID is reused only if it is short and harmless; otherwise a new one is generated.
SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")

SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (b"x-frame-options", b"DENY"),
    (b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'"),
    (b"cache-control", b"no-store"),
    (b"cross-origin-resource-policy", b"same-origin"),
)


def error_payload(code: ErrorCode, message: str, *, retryable: bool = False) -> bytes:
    body = ErrorResponse(
        error=ErrorBody(code=code, message=message, correlation_id=correlation_id_var.get(), retryable=retryable)
    )
    return body.model_dump_json().encode("utf-8")


async def send_error(send: Send, status: int, code: ErrorCode, message: str) -> None:
    payload = error_payload(code, message)
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(payload)).encode())],
        }
    )
    await send({"type": "http.response.body", "body": payload})


def _header(scope: Scope, name: bytes) -> str | None:
    for k, v in scope.get("headers", []):
        if k.lower() == name:
            return bytes(v).decode("latin-1")
    return None


class RequestContextMiddleware:
    """Outermost layer: assigns the correlation identifier, adds the security headers and the X-Request-ID header
    to every response, and writes one access-log event per request (method, route template, status, duration; no
    query string, no body)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        incoming = _header(scope, REQUEST_ID_HEADER.encode())
        cid = incoming if incoming and SAFE_REQUEST_ID.match(incoming) else uuid.uuid4().hex
        token = correlation_id_var.set(cid)
        started = time.perf_counter()
        status_holder = {"status": 500}
        response_started = {"value": False}

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                response_started["value"] = True
                status_holder["status"] = message["status"]
                headers = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.lower() not in {h for h, _ in SECURITY_HEADERS} | {REQUEST_ID_HEADER.encode()}
                ]
                headers += list(SECURITY_HEADERS)
                headers.append((REQUEST_ID_HEADER.encode(), cid.encode()))
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:  # noqa: BLE001 - last-resort containment: one request never crashes the server
            # Type and frame locations only: the message, source lines and local paths are never logged (a message
            # may carry submitted or physiological values; a path may carry a user name).
            log_event(
                _log,
                OperationalEvent.UNHANDLED_EXCEPTION,
                logging.ERROR,
                exception_type=type(exc).__name__,
                frames=exception_frames(exc.__traceback__),
            )
            if not response_started["value"]:
                await send_error(
                    send_wrapper,
                    500,
                    ErrorCode.INTERNAL_ERROR,
                    "Internal error. Quote the correlation identifier when reporting it.",
                )
        finally:
            # The route template only: a raw path is client-controlled and may carry identifiers or values.
            route = scope.get("route")
            path = getattr(route, "path", None) or UNMATCHED_ROUTE
            log_event(
                _log,
                OperationalEvent.HTTP_REQUEST,
                method=scope.get("method"),
                route=path,
                status=status_holder["status"],
                duration_ms=round((time.perf_counter() - started) * 1000, 3),
            )
            correlation_id_var.reset(token)


class TrustedHostMiddleware:
    """Refuses requests whose Host header is not an accepted host name (protects a loopback service against DNS
    rebinding from a malicious web page)."""

    def __init__(self, app: ASGIApp, allowed_hosts: Iterable[str]) -> None:
        self.app = app
        self.allowed = {h.lower() for h in allowed_hosts}

    def _host_allowed(self, host_header: str | None) -> bool:
        if not host_header:
            return False
        host = host_header.strip().lower()
        if host.startswith("["):  # [ipv6]:port
            end = host.find("]")
            name = host[: end + 1] if end > 0 else host
        else:
            name = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
        return name in self.allowed

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and not self._host_allowed(_header(scope, b"host")):
            log_event(_log, OperationalEvent.HTTP_REJECTED, logging.WARNING, reason="untrusted_host")
            await send_error(send, 400, ErrorCode.UNTRUSTED_HOST, "Host header is not accepted by this server.")
            return
        await self.app(scope, receive, send)


class BodySizeLimitMiddleware:
    """Refuses request bodies larger than ``max_bytes`` (413) before the application parses them. The body is read
    in bounded chunks and replayed to the application; at most ``max_bytes`` are ever buffered."""

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        declared = _header(scope, b"content-length")
        if declared is not None:
            try:
                if int(declared) > self.max_bytes:
                    await self._reject(send)
                    return
            except ValueError:
                await send_error(send, 400, ErrorCode.MALFORMED_REQUEST, "Content-Length is not an integer.")
                return
        chunks: list[bytes] = []
        total = 0
        while True:
            message = await receive()
            if message["type"] != "http.request":  # client disconnected while sending
                return
            chunk = bytes(message.get("body", b""))
            total += len(chunk)
            if total > self.max_bytes:
                await self._reject(send)
                return
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        body = b"".join(chunks)
        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)

    async def _reject(self, send: Send) -> None:
        log_event(
            _log,
            OperationalEvent.HTTP_REJECTED,
            logging.WARNING,
            reason="payload_too_large",
            limit_bytes=self.max_bytes,
        )
        await send_error(
            send, 413, ErrorCode.PAYLOAD_TOO_LARGE, f"Request body exceeds the limit of {self.max_bytes} bytes."
        )
