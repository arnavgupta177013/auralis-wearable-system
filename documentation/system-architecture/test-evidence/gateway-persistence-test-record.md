# Gateway, ingestion and encrypted storage: test and reproducibility record

| item | value |
|---|---|
| date | 2026-12-18 to 2026-12-19 |
| branch, base | `feature/gateway-secure-persistence`, from `main` at `4cfaa89` (the work is uncommitted, so HEAD is still that commit) |
| host | Windows 11 Home 10.0.26300; AMD64 Family 25 Model 80 (12 logical CPUs); PowerShell 5.1 and Git Bash |
| backend environment | `software/backend/.venv` (git-ignored), CPython 3.11.6 |
| BLE client environment | `software/ble-reference-client/.venv`, used read-only (`pip freeze --all` digest identical before and after) |
| evidence class | **HOST** only: synthetic and simulated inputs, golden vectors, scripted transports and a substitute bleak module. No device, radio, pairing or person was involved; physical collection is refused in code. No restricted research data was accessed. |
| scope | gateway service and bleak adapter, telemetry ingestion, encrypted store (SQLCipher, DPAPI key ring, migrations, integrity, backups, rotation, retention, restore), internal change feed, readiness, storage commands, demonstration and benchmark tools |

Everything here is **operational-internal**: no endpoint serves telemetry, sessions or the change feed, and storage
is off unless `AURALIS_BACKEND_STORAGE_ENABLED` is set. Nothing here is clinical, regulatory or production evidence.

## 1. Environment and dependencies

| item | value |
|---|---|
| new direct runtime dependencies | `sqlalchemy>=2.0.30,<2.2`, `alembic`, `sqlcipher3>=0.6.5` |
| resolved | SQLAlchemy 2.1.10 (MIT), Alembic 1.20.1 (MIT), Mako 1.4.3 (MIT), MarkupSafe 3.0.4 (BSD-3-Clause), sqlcipher3 0.6.5 (zlib-style pysqlite licence; binary wheel bundling SQLCipher 4.20.0 community, SQLite 3.54.1) |
| locks | `requirements/runtime.txt`: 21 pins, SHA-256 `4b503c8a…bc36`; `requirements/development.txt`: 76 pins, SHA-256 `289012a2…3a23`; optional `requirements/ble.txt`: 3 pins, SHA-256 `df167ecf…ab56`. Regenerated additively with pip-tools; every pin carries hashes |
| key protection | Windows DPAPI (current user) through `ctypes`; no additional dependency |
| `bleak` | **not** a runtime dependency: the adapter imports it lazily and is tested with a substitute module. Optional extra `ble` (`bleak==0.22.3`), hash-locked in `requirements/ble.txt` (bleak 0.22.3, bleak-winrt 1.2.0, typing-extensions 4.16.0; compiled against `runtime.txt`) for the later physical verification (ADR-B13 amendment) |

## 2. Test suite

Sections 2 to 6 record the closure review's source. The source review corrections (section 11) added 70 tests and
removed one, 1 029 in total, and 20 mutants, 116 in total; their verification on the corrected source is in section
11.4. The residual regression corrections (section 12) added 22 tests, 1 051 in total, and 12 mutants, 128 in total;
their verification on the final source is in section 12.4.

960 tests: the 643 of the baseline (2 of them updated because they asserted the former "planned" readiness of
storage components, and one packaging test extended), 4 new tests in `test_runtime_support.py`, and the tests of the
14 new test files below; 31 of them were added by the closure review (section 10).

| file | tests | subject |
|---|---|---|
| `test_security_keys.py` | 31 | key ring life cycle, purpose and key-id binding, tampering, wrong protector, rotation, leakage |
| `test_security_paths.py` | 12 | storage location checks (relative, network, links, junctions, source checkouts) |
| `test_persistence_engine.py` | 9 | canaries with a positive control; wrong key; plain driver; pragmas; key statement never logged |
| `test_persistence_migrations.py` | 8 | metadata equality, idempotent upgrade, failing revision rolled back, newer schema refused, downgrade refused |
| `test_persistence_store.py` | 88 | fail-closed opening, identity and conflicts, sessions, gaps, batches, unclean stop, backups (including interrupted ones), rotation, retention, deletion, restore (including an interrupted one), capacity and WAL, stored inference and power semantics |
| `test_persistence_crash.py` | 20 | a real writer process killed at seven points of the write path and with records waiting in the queue; recovery through reconnection, reboot, no reconnection and re-delivery; interruption evidence and its origin; a short random-kill soak |
| `test_persistence_lock.py` | 3 | single-instance lock (Windows and POSIX implementations) |
| `test_persistence_properties.py` | 6 | Hypothesis: device-time unwrap, replay idempotence and traversal exactly once (40 examples each), 1 000 generated delivery sequences (re-delivery, reconnect snapshots, restarts), latency percentiles |
| `test_ingestion.py` | 30 | queue, batching, backpressure, retries, splitting, outage and recovery (also under continuous traffic), real capacity limits, a disk filling mid-batch, loss accounting, publication after commit |
| `test_gateway.py` | 32 | connection sequence, retries, timeouts, incompatible and faulted devices, stale and foreign-thread callbacks, backpressure, restart, bounded stop, physical refusal |
| `test_bleak_adapter.py` | 19 | the bleak adapter against a substitute module: discovery, profile and DEVICE_INFO, subscription, error translation, bounded connection attempt, cancellation, missing library |
| `test_sync_feed.py` | 28 | pagination, resume, watermark, tampering, scope, expiry, epoch, tombstones, checkpoints, refusal logging |
| `test_telemetry_services.py` | 24 | readiness truthfulness, storage commands, unclean stop, shutdown reporting |
| `test_security_end_to_end.py` | 2 | full synthetic session: no key, peer address or physiological value in logs, output or files (with positive controls) |

**Reproduction in a fresh environment.** A new virtual environment was created with `py -3.11 -m venv`, the
development lock installed with `--require-hashes --no-deps`, and the two local packages installed editable. It held
78 distributions (76 locked + 2 local); `pip check` reported no broken requirements. Three consecutive runs of the
whole suite on the final source (2026-12-19T08:44Z): **960 passed** each time (183.7 s, 180.2 s, 181.3 s; the
1 000-example delivery property test takes about 100 s of that). An earlier set of three runs during the review (959
tests, before the last test was added) also passed. The first acceptance had three runs of 929 on the source before
the closure review.

**Runtime-only environment** (README procedure: wheels, `venv --without-pip`, runtime lock only): exactly the 21
runtime pins and the two local packages; pip and pytest not importable; `pip check` clean; `check-config` exit 0;
`storage-status` on an absent store reports `absent` and creates nothing; `serve` with storage enabled in a scratch
directory answered `/health/live` 200 and `/health/ready` 200 with `persistence` `ready` (`healthy`),
`telemetry_ingestion` `ready`, `synchronisation` `ready` (`internal_only`) and `ble_transport` `disabled`
(`physical_collection_not_authorised`). The process was then killed; the next `storage-status` reported the
store `healthy` with an `unclean_shutdown_detected` storage event (no connection was open, so no interruption gap),
its `capacity` and no incomplete backups. Repeated on the final source (2026-12-19) with the same results.

**Optional BLE dependency** (2026-12-19): a scratch environment received `runtime.txt` and `ble.txt` with
`--require-hashes`; `pip check` clean; `BleakTransport()` constructs (transport kind `physical_ble`);
`PHYSICAL_COLLECTION_AUTHORISED` is `False`; the environment was deleted afterwards. No radio was used.

## 3. Static analysis, coverage, dependency audit

| check | command | result |
|---|---|---|
| lint | `ruff check src tests tools` | no findings |
| format | `ruff format --check src tests tools` | 103 files formatted |
| typing | `mypy src tools` (strict) | no issues in 65 source files |
| security analysis | `bandit -q -c pyproject.toml -r src` and `-r tools` | no findings (src: none suppressed; tools: 8 `# nosec` annotations covering 10 low-severity findings, each with its reason on the line above: `mutation_check.py` 29 B404 (`import subprocess`), 812 B603/B607 (`git status`, fixed arguments), 838 B603 (probe with its own interpreter), 855 B603 (pytest run), 885 B603/B607 (`taskkill` of the timed-out tree); B311 seeded randomness in `ingestion_benchmark.py` 197, `synthetic_pipeline_demo.py` 100 and `crash_injection_soak.py` 221) |
| dependency audit | `pip_audit --require-hashes --disable-pip --no-deps -r requirements/runtime.txt`, `development.txt` and `ble.txt` | no known vulnerabilities (2026-12-19, final source) |
| contracts | `export-contracts --check` | exit 0 (committed contracts equal the generated ones) |
| configuration | `check-config` | exit 0 |
| environment | `pip check` | no broken requirements |
| BLE reference client | `python -B -m unittest discover -s tests` in its own environment | 5 tests, OK; its `pip freeze --all` digest `f68fbd57…` identical before and after |

**Coverage** (final source; `coverage erase`, `coverage run -m pytest`, `coverage combine`, branch measurement,
source `src/auralis_backend`; 2026-12-19, after the closure review): 960 passed; **statements 98.61 % (5615/5694),
branches 96.66 % (1156/1196)**
(baseline 97.46 % and 94.28 %). Target: at least 92 % branch coverage for every critical file, the new modules
counted as critical. Every critical file meets it:

