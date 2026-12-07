# Test record: embedded reliability, calibration lifecycle and alert management (2026-12-07)

| item | value |
|---|---|
| branch / baseline | `feature/embedded-reliability-and-alert-management` on `41116e2` (uncommitted working tree) |
| design | [embedded-reliability-and-alert-management.md](../embedded-reliability-and-alert-management.md) |
| host | Windows 11, MSVC 2022 (`/W4 /WX /fp:precise`), Python 3.11.6 (project environment, read-only use, `PYTHONDONTWRITEBYTECODE=1`) |
| toolchain | arduino-cli 1.6.0, core esp32:esp32 3.1.3 (ESP-IDF 5.3) |
| evidence class | HOST and COMPILE only. **Nothing was flashed or run on a device.** |

Synthetic tests show that the code behaves as specified. They are not evidence about sensors, skin, physiology or
the actuator.

## 1. Host C tests (`firmware/esp32/auralis_model_d/test/`)

| program / group | checks | result |
|---|---|---|
| `reliability_tests` state | 31 | PASS |
| calibration | 24 | PASS |
| sensors | 13 | PASS |
| watchdog | 20 | PASS |
| alerts | 34 | PASS |
| actuator | 15 | PASS |
| integration (pipeline outputs bit-identical with and without the layer, 1800 s) | 2 | PASS |
| invariants (randomised fault injection, 6 runs × 1 h, 86,400 steps; 162 energised steps, 3,728 ready steps) | 10 | PASS |
| flat-ppg (characterisation) | 4 | PASS |
| **total** | **153** | **153 / 153** |
| `pipeline_unit_tests` (unchanged) | 110 | 110 / 110 |

The flat mid-range PPG characterisation (INFO lines; a known gap, not asserted):

- withheld 24.8 s after onset, reason `ppg_low_quality`;
- afterwards 18 VALID windows in 120 s from noise peaks, at a noise-derived heart rate of 119.1–135.3 bpm.

## 2. Mutation check (`python -m tests.embedded_mutation_check`)

**32 / 32 injected defects caught**: the 18 pipeline mutants (unchanged) and 14 new reliability mutants.

The new mutants:

- the actuator ignores its permission;
- `not_ready` does not inhibit;
- the continuous-on cap is removed;
- fresh evidence is reduced to one window;
- the cooldown is skipped;
- the rate limit is removed;
- READY without a calibration;
- READY during signal loss;
- the reset latch is removed;
- no exponential back-off;
- immediate loss detection is removed;
- prolonged EDA loss keeps the calibration;
- the watchdog is fed while stalled;
- the watchdog checks only one checkpoint.

The first run left `not_ready_does_not_inhibit` alive. The other permission bits always co-occurred in the scenarios,
so the tests could not see it. A direct check was added (`not_ready_alone_withholds_actuator`); the mutant is now
caught.

## 3. Python tests

| command | result |
|---|---|
| `python -m unittest tests.test_embedded_reliability` | 16 tests OK |
| `python -m unittest tests.test_device_verification` | 62 tests OK (60 before, +2: sensor recovery and watchdog static checks; the actuator static check was rewritten and is stricter) |
| `python -m src.device_status_fixtures --check` | PASS (22 records) |
| `telemetry_contract.py` on the 3 telemetry fixtures and the device-status fixture | 4 / 4 PASS |
| `python -m tests.run_tests selfcontained` | discovered 272, selected 231, ran 231; failures 0, errors 0, expected failures 1; **PASS** (before: 213 selected) |
| `python -m tests.run_tests full` (runner unmodified, restricted prerequisites present) | discovered 272, ran 272 in 311 s; failures 0, errors 0, **skips 0**, expected failures 1; **PASS** (before: 254) |

**Full tier prerequisites.** The same 542 restricted files as before (11,001,778 bytes) were used:

- They were copied read-only from the research workspace into git-ignored paths. Every destination was first checked
  to be git-ignored, untracked and absent.
- Source and destination SHA-256 were equal for every file.
- After the run every copy was re-hashed (all unchanged) and deleted; 542 were removed and 0 remain. The 7
  directories the copy created were removed. Source hashes were unchanged.
- The inventory was kept outside the repository.
- WESAD was read in place.

This regression is local only: a fresh clone cannot reproduce it.

**Environment note.** A first self-contained attempt used the system Python (`xgboost` not installed). It produced 23
import errors and 2 failures in modules this milestone does not touch. It was rerun with the project environment,
as in every earlier record. The result above is from that rerun.

## 4. Firmware builds (`python firmware/esp32/tools/firmware_build.py`, all 0 warnings, not flashed)

Source digest `a11d0834`.

