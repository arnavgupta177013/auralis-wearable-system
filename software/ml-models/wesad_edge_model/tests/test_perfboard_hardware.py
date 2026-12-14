"""
Tests for the XIAO ESP32-C3 perfboard P4 AS BUILT (circuit: assembly manual rev P4, 12 Dec 2026; pin map and
capabilities: firmware hand-over of 14 Dec 2026, reported by the hardware owner, NOT confirmed by these tests):
I2C on GPIO5 / GPIO10, status LED on GPIO2 (active HIGH), no battery-voltage divider, no finger EDA, pads GPIO6 / 7 / 21
unusable. Covered: switched wrist EDA excitation, the series-sense conductance conversion
(EXC - 100k - skin - node - 330k - RET), acquisition timing budget, the USB interlock with an absent battery
measurement (battery_state "not_fitted": the interlock is never released outside the bench configuration), PWM motor
backend, status LED, event button, compile-time board guards (including the refusal of the retired as-designed P4,
P1 and provisional profiles), the safe-state initialisation and the device-status hardware object.

    PerfboardHostGroups   host-compiled C checks (test/perfboard_tests.c) on production headers with a simulated GPIO
                          and SYNTHETIC signals: excitation invariants after every GPIO operation, known-resistor
                          recovery, timing model, interlock, LED / button, two-topology pipeline replay
    P4ActuatorGlue      the sketch's actuator glue (PWM backend) under the P4 board_config.h
    BoardConfigGuards     board_config.h accepts the safe flag combinations and rejects every unsafe one at compile time
    HardwareProbe         firmware_build.py reads the effective P4 configuration from the header
    P4DeviceStatus      records of the retired as-designed P4 (battery divider fitted) still pass the contract
    AsBuiltDeviceStatus   as-built records (battery not fitted, interlock held) pass; every battery mis-report is refused
    P4NameTables        C name tables == schema enums; the validator's permission mask == alert_manager.h
    P4IndependentFixtures exact-fraction (Python) derivation of the P4 network vs the manual's bench table and the
                          firmware constants; independent of the C model
    P4ProfileIdentity     board id / hardware revision / pin profile and actuator enablement per define set
    P4StaticSafety        source checks: safe-state order in setup(), motor-gate pull-down, GPIO21 released, finger pins
                          never excited, I2C pins never reconfigured, GPIO2 never an ADC input, LED polarity,
                          battery capability never advertised without a divider, series-sense configuration

Synthetic and compile-time checks only. Nothing here is evidence about the assembled board, its wiring, electrical
behaviour, skin or physiology; physical results stay NOT RUN until hardware execution.
"""

import copy
from fractions import Fraction
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests import embedded_build as EB
from tests.prerequisites import host_compiler
from tests import test_embedded_reliability as reliability_tests   # module import: no duplicate discovery

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[2]
FW = EB.FIRMWARE
TOOLS = REPO / "firmware" / "esp32" / "tools"
SCHEMA = REPO / "documentation" / "system-architecture" / "telemetry" / "device-status-v1.schema.json"

P4 = ("ARDUINO_XIAO_ESP32C3", "AURALIS_HW_P4_AS_BUILT=1")           # the as-built P4 perfboard (current target)
RETIRED_P4 = ("ARDUINO_XIAO_ESP32C3", "AURALIS_HW_P4=1")             # as-designed P4 pin map: refused
WIRED = P4 + ("AURALIS_P4_AS_BUILT_WIRING_CONFIRMED=1",)
USB = "AURALIS_P4_AS_BUILT_USB_DETECT_CONFIRMED=1"
EXC = "AURALIS_P4_AS_BUILT_EDA_EXCITATION_CONFIRMED=1"
LED = "AURALIS_P4_AS_BUILT_STATUS_LED_CONFIRMED=1"
MOTOR = (USB, "AURALIS_P4_AS_BUILT_MOTOR_CONFIRMED=1",
         "AURALIS_P4_AS_BUILT_MOTOR_PWM_HZ=1000", "AURALIS_P4_AS_BUILT_MOTOR_DUTY_PERMILLE=650")   # compile-only, not approved


def _load(name: str):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, TOOLS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _c_names(header: str, table: str) -> list:
    txt = (FW / header).read_text(encoding="utf-8")
    body = re.search(rf"{table}\s*\[[^\]]*\]\s*=\s*\{{(.*?)\}};", txt, re.S).group(1)
    return re.findall(r'"([^"]*)"', body)


def _host_batch(jobs: dict, source: str, mode: str) -> dict:
    """Compile (mode 'syntax': exit code) or preprocess (mode 'pre': text) `source` once per define set."""
    from src import export_esp32
    cc = export_esp32.find_host_compiler()
    tmp = Path(tempfile.mkdtemp())
    try:
        (tmp / "probe.cpp").write_text(source, encoding="utf-8")
        out = {}
        if cc[0] == "msvc":
            lines = ["@echo off"] + ([f'call "{cc[1]}" >nul'] if cc[1] else [])
            for i, (name, defs) in enumerate(jobs.items()):
                d = " ".join(f"/D{x}" for x in defs)
                if mode == "syntax":
                    lines += [f'cl /nologo /std:c++17 /Zs /TP {d} /I"{FW}" "{tmp / "probe.cpp"}" >nul 2>&1',
                              f'>>"{tmp / "rc.txt"}" echo {i} %ERRORLEVEL%']
                else:
                    lines.append(f'cl /nologo /std:c++17 /EP /TP {d} /I"{FW}" "{tmp / "probe.cpp"}" >"{tmp / f"{i}.txt"}" 2>nul')
            (tmp / "run.bat").write_text("\r\n".join(lines) + "\r\n", encoding="ascii")
            subprocess.run(["cmd", "/c", str(tmp / "run.bat")], capture_output=True, text=True)
            if mode == "syntax":
                rc = dict(x.split() for x in (tmp / "rc.txt").read_text().split("\n") if x.strip())
                out = {name: int(rc[str(i)]) for i, name in enumerate(jobs)}
            else:
                out = {name: (tmp / f"{i}.txt").read_text(errors="replace") for i, name in enumerate(jobs)}
        else:
            cxx = shutil.which("g++" if cc[0] == "gcc" else "clang++")
            for name, defs in jobs.items():
                args = [cxx, "-std=c++17", *(f"-D{x}" for x in defs), f"-I{FW}", str(tmp / "probe.cpp")]
                if mode == "syntax":
                    out[name] = subprocess.run(args[:1] + ["-fsyntax-only"] + args[1:], capture_output=True).returncode
                else:
                    out[name] = subprocess.run(args[:1] + ["-E", "-P"] + args[1:], capture_output=True, text=True).stdout
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@host_compiler
class PerfboardHostGroups(unittest.TestCase):
    # exact number of CHECK statements per group (a smaller count means checks were silently skipped)
    MIN_CHECKS = {"excitation": 25, "conversion": 38, "schedule": 7, "power": 27, "io": 15, "pipeline": 4}

    @classmethod
    def setUpClass(cls):
        cls.exe = EB.compile_c(FW / "test" / "perfboard_tests.c", "perfboard_tests")

    def _group(self, g):
        r = EB.run_groups(self.exe, g)
        self.assertFalse(r["fail"], "\n".join(f"{n}: {d}" for n, d in r["fail"]))
        self.assertEqual(r["returncode"], 0, r["stdout"][-2000:] + r["stderr"])
        self.assertGreaterEqual(len(r["pass"]), self.MIN_CHECKS[g], f"only {len(r['pass'])} checks ran in group {g}")
        return r

    def test_excitation_invariants_hold_after_every_gpio_operation(self):
        self._group("excitation")

    def test_p4_series_sense_conversion_and_superseded_equation(self):
        r = self._group("conversion")
        self.assertTrue(any(i.startswith("superseded equation at 470k: 91053 Ohm") for i in r["info"]), r["info"])
        self.assertTrue(any("maximum electrode current" in i and "7.674 uA" in i for i in r["info"]), r["info"])

    def test_timing_budget_keeps_wrist_frames_valid(self):
        r = self._group("schedule")
        worst = next(i for i in r["info"] if i.startswith("timing model, wrist only, worst-case"))
        self.assertGreaterEqual(int(re.search(r"steady (\d+)", worst).group(1)), 19, worst)

    def test_power_interlock_and_battery_hysteresis(self):
        r = self._group("power")
        names = {n for n in r["pass"]}
        for need in ("not_fitted_never_permits_with_usb_absent", "not_fitted_refuses_every_reading",
                     "not_fitted_state_distinct_from_unknown_and_low", "fitted_board_never_reports_not_fitted"):
            self.assertIn(need, names)

    def test_status_led_and_event_button(self):
        self._group("io")

    def test_two_topology_replay_gives_the_same_decisions(self):
        r = self._group("pipeline")
        agree = next(i for i in r["info"] if i.startswith("decisions agree"))
        a, b = map(int, re.search(r"(\d+)/(\d+)", agree).groups())
        self.assertEqual(a, b, agree)
        self.assertGreater(b, 50, agree)


@host_compiler
class P4ActuatorGlue(unittest.TestCase):
    """The sketch's actuator glue with the PWM backend (GPIO-matrix routing, LEDC duty) under the P4 header."""

    PWM = {"pwm_init": 4, "pwm_timer_config_fail": 3, "pwm_channel_config_fail": 3, "pwm_duty_fail": 3}
    HELD = {"p4_default": P4 + ("AURALIS_DIAGNOSTIC_BUILD=0",),
            "p4_diagnostic": P4 + ("AURALIS_DIAGNOSTIC_BUILD=1",),
            "p4_wired_no_motor": WIRED + ("AURALIS_DIAGNOSTIC_BUILD=0", USB),
            "p4_motor_diagnostic": WIRED + MOTOR + ("AURALIS_DIAGNOSTIC_BUILD=1",)}

    def _run(self, exe, scenario, n):
        r = EB.run_groups(exe, scenario)
        self.assertFalse(r["fail"], chr(10).join(f"{k}: {d}" for k, d in r["fail"]))
        self.assertEqual((r["returncode"], len(r["pass"])), (0, n), r["stdout"] + r["stderr"])

    def test_confirmed_motor_build_fails_closed(self):
        exe = EB.build_actuator_glue("glue_p4_pwm", WIRED + MOTOR + ("AURALIS_DIAGNOSTIC_BUILD=0",))
        for scenario, n in {**reliability_tests.ActuatorGlue.NORMAL, **self.PWM}.items():
            with self.subTest(scenario):
                self._run(exe, scenario, n)

    def test_unconfirmed_and_diagnostic_builds_never_drive_the_pin(self):
        for name, defines in self.HELD.items():
            with self.subTest(name):
                self._run(EB.build_actuator_glue(f"glue_{name}", defines), "held", 3)


