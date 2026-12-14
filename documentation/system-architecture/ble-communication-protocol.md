# BLE communication: protocol v1.3 and peripheral design

Status: **implemented, host-tested and compile-verified; not run on hardware.** No device was flashed and no
radio, pairing, encryption, phone or PC client was exercised. Every physical result in this document is
**NOT RUN** until the BLE section of the
[hardware validation guide](../setup-guides/esp32-hardware-validation-guide.md#ble-communication-provisional) is
executed.

What BLE carries is the firmware's existing records: the inference status behind the serial telemetry v1 record,
the device-status v1 record (including the hardware object), state-transition events and communication counters.
The BLE code measures, filters, classifies and decides nothing. The score is an uncalibrated logistic-regression
logit for **lab-stressor (WESAD TSST) stress detection**: not a probability, not a clinical measure and not panic
or anxiety detection. A withheld or not-ready window carries no score and no decision.

| file | role |
|---|---|
| `firmware/esp32/auralis_model_d/ble_protocol.h` | constants, UUIDs, code tables, CRC, framing, fragmentation, bounded reassembly, commands (plain C) |
| `firmware/esp32/auralis_model_d/ble_records.h` | message bodies built from the existing records; transition detector for events (plain C) |
| `firmware/esp32/auralis_model_d/ble_link.h` | connection / session state machine, queues, scheduling, credits, command policy (plain C, no stack calls) |
| `firmware/esp32/auralis_model_d/ble_transport_esp32.h` | ESP32 binding: GATT server, security, callbacks into the link's bounded inbox (compiled only with `AURALIS_BLE_ENABLED=1`) |
| `firmware/esp32/auralis_model_d/test/ble_tests.c` | host tests, golden-vector and parity generators |
| `firmware/esp32/verification/ble_protocol_vectors_v1.json` | golden vectors (C encoder output) |
| `documentation/system-architecture/telemetry/ble-gatt-registry-v1.json` | machine-readable GATT registry |
| `software/ble-reference-client/` | Python reference decoder (standard library only), simulated and bleak transports, CLI |
| `software/ml-models/wesad_edge_model/tests/test_ble_communication.py` | test module (C groups, vectors, parity, tables, static safety, build tool) |

## 1. Build configuration

BLE is **off by default**: every existing build is BLE-free and keeps its behaviour. Enable it with

```
python firmware/esp32/tools/firmware_build.py --ble                       # XIAO ESP32-C3, normal + diagnostic
python firmware/esp32/tools/firmware_build.py --board xiao_esp32c3_p4_as_built --ble
```

`--ble` sets `AURALIS_BLE_ENABLED=1`, builds into `firmware/esp32/build/<board>-ble/` (the default artifacts are
never replaced) and adds a `communication` block to the manifest (BLE on/off, stack, library version, protocol
version, state-command default, security mode). `--define AURALIS_BLE_ENABLED=...` is refused. The build fails on
any warning; the manifest records whether warnings came from the sketch (`project`) or the core / bundled
libraries (`third_party`).

| macro | default | meaning |
|---|---|---|
| `AURALIS_BLE_ENABLED` | 0 | compile the BLE subsystem in |
| `AURALIS_BLE_STATE_COMMANDS` | 0 | 0: recalibration / dismissal over BLE are refused (`disabled_in_configuration`). 1: permitted only on a bonded **MITM-authenticated** link, which the current hardware (no display, no keypad) cannot establish, so they stay refused in practice |

Stack: the ESP32 Arduino core 3.1.3 bundles one BLE library (Bluedroid host, library version 3.1.3). NimBLE is not
enabled in the core's precompiled IDF, so no new dependency was added and the core was not changed.

**Not supported:** BLE in the *diagnostic* build on the classic ESP32 (DevKit). Its static DRAM overflows
`dram0_0_seg` by 13,472 B (the diagnostic build's buffers plus the Bluedroid controller's reservation); the
transport header stops such a build with an explicit `#error`. The DevKit *normal* build with BLE fits.

## 2. Architecture

```
 Bluedroid task (callbacks)                 loop() (single thread, existing pipeline)
 ───────────────────────────                ─────────────────────────────────────────────────────────────────
 GAP / GATTS events ──copy──► blk_post ──►  bounded inbox (16) ──► blk_service (once per pipeline pass, last)
 (connect, MTU, auth, CCCD,    (spinlock,                            ├─ ≤ 8 events, ≤ 1 command, ≤ 4 fragments
  write, confirm, congestion)   no work)                             ├─ session start / end, security timeouts
                                                                     ├─ command policy ──► hal.execute (2 existing paths)
 existing records ─────────────────────────► blk_offer_inference / blk_offer_event / blk_offer_status
 (inference status, reliability, alert,      (latest-value slots + bounded FIFOs; nothing buffered without a session)
  watchdog, hardware object)                 └─ blk__transmit ──► hal.notify (esp_ble_gatts_send_indicate, no confirm)
```

* Callbacks run in the Bluedroid task and only copy the event into the link's inbox under a spinlock. Everything
  else happens in `loop()`; the pipeline, reliability manager, alert manager, watchdog and actuator code are not
  called from the BLE task and are never blocked by it.
* `BLECharacteristic::indicate()` is not used (it blocks until the client confirms). Notifications are sent with
  `esp_ble_gatts_send_indicate(..., false)`, which copies the value and returns; `ESP_ERR_NO_MEM` is "busy, retry".
* The BLE code observes state only: `ble_records.h` takes `const` pointers to the existing records; the event
  detector compares snapshots. The tests check statically that the BLE headers contain no GPIO, actuator,
  watchdog, reliability-setter or alert-dismissal call.
* Failure of BLE initialisation (any step) leaves the link in `init_failed`; the device runs exactly as without
  BLE (host test: identical command trace with BLE failed, connected, dropping and refusing a second client).

### Connection states (`BLK_STATE_NAMES`)

| state | meaning |
|---|---|
| `off` | not started |
| `init_failed` | a transport step failed (reported on serial with the failing step); inert |
| `advertising` | advertising, no client |
| `advertising_backoff` | advertising start failed; retried after 1 s, doubling to 30 s (no busy loop) |
| `connected` | link up, not yet encrypted; closed if not encrypted within 30 s |
| `secured` | encrypted with LE Secure Connections, no subscription yet |
| `active` | encrypted and subscribed: a session runs and data flows |

One client at a time: a second connection is refused and counted; it never ends the first client's session.
Advertising restarts after a disconnect.

## 3. GATT

| item | UUID | properties | permissions | value |
|---|---|---|---|---|
| service | `7a3e0001-5c2b-4f8e-9d61-2b4c8e1f9a70` | primary | | |
| INFO | `7a3e0002-…` | read | read encrypted | one complete DEVICE_INFO message |
| DATA | `7a3e0003-…` | notify | read encrypted; CCCD read / write encrypted | fragments of device → client messages |
| COMMAND | `7a3e0004-…` | write | write encrypted | fragments of client → device commands (≤ 32 B per message) |

Advertising and scan response contain only the local name `Auralis` and the service UUID: no score, alert, battery,
serial number or other data. The Battery Service is not exposed (its characteristic is a percentage and no
validated battery percentage exists); the Device Information Service is not exposed (identity is in DEVICE_INFO).

## 4. Security model

| property | configuration (verified by the code and static tests; **physical behaviour NOT RUN**) |
|---|---|
| pairing | LE Secure Connections only (`ESP_LE_AUTH_REQ_SC_BOND`, `ONLY_ACCEPT_SPECIFIED_SEC_AUTH`); legacy pairing is rejected and the link closed |
| IO capability | NoInputNoOutput → **Just Works**: the link is encrypted but pairing is **not protected against an active man-in-the-middle** |
| bonding | bonded keys stored in NVS (stack default, up to 15 bonds); serial `B` (normal build) removes all bonds |
| pairing window | closed by default; opened **locally** on the device for 120 s (serial `b` in the normal build, `K` in the diagnostic build); requests outside it are refused and counted |
| who starts security | the **central** only. The device never sends a Security Request (no `setEncryptionLevel` / `esp_ble_set_encryption`): in Bluedroid a locally started pairing skips `ESP_GAP_BLE_SEC_REQ_EVT`, the only point where the pairing window is checked (see below). A central pairs (or, if bonded, re-encrypts) when it meets the encrypted attribute permissions; a link not encrypted within 30 s is closed |
| security state per connection | the pairing outcome (`AUTH_CMPL`, which carries the peer address) is mapped to its connection id; the outcome of a refused second client never changes or ends the current session |
| data before encryption | none: the session starts only on an encrypted, Secure Connections, subscribed link; INFO, DATA's CCCD and COMMAND need encryption at the ATT layer as well |
| state-changing commands | refused unless built with `AURALIS_BLE_STATE_COMMANDS=1` **and** the link is bonded with MITM protection (impossible on this hardware) |
| prohibited commands (0x20–0x2F) | always refused (`prohibited`), never reach any executor: actuator on, disable safety, clear latch, set model, excitation, finger EDA, motor parameters, bypass power interlock, skip calibration, GPIO, firmware / OTA, memory |
| custom cryptography | none; confidentiality and integrity come from the BLE link layer (AES-CCM). The CRC detects transfer errors only and is not a security mechanism |

Pairing-window enforcement on the pinned stack (Arduino-ESP32 3.1.3, ESP-IDF v5.3.2 Bluedroid; source review, not
run on a device): a Pairing Request from the central raises `ESP_GAP_BLE_SEC_REQ_EVT` (`smp_proc_pair_cmd`, peer-started
branch), which the BLE library answers with `esp_ble_gap_security_rsp(onSecurityRequest())`; `onSecurityRequest()`
returns true only while the window is open. If the device itself started security (`esp_ble_set_encryption` →
`SMP_Pair()` sets `SMP_PAIR_FLAGS_WE_STARTED_DD`), the same Pairing Request would be answered **without** that event,
i.e. outside the window. An earlier revision of this transport did exactly that through
`BLEDevice::setEncryptionLevel()`; it was removed and a static test now forbids it. Re-encryption by an already
bonded central uses the stored key and needs no window. Physical confirmation (B-tests) is required.

Threats and residual risks:

| threat | mitigation | residual risk |
|---|---|---|
| eavesdropping | link-layer encryption after LESC pairing | pairing itself is Just Works: an attacker present **during** the 120 s pairing window could MITM it |
| unauthorised client | pairing only while the local window is open; one client; encryption required | anyone with physical access to the serial port can open the window |
| active MITM during pairing | none possible without display / keypad (no numeric comparison / passkey) | accepted; this is why no state-changing command is enabled |
| malformed or hostile writes | exact-length checks, CRC, bounded reassembly (never allocates from a received length), timeouts, rate limit (burst 4, one per 250 ms), duplicate cache, 10 s interval between state commands | denial of service of the link itself (the device keeps running locally) |
| replay | link-layer encryption; request ids scoped to a session; duplicate cache | none at the application layer beyond the duplicate cache (not needed for read-only queries) |
| tracking | advertising carries no identifier beyond the name and service UUID | the BLE address type was not changed (resolvable private addresses: not verified) |
| interference with safety | BLE never calls the actuator, GPIO, watchdog or safety setters; failures leave local behaviour unchanged | none identified in host tests; physical confirmation pending |

## 5. Wire format

**Version 1.3** (perfboard P4 as-built reconciliation, 14 Dec 2026): three additive code-table entries and nothing
else — `board` code 5 = `xiao_esp32c3_p4_as_built` and `hw_revision` code 5 = `perfboard_p4_as_built` (the assembled
board: I²C GPIO5/10, LED GPIO2, no battery divider, no finger EDA); battery-state code 5 = `not_fitted` (the board has
no battery divider: a capability that is absent, distinct from `unknown`, a temporary failure, and from `low`, a
measured value); power-interlock bit 6 = `battery_not_fitted`. Code 4 (`xiao_esp32c3_p4` / `perfboard_p4`, the
as-designed P4 pin map) is retired: still decoded, refused at gateway admission, never reused. A `not_fitted` record
always carries a null battery voltage (`0xFFFF`), never 0, full or healthy, and DEVICE_INFO from the as-built board
never sets the `battery_voltage` capability. Every record layout, size, field order and CRC rule is unchanged; the
minor version byte is now 3; firmware 0.7.0; reference client 1.3.0. A 1.2 client rejects code 5 in DEVICE_INFO /
STATUS and the unknown battery code. Golden vectors: `ble_protocol_vectors_v1.json` (1.3, 22 vectors; new
`status_battery_not_fitted`; `status_power_interlock` now from the as-built board; `status_calibrating` from the
DevKit), `ble_protocol_vectors_v1_2_historical.json` (byte-exact 1.2 set, LF bytes,
SHA-256 `bea3a4e93f780bc766a4deeb296ba9facfc4b40cfbd424354ab861cfe68354bc`), and the 1.1 and 1.0 historical sets; all
four are decoded by the client tests.

**Version 1.2** (perfboard P4 reconciliation, historical): the only change from 1.1 is one new code in each of the two identity
code tables — `board` code 4 = `xiao_esp32c3_p4` and `hw_revision` code 4 = `perfboard_p4`. Code 3 (`xiao_esp32c3_p1`
/ `perfboard_p1`, the retired P1 perfboard) and code 2 (`xiao_esp32c3_revc` / `rev_c`) keep their meaning so 1.0 and
1.1 records stay decodable; neither is ever reused. Decoding a retired code is not admission: the gateway refuses
codes 2 and 3 (`retired_hardware_profile`, [ble-session-compatibility.md](ble-session-compatibility.md)). Every record
layout, size, field order and CRC rule is unchanged; the minor version byte is now 2. A 1.1 client decodes every 1.2
record except that it rejects the unknown code 4 in DEVICE_INFO / STATUS. Golden vectors: `ble_protocol_vectors_v1.json`
(then the 1.2 set; now kept as `ble_protocol_vectors_v1_2_historical.json`), `ble_protocol_vectors_v1_1_historical.json` (byte-exact 1.1 set) and `ble_protocol_vectors_v1_0_historical.json`
(byte-exact 1.0 set); all three are decoded by the client tests. Against the 1.1 set the 1.2 vectors differ only in the
header minor byte, the CRC, the two identity codes of the P4 status vector, the pin-profile text and `fw_version`
0.6.0; every length is unchanged.

**Version 1.1** (perfboard P1 reconciliation, historical): the only change from 1.0 is one new code in each of two code tables —
`board` code 3 = `xiao_esp32c3_p1` and `hw_revision` code 3 = `perfboard_p1`. Code 2 (`xiao_esp32c3_revc` /
`rev_c`, the retired provisional profile) keeps its meaning so 1.0 records stay decodable. Every record layout,
size, field order and CRC rule is unchanged; the minor version byte is now 1. A 1.0 client decodes every 1.1 record
except that it rejects the unknown code 3 in DEVICE_INFO / STATUS. Golden vectors: `ble_protocol_vectors_v1.json`
(1.1) and `ble_protocol_vectors_v1_0_historical.json` (byte-exact 1.0 set, still decoded by the client tests).

Compatibility matrix (host-tested with the reference client; no radio):

| combination | behaviour | evidence |
|---|---|---|
| pre-P1 firmware (1.0) → 1.3 client | every 1.0 record decodes as before; code 2 = `xiao_esp32c3_revc` / `rev_c` (historical) | `test_protocol_1_0_records_still_decode` (21 vectors, file byte-identical to the 1.0 set), `test_code_2_keeps_its_historical_meaning` |
| P1 firmware (1.1) → 1.3 client | every 1.1 record decodes as before; code 3 = `xiao_esp32c3_p1` / `perfboard_p1` (retired; refused at gateway admission) | `test_protocol_1_1_records_still_decode` (21 vectors, file byte-identical to the 1.1 set), `test_historical_vector_files_are_byte_exact` |
| as-designed P4 firmware (1.2) → 1.3 client | every 1.2 record decodes as before; code 4 = `xiao_esp32c3_p4` / `perfboard_p4` (retired; refused at gateway admission) | `test_protocol_1_2_records_still_decode`, `test_historical_vector_files_are_byte_exact` |
| as-built firmware (1.3) → 1.3 client | decodes; as built = code 5 / 5; battery `not_fitted`, voltage null | golden vectors (1.3), `test_as_built_status_reports_battery_not_fitted_never_a_value`, serial ↔ BLE parity |
| as-built firmware (1.3) → 1.2 client | DEVICE_INFO and STATUS raise `ProtocolError` (code 5 unknown); nothing is guessed | `test_historical_1_2_client_rejects_as_built_identity_explicitly` |
| P4 firmware (1.2) → 1.1 client | DEVICE_INFO and STATUS raise `ProtocolError` ("board code 4 unknown"); no board is guessed; records without an identity code decode | `test_historical_1_1_client_rejects_later_identity_explicitly` |
| P4 firmware (1.2) → 1.0 client | the same, for codes 3 and 4 | `test_historical_1_0_client_rejects_later_identity_explicitly` |
| DevKit / generic XIAO firmware (1.3) → 1.0 / 1.1 / 1.2 client | codes 0 / 1 are unchanged, so identity records decode | code tables unchanged below 5 (`test_as_built_codes_are_new_and_old_codes_unchanged`) |
| major version ≠ 1 | rejected: `unsupported_version` | vector `unsupported_major_version` |
| newer minor (1.x, x > 3) | accepted; trailing bytes ignored; unknown codes are still rejected | `test_unknown_type_and_newer_minor_are_tolerated` |
| unknown identity code (≥ 6) | rejected with `ProtocolError` (reported with kind `length` and the text "code N unknown"); no fallback name | `test_unknown_identity_code_is_rejected_not_guessed` |
| unknown message type | skipped and counted, not an error | vector `unknown_message_type` |
| discovery / version negotiation | none: the GATT registry states `protocol_version` 1.3; the client reads DEVICE_INFO (protocol major.minor) and checks the major only | `ble-gatt-registry-v1.json` |
| initial snapshot, reconnect, gap accounting, pairing window, encryption gating, read-only commands, queue accounting | unchanged by 1.1, 1.2 and 1.3 (only code tables and their length constants `BLP_BOARD_CODES` / `BLP_BATTERY_CODES` changed in `ble_protocol.h` / `ble_records.h`) | `ble_tests.c` link / commands / integration groups; BLE mutants (all killed) |

All integers little-endian. `float32` IEEE 754; a missing value (null) is the canonical NaN `0x7FC00000`, and any
non-finite value is sent as that NaN. Strings: length byte + ASCII, never truncated (too long = encoding error).

### 5.1 Message

| offset | size | field |
|---|---|---|
| 0 | 1 | major version (1) |
| 1 | 1 | minor version (0) |
| 2 | 1 | type |
| 3 | 1 | flags: 0x01 SYNTHETIC (generated test data), 0x02 SNAPSHOT (re-sent current state, not a new event), 0x04 DIAG_BUILD |
| 4 | 2 | body length |
| 6 | 4 | t_ms: device milliseconds when built (`millis()`, wraps after 49.7 days) |
| 10 | n | body |
| 10+n | 2 | CRC-16/CCITT-FALSE over bytes 0 … 9+n (poly 0x1021, init 0xFFFF; check value of "123456789" = 0x29B1) |

Maximum message 320 B (body ≤ 308). Receiver checks, in order: length ≥ 12, declared length = actual length, CRC,
major version. A different major version is rejected (`unsupported_version`). A newer minor version is accepted:
fields are only ever appended, receivers ignore trailing bytes they do not know and reject bodies shorter than the
v1.0 minimum. Unknown types are skipped (not an error).

### 5.2 Fragment

| offset | size | field |
|---|---|---|
| 0 | 2 | sequence (per session, starts at 0 with SESSION_START, wraps at 65535) |
| 2 | 1 | index (0 … count − 1) |
| 3 | 1 | count (1 … 20) |
| 4 | ≤ ATT_MTU − 7 | message bytes |

Payload per fragment = ATT_MTU − 3 − 4 (16 B at the default MTU 23; the device requests MTU 247 → 240 B). The
sender never exceeds the negotiated MTU. Reassembly (both directions, same rules): one message at a time, fragments
strictly in order; fragment 0 must carry the full 10-byte header; the declared length is checked against the fixed
buffer **before** anything is stored; an identical repeat of the previous fragment is ignored, a different one
discards the message (`conflicting_duplicate`); a new sequence number abandons a partial message (counted); a
partial message older than 2000 ms is discarded; a disconnect discards it. Error kinds: `BLP_STATUS_NAMES`.

### 5.3 Message types and bodies

| type | name | body (v1.0) | when |
|---|---|---|---|
| 0x01 | DEVICE_INFO | 45 B + strings (≤ 145) | INFO characteristic; session start; `get_device_info` |
| 0x02 | INFERENCE | 118 B | every completed window (5 s), current session only |
| 0x03 | DEVICE_STATUS | 234 B + pin profile string (≤ 274) | session start, every 10 s, `get_status` |
| 0x04 | EVENT | 16 B | each state transition (numbered `event_seq`) |
| 0x05 | COMM_DIAG | 128 B | session start, every 30 s, `get_comm_diag` |
| 0x06 | SESSION_START | 28 B | first message of every session |
| 0x07 | CMD_RESPONSE | 8 B | one per accepted-for-processing command |
| 0x40 | COMMAND | exactly 3 B | client → device |

**INFERENCE** (telemetry v1 semantics; offsets in the body):
`0 u32 tm_seq · 4 u32 window_index · 8 u32 window_end_ms · 12 u8 phase · 13 u8 cal_state · 14 u8 inference ·
15 u8 alert_state · 16 u32 cal_flags · 20 u32 reasons · 24 f32 logit (null unless inference = valid) ·
28 f32 threshold · 32 f32 hr_mean_bpm · 36 f32 eda_slope_rel · 40 f32 scr_count_rel · 44 f32 ppg_quality ·
48 i16 ppg_beats (−1 = null) · 50 u8 window_alert · 51 u8 smoothed_alert (0 / 1, 0xFF = null unless valid) ·
52 u8 actuator_requested · 53 u8 reserved · 54 f32 ppg_rate_hz (null if ≤ 0) · 58 f32 eda_mean_us ·
62 f32 eda_range_us · 66 f32 motion_sd_g · 70 12 × u32 health counters` (windows_total, windows_valid,
windows_withheld, windows_not_ready, alerts_raised, ppg_invalid_samples, eda_invalid_samples, bvp_filter_resets,
eda_filter_resets, cal_attempts, cal_rejections, cal_interruptions).

**DEVICE_STATUS** (device_status v1 semantics): reliability (0–16: state, inference_eligible, faults u16,
state_ms, transitions, illegal_transitions) · calibration (16–48: valid, last_outcome, last_invalidation,
progress_permille i16 (−1 = null), warmup_permille i16, last_rejection_flags, accepted, rejected, interrupted,
invalidations, recal_requests) · sensors (48–88: ppg / eda status codes, imu not-present flag, four counters per
sensor, imu read errors) · alert (88–132: state, actuator_permitted, policy_output, actuator_commanded, inhibit
u16, fresh_valid_windows, cooldown_remaining_ms (0xFFFFFFFF = null), eight counters) · watchdog (132–160) ·
reset (160–168: reason code, class, latched, consecutive_abnormal) · window_index i32 (168; −1 = null) ·
diagnostic measurements (172–184: skin temperature f32 + status, supply voltage f32) · hardware object
(184–233: board, revision, pins_confirmed, permission bits, EDA topology / excitation / fault / selects /
discarded / wrist_last_valid / finger, power sensed / usb / battery state / interlock active / interlock raw /
battery_mv u16 (0xFFFF = null) / interlock epoch, actuator backend / configured / fault / cap trips / stale
callbacks, LED pattern, button events i32 (−1 = null) / stuck) · pin profile string (≤ 40). The exact byte order
is `blr_status_body` in `ble_records.h`; the Python decoder (`decode_status`) is its executable mirror and the
tests prove the two agree.

**DEVICE_INFO**: protocol major / minor, build (normal / diagnostic), security level (1 = LESC Just Works bonded),
capabilities (17 bits, `BLP_CAP_NAMES`), max message, max fragments, source digest, model digest, boot id, reset
reason, board, hardware revision, window / step / status period / diag period seconds, calibration duration,
firmware name, firmware version, model configuration, feature specification, pin profile.

**EVENT**: `event_seq u32 · kind u8 · a u8 · b u8 · reserved · detail u32 · event_t_ms u32`. Kinds:
`reliability_state` (a → b), `alert_state` (a → b), `faults` (detail = previous << 16 | new), `calibration`
(a = outcome, detail = flags), `calibration_invalidated` (a = reason), `power_interlock` (a = active, detail =
reasons), `button` (a = 1 press / 2 release, detail = button sequence; a generic marker with no command semantics),
`actuator_fault` (a = fault code).

**SESSION_START**: `session_id u16 · first_session u8 · reserved u8 · reserved u32 · next_event_seq u32 ·
next_inference_seq u32 · disconnected_ms u32 (0xFFFFFFFF = first session) · events_missed u32 ·
inference_missed u32`. The missed counts include records produced while no session was active **and** records
that were queued but not delivered when the previous session ended.

**COMM_DIAG**: `link state u8 · mtu u16 · subscribed · encrypted · bonded · mitm · pairing window open` then 30
counters in `blk_counters` order (connections … inbox_overflows).

**COMMAND**: `cmd u8 · request_id u16` (exactly 3 bytes; anything else is `malformed`).
**CMD_RESPONSE**: `request_id u16 · cmd u8 · result u8 · detail u8 · reliability_state u8 · alert_state u8 ·
reserved`. A command that fails its CRC is answered with request_id 0xFFFF (its own id cannot be trusted).

### 5.4 Commands

| code | name | class | result on current hardware |
|---|---|---|---|
| 0x01 | get_device_info | query | `ok` + DEVICE_INFO (snapshot) |
| 0x02 | get_status | query | `ok` + fresh DEVICE_STATUS |
| 0x03 | get_comm_diag | query | `ok` + COMM_DIAG |
| 0x04 | get_snapshot | query | `ok` + DEVICE_INFO, DEVICE_STATUS, latest INFERENCE (≤ 10 s old, flagged SNAPSHOT), COMM_DIAG |
| 0x10 | recalibrate | state-changing | `disabled_in_configuration` (default) / `requires_authenticated_pairing`; when permitted: `rel_cmd_request_recalibration()` (the existing path), `refused_state` with its result as detail |
| 0x11 | dismiss_alert | state-changing | as above; `am_dismiss()` (the existing path; cool-down follows) |
| 0x20–0x2F | prohibited | prohibited | `prohibited`, never executed |
| other | | | `unsupported_command` |

Policy order: link authorised → rate (token bucket: burst 4, one token per 250 ms) → duplicate (last 8 request
ids of the session: answered `duplicate` with the original result as detail, never re-executed) → class →
configuration → MITM → 10 s between state commands → execution. A full command queue answers `busy`. A command is
executed only when its response has a free slot, so an executed command is never left unanswered (found and fixed
during this work). Results: `BLP_RESULT_NAMES`.

## 6. Session behaviour, queues and scheduling

* A session starts when the link is encrypted (Secure Connections) and DATA is subscribed. It sends, in order:
  SESSION_START, DEVICE_INFO, the latest INFERENCE as a SNAPSHOT (only if ≤ 10 s old), COMM_DIAG, and requests a
  fresh DEVICE_STATUS from the sketch. The sequence restarts at 0.
* Nothing is buffered while no session is active; produced records are only counted and reported in the next
  SESSION_START. History is never replayed: after a reconnect the client receives current state, not old windows.
* Priorities: session start > command responses > events > device info > inference > status > comm diag.
  Inference, status, info, diag and session start are latest-value slots (a newer record replaces an unsent older
  one, counted `dropped_superseded`); an unsent inference older than 10 s or status older than 5 s is dropped as
  stale (`dropped_stale`). Events (8) and responses (4) are FIFOs; overflow is counted, never silent.
* Flow control: at most 4 notifications handed to the stack and not yet completed. Bluedroid raises
  `ESP_GATTS_CONF_EVT` for **every notification** as soon as GATT has taken it (status of
  `GATTS_HandleValueNotification`; `bta_gatts_indicate_handle`, ESP-IDF v5.3.2), so a credit means "accepted by
  the stack", not "received over the air"; without a completion the credits return after 250 ms (counted
  `credit_timeouts`). The over-the-air backpressure is the stack's congestion event, which pauses sending. A busy
  stack is retried up to 8 times, then the message is aborted. A completion with an error status (the fragment was
  not sent) aborts the message it belongs to (`tx_failures`, `messages_aborted`). A started message whose next
  fragment has not gone out within 1.5 s is aborted (`messages_aborted`): the client discards a partial message
  after 2 s without a fragment, so finishing it would only waste capacity. Completions and pairing outcomes of
  another connection are ignored.
