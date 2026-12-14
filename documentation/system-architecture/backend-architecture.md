# Backend architecture (local gateway and application API)

| item | value |
|---|---|
| code | `software/backend/` (package `auralis_backend`, Python 3.11) |
| decisions | [backend-architecture-decisions.md](backend-architecture-decisions.md) (ADR-B01 to ADR-B14) |
| related | [ble-session-compatibility.md](ble-session-compatibility.md), [backend-data-contracts.md](backend-data-contracts.md), [application-api-contract.md](application-api-contract.md), [realtime-event-contract.md](realtime-event-contract.md), [offline-synchronization-architecture.md](offline-synchronization-architecture.md), [frontend-api-integration-matrix.md](frontend-api-integration-matrix.md), [backend-security-threat-model.md](backend-security-threat-model.md), [backend-verification-strategy.md](backend-verification-strategy.md) |
| evidence | [test-evidence/backend-foundation-test-record.md](test-evidence/backend-foundation-test-record.md) |
| status | **Foundation implemented and host-verified**: HTTP service with health endpoints, settings, lifecycle, logging, BLE compatibility gate and domain contracts. **Everything else on this page is design** and is marked *planned* |

AURALIS detects stress-like physiological patterns learned from a laboratory stressor (WESAD). Its score is an
uncalibrated logit, not a probability, and the system is not a medical device. The backend carries these limits
through unchanged: it adds no physiological measurement and no clinical interpretation.

## 1. Role and shape

The backend is a **local-first modular monolith**. It is one process on the user's computer (later possibly a
home hub) that does four things:

1. **gateway**: holds the BLE link to the wearable through the reference client and assesses compatibility
   (implemented, without the radio adapter);
2. **ingestion**: turns admitted records into canonical domain records with provenance and gaps (contracts
   implemented, service planned);
3. **persistence**: SQLite in WAL mode via SQLAlchemy 2 and Alembic (designed, section 6);
4. **application API**: REST and WebSocket for the companion frontend (contract published, not served).

No cloud service is needed for P4 operation. The server binds loopback only. Exposure on a network interface is
refused in code, and no setting enables it, until authentication is implemented and adversarially verified
(ADR-B05, ADR-B11).

```mermaid
flowchart LR
    subgraph device["Wearable (P4 perfboard as built, protocol v1.3)"]
        FW["Model D pipeline\n+ BLE peripheral"]
    end
    subgraph backend["auralis_backend (one process)"]
        T["Transport adapter\nbleak (planned) | simulator (planned)"]
        S["GatewayStream\n(reference client primitives)"]
        G["DeviceLink gate\ncompatibility + admission"]
        D["Domain contracts\n(Pydantic v2)"]
        I["Ingestion service (planned)"]
        P[("SQLite WAL (planned)")]
        A["Application services (planned)"]
        H["HTTP: /health/* (implemented)\n/api/v1/* (planned)"]
        W["WebSocket /api/v1/ws (planned)"]
        L["Lifecycle: registry + task supervisor"]
        O["Structured logging + redaction"]
    end
    FE["Companion frontend\n(not in this repository)"]
    FW -- "GATT notify (DATA), read (INFO)" --> T --> S --> G --> D --> I --> P
    P --> A --> H --> FE
    A --> W --> FE
```

### 1.1 Module map (implemented)

| module | responsibility | depends on |
|---|---|---|
| `settings.py` | typed configuration from `AURALIS_BACKEND_*`; refuses unsafe combinations at start-up | pydantic-settings |
| `app.py`, `runtime.py`, `__main__.py` | application factory, lifespan, runtime container, CLI (`serve`, `check-config`, `export-contracts`) | FastAPI, Uvicorn |
| `lifecycle.py` | `ComponentRegistry` (readiness), `TaskSupervisor` (bounded, named, cancelled at shutdown) | asyncio |
| `observability.py` | JSON/text log formatters, redaction, correlation id, exception frames without messages | logging |
| `api/middleware.py` | correlation id, trusted host, request-size limit, security headers, access log, uniform error envelope | ASGI |
| `api/health.py`, `api/errors.py` | `/health/live`, `/health/ready`; error mapping | FastAPI |
| `ble/compatibility.py` | pure assessment of DEVICE_INFO and the GATT profile | reference client `protocol` |
| `ble/stream.py` | DATA stream adapter built from the reference client's reassembler and decoder | reference client |
| `ble/gate.py` | per-peer state machine and admission | compatibility, stream, mapping |
| `ble/mapping.py` | reference-client serial records → domain models | domain |
| `ble/reconnect.py` | bounded back-off policy | - |
| `model_d.py` | frozen Model D identity constants (read-only mirror; a test compares them with the firmware header) | - |
| `domain/*` | canonical record and application models | pydantic |
| `contracts/*` | planned OpenAPI and AsyncAPI documents, examples, generator | FastAPI (never mounted) |

