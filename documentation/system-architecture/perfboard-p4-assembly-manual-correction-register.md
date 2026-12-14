# Perfboard P4 assembly manual: correction and reconciliation register

Source reviewed: *Auralis Perfboard Assembly Manual*, XIAO ESP32-C3 build, **revision P4**, dated 12 Dec 2026,
34 pages, 537,202 bytes, SHA-256 `5e88c19bd0c73402dc3856aa1c9b74233df8048685c9a6dbe1144bbae4588a25`. The PDF is kept
outside the repository and has not been modified. Every page footer and the cover say revision P4; the PDF's internal
title metadata still says "(rev P1)". **P4 is authoritative**; the metadata title is recorded here as a discrepancy
(item P4-09), nothing else.

**As-built addendum, 14 Dec 2026.** The assembled board differs from the manual's pin map and lacks two capabilities
(*Auralis perfboard prototype: firmware hand-over*, 14 Dec 2026, 5 pages, SHA-256
`e26d61cfafd2a1352b9af58f6fed69225abb23a638e24aad0cba3bd54c324e4f`). Items P4-10 to P4-17 record it; the firmware
target is now the as-built profile `xiao_esp32c3_p4_as_built` (BLE protocol 1.3, code 5), and the as-designed profile
`xiao_esp32c3_p4` is retired. The manual remains authoritative for the circuit; the hand-over is authoritative for the
pin map and fitted parts of this one assembled board, as reported by the hardware owner and not independently
measured. Details: [perfboard-p4-as-built-hardware-reconciliation.md](perfboard-p4-as-built-hardware-reconciliation.md).
Items C01 to P4-09 name the flags of the retired as-designed profile (`AURALIS_P4_*`); on the as-built board the
corresponding flags are `AURALIS_P4_AS_BUILT_*` (`_POWER_SENSE_` became `_USB_DETECT_`; the finger and battery flags do
not exist). The consolidated blocker register (P4-10, C11, P4-03 and the gating condition P4-01) is section 7 of that
document.

This register replaces the P1 register, which was removed from the working tree once this register restated every
item it needs (section "Items carried forward"); the P1 register and P1 integration document remain in the Git
history at commit `3437875`, and the P1 test record
([perfboard-p1-reconciliation-test-record.md](test-evidence/perfboard-p1-reconciliation-test-record.md)) is kept as
evidence. P1 evidence is not relabelled.

Status, 13 Dec 2026: firmware corrections are **implemented and verified on the host and by compilation only**.
No item below has been checked on an assembled board. Every "hardware confirmation" entry is **NOT RUN**.

Page numbers are the P4 manual's printed page numbers. "Firmware" means `firmware/esp32/auralis_model_d/` on branch
`fix/perfboard-p4-hardware-reconciliation`. Related documents:
[perfboard-p4-hardware-integration.md](perfboard-p4-hardware-integration.md),
[esp32-hardware-validation-guide.md](../setup-guides/esp32-hardware-validation-guide.md) (section "Perfboard P4").

## Severity and closure scale

Unchanged from the P1 reconciliation.

| Severity | Meaning |
|---|---|
| Critical | Wrong physiological values reach the model, or a person could be exposed to an unsafe condition |
| High | A safety margin depends on an unverified assumption, or results would be misinterpreted |
| Medium | Wrong or misleading documentation or bench expectation; no direct safety effect |
| Low | Editorial or naming |

| Closure | Meaning |
|---|---|
| Closed (software) | Firmware corrected and host-tested; nothing further is needed in software |
| Open (hardware) | Firmware is safe by default; a bench measurement or hardware change is still needed |
| Open (documentation) | The manual should be corrected in its next revision |
| Accepted | Recorded difference; no change needed |
| Blocker | Must be resolved by the hardware owner before the named function may be enabled |

## Hardware delta P1 → P4

The P4 manual changes one circuit and states one firmware requirement more precisely. Everything else was compared
page by page against the P1 manual and the firmware and is the same: pin map (D0–D10), I²C addresses and pull-ups,
ADS1115 channel assignment, EDA network and formula, NTC network, battery divider, LED, button, motor driver.

| Subsystem | P1 manual | P4 manual | Classification | Firmware action |
|---|---|---|---|---|
| USB detect divider | R10 68 kΩ / R11 100 kΩ, 2.98 V at 5 V | R10 **200 kΩ** / R11 **330 kΩ**, 3.11 V at 5 V (p. 2, 4, 10, 29, 31) | firmware configuration + physical verification | none to the logic; no internal pull permitted (P4-01) |
| Motion module | "MPU6500" (WHO_AM_I 0x70) | GY-521 "MPU6500, sold as MPU6050"; accept WHO_AM_I **0x70 or 0x68** (p. 3 U12, 4, 28, 31) | firmware behaviour | device-specific driver (P4-02) |
| Battery / charger | U10: charge ≤ 1C | U10: label 550 mAh, cell size suggests 250–350 mAh, fixed ~380 mA charge may exceed 1C; charge only while watched (p. 3, 29, 30) | safety blocker | none; charging stays unauthorised (P4-03) |
| Stage 5 bench table | A0 ≈ 2.54 V "R3/R4 swapped" | same text (p. 28) | documentation | none; ambiguity recorded (P4-04) |
| PPG module | MAX30100 on header | MAX30100 on a flying lead (p. 11, 28) | physical verification | none (P4-06) |
| Unresolved items | U1–U14 | U7, U8, U10, U11, U12, U14, U15 open; U1–U6, U9, U13 resolved from photos (p. 3) | owner decision | none (C27) |
| Identity | rev P1 | rev P4 (all footers); PDF metadata title still "(rev P1)" | firmware configuration | new identity `xiao_esp32c3_p4` / `perfboard_p4`, protocol 1.2 code 4 (C01, P4-09) |

## Summary

