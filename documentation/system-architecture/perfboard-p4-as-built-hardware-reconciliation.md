# XIAO ESP32-C3 perfboard P4 as built: hardware capability reconciliation

Status, 14 Dec 2026: **implemented and verified on the host and by compilation only.** No firmware was flashed and no
assembled board was used. Wiring, electrical behaviour, boot behaviour, timing on the ESP32-C3 and every physical result
are **NOT RUN**. Monitoring stays stress detection (WESAD TSST); nothing here supports a panic or anxiety claim, and
nothing here is clinical or regulatory evidence.

Source: *Auralis perfboard prototype: firmware hand-over*, 14 Dec 2026, 5 pages, written by the hardware owner
(SHA-256 `e26d61cfafd2a1352b9af58f6fed69225abb23a638e24aad0cba3bd54c324e4f`, 49,315 bytes; kept outside the repository,
unmodified). It reports the pin map, bus scan, analog checks and faults of the board as assembled. These reports are
**reconciliation input**: they are the hardware owner's bench observations, not independently validated
measurements, and none of the hand-over's safety recommendations is adopted without the project's own rules.

Related documents: [perfboard-p4-hardware-integration.md](perfboard-p4-hardware-integration.md) (the P4 circuit,
derivations and firmware architecture; its pin map section is superseded by section 2 below),
[perfboard-p4-assembly-manual-correction-register.md](perfboard-p4-assembly-manual-correction-register.md) (items
P4-10 to P4-17 added by this reconciliation), test evidence
[perfboard-p4-as-built-reconciliation-test-record.md](test-evidence/perfboard-p4-as-built-reconciliation-test-record.md),
bench procedures [hardware validation guide](../setup-guides/esp32-hardware-validation-guide.md) ("Perfboard P4 as
built").

## 1. Identity and lineage

The assembled board is the P4 circuit with a different pin map and two capabilities missing. No new hardware revision
has been issued by the hardware owner, so the board is not called "P5". It gets its own firmware identity, because
the as-designed P4 profile would drive damaged pads and a battery-sense pin that does not exist on it.

| Generation | Firmware profile | BLE code (board / hw_revision) | Status |
|---|---|---|---|
| Breadboard v0.3, ESP32 DevKit | `esp32_devkit` | 0 / 0 | legacy, unchanged |
| Generic XIAO ESP32-C3 | `xiao_esp32c3` | 1 / 1 | compile profile, unchanged |
| Provisional "Rev C perfboard" | `xiao_esp32c3_revc` | 2 / 2 | retired (decodable; refused at the gateway) |
| Perfboard P1 | `xiao_esp32c3_p1` | 3 / 3 | retired (decodable; refused at the gateway) |
| Perfboard P4 as designed (assembly manual pin map) | `xiao_esp32c3_p4` (`AURALIS_HW_P4`) | 4 / 4 | **retired** 14 Dec 2026 (compile error, build refused, decodable, refused at the gateway) |
| **Perfboard P4 as built** | **`xiao_esp32c3_p4_as_built`** (`AURALIS_HW_P4_AS_BUILT=1`), hw_revision `perfboard_p4_as_built` | **5 / 5** | **sole active perfboard target** |
| Custom PCB "Rev C" (from January 2027) | none | none | not implemented; keeps I²C on GPIO6/7 and the LED on GPIO21 on a different XIAO |

Retirement of the as-designed P4 profile follows the P1 precedent: any `AURALIS_HW_P4` or `AURALIS_P4_*` definition is
a compile error naming the as-built profile; `firmware_build.py --board xiao_esp32c3_p4` exits 2 with a migration
message; historical builds are reproducible from commit `72ed46a`. No confirmation flag carries over. Codes 2, 3 and 4
are never reused. Firmware version **0.7.0**, BLE protocol **1.3**, reference client **1.3.0**.

The frozen Model D is unchanged (protected files compared by SHA-256 before and after; test record section 9).

## 2. Hardware delta (hand-over pages 1, 2 and 4)

| XIAO pad | GPIO | P4 as designed | P4 as built (reported) | Firmware handling |
|---|---|---|---|---|
| D0 | 2 | battery sense (VBAT divider) | status LED, active HIGH, red LED through 290 Ω (~4.5 mA) | LED pin; **never an ADC input** (`AURALIS_PIN_VBAT -1`) |
| D1 | 3 | wrist EXC | same | unchanged |
| D2 | 4 | wrist RET | same | unchanged |
| D3 | 5 | finger EXC | **I²C SDA** | bus; never reconfigured after `Wire.begin` |
| D4 | 6 | I²C SDA | **unusable** (damaged pad, stays at 3.3 V) | never assigned, never driven (`static_assert`) |
| D5 | 7 | I²C SCL | **unusable** (damaged pad, stays at 3.3 V) | never assigned, never driven (`static_assert`) |
| D6 | 21 | status LED | **unusable** (stuck at 0 V) | never assigned; released to input without pulls after boot |
| D7 | 20 | motor PWM | same | unchanged; disabled |
| D8 | 8 | USB detect | same (R10 200 k / R11 330 k) | unchanged |
| D9 | 9 | event button | same | unchanged |
| D10 | 10 | finger RET | **I²C SCL** | bus; never reconfigured after `Wire.begin` |

Removed capabilities: **battery-voltage sensing** (divider not fitted) and **finger EDA** (its pins are now the bus).
The hand-over's `#ifdef PERFBOARD` switch is **not** used: the structured profile of `board_config.h` (documented pin,
effective pin `-1` until confirmed, compile-time refusals) is kept, because a bare switch would give every function
its pin unconditionally.

