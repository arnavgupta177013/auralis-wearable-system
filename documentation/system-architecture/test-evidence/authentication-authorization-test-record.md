# Application authentication and authorisation: test and reproducibility record

| item | value |
|---|---|
| date | 2026-12-20 |
| branch, base | `feature/api-authentication-authorization`, from `main` at `28866ca` (the work is uncommitted, so HEAD is still that commit) |
| host | Windows 11 Home 10.0.26300; AMD64 (12 logical CPUs); PowerShell 5.1 and Git Bash |
| backend environment | `software/backend/.venv` (git-ignored), CPython 3.11.6; FastAPI 0.168.0, Starlette 1.10.0, Pydantic 2.14.4, SQLAlchemy 2.1.10, Alembic 1.20.1, Uvicorn 0.56.0 |
| evidence class | **HOST** only: synthetic application clients driven through the in-process ASGI transport and the real `serve` process; synthetic telemetry where storage is exercised. No device, radio or person; physical collection stays refused in code. No restricted research data was accessed |
| scope | ADR-B11 conditions 1-20: credentials, enrolment, rotation, revocation, operation-permission matrix, browser protections, WebSocket ticket admission, rate limits, credential persistence in the encrypted store, redaction, readiness |
| decision | ADR-B11 amendment of 20 Dec 2026 and its review-corrections and residual-verification amendments ([backend-architecture-decisions.md](../backend-architecture-decisions.md)); corrections: sections 11 and 12 |

Nothing here is clinical, regulatory, certification or production evidence, and the authentication has not been
adversarially verified. Network exposure stays refused in code (ADR-B05).

## 1. Dependencies and contracts

| item | value |
|---|---|
| dependencies | **none added or changed**: no JWT, OAuth or identity-provider library; `requirements/*.txt`, `requirements/*.in` and `pyproject.toml` dependency declarations unchanged |
| REST operations | 44 before → **50**: the 42 still planned (37 paths) + `get_local_identity` and `create_realtime_ticket` moved from planned to served with their operation ids, methods, paths, scopes, responses and schemas unchanged (compared with `28866ca`: `LocalIdentity` and `RealtimeTicket` schemas byte-identical) + 6 new authentication operations. Implemented document: 10 paths (2 health + 8 authentication) |
| schemas | 31 → **38** (`AuthClient`, `AuthSession`, `EnrolmentCodeReceipt`, `EnrolmentCodeRequest`, `EnrolmentRequest`, `LocalIdentity`, `RealtimeTicket`) |
| realtime messages | 21, unchanged |
| error codes | 27, unchanged in code, HTTP status and retryability; 6 now emitted (`unauthenticated`, `forbidden`, `unsupported_media_type`, `rate_limited`, `conflict`, `service_unavailable`): 14 emitted in total |
| frontend requirements | 74 (integration matrix), unchanged in number; the local-identity row is now served |
| versioning | everything under `/api/v1`; all changes additive |
| schema migration | `0002_authentication` (static DDL): `auth_clients`, `auth_refresh_tokens` with a partial unique index (one current refresh digest per client); forward only, downgrade refused |

## 2. ADR-B11 traceability (conditions 1-20)

Status: **met** (implemented and verified by the named tests and mutants), **mechanism** (implemented and tested as
a mechanism; its application to each data operation follows when that operation is served), **pending** (not done).