@host_compiler
class BoardConfigGuards(unittest.TestCase):
    """Every unsafe combination of the P4 confirmation flags is a compile error; the safe ones compile."""

    ACCEPT = {
        "devkit_default": ("ARDUINO_ESP32_DEV",),
        "xiao_generic_default": ("ARDUINO_XIAO_ESP32C3",),
        "p4_default": P4,
        "p4_default_diagnostic": P4 + ("AURALIS_DIAGNOSTIC_BUILD=1",),
        "p4_wired": WIRED,
        "p4_usb_detect": WIRED + (USB,),
        "p4_excitation": WIRED + (USB, EXC),
        "p4_led": WIRED + (LED,),
        "p4_motor": WIRED + MOTOR,
        "p4_every_function": WIRED + MOTOR + (EXC, LED),
        "p4_every_function_diagnostic": WIRED + MOTOR + (EXC, LED, "AURALIS_DIAGNOSTIC_BUILD=1"),
        "p4_bench_diagnostic": WIRED + ("AURALIS_DIAGNOSTIC_BUILD=1", EXC, "AURALIS_P4_AS_BUILT_BENCH_EXCITATION=1"),
    }
    REJECT = {
        "p4_on_devkit": ("ARDUINO_ESP32_DEV", "AURALIS_HW_P4_AS_BUILT=1"),
        "p4_flag_without_profile": ("ARDUINO_XIAO_ESP32C3", "AURALIS_P4_AS_BUILT_WIRING_CONFIRMED=1"),
        "generic_xiao_flag_with_p4": P4 + ("AURALIS_XIAO_WIRING_CONFIRMED=1",),
        "usb_without_wiring": P4 + (USB,),
        "led_without_wiring": P4 + (LED,),
        "excitation_without_usb_or_bench": WIRED + (EXC,),
        "bench_in_normal_build": WIRED + (EXC, "AURALIS_P4_AS_BUILT_BENCH_EXCITATION=1"),
        "bench_without_excitation": WIRED + ("AURALIS_DIAGNOSTIC_BUILD=1", "AURALIS_P4_AS_BUILT_BENCH_EXCITATION=1"),
        "motor_without_usb_detect": WIRED + MOTOR[1:],
        "motor_without_frequency": WIRED + MOTOR[:2] + ("AURALIS_P4_AS_BUILT_MOTOR_DUTY_PERMILLE=650",),
        "motor_without_duty": WIRED + MOTOR[:2] + ("AURALIS_P4_AS_BUILT_MOTOR_PWM_HZ=1000",),
        "motor_frequency_too_low": WIRED + MOTOR[:2] + ("AURALIS_P4_AS_BUILT_MOTOR_PWM_HZ=50", "AURALIS_P4_AS_BUILT_MOTOR_DUTY_PERMILLE=650"),
        "motor_frequency_too_high": WIRED + MOTOR[:2] + ("AURALIS_P4_AS_BUILT_MOTOR_PWM_HZ=50000", "AURALIS_P4_AS_BUILT_MOTOR_DUTY_PERMILLE=650"),
        "motor_duty_above_full": WIRED + MOTOR[:2] + ("AURALIS_P4_AS_BUILT_MOTOR_PWM_HZ=1000", "AURALIS_P4_AS_BUILT_MOTOR_DUTY_PERMILLE=1001"),
        # capabilities the as-built board does not have: no flag exists, even one defined as 0
        "finger_flag": WIRED + (USB, EXC, "AURALIS_P4_AS_BUILT_FINGER_EDA_CONFIRMED=1"),
        "finger_flag_zero": P4 + ("AURALIS_P4_AS_BUILT_FINGER_EDA_CONFIRMED=0",),
        "battery_sense_flag": WIRED + (USB, "AURALIS_P4_AS_BUILT_BATTERY_SENSE_CONFIRMED=1"),
        "power_sense_flag": WIRED + ("AURALIS_P4_AS_BUILT_POWER_SENSE_CONFIRMED=1",),
        "battery_pin_entered": P4 + ("AURALIS_P4_AS_BUILT_PIN_VBAT=2",),
        # retired as-designed P4 (manual pin map): refused in every form, alone or next to the as-built profile, even
        # defined as 0 (no alias: each confirmation was given for the other pin map)
        "retired_p4_profile_alone": RETIRED_P4,
        "retired_p4_profile_with_as_built": P4 + ("AURALIS_HW_P4=1",),
        "retired_p4_profile_zero": P4 + ("AURALIS_HW_P4=0",),
        "retired_p4_wiring_flag": WIRED + ("AURALIS_P4_WIRING_CONFIRMED=1",),
        "retired_p4_power_flag": WIRED + ("AURALIS_P4_POWER_SENSE_CONFIRMED=1",),
        "retired_p4_excitation_flag": WIRED + (USB, "AURALIS_P4_EDA_EXCITATION_CONFIRMED=1"),
        "retired_p4_finger_flag_zero": P4 + ("AURALIS_P4_FINGER_EDA_CONFIRMED=0",),
        "retired_p4_led_flag": WIRED + ("AURALIS_P4_STATUS_LED_CONFIRMED=1",),
        "retired_p4_motor_values": WIRED + MOTOR + ("AURALIS_P4_MOTOR_PWM_HZ=1000",),
        "retired_p4_duty_value": WIRED + MOTOR + ("AURALIS_P4_MOTOR_DUTY_PERMILLE=650",),
        "retired_p4_motor_flag_zero": P4 + ("AURALIS_P4_MOTOR_CONFIRMED=0",),
        "retired_p4_bench_flag": WIRED + ("AURALIS_DIAGNOSTIC_BUILD=1", "AURALIS_P4_BENCH_EXCITATION=1"),
        "retired_p4_on_generic_xiao": ("ARDUINO_XIAO_ESP32C3", "AURALIS_P4_STATUS_LED_CONFIRMED=0"),
        "retired_p4_on_devkit": ("ARDUINO_ESP32_DEV", "AURALIS_HW_P4=0"),
        # retired provisional profile: refused in every form, even a flag defined as 0 (no silent alias to P4)
        "retired_profile_alone": ("ARDUINO_XIAO_ESP32C3", "AURALIS_HW_REVC=1"),
        "retired_profile_with_p4": P4 + ("AURALIS_HW_REVC=1",),
        "retired_profile_zero": P4 + ("AURALIS_HW_REVC=0",),
        "retired_wiring_flag": P4 + ("AURALIS_REVC_WIRING_CONFIRMED=1",),
        "retired_motor_flag_zero": P4 + ("AURALIS_REVC_MOTOR_CONFIRMED=0",),
        "retired_bench_flag": WIRED + ("AURALIS_DIAGNOSTIC_BUILD=1", "AURALIS_REVC_BENCH_EXCITATION=1"),
        "retired_flag_on_devkit": ("ARDUINO_ESP32_DEV", "AURALIS_REVC_EDA_EXCITATION_CONFIRMED=1"),
        # retired perfboard P1: refused in every form, alone or next to P4, even defined as 0 (no alias, no carry-over)
        "retired_p1_profile_alone": ("ARDUINO_XIAO_ESP32C3", "AURALIS_HW_P1=1"),
        "retired_p1_profile_with_p4": P4 + ("AURALIS_HW_P1=1",),
        "retired_p1_profile_zero": P4 + ("AURALIS_HW_P1=0",),
        "retired_p1_wiring_flag": WIRED + ("AURALIS_P1_WIRING_CONFIRMED=1",),
        "retired_p1_power_flag": WIRED + ("AURALIS_P1_POWER_SENSE_CONFIRMED=1",),
        "retired_p1_excitation_flag": WIRED + (USB, "AURALIS_P1_EDA_EXCITATION_CONFIRMED=1"),
        "retired_p1_finger_flag_zero": P4 + ("AURALIS_P1_FINGER_EDA_CONFIRMED=0",),
        "retired_p1_led_flag": WIRED + ("AURALIS_P1_STATUS_LED_CONFIRMED=1",),
        "retired_p1_motor_flag_zero": P4 + ("AURALIS_P1_MOTOR_CONFIRMED=0",),
        "retired_p1_motor_values": WIRED + MOTOR + ("AURALIS_P1_MOTOR_PWM_HZ=1000", "AURALIS_P1_MOTOR_DUTY_PERMILLE=650"),
        "retired_p1_bench_flag": WIRED + ("AURALIS_DIAGNOSTIC_BUILD=1", "AURALIS_P1_BENCH_EXCITATION=1"),
        "retired_p1_on_generic_xiao": ("ARDUINO_XIAO_ESP32C3", "AURALIS_P1_WIRING_CONFIRMED=0"),
        "retired_p1_on_devkit": ("ARDUINO_ESP32_DEV", "AURALIS_HW_P1=0"),
    }

    @classmethod
    def setUpClass(cls):
        src = '#include "board_config.h"\nint main() { return AURALIS_PIN_SDA >= -1 ? 0 : 1; }\n'
        jobs = {**{f"a:{k}": v for k, v in cls.ACCEPT.items()}, **{f"r:{k}": v for k, v in cls.REJECT.items()}}
        cls.rc = _host_batch(jobs, src, "syntax")

    def test_safe_combinations_compile(self):
        bad = [k for k in self.ACCEPT if self.rc[f"a:{k}"] != 0]
        self.assertEqual(bad, [], "safe configurations rejected")

    def test_unsafe_combinations_are_compile_errors(self):
        bad = [k for k in self.REJECT if self.rc[f"r:{k}"] == 0]
        self.assertEqual(bad, [], "unsafe configurations accepted")


