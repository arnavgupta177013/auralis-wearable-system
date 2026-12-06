# AURALIS implementation status (as of 2026-12-06)

AURALIS detects **stress-like physiological patterns** learned from a laboratory stressor (WESAD, TSST). It does not
detect panic attacks or anxiety disorders, its score is not a probability, and it is not a medical device.

## Status levels
| level | meaning |
|---|---|
| **Physically validated** | measured on the physical device against a reference, with a recorded method |
| **Observed on hardware** | seen on a developer bench; not a validation, not study data |
| **Host-verified** | runs and is checked on a PC; says nothing about behaviour on the device |
| **Implemented, not run** | code or design exists; never executed on the target |
| **Planned** | no implementation in this repository |

**Nothing in AURALIS is physically validated today.**

## Machine learning
| item | status | evidence |
|---|---|---|
| Model D (3-feature logistic regression, 30 s window) | Host-verified on WESAD (leave-one-subject-out; optimistic, see limitations) | `software/ml-models/wesad_edge_model/README.md` |
| JSON scorer, sklearn pipeline and C header agreement | Host-verified, reproducible from a clean checkout on synthetic inputs | `tests/test_synthetic_parity.py` |
| C streaming front end vs Python reference | Host-verified on synthetic signals (gcc, 2026-11-12; MSVC, 2026-12-05) and on all 15 WESAD subjects (2026-12-06) | same; `embedded-signal-quality-pipeline.md` section 9 |
| Research robustness and confounding analyses | Results published; implementation now included | `software/ml-models/wesad_baseline/out/`, `NOTES.md` |
| Quantised (INT8) model | Not applicable to the current model: 7 float parameters | `NOTES.md` |

## Firmware and hardware
| item | status | notes |
|---|---|---|
| Bench parts identification and I2C bus (v0.2) | Observed on hardware (2026-11-12) | MAX30100, MPU6500; `NOTES.md` "Bench hardware check" |
| Firmware v0.3 front end (ADS1115 EDA, NTC), merged into `main` 2026-12-06 | Conversions host-verified; ADS1115 circuit not built | `eda-front-end-v03-integration.md` |
| **Embedded signal-quality and inference-safety pipeline** (own MAX30100 driver, sample-clock estimation, EDA frame checks, window gating, calibration rules, alert policy) | Host-verified (synthetic unit and mutation checks; WESAD replay parity); ESP32 build compiles without warnings; **not run on the ESP32** | `embedded-signal-quality-pipeline.md`; branch `feature/embedded-signal-quality-pipeline` |
| Signal-quality gate on the device | Host-verified: the `src/predict.py` rules, the flat/railed check (G1) and acquisition-integrity checks. The periodicity checks (G2/G3) are deliberately absent | same, section 5 |
| Inference latency, stack, heap and loop timing on ESP32 | Not measured | flash and static RAM are compiler figures (332,832 B / 64,312 B) |
| Haptic alert (ERM motor, MOSFET) | Planned; schematic only | alert is an LED on GPIO25; integration unverified |
| Event button, battery sense, charger | Planned; schematic and BOM only | |
| Bluetooth Low Energy link | Planned; per-window status record defined (`inference_status.h`) | |
| Calibration storage across power cycles, task watchdog, endurance test | Planned | |
| Backend, dashboard, mobile application | Planned (placeholder folders) | |
| Custom PCB | Planned | schematic script and BOM exist; no KiCad capture |

## Sensor roadmap
- **Breadboard and perfboard prototypes:** MAX30100 PPG (implemented), MPU6500 motion sensor, ADS1115 EDA front end,
  10 kOhm NTC skin temperature on the ADS1115.
- **Planned custom PCB:** MAX30102 PPG. No MAX30102 driver exists; the PPG front end accepts any FIFO sensor through
  its configuration, but a sensor change needs renewed sampling, signal-quality, feature-parity and physical
  validation.

## Open engineering gaps
- **Resolved on the pipeline branch (host-verified only):** a missing heart rate no longer falls back to the training
  median (the window is withheld); contact is checked over every sample of the window and the filter settle time;
  invalid EDA never enters the filters; windows with too few valid observations are not scored.
- Motion is not a model input. With the shipped weights a heart rate of about 101 bpm alone crosses the window alert
  threshold (zero EDA activity), so exercise is expected to cause alerts. The pipeline does not prevent this.
- The gated deployment withholds windows that the WESAD evaluation scored. On the stored leave-one-subject-out
  predictions (`embedded-signal-quality-pipeline.md` section 9.7; retrospective, host-computed) it lowers per-subject
  sensitivity (paired mean difference -0.052, 95 % CI [-0.093, -0.018]; 11 of 15 subjects worse, none better), loses 1
  of 15 stress episodes, splits alerts into more events and leaves the false-alarm rate essentially unchanged. Whether
  that cost is acceptable on the fingertip prototype is unknown.
- Unvalidated configuration and design values: the PPG contact level, the PPG polarity on the prototype, the EDA
  conversion and zero step, the 60 s warm-up, the recalibration policy and the alert persistence and suspension.

## Unresolved hardware questions
- **Device-run record.** `NOTES.md` records developer bench runs of the v0.2 firmware on 2026-11-12 (plausible resting
  heart rate; 8-14 EDA responses per window at rest from GSR noise). Nothing from v0.3 or the pipeline branch has run on
  the ESP32. Neither record is a validation.
- Physical state of the v0.3 build (the hardware is held by a teammate).
- Whether the haptic driver is assembled.
- Delivered MAX30100 sample rate (the data sheet gives no accuracy figure).
- Thermistor B value and temperature offset (not stated by the seller; needs a reference thermometer).

## Study data
No human recordings, including prototype recordings, may be used as study data before institutional ethics (IEC)
approval. No domain-shift claim (fingertip and finger sites against WESAD wrist data) can be tested before then.
