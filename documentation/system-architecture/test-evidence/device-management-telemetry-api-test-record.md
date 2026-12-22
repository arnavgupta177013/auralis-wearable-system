# Device management and live telemetry API: test and reproducibility record

| item | value |
|---|---|
| date | 2026-12-21 |
| branch, base | `feature/device-management-telemetry-api`, from `main` at `29c72bf` (the work is uncommitted, so HEAD is still that commit) |
| host | Windows 11 Home 10.0.26300; AMD64 (12 logical CPUs); PowerShell 5.1 and Git Bash |
| backend environment | `software/backend/.venv` (git-ignored), CPython 3.11.6; dependencies unchanged from `29c72bf` |
| evidence class | **HOST** only: synthetic devices behind an injected fake BLE transport, synthetic application clients through the in-process ASGI transport and a loopback Uvicorn server, isolated temporary encrypted stores. No device, radio, serial port or person; `serve` never receives a transport and physical collection stays refused in code. No restricted research data was accessed |
| scope | the thirteen device operations: feature availability, discovery and scans, registration, listing, retrieval, display-name update, revocation, connection requests, health, capabilities, compatibility and live snapshot; their storage (revision `0003_device_management`), idempotency, cursors, freshness rule and object-level authorisation |
| decision | ADR-B08 amendment and ADR-B11 amendment "device operations" of 21 Dec 2026 ([backend-architecture-decisions.md](../backend-architecture-decisions.md)) |

Nothing here is clinical, regulatory, certification, hardware or production evidence. Values shown as `current` are
current with respect to a synthetic stream on this host only. Network exposure stays refused in code (ADR-B05).

## 1. Dependencies and contracts

| item | value |
|---|---|
| dependencies | **none added or changed**: `requirements/*.txt`, `requirements/*.in` and the dependency declarations of `pyproject.toml` unchanged (the `pyproject.toml` change is lint and type-check configuration only) |
| REST operations | 50 application operations, unchanged in number: **21 served** (8 authentication + 13 device) and **29 planned**; health counted separately. The thirteen moved from the planned to the implemented document with their operation ids, methods, paths, scopes and models unchanged. Implemented document: 23 operations (2 health + 21) |
| schemas | 38 → **45** published schema files (`CapabilityView`, `ConnectionAttempt`, `DeviceRegistration`, `DeviceUpdate`, `DiscoveryState`, `FeatureAvailability`, `ScanRequest`); `ReadinessResponse` changed additively (`application_api` gains `partial`; component `device_management`) |
| realtime messages | 21, unchanged; the realtime stream is still not served |
| error codes | 27, unchanged in code, HTTP status and retryability; 5 more emitted (`idempotency_key_reused`, `cursor_invalid`, `cursor_expired`, `device_not_found`, `device_revoked`) |
| versioning | everything under `/api/v1`; all changes additive |
| schema migration | `0003_device_management` (static DDL, forward only, downgrade refused): `devices.display_name`, `devices.revoked_at` (nullable), table `idempotency_records` with its expiry index |
| contract decisions | the five recorded in the ADR-B08 amendment (closed advertised name, 409 for a second scan, 404 `not_found` for a never-assessed device, readiness `partial`, feature name `device.oxygen_saturation`), plus the stable list order of section 9 |

## 2. Traceability

Status: **met** (implemented and verified by the named tests and mutants), **mechanism** (verified with substituted
principals because every P4 principal is the local operator), **limitation** (documented behaviour, not a defect).

