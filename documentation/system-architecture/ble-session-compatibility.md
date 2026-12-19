# BLE session compatibility: gateway assessment and admission

| item | value |
|---|---|
| implementation | `software/backend/src/auralis_backend/ble/` (`compatibility.py`, `gate.py`, `stream.py`, `mapping.py`, `reconnect.py`); the gateway service that drives it, `gateway/service.py`, and the bleak adapter `gateway/bleak_adapter.py` (18 Dec 2026, operational-internal) |
| wire protocol | [ble-communication-protocol.md](ble-communication-protocol.md) v1.3 (1.2 plus identity code 5 for the as-built P4 perfboard, battery state `not_fitted` and interlock bit `battery_not_fitted`; layouts unchanged) |
| decoder | the reference client `software/ble-reference-client/auralis_ble/protocol.py`, used unmodified; the gateway adds no second decoder |
| evidence class | **HOST only.** Deterministic tests with injected time and the golden vectors; the gateway over scripted synthetic transports and a substitute bleak module. No radio, no pairing, no device. |
| tests | `software/backend/tests/test_ble_compatibility.py`, `test_ble_gate.py`, `test_ble_stream.py`, `test_event_mapping.py`, `test_wire_writers.py`, `test_compatibility_policy_boundaries.py`, `test_record_identity.py`, `test_time_bounds.py`, `test_gateway.py`, `test_bleak_adapter.py`; mutants M01-M23, M26, M31, M37, M41-M47, M84-M87 in `software/backend/tools/mutation_check.py` |

## 1. What "compatible" means here

Protocol v1 (minors 1.0 to 1.3) has **no negotiation**. The device states what it is in one DEVICE_INFO message: on the INFO
characteristic, and again as the first message of every BLE session. It is never told what the gateway concluded.
Compatibility is therefore a **policy assessment of the declared identity by the gateway**. The gateway decides
whether it understands that declaration well enough to admit the device's records into application processing. It
is not an agreement between the two parties.

Three consequences follow:

- The gateway never claims a negotiated feature set. `CapabilityView.negotiated` in the planned API is the constant
  `false`.
- An assessment is valid only for the connection that produced it. Nothing learnt on one connection admits records
  on the next.
- The declaration is not authenticated. Encrypted Just Works pairing protects confidentiality against passive
  eavesdroppers but gives **no authenticated MITM protection**. A device that lies in DEVICE_INFO is detected only
  where the lie is internally inconsistent (section 4). See [backend-security-threat-model.md](backend-security-threat-model.md).

## 2. Session states

One `DeviceLink` per bonded peer. The states are `ConnectionState`. The allowed transitions are `gate.ALLOWED`,
and any other transition raises `IllegalTransitionError` before any state is replaced (regression test for a defect
found during this work: `connected()` used to replace the live connection before validating the transition).

```mermaid
stateDiagram-v2
    [*] --> discovered
    discovered --> connecting
    connecting --> compatibility_checking : link up + GATT profile
    connecting --> disconnected
    compatibility_checking --> compatible : assessment has no rejection
    compatibility_checking --> incompatible : any rejection / DEVICE_INFO timeout
    compatibility_checking --> faulted
    compatibility_checking --> disconnected
    compatible --> streaming : SESSION_START
    compatible --> faulted
    compatible --> disconnected
    streaming --> faulted
    streaming --> disconnected
    incompatible --> disconnected
    faulted --> disconnected
    disconnected --> reconnecting
    disconnected --> connecting
    disconnected --> discovered
    reconnecting --> connecting
    reconnecting --> disconnected
```

