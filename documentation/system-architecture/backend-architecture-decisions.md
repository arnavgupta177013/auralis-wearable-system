# Backend architecture decisions

Each record has the same fields. *Status* is `accepted` (implemented and verified in this foundation), `accepted
(design)` (decided, implementation in a named later milestone), or `proposed` (needs a decision by the project).
Architecture: [backend-architecture.md](backend-architecture.md).

**Scope note (13 Dec 2026).** "P1" in these records names the perfboard prototype on which the decisions were taken.
The P4 perfboard has replaced P1 as the prototype (hardware reconciliation of 13 Dec 2026). Every decision stated for
P1 applies unchanged to P4; no decision was reopened, and the recorded approvals and their dates (including ADR-B11,
conditions 1-20) stand as recorded. Technical changes caused by P4 are listed as dated amendments to ADR-B03 and
ADR-B04.

| id | decision | status |
|---|---|---|
| ADR-B01 | Local-first modular monolith | accepted |
| ADR-B02 | Python 3.11, FastAPI, Pydantic v2, Uvicorn | accepted |
| ADR-B03 | Reuse the BLE reference client; no second decoder | accepted |
| ADR-B04 | Compatibility is a fail-closed policy assessment, re-run on every connection | accepted |
| ADR-B05 | Loopback only; network exposure prohibited until the security milestone | accepted |
| ADR-B06 | Canonical domain contracts: null stays null, origin is explicit, the score is a logit | accepted |
| ADR-B07 | SQLite in WAL mode, SQLAlchemy 2, Alembic | accepted |
| ADR-B08 | Contract-first API: planned operations published, never served | accepted; amended 21 Dec 2026 (13 device operations served) and 23 Dec 2026 (8 session operations served) |
| ADR-B09 | WebSocket with single-use tickets, per-connection sequence and bounded queues | accepted (design); ticket issuance and admission implemented |
| ADR-B10 | Synchronisation by change feed; no lossless-sync promise | accepted (design); internal feed implemented |
| ADR-B11 | Local bearer tokens with scopes for P1; OAuth 2.0 / OIDC with PKCE deferred | accepted; implemented 20 Dec 2026, review corrections and residual verification the same day; conditions 5-7 applied to the device operations 21 Dec 2026 and to the session operations 23 Dec 2026 (per remaining data operation and adversarial verification pending) |
| ADR-B12 | Privacy-aware operational logging | accepted |
| ADR-B13 | Isolated environment with hash-locked dependencies | accepted |
| ADR-B14 | Two-sided time: device-monotonic and gateway UTC, bounded estimates | accepted |

---

## ADR-B01 Local-first modular monolith

| field | content |
|---|---|
| context | One wearable, one user, one computer. The device talks BLE, which reaches only a few metres. The project has no operations team and no cloud budget, and core P1 operation must not require a cloud service. |
| problem | Where the gateway, storage and API run, and how they are divided. |
| alternatives | (a) one local process with internal modules; (b) separate local services (gateway, API, store) with IPC; (c) cloud backend with a thin local relay; (d) everything inside the frontend application. |
| selected | (a): a single Python process, one package, strict inward dependency direction (`domain` ← `ble` ← services ← `api`). |
| justification | BLE forces a local component anyway. (b) adds IPC failure modes without isolation benefits at this scale. (c) moves health-adjacent data off the device's owner by default and needs infrastructure. (d) ties BLE handling to one frontend technology and blocks a second client. |
| security | Smallest attack surface: one listener on loopback, no remote service, no shared credentials. |
| scientific | One code path from wire to storage, so provenance is complete and testable end to end. |
| resource | One Python process; measured idle start-up 1.6 s. Memory not yet measured (verification matrix). |
| compatibility | Any frontend that speaks HTTP and WebSocket on loopback. |
| limitations | A single process is a single failure domain; containment is by boundaries inside the process (architecture section 7). No multi-user hosting. |
| migration / reversal | Module boundaries match possible service boundaries; the gateway could be split out behind the same domain records if a hub deployment requires it. |
| verification | Import-direction checks by review; containment tests for lifecycle and gate. |
| status | accepted |

## ADR-B02 Python 3.11, FastAPI, Pydantic v2, Uvicorn

| field | content |
|---|---|
| context | The reference client, firmware tools and research code are Python 3.11. The specification proposes FastAPI, Pydantic v2 and Uvicorn. |
| problem | Language, web framework, validation library and server. |
| alternatives | FastAPI / Starlette / Litestar / aiohttp; Pydantic v2 / attrs + cattrs / msgspec; Uvicorn / Hypercorn; Node or Go gateway. |
| selected | Python 3.11; FastAPI 0.168.0 (Starlette 1.10.0); Pydantic 2.14.4 with pydantic-settings 2.16.4; Uvicorn 0.56.0 (versions as locked 2026-12; ADR-B13). |
| justification | Same language as the reference client, so the gateway imports its decoder directly (ADR-B03). Pydantic v2 gives strict, immutable models and generates JSON Schema 2020-12, which serves as the frontend contract. FastAPI generates OpenAPI 3.1 from those same models. Uvicorn is the reference ASGI server for both. |
| security | `extra="forbid"`, `frozen`, `allow_inf_nan=False` on every contract model; no server header; docs routes off. |
| scientific | Validation rules are code that tests can mutate (mutation check), not prose. |
| resource | Pure-Python dependencies plus `pydantic-core` (Rust) wheels for Windows x64. |
| compatibility | Python 3.11 only (project standard); the research environment is not touched. |
| limitations | FastAPI and Starlette release frequently; locked versions must be refreshed deliberately. Starlette's test client required `httpx2` instead of `httpx` under warnings-as-errors. |
| migration / reversal | Domain models do not depend on FastAPI; another ASGI framework could serve them. |
| verification | 489 tests (including `test_packaging.py`: declarations, locks and installed environment agree), a fresh environment built from the locks, a runtime-only environment that serves without any development package, mypy strict on all 33 source files, ruff, bandit, pip-audit (test record). |
| status | accepted |

## ADR-B03 Reuse the BLE reference client; no second decoder

