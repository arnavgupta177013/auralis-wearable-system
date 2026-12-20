# Real-time event contract (WebSocket, version 1)

| item | value |
|---|---|
| status | **planned**: the stream is not served by this release. The models and the AsyncAPI document are implemented and tested. Since 20 Dec 2026 the ticket operation is served and the admission and subscription authorisation the stream will use are implemented and tested (`auth/websocket.py`, section 1.1) |
| code | `software/backend/src/auralis_backend/contracts/realtime.py` |
| machine-readable | `software/backend/contracts/asyncapi/realtime-v1.json` (AsyncAPI 3.0; payload schemas are the domain JSON Schemas); examples in `contracts/examples/realtime/` |
| milestone | application API and analytics |
| decision | ADR-B09 in [backend-architecture-decisions.md](backend-architecture-decisions.md) |

## 1. Connection

1. The client obtains a ticket with `POST /api/v1/realtime/tickets` (scope `read`). The ticket is single-use,
   valid for 30 s and bound to the identity, its scopes and the requesting `Origin` (ADR-B11 condition 13).
2. The client opens `GET /api/v1/ws?ticket=<ticket>`. The upgrade is refused with HTTP 401 if the ticket is
   missing, expired or used, and with HTTP 403 if the `Origin` is not one of the configured CORS origins or is not
   the origin the ticket was issued to, and with HTTP 503 while authentication is unavailable. In every case no
   socket is opened. **Single attempt**: a ticket presented to an upgrade is spent whether the upgrade is admitted
   or refused, including a refusal for a missing, foreign or other allowed `Origin` and for a missing `read` scope, so a
   refused page must ask for a new ticket. Only the 503 answer (authentication not serving) leaves it, and
   authentication drops every ticket when it stops or restarts. The ticket is the only credential in the URL, and it
   is useless after the upgrade.
   Bearer credentials never appear in a URL, and query strings are never logged.
3. The server sends `welcome` with the connection id and the limits (`heartbeat_s`, `queue_limit`, `max_devices`).
4. The client sends `subscribe` with topics, devices (at most 8) and optionally `resume_cursor`.
5. The server answers `subscribed`, then one `snapshot` per device, then deltas.

A given identity may hold at most 4 connections; a fifth is closed with 4009. Each connection sees only the
devices that its identity can access. A device the identity cannot access closes the connection with 4003, so no
error message leaks whether that device exists.

### 1.1 Admission as implemented (20 Dec 2026)

| check | refusal | close code if the socket were open |
|---|---|---|
| `Origin` missing or not allowed (the ticket presented is spent anyway) | 403 | 4003 |
| ticket missing, malformed, unknown, already used, expired, or of a revoked client | 401 | 4001 |
| ticket issued to another origin | 403 | 4003 |
| ticket's scopes lack `read` | 403 | 4003 |
| authentication unavailable | 503 | 1013 |
| fifth connection of a client | - | 4009 |
| subscription naming an unknown topic, more than 8 devices, no device, or an inaccessible device | - | 4003 |
| the client is revoked while connected (`still_authorized` false) | - | 4001 |

After admission every outgoing message is checked against its topic: a device-guarded topic delivers only for
subscribed devices, an origin-guarded topic only records of origins the principal may see. Connection-level messages
(`welcome`, `heartbeat`, ...) carry no device data and are always allowed. The real-time path is not routed in this
release; any other WebSocket under `/api` is closed with 4003 by the security middleware.

## 2. Envelope

Every server message has the same envelope:

| field | type | meaning |
|---|---|---|
| `v` | const 1 | envelope version |
| `type` | string | message type (section 3) |
| `seq` | int ≥ 1 | per-connection sequence, from 1, without gaps |
| `sent_at` | UTC instant | server send time |

A gap in `seq` means the client lost messages (it should not happen on one socket). The client then resubscribes
with `resume_cursor`. Client messages (`subscribe`, `unsubscribe`, `ping`) are at most 4 KiB; a larger or malformed
message closes the connection with 4400.

## 3. Messages

### 3.1 Client to server

| type | fields | answer |
|---|---|---|
| `subscribe` | `request_id`, `topics` (1-6 of `live`, `device_health`, `connection`, `events`, `gaps`, `sync`), `device_ids` (1-8), `resume_cursor` | `subscribed`, snapshots |
| `unsubscribe` | `request_id` | (stops deltas) |
| `ping` | - | `pong` |

### 3.2 Server to client