Dependency direction is strictly inward. `domain` imports nothing from `ble`, `api` or `contracts`. `ble` imports
`domain` and the reference client. `api` and `contracts` import `domain`. A planned module may depend on
implemented ones, never the reverse.

### 1.2 Planned modules (next milestones)

| module | milestone | purpose |
|---|---|---|
| `transport/bleak_adapter.py` | gateway, ingestion and persistence | wraps `auralis_ble.bleak_transport`; reports the GATT profile; feeds `DeviceLink` |
| `transport/simulated.py` | simulator and frontend handoff | deterministic scenarios ([frontend-api-integration-matrix.md](frontend-api-integration-matrix.md) section 4) |
| `ingestion/` | gateway, ingestion and persistence | consumes `GateResult`; idempotent writes; operational events |
| `persistence/` | gateway, ingestion and persistence | SQLAlchemy models, Alembic migrations, repositories |
| `services/` | application API and analytics | sessions, analytics, preferences, notifications, privacy |
| `api/v1/`, `realtime/` | application API and analytics | serve the published contracts |
| `auth/` | security and adversarial verification | local bearer tokens, scopes ([backend-security-threat-model.md](backend-security-threat-model.md)) |

## 2. Request path (implemented)

Middleware runs in this order. Each is plain ASGI, so errors raised before routing still carry the same headers
and error envelope:

1. **correlation id**: reuses a harmless `X-Request-ID` (8-64 characters of `[A-Za-z0-9._-]`) or generates one,
   and returns it on every response;
2. **trusted host**: the `Host` must be a loopback name or one of `trusted_hosts`. Otherwise the response is 400
   `untrusted_host` (DNS-rebinding defence; mutant M30);
3. **request size**: bodies above `max_request_body_bytes` (64 KiB) are refused with 413, including chunked
   bodies, which are counted while they stream;
4. **security headers**: `nosniff`, `no-referrer`, `DENY` framing, `default-src 'none'` CSP, `no-store`,
   same-origin resource policy, and no `Server` header;
5. **CORS** only for exact configured origins (none by default);
6. **access log**: method, route template, status and duration. A request that matches no route is logged as
   `(unmatched)`, because a raw path is client-controlled and may carry identifiers (this was changed during this
   work; mutant M35). Bodies, query strings and headers are never logged.

The OpenAPI UI and schema routes are off (`expose_api_docs=false`). The published contracts live in files
(`software/backend/contracts/`), not behind an endpoint.

## 3. Lifecycle

- **Start-up:** settings are validated before the app is built, and an invalid configuration exits with code 2
  and names the fields. The registry records every component. Implemented ones become `ready`; each planned
  component is registered as `not_implemented` with its milestone and is never reported ready. `/health/ready`
  returns 200 only when every *required* component is ready.
- **Background tasks** are started only through `TaskSupervisor` (at most 32, named). A failure is logged and
  recorded and never stops the process.
- **Shutdown:** `app.stopping`. Then every task is cancelled and awaited within `shutdown_timeout_s` (10 s); tasks
  that do not finish are reported in `app.stopped` (`unfinished_tasks`). Uvicorn gets the same graceful timeout.
  The live smoke test recorded `app.stopping` → `app.stopped` → `app.exit` with no unfinished tasks
  ([test record](test-evidence/backend-foundation-test-record.md)).
