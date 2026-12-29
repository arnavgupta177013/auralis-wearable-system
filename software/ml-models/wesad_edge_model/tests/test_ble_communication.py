"""
Tests for the BLE communication subsystem (firmware/esp32/auralis_model_d/ble_protocol.h, ble_records.h, ble_link.h,
ble_transport_esp32.h and the sketch glue) and the host reference client (software/ble-reference-client).

    BleHostGroups       host-compiled C checks (test/ble_tests.c): framing / CRC, fragmentation and bounded
                        reassembly at every MTU, randomized malformed input, connection lifecycle and security policy
                        on a simulated transport, command authorization, integration with the production reliability
                        and alert managers (local behaviour identical with BLE failed / connected / dropping)
    BleGoldenVectors    the committed vectors equal what the C encoder produces; the Python decoder decodes each one
                        to its expected values (and rejects the invalid ones with the expected error)
    BleSerialParity     BLE messages and serial JSON records built from the same state carry the same information:
                        the decoded canonical records equal the serial records and pass the v1 contract validators
    BleNameTables       wire code tables == firmware name tables == schema enums == Python decoder tables;
                        the GATT registry == ble_protocol.h
    BleReferenceClient  Python reassembly rules, simulated transport with loss / duplication / reordering, commands
    BleStaticSafety     the BLE code never touches the actuator, GPIO, watchdog or safety state; state-changing
                        commands reach only the existing paths; advertising carries no data; defaults are off
    BleBuildTool        firmware_build.py --ble (separate build folder, manifest block, warning classification)

Host simulation and static checks only. Nothing here shows that the ESP32 BLE stack, the radio, pairing,
encryption or a phone / PC client behave as configured: physical results stay NOT RUN (hardware validation guide,
BLE section).

Regenerate the golden vectors after an intentional protocol change:
    python -m tests.test_ble_communication --write-vectors
"""

import importlib.util
import json
import random
import re
import subprocess
import sys
import unittest
from pathlib import Path

from tests import embedded_build as EB
from tests.prerequisites import host_compiler

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[2]
FW = EB.FIRMWARE
TOOLS = REPO / "firmware" / "esp32" / "tools"
CLIENT = REPO / "software" / "ble-reference-client"
VECTORS = REPO / "firmware" / "esp32" / "verification" / "ble_protocol_vectors_v1.json"
# Byte-exact copy of the protocol 1.0 vectors (firmware 0.4.0, retired provisional board profile): never regenerated.
VECTORS_1_0 = REPO / "firmware" / "esp32" / "verification" / "ble_protocol_vectors_v1_0_historical.json"
# Byte-exact copy of the protocol 1.1 vectors (firmware 0.5.0, retired perfboard P1 profile): never regenerated.
VECTORS_1_1 = REPO / "firmware" / "esp32" / "verification" / "ble_protocol_vectors_v1_1_historical.json"
# Byte-exact copy of the protocol 1.2 vectors (firmware 0.6.0, retired as-designed P4 pin map): never regenerated.
VECTORS_1_2 = REPO / "firmware" / "esp32" / "verification" / "ble_protocol_vectors_v1_2_historical.json"
# LF bytes (pinned by .gitattributes, so that the digests verify under any core.autocrlf setting)
HISTORICAL_SHA256 = {VECTORS_1_0: "63deae7e1a30da774714e4ad17970e6ffad9bce1f7fd5519f2384bde891a4928",
                     VECTORS_1_1: "08e9ad3849d5c945074e228fabf56d2f6c68a02a2e468761b6f4bacec352517b",
                     VECTORS_1_2: "bea3a4e93f780bc766a4deeb296ba9facfc4b40cfbd424354ab861cfe68354bc"}
REGISTRY = REPO / "documentation" / "system-architecture" / "telemetry" / "ble-gatt-registry-v1.json"
TM_SCHEMA = REPO / "documentation" / "system-architecture" / "telemetry" / "telemetry-v1.schema.json"
DS_SCHEMA = REPO / "documentation" / "system-architecture" / "telemetry" / "device-status-v1.schema.json"
BLE_HEADERS = ("ble_protocol.h", "ble_records.h", "ble_link.h")

if str(CLIENT) not in sys.path:
    sys.path.insert(0, str(CLIENT))
from auralis_ble import protocol as P            # noqa: E402
from auralis_ble import simulated as S           # noqa: E402
from auralis_ble.session import ClientSession    # noqa: E402
from auralis_ble.vectors import check_vector     # noqa: E402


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


def _code_only(text: str) -> str:
    """C source without comments and string literals (names in tables are data, not calls)."""
    text = re.sub(r"/\*.*?\*/|//[^\n]*", "", text, flags=re.S)
    return re.sub(r'"(?:\\.|[^"\\])*"', '""', text)


def _exe():
    return EB.compile_c(FW / "test" / "ble_tests.c", "ble_tests")


