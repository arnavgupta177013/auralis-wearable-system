# Application API contract (REST, version 1)

| item | value |
|---|---|
| served now | `GET /health/live`, `GET /health/ready`, since 20 Dec 2026 the eight authentication operations of section 1.1, since 21 Dec 2026 the thirteen device management and live telemetry operations of section 1.2, since 23 Dec 2026 the eight session history and annotation operations of section 1.3 since 24 Dec 2026 the two analytics operations of section 1.4 and since 25 Dec 2026 the five consent, privacy and retention operations of section 1.5: `software/backend/contracts/openapi/implemented-v1.json` (36 operations on 32 `/api/v1` paths, plus the 2 health paths) |
| planned | 14 operations on 13 paths (19 on 17 before the consent, privacy and retention operations were served; 21 on 19 before the analytics operations were served; 29 on 26 before the session operations were served; 42 on 37 before the device operations were served; 44 on 39 before `get_local_identity` and `create_realtime_ticket`): `software/backend/contracts/openapi/planned-v1.json` (every operation has `x-implementation-status: planned`, `x-milestone`, `x-required-scope`, `x-idempotent`) |
| source of truth | the Pydantic models (`auralis_backend.domain`, `contracts/device_models.py`, `contracts/session_models.py`, `contracts/planned_api.py`) and the served routes (`api/`); files regenerated with `python -m auralis_backend export-contracts` and checked with `--check` |
| errors | `contracts/catalogue/error-codes.json` (code, HTTP status, retryable, whether this release emits it) |
| examples | `contracts/examples/rest/` (synthetic; each validates against its schema in `tests/test_contracts.py`) |

**No planned operation is served.** The served application exposes the two health paths, the authentication
operations of section 1.1, the device operations of section 1.2, the session operations of section 1.3, the analytics
operations of section 1.4 and the consent, privacy and retention operations of section 1.5 (50 operations in all: 36
served, 14 planned). Every other `/api/v1/...` path needs a bearer access credential before anything else:
without one it answers 401 `unauthenticated` (also for planned and unknown paths, so an anonymous caller learns
nothing about which paths exist); with a valid one, a planned or unknown path answers 404 `not_found`. The tests check
both. Planned operations may change until they are first implemented. The frontend may generate types from the planned document but must treat
every planned operation as unavailable until `GET /api/v1/features` (served) reports it.

## 1. Implemented endpoints

| method | path | success | body | notes |
|---|---|---|---|---|
| GET | `/health/live` | 200 | `LivenessResponse`: `status = alive`, service, version, uptime | process is running; no dependency checks |
| GET | `/health/ready` | 200 / 503 | `ReadinessResponse`: overall status, one entry per component (`ready`, `not_ready`, `not_implemented`, `disabled`) with an optional machine-readable `state` (added 18 Dec 2026, e.g. `recovery_required` for the store, `physical_collection_not_authorised` for the BLE transport), `application_api = partial` (since 21 Dec 2026; `not_available` before). A disconnected or incompatible wearable never makes the backend not ready | 503 `not_ready` when a required component is not ready |

Both are unauthenticated, loopback-only by default, and return no physiological or personal data. Since 20 Dec 2026
readiness has a required `authentication` component; it never reports a credential or a client. Its `state`:
`volatile` and `persistent` (ready), `anchor_stale` (ready: the rollback anchor could not be written and is retried
with every credential transaction), `revocation_pending` (not ready: an administrative revocation is in force in
memory but the store has not recorded it yet; the detail gives the number and whether a restart would keep it),
`persistence_failed`, `storage_unavailable`, `credential_state_invalid`, `initializing`, `stopping` and `stopped`
(not ready). Since 21 Dec 2026 a `device_management` component (never required) reports `ready` with state `ready`
(registry and gateway) or `no_transport` (registry only: the production configuration), `disabled` without storage,
and `not_ready` with `storage_unavailable` or `stopping`; the `ble_transport` component stays `disabled`
(`physical_collection_not_authorised`) unless a simulated transport was injected in code (tests, demonstration).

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

### 1.2 Device management and live telemetry operations (served since 21 Dec 2026)

Every operation is a bearer operation with the scope of the authorisation matrix; device-level and data-origin
access are checked by the device service (an inaccessible device is answered exactly like an unknown one).
Common refusals of every operation: 401, 403 (scope), 422 (validation), 429, 500, 503 (`service_unavailable`:
storage disabled, `retryable: false`; or temporarily unavailable, `Retry-After: 5`).

| method | path (under `/api/v1`) | operationId | scope | request | success | specific refusals |
|---|---|---|---|---|---|---|
| GET | /features | list_feature_availability | read | - | 200 list[`FeatureAvailability`] | - |
| GET | /discovery | get_discovery | read | - | 200 `DiscoveryState` | - |
| POST | /discovery/scans | start_scan | write | `ScanRequest` (`duration_s` 1-30, default 10) | 202 `DiscoveryState` (accepted; the scan runs in the background) | 409 `conflict` (a scan is running; no transport) |
| POST | /devices | register_device | write | `DeviceRegistration`; optional `Idempotency-Key` | 201 `RegisteredDevice` + `Location` | 403 (restricted credential), 409 `conflict` (candidate unavailable, already registered, registry full), 409 `device_revoked`, 422 `idempotency_key_reused` |
| GET | /devices | list_devices | read | `cursor`, `limit` (1-500, default 50) | 200 `Page[RegisteredDevice]` | 400 `cursor_invalid`, 410 `cursor_expired` |
| GET | /devices/{device_id} | get_device | read | - | 200 `RegisteredDevice` | 404 `device_not_found` |
| PATCH | /devices/{device_id} | update_device | write | `DeviceUpdate` (`display_name`, null clears) | 200 `RegisteredDevice` | 404 `device_not_found` |
| POST | /devices/{device_id}/revocation | revoke_device | admin | optional `Idempotency-Key` | 200 `RegisteredDevice` (repeats keep the first revocation) | 404 `device_not_found`, 422 `idempotency_key_reused` |
| POST | /devices/{device_id}/connection-attempts | request_connection | write | - (not idempotent) | 202 `ConnectionAttempt` (`accepted`, `state`, `reason`: `busy`, `reconnect_scheduled`, `cooldown`) | 404 `device_not_found`, 409 `device_revoked`, 409 `conflict` (no transport; gateway device limit; reauthorisation required after a restore), 403 `consent_required` (no consent to local storage, since 25 Dec 2026) |
| GET | /devices/{device_id}/status | get_device_health | read | - | 200 `DeviceHealth` | 404 `device_not_found` |
| GET | /devices/{device_id}/capabilities | get_device_capabilities | read | - | 200 `CapabilityView` (empty and `assessed_at: null` before an assessment) | 404 `device_not_found` |
| GET | /devices/{device_id}/compatibility | get_device_compatibility | read | - | 200 `CompatibilityReport` | 404 `device_not_found`; 404 `not_found` (never assessed) |
| GET | /devices/{device_id}/live | get_live_snapshot | read | - | 200 `LiveSnapshot` | 404 `device_not_found` |

