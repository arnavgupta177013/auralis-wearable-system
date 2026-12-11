# XIAO ESP32-C3 perfboard P1: hardware abstraction and firmware integration

Status, 11 Dec 2026: **implemented and verified on the host and by compilation only.** The design source is the
*Auralis Perfboard Assembly Manual (rev P1)*, 11 Dec 2026 (33 pages; SHA-256 `23590e9f…24d4cd2e`; kept outside the
repository, unmodified). Nothing here has been checked on an assembled board. Wiring, electrical behaviour, timing
on the ESP32-C3 and every physical result are **NOT RUN**. Monitoring stays stress detection (WESAD TSST); nothing
here supports a panic or anxiety claim, and nothing here is clinical or regulatory evidence.

Every disagreement between the manual, the earlier firmware and the project's safety rules is tracked in
[perfboard-p1-assembly-manual-correction-register.md](perfboard-p1-assembly-manual-correction-register.md).
Bench procedures: [hardware validation guide, section "Perfboard P1"](../setup-guides/esp32-hardware-validation-guide.md).

This document supersedes [perfboard-rev-c-hardware-integration.md](perfboard-rev-c-hardware-integration.md), whose
EDA topology assumption does not match the documented P1 design topology (assembly manual schematic; physical
confirmation on the assembled board is NOT RUN).

## 0. Hardware lineage

| Generation | Board | Firmware profile | Status |
|---|---|---|---|
| Breadboard v0.3 | ESP32 DevKit (WROOM-32E), fixed 330 kΩ divider, LED on GPIO25 | `esp32_devkit` | legacy, unchanged |
| Generic XIAO | XIAO ESP32-C3, compile-test pins, no actuator | `xiao_esp32c3` | compile profile, unchanged |
| **Perfboard P1** | XIAO ESP32-C3 perfboard per the P1 manual | **`xiao_esp32c3_p1`** (`AURALIS_HW_P1=1`) | **current** |
| Custom PCB "Rev C" | ESP32-C3 PCB planned from January 2027 | none | **not implemented** |

The earlier provisional "Rev C perfboard" profile (`AURALIS_HW_REVC`, `xiao_esp32c3_revc`, `rev_c`; pin map of
2026-12-07) is **retired**. Any `AURALIS_HW_REVC` / `AURALIS_REVC_*` definition is a compile error with a migration
message, and `firmware_build.py --board xiao_esp32c3_revc` is refused. There is no alias: confirmation flags of the
retired profile do not carry over, because they were given for a board description that turned out to be wrong.
Historical builds and evidence remain reproducible from commit `54f14a0`. Firmware version: 0.5.0.

The frozen Model D is unchanged: hr_mean, eda_slope_rel and scr_count_rel; float32; 30 s windows; 5 s stride; 64 Hz
PPG; 4 Hz wrist EDA; personal-baseline calibration; the same threshold; 4-of-5 smoothing (protected files compared by
SHA-256 before and after this change).

## 1. Board profile and confirmation flags

`board_config.h`, selected with `AURALIS_HW_P1=1` on `ARDUINO_XIAO_ESP32C3` (build tool: `--board xiao_esp32c3_p1`).

| Function | GPIO (XIAO pad) | Circuit (manual) | Effective in the default build |
|---|---|---|---|
| I²C SDA / SCL | 6 (D4) / 7 (D5) | 2.2 kΩ to 3V3; ADS1115 0x48, MAX30100 0x57, MPU6500 0x68 | 6 / 7 (bus) |
| Battery sense | 2 (D0), **strapping** | VBAT_SW – 200 k – GPIO2 – 200 k ∥ 100 nF – GND | -1 |
| Wrist EDA EXC / RET | 3 (D1) / 4 (D2) | EXC – R3 100 k – E1 ~ skin ~ E2 = node – R4 330 k – RET | -1 |
| Finger EDA EXC / RET | 5 (D3) / 10 (D10) | same network, R5/R6, node AIN2 | -1 (never excited) |
| Status LED | 21 (D6), UART0 TX | 330 Ω + LED | -1; pin released to high-Z |
| Motor gate | 20 (D7), UART0 RX | R13 100 Ω, R14 100 k to GND, 2N7000, 1N4148, 100 nF | -1; pull-down enabled |
| USB detect | 8 (D8), **strapping** | 5 V – 68 k – GPIO8 – 100 k – GND | -1 |
| Event button | 9 (D9), **BOOT strapping** | to GND; XIAO BOOT pull-up | -1 |

