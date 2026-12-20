# Application API contract (REST, version 1)

| item | value |
|---|---|
| served now | `GET /health/live`, `GET /health/ready` and, since 20 Dec 2026, the eight authentication operations of section 1.1: `software/backend/contracts/openapi/implemented-v1.json` (10 paths) |
| planned | 42 operations on 37 paths (44 on 39 before `get_local_identity` and `create_realtime_ticket` were served): `software/backend/contracts/openapi/planned-v1.json` (every operation has `x-implementation-status: planned`, `x-milestone`, `x-required-scope`, `x-idempotent`) |
| source of truth | the Pydantic models (`auralis_backend.domain`, `contracts/planned_api.py`); files regenerated with `python -m auralis_backend export-contracts` and checked with `--check` |
| errors | `contracts/catalogue/error-codes.json` (code, HTTP status, retryable, whether this release emits it) |
| examples | `contracts/examples/rest/` (synthetic; each validates against its schema in `tests/test_contracts.py`) |

**No planned operation is served.** The served application exposes the two health paths and the authentication
operations of section 1.1. Every other `/api/v1/...` path needs a bearer access credential before anything else:
without one it answers 401 `unauthenticated` (also for planned and unknown paths, so an anonymous caller learns
nothing about which paths exist); with a valid one, a planned or unknown path answers 404 `not_found`. The tests check
both. Planned operations may change until they are first implemented. The frontend may generate types from the planned document but must treat
every planned operation as unavailable until `GET /api/v1/features` (itself planned) reports it.

## 1. Implemented endpoints

| method | path | success | body | notes |
|---|---|---|---|---|
| GET | `/health/live` | 200 | `LivenessResponse`: `status = alive`, service, version, uptime | process is running; no dependency checks |
| GET | `/health/ready` | 200 / 503 | `ReadinessResponse`: overall status, one entry per component (`ready`, `not_ready`, `not_implemented`, `disabled`) with an optional machine-readable `state` (added 18 Dec 2026, e.g. `recovery_required` for the store, `physical_collection_not_authorised` for the BLE transport), `application_api = not_available`. A disconnected or incompatible wearable never makes the backend not ready | 503 `not_ready` when a required component is not ready |

Both are unauthenticated, loopback-only by default, and return no physiological or personal data. Since 20 Dec 2026
readiness has a required `authentication` component; it never reports a credential or a client. Its `state`:
`volatile` and `persistent` (ready), `anchor_stale` (ready: the rollback anchor could not be written and is retried
with every credential transaction), `revocation_pending` (not ready: an administrative revocation is in force in
memory but the store has not recorded it yet; the detail gives the number and whether a restart would keep it),
`persistence_failed`, `storage_unavailable`, `credential_state_invalid`, `initializing`, `stopping` and `stopped`
(not ready).

### 1.1 Authentication operations (served since 20 Dec 2026; ADR-B11)

| method | path (under `/api/v1`) | operationId | authentication | request | success | refusals |
|---|---|---|---|---|---|---|
| POST | /auth/enrolment-codes | request_enrolment_code | browser bootstrap | `EnrolmentCodeRequest` (label, optional scopes) | 202 `EnrolmentCodeReceipt` (code reference, expiry, `delivery = gateway_console`) | 403, 415, 422, 429, 503 |
| POST | /auth/enrolment | enrol_client | browser bootstrap | `EnrolmentRequest` (the code) | 201 `AuthSession` and the refresh cookie | 401 (unknown, used, expired or foreign-origin code), 403, 409 (client limit), 415, 422, 429, 503 |
| POST | /auth/session/refresh | refresh_session | refresh cookie + browser checks | - | 200 `AuthSession` and a rotated cookie | 401 (session ended: unknown, rotated-out (the family is revoked), expired, revoked, or 8 192 generations reached; the cookie is cleared), 403 (origin not allowed, or not the one the client enrolled from; the cookie is kept), 429, 503 (the cookie is kept) |
| POST | /auth/session/logout | end_session | refresh cookie + browser checks | - | 204 (also without a session or with an already ended one); the cookie is cleared | 403 (origin not allowed, or not the one the client enrolled from: nothing changes and the cookie is kept), 429, 503 (nothing changes; the cookie is kept) |
| GET | /auth/clients | list_auth_clients | bearer, `admin` | - | 200 list[`AuthClient`] | 401, 403, 429, 503 |
| POST | /auth/clients/{client_id}/revocation | revoke_auth_client | bearer, `admin` | - | 200 `AuthClient` | 401, 403, 404, 422, 429, 503 |
| GET | /identity | get_local_identity | bearer, `read` | - | 200 `LocalIdentity` (mode, scopes, credential expiry) | 401, 403, 429, 503 |
| POST | /realtime/tickets | create_realtime_ticket | bearer, `read` | - | 201 `RealtimeTicket` (single use, 30 s) | 401, 403, 429 (also at 64 outstanding tickets), 503 |