- **Stop signals and exit status.** `serve` installs its own handlers for SIGINT, SIGTERM and (Windows) SIGBREAK,
  which ask Uvicorn to shut down gracefully. Uvicorn re-raises the stop signal after shutting down; under the
  default handlers a re-raised SIGBREAK ended the process through the C runtime's default action, `_exit(3)`, which
  is also Uvicorn's start-up failure status, so a clean stop could not be told from a failed start. The exit
  status now comes from what happened, logged as `app.exit` (`status`, `outcome`, `listened`):

  | status | outcome | meaning |
  |---|---|---|
  | 0 | `stopped_cleanly` | the server listened, and shutdown completed with no unfinished task |
  | 1 | `shutdown_incomplete` | the server listened, but shutdown did not complete or tasks were left unfinished |
  | 2 | `invalid_configuration` | refused before anything started (also a non-loopback bind) |
  | 3 | `startup_failure` | the server never listened (for example the address is in use) |

  A stop requested before the server listens is reported as 3, not 0. `tests/test_serve_process.py` runs the real
  process for the clean stop, the address in use and invalid configuration (mutant M40).

## 4. Configuration

All settings come from the environment (`AURALIS_BACKEND_<NAME>`). A variable with that prefix that names no setting is refused at start-up and reported by name only (a misspelling would otherwise be ignored silently; this check was added during this work, mutant M36).

| setting | default | rule |
|---|---|---|
| `environment` | `development` | `development` or `test`; no production profile exists for P4 |
| `bind_host`, `port` | `127.0.0.1`, `8765` | a loopback IP literal only (`127.0.0.1`, other `127.x`, `::1`); every other address and every host name is refused, and `serve` checks again before it builds the server (ADR-B05, mutants M29, M39). Port 1024-65535 |
| `tls_certfile`, `tls_keyfile` | none | both or neither; files must exist. They do not permit a non-loopback bind |
| `trusted_hosts` | `[]` | exact host names accepted besides loopback names |
| `cors_allowed_origins` | `[]` | exact `scheme://host[:port]`; no wildcard |
| `expose_api_docs` | `false` | serves `/docs` and `/openapi.json`; keep off outside development |
| `log_level`, `log_format` | `INFO`, `json` | `text` for local reading |
| `max_request_body_bytes` | 65536 | 1 KiB - 1 MiB |
| `shutdown_timeout_s` | 10 | greater than 0, at most 60 |
| `ble_minor_version_policy`, `ble_require_build_identity`, `ble_allow_synthetic_device_data` | `known_only`, `false`, `false` | [ble-session-compatibility.md](ble-session-compatibility.md) section 4.4 |

No secret exists in this release, so `check-config` prints the whole configuration. The former
`AURALIS_BACKEND_ALLOW_NETWORK_EXPOSURE` switch no longer exists and is refused as an unknown variable. When
secrets are added (ADR-B11), they will be `SecretStr`, never printed, and loaded from user-only storage, not an
environment value.

## 5. Observability

### 5.1 Logs (implemented)

- **Format:** one JSON object per line: `ts` (UTC), `level`, `logger`, `event` (a stable `OperationalEvent`
  name), `correlation_id`, `fields`. The `text` format carries the same content.
- **Redaction:** field names that match credentials or personal identifiers (`authorization`, `token`, `cookie`,
  `password`, `api_key`, `email`, `phone`, `person`, `address`, ...) are replaced with `[redacted]`. Field names that
  carry **physiological values or model outputs** (`logit`, `threshold`, `score`, `hr`, EDA and PPG features,
  `decision`, `window_alert`, `body`, `payload`, ...) are also replaced. The redaction recurses into nested mappings,
  lists and tuples. Operational logs therefore cannot become a second, unprotected physiological database (mutant
  M27).
- **Exceptions:** only the exception type and up to 20 frames as `file.py:line function`. No message, no source
  line, no directory. This prevents leaking values from the message or the user's home path; a defect of this kind
  was found and fixed during this work (mutant M28).
- **Levels:** `INFO` lifecycle and requests; `WARNING` rejected requests and (planned) compatibility rejections,
  faults and gaps; `ERROR` unhandled exceptions and task failures. `DEBUG` adds nothing sensitive.
- **Retention and rotation:** the backend writes to standard error and does not manage files. When a file sink is
  added, it will rotate at 10 MiB × 5 files and keep at most 14 days (provisional). Logs are covered by the
  deletion request (section 6.8) only through that retention window. Recorded as a limitation.

Events defined in `OperationalEvent`. The *planned* rows are names reserved for the next milestone: the gate is
pure and returns `GateResult`, and the ingestion service will log from it.