ADS1115 (ADDR to GND, 0x48, ±4.096 V, 128 SPS): AIN0 wrist node, AIN1 NTC (10 k / 10 k, B 3950 provisional), AIN2
finger node (not acquired), AIN3 wired to 3V3 (ratiometric reference).

Confirmation flags (all default 0; set only by the hardware owner after the named bench check on this board):
`AURALIS_P1_WIRING_CONFIRMED`, `_EDA_EXCITATION_CONFIRMED`, `_FINGER_EDA_CONFIRMED` (status only: finger pins stay
high-impedance), `_POWER_SENSE_CONFIRMED`, `_STATUS_LED_CONFIRMED`, `_MOTOR_CONFIRMED`, `_MOTOR_PWM_HZ` and
`_MOTOR_DUTY_PERMILLE` (no defaults), `_BENCH_EXCITATION` (diagnostic resistor fixtures only).

Compile errors (tested in `test_perfboard_hardware.py::BoardConfigGuards`): any retired `AURALIS_REVC_*` /
`AURALIS_HW_REVC` definition; a P1 flag without the P1 profile; P1 on the DevKit; generic XIAO flags with P1; any
function flag before WIRING; FINGER without EXCITATION; EXCITATION without POWER_SENSE unless BENCH; BENCH outside a
diagnostic build or without EXCITATION; MOTOR without POWER_SENSE; motor frequency outside 100–40000 Hz or duty
outside 1–1000 ‰. Static assertions: every pin on the XIAO header, pins distinct, no driven pin on a strapping pin or
GPIO21, strapping pins used only for the inputs the manual assigns to them (USB_DET, battery sense, button), the actuator (if any) is the motor pin.

`AURALIS_ACTUATOR_ENABLED` holds only with the motor flag; the sketch additionally holds the output LOW in every
diagnostic build.

### Safe-state initialisation (`p1SafeStateInit`)

Called directly after `alertOutputInit()` in `setup()` of every P1 build. It never enables an output driver.

- **GPIO20 (motor gate).** After reset the pin is U0RXD with the ~45 kΩ internal pull-up enabled. With R14 = 100 kΩ the
  gate sits near 2.27 V, inside the 2N7000 threshold range: the motor can conduct partially. The firmware removes
  the pull-up and enables the pull-down. **Firmware-controlled interval:** from the start of `setup()` onward.
  **Not firmware-controlled:** reset to `setup()` (ROM, bootloader, application start-up) — the gate then follows the
  reset pull-up and R14; a hardware change is proposed but not approved (register C11, gate-voltage table there).
  Skipped when the motor is confirmed (the actuator init drives the pin LOW).
- **Restarts.** A power-on reset or an RTC-watchdog system reset restores the reset state above. A restart through
  ESP-IDF v5.3.2 `esp_restart_noos()` (panic, task-watchdog panic, and the brownout-detector interrupt) is a CPU reset
  that does not reset LEDC or the GPIO matrix (verified in the IDF source): in a motor-confirmed build the PWM can persist until
  `alertOutputInit()` runs again if the crash happened while the motor was on (C11; bench check in P1-M). In the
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
finger pins (`edx_pins f = { -1, -1 }`), whatever `AURALIS_P1_FINGER_EDA_CONFIRMED` says; the finger channel is never
a model input. The timing model shows why acquisition stays disabled (§4).

