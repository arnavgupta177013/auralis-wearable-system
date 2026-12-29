# auralis_model_d — stress model D on the XIAO ESP32-C3 / ESP32 (perfboard / breadboard prototype)

**Stress detection only** (WESAD lab stressor, TSST). Not panic or anxiety detection, not a medical device.
Model D is validated on WESAD wrist data only. **On this prototype it is UNVALIDATED** (fingertip PPG, finger or palm
EDA electrodes). No prototype recordings may be used as study data before IEC approval.

**Nothing in this folder has run on an ESP32-C3 or an ESP32.** The sketch compiles without warnings for the primary
target, the Seeed Studio XIAO ESP32-C3, and for the legacy ESP32 DevKit; every other result is from a PC. Compile
compatibility is not physical validation. Full design, gating rules and verification record:
[embedded-signal-quality-pipeline.md](../../../documentation/system-architecture/embedded-signal-quality-pipeline.md).

## Files
| file | what it is |
|---|---|
| `auralis_model_d.ino` | hardware glue only: own MAX30100 register driver, ADS1115 scheduler, motion-sensor glue (`motion_sensor.h`), serial status, sensor recovery attempts, task-watchdog user, actuator output through `actuator_output.h` (only with a confirmed actuator) |
| `reliability_manager.h` | reliability state machine (10 states, transition table), calibration lifecycle (event categories 1-3), bounded sensor recovery with back-off, reset history and latch |
| `actuator_output.h` | fail-closed actuator output: HIGH only with an armed `esp_timer` off-timer; a timer error holds the pin LOW until reset. A software cut-off, not a validated electrical one |
| `alert_manager.h` | alert lifecycle downstream of the frozen decision chain (idle / active / inhibited / dismissed / cooldown), fresh-evidence, cooldown, rate limit, bounded output pattern, the single actuator permission decision |
| `ppg_integrity.h` | PPG acquisition integrity: per 2.5 s block, pulse-band power must exceed the broadband noise floor (design-derived ratio 1); a failed block withholds windows for the PPG event horizon and is a signal-loss event for the reliability layer |
| `progress_watchdog.h` | progress checkpoints that decide whether the task watchdog may be fed |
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
| `acquisition_schedule.h` | the 4 Hz EDA tick clock: after a loop stall the accumulated frame comes first, then one invalid sample per missed period, in time order |
| `board_config.h` | board profiles (XIAO ESP32-C3 generic, P4 perfboard, ESP32 DevKit legacy; P1 and Rev C retired) and the only GPIO definitions, with compile-time pin and confirmation-flag checks |
| `eda_excitation.h` | P4 switched EDA excitation: high-impedance idle, break-before-make, RET low before EXC high, read-back, settle and conversion gating (finger channel interface only; acquisition disabled) |
| `power_safety.h` | P4 power interlock: USB detect (debounced, USB-host cross-check) and battery low-voltage inhibition with hysteresis; battery-only operation required |
| `status_indicator.h` | P4 status LED patterns (power inhibit > fault > reliability state) |
| `event_button.h` | P4 event button:
| `motion_sensor.h` | MPU6500 / MPU6050 driver: identity check (WHO_AM_I 0x70 / 0x68 only), device-specific configuration with read-back, periodic re-verification, per-sample range check, frozen-output and read-error faults, rate-limited bounded recovery; plain C99 with a register-access interface debounced, bounded queue, held-at-boot and stuck detection; generic events without command semantics |
| `ble_protocol.h` | BLE protocol v1.0: UUIDs, code tables, CRC-16, message framing, fragmentation, bounded reassembly, commands ([specification](../../../documentation/system-architecture/ble-communication-protocol.md)) |
| `ble_records.h` | BLE message bodies built from the existing records (read-only, `const` inputs) and the state-transition detector for events |
| `ble_link.h` | BLE connection / session state machine, bounded queues, scheduling, notification credits, command policy (no stack calls) |
| `ble_transport_esp32.h` | **only with `AURALIS_BLE_ENABLED=1`**: GATT server, LE Secure Connections security, stack callbacks into the link's bounded inbox |
| `serial_link_esp32.h` | **only with `AURALIS_SERIAL_LINK=1`** (diagnostic build with BLE, bench only): the USB bench link, a second, wired transport of `ble_link.h` on the USB CDC port; a gateway subscription starts the live run. Never a person |
| `serial_link_codec.h` | line framing of the USB bench link (`AURL HELLO/OPEN/SUB/UNSUB/CLOSE`, `AURL I/F/S`); no command channel |
| `firmware_identity.h` | firmware version, source digest (set by the build tool) and model digest (`f52d357a`) |
| `diagnostic_firmware.h` | **diagnostic build only**: serial menu for verification, benchmarks, sensor diagnostics, physical faults and the soak run; actuator held off |
| `device_verification.h` | **diagnostic build only** (and host test): parity harness, end-to-end synthetic scenarios, latency benchmarks, evidence records |
| `device_reference_vectors.h` | **generated** synthetic reference vectors and scenarios (`src/device_reference_vectors.py`); no WESAD data |
| `test/` | host programs: `perfboard_tests.c` (P4 excitation, conversion, timing model, power interlock, LED, button, two-topology replay), `actuator_glue_host.cpp` (sketch actuator glue incl. the PWM backend), `ble_tests.c` (BLE protocol, reassembly, link, commands, integration; golden vectors and serial parity generators), `motion_tests.c` (motion driver against a simulated register-level MPU6500 / MPU6050 with fault injection), `reliability_tests.c` (reliability, alert-management, watchdog and power-interlock checks; device-status fixture), `pipeline_unit_tests.c` (synthetic unit checks), `pipeline_replay.c` (WESAD replay, emulated MAX30100 acquisition, peak ties), `harness.c` + `gen_and_compare.py` (front-end parity), `afe_test.c` (conversions), `device_verification_host.c` (host build of the device harness) |

