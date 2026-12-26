# Backend data contracts: canonical domain model, provenance and time

| item | value |
|---|---|
| code | `software/backend/src/auralis_backend/domain/` (Pydantic v2; `extra="forbid"`, immutable, no NaN/Infinity) |
| machine-readable | `software/backend/contracts/schemas/*.schema.json` (JSON Schema 2020-12, generated; `export-contracts --check` fails on drift) |
| upstream contracts | [telemetry/telemetry-contract-v1.md](telemetry/telemetry-contract-v1.md), `telemetry/telemetry-v1.schema.json`, `telemetry/device-status-v1.schema.json` (unchanged) |
| equivalence | the domain models and the firmware's reference validator (`firmware/esp32/tools/telemetry_contract.py`) reach the same verdict on every fixture and on property-generated mutations, in both directions (`tests/test_domain_contracts.py`, `tests/test_status_hardware_rules.py`) |

## 1. Rules that every contract follows

1. **Null means unavailable.** A value that the device did not report, could not compute or withheld is `null`.
   It is never replaced by 0, a default or the last value. Counts of things that did happen (`windows_valid`)
   are integers.
2. **A withheld window is not a negative result.** `decision.window_alert` and `decision.smoothed_alert` are null
   unless `inference.state = valid`. A record that carries a decision on a withheld window is refused (mutant M25).
   Analytics count withheld windows separately and never as "no stress".
3. **The score is an uncalibrated logit.** `score.kind` is the constant `uncalibrated_logit`, and the only
   threshold accepted is the frozen operating point OP1 (`0.06438760147309143`, compared as float32; mutant M24).
   No field converts it to a probability or percentage.
4. **No invented measurement.** There is no field for heart-rate variability, SpO2, raw PPG, finger EDA,
   motion-derived stress, calibrated temperature or battery percentage. `raw_ppg_stream` and `finger_eda` are
   never surfaced, even when declared ([ble-session-compatibility.md](ble-session-compatibility.md) section 4.3).
5. **Origin is explicit.** Every stored record carries `origin` ∈ {`device_live`, `device_synthetic`,
   `simulated`}. The three are stored, queried, exported and displayed separately.
6. **Kinds of value are kept apart** (`ValueKind`): measured, estimated, derived, model output, device state,
   counter, transport, gateway-derived, application, uncalibrated diagnostic. *Unavailable* is null, *invalid* is a
   refused record or a withheld window with its reasons, and *stale* is a delivery-time `Freshness` (section 6).

## 2. Contract catalogue

| category (specification) | model(s) | file | status |
|---|---|---|---|
| device identity | `DeviceInfo`, `RegisteredDevice` | `identity.py` | implemented |
| device capabilities | `DeviceInfo.capabilities`, `CompatibilityReport.capability_support` | `identity.py`, `sessions.py` | implemented |
| device health | `DeviceHealth` | `application.py` | planned API model |
| connection state | `ConnectionState`, `CompatibilityReport` | `sessions.py` | implemented |
| firmware and protocol versions | `DeviceInfo` (`fw_*`, `protocol_*`, `source_digest32`) | `identity.py` | implemented |
| boot identity | `DeviceInfo.boot_id`, `RecordProvenance.boot_id`, `BootTransition` | `identity.py`, `sessions.py` | implemented |
| recording session identity | `RecordingSession` (one device boot) | `application.py` | implemented (served 23 Dec 2026) |
| physiological telemetry and inference | `InferenceWindow` (+ `InferenceWindowRecord`) | `telemetry.py`, `records.py` | implemented |
| signal-quality state | `InferenceWindow.signal`, `.inference.reasons`; `DeviceStatus.sensors` | `telemetry.py`, `device_status.py` | implemented |
| calibration state | `InferenceWindow.calibration`; `DeviceStatus.calibration`; calibration events | `telemetry.py`, `device_status.py`, `events.py` | implemented |
| reliability events | `DeviceEvent` (8 payload kinds) | `events.py` | implemented |
| user-generated events | `ButtonMarker` (device button); `UserAnnotation` (application) | `events.py` | implemented (annotations served 23 Dec 2026) |
| alert state | `InferenceWindow.alert`, `DeviceStatus.alert`, `AlertStateChanged`, `AlertEpisode` | several | implemented |
| battery and power | `DeviceStatus.hardware.power`; `DeviceHealth.battery_mv_uncalibrated` | `device_status.py`, `application.py` | implemented / planned |
| synchronisation state | `SyncState`, `SyncCursor` | `application.py`, `sessions.py` | planned API model |
| data gaps | `DataGap`, `GapKind` | `sessions.py` | implemented |
| provenance | `RecordProvenance`, `DataOrigin` | `sessions.py`, `common.py` | implemented |
| consent and privacy preferences | `ConsentRecord`, `RetentionSettings`, `PrivacySummary`; request `ConsentChange` | `application.py`, `contracts/privacy_models.py`; the notices in `notices.py` | implemented (served 25 Dec 2026) |
| notification preferences | `NotificationPreferences`, `Preferences`, `AppNotification` | `application.py` | planned API model |
| export metadata | `ExportJob` | `application.py` | planned API model |
| link diagnostics, session start, command response | `LinkDiagnostics`, `BleSessionStart`, `CommandResponse` | `sessions.py`, `records.py` | implemented |

