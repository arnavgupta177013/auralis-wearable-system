"""Reproducible builds of firmware/esp32/auralis_model_d (normal and diagnostic) with a build manifest.

    python firmware/esp32/tools/firmware_build.py                         # XIAO ESP32-C3, both builds + manifest
    python firmware/esp32/tools/firmware_build.py --mode diagnostic
    python firmware/esp32/tools/firmware_build.py --board esp32_devkit    # legacy breadboard board
    python firmware/esp32/tools/firmware_build.py --board xiao_esp32c3_p4_as_built   # the assembled P4 perfboard
    python firmware/esp32/tools/firmware_build.py --board xiao_esp32c3_p4_as_built \
        --define AURALIS_P4_AS_BUILT_WIRING_CONFIRMED=1
                                                     # explicit compile-only override: build/custom/<board>,
                                                     # recorded as "explicit_override" in the manifest
    python firmware/esp32/tools/firmware_build.py --ble                   # BLE communication compiled in (AURALIS_BLE_ENABLED=1)
                                                     # into build/<board>-ble; the default builds stay BLE-free
    python firmware/esp32/tools/firmware_build.py --board xiao_esp32c3_p4_as_built --mode diagnostic --ble --serial-link
                                                     # BENCH ONLY: the USB bench link (AURALIS_SERIAL_LINK=1) as well,
                                                     # diagnostic build only, into build/<board>-ble-serial
    python firmware/esp32/tools/firmware_build.py --digest                # print the source digest only
    python firmware/esp32/tools/firmware_build.py --list-ports            # arduino-cli board list (read-only)
    python firmware/esp32/tools/firmware_build.py --print-upload-command --mode diagnostic --port COM5

Boards (BOARDS below; each with a fully pinned FQBN, every menu option stated):
  xiao_esp32c3   Seeed Studio XIAO ESP32-C3, perfboard prototype           PRIMARY (default)
  esp32_devkit   generic ESP32 Dev Module, breadboard schematic v0.3       legacy, comparison builds only
  xiao_esp32c3_p4_as_built  XIAO ESP32-C3 perfboard P4 as assembled (AURALIS_HW_P4_AS_BUILT=1; firmware hand-over of
                 14 Dec 2026): same FQBN as the XIAO; I2C GPIO5/10, LED GPIO2, no battery divider, no finger EDA;
                 every output disabled until its confirmation flag is set (board_config.h)
  xiao_esp32c3_p4  RETIRED (as-designed P4 pin map; the assembled board differs): refused with a migration message;
                 historical builds are reproducible from commit 72ed46a.
  xiao_esp32c3_p1  RETIRED (perfboard P1, replaced by P4): refused with a migration message; historical builds are
                 reproducible from commit 3437875.
  xiao_esp32c3_revc  RETIRED (provisional profile with the superseded EDA topology): refused with a migration
                 message; historical builds are reproducible from commit 54f14a0. "Rev C" now names the future
                 custom PCB, which has no firmware profile yet.

What it does
  * checks the pinned toolchain (arduino-cli 1.6.0, core esp32:esp32 3.1.3) and that the board's expanded build
    properties (MCU, CPU clock, flash mode / frequency / size, partitions, USB CDC) are the expected ones;
  * computes the source digest: SHA-256 over the sketch's compiled source files (*.ino, *.h, *.c, *.cpp in the sketch
    folder, sorted by name, LF line endings); its first 32 bits are compiled in as AURALIS_SOURCE_DIGEST and reported
    by the firmware at boot, so device evidence can be tied to this manifest;
  * reads the pin configuration the firmware is built with (board_config.h through the board's own preprocessor),
    and from it whether each build permits driving the actuator: that needs a pin AND the board's actuator
    confirmation AND the normal build. These are compile-time settings; no wiring or electrical safety is checked;
  * compiles each build with --warnings all into firmware/esp32/build/<board>/<mode>/ (gitignored) and fails on any
    compiler warning;
  * writes firmware/esp32/build/<board>/build_manifest.json: firmware, model and reference identities, board, pin
    profile, toolchain and compiler versions, flash / static RAM use (compile-time figures, not runtime
    measurements), model parameter bytes, artifact hashes and the git commit / working-tree state.

It never uploads or flashes. --print-upload-command only PRINTS the command for a person to run after approval.
Standard library only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SKETCH = ROOT / "firmware" / "esp32" / "auralis_model_d"
BUILD_ROOT = ROOT / "firmware" / "esp32" / "build"
REFERENCE = ROOT / "firmware" / "esp32" / "verification" / "device_reference_v1.json"
PINNED = {"cli": "1.6.0", "core": "esp32:esp32", "core_version": "3.1.3"}
BOARDS = {
    "xiao_esp32c3": {
        "label": "Seeed Studio XIAO ESP32-C3", "role": "primary (perfboard prototype)",
        "fqbn": "esp32:esp32:XIAO_ESP32C3",
        "options": {"CDCOnBoot": "default", "PartitionScheme": "default", "CPUFreq": "160", "FlashMode": "qio",
                    "FlashFreq": "80", "FlashSize": "4M", "UploadSpeed": "921600", "DebugLevel": "none",
                    "EraseFlash": "none"},
        "expect": {"build.board": "XIAO_ESP32C3", "build.mcu": "esp32c3", "build.f_cpu": "160000000L",
                   "build.boot": "qio", "build.flash_freq": "80m", "build.flash_size": "4MB",
                   "build.partitions": "default", "build.cdc_on_boot": "1",
                   "compiler.c.cmd": "riscv32-esp-elf-gcc"},
        "architecture": "RISC-V RV32IMC, single core, no FPU (float32 in software)",
        "serial": "native USB Serial/JTAG controller, CDC on boot (GPIO18/19)",
        "actuator_macro": "AURALIS_XIAO_ACTUATOR_CONFIRMED",
    },
    "esp32_devkit": {
        "label": "generic ESP32 Dev Module", "role": "legacy (breadboard schematic v0.3)",
        "fqbn": "esp32:esp32:esp32",
        "options": {"JTAGAdapter": "default", "PSRAM": "disabled", "PartitionScheme": "default", "CPUFreq": "240",
                    "FlashMode": "qio", "FlashFreq": "80", "FlashSize": "4M", "UploadSpeed": "921600",
                    "LoopCore": "1", "EventsCore": "1", "DebugLevel": "none", "EraseFlash": "none",
                    "ZigbeeMode": "default"},
        "expect": {"build.board": "ESP32_DEV", "build.mcu": "esp32", "build.f_cpu": "240000000L",
                   "build.boot": "qio", "build.flash_freq": "80m", "build.flash_size": "4MB",
                   "build.partitions": "default", "compiler.c.cmd": "xtensa-esp32-elf-gcc"},
        "architecture": "Xtensa LX6, dual core, single-precision FPU",
        "serial": "UART0 through the DevKit's USB-UART bridge",
        "actuator_macro": "AURALIS_DEVKIT_ACTUATOR_CONFIRMED",
    },
}
BOARDS["xiao_esp32c3_p4_as_built"] = {
    **BOARDS["xiao_esp32c3"],
    "label": "Seeed Studio XIAO ESP32-C3, perfboard P4 as built",
    "role": ("current prototype (P4 circuit, assembly manual rev P4; pin map and capabilities as reported in the "
             "firmware hand-over of 14 Dec 2026; not independently verified)"),
    "board_defines": ["AURALIS_HW_P4_AS_BUILT=1"],
    "actuator_macro": "AURALIS_P4_AS_BUILT_MOTOR_CONFIRMED",
}
# Board ids that are no longer built. No alias: a retired id is refused, never silently mapped to another profile.
RETIRED_BOARDS = {
    "xiao_esp32c3_revc": ("the provisional 'Rev C perfboard' profile is retired: it assumed the superseded EDA topology "
                          "(EXC-330k-node-skin-100k-RET). Build the assembled perfboard with --board "
                          "xiao_esp32c3_p4_as_built (AURALIS_P4_AS_BUILT_* confirmation flags; earlier AURALIS_REVC_* "
                          "confirmations do not carry over). "
                          "Historical artifacts: check out commit 54f14a0. 'Rev C' now names the future custom PCB, "
                          "which has no firmware profile."),
    "xiao_esp32c3_p1": ("the perfboard P1 profile is retired: perfboard P4 replaced it (assembly manual rev P4: USB_DET "
                        "divider 200k / 330k, MPU6500 or MPU6050 module). Build with --board xiao_esp32c3_p4_as_built "
                        "(AURALIS_P4_AS_BUILT_* confirmation flags; AURALIS_P1_* confirmations do not carry over and are "
                        "refused by board_config.h). Historical P1 artifacts: check out commit 3437875."),
    "xiao_esp32c3_p4": ("the as-designed P4 profile is retired: the assembled board differs from the P4 manual's pin map "
                        "(I2C on GPIO5 / GPIO10, status LED on GPIO2, no battery-voltage divider, no finger EDA; "
                        "GPIO6, GPIO7 and GPIO21 unusable on its XIAO). Build with --board xiao_esp32c3_p4_as_built "
                        "(AURALIS_P4_AS_BUILT_* confirmation flags; AURALIS_P4_* confirmations do not carry over and are "
                        "refused by board_config.h). Historical P4 artifacts: check out commit 72ed46a."),
}
DEFAULT_BOARD = "xiao_esp32c3"
DEFINE_RE = re.compile(r"^AURALIS_[A-Z0-9_]+=-?\d+$")
SOURCE_SUFFIXES = (".ino", ".h", ".c", ".cpp")
MODES = ("normal", "diagnostic")
WARNING_RE = re.compile(r"\bwarning:", re.IGNORECASE)
SIZE_RE = {"flash": re.compile(r"Sketch uses (\d+) bytes .*?Maximum is (\d+) bytes"),
           "ram": re.compile(r"Global variables use (\d+) bytes .*?Maximum is (\d+) bytes")}
PARAM_RE = re.compile(r"static const auralis_real (AURALIS_\w+)(?:\[(\w+)\])?\s*=")
MODEL_SYMBOLS = ("AURALIS_WEIGHTS", "AURALIS_BIAS", "AURALIS_IMPUTER_MEDIANS", "AURALIS_THRESHOLD_OP1",
                 "AURALIS_LOGIT_THRESHOLD_OP1")
PIN_MACROS = ("AURALIS_BOARD_ID", "AURALIS_PIN_PROFILE", "AURALIS_PINS_CONFIRMED", "AURALIS_PIN_SDA",
              "AURALIS_PIN_SCL", "AURALIS_PIN_ALERT", "AURALIS_PIN_PPG_INT", "AURALIS_PIN_MPU_INT")


# ---------------------------------------------------------------- pure functions (unit-tested on the host)
def fqbn(board: str) -> str:
    """Fully specified FQBN: every board menu option stated, so a changed core default cannot change the build."""
    b = BOARDS[board]
    return b["fqbn"] + ":" + ",".join(f"{k}={v}" for k, v in b["options"].items())


def board_property_mismatches(board: str, props: dict) -> list:
    """Expected build properties of the board that the expanded arduino-cli properties do not match."""
    return [(k, want, props.get(k)) for k, want in BOARDS[board]["expect"].items() if props.get(k) != want]


def parse_properties(text: str) -> dict:
    return dict(ln.split("=", 1) for ln in text.splitlines() if "=" in ln)


def parse_pin_macros(text: str) -> dict:
    """Pin configuration from preprocessor output (gcc -E -dM of board_config.h). Integers stay integers."""
    defs = {}
    for ln in text.splitlines():
        m = re.match(r"#define (\w+) (.+)$", ln.strip())
        if m:
            v = m.group(2).strip()
            while v.startswith("(") and v.endswith(")"):
                v = v[1:-1].strip()
            defs[m.group(1)] = v
    found = {}
    for k in PIN_MACROS:
        v, hops = defs.get(k), 0
        while v is not None and re.fullmatch(r"[A-Za-z_]\w*", v) and hops < 8:   # alias of another macro
            v, hops = defs.get(v), hops + 1
        if v is not None:
            found[k] = v[1:-1] if v.startswith('"') else int(v)
    missing = [k for k in PIN_MACROS if k not in found]
    if missing:
        raise ValueError(f"board_config.h did not define {missing}")
    pin = lambda k: found[k] if found[k] >= 0 else None
    return {"board": found["AURALIS_BOARD_ID"], "profile": found["AURALIS_PIN_PROFILE"],
            "confirmed": bool(found["AURALIS_PINS_CONFIRMED"]), "sda": pin("AURALIS_PIN_SDA"),
            "scl": pin("AURALIS_PIN_SCL"), "alert": pin("AURALIS_PIN_ALERT"),
            "ppg_int": pin("AURALIS_PIN_PPG_INT"), "mpu_int": pin("AURALIS_PIN_MPU_INT")}


# Preprocessed with the board's macro: board_config.h's own AURALIS_ACTUATOR_ENABLED expression is evaluated by the
# compiler, not re-implemented here.
ACTUATOR_PROBE = """#include "board_config.h"
#if AURALIS_ACTUATOR_ENABLED
auralis_probe enabled 1
#else
auralis_probe enabled 0
#endif
auralis_probe AURALIS_XIAO AURALIS_XIAO_ACTUATOR_CONFIRMED
auralis_probe AURALIS_DEVKIT AURALIS_DEVKIT_ACTUATOR_CONFIRMED
auralis_probe AURALIS_P4_AS_BUILT_MOTOR AURALIS_P4_AS_BUILT_MOTOR_CONFIRMED
"""

# Hardware functions and effective permissions as the firmware is compiled (labels are not macros).
HARDWARE_PROBE = """#include "board_config.h"
auralis_hw p4_family AURALIS_P4_FAMILY
auralis_hw battery_not_fitted AURALIS_BATTERY_SENSE_NOT_FITTED
auralis_hw eda_switched AURALIS_EDA_SWITCHED
auralis_hw wiring_confirmed AURALIS_PINS_CONFIRMED
auralis_hw eda_excitation AURALIS_P4_EXCITATION_PERMITTED
auralis_hw finger_eda AURALIS_P4_FINGER_PERMITTED
auralis_hw power_sense AURALIS_P4_POWER_SENSE
auralis_hw bench_only AURALIS_P4_BENCH_ONLY
auralis_hw actuator_pwm AURALIS_ACTUATOR_PWM
auralis_hw motor_pwm_hz AURALIS_MOTOR_PWM_HZ
auralis_hw motor_duty_permille AURALIS_MOTOR_DUTY_PERMILLE
auralis_hw pin_eda_exc_w AURALIS_PIN_EDA_EXC_W
auralis_hw pin_eda_ret_w AURALIS_PIN_EDA_RET_W
auralis_hw pin_eda_exc_f AURALIS_PIN_EDA_EXC_F
auralis_hw pin_eda_ret_f AURALIS_PIN_EDA_RET_F
auralis_hw pin_vbat AURALIS_PIN_VBAT
auralis_hw pin_usb_det AURALIS_PIN_USB_DET
auralis_hw pin_status_led AURALIS_PIN_STATUS_LED
auralis_hw pin_button AURALIS_PIN_BUTTON
auralis_hw pin_alert AURALIS_PIN_ALERT
auralis_hw_s hw_revision AURALIS_HW_REVISION
"""
HW_INT_RE = re.compile(r"^\s*auralis_hw\s+(\w+)\s+\(*\s*(-?\d+)\s*\)*\s*$", re.M)
HW_STR_RE = re.compile(r'^\s*auralis_hw_s\s+(\w+)\s+"([^"]*)"\s*$', re.M)
HW_KEYS = ("p4_family", "battery_not_fitted", "eda_switched", "wiring_confirmed", "eda_excitation", "finger_eda", "power_sense", "bench_only",
           "actuator_pwm", "motor_pwm_hz", "motor_duty_permille", "pin_eda_exc_w", "pin_eda_ret_w", "pin_eda_exc_f",
           "pin_eda_ret_f", "pin_vbat", "pin_usb_det", "pin_status_led", "pin_button", "pin_alert")


# What a manifest may say about a configuration. This tool only compiles: it never establishes that a configuration
# was physically verified on a board or authorised for operation, whatever the confirmation flags say.
CONFIGURATION_CLASSES = {
    "compile_only_override": ("confirmation values supplied with --define for a compile check only: NOT physically "
                              "verified, NOT approved and NOT authorised for hardware operation; never flash this "
                              "build to operate a board"),
    "repository_configuration": ("board_config.h as found in the sketch: any confirmation flag set there is an entry "
                                 "made by the hardware owner; its physical verification and authorisation are "
                                 "recorded only in the hardware validation evidence, never by this tool"),
}
NOT_ESTABLISHED = "not established by this tool (hardware validation guide; hardware owner's authorisation)"


def motor_pwm_status(compile_only: bool) -> str:
    if compile_only:
        return ("compile-only override values (--define): NOT approved, not measured, NOT authorised for motor "
                "operation")
    return ("values entered in board_config.h: approval, physical verification and authorisation are not "
            "established by this tool (not measured)")


def pins_note(pins: dict, compile_only: bool) -> str:
    if compile_only:
        return "compile-only override: confirmation values come from --define, not from a confirmed board"
    if pins.get("confirmed"):
        return ("confirmed=true is a board_config.h entry by the hardware owner; this tool does not verify the "
                "wiring")
    return "confirmed=false: compile-test or schematic configuration, not physically approved"


def parse_hardware_probe(text: str, overrides=()) -> dict:
    """Hardware revision, EDA topology, effective pins and permissions from the preprocessed HARDWARE_PROBE.
    overrides: the build's --define overrides; when present every reported value is a compile-only override."""
    ints = {k: int(v) for k, v in HW_INT_RE.findall(text)}
    strs = dict(HW_STR_RE.findall(text))
    missing = [k for k in HW_KEYS if k not in ints] + ([] if "hw_revision" in strs else ["hw_revision"])
    if missing:
        raise ValueError(f"hardware probe incomplete: {missing}")
    pin = lambda k: ints[k] if ints[k] >= 0 else None
    return {
        "hw_revision": strs["hw_revision"], "eda_topology": "switched" if ints["eda_switched"] else "fixed_divider",
        "p4_family_profile": bool(ints["p4_family"]),
        "battery_voltage_sense": ("not fitted: no battery divider on this board; battery voltage, percentage and the "
                                  "battery-only interlock condition are unavailable (monitoring, normal-build "
                                  "excitation and motor operation stay inhibited at run time)"
                                  if ints["battery_not_fitted"] else
                                  "fitted" if ints["pin_vbat"] >= 0 else "not sensed (no power sensing configured)"),
        "eda_conversion": ("series_sense (EXC-100k-skin-node-330k-RET; R_skin = 330k*(Vref-V)/V - 100k)"
                           if ints["eda_switched"] else "fixed_divider (3V3-330k-node-skin-GND)"),
        "permissions": {"pin_map_confirmed": bool(ints["wiring_confirmed"]), "eda_excitation": bool(ints["eda_excitation"]),
                        "finger_eda_wired": bool(ints["finger_eda"]), "power_sense": bool(ints["power_sense"]),
                        "status_led": ints["pin_status_led"] >= 0, "event_button": ints["pin_button"] >= 0,
                        "bench_only_excitation": bool(ints["bench_only"])},
        "effective_pins": {k[4:]: pin(k) for k in HW_KEYS if k.startswith("pin_")},
        "actuator_backend": "none" if ints["pin_alert"] < 0 else ("pwm" if ints["actuator_pwm"] else "gpio"),
        "motor_pwm": ({"frequency_hz": ints["motor_pwm_hz"], "duty_permille": ints["motor_duty_permille"],
                       "source": "compile_only_override" if overrides else "board_config.h",
                       "status": motor_pwm_status(bool(overrides)),
                       "physical_verification": "not performed", "authorisation": NOT_ESTABLISHED,
                       **({"runtime_limitation": "battery voltage not fitted: the battery-only interlock can never be "
                           "satisfied, so the firmware never commands the motor on this board"}
                          if ints["battery_not_fitted"] else {})}
                      if ints["actuator_pwm"] and ints["pin_alert"] >= 0 else None),
        "finger_eda_acquisition": ("not available (as-built board: the finger pins carry the I2C bus)"
                                   if ints["battery_not_fitted"] and ints["eda_switched"] else
                                   "disabled (acquisition budget; see the P4 perfboard integration document)"),
        "basis": "compile-time configuration",
        "physical_verification": "not performed by this tool (hardware validation guide, as-built P4 perfboard section)",
    }