@host_compiler
class HardwareProbe(unittest.TestCase):
    """firmware_build.py's hardware probe (what the manifest records) under the real header."""

    @classmethod
    def setUpClass(cls):
        cls.B = _load("firmware_build")
        jobs = {"devkit": ("ARDUINO_ESP32_DEV",), "p4_default": P4, "p4_motor": WIRED + MOTOR,
                "p4_bench": WIRED + ("AURALIS_DIAGNOSTIC_BUILD=1", EXC, "AURALIS_P4_AS_BUILT_BENCH_EXCITATION=1"),
                "p4_every_function": WIRED + MOTOR + (EXC, LED)}
        text = _host_batch(jobs, cls.B.HARDWARE_PROBE, "pre")
        cls.p = {k: cls.B.parse_hardware_probe(v) for k, v in text.items()}
        # the same motor configuration as the build tool records it when it came from --define overrides
        cls.p_override = cls.B.parse_hardware_probe(text["p4_motor"], WIRED + MOTOR)

    def test_default_p4_profile_drives_nothing(self):
        p = self.p["p4_default"]
        self.assertTrue(p["p4_family_profile"])
        self.assertEqual((p["hw_revision"], p["eda_topology"], p["actuator_backend"]),
                         ("perfboard_p4_as_built", "switched", "none"))
        self.assertTrue(p["eda_conversion"].startswith("series_sense"), p["eda_conversion"])
        self.assertTrue(all(v is None for v in p["effective_pins"].values()), p["effective_pins"])
        self.assertFalse(any(p["permissions"].values()), p["permissions"])
        self.assertIsNone(p["motor_pwm"])
        self.assertIn("not performed", p["physical_verification"])
        self.assertTrue(p["battery_voltage_sense"].startswith("not fitted"), p["battery_voltage_sense"])
        self.assertTrue(p["finger_eda_acquisition"].startswith("not available"), p["finger_eda_acquisition"])

    def test_every_as_built_function_confirmed_uses_the_reported_pins_only(self):
        """Effective pins with every as-built flag set: exactly the hand-over map; never a finger, battery or
        unusable pad (the I2C pins are checked by AsBuiltPinRules)."""
        p = self.p["p4_every_function"]
        pins = p["effective_pins"]
        self.assertEqual((pins["eda_exc_w"], pins["eda_ret_w"], pins["usb_det"], pins["status_led"], pins["button"],
                          pins["alert"]), (3, 4, 8, 2, 9, 20))
        self.assertEqual((pins["eda_exc_f"], pins["eda_ret_f"], pins["vbat"]), (None, None, None))
        self.assertFalse({6, 7, 21} & {v for v in pins.values() if v is not None}, pins)
        self.assertFalse(p["permissions"]["finger_eda_wired"])
        self.assertTrue(p["permissions"]["power_sense"])
        self.assertTrue(p["battery_voltage_sense"].startswith("not fitted"), p["battery_voltage_sense"])
        self.assertIn("never be", p["motor_pwm"]["runtime_limitation"])

    def test_confirmed_motor_reports_pwm_values_as_entered_not_measured(self):
        p = self.p["p4_motor"]
        self.assertEqual(p["actuator_backend"], "pwm")
        self.assertEqual(p["effective_pins"]["alert"], 20)
        self.assertEqual((p["motor_pwm"]["frequency_hz"], p["motor_pwm"]["duty_permille"]), (1000, 650))
        self.assertIn("not measured", p["motor_pwm"]["status"])
        self.assertFalse(p["permissions"]["eda_excitation"])

    def test_manifest_never_calls_motor_values_approved_or_authorised(self):
        """A compile-only override and a board_config.h entry are reported differently, and neither is ever called
        approved, physically verified or authorised: this tool only compiles."""
        entered, override = self.p["p4_motor"]["motor_pwm"], self.p_override["motor_pwm"]
        self.assertEqual((entered["source"], override["source"]), ("board_config.h", "compile_only_override"))
        self.assertIn("NOT approved", override["status"])
        self.assertIn("NOT authorised", override["status"])
        self.assertIn("not established by this tool", entered["status"])
        for m in (entered, override):
            self.assertEqual(m["physical_verification"], "not performed")
            self.assertIn("not established by this tool", m["authorisation"])
            self.assertNotRegex(m["status"].replace("NOT approved", ""), r"(?i)\bapproved values\b")
        B = self.B
        self.assertEqual(set(B.CONFIGURATION_CLASSES), {"compile_only_override", "repository_configuration"})
        self.assertIn("NOT physically verified", B.CONFIGURATION_CLASSES["compile_only_override"])
        self.assertIn("never by this tool", B.CONFIGURATION_CLASSES["repository_configuration"])
        self.assertIn("compile-only override", B.pins_note({"confirmed": True}, True))
        self.assertIn("does not verify", B.pins_note({"confirmed": True}, False))
        self.assertIn("confirmed=false", B.pins_note({"confirmed": False}, False))
        on = {"macro": "AURALIS_P4_AS_BUILT_MOTOR_CONFIRMED", "confirmed": True, "enabled": True}
        self.assertIn("compile-only override, NOT authorised", B.actuator_state("normal", {"alert": 20}, on, True))
        self.assertIn("board_config.h entry", B.actuator_state("normal", {"alert": 20}, on, False))

    def test_bench_and_devkit(self):
        self.assertTrue(self.p["p4_bench"]["permissions"]["bench_only_excitation"])
        self.assertEqual(self.p["p4_bench"]["effective_pins"]["eda_exc_w"], 3)
        d = self.p["devkit"]
        self.assertEqual((d["p4_family_profile"], d["eda_topology"], d["hw_revision"]), (False, "fixed_divider", "breadboard_v0.3"))
        self.assertTrue(d["battery_voltage_sense"].startswith("not sensed"), d["battery_voltage_sense"])
        self.assertTrue(d["eda_conversion"].startswith("fixed_divider"), d["eda_conversion"])

    def test_tools_run_from_the_canonical_repository_root(self):
        """GCC records the working directory in the DWARF info and the app descriptor hashes the ELF: a caller's
        'c:\\' vs 'C:\\' spelling made otherwise identical builds differ. Every tool runs with cwd = resolved ROOT."""
        seen = {}

        def fake(cmd, **kw):
            seen.update(kw)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        real = self.B.subprocess.run
        self.B.subprocess.run = fake
        try:
            self.B.run(["arduino-cli", "version"])
        finally:
            self.B.subprocess.run = real
        self.assertEqual(seen.get("cwd"), str(self.B.ROOT))
        self.assertEqual(self.B.ROOT, self.B.ROOT.resolve())

    def test_incomplete_probe_is_refused(self):
        with self.assertRaises(ValueError):
            self.B.parse_hardware_probe("auralis_hw p4_family 1\n")

    def test_retired_board_id_is_refused_without_alias(self):
        B = self.B
        self.assertNotIn("xiao_esp32c3_revc", B.BOARDS)
        self.assertNotIn("xiao_esp32c3_p1", B.BOARDS)
        self.assertNotIn("xiao_esp32c3_p4", B.BOARDS)
        self.assertIn("xiao_esp32c3_p4_as_built", B.BOARDS)
        for retired, commit in (("xiao_esp32c3_revc", "54f14a0"), ("xiao_esp32c3_p1", "3437875"),
                                ("xiao_esp32c3_p4", "72ed46a")):
            with self.subTest(retired):
                err = __import__("io").StringIO()
                code = None
                with __import__("contextlib").redirect_stderr(err):
                    try:
                        B.main(["--board", retired, "--digest"])
                    except SystemExit as e:
                        code = e.code
                    except Exception as e:   # reaching the build path at all means the migration check did not refuse it
                        self.fail(f"retired board id was not refused before the build path ({type(e).__name__}: {e})")
                self.assertEqual(code, 2, "retired board id must be refused with an argument error (exit 2)")
                self.assertIn("xiao_esp32c3_p4_as_built", err.getvalue())
                self.assertIn(commit, err.getvalue())

    def test_p4_board_and_define_validation(self):
        B = self.B
        self.assertEqual(B.board_defines("xiao_esp32c3_p4_as_built"), ["AURALIS_HW_P4_AS_BUILT=1"])
        self.assertEqual(B.board_defines("xiao_esp32c3"), [])
        every = [d for b in B.BOARDS for d in B.board_defines(b)]
        self.assertNotIn("AURALIS_HW_P1=1", every)
        self.assertNotIn("AURALIS_HW_P4=1", every)
        self.assertIn("-DAURALIS_HW_P4_AS_BUILT=1",
                      B.build_defines("normal", "0" * 8, B.board_defines("xiao_esp32c3_p4_as_built")))
        for bad in ("AURALIS_DIAGNOSTIC_BUILD=0", "AURALIS_SOURCE_DIGEST=1", "X=1; rm", "AURALIS_X=abc"):
            with self.subTest(bad), self.assertRaises(ValueError):
                B.build_defines("normal", "0" * 8, [bad])


