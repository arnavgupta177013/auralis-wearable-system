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
recovery times include your reaction time.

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

## Hardware details that are still open

These are not known yet. Do not guess them; record what you find.

| detail | needed for |
|---|---|
| SDA / SCL GPIOs on the perfboard, and any INT lines | confirmed pin profile; stage 5 and later |
| alert LED / haptic motor: fitted, GPIO, driver, pull-down, flyback diode | enabling any actuator (separate approval) |
| EDA circuit: measured series resistor, divider topology, AIN3 wiring | resistor-bench acceptance |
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