| requirement | component | automated verification | mutants | status |
|---|---|---|---|---|
| every device operation requires a credential and its scope; revocation requires `admin` | `auth/policy.py` (`OPERATION_POLICIES`), `api/devices.py` | `test_device_api.py::test_every_device_operation_requires_a_credential`, `test_writes_need_the_write_scope_and_revocation_needs_admin`, `test_reads_need_only_the_read_scope`; `test_auth_http.py::test_every_served_bearer_operation_refuses_a_client_without_its_scope` (13 new cases) | - | met |
| object-level access: an inaccessible device is answered exactly like an unknown one | `devices/service.py` (`_visible`), `persistence/devices.py` (SQL filter before ordering and limit) | `test_a_restricted_credential_sees_only_its_devices_and_others_as_unknown`, `test_a_restricted_credential_cannot_register`, `test_unknown_and_malformed_device_identifiers` | M198-M201, M233 | mechanism |
| data-origin access for live and health values | `devices/service.py` | `test_values_of_an_origin_the_credential_may_not_read_are_absent`, `test_two_devices_never_mix_their_values` | M231, M236 | mechanism |
| feature availability never claims what this runtime cannot do | `devices/features.py` | `test_feature_availability_reflects_the_running_configuration`, `test_the_feature_matrix_never_claims_what_this_runtime_cannot_do` | M229 | met |
| discovery: AURALIS advertisers only, bounded to 32, expiring 120 s after the scan by the monotonic clock, invalidated by a new scan, one scan at a time | `devices/discovery.py` | `test_a_scan_lists_only_auralis_advertisers_strongest_first`, `test_only_one_scan_runs_at_a_time`, `test_a_new_scan_invalidates_earlier_candidates`, `test_candidates_expire_after_the_scan_by_the_monotonic_clock`, `test_discovery_bounds_and_filters_what_it_lists`, `test_a_scan_that_hangs_is_bounded_and_stop_cancels_it`, `test_a_spawn_refusal_leaves_no_scan_running` | M223-M227 | met |
| no transport: discovery and connection refused, registry readable | `devices/service.py`, `runtime.py` | `test_without_a_transport_the_registry_works_but_discovery_does_not`, `test_without_a_transport_devices_stay_readable_but_cannot_connect`, `test_a_physical_transport_is_refused_at_start` | - | met |
| registration: 201 with `Location`, unique per peer, registry bounded to 64, revoked peer refused with `device_revoked` | `devices/service.py`, `persistence/devices.py`, `api/devices.py` | `test_registration_answers_201_with_location_and_connects`, `test_an_unknown_candidate_is_a_conflict`, `test_the_registry_is_bounded`, `test_registration_is_unique_per_peer_audited_and_bounded` | M230, M232, M235 | met |
| idempotency for registration and revocation: scope by client, operation and key digest; 24 h; same transaction as the change; reuse with another request 422; concurrent duplicates serialised; the key never logged or stored | `devices/service.py`, `persistence/devices.py` | `test_a_repeated_registration_with_the_same_key_creates_one_device`, `test_idempotency_keys_are_bound_to_the_client_and_the_operation`, `test_malformed_idempotency_keys_are_refused`, `test_idempotency_values_are_never_logged_or_stored`, `test_an_expired_idempotency_record_no_longer_replays`, `test_concurrent_duplicates_with_one_key_have_one_effect`, `test_request_digests_ignore_key_order_and_key_digests_hide_the_key` | M202-M206 | met |
| listing: stable order (most recently registered first), keyset cursor bound by HMAC to client, grant and store epoch, 24 h expiry | `persistence/devices.py`, `devices/cursor.py` | `test_devices_are_listed_most_recently_registered_first_in_pages`, `test_device_activity_while_a_client_pages_never_hides_or_repeats_a_device`, `test_cursors_are_bound_to_the_client_and_expire`, `test_cursors_round_trip_and_refuse_every_alteration`, `test_the_scope_digest_depends_on_the_device_set_not_its_order` | M219-M222, M237 | met |
| display names: NFC, no control or invisible characters, clearing allowed | `contracts/device_models.py` | `test_renaming_normalises_and_clearing_works`, `test_display_names_are_normalised`, `test_unsafe_display_names_are_refused` | M228 | met |
| revocation: link withdrawn before `revoked_at` is committed; first time kept; failure reported, never claimed; the gateway and the store refuse a revoked device; a restart does not reconnect it | `devices/service.py`, `gateway/service.py`, `persistence/store.py` | `test_revocation_disconnects_persists_and_is_idempotent`, `test_a_failed_revocation_write_is_reported_and_never_claimed`, `test_a_revocation_racing_a_connection_request_leaves_the_device_revoked_and_unconnected`, `test_the_gateway_itself_refuses_a_revoked_device`, `test_the_gateway_refuses_a_revoked_device_at_the_store`, `test_revocation_keeps_its_first_time_and_idempotency_records_expire`; demo (restart) | M207-M210 | met |
| connection requests: 202 with `accepted` and a reason; no bypass of the reconnect schedule or the gateway limit; 5 s manual cooldown | `devices/service.py` | `test_connection_requests_respect_the_gateway`, `test_the_manual_cooldown_limits_repeated_requests`, `test_the_gateway_device_limit_is_reported_not_bypassed` | M211, M212 | met |
| health, capabilities and compatibility follow the as-built hardware; no battery value without a divider and a fitted battery | `devices/service.py`, `domain/device_status.py` | `test_health_capabilities_and_compatibility_follow_the_as_built_hardware`, `test_the_as_built_board_never_reports_a_battery_value`, `test_capabilities_of_the_as_built_firmware`, `test_a_battery_capability_is_never_supported_on_the_as_built_line`, `test_every_declarable_capability_is_classified_and_refused_ones_are_listed`, `test_a_device_never_assessed_has_no_capabilities_or_compatibility` | M213-M215, M234 | met |
| freshness: `current` only for a value received in this run, within its limit by the monotonic clock, while the gateway admits the same boot and generation; otherwise `stale`; nothing `unavailable` | `devices/live.py`, `devices/service.py` | `test_the_freshness_rule` (parametrised), `test_freshness_limits_follow_the_device_periods`, `test_the_live_snapshot_is_current_only_while_the_link_admits_the_same_boot`, `test_the_inference_value_expires_by_the_monotonic_clock`, `test_a_new_session_never_shows_the_previous_sessions_values`, `test_a_tracker_overflow_falls_back_to_stale_values_until_new_records`, `test_a_late_older_window_never_replaces_a_newer_one` | M216-M218 | met |
| fail closed on storage: no volatile registry; 503 (not retryable without storage, retryable on a failing read) | `devices/service.py` | `test_without_storage_the_registry_answers_503_not_retryable`, `test_a_failing_store_read_answers_503_retryable`, `test_an_open_store_is_required_for_the_registry` | - | met |
| rate limits and bounded shutdown | `auth/policy.py`, `devices/service.py`, `runtime.py` | `test_device_writes_are_rate_limited`, `test_shutdown_closes_connections_and_reports_nothing_unfinished`, `test_a_stop_reports_what_did_not_end_and_later_operations_are_refused`, `test_a_failed_purge_is_counted_and_left_for_the_next_interval` | - | met |
| migration of a populated database | `0003_device_management.py` | `test_the_device_management_revision_migrates_a_populated_database`; `test_auth_persistence.py` (downgrade helper and schema comparison updated) | - | met |
| compatibility after a link ends is eventually consistent (the previous report or 404 until ingestion commits the new one) | `devices/service.py` | `test_a_device_that_later_declares_an_incompatible_configuration` | - | limitation (documented in the API contract and the frontend guide) |
| no credential, refresh cookie, ticket, enrolment code, idempotency value or raw physiological value in logs | `observability.py` (redaction), `devices/service.py` (log events carry ids and reasons only) | `test_idempotency_values_are_never_logged_or_stored`; demo log check (section 8) | - | met |

## 3. Test suite

**1 496 tests** (baseline at `29c72bf`: 1 346):

- 137 in two new files: `tests/test_device_api.py` (87, HTTP through the application with the fake transport and
  an encrypted store) and `tests/test_device_units.py` (50, repository, discovery, cursor, freshness, features,
  display names, service edge cases). Shared fixtures: `tests/_devices.py` (an advertising fake transport and a
  client factory; tests that measure rate limits use the production limits).
- 13 new cases of an existing parametrised test (`test_every_served_bearer_operation_refuses_a_client_without_its_scope`).
- Seven existing files updated for the intended change, none weakened: the planned and implemented operation
  counts and paths (`test_contracts.py`, `test_auth_policy.py`), probes of a still-planned path (`/api/v1/sessions`
  instead of `/api/v1/devices` in `test_auth_http.py`, `test_auth_policy.py`), readiness (`test_http_api.py`:
  `application_api` `partial`, `device_management` disabled and not required without storage), and the schema
  revision (`test_persistence_migrations.py`, `test_telemetry_services.py`, `test_auth_persistence.py`, whose
  downgrade helper now also undoes `0003` and whose schema comparison names the objects `0003` adds).

Final run with coverage (final source, 2026-12-21 15:36 UTC): **1 496 passed in 405.8 s**, no failure, error, skip
or rerun. (The same run before `devices/__init__.py` was added, section 9: 1 496 passed in 409.5 s, identical coverage.)

## 4. Coverage

coverage.py branch mode, subprocesses combined, the full suite. Totals: statements 8 889 of 8 964 (98.9 %), branches
1 905 of 1 946 (**97.9 %**). Every one of the 57 critical files is at least 92 % branch-covered; the lowest is
`ble/gate.py` at 93.5 %, unchanged by this work.

