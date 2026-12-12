# Test record: perfboard P1 hardware reconciliation (2026-12-11)

Scope: firmware, tests and documents reconciled with the perfboard assembly manual rev P1 (11 Dec 2026). Branch
`fix/perfboard-p1-hardware-reconciliation`, base `54f14a0`. Everything below is **host-tested and compile-verified
only**. No device was flashed, nothing was measured on hardware, and no person was connected to anything.

Design and findings: `perfboard-p1-hardware-integration.md` and `perfboard-p1-assembly-manual-correction-register.md`
(removed from the working tree after the P4 reconciliation; retrieve with
`git show 3437875:documentation/system-architecture/<file>`). Only these references were changed; the record is
otherwise as written.

Environment: Windows 11, CPython 3.11.6 (shared research environment, unchanged), MSVC host compiler (`/W4 /WX`),
arduino-cli 1.6.0, esp32 core 3.1.3, riscv32-esp-elf-gcc / xtensa-esp-elf-gcc 13.2.0 (esp-13.2.0_20240530).

## 1. Test tiers (run from `software/ml-models/wesad_edge_model`)

| command | result |
|---|---|
| `python -m tests.run_tests full` | discovered 362, selected 362, ran 362: 361 passed + 1 expected failure; failures 0, errors 0, unexpected successes 0, **skips 0**; **PASS** |
| `python -m tests.run_tests selfcontained` | discovered 362, selected 321, ran 321: 320 passed + 1 expected failure; failures 0, errors 0, unexpected successes 0; 41 not selected; **PASS** |

Baseline at `54f14a0` (same machine): selfcontained discovered 343, ran 302, PASS. The 19 added tests are P1
profile, safety, fixture, compatibility and sensitivity tests; no test was removed or weakened. The expected
failure is the existing, documented one (training PPG quality rule), unchanged.

**Not selected in selfcontained (41).** Markers from `tests/prerequisites.py`: dataset only 3; local artifacts only
33 (+1 that also needs the host compiler); dataset and local artifacts 4 (3 + 1 that also needs the host compiler).
So "dataset 7" and "local artifacts 38" **overlap in 4 tests**: 3 + 34 + 4 = 41. The 80 tests that need only the host
compiler run in both tiers.

**Full-tier prerequisites.** The established procedure was used: the same 542 restricted WESAD-derived files
(11,001,778 bytes; `results/reviewer_runs/**`, `results/metrics/features_w20.csv`,
`results/metrics/stepc_condition_order.csv`, `../wesad_baseline/out/features.csv`) were copied read-only from the
research workspace into git-ignored, untracked, previously absent paths, with source and copy SHA-256 equal for
every file. After the run every copy was re-hashed and deleted: 542 removed, 0 remain, 0 hashes changed (source or
copy), the 7 directories created were removed. The inventory was kept outside the repository. The WESAD dataset was
read in place by the dataset tests (not copied, not modified). This regression is local only: a fresh clone cannot
reproduce the full tier.

Other suites: BLE reference client bleak adapter check, isolated environment (`software/ble-reference-client/.venv`):
5 / 5 PASS (no radio).

## 2. Host C test groups

`perfboard_tests.c`: excitation 25, conversion 35, schedule 7, power 20, io 15, pipeline 4 (all PASS; exact counts
enforced by `test_perfboard_hardware.PerfboardHostGroups`). Unchanged groups (reliability, pipeline unit, BLE, glue)
pass inside the tiers above.

## 3. Mutation (`python -m tests.embedded_mutation_check all`)

146 mutants, **146 killed, 0 survived, 0 compile errors** (a mutant that does not compile counts as surviving).

| group | mutants | detection |
|---|---|---|
| pipeline unit (M) | 18 | behavioural: named C checks fail |
| reliability (R) | 42 | behavioural |
| perfboard (P: excitation and P1 conversion) | 30 | behavioural |
| actuator glue (G) | 5 | behavioural (faked ESP-IDF) |
| BLE (B) | 39 | behavioural |
| source-level (S, in place, restored and SHA-256-verified) | 12 | 3 behavioural (`retired_board_id_built`: build tool refuses; `client_cannot_decode_p1_revision`, `client_board_codes_renumbered`: Python decoder / tables); 4 compile-time contract (`retired_profile_accepted`, `wrong_profile_identity`, `motor_pin_without_confirmation`, `actuator_enabled_without_motor_confirmation`: compiled or preprocessed configurations); 5 static source contract (`finger_channel_excitable`, `motor_gate_left_pulled_up`, `p1_sketch_uses_fixed_divider_conversion`, `zero_hold_keeps_excitation_on`, `zero_retries_unbounded`: sketch code that needs ESP-IDF) |

