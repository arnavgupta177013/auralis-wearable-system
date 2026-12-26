# Backend architecture (local gateway and application API)

| item | value |
|---|---|
| code | `software/backend/` (package `auralis_backend`, Python 3.11) |
| decisions | [backend-architecture-decisions.md](backend-architecture-decisions.md) (ADR-B01 to ADR-B14) |
| related | [ble-session-compatibility.md](ble-session-compatibility.md), [backend-data-contracts.md](backend-data-contracts.md), [application-api-contract.md](application-api-contract.md), [realtime-event-contract.md](realtime-event-contract.md), [offline-synchronization-architecture.md](offline-synchronization-architecture.md), [frontend-api-integration-matrix.md](frontend-api-integration-matrix.md), [backend-security-threat-model.md](backend-security-threat-model.md), [backend-verification-strategy.md](backend-verification-strategy.md) |
| evidence | [test-evidence/backend-foundation-test-record.md](test-evidence/backend-foundation-test-record.md), [test-evidence/gateway-persistence-test-record.md](test-evidence/gateway-persistence-test-record.md), [test-evidence/authentication-authorization-test-record.md](test-evidence/authentication-authorization-test-record.md), [test-evidence/device-management-telemetry-api-test-record.md](test-evidence/device-management-telemetry-api-test-record.md) |
| status | **Implemented and host-verified**: HTTP service with health endpoints, settings, lifecycle, logging, BLE compatibility gate and domain contracts (foundation); the gateway service, telemetry ingestion, the encrypted store and the internal change feed (**operational-internal**: no endpoint serves them, and the gateway runs over synthetic transports only, because physical collection is not authorised in this release); application authentication and authorisation with eight served authentication operations (20 Dec 2026, section 2.1); thirteen device management and live telemetry operations (21 Dec 2026, section 2.2), verified with injected simulated transports only. **Everything else on this page is design** and is marked *planned* |

AURALIS detects stress-like physiological patterns learned from a laboratory stressor (WESAD). Its score is an
uncalibrated logit, not a probability, and the system is not a medical device. The backend carries these limits
through unchanged: it adds no physiological measurement and no clinical interpretation.

## 1. Role and shape

The backend is a **local-first modular monolith**. It is one process on the user's computer (later possibly a
home hub) that does four things:

1. **gateway**: holds the BLE link to the wearable through the reference client and assesses compatibility
   (implemented and verified over synthetic transports; the bleak adapter is implemented and verified against a
   substitute library, and physical discovery, pairing, connection and collection are refused in code);
2. **ingestion**: turns admitted records into durable canonical records with provenance and gaps (implemented:
   bounded queue, batches, one writer thread, accounted loss);
3. **persistence**: SQLCipher-encrypted SQLite in WAL mode via SQLAlchemy 2 Core and Alembic (implemented,
   section 6; off unless `storage_enabled`);
4. **application API**: REST and WebSocket for the companion frontend (contract published; only the authentication
   operations are served, section 2.1).

No cloud service is needed for P4 operation. The server binds loopback only. Exposure on a network interface is
refused in code, and no setting enables it, until authentication, implemented on 20 Dec 2026, has also been
adversarially verified and TLS configured (ADR-B05, ADR-B11).