| file | branches | first measurement | final |
|---|---|---|---|
| `api/devices.py` | 14 | 100 % | 100 % |
| `devices/cursor.py` | 8 | 100 % | 100 % |
| `devices/discovery.py` | 32 | 93.8 % | 100 % |
| `devices/features.py` | 4 | 100 % | 100 % |
| `devices/live.py` | 8 | 87.5 % | 100 % |
| `devices/service.py` | 132 | 89.6 % | 99.2 % |
| `persistence/devices.py` | 26 | 88.5 % | 100 % |

The first measurement was below 92 % for three files. Tests were added for the uncovered behaviour (a stop that
does not finish, a failed purge, no gateway, a scan that ends after the service closed, repository edge cases,
unclassified capabilities), and one unreachable branch (`CAPABILITY_CLASSES.get` returning nothing for a name the
device information model already restricts) was removed; a test now proves that every declarable capability is
classified. The remaining uncovered lines in `devices/*` and `api/devices.py` are defensive guards against states the
callers cannot produce.

## 5. Mutation check

`tools/mutation_check.py` now holds **237 mutants**; 40 are new (M198-M237, listed below). Each copies `src/` to a
temporary directory, applies one textual change and runs the tests that must catch it; the working tree is
compared before and after.

| mutant | file | rule disabled |
|---|---|---|
| M198 | `devices/service.py` | a device outside the credential's grant is served |
| M199 | `devices/service.py` | the device list ignores the credential's device grant |
| M200 | `devices/service.py` | discovery discloses a registered device the credential may not see |
| M201 | `devices/service.py` | a credential restricted to some devices registers a new one |
| M202 | `devices/service.py` | an `Idempotency-Key` reused with another request replays the first result |
| M203 | `devices/service.py` | an `Idempotency-Key` is never found again |
| M204 | `devices/service.py` | concurrent requests with one key are not serialised |
| M205 | `devices/service.py` | idempotency records outlive their 24-hour window |
| M206 | `persistence/devices.py` | an expired idempotency record still replays |
| M207 | `devices/service.py` | revocation leaves the device connected |
| M208 | `persistence/devices.py` | a repeated revocation rewrites the first revocation time |
| M209 | `gateway/service.py` | the gateway connects a revoked device when asked directly |
| M210 | `persistence/store.py` | the store reports a revoked device as active to the gateway |
| M211 | `devices/service.py` | manual connection requests bypass the cooldown |
| M212 | `devices/service.py` | a connection request interferes with a link the gateway already manages |
| M213 | `devices/service.py` | a battery value is reported for a board without a battery divider |
| M214 | `devices/service.py` | a battery value is reported for a not-fitted or unknown battery |
| M215 | `devices/service.py` | the capability view presents battery sensing on the as-built board |
| M216 | `devices/live.py` | a value of another boot is reported current |
| M217 | `devices/live.py` | an old value is reported current |
| M218 | `devices/live.py` | a value is reported current while no admitting link exists |
| M219 | `devices/cursor.py` | a forged or altered cursor is accepted |
| M220 | `devices/cursor.py` | a cursor of another client or grant is accepted |
| M221 | `devices/cursor.py` | an expired cursor is accepted |
| M222 | `devices/cursor.py` | cursors are not bound to the client |
| M223 | `devices/discovery.py` | foreign advertisers are listed as AURALIS candidates |
| M224 | `devices/discovery.py` | discovery lists an unbounded number of candidates |
| M225 | `devices/discovery.py` | discovery candidates never expire |
| M226 | `devices/discovery.py` | a new scan keeps the previous scan's candidates valid |
| M227 | `devices/discovery.py` | a scan cancelled before it ran stays reported as scanning |
| M228 | `contracts/device_models.py` | display names may carry control or invisible characters |
| M229 | `devices/features.py` | a feature is reported available although its store is not |
| M230 | `persistence/devices.py` | the device registry is unbounded |
| M231 | `devices/service.py` | live and health views show values of an origin the credential may not read |
| M232 | `api/devices.py` | a registration answers without the `Location` of the new device |
| M233 | `api/devices.py` | an inaccessible device is distinguishable from an unknown one |
| M234 | `devices/service.py` | a device is reported streaming regardless of the gateway |
| M235 | `devices/service.py` | registering a revoked device again is reported as an ordinary duplicate |
| M236 | `devices/service.py` | the live view shows a value of another recording session or origin |
| M237 | `persistence/devices.py` | the device list is ordered by a key that changes while a client pages |

First run of M198-M236: 37 of 39 killed. M218 survived because no test had a value without a boot while no link
admitted; a parametrised case was added. M229 as first written (`else:` → `elif True:`) was an equivalent mutant
and was redefined to remove the store condition. Both were killed on the rerun. M237 was added with the pagination
fix (section 9).

**Full campaign on the final source** (2026-12-21, 15:43-16:09 UTC, nothing else running): **237/237 mutants
killed**, none invalid or timed out; the working tree unchanged (260 files hashed before and after). The same result
before `devices/__init__.py` was added (14:19-14:45 UTC, 259 files).

## 6. Static analysis, audit, configuration

| check | result |
|---|---|
| `ruff check .` | no findings |
| `ruff format --check .` | 148 files formatted |
| `mypy src tools` (strict) | no issues in 90 source files |
| `bandit -c pyproject.toml -r src tools` | no findings (low 0, medium 0, high 0); 21 530 lines; nothing suppressed in `src`; in `tools` 13 `# nosec` lines (15 specific test ids): the 11 of the baseline and 2 in `tools/device_api_benchmark.py` (B404 for the `subprocess` import; B603 for starting this interpreter with fixed arguments and no shell, one child process per section, as `tools/auth_benchmark.py` does) |
| `pip_audit --require-hashes --disable-pip --no-deps` on `runtime.txt`, `development.txt`, `ble.txt` | no known vulnerabilities in any of the three (2026-12-21); no dependency changed |
| `pip check` | no broken requirements |
| `check-config` | exit 0 with the defaults; a non-loopback bind host is refused with exit 2 |
| `export-contracts --check` | exit 0 after regeneration |
| BLE reference client | 5 tests OK in its own environment; `pip freeze --all` digest `f68fbd57…d6da` identical before and after, and identical to the earlier records |
| repository hygiene | 57 changed or new files (33 modified, 24 new), all under `software/backend` and `documentation/system-architecture`; `git diff --check` clean; no personal paths, informal development labels, personal names or competition names in changed files; no database, key ring, credential, benchmark report, virtual environment, build folder or cache in the change set; nothing staged |

