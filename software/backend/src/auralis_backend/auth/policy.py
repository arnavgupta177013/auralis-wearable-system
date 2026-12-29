"""Authorisation policy: the operation-permission matrix, the principal and its resource boundaries (ADR-B11
conditions 4-6, 20).

Deny by default
    Every application operation, served or planned, has exactly one ``OperationPolicy`` here. A route under
    ``/api/`` without a policy, or a served route whose policy is not marked implemented, stops the application from
    starting (``verify_routes``). The HTTP layer authenticates every ``/api/`` request except the few public
    bootstrap operations *before* routing (``api/security.py``), so an unknown path, a forgotten dependency or a
    future route cannot be reached anonymously; the route dependency then checks the scope from this matrix.

Scopes, not presentation modes
    Authorisation is decided from the credential's scopes and resource access only. Frontend presentation modes
    (for example a research or simplified view) are not roles and grant nothing.

Resource boundaries
    ``ResourceAccess`` lists the devices and data origins a principal may see. The single local identity of the
    prototype sees every device and every origin, but downstream services must still filter every query through it
    (``allows_device``, ``allows_origin``) and must answer an inaccessible object exactly like a missing one, so the
    existence of another device's or session's record is never disclosed (conditions 5 and 6). Access never relabels
    data: a ``device_synthetic`` or ``simulated`` record stays what it is whatever the principal may read.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Final, Literal

from ..domain.common import DataOrigin
from .credentials import Scope


class Authentication(StrEnum):
    """How an operation's caller is identified."""

    #: Bootstrap: no credential exists yet. Exact Origin, custom header and JSON body are required instead, and
    #: the operation can only hand out what the gateway console shows to its operator.
    PUBLIC_BOOTSTRAP = "public_bootstrap"
    #: The refresh cookie (HttpOnly, SameSite=Strict, path-restricted) plus exact Origin and custom header (CSRF).
    REFRESH_COOKIE = "refresh_cookie"
    #: ``Authorization: Bearer`` access credential.
    BEARER = "bearer"


class RateClass(StrEnum):
    READ = "read"
    WRITE = "write"
    TICKET = "ticket"
    ENROLMENT_CODE = "enrolment_code"
    ENROLMENT = "enrolment"
    REFRESH = "refresh"
    #: Failed bearer authentications (all clients together).
    AUTH_FAILURE = "auth_failure"


class ResourceGuard(StrEnum):
    """Object-level checks a downstream service must apply (condition 6)."""

    DEVICE = "device"
    SESSION = "session"
    ORIGIN = "origin"
    NOTIFICATION = "notification"
    EXPORT = "export"
    DELETION = "deletion"
    CLIENT = "client"
    SIMULATOR_RUN = "simulator_run"


Status = Literal["implemented", "planned"]


@dataclass(frozen=True)
class OperationPolicy:
    operation_id: str
    method: str
    path: str  # under /api/v1
    authentication: Authentication
    scope: Scope | None
    rate_class: RateClass
    guards: tuple[ResourceGuard, ...] = ()
    status: Status = "planned"
    #: Bulk disclosure or irreversible change (exports, deletion): logged at warning level when refused.
    sensitive: bool = False

    def __post_init__(self) -> None:
        if (self.authentication is Authentication.BEARER) != (self.scope is not None):
            raise ValueError(f"{self.operation_id}: bearer operations need a scope; bootstrap operations have none")


_B, _P, _C = Authentication.BEARER, Authentication.PUBLIC_BOOTSTRAP, Authentication.REFRESH_COOKIE
_R, _W, _X, _A = Scope.READ, Scope.WRITE, Scope.EXPORT, Scope.ADMIN
_DEV, _SES, _ORI = ResourceGuard.DEVICE, ResourceGuard.SESSION, ResourceGuard.ORIGIN


