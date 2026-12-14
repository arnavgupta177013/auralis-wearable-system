# XIAO ESP32-C3 perfboard P4: hardware abstraction and firmware integration

Status, 13 Dec 2026: **implemented and verified on the host and by compilation only.** The design source is the
*Auralis Perfboard Assembly Manual*, XIAO ESP32-C3 build, revision P4, 12 Dec 2026 (34 pages; SHA-256
`5e88c19b…e4588a25`; kept outside the repository, unmodified; its PDF metadata title still says "(rev P1)", recorded
as register item P4-09, the footers and cover are authoritative). Nothing here has been checked on an assembled board.
Wiring, electrical behaviour, timing on the ESP32-C3 and every physical result are **NOT RUN**. Monitoring stays
stress detection (WESAD TSST); nothing here supports a panic or anxiety claim, and nothing here is clinical or
regulatory evidence.

> **Superseded in part, 14 Dec 2026.** The assembled board differs from this document's pin map: I²C on GPIO5/10, the
> status LED on GPIO2, no battery-voltage divider, no finger EDA, and GPIO6, GPIO7 and GPIO21 unusable. The firmware
> target is now `xiao_esp32c3_p4_as_built` (`AURALIS_HW_P4_AS_BUILT=1`, `AURALIS_P4_AS_BUILT_*` flags, BLE protocol
> 1.3 code 5, firmware 0.7.0); the as-designed profile described below (`xiao_esp32c3_p4`, `AURALIS_HW_P4`,
> `AURALIS_P4_*`, code 4) is **retired** and refused. Sections 1 (pin map, flags) and the identity statements below
> are historical; the circuit derivations (EDA, USB detect, motor gate, motion sensor) still apply. See
> [perfboard-p4-as-built-hardware-reconciliation.md](perfboard-p4-as-built-hardware-reconciliation.md).

Every disagreement between the manual, the earlier firmware and the project's safety rules is tracked in
[perfboard-p4-assembly-manual-correction-register.md](perfboard-p4-assembly-manual-correction-register.md).
Bench procedures: [hardware validation guide, section "Perfboard P4"](../setup-guides/esp32-hardware-validation-guide.md).
Test evidence: [perfboard-p4-reconciliation-test-record.md](test-evidence/perfboard-p4-reconciliation-test-record.md).

This document replaces the P1 integration document, which was removed from the working tree after this
reconciliation (it remains in the Git history at commit `3437875`; the P1 test record is kept as evidence and P1
evidence is not relabelled). Every derivation that still applies to P4, because the circuit is unchanged apart from
the USB detect divider and the motion module (register, "Hardware delta P1 → P4"), is restated here.

## 0. Hardware lineage

| Generation | Board | Firmware profile | BLE code (board / hw_revision) | Status |
|---|---|---|---|---|
| Breadboard v0.3 | ESP32 DevKit (WROOM-32E), fixed 330 kΩ divider, LED on GPIO25 | `esp32_devkit` | 0 / 0 | legacy, unchanged |
| Generic XIAO | XIAO ESP32-C3, compile-test pins, no actuator | `xiao_esp32c3` | 1 / 1 | compile profile, unchanged |
| Provisional "Rev C perfboard" | pin map of 2026-12-07 | `xiao_esp32c3_revc` | 2 / 2 | **retired** (compile error; build refused; records refused at the gateway) |
| Perfboard P1 | XIAO ESP32-C3 perfboard per the P1 manual | `xiao_esp32c3_p1` | 3 / 3 | **retired** 13 Dec 2026 (compile error; build refused; records refused at the gateway) |
| Perfboard P4 as designed | XIAO ESP32-C3 perfboard per the P4 manual pin map | `xiao_esp32c3_p4` (`AURALIS_HW_P4=1`) | 4 / 4 | **retired** 14 Dec 2026 (refused; records refused at the gateway) |
| **Perfboard P4 as built** | the assembled board (firmware hand-over, 14 Dec 2026) | **`xiao_esp32c3_p4_as_built`** (`AURALIS_HW_P4_AS_BUILT=1`) | **5 / 5** | **current** |
| Custom PCB "Rev C" | ESP32-C3 PCB planned from January 2027 | none | none | **not implemented** |

