# Test record: perfboard P4 as-built hardware capability reconciliation

Date: 14 Dec 2026. Branch `fix/perfboard-as-built-hardware-reconciliation`, starting from `main` = `origin/main` =
`72ed46a` (perfboard P4 reconciliation merged). Design and decisions:
[perfboard-p4-as-built-hardware-reconciliation.md](../perfboard-p4-as-built-hardware-reconciliation.md).

**Scope of this evidence.** Host tests, static checks, mutation checks and compilation only. No firmware was flashed,
no board was powered by this work, and no radio was used. Every physical result (wiring, boot levels, EDA node
voltages, GPIO2 at reset, GPIO21 fault loading, motor, charging) is **NOT RUN**. All data are synthetic or resistor
values; no person was involved and no participant data was used.

Source: *Auralis perfboard prototype: firmware hand-over*, 14 Dec 2026, 5 pages, 49,315 bytes,
SHA-256 `e26d61cfafd2a1352b9af58f6fed69225abb23a638e24aad0cba3bd54c324e4f`; every page read.

## 1. Baseline (verified before changes)

| item | baseline at `72ed46a` |
|---|---|
| backend | 554 tests passed; statement 97.38 % / branch 93.81 % (P4 record) |
| BLE protocol / firmware / reference client | 1.2 / 0.6.0 / 1.2.0 |
| active perfboard profile | `xiao_esp32c3_p4` (as designed) |
| research tiers | selfcontained 345 run; full 386 run |
| embedded mutation | 180/180 killed |
| backend mutation | 49/49 killed |

## 2. Integrity

| check | result |
|---|---|
| 20 protected Model D / pipeline files (SHA-256 list kept outside the repository, taken before any change) | **20/20 unchanged** after all runs |
| retained untracked artifact `results/metrics/embedded_gating_evaluation_summary.json` | SHA-256 `89ddce2b…c488b8` unchanged; untracked; not staged |
| model, threshold, features, calibration, dataset, splits, results | unchanged; no retraining |
| development environments (research, backend, client) | `pip freeze --all` identical before and after for the research and client environments; backend: only the editable client's metadata version moved 1.2.0 → 1.3.0 (same freeze output) |
| staged files | 0 |
| `git diff --check` | clean |

## 3. Firmware host tests (MSVC `/W4 /WX`, run by the selfcontained tier)

New or changed checks (all PASS):

| area | checks |
|---|---|
| EDA conversion (`perfboard_tests.c`, section 1b) | `as_built_handover_reading_formula_orientation` (A0 0.770 V, A3 3.294 V → 981,714.2857 Ω, exact to 1e-6), `as_built_handover_reading_through_frame_path`, `as_built_fixture_2M2_at_3v294_supply` (within 0.1 % of G) |
| power interlock without a battery divider (`perfboard_tests.c`) | `not_fitted_initial_reasons`, `not_fitted_never_permits_with_usb_absent`, `not_fitted_refuses_every_reading`, `not_fitted_state_distinct_from_unknown_and_low`, `not_fitted_usb_present_reports_both_reasons`, `not_fitted_bench_override_permits_but_reports`, `fitted_board_never_reports_not_fitted` |
| device-status records (`reliability_tests.c`, group `status-p4-as-built`) | 5 records (USB unknown, present, absent settling, absent, excitation fault): every record held, `not_fitted`, voltage null; validated by the reference validator and schema |
| BLE (`ble_tests.c`) | `as_built_board_and_revision_codes_are_5_and_retired_codes_kept`; vectors regenerated; serial ↔ BLE parity for as-built and DevKit statuses |
| pin rules and guards (`test_perfboard_hardware.py`) | exact documented pins; I²C exclusive; GPIO2 never an ADC input; GPIO6/7/21 never assigned (static_assert probes); GPIO21 released; no `pinMode` on the bus after `Wire.begin`; LED polarity; battery voltage never fabricated; finger, battery and power-sense flags refused; every retired P4 form refused; generic XIAO and DevKit profiles unchanged; hand-over reading in Python (exact 981,714 2/7 Ω; opposite orientation 674 Ω; forward model 0.76015 V at 1 MΩ) |