All headers are plain C99 without Arduino code (except `ble_transport_esp32.h`, the ESP32 BLE binding). **No
third-party library**: the MAX30100, the ADS1115 and the MPU6500 / MPU6050 are read with `Wire`. BLE (off by default; build with
`firmware_build.py --ble`) uses only the BLE library bundled with the ESP32 Arduino core 3.1.3 (Bluedroid). MAX30100lib is no longer used: its FIFO read returned 0 samples once the 16-sample FIFO was full
and so stalled permanently (seen on the bench on 2026-11-12), and it hid the overflow counter.

## Hardware assumed
Board: **Seeed Studio XIAO ESP32-C3** on the perfboard (primary; single RISC-V core at 160 MHz, no FPU, native USB
serial) or the legacy ESP32 DevKit on breadboard v0.3. Sensors: green MAX30100 board (part ID 0x11) with 2.2 kΩ
pull-ups SDA/SCL → 3V3 · GY-521 with MPU6500 (ID 0x70) or MPU6050 (ID 0x68) · ADS1115 on the same I2C bus (0x48–0x4B, found
automatically).

Pins come only from `board_config.h`, selected by the board in the FQBN:

| board | pin profile | SDA / SCL | alert output |
|---|---|---|---|
| XIAO ESP32-C3 | `compile_test` until the perfboard wiring is confirmed | GPIO6 / GPIO7 (D4 / D5, the board default; **not confirmed**) | **disabled** |
| ESP32 DevKit | `breadboard_schematic_v0.3` | GPIO21 / GPIO22 | GPIO25, 330 Ω + LED |
| XIAO ESP32-C3, P4 as built (`AURALIS_HW_P4_AS_BUILT=1`) | `perfboard_p4_as_built_provisional` until confirmed | GPIO5 / GPIO10 (D3 / D10; reported by the hardware owner, **not confirmed**) | PWM motor GPIO20, **disabled** until confirmed with approved frequency and duty; inhibited in every normal build because no battery divider is fitted |

The as-built P4 profile (the assembled board, firmware hand-over of 14 Dec 2026; circuit from assembly manual rev P4)
has switched wrist EDA (EXC GPIO3 → R3 100 kΩ → electrode E1 ~ skin ~ E2 = node/AIN0 → R4 330 kΩ → RET GPIO4,
series-sense conversion), USB sensing with a power interlock (GPIO8 with the 200 kΩ / 330 kΩ divider, no internal
pull), a status LED (GPIO2, active HIGH) and an event button (GPIO9). It has **no battery divider** (battery state
`not_fitted`: the interlock never releases, so monitoring and normal-build excitation never start) and **no finger
EDA** (GPIO5/10 are the I²C bus). GPIO6, GPIO7 and GPIO21 are damaged on this XIAO and are never assigned or driven.
Every function stays inactive (pin -1) until its `AURALIS_P4_AS_BUILT_*_CONFIRMED` flag is set; unsafe flag
combinations do not compile, and any retired `AURALIS_HW_P4` / `AURALIS_P4_*`, `AURALIS_HW_P1` / `AURALIS_P1_*` or
`AURALIS_HW_REVC` / `AURALIS_REVC_*` definition is a compile error. Decisions:
[perfboard-p4-as-built-hardware-reconciliation.md](../../../documentation/system-architecture/perfboard-p4-as-built-hardware-reconciliation.md);
circuit, conversion, timing budget and limits:
[perfboard-p4-hardware-integration.md](../../../documentation/system-architecture/perfboard-p4-hardware-integration.md).

The confirmed XIAO pins are entered at the top of `board_config.h` (`AURALIS_XIAO_CONFIRMED_*`,
`AURALIS_XIAO_WIRING_CONFIRMED 1`). Compile-time checks refuse pins that are not on the board header, the C3's
flash and USB pins, conflicting assignments, and an actuator on a strapping or boot-log pin. MAX30100 and motion-sensor
INT lines are not used (polled).