@host_compiler
class P4DeviceStatus(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from src import device_status_fixtures as G
        cls.T = _load("telemetry_contract")
        cls.schema = cls.T.load_status_schema()
        recs, cls.out = G.host_records(G.build_host(), "status-p4")
        cls.recs = [r["ds"] for r in recs if r["type"] == "device_status"]

    def _errors(self, recs):
        return self.T.validate_status_lines([json.dumps(r) for r in recs], self.schema, "synthetic")["errors"]

    def test_records_pass_and_cover_the_interlock(self):
        self.assertEqual(len(self.recs), 6, self.out[-3:])
        self.assertEqual(self._errors(self.recs), [])
        hw = [r["hardware"] for r in self.recs]
        self.assertEqual([h["power"]["interlock_active"] for h in hw], [False, True, True, False, False, False])
        self.assertTrue(self.recs[0]["alert"]["actuator_commanded"])
        held = self.recs[1]
        self.assertEqual((held["reliability"]["state"], held["hardware"]["eda"]["excitation"]), ("startup", "idle"))
        self.assertIn("power_interlock", held["alert"]["inhibit"])
        self.assertFalse(held["alert"]["actuator_permitted"])
        last = self.recs[-1]
        self.assertEqual((last["reliability"]["state"], last["hardware"]["eda"]["excitation_fault"]),
                         ("sensor_fault", "readback_mismatch"))
        for r in self.recs:
            self.assertEqual(r["hardware"]["physical_verification"], "not_verified_by_firmware")
            self.assertEqual(r["hardware"]["actuator"]["output_basis"], "commanded_not_measured")

    def test_corrupted_records_are_refused(self):
        def held(f):
            r = copy.deepcopy(self.recs[1]); f(r); return r

        def ready(f):
            r = copy.deepcopy(self.recs[0]); f(r); return r
        mutants = {
            "excited_while_interlocked": held(lambda r: r["hardware"]["eda"].update(excitation="wrist")),
            "interlock_without_inhibit": held(lambda r: (r["alert"]["inhibit"].remove("power_interlock"),
                                                         r["alert"].update(inhibit_raw=r["alert"]["inhibit_raw"] & ~(1 << 9)))),
            "interlock_names_vs_raw": held(lambda r: r["hardware"]["power"].update(interlock=[])),
            "interlock_flag_vs_fault": ready(lambda r: r["hardware"]["power"].update(interlock_active=True)),
            "battery_mv_without_state": ready(lambda r: r["hardware"]["power"].update(battery_state="unknown")),
            "bench_in_normal_build": ready(lambda r: r["hardware"]["permissions"].update(bench_only=True)),
            "excited_without_permission": ready(lambda r: r["hardware"]["permissions"].update(eda_excitation=False)),
            "finger_excited": ready(lambda r: r["hardware"]["eda"].update(excitation="finger")),
            "commanded_unconfigured": ready(lambda r: r["hardware"]["actuator"].update(configured=False)),
            "motor_on_gpio_backend": ready(lambda r: r["hardware"]["actuator"].update(backend="gpio")),
            "physical_claim": ready(lambda r: r["hardware"].update(physical_verification="verified")),
            "measured_output_claim": ready(lambda r: r["hardware"]["actuator"].update(output_basis="measured")),
            "unknown_field": ready(lambda r: r["hardware"].update(extra=1)),
        }
        for name, rec in mutants.items():
            with self.subTest(name):
                self.assertNotEqual(self._errors([rec]), [], name)


@host_compiler
class AsBuiltDeviceStatus(unittest.TestCase):
    """As-built records from a live host session (status-p4-as-built): no battery divider, so battery_mv is null, the
    state is not_fitted, the interlock carries battery_not_fitted and is never released in a normal build."""

    @classmethod
    def setUpClass(cls):
        from src import device_status_fixtures as G
        cls.T = _load("telemetry_contract")
        cls.schema = cls.T.load_status_schema()
        recs, cls.out = G.host_records(G.build_host(), "status-p4-as-built")
        cls.recs = [r["ds"] for r in recs if r["type"] == "device_status"]

    def _errors(self, recs):
        return self.T.validate_status_lines([json.dumps(r) for r in recs], self.schema, "synthetic")["errors"]

    def test_records_pass_and_the_interlock_is_always_held(self):
        self.assertEqual(len(self.recs), 5, self.out[-3:])
        self.assertEqual(self._errors(self.recs), [])
        for r in self.recs:
            hw, pw = r["hardware"], r["hardware"]["power"]
            self.assertEqual((hw["board"], hw["hw_revision"]), ("xiao_esp32c3_p4_as_built", "perfboard_p4_as_built"))
            self.assertEqual((pw["battery_state"], pw["battery_mv"]), ("not_fitted", None))
            self.assertIn("battery_not_fitted", pw["interlock"])
            self.assertFalse({"battery_unknown", "battery_low"} & set(pw["interlock"]))
            self.assertTrue(pw["interlock_active"])
            self.assertEqual(hw["eda"]["excitation"], "idle")
            self.assertFalse(r["alert"]["actuator_commanded"])
            self.assertFalse(r["alert"]["actuator_permitted"])
            self.assertNotEqual(r["reliability"]["state"], "monitoring_ready")
            self.assertEqual(hw["eda"]["finger"], "not_permitted")
        self.assertEqual([r["hardware"]["power"]["usb"] for r in self.recs], ["unknown", "present", "absent", "absent", "absent"])
        self.assertEqual(self.recs[3]["hardware"]["power"]["interlock"], ["battery_not_fitted"])   # battery only: held

    def test_every_battery_misreport_is_refused(self):
        held = self.recs[3]

        def mut(f, src=held):
            r = copy.deepcopy(src); f(r); return r

        def pw(**kw):
            return lambda r: r["hardware"]["power"].update(**kw)

        def drop_reason(r):
            p = r["hardware"]["power"]
            p["interlock"] = [x for x in p["interlock"] if x != "battery_not_fitted"]
            p["interlock_raw"] &= ~(1 << 6)

        def add_reason(name, bit):
            def f(r):
                p = r["hardware"]["power"]
                p["interlock"] = sorted(set(p["interlock"]) | {name}, key=self.T.load_status_schema()["properties"]["hardware"]
                                        ["properties"]["power"]["properties"]["interlock"]["items"]["enum"].index)
                p["interlock_raw"] |= 1 << bit
            return f

        def release(r):
            r["hardware"]["power"]["interlock_active"] = False
            r["reliability"]["faults"] = [x for x in r["reliability"]["faults"] if x != "power_interlock"]
            r["reliability"]["faults_raw"] &= ~(1 << 7)
            r["alert"]["inhibit"] = [x for x in r["alert"]["inhibit"] if x != "power_interlock"]
            r["alert"]["inhibit_raw"] &= ~(1 << 9)
        mutants = {
            "substitute_zero_voltage": mut(pw(battery_mv=0)),
            "substitute_full_voltage": mut(pw(battery_mv=4200)),
            "reported_ok": mut(pw(battery_state="ok", battery_mv=3900)),
            "reported_unknown": mut(pw(battery_state="unknown")),
            "reported_not_sensed": mut(pw(battery_state="not_sensed")),
            "not_fitted_reason_missing": mut(drop_reason),
            "battery_unknown_reason_added": mut(add_reason("battery_unknown", 4)),
            "battery_low_reason_added": mut(add_reason("battery_low", 5)),
            "interlock_released_in_normal_build": mut(release),
            "not_fitted_on_devkit_board": mut(lambda r: r["hardware"].update(board="esp32_devkit")),
            "not_fitted_on_retired_p4_board": mut(lambda r: r["hardware"].update(board="xiao_esp32c3_p4")),
        }
        for name, rec in mutants.items():
            with self.subTest(name):
                self.assertNotEqual(self._errors([rec]), [], name)


class P4NameTables(unittest.TestCase):
    def test_c_name_tables_equal_schema_enums(self):
        H = json.loads(SCHEMA.read_text(encoding="utf-8"))["properties"]["hardware"]["properties"]
        self.assertEqual(_c_names("power_safety.h", "PS_REASON_NAMES"), H["power"]["properties"]["interlock"]["items"]["enum"])
        self.assertEqual(["not_sensed"] + _c_names("power_safety.h", "PS_USB_NAMES"), H["power"]["properties"]["usb"]["enum"])
        self.assertEqual(_c_names("eda_excitation.h", "EDX_FAULT_NAMES"), H["eda"]["properties"]["excitation_fault"]["enum"])
        self.assertEqual(["not_present"] + _c_names("eda_excitation.h", "EDX_CHANNEL_NAMES"), H["eda"]["properties"]["excitation"]["enum"])
        self.assertEqual(["not_configured"] + _c_names("status_indicator.h", "SI_PATTERN_NAMES"), H["status_led"]["enum"])
        self.assertEqual(_c_names("actuator_output.h", "AO_FAULT_IDS"), H["actuator"]["properties"]["fault"]["enum"])

    def test_validator_permission_mask_matches_the_firmware(self):
        am = (FW / "alert_manager.h").read_text(encoding="utf-8")
        mask = int(re.search(r"#define AM_I_PERMISSION_MASK\s+(0x[0-9A-Fa-f]+)u", am).group(1), 16)
        self.assertEqual(_load("telemetry_contract").AM_PERMISSION_MASK, mask)
        bit = int(re.search(r"AM_I_POWER_INTERLOCK\s*=\s*1u?\s*<<\s*(\d+)", am).group(1))
        self.assertTrue(mask >> bit & 1, "the power interlock must withdraw actuator permission")

    def test_finger_eda_never_reaches_the_model(self):
        """The auxiliary finger channel has no path into the pipeline: nothing outside eda_excitation.h, the sketch
        and the diagnostics names it, and the frozen model's inputs are unchanged."""
        for f in ("inference_pipeline.h", "eda_frontend.h", "reliability_manager.h", "alert_manager.h"):
            self.assertNotIn("eda_aux_sample", (FW / f).read_text(encoding="utf-8"), f)
        ino = (FW / "auralis_model_d.ino").read_text(encoding="utf-8")
        self.assertNotRegex(ino, r"ip_push_eda\([^;]*(finger|FINGER|aux)")


class P4IndependentFixtures(unittest.TestCase):
    """Exact rational arithmetic, written from the manual's schematic (p. 12), independent of the C sources."""
    R_EXC, R_SENSE, VREF = Fraction(100000), Fraction(330000), Fraction(33, 10)
    # Bench table of the manual (EDA with dummy loads, V_A3 = 3.300 V), printed to 1 mV
    MANUAL = {0: "2.533", 100_000: "2.055", 220_000: "1.675", 470_000: "1.210", 1_000_000: "0.762",
              2_200_000: "0.414", 4_700_000: "0.212"}

    def node(self, r):
        return self.VREF * self.R_SENSE / (self.R_SENSE + self.R_EXC + Fraction(r))

    def inverse(self, v):
        return self.R_SENSE * (self.VREF - v) / v - self.R_EXC

    def test_manual_table_within_half_a_millivolt_and_exact_inverse(self):
        for r, printed in self.MANUAL.items():
            with self.subTest(r=r):
                v = self.node(r)
                self.assertLessEqual(abs(v - Fraction(printed)), Fraction(1, 2000))
                self.assertEqual(self.inverse(v), r)

    def test_open_short_and_current(self):
        self.assertEqual(self.node(0), Fraction(1089, 430))                 # short: highest node voltage
        self.assertEqual(self.VREF / (self.R_EXC + self.R_SENSE) * 10**6, Fraction(330, 43))   # 7.674 uA
        self.assertLess(float(self.VREF / (self.R_EXC + self.R_SENSE)), 10e-6)

    def test_superseded_placement_reading_matches_the_manual_warning(self):
        """The manual (rev P4 p. 28, Stage 5, 1 M load): 'A0 2.54 V means R3/R4 swapped (old guide order)'. The old order
        is the superseded placement EXC - 330k - node - skin - 100k - RET, whose node sits at 2.538 V; the P4 node is
        0.762 V."""
        v_old = self.VREF * (1_000_000 + self.R_EXC) / (self.R_SENSE + 1_000_000 + self.R_EXC)
        self.assertEqual(round(float(v_old), 2), 2.54)
        self.assertEqual(round(float(self.node(1_000_000)), 3), 0.762)

    def test_a0_near_2v54_is_ambiguous_on_the_p4_layout(self):
        """Correction register P4-04: with correct P4 wiring a shorted load also reads 2.533 V, so ~2.54 V alone does
        not identify the old guide order; a pure R3/R4 part swap on the P4 layout reads 0.231 V (1 M) / 0.767 V (short)."""
        self.assertEqual(round(float(self.node(0)), 3), 2.533)
        swapped = lambda r: self.VREF * self.R_EXC / (self.R_EXC + self.R_SENSE + Fraction(r))
        self.assertEqual((round(float(swapped(1_000_000)), 3), round(float(swapped(0)), 3)), (0.231, 0.767))
        self.assertLess(abs(float(self.node(0)) - 2.54), 0.01)

    def test_documented_sensitivities_and_limit_behaviour(self):
        """Independent KCL model (EXC, RET and ADC input impedance explicit) reproducing the error table, the zero
        threshold rationale and the near-limit codes of the P4 integration document, section 3 (calculated values)."""
        def node(rs, vexc=Fraction(33, 10), vret=Fraction(0), r3=self.R_EXC, r4=self.R_SENSE, rin=None):
            g1, g2 = 1 / (r3 + Fraction(rs)), 1 / r4
            g3 = Fraction(0) if rin is None else 1 / Fraction(rin)
            return (vexc * g1 + vret * g2) / (g1 + g2 + g3)
        def err(rs, vref=Fraction(33, 10), dv=Fraction(0), **k):     # firmware inverse with nominal values, %
            v = node(rs, **k) + dv
            return float((self.R_SENSE * (vref - v) / v - self.R_EXC - rs) / rs * 100)
        lsb = Fraction(4096, 1000) / 32768
        table = {  # load: (1 % worst, 10 Mohm shunt, 1 LSB, EXC 10 mV low, RET 1 mV high), doc values in %
            100_000: (3.03, 6.60, -0.032, 1.61, -0.10), 470_000: (1.44, 4.00, -0.020, 0.58, -0.10),
            1_000_000: (1.21, 3.63, -0.023, 0.44, -0.14), 4_700_000: (1.05, 3.37, -0.064, 0.33, -0.48)}
        for rs, want in table.items():
            got = (err(rs, r3=Fraction(101000), r4=Fraction(326700)), err(rs, rin=10_000_000), err(rs, dv=lsb),
                   err(rs, vexc=Fraction(329, 100)), err(rs, vret=Fraction(1, 1000)))
            for g, w in zip(got, want):
                with self.subTest(rs=rs, want=w):
                    self.assertAlmostEqual(g, w, delta=0.006 + 0.002 * abs(w))
        # 2 mV open-node offset = a ~544 Mohm leakage path = 0.0018 uS, well below the 0.05 uS contact limit
        r_leak = self.VREF * self.R_SENSE / Fraction(2, 1000) - self.R_SENSE - self.R_EXC
        self.assertAlmostEqual(float(10**6 / r_leak), 0.00184, delta=0.00001)
        self.assertGreater(0.05 / float(10**6 / r_leak), 27)
        # node codes just below the short level give > 100 uS (flagged shorted); codes 1..50 give < 0.05 uS (no contact)
        g = lambda code: 10**6 / float(self.inverse(code * lsb))
        self.assertEqual(int(self.node(0) / lsb), 20260)
        self.assertGreater(g(20000), 100.0)
        self.assertLess(g(50), 0.05)

    def test_handover_bench_reading_and_formula_orientation(self):
        """Hand-over (14 Dec 2026) REPORTED reading, nominal 1 MOhm: A0 0.770 V, A3 3.294 V, '~982 kOhm'. Reproduced
        exactly: 330k * (3.294 - 0.770) / 0.770 - 100k = 981714 2/7 Ohm (-1.83 % of nominal). The opposite orientation
        (R4 * A0 / (A3 - A0) - R3) would give 674 Ohm, so the firmware form is the one consistent with the reading.
        Arithmetic only: the reading itself is the hardware owner's, not a measurement made here."""
        a0, a3 = Fraction("0.770"), Fraction("3.294")
        r = self.R_SENSE * (a3 - a0) / a0 - self.R_EXC
        self.assertEqual(r, Fraction(981714) + Fraction(2, 7))
        self.assertEqual(round(float((r - 1_000_000) / 1_000_000 * 100), 2), -1.83)
        self.assertEqual(round(float(r / 1000)), 982)
        wrong = self.R_SENSE * a0 / (a3 - a0) - self.R_EXC
        self.assertEqual(round(float(wrong)), 674)
        # forward model at the reported supply: an exact 1 MOhm would read 0.7602 V, 9.8 mV below the reported A0
        self.assertAlmostEqual(float(a3 * self.R_SENSE / (self.R_SENSE + self.R_EXC + 1_000_000)), 0.76015, places=5)

    def test_firmware_constants_equal_the_manual_values(self):
        h = (FW / "eda_frontend.h").read_text(encoding="utf-8")
        val = lambda name: float(re.search(rf"#define {name}\s+([0-9.]+)f", h).group(1))
        self.assertEqual((val("EDA_P4_R_EXC_OHM"), val("EDA_P4_R_SENSE_OHM")), (100000.0, 330000.0))
        self.assertEqual((val("EDA_P4_REF_MIN_V"), val("EDA_P4_REF_MAX_V"), val("EDA_P4_ZERO_MAX_V")), (3.0, 3.6, 0.002))
        self.assertRegex(h, r"return r_sense_ohm \* \(v_ref - v_node\) / v_node - r_exc_ohm;")


IDENTITY_PROBE = """#include "board_config.h"
auralis_id AURALIS_BOARD_ID AURALIS_HW_REVISION AURALIS_PIN_PROFILE
#if AURALIS_ACTUATOR_ENABLED
auralis_act 1
#else
auralis_act 0
#endif
"""


@host_compiler
class P4ProfileIdentity(unittest.TestCase):
    """Profile selection and actuator enablement as compiled (board_config.h through the host preprocessor)."""
    JOBS = {"devkit": ("ARDUINO_ESP32_DEV",), "generic": ("ARDUINO_XIAO_ESP32C3",), "p4": P4, "p4_wired": WIRED,
            "p4_power": WIRED + (USB,), "p4_led": WIRED + (LED,),
            "p4_motor": WIRED + MOTOR, "p4_motor_diag": WIRED + MOTOR + ("AURALIS_DIAGNOSTIC_BUILD=1",)}

    @classmethod
    def setUpClass(cls):
        text = _host_batch(cls.JOBS, IDENTITY_PROBE, "pre")
        cls.id, cls.act = {}, {}
        for k, t in text.items():
            cls.id[k] = tuple(re.search(r'auralis_id\s+"([^"]*)"\s+"([^"]*)"\s+"([^"]*)"', t).groups())
            cls.act[k] = int(re.search(r"auralis_act\s+(\d)", t).group(1))

    def test_each_board_selects_its_own_profile(self):
        self.assertEqual(self.id["devkit"], ("esp32_devkit", "breadboard_v0.3", "breadboard_schematic_v0.3"))
        self.assertEqual(self.id["generic"], ("xiao_esp32c3", "generic", "compile_test"))
        self.assertEqual(self.id["p4"], ("xiao_esp32c3_p4_as_built", "perfboard_p4_as_built", "perfboard_p4_as_built_provisional"))
        self.assertEqual(self.id["p4_wired"],
                         ("xiao_esp32c3_p4_as_built", "perfboard_p4_as_built", "perfboard_p4_as_built_wiring_confirmed"))

    def test_only_the_confirmed_motor_enables_the_actuator(self):
        self.assertEqual({k: v for k, v in self.act.items() if v}, {"p4_motor": 1, "p4_motor_diag": 1},
                         "diagnostic builds are held LOW by the sketch; enablement itself needs the motor flag")


PIN_RULE_PROBE = """#include "board_config.h"
namespace b = auralis_board;
// damaged pads are never acceptable for any function, strapping / boot-log pins never for a driven function
static_assert(b::asb_unusable(6) && b::asb_unusable(7) && b::asb_unusable(21), "unusable set");
static_assert(!b::asb_unusable(5) && !b::asb_unusable(10) && !b::asb_unusable(2), "usable pins flagged");
static_assert(!b::asb_driven_pin_ok(6) && !b::asb_driven_pin_ok(7) && !b::asb_driven_pin_ok(21), "driven on damaged pad");
static_assert(!b::asb_driven_pin_ok(2) && !b::asb_driven_pin_ok(8) && !b::asb_driven_pin_ok(9), "driven on strapping pin");
static_assert(b::asb_driven_pin_ok(3) && b::asb_driven_pin_ok(4) && b::asb_driven_pin_ok(20), "reported driven pins");
static_assert(b::c3_strapping(2) && b::c3_strapping(8) && b::c3_strapping(9) && !b::c3_strapping(5) && !b::c3_strapping(10), "strap");
static_assert(b::unsafe_for_actuator(2) && b::unsafe_for_actuator(21) && !b::unsafe_for_actuator(20), "actuator");
static_assert(b::i2c_pins_exclusive(), "i2c");
static_assert(AURALIS_PIN_SDA == 5 && AURALIS_PIN_SCL == 10, "i2c pins");
static_assert(AURALIS_PIN_VBAT == -1 && AURALIS_PIN_EDA_EXC_F == -1 && AURALIS_PIN_EDA_RET_F == -1, "absent functions");
int main() { return 0; }
"""


@host_compiler
class AsBuiltPinRules(unittest.TestCase):
    """The compile-time pin predicates of board_config.h reject the damaged pads and the strapping pins for driven
    functions (negative cases), in the default and the every-function as-built configuration."""

    def test_predicates_reject_damaged_and_strapping_pins(self):
        rc = _host_batch({"default": P4, "every": WIRED + MOTOR + (EXC, LED),
                          "every_diag": WIRED + MOTOR + (EXC, LED, "AURALIS_DIAGNOSTIC_BUILD=1")}, PIN_RULE_PROBE, "syntax")
        self.assertEqual(rc, {"default": 0, "every": 0, "every_diag": 0})


class P4StaticSafety(unittest.TestCase):
    """Source-level invariants of the sketch that the host tests cannot execute (ESP-IDF calls)."""

    @classmethod
    def setUpClass(cls):
        cls.ino = (FW / "auralis_model_d.ino").read_text(encoding="utf-8")
        cls.board = (FW / "board_config.h").read_text(encoding="utf-8")

    def _body(self, signature):
        i = self.ino.index(signature)
        j = self.ino.index("\n}\n", i)
        return self.ino[i:j]

    def test_safe_state_init_directly_follows_the_actuator_init_in_setup(self):
        body = self._body("void setup() {")
        stmts = [ln.strip() for ln in body.splitlines()[1:] if ln.strip() and not ln.strip().startswith("//")]
        self.assertEqual(stmts[0], "alertOutputInit();")
        self.assertTrue(stmts[1].startswith("p4SafeStateInit();"), stmts[1])

    def test_safe_state_init_never_enables_a_driver_and_pulls_the_gate_down(self):
        body = self._body("static void p4SafeStateInit() {")
        self.assertNotRegex(body, r"OUTPUT|gpio_set_level|digitalWrite|pinMode|ledc_")
        motor = body[body.index("AURALIS_P4_AS_BUILT_PIN_MOTOR"):body.index("AURALIS_P4_AS_BUILT_UNUSABLE_GPIO_C")]
        self.assertIn("GPIO_PULLDOWN_ENABLE", motor)
        self.assertIn("GPIO_PULLUP_DISABLE", motor)
        self.assertIn("#if AURALIS_PIN_ALERT < 0", body)
        self.assertIn("#if AURALIS_PIN_STATUS_LED < 0", body)
        self.assertIn("#if AURALIS_P4_FAMILY", body)

    def test_gpio21_is_released_without_pulls_in_every_as_built_build(self):
        """The U0TXD driver idles HIGH after the boot log into a pad reported stuck at 0 V: released to an input with
        no pulls unconditionally (not behind a confirmation flag), and never used for anything else."""
        body = self._body("static void p4SafeStateInit() {")
        rel = body[body.index("AURALIS_P4_AS_BUILT_UNUSABLE_GPIO_C"):body.index("#if AURALIS_PIN_STATUS_LED < 0")]
        self.assertIn("GPIO_MODE_INPUT", rel)
        self.assertIn("GPIO_PULLUP_DISABLE", rel)
        self.assertIn("GPIO_PULLDOWN_DISABLE", rel)
        pre = body[:body.index("AURALIS_P4_AS_BUILT_UNUSABLE_GPIO_C")]
        self.assertEqual(pre.count("#if"), pre.count("#endif") + 1, "the release must sit only under #if AURALIS_P4_FAMILY")
        for f in ("auralis_model_d.ino", "diagnostic_firmware.h"):
            txt = (FW / f).read_text(encoding="utf-8")
            self.assertNotIn("UNUSABLE_GPIO_A", txt)
            self.assertNotIn("UNUSABLE_GPIO_B", txt)
            self.assertLessEqual(txt.count("UNUSABLE_GPIO_C"), 1, f)

    def test_i2c_pins_are_initialised_once_and_never_reconfigured(self):
        """The hand-over: a pinMode() on GPIO5 / GPIO10 after Wire.begin() left the bus reading zeros. The I2C pins are
        handed to Wire.begin() exactly once and never to any GPIO call; GPIO masks are built with pinBit() so an
        unassigned (-1) pin can never shift into the mask."""
        for f in ("auralis_model_d.ino", "diagnostic_firmware.h"):
            code = re.sub(r"//[^\n]*", "", (FW / f).read_text(encoding="utf-8"))
            with self.subTest(f):
                self.assertNotRegex(code, r"(pinMode|digitalWrite|digitalRead|gpio_config|gpio_set_level|gpio_reset_pin|"
                                          r"gpio_set_direction|gpio_set_pull_mode|analogRead\w*)\(\s*(PIN_SDA|PIN_SCL|"
                                          r"AURALIS_PIN_SDA|AURALIS_PIN_SCL|AURALIS_P4_AS_BUILT_PIN_SDA|AURALIS_P4_AS_BUILT_PIN_SCL|5|10)\b")
                self.assertNotRegex(code, r"1ULL\s*<<\s*AURALIS_PIN_(SDA|SCL|EDA_\w+)")
        ino = (FW / "auralis_model_d.ino").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"Wire\.begin\(([^)]*)\)", re.sub(r"//[^\n]*", "", ino)), ["PIN_SDA, PIN_SCL"])
        self.assertIn("const int PIN_SDA = AURALIS_PIN_SDA, PIN_SCL = AURALIS_PIN_SCL;", ino)
        self.assertRegex(ino, r"pinBit\(AURALIS_PIN_EDA_EXC_F\) \|\s*pinBit\(AURALIS_PIN_EDA_RET_F\)")

    def test_gpio2_is_never_a_battery_adc_input(self):
        """Every ADC call names AURALIS_PIN_VBAT inside '#if AURALIS_PIN_VBAT >= 0' (compiled out on the as-built board,
        where VBAT is -1 by a static assertion); no ADC call names the LED pin or GPIO2."""
        ino = (FW / "auralis_model_d.ino").read_text(encoding="utf-8")
        lines = ino.splitlines()
        depth_ok = []
        for i, ln in enumerate(lines):
            if re.search(r"analog\w*\(", ln) and not ln.strip().startswith("//"):
                self.assertIn("AURALIS_PIN_VBAT", ln)
                opened = [l for l in lines[:i] if l.startswith("#if AURALIS_PIN_VBAT >= 0")]
                depth_ok.append(bool(opened))
        self.assertTrue(depth_ok and all(depth_ok))
        self.assertNotRegex(ino, r"analog\w*\(\s*(2|AURALIS_PIN_STATUS_LED|AURALIS_P4_AS_BUILT_PIN_LED)\b")
        self.assertRegex(self.board, r"#define AURALIS_PIN_VBAT\s+\(-1\)\s+// not fitted")

    def test_status_led_polarity_comes_from_the_board_profile(self):
        ino = (FW / "auralis_model_d.ino").read_text(encoding="utf-8")
        writes = [ln for ln in ino.splitlines() if "digitalWrite(AURALIS_PIN_STATUS_LED" in ln]
        self.assertEqual(len(writes), 2, writes)
        self.assertTrue(all("AURALIS_STATUS_LED_ACTIVE_HIGH" in w for w in writes), writes)
        self.assertIn("digitalWrite(AURALIS_PIN_STATUS_LED, AURALIS_STATUS_LED_ACTIVE_HIGH ? LOW : HIGH)", ino)   # off at init

    def test_battery_capability_and_values_are_never_fabricated(self):
        """DEVICE_INFO advertises battery_voltage only with power sensing AND a fitted divider; the status and BLE
        records take battery_mv / battery_state from one helper each, which report -1 and 'not_fitted' without one."""
        ino = (FW / "auralis_model_d.ino").read_text(encoding="utf-8")
        self.assertIn("(AURALIS_P4_POWER_SENSE && !AURALIS_BATTERY_SENSE_NOT_FITTED) ? (uint32_t)BLP_CAP_BATTERY_VOLTAGE : 0u", ino)
        self.assertEqual(len(re.findall(r"BLP_CAP_BATTERY_VOLTAGE", ino)), 1)
        mv = self._body("[[maybe_unused]] static long batteryMvReport() {")
        self.assertIn("!AURALIS_BATTERY_SENSE_NOT_FITTED && AURALIS_P4_POWER_SENSE && PWR.batt_have", mv)
        self.assertIn(": -1;", mv)
        st = self._body("[[maybe_unused]] static const char *batteryStateName() {")
        self.assertIn('AURALIS_BATTERY_SENSE_NOT_FITTED ? "not_fitted"', st)
        self.assertNotRegex(ino, r"batt_filtered_mv(?![^\n]*batteryMvReport)[^\n]*(Serial|snprintf|printf)")
        self.assertIn("pc.battery_fitted = AURALIS_BATTERY_SENSE_NOT_FITTED ? 0u : 1u;", ino)

    def test_finger_pins_are_never_given_to_the_excitation_module(self):
        self.assertIn("edx_pins f = { -1, -1 };", self.ino)
        self.assertNotRegex(self.ino, r"edx_select\([^;]*EDX_FINGER")

    def test_p4_uses_the_series_sense_conversion(self):
        self.assertRegex(self.ino, r"#if AURALIS_EDA_SWITCHED\s+eda_fe_p4_config\(&edaCfg\);")
        self.assertIn("eda_series_zero_acceptable(vOpen)", self.ino)
        self.assertNotIn("eda_switched_skin_us", self.ino)
        self.assertNotIn("r_lower_ohm", self.ino)

    def test_zero_step_retries_are_bounded_and_release_the_excitation(self):
        """A repeatedly rejected P4 zero step must not keep the electrodes excited forever: after ZERO_MAX_REJECTS
        rejections the excitation is idled and withheld until an explicit 'z' (the only place that clears the hold)."""
        self.assertRegex(self.ino, r"const uint8_t ZERO_MAX_REJECTS = 3;")
        permit = self.ino[self.ino.index("EXC.permitted = (uint8_t)("):]
        permit = permit[:permit.index(";")]
        self.assertIn("!zeroHeld", permit)
        self.assertIn("if (++zeroRejects >= ZERO_MAX_REJECTS) {", self.ino, "rejections must be counted and bounded")
        hold = self.ino[self.ino.index("if (++zeroRejects >= ZERO_MAX_REJECTS) {"):]
        hold = hold[:hold.index("return;")]
        self.assertIn("zeroHeld = true;", hold)
        self.assertRegex(hold, r"edx_idle\(&EXC, now\)")
        self.assertIn("if (zeroHeld) return;", self.ino)
        self.assertIn("zeroRejects = 0;\n    edaCfg.node_offset_v = (float)vOpen;", self.ino)
        callers = [m.start() for m in re.finditer(r"\bclearZeroHold\(\);", self.ino)]
        self.assertEqual(len(callers), 1)
        self.assertGreater(callers[0], self.ino.index("if (c == 'z') {"))
        self.assertLess(callers[0], self.ino.index("if (c == 'd')"))

    def test_no_motor_behaviour_from_the_manual_sketches(self):
        """The manual's stage sketches buzz at boot, on low battery and on USB; production commands the actuator only
        through the alert manager: every call of setAlertOutput in the sketch passes am_service()."""
        calls = [m.group(1) for m in re.finditer(r"\bsetAlertOutput\((.*)\);", self.ino)]
        self.assertEqual(calls, ["am_service(&AM, &c, nowMs) != 0"])
        self.assertNotRegex(self.ino, r"(?i)buzz")


