# Embedded signal-quality and inference-safety pipeline (ESP32, Model D)

Status as of 2026-12-06. Firmware folder: `firmware/esp32/auralis_model_d/`.

AURALIS detects **stress-like physiological patterns** learned from a laboratory stressor (WESAD, TSST). It does not
detect panic attacks or anxiety disorders. Its score (logit) is not a probability, and it is not a medical device.
**Nothing described here has run on the ESP32 or been validated on the physical prototype.** Every result below is
from a PC: host-compiled C code on synthetic signals, or replays of public WESAD recordings.

## 1. Purpose
The frozen Model D (logistic regression on `hr_mean`, `eda_slope_rel` and `scr_count_rel`, 30 s windows, 5 s stride,
float32, 4-of-5 smoothing) is unchanged. This layer decides **whether a window may be scored at all**, and it governs
the alert. It closes four gaps in the earlier firmware:

| earlier firmware | this pipeline |
|---|---|
| a missing heart rate was replaced by the training median and could still alert | the window is withheld (`hr_missing`); the median imputation in the model header is never acted on |
| contact was judged on the last 5 s of a 30 s window | every sample of the window, plus the filter settle time before it, must be valid |
| lost EDA contact fed zeros into the filters | invalid samples never enter a filter; filters restart and must settle again |
| inference on windows with too few valid observations | eligibility needs uninterrupted valid runs: BVP 36 s, EDA 70 s |

## 2. Architecture
```
MAX30100 FIFO --(sketch: Wire)--> max30100_fifo.h --> ppg_frontend.h ------------+  64 Hz grid samples
  (raw IR codes, overflow count, host read time)      clock, validity, polarity,  |  + acquisition status
                                                      resampling, G1 raw ring     v
ADS1115 codes --(sketch: Wire)--> eda_frontend.h --------------------------> inference_pipeline.h --> status record
  (supply, node, I2C errors per 250 ms frame)         uS, integrity checks     |  phases, calibration, gating,
MPU6500 |acc| --(sketch: Wire)---------------------------------------------->|  reasons, alert policy
                                                                              v
                                    auralis_features.h (unchanged feature arithmetic) + stress_lr_D_w30.h (frozen)
```
- **Portable C99 headers, no Arduino code**: every rule is host-compiled and tested. The sketch
  (`auralis_model_d.ino`) only moves bytes over I2C, keeps time with `esp_timer_get_time()` and prints the status.
- **Sensor independence.** `ppg_frontend.h` accepts raw optical samples from any FIFO sensor, through the configured
  nominal rate, full-scale code, contact level and polarity. MAX30100 specifics live in `max30100_fifo.h`.
- **One host clock.** PPG grid samples sit at `t = m x 15625 us` and EDA samples at `t = k x 250000 us` on the same
  monotonic clock, so the two channels stay aligned without assuming that the sensor's oscillator is accurate.

### Files
| file | content |
|---|---|
| `max30100_fifo.h` (new) | register map, configuration bytes, FIFO pointer and overflow arithmetic, IR decoding |
| `ppg_frontend.h` (new) | sample-rate estimate and lock, phase tracking, timing faults, per-sample validity, polarity, 64 Hz resampler, G1 raw ring, diagnostics |
| `eda_frontend.h` (new) | ADS1115 frame to one 4 Hz EDA sample in uS, integrity checks |
| `inference_pipeline.h` (new) | session phases, calibration rules, window gating, reason codes, alert policy |
| `inference_status.h` (new) | per-window status record, reason, calibration and state codes, diagnostic counters (integration interface) |
| `signal_quality_checks.h` (new) | thresholds with their sources, the G1 rule |
| `auralis_features.h` (extended) | validity-aware split API (`fe_push_eda_sample`, `fe_push_eda_invalid`, `fe_compute_window`, filter resets, run counters). The original `fe_push_eda` path is kept and is bit-identical (unit check `compat`) |
| `auralis_model_d.ino` (rewritten) | hardware glue: own MAX30100 register driver, ADS1115 scheduler, MPU6500, serial status, LED. Since 2026-12-06 also the diagnostic build switch and the EDA tick schedule (`acquisition_schedule.h`), see [esp32-deployment-and-validation.md](esp32-deployment-and-validation.md) |
| `stress_lr_D_w30.h`, `dsp_consts.h` | **unchanged** (byte-equality and SHA-256 asserted by tests) |
| `test/pipeline_unit_tests.c`, `test/pipeline_replay.c` (new) | synthetic unit checks; WESAD replay, emulated MAX30100 acquisition and the peak-tie harness |

## 3. MAX30100 acquisition
**Data-sheet facts used** (Maxim MAX30100 data sheet, analog.com, checked 2026-12-06):
- The FIFO holds 16 samples of 4 bytes. When it is full, new samples are lost and `OVF_COUNTER` (0x03) counts them, up
  to 15. The counter is cleared when a sample is popped.
- Registers: `FIFO_WR_PTR` 0x02, `FIFO_RD_PTR` 0x04, `FIFO_DATA` 0x05 (burst reads do not advance the address),
  `MODE` 0x06 (HR only = 0x02), `SPO2_CONFIG` 0x07, `LED_CONFIG` 0x09, `PART_ID` 0xFF = 0x11.
- 100 sps with a 1600 us pulse gives 16-bit data; FIFO data is left-justified (MSB in bit 15 at every resolution).
  With a 1600 us pulse only 50 and 100 sps are allowed.
