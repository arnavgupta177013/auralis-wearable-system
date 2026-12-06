# XIAO ESP32-C3 / ESP32 deployment and benchmarking infrastructure: test record (2026-12-06/07)

Sanitised outputs of the host verification described in `../esp32-deployment-and-validation.md`.

- **Host PC only.** Nothing here ran on an ESP32-C3 or an ESP32. No value in this record is a device measurement.
- Compiling for a board is not running on it: the builds below are compile-verified compatibility only.
- All device-verification inputs are synthetic.
- Real-data results appear only as pass/fail counts of the existing test tiers.

Environment: Windows 11, MSVC 2022 (`cl /O2 /fp:precise /W4 /WX`), Python 3.11.6, arduino-cli 1.6.0 with esp32:esp32
3.1.3 (IDF libraries `idf-release_v5.3-489d7a2b-v1`; riscv32-esp-elf-gcc and xtensa-esp32-elf-gcc esp-13.2.0).
Branch `feature/esp32-deployment-benchmarking` from `main` at c42da54 (uncommitted working tree).

## 1. Firmware builds (2026-12-07, source digest `68069868`; nothing uploaded)

`python firmware/esp32/tools/firmware_build.py --clean` (XIAO ESP32-C3, default board):

```
board xiao_esp32c3 (esp32:esp32:XIAO_ESP32C3:CDCOnBoot=default,PartitionScheme=default,CPUFreq=160,FlashMode=qio,FlashFreq=80,FlashSize=4M,UploadSpeed=921600,DebugLevel=none,EraseFlash=none); pin profile compile_test, NOT confirmed: SDA 6, SCL 7, alert disabled
compiling normal ...
  normal: OK, warnings 0, flash 321556 / 1310720 B, static RAM 55944 / 327680 B
compiling diagnostic ...
  diagnostic: OK, warnings 0, flash 378090 / 1310720 B, static RAM 103328 / 327680 B
source digest 68069868; manifest firmware\esp32\build\xiao_esp32c3\build_manifest.json
```

`python firmware/esp32/tools/firmware_build.py --board esp32_devkit --clean` (legacy):

```
board esp32_devkit (esp32:esp32:esp32:JTAGAdapter=default,PSRAM=disabled,PartitionScheme=default,CPUFreq=240,FlashMode=qio,FlashFreq=80,FlashSize=4M,UploadSpeed=921600,LoopCore=1,EventsCore=1,DebugLevel=none,EraseFlash=none,ZigbeeMode=default); pin profile breadboard_schematic_v0.3, NOT confirmed: SDA 21, SCL 22, alert 25
  normal: OK, warnings 0, flash 334360 / 1310720 B, static RAM 64344 / 327680 B
  diagnostic: OK, warnings 0, flash 382216 / 1310720 B, static RAM 111896 / 327680 B
```

Previous generic ESP32 builds (2026-12-06, digest `54137f01`): normal 333,964 / 64,344 B, diagnostic 381,136 /
111,888 B.

- XIAO board properties checked by the tool against the expected values: `build.mcu=esp32c3`,
  `build.f_cpu=160000000L`, `build.boot=qio`, `build.flash_mode=dio`, `build.flash_freq=80m`, `build.flash_size=4MB`,
  `build.partitions=default`, `build.cdc_on_boot=1`, maximum app 1,310,720 B, maximum data 327,680 B; 0 mismatches.
- The verbose XIAO compile line of the sketch contains `-Wall -Wextra`, `-DARDUINO_XIAO_ESP32C3`,
  `-DARDUINO_USB_MODE=1 -DARDUINO_USB_CDC_ON_BOOT=1`, `-DF_CPU=160000000L` and no `-w`; the IDF flags file adds
  `-march=rv32imc_zicsr_zifencei`.
- Two consecutive clean XIAO builds gave identical SHA-256 for `.bin` and `.elf` in both modes (normal `.bin`
  3a3ef11a5730839d..., diagnostic `.bin` 87bc9f5b7f9e942e...). `SOURCE_DATE_EPOCH` 1796564504.
- XIAO normal ELF sections: `.iram0.text` 52,788 B, `.dram0.data` 5,680 B, `.dram0.bss` 50,264 B, `.flash.text`
  191,444 B, `.flash.rodata` 57,384 B.
- Manifest pin configuration (read through the RISC-V preprocessor): profile `compile_test`, confirmed false, SDA 6,
  SCL 7, alert none, INT lines none. Actuator: "disabled: no alert pin configured" in both XIAO builds.
- Core configuration read from the C3 `sdkconfig.h`: `CONFIG_FREERTOS_UNICORE 1`, `CONFIG_FREERTOS_HZ 1000`, task
  WDT 5 s with panic and no idle-task check, interrupt WDT 300 ms, brownout detector on, loop stack 8192.
- Cycle counter (disassembly with riscv32-esp-elf-objdump): the C3 bootloader (`bootloader_qio_80m.elf`) reads the
  counter CSR 0x7E2, and `libesp_system.a` writes it once. Neither they nor `libesp_hw_support.a`, `libriscv.a` and
  `libfreertos.a` access the enable CSRs 0x7E0 / 0x7E1. The firmware relies on the same reset default as IDF and checks the
  counter at run time.

