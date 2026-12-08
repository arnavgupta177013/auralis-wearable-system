# ESP32-C3 / ESP32 deployment, verification and benchmarking

Status on 2026-12-07:

- **Primary target: Seeed Studio XIAO ESP32-C3** (perfboard prototype). The generic ESP32 DevKit build is kept for
  the legacy breadboard.
- Both firmware builds compile without warnings for both boards.
- Every harness, parser and contract check below passes **on a PC**.
- **Nothing has run on an ESP32-C3 or an ESP32.** No device measurement exists. Every device-side result is
  **NOT RUN** until a diagnostic-firmware log from a real board has been parsed and reviewed.
- Compile-verified compatibility is not physical validation. The firmware is **not validated** on either board.
- **The XIAO's perfboard wiring is not confirmed.** The XIAO builds use a compile-test pin configuration, and the
  alert / haptic output is disabled (section 2.1).

Stress detection only (model D, WESAD laboratory stressor). Not panic or anxiety detection, not a medical device.

Related documents:

- [embedded-signal-quality-pipeline.md](embedded-signal-quality-pipeline.md): gating rules, calibration, alert policy
- [esp32-hardware-validation-guide.md](../setup-guides/esp32-hardware-validation-guide.md): step-by-step device tests
- [esp32-device-results-template.md](test-evidence/esp32-device-results-template.md): results template
- [telemetry/telemetry-contract-v1.md](telemetry/telemetry-contract-v1.md): window telemetry for a frontend

## 1. What is frozen

Nothing in this work changes model D or its arithmetic:

- logistic regression on `hr_mean`, `eda_slope_rel` and `scr_count_rel`
- 30 s windows every 5 s; BVP 64 Hz, EDA 4 Hz; float32 arithmetic
- coefficients and operating threshold (`stress_lr_D_w30.h`, byte-identical); 4-of-5 smoothing
- calibration rules, quality gates and window eligibility (`inference_pipeline.h`, `signal_quality_checks.h`,
  `auralis_features.h`, `dsp_consts.h`)

No retraining, no quantisation, no INT8, no gating change. The model digest compiled into the firmware is
`f52d357a`. It is a FNV-1a hash over the float32 constants, the window contract and the feature order.

The ESP32-C3 has **no floating-point unit** (RV32IMC). The same float32 code runs there as IEEE-754 single precision
in the compiler's software routines. The results are expected to match the host reference within the tolerances of
section 5. Whether they do, and how long it takes, is measured by the diagnostic firmware; it is not assumed. The
comment "ESP32: single-precision FPU" in the frozen `stress_lr_D_w30.h` describes the original ESP32 and is left
unchanged, because the header is byte-frozen.

The held-out LOSO findings on gating still stand. Per-subject F1 fell from 0.762 to 0.726 with gating. The sensitivity
change was significant (paired difference −0.052 [−0.093, −0.018]). Alerts were more fragmented, and the false-alarm
reduction was limited. See the pipeline document, sections 9.6 and 9.7.

## 2. Firmware structure: one sketch, two builds, two boards

| build | define | behaviour |
|---|---|---|
| normal | (default) | the operating sketch: zero step, warm-up, calibration, window reports, alert output on ACTIVE alerts **if an alert pin is configured** |
| diagnostic | `AURALIS_DIAGNOSTIC_BUILD=1` | serial menu for verification, benchmarks, sensor diagnostics, physical-fault steps and the soak run. **The alert pin, if any, is held LOW at compile time** |

Both builds compile the same production headers. The diagnostic code (`diagnostic_firmware.h`,
`device_verification.h`, `device_reference_vectors.h`) is included only when `AURALIS_DIAGNOSTIC_BUILD=1`.

The actuator is reached only through `setAlertOutput()`:

- With no alert pin configured (`AURALIS_PIN_ALERT` = −1, the XIAO default) it drives nothing at all.
- In the diagnostic build it always writes LOW.
- In the normal build it follows the pipeline's actuator request (valid windows only).
- `alertOutputInit()` is the first statement of `setup()` in both builds: a configured pin becomes an output driven
  LOW before the serial port, the sensors or anything else starts.

Static tests check that there is no other write path, no `pinMode` elsewhere and no HIGH outside the normal branch.
The pipeline still computes its decision; diagnostics record it as `actuator_requested`.

### 2.1 Boards and pins (`board_config.h`)

`board_config.h` is the only place GPIO numbers are defined. The board profile is selected by the Arduino board macro
of the FQBN. Any other board is a compile error, so pins are never guessed.

| | XIAO ESP32-C3 (primary) | ESP32 DevKit (legacy) |
|---|---|---|
| Arduino macro | `ARDUINO_XIAO_ESP32C3` | `ARDUINO_ESP32_DEV` |
| pin profile | `compile_test` until the perfboard wiring is confirmed | `breadboard_schematic_v0.3` |
| I2C SDA / SCL | GPIO6 (D4) / GPIO7 (D5): the board's documented default I2C pins, **not** the confirmed perfboard wiring | GPIO21 / GPIO22 (schematic v0.3) |
| alert / haptic output | **disabled (−1)** | GPIO25, 330 Ω + LED (schematic v0.3) |
| MAX30100 INT, MPU6500 INT | not used (polled); −1 | not used; −1 |
| confirmed on hardware | no | no (documented in the schematic, not physically validated) |

The ADS1115 carries EDA (AIN0), NTC temperature (AIN1) and the supply reference (AIN3). They use no ESP32 GPIO; the
ADS1115 is on the same I2C bus as the MAX30100 and the MPU6500.

**GPIO25 does not exist on the ESP32-C3.** The C3 has GPIO0–21. The legacy pins 21/22/25 are therefore not carried
over. No replacement actuator pin has been chosen: that needs the perfboard.

To enter the confirmed XIAO wiring, the teammate edits the block at the top of `board_config.h`
(`AURALIS_XIAO_CONFIRMED_SDA`, `_SCL`, `_ALERT`, `_PPG_INT`, `_MPU_INT`, as GPIO numbers, not Dn labels) and sets
`AURALIS_XIAO_WIRING_CONFIRMED 1`.

