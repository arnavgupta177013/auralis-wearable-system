# AURALIS implementation status (as of 2026-12-05)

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
| C streaming front end vs Python reference | Host-verified on synthetic signals (gcc, 2026-11-12; MSVC, 2026-12-05) | same |
| Research robustness and confounding analyses | Results published; implementation now included | `software/ml-models/wesad_baseline/out/`, `NOTES.md` |
| Quantised (INT8) model | Not applicable to the current model: 7 float parameters | `NOTES.md` |

## Firmware and hardware
| item | status | notes |
|---|---|---|
| Bench parts identification and I2C bus (v0.2) | Observed on hardware (2026-11-12) | MAX30100, MPU6500; `NOTES.md` "Bench hardware check" |
| Firmware v0.2 (3-pin GSR module), in `firmware/esp32/auralis_model_d/` | Front end host-verified; sketch on this branch only syntax-checked against stub headers | no validated device run; see the open record question below |
| **Firmware v0.3 (ADS1115 EDA, confirmed target baseline)** | Implemented, not run; on branch `eda-ads1115-v0.3`, not merged | see `eda-front-end-v03-integration.md` |
| Inference latency, RAM and flash on ESP32 | Not measured | existing figures are PC timings, estimates or a compile-only object size |
| Signal-quality gate on the device | Partial: weaker than the gate in `src/predict.py` | see "Open engineering gaps" |
| Haptic alert (ERM motor, MOSFET) | Planned; schematic only | alert is an LED on GPIO25; integration unverified |
| Event button, battery sense, charger | Planned; schematic and BOM only | |
| Bluetooth Low Energy link | Planned | |
| Calibration storage across power cycles, task watchdog, endurance test | Planned | |
| Backend, dashboard, mobile application | Planned (placeholder folders) | |
| Custom PCB | Planned | schematic script and BOM exist; no KiCad capture |

## Open engineering gaps
- The firmware withholds a window only for a missing pulse finger, a saturated PPG or lost EDA contact, judged on the
  last 5 s of a 30 s window. A missing heart rate is replaced by the training median and can still raise an alert,
  whereas `src/predict.py` withholds that window. Lost EDA contact feeds zeros into the filters.
- Motion is not a model input. With the shipped weights a heart rate of about 101 bpm alone crosses the window alert
  threshold (zero EDA activity), so exercise is expected to cause alerts.

## Unresolved hardware questions
- **Device-run record.** The firmware README here says nothing has run on the ESP32. `NOTES.md` on branch
  `eda-ads1115-v0.3` records developer bench runs on 2026-11-12 (plausible resting heart rate; 8-14 EDA responses
  per window at rest from GSR noise) and fixes made afterwards that had not been re-run. To be confirmed by the
  teammate who holds the hardware. Neither record is a validation.
- Physical state of the v0.3 build (the hardware is held by a teammate).
- Whether the haptic driver is assembled.
- PPG part for the next revision: MAX30100 (bench) or MAX30102 (design documents and BOM).
- Thermistor B value and temperature offset (not stated by the seller; needs a reference thermometer).

## Study data
No human recordings, including prototype recordings, may be used as study data before institutional ethics (IEC)
approval. No domain-shift claim (fingertip and finger sites against WESAD wrist data) can be tested before then.