## 4. Embedded mutation (`python -m tests.embedded_mutation_check all`)

**207/207 killed, 0 survived** (baseline 180). Tree restored byte-exactly (in-place mutants of `board_config.h`,
`auralis_model_d.ino`, `firmware_build.py`, `telemetry_contract.py`, the client `protocol.py` and the schema).

| list | mutants | kill type |
|---|---|---|
| M pipeline | 18 | behavioural (C host harness) |
| R reliability | 42 | behavioural |
| P perfboard (incl. 5 new battery-interlock mutants) | 35 | behavioural |
| G actuator glue | 5 | behavioural |
| B BLE (incl. as-built code mutants, minor 3 → 2) | 42 | behavioural |
| MO motion | 22 | behavioural |
| S source (incl. retired-P4 / battery / finger `#error` removal, SDA → 6, LED → 21, VBAT → 2, NOT_FITTED 1 → 0, EXC_W → 9, GPIO21 pull-up, LED polarity, battery capability, `battery_fitted` forced, `pinMode` on SDA after `Wire.begin`, battery mV without a divider, validator rules, build-tool message, client tables, schema enums) | 43 | **static / compile-time**: killed by Python-level tests (preprocessor and compile probes, static source checks, table and schema checks), not by executing firmware behaviour |

Behavioural: 164. Static / compile-time: 43.

## 5. Firmware builds (arduino-cli 1.6.0, esp32 core 3.1.3, `--warnings all`; never uploaded)

Source digest `a2db47f4…ad527` for every build.

| board / configuration | normal: flash / static RAM | diagnostic: flash / static RAM | warnings |
|---|---|---|---|
| `xiao_esp32c3_p4_as_built` (`--clean`) | 339,108 / 56,976 B | 405,290 / 106,632 B | 0 / 0 |
| `xiao_esp32c3_p4_as_built --ble` | 1,147,294 / 87,540 B | 1,207,142 / 137,188 B | 0 / 0 |
| `xiao_esp32c3` (generic) | 335,620 / 56,864 B | 401,738 / 106,528 B | 0 / 0 |
| `xiao_esp32c3 --ble` | 1,143,878 / 87,428 B | 1,203,616 / 137,084 B | 0 / 0 |
| `esp32_devkit` | 345,400 / 65,264 B | 400,196 / 115,096 B | 0 / 0 |
| `esp32_devkit --ble` | 1,231,320 / 88,356 B | expected refusal: `#error` "BLE is not supported in the diagnostic build on the classic ESP32 (DevKit): static DRAM does not fit" | 0 |

Limits: flash 1,310,720 B, static RAM 327,680 B (compile-time figures, not runtime measurements). Headroom of the
largest build per board: as-built BLE diagnostic 103,578 B flash (7.9 %) and 190,492 B static RAM; DevKit BLE normal
79,400 B flash (6.1 %).

Expected refusals (all as intended): `--board xiao_esp32c3_p4`, `xiao_esp32c3_p1`, `xiao_esp32c3_revc` → exit 2 with
a migration message naming `xiao_esp32c3_p4_as_built`; `--define AURALIS_P4_AS_BUILT_FINGER_EDA_CONFIRMED=1`,
`AURALIS_P4_AS_BUILT_BATTERY_SENSE_CONFIRMED=1` and the retired `AURALIS_P4_WIRING_CONFIRMED=1` → compile error at
`board_config.h` lines 114, 118 and 109.

**Reproducibility.** Two clean as-built builds (`--clean`, normal and diagnostic): every artifact SHA-256 identical
(normal `54c31346…`, `165936bc…`; diagnostic `fd9102b3…`, `e98fb083…`), same source digest and model header
`05ecddfd…`.

## 6. BLE protocol and reference client