| file | branches | statements | note |
|---|---|---|---|
| `ble/gate.py` | 93.45 % (157/168) | 98.42 % | the uncovered branches are the baseline's, unchanged |
| `ingestion/service.py` | 95.74 % (90/94) | 98.45 % | uncovered: timing-dependent paths (the flush deadline passing between two checks, an item arriving between the empty check and the wait, a carried-metadata flush failing again); which of them a run reaches depends on scheduling, 96.74 % in an earlier run |
| `settings.py` | 95.83 % (23/24) | 97.78 % | |
| `ble/compatibility.py` | 96.59 % (85/88) | 98.34 % | baseline gaps, unchanged |
| `gateway/service.py` | 97.73 % (86/88) | 100 % | |
| `persistence/store.py` | 97.75 % (217/222) | 99.76 % | uncovered branches: an assessment without a data origin (an incompatible connection) at recovery, a session deletion that leaves no change rows, one combination of the backup integrity conditions, a gap for a boot without a stored session, a parseable but malformed manifest |
| `domain/device_status.py` | 98.89 % (89/90) | 99.62 % | |
| all other critical files (`security/*`, `persistence/*` incl. the Alembic environment and revision, `sync/feed.py`, `ingestion/bus.py`, `ingestion/metrics.py`, `gateway/bleak_adapter.py`, `services/telemetry.py`, `cli_storage.py`, `runtime.py`, `lifecycle.py`, `observability.py`, `api/middleware.py`, `__main__.py`, `ble/mapping.py`, `ble/stream.py`, `ble/reconnect.py`, `domain/telemetry.py`, `app.py`) | 100 % | 100 % | |

The non-critical files below 100 % (`api/errors.py`, `domain/application.py`, `contracts/examples.py`,
`contracts/generate.py`, `domain/common.py`, `contracts/planned_api.py`) are unchanged by this work and have the
baseline's coverage.

## 4. Mutation verification

`tools/mutation_check.py` applies each mutant to a copy of the source in memory, runs only its targeted tests and
restores the file. A mutant counts as **killed** only when pytest exits 1 (tests ran and at least one failed);
collection, import, usage or internal errors (exit 2 to 5) are reported as *invalid*, a run longer than 300 s is
killed with its process tree and reported as *timeout*, and neither counts as a kill. Before and after the run the
tool hashes every file of the backend tree and compares `git status -- .` of the backend directory.

**Final run on the final source (2026-12-19, after the closure review): 96/96 mutants killed; working tree
unchanged: True (200 files hashed).** Sum of mutant run times 507 s; slowest mutant 38.2 s (M95). No invalid or
timed-out mutant. The source under `src/` did not change after this run; one store test was added afterwards
(tests only add detection). (The first acceptance ran 88/88 on the source before the review; 276 files were hashed then because
git-ignored build directories existed.)

M01 to M58 are the baseline mutants (unchanged, all killed). The 38 added for this work:

| id | defect injected |
|---|---|
| M59 | a database driver without encryption accepted |
| M60 | database opened without its key (written in clear) |
| M61 | a protected key accepted for another purpose or key id (binding not checked) |
| M62 | a storage directory that is a link or junction accepted |
| M63 | storage inside a version-controlled working tree accepted |
| M64 | a database without its key ring opened with a new ring |
| M65 | a lost database silently recreated although backups exist |
| M66 | a database failing its integrity check opened |
| M67 | a committed batch applied again on retry |
| M68 | a record of a foreign origin stored for the transport |
| M69 | origins mixed within one recording session |
| M70 | a conflicting record under an existing identity discarded as a duplicate |
| M71 | cursors behind deleted changes stay valid |
| M72 | a backup name used as a path outside the backup directory |
| M73 | a backup restored although it does not match its manifest |
| M74 | an unclean stop not detected at the next open |
| M75 | retention deletes a session with an open connection |
| M76 | an altered or forged cursor accepted |
| M77 | a cursor used for another scope (origins, device) |
| M78 | a cursor of a restored store or rotated cursor key accepted |
| M79 | an expired cursor accepted |
| M80 | a cursor behind deleted changes accepted |
| M81 | lost records not accounted |
| M82 | non-retryable failures (capacity, data errors) retried |
| M83 | committed records not published |
| M84 | physical BLE collection enabled |
| M85 | a notification of an earlier connection fed into the current one |
| M86 | an incompatible device reconnected automatically |
| M87 | notifications dropped under backpressure without a loss gap |
| M88 | the backend reports ready while its enabled store is unusable |
| M89 | batches accounted without a write attempt postpone the recovery attempt (storage never recovers under traffic) |
| M90 | no interruption gap for connections open at an unclean stop |
| M91 | no interruption gap for connections a clean close finds open |
| M92 | a backup manifest without its database listed as a backup |
| M93 | a backup started without enough free space for the copy |
| M94 | the WAL never shrinks after a blocked checkpoint |
| M95 | a re-delivered record no longer counted as a duplicate (generated delivery sequences) |
| M96 | a cancelled connection attempt reported as a failed one (and retried) |

Two mutants survived an earlier run and led to stronger tests, not weaker mutants: M61 (the swap test exchanged
blobs of different purposes, which failed for another reason; a same-purpose swap of active and pending keys was
added) and M72 (invalid names were refused anyway because no such file existed; a consistent backup planted outside
`backups/` was added). M83 hung its test (a subscriber waited without a timeout); the wait is now bounded and the
tool gained its timeout.

## 5. Synthetic end-to-end demonstration

`tools/synthetic_pipeline_demo.py` drives the real decoder, reassembly, DeviceLink admission, mapping, gateway
workers, ingestion and encrypted store with the test suite's scripted synthetic wearable (golden vectors, SYNTHETIC
flag, simulated transport, origin `simulated`), in a fresh temporary directory that is deleted afterwards.

Run twice on the final source (2026-12-19T08:36Z, after the closure review): **exit 0 both times; 9 of 9 scenarios
and 26 of 26 checks passed (the restart scenario gained one check); every observed value identical between the two
runs.** (The first acceptance: 25 of 25 checks, twice, on the source before the review.) The two lines on standard error are the expected
warning events of the incompatible-device and storage-outage scenarios (event names only).

| scenario | observed |
|---|---|
| compatible device streams | DEVICE_INFO, compatibility, SESSION_START, then 24 windows, 12 status, 4 link diagnostics, 4 events, 1 session start stored; no other origin; verdict `compatible` |
| link loss and reconnect | first connection closed `link_lost`; after reconnecting, the device-reported 3 missed windows are recorded |
| malformed and duplicated input | 2 protocol rejections counted; 0 duplicate identity rows; the 3 windows after the malformed frame stored |
| incompatible device refused | verdict `incompatible` (`retired_hardware_profile`); not reconnected (3 refusals); no record stored |
| storage outage | storage `degraded` during the outage; 8 records accounted as lost and 8 loss gaps recorded after recovery; storage `healthy` again |
| reboot starts a new session | first session closed with `device_rebooted`; the new boot's session active |
| change feed | 71 of 71 changes of the scope read by paging |
| gateway restart | after a clean stop: boot history restored (2 boots); no unclean shutdown detected; no interruption gap; a reused boot id kept apart by its boot ordinal |
| encrypted at rest | every file of the store (3) searched for a plaintext marker of the stored device identity (its pin-profile string): found in none. The positive controls (the marker found when written without encryption) are in the test suite, not in the demo |

## 6. Ingestion benchmark

`tools/ingestion_benchmark.py`. Path under test: synthetic notifications, gateway worker (bounded queue), BLE
decoder, reassembly and DeviceLink admission, mapping, ingestion (production defaults: 1024-envelope queue, batches
of up to 64 records, 250 ms flush), encrypted store (SQLCipher, WAL, DPAPI-protected keys under a benchmark-specific
entropy, fresh temporary directory), committed-record bus. Workload: four devices (the design limit), each with 120
minutes of the as-built firmware's record mix: one SESSION_START, 1440 inference windows (every 5 s), 720
DEVICE_STATUS (10 s), 240 COMM_DIAG (30 s) and 24 button events (5 min), 2425 records per device.

**Acceptance criteria, written into the tool before its first run:**

| id | criterion |
|---|---|
| A1 | every device's records stored exactly as produced (counts per type), with no loss, gap, duplicate or conflict, and a clean integrity summary; in the real-time run, every emitted window stored |
| A2 | accelerated throughput at least 10 times real time for four devices |
| A3 | peak working set at most 300 MB; growth between the first and last quarter of the accelerated run at most 25 MB |
| A4 | real-time notification-to-commit latency p95 at most 1.0 s, maximum at most 2.0 s |
| A5 | real-time average process CPU at most 10 % of one core |
| A6 | (added by the closure review, before its run) no ingestion queue saturation and no notification-queue overflow in the accelerated and real-time runs; peak occupancy reported |
| A7 | (added) four devices lose their links for one minute of device time: each reconnects within 5 s, the device-reported missed windows equal those produced while disconnected, the stored windows are complete, integrity clean |
| A8 | (added) storage fails for every write while traffic continues (one window per device per second): records received = committed + lost, every lost record in a loss gap, some loss occurs, and storage is healthy at most the recovery interval + 2 s after the fault clears |

**Final run** (2026-12-19T08:24Z, final source, `--realtime-minutes 10`, nothing else running, mains power, started
through the scratch wrapper that only asks Windows not to idle-sleep; the system log shows no power transition during
the run). **All criteria met.**