- Setting the flag without SDA and SCL is a compile error.
- `_ALERT` stays −1 unless the actuator wiring (driver, gate pull-down, supply) has been inspected and approved.
- The edit changes the source digest, so every evidence log identifies the pin configuration it was recorded with.

Compile-time checks (`static_assert`, exercised by a host test with 13 invalid configurations that must be refused,
and with the RISC-V compiler):

| rule | ESP32-C3 (XIAO) | ESP32 DevKit |
|---|---|---|
| pin must be a GPIO on the board header | GPIO2–10, 20, 21 (D0–D10). GPIO11–17 (SPI flash, VDD_SPI) and GPIO18/19 (USB D−/D+) are refused | GPIO0–33 without 6–11 (flash), 20, 24, 28–31; 34–39 are input-only and refused |
| actuator not on a pin that can change level during reset or boot | strapping pins GPIO2, 8, 9 (GPIO9 = BOOT button) and GPIO21 (U0TXD, ROM and IDF boot log) | GPIO0, 2, 5, 12, 15 (strapping) and GPIO1 (U0TXD) |
| no two functions on one pin | SDA, SCL, alert, PPG INT, MPU INT | same |

I2C on strapping pins is allowed: the bus pull-ups hold them HIGH, which is the normal-boot level. The XIAO's GPIO9 is
the BOOT button, so I2C there is legal but not recommended (pressing the button would short the line).

The build manifest records the pin configuration exactly as the firmware sees it. `firmware_build.py` runs
`board_config.h` through the board's own C++ preprocessor with the board macro. The normal build prints the board,
pin profile and pins at boot. The diagnostic `identity` record carries `board`, `pin_profile`, `pins_confirmed`,
`pin_sda`, `pin_scl`, `pin_alert` and `usb_cdc_serial`.

### 2.2 ESP32-C3 architecture differences that matter to this firmware

| topic | ESP32 (Xtensa LX6) | ESP32-C3 (RISC-V) | consequence and handling |
|---|---|---|---|
| cores | 2; Arduino loop on CPU1 | **1**; FreeRTOS unicore (`CONFIG_FREERTOS_UNICORE`); loop task on core 0 at priority 1 | Everything shares one core: Wi-Fi/BLE (not used), the USB stack, esp_timer and the loop. The firmware never assumed two cores: no task pinning, no cross-core code. Long diagnostic runs yield explicitly (below). |
| FPU | single precision | **none** | float32 in software; latency expected to be higher; measured, not assumed |
| cycle counter | CCOUNT | machine performance counter, CSR 0x7E2 | `esp_cpu_get_cycle_count()` on both. 32 bit; wraps every 26.8 s at 160 MHz. Checked at run time (section 6) |
| CPU clock | 240 MHz (DevKit FQBN default) | 160 MHz (XIAO, pinned) | the parser converts cycles with the reported clock, after the counter check |
| serial | UART0 via a USB-UART bridge | **native USB Serial/JTAG**, CDC on boot (`Serial` = HWCDC, GPIO18/19) | output is dropped while no terminal is open; see below |
| watchdog (core sdkconfig) | task WDT 5 s watching the CPU0 idle task; interrupt WDT 300 ms | task WDT 5 s with panic, **idle task not watched**; interrupt WDT 300 ms; brownout detector on | unchanged in this milestone (section 8) |
| SRAM | 520 KB | 400 KB, shared by instruction RAM (IRAM) and data RAM | static DRAM fits (section 3); free heap is a runtime figure |

**Single core: yields.** On the C3 nothing else runs unless the loop task blocks. The Arduino core's loop task
blocks for 5 ms every 2 s between `loop()` calls, which the normal build inherits unchanged. The diagnostic menu runs
long loops inside one `loop()` call, so it mirrors this:

- live runs (`liveStep()`) block 5 ms every 2 s;
- the synthetic harness blocks 1 ms every 64 simulated EDA periods, never inside a timed region.

The task watchdog does not watch the C3's idle task, so this is about letting other tasks run, not about avoiding a
reset.

**USB CDC serial.**

- The XIAO has no USB-UART bridge. Records written before a terminal opens the port are lost.
- The diagnostic build waits up to 15 s for a terminal before printing its boot records. The `i` command re-sends the
  `hello` and `identity` records at any time.
- With a terminal connected, HWCDC writes block for at most 100 ms (its default timeout) when the host is not reading.
  A lost record then shows as a sequence gap in the parser.
- The normal build sets the TX timeout to 0, so acquisition never stalls on the serial port: output is dropped
  instead.
- Whether opening the port resets the board depends on the terminal's DTR/RTS handling; this is not assumed. After any
  reset the USB device re-enumerates, so the terminal may need to reconnect (the guide covers this).

### 2.3 Sketch changes from the first deployment work

- **EDA tick schedule (bug fix, `acquisition_schedule.h`).** After a loop stall the old loop first pushed invalid EDA
  samples for the missed periods, timestamped earlier than the tick just processed, and only then pushed the frame
  sample. The pipeline therefore saw timestamps going backwards. Windows closed by those invalid samples also never
  updated the LED. Now:
  - the frame that was accumulating comes first, at the oldest overdue tick;
  - each missed period follows as an invalid sample at `tick + k × 250 ms`;
  - at most 40 missed periods are pushed; beyond that the clock jumps forward and the dropped periods are counted;
  - the actuator is updated after every window.

  A host check drives the schedule through 200,000 irregular polls with stalls, in four cases including a start near
  2^32 µs. It confirms that timestamps stay on the grid, never lie in the future, strictly increase, and that every
  period is either returned or counted as skipped. The schedule uses the 64-bit `esp_timer` clock on both boards, so it
  is architecture-independent.
- `setup()` and `loop()` became `sensorsInit()` and `pipelineStep()`, which both builds share.
- The normal build prints the firmware version, build, source digest, model digest, reset reason, board and pin
  profile at boot.
- Identity (`firmware_identity.h`): firmware `auralis_model_d` 0.4.0. `AURALIS_SOURCE_DIGEST` is the first 32 bits
  of the SHA-256 over the sketch sources; 0 means unknown, e.g. an Arduino IDE build.

## 3. Reproducible builds

