# API consistency and device read ownership: test and reproducibility record

| item | value |
|---|---|
| date | 2026-12-24 |
| branch, base | `fix/api-consistency-device-reader-lifecycle`, from `main` at `471d2e9` (the work is uncommitted, so HEAD is still that commit) |
| host | Windows 11 Home 10.0.26300; AMD64 (12 logical CPUs), mains power |
| backend environment | CPython 3.11.6; dependencies and lock files unchanged from `471d2e9` |
| evidence class | **HOST** only: synthetic records, scripted and simulated transports, synthetic application clients in process and over loopback, temporary encrypted stores. No radio, device, participant recording or research data set |
| scope | the query parameters of the 29 served operations; the database reads of the device service after a cancelled request and at shutdown |
| source verified | `software/backend`, SHA-256 over the sorted list of file hashes `0cfb30f9f70e3f1550f8e47d3e53d726523124c565cea3f187dddfb498003118`, the same before and after every stage |

Nothing here is clinical, hardware, network or production evidence.

## 1. Findings on the unchanged source

Both were reproduced on the source of `471d2e9` before anything was changed.

**A. Ignored query parameters.** The contract refuses unknown and repeated query parameters. The eight session
operations did; the eight authentication and thirteen device operations ignored them. `POST
/devices/{device_id}/revocation?unexpected=1` revoked the device, and `GET /devices?limit=5&limit=6` used one of the two
values without saying which. The full result is in section 2, column "before".

**B. Device reads without an owner.** A request was cancelled while its worker thread was inside a database snapshot. The
device service then reported no request in progress, and its bounded stop returned at once with nothing unfinished while
the worker still held the snapshot. The snapshot gate of the store kept the database open under it, so there was no use
after close; what was wrong is that nobody waited for the worker, named it, or looked at its failure.

| the same scenario, stop limit 0.2 s | before | after |
|---|---|---|
| requests in progress while the read runs | 0 | 1 |
| the caller after its cancellation | cancelled at once | cancelled at once |
| `stop` reports | nothing, after 0.0 s | `device_reads`, after 0.2 s |
| `stop` after the worker was released | nothing | nothing |

The new tests were also run against the unchanged source. In
`test_an_invalid_query_has_no_effect_and_the_valid_request_still_succeeds` exactly the 21 affected operations failed, each
with "not refused" and the status of a served request, and the eight session operations passed. Of the 25 device read tests
22 failed; the other three describe behaviour that was already right or the new class alone. No older test relied on an
ignored parameter.

## 2. The 29 operations

"Effect" marks a request whose unknown parameter was ignored and which changed the state the test compares (stored rows,
credentials, tickets, candidates, counters); for the two reading operations marked it is a counter only. The answer to an
unknown parameter given twice is the one given for it once. No parameter is a list, so each may be given once; none is
published under a name other than the one in the code.