def _run(exe, arg: str) -> str:
    r = subprocess.run([str(exe), arg], capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        raise AssertionError(f"ble_tests {arg} exited {r.returncode}: {r.stdout[-2000:]}{r.stderr}")
    return r.stdout


def generate_vectors(exe) -> dict:
    vecs = [json.loads(ln[4:]) for ln in _run(exe, "vectors").splitlines() if ln.startswith("VEC ")]
    return {"schema": "auralis.ble-protocol-vectors", "version": 1, "protocol_version": f"{P.PROTO_MAJOR}.{P.PROTO_MINOR}",
            "generator": "firmware/esp32/auralis_model_d/test/ble_tests.c (vectors), C encoder of the firmware",
            "note": "SYNTHETIC records (flag 0x01) built from host fixtures; never measurements",
            "vectors": vecs}


def _same(a, b, path="$") -> list:
    """Differences between a serial JSON value and a decoded canonical value (floats compared as float32)."""
    if isinstance(a, dict) and isinstance(b, dict):
        out = [f"{path}: keys {sorted(set(a) ^ set(b))}"] if set(a) != set(b) else []
        for k in sorted(set(a) & set(b)):
            out += _same(a[k], b[k], f"{path}.{k}")
        return out
    if isinstance(a, list) and isinstance(b, list):
        return [] if a == b else [f"{path}: {a!r} != {b!r}"]
    if isinstance(a, bool) or isinstance(b, bool) or a is None or b is None:
        return [] if a is b else [f"{path}: {a!r} != {b!r}"]
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        if isinstance(a, int) and isinstance(b, int):
            return [] if a == b else [f"{path}: {a} != {b}"]
        return [] if P.f32_value(float(a)) == P.f32_value(float(b)) else [f"{path}: {a!r} != {b!r}"]
    return [] if a == b else [f"{path}: {a!r} != {b!r}"]


# ======================================================================================================== C groups
@host_compiler
class BleHostGroups(unittest.TestCase):
    # exact number of CHECK statements per group (a smaller count means checks were silently skipped)
    MIN_CHECKS = {"protocol": 21, "fragment": 23, "fuzz": 4, "link": 57, "commands": 25, "integration": 8}

    @classmethod
    def setUpClass(cls):
        cls.exe = _exe()

    def _group(self, g):
        r = EB.run_groups(self.exe, g)
        self.assertFalse(r["fail"], "\n".join(f"{n}: {d}" for n, d in r["fail"]))
        self.assertEqual(r["returncode"], 0, r["stdout"][-2000:] + r["stderr"])
        self.assertGreaterEqual(len(r["pass"]), self.MIN_CHECKS[g], f"only {len(r['pass'])} checks ran in group {g}")
        return r

    def test_framing_crc_and_record_encoding(self):
        self._group("protocol")

    def test_fragmentation_and_bounded_reassembly(self):
        self._group("fragment")

    def test_randomized_malformed_input(self):
        r = self._group("fuzz")
        self.assertTrue(any(i.startswith("fuzz pushes 20000") for i in r["info"]), r["info"])

    def test_link_lifecycle_security_and_scheduling(self):
        self._group("link")

    def test_command_authorization(self):
        self._group("commands")

    def test_integration_with_reliability_and_alert_managers(self):
        self._group("integration")


# ======================================================================================================== vectors
class BleGoldenVectors(unittest.TestCase):
    def test_python_decoder_matches_every_vector(self):
        doc = json.loads(VECTORS.read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(doc["vectors"]), 20)
        names = {v["name"] for v in doc["vectors"]}
        for need in ("inference_valid", "inference_withheld", "inference_missing_fields", "status_calibrating",
                     "status_power_interlock", "status_faults_latched", "status_maximum_size", "event_alert_activated",
                     "command_prohibited_actuator_on", "session_start_after_gap", "unknown_message_type",
                     "unsupported_major_version", "crc_mismatch"):
            self.assertIn(need, names)
        for v in doc["vectors"]:
            with self.subTest(vector=v["name"]):
                self.assertEqual(check_vector(v), [])

    def test_protocol_1_0_records_still_decode(self):
        """Backward compatibility: the current decoder decodes every 1.0 vector exactly as before (codes never reused)."""
        doc = json.loads(VECTORS_1_0.read_text(encoding="utf-8"))
        self.assertEqual(doc["protocol_version"], "1.0")
        for v in doc["vectors"]:
            with self.subTest(vector=v["name"]):
                self.assertEqual(check_vector(v), [])
        status = next(v for v in doc["vectors"] if v["name"] == "status_calibrating")
        self.assertEqual(status["expect"]["board"], "xiao_esp32c3_revc")
        m = P.parse_message(bytes.fromhex(status["hex"]))
        self.assertEqual((m.major, m.minor), (1, 0))
        self.assertEqual(P.decode(m)["hardware"]["board"], "xiao_esp32c3_revc")

    def test_protocol_1_1_records_still_decode(self):
        """Backward compatibility: every 1.1 vector (perfboard P1 firmware 0.5.0) decodes exactly as before. Decoding
        is not admission: the backend refuses the retired P1 identity (retired_hardware_profile)."""
        doc = json.loads(VECTORS_1_1.read_text(encoding="utf-8"))
        self.assertEqual(doc["protocol_version"], "1.1")
        for v in doc["vectors"]:
            with self.subTest(vector=v["name"]):
                self.assertEqual(check_vector(v), [])
        status = next(v for v in doc["vectors"] if v["name"] == "status_calibrating")
        self.assertEqual(status["expect"]["board"], "xiao_esp32c3_p1")
        m = P.parse_message(bytes.fromhex(status["hex"]))
        self.assertEqual((m.major, m.minor), (1, 1))
        self.assertEqual(P.decode(m)["hardware"]["board"], "xiao_esp32c3_p1")

    def test_protocol_1_2_records_still_decode(self):
        """Backward compatibility: every 1.2 vector (as-designed P4 pin map, firmware 0.6.0) decodes exactly as before.
        Decoding is not admission: the backend refuses the retired code 4 identity (retired_hardware_profile)."""
        doc = json.loads(VECTORS_1_2.read_text(encoding="utf-8"))
        self.assertEqual(doc["protocol_version"], "1.2")
        for v in doc["vectors"]:
            with self.subTest(vector=v["name"]):
                self.assertEqual(check_vector(v), [])
        status = next(v for v in doc["vectors"] if v["name"] == "status_calibrating")
        self.assertEqual(status["expect"]["board"], "xiao_esp32c3_p4")
        m = P.parse_message(bytes.fromhex(status["hex"]))
        self.assertEqual((m.major, m.minor), (1, 2))
        d = P.decode(m)
        self.assertEqual((d["hardware"]["board"], d["hardware"]["power"]["battery_state"]), ("xiao_esp32c3_p4", "ok"))

    def test_historical_vector_files_are_byte_exact(self):
        import hashlib
        for path, digest in HISTORICAL_SHA256.items():
            with self.subTest(path.name):
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)

    def test_as_built_codes_are_new_and_old_codes_unchanged(self):
        self.assertEqual((P.PROTO_MAJOR, P.PROTO_MINOR), (1, 3))
        self.assertEqual(P.BOARD[:5], ["esp32_devkit", "xiao_esp32c3", "xiao_esp32c3_revc", "xiao_esp32c3_p1", "xiao_esp32c3_p4"])
        self.assertEqual(P.HW_REVISION[:5], ["breadboard_v0.3", "generic", "rev_c", "perfboard_p1", "perfboard_p4"])
        self.assertEqual((P.BOARD.index("xiao_esp32c3_p4_as_built"), P.HW_REVISION.index("perfboard_p4_as_built")), (5, 5))
        self.assertEqual((len(P.BOARD), len(P.HW_REVISION)), (6, 6))
        # battery and interlock tables: additive only (existing codes and bits keep their meaning)
        self.assertEqual(P.BATTERY, ["not_sensed", "unknown", "ok", "low", "recovering", "not_fitted"])
        self.assertEqual(P.INTERLOCK, ["not_sensed", "usb_present", "usb_unknown", "usb_settling", "battery_unknown",
                                       "battery_low", "battery_not_fitted"])
        doc = json.loads(VECTORS.read_text(encoding="utf-8"))
        self.assertEqual(doc["protocol_version"], "1.3")
        boards = {v["expect"].get("board") for v in doc["vectors"]}
        self.assertIn("xiao_esp32c3_p4_as_built", boards)
        for retired in ("xiao_esp32c3_p4", "xiao_esp32c3_p1", "xiao_esp32c3_revc"):
            self.assertNotIn(retired, boards)

    def test_as_built_status_reports_battery_not_fitted_never_a_value(self):
        """The as-built board has no battery divider: battery_mv is null (never 0 or a substitute), the state is
        not_fitted (not unknown, not low) and the interlock is held with the battery_not_fitted reason."""
        for name in ("status_power_interlock", "status_battery_not_fitted"):
            with self.subTest(vector=name):
                d = P.decode(self._vector(name))
                pw = d["hardware"]["power"]
                self.assertEqual(d["hardware"]["board"], "xiao_esp32c3_p4_as_built")
                self.assertIsNone(pw["battery_mv"])
                self.assertEqual(pw["battery_state"], "not_fitted")
                self.assertIn("battery_not_fitted", pw["interlock"])
                self.assertNotIn("battery_unknown", pw["interlock"])
                self.assertNotIn("battery_low", pw["interlock"])
                self.assertTrue(pw["interlock_active"])

    # ---- version compatibility matrix (documented in ble-communication-protocol.md, section 5)
    def _vector(self, name, path=VECTORS):
        v = next(v for v in json.loads(path.read_text(encoding="utf-8"))["vectors"] if v["name"] == name)
        return P.parse_message(bytes.fromhex(v["hex"]))

    def _device_info_with(self, board, hw_revision):
        """The device_info vector (generic XIAO, codes 1 / 1 at body offsets 25 / 26) re-encoded with other codes."""
        m = self._vector("device_info")
        self.assertEqual((m.body[25], m.body[26]), (1, 1))
        body = bytearray(m.body); body[25] = board; body[26] = hw_revision
        return P.parse_message(P.build_message(m.type, bytes(body), m.t_ms, m.flags, minor=m.minor))

    def test_historical_1_0_client_rejects_later_identity_explicitly(self):
        """A 1.0 client (code tables of length 3) reading P1, P4 or as-built P4 firmware: an explicit ProtocolError naming
        the unknown code, never a misidentified board; records without an identity code still decode."""
        from unittest import mock
        with mock.patch.object(P, "BOARD", P.BOARD[:3]), mock.patch.object(P, "HW_REVISION", P.HW_REVISION[:3]):
            for name, m, code in (("status_power_interlock_as_built", self._vector("status_power_interlock"), 5),
                                  ("device_info_p1", self._device_info_with(3, 3), 3),
                                  ("device_info_p4", self._device_info_with(4, 4), 4),
                                  ("device_info_as_built", self._device_info_with(5, 5), 5)):
                with self.subTest(record=name):
                    with self.assertRaises(P.ProtocolError) as cm:
                        P.decode(m)
                    self.assertIn(f"code {code} unknown", str(cm.exception))
            identity = {"device_info", "status_calibrating", "status_power_interlock", "status_battery_not_fitted",
                        "status_faults_latched", "status_maximum_size"}
            for v in json.loads(VECTORS.read_text(encoding="utf-8"))["vectors"]:
                if v["name"] in identity or "error" in v["expect"]:
                    continue
                with self.subTest(unaffected=v["name"]):
                    self.assertEqual(check_vector(v), [])

    def test_historical_1_1_client_rejects_later_identity_explicitly(self):
        """A 1.1 client (code tables of length 4) reading P4 or as-built P4 firmware: an explicit ProtocolError naming
        the unknown code, never a misidentified board (in particular never 'xiao_esp32c3_p1')."""
        from unittest import mock
        with mock.patch.object(P, "BOARD", P.BOARD[:4]), mock.patch.object(P, "HW_REVISION", P.HW_REVISION[:4]):
            for name, m, code in (("device_info_p4", self._device_info_with(4, 4), 4),
                                  ("device_info_as_built", self._device_info_with(5, 5), 5),
                                  ("status_power_interlock_as_built", self._vector("status_power_interlock"), 5)):
                with self.subTest(record=name):
                    with self.assertRaises(P.ProtocolError) as cm:
                        P.decode(m)
                    self.assertIn(f"code {code} unknown", str(cm.exception))

    def test_historical_1_2_client_rejects_as_built_identity_explicitly(self):
        """A 1.2 client (identity tables of length 5, battery table of length 5) reading as-built firmware: an explicit
        ProtocolError naming code 5, never the as-designed 'xiao_esp32c3_p4' and never a battery value."""
        from unittest import mock
        with mock.patch.object(P, "BOARD", P.BOARD[:5]), mock.patch.object(P, "HW_REVISION", P.HW_REVISION[:5]), \
                mock.patch.object(P, "BATTERY", P.BATTERY[:5]), mock.patch.object(P, "INTERLOCK", P.INTERLOCK[:6]):
            for name, m in (("device_info_as_built", self._device_info_with(5, 5)),
                            ("status_power_interlock", self._vector("status_power_interlock")),
                            ("status_battery_not_fitted", self._vector("status_battery_not_fitted"))):
                with self.subTest(record=name):
                    with self.assertRaises(P.ProtocolError) as cm:
                        P.decode(m)
                    self.assertIn("code 5 unknown", str(cm.exception))

    def test_unknown_identity_code_is_rejected_not_guessed(self):
        """1.3 client, a future code 6 for the board or the hardware revision: explicit error, no fallback name."""
        for board, rev in ((6, 5), (5, 6), (6, 6), (255, 5)):
            with self.subTest(board=board, hw_revision=rev):
                with self.assertRaises(P.ProtocolError) as cm:
                    P.decode(self._device_info_with(board, rev))
                self.assertIn(f"code {max(board, rev) if board != 255 else 255} unknown", str(cm.exception))

    def test_code_2_keeps_its_historical_meaning(self):
        d = P.decode(self._device_info_with(2, 2))
        self.assertEqual((d["board"], d["hw_revision"]), ("xiao_esp32c3_revc", "rev_c"))
        d = P.decode(self._device_info_with(3, 3))
        self.assertEqual((d["board"], d["hw_revision"]), ("xiao_esp32c3_p1", "perfboard_p1"))
        d = P.decode(self._device_info_with(4, 4))
        self.assertEqual((d["board"], d["hw_revision"]), ("xiao_esp32c3_p4", "perfboard_p4"))
        d = P.decode(self._device_info_with(5, 5))
        self.assertEqual((d["board"], d["hw_revision"]), ("xiao_esp32c3_p4_as_built", "perfboard_p4_as_built"))

    def test_every_valid_device_vector_is_synthetic(self):
        for v in json.loads(VECTORS.read_text(encoding="utf-8"))["vectors"]:
            if "error" in v["expect"]:
                continue
            m = P.parse_message(bytes.fromhex(v["hex"]))
            if m.type != P.T_COMMAND:
                self.assertTrue(m.synthetic, v["name"])

    def test_maximum_status_fits_the_protocol_limit(self):
        v = next(x for x in json.loads(VECTORS.read_text(encoding="utf-8"))["vectors"] if x["name"] == "status_maximum_size")
        n = len(bytes.fromhex(v["hex"]))
        self.assertLessEqual(n, P.MAX_MESSAGE)
        self.assertLessEqual(P.frag_count(n, 23), P.MAX_FRAGMENTS)

    @host_compiler
    def test_committed_vectors_equal_the_c_encoder_output(self):
        self.assertEqual(json.loads(VECTORS.read_text(encoding="utf-8")), generate_vectors(_exe()),
                         "regenerate with: python -m tests.test_ble_communication --write-vectors")