**P1 retirement.** Any `AURALIS_HW_P1` / `AURALIS_P1_*` definition is a compile error with a migration message
("rebuild for xiao_esp32c3_p4 and confirm the P4 wiring"), and `firmware_build.py --board xiao_esp32c3_p1` is refused
with exit 2. There is no alias: P1 confirmation flags do not carry over, because each was given for a specific
assembled board, and the USB detect divider of the P4 board is a different circuit. Codes 2 and 3 are never reused.
Historical P1 builds and evidence remain reproducible from commit `3437875`. Firmware version: **0.6.0** (was 0.5.0).

The frozen Model D is unchanged: hr_mean, eda_slope_rel and scr_count_rel; float32; 30 s windows; 5 s stride; 64 Hz
PPG; 4 Hz wrist EDA; personal-baseline calibration; the same threshold; 4-of-5 smoothing (protected files compared by
SHA-256 before and after this change; model header SHA-256 `05ecddfd…0d9f4d3c`, model digest `f52d357a`, unchanged).

## 1. Board profile and confirmation flags

`board_config.h`, selected with `AURALIS_HW_P4=1` on `ARDUINO_XIAO_ESP32C3` (build tool: `--board xiao_esp32c3_p4`).
Pin map (P4 manual p. 9–14, compared pin by pin; identical to the retired P1 profile).

| Function | GPIO (XIAO pad) | Circuit (P4 manual) | Effective in the default build |
|---|---|---|---|
| I²C SDA / SCL | 6 (D4) / 7 (D5) | 2.2 kΩ to 3V3; ADS1115 0x48, MAX30100 0x57 (flying lead, p. 11), MPU6500 / MPU6050 0x68 | 6 / 7 (bus) |
| Battery sense | 2 (D0), **strapping** | VBAT_SW – 200 k – GPIO2 – 200 k ∥ 100 nF – GND | -1 |
| Wrist EDA EXC / RET | 3 (D1) / 4 (D2) | EXC – R3 100 k – E1 ~ skin ~ E2 = node – R4 330 k – RET | -1 |
| Finger EDA EXC / RET | 5 (D3) / 10 (D10) | same network, R5/R6, node AIN2 | -1 (never excited) |
| Status LED | 21 (D6), UART0 TX | 330 Ω + LED | -1; pin released to high-Z |
| Motor gate | 20 (D7), UART0 RX | R13 100 Ω, R14 100 k to GND, 2N7000, 1N4148, 100 nF | -1; pull-down enabled |
| USB detect | 8 (D8), **strapping** | 5 V – **R10 200 k** – GPIO8 – **R11 330 k** – GND (**changed**, p. 2, 4, 10) | -1 |
| Event button | 9 (D9), **BOOT strapping** | to GND; XIAO BOOT pull-up | -1 |

ADS1115 (ADDR to GND, 0x48, ±4.096 V, 128 SPS): AIN0 wrist node, AIN1 NTC (10 k / 10 k, B 3950 provisional), AIN2
finger node (not acquired), AIN3 wired to 3V3 (ratiometric reference).

Confirmation flags (all default 0; set only by the hardware owner after the named bench check on this board):
`AURALIS_P4_WIRING_CONFIRMED`, `_EDA_EXCITATION_CONFIRMED`, `_FINGER_EDA_CONFIRMED` (status only: finger pins stay
high-impedance), `_POWER_SENSE_CONFIRMED`, `_STATUS_LED_CONFIRMED`, `_MOTOR_CONFIRMED`, `_MOTOR_PWM_HZ` and
`_MOTOR_DUTY_PERMILLE` (no defaults), `_BENCH_EXCITATION` (diagnostic resistor fixtures only).

Compile errors (tested in `test_perfboard_hardware.py::BoardConfigGuards`): any retired `AURALIS_HW_REVC` /
`AURALIS_REVC_*` or `AURALIS_HW_P1` / `AURALIS_P1_*` definition; a P4 flag without the P4 profile; P4 on the DevKit;
generic XIAO flags with P4; any function flag before WIRING; FINGER without EXCITATION; EXCITATION without
POWER_SENSE unless BENCH; BENCH outside a diagnostic build or without EXCITATION; MOTOR without POWER_SENSE; motor
frequency outside 100–40000 Hz or duty outside 1–1000 ‰. Static assertions: every pin on the XIAO header, pins
distinct, no driven pin on a strapping pin or GPIO21, strapping pins used only for the inputs the manual assigns to
them, the actuator (if any) is the motor pin.

`AURALIS_ACTUATOR_ENABLED` holds only with the motor flag; the sketch additionally holds the output LOW in every
diagnostic build.

### Safe-state initialisation (`p4SafeStateInit`)

