# Test record: BLE communication and protocol v1.0 (2026-12-09)

| item | value |
|---|---|
| branch / baseline | `feature/ble-communication-integration` on `e443a2b` (uncommitted working tree) |
| design | [ble-communication-protocol.md](../ble-communication-protocol.md) |
| host | Windows 11, MSVC 2022 (`/W4 /WX /fp:precise`), Python 3.11 (project environment, read-only use; no file in it modified) |
| toolchain | arduino-cli 1.6.0, core esp32:esp32 3.1.3 (bundled BLE library 3.1.3, Bluedroid); core not changed |
| source digest | `0e750b6e` (after the acceptance-closure corrections; first record `e2302791`) |
| evidence class | HOST simulation, HOST measurement of test programs, and COMPILE only. **Nothing was flashed; no radio, pairing, encryption or client was exercised on hardware. No person was connected to anything.** |

## 1. Host C tests (`firmware/esp32/auralis_model_d/test/ble_tests.c`, simulated transport, SYNTHETIC signals)

| group | checks | result |
|---|---|---|
| protocol (CRC check value, writer bounds, null encoding, framing, version, record sizes and null rules, commands) | 20 | PASS |
| fragment (10 MTUs × boundary lengths, every reassembly rejection, timeout, wraparound) | 23 | PASS |
| fuzz (20,000 random / mutated fragments with buffer canaries; every 1-bit and 13,000+ sampled 2-bit CRC errors) | 4 | PASS |
| link (init failure, advertising back-off, security gating, legacy pairing, pairing outcome bound to its connection, timeouts, session start, unsubscribe, MTU, credits, congestion, failed completions, stalled messages, stale / superseded records, queue bounds, retries, second client, disconnect / reconnect, gap accounting, pairing window, 600 s sustained load) | 57 | PASS |
| commands (unencrypted writes, queries, all prohibited codes, all 256 codes vs executor, state-command policy, duplicates, rate limits, busy, malformed / version, partial timeout) | 25 | PASS |
| integration (production reliability / alert managers and pipeline; identical local behaviour with BLE failed, connected, dropping during calibration and during an alert, second client; interlock and withheld windows) | 8 | PASS |
| **total** | **137** | **137 / 137** |

Found and fixed during this work:
- **An executed command could lose its response.** When the 4-slot response queue was full of BUSY replies, a command that
  had already run got no answer. Now a command runs only when its response has a free slot.
- **Events lost at session end were not reported.** Events still queued when a session ended were not counted in the
  next SESSION_START's gap report. They are now counted.

Found and fixed in the acceptance-closure review (same day):
- **The pairing window could be bypassed.** `BLEDevice::setEncryptionLevel()` made the library call
  `esp_ble_set_encryption()` on every connection. In ESP-IDF v5.3.2 Bluedroid this runs `SMP_Pair()`, which marks the
  pairing as locally started, and the central's Pairing Request is then answered without `ESP_GAP_BLE_SEC_REQ_EVT`,
  the only place where the window is checked. Any unbonded central could have bonded with the window closed
  (source review; not observed on hardware). The call was removed; a static test forbids it.
- **A pairing outcome was not bound to its connection.** `AUTH_CMPL` was applied to whichever session was current, so
  a refused second client could mark an unencrypted session as encrypted (the attribute permissions still blocked
  data) or end a legitimate one. The transport now maps the peer address to its connection id.
- **Completion handling.** A notification completion with an error status was ignored, and a message stalled longer
  than the client's 2 s reassembly timeout was still finished. Both now abort the message (counted).

Sustained load (link group, mock stack, simulated time; not a measurement): 600 s at MTU 23, periods as in the
firmware, a 12-event burst every 45 s, congestion limiting the stack to ≤ 4 fragments per 1.2 s from 200 to 400 s.
309 records queued = 294 delivered + 8 superseded + 6 stale + 1 in flight; 114 / 120 inference windows delivered;
52 events refused by the full queue, counted; high-water 11 of 22; no loss after capacity returned.

## 2. Python tests (`tests/test_ble_communication.py`, 40 tests): PASS

C groups (with minimum check counts), golden vectors (21, of which 4 are invalid, decoded by the Python client;
the committed file equals the C encoder output), serial ↔ BLE parity (126 record pairs equal field by field and
valid against the v1 contracts), name tables (C == Python == schema enums), GATT registry == header, reassembly
rules, simulated loss / duplication / reordering, static safety scans (including: the device never initiates
security), and build-tool behaviour.

Adapter check, isolated environment (`software/ble-reference-client/.venv`, git-ignored; created with CPython 3.11.6;
the shared research environment was not used): `pip install -r requirements.txt` gave bleak 0.22.3, bleak-winrt
1.2.0, typing_extensions 4.16.0. `tests/test_bleak_adapter.py` 5 / 5 PASS: installed version equals the pin; scan
results built from bleak's own `BLEDevice` / `AdvertisementData`; `run_session` against a fake client at MTU 23 and
247 with every call bound against the real `BleakClient` signatures; only `get_comm_diag` written, with response;
CLI `--help`, `scan --help`, `connect --help`, `vectors`, `simulate` exit 0; bleak imported lazily. No radio.

## 3. Mutation (`python -m tests.embedded_mutation_check all`)