def _op(
    operation_id: str,
    method: str,
    path: str,
    scope: Scope | None,
    guards: tuple[ResourceGuard, ...] = (),
    *,
    auth: Authentication = _B,
    rate: RateClass | None = None,
    status: Status = "planned",
    sensitive: bool = False,
) -> OperationPolicy:
    if rate is None:
        rate = RateClass.READ if method == "GET" else RateClass.WRITE
    return OperationPolicy(operation_id, method, path, auth, scope, rate, guards, status, sensitive)


#: Every application operation (application-api-contract.md section 4 and the authentication operations). The scope
#: of each planned operation equals its ``x-required-scope`` in planned-v1.json (asserted by the tests).
_OPERATIONS: Final = (
    # authentication and identity (implemented)
    _op("request_enrolment_code", "POST", "/auth/enrolment-codes", None, auth=_P, rate=RateClass.ENROLMENT_CODE,
        status="implemented"),
    _op("enrol_client", "POST", "/auth/enrolment", None, auth=_P, rate=RateClass.ENROLMENT, status="implemented"),
    _op("refresh_session", "POST", "/auth/session/refresh", None, auth=_C, rate=RateClass.REFRESH,
        status="implemented"),
    _op("end_session", "POST", "/auth/session/logout", None, auth=_C, rate=RateClass.REFRESH, status="implemented"),
    _op("list_auth_clients", "GET", "/auth/clients", _A, (ResourceGuard.CLIENT,), status="implemented"),
    _op("revoke_auth_client", "POST", "/auth/clients/{client_id}/revocation", _A, (ResourceGuard.CLIENT,),
        status="implemented"),
    _op("get_local_identity", "GET", "/identity", _R, status="implemented"),
    _op("create_realtime_ticket", "POST", "/realtime/tickets", _R, rate=RateClass.TICKET, status="implemented"),
    # identity and system
    _op("list_feature_availability", "GET", "/features", _R, status="implemented"),
    # onboarding and devices
    _op("get_discovery", "GET", "/discovery", _R, status="implemented"),
    _op("start_scan", "POST", "/discovery/scans", _W, status="implemented"),
    _op("register_device", "POST", "/devices", _W, status="implemented"),
    _op("list_devices", "GET", "/devices", _R, (_DEV,), status="implemented"),
    _op("get_device", "GET", "/devices/{device_id}", _R, (_DEV,), status="implemented"),
    _op("update_device", "PATCH", "/devices/{device_id}", _W, (_DEV,), status="implemented"),
    _op("revoke_device", "POST", "/devices/{device_id}/revocation", _A, (_DEV,), status="implemented"),
    _op("request_connection", "POST", "/devices/{device_id}/connection-attempts", _W, (_DEV,), status="implemented"),
    _op("disconnect_device", "POST", "/devices/{device_id}/disconnection", _W, (_DEV,), status="implemented"),
    # USB bench link (bench mode): the serial ports of this computer, and which one discovery probes
    _op("list_usb_ports", "GET", "/bench/usb/ports", _R, status="implemented"),
    _op("select_usb_port", "PUT", "/bench/usb/port", _W, status="implemented"),
    _op("list_usb_raw_samples", "GET", "/bench/usb/raw", _R, status="implemented"),
    _op("get_device_health", "GET", "/devices/{device_id}/status", _R, (_DEV,), status="implemented"),
    _op("get_device_capabilities", "GET", "/devices/{device_id}/capabilities", _R, (_DEV,), status="implemented"),
    _op("get_device_compatibility", "GET", "/devices/{device_id}/compatibility", _R, (_DEV,), status="implemented"),
    _op("get_live_snapshot", "GET", "/devices/{device_id}/live", _R, (_DEV, _ORI), status="implemented"),
    # recording sessions and history
    _op("list_sessions", "GET", "/sessions", _R, (_DEV, _ORI), status="implemented"),
    _op("get_session", "GET", "/sessions/{session_id}", _R, (_SES, _DEV, _ORI), status="implemented"),
    _op("list_session_inferences", "GET", "/sessions/{session_id}/inferences", _R, (_SES, _DEV, _ORI),
        status="implemented"),
    _op("list_session_status", "GET", "/sessions/{session_id}/device-status", _R, (_SES, _DEV, _ORI),
        status="implemented"),
    _op("list_session_events", "GET", "/sessions/{session_id}/events", _R, (_SES, _DEV, _ORI), status="implemented"),
    _op("list_session_gaps", "GET", "/sessions/{session_id}/gaps", _R, (_SES, _DEV, _ORI), status="implemented"),
    _op("get_session_analytics", "GET", "/sessions/{session_id}/analytics", _R, (_SES, _DEV, _ORI),
        status="implemented"),
    _op("list_session_annotations", "GET", "/sessions/{session_id}/annotations", _R, (_SES, _DEV, _ORI),
        status="implemented"),
    _op("create_session_annotation", "POST", "/sessions/{session_id}/annotations", _W, (_SES, _DEV, _ORI),
        status="implemented"),
    _op("get_trends", "GET", "/analytics/trends", _R, (_DEV, _ORI), status="implemented"),
    # synchronisation
    _op("get_sync_changes", "GET", "/sync/changes", _R, (_DEV, _ORI)),
    _op("get_sync_status", "GET", "/sync/status", _R, (_DEV,)),
    # preferences and notifications
    _op("get_preferences", "GET", "/preferences", _R),
    _op("replace_preferences", "PUT", "/preferences", _W),
    _op("list_notifications", "GET", "/notifications", _R, (ResourceGuard.NOTIFICATION, _DEV)),
    _op("acknowledge_notification", "POST", "/notifications/{notification_id}/acknowledgement", _W,
        (ResourceGuard.NOTIFICATION, _DEV)),
    # privacy, consent, export and deletion
    _op("get_privacy_summary", "GET", "/privacy", _R, status="implemented"),
    _op("replace_retention", "PUT", "/privacy/retention", _A, status="implemented", sensitive=True),
    _op("list_consents", "GET", "/consents", _R, status="implemented"),
    _op("grant_consent", "POST", "/consents", _W, status="implemented"),
    _op("withdraw_consent", "POST", "/consents/{purpose}/withdrawal", _W, status="implemented"),
    _op("create_export", "POST", "/exports", _X, (ResourceGuard.EXPORT, _DEV, _ORI), sensitive=True),
    _op("get_export", "GET", "/exports/{export_id}", _X, (ResourceGuard.EXPORT,), sensitive=True),
    _op("download_export", "GET", "/exports/{export_id}/content", _X, (ResourceGuard.EXPORT, _DEV, _ORI),
        sensitive=True),
    _op("create_deletion_request", "POST", "/deletion-requests", _A, (ResourceGuard.DELETION, _DEV, _SES),
        sensitive=True),
    _op("get_deletion_request", "GET", "/deletion-requests/{deletion_id}", _A, (ResourceGuard.DELETION,),
        sensitive=True),
    # simulator profile
    _op("list_simulator_scenarios", "GET", "/simulator/scenarios", _R),
    _op("start_simulator_run", "POST", "/simulator/runs", _W, (ResourceGuard.SIMULATOR_RUN,)),
    _op("stop_simulator_run", "POST", "/simulator/runs/{run_id}/stop", _W, (ResourceGuard.SIMULATOR_RUN,)),
)  # fmt: skip