| measure | accelerated run | real-time run |
|---|---|---|
| records | 9700 of 9700 stored (per device and type exactly as expected); gaps 0; integrity summary all 0; loss, duplicate, conflict, retry, split and saturation counters 0 | 480 of 480 windows stored |
| duration | 64.4 s wall clock for 480 device-minutes: **448 times real time** (A2); 151 records/s; 240 batches | 600.0 s |
| latency | commit latency p50 203 ms, p95 485 ms, p99 485 ms, max 516 ms (dominated by the 250 ms flush interval and batching); write duration per batch p50 93 ms, p95 188 ms, max 219 ms | notification to commit p50 0.277 s, **p95 0.293 s, p99 0.300 s, max 0.315 s** (A4); enqueue to commit p95 297 ms; write duration p95 31 ms |
| queues (A6) | peak ingestion queue 63 of 1024, peak notification queue 27 of 256; saturation 0, overflows 0 | peaks 3 of 1024 and 5 of 256; 0 and 0 |
| memory | peak working set **85.9 MB**, growth **4.6 MB** (A3) | peak 86.0 MB |
| CPU | 34.3 s process CPU | **1.5 % of one core** (A5) |
| database | 34,920,880 bytes: **4,365,110 bytes per device-hour** (about 3.6 KB per record with indexes and the change log) | |

| recovery phase | observed |
|---|---|
| link loss (A7) | reconnection 0.94 to 1.07 s; each device reported 12 missed windows (12 produced while disconnected); 24 of 24 windows stored per device; peak queues 36 of 1024 and 26 of 256 |
| storage outage (A8) | 120 records received, 12 committed, 108 lost, 108 in loss gaps; storage healthy **6.05 s** after the fault cleared (recovery interval 5 s); integrity clean |

Workload composition: 9 700 = 4 devices × 2 425 records (1 SESSION_START, 1 440 windows, 720 status, 240 link
diagnostics, 24 events per device for 120 device-minutes); 480 = 4 devices × 120 windows (10 minutes at one window per
5 s). Machine: AMD64 Family 25 Model 80, 12 logical CPUs, Windows 10.0.26300 (Windows 11), CPython 3.11.6, SQLite
3.54.1, SQLCipher 4.20.0 community.

**Runs that are not the evidence.**

- The first acceptance's final run (2026-12-18T20:23Z, on battery power, source before the closure review) met A1 to
  A5 with 307 times real time and a real-time p95 of 0.303 s. The faster accelerated run now is consistent with mains
  power; acceleration is a property of this harness, not of a deployment.
- A run on the closure source (2026-12-19T07:59Z) was stopped: the 10 ms queue sampler made the event loop spin
  (section 10.1) and the accelerated phase took 20 minutes. Fixed in the tool, not used.
- A recovery-phase run during the review found the defect that ingestion never recovered under continuous traffic
  (storage still degraded 61 s after the fault cleared, 488 of 488 records lost); see section 10.1.

- An earlier run (2026-12-18T18:53Z, before the drain check of the tool was changed to wait for the batch being
  written) met every criterion with 603 times real time in 152 batches and a real-time p95 of 0.301 s. The tool now
  waits until each simulated minute is committed, not only dequeued, before it delivers the next, which gives
  smaller batches (240) and lower acceleration; the run on battery power may also contribute. Acceleration is a
  property of this harness, not of a deployment.
- A run on the first acceptance's source (2026-12-18T19:29Z) also met every criterion, but the Windows system log shows the
  laptop entering Modern Standby at 00:59:08 to 00:59:45 and 01:04:47 to 01:25:07 local time, during both phases
  (real time 1438.8 s for a 600 s run, 431 windows). It is not used as evidence. As an incidental observation, the
  pipeline resumed after 20 minutes of system standby with all 431 emitted windows stored and a maximum latency of
  0.320 s. Since then every evidence run is started through a wrapper that calls `SetThreadExecutionState`
  (`ES_CONTINUOUS | ES_SYSTEM_REQUIRED`) for its own process; the system log shows no power transition during it.

**Limits of this benchmark.** Synthetic input on one machine; no radio, connection interval, packet loss or power
behaviour is modelled and nothing here may be extrapolated to them. Disk, antivirus and power state of the machine
affect the numbers. The real-time run lasts 10 minutes, short compared with a day of use. The report file is kept
outside the repository.

## 7. Defects found and fixed during this work

The defects found by the closure review are in section 10.1.