123 / 123 killed, none surviving: the 85 existing mutants (M 18, R 42, P 20, G 5) and 38 BLE mutants (B). The two
mutants first documented as equivalent were not equivalent under production behaviour and are now killed:
removing the clear at session end lets a command reassembled in the same pass as an unsubscribe still execute
(check `unsubscribe_discards_pending_command`); removing the snapshot age check queues an expired snapshot that is
then dropped and reported in COMM_DIAG as a stale drop (check `stale_latest_inference_not_replayed_at_session_start`
now asserts the counter).

## 4. Test tiers

| tier | result |
|---|---|
| `python -m tests.run_tests selfcontained` | discovered 343, selected 302, ran 302: 301 passed + 1 expected failure; failures 0, errors 0; 41 not selected (dataset 7, local artifacts 38 — overlapping markers); **PASS** (baseline: 262 = 261 + 1) |
| `python -m tests.run_tests full` | discovered 343, ran 343 in 555 s: 342 passed + 1 expected failure; failures 0, errors 0, **skips 0**; **PASS** (baseline: 303 = 302 + 1) |

343 = 303 existing tests + 40 BLE tests. The expected failure is the existing one, unchanged.

**Full tier prerequisites.** The same 542 restricted files (11,001,778 bytes) were used, under the earlier procedure:
- They were copied read-only from the research workspace into git-ignored paths. Every destination was first checked
  to be git-ignored, untracked and absent.
- Source and destination SHA-256 were equal for every file.
- After the run every copy was re-hashed (all unchanged) and deleted: 542 removed, 0 remain. The 7 directories the
  copy created were removed.
- Source hashes were re-checked: all 542 unchanged. The inventory was kept outside the repository.

This regression is local only: a fresh clone cannot reproduce it.

## 5. Firmware builds (0 warnings each; not flashed)

Historical record (source digest `0e750b6e`, before the P1 reconciliation). The Rev C rows describe the retired
provisional profile; the `xiao_esp32c3_revc` board id is now refused by `firmware_build.py`. Current figures (P4, the only
active perfboard profile): [perfboard-p4-hardware-integration.md](../perfboard-p4-hardware-integration.md).

| build | flash (B) | static RAM (B) |
|---|---|---|
| XIAO normal / diagnostic (BLE off) | 332,496 / 398,474 | 56,760 / 106,408 |
| DevKit normal / diagnostic (BLE off) | 342,840 / 397,568 | 65,152 / 114,968 |
| Rev C normal / diagnostic (BLE off) | 335,222 / 401,550 | 56,848 / 106,496 |
| Rev C all-confirmed override (compile only), BLE off | 355,994 / 415,396 | 57,232 / 106,728 |
| XIAO `--ble` normal / diagnostic | 1,140,620 / 1,200,218 | 87,324 / 136,964 |
| Rev C `--ble` normal / diagnostic | 1,143,282 / 1,203,298 | 87,412 / 137,052 |
| Rev C all-confirmed override `--ble` (compile only) | 1,162,504 / 1,215,482 (headroom 148,216 / 95,238 B of 1,310,720) | 87,780 / 137,268 |
| DevKit `--ble` normal | 1,228,532 | 88,244 |
| DevKit `--ble` diagnostic | stopped by the explicit `#error` (static DRAM overflow of 13,472 B found earlier at link time) | |

- **BLE-disabled builds:** flash grew by 98–124 B against the previous record, from the BLE line in the identity
  output. Static RAM is identical.
- **Reproducibility (final sources):** two `--clean` builds of the XIAO BLE configuration (`--board xiao_esp32c3 --ble`,
  both modes; all 85 object files of each mode rebuilt each time) gave byte-identical `.bin` and `.elf` files, also
  identical to the earlier incremental build of the build matrix.
  - Source digest `0e750b6e7ccc4e8dc82e88d5c14633627e686b185ce9a0e64824c6aaebee6d1d`.
  - HEAD `e443a2b` with uncommitted changes; `SOURCE_DATE_EPOCH` 1796738689 (HEAD commit time).
  - Same machine and checkout path. Another machine or path was not tried.
  - The epoch follows HEAD, so the hashes below are expected to change once the work is committed, while the source
    digest stays the same.

  | artifact | bytes | SHA-256 |
  |---|---|---|
  | normal `.bin` | 1,140,720 | `1820a30bf7ee8433b6fdf2c4012bb9b0391c97103c9c60634bad34ceeb6c3fbf` |
  | normal `.elf` | 12,100,460 | `c7f1b39c9e55a80e62df519333fef0cdbac3903b12aaf4bc093208f8aca2be09` |
  | diagnostic `.bin` | 1,200,320 | `519d2b739eddd0afa84e8aff468416efaacd9341ef975a560404f38f30b04feb` |
  | diagnostic `.elf` | 12,478,596 | `00f6fa54260986c5eea7ce249884c263202363c1c751918f4da62aeea4525c0c` |

- **Build matrix:** the manifests of all 16 build attempts of the matrix carry digest `0e750b6e` (15 successful with
  0 warnings, and the expected DevKit diagnostic `--ble` refusal).
- BLE-off builds at `0e750b6e` have exactly the sizes recorded at `e2302791`: the closure corrections reach only BLE builds.

## 6. Not run (physical)

The following are **NOT RUN**: advertising, pairing, bonding, encryption, MTU exchange, throughput, latency, loss,
reconnects, a second client on air, acquisition coexistence, run-time heap and current draw. They are listed as
steps B1–B24 in the hardware validation guide.