### Verified unchanged (no code change needed)

| Hand-over statement | Repository state | Evidence |
|---|---|---|
| ADS1115 0x48, CONFIG reads 0x8583; ±4.096 V (PGA 1) | driver unchanged; ±4.096 V, 128 SPS | `analog_front_end.h`, embedded tests |
| MAX30100 0x57, PART_ID 0x11 | driver unchanged (identity checked) | `ppg_integrity.h`, embedded tests |
| MPU at 0x68 with WHO_AM_I 0x70 (MPU6500) | `motion_sensor.h` accepts 0x70 and 0x68 only, verifies configuration by read-back; motion is never a model input | `motion_tests.c` (MO mutants all killed) |
| 2.2 kΩ pull-ups to 3V3 | no internal pulls added on the bus | static tests |
| "Do not call `pinMode()` on GPIO5/10 after `Wire.begin()`" | no such call; a mutant adding one is killed | `test_perfboard_hardware.py` (`P4StaticSafety`) |
| Wrist EDA: R_skin = R4·(V_A3 − V_A0)/V_A0 − R3, R3 100 k, R4 330 k | **already implemented** in `eda_series_skin_ohm` (P4 reconciliation, commit `72ed46a`). The hand-over's statement that "the formula in the current firmware assumes the opposite divider orientation" refers to an earlier sketch, not to the repository firmware | section 4 |
| NTC: R7 10 k from 3V3 to A1, NTC 10 k to GND, R_ntc = R7·V_A1/(V_A3 − V_A1), B 3950 assumed | `afe_ntc_ohm`, `afe_ntc_celsius` are exactly this form; B 3950 marked uncalibrated (`uncalibrated_beta`); temperature is not a model input | `analog_front_end.h` |
| USB detect 3.11 V at 5.0 V; digital input only | input, never a pull, never an output | `P4UsbDetectDivider` tests |
| Button INPUT_PULLUP, 0 when pressed | input without an internal pull (the XIAO BOOT pull-up is present); events only | unchanged |

## 3. Firmware changes

- `board_config.h`: profile `AURALIS_HW_P4_AS_BUILT` with documented pins SDA 5, SCL 10, LED 2, EXC_W 3, RET_W 4,
  motor 20, USB_DET 8, button 9, and the unusable pads 6, 7, 21. Flags (all default 0):
  `AURALIS_P4_AS_BUILT_WIRING_CONFIRMED`, `_EDA_EXCITATION_CONFIRMED`, `_USB_DETECT_CONFIRMED`,
  `_STATUS_LED_CONFIRMED`, `_MOTOR_CONFIRMED`, `_MOTOR_PWM_HZ`, `_MOTOR_DUTY_PERMILLE` (no default values),
  `_BENCH_EXCITATION` (diagnostic build, resistor fixtures only). Compile errors for `_FINGER_EDA_CONFIRMED`,
  `_POWER_SENSE_CONFIRMED`, `_BATTERY_SENSE_CONFIRMED` and `_PIN_VBAT`: those capabilities do not exist on this
  board. The same ordering rules as before apply (no function flag before wiring; excitation and motor need the
  confirmed USB detection).
