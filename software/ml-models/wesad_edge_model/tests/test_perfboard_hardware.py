"""
Tests for the provisional Rev C perfboard hardware integration (XIAO ESP32-C3; pin map of 2026-12-07, UNCONFIRMED):
switched wrist EDA excitation, Rev C conductance conversion, acquisition timing budget, USB / battery power interlock,
PWM motor backend, status LED, event button, compile-time board guards and the device-status hardware object.

    PerfboardHostGroups   host-compiled C checks (test/perfboard_tests.c) on production headers with a simulated GPIO
                          and SYNTHETIC signals: excitation invariants after every GPIO operation, known-resistor
                          recovery, timing model, interlock, LED / button, two-topology pipeline replay
    RevCActuatorGlue      the sketch's actuator glue (PWM backend) under the Rev C board_config.h
    BoardConfigGuards     board_config.h accepts the safe flag combinations and rejects every unsafe one at compile time
    HardwareProbe         firmware_build.py reads the effective Rev C configuration from the header
    RevCDeviceStatus      device-status records with the hardware object from a live host session pass the contract;
                          corrupted records are refused
    RevCNameTables        C name tables == schema enums; the validator's permission mask == alert_manager.h

Synthetic and compile-time checks only. Nothing here is evidence about the assembled board, its wiring, electrical
behaviour, skin or physiology; physical results stay NOT RUN until hardware execution.
"""

import copy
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

REVC = ("ARDUINO_XIAO_ESP32C3", "AURALIS_HW_REVC=1")
WIRED = REVC + ("AURALIS_REVC_WIRING_CONFIRMED=1",)
MOTOR = ("AURALIS_REVC_POWER_SENSE_CONFIRMED=1", "AURALIS_REVC_MOTOR_CONFIRMED=1",
         "AURALIS_REVC_MOTOR_PWM_HZ=1000", "AURALIS_REVC_MOTOR_DUTY_PERMILLE=650")   # compile-only values, not approved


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
    MIN_CHECKS = {"excitation": 24, "conversion": 20, "schedule": 7, "power": 20, "io": 15, "pipeline": 4}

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

    def test_rev_c_conversion_and_reported_equation(self):
        r = self._group("conversion")
        self.assertTrue(any("ratio inverted" in i for i in r["info"]), r["info"])

    def test_timing_budget_keeps_wrist_frames_valid(self):
        r = self._group("schedule")
        worst = next(i for i in r["info"] if i.startswith("timing model, wrist only, worst-case"))
        self.assertGreaterEqual(int(re.search(r"steady (\d+)", worst).group(1)), 19, worst)

    def test_power_interlock_and_battery_hysteresis(self):
        self._group("power")

    def test_status_led_and_event_button(self):
        self._group("io")

    def test_two_topology_replay_gives_the_same_decisions(self):
        r = self._group("pipeline")
        agree = next(i for i in r["info"] if i.startswith("decisions agree"))
        a, b = map(int, re.search(r"(\d+)/(\d+)", agree).groups())
        self.assertEqual(a, b, agree)
        self.assertGreater(b, 50, agree)


@host_compiler
class RevCActuatorGlue(unittest.TestCase):
    """The sketch's actuator glue with the PWM backend (GPIO-matrix routing, LEDC duty) under the Rev C header."""

    PWM = {"pwm_init": 4, "pwm_timer_config_fail": 3, "pwm_channel_config_fail": 3, "pwm_duty_fail": 3}
    HELD = {"revc_default": REVC + ("AURALIS_DIAGNOSTIC_BUILD=0",),
            "revc_diagnostic": REVC + ("AURALIS_DIAGNOSTIC_BUILD=1",),
            "revc_wired_no_motor": WIRED + ("AURALIS_DIAGNOSTIC_BUILD=0", "AURALIS_REVC_POWER_SENSE_CONFIRMED=1"),
            "revc_motor_diagnostic": WIRED + MOTOR + ("AURALIS_DIAGNOSTIC_BUILD=1",)}

    def _run(self, exe, scenario, n):
        r = EB.run_groups(exe, scenario)
        self.assertFalse(r["fail"], chr(10).join(f"{k}: {d}" for k, d in r["fail"]))
        self.assertEqual((r["returncode"], len(r["pass"])), (0, n), r["stdout"] + r["stderr"])

    def test_confirmed_motor_build_fails_closed(self):
        exe = EB.build_actuator_glue("glue_revc_pwm", WIRED + MOTOR + ("AURALIS_DIAGNOSTIC_BUILD=0",))
        for scenario, n in {**reliability_tests.ActuatorGlue.NORMAL, **self.PWM}.items():
            with self.subTest(scenario):
                self._run(exe, scenario, n)

    def test_unconfirmed_and_diagnostic_builds_never_drive_the_pin(self):
        for name, defines in self.HELD.items():
            with self.subTest(name):
                self._run(EB.build_actuator_glue(f"glue_{name}", defines), "held", 3)