| # | condition (short) | component | configuration | automated verification | status | future work |
|---|---|---|---|---|---|---|
| 1 | CSPRNG, ≥ 256 bits, opaque | `auth/credentials.py` (`generate`: `secrets.token_urlsafe(32)` behind a kind prefix; format checked after generation) | none (not configurable) | `test_auth_credentials.py` (format, length, uniqueness over 2 000 values, prefix per kind) | met | - |
| 2 | short-lived access, bounded refresh | `AuthPolicy` (access 900 s, refresh idle 7 d / absolute 30 d, ticket 30 s, code 300 s; longer values refused); monotonic expiry for access, tickets and codes | `AuthPolicy` constructor only (no environment setting) | `test_auth_credentials.py` (policy bounds), `test_auth_service.py` (monotonic expiry, never beyond the session), `test_auth_repository.py` (idle and absolute expiry); M129, M146, M148, M152 | met | provisional values; revisit with usage |
| 3 | issuance, expiry, rotation, revocation defined; revoke = all credentials and tickets, effective next request | `auth/service.py` (`_forget_client` before the store write; rotation in one transaction; a revocation the store did not record stays pending and is applied by every later transaction; `stop` drains and records it), `auth/repository.py` (`rotate_refresh`, `revoke_client`, `revoke_by_refresh`, `CredentialBackend.hold_ahead`), `persistence/store.py` (a restored copy has every client revoked before the swap) | `shutdown_timeout_s` (drain deadline) | `test_auth_service.py` (rotation, logout, admin revocation, revocation racing refresh, cancelled refresh), `test_auth_recovery.py` (revocation while the store fails, retries, restart before it is recorded, stop with operations in flight), `test_auth_persistence.py` (restore after a failed anchor write, repeated restore), `test_auth_http.py` (revocation on the next request), `test_auth_websocket.py` (revoked client's tickets); M137, M138, M140-M142, M173-M178, M183-M188 | met | - |
| 4 | least privilege; `admin` never by default | `DEFAULT_SCOPES` = read, write, export; `admin` only on request, shown on the console | enrolment request (`scopes`) | `test_auth_service.py::test_admin_is_granted_only_when_requested`, `test_auth_http.py` (per-operation insufficient scope); M151, M153 | met | contract statement "single identity holds all scopes" corrected |
| 5 | device- and session-level authorisation | `ResourceAccess`, `authorize_device`, `authorize_origin` (`auth/policy.py`); `SubscriptionAuthorizer` | `LOCAL_OPERATOR_ACCESS` (all devices and origins in P4) | `test_auth_policy.py` (resource access), `test_auth_websocket.py` (subscription and per-message checks); M166, M167 | mechanism | apply in every repository query and test per data operation when served |
| 6 | object-level authorisation per identifier operation | as 5; `revoke_auth_client` validates `client_id` by pattern and answers 404 for unknown ids | - | `test_auth_http.py` (revocation of unknown and malformed ids) | mechanism | per-operation tests for records, sessions, exports, deletions, annotations |
| 7 | replay and reuse protection; single-use tickets and codes; `Idempotency-Key` | reuse detection revokes the family; every digest of a living family kept, a family ends at 8 192 generations (`rotation_limit`), an ended family keeps only its last digest (section 12); tickets and codes popped atomically under the event loop; enrolment and ticket consumption single use | `AuthPolicy.max_refresh_generations` (2-65 536, default 8 192) | `test_auth_service.py` (reuse, concurrent refresh, concurrent enrolment), `test_auth_recovery.py` (reuse detected after 1 100 rotations; the cap), `test_auth_repository.py` (cap and bounds; purge keeps live families; every end path keeps only the last digest), `test_auth_websocket.py` (8 threads × 20 rounds: exactly one admission), `test_auth_http.py` (replayed cookie, also to logout from any origin); M130, M134, M144, M189, M190 | met (credentials); `Idempotency-Key` pending | `Idempotency-Key` with the planned state-changing data operations |
| 8 | only hashes stored; user-only storage; client storage rules | domain-separated SHA-256 digests in the encrypted store (persistent) or an in-memory database (volatile); access, ticket and code digests only in memory | `storage_enabled`, `storage_dir` | `test_auth_persistence.py::test_only_digests_reach_the_database` (no credential in the decrypted rows, no refresh credential in the encrypted file), `test_auth_repository.py` | met | native client secure store: not applicable (browser only) |
| 9 | no long-lived bearer credential in web storage | backend never sets one; refresh in an HttpOnly cookie; access credential returned in the body for memory use | - | `test_auth_http.py` (cookie attributes; no refresh credential in any body) | met (server side) | frontend review against the integration guide |
| 10 | browser strategy: memory access, HttpOnly `SameSite=Strict` path cookie, `Secure` with TLS | `api/auth.py` `set_refresh_cookie` | `tls_certfile` (Secure) | `test_auth_http.py::test_the_refresh_cookie_is_httponly_strict_and_path_restricted`, `test_the_cookie_is_secure_when_tls_is_configured`; M163 | met | - |
| 11 | CSRF: exact `Origin` and a custom header on cookie requests | `browser_origin` dependency (Origin, `Sec-Fetch-Site`, `X-Auralis-Request: 1`, JSON), before body validation | `cors_allowed_origins` | `test_auth_http.py::test_bootstrap_operations_require_the_exact_origin_and_the_custom_header` (7 cases), `test_bootstrap_bodies_must_be_json`, logout bound to the enrolling origin (refused without clearing the cookie, several allowed origins); M159-M162, M181, M182 | met | - |
| 12 | exact-origin CORS, no wildcard; WebSocket `Origin` check | `CORSMiddleware` with the configured list and credentials; wildcard refused by settings validation; `admit` refuses a missing or not-allowed `Origin` before the other checks, and the ticket presented is spent by that refused attempt (single attempt) | `cors_allowed_origins` | `test_auth_http.py::test_credentialed_cors_for_the_exact_origins_only`, `test_settings.py`, `test_auth_websocket.py`; M172, M164 | met | stream itself not served |
| 13 | WebSocket tickets: single use, 30 s, bound to identity, scopes, origin; no bearer in URLs | `issue_ticket` / `consume_ticket`, `auth/websocket.py` | - | `test_auth_service.py`, `test_auth_websocket.py` (expiry, reuse, origin, revoked, bearer in URL), `test_auth_http.py::test_a_credential_in_the_url_is_never_accepted`; M130-M132 | met | stream itself not served |
| 14 | no credential in URLs, logs, errors, diagnostics | redaction by field name and by credential value; console-only enrolment codes; generic error messages; route templates only | `log_level`, `log_format` | `test_auth_redaction.py` (every credential of a full session searched in all output at DEBUG; exception traces), `test_auth_persistence.py` (`auth-status` output); M170, M171 | met | residual: bundled FastAPI telemetry could record query strings if an exporter were configured (none is) |
| 15 | one-time console code, single use, 5 min | `request_enrolment_code`, `console_message`; `serve` writes to standard output only | `cors_allowed_origins` (who may ask) | `test_auth_service.py`, `test_auth_http.py`, `test_auth_redaction.py`, `test_serve_process.py`; M133-M136 | met | tray display (later) |
| 16 | no hardcoded credentials or shared secrets | every credential generated at run time; tests generate theirs through the service | - | `test_auth_redaction.py`; bandit (no findings); repository scan for credential prefixes | met | - |
| 17 | no permanent or unrestricted keys; every credential expires and has scopes | `AuthPolicy` bounds; every client carries scopes | - | `test_auth_credentials.py`, `test_auth_service.py` | met | - |
| 18 | enforced on loopback; no bypass | `ApiSecurityMiddleware` authenticates every `/api` path regardless of client address; no setting disables it | - | `test_auth_http.py::test_every_operation_except_the_public_ones_refuses_an_anonymous_caller` (all 42 planned and every served path, unknown paths, method variants); M154, M157 | met | - |
| 19 | TLS for any network exposure (itself prohibited until verified) | loopback-only bind unchanged (ADR-B05) | `bind_host` (loopback literals only) | `test_settings.py`, `test_serve_process.py`; M29, M39 | met (exposure still refused); adversarial verification pending | adversarial verification, TLS, then reconsider exposure |
| 20 | fail closed; no empty success on refusal | 401/403/503 envelopes; store failure = unavailable without fallback; invalid stored state = `credential_state_invalid`; readiness `revocation_pending` (not ready) and `anchor_stale`; a stopping service refuses new operations | - | `test_auth_http.py` (refusal never an empty success, 503 when unavailable), `test_auth_persistence.py` (unopenable store, corrupted row, failing writes, anchor behind), `test_auth_recovery.py` (pending revocation reported, stop refuses); M139, M149, M150, M155, M177, M179, M180, M183 | met | - |

## 3. Test suite

**1 346 tests**: the 1 051 of the baseline (10 of them updated for the intended behaviour change, below), 5 added
to existing files (first-revision downgrade refused, supervisor shutdown without tasks, `serve` console sink, the
credential revision of a restored copy, and the pruning of ended families in a restored copy), and 290 in 10 new
files. Before the review corrections (section 11) there were 1 283; the corrections added 49 (24 in the new
`test_auth_recovery.py`, 6 repository, 10 HTTP, 8 persistence and 1 store test); the residual verification (section
12) added 14 (4 recovery, 9 repository, 1 store):

| file | tests | subject |
|---|---|---|
| `test_auth_credentials.py` | 29 | format per kind, length, uniqueness, domain-separated hashing, constant-time comparison, references, policy bounds |
| `test_auth_policy.py` | 10 | matrix completeness against both OpenAPI documents, bootstrap vs bearer, scopes, resource access, topics |
| `test_auth_ratelimit.py` | 14 | token buckets, refill, burst, per-key isolation, bounded key table, monotonic clock going back, `Retry-After` rounding |
| `test_auth_repository.py` | 54 | client and refresh rows, rotation outcomes (rotated, reused, origin mismatch, revoked, expired, clock uncertain, unknown, rotation limit), revocation by client and by refresh credential (each outcome), purge (live families kept), an ended family keeping only its last digest on every end path, the generation cap at its bounds, stored-state validation, anchor round trip, reconciliation, the anchor held one revision ahead, measured against the revision being committed and never lowered |
| `test_auth_service.py` | 35 | enrolment, codes (single use, expiry, origin binding, bounds, console required), access expiry on the monotonic clock, rotation and reuse, logout, revocation, tickets, start and stop, unavailable and failing store, invalid state, cleanup, concurrency (parallel refresh, parallel enrolment, revocation racing refresh, cancelled refresh), bounded memory |
| `test_auth_http.py` | 68 | every planned and served path refuses an anonymous caller; bearer parsing; 401 vs 403; every served bearer operation refuses a client without its scope; browser protections; cookie attributes; rotation and replay; logout bound to the enrolling origin (refused logout keeps the cookie, idempotent logout, rotated-out cookie, logout racing refresh); console enrolment binds exactly the scopes and origin shown; CORS; rate limits and throttling without lockout; 503 when unavailable; in-flight bound; WebSocket paths; route verification (each refusal) |
| `test_auth_persistence.py` | 33 | restart (sessions survive, access credentials do not), only digests stored, migration from `0001_initial` with telemetry intact, interrupted migration repeated, restore (after a failed anchor write, repeated, interrupted, from before the authentication schema: no restored client stays valid, telemetry kept), an older database copied into place, missing and corrupted anchor, anchor behind the store (reported, repaired), crash between commit and anchor write, abrupt termination, key rotation, unopenable and degraded store, failing writes, corrupted rows and `auth-reset`, `auth-status` |
| `test_auth_websocket.py` | 13 | admission through a test route at the real-time path: single use, refusals (no ticket, malformed, bearer credential, foreign origin, other allowed origin, revoked, unavailable, no read scope), concurrent use (8 threads × 20 rounds), connection limit, subscription and per-message checks, revocation on an open connection, refusal logged without the ticket |
| `test_auth_recovery.py` | 28 | revocation while the store fails (in force at once, pending, recorded by the next transaction or the cleanup, reported in readiness, restart before it is recorded, no writable anchor, stop; two pending revocations overlapping a transaction, a crash right after its commit), logout while the store fails, the shutdown lifecycle (operations in flight, refusal once stopping, unfinished work reported and discarded, cancelled cleanup, repeated start and stop, whole-application shutdown), reuse after 1 100 rotations, the generation cap |
| `test_auth_redaction.py` | 6 | redaction by field name and by credential value; every credential of a full session searched in all output at DEBUG; enrolment code and label never logged; exception traces |

**Updated baseline tests** (each asserted the former absence of authentication): `test_http_api.py` (readiness lists
`authentication` as ready and required; an unknown `/api` path is 401 before routing; credentialed CORS for the
exact origin; the unmatched-path log line on a 401), `test_runtime_support.py` (planned component set),
`test_serve_process.py` (the fake application factory accepts the new keyword arguments),
`test_telemetry_services.py` (schema revision `0002_authentication`), `test_persistence_migrations.py` (known
revisions), `test_contracts.py` (implemented document; and `test_planned_operations_are_not_served`, which had become
**vacuous**: FastAPI 0.168 includes routers lazily, so `app.routes` carried no paths and the intersection was always
empty. It now reads the route contexts, asserts 37 planned paths, 401 anonymously and 404 with a credential).

Full suite on the final source (`coverage run -m pytest`, development environment, 2026-12-20): **1 346 passed**,
398.8 s (572.9 s for the 1 332 tests after the review corrections, 350.6 s before them; durations vary with machine load, and the fresh
runs in section 8 are without coverage). Baseline on `28866ca` in the same environment: 1 051 passed, 360 s. Reproduction in a fresh environment:
section 8.

## 4. Coverage

`coverage erase`, `coverage run -m pytest`, `coverage combine` (the `serve` processes measured too), branch
mode, source `src/auralis_backend`, final source after the residual verification (section 12, 2026-12-20):

| measure | baseline (`28866ca`) | before the review corrections | after the review corrections | final |
|---|---|---|---|
| statements | 98.75 % (5 915/5 990) | 99.03 % (7 465/7 538) | 99.05 % (7 615/7 688) | **99.05 % (7 647/7 720)** |
| branches | 97.05 % (1 250/1 288) | 97.68 % (1 602/1 640) | 97.76 % (1 662/1 700) | **97.77 % (1 664/1 702)** |
| lowest critical file (branches) | `ble/gate.py` 93.45 % (157/168) | `ble/gate.py` 93.45 % (157/168) | `ble/gate.py` 93.45 % (157/168) | `ble/gate.py` 93.45 % (157/168), unchanged |

The authentication files are critical files (target at least 92 % branch coverage each):

| file | branches | statements |
|---|---|---|
| `auth/credentials.py` | 100 % (12/12) | 100 % (69/69) |
| `auth/policy.py` | 100 % (12/12) | 100 % (97/97) |
| `auth/ratelimit.py` | 100 % (12/12) | 100 % (53/53) |
| `auth/repository.py` | 100 % (98/98) | 100 % (347/347) |
| `auth/service.py` | 100 % (140/140) | 100 % (542/542) |
| `auth/websocket.py` | 100 % (36/36) | 100 % (103/103) |
| `api/security.py` | 100 % (54/54) | 100 % (166/166) |
| `api/auth.py` | 100 % (18/18) | 100 % (150/150) |
| `cli_auth.py` | 100 % (12/12) | 100 % (75/75) |
| `persistence/migrations/versions/0002_authentication.py` | 100 % (2/2) | 100 % (12/12) |

All other critical files are as in the gateway record or better: `settings.py` 95.83 % (23/24), `ble/compatibility.py`
96.59 % (85/88), `persistence/store.py` 97.62 % (246/252), `gateway/service.py` 98.00 % (98/100),
`domain/device_status.py` 98.89 % (89/90), `ingestion/service.py` 99.32 % (147/148); the rest 100 %. Changed
existing files kept 100 % (`__main__.py`, `lifecycle.py`, `runtime.py`, `app.py`, `observability.py`, the
`0001_initial` revision): the supervisor's no-task shutdown and the first revision's refused downgrade, no longer
reached by the old tests once the cleanup task and the second revision existed, got their own tests. The uncovered
lines of `persistence/store.py` are the gateway record's; the file gained the `transaction()` accessor and the
revocation of restored clients (section 11.3), both fully covered.

## 5. Mutation check

69 new mutants (M129-M197), each disabling one authentication or authorisation rule, with the tests that must catch
it (M173-M190 were added with the review corrections, section 11; M191-M197 with the residual verification, section
12):

| mutants | rule disabled |
|---|---|
| M129 | access-credential expiry |
| M130-M132 | ticket single use, ticket expiry, ticket origin binding |
| M133-M136 | enrolment-code origin binding, single use, expiry, allowed origin |
| M137, M138, M140, M141 | revocation in memory (admin, reuse, open connections, logout) |
| M139 | readiness while the store fails |
| M142, M143 | ticket for a revoked client; bound on outstanding tickets |
| M144-M148 | refresh reuse detection, origin binding, expiry, clock rollback, idle and absolute lifetimes |
| M149, M150 | rollback detection; unverifiable state |
| M151, M152 | `admin` by default; access lifetime bound |
| M153 | scope check of the operation matrix |
| M154-M158 | exact public paths; failed-authentication throttle; WebSocket path; route verification; in-flight bound |
| M159-M163 | Origin, `Sec-Fetch-Site`, custom header, media type, cookie attributes |
| M164-M167 | ticket spent on refused origin; `read` for sockets; per-message origin guard; subscription device check |
| M168, M169 | rate limiter refusal; bounded key table |
| M170, M171 | credential-value redaction; credential field names |
| M172 | credentialed CORS for every origin |
| M173-M177 | a revocation the store did not record: forgotten; not carried by later transactions; anchor not put ahead; database not raised to the anchor; hidden from readiness |
| M178-M180 | restored clients kept active; an anchor behind the store not written again; hidden from readiness |
| M181, M182 | logout from another allowed origin ends the session; a refused logout answers 204 and clears the cookie |
| M183-M188 | operations accepted after the stop began; the stop not waiting; a late operation repopulating memory; a start keeping the previous run's memory; unfinished work reported as complete; a pending revocation not recorded at the stop |
| M189, M190 | refresh family without a generation bound; a rotated-out digest forgotten |
| M191-M195 | recording one pending revocation lets the anchor fall to the database; a hold during a commit measured against the revision before it; the anchor write after a commit lowering a hold; readiness claiming a guarantee the anchor does not give; a transaction acknowledging pending revocations it did not carry |
| M196, M197 | an ended family keeping every digest; a restored copy keeping every digest of the families the restore ends |

Two existing mutants were retargeted because the code they alter changed, with the same rule and the same tests:
M141 (logout forgets the client's access credentials; the logout code now receives the repository's outcome) and M144
(reuse detection; the mutant now removes the family revocation together with the check). In the residual verification
M179 (anchor behind not written again) was retargeted to the changed condition after a commit, and M173 and M195 to
the helpers now given the backend explicitly; same rules, same tests. No mutant was removed or weakened.

`tools/mutation_check.py` on the final source (2026-12-20): **197/197 killed** (M01-M128 of the baseline and
M129-M197); working tree unchanged: True (237 files hashed, `git status` of the backend identical before and after);
no invalid and no timed-out mutant; sum of mutant run times 1 214 s, slowest 42.4 s (M95, baseline). After the review
corrections the run summed 2 081 s (slowest 106.1 s) and before them 912 s; the differences were not investigated and
do not affect the kill criterion (no timeout occurred). Every mutant was killed by a behavioural test failure
(pytest exit status 1 with failing tests), never by a collection error or a timeout. On the source before the review
corrections, the first full run killed 169 of 172: M142 and M156 survived and M158 timed out; the tests were
strengthened (section 9) and the full run repeated (172/172).

## 6. Static analysis, audit, configuration

| check | result |
|---|---|
| `ruff check .` | no findings |
| `ruff format --check src tests tools` | 132 files formatted (`ruff format --check .` over the whole backend directory: 133; section 11.11 gave the latter number for the former command) |
| `mypy src tools` (strict) | no issues in 78 source files |
| `bandit -c pyproject.toml -r src tools` | no findings (low 0, medium 0, high 0); 17 083 lines; nothing suppressed in `src`; in `tools` 11 `# nosec` lines (13 specific test ids): the 8 of the baseline and 3 in `tools/auth_benchmark.py` (B404 for the `subprocess` import, B603 twice: it starts this interpreter with fixed arguments and no shell, as `tools/mutation_check.py` does; each reviewed in section 12.3). Six findings in the new code during verification (one B105 on the `"Bearer"` scheme literal, five B101 narrowing asserts) were fixed, not suppressed (section 9) |
| `pip_audit --require-hashes --disable-pip --no-deps` on `runtime.txt`, `development.txt`, `ble.txt` | no known vulnerabilities in any of the three (2026-12-20); no dependency changed |
| `pip check` | no broken requirements |
| `check-config` | exit 0 (defaults) and exit 0 with `AURALIS_BACKEND_CORS_ALLOWED_ORIGINS='["http://127.0.0.1:5173"]'` |
| `export-contracts --check` | exit 0 after regeneration |
| BLE reference client | 5 tests OK in its own environment; `pip freeze --all` digest `f68fbd57…d6da` identical before and after, and identical to the earlier records |
| repository hygiene | 66 changed or new files, all under `software/backend` and `documentation/system-architecture`; `git diff --check` clean, no trailing whitespace in new files; no informal development labels, personal names or competition names in changed files; no database, key ring, credential, benchmark report, virtual environment or cache in the change set |

## 7. Benchmarks

`tools/auth_benchmark.py` measures authentication performance, resources and interference with telemetry against
acceptance thresholds recorded before its first measured run: sequential and concurrent operations, every class of
rejected request, the in-flight bound, default and raised rate limits, stored state, telemetry with and without
authentication load on the shared writer, and a real `serve` process. Both stores are measured. Each section runs
twice and an unstable series a third time. Method, thresholds and results: section 11.9. **All 32 verdicts passed in
both runs.**

Authenticating a bearer request costs microseconds and touches no store (`service.authenticate` P99 under 0.01 ms),
so a disconnected wearable or a busy ingestion writer cannot slow it. Rotation, enrolment, logout and revocation with
storage enabled run one encrypted transaction on the store's single writer thread (sequential P95 12 to 25 ms
encrypted, 5 to 10 ms in memory, all within the REST target of P95 ≤ 100 ms). These are measurements on one
development machine, not capacity guarantees.