| board / build | flash (B) | Δ vs `41116e2` | static RAM (B) | Δ |
|---|---|---|---|---|
| XIAO ESP32-C3 normal | 330,232 | +8,676 | 56,424 | +480 |
| XIAO ESP32-C3 diagnostic | 392,620 | +14,530 | 103,808 | +480 |
| ESP32 DevKit normal | 340,896 | +6,536 | 64,816 | +472 |
| ESP32 DevKit diagnostic | 393,064 | +10,848 | 112,376 | +480 |
| ESP32 DevKit normal, `-DAURALIS_DEVKIT_ACTUATOR_CONFIRMED=1` (compile variant, output outside the repository) | 341,108 | +212 vs DevKit normal | 64,832 | +16 |

- **Reproducibility:** two `--clean` XIAO builds gave byte-identical binaries for both builds.
- **Not runtime measurements:** these are compile-time figures. Runtime heap, stack and latency remain NOT RUN.
- **Not compiled:** the XIAO actuator-enabled variant was not compiled. It requires confirmed wiring and a
  non-negative alert pin, and neither is available (the compile-test profile has no actuator pin).

## 5. Integrity

These are byte-identical to `41116e2`:

- `stress_lr_D_w30.h` (SHA-256 `ef7e1b9c70fd7571...`, equal to `models/stress_lr_D_w30.h`);
- `dsp_consts.h`, `auralis_features.h`, `signal_quality_checks.h`, `ppg_frontend.h`, `eda_frontend.h`,
  `max30100_fifo.h`, `inference_status.h`, `analog_front_end.h`, `acquisition_schedule.h` and
  `device_reference_vectors.h`;
- `models/` and `firmware/esp32/verification/`;
- the telemetry v1 schema and its three fixtures.

`inference_pipeline.h` changed by +28 / −0 lines (three helpers; no existing line changed).

The follow-up in section 7 changed some of these files on purpose:

- `inference_status.h`: reason bit 17 added;
- `inference_pipeline.h`: the integrity hooks;
- `signal_quality_checks.h`: a comment only;
- `device_reference_vectors.h`: the digest;
- `verification/device_reference_v1.json`: the reason names, the `flat_ppg` host-golden windows and the digest.

`stress_lr_D_w30.h`, `dsp_consts.h`, `auralis_features.h`, `ppg_frontend.h`, `eda_frontend.h` and `models/` are still byte-identical.

No WESAD data, participant-derived value, restricted prediction or identifier is in the firmware, the fixtures or this
record.

## 6. NOT RUN

The following were not run:

- bench procedures R1–R8 (`esp32-deployment-and-validation.md` section 8.2): watchdog stall, reset latch, sensor
  unplug and replug, boot without a sensor, actuator off-timer, pin state during reset, and the PPG
  acquisition-integrity bench R8 (a)–(g) plus recovery eligibility;
- recovery with a real pulse (needs an IEC-approved protocol);
- all physical device stages of the hardware validation guide.

No device log exists for this firmware.

## 7. Follow-up: PPG acquisition integrity and false-ready prevention (2026-12-07)

**Root cause.** A flat mid-range PPG (static surface, sensor off the skin) passes the contact check and G1. Every
later PPG rule is scale-invariant:

- prominence is 0.3 × the window's own SD;
- the interval rules are relative to the window's own median.

So band-passed noise of any amplitude produced "beats" near the band centre. 9 of 10 synthetic noise windows passed
the frozen beat rules at 108–143 bpm.

**Correction.** `ppg_integrity.h`, in [design section 8.1](../embedded-reliability-and-alert-management.md):

- per 2.5 s block, pulse-band power must exceed the broadband noise variance (ratio > 1, design-derived);
- a failed block withholds windows for the 36 s PPG event horizon (reason `ppg_no_pulse_evidence`) and is a
  signal-loss event for the reliability layer.

Features, model, threshold, smoothing and the calibration criteria are unchanged.

| check | result |
|---|---|
| exact reproduction (seed 77, 120 s noise-only PPG): before → after | withheld 24.8 → 4.8 s; VALID windows 18 → 0; READY steps 342 → 0; actuator 0 → 0 |
| detection latency over every onset phase | worst 6.75 s (bound 7.5 s) |
| `reliability_tests` all groups | 197 / 197 PASS (flat-ppg 11, integrity 37) |
| `pipeline_unit_tests` | 110 / 110 PASS |
| mutation check | 43 / 43 killed (25 reliability, 11 of them on the integrity rule) |
| targeted Python modules (`test_embedded_reliability`, `test_embedded_pipeline`, `test_device_verification`) | 106 / 106 PASS |
| self-contained tier | 232 selected of 273, PASS, 1 expected failure |
| full tier (same 542 restricted artifacts copied with hash checks, then deleted by inventory: 0 left, sources unchanged) | 273 / 273, 0 skips, PASS, 1 expected failure |
| device reference regenerated (`device_reference_vectors --write`) | PASS. Only `flat_ppg` changed: 8 more windows withheld. Its old golden showed the bug: hr 128 bpm at quality 0.95–0.98 inside the flat segment |
| WESAD replay parity (15 subjects; integrity rule ported to the Python reference) | C VALID set == reference; 34,734 blocks, 0 failed, 0 within 1e-3 of the limit; minimum ratio 37.4; eligibility, features and decisions unchanged |