"Planned API model" means that the model, its schema and its examples exist and are tested, but no service
produces it yet.

**Device trust after a restore (amended 22 Dec 2026).** `RegisteredDevice` and `DiscoveredCandidate`
(`contracts/device_models.py`) carry the required Boolean `reauthorisation_required`. It is a response-only, derived
value, never a stored field of its own: it is true when the registration carries the restore mark (the registry
column `reauthorisation_required_at`) and is not revoked, and false otherwise, including for every revoked
registration (`revoked` stays authoritative) and every unregistered candidate. A candidate reports it only for a
registration the caller may access. Both schemas keep `additionalProperties: false`; the request models
(`DeviceRegistration`, `DeviceUpdate`) do not declare it and refuse it as an unknown field. It is a presentation hint:
it implies no pairing, authenticated identity or compatibility, and eligibility to connect is enforced separately
(application-api-contract.md section 1.2).

## 3. Field catalogue: identity and inference

Column key. **Src**: `D` device-reported, `G` gateway-derived, `A` application, `S` origin may be synthetic or
simulated. **Avail**: protocol versions and hardware where the field exists. All device-reported fields come from
the reference client's decode of the wire message (canonical source: [ble-communication-protocol.md](ble-communication-protocol.md)
section 5.3 and the telemetry schema).

### 3.1 `DeviceInfo` (DEVICE_INFO, once per connection and session)

| field | type, range | null | meaning and validation | src | avail |
|---|---|---|---|---|---|
| `protocol_major`, `protocol_minor` | int 0-255 | no | declared version; must equal the message header | D | 1.0, 1.1, 1.2, 1.3 |
| `board` | enum `esp32_devkit`, `xiao_esp32c3`, `xiao_esp32c3_revc`, `xiao_esp32c3_p1`, `xiao_esp32c3_p4`, `xiao_esp32c3_p4_as_built` | no | board code; the as-built P4 perfboard (code 5) only from 1.3; codes 2 (Rev C provisional), 3 (P1) and 4 (P4 as designed) retired: decodable, refused at admission | D | `xiao_esp32c3_p1` from 1.1, `xiao_esp32c3_p4` from 1.2, `xiao_esp32c3_p4_as_built` from 1.3 |
| `hw_revision` | enum `breadboard_v0.3`, `generic`, `rev_c`, `perfboard_p1`, `perfboard_p4`, `perfboard_p4_as_built` | no | must form a valid pair with `board` for the declared minor | D | `perfboard_p1` from 1.1, `perfboard_p4` from 1.2, `perfboard_p4_as_built` from 1.3 |
| `pin_profile` | string ≤ 40 | no | build-time pin profile; warning unless a confirmed-wiring profile | D | all |
| `fw_name` | string ≤ 24 | no | must be `auralis_model_d` | D | all |
| `fw_version` | string ≤ 16 | no | free text; **never** used to infer capabilities | D | all |
| `source_digest32` | 8 hex | no | first 32 bits of the firmware source SHA-256; `00000000` = not built by the build tool | D | all |
| `model_config`, `feature_spec`, `model_digest` | ≤ 4, ≤ 16, 8 hex | no | must be `D`, `stepc-1`, `f52d357a` (frozen Model D) | D | all |
| `window_s`, `step_s`, `calibration_duration_s` | int | no | must be 30, 5, 300 | D | all |
| `capabilities`, `capabilities_raw` | names; u32 | no | 17 defined bits; undefined bits refused under a known minor | D | all |
| `security_level` | enum `lesc_just_works_bonded`, `lesc_mitm_bonded` | no | declared, not verifiable by the gateway | D | all |
| `max_message`, `max_fragments` | u16, u8 | no | must not exceed 320 B / 20 | D | all |
| `status_period_s`, `diag_period_s` | u8 | no | device reporting periods (used for freshness limits) | D | all |
| `build`, `diagnostic_flag` | `normal`/`diagnostic`; bool | no | must agree with the DIAG_BUILD header flag | D | all |
| `synthetic_flag` | bool | no | SYNTHETIC header flag; decides origin | D, S | all |
| `boot_id` | 8 hex | no | random per power-on; identity of a boot | D | all |
| `reset_reason` | `[a-z_]+` | no | why the device last reset | D | all |