- Each sample is IR MSB, IR LSB, RED MSB, RED LSB; in heart-rate-only mode bytes 3 and 4 are zero.
- RESET clears itself when the reset sequence is complete. `FIFO_WR_PTR` can be written only while `MODE[2:0]` is
  nonzero. Clearing WR, OVF and RD before a new conversion is recommended.
- I2C up to 400 kHz, 7-bit address 0x57 (0xAE/0xAF).
- **No sample-rate accuracy is specified**, so the delivered rate is measured.

**Driver.** MAX30100lib is no longer used. Its `readFifoData()` reads `(WR_PTR - RD_PTR) & 15` samples, which is 0 when
the FIFO is exactly full, so after one overflow it stops reading for good: the bench stall of 2026-11-12. It also keeps
the overflow counter private. The sketch now reads WR/OVF/RD in one burst, timestamps the read, and burst-reads the
available samples; a full FIFO is read completely. Removing the library also removes the GPL-3.0 dependency from the
firmware binary.

**Driver audit against the data sheet (2026-12-06, source level; software verification only).**

| item | finding |
|---|---|
| register map, configuration bytes | match the data sheet: SPO2 0x47 (HI_RES, 100 sps, 1600 us), LED 0x08 (IR 27.1 mA, red off), MODE 0x02, PART_ID 0x11; I2C at 400 kHz (the maximum) |
| byte order, justification | IR word from bytes 0-1, MSB first; 16-bit full scale 0xFFFF |
| pointer arithmetic | `(WR - RD) & 15`, as the data sheet's pseudo-code with wrap-around |
| full/empty ambiguity | WR == RD is read as full only when OVF > 0. Exactly full with nothing lost yet reads as empty for one poll; the next poll sees OVF >= 1 and the burst is discarded as an overflow. This needs a loop stall of at least 150 ms. A_FULL is not used |
| overflow recovery | burst discarded, rate baseline cleared, clock re-anchored, filter reset; OVF saturation (15) flagged as unknown loss |
| I2C errors | failed pointer read: counted, retried at the next poll (the timing check catches any gap); failed data read: counted and treated as a discontinuity (filter reset); 2 s without samples: re-initialisation. A 64-byte burst fits the 128-byte Wire buffer |
| clock estimation | least squares over (sample index, read time); the index is continuous within each baseline because every overflow or resync clears the baseline; unsigned index differences are wrap-safe |
| **defect found and fixed** | `ppgInit` wrote `FIFO_WR_PTR = 0` while MODE was 0 (no effect per the data sheet) and did not check that the reset completed. It now fails if the reset write or the self-clearing RESET bit fails, and clears WR/OVF/RD right after HR mode is set. After a successful reset the pointers were already 0 (POR value), so normal start-up was not affected. The fix is compile-verified only: the sketch is not host-testable |

