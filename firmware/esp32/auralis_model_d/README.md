# auralis_model_d — stress model D on the ESP32 (breadboard / perfboard prototype)

**Stress detection only** (WESAD lab stressor, TSST). Not panic or anxiety detection, not a medical device.
Model D is validated on WESAD wrist data only. **On this prototype it is UNVALIDATED** (fingertip PPG, finger or palm
EDA electrodes). No prototype recordings may be used as study data before IEC approval.

**Nothing in this folder has run on the ESP32.** The sketch compiles for the ESP32 without warnings; every other result
is from a PC. Full design, gating rules and verification record:
[embedded-signal-quality-pipeline.md](../../../documentation/system-architecture/embedded-signal-quality-pipeline.md).

## Files
| file | what it is |
|---|---|
| `auralis_model_d.ino` | hardware glue only: own MAX30100 register driver, ADS1115 scheduler, MPU6500, serial status, alert LED |
| `max30100_fifo.h` | MAX30100 register map, configuration bytes, FIFO pointer and overflow arithmetic, IR decoding |
| `ppg_frontend.h` | sensor-independent PPG front end: sample-rate estimate on the host clock, timing faults, per-sample validity (contact, saturation, reconfiguration), polarity, resampling to the 64 Hz grid, flat/railed (G1) ring |
| `eda_frontend.h` | one ADS1115 frame (250 ms) to one 4 Hz EDA sample in µS, with integrity checks |
| `inference_pipeline.h` | session phases, calibration rules (ported from `src/predict.py`), window gating with reason codes, alert policy |
| `inference_status.h` | per-window status record, reason and state codes, diagnostic counters (integration interface) |
| `signal_quality_checks.h` | thresholds with their sources, the G1 rule |
| `auralis_features.h` | C port of `src/stream_ref.py` (feature front end and model call), with a validity-aware split API; the original path is kept bit-identical |
| `stress_lr_D_w30.h` | model D, copied **unchanged** from `software/ml-models/wesad_edge_model/models/` |
| `dsp_consts.h` | filter coefficients, generated with the same scipy calls as `src/stream_ref.design_constants()` |
| `analog_front_end.h` | EDA conductance (µS) and thermistor (°C) conversions, ADS1115 configuration word |
| `test/` | host programs: `pipeline_unit_tests.c` (synthetic unit checks), `pipeline_replay.c` (WESAD replay, emulated MAX30100 acquisition, peak ties), `harness.c` + `gen_and_compare.py` (front-end parity), `afe_test.c` (conversions) |

All headers are plain C99 without Arduino code. **No third-party library**: the MAX30100, the ADS1115 and the MPU6500
are read with `Wire`. MAX30100lib is no longer used: its FIFO read returned 0 samples once the 16-sample FIFO was full
and so stalled permanently (seen on the bench on 2026-11-12), and it hid the overflow counter.

## Hardware assumed
ESP32 DevKit V1 · green MAX30100 board (part ID 0x11) with 2.2 kΩ pull-ups SDA/SCL → 3V3 · GY-521 with MPU6500
(ID 0x70) · ADS1115 on the same I2C bus (0x48–0x4B, found automatically) · alert LED on GPIO25 (330 Ω).

| ADS1115 input | circuit |
|---|---|
| AIN0, EDA | 3V3 → 330 kΩ → AIN0 → electrode A ~ skin ~ electrode B → GND. Max current through skin 3.3 V / 330 kΩ = 10 µA |
| AIN1, skin temperature | 3V3 → 10 kΩ (1 %) → AIN1 → NTC 10 kΩ (2 mm bead) → GND |
| AIN3, supply | wired straight to 3V3: both dividers are computed ratiometrically, so rail drift cancels |

Pins match `hardware/electronics/draw_schematic.py`. The planned custom PCB uses a MAX30102; it needs its own FIFO
driver feeding `ppg_frontend.h` and renewed validation. No MAX30102 driver is implemented.

## Signal path
| stage | on the device |
|---|---|
| PPG acquisition | MAX30100 HR mode, 100 sps, 1600 µs, 16 bit, IR 27.1 mA. FIFO polled every 20 ms; WR/OVF/RD pointers read in one burst and timestamped with `esp_timer_get_time()` |
| PPG clock | sample rate measured by least squares over ~30 s of (index, read time) pairs; no output before 5 s. Phase tracked; timing faults, overflows and reconfigurations reset the band-pass filter; rates outside 100 sps ± 25 % stop output |
| PPG validity | contact lost below raw 10000 (bench value, unvalidated); saturation at full scale. IR inverted so the pulse peaks upward (physics argument; **sign not validated on the prototype**) |
| `hr_mean` | 64 Hz grid samples (host time m × 15625 µs) → causal band-pass 0.7–3.5 Hz → 30 s ring → peaks → IBI rules → mean 60/IBI (unchanged arithmetic) |
| EDA | ADS1115 AIN0 at 128 SPS, ~25 conversions averaged per 250 ms, ratiometric to AIN3 → µS = (Vs − V0)/(330 kΩ · V0) minus the zero level. Frames with missing supply, too few conversions, an ADC rail code, open circuit, no contact (< 0.05 µS) or a short (> 100 µS) are invalid and never enter a filter |
| `eda_slope_rel`, `scr_count_rel` | causal low-pass 1 Hz → LS slope / `sigma_lp_cal`; phasic = low-passed − EMA (τ 8 s) → peaks with prominence ≥ `sigma_ph_cal` (unchanged arithmetic) |
| calibration | 60 s of valid EDA (warm-up), then 300 s seated rest. Accepted only if the `src/predict.py` rules pass (sigma finite and in range, EDA not flat or low, PPG usable, motion low); otherwise repeated automatically |
| window gating | a window every 5 s; scored only if no reason bit is set (17 reasons, see the design document section 5). A missing heart rate withholds the window; the median imputation in the model header is never acted on |
| decision | `auralis_window_alert` (OP1) on VALID windows → 4-of-5 smoother (withheld windows enter as 0) → alert state NONE / ACTIVE / SUSPENDED_SIGNAL_LOSS → LED |