| event | emitted now | event | emitted now |
|---|---|---|---|
| `app.starting`, `app.started`, `app.stopping`, `app.stopped`, `app.exit` | yes | `ble.device_discovered`, `ble.connection_attempt` | planned |
| `http.request`, `http.rejected` | yes | `ble.compatibility_assessed`, `ble.compatibility_rejected` | planned |
| `app.unhandled_exception` | yes | `ble.session_streaming`, `ble.session_faulted`, `ble.disconnected`, `ble.reconnect_scheduled` | planned |
| `task.failed`, `task.cancelled_at_shutdown` | yes | `ble.protocol_error`, `ble.record_rejected`, `ble.sequence_gap`, `ble.pre_admission_overflow` | planned |

Further planned event names (added to the enumeration when implemented): `ingest.duplicate`, `ingest.failed`,
`persist.failed`, `queue.saturated`, `auth.denied`, `sync.failed`, `ws.slow_consumer`, `sim.run_started`,
`sim.run_stopped`.

### 5.2 Metrics (planned)

In-process counters and gauges, exposed only to an authenticated `admin` scope as JSON (no Prometheus server; no
heavyweight monitoring infrastructure is justified for one local user):

| metric | type | labels (never device or user identifiers) |
|---|---|---|
| `devices_connected`, `ble_sessions_active` | gauge | - |
| `compatibility_assessments_total` | counter | `outcome`, `finding` |
| `reconnect_attempts_total` | counter | `outcome` |
| `records_admitted_total`, `records_rejected_total` | counter | `record_type`, `reason` |
| `records_duplicate_total`, `gaps_total` | counter | `record_type` / `kind` |
| `ingest_queue_depth` | gauge | - |
| `ingest_latency_ms`, `api_latency_ms`, `ws_delivery_latency_ms` | histogram (fixed buckets) | route template / message type |
| `ws_subscriptions_active` | gauge | - |
| `persistence_failures_total` | counter | `operation` |
| `process_rss_bytes`, `event_loop_lag_ms` | gauge | - |

## 6. Persistence design (planned; not implemented)

**SQLite 3 in WAL mode**, accessed through **SQLAlchemy 2** (synchronous engine on a dedicated worker thread),
with schema changes only through **Alembic**. Justification and alternatives are in ADR-B07. WAL does **not**
encrypt anything. Encryption at rest is a mandatory requirement whose mechanism is decided in the security
milestone ([threat model](backend-security-threat-model.md) section 3.1: database, WAL and temporary files,
backups, exports, keys, recovery, deletion limits, platforms). No such capability exists yet; development uses
synthetic data only, and `PrivacySummary.encryption_at_rest` reports only the protection actually in place.

### 6.1 Entities and relationships

```mermaid
erDiagram
    DEVICE ||--o{ BOOT : "has"
    BOOT ||--o{ CONNECTION : "has"
    CONNECTION ||--o{ BLE_SESSION : "has"
    BOOT ||--|| RECORDING_SESSION : "is grouped as"
    RECORDING_SESSION ||--o{ INFERENCE_WINDOW : contains
    RECORDING_SESSION ||--o{ DEVICE_STATUS : contains
    RECORDING_SESSION ||--o{ DEVICE_EVENT : contains
    RECORDING_SESSION ||--o{ DATA_GAP : contains
    RECORDING_SESSION ||--o{ USER_ANNOTATION : contains
    CONNECTION ||--o{ COMPATIBILITY_REPORT : "assessed by"
    CHANGE_LOG }o--|| RECORDING_SESSION : "orders changes of"
    CONSENT_RECORD }o--|| LOCAL_IDENTITY : "given by"
    EXPORT_JOB }o--|| LOCAL_IDENTITY : "requested by"
    DELETION_REQUEST }o--|| LOCAL_IDENTITY : "requested by"
```

A **recording session** is one device boot (`boot_id` and `boot_generation`; a later boot that drew the same
random `boot_id` is a new generation). That is the only span over which device time and device sequence numbers
are continuous. Connections and BLE sessions within a boot are kept as provenance.

### 6.2 Record identity, uniqueness and idempotency