**Discovery.** Only a transport injected in code (tests, the synthetic demonstration) can scan; the production
configuration has none (physical BLE is not authorised): `adapter = unavailable` and `start_scan` answers 409. The
server never fabricates a scan result or a device; the synthetic demonstration and the tests drive the production
services through a simulated transport, and no setting bypasses the physical-collection interlock. A scan lists at
most 32 candidates, only advertisers of the AURALIS name (`DiscoveredCandidate.advertised_name` is the closed value
`Auralis`; other advertisers are counted, not listed). The name is the one of BLE protocol v1.3 and the firmware
(`BLP_DEVICE_NAME`, the same on the as-built P4 perfboard); the firmware sends it in the scan response, beside the
service UUID in the advertisement, so a physical scan must be active (passive scanning would report the service
without the name, which is counted as unsupported; physical discovery is NOT RUN). A matching name grants nothing:
anyone can advertise it. Discovery is not pairing, registration, compatibility or trust; compatibility is assessed
from DEVICE_INFO only after a connection. Identifiers are distinct: `candidate_id` is random per scan, valid until 120 s
after the scan ends and invalidated by the next scan; the operating system's peer handle (an address or an OS
identifier) is stored encrypted with the registration and never returned or logged; `device_id` is the stable
registry identifier. A candidate already registered to a device the credential may not see is not listed.

**Registration.** The device row, its audit entry and the idempotency record are written in one transaction on the
store's single writer; the first connection is requested after the commit and its outcome is the device's
`connection_state`, never a registration failure. At most 64 devices are registered, revoked ones included (a
revoked registration is kept for its history and its permanent refusal); when the limit is reached registration
answers 409 `conflict` (registry full) and there is no operation that deletes a registration in this release. A
credential restricted to some devices cannot register (the new device would be outside its grant). If the request is
cancelled after the commit (the client went away, or shutdown), the device stays registered and disconnected; a
replay with the same key answers 201 with its current state, and a connection request connects it.

**Idempotency** (`register_device`, `revoke_device`; ADR-B11 condition 7). `Idempotency-Key`: 16-64 characters of
`[A-Za-z0-9_-]`. Records are scoped by client, operation and a domain-separated SHA-256 digest of the key (SHA-256
over a fixed prefix and the key; no secret is involved, and the key itself is never stored or logged). They keep the
request digest (operation, path parameters and normalised body), the resulting status and the device identifier,
never a response body, and expire exactly 24 hours after the first request (a repeat at that instant is a new
request; expired rows are deleted hourly). A repeat with the same request answers the **recorded status with the
device's current representation**, after the same access checks as a first request: a replay after a rename shows the
new name, after a revocation `revoked: true`, after a loss of access 404 `device_not_found`. A repeat with another
request (another body, or another device for a revocation) answers 422 `idempotency_key_reused`. Only successes are
recorded, in the same transaction as the effect (a failed write records nothing, so a retry runs the request). Concurrent
requests of one scope are serialised, and a request whose write was submitted holds that serialisation until the write
has ended, even if the request was cancelled meanwhile. A restore drops every record (below). Resource accounting
(device test record section 12): one row of about 450 bytes per successful keyed request, both indexes included
(measured with SQLite). Registration records have a conservative strict upper bound of 128 rows, registrations and
reauthorisations combined: the registry holds at most 64 devices, revoked ones included, and accepts no deletion, so
at most 64 registrations ever; reauthorisations happen only after a restore, which drops every record, so at most 64
more. Revocation records have no hard row cap enforced by the database: repeating a revocation succeeds, and each new
key adds a row, limited only by the per-client write rate (2 per second, burst 4), held in memory and reset on
restart. Rows expire after 24 hours and are deleted at startup and then hourly, so during continuous operation a row
is retained for up to about 25 hours. With at most 16 active clients revoking continuously, that rate allows about
2.9 million rows (about 1.3 GB); this is a rate-derived estimate under those assumptions, not a guaranteed storage
bound.

**Revocation.** The gateway's worker for the device is withdrawn first (its connection is closed with cause
`device_revoked`), then the revocation is recorded; if recording fails the answer is 503 and the device is
disconnected but not revoked. The withdrawal is bounded by the connection timeout: a worker that does not end in time
is cancelled, and one still running after the cancellation stays tracked by the gateway until it ends (its state is
reported as it is, a second connection for the device is refused meanwhile, and shutdown reports it). The revocation
is recorded even then, logged as a warning with `withdrawn=false` and counted (`withdrawals_unfinished`). A
revocation cancelled before its write leaves the device disconnected and not revoked (reported so); repeating it
revokes. The gateway checks the stored revocation itself before every connection; nothing reconnects automatically
after a restart.

**Restore and device trust.** A backup knows the registry as it was when written, so a restore never restores
permission to connect. At the first start after `storage-restore` (and after any migration of an older backup), every
restored registration that is not revoked is marked as requiring reauthorisation, every idempotency record is
deleted, revoked registrations stay revoked, and a storage event `device_trust_reset` records the counts; every
application credential was already revoked by the restore and cursors expire (new cursor epoch). A marked device is
never connected: `request_connection` answers 409 `conflict` with the message "A restore brought this registration
back; scan and register the device again." and the gateway refuses it as well. The recovery path is an explicit
registration of the same advertiser (`register_device` with a fresh candidate): it answers 201 with the **same**
`device_id`, history and name (or the new name given), clears the mark and connects as a registration does. The
marker is persistent (it survives restarts) and only that registration clears it. Telemetry, sessions and gaps are
kept unchanged.

