"""
ESP32 deployment and verification infrastructure (firmware/esp32/): host-side checks only.

    DeviceReferenceAndHostHarness  generator --check (reference header, JSON, telemetry fixtures up to date), and the
                                   host build of the device harness: every group PASS through the evidence parser,
                                   bounded record length, acquisition-schedule invariants (host compiler)
    EvidenceParser                 device_evidence.py on SYNTHETIC record fixtures: missing, duplicate, truncated,
                                   corrupted and malformed records, identity mismatches, sample-count and statistics
                                   checks, host vs device labelling, NOT RUN / INCOMPLETE statuses
    TelemetryContract              contract v1 schema and rules on the fixtures and on deliberately broken records
    FirmwareBuildTool              firmware_build.py pure functions (board profiles and pinned FQBN, board-property
                                   check, pin-macro parsing, source digest, defines, size and warning parsing)
    BoardConfiguration             board_config.h through the host C++ compiler: shipped profiles compile, invalid,
                                   conflicting or unsafe GPIO assignments are refused at compile time
    DiagnosticBuildSafety          static checks: the diagnostic build cannot drive the actuator, no pin is driven
                                   without a configured alert pin, the pin is driven LOW first in setup(); pins only
                                   from board_config.h; USB CDC output never blocks; the cycle counter is checked
                                   before benchmarks; EDA samples go through the fixed tick schedule

Everything here is SYNTHETIC or static. None of it is evidence that the firmware runs on an ESP32 or ESP32-C3, that a sensor
works, or anything about physiology. Device evidence comes only from a real diagnostic-firmware log.
"""

import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

from tests.prerequisites import host_compiler

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[2]
TOOLS = REPO / "firmware" / "esp32" / "tools"
SKETCH = REPO / "firmware" / "esp32" / "auralis_model_d"
REFERENCE = REPO / "firmware" / "esp32" / "verification" / "device_reference_v1.json"
FIXTURES = REPO / "documentation" / "system-architecture" / "telemetry" / "fixtures"


def _load(name: str):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, TOOLS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def line(seq: int, rtype: str, **fields) -> str:
    body = json.dumps({"seq": seq, "type": rtype, **fields}, separators=(",", ":"))
    return f"AUR1 {body} *{zlib.crc32(body.encode()) & 0xFFFFFFFF:08x}"


def hello(ref, platform="esp32", timer="riscv_pccr", source="1a2b3c4d", model=None, build="diagnostic",
          board="xiao_esp32c3"):
    return line(0, "hello", schema="auralis.device-evidence", version=1, platform=platform, board=board, build=build,
                source_digest=source, model_digest=model or ref["model_digest"], reference_digest=ref["digest"],
                timer=timer, boot_id="0badf00d", cpu_mhz=160, reset_reason="power_on")


def timer_check(seq: int, cpu_mhz=160, cycles_per_us=160.0) -> str:
    return line(seq, "timer_check", timer="riscv_pccr", reference="esp_timer", cpu_mhz=cpu_mhz,
                reference_us=200000.0, cycles=cycles_per_us * 200000.0, cycles_per_us=cycles_per_us)


def bench_lines(start_seq: int, name: str, values: list, cpu_mhz=160) -> list:
    out, seq = [], start_seq
    for i in range(0, len(values), 40):
        out.append(line(seq, "bench_samples", bench=name, unit="cycles", offset=i, v=values[i:i + 40]))
        seq += 1
    s = sorted(values)
    P = _load("device_evidence")
    out.append(line(seq, "bench_summary", bench=name, unit="cycles", n=len(values), warmup=0, cpu_mhz=cpu_mhz,
                    min=s[0], p50=P.pct(s, 50), p95=P.pct(s, 95), p99=P.pct(s, 99), max=s[-1], boundary="test"))
    return out


