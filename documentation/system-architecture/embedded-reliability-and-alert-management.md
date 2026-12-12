# Embedded reliability, calibration lifecycle and alert management

Firmware: `firmware/esp32/auralis_model_d/` (XIAO ESP32-C3 primary, generic ESP32 DevKit backup).
Builds on the deployment baseline `41116e2`. **Stress detection only** (WESAD laboratory stressor). This is not
panic or anxiety detection, not a medical device, and makes no therapeutic claim. Every timing and retry parameter
below is a **PROVISIONAL** prototype engineering setting. None is clinically validated, and none was tuned on WESAD
results.

**Status: software verified on the host and compile-verified for both boards. Nothing here has run on hardware.**
Every physical test in section 12 is NOT RUN.

## 1. Scope and what did not change

This layer sits **downstream** of the frozen pipeline. It observes the pipeline and decides two things: when
inference results may drive an alert, and whether the actuator may be energised.

It does not change any of the following:

- Model D: the logistic regression on `hr_mean`, `eda_slope_rel` and `scr_count_rel`, its coefficients and its
  threshold.
- The windowing: 30 s windows with a 5 s stride; BVP at 64 Hz and EDA at 4 Hz; float32 arithmetic.
- The 4-of-5 smoothing, the gating and quality rules, and the calibration acceptance rules.

The only additions to `inference_pipeline.h` are three read/invalidate helpers:

- `ip_invalidate_calibration()`
- `ip_calibration_progress()`
- `ip_warmup_progress()`

A host test (`reliability_tests integration`) proves that the pipeline outputs are bit-identical with and without
the layer over a 30-minute synthetic session.

| file | role |
|---|---|
| `reliability_manager.h` | reliability state machine, calibration lifecycle, sensor health with bounded recovery, reset history |
| `alert_manager.h` | user-facing alert lifecycle, the single actuator permission and output decision |
| `actuator_output.h` | fail-closed output stage: the pin is HIGH only with an armed off-timer (section 7) |
| `progress_watchdog.h` | decides whether the ESP-IDF task watchdog may be fed |
| `device_verification.h` (section 4b) | `device_status` record (contract `auralis.device_status` v1) |
| `auralis_model_d.ino` | hardware glue: sensors, recovery attempts, watchdog user, actuator off-timer, commands |
| `diagnostic_firmware.h` | live-run watchdog, device-status records, the watchdog stall bench test |

All three manager headers are plain C99. They are host-compiled under MSVC `/W4 /WX` by
`test/reliability_tests.c`.

## 2. Reliability state machine

There are ten states: `startup`, `calibration_required`, `calibrating`, `calibration_rejected`, `warmup`,
`monitoring_ready`, `degraded_signal`, `sensor_fault`, `recovery` and `latched_fault`.

The state is re-derived after every input: EDA sample, window, loop service and command. It is derived from:

- the pipeline phase and calibration state;
- the class of the latest window: VALID, SETTLING, DEGRADED_QUALITY or DEGRADED_LOSS;
- acquisition events since that window;
- sensor health;
- the reset latch.

A transition table (`REL_ALLOWED`) has 60 allowed transitions. The remaining 30 are refused and counted in
`illegal_transitions`, which is expected to stay 0.

**`monitoring_ready` is the only state in which an alert may drive the actuator** (`rel_inference_eligible`). It
requires all of the following:

- the latest window is VALID;
- the calibration is valid;
- the pipeline is RUNNING;
- there is no signal loss and no sensor fault;
- the startup (EDA zero) step is complete;
- the device is not latched.

If the table refuses a transition while the device is in `monitoring_ready`, the manager falls back to
`degraded_signal`, so READY is never kept by accident.

Fault bits are reported alongside the state:

- `ppg_sensor` and `eda_sensor`;
- `ppg_needs_attention` and `eda_needs_attention`;
- `repeated_reset_latched`;
- `signal_loss`;
- `progress_stall`;
- `power_interlock` (bit 7, perfboard; introduced with the retired Rev C profile, carried through P1, now P4): USB present or unknown, battery low or unknown. The target state is `startup`;
  the sketch restarts the pipeline (calibration discarded) and resumes only through a new zero step, warm-up and
  calibration;