| state | meaning | records admitted |
|---|---|---|
| `discovered` | advertisement seen; nothing read | none |
| `connecting` | link being established | none |
| `compatibility_checking` | GATT profile checked; waiting for DEVICE_INFO (deadline 10 s) | none; decoded records held in a 16-entry buffer |
| `compatible` | assessment without rejection; waiting for SESSION_START (deadline 10 s) | none |
| `streaming` | inside a BLE session | yes, subject to section 5 |
| `incompatible` | assessment rejected; terminal for this connection | none; not reconnected automatically |
| `faulted` | a fault after admission (section 5); terminal for this connection | none |
| `reconnecting` | waiting for the next attempt (bounded back-off, section 7) | none |
| `disconnected` | no link | none |

## 3. Stale-state invalidation

Each `connected()` call creates a new `_Connection` object, which holds the stream, assessment, counters, deadlines
and buffer. The link keeps only the **last compatible identity**. It uses that identity to classify the next
connection (`BootTransition`), never to admit it:

| `BootTransition` | condition (current vs. previous compatible identity) | effect |
|---|---|---|
| `first_connection` | no previous identity | full assessment |
| `same_boot_reconnect` | same `boot_id`, identical declaration | full assessment (identity is re-read, never reused) |
| `device_rebooted` | different `boot_id`, same firmware and hardware | full assessment; device sequences restart; history gap recorded |
| `firmware_changed` | firmware name/version/digest or model identity differs | full assessment |
| `hardware_identity_changed` | board or hardware revision differs | full assessment |
| (refused) | same `boot_id`, **different** declaration (`identity_conflict`) | rejection `identity_conflict`: a conforming device cannot do this |

There are no cached capabilities. A capability, security level or record type admitted on one connection is not
assumed on the next.

## 4. Assessment rules (`assess_device_info`, `assess_gatt`)

The assessment is pure and deterministic, and it takes one complete DEVICE_INFO message plus an explicit
`CompatibilityPolicy`. Findings are either **rejections**, which make the connection `incompatible`, or
**warnings**, which are reported and change nothing else. The table is exhaustive (`compatibility.Finding`).

### 4.1 Rejections

