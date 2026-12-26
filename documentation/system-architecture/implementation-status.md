# AURALIS implementation status (as of 2026-12-23)

AURALIS detects **stress-like physiological patterns** learned from a laboratory stressor (WESAD, TSST). It does not
detect panic attacks or anxiety disorders, its score is not a probability, and it is not a medical device.

## Status levels
| level | meaning |
|---|---|
| **Physically validated** | measured on the physical device against a reference, with a recorded method |
| **Observed on hardware** | seen on a developer bench; not a validation, not study data |
| **Host-verified** | runs and is checked on a PC; says nothing about behaviour on the device |
| **Implemented, not run** | code or design exists; never executed on the target |
| **Planned** | no implementation in this repository |

**Nothing in AURALIS is physically validated today.**

## Machine learning
| item | status | evidence |
|---|---|---|
| Model D (3-feature logistic regression, 30 s window) | Host-verified on WESAD (leave-one-subject-out; optimistic, see limitations) | `software/ml-models/wesad_edge_model/README.md` |
| JSON scorer, sklearn pipeline and C header agreement | Host-verified, reproducible from a clean checkout on synthetic inputs | `tests/test_synthetic_parity.py` |
| C streaming front end vs Python reference | Host-verified on synthetic signals (gcc, 2026-11-12; MSVC, 2026-12-05) and on all 15 WESAD subjects (2026-12-06) | same; `embedded-signal-quality-pipeline.md` section 9 |
| Research robustness and confounding analyses | Results published; implementation now included | `software/ml-models/wesad_baseline/out/`, `NOTES.md` |
| Quantised (INT8) model | Not applicable to the current model: 7 float parameters | `NOTES.md` |