Every kill names the intended test. Corrections made during this work: a mutant that removed the generation check
did not compile under `/WX` (unused parameter) and was rewritten; it then survived, which exposed a missing contract
check (`stale_generation_refused_even_with_late_timestamp`, added). The retired-profile mutant first replaced
`#error` by `#warning`, which MSVC in C++17 also rejects (equivalent mutant); it now removes the error. Two static
tests that caught their mutant only through an incidental exception now fail through explicit assertions. The
source-level run was repeated after these changes (12 / 12 killed); the other groups come from the complete run on
the same sources. After every run: no mutated text in the working tree (each in-place mutant restored and verified
by SHA-256; checked by search).

## 4. Firmware builds (compile only; not flashed)

Source digest `6be4d71b267d62e0151946442a19f075d378f8218f9eb207cc6aaa838af21896`, firmware 0.5.0, `--clean`, builds
run one at a time. Full matrix with flash, static RAM and headroom: `perfboard-p1-hardware-integration.md`, §8a (commit `3437875`).
0 warnings in every build. Expected refusals: DevKit diagnostic with BLE (`#error`, static DRAM) and
`--board xiao_esp32c3_revc` (migration message, exit 2).

Reproducibility: second `--clean` build of each configuration below, same machine, checkout path and HEAD;
`.bin` and `.elf` byte-identical (SHA-256):

| configuration | `.bin` SHA-256 | `.elf` SHA-256 |
|---|---|---|
| P1 normal | `a5c245ffaf9ac59ef8526a5c76238a15dc382bef2ad7232224aec97d327f4d75` | `82f0becc401205b5fa8f29ced76a055f18267eb2f784a4606d88f9480bfdc1c9` |
| P1 diagnostic | `eff808dfce4e18d0af08d0c1673b56f264cc55bdab52c9d07687aa6a2a3a76af` | `a851c8c92334b263034d48dc5737151d5885dd7b2a37a296f3c9bc038f9f1657` |
| P1 `--ble` normal | `4b669785a1e5283170e9454935b6d282c5c26d894829513101044680d7d052ea` | `0bba5f917dbb162c1ea3f8e6c04514c0c6233cff346021d9f05fb232397b5464` |
| P1 `--ble` diagnostic | `077b6d7e8deaff50065f06fc5b7dbe4ac61a38a1eb9769df15e7f85152ee3038` | `65cf1a758533d1155a18f68205c7feae576ede736fc13fbd15631f9353bd423f` |
| generic XIAO normal | `9c5a80a9d9ac315b1a1c6a68580a2ddf453e6a2754ebc55ae2c408bbb9702015` | `5fde82146e0c2c9592bd749976fc5db1b4202b897f9ab1a369f42b569e8919b9` |
| generic XIAO diagnostic | `38d6d35ecf8022828a41184b1e0bd85ab875fab703aeed8af485298c6c531fdc` | `3ed4c1575b1cc0d9746b31bdbf4ca4ab3b4974374333cae3ec848baacaea1d39` |
| generic XIAO `--ble` normal | `817f63c48c4366e459f92c3fb41a68f91ba0eac92e6547126dfa5817eb207168` | `ed4b6bda6469e912ddc35cc1164036d369968d93cbff1b0a77113c9374ce37eb` |
| generic XIAO `--ble` diagnostic | `89dc7dccf8ed8b6e95297e4c894bb879b32fe50bcf592b0f7d40be369ebdb138` | `58879660f6a5b4de3bc2da8030cac964243d5732a91f672eeba32c32cbe436fc` |

The artifact hashes depend on the source digest compiled into the firmware: they reproduce only from the same
sources (`git` working tree equal to the commit that carries this record) and toolchain. Reproduce with
`python firmware/esp32/tools/firmware_build.py --board xiao_esp32c3_p1 [--ble] --clean` and compare with the
`artifacts` entries of `firmware/esp32/build/<board>[-ble]/build_manifest.json` (the build folder is git-ignored and
not committed).

## 5. Integrity checks

- Frozen Model D and reference files (20 files: the Model D firmware headers `stress_lr_D_w30.h`,
  `auralis_features.h`, `inference_pipeline.h`, `inference_status.h`, `dsp_consts.h`, `signal_quality_checks.h`,
  `ppg_frontend.h`, `max30100_fifo.h`, `ppg_integrity.h`; `models/` calibration_procedure.md, feature_spec.json,
  metadata.json, roundtrip_windows.csv, stress_lr_D_w30.h / .joblib / .json, window.json; `src/stream_ref.py`,
  `features.py`, `feature_spec.py`): SHA-256 equal to the values recorded before any change.
- BLE protocol 1.0 golden vectors: `ble_protocol_vectors_v1_0_historical.json` is byte-identical to
  `ble_protocol_vectors_v1.json` at `54f14a0` (git blob `fa41d1c1635480d9da5fcd8770cd88d29f950508`).
- The original assembly manual PDF was read only (outside the repository; not modified).

## 6. Not run (physical)

Everything physical: wiring and pin map, resistor values, node voltages, ADC loading, settling, reset and boot pin
levels, motor-gate voltage (including after a forced panic), USB and battery sensing, motor, LED, button, radio, heap,
current draw. Listed with procedures in the hardware validation guide, section "Perfboard P1". No participant or
person-connected testing; none is permitted before IEC approval.