- `eda_excitation_fault` (bit 8, perfboard P4): a GPIO error or read-back mismatch of the switched EDA excitation, latched
  until reset. The target state is `sensor_fault`.

Perfboard details: [perfboard-p4-hardware-integration.md](perfboard-p4-hardware-integration.md) (current P4 profile);
[perfboard-rev-c-hardware-integration.md](perfboard-rev-c-hardware-integration.md) (superseded provisional profile) is
historical; the retired P1 profile's design documents are in the Git history (commit `3437875`).

**Signal loss** is immediate. It is any acquisition event newer than the end of the latest window (PPG contact loss,
saturation, discontinuity or an invalid EDA sample), or a stale PPG while RUNNING. Loss forces the window class to
DEGRADED_LOSS, so READY returns only after a new VALID window. An ongoing EDA dropout stays a current loss until a
valid sample arrives.

## 3. Startup and reset behaviour

Nothing is stored across resets: no calibration, no alert, no fresh-evidence count. After any reset the device does
the following in order:

1. It drives the actuator pin LOW. `alertOutputInit()` is the first statement of `setup()`.
2. It classifies the reset and updates the reset history.
3. It runs the EDA zero step. This now needs at least 8 valid frames, and it waits while the ADS1115 is missing.
4. It completes warm-up and a full calibration before `monitoring_ready` is possible.

A stale alert therefore cannot reactivate.

The reset history (`rel_reset_record`) is kept in `RTC_NOINIT` memory and protected by a magic word and a check word.
Resets are handled by class:

| reset class | resets in this class | effect on the history |
|---|---|---|
| abnormal | panic, interrupt / task / other watchdog, brownout, power glitch, CPU lock-up, eFuse | counted |
| power-on | power-on | clears the history |
| other | software, external pin, USB, JTAG, deep sleep, unknown | leave the count unchanged |

Three abnormal resets in a row (`REL_LATCH_ABNORMAL_RESETS`) give `latched_fault`. In this state alerts are inhibited
and monitoring continues. The latch is cleared only by the `L` command, and clearing it requires a fresh
calibration. Ten minutes of uptime (`REL_HEALTHY_UPTIME_MS`) clear the consecutive count.

## 4. Calibration lifecycle

The calibration baseline is EDA-only (`sigma_lp_cal`, `sigma_ph_cal`), so PPG faults never invalidate it. Events
fall into three categories:

| category | events | effect |
|---|---|---|
| 1 suspend inference | PPG contact loss, saturation, stale PPG, low PPG quality, flat/railed PPG, no PPG pulse evidence (section 8.1), flat or low EDA | window withheld; calibration and filters kept |
| 2 signal-processing re-initialisation | PPG discontinuity (FIFO overflow, timing resync, MAX30100 re-initialisation), EDA invalid for fewer than 240 samples | filter restart and settle time (handled by the pipeline); calibration kept |
| 3 full recalibration | any reset, EDA zero step repeated, EDA invalid for 240 consecutive samples (60 s, possible electrode removal), manual request, rejected or interrupted calibration, latch clearance | calibration discarded (`ip_invalidate_calibration`); `calibration_required` follows |

The pipeline repeats a rejected calibration within the same EDA sample. The manager therefore detects rejections and
interruptions from counter deltas, so `calibration_rejected` means "the latest attempt was rejected and the retry is
running". The latest rejection flags are reported in `last_rejection_flags_raw`, in the telemetry v1 flag encoding.

The manual recalibration command returns one of five results:

| result | meaning |
|---|---|
| `accepted` | the request was carried out |
| `already_calibrating` | a calibration is running |
| `after_warmup` | the calibration follows the warm-up |
| `refused_startup` | the startup step is not complete |
| `refused_latched` | the device is latched |

## 5. Progress watchdog

The ESP-IDF task watchdog (TWDT) is configured by the pinned core's sdkconfig on both targets:

- `CONFIG_ESP_TASK_WDT_INIT=1`, a 5 s timeout, and panic (then reset) on timeout;
- on the ESP32-C3, the idle task is not watched;
- on the ESP32, idle CPU0 is watched.

The firmware does not reconfigure the TWDT. It does not subscribe the Arduino loop task, and it does not change the
idle-task subscriptions. It adds one TWDT **user**, `auralis_progress`
(`esp_task_wdt_add_user` / `esp_task_wdt_reset_user`).

**Feeding rule.** The user is fed only while every required checkpoint is fresh, meaning it was marked within
`PW_STALE_MS` = 2500 ms. The two checkpoints are:

- `ppg_service`: the 20 ms MAX30100 poll deadline was serviced;
- `eda_tick`: a 4 Hz EDA tick was processed.

Both are marked whatever the sensor health. A faulted sensor is recovered (section 7), not reset. A loop that keeps
running but stops acquiring therefore also ends in a watchdog reset.

**Timing.** 2500 ms exceeds the longest legitimate gap: one MAX30100 re-initialisation on a stuck bus (about 1.6 s
with Wire's 50 ms timeout), plus one loop of the other services. The worst-case detection time is therefore
2.5 s + 5 s = 7.5 s. A hard hang resets 5 s after the last feed.

**Scope.**

- Normal build: the user is subscribed for the whole session after `setup()`.
- Diagnostic build: the user is subscribed only during live runs (from `liveReset()` to the end of the command). The
  verification and benchmark runs keep the pre-existing watchdog behaviour.

**Stall fault bit.** `progress_stall` is reported while the feed is withheld.

## 6. Alert management

### 6.1 Chain

```
raw model score (logit) -> window decision (threshold) -> 4-of-5 smoothed decision     [frozen model D, unchanged]
-> alert eligibility -> user-facing alert state -> policy output -> physical command   [alert_manager.h]
```

### 6.2 States and rules

There are five states: `idle`, `active`, `inhibited`, `dismissed` and `cooldown`.

**Starting an alert.** An alert starts only when all of the following hold:

- the latest window is VALID and its smoothed decision is 1;
- the device is in `monitoring_ready`;
- at least 5 consecutive valid windows have arrived since the last fault-class condition or boot, so the
  4-of-5 history rests only on fresh windows;
- the alert is re-armed: the cooldown is over and, after a dismissed or budget-exhausted episode, a valid negative
  window has been seen;
- the rate limit allows it.

**Fault-class conditions.** These are signal loss, sensor fault, not calibrated, calibrating, settling, startup and
latched. They end an active episode immediately (`inhibited`, with the actuator off in the same service call). The
episode never resumes; the cooldown follows.

**Quality-only withholding.** This is `degraded_signal` without an acquisition event. It suspends the episode, and
then:

- a valid positive window resumes it, within the same budget;
- a valid negative window ends it.

**Inhibit reasons.** These are reported as bits. Bits 0–6 and 9 are permission conditions (mask 0x27F):

- `no_actuator`, `diagnostic_build`, `not_ready`, `invalid_window`, `signal_loss`, `not_calibrated`,
  `latched_fault` and `power_interlock` (bit 9, perfboard P4; also a fault-class condition that ends an active episode).

`no_active_alert` and `pulse_gap` are informational.

### 6.3 PROVISIONAL timing defaults and rationale

| parameter | default | rationale |
|---|---|---|
| pulse on | 1000 ms | one noticeable pulse; short enough to be harmless if mis-triggered |
| hard continuous-on cap | 2000 ms | independent of the pattern; also enforced by a software one-shot timer (section 7) |
| minimum off time | 4000 ms | duty cycle ≤ 20 %, which limits motor heating and annoyance |
| episode budget | 60 s from the episode start | about 12 pulses at most per episode |
| cooldown | 300 s | a new alert needs entirely new evidence (several 30 s windows) |
| rate limit | 4 alert starts per hour | usability bound for a prototype |

These defaults are bounded by `am_config_valid()`; an invalid configuration falls back to the defaults. They are
usability and safety settings for the prototype. None was chosen from model performance.

### 6.4 Dismissal

Dismissal (`d`) stops the actuator for the current episode only. Inference, telemetry and the reliability layer keep
running. The episode ends on a valid negative window or a fault, and then the cooldown applies.

## 7. Actuator fail-safe

- **Single path.** `setAlertOutput()` is the only path to the pin. Its argument is either `false` or the alert
  manager's command (`am_service() != 0`). The pipeline's own `actuator_on` no longer drives the pin, and the
  calibration blink was removed (the pin is reserved for alerts, and a vibrating motor would disturb the calibration
  motion check).
- **Off by default.** `AURALIS_ACTUATOR_ENABLED` (in `board_config.h`) is 0 by default on both boards:
  - XIAO: it needs a pin, confirmed wiring and `AURALIS_XIAO_ACTUATOR_CONFIRMED=1`.
  - DevKit: it needs `AURALIS_DEVKIT_ACTUATOR_CONFIRMED=1`.

  **Behaviour change:** the DevKit LED on GPIO25 no longer lights until that flag is set.
- **Held LOW.** The diagnostic build, and any build whose actuator is not confirmed, hold the pin LOW.
- **Off-timer, fail-closed** (`actuator_output.h`). With an enabled actuator the pin goes HIGH only after an
  `esp_timer` one-shot has been armed for that activation. It forces the pin LOW at the continuous-on cap even if the
  loop stops; the pin then stays LOW until an off command.
  - **Timer errors** (create, start, or stop failure; a timer found not running before its deadline) latch a fault:
    the pin stays LOW, the alert manager loses its actuator permission (`no_actuator`), `ACTUATOR TIMER FAULT` is
    printed once and the `STATUS` line shows it. Only a device reset clears it. After the reset the usual start-up
    rules apply (zero step, calibration, fresh evidence), so no earlier alert resumes.
  - **Synchronisation.** The callback runs in the `esp_timer` task (possibly on the other core). Pin writes and shared
    state are under one critical section; the pin is written HIGH only if the timer has not expired since it was
    armed. A callback that arrives before the current deadline belongs to an earlier activation and is only counted.
  - **Limit.** This is a software cut-off. It depends on the MCU running, on `esp_timer` task dispatch and on the
    external driver circuit. It is not an independent or electrically validated hardware cut-off. The telemetry
    fault bits are unchanged: a timer fault is reported on serial only.
- **Pin before reset.** Until `setup()` runs, the pin is a high-impedance input. The actuator driver therefore needs
  its own pull-down (an electrical assumption; see the hardware guide).

## 8. Sensor fault recovery

The device no longer halts when a sensor is missing. A missing sensor is a fault with bounded recovery.

**MAX30100.**

- 2 s without samples declares a fault. This is the existing silence rule.
- During the fault the bus is not polled. One re-initialisation is attempted when due.

**ADS1115.**

- 8 frames in a row (2 s) without any conversion declare a fault. Electrode contact problems are signal quality,
  not a sensor fault, because conversions still arrive.
- During the fault no conversions are started. One re-detection is attempted when due.

**Back-off and recovery** (both sensors):

- Retries start at 2 s and double up to 32 s, whatever the result of each attempt.
- A successful re-initialisation only arms "awaiting data". The fault clears when data actually flows.
- Six failed attempts in a row set `needs_attention`. Retries continue at the maximum back-off.

**Motion sensor (MPU6500 or MPU6050, `motion_sensor.h`).** Only WHO_AM_I 0x70 (MPU6500) and 0x68 (MPU6050) are
configured; every configuration register is read back, re-verified every 1 s, and checked again with each sample, so
a silently reset or sleeping sensor is a fault, not a still wrist. Frozen output (50 identical samples) and 25
consecutive read errors are faults; recovery is rate-limited (5 s) and bounded (10 attempts, then `lost`). Only
validated samples reach the pipeline. `imu_read_errors` counts read errors, rejected samples and faults. Motion is
never used for inference gating; it serves only the calibration motion check. `motion_quality` is reported as
`unvalidated` (IMU present) or `unavailable`, because there is no validated motion-quality path. Details: correction
register item P4-02.

### 8.1 PPG acquisition integrity (`ppg_integrity.h`)

**Root cause of the flat mid-range PPG failure.** A sensor that reads a steady mid-range level (off the skin, facing
a static surface) passes the contact check (raw ≥ 10000) and G1 (flat or railed only at the extremes). Every rule
after those is scale-invariant:

- the beat detector's prominence limit is 0.3 × the window's own SD;
- the interval rules are relative to the window's own median interval.

Broadband noise of any amplitude, band-passed at 0.7–3.5 Hz, therefore yields local maxima that recur near the band
centre. Enough of them meet the relative rules to give `ppg_quality` ≥ 0.5 and more than 15 "beats". In the
synthetic check, 9 of 10 pure-noise windows passed the frozen beat rules at 108–143 bpm. A plausible heart rate is
not evidence of a pulse. The samples were fresh, valid and not stale; what was missing was any absolute measure of
pulsatile content.

**Rule.** Every 2.5 s block (two per 5 s window step, aligned with the window grid):

    ratio = mean(y²) / (mean((x[i] − 2x[i−1] + x[i−2])²) / 6)

- `x` is the 64 Hz BVP given to the pipeline. `y` is the same signal after the frozen band-pass.
- The denominator estimates the variance of the broadband (white) noise floor. A pulse waveform adds almost nothing
  to it.
- The numerator is the power in the pulse band. The ratio is invariant to DC offset and gain.
- Under white noise, its expectation equals the band-pass noise gain, Σh² = 0.0914. This is computed from the
  frozen coefficients and re-derived by a test.

A block shows pulse evidence only if ratio > 1: the pulse band carries more power than the whole broadband noise
floor. This is about 11 × the white-noise expectation. The limit is **design-derived** (a unit ratio of two
estimated powers). It was not tuned on the failing case, on WESAD or on any label. A block with no broadband noise
at all (constant or piecewise-linear input, which is not a physical measurement) or with no pulse-band power fails.

**Behaviour.**

- A failed block is an acquisition event, like contact loss:
  - windows ending within the PPG event horizon (settle + 30 s = 36 s) are withheld with `ppg_no_pulse_evidence`
    (reason bit 17);
  - the reliability layer reports signal loss from that block on, so READY is left and the actuator is inhibited at
    once;
  - an active alert ends as a fault-class inhibition and is never resumed. A new alert needs 5 fresh VALID windows,
    and the existing re-arm rule.
- READY returns only after 36 s without a failed block, followed by a VALID window under every frozen rule.
- The calibration is EDA-only and is kept. No re-calibration is triggered.
- A block with fewer than half its samples is not evaluated. The stale, discontinuity and insufficient-data rules
  already withhold those periods, and a block never spans a filter reset.
- Features, model inputs, normalisation, threshold, smoothing and the calibration acceptance criteria are unchanged.
  The rule only adds a withholding reason.

**Synthetic characterisation** (`reliability_tests integrity`, 37 checks; not validation):

| condition | blocks | ratio | verdict |
|---|---|---|---|
| white noise, 64 Hz | 1,196 | mean 0.094, max 0.26 | all fail |
| quantised noise through `ppg_frontend.h`, 76 / 100 / 124 sps, SD 0.3–10 codes | 4,236 | max 0.45 | all fail |
| stuck raw code; repeated 4-sample FIFO pattern (through `ppg_frontend.h`, 120 s each) | > 30 each | — | all fail |
| pulses through `ppg_frontend.h`: DC 12000–60000, amplitude 20–400 codes (≥ 10 × noise SD), 50–150 bpm | 738 | min 8.0 | all pass |
| pulse at 5 × noise SD (64 Hz) | 236 | min 1.72 | all pass |
| pulse at 1 × noise SD (noise-dominated) | 236 | max 0.48 | all fail |
| gain 1e-3 / 50, offsets ±40000 | — | relative difference < 1e-3 | identical verdicts |

Between about 2 and 3 × the noise SD, some blocks fail. The frozen heart-rate estimate is already biased there.

**Exact reproduction of the failure** (seed 77: stress, then 120 s of noise-only PPG):

| | before | after |
|---|---|---|
| first withheld window after onset | 24.8 s (`ppg_low_quality`) | 4.8 s (`ppg_no_pulse_evidence`) |
| left READY | 24.8 s | 4.75 s; worst over all onset phases 6.75 s (bound 7.5 s) |
| VALID windows in the next 120 s | 18 (noise HR 119–135 bpm) | 0 |
| steps back in MONITORING_READY | 342 | 0 |
| actuator commands | 0 | 0 |

**WESAD replay impact** (local replay of all 15 subjects through the host-compiled pipeline; pooled, no subject-level
values). WESAD wrist BVP is Empatica E4 data, not MAX30100 data, so this shows the effect on the training domain. It
is not sensor validation.

- Blocks evaluated: 34,734. Failed: 0. Within 1e-3 of the limit: 0.
- Smallest block ratio: 37.4. The smallest per-subject 1st percentile is 216.
- Windows newly withheld: 0. Windows newly eligible: 0. Eligibility is unchanged: 15,259 VALID windows of 17,292,
  and 5,394 of the 5,509 scored windows.
- Feature values are unchanged (`hr_mean` C vs float32 reference ≤ 5e-7 bpm), and inference agrees exactly on the
  mutually eligible windows.
- The C VALID set equals the independent Python port of every rule, including this one.
- The emulated MAX30100 acquisition path is unchanged.

Coverage and sensitivity on WESAD are therefore identical. The retrospective gating evaluation
(`firmware_gating_evaluation`) depends only on the VALID mask, so it was not re-run.

**Limits.** Not every off-skin waveform is broadband. The following can put power into the pulse band and pass:

- ambient-light changes;
- the sensor moving against a surface;
- mains flicker aliased into the band;
- a drifting level.

Software cannot prove a physiological origin. Bench procedure R8 measures what the MAX30100 actually produces in
those conditions, and no person is involved.

## 9. Device status record (`auralis.device_status` v1)

Telemetry v1 is unchanged; its record is about 1.6 kB. The evidence line buffer is 4096 B (raised from 2048 B for the
perfboard `hardware` object). The new **companion** record
has the evidence type `device_status`, and its payload is the object `ds`.

- **Schema:** `documentation/system-architecture/telemetry/device-status-v1.schema.json`.
- **Content:** integers, booleans and strings only. Progress is in permille. Unavailable values (calibration
  progress outside a calibration, cooldown time outside the cooldown, watchdog timeout when unknown, window index
  before the first window) are `null`, never 0.
- **Validation:** `firmware/esp32/tools/telemetry_contract.py` recognises device-status files. It checks the schema
  and these rules:
  - names match the raw bits;
  - inference is eligible exactly in `monitoring_ready`;
  - `monitoring_ready` only with a valid calibration and no fault;
  - commanded only when permitted, requested by the pattern, and the alert is active;
  - no actuator command in the diagnostic build;
  - cooldown time only in `cooldown`;
  - latched exactly in `latched_fault`;
  - sequence numbers consecutive.
- **Optional `hardware` object** (added with the provisional perfboard profile, now reported by the P4 profile; absent in earlier records and in the fixture): board profile,
  confirmation-based permissions, EDA excitation, power interlock, actuator backend, status LED and event button.
  Additional rules: an active interlock means excitation idle, no actuator command, not `monitoring_ready` and the
  `power_interlock` fault and inhibit; `battery_mv` is null exactly when the battery state is unknown or not sensed;
  `bench_only` only in a diagnostic build; an excited channel needs its permission. Host-session records with the
  object (`reliability_tests status-p4`) pass the contract; see the [P4 integration document](perfboard-p4-hardware-integration.md).
- **Longest possible record:** every field at its maximum, including the hardware object, gives 3116 characters,
  below the 4080-byte limit (`DV_LINE_MAX` 4096). This is tested. A typical perfboard record is about 2.2 kB.
- **Fixture:** `fixtures/device_status/reliability_session.jsonl` holds 22 synthetic records produced by the
  production code through the host simulator. It is regenerated by
  `python -m src.device_status_fixtures --write | --check`. The scenario: boot, rejected and retried calibration,
  alert, signal loss, recovery, cooldown, dismissal, PPG sensor fault and recovery, and prolonged EDA loss
  invalidating the calibration.
- **Normal build:** prints a human-readable `STATUS` line on every state change and on `s`.
- **Diagnostic build:** emits `device_status` records during live runs (on every change, plus one with each soak
  health record) and on `u`.

## 10. Commands (serial, normal build)

| key | action |
|---|---|
| `c` | recalibrate (result printed) |
| `z` | redo the EDA zero step (pipeline restart; calibration invalidated) |
| `d` | dismiss the active alert |
| `s` | status line |
| `L` | clear a latched fault (fresh calibration required) |
| `v` | toggle CSV output (4 columns appended: reliability state, alert state, actuator command, faults) |

Serial is the only command interface. A future BLE interface needs authentication to be designed first; this is
deferred.

**Diagnostic build** additions:

- `w` now also reports the progress watchdog and the reset history.
- `W` runs the watchdog stall bench test (section 12). It resets the device.
- `u` emits a device-status record.

## 11. Verification (host, synthetic; software behaviour only)

| check | result |
|---|---|
| `reliability_tests` C groups (MSVC `/W4 /WX`): state 31, calibration 24, sensors 13, watchdog 20, alerts 34, actuator 15, integration 2, invariants 10, flat-ppg 11, integrity 37 | 197/197 PASS |
| randomised fault-injection invariants: 6 runs × 1 h, 86,400 steps | no actuator outside READY, no command without permission, on-time and gap bounds held |
| mutation check (`python -m tests.embedded_mutation_check`) | 43/43 killed (18 pipeline + 25 reliability, 11 of them on the acquisition-integrity rule) |
| `tests/test_embedded_reliability.py` | 17 tests PASS |
| device-status fixture and contract negative tests (12 corruptions) | PASS |
| WESAD replay parity with the integrity rule ported to the Python policy reference (15 subjects) | C VALID set == reference; 0 of 34,734 blocks fail; eligibility unchanged |
| builds (normal / diagnostic, XIAO and DevKit) and actuator-enabled compile variant | 0 warnings |

These are synthetic host tests. They show that the code behaves as specified. They are **not** evidence about
sensors, skin, physiology or the physical actuator.

## 12. Known limitations and hardware validation (all NOT RUN)

**Flat mid-range PPG: software correction in place; hardware behaviour NOT measured.**

- Software: the deterministic correction is the acquisition-integrity rule of section 8.1. A noise-only or constant
  PPG can no longer reach VALID or READY.
- Hardware: what remains unknown is what the MAX30100 produces off the skin.
  - Is its noise floor broadband, as assumed?
  - Do ambient light, a moving surface or mains flicker put enough power into the pulse band to pass?
  - How far above the limit is a real pulse on this sensor?
- Bench procedure R8 (`esp32-deployment-and-validation.md`, section 8.2) measures the first two with no person
  involved: static surfaces, disconnection and reconnection, ambient light, obstruction, and flat and noisy
  acquisition.
- The third needs an IEC-approved protocol.

**Also deferred:**

- motion-quality gating (MPU6500 / MPU6050 unvalidated on the body; the LSM6DS3TR-C is planned for the PCB);
- BLE command authentication;
- persisting calibration across resets (deliberately not done);
- a MAX30102 driver;
- physical actuator characterisation (motor current, flyback, pull-down).

**Bench procedures** are in `esp32-deployment-and-validation.md`:

- watchdog stall `W`;
- reset latch;
- sensor unplug and replug recovery;
- actuator off-timer with a scope;
- pin state during reset.

Every one of them is NOT RUN until it is run on hardware, and none involves wearing the device or a person.
