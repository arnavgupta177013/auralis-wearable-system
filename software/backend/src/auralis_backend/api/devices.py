"""Device management, discovery and live telemetry operations (application-api-contract.md section 4.2).

Every operation is a bearer operation of the authorisation matrix (``auth/policy.py``): the scope and rate limit are
checked by ``authorized`` before the handler runs, and the device-level and data-origin checks by ``DeviceService``
(an inaccessible device is answered exactly like an unknown one, ``404 device_not_found``).

``register_device`` and ``revoke_device`` accept an ``Idempotency-Key`` (16-64 characters of ``[A-Za-z0-9_-]``):
a repeat within 24 hours by the same client, with the same request, answers with the first status and the device's
current representation; the same key with another request is refused (``422 idempotency_key_reused``). The key
value is never logged or stored (only its domain-separated SHA-256 digest).

Messages are generic and stable; the reason codes are logged. No response carries a hardware address, a pairing
secret or a raw identifier of the transport.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Header, Path, Query, Request, Response, status

from ..analytics.service import AnalyticsService
from ..auth.policy import Principal
from ..contracts.api_models import ErrorCode, ErrorResponse, Page, PageInfo
from ..contracts.device_models import (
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
from ..devices.service import (
    AssessmentMissingError,
    CursorRefusedError,
    DeviceConflictError,
    DeviceError,
    DeviceNotFoundError,
    DeviceRevokedError,
    DeviceService,
    IdempotencyKeyReusedError,
    RegistrationForbiddenError,
    RegistryUnavailableError,
    StorageConsentRequiredError,
)
from ..domain.application import DeviceHealth, LiveSnapshot
from ..domain.identity import RegisteredDevice
from ..domain.sessions import CompatibilityReport
from .auth import ERRORS
from .errors import ApiError
from .security import PREFIX, KnownParameters, authorized, openapi_extra

router = APIRouter(prefix=PREFIX)

DEVICE_ID_PATTERN: Final = r"^dev_[0-9a-z]{20,40}$"
DevicePath = Annotated[str, Path(pattern=DEVICE_ID_PATTERN, description="Device identifier.")]
Cursor = Annotated[
    str | None, Query(pattern=r"^[A-Za-z0-9_-]{16,128}$", description="Opaque page cursor (from page.next_cursor).")
]
Limit = Annotated[int, Query(ge=1, le=500, description="Page size.")]
IdempotencyKey = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        pattern=r"^[A-Za-z0-9_-]{16,64}$",
        description=(
            "A repeat within 24 hours answers the first status with the device's current representation; the same"
            " key with another request is refused."
        ),
    ),
]

_NOT_FOUND: Final[dict[int | str, dict[str, Any]]] = {404: {"model": ErrorResponse, "description": "device_not_found"}}
_CONFLICT_DOC: Final = "conflict, device_revoked"

#: Conflict reason -> message. Reasons are stable codes of the service; the message is what a client shows.
_CONFLICTS: Final[dict[str, str]] = {
    "scan_in_progress": "A scan is already running; wait for it to end.",
    "adapter_unavailable": "No Bluetooth adapter is available to this backend.",
    "permission_denied": "The backend is not permitted to use the Bluetooth adapter.",
    "stopping": "The backend is shutting down.",
    "scan_not_started": "The scan could not be started; retry shortly.",
    "candidate_unavailable": "The candidate is not available; scan again.",
    "already_registered": "This device is already registered.",
    "registry_full": "The limit of registered devices is reached.",
    "transport_unavailable": "No Bluetooth transport is available to this backend.",
    "device_limit_reached": "The gateway is managing its maximum number of devices.",
    "device_already_added": "The gateway is already managing this device.",
    "gateway_not_running": "The gateway is not running.",
    "reauthorisation_required": "A restore brought this registration back; scan and register the device again.",
    "bench_mode_off": "The gateway is not in bench mode, so it does not use USB serial ports.",
}


def _service(request: Request) -> DeviceService:
    service: DeviceService = request.app.state.runtime.devices
    return service


#: Refusals with one fixed answer: type -> (status, code, message).
_REFUSALS: Final[dict[type[DeviceError], tuple[int, ErrorCode, str]]] = {
    DeviceNotFoundError: (404, ErrorCode.DEVICE_NOT_FOUND, "No such device."),
    DeviceRevokedError: (409, ErrorCode.DEVICE_REVOKED, "The device is revoked."),
    AssessmentMissingError: (404, ErrorCode.NOT_FOUND, "The device has not been assessed yet; connect it first."),
    IdempotencyKeyReusedError: (
        422,
        ErrorCode.IDEMPOTENCY_KEY_REUSED,
        "This Idempotency-Key was used with a different request.",
    ),
    StorageConsentRequiredError: (
        403,
        ErrorCode.CONSENT_REQUIRED,
        "The local user has not consented to local storage, so no device is connected.",
    ),
    RegistrationForbiddenError: (403, ErrorCode.FORBIDDEN, "This credential may not register devices."),
}


def _fail(e: DeviceError) -> ApiError:
    """The HTTP form of a refusal by the device service."""
    fixed = _REFUSALS.get(type(e))
    if fixed is not None:
        return ApiError(*fixed)
    if isinstance(e, CursorRefusedError):
        if e.reason == "cursor_expired":
            return ApiError(410, ErrorCode.CURSOR_EXPIRED, "The cursor has expired; start from the first page.")
        return ApiError(400, ErrorCode.CURSOR_INVALID, "The cursor is not valid.")
    if isinstance(e, RegistryUnavailableError):
        if e.reason == "storage_disabled":
            message = "Device management requires the encrypted store, which is disabled."
            return ApiError(503, ErrorCode.SERVICE_UNAVAILABLE, message)
        return ApiError(
            503,
            ErrorCode.SERVICE_UNAVAILABLE,
            "Device management is temporarily unavailable.",
            retryable=True,
            headers={"Retry-After": "5"},
        )
    if isinstance(e, DeviceConflictError):
        message = _CONFLICTS.get(e.reason, "The request conflicts with the device state.")
        return ApiError(409, ErrorCode.CONFLICT, message)
    raise e  # pragma: no cover - every DeviceError subtype is mapped above


_Docs = Mapping[int, dict[str, Any]] | Mapping[int | str, dict[str, Any]]


def _responses(*extra: _Docs) -> dict[int | str, dict[str, Any]]:
    merged: dict[int | str, dict[str, Any]] = dict(ERRORS)
    merged[503] = {"model": ErrorResponse, "description": "service_unavailable (storage disabled or unavailable)"}
    for e in extra:
        for status_code, doc in e.items():
            merged[status_code] = doc
    return merged


# ------------------------------------------------------------------------------------------------ features
@router.get(
    "/features",
    operation_id="list_feature_availability",
    summary="Which product features this deployment supports",
    tags=["identity"],
    response_model=list[FeatureAvailability],
    responses=ERRORS,
    openapi_extra=openapi_extra("list_feature_availability"),
)
async def list_feature_availability(
    request: Request,
    principal: Annotated[Principal, Depends(authorized("list_feature_availability"))],
    _known: KnownParameters,
) -> list[FeatureAvailability]:
    """Computed from the running configuration (storage, transport) and the as-built hardware facts. A feature is
    ``available`` only when this process can serve it now."""
    analytics: AnalyticsService = request.app.state.runtime.analytics
    return _service(request).features(analytics_consent=analytics.consent_state() == "granted")


# ----------------------------------------------------------------------------------------------- discovery
@router.get(
    "/discovery",
    operation_id="get_discovery",
    summary="Current scan state, candidates and pairing guidance",
    tags=["onboarding"],
    response_model=DiscoveryState,
    responses=ERRORS,
    openapi_extra=openapi_extra("get_discovery"),
)
async def get_discovery(
    request: Request, principal: Annotated[Principal, Depends(authorized("get_discovery"))], _known: KnownParameters
) -> DiscoveryState:
    """Candidates are valid for the scan that found them and expire 120 s after it ends. Candidates already
    registered to a device the credential may not see are not listed."""
    try:
        return await _service(request).discovery_state(principal)
    except DeviceError as e:
        raise _fail(e) from None


@router.post(
    "/discovery/scans",
    operation_id="start_scan",
    summary="Start a bounded scan for AURALIS advertisers",
    tags=["onboarding"],
    status_code=status.HTTP_202_ACCEPTED,
    response_model=DiscoveryState,
    responses=_responses({409: {"model": ErrorResponse, "description": "conflict (scan running, no adapter)"}}),
    openapi_extra=openapi_extra("start_scan"),
)
async def start_scan(
    request: Request,
    body: ScanRequest,
    principal: Annotated[Principal, Depends(authorized("start_scan"))],
    _known: KnownParameters,
) -> DiscoveryState:
    """At most one scan runs at a time (409 while one runs). The scan ends after ``duration_s``; poll
    ``GET /discovery`` for candidates. A new scan invalidates the previous scan's candidates."""
    try:
        return await _service(request).start_scan(
            principal, body.duration_s, request.app.state.runtime.supervisor.spawn
        )
    except DeviceError as e:
        raise _fail(e) from None