# ======================================================================================================== parity
@host_compiler
class BleSerialParity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        out = _run(_exe(), "parity").splitlines()
        cls.pairs = []
        for j, b in zip(out[0::2], out[1::2]):
            assert j.startswith("PARJ AUR1 ") and b.startswith("PARB "), (j[:40], b[:40])
            rec = json.loads(j[len("PARJ AUR1 "):].rsplit(" *", 1)[0])
            kind, hx = b[5:].split(" ")
            cls.pairs.append((rec, kind, bytes.fromhex(hx)))

    def test_parity_covers_every_state(self):
        kinds = [k for _, k, _ in self.pairs]
        self.assertGreaterEqual(kinds.count("status"), 6)
        self.assertGreaterEqual(kinds.count("inference"), 40)
        inf = [P.decode_inference(P.parse_message(b).body)["inference"] for _, k, b in self.pairs if k == "inference"]
        self.assertEqual(set(inf), {"not_ready", "withheld", "valid"})
        alerts = [P.decode_status(P.parse_message(b).body)["alert"]["state"] for _, k, b in self.pairs if k == "status"]
        self.assertIn("active", alerts)

    def test_decoded_ble_records_equal_serial_records(self):
        for i, (rec, kind, raw) in enumerate(self.pairs):
            m = P.parse_message(raw)
            d = P.decode(m)
            if kind == "inference":
                diff = _same(rec["tm"], P.to_telemetry(m, d))
            else:
                diff = _same(rec["ds"], P.to_device_status(m, d, rec["ds"]["seq"]))
            self.assertEqual(diff, [], f"pair {i} ({kind})")

    def test_canonical_records_pass_the_v1_contracts(self):
        tc = _load("telemetry_contract")
        schema, reasons = tc.load_contract()
        st_schema = tc.load_status_schema()
        for rec, kind, raw in self.pairs:
            m = P.parse_message(raw)
            d = P.decode(m)
            if kind == "inference":
                c = P.to_telemetry(m, d)
                e = tc.check_schema(c, schema, schema) or tc.check_rules(c, reasons)
            else:
                c = P.to_device_status(m, d, 0)
                e = tc.check_schema(c, st_schema, st_schema) or tc.check_status_rules(c, st_schema)
            self.assertEqual(e, [], kind)