| code | rule |
|---|---|
| `gatt_service_missing` | the AURALIS service `7a3e0001-...` is absent (checked before anything is read) |
| `gatt_characteristic_missing` | INFO (`7a3e0002`, read) or DATA (`7a3e0003`, notify) is absent |
| `gatt_property_missing` | a required characteristic lacks the property the gateway uses |
| `device_info_malformed` | framing, CRC or body decoding fails; wrong message type; body length differs from the exact length that the declared known minor defines |
| `device_info_timeout` | no DEVICE_INFO within 10 s of the link coming up |
| `unsupported_major_version` | major version is not 1 |
| `unsupported_minor_version` | minor newer than 1.3 under the default policy `known_only` |
| `version_header_mismatch` | the version in the body differs from the message header |
| `unknown_identity_code` | a board or hardware-revision code that no protocol table defines (the reference decoder refuses it); other undefined codes in the body are `device_info_malformed` |
| `invalid_identity_combination` | known codes that the firmware cannot produce together (e.g. a board with another board's revision, or the as-built P4 pair under protocol 1.0 to 1.2, where code 5 did not exist) |
| `retired_hardware_profile` | in every protocol minor: code 2, `xiao_esp32c3_revc` / `rev_c`, the retired provisional perfboard profile with a superseded EDA topology (its EDA values are not interpretable; not the future custom PCB that the project now calls "Rev C", which has no firmware profile and no identity code yet); and code 3, `xiao_esp32c3_p1` / `perfboard_p1`, the retired P1 perfboard, superseded by P4 (its confirmations do not carry over; rebuild for `xiao_esp32c3_p4_as_built`); and code 4, `xiao_esp32c3_p4` / `perfboard_p4`, the as-designed P4 pin map, superseded by the as-built board (other I²C and LED pins, no battery divider). The hardware line is reported as `retired_rev_c_provisional` / `retired_perfboard_p1` / `retired_perfboard_p4` |
| `undefined_capability_bits` | a capability bit above bit 16 under a known minor |
| `missing_mandatory_capability` | any of `inference`, `device_status`, `events`, `le_secure_connections` not declared |
| `unsupported_configuration` | `finger_eda` declared (disabled on every supported profile); `battery_voltage` declared by the as-built P4 perfboard (`perfboard_p4_as_built` has no battery divider) |
| `unknown_security_level` | a security level code the protocol does not define |
| `inconsistent_security_declaration` | state commands (`cmd_recalibrate`, `cmd_dismiss_alert`) declared on `lesc_just_works_bonded`; the firmware never does this |
| `message_limits_exceed_gateway` | the device's maximum message or fragment count exceeds 320 B / 20 |
| `unexpected_firmware` | firmware name is not `auralis_model_d` |
| `model_identity_mismatch` | model config, feature specification or digest is not the frozen Model D (`D`, `stepc-1`, `f52d357a`) |
| `window_contract_mismatch` | window / step / calibration is not 30 / 5 / 300 s |
| `build_flag_mismatch` | the DIAG_BUILD header flag disagrees with the declared build |
| `build_identity_required` | source digest 0 while the policy requires build identity (off by default) |
| `synthetic_data_on_physical_transport` | SYNTHETIC flag or `synthetic_source` on a physical link while the policy refuses synthetic device data (default) |
| `simulator_record_not_synthetic` | a simulated transport delivered a record without the SYNTHETIC flag |
| `identity_conflict` | same boot identifier, different declaration (section 3) |

### 4.2 Warnings

| code | condition |
|---|---|
| `gatt_command_channel_unavailable` | COMMAND characteristic absent: read-only queries unavailable; nothing else changes |
| `legacy_protocol_minor` | protocol 1.0 firmware (predates the perfboard profiles) |
| `legacy_hardware_target` | generic XIAO ESP32-C3 compile-test profile or the DevKit breadboard |
| `pin_profile_provisional` | pin profile is not one of the confirmed-wiring profiles (`perfboard_p4_wiring_confirmed`, `perfboard_confirmed`) |
| `diagnostic_build` | diagnostic firmware (actuator held off) |
| `build_identity_unknown` | source digest 0 (firmware not built by the build tool), policy does not require it |
| `security_level_not_verifiable` | MITM-protected bonding declared: the gateway cannot verify it and grants nothing on that basis |
| `capability_not_supported_ignored` | `raw_ppg_stream` declared: known, but no record contract exists; never surfaced |
| `newer_minor_version_accepted` | minor > 1.3 under the opt-in policy `allow_newer_minor`; only 1.3 fields are interpreted |
| `unknown_capability_bits_ignored` | capability bits unknown to the gateway under `allow_newer_minor` |
| `synthetic_device_data` | synthetic device data admitted under the opt-in policy; stored as origin `device_synthetic` |
| `boot_id_reuse_detected` | added at SESSION_START: a known `boot_id` whose device reports its first session again, or whose sequences went back. The records get a new boot generation; `boot_transition` becomes `device_rebooted` (section 7.1) |
| `device_time_regressed` | added at SESSION_START: only device time went back under a known `boot_id` (wraparound or reuse, not decidable). New boot generation; `boot_transition` unchanged |

### 4.3 Capability classes

Every capability that protocol 1.3 defines (the same 17 as 1.0 to 1.2) has exactly one class. A test requires the table to cover
`P.CAP_NAMES` exactly.

| class | capabilities | gateway behaviour |
|---|---|---|
| mandatory | `inference`, `device_status`, `events`, `le_secure_connections` | required before any physiological record is admitted |
| optional | `hardware_status`, `comm_diag`, `cmd_query`, `skin_temperature_uncalibrated`, `motion_diagnostic`, `battery_voltage`, `event_button`, `bonding_window` | used when declared, tolerated when absent |
| state command | `cmd_recalibrate`, `cmd_dismiss_alert` | never used by the gateway; must agree with the security level |
| refused | `finger_eda` | rejection |
| not supported | `raw_ppg_stream` | warning; never surfaced |
| provenance | `synthetic_source` | changes the data origin |

### 4.4 Policy

| setting (`AURALIS_BACKEND_...`) | default | alternatives |
|---|---|---|
| `BLE_MINOR_VERSION_POLICY` | `known_only` | `allow_newer_minor` (warnings above; only known fields interpreted) |
| `BLE_REQUIRE_BUILD_IDENTITY` | `false` | `true`: source digest 0 is a rejection |
| `BLE_ALLOW_SYNTHETIC_DEVICE_DATA` | `false` | `true`: bench fixture data is admitted as `device_synthetic`, never as `device_live` |

No setting can weaken a rejection in section 4.1 other than the three named here.

## 5. Admission rules (`DeviceLink`)

These rules are applied in order to every complete message:

0. A peer without the AURALIS GATT service and its required characteristics is incompatible before anything is
   read from it.
1. Before an assessment exists, decoded records go into a buffer of 16. If the assessment is compatible they are
   released through the rules below. If not, they are discarded (`pre_admission_discarded`). When the buffer
   overflows, the oldest record is dropped and the drop is reported as a `pre_admission_dropped` gap.
2. After a compatible assessment, records are admitted only inside a BLE session, after SESSION_START
   (`record_before_session_start` otherwise). If no SESSION_START arrives within 10 s, the connection faults.
3. Every admitted message must match the assessment: the same protocol minor, and the same SYNTHETIC and DIAG_BUILD
   flags. An in-stream DEVICE_INFO must equal the assessed identity. A DEVICE_STATUS `hardware` object must name the
   assessed board and revision. A mismatch **faults the connection** and nothing further is admitted.
4. A record type is admitted only if its capability was declared. For example, an INFERENCE from a device that did
   not declare `inference` is refused (`undeclared_record_type`), never interpreted.
5. Every record must pass the domain contract (`InferenceWindow`, `DeviceStatus`, `DeviceEvent`, ...;
   [backend-data-contracts.md](backend-data-contracts.md)). A violation rejects that record
   (`contract_violation`). Protocol errors and rejections each have a budget of 32 per connection. Exceeding either
   faults the connection.
6. A COMM_DIAG that reports an unencrypted link faults the connection (`link_not_encrypted`).

An unknown message type is refused (`unknown_record_type`). It is counted and never decoded by guesswork. A COMMAND
(0x40) arriving on DATA is refused (`unexpected_record_type`).

| fault (`FaultReason`) | trigger |
|---|---|
| `protocol_major_changed`, `protocol_minor_changed` | header version differs from the assessed one |
| `data_origin_changed` | SYNTHETIC flag differs from the assessment |
| `build_changed` | DIAG_BUILD flag differs from the assessment |
| `identity_changed_mid_connection` | an in-stream DEVICE_INFO differs from the assessed identity |
| `identity_inconsistent_across_records` | a status `hardware` object names another board or revision |
| `link_not_encrypted` | COMM_DIAG reports `encrypted = false` |
| `session_start_timeout` | no SESSION_START within 10 s of a compatible assessment |
| `protocol_error_budget_exceeded`, `rejected_record_budget_exceeded` | more than 32 of either on one connection |

## 6. Gaps

Gaps are first-class records (`DataGap`) and are never interpolated:

| `GapKind` | source |
|---|---|
| `transport_sequence_gap` | the per-session 16-bit message sequence skipped (same rule as `ClientSession`) |
| `device_reported_missed` | counters in SESSION_START / COMM_DIAG (records the device dropped) |
| `inference_sequence_gap`, `event_sequence_gap` | the device's own record sequence skipped within a boot |
| `disconnected_interval` | time without a session (`disconnected_ms` of SESSION_START) |
| `pre_admission_dropped` | buffer overflow before the assessment |
| `rejected_records` | records refused by rules 3-5 |
| `gateway_ingestion_loss` | received by the gateway but not durably stored: the per-connection notification queue overflowed (the worker disconnects deliberately, `gateway_backpressure`), or storage could not accept a batch (count known); never a device-side or radio loss |
| `gateway_interrupted` | the gateway stopped (killed, crashed, or a shutdown that could not commit everything) while the connection was open: records received after the last commit **may** be lost. Possible, not confirmed: `records_missing` is always null and no interval is given. If the same boot reconnects, the actual loss is measured exactly as an `inference_sequence_gap` or `event_sequence_gap` |

The device does **not buffer records while disconnected**. A disconnected interval is lost data, not delayed data
([offline-synchronization-architecture.md](offline-synchronization-architecture.md)).

## 7. Reconnection

`ReconnectPolicy` uses exponential back-off with base 1 s, factor 2, cap 60 s, at most 8 attempts and ±10 % jitter
(deterministic when given a seeded RNG). After the last attempt the link stays `disconnected` until the user or a
new discovery starts it again. An `incompatible` device is never reconnected automatically, because its declaration
will not change by itself. These values are provisional until the physical reconnect benchmark.

*Gateway service (implemented 18 Dec 2026, synthetic transports only):* one worker per explicitly added device (an
allow-list; discovery only reports peers and never connects). Every connection runs the documented sequence
through `DeviceLink`: link and GATT discovery, DEVICE_INFO read, assessment, notifications, SESSION_START. A
failed connect, GATT discovery, DEVICE_INFO read or subscription is a failed attempt under `ReconnectPolicy`; a
link loss is followed by bounded reconnection; an incompatible or faulted device is not reconnected
(`ble.reconnect_abandoned` when attempts run out). Every transport operation is time-limited. Each connection has
an epoch token: a callback of an earlier connection is dropped and counted. Stop is deterministic: stop
notifications, disconnect, drain what was received through the gate, record the closed connection.

### 7.1 Reused boot identifiers

`boot_id` is 32 random bits per boot, so a later boot can draw a value seen before. The link keeps a bounded
history (256 boots) of what it saw under each `boot_id`. At the SESSION_START of a known `boot_id`, evidence that
this is another boot (first session reported again, a sequence that went back, device time that went back) starts
a new boot generation, which becomes part of every record key and gap of that boot. The history is used only to
keep records apart; it never admits anything, and a new connection is still assessed from scratch. Rules and
limits: [backend-data-contracts.md](backend-data-contracts.md) section 4.1. Since 18 Dec 2026 the history (with the
last compatible identity) is stored per device and restored into the device's gate before its first connection
after a gateway restart.

## 8. What is not covered

- Nothing here has run against a radio, a bonded device or a real BLE stack. The backend's bleak adapter
  (`gateway/bleak_adapter.py`) performs link operations only (scan, connect, GATT profile, DEVICE_INFO read,
  notifications, disconnect) and leaves decoding to the reference client through `GatewayStream`. It does not wrap
  the reference client's `bleak_transport.run_session`, which decodes internally and would bypass `DeviceLink`. It
  is verified only against a substitute module and is unreachable in this release: physical discovery, pairing,
  connection and collection are refused in code (`PHYSICAL_COLLECTION_AUTHORISED = False`, not a setting).
- The gateway cannot detect a device that declares a consistent but false identity. The protocol carries no device
  authentication (threat model, T-BLE-2).
- The GATT profile is reported by the transport. Its correctness against a real peripheral is a physical
  verification item ([backend-verification-strategy.md](backend-verification-strategy.md)).

## 9. Protocol evolution rules for the gateway

- **The future custom PCB** ("Rev C", from January 2027: MAX30102, revised motion sensing) needs a **new** board
  and hardware-revision code, introduced in a new protocol minor and added to `IDENTITY_PAIRS` for that minor
  only. Code 2 is never reused, because records carrying it must keep meaning the retired perfboard profile. Until
  then the gateway rejects that board as `unknown_identity_code`, which is the intended fail-closed outcome.
- A new minor becomes known to the gateway only by adding it to `KNOWN_PROTOCOL_MINORS` together with its
  capability count, identity table and golden vectors (`tests/test_ble_compatibility.py` reads the firmware headers
  and fails when they disagree).
- A new record type is admitted only after it has a domain contract, a `RECORD_TYPE_CAPABILITY` entry and tests;
  until then it is `unknown_record_type`.
- Any change to the wire format needs explicit approval before implementation (the project's change rules). This
  milestone made none.

## 10. Historical decoding and live admission

Decoding and admission are separate steps with separate rules, and only admission produces records.

| | historical decoding | live admission |
|---|---|---|
| what it answers | what a stored or logged message says | whether a connected device's records enter the application |
| code | the reference client's decoder, unmodified | `assess_device_info` and `DeviceLink` |
| board code 2 (`xiao_esp32c3_revc` / `rev_c`) | decoded as that retired perfboard profile, so old logs and vectors keep their meaning | refused under protocol 1.0 to 1.3 with `retired_hardware_profile`; nothing of the device is admitted; never classified as P4 (codes 4, 5) or as the future custom PCB |
| board code 3 (`xiao_esp32c3_p1` / `perfboard_p1`) | decoded as the retired P1 perfboard, so 1.1 logs and vectors keep their meaning | refused under every minor with `retired_hardware_profile`, even when every other field is valid; never classified as P4 |
| board code 4 (`xiao_esp32c3_p4` / `perfboard_p4`) | decoded as the retired as-designed P4 perfboard, so 1.2 logs and vectors keep their meaning | refused under every minor with `retired_hardware_profile`; never classified as the as-built board |
| board code 5 (`xiao_esp32c3_p4_as_built` / `perfboard_p4_as_built`) | the current perfboard; battery state `not_fitted`, voltage null | admitted under protocol 1.3 only (and never with `battery_voltage` declared); under 1.0 to 1.2 it is `invalid_identity_combination` |
| future custom PCB | not representable until it has its own code | `unknown_identity_code` until a new minor adds that code |

Tests: `tests/test_compatibility_policy_boundaries.py` (codes 2, 3 and 4 decode; are refused under every minor; admit
nothing; the hardware-line enumeration has no member for a future board) and `tests/test_ble_compatibility.py`
(`test_retired_p1_profile_is_rejected_in_every_minor`, `test_a_retired_p1_record_otherwise_perfect_is_still_refused`,
`test_p4_codes_did_not_exist_before_v1_2`, `test_p4_is_the_only_perfboard_line_of_the_current_minor`).

## 11. Newer minors under `allow_newer_minor`

The default policy is `known_only`: a minor newer than 1.3 is rejected (`unsupported_minor_version`). The opt-in
`allow_newer_minor` relies on the protocol rule that a minor only appends fields. Under it:

| what the newer device sends | what the gateway does | evidence |
|---|---|---|
| fields appended to a known record | ignored; only the 1.3 fields are read, so the admitted record equals the 1.3 record | `test_newer_minor_appended_fields_are_ignored_not_interpreted` |
| a value outside a known field's enumeration (for example a new inference state) | the record is refused as a protocol error and counted; nothing is guessed | `test_a_value_the_gateway_cannot_interpret_is_refused_not_guessed` |
| a new record type | skipped as `unknown_record_type`; never admitted | `test_a_newer_record_type_is_skipped_never_admitted` |
| unknown capability bits | ignored, with the warning `unknown_capability_bits_ignored` | `test_ble_compatibility.py` (newer-minor assessment) |
| any record | carries its true `protocol_minor` in provenance; the report keeps `newer_minor_version_accepted` | `test_newer_minor_records_keep_their_true_minor_and_the_warning` |

What the gateway **cannot** detect: a newer firmware that changes the meaning of an existing field while keeping
its encoding valid. That would break the protocol's own rule, but it would be admitted silently, which is why the
policy is not the default and stays opt-in for bench use with a known firmware.