## 8. Reproducibility

**Fresh hash-locked environment** (2026-12-20, final source after the residual verification, section 12). A new environment outside
the repository (`py -3.11 -m venv`), `pip install --require-hashes --no-deps -r requirements/development.txt`, then the
BLE reference client and the backend installed editable without dependencies (`--no-deps --no-build-isolation`).
`pip check`: no broken requirements; 78 distributions. Then `python -m pytest -q` three times in a row, with nothing
changed between runs:

| run | start (UTC) | result | duration |
|---|---|---|---|
| 1 | 16:18:05 | 1 346 passed | 307.8 s |
| 2 | 16:23:17 | 1 346 passed | 309.7 s |
| 3 | 16:28:29 | 1 346 passed | 308.0 s |

There were no failures, errors, reruns or skips, and the environment was deleted afterwards. These runs do not use
coverage, so they are faster than the measured run in section 3. (The same three runs after the review corrections:
1 332 passed each; before them: 1 283 passed each.)

**Runtime-only environment** (the README procedure, with its two folders created outside the repository; repeated on
the final source of section 12 with the same results). Wheels of
the two local packages built with the development environment, then `venv --without-pip`, the runtime lock with
`--require-hashes --no-deps`, then the two wheels. Results:

- `pip check`: no broken requirements.
- 23 distributions: the 21 runtime pins and the two local packages. No pip (not importable), setuptools, test or
  analysis tool.
- `check-config`: exit 0.
- `serve` (port 18765, memory store) answered as expected:
  - `/health/live` and `/health/ready`: 200, with `authentication` ready.
  - `/api/v1/identity`: 401 with `WWW-Authenticate: Bearer` and `no-store`, both without a credential and with a
    forged one.
  - Foreign `Host`: 400.
  - Enrolment-code request: 403 for a foreign origin, 403 without the custom header, 422 for a body without the
    required label, 202 when valid. The code appeared on standard output only.
  - Enrolment: 201 with scopes read, export and write, and a cookie with `HttpOnly`, `SameSite`, `Path` and
    `Max-Age` (no `Secure` without TLS). Reusing the code returned 401.
  - Identity with the credential: 200. The administrator client list without `admin`: 403. Ticket: 201.
  - Refresh: 200 with a new access credential. Replaying the old cookie: 401, and the new access credential was
    then refused (401) because the credential family had been revoked.
  - Logout bound to the enrolling origin (two allowed origins configured, a second client enrolled): logout from the
    other allowed origin 403, cookie not cleared, the client's access credential still accepted (200); logout from
    the enrolling origin 204 with the cookie cleared; afterwards identity 401 and refresh 401.
  - Stop with CTRL_BREAK: exit 0.