OPERATION_POLICIES: Final[Mapping[str, OperationPolicy]] = {p.operation_id: p for p in _OPERATIONS}
if len(OPERATION_POLICIES) != len(_OPERATIONS):  # pragma: no cover - a duplicate is a defect of this table
    raise RuntimeError("duplicate operation id in the authorisation matrix")

#: Paths (under /api/v1) of the operations that are reached without a bearer credential. They are matched exactly,
#: before routing; everything else under /api/ is authenticated first.
PUBLIC_PATHS: Final = frozenset(
    p.path for p in _OPERATIONS if p.authentication is not Authentication.BEARER and p.status == "implemented"
)


@dataclass(frozen=True)
class TopicPolicy:
    """Who may receive a real-time topic (realtime-event-contract.md section 3)."""

    topic: str
    scope: Scope
    guards: tuple[ResourceGuard, ...]
    messages: tuple[str, ...]


#: Real-time message categories: each topic needs ``read`` and access to the subscribed device; messages that carry
#: records also need access to the record's origin. Connection-level messages (welcome, heartbeat, closing, ...) carry
#: no device data.
REALTIME_TOPICS: Final[Mapping[str, TopicPolicy]] = {
    t.topic: t
    for t in (
        TopicPolicy("live", _R, (_DEV, _ORI), ("snapshot", "inference_window", "freshness_changed")),
        TopicPolicy("device_health", _R, (_DEV, _ORI), ("device_status", "link_diagnostics", "freshness_changed")),
        TopicPolicy("connection", _R, (_DEV,), ("connection_state_changed", "compatibility_assessed")),
        TopicPolicy("events", _R, (_DEV, _ORI), ("device_event",)),
        TopicPolicy("gaps", _R, (_DEV, _ORI), ("data_gap",)),
        TopicPolicy("sync", _R, (_DEV,), ("sync_changed",)),
    )
}
#: Messages without device data, sent to every admitted connection.
REALTIME_CONNECTION_MESSAGES: Final = frozenset(
    {"welcome", "subscribed", "coalesced", "heartbeat", "pong", "resync_required", "error", "closing"}
)