| operation | method, path | query parameters | credential, scope | valid | unknown: before | after | repeated `limit`: before | after |
|---|---|---|---|---|---|---|---|---|
| `request_enrolment_code` | POST `/auth/enrolment-codes` | none | public bootstrap | 202 | 202 (effect) | 422 | - | - |
| `enrol_client` | POST `/auth/enrolment` | none | public bootstrap | 201 | 201 (effect) | 422 | - | - |
| `refresh_session` | POST `/auth/session/refresh` | none | refresh cookie | 200 | 200 (effect) | 422 | - | - |
| `end_session` | POST `/auth/session/logout` | none | refresh cookie | 204 | 204 (effect) | 422 | - | - |
| `list_auth_clients` | GET `/auth/clients` | none | bearer, admin | 200 | 200 | 422 | - | - |
| `revoke_auth_client` | POST `/auth/clients/{client_id}/revocation` | none | bearer, admin | 200 | 200 (effect) | 422 | - | - |
| `get_local_identity` | GET `/identity` | none | bearer, read | 200 | 200 | 422 | - | - |
| `create_realtime_ticket` | POST `/realtime/tickets` | none | bearer, read | 201 | 201 (effect) | 422 | - | - |
| `list_feature_availability` | GET `/features` | none | bearer, read | 200 | 200 | 422 | - | - |
| `get_discovery` | GET `/discovery` | none | bearer, read | 200 | 200 | 422 | - | - |
| `start_scan` | POST `/discovery/scans` | none | bearer, write | 202 | 202 (effect) | 422 | - | - |
| `register_device` | POST `/devices` | none | bearer, write | 201 | 201 (effect) | 422 | - | - |
| `list_devices` | GET `/devices` | `cursor`, `limit` | bearer, read | 200 | 200 | 422 | 200 | 422 |
| `get_device` | GET `/devices/{device_id}` | none | bearer, read | 200 | 200 | 422 | - | - |
| `update_device` | PATCH `/devices/{device_id}` | none | bearer, write | 200 | 200 (effect) | 422 | - | - |
| `revoke_device` | POST `/devices/{device_id}/revocation` | none | bearer, admin | 200 | 200 (effect) | 422 | - | - |
| `request_connection` | POST `/devices/{device_id}/connection-attempts` | none | bearer, write | 202 | 202 (effect) | 422 | - | - |
| `get_device_health` | GET `/devices/{device_id}/status` | none | bearer, read | 200 | 200 (effect) | 422 | - | - |
| `get_device_capabilities` | GET `/devices/{device_id}/capabilities` | none | bearer, read | 200 | 200 | 422 | - | - |
| `get_device_compatibility` | GET `/devices/{device_id}/compatibility` | none | bearer, read | 200 | 200 | 422 | - | - |
| `get_live_snapshot` | GET `/devices/{device_id}/live` | none | bearer, read | 200 | 200 (effect) | 422 | - | - |
| `list_sessions` | GET `/sessions` | `device_id`, `started_after`, `started_before`, `origin`, `cursor`, `limit` | bearer, read | 200 | 422 | 422 | 422 | 422 |
| `get_session` | GET `/sessions/{session_id}` | none | bearer, read | 200 | 422 | 422 | - | - |
| `list_session_inferences` | GET `/sessions/{session_id}/inferences` | `state`, `cursor`, `limit` | bearer, read | 200 | 422 | 422 | 422 | 422 |
| `list_session_status` | GET `/sessions/{session_id}/device-status` | `cursor`, `limit` | bearer, read | 200 | 422 | 422 | 422 | 422 |
| `list_session_events` | GET `/sessions/{session_id}/events` | `kind`, `cursor`, `limit` | bearer, read | 200 | 422 | 422 | 422 | 422 |
| `list_session_gaps` | GET `/sessions/{session_id}/gaps` | `cursor`, `limit` | bearer, read | 200 | 422 | 422 | 422 | 422 |
| `list_session_annotations` | GET `/sessions/{session_id}/annotations` | `cursor`, `limit` | bearer, read | 200 | 422 | 422 | 422 | 422 |
| `create_session_annotation` | POST `/sessions/{session_id}/annotations` | none | bearer, write | 201 | 422 | 422 | - | - |

The parameters are read from the route itself. A test compares them with the published contract, and another refuses a
separate list in any module.

## 3. Order of the checks, and side effects

The order is specified in [application-api-contract.md](../application-api-contract.md) section 2.2.

| dependencies of the route, in order | operations |
|---|---|
| `authorized(...)`, query check | the 25 bearer operations |
| browser protections with media type, query check | `request_enrolment_code`, `enrol_client` |
| browser protections, query check | `refresh_session`, `end_session` |

| case | result | test |
|---|---|---|
| no, malformed, revoked or expired credential, with an invalid query | 401 | `test_authentication_scope_and_rate_limit_are_decided_before_the_query`, `test_an_expired_credential_is_refused_before_the_query` |
| missing scope; exhausted rate limit | 403; 429 | the first of these |
| foreign or missing `Origin`, missing request header, wrong media type | 403, 403, 415 | `test_the_browser_protections_are_decided_before_the_query` |
| body that is not JSON | 422 `json_invalid`, before scope and origin. The framework parses the body before any dependency; unchanged | `test_a_body_that_is_not_json_is_refused_before_the_scope_and_the_origin` |
| invalid path, header or body field together with an invalid query | 422 for the query | `test_the_query_is_decided_before_the_path_and_the_fields_of_the_body` |
| invalid query on each operation | nothing changed: rows, credentials, cookies, codes, tickets, idempotency records, candidates, connections, annotations. The same request without the parameter then succeeds with the same code, cookie or idempotency key | `test_an_invalid_query_has_no_effect_and_the_valid_request_still_succeeds` |

What an invalid query does cost is deliberate: a bearer request spends one token of its rate limit and is counted like
any admitted request. The four other operations take a token only for a valid request, so an invalid query costs what an
invalid body costs there: nothing.

Neither the name nor the value of an undeclared parameter appears in the answer or in the log; the request log holds the
route template. A route without the check, with the check before its access control, or with parameters declared where the
check would not see them stops the application at start.

## 4. Ownership of device reads

`services/reads.py` holds the mechanism that the session service had on its own; both services now use it. The session
tests are unchanged but for the path by which one of them reaches an internal method.

| state of a read when its caller is cancelled | what happens |
|---|---|
| waiting for a worker | it never runs and is released |
| running, inside or after its snapshot | the caller ends at once; the read stays accounted for until its worker has finished |
| finishing in the same turn of the event loop | its outcome is observed once |
| failed after its caller had gone | counted in `persistence_failures`, logged as `device.persistence_failed` with `operation=cancelled`, without the message of the exception |
| no worker could be started | 503 `storage_unavailable` as for a failed read; a worker that took the work all the same stays accounted for |