- Golden vectors regenerated from the C encoder: protocol 1.3, 22 vectors (new `status_battery_not_fitted`).
- `ble_protocol_vectors_v1_2_historical.json` = `git show 72ed46a:…/ble_protocol_vectors_v1.json`, LF bytes, SHA-256
  `bea3a4e9…68354bc`; 1.1 historical file unchanged (LF pinned in `.gitattributes`). 1.0, 1.1 and 1.2 records decode;
  1.0/1.1/1.2 clients reject code 5 explicitly; unknown code 6 rejected.
- Client adapter check (isolated environment, bleak 0.22.3): **5/5 OK** (no radio).

## 7. Backend

| check | result |
|---|---|
| `pytest` (development environment, final source) | **643 passed** (baseline 554; the identity-pair matrix grew from 5×5×3 to 6×6×4 combinations, plus new as-built, retired-P4 and battery-rule tests, plus the two session-gate regressions of §11) |
| coverage (branch mode, subprocesses combined; final source) | statement **97.46 %** (3,034), branch **94.28 %** (594); critical files (branch): `gate.py` **151/162 = 93.21 %**, `compatibility.py` 85/88 = 96.59 %, `settings.py` 23/24 = 95.83 %, `device_status.py` 89/90 = 98.89 %; `__main__.py`, `api/middleware.py`, `mapping.py`, `reconnect.py`, `stream.py`, `telemetry.py`, `lifecycle.py`, `observability.py` 100 %. Every critical file ≥ 92 % (§11). No coverage configuration or exclusion was changed |
| mutation (`tools/mutation_check.py`) | **58/58 killed** (M57–M58: §11; M50–M56 new: battery_voltage declared on the as-built line, retired P4 identity admitted, interlock released without a battery measurement, `not_fitted` from a board with a divider, null-voltage rule, `battery_not_fitted` reason, battery readings on a board without a divider); working tree unchanged (33 files hashed) |
| ruff, ruff format, mypy (strict), bandit | clean / clean / no issues in 33 files / exit 0 |
| contracts | regenerated; `export-contracts --check` exit 0; 44 operations, 39 paths, 31 schemas, 21 realtime messages; error catalogue unchanged |
| `check-config` | exit 0 (bind host 127.0.0.1) |
| fresh hash-locked environment (temporary, outside the repository; `--require-hashes --no-deps`; local packages editable) | rebuilt from scratch for the final source: 73 distributions, `pip check` clean, client 1.3.0; **643 passed in each of 3 consecutive runs**; ruff, format, mypy, bandit, contracts check and `check-config` clean; removed afterwards (the earlier environment gave 641 × 3 before §11) |
| runtime-only environment (README procedure; re-run because the local packages changed) | runtime lock + the two local wheels only, `pip check` clean; isolated imports of gate, compatibility and mapping; `KNOWN_PROTOCOL_MINORS (0, 1, 2, 3)`; `check-config` exit 0; removed afterwards |
| `pip_audit` | **reused**: lock files `requirements/runtime.txt` and `development.txt` unchanged from `main` (result of 13 Dec 2026: no known vulnerabilities) |

## 8. Research tiers (shared research environment, unchanged)

| tier | result |
|---|---|
| `python -m tests.run_tests selfcontained` | discovered 399, selected 358, ran 358; failures 0, errors 0, 1 expected failure (documented training PPG quality rule); **PASS** (an earlier run was interrupted by the user and is not counted) |
| `python -m tests.run_tests full` | discovered 399, selected 399, ran 399; failures 0, errors 0, unexpected successes 0, 1 expected failure, **skips 0**; **PASS** in 357 s (baseline 386 run) |

**Full-tier prerequisites (established procedure; writable copies).** The same 542 restricted WESAD-derived files
(11,001,778 bytes; `results/reviewer_runs/**`, `results/metrics/features_w20.csv`,
`results/metrics/stepc_condition_order.csv`, `../wesad_baseline/out/features.csv`) were copied from the research
workspace into previously absent, git-ignored, untracked paths (checked before copying; source and copy SHA-256 equal
for every file), left writable, and deleted after the run using an inventory kept outside the repository: **542
removed, 0 remaining, 7 directories created and removed, 0 copy hashes changed, 0 source hashes changed**; an
independent recheck against the inventory found 0 files and 0 directories present. The WESAD dataset was read in
place. A first attempt stopped at the pre-copy check (a line-ending defect in the check script itself, not in the
ignore rules) before any file was copied. This regression is local only: a fresh clone cannot reproduce the full tier.

