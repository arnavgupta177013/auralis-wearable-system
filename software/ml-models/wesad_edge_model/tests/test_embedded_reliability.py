"""
Tests for the embedded reliability, calibration-lifecycle and alert-management layers
(firmware/esp32/auralis_model_d/{reliability_manager,alert_manager,progress_watchdog}.h).

    ReliabilityUnitGroups   host-compiled C checks on SYNTHETIC sessions (needs a host C compiler): state machine,
                            calibration lifecycle, sensor recovery, progress watchdog, alert manager, actuator
                            fail-safe, bit-identical pipeline outputs, randomised fault-injection invariants, and the
                            flat mid-range PPG characterisation (a documented gap)
    DeviceStatusContract    device-status v1 schema and rules: the committed fixture is reproducible and passes,
                            the longest possible record fits the line buffer, and corrupted records are refused
    NameTables              C name tables == schema enums (bit order), provisional constants marked as such

Synthetic tests check software behaviour only. They are never evidence about real sensors, skin or physiology.
"""

import copy
import importlib.util
import json
import re
import sys
import unittest
from pathlib import Path

from tests import embedded_build as EB
from tests.prerequisites import host_compiler

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[2]
FW = EB.FIRMWARE
TOOLS = REPO / "firmware" / "esp32" / "tools"
TELEMETRY = REPO / "documentation" / "system-architecture" / "telemetry"
STATUS_FIXTURE = TELEMETRY / "fixtures" / "device_status" / "reliability_session.jsonl"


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
    m = re.search(rf"{table}\[[^\]]*\]\s*=\s*\{{(.*?)\}};", txt, re.S)
    assert m, table
    return re.findall(r'"([^"]+)"', m.group(1))


@host_compiler
class ReliabilityUnitGroups(unittest.TestCase):
    # exact number of CHECK statements per group (a smaller count means checks were silently skipped)
    MIN_CHECKS = {"state": 31, "calibration": 24, "sensors": 13, "watchdog": 20, "alerts": 34, "actuator": 15,
                  "timer": 27,
                  "integration": 2, "invariants": 10, "flat-ppg": 11,
                  "integrity": 37, "power-interlock": 14}

    @classmethod
    def setUpClass(cls):
        cls.exe = EB.compile_c(FW / "test" / "reliability_tests.c", "reliability_tests")

    def _group(self, g):
        r = EB.run_groups(self.exe, g)
        self.assertFalse(r["fail"], "\n".join(f"{n}: {d}" for n, d in r["fail"]))
        self.assertEqual(r["returncode"], 0, r["stdout"][-2000:] + r["stderr"])
        self.assertGreaterEqual(len(r["pass"]), self.MIN_CHECKS[g], f"only {len(r['pass'])} checks ran in group {g}")
        return r

    def test_state_machine_and_transition_table(self):
        self._group("state")

    def test_power_interlock_sequence(self):
        self._group("power-interlock")

    def test_calibration_lifecycle(self):
        self._group("calibration")

    def test_bounded_sensor_recovery(self):
        self._group("sensors")

    def test_progress_watchdog(self):
        self._group("watchdog")

    def test_alert_manager(self):
        self._group("alerts")

    def test_actuator_fail_safe(self):
        self._group("actuator")

    def test_actuator_off_timer_fail_safe(self):
        self._group("timer")

    def test_reliability_layer_leaves_pipeline_outputs_bit_identical(self):
        self._group("integration")

    def test_randomised_fault_injection_invariants(self):
        r = self._group("invariants")
        info = " ".join(r["info"])
        m = re.search(r"invariant_steps (\d+) commanded_steps (\d+) ready_steps (\d+)", info)
        self.assertTrue(m, info)
        steps, cmd, ready = map(int, m.groups())
        self.assertGreater(cmd, 0, "the invariants never exercised an energised actuator")
        self.assertGreater(ready, 0)
        self.assertGreaterEqual(steps, 86400)

    def test_flat_midrange_ppg_regression(self):
        """The previously observed failure (noise-only mid-range PPG becoming VALID / READY again) stays fixed."""
        r = self._group("flat-ppg")
        self.assertEqual(r["fail"], [])
        line = next(i for i in r["info"] if i.startswith("flat_ppg_after_withhold"))
        m = re.search(r"valid_windows (\d+) of_120s ready_steps (\d+) actuator_steps_after_detect (\d+)", line)
        self.assertIsNotNone(m, line)
        self.assertEqual(tuple(map(int, m.groups())), (0, 0, 0), line)

    def test_integrity_null_and_pulse_separation(self):
        """Synthetic characterisation behind the design-derived limit (ratio 1): noise stays below, pulses above."""
        r = self._group("integrity")
        self.assertEqual(r["fail"], [])
        null = next(i for i in r["info"] if i.startswith("integrity_null_chain"))
        pulse = next(i for i in r["info"] if i.startswith("integrity_pulse_chain"))
        self.assertLess(float(re.search(r"max_ratio ([\d.]+)", null).group(1)), 1.0, null)
        self.assertGreater(float(re.search(r"min_ratio ([\d.]+)", pulse).group(1)), 1.0, pulse)