def parse_actuator_probe(text: str, board: str) -> dict:
    """The board's actuator confirmation flag and AURALIS_ACTUATOR_ENABLED from the preprocessed ACTUATOR_PROBE."""
    # "auralis_probe AURALIS_XIAO <value>": the label is not a macro, so only the value is expanded
    found = dict(re.findall(r"^\s*auralis_probe\s+(\w+)\s+\(?\s*(\d+)\s*\)?\s*$", text, re.M))
    macro = BOARDS[board]["actuator_macro"]
    key = macro.replace("_ACTUATOR_CONFIRMED", "").replace("_CONFIRMED", "")
    if "enabled" not in found or key not in found:
        raise ValueError(f"actuator probe output incomplete for {board}: {found}")
    return {"macro": macro, "confirmed": found[key] != "0", "enabled": found["enabled"] != "0"}


def actuator_config(mode: str, pins: dict, probe: dict) -> dict:
    """What one build permits, from compile-time configuration only."""
    gpio = pins.get("alert")
    return {"gpio": gpio, "build_mode": mode, "board_confirmation_macro": probe["macro"],
            "board_confirmation": probe["confirmed"], "enabled_by_board_config": probe["enabled"],
            "firmware_may_drive": gpio is not None and probe["enabled"] and mode == "normal",
            "basis": "compile-time configuration", "physical_verification": "not performed by this tool"}


