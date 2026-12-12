# Rev C perfboard: hardware abstraction and firmware integration (PROVISIONAL) — SUPERSEDED

> **Superseded on 11 Dec 2026 — historical record only.** The board described here is the XIAO ESP32-C3 perfboard,
> now named **P1** and documented by the P1 perfboard assembly manual. Its EDA network is
> EXC – **100 kΩ** – skin – node – **330 kΩ** – RET, not the placement assumed below (§2, §3). The conversion in §3 and
> the statement that the reported equation has an inverted ratio are **wrong for the documented P1 design topology** (physical confirmation on the assembled board pending): the reported
> equation R_skin = 330 k·(V_ref − V)/V − 100 k is correct. The profile `AURALIS_HW_REVC` / `xiao_esp32c3_revc` is
> retired and refused by the build; "Rev C" now names the future custom PCB, which has no firmware profile.
> Current documents: [perfboard-p4-hardware-integration.md](perfboard-p4-hardware-integration.md) and
> [perfboard-p4-assembly-manual-correction-register.md](perfboard-p4-assembly-manual-correction-register.md) (P4, the
> only active perfboard profile; the P1 documents are in the Git history at commit `3437875`).
> The text below is unchanged from commit 54f14a0, which reproduces the firmware it describes.

Status, 2026-12-08: **implemented and verified on the host and by compilation only.** The pin map and parts come from
the Rev C pin-mapping document of 2026-12-07. Nothing here has been checked on an assembled board. Wiring, electrical
behaviour, timing on the ESP32-C3 and every physical result are **NOT RUN**. Monitoring stays stress detection
(WESAD TSST); nothing here supports a panic or anxiety claim.

Firmware: `firmware/esp32/auralis_model_d/` (board profile `xiao_esp32c3_revc`). The frozen Model D is unchanged:
hr_mean, eda_slope_rel and scr_count_rel; float32; 30 s windows; 5 s stride; 64 Hz PPG; 4 Hz wrist EDA; 4-of-5
smoothing; the same thresholds. The DevKit (breadboard v0.3) and the generic XIAO profile are unchanged in behaviour.

## 1. Board profile and confirmation flags

`board_config.h`, selected with `AURALIS_HW_REVC=1` on `ARDUINO_XIAO_ESP32C3`. The build tool selects it with
`--board xiao_esp32c3_revc`.

| Function | GPIO (document) | Effective in the default build |
|---|---|---|
| I2C SDA / SCL (ADS1115, MAX30100, MPU6500) | 6 / 7 | -1 (not driven) |
| Battery divider (200 k / 200 k) | 2 (strapping pin) | -1 |
| Wrist EDA excitation / return | 3 / 4 | -1 |
| Finger EDA excitation / return | 5 / 10 | -1 |
| Status LED | 21 (UART0 TX: boot-log flicker) | -1 |
| Vibration motor (PWM, MOSFET) | 20 | -1 |
| USB detect (VBUS divider) | 8 (strapping pin) | -1 |
| Event button | 9 (BOOT button, strapping pin) | -1 |

Each function becomes effective only when its confirmation flag is set, and every flag defaults to 0:

- `AURALIS_REVC_WIRING_CONFIRMED`: the pin map has been checked against the assembled board.
- `_EDA_EXCITATION_CONFIRMED`, `_FINGER_EDA_CONFIRMED`, `_POWER_SENSE_CONFIRMED`, `_STATUS_LED_CONFIRMED`,
  `_MOTOR_CONFIRMED`.
- `_MOTOR_PWM_HZ` and `_MOTOR_DUTY_PERMILLE`. These have **no default**: they must be the approved values.
- `_BENCH_EXCITATION`: diagnostic resistor fixtures only.

The firmware refuses to compile any unsafe combination. Each case below is checked in
`tests/test_perfboard_hardware.py::BoardConfigGuards`:

- a Rev C flag set without the Rev C profile;
- Rev C on the DevKit;
- a generic XIAO flag combined with Rev C;
- any Rev C function flag set without WIRING;
- FINGER without EXCITATION;
- EXCITATION without POWER_SENSE, unless BENCH is set;
- BENCH outside a diagnostic build, or BENCH without EXCITATION;
- MOTOR without POWER_SENSE;
- a motor frequency outside 100–40000 Hz, or a duty outside 1–1000 ‰.