**Not verified physically:** reset timing, FIFO behaviour over hours, the I2C error rate, the 400 kHz bus on the
prototype wiring (with the board's 1.8 V pull-ups overridden by 2.2 kOhm to 3V3), the delivered sample rate.

**Provenance and licences.** The register driver and `max30100_fifo.h` were written for this project from the data
sheet. MAX30100lib's source was read only to diagnose its FIFO stall; no code was taken from it, and only the generic
constant name `MAX30100_FIFO_DEPTH` coincides. The firmware binary links the Arduino-ESP32 core (including `Wire`,
LGPL-2.1) and ESP-IDF components (mainly Apache-2.0). Anyone distributing a binary must include those licence texts and
NOTICE files and, for the LGPL parts, allow relinking (for example by providing the object files). The repository
itself has no licence file.

**Sample clock** (`ppg_frontend.h`):
- **Rate.** Least-squares slope of (sample index, read time) pairs, one pair every 250 ms over the last ~30 s. No
  output before the first estimate (`lock_baseline_s` = 5 s).
- **Phase.** Each burst continues the previous sample times. The residual `t_read - t_newest`, expected in `[0, T)`,
  is steered toward `T/2` with gain 1/32.
- **Absolute time** is defined only to within one sample period. When reads are commensurate with the sample rate the
  sub-period phase cannot be observed. Measured on a simulated sensor: a constant 4.0 ms lag at exactly 4 samples per
  40 ms read. hr_mean depends only on relative timing.
- **Timing faults.** A residual outside `[-30 ms, T + 30 ms]` causes a resync: samples vanished, the sensor reset or
  the bus stalled. The next output carries `RESET` and is never interpolated across the gap.
- **Overflow** (`lost > 0`): the burst is discarded, the next burst re-anchors the clock, and the discontinuity time
  is recorded.
- **Implausible rate.** A measured rate outside nominal +-25 % (e.g. a sensor configured for 50 sps) stops output.

**Per-sample validity** (configuration values, not physiology):
- Contact is lost when `raw < 10000`. This is the bench value from the v0.3 sketch, "tune from the IR printout", and is
  **unvalidated**.
- Saturation is `raw >= full-scale code` (0xFFFF at 16 bit; left-justified codes for shorter pulse widths).
- A reconfiguration (re-initialisation, LED current or range change) is reported through `ppg_fe_note_config_change`.
- Each of these suppresses output and restarts the consumer's band-pass filter.

**Polarity.** The data sheet says only that counts are proportional to detected light; it states no sign relative to
blood volume. From reflectance-PPG physics, more arterial blood absorbs more light, so counts fall at systole; the IR
channel is therefore inverted (`invert_polarity = 1`). Unit checks on synthetic pulses confirm that the software
handles both settings (derivative skew > 0.5 inverted, < -0.5 raw). **The physical sign on the prototype is not
validated.** It must be confirmed on a bench recording, for example by checking that systolic upstrokes are steeper
than diastolic decays, before any physiological claim.

## 4. EDA front end (ADS1115)
- **Conversion.** One sample per 250 ms frame: the mean of ~25 node conversions (a boxcar against 50 Hz hum),
  ratiometric to the supply conversion of the same frame. `G = (Vs - V0) / (330 kOhm x V0)` in uS, the training unit,
  minus the zero level measured at power-on with the electrodes off.
- **Constants** come from the v0.3 schematic (330 kOhm series resistor, AIN3 = 3V3, PGA +-4.096 V).
- **Invalid frames:**
  - no supply conversion in the frame
  - fewer than 19 node conversions (75 % of nominal)
  - a code at the ADC rail
  - node voltage not strictly between 0 and the supply (open circuit)
  - conductance above zero < 0.05 uS (no contact; `EDA_MIN_US`)
  - conductance above zero > 100 uS (shorted; `EDA_US_MAX`)
- I2C errors are counted; they invalidate a frame only through the conversion-count and supply rules.
- **Validation status: the nonlinear conversion is unvalidated.** It is arithmetic from the schematic, tested on
  synthetic ADC codes only. A bench test with known resistors (100 kOhm to 10 MOhm across the electrode leads, plus an
  open-circuit zero) must confirm the uS values and the input-impedance offset.

## 5. Window gating
A window is produced every 5 s on the EDA clock once 30 s of EDA samples exist, valid or not, so the cadence never
drifts. It is **VALID** only if no reason bit is set. Otherwise it is **WITHHELD** (calibrated) or **NOT_READY**
(calibrating or not calibrated). The model decision of a non-VALID window is 0.

| bit | reason | rule | class |
|---|---|---|---|
| 0 | `not_calibrated` | no accepted calibration | design |
| 1 | `calibrating` | calibration in progress | design |
| 2 | `ppg_insufficient_data` | < 6 s settle + 30 s of uninterrupted valid BVP grid samples | design-derived |
| 3 | `ppg_contact` | contact loss within the last 36 s | acquisition integrity |
| 4 | `ppg_saturated` | ADC full scale within the last 36 s | acquisition integrity |
| 5 | `ppg_discontinuity` | overflow, timing resync or reconfiguration within the last 36 s | acquisition integrity |
| 6 | `ppg_stale` | no BVP sample within 250 ms of the window end | acquisition integrity |
| 7 | `ppg_flat_railed` | Step F G1 on the raw window at the sensor rate | verified (synthetic + WESAD) |
| 8 | `ppg_low_quality` | `ppg_quality` < 0.5 or < 15 beats | training rule (`features.py`) |
| 9 | `hr_missing` | hr_mean not computable | training rule (`predict.py` withholds) |
| 10 | `eda_insufficient_data` | < 40 s settle + 30 s of uninterrupted valid EDA | design-derived |
| 11 | `eda_invalid_sample` | invalid EDA sample within the last 70 s | acquisition integrity |
| 12 | `eda_flat` | raw EDA range < 0.005 uS | training rule |
| 13 | `eda_low` | raw EDA mean < 0.05 uS | training rule |
| 14 | `nonfinite_feature` | a feature not finite although its inputs were valid | defensive |
| 15 | `ppg_rate_implausible` | measured rate outside nominal +-25 % | acquisition integrity |
| 16 | `ppg_clock_unlocked` | no sample-rate estimate yet | acquisition integrity |
| 17 | `ppg_no_pulse_evidence` | a 2.5 s block whose pulse-band power did not exceed the broadband noise floor, within the last 36 s (`ppg_integrity.h`; added by the reliability milestone, see `embedded-reliability-and-alert-management.md` section 8.1) | acquisition integrity, design-derived |

**Classification of checks.**
- **Training-pipeline rules** are the same quality flags that `src/features.py` and `src/predict.py` apply. Tests
  assert that the constants are equal to the Python sources.
- **Verified (G1, flat/railed/clipped PPG)** caught 100 % of synthetic flat, railed and clipped windows and flagged 0 of
  17,292 real WESAD windows. Its false-flag rate on quantised 16-bit MAX30100 data is **not measured**.
- **Deliberately excluded: the Step F periodicity (autocorrelation) and HR-agreement checks (G2/G3).** They failed to
  reject band-limited noise with E4-derived thresholds and must be re-derived on prototype PPG against an ECG
  reference after IEC approval. A test asserts that they are absent from the firmware code. The known gap stays visible
  as the expected failure `test_KNOWN_LIMITATION_band_limited_noise_passes_ppg_quality`.
- **Design-derived settle times.** The BVP band-pass impulse response falls below 1e-4 of its peak by 5.23 s (slowest
  pole tau 0.62 s), so 6 s is used. EDA uses 5 x the 8 s EMA time constant = 40 s. Tests recompute both from the
  filter design.
- No threshold was tuned on WESAD or on prototype data.

Motion is not a model input. The window's SD of |acc| is reported as a diagnostic and is a rule only during
calibration. With the shipped weights, a heart rate of about 101 bpm alone crosses the window threshold, so exercise is
expected to cause alerts. **The pipeline does not prevent that.**

## 6. Calibration
- **Phases:** `WAIT_SIGNAL`, then `WARMUP` after the first valid EDA sample, then `CALIBRATING` after 60 s of
  uninterrupted valid EDA, started on the 5 s window grid, then `RUNNING` once a calibration is accepted.
- **Duration:** 300 s (1200 EDA samples, the model contract).
- **An invalid EDA sample during calibration** aborts it and returns to warm-up.
- **Rules, ported from `src/predict.py check_calibration`.** All failing rules are reported, whereas the Python version
  stops at the first. Rejection bits:
  - sigma 0 or not finite
  - raw EDA range < 0.005 uS
  - raw EDA mean < 0.05 uS
  - more than 50 % of calibration windows with unusable PPG
  - more than 25 % of calibration windows with motion > 0.1 g
  - a sigma more than 10x outside the WESAD range
- **Warning bits** (calibration still accepted):
  - sigma outside the WESAD range but within 10x
  - motion not checked (no IMU)
- **Unvalidated design rules:**
  - the 60 s warm-up
  - automatic retry after a rejection
  - recalibration on request (filters stay warm)
  - keeping an accepted calibration through brief signal loss while RUNNING
  - no fallback to an older calibration after a rejected recalibration

## 7. Alert policy (unvalidated design)
- Withheld and not-ready windows enter the 4-of-5 smoother as 0. An exhaustive unit check over all 32 histories
  confirms that such a window can never raise the smoothed decision.
- **ACTIVE** (actuator on) only on a VALID window whose smoothed decision is 1.
- **SUSPENDED_SIGNAL_LOSS** applies when an alert was active and windows become withheld. The actuator is off and the
  state is reported; it resolves only through a later VALID window, to ACTIVE or NONE.
- After a long loss the smoother history has emptied, so a new alert needs 4 of 5 valid positive windows.
- No cooldown and no minimum alert duration are added. **The persistence (4-of-5, the model contract) and the
  suspension behaviour are design choices that have not been validated with users or on prototype data.**

## 8. Integration interface (for later BLE, backend and UI work)
`auralis_inference_status` (`inference_status.h`) is published once per window. Fields:
- window index and end time (host microseconds)
- phase, calibration state and result bits
- inference state and reason bits
- the three model inputs, the logit (score, NOT a probability) and its threshold
- PPG quality and beats, raw EDA range and mean, motion SD, measured PPG rate
- window, smoothed and alert state, actuator command
- cumulative diagnostic counters

`AURALIS_REASON_NAMES` gives stable short names. None of BLE, backend or UI is implemented.

## 9. Verification (PC only)
Commands, run from `software/ml-models/wesad_edge_model`:
```
python -m unittest tests.test_embedded_pipeline -v          # unit groups, constants, peak ties, WESAD replay
python -m src.firmware_pipeline_parity --data <WESAD folder> # 15-subject parity (writes aggregate files only)
python -m src.firmware_gating_evaluation --data <WESAD folder> [--loso-dir <folder with final_predictions.csv>]
                                                             # retrospective gating effect, in-sample and held-out
python -m tests.embedded_mutation_check                      # each injected defect must be caught
python -m tests.run_tests selfcontained                      # whole self-contained tier
```
Sanitised outputs: `test-evidence/embedded-pipeline-test-record.md`.

Regression status (2026-12-06): the strict full tier passes 194/194 with 0 skips on the development machine, where the
restricted research artifacts were temporarily present (complete local regression). A fresh clone runs the self-contained
tier (153 tests, PASS); the strict full tier on a clone reports the 22 research-artifact tests as skipped, which it counts
as failure by design. See `test-evidence/embedded-pipeline-test-record.md`, section 4.

**Evidence classes.** These are different kinds of evidence and are not interchangeable.

| class | what it shows | sections |
|---|---|---|
| Host verification | the code does what its rules say, on a PC (synthetic signals, replay parity, mutation checks, compile) | 9.1-9.5 |
| In-sample evaluation | the effect of the gate on WESAD windows scored by the frozen all-subject model, which has seen those subjects (optimistic) | 9.6 |
| Held-out evaluation | the same comparison on the stored leave-one-subject-out predictions | 9.7 |
| Physical validation | behaviour on the prototype hardware and fingertip signals | none yet (section 12) |

### 9.1 Synthetic unit checks (110 checks, MSVC 2022 `/W4 /WX /fp:precise`): all pass
Groups:
- MAX30100 registers and FIFO (12)
- sample clock and resampler (27)
- G1 (9)
- ADS1115 frames (9)
- split-API bit-identity (1)
- window gating (21)
- calibration (17)
- alert policy (8)
- 12 h replay with faults (6)

Tolerances for the clock checks were derived from an error budget written into the test before evaluation. While
deriving it, two defects in the *test* were found and corrected before the first run:
- the synthetic pulse had a 3.3 % step at every beat boundary, which no interpolator can reproduce;
- absolute sub-period phase is unobservable with commensurate reads, so a constant lag of up to one sample period is
  now estimated and bounded.

Measured on the simulated sensor:

| scenario | rate estimate | constant lag | max error after lag (AC 300 counts) | bound |
|---|---|---|---|---|
| 100 sps, regular 40 ms reads | 100.0000 Hz | 4.0 ms | 1.39 counts | 9 |
| 103 sps, 40 +- 5 ms reads | 103.0057 Hz | 0 ms | 3.99 counts | 12 |
| 96 sps, 40 +- 5 ms reads | 95.9983 Hz | 0 ms | 4.24 counts | 12 |

Mutation check: 18 deliberately injected defects, each caught by at least one check. A first run found that removing
the BVP settle time went unnoticed, because every scenario also recorded an acquisition event. A check for a filter
restart without an event was added.

### 9.2 Real WESAD replay (15 subjects, 17,292 windows; aggregates only)
The C pipeline was replayed with WESAD BVP fed as 64 Hz grid samples, EDA as valid 4 Hz samples, and |acc| at 32 Hz. It
was compared with `src/stream_ref.py` in float32 and float64. Tolerances were fixed in
`src/firmware_pipeline_parity.py` before its first run. They are the existing firmware-vs-reference tolerances: hr 1e-3
bpm, eda_slope_rel 1e-4, scr_count_rel exact, z 1e-4, and 100 % decision parity on windows eligible in both.

| comparison | float32 reference | float64 reference |
|---|---|---|
| hr_mean max abs diff (17,291 windows) | 5.0e-7 bpm | 0.82 bpm (one beat lost to float32 rounding; documented effect) |
| eda_slope_rel max abs diff (15,914) | 2.0e-5 | 8.0e-6 |
| scr_count_rel max abs diff | 0 | 0 |
| logit z (imputing, as the reference) max abs diff | 1.9e-6 | 0.034 |
| NaN-pattern mismatches, any feature | 0 | 0 |
| window decision differences, windows eligible in both (15,259) | **0** | **0** |
| smoothed decision differences vs the same policy smoother | **0** | **0** |

**Safety-policy parity.** A Python re-implementation of the gating rules applied to the reference windows selects
exactly the same 15,259 VALID windows as the C pipeline (0 mismatches). All 15 calibrations are accepted by both, with
0 rejection-bit differences and the same 810 calibration windows. Two subjects differ only in the *warning* bit
"outside the WESAD range" (`AURALIS_CAL_WARN_SIGMA_OUTSIDE_WESAD`, bit 16). Their own `sigma_lp_cal` defines the WESAD
bound:
- the subject defining the **maximum** (1.3998007323 uS): the C value is the float32 number nearest the bound,
  1.3998007774. That is under 1 ulp above it, so the comparison in double flags it;
- the subject defining the **minimum** (0.0079266934 uS): the C value is 3.8e-7 (relative) below the bound, about 3
  float32 ulps of accumulation.

In both cases the less accurate float32 Python Welford (up to 1.1e-5 relative) lands inside. Acceptance tests only
`AURALIS_CAL_REJECT_MASK` (bits 0-15), and window gating never reads the warning bits. For both subjects the C and
Python valid sets are identical and all window and smoothed decisions agree. **No effect on
acceptance, eligibility or alerts.** The warning is reported as computed; a tolerance was not added because it would
change what the warning means.

**What the safety policy changes relative to the research evaluation.** The figures are separated from numerical
differences. On windows after calibration:
- The pipeline withholds 655 windows: `ppg_low_quality` 639, `eda_flat` 15, `hr_missing` 1. Reason counts overlap.
- The unrestricted reference raised a window alert on 282 of these.
- 367 reference smoothed alerts are not raised; none is added.

On the evaluation's 5,509 scored windows:
- The pipeline scores 5,394, withholding 68 of the 1,886 window alerts of the offline evaluation.
- Where it scores a window, it never disagrees with the offline decision.
- 109 offline smoothed alerts are not raised and 38 are raised that the offline table does not have. The 38 come from
  the device smoothing over every 5 s window, including unscored ones, versus the evaluation's gapped table (deviation
  D7, 44 windows in the reference itself), and from the withheld windows.