## 7. Benchmarks

`tools/device_api_benchmark.py` measures every device operation through the real application stack (ASGI
transport for the in-process sections, a loopback `serve`-equivalent Uvicorn process for the runtime section)
with synthetic devices and isolated encrypted stores. The thresholds were written to a file at
2026-12-21T13:51:03Z before any measurement and were not changed afterwards. Those taken from the architecture and
the earlier benchmarks: REST P95 ≤ 100 ms; zero lost, duplicate or conflicting records; notification-to-commit P95
≤ 1 s and maximum ≤ 2 s; P95 increase ≤ 50 ms under representative added load; peak working set ≤ 300 MB; the
contract bounds (in-flight 32, production rate limits, 32 candidates, 64 devices). Provisional engineering
thresholds of this benchmark (marked `_P` in the results): revocation P95 ≤ 1 s, restart to ready ≤ 5 s, event-loop
lag P99 ≤ 100 ms, synthetic emission delay P95 ≤ 50 ms, CPU fraction ≤ 0.25 under representative load.

Sections: sequential latency of every operation and of every class of rejected request (unauthenticated, missing
scope, inaccessible device, malformed input, conflicts); concurrency at 1-16 clients, several authenticated clients
and the in-flight bound; the production rate limits; an inventory of 64 registered devices with pagination;
candidate accumulation and expiry; concurrent registration and concurrent idempotent replay; revocation during live
polling; repeated polling with memory, row counts and database growth; restart on the same store and shutdown;
telemetry interference (A: four synthetic devices without API load; B: representative authenticated device and live
requests under the production limits; C: sustained concurrent API activity beyond representative load).

The telemetry sections record, per window, the scheduled emission time, the actual emission time (and so the
emission delay of the synthetic source), notification-to-commit and scheduled-to-commit latency, so that a delayed
synthetic emission is distinguishable from delay in ingestion or persistence. They also record completeness,
stored, duplicate and conflicting records, gaps, queue peaks and saturation, writer wait and run time per kind of
job (telemetry, device, authentication, other) with every job over 1 s listed, writer utilisation and event-loop
lag.

Three smoke runs during development are kept as raw results with their explanations (the first stopped at the
inventory section because registered peers kept advertising; the second hit the production enrolment and write
limits in the representative section, which then used raised enrolment limits and spaced registrations; the third
met every verdict on a short telemetry duration). They are not final measurements.

**Final measurements:** two runs on 2026-12-21, 15:03-15:32 UTC, telemetry phases of 3 minutes, nothing
else running. **Every verdict was met in both runs** (35 per run). Run 1 / run 2:

| measurement (in-process unless stated) | threshold | run 1 | run 2 |
|---|---|---|---|
| worst sequential P95 of the thirteen operations (`list_devices`, limit 50, 30 devices) | ≤ 100 ms | 24.1 ms | 17.3 ms |
| other sequential P95: features, discovery, scan acceptance, retrieval, health, capabilities, compatibility, live, connection request (busy) | ≤ 100 ms | 1.8-3.4 ms | 1.7-3.3 ms |
| registration (30 distinct) / replay / display-name update | ≤ 100 ms | 10.3 / 3.2 / 6.2 ms | 9.3 / 3.2 / 6.1 ms |
| revocation (not connected / streaming / replay) | P95 ≤ 1 s (`_P`) | 8.8 / 8.8 / 4.2 ms | 8.8 / 8.8 / 3.9 ms |
| worst rejection P95 (401, 403, 404 unknown and inaccessible, 400 cursor, 422 key reused, 409 revoked) | ≤ 100 ms | 2.8 ms | 2.8 ms |
| live snapshot at 16 concurrent clients | P95 ≤ 100 ms | 62.0 ms | 64.4 ms |
| in-flight bound: 48 concurrent clients | excess refused with `Retry-After` | 32 × 200, 1 968 × 503, all with `Retry-After` | same |
| production rate limits: 80 reads / 12 writes in a burst | 40 + refill / 4 + refill | 44 accepted, 36 × 429 / 4 accepted, 8 × 429, every 429 with `Retry-After` | same |
| 16 concurrent registrations / 16 concurrent requests with one key | one device each / one device | 16 devices / 1 device, 15 replays | same |
| inventory of 64: one page of 64, P95 / 65th registration / traversal with limit 7 | ≤ 100 ms / 409 / complete, in order | 38.2 ms / 409 / 64 of 64 in order | 37.3 ms / 409 / 64 of 64 |
| restart on the same store: ready / stop | ≤ 5 s (`_P`) / ≤ 10 s | 0.135 s / 0.041 s; 64 registered, 8 revoked, 0 connected | 0.151 s / 0.042 s |
| expired idempotency records purged | all | 72 → 0 in 3.9 ms | 72 → 0 in 4.2 ms |
| candidates: 304 advertisers per scan, 20 scans | ≤ 32 listed; none after expiry | 32 per scan; 0 after expiry; working set flat (92.6-92.7 MB) | same |
| revocation while 8 clients poll | P95 ≤ 1 s (`_P`); no link left | 36.1 ms; polling 248 × 200; no link left; live view `disconnected`/`stale` | 24.0 ms; 256 × 200 |
| 5 000 polls of the live snapshot: P95 / memory growth | ≤ 100 ms / ≤ 25 MB | 3.5 ms / 0.7 MB | 3.4 ms / 0.6 MB |
| peak working set of any section | ≤ 300 MB | 105.2 MB | 105.3 MB |
| runtime server (Uvicorn, loopback, production limits): worst P95 / stop | ≤ 100 ms / ≤ 10 s | 14.7 ms (`update_device`) / 0.218 s | 16.7 ms / 0.236 s |

Telemetry interference, four synthetic devices, 144 windows per phase:

| phase | API load | complete, duplicates, gaps, lost | notification-to-commit P95 / max | scheduled-to-commit P95 / max | emission delay P95 | loop lag P99 | longest writer job | CPU (one core) |
|---|---|---|---|---|---|---|---|---|
| A, run 1 | none | 144/144, 0, 0, 0 | 0.288 / 0.306 s | 0.299 / 0.316 s | 14.0 ms | 17.9 ms | 51.9 ms | 0.012 |
| A, run 2 | none | 144/144, 0, 0, 0 | 0.285 / 0.294 s | 0.294 / 0.299 s | 11.2 ms | 18.5 ms | 47.5 ms | 0.011 |
| B, run 1 | 4 clients, production limits | 144/144, 0, 0, 0 | 0.288 / 0.306 s | 0.288 / 0.319 s | 15.9 ms | 25.8 ms | 37.7 ms | 0.064 |
| B, run 2 | 4 clients, production limits | 144/144, 0, 0, 0 | 0.294 / 0.319 s | 0.301 / 0.319 s | 17.0 ms | 19.0 ms | 39.5 ms | 0.044 |
| C, run 1 | 16 clients, raised limits | 144/144, 0, 0, 0 | 0.342 / 0.452 s | 0.339 / 0.459 s | 6.1 ms | 17.4 ms | 95.7 ms | 1.365 |
| C, run 2 | 16 clients, raised limits | 144/144, 0, 0, 0 | 0.333 / 0.341 s | 0.337 / 0.342 s | 9.6 ms | 15.8 ms | 98.1 ms | 1.355 |

Representative load changed the notification-to-commit P95 by −0.3 ms and +8.6 ms (threshold ≤ 50 ms); the API
P95 under it was at most 18.5 ms. Under stress, 2 786 and 2 820 device writer jobs ran beside the telemetry jobs
(writer utilisation 0.07, longest device job 49.9 ms), the ingestion queue peaked at 3 of 1 024 and the gateway
notification queue at 4 of 256, with no saturation or overflow, and the API P95 was 25-65 ms per operation. The
emission delay of the synthetic source stayed below 18 ms (P95) in every phase, so the latencies above are
ingestion and persistence, not a delayed source. No writer job of any kind lasted 1 s or more in any final run.

**Beyond the thresholds.** The 100 ms target was fixed for 16 concurrent clients. At the in-flight bound itself (32
concurrent clients on one event loop) the live snapshot P95 was 118.6 and 118.8 ms. Throughput stayed constant at
about 330 requests/s from 1 to 32 clients, so latency grows with queueing in proportion to the number of clients.
This is recorded as observed, not as a threshold result; 32 simultaneous pollers is well beyond the P4 deployment
of one operator console.

**Kept raw results.** All in the evidence archive outside the repository: the thresholds file, the three smoke runs
(not final, explained above), the two final runs, and one rerun of the `operations` section after the label of
`start_scan_completion` was corrected (section 9). The final runs carry the old label text; their numbers are
unaffected.

**The 21.3 s authentication writer job.** The authentication stress benchmark of 20 Dec 2026 recorded one writer
job of 21.3 s ([authentication record](authentication-authorization-test-record.md), sections 11.9 and 12.4). It is
kept as recorded; its cause is not established, and nothing measured here establishes one. No writer job lasted 1 s or more in any final run (longest: telemetry 98.1 ms, device 49.9 ms,
authentication 9.7 ms). That the job did not recur here is not evidence about its cause.

These are measurements on one development machine with synthetic load, not hardware, capacity or clinical
performance.

## 8. Reproducibility

**Loopback demonstration** (`tools/device_api_demo.py`). A Uvicorn server on a free `127.0.0.1` port with the
`serve` limits, the real `create_app` with default settings plus an isolated encrypted store, the production rate
limits, JSON logs at DEBUG through the real redaction filter, and an injected fake transport with two synthetic
AURALIS devices and one foreign advertiser. It walks health, enrolment of an administrator and a read-only client,
features, discovery, registration with idempotent replay and key reuse, listing in pages, retrieval and rename,
health, capabilities and compatibility, live values as they become current, busy, stale after a dropped link and
current again after reconnection, revocation (refused for the read-only client, replayed, then 409 for further
operations and for re-registration), shutdown and restart on the same store (nothing reconnects automatically,
values are not current until a connection is requested, the revoked device stays revoked), and logout. It then
searches the whole log for every secret value it handled (access credentials, refresh cookies, enrolment
codes, idempotency keys, a list cursor), with a device id as a positive control that must appear, and checks that the
BLE library was not imported. Final source: **62 of 62 checks passed** in 14 steps, exit 0 (also before
`devices/__init__.py` was added).

**Fresh hash-locked environment** (2026-12-21, final source, after `devices/__init__.py` was added). A new environment outside the repository
(`py -3.11 -m venv`), `pip install --require-hashes --no-deps -r requirements/development.txt`, then the BLE
reference client and the backend installed editable without dependencies (`--no-deps --no-build-isolation`).
`pip check`: no broken requirements; 78 distributions. Then `python -m pytest -q` three times in a row, with
nothing changed between runs:

| run | start (UTC) | result | duration |
|---|---|---|---|
| 1 | 16:09:54 | 1 496 passed | 294.3 s |
| 2 | 16:14:53 | 1 496 passed | 276.2 s |
| 3 | 16:19:32 | 1 496 passed | 271.3 s |

There were no failures, errors, reruns or skips, and the environment was deleted afterwards. (The same three runs
before `devices/__init__.py` was added: 1 496 passed each, 314.1 s, 311.1 s and 306.3 s.)

**Runtime-only environment** (the README procedure, with its folders outside the repository; run on the source
before and after `devices/__init__.py` was added, with the same results; the final wheel lists the six modules of
`auralis_backend/devices/`, `__init__.py` included). Wheels of the two
local packages built with the development environment, then `venv --without-pip`, the runtime lock with
`--require-hashes --no-deps`, then the two wheels. Results:

- `pip check`: no broken requirements. 23 distributions: the 21 runtime pins and the two local packages; no pip
  (not importable), setuptools, wheel, test or analysis tool, and no BLE library.
- `check-config`: exit 0.
- `serve` on loopback, once with storage disabled and once with an isolated encrypted store, driven by a standard
  library client (31 checks, all passed):
  - readiness 200 with `application_api` `partial`; `device_management` disabled without storage and ready with
    it; `ble_transport` disabled in both (`serve` has no transport).
  - `/api/v1/devices` without a credential: 401. Enrolment through the console code: 202, then 201.
  - Features: 200; nothing reported `available` without storage, some features `available` with it; in both,
    other features `requires_physical_verification`, `requires_backend`, `requires_firmware` or `roadmap`.
  - Discovery: 200 with the adapter `unavailable`; a scan: 409 `conflict`.
  - Without storage, the registry: 503 `service_unavailable`, not retryable; an unknown device: 503.
  - With storage: an empty list (200), registration of an unknown candidate 409 `conflict`, an unknown device 404.
  - Stop with CTRL_BREAK: exit 0 in both configurations. The enrolment code appeared on standard output only; the
    access credential did not appear in either log.