`reads_completed_after_cancellation` counts reads that outlived their caller. It has no labels.

`stop` refuses new operations, those that only read included (503), and works through one deadline: requests that may
change something, discovery, gateway, reads. The reads come last so that one that hangs takes no time from the gateway.
Unfinished work is named: `device_operations` (a request still runs), `device_discovery`, `gateway`, `device_reads` (a
worker whose request is gone). Anything named gives the process a non-zero exit status, as before. The snapshot gate, the
writer, the schema and the ownership of the garbage collector are unchanged.

A worker thread cannot be stopped. A read that never returns is therefore named after the deadline, not ended; the store
stays open under it.

## 5. Tests

| suite | tests | content |
|---|---|---|
| `test_query_validation.py` | 92 | section 3, the published lists, cursors and filters, health endpoints, the check at start |
| `test_device_reads.py` | 25 | section 4 with barriers instead of delays: normal end, failure, cancellation before the worker starts, inside the snapshot, after it, as the worker ends, repeated; missing worker; device and session reads together; shutdown with and without time left; the read of a cancelled write; store and whole application |

| check | result |
|---|---|
| complete suite in three fresh hash-locked environments | 1,972 tests each, no failure, error or skip |
| coverage of the whole package | statements 9,897 of 9,967 (99.30 %), branches 2,127 of 2,168 (98.11 %); before this change 99.29 % and 98.09 % |
| critical files, floor 92 % branches | lowest 93.45 % (`ble/gate.py`, unchanged); `services/reads.py`, `api/security.py`, `api/auth.py`, `api/devices.py`, `api/sessions.py` and `sessions/service.py` 100 %; `devices/service.py` 98.73 % |
| concurrency, cancellation, kill, shutdown, restore and retention tests, five repetitions of three groups | 15 of 15 runs passed; `test_device_reads.py` and `test_session_reads.py` complete in each repetition of their group |
| application start, stop and `serve`, five repetitions | 5 of 5 passed |
| ruff lint and format, strict mypy, bandit, `pip check`, configuration | passed |
| dependency audits (runtime, development, BLE client) | no known vulnerability on 24 Dec 2026 |
| `export-contracts --check` | no difference; no generated file changed |
| installation with runtime dependencies only | 37 of 37 checks |
| authentication, device and session demonstrations on a loopback server | passed. The authentication one includes undeclared parameters: refused without effect, and neither names, values nor credentials in the log |
| BLE reference client in its own environment | 5 tests passed, environment unchanged |

## 6. Mutation check

| step | result |
|---|---|
| control: every distinct test selection on the unmutated source | 158 of 158 pass |
| mutants | 416 of 416 killed by the failure of a selected test; none stopped by the 300 s limit, none by an infrastructure failure |
| source after both | unchanged (296 files hashed) |

M1 to M391 keep their meaning. Five name another file because the code they change moved: M299 to M301 (query check,
`api/sessions.py` to `api/security.py`), M346 and M347 (read ownership, `sessions/service.py` to `services/reads.py`).
M392 to M404 concern the query check, M405 to M416 the ownership of reads.

## 7. Performance

Three kinds of measurement, none at the same time as other work, on mains power without an interruption.

**Original against corrected source.** Four alternating processes each, seconds after one another; 250 requests of each
kind per process; median of the rounds, p50 / p95 in ms.

| request | original | corrected | p50 difference |
|---|---|---|---|
| `get_local_identity` | 2.04 / 2.48 | 2.08 / 2.44 | +0.04 |
| the same with an undeclared parameter (200 before, 422 after) | 2.06 / 2.44 | 2.08 / 2.44 | +0.01 |
| `list_devices` | 3.88 / 4.77 | 4.29 / 4.99 | +0.41 |
| `get_device` | 3.28 / 4.11 | 3.58 / 4.26 | +0.29 |
| `get_device_health` | 7.25 / 8.56 | 7.94 / 9.04 | +0.70 |
| `get_live_snapshot` | 7.29 / 8.77 | 7.92 / 8.95 | +0.64 |
| `list_sessions` | 4.97 / 6.04 | 4.98 / 5.82 | +0.01 |
| `list_session_inferences` | 3.74 / 4.57 | 3.61 / 4.30 | -0.12 |
| `update_device` (six rounds) | 4.01 / 4.63 | 4.26 / 4.90 | +0.25 |

The query check itself is not measurable here (`get_local_identity`), and a refused query costs as much as a served
identity request. **Device operations are slower by 0.25 to 0.7 ms at the median.** The cause is the ownership of reads:
each read reports the end of its worker to the event loop separately, and these requests make one or more. The session
operations have paid this since their own correction.