**The reported F1 therefore describes the unrestricted model, not this gated deployment.** Section 9.6 quantifies the
gating effect retrospectively (resubstitution only).

Equal-height peak ordering (deviation D1): on 120 quantised signals with ties, the C detector equals the Python
stable-order port in 120/120 cases and differs from scipy's argsort order in 53/120. On the float32 filtered WESAD
streams above, scr_count_rel is identical in all windows.

### 9.3 Emulated MAX30100 acquisition on WESAD BVP (measurement only, no pass criterion)
Each subject's 64 Hz BVP was cubic-spline re-sampled at 101.3 sps (1.3 % above the configured 100 sps; illustrative,
since the data sheet gives no accuracy). It was quantised to inverted 16-bit codes, read through a 16-sample FIFO every
40 +- 10 ms, and passed through `ppg_frontend.h` and the pipeline. The run had no timing resyncs, no overflows and no
saturated or contact-invalid samples, and the rate estimate was 101.30 Hz.

Against the float32 reference:
- hr_mean median absolute difference: <= 0.0034 bpm in every subject.
- Per-subject 95th percentile: <= 1.13 bpm.
- Single-window maximum: 17.5 bpm.
- VALID-set differences: 30 of 17,292 windows.
- Window-decision differences: 13 of 15,243 windows valid in both (0.085 %).