- Compile-time pin rules (`static_assert`): no assignment may use GPIO6, 7 or 21; no other function may share an I²C
  pin (`i2c_pins_exclusive`); the actuator may not use a strapping pin or GPIO21; the battery-sense pin stays `-1`.
- Internal family macro `AURALIS_P4_FAMILY` replaces the board-specific `AURALIS_HW_P4` tests in the sketch; motor
  settings are read through `AURALIS_MOTOR_*`.
- `auralis_model_d.ino`: GPIO21 is always released to input without pulls after boot (it is stuck at 0 V, while
  U0TXD idles high; the ROM boot log can still drive it during reset, which the firmware cannot prevent); the LED level
  follows `AURALIS_STATUS_LED_ACTIVE_HIGH`; the GPIO configuration mask includes only pins ≥ 0 (`pinBit`); the
  DEVICE_INFO capability `battery_voltage` is announced only when a divider is fitted and power sensing is confirmed
  (this corrects a defect: it previously followed power sensing alone); a battery voltage is reported only from a
  fitted divider with a reading.
- `power_safety.h`: configuration field `battery_fitted`, interlock reason bit 6 `battery_not_fitted`, battery state
  `not_fitted` (section 5).
- `diagnostic_firmware.h`: reports `battery_sense_fitted` and the count of battery readings refused because no divider
  is fitted.
- `firmware_identity.h`: 0.7.0. `firmware_build.py`: board `xiao_esp32c3_p4_as_built`; `xiao_esp32c3_p4` refused;
  manifest fields `p4_family_profile`, `battery_voltage_sense` and `motor_pwm.runtime_limitation`.
- `telemetry_contract.py` (reference validator) and the device-status schema: `not_fitted`, `battery_not_fitted`, the
  as-built board and revision names, and the battery capability rules of section 5.

## 4. EDA conversion check (non-participant data only)

The series-sense equation was already the hand-over's form. It was re-verified with two vectors:

| Vector | Inputs | Result | Check |
|---|---|---|---|
| Hand-over bench reading (1 MΩ resistor) | A0 = 0.770 V, A3 = 3.294 V | 330 k × 2.524 / 0.770 − 100 k = **981,714.2857 Ω** (exact: 981,714 2/7) | `as_built_handover_reading_formula_orientation`, `as_built_handover_reading_through_frame_path` (C), `test_handover_bench_reading_and_formula_orientation` (Python) |
| Opposite orientation (the form the hand-over warns against) | same | 674 Ω | shown to be wrong; a mutant using it is killed |
| Regression fixture (2.2 MΩ resistor, ideal parts, forward model) | supply 3.294 V | conductance within 0.1 % of 1/2.2 µS | `as_built_fixture_2M2_at_3v294_supply` |

The reading computes to 1.8 % below the nominal 1 MΩ. The ideal-part forward model at 1 MΩ gives 0.76015 V (the
reading is 0.770 V). The difference is consistent with ordinary 1 % part tolerances (for example R4 +1 % and the
fixture −1 % give about 0.771 V) and with the ADS1115 input loading (register C04), but it is **not attributed**: it
is one reported reading, not a calibration. Both vectors are resistor values, never a person.

## 5. Missing battery sensing (safety-critical)

The battery-only interlock (register C19 / P4-01) releases monitoring, electrode excitation and the motor only when the
board runs from its cell, which requires a measured, adequate battery voltage. Without a divider that measurement can
never exist.

| State | Meaning | Battery voltage | Interlock |
|---|---|---|---|
| `not_fitted` | **capability absent** (no divider on this board) | always null; never 0, never full, never healthy | reason `battery_not_fitted`, permanently held |
| `not_sensed` | power sensing not configured (DevKit, generic XIAO) | null | n/a (no P4 interlock) |
| `unknown` | divider fitted, no valid fresh reading (**temporary failure**) | null | reason `battery_unknown` |
| `low` | **measured** low voltage | the measured value | reason `battery_low` |
| `ok` / `recovering` | measured | the measured value | released only with every other condition |

Behaviour on the as-built board (fail closed):