**`reauthorisation_required` (amended 22 Dec 2026, owner-approved additive field).** `RegisteredDevice` and
`DiscoveredCandidate` carry a required, response-only Boolean `reauthorisation_required`, derived from the existing
registry mark (no second source of truth, no new operation). It is true exactly when the registration is not revoked
and a restore marked it; on a candidate, only when the candidate belongs to a registration the caller may access
(a candidate of an inaccessible registration is not listed at all). It is false for an ordinary registration,
connected or disconnected, after the device was registered again, for every revoked registration (`revoked: true`
stays authoritative; revocation is never turned into eligibility for the recovery path) and for an unregistered
candidate. Every representation computes it from the row it shows: listing, retrieval, registration, update,
revocation, discovery and an idempotency replay (which answers the current representation); it survives restarts
and only the re-registration clears it. Supplying it in `register_device` or `update_device` answers 422
`request_validation_failed` (the request models refuse unknown fields). The field is a presentation hint: the
connection refusal above is enforced independently of it, and it never implies verified pairing, an authenticated
device or completed compatibility.

**Cancellation and shutdown.** A database read cannot be stopped once its worker thread runs. A cancelled request ends at
once; the read it submitted is accounted for until its worker has ended, and a read that has not started never runs. A
store write, once submitted to the single writer, is owned to its end: a cancelled
request still waits for it (it may commit) before the cancellation propagates, so the request's locks and in-flight
accounting cover it and no concurrent request acts on state it is about to change. Authorisation is decided at
admission: a request already admitted completes if its credential is revoked meanwhile; later requests are refused.
At shutdown new operations, those that only read included, answer 503, running ones are drained within the shutdown
timeout, and the gateway admits no device once its stop has begun; anything that did not end by itself (an operation, a
write, a read whose request is gone, a worker that had to be cancelled) is reported as unfinished, never as a clean
stop.

**Connection requests** respect the gateway: a link being managed answers `accepted: false` (`busy`, or
`reconnect_scheduled` while the reconnect policy runs); a manual request within 5 s of the previous one answers
`cooldown`; a revoked device 409 `device_revoked`; no transport or a full gateway 409 `conflict`.

**Health, capabilities, compatibility.** Capabilities come from the latest compatible DEVICE_INFO. The battery value
is reported only when the device's hardware line senses its battery and the status reports a measured state; the
as-built P4 perfboard has no divider, so `battery_mv_uncalibrated` is always null for it (never zero).
While a connection is open, compatibility is the gateway's assessment of it. The gateway discards a connection's
state when the connection ends, and the report is then read from the store once ingestion has committed it. In
between (the ingestion commit latency) the view shows the previously stored report, or `404 not_found` if none was
stored yet; it never shows a report the gateway did not make.

**Live snapshot and freshness.** The view shows the device's most recent open recording session of an origin the
credential may read, its latest inference window and device status (conflicting records excluded), and the latest
gap of that session when nothing has been received since it. A value is `current` only when it was received in this
run of the backend, within 3 × `step_s` (inference) or 2 × `status_period_s` (status) of the device's DEVICE_INFO,
while the gateway holds an admitting link on the same boot (boot id and generation); otherwise a value is `stale`, and
no value is `unavailable`. Its age is measured from its **receipt**: the monotonic instant at which the transport
delivered the notification that carried it, taken in the transport callback before any queue, gate, ingestion batch
or commit. Delays in the gateway queue, ingestion, the writer, publication or a slow reader therefore count against
freshness and are never subtracted or capped. Records held by the gate while a connection is checked carry the
earliest receipt of that hold. A value without a trustworthy receipt (none recorded, or read back from the store) is
never current. The wall clock is not used for freshness (stepping it changes nothing); it remains the timestamp of
the API and of history, and monotonic instants are never stored. Inference and status freshness are independent.

The live snapshot and the health view are each one coherent observation: all store reads happen first, then the
tracked values, the connection state, the admitting boot, the limits, the live compatibility report and the clock are
read together with no intervening await. If a value or report vanished between the two steps (a connection ended,
the tracker moved on), the reads are repeated once from the store; there is no unbounded retry and no transaction is
held across transport operations. A disconnect, reboot, revocation, reconnection or shutdown during the reads can
therefore never yield `current` beside a state or boot that does not admit it. No inference or analytics are computed
for this view.

**Cursors** of `list_devices`: opaque, HMAC-protected with the store's cursor key, bound to the client and its device
grant (another client, or the same client with other device access: 400 `cursor_invalid`) and to the store's cursor
epoch (a restore or a cursor-key rotation changes it: 410 `cursor_expired`), valid 24 hours (then 410). Order: most
recently registered first (`registered_at` descending), ties broken by the internal row number descending: a total,
deterministic order on a key fixed at registration. A traversal therefore lists every device registered before it
began exactly once, whatever happens meanwhile: `last_seen_at` changes, renames, revocations and reauthorisations do
not move a device (revoked devices stay listed with `revoked: true`); a device registered during the traversal sorts
before the first page and is not listed by it. `registered_at` is the wall clock at registration: after a clock
correction a later registration can carry an earlier time and then sorts by that time (still listed at most once).
The last page has `next_cursor: null`. A cursor is opaque but not encrypted: it carries the position (registration
time and row number of the last listed device), the epoch, its expiry and a digest of its scope, never a device id,
name or peer handle. Sorting one page sorts only that page: a client that wants another order (for example the most
recently seen device first) fetches every page (at most 64 devices) and sorts the whole list.

The frontend procedure is in [frontend-device-integration.md](frontend-device-integration.md).

### 1.3 Session history, historical telemetry and annotation operations (served since 23 Dec 2026)

Every operation is a bearer operation with the scope of the authorisation matrix. All of them need the encrypted
store. Common refusals: 401, 403 (scope), 422 (validation), 429, 500, 503 (`service_unavailable`: storage disabled or
full, `retryable: false`; temporarily unavailable, `Retry-After: 5`).