This measures the resampling and clock layer on real pulse shapes. **It says nothing about the physical sensor, the
fingertip site or skin contact.**

### 9.4 ESP32 build (compile only; nothing flashed)
Update 2026-12-06: builds now go through `firmware/esp32/tools/firmware_build.py`, which produces a normal and a
diagnostic build and a manifest. Current figures: normal 333,964 B flash / 64,344 B static RAM; diagnostic 381,136 B /
111,888 B; 0 warnings each. Details in [esp32-deployment-and-validation.md](esp32-deployment-and-validation.md),
section 3. The original figures for this branch follow.
- **Toolchain:** arduino-cli 1.6.0, core esp32:esp32 3.1.3 (xtensa gcc esp-13.2.0), FQBN `esp32:esp32:esp32`, default
  options, `--warnings all`.
- **Result:** 0 warnings. Flash 332,832 B (25 % of 1,310,720). Static RAM 64,312 B (19 % of 327,680). Clean rebuild
  after the driver initialisation fix.
- **No third-party library.**
- **Licences:** arduino-cli is GPL-3.0 (a build tool, not linked); the Arduino-ESP32 core including `Wire` is
  LGPL-2.1; ESP-IDF components are Apache-2.0. Check these before distributing binaries.

### 9.5 Measured versus estimated
| quantity | value | status |
|---|---|---|
| flash / static RAM of the sketch | 332,832 B / 64,312 B (was 325,936 B / 53,072 B with MAX30100lib and the old front end) | measured (compiler report) |
| state sizes on the host (x64) | `inference_pipeline` 9,608 B, `ppg_frontend` 9,944 B, `fe_state` 9,280 B | measured on PC; ESP32 sizes differ (32-bit) |
| stack and heap use on the ESP32 | none | not measured (the diagnostic firmware reports them; no device log yet) |
| per-window compute time, loop timing, I2C bus load on the ESP32 | none | not measured (diagnostic benchmarks defined in `esp32-deployment-and-validation.md` section 6; no device log yet) |
| MAX30100 delivered sample rate | none | not measured (no data-sheet figure); estimator checked on simulation only |
| PPG polarity, contact level, false-flag rate of G1 on MAX30100 data | none | not measured |
| EDA conductance accuracy (known-resistor test) | none | not measured |
| power consumption, battery life | none | not measured |

