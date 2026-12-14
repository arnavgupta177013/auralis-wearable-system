# XIAO ESP32-C3 hardware validation guide (diagnostic firmware)

For the team member who has the perfboard prototype and runs the first tests of the Auralis firmware on a real
**Seeed Studio XIAO ESP32-C3**. You do not need the WESAD dataset or any research data. Every value you record goes
into [esp32-device-results-template.md](../system-architecture/test-evidence/esp32-device-results-template.md).

Background, test definitions and acceptance targets:
[esp32-deployment-and-validation.md](../system-architecture/esp32-deployment-and-validation.md).

> **Bench testing only.**
> - Nobody wears the device, and no person's signals are recorded. A USB-powered board is never worn.
> - No stress induction and no participant testing. These need IEC clearance and hardware safety authorisation first.
> - Flash the board only after the project lead has approved it for that board.
> - **Confirm the perfboard wiring (stage A) before the firmware is flashed onto the assembled perfboard.**
> - The diagnostic firmware cannot switch the alert LED or motor on. In the current XIAO configuration no alert pin is
>   configured at all.
> - Model D detects the WESAD laboratory stressor. It is not a panic or anxiety detector and not a medical device.
> - Raw serial logs stay on your computer in `firmware/esp32/evidence/`, which git ignores. Share only the parser
>   summary and the filled template.

## What each stage needs

| stage | what it tests | hardware | approvals |
|---|---|---|---|
| A | perfboard wiring confirmation | perfboard **unpowered**, multimeter (continuity), photos | none (no power) |
| 0 | build on the PC | PC only | none |
| 1 | flash, boot, firmware identity | XIAO + USB-C data cable | flashing approval |
| 2 | model-level parity (`m`) | as stage 1 | as stage 1 |
| 3 | rule checks and end-to-end synthetic scenarios (`g`, `e`) | as stage 1 | as stage 1 |
| 4 | latency benchmarks (`b`) | as stage 1 | as stage 1 |
| 5 | MAX30100 and ADS1115/EDA diagnostics (`p`, `o`, `z`, `d`, `r`, `t`) | perfboard with all sensors, resistors, white and black card, multimeter | as stage 1, and stage A confirmed |
| 6 | physical faults (`f ...`) | as stage 5 | as stage 5; signal wires only, never power wires |
| 7 | continuous operation, 120 min (`s 120`) | as stage 5, on a desk | as stage 5 |
| 8 | reliability layer: watchdog stall, reset latch, sensor recovery, boot without a sensor (`W`, `w`, `s 5`); flat-PPG measurement | as stage 5 | as stage 5 |
| 8b | actuator off-timer and pin state during reset (scope) | as stage 5, plus the actuator driver | separate actuator approval after the driver review |

Stages 2 to 4 run with command `a` in one go. That takes several minutes, and the XIAO is slower than the old ESP32
here because it computes float32 in software.

## A. Confirm the perfboard wiring (unpowered)

