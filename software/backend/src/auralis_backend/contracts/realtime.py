"""Planned real-time contract: WebSocket ``/api/v1/ws`` (realtime-event-contract.md).

Not served by this release. The models fix the envelope and every message so the frontend can generate types and
validate payloads now (``contracts/asyncapi/realtime-v1.json``).

Rules:

* **open:** ``GET /api/v1/ws?ticket=...`` with a single-use ticket from ``POST /api/v1/realtime/tickets`` and an
  ``Origin`` in the configured CORS origins; otherwise the upgrade is refused (HTTP 401/403, no socket);
* **subscribe:** the client names topics and at most ``MAX_DEVICES_PER_SUBSCRIPTION`` devices; the server answers
  ``subscribed`` and then one ``snapshot`` per device (latest values with freshness), then deltas;
* **sequence:** every server message carries ``seq`` (per connection, from 1, no gaps). A gap the client sees is
  a client-side loss; it resubscribes with ``resume_cursor`` (the last ``change_cursor`` it applied) and the
  server replays persisted changes after it or answers ``resync_required``;
* **bounded:** each connection has a queue of ``CLIENT_QUEUE_LIMIT`` messages. Latest-value messages (inference,
  status, link diagnostics) are coalesced per device when the queue is over half full; events, gaps and state
  transitions are never dropped silently: if they do not fit, the server sends ``closing`` (``slow_consumer``) and
  closes with 4008, and the client resumes from its cursor;
* **heartbeat:** the server sends ``heartbeat`` every ``HEARTBEAT_S`` seconds; a client that sends nothing for
  ``CLIENT_IDLE_TIMEOUT_S`` seconds (``ping`` counts) is closed with 4002;
* **state, not just data:** a value is shown with its ``freshness`` and ``origin``; ``unavailable`` and ``stale``
  are explicit states, never an absent field.
"""

from __future__ import annotations

from typing import Annotated, Any, Final, Literal

from pydantic import Field

from ..domain.application import LiveSnapshot, SyncState
from ..domain.common import ContractModel, DeviceId, UtcTimestamp
from ..domain.records import DeviceEventRecord, DeviceStatusRecord, InferenceWindowRecord, LinkDiagnosticsRecord
from ..domain.sessions import CompatibilityReport, ConnectionState, DataGap

REALTIME_VERSION: Final = 1
MAX_DEVICES_PER_SUBSCRIPTION: Final = 8
MAX_CONNECTIONS_PER_IDENTITY: Final = 4
CLIENT_QUEUE_LIMIT: Final = 256
HEARTBEAT_S: Final = 15
CLIENT_IDLE_TIMEOUT_S: Final = 60
MAX_CLIENT_MESSAGE_BYTES: Final = 4096

Topic = Literal["live", "device_health", "connection", "events", "gaps", "sync"]
CURSOR = r"^[A-Za-z0-9_-]{16,128}$"

#: WebSocket close codes (RFC 6455 private range 4000-4999 for application codes).
CLOSE_CODES: Final = {
    1000: "normal closure (client unsubscribed and closed)",
    1001: "server shutting down; reconnect with resume_cursor after a back-off",
    4001: "unauthenticated: ticket missing, expired or already used",
    4002: "client idle timeout",
    4003: "forbidden: device not accessible to this identity",
    4008: "slow consumer: queue limit reached; resume from the last applied change_cursor",
    4009: "subscription limit reached",
    4400: "protocol error: malformed or oversized client message",
}


# ------------------------------------------------------------------------------------------- client -> server
class Subscribe(ContractModel):
    type: Literal["subscribe"] = "subscribe"
    request_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,36}$")
    topics: list[Topic] = Field(min_length=1, max_length=6)
    device_ids: list[DeviceId] = Field(min_length=1, max_length=MAX_DEVICES_PER_SUBSCRIPTION)
    resume_cursor: str | None = Field(default=None, pattern=CURSOR)


class Unsubscribe(ContractModel):
    type: Literal["unsubscribe"] = "unsubscribe"
    request_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,36}$")


class Ping(ContractModel):
    type: Literal["ping"] = "ping"


ClientMessage = Annotated[Subscribe | Unsubscribe | Ping, Field(discriminator="type")]