* Per `blk_service` call: ≤ 8 inbox events, ≤ 1 command, ≤ 4 fragments. Static memory: one `ble_link` (3,816 B on
  the 64-bit host; smaller on the 32-bit ESP32) plus the Bluedroid stack.

### Bandwidth: calculated budget (not a measurement)

Every number in this subsection is **calculated** from the encoder sizes and the firmware periods. Throughput,
latency, loss and connection parameters over the air are **NOT RUN**.

Sizes: message = 10 B header + body + 2 B CRC; each notification carries a 4 B fragment header and up to MTU − 7
message bytes (16 B at MTU 23, 178 B at MTU 185, 240 B at MTU 247), i.e. an ATT value of at most MTU − 3 bytes.

| message | bytes | fragments MTU 23 | MTU 185 | MTU 247 | generated |
|---|---|---|---|---|---|
| INFERENCE | 130 | 9 | 1 | 1 | every 5 s (one per window) |
| DEVICE_STATUS | 271–286 (286 with a 40-character pin profile) | 17–18 | 2 | 2 | every 10 s, on change, on request |
| COMM_DIAG | 140 | 9 | 1 | 1 | every 30 s, at session start, on request |
| EVENT | 28 | 2 | 1 | 1 | on transition |
| CMD_RESPONSE | 20 | 2 | 1 | 1 | one per command (≤ 4 burst, then ≤ 4/s) |
| SESSION_START | 40 | 3 | 1 | 1 | per session |
| DEVICE_INFO | 97 typical, ≤ 157 | 7 (≤ 10) | 1 | 1 | per session, on request |