# ======================================================================================================== tables
class BleNameTables(unittest.TestCase):
    PAIRS = [  # (python table, header, C table)
        (P.PHASE, "ble_protocol.h", "BLP_PHASE_NAMES"), (P.CAL_STATE, "ble_protocol.h", "BLP_CAL_STATE_NAMES"),
        (P.INF_STATE, "ble_protocol.h", "BLP_INF_STATE_NAMES"), (P.ALERT, "ble_protocol.h", "BLP_ALERT_NAMES"),
        (P.SENSOR_STATUS, "ble_protocol.h", "BLP_SENSOR_STATUS_NAMES"),
        (P.RESET_REASON, "ble_protocol.h", "BLP_RESET_REASON_NAMES"), (P.BOARD, "ble_protocol.h", "BLP_BOARD_NAMES"),
        (P.HW_REVISION, "ble_protocol.h", "BLP_HW_REVISION_NAMES"), (P.TOPOLOGY, "ble_protocol.h", "BLP_TOPOLOGY_NAMES"),
        (P.EXCITATION, "ble_protocol.h", "BLP_EXCITATION_NAMES"), (P.EXC_FAULT, "ble_protocol.h", "BLP_EXC_FAULT_NAMES"),
        (P.FINGER, "ble_protocol.h", "BLP_FINGER_NAMES"), (P.USB, "ble_protocol.h", "BLP_USB_NAMES"),
        (P.BATTERY, "ble_protocol.h", "BLP_BATTERY_NAMES"), (P.BACKEND, "ble_protocol.h", "BLP_BACKEND_NAMES"),
        (P.ACT_FAULT, "ble_protocol.h", "BLP_ACT_FAULT_NAMES"), (P.LED, "ble_protocol.h", "BLP_LED_NAMES"),
        (P.TEMP_STATUS, "ble_protocol.h", "BLP_TEMP_STATUS_NAMES"), (P.RESULT_NAMES, "ble_protocol.h", "BLP_RESULT_NAMES"),
        (P.CAP_NAMES, "ble_protocol.h", "BLP_CAP_NAMES"), (P.EVENT_NAMES, "ble_protocol.h", "BLP_EVENT_NAMES"),
        (P.STATUS_NAMES, "ble_protocol.h", "BLP_STATUS_NAMES"), (P.LINK_STATE_NAMES, "ble_link.h", "BLK_STATE_NAMES"),
        (P.REL_STATE, "reliability_manager.h", "REL_STATE_NAMES"), (P.REL_FAULT, "reliability_manager.h", "REL_FAULT_NAMES"),
        (P.CAL_OUTCOME, "reliability_manager.h", "REL_CAL_OUTCOME_NAMES"), (P.INVALIDATION, "reliability_manager.h", "REL_INV_NAMES"),
        (P.RESET_CLASS, "reliability_manager.h", "REL_RESET_CLASS_NAMES"), (P.AM_STATE, "alert_manager.h", "AM_STATE_NAMES"),
        (P.AM_INHIBIT, "alert_manager.h", "AM_INHIBIT_NAMES"), (P.REASONS, "inference_status.h", "AURALIS_REASON_NAMES"),
        (P.CAL_FLAGS, "device_verification.h", "DV_CAL_FLAG_NAMES"), (P.INTERLOCK, "power_safety.h", "PS_REASON_NAMES"),
        (P.ACT_FAULT, "actuator_output.h", "AO_FAULT_IDS"),
    ]

    def test_python_tables_equal_c_tables(self):
        for py, header, table in self.PAIRS:
            with self.subTest(table=table):
                self.assertEqual(py, _c_names(header, table))

    def test_wire_tables_equal_the_serial_vocabulary(self):
        for ble, dv in (("BLP_PHASE_NAMES", "DV_PHASE_NAMES"), ("BLP_CAL_STATE_NAMES", "DV_CAL_NAMES"),
                        ("BLP_INF_STATE_NAMES", "DV_INF_NAMES"), ("BLP_ALERT_NAMES", "DV_ALERT_NAMES")):
            self.assertEqual(_c_names("ble_protocol.h", ble), _c_names("device_verification.h", dv))

    def test_wire_tables_are_schema_enums(self):
        enums = []

        def walk(x):
            if isinstance(x, dict):
                if isinstance(x.get("enum"), list):
                    enums.append(set(x["enum"]))
                for v in x.values():
                    walk(v)
            elif isinstance(x, list):
                for v in x:
                    walk(v)
        for f in (TM_SCHEMA, DS_SCHEMA):
            walk(json.loads(f.read_text(encoding="utf-8")))
        for name, table in (("phase", P.PHASE), ("cal_state", P.CAL_STATE), ("inference", P.INF_STATE),
                            ("alert", P.ALERT), ("board", P.BOARD), ("hw_revision", P.HW_REVISION),
                            ("topology", P.TOPOLOGY), ("excitation", P.EXCITATION), ("excitation_fault", P.EXC_FAULT),
                            ("finger", P.FINGER), ("usb", P.USB), ("battery", P.BATTERY), ("backend", P.BACKEND),
                            ("actuator_fault", P.ACT_FAULT), ("led", P.LED), ("rel_state", P.REL_STATE),
                            ("am_state", P.AM_STATE), ("cal_outcome", P.CAL_OUTCOME), ("invalidation", P.INVALIDATION),
                            ("reset_class", P.RESET_CLASS)):
            with self.subTest(table=name):
                self.assertTrue(any(set(table) == e for e in enums), f"{name} {table} is not a schema enum")

    def test_sensor_status_codes_are_schema_values(self):
        enums = json.dumps(json.loads(DS_SCHEMA.read_text(encoding="utf-8")))
        for s in P.SENSOR_STATUS:
            self.assertIn(f'"{s}"', enums)

    def test_registry_equals_firmware_constants(self):
        reg = json.loads(REGISTRY.read_text(encoding="utf-8"))
        txt = (FW / "ble_protocol.h").read_text(encoding="utf-8")
        major = int(re.search(r"#define BLP_PROTO_MAJOR\s+(\d+)", txt)[1])
        minor = int(re.search(r"#define BLP_PROTO_MINOR\s+(\d+)", txt)[1])
        self.assertEqual(reg["protocol_version"], f"{major}.{minor}")
        self.assertEqual((P.PROTO_MAJOR, P.PROTO_MINOR), (major, minor))
        uuid = dict(re.findall(r'#define BLP_UUID_(\w+)\s+"([0-9a-f-]+)"', txt))
        self.assertEqual(reg["service"]["uuid"], uuid["SERVICE"])
        self.assertEqual(reg["advertising"]["service_uuids"], [uuid["SERVICE"]])
        chars = {c["name"]: c["uuid"] for c in reg["service"]["characteristics"]}
        self.assertEqual(chars, {"info": uuid["INFO"], "data": uuid["DATA"], "command": uuid["COMMAND"]})
        self.assertEqual((P.UUID_SERVICE, P.UUID_INFO, P.UUID_DATA, P.UUID_COMMAND),
                         (uuid["SERVICE"], uuid["INFO"], uuid["DATA"], uuid["COMMAND"]))
        self.assertEqual(reg["advertising"]["local_name"], re.search(r'BLP_DEVICE_NAME\s+"(\w+)"', txt).group(1))
        mins = dict(re.findall(r"#define BLP_BODY_(\w+?)(?:_MIN)?\s+(\d+)", txt))
        self.assertEqual(reg["minimum_body_bytes"], {k.lower(): int(v) for k, v in mins.items()})
        self.assertEqual({P.TYPE_NAMES[t]: n for t, n in P.MIN_BODY.items()}, reg["minimum_body_bytes"])
        lim = reg["limits"]
        for key, macro in (("max_message_bytes", "BLP_MAX_MESSAGE"), ("max_command_message_bytes", "BLP_CMD_MAX_MESSAGE"),
                           ("max_fragments", "BLP_MAX_FRAGMENTS"), ("default_att_mtu", "BLP_ATT_MTU_MIN"),
                           ("requested_att_mtu", "BLP_ATT_MTU_LOCAL"), ("reassembly_timeout_ms", "BLP_REASM_TIMEOUT_MS")):
            self.assertEqual(lim[key], int(re.search(rf"#define {macro}\s+(\d+)", txt).group(1)), key)
        self.assertFalse(reg["security"]["mitm_protection"])
        self.assertFalse(reg["advertising"]["contains_physiological_data"])

    def test_command_codes(self):
        txt = (FW / "ble_protocol.h").read_text(encoding="utf-8")
        c = {k: int(v, 16) for k, v in re.findall(r"BLP_CMD_(\w+)\s*=\s*(0x[0-9A-Fa-f]+)", txt)}
        self.assertEqual(P.COMMAND_CODES["get_status"], c["GET_STATUS"])
        self.assertEqual(P.COMMAND_CODES["recalibrate"], c["RECALIBRATE"])
        self.assertEqual(P.COMMAND_CODES["dismiss_alert"], c["DISMISS_ALERT"])
        prohibited = {v for k, v in c.items() if k.startswith("P_")}
        self.assertEqual(prohibited, {k for k, v in P.COMMANDS.items() if v.startswith("prohibited_")})
        self.assertTrue(all(0x20 <= x <= 0x2F for x in prohibited))


