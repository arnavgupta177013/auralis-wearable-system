# CLAUDE.md — wesad_edge_model

Standing rules for all work in this folder.

## Project
- Auralis wrist wearable. Hardware configuration:
  - MCU: the current perfboard prototype uses the Seeed Studio XIAO ESP32-C3 (primary target); the planned custom
    PCB uses an ESP32-C3; the generic ESP32 DevKit (ESP32-WROOM-32E, original breadboard) is retained as the backup
    deployment target.
  - PPG: MAX30100 now; MAX30102 planned for the custom PCB. No MAX30102 driver exists.
  - IMU: MPU6500 now (on a GY-521 board sold as MPU6050); LSM6DS3TR-C planned for the custom PCB. No LSM6DS3TR-C
    driver exists.
  - Also on the prototypes: ADS1115 EDA front end (replacing the Grove GSR module) and a 10 kOhm NTC skin
    temperature on the ADS1115 (replacing the MAX30205).
  - A sensor or MCU change needs renewed sampling, signal-quality, feature-parity and physical validation.
  - The actual perfboard GPIO assignments remain **unconfirmed**; the XIAO builds use a compile-test pin profile
    with the actuator disabled (`firmware/esp32/auralis_model_d/board_config.h`).
  - ESP32-C3 compatibility is **compile-verified only**; physical validation is pending.
  - Perfboard P4 AS BUILT (`AURALIS_HW_P4_AS_BUILT=1`, board `xiao_esp32c3_p4_as_built`, hw_revision
    `perfboard_p4_as_built`; firmware hand-over of 2026-12-14, pin map reported by the hardware owner, PROVISIONAL until
    confirmed on the board): the P4 circuit (assembly manual rev P4, 2026-12-12) with I2C SDA GPIO5 / SCL GPIO10, status
    LED GPIO2 (active HIGH, 290 Ohm reported), wrist EDA EXC GPIO3 -> R3 100 kOhm -> skin -> node AIN0 -> R4 330 kOhm ->
    RET GPIO4 (R_skin = 330k*(Vref-Vnode)/Vnode - 100k, ratiometric vs AIN3), USB_DET divider 200k/330k on GPIO8 (never
    an internal pull), PWM motor GPIO20 via 2N7000, event button GPIO9, motion MPU6500 or MPU6050 (WHO_AM_I 0x70 / 0x68
    only, `motion_sensor.h`; motion never a model input). GPIO6, GPIO7 and GPIO21 are damaged: never assigned or driven
    (GPIO21 released to input after boot). NO battery divider: battery state `not_fitted` (BLE code 5, interlock bit 6
    `battery_not_fitted`, voltage always null, never 0/full/healthy); the battery-only interlock never releases, so
    monitoring, normal-build excitation and the motor are permanently inhibited (no bypass; only the diagnostic
    resistor-bench excitation flag). NO finger EDA (its pins are the bus). Every function stays off until its
    `AURALIS_P4_AS_BUILT_*_CONFIRMED` flag is set; no motor frequency/duty default (the hand-over's 20 kHz is a bench
    value, not adopted). Blockers: monitoring needs a fitted battery divider (P4-10), motor operation (C11), charging the
    cell (P4-03). Lineage: DevKit breadboard v0.3 -> XIAO perfboard P1 (retired) -> P4 as designed (retired, code 4) ->
    P4 as built (current, code 5) -> custom PCB "Rev C" (future, Jan 2027, not implemented). The P1, Rev C perfboard and
    as-designed P4 profiles (`AURALIS_HW_P1`, `AURALIS_HW_REVC`, `AURALIS_HW_P4`) are refused at compile and build time;
    BLE codes 2, 3 and 4 stay decodable but are refused at gateway admission. Host-tested and compile-verified only; no
    worn or person-connected USB-powered testing.
    `documentation/system-architecture/perfboard-p4-as-built-hardware-reconciliation.md`; circuit
    `perfboard-p4-hardware-integration.md`; register `perfboard-p4-assembly-manual-correction-register.md`;
    tests `tests/test_perfboard_hardware.py`.
  - BLE communication (protocol v1.3, adds the as-built P4 code 5, battery state `not_fitted` and interlock bit
    `battery_not_fitted`; codes 2, 3 and 4 kept for decoding; off by default, `firmware_build.py --ble`): read-only telemetry / device status /
    events over an LE Secure Connections Just Works link (encrypted, NOT MITM-protected); state-changing commands
    refused by default, prohibited commands always refused; BLE never touches the actuator, GPIO, watchdog or safety
    state. Host-tested and compile-verified only (radio, pairing, throughput NOT RUN). Not supported in the DevKit
    diagnostic build (DRAM). `documentation/system-architecture/ble-communication-protocol.md`;
    client `software/ble-reference-client/`; tests `tests/test_ble_communication.py`.
  Details: "Hardware and paper alignment".
- Goal: a stress detection model trained on public WESAD wrist (Empatica E4) data, later deployed on the ESP32-C3
  (XIAO perfboard; backup: ESP32 DevKit). Frozen Model D is unchanged by the hardware target.
- WESAD stress = lab stressor (TSST), NOT panic or anxiety. Every report and plot says "stress detection".
  (External presentation material and the IEC proforma use "panic/anxiety" wording; this model does not support
  that claim.)
