"""
Tests for the XIAO ESP32-C3 perfboard P1 integration (P1 perfboard assembly manual rev P1, 11 Dec 2026; the assembled
board is NOT confirmed): switched wrist EDA excitation, the series-sense conductance conversion
(EXC - 100k - skin - node - 330k - RET), acquisition timing budget, USB / battery power interlock, PWM motor backend,
status LED, event button, compile-time board guards (including the refusal of the retired provisional profile), the
P1 safe-state initialisation and the device-status hardware object.

    PerfboardHostGroups   host-compiled C checks (test/perfboard_tests.c) on production headers with a simulated GPIO
                          and SYNTHETIC signals: excitation invariants after every GPIO operation, known-resistor
                          recovery, timing model, interlock, LED / button, two-topology pipeline replay
    P1ActuatorGlue      the sketch's actuator glue (PWM backend) under the P1 board_config.h
    BoardConfigGuards     board_config.h accepts the safe flag combinations and rejects every unsafe one at compile time
    HardwareProbe         firmware_build.py reads the effective P1 configuration from the header
    P1DeviceStatus      device-status records with the hardware object from a live host session pass the contract;
                          corrupted records are refused
    P1NameTables        C name tables == schema enums; the validator's permission mask == alert_manager.h
    P1IndependentFixtures exact-fraction (Python) derivation of the P1 network vs the manual's bench table and the
                          firmware constants; independent of the C model
    P1ProfileIdentity     board id / hardware revision / pin profile and actuator enablement per define set
    P1StaticSafety        source checks: safe-state order in setup(), motor-gate pull-down, finger pins never excited,
                          series-sense configuration on P1, retired profile not built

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

P1 = ("ARDUINO_XIAO_ESP32C3", "AURALIS_HW_P1=1")
WIRED = P1 + ("AURALIS_P1_WIRING_CONFIRMED=1",)
MOTOR = ("AURALIS_P1_POWER_SENSE_CONFIRMED=1", "AURALIS_P1_MOTOR_CONFIRMED=1",
         "AURALIS_P1_MOTOR_PWM_HZ=1000", "AURALIS_P1_MOTOR_DUTY_PERMILLE=650")   # compile-only values, not approved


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
    MIN_CHECKS = {"excitation": 25, "conversion": 35, "schedule": 7, "power": 20, "io": 15, "pipeline": 4}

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

    def test_p1_series_sense_conversion_and_superseded_equation(self):
        r = self._group("conversion")
        self.assertTrue(any(i.startswith("superseded equation at 470k: 91053 Ohm") for i in r["info"]), r["info"])
        self.assertTrue(any("maximum electrode current" in i and "7.674 uA" in i for i in r["info"]), r["info"])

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
class P1ActuatorGlue(unittest.TestCase):
    """The sketch's actuator glue with the PWM backend (GPIO-matrix routing, LEDC duty) under the P1 header."""

    PWM = {"pwm_init": 4, "pwm_timer_config_fail": 3, "pwm_channel_config_fail": 3, "pwm_duty_fail": 3}
    HELD = {"p1_default": P1 + ("AURALIS_DIAGNOSTIC_BUILD=0",),
            "p1_diagnostic": P1 + ("AURALIS_DIAGNOSTIC_BUILD=1",),
            "p1_wired_no_motor": WIRED + ("AURALIS_DIAGNOSTIC_BUILD=0", "AURALIS_P1_POWER_SENSE_CONFIRMED=1"),
            "p1_motor_diagnostic": WIRED + MOTOR + ("AURALIS_DIAGNOSTIC_BUILD=1",)}

    def _run(self, exe, scenario, n):
        r = EB.run_groups(exe, scenario)
        self.assertFalse(r["fail"], chr(10).join(f"{k}: {d}" for k, d in r["fail"]))
        self.assertEqual((r["returncode"], len(r["pass"])), (0, n), r["stdout"] + r["stderr"])

    def test_confirmed_motor_build_fails_closed(self):
        exe = EB.build_actuator_glue("glue_p1_pwm", WIRED + MOTOR + ("AURALIS_DIAGNOSTIC_BUILD=0",))
        for scenario, n in {**reliability_tests.ActuatorGlue.NORMAL, **self.PWM}.items():
            with self.subTest(scenario):
                self._run(exe, scenario, n)

    def test_unconfirmed_and_diagnostic_builds_never_drive_the_pin(self):
        for name, defines in self.HELD.items():
            with self.subTest(name):
                self._run(EB.build_actuator_glue(f"glue_{name}", defines), "held", 3)