The firmware cannot de-energise the electrodes if the MCU hangs (the task watchdog resets the chip), cannot control
pins during reset, boot or flashing, and cannot protect a damaged pin. The series resistors limit the current on
their own: 3.3 V / 430 kΩ = 7.67 µA maximum (calculation, not a measurement).

## 3. Conductance conversion (`eda_frontend.h`)

Two topologies, one output unit (µS of skin conductance, the model's training unit):

- **`EDA_TOPOLOGY_FIXED_DIVIDER`** (DevKit, generic XIAO): G = (Vs − V0)/(330 k·V0) − zero_us. Bit-identical to the
  previous arithmetic (host test over 2000 random frames).
- **`EDA_TOPOLOGY_SERIES_SENSE`** (P1): the node current V/R_sense flows through R_exc and the skin:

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

**Zero step (P1).** With the electrodes open the firmware averages the node voltage (RET level + ADC offset, ~0 V)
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

The ADS1115 input loading cannot be removed by the zero step on P1 (the open node is ~0 V either way). Until a
known-resistor calibration provides effective values, nominal 330 k / 100 k are used and the absolute µS carry a
systematic error of several percent (correction register C04). Resolution per LSB of the frame mean: 0.0004 µS at
2 µS, 0.003 µS at 10 µS, 0.06 µS at 50 µS, 0.22 µS at 100 µS.

**Settling.** First-order model (node C to (R_exc + R_skin) ∥ R_sense), 0 V to 0.5 LSB: worst 25.4 ms at 10 nF,
30.5 ms at 12 nF (+20 %). The provisional 30 ms is kept; it is marginal at +20 % capacitance and does not model the
electrode interface (bench check P1-E3).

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
loading and zero, P1 ideal network): per-sample difference ≤ 0.0014 µS (0.052 % of G); decisions and scr_count_rel
equal in 109/109 windows valid in both. Synthetic evidence only.

## 4. Acquisition timing budget

Host model (`perfboard_tests schedule`) of the sketch's ADS1115 loop with the production excitation, frame and tick
functions and ASSUMED costs (9 ms per conversion at 128 SPS, full MAX30100 FIFO burst, IMU read, battery burst, a
25 ms placeholder per window computation; not measured on the C3):

| Case | Node conversions per frame (min, steady) | Frames valid |
|---|---|---|
| Typical costs | 24 | 474 / 474 |
| Worst-case costs | 21 | 474 / 474 |
| Finger slot every 4 s (not enabled) | 15 | 445 / 474 |

## 5. Power interlock (`power_safety.h`)

Unchanged logic. Monitoring, excitation and the actuator are permitted only in confirmed battery-only operation:
reasons `not_sensed`, `usb_present`, `usb_unknown`, `usb_settling` (2 s), `battery_unknown`, `battery_low`
(< 3.40 V filtered; release ≥ 3.50 V held 10 s). Entry: excitation idle, `POWER_HOLD`, pipeline restart and
calibration discarded, `STARTUP` with fault `power_interlock`, alert inhibit bit 9, actuator off in the same pass.
Release: new zero step, warm-up and fresh calibration. Firmware inhibition is not electrical isolation; the cell's
PCM is the only electrical protection layer on P1.

Open hardware questions (register C15, C17, C18): GPIO2 at VBAT/2 (1.70–2.10 V) is between VIL and VIH at reset;
USB_DET has 0.5 V margin above VIH at 5.0 V; a charger-only supply is not seen by the USB-host check; the divider
and charge current are uncalibrated.

## 6. Vibration motor (fail-closed PWM backend)

Unchanged: LEDC channel 0 / timer 0, 10-bit; frequency and duty only from approved `board_config.h` values (no
defaults; 1000 Hz / 650 ‰ are compile-only test values, not approved; the 20 kHz of the manual's bench sketches is
not adopted); on/off by GPIO-matrix routing; init parks the pin LOW before setting the duty; any error latches the
actuator fault. The actuator is commanded only by the alert manager. The manual's boot buzz, low-battery buzz and
"one buzz" expectation are **not** implemented (register C14). Driver: 2N7000 at 3.3 V gate drive is marginal
(register C12).

