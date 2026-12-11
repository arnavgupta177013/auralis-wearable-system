# XIAO ESP32-C3 device results (template)

Fill this in while following
[esp32-hardware-validation-guide.md](../../setup-guides/esp32-hardware-validation-guide.md).

- Every result starts as **NOT RUN**. Replace it only with a value from a parsed device log
  (`device_evidence_report.md`) or from a bench instrument reading you took yourself.
- Leave a field blank or NOT RUN rather than estimating it.
- Do not paste raw serial logs here.
- Do not record any person's physiological signals.
- Record checksums and digests show that a log matches a build; they do not prove which physical board produced
  it. The session table is the record of that.

## Session

| field | value |
|---|---|
| date | |
| tester | |
| flashing approval (by whom, date) | |
| board (expected Seeed Studio XIAO ESP32-C3; marking, any label or number on it) | |
| perfboard revision / identifier | |
| manifest board (`board.id`, expected xiao_esp32c3) and pin profile (`pins.profile`) | |
| git commit (manifest `git.commit`) | |
| manifest source digest (`source_digest32`) | |
| manifest actuator (`builds.<mode>.actuator_config`: gpio, board_confirmation, firmware_may_drive) | |
| device-reported source digest (boot line) | |
| device model digest (expected f52d357a) | |
| device CPU frequency (MHz, `hello.cpu_mhz`, expected 160) and timer (`hello.timer`, expected riscv_pccr) | |
| cycle-counter check (parser `timer_check`: status, cycles per µs) | NOT RUN |
| parser evidence class (must be DEVICE) | |

## A. Perfboard wiring (stage A, board unpowered)

Record what is on the board, not what the schematic says. Use the pad label and the GPIO number.

| item | pad (Dn) | GPIO | how confirmed (continuity / trace / photo) | notes |
|---|---|---|---|---|
| I2C SDA | | | | sensor boards reached: |
| I2C SCL | | | | |
| MAX30100 INT (unused by firmware) | | | | wired? |
| MPU6500 INT (unused by firmware) | | | | wired? AD0 level: |
| alert LED / haptic driver input | | | | fitted? driver? pull-down? flyback diode? |
| anything on D0 / D8 / D9 / D6 (GPIO2 / 8 / 9 / 21) | | | | |

| item | value |
|---|---|
| I2C pull-up value and rail (must reach 3V3) | |
| sensor supply: all from the XIAO 3V3 pin? anything on 5V? | |
| ADS1115 ADDR connection; AIN0 / AIN1 / AIN3 as in schematic v0.3? | |
| EDA series resistor, measured out of circuit (Ω) | |
| NTC fixed resistor (Ω) and rail | |
| photos taken (both sides) | |
| GPIO6 / GPIO7 are the I2C lines or unconnected (needed before flashing the compile-test build onto the perfboard) | |

Pins entered into `board_config.h` (by whom, date, resulting source digest):

## 1. Build and boot

| item | normal build | diagnostic build |
|---|---|---|
| compiler warnings | | |
| flash bytes / maximum | | |
| static RAM bytes / maximum | | |
| `.bin` SHA-256 (first 16 hex digits) | | |
| boots and prints identity | NOT RUN | NOT RUN |
| reset reason at first boot | | |
| boot line: board, pin profile, SDA / SCL GPIOs, alert output | | |
| alert LED / motor stays off (if fitted) | | NOT RUN |
| identity `app_md5` matches the manifest | n/a | NOT RUN |
| free heap / minimum free heap at boot (B) | | |

## 2–3. Parity and scenarios (parser status)

| test | status | n / expected | notes (max abs logit difference, threshold-ambiguous count) |
|---|---|---|---|
| model_parity | NOT RUN | | |
| gate_cases | NOT RUN | | |
| alert_seqs | NOT RUN | | |
| cal_cases | NOT RUN | | |
| e2e (15 scenarios) | NOT RUN | | |

## 4. Latency benchmarks (parser report, µs at the reported CPU frequency)