The rules, the evidence for each key and what each cannot tell apart are in
[backend-data-contracts.md](backend-data-contracts.md) section 4.1; `{boot}` is the boot reference (`boot_id`, or
`boot_id.{generation}`).

| table | key, scoped by `device_id` | `record_key` |
|---|---|---|
| inference window | (`boot_id`, `boot_generation`, `device_seq`) | `inf:{boot}:{seq}` |
| device event | (`boot_id`, `boot_generation`, `event_seq`) | `evt:{boot}:{seq}` |
| session start | (`boot_id`, `boot_generation`, `session_id`, `connection_id`) | `ses:{boot}:{session_id}:{connection}` |
| device status | (`boot_id`, `boot_generation`, `device_built_ms`, body digest) | `sts:{boot}:{t}:{digest}` |
| link diagnostics | (`boot_id`, `boot_generation`, `device_built_ms`, body digest) | `cdg:{boot}:{t}:{digest}` |
| command response | (`connection_id`, `ble_session_id`, `request_id`) | `rsp:{connection}:{session}:{request}` |
| data gap | (`recording_session_id`, `kind`, `start`, `end`) | gateway-generated |
| annotation, export, deletion, consent change | client `Idempotency-Key` (24 h window), stored with a request digest | - |

The key is **not** a unique constraint on its own. A record whose key exists with identical canonical content is a
re-delivery: nothing is inserted and `records_duplicate_total` is incremented. A record whose key exists with
**different content** is inserted as well, marked as a conflict and surfaced as an integrity incident; nothing is
overwritten or dropped. The boot history the gate uses to detect a reused `boot_id` is stored per device and
restored at start-up.

### 6.3 Indexed query patterns

`(recording_session_id, device_seq)` for history pages; `(device_id, started_at)` for session lists;
`(change_seq)` for the sync feed; `(origin, started_at)` so that simulated and synthetic data are never scanned
with live data; `(recording_session_id, kind)` for gaps. Pagination is by keyset, never by offset.

### 6.4 Transactions, concurrency, crash recovery

- **One writer**: a single ingestion task owns the write connection and commits in batches of at most 64 records
  or 250 ms, whichever comes first. Readers use separate connections, which WAL permits concurrently.
- **Each batch is one transaction**: records, gaps and `change_log` rows commit together, so the sync feed never
  names a record that is not durable.
- `PRAGMA journal_mode=WAL`, `synchronous=FULL` (durability over throughput at about 0.2 records/s),
  `foreign_keys=ON`, `busy_timeout=5000`.
- **Crash recovery** is SQLite's WAL replay. On start-up the service runs `PRAGMA quick_check`; a failure puts
  `persistence` into `not_ready` and the API into read-only refusal (`service_unavailable`), and the file is never
  repaired automatically.
- Records lost between receipt and commit during a crash are not recoverable from the device (it does not buffer).
  They appear as a `disconnected_interval` gap on the next connection.

### 6.5 Migrations

Alembic, with one linear history and no automatic downgrade on user data. Each migration is tested
forward-only on a copy of a fixture database. Before migrating, the service writes a backup (section 6.9).
`schema_version` is checked at start-up, and an unknown newer version refuses to start.

### 6.6 Growth and retention

Measured record sizes are not yet available. The estimate is one inference window every 5 s, roughly 0.5 KB with
indexes, so about 8.6 MB per 24 h of wear (17 280 windows), plus about 1 status record per minute. Retention
defaults to keeping everything until the user sets a limit (`RetentionSettings`). Enforcement deletes whole
recording sessions older than the limit, in a background task at most once per hour. The estimate must be replaced
by the measurement in the verification matrix.

### 6.7 Integrity and export consistency

Every row stores `origin`. Queries and exports filter by origin explicitly, and an export never mixes `simulated`
or `device_synthetic` with `device_live` unless the request names each origin. An export reads from one SQLite read
transaction (a consistent snapshot) and writes a manifest with counts, gaps, origin, model identity and a SHA-256
of each file.

### 6.8 Deletion semantics

A deletion request removes the named sessions, or all of them, with their records, gaps, annotations and exports in
one transaction, then runs `VACUUM` so freed pages do not keep the data. A deletion audit row keeps only the request
id, the scope, counts and time. Backups made before the deletion still contain the data until they expire, and the
user is told so. Operational logs contain no physiological values (section 5.1).