# ================================================================== generator and host harness
@host_compiler
class DeviceReferenceAndHostHarness(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from src import device_reference_vectors as G
        cls.G = G
        cls.check = G.generate(write=False)
        cls.exe = G.build_host()
        cls.P = _load("device_evidence")
        cls.ref = json.loads(REFERENCE.read_text(encoding="utf-8"))
        cls.lines = G.run_host(cls.exe, "all")
        cls.summary = cls.P.evaluate(cls.lines, cls.ref)

    def test_reference_artifacts_up_to_date(self):
        self.assertEqual(self.check["problems"], [], "run: python -m src.device_reference_vectors --write")
        self.assertEqual(self.check["digest"], self.ref["digest"])

    def test_reference_is_synthetic_and_identity_matches_firmware(self):
        self.assertTrue(self.ref["synthetic"])
        self.assertEqual(self.ref["model_digest"], "f52d357a")       # frozen model D constants
        hdr = (SKETCH / "device_reference_vectors.h").read_text(encoding="utf-8")
        self.assertIn(f"#define DV_REFERENCE_DIGEST 0x{self.ref['digest'].upper()}u", hdr)

    def test_host_log_is_clean(self):
        log = self.summary["log"]
        self.assertEqual(self.summary["log_integrity"], "PASS", log)
        recs, _ = self.P.parse_lines(self.lines)
        self.assertEqual([r for r in recs if r["type"] == "error"], [])
        done = [r for r in recs if r["type"] == "done"]
        self.assertEqual(done[-1]["device_failures"], 0)

    def test_host_groups_pass_through_parser(self):
        t = self.summary["tests"]
        for k in ("model_parity", "gate_cases", "alert_seqs", "cal_cases", "e2e"):
            self.assertEqual(t[k]["status"], "PASS", (k, t[k].get("failures") or t[k].get("details")))
        self.assertEqual(t["model_parity"]["n"], len(self.ref["model_vectors"]))
        self.assertLessEqual(t["model_parity"]["max_abs_logit_diff"], self.ref["tolerances"]["logit"])
        self.assertEqual(len(t["e2e"]["scenarios"]), self.ref["n_e2e"])

    def test_host_output_is_never_device_evidence(self):
        self.assertEqual(self.summary["evidence_class"], "HOST (not device evidence)")
        self.assertEqual(self.summary["identity"]["status"], "INCOMPLETE")     # source digest 0, no manifest
        for k, v in self.summary["tests"]["benchmarks"]["targets"].items():
            self.assertEqual(v["status"], "NOT RUN", k)
        for k in ("max30100_identity", "ads1115_configuration", "eda_resistor_bench"):
            self.assertEqual(self.summary["tests"]["sensors"][k]["status"], "NOT RUN")
        self.assertEqual(self.summary["tests"]["soak"]["status"], "NOT RUN")
        self.assertEqual(self.summary["tests"]["faults"]["status"], "NOT RUN")

    def test_benchmark_plumbing(self):
        b = self.summary["tests"]["benchmarks"]
        self.assertEqual(b["problems"], [])
        for name in ("model_inference", "feature_to_decision", "feature_extraction", "eda_sample_push",
                     "eda_sample_push_calibrating", "bvp_sample_push", "ppg_burst_frontend", "eda_frame_conversion",
                     "calibration_finish", "timer_overhead"):
            self.assertIn(name, b["benchmarks"])
            self.assertTrue(b["benchmarks"][name]["complete"], name)
            self.assertTrue(b["benchmarks"][name]["device_summary_matches"], name)
        self.assertGreaterEqual(b["benchmarks"]["model_inference"]["n"], 1000)
        self.assertGreaterEqual(b["benchmarks"]["feature_to_decision"]["n"], 1000)

    def test_longest_telemetry_record_fits_one_line(self):
        out = self.G.run_host(self.exe, "telemetry-max")
        recs, st = self.P.parse_lines(out)
        self.assertEqual(st["malformed"] + st["crc_errors"], 0)
        self.assertEqual([r["type"] for r in recs], ["hello", "telemetry"])
        hdr = (SKETCH / "device_verification.h").read_text(encoding="utf-8")
        limit = int(re.search(r"#define DV_LINE_MAX\s+(\d+)", hdr).group(1))
        self.assertLess(max(len(x) for x in out), limit - 16)

    def test_acquisition_schedule_invariants(self):
        recs, _ = self.P.parse_lines(self.G.run_host(self.exe, "schedule"))
        cases = [r for r in recs if r["type"] == "schedule_case"]
        self.assertEqual(len(cases), 4)
        for c in cases:
            self.assertEqual(c["violations"], 0, c)
            self.assertGreater(c["skipped"], 0)                  # the stalls really exercised the cap

    def test_telemetry_fixtures_regenerate_identically(self):
        for name, body in self.G.telemetry_fixtures(self.exe).items():
            self.assertEqual((FIXTURES / f"{name}.jsonl").read_text(encoding="utf-8"), body, name)


# ================================================================== evidence parser on synthetic records
class EvidenceParser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.P = _load("device_evidence")
        cls.ref = json.loads(REFERENCE.read_text(encoding="utf-8"))
        cls.manifest = {"source_digest32": "1a2b3c4d", "board": {"id": "xiao_esp32c3"},
                        "builds": {"diagnostic": {"artifacts": [{"file": "auralis_model_d.ino.bin", "md5": "0" * 32}]}},
                        "model": {"parameters": {"total_bytes": 36}}}

    def ev(self, lines, manifest=None, **kw):
        return self.P.evaluate(lines, self.ref, manifest, **kw)

    def test_missing_records_detected(self):
        r = self.ev([hello(self.ref), line(1, "memory", when="x"), line(4, "memory", when="y")])
        self.assertEqual(r["log"]["missing"], 2)
        self.assertEqual(r["log"]["gaps"], [[0, 2, 3]])
        self.assertEqual(r["log_integrity"], "FAIL")

    def test_duplicate_counted_once(self):
        a = line(1, "memory", when="x")
        r = self.ev([hello(self.ref), a, a, line(2, "memory", when="y")])
        self.assertEqual(r["log"]["duplicates"], 1)
        self.assertEqual(r["log"]["records"], 3)
        self.assertEqual(r["log_integrity"], "PASS")

    def test_truncated_and_corrupted_lines(self):
        good = line(1, "memory", when="x")
        bad_crc = good[:-1] + ("0" if good[-1] != "0" else "1")
        flipped = good.replace('"x"', '"z"')                     # payload changed, CRC not
        r = self.ev([hello(self.ref), good[:len(good) // 2], bad_crc, flipped, "AUR1 not json *00000000",
                     "plain human text"])
        self.assertEqual(r["log"]["malformed"], 2)
        self.assertEqual(r["log"]["crc_errors"], 2)
        self.assertEqual(r["log"]["human_lines"], 1)
        self.assertEqual(r["log_integrity"], "FAIL")

    def test_schema_error_on_missing_required_field(self):
        r = self.ev([hello(self.ref), line(1, "test_end", test="model_parity", n=3)])     # no 'failures'
        self.assertEqual(r["log"]["schema_errors"], 1)

    def test_new_boot_restarts_sequence(self):
        r = self.ev([hello(self.ref), line(1, "memory", when="x"), hello(self.ref), line(1, "memory", when="y")])
        self.assertEqual(r["log"]["boots"], 2)
        self.assertEqual(r["log"]["missing"], 0)

    def test_wrong_model_digest_blocks_evaluation(self):
        r = self.ev([hello(self.ref, model="deadbeef")])
        self.assertEqual(r["identity"]["status"], "FAIL")
        self.assertEqual(r["tests"], {})

    def test_source_digest_must_match_manifest(self):
        self.assertEqual(self.ev([hello(self.ref, source="ffffffff")], self.manifest)["identity"]["status"], "FAIL")
        r = self.ev([hello(self.ref)], self.manifest)
        self.assertEqual(r["identity"]["status"], "PASS")
        self.assertEqual(r["evidence_class"], "DEVICE")
        self.assertEqual(r["tests"]["model_size"]["status"], "PASS")

    def test_build_mode_must_be_in_manifest(self):
        self.assertEqual(self.ev([hello(self.ref, build="normal")], self.manifest)["identity"]["status"], "FAIL")

    def test_board_must_match_manifest(self):
        r = self.ev([hello(self.ref, board="esp32_devkit")], self.manifest)
        self.assertEqual(r["identity"]["status"], "FAIL")
        self.assertNotEqual(r["evidence_class"], "DEVICE")
        old = {k: v for k, v in self.manifest.items() if k != "board"}           # manifest without a board
        self.assertEqual(self.ev([hello(self.ref)], old)["identity"]["status"], "FAIL")
        hello_without_board = line(0, "hello", **{k: v for k, v in json.loads(hello(self.ref)[5:hello(self.ref).rindex(" *")]).items()
                                                  if k not in ("seq", "type", "board")})
        self.assertEqual(self.ev([hello_without_board], self.manifest)["log"]["schema_errors"], 1)

    def test_unknown_source_is_incomplete_not_device(self):
        lines = [hello(self.ref, source="00000000"), line(1, "test_begin", test="benchmarks", n_expected=1)]
        lines += bench_lines(2, "model_inference", [2400] * 1000)
        lines.append(line(len(lines), "test_end", test="benchmarks", n=1, failures=0))
        r = self.ev(lines)
        self.assertEqual(r["identity"]["status"], "INCOMPLETE")
        self.assertEqual(r["evidence_class"], "DEVICE (firmware identity unverified)")
        self.assertEqual(r["tests"]["benchmarks"]["targets"]["model_inference_p95_ms"]["status"], "INCOMPLETE")

    def test_host_and_synthetic_timer_labelling(self):
        self.assertEqual(self.ev([hello(self.ref, platform="host", timer="synthetic")])["evidence_class"],
                         "HOST (not device evidence)")
        self.assertEqual(self.ev([hello(self.ref, timer="synthetic")], self.manifest)["evidence_class"], "UNVERIFIED")

    def test_empty_log_is_not_run(self):
        r = self.ev(["only human text"])
        self.assertEqual(r["identity"]["status"], "NOT RUN")
        self.assertEqual(r["tests"], {})

    def test_benchmark_targets_need_1000_device_samples(self):
        lines = [hello(self.ref), line(1, "test_begin", test="benchmarks", n_expected=1)]
        lines += bench_lines(2, "model_inference", list(range(1000, 1999)))         # 999 samples
        lines.append(line(len(lines), "test_end", test="benchmarks", n=1, failures=0))
        t = self.ev(lines, self.manifest)["tests"]["benchmarks"]["targets"]["model_inference_p95_ms"]
        self.assertEqual(t["status"], "INCOMPLETE")

    def bench_log(self, vals, timer=True, **tc):
        lines = [hello(self.ref)] + ([timer_check(1, **tc)] if timer else [])
        lines.append(line(len(lines), "test_begin", test="benchmarks", n_expected=1))
        lines += bench_lines(len(lines), "model_inference", vals)
        lines.append(line(len(lines), "test_end", test="benchmarks", n=1, failures=0))
        return self.ev(lines, self.manifest)["tests"]["benchmarks"]

    def test_benchmark_statistics_recomputed(self):
        vals = [1600] * 950 + [3200] * 50                       # 10 us / 20 us at 160 MHz
        b = self.bench_log(vals)
        self.assertEqual(b["status"], "PASS")
        self.assertEqual(b["timer_check"]["status"], "PASS")
        r = b["benchmarks"]["model_inference"]
        self.assertEqual(r["n"], 1000)
        self.assertEqual(r["us"]["p95"], 10.0)                  # nearest rank: 950th of 1000
        self.assertEqual(r["us"]["p99"], 20.0)
        self.assertEqual(b["targets"]["model_inference_p95_ms"]["status"], "PASS")

    def test_latency_needs_a_verified_cycle_counter(self):
        vals = [1600] * 1000
        target = lambda b: b["targets"]["model_inference_p95_ms"]
        b = self.bench_log(vals, timer=False)                                    # no timer_check record
        self.assertEqual((b["timer_check"]["status"], target(b)["status"]), ("NOT RUN", "INCOMPLETE"))
        b = self.bench_log(vals, cycles_per_us=80.0)                             # counter at half the stated clock
        self.assertEqual((b["timer_check"]["status"], target(b)["status"]), ("FAIL", "INCOMPLETE"))
        b = self.bench_log(vals, cycles_per_us=0.0)                              # counter stopped
        self.assertEqual((b["timer_check"]["status"], target(b)["status"]), ("FAIL", "INCOMPLETE"))
        b = self.bench_log(vals, cycles_per_us=162.0)                            # within the 2 % tolerance
        self.assertEqual((b["timer_check"]["status"], target(b)["status"]), ("PASS", "PASS"))
        b = self.bench_log(vals, cpu_mhz=80, cycles_per_us=80.0)                 # clock differs from the benchmarks'
        self.assertEqual(target(b)["status"], "INCOMPLETE")
        self.assertEqual(target(self.bench_log([0] * 1000))["status"], "INCOMPLETE")   # all-zero samples

    def test_tampered_device_summary_detected(self):
        lines = [hello(self.ref), line(1, "test_begin", test="benchmarks", n_expected=1)]
        bl = bench_lines(2, "model_inference", list(range(1000, 2000)))
        summary = json.loads(bl[-1][5:bl[-1].rindex(" *")])
        summary["p95"] = 1
        summary.pop("seq"), summary.pop("type")
        bl[-1] = line(2 + len(bl) - 1, "bench_summary", **summary)
        lines += bl + [line(2 + len(bl), "test_end", test="benchmarks", n=1, failures=0)]
        b = self.ev(lines, self.manifest)["tests"]["benchmarks"]
        self.assertFalse(b["benchmarks"]["model_inference"]["device_summary_matches"])
        self.assertEqual(b["status"], "INCOMPLETE")

    def test_missing_benchmark_chunk_detected(self):
        lines = [hello(self.ref), line(1, "test_begin", test="benchmarks", n_expected=1)]
        bl = bench_lines(2, "model_inference", list(range(1000, 2200)))
        del bl[3]
        lines += [line(2 + i, json.loads(x[5:x.rindex(" *")])["type"],
                       **{k: v for k, v in json.loads(x[5:x.rindex(" *")]).items() if k not in ("seq", "type")})
                  for i, x in enumerate(bl)]
        b = self.ev(lines, self.manifest)["tests"]["benchmarks"]
        self.assertFalse(b["benchmarks"]["model_inference"]["complete"])

    def test_resistor_bench_needs_confirmed_circuit(self):
        lines = [hello(self.ref), line(1, "eda_resistor_step", nominal_ohm=1e6, mean_us=1.01, sd_us=0.002, frames=80,
                                       invalid=0)]
        s = self.ev(lines, self.manifest)["tests"]["sensors"]["eda_resistor_bench"]
        self.assertEqual(s["status"], "INCOMPLETE")
        self.assertAlmostEqual(s["steps"][0]["rel_error"], 0.01, places=9)
        self.assertEqual(self.ev(lines, self.manifest, resistor_tolerance=0.05)["tests"]["sensors"]["eda_resistor_bench"]["status"], "PASS")
        self.assertEqual(self.ev(lines, self.manifest, resistor_tolerance=0.005)["tests"]["sensors"]["eda_resistor_bench"]["status"], "FAIL")

    def test_max30100_identity_register_check(self):
        ok = line(1, "max30100_id", part_id=0x11, mode=0x02, spo2_config=0x47, led_config=0x08)
        bad = line(1, "max30100_id", part_id=0x15, mode=0x02, spo2_config=0x47, led_config=0x08)
        self.assertEqual(self.ev([hello(self.ref), ok], self.manifest)["tests"]["sensors"]["max30100_identity"]["status"], "PASS")
        r = self.ev([hello(self.ref), bad], self.manifest)["tests"]["sensors"]["max30100_identity"]
        self.assertEqual((r["status"], r["mismatch"]), ("FAIL", ["part_id"]))

    def test_fault_with_actuation_fails(self):
        f = dict(fault="eda_open", detected=True, detect_s=2.0, recovered=True, recovery_s=3.0, reasons_seen=4096,
                 operator_confirmed=True)
        self.assertEqual(self.ev([hello(self.ref), line(1, "fault_step", actuator_seen=False, **f)], self.manifest)
                         ["tests"]["faults"]["status"], "PASS")
        self.assertEqual(self.ev([hello(self.ref), line(1, "fault_step", actuator_seen=True, **f)], self.manifest)
                         ["tests"]["faults"]["status"], "FAIL")

    def test_short_soak_is_incomplete(self):
        h = dict(ppg_loss_fraction=0.0, eda_loss_fraction=0.0, deadline_misses=0, loop_max_us=900, min_free_heap=1,
                 stack_hwm_bytes=1, i2c_errors=0, workload="bench")
        r = self.ev([hello(self.ref), line(1, "health", uptime_s=60.0, **h), line(2, "soak_end", uptime_s=600.0,
                                                                                 completed=False, **h)], self.manifest)
        self.assertEqual(r["tests"]["soak"]["status"], "INCOMPLETE")
        r = self.ev([hello(self.ref), line(1, "soak_end", uptime_s=7300.0, completed=True, **h)], self.manifest)
        self.assertEqual(r["tests"]["soak"]["status"], "PASS")
        h["eda_loss_fraction"] = 0.02
        r = self.ev([hello(self.ref), line(1, "soak_end", uptime_s=7300.0, completed=True, **h)], self.manifest)
        self.assertEqual(r["tests"]["soak"]["status"], "FAIL")

    def test_report_renders_without_values_invented(self):
        s = self.ev([hello(self.ref)], self.manifest)
        text = self.P.render_report(s)
        self.assertIn("NOT RUN", text)
        self.assertIn("Evidence class: **DEVICE**", text)


# ================================================================== telemetry contract
class TelemetryContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.T = _load("telemetry_contract")
        cls.schema, cls.reasons = cls.T.load_contract()
        cls.fixture = (FIXTURES / "signal_loss_during_alert.jsonl").read_text(encoding="utf-8").splitlines()

    def validate(self, lines, prov="synthetic"):
        return self.T.validate_lines(lines, self.schema, self.reasons, prov)

    def test_fixtures_pass(self):
        names = sorted(p.name for p in FIXTURES.glob("*.jsonl"))
        self.assertEqual(names, ["calibration_rejected.jsonl", "nominal_session.jsonl", "signal_loss_during_alert.jsonl"])
        for p in FIXTURES.glob("*.jsonl"):
            r = self.validate(p.read_text(encoding="utf-8").splitlines())
            self.assertEqual(r["status"], "PASS", (p.name, r["errors"][:5]))

    def test_fixtures_cover_the_states_a_frontend_must_show(self):
        recs = [json.loads(x) for p in FIXTURES.glob("*.jsonl") for x in p.read_text(encoding="utf-8").splitlines()]
        self.assertEqual({r["inference"]["state"] for r in recs}, {"not_ready", "withheld", "valid"})
        self.assertEqual({r["alert"]["state"] for r in recs}, {"none", "active", "suspended_signal_loss"})
        self.assertTrue({"valid", "rejected"} <= {r["calibration"]["state"] for r in recs})
        self.assertEqual({r["provenance"] for r in recs}, {"synthetic"})
        for r in recs:
            if r["inference"]["state"] != "valid":
                self.assertIsNone(r["score"]["logit"])

    def test_reason_names_match_firmware(self):
        hdr = (SKETCH / "inference_status.h").read_text(encoding="utf-8")
        block = re.search(r"AURALIS_REASON_NAMES\[AURALIS_R_COUNT\] = \{(.*?)\};", hdr, re.S).group(1)
        self.assertEqual(re.findall(r'"(\w+)"', block), self.reasons)

    def _mutate(self, pred, change):
        lines = list(self.fixture)
        for i, x in enumerate(lines):
            r = json.loads(x)
            if pred(r):
                change(r)
                lines[i] = json.dumps(r)
                return lines
        self.fail("no record matched")

    def test_zero_score_on_invalid_window_rejected(self):
        lines = self._mutate(lambda r: r["inference"]["state"] == "withheld", lambda r: r["score"].update(logit=0.0))
        self.assertEqual(self.validate(lines)["status"], "FAIL")

    def test_actuator_on_invalid_window_rejected(self):
        lines = self._mutate(lambda r: r["inference"]["state"] == "withheld",
                             lambda r: r["alert"].update(state="active", actuator_requested=True))
        self.assertEqual(self.validate(lines)["status"], "FAIL")

    def test_reason_names_must_match_bits(self):
        lines = self._mutate(lambda r: len(r["inference"]["reasons"]) > 1, lambda r: r["inference"]["reasons"].pop())
        self.assertEqual(self.validate(lines)["status"], "FAIL")

    def test_sequence_gap_and_nan_rejected(self):
        gap = self.fixture[:5] + self.fixture[6:]
        self.assertEqual(self.validate(gap)["status"], "FAIL")
        nan = list(self.fixture)
        nan[0] = nan[0].replace('"ppg_quality":0', '"ppg_quality":NaN')
        self.assertNotEqual(nan[0], self.fixture[0])
        self.assertEqual(self.validate(nan)["status"], "FAIL")

    def test_provenance_enforced(self):
        self.assertEqual(self.validate(self.fixture, prov="live")["status"], "FAIL")
        lines = self._mutate(lambda r: True, lambda r: r.update(provenance="device"))
        self.assertEqual(self.validate(lines, prov=None)["status"], "FAIL")


# ================================================================== build tool
class FirmwareBuildTool(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.B = _load("firmware_build")

    def test_source_set(self):
        names = [p.name for p in self.B.source_files()]
        self.assertIn("auralis_model_d.ino", names)
        self.assertIn("diagnostic_firmware.h", names)
        self.assertIn("stress_lr_D_w30.h", names)
        self.assertNotIn("README.md", names)
        self.assertFalse(any("/" in n or "\\" in n for n in names))           # test/ is not compiled
        self.assertEqual(names, sorted(names))

    def test_source_digest_ignores_line_endings_but_not_content(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            for sub, eol in (("lf", b"\n"), ("crlf", b"\r\n"), ("edit", b"\n")):
                d = tmp / sub
                d.mkdir()
                (d / "a.ino").write_bytes(eol.join([b"void setup() {}", b"void loop() {}", b""]))
                (d / "b.h").write_bytes(eol.join([b"#define X 1" if sub != "edit" else b"#define X 2", b""]))
                (d / "README.md").write_bytes(b"not compiled")
            dg = {sub: self.B.source_digest(self.B.source_files(tmp / sub))[0] for sub in ("lf", "crlf", "edit")}
            self.assertEqual(dg["lf"], dg["crlf"])
            self.assertNotEqual(dg["lf"], dg["edit"])
        finally:
            shutil.rmtree(tmp)

    def test_defines(self):
        self.assertEqual(self.B.build_defines("normal", "0123abcd"), "-DAURALIS_SOURCE_DIGEST=0x0123abcdu")
        self.assertEqual(self.B.build_defines("diagnostic", "0123abcd"),
                         "-DAURALIS_DIAGNOSTIC_BUILD=1 -DAURALIS_SOURCE_DIGEST=0x0123abcdu")
        with self.assertRaises(ValueError):
            self.B.build_defines("release", "0123abcd")

    def test_size_and_warning_parsing(self):
        text = ("x.ino:3:5: warning: unused variable 'q' [-Wunused-variable]\n"
                "Sketch uses 333964 bytes (25%) of program storage space. Maximum is 1310720 bytes.\n"
                "Global variables use 64344 bytes (19%) of dynamic memory, leaving 263336 bytes for local variables. "
                "Maximum is 327680 bytes.\n")
        self.assertEqual(self.B.parse_sizes(text), {"flash_bytes": 333964, "flash_max_bytes": 1310720,
                                                    "ram_bytes": 64344, "ram_max_bytes": 327680})
        self.assertEqual(len(self.B.count_warnings(text)), 1)
        self.assertEqual(self.B.count_warnings("Sketch uses 1 bytes"), [])

    def test_model_parameter_bytes(self):
        p = self.B.model_parameter_bytes((SKETCH / "stress_lr_D_w30.h").read_text(encoding="utf-8"))
        self.assertEqual(p["total_bytes"], 36)          # 3 weights, bias, 3 imputer medians, 2 thresholds (float32)
        self.assertEqual(p["constants"]["AURALIS_WEIGHTS"], 12)

    def test_upload_command_is_only_constructed(self):
        cmd = self.B.upload_command("arduino-cli", None, "xiao_esp32c3", "diagnostic", "COM9")
        self.assertEqual(cmd[1], "upload")
        self.assertIn("COM9", cmd)
        self.assertEqual(cmd[cmd.index("--fqbn") + 1], self.B.fqbn("xiao_esp32c3"))
        self.assertEqual(Path(cmd[cmd.index("--input-dir") + 1]).parts[-2:], ("xiao_esp32c3", "diagnostic"))
        src = (TOOLS / "firmware_build.py").read_text(encoding="utf-8")
        self.assertNotIn("run(upload_command", src)
        self.assertNotIn('"upload"]', src.replace('["upload", "--fqbn"', ""))

    def test_xiao_esp32c3_is_the_pinned_primary_board(self):
        self.assertEqual(self.B.DEFAULT_BOARD, "xiao_esp32c3")
        self.assertEqual(self.B.fqbn("xiao_esp32c3"),
                         "esp32:esp32:XIAO_ESP32C3:CDCOnBoot=default,PartitionScheme=default,CPUFreq=160,"
                         "FlashMode=qio,FlashFreq=80,FlashSize=4M,UploadSpeed=921600,DebugLevel=none,EraseFlash=none")
        x = self.B.BOARDS["xiao_esp32c3"]["expect"]
        self.assertEqual((x["build.mcu"], x["build.f_cpu"], x["build.cdc_on_boot"], x["compiler.c.cmd"]),
                         ("esp32c3", "160000000L", "1", "riscv32-esp-elf-gcc"))
        self.assertTrue(self.B.fqbn("esp32_devkit").startswith("esp32:esp32:esp32:"))
        self.assertEqual(self.B.build_dir("esp32_devkit", "normal").parts[-2:], ("esp32_devkit", "normal"))

    def test_board_property_check(self):
        good = dict(self.B.BOARDS["xiao_esp32c3"]["expect"])
        self.assertEqual(self.B.board_property_mismatches("xiao_esp32c3", good), [])
        bad = {**good, "build.f_cpu": "80000000L"}
        self.assertEqual(self.B.board_property_mismatches("xiao_esp32c3", bad),
                         [("build.f_cpu", "160000000L", "80000000L")])
        self.assertTrue(self.B.board_property_mismatches("esp32_devkit", good))       # wrong board

    def test_pin_macros_parsed(self):
        text = ('#define AURALIS_BOARD_ID "xiao_esp32c3"\n#define AURALIS_PIN_PROFILE "compile_test"\n'
                "#define AURALIS_PINS_CONFIRMED 0\n#define AURALIS_PIN_SDA 6\n#define AURALIS_PIN_SCL 7\n"
                "#define AURALIS_PIN_ALERT (-1)\n#define AURALIS_PIN_PPG_INT (-1)\n#define AURALIS_PIN_MPU_INT (-1)\n"
                "#define UNRELATED 3\n")
        p = self.B.parse_pin_macros(text)
        self.assertEqual(p, {"board": "xiao_esp32c3", "profile": "compile_test", "confirmed": False, "sda": 6,
                             "scl": 7, "alert": None, "ppg_int": None, "mpu_int": None})
        off = {"macro": "AURALIS_XIAO_ACTUATOR_CONFIRMED", "confirmed": False, "enabled": False}
        self.assertEqual(self.B.actuator_state("normal", p, off), "disabled: no alert pin configured (board_config.h)")
        self.assertIn("LOW", self.B.actuator_state("diagnostic", {**p, "alert": 3}, off))
        pinned = self.B.actuator_state("normal", {**p, "alert": 3}, off)      # a pin number alone enables nothing
        self.assertTrue(pinned.startswith("disabled: GPIO3 held LOW"), pinned)
        self.assertIn("AURALIS_XIAO_ACTUATOR_CONFIRMED=0", pinned)
        with self.assertRaises(ValueError):
            self.B.parse_pin_macros(text.replace("#define AURALIS_PIN_SCL 7\n", ""))

    def test_firmware_version_parsed(self):
        self.assertEqual(self.B.firmware_version((SKETCH / "firmware_identity.h").read_text(encoding="utf-8")), "0.4.0")


# ================================================================== board and pin configuration
def _set(text: str, macro: str, value) -> str:
    out, n = re.subn(rf"(#define {macro}\s+)\S+", lambda m: f"{m.group(1)}{value}", text, count=1)
    assert n == 1, macro
    return out


@host_compiler
class BoardConfiguration(unittest.TestCase):
    """board_config.h compiled by the host C++ compiler (syntax only) for each board macro, as shipped and with
    deliberately invalid pin assignments: every invalid one must be refused at compile time."""

    @classmethod
    def setUpClass(cls):
        from src import export_esp32
        cls.text = (SKETCH / "board_config.h").read_text(encoding="utf-8")
        cls.cc = export_esp32.find_host_compiler()
        variants = {"xiao_shipped": (cls.text, "ARDUINO_XIAO_ESP32C3"),
                    "devkit_shipped": (cls.text, "ARDUINO_ESP32_DEV"),
                    "unknown_board": (cls.text, "ARDUINO_SOME_OTHER_BOARD")}
        def xiao(**pins):
            t = _set(cls.text, "AURALIS_XIAO_WIRING_CONFIRMED", 1)
            for k, v in pins.items():
                t = _set(t, f"AURALIS_XIAO_CONFIRMED_{k}", f"({v})" if v < 0 else v)
            return t, "ARDUINO_XIAO_ESP32C3"
        variants.update({
            "xiao_confirmed_no_pins": xiao(),
            "xiao_confirmed_i2c_only": xiao(SDA=6, SCL=7),
            "xiao_confirmed_with_alert": xiao(SDA=6, SCL=7, ALERT=3, PPG_INT=4),
            "xiao_alert_gpio9_boot": xiao(SDA=6, SCL=7, ALERT=9),
            "xiao_alert_gpio8_strap": xiao(SDA=6, SCL=7, ALERT=8),
            "xiao_alert_gpio2_strap": xiao(SDA=6, SCL=7, ALERT=2),
            "xiao_alert_gpio21_boot_log": xiao(SDA=6, SCL=7, ALERT=21),
            "xiao_sda_gpio25_absent": xiao(SDA=25, SCL=7),
            "xiao_sda_gpio12_flash": xiao(SDA=12, SCL=7),
            "xiao_sda_gpio18_usb": xiao(SDA=18, SCL=7),
            "xiao_sda_equals_scl": xiao(SDA=6, SCL=6),
            "xiao_alert_on_scl": xiao(SDA=6, SCL=7, ALERT=7),
            "xiao_int_on_alert": xiao(SDA=6, SCL=7, ALERT=3, MPU_INT=3),
            "devkit_alert_input_only": (cls.text.replace("#define AURALIS_PIN_ALERT         25",
                                                         "#define AURALIS_PIN_ALERT         34", 1), "ARDUINO_ESP32_DEV"),
        })
        assert variants["devkit_alert_input_only"][0] != cls.text
        cls.result = cls._compile_all(variants)

    @classmethod
    def _compile_all(cls, variants: dict) -> dict:
        tmp = Path(tempfile.mkdtemp())
        try:
            for name, (text, macro) in variants.items():
                d = tmp / name
                d.mkdir()
                (d / "board_config.h").write_text(text, encoding="utf-8")
                (d / "check.cpp").write_text('#include "board_config.h"\nint main() { return AURALIS_PIN_SDA; }\n',
                                             encoding="utf-8")
            res = {}
            if cls.cc[0] == "msvc":                                  # one batch: vcvars is slow to load
                lines = ["@echo off"] + ([f'call "{cls.cc[1]}" >nul'] if cls.cc[1] else [])
                for name, (_, macro) in variants.items():
                    d = tmp / name
                    lines.append(f'cl /nologo /std:c++17 /W4 /WX /Zs /TP /D{macro} "{d / "check.cpp"}" >"{d / "log.txt"}" 2>&1')
                    lines.append(f"echo RESULT {name} %ERRORLEVEL%")
                (tmp / "run.bat").write_text("\r\n".join(lines) + "\r\n", encoding="ascii")
                out = subprocess.run(["cmd", "/c", str(tmp / "run.bat")], capture_output=True, text=True).stdout
                for m in re.finditer(r"RESULT (\w+) (\d+)", out):
                    log = (tmp / m.group(1) / "log.txt").read_text(encoding="utf-8", errors="replace")
                    res[m.group(1)] = (int(m.group(2)) == 0, log)
            else:
                cxx = shutil.which("g++" if cls.cc[0] == "gcc" else "clang++")
                for name, (_, macro) in variants.items():
                    r = subprocess.run([cxx, "-std=c++17", "-fsyntax-only", "-Wall", "-Wextra", "-Werror",
                                        f"-D{macro}", str(tmp / name / "check.cpp")], capture_output=True, text=True)
                    res[name] = (r.returncode == 0, r.stdout + r.stderr)
            return res
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_shipped_profiles_compile(self):
        for name in ("xiao_shipped", "devkit_shipped", "xiao_confirmed_i2c_only", "xiao_confirmed_with_alert"):
            ok, log = self.result[name]
            self.assertTrue(ok, (name, log))

    def test_invalid_configurations_are_refused(self):
        refused = [n for n in self.result if n not in ("xiao_shipped", "devkit_shipped", "xiao_confirmed_i2c_only",
                                                      "xiao_confirmed_with_alert")]
        self.assertEqual(len(refused), 13)
        for name in refused:                 # refused by a pin rule (static_assert / #error), not another error
            ok, log = self.result[name]
            self.assertFalse(ok, name)
            self.assertRegex(log, r"C2338|C1189|static assert|#error|static_assert", (name, log))

    def test_shipped_xiao_profile_is_compile_test_with_actuator_disabled(self):
        t = self.text
        confirmed = int(re.search(r"#define AURALIS_XIAO_WIRING_CONFIRMED (\d)", t).group(1))
        compile_test = t[t.index('#define AURALIS_PIN_PROFILE       "compile_test"'):t.index("#elif defined(ARDUINO_ESP32_DEV)")]
        self.assertRegex(compile_test, r"#define AURALIS_PIN_ALERT\s+\(-1\)")
        self.assertRegex(compile_test, r"#define AURALIS_PINS_CONFIRMED\s+0")
        if not confirmed:                     # until the teammate confirms the wiring, no actuator pin anywhere
            self.assertRegex(t, r"#define AURALIS_XIAO_CONFIRMED_ALERT\s+\(-1\)")


# ================================================================== actuator status in the build manifest
@host_compiler
class ActuatorManifest(unittest.TestCase):
    """The manifest's actuator fields, from the real board_config.h through the host preprocessor (as shipped and
    with the one-line edits that confirm an actuator), for both boards and both build modes."""

    @classmethod
    def setUpClass(cls):
        from src import export_esp32
        cls.B = _load("firmware_build")
        text = (SKETCH / "board_config.h").read_text(encoding="utf-8")
        wired = _set(_set(_set(_set(text, "AURALIS_XIAO_WIRING_CONFIRMED", 1), "AURALIS_XIAO_CONFIRMED_SDA", 6),
                          "AURALIS_XIAO_CONFIRMED_SCL", 7), "AURALIS_XIAO_CONFIRMED_ALERT", 3)
        led = text.replace("#define AURALIS_DEVKIT_ACTUATOR_CONFIRMED 0", "#define AURALIS_DEVKIT_ACTUATOR_CONFIRMED 1")
        flag_only = text.replace("#define AURALIS_XIAO_ACTUATOR_CONFIRMED 0", "#define AURALIS_XIAO_ACTUATOR_CONFIRMED 1")
        confirmed = wired.replace("#define AURALIS_XIAO_ACTUATOR_CONFIRMED 0", "#define AURALIS_XIAO_ACTUATOR_CONFIRMED 1")
        assert led != text and flag_only != text and confirmed != wired
        dev, xiao = ("esp32_devkit", "ARDUINO_ESP32_DEV"), ("xiao_esp32c3", "ARDUINO_XIAO_ESP32C3")
        cls.variants = {"devkit_default": (text, *dev), "devkit_led": (led, *dev), "xiao_default": (text, *xiao),
                        "xiao_flag_only": (flag_only, *xiao), "xiao_wired": (wired, *xiao),
                        "xiao_confirmed": (confirmed, *xiao)}
        cc = export_esp32.find_host_compiler()
        tmp = Path(tempfile.mkdtemp())
        try:
            lines = ["@echo off"] + ([f'call "{cc[1]}" >nul'] if cc[0] == "msvc" and cc[1] else [])
            for name, (header, _, macro) in cls.variants.items():
                d = tmp / name
                d.mkdir()
                (d / "board_config.h").write_text(header, encoding="utf-8")
                (d / "probe.cpp").write_text(cls.B.ACTUATOR_PROBE, encoding="utf-8")
                lines.append(f'cl /nologo /std:c++17 /EP /TP /D{macro} /I"{d}" "{d / "probe.cpp"}" >"{d / "out.txt"}" 2>nul')
            if cc[0] == "msvc":
                (tmp / "run.bat").write_text("\r\n".join(lines) + "\r\n", encoding="ascii")
                subprocess.run(["cmd", "/c", str(tmp / "run.bat")], capture_output=True, text=True)
            else:
                cxx = shutil.which("g++" if cc[0] == "gcc" else "clang++")
                for name, (_, _, macro) in cls.variants.items():
                    d = tmp / name
                    with open(d / "out.txt", "w", encoding="utf-8") as f:
                        subprocess.run([cxx, "-std=c++17", "-E", "-P", f"-D{macro}", f"-I{d}", str(d / "probe.cpp")],
                                       stdout=f, check=True)
            cls.probe = {n: cls.B.parse_actuator_probe((tmp / n / "out.txt").read_text(errors="replace"), v[1])
                         for n, v in cls.variants.items()}
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    PIN = {"devkit_default": 25, "devkit_led": 25, "xiao_default": None, "xiao_flag_only": None, "xiao_wired": 3,
           "xiao_confirmed": 3}

    def cfg(self, variant, mode):
        return self.B.actuator_config(mode, {"alert": self.PIN[variant]}, self.probe[variant])

    def test_confirmation_and_permission_read_from_the_header(self):
        got = {n: (p["macro"].split("_")[1], p["confirmed"], p["enabled"]) for n, p in self.probe.items()}
        self.assertEqual(got, {"devkit_default": ("DEVKIT", False, False), "devkit_led": ("DEVKIT", True, True),
                               "xiao_default": ("XIAO", False, False), "xiao_flag_only": ("XIAO", True, False),
                               "xiao_wired": ("XIAO", False, False), "xiao_confirmed": ("XIAO", True, True)})

    def test_only_a_confirmed_normal_build_may_drive_the_pin(self):
        for variant in self.PIN:
            for mode in self.B.MODES:
                with self.subTest(variant=variant, mode=mode):
                    c = self.cfg(variant, mode)
                    allowed = mode == "normal" and variant in ("devkit_led", "xiao_confirmed")
                    self.assertEqual((c["firmware_may_drive"], c["gpio"], c["build_mode"]), (allowed, self.PIN[variant], mode))
                    self.assertEqual(c["physical_verification"], "not performed by this tool")
                    state = self.B.actuator_state(mode, {"alert": self.PIN[variant]}, self.probe[variant])
                    self.assertEqual(state.startswith("disabled"), not allowed, state)
                    self.assertNotIn("enabled on GPIO", state)

    def test_default_devkit_reports_gpio25_held_low(self):
        state = self.B.actuator_state("normal", {"alert": 25}, self.probe["devkit_default"])
        self.assertEqual(state, "disabled: GPIO25 held LOW (AURALIS_DEVKIT_ACTUATOR_CONFIRMED=0)")

    def test_led_variant_names_the_flag_and_claims_no_physical_check(self):
        state = self.B.actuator_state("normal", {"alert": 25}, self.probe["devkit_led"])
        for part in ("GPIO25", "compile-time", "AURALIS_DEVKIT_ACTUATOR_CONFIRMED=1", "not verified"):
            self.assertIn(part, state)

    def test_incomplete_probe_output_is_refused(self):
        with self.assertRaises(ValueError):
            self.B.parse_actuator_probe("auralis_probe enabled 0\n", "esp32_devkit")


# ================================================================== static safety checks on the sketch
class DiagnosticBuildSafety(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ino = (SKETCH / "auralis_model_d.ino").read_text(encoding="utf-8")
        cls.diag = (SKETCH / "diagnostic_firmware.h").read_text(encoding="utf-8")

    def test_actuator_only_through_set_alert_output(self):
        writes = re.findall(r"digitalWrite\(PIN_ALERT, ([^)]*)\)", self.ino)
        self.assertEqual(sorted(writes), ["HIGH"] + ["LOW"] * 4)                  # one HIGH path only
        self.assertIn("static void actPinHigh() { digitalWrite(PIN_ALERT, HIGH); }", self.ino)
        # two mutually exclusive backends (#if AURALIS_ACTUATOR_PWM: Rev C motor; #else: GPIO): one definition each,
        # and the only other reference is the HAL table
        self.assertEqual(len(re.findall(r"static void actPinHigh\(\)", self.ino)), 2)
        self.assertEqual(len(re.findall(r"\bactPinHigh\b", self.ino)), 3)
        self.assertEqual(len(re.findall(r"\bactPinHigh\b(?!\(\))", self.ino)), 1)   # the HAL; never called directly
        # PWM backend: the only path that routes the pin to the LEDC signal (energising) is inside actPinHigh; the off
        # path writes the latch LOW and then routes the pin back to the plain GPIO output
        self.assertEqual(self.ino.count("sig_out0_idx"), 1)
        pwm_high = re.search(r"static void actPinHigh\(\) \{\n(.*?)\n\}", self.ino, re.S).group(1)
        self.assertIn("sig_out0_idx", pwm_high)
        pwm_low = re.search(r"static void actPinLow\(\) \{\n(.*?)\n\}", self.ino, re.S).group(1)
        self.assertLess(pwm_low.index("gpio_set_level((gpio_num_t)PIN_ALERT, 0)"), pwm_low.index("SIG_GPIO_OUT_IDX"))
        body = re.search(r"static inline void setAlertOutput\(bool on\) \{(.*?)\n\}", self.ino, re.S).group(1)
        no_pin, rest = body.split("#elif AURALIS_DIAGNOSTIC_BUILD || !AURALIS_ACTUATOR_ENABLED")
        held_branch, normal_branch = rest.split("#else")
        self.assertIn("#if AURALIS_PIN_ALERT < 0", no_pin)          # no configured pin: nothing is driven
        self.assertNotIn("digitalWrite", no_pin)
        self.assertIn("digitalWrite(PIN_ALERT, LOW)", held_branch)  # diagnostic build or unconfirmed actuator
        self.assertNotIn("HIGH", held_branch)
        self.assertIn("ao_set(&ACT, on,", normal_branch)            # only through the fail-closed output stage
        self.assertNotIn("digitalWrite", normal_branch)
        # the off-timer is armed before the pin goes HIGH, and a timer that did not arm means never HIGH
        ao = (SKETCH / "actuator_output.h").read_text(encoding="utf-8")
        self.assertEqual(ao.count("h->pin_high()"), 1)
        arm, high = ao.index("h->timer_start(max_on_us)"), ao.index("h->pin_high()")
        self.assertLess(arm, high)
        self.assertRegex(ao[arm:high], r"if \(rc != 0\)[\s\S]*return;")
        cap = re.search(r"static void actuatorCapExpired\(void \*arg\) \{(.*?)\n\}", self.ino, re.S).group(1)
        self.assertIn("ao_timer_expired(&ACT)", cap)
        self.assertNotRegex(ao, r"digitalWrite|pinMode|delay\(|while\s*\(")
        self.assertIn("#if AURALIS_PIN_ALERT >= 0 && AURALIS_ACTUATOR_ENABLED && !AURALIS_DIAGNOSTIC_BUILD", self.ino)
        # every command comes from the alert manager (or is an explicit off)
        calls = re.findall(r"setAlertOutput\(([^;]*)\);", self.ino + self.diag)
        self.assertTrue(calls)
        for c in calls:
            self.assertIn(c, ("false", "am_service(&AM, &c, nowMs) != 0"), c)
        self.assertNotRegex(self.ino, r"% 8\) == 0")                # no calibration blink on the actuator pin
        init = re.search(r"static inline void alertOutputInit\(\) \{(.*?)\n\}", self.ino, re.S).group(1)
        self.assertNotIn("HIGH", init)
        self.assertIn("#if AURALIS_PIN_ALERT >= 0", init)
        self.assertEqual(self.ino.count("pinMode(PIN_ALERT"), 1)      # only in alertOutputInit
        self.assertNotIn("digitalWrite", self.diag)
        self.assertNotIn("pinMode", self.diag)
        self.assertNotIn("gpio_set_level", self.diag)
        # direct GPIO writes in the sketch: the PWM backend's actPinLow (PIN_ALERT, LOW only) and the Rev C EDA
        # excitation HAL (a generic pin used only through edx_hal; board_config.h asserts the EXC/RET pins are distinct
        # from the motor pin). Nothing else, and never PIN_ALERT HIGH.
        writes = re.findall(r"gpio_set_level\(\(gpio_num_t\)(\w+),\s*([^;]*?)\);", self.ino)
        self.assertEqual(sorted(p for p, _ in writes), ["PIN_ALERT", "pin"], writes)
        self.assertIn(("PIN_ALERT", "0"), writes)
        self.assertIn("static const edx_hal", self.ino)

    def test_actuator_pin_driven_low_first_in_setup(self):
        setup = re.search(r"void setup\(\) \{\n(.*?)\n\}", self.ino, re.S).group(1)
        self.assertEqual(setup.strip().splitlines()[0].strip(), "alertOutputInit();")

    def test_pins_only_from_board_config(self):
        self.assertIn('#include "board_config.h"', self.ino)
        self.assertIn("const int PIN_SDA = AURALIS_PIN_SDA, PIN_SCL = AURALIS_PIN_SCL;", self.ino)
        self.assertIn("const int PIN_ALERT = AURALIS_PIN_ALERT;", self.ino)
        self.assertNotRegex(self.ino, r"PIN_\w+\s*=\s*\d")
        self.assertIn("Wire.begin(PIN_SDA, PIN_SCL)", self.ino)

    def test_usb_cdc_never_blocks_the_normal_build(self):
        setup = re.search(r"void setup\(\) \{\n(.*?)\n\}", self.ino, re.S).group(1)
        normal = setup.split("#else", 1)[1]
        self.assertIn("#if ARDUINO_USB_CDC_ON_BOOT", normal)
        self.assertIn("Serial.setTxTimeoutMs(0);", normal)

    def test_diagnostic_timer_is_checked_and_architecture_neutral(self):
        self.assertNotIn('"ccount"', self.diag)
        self.assertIn('#define DV_TIMER_NAME "riscv_pccr"', self.diag)
        bench = re.search(r"static long runBenchmarks\(\) \{(.*?)\n\}", self.diag, re.S).group(1)
        self.assertLess(bench.index("emitTimerCheck()"), bench.index("dv_run_benchmarks"))
        self.assertNotIn("Serial", re.search(r"static void emitTimerCheck\(\) \{(.*?)dv_begin", self.diag, re.S).group(1))
        live = re.search(r"static bool liveRun\(uint32_t durMs\) \{(.*?)\n\}", self.diag, re.S).group(1)
        self.assertIn("liveStep()", live)
        self.assertNotIn("pipelineStep(false)", self.diag.replace("static void liveStep() {\n  pipelineStep(false);", ""))

    def test_diagnostic_code_only_in_diagnostic_build(self):
        tail = self.ino[self.ino.rindex("#if AURALIS_DIAGNOSTIC_BUILD"):]
        self.assertIn('#include "diagnostic_firmware.h"', tail)
        self.assertEqual(self.ino.count('#include "diagnostic_firmware.h"'), 1)

    def test_eda_samples_pushed_in_time_order(self):
        self.assertIn("eda_tick_poll(&edaClock", self.ino)
        self.assertNotRegex(self.ino, r"tick\s*-\s*\(int64_t\)k")             # the old out-of-order timestamps
        self.assertRegex(self.ino, r"tick \+ \(int64_t\)k \* EDA_TICK_US")
        step = self.ino[self.ino.index("void edaTickStep"):self.ino.index("void pipelineStep")]
        self.assertLess(step.index("pushEdaSample(&s, tick"), step.index("pushEdaSample(&bad"))
        loop_step = re.search(r"void pipelineStep\(bool readCommands\) \{(.*?)\n\}", self.ino, re.S).group(1)
        self.assertLess(loop_step.index("edaTickStep(now)"), loop_step.index("reliabilityService("))
        self.assertNotIn("return", loop_step)                       # the reliability service runs on every loop

    def test_every_window_updates_the_actuator(self):
        push = re.search(r"void pushEdaSample\(.*?\n\}", self.ino, re.S).group(0)
        self.assertIn("rel_note_eda_sample(&REL, &IP", push)       # every sample, valid or not
        self.assertLess(push.index("rel_on_window("), push.index("am_on_window("))
        self.assertLess(push.index("am_on_window("), push.index("reliabilityService("))
        svc = re.search(r"void reliabilityService\(int64_t nowUs\) \{(.*?)\n\}", self.ino, re.S).group(1)
        self.assertLess(svc.index("rel_service("), svc.index("am_service("))
        self.assertIn("setAlertOutput(am_service(&AM, &c, nowMs) != 0)", svc)
        self.assertIn("watchdogService(nowMs)", svc)
        self.assertNotRegex(self.ino, r"ip_push_eda\(&IP[^;]*\)\s*\)\s*report\(st\);")

    def test_missing_sensor_never_halts_and_recovery_is_bounded(self):
        self.assertNotIn("while (true)", self.ino)
        self.assertNotIn("Halting", self.ino)
        ppg = re.search(r"void ppgService\(int64_t now\) \{(.*?)\n\}", self.ino, re.S).group(1)
        self.assertIn("rsh_recovery_due(&REL.ppg", ppg)
        self.assertLess(ppg.index("pw_mark(&PW, PW_CP_PPG_SERVICE"), ppg.index("rsh_recovery_due"))   # progress, not health
        ads = re.search(r"void adsService\(int64_t now\) \{(.*?)\n\}", self.ino, re.S).group(1)
        self.assertIn("rsh_recovery_due(&REL.eda", ads)

    def test_task_watchdog_user_fed_only_on_progress(self):
        both = self.ino + self.diag
        self.assertIn('esp_task_wdt_add_user("auralis_progress", &wdtUser)', self.ino)
        self.assertEqual(both.count("esp_task_wdt_reset_user("), 1)
        svc = re.search(r"void watchdogService\(uint32_t nowMs\) \{(.*?)\n\}", self.ino, re.S).group(1)
        self.assertIn("int ok = pw_check(&PW, nowMs);", svc)
        self.assertIn("if (ok && wdtSubscribed) esp_task_wdt_reset_user(wdtUser);", svc)
        for f in ("esp_task_wdt_init", "esp_task_wdt_reconfigure", "esp_task_wdt_deinit", "esp_task_wdt_reset",
                  "esp_task_wdt_add", "enableLoopWDT", "disableLoopWDT"):
            self.assertNotRegex(both, rf"\b{f}\s*\(")                # the pinned TWDT configuration is not changed
        diag_loop = re.search(r"void diagLoop\(\) \{(.*?)\n\}", self.diag, re.S).group(1)
        self.assertIn("if (liveActive) { liveActive = false; watchdogStop(); }", diag_loop)
        live = re.search(r"static void liveReset\(\) \{(.*?)\n\}", self.diag, re.S).group(1)
        self.assertIn("watchdogStart(PW_CP_ACQUISITION)", live)


if __name__ == "__main__":
    unittest.main()
