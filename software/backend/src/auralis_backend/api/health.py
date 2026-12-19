"""Health endpoints.

* ``GET /health/live``: the process is running and serving HTTP. It never inspects devices, storage or data.
* ``GET /health/ready``: 200 only while every *required* component is ready and the application is not shutting
  down; otherwise 503 with the same body. Storage states (``state``) are read at request time. A disconnected or
  incompatible wearable never makes the backend unready. Planned components are listed as ``not_implemented`` and
  are never reported ready. No physiological, device or personal information is returned.
"""

from __future__ import annotations

import time

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from .. import __version__
from ..contracts.api_models import (
    ComponentReadiness,
    ComponentStatusName,
    ErrorResponse,
    LivenessResponse,
    ReadinessResponse,
)
from ..runtime import AppRuntime, get_runtime

router = APIRouter(prefix="/health", tags=["health"])


@router.get(
    "/live", response_model=LivenessResponse, summary="Process liveness", responses={500: {"model": ErrorResponse}}
)
async def live(runtime: AppRuntime = Depends(get_runtime)) -> LivenessResponse:  # noqa: B008 - FastAPI idiom
    return LivenessResponse(
        status="alive",
        service="auralis-backend",
        version=__version__,
        uptime_s=round(time.monotonic() - runtime.started_monotonic, 3),
    )


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    summary="Readiness of the backend components",
    responses={
        503: {
            "model": ReadinessResponse,
            "description": "A required component is not ready, or the application is shutting down.",
        }
    },
)
async def ready(runtime: AppRuntime = Depends(get_runtime)) -> JSONResponse:  # noqa: B008 - FastAPI idiom
    runtime.refresh_components()
    components = [
        ComponentReadiness(
            name=s.name, status=ComponentStatusName(s.status), required=s.required, detail=s.detail, state=s.state
        )
        for s in runtime.components.states()
    ]
    ok = runtime.components.ready() and not runtime.shutting_down
    body = ReadinessResponse(
        status="ready" if ok else "not_ready", components=components, application_api="not_available"
    )
    return JSONResponse(status_code=200 if ok else 503, content=body.model_dump(mode="json"))