| ADS1115 input | circuit |
|---|---|
| AIN0, EDA | 3V3 → 330 kΩ → AIN0 → electrode A ~ skin ~ electrode B → GND. Max current through skin 3.3 V / 330 kΩ = 10 µA |
| AIN1, skin temperature | 3V3 → 10 kΩ (1 %) → AIN1 → NTC 10 kΩ (2 mm bead) → GND |
| AIN3, supply | wired straight to 3V3: both dividers are computed ratiometrically, so rail drift cancels |

The DevKit pins match `hardware/electronics/draw_schematic.py`. The planned custom PCB uses a MAX30102; it needs its own FIFO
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
| window gating | a window every 5 s; scored only if no reason bit is set (18 reasons, see the design document section 5; bit 17 `ppg_no_pulse_evidence` is the PPG acquisition-integrity rule of `ppg_integrity.h`). A missing heart rate withholds the window; the median imputation in the model header is never acted on |
| decision | `auralis_window_alert` (OP1) on VALID windows → 4-of-5 smoother (withheld windows enter as 0) → policy alert state NONE / ACTIVE / SUSPENDED_SIGNAL_LOSS (frozen, unchanged) |
| alert | reliability state `monitoring_ready` + alert manager (fresh evidence, cooldown, rate limit, dismissal, bounded pattern) → actuator only if `AURALIS_ACTUATOR_ENABLED` (off by default on both boards) |

**Skin temperature** is printed (°C) but is not a model input. `NTC_BETA_K` defaults to 3950 and `TEMP_OFFSET_C` to 0;
both must be set from a calibration against a reference thermometer.

**Motion** is not a model input; it is a calibration rule and a diagnostic. With the shipped weights a heart rate of
about 101 bpm alone crosses the window threshold, so exercise is expected to cause alerts.

## Operation (Serial Monitor 115200; on the XIAO the native USB port, baud rate ignored)
1. ZERO, 3 s: EDA electrodes off the skin and apart.
2. Electrodes on, fingertip on the pulse sensor.
3. 60 s warm-up, then 5 min calibration: sit still and relaxed. The actuator stays off.
4. RUNNING: one status line every 5 s with reason names, reliability state and alert state. A `STATUS` line on every
   state change. The actuator (only if confirmed in `board_config.h`) runs a bounded pattern during an active alert.

A missing or failing sensor no longer halts the device: it is retried with back-off (2 s doubling to 32 s), and no
alert is possible until all sensors are healthy and a calibration is valid. Three abnormal resets in a row latch a
fault (alerts inhibited) until `L`. Design:
[embedded-reliability-and-alert-management.md](../../../documentation/system-architecture/embedded-reliability-and-alert-management.md).
**Behaviour change:** the DevKit LED on GPIO25 no longer lights unless `AURALIS_DEVKIT_ACTUATOR_CONFIRMED=1`.

On the XIAO, output written while no terminal is open is dropped, and the normal build never waits for the USB port.

Commands: `c` recalibrate · `z` redo the zero step (restarts the pipeline) · `d` dismiss the active alert · `s` status ·
`L` clear a latched fault · `v` toggle CSV output.
**Do not flash without approval.**

## Builds (normal and diagnostic)
```
python firmware/esp32/tools/firmware_build.py --clean                       # XIAO ESP32-C3 (default)
python firmware/esp32/tools/firmware_build.py --board esp32_devkit --clean  # legacy DevKit
python firmware/esp32/tools/firmware_build.py --board xiao_esp32c3_p4_as_built --clean   # P4 perfboard as built
python firmware/esp32/tools/firmware_build.py --board xiao_esp32c3_p4_as_built --define AURALIS_P4_AS_BUILT_WIRING_CONFIRMED=1 ...
                                                                            # compile-only check of flag sets
python firmware/esp32/tools/firmware_build.py --board xiao_esp32c3_p4_as_built --mode diagnostic --ble --serial-link --clean
                                                                            # BENCH ONLY: USB bench link (build/<board>-ble-serial)
```
The USB bench link (`--serial-link`) carries the BLE protocol's own messages over the USB cable to the gateway in
bench mode. Procedure, with the hardware owner's confirmation flags, flashing and the acceptance steps:
`documentation/setup-guides/usb-bench-link.md`. Its host tests are `test/serial_link_tests.c`
(`gcc -std=c99 -Wall -Wextra -Werror test/serial_link_tests.c -lm`).
`--define` builds go to `firmware/esp32/build/custom/<board>/`, are labelled `explicit_override` in their manifest and
never print an upload command; a flashable configuration is set in `board_config.h`.
This builds both configurations with `--warnings all` and a fully pinned FQBN into
`firmware/esp32/build/<board>/` (gitignored) and writes `build_manifest.json` there. The manifest records the board,
pin configuration, source, model and reference digests, toolchain, sizes and artifact hashes. The tool never uploads. `--print-upload-command` only prints the command for a person to run after approval.