**Non-bearer operations** (the first four): two public bootstrap operations (`request_enrolment_code`,
`enrol_client`) and two refresh-cookie operations (`refresh_session`, `end_session`). Each request must carry an exact
allowed `Origin`
(`cors_allowed_origins`), `X-Auralis-Request: 1`, and, with a body, `Content-Type: application/json`; a request with
`Sec-Fetch-Site: cross-site` is refused. These checks run before the body is read (403 `forbidden`, 415
`unsupported_media_type`). The two cookie operations also require the origin the client enrolled from: from
another allowed origin they answer 403 and change nothing (a logout does not clear the cookie, which two frontends on
one host name share); a rotated-out refresh credential is treated as reuse whatever the origin. These operations share
rate limits across all callers. **Refresh cookie**:
`auralis_refresh`, HttpOnly, `SameSite=Strict`, `Path=/api/v1/auth/session`, `Secure` when TLS is configured,
`Max-Age` = the remaining absolute lifetime. **Credentials**: access `aur_at_…` (15 min), refresh `aur_rt_…` (7 d
idle, 30 d absolute, rotated on every use, at most 8 192 generations per enrolment; a rotated-out one presented
again ends the session), ticket `aur_wt_…` (30 s, single attempt: an upgrade refused for its origin spends it),
enrolment code `aur_ec_…` (5 min, shown only on the gateway console). Every credential is opaque: clients
must not parse it. **Unavailable**: when the credential store cannot be used, every authenticated operation answers
503 `service_unavailable` with `Retry-After: 5`; nothing is accepted from a fallback. The frontend procedure is in
[frontend-authentication-integration.md](frontend-authentication-integration.md).

## 2. Conventions (planned operations)

| topic | rule |
|---|---|
| versioning | path prefix `/api/v1`. Additive changes (new optional fields, new operations, new enum values in fields documented as open) keep v1. Removing or renaming a field, changing a type or tightening validation needs `/api/v2`, served in parallel for at least one minor release, with `Deprecation` and `Sunset` response headers on v1 |
| identifiers | opaque, prefixed, lower-case: `dev_`, `ses_`, `exp_`, `del_`, `ntf_`, `ann_`, `run_`, `con_`. Never derived from BLE addresses or personal data; stable for the life of the resource |
| media type | `application/json; charset=utf-8`; export content `application/x-ndjson` or `text/csv` |
| time | RFC 3339 UTC with `Z` (pattern published in every schema). Device times are device-monotonic milliseconds, and device event times are `TimeEstimate` intervals ([backend-data-contracts.md](backend-data-contracts.md) section 5) |
| pagination | cursor-based: `cursor` (opaque, 16-128 chars), `limit` 1-500 (default 50 for devices and sessions, 200 for records); response `Page[T]` with `items`, `next_cursor` (null at the end). Order is fixed per collection (records by device sequence, sessions by start, newest first) |
| filtering | only the listed query parameters (`device_id`, `origin`, `state`, `started_after`, `started_before`, `from`, `to`, `kind`, `unacknowledged`, `bucket`); unknown parameters are refused |
| origin | `origin` omitted means `device_live` only (stated in the parameter description); simulated and synthetic data appear only when requested by name |
| request size | 64 KiB per body (setting `max_request_body_bytes`), 413 `payload_too_large` |
| idempotency | `GET`, `PUT` and `DELETE` are idempotent by method. A state-changing `POST` accepts `Idempotency-Key` (16-64 chars): a replay within 24 h returns the first result; the same key with a different body is 422 `idempotency_key_reused`. `request_connection`, `create_realtime_ticket` and `start_simulator_run` are not idempotent by design (`x-idempotent: false`) |
| concurrency | `PUT /preferences` requires `If-Match` with the current `revision`; a missing header is 422 `request_validation_failed`, a stale revision 412 `precondition_failed` |
| rate limits | per client, token bucket: 20 req/s burst 40 for reads; 2 req/s burst 4 for writes; 1 running export; 10 tickets/min (burst 10). Bootstrap, shared by all callers: 3 enrolment codes/min, 10 enrolments/min (burst 5), 30 refreshes/min (burst 10). Failed authentications with a presented credential: 1/s, burst 30. Exceeding a limit returns 429 `rate_limited` with `Retry-After` (provisional values; implemented 20 Dec 2026). Buckets refill: there is no lockout |
| authentication | `Authorization: Bearer <token>` (`localBearer` scheme, ADR-B11), scopes `read`, `write`, `export`, `admin` per operation (`x-required-scope`); 401 `unauthenticated` with `WWW-Authenticate: Bearer realm="auralis"`, 403 `forbidden`; 503 `service_unavailable` with `Retry-After` while authentication is unavailable (implemented 20 Dec 2026, section 1.1) |
| consent | operations that need a consent purpose (analytics, export) return 403 `consent_required` while it is withdrawn |
| correlation | every response carries `X-Request-ID`. A harmless client value is reused; otherwise one is generated. Error bodies repeat it as `correlation_id` |
| caching | `Cache-Control: no-store` on every response |
| sensitive data | no physiological value in URLs or query strings; responses never echo request bodies in errors; logs contain route templates only |

