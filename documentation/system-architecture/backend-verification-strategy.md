# Backend verification strategy and quality-target measurement plan

| item | value |
|---|---|
| results of this milestone | [test-evidence/backend-foundation-test-record.md](test-evidence/backend-foundation-test-record.md) |
| evidence classes | **HOST** (automated tests on a PC, synthetic inputs), **SIM** (planned deterministic simulator), **PHY** (physical device on a bench; separate approval), **FIELD** (product telemetry; not available) |

**The targets in section 2 are acceptance targets, not achieved results.** None of them has been measured in this
milestone. A synthetic or simulated measurement is never reported as physical device evidence.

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
| property-based tests | Hypothesis: gate random sequences, telemetry, status and hardware mutation agreement (derandomised, no example database) |
| negative tests that show critical assertions detect defects | `tools/mutation_check.py`: 47 mutants of critical rules, each must be killed by its targeted tests (list in the test record) |
| existing BLE and embedded regression | reference-client tests; selfcontained and full tiers of the repository runner |
| lint, typing, security | ruff, mypy strict, bandit, pip-audit |

**Mutation check.** The tool copies `src/` to a temporary directory and confirms that the copy, not the
installed package, is imported. It then applies one mutant at a time, runs the targeted tests and hashes the
working tree before and after (it must be unchanged). A surviving mutant fails the check.

## 2. Quality-target measurement matrix