### 3.2 `InferenceWindow` (INFERENCE, every 5 s while running)

| field | type, unit, range | null | meaning and validation | src | avail |
|---|---|---|---|---|---|
| `device_seq` | u32 | no | inference record counter since boot; record identity within a boot | D | all |
| `window_index` | u32 | no | window counter since power-on | D | all |
| `window_end_device_ms` | u32 ms since boot | no | window end on the device clock; wraps after 49.7 days | D | all |
| `phase` | `wait_signal`, `warmup`, `calibrating`, `running` | no | pipeline phase | D | all |
| `calibration.state` | `none`, `in_progress`, `valid`, `rejected` | no | per-window calibration state | D | all |
| `calibration.flags`, `.flags_raw` | names; u32 | no | names must equal the bits of `flags_raw` | D | all |
| `inference.state` | `not_ready`, `withheld`, `valid` | no | window validity | D | all |
| `inference.reasons`, `.reasons_raw` | names (18 defined); u32 | no | why not valid; empty exactly when valid | D | all |
| `features.hr_mean_bpm` | float, beats/min | yes | mean heart rate **estimated** by the device from PPG; null when not computable (never the training median) | D (estimated) | all |
| `features.eda_slope_rel` | float, dimensionless | yes | EDA slope over the window divided by the calibration sigma | D (derived) | all |
| `features.scr_count_rel` | float (count) | yes | phasic EDA peaks with prominence ≥ calibration sigma | D (derived) | all |
| `score.kind` | const `uncalibrated_logit` | no | not a probability, not a clinical score | D | all |
| `score.logit` | float | yes | Model D logit; null unless valid | D (model output) | all |
| `score.threshold` | float32 | no | must equal OP1 | D | all |
| `decision.window_alert` | bool | yes | logit ≥ threshold; null unless valid | D (model output) | all |
| `decision.smoothed_alert` | bool | yes | 4-of-5 smoothing; null unless valid | D (model output) | all |
| `alert.state` | `none`, `active`, `suspended_signal_loss` | no | frozen alert policy state | D | all |
| `alert.actuator_requested` | bool | no | the policy's request before the reliability layer, **not** the actuator command | D | all |
| `signal.ppg_quality` | float | yes | training PPG quality statistic | D (derived) | all |
| `signal.ppg_beats` | int ≥ 0 | yes | detected beats in the window | D | all |
| `signal.ppg_rate_hz` | float Hz | yes | measured PPG sample rate | D (measured) | all |
| `signal.eda_mean_us`, `.eda_range_us` | float µS | yes | raw EDA conductance mean and range | D (measured) | all |
| `signal.motion_sd_g` | float g | yes | SD of acceleration magnitude; **diagnostic only, never gates**; null without an IMU | D (uncalibrated diagnostic) | IMU present |
| `health.*` (11 counters) | u32 | no | cumulative pipeline counters (windows by state, invalid samples, filter resets, calibration attempts, alerts) | D (counter) | all |

Cross-field rules (from the reference validator) include the following. `logit`, `window_alert` and
`smoothed_alert` are null exactly when the state is not valid. `reasons` is empty exactly when the state is valid.
The names equal their raw bits. Counter totals are consistent.

### 3.3 `DeviceStatus` (DEVICE_STATUS, every `status_period_s`)

The object is large (about 120 fields). Its canonical field list with descriptions is the generated
`DeviceStatus.schema.json` together with `telemetry/device-status-v1.schema.json`. By group:

| group | content | kind | rules the domain enforces (selection) |
|---|---|---|---|
| `build`, `window_index` | build class, current window (null before the first) | device state | diagnostic build ⇒ `diagnostic_build` inhibit |
| `reliability` | state (`startup` … `latched_fault`), faults and raw bits, transition counters | device state, counter | names = bits; `latched_fault` ⇔ `reset.latched` ⇔ `repeated_reset_latched` fault |
| `calibration` | valid flag, progress and warm-up (‰), last outcome, counters | device state | progress only while not valid |
| `sensors` | PPG, EDA, IMU status | device state | `motion_quality = unavailable` ⇔ IMU not present |
| `alert` | alert-manager state, inhibit reasons and raw bits, permission, policy output, actuator command, cooldown, counters | device state | permitted ⇔ no permission-blocking inhibit; commanded ⇒ permitted ∧ policy ∧ active ∧ monitoring_ready |
| `watchdog`, `reset` | task-watchdog subscription and stall statistics; reset reason and latch | device state | subscribed ⇒ timeout present |
| `hardware` | board, revision, pin profile, permissions, EDA front end, power and interlock, actuator, status LED, event button | device state | 26 hardware safety rules (interlock, excitation permissions, motor/PWM, LED permission, and 7 battery-capability rules: `not_fitted` only from the as-built P4 perfboard, never with a voltage, a battery reading failure or a released interlock outside the bench configuration): see `tests/test_status_hardware_rules.py` |
| `diagnostic_measurements` | `skin_temp_c` (uncalibrated NTC β), `skin_temp_status`, `supply_v` | uncalibrated diagnostic | never a model input, never a clinical temperature |

`hardware` is present in every BLE DEVICE_STATUS (1.0 to 1.3) and may be absent in serial (USB) records.
`hardware.physical_verification` is the constant `not_verified_by_firmware`. `hardware.power.battery_mv` is an
uncalibrated ADC estimate in mV, null when not sensed or unknown, and never a percentage.
`hardware.actuator.output_basis` is the constant `commanded_not_measured`: the device reports what it commanded,
not a measured vibration.

### 3.4 `DeviceEvent` and `UserAnnotation`

| payload kind | fields | meaning |
|---|---|---|
| `reliability_state` | `from_state`, `to_state` | reliability state transition |
| `alert_state` | `from_state`, `to_state` | alert-manager transition |
| `faults` | `raised`, `cleared`, `faults` | fault set change |
| `calibration` | `outcome`, `flags` | calibration finished |
| `calibration_invalidated` | `reason` | valid calibration discarded |
| `power_interlock` | `active`, `reasons` | interlock engaged or released |
| `button` | `press`, `button_seq` | the wearer pressed the event button (a **marker**, not a measurement) |
| `actuator_fault` | `fault` | actuator driver fault |

Every event has `event_seq` (u32 per boot) and `occurred` (`TimeEstimate`, section 5). Unknown event kinds are
refused, not mapped. `UserAnnotation` (`note`, `activity`, `context`; text ≤ 500) is application data entered by
the user. It is never a device record and never changes a device record.
Served since 23 Dec 2026. `AnnotationCreate` (`contracts/session_models.py`) carries only `occurred_at` (null allowed),
`category` and `text`: 1 to 500 code points, not blank, no control character except tab and line breaks, stored exactly
as sent. `annotation_id` and `created_at` are assigned by the gateway. `created_at` is when the gateway stored it;
`occurred_at` is what the user stated. A session holds at most 1 000 annotations, and all annotations share a storage
allocation of 64 MiB ([application-api-contract.md](application-api-contract.md) section 1.3).

### 3.5 `RecordProvenance` (attached to every admitted record)

| field | type | null | meaning | src |
|---|---|---|---|---|
| `origin` | `device_live`, `device_synthetic`, `simulated` | no | where the record comes from | G (from flags and transport) |
| `record_type` | enum of 7 | no | wire message type | G |
| `record_key` | string | no | identity of the record within the device; equal key and content = one record delivered twice, equal key with other content = a conflict kept and flagged (section 4.1) | G |
| `boot_id` | 8 hex | no | boot the record belongs to | D |
| `boot_generation` | int ≥ 0 | no | 0, or the count of later boots this gateway has seen reuse `boot_id` (or device time go back under it); part of the record identity (section 4.1) | G |
| `connection_id` | `con_…` | no | gateway connection | G |
| `ble_session_id` | u16 | yes | device session counter since boot | D |
| `transport_seq` | u16 | no | per-session message sequence | D (transport) |
| `protocol_minor` | u8 | no | header minor | D |
| `device_built_ms` | u32 | no | device time when the message was built | D |
| `received_at` | UTC instant | no | gateway receipt time | G |
| `snapshot` | bool | no | re-sent current state at session start, not a new observation | D (flag) |
| `diagnostic_build` | bool | no | DIAG_BUILD flag | D (flag) |