Called directly after `alertOutputInit()` in `setup()` of every P4 build. It never enables an output driver. The P4
motor driver is the P1 driver (R13 100 Ω, R14 100 kΩ). Motor operation is **not authorised** by this work.

- **GPIO20 (motor gate).** After reset the pin is U0RXD with the ~45 kΩ internal pull-up enabled. With R14 = 100 kΩ the
  gate sits near 2.27 V, inside the 2N7000 threshold range: the motor can conduct partially. The firmware removes
  the pull-up and enables the pull-down. **Firmware-controlled interval:** from the start of `setup()` onward.
  **Not firmware-controlled:** reset to `setup()` (ROM, bootloader, application start-up) — the gate then follows the
  reset pull-up and R14; a hardware change is proposed but not approved (register C11, gate-voltage table there; **a blocker for motor operation**).
  Skipped when the motor is confirmed (the actuator init drives the pin LOW).
- **Restarts.** A power-on reset or an RTC-watchdog system reset restores the reset state above. A restart through
  ESP-IDF v5.3.2 `esp_restart_noos()` (panic, task-watchdog panic, and the brownout-detector interrupt) is a CPU reset
  that does not reset LEDC or the GPIO matrix (verified in the IDF source): in a motor-confirmed build the PWM can persist until
  `alertOutputInit()` runs again if the crash happened while the motor was on (C11; bench check in P4-M). In the
  default build the pin keeps the pull-down set here. The firmware cannot act before `setup()`.
- **UART side effects.** GPIO20/21 are UART0 RX/TX; the sketch's `Serial` is the native USB CDC port, so releasing
  the UART0 pins after boot does not affect the console or flashing (USB). ROM and bootloader output on GPIO21 still
  occurs before `setup()` (LED flicker if the LED is fitted).
- **GPIO21 (status LED).** After the boot log the UART TX pin idles HIGH and would keep the LED lit. When the LED is
  not confirmed, the pin is released to a high-impedance input without pulls.

## 2. Switched wrist EDA (`eda_excitation.h`)

Unchanged invariants (the resistor placement does not affect them): idle = all EXC/RET pins high-impedance, latches
LOW; at most one channel; break-before-make; RET driven LOW before EXC HIGH, never the reverse; nothing driven without
`permitted` (compile-time confirmation AND runtime power interlock) and without a latched fault; read-back after
driving, mismatch or GPIO error latches a fault until reset; conversions count only if they started ≥ 30 ms after
the current excitation state began and the generation did not change.

Wrist excitation is continuous while permitted. **Finger EDA is disabled:** the excitation module never receives the
finger pins (`edx_pins f = { -1, -1 }`), whatever `AURALIS_P4_FINGER_EDA_CONFIRMED` says; the finger channel is never
a model input. The timing model shows why acquisition stays disabled (§4).

The firmware cannot de-energise the electrodes if the MCU hangs (the task watchdog resets the chip), cannot control
pins during reset, boot or flashing, and cannot protect a damaged pin. The series resistors limit the current on
their own: 3.3 V / 430 kΩ = 7.67 µA maximum (calculation, not a measurement). Electrode excitation is not enabled in any default
build and is not authorised for person-connected use.

## 3. Conductance conversion (`eda_frontend.h`)