### 2.1 Error envelope

Every non-2xx response, including errors raised before routing, has this body:

```json
{"error": {"code": "not_found", "message": "No such resource.", "correlation_id": "4f2c...", "retryable": false}}
```

`code` is from a closed enumeration (`ErrorCode`). `message` is for people and must not be parsed. `retryable`
tells the client whether retrying the same request can succeed.

| code | HTTP | retryable | emitted now |
|---|---|---|---|
| `request_validation_failed` | 422 | no | yes |
| `malformed_request` | 400 | no | yes |
| `untrusted_host` | 400 | no | yes |
| `not_found` | 404 | no | yes |
| `method_not_allowed` | 405 | no | yes |
| `payload_too_large` | 413 | no | yes |
| `not_ready` | 503 | yes | yes |
| `internal_error` | 500 | no | yes |
| `unauthenticated` | 401 | no | yes |
| `forbidden` | 403 | no | yes |
| `unsupported_media_type` | 415 | no | yes |
| `rate_limited` | 429 | yes | yes |
| `conflict` | 409 | no | yes |
| `precondition_failed` | 412 | no | planned |
| `idempotency_key_reused` | 422 | no | planned |
| `cursor_invalid` | 400 | no | planned |
| `cursor_expired` | 410 | no | planned |
| `device_not_found` | 404 | no | planned |
| `device_incompatible` | 409 | no | planned |
| `device_revoked` | 409 | no | planned |
| `session_not_found` | 404 | no | planned |
| `consent_required` | 403 | no | planned |
| `export_not_ready` | 409 | yes | planned |
| `export_expired` | 410 | no | planned |
| `deletion_in_progress` | 409 | no | planned |
| `subscription_limit_reached` | 429 | no | planned |
| `service_unavailable` | 503 | yes | yes |

## 3. Resource design (refined from the preliminary list)

| preliminary candidate | decision |
|---|---|
| `/api/v1/devices`, `/{device_id}` | kept; `POST /devices` registers a discovered candidate; `PATCH` changes only the display name |
| `/devices/{id}/status` | kept as `get_device_health`: connection, freshness, latest status, battery (uncalibrated), compatibility |
| `/devices/{id}/capabilities` | kept; reports the gateway's classification, `negotiated: false` |
| (new) `/devices/{id}/compatibility`, `/connection-attempts`, `/revocation`, `/live` | needed by onboarding, recovery and the live screen |
| (new) `/discovery`, `/discovery/scans` | onboarding needs scanning and candidate identification before registration |
| `/sessions`, `/{session_id}` | kept; a session is one device boot |
| `/sessions/{id}/telemetry` | **split**: there is no separate raw-telemetry stream in P4. Telemetry is the inference window (`/inferences`) plus device status (`/device-status`); raw signals are not transmitted |
| `/sessions/{id}/inferences`, `/events`, `/analytics` | kept; plus `/gaps` and `/annotations` |
| `/api/v1/sync` | refined into `/sync/changes` (cursor feed) and `/sync/status` |
| `/preferences`, `/notifications` | kept; notification acknowledgement as a sub-resource |
| `/privacy`, `/consents`, `/exports` | kept; plus `/privacy/retention`, `/consents/{purpose}/withdrawal`, `/exports/{id}/content`, `/deletion-requests` |
| `/api/v1/ws` | kept, opened with a ticket from `POST /realtime/tickets` ([realtime-event-contract.md](realtime-event-contract.md)) |
| (new) `/identity`, `/features` | local identity and supported-feature matrix for the frontend |
| (new) `/simulator/*` | only in the simulator profile (`x-profile: simulator`); absent otherwise |