### 3.6 `DataGap`

| field | type | null | meaning |
|---|---|---|---|
| `kind` | `GapKind` (9) | no | [ble-session-compatibility.md](ble-session-compatibility.md) section 6; `gateway_ingestion_loss` (added 18 Dec 2026): received by the gateway but not durably stored (notification queue overflow, storage unavailable); never a device-side or radio loss; `gateway_interrupted` (added 19 Dec 2026): the gateway stopped while the connection was open, so records received after the last commit may be lost (possible, not confirmed; `records_missing` always null) |
| `record_type` | record type | yes | which stream, when specific |
| `boot_id`, `boot_generation`, `connection_id` | ids | yes | scope of the gap; sequence bounds refer to this boot generation |
| `first_missing_seq`, `last_missing_seq` | int | yes | sequence bounds, only when exact: every sequence number in the range was absent when the gap was detected (never estimated) |
| `records_missing` | int | yes | count when known; **null when unknown, never 0** |
| `device_duration_ms` | u32 | yes | device-reported duration (e.g. time without a session) |
| `interval` | `TimeEstimate` | yes | UTC bounds when derivable |
| `detected_at` | UTC | no | when the gateway noticed |
| `detail` | string ≤ 200 | no | human-readable reason |

**Counting rules (corrected 19 Dec 2026).** A gap is detection-time evidence and is never rewritten. The
count-bearing gaps the gateway writes for one boot generation and record type do not overlap: device-reported misses,
in-stream sequence jumps, ingestion losses and the loss measured at a SESSION_START each cover different records (a
SESSION_START examines only the range above the boot's persisted sequence floor; an earlier SESSION_START of the same
generation sets that floor even when nothing of the type has been stored since, while a first observation of a boot
counts nothing). A `gateway_ingestion_loss` gap whose
`connection_id` is null and whose `detail` says the connections are not distinguished, or whose `boot_id` is null,
aggregates records lost while the carry limit was reached: the count is exact, only the attribution is coarser; one
such gap with a null count records gaps or connection events that could not be retained. `gateway_interrupted` never
carries a count. The single overlap possible is a record restated later (a snapshot of the last window) inside a
range counted as lost; when that range is exact (`first_missing_seq`, `last_missing_seq`) the consumer reconciles it
against the stored sequence numbers. Completeness is computed from stored sequence numbers, not by subtracting gap
counts from an expected total.

### 3.7 Application models (planned API; summary)

`DeviceHealth` and `LiveSnapshot` are served since 21 Dec 2026 (application-api-contract.md section 1.2),
`RecordingSession` with `Coverage` and `WindowCounts` since 23 Dec 2026 (section 1.3), `SessionAnalytics` with
`AlertEpisode`, and `TrendBucket`, since 24 Dec 2026 (section 1.4, only with consent), `ConsentRecord`, `RetentionSettings`
and `PrivacySummary` since 25 Dec 2026 (section 1.5); the other models are planned.