def actuator_state(mode: str, pins: dict, probe: dict, compile_only: bool = False) -> str:
    c = actuator_config(mode, pins, probe)
    gpio, macro = c["gpio"], probe["macro"]
    if gpio is None:
        return "disabled: no alert pin configured (board_config.h)"
    if mode == "diagnostic":
        return f"disabled at compile time (setAlertOutput holds GPIO{gpio} LOW)"
    if not c["firmware_may_drive"]:
        why = f"{macro}=0" if not probe["confirmed"] else "pin wiring not confirmed"
        return f"disabled: GPIO{gpio} held LOW ({why})"
    origin = "compile-only override, NOT authorised for operation" if compile_only else "board_config.h entry"
    return (f"permitted by compile-time configuration ({macro}=1, {origin}): GPIO{gpio} may be driven for "
            "valid-window alerts; physical wiring and electrical safety not verified")


def source_files(sketch: Path = SKETCH) -> list:
    """Files the Arduino builder compiles from the sketch folder (top level only; test/ is not compiled)."""
    return sorted((p for p in sketch.iterdir() if p.is_file() and p.suffix in SOURCE_SUFFIXES), key=lambda p: p.name)


def normalised_bytes(path: Path) -> bytes:
    return path.read_bytes().replace(b"\r\n", b"\n")