Two device and two history readers with telemetry written at the same time, 5 s per process, p50 / p95 / maximum in ms:

| | original | corrected |
|---|---|---|
| device reads | 29.4 / 39.0 / 93.4 | 30.9 / 40.1 / 89.9 |
| history reads | 18.5 / 26.5 / 82.7 | 17.2 / 24.7 / 77.7 |
| telemetry commit | 24.6 / 29.3 / 31.6 | 24.1 / 29.1 / 55.3 |

All answers were 200. The largest telemetry commit is a single value per process; its median was higher on the corrected
source here (55 against 32 ms) and lower in an earlier run of the same script (33 against 37 ms). p50 and p95 are the
same. A cancelled request returned within 0.52 ms in every round. With a worker that hangs, `stop(0.5)`
returned after 0.50 to 0.51 s and named `device_reads`; after the worker had ended it returned within 3 ms and named nothing.

**Benchmarks of the repository, two passes each, thresholds unchanged.** The earlier figures are the last recorded ones:
device 22 Dec, authentication 20 Dec, session 24 Dec 2026.

| measurement | limit | earlier, pass 1 / 2 | now, pass 1 / 2 |
|---|---|---|---|
| device: slowest sequential p95 | 100 ms | 22.3 / 20.7 | 25.4 / 20.7 |
| device: slowest rejection p95 | 100 ms | 3.4 / 3.4 | 3.0 / 3.0 |
| device: 16 concurrent live snapshots p95 | 100 ms | 77.6 / 74.8 | 65.2 / 64.9 |
| device: slowest p95 over loopback | 100 ms | 13.0 / 11.3 | 34.9 / 15.5 |
| device: notification to commit p95, representative load | 1 s | 0.297 / 0.291 | 0.295 / 0.301 |
| device: the same under stress load | 1 s | 0.366 / 0.362 | 0.394 / 0.391 |
| session: slowest route p95 | 100 ms | 38.9 / 20.5 | 21.4 / 20.1 |
| session: 4 concurrent readers p95 | 150 ms | 148.5 / 81.7 | 81.4 / 79.2 |
| session: notification to commit p95 under API load | 1 s | 0.291 / 0.295 | 0.298 / 0.289 |

Every verdict of the three tools was met in both passes. The device writes are slower than on 22 Dec (`update_device` p50
4.0 to 5.6 ms in process; one pass of `register_device` with p95 25.4 ms, the other 10.9 ms; `update_device` over
loopback p95 34.9 and 15.5 ms). The direct comparison above attributes about 0.25 ms of that to this change. The rest
lies between the two recordings: the session history release came in between, and the state of the computer differs. It
was not investigated further.

**Not repeated**, with the reason:

| profile | reason |
|---|---|
| 30-day synthetic workload | the queries, the schema and the store are unchanged, and the session service performs the same steps through the shared class; the session benchmark and the direct comparison cover that path. Its figures in the session history record remain those of the earlier source |
| authentication under telemetry load, purge and generation cap | the authentication service and its storage are unchanged; only the query check was added to its routes |
| device candidate capacity | discovery is unchanged |

## 8. Limitations

- A database read is not interrupted; it is waited for within the shutdown timeout and then named.
- The check covers served operations. The health endpoints ignore a query, as before; the 21 planned operations are not
  served.
- An owned read costs one more turn of the event loop than an unowned one (section 7).
- A client that sent undeclared parameters to an authentication or device operation is now refused. That was a deviation
  from the published convention, not a documented feature.
- All timing figures are from one computer over loopback or in process.

## 9. For the web application

No path, method, operation id, model, status or error code changed, and the generated contracts are byte for byte the
same. Send only the parameters an operation lists, each once; leave a parameter out instead of adding a cache-breaking or
tracking one. Aborting a request in the browser stays safe: a read has no effect, and a write is repeated with the same
idempotency key. See [frontend-authentication-integration.md](../frontend-authentication-integration.md) section 3 and
[frontend-api-integration-matrix.md](../frontend-api-integration-matrix.md).

## 10. Relation to earlier records

The [session history record](session-history-annotations-api-test-record.md) lists both findings as known differences. It
is left as written; they are resolved here.

## 11. Reproduction

From `software/backend` with the development environment:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_query_validation.py tests\test_device_reads.py tests\test_session_reads.py
.\.venv\Scripts\python.exe -m auralis_backend export-contracts --check
.\.venv\Scripts\python.exe tools\mutation_check.py --control --jobs 8
.\.venv\Scripts\python.exe tools\mutation_check.py --jobs 8
.\.venv\Scripts\python.exe tools\device_api_benchmark.py --runs 2 --out <file>
.\.venv\Scripts\python.exe tools\auth_benchmark.py --runs 2 --out <file>
.\.venv\Scripts\python.exe tools\session_api_benchmark.py --runs 2 --out <file>
```