| # | Topic | Severity | Closure |
|---|---|---|---|
| C01 | Hardware identity (P4 vs P1 vs Rev C) | High | Closed (software); Open (documentation: metadata title) |
| C02 | EDA topology and conversion equation | Critical | Closed (software); Open (hardware) |
| C03 | EDA zero step under the series-sense topology | Critical | Closed (software); Open (hardware) |
| C04 | ADS1115 input loading and effective resistor values | High | Open (hardware) |
| C05 | AIN3 reference assumption | High | Closed (software); Open (hardware) |
| C06 | Settling time (30 ms) | Medium | Accepted (provisional); Open (hardware) |
| C07 | Short-circuit bench expectation ("0 k") | Medium | Open (documentation) |
| C08 | Excitation order and pulsing in sketch S3 | High | Accepted (bench sketch only); Open (documentation) |
| C09 | Finger EDA | Medium | Closed (software) |
| C10 | Electrode current (7.7 µA) | Medium | Open (hardware) |
| C11 | Motor gate: GPIO20 reset pull-up vs R14 100 kΩ; restart behaviour | Critical | Closed (software, after `setup()` only); **Blocker** (motor confirmation) |
| C12 | 2N7000 gate drive at 3.3 V | High | Open (hardware) |
| C13 | Motor PWM frequency and duty | High | Closed (software: compile-only); Open (hardware) |
| C14 | Boot buzz, low-battery buzz and the results-sheet "one buzz" | High | Closed (software); Open (documentation) |
| C15 | Strapping pins GPIO2, GPIO8, GPIO9 | High | Open (hardware) |
| C16 | GPIO21 status LED on UART0 TX | Low | Closed (software) |
| C17 | USB_DET divider margin | Medium | Superseded by P4-01 |
| C18 | Battery divider, charger, protection layers | High | Open (hardware); charging: **Blocker** (P4-03) |
| C19 | USB-powered operation and skin contact | Critical | Accepted (stricter project rule applies); Open (documentation) |
| C20 | I²C mixed-voltage pull-ups | Medium | Open (hardware) |
| C21 | NTC B value and divider | Low | Open (hardware) |
| C22 | Sensor drivers (MAX30100, MPU6500 / MPU6050) | Medium | Closed (software, P4-02) |
| C23 | Arduino core version | Low | Accepted (pinned 3.1.3) |
| C24 | Event button pull-up | Low | Accepted |
| C25 | Bench demonstration on a person (PPG fingertip) | High | Open (documentation) |
| C26 | Event-specific labels in the manual | Low | Open (documentation) |
| C27 | Unresolved build items U7, U8, U10, U11, U12, U14, U15 | Medium | Open (hardware) |
| P4-01 | USB_DET divider 200 k / 330 k: levels against VDD-dependent limits, leakage, strapping, partial power, internal pulls | High | Closed (software); Open (hardware): electrical margin not proven |
| P4-02 | Motion sensor identity: MPU6500 or MPU6050 | High | Closed (software); Open (hardware) |
| P4-03 | Cell capacity vs the fixed ~380 mA charger | Critical | **Blocker** (charging not authorised) |
| P4-04 | Stage 5 "A0 ≈ 2.54 V means R3/R4 swapped" | Medium | Open (documentation) |
| P4-05 | Frozen motion output: detection latency | Low | Accepted (documented limitation) |
| P4-06 | MAX30100 on a flying lead | Low | Open (hardware) |
| P4-07 | Bench sketches S5 / S6 at 20 kHz, boot buzz | Medium | Accepted (bench sketches only); see C13, C14 |
| P4-08 | "Firmware unchanged" statement for the new divider | Low | Accepted with a condition (P4-01) |
| P4-09 | PDF metadata title "(rev P1)" | Low | Open (documentation) |
| P4-10 | Battery-voltage divider not fitted (as built) | Critical | Closed (software: fail closed, `not_fitted`); **Blocker** (monitoring on this board) |
| P4-11 | Damaged pads GPIO6, GPIO7 (stuck 3.3 V) and GPIO21 (stuck 0 V) | High | Closed (software); Open (hardware) |
| P4-12 | Status LED moved to GPIO2, a strapping pin | Medium | Closed (software); Open (hardware: level at reset) |
| P4-13 | I²C moved to GPIO5 / GPIO10 (former finger EDA pins) | Medium | Closed (software); Open (hardware: R5/R6 disconnected) |
| P4-14 | Finger EDA unavailable | Low | Closed (software) |
| P4-15 | Hand-over: "the firmware formula assumes the opposite divider orientation" | Medium | Closed (already implemented; re-verified) |
| P4-16 | Hand-over motor PWM 20 kHz / 8-bit; "drain < 0.3 V" criterion | High | Accepted (bench sketch only, not adopted); C11 **Blocker** unchanged |
| P4-17 | Button held at power-up on battery: GPIO8 and GPIO9 both LOW | Medium | Open (hardware: boot check) |

## Items carried forward from P1 (C01–C27)

Each item of the P1 register was re-read against the P4 manual and is restated here in full with P4 page numbers,
so this register stands on its own (the P1 register was removed from the working tree after this reconciliation; it
remains in the history at commit `3437875`). Apart from the content changes stated per item, the only change is the
identifier rename `P1` → `P4` in firmware (`AURALIS_P4_*`, `EDA_P4_*`, `p4SafeStateInit`, `eda_fe_p4_config`), host
tests and mutation names.

### C01. Hardware identity: P4 perfboard vs P1 vs Rev C

- **Manual:** cover and every footer: revision P4, 12 Dec 2026. p. 1: the DevKit breadboard v0.3 and the Rev C custom
  PCB are separate revisions. p. 2: P1–P3 used the 68 k / 100 k USB divider. The PDF metadata title says "(rev P1)"
  (P4-09).
- **Firmware before:** profile `AURALIS_HW_P1`, board `xiao_esp32c3_p1`, revision `perfboard_p1`, BLE code 3.
- **Intended behaviour:** P4 replaces P1 as the only active perfboard. Four identities stay distinct: DevKit
  breadboard v0.3 (legacy), generic XIAO (compile profile), perfboard P4 (current), custom PCB Rev C (future, not
  implemented). P1 is retired like the earlier provisional Rev C perfboard profile.
- **Software correction:** profile `AURALIS_HW_P4`, board `xiao_esp32c3_p4`, revision `perfboard_p4`, pin profiles
  `perfboard_p4_provisional` / `perfboard_p4_wiring_confirmed`, flags `AURALIS_P4_*` (all default 0). Any
  `AURALIS_HW_P1` / `AURALIS_P1_*` definition is a compile error with a migration message (no alias; a flag defined
  as 0 is also refused): P1 confirmations do not carry over, because P4 is a different assembly and every flag must
  be confirmed again on it. `firmware_build.py --board xiao_esp32c3_p1` is refused with a migration message naming
  `--board xiao_esp32c3_p4` and commit `3437875`. BLE protocol **1.2** adds board / revision code **4**; code 3 (P1)
  and code 2 (Rev C) stay decodable and are never reused. The backend refuses codes 2 and 3 at admission
  (`retired_hardware_profile`) in every protocol minor. Firmware 0.5.0 → **0.6.0**.
- **Evidence:** `test_perfboard_hardware.py` (`BoardConfigGuards`: 14 `retired_p1_*` cases;
  `HardwareProbe.test_retired_board_id_is_refused_without_alias` for Rev C and P1; `P4ProfileIdentity`);
  `test_ble_communication.py` (`test_p4_codes_are_new_and_old_codes_unchanged`,
  `test_protocol_1_1_records_still_decode`, `test_historical_1_1_client_rejects_p4_identity_explicitly`); backend
  `test_ble_compatibility.py` (`test_retired_p1_profile_is_rejected_in_every_minor`,
  `test_p4_codes_did_not_exist_before_v1_2`); mutants `retired_p1_profile_accepted`,
  `p4_reports_the_retired_p1_identity`, `p1_board_id_without_migration_message`, `p4_reuses_retired_board_code_3`,
  `p4_reuses_retired_revision_code_3`, `protocol_minor_not_bumped_for_code_4`, backend M03.
- **Closure:** Closed (software); Open (documentation: P4-09).

### C02. EDA topology and conversion equation

- **Manual (P4):** p. 2 (decision table), p. 3 U11, p. 12 (schematic C), p. 28 (Stage 5, sketch S3). Topology and
  formula identical to P1: `EXC_W (GPIO3) → R3 100 kΩ → E1 ~ skin ~ E2 = node (AIN0, C2 10 nF) → R4 330 kΩ → RET_W
  (GPIO4)`; R_skin = 330 k × (V_A3 − V_A0)/V_A0 − 100 k.