### 9.6 Safety gating, in-sample (WESAD replay; resubstitution, NOT a performance estimate)
`python -m src.firmware_gating_evaluation --data <WESAD folder>`. Definitions were fixed in the script before its first
run. The gate mask comes from the C replay and does not depend on any model.
- **Data and decisions:** the evaluation's 5,509 labelled scored windows (stress positive; baseline and amusement
  negative), the frozen Model D at OP1 with 4-of-5 smoothing, and the protocol metrics of `src/evaluate.py`.
- **Basis:** the frozen model was fitted on all 15 subjects, so these figures are optimistic and **not comparable** with
  the LOSO F1 0.762. Only the unrestricted-versus-gated difference is of interest, and section 9.7 repeats it held out.
- **Alignment check:** the unrestricted window decisions reproduce the stored resubstitution F1 (0.8227881333683381)
  exactly.

**Coverage** (scored windows the pipeline marks VALID):
- 5,394 of 5,509 (97.9 %): stress 96.2 %, non-stress 98.9 %.
- Across the 15 subjects: lowest 92.7 % of scored windows (median 98.4 %); lowest 79.5 % of a subject's stress
  windows (median 97.7 %); lowest 88.8 % of a subject's non-stress windows (median 100 %).
- Every withheld scored window failed the training PPG-quality rule (`ppg_low_quality`): 74 stress and 41 non-stress
  windows.

| pooled over 5,509 scored windows | sensitivity | specificity | precision | F1 | balanced acc. | FP windows | FA events/h |
|---|---|---|---|---|---|---|---|
| device smoother, unrestricted | 0.783 | 0.946 | 0.886 | 0.831 | 0.864 | 193 | 6.83 |
| device smoother, gated (operational; withheld = no alert) | 0.726 | 0.948 | 0.882 | 0.796 | 0.837 | 187 | 6.63 |
| offline evaluation smoother (research protocol) | 0.762 | 0.947 | 0.886 | 0.819 | 0.855 | 189 | 6.63 |
| eligible only (5,394 VALID): unrestricted smoother | 0.782 | 0.946 | 0.883 | 0.830 | 0.864 | 191 | 6.91 |
| eligible only: gated smoother | 0.755 | 0.947 | 0.882 | 0.814 | 0.851 | 187 | 6.70 |

- **Per-subject F1** (mean ± SD, subject-bootstrap 95 % CI): unrestricted 0.793 ± 0.249 [0.657, 0.892]; gated
  operational 0.756 ± 0.248 [0.621, 0.858].
- **Window level (no smoothing):** operational F1 0.823 → 0.805. On eligible windows the gated and unrestricted window
  decisions are identical.
- **Suppressed positive outputs (none added):** window level 62 stress windows (lost true positives) and 6 non-stress
  windows (avoided false positives); smoothed 109 stress and 6 non-stress.
- **Stress episodes:** 15/15 detected unrestricted, 14/15 gated.
- **Distinct alert events** (runs of positive smoothed decisions over all 22.1 h after calibration): unrestricted 267
  (43 contain stress windows, 34 fall in scored non-stress windows, 190 lie outside scored windows: 176 transient, 6
  meditation, 8 other); gated 307 (75, 33 and 199). Withheld windows split continuous alerts.
- **Suspension:** 116 windows in SUSPENDED_SIGNAL_LOSS, in 82 episodes.

### 9.7 Safety gating, held out (stored leave-one-subject-out predictions)
**Source and checks.** The comparison uses the out-of-fold predictions of the final study (config D: the frozen model
family refitted without the held-out subject, fold-specific OP1 threshold, fixed 4-of-5 smoothing). They were read in
place from the research workspace and not copied; per-subject values stay in local, git-ignored files, and the pooled
JSON contains no subject identifiers. The model, thresholds, calibration rules and gates are unchanged, and nothing
was refitted or tuned. Definitions were fixed in the script before any held-out number was computed. The script
stops without a comparison unless all of these prerequisites hold, and they did:
- **V1-V3** shape (5,509 windows, 15 subjects, no duplicates); one-to-one alignment of subject and window start with the
  replay's scored windows (0 label mismatches); chronological order within each subject.