- `ps_init` starts with `battery_not_fitted` instead of `battery_unknown | battery_low`; any battery reading that
  reaches `ps_note_battery` is refused and counted; `ps_service` always sets `battery_not_fitted`.
- Consequently **monitoring, normal-build excitation and the motor are permanently inhibited** on this board. USB
  presence still adds `usb_present`; both reasons are reported.
- No bypass was added and **no new bench mode** was introduced: the existing diagnostic
  `AURALIS_P4_AS_BUILT_BENCH_EXCITATION` (diagnostic build, resistor fixtures, never a person) remains the only
  exception. It still reports `battery_not_fitted`.
- The validator, schema and backend enforce the same rules: `not_fitted` exactly for the as-built board; never a
  voltage; never together with `battery_unknown` or `battery_low`; never with a released interlock outside the bench
  configuration; DEVICE_INFO from the as-built board must not declare `battery_voltage` (gateway: unsupported
  configuration).

**Blocker B-VBAT**: monitoring on this board requires a fitted and confirmed battery divider (a hardware change, with
its own pin that is not GPIO2 or a damaged pad) or an approved alternative interlock design. Neither exists; the
firmware does not provide a workaround.

## 6. Motor driver

The hand-over gives 20 kHz, 8-bit (`ledcAttach(20, 20000, 8)`) for the Stage 7 bench test with a resistor load.

- **Classification**: hardware-owner bench-sketch value (same class as register P4-07), **not adopted**. The as-built
  profile has **no** frequency or duty default; the values must be entered with `AURALIS_P4_AS_BUILT_MOTOR_PWM_HZ`
  (100–40,000) and `_MOTOR_DUTY_PERMILLE` (1–1000) together with `_MOTOR_CONFIRMED`, after approval for the fitted
  motor. The compile checks use 1 kHz / 650 ‰ as an explicit compile-only override, recorded as such in the build
  manifest; this is not an authorised setting.
- **C11 stays a blocker.** "Drain under 0.3 V at full duty" is necessary but **insufficient** for authorisation: it
  says nothing about the GPIO20 reset pull-up versus R14 (restart behaviour), the gate drive margin over temperature
  and parts (C12), the motor current and the 2N7000 rating, flyback behaviour with the real motor, or behaviour during
  brown-out.
- **Further limitation**: even with an approved motor configuration, the battery-only interlock never releases on this
  board (section 5), so the motor cannot run in a normal build. The build manifest states this as
  `motor_pwm.runtime_limitation`.
- Nothing here connects, operates or authorises the motor.

## 7. Electrical-safety reassessment

| Item | Assessment | Status |
|---|---|---|
| P4-01 USB_DET divider | unchanged circuit; GPIO8 still a strapping pin. New point: on battery GPIO8 reads LOW at boot, so holding the button (GPIO9 LOW) at power-up on battery gives GPIO8 = GPIO9 = 0, an invalid strapping combination; the board may not start (P4-17) | Open (hardware); boot check required |
| P4-03 charging (~380 mA into a 550 mAh cell, close to 1C) | unchanged; the hand-over keeps the cell disconnected | **Blocker** (charging not authorised) |
| C11 motor gate at reset | unchanged; section 6 | **Blocker** |
| Missing battery sense (P4-10) | section 5; fail closed | **Blocker B-VBAT** for monitoring |
| Damaged pads GPIO6/7/21 (P4-11) | never assigned or driven; GPIO21 released to input; the ROM boot log drives U0TXD during reset, so the stuck pad may be driven against its fault for the boot interval (hardware cause unknown) | Closed (software); Open (hardware: cause and whether the fault loads the 3V3 rail) |
| Status LED on GPIO2, a strapping pin (P4-12) | LED to GND through 290 Ω loads GPIO2 at reset; the hand-over says it does not pull it down, which is not measured. GPIO2 does not select the boot mode alone (C15), but its level at reset must be checked | Open (hardware): boot-level check |
| I²C on GPIO5/10 (P4-13) | GPIO5/10 are not strapping pins; finger network R5/R6 must be disconnected from the bus, otherwise EXC_F/RET_F resistors load SDA/SCL | Open (hardware): confirm R5/R6 removed |
| Finger EDA (P4-14) | removed; its flag is a compile error | Closed (software) |
| Hand-over EDA orientation statement (P4-15); motor 20 kHz (P4-16) | sections 4 and 6 | Closed; Accepted (bench sketch only) |