- The environment, the wheels and the `build/` folders that the wheel build creates in both package folders were
  deleted afterwards.

**Protected artifacts:** The untracked
`software/ml-models/wesad_edge_model/results/metrics/embedded_gating_evaluation_summary.json` was neither modified
nor staged. Its SHA-256 is `89DDCE2BF49D9420AA89645AAE9398FE216DB8C1383425EA710822509FC488B8`, as expected. The
341-file protected manifest recorded before the authentication work verified 341/341 on the final source. No tracked
file outside `software/backend` and `documentation/system-architecture` differs from `29c72bf` (all 599 tracked files
compared with hashes taken at the start). The shared ML environment, the global Python installation and the BLE
reference-client environment were not modified (that client's `pip freeze --all` digest is unchanged and its 5
tests pass, section 6). No device was used, no adapter or serial port was opened and no firmware was flashed.

**Commands** (from `software/backend`, development environment):

```powershell
.\.venv\Scripts\python.exe -m coverage erase
.\.venv\Scripts\python.exe -m coverage run -m pytest -q
.\.venv\Scripts\python.exe -m coverage combine
.\.venv\Scripts\python.exe -m coverage report
.\.venv\Scripts\python.exe tools\mutation_check.py
.\.venv\Scripts\python.exe tools\device_api_benchmark.py --telemetry-minutes 3 --out "$env:TEMP\device-bench.json"
.\.venv\Scripts\python.exe tools\device_api_demo.py
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m ruff format --check .
.\.venv\Scripts\python.exe -m mypy src tools
.\.venv\Scripts\python.exe -m bandit -c pyproject.toml -r src tools
.\.venv\Scripts\python.exe -m auralis_backend export-contracts --check
```

## 9. Defects found and fixed during verification

| defect | found by | fix | regression test |
|---|---|---|---|
| `list_devices` paged on `last_seen_at`, which ingestion updates with every admitted record: a device that became active between two page requests was skipped (observed: limit 1, the second page empty although `has_more` was true). This contradicted the contract's "ordered by a stable key" | the loopback demonstration | order and cursor key are (`registered_at` desc, row id desc), fixed at registration; the cursor no longer carries last-seen fields; API contract and frontend guide updated (clients that want activity order sort a fetched page) | `test_device_activity_while_a_client_pages_never_hides_or_repeats_a_device`; M237 |
| a feature name `device.spo2` did not match the contract's feature-name pattern | contract tests | `device.oxygen_saturation` | `test_every_example_conforms_to_its_published_schema`, feature tests |
| the device view read connection state, identity and report in separate steps and could combine two moments | review while writing the API tests | one atomic read | the device API tests of registration, connection and live values |
| a scan cancelled before its first step stayed reported as scanning; refusals to start a scan were not mapped | unit tests | the scan state settles on every exit; a second scan and a refused start both answer 409 `conflict`, each with its own message ("already running", "could not be started; retry shortly") | `test_a_spawn_refusal_leaves_no_scan_running`; M227 |
| three test gaps: freshness without a boot on either side (M218 survived) and an equivalent mutant (M229) | the mutation run of M198-M236 | parametrised case added; M229 redefined | M218, M229 killed |
| three critical files under 92 % branch coverage and one unreachable branch | the first coverage measurement | tests added; branch removed | section 4 |
| the benchmark labelled `start_scan_completion` "request to the end of the 1 s background scan", but the fake transport answers at once, so the series measures the service's own overhead (about 2 ms), not a scan's duration | review of the final benchmark results | label corrected in the tool; the `operations` section rerun with the new label | the rerun's result (kept) |
| `devices/` had no `__init__.py` and was an implicit namespace package (it was packaged, because `packages.find` includes namespace packages, and worked); every other package of the backend is a regular one | the final repository inventory | `devices/__init__.py` with a module docstring; the whole verification of section 3 to 8 repeated on the result (benchmarks excepted: a docstring cannot change performance) | full suite, coverage, mutation, fresh environments, runtime-only wheel listing |

## 10. Residual risks and limitations

- **No physical evidence.** Every device, advertisement, link and record is synthetic. Behaviour with the real radio,
  adapter and firmware is unverified; feature availability reports `requires_physical_verification` where it
  applies.
- **Restricted principals are tested, not used.** Every P4 principal is the local operator with access to all
  devices and origins; device- and origin-level restriction is verified with substituted principals only.
- **Compatibility after a link ends** is eventually consistent: until ingestion commits the report of the ended
  link, `get_device_compatibility` shows the previous report, or 404 if there was none.
- **No automatic reconnection after a restart.** Registered devices stay disconnected until a client requests a
  connection; this keeps a revoked device from reconnecting but means a restart interrupts collection.
- **Restore requires reauthorisation** (since the corrections of section 11): every restored registration that is
  not revoked must be registered again before it connects. A device revoked after the backup was taken is among
  them: an operator who registers it again trusts it again, because the backup cannot know about that revocation.
- **Discovery lists AURALIS advertisers only**; foreign advertisers are counted, not listed, because the published
  candidate model cannot represent them.
- **The idempotency window is 24 h** and only successful outcomes are recorded; a retry after a failure executes
  again (the failure had no durable effect).
- **Host measurements** on one development machine (section 7); nothing here is hardware or clinical performance.

## 11. Independent source review corrections (22 Dec 2026)

An independent review of the source raised eight findings (A-H). Each was investigated against the code; every
confirmed defect was reproduced first by a regression test run against the uncorrected source (the current tests
with the uncorrected `src/` on the import path, the import location checked), then fixed with the smallest change.
Failures caused only by a changed internal interface (a new attribute, return value or counter) are listed
separately and not counted as reproductions.

