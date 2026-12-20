"""Application factory and lifecycle.

``create_app(settings)`` builds the ASGI application. Start-up validates configuration (already done by
``Settings``), runs the compatibility-policy self-check and registers component readiness. Shutdown marks the
application not ready first (``/health/ready`` answers 503), then cancels and awaits every supervised task within
``shutdown_timeout_s``.

Served: the health endpoints and the authentication, identity and real-time ticket operations (``api/auth.py``).
Every ``/api/`` request is authenticated before routing (``api/security.py``) and every served route is checked
against the authorisation matrix when the application is built (``verify_routes``). The rest of the planned
application API is a design-stage contract (``contracts/openapi/planned-v1.json``) and is not mounted.

Start-up order: storage, then authentication (whose persistent state lives in the store), then the credential
cleanup task. Shutdown runs in reverse: tasks, authentication, storage.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import __version__
from .api.auth import router as auth_router
from .api.errors import install_exception_handlers
from .api.health import router as health_router
from .api.middleware import BodySizeLimitMiddleware, RequestContextMiddleware, TrustedHostMiddleware
from .api.security import ApiSecurityMiddleware, verify_routes
from .auth.service import AuthService, ConsoleSink
from .observability import OperationalEvent, configure_logging, get_logger, log_event
from .runtime import AppRuntime
from .security.keys import KeyProtector
from .settings import Settings

_log = get_logger(__name__)


def create_app(
    settings: Settings | None = None,
    *,
    key_protector: KeyProtector | None = None,
    enrolment_console: ConsoleSink | None = None,
    auth: AuthService | None = None,
) -> FastAPI:
    """``enrolment_console`` receives each one-time enrolment code (``serve`` passes standard output); without it
    no enrolment code can be issued. ``auth`` substitutes the authentication service (tests)."""
    settings = settings or Settings()
    configure_logging(settings.log_level, settings.log_format)
    runtime = AppRuntime.create(settings, key_protector=key_protector, auth=auth, enrolment_console=enrolment_console)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        log_event(
            _log,
            OperationalEvent.APP_STARTING,
            version=__version__,
            environment=settings.environment,
            bind_host=settings.bind_host,
            port=settings.port,
            loopback_only=True,
        )
        app.state.runtime = runtime
        await runtime.telemetry.start(runtime.key_protector)
        await runtime.start_auth()
        runtime.supervisor.spawn("auth-cleanup", runtime.auth.run_cleanup())
        runtime.refresh_components()
        log_event(_log, OperationalEvent.APP_STARTED, ready=runtime.components.ready())
        try:
            yield
        finally:
            runtime.shutting_down = True
            log_event(_log, OperationalEvent.APP_STOPPING, running_tasks=len(runtime.supervisor.running))
            unfinished = list(await runtime.supervisor.shutdown(settings.shutdown_timeout_s))
            # Authentication drains its running operations while the store's writer still serves them; the writer
            # stops afterwards (telemetry). Work it could not complete is reported, never hidden.
            unfinished += await runtime.auth.stop(settings.shutdown_timeout_s)
            try:
                unfinished += await runtime.telemetry.stop()
            except Exception:  # noqa: BLE001 - reported through the exit status, never hidden
                log_event(_log, OperationalEvent.TASK_FAILED, logging.ERROR, exc_info=True, task="telemetry")
                unfinished.append("telemetry")
            runtime.unfinished_at_shutdown = unfinished
            runtime.shutdown_completed = True
            log_event(
                _log,
                OperationalEvent.APP_STOPPED,
                logging.WARNING if unfinished else logging.INFO,
                unfinished_tasks=unfinished,
            )

    app = FastAPI(
        title="AURALIS backend gateway",
        version=__version__,
        summary="Local-first gateway for the AURALIS wearable (stress-pattern detection research prototype; not a "
        "medical device).",
        lifespan=lifespan,
        docs_url="/docs" if settings.expose_api_docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.expose_api_docs else None,
    )
    app.state.runtime = runtime
    install_exception_handlers(app)
    app.include_router(health_router)
    app.include_router(auth_router)
    verify_routes(app)  # deny by default: a route outside the authorisation matrix stops the start

    # Middleware: the last added is the outermost. Order of a request: correlation and security headers, trusted
    # host, CORS (so that refusals below still carry the CORS headers a browser needs to read them), application
    # API authentication and concurrency limit (before any body is read), body size limit, routing.
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_request_body_bytes)
    app.add_middleware(ApiSecurityMiddleware)
    if settings.cors_allowed_origins:
        # Credentialed CORS for the exact configured origins only (never a wildcard): the refresh cookie must reach
        # the refresh and logout operations from the frontend's origin.
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.cors_allowed_origins),
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=["Authorization", "Content-Type", "X-Request-ID", "Idempotency-Key", "X-Auralis-Request"],
            expose_headers=["X-Request-ID", "Retry-After", "WWW-Authenticate"],
            max_age=600,
        )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.accepted_hosts())
    app.add_middleware(RequestContextMiddleware)
    return app