## Firmware and hardware
| item | status | notes |
|---|---|---|
| Bench parts identification and I2C bus (v0.2) | Observed on hardware (2026-11-12) | MAX30100, MPU6500; `NOTES.md` "Bench hardware check" |
| Firmware v0.3 front end (ADS1115 EDA, NTC), merged into `main` 2026-12-06 | Conversions host-verified; ADS1115 circuit not built | `eda-front-end-v03-integration.md` |
| **Embedded signal-quality and inference-safety pipeline** (own MAX30100 driver, sample-clock estimation, EDA frame checks, window gating, calibration rules, alert policy) | Host-verified (synthetic unit and mutation checks; WESAD replay parity); ESP32 build compiles without warnings; **not run on the ESP32** | `embedded-signal-quality-pipeline.md`; branch `feature/embedded-signal-quality-pipeline` |
| Signal-quality gate on the device | Host-verified: the `src/predict.py` rules, the flat/railed check (G1) and acquisition-integrity checks. The periodicity checks (G2/G3) are deliberately absent | same, section 5 |
| **ESP32 deployment and benchmarking infrastructure** (reproducible normal and diagnostic builds with a manifest; on-device parity harness; latency benchmarks; sensor, fault and soak diagnostics; evidence parser; telemetry contract v1) | Host-verified (2026-12-07); both builds compile without warnings for both boards; **not run on any board** | `esp32-deployment-and-validation.md`; device steps: `../setup-guides/esp32-hardware-validation-guide.md` |
| **Seeed Studio XIAO ESP32-C3 as the primary target** (perfboard prototype; pinned FQBN, board profiles in `board_config.h`, RISC-V cycle-counter timing with a run-time check, USB CDC serial handling) | **Compile-verified only** (2026-12-07): normal and diagnostic builds, 0 warnings, byte-identical clean builds. Nothing has run on the ESP32-C3 | perfboard wiring **not confirmed**: compile-test I2C pins GPIO6/7, actuator disabled |
| **Perfboard P4 as built** (`xiao_esp32c3_p4_as_built`, the assembled board per the firmware hand-over of 14 Dec 2026: the P4 circuit with I²C on GPIO5/10, status LED on GPIO2, GPIO6/7/21 unusable, no battery divider (`battery_state not_fitted`, fail closed: monitoring, normal-build excitation and the motor permanently inhibited), no finger EDA; BLE protocol 1.3 code 5; firmware 0.7.0) | **Host-tested and compile-verified only** (2026-12-14); nothing flashed or measured. The as-designed P4 profile (`xiao_esp32c3_p4`, code 4) and P1 are retired and refused at build time and at gateway admission. Blockers: monitoring needs a fitted battery divider (P4-10), motor operation (C11), charging the cell (P4-03) | `perfboard-p4-as-built-hardware-reconciliation.md`; `perfboard-p4-hardware-integration.md` (circuit); `perfboard-p4-assembly-manual-correction-register.md`; `test-evidence/perfboard-p4-as-built-reconciliation-test-record.md` |
| Generic ESP32 DevKit (legacy breadboard) | Compile-verified only; kept for comparison builds | breadboard schematic v0.3 pins (21 / 22 / 25) |
| Inference latency, stack, heap and loop timing on the ESP32-C3 (and ESP32) | Not measured; the diagnostic firmware measures them. On the C3 float32 runs in software (no FPU) | compile-time figures (2026-12-07, digest `68069868`): XIAO normal 321,556 B flash / 55,944 B static RAM, diagnostic 378,090 B / 103,328 B; DevKit normal 334,360 / 64,344 B, diagnostic 382,216 / 111,896 B |
| Haptic alert (ERM motor, MOSFET) | Planned; schematic only | breadboard: LED on GPIO25, driven only with `AURALIS_DEVKIT_ACTUATOR_CONFIRMED=1` (no GPIO25 on the ESP32-C3); XIAO: no actuator pin configured until its wiring and driver are confirmed |
| Event button, battery sense, charger | Planned; schematic and BOM only | |
| Bluetooth Low Energy link | Planned (not linked); per-window telemetry contract v1 defined and validated on synthetic fixtures. On the C3 it would share the single core and 400 KB SRAM: size and timing effect to be measured | `telemetry/telemetry-contract-v1.md` |
| Calibration storage across power cycles | Planned | |
| Reliability layer: state machine, calibration lifecycle, progress watchdog (task-watchdog user), reset latch, alert manager, actuator fail-safe with hardware off-timer, bounded sensor recovery, `device_status` record | **Host-verified and compile-verified only** (2026-12-07): 197 C checks (incl. PPG acquisition integrity, `ppg_integrity.h`), 43/43 mutants, full tier 273/273; bench procedures R1-R8 NOT RUN. Actuator disabled by default on both boards | `embedded-reliability-and-alert-management.md`; `esp32-deployment-and-validation.md` section 8.2 |
| Endurance test (120 min bench soak) | Implemented, not run | diagnostic firmware command `s 120` |
| Backend gateway foundation (BLE session compatibility gate, canonical domain contracts, configuration, lifecycle, health endpoints, versioned API and real-time contracts) | **Host-verified only** (2026-12-12): automated tests on synthetic data and golden vectors, mutation check; serves health endpoints only, on loopback only (network exposure is refused in code); no device connection, storage or application endpoint | `software/backend/README.md`; `backend-architecture.md`; `test-evidence/backend-foundation-test-record.md` |
| Backend gateway service, telemetry ingestion, encrypted storage (SQLCipher with DPAPI-protected keys, migrations, backups, key rotation, retention, restore) and internal change feed | **Host-verified only, operational-internal** (2026-12-18; closure review and source-review corrections 2026-12-19): automated tests, crash injection (including a random-kill soak over 10 000 batches), property and mutation checks, synthetic end-to-end demonstration and a synthetic ingestion benchmark, on Windows only. No endpoint serves telemetry or the feed; storage is off by default; **physical discovery, pairing, connection and collection are refused in code**, so nothing has run against a radio or a device, and no participant data has been stored | `software/backend/README.md`; `backend-architecture.md` section 6; `test-evidence/gateway-persistence-test-record.md` |
| Backend application authentication and authorisation (local enrolment with a console code, opaque short-lived scoped credentials stored as digests, strict refresh rotation with reuse detection, revocation, deny-by-default operation-permission matrix, browser CSRF and cookie protections, rate limits, WebSocket ticket admission; eight authentication operations served; corrected after an independent review: pending revocations when the store fails, restore invalidation, origin-bound logout, drained shutdown, reuse detection over the whole family life; then overlapping pending revocations kept protected across a restart and the stored state of ended families bounded) | **Host-verified only** (2026-12-20): automated tests on synthetic clients, mutation check, performance and telemetry-interference benchmark; not adversarially verified, not network-exposed (loopback only); no data operation is served yet | `test-evidence/authentication-authorization-test-record.md`, `frontend-authentication-integration.md` |
| Backend device management and live telemetry API (13 operations: feature availability, discovery and scans, registration with idempotency, device list with cursors, detail, display name, revocation, connection requests, health, capabilities, compatibility, live snapshot; object-level and data-origin authorisation; schema revision `0003_device_management`) | **Host-verified only** (2026-12-21): automated tests, mutation check and benchmarks over a **simulated transport** injected in code; the production configuration has no BLE transport (physical discovery and connection are refused), so no device has been discovered, registered or connected over a radio. On the as-built P4 perfboard the battery value is always null (no divider). Corrected after an independent source review (2026-12-22): freshness from the transport receipt instant, coherent live and health views, device trust reset after a restore (reauthorisation by registering again), tracked gateway withdrawal and shutdown, replay wording, owned writes on cancellation; the owner-approved response-only `reauthorisation_required` field on `RegisteredDevice` and `DiscoveredCandidate` (derived from the restore mark, false when revoked). 29 application operations, the real-time stream and the simulator remained planned at that point | `test-evidence/device-management-telemetry-api-test-record.md`, `frontend-device-integration.md`, `application-api-contract.md` section 1.2 |
| Backend session history, historical telemetry and annotation API (8 operations: session list and detail with coverage, inference windows, device status, events, gaps, annotations with idempotent creation; object-level and data-origin authorisation; schema revision `0004_session_history`) | **Host-verified only** (2026-12-23): automated tests, mutation check, benchmark and loopback demonstration on **synthetic data**; no record of a physical device or a participant exists. Annotations cannot be changed or deleted singly, are limited to 1 000 per session and 64 MiB (charged) in all, and are not in the change log. 21 application operations (analytics, synchronisation, consent, export, deletion, preferences, notifications, simulator) and the real-time stream remain planned | `test-evidence/session-history-annotations-api-test-record.md`, `frontend-session-integration.md`, `application-api-contract.md` section 1.3 |
| Uniform query validation of the 29 served operations; accounting of cancelled reads in the device service | **Host-verified only** (2026-12-24): automated tests, mutation check and benchmarks on **synthetic data**. No operation was added or changed otherwise: 29 served, 21 planned | `test-evidence/api-consistency-device-reader-lifecycle-test-record.md`, `application-api-contract.md` section 2.2 |
| Backend session analytics and trends API (2 operations: session summary with coverage, share of valid windows, at most 20,000 alert episodes, withheld reasons; hourly and daily trends of one data origin; schema revision `0005_session_analytics`: windows by the hour and two indexes) | **Host-verified only** (2026-12-25): automated tests with an independent calculation, mutation check and benchmarks on **synthetic data** with a **synthetic consent**. Refused with `consent_required` until the user has consented to analytics, which was not possible before the next row | `test-evidence/session-analytics-trends-test-record.md`, `frontend-analytics-integration.md`, `application-api-contract.md` section 1.4 |
| Backend consent, privacy and retention API (5 operations: list, grant and withdraw the consents of the local user, privacy summary, retention settings; enforced in the transaction that records, before connections, notes and analytics, and by an hourly retention job; schema revision `0006_consent_privacy`) | **Host-verified only** (2026-12-25): automated tests, mutation check, benchmarks and loopback demonstration on **synthetic data** and a **synthetic user**. The wording of the notices is a draft that nobody has approved; consent in the application is not the consent of a research participant. A grant never survives a restore. Corrected after an independent source review (2026-12-26): the consent is taken when an operation is admitted, and a withdrawal that the database does not take is kept in a file beside it; if that cannot be written either, it is lost when the process ends, which is reported. The file is believed only if it is exactly what the backend writes; otherwise every consent is asked again. A client never repeats a decision by itself (frontend guide, section 7). `logs_days` is stored but has nothing to act on, because the backend writes no log files. 36 application operations served, 14 (synchronisation, export, deletion, preferences, notifications, simulator) and the real-time stream planned | `test-evidence/consent-privacy-retention-test-record.md`, `frontend-privacy-consent-integration.md`, `application-api-contract.md` section 1.5 |
| Dashboard, mobile application | Planned (placeholder folders); API contract and integration matrix defined | `frontend-api-integration-matrix.md` |
| Custom PCB | Planned | schematic script and BOM exist; no KiCad capture |