**Skin temperature** is printed (°C) but is not a model input. `NTC_BETA_K` defaults to 3950 and `TEMP_OFFSET_C` to 0;
both must be set from a calibration against a reference thermometer.

**Motion** is not a model input; it is a calibration rule and a diagnostic. With the shipped weights a heart rate of
about 101 bpm alone crosses the window threshold, so exercise is expected to cause alerts.

## Operation (Serial Monitor 115200)
1. ZERO, 3 s: EDA electrodes off the skin and apart.
2. Electrodes on, fingertip on the pulse sensor.
3. 60 s warm-up, then 5 min calibration (LED blinks): sit still and relaxed.
4. RUNNING: one status line every 5 s with reason names. LED on = ACTIVE alert.

Commands: `c` recalibrate · `z` redo the zero step (restarts the pipeline) · `v` toggle CSV output.
**Do not flash without approval.**

## Verification (on a PC, not on an ESP32)
From `software/ml-models/wesad_edge_model`:
```
python -m unittest tests.test_embedded_pipeline -v
python -m tests.embedded_mutation_check
python -m src.firmware_pipeline_parity --data <WESAD folder>
python -m tests.run_tests selfcontained
```
Results on 2026-12-06 (sanitised record:
[embedded-pipeline-test-record.md](../../../documentation/system-architecture/test-evidence/embedded-pipeline-test-record.md)):
- 110 synthetic unit checks pass (MSVC 2022, `/W4 /WX /fp:precise`); 18 of 18 injected defects are caught.
- WESAD replay, 15 subjects, 17,292 windows, against `src/stream_ref.py` in float32: max differences hr_mean 5.0e-7
  bpm, eda_slope_rel 2.0e-5, scr_count_rel 0, logit 1.9e-6. 0 window-decision differences on the 15,259 windows
  eligible in both. Python gating rules select the same VALID windows (0 mismatches).
- ESP32 compile (arduino-cli 1.6.0, esp32:esp32 3.1.3): 0 warnings, flash 332,832 B (25 %), static RAM 64,312 B (19 %).
- Retrospective gating effect on WESAD (`python -m src.firmware_gating_evaluation`), 97.9 % of scored windows are
  scored on the device (stress 96.2 %). In-sample (frozen all-subject model; optimistic): smoothed sensitivity
  0.783 → 0.726, false-alarm events per hour 6.83 → 6.63. Held out (stored LOSO predictions): per-subject F1 0.762 →
  0.726, sensitivity paired difference -0.052 [-0.093, -0.018], 14 of 15 stress episodes detected, false-alarm events
  per hour 7.63 → 7.43. Neither is an independent validation. Details: design document, sections 9.6 and 9.7.

The earlier synthetic front-end parity test (`test/harness.c`, same recording as `test/gen_and_compare.py`) runs in
`tests/test_synthetic_parity.py`. The conversion test `test/afe_test.c` (11 checks, arithmetic only) runs in
`tests/test_embedded_pipeline.py`.

## Not verified / known gaps
- Nothing has run on the ESP32: no measurement of the delivered MAX30100 sample rate, FIFO behaviour, I2C error
  rates, stack, heap or loop timing. The register driver was audited against the data sheet (design document,
  section 3); its initialisation fix is compile-verified only.
- On WESAD, in-sample and held out, the gate mainly withholds stress windows (wrist PPG quality falls during the
  stressor), so it lowers sensitivity without a measurable false-alert benefit and fragments alerts; its effect on the
  prototype is unknown.
- The ADS1115 circuit has not been built: the µS conversion and zero step need a known-resistor bench test.
- PPG polarity, the contact level (10000) and the G1 false-flag rate on MAX30100 data are not validated.
- The periodicity checks (G2/G3) are deliberately absent: they must be re-derived on prototype PPG against an ECG
  reference after IEC approval. Band-limited noise can therefore pass the PPG quality rule.
- The 60 s warm-up, the recalibration policy and the alert persistence and suspension are unvalidated design choices.
- If calibration contains almost no spontaneous skin responses, `sigma_ph_cal` is small and `scr_count_rel` counts
  noise. The calibration rejects sigmas more than 10× outside the WESAD range, but values just below it pass.
- Electrode site and fingertip PPG: domain shift from E4 wrist data, untested.
- No task watchdog, calibration storage across power cycles or endurance test.