# ------------------------------------------------------------------------------------------- server -> client
class _Server(ContractModel):
    v: Literal[1] = REALTIME_VERSION
    seq: int = Field(ge=1, description="Per-connection message sequence, from 1, without gaps.")
    sent_at: UtcTimestamp


class Welcome(_Server):
    type: Literal["welcome"] = "welcome"
    connection_id: str = Field(pattern=r"^wsc_[0-9a-z]{20,40}$")
    heartbeat_s: int = HEARTBEAT_S
    queue_limit: int = CLIENT_QUEUE_LIMIT
    max_devices: int = MAX_DEVICES_PER_SUBSCRIPTION


class Subscribed(_Server):
    type: Literal["subscribed"] = "subscribed"
    request_id: str
    topics: list[Topic]
    device_ids: list[DeviceId]
    resumed: bool = Field(description="True if changes after resume_cursor are being replayed.")


class Snapshot(_Server):
    type: Literal["snapshot"] = "snapshot"
    device_id: DeviceId
    live: LiveSnapshot
    sync: SyncState
    change_cursor: str | None = Field(pattern=CURSOR)


class ConnectionStateChanged(_Server):
    type: Literal["connection_state_changed"] = "connection_state_changed"
    device_id: DeviceId
    from_state: ConnectionState
    to_state: ConnectionState
    reason: str = Field(max_length=200)


class CompatibilityAssessed(_Server):
    type: Literal["compatibility_assessed"] = "compatibility_assessed"
    device_id: DeviceId
    report: CompatibilityReport


class InferenceWindowAdmitted(_Server):
    type: Literal["inference_window"] = "inference_window"
    device_id: DeviceId
    change_cursor: str | None = Field(pattern=CURSOR, description="Null until persistence exists.")
    record: InferenceWindowRecord


class DeviceStatusAdmitted(_Server):
    type: Literal["device_status"] = "device_status"
    device_id: DeviceId
    change_cursor: str | None = Field(pattern=CURSOR)
    record: DeviceStatusRecord


class DeviceEventAdmitted(_Server):
    type: Literal["device_event"] = "device_event"
    device_id: DeviceId
    change_cursor: str | None = Field(pattern=CURSOR)
    record: DeviceEventRecord


class LinkDiagnosticsAdmitted(_Server):
    type: Literal["link_diagnostics"] = "link_diagnostics"
    device_id: DeviceId
    record: LinkDiagnosticsRecord


class GapDetected(_Server):
    type: Literal["data_gap"] = "data_gap"
    device_id: DeviceId
    change_cursor: str | None = Field(pattern=CURSOR)
    gap: DataGap


class FreshnessChanged(_Server):
    """A stream became stale or unavailable (no new record within its freshness limit), or current again."""

    type: Literal["freshness_changed"] = "freshness_changed"
    device_id: DeviceId
    stream: Literal["inference", "device_status"]
    freshness: Literal["current", "stale", "unavailable"]
    last_received_at: UtcTimestamp | None


class SyncChanged(_Server):
    type: Literal["sync_changed"] = "sync_changed"
    device_id: DeviceId
    sync: SyncState


class Coalesced(_Server):
    """Latest-value messages were coalesced because the client fell behind (count per stream)."""

    type: Literal["coalesced"] = "coalesced"
    device_id: DeviceId
    dropped: dict[Literal["inference_window", "device_status", "link_diagnostics"], int]


class Heartbeat(_Server):
    type: Literal["heartbeat"] = "heartbeat"


class Pong(_Server):
    type: Literal["pong"] = "pong"


class ResyncRequired(_Server):
    type: Literal["resync_required"] = "resync_required"
    reason: Literal["cursor_expired", "cursor_invalid", "gateway_restarted_without_persistence"]


class RealtimeError(_Server):
    type: Literal["error"] = "error"
    code: str = Field(pattern=r"^[a-z_]+$", description="An ErrorCode value.")
    message: str
    request_id: str | None


class Closing(_Server):
    type: Literal["closing"] = "closing"
    close_code: int
    reason: Literal["server_shutdown", "slow_consumer", "unauthenticated", "forbidden", "idle", "protocol_error"]