## Sensor roadmap
- **Breadboard and perfboard prototypes:** MAX30100 PPG (implemented), MPU6500 or MPU6050 motion sensor (GY-521 module; identity-checked driver), ADS1115 EDA front end,
  10 kOhm NTC skin temperature on the ADS1115.
- **Planned custom PCB:** MAX30102 PPG. No MAX30102 driver exists; the PPG front end accepts any FIFO sensor through
  its configuration, but a sensor change needs renewed sampling, signal-quality, feature-parity and physical
  validation.

## Open engineering gaps
- **Resolved on the pipeline branch (host-verified only):** a missing heart rate no longer falls back to the training
  median (the window is withheld); contact is checked over every sample of the window and the filter settle time;
  invalid EDA never enters the filters; windows with too few valid observations are not scored.
- Motion is not a model input. With the shipped weights a heart rate of about 101 bpm alone crosses the window alert
  threshold (zero EDA activity), so exercise is expected to cause alerts. The pipeline does not prevent this.
- The gated deployment withholds windows that the WESAD evaluation scored. On the stored leave-one-subject-out
  predictions (`embedded-signal-quality-pipeline.md` section 9.7; retrospective, host-computed) it lowers per-subject
  sensitivity (paired mean difference -0.052, 95 % CI [-0.093, -0.018]; 11 of 15 subjects worse, none better), loses 1
  of 15 stress episodes, splits alerts into more events and leaves the false-alarm rate essentially unchanged. Whether
  that cost is acceptable on the fingertip prototype is unknown.