### Consolidated hardware blocker register (as built)

Blockers stop the named function outright; gating conditions are open hardware items that must be closed before the
named confirmation flag may be set. The firmware enforces each restriction where firmware can; charging is outside
firmware control and is held by procedure only. Nothing here is closed by this reconciliation.

| Item | Class | What it stops | Firmware enforcement (fail closed) | Evidence | Closure needs (hardware owner) |
|---|---|---|---|---|---|
| **P4-10** battery divider not fitted | **Blocker** | monitoring, normal-build electrode excitation, motor | `battery_fitted = 0`; reason `battery_not_fitted` set on every service pass; readings refused; interlock never released (only the diagnostic resistor-bench flag excites, still reporting the reason); battery flags and `_PIN_VBAT` are compile errors; validator, schema and gateway reject any battery voltage, `battery_voltage` capability or released interlock from this board | `not_fitted_*` host checks (7); `status-p4-as-built` records; P mutants; S mutants (`NOT_FITTED 1→0`, `battery_fitted` forced, VBAT → 2); backend M50–M56 | a fitted battery divider on a pin that is neither GPIO2 nor a damaged pad, confirmed and calibrated, plus a new profile revision; or an approved alternative interlock design |
| **C11** motor gate at reset / restart | **Blocker** | motor confirmation and operation | motor pin `-1` unless `AURALIS_P4_AS_BUILT_MOTOR_CONFIRMED`; that flag needs wiring and USB-detect confirmation and approved frequency and duty (no defaults); GPIO20 pulled down after boot while unconfirmed; diagnostic build holds it LOW; P4-10 additionally inhibits it in every normal build | `P4StaticSafety`; `BoardConfigGuards`; mutant `motor_gate_left_pulled_up`; build manifest `motor_pwm.runtime_limitation` | gate measured through power-on, reset, boot, USB flashing and a forced panic (motor replaced by a resistor), the mitigation decided; C12 drive margin; approved motor, frequency and duty. "Drain < 0.3 V" alone is not sufficient (P4-16) |
| **P4-03** charging the cell (~380 mA fixed charger, 550 mAh labelled cell) | **Blocker** | charging | none possible: the XIAO charger is hardware; procedural restriction only | register P4-03 | real cell capacity and charge-rate acceptance, or a suitable cell; supervised procedure |
| **P4-01** USB_DET divider electrical margin | **Gating condition** (Open, hardware) | setting `AURALIS_P4_AS_BUILT_USB_DETECT_CONFIRMED`, which excitation and the motor require | USB detect pin `-1` until confirmed; never an internal pull; never an output; compile errors stop excitation or the motor without it | `P4UsbDetectDivider`; mutant `usb_det_internal_pulldown` | measured GPIO8 levels against the 3V3 rail on USB and on a battery-side supply, partial-power behaviour, hardware owner's acceptance |
| P4-17 button held at power-up on battery | Gating condition (Open) | USB-detect confirmation on battery | none needed (boot strapping, before firmware) | register P4-17 | boot check without USB (approved bench supply) |
| P4-12 LED on strapping pin GPIO2 | Gating condition (Open) | `_STATUS_LED_CONFIRMED` | LED pin `-1` until confirmed | static tests | GPIO2 level at reset, normal boot with the LED fitted |
| P4-11 damaged pads GPIO6/7/21 | Gating condition (Open) | `_WIRING_CONFIRMED` | never assigned (`static_assert`); GPIO21 released to input | `AsBuiltPinRules`; S mutants (SDA → 6, LED → 21) | fault cause; 3V3 loading during the boot log |
| P4-13 R5/R6 on the I²C bus | Gating condition (Open) | `_WIRING_CONFIRMED` | finger pins `-1`; finger flag a compile error | static tests | R5/R6 disconnected from GPIO5/GPIO10 |
| C19 skin contact with USB connected | Project rule (stricter than the hand-over) | any person connection while USB is present | USB-present interlock; no worn or person-connected testing authorised | register C19 | not closable by firmware; IEC approval before any prototype recording is used as study data |

 physical motor operation, any person-connected or worn testing, and any
skin contact while USB is connected. The hand-over's rule "electrodes touch skin only with USB unplugged" is weaker
than the project rule and does not replace it.

## 8. NTC calibration procedure (temperature is not a model input)