@host_compiler
class MotionSensorHostGroups(unittest.TestCase):
    """motion_sensor.h (MPU6500 / MPU6050) against a simulated register-level device (test/motion_tests.c):
    identity classification, device-specific configuration with read-back, fault injection and bounded recovery."""
    # exact number of CHECK statements per group (a smaller count means checks were silently skipped)
    MIN_CHECKS = {"identity": 9, "configure": 23, "faults": 22, "pipeline": 3}

    @classmethod
    def setUpClass(cls):
        cls.exe = EB.compile_c(FW / "test" / "motion_tests.c", "motion_tests")

    def _group(self, g):
        r = EB.run_groups(self.exe, g)
        self.assertFalse(r["fail"], "\n".join(f"{n}: {d}" for n, d in r["fail"]))
        self.assertEqual(r["returncode"], 0, r["stdout"][-2000:] + r["stderr"])
        self.assertEqual(len(r["pass"]), self.MIN_CHECKS[g], f"{len(r['pass'])} checks ran in group {g}")
        return r

    def test_only_mpu6500_and_mpu6050_are_accepted(self):
        self._group("identity")

    def test_device_specific_configuration_is_verified(self):
        self._group("configure")

    def test_fault_injection_and_bounded_recovery(self):
        r = self._group("faults")
        frozen = next(i for i in r["info"] if i.startswith("frozen output"))
        self.assertLessEqual(int(re.search(r"after (\d+) further", frozen).group(1)), 49, frozen)

    def test_only_validated_samples_reach_the_pipeline(self):
        self._group("pipeline")