- Fixed on the deployment branch (host-verified only): after a loop stall the sketch pushed missed EDA periods with
  timestamps earlier than the tick already processed, and windows closed by them did not update the alert output.
- Unvalidated configuration and design values: the PPG contact level, the PPG polarity on the prototype, the EDA
  conversion and zero step, the 60 s warm-up, the recalibration policy and the alert persistence and suspension.

## Unresolved hardware questions
- **Device-run record.** `NOTES.md` records developer bench runs of the v0.2 firmware on 2026-11-12 (plausible resting
  heart rate; 8-14 EDA responses per window at rest from GSR noise). Nothing from v0.3 or the pipeline branch has run on
  the ESP32 or the ESP32-C3. Neither record is a validation.
- Physical state of the v0.3 build and the XIAO ESP32-C3 perfboard wiring: I2C GPIOs, INT lines, actuator and its
  driver (the hardware is held by a teammate; checklist in the hardware validation guide, stage A).
- Whether the haptic driver is assembled.
- Delivered MAX30100 sample rate (the data sheet gives no accuracy figure).
- Thermistor B value and temperature offset (not stated by the seller; needs a reference thermometer).

## Study data
No human recordings, including prototype recordings, may be used as study data before institutional ethics (IEC)
approval. No domain-shift claim (fingertip and finger sites against WESAD wrist data) can be tested before then.