Earlier (2026-12-06): the first diagnostic link failed with `region 'dram0_0_seg' overflowed by 51120 bytes`. The fix
was to move the benchmark buffers to the heap for the benchmark run only.

## 2. Reference generator (`python -m src.device_reference_vectors --check`)

```
"digest": "c6f09e02"
grid_parity max_abs: hr_mean_bpm 4.89e-07, eda_slope_rel 5.48e-06, scr_count_rel 0.0, logit 5.96e-07
nan_pattern_mismatches 0, decision_mismatches 0, valid_windows 61
RESULT: PASS
```

The reference and the three telemetry fixtures are unchanged by the board work.

## 3. Host build of the device harness (via the parser)

| check | result |
|---|---|
| model_parity | 207 / 207 PASS; max \|Δz\| 5.35e-7; 33 threshold-ambiguous by construction |
| gate_cases | 32 / 32 PASS |
| alert_seqs | 66 / 66 PASS |
| cal_cases | 20 / 20 PASS |
| e2e | 15 scenarios, 2,188 windows, PASS (design expectations and host golden) |
| acquisition_schedule | 4 cases × 200,000 polls, 0 violations |
| telemetry-max | 1,595 characters (limit 2,048) |
| evidence class | HOST (not device evidence); latency targets NOT RUN |

Telemetry validator (`firmware/esp32/tools/telemetry_contract.py fixtures/*.jsonl --expect-provenance synthetic`):

```
calibration_rejected.jsonl: PASS (79 records, 0 errors)
nominal_session.jsonl: PASS (127 records, 0 errors)
signal_loss_during_alert.jsonl: PASS (127 records, 0 errors)
```

## 4. Board configuration checks (host C++ compiler, `tests.test_device_verification.BoardConfiguration`)

| configuration | expected | result |
|---|---|---|
| XIAO shipped (compile_test), DevKit shipped, XIAO confirmed I2C only, XIAO confirmed with alert on GPIO3 | compiles | compiles |
| unknown board; XIAO confirmed without pins; actuator on GPIO9, 8, 2, 21; SDA on GPIO25, 12, 18; SDA = SCL; alert on SCL; MPU INT on the alert pin; DevKit alert on input-only GPIO34 | refused by a pin rule (`static_assert` or `#error`) | all 13 refused, each by a pin rule |

The RISC-V compiler (`riscv32-esp-elf-g++ -fsyntax-only`) accepts the shipped profile and refuses the actuator on
GPIO9 with "alert pin is a strapping or boot-log pin".

## 5. Existing checks

| check | result |
|---|---|
| C unit checks (`pipeline_unit_tests all`) | 110 pass, 0 fail |
| mutation check (`python -m tests.embedded_mutation_check`) | 18 of 18 injected defects killed, survived [] |
| module `tests.test_device_verification` | 60 tests, OK (was 48: +12 for board profiles, pin parsing, board configuration, board identity, cycle-counter check, actuator start-up, USB CDC and timer checks) |

## 6. Test tiers

### 6.1 Fresh-clone view: `python -m tests.run_tests selfcontained`

```
Ran 213 tests in 103.206s
OK (expected failures=1)
tier selfcontained: discovered 254, selected 213, ran 213
  failures 0, errors 0, unexpected successes 0, expected failures 1
  NOT RUN in this tier: 41 tests that need dataset (7), local-artifacts (38)
RESULT: PASS
```

Change from the 2026-12-06 record: 201 → 213 selected (+12, all in `tests/test_device_verification.py`); discovered
242 → 254.

### 6.2 Complete local regression: `python -m tests.run_tests full` (research artifacts present, runner unmodified)

```
Ran 254 tests in 285.889s
OK (expected failures=1)
tier full: discovered 254, selected 254, ran 254
  failures 0, errors 0, unexpected successes 0, expected failures 1
RESULT: PASS
```

- Skipped tests: 0. Change: 242 → 254 (+12).
- The prerequisites were the same 542 files as before (11,001,778 bytes). They were copied read-only from the research
  workspace into git-ignored paths; every destination was checked git-ignored, untracked and absent first, and source
  and destination SHA-256 were equal.
- After the run all 542 were deleted by inventory, each after its hash was re-checked; 0 remain.
- This regression is local only: a fresh clone cannot reproduce it, because the artifacts are restricted.

## 7. Integrity

- Unchanged against HEAD:
  - `stress_lr_D_w30.h` (SHA-256 ef7e1b9c70fd7571..., identical to `models/stress_lr_D_w30.h`) and `dsp_consts.h`
  - `models/`
  - every production pipeline header (`inference_pipeline.h`, `signal_quality_checks.h`, `auralis_features.h`,
    `ppg_frontend.h`, `eda_frontend.h`, `max30100_fifo.h`, `analog_front_end.h`, `inference_status.h`)
- The only tracked sketch file modified is `auralis_model_d.ino`; `board_config.h` is new.
- No WESAD data, participant-derived value, restricted prediction or identifier is in the firmware, the reference, the
  fixtures or this record.
