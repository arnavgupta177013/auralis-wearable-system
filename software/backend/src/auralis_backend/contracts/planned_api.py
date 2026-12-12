"""Planned application API (design-stage contract; application-api-contract.md).

``build_planned_app()`` returns a FastAPI application whose only use is to generate the planned OpenAPI document
(``contracts/openapi/planned-v1.json``). It is never mounted by ``create_app``: every handler raises
``NotImplementedError``, and tests assert that the served application exposes none of these paths. Each operation
carries ``x-implementation-status: planned`` and the milestone that implements it.

Design rules (application-api-contract.md):

* resources under ``/api/v1``; identifiers are opaque prefixed strings (``dev_``, ``ses_``, ``exp_``, ...);
* list endpoints are cursor-paginated (``cursor``, ``limit`` 1-500), ordered by a stable key, and filterable only by
  the parameters listed;
* every non-2xx response is ``ErrorResponse``; codes come from ``ErrorCode``;
* times are RFC 3339 UTC; device times are never presented as precise UTC instants (``TimeEstimate``);
* state-changing requests accept ``Idempotency-Key``; ``PUT /preferences`` requires ``If-Match``;
* no endpoint changes device state: there is no remote calibration, alert dismissal, actuator or acquisition
  control, and no firmware update.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, NoReturn

from fastapi import FastAPI, Header, Path, Query, status
from pydantic import Field

from ..domain.application import (
    AppNotification,
    ConsentPurpose,
    ConsentRecord,
    DeletionRequest,
    DeviceHealth,
    ExportJob,
    LiveSnapshot,
    Preferences,
    PrivacySummary,
    RecordingSession,
    RetentionSettings,
    SessionAnalytics,
    SyncState,
    TrendBucket,
)
from ..domain.common import ContractModel, DeviceId, UtcTimestamp
from ..domain.events import UserAnnotation
from ..domain.identity import RegisteredDevice
from ..domain.records import (
    AdmittedRecord,
    DeviceEventRecord,
    DeviceStatusRecord,
    InferenceWindowRecord,
)
from ..domain.sessions import CompatibilityReport, DataGap
from .api_models import API_VERSION, ErrorResponse, Page

PREFIX = f"/api/{API_VERSION}"

# ------------------------------------------------------------------------------------------- request / views


class DiscoveredCandidate(ContractModel):
    candidate_id: str = Field(pattern=r"^cnd_[0-9a-z]{20,40}$", description="Valid for the current scan only.")
    advertised_name: Literal["Auralis"]
    service_uuid_present: bool
    rssi_dbm: int | None = Field(ge=-127, le=20)
    already_registered_device_id: DeviceId | None
    first_seen_at: UtcTimestamp


class DiscoveryState(ContractModel):
    scanning: bool
    scan_ends_at: UtcTimestamp | None
    candidates: list[DiscoveredCandidate]
    adapter: Literal["available", "unavailable", "permission_denied"]
    guidance: list[str] = Field(description="Pairing steps (open the pairing window on the device, keep it close).")


class ScanRequest(ContractModel):
    duration_s: int = Field(default=10, ge=1, le=30)


class DeviceRegistration(ContractModel):
    candidate_id: str = Field(pattern=r"^cnd_[0-9a-z]{20,40}$")
    display_name: str | None = Field(default=None, max_length=64)


class DeviceUpdate(ContractModel):
    display_name: str | None = Field(max_length=64)


class ConnectionAttempt(ContractModel):
    device_id: DeviceId
    accepted: bool
    state: str
    reason: str | None = Field(description="Why the attempt was not started (revoked, incompatible, busy).")


class CapabilityView(ContractModel):
    """Capabilities as assessed by the gateway policy. ``negotiated`` is always false in protocol v1.1."""

    device_id: DeviceId
    negotiated: Literal[False]
    declared: list[str]
    supported_by_gateway: dict[str, Literal["mandatory", "optional", "state_command", "not_supported", "provenance"]]
    refused: list[str]
    record_types: list[Literal["inference", "device_status", "event", "comm_diag", "cmd_response"]]
    assessed_at: UtcTimestamp | None


class RecordChange(ContractModel):
    change: Literal["record"] = "record"
    change_seq: int = Field(ge=1, description="Gateway commit sequence (strictly increasing, gap-free per gateway).")
    record: AdmittedRecord


class GapChange(ContractModel):
    change: Literal["gap"] = "gap"
    change_seq: int = Field(ge=1)
    gap: DataGap


Change = Annotated[RecordChange | GapChange, Field(discriminator="change")]


class ChangeFeed(ContractModel):
    """Planned GET /sync/changes: admitted records and gaps in gateway commit order after ``cursor``. Applying
    the same change twice is harmless: ``record.provenance.record_key`` identifies a record."""

    changes: list[Change]
    next_cursor: str = Field(pattern=r"^[A-Za-z0-9_-]{16,128}$")
    has_more: bool
    cursor_expires_at: UtcTimestamp | None


class AnnotationCreate(ContractModel):
    occurred_at: UtcTimestamp | None
    category: Literal["note", "activity", "context"]
    text: str = Field(max_length=500)


class ConsentChange(ContractModel):
    purpose: ConsentPurpose
    policy_version: str = Field(max_length=32)


class ExportCreate(ContractModel):
    format: Literal["jsonl", "csv"]
    device_id: DeviceId | None = None
    from_: UtcTimestamp | None = Field(default=None, alias="from")
    to: UtcTimestamp | None = None
    include_synthetic: bool = False

    model_config = ContractModel.model_config | {"validate_by_name": True, "serialize_by_alias": True}


class DeletionCreate(ContractModel):
    scope: Literal["device", "session", "all_personal_data"]
    target_id: str | None = Field(default=None, max_length=48)
    confirm: Literal[True] = Field(description="Explicit confirmation; deletion cannot be undone.")


class RealtimeTicket(ContractModel):
    ticket: str = Field(pattern=r"^[A-Za-z0-9_-]{32,64}$", description="Single use; valid for 30 s.")
    expires_at: UtcTimestamp


class LocalIdentity(ContractModel):
    """The local operator of this gateway (single local user in the prototype; no account system)."""

    mode: Literal["local_single_user"]
    authenticated: bool
    token_expires_at: UtcTimestamp | None
    scopes: list[Literal["read", "write", "export", "admin"]]


class FeatureAvailability(ContractModel):
    feature: str = Field(pattern=r"^[a-z_.]+$")
    status: Literal["available", "requires_backend", "requires_firmware", "requires_physical_verification", "roadmap"]
    detail: str


class SimulatorScenario(ContractModel):
    scenario: str = Field(pattern=r"^[a-z_]+$")
    description: str
    duration_s: int = Field(ge=1)


class SimulatorRun(ContractModel):
    run_id: str = Field(pattern=r"^sim_[0-9a-z]{20,40}$")
    scenario: str
    device_id: DeviceId
    status: Literal["running", "completed", "stopped"]
    seed: int = Field(ge=0)


class SimulatorRunCreate(ContractModel):
    scenario: str = Field(pattern=r"^[a-z_]+$")
    seed: int = Field(default=0, ge=0, le=2**31 - 1)
    speed: float = Field(default=1.0, ge=0.1, le=60)


# ------------------------------------------------------------------------------------------------- operations
Cursor = Annotated[str | None, Query(pattern=r"^[A-Za-z0-9_-]{16,128}$", description="Opaque page cursor.")]
Limit = Annotated[int, Query(ge=1, le=500, description="Page size.")]
DevicePath = Annotated[str, Path(pattern=r"^dev_[0-9a-z]{20,40}$")]
SessionPath = Annotated[str, Path(pattern=r"^ses_[0-9a-z]{20,40}$")]
IdempotencyKey = Annotated[
    str | None,
    Header(alias="Idempotency-Key", pattern=r"^[A-Za-z0-9_-]{16,64}$", description="Replays return the first result."),
]

COMMON_ERRORS: dict[int | str, dict[str, Any]] = {
    400: {"model": ErrorResponse, "description": "malformed_request, untrusted_host, cursor_invalid"},
    401: {"model": ErrorResponse, "description": "unauthenticated"},
    403: {"model": ErrorResponse, "description": "forbidden, consent_required"},
    413: {"model": ErrorResponse, "description": "payload_too_large"},
    422: {"model": ErrorResponse, "description": "request_validation_failed"},
    429: {"model": ErrorResponse, "description": "rate_limited (Retry-After header)"},
    500: {"model": ErrorResponse, "description": "internal_error"},
    503: {"model": ErrorResponse, "description": "service_unavailable, not_ready"},
}


def _planned(milestone: str, scope: str, *, idempotent: bool = True, profile: str | None = None) -> dict[str, Any]:
    extra: dict[str, Any] = {
        "x-implementation-status": "planned",
        "x-milestone": milestone,
        "x-required-scope": scope,
        "x-idempotent": idempotent,
        "security": [{"localBearer": [scope]}],
    }
    if profile:
        extra["x-profile"] = profile
    return extra


GATEWAY = "gateway_ingestion_persistence"
APPLICATION = "application_api_analytics"
SECURITY = "security_adversarial_verification"
SIMULATOR = "simulator_frontend_handoff"


def _not_implemented() -> NoReturn:
    raise NotImplementedError("planned endpoint: not served by this release")


def build_planned_app() -> FastAPI:  # noqa: PLR0915 - one declaration per planned operation
    app = FastAPI(
        title="AURALIS application API (planned)",
        version=f"{API_VERSION}-planned",
        summary="Design-stage contract. Not served by this release; see contracts/openapi/implemented-v1.json.",
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
    )

    def op(
        method: str,
        path: str,
        endpoint: Any,
        *,
        tag: str,
        response: Any,
        milestone: str,
        scope: str = "read",
        code: int = status.HTTP_200_OK,
        errors: tuple[int, ...] = (),
        idempotent: bool = True,
        profile: str | None = None,
    ) -> None:
        responses = dict(COMMON_ERRORS)
        for e in errors:
            responses[e] = {"model": ErrorResponse}
        app.add_api_route(
            PREFIX + path,
            endpoint,
            methods=[method],
            tags=[tag],
            response_model=response,
            status_code=code,
            responses=responses,
            openapi_extra=_planned(milestone, scope, idempotent=idempotent, profile=profile),
            summary=(endpoint.__doc__ or "").strip().splitlines()[0],
            operation_id=endpoint.__name__,
        )

    # --- identity and system
    async def get_local_identity() -> LocalIdentity:
        """Local operator identity and token scopes."""
        _not_implemented()

    async def list_feature_availability() -> list[FeatureAvailability]:
        """Which product features this deployment supports (supported-feature matrix)."""
        _not_implemented()

    async def create_realtime_ticket() -> RealtimeTicket:
        """Single-use ticket for opening the WebSocket (keeps the bearer token out of URLs)."""
        _not_implemented()

    op("GET", "/identity", get_local_identity, tag="identity", response=LocalIdentity, milestone=APPLICATION)
    op("GET", "/features", list_feature_availability, tag="identity", response=list[FeatureAvailability],
       milestone=APPLICATION)  # fmt: skip
    op("POST", "/realtime/tickets", create_realtime_ticket, tag="realtime", response=RealtimeTicket,
       milestone=APPLICATION, code=201, idempotent=False)  # fmt: skip

    # --- discovery and onboarding
    async def get_discovery() -> DiscoveryState:
        """Current BLE scan state, candidates and pairing guidance."""
        _not_implemented()

    async def start_scan(body: ScanRequest) -> DiscoveryState:
        """Start a bounded BLE scan for AURALIS advertisers."""
        _not_implemented()

    async def register_device(body: DeviceRegistration, idempotency_key: IdempotencyKey = None) -> RegisteredDevice:
        """Register a discovered device and start its first connection (pairing happens at OS level)."""
        _not_implemented()

    op("GET", "/discovery", get_discovery, tag="onboarding", response=DiscoveryState, milestone=GATEWAY)
    op("POST", "/discovery/scans", start_scan, tag="onboarding", response=DiscoveryState, milestone=GATEWAY,
       scope="write", code=202, errors=(409,))  # fmt: skip
    op("POST", "/devices", register_device, tag="onboarding", response=RegisteredDevice, milestone=GATEWAY,
       scope="write", code=201, errors=(409,))  # fmt: skip

    # --- devices
    async def list_devices(cursor: Cursor = None, limit: Limit = 50) -> Page[RegisteredDevice]:
        """Registered devices, most recently seen first."""
        _not_implemented()

    async def get_device(device_id: DevicePath) -> RegisteredDevice:
        """One registered device."""
        _not_implemented()

    async def update_device(device_id: DevicePath, body: DeviceUpdate) -> RegisteredDevice:
        """Change the display name of a device."""
        _not_implemented()

    async def revoke_device(device_id: DevicePath, idempotency_key: IdempotencyKey = None) -> RegisteredDevice:
        """Revoke a device: the gateway refuses its connections; its records stay until deleted."""
        _not_implemented()

    async def request_connection(device_id: DevicePath) -> ConnectionAttempt:
        """Ask the gateway to connect (or reconnect) now, within the reconnect policy."""
        _not_implemented()

    async def get_device_health(device_id: DevicePath) -> DeviceHealth:
        """Connection, freshness, latest status, battery (uncalibrated), faults and compatibility."""
        _not_implemented()

    async def get_device_capabilities(device_id: DevicePath) -> CapabilityView:
        """Declared capabilities as classified by the gateway policy (not negotiated)."""
        _not_implemented()

    async def get_device_compatibility(device_id: DevicePath) -> CompatibilityReport:
        """Latest compatibility assessment with every finding."""
        _not_implemented()

    async def get_live_snapshot(device_id: DevicePath) -> LiveSnapshot:
        """Latest inference and status with freshness (the REST twin of the WebSocket snapshot)."""
        _not_implemented()

    dev_errors = (404,)
    op("GET", "/devices", list_devices, tag="devices", response=Page[RegisteredDevice], milestone=GATEWAY)
    op("GET", "/devices/{device_id}", get_device, tag="devices", response=RegisteredDevice, milestone=GATEWAY,
       errors=dev_errors)  # fmt: skip
    op("PATCH", "/devices/{device_id}", update_device, tag="devices", response=RegisteredDevice, milestone=GATEWAY,
       scope="write", errors=dev_errors)  # fmt: skip
    op("POST", "/devices/{device_id}/revocation", revoke_device, tag="devices", response=RegisteredDevice,
       milestone=SECURITY, scope="admin", errors=dev_errors)  # fmt: skip
    op("POST", "/devices/{device_id}/connection-attempts", request_connection, tag="devices",
       response=ConnectionAttempt, milestone=GATEWAY, scope="write", code=202, errors=(404, 409),
       idempotent=False)  # fmt: skip
    op("GET", "/devices/{device_id}/status", get_device_health, tag="devices", response=DeviceHealth,
       milestone=GATEWAY, errors=dev_errors)  # fmt: skip
    op("GET", "/devices/{device_id}/capabilities", get_device_capabilities, tag="devices", response=CapabilityView,
       milestone=GATEWAY, errors=dev_errors)  # fmt: skip
    op("GET", "/devices/{device_id}/compatibility", get_device_compatibility, tag="devices",
       response=CompatibilityReport, milestone=GATEWAY, errors=dev_errors)  # fmt: skip
    op("GET", "/devices/{device_id}/live", get_live_snapshot, tag="live", response=LiveSnapshot, milestone=APPLICATION,
       errors=dev_errors)  # fmt: skip

    # --- recording sessions and history
    async def list_sessions(
        *,
        device_id: Annotated[str | None, Query(pattern=r"^dev_[0-9a-z]{20,40}$")] = None,
        started_after: Annotated[UtcTimestamp | None, Query()] = None,
        started_before: Annotated[UtcTimestamp | None, Query()] = None,
        origin: Annotated[
            Literal["device_live", "device_synthetic", "simulated"] | None,
            Query(description="Omitted: device_live only. Synthetic and simulated sessions are listed only if named."),
        ] = None,
        cursor: Cursor = None,
        limit: Limit = 50,
    ) -> Page[RecordingSession]:
        """Recording sessions (one per observed device boot), newest first."""
        _not_implemented()

    async def get_session(session_id: SessionPath) -> RecordingSession:
        """One recording session with its coverage."""
        _not_implemented()

    async def list_session_inferences(
        session_id: SessionPath,
        state: Annotated[Literal["valid", "withheld", "not_ready"] | None, Query()] = None,
        cursor: Cursor = None,
        limit: Limit = 200,
    ) -> Page[InferenceWindowRecord]:
        """Inference windows in device sequence order (features, score, decision, signal quality, validity)."""
        _not_implemented()

    async def list_session_status(
        session_id: SessionPath, cursor: Cursor = None, limit: Limit = 200
    ) -> Page[DeviceStatusRecord]:
        """Device status records (reliability, calibration, sensors, alert manager, power)."""
        _not_implemented()

    async def list_session_events(
        session_id: SessionPath,
        kind: Annotated[str | None, Query(pattern=r"^[a-z_]+$")] = None,
        cursor: Cursor = None,
        limit: Limit = 200,
    ) -> Page[DeviceEventRecord]:
        """Device events (reliability, alert, faults, calibration, power interlock, button marker)."""
        _not_implemented()

    async def list_session_gaps(session_id: SessionPath, cursor: Cursor = None, limit: Limit = 200) -> Page[DataGap]:
        """Intervals and counts the gateway did not observe; never filled or interpolated."""
        _not_implemented()

    async def get_session_analytics(session_id: SessionPath) -> SessionAnalytics:
        """Coverage-aware session summary with denominators, alert episodes and limitations."""
        _not_implemented()

    async def list_session_annotations(
        session_id: SessionPath, cursor: Cursor = None, limit: Limit = 200
    ) -> Page[UserAnnotation]:
        """User annotations of a session."""
        _not_implemented()

    async def create_session_annotation(
        session_id: SessionPath, body: AnnotationCreate, idempotency_key: IdempotencyKey = None
    ) -> UserAnnotation:
        """Add a user annotation (context, never a label for the model)."""
        _not_implemented()

    async def get_trends(
        device_id: Annotated[str, Query(pattern=r"^dev_[0-9a-z]{20,40}$")],
        start: Annotated[UtcTimestamp, Query(alias="from")],
        end: Annotated[UtcTimestamp, Query(alias="to")],
        bucket: Annotated[Literal["hour", "day"], Query()] = "day",
    ) -> list[TrendBucket]:
        """Coverage-aware trend buckets (at most 366)."""
        _not_implemented()

    ses_errors = (404,)
    op("GET", "/sessions", list_sessions, tag="sessions", response=Page[RecordingSession], milestone=APPLICATION)
    op("GET", "/sessions/{session_id}", get_session, tag="sessions", response=RecordingSession, milestone=APPLICATION,
       errors=ses_errors)  # fmt: skip
    op("GET", "/sessions/{session_id}/inferences", list_session_inferences, tag="sessions",
       response=Page[InferenceWindowRecord], milestone=APPLICATION, errors=ses_errors)  # fmt: skip
    op("GET", "/sessions/{session_id}/device-status", list_session_status, tag="sessions",
       response=Page[DeviceStatusRecord], milestone=APPLICATION, errors=ses_errors)  # fmt: skip
    op("GET", "/sessions/{session_id}/events", list_session_events, tag="sessions", response=Page[DeviceEventRecord],
       milestone=APPLICATION, errors=ses_errors)  # fmt: skip
    op("GET", "/sessions/{session_id}/gaps", list_session_gaps, tag="sessions", response=Page[DataGap],
       milestone=APPLICATION, errors=ses_errors)  # fmt: skip
    op("GET", "/sessions/{session_id}/analytics", get_session_analytics, tag="analytics", response=SessionAnalytics,
       milestone=APPLICATION, errors=(*ses_errors, 403))  # fmt: skip
    op("GET", "/sessions/{session_id}/annotations", list_session_annotations, tag="sessions",
       response=Page[UserAnnotation], milestone=APPLICATION, errors=ses_errors)  # fmt: skip
    op("POST", "/sessions/{session_id}/annotations", create_session_annotation, tag="sessions",
       response=UserAnnotation, milestone=APPLICATION, scope="write", code=201, errors=ses_errors)  # fmt: skip
    op("GET", "/analytics/trends", get_trends, tag="analytics", response=list[TrendBucket], milestone=APPLICATION,
       errors=(403,))  # fmt: skip

    # --- synchronisation
    async def get_sync_changes(
        cursor: Annotated[str | None, Query(pattern=r"^[A-Za-z0-9_-]{16,128}$")] = None, limit: Limit = 500
    ) -> ChangeFeed:
        """Admitted records and gaps after a cursor, in commit order (incremental frontend cache fill)."""
        _not_implemented()

    async def get_sync_status(device_id: Annotated[str, Query(pattern=r"^dev_[0-9a-z]{20,40}$")]) -> SyncState:
        """Transport, persistence and last-admitted state of one device."""
        _not_implemented()

    op("GET", "/sync/changes", get_sync_changes, tag="sync", response=ChangeFeed, milestone=GATEWAY, errors=(410,))
    op("GET", "/sync/status", get_sync_status, tag="sync", response=SyncState, milestone=GATEWAY, errors=(404,))

    # --- preferences, notifications
    async def get_preferences() -> Preferences:
        """Display and application-notification preferences (ETag = revision)."""
        _not_implemented()

    async def replace_preferences(body: Preferences, if_match: Annotated[str, Header(alias="If-Match")]) -> Preferences:
        """Replace preferences; 412 precondition_failed if the revision changed since it was read."""
        _not_implemented()

    async def list_notifications(
        unacknowledged: Annotated[bool, Query()] = False, cursor: Cursor = None, limit: Limit = 50
    ) -> Page[AppNotification]:
        """Application notifications, newest first."""
        _not_implemented()

    async def acknowledge_notification(
        notification_id: Annotated[str, Path(pattern=r"^ntf_[0-9a-z]{20,40}$")],
    ) -> AppNotification:
        """Mark a notification as seen (does not affect the wearable's alert)."""
        _not_implemented()

    op("GET", "/preferences", get_preferences, tag="preferences", response=Preferences, milestone=APPLICATION)
    op("PUT", "/preferences", replace_preferences, tag="preferences", response=Preferences, milestone=APPLICATION,
       scope="write", errors=(412,))  # fmt: skip
    op("GET", "/notifications", list_notifications, tag="notifications", response=Page[AppNotification],
       milestone=APPLICATION)  # fmt: skip
    op("POST", "/notifications/{notification_id}/acknowledgement", acknowledge_notification, tag="notifications",
       response=AppNotification, milestone=APPLICATION, scope="write", errors=(404,))  # fmt: skip

    # --- privacy, consent, export, deletion
    async def get_privacy_summary() -> PrivacySummary:
        """What the gateway holds, retention, encryption-at-rest status and consents."""
        _not_implemented()

    async def replace_retention(body: RetentionSettings) -> RetentionSettings:
        """Change retention periods (applied by the retention job)."""
        _not_implemented()

    async def list_consents() -> list[ConsentRecord]:
        """Consent status per purpose."""
        _not_implemented()

    async def grant_consent(body: ConsentChange) -> ConsentRecord:
        """Grant consent for a purpose."""
        _not_implemented()

    async def withdraw_consent(purpose: Annotated[ConsentPurpose, Path()]) -> ConsentRecord:
        """Withdraw consent; processing for the purpose stops immediately."""
        _not_implemented()

    async def create_export(body: ExportCreate, idempotency_key: IdempotencyKey = None) -> ExportJob:
        """Request an export of personal data (asynchronous)."""
        _not_implemented()

    async def get_export(export_id: Annotated[str, Path(pattern=r"^exp_[0-9a-z]{20,40}$")]) -> ExportJob:
        """Export job state and digest."""
        _not_implemented()

    async def download_export(export_id: Annotated[str, Path(pattern=r"^exp_[0-9a-z]{20,40}$")]) -> None:
        """Download a ready export (application/x-ndjson or text/csv); 409 export_not_ready, 410 export_expired."""
        _not_implemented()

    async def create_deletion_request(body: DeletionCreate, idempotency_key: IdempotencyKey = None) -> DeletionRequest:
        """Delete a device's, a session's or all personal data from gateway storage."""
        _not_implemented()

    async def get_deletion_request(
        deletion_id: Annotated[str, Path(pattern=r"^del_[0-9a-z]{20,40}$")],
    ) -> DeletionRequest:
        """Deletion progress."""
        _not_implemented()

    op("GET", "/privacy", get_privacy_summary, tag="privacy", response=PrivacySummary, milestone=SECURITY)
    op("PUT", "/privacy/retention", replace_retention, tag="privacy", response=RetentionSettings, milestone=SECURITY,
       scope="admin")  # fmt: skip
    op("GET", "/consents", list_consents, tag="privacy", response=list[ConsentRecord], milestone=SECURITY)
    op("POST", "/consents", grant_consent, tag="privacy", response=ConsentRecord, milestone=SECURITY, scope="write",
       code=201)  # fmt: skip
    op("POST", "/consents/{purpose}/withdrawal", withdraw_consent, tag="privacy", response=ConsentRecord,
       milestone=SECURITY, scope="write")  # fmt: skip
    op("POST", "/exports", create_export, tag="privacy", response=ExportJob, milestone=SECURITY, scope="export",
       code=202, errors=(409,))  # fmt: skip
    op("GET", "/exports/{export_id}", get_export, tag="privacy", response=ExportJob, milestone=SECURITY,
       scope="export", errors=(404,))  # fmt: skip
    op("GET", "/exports/{export_id}/content", download_export, tag="privacy", response=None, milestone=SECURITY,
       scope="export", errors=(404, 409, 410))  # fmt: skip
    op("POST", "/deletion-requests", create_deletion_request, tag="privacy", response=DeletionRequest,
       milestone=SECURITY, scope="admin", code=202, errors=(409,))  # fmt: skip
    op("GET", "/deletion-requests/{deletion_id}", get_deletion_request, tag="privacy", response=DeletionRequest,
       milestone=SECURITY, scope="admin", errors=(404,))  # fmt: skip

    # --- simulator (served only by the simulator profile)
    async def list_simulator_scenarios() -> list[SimulatorScenario]:
        """Deterministic simulator scenarios (simulator profile only)."""
        _not_implemented()

    async def start_simulator_run(body: SimulatorRunCreate) -> SimulatorRun:
        """Start a simulated device running a scenario; its records are labelled simulated."""
        _not_implemented()

    async def stop_simulator_run(run_id: Annotated[str, Path(pattern=r"^sim_[0-9a-z]{20,40}$")]) -> SimulatorRun:
        """Stop a simulator run."""
        _not_implemented()

    op("GET", "/simulator/scenarios", list_simulator_scenarios, tag="simulator", response=list[SimulatorScenario],
       milestone=SIMULATOR, profile="simulator")  # fmt: skip
    op("POST", "/simulator/runs", start_simulator_run, tag="simulator", response=SimulatorRun, milestone=SIMULATOR,
       scope="write", code=201, profile="simulator", idempotent=False)  # fmt: skip
    op("POST", "/simulator/runs/{run_id}/stop", stop_simulator_run, tag="simulator", response=SimulatorRun,
       milestone=SIMULATOR, scope="write", profile="simulator", errors=(404,))  # fmt: skip

    return app


def planned_openapi() -> dict[str, Any]:
    """The planned OpenAPI document with the security scheme and the planned-status markers."""
    from fastapi.openapi.utils import get_openapi  # noqa: PLC0415 - only the generator needs it

    app = build_planned_app()
    doc = get_openapi(title=app.title, version=app.version, summary=app.summary, routes=app.routes)
    doc.setdefault("components", {})["securitySchemes"] = {
        "localBearer": {
            "type": "http",
            "scheme": "bearer",
            "description": "Planned (ADR-B11): opaque, short-lived local access credential, issued after a one-time "
            "enrolment code shown on the gateway console; stored only as a hash; scopes read, write, export, admin. "
            "Loopback deployments still require it so that other local processes and browser pages cannot read "
            "physiological data. Never placed in a URL.",
        }
    }
    doc["x-implementation-status"] = "planned"
    doc["info"]["description"] = (
        "Design-stage contract for the AURALIS companion application. No operation in this document is served by "
        "the current release. Physiological outputs are research-prototype stress-pattern indications (Model D, "
        "WESAD laboratory stressor), not a medical device and not a diagnosis."
    )
    return doc