# -------------------------------------------------------------------------------------------- registration
@router.post(
    "/devices",
    operation_id="register_device",
    summary="Register a discovered device and start its first connection",
    tags=["onboarding"],
    status_code=status.HTTP_201_CREATED,
    response_model=RegisteredDevice,
    responses=_responses(
        {
            409: {"model": ErrorResponse, "description": _CONFLICT_DOC},
            422: {"model": ErrorResponse, "description": "request_validation_failed, idempotency_key_reused"},
        }
    ),
    openapi_extra=openapi_extra("register_device"),
)
async def register_device(
    request: Request,
    response: Response,
    body: DeviceRegistration,
    principal: Annotated[Principal, Depends(authorized("register_device"))],
    _known: KnownParameters,
    idempotency_key: IdempotencyKey = None,
) -> RegisteredDevice:
    """Answers 201 with ``Location``. The connection outcome is the device's ``connection_state``, never part of the
    registration. Pairing and bonding happen at operating-system level."""
    try:
        outcome = await _service(request).register(principal, body.candidate_id, body.display_name, idempotency_key)
    except DeviceError as e:
        raise _fail(e) from None
    response.status_code = outcome.status_code
    response.headers["Location"] = f"{PREFIX}/devices/{outcome.device.device_id}"
    return outcome.device