def source_digest(files) -> tuple:
    """SHA-256 over (name, length, LF-normalised content) of each file in order. Returns (hex, per-file list)."""
    h, per = hashlib.sha256(), []
    for p in files:
        data = normalised_bytes(p)
        h.update(p.name.encode("utf-8") + b"\0" + str(len(data)).encode("ascii") + b"\0" + data)
        per.append({"file": p.name, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)})
    return h.hexdigest(), per


def build_defines(mode: str, digest32: str, extra=()) -> str:
    """Compiler defines of one build. extra: board profile defines, then explicit overrides (NAME=integer)."""
    if mode not in MODES:
        raise ValueError(mode)
    d = [f"-DAURALIS_SOURCE_DIGEST=0x{digest32}u"]
    if mode == "diagnostic":
        d.insert(0, "-DAURALIS_DIAGNOSTIC_BUILD=1")
    for x in extra:
        if not DEFINE_RE.match(x) or x.startswith(("AURALIS_SOURCE_DIGEST=", "AURALIS_DIAGNOSTIC_BUILD=")):
            raise ValueError(f"not an allowed define: {x}")
        d.append(f"-D{x}")
    return " ".join(d)


def board_defines(board: str, overrides=()) -> list:
    return list(BOARDS[board].get("board_defines", [])) + list(overrides)