| finding | disposition | defect (uncorrected source) | correction | regression tests | uncorrected run |
|---|---|---|---|---|---|
| A delayed telemetry freshness (high) | confirmed | `LiveTracker.observe` estimated the receipt as "now minus the wall-clock delay, capped at 5 s": a value delivered 20 s before it reached the tracker was treated as 5 s old, and a backward wall-clock step made values younger | the transport callback stamps a monotonic arrival before any queue; held records keep the earliest arrival of their hold; the instant travels in memory to the committed record (never stored); a value without it is never current; the cap and the tracker's clocks are removed, limits unchanged | `test_device_freshness.py` (17) | 7 behavioural failures (`current` where `stale` is due), 3 interface-only, 7 passed on both |
| B live/health consistency (high) | confirmed | freshness was computed, then the open gap (live) or the stored report (health) was awaited, then the connection state read: a disconnect, revocation, reboot, reconnection or shutdown during that await produced `current` beside a non-admitting state, an old boot's value as current, or an earlier connection's report | `_observe`: all store reads first, then one synchronous block reads tracked values, state, admitting boot, limits, live report and clock; one bounded repeat of the store reads if a value vanished meanwhile | `test_device_consistency.py` (10, deterministic barriers on the repository calls) | 6 failed (5 behavioural; the tracker-overflow case shows an intended change of observation point), 4 passed |
| C device trust after restore (high) | confirmed | a restore brought back the registry as the backup held it: a device revoked after the backup was accepted for connection (202), and the backup's idempotency records stayed replayable | a restore marker applied at the first open after migration: unrevoked registrations require reauthorisation (new nullable column in `0003_device_management`), idempotency records deleted, revocations kept, storage event `device_trust_reset`; connection requests answer 409 `conflict` and the gateway refuses; registering the same advertiser again reauthorises it with the same `device_id` | `test_device_restore.py` (10) | 10 failed (behavioural: connection accepted, re-registration refused, record kept; plus the absent column) |
| D gateway withdrawal and shutdown (medium-high) | confirmed | `remove_device` forgot the worker before it ended (a worker still closing, or still running after cancellation, was invisible and a second worker for the same peer could start); `add_device` did not re-check the gateway state after its store await (a device connected after `stop`); `stop` reported clean although workers had to be cancelled; `_withdraw` ignored the result | workers stay tracked until their tasks end; `_join` reports workers that did not end by themselves; `add_device` re-checks the running state; `stop` returns the unfinished slots and logs a warning; the revocation is still recorded and the unfinished withdrawal logged and counted | `test_gateway_lifecycle.py` (14); probe `D_add_during_stop.py` | 11 failed, 3 passed (behavioural: untracked worker x2, second worker allowed, cancelled shutdown reported clean, device connected after stop; the rest interface-only) |
| E idempotency contract (medium-high) | confirmed as a contract inconsistency; behaviour kept | the generic contract and the OpenAPI header said a replay "returns the first result" and the threat model "replays the stored response"; the implementation answers the first status with the current representation; "keyed SHA-256" described an unkeyed, domain-separated digest | wording aligned in the API contract, the OpenAPI descriptions (regenerated), the threat model, the architecture and the ADR-B11 amendment (choice 23) | `test_device_idempotency.py` (11) | 11 passed (characterisation; no behavioural defect) |
| F cancellation and ownership (medium-high) | confirmed | a cancelled request released its device lock, idempotency lock and in-flight count while its submitted write still ran: a same-key retry ran as a new request and answered 409 instead of a replay, `stop` reported clean with a write in flight, and a write queued behind another was dropped or not depending on timing | `_owned`: a submitted write is awaited to its end before the cancellation propagates | `test_device_cancellation.py` (7) | 4 failed (all behavioural), 3 passed |
| G pagination (documentation) | documented, unchanged | - | order, tie-break, cursor bindings, expiry, restore, clock correction, final page, cursor contents; the client rule that sorting a page is not a global sort | existing listing tests | - |
| H discovery and deployment (documentation) | documented, unchanged | - | the name filter against BLE v1.3, the firmware and the P4 build (name in the scan response: physical scanning must be active, NOT RUN); a name grants no trust; identifiers; capacity counting revoked registrations; no fabricated transport | existing discovery tests | - |

Changed tests (internal interfaces only): the callback hand-off and queue items carry the arrival instant
(`test_gateway_callbacks.py`, `test_gateway.py`); `DeviceRepository.register` returns `(row, reauthorised)` and the
schema tests know the third `0003` column (`test_device_units.py`, `test_auth_persistence.py`); a fake gateway's
`stop` returns its unfinished slots (`test_device_units.py`). No assertion about behaviour was weakened.

Mutation: M123 and M207 were re-anchored to the corrected code (same rules). Twenty new mutants, M238-M257, cover the
receipt instant, held records, missing receipts, the observation point and its repeat, the trust reset, the gateway's
withdrawal, admission and stop reporting, replay and window boundary, and owned writes. A first M255 (a replay that
skips the access check) survived and was found equivalent: both keyed operations check access before the
idempotency step. It was replaced and is not counted.

Verification of the corrected tree (same host, nothing else running; benchmarks last):

| check | result |
|---|---|
| full suite under coverage | 1 565 passed (1 496 before the corrections; 69 new tests) |
| coverage | statements 99.15 %, branches 97.94 % (98.94 % and 97.89 % before); critical files: `devices/service.py` 98.7 %, `gateway/service.py` 97.5 %, `persistence/store.py` 97.6 %, `ingestion/service.py` 99.3 %, `devices/live.py`, `devices/cursor.py`, `devices/discovery.py`, `persistence/devices.py`, `api/devices.py` 100 % branch |
| mutation | 257/257 killed; working tree unchanged (266 files hashed by the tool; the content digest of every changed file identical before and after the run) |
| static | ruff and format clean (154 files), mypy strict clean (90 files), bandit 0 issues, `export-contracts --check` exit 0, `pip check` clean, pip-audit of runtime, development and BLE locks: no known vulnerabilities, `check-config` exit 0 |
| fresh hash-locked environment | 3 runs x 1 565 passed; environment deleted afterwards |
| runtime-only install | wheel with the `devices` package; 31/31 runtime checks |
| loopback demonstration | 14/14 steps passed |
| BLE reference client | 5 tests OK; its environment unchanged (same freeze digest before and after) |
| targeted delayed ingestion and publication | freshness and consistency tests 3 x 27 passed |
| benchmarks (2 runs, 3-minute telemetry, thresholds unchanged) | 35/35 verdicts met in each run; telemetry complete in every profile (144/144 windows, no loss, gap or duplicate); emission delay p95 9.5-23.6 ms (limit 50); notification-to-commit p95 at most 0.37 s (limit 1 s); 16 concurrent live readers p95 74.0 and 90.2 ms (limit 100; 62.0 and 64.4 ms before the corrections: met, with narrower headroom; the share due to the single observation point and the share due to run-to-run variation on this host were not separated) |

Owner decision (22 Dec 2026): the additive `reauthorisation_required` field was approved and implemented; see
section 12. The coverage row above lists the device-related critical files only; section 12 gives the whole
critical-file population.

## 12. `reauthorisation_required` response field (22 Dec 2026)