| defect | effect | fix and evidence |
|---|---|---|
| gateway worker busy-spin | on Windows `time.monotonic` has about 15.6 ms resolution; a timer due within it fired at once and the worker re-checked the clock in a loop, starving the writer thread (220 ms per record with a 10 ms tick) | a wait that ends without input counts as the deadline; `MIN_TICK_INTERVAL_S = 0.05` is enforced by `GatewayConfig` |
| illegal gate transition on reconnect abandon | `disconnected → disconnected` raised and ended the worker | call removed; the link is already disconnected |
| retention never deleted idle sessions | sessions whose device never returned were kept forever | retention selects every session without an open connection; boot history kept (test) |
| backup name used as a path | `storage-restore --backup ../x` could read a consistent backup outside `backups/` | names must match the pattern the store writes, checked before any path is built (planted-backup test, mutant M72) |
| raw driver error from backup verification | a damaged copy surfaced as a driver exception | `backup_verification_failed` |
| missing database recreated although backups exist | a lost database would silently restart empty | `database_missing` (`recovery_required`), never recreated (mutant M65) |
| `storage-status` reported a file as "absent" | misleading status | location validated before the absence check |
| three operational events defined but never emitted | `storage.backup_written`, `storage.key_rotated`, `sync.cursor_refused` | emitted and tested (codes only, no key material or cursor) |
| retention output | key named closed sessions only; no note that backups keep data | key renamed; note added (test) |
| test settle race | helpers treated an empty ingestion queue as "committed" (the batch being written has left the queue); failed under coverage tracing | `IngestionService.idle` (no queued item and no batch being written); stable in three traced runs |
| mutation tool | a mutant that hangs a test stalled the run; compilation and collection errors were not distinguished from kills; only `src` was hashed | strict kill rule, 300 s timeout with process-tree kill, whole backend tree and its `git status` hashed |
| mutant M63 artefact | the original storage-location test used a path inside the repository; while M63 was applied it created an empty `software/backend/store-here` directory | removed (verified empty); the test now uses a scratch checkout; the tool now hashes the whole backend tree and would report it |
| coverage measurement | `source = ["auralis_backend"]` did not trace the Alembic environment and revision (loaded under Alembic's module names) | directory source; both files 100 % |

## 8. Integrity checks

| check | result |
|---|---|
| protected files (341, SHA-256 recorded before the work: firmware, hardware, ML artifacts, telemetry contracts and fixtures; the 20 files protected since the earlier milestones are among them with the same hashes) | all identical (re-checked 2026-12-19 after the closure review; the 20-file list separately as well) |
| `software/ml-models/wesad_edge_model/results/metrics/embedded_gating_evaluation_summary.json` (untracked, preserved) | SHA-256 `89ddce2b…88b8`, unchanged, not staged |
| changes outside `software/backend` and `documentation/system-architecture` | none |
| repository hygiene | no database, key ring, benchmark report, virtual environment or cache in the change set; no informal development labels in changed files; build output of the runtime-only check (`build/` in the backend and reference-client directories, git-ignored) deleted |

## 9. Limitations of this evidence

- Host only. Nothing ran against a BLE radio, a bonded device or the P4 hardware. The bleak adapter is verified
  against a substitute module and is unreachable in this release.
- Encryption at rest is verified on Windows 11 only. On other platforms the store refuses to open.
- DPAPI binds the keys to the Windows user: any process of that user can unwrap them; a lost profile loses the data.
- Records received but not yet committed when the gateway process dies are lost (the device does not buffer). They
  are never hidden: the interrupted connection gets a `gateway_interrupted` gap (possible loss, count unknown), and
  a reconnection of the same boot measures the loss exactly as a sequence gap. After a device reboot, without
  reconnection, and for records without sequence numbers (status, link diagnostics), the count stays unknown.
- The crash tests kill processes; they do not cut power. Data the operating system had accepted but not yet written
  to the disk is not tested (`synchronous=FULL` asks SQLite to flush at every commit; the disk's own cache is outside
  the host's control).
- Losing the Windows profile (or its DPAPI master key) or the key ring makes the data unrecoverable by design; this
  is the intended consequence of having no key escrow, not a defect.
- The benchmark uses synthetic notifications on one machine; it says nothing about radio, connection intervals,
  packet loss or power, and its real-time run is short compared with a day of use.
- Readiness gives no early warning before the storage limit is reached; `storage-status` shows the headroom. No
  data is deleted automatically.
- The crash-injection soak writes batches of three records on one machine; process kills cover the write path but
  not the operating system or disk losing data at a power cut.
- The review was carried out by the same engineer (agent) who wrote the code; it is not an independent review, and
  a human review is still required before the work is relied on.
- The store replay and feed traversal property tests use 40 examples each (each example opens a fresh store); the
  delivery-sequence property test uses 1 000 (the verification strategy's target).
- coverage.py 7.18 on Python 3.11 can under-report lines in an outer coroutine after an exception passes through an
  inner one (reproduced with a 20-line script); the ingestion writer was restructured so its reported coverage is
  not affected. Coverage shows execution, not correctness.

## 10. Engineering closure review (19 Dec 2026)

A focused review after the first acceptance, carried out by the same engineer (agent) who wrote the code: it is
**not an independent review**. It re-read the requirements of the pre-milestone architecture
(offline-synchronization-architecture.md and backend-verification-strategy.md as committed at `4cfaa89`) against the
implementation and its documentation, and re-ran the evidence on the corrected source.

### 10.1 Findings and their resolution

| finding | class | resolution |
|---|---|---|
| the documentation said crash-lost records get "no gap row"; the committed architecture requires them to appear as a gateway-side gap at the next SESSION_START | documentation defect (the implementation met the requirement: `_unaccounted_loss`) | corrected everywhere; the requirement is now tested across a real process kill (`test_reconnection_within_the_same_boot_measures_the_loss_exactly`) |
| no durable evidence of an interruption when the device reboots, never reconnects, or sends records without sequence numbers | defect | `gateway_interrupted` gap for every connection open at an unclean stop (possible loss, `records_missing` null); crash tests |
| a clean close that found an open connection (drain timed out) closed it silently as `gateway_shutdown` | defect | the same gap at close (`test_a_clean_close_that_left_a_connection_open_records_a_possible_loss`) |
| an interrupted backup left `*.partial` files forever; a torn manifest broke listing, pruning and the next backup; a database without manifest lingered; a write failure surfaced as a raw driver error with the partial left; no free-space check before a full copy | defects | partials removed at the next backup (event `backup_partial_removed`), only complete pairs listed, `incomplete_backups` in `storage-status`, `backup_failed`, free-space precheck (`disk_space_low`, nothing written) |
| a migration whose backup failed raised a raw error with the lock held and no state | defect | storage `unavailable`, migration not applied, lock released |
| the WAL grew to 42 MB while a reader held a snapshot and kept that size until close | defect | `journal_size_limit` 16 MiB (`test_the_wal_counts_towards_capacity_and_shrinks_after_a_blocked_checkpoint`) |
| **under continuous traffic, ingestion never recovered from a storage outage**: every batch accounted without a write attempt postponed the recovery attempt (benchmark: storage still degraded 61 s after the fault cleared, all 488 records lost) | **critical defect**, found by the new recovery phase of the benchmark | only a failed write schedules the next attempt; regression test fails on the previous code (`test_recovery_is_attempted_on_schedule_under_continuous_traffic`); mutant M89 |
| two acceptance targets of this milestone in the committed verification strategy were neither met nor reported: crash injection over 10 000 batches with at least 200 kills, and at least 1 000 generated delivery sequences for duplicates | verification gap | both met (sections 10.3 and 2) |
| the BLE adapter's handling of cancellation (gateway stop during a connection attempt or scan) was untested | test gap | test and mutant M96 |
| no deterministic test of a disk filling up in the middle of a batch | test gap | real `database or disk is full` injected with `PRAGMA max_page_count`: rolled back as a whole, accounted, recorded (`test_a_disk_that_fills_during_a_write_rolls_the_batch_back_and_is_accounted`) |
| no storage-level test that inference states and the as-built power semantics survive persistence | test gap | `test_inference_states_and_the_as_built_power_semantics_survive_persistence_unchanged` |
| the origin given to the interruption gap of a connection that committed no record (stopped before SESSION_START) was untested | test gap | four cases (simulated or physical, assessed or not), the gateway's own rule (`test_a_connection_interrupted_before_its_session_started_keeps_its_own_origin`) |
| `storage-status` showed the database size but not the limit or free space | gap | `capacity` (database bytes and limit, free disk and minimum, backup bytes) |
| the demonstration's restart scenario was described as a "simulated crash"; it is a clean stop | documentation defect | corrected; the scenario now also checks that a clean stop leaves no interruption gap |
| the verification strategy's coverage pass rule still said 90 % under a 92 % heading | documentation defect | 92 % |
| the queue-occupancy sampler added to the benchmark for this review (every 10 ms) kept the event loop from blocking next to the 5 ms drain poll (Windows treats a timer due within the 15.6 ms clock resolution as ready): 13 000 samples/s, the accelerated run took 20 minutes instead of about 1.5 | defect in the measuring tool (introduced by this review), not in the product | sampled every 50 ms; profiled before and after; the affected run was stopped and is not evidence. The product's own timers are at least 50 ms (gateway tick, enforced) or block when idle (ingestion writer) |

### 10.2 Crash and recovery matrix

All with a real writer process ended by `os._exit` (no close, no rollback, no Python shutdown) unless stated.

| situation | guarantee | evidence |
|---|---|---|
| kill before the transaction exists | every acknowledged record present; the batch in flight absent; unclean stop recorded; the open connection closed `gateway_unclean_shutdown` with one `gateway_interrupted` gap (count null) | `test_acknowledged_batches_survive_a_kill_and_the_interruption_is_evidenced[TelemetryStore._tx-1-before]` |
| kill inside the transaction (first, second, third record; a change-log row; the counters, the last statement before the commit) | as above: the batch leaves no trace | same test, five kill points |
| kill after the commit, before acknowledgement and publication | the batch present exactly once; a re-send under its id changes nothing | same test (`write_batch` after); soak (re-send after every kill) |
| records waiting in the ingestion queue | lost (never committed, never acknowledged); the connection's interruption evidenced | `test_records_waiting_in_the_ingestion_queue_are_lost_but_the_interruption_is_evidenced` |
| gateway restart, the same boot reconnects | the actual loss measured exactly from SESSION_START (`inference_sequence_gap`, here 3); no count invented for records without a sequence | `test_reconnection_within_the_same_boot_measures_the_loss_exactly` |
| reconnection within one gateway run (link loss) | device-reported and measured losses recorded at SESSION_START | `test_records_lost_before_a_reconnection_are_measured_at_session_start` (store) |
| device reboot after the gateway crash | the interrupted session keeps its gap and is closed `device_rebooted`; the new session has no gap | `test_a_device_reboot_after_the_crash_keeps_the_interrupted_session_marked` |
| interrupted session, never reconnected (two further restarts) | the gap stays; the session never looks complete; no second gap is invented | `test_an_interrupted_session_without_reconnection_never_looks_complete` |
| duplicate delivery after recovery | identical content counted as duplicates, nothing stored twice; different content under a known key kept as a conflict | `test_redelivery_after_recovery_is_idempotent` |
| clean restart after closed connections | no interruption recorded | `test_a_clean_restart_after_closed_connections_records_no_interruption` |
| unclean stop without an open connection | the event only; no loss claimed | `test_an_unclean_stop_without_open_connections_is_not_a_loss` |
| clean close with a connection still open | possible loss recorded; cause `gateway_shutdown` | `test_a_clean_close_that_left_a_connection_open_records_a_possible_loss` |
| connection stopped before its SESSION_START | interruption gap without a session, in the origin the gateway would have used | `test_a_connection_interrupted_before_its_session_started_keeps_its_own_origin` |
| restore of a backup taken with a connection open | that connection gets the gap ("restored backup") | `test_restore_replaces_the_database_with_a_verified_backup` |
| random kills over 10 000 batches | see 10.3 | `tools/crash_injection_soak.py`; short run in the suite |

### 10.3 Crash-injection soak (zero loss of acknowledged records)

`tools/crash_injection_soak.py`, the verification strategy's target "kill the process at random points during
10 000 batches, at least 200 kills". A writer process (encrypted store with DPAPI-protected keys under a soak-specific
entropy, fresh temporary directory) writes batches of three inference windows and appends each batch index to an
acknowledgement log, flushed to disk, only after `write_batch` returned. The parent kills it with `TerminateProcess`
after a random number of acknowledgements (seeded) plus a random delay of up to 20 ms, so kills fall between
batches, inside transactions, in commits and between commit and acknowledgement. Each new writer first checks the
stored state against the acknowledgement log, then reconnects (same boot, new connection) and resumes at the first
unacknowledged batch under its original id.

**Run 2026-12-19T06:40Z to 07:47Z, seed 1: PASS.** 10 000 of 10 000 batches acknowledged; **247 kills** (248
writers); 4 000 s. At every writer start and at the end: every acknowledged record present exactly once, at most one
committed but unacknowledged batch beyond them (then confirmed by its re-send), 30 000 inference rows with 30 000
distinct sequence numbers 0..29 999, change sequence 1..30 496 without a hole, integrity summary all zero, 247
`gateway_interrupted` gaps for 247 kills, none with a count. Positive control: a copy of the writer that acknowledges
before committing was flagged at its first restarts ("6 inference rows for 3 acknowledged batches", non-contiguous
sequences), so the checks detect the loss they look for. During the run `store.py` gained the read-only `capacity()`
report (not on the write path; writers started later imported it).

Limits: process kills, not power loss; one machine; batches of three records (production batches hold up to 64).

### 10.4 Encryption, keys and recovery matrix

| situation | behaviour | evidence |
|---|---|---|
| wrong key, damaged or foreign key ring, unavailable protector | fail closed with a stable code; never recreated, never opened in clear | `test_unusable_key_rings_fail_closed`, `test_another_stores_key_ring_is_rejected_and_nothing_is_rewritten`, `test_an_unavailable_key_protector_makes_storage_unavailable`, `test_persistence_engine.py` |
| key rotation interrupted before or after the re-key | abandoned or completed at the next open; backups stay openable | `test_an_interrupted_rotation_is_abandoned_before_the_rekey`, `..._completed_after_the_rekey`, `test_a_pending_rotation_without_a_database_is_abandoned` |
| backup interrupted (crash, full disk) | only complete pairs listed, pruned or restored; partials removed later; others reported | `test_an_interrupted_backup_never_breaks_listing_pruning_or_the_next_backup`, `test_a_backup_is_refused_without_enough_free_space_and_nothing_is_written`, `test_a_backup_that_fails_while_writing_leaves_nothing_and_the_database_unchanged` |
| restore interrupted at any point | superseded by the source review corrections (section 11, finding 2): an intent record makes the store refuse to open (`restore_incomplete`) until the restore is repeated, and the repeated restore keeps the replaced database together with its WAL and shared memory | `test_persistence_restore.py` |
| old backup under a retired key | re-encrypted with the active key at restore; retired keys kept while a backup needs them | `test_restore_re_encrypts_a_backup_made_under_a_retired_key` |
| WAL, shared-memory, journal and temporary files | the canary is absent from the database, WAL, shared memory and backups (positive control: plain SQLite finds it); `temp_store=MEMORY` | `test_persistence_engine.py`, `test_persistence_store.py`, `test_security_end_to_end.py` |
| exceptions and logs | stable codes only; the driver message (which carries SQL) never reaches the producer or the log | `test_backups_and_key_rotations_are_logged_without_key_material`, `test_a_disk_that_fills_during_a_write_rolls_the_batch_back_and_is_accounted`, `test_security_end_to_end.py` |
| path safety | links, junctions, network and relative paths, source checkouts refused; restore accepts only names the store writes | `test_security_paths.py`, `test_restore_refuses_names_that_are_not_backup_names`, `test_a_consistent_backup_outside_the_backup_directory_is_not_restored` |
| deleted data in backups | kept until the backup rotates out (documented, user told) | backend-architecture.md section 6.8 and 6.9 |
| lost Windows profile or key ring | data unrecoverable: intended (no escrow), a limitation, not a defect | threat model T-STO-1 |

SQLCipher runtime (probe of the installed wheel): `cipher_version` 4.20.0 community, provider OpenSSL 3.6.0
(1 Oct 2025), HMAC-SHA512, page size 4096, SQLite 3.54.1; `sqlcipher3` 0.6.5 binary wheel for CPython 3.11 on
Windows x64, hash-locked in `requirements/runtime.txt`. Raw 256-bit keys (no passphrase KDF at run time).

### 10.5 Storage exhaustion, capacity and retention

| situation | behaviour | evidence |
|---|---|---|
| database limit or free-space minimum reached | writes refused without retries; storage `degraded`; records counted as lost; one loss gap once writes resume | `test_a_real_capacity_limit_degrades_storage_accounts_the_loss_and_recovers` (both limits, real check) |
| disk full in the middle of a batch | rolled back as a whole; retried, then accounted and recorded | `test_a_disk_that_fills_during_a_write_rolls_the_batch_back_and_is_accounted` |
| disk full during a backup | nothing written, database unchanged | backup tests above |
| disk full before a migration | migration not applied; storage `unavailable` | `test_a_migration_whose_backup_cannot_be_written_is_not_applied` |
| WAL growth | counted towards the limit; truncated to 16 MiB after checkpoints | `test_the_wal_counts_towards_capacity_and_shrinks_after_a_blocked_checkpoint` |
| what the limit includes | database file, WAL, shared memory, rollback journal; not backups, key ring or set-aside databases | `test_capacity_reports_the_headroom_and_counts_backups_separately` |
| retention, tombstones, cursors | by command only; whole sessions without an open connection; tombstones in the change log; cursors behind deleted changes expire | `test_retention_deletes_old_sessions_without_an_open_connection`, `test_deleting_sessions_leaves_tombstones_and_raises_the_feed_floor`, `test_sync_feed.py` |

No automatic deletion was added. Limitation: readiness gives no early warning before the limit; `storage-status`
shows the headroom.

## 11. Source review corrections (19 Dec 2026)

A source review of the staged change set raised seven findings. Each was checked against the source, reproduced
with synthetic data on the staged source before it was corrected (section 11.2 says how), corrected in the working
tree and given regression tests and mutants. The reproduction outputs are kept with the scratch evidence, outside
the repository. The engineer (agent) who wrote the code made these corrections; this is **not an
independent review**.

### 11.1 Findings, root causes and corrections

| # | finding | verdict | root cause (staged source) | correction |
|---|---|---|---|---|
| 1 | restore destination collision | **confirmed** | `_set_aside` (`persistence/store.py`) named the set-aside database `gateway.db.replaced-<seconds>`; two restores within one second moved the second database over the first (`os.replace` overwrites). Reproduced: two restores gave the same name and the first displaced database was lost | every restore sets aside into its own directory `replaced/<UTC time with microseconds>Z`, created with an exclusive `mkdir` and suffixed `-2`, `-3` … while a name exists; a file never replaces another (`restore_conflict`) |
| 2 | interrupted restore leaves orphaned sidecar files | **confirmed** | the database was moved before its `-wal`/`-shm`, with no record of the restore in progress. Reproduced: an interruption after the database move, then a repeated restore, installed the restored database next to the stale WAL of the replaced one, and the next open failed (`key_rejected`) | a durable intent record `restore-intent.json` (written atomically before anything moves) names the backup and the set-aside directory; while it exists the store refuses to open (`restore_incomplete`, `recovery_required`) and `storage-status` reports `restore_incomplete`; the repeated restore reuses the recorded directory, moves the remaining files (database, WAL, shared memory, journal) and removes the intent last. A malformed intent is refused (`restore_intent_invalid`); a link is refused |
| 3 | bounded shutdown with a full ingestion queue | **confirmed** | `IngestionService.stop` awaited `queue.put(_STOP)`, which waits for space; with a full queue and a stalled writer it never returned (reproduced: `stop(timeout_s=0.2)` still blocked after 3 s). The `ThreadPoolExecutor` worker also blocked interpreter exit, and `TelemetryStore.close` under a stuck writer released its lock with the connection still in use | one deadline across every step of `stop`; the stop marker is offered with `put_nowait` and a flag; producers still waiting are failed (`IngestionStoppedError`); the batch being written whose outcome is unknown is reported as "may or may not be stored", never as stored or lost; the writer is a daemon thread; `TelemetryServices.stop` leaves the store open while the writer is still running (`storage.close_deferred`) so the next start finds an unclean stop and records the interruption |
| 4 | unbounded recovery metadata, inaccurate loss counters | **confirmed** | `_Carry.lost` was keyed per connection without a limit and `carried_loss` counted keys, not records (reproduced: 1 099 carried gap objects for `CARRY_LIMIT` 1 024 and `carried_loss` 1 for 1 100 lost records) | carried evidence keyed by device and gap origin, bounded at three levels (exact connection keys up to `LOSS_KEY_LIMIT` 256, then per boot, then per device, counted in `loss_attribution_reduced`); gaps and events beyond `CARRY_LIMIT` are counted and recorded as one gap with an unknown count; the recovery batch is frozen and re-sent unchanged under one batch id; `carried_loss` is the exact record count |
| 5 | sync feed inconsistent under concurrent retention | **confirmed** | `ChangeFeedReader.read` read the watermark, the rows and the deletion floor in separate transactions; a deletion committed between them let the cursor step over deleted changes without expiring (reproduced: deletion before statements 3 to 6 of a read skipped change sequences 5 to 11 silently) | `StoreReader.feed_view` reads epoch, floor, watermark and rows in one read snapshot; the next cursor carries the floor of that snapshot |
| 6 | foreign-thread callback backpressure | **confirmed** | the bleak callbacks called `loop.call_soon_threadsafe` once per notification (`gateway/service.py`): a stalled loop accumulated one scheduled callback per notification without bound (reproduced: 10 000 pending callbacks for one worker), a loop-thread callback could overtake buffered ones (order `3, 1, 2`), and a callback after the loop closed raised `RuntimeError` into the transport's thread | `_Handoff`: a lock-protected buffer of at most the worker's capacity with at most one scheduled drain; excess notifications are dropped and accounted as an overflow (once per connection); a loop-thread callback drains the buffer first; after the loop closed callbacks are counted (`callbacks_after_close`) and never raise |
| 7 | repeated reconnection double counts gaps | **confirmed** | `_unaccounted_loss` measured from the highest stored sequence only, so a second reconnection with no new records counted the same missing positions again, and positions already recorded as an ingestion loss were counted a second time (reproduced: gaps `[5, 5]` and `[2, 2]` for one loss of 5 and 2) | the accounting boundary is the higher of the highest stored sequence and the boot's floor of sequences already accounted for (same boot generation); exact `first_missing_seq`/`last_missing_seq` are given only when the device reported no misses of its own (otherwise the positions are unknown and left null) |

### 11.2 Regression tests

70 tests were added and one superseded test removed (1 029 in total). Before each correction the defect was
demonstrated on the staged source: findings 1 to 4 with reproduction scripts (results in the table above), findings
5 to 7 with the new tests themselves, of which 4 of 6, 3 of 6 and 7 of 9 then failed with exactly the defect
described (the others guard behaviour that was already correct and must stay so).

| file | tests | covers |
|---|---|---|
| `test_persistence_restore.py` (new) | 19 | finding 1 and 2: the documented move order, interruption at each of six boundaries and twice in a row (the repeated restore completes, the store opens with the backup's content, nothing of the replaced database is lost), three restores in the same microsecond with an occupied name, conflicts, four malformed intents, `storage-status`, no empty directory left, link refusal |
| `test_ingestion_shutdown.py` (new) | 22 | finding 3 and 4: full queue with a blocked writer, blocked and cancelled producers, the batch being written, a consumer defect, repeated and concurrent stops, a writer job that raises, a process whose writer is stuck (exits within its deadline; the next open records the unclean stop and one `gateway_interrupted` gap), a prolonged outage (`CARRY_LIMIT` + 76 losses: one batch id, at most one gap object per key, exact sum), the three attribution levels, no merging across devices or origins, the dropped-events gap, the carry at stop with storage up and down and past the deadline beside a busy writer (no second write is queued, the unwritten evidence is reported, a future its producer cancelled stays cancelled) and after a consumer defect (nothing written from untrusted state although storage accepts writes; the close records the interruption, count unknown), a data error in the frozen batch |
| `test_sync_feed_concurrency.py` (new) | 11 | finding 5: a deletion committed before each statement of a read, between pages, of changes already read (continues to the tombstone), a checkpoint after a deletion, another scope during a deletion |
| `test_gateway_callbacks.py` (new) | 6 | finding 6: stalled loop (at most one scheduled drain, bounded buffer, 10 000 notifications accounted, overflow counted once), order, stale tokens, loop-thread order, after loop closure, foreign-thread disconnect |
| `test_persistence_reconnect.py` (new) | 10 | finding 7: repeated reconnections with the same next sequence, added device misses, unknown positions, events, ingestion-loss floor, gateway restart, a restated record inside an earlier gap, a reused boot id, late in-stream records, an outage followed by reconnection end to end |
| `test_persistence_crash.py` | +1 | a second reconnection after a crash confirms nothing twice |
| `test_telemetry_services.py` | +1 | the store is not closed under a writer that is still running |
| `test_persistence_store.py` | −1 | the former interrupted-restore test asserted the superseded behaviour (`database_missing` after an interruption) and was replaced by `test_persistence_restore.py`; the planted-backup test now checks that a refused restore leaves no set-aside directory, intent or staging copy (its former check looked for the old file naming and could no longer fail) |

### 11.3 Mutants added

M81 was adjusted to the restructured loss accounting (same defect). 20 mutants were added (116 in total):

| id | defect injected |
|---|---|
| M97 | a displaced database directory of the same instant is reused |
| M98 | the store opens while a restore is incomplete |
| M99 | a displaced file is written over |
| M100 | a repeated restore separates the displaced database from its journal files |
| M101 | the next cursor takes a floor from a later snapshot than its page (deleted history skipped) |
| M102 | stop waits for queue space beyond its deadline |
| M103 | the recovery batch is rebuilt at every attempt |
| M104 | carried loss in the recovery batch is not reported |
| M105 | exact loss keys grow without bound |
| M106 | loss evidence of different origins is merged |
| M107 | a producer released after the stop is left with a pending future |
| M108 | an interrupted batch leaves its futures pending |
| M109 | the store is closed under a writer that is still running |
| M110 | one loop callback is scheduled per foreign-thread notification |
| M111 | the cross-thread hand-off buffer is unbounded |
| M112 | a callback after the loop closed raises into the transport's thread |
| M113 | repeated reconnections count the same loss again |
| M114 | gap positions are fabricated |
| M115 | an unconfirmed batch overwrites a future its producer cancelled |
| M116 | stop writes carried evidence from the state of a consumer that ended with a defect |

M116 first looked like an equivalent mutant: after a missed deadline the write it allows is given a non-positive
timeout and is cancelled before its first step. Checking every place the condition is set showed a second one, a
consumer that ended with a defect, where time remains; the test written for that case kills it. The policy it pins
(no write from untrusted state; the interruption is recorded with an unknown count) is now stated in the stop
docstring and in backend-architecture.md section 3.

### 11.4 Verification on the corrected source

All on the final corrected source (2026-12-19), with the commands of sections 2 to 6.

| check | result |
|---|---|
| whole suite | **1 029 passed** (development environment, under coverage, 294.8 s; 2026-12-19T13:16Z) |
| fresh environment | new `py -3.11` environment, development lock with `--require-hashes --no-deps`, the two local packages editable: 78 distributions, `pip check` clean; three consecutive runs on the final source (2026-12-19T13:23Z to 13:37Z): **1 029 passed** each time (209.9 s, 212.3 s, 208.0 s). An earlier set of three runs, before the last two tests were added, passed 1 027 each time |
| runtime-only environment | as in section 2, on the final source (2026-12-19T13:37Z): exactly the 21 runtime pins and the two local packages, pip and pytest not importable, `pip check` clean, `check-config` 0, `storage-status` `absent` on an absent store, `serve` with storage enabled: `/health/live` 200, `/health/ready` 200 with `persistence` `ready` (`healthy`), `telemetry_ingestion` `ready` (`running`) and `ble_transport` `disabled`; after the kill the next `storage-status` reports `healthy` with `unclean_shutdown_detected` ("0 connections closed at recovery") |
| coverage | statements **98.74 % (5 894/5 969)**, branches **97.03 % (1 240/1 278)** (closure review: 98.61 % and 96.66 %); every critical file at least 92 % branch coverage, see the table below |
| mutation | **116/116 killed** on the final source; working tree unchanged: True (204 files hashed; the git-ignored coverage data file was absent, 205 in earlier runs); sum of mutant run times 603 s, slowest 36.0 s (M95); no invalid or timed-out mutant. Earlier runs during the corrections: 114/114 and 115/115 |
| lint, format, typing | `ruff check` no findings; `ruff format --check` 108 files formatted; `mypy src tools` (strict) no issues in 65 source files |
| security analysis | `bandit` on `src`: no findings, none suppressed; on `tools`: no findings, the same 8 `# nosec` annotations (line numbers of `mutation_check.py` moved to 973, 999, 1016 and 1046 with the added mutants; the benchmark annotation is on line 197) |
| dependency audit | `pip_audit` of `runtime.txt`, `development.txt` and `ble.txt`: no known vulnerabilities; no dependency was added or changed by the corrections |
| contracts, configuration, environment | `export-contracts --check` 0 (no contract changed); `check-config` 0; `pip check` clean |
| synthetic demonstration | run twice on the final source (2026-12-19T13:23Z): exit 0, 9 of 9 scenarios and 26 of 26 checks, every observed value identical between the two runs **and identical to the closure review's runs** |
| BLE reference client | 5 tests OK in its own environment; `pip freeze --all` digest `f68fbd57…d6da` identical before and after |
| protected files | the 341 files and the 20 earlier protected files identical to their recorded hashes; the untracked evaluation summary `89ddce2b…88b8`, not staged |
| repository | `git diff --check` clean (index and working tree); no change outside `software/backend` and `documentation/system-architecture`; no informal labels in the added text; the git index unchanged (see the delivery report) |

Critical files (target: at least 92 % branch coverage each):

| file | branches | statements | uncovered branches |
|---|---|---|---|
| `ble/gate.py` | 93.45 % (157/168) | 98.42 % | the baseline's, unchanged |
| `settings.py` | 95.83 % (23/24) | 97.78 % | unchanged |
| `ble/compatibility.py` | 96.59 % (85/88) | 98.34 % | baseline, unchanged |
| `persistence/store.py` | 97.50 % (234/240) | 99.78 % | five of the closure review (section 3) and the exit of the loop over an endless counter in `_set_aside_group`, which only `break` leaves (not reachable) |
| `gateway/service.py` | 98.00 % (98/100) | 100 % | a repeated stop request; a stale epoch at disconnect (both unchanged) |
| `domain/device_status.py` | 98.89 % (89/90) | 99.62 % | unchanged |
| `ingestion/service.py` | 99.29 % (139/140) | 99.78 % | an item arriving between the empty check and the wait (timing) |
| `sync/feed.py`, `cli_storage.py`, `services/telemetry.py` and the other critical files of section 3 | 100 % | 100 % | |

**Benchmark and soak applicability.** Both were rerun, because the corrections change the paths they measure.
They ran on the corrected source; afterwards only tests, the mutation tool, documentation and one docstring of
`ingestion/service.py` changed, so their results stand for the final source. The
benchmark drives the ingestion writer, its carry and stop, and the gateway's notification hand-off, all rewritten
(findings 3, 4 and 6). The soak's writers call `write_batch` directly, so the ingestion changes do not reach it, but
every writer's SESSION_START runs the rewritten `_unaccounted_loss` (finding 7) and every open runs the new restore
intent check (finding 2).

*Benchmark* (2026-12-19T11:20Z to 11:31Z, `--realtime-minutes 10`, nothing else running, mains power, through the
same keep-awake wrapper; the system log shows no power event during the run): **all criteria A1 to A8 met.**

| measure | accelerated run | real-time run |
|---|---|---|
| records | 9 700 of 9 700 stored, per device and type as expected; gaps 0; integrity summary all 0; loss, duplicate, conflict, retry, split, saturation and `loss_attribution_reduced` counters 0 | 480 of 480 windows stored |
| speed | 63.9 s for 480 device-minutes: **451 times real time**; 240 batches | 600.0 s |
| latency | commit p50 188 ms, p95 484 ms, max 516 ms; write per batch p95 188 ms | notification to commit p50 0.264 s, **p95 0.283 s, p99 0.290 s, max 0.303 s**; write p95 16 ms |
| queues (A6) | peaks 63 of 1 024 and 27 of 256; saturation 0, overflows 0 | peaks 3 and 5; 0 and 0 |
| memory, CPU | peak working set **86.1 MB**, growth **4.6 MB**; 33.3 s process CPU | peak 86.1 MB; **1.33 % of one core** |
| recovery | link loss: reconnection 0.95 to 1.09 s, 12 missed windows reported per device (12 produced while disconnected), 24 of 24 stored; storage outage: 120 received, 12 committed, 108 lost, 108 in loss gaps, healthy **6.05 s** after the fault cleared (interval 5 s) | |

The figures are within a few per cent of the closure review's run (448 times real time, real-time p95 0.293 s, 85.9 MB);
the corrections cost no measurable throughput or latency in this harness.

*Soak*: (2026-12-19T11:31Z to 12:42Z, seed 1, `--batches 10000 --min-kills 200`, through the keep-awake wrapper; the
demonstration, the first fresh-environment runs and the runtime-only check ran beside it during its first 21
minutes): **PASS.** 10 000 of 10 000
batches acknowledged; **247 kills** (248 writers); 4 214 s. At every writer start and at the end every acknowledged
record was present exactly once; 30 000 inference rows with 30 000 distinct sequence numbers 0..29 999; change
sequence 1..30 496 without a hole; integrity summary all zero; 247 `gateway_interrupted` gaps for 247 kills, none with
a count; no violation. With the same seed the kill schedule and every stored figure equal the closure review's soak
(section 10.3); only the duration differs (4 000 s then).

**Reproductions** (scratch scripts run with the staged source first on the import path, then with the corrected
source; the outputs are kept with the scratch evidence):

| finding | staged source | corrected source |
|---|---|---|
| 1 | two restores at the same instant: both `gateway.db.replaced-20261201T120000Z`, one file left | `replaced/20261201T120000000000Z` and `replaced/20261201T120000000000Z-2` |
| 2 | after the interruption: stale `-wal`/`-shm` beside the restored database; reopening: `key_rejected` | the repeated restore moved database, WAL and shared memory into one directory; reopened with the backup's content (1 inference window, 1 session start) |
| 3 | `stop(timeout_s=0.2)` still blocked after 3 s | returned after 0.20 s |
| 4 | 1 099 carried gap objects, `carried_loss` 1 for 1 100 lost records | 0 carried gap objects (the loss held as counts), `carried_loss` 1 100 |


### 11.5 Remaining limitations

- A restore interrupted by the loss of the disk or of the Windows profile is not covered; the intent record makes a
  process interruption recoverable, not a damaged file system.
- When the writer thread is stuck in a driver call, `stop` returns within its deadline but the thread cannot be
  ended from Python; the store is then left open for the process exit, and the next start reports the unclean stop.
  The outcome of the batch in that call is unknown and reported as such.
- Above 256 exact loss keys per device and origin the attribution is reduced (per boot, then per device); the count
  stays exact, the connection is no longer named. Evidence beyond `CARRY_LIMIT` gaps or events is kept as a count
  only.
- Overflowed notifications are dropped and recorded as a loss gap of unknown count; the stream of that connection is
  not reassembled after the overflow.
- Loss positions are given only when they are exact; when the device reported misses of its own, the positions stay
  unknown.
- After a defect ends the ingestion consumer, carried loss counts are not written (they come from state the defect
  may have damaged); the interruption is recorded with an unknown count instead.
- As for the rest of this record: Windows 11 only, synthetic data and scripted transports only, no radio or device,
  and the corrections were made and verified by the engineer (agent) who wrote the code; a human review is still
  required.


## 12. Residual regression corrections (19 Dec 2026)

A review of the section 11 corrections reproduced three boundary cases by running the corrected source in isolation.
Each was reproduced again here against the complete implementation, corrected, and covered by regression tests
that fail on the section 11 source, and by mutants. Nothing else was redesigned.

### 12.1 Findings, root causes and corrections

| case | reproduction on the section 11 source | root cause | correction |
|---|---|---|---|
| A. cancellation during batch collection (`ingestion/service.py`) | flush interval 5 s, batch limit 64: one envelope submitted, the consumer waiting for more, then cancelled. Queue empty, future pending, `stopped_cleanly` True, `_writing` True; still the same after `stop()`. With a full queue, a stop whose deadline (0.3 s) was shorter than the flush interval: both futures pending, `_writing` True | the batch was collected before the `try` that completes its futures and resets `_writing`; a cancelled consumer was not treated as an unclean stop (only a defect was); collection did not watch the stop flag, so with a full queue (no stop marker could be queued) it waited out the flush interval and spent the stop deadline | collection (`_collect`) runs inside the same `try` as the commit, so every dequeued envelope is completed whatever interrupts it, and `_writing` is reset. Each envelope is marked `writing` exactly while a write holding it is with the writer thread: an interruption then reports "may or may not be stored"; otherwise (collecting, carried evidence first, retry back-off, not yet reached after a split) "not stored". Any cancellation of the consumer makes the stop unclean (logged as `task.failed` with cause `cancelled`, or `task.cancelled_at_shutdown` when `stop` cancels it past its deadline). Collection stops waiting once a stop is requested and the batch is committed at once |
| B. mixed-thread callback scheduling (`gateway/service.py`) | capacity 8, 100 pairs of one foreign-thread and one loop-thread notification without yielding, notifications consumed between pairs: 100 pending loop callbacks | the loop-thread sink drains the hand-off synchronously to keep order, and that drain cleared `_scheduled` although the drain scheduled by the foreign thread was still pending; every later foreign notification scheduled another | `_scheduled` means "a scheduled drain has not run yet" and only that callback (`_scheduled_drain`) clears it; the synchronous `drain` leaves it set. The outstanding callback later finds the buffer empty or holding newer notifications. Order, stale rejection, overflow accounting and closed-loop handling are unchanged |
| C. first-stored-sequence loss accounting (`persistence/store.py`, `_unaccounted_loss`) | real gate and store: a stored SESSION_START (next sequence 0, or 5), no window or event stored, a reconnect with next sequence 3 (or 8), nothing reported missed: no gap | sequence accounting was skipped whenever nothing of the type was stored in the session, although a persisted SESSION_START of the same boot generation had stated the boundary | the boot evidence of the same generation (`boots.had_session`, persisted with every envelope and with the ingestion recovery batch) makes the floor a boundary even with nothing stored (a floor of zero: the device had produced none). Without it (a first observation of a boot, a connection that ended before its SESSION_START, a new boot generation) nothing is counted. Floors, missed counts, exact positions and generation isolation are unchanged |

### 12.2 Regression tests

22 tests were added (1 051 in total) and one existing assertion was made more precise: a consumer defect raised
before any write now reports the records as not stored instead of possibly stored
(`test_a_consumer_that_ended_unexpectedly_fails_everything_and_stop_is_prompt`).

| file | tests added | covers |
|---|---|---|
| `test_ingestion_shutdown.py` | 7 | an unexpected cancellation while collecting a partial batch (a producer's own cancellation left as it is), a stop deadline expiring while collecting (the consumer held there by a lost wakeup with a full queue), a full queue at stop with a flush interval longer than the deadline, cancellation while the write is with the writer (reported unknown, and it does commit), during a retry back-off, while carried evidence is written first, and after a split (one envelope unknown, the next not stored) |
| `test_gateway_callbacks.py` | 3 | 100 alternating foreign and loop-thread notifications with at most one pending drain and every notification in order, then a later foreign notification still scheduled and delivered; a foreign overflow followed by a loop-thread notification (counted once, one drain); stale foreign notifications mixed with current ones |
| `test_persistence_reconnect.py` | 12 | windows and events lost after a stored SESSION_START with nothing of the type stored, from a zero and a nonzero boundary; a first observation; device-reported misses (positions unknown); the first records lost to ingestion before anything was stored; repeated reconnects and a gateway restart; a new boot generation; a restated record; a connection that ended before its SESSION_START; a reused boot identity starting above the earlier boundary |

On the section 11 source, 19 of the 21 tests that target the cases (the 20 new behavioural tests and the made-precise
assertion) fail, each on the defect: a future left pending, a stop that took 2.0 s against a 0.5 s bound, a cancelled
consumer reported clean, records never written reported as possibly stored, two pending drains after two pairs,
and missing sequence gaps. The two that pass there are guards that must hold on both sources: a first observation
counts nothing, and a single foreign overflow followed by one loop-thread notification.

### 12.3 Mutants

Two mutants were retargeted because the corrections rewrote the lines they change, keeping their defect: M113
(the reconnection boundary ignores the floor) and M115 (an interrupted batch overwrites a future its producer
cancelled). 12 mutants were added (128 in total):

| mutant | defect |
|---|---|
| M117 | envelopes dequeued into a batch still being collected are left pending when it is interrupted |
| M118 | a cancelled consumer reports a clean stop |
| M119 | with a full queue the stop waits out the flush interval of the batch being collected |
| M120 | records whose write was with the writer are reported not stored |
| M121 | records of a write that returned an error are reported as possibly stored |
| M122 | records never handed to the writer are reported as possibly stored |
| M123 | a synchronous drain lets every later foreign notification schedule another callback |
| M124 | after the scheduled drain runs no later foreign notification is delivered |
| M125 | loss after a session start with nothing of the type stored is not counted |
| M126 | the record at sequence zero is taken as accounted for |
| M127 | an earlier boot generation's boundary is applied to a reused boot identity |
| M128 | a connection that ended before its session start is taken as a boundary |

### 12.4 Verification on the corrected source

All on the final corrected source (2026-12-19), with the commands of sections 2 to 6. No source file changed after
the full suite run under coverage. Since then only the test record and this section changed.

| check | result |
|---|---|
| whole suite | **1 051 passed** (development environment, under coverage, 292.3 s; 2026-12-19T16:04Z) |
| fresh environment | new `py -3.11` environment, development lock with `--require-hashes --no-deps`, the two local packages editable: 78 distributions, `pip check` clean; three consecutive runs (2026-12-19T17:51Z to 18:04Z): **1 051 passed** each time (232.7 s, 223.6 s, 234.9 s) |
| repeated runs of the affected files | `test_ingestion_shutdown.py`, `test_gateway_callbacks.py` and `test_persistence_reconnect.py` together, 20 consecutive runs (2026-12-19T18:04Z to 18:10Z): 60 passed every time (12.2 s to 16.3 s) |
| runtime-only environment | as in section 2 (2026-12-19T18:11Z): exactly the 21 runtime pins and the two local packages, pip and pytest not importable, `pip check` clean, `check-config` 0, `storage-status` `absent` on an absent store, `serve` with storage enabled: `/health/live` 200, `/health/ready` 200 with `persistence` `ready` (`healthy`), `telemetry_ingestion` `ready` (`running`) and `ble_transport` `disabled`; after the kill the next `storage-status` reports `healthy` with `unclean_shutdown_detected` ("0 connections closed at recovery"). The wheel build directories this check creates were removed afterwards |
| coverage | statements **98.75 % (5 915/5 990)**, branches **97.05 % (1 250/1 288)** (section 11: 98.74 % and 97.03 %); every critical file at least 92 % branch coverage, see the table below |
| mutation | **128/128 killed** (2026-12-19T16:10Z to 16:21Z); working tree unchanged: True (205 files hashed); sum of mutant run times 673 s, slowest 36.4 s (M95); no invalid or timed-out mutant. Before the full run, the 14 new and retargeted mutants were run on their own: 14/14 killed |
| lint, format, typing | `ruff check` no findings; `ruff format --check src tests tools` 108 files formatted; `mypy src tools` (strict) no issues in 65 source files |
| security analysis | `bandit` on `src`: no findings, none suppressed; on `tools`: no findings, the same 8 `# nosec` annotations (the added mutants moved the `mutation_check.py` annotations to lines 29, 1076, 1102, 1119 and 1149; the benchmark annotation is on line 197) |
| dependency audit | `pip_audit` of `runtime.txt`, `development.txt` and `ble.txt`: no known vulnerabilities; no dependency was added or changed |
| contracts, configuration, environment | `export-contracts --check` 0 (no contract changed); `check-config` 0; `pip check` clean |
| synthetic demonstration | run twice (2026-12-19T18:10Z): exit 0, 9 of 9 scenarios and 26 of 26 checks, every observed value identical between the two runs and identical to the section 11 runs |
| BLE reference client | 5 tests OK in its own environment; `pip freeze --all` digest `f68fbd57…d6da` identical before and after |
| protected files | the 341 files and the 20 earlier protected files identical to their recorded hashes; the untracked evaluation summary `89ddce2b…88b8`, not staged |
| repository | `git diff --check` clean (index and working tree); no change outside `software/backend` and `documentation/system-architecture`; no informal labels in the added text; the git index unchanged (see the delivery report) |

Critical files (target: at least 92 % branch coverage each):

| file | branches | statements | uncovered branches |
|---|---|---|---|
| `ble/gate.py` | 93.45 % (157/168) | 98.42 % | the baseline's, unchanged |
| `settings.py` | 95.83 % (23/24) | 97.78 % | unchanged |
| `ble/compatibility.py` | 96.59 % (85/88) | 98.34 % | baseline, unchanged |
| `persistence/store.py` | 97.52 % (236/242) | 99.78 % | the six of section 11, unchanged; both new branches of `_unaccounted_loss` are covered |
| `gateway/service.py` | 98.00 % (98/100) | 100 % | a repeated stop request; a stale epoch at disconnect (both unchanged) |
| `domain/device_status.py` | 98.89 % (89/90) | 99.62 % | unchanged |
| `ingestion/service.py` | 99.32 % (147/148) | 99.78 % | an item arriving between the empty check and the wait (timing; unchanged). All eight new branches are covered |
| `sync/feed.py`, `cli_storage.py`, `services/telemetry.py` and the other critical files of section 3 | 100 % | 100 % | |

**Reproductions.** The script ran with the section 11 source first on the import path, then with the corrected
source. Its outputs are kept with the scratch evidence.

| case | section 11 source | corrected source |
|---|---|---|
| A, cancelled while collecting | future pending, `stopped_cleanly` True, `_writing` True, also after `stop()` | future failed "not stored", stop unclean, `_writing` False |
| A, stop deadline while collecting (full queue) | stop returned after 0.31 s, both futures pending, `_writing` True | the partial batch committed at once (0.05 s), clean stop |
| B, 100 mixed pairs | 100 pending loop callbacks | at most 1 |
| C, SESSION_START at 0 (or 5), reconnect at 3 (or 8) | no gap | gap of 3 at positions 0..2 (or 5..7) |

**Benchmark and soak applicability.** Both were rerun because the corrections change paths they measure. The
benchmark drives the ingestion consumer's batch collection, commit and stop (case A) through the gateway (case B's
hand-off, on its loop-thread path). Every soak writer's SESSION_START runs `_unaccounted_loss` (case C). The soak's
writers call `write_batch` directly, so cases A and B do not reach it. Both runs used the final source.

*Benchmark* (2026-12-19T16:28Z to 16:40Z, `--realtime-minutes 10`, nothing else running, mains power, through the
same keep-awake wrapper): **all criteria A1 to A8 met.**

| measure | accelerated run | real-time run |
|---|---|---|
| records | 9 700 of 9 700 stored, per device and type as expected; gaps 0; integrity summary all 0; loss, duplicate, conflict, retry, split, saturation and `loss_attribution_reduced` counters 0 | 481 of 481 windows stored |
| speed | 65.4 s for 480 device-minutes: **440 times real time** | 601.3 s |
| latency | commit p95 485 ms, max 594 ms; write per batch p99 234 ms | notification to commit p50 0.266 s, **p95 0.295 s, p99 0.305 s, max 0.794 s**; enqueue to commit max 313 ms; write p95 31 ms |
| memory, CPU | peak working set **86.9 MB**, growth **4.5 MB**; 34.8 s process CPU | peak 87.0 MB; **1.47 % of one core** |
| recovery | link loss: reconnection 0.95 to 1.07 s, 12 missed windows reported per device, all stored; storage outage: 120 received, 12 committed, 108 lost, 108 in loss gaps, healthy **6.03 s** after the fault cleared (interval 5 s); queue peak 80 of 1 024 | |

Throughput and memory are within 2.5 % of the section 11 run (451 times, 86.1 MB).

The real-time maximum of 0.794 s is a single sample, against 0.303 s before and a 2.0 s limit. Ingestion's own enqueue-to-commit maximum in the
same run was 313 ms, so the delay arose before the record reached the ingestion queue or after its commit, on the
event loop. The real-time phase delivers every notification on the loop thread, so the case B change, which concerns
foreign-thread delivery, is not on that path. A repeat of the whole benchmark (2026-12-19T18:13Z to 18:25Z, alone)
met A1 to A8 with a real-time p95 of 0.295 s and a maximum of **0.318 s** (480 of 480 windows), so the outlier did not
recur. That run's accelerated phase gave 417 times real time. To separate host variation from a cost of the
corrections, the accelerated and recovery phases (`--realtime-minutes 0`) then ran six times, alternating between the
section 11 source (put first on the import path) and the corrected source (2026-12-19T18:25Z to 18:34Z). Results:
section 11 source 424, 433 and 420 times real time (mean 426); corrected source 430, 438 and 430 (mean 433). All six
runs stored 9 700 of 9 700 records and met their criteria. The corrections cost no measurable throughput; the spread
between whole runs (417 to 451 times) is host variation.

*Soak* (2026-12-19T16:40Z to 17:50Z, seed 1, `--batches 10000 --min-kills 200`, alone, through the keep-awake
wrapper): **PASS.** 10 000 of 10 000 batches acknowledged; **247 kills** (248 writers); 4 188 s. At every writer start
and at the end, every acknowledged record was present exactly once. 30 000 inference rows with 30 000 distinct
sequence numbers 0..29 999. Change sequence 1..30 496 without a hole. Integrity summary all zero. 247
`gateway_interrupted` gaps for 247 kills, none with a count. No violation. With the same seed, the kill schedule and
every stored figure equal the section 11 soak. Only the duration differs (4 214 s then). In this workload every
writer after the first starts a session with records already stored, so the new boundary rule changes no figure, as
expected.

### 12.5 Remaining limitations

- A cancellation cannot recall a write that is already with the writer thread: its records are reported as possibly
  stored, and a re-delivery is idempotent. Records reported as not stored were never handed to the writer; like
  envelopes still queued at a stop, they are not recorded as an ingestion loss, and the next SESSION_START of the
  boot measures them if they had sequence numbers.
- Whether a write that returned an error committed nothing rests on SQLite's transaction rollback, as before.
- A boundary needs persisted boot evidence of the same generation. A boot first seen through a connection that ended
  before its SESSION_START, or whose boot evidence was lost with an unclean stop before any commit, has none, and
  what was sent before the next SESSION_START is then not counted (it stays covered by `gateway_interrupted` where
  a connection was open).
- As for the rest of this record: Windows 11 only, synthetic data and scripted transports only, no radio or device,
  and the corrections were made and verified by the engineer (agent) who wrote the code; a human review is still
  required.