@host_compiler
class BoardConfigGuards(unittest.TestCase):
    """Every unsafe combination of the Rev C confirmation flags is a compile error; the safe ones compile."""

    ACCEPT = {
        "devkit_default": ("ARDUINO_ESP32_DEV",),
        "xiao_generic_default": ("ARDUINO_XIAO_ESP32C3",),
        "revc_default": REVC,
        "revc_default_diagnostic": REVC + ("AURALIS_DIAGNOSTIC_BUILD=1",),
        "revc_wired": WIRED,
        "revc_power": WIRED + ("AURALIS_REVC_POWER_SENSE_CONFIRMED=1",),
        "revc_excitation": WIRED + ("AURALIS_REVC_POWER_SENSE_CONFIRMED=1", "AURALIS_REVC_EDA_EXCITATION_CONFIRMED=1"),
        "revc_finger": WIRED + ("AURALIS_REVC_POWER_SENSE_CONFIRMED=1", "AURALIS_REVC_EDA_EXCITATION_CONFIRMED=1",
                                "AURALIS_REVC_FINGER_EDA_CONFIRMED=1"),
        "revc_led": WIRED + ("AURALIS_REVC_STATUS_LED_CONFIRMED=1",),
        "revc_motor": WIRED + MOTOR,
        "revc_bench_diagnostic": WIRED + ("AURALIS_DIAGNOSTIC_BUILD=1", "AURALIS_REVC_EDA_EXCITATION_CONFIRMED=1",
                                          "AURALIS_REVC_BENCH_EXCITATION=1"),
    }
    REJECT = {
        "revc_on_devkit": ("ARDUINO_ESP32_DEV", "AURALIS_HW_REVC=1"),
        "revc_flag_without_profile": ("ARDUINO_XIAO_ESP32C3", "AURALIS_REVC_WIRING_CONFIRMED=1"),
        "generic_xiao_flag_with_revc": REVC + ("AURALIS_XIAO_WIRING_CONFIRMED=1",),
        "power_without_wiring": REVC + ("AURALIS_REVC_POWER_SENSE_CONFIRMED=1",),
        "led_without_wiring": REVC + ("AURALIS_REVC_STATUS_LED_CONFIRMED=1",),
        "excitation_without_power_or_bench": WIRED + ("AURALIS_REVC_EDA_EXCITATION_CONFIRMED=1",),
        "finger_without_excitation": WIRED + ("AURALIS_REVC_POWER_SENSE_CONFIRMED=1", "AURALIS_REVC_FINGER_EDA_CONFIRMED=1"),
        "bench_in_normal_build": WIRED + ("AURALIS_REVC_EDA_EXCITATION_CONFIRMED=1", "AURALIS_REVC_BENCH_EXCITATION=1"),
        "bench_without_excitation": WIRED + ("AURALIS_DIAGNOSTIC_BUILD=1", "AURALIS_REVC_BENCH_EXCITATION=1"),
        "motor_without_power_sense": WIRED + ("AURALIS_REVC_MOTOR_CONFIRMED=1", "AURALIS_REVC_MOTOR_PWM_HZ=1000",
                                              "AURALIS_REVC_MOTOR_DUTY_PERMILLE=650"),
        "motor_without_frequency": WIRED + ("AURALIS_REVC_POWER_SENSE_CONFIRMED=1", "AURALIS_REVC_MOTOR_CONFIRMED=1",
                                            "AURALIS_REVC_MOTOR_DUTY_PERMILLE=650"),
        "motor_without_duty": WIRED + ("AURALIS_REVC_POWER_SENSE_CONFIRMED=1", "AURALIS_REVC_MOTOR_CONFIRMED=1",
                                       "AURALIS_REVC_MOTOR_PWM_HZ=1000"),
        "motor_frequency_too_low": WIRED + MOTOR[:2] + ("AURALIS_REVC_MOTOR_PWM_HZ=50", "AURALIS_REVC_MOTOR_DUTY_PERMILLE=650"),
        "motor_frequency_too_high": WIRED + MOTOR[:2] + ("AURALIS_REVC_MOTOR_PWM_HZ=50000", "AURALIS_REVC_MOTOR_DUTY_PERMILLE=650"),
        "motor_duty_above_full": WIRED + MOTOR[:2] + ("AURALIS_REVC_MOTOR_PWM_HZ=1000", "AURALIS_REVC_MOTOR_DUTY_PERMILLE=1001"),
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
        jobs = {"devkit": ("ARDUINO_ESP32_DEV",), "revc_default": REVC, "revc_motor": WIRED + MOTOR,
                "revc_bench": WIRED + ("AURALIS_DIAGNOSTIC_BUILD=1", "AURALIS_REVC_EDA_EXCITATION_CONFIRMED=1",
                                       "AURALIS_REVC_BENCH_EXCITATION=1")}
        text = _host_batch(jobs, cls.B.HARDWARE_PROBE, "pre")
        cls.p = {k: cls.B.parse_hardware_probe(v) for k, v in text.items()}

    def test_default_rev_c_profile_drives_nothing(self):
        p = self.p["revc_default"]
        self.assertTrue(p["rev_c_profile"])
        self.assertEqual((p["hw_revision"], p["eda_topology"], p["actuator_backend"]), ("rev_c", "switched", "none"))
        self.assertTrue(all(v is None for v in p["effective_pins"].values()), p["effective_pins"])
        self.assertFalse(any(p["permissions"].values()), p["permissions"])
        self.assertIsNone(p["motor_pwm"])
        self.assertIn("not performed", p["physical_verification"])

    def test_confirmed_motor_reports_pwm_values_as_entered_not_measured(self):
        p = self.p["revc_motor"]
        self.assertEqual(p["actuator_backend"], "pwm")
        self.assertEqual(p["effective_pins"]["alert"], 20)
        self.assertEqual((p["motor_pwm"]["frequency_hz"], p["motor_pwm"]["duty_permille"]), (1000, 650))
        self.assertIn("not measured", p["motor_pwm"]["status"])
        self.assertFalse(p["permissions"]["eda_excitation"])

    def test_bench_and_devkit(self):
        self.assertTrue(self.p["revc_bench"]["permissions"]["bench_only_excitation"])
        self.assertEqual(self.p["revc_bench"]["effective_pins"]["eda_exc_w"], 3)
        d = self.p["devkit"]
        self.assertEqual((d["rev_c_profile"], d["eda_topology"], d["hw_revision"]), (False, "fixed_divider", "breadboard_v0.3"))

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
            self.B.parse_hardware_probe("auralis_hw hw_revc 1\n")

    def test_rev_c_board_and_define_validation(self):
        B = self.B
        self.assertEqual(B.board_defines("xiao_esp32c3_revc"), ["AURALIS_HW_REVC=1"])
        self.assertEqual(B.board_defines("xiao_esp32c3"), [])
        self.assertIn("-DAURALIS_HW_REVC=1", B.build_defines("normal", "0" * 8, B.board_defines("xiao_esp32c3_revc")))
        for bad in ("AURALIS_DIAGNOSTIC_BUILD=0", "AURALIS_SOURCE_DIGEST=1", "X=1; rm", "AURALIS_X=abc"):
            with self.subTest(bad), self.assertRaises(ValueError):
                B.build_defines("normal", "0" * 8, [bad])


@host_compiler
class RevCDeviceStatus(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from src import device_status_fixtures as G
        cls.T = _load("telemetry_contract")
        cls.schema = cls.T.load_status_schema()
        recs, cls.out = G.host_records(G.build_host(), "status-revc")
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


class RevCNameTables(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