class MotionStaticSafety(unittest.TestCase):
    """The sketch reaches the motion sensor only through motion_sensor.h; motion stays a calibration check only."""

    @classmethod
    def setUpClass(cls):
        cls.ino = (FW / "auralis_model_d.ino").read_text(encoding="utf-8")
        cls.diag = (FW / "diagnostic_firmware.h").read_text(encoding="utf-8")
        cls.drv = (FW / "motion_sensor.h").read_text(encoding="utf-8")

    def test_no_direct_register_access_outside_the_driver(self):
        for name, src in (("sketch", self.ino), ("diagnostics", self.diag)):
            with self.subTest(name):
                self.assertNotIn("MPU_ADDR", src)
                writes = re.findall(r"regWrite8\(\s*MS_I2C_ADDR\s*,\s*([^,]+),", src)
                self.assertEqual(writes, ["reg"] if name == "sketch" else [], writes)   # only the HAL adapter
                reads = re.findall(r"regRead\(\s*MS_I2C_ADDR\s*,\s*([^,]+),", src)
                # the HAL adapter forwards the driver's register; the diagnostics read only WHO_AM_I for the report
                self.assertTrue(all(r.strip() in ("reg", "MS_REG_WHO_AM_I") for r in reads), reads)
        self.assertIn("static int motRead(void *, uint8_t reg, uint8_t *b, uint8_t n) { return regRead(MS_I2C_ADDR, reg, b, n); }", self.ino)

    def test_samples_reach_the_pipeline_only_after_validation(self):
        pushes = re.findall(r"^.*ip_push_motion\(.*$", self.ino, re.M)
        self.assertEqual(len(pushes), 1, pushes)
        self.assertIn("if (ms_sample(&MOT, nowMs, &g)) ip_push_motion(&IP, g);", pushes[0])
        self.assertIn("if (mpuOk) motionService(now);", self.ino)

    def test_boot_init_accepts_only_a_verified_supported_device(self):
        body = self.ino[self.ino.index("bool mpuInit() {"):]
        body = body[:body.index("\n}\n")]
        self.assertIn("if (!ms_begin(&MOT, &MOT_HAL, t0))", body)
        self.assertIn("if (!ms_ready(&MOT))", body)
        self.assertNotRegex(body, r"\bid\s*!=\s*0x68|id == 0 \|\| id == 0xFF")

    def test_driver_constants_follow_the_register_maps(self):
        val = lambda n: int(re.search(rf"#define {n}\s+(0x[0-9A-Fa-f]+|\d+)", self.drv).group(1), 0)
        self.assertEqual((val("MS_WHO_MPU6500"), val("MS_WHO_MPU6050"), val("MS_I2C_ADDR")), (0x70, 0x68, 0x68))
        self.assertEqual((val("MS_REG_WHO_AM_I"), val("MS_REG_PWR_MGMT_1"), val("MS_REG_CONFIG"), val("MS_REG_ACCEL_CONFIG"),
                          val("MS_REG_ACCEL_CONFIG2"), val("MS_REG_ACCEL_XOUT_H")), (0x75, 0x6B, 0x1A, 0x1C, 0x1D, 0x3B))
        self.assertEqual((val("MS_ACCEL_VALUE") >> 3 & 3, val("MS_CONFIG_VALUE"), val("MS_ACCEL2_VALUE")), (1, 4, 4))  # +-4 g
        self.assertIn("#define MS_LSB_PER_G           8192.0f", self.drv)
        code = re.sub(r"/\*.*?\*/|//[^\n]*", "", self.drv, flags=re.S)
        self.assertNotRegex(code, r"delay\(|millis\(|Wire|Serial")      # non-blocking, host-portable

    def test_motion_is_not_a_model_feature(self):
        spec = (ROOT / "models" / "feature_spec.json").read_text(encoding="utf-8")
        for f in ("inference_pipeline.h", "auralis_features.h", "stress_lr_D_w30.h"):
            self.assertNotIn("motion_sensor", (FW / f).read_text(encoding="utf-8"), f)
        self.assertNotIn("mpu6050", spec.lower())