**Deliberately absent:** any operation that recalibrates, dismisses or triggers an alert, drives the actuator,
starts or stops acquisition, changes thresholds or model parameters, or updates firmware. `tests/test_contracts.py`
refuses such paths and operation ids. The device's own `cmd_recalibrate` and `cmd_dismiss_alert` capabilities are
classified as state commands that the gateway never uses.

## 4. Operations

The planned operations follow. `get_local_identity` and `create_realtime_ticket` were in this table until they were
served; they are in section 1.1 now. Every operation also declares the common errors 400, 401, 403, 413, 422, 429, 500 and 503. *Specific errors* lists the
additional ones.

| tag | method | path (under `/api/v1`) | operationId | request | query / headers | success | specific errors | scope | milestone | idempotent |
|---|---|---|---|---|---|---|---|---|---|---|
| analytics | GET | /analytics/trends | get_trends | - | device_id, from, to, bucket | 200 list[TrendBucket] | - | read | application | yes |
| analytics | GET | /sessions/{session_id}/analytics | get_session_analytics | - | - | 200 SessionAnalytics | 404 | read | application | yes |
| devices | GET | /devices | list_devices | - | cursor, limit | 200 Page_RegisteredDevice_ | - | read | gateway | yes |
| devices | GET | /devices/{device_id} | get_device | - | - | 200 RegisteredDevice | 404 | read | gateway | yes |
| devices | PATCH | /devices/{device_id} | update_device | DeviceUpdate | - | 200 RegisteredDevice | 404 | write | gateway | yes |
| devices | GET | /devices/{device_id}/capabilities | get_device_capabilities | - | - | 200 CapabilityView | 404 | read | gateway | yes |
| devices | GET | /devices/{device_id}/compatibility | get_device_compatibility | - | - | 200 CompatibilityReport | 404 | read | gateway | yes |
| devices | POST | /devices/{device_id}/connection-attempts | request_connection | - | - | 202 ConnectionAttempt | 404,409 | write | gateway | no |
| devices | POST | /devices/{device_id}/revocation | revoke_device | - | Idempotency-Key | 200 RegisteredDevice | 404 | admin | security | yes |
| devices | GET | /devices/{device_id}/status | get_device_health | - | - | 200 DeviceHealth | 404 | read | gateway | yes |
| identity | GET | /features | list_feature_availability | - | - | 200 list[FeatureAvailability] | - | read | application | yes |
| live | GET | /devices/{device_id}/live | get_live_snapshot | - | - | 200 LiveSnapshot | 404 | read | application | yes |
| notifications | GET | /notifications | list_notifications | - | unacknowledged, cursor, limit | 200 Page_AppNotification_ | - | read | application | yes |
| notifications | POST | /notifications/{notification_id}/acknowledgement | acknowledge_notification | - | - | 200 AppNotification | 404 | write | application | yes |
| onboarding | POST | /devices | register_device | DeviceRegistration | Idempotency-Key | 201 RegisteredDevice | 409 | write | gateway | yes |
| onboarding | GET | /discovery | get_discovery | - | - | 200 DiscoveryState | - | read | gateway | yes |
| onboarding | POST | /discovery/scans | start_scan | ScanRequest | - | 202 DiscoveryState | 409 | write | gateway | yes |
| preferences | GET | /preferences | get_preferences | - | - | 200 Preferences | - | read | application | yes |
| preferences | PUT | /preferences | replace_preferences | Preferences | If-Match | 200 Preferences | 412 | write | application | yes |
| privacy | GET | /consents | list_consents | - | - | 200 list[ConsentRecord] | - | read | security | yes |
| privacy | POST | /consents | grant_consent | ConsentChange | - | 201 ConsentRecord | - | write | security | yes |
| privacy | POST | /consents/{purpose}/withdrawal | withdraw_consent | - | - | 200 ConsentRecord | - | write | security | yes |
| privacy | POST | /deletion-requests | create_deletion_request | DeletionCreate | Idempotency-Key | 202 DeletionRequest | 409 | admin | security | yes |
| privacy | GET | /deletion-requests/{deletion_id} | get_deletion_request | - | - | 200 DeletionRequest | 404 | admin | security | yes |
| privacy | POST | /exports | create_export | ExportCreate | Idempotency-Key | 202 ExportJob | 409 | export | security | yes |
| privacy | GET | /exports/{export_id} | get_export | - | - | 200 ExportJob | 404 | export | security | yes |
| privacy | GET | /exports/{export_id}/content | download_export | - | - | 200 file | 404,409,410 | export | security | yes |
| privacy | GET | /privacy | get_privacy_summary | - | - | 200 PrivacySummary | - | read | security | yes |
| privacy | PUT | /privacy/retention | replace_retention | RetentionSettings | - | 200 RetentionSettings | - | admin | security | yes |
| sessions | GET | /sessions | list_sessions | - | device_id, started_after, started_before, origin, cursor, limit | 200 Page_RecordingSession_ | - | read | application | yes |
| sessions | GET | /sessions/{session_id} | get_session | - | - | 200 RecordingSession | 404 | read | application | yes |
| sessions | GET | /sessions/{session_id}/annotations | list_session_annotations | - | cursor, limit | 200 Page_UserAnnotation_ | 404 | read | application | yes |
| sessions | POST | /sessions/{session_id}/annotations | create_session_annotation | AnnotationCreate | Idempotency-Key | 201 UserAnnotation | 404 | write | application | yes |
| sessions | GET | /sessions/{session_id}/device-status | list_session_status | - | cursor, limit | 200 Page_DeviceStatusRecord_ | 404 | read | application | yes |
| sessions | GET | /sessions/{session_id}/events | list_session_events | - | kind, cursor, limit | 200 Page_DeviceEventRecord_ | 404 | read | application | yes |
| sessions | GET | /sessions/{session_id}/gaps | list_session_gaps | - | cursor, limit | 200 Page_DataGap_ | 404 | read | application | yes |
| sessions | GET | /sessions/{session_id}/inferences | list_session_inferences | - | state, cursor, limit | 200 Page_InferenceWindowRecord_ | 404 | read | application | yes |
| simulator | POST | /simulator/runs | start_simulator_run | SimulatorRunCreate | - | 201 SimulatorRun | - | write | simulator | no |
| simulator | POST | /simulator/runs/{run_id}/stop | stop_simulator_run | - | - | 200 SimulatorRun | 404 | write | simulator | yes |
| simulator | GET | /simulator/scenarios | list_simulator_scenarios | - | - | 200 list[SimulatorScenario] | - | read | simulator | yes |
| sync | GET | /sync/changes | get_sync_changes | - | cursor, limit | 200 ChangeFeed | 410 | read | gateway | yes |
| sync | GET | /sync/status | get_sync_status | - | device_id | 200 SyncState | 404 | read | gateway | yes |