| benchmark | n | median | P95 | P99 | max | status vs target |
|---|---|---|---|---|---|---|
| model_inference | | | | | | NOT RUN (target P95 ≤ 10 ms) |
| feature_to_decision | | | | | | NOT RUN (target P95 ≤ 100 ms) |
| feature_extraction | | | | | | n/a |
| eda_sample_push | | | | | | n/a |
| eda_sample_push_calibrating | | | | | | n/a |
| bvp_sample_push | | | | | | n/a |
| ppg_burst_frontend | | | | | | n/a |
| eda_frame_conversion | | | | | | n/a |
| calibration_finish | | | | | | n/a |
| timer_overhead | | | | | | n/a |
| free heap / minimum / largest block before benchmarks (B) | | | | | | |
| loop-task stack high-water mark after benchmarks (B unused) | | | | | | |

## 5. Sensor diagnostics

### MAX30100

| item | value |
|---|---|
| part ID / rev ID / mode / SpO2 config / LED config (expected 0x11 / – / 0x02 / 0x47 / 0x08) | NOT RUN |
| measured sample rate (Hz) | |
| samples / lost to overflow / overflow events / FIFO maximum | |
| raw minimum / maximum / mean | |
| saturated / below contact (provisional threshold 10000) / flat-railed | |
| I2C errors / re-initialisations | |
| parser status | NOT RUN |

| polarity step | raw mean | raw SD | samples |
|---|---|---|---|
| no_target | | | |
| white_5mm | | | |
| white_1mm | | | |
| black_1mm | | | |

### ADS1115 and EDA

| item | value |
|---|---|
| address / config written / config read / match | NOT RUN |
| supply (V, ADS1115) / supply (V, multimeter at AIN3) | |
| series resistor, measured out of circuit (Ω; nominal 330 k) | |
| AIN3 wired straight to 3V3 as in schematic v0.3? (yes / no + description) | |
| zero level (µS, `eda_zero`) | |
| frames / integrity-invalid frames / conversion errors (1 MΩ, 30 s) | |
| frame period min / max (µs) | |
| parser status | NOT RUN |

| resistor, measured (Ω) | reference G (µS) | measured mean (µS) | SD (µS) | absolute error (µS) | relative error | frames |
|---|---|---|---|---|---|---|
| ~100 k | | | | | | |
| ~220 k | | | | | | |
| ~470 k | | | | | | |
| ~1 M | | | | | | |
| ~2.2 M | | | | | | |
| ~4.7 M | | | | | | |

Repeatability: repeat the 1 MΩ step three times and record the three means here:

Resistor-bench acceptance: **blocked** until the circuit is confirmed and a tolerance is agreed (parser:
INCOMPLETE).

### NTC and MPU6500 (interface check only; not model inputs)

| item | value |
|---|---|
| NTC node voltage / resistance / temperature (β 3950 K, uncalibrated) | NOT RUN |
| room thermometer reading (°C) | |
| MPU WHO_AM_I (expected 0x70) / mean g / SD g at rest | NOT RUN |

## 6. Physical faults

| fault | baseline OK | detected | detect s | recovered | recovery s | actuator requested on a non-valid window | operator confirmed | parser status |
|---|---|---|---|---|---|---|---|---|
| ppg_unplug | | | | | | | | NOT RUN |
| ppg_contact | | | | | | | | NOT RUN |
| eda_open | | | | | | | | NOT RUN |
| eda_short | | | | | | | | NOT RUN |
| ads_unplug | | | | | | | | NOT RUN |

## 7. Continuous operation (bench workload, target 120 min)

| item | value |
|---|---|
| duration (s) / completed | NOT RUN |
| boots in log (must be 1) | |
| PPG loss fraction / EDA loss fraction (target < 1 %) | |
| deadline misses (missed or skipped EDA periods) | |
| loop maximum (µs) / iterations over 20 ms | |
| minimum free heap (B) / stack high-water mark (B unused) | |
| I2C errors / PPG re-initialisations / overflow events | |
| windows / valid windows / actuator requested on non-valid windows (must be 0) | |
| parser status | NOT RUN |

## Watchdog and reset reason (`w`)

| item | value |
|---|---|
| reset reason | NOT RUN |
| task watchdog enabled / timeout / idle CPU0 watched (C3: expected no) / FreeRTOS unicore (C3: expected yes) | |
| loop task watched (expected: no) | |
| brownout detector | |
| progress user subscribed during a live run / stale limit (expected 2500 ms) / feeds / withheld / stall events | |
| reset class / consecutive abnormal resets / repeated_reset_latched | |