| field | content |
|---|---|
| context | `software/ble-reference-client` implements protocol v1.1 framing, CRC, reassembly and decoding, and is tested against the firmware's golden vectors. |
| problem | How the gateway decodes the wire format. |
| alternatives | (a) import the client as a package; (b) copy its decoder into the backend; (c) write a new decoder from the protocol document. |
| selected | (a): installed as an editable local package (`pyproject.toml` added to the client, no source change). `GatewayStream` composes the client's own `Reassembler`, `parse_message` and `decode`, because the gateway also needs raw bytes, headers and individual errors. |
| justification | One decoder means one place to fix a decoding bug and no possibility of the two disagreeing. |
| security | Every wire byte goes through code already fuzzed in the firmware's host tests and tested here on golden vectors. |
| scientific | `tests/test_ble_stream.py` proves `GatewayStream` yields the same records, gaps and error counts as `ClientSession` under loss, duplication and reordering. |
| resource | None beyond the client. |
| compatibility | The client's `protocol.py` and `session.py` were not modified; their lines are anchors for the firmware's own mutation check. |
| limitations | The backend depends on the client's public names; a client refactor needs a coordinated change. |
| migration / reversal | If the client becomes a published package, only the dependency line changes. |
| verification | `test_ble_stream.py`, `test_wire_writers.py` (test-only writers re-checked against the golden vectors), mutant M26. |
| amendment (13 Dec 2026) | The client is now 1.2.0 (protocol 1.2: identity code 4 for the P4 perfboard; layouts unchanged) and the backend pins `auralis-ble-reference-client==1.2.0`. The client gained only the two code-table entries; the decision is unchanged. `test_wire_writers.py` checks the writers against the 1.2, 1.1 (historical) and 1.0 (historical) golden vectors. |
| amendment (14 Dec 2026) | The client is now 1.3.0 (protocol 1.3: identity code 5 for the as-built P4 perfboard, battery state `not_fitted`, interlock bit `battery_not_fitted`; layouts unchanged) and the backend pins `auralis-ble-reference-client==1.3.0`. The client gained only code-table entries; the decision is unchanged. `test_wire_writers.py` checks the writers against the 1.3 vectors and the 1.2, 1.1 and 1.0 historical sets. |
| status | accepted |

## ADR-B04 Compatibility is a fail-closed policy assessment, re-run on every connection

| field | content |
|---|---|
| context | Protocol v1.1 has no negotiation; the device declares itself once per session in DEVICE_INFO. Four hardware identities, two protocol minors, 17 capability bits, a frozen model and diagnostic or synthetic builds exist. |
| problem | Which devices may have records admitted, and how stale knowledge is prevented. |
| alternatives | (a) accept anything decodable; (b) accept a known major and ignore the rest; (c) explicit table-driven assessment with rejections and warnings, re-run per connection; (d) add negotiation to the protocol. |
| selected | (c), with default policy `known_only` for minors, build identity optional, synthetic device data refused ([ble-session-compatibility.md](ble-session-compatibility.md)). |
| justification | (a) and (b) admit a retired EDA topology, a different model or synthetic data as live observations. (d) is a wire change that needs approval and is not needed for P1. |
| security | Unknown means rejected. No cached capability survives a reconnect. The declaration is unauthenticated, so the assessment cannot detect a consistent lie (threat model). |
| scientific | Records from a model other than frozen Model D, or another window contract, can never mix with Model D records. Synthetic and simulated origins are separate. |
| resource | Assessment is pure and microsecond-scale; per-connection state is bounded (`GateLimits`). |
| compatibility | Protocol 1.0 and 1.1 firmware both assessed; P1 identity code 3 only under 1.1; code 2 refused. Newer minors refused by default, opt-in to interpret known fields only. |
| limitations | A future firmware that declares an unknown capability under a known minor is rejected until the gateway is updated, which is intended. |
| migration / reversal | New minors and identities are added to tables with vectors; the policy setting relaxes only the three named rules. |
| verification | 106 compatibility tests including firmware-header cross-checks; `test_compatibility_policy_boundaries.py` (retired code 2 decoded but never admitted, newer-minor opt-in boundaries); mutants M01-M11, M13, M18, M32. |
| amendment (13 Dec 2026) | Applied the recorded migration rule ("new minors and identities are added to tables with vectors"): known minors 1.0, 1.1, 1.2; P4 identity (code 4) valid only under 1.2; the retired P1 identity (code 3) is refused with the existing `retired_hardware_profile` finding in every minor, like code 2 (`RETIRED_PAIRS`); hardware lines `perfboard_p4` (current) and `retired_perfboard_p1`. No finding code was added, renamed or reused. Newer minors are now those above 1.2. Verification now: 156 compatibility tests (was 106) and 11 policy-boundary tests (was 8), including the retired-P1 refusal in every minor; mutant M03 covers both retired identities. |
| amendment (14 Dec 2026) | Same migration rule: known minors 1.0 to 1.3; the as-built P4 identity (code 5, hardware line `perfboard_p4_as_built`) valid only under 1.3; the as-designed P4 identity (code 4) is retired and refused with `retired_hardware_profile` in every minor (hardware line `retired_perfboard_p4`; the line `perfboard_p4` was removed, following the P1 precedent). The as-built line has no battery divider: a DEVICE_INFO declaring `battery_voltage` from it is refused (`unsupported_configuration`), and its status records must carry `not_fitted` (7 battery-capability rules mirroring the firmware validator). No finding code was added. Mutants M50-M56 cover these rules (M57-M58 were added for two session-gate paths, see the test record). |
| status | accepted |

## ADR-B05 Loopback only; network exposure prohibited until the security milestone

| field | content |
|---|---|
| context | The API will carry health-adjacent data. Browsers on the same machine can be induced to send requests to loopback services (DNS rebinding, cross-site requests). |
| problem | Default exposure and the minimum transport protection. |
| alternatives | bind all interfaces; bind loopback with optional LAN; Unix domain sockets / named pipes only. |
| selected | Bind a loopback IP literal only (`127.0.0.1` default, or `::1`). Any other address, including `0.0.0.0`, a LAN address, an IPv4-mapped address and any host name (also `localhost`, which resolution could redirect), is refused by configuration validation, and `serve` refuses it again before it builds the server. No setting enables exposure: the former opt-in switch was removed and is refused as an unknown variable. Host header allow-list (loopback names plus `trusted_hosts`); CORS only for exact origins. |
| justification | Loopback-only keeps P1 off the network. Exposure stays prohibited until ADR-B11 is implemented and adversarially verified; an opt-in switch would make premature exposure a configuration change instead of a code change. The Host check stops DNS-rebinding pages from reaching the API. Named pipes would exclude browser-based frontends. |
| security | Two independent guards (validation and `serve`). Mutants M29 and M39 show that the tests catch removal of either; M30 covers the Host check. |
| scientific | Not applicable. |
| resource | None. |
| compatibility | A phone on the LAN needs a later release that reintroduces exposure together with authentication (ADR-B11 condition 19) and TLS. |
| limitations | Loopback is reachable by every local process of every local user; application authentication (ADR-B11, implemented 20 Dec 2026) is the control for that. |
| migration / reversal | Reintroducing exposure is a code change in the security milestone, with its own negative tests and review. |
| verification | `test_settings.py` (every non-loopback form refused, also with TLS files; former switch refused), `test_serve_process.py` (unvalidated settings never reach the server), `test_http_api.py`, live smoke test (foreign Host → 400). |
| amendment (20 Dec 2026) | Authentication is now implemented (ADR-B11 amendment). Exposure stays prohibited: the adversarial verification and TLS that ADR-B11 condition 19 requires have not been done. Nothing in this ADR changed. |
| status | accepted |

## ADR-B06 Canonical domain contracts