What each operation does:

- `get_trends`: Coverage-aware trend buckets (at most 366).
- `get_session_analytics`: Coverage-aware session summary with denominators, alert episodes and limitations.
- `list_devices`: Registered devices, most recently seen first.
- `get_device`: One registered device.
- `update_device`: Change the display name of a device.
- `get_device_capabilities`: Declared capabilities as classified by the gateway policy (not negotiated).
- `get_device_compatibility`: Latest compatibility assessment with every finding.
- `request_connection`: Ask the gateway to connect (or reconnect) now, within the reconnect policy.
- `revoke_device`: Revoke a device: the gateway refuses its connections; its records stay until deleted.
- `get_device_health`: Connection, freshness, latest status, battery (uncalibrated), faults and compatibility.
- `list_feature_availability`: Which product features this deployment supports (supported-feature matrix).
- `get_live_snapshot`: Latest inference and status with freshness (the REST twin of the WebSocket snapshot).
- `list_notifications`: Application notifications, newest first.
- `acknowledge_notification`: Mark a notification as seen (does not affect the wearable's alert).
- `register_device`: Register a discovered device and start its first connection (pairing happens at OS level).
- `get_discovery`: Current BLE scan state, candidates and pairing guidance.
- `start_scan`: Start a bounded BLE scan for AURALIS advertisers.
- `get_preferences`: Display and application-notification preferences (ETag = revision).
- `replace_preferences`: Replace preferences; 412 precondition_failed if the revision changed since it was read.
- `list_consents`: Consent status per purpose.
- `grant_consent`: Grant consent for a purpose.
- `withdraw_consent`: Withdraw consent; processing for the purpose stops immediately.
- `create_deletion_request`: Delete a device's, a session's or all personal data from gateway storage.
- `get_deletion_request`: Deletion progress.
- `create_export`: Request an export of personal data (asynchronous).
- `get_export`: Export job state and digest.
- `download_export`: Download a ready export (application/x-ndjson or text/csv); 409 export_not_ready, 410 export_expired.
- `get_privacy_summary`: What the gateway holds, retention, encryption-at-rest status and consents.
- `replace_retention`: Change retention periods (applied by the retention job).
- `list_sessions`: Recording sessions (one per observed device boot), newest first.
- `get_session`: One recording session with its coverage.
- `list_session_annotations`: User annotations of a session.
- `create_session_annotation`: Add a user annotation (context, never a label for the model).
- `list_session_status`: Device status records (reliability, calibration, sensors, alert manager, power).
- `list_session_events`: Device events (reliability, alert, faults, calibration, power interlock, button marker).
- `list_session_gaps`: Intervals and counts the gateway did not observe; never filled or interpolated.
- `list_session_inferences`: Inference windows in device sequence order (features, score, decision, signal quality, validity).
- `start_simulator_run`: Start a simulated device running a scenario; its records are labelled simulated.
- `stop_simulator_run`: Stop a simulator run.
- `list_simulator_scenarios`: Deterministic simulator scenarios (simulator profile only).
- `get_sync_changes`: Admitted records and gaps after a cursor, in commit order (incremental frontend cache fill).
- `get_sync_status`: Transport, persistence and last-admitted state of one device.

### 4.1 Status codes per operation class

| class | success | typical errors |
|---|---|---|
| read one | 200 | 404 (`device_not_found`, `session_not_found`), 401, 403 |
| read list | 200 (empty `items` is a valid result, not an error) | 400 `cursor_invalid`, 410 `cursor_expired` |
| create (registration, annotation, consent, export, deletion) | 201 with `Location`, or 202 for jobs (export, deletion) | 409, 422, 403 `consent_required` |
| action (`connection-attempts`, `revocation`, `withdrawal`, `acknowledgement`, simulator `stop`) | 202 accepted / 200 | 409 `device_incompatible`, `device_revoked` |
| replace (`PUT`) | 200 | 412 `precondition_failed` (stale `If-Match`), 422 when `If-Match` is missing |
| content download | 200 `application/x-ndjson` or `text/csv` | 409 `export_not_ready` (retryable), 410 `export_expired` |

### 4.2 Authorisation matrix

| scope | grants |
|---|---|
| `read` | every `GET` except exports, deletion requests and the client list; realtime tickets; the local identity |
| `write` | registration, display name, connection attempts, annotations, preferences, consents, notification acknowledgement, simulator runs |
| `export` | create, read and download exports |
| `admin` | device revocation, retention, deletion requests; listing and revoking application clients |

A client receives `read`, `write` and `export` unless it asks for fewer at enrolment; `admin` only when it asks for it,
and the gateway console shows the requested scopes beside the code (ADR-B11 condition 4). This corrects the earlier
statement that "the single local identity holds all scopes", which condition 4 does not allow. Every principal of P4
sees every device and every data origin; scopes limit what it may do. The authoritative, machine-checked matrix is
`OPERATION_POLICIES` in `software/backend/src/auralis_backend/auth/policy.py` (50 operations: authentication, scope,
rate class, resource guards); `x-required-scope` in the implemented document is generated from it, and the tests
assert that every planned operation's `x-required-scope` equals it. Presentation modes of
the frontend (for example a simplified or clinician-style view) are not roles and grant nothing.

## 5. Compatibility and deprecation policy

- A field documented as an open enumeration (for example `finding` codes, `reasons`) may gain values in v1. Clients
  must show unknown values generically and must not fail.
- Closed enumerations (`origin`, `inference.state`, `Freshness`) change only with a new major version.
- Nullability never changes from nullable to non-null in a way that existing clients would misread. A newly
  non-null field is a new field.
- Planned operations are not covered by the policy until first served. From then on the policy applies.
- Deprecation: `Deprecation: true` and `Sunset: <date>` headers, plus a changelog entry, at least one minor release
  before removal.
