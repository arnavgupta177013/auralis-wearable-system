# Perfboard P1 assembly manual: correction and reconciliation register

Source reviewed: *Auralis Perfboard Assembly Manual (rev P1)*, XIAO ESP32-C3 build, dated 11 Dec 2026, 33 pages,
SHA-256 `23590e9f9d416edd4c259dc0bb10a34e942f1e2eccce681fb8ffb42f24d4cd2e`. The PDF is kept outside the repository
and has not been modified. This register records every point where the manual, the firmware and the safety rules of
this project disagree or need a decision, and what was done about each one.

Status, 11 Dec 2026: firmware corrections are **implemented and verified on the host and by compilation only**.
No item below has been checked on an assembled board. Every "hardware confirmation" entry is **NOT RUN**.

Page numbers are the manual's printed page numbers. "Firmware" means `firmware/esp32/auralis_model_d/` on branch
`fix/perfboard-p1-hardware-reconciliation`. Related documents:
[perfboard-p1-hardware-integration.md](perfboard-p1-hardware-integration.md),
[esp32-hardware-validation-guide.md](../setup-guides/esp32-hardware-validation-guide.md) (section "Perfboard P1").

## Severity and closure scale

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

## Summary

| # | Topic | Severity | Closure |
|---|---|---|---|
| C01 | Hardware identity (P1 vs Rev C) | High | Closed (software); Open (documentation) |
| C02 | EDA topology and conversion equation | Critical | Closed (software); Open (hardware) |
| C03 | EDA zero step under the P1 topology | Critical | Closed (software); Open (hardware) |
| C04 | ADS1115 input loading and effective resistor values | High | Open (hardware) |
| C05 | AIN3 reference assumption | High | Closed (software); Open (hardware) |
| C06 | Settling time (30 ms) | Medium | Accepted (provisional); Open (hardware) |
| C07 | Short-circuit bench expectation ("0 k") | Medium | Open (documentation) |
| C08 | Excitation order and pulsing in sketch S3 | High | Accepted (bench sketch only); Open (documentation) |
| C09 | Finger EDA | Medium | Closed (software) |
| C10 | Electrode current (7.7 µA) | Medium | Open (hardware) |
| C11 | Motor gate: GPIO20 reset pull-up vs R14 100 kΩ; restart behaviour | Critical | Closed (software, after `setup()` only); Open (hardware: proposed mitigation not approved) |
| C12 | 2N7000 gate drive at 3.3 V | High | Open (hardware) |
| C13 | Motor PWM frequency and duty | High | Closed (software: compile-only); Open (hardware) |
| C14 | Boot buzz, low-battery buzz and the results-sheet "one buzz" | High | Closed (software); Open (documentation) |
| C15 | Strapping pins GPIO2, GPIO8, GPIO9 | High | Open (hardware) |
| C16 | GPIO21 status LED on UART0 TX | Low | Closed (software) |
| C17 | USB_DET divider margin | Medium | Open (hardware) |
| C18 | Battery divider, charger, protection layers | High | Open (hardware) |
| C19 | USB-powered operation and skin contact | Critical | Accepted (stricter project rule applies); Open (documentation) |
| C20 | I²C mixed-voltage pull-ups | Medium | Open (hardware) |
| C21 | NTC B value and divider | Low | Open (hardware) |
| C22 | Sensor drivers (MAX30100, MPU6500) | Low | Closed (no change) |
| C23 | Arduino core version | Low | Accepted (pinned 3.1.3) |
| C24 | Event button pull-up | Low | Accepted |
| C25 | Bench demonstration on a person (PPG fingertip) | High | Open (documentation) |
| C26 | Event-specific labels in the manual | Low | Open (documentation) |
| C27 | Unresolved build items U1–U14 | Medium | Open (hardware) |

## Items

### C01. Hardware identity: P1 perfboard vs Rev C

- **Manual:** cover and p. 2 (reconciliation table). The board is the XIAO ESP32-C3 perfboard, rev P1. "Rev C" in the
  manual names the planned custom PCB and its earlier pin-map document. Sketch S3's comment says "rev C topology"
  (p. 27).