- **V4** every stored decision equals `score >= the fold's own OP1 threshold`.
- **V5** the stored 4-of-5 decisions equal a chronological, causal 4-of-5 recomputed here (windows missing from the
  table count as negative).
- **V6** the stored headline metrics (config D, OP1 and OP1 smoothed 4-of-5: means, SDs, bootstrap CIs, pooled values,
  false alarms, latency, missed episodes; 122 values) are reproduced with a maximum difference of 0.0.
- **V7** fold configuration: logistic regression, features `hr_mean`, `eda_slope_rel`, `scr_count_rel`, 30 s windows, 7
  parameters.
- **V8** all 15 replay calibrations are accepted and have the same number of windows as the folds' calibration (54 each).
- **V9** NaN patterns of the C features and the offline features agree; the largest feature difference on VALID windows
  is 0.38 bpm (`hr_mean`) and 8.0e-6 (`eda_slope_rel`); no VALID window has a decision margin smaller than the bound
  that these differences can induce (checked with the deployed weights as a proxy, because fold weights are not stored).

**Method.** Variants on the 5,509 scored windows (stress positive): *ungated* = the stored decisions; *gated* =
window decision AND VALID, with a withheld window entering the 4-of-5 history as 0 and its own smoothed output forced to
0 (the device rule, unit-tested against the policy smoother of the replay). *Operational* uses all scored windows (a
withheld window is "no alert"); *eligible-only* uses only the VALID windows. Smoothing runs over the scored table only,
as in the stored predictions, so unscored windows count as negative (the device also sees them).
- **False alarms per hour:** harness definition: runs of adjacent false-positive windows count once, per hour of scored
  non-stress time.
- **Alert event:** a run of positive smoothed decisions on windows 5 s apart within one subject; a *stress event* if it
  contains a stress-labelled window, a *false event* otherwise; rates per hour of all scored time (7.65 h).
- **Episode detection:** any smoothed alert on a stress-labelled scored window, one episode per subject.
- **Paired statistics:** per-subject difference gated minus ungated, subject-bootstrap 95 % CI (2,000 resamples, seed
  0), paired Wilcoxon signed-rank, Holm correction across five metrics. Exploratory, 15 subjects.

**Coverage.** 5,394 of 5,509 windows are scored (97.9 %): stress 96.2 %, non-stress 98.9 %. All 115 withheld windows
failed `ppg_low_quality` (74 stress, 41 non-stress).

| pooled, 4-of-5 smoothing | sensitivity | specificity | precision | F1 | balanced acc. | FP windows | FA events/h |
|---|---|---|---|---|---|---|---|
| operational, ungated | 0.751 | 0.929 | 0.851 | 0.798 | 0.840 | 253 | 7.63 |
| operational, gated | 0.698 | 0.931 | 0.844 | 0.764 | 0.814 | 249 | 7.43 |
| eligible only (5,394), ungated | 0.751 | 0.929 | 0.846 | 0.796 | 0.840 | 252 | 7.72 |
| eligible only, gated | 0.726 | 0.930 | 0.844 | 0.781 | 0.828 | 249 | 7.51 |
| operational, window level, ungated | 0.804 | 0.892 | 0.799 | 0.802 | 0.848 | 388 | 18.67 |
| operational, window level, gated | 0.772 | 0.893 | 0.795 | 0.784 | 0.833 | 382 | 18.47 |

Per-subject F1 (mean ± SD [95 % CI]): ungated 0.762 ± 0.244 [0.629, 0.863] (the published headline), gated
0.726 ± 0.243 [0.594, 0.827]; the lowest subject F1 is 0.033 ungated and 0.000 gated. On the eligible windows the
window decisions are identical.

**Paired subject-level differences, operational, smoothed (gated minus ungated)**

| metric | mean difference [95 % CI] | subjects better / equal / worse | Wilcoxon p (Holm) |
|---|---|---|---|
| sensitivity | -0.052 [-0.093, -0.018] | 0 / 4 / 11 | 0.0033 (0.017) |
| specificity | +0.001 [0.000, +0.003] | 2 / 13 / 0 | 0.18 (0.36) |
| balanced accuracy | -0.025 [-0.047, -0.009] | 2 / 3 / 10 | 0.0047 (0.019) |
| F1 | -0.036 [-0.067, -0.012] | 2 / 3 / 10 | 0.0060 (0.019) |
| false-alarm events per hour | -0.20 [-0.60, 0.00] | 1 / 14 / 0 | 0.32 (0.36) |

On the eligible windows only, the differences shrink but keep their direction (sensitivity -0.026 [-0.052, -0.008],
F1 -0.018 [-0.034, -0.005]; Holm p 0.059 and 0.063).

**Stress episodes and alert events**

| | ungated | gated |
|---|---|---|
| stress episodes detected | 15 / 15 | 14 / 15 |
| median latency of detected episodes | 44.1 s | 45.0 s (0.0 s difference on the 14 common episodes) |
| alert events (all scored windows) | 81 | 109 |
| stress events / false events | 43 / 38 | 72 / 37 |
| false events per scored hour | 4.97 | 4.84 |
| windows in alert events | 1,697 | 1,592 |
| events of at most 2 windows (10 s) | 15 | 22 |
| stress events per detected episode (mean / max) | 2.9 / 5 | 5.1 / 11 |
| interruptions inside detected stress episodes | 28 | 58 |