```mermaid
flowchart LR
    subgraph device["Wearable (P4 perfboard as built, protocol v1.3)"]
        FW["Model D pipeline\n+ BLE peripheral"]
    end
    subgraph backend["auralis_backend (one process)"]
        T["Transport adapter\nbleak (implemented, not authorised)\nsynthetic (tests, demo)"]
        S["GatewayStream\n(reference client primitives)"]
        G["DeviceLink gate\ncompatibility + admission"]
        D["Domain contracts\n(Pydantic v2)"]
        I["Ingestion service\n(single writer)"]
        P[("SQLCipher store, WAL\n+ internal change feed")]
        A["Application services (planned)"]
        H["HTTP: /health/* and /api/v1/auth/*, /identity,\n/realtime/tickets (implemented)\nother /api/v1/* (planned)"]
        W["WebSocket /api/v1/ws (planned;\nticket admission implemented)"]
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
| `app.py`, `runtime.py`, `__main__.py` | application factory, lifespan, runtime container, CLI (`serve`, `check-config`, `export-contracts`, `storage-*`, `auth-*`) | FastAPI, Uvicorn |
| `cli_auth.py` | `auth-status` (credential state, clients without credentials, what the next start will do) and `auth-reset --confirm` (revoke every client); run with the gateway stopped | auth, persistence |
| `cli_storage.py` | storage maintenance commands (status, backup, key rotation, retention, restore); run with the gateway stopped | persistence, security |
| `collector.py` | the right to keep the start-up objects of a dedicated process out of full garbage collections: one holder, released when it stops | observability |
| `lifecycle.py` | `ComponentRegistry` (readiness), `TaskSupervisor` (bounded, named, cancelled at shutdown) | asyncio |
| `observability.py` | JSON/text log formatters, redaction, correlation id, exception frames without messages | logging |
| `api/middleware.py` | correlation id, trusted host, request-size limit, security headers, access log, uniform error envelope | ASGI |
| `api/health.py`, `api/errors.py` | `/health/live`, `/health/ready`; error mapping | FastAPI |
| `api/security.py` | authentication of every `/api` path before routing, in-flight bound, the per-operation authorisation dependency, refusal of unknown and repeated query parameters, start-up route verification (deny by default; every operation must check its query last) | auth |
| `api/devices.py` | the thirteen device management and live telemetry operations; maps service refusals to stable error codes | devices, auth |
| `devices/service.py` | device registry operations, idempotency, revocation, connection requests, health, capability and compatibility views, readiness | persistence, gateway |
| `devices/discovery.py`, `devices/live.py`, `devices/features.py`, `devices/cursor.py` | bounded discovery candidates; the live tracker and freshness rule; the feature availability matrix; signed device-list cursors | gateway, ingestion (committed-record bus) |
| `persistence/devices.py` | device registry and idempotency records on the store's writer thread | persistence |
| `api/sessions.py` | the eight session history and annotation operations; maps service refusals to stable error codes | sessions, auth |
| `sessions/service.py` | session views and coverage, record, status, event, gap and annotation pages, annotation creation with idempotency, readiness | persistence, ingestion (writer) |
| `persistence/sessions.py` | the history queries (one snapshot per request, keyset pages) and the annotation transaction with its limits | persistence |
| `persistence/snapshots.py` | accounting of open read snapshots: refuses new ones when the store closes, interrupts running statements | - |
| `services/idempotency.py` | key and request digests, the replay window, per-scope locks and owned writes, shared by the device and session services | ingestion (writer) |
| `services/reads.py` | ownership of the database reads submitted to worker threads: a read is held until its worker has ended, whatever happens to its caller; used by the device and session services | - |
| `api/auth.py` | the eight authentication operations, browser protections (Origin, custom header, media type, Sec-Fetch-Site), the refresh cookie | auth |
| `auth/credentials.py`, `auth/policy.py`, `auth/ratelimit.py` | credential format, hashing and lifetimes; the operation-permission matrix, topics, resource access; token-bucket limits | - |
| `auth/repository.py`, `auth/service.py` | credential tables (encrypted store, or memory when storage is off), rollback anchor; issuance, rotation, revocation, tickets, enrolment codes, cleanup, readiness | persistence (store transaction, writer thread) |
| `auth/websocket.py` | WebSocket admission by ticket, connection limit, subscription and per-message authorisation (used by the stream when it is served) | auth |
| `ble/compatibility.py` | pure assessment of DEVICE_INFO and the GATT profile | reference client `protocol` |
| `ble/stream.py` | DATA stream adapter built from the reference client's reassembler and decoder | reference client |
| `ble/gate.py` | per-peer state machine and admission | compatibility, stream, mapping |
| `ble/mapping.py` | reference-client serial records → domain models | domain |
| `ble/reconnect.py` | bounded back-off policy | - |
| `model_d.py` | frozen Model D identity constants (read-only mirror; a test compares them with the firmware header) | - |
| `domain/*` | canonical record and application models | pydantic |
| `contracts/*` | planned OpenAPI and AsyncAPI documents, examples, generator | FastAPI (never mounted) |
| `security/keys.py` | key ring: DPAPI-protected 256-bit keys per purpose (`database`, `cursor`), rotation, fail-closed loading | Windows DPAPI (ctypes) |
| `security/paths.py` | storage location checks: absolute, local, not a link or junction, not inside a source checkout | - |
| `persistence/engine.py` | SQLCipher connections (raw key, encryption proof, pragmas) and SQLAlchemy engines | `sqlcipher3`, SQLAlchemy |
| `persistence/schema.py`, `migrations/`, `migrate.py` | tables, constraints, indexes; static Alembic revisions (`0001_initial`, `0002_authentication`, `0003_device_management`, `0004_session_history`, `0005_session_analytics`, `0006_consent_privacy`); forward-only upgrade | SQLAlchemy, Alembic |
| `api/privacy.py`, `contracts/privacy_models.py` | the five consent, privacy and retention operations | privacy, auth |
| `privacy/service.py` | the order of a change of consent (blocked in memory, stored by the writer, answered), withdrawals that could not be stored yet, the privacy summary, the retention setting, readiness | sessions, devices, persistence |
| `privacy/retention.py` | the scheduled retention job: bounded steps on the writer thread, rests, the clock check | persistence, ingestion (writer) |
| `domain/notices.py` | the notice in force for each purpose: its version and text, published as `contracts/catalogue/consent-notices.json` | - |
| `persistence/withdrawals.py` | withdrawals the database has not taken, kept in a file beside it until it has | `security/paths.py` |
| `persistence/consent.py`, `persistence/privacy.py`, `persistence/retention.py` | the consent rows, their audit and the in-memory register that enforcement asks; the counts of the summary; the setting and the expiry of whole sessions in steps | schema |
| `persistence/store.py`, `batches.py`, `identity.py`, `lock.py` | the store: fail-closed opening, atomic batches, record identity and conflicts, sessions and gaps, backups, rotation, retention, restore | engine, schema, security |
| `ingestion/` | bounded queue, batching, single writer thread, retries, loss accounting, committed-record bus, counters | persistence |
| `gateway/transport.py`, `gateway/bleak_adapter.py`, `gateway/service.py` | transport interface; bleak adapter (lazy import); device workers through `DeviceLink` into ingestion | ble, ingestion |
| `analytics/` | session analytics and trends: `rules.py` (shares, episodes, buckets as functions of values), `consent.py` (the stored consent as the authority that analytics ask; without the store, nobody has consented), `service.py` (the order of the decisions, one snapshot per answer through the session service) | sessions, persistence |
| `persistence/analytics.py` | the queries of both, on the hour counts and two indexes; no table of answers | schema |
| `sync/feed.py` | internal change-feed reader: signed, scoped, expiring cursors (no endpoint) | persistence |
| `services/telemetry.py` | opens and closes store, writer and feed with the application; truthful readiness | persistence, ingestion, sync |

Dependency direction is strictly inward. `domain` imports nothing from `ble`, `api` or `contracts`. `ble` imports
`domain` and the reference client. `api` and `contracts` import `domain`. A planned module may depend on
implemented ones, never the reverse.

### 1.2 Planned modules (next milestones)

| module | milestone | purpose |
|---|---|---|
| `transport/simulated.py` | simulator and frontend handoff | deterministic scenarios ([frontend-api-integration-matrix.md](frontend-api-integration-matrix.md) section 4) |
| `services/` (application) | application API | preferences, notifications |
| physical transport authorisation | a later milestone with physical verification | `PHYSICAL_COLLECTION_AUTHORISED` is a code constant (`False`), not a setting |
| synchronisation, export and deletion routes; `realtime/` | application API | serve the remaining published contracts |
| adversarial verification of `auth/` | security and adversarial verification | attack the implemented authentication ([backend-security-threat-model.md](backend-security-threat-model.md)) |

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
5. **CORS** only for exact configured origins (none by default), credentialed for those origins only;
6. **authentication** (`api/security.py`, 20 Dec 2026): every path under `/api` except four non-bearer
   operations (enrolment-code request and enrolment, which are public bootstrap operations, and refresh and logout,
   which take the refresh cookie; all four with the browser checks) needs a valid bearer access credential before routing (401, 503 while unavailable, 429 after repeated
   failures); at most 32 requests in flight under `/api`; WebSockets under `/api` other than the real-time path are
   closed with 4003. The route's own dependencies then check the operation's scope and rate limit (section 2.1) and refuse
   unknown and repeated query parameters ([application-api-contract.md](application-api-contract.md) section 2.2);
7. **access log**: method, route template, status and duration. A request that matches no route is logged as
   `(unmatched)`, because a raw path is client-controlled and may carry identifiers (this was changed during this
   work; mutant M35). Bodies, query strings and headers are never logged.

Request headers are limited to 16 KiB by the server (`h11_max_incomplete_event_size`).

### 2.1 Authentication and authorisation (implemented 20 Dec 2026)

ADR-B11 with its amendment is the decision; [frontend-authentication-integration.md](frontend-authentication-integration.md)
is the client procedure; [application-api-contract.md](application-api-contract.md) section 1.1 lists the operations.

| aspect | implementation |
|---|---|
| credentials | opaque `aur_<kind>_` + 256 bits from `secrets`; stored only as domain-separated SHA-256 digests; constant-time comparison |
| lifetimes | access 15 min (memory, monotonic clock); refresh 7 d idle, 30 d absolute (UTC; refused while the wall clock is more than 5 min behind the last issuance); ticket 30 s; enrolment code 5 min |
| state | memory: access credentials, tickets, enrolment codes, the active clients. Store: clients and refresh digests (`auth_clients`, `auth_refresh_tokens`, migration `0002_authentication`), changed only on the store's single writer thread, one transaction per change; a revision counter mirrored in `auth-anchor.json`. Storage off: an in-memory database with the same tables; a restart revokes every client. Store unavailable: authentication unavailable, no fallback |
| concurrency | one asyncio lock around every state change; each change runs shielded so a cancelled request cannot leave memory and store apart; revocation is applied in memory before the store (effective even if the store write fails) |
| revocation not recorded | an administrative revocation whose transaction fails stays pending: it is applied again inside every later credential transaction (refresh, enrolment, logout, cleanup) until one commits, and only then counted as recorded; readiness `revocation_pending` (not ready); the anchor is put one revision ahead (`hold_ahead`) so that a restart revokes every client, and the next transaction raises the stored revision to it. A transaction acknowledges only the pending revocations it carried; while another is outstanding (it failed after that transaction began), the transaction first writes the anchor above its own commit, so recording one never removes the protection of another, also when the process ends right after the commit. Readiness states the protection the anchor actually gives. A failed logout, reuse check or expiry changes nothing and answers 503 |
| restore and rollback | `storage-restore` revokes every client of the restored copy (`state_rollback`) and raises its revision in the transaction that prepares the copy, before the swap (telemetry untouched; the result reports `credential_clients_revoked`). A store revision older than the anchor revokes every client at start. A failed anchor write is retried with every later credential transaction (readiness `anchor_stale`, `auth-status` `anchor_behind`) |
| lifecycle | `start` resets memory and begins a new run (epoch); `stop(timeout)` refuses new operations (`stopping`, 503), waits for the running ones up to the shutdown deadline, records pending revocations, retries the anchor, clears memory and returns what did not finish; an operation that outlives its run changes nothing. The application stops the supervisor's tasks, then consent and privacy (25 Dec 2026, while the gateway still runs and can close its connections), then the session history, then device management (21 Dec 2026), then authentication, then telemetry, so the writer serves authentication until it has drained. One application object runs once; `serve` restarts by starting a new process |
| authorisation | `OPERATION_POLICIES`: 50 operations (14 planned and 36 served since 25 Dec 2026; 19 and 31 on 24 Dec 2026; 21 and 29 on 23 Dec 2026; 29 and 21 on 21 Dec 2026; 42 and 8 on 20 Dec 2026), each with authentication, scope, rate class and resource guards; `verify_routes` stops the start if a route has no entry, a planned entry, a different method or path, or lacks its dependency |
| bounds | 16 clients, 8 access credentials per client, 64 tickets, 4 enrolment codes; 8 192 refresh generations per client, every digest of a living family kept (reuse detected over its whole life; at most 16 x 8 192 = 131 072 digest rows in active families); an ended family keeps only its last digest; ended clients are deleted 7 days after they ended, and how many exist is bounded by the enrolment-code rate (3 per minute): at most about 30 262, so at most about 161 334 digest rows and 30 278 client rows in all (about 41 MiB written densely; the file keeps its largest size until a `VACUUM`); at most 16 pending revocations; rate-limit key tables bounded; a cleanup task every 60 s drops expired memory, marks clients past their lifetime expired and deletes clients 7 days after they ended, with their last digest |
| events | `auth.*` operational events with client identifiers, a non-secret code reference, reasons and counts only (section 5.1) |
| readiness | required component `authentication`; `state` volatile, persistent or anchor_stale (ready); revocation_pending, persistence_failed, storage_unavailable, credential_state_invalid, initializing, stopping or stopped (not ready). The wearable plays no part in it |

The OpenAPI UI and schema routes are off (`expose_api_docs=false`). The published contracts live in files
(`software/backend/contracts/`), not behind an endpoint.

### 2.2 Device management and live telemetry (implemented 21 Dec 2026)

ADR-B08 and ADR-B11 with their amendments of 21 Dec 2026 are the decisions;
[application-api-contract.md](application-api-contract.md) section 1.2 lists the operations and
[frontend-device-integration.md](frontend-device-integration.md) is the client procedure.

| aspect | implementation |
|---|---|
| transport | injected into `create_app` (dependency injection only; no setting selects one). Without a transport a scan answers `409 conflict` (`adapter_unavailable`) and a connection request `409 conflict` (`transport_unavailable`). A physical transport is refused at start (`PHYSICAL_COLLECTION_AUTHORISED = False`) |
| discovery | one scan at a time in a supervised task, bounded duration; at most 32 candidates, kept 120 s, only peers advertising the AURALIS name (others counted, never listed); a new scan invalidates earlier candidates; discovery never connects |
| registry | `devices` table with `display_name` and `revoked_at` (migration `0003_device_management`); at most 64 registered devices; registration of a candidate starts its connection through the gateway |
| idempotency | `idempotency_records` keyed by client, operation and the domain-separated SHA-256 digest of the `Idempotency-Key`, with a digest of the canonical request, the first status and the device identifier (no response body: a replay answers the first status with the current representation after the same access checks); 24 h lifetime, purged by a cleanup task; per-key lock against concurrent first requests, held until a submitted write has ended |
| revocation | `admin` scope; the gateway withdraws the device first (link closed, later connections refused), then `revoked_at` is written; a failed write answers 503 and leaves the device registered; revoked devices are restored as revoked at start. No registered device is reconnected automatically at start; the user requests a connection. A withdrawal that does not end in time is cancelled; the worker stays tracked until its task ends and the revocation is still recorded (logged with `withdrawn=false`) |
| restore and device trust | `storage-restore` writes a `device_trust_reset` marker into the restored copy; the first open after migration marks every unrevoked registration `reauthorisation_required_at`, deletes every idempotency record and records a storage event; marked devices are refused by connection requests and by the gateway until registered again (same `device_id`); `RegisteredDevice` and `DiscoveredCandidate` expose the mark as the derived, response-only `reauthorisation_required` (false when revoked; on candidates only for accessible registrations) |
| writes and cancellation | every registry write runs on the store's writer thread and is owned to its end: a cancelled request waits for its submitted write before the cancellation propagates, so locks and the in-flight count cover it |
| connection requests | `202` with `accepted` and, when the attempt was not started, a reason (`busy`, `reconnect_scheduled`, `cooldown`); 5 s cooldown per device; the gateway's device limit refuses with `409 conflict` |
| live values | a tracker subscribed to the committed-record bus keeps the latest inference and status per device with the run, the monotonic receipt instant stamped in the transport callback (carried in memory with the record, never stored) and the boot; freshness is computed at read time (current, stale or unavailable; backend-data-contracts.md section 6) from one observation point taken after the views' store reads; a tracker that falls behind marks values stale |
| concurrency | registry writes on the store's single writer thread; reads in worker threads; each view is assembled from one consistent snapshot of gateway state, identity and live report |
| access | every operation applies `ResourceAccess`; an inaccessible device is answered as missing; origins filter live values |
| readiness | component `device_management`: `disabled` without storage, `not_ready` while stopping or with the store unavailable, otherwise `ready` (`no_transport` or `ready`); `/health/ready` reports `application_api` `partial` |
| reads | one worker-thread function per read (`services/reads.py`). A cancelled request ends at once; its read stays accounted for until its worker has ended, its failure is counted and logged (`device.persistence_failed`, operation `cancelled`), and a read that has not started never runs. Reads of different requests stay independent |
| lifecycle | started after authentication; stopped after the supervisor's tasks and before authentication: new operations answer 503, running ones drain, scans stop, the gateway admits no device once its stop began, connections close within the shutdown deadline; requests that only read, and reads whose request is gone, are waited for last, in what is left of the same deadline, so a read that hangs takes no time from the gateway; unfinished operations, scans and workers that had to be cancelled are reported (`device_operations`, `device_discovery`, `gateway`, and `device_reads` for a read whose request is gone) |

### 2.3 Session history and annotations (implemented 23 Dec 2026)

ADR-B08 and ADR-B11 with their amendments of 23 Dec 2026 are the decisions;
[application-api-contract.md](application-api-contract.md) section 1.3 lists the operations and
[frontend-session-integration.md](frontend-session-integration.md) is the client procedure.

| aspect | implementation |
|---|---|
| session | one device boot, created, extended and closed only by ingestion; the history operations never change one |
| reads | one worker-thread function per request: access decision, cursor epoch and page come from one database snapshot; the page is validated against its contract model and serialised on the same thread, so neither holds the event loop |
| access | the session's device **and** origin are decided before the cursor, the filters or a record is read; a refusal answers like an unknown session and is logged as `session.access_denied` with the operation, client and status only. `list_sessions` filters in SQL before ordering and limiting |
| pages | keyset on (order key, row id), `limit + 1` rows read, at most 500 returned; cursors bound to client, device and origin access, operation, session, filters and store epoch |
| coverage | totals kept on the session row by the ingestion transaction (windows by state, reported misses, unobserved time, first and last window), so listing sessions reads no record |
| annotations | written once, on the store's writer thread between ingestion batches, with the idempotency record in the same transaction; never changed; deleted with their session. The text is encrypted with the rest of the database and never logged |
| cancelled reads | Python cannot stop a thread, so a cancelled request ends at once while the read it submitted runs to its end. The service accounts for the worker, not for the caller; an exception of such a read is logged (`session.persistence_failed`, operation `cancelled`), and a read that has not started never runs. Reads of different requests stay independent |
| cancelled writes | a submitted annotation write is owned to its end, as in section 2.2. If a client loses the response it does not know the outcome; repeating the request with the same key yields the one annotation |
| annotation limits | 1 000 per session (rows counted in the transaction) and 64 MiB charged for all of them (table `annotation_usage`, kept by triggers on annotations and their idempotency records, so that every deletion path credits it); both refuse with 409 and roll back |
| telemetry first | an annotation is refused (503, not retryable) while a last 1/32 of the database size or of the free space (64 MiB by default) remains, which only ingestion may use; at most one annotation is queued for the writer thread. Reads and replays continue |
| readiness | component `session_history` (never required): `disabled` without storage, `not_ready` while stopping or with the store unavailable, otherwise `ready` |
| lifecycle | new operations are refused once the stop began (503) and running ones drain within the shutdown deadline, before the writer stops; a request that did not finish is reported as `session_operations`, a read whose request is gone as `session_reads`. The store is not closed under a read (section 3) |

## 3. Lifecycle

- **Start-up:** settings are validated before the app is built, and an invalid configuration exits with code 2
  and names the fields. The registry records every component. Implemented ones become `ready`; each planned
  component is registered as `not_implemented` with its milestone and is never reported ready. `/health/ready`
  returns 200 only when every *required* component is ready.
- **Storage (when enabled).** Start-up opens the store (key ring, encryption proof, migration, integrity checks)
  and starts the writer; a failure is logged with its stable code and leaves `persistence` `not_ready` with the
  sub-state (`unavailable`, `recovery_required`); the process keeps serving health. Shutdown commits what is
  queued, writes carried loss evidence, stops the writer and closes the store (final WAL checkpoint, clean-shutdown
  mark), all within `shutdown_timeout_s`: the ingestion stop never waits for queue space, the batch being collected
  is committed at once instead of waiting out the flush interval, and past the deadline it fails what is queued and
  the batch in progress. Every envelope taken off the queue belongs to that batch until its future completes
  (collection, carried evidence first, retries, the write): an interruption reports the records whose write was with
  the writer as possibly stored (outcome unknown) and all others as not stored, never as committed. A cancellation
  of the consumer, by the deadline or otherwise, makes the stop unclean. A write that is
  still running cannot be cancelled (Python cannot interrupt a thread): the writer is a daemon thread, the store is
  then **not** closed under it (`storage.close_deferred`), the process still exits, and the next start records the
  unclean shutdown. Carried loss evidence is not written after the deadline (the writer is busy) or after the
  ingestion consumer ended with a defect (counts derived from its state are not trusted): its size is logged
  (`persist.carry_discarded`) and the store records each connection still open as interrupted, count unknown.
  The same holds for reads. Once the services have drained and the writer has stopped, the store refuses new read
  snapshots, interrupts the statements of those still open and waits at most 1 s (or `shutdown_timeout_s` if shorter)
  for them to end. If one is left, the store stays open (`storage.close_deferred`, `reason=readers_active`) and
  `persistence` is reported as unfinished; closing the store under a reader is refused in the store itself. This
  is the second line of defence: the device and the session service each account for their own reads and name the ones
  they could not wait for (`device_reads`, `session_reads`).
  A part that does not stop cleanly is listed in `app.stopped` and yields exit status 1. The wearable's state never affects backend
  health.
- **Garbage collection** (`collector.py`). A full collection of CPython's cyclic collector stops all threads while it
  visits every tracked object; most of them are modules, models and routes (longest pause measured with them: 55 to
  190 ms; without them: 3 ms). `gc.freeze` exempts what exists, but for the whole interpreter. Therefore:
  - `create_app` leaves the collector alone. Any number of its applications can run in one process, also overlapping.
  - `serve` runs in a process of its own and passes `dedicated_process=True`; so do the demonstrations and the
    benchmarks, and a benchmark stops if the objects are not frozen. When the application has started, it runs one full collection
    and freezes what is left; when it has stopped, normally, by an exception or by cancellation, it releases that.
    A start that fails freezes nothing.
  - One application at a time can hold this. A second one, objects frozen by somebody else, or automatic collection being
    switched off make the claim fail: nothing is changed, the application runs without the optimisation, and
    `collector.startup_objects` logs the reason as a warning. Success is logged with `outcome` `permanent`.
  - The automatic collection and its thresholds are never changed; objects created later are collected as usual.
  - Costs and limits: a cycle that existed at the claim and is dropped later stays in memory until the application stops.
    Python does not tell whose the frozen objects are. If somebody freezes more meanwhile, their number is higher at the
    end; then nothing is released (`collector.release_withheld`). A freeze that is outweighed by freed objects is not
    noticed, so other code in a dedicated process must not freeze or unfreeze.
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

  A stop requested before the server listens is reported as 3, not 0. The `storage-*` commands exit 0 on success,
  1 on a storage failure (stable code on standard error) and 2 on invalid configuration. `tests/test_serve_process.py` runs the real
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
| `storage_enabled` | `false` | opens the encrypted store at start-up; nothing is written to disk unless enabled |
| `storage_dir` | `%LOCALAPPDATA%\AURALIS\backend` | absolute, local, not a link or junction, not inside a source checkout |
| `storage_max_database_bytes`, `storage_min_free_bytes` | 2 GiB, 512 MiB | writes stop beyond either (`database_size_limit`, `disk_space_low`); the size counts the database with its WAL and journal files, not backups (section 6.6) |
| `storage_backup_count` | 3 | 1-20 encrypted backups kept |
| `ingest_queue_capacity`, `ingest_batch_max_records`, `ingest_flush_interval_ms` | 1024, 64, 250 | bounded queue; a batch closes at the record count or the interval |

No secret is a setting, so `check-config` prints the whole configuration. Storage keys never pass through
configuration, the environment or the command line: they are generated in the key ring and protected by DPAPI. The former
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
  M27). Since 20 Dec 2026 also `ticket`, `enrolment_code`, `bearer` and `label` (client labels are user text), and
  any string value containing an application credential (`aur_at_`, `aur_rt_`, `aur_wt_`, `aur_ec_` prefix) has the
  credential replaced whatever its field name (mutants M170, M171).
- **Exceptions:** only the exception type and up to 20 frames as `file.py:line function`. No message, no source
  line, no directory. This prevents leaking values from the message or the user's home path; a defect of this kind
  was found and fixed during this work (mutant M28).
- **Levels:** `INFO` lifecycle and requests; `WARNING` rejected requests, compatibility rejections,
  faults and gaps; `ERROR` unhandled exceptions and task failures. `DEBUG` adds nothing sensitive.
- **Retention and rotation:** the backend writes to standard error and does not manage files. When a file sink is
  added, it will rotate at 10 MiB × 5 files and keep at most 14 days (provisional). Logs are covered by the
  deletion request (section 6.8) only through that retention window. Recorded as a limitation. `logs_days` of the retention
  setting (25 Dec 2026) is stored for such a sink and has no effect until there is one: how long standard error is kept is
  decided by whoever starts the backend.

Events defined in `OperationalEvent`. The gateway, ingestion, store and feed now log the events marked *yes*.
The per-record gate outcomes (protocol errors, rejected records, sequence gaps, pre-admission overflow) are
counted by the gateway rather than logged one by one, so a misbehaving device cannot flood the log; those names
stay reserved.

| event | emitted now | event | emitted now |
|---|---|---|---|
| `app.starting`, `app.started`, `app.stopping`, `app.stopped`, `app.exit` | yes | `ble.connection_attempt`, `ble.compatibility_assessed`, `ble.compatibility_rejected` | yes |
| `http.request`, `http.rejected` | yes | `ble.session_streaming`, `ble.session_faulted`, `ble.disconnected`, `ble.reconnect_scheduled`, `ble.reconnect_abandoned`, `ble.callback_overflow` | yes |
| `app.unhandled_exception` | yes | `gateway.started`, `gateway.stopped`, `queue.saturated`, `persist.failed`, `persist.recovered`, `persist.carry_discarded` | yes |
| `task.failed`, `task.cancelled_at_shutdown` | yes | `storage.opened`, `storage.open_failed`, `storage.recovery_required`, `storage.unclean_shutdown`, `storage.closed`, `storage.close_deferred`, `storage.backup_written`, `storage.key_rotated`, `sync.cursor_refused` | yes |
| `ble.device_discovered` | reserved (discovery is not authorised) | `ble.protocol_error`, `ble.record_rejected`, `ble.sequence_gap`, `ble.pre_admission_overflow` | reserved (counted) |
| `auth.ready`, `auth.unavailable`, `auth.stopped`, `auth.enrolment_code_issued`, `auth.client_enrolled`, `auth.session_refreshed`, `auth.refresh_reuse_detected`, `auth.client_revoked` | yes (20 Dec 2026) | `auth.denied`, `auth.rate_limited`, `auth.ticket_issued`, `auth.ticket_consumed`, `auth.ticket_refused`, `auth.state_rollback_detected`, `auth.persistence_failed`, `auth.anchor_write_failed`, `auth.revocation_pending`, `auth.cleanup`, `auth.overloaded` | yes (20 Dec 2026; ticket and refresh events at DEBUG; `auth.revocation_pending` added with the review corrections) |
| `collector.startup_objects`, `collector.release_withheld` | yes (24 Dec 2026; only with `dedicated_process`) | | |

Further planned event names (added to the enumeration when implemented): `ws.slow_consumer`,
`sim.run_started`, `sim.run_stopped`.

### 5.2 Metrics (partly implemented, internal)

**Implemented (internal, not exposed):** bounded in-process counters with fixed names: ingestion
(`envelopes_received`, `records_committed`, `records_duplicate`, `records_conflict`, `records_lost`,
`gaps_lost`, `batch_retries`, `queue_saturation`, `storage_errors`, `loss_attribution_reduced`, ...), gateway
(`connect_attempts`, `connections_compatible`, `connections_incompatible`, `stale_callbacks`, `callback_overflows`,
`callbacks_after_close`,
`records_rejected` and one counter per rejection reason, ...), a commit-latency window (count, p50, p95, max)
and queue depth. Names never carry device or user identifiers. The store also keeps durable totals (`records_persisted`,
`records_duplicate`, `records_conflict`, `gaps_persisted`, `origin_violations`, `late_records`, `recoveries`).
They are read by tests, the demonstration and the benchmark; no endpoint serves them.

**Planned:** counters and gauges exposed only to an authenticated `admin` scope as JSON (no Prometheus server; no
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

## 6. Persistence (implemented, operational-internal; parts planned)

**SQLCipher 4 (encrypted SQLite) in WAL mode**, accessed through **SQLAlchemy 2 Core** with every write on one
dedicated thread, schema changes only through **Alembic** (ADR-B07 and its amendment of 18 Dec 2026). WAL by itself
encrypts nothing; here every page of the database and of its WAL is encrypted and authenticated by SQLCipher with a
256-bit key from the DPAPI-protected key ring, temporary storage is in memory, and backups are encrypted with the
key recorded in their manifest. Keys never appear in source, configuration, the environment, arguments, logs,
exceptions or the database. Storage is off unless `storage_enabled` is set. Development and verification use
synthetic and simulated data only. Threats and residual risks:
[backend-security-threat-model.md](backend-security-threat-model.md) section 3.1.

| part | state (18 Dec 2026) |
|---|---|
| devices (registry fields and idempotency records since 21 Dec 2026), boot history, recording sessions (one per boot), connections, records, gaps, change log, ingestion batch markers, counters, consumer checkpoints, deletion audit, storage events and metadata | implemented |
| record identity, conflicts, late records (6.2) | implemented as designed; one `records` table holds every record type |
| one writer, atomic batches, crash recovery, integrity checks (6.4) | implemented |
| migrations (6.5) | implemented: one static revision `0001_initial` |
| retention (6.6) | implemented: the stored limit of the user, applied by an hourly job (25 Dec 2026), and the explicit command `storage-retention --older-than-days N` |
| deletion (6.8) | implemented in the store (`delete_sessions`, reasons `retention`, `deletion_request`); no deletion endpoint yet |
| backup and restore (6.9) | implemented (encrypted, verified, offline restore) |
| user annotations | implemented (23 Dec 2026, migration `0004_session_history`) |
| session analytics and trends | implemented without stored answers (24 Dec 2026; windows counted by the hour and two indexes, migration `0005_session_analytics`; section 6.3) |
| consent records, their audit and the retention setting | implemented (25 Dec 2026, migration `0006_consent_privacy`; section 6.12) |
| export jobs and deletion requests (entities in 6.1), exports (6.7) | planned (application API milestone) |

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
    RECORDING_SESSION ||--o{ USER_ANNOTATION : "annotated by"
    CONNECTION ||--o{ COMPATIBILITY_REPORT : "assessed by"
    CHANGE_LOG }o--|| RECORDING_SESSION : "orders changes of"
    CONSENT_RECORD }o--|| LOCAL_IDENTITY : "given by"
    EXPORT_JOB }o--|| LOCAL_IDENTITY : "requested by"
    DELETION_REQUEST }o--|| LOCAL_IDENTITY : "requested by"
```

Implemented tables: `devices`, `boots` (boot history with generation and sequence floors), `recording_sessions`,
`connections` (with the compatibility verdict and termination cause), `records`, `gaps`, `change_log`,
`ingest_batches`, `ingest_counters`, `sync_checkpoints`, `deletion_audit`, `storage_events`, `storage_metadata`, the credential tables (20 Dec 2026), `idempotency_records` (21 Dec 2026), `user_annotations` and `annotation_usage` (23 Dec 2026), `window_hours` (24 Dec 2026), `consent_records`, `privacy_events` and `retention_settings` (25 Dec 2026).
Foreign keys are enforced on every connection. The local identity is the constant subject of the consent records, not a
table. The planned entities above (export and deletion requests) are not created yet.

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
| annotation, export, deletion | client `Idempotency-Key` (24 h window), stored with a request digest | - |
| consent, retention setting | none: they are states, one row for each purpose and one for the setting; repeating a change writes nothing (corrected 25 Dec 2026: an `Idempotency-Key` had been planned here and never in the contract) | - |

The key is **not** a unique constraint on its own. A record whose key exists with identical canonical content is a
re-delivery: nothing is inserted and `records_duplicate_total` is incremented. A record whose key exists with
**different content** is inserted as well, marked as a conflict and surfaced as an integrity incident; nothing is
overwritten or dropped. The boot history the gate uses to detect a reused `boot_id` is stored per device and
restored at start-up.

*Implemented as stated.* The uniqueness constraint is (`device`, `record_key`, `content_digest`), so a second
content under one key is stored as a conflict row that names the original; the canonical content excludes
provenance and the gateway-derived time bounds (`persistence/identity.py`). A record that arrives after its
session was closed is kept and counted (`late_records`). A record whose origin does not match its transport or its
session is refused and counted (`origin_violations`); origins are never promoted.

### 6.3 Indexed query patterns

`(recording_session_id, device_seq)` for history pages; `(device_id, started_at)` for session lists;
`(change_seq)` for the sync feed; `(origin, started_at)` so that simulated and synthetic data are never scanned
with live data; `(recording_session_id, kind)` for gaps. Pagination is by keyset, never by offset.
*Implemented (23 Dec 2026)*, checked against the query plans in `test_session_persistence.py`: sessions by (origin,
first receipt) or (device, first receipt); inference windows and events by (session, type, sequence); inference windows
of one state by (session, state, sequence); status records by (session, unwrapped device time); gaps, annotations and
connections by session. No history page sorts or scans beyond its session. One exception: `kind` on events is evaluated
on the events of the session (it is read from the stored payload), so a rare kind reads the session's remaining events.

*Session analytics (24 Dec 2026)* store no answer. Revision `0005_session_analytics` adds to the encrypted database:

- `window_hours`, one row for each session and UTC hour of receipt with the number of valid, withheld, not ready and
  positive windows. A trigger counts a window in the statement that stores it, so both are committed or neither; a
  conflicting re-delivery is not counted; records never change; a session is only deleted whole, and its hours go with
  it. The migration counts the windows already stored. A backup contains the table, a restore brings it back.
- two partial indexes on `records`: the windows of a session by conflict, state, smoothed alert and receipt time, and the
  reason bits of the withheld windows.

*Why a table.* The first version counted a trend in the index alone, without further state. It had to visit the entry of
every window, half a million for 30 days, in more pages than the cache of a connection holds, and missed the approved limit
of 150 ms for a route. A smaller index would still have taken about 100 ms for the same count on an idle computer, growing
with every window. The sums of the hours take a few milliseconds, and their cost follows the hours of the range.

A trend is one statement over the hours, and a second one for the cut ends of its range (at most two parts, each inside one
hour), counted in the index for the sessions that have a window in that hour. A summary runs a fixed number of statements
and one more for every 500 windows at the ends of its episodes. These look-ups search by sequence number; the index of the
trends does not contain it, and a look-up through it would visit every valid window of the session. The episodes are built and
written after the snapshot has ended, 100 at a time with a pause of 0.5 ms: Python runs one thread at a time, and a worker that
computes without a break delays every other thread by up to 5 ms each time that one continues. Checked against the query plans in
`test_analytics_persistence.py`; the cost for ingestion and storage is in the
[test record](test-evidence/session-analytics-trends-test-record.md).

### 6.4 Transactions, concurrency, crash recovery

- **One writer**: a single ingestion task owns the write connection and commits in batches of at most 64 records
  or 250 ms, whichever comes first. Readers use separate connections, which WAL permits concurrently.
- **Each batch is one transaction**: records, gaps and `change_log` rows commit together, so the sync feed never
  names a record that is not durable.
- `PRAGMA journal_mode=WAL`, `synchronous=FULL` (durability over throughput at about 0.2 records/s),
  `foreign_keys=ON`, `busy_timeout=5000`.
- **Crash recovery** is SQLite's WAL replay. On start-up the store runs `quick_check`, `foreign_key_check` and
  SQLCipher's `cipher_integrity_check` (every page's authentication code); a failure puts `persistence` into `not_ready`
  (`recovery_required`) and the file is never repaired automatically. An unclean previous stop is detected: open
  connections are closed with `gateway_unclean_shutdown`, each with a `gateway_interrupted` gap (below), and active
  sessions become `idle`.
- `PRAGMA journal_size_limit` (16 MiB): the WAL is truncated to at most this size after a checkpoint. Without it,
  a WAL that grew while a reader held a snapshot (measured: 42 MB) kept its size until the database closed.
- **Idempotent retries (implemented):** each batch carries a `batch_id` stored in the same transaction, so a retry
  after a commit whose result was lost changes nothing. A failing batch is retried 3 times with back-off; storage
  then becomes `degraded`, records that cannot be stored are counted as lost, and a `gateway_ingestion_loss` gap is
  written when storage accepts writes again. *Bounded carry (implemented):* however long storage refuses writes,
  what is carried per (device, origin) is bounded: at most 256 exact loss counts per (boot, generation,
  connection), then per (boot, generation) with the connection not distinguished, then one count with the boot not
  retained; counts stay exact and each coarser gap says so (`loss_attribution_reduced` counts the records concerned).
  Gaps and connection events beyond 1024 are dropped, counted, and recorded as one loss gap of unknown count.
  Evidence is never merged across devices, origins, boots or sessions. The recovery batch is built once and re-sent
  unchanged with the same `batch_id` until it commits, so repeated recovery attempts neither grow memory nor store a
  loss twice; the reported carried loss covers both that batch and what was carried since. Crash boundaries are tested by killing a real writer process inside a
  transaction (`test_persistence_crash.py`): every acknowledged batch survives, the batch in flight leaves no trace.
- Records lost between receipt and commit during a crash are not recoverable from the device (it does not buffer).
  *Implemented:* the loss is made visible in two durable steps, without inventing records, times or counts.
  (1) At the next start, every connection still open gets a `gateway_interrupted` gap: records received after the
  last commit **may** be lost (possible, not confirmed; `records_missing` null). A clean shutdown that still finds an
  open connection (drain timed out) and a restore of a backup taken while a connection was open do the same; an
  unclean stop without open connections records only the storage event. (2) When the same boot reconnects, its
  SESSION_START gives the next sequence numbers and the device's missed counts; sequence numbers sent, not reported
  missed and absent from storage become an `inference_sequence_gap` or `event_sequence_gap` with the exact count.
  Only the range above what is already accounted for is examined: the larger of the highest stored sequence and the
  boot generation's persisted sequence floor (every record the gateway saw, stored or recorded as an ingestion loss,
  and every earlier SESSION_START). An earlier SESSION_START of the generation is a boundary even when no record of
  the type has been stored since (a floor of zero then means the device had produced none); on a first observation
  of a boot, or after a connection that ended before its SESSION_START, there is no boundary and nothing is
  counted. Repeated reconnections, gateway restarts and earlier ingestion losses are
  therefore never counted twice. Positions (`first_missing_seq`, `last_missing_seq`) are recorded only when exact
  (the device reported nothing missed); a record restated later inside that range (a snapshot of the last window)
  leaves the detection-time gap unchanged, and its exact range lets a consumer reconcile. A
  device reboot or no reconnection leaves (1) as the evidence; records without sequence numbers (status,
  diagnostics) can only be covered by (1). The crash matrix is in the
  [test record](test-evidence/gateway-persistence-test-record.md).

### 6.5 Migrations

Alembic, with one linear history and no automatic downgrade on user data. Each migration is tested
forward-only on a copy of a fixture database. Before migrating, the service writes a backup (section 6.9).
`schema_version` is checked at start-up, and an unknown newer version refuses to start. *Implemented:* revision
`0001_initial`, `0002_authentication` (20 Dec 2026: the two credential tables, additive) and `0003_device_management` (21 Dec 2026: three nullable device columns, the last being the reauthorisation marker added on 22 Dec 2026 before the revision was released, and the idempotency table, additive)
and `0004_session_history` (23 Dec 2026: the annotation table, the storage account of the annotations with its triggers, the coverage totals of a session filled in from the rows
already stored, a deletion-audit count and four indexes, additive) and `0005_session_analytics` (24 Dec 2026: the table `window_hours`, filled from the records already stored and kept by a trigger, and two indexes on `records`) are static (not
autogenerated at run time); migrations run only through the store's own encrypted
connection, never offline; a failing revision is rolled back as a whole; a database with tables but no revision
is refused (`schema_unversioned`); downgrade is refused.

### 6.6 Growth and retention

Measured record sizes are not yet available. The estimate is one inference window every 5 s, roughly 0.5 KB with
indexes, so about 8.6 MB per 24 h of wear (17 280 windows), plus about 1 status record per minute. Retention
defaults to keeping everything until the user sets a limit (`RetentionSettings`). Enforcement deletes whole
recording sessions older than the limit, in a background task at most once per hour. The estimate must be replaced
by the measurement in the verification matrix. *Implemented:* retention is the explicit command
`storage-retention --older-than-days N`; it deletes whole recording sessions whose last record is older than the
limit and that have no open connection; boot history is kept. **Measured (synthetic benchmark, 19 Dec 2026):**
about 4.4 MB of database per device-hour of the as-built firmware's record mix (inference every 5 s, status every
10 s, link diagnostics every 30 s, an event every 5 min), i.e. about 105 MB per 24 h of wear. This is about 12
times the estimate above, which is superseded: every record stores its canonical JSON payload, provenance, indexes
and a change-log row. At that rate the default 2 GiB limit holds about 20 device-days, so a retention limit must be
set for continuous use ([test record](test-evidence/gateway-persistence-test-record.md)).

*Capacity (implemented).* The size limit counts the live database: the database file and its WAL, shared-memory
and rollback-journal files. Backups, the key ring and databases set aside by a restore are outside it and are bounded separately (backup
count; one replaced file per restore, removed by hand). Before every batch the store checks the limit and the free
disk space; a refused batch is counted as lost and becomes a `gateway_ingestion_loss` gap once writes are possible
again (after retention or freed space). A disk that fills during a write fails the transaction as a whole (nothing
partial is stored) and is handled the same way. No data is ever deleted automatically to make room: retention deletes only
what is older than the limit the user set, whatever space is left. Deletion and retention leave tombstones in the change log, so a consumer sees what was removed.
`storage-status` reports the headroom (`capacity`: database bytes and limit, free disk space and minimum, and the
backups' size); there is no early warning in readiness before the limit is reached (a recorded limitation).

*Scheduled retention (implemented 25 Dec 2026, `privacy/retention.py`).* `PUT /api/v1/privacy/retention` stores the limit.
One supervised task applies it a minute after the start and then every hour; no operation starts a run, and there are
never two at once.

- **What expires.** A whole session, when its last record was received longer ago than the limit (UTC) and no connection
  records into it. A session whose device could still continue the boot expires as well: should it continue, a new
  session begins.
- **Steps.** Deleting a day of records takes seconds, and there is one writer. A session is therefore first *marked*, in
  one small transaction with its tombstone, the feed floor and the deletion audit. From then on no read returns it or
  anything of it. Its rows are erased in transactions of at most 250 rows, each followed by a rest of twice its duration,
  so that ingestion goes on in between. An interrupted erasure continues at the next run, whatever the setting is by then.
- **A changed setting.** The limit is read in the transaction that marks. A limit that was extended or removed is
  therefore respected from the next session on, also in the middle of a run. A shorter one applies from the next step or run on.
- **Clock.** Deletion cannot be undone, so a run ends when the UTC clock moved by more than 5 minutes against the
  monotonic clock since the last look, and the next one starts an hour later. A clock that was already wrong when the
  application started is not recognised.
- **Full or degraded store.** The job runs as long as the store is open, also when it accepts no more records. It is never
  started by that.
- **What stays.** The registration, the boot history, connection metadata and gaps without a session, the counts in the
  deletion audit, and everything that backups hold until they are replaced. Freed pages are overwritten
  (`secure_delete`) and used again; the file does not shrink. This is not a claim of forensic erasure: file systems and
  SSDs keep copies that the application cannot reach.
- **The command** `storage-retention --older-than-days N` is independent of the setting: an operator's one-off, with the
  gateway stopped, which deletes in one transaction and then compacts the file. It neither reads nor changes the setting.
- **Restore.** The restored copy starts without a limit (section 6.9).
- **Index.** Every deleted record is looked up as the origin of conflicts. Revision 0006 adds the index for it: without it,
  one record of a store of 527 000 took 6.8 s, so that `storage-retention` on such a store took hours (corrected defect).

### 6.7 Integrity and export consistency

Every row stores `origin`. Queries and exports filter by origin explicitly, and an export never mixes `simulated`
or `device_synthetic` with `device_live` unless the request names each origin. An export reads from one SQLite read
transaction (a consistent snapshot) and writes a manifest with counts, gaps, origin, model identity and a SHA-256
of each file.

### 6.8 Deletion semantics

A deletion request removes the named sessions, or all of them, with their records, gaps, annotations and exports in
one transaction, then runs `VACUUM` so freed pages do not keep the data. A deletion audit row keeps only the request
id, the scope, counts and time. Backups made before the deletion still contain the data until they expire, and the
user is told so. *Implemented (23 Dec 2026):* the annotations of a deleted session are deleted in the same transaction
and counted in the deletion audit; an idempotency record that names one keeps only its identifier until it expires. Operational logs contain no physiological values (section 5.1).

### 6.9 Backup and restore

*Implemented.* `sqlcipher_export` writes an encrypted copy (same key) into `backups/` before each migration and on
request (`storage-backup`); the copy is verified (integrity and schema revision) before it is renamed into place,
and a manifest records its SHA-256, key id and schema revision. The newest `storage_backup_count` (3) are kept;
retired keys are kept while a backup needs them. Restore (`storage-restore --backup NAME`) is offline: it accepts
only names the store writes, checks the manifest and the digest, re-encrypts the copy with the active key, gives
it a new cursor epoch (issued cursors expire), and keeps the replaced database. A database that is missing while
backups exist is never recreated (`database_missing`).
*Restore sequence (implemented).* A database and its journal files cannot be swapped in one atomic step, so the swap
is recorded and repeatable: (1) the verified copy is prepared as `gateway.db.restoring`; (2) a new directory
`replaced/<UTC time to the microsecond>` is created exclusively (a second restore in the same instant gets `-2`,
`-3`, ...: a displaced database is never overwritten) and `restore-intent.json` records it, atomically, before any
file moves; (3) the database, then each journal file, moves into that directory under its own name, never over an
existing file (`restore_conflict` otherwise); (4) the copy is installed and the intent record removed. While the
record exists the store refuses to open (`restore_incomplete`) and `storage-status` reports the interrupted
restore. Repeating the restore after an interruption at any step reuses the recorded directory, so a displaced
database stays with its write-ahead log (which may hold its newest committed records) and no old journal file is
ever paired with the restored database. Displaced groups are never deleted automatically.
Sessions and annotations come back as they were in the backup, with the same identifiers; annotations added after the
backup are only in the displaced database. Cursors and idempotency records of before the restore no longer apply.
*Interruptions (implemented):* a backup needs free space for a full copy plus the free-space margin, or nothing is
written (`disk_space_low`). It is written as `*.partial`, verified, renamed, and its manifest is written the same way,
so a crash or a full disk leaves either a complete pair or leftovers that are never listed, pruned as backups or
restored. The next backup removes `*.partial` files (storage event `backup_partial_removed`); `storage-status` lists
any other incomplete files (`incomplete_backups`) for removal by hand. A failure while writing gives `backup_failed`
and leaves the database unchanged. A migration whose backup cannot be written is not applied (storage `unavailable`).
Backups keep deleted data until they are rotated out.
*Consent and retention after a restore (implemented 25 Dec 2026):* the first open of the restored copy ends every grant
(`not_asked` with a time) and removes the limit `records_days`, in the transaction that also withdraws device trust. The
copy may be older than a withdrawal, or hold a limit that the user has extended since; consent can be given again, and a
deletion cannot be undone. A withdrawal in the copy stays. The same happens when a database was put in place by hand and
the credential anchor shows it, or when there is no anchor. A copy put in place by hand whose credential state is the
current one cannot be recognised. `storage-restore` names the consents to renew (`consents_to_renew`).

### 6.10 Access isolation and separation of origins

P4 has **one local identity** (the person whose computer runs the gateway), which may enrol several application
clients (browsers). Scopes (`read`, `write`, `export`, `admin`) separate what a client may do, not whose data it
sees; every principal's `ResourceAccess` covers every device and origin in P4. Multi-user isolation (per-user row ownership) is a
product evolution item (section 9) and would come with the server database change below. Simulated data lives in
the same file but under a separate `origin` that every query names. The simulator profile can also use a separate
database file (`auralis-sim.db`).

### 6.11 SQLite limits and migration path

SQLite has a single writer, a file-level lock and no network access. That fits one gateway and a few local readers,
and does not fit several gateways writing to one store, multi-user hosting or remote access. The migration path is
PostgreSQL through the same SQLAlchemy models and Alembic history (SQLite-specific `ON CONFLICT` and `PRAGMA` code
kept in one dialect module), with a one-time export/import using the export format. This is not needed for P4 and
not planned.

### 6.12 Consent (implemented 25 Dec 2026)

Three tables: `consent_records` (subject `local_user` and purpose as key; status, version of the notice, time, revision),
`privacy_events` (the audit) and `retention_settings` (one row). They reference no client, device or session, and none is
referenced from there. They hold no name, address, credential or physiological value.

- **Audit.** One row for each actual change of a consent or of the retention setting, in the transaction that makes it:
  time, topic, change and the version or the days. It answers what the user had agreed to at a given time. The newest 250
  rows of each topic are kept. It survives restarts and is in backups; a restored copy continues its own.
- **Register.** What was committed last is also held in memory, published by the writer thread directly after the commit.
  Whoever has to decide asks it without waiting for the database. It never says "permitted" for a state it does not know.
- **Revision.** Every change raises the revision of its purpose. Work remembers the revision of the grant it began under
  and goes on only while that one is in force, so a withdrawal cannot be bridged by agreeing again. The revision is taken
  when an operation is admitted (`ConsentRegister.admit`), before its first wait: a note, a registration with a connection
  and a connection request never use a consent that was given while they waited. A worker of the gateway keeps the revision
  its device was admitted under, and opens no connection under another.
- **Recording.** The gateway admits no device without the consent. Every batch of records and every note asks inside its
  own transaction, both the row and the register, and compares the revision it was admitted under
  (`permitted_storage_grant`).
- **The boundary of a withdrawal** is the moment it begins in memory. A transaction on the writer thread that has asked
  before that moment is completed, and it commits before the withdrawal is stored or fails, so before anybody is told of
  either. A transaction that asks afterwards stores nothing. That holds for first attempts, repetitions after an error,
  the batch that carries evidence of losses, ends of connections, gaps and notes, and it holds whether the withdrawal
  is still being written, has failed or is stored, also after a new grant. What is refused is counted (`records_refused`,
  `evidence_refused`) and neither kept in memory nor written as a gap. The withdrawal ends the open connections in its own
  transaction, so no session stays open. A batch whose commit took place although its result was lost is recognised by its
  identifier and reported as stored, also after a withdrawal and in a store that is full.
- **Order of a withdrawal.** Changes of consent and retention are made one at a time; a withdrawal waits for the one before
  it. In its turn: (1) in memory nothing is permitted any more and the gateway closes its connections; (2) the file
  described below is written; (3) the writer stores the withdrawal between two batches and the file is removed; (4) the
  answer, which waits up to 2 seconds for the connections.
- **A write that fails.** The withdrawal stays in effect in memory, the state is `unavailable` (503), and it is written again
  before the next operation, every minute, at the stop and when the store closes. After a failed grant the row is read back:
  if that succeeds, what it says is in force and the answer says that the consent was not stored; if not, nothing is
  permitted until the next read, and the consent may then turn out to be granted. The answer says that this is not known.
- **A process that ends first.** The stored row still says `granted`. So that the next start does not find it valid,
  `consent-withdrawals.json` in the storage directory names each purpose with the highest revision the withdrawal ends. It
  is written before the transaction, flushed and replaced as a whole, on a thread that does not wait for the writer. The next
  start applies it in its first transaction, before any consent is used, and removes it after the commit. A later grant
  always gets a higher revision than an entry, so an entry that could not be removed ends nothing that was decided later.
  The file can end a consent and never give one.
- **What the start believes of that file.** It has one byte sequence for given entries (format 2: `format`, `version`,
  `withdrawals`, and `sha256` over the other three). The start takes it for what it says only if it equals, byte for byte,
  what would be written for the entries read from it. That finds a changed revision or purpose, a key that occurs twice, an
  additional or missing field, a number or Boolean of another type, a cut or doubled file and another layout. At least one
  purpose, known purposes and revisions from 1 to 2^31 - 1 are required.

| the file | consents after the start |
|---|---|
| is absent | as stored |
| is sound | what it names is `withdrawn`, unless a later decision has a higher revision; the others as stored |
| has the first format, which had no checksum | what it names is `withdrawn`, unless a later decision has a higher revision; **every other grant ends** (`not_asked`) |
| is anything else: damaged, incomplete, empty, naming nothing, of a later release | **every grant ends** (`not_asked`); storage event `withdrawals_unreadable` |
| cannot be read now, or something that is not a file is in its place | the store does not open; the file is not touched, and the next start decides |
| was being replaced when the process ended | the temporary file is read by the same rules, in addition to the file |

  The file is removed after the commit of the start that applied it, so a start that is interrupted applies it again.
  The checksum finds accidents. It is not a protection against somebody who writes the file.

| state of a withdrawal | in this process | after the end of the process | reported |
|---|---|---|---|
| stored: its transaction is committed | in force | in force | 200, `withdrawn` |
| pending and protected: only the file could be written | in force | in force: the next start stores it | 503; `/health/ready` `withdrawal_pending`; the stop names `privacy_withdrawal_pending` |
| pending and unprotected: neither could be written | in force | **lost: the older grant is in force again** | 503; `/health/ready` `withdrawal_unprotected`; log `privacy.withdrawal_unprotected`; the stop names `privacy_withdrawal` |
| the process ended before anything of the file was on the disk | - | lost; nobody was told that it was in force | no answer |

  With a disk that takes nothing there is no third place to write to, so the third row cannot be excluded, only reported.
  Tested by ending real processes at each step; the sudden loss of power was not tested. The file has the protection of the
  credential anchor (section 6.9) and its limits: somebody with the rights of the user can delete it, or put the whole
  directory back to an earlier state, and neither is recognised.
- **Privacy summary.** Consents, retention and counts are read in one snapshot. The answer is given only if, after the
  read, the register still says exactly those consents; otherwise it is read again after the change, at most three times,
  then 503. The size of the files is measured when the answer is made and belongs to no snapshot.

| persistent write | consent to local storage |
|---|---|
| records of every type, sessions, boots, connections with their compatibility verdict, gaps, counts by the hour, change feed, batch markers, counters, last identity and last-seen time of a device | needed: all of them are written by ingestion |
| annotations and their idempotency records | needed for a new one |
| registration, display name, revocation and their idempotency records | not needed: configuration and security |
| application clients and refresh digests | not needed: security |
| consents, retention setting, audits, deletion, tombstones | not needed: they carry out the user's decisions |
| store metadata and events, ending what is open at a withdrawal, a stop or an unclean start | not needed: integrity |

Synthetic and simulated records are treated the same: nothing exempts them, and tests, demonstrations and benchmarks
record the consent of a synthetic user. No setting, environment variable or argument supplies a consent.

## 7. Resource limits and failure containment

The values are **provisional** where marked. "Validation workload" is how the next milestones will establish them.

| resource | limit | where | validation workload |
|---|---|---|---|
| concurrent device links | 1 bonded wearable per gateway (P4); design limit 4 | `GatewayService` admission (implemented) | 4 synthetic devices × 120 device-minutes (benchmark) |
| pending connection attempts | 1 per device | `GatewayService` worker (implemented) | tests (done) |
| notification queue | bounded per connection; overflow → deliberate disconnect (`gateway_backpressure`) and a loss gap | `GatewayService` (implemented) | tests (done) |
| cross-thread callback hand-off | per worker: at most one scheduled loop callback and `notification_queue_capacity` buffered notifications, however long the loop stalls, also when the loop thread delivers notifications itself between foreign ones (its synchronous drain leaves an outstanding callback outstanding); overflow handled as above; callbacks after loop closure counted, never raised | `GatewayService` `_Handoff` (implemented) | stalled-loop and mixed-thread tests (done) |
| carried loss evidence | per (device, origin): 256 loss counts at each of three attribution levels, 1024 gaps, 1024 events; one frozen recovery batch | `IngestionService` (implemented) | prolonged-outage test (done) |
| BLE reassembly | 1 buffer per link, 320 B, 20 fragments, 2 s timeout | reference client (protocol limits) | golden vectors (done) |
| pre-admission buffer | 16 records per connection, drop oldest (counted) | `GateLimits` (implemented) | tests (done) |
| DEVICE_INFO / SESSION_START deadlines | 10 s each | `GateLimits` (implemented) | physical connect timing (pending) |
| protocol-error / rejected-record budget | 32 each per connection, then fault | `GateLimits` (implemented) | fuzzed stream (done, host) |
| largest accepted record | 320 B wire message; JSON forms bounded by schema | protocol + contracts | - |
| ingestion queue | 1024 envelopes, then backpressure on the device worker; never unbounded | `IngestionService` (implemented) | accelerated benchmark |
| write batch | 64 records / 250 ms | `IngestionService` (implemented) | accelerated and real-time benchmarks |
| database size, free space | 2 GiB, 512 MiB (settings) | store capacity guard (implemented) | tests (done) |
| HTTP request body | 64 KiB (setting) | middleware (implemented) | tests (done) |
| WebSocket | 4 connections per identity, 8 devices per subscription, 256-message queue, 4 KiB client messages, heartbeat 15 s, idle timeout 60 s | contract (implemented constants) | slow-consumer test (planned) |
| history page | `limit` 1-500 (default 50 for devices and sessions, 200 for records) | contract | 24 h session query |
| trend buckets | at most 366 per request, `hour` or `day`, counted before any read | `api/analytics.py` (implemented) | 366 and 367 hours and days (done) |
| alert episodes of a summary | 20,000, all or none (409 beyond; never shortened). A session can have as many episodes as positive windows, when none of them has a stored neighbour; with nothing missing at most half of its windows, rounded up | `analytics/rules.py`: the search stops at the first run too many, before any episode is looked up (implemented) | 20,000 and 20,001 episodes, 30 days fragmented (done, [record](test-evidence/session-analytics-trends-test-record.md)) |
| summaries at a time | 1 computed, 32 waiting, then 503 with `Retry-After`; the reader connections are 4. This keeps readers free, not HTTP places: each waiting summary also holds one of the 32 requests in flight under `/api` (section 2, `api/security.py`), so 1 computed and 31 waiting can fill that limit first, and every operation under `/api` then answers 503 | turns in `analytics/service.py`, given back when the worker has ended (implemented) | interference benchmark (done, same record) |
| exports | 1 running per identity, ≤ 366 days per job, result kept 24 h | planned (not in the contract yet) | 30-day export |
| background tasks | 32 | `TaskSupervisor` (implemented) | tests (done) |
| reconnect | 8 attempts, 1-60 s exponential, ±10 % jitter; never for an incompatible device | `ReconnectPolicy` (implemented) | physical reconnect benchmark (pending) |
| shutdown | 10 s (setting); the ingestion stop (signalling, drain, carried evidence, writer) shares one deadline | lifecycle + Uvicorn + `IngestionService.stop` (implemented) | smoke test, shutdown tests (done) |

**Containment boundaries.** Each boundary turns a failure into a value that the next stage understands, so no
single device, client or write can take the process down:

| boundary | a failure here becomes |
|---|---|
| BLE transport | `disconnected` + bounded reconnect; other links unaffected |
| compatibility assessment | `incompatible` with findings; nothing admitted |
| record decoding | a counted protocol error; budget, then `faulted` |
| domain validation | a rejected record (`contract_violation`); budget, then `faulted` |
| ingestion | backpressure on that link only; `queue.saturated` event |
| persistence | batch retried with back-off 3 times, then `persistence` `degraded` (not ready); records that cannot be stored are counted as lost and a `gateway_ingestion_loss` gap is written when storage recovers (implemented) |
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
| gateway, ingestion and persistence | **delivered (operational-internal, 18 Dec 2026):** gateway service and bleak adapter (physical collection refused), ingestion service, encrypted store (SQLCipher, DPAPI key ring), migrations, persisted boot history, internal change feed, storage commands; synthetic and simulated data only. Not delivered: device registration endpoint, feed endpoint | this foundation approved and merged |
| authentication and authorisation | **delivered (20 Dec 2026):** ADR-B11 conditions 1-20 implemented (5-6 per data operation as they are served), eight authentication operations, WebSocket ticket admission, migration `0002_authentication` | persistence merged |
| device management and live telemetry | **delivered (21 Dec 2026):** thirteen operations (features, discovery, registration, listing, rename, revocation, connection requests, health, capabilities, compatibility, live snapshot), migration `0003_device_management`; simulated transports only | authentication merged |
| session history and annotations | **delivered (23 Dec 2026):** eight operations (sessions, inference windows, device status, events, gaps, annotations), migration `0004_session_history`; synthetic data only | device management merged |
| session analytics and trends | **delivered (24 Dec 2026):** two operations, migration `0005_session_analytics`; synthetic data only; refused without the user's consent, which can be recorded since the next row | session history merged |
| consent, privacy summary and retention | **delivered (25 Dec 2026):** five operations, storage and analytics enforced by the stored consent, scheduled retention, migration `0006_consent_privacy`; synthetic data only. Open before any real use: the wording of the notices (section 11) | session analytics merged |
| application API | remaining REST v1 operations and WebSocket served from the published contracts, **behind the implemented ADR-B11 authentication and authorisation, with per-operation object-level tests**; preferences; notifications; export and deletion, for which the consent and the deletion in steps exist | persistence merged |
| security and adversarial verification | adversarial testing of authentication and authorisation, consent enforcement, export and deletion, encryption at rest (threat model section 3.1), fuzzing of every endpoint, threat-model tests; only then may network exposure be reconsidered | API merged |
| simulator and frontend handoff | deterministic simulator with the 20 scenarios, simulator profile, generated client types, handoff to the frontend | API contract stable |
| physical verification (separate approval) | bench connection, compatibility and reconnection on the P4 device, latency and power measurements | hardware safety blockers resolved; explicit approval |

## 11. Limitations of this foundation

- Nothing has run against a BLE radio or a device. The gate and gateway are host-verified with golden vectors,
  scripted synthetic transports and a substitute bleak library only; physical collection is refused in code.
- The notices of the three consents are technical drafts. They need the approval of the project owner before anybody is
  asked for a real consent, and that consent is neither the approval of a study nor the consent of a participant.
- A decision made after a backup is unknown to that backup: after a restore it reads `not_asked`, also if the user had
  withdrawn. Nothing is processed in either case.
- A withdrawal that neither the database nor the file beside it could take is lost when the process ends (section 6.12).
- `logs_days` is stored and has no effect; no log file is managed.
- Synchronisation, export and deletion endpoints and the WebSocket are not served; `/health/ready`
  reports `application_api` as `partial`. The authentication operations (20 Dec 2026) and the device management
  and live telemetry operations (21 Dec 2026), the session history and annotation operations (23 Dec 2026) and the
  analytics operations (24 Dec 2026) and the consent, privacy and retention operations (25 Dec 2026) are served and
  have not been adversarially verified; the device
  operations have run only against simulated transports. Persistence, ingestion and the change feed are internal (no endpoint).
- The key protector is Windows DPAPI (current user) only; data is bound to that Windows profile.
- Resource limits marked provisional have not been measured.
- The device does not buffer while disconnected, so any data loss during a disconnection is permanent. The
  backend can only record it.