def count_warnings(text: str) -> list:
    return [ln for ln in text.splitlines() if WARNING_RE.search(ln)]


def classify_warnings(lines, sketch: Path = SKETCH) -> dict:
    """Splits warning lines into project (sketch folder) and third-party (core, bundled libraries). Every warning
    still fails the build; the split only says where it came from."""
    key = str(sketch).replace("\\", "/").lower()
    proj = [ln for ln in lines if key in ln.replace("\\", "/").lower() or "auralis_model_d.ino" in ln.lower()]
    return {"project": len(proj), "third_party": len(lines) - len(proj)}


BLE_DEFINE = "AURALIS_BLE_ENABLED=1"
SERIAL_DEFINE = "AURALIS_SERIAL_LINK=1"  # the USB bench link (serial_link_esp32.h): diagnostic build with BLE only


def ble_configuration(enabled: bool, protocol_text: str, core_version: str) -> dict:
    """Manifest block describing the BLE configuration (values read from ble_protocol.h, never assumed)."""
    major = int(re.search(r"#define BLP_PROTO_MAJOR\s+(\d+)", protocol_text).group(1))
    minor = int(re.search(r"#define BLP_PROTO_MINOR\s+(\d+)", protocol_text).group(1))
    state_cmd = int(re.search(r"#define AURALIS_BLE_STATE_COMMANDS\s+(\d+)", protocol_text).group(1))
    return {"ble_enabled": enabled, "protocol_version": f"{major}.{minor}",
            "stack": "Bluedroid via the ESP32 Arduino core's bundled BLE library" if enabled else None,
            "library_version": core_version if enabled else None,
            "state_commands_default": bool(state_cmd),
            "security": "LE Secure Connections, bonded, Just Works (encrypted; no MITM protection)" if enabled else None}


def parse_sizes(text: str) -> dict:
    out = {}
    for k, rx in SIZE_RE.items():
        m = rx.search(text)
        if m:
            out[f"{k}_bytes"], out[f"{k}_max_bytes"] = int(m.group(1)), int(m.group(2))
    return out


def model_parameter_bytes(header_text: str) -> dict:
    """Bytes of the frozen model's stored constants (float32 on the ESP32), from stress_lr_D_w30.h."""
    n_feat = int(re.search(r"#define AURALIS_N_FEATURES\s+(\d+)", header_text).group(1))
    out = {}
    for name, dim in PARAM_RE.findall(header_text):
        count = 1 if not dim else (n_feat if dim == "AURALIS_N_FEATURES" else int(dim))
        out[name] = 4 * count
    return {"constants": out, "total_bytes": sum(out.values()), "dtype": "float32"}


def firmware_version(identity_text: str) -> str:
    return re.search(r'#define AURALIS_FIRMWARE_VERSION\s+"([^"]+)"', identity_text).group(1)


def build_dir(board: str, mode: str, custom: bool = False, ble: bool = False, serial: bool = False) -> Path:
    """Build folder; explicit overrides build into custom/<board> so they never replace the default artifacts;
    BLE builds go to <board>-ble so the BLE-free default artifacts stay untouched; USB bench link builds go to
    <board>-ble-serial."""
    suffix = "-ble-serial" if serial else "-ble" if ble else ""
    return (BUILD_ROOT / "custom" if custom else BUILD_ROOT) / (board + suffix) / mode


def upload_command(cli: str, config, board: str, mode: str, port: str, ble: bool = False, serial: bool = False) -> list:
    cmd = [cli]
    if config:
        cmd += ["--config-file", str(config)]
    return cmd + ["upload", "--fqbn", fqbn(board), "--port", port, "--input-dir",
                  str(build_dir(board, mode, ble=ble, serial=serial)), str(SKETCH)]


# ---------------------------------------------------------------- toolchain
def find_cli(explicit=None) -> str:
    cands = [explicit, os.environ.get("AURALIS_ARDUINO_CLI")]
    la = os.environ.get("LOCALAPPDATA")
    if la:
        cands.append(str(Path(la) / "auralis-toolchain" / "arduino-cli" / PINNED["cli"] / "arduino-cli.exe"))
    cands.append(shutil.which("arduino-cli"))
    for c in cands:
        if c and Path(c).is_file():
            return str(Path(c).resolve())          # absolute: tools run with cwd=ROOT (run())
    raise SystemExit("arduino-cli not found: pass --cli or set AURALIS_ARDUINO_CLI")