**Change.** `RegisteredDevice` and `DiscoveredCandidate` gain the required, response-only Boolean
`reauthorisation_required` (owner-approved; application-api-contract.md section 1.2, ADR-B11 amendment
"reauthorisation field"). It is derived in `devices/service.py` (`needs_reauthorisation`: the registration carries the
restore mark `reauthorisation_required_at` and is not revoked) by `view`, which every device representation uses
(listing, retrieval, registration, update, revocation, idempotency replay), and by `discovery_state` for a candidate
whose registration the caller may access; inaccessible registrations are still omitted from discovery. No column,
operation or persistent state was added. The request models refuse unknown fields, so supplying the field answers
422 `request_validation_failed`. The connection refusal (409 `conflict`) and the gateway's refusal are unchanged and
independent of the field.

**Contracts.** Regenerated with `export-contracts`: `RegisteredDevice.schema.json`, `DiscoveryState.schema.json` and
`implemented-v1.json` each gain the property in `properties` and `required` (both schemas keep
`additionalProperties: false`); nothing else changed and `planned-v1.json` is identical. 50 operations (21 served,
29 planned), unchanged. Consumers regenerate both types; frontend examples of the six states are in
frontend-device-integration.md section 6.1 and are validated against the schemas by a test.

**Tests.** `test_device_reauthorisation_field.py` (18): the derivation table; fresh registration (every
representation and an unregistered candidate false); disconnected registration; restarts without a restore;
restored registrations (true in detail, list, candidate and after a rename, across two restarts, with the 409
unchanged and compatibility never "verified"); reauthorisation of the same device (same `device_id`, records and
recording sessions kept, false everywhere, still false after a restart); a registration revoked before the backup
(false, revoked, re-registration refused); a restored registration revoked afterwards (false with the stored mark
still present, replay, restart); replays before the restore, across it (the backup's record is gone: the key starts
a new request that reauthorises) and after a later revocation; restricted principals (no candidate, no value, 404;
with access, true); the field refused in registration and update bodies; two concurrent re-registrations with
concurrent readers (one 201, one 409, no reader sees true again after false) and a concurrent revocation and rename;
the published schemas; the frontend examples. Run against the source before the change (the change's helper stubbed
so the module imports): 17 failed, 1 passed (the examples test reads only repository files).

**Mutation.** M258-M264: a revoked marked registration reported as requiring reauthorisation; the mark never
reported; the device view without the mark; the candidate without the mark; the candidate of a revoked registration
offered the recovery path; the device view reporting the raw mark; discovery disclosing an inaccessible marked
registration. All seven killed by behavioural failures of the new tests; M1-M257 unchanged.

**Critical-file coverage accounting (correction).** The population is every measured file matching the critical
list of the verification strategy (57 files in section 4; 58 now, the docstring-only `devices/__init__.py` being
measured, no branches). The statement that every critical file is at least 97.5 % branch-covered was wrong: it
described the device-related files of section 11 only. Measured on the tree verified in section 11: `ble/gate.py`
157/168 (93.45 %, unchanged since section 4; not touched by this milestone), `settings.py` 23/24 (95.83 %),
`ble/compatibility.py` 85/88 (96.59 %); every other critical file at least 97.5 %; the population 1 876/1 904
(98.53 %). The requirement (each file at least 92 %) is met; nothing improved `ble/gate.py`.

**Idempotency storage accounting.** Records exist only for successful keyed `register_device` and
`revoke_device`, measured at 450 bytes per row including both indexes (SQLite, 100 000 synthetic rows; SQLCipher adds
a small per-page reserve).

* Registrations: a strict bound independent of clients, rates and restarts: at most 64 registrations ever (the
  registry keeps revoked rows and has no deletion) plus at most 64 reauthorisations, which happen only after a
  restore and a restore deletes every record: at most 128 rows.
* Revocations: repeating a revocation succeeds, so each new key adds a row. This is bounded only by the in-memory
  write rate limit per client (2/s, burst 4, fixed in code) and the active-client limit (16 at one time). A row lives
  24 hours plus up to the 1-hour cleanup interval while running (cleanup also runs at every start). Ceiling: 16 x 2/s
  x 25 h = 2 880 000 rows, plus bursts: one burst of 4 per new client (enrolment codes 3 per minute: at most about
  4 500 enrolments in 25 hours, 18 000 rows) and a fresh burst per active client at each restart (64 rows per
  restart; buckets are not persisted). About 2.9 million rows, 1.3 GB.
* This is a rate-derived ceiling, not a persistent limit: no row cap exists in the store, the rate buckets reset on
  restart, revoked or expired clients' rows stay until they expire, and the arithmetic assumes up to 16 admin clients
  revoking continuously. It needs the admin scope on a loopback-only service; a client sending one key per user action
  stores a few rows a day.

**Verification** of the tree with the field (same host, nothing else running; benchmarks last; the backend tree's
content digest identical before the suite, before and after the mutation run and at the end):

| check | result |
|---|---|
| full suite under coverage | 1 583 passed (1 565 before; 18 new tests) |
| coverage | statements 8 999/9 076 (99.15 %), branches 1 945/1 986 (97.94 %); critical population 1 876/1 904 (98.53 %), lowest `ble/gate.py` 93.45 %, none below 92 %; `devices/service.py` 148/150, `devices/discovery.py`, `api/devices.py`, `contracts/device_models.py` 100 % |
| mutation | 264/264 killed (M1-M257 and M258-M264); working tree unchanged (267 files hashed) |
| static | ruff and format clean (155 files), mypy strict clean (90 files), bandit 0 issues, `export-contracts --check` exit 0, `pip check` clean, pip-audit of runtime, development and BLE locks: no known vulnerabilities, `check-config` exit 0; 50 operations (21 implemented, 29 planned), every one with a policy |
| fresh hash-locked environment | 3 runs x 1 583 passed; environment deleted afterwards |
| runtime-only install | 31/31 runtime checks |
| loopback demonstration | 14/14 steps passed |
| BLE reference client | 5 tests OK; its environment unchanged (same freeze digest before and after) |
| targeted field, restore, authorisation, idempotency and contract tests | 3 x 174 passed |
| benchmarks (2 runs, 3-minute telemetry, thresholds unchanged) | 35/35 verdicts met in each run; sequential operations p95 at most 22.3 ms (listing, limit 100), inventory of 64 devices p95 at most 45.6 ms (limit 100), 16 concurrent live readers p95 77.6 and 74.8 ms (limit 100), 32 candidates per scan with expiry; telemetry complete in every profile (144/144 windows), emission delay p95 at most 25.7 ms (limit 50) |