# ======================================================================================================== Python client
class BleReferenceClient(unittest.TestCase):
    def _msg(self, n_body=118, t=1):
        return P.build_message(P.T_INFERENCE, bytes((i * 13 + 1) & 0xFF for i in range(n_body)), t, P.F_SYNTHETIC)

    def test_crc_check_value(self):
        self.assertEqual(P.crc16(b"123456789"), 0x29B1)

    def test_roundtrip_every_mtu(self):
        for mtu in (23, 24, 27, 50, 100, 185, 247, 517):
            for n in (0, 1, 4, 5, 20, 118, P.MAX_BODY):
                m = self._msg(n)
                r = P.Reassembler()
                out = [r.push(f) for f in P.build_fragments(m, 7, mtu)]
                self.assertEqual(out[-1], m, (mtu, n))
                self.assertTrue(all(o is None for o in out[:-1]))
                self.assertTrue(all(len(f) <= mtu - 3 for f in P.build_fragments(m, 7, mtu)))

    def test_rejections_match_the_firmware_rules(self):
        frags = P.build_fragments(self._msg(), 5, 23)
        self.assertEqual(len(frags), 9)
        cases = {
            "out_of_order": [frags[0], frags[2]],
            "conflicting_duplicate": [frags[0], frags[1], frags[1][:5] + bytes([frags[1][5] ^ 0xFF]) + frags[1][6:]],
            "fragment_count": [frags[0][:3] + bytes([0]) + frags[0][4:]],
            "oversize": [frags[0][:8] + bytes([0x40, 0x01]) + frags[0][10:]],
            "short": [frags[0][:4]],
        }
        for kind, seq in cases.items():
            r = P.Reassembler()
            with self.subTest(kind=kind), self.assertRaises(P.ProtocolError) as e:
                for f in seq:
                    r.push(f)
            self.assertEqual(e.exception.kind, kind)
        r = P.Reassembler()
        r.push(frags[0], 0)
        r.push(frags[1], 0)
        self.assertIsNone(r.push(frags[1], 0))            # identical duplicate ignored
        self.assertEqual(r.duplicates, 1)
        r = P.Reassembler()
        r.push(frags[0], 0)
        self.assertTrue(r.tick(P.REASM_TIMEOUT_MS))
        self.assertEqual(r.errors["timeout"], 1)

    def test_random_fragments_never_crash_and_never_exceed_the_buffer(self):
        rng, r, completed = random.Random(3), P.Reassembler(), 0
        for i in range(5000):
            f = bytes(rng.randrange(256) for _ in range(rng.randrange(0, 60)))
            try:
                m = r.push(f, i)
            except P.ProtocolError:
                continue
            if m is not None:
                completed += 1
                self.assertLessEqual(len(m), P.MAX_MESSAGE)
                with self.assertRaises(P.ProtocolError):
                    P.parse_message(m)      # random bytes never pass the CRC (probabilistically; seed fixed)
        self.assertLess(len(r.buf), P.MAX_MESSAGE + 1)

    def test_simulated_session_clean(self):
        vecs = S.load_vectors()
        stream = S.session_stream(vecs)
        sess = ClientSession()
        recs = []
        for t, f in enumerate(S.SimulatedLink(stream, 23).notifications()):
            recs += sess.on_notification(f, t)
        self.assertEqual(len(recs), len(stream))
        self.assertEqual(sess.stats.sequence_gaps, 0)
        self.assertTrue(all(r["synthetic"] for r in recs))
        self.assertEqual(recs[0]["type"], "session_start")
        self.assertIn("canonical", next(r for r in recs if r["type"] == "inference"))

    def test_simulated_loss_duplication_and_reordering_are_detected(self):
        stream = S.session_stream(S.load_vectors()) * 20
        for kw, check in ((dict(drop=0.05), lambda s, l: s.stats.sequence_gaps > 0),
                          # a duplicate of a message's last fragment arrives after completion: counted as out_of_order,
                          # never a lost or doubled message
                          (dict(duplicate=0.2), lambda s, l: s.stats.messages == len(stream) and s.stats.sequence_gaps == 0
                           and s.reasm.duplicates + s.reasm.errors["out_of_order"] == l.injected["duplicated"]),
                          (dict(swap=0.3), lambda s, l: s.reasm.errors["out_of_order"] > 0)):
            link, sess = S.SimulatedLink(stream, 23, seed=11, **kw), ClientSession()
            n = 0
            for t, f in enumerate(link.notifications()):
                n += len(sess.on_notification(f, t))
            with self.subTest(**kw):
                self.assertTrue(check(sess, link), (vars(sess.stats), link.injected, sess.reasm.errors))
                self.assertEqual(sess.stats.decode_errors, 0)     # damaged messages never decode as valid

    def test_unknown_type_and_newer_minor_are_tolerated(self):
        sess = ClientSession()
        unknown = P.build_message(0x3E, b"\x01\x02", 1, P.F_SYNTHETIC)
        newer = P.build_message(P.T_EVENT, bytes(16) + b"\xAA\xBB", 2, P.F_SYNTHETIC, minor=3)
        out = []
        for i, m in enumerate((unknown, newer)):
            for f in P.build_fragments(m, i, 23):
                out += sess.on_notification(f, i)
        self.assertEqual(sess.stats.unknown_types, 1)
        self.assertEqual([r["type"] for r in out], ["event"])

    def test_command_builder_and_timeout(self):
        sess = ClientSession()
        frags = sess.make_command("get_status", 100)
        m = P.Reassembler().push(frags[0])
        self.assertEqual(P.decode(P.parse_message(m)), {"cmd": "get_status", "request_id": 1})
        self.assertEqual(sess.expire_commands(100 + sess.COMMAND_TIMEOUT_MS)[0].request_id, 1)
        self.assertLessEqual(len(P.build_command(0x02, 1)), P.CMD_MAX_MESSAGE)

    def test_cli_vectors_command(self):
        r = subprocess.run([sys.executable, "-m", "auralis_ble", "vectors"], cwd=CLIENT, capture_output=True, text=True,
                           timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout[-2000:] + r.stderr)

    def test_decoder_package_needs_only_the_standard_library(self):
        for f in ("protocol.py", "session.py", "simulated.py", "vectors.py", "__main__.py"):
            txt = (CLIENT / "auralis_ble" / f).read_text(encoding="utf-8")
            self.assertNotRegex(txt, r"^\s*(import|from)\s+bleak", f)