Two topologies, one output unit (µS of skin conductance, the model's training unit):

- **`EDA_TOPOLOGY_FIXED_DIVIDER`** (DevKit, generic XIAO): G = (Vs − V0)/(330 k·V0) − zero_us. Bit-identical to the
  previous arithmetic (host test over 2000 random frames).
- **`EDA_TOPOLOGY_SERIES_SENSE`** (P4): the node current V/R_sense flows through R_exc and the skin:

  ```
  R_skin = R_sense · (V_ref − V_node) / V_node − R_exc        G_uS = 1e6 / R_skin
  R_sense = R4 = 330 kΩ (node to RET)     R_exc = R3 = 100 kΩ (EXC to E1)     V_ref = AIN3
  ```

  Derived independently; agrees with the manual. Computed in double from the integer frame sum.

Node voltage at 3.3 V (independent derivation; manual bench table to 1 mV):

| Load | Node V | ADS1115 code | Firmware result |
|---|---|---|---|
| short | 2.5326 | 20260 | `shorted` (no value) |
| 100 kΩ | 2.0547 | 16438 | 10.0 µS |
| 220 kΩ | 1.6754 | 13403 | 4.55 µS |
| 470 kΩ | 1.2100 | 9680 | 2.13 µS |
| 1 MΩ | 0.7615 | 6092 | 1.00 µS |
| 2.2 MΩ | 0.4141 | 3313 | 0.455 µS |
| 4.7 MΩ | 0.2123 | 1698 | 0.213 µS |
| > 20 MΩ | < 0.053 | | `no_contact` (< 0.05 µS) |
| open | 0 | 0 | `no_contact` |

Invalid results are flagged, never clamped: node ≤ 0 V after the offset → `no_contact`; computed R_skin ≤ 0 (node
above the short level, 2.533 V) → `shorted`; node ≥ V_ref or a non-finite value → `out_of_range`; reference
outside 3.0–3.6 V or missing in this frame → `no_supply`; conductance < 0.05 µS → `no_contact`; > 100 µS (below
10 kΩ) → `shorted`; fewer than 19 node conversions → `few_conversions`; a rail code → `adc_rail`; an unusable
configuration (resistors, topology, offset, reference window) → `config`. `eda_sample` now also carries the frame's
`node_v` and `ref_v` (diagnostics only).

**Zero step (P4).** With the electrodes open the firmware averages the node voltage (RET level + ADC offset, ~0 V)
over 3 s, accepts it only if |V| ≤ 2 mV, subtracts it from the node voltage, and otherwise repeats the zero step — at
most 3 times in a row. After the third consecutive rejection the excitation is released (all electrode pins
high-impedance) and the device stays in `startup` until an explicit `z`; it never retries indefinitely with the
electrodes excited. The 2 mV limit equals an apparent 0.0018 µS (a ~544 MΩ leakage path), 27× below the contact limit
(register C03).
The DevKit zero step (in µS) is unchanged.

**Assumptions** (each with a bench procedure): V_ref = EXC high level (AIN3 on the same 3V3 net); RET at 0 V (residual
removed by the zero step); R_sense and R_exc at their **effective** values; node settled. Host sensitivities (INFO
lines of `perfboard_tests conversion`, relative error of R):

| Load | 1 % R3/R4 worst | ADC shunt 6 / 10 / 22 MΩ | 1 LSB | EXC 1 mV low | EXC 10 mV below V_ref | RET 1 mV high |
|---|---|---|---|---|---|---|
| 100 kΩ | 3.03 % | +11.0 / +6.6 / +3.0 % | 0.032 % | +0.16 % | +1.61 % | −0.10 % |
| 470 kΩ | 1.44 % | +6.7 / +4.0 / +1.8 % | 0.020 % | +0.06 % | +0.58 % | −0.10 % |
| 1 MΩ | 1.21 % | — / +3.6 / — | 0.023 % | — | +0.44 % | −0.14 % |
| 4.7 MΩ | 1.05 % | +5.6 / +3.4 / +1.5 % | 0.064 % | +0.03 % | +0.33 % | −0.48 % |

Independent cross-check (exact KCL model written separately from the firmware and the C tests, this review): every
value above reproduced to the stated precision. "EXC 10 mV below V_ref" is the mismatch between the AIN3 reading and
the actual EXC high level (a measured V_ref that is 10 mV high gives the same error); a common change of both is
ratiometric and cancels. Near the limits: node codes 20000–20259 (just below the 2.533 V short level, code 20260)
give 179–32,000 µS and are flagged `shorted` (> 100 µS); node codes 1–50 give 0.0001–0.006 µS and are flagged
`no_contact` (< 0.05 µS). Mathematical, synthetic and physical accuracy stay separate (table below).

The ADS1115 input loading cannot be removed by the zero step on this topology (the open node is ~0 V either way). Until a
known-resistor calibration provides effective values, nominal 330 k / 100 k are used and the absolute µS carry a
systematic error of several percent (correction register C04). Resolution per LSB of the frame mean: 0.0004 µS at
2 µS, 0.003 µS at 10 µS, 0.06 µS at 50 µS, 0.22 µS at 100 µS.

**Settling.** First-order model (node C to (R_exc + R_skin) ∥ R_sense), 0 V to 0.5 LSB: worst 25.4 ms at 10 nF,
30.5 ms at 12 nF (+20 %). The provisional 30 ms is kept; it is marginal at +20 % capacitance and does not model the
electrode interface (bench check P4-E3).

**Evidence categories (kept separate):**

| Category | What | Result |
|---|---|---|
| Mathematical accuracy | exact inverse, round trip 10 kΩ–20 MΩ, monotonicity, Python exact fractions vs the manual table | exact (≤ 1e-10 relative); manual table within 0.5 mV |
| Quantised synthetic | ideal-part frames, 25 conversions; 2-LSB noise 50 kΩ–10 MΩ | ≤ 0.016 % (tolerance 0.1 %, set before the run); ≤ 0.082 % with noise (tolerance 0.3 %) |
| Physical accuracy | resistor fixtures on the assembled board | **NOT RUN** |

The 0.1 % tolerance follows from the quantisation bound: 0.5 LSB moves R by at most 0.032 % over 100 kΩ–4.7 MΩ,
so 0.1 % leaves a 3× margin and still fails any formula or placement error (the superseded equation is off by
9–100 %).

Two-topology replay (900 s synthetic, 3 min synthetic stress segment, identical 2-LSB noise; DevKit with ADC
loading and zero, series-sense ideal network): per-sample difference ≤ 0.0014 µS (0.052 % of G); decisions and scr_count_rel
equal in 109/109 windows valid in both. Synthetic evidence only.

The P4 manual's Stage 5 table and results sheet (p. 28, 31) agree with the table above to 1 mV. One manual statement
is ambiguous (register P4-04: "A0 ≈ 2.54 V" with a 1 MΩ fixture means a shorted fixture or the old guide order; a
pure R3/R4 swap reads ≈ 0.23 V).

## 4. Acquisition timing budget

Host model (`perfboard_tests schedule`) of the sketch's ADS1115 loop with the production excitation, frame and tick
functions and ASSUMED costs (9 ms per conversion at 128 SPS, full MAX30100 FIFO burst, IMU read, battery burst, a
25 ms placeholder per window computation; not measured on the C3):

| Case | Node conversions per frame (min, steady) | Frames valid |
|---|---|---|
| Typical costs | 24 | 474 / 474 |
| Worst-case costs | 21 | 474 / 474 |
| Finger slot every 4 s (not enabled) | 15 | 445 / 474 |

The motion driver adds one 1-byte ACCEL_CONFIG read per 50 Hz motion sample and a 5-register verification once per
second (I²C at 400 kHz: ~0.1 ms and ~0.5 ms, estimates); this is inside the margin of the worst-case row and was not
re-modelled.

## 5. Power interlock (`power_safety.h`) and USB detection

Unchanged logic: monitoring, excitation and the actuator are permitted only in confirmed battery-only operation
(`usb_present`, `usb_unknown`, `usb_settling` 2 s, `battery_unknown`, `battery_low` < 3.40 V filtered, release
≥ 3.50 V held 10 s). Firmware inhibition is not electrical isolation; the cell's PCM is the only electrical protection
layer.

**USB_DET divider (register P4-01).** R10/R11 = 200 k / 330 k (was 68 k / 100 k). The ESP32-C3 datasheet gives
an IO input range of −0.3 V … **VDD + 0.3 V** (VIH 0.75 × VDD, VIL 0.25 × VDD; DC table at 3.3 V and 25 °C) with
recommended VDD 3.0–3.6 V. Its 3.6 V absolute maximum is a power-pin rating; **no IO absolute maximum or injection
limit is published**, so staying below 3.6 V proves nothing about the input.

| Case | GPIO8 level | Against the limits |
|---|---|---|
| 5.00 V nominal | 3.113 V | HIGH, 0.64 V above VIH at VDD 3.3 V |
| 5.25 V, worst-case resistors | 3.391 V | below VDD + 0.3 V at VDD 3.3 V (0.209 V) and 3.6 V; **0.091 V above it at VDD 3.0 V** |
| 4.75 V, worst-case resistors, 50 nA leakage | 2.838 V | HIGH over the whole VDD range |
| lowest VBUS guaranteeing HIGH | 3.77 / 4.14 / 4.52 V | at VDD 3.0 / 3.3 / 3.6 V |
| battery only, VBUS node at 0 V | ≤ 6.5 mV | LOW (a VBUS node back-fed above ~1.16 V would be undefined) |
| partial power (VBUS present, 3V3 ramping or collapsed) | up to 3.391 V above VDD | current ≤ 27.6 µA (limited by R10); not rated by the datasheet |
| R10 / R11 swapped | 1.887 V | **undefined** (the manual's Stage 6 check) |
| ~45 kΩ internal pull-down enabled | 0.826 V | **at VIL: USB may read absent** |
| ~45 kΩ internal pull-up enabled, battery only | 2.424 V | **below VIH: undefined** |

GPIO8 is a strapping pin with no internal pull at reset: the divider alone sets it (0 V on battery, ≈ 3.1 V on USB);
SPI boot accepts either, and USB flashing gets the HIGH level download boot needs. The source impedance rose from
40.5 kΩ to 124.5 kΩ, so the divider is now weaker than the internal pulls: GPIO8 is configured `INPUT` with **no
internal pull**, and a static test fails if any line naming `AURALIS_PIN_USB_DET` selects a pull, places the pin in a
`gpio_config` mask, or drives it. The manual's "digital input only: firmware unchanged" (p. 2) holds under that
condition (P4-08). A toggling input is handled fail-safe (HIGH inhibits at once; absence needs 2 s of LOW), but a
steady low VBUS below the guaranteed limit can read LOW; the USB-host check (USB Serial/JTAG SOF) remains the second
presence source and does not see a charger-only supply. **The electrical margin of this input is not proven**: it
depends on the measured 3V3 rail, VBUS back-feed and plug-in behaviour (P4-P1, NOT RUN). Firmware inhibition is not
isolation; no electrode may touch a person while any cable is attached.

**Charging (register P4-03): blocker.** The XIAO charges at a fixed ~380 mA; the manual expects a 250–350 mAh cell
despite a 550 mAh label, i.e. up to 1.5C. The firmware cannot limit the charge current. **Charging of an unverified
cell is not authorised** by this work; it requires the hardware owner to establish the real capacity or fit a cell
rated for the current.

## 6. Vibration motor (fail-closed PWM backend)

Unchanged: LEDC channel 0 / timer 0, 10-bit; frequency and duty only from values the hardware owner enters in
`board_config.h` (no defaults; none entered). 1000 Hz / 650 ‰ are compile-only test values, **not approved**; their
manifests say `compile_only_override` and "NOT authorised for motor operation" (§8a). The P4 manual's bench sketches S5/S6 use
20 kHz, an 8-bit duty and a boot buzz ("one buzz", p. 29, 31); none of this is adopted (register C13, C14, P4-07).
Motor operation remains blocked by C11.

## 7. Status LED and event button

Unchanged behaviour once confirmed: LED priority power inhibit → fault → reliability state; button debounced,
queued, generic press/release events with no command semantics, stuck detection. Unconfirmed: the LED pin is released
(§1); the button pin is not touched (the XIAO BOOT pull-up sets its level).

## 7a. Motion sensor (`motion_sensor.h`, new)

The P4 manual fits a GY-521 module "sold as MPU6050" that may carry an MPU6500 (WHO_AM_I 0x70) or an MPU6050 (0x68)
(p. 3 U12, p. 4, p. 28, p. 31). The previous `mpuInit()` wrote three registers and trusted the sensor without
reading anything back. The new driver (plain C99, host-tested against a simulated register-level device):

| Rule | Behaviour |
|---|---|
| identity first | only 0x70 (MPU6500) and 0x68 (MPU6050) are configured; any other value is `unsupported` and never written to; 0x00 / 0xFF / NACK is `absent` |
| device-specific configuration | reset, wake (the MPU6050 resets into SLEEP), CONFIG = DLPF 4, ACCEL_CONFIG = ±4 g; ACCEL_CONFIG2 only on the MPU6500; every write read back before `ready` |
| per sample | ACCEL_CONFIG re-read after every sample: a silent reset to ±2 g discards the sample instead of doubling the magnitude |
| periodic verification | identity, wake state and configuration every 1 s; a changed model is `lost` until reboot |
| frozen output | 50 identical raw samples fault the sensor (up to 49 reach the pipeline first: < 1 s, register P4-05) |
| read errors | 25 consecutive failed reads fault; isolated errors only drop the sample |
| recovery | only for a sensor configured at boot; non-blocking; every 5 s; at most 10 attempts, then `lost` |
| pipeline | only validated samples reach `ip_push_motion`; without samples motion is reported unknown (never "still") |

Motion feeds only the calibration motion check; it is **not** a model input, so the model output is unchanged for
the same motion values. `imu_read_errors` counts read errors, rejected samples and faults (never gating).

## 8. Telemetry and BLE

- device_status v1 (additive, backward compatible): `hardware.board` adds `xiao_esp32c3_p4`,
  `hardware.hw_revision` adds `perfboard_p4`. Earlier values stay valid so that historical records still validate;
  current firmware never reports them.
- BLE protocol **1.2** (layouts unchanged): board and hw_revision code 4 added; codes 2 and 3 kept for decoding
  historical records and never reused. A 1.1 client rejects code 4 with a clear protocol error; the 1.2 reference
  client (`auralis-ble-reference-client` 1.2.0) decodes all codes. Golden vectors regenerated; the 1.1 set is kept
  byte-exact as `firmware/esp32/verification/ble_protocol_vectors_v1_1_historical.json` (the 1.0 set as before).
- Backend gateway: knows minors 1.0–1.2; P4 (code 4) is admitted only under 1.2; Rev C (code 2) and P1 (code 3) are
  refused in every minor with the existing `retired_hardware_profile` finding. Details:
  [ble-session-compatibility.md](ble-session-compatibility.md). BLE device identity is **not** cryptographically
  authenticated (unchanged; ADR-B11 conditions stand).

## 8a. Builds (compile only; not flashed)

`firmware_build.py`, arduino-cli 1.6.0, esp32 core 3.1.3, riscv32-esp-elf-gcc / xtensa-esp-elf-gcc 13.2.0
(esp-13.2.0_20240530), `--clean` (no cached build), source digest `465d1011` (full SHA-256
`465d1011df3761027277c2a9e7d2cd28fb70a810fdbf849d37664ab70bc6170e` in each manifest), firmware 0.6.0. Application
partition 1,310,720 B. 0 warnings in every build (project and third-party). "Drive" = the manifest's
`firmware_may_drive` (compile-time configuration only). Builds ran one at a time (no parallel builds). Each build
of the tool produces the normal and the diagnostic image unless a mode is given.

| build (board · mode · BLE · confirmations) | result | flash B | static RAM B | headroom B | drive |
|---|---|---|---|---|---|
| P4 · normal · off · default (all P4 flags 0) | ok | 339,016 | 56,960 | 971,704 | no |
| P4 · diagnostic · off · default | ok | 405,086 | 106,616 | 905,634 | no |
| P4 · normal · on · default | ok | 1,147,132 | 87,524 | 163,588 | no |
| P4 · diagnostic · on · default | ok | 1,206,888 | 137,172 | 103,832 | no |
| P4 · normal · off · all flags, motor 1 kHz / 650 ‰ (compile only) | ok | 359,766 | 57,344 | 950,954 | yes |
| P4 · diagnostic · off · all flags (compile only) | ok | 418,898 | 106,848 | 891,822 | no |
| P4 · normal · on · all flags (compile only) | ok | 1,166,324 | 87,892 | 144,396 | yes |
| P4 · diagnostic · on · all flags (compile only) | ok | 1,219,016 | 137,388 | 91,704 | no |
| P4 · diagnostic · off · WIRING + EXCITATION + BENCH (compile only) | ok | 406,198 | 106,616 | 904,522 | no |
| generic XIAO · normal / diagnostic · off | ok | 335,614 / 401,620 | 56,864 / 106,528 | 975,106 / 909,100 | no |
| generic XIAO · normal / diagnostic · on | ok | 1,143,798 / 1,203,432 | 87,428 / 137,084 | 166,922 / 107,288 | no |
| DevKit · normal / diagnostic · off | ok | 345,396 / 400,100 | 65,256 / 115,088 | 965,324 / 910,620 | no |
| DevKit · normal · on | ok | 1,231,252 | 88,348 | 79,468 | no |
| DevKit · diagnostic · on | **refused as designed**: `#error` in `ble_transport_esp32.h` (static DRAM) | | | | |
| `--board xiao_esp32c3_p1` | **refused as designed**: migration message, exit 2 | | | | |
| `--board xiao_esp32c3_revc` | **refused as designed**: migration message, exit 2 | | | | |

"Drive yes" appears only for the compile-only all-confirmed normal builds (motor values are compile-only test values,
**not approved**; motor operation is blocked by C11); no default build may drive the motor, and no diagnostic build
ever does. Against the P1-era builds (digest `6be4d71b`) every profile grows by the shared motion driver (and the
1.2 identity tables): +1,500 to +2,106 B flash (P4 vs P1: +2,090 normal, +1,894 diagnostic, +2,106 normal with BLE;
generic XIAO +2,090 / +1,896; DevKit +1,700 / +1,500) and +80 B static RAM in every build without BLE.

**Manifest labels.** Every manifest states its configuration class. `repository_configuration` (no `--define`):
`board_config.h` as found; any confirmation entered there is the hardware owner's, and the manifest says that its
physical verification and authorisation are **not established by this tool**. `compile_only_override` (any
`--define`, including all override rows above): a compile check only, "NOT physically verified, NOT approved and NOT
authorised for hardware operation; never flash this build to operate a board". The motor values carry their source
(`compile_only_override` or `board_config.h`), "not measured", `physical_verification: not performed` and the same
authorisation statement; no manifest calls any value approved. The labels changed in the closure review; the build
tool is outside the source digest, and the rebuilt P4 images were byte-identical to the earlier ones (test record §9).

Reproducibility: two `--clean` builds of each XIAO configuration (generic XIAO and P4, BLE off and on, normal and
diagnostic) at digest `465d1011`, run one after the other into the same output folder, gave byte-identical `.bin`
and `.elf` files (SHA-256; same machine, checkout path and HEAD). Hashes:
[perfboard-p4-reconciliation-test-record.md](test-evidence/perfboard-p4-reconciliation-test-record.md).

## 9. Evidence labels

| Item | Evidence | Label |
|---|---|---|
| Excitation invariants, conversion, timing, interlock, LED, button, two-topology replay | `perfboard_tests.c`, `reliability_tests.c` (P4 fixtures) | host test, synthetic |
| USB_DET divider levels and pull/drive rules | `P4UsbDetectDivider` (exact fractions; static source checks) | calculation, static |
| Motion driver (identity, configuration, read-back, reset, sleep, frozen output, errors, recovery) | `test/motion_tests.c` (57 checks), `MotionSensorHostGroups`, `MotionStaticSafety` | host test, simulated device |
| PWM backend fail-closed | `actuator_glue_host.cpp` | host test, faked IDF |
| Flag guards, retired Rev C and P1 profiles, identity, safe-state order, finger pins | `test_perfboard_hardware.py` | compile-time / static |
| BLE identity, vectors, backward decoding | `ble_tests.c`, `test_ble_communication.py`, backend `test_wire_writers.py`, `test_ble_compatibility.py` | host test |
| Mutation sensitivity | `tests/embedded_mutation_check.py` (180 mutants), backend `tools/mutation_check.py` (49) | host tests |
| P4 normal / diagnostic / BLE builds | arduino-cli 1.6.0, esp32 core 3.1.3 | compile only |
| Wiring, resistor values, USB_DET levels, WHO_AM_I of the fitted module, node voltages, settling, reset/boot pin levels, gate voltage, battery divider, charge current, electrode current, motor current, LED, button | — | **NOT RUN** |

Synthetic and compile-time results are never reported as validation on the board, on skin or on physiology. No
person-connected USB-powered testing. No participant testing before IEC approval. No IEC approval or medical-device
electrical compliance is claimed.

## 10. Needed from the hardware owner

1. Pin map continuity against the assembled P4 board (sets `AURALIS_P4_WIRING_CONFIRMED`).
2. R10 and R11 measured before fitting; the 3V3 rail on USB and on battery; GPIO8 with USB connected, disconnected,
   a charger-only supply and VBUS 4.4 V; the VBUS node on battery (back-feed); GPIO8 against 3V3 while plugging and
   unplugging USB (P4-01; a swap reads ≈ 1.9 V). A decision on whether the input margin is acceptable.
3. WHO_AM_I of the fitted motion module; flat / flipped / 90° accelerometer readings (P4-02).
4. Real cell capacity, or a cell rated for ≥ 380 mA charge, before any charging (**P4-03, blocker**).
5. GPIO20 gate voltage during power-on, reset, boot, flashing and a forced panic; decision on the proposed R14 /
   gate-pin change (**C11, blocker for motor operation**).
6. R3/R4 (and R5/R6) measured, R3 on the EXC side and R4 on the RET side; known-resistor sweep 100 kΩ–4.7 MΩ, short
   and open, on battery (effective R_sense / R_exc, ADC loading); open-electrode node voltage; AIN3 vs 3V3 vs EXC
   high level under excitation; node step response with 2.2 MΩ and 4.7 MΩ fixtures.
7. I²C levels and rise time with the MAX30100 flying lead fitted (P4-06).
8. GPIO2 / GPIO8 / GPIO9 levels at reset; boot on battery and on USB.
9. Battery divider calibration (3.3–4.2 V), PCM presence.
10. Electrode short-circuit current through a µA meter (resistor fixtures only).
11. Next manual revision: metadata title (P4-09) and the Stage 5 wording (P4-04).