## 8. Reliability layer (bench; pass criteria in esp32-deployment-and-validation.md section 8.2)

| test | status | observations (times, records, parser line) |
|---|---|---|
| R1 watchdog stall (`W`), parser `watchdog_stall` | NOT RUN | |
| R2 reset latch (3 × `W`, then power-on) | NOT RUN | |
| R3 MAX30100 SDA disconnect 30 s during `s 5` (fault, back-off, recovery, one boot) | NOT RUN | |
| R4 ADS1115 SDA disconnect 30 s; resistor removed 70 s (`prolonged_eda_loss`) | NOT RUN | |
| R5 boot without MAX30100 (normal build; no halt, recovery) | NOT RUN | |
| R6 actuator pulses ≤ 2 s, gaps ≥ 4 s (scope; needs actuator approval) | NOT RUN | |
| R7 driver input LOW during reset, boot and flashing (scope; external pull-down) | NOT RUN | |
| R8a white card 5 mm (`p`): pulse blocks pass / fail, ratio min–max, beat rule accepts / HR | NOT RUN | |
| R8b black card pressed (obstruction) | NOT RUN | |
| R8c uncovered, steady room light | NOT RUN | |
| R8d uncovered, lamp on/off every ~5 s (ambient light; measurement) | NOT RUN | |
| R8e uncovered, mains LED lamp at 10 cm (flicker; measurement) | NOT RUN | |
| R8f white card slid on the sensor (surface motion; measurement) | NOT RUN | |
| R8g SDA disconnected 20 s and reconnected: no block evaluated while disconnected, fault, recovery | NOT RUN | |
| R8 recovery eligibility: normal build, condition (a) for 10 min after calibration: never READY, actuator 0, `ppg_no_pulse_evidence` on withheld windows | NOT RUN | |
| R8 recovery with a real pulse | NOT RUN (needs an IEC-approved protocol) | |
| parser `device_status` (records, states seen, no diagnostic actuator command) | NOT RUN | |

## BLE communication (guide section "BLE communication", steps B1–B24; bench only, no person connected)

| step | result | value / notes |
|---|---|---|
| B1 build `--ble` (manifest `communication`, warnings) | NOT RUN | |
| B2 identity and boot lines | NOT RUN | |
| B3 link state after boot (`k` / `n`) | NOT RUN | |
| B4 scan (name, service UUID, RSSI at 1 m) | NOT RUN | |
| B5 advertisement contains only name + service UUID | NOT RUN | |
| B6 pairing refused outside the window (client-initiated, OS-initiated, unpaired read) | NOT RUN | |
| B7 pairing inside the window; first records | NOT RUN | |
| B8 window closes after 120 s | NOT RUN | |
| B9 10 min stream (gaps, contract check) | NOT RUN | |
| B10 negotiated MTU | NOT RUN | |
| B11 reconnect after 60 s (gap report, no replay) | NOT RUN | |
| B12 second client refused | NOT RUN | |
| B13 out of range and back | NOT RUN | |
| B14 fault injection (malformed / prohibited / recalibrate refused) | NOT RUN | |
| B15 100 reconnects (heap) | NOT RUN | |
| B16 acquisition coexistence (gaps, stalls with / without client) | NOT RUN | |
| B17 memory (`free_heap`, `min_free_heap`) | NOT RUN | |
| B18 bond removal | NOT RUN | |
| B19 perfboard P1: USB interlock during a session | NOT RUN | |
| B20 current draw per state | NOT RUN | |
| B21 perfboard P1: USB provisioning with interlock active | NOT RUN | |
| B22 bonded reconnect after reboot, window closed | NOT RUN | |
| B23 battery-only monitoring, 10 min | NOT RUN | |
| B24 battery-only pairing attempt refused | NOT RUN | |

## Sign-off

Device acceptance needs a reviewed parser report with evidence class DEVICE and every stage PASS. The resistor bench
also needs a confirmed circuit, and an actuator needs its own approval. Until then the XIAO ESP32-C3 firmware is
**not validated**.

| reviewer | date | decision |
|---|---|---|
| | | |