| field | content |
|---|---|
| context | The device reports nulls for unavailable values, withheld windows, uncalibrated diagnostic quantities and an uncalibrated logit. Frontends tend to coerce missing values to zero and scores to percentages. |
| problem | One record format for storage, API and frontend that cannot misrepresent these. |
| alternatives | pass the device's serial JSON through; hand-written JSON Schemas; Pydantic models with validators that mirror the firmware's reference validator. |
| selected | Pydantic models (`domain/*`) that enforce the same rules as `firmware/esp32/tools/telemetry_contract.py`, plus one rule the domain adds: the threshold is exactly the frozen Model D operating point (float32). |
| justification | Property tests check that the domain models and the reference validator reach the same verdict on mutated records in both directions, so the two cannot drift silently. |
| security | Unknown fields refused; non-finite numbers refused. |
| scientific | Null never becomes 0; a withheld window has no decision; the score is labelled an uncalibrated logit; no HR variability, SpO2, raw PPG or finger EDA field exists. |
| resource | Validation per record is sub-millisecond (not yet measured on target). |
| compatibility | Telemetry contract v1 and device-status schema v1 unchanged. |
| limitations | The domain cannot correct a wrong value the device reports; it only refuses impossible combinations. |
| migration / reversal | Versioned by schema; a v2 record would be a new model, never a silent field change. |
| verification | `test_domain_contracts.py`, `test_status_hardware_rules.py`, `test_event_mapping.py`; mutants M24, M25, M33, M34, M37. |
| status | accepted |

## ADR-B07 SQLite in WAL mode, SQLAlchemy 2, Alembic

| field | content |
|---|---|
| context | One writer (the gateway), a few readers (API), about one record every 5 s, local disk. No server database is allowed without a justified requirement. |
| problem | Durable local storage with migrations. |
| alternatives | SQLite rollback journal; SQLite WAL; DuckDB; PostgreSQL; flat JSONL files. |
| selected | SQLite WAL, `synchronous=FULL`, SQLAlchemy 2 Core/ORM on one writer thread, Alembic migrations ([backend-architecture.md](backend-architecture.md) section 6). |
| justification | WAL lets readers proceed during writes. SQLite is in the standard library and needs no service. DuckDB is analytics-first with weaker small-transaction durability semantics for this use. PostgreSQL needs a server. JSONL has no transactions or unique constraints. |
| security | WAL is **not** encryption. Encryption at rest relies on OS disk encryption, reported to the user; database-level encryption (SQLCipher) is an open question for the security milestone. |
| scientific | Record keys make re-delivery idempotent, and a key that arrives with different content is kept as a conflict, never dropped ([backend-data-contracts.md](backend-data-contracts.md) section 4.1); gaps are rows, not absence. |
| resource | About 8.6 MB per 24 h of wear (estimate, to be measured). |
| compatibility | SQLAlchemy keeps a PostgreSQL migration path. |
| limitations | Single writer; file lock; no network access; not for multi-user hosting. |
| migration / reversal | Alembic history; export format for one-time transfer. |
| verification | Planned: migration tests on fixture databases, crash-consistency test (kill during batch), idempotency property test. |
| amendment (18 Dec 2026) | **Implemented, with database-level encryption at rest.** The security row above is superseded: the store is SQLCipher 4 (4.20, through the `sqlcipher3` 0.6.5 wheel, a maintained binding with its own SQLCipher build), not plain SQLite. Each connection applies a raw 256-bit key with `PRAGMA key` on the driver connection (never in a URL, statement log, argument or exception), proves that encryption is active (`cipher_version` non-empty) and that the key decrypts the file, then sets WAL, `synchronous=FULL`, foreign keys, `temp_store=MEMORY`, `secure_delete` and `cipher_memory_security`. Keys are held in a key ring (`keys/key-ring.json` beside the database): each key is wrapped by Windows DPAPI (current user) and bound to its purpose (`database`, `cursor`) and key id inside the protected plaintext. No custom cryptography is used. **Fail closed:** a missing, unreadable or wrong key, an unavailable protector, a corrupted ring or a database that fails its integrity check stops the store with a stable code; there is no plaintext fallback, and an existing or lost database is never recreated (a missing database with backups present is `database_missing`, recovery by explicit restore). Writes go through one writer thread (`auralis-writer`) in atomic batches; an exclusive lock file prevents a second process. Backups are encrypted copies (`sqlcipher_export`) with a SHA-256 manifest; key rotation re-encrypts with `PRAGMA rekey`; restore is offline, verifies the manifest and integrity, and keeps the replaced database. The schema is created by one static Alembic revision (`0001_initial`); an existing database is backed up (encrypted) before any upgrade, a failing revision is rolled back as a whole (SQLite DDL is transactional) leaving the previous revision in place, and a database from a newer release is refused (`schema_newer_than_code`). Storage is **off by default** (`storage_enabled=false`). Limits: database size (2 GiB default), minimum free space (512 MiB default), backups kept (3 default). The resource row's estimate is superseded by a measurement (synthetic benchmark): about 4.4 MB per device-hour (about 105 MB per 24 h of wear, about 3.6 KB per stored record including indexes and the change log), so the default limit holds about 20 device-days without retention. DPAPI ties the key ring to the Windows user profile: losing the profile loses the data, and a non-Windows key protector is not implemented. Operational design: [backend-architecture.md](backend-architecture.md) section 6; threats: [backend-security-threat-model.md](backend-security-threat-model.md). Verification: `test_security_keys.py`, `test_security_paths.py`, `test_persistence_engine.py`, `test_persistence_migrations.py`, `test_persistence_store.py`, `test_persistence_crash.py`, `test_persistence_lock.py`, `test_persistence_properties.py`, `test_security_end_to_end.py`, and mutants M59-M75 ([test-evidence/gateway-persistence-test-record.md](test-evidence/gateway-persistence-test-record.md)). |
| status | accepted |

## ADR-B08 Contract-first API