```
python firmware/esp32/tools/firmware_build.py --clean                       # XIAO ESP32-C3, both builds + manifest
python firmware/esp32/tools/firmware_build.py --board esp32_devkit --clean  # legacy DevKit
python firmware/esp32/tools/firmware_build.py --digest                      # source digest only
python firmware/esp32/tools/firmware_build.py --list-ports                  # arduino-cli board list (read-only)
python firmware/esp32/tools/firmware_build.py --print-upload-command --mode diagnostic --port COM5   # prints only
```

Pinned configuration (every board menu option stated, so a changed core default cannot change the build):

| | XIAO ESP32-C3 (default) | ESP32 DevKit |
|---|---|---|
| FQBN | `esp32:esp32:XIAO_ESP32C3:CDCOnBoot=default,PartitionScheme=default,CPUFreq=160,FlashMode=qio,FlashFreq=80,FlashSize=4M,UploadSpeed=921600,DebugLevel=none,EraseFlash=none` | `esp32:esp32:esp32:JTAGAdapter=default,PSRAM=disabled,PartitionScheme=default,CPUFreq=240,FlashMode=qio,FlashFreq=80,FlashSize=4M,UploadSpeed=921600,LoopCore=1,EventsCore=1,DebugLevel=none,EraseFlash=none,ZigbeeMode=default` |
| MCU, clock | esp32c3, 160 MHz | esp32, 240 MHz |
| flash | 4 MB; QIO bootloader (`build.boot=qio`), image header DIO (`build.flash_mode=dio`, the core's standard pairing), 80 MHz | same |
| partitions | default: 1,310,720 B app (two OTA slots), SPIFFS | same |
| USB | CDC on boot (`ARDUINO_USB_MODE=1`, `ARDUINO_USB_CDC_ON_BOOT=1`) | USB-UART bridge |
| compiler | `riscv32-esp-elf-gcc (crosstool-NG esp-13.2.0_20240530) 13.2.0`, `-march=rv32imc_zicsr_zifencei` | `xtensa-esp32-elf-gcc` esp-13.2.0 |
| toolchain | arduino-cli 1.6.0, core esp32:esp32 3.1.3, IDF libraries `idf-release_v5.3-489d7a2b-v1` | same |

The XIAO `CDCOnBoot` option `default` means "Enabled" in this core's menu. The board identifier, menus and defaults
were taken from the installed core's `boards.txt` and variant `pins_arduino.h`, and checked against Seeed's XIAO
ESP32-C3 documentation.

The tool:

- checks the pinned toolchain, and checks the board's expanded build properties against the expected ones (MCU, CPU
  clock, bootloader flash mode, flash frequency and size, partitions, USB CDC, compiler). A mismatch stops the build;
- reads the pin configuration through the board's preprocessor and refuses to build if the profile does not match
  the board;
- compiles with `--warnings all` and fails on any warning. The verbose compile line of the XIAO build confirms
  `-Wall -Wextra`, `-DARDUINO_XIAO_ESP32C3`, `-DARDUINO_USB_CDC_ON_BOOT=1` and no `-w`;
- passes the defines through `build.defines`, the user hook in the core's `build.extra_flags`;
- writes `firmware/esp32/build/<board>/build_manifest.json` (git-ignored) with:
  - board, pinned FQBN, architecture, serial type and pin configuration
  - source digest and per-file SHA-256
  - model digest and parameter bytes
  - reference digest
  - toolchain, compiler and the board's expanded properties
  - flash and static RAM figures
  - `.bin` / `.elf` SHA-256 and MD5
  - git commit and whether the sketch folder differs from it

It never uploads.

**Binary reproducibility.** The core's chip report embeds `__DATE__` and `__TIME__`, so the tool sets
`SOURCE_DATE_EPOCH` to the commit time of HEAD. Two consecutive clean XIAO builds gave byte-identical `.bin` and
`.elf` files for both modes (verified 2026-12-07; the generic ESP32 build was verified the same way on 2026-12-06). A
binary is reproducible from:

- the source digest
- the epoch recorded in the manifest
- the pinned toolchain and FQBN

The diagnostic firmware reports the running image's MD5 (`identity.app_md5`). The parser compares it with the
manifest; the comparison is informational until confirmed on a device.

### Compile-time resources (2026-12-07, clean builds, source digest `68069868`)

| board, build | warnings | flash (app) | static RAM (`.data` + `.bss`) |
|---|---|---|---|
| XIAO ESP32-C3, normal | 0 | 321,556 B of 1,310,720 (24.5 %) | 55,944 B of 327,680 (17.1 %) |
| XIAO ESP32-C3, diagnostic | 0 | 378,090 B of 1,310,720 (28.8 %) | 103,328 B of 327,680 (31.5 %) |
| ESP32 DevKit, normal | 0 | 334,360 B (25.5 %) | 64,344 B (19.6 %) |
| ESP32 DevKit, diagnostic | 0 | 382,216 B (29.2 %) | 111,896 B (34.1 %) |
| *ESP32 DevKit before this change (digest `54137f01`)* | *0* | *normal 333,964 B; diagnostic 381,136 B* | *normal 64,344 B; diagnostic 111,888 B* |

- The C3 normal build is 12,804 B smaller in flash and 8,400 B smaller in static RAM than the DevKit build of the same
  sources. The difference comes from the other architecture and core libraries; it was not analysed further.
- The DevKit grew by 396 B (normal) and 1,080 B (diagnostic) for the board, pin and timer-check reporting.
- XIAO normal build sections: `.iram0.text` 52,788 B, `.dram0.data` 5,680 B, `.dram0.bss` 50,264 B, `.flash.text`
  191,444 B, `.flash.rodata` 57,384 B. On the C3, IRAM and DRAM come out of the same 400 KB SRAM, so the heap left
  at runtime is smaller than "327,680 − static RAM" suggests. Only the device can report it.

These are linker figures for static allocation only. Heap, stack and latency are **runtime** quantities. Only the
diagnostic firmware can report them (`memory`, `health`, benchmark records), and **none has been measured** on either
board.

Runtime memory to be measured on the XIAO:

- The benchmark buffers (about 65 kB) are taken from the heap for the benchmark run only, allocated before timing and
  freed afterwards. A failed allocation emits an `error` record and the benchmark test fails; it can never pass.