Static assertions also check:

- every pin is on the XIAO header;
- the pins are distinct;
- no drive pin is a strapping pin or GPIO21;
- the actuator pin, if set, is the motor pin.

`AURALIS_ACTUATOR_ENABLED` holds on Rev C only if the motor flag is set and the build is normal. Diagnostic builds
never drive the actuator.

## 2. Switched wrist EDA (`eda_excitation.h`)

Circuit as documented, not yet confirmed:

```
EXC --R_upper 330k--+--electrode ~ skin ~ electrode--R_lower 100k-- RET
                    +--10 nF--GND, ADS1115 AIN0 (wrist) / AIN2 (finger)
```

The channel is **excited** when RET drives LOW and only then EXC drives HIGH. The **idle** state is every EXC and RET
pin as a high-impedance input with no pulls and the latch LOW. The invariants, all from the header, are:

1. Boot, module reset, any fault and every idle request leave all four pins high-impedance.
2. At most one channel is excited.
3. Break before make: both EXC pins are released, then both RET pins, and only then is the new channel driven.
4. RET is only ever driven LOW. EXC is only driven HIGH while its own RET is already LOW, so the polarity can never
   be reversed.
5. Nothing is driven without `permitted`, which requires both the compile-time confirmation and the runtime power
   interlock.
6. A GPIO error, or a read-back mismatch after driving, latches `EDX_FAULT_*` and returns to idle until reset. The
   reliability manager maps this to `SENSOR_FAULT`, fault `eda_excitation_fault`.
7. A conversion counts only if it **started** at least 30 ms (PROVISIONAL) after the current excitation state began,
   and the state did not change in between. A generation counter enforces this. While the node settles, no node
   conversion is started (`edx_next_ads_channel`).

Wrist excitation is **continuous** while it is permitted, as the DevKit's fixed divider always is. The switching
happens at boot, on interlock entry and release, and on faults.

**Finger EDA acquisition is disabled.** It would need a switch, a 30 ms settle, conversions, a switch back and a
second 30 ms settle. The timing model (§4) shows that one such slot every 4 s drops wrist frames below the
19-conversion minimum: 445 of 474 frames stay valid, with a minimum of 15 wrist conversions. The `eda_aux_sample`
interface exists. The finger channel is never a model input and never replaces the wrist channel; a test checks that
no path leads from it into the pipeline.

What the firmware cannot do:

- It cannot de-energise the electrodes if the MCU hangs with a channel excited. The task watchdog resets the chip
  instead.
- It cannot control the pins during reset, boot or flashing.
- It cannot protect a damaged pin.

The series resistors must limit the electrode current on their own. The pin states at reset and during boot must be
measured (hardware validation guide, Rev C).

## 3. Conductance conversion (`eda_frontend.h`)

There are two topologies with one output unit: µS of skin conductance, the model's training unit. The fixed divider
(DevKit, `r_lower_ohm = 0`) keeps exactly the previous arithmetic, and the tests confirm it is bit-identical. The
switched Rev C path (`r_lower_ohm > 0`) works as follows:

- The ratiometric divider equation gives the low-side network conductance G_net = 1/((R_skin + R_lower) ‖ R_adc).
- The 3 s zero step, with the electrodes open, measures G_adc (the ADS1115 input loading).
- G_branch = raw − zero = 1/(R_skin + R_lower), so R_skin = 1/G_branch − R_lower and G_skin = 10⁶/R_skin.
- Invalid results are flagged, never clamped:
  - branch ≤ 0 → `no_contact`;
  - R_skin ≤ 0 → `shorted`;
  - a non-finite result → `out_of_range`.

  An invalid sample is never reported as 0 µS.