@host_compiler
class ActuatorGlue(unittest.TestCase):
    """The production actuator code of the sketch with a fake esp_timer and GPIO, under the real board_config.h."""

    NORMAL = {"normal": 5, "create_fail": 3, "start_fail": 3, "stop_fail": 3, "stop_not_running_early": 2,
              "stop_after_expiry": 2, "stale_callback": 2, "cap_trip": 3, "expiry_while_arming": 1,
              "reboot_recovery": 2}
    HELD = {"devkit_default": ("ARDUINO_ESP32_DEV", "AURALIS_DIAGNOSTIC_BUILD=0"),
            "devkit_diagnostic": ("ARDUINO_ESP32_DEV", "AURALIS_DIAGNOSTIC_BUILD=1"),
            "devkit_led_diagnostic": ("ARDUINO_ESP32_DEV", "AURALIS_DIAGNOSTIC_BUILD=1",
                                      "AURALIS_DEVKIT_ACTUATOR_CONFIRMED=1"),
            "xiao_default": ("ARDUINO_XIAO_ESP32C3", "AURALIS_DIAGNOSTIC_BUILD=0"),
            "xiao_flag_without_wiring": ("ARDUINO_XIAO_ESP32C3", "AURALIS_DIAGNOSTIC_BUILD=0",
                                         "AURALIS_XIAO_ACTUATOR_CONFIRMED=1")}

    def _run(self, exe, scenario, n):
        r = EB.run_groups(exe, scenario)
        self.assertFalse(r["fail"], chr(10).join(f"{k}: {d}" for k, d in r["fail"]))
        self.assertEqual((r["returncode"], len(r["pass"])), (0, n), r["stdout"] + r["stderr"])

    def test_enabled_led_build_fails_closed(self):
        exe = EB.build_actuator_glue("glue_enabled", ("ARDUINO_ESP32_DEV", "AURALIS_DIAGNOSTIC_BUILD=0",
                                                      "AURALIS_DEVKIT_ACTUATOR_CONFIRMED=1"))
        for scenario, n in self.NORMAL.items():
            with self.subTest(scenario):
                self._run(exe, scenario, n)

    def test_default_and_diagnostic_builds_never_drive_the_pin(self):
        for name, defines in self.HELD.items():
            with self.subTest(name):
                self._run(EB.build_actuator_glue(f"glue_{name}", defines), "held", 3)