def find_config(explicit=None):
    for c in (explicit, os.environ.get("AURALIS_ARDUINO_CONFIG"),
              str(Path(os.environ["LOCALAPPDATA"]) / "auralis-toolchain" / "arduino-cli.yaml")
              if os.environ.get("LOCALAPPDATA") else None):
        if c and Path(c).is_file():
            return Path(c).resolve()
    return None


def run(cmd, check=True, env=None) -> subprocess.CompletedProcess:
    # Fixed working directory: GCC records it in the DWARF compilation directory, which the ELF hash in the app
    # descriptor covers. Inheriting the caller's directory made builds differ with its spelling (c:\ vs C:\ on
    # Windows); ROOT is resolved, so its drive-letter case is canonical.
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, cwd=str(ROOT))
    if check and r.returncode != 0:
        raise SystemExit(f"command failed ({r.returncode}): {' '.join(map(str, cmd))}\n{r.stdout}\n{r.stderr}")
    return r


def cli_base(cli, config) -> list:
    return [cli] + (["--config-file", str(config)] if config else [])


def _tool(pmap: dict, key: str, default: str) -> Path:
    return Path(pmap.get("compiler.path", "")) / (pmap.get(key, default) + (".exe" if os.name == "nt" else ""))


def toolchain_info(cli, config, board) -> dict:
    base = cli_base(cli, config)
    ver = json.loads(run(base + ["version", "--json"]).stdout)
    cli_ver = ver.get("VersionString") or ver.get("version_string") or ver.get("version")
    cores = json.loads(run(base + ["core", "list", "--json"]).stdout)
    plats = cores.get("platforms", cores) if isinstance(cores, dict) else cores
    core_ver = None
    for p in plats or []:
        pid = p.get("id") or p.get("metadata", {}).get("id")
        if pid == PINNED["core"]:
            core_ver = p.get("installed_version") or p.get("installed")
    pmap = parse_properties(run(base + ["compile", "--fqbn", fqbn(board), "--show-properties=expanded",
                                        str(SKETCH)]).stdout)
    gcc, gxx = _tool(pmap, "compiler.c.cmd", "gcc"), _tool(pmap, "compiler.cpp.cmd", "g++")
    gcc_ver = run([str(gcc), "--version"]).stdout.splitlines()[0] if gcc.is_file() else None
    shown = ("build.board", "build.mcu", "build.f_cpu", "build.boot", "build.flash_mode", "build.flash_freq",
             "build.flash_size", "build.partitions", "build.cdc_on_boot", "upload.maximum_size",
             "upload.maximum_data_size")
    return {"arduino_cli": cli_ver, "core": PINNED["core"], "core_version": core_ver, "fqbn": fqbn(board),
            "compiler": gcc_ver, "compiler_path_name": gcc.name,
            "idf_libs": Path(pmap.get("compiler.sdk.path", "")).parent.name or None,
            "board_properties": {k: pmap.get(k) for k in shown},
            "board_property_mismatches": board_property_mismatches(board, pmap),
            "host": f"{platform.system()} {platform.release()} {platform.machine()}", "_gcc": gcc, "_gxx": gxx,
            "_board_macro": "ARDUINO_" + pmap.get("build.board", "")}


def pin_configuration(gxx: Path, board_macro: str, defines=(), mode: str = "normal") -> dict:
    """board_config.h as the firmware sees it: the board's C++ preprocessor with the board's Arduino macro."""
    dflags = [f"-D{d}" for d in defines] + (["-DAURALIS_DIAGNOSTIC_BUILD=1"] if mode == "diagnostic" else [])
    r = run([str(gxx), "-E", "-dM", "-x", "c++", f"-D{board_macro}", *dflags, str(SKETCH / "board_config.h")], check=False)
    if r.returncode != 0:
        raise SystemExit(f"board_config.h rejected for {board_macro}:\n{r.stderr}")
    return parse_pin_macros(r.stdout)


def _preprocess(gxx: Path, board_macro: str, text: str, defines=(), mode: str = "normal") -> str:
    dflags = [f"-D{d}" for d in defines] + (["-DAURALIS_DIAGNOSTIC_BUILD=1"] if mode == "diagnostic" else [])
    with tempfile.TemporaryDirectory() as d:
        probe = Path(d) / "probe.cpp"
        probe.write_text(text, encoding="utf-8")
        return run([str(gxx), "-E", "-P", "-x", "c++", f"-D{board_macro}", *dflags, f"-I{SKETCH}", str(probe)]).stdout


def actuator_probe(gxx: Path, board_macro: str, board: str, defines=(), mode: str = "normal") -> dict:
    return parse_actuator_probe(_preprocess(gxx, board_macro, ACTUATOR_PROBE, defines, mode), board)


def hardware_probe(gxx: Path, board_macro: str, defines=(), mode: str = "normal", overrides=()) -> dict:
    return parse_hardware_probe(_preprocess(gxx, board_macro, HARDWARE_PROBE, defines, mode), overrides)


def nm_model_symbols(gcc: Path, elf: Path) -> dict:
    nm = gcc.with_name(gcc.name.replace("gcc", "nm"))
    if not nm.is_file() or not elf.is_file():
        return {"status": "not available"}
    out = run([str(nm), "-S", "--defined-only", str(elf)], check=False).stdout
    found = {}
    for ln in out.splitlines():
        parts = ln.split()
        if len(parts) == 4 and parts[3] in MODEL_SYMBOLS:
            found[parts[3]] = found.get(parts[3], 0) + int(parts[1], 16)
    return {"status": "ok", "symbols": found,
            "note": "constants the compiler folded into code (no symbol) do not appear; see model_parameters"}


def git_state() -> dict:
    head = run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], check=False).stdout.strip() or None
    branch = run(["git", "-C", str(ROOT), "rev-parse", "--abbrev-ref", "HEAD"], check=False).stdout.strip() or None
    dirty = run(["git", "-C", str(ROOT), "status", "--porcelain", "--", str(SKETCH.relative_to(ROOT))], check=False).stdout
    return {"commit": head, "branch": branch, "sketch_dirty": bool(dirty.strip()),
            "note": "sketch_dirty: the sketch folder differs from the commit; the source digest identifies the files"}