Periodic load per 30 s (6 inference, 3 status at 286 B, 1 comm_diag; no events or commands):

| | MTU 23 | MTU 185 / 247 |
|---|---|---|
| notifications | 54 + 54 + 9 = 117 (3.9 /s) | 6 + 6 + 1 = 13 (0.43 /s) |
| message bytes (header + body + CRC) | 1,778 B (59.3 B/s) | 1,778 B (59.3 B/s) |
| of which record bodies | 1,658 B (55.3 B/s) | 1,658 B (55.3 B/s) |
| ATT values (message + 4 B per fragment) | 2,246 B (74.9 B/s) | 1,830 B (61.0 B/s) |
| framing overhead (vs bodies) | 35 % | 10 % |

The figure "≈ 80 B/s" used earlier is 3.9 notifications/s × 20 B, the ATT-value upper bound at MTU 23; the exact
periodic value is 74.9 B/s of ATT values, 59.3 B/s of messages, 55.3 B/s of record content. Link-layer, L2CAP and
ATT headers (≈ 11–14 B per notification on air) are not included.

Worst-case offered load is bounded by the queues, not by the client: at most 5 latest-value slots + 8 events +
4 responses + 4 decoded commands + 1 message in flight (MTU 23: ≤ 3 + 10 + 9 + 18 + 9 slot fragments, 16 event
fragments, 8 response fragments). A client polling `get_snapshot` at the rate limit (≤ 4/s) asks for far more than
any link carries; the excess is replaced in the latest-value slots (`dropped_superseded`), never queued.