### 6.9 Backup and restore

The SQLite online backup API writes a copy to the user's data folder before each migration and on request, keeping
the 3 most recent. Restore is an offline operation (stop the service, replace the file, start). It is checked with
`quick_check` and the schema version.

### 6.10 Access isolation and separation of origins

P4 has **one local identity** (the person whose computer runs the gateway). Scopes (`read`, `write`, `export`,
`admin`) separate what a token may do, not whose data it sees. Multi-user isolation (per-user row ownership) is a
product evolution item (section 9) and would come with the server database change below. Simulated data lives in
the same file but under a separate `origin` that every query names. The simulator profile can also use a separate
database file (`auralis-sim.db`).

### 6.11 SQLite limits and migration path

SQLite has a single writer, a file-level lock and no network access. That fits one gateway and a few local readers,
and does not fit several gateways writing to one store, multi-user hosting or remote access. The migration path is
PostgreSQL through the same SQLAlchemy models and Alembic history (SQLite-specific `ON CONFLICT` and `PRAGMA` code
kept in one dialect module), with a one-time export/import using the export format. This is not needed for P4 and
not planned.

## 7. Resource limits and failure containment

The values are **provisional** where marked. "Validation workload" is how the next milestones will establish them.

| resource | limit | where | validation workload |
|---|---|---|---|
| concurrent device links | 1 bonded wearable per gateway (P4); design limit 4 | planned transport | 4 simulated devices at 1 window/5 s for 1 h |
| pending connection attempts | 1 per device, 4 total | planned transport | connect storm with the simulator |
| BLE reassembly | 1 buffer per link, 320 B, 20 fragments, 2 s timeout | reference client (protocol limits) | golden vectors (done) |
| pre-admission buffer | 16 records per connection, drop oldest (counted) | `GateLimits` (implemented) | tests (done) |
| DEVICE_INFO / SESSION_START deadlines | 10 s each | `GateLimits` (implemented) | physical connect timing (pending) |
| protocol-error / rejected-record budget | 32 each per connection, then fault | `GateLimits` (implemented) | fuzzed stream (done, host) |
| largest accepted record | 320 B wire message; JSON forms bounded by schema | protocol + contracts | - |
| ingestion queue | 1024 records, then backpressure on the link reader; never unbounded | planned | simulator at 10× rate |
| write batch | 64 records / 250 ms | planned | SQLite on the target laptop |
| HTTP request body | 64 KiB (setting) | middleware (implemented) | tests (done) |
| WebSocket | 4 connections per identity, 8 devices per subscription, 256-message queue, 4 KiB client messages, heartbeat 15 s, idle timeout 60 s | contract (implemented constants) | slow-consumer test (planned) |
| history page | `limit` 1-500 (default 50 for devices and sessions, 200 for records) | contract | 24 h session query |
| trend buckets | at most 366 per request, `hour` or `day` | contract | 1-year daily trend |
| exports | 1 running per identity, ≤ 366 days per job, result kept 24 h | planned (not in the contract yet) | 30-day export |
| background tasks | 32 | `TaskSupervisor` (implemented) | tests (done) |
| reconnect | 8 attempts, 1-60 s exponential, ±10 % jitter; never for an incompatible device | `ReconnectPolicy` (implemented) | physical reconnect benchmark (pending) |
| shutdown | 10 s (setting) | lifecycle + Uvicorn (implemented) | smoke test (done) |

**Containment boundaries.** Each boundary turns a failure into a value that the next stage understands, so no
single device, client or write can take the process down:

| boundary | a failure here becomes |
|---|---|
| BLE transport | `disconnected` + bounded reconnect; other links unaffected |
| compatibility assessment | `incompatible` with findings; nothing admitted |
| record decoding | a counted protocol error; budget, then `faulted` |
| domain validation | a rejected record (`contract_violation`); budget, then `faulted` |
| ingestion | backpressure on that link only; `queue.saturated` event |
| persistence | batch retried with back-off 3 times, then `persistence` not ready, ingestion paused, data loss recorded as a gap |
| application services | error envelope with a stable code; never a partial write |
| API delivery | per-request; no shared mutable state across requests |
| real-time subscriptions | per-connection queue; slow consumer closed with 4008, never blocks ingestion |
| simulator | separate tasks under the supervisor, origin `simulated`; stopping a run cancels only its tasks |