**Evaluation of the reported equation.** The Rev C document gives R_skin = R_upper·(V_ref − V_node)/V_node − R_lower.
For the documented node placement, that equation has the ratio inverted. The divider gives
R_skin = R_upper·V_node/(V_ref − V_node) − R_lower, which the firmware implements (ADC loading neglected). At 470 kΩ
the reported form gives 91 kΩ (10.98 µS) instead of 470 kΩ (2.13 µS). The host test
`reported_equation_differs_for_documented_placement` shows the difference. The reported form holds only if the ADC
node sat between the unknown and an R_upper returned to 0 V. **Arnav must confirm the node placement on the
assembled board.**

Assumptions, all unverified until the bench test:

- EXC HIGH = V_ref, measured on AIN3;
- RET LOW = 0 V;
- the resistors at their configured values (`R_EDA_OHM` = R_upper and `R_EDA_LOWER_OHM` in the sketch; set the measured
  values);
- the node settled;
- ADS1115 input resistance of about 6 MΩ (an assumed order of magnitude). The zero step removes it either way.

Host results, with ideal parts, quantisation and the zero correction:

- 20 kΩ to 10 MΩ is recovered within 0.04 %.
- DevKit and Rev C agree within 0.05 %.

Resolution per LSB (125 µV) of the node mean:

| G (µS) | DevKit µS/LSB | Rev C µS/LSB | Node V DevKit / Rev C |
|---|---|---|---|
| 0.1 | 0.00014 | 0.00014 | 3.033 / 3.034 |
| 2.0 | 0.00034 | 0.00043 | 1.924 / 2.056 |
| 10 | 0.00218 | 0.00336 | 0.758 / 1.220 |
| 50 | 0.0354 | 0.0599 | 0.188 / 0.867 |
| 100 | 0.133 | 0.229 | 0.097 / 0.814 |

R_lower bounds the branch conductance at 10 µS, so high skin conductance is compressed. At the typical wrist range
(1–20 µS) resolution stays far below the SCR amplitude threshold.

A two-topology replay ran 900 s of synthetic signal with a 3 min stress segment, using identical 2-LSB ADC noise in
both topologies. Per-sample differences stayed ≤ 0.0003 µS. All 109 of 109 valid windows gave identical decisions
and identical scr_count_rel. This is synthetic evidence only.

## 4. Acquisition timing budget

The model is in `perfboard_tests.c` (`schedule`). It mirrors the sketch's `adsService` and `edaTickStep`, using the
production excitation, frame and tick functions with assumed costs:

- 9 ms per conversion (ADS1115 at 128 SPS);
- a full MAX30100 FIFO burst;
- the IMU read;
- the battery burst;
- **25 ms per window computation, an assumed placeholder.** This has not been measured on the C3.

| Case | Node conversions per 250 ms frame (minimum, steady state) | Frames valid |
|---|---|---|
| Typical costs | 24 | 474 / 474 |
| Worst-case costs | 21 | 474 / 474 |
| Finger slot every 4 s | 15 | 445 / 474 |

Further results:

- Steady wrist operation discards no conversions.
- There is a single settle, at start-up.
- The 4 Hz cadence is preserved: 479 ticks in 120 s, with the first tick at 250 ms.
- On USB insertion, excitation stops at once. At most one in-flight conversion is discarded, and no node conversion
  follows.

The real loop timing must be measured on the board. The diagnostic soak (`s`) and benchmarks (`b`) report loop gaps and
kernel latencies; `u` emits a device-status record.

## 5. Power interlock (`power_safety.h`)

Monitoring, EDA excitation and the actuator are permitted only in **confirmed battery-only operation**. The rule is
to inhibit fast and release slowly.

| Reason (bit) | Condition |
|---|---|
| `not_sensed` (0) | power sensing not confirmed (default Rev C build: always inhibited) |
| `usb_present` (1) | USB_DET reads present (or the USB host is seen) |
| `usb_unknown` (2) | no USB_DET reading yet, unreadable, or the USB host is seen while USB_DET reads absent |
| `usb_settling` (3) | absent for less than 2 s |
| `battery_unknown` (4) | fewer than 4 valid readings, a reading outside 2500–4500 mV, or none for 3 s |
| `battery_low` (5) | filtered (mean of 4 readings at 1 Hz) < 3400 mV; released only at ≥ 3500 mV held for 10 s |