| type | topic | payload | snapshot / delta | dropped under pressure? |
|---|---|---|---|---|
| `welcome` | - | connection id, limits | once | no |
| `subscribed` | - | topics, devices, `resumed` | once per subscribe | no |
| `snapshot` | all | `LiveSnapshot` + `SyncState` + `change_cursor` | snapshot | no |
| `inference_window` | `live` | `InferenceWindowRecord` (window, provenance), `change_cursor` | delta | **coalesced** to the newest |
| `device_status` | `device_health` | `DeviceStatusRecord`, `change_cursor` | delta | **coalesced** to the newest |
| `link_diagnostics` | `device_health` | `LinkDiagnosticsRecord` | delta | **coalesced** to the newest |
| `freshness_changed` | `live`, `device_health` | stream, `current`/`stale`/`unavailable`, last receipt | delta | no |
| `connection_state_changed` | `connection` | from, to, reason | delta | no |
| `compatibility_assessed` | `connection` | `CompatibilityReport` (findings, `negotiated: false`) | delta | no |
| `device_event` | `events` | `DeviceEventRecord` (reliability, alert, faults, calibration, interlock, button, actuator fault) | delta | no |
| `data_gap` | `gaps` | `DataGap`, `change_cursor` | delta | no |
| `sync_changed` | `sync` | `SyncState` | delta | no |
| `coalesced` | - | counts of superseded messages per type | after coalescing | no |
| `heartbeat` | - | - | every 15 s | no |
| `pong` | - | - | on `ping` | no |
| `resync_required` | - | `cursor_expired`, `cursor_invalid`, `gateway_restarted_without_persistence` | when resume fails | no |
| `error` | - | `ErrorCode`, message, `request_id` | on a bad request | no |
| `closing` | - | close code and reason | before close | no |

How the specification's update categories map onto these messages:

| category | message(s) |
|---|---|
| telemetry and inference updates | `inference_window` (one per 5 s window; telemetry is not sent separately) |
| calibration state changes | `inference_window.calibration`, `device_status.calibration`, `device_event` (`calibration`, `calibration_invalidated`) |
| signal-quality changes | `inference_window.inference.reasons` and `.signal`; `device_status.sensors` |
| device-health changes | `device_status`, `link_diagnostics`, `freshness_changed` |
| connection-state transitions | `connection_state_changed`, `compatibility_assessed` |
| reliability events | `device_event` |
| synchronisation changes | `sync_changed`, `data_gap` |

## 4. Snapshot and delta

A `snapshot` is the complete latest state of one device: the newest window and status, each with its own
`Freshness`, the connection state, any open gap and the sync state. Deltas follow it. A snapshot is sent after
every `subscribe` and after a resume that cannot be served from the change log. The client replaces its state with
a snapshot and applies deltas in `seq` order.

**Stale, unavailable and received values are distinct.** A value is shown with its `freshness` and `origin`;
`unavailable` and `stale` are explicit states, never an absent field. A `freshness_changed` message is sent when a
stream crosses its limit ([backend-data-contracts.md](backend-data-contracts.md) section 6). The server does not
repeat unchanged values: there is one message per admitted record (about one every 5 s per device) and none
otherwise, apart from heartbeats.

## 5. Recovery

- Every persisted delta carries `change_cursor`, the position in the change log. Before persistence exists it is
  null and resume is unsupported (`resync_required: gateway_restarted_without_persistence`).
- After a reconnect the client subscribes with `resume_cursor` = the last cursor it applied. The server replays the
  persisted changes after it (`subscribed.resumed = true`) or, when the cursor is too old or unknown, sends
  `resync_required`. The client then fetches state over REST (`/sync/changes`, `/devices/{id}/live`) and
  resubscribes without a cursor.
- Client reconnect back-off: 1 s, doubling, at most 30 s, with jitter. After close code 1001 (server shutdown) the
  client waits at least 2 s.

## 6. Bounded queues and slow clients

- Each connection has a queue of 256 messages.
- When the queue is more than half full, latest-value messages (`inference_window`, `device_status`,
  `link_diagnostics`) for the same device are **coalesced**: the newest replaces the queued one and a `coalesced`
  message reports how many were superseded. The client can still fetch every record over REST.
- Events, gaps and state transitions are never dropped silently. If one does not fit, the server sends `closing`
  (`slow_consumer`) and closes with 4008. The client resumes from its cursor.
- A slow or stalled client never blocks ingestion or other clients: each connection has its own queue and sender
  task, owned by the task supervisor and cancelled when the socket closes.
- If no client message (a `ping` counts) arrives for 60 s, the connection closes with 4002.

## 7. Close codes

| code | meaning | client action |
|---|---|---|
| 1000 | normal closure | - |
| 1001 | server shutting down | reconnect after back-off with `resume_cursor` |
| 4001 | unauthenticated (ticket missing, expired or used) | get a new ticket |
| 4002 | idle timeout | reconnect; send `ping` at least every 30 s |
| 4003 | forbidden device | do not retry |
| 4008 | slow consumer | reconnect with `resume_cursor` |
| 4009 | connection or subscription limit | close another connection first |
| 4400 | malformed or oversized client message | fix the client; do not retry the same message |

## 8. Session isolation

A connection carries data only for the subscribed devices that its identity may access. There is no broadcast
topic. Simulated devices have their own `device_id` and origin `simulated`, and appear only when subscribed by id.