| field | content |
|---|---|
| context | The frontend is developed in parallel by another team member. The server can serve only health endpoints in this milestone. |
| problem | How to give the frontend a stable contract without serving unimplemented endpoints. |
| alternatives | hand-written OpenAPI YAML; serve stub endpoints returning 501; generate the planned document from typed handlers on an app that is never mounted. |
| selected | `contracts/planned_api.py` builds a FastAPI app that is never mounted; every handler raises `NotImplementedError`. Generated files: `openapi/implemented-v1.json` (served: health only) and `openapi/planned-v1.json` (44 operations, each `x-implementation-status: planned`). |
| justification | Typed models generate the schemas, so the document cannot drift from the models; `export-contracts --check` fails on any drift. Stub endpoints would advertise operations that do not exist. |
| security | No planned path is reachable (`tests/test_contracts.py`, live smoke test: 404). No operation controls the device. |
| scientific | Examples are built through the models from the synthetic telemetry fixtures; no participant data. |
| resource | None at run time. |
| compatibility | OpenAPI 3.1, JSON Schema 2020-12. |
| limitations | A planned operation may still change before it is implemented; the version stays `v1` until it is first served. |
| migration / reversal | Implementing an operation moves it from the planned app to the served router with the same models. |
| verification | `test_contracts.py` (drift, served vs planned paths, examples validate, forbidden operations). |
| amendment (21 Dec 2026) | **Thirteen device operations served** (`api/devices.py`): `list_feature_availability`, `get_discovery`, `start_scan`, `register_device`, `list_devices`, `get_device`, `update_device`, `revoke_device`, `request_connection`, `get_device_health`, `get_device_capabilities`, `get_device_compatibility`, `get_live_snapshot`. Following the migration rule above, they left the planned app with their `operationId`, paths and models unchanged; the request and response models defined only for them moved to `contracts/device_models.py`. Accounting: 50 application operations, 21 served and 29 planned (health counted separately). Contract decisions taken where the planned contract was silent or could not be met literally: (1) `DiscoveredCandidate.advertised_name` is the closed value `Auralis`, so non-AURALIS advertisers are counted and not listed (the matrix had said "listed as unsupported"); (2) `start_scan` is marked idempotent but documents 409: a request while a scan runs answers 409 and starts nothing; (3) a device never assessed has no compatibility report: `get_device_compatibility` answers 404 `not_found` (`device_not_found` stays reserved for an unknown or inaccessible device); (4) `ReadinessResponse.application_api` gains the value `partial` (`not_available` is kept so that older clients still validate); (5) the feature name `device.spo2` would not match the contract's feature pattern and is `device.oxygen_saturation`. Implemented models changed only additively (`ReadinessResponse`). |
| amendment (23 Dec 2026) | **Eight session operations served** (`api/sessions.py`): `list_sessions`, `get_session`, `list_session_inferences`, `list_session_status`, `list_session_events`, `list_session_gaps`, `list_session_annotations`, `create_session_annotation`, with their `operationId`, paths, scopes and models unchanged. Accounting: 50 application operations, 29 served and 21 planned. Decisions where the planned contract was silent: (1) `started_after` is inclusive and `started_before` exclusive; an equal or inverted range is 422; (2) an inaccessible or unknown device, or an unreadable origin, lists as an empty page; (3) `expected_windows` is the received device-time span in 5 s steps with both ends, `unobserved_ms` is null until the device reported a duration, and conflicting re-deliveries are listed but not counted; (4) `open` means that records of the boot can still arrive, not that the device is connected, and no session end is invented; (5) annotation text is kept verbatim, must not be blank and must not contain control characters other than tab and line breaks; (6) `Location` of a created annotation is the session's annotation list, because an annotation has no resource of its own; (7) unknown and repeated query parameters are refused, as section 2 of the contract states. The thirteen device and the eight authentication operations do not do this yet: left unchanged, because it would alter operations already served; (8) annotation limits answer 409 `annotation_session_limit_reached` or `annotation_storage_limit_reached` (both new codes, `retryable: false`), distinct from the rate limit (429) and from a store that cannot take any write (503). |
| amendment (24 Dec 2026) | **Two analytics operations served** (`api/analytics.py`): `get_session_analytics` and `get_trends`, with their `operationId`, paths, scopes and models unchanged. Accounting: 50 application operations, 31 served and 19 planned. Decisions where the planned contract was silent: (1) trends count by the gateway's receipt time, the only time that is not an estimate; a late window counts when it arrives; (2) trends count `device_live` records only, following the rule that an omitted origin means live data (extended on 25 Dec 2026, below); (3) unknown and inaccessible devices yield empty buckets, because the operation declares no 404; (4) buckets are UTC hours and days, the first and the last cut at the requested bounds, empty ones returned with a null share; more than 366 are refused before anything is read; (5) conflicting re-deliveries are not counted and are disclosed in `limitations`; (6) an episode ends at every window that is not a stored positive one. a window that is not ready was reported as `withheld_window` (replaced on 25 Dec 2026, below); (7) a list of episodes is never shortened, because the model has no field that would say so; (8) answers are computed for each request and never stored. Only the number of windows in each hour of a session is kept, by a trigger in the statement that stores a window: counting them for each request missed the approved route limit (backend-architecture.md section 6.3). The counts are internal, derived from records that are stored anyway, encrypted with them and deleted with their session; no operation returns them without consent. |
| amendment (25 Dec 2026) | **Analytics contract extended before its first release.** (1) `get_trends` takes an optional `origin` (`device_live`, `device_synthetic`, `simulated`); without it, `device_live` as before. The origin that is named is the one that is authorised and the only one that is queried, and a client that may not see it gets the answer of an unknown device. One request never adds two origins up. (2) `AlertEpisode.interrupted_by` gains the value `not_ready`: the device was not ready (warm-up, calibration, no usable signal yet), which is not a withheld decision. Clients that generate their types must generate them again and need a default case for values they do not know. (3) A summary holds at most 20,000 episodes. One more is refused as a whole with 409 `analytics_episode_limit_reached` (new code, `retryable: false`); the windows stay readable through `list_session_inferences`. The reason: a session can have as many episodes as positive windows if no neighbour of them was stored, and one answer for 30 such days needed 1.35 GB of memory. The firmware's 4-of-5 smoothing starts at most one episode in three delivered windows, so a day of at most 17,280 windows cannot reach the limit. (4) One summary is computed at a time and 32 wait; a further one is 503 with `Retry-After`. Summaries therefore never take more than one of the four reader connections. This protects the readers of the database, not the admission of requests: a waiting summary keeps its place among the 32 HTTP requests that the application admits by default (`api/security.py`), so one computed and 31 waiting summaries can fill them, and other operations then get 503 as well. Two at a time were measured and finished no more summaries, because reads of the encrypted store do not run in parallel, while they delayed other requests more. A summary whose request is cancelled inside the application stops at its next step and keeps its turn until its worker has ended. A browser that closes its connection does not cancel it: the server finishes that answer. (5) Consent is asked for again after waiting. Paging the episodes was not chosen, because it would change the operation incompatibly. |
| owner decisions (25 Dec 2026, after the final independent review) | (1) The limit of 20,000 episodes and the refusal with 409 `analytics_episode_limit_reached` are **accepted**. (2) Computing one summary at a time, with a bounded number waiting, is **accepted**. (3) The largest summary misses its proposed target of 3 s (p95 4.0 s with two readers); this is **accepted as a documented limitation**, and the proposed target stays as it was. (4) The target of 1,000 ms for the summary of 30 unbroken days **stays an engineering objective** and does not become an approved requirement. Clarified at the same time: `retryable: false` says that a retry against unchanged records is pointless, not that the refusal is final; a late record can join two episodes and bring a session within the limit |
| status | accepted |

## ADR-B09 WebSocket with tickets, per-connection sequence and bounded queues