# ======================================================================================================== static
class BleStaticSafety(unittest.TestCase):
    FORBIDDEN_IN_BLE = (r"\bdigitalWrite\b", r"\bpinMode\b", r"\bledc", r"\bgpio_", r"\bao_", r"actuator_output",
                        r"esp_task_wdt", r"\bpw_feed\b", r"\brel_set_", r"\brel_clear", r"\bam_dismiss\b",
                        r"\brel_cmd_", r"\bam_service\b", r"\bes_", r"\bpsu_", r"\bps_update\b", r"\bSerial\b")

    def test_protocol_records_and_link_never_touch_hardware_or_safety_state(self):
        for h in BLE_HEADERS:
            txt = _code_only((FW / h).read_text(encoding="utf-8"))
            for pat in self.FORBIDDEN_IN_BLE:
                with self.subTest(header=h, pattern=pat):
                    self.assertIsNone(re.search(pat, txt))

    def test_record_builders_take_const_state(self):
        txt = (FW / "ble_records.h").read_text(encoding="utf-8")
        for sig in re.findall(r"static inline \w+ blr_\w+\(([^)]*)\)", txt):
            for t in ("reliability_manager", "inference_pipeline", "alert_manager", "progress_watchdog",
                      "auralis_inference_status"):
                for m in re.finditer(rf"(const\s+)?{t}\s*\*", sig):
                    self.assertTrue(m.group(1), f"non-const {t} in {sig}")

    def test_transport_never_touches_actuator_gpio_or_watchdog(self):
        txt = _code_only((FW / "ble_transport_esp32.h").read_text(encoding="utf-8"))
        for pat in self.FORBIDDEN_IN_BLE[:-1]:
            self.assertIsNone(re.search(pat, txt), pat)
        for pat in ("setManufacturerData", "setServiceData", "esp_ble_gap_config_adv_data_raw"):
            self.assertNotIn(pat, txt)                      # advertising: name + service UUID only
        self.assertIn("ESP_LE_AUTH_REQ_SC_BOND", txt)
        self.assertIn("ESP_BLE_SM_ONLY_ACCEPT_SPECIFIED_SEC_AUTH", txt)
        self.assertNotIn("ESP_IO_CAP_KBDISP", txt)
        for perm in ("ESP_GATT_PERM_READ_ENCRYPTED", "ESP_GATT_PERM_WRITE_ENCRYPTED"):
            self.assertIn(perm, txt)
        self.assertNotRegex(txt, r"ESP_GATT_PERM_(READ|WRITE)\b(?!_)")   # no unencrypted permission anywhere

    def test_device_never_initiates_security(self):
        # A locally started pairing (BLEDevice::setEncryptionLevel -> esp_ble_set_encryption -> SMP_Pair) skips
        # ESP_GAP_BLE_SEC_REQ_EVT in Bluedroid, i.e. the pairing-window decision in onSecurityRequest().
        txt = _code_only((FW / "ble_transport_esp32.h").read_text(encoding="utf-8"))
        for pat in ("setEncryptionLevel", "esp_ble_set_encryption", "BLESecurity::", "new BLESecurity",
                    "esp_ble_gap_security_rsp"):
            self.assertNotIn(pat, txt)
        self.assertRegex(txt, r"bool onSecurityRequest\(\) override \{\s*bool ok = BLE_LINK\.pairing_allowed != 0;")
        ino = _code_only((FW / "auralis_model_d.ino").read_text(encoding="utf-8"))
        for pat in ("setEncryptionLevel", "esp_ble_set_encryption", "BLESecurity"):
            self.assertNotIn(pat, ino)

    def test_state_commands_reach_only_the_existing_paths(self):
        ino = (FW / "auralis_model_d.ino").read_text(encoding="utf-8")
        body = _code_only(re.search(r"static uint8_t bleExecute\(.*?\n\}", ino, re.S).group(0))
        calls = set(re.findall(r"\b([a-z_][a-z0-9_]*)\s*\(", body)) - {"if", "millis"}
        self.assertEqual(calls - {"printf"}, {"rel_cmd_request_recalibration", "am_dismiss"})
        for pat in (r"\bao_", "digitalWrite", "rel_clear", "rel_set_", "ledc"):
            self.assertNotRegex(body, pat)

    def test_ble_glue_in_the_sketch_is_compiled_out_by_default(self):
        txt = (FW / "ble_protocol.h").read_text(encoding="utf-8")
        self.assertRegex(txt, r"#define AURALIS_BLE_ENABLED 0\b")
        self.assertRegex(txt, r"#define AURALIS_BLE_STATE_COMMANDS 0\b")
        ino = (FW / "auralis_model_d.ino").read_text(encoding="utf-8")
        self.assertRegex(ino, r"#if AURALIS_BLE_ENABLED\s*\n\s*#include \"ble_transport_esp32.h\"")
        tr = (FW / "ble_transport_esp32.h").read_text(encoding="utf-8")
        self.assertIn("#if AURALIS_BLE_ENABLED", tr)

    def test_link_send_requires_encryption_secure_connections_and_subscription(self):
        # A BLE session needs an encrypted LE Secure Connections link. The one exception is the wired USB bench link
        # (serial_link_esp32.h): `wired` is set only there, that header compiles only with AURALIS_SERIAL_LINK, which
        # the sketch allows only in the diagnostic build, and a wired link still never accepts a COMMAND write.
        txt = (FW / "ble_link.h").read_text(encoding="utf-8")
        self.assertRegex(txt, r"blk__link_authorized\(const ble_link \*l\) \{ return l->connected && \(\(l->encrypted && l->sc\) \|\| l->wired\); \}")
        self.assertRegex(txt, r"int ready = l->connected && blk__link_authorized\(l\) && l->subscribed;")
        self.assertRegex(txt, r"if \(!l->encrypted\) \{ l->c\.unauthorized_requests\+\+; return; \}")  # no command write unencrypted
        self.assertRegex(txt, r"!l->encrypted && !l->wired && \(uint32_t\)\(now_ms - l->connected_ms\) >= BLK_SECURE_TIMEOUT_MS")
        setters = {p.name for p in FW.glob("*.h") if re.search(r"\.wired\s*=", p.read_text(encoding="utf-8"))}
        setters |= {p.name for p in FW.glob("*.ino") if re.search(r"\.wired\s*=", p.read_text(encoding="utf-8"))}
        self.assertEqual(setters, {"serial_link_esp32.h"})
        glue = (FW / "serial_link_esp32.h").read_text(encoding="utf-8")
        self.assertIn("#if AURALIS_BLE_ENABLED && AURALIS_SERIAL_LINK", glue)
        self.assertNotIn("BLK_EV_WRITE", glue)        # the wired link posts no command writes
        self.assertNotIn("BLK_EV_AUTH", glue)         # and never claims an encrypted or bonded link
        ino = (FW / "auralis_model_d.ino").read_text(encoding="utf-8")
        self.assertRegex(ino, r"#if !\(defined\(AURALIS_DIAGNOSTIC_BUILD\) && AURALIS_DIAGNOSTIC_BUILD\)\s*\n#error \"AURALIS_SERIAL_LINK")