| model | key fields and rules |
|---|---|
| `RecordingSession` | `session_id` (`ses_…`), one per device boot (`boot_id` + `boot_generation`); `origin`; `model_identity` (`D/stepc-1/f52d357a`); `protocol_version`; `local_utc_offset_minutes` (gateway host offset at the first record, null when unavailable; section 5); `coverage` |
| `Coverage`, `WindowCounts` | `observed = valid + withheld + not_ready` (validated); `valid_fraction_of_observed` (null when nothing observed; **not** a share of wall-clock time); `expected_windows` null when the device time span is unknown; `missing_windows_reported`; `unobserved_ms` |
| `SessionAnalytics` | `positive_smoothed_windows`, `positive_fraction_of_valid` (denominator: valid windows; null when none); `withheld_reasons` (only real reason names; a window counts under each of its reasons, not ready windows are left out); `alert_episodes`; `calibration_outcomes`; `limitations` (plain-language) |
| `AlertEpisode` | consecutive windows with a positive smoothed alert, never continued over a withheld, not ready or missing window; `interval` bounds the time from the end of the first to the end of the last window; `interrupted_by` says what directly follows the run: `none` (a negative window), `withheld_window`, `not_ready`, `data_gap` or `session_end` (application-api-contract.md section 1.4); at most one episode for each positive window, at most 20,000 in a summary; `kind = smoothed_model_alert`; `interpretation = pattern_resembling_laboratory_stressor_response`; never "stress attack" or "anxiety" |
| `TrendBucket` | UTC hour or day by receipt time, records of the one origin that was asked for (`device_live` by default; the bucket does not repeat it), end excluded, cut at the requested range; shares null when a bucket has no valid window |
| `DeviceHealth` | connection state, freshness, last seen, compatibility, latest status, `battery_mv_uncalibrated` |
| `LiveSnapshot` | latest inference and status with separate freshness, the open gap if any |
| `SyncState` | `device_history_recoverable = false` (constant), `gateway_persistence`, `last_change_cursor` |
| `Preferences` | notification and display preferences; `revision` as the ETag for `If-Match` |
| `ConsentRecord` | one for each purpose (`local_storage`, `analytics`, `export`); `status` `not_asked`, `granted` or `withdrawn`, only `granted` permits; `policy_version` is the version of the notice **in force**, in every state; `changed_at` null: never decided. `not_asked` with a time: a grant that a new notice or a restore ended |
| `RetentionSettings` | `records_days` 1-3650, or null: keep; `logs_days` 1-90, stored only (no managed log file). Whole JSON numbers only |
| `PrivacySummary` | counts of what the active store holds, as far as the principal may see it (application-api-contract.md section 1.5); not backups. `encryption_at_rest` states the actual protection |
| `ExportJob`, `DeletionRequest` | scope, origins, state, manifest; deletion requires `confirm: true` |
| `AppNotification` | `severity` only `info` or `attention` (no "alarm" or "emergency" level) |

## 4. Identity and ordering

```
device (gateway device_id, bound to the bonded BLE peer)
  └ boot (device boot_id, random per power-on)            = recording session
      └ connection (gateway connection_id, one per link)
          └ BLE session (device session_id, one per subscription)
```

- **Within a boot**, inference records are ordered by `device_seq` and events by `event_seq` (u32, so no
  wraparound within the device's practical uptime). Status and diagnostics have no device sequence and are ordered
  by `device_built_ms`; their identity is section 4.1.
- **Device time** (`*_device_ms`, u32 ms since boot) wraps after 2³² ms ≈ 49.7 days. Ages between two device times
  of one message are computed modulo 2³² (`mapping.device_age_ms`, implemented). Device time that goes back at a
  SESSION_START of a known boot starts a new boot generation (section 4.1, implemented). Planned for ingestion:
  within one boot generation, unwrap by monotonic extension, where a decrease of more than 2³¹ ms between
  consecutive records is a wrap and any other decrease is flagged. Across boots device times are not comparable.
- **Transport sequence** (u16 per BLE session) wraps at 65 536 and restarts at each session. It is used only for
  gap detection, never as record identity.
- **Reboot**: a new `boot_id` starts a new recording session. Device sequences restart. The interval between the
  last record of the old boot and the first of the new one is a gap whose length is known only from gateway time.
- **Clock discontinuities**: gateway time is UTC from the operating system and can jump (manual change, NTP step,
  sleep). Records keep the receipt instant as observed. Ordering inside a boot never uses gateway time, so a jump
  cannot reorder device records. Across boots ordering uses gateway time and is flagged as approximate.

### 4.1 Record identity and duplicates

The wire protocol has no globally unique record identifier, and `boot_id` is a random 32-bit value drawn per boot
(`esp_random()`), so two boots of one device can draw the same value: about 1 in 8,600 after 1,000 boots, about
1 in 10 after 30,000 (birthday bound). Identity is therefore a **candidate**, and the rules are chosen so that an
uncertain identity can separate two observations but never merge them away.

| record | `record_key` | why this is the identity | what it cannot tell apart |
|---|---|---|---|
| inference | `inf:{boot}:{device_seq}` | one window per u32 sequence per boot; a snapshot re-send carries the same sequence | - |
| event | `evt:{boot}:{event_seq}` | one event per sequence; two identical consecutive events have two sequences | - |
| session start | `ses:{boot}:{session_id}:{connection_id}` | one per connection; the u16 session counter can repeat within a boot | - |
| device info | `dvi:{boot}` | the declaration is constant within a boot (a change faults the connection) | - |
| device status | `sts:{boot}:{device_built_ms}:{body digest}` | no sequence: build instant plus the SHA-256 of the body (16 hex digits); the header (SNAPSHOT flag, framing) is excluded so a re-delivery keeps the key | two byte-identical bodies built in the same millisecond, which are the same observation |
| link diagnostics | `cdg:{boot}:{device_built_ms}:{body digest}` | as device status | as device status |
| command response | `rsp:{connection_id}:{ble_session_id}:{request_id}` | request ids are per session; the device answers a repeated id `duplicate` | - |

`{boot}` is the boot reference: `boot_id`, or `boot_id.{n}` for boot generation n > 0. The gate (implemented,
`tests/test_record_identity.py`, mutants M41-M46) keeps a bounded history of the boots it has seen (256 per
device link) and starts a new generation at the SESSION_START of a known `boot_id` when:

| evidence | conclusion | finding | `boot_transition` |
|---|---|---|---|
| the device reports its first session since boot, and this boot already had one | a later boot drew the same `boot_id` | `boot_id_reuse_detected` | `device_rebooted` |
| `next_inference_seq` or `next_event_seq` is below a sequence already seen in this boot | as above (sequences never go back within a boot) | `boot_id_reuse_detected` | `device_rebooted` |
| only device time went back | the 49.7-day wraparound **or** a reuse; not decidable | `device_time_regressed` | unchanged |

Separating two records of one boot costs at most a missed de-duplication; merging two boots would lose data, so
every uncertain case separates.

**Rules for the persistence milestone** (implemented 18 Dec 2026, operational-internal; notes in italics):

1. Scope every key by the gateway `device_id`.
2. A record whose key exists with identical canonical content (the record without `provenance`) is a re-delivery:
   counted, not stored again. *Clarification (18 Dec 2026):* the gateway's time bounds (`window_end`, `built`,
   `occurred`) are computed from the receipt instant exactly like provenance, so two deliveries of one device
   record differ in them too; they are excluded with provenance. The canonical content is what the device
   reported (as validated and mapped by the gate), serialised deterministically (sorted keys, no NaN); equality is
   decided by its SHA-256 digest, which is never used as an identifier on its own (`persistence/identity.py`).