@host_compiler
class DeviceStatusContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.T = _load("telemetry_contract")
        cls.schema = cls.T.load_status_schema()
        cls.lines = STATUS_FIXTURE.read_text(encoding="utf-8").splitlines()
        from src import device_status_fixtures as G
        cls.G = G
        cls.exe = G.build_host()

    def test_fixture_is_reproducible_and_passes(self):
        r = self.G.generate(write=False)
        self.assertEqual(r["problems"], [], "run: python -m src.device_status_fixtures --write")
        res = self.T.validate_status_lines(self.lines, self.schema, "synthetic")
        self.assertEqual(res["status"], "PASS", res["errors"])

    def test_fixture_covers_the_lifecycle(self):
        recs = [json.loads(x) for x in self.lines]
        states = {r["reliability"]["state"] for r in recs}
        for s in ("startup", "calibration_required", "calibrating", "calibration_rejected", "monitoring_ready",
                  "degraded_signal", "sensor_fault", "recovery"):
            self.assertIn(s, states)
        alerts = {r["alert"]["state"] for r in recs}
        self.assertEqual(alerts, {"idle", "active", "inhibited", "dismissed", "cooldown"})
        self.assertTrue(any(r["alert"]["actuator_commanded"] for r in recs))
        self.assertIn("prolonged_eda_loss", {r["calibration"]["last_invalidation"] for r in recs})
        for r in recs:                                   # unavailable values are null, never 0
            if r["calibration"]["valid"]:
                self.assertIsNone(r["calibration"]["progress_permille"])
            if r["alert"]["state"] != "cooldown":
                self.assertIsNone(r["alert"]["cooldown_remaining_ms"])

    def test_longest_record_fits_the_line_buffer(self):
        P = _load("device_evidence")
        recs, out = self.G.host_records(self.exe, "status-max")
        self.assertEqual(len(recs), 1, out)
        self.assertEqual(recs[0]["type"], "device_status", out)       # not the line_overflow error record
        line_max = int(re.search(r"#define DV_LINE_MAX\s+(\d+)", (FW / "device_verification.h").read_text()).group(1))
        self.assertLess(max(len(x) for x in out if x.startswith("AUR1")), line_max - 16)
        self.assertEqual(self.T.check_schema(recs[0]["ds"], self.schema, self.schema), [])

    def _mutant_errors(self, mutate):
        recs = [json.loads(x) for x in self.lines]
        i = next(k for k, r in enumerate(recs) if r["alert"]["actuator_commanded"])
        r = copy.deepcopy(recs[i])
        mutate(r)
        recs[i] = r
        return self.T.validate_status_lines([json.dumps(x) for x in recs], self.schema, "synthetic")["errors"]

    def test_contract_refuses_corrupted_records(self):
        cases = {
            "commanded without permission": lambda r: r["alert"].update(inhibit=["no_actuator"], inhibit_raw=1,
                                                                        actuator_permitted=False),
            "commanded outside active": lambda r: r["alert"].update(state="cooldown", cooldown_remaining_ms=5),
            "ready without calibration": lambda r: r["calibration"].update(valid=False),
            "fault names mismatch raw": lambda r: r["reliability"].update(faults=["signal_loss"]),
            "eligible outside ready": lambda r: r["reliability"].update(state="degraded_signal"),
            "zero instead of null": lambda r: r["alert"].update(cooldown_remaining_ms=0),
            "latched outside latched_fault": lambda r: r["reset"].update(latched=True),
            "diagnostic build without inhibit": lambda r: r.update(build="diagnostic"),
            "unknown key": lambda r: r["alert"].update(extra=1),
            "seq gap": lambda r: r.update(seq=r["seq"] + 5),
            "imu inconsistency": lambda r: r.update(motion_quality="unavailable"),
            "permille out of range": lambda r: r["calibration"].update(warmup_permille=1001),
        }
        for name, m in cases.items():
            with self.subTest(name):
                self.assertTrue(self._mutant_errors(m), f"mutant accepted: {name}")


class NameTables(unittest.TestCase):
    def test_c_name_tables_equal_schema_enums(self):
        P = json.loads((TELEMETRY / "device-status-v1.schema.json").read_text(encoding="utf-8"))["properties"]
        rel, al, cal = P["reliability"]["properties"], P["alert"]["properties"], P["calibration"]["properties"]
        self.assertEqual(_c_names("reliability_manager.h", "REL_STATE_NAMES"), rel["state"]["enum"])
        self.assertEqual(_c_names("reliability_manager.h", "REL_FAULT_NAMES"), rel["faults"]["items"]["enum"])
        self.assertEqual(_c_names("reliability_manager.h", "REL_CAL_OUTCOME_NAMES"), cal["last_outcome"]["enum"])
        self.assertEqual(_c_names("reliability_manager.h", "REL_INV_NAMES"), cal["last_invalidation"]["enum"])
        self.assertEqual(_c_names("reliability_manager.h", "REL_RESET_CLASS_NAMES"), P["reset"]["properties"]["class"]["enum"])
        self.assertEqual(_c_names("alert_manager.h", "AM_STATE_NAMES"), al["state"]["enum"])
        self.assertEqual(_c_names("alert_manager.h", "AM_INHIBIT_NAMES"), al["inhibit"]["items"]["enum"])

    def test_provisional_constants_are_marked(self):
        txt = (FW / "reliability_manager.h").read_text(encoding="utf-8")
        for k in ("REL_SENSOR_RETRY_BASE_MS", "REL_SENSOR_RETRY_MAX_MS", "REL_LATCH_ABNORMAL_RESETS",
                  "REL_HEALTHY_UPTIME_MS"):
            self.assertRegex(txt, rf"#define {k}\b")
        self.assertIn("PROVISIONAL", txt)
        am = (FW / "alert_manager.h").read_text(encoding="utf-8")
        self.assertIn("PROVISIONAL", am)

    def test_actuator_disabled_by_default_on_both_boards(self):
        txt = (FW / "board_config.h").read_text(encoding="utf-8")
        self.assertRegex(txt, r"#define AURALIS_XIAO_ACTUATOR_CONFIRMED 0\b")
        self.assertRegex(txt, r"#define AURALIS_DEVKIT_ACTUATOR_CONFIRMED 0\b")
        self.assertIn("AURALIS_ACTUATOR_ENABLED", txt)


if __name__ == "__main__":
    unittest.main()