| target | measurement boundary | workload | environment | instrumentation | sample size | pass rule | limitations | milestone |
|---|---|---|---|---|---|---|---|---|
| local REST p95 ≤ 100 ms | HTTP request received → response sent, in-process (server-side), loopback | 1 simulated device streaming; client issuing a fixed mix: 60 % `get_live_snapshot`, 20 % `list_session_inferences` (200 items), 10 % `get_session_analytics` (24 h session), 10 % others; 5 req/s | the user's reference laptop (to be recorded: CPU, RAM, OS, power mode), database with 30 days of simulated data | server-side histogram `api_latency_ms` per route template + client-side timing | ≥ 10 000 requests after a 1-minute warm-up | p95 over all requests ≤ 100 ms and no route p95 > 150 ms | simulated data; single user; not network latency | APP |
| gateway → WebSocket p95 ≤ 250 ms | DATA notification handed to the gateway → WebSocket frame written to the client socket | 4 simulated devices at 1 window per 5 s plus status every 10 s; 2 subscribed clients | as above | timestamps at transport receipt and at socket write (`ws_delivery_latency_ms`) | ≥ 5 000 messages | p95 ≤ 250 ms; no message dropped except documented coalescing | excludes the BLE air interface (PHY measures that separately) | APP |
| general API p95 < 300 ms | as REST, including exports and trends | as REST plus one 30-day export and 1-year trend per 10 minutes | as above, and the LAN profile over Wi-Fi | as above | ≥ 10 000 | p95 < 300 ms on loopback and LAN | LAN results depend on the network | APP / SEC |
| zero loss of acknowledged durably persisted records | from batch commit to presence in the store and the feed | crash injection: kill the process at random points during 10 000 batches; power-loss simulation not possible on the host | host with the SQLite build in use | compare the change log and records with the writer's acknowledgement log | 10 000 batches, ≥ 200 kills | every acknowledged record present; every unacknowledged record either present once or absent | does not cover device-side loss, which is a gap by design | GW |
| zero unexpected duplicates | within `record_key` semantics | re-delivery of every record 0-3 times, reconnect snapshots, gateway restarts | host | unique constraints + counter of duplicates | property test with ≥ 1 000 generated sequences | no two stored rows with equal key; all duplicates counted | identity semantics as defined in backend-architecture.md section 6.2 | GW |
| zero unauthorised cross-session access | API object-level authorisation | for every operation and every pair (identity, resource) the authorisation matrix | host | generated test per operation | all 44 operations × allowed/denied cases | every denied case returns 403/404 without data | P1 has one identity; second-identity cases are synthetic | SEC |
| bounded memory and queue growth | backend process RSS; every queue depth | 120 min endurance (below) with slow and stalled clients and a device flood | host | `process_rss_bytes`, queue gauges every 10 s | the whole run | RSS growth < 10 % after the first 10 minutes; no queue above its limit | Python memory is not returned to the OS promptly; trend is what matters | SIM |
| ≥ 120 min simulated integrated endurance | simulator → gate → ingestion → store → API → WebSocket | scenarios S01, S15-S17, S19 cycled; 4 devices; 2 clients | host | all metrics, error log | 1 run ≥ 120 min (and one repeat) | no unhandled exception, no invariant violation, no unbounded growth, every gap accounted | simulated data only; not hardware evidence | SIM |
| ≥ 90 % branch coverage for critical components | `ble/compatibility.py`, `ble/gate.py`, `ble/stream.py`, `ble/reconnect.py`, `ble/mapping.py`, `domain/telemetry.py`, `domain/device_status.py`, `lifecycle.py`, `observability.py`, `settings.py`, `api/middleware.py`, `__main__.py` (exposure guard and exit status) | full test suite, including the server processes it starts | host | coverage.py branch mode, subprocesses measured and combined | - | each listed file ≥ 90 % branch coverage | coverage shows execution, not correctness; mutation check complements it | every milestone (this one: measured) |
| explicit tests for security and integrity boundaries | listed in backend-security-threat-model.md section 6 | - | host | test suite + mutation check | - | each boundary has a test and a killed mutant | - | every milestone |
| principal information glanceable within 5 s | frontend: first view → user identifies connection state, current pattern state and freshness | moderated task with the simulator | target devices (desktop, phone) | observation and timing | ≥ 5 participants (usability, not a study of physiology) | ≥ 80 % succeed within 5 s | usability sessions need the project's ethics position checked even without physiological data | FE |
| UI interaction < 100 ms | input → next frame | scripted interactions | target devices | browser performance tools | ≥ 100 interactions per screen | p95 < 100 ms | device dependent | FE |
| application launch < 2 s | process start / navigation → first meaningful content | cold and warm launch | target devices | browser performance tools | 20 launches each | p95 < 2 s | | FE |
| LCP ≤ 2.5 s, INP ≤ 200 ms, CLS ≤ 0.1 | browser Core Web Vitals | main screens with the simulator | mid-range phone profile and desktop | Lighthouse and field-style measurement in the browser | 20 loads per screen | 75th percentile meets each threshold | lab measurement, not field data | FE |
| WCAG 2.2 AA | every screen | - | - | automated checker + manual audit (keyboard, screen reader, contrast) | all screens | no unresolved AA failure | | FE |
| clear offline, stale and sync states | frontend state mapping (frontend-api-integration-matrix.md section 3) | simulator S15, S18, S20; gateway stopped | target devices | scripted checks | every mapped state | each state shows the specified text; none shows stale data as current | | FE |
| crash-free sessions ≥ 99.9 % | application sessions | real use | field | crash reporting (needs consent and telemetry design) | ≥ 3 000 sessions with no crash give a one-sided 95 % bound of 99.9 % (rule of three) | lower 95 % bound ≥ 99.9 % | **cannot be substantiated without product telemetry**, which P1 does not collect | RM |
| pairing workflow < 1 min | user starts onboarding → device streaming | first-time pairing with the P1 device | PHY bench, OS Bluetooth stack | stopwatch + gateway transition log | ≥ 10 pairings, 2 hosts | median < 60 s, p90 < 90 s | depends on OS dialogs and security mode | PHY |
| battery-conscious communication | wearable current during streaming vs. idle | 60 min streaming at the current intervals | PHY bench with a current meter | current measurement | 3 runs | streaming adds ≤ the budget set in the power analysis (to be defined) | no power measurement exists yet | PHY |
| independent embedded operation | wearable with no gateway | 60 min with the gateway off, then reconnect | PHY bench | device status and counters after reconnect | 3 runs | windows continue; counters match elapsed time; alert policy unaffected | | PHY |
| no degradation of embedded acquisition and inference | firmware timing and parity | the existing diagnostic benchmarks with BLE connected and disconnected | PHY bench | firmware diagnostic build | as in the firmware benchmark plan | parity unchanged; timing within existing budgets | the backend changes no firmware; this guards later milestones | PHY |

## 3. Physical verification items (not run; separate approval)

1. GATT profile and DEVICE_INFO read on the real P1 peripheral through the bleak adapter.
2. Pairing in the bonding window; refusal outside it, observed from the gateway side.
3. Reconnection timing and the reconnect policy against real link loss.
4. COMM_DIAG encryption reporting on a real encrypted link.
5. Battery reading against a reference meter (battery stays uncalibrated until then).
6. Latency from notification to gateway admission: the delivery-delay distribution on the P1 link, to confirm or
   replace the provisional 15 s delivery limit that bounds `TimeEstimate.earliest` (backend-data-contracts.md
   section 5). Until then the limit is an assumption, named so in every estimate that uses it.
7. Device clock rate against a reference over at least one hour, to confirm or replace the provisional 1,000 ppm
   clock-rate tolerance.
8. A reboot and a same-boot reconnect of the real device, to observe the SESSION_START fields that the boot-reuse
   rules rely on (`first_session`, `next_inference_seq`, `next_event_seq`).

None of these may be replaced by simulator results.