- **Firmware:** series-sense conversion unchanged (identifiers renamed). The P4 Stage 5 bench values (p. 28, p. 31)
  equal the P1 values to the printed precision.
- **Evidence:** `perfboard_tests.c conversion` (35 checks); `P4IndependentFixtures` (exact fractions, 0.5 mV);
  mutants `p4_formula_reversed_superseded_ratio`, `p4_resistor_placement_swapped`, `p4_r_exc_ignored`.
- **Closure:** Closed (software); Open (hardware: known-resistor sweep, validation guide P4-E2).

### C03. EDA zero step under the series-sense topology

- **Manual (P4):** not addressed (sketch S3, p. 28, has no zero step; its open threshold is V_A0 > 5 mV).
- **Firmware before the P1 reconciliation:** a 3 s zero step averaged the divider conductance with the electrodes open
  and subtracted it in µS. With this topology the open node is ~0 V, so that quantity is NaN or huge.
- **Behaviour:** the zero step measures the open-electrode **node voltage** (RET low level plus ADC offset, ~0 V) and
  subtracts it from the node voltage before the conversion. It is accepted only if |V_open| ≤ 2 mV (16 LSB);
  otherwise the firmware repeats it, at most 3 times in a row; after the third consecutive rejection the wrist
  excitation is released (all electrode pins high-impedance) and the device stays in the startup state (no inference,
  no alert) until an explicit `z` command. A new zero step never reuses the previous offset.
- **Threshold rationale (calculated, not measured):** 2 mV on the open node corresponds to a ~544 MΩ leakage path
  between EXC and the node (an apparent 0.0018 µS, 27× below the 0.05 µS contact limit). Left uncorrected, a 2 mV
  offset changes R by about −1.0 % at 4.7 MΩ and −0.5 % at 100 kΩ.
- **Evidence:** `p4_zero_acceptance_limits`, `p4_zero_offset_correction_reduces_ret_offset_error` (1.2 mV RET offset
  at 4.7 MΩ: 0.56 % error uncorrected, 0.08 % corrected); mutants `p4_zero_offset_not_subtracted`,
  `p4_any_zero_offset_accepted`; static check `test_zero_step_retries_are_bounded_and_release_the_excitation`;
  source mutants `zero_hold_keeps_excitation_on`, `zero_retries_unbounded`.
- **Hardware confirmation:** open-electrode node reading (P4-E1). **Uncertainty:** the 2 mV limit is an engineering
  choice. **Closure:** Closed (software); Open (hardware).

### C04. ADS1115 input loading and effective resistor values

- **Manual (P4):** not addressed.
- **Finding:** the zero step cannot remove the ADC input loading on this topology (the open node is ~0 V either way).
  Host model: an ADC shunt of 6 / 10 / 22 MΩ across the node raises the computed R by +11.0 / +6.6 / +3.0 % at 100 kΩ
  and +5.6 / +3.4 / +1.5 % at 4.7 MΩ; 1 % resistors give at most 3.0 % (100 kΩ) to 1.05 % (4.7 MΩ); ADC
  quantisation ≤ 0.064 % per LSB.
- **Behaviour:** the configured R_sense / R_exc are **effective** values from a known-resistor bench calibration;
  nominal 330 k / 100 k until then. No loading correction is guessed.
- **Severity:** High (systematic error of several percent in µS; the frozen model uses relative EDA features, so the
  effect on decisions is smaller, but it is not measured). **Hardware confirmation:** P4-E2 sweep.
  **Closure:** Open (hardware).

### C05. AIN3 reference assumption

- **Manual (P4):** p. 13 (schematic D), Stage 2 (p. 27): AIN3 tied directly to 3V3.
- **Assumption:** the EXC high level equals the AIN3 reading; a GPIO3 drop shows as a gain error (1 mV low: at most
  +0.16 % at 100 kΩ).
- **Software:** a reference conversion is required in every frame (never reused from an earlier frame); reference
  window 3.0–3.6 V (otherwise `no_supply`); ratiometric behaviour checked over 3.05–3.55 V.
- **Evidence:** `p4_reference_above_window_rejected`, `p4_reference_below_window_rejected`,
  `p4_reference_of_previous_frame_not_reused`, `p4_ratiometric_within_reference_window`; mutants
  `p4_reference_window_removed`, `stale_reference_reused_across_frames`.
- **Hardware confirmation:** 3V3, AIN3 and EXC_W high level under excitation (P4-E1). **Closure:** Closed (software);
  Open (hardware).

### C06. Settling time

- **Manual (P4):** p. 12 "wait ≥ 30 ms, then read A0, A3"; sketch S3 (p. 28) waits 40 ms.
- **Firmware:** 30 ms provisional settle after every excitation change (generation counter; earlier conversions are
  discarded). Wrist excitation is continuous, so this applies at start-up and after interlock events.
- **Analysis:** first-order model (node capacitance to (R_exc + R_skin) ∥ R_sense, 0 V to 0.5 LSB): worst 25.4 ms
  at 10 nF (around 2.2 MΩ), 30.5 ms at 12 nF (+20 % capacitor tolerance). Adequate for the nominal part, marginal at
  +20 %; kept without bench evidence. The skin / electrode capacitance is not modelled.
- **Evidence:** `p4_nominal_10nF_settles_within_30ms_model`; mutants `select_without_settle`,
  `conversion_accepted_during_settle`, `stale_generation_conversion_accepted`.
- **Hardware confirmation:** node step response with 2.2 MΩ and 4.7 MΩ fixtures (P4-E3). **Closure:** Accepted
  (provisional); Open (hardware).

### C07. Short-circuit bench expectation

- **Manual (P4):** p. 31 results sheet "Short (wire link) 2.533 V, 0 k".
- **Firmware:** a short is flagged `shorted` and produces no conductance; R_skin ≤ 0 is never reported as 0 Ω, and
  anything below 10 kΩ (above 100 µS) is out of range. Mutant `p4_short_clamped_not_flagged`.
- **Documentation correction:** "node 2.533 V; firmware reports SHORTED (no value)". **Closure:** Open (documentation).

### C08. Excitation order and pulsing in sketch S3

- **Manual (P4):** p. 28 sketch S3 (its comment still says "rev C topology") sets EXC HIGH before RET LOW, uses
  `pinMode(OUTPUT)` before setting the level, and pulses each channel once per second.
- **Firmware:** production keeps the `eda_excitation.h` invariants: RET LOW first, then EXC HIGH; latch set before the
  driver is enabled; read-back; break-before-make; continuous wrist excitation while permitted.
- **Severity:** High for anything beyond a bench sketch. **Software correction:** none; the sketch must not be merged.
- **Documentation correction:** note that S3 is a bench sketch and that production firmware gives a continuous (not
  pulsed) node voltage. **Closure:** Accepted (bench sketch only); Open (documentation).

### C09. Finger EDA

