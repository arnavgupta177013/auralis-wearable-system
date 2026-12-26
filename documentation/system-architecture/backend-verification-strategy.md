# Backend verification strategy and quality-target measurement plan

| item | value |
|---|---|
| results | foundation: [test-evidence/backend-foundation-test-record.md](test-evidence/backend-foundation-test-record.md); gateway, ingestion and encrypted storage: [test-evidence/gateway-persistence-test-record.md](test-evidence/gateway-persistence-test-record.md); authentication and authorisation: [test-evidence/authentication-authorization-test-record.md](test-evidence/authentication-authorization-test-record.md); device management and live telemetry operations: [test-evidence/device-management-telemetry-api-test-record.md](test-evidence/device-management-telemetry-api-test-record.md) |
| evidence classes | **HOST** (automated tests on a PC, synthetic inputs), **SIM** (planned deterministic simulator), **PHY** (physical device on a bench; separate approval), **FIELD** (product telemetry; not available) |

**The targets in section 2 are acceptance targets, not achieved results** unless the table says a measurement
exists (only the persistence rows, on synthetic data, and branch coverage have one). A synthetic or simulated measurement is never reported as physical device evidence.

## 1. Automated verification of the foundation (implemented)

| requirement (specification section 20) | where it is tested |
|---|---|
| domain model validation, boundary values | `test_domain_contracts.py` (fixture corpus of 333 records, both validators), `test_status_hardware_rules.py` |
| missing and unknown values | null-never-zero, unknown fields refused, NaN/Infinity refused (`test_domain_contracts.py`) |
| invalid timestamp and identity combinations | UTC pattern, `TimeEstimate` ordering, identity pairs per minor (`test_domain_contracts.py`, `test_ble_compatibility.py`); time bounds widened for the clock rate, rounded outward, true instant inside the bounds (property test), wraparound age (`test_time_bounds.py`) |
| record identity and duplicates | re-delivery keeps its key; identical consecutive observations get two keys; reused `boot_id` and device time going back start a new boot generation; bounded boot history (`test_record_identity.py`) |
| schema consistency | committed contracts equal the generated ones; examples validate; schemas refuse local times (`test_contracts.py`) |
| compatibility state transitions | every allowed and forbidden transition (`test_ble_gate.py`) |
| reconnection and stale-state rejection | fresh state per connection, boot transitions, identity conflicts, reconnect policy (`test_ble_gate.py`, `test_runtime_support.py`) |
| fail-closed behaviour | every rejection finding; budgets; buffer discard (`test_ble_compatibility.py`, `test_ble_gate.py`) |
| configuration validation | `test_settings.py`; every non-loopback bind refused, also with TLS files; the former exposure switch is an unknown variable |
| safe start-up and shutdown | lifecycle and task supervisor tests (`test_runtime_support.py`); the `serve` process: a requested stop exits 0 after a complete shutdown, an address in use exits 3, invalid configuration exits 2, unvalidated non-loopback settings never reach the server (`test_serve_process.py`); live smoke test |
| health endpoints | `test_http_api.py`; live smoke test |
| import and dependency checks | `test_packaging.py` (declarations = `.in` files, every direct dependency hash-locked within its range, runtime lock = development lock restricted, installed environment = lock, no `sys.path` edits or workspace paths); `pip check`; a fresh environment built from the locks; package import from an isolated copy in the mutation check; mypy strict |
| historical BLE compatibility | protocol 1.0 vectors assessed and decoded (`test_ble_compatibility.py`, `test_wire_writers.py`); retired code 2 decoded but never admitted; newer minors only under the opt-in policy, with unknown enum values refused (`test_compatibility_policy_boundaries.py`) |
| malformed input handling | fragments, CRC, lengths, unknown types, unknown event kinds, oversize, chunked and abandoned bodies, missing Host headers (`test_ble_stream.py`, `test_ble_gate.py`, `test_event_mapping.py`, `test_http_api.py`, `test_boundary_paths.py`) |
| property-based tests | Hypothesis: gate random sequences, telemetry, status and hardware mutation agreement; store replay, feed traversal (40 examples each) and generated delivery sequences (1 000 examples) (derandomised, no example database) |
| negative tests that show critical assertions detect defects | `tools/mutation_check.py`: 666 mutants of critical rules (58 foundation, 70 gateway, BLE adapter, ingestion, storage, encryption, keys, feed, crash recovery, restore sequence, bounded shutdown and carry, interrupted batches, cross-thread hand-off and reconnection accounting; 44 authentication and authorisation, M129-M172; 18 for the review corrections, M173-M190: pending revocations, restore invalidation, anchor retry, origin-bound logout, drained shutdown, whole-family reuse history; 7 for the residual verification, M191-M197: overlapping pending revocations and the bounded state of ended families; 40 for device management and live telemetry, M198-M237: object-level access, idempotency, revocation, connection requests, battery and capability rules, freshness, cursors and the stable list order, discovery bounds, display names, the feature matrix and the registry bound; 20 for the device source review corrections, M238-M257: the transport receipt instant, held records, missing receipts, the single observation point and its bounded repeat, the restore trust reset, gateway withdrawal tracking, shutdown admission and reporting, replay access checks and the window boundary, owned writes; 7 for the `reauthorisation_required` field, M258-M264: its derivation, revocation precedence, the device and candidate representations and non-disclosure; 80 for session history and annotations, M265-M344: object-level access, origin isolation, filters and interval bounds, ordering and keyset pages, cursor binding, coverage totals and their migration, annotation validation, idempotency, atomicity, capacity, cancellation and shutdown; 47 for the source review corrections, M345-M391: reads that outlive their request, closing under a reader, annotation limits and their account, the telemetry reserve, coverage totals under late, lost and conflicting records, ownership and release of the garbage collector's permanent generation; 25 for query validation and the reads of the device service, M392-M416: unknown and repeated parameters, aliases and lists, order after authorisation, routes without the check, effects before validation, ownership, reporting and deadline of abandoned reads; 64 for session analytics and trends, M417-M480: denominators and null shares, episode boundaries, gaps, sessions and origins, bucket bounds and alignment, conflicts, consent, access, ownership of the read, stale or incomplete hour counts, cut ends of a range, the smoothed decision; M481: damage found on opening a backup copy; 29 for the source review corrections, M482-M510: episode limits, turns, abandoned summaries, the origin of a trend; 97 for consent, privacy and retention, M511-M607: absent, withdrawn, obsolete and restored consents, revisions, the refusal of batches, evidence and notes, the order of a withdrawal, counts and disclosure of the privacy summary, limits, expiry, the scheduled job, shutdown and the upgrade; 44 for the consent review corrections, M608-M651: the consent an operation is admitted under, the boundary of a withdrawal that is not stored, stored batches whose result was lost, the file that keeps a withdrawal and its limits, a summary overtaken by a decision, a repeated note of an expired session, what answers, readiness and stop say; 15 for the residual closure, M652-M666: what the start believes of the file that keeps withdrawals, its first format, an interrupted replacement, a file in use, and whether a failed grant is certain), each must be killed by a test failure of its targeted tests (list in the test records) |
| existing BLE and embedded regression | reference-client tests; selfcontained and full tiers of the repository runner |
| lint, typing, security | ruff, mypy strict, bandit, pip-audit |

### 1.1 Gateway, ingestion and encrypted storage (implemented 18 Dec 2026)

| requirement | where it is tested |
|---|---|
| encryption at rest, with positive controls | canary absent from the database, WAL, shared-memory file and backups; plain SQLite finds it; wrong key, plain driver, driver without encryption refused (`test_persistence_engine.py`, `test_persistence_store.py`) |
| key management | key ring life cycle, purpose and key-id binding, tampering, wrong protector, rotation, no key in output (`test_security_keys.py`) |
| fail-closed opening and recovery | missing ring, wrong key, integrity failure, unversioned schema, newer schema, missing database with backups, unclean stop, interrupted rotation, restore checks (`test_persistence_store.py`, `test_persistence_migrations.py`, `test_telemetry_services.py`) |
| storage location | links, junctions, relative and network paths, source checkouts refused (`test_security_paths.py`) |
| idempotency and conflicts | re-delivery, conflicts kept, batch replay, origin isolation (`test_persistence_store.py`); 1 000 generated delivery sequences with every record re-delivered 0-3 times, reconnect snapshots and gateway restarts (`test_persistence_properties.py`) |
| crash boundaries | a real writer process killed at seven points of the write path (before the transaction, inside it, before and after the commit) and with records waiting in the ingestion queue; recovery through reconnection, device reboot, no reconnection and re-delivery (`test_persistence_crash.py`); random kills over 10 000 batches (`tools/crash_injection_soak.py`, a short run in the suite) |
| ingestion | bounded queue, batching, retries, splitting, storage outage and recovery, loss accounting, publication after commit (`test_ingestion.py`) |
| gateway | connection sequence, retries, timeouts, incompatible and faulted devices, stale and foreign-thread callbacks, backpressure, restart with restored boot history, bounded stop (`test_gateway.py`); bleak adapter against a substitute module (`test_bleak_adapter.py`) |
| change feed | pagination, resume, stable watermark, tampering, scope, expiry, epoch, tombstones, checkpoints; traversal exactly once (`test_sync_feed.py`, `test_persistence_properties.py`) |
| readiness and maintenance commands | truthful readiness per component, a disconnected wearable never unhealthy, storage commands (`test_telemetry_services.py`) |
| no leakage end to end | a full synthetic session with DEBUG logs: no key encoding, peer address or physiological value in logs, output or files, with positive controls (`test_security_end_to_end.py`) |
| synthetic end-to-end demonstration | `tools/synthetic_pipeline_demo.py` (nine scenarios) |
| performance | `tools/ingestion_benchmark.py` (acceptance criteria written before the first run) |

### 1.2 Device management and live telemetry operations (implemented 21 Dec 2026)

Every test uses a scripted or simulated transport injected through `create_app`; no test, tool or demonstration
opens a physical BLE adapter or serial device.

| requirement | where it is tested |
|---|---|
| authentication and scopes of the 13 operations (401 anonymous, 403 insufficient scope, `admin` for revocation) | `test_device_api.py` |
| object-level access: restricted principals see only their devices; another device answers like a missing one; origins filter live values | `test_device_api.py` |
| discovery: one scan at a time, bounded candidates and lifetime, only AURALIS advertisers, a new scan invalidates candidates, adapter failures, cancellation before the first run | `test_device_api.py`, `test_device_units.py` |
| registration and idempotency: 201 with `Location`, replay, key bound to client and operation, different body refused, expiry, concurrent same-key requests, keys never logged or stored | `test_device_api.py`, `test_device_units.py` |
| listing: stable order (fixed at registration; device activity between pages neither hides nor repeats a device), cursors bound to client, scope and epoch; tampering and expiry; parameter validation | `test_device_api.py`, `test_device_units.py` |
| rename: Unicode normalisation, clearing, refusal of control and invisible characters | `test_device_api.py`, `test_device_units.py` |
| revocation: withdrawal before the write, persistence across restart, failed write (503) and retry, refusal of later operations, race with a connection request | `test_device_api.py` |
| connection requests: busy, reconnect scheduled, cooldown, gateway device limit | `test_device_api.py` |
| health, capabilities and compatibility of the as-built P4 board (battery not fitted, value null) and of a never-assessed device | `test_device_api.py`, `test_device_units.py` |
| live freshness: current, stale after link loss, restart, monotonic expiry, new boot and session, tracker overflow; devices never mixed | `test_device_api.py`, `test_device_units.py` |
| storage disabled or failing (503 non-retryable or retryable), shutdown with open connections, physical transport refused | `test_device_api.py` |
| freshness from the transport receipt instant: immediate, ordinary and long delays, the exact limit, delayed commit and publication, wall-clock steps, missing receipt, held records, inference and status independently | `test_device_freshness.py` |
| one observation point for the live and health views: disconnect, reconnection, reboot, revocation, telemetry committed, tracker overflow, new session, store failure and shutdown during the reads (deterministic barriers) | `test_device_consistency.py` |
| device trust after restore: revoked after or before the backup, registered after it, idempotency records dropped, credentials ended, restarts, repeated and interrupted restores, a backup of an older schema, reauthorisation by registration | `test_device_restore.py` |
| gateway withdrawal and shutdown: timeouts, cancellation, workers that outlive cancellation, concurrent add and remove, shutdown during admission, repeated stops, revocation with an unfinished withdrawal, requests during shutdown | `test_gateway_lifecycle.py` |
| idempotent replay semantics: rename, connection change, revocation, access loss, restart, other device, the exact window boundary, lost response, record and effect atomicity | `test_device_idempotency.py` |
| cancellation and in-flight ownership: cancelled writes, retries during a cancelled write, shutdown with a write in flight, queued writes, idempotency lock waits, revocation during withdrawal, credential revocation while admitted | `test_device_cancellation.py` |
| reads that outlive a cancelled device request: completion, failure, races, bounded shutdown, refusal of new reads, time left to the gateway, no close under a reader | `test_device_reads.py` |
| `reauthorisation_required`: fresh, disconnected, restarted, restored, reauthorised and revoked registrations, discovery and restricted principals, replays before and after reauthorisation, response-only enforcement, concurrent transitions, schemas and the frontend examples | `test_device_reauthorisation_field.py` |
| migration of a populated database to the device-management schema | `test_device_units.py`, `test_auth_persistence.py`, `test_persistence_migrations.py` |
| loopback demonstration of the whole workflow | `tools/device_api_demo.py` |
| performance of every operation and interference with telemetry ingestion | `tools/device_api_benchmark.py` (thresholds written before the first run) |

**Query parameters of all 36 served operations (24 Dec 2026, extended 25 Dec 2026).** `test_query_validation.py` runs over the operation matrix
itself, so an operation that is added is covered or fails: unknown, repeated, encoded, empty and differently cased names;
a refused request changes nothing that is stored, held in memory, counted or sent to the device, and the same request
without the invalid query then succeeds; the order after authentication, scope, rate limit and browser protections;
the published contract; routes that lack the check or run it too early do not start.

### 1.3 Session history and annotation operations (implemented 23 Dec 2026)

Every test uses synthetic records built from the golden protocol vectors, taken through the session gate and committed
by the store's own writer, or a scripted transport.

| requirement | where it is tested |
|---|---|
| authentication, scopes, rate limits; access that ends with the credential | `test_session_history.py`, `test_auth_http.py`, `test_auth_policy.py` |
| object-level and origin access: an inaccessible session answered like an unknown one; nothing revealed by pages, filters, cursors or errors | `test_session_history.py` |
| faithful values: payloads equal to the committed ones; null never zero; conflicts, gaps and unknown positions kept; no write during a read | `test_session_history.py` |
| session identity across reconnections, restarts, long absence, clock corrections and device-clock wraparound | `test_session_history.py` |
| filters, half-open intervals, refusal of invalid, unknown and repeated parameters | `test_session_history.py` |
| pagination: every page size, equal keys, concurrent ingestion and annotation, retention, cursor binding, expiry and epoch | `test_session_history.py`, `test_session_annotations.py` |
| annotations: exact text, boundary lengths, refused input, server-assigned fields, no effect on device records | `test_session_annotations.py` |
| idempotency: retry, other content or session, other client, concurrent requests, window boundary, access checks on replay, retention, restore | `test_session_annotations.py` |
| atomicity and recovery: failed transaction, cancellation, shutdown, a real process killed before the commit and after it, before the response | `test_session_annotations.py` |
| coverage totals and migration: totals kept by ingestion equal those filled in by the upgrade of a populated store; a failed upgrade changes nothing | `test_session_persistence.py`, `test_persistence_migrations.py` |
| reads that outlive a cancelled request: completion, failure, repeated cancellation, bounded shutdown, no close under a reader, independent readers | `test_session_reads.py` |
| annotation limits: both boundaries, concurrent writers, replay at the limit, rollback, credit after expiry and retention, restart, restore, upgrade, reserve for telemetry | `test_annotation_limits.py` |
| coverage totals against a reference computed from the stored records: generated deliveries, duplicates, conflicts, late records, process kill, restore, retention, upgrade | `test_session_totals.py` |
| the refresh procedure of the frontend guide, run by a client model against the application: late records, new sessions, retention, expiry, restore | `test_session_refresh.py` |
| garbage collector: an ordinary application leaves the interpreter's state alone; a dedicated one holds and releases only its own start-up objects (objects frozen before, collection switched off, other thresholds, overlapping and repeated applications, failure, cancellation, the real `serve`), each case in an interpreter of its own | `test_app_lifecycle.py`, `_collector_scenarios.py` |
| query plans: every page an index range without a sort; a fixed number of queries per session page | `test_session_persistence.py` |
| no annotation text or key in logs, errors, metadata or on the disk in clear | `test_session_annotations.py` |
| the examples of the frontend guide conform to the generated schemas | `test_session_guide.py` |
| loopback demonstration; performance of every operation and interference with ingestion; a paced request mix over 30 days of history | `tools/session_api_demo.py`; `tools/session_api_benchmark.py`, `tools/session_workload_benchmark.py` (thresholds fixed before the first run) |

### 1.4 Session analytics and trends (implemented 24 Dec 2026)

Every test uses synthetic windows. The consent is that of a synthetic user, stored like any other (before 25 Dec 2026 it
was handed to the application in code).

| area | tests |
|---|---|
| shares, runs, episode ends and bounds, reasons, bucket arithmetic up to the ends of the calendar, as functions of values | `test_analytics_rules.py` |
| a summary: every number with its denominator, episodes over gaps, late records, reconnections, boots, reused boot identifiers, conflicts, repeats, clock steps, open sessions | `test_session_analytics.py` |
| trends: half-open UTC buckets, cut ends, empty and withheld-only buckets, late records, overlapping sessions, origins, 366 and 367 buckets, refused before any work, years 0001 and 9999 | `test_trends.py` |
| **independent calculation**: a ledger of what the simulated devices sent, without SQL and without production code, compared with the answers for seeded histories; a separate test proves that the histories contain every case | `test_analytics_oracle.py` |
| consent (absent, withdrawn, failing, withdrawn during the computation), order of the refusals, credential, scope, rate limit, access, nothing logged or stored, queries with parameters only | `test_analytics_consent.py` |
| cancellation before, during and after the read, repeated cancellation, bounded shutdown, failures, answers during ingestion and retention | `test_analytics_lifecycle.py` |
| migration of a populated store, failed and interrupted upgrade, restore, query plans, number of statements; the hour counts equal a recount of the records after conflicts, clock steps, an aborted transaction, deletion, restart, upgrade and restore | `test_analytics_persistence.py` |
| the examples of the frontend guide conform to the schemas and equal the application's answers | `test_analytics_guide.py` |
| loopback demonstration; each operation alone, with concurrent readers, with ingestion, on a session of 30 days; the cost of what the revision adds to the store; the workload of the REST row below | `tools/session_analytics_demo.py`; `tools/session_analytics_benchmark.py`, `tools/session_workload_benchmark.py` (thresholds fixed before the first run) |

### 1.5 Consent, privacy summary and retention (implemented 25 Dec 2026)

Every test decides for a synthetic user through the operations or the store, over synthetic records. There is no way around
the stored consent, for tests either.

| area | tests |
|---|---|
| every transition of a consent, repeated decisions, revisions, the version of the notice, the audit and its limit; restart, restore, older schema, upgrade of a populated store; a failed commit and one whose result was lost | `test_consent_persistence.py` |
| the texts of the notices are pinned to their versions, and the published catalogue equals them | `test_consent_notices.py` |
| nothing is recorded without consent: batches, queues, loss evidence, connections; the place of a withdrawal in the queue of the writer decides | `test_storage_consent.py` |
| the five operations over HTTP: scopes, limited access, refused versions and limits, counts and disclosure of the summary, effects on recording, notes and analytics, exchanged database, missing anchor, unreadable consents, logs | `test_privacy_api.py` |
| concurrent decisions, cancelled requests, failed writes, a device that hangs, analytics running or waiting during a withdrawal, a later grant, maintenance, shutdown | `test_privacy_service.py` |
| the consent an operation begins under, held at every wait: visibility, repeated key, writer, lookup of a registration, place for a connection; given, withdrawn or given again meanwhile | `test_consent_admission.py` |
| the boundary of a withdrawal that is being written, failed, was stored or was followed by a grant: queued and repeated batches, frozen evidence, notes, commits whose result was lost, a full store, the closing store | `test_withdrawal_boundary.py` |
| a withdrawal the database did not take: real processes killed at nine steps and during the start that completes it, several purposes, restore, migration, rotation of the key, new notice, a file that is damaged, unreadable or not a file, no disk space | `test_withdrawal_durability.py` |
| what the start believes of the file that keeps withdrawals: every changed byte, every cut length, repeated keys, types, bounds, an empty list, the first format, processes killed while the file is written or applied, a file that is in use | `test_withdrawal_file.py` |
| what a client can conclude from a `503` or no answer to a withdrawal, over HTTP, also after a restart; the published texts | `test_withdrawal_failures.py` |
| the rule of the frontend guide for a decision that was not confirmed, read from its table and applied to the served answers: equal and different times, lost requests and answers, grants that were committed, another client in between, restarts, `not_asked`, no answer | `test_consent_reconciliation.py` |
| the summary beside decisions, retention, recording and expiry, held before and inside its snapshot | `test_privacy_snapshot.py` |
| a repeated note while its session expires | `test_annotation_replay.py` |
| the limit: whole sessions by their last record, active ones never, hidden at once, erased in bounded steps, interrupted and continued, the same boot recording again, no index scan | `test_retention_persistence.py` |
| the scheduled job: steps on the writer thread, one run at a time, limit changed during a run, changed clock, failure, cancellation, readers and ingestion beside it | `test_retention_job.py` |
| the examples and the table of the frontend guide equal the application's answers and conform to the schemas | `test_privacy_guide.py` |
| loopback demonstration in 18 steps over five starts; every operation, the authority alone, withdrawal while recording, retention beside ingestion and readers, shutdown | `tools/privacy_api_demo.py`; `tools/privacy_api_benchmark.py` (limits fixed before the first run) |

**Mutation check.** The tool copies `src/` to a temporary directory and confirms that the copy, not the
installed package, is imported. It then applies one mutant at a time, runs the targeted tests and hashes the
working tree before and after (it must be unchanged). A surviving mutant fails the check. Since 18 Dec 2026 only a
test failure counts as a kill: a mutant that does not compile, stops pytest before tests run, or exceeds the 300 s
time limit fails the check as well. Since 23 Dec 2026 every run has a temporary directory of its own (pytest's clean-up
of a directory shared by parallel runs could fail and end pytest before its summary), a kill needs exit status 1, a
failed test in pytest's report and its summary line, `--jobs` runs mutants in parallel, `--control` runs every targeted
selection on the unmutated source, and `--json` records each mutant with its targets and the test that killed it.

## 2. Quality-target measurement matrix

| target | measurement boundary | workload | environment | instrumentation | sample size | pass rule | limitations | milestone |
|---|---|---|---|---|---|---|---|---|
| local REST p95 ≤ 100 ms | HTTP request received → response sent, in-process (server-side), loopback | 1 simulated device streaming; client issuing a fixed mix: 60 % `get_live_snapshot`, 20 % `list_session_inferences` (200 items), 10 % `get_session_analytics` (24 h session), 10 % others; 5 req/s | the user's reference laptop (to be recorded: CPU, RAM, OS, power mode), database with 30 days of simulated data | server-side histogram `api_latency_ms` per route template + client-side timing | ≥ 10 000 requests after a 1-minute warm-up | p95 over all requests ≤ 100 ms and no route p95 > 150 ms | simulated data; single user; not network latency | APP |
| gateway → WebSocket p95 ≤ 250 ms | DATA notification handed to the gateway → WebSocket frame written to the client socket | 4 simulated devices at 1 window per 5 s plus status every 10 s; 2 subscribed clients | as above | timestamps at transport receipt and at socket write (`ws_delivery_latency_ms`) | ≥ 5 000 messages | p95 ≤ 250 ms; no message dropped except documented coalescing | excludes the BLE air interface (PHY measures that separately) | APP |
| general API p95 < 300 ms | as REST, including exports and trends | as REST plus one 30-day export and 1-year trend per 10 minutes | as above, and the LAN profile over Wi-Fi | as above | ≥ 10 000 | p95 < 300 ms on loopback and LAN | LAN results depend on the network | APP / SEC |
| zero loss of acknowledged durably persisted records | from batch commit to presence in the store and the feed | crash injection: kill the process at random points during 10 000 batches; power-loss simulation not possible on the host | host with the SQLite build in use | compare the change log and records with the writer's acknowledgement log | 10 000 batches, ≥ 200 kills | every acknowledged record present; every unacknowledged record either present once or absent | does not cover device-side loss, which is a gap by design | GW |
| zero unexpected duplicates | within `record_key` semantics | re-delivery of every record 0-3 times, reconnect snapshots, gateway restarts | host | unique constraints + counter of duplicates | property test with ≥ 1 000 generated sequences | no two stored rows with equal key; all duplicates counted | identity semantics as defined in backend-architecture.md section 6.2 | GW |
| zero unauthorised cross-session access | API object-level authorisation | for every operation and every pair (identity, resource) the authorisation matrix | host | generated test per operation | all operations × allowed/denied cases (50 in the operation-permission matrix on 20 Dec 2026) | every denied case returns 403/404 without data | P4 has one identity; second-identity cases are synthetic. Partly measured 20 Dec 2026: every planned and served operation refuses an anonymous caller (401), every served operation refuses an insufficient scope (403); object-level cases measured 21 Dec 2026 for the device operations (a restricted principal is refused every other device with 404 and sees no foreign live value) and 23 Dec 2026 for the session history and annotation operations; analytics, synchronisation and export cases wait for those operations | SEC |
| bounded memory and queue growth | backend process RSS; every queue depth | 120 min endurance (below) with slow and stalled clients and a device flood | host | `process_rss_bytes`, queue gauges every 10 s | the whole run | RSS growth < 10 % after the first 10 minutes; no queue above its limit | Python memory is not returned to the OS promptly; trend is what matters | SIM |
| ≥ 120 min simulated integrated endurance | simulator → gate → ingestion → store → API → WebSocket | scenarios S01, S15-S17, S19 cycled; 4 devices; 2 clients | host | all metrics, error log | 1 run ≥ 120 min (and one repeat) | no unhandled exception, no invariant violation, no unbounded growth, every gap accounted | simulated data only; not hardware evidence | SIM |
| ≥ 92 % branch coverage per critical file (raised from 90 % on 18 Dec 2026; the new modules count as critical; `auth/*`, `api/security.py`, `api/auth.py` and `cli_auth.py` added 20 Dec 2026; `devices/*` and `api/devices.py` added 21 Dec 2026; `sessions/*`, `api/sessions.py`, `services/idempotency.py` and `contracts/session_models.py` added 23 Dec 2026; `app.py`, `collector.py`, `services/reads.py`, `analytics/*`, `api/analytics.py`, `domain/application.py` and `contracts/generate.py` added 24 Dec 2026; `privacy/*`, `api/privacy.py`, `contracts/privacy_models.py`, `domain/notices.py` and `runtime.py` added 25 Dec 2026) | `privacy/*`, `api/privacy.py`, `contracts/privacy_models.py`, `domain/notices.py`, `runtime.py`, `analytics/*`, `api/analytics.py`, `domain/application.py`, `contracts/generate.py`, `sessions/*`, `api/sessions.py`, `services/idempotency.py`, `services/reads.py`, `contracts/session_models.py`, `devices/*`, `api/devices.py`, `auth/*`, `api/security.py`, `api/auth.py`, `cli_auth.py`, `security/*`, `persistence/*`, `ingestion/*`, `gateway/*`, `sync/feed.py`, `services/telemetry.py`, `cli_storage.py`, `ble/compatibility.py`, `ble/gate.py`, `ble/stream.py`, `ble/reconnect.py`, `ble/mapping.py`, `domain/telemetry.py`, `domain/device_status.py`, `app.py`, `collector.py`, `lifecycle.py`, `observability.py`, `settings.py`, `api/middleware.py`, `__main__.py` (exposure guard and exit status) | full test suite, including the server processes it starts | host | coverage.py branch mode, subprocesses measured and combined | - | each listed file ≥ 92 % branch coverage | coverage shows execution, not correctness; mutation check complements it | every milestone (this one: measured) |
| explicit tests for security and integrity boundaries | listed in backend-security-threat-model.md section 6 | - | host | test suite + mutation check | - | each boundary has a test and a killed mutant | - | every milestone |
| principal information glanceable within 5 s | frontend: first view → user identifies connection state, current pattern state and freshness | moderated task with the simulator | target devices (desktop, phone) | observation and timing | ≥ 5 participants (usability, not a study of physiology) | ≥ 80 % succeed within 5 s | usability sessions need the project's ethics position checked even without physiological data | FE |
| UI interaction < 100 ms | input → next frame | scripted interactions | target devices | browser performance tools | ≥ 100 interactions per screen | p95 < 100 ms | device dependent | FE |
| application launch < 2 s | process start / navigation → first meaningful content | cold and warm launch | target devices | browser performance tools | 20 launches each | p95 < 2 s | | FE |
| LCP ≤ 2.5 s, INP ≤ 200 ms, CLS ≤ 0.1 | browser Core Web Vitals | main screens with the simulator | mid-range phone profile and desktop | Lighthouse and field-style measurement in the browser | 20 loads per screen | 75th percentile meets each threshold | lab measurement, not field data | FE |
| WCAG 2.2 AA | every screen | - | - | automated checker + manual audit (keyboard, screen reader, contrast) | all screens | no unresolved AA failure | | FE |
| clear offline, stale and sync states | frontend state mapping (frontend-api-integration-matrix.md section 3) | simulator S15, S18, S20; gateway stopped | target devices | scripted checks | every mapped state | each state shows the specified text; none shows stale data as current | | FE |
| crash-free sessions ≥ 99.9 % | application sessions | real use | field | crash reporting (needs consent and telemetry design) | ≥ 3 000 sessions with no crash give a one-sided 95 % bound of 99.9 % (rule of three) | lower 95 % bound ≥ 99.9 % | **cannot be substantiated without product telemetry**, which P4 does not collect | RM |
| pairing workflow < 1 min | user starts onboarding → device streaming | first-time pairing with the P4 device | PHY bench, OS Bluetooth stack | stopwatch + gateway transition log | ≥ 10 pairings, 2 hosts | median < 60 s, p90 < 90 s | depends on OS dialogs and security mode | PHY |
| battery-conscious communication | wearable current during streaming vs. idle | 60 min streaming at the current intervals | PHY bench with a current meter | current measurement | 3 runs | streaming adds ≤ the budget set in the power analysis (to be defined) | no power measurement exists yet | PHY |
| independent embedded operation | wearable with no gateway | 60 min with the gateway off, then reconnect | PHY bench | device status and counters after reconnect | 3 runs | windows continue; counters match elapsed time; alert policy unaffected | | PHY |
| no degradation of embedded acquisition and inference | firmware timing and parity | the existing diagnostic benchmarks with BLE connected and disconnected | PHY bench | firmware diagnostic build | as in the firmware benchmark plan | parity unchanged; timing within existing budgets | the backend changes no firmware; this guards later milestones | PHY |

**Measured for the gateway milestone (19 Dec 2026, host, synthetic data;
[test record](test-evidence/gateway-persistence-test-record.md) sections 2, 3 and 10.3):** zero loss of acknowledged
records: 10 000 batches, 247 random kills of the writer process, every acknowledged record present exactly once
and every unacknowledged batch present once or absent (met; process kills, not power loss). Zero unexpected
duplicates: 1 000 generated delivery sequences with re-delivery 0-3 times, reconnect snapshots and gateway restarts,
no two stored rows with one key and every re-delivery counted (met). Branch coverage per critical file: see the test
record (met). The other rows are not measured yet.

**Measured for authentication and authorisation (20 Dec 2026, host;
[test record](test-evidence/authentication-authorization-test-record.md)):** branch coverage of every critical file
including the new authentication modules (met); the anonymous and insufficient-scope cases of the authorisation row
(met for every operation; object-level cases not applicable until data operations are served); 197/197 mutants
killed. Authentication performance against thresholds recorded before the measurement (the REST p95 target above
applied to every authentication operation, because every data request pays authentication first; the ingestion
criteria A1 and A3 to A6 applied with authentication load on the shared writer; the remaining thresholds provisional
and marked as such): every threshold met in two runs, in-process and with a real `serve` process. Representative
authentication load changed the telemetry notification-to-commit p95 by less than 5 ms; the 32-request bound and the
rate limits answered excess load with 503 or 429 and `Retry-After`.

**Measured for device management and live telemetry (21 Dec 2026, host, synthetic transport;
[test record](test-evidence/device-management-telemetry-api-test-record.md)):** branch coverage of every critical
file including `devices/*` and `api/devices.py` (met; the device modules at 99-100 %); the object-level cases of
the authorisation row for the thirteen device operations (met with substituted restricted principals: an
inaccessible device is answered exactly like an unknown one, values of an unreadable origin are absent); 237/237
mutants killed. Performance against thresholds recorded before the measurement (the REST p95 target above for every
device operation; the ingestion criteria for telemetry with and without device API load; the remaining thresholds
provisional and marked as such): every threshold met in two runs. Sequential p95 at most 24 ms, live snapshot p95
62-64 ms at 16 concurrent clients, telemetry complete without duplicates or gaps in every phase, notification-to-
commit p95 changed by less than 10 ms under representative load. At the in-flight bound of 32 concurrent clients the
live snapshot p95 was 119 ms, above the target, which was set for 16; recorded, not a threshold result.

**Measured for session history and annotations (24 Dec 2026, host, synthetic data;
[test record](test-evidence/session-history-annotations-api-test-record.md), section 14):** branch coverage of every
critical file (met; lowest 93.45 %); the object-level cases of the authorisation row for the eight session operations
(met with substituted restricted principals: an inaccessible session is answered exactly like an unknown one); 391/391
mutants killed, with every distinct test selection shown to pass on the unmutated source. A first series of measurements
missed two thresholds. Full garbage collections were found to cause much of the tail of the history pages, although battery
operation and standby also affected that series; `serve` now keeps its start-up objects out of them. Two later series
on mains power met every threshold. In the last one: sequential p95 at most 39 ms per operation with the default page and
58 ms with 500 records; 82-149 ms with four concurrent readers (limit 150); with 16 readers 269-272 ms, for which no
threshold is set. Telemetry was complete without duplicates under load, and its notification-to-commit p95 rose by at most
3 ms.

A separate workload used 30 days of history of one device (527 160 records) and 10 000 requests at 5 per second, 60 % of
them live snapshots: no unexpected answer, p95 at most 53 ms for every operation, one single request of 564 ms. It
contained no analytics, because those operations did not exist yet.

**Measured for session analytics and trends (24-25 Dec 2026, host, synthetic data, synthetic consent;
[test record](test-evidence/session-analytics-trends-test-record.md)):** this workload contains the analytics. Two passes of
10 000 requests over 30 days of history met every approved limit: p95 of all requests 28.5 and 28.6 ms on the server (limit
100), slowest operation `get_session_analytics` with 38.9 and 39.7 ms (limit 150), `get_trends` 24.5 and 26.1 ms, no
unexpected answer, telemetry complete without duplicates. An earlier pass had missed the limit of an operation with 205 ms
for `get_trends`; the windows are therefore counted by hour when they are stored. Branch coverage of every critical file is
at least 93.45 %; 510/510 mutants killed, every distinct test selection passing on the unmutated source.

These figures are those of the source corrected after an independent review. The summary of one unbroken session of 30 days
then took 2.9 s at p95 and takes 0.78 and 0.68 s now (proposed limit 1.0 s, not approved). `summary_interference_benchmark.py`
measures what long summaries do to everything else: 14 of its 15 limits are met, among them all approved ones. The proposed
limit for the largest summary, 20 000 episodes asked for by two readers without pauses, is **missed**: p95 4.0 s, limit 3.0 s.
Section 8 of the test record has the findings, the corrections and the measurements before and after.

Owner decisions of 25 Dec 2026: the missed 3 s is accepted as a documented limitation, and the proposed target stays 3 s. The
1 000 ms for the summary of 30 unbroken days stay an engineering objective and are not an approved requirement.

**Measured for consent, privacy and retention (26 Dec 2026, host, synthetic data, consent of a synthetic user given
through the application; [test record](test-evidence/consent-privacy-retention-test-record.md)):** these figures are those of
the source corrected after two independent reviews. Every approved limit was met in every pass. Two passes of the workload
with 10 000 requests over 30 days of history: p95 of all requests 28 and 29 ms on the server (limit 100), slowest operation 39
and 43 ms (limit 150), slowest single request 86 ms, telemetry complete without duplicates. The first version had single
requests of up to 7.8 s in one of three passes; that did not occur again, and its cause is not proven. The operations of
consent and privacy take at most 14 ms at p95 with one client, and the renewal of a credential between changes 22 ms; a
withdrawal while four devices stream took at most 201 ms, and nothing was stored after its answer. The retention job needs
11 s for a session of 24 hours and does not disturb the ingestion. The first start with a store of 30 days takes 66 and 68 s,
because it writes a backup and upgrades. One proposed limit is **missed**, that for the largest summary: 4.4 s against 3.0 s.
The owner accepted this miss when it was 4.0 s; it was 3.6 s in the run before, with the same code for summaries. The ratio of
the commit time with and without revision 0005 was 1.08 and 1.06 (proposed limit 1.10; 1.12 in one earlier pass). Branch
coverage of every critical file is at least 93.45 %; 666/666 mutants killed, every distinct test selection passing on the
unmutated source.

## 3. Physical verification items (not run; separate approval)

1. GATT profile and DEVICE_INFO read on the real P4 peripheral through the bleak adapter.
2. Pairing in the bonding window; refusal outside it, observed from the gateway side.
3. Reconnection timing and the reconnect policy against real link loss.
4. COMM_DIAG encryption reporting on a real encrypted link.
5. Battery reading against a reference meter (battery stays uncalibrated until then).
6. Latency from notification to gateway admission: the delivery-delay distribution on the P4 link, to confirm or
   replace the provisional 15 s delivery limit that bounds `TimeEstimate.earliest` (backend-data-contracts.md
   section 5). Until then the limit is an assumption, named so in every estimate that uses it.
7. Device clock rate against a reference over at least one hour, to confirm or replace the provisional 1,000 ppm
   clock-rate tolerance.
8. A reboot and a same-boot reconnect of the real device, to observe the SESSION_START fields that the boot-reuse
   rules rely on (`first_session`, `next_inference_seq`, `next_event_seq`).

None of these may be replaced by simulator results.
