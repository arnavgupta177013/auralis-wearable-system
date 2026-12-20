"""WebSocket admission and subscription authorisation (realtime-event-contract.md; ADR-B11 conditions 12, 13).

The real-time stream (``/api/v1/ws``) is not served by this release; this module is the authorisation it will use,
verified now so the stream cannot be added without it:

* ``admit``: the upgrade request's ``Origin`` must be an allowed origin (403 otherwise) and its ``ticket`` query
  parameter a valid, unexpired, unused ticket issued to a still-active client from that same origin (401; 403 for
  another origin). The ticket is spent by the attempt whatever its outcome. A refusal happens before the socket is
  accepted (HTTP 401/403, no socket). The bearer access credential is never accepted in the URL.
* ``ConnectionRegistry``: at most ``MAX_CONNECTIONS_PER_IDENTITY`` sockets per client (close 4009 beyond).
* ``SubscriptionAuthorizer``: a subscription needs ``read`` and access to every named device (close 4003
  otherwise, answered like a missing device); each outgoing message is checked against the topic's guards, so a
  record of an origin the principal may not see is never sent. Connections are re-checked against revocation
  (``still_authorized``): a revoked client's sockets are closed with 4001.
"""

from __future__ import annotations

import contextlib
import logging
from dataclasses import dataclass
from typing import Final

from ..contracts.realtime import MAX_CONNECTIONS_PER_IDENTITY, MAX_DEVICES_PER_SUBSCRIPTION
from ..domain.common import DataOrigin
from ..observability import OperationalEvent, get_logger, log_event
from .credentials import Scope
from .policy import REALTIME_CONNECTION_MESSAGES, REALTIME_TOPICS, AuthorizationRefusedError, Principal, ResourceGuard
from .service import AuthenticationFailedError, AuthService, AuthUnavailableError, OriginRefusedError

CLOSE_UNAUTHENTICATED: Final = 4001
CLOSE_FORBIDDEN: Final = 4003
CLOSE_LIMIT: Final = 4009
#: RFC 6455 "try again later": authentication is temporarily unavailable.
CLOSE_TRY_AGAIN: Final = 1013

_log = get_logger(__name__)


@dataclass(frozen=True)
class Admission:
    """The outcome of an upgrade request: a principal, or the HTTP status and close code of the refusal."""

    principal: Principal | None
    http_status: int
    close_code: int | None
    reason: str

    @property
    def admitted(self) -> bool:
        return self.principal is not None


def admit(service: AuthService, origin: str | None, ticket: str | None) -> Admission:
    admission = _admit(service, origin, ticket)
    if not admission.admitted:
        log_event(
            _log,
            OperationalEvent.AUTH_TICKET_REFUSED,
            logging.WARNING,
            reason=admission.reason,
            status=admission.http_status,
        )
    return admission


def _admit(service: AuthService, origin: str | None, ticket: str | None) -> Admission:
    if origin is None or origin not in service.allowed_origins:
        if ticket is not None:  # spent even when refused: a ticket is good for one attempt only
            with contextlib.suppress(AuthenticationFailedError, OriginRefusedError, AuthUnavailableError):
                service.consume_ticket(ticket, None)
        return Admission(None, 403, CLOSE_FORBIDDEN, "origin_not_allowed")
    try:
        principal = service.consume_ticket(ticket, origin)
    except AuthUnavailableError as e:
        return Admission(None, 503, CLOSE_TRY_AGAIN, e.reason)
    except OriginRefusedError as e:
        return Admission(None, 403, CLOSE_FORBIDDEN, e.reason)
    except AuthenticationFailedError as e:
        return Admission(None, 401, CLOSE_UNAUTHENTICATED, e.reason)
    if not principal.has_scope(Scope.READ):
        return Admission(None, 403, CLOSE_FORBIDDEN, "insufficient_scope")
    return Admission(principal, 101, None, "admitted")


class ConnectionLimitReachedError(Exception):
    """The client already holds the maximum number of sockets (close 4009)."""


class ConnectionRegistry:
    """Open sockets per client (bounded)."""

    def __init__(self, per_identity: int = MAX_CONNECTIONS_PER_IDENTITY) -> None:
        self.per_identity = per_identity
        self._open: dict[str, set[int]] = {}

    def register(self, principal: Principal, connection: int) -> None:
        current = self._open.setdefault(principal.client_id, set())
        if len(current) >= self.per_identity:
            raise ConnectionLimitReachedError(principal.client_id)
        current.add(connection)

    def release(self, principal: Principal, connection: int) -> None:
        current = self._open.get(principal.client_id)
        if current is not None:
            current.discard(connection)
            if not current:
                del self._open[principal.client_id]

    def count(self, client_id: str) -> int:
        return len(self._open.get(client_id, ()))


class SubscriptionAuthorizer:
    """What one admitted connection may subscribe to and receive."""

    def __init__(self, service: AuthService, principal: Principal) -> None:
        self._service = service
        self.principal = principal
        self.topics: frozenset[str] = frozenset()
        self.devices: frozenset[str] = frozenset()

    def subscribe(self, topics: list[str], device_ids: list[str]) -> None:
        """Replace the subscription; raises ``AuthorizationRefusedError`` (close 4003) without changing it."""
        if not topics or not device_ids or len(device_ids) > MAX_DEVICES_PER_SUBSCRIPTION:
            raise AuthorizationRefusedError("subscription_invalid")
        for topic in topics:
            policy = REALTIME_TOPICS.get(topic)
            if policy is None:
                raise AuthorizationRefusedError("unknown_topic")
            if not self.principal.has_scope(policy.scope):
                raise AuthorizationRefusedError("insufficient_scope")
        for device_id in device_ids:
            if not self.principal.access.allows_device(device_id):
                raise AuthorizationRefusedError("device_not_accessible")
        self.topics, self.devices = frozenset(topics), frozenset(device_ids)

    def may_send(self, message_type: str, device_id: str | None = None, origin: DataOrigin | None = None) -> bool:
        """Whether an outgoing message may be delivered on this connection (checked per message)."""
        if message_type in REALTIME_CONNECTION_MESSAGES:
            return True
        for topic in self.topics:
            policy = REALTIME_TOPICS[topic]
            if message_type not in policy.messages:
                continue
            if ResourceGuard.DEVICE in policy.guards and (device_id is None or device_id not in self.devices):
                continue
            if ResourceGuard.ORIGIN in policy.guards and (
                origin is None or not self.principal.access.allows_origin(origin)
            ):
                continue
            return True
        return False

    def still_authorized(self) -> bool:
        """False once the client was revoked (the connection must close with 4001)."""
        try:
            self._service.require_active(self.principal)
        except AuthenticationFailedError:
            return False
        return True