## 7. Status LED and event button

Unchanged behaviour once confirmed: LED priority power inhibit → fault → reliability state; button debounced,
queued, generic press/release events with no command semantics, stuck detection. Unconfirmed: the LED pin is released
(§1); the button pin is not touched (the XIAO BOOT pull-up sets its level).

## 8. Telemetry and BLE

- device_status v1 (additive, backward compatible): `hardware.board` adds `xiao_esp32c3_p1`, `hardware.hw_revision`
  adds `perfboard_p1`. The earlier values stay valid so that existing records still validate; current firmware
  never reports them. `eda.topology` stays `switched` (the conversion is identified by the hardware revision).
- BLE protocol **1.1** (layouts unchanged): board and hw_revision code 3 added; code 2 kept for decoding 1.0
  records and never reused. A 1.0 client rejects code 3 with a clear protocol error (it raises on unknown codes);
  the 1.1 reference client decodes both. Golden vectors regenerated; the 1.0 set is kept byte-exact as
  `firmware/esp32/verification/ble_protocol_vectors_v1_0_historical.json` and decoded by the tests.
- Diagnostic records: `eda_frame_stats` and `eda_zero` add `node_offset_v` (and `eda_conversion`);
  `eda_resistor_step` reports the series-sense conductance directly (`r_lower_ohm_configured` replaced by
  `r_exc_ohm_configured` and `node_offset_v`).

## 8a. Builds (compile only; not flashed)

`firmware_build.py`, arduino-cli 1.6.0, esp32 core 3.1.3, riscv32-esp-elf-gcc / xtensa-esp-elf-gcc 13.2.0
(esp-13.2.0_20240530), `--clean` (no cached build), source digest `6be4d71b` (full SHA-256 in each manifest),
firmware 0.5.0. Application partition 1,310,720 B. 0 warnings in every build (project and third-party). "Drive" =
the manifest's `firmware_may_drive` (compile-time configuration only). Builds ran one at a time (no parallel builds).

| build (board · mode · BLE · confirmations) | result | flash B | static RAM B | headroom B | drive |
|---|---|---|---|---|---|
| P1 · normal · off · default (all P1 flags 0) | ok | 336,926 | 56,880 | 973,794 | no |
| P1 · diagnostic · off · default | ok | 403,192 | 106,536 | 907,528 | no |
| P1 · normal · on · default | ok | 1,145,026 | 87,444 | 165,694 | no |
| P1 · diagnostic · on · default | ok | 1,204,964 | 137,092 | 105,756 | no |
| P1 · normal · off · all flags, motor 1 kHz / 650 ‰ (compile only) | ok | 357,680 | 57,264 | 953,040 | yes |
| P1 · diagnostic · off · all flags (compile only) | ok | 417,012 | 106,768 | 893,708 | no |
| P1 · normal · on · all flags (compile only) | ok | 1,164,222 | 87,812 | 146,498 | yes |
| P1 · diagnostic · on · all flags (compile only) | ok | 1,217,092 | 137,308 | 93,628 | no |
| P1 · diagnostic · off · WIRING + EXCITATION + BENCH (compile only) | ok | 404,304 | 106,536 | 906,416 | no |
| generic XIAO · normal / diagnostic · off | ok | 333,524 / 399,724 | 56,784 / 106,448 | 977,196 / 910,996 | no |
| generic XIAO · normal / diagnostic · on | ok | 1,141,688 / 1,201,508 | 87,348 / 137,004 | 169,032 / 109,212 | no |
| DevKit · normal / diagnostic · off | ok | 343,696 / 398,600 | 65,176 / 115,008 | 967,024 / 912,120 | no |
| DevKit · normal · on | ok | 1,229,436 | 88,268 | 81,284 | no |
| DevKit · diagnostic · on | **refused as designed**: `#error` in `ble_transport_esp32.h` (static DRAM) | | | | |
| `--board xiao_esp32c3_revc` | **refused as designed**: migration message, exit 2 | | | | |