- The diagnostic loop task has a 16 KB stack (normal build 8 KB, the core default). The diagnostic firmware reports
  its high-water mark.
- The diagnostic serial TX buffer is 4 KB.

Model storage:

- The frozen constants are 36 B (3 weights, bias, 3 imputer medians and 2 thresholds, all float32), far under the
  100 kB target.
- The compiler folds them into code, so they have no symbols in the ELF.
- At runtime the calibration stores two floats (`sigma_lp_cal`, `sigma_ph_cal`).

**Future BLE (not added in this milestone).** The BLE stack is not linked. On the C3 it would share the single core
and the 400 KB SRAM with acquisition. It must be sized and its effect on loop timing and acquisition loss measured,
with the soak, before it is relied on. The telemetry contract
([telemetry-contract-v1.md](telemetry/telemetry-contract-v1.md)) is transport-independent.

**I2C scheduling.** The MAX30100 (FIFO polled every 20 ms), the ADS1115 (non-blocking single-shot conversions,
4 Hz frames) and the MPU6500 (every 20 ms) share one 400 kHz bus. All three are polled from the loop task, with no
interrupt lines and no second core involved. The acquisition timing on the C3 (loop maximum, FIFO overflow, missed
EDA periods) is measured by the soak; it is not assumed.

### Flashing (manual, after approval only)

1. `--list-ports` shows the board's COM port (on Windows the XIAO's native USB normally appears as a "USB JTAG/serial
   debug unit"; confirm by unplugging and re-plugging).
2. Check the board against the BOM (Seeed Studio XIAO ESP32-C3).
3. `--print-upload-command` prints the command. A person runs it. The tool never runs upload or flash commands.
4. If the upload cannot connect, enter the bootloader by holding BOOT while connecting USB (or while pressing RESET).

Details: the hardware validation guide.

## 4. Evidence records

The diagnostic firmware and the host harness print one record per line:

```
AUR1 <json> *<crc32>
```

- Schema `auralis.device-evidence`, version 1. Lines are bounded to 4096 bytes (2048 before the Rev C milestone); the
  worst-case telemetry record is 1,595 characters and the worst-case device-status record with the hardware object
  3,116 characters, as checked by host tests. A longer or too deeply nested record becomes a `line_overflow` error
  record.
- The CRC-32 (IEEE, as `zlib.crc32`) covers the JSON text.
- `seq` counts records per boot; a `hello` with `seq` 0 starts a new boot.
- Floats are printed with `%.9g`, which round-trips float32 exactly. Non-finite values are the strings `"nan"`,
  `"inf"`, `"-inf"`.
- A record that would overflow its line is replaced by an explicit `error` record.

`hello` carries:

- platform (`esp32` for the chip family, `host` on a PC), **board** (`xiao_esp32c3`, `esp32_devkit`, `host`),
  build and firmware version
- source, model and reference digests
- timer (`riscv_pccr` on the C3, `xtensa_ccount` on the ESP32, `synthetic` on the host)
- CPU MHz, reset reason and a random boot id

Human-readable lines without the `AUR1` prefix are allowed and ignored.

**What the checks prove, and what they do not.**

- The CRC-32 detects corrupted or truncated lines.
- The digests show that a log is consistent with a given source tree, build and model.
- Neither is authentication, and neither proves which physical device produced a log. That rests on the operator's
  record of the test in the results template.
- Synthetic fixtures and host logs are never hardware evidence.

**Parser:** `firmware/esp32/tools/device_evidence.py <log> --manifest firmware/esp32/build/xiao_esp32c3/build_manifest.json
[--out-dir D] [--eda-rel-tolerance X]`, standard library only. It:

- validates envelope, CRC, JSON, required fields per record type and schema version;
- detects missing, duplicate, out-of-order, truncated and malformed records, and counts boots;
- rejects identity mismatches: model digest ≠ frozen model; reference digest ≠ reference vectors; source digest ≠
  manifest; board ≠ manifest board (or a manifest without a board); build mode not in the manifest; several
  identities in one log;
- requires a passing cycle-counter check before any latency target (section 6);
- recomputes every verdict and statistic from the raw records, ignoring the device's own verdicts and summaries
  except to check them;
- evaluates acceptance and writes `device_evidence_summary.json` and `device_evidence_report.md`.

| status | meaning |
|---|---|
| PASS / FAIL | recomputed from records |
| NOT RUN | no record of that test |
| INCOMPLETE | records, identity, sample count, a verified cycle counter or a confirmed circuit are missing |

Nothing is estimated.

| evidence class | when it is given |
|---|---|
| `DEVICE` | platform `esp32`, a non-synthetic timer and a firmware identity (source digest, board, build) verified against a manifest |
| `DEVICE (firmware identity unverified)` | an ESP32 log without a matching manifest; latency targets stay INCOMPLETE |
| `HOST (not device evidence)` | a PC run |
| `UNVERIFIED` | anything else |

Raw logs belong in `firmware/esp32/evidence/`, which git ignores. There is no database or web service.

## 5. On-device numerical parity

Expected values come from the frozen Python implementation. `software/ml-models/wesad_edge_model/src/device_reference_vectors.py`
generates `device_reference_vectors.h` and `firmware/esp32/verification/device_reference_v1.json` (reference digest
`c6f09e02`), and `--check` regenerates both and compares.

All inputs are **synthetic** and redistributable: no WESAD signal, participant-derived feature vector, restricted
prediction or identifier.

The reference is board-independent. On the C3 the float32 arithmetic runs in software. That is IEEE-754 single
precision as well, so the same tolerances apply. A difference beyond them on the device is a finding to investigate,
not a reason to widen a tolerance.

### 5.1 Model level (`m`, `g`)

| check | content | expected values from |
|---|---|---|
| model_parity | 207 feature vectors: 120 normal, 65 threshold-boundary, 12 extreme, 10 non-finite. Feature order, logit, decision, three repeated calls bit-identical | float32 evaluation of the frozen model in Python |
| gate_cases | 32 constructed window states (calibration, contact, saturation, discontinuity, stale, flat/railed, clock, rate, EDA invalid / flat / low, non-finite features, beat count). Eligibility, reason bits, window alert | Python port of the gating rules |
| alert_seqs | 7 sequences, 66 steps of valid / withheld / not-ready windows. Window alert, 4-of-5 smoothing, alert state NONE / ACTIVE / SUSPENDED_SIGNAL_LOSS, actuator request | Python smoother and alert policy |
| cal_cases | 20 constructed calibration statistics. Accept / reject flags | `src/predict.py` calibration rules |