- **Firmware before:** profile `AURALIS_HW_REVC`, board id `xiao_esp32c3_revc`, hardware revision `rev_c`, described
  as the "Rev C perfboard".
- **Intended P1 behaviour:** three distinct identities. ESP32 DevKit breadboard v0.3 (legacy); XIAO ESP32-C3
  perfboard P1 (current); custom PCB "Rev C" (future, from January 2027; not implemented).
- **Severity:** High. Evidence and confirmations recorded under one name would be applied to another board.
- **Software correction:** new profile `AURALIS_HW_P1`, board `xiao_esp32c3_p1`, hardware revision `perfboard_p1`,
  pin profiles `perfboard_p1_provisional` / `perfboard_p1_wiring_confirmed`, flags `AURALIS_P1_*`. Every
  `AURALIS_HW_REVC` / `AURALIS_REVC_*` definition is a compile error with a migration message (no alias, and a flag
  defined as 0 is also refused). `firmware_build.py --board xiao_esp32c3_revc` is refused with a migration message.
  BLE protocol 1.1 adds board / revision code 3 and keeps code 2 for decoding earlier records. Firmware version
  0.4.0 → 0.5.0.
- **Hardware confirmation:** none needed for the naming itself.
- **Documentation correction:** the manual should call the perfboard "P1" everywhere (S3 comment "rev C topology").
- **Evidence:** `test_perfboard_hardware.py` (`BoardConfigGuards` retired-profile cases, `P1ProfileIdentity`,
  `HardwareProbe.test_retired_board_id_is_refused_without_alias`); `test_ble_communication.py`
  (`test_protocol_1_0_records_still_decode`, `test_p1_codes_are_new_and_old_codes_unchanged`).
- **Uncertainty:** none.
- **Closure:** Closed (software); Open (documentation).

### C02. EDA topology and conversion equation

- **Manual:** p. 12 (schematic C), p. 3 item U11, p. 27 (Stage 5, sketch S3). Documented P1 design topology (schematic; not physically confirmed):
  `EXC_W (GPIO3) → R3 100 kΩ → E1 ~ skin ~ E2 = node (AIN0, C2 10 nF to GND) → R4 330 kΩ → RET_W (GPIO4)`;
  finger identical (R5/R6, C3, AIN2, GPIO5/GPIO10). Equation: R_skin = 330 k × (V_A3 − V_A0)/V_A0 − 100 k.
- **Firmware before:** assumed `EXC → 330 kΩ → node → skin → 100 kΩ → RET` and used
  R_skin = 1/(G_net − G_zero) − R_lower, i.e. R_upper·V/(V_ref − V) − R_lower. It also stated that the document's
  equation had an inverted ratio. **That statement was wrong for the documented P1 design topology** (manual schematic; not yet confirmed on the
  assembled board): the placement assumption was
  wrong, not the document's equation.
- **Effect if uncorrected:** with the P1 wiring, the superseded equation returns 444.5 kΩ for 100 kΩ, 91.1 kΩ for
  470 kΩ and negative values from 1 MΩ upward (host test `superseded_equation_does_not_recover_p1_resistors`). Most
  skin values would have been flagged invalid or grossly wrong.
- **Intended P1 behaviour:** series-sense conversion. The node current is V/R_sense; it flows through R_exc and the
  skin, so V_ref − V = I·(R_exc + R_skin) and R_skin = R_sense·(V_ref − V)/V − R_exc, G = 10⁶/R_skin µS. Derived
  independently; it agrees with the manual.
- **Severity:** Critical.
- **Software correction:** `eda_frontend.h` topology `EDA_TOPOLOGY_SERIES_SENSE` (computed in double from the frame
  sum): V ≤ 0 → `no_contact`; R_skin ≤ 0 (node above the short level 2.533 V) → `shorted`; V ≥ V_ref or non-finite →
  `out_of_range`; reference outside 3.0–3.6 V → `no_supply`; existing 0.05 µS / 100 µS range rules. Nothing is
  clamped. The DevKit fixed divider (`EDA_TOPOLOGY_FIXED_DIVIDER`) is bit-identical to the previous arithmetic.