The battery state starts as low. The first permission after boot (USB absent, 3.9 V) comes after 13.5 s on the host
model. Every change from permitted to inhibited increments `interlock_epoch`.

Sketch sequence on entry (`enterPowerHold`):

1. Excitation goes to idle.
2. The phase becomes `POWER_HOLD`.
3. The pipeline restarts, and the calibration is discarded (`pipeline_restart`).
4. The reliability state becomes `STARTUP` with fault `power_interlock`.
5. The alert inhibit `power_interlock` (bit 9) is set, inside the actuator permission mask 0x27F.
6. The actuator is commanded off **in the same pass**.

EDA frames are discarded while the hold lasts. On release, the firmware starts a new zero step, then warm-up and a
fresh calibration. No alert is possible before then; the host test shows the first READY ≥ 300 s after release.

**Bench-only configuration** (`AURALIS_REVC_BENCH_EXCITATION=1`, diagnostic builds only): the interlock is bypassed
so that excitation can be checked with resistor fixtures. The firmware prints a warning at every start and in every
status record (`permissions.bench_only`). **Never connect a person to this configuration.**

Limitations: hardware decisions and measurements for Arnav.

- **GPIO2 (VBAT/2, about 1.7–2.1 V) and GPIO8 (USB_DET) are strapping pins.** Their levels at reset can select the
  wrong boot mode. Check this against the ESP32-C3 datasheet and on the board.
- A USB_DET divider stuck low, or open, reads as "absent". The USB host check catches a connected data host, but not a
  charger-only supply. The interlock therefore cannot detect every fault of its own sensor.
- The 200 k / 200 k battery divider has a high source impedance for the ESP32-C3 ADC. A filter capacitor is
  recommended (a hardware decision). Readings are uncalibrated.
- Person-connected USB testing is never permitted, regardless of the firmware state.

## 6. Vibration motor: PWM backend (fail-closed)

The motor uses LEDC channel 0 and timer 0 at 10-bit resolution. The frequency and duty come only from the confirmed
`board_config.h` values; there is no runtime command for them. A compile-only 1000 Hz / 650 ‰ pair is used in the
tests. **It is not approved**, and 65 % duty is not treated as approved.

On and off work by routing the GPIO matrix, through register writes that are safe inside the critical section and the
timer callback:

- **On:** the pin is routed to the LEDC signal.
- **Off:** the GPIO latch is set LOW, then the pin is routed back to the plain GPIO output. A LOW write alone does not
  stop a pin routed to LEDC.

Initialisation sequence:

1. Configure the timer.
2. Configure the channel with duty 0.
3. Park the pin LOW.
4. Set the duty.

Any error latches `output_init` (actuator fault), and the pin stays LOW until reset.

The fail-safe and timer synchronisation from PR #11 are unchanged. The host glue tests cover:

- the 10 existing scenarios;
- `pwm_init`, which confirms nothing is energised during init;
- timer, channel and duty configuration failures.

The telemetry reports the commanded state only (`output_basis: commanded_not_measured`). The firmware has no force-on
command and no runtime frequency or duty command.

## 7. Status LED and event button

- **Status LED** (GPIO21, `status_indicator.h`). Priority order: power inhibit, then fault, then the reliability
  state. Only `monitoring_ready` shows the "ready" pattern. The LED and the status record use one shared function, so
  they always agree. GPIO21 is UART0 TX, so the LED flickers during the boot log.
- **Event button** (GPIO9, `event_button.h`, active LOW assumed). Debounce is 30 ms, and the queue holds 8 events
  (overflow is counted). A press held at boot is ignored until it is released. A press held for more than 10 s is
  reported as `stuck`. Events are generic timestamped press and release records (`EVENT button press seq … t_ms …`)
  with **no command semantics**. GPIO9 is also the BOOT strapping pin: holding it at reset enters the ROM bootloader.

## 8. Telemetry: device_status v1, additive

Two values are appended to existing bit orders:

- reliability fault `power_interlock` (bit 7) and `eda_excitation_fault` (bit 8);
- alert inhibit `power_interlock` (bit 9).