**Tolerances**, fixed in advance from the established float32 replay parity:

- hr_mean 1e-3 bpm, eda_slope_rel 1e-4, scr_count_rel exact, logit 1e-4.
- Classification must be exact. The only exception is a reported threshold-ambiguous case where
  |z_ref − threshold| ≤ 1e-4: 33 of the 207 vectors are deliberately placed there.
- Auxiliary statistics, fixed with the parser before any device run: ppg_quality 1e-6; eda_mean and eda_range 1e-4.

### 5.2 End to end (`e`)

Integer-exact synthetic signals run through the production code:

- **PPG:** a deterministic LCG, a pulse table and SCR shapes feed a simulated MAX30100 register FIFO (WR / RD / OVF
  with the data sheet's overflow semantics). A mirror of the sketch's `ppgService` reads it, including the I2C-failure
  and 2 s silence re-initialisation paths.
- **EDA:** simulated ADS1115 frames, mirrored from the sketch's tick logic, including partial frames during stalls.

Expected windows are the host golden in the reference JSON. A device run must match it within the tolerances.

| # | scenario | what it exercises |
|---|---|---|
| 0 | grid_reference | signals straight onto the 64 Hz / 4 Hz grid; also compared against `src/stream_ref.py` in float32 |
| 1 | nominal_acquisition | full acquisition path, calibration accepted, one stress segment, one alert |
| 2 | rate_offset_and_read_jitter | sensor clock offset and irregular FIFO reads (rate estimation, resampling) |
| 3 | calibration_rejected_flat_eda | flat EDA throughout: calibration rejected with `eda_flat`, never valid |
| 4 | calibration_interrupted | EDA disconnect during calibration: interruption, warm-up, recalibration |
| 5 | ppg_contact_loss_during_alert | contact loss while ACTIVE: alert suspended, never actuated on a non-valid window |
| 6 | ppg_saturation | 5 s at full scale |
| 7 | fifo_overflow | 0.5 s FIFO stall: overflow counted (15 samples lost), discontinuity, recovery |
| 8 | ppg_i2c_failure_and_silence | 1 s of failed reads, then 3 s silence: re-initialisation |
| 9 | eda_faults | disconnect, short, ADC rail, conversion errors |
| 10 | loop_stall_and_skipped_ticks | 3 s and 12 s loop stalls: missed EDA periods as invalid samples, skipped periods counted |
| 11 | flat_ppg | 40 s mid-range flat PPG |
| 12 | corrupted_ppg_samples | 5 s of corrupted raw samples |
| 13 | repeated_fault_cycles | 40 min, 4 stress segments, 8 contact losses: repeated suspension and recovery |
| 14 | large_timestamp_offset | nominal scenario starting at 4,295,000 s on the host clock (past 2^32 µs); must equal scenario 1 |
| 15 | benchmark_workload | 5,600 s nominal acquisition with 6 stress segments (benchmarks only) |

Each scenario also has design expectations (`check_design`):

- when windows must be withheld and with which reason
- when validity must return
- where an alert may or must be active
- that no non-valid window requests the actuator

Host result: 15 scenarios, 2,188 windows, all expectations met. Scenario 0 matches `stream_ref.py` with maximum
differences hr 4.9e-7 bpm, slope 5.5e-6, logit 6.0e-7, and 0 decision mismatches over 61 valid windows. The parser
also reports simulated recovery durations.

**Behaviour finding (flat_ppg, consistent with the frozen rules).** A mid-range flat PPG segment does not trip the G1
flat/railed rule unless the whole raw window is flat or sits at the window's own extremes. The window is withheld only
when fewer than 15 beats remain in the 30 s window, through the beat-count rule. On the synthetic signal, windows ending
up to about 15 beat periods after the flat segment began are still scored. This follows the frozen gating design. It is
recorded for the hardware evaluation, not changed.

## 6. Latency benchmarks (`b`)

**Timer.** `esp_cpu_get_cycle_count()` through the ESP-IDF HAL:

- ESP32-C3: the machine performance counter (CSR 0x7E2), timer name `riscv_pccr`.
- ESP32: CCOUNT, timer name `xtensa_ccount`.

Both counters are 32 bit. On the C3 at 160 MHz the counter wraps every 26.8 s. Every timed region is far shorter and
is computed as an unsigned difference, which is exact across one wrap. Results are converted to µs with the CPU clock
the device reports (XIAO 160 MHz, DevKit 240 MHz).

**Run-time counter check (`timer_check` record).** The C3 counter is enabled from reset: neither the IDF bootloader
nor the application enables it (checked by disassembling the core's libraries and bootloader), and IDF itself reads it,
so it relies on the same reset default. This was not verified on a device, so before every benchmark run the firmware
busy-waits 200 ms on `esp_timer` (the independent 1 µs system timer) and records cycles, elapsed µs, cycles per µs
and the CPU clock. The parser allows latency targets only if:

- cycles per µs agree with the CPU clock within 2 %;
- the benchmarks report the same clock;
- the samples are not all zero.

Otherwise the targets are INCOMPLETE. A stopped counter or a wrong clock can therefore never produce a PASS. The 2 %
tolerance is a sanity check on the counter, not an acceptance target: the CPU clock and esp_timer derive from the same
crystal.

Measurement rules:

- `Serial.flush()` runs before timing starts. No output happens inside a timed region, and all records are printed
  after timing.
- Results go to a volatile sink and inputs are read through volatile loads, so the compiler cannot remove the timed
  work.
- Interrupts (USB, FreeRTOS tick, esp_timer) are not disabled. On the single-core C3 they can land inside a timed
  region and appear in P99 and max. This is the latency the pipeline actually sees.
- Every raw sample is printed. The parser recomputes n, min, median, P95, P99 and max with nearest-rank percentiles
  (`r = ceil(p·n/100)`) and checks them against the device's own summary.
- Missing measurements or failed allocations cannot pass. Fewer than 1000 samples, a missing chunk, a tampered summary
  or an allocation error gives INCOMPLETE or FAIL.

| benchmark | timed region | warm-up / samples | workload |
|---|---|---|---|
| model_inference | `auralis_logit` + `auralis_window_alert`, one feature vector | 200 / 2000 | the finite synthetic model vectors, cycled |
| timer_overhead | two consecutive counter reads | – / 2000 | – (reported, not subtracted) |
| feature_to_decision | the `ip_push_eda` call that closes a window: features, gating, model, smoother, alert state | 20 windows / up to 1100 | benchmark_workload, RUNNING phase |
| feature_extraction | `fe_compute_window` on the same window | 20 / up to 1100 | as above |
| bvp_sample_push | `ip_push_bvp`, one 64 Hz sample (every 64th timed) | 100 / 2000 | as above |
| ppg_burst_frontend | `ppg_fe_push_burst`, one FIFO poll | 100 / 2000 | as above |
| eda_sample_push | `ip_push_eda` without a window, RUNNING | 100 / 2000 | as above |
| eda_sample_push_calibrating | `ip_push_eda` without a window, CALIBRATING (calibration statistics) | 100 / 2000 | calibration of benchmark_workload |
| eda_frame_conversion | `eda_frame_finish`, one 250 ms frame → one sample | 100 / 2000 | as above |
| calibration_finish | the `ip_push_eda` call that ends the 300 s calibration | – / 1 per calibration | as above |

On the host the synthetic timer yields 1,028 feature-to-decision samples and 1,040 calibrating samples. That checks the
plumbing only; host timings are never reported as device latency.

### Proposed acceptance targets and what can be measured

The targets are unchanged by the board change.

| target | how it is evaluated | measurable now? |
|---|---|---|
| model parameters < 100 kB | manifest: 36 B | **yes** (static; PASS) |
| inference P95 ≤ 10 ms | `model_inference`, ≥ 1000 device samples, counter check passed | needs a device log |
| feature-to-decision P95 ≤ 100 ms | `feature_to_decision`, ≥ 1000 device samples, counter check passed | needs a device log |
| exact parity | model, gate, alert, calibration, e2e statuses | needs a device log (host: PASS) |
| zero crashes or resets | one boot in the soak log; reset reasons in `hello` | needs a device log |
| zero alerts on invalid windows | e2e design checks (simulated), soak telemetry and fault steps (live) | simulated: host PASS; live: needs a device log |
| acquisition loss < 1 % | soak: PPG samples lost to overflow / (samples + lost); EDA periods missed or skipped / all periods | needs the bench soak |
| 120 min continuous operation | `soak_end.uptime_s` ≥ 7200 s, completed, one boot | needs the bench soak |
| heap and stack | `memory` / `health`: free, minimum free, largest block, loop-task high-water mark | needs a device log; no target set |
| deadline misses, loop time | `health.deadline_misses` (missed or skipped EDA periods), `loop_max_us`, iterations over the 20 ms PPG poll | needs the bench soak; no target set |
| recovery duration | simulated: parser from e2e; physical: `fault_step.recovery_s` (includes operator reaction) | simulated: yes; physical: needs the bench |
| I2C failures, overflows, dropped samples | `ppg_stats`, `eda_frame_stats`, `health` | needs a device log |

**Soak workload:**

- all sensors on the perfboard; PPG facing a fixed white card; a 1 MΩ resistor on the EDA terminals;
- MAX30100 at 100 sps polled every 20 ms; ADS1115 frames at 4 Hz; one telemetry record per window over USB CDC;
- nobody wears the device; the board is powered from the PC's USB port on the bench.

With the fixed resistor, calibration is rejected (`eda_flat`) and repeated. The soak therefore tests acquisition and
pipeline stability, not detection quality.

## 7. Sensor diagnostics

| sensor | diagnostic | status of the hardware question |
|---|---|---|
| MAX30100 | `p`: reads back part ID, rev ID, mode, SpO2 and LED configuration; then 60 s with sample rate, samples, overflow loss / events, FIFO maximum, poll time, raw min / max / mean, saturated and below-contact counts, flat/railed flag, timing resyncs, I2C errors, re-initialisations | functional only. The contact threshold (10000) stays **provisional** |
| PPG polarity | `o <label>`: raw mean and SD with a reflective target at set distances | checks only the sign of the sensor transfer. **Physiological polarity needs an approved protocol with an independent reference** |
| ADS1115 / EDA | `d`: address, configuration written and read back, supply; 30 s of frames with integrity-invalid frames (missing supply, too few conversions, rail, out of range), no-contact and shorted frames, conversion errors, mean node code, conductance, frame period min / max | functional |
| EDA conversion | `z` zero step, then `r <ohms>` per resistor: nominal R, reference G = 10⁶/R µS, measured mean (zero-corrected) and SD, absolute and relative error; repeat for repeatability | **acceptance blocked**: needs the measured series resistor, the built divider topology and the AIN3 wiring confirmed, then an agreed `--eda-rel-tolerance` (parser: INCOMPLETE until then) |
| NTC | `t`: node voltage, resistance, temperature with β = 3950 K (not stated by the seller) | interface only; not a model input; β needs calibration |
| MPU6500 | `t`: WHO_AM_I, mean and SD of \|a\| at rest | interface only; calibration motion rule and diagnostics; not a model input |
| MAX30102 | – | future PCB only; no driver, no migration |

## 8. Faults, recovery and watchdog

| fault | simulated (host + device, e2e) | physical (bench, `f ...`) |
|---|---|---|
| PPG contact loss, incl. during an alert | scenarios 5, 13 | `ppg_contact` |
| PPG saturation | 6 | – |
| FIFO overflow | 7 | – (observed through `ppg_stats`) |
| I2C failure, sensor silence, re-initialisation | 8 | `ppg_unplug`, `ads_unplug` |
| EDA disconnect / short / rail / frame errors | 9, 4 | `eda_open`, `eda_short` |
| invalid or stale frames, incomplete windows | 4, 7, 8, 9, 10, 12 | – |
| timestamp discontinuity, loop stalls, skipped periods | 10, schedule check | – |
| timestamp rollover past 2^32 µs | 14, schedule check | – |
| calibration rejection / interruption | 3, 4 | – |
| repeated recovery | 13 | repeat any `f` step |

Simulated and physical faults are labelled separately (`fault_step.origin = "physical"`).

A physical fault step passes only if:

- the baseline was healthy;
- the fault was detected within 60 s;
- recovery came within 60 s of the restore prompt;
- no non-valid window requested the actuator;
- the operator confirms they applied the fault as described.

Physical faults use signal jumpers only, never power wires, and the board is never worn.

**Actuator fail-safe in software (both boards, every path).** The diagnostic build has no HIGH write path at all.
Without a configured alert pin, no build drives any pin. With a pin configured:

- it is driven LOW first in `setup()`;
- the normal build drives it only from a valid window's actuator request;
- calibration blinking and non-running phases go through the same function;
- a halted start-up (missing sensor) leaves it LOW;
- benchmarks and the synthetic harness never touch it.

### 8.1 Watchdog and reset reason

The pinned watchdog **configuration** is unchanged. Settings checked in the core's `sdkconfig.h` (esp32-arduino-libs
`idf-release_v5.3-489d7a2b-v1`):

| setting | ESP32 DevKit | ESP32-C3 (XIAO) |
|---|---|---|
| task watchdog | enabled, 5 s, panic; watches the CPU0 idle task only | enabled, 5 s, panic; **idle task not watched** |
| interrupt watchdog | 300 ms | 300 ms |
| brownout detector | enabled | enabled |
| FreeRTOS | dual core | unicore, 1000 Hz tick |
| loop task stack | 8 KB (diagnostic build 16 KB) | 8 KB (diagnostic build 16 KB) |

The Arduino loop task is still **not** subscribed (`enableLoopWDT()` is not called). Since the reliability milestone
the firmware adds one task-watchdog **user**, `auralis_progress`, fed only while acquisition makes progress
(`progress_watchdog.h`; design: `embedded-reliability-and-alert-management.md` section 5). Scope:

- the normal build: always, after `setup()`;
- the diagnostic build: during live runs only.

Effect: a hung loop, or a loop that stops acquiring, resets the device within 7.5 s. Repeated abnormal resets latch a
fault. Both builds report the reset reason at boot. `w` reports the configuration, the progress watchdog and the reset
history.

The four requirements recorded at the end of the previous milestone, with their status:

1. C3-compatible watchdog integration. Decide whether to subscribe the loop task (or a dedicated acquisition task) to
   the task watchdog. On the C3 only an explicit subscription detects a hung loop, because the idle task is not
   watched. Pick a time-out above the longest legitimate blocking path: I2C time-outs plus a full window computation
   with software float32, measured on the device.
2. Safe reset recovery. After a watchdog, panic or brownout reset, start cleanly from ZERO / warm-up / calibration,
   report the reset reason in telemetry, and never resume a previous alert state across a reset.
3. Actuator fail-safe in hardware. The actuator output must be OFF during reset, boot and flashing, when every GPIO is
   an input. That needs an external pull-down on the driver input (section 9). The actuator pin must stay off
   strapping and boot-log pins (enforced at compile time).
4. Verify each of these on the bench with deliberately induced hangs and resets before relying on them.

Status: items 1-3 are implemented in software (`embedded-reliability-and-alert-management.md`). The pull-down in
item 3 remains an electrical requirement. Item 4 is section 8.2, NOT RUN.

### 8.2 Hardware validation of the reliability layer (all NOT RUN)

Bench only: no worn testing, no human testing, and nothing is attached to a person. USB power from a laptop on
battery or an isolated supply. Record the serial log with `device_evidence.py` and keep it outside the repository
until reviewed. Owner: hardware (Arnav). Results go into the device results template.

| # | procedure | build | pass criterion |
|---|---|---|---|
| R1 | **Watchdog stall:** command `W`. 10 s live, then acquisition stops while the loop keeps running. Keep logging across the reset. | diagnostic | the parser reports `watchdog_stall` PASS (new boot, reset reason `task_wdt`); the reset comes about 7.5 s after the stall begins |
| R2 | **Reset latch:** repeat R1 three times without power-cycling. Then power-cycle once. | diagnostic, then normal | after the third abnormal reset, `w` shows `repeated_reset_latched` true; the normal build prints LATCHED FAULT and never drives the actuator; `L` clears it and a new calibration follows; a power-on reset clears the count |
| R3 | **Sensor unplug and replug, MAX30100:** during a live run, disconnect the PPG board's SDA for 30 s, then reconnect it. | diagnostic `s 5` | a fault within about 2 s; first recovery attempt at once, then at intervals of 2, 4, 8, 16, 32 s (no tight loop; loop progress continues, so no watchdog reset); data again within one attempt after reconnecting; `device_status` shows `sensor_fault`, then `recovery`, then `monitoring_ready` after a valid window |
| R4 | **Sensor unplug and replug, ADS1115:** same as R3 on the ADS1115's SDA. Separately, remove one EDA electrode for 70 s. | diagnostic `s 5` | the bus fault gives `eda_sensor` and bounded recovery; electrode removal gives NO sensor fault, but after 60 s `last_invalidation` = `prolonged_eda_loss` and recalibration is required |
| R5 | **Boot without a sensor:** power on with the MAX30100 unplugged, then plug it in. | normal | no halt; STATUS shows the `ppg_sensor` fault; recovery when plugged; zero, warm-up and calibration follow |
| R6 | **Actuator off-timer (scope on the driver input, LED or motor):** only after the driver, flyback diode and **external pull-down** have been inspected and the actuator flag set (`AURALIS_DEVKIT_ACTUATOR_CONFIRMED=1`, or the XIAO pins confirmed plus `AURALIS_XIAO_ACTUATOR_CONFIRMED=1`). | normal | every pulse ≤ 2.0 s, gaps ≥ 4 s, at most 4 episodes per hour; no `ACTUATOR TIMER FAULT` line, and no `off-timer cap tripped` or `TIMER FAULT` note on any `STATUS` line |
| R7 | **Pin state during reset, boot and flashing:** scope the driver input while pressing reset, power-cycling and flashing. | any | the driver input stays LOW throughout (needs the external pull-down; the firmware drives the pin only after `setup()` begins) |
| R8 | **PPG acquisition integrity, non-human bench** (measurement; no person, no skin in the optical path, no threshold change). EDA on the fixed bench resistor. Run `p` (60 s) once per condition: (a) white card fixed 5 mm above the sensor; (b) black card pressed on the sensor (obstruction); (c) sensor uncovered, steady room light; (d) uncovered, desk lamp switched on and off every ~5 s (ambient light); (e) uncovered, under a mains-powered LED lamp at 10 cm (flicker); (f) white card slid slowly back and forth on the sensor (surface motion); (g) during (a), disconnect the MAX30100 SDA for 20 s and reconnect it. Then, in the normal build with `v` (CSV), leave condition (a) for 10 min after calibration (recovery eligibility). | diagnostic `p`; normal `v` | per condition, record from the final `ppg_stats`: `pulse_blocks_pass` / `_fail`, `pulse_ratio_min` / `_max`, `beat_rule_accepts`, `beat_rule_hr_bpm`, `flat_railed`, `below_contact`. PASS for (a), (b), (c), (g): `pulse_blocks_pass` = 0 (for (g): no block evaluated while disconnected, sensor fault then recovery). (d), (e), (f) are measurements: any passing block is a documented limitation, reported, never answered by changing the limit without review. Normal build: no VALID window, `reliability_state` never `monitoring_ready`, `actuator_commanded` 0 throughout, `ppg_no_pulse_evidence` in every withheld window's reasons. Recovery with a real pulse is NOT RUN (needs an IEC-approved protocol or a validated optical pulse simulator) |

Until R1-R7 pass on a board, its reliability layer is **software-verified only**. Telemetry and app integration
(Rohan): the `device_status` contract is `telemetry/device-status-v1.schema.json`, validated by
`tools/telemetry_contract.py`. A sample is `telemetry/fixtures/device_status/reliability_session.jsonl`. Telemetry v1
is unchanged.

## 9. Electrical assumptions software cannot verify

The firmware and its checks assume the following. None can be seen from software; each needs inspection or
measurement on the perfboard (the guide's wiring checklist):

1. The I2C bus has pull-ups to 3.3 V (not to the MAX30100 board's own 1.8 V rail alone; the breadboard needed
   2.2 kΩ to 3V3). All four I2C devices run at 3.3 V logic; nothing drives a XIAO pin above 3.3 V.
2. SDA and SCL go to the GPIOs entered in `board_config.h`, and no sensor INT line is wired to a strapping pin in a
   way that holds it at the wrong level during reset.
3. The actuator (LED or haptic motor), when fitted, is driven through a transistor or driver, not straight from the
   GPIO, with an external pull-down on the driver input, so it stays OFF while the GPIO floats during reset, boot and
   flashing. A motor needs a flyback diode and its own supply path. None of this is fitted or approved yet.
4. The EDA divider (330 kΩ series resistor, electrode terminals to GND) and the AIN3 supply-reference wire are built
   as in schematic v0.3; the actual resistor value is measured.
5. The NTC divider is 10 kΩ 1 % to 3V3 on AIN1.
6. The XIAO's 3V3 regulator supplies all sensors within its rating. Bench power comes from a PC USB port. The device
   is not worn.
7. The ADS1115 ADDR pin selects one address in 0x48–0x4B (found automatically); the MAX30100 is at 0x57 and the
   MPU6500 at 0x68 (AD0 low).
8. Before the compile-test XIAO firmware runs on the assembled perfboard, GPIO6 and GPIO7 are either the I2C lines or
   unconnected. At boot the firmware starts I2C there, and the core's I2C driver enables the internal pull-ups
   (`esp32-hal-i2c.c`), which would weakly drive anything else connected to those pins. The guide therefore puts the
   wiring confirmation before flashing the perfboard.

## 10. Host verification (2026-12-07, MSVC 2022, `/O2 /fp:precise /W4 /WX`)

| check | result |
|---|---|
| generator `--check` | reference header, JSON and telemetry fixtures up to date; reference digest `c6f09e02` |
| model parity | 207 / 207 PASS, max \|Δz\| 5.4e-7; 33 threshold-ambiguous by construction |
| gate | 32 / 32 PASS |
| alert | 66 / 66 PASS |
| calibration | 20 / 20 PASS |
| end to end | 15 scenarios, 2,188 windows, PASS; scenario 14 identical to scenario 1 |
| acquisition schedule | 4 cases × 200,000 polls, 0 violations |
| worst-case record | telemetry 1,595 characters < 2,048 |
| parser on the host log | evidence class HOST; identity INCOMPLETE (no source digest); latency targets NOT RUN |
| board configuration | host C++ compiler: 4 valid configurations compile; 13 invalid, conflicting or unsafe ones are refused by a pin rule. The RISC-V compiler refuses the actuator on GPIO9 the same way |
| test module | `tests/test_device_verification.py`: 60 tests (parser fixtures including board mismatch and the cycle-counter check; telemetry contract; build tool board profiles and pin parsing; board configuration; static actuator, pin, USB CDC, timer and schedule checks) |

## 11. Open items and blockers

**Device evidence is needed for every stage of the guide.** Hardware questions that block acceptance:

1. **XIAO perfboard wiring:** the GPIOs used for SDA and SCL, any sensor INT lines, and the actuator (if any).
   Until confirmed, the XIAO firmware runs the compile-test profile with the actuator disabled.
2. Actuator driver and pull-down (section 9, item 3) before any actuator pin is enabled.
3. EDA circuit: the measured series resistor, the built divider topology and the AIN3 wiring, then a tolerance for
   the resistor bench.
4. PPG physiological polarity: needs an approved protocol with an independent reference.
5. PPG contact threshold: stays provisional.
6. NTC β value: needs calibration against a reference thermometer.
7. Reliability layer bench tests R1-R8 (section 8.2), and the actuator driver review before any actuator flag is
   set.

Software acceptance (this document) is not physical device acceptance. Neither board may be described as validated
until a parsed DEVICE log from it has been reviewed and signed off in the results template.