def file_hashes(path: Path) -> dict:
    data = path.read_bytes()
    return {"file": path.name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            "md5": hashlib.md5(data).hexdigest()}


def source_date_epoch() -> int:
    """Commit time of HEAD. GCC uses SOURCE_DATE_EPOCH for __DATE__ / __TIME__ (the core's chip report embeds them),
    so clean builds of the same commit and toolchain give the same binary."""
    out = run(["git", "-C", str(ROOT), "log", "-1", "--format=%ct"], check=False).stdout.strip()
    return int(out) if out.isdigit() else 0


def compile_mode(cli, config, board, mode, digest32, pins, probe, clean=False, epoch=0, defines=(), custom=False,
                 ble=False, serial=False) -> dict:
    out_dir = build_dir(board, mode, custom, ble, serial)
    cmd = cli_base(cli, config) + ["compile", "--fqbn", fqbn(board), "--warnings", "all", "--build-path", str(out_dir),
                                   "--build-property", f"build.defines={build_defines(mode, digest32, defines)}"]
    cmd += (["--clean"] if clean else []) + [str(SKETCH)]
    r = run(cmd, check=False, env={**os.environ, "SOURCE_DATE_EPOCH": str(epoch)})
    text = r.stdout + "\n" + r.stderr
    warnings = count_warnings(text)
    res = {"mode": mode, "defines": build_defines(mode, digest32, defines), "clean": clean, "source_date_epoch": epoch,
           "returncode": r.returncode,
           "warnings": len(warnings), "warning_classes": classify_warnings(warnings), "warning_lines": warnings[:50], **parse_sizes(text),
           "actuator": actuator_state(mode, pins, probe, custom), "actuator_config": actuator_config(mode, pins, probe)}
    if r.returncode != 0:
        res["error_tail"] = text[-4000:]
        return res
    res["artifacts"] = [file_hashes(out_dir / f"auralis_model_d.ino.{ext}") for ext in ("bin", "elf")
                        if (out_dir / f"auralis_model_d.ino.{ext}").is_file()]
    return res