Capacity (calculated bounds; the real value depends on the connection interval, the number of notifications the
two controllers exchange per connection event and the radio environment, all NOT RUN):

* firmware ceiling per `blk_service` call: 4 fragments;
* firmware floor if the stack never reported a completion: 4 credits per 250 ms = 16 notifications/s (each
  timeout counted);
* link layer: notifications per connection event ÷ connection interval, e.g. 1 per 30 ms ≈ 33/s, 1 per 50 ms = 20/s.

At MTU 23 the periodic load (3.9/s) is about a quarter of the credit-timeout floor and of a single-notification
50 ms connection; with a negotiated MTU ≥ 185 it falls to 0.43/s. The full workload is therefore expected to be
sustainable with a large margin, but this is an expectation from calculation, to be confirmed by the benchmark in
section 10.

Saturation, loss accounting and recovery (host simulation, `ble_tests.c` link group, `sustained_load_*`; mock
stack, simulated time, not a measurement): 600 s at MTU 23 with the periods above plus a 12-event burst every
45 s; 200–400 s with congestion limiting the stack to ≤ 4 fragments per 1.2 s (below the offered 3.9/s).
Result: 309 records queued = 294 delivered + 8 superseded + 6 stale + 1 in flight (exact identity); 114 of
120 inference windows delivered, the 6 others counted; 52 events refused by the full queue and counted; queue
high-water 11 of 22; every message counted as sent was reassembled by the client model; after capacity returned,
no further loss. Further checks: a stall longer than the client's reassembly timeout aborts the started message, a
failed completion aborts its message, both counted.