3. A record whose key exists with **different** content is kept as a conflict, flagged, and reported; it never
   overwrites and is never dropped. *Implemented:* the conflict row names the record it conflicts with; the
   uniqueness constraint is (device, key, content digest).
4. Retransmission: the transport suppresses an identical repeated fragment; a message re-sent as a snapshot gets
   the key of the original. Neither creates a second record.
5. Sequence wraparound: inference and event sequences are u32 (≈ 680 years at one window per 5 s); the session
   counter is u16 and is therefore qualified by the connection.
6. Gateway restarts: the boot history above is held in memory. The persistence milestone stores it per device
   (boot reference, generation, sequence floors, latest device time) and restores it at start-up; until then a
   restart loses it, and a reuse across the restart reaches rule 3 (kept as a conflict) instead of a new
   generation. *Implemented:* stored per device and restored into each device's gate before its first connection
   (`test_gateway.py`, boot history after restart).
7. A boot forgotten under the 256-boot bound is not recognised again; rule 3 still keeps its records.

## 5. Time semantics

| quantity | clock | precision claimed | field |
|---|---|---|---|
| when the device built a message | device monotonic | exact (ms) within the boot | `device_built_ms` |
| window end | device monotonic | exact (ms) within the boot | `window_end_device_ms` |
| when the gateway received a record | gateway UTC | gateway clock quality, unknown offset to true UTC | `received_at` |
| when a device event happened | **interval** | `latest` = receipt minus device-reported age; `earliest` = null (events have no delivery bound) | `occurred: TimeEstimate` |
| when a latest-value record (window end, status) was built | **interval** | `latest` as above; `earliest` adds the provisional delivery limit | `window_end`, `built: TimeEstimate` |
| local UTC offset | gateway host operating system | the offset at the first record of a session, when the OS reports one; null otherwise; never derived from the device | `RecordingSession.local_utc_offset_minutes` |
| presentation time zone | client | only when the user sets it (IANA zone) | `DisplayPreferences.timezone`, never applied to device times |

**The gateway never manufactures a precise UTC timestamp from the device clock** (ADR-B14). An event's
`TimeEstimate.method` names the derivation: `receipt_upper_bound_only` for events (queued, no delivery bound, so
`earliest` is null; inventing one is a tested defect, mutant M31) and `receipt_bounded_provisional_delivery_limit`
for latest-value records, which the device discards when older than its delivery limit, so a lower bound exists.