# ---------------------------------------------------------------- main
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--board", choices=tuple(BOARDS) + tuple(RETIRED_BOARDS), default=DEFAULT_BOARD)
    ap.add_argument("--mode", choices=MODES + ("both",), default="both")
    ap.add_argument("--cli")
    ap.add_argument("--config")
    ap.add_argument("--digest", action="store_true", help="print the source digest and exit")
    ap.add_argument("--list-ports", action="store_true", help="run 'arduino-cli board list' (read-only)")
    ap.add_argument("--print-upload-command", action="store_true", help="print (never run) the upload command")
    ap.add_argument("--port", default="<PORT>")
    ap.add_argument("--clean", action="store_true", help="rebuild everything (core included) from scratch")
    ap.add_argument("--allow-toolchain-mismatch", action="store_true")
    ap.add_argument("--ble", action="store_true",
                    help="compile the BLE communication subsystem in (AURALIS_BLE_ENABLED=1); builds into <board>-ble")
    ap.add_argument("--serial-link", action="store_true",
                    help="BENCH ONLY: also compile the USB bench link (AURALIS_SERIAL_LINK=1); needs --ble and "
                         "--mode diagnostic; builds into <board>-ble-serial")
    ap.add_argument("--define", action="append", default=[], metavar="AURALIS_NAME=INT",
                    help="explicit compile-only override (e.g. a confirmation flag); builds into custom/<board>")
    a = ap.parse_args(argv)
    if a.board in RETIRED_BOARDS:
        ap.error(f"--board {a.board}: {RETIRED_BOARDS[a.board]}")
    for x in a.define:
        if not DEFINE_RE.match(x):
            ap.error(f"--define must be AURALIS_NAME=integer, got {x!r}")
        if x.startswith("AURALIS_BLE_ENABLED="):
            ap.error("use --ble instead of --define AURALIS_BLE_ENABLED=...")
        if x.startswith("AURALIS_SERIAL_LINK="):
            ap.error("use --serial-link instead of --define AURALIS_SERIAL_LINK=...")
    if a.serial_link and not (a.ble and a.mode == "diagnostic"):
        ap.error("--serial-link (USB bench link) needs --ble and --mode diagnostic")
    custom = bool(a.define)
    defines = board_defines(a.board, ([BLE_DEFINE] if a.ble else []) + ([SERIAL_DEFINE] if a.serial_link else [])
                            + a.define)

    files = source_files()
    digest, per_file = source_digest(files)
    digest32 = digest[:8]
    if a.digest:
        print(digest32, digest)
        return 0
    cli = find_cli(a.cli)
    config = find_config(a.config)
    if a.list_ports:
        print(run(cli_base(cli, config) + ["board", "list"], check=False).stdout)
        return 0
    if a.print_upload_command:
        mode = "diagnostic" if a.mode == "both" else a.mode
        print("# NOT EXECUTED. Run manually only after approval, with the board and port verified (see the guide):")
        if custom:
            print("# refused: explicit-override builds are compile-only and have no upload command")
            return 2
        print(" ".join(f'"{c}"' if " " in str(c) else str(c) for c in upload_command(cli, config, a.board, mode, a.port, a.ble,
                                                                               a.serial_link)))
        return 0

    tc = toolchain_info(cli, config, a.board)
    gcc, gxx, board_macro = tc.pop("_gcc"), tc.pop("_gxx"), tc.pop("_board_macro")
    mismatch = [k for k, want in (("arduino_cli", PINNED["cli"]), ("core_version", PINNED["core_version"]))
                if tc.get(k) != want]
    if tc["board_property_mismatches"]:
        mismatch.append("board_properties")
    if mismatch and not a.allow_toolchain_mismatch:
        print(f"toolchain or board configuration differs from the pinned one: {mismatch} "
              f"{tc['board_property_mismatches']}", file=sys.stderr)
        return 2
    pmode = "diagnostic" if a.mode == "diagnostic" else "normal"     # bench-only overrides exist only in diagnostic
    pins = pin_configuration(gxx, board_macro, defines, pmode)
    if pins["board"] != a.board:
        print(f"board_config.h selected profile {pins['board']!r} for {a.board!r}", file=sys.stderr)
        return 2
    probe = actuator_probe(gxx, board_macro, a.board, defines, pmode)

    ref = json.loads(REFERENCE.read_text(encoding="utf-8"))
    header = (SKETCH / "stress_lr_D_w30.h").read_text(encoding="utf-8")
    bdef = BOARDS[a.board]
    manifest = {
        "schema": "auralis.firmware-build-manifest", "version": 2,
        "firmware": {"name": "auralis_model_d", "version": firmware_version((SKETCH / "firmware_identity.h").read_text(encoding="utf-8"))},
        "board": {"id": a.board, "label": bdef["label"], "role": bdef["role"], "fqbn": fqbn(a.board),
                  "architecture": bdef["architecture"], "serial": bdef["serial"], "arduino_macro": board_macro},
        "pins": {**pins, "note": pins_note(pins, custom)},
        "configuration": {"kind": "explicit_override" if custom else "default",
                          "class": "compile_only_override" if custom else "repository_configuration",
                          "meaning": CONFIGURATION_CLASSES["compile_only_override" if custom else "repository_configuration"],
                          "physical_verification": "not performed by this tool", "authorisation": NOT_ESTABLISHED,
                          "board_defines": board_defines(a.board), "overrides": list(a.define),
                          "note": "explicit overrides are compile-only checks; they confirm no hardware"},
        "communication": {**ble_configuration(a.ble, (SKETCH / "ble_protocol.h").read_text(encoding="utf-8"), tc.get("core_version")),
                          **({"usb_bench_link": "compiled in (AURALIS_SERIAL_LINK=1): diagnostic build, bench use "
                                                "only, never a person"} if a.serial_link else {})},
        "hardware": hardware_probe(gxx, board_macro, defines, pmode, a.define),
        "source_digest": digest, "source_digest32": digest32, "source_files": per_file,
        "model": {"config": "D", "features": ["hr_mean", "eda_slope_rel", "scr_count_rel"], "window_s": 30, "step_s": 5,
                  "fs_bvp_hz": 64, "fs_eda_hz": 4, "arithmetic": "float32", "smoothing": "4 of 5",
                  "model_digest": ref["model_digest"], "parameters": model_parameter_bytes(header),
                  "model_header_sha256": hashlib.sha256(normalised_bytes(SKETCH / "stress_lr_D_w30.h")).hexdigest()},
        "reference_digest": ref["digest"], "toolchain": tc, "toolchain_mismatch": mismatch, "git": git_state(),
        "builds": {},
        "notes": ["flash_bytes / ram_bytes are compile-time figures from the linker (static allocation only); heap, "
                  "stack and latency are runtime measurements reported by the diagnostic firmware",
                  "the .bin md5 can be compared with the diagnostic firmware's identity record (app_md5); this and "
                  "the source digest are build-consistency checks, not proof of which physical device produced a log",
                  "nothing was uploaded or flashed by this tool"],
    }
    epoch = source_date_epoch()
    modes = MODES if a.mode == "both" else (a.mode,)
    ok = True
    print(f"board {a.board} ({fqbn(a.board)}); pin profile {pins['profile']}, "
          f"{'confirmed' if pins['confirmed'] else 'NOT confirmed'}: SDA {pins['sda']}, SCL {pins['scl']}, "
          f"alert pin {pins['alert'] if pins['alert'] is not None else 'none'}, "
          f"{probe['macro']}={int(probe['confirmed'])}")
    for mode in modes:
        print(f"compiling {mode} ...", flush=True)
        mprobe = actuator_probe(gxx, board_macro, a.board, defines, mode) if mode == "diagnostic" else probe
        b = compile_mode(cli, config, a.board, mode, digest32, pins, mprobe, a.clean, epoch, defines, custom, a.ble,
                         a.serial_link)
        if b["returncode"] == 0:
            b["model_symbols"] = nm_model_symbols(gcc, build_dir(a.board, mode, custom, a.ble, a.serial_link)
                                                  / "auralis_model_d.ino.elf")
        b["hardware"] = hardware_probe(gxx, board_macro, defines, mode, a.define)
        manifest["builds"][mode] = b
        state = "OK" if b["returncode"] == 0 and b["warnings"] == 0 else "FAILED"
        ok &= state == "OK"
        print(f"  {mode}: {state}, warnings {b['warnings']} (project {b['warning_classes']['project']}, "
              f"third-party {b['warning_classes']['third_party']}), flash {b.get('flash_bytes')} / {b.get('flash_max_bytes')} B, "
              f"static RAM {b.get('ram_bytes')} / {b.get('ram_max_bytes')} B")
        print(f"  {mode} actuator: {b['actuator']}")
        for w in b["warning_lines"][:10]:
            print("   ", w)
        if b["returncode"] != 0:
            print(b.get("error_tail", ""))
    out = build_dir(a.board, "normal", custom, a.ble, a.serial_link).parent / "build_manifest.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    if a.mode != "both" and out.is_file():                 # keep the other build's entry
        old = json.loads(out.read_text(encoding="utf-8"))
        if (old.get("source_digest") == digest and old.get("configuration") == manifest["configuration"]
                and old.get("communication") == manifest["communication"]):
            manifest["builds"] = {**old.get("builds", {}), **manifest["builds"]}
    out.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"source digest {digest32}; manifest {out.relative_to(ROOT)}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