@dataclass(frozen=True)
class ResourceAccess:
    """The devices and data origins a principal may see. ``devices`` None means every device."""

    devices: frozenset[str] | None = None
    origins: frozenset[DataOrigin] = field(default_factory=lambda: frozenset(DataOrigin))

    @property
    def unrestricted(self) -> bool:
        """Every device and every origin."""
        return self.devices is None and self.origins == frozenset(DataOrigin)

    def allows_device(self, device_id: str) -> bool:
        return self.devices is None or device_id in self.devices

    def allows_origin(self, origin: DataOrigin) -> bool:
        return origin in self.origins

    def filter_devices(self, device_ids: Iterable[str]) -> list[str]:
        """The accessible subset, in the given order (for list queries)."""
        return [d for d in device_ids if self.allows_device(d)]


#: The single local identity of the prototype: every device and every origin (scopes still limit what it may do).
LOCAL_OPERATOR_ACCESS: Final = ResourceAccess()


@dataclass(frozen=True)
class Principal:
    """An authenticated application client, as seen by an operation."""

    client_id: str
    scopes: frozenset[Scope]
    #: The browser origin the client enrolled from (tickets and refreshes are bound to it).
    origin: str
    access: ResourceAccess
    #: When the presented access credential expires (UTC).
    credential_expires_at: datetime

    def has_scope(self, scope: Scope) -> bool:
        return scope in self.scopes


class AuthorizationRefusedError(Exception):
    """The principal may not perform the operation (403 ``forbidden``)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def authorize(principal: Principal, policy: OperationPolicy) -> None:
    """Refuse unless the principal holds the operation's scope. Bootstrap operations are never authorised here."""
    if policy.scope is None:
        raise AuthorizationRefusedError("not_a_bearer_operation")
    if not principal.has_scope(policy.scope):
        raise AuthorizationRefusedError("insufficient_scope")


def authorize_device(principal: Principal, device_id: str) -> None:
    """Object-level check for a device; a refusal must be answered like a missing device (no existence oracle)."""
    if not principal.access.allows_device(device_id):
        raise AuthorizationRefusedError("device_not_accessible")


def authorize_origin(principal: Principal, origin: DataOrigin) -> None:
    if not principal.access.allows_origin(origin):
        raise AuthorizationRefusedError("origin_not_accessible")