- The log (39 lines) contained none of the credentials, the codes or the cookie values. Its authentication events
  were `auth.ready`, `auth.enrolment_code_issued`, `auth.client_enrolled`, `auth.denied`,
  `auth.refresh_reuse_detected`, `auth.client_revoked` and `auth.stopped`.
- The environment, the wheels and the `build/` folders that the wheel build creates in both package folders were
  deleted afterwards.

**Protected artifacts.** The untracked
`software/ml-models/wesad_edge_model/results/metrics/embedded_gating_evaluation_summary.json` was neither modified
nor staged. Its SHA-256 is `89DDCE2BF49D9420AA89645AAE9398FE216DB8C1383425EA710822509FC488B8`, as expected. No
tracked file outside `software/backend` and `documentation/system-architecture` differs from `28866ca`; the 311
tracked files under `software/ml-models`, `firmware` and `hardware` have the content of `28866ca` (checked after
the review corrections, line endings of the checkout aside); on the final source the 341-file protected manifest
recorded before the authentication work verified 341/341 (section 12.5). The shared
ML environment, the global Python installation and the BLE reference-client environment were not modified (that
client's `pip freeze --all` digest is unchanged, section 6). No device was used and no firmware was flashed.

**Commands** (from `software/backend`, development environment):

```powershell
.\.venv\Scripts\python.exe -m coverage erase
.\.venv\Scripts\python.exe -m coverage run -m pytest -q
.\.venv\Scripts\python.exe -m coverage combine
.\.venv\Scripts\python.exe -m coverage report
.\.venv\Scripts\python.exe tools\mutation_check.py
.\.venv\Scripts\python.exe tools\auth_benchmark.py --telemetry-minutes 5 --out "$env:TEMP\auth-bench.json"
.\.venv\Scripts\python.exe -m ruff check src tests tools
.\.venv\Scripts\python.exe -m ruff format --check src tests tools
.\.venv\Scripts\python.exe -m mypy src tools
.\.venv\Scripts\python.exe -m bandit -c pyproject.toml -r src tools
.\.venv\Scripts\python.exe -m auralis_backend export-contracts --check
```

## 9. Defects found and fixed during verification

| defect | found by | fix | regression test |
|---|---|---|---|
| `test_planned_operations_are_not_served` passed vacuously (lazy routers: no paths seen) | review of the contract tests | route contexts read; counts and status codes asserted | the test itself |
| failed-authentication throttle counted requests without any credential: 30 anonymous requests produced 429 | `test_auth_http.py` | only a presented, wrong credential counts | `test_repeated_failed_authentication_is_throttled_without_lockout` |
| a wrong media type was reported as a validation error (422) instead of 415, and a cross-site request reached body validation | `test_auth_http.py` | browser checks moved into a dependency that runs before the body is read | `test_bootstrap_bodies_must_be_json` |
| `Retry-After` could exceed the code or ticket lifetime by 1 s (`(t + 300) - t` > 300 in floating point; intermittent, depending on the monotonic clock's resolution) | an intermittent failure of `test_outstanding_codes_and_tickets_are_bounded_with_retry_after` | wait rounded to the millisecond before rounding up | `test_retry_after_is_whole_seconds_rounded_up` (new cases) |
| at start, an anchor that could not be written was written, and its failure counted, twice | `test_an_anchor_that_cannot_be_written_at_start_is_reported_and_authentication_still_works` | the start writes the anchor only when the start-up transaction did not change the revision (otherwise the backend already did) | same test |
| `auth.ticket_refused` was defined but never emitted | event-usage review | emitted by the admission on every refusal (reason and status only) | `test_a_refused_admission_is_logged_without_the_ticket` |
| three test gaps: no test issued a ticket to a principal whose client had just been revoked (M142 survived); the WebSocket path test accepted close code 1000 as well as 4003 (M156 survived); the in-flight test waited without a bound, so removing the limit made it hang instead of fail (M158 timed out) | the full mutation check (169/172 on its first run) | a service test for the revoked principal; close code 4003 asserted exactly; the second request awaited with a 5 s bound | M142, M156, M158 killed |
| the new `transaction()` accessor of the store had an untested refusal (closed store) | coverage comparison with the baseline | test added | `test_the_store_transaction_is_refused_unless_the_store_is_open` |
| `assert` used for type narrowing in five places, and an unused `serving` property | bandit (B101), coverage | explicit checks; a shared revocation helper; dead code removed | existing tests |
| `test_read_rate_limit_per_client` depended on the real clock: under load the read bucket refilled during the burst and no 429 came (intermittent) | one failure in a full run with coverage after the review corrections | the test clock is held; the assertion is exact (40 accepted, then 429 with `Retry-After`, per client, refill after one second) | the test itself |

## 10. Residual risks and limitations

- **Console trust anchor.** Anyone who can read the `serve` console can enrol a client with the scopes shown there.
- **Cookies are not port-isolated.** Another local web server on the same host name is same-site; the `Origin` and
  custom-header checks still refuse its pages unless its origin is allowed.
- **Strict rotation and races.** Two concurrent refreshes with one cookie, or a refresh whose response is lost,
  end the session (safe, but the user enrols again). The frontend guide prescribes one refresh at a time.
- **Reuse detection ends with the family.** Every digest is kept while the family lives (at most 8 192); once the
  family has ended, only its last digest is kept (deleted after the 7-day retention), so an earlier credential of it
  is refused as unknown instead of being reported as reuse (it does not work either way).
- **Stored state** is bounded by the default configuration and the enrolment-code rate limit (section 12.2); a
  changed `AuthPolicy` or rate-limit table (code only, no environment setting) changes the bound.
- **Rollback detection limits.** A database and an anchor replaced together (or the anchor deleted) by someone with
  the user's file access are not detected; nor is a copy taken while the anchor was behind and copied back before it
  was repaired (readiness reports `anchor_stale` in that window). The supported restore does not depend on the
  anchor: it revokes every client of the restored copy.
- **Pending revocation without an anchor.** If the store and the anchor file both fail, a restart before any store
  transaction succeeds undoes a pending administrative revocation; readiness and the stop report say so.
- **Unfinished shutdown work** is reported, not cancelled: a store write blocked past the shutdown deadline is
  decided by its transaction.
- **Bundled telemetry.** FastAPI 0.168 bundles OpenTelemetry instrumentation that exports nothing unless an exporter
  is configured; none is. If one were, span attributes could include the WebSocket `ticket` query string.
- **Process memory** holds live access credentials; any process of the same user can read it.
- **Object-level authorisation** (conditions 5-6) exists as a mechanism; per-operation tests come with the data
  operations. `Idempotency-Key` (condition 7) likewise.
- **Not adversarially verified**; TLS not configured; exposure stays refused.
- The benchmark figures describe this host only. One authentication writer job of 21 s, seen once under the stress
  load (beyond the design), was not explained; telemetry stayed complete and within its latency targets (11.9).
  Notification-to-commit is timed from the actual synthetic emission; it does not show that scheduled emission times
  were kept during a host interruption (12.4).

## 11. Independent review corrections and verification closure (20 Dec 2026)

An independent source review of this work raised seven findings (A-G). Each was investigated against the code
before anything changed. For every confirmed defect a regression test was written first and run against a preserved
copy of the pre-correction source (kept outside the repository, with content hashes), where it failed for the
reason the finding describes; then the code was corrected and the test passed. Tests that exercise new behaviour
(new states, fields or signatures) are listed separately: they fail on the old source because the behaviour did not
exist, not because they reproduce a defect. Sections 2 to 10 above have been updated to the corrected source.

### 11.1 Findings

| finding | severity (review) | investigation | outcome |
|---|---|---|---|
| A: administrative revocation forgets the client in memory before the store write; when the write fails, a refresh after the store recovers reactivates the client | high | reproduced: on the old source a refresh after recovery was accepted (`DID NOT RAISE RefreshRefusedError`), the stored client stayed unrevoked (`None` instead of `admin_revocation`) after an unrelated transaction and after cleanup, and a restart kept the client (`state_rollbacks` 0 instead of 1) | **defect, corrected**: pending revocations (11.2) |
| B: commit-then-anchor protocol: a failed anchor write followed by a restore can reactivate credentials | high | reproduced: a backup was taken, then a logout committed but its anchor write failed; after restoring the backup, store and anchor agreed, and the logged-out client's refresh credential was accepted again (200 instead of 401) | **defect, corrected**: the supported restore revokes every client of the restored copy, independent of the anchor; the anchor write is retried and reported (11.3) |
| C: logout does not enforce the client's enrolled origin | medium-high | reproduced: a logout from another allowed origin answered 204, ended the session and cleared the cookie | **defect, corrected**: logout is origin-bound like refresh (11.4) |
| D: shielded operations against `stop()` | medium-high | reproduced: a refresh still running at the stop put its client back into memory after the stop (`clients` 1 instead of 0), and the access credential it issued was accepted after the next start of the same service | **defect, corrected**: explicit lifecycle (11.5) |
| E: refresh reuse detection limited to the last 1 024 retired digests | medium | reproduced: a credential from before 1 100 rotations was refused as `unknown` instead of detected as `reused` (no family revocation), contrary to ADR-B11 condition 7 | **defect, corrected**: whole-family history with a generation cap (11.6) |
| F: documentation | documentation | confirmed: section 2 row 12 implied that the origin check protects the ticket ("`admit` checks `Origin` first"), whereas a refused attempt spends it (single-attempt policy, intended and kept); the threat model and the architecture spoke of three bootstrap operations without a bearer credential, where there are four (two public bootstrap, two refresh-cookie); the frontend guide's refresh example skipped the refresh after a 401 while the refused credential still looked unexpired | **corrected** (11.7) |
| G: performance and resource evidence too narrow | medium-high | the benchmark covered sequential latency only | **closed**: expanded benchmark with thresholds fixed before the first run (11.9) |

Not reproduced or intentional (no change): a refused WebSocket attempt spends its ticket (single-attempt policy,
ADR-B11 condition 13; `test_the_origin_is_checked_and_the_ticket_is_spent_by_a_refused_attempt`); a logout without
a session or with an already ended one answers 204 (idempotent by design); one application object serves one run
(the task supervisor refuses new tasks after its shutdown, and `serve` restarts by starting a new process), so
restart tests start a new service or application. Console enrolment was checked as asked: the client receives exactly
the scopes and the origin printed on the console, `admin` only when requested
(`test_admin_is_granted_only_when_requested`, `test_an_enrolment_code_is_single_use_expires_and_is_bound_to_its_origin`,
and the new HTTP test `test_console_enrolment_binds_exactly_the_scopes_and_origin_shown_on_the_console`, which passes on
the old source as well: no defect).

### 11.2 Revocation when the store fails (A)

| case | behaviour now | test |
|---|---|---|
| administrative revocation, store write fails | in force in memory at once (access credentials, tickets, open connections); answered 503; the client becomes a *pending* revocation (only clients that were active; at most 16) | `test_a_failed_revocation_still_ends_access_tickets_and_open_connections_at_once`, `test_only_active_clients_become_pending_revocations` |
| a later refresh, enrolment, logout or cleanup | the pending revocation is written inside that same transaction; the refresh of the revoked client is refused | `test_a_revocation_the_store_did_not_record_is_not_undone_by_a_later_refresh`, `test_an_unrelated_successful_transaction_records_the_pending_revocation`, `test_the_cleanup_retries_a_pending_revocation` |
| status | readiness `revocation_pending` (not ready) until a transaction commits it; counted as recorded only after commit; concurrent transactions record it once; a revocation deferred while another is being recorded stays pending | `test_readiness_reports_a_pending_revocation_until_the_store_records_it`, `test_overlapping_transactions_record_a_pending_revocation_once`, `test_a_revocation_deferred_while_another_is_recorded_stays_pending` |
| restart before it is recorded | the anchor is put one revision ahead when the revocation becomes pending, so the next start sees an older store and revokes every client (`state_rollback`); the first later transaction raises the stored revision to the anchor | `test_a_restart_before_the_store_records_a_revocation_revokes_every_client`; `test_auth_repository.py` (`hold_ahead`) |
| anchor not writable either | reported: the readiness detail says a restart would undo it, and the stop returns `authentication: revocation not recorded` | `test_without_a_writable_anchor_a_pending_revocation_is_reported_as_not_durable` |
| stop | the stop writes pending revocations when the store works again | `test_a_stop_records_a_pending_revocation_when_the_store_has_recovered` |
| repeating the revocation | answers 200 once the store works | `test_repeating_the_revocation_after_recovery_reports_success` |
| logout, reuse detection, expiry while the store fails | nothing changes, 503 (the client is identified by its refresh credential, which only the store knows); the next attempt repeats the check | `test_logout_while_the_store_fails_changes_nothing_and_can_be_repeated` |
| revocation racing refresh | serialised by the service lock (unchanged; existing tests) | `test_auth_service.py` |

Pending revocations live in memory and in the transactions that carry them: no second store, no plaintext file.

### 11.3 Anchor and restore (B)

| scenario | behaviour now | test |
|---|---|---|
| supported restore (`storage-restore`), any backup | every client of the restored copy is revoked (`state_rollback`) and its revision raised, in the transaction that prepares the copy, before it replaces the database; telemetry untouched; output `credential_clients_revoked` | `test_a_restore_after_a_failed_anchor_write_never_reactivates_a_credential`, `test_a_restore_ends_every_restored_client_and_keeps_the_telemetry`, `test_repeated_restoration_of_an_older_backup_never_reactivates`, `test_persistence_store.py` (edge cases of the revocation step) |
| backup from before the authentication schema | restored; the migration then creates empty credential tables (nothing to revoke) | `test_restoring_a_backup_from_before_the_authentication_schema` |
| interrupted restore, repeated | the repeated restore completes the same sequence and still ends the restored clients | `test_an_interrupted_restore_repeated_still_ends_the_restored_clients` |
| older database copied into place (not a supported restore) | detected by the anchor at the next start: every client revoked | `test_an_older_database_copied_into_place_is_detected_by_the_anchor` |
| anchor write fails | the transaction stays committed; the anchor write is retried with every later credential transaction and at the stop; readiness `anchor_stale` (ready), `auth-status` `anchor_behind`; `auth-reset` reports a failed anchor | `test_an_anchor_behind_the_store_is_reported_and_repaired_by_the_cleanup`, `test_auth_status_reports_an_anchor_behind_the_store` |
| crash recovery, unclean stop | unchanged: the store is the truth; the anchor never runs ahead except on purpose (pending revocation) | existing persistence tests |
| full trusted-state rollback (database and anchor replaced together), privileged local operator | **not detected** (residual risk, section 10) | - |

`0001_initial` is unchanged; no migration was added.

### 11.4 Logout and the cookie (C)

| request | answer | cookie | session |
|---|---|---|---|
| from the enrolling origin | 204 | cleared | ended |
| from another allowed origin | 403 `forbidden` | kept | unchanged |
| foreign origin, no `Origin`, no custom header, cross-site fetch metadata | 403 | kept | unchanged |
| without a cookie, with a malformed one, or with an already ended session | 204 (idempotent) | cleared | - |
| with a rotated-out cookie (from any origin) | 204 and the family is revoked as reuse | cleared | ended |
| logout racing refresh | serialised; afterwards no credential of the client works | - | ended |

Tests: `test_logout_from_another_allowed_origin_neither_ends_the_session_nor_clears_the_cookie`,
`test_a_refused_logout_changes_nothing_and_keeps_the_cookie` (5 cases),
`test_logout_without_a_session_is_idempotent_from_any_allowed_origin`,
`test_logout_with_a_rotated_out_cookie_is_a_reuse_from_any_origin`,
`test_concurrent_logout_and_refresh_leave_no_valid_credential`; repository and service tests for each outcome.

### 11.5 Shutdown lifecycle (D)

States: `starting` → `volatile`/`persistent` → `stopping` → `stopped`. `stop(timeout)`: new operations are refused at
once (503); running operations are awaited up to the deadline (the application's `shutdown_timeout_s`); pending
revocations are recorded and the anchor retried while the writer is still available; the run epoch is advanced and
memory cleared; the result lists what did not finish (`authentication: N operation(s) still running`,
`authentication: revocation not recorded`), which the application adds to its shutdown report. An operation that
finishes after its run changes nothing (epoch check after every store call), whether it was queued for the writer or
already in the store. `start` begins a new epoch with empty memory. The application stops authentication after its
supervised tasks and before telemetry, so the ingestion shutdown sequence and its guarantees are unchanged and the
writer outlives the authentication drain. Tests (controlled gates and events, every wait bounded, no sleeps):
`test_an_operation_in_flight_at_the_stop_cannot_repopulate_memory`,
`test_a_restart_never_inherits_credentials_from_before_the_stop`, `test_nothing_is_accepted_once_the_stop_has_begun`,
`test_a_stop_reports_work_it_could_not_finish_and_the_late_result_is_discarded`,
`test_a_cleanup_cancelled_by_the_shutdown_is_drained_by_the_stop`,
`test_repeated_starts_and_stops_keep_no_state_between_them`,
`test_the_shutdown_reports_an_authentication_operation_it_could_not_finish` (whole application),
`test_operations_outliving_the_stop_change_nothing_whether_in_the_store_or_queued`,
`test_a_start_without_a_stop_keeps_nothing_of_the_previous_run`.

### 11.6 Reuse history and its bound (E)

The largest activity of one family over its life: the absolute lifetime is 30 days; the frontend refreshes about one
minute before the 15-minute access credential expires, so one browser renews about every 14 minutes: 30 x 24 x 60 /
14 = 3 086 renewals. Reloads and tabs that cannot share a credential add renewals (about 170 a day are covered by the
margin). The bound chosen is `max_refresh_generations` = 8 192 per family (configurable 2 to 65 536): every digest of
the family is kept until the family ends, so a reuse is detected at any point of its life; the 8 192nd generation can
no longer be rotated (`rotation_limit`: 401, cookie cleared, the client is recorded as expired, the browser enrols
again). The digests of active families are bounded by 16 clients x 8 192 = 131 072 rows of 64-character digests (a
measured family at the cap: 8 192 rows, about 6 MB of database including the rest of the test store, section 11.9).
The purge deletes a family only after it has ended and the 7-day retention has passed. *Corrected in section 12:* this
paragraph originally gave 131 072 as the bound of all stored digests, but ended families kept every digest during the
retention period; they now keep only their last digest, and the total is accounted in section 12.2. No custom cryptography, no JWT; the digests are the
existing domain-separated SHA-256 values. Tests: `test_reuse_of_an_early_refresh_credential_is_detected_after_many_rotations`
(1 100 rotations), `test_a_family_ends_at_its_maximum_number_of_rotations`, repository tests of the cap at its bounds and
of the purge keeping live families; the benchmark's `stored_state` section rotates one family to the default cap.

### 11.7 Documentation corrections (F)

Frontend guide: the four non-bearer operations listed with their credentials; access credential per tab in memory;
Web Locks for one refresh at a time and `BroadcastChannel` to share the result and announce the end of a session,
with the fallback when either is missing; the refresh example now passes the refused credential so that a 401 always
leads to a real refresh (the earlier example could skip it); answers to refresh (200, 401, 403, 429, 503) with
`Retry-After` and backoff; strict-rotation consequences (no parallel refresh, never abort a sent refresh, a lost
response ends the session); the 8 192-renewal limit; behaviour across a backend restart; logout origin and
propagation to other tabs; a 503 administrative revocation is not confirmed; tickets are spent by any attempt; the
readiness states; development topology (one frontend origin per host name). Contract, threat model, architecture,
ADR-B11 (second amendment), realtime contract, verification strategy, implementation status, integration matrix and
README updated accordingly.

### 11.8 Pre- and post-correction regression evidence

Run against the preserved pre-correction source with the new tests copied in: 35 test cases (the new tests of `test_auth_recovery.py`, the new restore and anchor tests of `test_auth_persistence.py`
and the new logout tests of `test_auth_http.py`): **27 failed, 8 passed**, and one of the failed tests also reported a
teardown error (`coroutine 'AuthService.refresh' was never awaited`, because the old `end_session` had no `origin`
parameter). The defect demonstrations failed for the reason of the finding: A, `DID NOT RAISE RefreshRefusedError`, the
stored revocation reason `None` instead of `admin_revocation`, `state_rollbacks` 0 instead of 1; B, the refresh after the
restore answered 200 instead of 401; C, the logout from another allowed origin answered 204; D, `clients` 1 instead of
0 after the stop and a stale access credential accepted after the next start; E, `unknown` instead of `reused`. The other
failures concern new interfaces (readiness `revocation_pending`, `anchor_stale` and `stopping`, the `origin` argument of
`end_session`, `max_refresh_generations`, the restore field `credential_clients_revoked`, the anchor retry). The 8 that
passed check behaviour the old source already had: a failed revocation still ends access at once, repeating a revocation
after recovery, the five refused-logout cases of `test_a_refused_logout_changes_nothing_and_keeps_the_cookie`, and the
idempotent logout. On the corrected source all of
them pass (section 3). Expectations that changed, with the reason:

| test | before | now | reason |
|---|---|---|---|
| `test_auth_service.py` failing-store revocation test | asserted that the store did not record the revocation and readiness `persistence_failed` (it documented the defect) | readiness `revocation_pending`; a later refresh is refused | finding A |
| `test_auth_service.py` logout tests | `end_session(token)` | `end_session(token, origin)`; another allowed origin raises `OriginRefusedError` | finding C |
| `test_auth_service.py`, `test_auth_recovery.py` stop calls | `stop()` synchronous | `await stop(timeout_s)` returning the unfinished work | finding D |
| `test_auth_repository.py` purge test | retired digests beyond the bound pruned | every digest of a live family kept; purge reports `expired` and `deleted` only | finding E |
| `test_auth_persistence.py` restore test | restored clients revoked at the next start by the anchor (`state_rollbacks`) | revoked by the restore itself (`credential_clients_revoked` 1); the anchor path is tested by copying an older database into place | finding B |

### 11.9 Performance, resources and interference (G)

Tool: `tools/auth_benchmark.py` (development tool; about 40 minutes; raw results are written outside the repository).
The thresholds were recorded before the first measured run and were not changed afterwards. One amendment was made
before any result existed: a sub-millisecond stability rule, and a clarification that the telemetry variants drive the
service interface, which has no rate limiter. Each section runs in its own child process, twice (run 1 and run 2). A
series whose p95 differs between the runs by more than a factor of 2 (or by more than 0.5 ms when both are under
1 ms) is run a third time, and a verdict passes only if every run passes. The default store is called "memory" and
the SQLCipher store with DPAPI "encrypted". "In-process" means the ASGI application driven on its own event loop
without a socket. "Runtime server" means a real `serve` process on 127.0.0.1, timed on the client side. Timing uses
`perf_counter_ns`, with 50 warm-up calls discarded per series. CPU is process CPU time divided by wall time. Memory is
the Windows working set. Machine: Windows 11, 12 logical CPUs, Python 3.11.6, nothing else running. Measured run:
20 Dec 2026, 53 minutes.

| id | threshold (source) | result, run 1 / run 2 | verdict |
|---|---|---|---|
| T1 | each authentication operation, sequential, in-process: p95 <= 100 ms (REST target) | memory p95 (ms): identity 4.2 / 4.7; ticket 3.3 / 4.0; WebSocket admission 2.3 / 3.2; refresh 5.4 / 9.3; enrolment 9.2 / 9.8; logout 5.3 / 7.0; admin revocation 5.0 / 5.4; reuse detection 5.6 / 5.6. Encrypted: identity 3.5 / 3.7; refresh 13.4 / 21.1; enrolment 17.7 / 24.5; logout 14.5 / 15.6; admin revocation 19.3 / 12.4; reuse detection 20.3 / 14.4 | pass |
| T2 | rejected requests: expected status 100 %, 429 and 503 with `Retry-After`, p95 <= 100 ms | missing, malformed or unknown, expired and revoked 401; insufficient scope and rejected origin 403; rate-limited 429; overload 503: every request as expected, p95 2.6 to 4.4 ms; 40 accepted before the limit (the burst) | pass |
| T3 | identity concurrency 1/4/16/32/48 (in-process): up to 32 only 200; at 48 only 200 or 503 with `Retry-After` | up to 32: every answer 200 (peak in flight 31). At 48: 1 312 x 200 and 656 x 503, every 503 with `Retry-After`, peak in flight 32. Throughput about 520 to 730 requests/s | pass |
| T4 | identity at 16 concurrent clients: p95 <= 100 ms (provisional) | p95 36.7 to 40.7 ms; at 32, 69.8 to 87.9 ms | pass |
| T5 | 16 clients each rotating its own family 40 times concurrently: every rotation 200, no false reuse, no revocation, generations kept | memory: p95 60.8 / 68.3 ms, 319 / 288 rotations/s; encrypted: p95 287 / 312 ms, 59 / 74 rotations/s; 640 x 200, no reuse detected, no client revoked, 41 rows per family (every generation) | pass |
| T6 | production limits, burst of 100 identity requests: 40 to 40 + 20 x elapsed + 1 accepted, the rest 429 with `Retry-After` | 47 / 48 accepted (bound 48.2 to 49.7), the rest 429 with `Retry-After` | pass |
| T7 | production limits, 4 clients for 60 s: no 429, T1 holds | identity p95 6.2 / 5.3 ms (memory), 8.2 / 10.3 ms (encrypted); no 429 on the load. The fourth enrolment waited 20 s for the enrolment-code limit (3 per minute), as designed | pass |
| T8 | `service.authenticate` p99 <= 1 ms (provisional) | 0.008 / 0.009 ms (memory), 0.005 / 0.007 ms (encrypted) | pass |
| T9 | after the lifecycle run and cleanup: no tickets, codes, operations in flight or pending revocations; event-loop tasks back to the start count; working set <= +25 MB (provisional) | all zero; tasks back to the start count; growth about 3.5 MB | pass |
| T10 | stored state: every generation of a living family kept; purge removes ended clients after retention; a family at the cap has 8 192 rows | purge: 5 clients before, 2 marked expired, 3 deleted with every digest, 2 kept. Cap: 8 191 rotations accepted, the next refused `rotation_limit`, 8 192 rows, database about 6.1 MB. Lifecycle store: 1 002 clients and 1 802 tokens, every generation kept (measured before section 12, when ended families kept every digest; rerun in section 12.6: 1 552 digests) | pass |
| T11 to T13 | telemetry (4 synthetic devices, real time, 5 min) with no / representative / stress authentication: complete, no overflow, peak working set <= 300 MB; notification-to-commit p95 <= 1 s, max <= 2 s; CPU <= 10 % (not for stress) | see the next table | pass |
| T14 | representative authentication adds <= 50 ms to the telemetry p95 (provisional) | +1.4 ms / -3.2 ms | pass |
| T15 | `auth.stop` under representative load: nothing unfinished, telemetry complete afterwards, <= 1 s | 0.1 ms, nothing unfinished, telemetry complete | pass |
| T16 | runtime server, production limits, paced: p95 <= 100 ms; a burst beyond the limit gets 429 with `Retry-After` | identity 4.1 / 3.8 ms, ticket 4.2 / 4.7 ms, refresh 38.6 / 34.4 ms; burst: 43 accepted, 37 x 429 with `Retry-After`; logout 204; clean exit; no credential in the 37 log lines | pass |

All 32 verdicts passed in both runs. One series was unstable (`telemetry_representative` cleanup latency). Its third
run passed.

Telemetry interference (encrypted store, shared writer; windows emitted in 5 minutes, 240 or 241 depending on the cut-off):

| variant | stored / emitted | notification-to-commit p95 / max (s) | process CPU | writer busy | authentication |
|---|---|---|---|---|---|
| none | 240/240 and 240/240, no gap, loss or duplicate | 0.301 / 0.320 and 0.316 / 0.343 | 2.4 % / 2.1 % | 2.3 % / 2.2 % | - |
| representative | 240/240 and 241/241, no gap, loss or duplicate | 0.303 / 0.312 and 0.312 / 0.322 | 2.4 % / 2.6 % | 2.4 % / 2.4 % | 53 to 55 writer jobs; refresh p95 about 35 / 31 ms |
| stress (beyond the design) | 241/241, no gap, loss or duplicate | 0.536 / 1.544 and 0.293 / 0.303 | 55 % / 61 % | 95 % / 94 % | about 20 000 writer jobs; refresh p95 about 270 ms; peak working set about 101 MB; stop 0.22 to 0.24 s, nothing unfinished |

Run 1 of the stress variant contained one writer job of 21.3 s for authentication (refresh maximum 22.3 s; telemetry
write maximum 417 ms). The process CPU time over that interval was far below wall time, which suggests the process
was not scheduled; the cause is not proven. No telemetry window was lost and T12 still held. Run 2 and an additional
informational stress run did not repeat it (largest job 95 ms, p95 0.30 s). Limitation: the instability rule compares
only latency series in milliseconds, so the telemetry latency in seconds was not checked by it; the stress p95 ratio
between the runs was 1.83, under the factor of 2 in any case. Notification-to-commit starts when the window is actually emitted, not
at its scheduled time; it does not show that the emission schedule was kept during such an interruption (12.4).

Interpretation: on the shared single writer, authentication at the representative rate has no measurable effect on
telemetry. Continuous refresh from 16 clients (far beyond the design) keeps the writer about 95 % busy and raises the
telemetry latency, still within its targets. The 32-request bound and the rate limits answer excess load with 503 and
429 plus `Retry-After`, as specified. These are measurements on one development machine, not capacity guarantees.

### 11.10 ADR-B11 traceability after the corrections

Section 2 holds the full matrix, updated to the corrected source. Effect of the corrections on each condition:

| # | condition (short) | status | effect of the corrections | verification added |
|---|---|---|---|---|
| 1 | CSPRNG, opaque | met | none | - |
| 2 | short-lived access, bounded refresh | met | none (lifetimes unchanged) | - |
| 3 | issuance, expiry, rotation, revocation | met | strengthened: a revocation the store did not record stays in force and is recorded later or replaced by revoking every client (A); a supported restore revokes every restored client (B); no operation outlives its run (D) | `test_auth_recovery.py`, restore tests; M173-M178, M183-M188 |
| 4 | least privilege | met | none; console enrolment checked: exactly the scopes and origin shown, `admin` only on request | `test_console_enrolment_binds_exactly_the_scopes_and_origin_shown_on_the_console` |
| 5 | device and session authorisation | mechanism | none | - |
| 6 | object-level authorisation | mechanism | none | - |
| 7 | replay and reuse protection | met (credentials); `Idempotency-Key` pending | strengthened: every digest of a living family kept; a family ends at 8 192 generations (E); an ended family keeps only its last digest (section 12) | reuse after 1 100 rotations, cap tests; M189, M190; M144 retargeted |
| 8 | only hashes stored | met | none: pending revocations are held in memory and written by later transactions; no second store, no plaintext file | - |
| 9 | no long-lived bearer credential in web storage | met (server side) | frontend guide corrected (refresh after a 401 always performed) | review of the guide |
| 10 | cookie strategy | met | a refused logout keeps the cookie | `test_a_refused_logout_changes_nothing_and_keeps_the_cookie`; M182 |
| 11 | CSRF | met | strengthened: logout bound to the enrolling origin (C) | logout tests; M181, M182 |
| 12 | exact-origin CORS, WebSocket origin | met | documentation corrected: a refused attempt spends the ticket (intended) | existing test |
| 13 | WebSocket tickets | met | tickets dropped at the stop and never carried into a new run (D) | lifecycle tests; M186 |
| 14 | no credential in URLs, logs, errors | met | none; the runtime-server benchmark checked its log for every credential it used (none found) | benchmark T16 |
| 15 | one-time console code | met | none (verified, see 4) | as 4 |
| 16 | no hardcoded credentials | met | none; the benchmark generates every credential through the service | bandit |
| 17 | every credential expires and has scopes | met | a refresh family now also ends at its generation cap | as 7 |
| 18 | enforced on loopback, no bypass | met | none | - |
| 19 | TLS for any exposure | met (exposure refused); adversarial verification pending | none | - |
| 20 | fail closed | met | strengthened: readiness `revocation_pending` (not ready) and `anchor_stale`; a stopping service refuses new operations; a failed logout changes nothing (503) | M177, M179, M180, M183 |

### 11.11 Verification of the corrected source

All on the final source, development environment unless stated, 20 Dec 2026:

| check | result |
|---|---|
| full suite with coverage | **1 332 passed** (section 3). The first full run found one intermittent test, `test_auth_http.py::test_read_rate_limit_per_client` (1 failed, 1 331 passed): it sent 45 identity requests against the 20/s, burst-40 read limit on the real clock and expected a 429; under coverage on a loaded machine the bucket refilled during the burst. The test now holds the test clock and asserts more: exactly 40 accepted then 429 with `Retry-After`, another client unaffected, and the refill after one second. The repeated full run passed |
| coverage | statements 99.05 %, branches 97.76 % (before the corrections 99.03 % and 97.68 %); every authentication file 100 % statements and branches; every critical file at least 92 % branches (lowest `ble/gate.py` 93.45 %, unchanged); `persistence/store.py` 97.62 % (section 4) |
| mutation | **190/190 killed**, every one by a behavioural test failure; working tree unchanged (237 files hashed); M141 and M144 retargeted, M173-M190 added (section 5) |
| ruff check, ruff format, mypy strict | no findings; 133 files formatted; no issues in 78 source files |
| bandit | no findings; the three `# nosec` markers of the benchmark are written as the repository's other markers are (section 6) |
| pip-audit (`runtime.txt`, `development.txt`, `ble.txt`, hash-required) | no known vulnerabilities |
| hash-lock consistency | `requirements/` and `pyproject.toml` unchanged from `28866ca`; the development lock and the runtime lock installed with `--require-hashes` into new environments (section 8) |
| pip check | no broken requirements (development, fresh and runtime-only environments) |
| check-config | exit 0, with defaults and with allowed origins set |
| contract consistency | `export-contracts --check` exit 0; the operation matrix covers the planned contract exactly (`test_the_matrix_covers_the_planned_contract_exactly_with_its_scopes`), every served operation has markers matching it, and a route outside it stops the start |
| authentication, HTTP, WebSocket, migration, reset, concurrency and crash tests | part of the full suite: `test_auth_*.py` (277 tests), `test_persistence_migrations.py`, `test_persistence_crash.py`, `test_persistence_restore.py`, `test_persistence_store.py` |
| redaction | `test_auth_redaction.py`; the runtime-only demonstration and the runtime-server benchmark found no credential in their logs |
| benchmark | 32/32 verdicts in both runs (11.9) |
| BLE reference client | 5 tests OK in its own environment; `pip freeze --all` digest unchanged |
| runtime-only install | 23 distributions, synthetic demonstration including the logout origin binding (section 8) |
| three fresh hash-locked runs | 1 332 passed each (section 8) |
| protected artifacts | the untracked evaluation summary unchanged (SHA-256 as expected); no tracked file outside the backend and this documentation folder changed; firmware, hardware and ML files unchanged |
| repository hygiene | 66 changed or new files, all under `software/backend` and `documentation/system-architecture`; `git diff --check` clean; index empty; nothing staged or committed |

### 11.12 Guarantees after the corrections

Supported: a revocation, once answered 200, is recorded in the store; a revocation answered 503 is in force in the
running gateway and either recorded by a later transaction or, if the gateway restarts first, replaced by the
revocation of every client (unless the anchor could not be written either, which is reported; with two pending
revocations overlapping a transaction this held only after the correction in section 12.1); no supported restore
brings back a client; a logout from the wrong origin changes nothing; after `stop` no operation of that run changes
memory; reuse of any credential of a living family is detected. Not guaranteed: detection of a database and anchor
replaced together; outcome of a store write still blocked after the shutdown deadline (reported); anything requiring
adversarial verification or TLS (not done).

## 12. Residual verification and closure (20 Dec 2026)

A residual review of the corrected source (section 11) raised two questions about the durability of pending
revocations and about the storage bound (12.1, 12.2), asked for fresh static evidence (12.3) and a qualification of
the latency measurement (12.4), and asked for the protected-artifact population to be reconciled (12.5). One defect was
confirmed and fixed (12.1); the storage bound was corrected together with the stored state it describes (12.2).
Sections 3 to 8 were updated to the final source; 12.6 lists the verification.

### 12.1 Overlapping pending revocations

**Defect (confirmed on the source of section 11).** A second revocation that the store did not record while a
transaction carrying only the first was on the writer was not protected against a restart. `hold_ahead` saw the
anchor already ahead of the last committed revision and returned without writing; the running transaction then
committed at that revision and wrote the anchor equal to it. A restart found database and anchor consistent and the
second client was active again, while readiness reported that the anchor would make a restart revoke every client.
Four behavioural tests failed on that source (two restarts found no rollback, two readiness reports claimed the
anchor protection); the repository-level tests failed there only because of the changed `hold_ahead` signature, which
is not counted as a demonstration.

**Fix.** `CredentialBackend` keeps the set of client ids whose revocation is pending (under a lock shared by the
writer thread and the event loop):

* a transaction is given the pending ids it carries; if any other id is pending, it puts the anchor above its own
  commit before committing, so committing cannot bring database and anchor level again;
* `hold_ahead` measures against the revision being committed, not only the last committed one;
* the anchor written after a commit never lowers a hold already in place;
* an id is removed from the set only when a transaction that carried it has recorded it;
* readiness reads whether the hold is actually in place (`revocation_pending` says "the anchor makes a restart revoke
  every client" only then, otherwise "a restart would undo it").

| invariant | test |
|---|---|
| recording one pending revocation cannot remove the restart protection of another | `test_recording_one_pending_revocation_keeps_the_restart_protection_of_another` |
| a transaction acknowledges only the pending work it recorded | the same test (the second id stays pending and reported); `test_overlapping_transactions_record_a_pending_revocation_once` |
| readiness never claims a guarantee the anchor cannot give | `test_readiness_never_claims_a_restart_guarantee_the_anchor_cannot_give`, `test_a_hold_lost_with_the_anchor_is_reported_and_regained_when_it_works_again` |
| a crash after a commit keeps the other revocation protected at the restart | `test_a_crash_right_after_the_commit_keeps_the_other_revocation_protected` |
| the hold is measured against the revision being committed | `test_a_hold_during_a_commit_is_measured_against_the_revision_being_committed`, `test_a_transaction_not_carrying_a_pending_revocation_puts_the_anchor_ahead_of_its_own_commit` |
| every durable mechanism failing is reported truthfully | `test_with_every_durable_mechanism_failing_the_overlap_is_reported_at_the_stop` |
| existing guarantees kept | the 24 recovery tests of section 11 and the full suite |

Mutants M191-M195 disable each part (the uncovered hold, the committing revision, the no-lowering rule, readiness
reading the hold, removal of only the recorded ids); M179 was retargeted to the new condition with the same rule.

Supported guarantee after the fix: while the store and the anchor file are writable, a revocation answered 503 stays
in force in the running gateway and a restart before it is recorded revokes every client, whatever other
transactions run meanwhile. If the anchor cannot be written either, readiness and the stop say so; nothing then
protects that revocation against a restart.

### 12.2 Storage accounting

The bound of section 11.6 (16 × 8 192 = 131 072 rows) counted only the active families. Ended families are kept for
7 days and, before this correction, kept every digest, so the real bound was set by the rate limits: up to about
1.6 million rotations and 160 000 enrolments in 37 days, about 1.76 million digest rows.

**Correction.** When a family ends (logout, administrative revocation, reuse, expiry, revocation of every client,
the purge marking it expired, a supported restore), its digests are deleted except the last. Reuse detection of an
active family is unchanged (every generation kept); presenting an earlier credential of an ended family now finds
no row and is refused as unknown, with the same answer (401 "The session has ended; enrol again.", cookie cleared).

| quantity (default configuration) | bound |
|---|---|
| active families | at most 16 clients × 8 192 generations = 131 072 digest rows |
| ended clients kept | enrolments within the 7-day retention: the enrolment-code limit (3 per minute, burst 3) allows at most 3 + 3 × (7 × 1 440 + 1) = 30 246, plus the 16 previously active = 30 262 (+3 for each restart within the window, which refills the bucket) |
| ended-family digests | one per ended client: at most 30 262 |
| total | at most 161 334 digest rows and 30 278 client rows |
| cleanup | every 60 s; deletes clients ended more than 7 days ago, with their last digest |
| supported limits | `max_clients` 16, `max_refresh_generations` 8 192 (2 to 65 536), retention 7 days: fixed in code, not configurable at run time |
| database size | measured at the total bound, written densely: 42 774 528 bytes (40.8 MiB, about 265 bytes per digest row including client rows and indexes); the benchmark's rotation loop writes less densely (about 0.7 KB per row). SQLite keeps the file at its high-water size until `VACUUM`, which runs only after a session deletion |

Tests: `test_a_family_that_ends_keeps_only_its_last_digest_and_a_live_family_keeps_all` (six end paths) and
`test_a_restored_copy_keeps_only_the_last_digest_of_each_ended_family`; seven failures on the source before the
correction. Mutants M196 (no pruning) and M197 (no pruning on restore). Three expectations changed (12.7).

### 12.3 Static evidence

Fresh runs on the final source, 2026-12-20, development environment, each exit 0: `ruff check .` (no findings),
`ruff format --check src tests tools` (132 files; `.` 133), `mypy src tools` (strict, 78 source files), `bandit -c
pyproject.toml -r src tools` (no findings, 17 083 lines, 13 specific test ids disabled), `pip check`, `pip_audit
--require-hashes --disable-pip --no-deps` on the three locks (no known vulnerabilities), `check-config` (defaults and
with an allowed origin), `export-contracts --check`. The three suppressions in `tools/auth_benchmark.py`, reviewed
individually:

| line | marker | purpose |
|---|---|---|
| `import subprocess` | B404 | the benchmark runs each section in its own child process and starts a real `serve` process; no shell anywhere |
| `subprocess.Popen` of `serve` | B603 | fixed argument list (this interpreter, `-m auralis_backend serve`); configuration by environment with inherited `AURALIS_` variables removed; loopback only; no credential in arguments or environment |
| `subprocess.run` of a section | B603 | this interpreter and this file; the section name restricted to a fixed list, the output path created by the benchmark, the duration parsed as a number |

The other ten disabled ids are in tools unchanged from `28866ca`.

### 12.4 Latency measurement and the 21.3 s writer job

Notification-to-commit is timed from the moment the benchmark emits each synthetic window (`perf_counter` read
immediately before the emission) to the moment its record is published after the commit. Emission is paced by a
schedule; after a stall the loop emits the overdue windows without sleeping. The measurement therefore does not show
whether the scheduled emission times were kept during a host interruption: a pause in the benchmark process delays
the emissions themselves, and that delay is not in the reported latency. The 21.3 s authentication writer job of
stress run 1 (11.9) is kept as recorded; its cause is not established. Original and later stress results are kept
(11.9 and 12.6).

### 12.5 Protected artifacts

Two populations were reported. The 341-file manifest was recorded before the authentication work (18 Dec 2026) and
covers the telemetry documentation (8), firmware (55), hardware (79), research (5), the BLE reference client (12),
the ML models (178, including the untracked evaluation summary) and testing (4). The 311 files of the correction
report were a narrower selection: the tracked ML-model, firmware and hardware files only. Both checks are subsets of
the same unchanged population. On the final source the 341-file manifest verified 341/341, the earlier 20-file list
20/20 (all within the 341), and the untracked evaluation summary has its recorded SHA-256.

### 12.6 Verification of the final source

All on the final source, 20 Dec 2026, development environment unless stated. Production behaviour changed (12.1,
12.2), so nothing was carried over from section 11 except where marked:

| check | result |
|---|---|
| defect demonstration | on the source of section 11: 4 behavioural failures for 12.1, 7 for 12.2; on the final source those tests pass |
| full suite with coverage | **1 346 passed**, 398.8 s |
| coverage | statements 99.05 % (7 647/7 720), branches 97.77 % (1 664/1 702); every authentication file 100 % statements and branches; lowest critical file `ble/gate.py` 93.45 %, unchanged. A first run of the corrected source showed two branches of `auth/service.py` that no input could reach (a check for a missing backend in two helpers only ever called with one, 97.66 % overall); the helpers now receive the backend from their callers, and the full run was repeated |
| mutation | **197/197 killed**, each by a behavioural test failure; working tree unchanged (237 files hashed); no invalid or timed-out mutant |
| three fresh hash-locked runs | 1 346 passed each (section 8) |
| runtime-only install | 23 distributions; check-config exit 0; the synthetic flow and smoke test as in section 8; no credential in the log |
| static analysis, audit, configuration, contracts | as 12.3, rerun after the last source change, every command exit 0 |
| benchmark | full rerun (46 minutes): **32/32 verdicts in both runs**, no unstable series. T10: a family at the cap holds 8 192 rows and, once ended, 1; lifecycle store 1 002 clients, 1 000 ended, 1 552 digests, every living family complete, every ended family with its last digest only (before 12.2: 1 802 digests). T1 encrypted p95 of the writing operations 12 to 21 ms; T5 encrypted p95 235 / 169 ms; T12 notification-to-commit p95 0.28 to 0.30 s, maximum 0.44 s; stress-variant largest authentication writer job 141 / 56 ms (the 21.3 s job of 11.9 did not recur; its cause remains unknown); T14 +1.4 / -0.7 ms; T16 refresh p95 21 / 20 ms, no credential in the log |
| protected artifacts | the 341-file manifest 341/341; the untracked evaluation summary unchanged; no file outside `software/backend` and `documentation/system-architecture` changed |
| repository hygiene | the same 66 changed or new files as after section 11; `git diff --check` clean; index empty; nothing staged or committed |

Evidence carried over unchanged: the BLE reference-client tests (no shared file changed) and the protected-artifact
composition (12.5).

### 12.7 Changed expectations

| test | before | after | reason |
|---|---|---|---|
| `test_auth_recovery.py`, generation cap | the first credential, after the family ended at the cap: `revoked` | `unknown` (the last credential is still `revoked`) | an ended family keeps only its last digest |
| `test_auth_repository.py`, generation cap | stored generations `[1, 2, 3]` | `[3]` | same |
| `test_auth_service.py`, parallel refresh | refusal reasons a subset of {`reused`, `revoked`} | exactly `reused` once and `unknown` three times (stricter) | same; the HTTP answer is identical |
| `test_auth_repository.py` catch-up test, recovery shutdown stub, `FlakyBackend` | old signatures | carry the pending ids (`covered`) and call `recorded` | interface of 12.1 |