# ------------------------------------------------------------------------------------------------ devices
@router.get(
    "/devices",
    operation_id="list_devices",
    summary="Registered devices, most recently registered first",
    tags=["devices"],
    response_model=Page[RegisteredDevice],
    responses=_responses(
        {
            400: {"model": ErrorResponse, "description": "malformed_request, untrusted_host, cursor_invalid"},
            410: {"model": ErrorResponse, "description": "cursor_expired"},
        }
    ),
    openapi_extra=openapi_extra("list_devices"),
)
async def list_devices(
    request: Request,
    principal: Annotated[Principal, Depends(authorized("list_devices"))],
    _known: KnownParameters,
    cursor: Cursor = None,
    limit: Limit = 50,
) -> Page[RegisteredDevice]:
    """Only the devices the credential may access. Cursors are bound to the credential's client and expire after
    24 hours; a cursor of another client is invalid."""
    try:
        items, next_cursor = await _service(request).list_devices(principal, cursor, limit)
    except DeviceError as e:
        raise _fail(e) from None
    return Page[RegisteredDevice](
        items=items, page=PageInfo(next_cursor=next_cursor, has_more=next_cursor is not None, limit=limit)
    )


@router.get(
    "/devices/{device_id}",
    operation_id="get_device",
    summary="One registered device",
    tags=["devices"],
    response_model=RegisteredDevice,
    responses=_responses(_NOT_FOUND),
    openapi_extra=openapi_extra("get_device"),
)
async def get_device(
    request: Request,
    device_id: DevicePath,
    principal: Annotated[Principal, Depends(authorized("get_device"))],
    _known: KnownParameters,
) -> RegisteredDevice:
    try:
        return await _service(request).get(principal, device_id)
    except DeviceError as e:
        raise _fail(e) from None


@router.patch(
    "/devices/{device_id}",
    operation_id="update_device",
    summary="Change the display name of a device",
    tags=["devices"],
    response_model=RegisteredDevice,
    responses=_responses(_NOT_FOUND),
    openapi_extra=openapi_extra("update_device"),
)
async def update_device(
    request: Request,
    device_id: DevicePath,
    body: DeviceUpdate,
    principal: Annotated[Principal, Depends(authorized("update_device"))],
    _known: KnownParameters,
) -> RegisteredDevice:
    """``display_name: null`` clears the name. Names are normalised (NFC, trimmed); control and format characters are
    refused. A revoked device can still be renamed."""
    try:
        return await _service(request).update(principal, device_id, body.display_name)
    except DeviceError as e:
        raise _fail(e) from None