"Drive yes" appears only for the compile-only all-confirmed normal builds; no default build may drive the motor,
and no diagnostic build ever does. Against the pre-P1 builds (`0e750b6e`) the P1 builds grow by 1.64–1.74 kB flash
and 32–40 B RAM (vs the retired Rev C builds) (series-sense path in double, safe-state init, bounded zero step, diagnostic fields); DevKit and
generic XIAO by 0.86–1.29 kB flash and 24–40 B RAM (shared identity and diagnostic code; their conversion arithmetic is bit-identical).

Reproducibility: two `--clean` builds of each XIAO configuration (generic XIAO and P1, BLE off and on, normal and
diagnostic) at digest `6be4d71b`, run one after the other into the same output folder, gave byte-identical `.bin`
and `.elf` files (SHA-256; same machine, checkout path and HEAD). Hashes:
[perfboard-p1-reconciliation-test-record.md](test-evidence/perfboard-p1-reconciliation-test-record.md).

## 9. Evidence labels

| Item | Evidence | Label |
|---|---|---|
| Excitation invariants (randomised commands, injected GPIO errors, read-back) | `perfboard_tests.c excitation` | host test, synthetic |
| P1 conversion, manual fixtures, boundaries, superseded equation | `conversion`; `P1IndependentFixtures` | host test, ideal parts |
| Timing budget | `schedule` | host model, ASSUMED costs |
| Interlock, LED, button | `power`, `io`, `reliability_tests.c` | host test |
| Two-topology replay | `pipeline` | host replay, synthetic |
| PWM backend fail-closed | `actuator_glue_host.cpp` | host test, faked IDF |
| Flag guards, retired profile, identity, safe-state order, finger pins | `test_perfboard_hardware.py` | compile-time / static |
| Mutation sensitivity | `tests/embedded_mutation_check.py` | host tests |
| P1 normal / diagnostic / BLE builds | arduino-cli 1.6.0, esp32 core 3.1.3 | compile only |
| Wiring, resistor values, node voltages, ADC loading, settling, reset/boot pin levels, gate voltage, USB_DET, battery divider, electrode current, motor current, LED, button | — | **NOT RUN** |

Synthetic and compile-time results are never reported as validation on the board, on skin or on physiology. No
person-connected USB-powered testing. No participant testing before IEC approval.

## 10. Needed from the hardware owner

1. Pin map continuity against the assembled board (sets `AURALIS_P1_WIRING_CONFIRMED`).
2. R3/R4 (and R5/R6) measured; R3 on the EXC side (C11), R4 on the RET side (C13).
3. Known-resistor sweep 100 kΩ–4.7 MΩ, short and open, on battery (effective R_sense / R_exc, ADC loading).
4. Open-electrode node voltage, AIN3 vs 3V3 vs EXC high level under excitation.
5. Node step response with 2.2 MΩ and 4.7 MΩ fixtures (settling).
6. GPIO20 gate voltage during power-on, reset, boot, flashing and a forced panic with the motor on; decision on the
   proposed R14 / gate-pin change (C11; not approved).
7. 2N7000 drive at the approved duty; approved PWM frequency and duty; motor current.
8. GPIO2 / GPIO8 / GPIO9 levels at reset; boot on battery and on USB.
9. USB_DET with USB, without, charger-only and low VBUS.
10. Battery divider calibration (3.3–4.2 V), XIAO charge current vs cell capacity, PCM presence.
11. I²C levels and rise time; MAX30100 module 1.8 V rail under the 3V3 pull-ups.
12. Electrode short-circuit current through a µA meter (resistor fixtures only).