# ======================================================================================================== build tool
class BleBuildTool(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fb = _load("firmware_build")

    def test_ble_builds_have_their_own_folder(self):
        self.assertEqual(self.fb.build_dir("xiao_esp32c3", "normal", ble=True).parent.name, "xiao_esp32c3-ble")
        self.assertEqual(self.fb.build_dir("xiao_esp32c3", "normal").parent.name, "xiao_esp32c3")
        self.assertEqual(self.fb.build_dir("xiao_esp32c3_p4_as_built", "diagnostic", True, True).parent.parent.name, "custom")
        cmd = self.fb.upload_command("arduino-cli", None, "xiao_esp32c3", "normal", "COM9", ble=True)
        self.assertIn(str(self.fb.build_dir("xiao_esp32c3", "normal", ble=True)), cmd)

    def test_manifest_block_reads_the_header(self):
        c = self.fb.ble_configuration(True, (FW / "ble_protocol.h").read_text(encoding="utf-8"), "3.1.3")
        self.assertEqual(c["protocol_version"], f"{P.PROTO_MAJOR}.{P.PROTO_MINOR}")
        self.assertFalse(c["state_commands_default"])
        self.assertIn("no MITM protection", c["security"])
        off = self.fb.ble_configuration(False, (FW / "ble_protocol.h").read_text(encoding="utf-8"), "3.1.3")
        self.assertFalse(off["ble_enabled"])
        self.assertIsNone(off["stack"])

    def test_ble_enable_is_not_accepted_as_a_raw_define(self):
        with self.assertRaises(SystemExit):
            self.fb.main(["--define", "AURALIS_BLE_ENABLED=1", "--digest"])

    def test_warning_classification(self):
        sk = self.fb.SKETCH
        lines = [f"{sk / 'ble_link.h'}:1:2: warning: x", "C:/core/libraries/BLE/src/BLEDevice.cpp:9: warning: y"]
        self.assertEqual(self.fb.classify_warnings(lines), {"project": 1, "third_party": 1})
        self.assertEqual(self.fb.classify_warnings([]), {"project": 0, "third_party": 0})


if __name__ == "__main__":
    if "--write-vectors" in sys.argv:
        VECTORS.write_text(json.dumps(generate_vectors(_exe()), indent=1) + "\n", encoding="utf-8")
        print(f"wrote {VECTORS}")
    else:
        unittest.main()