- **Manual (P4):** p. 12 (finger network), p. 30 (Stage 9 optional; "Production firmware keeps finger acquisition
  disabled"); S3 `FINGER=false`.
- **Firmware:** finger EDA disabled; the excitation module never receives the finger pins (`edx_pins f = { -1, -1 }`)
  whatever `AURALIS_P4_FINGER_EDA_CONFIRMED` says; the flag changes only the reported status. Never a model input.
- **Evidence:** `P4StaticSafety.test_finger_pins_are_never_given_to_the_excitation_module`; source mutant
  `finger_channel_excitable`. **Closure:** Closed (software).

### C10. Electrode current

- **Manual (P4):** p. 12 and p. 31: 3.3 V / 430 kΩ = 7.7 µA (limit 10 µA).
- **Independent value:** 7.674 µA (exact fraction 330/43 µA), a calculation assuming the EXC level is 3.3 V and
  nothing else drives the electrodes.
- **Hardware confirmation:** short-circuit current through a µA meter with resistor fixtures only, on battery
  (P4-E4); never with a person. **Closure:** Open (hardware).

### C11. Motor gate: GPIO20 reset pull-up vs R14

- **Manual (P4):** p. 4 "R14 100 kΩ gate pull-down (motor off at boot)"; p. 14 "R14 keeps Q1 off during boot"
  (R13 100 Ω series, R14 100 kΩ to GND, Q1 2N7000); p. 29 Stage 7 expects "0 V at boot" on the gate.
- **Finding:** after reset GPIO20 is U0RXD with the internal weak pull-up enabled (ESP32-C3 datasheet: "IE, WPU";
  R_PU 45 kΩ typical at 3.3 V / 25 °C, **no limits given**). 2N7000 V_GS(th) 0.8 / 2.1 / 3.0 V min / typ / max at
  I_D = 1 mA. With R14 = 100 kΩ the gate sits near 3.3 × 100/145 ≈ 2.27 V, inside the threshold range: the motor may
  conduct partially during reset and boot and, without a firmware correction, for the whole run. The manual's
  statement and the Stage 7 expectation are not true for this pin.
- **Severity:** Critical (uncommanded actuator current; battery drain; misleading haptics).
- **Software correction:** `p4SafeStateInit()`, called directly after `alertOutputInit()` in `setup()` of every P4
  build: GPIO20 becomes an input with the pull-up disabled and the pull-down enabled (gate ≈ 0 V); no output driver is
  enabled. When the motor is confirmed, the fail-closed actuator init drives it LOW instead.
- **Not covered by software:** the interval from reset to `setup()` (ROM, second-stage bootloader, application
  start-up; not measured).
- **Restarts (verified in source, ESP-IDF v5.3.2 `components/esp_system/port/soc/esp32c3/system_internal.c`):**
  `esp_restart_noos()` (panic handler, task-watchdog panic, brownout interrupt) resets the radio, UART, timers,
  SPI0/1, SYSTIMER and DMA before a CPU reset; **LEDC and the GPIO matrix are not reset**. In a motor-confirmed build a
  crash while the motor is on can leave the PWM routed to GPIO20 until `alertOutputInit()` runs again. A power-on or
  RTC-watchdog system reset restores the reset state above. Whether the ROM or bootloader re-selects U0RXD during a
  CPU-reset boot was not verified.
- **Hardware mitigation (PROPOSED, not approved; a decision for the hardware owner):** a smaller R14 or a gate pin
  without a reset pull-up. Gate voltage with the reset pull-up, V = 3.3 · R14 / (R14 + R_PU):

  | R14 | R_PU 45 kΩ (typ) | R_PU 30 kΩ (assumed low) | R_PU 60 kΩ (assumed high) |
  |---|---|---|---|
  | 100 kΩ (as documented) | 2.28 V | 2.54 V | 2.06 V |
  | 10 kΩ | 0.60 V | 0.83 V | 0.47 V |
  | 4.7 kΩ | 0.31 V | 0.45 V | 0.24 V |

  The 30 / 60 kΩ columns are assumptions. 10 kΩ is marginal against the 0.8 V minimum threshold if R_PU is low;
  4.7 kΩ keeps the margin and costs 0.70 mA while the gate is driven high.
- **Blocker:** the motor must not be confirmed (`AURALIS_P4_MOTOR_CONFIRMED`; as built:
  `AURALIS_P4_AS_BUILT_MOTOR_CONFIRMED`) or operated until the hardware owner
  has measured the gate during power-on, reset, boot, USB flashing and a forced panic (motor disconnected or replaced
  by a resistor) and decided on the mitigation. **This reconciliation authorises no motor operation.**
- **Evidence:** `P4StaticSafety` (call order, pull-down, no driver enabled); source mutant `motor_gate_left_pulled_up`.
- **Closure:** Closed (software, after boot); **Blocker** (motor confirmation).

### C12. 2N7000 gate drive at 3.3 V

- **Manual (P4):** p. 3 U8, p. 14 (V_GS(th) up to 3 V, "marginal"), p. 29 Stage 7 ("> 0.5 V at 100 %: 2N7000
  under-driven").
- **Firmware:** unchanged; the motor stays disabled until confirmed.
- **Hardware confirmation:** Stage 7 drive test; drain current at the approved duty; consider a logic-level FET.
  **Closure:** Open (hardware).

### C13. Motor PWM frequency and duty

- **Manual (P4):** p. 14 "PWM ≈ 65 %"; sketches S5 and S6 (p. 29) use 20 kHz, 8 bit (P4-07).
- **Firmware:** `AURALIS_P4_MOTOR_PWM_HZ` / `_DUTY_PERMILLE` have no defaults; 1000 Hz / 650 ‰ appear only as
  compile-only test values and are **not approved**; build manifests label them `compile_only_override`. The 20 kHz of
  the bench sketches is not adopted.
- **Hardware confirmation:** approved frequency and duty for the fitted motor. **Closure:** Closed (software:
  compile-only); Open (hardware).

### C14. Boot buzz, low-battery buzz and the results-sheet "one buzz"

- **Manual (P4):** p. 29 sketch S6 buzzes at boot ("XIAO boots: one buzz") and on low battery; p. 31 "Boot on
  battery: one buzz".
- **Firmware:** the actuator is commanded only by the alert manager, only when monitoring is ready; never on boot, low
  battery or USB; low battery inhibits the actuator.
- **Documentation correction:** with production firmware the expected result is **no buzz** at boot.
- **Evidence:** `P4StaticSafety.test_no_motor_behaviour_from_the_manual_sketches`. **Closure:** Closed (software);
  Open (documentation).

### C15. Strapping pins GPIO2, GPIO8, GPIO9

- **Manual (P4):** p. 14 and p. 27 (strapping note: "If the board fails to boot with the battery switch OFF on USB,
  note it and boot with SW2 ON").
- **Datasheet (ESP32-C3 v2.5, Tables 3-1, 3-3):** GPIO2 and GPIO8 float at reset, GPIO9 has a weak pull-up. SPI boot:
  GPIO9 = 1, GPIO8 any value; joint download boot: GPIO9 = 0 with GPIO8 = 1. GPIO2 does not select the boot mode
  (note 2) but a high level is recommended against glitches. VIH / VIL = 0.75 / 0.25 × VDD.
- **Finding:** GPIO2 carries VBAT/2 = 1.70–2.10 V, between VIL and VIH at VDD 3.3 V: its strapped level is undefined
  (the datasheet recommends high). GPIO8: set only by the USB_DET divider, 0 V on battery and ≈ 3.1 V on USB; analysis
  in P4-01. GPIO9: the button or the XIAO BOOT button held at reset selects download boot (with USB connected, GPIO8 is
  high; on battery only, the combination is unsupported).
- **Firmware:** these pins are inputs only, never driven; the compile-time approval list fails the build if an
  assignment changes. Firmware cannot change a boot-mode selection.
- **Hardware confirmation:** boot on battery and on USB, with and without the button, at 3.4 V and 4.2 V; levels at
  reset (P4-P2). **Closure:** Open (hardware).

### C16. GPIO21 status LED on UART0 TX

- **Manual (P4):** p. 14 and p. 27: LED flickers at boot (GPIO21 is UART0 TX).
- **Finding:** after the boot log the TX pin idles HIGH, so an unconfirmed LED would stay lit for the whole run.
- **Software correction:** `p4SafeStateInit()` releases GPIO21 to a high-impedance input without pulls when the LED is
  not confirmed. The boot-log flicker remains. **Closure:** Closed (software).

### C17. USB_DET divider margin

Superseded by P4-01 (the divider changed).

### C18. Battery divider, charger and protection layers

- **Manual (P4):** p. 2 (only one protection layer, the cell's PCM; "state this in any IEC description"), p. 3 U10,
  p. 10 (R8/R9 200 kΩ, C4 100 nF; VBAT = 2 × V(D0); cutoff 3.40 V → 1.70 V), p. 29–30 (Stage 8).
- **Firmware:** unchanged (inhibit at 3.40 V, release 3.50 V held 10 s; readings uncalibrated).
- **Closure:** Open (hardware: divider calibration, PCM presence); charging: **Blocker** (P4-03).

### C19. USB-powered operation and skin contact

- **Manual (P4):** p. 1 (electrodes touch skin only with USB unplugged), p. 5 ("laptop running on battery for any
  skin contact"), p. 9/10 ("USB-C from laptop (bench only)"), p. 28 (Stage 5 on USB with dummy loads; "never touch
  the electrodes while on USB").
- **Project rule (stricter, unchanged):** no person-connected USB-powered testing of any kind; no participant testing
  before IEC approval. Firmware excitation requires confirmed battery-only operation.
- **Closure:** Accepted (stricter rule); Open (documentation: remove the "laptop on battery" allowance on p. 5).

### C20. I²C mixed-voltage pull-ups

- **Manual (P4):** p. 2 and p. 11: R1/R2 2.2 kΩ to 3V3 override the MAX30100 module's 4.7 kΩ pull-ups to its 1.8 V
  rail; the module is now on a flying lead (P4-06).
- **Finding (calculation):** idle bus ≈ 2.82 V; about 0.32 mA per line flows back into the module's 1.8 V rail;
  combined sink current about 2.9 mA, near the 3 mA standard-mode limit.
- **Hardware confirmation:** bus levels, rise time at 400 kHz with the lead fitted, module 1.8 V rail under back-feed
  (P4-I). **Closure:** Open (hardware).

### C21. NTC

- **Manual (P4):** p. 2, p. 3 U14, p. 13 (R7 10 kΩ, C6 100 nF, B = 3950 assumed), p. 31.
- **Firmware:** same values (B 3950 provisional); model D does not use temperature; divider voltages agree with the
  manual (1.650 V at 25 °C … 1.143 V at 40 °C).
- **Hardware confirmation:** reference-thermometer calibration. **Closure:** Open (hardware).

### C23. Arduino core version

- **Manual (P4):** p. 5 and p. 27: "esp32 by Espressif ≥ 3.0".
- **Firmware:** builds are pinned to arduino-cli 1.6.0 and core 3.1.3 (GCC 13.2.0); other versions are refused by the
  build tool without `--allow-toolchain-mismatch`. **Closure:** Accepted (pinned 3.1.3).

### C24. Event button pull-up

- **Manual (P4):** p. 14 "internal pull-up + XIAO BOOT pull-up".
- **Firmware:** GPIO9 input without an internal pull (the XIAO BOOT pull-up sets the idle level); the button is enabled
  only with the wiring confirmed. **Closure:** Accepted.

### C22. Sensor drivers

- **Manual (P4):** p. 3 U12 "XIAO build must target MAX30100 + MPU6500/6050 (accept WHO_AM_I 0x70 or 0x68)";
  p. 4 "GY-521 module (MPU6500, sold as MPU6050)"; p. 28 Stage 3 "WHO_AM_I 0x70 or 0x68 (write down which)".
- **Firmware before:** MAX30100 unchanged and correct. The motion path wrote three registers without reading them back
  and accepted any identity; it was written for the MPU6500 only.
- **Correction:** new device-specific driver, P4-02. Severity raised from Low to Medium because the P1 statement
  "Closed (no change)" no longer holds for the motion sensor.
- **Closure:** Closed (software, P4-02).

### C25, C26

- **C25 (manual p. 31):** the results sheet again describes a bench demonstration with the PPG on a team member's
  fingertip. Unchanged: no prototype recording is study data before IEC approval; no person-connected USB-powered
  testing; this reconciliation performed no testing on any person.
- **C26 (manual p. 1, p. 31, every footer):** the manual names an external event, its stage and institutions. They are
  not reproduced in any repository file, identifier or commit message.

### C27. Unresolved build items

- **Manual (P4) p. 3:** open: U7 (SS12D00 ON position, Stage 8), U8 (2N7000 drive, C12), U10 (cell vs charger,
  P4-03), U11 (firmware EDA formula: implemented, C02), U12 (sensor drivers: implemented, C22 / P4-02), U14 (NTC B
  value, C21), U15 (LED size; mechanical only). Resolved from part photos: U1–U6, U9, U13.
- **Closure:** Open (hardware) for U7, U8, U10, U14, U15; U11 and U12 closed in software.

## New items (P4)

### P4-01. USB_DET divider 200 kΩ / 330 kΩ

- **Manual:** p. 2 ("Rev C and P1–P3: 68 k / 100 k → 2.98 V. 200 k / 330 k → 3.11 V at 5.0 V (2.97–3.27 V over
  4.75–5.25 V). No 68 k on hand. Digital input only: firmware unchanged, same holes"), p. 4 (R10 200 kΩ 5 %, R11
  330 kΩ 5 %), p. 10 (≈ 3.11 V on USB, 0 V on battery), p. 29 Stage 6 (3.0–3.3 V; "R10/R11 swapped would read
  ≈ 1.9 V"), p. 31 (3.11 V, 2.97–3.27 V).
- **Datasheet basis (ESP32-C3 datasheet v2.5):**
  - Table 5-4, DC characteristics, **specified at VDD 3.3 V and 25 °C only**: VIH 0.75 × VDD … **VDD + 0.3 V**;
    VIL −0.3 V … 0.25 × VDD; I_IH / I_IL ≤ 50 nA; internal pull-up / pull-down ~45 kΩ (typical only, no limits).
  - Table 5-2: recommended VDD 3.0–3.6 V. The XIAO's 3V3 regulator tolerance is not documented in the manual.
  - Table 5-1: the 3.6 V absolute maximum applies to the **power-supply pins**. The datasheet gives **no absolute
    maximum and no injection-current limit for an IO pin**; the only IO ceiling is VIH max = VDD + 0.3 V.
    (Corrected 13 Dec 2026: an earlier version of this item, and of the P1 analysis, compared GPIO8 with 3.6 V as if
    it were an IO rating. Staying below 3.6 V does not show that the input is within its limits.)
  - Table 3-1 / 3-3 / 3-4: GPIO8 is a strapping pin, **floating at reset** (input enabled, no internal pull). SPI boot
    accepts any GPIO8 value (GPIO9 = 1); joint download boot needs GPIO8 = 1 with GPIO9 = 0; GPIO8 also gates UART0
    ROM printing only when EFUSE_UART_PRINT_CONTROL is 1 or 2 (default 0: ignored).
- **Independent calculation (exact fractions, host test `P4UsbDetectDivider`):**

  | Case | Level at GPIO8 | Against the limits |
  |---|---|---|
  | VBUS 5.00 V, nominal | 3.113 V | 0.64 V above VIH (VDD 3.3 V) |
  | VBUS 5.25 V, worst high (R10 −5 %, R11 +5 %) | 3.391 V | VIH max = VDD + 0.3 V: 0.209 V below at VDD 3.3 V and below at 3.6 V, but **0.091 V above at VDD 3.0 V** (exceeded whenever VDD < 3.091 V) |
  | VBUS 4.75 V, worst low (R10 +5 %, R11 −5 %), 50 nA leakage | 2.838 V | HIGH over the whole VDD range (VIH ≤ 2.70 V) |
  | lowest VBUS that guarantees HIGH (worst resistors, leakage) | 3.77 / 4.14 / 4.52 V | at VDD 3.0 / 3.3 / 3.6 V |
  | VBUS 4.40 V (sagging cable / port), worst low with leakage | 2.628 V | HIGH only up to VDD ≈ 3.5 V; **not guaranteed at VDD 3.6 V** |
  | battery operation, VBUS node at 0 V | ≤ 6.5 mV (leakage × Rth) | LOW |
  | battery operation, VBUS node held up by back-feed | 0.646 × V_VBUS | LOW guaranteed only while the VBUS node stays below 1.16 V (VDD 3.0 V) |
  | R10 / R11 swapped, VBUS 5.00 V | 1.887 V | **between VIL and VIH: undefined** |
  | with the ~45 kΩ internal pull-down, VBUS 5.00 V | 0.826 V | **at VIL: not guaranteed HIGH; may read absent** |
  | with the ~45 kΩ internal pull-up, battery operation | 2.424 V | **below VIH: not guaranteed LOW** |
  | partial power: VBUS present, VDD ramping or collapsed | up to 3.391 V with VDD below it | current into the pin's protection structure ≤ VBUS / R10 = **27.6 µA** (VDD = 0 V); < 0.8 µA beyond VIH max at VDD 3.0 V |

  Source impedance (Thevenin) 124.5 kΩ nominal, 118–131 kΩ over tolerance (was 40.5 kΩ). The input is sampled every
  10 ms; the 330 kΩ / pin capacitance time constant is microseconds.
- **Boot and strapping:** because GPIO8 has no internal pull at reset, the divider alone sets the strapped value:
  0 V on battery, ≈ 3.1 V on USB. Normal boot (SPI boot) accepts either. Flashing over USB uses joint download boot,
  which needs GPIO8 = 1: with USB connected the divider provides it. Download mode on battery only (BOOT held, no
  USB) would strap GPIO8 = 0 with GPIO9 = 0, an unsupported combination; it is not a use case (no flashing without
  USB). ROM printing is unaffected with the default eFuse.
- **Partial-power behaviour:** while VBUS rises or falls slowly (plug-in, a sagging supply, a charger-only source)
  GPIO8 passes through the undefined band, and with VBUS below the guaranteed limit (3.77–4.52 V depending on VDD) it
  may read LOW although VBUS is present. The firmware is fail-safe for a toggling input (a HIGH reading inhibits at
  once; "absent" needs 2 s of continuous LOW, `power_safety.h`) but **cannot detect a steady low VBUS that reads LOW**.
  The USB-host check (USB Serial/JTAG SOF) still detects a connected host; a charger-only supply without data is not
  seen by it. During plug-in or a 3V3 collapse the pin can sit above VDD + 0.3 V; the current is limited by R10 to
  ≤ 27.6 µA, but the datasheet does not rate IO injection, so this is **bounded, not qualified**.
- **Finding:** with the input as the firmware configures it (no internal pull), the divider gives a valid HIGH at USB
  voltages over the whole VDD range and a valid LOW on battery when the VBUS node is at 0 V. It does **not** stay
  within the datasheet IO range in every tolerance case: at VDD below 3.091 V the worst-case level exceeds VDD + 0.3 V,
  and during partial power it exceeds VDD. **The electrical safety of the input is therefore not proven by this
  calculation.** The divider is ~3× weaker than the internal pulls, so **any internal pull on GPIO8 would defeat it**: a
  pull-down puts "USB present" at the VIL limit (the interlock could see USB as absent while a host is connected,
  which would permit excitation on USB), and a pull-up makes "battery only" undefined. A swapped R10/R11 gives an
  undefined level (1.887 V), the case the manual's Stage 6 check exists to catch.
- **Software correction:** none to the logic (`ps_note_usb` and its 2 s settle unchanged). The pin stays `INPUT`
  without a pull, with a comment naming this item. A static test fails if any line of the sketch that names
  `AURALIS_PIN_USB_DET` selects a pull (`INPUT_PULLUP`, `INPUT_PULLDOWN`, `gpio_pull*`, `gpio_set_pull_mode`), if the
  pin appears in a `gpio_config` mask, or if it is ever driven. The USB-host check remains the second, independent USB
  presence source. Firmware inhibition is not electrical isolation: the rule that no electrode touches a person while
  any cable is attached stays the controlling measure.
- **Hardware confirmation (P4-P1):** measure R10 and R11 before fitting (a swap reads ≈ 1.9 V on USB); the 3V3 rail
  of the assembled XIAO (VDD sets every limit above); GPIO8 with USB connected and disconnected, with a charger-only
  supply and at VBUS 4.4 V; the VBUS node and GPIO8 on battery only (back-feed); GPIO8 relative to 3V3 while
  plugging in and unplugging USB. Possible hardware mitigations for the owner to decide (not approved here): a larger
  R11 / R10 ratio change that keeps the worst-case level below VDD_min + 0.3 V while keeping HIGH at 4.4 V, or a
  series resistor at the pin.
- **Evidence:** `P4UsbDetectDivider` (10 tests: exact fractions for every row of the table above, including the
  VDD-dependent ceiling and thresholds, leakage, the battery-only condition, the injection bound and the swapped
  divider; the static pull and drive checks; unchanged `ps_note_usb` handling); mutant `usb_det_internal_pulldown`.
- **Uncertainty:** the DC limits are the datasheet's at 3.3 V and 25 °C; temperature and supply dependence beyond the
  0.75 / 0.25 × VDD scaling are not specified; internal pull values are typical only; the XIAO regulator's accuracy and
  any VBUS back-feed path are unknown until measured.
- **Closure:** Closed (software); **Open (hardware)**: the input's electrical margin is not proven.

### P4-02. Motion sensor identity: MPU6500 or MPU6050

- **Manual:** p. 3 U12, p. 4 (GY-521 sold as MPU6050, expected MPU6500), p. 11 (0x68, AD0 open), p. 28 Stage 3,
  p. 31 (WHO_AM_I 0x70 or 0x68; breadboard 0x70; accel Z ≈ +1 g flat).
- **Firmware before:** `mpuInit()` wrote PWR_MGMT_1 = 0x01, CONFIG, ACCEL_CONFIG = ±4 g and reported success without
  reading anything back and without checking WHO_AM_I. The samples were trusted from then on.
- **Findings (register maps, not bench):**
  1. The MPU6050 starts in **sleep** (PWR_MGMT_1 = 0x40 after reset), the MPU6500 does not (0x01). A write that is
     lost on the bus leaves the MPU6050 asleep: its data registers hold their last value, which looks like a still
     wrist, not a fault.
  2. ACCEL_CONFIG2 (0x1D, accelerometer filter) exists only on the MPU6500.
  3. A device reset (supply glitch) silently returns either part to ±2 g: the same motion would read as twice the
     acceleration with the old ±4 g scale.
  4. Any other identity (0x71 MPU9250, 0x73, 0x98, clones) has a different register behaviour; 0x00 / 0xFF is no
     device or a stuck bus.
- **Software correction:** `motion_sensor.h` (plain C99, host-testable; the sketch supplies register access and
  the clock):
  - identity first: only 0x70 (MPU6500) and 0x68 (MPU6050) are configured; anything else is never written to;
  - device reset, wake, CONFIG = 0x04, ACCEL_CONFIG = ±4 g, ACCEL_CONFIG2 = 0x04 on the MPU6500 only; every
    register **read back** before the sensor is declared ready; non-blocking waits (100 ms reset, 50 ms wake);
  - every sample re-reads ACCEL_CONFIG: a sample after a silent reset is rejected, never scaled wrongly;
  - identity, wake state and configuration re-verified every 1 s;
  - frozen output (50 identical raw samples) and persistent read errors (25 in a row) are faults;
  - recovery only for a sensor that configured correctly at boot, every 5 s, at most 10 attempts, then `lost`; a
    different supported model appearing is `lost` until reboot; a failed boot configuration is `absent`;
  - only validated samples reach the pipeline (`ip_push_motion`); motion stays a calibration check, never a model
    input; `imu_read_errors` counts read errors + rejected samples + faults.
- **Evidence:** `test/motion_tests.c` (simulated register-level device with fault injection; 57 checks in 4 groups);
  `MotionSensorHostGroups`, `MotionStaticSafety`; 22 motion mutants plus `unvalidated_motion_reaches_pipeline`,
  `unverified_motion_sensor_used`.
- **Hardware confirmation (P4-M0):** WHO_AM_I recorded; flat / flipped / 90° readings (p. 31) on both module types
  if both are available.
- **Closure:** Closed (software); Open (hardware).

### P4-03. Cell capacity vs the fixed ~380 mA charger

- **Manual:** p. 3 U10 (label 550 mAh; a 5.5 × 12 × 40 mm cell is more likely 250–350 mAh; "the XIAO's fixed
  ~380 mA charge may exceed 1C. Charge only while watched; stop if the cell passes ~40 °C or swells"), p. 5 (ceramic
  tile for supervised charging), p. 29 (XIAO charges at ~380 mA, watch the cell), p. 30 (charge ≤ 1C of the real
  capacity).
- **Finding:** the charge current is fixed by the XIAO module and the firmware cannot limit it. At 250–350 mAh,
  380 mA is 1.1–1.5C. The only electrical protection is the cell's own PCM (p. 2).
- **Blocker:** **charging of this cell is not authorised** by this reconciliation. The hardware owner must establish
  the real capacity (or fit a cell rated for ≥ 380 mA charge) before any charging. Firmware inhibits monitoring,
  excitation and the actuator whenever USB is present; it does not and cannot control charging.
- **Closure:** **Blocker**.

### P4-04. Stage 5 "A0 ≈ 2.54 V means R3/R4 swapped (old guide order)"

- **Manual:** p. 28 Stage 5 table (expected A0 ≈ 0.762 V with 1 MΩ across E1–E2).
- **Finding (calculation):** the statement is ambiguous, not simply wrong. 2.54 V is what the **old guide order**
  (EXC → 330 k → node → skin → 100 k → RET) gives with 1 MΩ (2.538 V). But on the P4 layout with correct parts,
  **a short across E1–E2 gives 2.533 V** as well (the results sheet's own short value, p. 31). A pure R3/R4 part
  swap on the P4 layout (330 k on the EXC side, 100 k to RET) gives 0.231 V with 1 MΩ and 0.767 V with a short.
  A reading near 2.54 V with a 1 MΩ fixture therefore means "the 1 MΩ is shorted, or the wiring follows the old
  guide", not specifically "R3/R4 swapped".
- **Documentation correction:** "A0 ≈ 2.54 V: the test resistor is shorted or bypassed, or the wiring follows the
  old guide order. A0 ≈ 0.23 V: R3 and R4 are swapped."
- **Evidence:** `test_a0_near_2v54_is_ambiguous_on_the_p4_layout` (exact fractions).
- **Closure:** Open (documentation).

### P4-05. Frozen motion output: detection latency

- **Finding:** a sensor whose data registers stop updating (configuration intact) is detected after 50 identical
  raw samples. At 50 Hz, up to 49 identical samples (< 1 s) reach the pipeline first. A sensor put to sleep is
  caught earlier by the 1 s re-verification (host: 760 ms in the injected case).
- **Effect:** motion is used only to judge whether the calibration period was still; a sub-second frozen stretch
  cannot change a decision. Recorded as a limitation.
- **Evidence:** `frozen_output_faults` (limit 49 asserted by `MotionSensorHostGroups`).
- **Closure:** Accepted (documented limitation).

### P4-06. MAX30100 on a flying lead

- **Manual:** p. 11 and p. 28 Stage 4 (6–8 cm silicone wires, SDA + SCL twisted with GND, glued for strain relief).
- **Effect:** more bus capacitance and a mechanical failure point. The firmware already treats a missing or
  disconnected MAX30100 as a sensor fault (FIFO integrity checks).
- **Hardware confirmation:** I²C rise time with the lead fitted (P4-I).
- **Closure:** Open (hardware).

### P4-07. Bench sketches S5 / S6

- **Manual:** p. 29: S5 and S6 use `ledcAttach(MOT, 20000, 8)`; S6 buzzes at boot ("one buzz") and runs the motor.
- **Firmware:** not adopted (C13, C14). The sketches are bench diagnostics, were never compiled by their author
  (p. 27), and must not be merged.
- **Closure:** Accepted (bench sketches only).

### P4-08. "Digital input only: firmware unchanged"

- **Manual:** p. 2.
- **Finding:** true for the logic, provided no internal pull is ever enabled on GPIO8 (P4-01). The condition is now
  enforced by a static test.
- **Closure:** Accepted with a condition.

### P4-09. PDF metadata title

- **Finding:** the PDF document-information title says "(rev P1)"; the cover and all 34 footers say rev P4, 12 Dec
  2026. P4 is authoritative.
- **Documentation correction:** update the metadata title in the next revision.
- **Closure:** Open (documentation).

## New items (P4 as built, firmware hand-over of 14 Dec 2026)

### P4-10. Battery-voltage divider not fitted

- **Finding:** the divider VBAT_SW – 200 k – GPIO2 – 200 k ∥ 100 nF – GND is not fitted; GPIO2 now drives the status
  LED. Battery voltage cannot be measured on this board.
- **Risk:** the battery-only interlock (C19, P4-01) needs a measured, adequate battery voltage. Treating the missing
  reading as zero, full or "unknown" would either fake a measurement or hide a permanent condition behind a
  temporary one.
- **Firmware correction:** battery state `not_fitted` (BLE code 5) and interlock reason `battery_not_fitted` (bit 6),
  distinct from `unknown` (temporary failure) and `low` (measured). Readings are refused and counted; the voltage is
  always null; the interlock is never released, so monitoring, normal-build excitation and the motor are
  permanently inhibited. DEVICE_INFO never announces `battery_voltage`. No bypass; the diagnostic resistor-bench
  excitation flag remains the only exception and still reports the reason. Validator, schema and gateway enforce it.
- **Closure:** Closed (software). **Blocker** for monitoring until a divider (on a pin that is neither GPIO2 nor a
  damaged pad) is fitted and confirmed, or an alternative interlock design is approved.

### P4-11. Damaged pads GPIO6, GPIO7 and GPIO21

- **Finding (reported):** D4 (GPIO6) and D5 (GPIO7) stay at 3.3 V and D6 (GPIO21) stays at 0 V whatever the firmware
  drives; reflow and cleaning did not help. Cause not known.
- **Firmware correction:** none of them may be assigned (`static_assert`); GPIO21 is released to input without pulls
  after boot. The ROM boot log drives U0TXD (GPIO21) during reset, which firmware cannot prevent.
- **Closure:** Closed (software). Open (hardware): whether the faults load the 3V3 rail, in particular GPIO21 while
  the boot log drives it high.

### P4-12. Status LED on GPIO2

- **Finding:** active HIGH, red LED through a reported 290 Ω (about 4.5 mA). The hand-over says the LED path does not
  pull GPIO2 down at reset; this is not measured. GPIO2 does not select the boot mode by itself (C15).
- **Firmware correction:** LED pin only under `AURALIS_P4_AS_BUILT_STATUS_LED_CONFIRMED`; level follows
  `AURALIS_STATUS_LED_ACTIVE_HIGH`; GPIO2 is never an ADC input.
- **Closure:** Closed (software); Open (hardware): GPIO2 level during reset and a normal boot with the LED fitted.

### P4-13. I²C on GPIO5 / GPIO10

- **Finding:** SDA GPIO5 (D3), SCL GPIO10 (D10), 2.2 kΩ to 3V3; scan finds 0x48, 0x57, 0x68. An earlier test sketch that
  called `pinMode()` on the bus pins after `Wire.begin()` read all zeros.
- **Firmware correction:** I²C pins exclusive (`i2c_pins_exclusive`); no `pinMode()` on them; a mutant adding one is
  killed.
- **Closure:** Closed (software); Open (hardware): confirm R5/R6 of the finger network are disconnected from the bus.

### P4-14. Finger EDA unavailable

- **Firmware correction:** finger pins `-1`; `AURALIS_P4_AS_BUILT_FINGER_EDA_CONFIRMED` is a compile error.
- **Closure:** Closed (software).

### P4-15. Hand-over statement on the EDA formula orientation

- **Finding:** the hand-over says the firmware formula assumes the opposite divider orientation. The repository
  firmware already uses R_skin = R4·(V_A3 − V_A0)/V_A0 − R3 (C02); the statement refers to an earlier sketch.
- **Verification:** the hand-over reading (A0 0.770 V, A3 3.294 V, 1 MΩ) gives 981,714.29 Ω; the opposite orientation
  gives 674 Ω; a 2.2 MΩ fixture vector passes within 0.1 %. Resistor values only.
- **Closure:** Closed.

### P4-16. Motor PWM 20 kHz / 8-bit and the drain criterion

- **Finding:** the Stage 7 bench sketch uses `ledcAttach(20, 20000, 8)` with a resistor load; the hand-over asks for a
  drain voltage under 0.3 V at full duty before a motor is attached.
- **Decision:** bench-sketch value (as P4-07), not adopted; the as-built profile has no frequency or duty default. A
  drain voltage under 0.3 V is necessary but not sufficient (reset behaviour C11, gate drive C12, motor current and
  ratings, flyback with the real motor, brown-out). The missing battery sense (P4-10) additionally keeps the motor
  inhibited in every normal build.
- **Closure:** Accepted (bench sketch only). C11 remains a **Blocker**.

### P4-17. Button held at power-up on battery

- **Finding:** GPIO8 reads LOW on battery (USB_DET); holding the event button holds GPIO9 LOW. GPIO8 = GPIO9 = 0 is
  not a valid ESP32-C3 strapping combination, so the board may fail to start (the hand-over describes the USB case:
  holding the button enters the bootloader).
- **Closure:** Open (hardware): boot check without USB, once a battery-side supply is approved (P4-03). See also
  P4-01 ("Boot and strapping"), which records the same strapping combination for download mode.

## Superseded statements in this repository

| Earlier statement | Where | Status |
|---|---|---|
| Perfboard P1 is the current target; `AURALIS_HW_P1`, `xiao_esp32c3_p1`, `perfboard_p1` | firmware, tools, docs up to commit `3437875` | Superseded by P4; refused by the build; BLE code 3 refused at admission |
| USB_DET 68 kΩ / 100 kΩ, 2.976 V | P1 documents, `board_config.h` comment | Superseded by 200 kΩ / 330 kΩ (P4-01) |
| "MPU6500" as the only motion device; motion configuration written without read-back | sketch, P1 documents | Superseded by `motion_sensor.h` (P4-02) |
| BLE protocol 1.1 as the current protocol | firmware, reference client 1.1.0, backend | Superseded by 1.2 (code 4); 1.1 vectors kept byte-exact as historical |
| Perfboard P4 as designed is the current target; `AURALIS_HW_P4`, `xiao_esp32c3_p4`, `perfboard_p4`; I²C GPIO6/7, LED GPIO21, battery sense GPIO2 | firmware, tools, docs up to commit `72ed46a` | Superseded by the as-built profile (P4-10 to P4-14); refused by the build; BLE code 4 refused at admission |
| BLE protocol 1.2 as the current protocol; firmware 0.6.0; reference client 1.2.0 | firmware, client, backend up to `72ed46a` | Superseded by 1.3 (code 5, `not_fitted`), 0.7.0, 1.3.0; 1.2 vectors kept byte-exact as `ble_protocol_vectors_v1_2_historical.json` |

The superseded P1 design documents (`perfboard-p1-hardware-integration.md`,
`perfboard-p1-assembly-manual-correction-register.md`) were removed from the working tree; they remain in the Git
history at commit `3437875` (`git show 3437875:documentation/system-architecture/<file>`). Kept unchanged as
evidence: the P1 test record, the protocol 1.1 golden vectors
(`firmware/esp32/verification/ble_protocol_vectors_v1_1_historical.json`) and the decoding of BLE code 3.