@router.post(
    "/devices/{device_id}/revocation",
    operation_id="revoke_device",
    summary="Revoke a device: the gateway refuses its connections",
    tags=["devices"],
    response_model=RegisteredDevice,
    responses=_responses(
        _NOT_FOUND, {422: {"model": ErrorResponse, "description": "request_validation_failed, idempotency_key_reused"}}
    ),
    openapi_extra=openapi_extra("revoke_device"),
)
async def revoke_device(
    request: Request,
    device_id: DevicePath,
    principal: Annotated[Principal, Depends(authorized("revoke_device"))],
    _known: KnownParameters,
    idempotency_key: IdempotencyKey = None,
) -> RegisteredDevice:
    """Requires admin. Idempotent: revoking a revoked device answers 200 with the first revocation time. The device is
    disconnected first; if recording the revocation fails the answer is 503 and the device is not revoked. Its
    records are kept until deleted."""
    try:
        outcome = await _service(request).revoke(principal, device_id, idempotency_key)
    except DeviceError as e:
        raise _fail(e) from None
    return outcome.device


@router.post(
    "/devices/{device_id}/connection-attempts",
    operation_id="request_connection",
    summary="Ask the gateway to connect now, within its reconnect policy",
    tags=["devices"],
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ConnectionAttempt,
    responses=_responses(
        _NOT_FOUND,
        {
            403: {"model": ErrorResponse, "description": "forbidden, consent_required"},
            409: {"model": ErrorResponse, "description": _CONFLICT_DOC},
        },
    ),
    openapi_extra=openapi_extra("request_connection"),
)
async def request_connection(
    request: Request,
    device_id: DevicePath,
    principal: Annotated[Principal, Depends(authorized("request_connection"))],
    _known: KnownParameters,
) -> ConnectionAttempt:
    """Needs the user's consent to local storage: what a connected device sends is recorded. Not idempotent.
    ``accepted: false`` with ``reason`` ``busy`` (connecting or connected), ``reconnect_scheduled``
    (the gateway's backoff is running) or ``cooldown`` (a request within the last 5 s) leaves the gateway as it is."""
    try:
        return await _service(request).request_connection(principal, device_id)
    except DeviceError as e:
        raise _fail(e) from None


@router.post(
    "/devices/{device_id}/disconnection",
    operation_id="disconnect_device",
    summary="Close the connection and stop managing the device until a connection is requested again",
    tags=["devices"],
    response_model=ConnectionAttempt,
    responses=_responses(_NOT_FOUND),
    openapi_extra=openapi_extra("disconnect_device"),
)
async def disconnect_device(
    request: Request,
    device_id: DevicePath,
    principal: Annotated[Principal, Depends(authorized("disconnect_device"))],
    _known: KnownParameters,
) -> ConnectionAttempt:
    """Idempotent. Nothing reconnects by itself afterwards: ``request_connection`` starts the gateway's connection
    again. The registration, stored records and consent are unchanged; the time while disconnected is a gap.
    ``accepted: false`` with ``reason`` ``still_closing``: the connection is ending but has not ended yet."""
    try:
        return await _service(request).disconnect(principal, device_id)
    except DeviceError as e:
        raise _fail(e) from None


# ------------------------------------------------------------------------------- USB bench link (bench mode)
@router.get(
    "/bench/usb/ports",
    operation_id="list_usb_ports",
    summary="The serial ports of this computer, for the USB bench link",
    tags=["bench"],
    response_model=UsbPortList,
    responses=_responses(),
    openapi_extra=openapi_extra("list_usb_ports"),
)
async def list_usb_ports(
    request: Request,
    principal: Annotated[Principal, Depends(authorized("list_usb_ports"))],
    _known: KnownParameters,
) -> UsbPortList:
    """Reads the operating system's port list; opens no port. Outside bench mode ``enabled`` is false and the list is
    empty. ``last_probe`` is the outcome of the last discovery scan on that port."""
    return _service(request).usb_ports(principal)


@router.get(
    "/bench/usb/raw",
    operation_id="list_usb_raw_samples",
    summary="The bench firmware's raw sensor values of the current USB connection (memory only)",
    tags=["bench"],
    response_model=UsbRawSamples,
    responses=_responses(),
    openapi_extra=openapi_extra("list_usb_raw_samples"),
)
async def list_usb_raw_samples(
    request: Request,
    principal: Annotated[Principal, Depends(authorized("list_usb_raw_samples"))],
    _known: KnownParameters,
) -> UsbRawSamples:
    """The diagnostic firmware sends one raw-sample line a second while the gateway is subscribed. They are kept in
    memory for the current connection only (the last 120), never stored and never passed to the gate or the model.
    Outside bench mode ``enabled`` is false and the list is empty."""
    return _service(request).usb_raw_samples(principal)