The lower bound adds **15 s, an assumption and not a measurement**: 10 s device stale limit + 2 s reassembly
timeout + 3 s host margin. No BLE delivery latency has been measured on hardware; the method name carries the
word "provisional" so that no consumer can mistake the bound for a measured guarantee. Both bounds are also widened
by a provisional clock-rate tolerance of 1,000 ppm of the device-reported age (the device clock is not true time)
and rounded outward to whole milliseconds (`tests/test_time_bounds.py`, mutant M47). The bounds hold to the 1 ms
resolution of the device counter, for ages below the 49.7-day wraparound, and only relative to the gateway clock,
whose offset to true UTC is unknown. Clock synchronisation quality is reported as unknown until the protocol
carries time synchronisation; the analytics `limitations` list says so.

**Physical verification still needed** (backend-verification-strategy.md section 3): the BLE delivery latency
distribution on the P4 link (to confirm or replace the 15 s limit), the device clock rate against a reference
(to confirm or replace 1,000 ppm), and the freshness limits of section 6.

## 6. Freshness (computed at delivery, never stored)

`Freshness` is `current`, `stale` or `unavailable`. It is a property of the latest value of one stream at the
moment it is delivered. These limits are provisional and will be checked against the physical stream timing:

| stream | current while the last value is newer than |
|---|---|
| inference | 3 × `step_s` = 15 s |
| device status | 2 × `status_period_s` from DEVICE_INFO |
| link diagnostics | 2 × `diag_period_s` |

A stale value is shown as stale with its age, never as current. A stream with no value in the current session is
`unavailable`, not zero.

**Implemented rule (21 Dec 2026, `get_device_health` and `get_live_snapshot`).** A value is `current` only if all
of these hold: it was received during this run of the backend (receipt measured on the monotonic clock, so a
wall-clock change neither refreshes nor expires it), it is younger than its stream's limit above, and the gateway
holds an admitting link to the same device boot (`boot_id` and boot generation) that produced it. A value read
from storage after a restart, a value of an earlier boot, and a value whose link was lost are `stale`. No value
is `unavailable`. Inference and status freshness are computed independently; link diagnostics are not part of
these views.

**Receipt instant (amended 22 Dec 2026).** The age is measured from the monotonic instant at which the transport
delivered the notification that carried the value, stamped in the transport callback before the gateway queue, the
gate, ingestion batching, the writer and publication. Records the gate holds while a connection is checked carry the
earliest arrival of that hold (never a later one). The instant travels with the record in memory
(`IngestEnvelope.received_mono` to `CommittedRecord.received_mono`) and is never stored: a value without it (read back
from storage, or produced without a transport notification) is never current. Delays inside the backend are
therefore part of the age; nothing subtracts or caps them, and the limits above are unchanged. The wall clock remains
the timestamp of every API field and of history (`*_received_at`) but plays no part in freshness. The snapshot and
health views read the tracked values, connection state, admitting boot and clock in one step after their store reads
(application-api-contract.md section 1.2), so the three conditions are evaluated at one observation point.

## 7. Explaining withheld windows and missing data

The application can always say why there is no valid inference:

| situation | contract evidence |
|---|---|
| window received but not valid | `inference.state` and `inference.reasons` (18 reason names, e.g. `ppg_contact`, `hr_missing`, `eda_flat`, `not_calibrated`) |
| calibration not done or rejected | `calibration.state`, `calibration.flags`, calibration events |
| device not monitoring | `DeviceStatus.reliability.state`, `faults`, `alert.inhibit` |
| no window received | a `DataGap` of the appropriate kind, or `Freshness.stale`/`unavailable` with the connection state |
| device was disconnected | `disconnected_interval` gap; `SyncState.device_history_recoverable = false` |

**Denominators.** Positive shares use **valid windows** as the denominator (`positive_fraction_of_valid`).
Coverage uses **observed windows** (`valid_fraction_of_observed`) and reports expected, missing and unobserved
time beside it. No summary divides by wall-clock time or treats a missing window as negative.

## 8. Synthetic data

Fixtures, examples and simulator payloads are **explicitly synthetic**. The contract examples
(`contracts/examples/`) are built through the models from the repository's synthetic telemetry fixtures, carry
origin `simulated` and fixed identifiers and times, and contain no participant-level WESAD data.