- Confirmed target hardware baseline (2026-12-05): the v0.3 ADS1115 EDA front end (merged into `main` 2026-12-06).
- Embedded pipeline (signal-quality gating, calibration rules, alert policy):
  `documentation/system-architecture/embedded-signal-quality-pipeline.md`; tests in `tests/test_embedded_pipeline.py`.
- Embedded reliability layer (state machine, calibration lifecycle, progress watchdog, alert manager, actuator
  fail-safe, sensor recovery, device-status record): `documentation/system-architecture/embedded-reliability-and-alert-management.md`;
  tests in `tests/test_embedded_reliability.py`. PPG acquisition integrity (`ppg_integrity.h`, reason bit 17
  `ppg_no_pulse_evidence`): a noise-only PPG cannot become VALID; MAX30100 behaviour unmeasured (bench R8).
  Actuator disabled by default on both boards (`AURALIS_ACTUATOR_ENABLED`).

## Data and target
- Dataset at `C:\datasets\WESAD` (outside the repo; also junction `data\raw\WESAD`). Never commit it.
  Never delete, move or recurse-delete anything under `data\`.
- Target = WESAD label: 1 baseline, 2 stress, 3 amusement. All other labels are excluded.

## Evaluation (non-negotiable)
- Subject-independent only: LOSO or GroupKFold by subject. Never random window splits (75 % overlap leaks).
- Tuning, threshold and feature selection use training subjects only (inner GroupKFold).
  The held-out subject is touched once.
- Personal baseline = first 5 min of each subject's baseline condition, excluded from scoring for ALL methods.

## Reporting
- Never fabricate or round up metrics. Do not claim anything works until it has run.
- Report mean +/- SD across subjects, per-subject results, and subject-level bootstrap 95 % CIs.
- Metrics: sensitivity, specificity, precision, F1, balanced accuracy, ROC-AUC, PR-AUC,
  false alarms per hour, and the worst subject.

## ESP32 constraints
- ~520 KB SRAM; model <= 100 kB int8; 20 s window target.
- Features must be portable to streaming C (prefer causal filters; no filtfilt in deployed features).

## Code style
- Modular, student-readable. ESP32 firmware for model D lives in `firmware/esp32/auralis_model_d/` (C port of
  `src/stream_ref.py`). If a feature definition, filter or model file changes here, update that port and re-run its
  parity test (`firmware/esp32/auralis_model_d/test/`).
- Keep NOTES.md updated after every stage.
- `python -m tests.run_tests selfcontained` must pass before a commit. Synthetic tests are never reported as
  validation on real data or hardware.
- Baseline code in `../wesad_baseline/` is frozen (only the Wilcoxon addition was allowed).

## Hardware and paper alignment
- Prototype v0.2 (breadboard, parts checked on hardware 2026-11-12):
  - PPG: green board marked "MAX30100/30102"; the chip is a **MAX30100** (PART_ID register 0x11, 16-bit), FINGERTIP.
    The board pulls SDA/SCL/INT up to its own ~1.8 V (three 4.7 kΩ "472" resistors); the ESP32 cannot read that, so
    2.2 kΩ pull-ups SDA/SCL -> 3V3 are fitted (bus measured 2.9 V).
  - IMU: GY-521 board sold as MPU6050 carries an **MPU6500** (WHO_AM_I 0x70); libraries that check for 0x68 reject it.
  - EDA (v0.3, 2026-11-13, designed, not yet built): the 3-pin GSR module is replaced by an ADS1115 16-bit ADC
    (I2C 0x48-0x4B) with a 330 kOhm divider (3V3 -> 330k -> AIN0 -> electrode ~ skin ~ electrode -> GND; skin
    current <= 10 uA) read ratiometrically against AIN3 = 3V3, giving conductance in uS (the training unit). No
    polarity question. A 3 s "zero" with the electrodes off the skin removes the ADS1115 input-impedance offset.
    Why: on the bench the 3-pin module saturated outside ~30-560 kOhm, its open-circuit output floated
    (650-880 mV), and noise drove scr_count_rel to 8-14 per window at rest (WESAD median 1).
  - Skin temperature: 10 kOhm NTC bead (2 mm) on ADS1115 AIN1 with a 10 kOhm 1 % divider, replacing the planned
    MAX30205 (cost; stress model D does not use temperature). B value not given by the seller: calibrate.
  - The haptic motor is not fitted yet (alert LED on GPIO25 instead).
- Training data is WESAD Empatica E4 at the WRIST. PPG (fingertip vs wrist) and EDA (finger vs wrist, mV vs µS)
  are therefore domain-shifted; no model result transfers to the prototype until checked on prototype data.
- Wrist HRV (rmssd, sdnn, pnn50) is excluded from every deployable model: Step A found a within-person correlation
  with chest ECG of 0.05 (RMSSD rmcorr, 20 s). The prototype serial log also shows RMSSD 250-337 ms at HR ~70 bpm,
  which is not physiological (reported by the user; log not in the repo).
- The paper draft (docs/, if present) compares fixed vs personal-baseline detectors on WESAD. Every number in it
  must trace to a file in `results/` or `../wesad_baseline/out/`. Never invent or round a number.
- No human recordings (including prototype recordings) may be used as study data before IEC approval.
