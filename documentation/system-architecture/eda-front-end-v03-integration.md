# EDA front end v0.3 (ADS1115): integration dependencies

Branch `eda-ads1115-v0.3`, commit `df48fb6a75a21eff72ded6cbaa4633c441d71f2a` (2026-11-13), one commit on top of
`5e80c2f`. It is the confirmed target hardware baseline.

> **Update 2026-12-06.** The branch is merged into `main` (merge commit `bac56d4`). The embedded signal-quality
> pipeline (`embedded-signal-quality-pipeline.md`) replaces the MAX30100lib dependency listed under "Build
> dependencies" with its own register driver, so the sketch now uses no third-party library, and
> `test/afe_test.c` runs in `tests/test_embedded_pipeline.py` (merge prerequisite 4). The rest of this page is the
> pre-merge record.

## What it changes
| file | change |
|---|---|
| `firmware/esp32/auralis_model_d/auralis_model_d.ino` | ADS1115 acquisition, zero step, PPG stall watchdog, temperature readout |
| `firmware/esp32/auralis_model_d/analog_front_end.h` (new) | EDA conductance and thermistor conversions |
| `firmware/esp32/auralis_model_d/test/afe_test.c` (new) | host test of those conversions |
| `firmware/esp32/auralis_model_d/README.md` | v0.3 wiring and verification record |
| `hardware/bom/BOM.csv`, `hardware/electronics/draw_schematic.py`, `schematic_connections.png` | ADS1115, NTC, resistors |
| `software/ml-models/wesad_edge_model/{CLAUDE,NOTES,README}.md` | bench findings and design record |

Unchanged from `main`: the model header, `auralis_features.h`, `dsp_consts.h` and the front-end parity harness, so
`tests/test_synthetic_parity.py` covers the v0.3 model path as well.

## Checked on a PC on 2026-12-05 (scratch export; branch untouched)
- `test/afe_test.c`, compiled with MSVC: all 11 checks passed.

## Not reproducible from the repository
- The branch describes a run of the whole sketch against an emulated ADS1115 and pulse signal. The emulation code is
  not committed.

## Not verified
- The sketch has not been built with the ESP32 toolchain, and the ADS1115 circuit has not been built (as recorded on
  the branch). The current physical state must be confirmed with the teammate who holds the hardware.

## Merge prerequisites
Dry-run merges on 2026-12-05 (`git merge-tree`): the branch merges cleanly into `origin/main` at `24c2072`; against the
research integration change there is one textual conflict, in `NOTES.md`. `CLAUDE.md` and the module `README.md`
merge automatically.
1. The research integration change is on `main`.
2. Resolve `NOTES.md` by keeping both histories in date order (bench check 2026-11-12, v0.3 design 2026-11-13, research
   runs 2026-11-29, integration record 2026-12-05). The branch also edits one sentence of the 2026-11-12 section (GSR
   polarity); keep the branch wording.
3. Re-read the auto-merged `README.md` and `CLAUDE.md`, and update the sentences that say v0.3 is not merged (also in
   `implementation-status.md`).
4. Re-run `python -m tests.run_tests selfcontained`; add `afe_test.c` to `tests/test_synthetic_parity.py`.

## Build dependencies
- Arduino-ESP32 core and a board definition for the ESP32 DevKit (WROOM-32E); record the exact versions used.
- Library MAX30100lib (OXullo Intersecans), installed through the library manager; it is not vendored here. Check and
  record its licence before distributing binaries.
- No other sensor library: the ADS1115 and the motion sensor are read with `Wire`.

## Hardware dependencies
ESP32 DevKit, MAX30100 board with 2.2 kOhm pull-ups to 3V3, ADS1115, 330 kOhm and 10 kOhm 1 % resistors, 10 kOhm NTC,
two skin electrodes, MPU6500 (optional, not a model input), alert LED on GPIO25. Skin current is limited to about
10 uA by design; operate on battery only while worn, and do not measure while connected to mains-powered USB.