- **Hardware confirmation:** known-resistor bench sweep (validation guide P1-E2); R3 on the EXC side (C11) and R4 on
  the RET side (C13) as the manual's Stage 5 check says.
- **Documentation correction:** none for the equation. The manual's warning "A0 ≈ 2.54 V means R3/R4 swapped (old
  guide order)" matches the superseded placement (2.538 V at 1 MΩ; host-checked).
- **Evidence:** `perfboard_tests.c conversion` (35 checks: manual fixtures short … 4.7 MΩ and open, ADC codes, exact
  inverse, monotonicity, round trip 10 kΩ–20 MΩ, boundaries, reference window, configuration, superseded equation);
  `test_perfboard_hardware.py P1IndependentFixtures` (exact fractions vs the manual's bench table, within 0.5 mV);
  mutants `p1_formula_reversed_superseded_ratio`, `p1_resistor_placement_swapped`, `p1_r_exc_ignored`.
- **Uncertainty:** mathematical and quantised-synthetic only; physical accuracy unknown (C04, C05).
- **Closure:** Closed (software); Open (hardware).

### C03. EDA zero step under the P1 topology

- **Manual:** not addressed (sketch S3 has no zero step; its open threshold is V_A0 > 5 mV).
- **Firmware before:** a 3 s zero step averaged the divider conductance with the electrodes open and subtracted it
  in µS. On P1 the open node is ~0 V, so that quantity is NaN or huge: the zero step would never complete, or would
  subtract garbage.
- **Intended P1 behaviour:** the zero step measures the open-electrode **node voltage** (RET low level plus ADC
  offset, ~0 V) and subtracts it from the node voltage before the conversion. It is accepted only if |V_open| ≤
  2 mV (16 LSB); otherwise the firmware prints the reason and repeats the zero step, at most 3 times in a row: after
  the third consecutive rejection the wrist excitation is released (all electrode pins high-impedance) and the
  device stays in the startup state (no inference, no alert) until an explicit `z` command. A new zero step never
  reuses the previous offset.
- **Threshold rationale (calculated, not measured):** 2 mV on the open node corresponds to a leakage path of about
  544 MΩ between EXC and the node, i.e. an apparent 0.0018 µS, 27× below the 0.05 µS contact limit; the expected
  open reading (ADS1115 offset of a few LSB plus the GPIO4 low level at microamps) is well below 1 mV. A larger
  value indicates touching electrodes, leakage or a RET fault, so the step is repeated rather than subtracted. Left
  uncorrected, a 2 mV offset would change R by about −1.0 % at 4.7 MΩ and −0.5 % at 100 kΩ. Only frames with an in-window reference, enough settled conversions and no rail code count.
- **Severity:** Critical (monitoring could not start, or would start with a wrong offset).
- **Software correction:** `auralis_model_d.ino` zero step (P1 branch), `eda_series_zero_acceptable()`,
  `node_offset_v` in the configuration (validated: finite and ≤ 2 mV); DevKit zero step unchanged.
- **Hardware confirmation:** open-electrode node reading on the bench (P1-E1).
- **Evidence:** `p1_zero_acceptance_limits`, `p1_zero_offset_correction_reduces_ret_offset_error` (1.2 mV RET offset
  at 4.7 MΩ: 0.56 % error uncorrected, 0.08 % corrected); mutants `p1_zero_offset_not_subtracted`,
  `p1_any_zero_offset_accepted`; bounded retry: static check `test_zero_step_retries_are_bounded_and_release_the_excitation`,
  source mutants `zero_hold_keeps_excitation_on`, `zero_retries_unbounded` (static-contract detections).
- **Uncertainty:** the 2 mV limit is an engineering choice; a real board with leakage may need a different value.
- **Closure:** Closed (software); Open (hardware).

### C04. ADS1115 input loading and effective resistor values

- **Manual:** not addressed.
- **Firmware before:** the DevKit zero step removes the loading. On P1 it cannot: with open electrodes the node is
  ~0 V with or without the loading.
- **Model (host test, INFO):** an ADC shunt of 6 / 10 / 22 MΩ across the node raises the computed R by +11.0 / +6.6
  / +3.0 % at 100 kΩ and +5.6 / +3.4 / +1.5 % at 4.7 MΩ. 1 % resistors give at most 3.0 % (100 kΩ) to 1.05 %
  (4.7 MΩ). These are larger than the ADC quantisation (≤ 0.064 % per LSB).
- **Intended P1 behaviour:** the configured R_sense / R_exc are **effective** values from a known-resistor bench
  calibration; nominal 330 k / 100 k until then. No loading correction is guessed.
- **Severity:** High (systematic error of several percent in µS; the frozen model uses relative EDA features, so the
  effect on decisions is smaller, but it is not measured).
- **Software correction:** constants documented as effective values (`R_EDA_OHM`, `R_EDA_EXC_OHM` in the sketch).
- **Hardware confirmation:** P1-E2 sweep; fit effective R_sense and R_exc.
- **Closure:** Open (hardware).

### C05. AIN3 reference assumption

- **Manual:** p. 13 (schematic D), Stage 2 wire P03: AIN3 tied directly to 3V3.
- **Assumption:** the EXC high level equals the AIN3 reading. A GPIO3 drop shows as a gain error; host model: 1 mV
  low gives at most +0.16 % (100 kΩ).
- **Software correction:** per-frame reference conversion required (a reference from an earlier frame is never
  reused); reference window 3.0–3.6 V (otherwise `no_supply`); ratiometric behaviour checked 3.05–3.55 V.
- **Hardware confirmation:** measure 3V3, AIN3 and EXC_W high level under excitation (P1-E1).
- **Evidence:** `p1_reference_*`, `p1_ratiometric_within_reference_window`; mutants `p1_reference_window_removed`,
  `stale_reference_reused_across_frames`.
- **Closure:** Closed (software); Open (hardware).

### C06. Settling time

- **Manual:** p. 12 "wait ≥ 30 ms, then read A0, A3"; sketch S3 waits 40 ms.
- **Firmware:** 30 ms provisional settle after every excitation change (generation counter; conversions started
  earlier are discarded). Wrist excitation is continuous, so this applies at start-up and after interlock events.
- **Analysis:** first-order model, node capacitance to (R_exc + R_skin) ∥ R_sense, settling from 0 V to 0.5 LSB:
  worst 25.4 ms at 10 nF (around 2.2 MΩ), 30.5 ms at 12 nF (+20 % capacitor tolerance). 30 ms is adequate for the
  nominal part and marginal at +20 %. It is kept (not changed without bench evidence); the skin/electrode
  capacitance is not modelled.
- **Hardware confirmation:** node step response on the bench with 2.2 MΩ and 4.7 MΩ fixtures (P1-E3).
- **Evidence:** `p1_nominal_10nF_settles_within_30ms_model`; excitation mutants `select_without_settle`,
  `conversion_accepted_during_settle`, `stale_generation_conversion_accepted`.
- **Closure:** Accepted (provisional); Open (hardware).

### C07. Short-circuit bench expectation

- **Manual:** p. 30 results sheet: "Short (wire link) 2.533 V, 0 k".
- **Firmware:** a short is flagged `shorted` and produces no conductance; R_skin ≤ 0 is never reported as 0 Ω, and
  anything below 10 kΩ (above 100 µS) is out of the supported range.
- **Documentation correction:** expected result "node 2.533 V; firmware reports SHORTED (no value)".
- **Closure:** Open (documentation).

### C08. Excitation order and pulsing in sketch S3

- **Manual:** p. 27 sketch S3 sets EXC HIGH before RET LOW, uses `pinMode(OUTPUT)` before setting the level, and
  pulses each channel once per second; the probe check says "pulses to ≈ 0.76 V".
- **Firmware:** production keeps the invariants of `eda_excitation.h`: RET driven LOW first, then EXC HIGH; latch set
  before the driver is enabled; read-back; break-before-make; continuous wrist excitation while permitted.
- **Severity:** High for anything beyond a bench sketch (momentary reverse-polarity node and glitches).
- **Software correction:** none (production unchanged); the manual sketch must not be merged.
- **Documentation correction:** the manual should note that S3 is a bench sketch and that production uses RET-first
  ordering, so a continuous (not pulsed) node voltage is expected with production firmware.
- **Closure:** Accepted (bench sketch only); Open (documentation).

### C09. Finger EDA

- **Manual:** p. 12 (finger network), p. 29 (Stage 9, optional); S3 `FINGER=false`.
- **Firmware before:** finger pins became selectable when `..._FINGER_EDA_CONFIRMED` was set (acquisition was never
  scheduled).
- **Intended P1 behaviour:** finger EDA disabled; finger pins are high-impedance in every build.
- **Software correction:** the excitation module never receives finger pins (`edx_pins f = { -1, -1 }`) whatever the
  flag; the flag only changes the reported status. The finger channel is never a model input.
- **Evidence:** `P1StaticSafety.test_finger_pins_are_never_given_to_the_excitation_module`; source mutant
  `finger_channel_excitable`.
- **Closure:** Closed (software).

### C10. Electrode current

- **Manual:** p. 12 and p. 30: 3.3 V / 430 kΩ = 7.7 µA (limit 10 µA).
- **Independent value:** 7.674 µA (host INFO, exact fraction 330/43 µA). This is a calculation, not a measurement,
  and it assumes the EXC level is 3.3 V and nothing else drives the electrodes.
- **Hardware confirmation:** measure the short-circuit current through a µA meter with resistor fixtures only, on
  battery (P1-E4). Never with a person.
- **Closure:** Open (hardware).

### C11. Motor gate: GPIO20 reset pull-up vs R14

- **Manual:** p. 14 (schematic E) and p. 4 (parts): "R14 keeps Q1 off during boot"; R13 100 Ω series, R14 100 kΩ to
  GND, Q1 2N7000.
- **Finding:** after reset GPIO20 is U0RXD with the internal weak pull-up enabled (ESP32-C3 datasheet: pin 27
  U0RXD, "pin settings after reset: IE, WPU"; R_PU 45 kΩ typical at 3.3 V / 25 °C, **no minimum or maximum given**).
  2N7000 V_GS(th) 0.8 / 2.1 / 3.0 V min / typ / max at I_D = 1 mA (onsemi / Fairchild datasheet). With R14 = 100 kΩ the gate sits near 3.3 × 100/145 ≈ 2.27 V, inside the
  2N7000 threshold range (0.8–3.0 V). The motor may conduct partially during reset and boot, and — because the
  firmware never configures GPIO20 unless the motor is confirmed — **for the whole run** in a default build. The
  manual's statement is not true for this pin.
- **Severity:** Critical (uncommanded actuator current; battery drain; misleading haptics).
- **Software correction:** `p1SafeStateInit()`, called directly after `alertOutputInit()` in `setup()` of every P1
  build: GPIO20 becomes an input with the pull-up disabled and the pull-down enabled (gate ≈ 0 V); no output driver
  is enabled. When the motor is confirmed, the existing fail-closed actuator init drives it LOW instead.
- **Not covered by software:** the interval from reset to `setup()` (ROM, second-stage bootloader and application
  start-up; duration not measured). Firmware alone does **not** prevent gate activation in this interval.
- **Restarts (verified in source, ESP-IDF v5.3.2 `components/esp_system/port/soc/esp32c3/system_internal.c`):**
  `esp_restart_noos()`, used by the panic handler (including a task-watchdog panic) and the brownout interrupt,
  resets only the radio, UART, timers, SPI0/1, SYSTIMER and DMA before a CPU reset; **LEDC and the GPIO matrix are
  not reset**. In a motor-confirmed build a crash while the motor is on can therefore leave the PWM routed to GPIO20
  until `alertOutputInit()` runs again; a crash while it is off leaves the LOW latch. A power-on or RTC-watchdog
  system reset restores the reset state (pull-up, as above); if the supply collapses fully during a brownout, the
  power-on reset applies. Whether the ROM or bootloader re-selects the U0RXD
  function of GPIO20 during a CPU-reset boot (which would cut the PWM routing) was not verified. Bench check before
  any motor confirmation: force a panic with the motor on and record the gate.
- **Hardware mitigation (PROPOSED, not approved; a design decision for the hardware owner):** a smaller R14, or the
  gate on a pin without a reset pull-up. Gate voltage with the reset pull-up, V = 3.3 · R14/(R14 + R_PU):

  | R14 | R_PU 45 kΩ (typ) | R_PU 30 kΩ (assumed low) | R_PU 60 kΩ (assumed high) |
  |---|---|---|---|
  | 100 kΩ (as documented) | 2.28 V | 2.54 V | 2.06 V |
  | 10 kΩ | 0.60 V | 0.83 V | 0.47 V |
  | 4.7 kΩ | 0.31 V | 0.45 V | 0.24 V |

  The 30 / 60 kΩ columns are assumptions (the datasheet gives no limits). 10 kΩ is marginal against the 0.8 V
  minimum threshold if R_PU is low (and V_GS(th) falls with temperature); 4.7 kΩ keeps the margin. A smaller R14
  costs 0.33 mA (10 kΩ) or 0.70 mA (4.7 kΩ) while the gate is driven high, and slows nothing relevant at the PWM
  frequency. Neither value is approved. Required confirmation: gate voltage measured during power-on, reset, boot,
  USB flashing and a forced panic, on the assembled board, with the motor disconnected or replaced by a resistor.
- **Evidence:** `P1StaticSafety` (call order, pull-down, no driver enabled); source mutant `motor_gate_left_pulled_up`.
- **Uncertainty:** the internal pull-up value is unspecified beyond its typical value; every gate level here is
  computed, not measured.
- **Closure:** Closed (software, after boot); Open (hardware).

### C12. 2N7000 gate drive at 3.3 V

- **Manual:** p. 14 and p. 3 item U8: Vgs(th) up to 3 V; "marginal"; logic-level alternatives listed.
- **Firmware:** unchanged; the motor stays disabled until confirmed.
- **Hardware confirmation:** Stage 7 drive test; measure drain current at the approved duty; consider a logic-level
  FET.
- **Closure:** Open (hardware).

### C13. Motor PWM frequency and duty

- **Manual:** p. 14 "PWM ≈ 65 %"; sketch S5 and S6 (p. 28) use 20 kHz, 8 bit.
- **Firmware:** `AURALIS_P1_MOTOR_PWM_HZ` / `..._DUTY_PERMILLE` have no defaults; 1000 Hz / 650 ‰ appear only as
  compile-only test values and are not approved. The 20 kHz of the bench sketches is not adopted.
- **Hardware confirmation:** approved frequency and duty for the fitted motor (current, audible noise, heating).
- **Closure:** Closed (software: compile-only); Open (hardware).

### C14. Boot buzz, low-battery buzz and the results-sheet "one buzz"

- **Manual:** p. 28 sketch S6 buzzes at boot ("one buzz at boot = haptic OK") and on low battery; p. 28 Stage 8 and
  p. 30 results sheet expect "one buzz" at boot.
- **Firmware:** the actuator is commanded only by the alert manager (`setAlertOutput(am_service(...))`), only in
  the monitoring-ready state, never on boot, low battery or USB; low battery inhibits the actuator.
- **Software correction:** none needed; a static test now forbids any other actuator path.
- **Documentation correction:** with production firmware the expected result is **no buzz** at boot or power-on.
- **Evidence:** `P1StaticSafety.test_no_motor_behaviour_from_the_manual_sketches`.
- **Closure:** Closed (software); Open (documentation).

### C15. Strapping pins GPIO2, GPIO8, GPIO9

- **Manual:** p. 25 (Arduino setup note), p. 9/13 (schematics).
- **Datasheet (ESP32-C3, tables 3-1 and 3-3):** GPIO2 floating at reset; SPI boot needs GPIO2 = 1 (pull-up recommended
  for glitches) and GPIO9 = 1; download mode is GPIO2 = 1, GPIO8 = 1, GPIO9 = 0. VIH 0.75 × VDD = 2.475 V, VIL
  0.25 × VDD = 0.825 V.
- **Finding:** GPIO2 carries VBAT/2 = 1.70–2.10 V, between VIL and VIH: its strapping level is undefined. GPIO8
  (USB_DET 2.976 V on USB, 0 V on battery) and GPIO9 (button) can also select download mode in combination.
- **Firmware:** these pins are inputs only, never driven; the compile-time approval list fails the build if an
  assignment changes. Firmware cannot fix a boot-mode selection.
- **Hardware confirmation:** boot on battery and on USB, with and without the button, at 3.4 V and 4.2 V; record
  the levels at reset (P1-P2).
- **Closure:** Open (hardware).

### C16. GPIO21 status LED on UART0 TX

- **Manual:** p. 13 "LED flickers briefly at boot (GPIO21 is UART0 TX): normal".
- **Finding:** after the boot log the TX pin idles HIGH, so in a default build (LED unconfirmed, pin otherwise never
  touched) the LED would stay lit for the whole run.
- **Software correction:** `p1SafeStateInit()` releases GPIO21 to a high-impedance input without pulls when the LED
  is not confirmed (LED off). The boot-log flicker remains.
- **Closure:** Closed (software).

### C17. USB_DET divider margin

- **Manual:** p. 9 (R10 68 kΩ / R11 100 kΩ from 5 V).
- **Finding:** 5 V × 100/168 = 2.976 V against VIH 2.475 V: 0.5 V margin at 5.0 V, less with a low VBUS. A
  charger-only supply is not seen by the USB-host check.
- **Hardware confirmation:** USB_DET with USB connected / disconnected, charger-only supply, low VBUS (P1-P1).
- **Closure:** Open (hardware).

### C18. Battery divider, charger and protection layers

- **Manual:** p. 2 (one protection layer, the cell's PCM), p. 3 U10 (charge ≤ 1C of the real capacity, supervised),
  p. 9 (R8/R9 200 kΩ, C4 100 nF; VBAT = 2 × V(D0)).
- **Firmware:** interlock inhibit at 3.40 V, release 3.50 V held 10 s; readings uncalibrated.
- **Notes:** firmware inhibition is not electrical isolation; the cell PCM is the only electrical protection layer.
- **Hardware confirmation:** divider calibration against a multimeter at 3.3–4.2 V; XIAO charge current vs cell
  capacity; PCM presence (P1-P3).
- **Closure:** Open (hardware).

### C19. USB-powered operation and skin contact

- **Manual:** p. 1 "electrodes touch skin only with the USB cable unplugged"; p. 5 "laptop running on battery for any
  skin contact"; Stage 5 tests run on USB with dummy loads.
- **Project rule (stricter):** no person-connected USB-powered testing of any kind (a laptop on battery still connects
  the person to the host through USB). No participant testing before IEC approval.
- **Firmware:** excitation requires confirmed battery-only operation (power interlock); the bench-only configuration
  (`AURALIS_P1_BENCH_EXCITATION`, diagnostic builds) is for resistor fixtures only.
- **Documentation correction:** remove the "laptop on battery" allowance.
- **Closure:** Accepted (stricter project rule applies); Open (documentation).

### C20. I²C mixed-voltage pull-ups

- **Manual:** p. 11; R1/R2 2.2 kΩ to 3V3 override the MAX30100 module's 4.7 kΩ pull-ups to its 1.8 V rail.
- **Finding (calculation):** idle bus ≈ 2.82 V; about 0.32 mA per line flows back into the module's 1.8 V rail;
  combined sink current about 2.9 mA, near the 3 mA I²C standard-mode limit.
- **Hardware confirmation:** bus high and low levels, rise time at 400 kHz, module 1.8 V rail under back-feed
  (P1-I1). No firmware change.
- **Closure:** Open (hardware).

### C21. NTC

- **Manual:** p. 13 (R7 10 kΩ, C6 100 nF, B = 3950 assumed), p. 3 U14.
- **Firmware:** same values (B 3950 provisional); model D does not use temperature. Divider voltages agree with the
  manual (1.650 V at 25 °C … 1.143 V at 40 °C).
- **Hardware confirmation:** water-bath or reference-thermometer calibration.
- **Closure:** Open (hardware).

### C22. Sensor drivers

- **Manual:** p. 3 U12: the XIAO build must use MAX30100 and MPU6500 drivers.
- **Firmware:** unchanged (MAX30100 at 100 Hz, FIFO, 64 Hz resampling, integrity checks; MPU6500); no MAX30102 or
  LSM6DS3 driver. Expected I²C scan 0x48, 0x57, 0x68 (p. 26).
- **Closure:** Closed (no change).

### C23. Arduino core version

- **Manual:** p. 5 and p. 25: "esp32 by Espressif ≥ 3.0".
- **Firmware:** builds are pinned to arduino-cli 1.6.0 and core 3.1.3 (GCC 13.2.0); other versions are refused by
  the build tool without `--allow-toolchain-mismatch`.
- **Closure:** Accepted (pinned 3.1.3).

### C24. Event button pull-up

- **Manual:** p. 13 "internal pull-up + XIAO BOOT pull-up".
- **Firmware:** GPIO9 input without an internal pull (the XIAO board's BOOT pull-up sets the idle level); the button
  is enabled only with the wiring confirmed.
- **Closure:** Accepted.

### C25. Bench demonstration on a person

- **Manual:** p. 30: the PPG on a team member's fingertip for a live heart-rate display during a bench demonstration.
- **Project rule:** no prototype recording is study data before IEC approval; no person-connected USB-powered
  testing. Whether any non-study demonstration on a person is permitted is outside the scope of the firmware and
  must be decided under the approved protocol. This milestone performed no testing on any person.
- **Closure:** Open (documentation).

### C26. Event-specific labels in the manual

- **Manual:** title, footers and p. 30 name an external event and institutions.
- **Repository rule:** no event names in repository files, identifiers or commit messages. This register refers to
  them generically.
- **Closure:** Open (documentation).

### C27. Unresolved build items U1–U14

- **Manual:** p. 3. Perfboard type, header spacing, module pin orders, BAT pads, switch pairs, SS12D00 ON position,
  2N7000 drive (C12), motor part and current, cell and charge current (C18), firmware EDA formula (C02, now
  implemented), sensor drivers (C22), antenna, NTC B value (C21).
- **Closure:** Open (hardware), except U11 and U12 (closed in software).

## Superseded statements in this repository

| Earlier statement | Where | Status |
|---|---|---|
| "Rev C perfboard", `AURALIS_HW_REVC`, board `xiao_esp32c3_revc`, hw_revision `rev_c` | firmware, tools, docs up to commit 54f14a0 | Superseded by P1; refused by the build |
| Wrist network EXC – 330k – node – skin – 100k – RET | `eda_frontend.h`, `eda_excitation.h`, Rev C integration document | Wrong for the as-built board |
| "The reported equation has the voltage ratio inverted" | Rev C integration document §3, `CLAUDE.md`, `NOTES.md` | Wrong: the placement assumption was wrong |
| Zero step in µS on the switched topology | sketch | Replaced by the node-voltage offset |
| Finger channel selectable after its confirmation flag | sketch | Finger pins are never excited |
| "R14 keeps Q1 off during boot" | manual p. 14 | Not true with the GPIO20 reset pull-up (C11) |

The historical integration document is kept with a superseded notice:
[perfboard-rev-c-hardware-integration.md](perfboard-rev-c-hardware-integration.md).
