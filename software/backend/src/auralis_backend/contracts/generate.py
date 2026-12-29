"""Generates the machine-readable contracts in software/backend/contracts/ (``python -m auralis_backend
export-contracts``; ``--check`` fails if the committed files differ, which the tests also assert).

Output (all JSON, sorted keys, two-space indent, LF):

* ``openapi/implemented-v1.json``  the HTTP surface this release serves (health, authentication, identity,
  real-time ticket, device management, discovery, live snapshot, session history, annotation, session analytics,
  consent and privacy operations);
* ``openapi/planned-v1.json``      the planned application API (design stage; never served);
* ``asyncapi/realtime-v1.json``    the planned WebSocket contract;
* ``schemas/<Model>.schema.json``  JSON Schema 2020-12 of each canonical domain and API model (serialization form,
  as the frontend receives it);
* ``catalogue/error-codes.json``   every error code with its HTTP status and whether this release emits it;
* ``catalogue/consent-notices.json``  the notice in force for each consent purpose, with the version a grant names;
* ``examples/<area>/<name>.json``  example payloads, with ``examples/index.json`` naming the schema of each.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, TypeAdapter
from pydantic.json_schema import models_json_schema

from ..domain import application as A
from ..domain.device_status import DeviceStatus
from ..domain.events import DeviceEvent, UserAnnotation
from ..domain.identity import DeviceInfo, RegisteredDevice
from ..domain.notices import NOTICES
from ..domain.records import (
    AdmittedRecord,
    CommandResponse,
    DeviceEventRecord,
    DeviceStatusRecord,
    InferenceWindowRecord,
)
from ..domain.sessions import BleSessionStart, CompatibilityReport, DataGap, LinkDiagnostics, RecordProvenance
from ..domain.telemetry import InferenceWindow
from ..settings import Settings
from . import realtime as RT
from .api_models import EMITTED_ERROR_CODES, ErrorCode, ErrorResponse, LivenessResponse, ReadinessResponse
from .auth_models import (
    AuthClient,
    AuthSession,
    EnrolmentCodeReceipt,
    EnrolmentCodeRequest,
    EnrolmentRequest,
    LocalIdentity,
    RealtimeTicket,
)
from .device_models import (
    CapabilityView,
    ConnectionAttempt,
    DeviceRegistration,
    DeviceUpdate,
    DiscoveryState,
    FeatureAvailability,
    ScanRequest,
    UsbPortList,
    UsbPortSelection,
    UsbRawSamples,
)
from .examples import build_examples
from .planned_api import planned_openapi
from .privacy_models import ConsentChange
from .session_models import AnnotationCreate

JSON_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"
MANAGED_DIRS = ("openapi", "asyncapi", "schemas", "catalogue", "examples")

SCHEMA_MODELS: tuple[type[BaseModel], ...] = (
    InferenceWindow,
    DeviceStatus,
    DeviceEvent,
    DeviceInfo,
    BleSessionStart,
    LinkDiagnostics,
    CommandResponse,
    RecordProvenance,
    DataGap,
    CompatibilityReport,
    InferenceWindowRecord,
    DeviceStatusRecord,
    DeviceEventRecord,
    RegisteredDevice,
    UserAnnotation,
    A.RecordingSession,
    A.SessionAnalytics,
    A.TrendBucket,
    A.DeviceHealth,
    A.LiveSnapshot,
    A.SyncState,
    A.Preferences,
    A.ConsentRecord,
    A.RetentionSettings,
    A.PrivacySummary,
    A.ExportJob,
    A.DeletionRequest,
    A.AppNotification,
    ErrorResponse,
    LivenessResponse,
    ReadinessResponse,
    EnrolmentCodeRequest,
    EnrolmentCodeReceipt,
    EnrolmentRequest,
    AuthSession,
    AuthClient,
    LocalIdentity,
    RealtimeTicket,
    FeatureAvailability,
    DiscoveryState,
    ScanRequest,
    DeviceRegistration,
    DeviceUpdate,
    ConnectionAttempt,
    CapabilityView,
    UsbPortList,
    UsbPortSelection,
    UsbRawSamples,
    AnnotationCreate,
    ConsentChange,
)

#: HTTP status of each error code (application-api-contract.md, "Error codes").
ERROR_STATUS: dict[ErrorCode, int] = {
    ErrorCode.REQUEST_VALIDATION_FAILED: 422,
    ErrorCode.MALFORMED_REQUEST: 400,
    ErrorCode.UNTRUSTED_HOST: 400,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.METHOD_NOT_ALLOWED: 405,
    ErrorCode.PAYLOAD_TOO_LARGE: 413,
    ErrorCode.NOT_READY: 503,
    ErrorCode.INTERNAL_ERROR: 500,
    ErrorCode.UNAUTHENTICATED: 401,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.UNSUPPORTED_MEDIA_TYPE: 415,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.CONFLICT: 409,
    ErrorCode.PRECONDITION_FAILED: 412,
    ErrorCode.IDEMPOTENCY_KEY_REUSED: 422,
    ErrorCode.CURSOR_INVALID: 400,
    ErrorCode.CURSOR_EXPIRED: 410,
    ErrorCode.DEVICE_NOT_FOUND: 404,
    ErrorCode.DEVICE_INCOMPATIBLE: 409,
    ErrorCode.DEVICE_REVOKED: 409,
    ErrorCode.SESSION_NOT_FOUND: 404,
    ErrorCode.CONSENT_REQUIRED: 403,
    ErrorCode.EXPORT_NOT_READY: 409,
    ErrorCode.EXPORT_EXPIRED: 410,
    ErrorCode.DELETION_IN_PROGRESS: 409,
    ErrorCode.SUBSCRIPTION_LIMIT_REACHED: 429,
    ErrorCode.SERVICE_UNAVAILABLE: 503,
    ErrorCode.ANNOTATION_SESSION_LIMIT_REACHED: 409,
    ErrorCode.ANNOTATION_STORAGE_LIMIT_REACHED: 409,
    ErrorCode.ANALYTICS_EPISODE_LIMIT_REACHED: 409,
}
RETRYABLE = frozenset(
    {ErrorCode.NOT_READY, ErrorCode.RATE_LIMITED, ErrorCode.SERVICE_UNAVAILABLE, ErrorCode.EXPORT_NOT_READY}
)


def _dump(doc: Any) -> str:
    return json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def implemented_openapi() -> dict[str, Any]:
    from ..app import create_app  # noqa: PLC0415 - avoids configuring logging on import

    doc = create_app(Settings(environment="test", log_format="text")).openapi()
    doc["x-implementation-status"] = "implemented"
    doc["info"]["description"] = (
        "The HTTP surface served by this release: liveness and readiness, local enrolment and session operations, "
        "the local identity and real-time tickets (ADR-B11), the supported-feature matrix, device discovery, "
        "registration, management and revocation, connection requests, and per-device health, capabilities, "
        "compatibility and live snapshot, recording sessions with their stored inference, status, event and gap "
        "records, user annotations, session analytics and trends, the consents of the local user, the privacy summary "
        "and the retention settings. Every operation under /api/ requires an access "
        "credential (localBearer) unless it is marked otherwise; the public bootstrap and refresh operations require "
        "an allowed Origin and X-Auralis-Request: 1 instead. Device and session operations also check the "
        "credential's device and data-origin access (an inaccessible device or session is answered as unknown). "
        "Connecting a device and adding an annotation also need the local user's consent to local storage, session "
        "analytics and trends the consent to analytics; without it they answer 403 consent_required. Consent is given "
        "and withdrawn for each purpose with the notices of catalogue/consent-notices.json. No export or deletion "
        "operation and no real-time stream is "
        "served; the rest of the application API is described in planned-v1.json."
    )
    doc.setdefault("components", {})["securitySchemes"] = {
        "localBearer": {
            "type": "http",
            "scheme": "bearer",
            "description": "Opaque local access credential (aur_at_...), 15 minutes, from enrol_client or "
            "refresh_session. Keep it in memory only; never in a URL or persistent browser storage.",
        },
        "refreshCookie": {
            "type": "apiKey",
            "in": "cookie",
            "name": "auralis_refresh",
            "description": "HttpOnly, SameSite=Strict refresh cookie limited to /api/v1/auth/session (rotated on "
            "every use). Sent by the browser with credentials: 'include'; never readable by the page.",
        },
    }
    return doc


def model_schema(model: type[BaseModel]) -> dict[str, Any]:
    schema = model.model_json_schema(mode="serialization")
    return {"$schema": JSON_SCHEMA_DIALECT, **schema}


def realtime_schemas() -> dict[str, Any]:
    models: list[tuple[type[BaseModel], Literal["serialization"]]] = [
        (m, "serialization") for m in (*RT.CLIENT_MESSAGES, *RT.SERVER_MESSAGES)
    ]
    _, defs = models_json_schema(models, ref_template="#/components/schemas/{model}")
    return dict(defs.get("$defs", {}))


def error_catalogue() -> dict[str, Any]:
    return {
        "codes": [
            {
                "code": c.value,
                "http_status": ERROR_STATUS[c],
                "retryable": c in RETRYABLE,
                "emitted_by_this_release": c in EMITTED_ERROR_CODES,
            }
            for c in ErrorCode
        ],
        "envelope": "ErrorResponse (schemas/ErrorResponse.schema.json); X-Request-ID equals error.correlation_id",
    }


def notice_catalogue() -> dict[str, Any]:
    return {
        "notices": [
            {"purpose": n.purpose.value, "policy_version": n.version, "text": n.text} for n in NOTICES.values()
        ],
        "status": "technical draft; the wording is not approved by the project owner, a legal adviser or an ethics "
        "committee, and is neither research-participant consent nor study approval",
        "use": "show the text of a purpose, then send its policy_version with grant_consent; the version in force is "
        "also ConsentRecord.policy_version of list_consents: when it differs from the one bundled here, the texts are "
        "out of date and must not be shown",
    }


def _example_schema(name: str, model: BaseModel) -> str:
    if name.startswith("realtime/"):
        return f"asyncapi/realtime-v1.json#/components/schemas/{type(model).__name__}"
    if type(model).__name__ == "PageInfo":
        return "openapi/planned-v1.json#/components/schemas/PageInfo"
    return f"schemas/{type(model).__name__}.schema.json"


def documents() -> dict[str, str]:
    """Every generated file: relative path -> content."""
    out: dict[str, str] = {
        "openapi/implemented-v1.json": _dump(implemented_openapi()),
        "openapi/planned-v1.json": _dump(planned_openapi()),
        "asyncapi/realtime-v1.json": _dump(RT.asyncapi_document(realtime_schemas())),
        "catalogue/error-codes.json": _dump(error_catalogue()),
        "catalogue/consent-notices.json": _dump(notice_catalogue()),
    }
    for m in SCHEMA_MODELS:
        out[f"schemas/{m.__name__}.schema.json"] = _dump(model_schema(m))
    out["schemas/AdmittedRecord.schema.json"] = _dump(
        {
            "$schema": JSON_SCHEMA_DIALECT,
            "title": "AdmittedRecord",
            **TypeAdapter(AdmittedRecord).json_schema(mode="serialization"),
        }
    )
    index: dict[str, str] = {}
    for name, model in build_examples().items():
        out[f"examples/{name}.json"] = _dump(model.model_dump(mode="json", by_alias=True))
        index[f"examples/{name}.json"] = _example_schema(name, model)
    out["examples/index.json"] = _dump(index)
    return out


def write_contracts(root: Path, *, check: bool = False) -> list[str]:
    """Write (or, with ``check``, compare) every generated file under ``root``. Returns the paths that differ,
    including stale generated files that would be removed."""
    docs = documents()
    changed: list[str] = []
    for rel, text in sorted(docs.items()):
        path = root / rel
        current = path.read_text(encoding="utf-8") if path.is_file() else None
        if current != text:
            changed.append(rel)
            if not check:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8", newline="\n")
    for d in MANAGED_DIRS:
        base = root / d
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.json")):
            rel = path.relative_to(root).as_posix()
            if rel not in docs:
                changed.append(rel)
                if not check:
                    path.unlink()
    return changed
