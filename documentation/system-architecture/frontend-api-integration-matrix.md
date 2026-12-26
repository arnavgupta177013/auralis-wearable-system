# Frontend integration: feature-to-API matrix, simulator and handoff

| item | value |
|---|---|
| audience | the frontend developer of the companion application (desktop and mobile web) |
| current frontend code | none (`software/dashboard/` and `software/mobile-app/` hold placeholders only) |
| contracts | REST: `software/backend/contracts/openapi/implemented-v1.json` (served) and `planned-v1.json` (design); realtime: `contracts/asyncapi/realtime-v1.json`; schemas: `contracts/schemas/`; examples: `contracts/examples/`; errors: `contracts/catalogue/error-codes.json` |
| authentication | [frontend-authentication-integration.md](frontend-authentication-integration.md): enrolment, credential handling, refresh, errors, WebSocket tickets, development topology (served since 20 Dec 2026) |
| devices and live telemetry | [frontend-device-integration.md](frontend-device-integration.md): feature availability, discovery, registration, connection requests, device list and detail, health, capabilities, compatibility, live snapshot, revocation, idempotency (served since 21 Dec 2026) |
| session history and annotations | [frontend-session-integration.md](frontend-session-integration.md): session list and detail, historical windows, status, events and gaps, annotations, pagination, missing and withheld values, expiry and restore (served since 23 Dec 2026) |
| session analytics and trends | [frontend-analytics-integration.md](frontend-analytics-integration.md): consent, summary, episodes, buckets, charts without misleading zeros, permitted wording (served since 24 Dec 2026; needs the user's consent) |
| consent, privacy and retention | [frontend-privacy-consent-integration.md](frontend-privacy-consent-integration.md): the three purposes and their states, notices and versions, asking and withdrawing, privacy summary, retention, restore, removing displayed data (served since 25 Dec 2026) |
| explanations | [application-api-contract.md](application-api-contract.md), [realtime-event-contract.md](realtime-event-contract.md), [backend-data-contracts.md](backend-data-contracts.md), [offline-synchronization-architecture.md](offline-synchronization-architecture.md) |

**The backend owns** BLE decoding, compatibility enforcement, persistence, scientific logic, analytics,
authorisation and sync conflict rules. **The frontend owns** presentation, interaction, accessibility, layout and
the offline cache, following the contracts. The frontend never decodes BLE, computes inference, derives analytics
from raw records or decides compatibility.

**Query parameters.** Every served operation refuses a query parameter it does not list and one given twice (422
`request_validation_failed`; since 24 Dec 2026 also the authentication and device operations). Valid requests are
unchanged; the lists are in application-api-contract.md section 2.2, a helper and examples in the authentication guide,
section 3.

**Product wording rules.** These apply to every screen and are not optional styling. AURALIS indicates
*stress-like physiological patterns resembling a laboratory stressor response*. It does not detect panic attacks,
anxiety disorders or any clinical condition. The score is an uncalibrated logit: show the decision state, never a
percentage or "stress level %". Missing or withheld data is shown as missing, never as calm. A capability the device does not have (for example
battery voltage on the as-built P4 perfboard, `not_fitted`) is shown as "not available on this device", never as
zero, full, healthy or validated. The wearable's own
vibration alert and the application's notifications are different things (section 2.9).

## 1. Classification and abbreviations

| class | meaning |
|---|---|
| **P4** | supported by current P4 contracts (the as-built P4 perfboard, BLE protocol 1.3): the device provides the data and the contract defines it |
| **BE** | requires backend implementation (every planned operation; health, the authentication operations, the thirteen device and live-snapshot operations, the eight session history and annotation operations, the two analytics operations and the five consent, privacy and retention operations are served; analytics, connecting a device and new annotations need the user's consent) |
| **FE** | frontend-only implementation |
| **FW** | requires an additional firmware capability (not available on P4) |
| **PV** | requires physical verification on hardware before it can be relied on |
| **RM** | reserved for the custom PCB or the production roadmap |

Milestones: **GW** gateway, ingestion and persistence; **APP** application API and analytics; **SEC** security and
adversarial verification; **SIM** simulator and frontend handoff; **PHY** physical verification (separate
approval); **FE** frontend work. Scope `read` unless stated. Every operation needs the bearer credential
(ADR-B11, accepted with conditions, implemented before the first operation is served); simulator operations exist
only in the simulator profile. Scenario ids `S01`-`S20` refer to section 4.

## 2. Matrix

Each table row is one user-facing feature. Columns: operations (operationId), data fields, realtime messages, scope,
loading and empty state, errors and recovery, offline and stale behaviour, simulator scenarios, firmware dependency,
milestone, and the verification that must pass before the feature counts as done.

### 2.1 Device onboarding and pairing

| feature | class | operations | data fields | realtime | scope | loading / empty | errors / recovery | offline / stale | sim | firmware dependency | milestone | verification |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| device discovery | P4 · BE (served 21 Dec 2026) · PV | `start_scan` (202), `get_discovery` | `DiscoveryState.scanning`, `scan_ends_at`, `candidates[]`, `adapter` (`available`/`unavailable`/`permission_denied`), `guidance` | - (poll `get_discovery` every 1 s while scanning) | write (scan), read | scanning spinner until `scanning = false`; empty list = "no AURALIS device found" + guidance | 409 `conflict`: a scan is already running (keep polling) or no Bluetooth transport (`adapter = unavailable`: physical BLE is not authorised in this release) → show guidance | candidates expire 120 s after their scan ends; a new scan replaces them | S01 | advertising with the AURALIS name (exists) | GW | `test_device_api.py` (simulated transport); bleak adapter test on hardware (PHY) |
| supported-device identification | P4 · BE (served) | `get_discovery` | `DiscoveredCandidate.advertised_name` (always `Auralis`), `service_uuid_present`, `already_registered_device_id`, `reauthorisation_required` (true: offer "Register again"; only for accessible registrations), `rssi_dbm` (nullable) | - | read | - | only AURALIS advertisers are listed (the contract's `advertised_name` admits no other value); other advertisers are counted by the backend, not listed; compatibility is decided after connection (`get_device_compatibility`) | - | S01, S03 | none | GW | `test_device_api.py`, `test_device_units.py` |
| compatibility status | P4 · BE | `get_device_compatibility` | `CompatibilityReport.verdict`, `findings[]` (code, severity, detail), `hardware_line`, `data_origin`, `negotiated: false`, `physical_verification` | `compatibility_assessed` | read | "checking" while `connection_state = compatibility_checking` | `incompatible`: show each finding with plain text per code (table in ble-session-compatibility.md section 4) and no retry button | last report shown with its time | S03, S19 | DEVICE_INFO (exists) | GW | gate tests (done, host); finding-to-text table review |
| pairing guidance | P4 · FE · PV | `get_discovery` (`guidance`), `get_device_compatibility` | `guidance` strings; finding `inconsistent_security_declaration` | `connection_state_changed` | read | static steps: keep the wearable close; the OS shows the pairing dialog; no PIN (Just Works) | pairing failure (S02) → reason, retry from scan | - | S02 | bonding window on the device (exists) | FE, PHY | usability check with the real OS dialog (PHY) |
| connection progress | P4 · BE (served) | `request_connection` (202), `get_device`, `get_device_health` | `connection_state` (9 states); `ConnectionAttempt.accepted`, `state`, `reason` (`busy`, `reconnect_scheduled`, `cooldown`) | `connection_state_changed` (planned) | write (connect) | map states to steps: connecting → checking → ready → streaming; poll `get_device` until the stream is not served | `accepted = false` is not an error: the gateway is already connecting, its reconnect policy is running, or a request was made in the last 5 s; 409 `device_revoked`; 409 `conflict` (no transport, gateway at its device limit) | - | S01, S15, S16 | none | GW | `test_device_api.py` |
| connection failure reasons | P4 · BE | `get_device_compatibility`, `get_device_health` | `findings[]`, `ConnectionStateChanged.reason`, fault reasons | `connection_state_changed`, `compatibility_assessed` | read | - | one message per stable code; unknown codes shown generically | - | S02, S03, S19 | none | GW | every `Finding` and `FaultReason` has UI text (review) |
| recovery and reconnection | P4 · BE · PV | `request_connection` | `connection_state = reconnecting`, attempt counter (planned field) | `connection_state_changed` | write | "reconnecting (attempt n of 8)" | after the last attempt: manual "connect" | offline: frontend shows "gateway unreachable" separately from "device disconnected" | S15, S16, S17 | none | GW, PHY | reconnect policy tests (done); physical reconnect benchmark (PHY) |
| device registration and management | P4 · BE (served 21 Dec 2026) | `register_device` (201 + `Location`), `list_devices`, `get_device`, `update_device`, `revoke_device` | `RegisteredDevice.*` (`display_name`, `hardware_line`, `revoked`, `last_seen_at`, `reauthorisation_required`: response-only presentation hint after a restore, false when revoked; the 409 refusal is enforced independently) | - | write; admin (revoke) | empty list → onboarding | 409 `conflict` (already registered, candidate expired, registry full); 409 `device_revoked`; 404 `device_not_found`; 422 `idempotency_key_reused`; 503 `service_unavailable` (storage disabled or unavailable) | cached list with age | S01 | bonded identity (exists) | GW, SEC | `test_device_api.py` (idempotency, revocation, restart), `test_device_reauthorisation_field.py` |

### 2.2 Device health

| feature | class | operations | data fields | realtime | scope | loading / empty | errors / recovery | offline / stale | sim | firmware dependency | milestone | verification |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| battery information | P4 · BE · PV | `get_device_health` | `battery_mv_uncalibrated` (mV, nullable), `status.hardware.power.battery_state` (`ok`/`low`/`unknown`/`not_sensed`/`recovering`/`not_fitted`), `usb` | `device_status` | read | null → "battery not measured" (never 0 %, never a percentage); `not_fitted` (as-built P4 perfboard: no battery divider) → "Battery voltage: not available on this device", never 0 %, 0 V, full, healthy, a battery-level icon or a validated value, and with it the interlock reason `battery_not_fitted` → "monitoring unavailable on this device"; `unknown` (temporary) → "battery reading unavailable" | - | stale badge after 2 × status period | S09 | power sensing on P4 (exists, uncalibrated) | GW, PHY | battery reading calibration against a meter (PHY); no percentage anywhere (review) |
| firmware version | P4 · BE | `get_device` | `last_device_info.fw_name`, `fw_version`, `source_digest32`, `build` | `compatibility_assessed` | read | - | `build_identity_unknown` warning → "unofficial build" note | last known with time | S01 | none | GW | display test |
| hardware revision | P4 · BE | `get_device` | `last_device_info.board`, `hw_revision`, `pin_profile`; `hardware_line` | - | read | - | `pin_profile_provisional` → "wiring not confirmed" | - | S01 | none | GW | display test |
| protocol version | P4 · BE | `get_device` | `protocol_major`, `protocol_minor` | - | read | - | `legacy_protocol_minor` note | - | S01 | none | GW | display test |
| connectivity | P4 · BE | `get_device_health` | `connection_state`, `freshness`; `LinkDiagnostics.encrypted`, `bonded`, `mtu`, counters | `connection_state_changed`, `link_diagnostics` | read | - | `faulted` → show fault reason | link diagnostics stale after 2 × diag period | S15 | COMM_DIAG (exists) | GW | - |
| last-seen information | P4 · BE | `get_device`, `get_device_health` | `last_seen_at` (gateway UTC) | `freshness_changed` | read | null → "never connected" | - | shown as an age ("4 min ago") | S15 | none | GW | - |
| synchronisation status | P4 · BE | `get_sync_status` | `SyncState.transport`, `gateway_persistence`, `last_admitted_at`, `last_change_cursor`, `device_history_recoverable: false` | `sync_changed` | read | - | `gateway_persistence = degraded`/`unavailable` → warning | - | S18 | none | GW | sync status test |
| device faults | P4 · BE | `get_device_health` | `status.reliability.state`, `faults[]`, `status.alert.inhibit[]`, `hardware.power.interlock[]` | `device_event` (`faults`, `power_interlock`) | read | none → "no faults reported" | each fault name → plain text + recovery hint (section 2.5) | stale badge | S10 | DEVICE_STATUS (exists) | GW | fault-name text table review |
| supported capabilities | P4 · BE | `get_device_capabilities` | `CapabilityView.declared`, `supported_by_gateway`, `refused`, `record_types`, `negotiated: false` | - | read | - | refused capability → explained | - | S03 | none | GW | capability classification tests (done) |

### 2.3 Live physiological monitoring

| feature | class | operations | data fields | realtime | scope | loading / empty | errors / recovery | offline / stale | sim | firmware dependency | milestone | verification |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| supported physiological features | P4 · BE | `list_feature_availability`, `get_device_capabilities` | `FeatureAvailability.feature`, `status`, `detail` | - | read | - | unsupported features are listed as unsupported, not hidden: no HRV, blood oxygen saturation, raw PPG, finger EDA or battery voltage on P4 (`device.hrv`, `device.oxygen_saturation`, `device.raw_ppg_stream`, `device.finger_eda`, `device.battery_voltage`) | - | S01 | none | APP | feature list matches the capability classes (test) |
| current inference | P4 · BE | `get_live_snapshot` | `inference.decision.window_alert`, `.smoothed_alert`, `inference.state`, `phase`, `alert.state` | `snapshot`, `inference_window` | read | before the first window: "warming up" / "calibrating" from `phase` | - | stale after 15 s: grey out, show age, never keep showing "current" | S05, S06 | INFERENCE (exists) | APP | stale transition test with the simulator |
| inference validity | P4 · BE | `get_live_snapshot` | `inference.state` (`valid`/`withheld`/`not_ready`), `inference.reasons[]` | `inference_window` | read | - | withheld → reason text (18 codes), **not** "no stress" | - | S07, S08 | none | APP | withheld rendering review; reason text table |
| signal-quality indicators | P4 · BE · PV | `get_live_snapshot` | `signal.ppg_quality`, `ppg_beats`, `ppg_rate_hz`, `eda_mean_us`, `eda_range_us`; `status.sensors.*` | `inference_window`, `device_status` | read | nulls shown as "not available" | - | stale | S08 | none | APP, PHY | thresholds for "good contact" need physical data (PHY) |
| calibration state | P4 · BE | `get_live_snapshot` | `calibration.state`, `flags[]`; `status.calibration.progress_permille`, `warmup_permille` | `inference_window`, `device_status`, `device_event` (`calibration`) | read | progress bar from ‰ | rejected → flags as reasons | stale | S04 | none | APP | - |
| data freshness | P4 · BE | `get_live_snapshot` | `inference_freshness`, `status_freshness`, `inference_received_at` | `freshness_changed` | read | `unavailable` → "no data yet" | - | is itself the stale indicator | S20 | none | APP | freshness limit tests |
| device and session provenance | P4 · BE | `get_live_snapshot`, `get_session` | `RecordProvenance.origin`, `boot_id`, `session_id`, `model_identity`, `diagnostic_build` | `inference_window` (record provenance) | read | - | `origin ≠ device_live` → persistent "simulated"/"synthetic" badge | - | all | none | APP | origin badge on every simulated screen (review) |

### 2.4 Stress insights and analytics

| feature | class | operations | data fields | realtime | scope | loading / empty | errors / recovery | offline / stale | sim | firmware dependency | milestone | verification |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| historical trends | P4 · BE (served 24 Dec 2026, needs consent) | `get_trends` (optional `origin`, default `device_live`) | `TrendBucket.start`, `end`, `windows.*`, `positive_smoothed_windows`, `positive_fraction_of_valid` (nullable) | - | read; consent `analytics` | bucket with no valid window: an empty bar, not zero | 403 `consent_required` → explanation with the consent question, no chart | last answer with its time | S05, S06 | none | APP | analytics property tests (denominator = valid windows) |
| valid-observation coverage | P4 · BE | `get_session_analytics`, `get_trends` | `Coverage.windows.{observed, valid, withheld, not_ready}`, `valid_fraction_of_observed`, `expected_windows`, `missing_windows_reported`, `unobserved_ms` | - | read | - | - | cached | S07, S13 | none | APP | coverage invariants tested (done: `observed = valid + withheld + not_ready`) |
| session summaries | P4 · BE (`list_sessions`, `get_session` served 23 Dec 2026; `get_session_analytics` 24 Dec 2026, needs consent) | `list_sessions`, `get_session`, `get_session_analytics` | `RecordingSession.*`, `SessionAnalytics.*` | `sync_changed` | read | empty → "no sessions yet" | 404 `session_not_found` | cached | S05 | none | APP | - |
| stress episodes (where justified) | P4 · BE | `get_session_analytics` | `AlertEpisode.kind = smoothed_model_alert`, `interpretation = pattern_resembling_laboratory_stressor_response`, `interval`, `windows`, `interrupted_by` (`none`, `data_gap`, `withheld_window`, `not_ready`, `session_end`) | `device_event` (`alert_state`) | read | none → "no model alert episodes" | 409 `analytics_episode_limit_reached` → no summary, offer the windows | cached | S06 | none | APP | wording review: "pattern resembling a laboratory stressor response", never "stress attack" |
| signal-quality summaries | P4 · BE | `get_session_analytics` | `withheld_reasons[]` (reason, count), `coverage` | - | read | - | - | cached | S08 | none | APP | only real reason names (validator, done) |
| plain-language explanations | P4 · BE · FE | `get_session_analytics` | `limitations[]` (from the backend), reason codes | - | read | - | - | - | S07 | none | APP, FE | text review against the claim rules |
| uncertainty and limitations | P4 · BE | `get_session_analytics` | `limitations[]`; `CompatibilityReport.physical_verification = not_verified` | - | read | always shown with summaries | - | - | all | none | APP | every summary screen shows limitations (review) |

### 2.5 Calibration and reliability

| feature | class | operations | data fields | realtime | scope | loading / empty | errors / recovery | offline / stale | sim | firmware dependency | milestone | verification |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| calibration progress | P4 · BE | `get_live_snapshot` | `status.calibration.progress_permille`, `warmup_permille`, `phase` | `device_status`, `inference_window` | read | 0 ‰ → "starting" | - | stale | S04 | none | APP | - |
| calibration readiness | P4 · BE | `get_live_snapshot` | `status.calibration.valid`, `reliability.inference_eligible` | `device_status` | read | - | - | stale | S04 | none | APP | - |
| failure reasons | P4 · BE (served 23 Dec 2026) | `list_session_events` | `CalibrationFinished.outcome`, `flags[]`; `calibration.last_rejection_flags_raw` | `device_event` (`calibration`, `calibration_invalidated`) | read | - | each flag → guidance ("keep still", "check contact") | cached | S04 | none | APP | flag text table |
| fault states | P4 · BE | `get_device_health` | `reliability.state` (`latched_fault` etc.), `faults[]` | `device_event` (`faults`) | read | - | - | stale | S10 | none | APP | - |
| recovery guidance | P4 · FE | - (static text keyed by fault and reason codes) | codes above | - | - | - | **guidance only**: the app never recalibrates or resets the device remotely; recovery steps are done on the wearable | - | S10 | none | FE | review: no device-control action in the UI |
| alert state and inhibition reasons | P4 · BE | `get_live_snapshot` | `status.alert.state`, `inhibit[]`, `actuator_permitted`, `actuator_commanded`; `inference.alert.state` | `device_status`, `device_event` (`alert_state`) | read | - | **no remote dismiss or trigger** | stale | S11 | none | APP | contract test: no control operation (done) |

### 2.6 History and offline experience

| feature | class | operations | data fields | realtime | scope | loading / empty | errors / recovery | offline / stale | sim | firmware dependency | milestone | verification |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| historical records | P4 · BE (served 23 Dec 2026) | `list_session_inferences`, `list_session_status`, `list_session_events` | `Page[...].items`, `next_cursor` | - | read | empty page is valid | 404 `session_not_found` | cache | S05 | none | APP | pagination tests (done, host) |
| incremental sync cursors | P4 · BE | `get_sync_changes` | `ChangeFeed.changes[]` (`change_seq`, record or gap), `next_cursor`, `has_more`, `cursor_expires_at` | `sync_changed` | read | - | 410 `cursor_expired` → rebuild from snapshot | the cursor is the offline resume point | S12, S18 | none | GW | cursor monotonicity and completeness property test |
| pagination | P4 · BE | all list operations | `cursor`, `limit` (1-500) | - | read | - | 400 `cursor_invalid` | - | - | none | APP | - |
| filtering | P4 · BE (served 23 Dec 2026) | `list_sessions` (`device_id`, `started_after`, `started_before`, `origin`), `list_session_inferences` (`state`), `list_session_events` (`kind`) | - | - | read | - | 422 for invalid filters | - | - | none | APP | - |
| data-gap representation | P4 · BE (served 23 Dec 2026) | `list_session_gaps` | `DataGap.kind`, `interval`, `records_missing` (nullable), `device_duration_ms`, `detail` | `data_gap` | read | - | - | gaps drawn as gaps on every time axis | S13, S15 | SESSION_START counters (exist) | GW | gap tests (done, host) |
| last synchronisation time | P4 · BE · FE | `get_sync_status` | `last_admitted_at`; frontend's own last sync time | `sync_changed` | read | - | - | shown when offline | S18 | none | GW, FE | - |
| stale-data semantics | P4 · BE | all live views | `Freshness` | `freshness_changed` | read | - | - | defined in backend-data-contracts.md section 6 | S20 | none | APP | - |
| offline cache contract | FE | - | `record_key`, `change_cursor`, `session_id` | - | - | - | - | offline-synchronization-architecture.md section 5 | S18 | none | FE | cache invalidation on deletion (test) |
| history recovery after disconnection | FW · RM | - | `device_history_recoverable = false` | - | - | - | UI must say data from out-of-range periods is not available | - | S15 | **device-side buffering (not present)** | RM | - |

### 2.7 User preferences

| feature | class | operations | data fields | realtime | scope | loading / empty | errors / recovery | offline / stale | sim | firmware dependency | milestone | verification |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| notification preferences | P4 · BE | `get_preferences`, `replace_preferences` | `NotificationPreferences.enabled{kind→bool}`, `quiet_hours`; `revision` | - | write | defaults | 412 `precondition_failed` → reload and reapply | edits queued offline, sent with `If-Match` | - | none | APP | concurrency test |
| display units and presentation | FE · BE | same | `DisplayPreferences.temperature_unit`, `time_format`, `timezone` | - | write | - | - | - | - | none | APP, FE | - |
| privacy settings | P4 · BE (served 25 Dec 2026) | `get_privacy_summary`, `replace_retention` | `PrivacySummary.*`, `RetentionSettings.records_days`, `logs_days` | - | read; admin (retention) | - | - | - | - | none | SEC | retention enforcement test |
| consent settings | P4 · BE (served 25 Dec 2026) | `list_consents`, `grant_consent`, `withdraw_consent` | `ConsentRecord.purpose` (`local_storage`, `analytics`, `export`), `status`, `policy_version`, `changed_at` | - | write | - | - | - | - | none | SEC | consent gating tests |
| user-defined goals | FE (limited) | - | coverage fields only | - | - | - | - | - | - | none | FE | **no stress-score targets and no wellness recommendations** are provided; a wear-time goal may be built from `Coverage` in the frontend |

### 2.8 Privacy and data lifecycle

| feature | class | operations | data fields | realtime | scope | loading / empty | errors / recovery | offline / stale | sim | firmware dependency | milestone | verification |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| data access | P4 · BE (`get_privacy_summary` served 25 Dec 2026) | `get_privacy_summary`, `create_export` | `PrivacySummary.devices`, `sessions`, `records`, `oldest_record_at`, `storage_bytes`, `encryption_at_rest` | - | read | - | - | - | - | none | SEC | - |
| consent management | P4 · BE (served 25 Dec 2026) | `list_consents`, `grant_consent` | `ConsentRecord` | - | write | - | no answer or 503 → read the list; never send the decision again without the user ([guide](frontend-privacy-consent-integration.md), section 7) | - | - | none | SEC | - |
| consent withdrawal | P4 · BE (served 25 Dec 2026) | `withdraw_consent` | `ConsentRecord.status = withdrawn` | - | write | - | dependent operations return 403 `consent_required`; displayed analytics are removed; stored recordings stay; no answer or 503 → read the list, and if it says granted, tell the user that the withdrawal is not confirmed and ask again | - | - | none | SEC | withdrawal stops analytics and export (test) |
| data retention | P4 · BE (served 25 Dec 2026) | `get_privacy_summary`, `replace_retention` | `RetentionSettings` | - | admin | - | - | - | - | none | SEC | retention job test |
| data export | P4 · BE | `create_export`, `get_export`, `download_export` | `ExportCreate.format`, `device_id`, `from`, `to`, `include_synthetic`; `ExportJob.status`, `records`, `sha256`, `expires_at` | - | export; consent `export` | job status polling | 409 `export_not_ready`, 410 `export_expired` | - | S05 | none | SEC | export manifest and origin separation tests |
| data deletion | P4 · BE | `create_deletion_request`, `get_deletion_request` | `DeletionCreate.scope`, `target_id`, `confirm: true`; `DeletionRequest.status` | `resync_required` (cache drop) | admin | job status polling | 409 `deletion_in_progress` | cached data must be dropped | - | none | SEC | deletion removes records, exports and cache (test) |
| device / session authorisation | P4 · BE | `revoke_device`, scopes | `RegisteredDevice.revoked`; token scopes | `closing` 4003 | admin | - | `device_revoked` | - | - | bond removal on the device (manual) | operation-permission matrix and object-level mechanism implemented 20 Dec 2026; per-operation tests with each data operation; SEC (adversarial) | `test_auth_policy.py` (matrix), per-operation tests later |
| local identity lifecycle | P4 · BE (served 20 Dec 2026) | `request_enrolment_code`, `enrol_client`, `refresh_session`, `end_session`, `get_local_identity`, `list_auth_clients`, `revoke_auth_client` | `AuthSession.*`, `LocalIdentity.mode`, `authenticated`, `scopes`, `token_expires_at`, `AuthClient.*` | `closing` 4001 | read; admin (client list, revocation) | enrolment screen while no session | 401 → refresh once (one refresh at a time across tabs), then enrol; 403 on refresh or logout → wrong origin for this client (nothing changed, cookie kept); 503 → retry after `Retry-After` (a 503 revocation is in force but not yet recorded); 429 → wait | access credential in memory only; reload → refresh; a session ends after 8 192 renewals (401, enrol again) | - | none | implemented (ADR-B11 amendment); adversarial verification later | `test_auth_http.py`, `test_auth_service.py`, frontend guide |

### 2.9 Notifications

Application notifications are messages in the app. **They are not the wearable's vibration alert.** The wearable
decides its alert locally from its own policy; the app cannot trigger, dismiss or delay it, and app notification
preferences do not change it.

| feature | class | operations | data fields | realtime | scope | loading / empty | errors / recovery | offline / stale | sim | firmware dependency | milestone | verification |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| application-level events | P4 · BE | `list_notifications`, `acknowledge_notification` | `AppNotification.kind`, `code`, `severity` (`info`/`attention`), `created_at`, `acknowledged_at` | `sync_changed` (planned notification event: added with the API milestone) | read; write (ack) | empty → nothing | - | cached | - | none | APP | - |
| connection and recovery | P4 · BE | same | `kind = connection` | `connection_state_changed` | read | - | - | - | S15, S16 | none | APP | - |
| calibration and signal quality | P4 · BE | same | `kind = calibration`, `signal_quality` | `device_event` | read | - | - | - | S04, S08 | none | APP | - |
| battery and device health | P4 · BE · PV | same | `kind = device_health` | `device_status` | read | - | - | - | S09, S10 | uncalibrated battery; none on the as-built P4 perfboard (`not_fitted`: never a battery notification) | APP, PHY | low-battery threshold needs measurement (PHY) |
| stress-related events | P4 · BE | same | `kind = model_alert`, `severity = info` | `device_event` (`alert_state`) | read | - | wording: "the wearable signalled a pattern resembling a laboratory stressor response" | - | S06 | none | APP | wording review; severity never above `attention` |
| wearable alert behaviour | P4 (device) · PV | read-only: `get_live_snapshot` | `status.alert.*` | `device_status` | read | - | **no control** | - | S11 | motor safety blocker active; actuator disabled by default | PHY | separate approval; not a software feature |

### 2.10 Product experience

| feature | class | backend support | frontend responsibility | verification |
|---|---|---|---|---|
| glanceable interfaces | FE | `get_live_snapshot` returns everything for one card in one call; `snapshot` message | layout, hierarchy | FE review |
| responsive desktop and mobile layouts | FE | no layout-specific endpoints | responsive design | FE review |
| accessible state indicators | FE | every state is a stable code (never colour-only data) | text and icon per state, WCAG contrast | accessibility audit |
| meaningful trends | P4 · BE | `get_trends` with coverage and null buckets | chart without misleading zeros | chart review against the claim rules |
| clear synchronisation status | P4 · BE | `SyncState`, `sync_changed` | status bar | - |
| explicit offline behaviour | FE | cursors and freshness | offline banner, cached badges | offline test with the simulator stopped |
| guided onboarding and recovery | P4 · BE · FE | discovery, compatibility, connection states, finding codes | step-by-step flow | usability test (PHY for the OS pairing dialog) |
| trustworthy data explanations | P4 · BE | `limitations`, reason codes, provenance | explanation panels | claim review |
| premium visual experience | FE | - | visual design | - |

### 2.11 Summary

74 features are classified above; a feature can carry several classes. Counted from the tables:

| class | features | which |
|---|---|---|
| P4 contract exists | 65 | all of 2.1-2.9 except the offline cache contract, history recovery, display units and goals; plus four product-experience rows (trends, sync status, guided onboarding, explanations). **A designed contract only: of the 65, the local identity lifecycle (authentication, 20 Dec 2026), the device onboarding, management, health and live-snapshot rows (21 Dec 2026, over a simulated transport), the session, history, gap and annotation operations (23 Dec 2026, synthetic data) the analytics operations (24 Dec 2026) and the consent, privacy and retention operations (25 Dec 2026, synthetic data and a synthetic user) are served, and none is physically verified** |
| needs backend implementation (BE) | 63 | every feature that calls an operation: **served are `/health/*`, the authentication operations, the thirteen device and live-snapshot operations, the eight session operations, the two analytics operations and the five consent, privacy and retention operations; the other 14 are planned** |
| frontend-only (FE alone) | 7 | offline cache contract, user-defined goals, glanceable, responsive, accessible, explicit offline, premium visual |
| frontend work as part of a mixed class | 6 | pairing guidance, plain-language explanations, recovery guidance, last sync time, display units, guided onboarding |
| needs physical verification (PV) | 7 | discovery, pairing guidance, reconnection, battery information, signal-quality indicators, battery notifications, wearable alert behaviour |
| needs a firmware capability (FW) | 1 | history recovery after disconnection (device-side buffering) |
| roadmap (RM) | 1 | the same; custom-PCB features are not listed because that board has no firmware profile yet |

No requested feature is omitted. Features that P4 cannot support are listed with the reason.

## 3. Frontend state-mapping guide

| backend value | UI state | never show |
|---|---|---|
| `connection_state` `discovered`/`connecting`/`compatibility_checking` | "connecting" (with step) | live values |
| `compatible` | "connected, starting session" | - |
| `streaming` | live | - |
| `incompatible` | "not supported" + findings | a retry loop |
| `faulted` | "connection problem" + fault reason | live values |
| `reconnecting` / `disconnected` | "reconnecting" / "disconnected" + last seen | old values as current |
| `inference.state = valid`, `smoothed_alert = true` | "pattern detected" (model alert) | a percentage, "stress level", a diagnosis |
| `valid`, `smoothed_alert = false` | "no pattern detected in this window" | "calm", "relaxed", "healthy" |
| `withheld` | "no reading: <reason>" | "no stress" |
| `not_ready` | "warming up" / "calibrating" | "no stress" |
| `Freshness.stale` | value greyed with its age | the value as current |
| `Freshness.unavailable` | "no data" | 0 |
| `origin = simulated` / `device_synthetic` | persistent badge "simulated data" / "synthetic test data" | an unbadged chart |
| null numeric field | "not available" | 0 |
| gap `kind = gateway_ingestion_loss` (added 18 Dec 2026) | "not recorded by the gateway" with the count when known | a device or radio problem; an interpolated line |
| gap `kind = gateway_interrupted` (added 19 Dec 2026) | "the gateway stopped during this session: some data may be missing" (count unknown) | a confirmed loss or a count; a complete session; an interpolated line |
| `/health/ready` component `persistence` with `state = recovery_required` / `degraded` / `unavailable` | "history storage needs attention" (local service) | a device problem; a wearable disconnection as backend failure |

**Contract continuity (18 Dec 2026).** The gateway, ingestion and persistence milestone added no endpoint and
changed no planned operation. Two additive contract changes reach the frontend: `DataGap.kind` (and the gap kinds in
`LiveSnapshot`) gained `gateway_ingestion_loss` and `gateway_interrupted`, and `ComponentReadiness` gained an optional `state` (a lower-case
sub-state such as `recovery_required`, `degraded`, `initializing`, `internal_only` or
`physical_collection_not_authorised`). A client must treat an unknown gap kind as a gap and must not require
`state`.

## 4. Simulator design (planned; simulator and frontend handoff milestone)

**Principle.** The simulator produces **wire messages**, not domain objects. It builds DEVICE_INFO, SESSION_START,
INFERENCE, DEVICE_STATUS, EVENT and COMM_DIAG with the reference client's `build_message` and `build_fragments`,
and the test-only writers already verified against the golden vectors (`tests/_wire.py`). The messages go through
a `simulated` transport into the **same** `DeviceLink` gate, domain validation, ingestion and API as real
hardware. Only the radio is replaced.

**Isolation.** Every simulated message carries the SYNTHETIC flag. The transport kind is `simulated`, so the
records get origin `simulated`, and the gate rejects a simulated record without the flag
(`simulator_record_not_synthetic`). Simulated devices have their own `device_id`. The simulator profile uses a
separate database file. Simulated records can never be counted as physical observations or research data.

**Determinism.** A run is fully defined by (scenario, seed). Time is injected (the gate never reads a clock), so
the same run produces the same records, gaps and transitions. Physiological values come from the repository's
synthetic telemetry fixtures, never from WESAD participant data.

**Commands (planned):**

```powershell
cd software\backend
$env:AURALIS_BACKEND_PROFILE = "simulator"   # planned setting: this release refuses unknown AURALIS_BACKEND_* variables
.\.venv\Scripts\python -m auralis_backend serve
# then: GET /api/v1/simulator/scenarios ; POST /api/v1/simulator/runs {"scenario": "normal_session", "seed": 1}
```

| id | scenario | what the simulator does | expected backend outcome |
|---|---|---|---|
| S01 | `normal_session` | advertise, connect, P4 DEVICE_INFO, SESSION_START, 30 min of windows and status | `streaming`; records admitted with origin `simulated` |
| S02 | `pairing_failure` | the simulated transport reports a pairing/encryption failure before DATA subscription | `connecting → disconnected` with reason; no records |
| S03 | `incompatible_device` | DEVICE_INFO with a retired, unknown or mismatched identity (variants: Rev C code 2, as-designed P4 code 4, protocol 1.2, model digest ≠ Model D, missing GATT DATA) | `incompatible` with the expected finding; nothing admitted |
| S04 | `calibration` | warm-up, calibration progress, accepted and (variant) rejected calibration with flags | calibration states and events |
| S05 | `valid_non_alert` | valid windows with `smoothed_alert = false` | valid windows; analytics denominators |
| S06 | `valid_model_alert` | valid windows crossing OP1 with 4-of-5 smoothing true | alert episode in analytics; `model_alert` notification |
| S07 | `withheld_windows` | windows withheld for `hr_missing`, `ppg_contact`, `eda_flat` | withheld counts by reason; no decisions |
| S08 | `signal_degradation` | gradual PPG quality loss, then recovery | reasons appear and clear; signal-quality notification |
| S09 | `battery_decline` | `battery_mv` falling, `battery_state` `ok → low` | device-health notification; no percentage |
| S10 | `device_fault` | sensor fault raised, then latched fault after repeated resets | faults and `latched_fault` status; recovery guidance |
| S11 | `alert_inhibition` | model alert while inhibited (`not_calibrated`, `power_interlock`, `diagnostic_build`) | inhibit reasons shown; `actuator_commanded = false` |
| S12 | `duplicate_records` | re-sends an INFERENCE (same `tm_seq`) after a reconnect snapshot | deduplicated; duplicate counter |
| S13 | `missing_records` | skips transport and inference sequence numbers; SESSION_START reports missed counts | gap records of the matching kinds |
| S14 | `out_of_order_records` | delivers inference `n+1` before `n` (simulating gateway-side reordering) | both stored in device order; no spurious gap after the late record |
| S15 | `connection_loss` | drops the link mid-session for 2 min | `disconnected`, `disconnected_interval` gap with device duration |
| S16 | `reconnection` | link returns on attempt 3 | `reconnecting → connecting → … → streaming`, same boot |
| S17 | `device_reboot` | new `boot_id`, sequences restart | new recording session; `device_rebooted` transition; gap between boots |
| S18 | `gateway_restart` | the backend process restarts mid-run (test harness) | feed continues from the last committed `change_seq`; open connection re-assessed |
| S19 | `malformed_messages` | CRC errors, truncated bodies, unknown types, oversize fragments, then a burst beyond the error budget | counted protocol errors; `faulted` after the budget |
| S20 | `stale_history` | stops sending while connected, then resumes | freshness `current → stale → current`; no invented values |

Scenarios S01-S03, S12, S13 and S19 can already be expressed with the existing test harness (`tests/_harness.py`).
The gate tests use the same building blocks.

## 5. Handoff deliverables

| deliverable | status | where |
|---|---|---|
| machine-readable OpenAPI | **available** (planned operations marked) | `software/backend/contracts/openapi/planned-v1.json`, `implemented-v1.json` |
| WebSocket schemas | **available** | `contracts/asyncapi/realtime-v1.json`, `contracts/schemas/` |
| TypeScript generation instructions | **available** (below); generated types not committed | this section |
| example request and response payloads | **available** (synthetic) | `contracts/examples/rest/`, index `contracts/examples/index.json` |
| example real-time payloads | **available** (synthetic) | `contracts/examples/realtime/` |
| device and live-snapshot instructions | **available** (implemented 21 Dec 2026) | [frontend-device-integration.md](frontend-device-integration.md) |
| session history and annotation instructions | **available** (implemented 23 Dec 2026) | [frontend-session-integration.md](frontend-session-integration.md) |
| authentication instructions | **available** (implemented 20 Dec 2026) | [frontend-authentication-integration.md](frontend-authentication-integration.md); [application-api-contract.md](application-api-contract.md) section 1.1 |
| error-code catalogue | **available** | `contracts/catalogue/error-codes.json` |
| frontend state-mapping guide | **available** | section 3 |
| offline and sync behaviour | **available** (design) | [offline-synchronization-architecture.md](offline-synchronization-architecture.md) |
| simulator start-up commands | design | section 4 |
| backend start-up instructions | **available** | `software/backend/README.md` |
| supported-feature matrix | **available**; served as `list_feature_availability` (21 Dec 2026) | section 2; [frontend-device-integration.md](frontend-device-integration.md) section 3 |
| end-to-end integration examples | planned (with the simulator) | - |
| performance and security constraints | **available** | backend-architecture.md section 7; threat model |

**TypeScript types** (suggested tools; nothing is installed by the backend):

```powershell
npx openapi-typescript software/backend/contracts/openapi/planned-v1.json -o src/api/schema.d.ts
npx json2ts -i software/backend/contracts/schemas/ -o src/api/records/     # json-schema-to-typescript
```

Regenerate after every `export-contracts` change. The `x-implementation-status` field of each operation tells the
client whether it can be called. Generate the types of served operations from `implemented-v1.json`, which holds
them (`planned-v1.json` no longer lists the authentication, identity, ticket, device and live-snapshot operations).

**Constraints the frontend must respect:** request bodies ≤ 64 KiB; at most 4 WebSocket connections and 8 devices
per subscription; page size ≤ 500; tokens never in URLs or logs; `Cache-Control: no-store` honoured (no service
worker caching of API responses; the offline cache stores records by key under the user's control and is cleared
on deletion).