ServerMessage = Annotated[
    Welcome
    | Subscribed
    | Snapshot
    | ConnectionStateChanged
    | CompatibilityAssessed
    | InferenceWindowAdmitted
    | DeviceStatusAdmitted
    | DeviceEventAdmitted
    | LinkDiagnosticsAdmitted
    | GapDetected
    | FreshnessChanged
    | SyncChanged
    | Coalesced
    | Heartbeat
    | Pong
    | ResyncRequired
    | RealtimeError
    | Closing,
    Field(discriminator="type"),
]

CLIENT_MESSAGES: Final = (Subscribe, Unsubscribe, Ping)
SERVER_MESSAGES: Final = (
    Welcome,
    Subscribed,
    Snapshot,
    ConnectionStateChanged,
    CompatibilityAssessed,
    InferenceWindowAdmitted,
    DeviceStatusAdmitted,
    DeviceEventAdmitted,
    LinkDiagnosticsAdmitted,
    GapDetected,
    FreshnessChanged,
    SyncChanged,
    Coalesced,
    Heartbeat,
    Pong,
    ResyncRequired,
    RealtimeError,
    Closing,
)
#: Messages that may be coalesced under backpressure; every other server message is delivered or the socket closes.
COALESCIBLE: Final = frozenset({"inference_window", "device_status", "link_diagnostics"})


def asyncapi_document(schemas: dict[str, Any]) -> dict[str, Any]:
    """AsyncAPI 3.0 description of the planned socket. ``schemas`` maps model names to their JSON Schemas."""

    def type_of(model: type[ContractModel]) -> str:
        return str(model.model_fields["type"].default)

    def message(model: type[ContractModel]) -> dict[str, Any]:
        return {
            "name": type_of(model),
            "title": model.__name__,
            "summary": (model.__doc__ or model.__name__).strip().splitlines()[0],
            "contentType": "application/json",
            "payload": {"$ref": f"#/components/schemas/{model.__name__}"},
        }

    messages = {m.__name__: message(m) for m in (*CLIENT_MESSAGES, *SERVER_MESSAGES)}
    return {
        "asyncapi": "3.0.0",
        "info": {
            "title": "AURALIS real-time API (planned)",
            "version": f"{REALTIME_VERSION}.0.0-planned",
            "description": (__doc__ or "").strip(),
            "x-implementation-status": "planned",
        },
        "servers": {
            "local": {
                "host": "127.0.0.1:8765",
                "protocol": "ws",
                "description": "Loopback development gateway. Network exposure requires wss (TLS).",
            }
        },
        "channels": {
            "realtime": {
                "address": "/api/v1/ws",
                "messages": {name: {"$ref": f"#/components/messages/{name}"} for name in messages},
                "bindings": {
                    "ws": {
                        "query": {
                            "type": "object",
                            "required": ["ticket"],
                            "properties": {"ticket": {"type": "string", "pattern": r"^[A-Za-z0-9_-]{32,64}$"}},
                        }
                    }
                },
            }
        },
        "operations": {
            "sendClientMessage": {
                "action": "receive",
                "channel": {"$ref": "#/channels/realtime"},
                "messages": [{"$ref": f"#/channels/realtime/messages/{m.__name__}"} for m in CLIENT_MESSAGES],
            },
            "receiveServerMessage": {
                "action": "send",
                "channel": {"$ref": "#/channels/realtime"},
                "messages": [{"$ref": f"#/channels/realtime/messages/{m.__name__}"} for m in SERVER_MESSAGES],
            },
        },
        "components": {
            "messages": messages,
            "schemas": schemas,
        },
        "x-close-codes": {str(k): v for k, v in CLOSE_CODES.items()},
        "x-limits": {
            "max_devices_per_subscription": MAX_DEVICES_PER_SUBSCRIPTION,
            "max_connections_per_identity": MAX_CONNECTIONS_PER_IDENTITY,
            "client_queue_limit": CLIENT_QUEUE_LIMIT,
            "heartbeat_s": HEARTBEAT_S,
            "client_idle_timeout_s": CLIENT_IDLE_TIMEOUT_S,
            "max_client_message_bytes": MAX_CLIENT_MESSAGE_BYTES,
            "coalescible_messages": sorted(COALESCIBLE),
        },
    }