| field | content |
|---|---|
| context | The live screen needs new windows within seconds; a browser cannot send an `Authorization` header on a WebSocket upgrade. |
| problem | Real-time delivery that is authenticated, ordered, bounded and resumable. |
| alternatives | polling; Server-Sent Events; WebSocket with token in the query; WebSocket with a single-use ticket. |
| selected | WebSocket `/api/v1/ws?ticket=` with a single-use, 30-second ticket from `POST /realtime/tickets`; `Origin` check; per-connection `seq`; snapshot-then-deltas; coalescing of latest-value messages; slow consumers closed with 4008 and resumed by cursor ([realtime-event-contract.md](realtime-event-contract.md)). |
| justification | A ticket keeps long-lived tokens out of URLs and logs. Ordering plus cursors make loss detectable instead of silent. |
| security | Ticket bound to identity and scopes, single use; message size limit 4 KiB from the client. |
| scientific | Coalescing never drops events, gaps or state transitions; only superseded latest values. |
| resource | Limits in the contract constants (4 connections, 8 devices, 256 queued messages). |
| compatibility | AsyncAPI 3.0 document. |
| limitations | Not served yet; slow-consumer behaviour unmeasured. |
| migration / reversal | SSE fallback could reuse the same message models. |
| verification | Schema tests now; delivery and slow-consumer tests in the API milestone. |
| amendment (20 Dec 2026) | `POST /api/v1/realtime/tickets` (`create_realtime_ticket`, scope `read`) is served. The admission the stream will use is implemented in `auth/websocket.py` and verified against a test route at `/api/v1/ws`: exact `Origin` before the upgrade (403, close 4003), a ticket that is unknown, used, expired or of a revoked client refused (401, close 4001), another origin than the ticket's refused (403), authentication unavailable 503 (close 1013); the ticket is spent by any attempt, also a refused one; `read` required; 4 sockets per client (4009); subscriptions only to accessible devices; each outgoing message checked against its topic's device and origin guards; revocation re-checked on open connections. Refusals happen before the socket is accepted (HTTP status, no socket). The stream itself is not served: `/api/v1/ws` is not routed, and the security middleware closes any other WebSocket under `/api` with 4003. Verification: `test_auth_websocket.py` (including concurrent use of one ticket from 8 threads, 20 rounds, exactly one admitted), mutants M130-M132, M164-M167. |
| status | accepted (design); ticket issuance and admission implemented |

## ADR-B10 Synchronisation by change feed; no lossless-sync promise

| field | content |
|---|---|
| context | The firmware keeps no history: while disconnected, windows are computed and drive the local alert but are not stored for later transfer. |
| problem | How the frontend catches up and what it may claim about completeness. |
| alternatives | full re-download; per-collection timestamps; a monotonic change sequence with opaque cursors. |
| selected | `GET /sync/changes?cursor=` over a gateway-assigned `change_seq`; gaps are changes too; `SyncState.device_history_recoverable` is the constant `false` ([offline-synchronization-architecture.md](offline-synchronization-architecture.md)). |
| justification | Timestamps are not unique or monotonic across clock changes; a sequence is. Gaps in the feed make missing data visible. |
| security | Cursors are opaque and scoped to the identity. |
| scientific | The UI can never present an interval without data as covered. |
| resource | Feed pages ≤ 500 changes. |
| compatibility | A future device-side buffer (new protocol minor) would fill gaps through the same feed. |
| limitations | Data lost while disconnected is lost. |
| migration / reversal | Feed compaction (cursor expiry → `cursor_expired`, resync from snapshot). |
| verification | Planned: property test of cursor monotonicity and completeness against the store. |
| amendment (18 Dec 2026) | The change log and feed reader are implemented **internally**; no endpoint serves them (`GET /sync/changes` remains planned). `change_seq` is assigned in commit order by the single writer. Cursors are opaque (base64url), carry an HMAC-SHA256 with the key ring's `cursor` key, and are bound to their scope (origins, device), a high watermark fixed at the first page, an expiry (30 days default) and the store's cursor epoch. A tampered or foreign cursor is `cursor_invalid`; an expired cursor, one behind deleted changes (feed floor), or one issued before a restore or cursor-key rotation is `cursor_expired`, after which the consumer resynchronises. Deletions leave tombstone changes. Pages are at most 500 changes (100 default). Origins are never mixed unless a scope names them. Verification: `test_sync_feed.py`, `test_persistence_properties.py` (traversal returns every change exactly once; replay is idempotent), mutants M71 and M76-M80. |
| status | accepted (design); internal feed implemented, endpoint planned |

## ADR-B11 Local bearer tokens with scopes for P1; OAuth 2.0 / OIDC with PKCE deferred