## 7. Canonical mapping to the serial records

`software/ble-reference-client/auralis_ble/protocol.py`:

* `to_telemetry(message, decoded_inference)` returns the `tm` object of the serial telemetry v1 record:
  `seq` = tm_seq, `t_ms` = window_end_ms, `provenance` = `synthetic` if the SYNTHETIC flag is set else `live`; every
  other field has the same key, value and null rule.
* `to_device_status(message, decoded_status, seq)` returns the `ds` object of the device_status v1 record
  (`seq` = the client's own counter, `t_ms` = message t_ms, `build` from the DIAG_BUILD flag). The diagnostic
  measurements (skin temperature with an uncalibrated NTC β, supply voltage) are BLE-only and returned separately
  under `diagnostic_measurements`; they are never model inputs and not clinical temperatures.

The parity test builds both records from the same state (126 record pairs across boot, calibration, valid, withheld
and alert windows, USB interlock, low battery, dismissal) and requires the decoded canonical record to **equal** the
serial JSON record field by field (floats as float32) and to pass the v1 contract validators
(`firmware/esp32/tools/telemetry_contract.py`).

## 8. Errors (client view)

| condition | client behaviour (reference client) |
|---|---|
| CRC / length / short body | message discarded, counted per kind |
| unsupported major version | discarded, counted; the client should stop and report the version |
| unknown type | skipped, counted (newer minor version) |
| sequence gap | counted as `sequence_gaps` / `messages_missed`; SESSION_START resets the sequence |
| reassembly error | partial message dropped, counted per kind; the next message starts fresh |
| command without response | expires after 3 s (`command_timeouts`) |

The backend gateway adds a stricter session-admission layer on top of this decoder (identity and capability checks, stale-state rejection, fail-closed findings, reconnect policy) and the rules for extending the protocol: [BLE session compatibility](ble-session-compatibility.md). It changes nothing on the wire.

## 9. Verification status

| evidence | status |
|---|---|
| host C tests (`ble_tests.c`: protocol 21, fragment 23, fuzz 4, link 57, commands 25, integration 8 = 138 checks; includes the 600 s sustained-load simulation) | PASS (MSVC, `/W4 /WX`) |
| Python tests (`test_ble_communication.py`, 48 tests) | PASS |
| bleak adapter check (`software/ble-reference-client/tests/test_bleak_adapter.py`, isolated environment, bleak 0.22.3 / bleak-winrt 1.2.0, CPython 3.11.6; fake client, real bleak signatures and data classes, CLI offline commands) | 5 / 5 PASS (no radio) |
| transport source review against the pinned BLE library and ESP-IDF v5.3.2 Bluedroid (pairing window, encryption gating, completion events, disconnect cleanup) | done; 2 defects corrected (device-initiated security bypassed the window; pairing outcome not bound to its connection) |
| golden vectors (21, incl. 4 invalid) decoded by the Python client | PASS |
| serial ↔ BLE parity (126 record pairs) and contract validation | PASS |
| mutation (`embedded_mutation_check ble`: 42 mutants, including the P4 code and minor-bump mutants; no equivalent mutants remain) | 42 / 42 killed |
| builds with BLE (XIAO, Rev C, Rev C all-confirmed override: normal + diagnostic; DevKit normal), digest `0e750b6e` (pre-P1, historical) | 0 warnings |
| builds with BLE for the P4 profile | see [perfboard P4 integration](perfboard-p4-hardware-integration.md) build table |
| DevKit diagnostic with BLE | not supported (static DRAM overflow 13,472 B; explicit `#error`) |
| radio, advertising, pairing, bonding, encryption, MTU exchange, notification throughput, reconnects, phone / PC client, coexistence with acquisition timing, heap use, current draw | **NOT RUN** |
| participant or person-connected testing | not permitted before IEC approval; none performed |

Measured resource figures (compile-time, linker; `firmware_build.py`, source digest `0e750b6e`, i.e. before the P1 reconciliation; the Rev C rows describe the retired provisional profile and are kept as history; current P4 figures are in the [perfboard P4 integration](perfboard-p4-hardware-integration.md) document), application
partition 1,310,720 B, 0 warnings in every build:

| build | flash B (no BLE → BLE) | static RAM B (no BLE → BLE) |
|---|---|---|
| XIAO normal | 332,496 → 1,140,620 (87.0 %) | 56,760 → 87,324 |
| XIAO diagnostic | 398,474 → 1,200,218 (91.6 %) | 106,408 → 136,964 |
| Rev C normal | 335,222 → 1,143,282 (87.2 %) | 56,848 → 87,412 |
| Rev C diagnostic | 401,550 → 1,203,298 (91.8 %) | 106,496 → 137,052 |
| Rev C all-confirmed override (compile only), normal | 355,994 → 1,162,504 (88.7 %; headroom 148,216 B) | 57,232 → 87,780 |
| Rev C all-confirmed override (compile only), diagnostic | 415,396 → 1,215,482 (92.7 %; headroom 95,238 B) | 106,728 → 137,268 |
| DevKit normal | 342,840 → 1,228,532 (93.7 %) | 65,152 → 88,244 |
| DevKit diagnostic | 397,568 → not supported (`#error`) | 114,968 → overflow 13,472 B |

Two clean builds of the XIAO BLE configuration at digest `0e750b6e` gave byte-identical `.bin` and `.elf` files for
both modes (same machine, checkout path and HEAD; hashes in the BLE test record). With BLE disabled
the builds grow by about 100–125 B of flash (the identity line that reports the BLE configuration); static RAM is
unchanged.

Bluedroid adds about 0.8 MB of flash and about 30 kB of static RAM; its heap use at run time is not known until
measured on the device (the diagnostic firmware's `k` record, `ble_status`, prints the free heap and the link counters; `n` prints the link status in the normal build). The
application partition is not changed by this work; if headroom becomes a problem, the options are a partition
scheme with a larger application slot (a deliberate, documented change) or a NimBLE-based core, both outside this
work.

## 10. Benchmark methodology (for the hardware stage)

Run only with the board on the bench, battery-powered or USB-powered **without any person connected**:

1. **Link establishment**: time from advertising start to first SESSION_START at the client (20 repetitions),
   pairing inside and outside the window, reconnect after power cycle with stored bonds.
2. **Throughput and loss**: 30 min at MTU 23 and at the negotiated MTU; client counts `sequence_gaps`,
   `messages_missed`, reassembly errors; device COMM_DIAG counters (`tx_retries`, `credit_timeouts`,
   `messages_aborted`, `dropped_*`).
3. **Latency**: window end (`window_end_ms`) to client receive time with a clock-offset estimate from paired
   timestamps; report median and 95th percentile; never present it as a physiological latency.
4. **Acquisition coexistence**: diagnostic firmware with a client connected versus no client: PPG `max_gap_ppg_ms`,
   EDA `max_gap_eda_ms`, progress-watchdog stalls, frame validity. Pass criterion: no new stalls and gaps within the
   existing reliability limits.
5. **Memory**: free heap and minimum free heap before init, after init, with a session, after 100 reconnects
   (`k` record).
6. **Robustness**: client out of range for 1 min, 100 rapid reconnects, second client, malformed writes
   (reference client fault injection), unpair / re-pair.
7. **Power**: current with advertising, connected idle, connected streaming (bench supply, no person).

Record results in the BLE table of the device results template; leave anything not measured as NOT RUN.