@router.put(
    "/bench/usb/port",
    operation_id="select_usb_port",
    summary="Restrict discovery to one serial port, or probe every Espressif USB port",
    tags=["bench"],
    response_model=UsbPortList,
    responses=_responses(
        {
            404: {"model": ErrorResponse, "description": "not_found (the port is not in the operating system's list)"},
            409: {
                "model": ErrorResponse,
                "description": "conflict (a port was named, but the gateway is not in bench mode)",
            },
        }
    ),
    openapi_extra=openapi_extra("select_usb_port"),
)
async def select_usb_port(
    request: Request,
    body: UsbPortSelection,
    principal: Annotated[Principal, Depends(authorized("select_usb_port"))],
    _known: KnownParameters,
) -> UsbPortList:
    """Takes effect at the next discovery scan. A registered device keeps its own port reference. The choice is not
    kept across a restart of the gateway (the bench port setting applies again)."""
    try:
        return _service(request).select_usb_port(principal, body.port)
    except DeviceNotFoundError:
        raise ApiError(404, ErrorCode.NOT_FOUND, "No such serial port; refresh the list.") from None
    except DeviceError as e:
        raise _fail(e) from None


@router.get(
    "/devices/{device_id}/status",
    operation_id="get_device_health",
    summary="Connection, freshness, latest status, battery (uncalibrated) and compatibility",
    tags=["devices"],
    response_model=DeviceHealth,
    responses=_responses(_NOT_FOUND),
    openapi_extra=openapi_extra("get_device_health"),
)
async def get_device_health(
    request: Request,
    device_id: DevicePath,
    principal: Annotated[Principal, Depends(authorized("get_device_health"))],
    _known: KnownParameters,
) -> DeviceHealth:
    """``battery_mv_uncalibrated`` is null unless the device's hardware line senses its battery (the as-built
    hardware does not). Missing values are null, never zero."""
    try:
        return await _service(request).health(principal, device_id)
    except DeviceError as e:
        raise _fail(e) from None


@router.get(
    "/devices/{device_id}/capabilities",
    operation_id="get_device_capabilities",
    summary="Declared capabilities as classified by the gateway policy (not negotiated)",
    tags=["devices"],
    response_model=CapabilityView,
    responses=_responses(_NOT_FOUND),
    openapi_extra=openapi_extra("get_device_capabilities"),
)
async def get_device_capabilities(
    request: Request,
    device_id: DevicePath,
    principal: Annotated[Principal, Depends(authorized("get_device_capabilities"))],
    _known: KnownParameters,
) -> CapabilityView:
    """Empty lists and ``assessed_at: null`` until the device has been assessed in this process run."""
    try:
        return await _service(request).capabilities(principal, device_id)
    except DeviceError as e:
        raise _fail(e) from None


@router.get(
    "/devices/{device_id}/compatibility",
    operation_id="get_device_compatibility",
    summary="Latest compatibility assessment with every finding",
    tags=["devices"],
    response_model=CompatibilityReport,
    responses=_responses({404: {"model": ErrorResponse, "description": "device_not_found, not_found (not assessed)"}}),
    openapi_extra=openapi_extra("get_device_compatibility"),
)
async def get_device_compatibility(
    request: Request,
    device_id: DevicePath,
    principal: Annotated[Principal, Depends(authorized("get_device_compatibility"))],
    _known: KnownParameters,
) -> CompatibilityReport:
    try:
        return await _service(request).compatibility(principal, device_id)
    except DeviceError as e:
        raise _fail(e) from None


@router.get(
    "/devices/{device_id}/live",
    operation_id="get_live_snapshot",
    summary="Latest inference and status with independent freshness",
    tags=["live"],
    response_model=LiveSnapshot,
    responses=_responses(_NOT_FOUND),
    openapi_extra=openapi_extra("get_live_snapshot"),
)
async def get_live_snapshot(
    request: Request,
    device_id: DevicePath,
    principal: Annotated[Principal, Depends(authorized("get_live_snapshot"))],
    _known: KnownParameters,
) -> LiveSnapshot:
    """Values of the device's current session only. ``current`` requires a value received in this process run, on
    the boot the gateway is admitting now, within the freshness limit; a value only in the store is ``stale``; no
    value is ``unavailable`` (and null). No inference is computed here."""
    try:
        return await _service(request).live(principal, device_id)
    except DeviceError as e:
        raise _fail(e) from None