| field | content |
|---|---|
| context | One local user; the API binds loopback only (ADR-B05). Every local process, and any web page that gets past the Host check, can attempt requests. A LAN profile and possible later accounts exist on the roadmap. |
| problem | Authentication and authorisation for the application API. |
| alternatives | (a) no authentication on loopback; (b) locally provisioned, short-lived, scoped bearer credentials; (c) a local OAuth 2.0 authorisation server with authorisation code + PKCE (RFC 7636; RFC 8252 for native apps; RFC 9700 security BCP); (d) an external OIDC provider. |
| selected | (b) for P1, under the conditions below. (c) is the path if a public client, a third-party client or remote access is introduced. |
| justification | (a) leaves every local process and any browser page that bypasses the Host check with full access. (c) and (d) add an authorisation server for a single-user local service; RFC 9700 and RFC 8252 apply as soon as a native or browser client runs a redirect flow (public clients must use PKCE; loopback redirects allowed for native clients). |
| security | Conditions 1-20 below. Implemented 20 Dec 2026 (amendment below). |
| scientific | Not applicable. |
| resource | Negligible. |
| compatibility | The planned OpenAPI declares `localBearer` and a scope per operation; the token operations are added (additively) by the security milestone. |
| limitations | (b) is not federated identity and gives no remote access. It authenticates the **application client**, not the wearable (see below). |
| migration / reversal | Scopes map directly onto OAuth scopes; a local authorisation server or an OIDC provider can replace the issuer without changing the operations. |
| verification | Security milestone: authorisation matrix per operation and per object; expiry, rotation, revocation and reuse tests; CSRF and Origin tests; WebSocket ticket tests; log and error leakage tests; adversarial review. Each condition below needs a test before the first operation is served. |
| amendment (20 Dec 2026) | **Implemented** in `auth/` (credentials, policy, rate limits, repository, service, WebSocket admission), `api/security.py` (authentication before routing, authorisation dependency, route verification), `api/auth.py` (eight operations), migration `0002_authentication` and `cli_auth.py` (`auth-status`, `auth-reset`). Choices within the conditions: (1) **opaque credentials, no JWT**: `aur_at_` (access), `aur_rt_` (refresh), `aur_wt_` (ticket) and `aur_ec_` (enrolment code) followed by 256 bits from `secrets`; stored only as domain-separated SHA-256 digests. (2) **Lifetimes**: access 15 min (memory only, monotonic expiry; a restart ends every access credential), refresh 7 d idle and 30 d absolute (UTC), ticket 30 s, enrolment code 5 min; the policy refuses longer values. (3) **Strict rotation**: every refresh retires the presented credential; presenting a retired one revokes the client (its family) at once. (4) **Scopes**: `read`, `write`, `export` by default; `admin` only when requested at enrolment and shown on the console. This resolves a conflict: application-api-contract.md said "the single local identity holds all scopes", which condition 4 forbids; condition 4 prevails and the contract was corrected. (5) **Bootstrap**: `POST /auth/enrolment-codes` prints a one-time code, with the requesting origin, label and scopes, on the `serve` console only; `POST /auth/enrolment` exchanges it, from the same origin, for the first access credential and the refresh cookie. No credential is ever created automatically, and there is no default client, password or development bypass. (6) **Persistence**: with storage enabled the clients and refresh digests live in the encrypted store (one more Alembic revision, the store's single writer thread, no second database); with storage disabled they live in an in-memory database and a restart revokes every client; when the store cannot be opened authentication is unavailable (503) with no fallback. A revision counter, mirrored in `auth-anchor.json`, detects a restored older store and revokes every client. (7) **Browser**: access credential in memory; refresh in `auralis_refresh` (HttpOnly, `SameSite=Strict`, `Path=/api/v1/auth/session`, `Secure` with TLS); bootstrap requests need an exact allowed `Origin`, `X-Auralis-Request: 1`, `application/json` for bodies, and are refused with `Sec-Fetch-Site: cross-site`. (8) **Deny by default**: one operation-permission matrix for the 50 operations (42 planned, 8 served); the start fails if any route lacks its entry or its authorisation dependency. Traceability of conditions 1-20 to code, configuration and tests: [authentication-authorization-test-record.md](test-evidence/authentication-authorization-test-record.md) section 2. **Pending**: conditions 5 and 6 need per-operation tests as each data operation is served (the mechanism exists); condition 7's `Idempotency-Key` applies to the planned state-changing data operations (the bootstrap operations are idempotent or single use by construction); condition 19's adversarial verification and TLS before any exposure. |
| amendment (20 Dec 2026, review corrections) | An independent source review raised seven findings; each was investigated against the code, and the confirmed defects were reproduced by a failing test before they were fixed (record: [authentication-authorization-test-record.md](test-evidence/authentication-authorization-test-record.md) section 11). Choices made: (9) **Revocation the store did not record**: memory is updated first (credentials, tickets and connections end at once); an administrative revocation whose transaction failed stays *pending*: it is applied again inside every later credential transaction until one commits, readiness reports `revocation_pending` (not ready), and the anchor is put one revision ahead so that a restart revokes every client. A revocation is reported as recorded only after a transaction committed it. This replaces the former behaviour, in which a refresh after the store recovered reactivated the revoked client. (10) **Restore**: `storage-restore` revokes every client of the restored copy (`state_rollback`) and raises its revision in the transaction that prepares the copy, before the swap; telemetry is untouched. The anchor remains the detector for an older database copied into place by other means; an anchor write that fails is retried with every later credential transaction and reported (`anchor_stale`, `anchor_behind`). `0001_initial` is unchanged. (11) **Logout** is bound to the enrolling origin like refresh: from another allowed origin it answers 403 and changes nothing, the shared cookie included; a rotated-out credential presented to logout is a reuse from any origin. (12) **Lifecycle**: `stop` refuses new operations, waits for the running ones up to the shutdown deadline, records pending revocations, retries the anchor and clears memory; units that outlive a run change nothing of the next one (run epoch); unfinished work is reported; the application stops authentication before telemetry, so the writer is available until authentication has drained. (13) **Reuse history**: every digest of a family is kept while the family lives; a family ends after `max_refresh_generations` = 8 192 generations (`rotation_limit`; 30 days at one renewal per 14 minutes is 3 086, leaving room for about 170 page loads a day); active families hold at most 16 x 8 192 digests (ended families: see the next amendment). This replaces pruning at 1 024 retired digests, which had made an old reuse look like an unknown credential (condition 7). No dependency, credential format, endpoint or schema was added; the error-code catalogue is unchanged. **Deferred**: frontend implementation; the real-time stream; data operations with their object-level tests (conditions 5-6) and `Idempotency-Key`; adversarial verification and TLS (condition 19); detection of a database and anchor replaced together (needs a trust anchor outside the user's files). |
| amendment (20 Dec 2026, residual verification) | A further review of the corrected source raised one recovery concern and two evidence corrections (record section 12). (14) **Overlapping pending revocations** (confirmed defect, fixed): when a second administrative revocation failed while a transaction carrying only the first was being written, that transaction committed at the revision the anchor had been put to, so the second revocation lost its restart protection while readiness still claimed it. The credential backend now tracks the outstanding revocations; a transaction that does not carry every one of them writes the anchor above its own commit before committing; a revocation failing during another transaction's commit is held above the revision being committed; the anchor write after a commit never lowers a hold; readiness reports the protection the anchor actually gives. A transaction acknowledges only the revocations it carried. (15) **Bounded stored state**: an ended family keeps only its last digest (every end path, the restore included); its earlier credentials, refused either way, are then reported as unknown instead of revoked. Active families keep every digest (condition 7 unchanged). Under the default configuration (not settable by environment): at most 16 x 8 192 = 131 072 digests in active families, and at most about 30 262 ended clients with one digest each (enrolment codes are limited to 3 per minute and ended clients are deleted 7 days after they ended), so at most about 161 334 digest rows and 30 278 client rows; measured about 41 MiB written densely. Before this amendment ended families kept every digest for 7 days, bounded only by the rotation rate limit (about 1.76 million rows). No schema, dependency, endpoint or error code changed. |
| amendment (21 Dec 2026, device operations) | Conditions 5-7 applied to the thirteen device operations (`devices/service.py`). (16) **Device-level access (condition 5)**: every operation that names a device resolves it through the principal's `ResourceAccess` before reading it; an inaccessible device is answered exactly like an unknown one (404 `device_not_found`, the same message, a `device.access_denied` log event); `list_devices` filters in SQL before ordering and limiting, and its cursor is bound to the client and its device grant; discovery does not list a candidate already registered to an inaccessible device; a principal restricted to some devices cannot register one. (17) **Data-origin access (condition 6)**: live and health views consider only recording sessions of origins the principal may read; values of other origins are absent (`unavailable`), never an error that would disclose them. Every principal of P4 is the local operator with full device and origin access; the restricted cases are tested with substituted principals. (18) **Idempotency (condition 7)**: `register_device` and `revoke_device` accept `Idempotency-Key` (16-64 of `[A-Za-z0-9_-]`); records in the encrypted store (revision `0003_device_management`), scoped by client, operation and a domain-separated SHA-256 digest of the key, with the request digest, status and device; 24-hour window; written in the same transaction as the change; replays re-run the access checks and return the current representation; another request with the same key: 422 `idempotency_key_reused`; requests of one scope serialised in process. `request_connection` stays non-idempotent (planned contract). **Still pending**: conditions 5-6 for the session, record, export, deletion and annotation operations when they are served; adversarial verification and TLS (condition 19). |
| amendment (22 Dec 2026, reauthorisation field) | Owner decision on choice (21) of the next amendment: `RegisteredDevice` and `DiscoveredCandidate` gain the required, response-only Boolean `reauthorisation_required`. It is derived from the existing `reauthorisation_required_at` column (`devices/service.py` `needs_reauthorisation`: marked and not revoked), so the registry keeps one source of truth and no operation is added; a candidate reports it only for a registration the caller may access, and revocation stays authoritative (a revoked registration always reads false and is never offered the recovery path). The request models already refuse unknown fields, so a client cannot supply it. It is a presentation hint: `request_connection` and the gateway enforce eligibility independently, and the value implies no pairing, authentication or compatibility. The contract change is additive (schemas regenerated; 50 operations, 21 served and 29 planned, unchanged); generated clients must add the field to both types. Verification: `test_device_reauthorisation_field.py`, mutants M258-M264 (test record section 12). |
| amendment (22 Dec 2026, device source review corrections) | An independent source review of the device operations raised eight findings; each was investigated against the code, and every confirmed defect was reproduced by a failing test against the uncorrected source before it was fixed (record: [device-management-telemetry-api-test-record.md](test-evidence/device-management-telemetry-api-test-record.md) section 11). Choices made: (19) **Receipt-based freshness**: the age of a live value is measured from the monotonic instant the transport delivered it, stamped in the transport callback and carried in memory with the record (never stored); the earlier estimate from the wall-clock delay, capped at 5 s, is removed, and the limits are unchanged. (20) **One observation point**: the live snapshot and health views perform their store reads first and then read tracked values, connection state, admitting boot, limits and clock with no intervening await, repeating the store reads once if a value vanished meanwhile; no transaction spans transport operations and there is no unbounded retry. (21) **Device trust after restore**: a restore marks every restored registration that is not revoked as requiring reauthorisation (applied at the first open, after migration), drops every idempotency record and keeps revocations; a marked device is refused by `request_connection` (409 `conflict`) and by the gateway, and registering the same advertiser again is the recovery path (same `device_id` and history). This adds no operation and no response field: the explicit registration was chosen over a new "reauthorise" operation because the operator already has to see the device advertising to trust it again, and over permanent revocation because a restore must not lock a device out irreversibly. The owner then approved exposing the mark as an additive field (see the next amendment). (22) **Withdrawal and shutdown**: a gateway worker stays tracked until its task ends; a withdrawal or stop reports anything cancelled or still running as unfinished; no device is admitted once a stop began; a revocation whose withdrawal did not finish is still recorded and logged as such. (23) **Idempotent replay answers the first status with the current representation** (condition 7 made precise): no response body is stored, so a replay never shows a name, connection state or revocation state that has changed since, and never discloses a device the credential can no longer see; the alternative, storing and returning the first response, was rejected for exactly those reasons. The key digest is a domain-separated SHA-256 (no secret key); the earlier "keyed" wording was wrong. (24) **Owned writes**: a store write, once submitted to the single writer, is awaited to its end even when the request is cancelled; only then does the cancellation propagate, so locks and in-flight accounting cover it. Authorisation is decided at admission. (25) **Pagination and discovery** (documented, unchanged): the stable order, the cursor bindings and the global-sort rule for clients; the name filter grants no trust, the capacity counts revoked registrations, and missing transport is reported, never simulated by the server. |
| amendment (23 Dec 2026, session operations) | Conditions 5-7 applied to the eight session operations (`sessions/service.py`). (26) **Object-level access**: a session is resolved with its device and origin and decided before its cursor, filters or records are read; a refusal is the answer to an unknown session (404 `session_not_found`). `list_sessions` applies the accessible devices and one readable origin in SQL, never by dropping rows from a page. (27) **Revoked and untrusted devices**: their history stays readable and can be annotated, because revocation and the restore mark end collection, not the user's access to what was collected. (28) **Idempotency**: `create_session_annotation` uses the records of choice (18); the request digest includes the session, so one key cannot create annotations in two sessions; the record holds the annotation's identifier, never its text. (29) **Growth** (decided by the owner after the source review): 1 000 annotations per session and 64 MiB for all annotations with their idempotency records, enforced in the annotation's transaction. The 64 MiB are a conservative logical charge, not a physical guarantee: the measured page allocation stayed below it in every case, while the write-ahead log and unused space inside the file are outside it ([test record](test-evidence/session-history-annotations-api-test-record.md)). Telemetry has priority: annotations stop 1/32 of the database size before ingestion does. Rejected: a limit per client, because every client of this release is the same local operator, and deleting old annotations to make room. (30) **Reads at shutdown**: a read is accounted for until its worker thread ends, and the store is never closed under one. **Still pending**: conditions 5-6 for the analytics, synchronisation, export and deletion operations; adversarial verification and TLS (condition 19). |
| amendment (24 Dec 2026, analytics operations) | Conditions 5-6 applied to the two analytics operations (`analytics/service.py`): a session is resolved as in choice (26); a trend of an inaccessible device or origin equals that of an unknown one. (31) **Consent**: both need the purpose `analytics`. The gateway has no consent record and no operation that creates one, so there is an authority to ask (`analytics/consent.py`) and the one of this release answers `not_asked`. Only the exact answer `granted` permits; a missing record, another answer and a failing authority do not (403 `consent_required`, and 503 for the failure). Consent is decided after credential, scope, rate limit and query and before the store is read, and again before the result is returned. Another authority can be handed to the application factory in code only, which tests, benchmarks and the demonstration use with synthetic records; there is no setting, environment variable, argument or route for it. **Consequence: the operations are served and refuse every real user.** Rejected: treating the sign-in or a missing record as consent, and a configuration switch. **Owner decisions needed**: the milestone that stores and serves consent records, and whether `not_asked` may ever permit analytics that stay on this computer. **Still pending**: conditions 5-6 for the synchronisation, export and deletion operations; adversarial verification and TLS (condition 19). |
| status | accepted, approved for P1 on 2026-12-12 with conditions 1-20; implemented 20 Dec 2026 (see the amendments for what remains) |

**Three different things, never to be confused.**

| concept | what establishes it | what it does **not** establish |
|---|---|---|
| application authentication (this ADR) | a credential issued by the backend to a local client | anything about the wearable |
| device compatibility (ADR-B04) | the fail-closed assessment of the declared DEVICE_INFO and GATT profile | that the peer is genuine: the declaration is not authenticated (threat T-BLE-1) |
| authenticated hardware identity | nothing in P1 | - |

The BLE link is **LESC Just Works**, bonded and encrypted. Just Works has no authentication step, so it gives **no
protection against an active man-in-the-middle during pairing** and does not authenticate the device. A
compatible, bonded peer is a peer that declared a supported identity on an encrypted link, not a verified AURALIS
device. Authenticated device identity needs a pairing method with authentication (passkey or out-of-band) or a
device credential, which needs hardware and firmware work outside this backend.

**Conditions of approval** (each mandatory before any `/api/v1` operation is served):

1. Credentials are generated by a cryptographically secure generator (`secrets`), at least 256 bits, opaque.
2. Access credentials are short-lived (15 min, provisional); refresh credentials are bounded in idle and absolute
   lifetime.
3. Issuance, expiry, rotation and revocation are defined and implemented: refresh credentials rotate on every use;
   revocation takes effect on the next request; revoking a client revokes all its credentials and tickets.
4. Least privilege: scopes `read`, `write`, `export`, `admin`; a client receives only the scopes it needs, and
   `admin` is never granted by default.
5. Device-level and session-level authorisation: an identity sees only the devices and recording sessions it is
   granted; every query is filtered by them.
6. Object-level authorisation on every operation that takes an identifier (record, session, export, deletion,
   annotation), tested per operation.
7. Replay and credential-reuse protection: a rotated-out refresh credential presented again revokes its whole
   family; tickets and enrolment codes are single use; state-changing requests use `Idempotency-Key`.
8. Secure storage: the backend stores only hashes of credentials, in user-only files or the user-only database;
   clients keep access credentials in memory and refresh credentials in an HttpOnly cookie (browser) or the OS
   secure store (native).
9. No long-lived bearer credential in `localStorage` or `sessionStorage`.
10. Browser strategy: access credential in memory only; refresh through an HttpOnly, `SameSite=Strict`,
    path-restricted cookie (`Secure` with TLS); a page reload refreshes rather than persisting a token.
11. CSRF: every cookie-authenticated request (refresh, logout) requires an exact `Origin` match and a custom
    request header that a cross-site form cannot send.
12. CORS stays exact-origin with no wildcard; the WebSocket upgrade checks `Origin` (implemented: exact-origin
    CORS and the Host allow-list).
13. WebSocket tickets: single use, valid for 30 s, bound to the identity, its scopes and the requesting origin;
    the bearer credential itself is never placed in a URL.
14. No credential in URLs, logs, error bodies, diagnostics or crash reports (implemented: route templates only, no
    query strings, redaction of credential names; extended by leakage tests in the security milestone).
15. Initial local provisioning: a one-time enrolment code shown only on the gateway console (or tray), single use,
    short-lived (5 min, provisional), exchanged by the client for its first credentials.
16. No hardcoded credentials, default passwords or shared secrets in code, configuration or the repository.
17. No permanent or unrestricted API keys: every credential expires and carries scopes.
18. Authentication is enforced on loopback too; there is no loopback bypass.
19. TLS is required for any network-exposed deployment, which is itself prohibited until this milestone and its
    adversarial verification are complete (ADR-B05).
20. Fail closed: a missing, malformed, expired, revoked or under-scoped credential is refused (401 / 403); an
    authorisation error is never turned into an empty success.

## ADR-B12 Privacy-aware operational logging

| field | content |
|---|---|
| context | Logs are often kept longer and protected less than databases. |
| problem | Make operational logs useful without making them a second physiological database. |
| alternatives | log everything at DEBUG; log request bodies with masking; log only named events with redacted fields. |
| selected | Named `OperationalEvent`s with structured fields; recursive redaction of secret, identifier and physiological field names; route templates only; exceptions as type and frame locations only. |
| justification | Masking bodies is fragile; not logging them is not. |
| security | Mutants M27, M28 and M35 show the tests catch regressions in each rule. |
| scientific | No physiological values outside the store, so retention and deletion apply to them completely. |
| resource | One line per event. |
| compatibility | JSON lines readable by any log tool. |
| limitations | Redaction is by field name; a value placed in an unexpected field name would pass, which is why only named events with reviewed fields are logged. |
| migration / reversal | Configuration of sinks only. |
| verification | `test_runtime_support.py`, `test_http_api.py`. |
| amendment (20 Dec 2026) | Credentials: field names `ticket`, `enrolment_code`, `bearer` and `label` (client labels are user text) are redacted, and any string value containing an application credential prefix (`aur_at_`, `aur_rt_`, `aur_wt_`, `aur_ec_`) has the credential replaced wherever it appears, whatever the field name. Authentication events (`auth.*`) carry client identifiers, a non-secret 8-digit code reference, reasons and counts only. The enrolment code itself goes to the console, never to the log. Verification: `test_auth_redaction.py` (every credential of a full session searched for in everything the process wrote, at DEBUG), mutants M170, M171. |
| status | accepted |

## ADR-B13 Isolated environment with hash-locked dependencies

| field | content |
|---|---|
| context | The research environment is shared and must not be changed; reproducibility is a project requirement. |
| problem | How the backend's dependencies are installed and pinned. |
| alternatives | install into the research environment; Poetry / uv lock; pip-tools hashed requirement files. |
| selected | `software/backend/.venv` (Python 3.11.6). `requirements/runtime.in` and `development.in` compiled with pip-tools 7 (`--generate-hashes`) to `runtime.txt` and `development.txt`; installed with `--require-hashes --no-deps` (pip-compile 7.7.0). |
| justification | pip-tools produces plain pip-installable files and needs no new tool. |
| security | Hashes pin artefacts, not only versions; pip-audit on both lock files reports no known vulnerabilities (2026-12-12). |
| scientific | The research environment's freeze is compared before and after (unchanged). |
| resource | 71 pinned packages in the development lock (16 in the runtime lock). |
| compatibility | Windows x64 wheels; other platforms need a re-lock. |
| limitations | Locks are platform-specific; no automated refresh. |
| migration / reversal | Files are standard requirements; any tool can consume them. |
| verification | `pip check`; pip-audit; environment freeze comparison (test record). |
| amendment (19 Dec 2026) | **The BLE library is an optional, hash-locked dependency, imported lazily.** `bleak` 0.22.3 (with `bleak-winrt` 1.2.0 and `typing-extensions` 4.16.0 on Windows) is declared as the `ble` extra and locked with hashes in `requirements/ble.txt`, compiled against `runtime.txt` so it cannot change a runtime pin. It is not in the runtime lock because nothing in this release may use it: physical collection is refused by a code constant, so shipping a radio stack in every installation would add attack surface and a WinRT dependency without function. The adapter imports it only when it is constructed; without the library construction fails with the stable code `ble_library_unavailable`. Nothing in this release constructs it (readiness reports `ble_transport` disabled, `physical_collection_not_authorised`), so the server, the storage commands and the runtime-only installation work without it. Reconsider when physical collection is authorised: then the extra moves into the runtime lock. Verified: install into a fresh environment with `--require-hashes` (runtime and BLE locks), `pip check` clean, the adapter constructs, `PHYSICAL_COLLECTION_AUTHORISED` stays false; pip-audit of the lock clean; the adapter's discovery, profile verification, subscription, cancellation and missing-dependency paths are tested against a substitute module. |
| status | accepted |

## ADR-B14 Two-sided time: device-monotonic and gateway UTC

| field | content |
|---|---|
| context | The device clock is milliseconds since boot and not synchronised; the gateway clock is UTC but only knows when a record arrived. |
| problem | Timestamps that are honest about what is known. |
| alternatives | stamp records with receipt time; convert device time to UTC with an offset estimate; keep both and publish bounded estimates. |
| selected | Every record keeps device time (within one boot) and gateway receipt time (UTC). Event times are a `TimeEstimate` interval (`earliest` may be null when no bound exists); never a single precise instant derived from the device. Bounds are widened by a provisional 1,000 ppm clock-rate tolerance and rounded outward to whole milliseconds; a lower bound that rests on the provisional 15 s delivery limit is named `receipt_bounded_provisional_delivery_limit`. The gateway host's UTC offset is recorded per session when the OS reports it, never derived from the device. |
| justification | Delivery delay is variable and unmeasured; an offset estimate would invent precision. Naming the assumption in the method keeps an unmeasured bound from being read as a measured guarantee. |
| security | Not applicable. |
| scientific | Ordering within a boot uses device time and sequence numbers; across boots only gateway time, flagged as such. |
| resource | None. |
| compatibility | Device time fields unchanged from the protocol. |
| limitations | Bounds are only as tight as the device's queue age limits; the delivery limit and the clock tolerance are assumptions until measured (backend-verification-strategy.md section 3, items 6-7). |
| migration / reversal | If the protocol adds time synchronisation, the bounds tighten without a model change. |
| verification | `test_domain_contracts.py`, `test_time_bounds.py` (true instant inside the bounds, property test); mutants M31 (no invented lower bound), M47 (tolerance). |
| status | accepted |