**Suppressed positive outputs (none added).** Window level: 62 stress and 6 non-stress windows (68; 91 % of the removed
alerts were true stress windows, against a precision of 0.80 for all window alerts). Smoothed: 101 stress and 4
non-stress windows.

**Findings (retrospective, one public dataset, selection optimism applies).**
- The gate lowers sensitivity: 11 of 15 subjects are worse, none is better, and the paired difference survives Holm
  correction. The false-alarm rate is essentially unchanged: the pooled FA-event rate falls by 0.2 per hour and the
  paired difference is not significant.
- The windows the gate removes are mostly true stress windows. On WESAD, wrist PPG quality degrades during the
  stressor, so the quality rule withholds exactly where detection matters.
- The gate fragments alerts: 81 to 109 events, with interruptions inside stress episodes doubling. This follows from
  a withheld window ending the alert (SUSPENDED_SIGNAL_LOSS) and the smoother restarting from zero.
- The guarantee that a withheld window never alerts holds by construction. Whether the cost is acceptable, and
  whether the quality rule should be relaxed or the suspension softened, is a design decision that must be made on
  prototype data. **No threshold or rule was changed in response to these numbers.**
- **Limits.** The comparison covers windows scored in the research protocol; smoothing sees only those windows; the
  device (and the all-subject model it carries) is not what was refitted in each fold; the feature configuration was
  chosen after inspecting held-out results from 192 candidates, so absolute levels are optimistic; per-subject effects
  are not independent of the dataset's single stressor. The fingertip prototype may behave differently in either
  direction.

## 10. Scientific reporting (for any write-up)
- **Headline.** Model D at OP1 with 4-of-5 smoothing reached F1 0.762, subject-bootstrap 95 % CI [0.629, 0.863]. This
  was leave-one-subject-out over 15 WESAD subjects with 2,000 bootstrap resamples over subjects.
- **Selection optimism.** The feature configuration was chosen after inspecting held-out results from 192 candidate
  configurations, so the estimate is optimistic. A fresh, untouched evaluation would be needed to remove that bias.
- **Smoothing choice.** The 4-of-5 smoothing was fixed before the final run, although inner cross-validation preferred
  3-of-5.
- **Personalisation.** The personal-baseline comparison was not significant (binary Wilcoxon, Holm-corrected p = 1.0).
- **Domain.** WESAD is a laboratory stressor with wrist E4 sensors. The prototype uses a fingertip MAX30100 and finger
  or palm EDA through an ADS1115, so no WESAD result transfers to the prototype until it is checked on prototype data
  after IEC approval.
- **Deployment gating.** The gated deployment withholds windows that the evaluation scored (Section 9.2). On the
  stored LOSO predictions (Section 9.7) it lowers per-subject sensitivity (paired mean difference -0.052, 95 % CI
  [-0.093, -0.018]), lowers F1 from 0.762 to 0.726, detects 14 of 15 stress episodes and leaves the false-alarm
  rate essentially unchanged (7.63 to 7.43 events per hour). This is a retrospective safety-policy comparison, not an
  independent validation; the published F1 describes the unrestricted model.

## 11. Sensor roadmap
- **Breadboard and perfboard prototypes:** MAX30100 PPG (this implementation).
- **Planned custom PCB:** MAX30102 (32-sample FIFO, 18-bit data, different registers). It needs its own FIFO driver
  feeding `ppg_frontend.h` (rate, full-scale code, contact level and polarity configured for it). No MAX30102 driver
  is implemented.
- **Any sensor change requires renewed work:** sampling-rate measurement, signal-quality threshold derivation
  (contact, G1 false-flag rate), feature parity on recorded data, and physical validation.
- **Other parts:** MPU6500 (on a GY-521 board sold as MPU6050), the ADS1115-based EDA front end (replacing the Grove
  GSR module), and a 10 kOhm NTC on the ADS1115 (replacing the MAX30205).

## 12. Remaining validation before any deployment claim
Bench work, no participants:
The diagnostic firmware and the hardware validation guide (`../setup-guides/esp32-hardware-validation-guide.md`)
now implement steps 1 to 4. None of them has been run.
1. Flash the sketch only with approval. Check the serial status, the measured sample rate, FIFO behaviour (no
   overflows at the 20 ms poll) and I2C error counts over hours.
2. EDA known-resistor test of the conversion and the zero step.
3. Measure stack, heap, loop and window compute time on the ESP32.
4. Long-run endurance (120 min bench soak). The loop task is not subscribed to the task watchdog; that is a team
   decision (deployment document, section 8).

Decisions for the project team (not made here): whether the PPG quality rule is too strict for deployment (it removed 62
of 68 window alerts that were true stress windows on WESAD), and whether an alert should survive a short withheld
stretch instead of suspending. Both need prototype data; any change needs a fresh evaluation, because the numbers in
Section 9.7 were not used to choose these rules.

After IEC approval and hardware safety authorisation:
- confirm the PPG polarity on recordings
- re-derive the contact level and the G1 false-flag rate on MAX30100 data
- re-derive the G2/G3 periodicity checks against an ECG reference
- validate the EDA site
- evaluate the gated model and the alert policy on prototype data