class P4UsbDetectDivider(unittest.TestCase):
    """USB_DET divider of the P4 manual (p. 10 / p. 29: R10 200k top, R11 330k bottom, 5 %) against the ESP32-C3
    datasheet v2.5 IO limits: Table 5-4 (3.3 V, 25 C) VIH 0.75 VDD ... VDD + 0.3 V, VIL -0.3 ... 0.25 VDD,
    I_IH / I_IL <= 50 nA, internal pulls ~45 kOhm typical only; Table 5-2 VDD 3.0 ... 3.6 V. The 3.6 V of Table 5-1 is
    the rating of the POWER pins, not of an IO pin; the datasheet gives no IO absolute maximum and no injection-current
    limit. Exact fractions; a design check of the documented values, not a measurement and not proof of safety."""
    R10, R11, TOL = Fraction(200_000), Fraction(330_000), Fraction(5, 100)
    VDD = Fraction(33, 10)
    VDD_RANGE = (Fraction(3), Fraction(33, 10), Fraction(36, 10))     # Table 5-2 min / typ / max
    I_LEAK = Fraction(50, 10**9)
    VBUS_MAX = Fraction(525, 100)

    def k_low(self):    # weakest divider ratio: R10 +5 %, R11 -5 %
        return self.R11 * (1 - self.TOL) / (self.R10 * (1 + self.TOL) + self.R11 * (1 - self.TOL))

    def k_high(self):   # strongest divider ratio: R10 -5 %, R11 +5 %
        return self.R11 * (1 + self.TOL) / (self.R10 * (1 - self.TOL) + self.R11 * (1 + self.TOL))

    def rth_max(self):
        a, b = self.R10 * (1 + self.TOL), self.R11 * (1 + self.TOL)
        return a * b / (a + b)

    def v(self, vbus, r10=None, r11=None):
        r10, r11 = r10 or self.R10, r11 or self.R11
        return Fraction(vbus) * r11 / (r10 + r11)

    def test_nominal_level_matches_the_manual(self):
        self.assertEqual(round(float(self.v(5)), 2), 3.11)      # manual: ~3.11 V on USB
        self.assertEqual(round(float(self.v(Fraction(440, 100))), 3), 2.740)   # VBUS 4.40 V, nominal resistors
        worst = self.v(Fraction(440, 100), self.R10 * (1 + self.TOL), self.R11 * (1 - self.TOL))
        self.assertEqual(round(float(worst), 3), 2.635)                         # VBUS 4.40 V, worst tolerance
        self.assertEqual(self.v(0), 0)                          # battery only: 0 V

    def test_worst_case_high_against_vih_max_over_the_vdd_range(self):
        """The IO ceiling is VIH max = VDD + 0.3 V, so the margin depends on the rail, not on a fixed 3.6 V. At the
        recommended minimum VDD 3.0 V the worst-case level EXCEEDS it (register P4-01): not proven safe."""
        hi = self.VBUS_MAX * self.k_high()
        self.assertAlmostEqual(float(hi), 3.391, places=3)
        self.assertLess(hi, self.VDD + Fraction(3, 10))                         # VDD 3.3 V: 0.209 V below
        self.assertAlmostEqual(float(self.VDD + Fraction(3, 10) - hi), 0.209, places=3)
        self.assertLess(hi, self.VDD_RANGE[2] + Fraction(3, 10))                # VDD 3.6 V: below
        self.assertGreater(hi, self.VDD_RANGE[0] + Fraction(3, 10))             # VDD 3.0 V: 0.091 V ABOVE
        self.assertAlmostEqual(float(hi - self.VDD_RANGE[0] - Fraction(3, 10)), 0.091, places=3)
        self.assertAlmostEqual(float(hi - Fraction(3, 10)), 3.091, places=3)    # VDD below which it is exceeded

    def test_partial_power_injection_is_bounded_not_qualified(self):
        """VBUS present while VDD is still ramping or collapsed: the pin can be above VDD + 0.3 V. The current that can
        then flow into the pin's protection structure is limited by R10 alone (the R11 path only reduces it); the
        datasheet gives no injection limit, so this is a bound, not a qualification."""
        bound = self.VBUS_MAX / (self.R10 * (1 - self.TOL))
        self.assertAlmostEqual(float(bound) * 1e6, 27.63, places=2)            # <= 27.6 uA at VDD = 0 V
        at_vdd_3 = (self.VBUS_MAX * self.k_high() - (self.VDD_RANGE[0] + Fraction(3, 10))) / (
            self.R10 * (1 - self.TOL) * self.R11 * (1 + self.TOL) / (self.R10 * (1 - self.TOL) + self.R11 * (1 + self.TOL)))
        self.assertLess(float(at_vdd_3) * 1e6, 0.8)                            # < 0.8 uA beyond VIH max at VDD 3.0 V

    def test_worst_case_low_is_a_valid_high(self):
        lo = self.v(Fraction(475, 100), self.R10 * (1 + self.TOL), self.R11 * (1 - self.TOL))
        self.assertAlmostEqual(float(lo), 2.845, places=3)
        self.assertGreater(lo, Fraction(3, 4) * self.VDD)        # VIH 2.475 V: 0.37 V margin
        self.assertGreater(lo, Fraction(3, 4) * Fraction(36, 10))   # still high at the highest VDD (2.70 V)
        k = self.k_low()
        self.assertAlmostEqual(float(Fraction(3, 4) * self.VDD / k), 4.13, places=2)   # VDD 3.3 V, no leakage

    def test_guaranteed_high_vbus_limit_depends_on_vdd_and_leakage(self):
        """Lowest VBUS that still guarantees HIGH, with worst-case resistors and 50 nA input leakage (which lowers the
        node by up to I_IL * Rth): 3.77 / 4.14 / 4.52 V at VDD 3.0 / 3.3 / 3.6 V. VBUS 4.40 V is guaranteed only up to
        VDD ~3.5 V; the USB minimum 4.75 V is guaranteed over the whole range."""
        drop = self.I_LEAK * self.rth_max()
        self.assertAlmostEqual(float(drop) * 1000, 6.5, places=1)
        limits = [(Fraction(3, 4) * vdd + drop) / self.k_low() for vdd in self.VDD_RANGE]
        self.assertEqual([round(float(x), 2) for x in limits], [3.77, 4.14, 4.52])
        at = lambda vbus: vbus * self.k_low() - drop
        self.assertGreater(at(Fraction(475, 100)), Fraction(3, 4) * self.VDD_RANGE[2])   # 4.75 V: HIGH at any VDD
        self.assertGreater(at(Fraction(440, 100)), Fraction(3, 4) * self.VDD_RANGE[1])   # 4.40 V: HIGH at VDD 3.3 V
        self.assertLess(at(Fraction(440, 100)), Fraction(3, 4) * self.VDD_RANGE[2])      # ... not at VDD 3.6 V

    def test_battery_only_low_needs_a_near_zero_vbus_node(self):
        """No USB: GPIO8 is LOW only if the VBUS node really is near 0 V. Leakage alone moves the pin by < 7 mV; a
        VBUS node held up by back-feed above 1.16 V (strongest ratio, VDD 3.0 V) could leave the input undefined,
        so the battery-only level is a physical check (P4-P1), not a design guarantee."""
        self.assertLess(self.I_LEAK * self.rth_max(), Fraction(1, 4) * self.VDD_RANGE[0])
        self.assertAlmostEqual(float(Fraction(1, 4) * self.VDD_RANGE[0] / self.k_high()), 1.161, places=3)

    def test_source_impedance_leakage_and_pulls(self):
        rth = self.R10 * self.R11 / (self.R10 + self.R11)
        self.assertAlmostEqual(float(rth), 124_528.3, places=0)
        self.assertLess(float(Fraction(50, 10**9) * rth), 0.007)        # 50 nA leakage: < 7 mV error
        # an internal ~45k pull-down would drag the node to ~0.826 V with USB present: far below VIH (USB can no longer
        # be guaranteed "present") and at the VIL limit (0.825 V), i.e. it may read as a false "absent"
        rpd = Fraction(45_000)
        r_low = self.R11 * rpd / (self.R11 + rpd)
        v_pd = Fraction(5) * r_low / (self.R10 + r_low)
        self.assertLess(v_pd, Fraction(3, 4) * self.VDD)
        self.assertAlmostEqual(float(v_pd), 0.826, places=3)
        self.assertLess(abs(v_pd - Fraction(1, 4) * self.VDD), Fraction(2, 1000))
        # an internal ~45k pull-up with USB absent: ~2.42 V, below VIH, i.e. never a guaranteed false "present"
        v_pu = self.VDD * (self.R10 * self.R11 / (self.R10 + self.R11)) / (Fraction(45_000) + self.R10 * self.R11 / (self.R10 + self.R11))
        self.assertLess(v_pu, Fraction(3, 4) * self.VDD)
        self.assertAlmostEqual(float(v_pu), 2.424, places=3)

    def test_swapped_divider_is_undefined_and_detectable(self):
        """R10 / R11 swapped (manual p. 29: 'would read ~1.9 V'): the USB-present level falls between VIL and VIH, so the
        Stage 6 voltage check is the only protection; it is listed in the validation guide (P4-P1) and register P4-01."""
        v = self.v(5, self.R11, self.R10)
        self.assertAlmostEqual(float(v), 1.887, places=3)
        self.assertGreater(v, Fraction(1, 4) * self.VDD)
        self.assertLess(v, Fraction(3, 4) * self.VDD)

    def test_firmware_never_enables_a_pull_on_usb_det(self):
        ino = (FW / "auralis_model_d.ino").read_text(encoding="utf-8")
        uses = [ln for ln in ino.splitlines() if "AURALIS_PIN_USB_DET" in ln and "#if" not in ln]
        self.assertTrue(any("pinMode(AURALIS_PIN_USB_DET, INPUT);" in u for u in uses), uses)
        self.assertFalse(any(re.search(r"PULL|INPUT_PULL|gpio_set_pull|gpio_pull", u) for u in uses), uses)
        self.assertNotRegex(ino, r"1ULL\s*<<\s*AURALIS_PIN_USB_DET")       # never in a gpio_config mask
        self.assertNotRegex(ino, r"(digitalWrite|gpio_set_level|ledcAttach)\(\s*AURALIS_PIN_USB_DET")
        board = (FW / "board_config.h").read_text(encoding="utf-8")
        pin_line = next(ln for ln in board.splitlines() if ln.startswith("#define AURALIS_P4_AS_BUILT_PIN_USB_DET"))
        self.assertIn("5V -- R10 200k -- GPIO8 -- R11 330k -- GND", pin_line)
        self.assertNotIn("68k", pin_line)

    def test_usb_level_handling_is_unchanged(self):
        """The divider change alters only the voltage: the logic level reaches ps_note_usb() as before, and a present
        level inhibits immediately while absence needs the debounce (power_safety.h)."""
        ino = (FW / "auralis_model_d.ino").read_text(encoding="utf-8")
        self.assertIn("ps_note_usb(&PWR, digitalRead(AURALIS_PIN_USB_DET) ? 1 : 0, usbHostSeen(), ms);", ino)
        ps = (FW / "power_safety.h").read_text(encoding="utf-8")
        self.assertIn("c->usb_absent_ms = 2000u;", ps)


if __name__ == "__main__":
    unittest.main()