| method | path (under `/api/v1`) | operationId | scope | query / headers | success | specific refusals |
|---|---|---|---|---|---|---|
| GET | /sessions | list_sessions | read | `device_id`, `started_after`, `started_before`, `origin`, `cursor`, `limit` (1-500, default 50) | 200 `Page[RecordingSession]` | 400 `cursor_invalid`, 410 `cursor_expired` |
| GET | /sessions/{session_id} | get_session | read | - | 200 `RecordingSession` | 404 `session_not_found` |
| GET | /sessions/{session_id}/inferences | list_session_inferences | read | `state` (`valid`, `withheld`, `not_ready`), `cursor`, `limit` (1-500, default 200) | 200 `Page[InferenceWindowRecord]` | 404, 400, 410 |
| GET | /sessions/{session_id}/device-status | list_session_status | read | `cursor`, `limit` (default 200) | 200 `Page[DeviceStatusRecord]` | 404, 400, 410 |
| GET | /sessions/{session_id}/events | list_session_events | read | `kind`, `cursor`, `limit` (default 200) | 200 `Page[DeviceEventRecord]` | 404, 400, 410 |
| GET | /sessions/{session_id}/gaps | list_session_gaps | read | `cursor`, `limit` (default 200) | 200 `Page[DataGap]` | 404, 400, 410 |
| GET | /sessions/{session_id}/annotations | list_session_annotations | read | `cursor`, `limit` (default 200) | 200 `Page[UserAnnotation]` | 404, 400, 410 |
| POST | /sessions/{session_id}/annotations | create_session_annotation | write | optional `Idempotency-Key`; body `AnnotationCreate` | 201 `UserAnnotation` + `Location` (the session's annotation list) | 404, 409 `annotation_session_limit_reached`, 409 `annotation_storage_limit_reached`, 422 `idempotency_key_reused`, 403 `consent_required` (no consent to local storage, since 25 Dec 2026; a replay of a stored annotation is still answered) |

**Session.** One boot of one device, as the gateway observed it. Reconnections within a boot stay in the session; two
devices never share one. `session_id` is stable across gateway restarts and restores. A session has no recorded end:
`last_received_at` is the last record received, and `open` says only that records of this boot may still arrive (the
gateway has not seen a later boot and the device is not revoked), not that the device is connected. A session stored
without the device's firmware or model identity reports the text `unknown`.

**Coverage.** `windows` counts the stored windows by state; conflicting re-deliveries are not counted.
`expected_windows` is the device-time span from the first to the last received window in 5 s steps, both ends
included, and is null without a window. `missing_windows_reported` sums the known counts of the inference gaps
`device_reported_missed` and `inference_sequence_gap`. `unobserved_ms` sums the durations the device reported and
stays null until it reported one: null does not mean that nothing was missed.

**Listing.** Order: `first_received_at` descending, ties by the internal row number descending. `first_received_at` is
the gateway's wall clock, so after a clock correction a later boot can sort before an earlier one. `started_after` is
inclusive and `started_before` exclusive, so consecutive intervals neither repeat nor lose a session; both are RFC 3339
UTC with `Z`, and an equal or inverted range is 422. Without `origin` only `device_live` sessions are listed; synthetic
and simulated sessions are listed only when named. An unknown device, a device the credential may not access and an
origin it may not read all yield the same empty page.

**Records.** Values are returned as they were committed: nothing is recomputed, reclassified, filled in or merged, and a
withheld value is null, never zero. Inference windows and events follow the device sequence, status records the
unwrapped device build time, gaps and annotations the commit order. Two records with the same `record_key` are a
conflicting re-delivery the gateway kept beside the original. Raw sensor signals are not transmitted by the device and
do not exist here. `kind` is a pattern, not a closed list: a kind no event has yields an empty page.

**Annotations.** `category` is `note`, `activity` or `context`; `text` has 1 to 500 Unicode code points, at least one of
them not white space, and no control character except tab, line feed and carriage return. It is stored exactly as sent
(no trimming, no normalisation) and must be displayed as text, never as HTML. `occurred_at` (null allowed) is the
user's statement and is not checked against the session; `created_at` and `annotation_id` are assigned by the gateway,
and a request that supplies them is refused (422). An annotation never changes a device record. There is no operation
that changes or deletes one; it is deleted with its session.

**Idempotency** of `create_session_annotation` follows section 1.2: scoped by client, operation and key digest, 24 hours,
recorded in the transaction of the annotation, access checked again on every replay. A repeat answers 201 with the
stored annotation. The same key with another session or other content is 422 `idempotency_key_reused`. A session deleted
by retention answers 404, also to a replay. Without a key every request adds an annotation.

**Authorisation.** An inaccessible session is answered exactly like an unknown one, before the cursor, the filters or a
record is looked at; `list_sessions` filters in SQL before ordering and limiting. The history of a revoked device, or of
one that awaits reauthorisation after a restore, stays readable and can be annotated: revocation ends collection, not
the user's access to what was collected. A revoked or expired credential is refused with 401 on every request; a request
already admitted completes.

**Cursors** are those of section 1.2 (HMAC-protected, 24 hours, store epoch), bound also to the operation, the session and
the filters; `limit` may change between pages. Each page is one database snapshot; a traversal is not. A row present
throughout a traversal is returned exactly once. A row committed behind the current position meanwhile (a late record,
a session whose start sorts before it) is not returned by that traversal, and one deleted meanwhile is not returned
after its deletion.

**Query parameters.** Unknown and repeated parameters are refused with 422, so a misspelt filter never returns more than
was asked for. Since 24 Dec 2026 this holds for every served operation (section 2.2).

**Limits on annotations.** All are checked in the writer before the commit, so concurrent requests cannot pass them, and
they survive a restart and a restore. A replay of a stored annotation is answered even when a limit is reached.

| limit | value | refusal |
|---|---|---|
| annotations in one session | 1 000, exact row count | 409 `annotation_session_limit_reached` |
| storage allocated to all annotations | 64 MiB of *charged* bytes | 409 `annotation_storage_limit_reached` |
| database size and free disk space, less a reserve kept for telemetry | the store's limits less 1/32 of `max_database_bytes` (64 MiB by default) | 503 `service_unavailable`, `retryable: false` |
| write rate of a client | section 2 | 429 `rate_limited` with `Retry-After` |

Both 409 answers have `retryable: false`: repeating the request does not help. The session limit is final for that
session, because annotations are not deleted singly. The storage limit eases when retention deletes annotated sessions
or, for the share of the idempotency records, when those expire. Device records are not affected by either.

The charge is a logical account, not a measured file size: 400 bytes and 2.1 times the UTF-8 length of the text for an
annotation, 1 024 bytes for its idempotency record while that exists. It was set above every allocation measured in the
encrypted store, so 64 MiB charged takes less than 64 MiB of database pages in those measurements. It does not cover the
write-ahead log and temporary files, and pages freed by deletion stay in the file, for reuse, until `VACUUM`. The
measurements are in the [test record](test-evidence/session-history-annotations-api-test-record.md).

**Not in a change feed.** Creating an annotation writes no change-log entry, so the planned `/sync/changes` would not
announce it. A client learns of annotations made elsewhere only by reading the session's annotation list again.

The frontend procedure is in [frontend-session-integration.md](frontend-session-integration.md).

### 1.4 Session analytics and trends (24 Dec 2026)

| method | path | operationId | access, scope | request | success | errors |
|---|---|---|---|---|---|---|
| GET | /sessions/{session_id}/analytics | get_session_analytics | bearer, `read`; consent `analytics` | - | 200 `SessionAnalytics` | 401, 403 (`forbidden`, `consent_required`), 404 `session_not_found`, 409 `analytics_episode_limit_reached`, 422, 429, 503 |
| GET | /analytics/trends | get_trends | bearer, `read`; consent `analytics` | `device_id`, `from`, `to` (required), `bucket` (`hour`, `day`; default `day`), `origin` (default `device_live`) | 200 array of `TrendBucket` | 401, 403 (the same two), 422, 429, 503 |

Both summarise what the device decided and the gateway stored. Nothing is classified, smoothed or computed from signals
again, no answer is stored, and each describes one committed state of the store. The store keeps the number of windows in each
hour of a session beside the records, for the trends; it belongs to the session and is deleted with it.

**Consent.** Both need the local user's consent to analytics and answer 403 `consent_required` without it. A credential, a
scope or a missing record is not consent. Since 25 Dec 2026 the consent is the one the user gave with `grant_consent`
(section 1.5); until then the operations refused always. The
order of the decisions is: credential, scope, rate limit, query, consent, store, access to the session or device. The
consent is asked again before the result is returned, and it must be the same grant: one that was withdrawn and given
again meanwhile does not count for a request that began before. A refusal for consent is therefore the same for a stored, an
unknown and an inaccessible session. When the consent cannot be established because its source fails, the answer is 503
with `Retry-After`.

**Which records count.** The first stored record of a window counts. An identical re-delivery is not stored again; a
conflicting one is stored, listed by the history and **not counted** here, and `limitations` says how many there are.

| field | records | denominator |
|---|---|---|
| `coverage` | the totals of the session, the same as in `get_session` | - |
| `positive_smoothed_windows` | valid windows whose smoothed alert is positive | - |
| `positive_fraction_of_valid` | - | valid windows; null when there is none |
| `alert_episodes` | the same windows as the count; their `windows` add up to it | - |
| `withheld_reasons` | withheld windows, one count under each reason a window carries (the sum can exceed the withheld windows); not ready windows are not included | - |
| `calibration_outcomes` | calibration events that ended, by the outcome the device reported | - |
| `gaps` | gap records of every kind and record type | - |

**Alert episodes.** A maximal run of consecutive device sequence numbers whose windows are valid with a positive smoothed
alert, inside one session (one boot). The device numbers every completed window, connected or not, so a missing number is
an unobserved window and ends the run; a reconnection without a loss does not. A late record that fills a hole joins the
runs beside it. `interrupted_by` states what follows the run:

| value | what follows |
|---|---|
| `none` | a stored valid window with a negative smoothed alert |
| `withheld_window` | a stored window that is withheld |
| `not_ready` | a stored window for which the device was not ready (for example, not calibrated) |
| `data_gap` | the next window is not stored, but a later one existed: a stored window, a session start or a gap record of the session shows it |
| `session_end` | nothing in the session shows a later window. In an open session this can still change |

`interval` runs from the lower bound of the end of the first window to the upper bound of the end of the last one
([backend-data-contracts.md](backend-data-contracts.md) section 5). `earliest` is null when the first window has none, or
when a step of the gateway clock put the bounds in the wrong order.

Only the window directly after the run decides about `interrupted_by`, by the first record stored for it. The value
`not_ready` was added on 25 Dec 2026, before the operation was released; until then such a window was reported as
`withheld_window`. It changes no stored record: the value is derived for each answer.

**How many episodes there can be.** Every episode holds at least one stored positive window, and between two episodes lies
at least one number that is not a stored positive window. With *p* positive windows, *v* valid ones, *o* observed ones and
*n* numbers from the first to the last window the device is known to have produced, missing ones included:

| history | most episodes |
|---|---|
| any | *p* ≤ *v* ≤ *o*. **Reached** when every stored positive window stands alone, for example the numbers 0, 2, 4, ... with the odd ones never received: as many episodes as windows |
| any, by the numbers produced | min(*p*, *n* - *p* + 1) ≤ (*n* + 1)/2, rounded down |
| nothing missing (*o* = *n*) | min(*p*, *o* - *p* + 1) ≤ (*o* + 1)/2, rounded down |
| nothing missing, decisions of the frozen smoother (4 of 5; a window without a decision enters as negative) | fewer than one for three windows: below 5,760 in 24 hours, below 172,800 in 30 days |

**Limit.** A summary holds at most 20,000 episodes, and always all of them. A session with more is refused with 409
`analytics_episode_limit_reached`, without counts or a part of the list; its coverage (`get_session`) and its windows
(`list_session_inferences`) stay readable. A session of up to 20,000 valid windows (27 hours) can never reach the limit,
whatever was lost. `retryable` is false: the same records give the same refusal, so an immediate or automatic retry is
pointless. The refusal is not final, though. The number of episodes follows the stored records, and a late delivery can
change it in either direction: one late positive window that fills a missing number between two episodes joins them, and
20,001 episodes become 20,000. A later request, made because the session has changed, can therefore succeed. A summary
that is answered always contains every episode.

**Load.** One summary is computed at a time and the others wait in order of arrival. When 32 wait, the next request is
answered 503 `service_unavailable` with `Retry-After`. That bound belongs to the summaries alone. Apart from it, the
application admits at most 32 HTTP requests under `/api` at a time by default, of all operations and clients together,
and a waiting summary occupies one of these places. One summary that is computed and 31 that wait can fill them all. Any
further request, of whatever operation, is then answered 503 with `Retry-After` before it reaches its operation, and
over HTTP this normally happens before 32 summaries wait. Computing one summary at a time keeps reader connections of the
database free for other operations; it does not reserve HTTP places for them, and no operation under `/api` is guaranteed
to be available while all places are taken.

**Trends.** Windows of one device and of one origin, counted by `received_at`, the UTC time at which the
gateway received them: the device has no clock of its own, and an estimate would put a window into a bucket by an
assumption. A window that arrives late counts in the bucket of its arrival.

- Buckets are UTC hours or days, `start` included, `end` excluded. The first and the last are cut at `from` and `to`.
- Every bucket of the range is returned in order, also an empty one. A share without a valid window is null, never 0.
- At most 366 buckets, counted before anything is read; more answers 422 with the issue `too_many_buckets` at `to`. `to`
  not after `from` answers 422 with `invalid_range`.
- `origin` (since 25 Dec 2026) names the records to count: `device_live`, `device_synthetic` or `simulated`. Without it,
  `device_live`. One request counts one origin: origins are never added up, and a bucket does not repeat which one it
  counts. An unknown, an empty and a repeated `origin` answer 422.
- An unknown device, an inaccessible one and an origin the credential may not read answer alike: empty buckets, 200. The
  operation has no 404. Consent is needed for every origin.
- A revoked device keeps its trend, as it keeps its history.

The frontend procedure is in [frontend-analytics-integration.md](frontend-analytics-integration.md).

### 1.5 Consent, privacy summary and retention (25 Dec 2026)

| method | path | operationId | access, scope | request | success | errors |
|---|---|---|---|---|---|---|
| GET | /consents | list_consents | bearer, `read` | - | 200 array of `ConsentRecord` | 401, 403, 422, 429, 503 |
| POST | /consents | grant_consent | bearer, `write` | `ConsentChange` | 201 `ConsentRecord`; `Location` is `/api/v1/consents` | the same |
| POST | /consents/{purpose}/withdrawal | withdraw_consent | bearer, `write` | - | 200 `ConsentRecord` | the same |
| GET | /privacy | get_privacy_summary | bearer, `read` | - | 200 `PrivacySummary` | the same |
| PUT | /privacy/retention | replace_retention | bearer, `admin` | `RetentionSettings` | 200 `RetentionSettings` | the same |

Paths, scopes, models and success codes are those of the planned contract. None has a query parameter or takes an
`Idempotency-Key`: a decision is a state, and repeating it changes nothing.

**Whose consent.** That of the one local user of the gateway, for all devices and origins: not of a client, a
credential, a process or a device. Enrolling, renewing, revoking or restarting changes none. The client that sends the
decision is named in the log only.

**States and transitions**, for each purpose on its own (`local_storage`, `analytics`, `export`):

| from | event | to | recorded |
|---|---|---|---|
| no record | - | `not_asked`, `changed_at` null | - |
| any | `grant_consent` with the version in force | `granted` | time and audit entry, unless this grant is in force already |
| any | `grant_consent` with any other version | unchanged; 422, `issue` `unsupported_policy_version` | - |
| any | `withdraw_consent` | `withdrawn` | time and audit entry, unless it is withdrawn already; also before any grant |
| `granted` | the version in force changed (at the start of a new release) | `not_asked` with a time | audit entry `ended_by_new_notice` |
| `granted` | a backup is restored, or the credential anchor shows that the database was exchanged | `not_asked` with a time | audit entry `ended_by_restore` |
| `granted` | at a start, the file that keeps withdrawals beside the database cannot be relied on | `not_asked` with a time; `withdrawn` if a file of the first format names the purpose | audit entry `ended_by_restore`, storage event `withdrawals_unreadable` |
| `withdrawn`, `not_asked` | the same events | unchanged | - |
| any | restart, credential renewal, enrolment, logout or revocation of a client | unchanged | - |

Only `granted` permits. A grant takes effect when it is committed, for work that begins afterwards. A withdrawal takes
effect when its turn comes, normally at once: from then on, before it is written, nothing more is permitted, and after
the answer `200` nothing more is recorded or returned under it. An operation is admitted under the grant in force when
it begins. One that waits (for a lookup, a lock, a device or the writer) while the user withdraws is refused, also if the
user agrees again before it goes on; one that began without a grant is not carried by a later one. The repetition of an
annotation that is stored already, with the same `Idempotency-Key`, is answered without a consent while its session exists.

**Policy version.** Each purpose has one notice in force, a constant of the release (`domain/notices.py`), published with
its text in `contracts/catalogue/consent-notices.json`. `ConsentRecord.policy_version` is always the version **in
force**, also for `not_asked` and `withdrawn`: it says which notice to show and to name. Missing, empty, unknown, older and
newer versions are refused alike. The wording is a technical draft that the project owner has to approve. Consent
in this application is neither the approval of a study by an ethics committee nor the consent of a research participant.

**What needs which consent.**

| purpose | needed for | not needed for |
|---|---|---|
| `local_storage` | connecting a device, everything ingestion stores (sessions, records, gaps, connections, hourly counts, change feed), new annotations | registration, names and revocation of devices, credentials, idempotency records, consents, settings, audits, closing what is open, deletion; reading what is stored |
| `analytics` | `get_session_analytics`, `get_trends` | storing records and counting them by the hour, which belongs to storage |
| `export` | nothing yet: the export operations are planned. The decision is stored and the check exists | |

A withdrawal of `local_storage` closes every connection and deletes nothing. Records that wait in the queue behind it are
not stored. A withdrawal does not make stored history unreadable.

**Privacy summary.** Counted in one committed state of the store, consents and retention included. If a consent changes
while the summary is read, it is read again; it never shows a consent as granted that the user is withdrawing or that
cannot be established (503 instead). Only `storage_bytes` is not part of that state: it is measured when the answer is made.

| field | meaning |
|---|---|
| `devices` | registrations, revoked and restored ones included |
| `sessions` | recording sessions of every origin that retention has not deleted |
| `records` | stored device records of those sessions, conflicting re-deliveries included; not gaps, annotations, consents, credentials or audits |
| `oldest_record_at` | receipt of the first record of the oldest of them; null without one |
| `storage_bytes` | the database with its write-ahead log and shared-memory files, as allocated; not backups, keys or displaced databases. It does not shrink after a deletion |
| `encryption_at_rest` | `application_encrypted` only if the open store proved its cipher and the file does not begin like an unencrypted one; otherwise `none` |
| `retention`, `consents` | as stored |

A principal limited to some devices or origins gets the counts of those, and for `storage_bytes` 2 500 bytes for each of
its records: the size of the database would disclose the others.

**Retention.** `records_days` is an integer from 1 to 3650 or null (keep, the default); `logs_days` from 1 to 90
(default 14). A number as text, a fraction, a Boolean, zero and an additional field are refused. The answer means that the
setting is stored; the scheduled job applies `records_days` ([backend-architecture.md](backend-architecture.md) section
6.6). `logs_days` is **stored only**: this backend writes logs to standard error and manages no log file.

**Limited principals.** A principal that may see only some devices or origins gets 403 `forbidden` for a grant and for
retention, because both are decisions for the whole gateway. It may withdraw.

**Failures.** 503 `service_unavailable`: the store is disabled (`retryable: false`), not available, or the change could not
be stored.

**A grant that is not answered with 201.** A `503` or a missing answer to a grant does not say whether the consent is in force:

| what happened | the stored decision | processing | `message` |
|---|---|---|---|
| refused before the operation | unchanged | unchanged | of the refusal |
| the transaction failed, and the row was read back | unchanged | unchanged | "The consent was not stored" |
| the transaction may have been committed, and the row could not be read | **unchanged or `granted`** | none until the row was read, by the next operation on consents or within a minute; then as stored | "It is not known whether the consent was stored" |
| it was stored, and the answer was lost | `granted` | permitted | - |

**A withdrawal that is not answered with 200.** A `503` or a missing answer does not say whether the withdrawal began:

| what happened | processing | the stored decision | after a restart |
|---|---|---|---|
| refused before the operation: 32 requests in progress, authentication unavailable, store unavailable | **goes on** as before | unchanged | unchanged |
| it began, and could not be stored; a file beside the database names it | stopped | written again before the next operation on consents, every minute and at the stop; until then `list_consents` answers 503 | withdrawn |
| it began, and neither the database nor that file could be written | stopped while the process runs | as above | **the older grant is in force again**, unless it was stored before the end |
| it was stored, and the answer was lost | stopped | `withdrawn` | withdrawn |

The error code is the same for all of them. The `message` tells the second from the third, for people, and
`/health/ready` reports `privacy_management` with the state `withdrawal_pending` or `withdrawal_unprotected`.

**Reconciliation.** A client concludes nothing from a `503`, a `500` or a missing answer to either operation. It reads
`list_consents` and shows what that says: `granted`, `withdrawn` and `not_asked` are three different answers, and without
one the state is unknown. It does **not** send the decision again by itself. `changed_at` is the time of a decision and not
its identity: different grants can carry the same time, and the record publishes no revision. Another client may also decide
between the reading and a repetition. So if the list does not confirm what was sent, the user is asked, and a new decision
is a new request. `retryable: true` means that a request can succeed later; it is no permission to repeat a decision. The
gateway itself repeats only a withdrawal that failed after it began, and always before it carries out any later decision.

The frontend procedure is in [frontend-privacy-consent-integration.md](frontend-privacy-consent-integration.md).

## 2. Conventions (planned operations)

| topic | rule |
|---|---|
| versioning | path prefix `/api/v1`. Additive changes (new optional fields, new operations, new enum values in fields documented as open) keep v1. Removing or renaming a field, changing a type or tightening validation needs `/api/v2`, served in parallel for at least one minor release, with `Deprecation` and `Sunset` response headers on v1 |
| identifiers | opaque, prefixed, lower-case: `dev_`, `ses_`, `exp_`, `del_`, `ntf_`, `ann_`, `run_`, `con_`. Never derived from BLE addresses or personal data; stable for the life of the resource |
| media type | `application/json; charset=utf-8`; export content `application/x-ndjson` or `text/csv` |
| time | RFC 3339 UTC with `Z` (pattern published in every schema). Device times are device-monotonic milliseconds, and device event times are `TimeEstimate` intervals ([backend-data-contracts.md](backend-data-contracts.md) section 5) |
| pagination | cursor-based: `cursor` (opaque, 16-128 chars), `limit` 1-500 (default 50 for devices and sessions, 200 for records); response `Page[T]` with `items`, `next_cursor` (null at the end). Order is fixed per collection (records by device sequence, sessions by start, newest first) |
| filtering | only the listed query parameters (`device_id`, `origin`, `state`, `started_after`, `started_before`, `from`, `to`, `kind`, `unacknowledged`, `bucket`); unknown and repeated parameters are refused (every served operation, section 2.2) |
| origin | `origin` omitted means `device_live` only (stated in the parameter description); simulated and synthetic data appear only when requested by name |
| request size | 64 KiB per body (setting `max_request_body_bytes`), 413 `payload_too_large` |
| idempotency | `GET`, `PUT` and `DELETE` are idempotent by method. A state-changing `POST` accepts `Idempotency-Key` (16-64 chars): a replay within 24 h answers the first request's status with the resource's current representation, after the same access checks (no response body is stored); the same key with a different request is 422 `idempotency_key_reused`. `request_connection`, `create_realtime_ticket` and `start_simulator_run` are not idempotent by design (`x-idempotent: false`) |
| concurrency | `PUT /preferences` requires `If-Match` with the current `revision`; a missing header is 422 `request_validation_failed`, a stale revision 412 `precondition_failed` |
| rate limits | per client, token bucket: 20 req/s burst 40 for reads; 2 req/s burst 4 for writes; 1 running export; 10 tickets/min (burst 10). Bootstrap, shared by all callers: 3 enrolment codes/min, 10 enrolments/min (burst 5), 30 refreshes/min (burst 10). Failed authentications with a presented credential: 1/s, burst 30. Exceeding a limit returns 429 `rate_limited` with `Retry-After` (provisional values; implemented 20 Dec 2026). Buckets refill: there is no lockout |
| authentication | `Authorization: Bearer <token>` (`localBearer` scheme, ADR-B11), scopes `read`, `write`, `export`, `admin` per operation (`x-required-scope`); 401 `unauthenticated` with `WWW-Authenticate: Bearer realm="auralis"`, 403 `forbidden`; 503 `service_unavailable` with `Retry-After` while authentication is unavailable (implemented 20 Dec 2026, section 1.1) |
| consent | operations that need a consent purpose return 403 `consent_required` unless it is granted; no record is no consent. Applied by the analytics operations (section 1.4) and, for local storage, by `request_connection` and `create_session_annotation` (section 1.5); planned for the export operations |
| correlation | every response carries `X-Request-ID`. A harmless client value is reused; otherwise one is generated. Error bodies repeat it as `correlation_id` |
| caching | `Cache-Control: no-store` on every response |
| sensitive data | no physiological value in URLs or query strings; responses never echo request bodies in errors; logs contain route templates only |

### 2.1 Error envelope

Every non-2xx response, including errors raised before routing, has this body:

```json
{"error": {"code": "not_found", "message": "No such resource.", "correlation_id": "4f2c...", "retryable": false}}
```

`code` is from a closed enumeration (`ErrorCode`). `message` is for people and must not be parsed. `retryable`
tells the client whether retrying the same request can succeed; it is no permission to repeat a decision about a consent
(section 1.5).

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
| `idempotency_key_reused` | 422 | no | yes |
| `cursor_invalid` | 400 | no | yes |
| `cursor_expired` | 410 | no | yes |
| `device_not_found` | 404 | no | yes |
| `device_incompatible` | 409 | no | planned |
| `device_revoked` | 409 | no | yes |
| `session_not_found` | 404 | no | yes |
| `consent_required` | 403 | no | yes |
| `export_not_ready` | 409 | yes | planned |
| `export_expired` | 410 | no | planned |
| `deletion_in_progress` | 409 | no | planned |
| `annotation_session_limit_reached` | 409 | no | yes |
| `annotation_storage_limit_reached` | 409 | no | yes |
| `analytics_episode_limit_reached` | 409 | no | yes |
| `subscription_limit_reached` | 429 | no | planned |
| `service_unavailable` | 503 | yes | yes |

### 2.2 Query parameters

Every served operation accepts exactly the query parameters its contract lists. Eight of the 36 have any:

| operation | parameters |
|---|---|
| `list_devices`, `list_session_status`, `list_session_gaps`, `list_session_annotations` | `cursor`, `limit` |
| `list_sessions` | `device_id`, `started_after`, `started_before`, `origin`, `cursor`, `limit` |
| `list_session_inferences` | `state`, `cursor`, `limit` |
| `list_session_events` | `kind`, `cursor`, `limit` |
| `get_trends` | `device_id`, `from`, `to`, `bucket`, `origin` |
| the other 28 | none |

- A parameter that is not listed, or a listed one given more than once (with the same value too), answers 422
  `request_validation_failed` and nothing happens. Names are case-sensitive; an encoded name is the name it decodes to;
  an empty value is a value. An empty query (`?`) is no query.
- `details` has one entry per kind of problem, with `location` `["query"]` and `issue` `extra_forbidden` or
  `repeated_parameter`. It does not repeat the name or the value, because both are the client's input. An invalid
  **value** of a listed parameter is reported as before, with the parameter's published name in `location`.
- The query is decided after everything that decides whether the caller may use the operation, and before everything the
  operation does:

| order | bearer operations (32) | the four operations without a bearer credential |
|---|---|---|
| 1 | requests in progress (503), credential (401, 429, 503) | requests in progress (503) |
| 2 | body that is not JSON (422 `json_invalid`) | body that is not JSON (422 `json_invalid`) |
| 3 | scope (403), rate limit (429) | `Origin`, `Sec-Fetch-Site`, `X-Auralis-Request` (403), media type (415) |
| 4 | **unknown and repeated query parameters (422)** | **unknown and repeated query parameters (422)** |
| 5 | path, values of the query, headers and fields of the body (422) | fields of the body (422) |
| 6 | the operation: access to the device or session, idempotency, effect | rate limit (429), then the operation |

An invalid query of a bearer operation spends one token of its rate limit, like any admitted request. The four other
operations take theirs only for a request that is valid, so an invalid query spends nothing there, exactly like an
invalid body.

**Compatibility.** The refusal was part of these conventions from the start; until 24 Dec 2026 the eight authentication
and the thirteen device operations did not apply it and ignored such parameters. The change removes that deviation; it
adds no rule, and 422 was already a documented answer of every operation. A client that sends only listed parameters,
each once, sees no difference. The health endpoints are not application operations and ignore a query, as before.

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
served (section 1.1), and so were the thirteen device and live-snapshot operations (section 1.2), the eight session operations
(section 1.3), the two analytics operations (section 1.4) and the five consent, privacy and retention operations (section
1.5). Every operation also declares the common errors 400, 401, 403, 413, 422, 429, 500 and 503. *Specific errors* lists the
additional ones.

| tag | method | path (under `/api/v1`) | operationId | request | query / headers | success | specific errors | scope | milestone | idempotent |
|---|---|---|---|---|---|---|---|---|---|---|
| notifications | GET | /notifications | list_notifications | - | unacknowledged, cursor, limit | 200 Page_AppNotification_ | - | read | application | yes |
| notifications | POST | /notifications/{notification_id}/acknowledgement | acknowledge_notification | - | - | 200 AppNotification | 404 | write | application | yes |
| preferences | GET | /preferences | get_preferences | - | - | 200 Preferences | - | read | application | yes |
| preferences | PUT | /preferences | replace_preferences | Preferences | If-Match | 200 Preferences | 412 | write | application | yes |
| privacy | POST | /deletion-requests | create_deletion_request | DeletionCreate | Idempotency-Key | 202 DeletionRequest | 409 | admin | security | yes |
| privacy | GET | /deletion-requests/{deletion_id} | get_deletion_request | - | - | 200 DeletionRequest | 404 | admin | security | yes |
| privacy | POST | /exports | create_export | ExportCreate | Idempotency-Key | 202 ExportJob | 409 | export | security | yes |
| privacy | GET | /exports/{export_id} | get_export | - | - | 200 ExportJob | 404 | export | security | yes |
| privacy | GET | /exports/{export_id}/content | download_export | - | - | 200 file | 404,409,410 | export | security | yes |
| simulator | POST | /simulator/runs | start_simulator_run | SimulatorRunCreate | - | 201 SimulatorRun | - | write | simulator | no |
| simulator | POST | /simulator/runs/{run_id}/stop | stop_simulator_run | - | - | 200 SimulatorRun | 404 | write | simulator | yes |
| simulator | GET | /simulator/scenarios | list_simulator_scenarios | - | - | 200 list[SimulatorScenario] | - | read | simulator | yes |
| sync | GET | /sync/changes | get_sync_changes | - | cursor, limit | 200 ChangeFeed | 410 | read | gateway | yes |
| sync | GET | /sync/status | get_sync_status | - | device_id | 200 SyncState | 404 | read | gateway | yes |

What each operation does:

- `list_notifications`: Application notifications, newest first.
- `acknowledge_notification`: Mark a notification as seen (does not affect the wearable's alert).
- `get_preferences`: Display and application-notification preferences (ETag = revision).
- `replace_preferences`: Replace preferences; 412 precondition_failed if the revision changed since it was read.
- `create_deletion_request`: Delete a device's, a session's or all personal data from gateway storage.
- `get_deletion_request`: Deletion progress.
- `create_export`: Request an export of personal data (asynchronous).
- `get_export`: Export job state and digest.
- `download_export`: Download a ready export (application/x-ndjson or text/csv); 409 export_not_ready, 410 export_expired.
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
| create (registration, annotation, consent, export, deletion) | 201 with `Location`, or 202 for jobs (export, deletion) | 409, 422, 403 `consent_required` (annotation, export) |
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