The new **optional** `hardware` object is absent in earlier records and in the host fixtures. It holds:

- `board`, `hw_revision`, `pin_profile` and `pins_confirmed`;
- `physical_verification` (always `not_verified_by_firmware`);
- `permissions{eda_excitation, finger_eda, power_sense, status_led, motor, bench_only}`;
- `eda{topology, excitation, excitation_fault, selects, discarded_conversions, wrist_last_valid, finger}`;
- `power{sensed, usb, battery_mv (null if unknown), battery_state, interlock_active, interlock[], interlock_raw,
  interlock_epoch}`;
- `actuator{backend, configured, fault, cap_trips, stale_callbacks, output_basis}`;
- `status_led`;
- `event_button{events, stuck}`.

Telemetry v1 (window records) is unchanged.

Rules in `tools/telemetry_contract.py`:

- **Interlock active** implies all of: excitation idle, actuator not commanded, state not `monitoring_ready`, and
  `power_interlock` present in both faults and inhibit.
- The interlock names equal the bits of `interlock_raw`.
- `battery_mv` is null exactly when the battery state is unknown or not sensed.
- `bench_only` implies a diagnostic build.
- **Excitation:**
  - an excited channel requires its permission;
  - an excitation fault requires idle and the fault bit.
- **Actuator:**
  - a commanded actuator must be configured;
  - the motor permission requires the PWM backend.

The schema lists `additionalProperties: false` everywhere.

A Rev C record is about 2.2 kB; the worst-case record is 3.1 kB. `DV_LINE_MAX` was raised from 2048 to 4096 (the
diagnostic build's single line buffer, so about 2 kB more static RAM there). `DV_MAX_DEPTH` was raised from 4 to 6.
Nesting beyond the limit now ends as a `line_overflow` error record instead of malformed JSON. With 2048 every Rev C
status record would have been replaced by that error record.

## 9. Evidence labels

| Item | Evidence | Label |
|---|---|---|
| Excitation invariants after every GPIO operation (20 000 randomised commands, GPIO errors at every step, read-back) | `perfboard_tests.c` `excitation` | host test, synthetic |
| Conversion, known resistors, reported-equation evaluation | `conversion` | host test, ideal parts |
| Timing budget | `schedule` | host model with ASSUMED costs |
| Interlock, hysteresis, LED, button | `power`, `io`; `reliability_tests.c` `power-interlock` | host test |
| Two-topology decision agreement | `pipeline` | host replay, synthetic |
| PWM backend fail-closed | `actuator_glue_host.cpp` | host test with faked IDF |
| Flag guards, hardware probe, build manifest | `test_perfboard_hardware.py`, `firmware_build.py` | compile-time |
| Rev C normal and diagnostic builds, 0 warnings | arduino-cli 1.6.0, esp32 core 3.1.3 | compile only |
| Pin map, resistor values, node placement, reset states, ADC readings, USB_DET, battery divider, LED, button, motor current, PWM frequency, current through the skin | — | **NOT RUN** |

Synthetic and compile-time results are never reported as validation on the board, on skin or on physiology.
Participant testing requires IEC approval. No worn or person-connected USB-powered testing is permitted.

## 10. Needed from Arnav (hardware)

1. The pin map confirmed against the assembled board, per function (sets the confirmation flags).
2. Measured R_upper, R_lower (wrist and finger) and the battery and USB divider resistors.
3. ADC node placement relative to the electrodes (§3: the reported equation).
4. EXC / RET pin levels at reset, during boot and during flashing; electrode current with a channel excited.
5. GPIO2 and GPIO8 levels at reset with the dividers fitted (strapping).
6. USB_DET levels with USB connected and disconnected, and with a charger-only supply.
7. Battery divider readings against a multimeter at 3.3, 3.4, 3.5, 3.7 and 4.2 V (calibration; filter capacitor).
8. Settling time of the node after a switch, at 10 nF with real electrodes (resistor fixture first).
9. Approved motor PWM frequency and duty, motor current, MOSFET gate drive, and flyback diode.
10. LED and button polarity and behaviour (GPIO21 boot flicker, GPIO9 BOOT).