## 9. Not run

Everything physical: pin continuity, R5/R6 disconnection, GPIO2 / GPIO8 / GPIO9 levels at reset, boot without USB,
GPIO21 fault loading, I²C levels at 400 kHz, EDA node voltages with fixtures, NTC calibration, motor driver and gate
behaviour, charging, BLE radio, pairing and throughput. No flashing. No person-connected or worn testing.

## 10. Verdict

**CONDITIONAL ACCEPT** for the software reconciliation (final source, after the closure review in §11). The
as-built profile is the sole active perfboard target, the missing battery sense fails closed, and every automated
check passes, including branch coverage of at least 92 % for every critical backend file. Conditions: the hardware
owner confirms the pin map and the gating items of the handoff (reconciliation document, sections 7 and 10).
Monitoring stays blocked on this board (P4-10), as do the motor (C11) and charging (P4-03). Nothing physical has
been run.

## 11. Closure review (final source)

**`gate.py` branch coverage.** The baseline count, 149/162 = 91.98 %, was reported rounded as 92.0 % and was below
the required 92 %. Two real paths of the session gate had no test. Two regression tests now cover them
(`tests/test_ble_gate.py`):

- `test_held_records_are_not_admitted_once_their_release_faults_the_connection`: records held before the
  assessment are released in order; when one exhausts the rejection budget and faults the connection, the record
  behind it is refused (`not_admitting`) and never admitted into a faulted session.
- `test_a_late_window_neither_rewinds_the_sequence_nor_invents_a_gap`: an out-of-order (non-snapshot) inference
  window is admitted without a gap, and the highest sequence is kept, so the next in-order window does not report a
  false gap.

Both are backed by mutants that only these tests kill: M57 (the counter rewinds on a late window) and M58 (held
records admitted after a fault). Result: 151/162 = 93.21 %. `gate.py` itself is unchanged; no coverage exclusion,
configuration or pragma was added.

**`.gitattributes`.** One rule was added: `firmware/esp32/verification/ble_protocol_vectors_v1_*_historical.json text
eol=lf`. It is needed because `test_historical_vector_files_are_byte_exact` compares the SHA-256 of each historical
vector file's bytes with the hash of its LF bytes, and this repository uses `core.autocrlf=true`. Verified in a
temporary clone (removed afterwards):

| checkout of `72ed46a` with `core.autocrlf=true` | 1.0 file | 1.1 file |
|---|---|---|
| without the rule (as at `72ed46a`) | CRLF, SHA-256 `b6f47481…` (**mismatch**) | CRLF, 9,163 bytes, SHA-256 `31faba98…` (**mismatch**) |
| with the rule | LF, 8,921 bytes, `63deae7e…` (= recorded) | LF, 8,901 bytes, `08e9ad38…` (= recorded) |

Without the rule the test fails on any fresh Windows clone; the baseline passed only because those working copies
happened to be LF. Scope (`git check-attr` over every tracked and new file): exactly the three historical vector files
(1.0, 1.1, 1.2), next to the existing LF rule for `round2_variants.py`. The current vector file and every other path are
unaffected. **Retained.**

**Blocker register.** P4-10, C11 and P4-03 are blockers; P4-01 is a gating condition for USB-detect confirmation, on
which excitation and the motor depend. The consolidated table with enforcement, evidence and closure needs is in the
reconciliation document, section 7. The register now maps the retired flag names to the as-built ones. No
restriction was relaxed.

**Reused evidence (source unaffected by the closure changes).** The closure changed only one backend test file, the
backend mutation tool and documentation. Firmware, client and research sources are unchanged, so these results stand:
embedded mutation (§4), firmware builds and reproducibility (§5), BLE and client (§6), research tiers (§8) and
pip-audit (locks unchanged).