The **diagnostic build** (`-DAURALIS_DIAGNOSTIC_BUILD=1`) replaces the operating flow with a serial menu: verification
(`a`, `m`, `g`, `e`), benchmarks (`b`), sensor diagnostics (`p`, `o`, `z`, `d`, `r`, `t`), physical fault steps (`f`),
a soak run (`s`), a watchdog report (`w`), the watchdog stall bench test (`W`, resets the device), a device-status
record (`u`, with the `hardware` object) and a 30 s power / board-IO monitor (`P`, P4; never excites an electrode). Its alert pin, if any, is held LOW at compile time. Results are CRC-checked
`AUR1` records for `firmware/esp32/tools/device_evidence.py`. Design, benchmark definitions and targets:
[esp32-deployment-and-validation.md](../../../documentation/system-architecture/esp32-deployment-and-validation.md).
Device test steps:
[esp32-hardware-validation-guide.md](../../../documentation/setup-guides/esp32-hardware-validation-guide.md).

## Verification (on a PC, not on an ESP32)
From `software/ml-models/wesad_edge_model`:
```
python -m unittest tests.test_embedded_pipeline tests.test_embedded_reliability -v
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
- Compile (arduino-cli 1.6.0, esp32:esp32 3.1.3), 2026-12-07, source digest `68069868`, all builds 0 warnings:
  XIAO ESP32-C3 normal 321,556 B flash (24.5 %) / 55,944 B static RAM (17.1 %), diagnostic 378,090 B (28.8 %) /
  103,328 B (31.5 %); ESP32 DevKit normal 334,360 B / 64,344 B, diagnostic 382,216 B / 111,896 B. Two clean XIAO
  builds are byte-identical.
- Device verification harness on the host (`tests/test_device_verification.py`, 60 tests): model parity 207/207,
  gate 32/32, alert 66/66, calibration 20/20, 15 end-to-end scenarios (2,188 windows) PASS. These are host results,
  not device evidence.
- Retrospective gating effect on WESAD (`python -m src.firmware_gating_evaluation`), 97.9 % of scored windows are
  scored on the device (stress 96.2 %). In-sample (frozen all-subject model; optimistic): smoothed sensitivity
  0.783 → 0.726, false-alarm events per hour 6.83 → 6.63. Held out (stored LOSO predictions): per-subject F1 0.762 →
  0.726, sensitivity paired difference -0.052 [-0.093, -0.018], 14 of 15 stress episodes detected, false-alarm events
  per hour 7.63 → 7.43. Neither is an independent validation. Details: design document, sections 9.6 and 9.7.

The earlier synthetic front-end parity test (`test/harness.c`, same recording as `test/gen_and_compare.py`) runs in
`tests/test_synthetic_parity.py`. The conversion test `test/afe_test.c` (11 checks, arithmetic only) runs in
`tests/test_embedded_pipeline.py`.

## Not verified / known gaps
- Nothing has run on an ESP32-C3 or an ESP32: no measurement of the delivered MAX30100 sample rate, FIFO behaviour, I2C error
  rates, stack, heap or loop timing. The diagnostic build measures all of these; no device log exists yet. On the C3 float32 runs in software (no FPU);
  its latency is measured, not assumed. The register driver was audited against the data sheet (design document,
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
- The XIAO perfboard wiring is not confirmed: the XIAO builds use compile-test I2C pins and no actuator.
- P4 (provisional): host-tested and compile-verified only. Pin map, resistor values (effective R3 / R4), reset-state
  pin levels, strapping-pin levels with the dividers fitted (GPIO2, GPIO8), USB detection with the 200 kΩ / 330 kΩ
  divider, the fitted motion module (MPU6500 or MPU6050), battery readings, the 30 ms settle, the loop timing on the
  C3 (the window computation cost is an assumed 25 ms) and the motor PWM are NOT RUN. Finger EDA acquisition is
  disabled (acquisition budget). Charging the cell and operating the motor are blocked (correction register P4-03,
  C11). Hardware validation guide, section "Perfboard P4".
- The reliability layer (watchdog user, reset latch, sensor recovery, actuator off-timer) is host-tested and
  compile-verified only; its bench procedures (R1-R8 in the hardware validation guide) have not been run. No
  calibration storage across resets (deliberate).
- A flat mid-range PPG (static reflector) is not detected by the contact check or G1; in a synthetic
  characterisation noise peaks later produced VALID windows (design document, section 12). Bench measurement R8.
  The endurance test (120 min bench soak) is implemented in the diagnostic build but has not been run.