The firmware does not know how the perfboard is wired. Its XIAO pin profile is a **compile test**: I2C on D4/D5
(GPIO6/GPIO7, the XIAO's default I2C pins) and **no actuator pin**. At boot the firmware starts I2C on GPIO6/7 with
weak internal pull-ups. If GPIO6 or GPIO7 is connected to anything other than the I2C bus on your perfboard, do **not**
flash the assembled perfboard: send the table below first, and wait for a firmware build with the confirmed pins.

With the board unplugged, fill in this table with the multimeter's continuity mode and by following the traces. Use
the XIAO pad labels (D0–D10) **and** the GPIO numbers: D0 = GPIO2, D1 = GPIO3, D2 = GPIO4, D3 = GPIO5, D4 = GPIO6,
D5 = GPIO7, D6 = GPIO21, D7 = GPIO20, D8 = GPIO8, D9 = GPIO9, D10 = GPIO10.

| item | what to record |
|---|---|
| I2C SDA | XIAO pad (Dn) and GPIO; which sensor boards it reaches (MAX30100, ADS1115, MPU6500) |
| I2C SCL | as SDA |
| I2C pull-ups | value and the rail they go to (must be 3V3, not only the MAX30100 board's own 1.8 V) |
| MAX30100 INT | wired? to which pad / GPIO (the firmware does not use it) |
| MPU6500 INT, AD0 | INT wired? to which pad; AD0 level (address 0x68 expected) |
| ADS1115 | ADDR pin connection; AIN0 = EDA node, AIN1 = NTC node, AIN3 = 3V3 (schematic v0.3)? |
| EDA divider | series resistor value, **measured out of circuit** (330 kΩ nominal); electrode terminals to AIN0 and GND |
| NTC divider | fixed resistor value (10 kΩ 1 % nominal) and to which rail |
| alert LED / haptic motor | fitted? which pad / GPIO? driven through a transistor or driver? pull-down on its input? flyback diode (motor)? |
| power | do all sensor boards run from the XIAO's 3V3 pin? anything connected to 5V? |
| strapping and special pins | is anything connected to D0 (GPIO2), D8 (GPIO8), D9 (GPIO9, BOOT) or D6 (GPIO21, boot log)? |
| photos | both sides of the perfboard, sharp enough to follow the wiring (no people in the photos) |

Send the table and photos back. The pins are then entered into `firmware/esp32/auralis_model_d/board_config.h`
(`AURALIS_XIAO_CONFIRMED_*`, with `AURALIS_XIAO_WIRING_CONFIRMED 1`) in a reviewed change, and the firmware is rebuilt.
The build refuses pins that are not on the XIAO header, USB or flash pins, conflicting assignments, and an actuator on
a strapping or boot-log pin.

The actuator stays disabled until its driver, pull-down and supply have been inspected and approved: the alert pin is
left at −1 even when the I2C pins are confirmed.

If the XIAO is plugged into a socket, stages 1 to 4 can run on the bare XIAO before stage A is finished. If it is
soldered to the perfboard, finish stage A first.

## 0. Set up and build (PC only)

1. Install arduino-cli **1.6.0** and the **esp32:esp32 3.1.3** core. The repository's setup guide describes the
   isolated toolchain. Python 3 with its standard library is enough for the tools.
2. From the repository root, run:
   ```
   python firmware/esp32/tools/firmware_build.py --clean
   ```
   The XIAO ESP32-C3 is the default board. Expected output:
   - first line `board xiao_esp32c3 (esp32:esp32:XIAO_ESP32C3:...)` with the pin profile
     (`compile_test, NOT confirmed` until stage A is entered, then `perfboard_confirmed, confirmed`);
   - `normal: OK, warnings 0` and `diagnostic: OK, warnings 0`;
   - the source digest.

   The manifest is written to `firmware/esp32/build/xiao_esp32c3/build_manifest.json`.
3. Copy into the template: the board, pin profile, source digest (8 hex digits), the git commit, and the flash and
   static RAM figures of both builds.

## 1. Identify the board, flash, boot

1. Connect the XIAO by USB-C (a data cable, not a charge-only cable), then run:
   ```
   python firmware/esp32/tools/firmware_build.py --list-ports
   ```
   This only lists ports and writes nothing. Note the COM port that appears when the board is plugged in and
   disappears when it is unplugged. On Windows the XIAO's native USB normally shows as "USB JTAG/serial debug unit".
   Check that the board is the Seeed Studio XIAO ESP32-C3 from the BOM.
2. **After approval**, print the upload command. The tool never runs it:
   ```
   python firmware/esp32/tools/firmware_build.py --print-upload-command --mode diagnostic --port COM5
   ```
   Check the port and `--fqbn esp32:esp32:XIAO_ESP32C3:...` in the printed command, then run that command yourself.
3. **If the upload cannot connect** (no port, or "failed to connect"), put the XIAO into its bootloader:
   - unplug USB, hold the **BOOT** button, plug USB in, release BOOT; or
   - with USB connected, hold BOOT, press and release **RESET**, then release BOOT.

   Then run the upload command again (the port number can change; check with `--list-ports`). If the board does not
   start the new firmware afterwards, press RESET once.
4. Open a serial terminal that saves every line to a file in `firmware/esp32/evidence/`. Name the file
   `YYYY-MM-DD_stage<N>.log`. For example:
   ```
   arduino-cli monitor -p COM5 --config baudrate=115200 | tee firmware/esp32/evidence/2026-12-10_stage1.log
   ```
   PuTTY with "All session output" logging also works.

   The XIAO's serial port is its native USB, so:
   - nothing is printed while no terminal is open;
   - the diagnostic firmware waits up to 15 s after a reset for a terminal, then prints its boot records;
   - after RESET the USB port disappears and comes back, and some terminals must be reconnected;
   - if you opened the terminal late, send `i`: it prints the identity records (`hello`, `identity`, `memory`)
     again.
5. Check the boot output:
   - `Auralis model D - DIAGNOSTIC BUILD`
   - an identity line with `source digest` equal to the manifest's `source_digest32`
   - `model D/stepc-1 digest f52d357a`
   - a line `Board xiao_esp32c3, pin profile ...` with the pins you expect, and `alert output DISABLED`
   - records starting with `AUR1`: `hello` (`"board":"xiao_esp32c3"`, `"timer":"riscv_pccr"`, `"cpu_mhz":160`),
     `identity` (`"chip":"ESP32-C3"`, `"actuator_disabled":true`) and `memory`
   - if the `identity` record has `"sensors_ok":false` on a bare XIAO, that is expected

## 2–4. Verification and benchmarks

Send `a` and wait for the `done` record. The board prints a `test_end` record with `device_verdict` after each group.

- A device verdict is only the board's own opinion. The parser recomputes every result from the raw records, so a log
  counts only after it has been parsed (see "Parse the log" below).
- Before the benchmarks the board prints a `timer_check` record: it compares its cycle counter with an independent
  timer. Latency results count only if this check passes in the parser.
- Stop the log file after `done`.

## 5. Sensor diagnostics (perfboard, everything connected)

Only with the stage A wiring confirmed and a firmware built with those pins. Reboot with the sensors connected.
`"sensors_ok":true` must appear before you continue. Keep everything still on the desk.

| command | set-up | duration | record |
|---|---|---|---|
| `p` | PPG sensor facing up, a white card held still about 5 mm above it | 60 s | `max30100_id`, `ppg_stats` |
| `o <label>` | one step each: `o no_target`, `o white_5mm`, `o white_1mm`, `o black_1mm`. Hold the card still | 10 s each | `polarity_step` |
| `z` | EDA terminals **open**: nothing connected, the leads not touching | 3.5 s | `eda_zero` |
| `d` | 1 MΩ resistor across the EDA terminals | 30 s | `ads1115_config`, `eda_frame_stats` |
| `r <ohms>` | for each resistor, 100 kΩ, 220 kΩ, 470 kΩ, 1 MΩ, 2.2 MΩ and 4.7 MΩ, measure it with the multimeter first and type the **measured** value, e.g. `r 998700` | 20 s each | `eda_resistor_step` |
| `t` | room temperature; write the room thermometer reading in the template | ~2 s | `ntc_reading`, `motion_stats` |

Before the resistor steps, measure and record:

- the actual series resistor (330 kΩ nominal), measured out of circuit;
- the 3V3 rail at AIN3;
- whether AIN3 is wired straight to 3V3 as in schematic v0.3.

**If the built circuit differs from schematic v0.3, stop.** Write down how it is wired instead. Resistor-bench
acceptance stays blocked until the circuit is confirmed and a tolerance is agreed.

The polarity steps check only which way the raw counts move with a reflective target. They say nothing about the
physiological pulse polarity, which needs an approved protocol with an independent reference.

## 6. Physical faults (perfboard, on the desk)

Run `z` once, then put the 1 MΩ resistor on the EDA terminals and the white card about 5 mm above the PPG sensor. For
each fault, send the command and follow the prompts:

1. 10 s healthy baseline.
2. "APPLY NOW": make the change described below. The firmware waits up to 60 s for detection.
3. "RESTORE": undo the change. The firmware waits up to 60 s for recovery.
4. Answer `y` if you did exactly what was described, otherwise `n`.

| command | apply | restore |
|---|---|---|
| `f ppg_unplug` | disconnect the MAX30100 board's SDA wire | reconnect it |
| `f ppg_contact` | remove the white card | put it back |
| `f eda_open` | remove the resistor from the EDA terminals | put it back |
| `f eda_short` | short the EDA terminals with a jumper | remove the jumper |
| `f ads_unplug` | disconnect the ADS1115 board's SDA wire | reconnect it |

On a soldered perfboard, run `ppg_unplug` and `ads_unplug` only if that SDA wire has a connector or jumper you can
open without a soldering iron. Otherwise skip them and write "not possible on this build" in the template. Only move
the signal wires and parts named above. Never disconnect 3V3 or GND while the board is powered. The detection and
recovery times include your reaction time. Sensor recovery uses back-off (first attempt at once, then 2, 4, 8, 16,
32 s), so after a long disconnection the data can take up to about 32 s to return. That is expected and lies inside
the 60 s recovery wait.

## 7. Continuous operation (120 min)

Use the stage 6 set-up: card fixed in place (tape it), 1 MΩ resistor, board on the desk, USB from a laptop on mains
power, nobody touching or wearing anything. Turn off the laptop's sleep and USB power saving for the run. Start a new
log, reset the board, reconnect the terminal, then send `s 120`.

- The board prints a telemetry record per window and a `health` record every minute, then `soak_end`.
- `x` stops the run early. An early stop is reported as INCOMPLETE.
- With a fixed resistor the EDA is flat, so calibration is rejected (`eda_flat`) and repeated. That is expected: the
  run tests acquisition and pipeline stability, not detection.
- The log must contain one boot only. A reset during the run is a failure. A closed or stalled terminal loses records,
  which shows as missing records in the parser; keep the terminal open for the whole run.

## Parse the log

```
python firmware/esp32/tools/device_evidence.py firmware/esp32/evidence/2026-12-10_stage1.log --manifest firmware/esp32/build/xiao_esp32c3/build_manifest.json --out-dir firmware/esp32/evidence/2026-12-10_stage1
```

The parser writes `device_evidence_summary.json` and `device_evidence_report.md`. Statuses are:

| status | meaning |
|---|---|
| PASS / FAIL | recomputed from the device's records |
| NOT RUN | no record of that test exists |
| INCOMPLETE | records, identity, a passing cycle-counter check or a confirmed circuit are missing |

The evidence class must read **DEVICE**:

- "DEVICE (firmware identity unverified)" means the board was flashed with a build that did not come from
  `firmware_build.py`, or the manifest was not passed.
- An identity FAIL with "board ... != manifest board" means the log and the manifest are for different boards.
- "HOST" means the log came from a PC test.

The record checksums detect damaged lines, and the digests check that the log matches the build manifest. They do not
prove which physical board produced the log, so record the board you used in the template.

## Return artifacts

Send back:

1. the filled results template, including the stage A wiring table;
2. the perfboard photos (both sides, no people);
3. for each parsed log, `device_evidence_report.md` and `device_evidence_summary.json`;
4. `firmware/esp32/build/xiao_esp32c3/build_manifest.json` of the build you flashed.

Keep the raw logs until the team asks for them.

## 8. Reliability layer (perfboard, on the desk)

Pass criteria for R1-R8:
[esp32-deployment-and-validation.md, section 8.2](../system-architecture/esp32-deployment-and-validation.md). Use the
stage 6 set-up, and keep one log file running across resets: the parser needs the boot after the reset.

1. **R1 watchdog stall.** Send `W`. The board runs 10 s live, prints a `watchdog_stall_begin` record, then stops
   acquiring. It should reset by itself within about 8 s; the next boot prints `reset_reason task_wdt`. If you see
   `watchdog_stall_end`, the test FAILED. Do not repeat R1 more than twice in a row unless you are doing R2.
2. **R2 reset latch.** Run `W` three times in a row without unplugging USB. Then send `w`:
   `repeated_reset_latched` must be true. Flash nothing; just unplug and replug USB (power-on reset) and send `w`
   again: the count is back to 0.
3. **R3 / R4 sensor recovery.** Send `s 5` (a 5-minute soak) and, during it:
   - disconnect the MAX30100 board's SDA for 30 s, then reconnect it;
   - later, the ADS1115 board's SDA for 30 s;
   - later, remove the 1 MΩ resistor for 70 s.

   Note the times. The board must not reset during this run: check that the log holds one boot only.
4. **R5 boot without a sensor** (normal build, only with flashing approval for it). Unplug the MAX30100 SDA, reset
   the board, and watch the STATUS lines. It must not halt. Reconnect it: the zero step, warm-up and calibration
   follow.
5. **R8 PPG acquisition integrity (no person involved; nothing but cards and lamps in front of the sensor).** Keep
   the bench resistor on the EDA terminals. Send `p` once per condition (60 s each):
   - (a) the white card fixed about 5 mm above the sensor;
   - (b) the black card pressed on the sensor;
   - (c) nothing above the sensor, steady room light;
   - (d) nothing above the sensor, desk lamp switched on and off about every 5 s;
   - (e) nothing above the sensor, a mains-powered LED lamp about 10 cm away;
   - (f) the white card slid slowly back and forth on the sensor;
   - (g) as (a), but disconnect the MAX30100 SDA for 20 s mid-run, then reconnect it.

   From each final `ppg_stats` line, copy `pulse_blocks_pass`, `pulse_blocks_fail`, `pulse_ratio_min`,
   `pulse_ratio_max`, `beat_rule_accepts`, `beat_rule_hr_bpm`, `flat_railed` and `below_contact` into the template.
   For (a), (b), (c) and (g), `pulse_blocks_pass` must be 0. For (d), (e) and (f), just record the values: a passing
   block there is a finding to report, not something to fix on the bench.

   Then flash nothing new. Reset into the normal build, send `v`, and leave condition (a) for 10 minutes after the
   calibration finishes. The CSV must never show `monitoring_ready` or `actuator_commanded` 1, and every withheld
   window must list `ppg_no_pulse_evidence`. Do not put a finger on the sensor: the comparison with a real pulse
   waits for an IEC-approved protocol.

**Stage 8b (actuator), only after separate approval.** Do this only once the motor or LED driver, the flyback diode
and an **external pull-down on the driver input** have been checked and the actuator flag has been set in
`board_config.h` by the firmware owner. (The DevKit's resistor-and-LED output has no driver or motor: see "ESP32
DevKit" below.) Connect a scope to the driver input:

- **R6:** in the normal build, every pulse is at most 2 s long and the gaps are at least 4 s.
- **R7:** while you press reset, power-cycle and flash, the driver input stays LOW throughout.

Without the pull-down the pin floats during reset. Report that as a FAIL; do not work around it in software.

## ESP32 DevKit (backup board, breadboard v0.3)

The stages above apply with these differences. **Bench only, USB from a laptop: no electrodes on skin, nothing worn,
no person's signals.** Still open for this breadboard, to be measured and recorded, not assumed: whether the MAX30100
board's own 1.8 V pull-ups are still fitted; that they are compatible with the external 2.2 kΩ pull-ups to 3V3; the
SDA and SCL idle voltages; the 3V3 supply voltage; the EDA (330 kΩ) and NTC (10 kΩ) fixed resistors; the MPU6500 INT
wiring; the GPIO25 → 330 Ω → LED path. Measure these before the sensors are used.

Pins: SDA GPIO21, SCL GPIO22, alert LED GPIO25; MAX30100 0x57, ADS1115 0x48, MPU6500 0x68.

**Build** (default: GPIO25 held LOW). Build from the committed revision; the manifest must show `git.sketch_dirty`
false and each build's `actuator_config.firmware_may_drive` false:

```
python firmware/esp32/tools/firmware_build.py --board esp32_devkit --clean
```

**Upload** (after approval). The tool only prints the command; check the port, then run the printed command:

```
python firmware/esp32/tools/firmware_build.py --list-ports
python firmware/esp32/tools/firmware_build.py --board esp32_devkit --print-upload-command --mode diagnostic --port COM5
```

Use `--mode normal` for the normal build.

**Capture** diagnostic serial output from Git Bash (stage 1, step 4). The DevKit's serial port is a USB-UART bridge;
if the boot records were missed, send `i`.

```
mkdir -p firmware/esp32/evidence
arduino-cli monitor -p COM5 --config baudrate=115200 | tee firmware/esp32/evidence/YYYY-MM-DD_devkit_stage1.log
```

Do **not** use `tee` in Windows PowerShell 5.1: it writes UTF-16, which the parser cannot read. PuTTY session logging
also works.

**Parse:**

```
python firmware/esp32/tools/device_evidence.py firmware/esp32/evidence/YYYY-MM-DD_devkit_stage1.log --manifest firmware/esp32/build/esp32_devkit/build_manifest.json --out-dir firmware/esp32/evidence/YYYY-MM-DD_devkit_stage1
```

The boot line shows `Board esp32_devkit`, `alert output held LOW (diagnostic build)` (diagnostic) or
`held LOW (actuator not confirmed)` (normal).

**LED-only GPIO25 test** (separate approval, after the LED path has been checked; no motor, no driver):

1. In `firmware/esp32/auralis_model_d/board_config.h` change `#define AURALIS_DEVKIT_ACTUATOR_CONFIRMED 0` to `1`.
   Do not commit this change.
2. Build with the command above. The manifest now shows a different source digest, `git.sketch_dirty` true,
   `builds.normal.actuator_config.firmware_may_drive` true and `builds.diagnostic...firmware_may_drive` false. These
   are compile-time settings, not a check of the wiring. Keep a copy of this manifest with the test record.
3. Upload the **normal** build (`--mode normal`). The LED can light only during an active alert, which needs a valid
   calibration and fresh valid windows. There is no command that forces it on. With cards and resistors only
   (no person) calibration is normally rejected, so the LED may never light: record that as NOT RUN, and do not
   attach electrodes or a finger to make it light.
4. Afterwards restore the default and rebuild, so that no enabled binary is left in the build folder, then upload
   the default build again:
   ```
   git restore firmware/esp32/auralis_model_d/board_config.h
   python firmware/esp32/tools/firmware_build.py --board esp32_devkit --clean
   ```

## Perfboard P4 as built (current target)

The assembled board (firmware hand-over of 14 Dec 2026) differs from the P4 manual's pin map. Design and decisions:
`documentation/system-architecture/perfboard-p4-as-built-hardware-reconciliation.md`; register items P4-10 to P4-17.
The steps of the next section ("Perfboard P4") still apply, with these substitutions. Every rule of that section
applies unchanged, and every result is **NOT RUN** until it has been run on the assembled board.

| What | As built (use this) | Replaces |
|---|---|---|
| build | `python firmware/esp32/tools/firmware_build.py --board xiao_esp32c3_p4_as_built --clean` (and `--ble`) | `--board xiao_esp32c3_p4` (refused, exit 2) |
| evidence manifest | `firmware/esp32/build/xiao_esp32c3_p4_as_built/build_manifest.json` | `.../xiao_esp32c3_p4/...` |
| flags in `board_config.h` | `AURALIS_P4_AS_BUILT_WIRING_CONFIRMED`, `_USB_DETECT_CONFIRMED`, `_STATUS_LED_CONFIRMED`, `_EDA_EXCITATION_CONFIRMED`, `_BENCH_EXCITATION`, `_MOTOR_CONFIRMED`, `_MOTOR_PWM_HZ`, `_MOTOR_DUTY_PERMILLE` | `AURALIS_P4_*` (compile error); `_POWER_SENSE_CONFIRMED` and `_FINGER_EDA_CONFIRMED` do not exist on this board (compile error) |
| boot identity | `hw_revision perfboard_p4_as_built`, profile `perfboard_p4_as_built_provisional`, `hardware.board xiao_esp32c3_p4_as_built` | `perfboard_p4`, `perfboard_p4_provisional` |
| I²C | GPIO5 (SDA, D3), GPIO10 (SCL, D10) | GPIO6 / GPIO7 |
| status LED | GPIO2 (D0), active HIGH, 290 Ω reported | GPIO21 |
| unusable pads | GPIO6, GPIO7 (reported stuck at 3.3 V), GPIO21 (reported stuck at 0 V): never driven; measure only | - |
| battery sense | **not fitted**: `battery_state not_fitted`, `battery_mv` null, interlock reason `battery_not_fitted` in every record; the interlock never releases, so monitoring never starts and normal-build excitation never runs | GPIO2 divider; step P4-P3 does not apply |
| finger EDA | not available (GPIO5 / GPIO10 are the bus) | Stage 9 |

Additional as-built checks (record each; none is a validation):

- **AB-0 pin map** (unpowered): continuity for every row above; R5/R6 of the finger network disconnected from GPIO5
  and GPIO10 (P4-13); nothing connected to GPIO6, 7 or 21.
- **AB-1 default build**: expected at boot `POWER INTERLOCK (startup): monitoring and EDA excitation held [not_sensed, usb_unknown, battery_not_fitted]`; `u`:
  `battery_state not_fitted`, `battery_mv null`, every permission false, `interlock_active true`. During reset and
  boot, measure GPIO2 (LED fitted: P4-12), GPIO8, GPIO9, GPIO20 (motor gate, C11) and GPIO21; record the 3V3 current
  during the boot log (GPIO21 fault loading, P4-11).
- **AB-P strapping** (replaces P4-P2): boot on USB with the button released and held. Boots without USB (GPIO8 LOW;
  with the button held GPIO8 = GPIO9 = 0, P4-17) need a battery-side supply: only with a current-limited bench supply
  in place of the cell and the hardware owner's approval (the cell stays disconnected, P4-03).
- **AB-E EDA** (P4-E with the as-built flags): the hand-over's reading (1 MΩ: A0 0.770 V, A3 3.294 V, 981.7 kΩ) is
  one data point; run the full sweep. `_BENCH_EXCITATION` is the only configuration that excites the electrodes on
  this board, diagnostic build, resistor fixtures only.
- **AB-T NTC** (temperature is not a model input): procedure in the reconciliation document, section 8.
- **AB-M motor**: blocked (C11, P4-16) and inhibited by the missing battery sense (P4-10) in every normal build. The
  hand-over's 20 kHz / 8-bit and "drain < 0.3 V" are bench-sketch values, not approval.

## Perfboard P4 (XIAO ESP32-C3; series-sense EDA, power interlock, PWM motor)

> As designed (retired pin map). Use the steps with the substitutions of the previous section.

Design: `documentation/system-architecture/perfboard-p4-hardware-integration.md`. Open items and their source pages in
the P4 assembly manual (rev P4, 12 Dec 2026): `documentation/system-architecture/perfboard-p4-assembly-manual-correction-register.md`
(C01–C27 carried forward, P4-01 … P4-09). P4 replaced P1 as the only perfboard profile; the P1 section of this guide
is in the history at commit `3437875` and its build commands are now refused. Every result in this section is
**NOT RUN** until it has been run on the assembled board. Rules for every step:

- **No person is ever connected while USB is connected**, in every build and with every flag, including a laptop on
  battery (the manual's p. 5 allowance does not apply, register C19). USB-powered steps use resistor fixtures or
  nothing on the electrodes.
- Never connect a person to the bench-only configuration (P4-E). Do not wear the device and do not induce stress.
  Participant testing needs IEC approval.
- **Do not charge the cell** (register P4-03, blocker): the XIAO charges at a fixed ~380 mA, which may exceed 1C for
  this cell. The hardware owner must establish the real capacity (or fit a suitable cell) first. Bench steps that
  need a battery voltage use a current-limited bench supply in place of the cell.
- **Do not operate the motor** before the gate measurements of P4-1 and the hardware owner's decision on register C11
  (blocker). 65 % duty and the bench sketches' 20 kHz are not approved values.
- The manual's bench sketches (S1–S6) are for assembly checks only. S3 drives EXC before RET and pulses the
  excitation; S5/S6 use 20 kHz PWM and buzz at boot (register C08, C13, C14, P4-07). With production firmware: **no
  buzz at boot**, continuous (not pulsed) wrist excitation only when permitted.
- Flag edits are one-line changes in `board_config.h` (`AURALIS_P4_*`). Restore the defaults afterwards with
  `git restore firmware/esp32/auralis_model_d/board_config.h`. The retired `AURALIS_P1_*` and `AURALIS_REVC_*` flags
  are refused by the compiler; P1 confirmations do not carry over to P4.

Record measurements in the results template. Expected numbers below are calculations from the manual's schematic
(3.3 V), not measurements.

### P4-0. Unpowered checks (multimeter; nothing flashed)

- Pin map per function (integration document §1): GPIO 6/7 I²C, 2 VBAT_DIV, 3/4 wrist EXC/RET, 5/10 finger EXC/RET,
  21 LED, 20 motor gate, 8 USB_DET, 9 button. The manual's schedule (pp. 23–26) lists every net.
- **R3 (100 kΩ) on the EXC side (C11) and R4 (330 kΩ) on the RET side (C13)**; R5/R6 likewise. Measure R3, R4, R5, R6,
  R8/R9 (200 k), **R10 (200 kΩ, top, J2–J6) and R11 (330 kΩ, bottom, J8–J12)** before fitting them (P4-01: swapped
  parts give an undefined USB_DET level), R14 and C2/C3 if a meter allows.
- AIN3 continuity to 3V3; ADS1115 ADDR to GND; GY-521 AD0 open (address 0x68).
- Motor path: Q1 orientation, R13, R14, D1 polarity (band to VBAT_SW), C5 across the motor terminals.

### P4-1. Default P4 build (everything unconfirmed)

```
python firmware/esp32/tools/firmware_build.py --board xiao_esp32c3_p4 --clean
python firmware/esp32/tools/firmware_build.py --board xiao_esp32c3_p4 --print-upload-command --mode diagnostic --port COM5
```

Expected at boot (diagnostic and normal): `hw_revision perfboard_p4`, profile `perfboard_p4_provisional`,
`POWER INTERLOCK (startup) ... [not_sensed ...]`, state `startup`, and one motion-sensor line (P4-M0). Send `u`:
`hardware.board xiao_esp32c3_p4`, `pins_confirmed false`, every permission false, `excitation idle`,
`interlock_active true`, `actuator.backend none`. The status LED must be **off** after the boot-log flicker (GPIO21
released, register C16).

With an oscilloscope or multimeter, measure GPIO 2, 3, 4, 5, 8, 9, 10, 20, 21 and the **Q1 gate (M22)** during reset
(EN held), during the boot log, and after boot. Expected after boot: gate ≈ 0 V (internal pull-down set by
`p4SafeStateInit`). During reset/boot the gate may sit near 2.3 V with R14 = 100 kΩ (register C11; the manual's Stage 7
expectation "0 V at boot" does not hold for this pin): record it, and whether the motor draws current. If the gate
exceeds about 0.5 V at any time, stop motor work: a hardware change (register C11; a smaller R14 or another gate pin)
is only PROPOSED and needs the hardware owner's approval first. Measure with the motor disconnected or replaced by a
resistor.

### P4-M0. Motion sensor identity

The boot log prints exactly one of: `Motion sensor OK: mpu6500 (WHO_AM_I 0x70), +-4 g, configuration verified`,
the same for `mpu6050 (WHO_AM_I 0x68)`, an `unsupported device` line, a `failed its configuration check` line, or
`Motion sensor not found`. Record the line and which module is fitted (the manual's p. 4: GY-521 sold as MPU6050,
expected MPU6500). Diagnostic `t`: `motion_stats.who_am_i` and `mean_g` with the board flat (≈ 1.00 g), flipped
(≈ 1.00 g) and on its long edge (≈ 1.00 g); the magnitude is orientation-independent, so the manual's per-axis table
(p. 31) is checked with the S2 sketch only. If both module types are available, repeat with each.

### P4-P. Power sensing and boot straps

**P4-P1 USB_DET.** Set `AURALIS_P4_WIRING_CONFIRMED 1` and `AURALIS_P4_POWER_SENSE_CONFIRMED 1`, rebuild. Send `P`
(30 s of `power_monitor`, no electrode excited). Record the GPIO8 voltage and `usb_det_level` / `usb`:

| condition | expected at GPIO8 (calc.) | expected firmware |
|---|---|---|
| USB from a computer, VBUS 5.0 V | 3.11 V (2.97–3.27 V over 4.75–5.25 V, manual p. 31) | `usb_det_level` 1, `present`, `permitted false` |
| low VBUS (4.4 V, if available) | 2.74 V | 1 at VDD ≤ 3.5 V; not guaranteed if the 3V3 rail is near 3.6 V (P4-01) |
| charger-only supply | as above | level 1; the USB-host check does not see a charger |
| battery only (bench supply in place of the cell, no charging) | 0 V; also record the VBUS node (back-feed) | 0, `absent` after the 2 s settle; a VBUS node above ~1.16 V makes the level undefined |
| reading ≈ 1.9 V on USB | R10 / R11 swapped: **stop**, the level is undefined (P4-01) | |

Also record, before any other perfboard step: the 3V3 rail of the assembled XIAO on USB and on battery (every
GPIO8 limit scales with it; at 3V3 below 3.09 V the worst-case USB level exceeds VDD + 0.3 V); R10 and R11 measured
before fitting; and GPIO8 against 3V3 on an oscilloscope while plugging and unplugging USB (partial power: the pin can
exceed VDD while the rail ramps; the current is limited to ≤ 27.6 µA by R10 but the datasheet does not rate it).
Report any reading where GPIO8 exceeds 3V3 by more than 0.3 V. These are measurements for the hardware owner's
decision (P4-01); they do not make the input electrically qualified.

**P4-P2 strapping.** Boot on battery voltage and on USB, with and without the button held, at about 3.4 V and 4.2 V.
Record GPIO2 (expected VBAT/2: 1.70–2.10 V, between VIL and VIH), GPIO8 and GPIO9 at reset, and whether the board
enters SPI boot or download mode (manual p. 27 notes a possible boot failure with SW2 OFF on USB: record it).

**P4-P3 battery sense.** With a current-limited bench supply in place of the cell (no charging, P4-03): battery
readings against a multimeter at about 3.3, 3.4, 3.5, 3.7 and 4.2 V; `battery_state` transitions (low below 3400 mV;
released at ≥ 3500 mV after 10 s). PCM presence on the real cell by inspection only. Battery-only behaviour cannot be
logged over USB: with the LED confirmed (P4-L), run from the bench supply and expect the power-inhibit pattern for at
least about 13 s, then startup; reconnect USB and expect `POWER INTERLOCK (inhibited)` and a higher `interlock_epoch`.

### P4-L. Status LED and event button

Set `AURALIS_P4_STATUS_LED_CONFIRMED 1`. Record the pattern per state, the GPIO21 boot-log flicker, button events
(debounce, press held at boot ignored, held > 10 s reported `stuck`), and that holding GPIO9 at reset enters the ROM
bootloader (expected).

### P4-I. I²C bus

Scan (`S2` sketch or the diagnostic identity record): 0x48, 0x57, 0x68. Measure SDA/SCL idle level (calculation
≈ 2.8 V), low level, and rise time at 400 kHz **with the MAX30100 flying lead fitted** (P4-06); the MAX30100
module's 1.8 V rail with the 2.2 kΩ pull-ups fitted (register C20).

### P4-E. EDA with resistor fixtures (bench-only diagnostic configuration; NEVER a person)

Fixtures in place of E1/E2: short (wire link), 100 kΩ, 220 kΩ, 470 kΩ, 1 MΩ, 2.2 MΩ, 4.7 MΩ (1 %, values measured),
open. Build the bench-only diagnostic configuration (it cannot be built in normal mode; set the flags in
`board_config.h`): `AURALIS_P4_WIRING_CONFIRMED 1`, `AURALIS_P4_EDA_EXCITATION_CONFIRMED 1`,
`AURALIS_P4_BENCH_EXCITATION 1`.

```
python firmware/esp32/tools/firmware_build.py --board xiao_esp32c3_p4 --mode diagnostic --clean
```

The boot log must show `*** BENCH-ONLY EXCITATION CONFIGURATION ... NEVER connect a person. ***`.

**P4-E1 zero and reference.** With the fixture open run `z`. Record `node_offset_v` (accepted only within ±2 mV;
otherwise the zero step repeats and prints the reading). With a meter record 3V3, AIN3 and GPIO3 (EXC high) under
excitation, and GPIO4 (RET low).

**P4-E2 known-resistor sweep.** Run `r <ohms>` for each fixture. Record `mean_us` against 10⁶/R, `node_v`, the
invalid bits. Expected node voltages and results (identical to P1; manual p. 31):

| Fixture | Node (calc.) | Expected firmware result |
|---|---|---|
| short | 2.533 V | `shorted`, no value |
| 100 kΩ | 2.055 V | 10.0 µS |
| 220 kΩ | 1.675 V | 4.55 µS |
| 470 kΩ | 1.210 V | 2.13 µS |
| 1 MΩ | 0.762 V | 1.00 µS |
| 2.2 MΩ | 0.414 V | 0.455 µS |
| 4.7 MΩ | 0.212 V | 0.213 µS |
| open | 0 V | `no_contact`, no value |

A node near 2.54 V with the 1 MΩ fixture means the fixture is shorted or bypassed, or the wiring follows the old guide
order; a node near 0.23 V means R3 and R4 are swapped (register P4-04; the manual's p. 28 wording is ambiguous). Fit
effective R_sense and R_exc from the sweep (they include the ADS1115 input loading, which the zero step cannot see on
this topology) and enter them in the sketch (`R_EDA_OHM`, `R_EDA_EXC_OHM`). The acceptance tolerance for the parser
(`device_evidence.py --eda-rel-tolerance`) is set by the hardware owner from the measured resistor tolerances before
the run (the 1 % parts alone allow up to 3 % at 100 kΩ).

**P4-E3 settling.** Oscilloscope on the node (I13) with the 2.2 MΩ and 4.7 MΩ fixtures: time from the excitation
switch (boot, `z`) to within 0.5 LSB (≈ 63 µV) of the final value. The firmware waits 30 ms; the model predicts
25 ms at 10 nF and 30.5 ms at 12 nF.

**P4-E4 electrode current.** µA meter in place of the fixture (short through the meter), on the bench supply (not
USB): calculated 7.67 µA (limit 10 µA).

The finger channel (P4 Stage 9) stays unexcited in every firmware build; its network can be checked only with the
manual's S3 sketch (`FINGER=true`) on resistor fixtures.

### P4-M. Motor (blocked: register C11)

Not before the hardware owner has accepted the P4-1 gate measurements and decided on register C11, and approved a
frequency and duty. Then: enter the approved `AURALIS_P4_MOTOR_PWM_HZ` and `AURALIS_P4_MOTOR_DUTY_PERMILLE`, set
`AURALIS_P4_MOTOR_CONFIRMED 1` (POWER_SENSE required). On the bench, nothing worn: PWM frequency and duty on GPIO20,
gate drive and drain current at the approved duty (2N7000 at 3.3 V is marginal, register C12), Q1 temperature, and
that the output is LOW during reset, boot and initialisation of the normal build. Expected: **no buzz at boot or
power-on**. The diagnostic build never drives the motor. Restart check (register C11): with the motor ON, force a
panic (bench-only build) and record GPIO20 and the gate until `setup()` runs again; ESP-IDF's software restart does
not reset LEDC or the GPIO matrix, so the PWM may persist through the boot interval. The motor may not be confirmed
for worn use until this has been measured and accepted.

Evidence files: stage logs `firmware/esp32/evidence/YYYY-MM-DD_p4_<step>.log`, each parsed with
`device_evidence.py --manifest firmware/esp32/build/xiao_esp32c3_p4/build_manifest.json`; the P4-0 measurement table;
oscilloscope captures. Until each item has been run it stays NOT RUN in the results template.

## BLE communication (PROVISIONAL)

Protocol and design: [ble-communication-protocol.md](../system-architecture/ble-communication-protocol.md).
Nothing in this section has been run. Every result starts as **NOT RUN**.

Rules for every BLE step:
- Bench only. **No person connected** to the device at any time: no electrodes on skin, no finger on the PPG,
  nothing worn. No participant testing before IEC approval.
- Flash only after flashing approval, with the board and port checked as in stage 1. Use the BLE builds from
  `firmware_build.py --ble`, which build into `firmware/esp32/build/<board>-ble/`.
- The client is the reference client in an isolated virtual environment (`software/ble-reference-client/README.md`).
  Use no other app, except where step B12 says so.
- Do not change `AURALIS_BLE_STATE_COMMANDS` (it stays 0). Do not try to send state-changing or prohibited commands
  except through step B14's fault-injection checks, which expect refusals.

| board | BLE builds |
|---|---|
| XIAO ESP32-C3 (primary), perfboard P4 | normal and diagnostic |
| ESP32 DevKit (backup) | normal only. The diagnostic build with BLE does not fit the classic ESP32's DRAM and stops with an `#error`. |

| step | what | pass criterion |
|---|---|---|
| B1 | build `--ble` (normal + diagnostic); keep the manifest | 0 warnings; manifest `communication.ble_enabled` true, protocol 1.3 |
| B2 | flash the BLE diagnostic build (XIAO / P4) or BLE normal build (DevKit) | identity line `BLE compiled in (protocol 1.3; …)`; boot line `BLE: advertising as "Auralis" …`, not `INITIALISATION FAILED` |
| B3 | serial `k` (diagnostic) / `n` (normal) right after boot | link state `advertising`; counters all 0 except `adv_starts` |
| B4 | `python -m auralis_ble scan` | the device appears with name `Auralis` and the service UUID; record RSSI at 1 m |
| B5 | inspect the advertisement with the scan output | only the name and the service UUID; no other data |
| B6 | with an **unbonded** client and the window closed: (a) `connect --pair`; (b) pair from the operating system's own Bluetooth settings; (c) connect without `--pair` and read DEVICE_INFO | every attempt refused (no bond created: `n` shows the same bond count); `security_failures` / `unauthorized_requests` increase; no data received; in (c) the read fails with insufficient encryption and the device closes the link after 30 s |
| B7 | open the window (`b` normal / `K` diagnostic), connect with `--pair` within 120 s | encrypted link; first record `session_start`, then `device_info` |
| B8 | the window closes | after 120 s `pairing_window` false in `k` / `n` |
| B9 | stream 10 min | inference records every 5 s, status every 10 s; `sequence_gaps` 0; canonical records pass `telemetry_contract.py` |
| B10 | the negotiated MTU (`comm_diag.mtu`) | record the value; inference arrives in `ceil(130 / (MTU − 7))` notifications |
| B11 | disconnect (client stops), wait 60 s, reconnect | new `session_start` with `disconnected_ms` ≈ 60000 and missed counts > 0; no old windows replayed |
| B12 | a second client (a phone BLE scanner app) connects while the first is connected | refused; `second_client_rejections` + 1; the first session continues |
| B13 | out of range for 1 min, then back | the device returns to advertising; the client reconnects with stored bonds |
| B14 | fault injection from the client: malformed frame, a prohibited command, `recalibrate` | responses `malformed` / `prohibited` / `disabled_in_configuration`; nothing changes on the device |
| B15 | 100 rapid connect / disconnect cycles (scripted client) | device keeps acquiring; free heap (`k`) returns to its first value ± 1 kB |
| B16 | coexistence (diagnostic build): 30 min with a client connected and 30 min without | `max_gap_ppg_ms`, `max_gap_eda_ms` and stall counts of the two runs within the existing limits |
| B17 | memory: `k` before connect, during the session, after B15 | record `free_heap` / `min_free_heap` |
| B18 | serial `B` (normal build) removes the bonds | the client must pair again (window needed) |
| B19 | P4 only: USB inserted during a session (power interlock) | `event` power_interlock and the status record `interlock_active` true; actuator not commanded |
| B20 | power (bench supply, no person): advertising, connected idle, streaming | record the current in each state; NOT RUN until a supply and meter are available |
| B21 | P4, power sense confirmed: provisioning over USB (procedure below) | while USB is attached the status record shows `interlock_active` true and the actuator is not commanded; the bond is created inside the window |
| B22 | after B21, reboot the device; the bonded client reconnects with the window closed | encrypted session without a pairing prompt; bond count unchanged |
| B23 | battery only (USB removed, bench, no person): bonded client connects and streams 10 min | session as in B9; `interlock_active` false; no serial needed |
| B24 | battery only: an unbonded client tries to pair | refused as in B6 (the window cannot be opened without the serial console) |

### Provisioning, bonded reconnection and battery-only monitoring (P4)

* The pairing window opens only from the serial console (`b` normal build, `K` diagnostic build). On the XIAO the
  console is the native USB port, so a new client can be paired **only while USB is attached**. With the power
  sense confirmed (`AURALIS_P4_POWER_SENSE_CONFIRMED`), USB attached means the power interlock is active and the
  actuator is inhibited; BLE itself does not depend on the interlock and keeps running.
* Provisioning is therefore a bench step: device on the bench, **nobody wearing it or touching the electrodes**,
  USB attached, window opened, client paired within 120 s, USB removed. The window may still be open for the rest
  of its 120 s after USB is removed; leave the device on the bench until it closes (`n` / `k`, or wait 120 s).
* Bonded clients re-encrypt with the stored keys and need no window, so monitoring on battery only works without
  the console. Bonds are stored in NVS and are expected to survive reboots and an upload without flash erase (unverified; B22);
  a full flash erase removes them.
* Limitations: no new client can be paired on battery only; removing bonds (`B`) also needs the console; without a
  confirmed power sense the firmware cannot tell that USB is attached, so nothing but the bench rule keeps a person
  away from a USB-connected device during provisioning. The device never starts pairing itself (see the protocol
  document, section 4); B6 and B24 check that pairing outside the window is refused.

Return the client `.jsonl` files and the `k` / `n` outputs with the other artifacts. Fill in the BLE table of the
device results template. A failed step is a result too: record it with what was seen.

## Hardware details that are still open

These are not known yet. Do not guess them; record what you find.

| detail | needed for |
|---|---|
| SDA / SCL GPIOs on the perfboard, and any INT lines | confirmed pin profile; stage 5 and later |
| alert LED / haptic motor: fitted, GPIO, driver, pull-down, flyback diode | enabling any actuator (separate approval; flags `AURALIS_XIAO_ACTUATOR_CONFIRMED` / `AURALIS_DEVKIT_ACTUATOR_CONFIRMED`, both 0) |
| EDA circuit: measured series resistor, divider topology, AIN3 wiring (DevKit / generic XIAO); P4: effective R3/R4, open-node offset, ADC loading (P4-E) | resistor-bench acceptance |
| P4 motor gate level during reset/boot (R14 vs the GPIO20 reset pull-up), strapping levels of GPIO2/8/9, USB_DET level with the 200 k / 330 k divider, fitted motion module (MPU6500 or MPU6050), real cell capacity | P4-1, P4-P1, P4-P2, P4-M0; register C11, C15, P4-01, P4-02, P4-03 |
| PPG physiological polarity | needs an approved protocol with an independent reference; not part of this guide |
| PPG contact threshold (10000 counts, provisional) | later tuning with approved data |
| NTC β value (3950 K assumed) and offset | calibration against a reference thermometer |

## Troubleshooting

| symptom | check |
|---|---|
| no COM port | data-capable USB-C cable; try the BOOT-button bootloader entry (stage 1, step 3) |
| no output | terminal opened after the 15 s wait: send `i`; after RESET reconnect the terminal |
| upload "failed to connect" | enter the bootloader with BOOT (stage 1, step 3), check the port again |
| `MAX30100 NOT FOUND` | the boot line's SDA / SCL GPIOs match the perfboard (stage A); pull-ups to 3V3; part ID 0x11 |
| `ADS1115 NOT FOUND` | its VDD/GND/SDA/SCL; address pin |
| many `i2c_errors` | loose wires, long wires, missing pull-ups |
| `benchmark_buffer_allocation_failed` | report it with the `memory` records; do not change the code |
| record lines cut off or missing | another program is reading the same port, or the terminal paused; close the other program and keep the terminal open |