@host_compiler
class BoardConfigGuards(unittest.TestCase):
    """Every unsafe combination of the P1 confirmation flags is a compile error; the safe ones compile."""

    ACCEPT = {
        "devkit_default": ("ARDUINO_ESP32_DEV",),
        "xiao_generic_default": ("ARDUINO_XIAO_ESP32C3",),
        "p1_default": P1,
        "p1_default_diagnostic": P1 + ("AURALIS_DIAGNOSTIC_BUILD=1",),
        "p1_wired": WIRED,
        "p1_power": WIRED + ("AURALIS_P1_POWER_SENSE_CONFIRMED=1",),
        "p1_excitation": WIRED + ("AURALIS_P1_POWER_SENSE_CONFIRMED=1", "AURALIS_P1_EDA_EXCITATION_CONFIRMED=1"),
        "p1_finger": WIRED + ("AURALIS_P1_POWER_SENSE_CONFIRMED=1", "AURALIS_P1_EDA_EXCITATION_CONFIRMED=1",
                                "AURALIS_P1_FINGER_EDA_CONFIRMED=1"),
        "p1_led": WIRED + ("AURALIS_P1_STATUS_LED_CONFIRMED=1",),
        "p1_motor": WIRED + MOTOR,
        "p1_bench_diagnostic": WIRED + ("AURALIS_DIAGNOSTIC_BUILD=1", "AURALIS_P1_EDA_EXCITATION_CONFIRMED=1",
                                          "AURALIS_P1_BENCH_EXCITATION=1"),
    }
    REJECT = {
        "p1_on_devkit": ("ARDUINO_ESP32_DEV", "AURALIS_HW_P1=1"),
        "p1_flag_without_profile": ("ARDUINO_XIAO_ESP32C3", "AURALIS_P1_WIRING_CONFIRMED=1"),
        "generic_xiao_flag_with_p1": P1 + ("AURALIS_XIAO_WIRING_CONFIRMED=1",),
        "power_without_wiring": P1 + ("AURALIS_P1_POWER_SENSE_CONFIRMED=1",),
        "led_without_wiring": P1 + ("AURALIS_P1_STATUS_LED_CONFIRMED=1",),
        "excitation_without_power_or_bench": WIRED + ("AURALIS_P1_EDA_EXCITATION_CONFIRMED=1",),
        "finger_without_excitation": WIRED + ("AURALIS_P1_POWER_SENSE_CONFIRMED=1", "AURALIS_P1_FINGER_EDA_CONFIRMED=1"),
        "bench_in_normal_build": WIRED + ("AURALIS_P1_EDA_EXCITATION_CONFIRMED=1", "AURALIS_P1_BENCH_EXCITATION=1"),
        "bench_without_excitation": WIRED + ("AURALIS_DIAGNOSTIC_BUILD=1", "AURALIS_P1_BENCH_EXCITATION=1"),
        "motor_without_power_sense": WIRED + ("AURALIS_P1_MOTOR_CONFIRMED=1", "AURALIS_P1_MOTOR_PWM_HZ=1000",
                                              "AURALIS_P1_MOTOR_DUTY_PERMILLE=650"),
        "motor_without_frequency": WIRED + ("AURALIS_P1_POWER_SENSE_CONFIRMED=1", "AURALIS_P1_MOTOR_CONFIRMED=1",
                                            "AURALIS_P1_MOTOR_DUTY_PERMILLE=650"),
        "motor_without_duty": WIRED + ("AURALIS_P1_POWER_SENSE_CONFIRMED=1", "AURALIS_P1_MOTOR_CONFIRMED=1",
                                       "AURALIS_P1_MOTOR_PWM_HZ=1000"),
        "motor_frequency_too_low": WIRED + MOTOR[:2] + ("AURALIS_P1_MOTOR_PWM_HZ=50", "AURALIS_P1_MOTOR_DUTY_PERMILLE=650"),
        "motor_frequency_too_high": WIRED + MOTOR[:2] + ("AURALIS_P1_MOTOR_PWM_HZ=50000", "AURALIS_P1_MOTOR_DUTY_PERMILLE=650"),
        "motor_duty_above_full": WIRED + MOTOR[:2] + ("AURALIS_P1_MOTOR_PWM_HZ=1000", "AURALIS_P1_MOTOR_DUTY_PERMILLE=1001"),
        # retired provisional profile: refused in every form, even a flag defined as 0 (no silent alias to P1)
        "retired_profile_alone": ("ARDUINO_XIAO_ESP32C3", "AURALIS_HW_REVC=1"),
        "retired_profile_with_p1": P1 + ("AURALIS_HW_REVC=1",),
        "retired_profile_zero": P1 + ("AURALIS_HW_REVC=0",),
        "retired_wiring_flag": P1 + ("AURALIS_REVC_WIRING_CONFIRMED=1",),
        "retired_motor_flag_zero": P1 + ("AURALIS_REVC_MOTOR_CONFIRMED=0",),
        "retired_bench_flag": WIRED + ("AURALIS_DIAGNOSTIC_BUILD=1", "AURALIS_REVC_BENCH_EXCITATION=1"),
        "retired_flag_on_devkit": ("ARDUINO_ESP32_DEV", "AURALIS_REVC_EDA_EXCITATION_CONFIRMED=1"),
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
        jobs = {"devkit": ("ARDUINO_ESP32_DEV",), "p1_default": P1, "p1_motor": WIRED + MOTOR,
                "p1_bench": WIRED + ("AURALIS_DIAGNOSTIC_BUILD=1", "AURALIS_P1_EDA_EXCITATION_CONFIRMED=1",
                                       "AURALIS_P1_BENCH_EXCITATION=1")}
        text = _host_batch(jobs, cls.B.HARDWARE_PROBE, "pre")
        cls.p = {k: cls.B.parse_hardware_probe(v) for k, v in text.items()}

    def test_default_p1_profile_drives_nothing(self):
        p = self.p["p1_default"]
        self.assertTrue(p["p1_profile"])
        self.assertEqual((p["hw_revision"], p["eda_topology"], p["actuator_backend"]), ("perfboard_p1", "switched", "none"))
        self.assertTrue(p["eda_conversion"].startswith("series_sense"), p["eda_conversion"])
        self.assertTrue(all(v is None for v in p["effective_pins"].values()), p["effective_pins"])
        self.assertFalse(any(p["permissions"].values()), p["permissions"])
        self.assertIsNone(p["motor_pwm"])
        self.assertIn("not performed", p["physical_verification"])

    def test_confirmed_motor_reports_pwm_values_as_entered_not_measured(self):
        p = self.p["p1_motor"]
        self.assertEqual(p["actuator_backend"], "pwm")
        self.assertEqual(p["effective_pins"]["alert"], 20)
        self.assertEqual((p["motor_pwm"]["frequency_hz"], p["motor_pwm"]["duty_permille"]), (1000, 650))
        self.assertIn("not measured", p["motor_pwm"]["status"])
        self.assertFalse(p["permissions"]["eda_excitation"])

    def test_bench_and_devkit(self):
        self.assertTrue(self.p["p1_bench"]["permissions"]["bench_only_excitation"])
        self.assertEqual(self.p["p1_bench"]["effective_pins"]["eda_exc_w"], 3)
        d = self.p["devkit"]
        self.assertEqual((d["p1_profile"], d["eda_topology"], d["hw_revision"]), (False, "fixed_divider", "breadboard_v0.3"))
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
            self.B.parse_hardware_probe("auralis_hw hw_p1 1\n")

    def test_retired_board_id_is_refused_without_alias(self):
        B = self.B
        self.assertNotIn("xiao_esp32c3_revc", B.BOARDS)
        self.assertIn("xiao_esp32c3_p1", B.BOARDS)
        err = __import__("io").StringIO()
        code = None
        with __import__("contextlib").redirect_stderr(err):
            try:
                B.main(["--board", "xiao_esp32c3_revc", "--digest"])
            except SystemExit as e:
                code = e.code
            except Exception as e:   # reaching the build path at all means the migration check did not refuse it
                self.fail(f"retired board id was not refused before the build path ({type(e).__name__}: {e})")
        self.assertEqual(code, 2, "retired board id must be refused with an argument error (exit 2)")
        self.assertIn("xiao_esp32c3_p1", err.getvalue())
        self.assertIn("54f14a0", err.getvalue())

    def test_p1_board_and_define_validation(self):
        B = self.B
        self.assertEqual(B.board_defines("xiao_esp32c3_p1"), ["AURALIS_HW_P1=1"])
        self.assertEqual(B.board_defines("xiao_esp32c3"), [])
        self.assertIn("-DAURALIS_HW_P1=1", B.build_defines("normal", "0" * 8, B.board_defines("xiao_esp32c3_p1")))
        for bad in ("AURALIS_DIAGNOSTIC_BUILD=0", "AURALIS_SOURCE_DIGEST=1", "X=1; rm", "AURALIS_X=abc"):
            with self.subTest(bad), self.assertRaises(ValueError):
                B.build_defines("normal", "0" * 8, [bad])


@host_compiler
class P1DeviceStatus(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from src import device_status_fixtures as G
        cls.T = _load("telemetry_contract")
        cls.schema = cls.T.load_status_schema()
        recs, cls.out = G.host_records(G.build_host(), "status-p1")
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


class P1NameTables(unittest.TestCase):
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


class P1IndependentFixtures(unittest.TestCase):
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
        """The manual (S3, 1 M load): 'A0 2.54 V means R3/R4 swapped (old guide order)'. The old order is the superseded
        placement EXC - 330k - node - skin - 100k - RET, whose node sits at 2.538 V; the P1 node is 0.762 V."""
        v_old = self.VREF * (1_000_000 + self.R_EXC) / (self.R_SENSE + 1_000_000 + self.R_EXC)
        self.assertEqual(round(float(v_old), 2), 2.54)
        self.assertEqual(round(float(self.node(1_000_000)), 3), 0.762)

    def test_documented_sensitivities_and_limit_behaviour(self):
        """Independent KCL model (EXC, RET and ADC input impedance explicit) reproducing the error table, the zero
        threshold rationale and the near-limit codes of the P1 integration document, section 3 (calculated values)."""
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

    def test_firmware_constants_equal_the_manual_values(self):
        h = (FW / "eda_frontend.h").read_text(encoding="utf-8")
        val = lambda name: float(re.search(rf"#define {name}\s+([0-9.]+)f", h).group(1))
        self.assertEqual((val("EDA_P1_R_EXC_OHM"), val("EDA_P1_R_SENSE_OHM")), (100000.0, 330000.0))
        self.assertEqual((val("EDA_P1_REF_MIN_V"), val("EDA_P1_REF_MAX_V"), val("EDA_P1_ZERO_MAX_V")), (3.0, 3.6, 0.002))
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
class P1ProfileIdentity(unittest.TestCase):
    """Profile selection and actuator enablement as compiled (board_config.h through the host preprocessor)."""
    JOBS = {"devkit": ("ARDUINO_ESP32_DEV",), "generic": ("ARDUINO_XIAO_ESP32C3",), "p1": P1, "p1_wired": WIRED,
            "p1_power": WIRED + ("AURALIS_P1_POWER_SENSE_CONFIRMED=1",), "p1_led": WIRED + ("AURALIS_P1_STATUS_LED_CONFIRMED=1",),
            "p1_motor": WIRED + MOTOR, "p1_motor_diag": WIRED + MOTOR + ("AURALIS_DIAGNOSTIC_BUILD=1",)}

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
        self.assertEqual(self.id["p1"], ("xiao_esp32c3_p1", "perfboard_p1", "perfboard_p1_provisional"))
        self.assertEqual(self.id["p1_wired"], ("xiao_esp32c3_p1", "perfboard_p1", "perfboard_p1_wiring_confirmed"))

    def test_only_the_confirmed_motor_enables_the_actuator(self):
        self.assertEqual({k: v for k, v in self.act.items() if v}, {"p1_motor": 1, "p1_motor_diag": 1},
                         "diagnostic builds are held LOW by the sketch; enablement itself needs the motor flag")


class P1StaticSafety(unittest.TestCase):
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
        self.assertTrue(stmts[1].startswith("p1SafeStateInit();"), stmts[1])

    def test_safe_state_init_never_enables_a_driver_and_pulls_the_gate_down(self):
        body = self._body("static void p1SafeStateInit() {")
        self.assertNotRegex(body, r"OUTPUT|gpio_set_level|digitalWrite|pinMode|ledc_")
        motor = body[body.index("AURALIS_P1_PIN_MOTOR"):body.index("AURALIS_P1_PIN_LED")]
        self.assertIn("GPIO_PULLDOWN_ENABLE", motor)
        self.assertIn("GPIO_PULLUP_DISABLE", motor)
        self.assertIn("#if AURALIS_PIN_ALERT < 0", body)
        self.assertIn("#if AURALIS_PIN_STATUS_LED < 0", body)
        self.assertIn("#if AURALIS_HW_P1", body)

    def test_finger_pins_are_never_given_to_the_excitation_module(self):
        self.assertIn("edx_pins f = { -1, -1 };", self.ino)
        self.assertNotRegex(self.ino, r"edx_select\([^;]*EDX_FINGER")

    def test_p1_uses_the_series_sense_conversion(self):
        self.assertRegex(self.ino, r"#if AURALIS_EDA_SWITCHED\s+eda_fe_p1_config\(&edaCfg\);")
        self.assertIn("eda_series_zero_acceptable(vOpen)", self.ino)
        self.assertNotIn("eda_switched_skin_us", self.ino)
        self.assertNotIn("r_lower_ohm", self.ino)

    def test_zero_step_retries_are_bounded_and_release_the_excitation(self):
        """A repeatedly rejected P1 zero step must not keep the electrodes excited forever: after ZERO_MAX_REJECTS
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


if __name__ == "__main__":
    unittest.main()