Resistor fixtures and a reference thermometer only; no person.

1. Diagnostic build (`--mode diagnostic`), USB connected, electrodes not fitted.
2. Replace the NTC with 10.0 kΩ and 4.7 kΩ 0.1 % resistors in turn; the `ntc_reading` record must give the resistor
   value within 0.5 % (checks R7 and the ratiometric reference A3).
3. Refit the NTC. Place it with a calibrated reference thermometer in a stirred water bath (sealed probe) or on an
   aluminium block at three temperatures across 20–40 °C; wait for stable readings (change < 0.05 °C per minute).
4. Record R_ntc and the reference temperature at each point; fit B from
   `1/T = 1/T0 + ln(R/R0)/B` (T0 = 298.15 K, R0 = 10 kΩ) by least squares; report the residuals.
5. Enter B in `NTC_BETA_K` only after review; until then the BLE status `uncalibrated_beta` stays.

The hand-over's "29 to 30 °C with a fingertip on the NTC" is an informal observation, not a calibration, and is not
used.

## 9. Backend, protocol and frontend

- BLE protocol 1.3 is additive: board/hw_revision code 5, battery state code 5 `not_fitted`, interlock bit 6
  `battery_not_fitted`. Record layouts are unchanged. Protocol 1.2 vectors are kept as
  `ble_protocol_vectors_v1_2_historical.json` and still decode.
- Gateway: identity pairs for minor 3 admit code 5; code 4 maps to the retired line `retired_perfboard_p4` and is
  refused; `perfboard_p4_as_built` is a hardware line without battery sensing; an as-built DEVICE_INFO declaring
  `battery_voltage` is refused. Status records go through the same battery rules as the firmware validator.
- Frontend contracts (no UI implementation): `battery_state = "not_fitted"` must be shown as **"Battery voltage:
  not available on this device"**, never as 0 %, 0 V, full, a battery icon level, healthy or validated;
  `battery_mv_uncalibrated` is null. The interlock reason `battery_not_fitted` means monitoring is unavailable on this
  board. All 74 features of the integration matrix are kept.

## 10. Handoff for the hardware owner (Arnav)

**Build target**: `python firmware/esp32/tools/firmware_build.py --board xiao_esp32c3_p4_as_built` (normal and
diagnostic; add `--ble` for BLE). The default build drives no GPIO except the I²C bus, never excites an electrode and
never drives the motor. Do not use `xiao_esp32c3_p4` (refused).

**Confirm on the assembled board, in this order, recording each measurement** (only then set the flag in
`board_config.h` and say so in the evidence log):

1. Pin map continuity for every row of section 2, including that R5/R6 (finger network) are disconnected from GPIO5
   and GPIO10 → `AURALIS_P4_AS_BUILT_WIRING_CONFIRMED`.
2. USB_DET: GPIO8 level with USB (expect ~3.1 V) and that the board starts with the button released. The
   USB-absent level (expect < 0.3 V), the start-up without USB and the button-held-at-power-up case need power from
   the battery side: do them only when the hardware owner approves a current-limited bench supply in place of the
   cell (the cell itself stays disconnected, P4-03) → `_USB_DETECT_CONFIRMED`.
3. Status LED on GPIO2: GPIO2 voltage during reset with the LED fitted; that the board boots normally with the LED
   fitted; LED current → `_STATUS_LED_CONFIRMED`.
4. Wrist EDA with resistor fixtures only (100 kΩ, 1 MΩ, 2.2 MΩ, open, short): A0, A3 and the computed resistance;
   settle time → `_EDA_EXCITATION_CONFIRMED` (bench: `_BENCH_EXCITATION`, diagnostic build only).
5. NTC calibration (section 8).
6. GPIO21: confirm it is stuck at 0 V and whether 3V3 current rises during the boot log (fault loading).

**Unavailable on this board**: battery voltage and percentage, finger EDA, monitoring (B-VBAT), the motor (C11 and
B-VBAT), charging (P4-03).

**Before any deployment or worn use** (none is authorised now): a fitted and confirmed battery divider or an approved
interlock design; motor authorisation under C11 with all of section 6; charging authorisation under P4-03; IEC
approval before any prototype recording is used as study data.

Do not flash firmware onto a board that is connected to a person, and do not connect a person while USB is plugged in.