## 8. Deployment profiles

| profile | binds | data | intended use |
|---|---|---|---|
| local (default) | 127.0.0.1 | user data folder | the companion app on the same computer |
| simulator | 127.0.0.1 | separate simulator database | frontend development without hardware |
| home network | **not available**: refused in code | - | a later release may add it only after ADR-B11 is implemented and adversarially verified, with TLS |

## 9. Product evolution boundaries (not P4 capabilities)

None of these exists or is promised for P4. Each lists what has to be true first.

| capability | extension point | prerequisites |
|---|---|---|
| secure device provisioning | `POST /devices` registration flow; bonded identity → `device_id` | authenticated pairing (numeric comparison or OOB) on hardware with a display/input, or an out-of-band secret printed on the device; physical verification |
| registration and revocation | `revoke_device` (planned API) | bond removal on both sides; revocation list checked by the gateway |
| signed firmware updates, OTA verification, staged rollout, rollback protection | separate update service; never through the telemetry link | firmware signing key custody, ESP32-C3 secure boot and flash encryption evaluation, anti-rollback eFuse policy, recovery partition, physical tests; **explicit approval** (firmware deployment) |
| device-side offline storage | a new protocol minor with a history transfer type and acknowledgements | the assessment in [offline-synchronization-architecture.md](offline-synchronization-architecture.md) section 7 (flash endurance, storage, battery, security, recovery, acquisition impact, verification), protocol change approval; until then the sync contract keeps `device_history_recoverable: false` and no lossless synchronisation is claimed |
| secure remote configuration | read-only `cmd_query` today; any state change needs authenticated pairing | authenticated link (not Just Works), approval for new commands, no actuator or acquisition control remotely |
| feature flags | `GET /features` (planned) reports availability by implementation state | flags never enable unverified physiological features |
| multi-device management | `device_id` everywhere; limits in section 7 | per-device sessions already designed; UI work |
| partner APIs and webhooks | none in P4 | consent purpose per recipient, export pipeline, a server deployment, a DPIA |
| battery and power optimisation | `DeviceHealth.battery_mv_uncalibrated` only | calibrated battery measurement on hardware; connection-interval benchmark |
| custom PCB "Rev C" (from January 2027) | a new identity code in a new protocol minor ([ble-session-compatibility.md](ble-session-compatibility.md) section 9) | MAX30102 driver, revised motion sensing, renewed physical and numerical validation; code 2 is never reused |

No remote firmware control or hardware control was introduced in this milestone. The planned API contains no
operation that starts acquisition, drives the actuator, changes thresholds or calibrates the device
(`tests/test_contracts.py` enforces this).

## 10. Implementation sequence (subsequent milestones)

| milestone | delivers | entry condition |
|---|---|---|
| gateway, ingestion and persistence | bleak adapter, ingestion service, SQLite schema and migrations (record identity rules of backend-data-contracts.md section 4.1, persisted boot history), sync feed, device registration; synthetic and simulated data only until encryption at rest exists | this foundation approved and merged |
| application API and analytics | REST v1 and WebSocket served from the published contracts, **with ADR-B11 authentication and authorisation (conditions 1-20) in the same milestone, before any operation is served**; session analytics; preferences; notifications | persistence merged |
| security and adversarial verification | adversarial testing of authentication and authorisation, consent enforcement, export and deletion, encryption at rest (threat model section 3.1), fuzzing of every endpoint, threat-model tests; only then may network exposure be reconsidered | API merged |
| simulator and frontend handoff | deterministic simulator with the 20 scenarios, simulator profile, generated client types, handoff to the frontend | API contract stable |
| physical verification (separate approval) | bench connection, compatibility and reconnection on the P4 device, latency and power measurements | hardware safety blockers resolved; explicit approval |

## 11. Limitations of this foundation

- Nothing has run against a BLE radio or a device. The gate is host-verified with golden vectors only.
- No persistence, authentication, application endpoint or WebSocket is served. `/health/ready` reports them as
  `not_implemented`.
- Resource limits marked provisional have not been measured.
- The device does not buffer while disconnected, so any data loss during a disconnection is permanent. The
  backend can only record it.