Builds (source digest `55905846`, 0 warnings, not flashed):

| build | flash (B) | static RAM (B) | change vs the reliability milestone |
|---|---|---|---|
| XIAO normal | 331,514 | 56,520 | +1,282 / +96 |
| XIAO diagnostic | 394,824 | 104,096 | +2,204 / +288 |
| DevKit normal | 342,156 | 64,912 | +1,260 / +96 |
| DevKit diagnostic | 394,688 | 112,664 | +1,624 / +288 |
| DevKit, actuator enabled (compile only) | 342,368 | 64,928 | +1,260 / +96 |

**Reproducibility.** Five consecutive clean XIAO builds (normal and diagnostic) were byte-identical, and so was one
more normal-only rebuild. One earlier clean XIAO build, the second of the session, had the same sizes but different
artifact hashes. Its cause was not identified, and it did not recur in a DevKit-then-XIAO repeat.

**NOT RUN:** bench R8 (a)–(g), recovery eligibility on the device, and recovery with a real pulse.

## 8. Correction: actuator off-timer fail-safe and manifest actuator status (2026-12-07)

Baseline `ce931c2`. Found by an independent read-only configuration review; both confirmed in the source.

**Causes.**

- `setAlertOutput()` ignored the result of `esp_timer_start_once()` and then drove the pin HIGH. Stop results were
  ignored too, and the pin write was not synchronised with the timer callback.
- `firmware_build.py` derived "enabled on GPIO25" from the pin number and build mode alone, although the firmware also
  needs `AURALIS_DEVKIT_ACTUATOR_CONFIRMED=1` (default 0). The firmware itself held the pin LOW.

**Correction.** `actuator_output.h` (design section 7). The manifest evaluates `AURALIS_ACTUATOR_ENABLED` with the
board's preprocessor and adds `builds.<mode>.actuator_config`; schema version 2 and all earlier keys are kept.

| check (host: synthetic, fake timer and pin) | result |
|---|---|
| sketch glue harness against the unfixed sketch (enabled build) | 9 of 10 scenarios FAIL, including HIGH after a failed arm |
| sketch glue harness after the correction | 10 scenarios (enabled) and 5 held configurations PASS |
| `reliability_tests` all groups | 224 / 224 PASS (new group `timer`: 27) |
| `pipeline_unit_tests` | 110 / 110 PASS |
| mutation check | 54 / 54 killed (11 new, on the output stage) |
| self-contained tier | 240 selected of 281, PASS, 1 expected failure |
| full tier | NOT RUN: no research code, data dependency or frozen file changed |

Builds (source digest `4fdb5a3f`, from the uncommitted tree, 0 warnings, not flashed):

| build | flash (B) | static RAM (B) | change vs `ce931c2` | manifest actuator |
|---|---|---|---|---|
| XIAO normal | 331,514 | 56,520 | 0 / 0 | no pin |
| XIAO diagnostic | 394,824 | 104,096 | 0 / 0 | no pin |
| DevKit normal | 342,156 | 64,912 | 0 / 0 | GPIO25 held LOW |
| DevKit diagnostic | 394,688 | 112,664 | 0 / 0 | GPIO25 held LOW |
| DevKit normal, actuator flag 1 (scratch copy, digest `61687386`) | 343,408 | 64,968 | +1,040 / +40 | permitted by configuration |
| DevKit diagnostic, actuator flag 1 (scratch copy) | 394,668 | 112,664 | not recorded before | GPIO25 held LOW |

Frozen model header, DSP constants, features, quality and integrity rules, calibration, reliability layer, models,
verification reference and telemetry schema: unchanged.

**Limits.** The off-timer is a software cut-off; real `esp_timer` dispatch, GPIO levels and the LED circuit are
unmeasured. With no person involved, calibration is rejected, so the LED-only bench cannot make GPIO25 go HIGH with
production firmware.

**NOT RUN:** all physical tests (R6, R7 included). Nothing was flashed.
