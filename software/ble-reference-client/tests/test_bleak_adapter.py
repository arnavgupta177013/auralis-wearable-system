"""Adapter check for auralis_ble.bleak_transport against the pinned bleak release (requirements.txt).

Runs only in the client's isolated virtual environment (README.md, "Adapter check"); it is skipped where bleak is
not installed, so it is not part of the firmware repository test tiers. No radio is used: BleakScanner.discover and
BleakClient are replaced by fakes, but the scan results are built from bleak's own BLEDevice / AdvertisementData
classes and every call the adapter makes on the fake client is bound against the real BleakClient method signature.
The data the fake serves is the C-encoded golden vector stream (flagged SYNTHETIC). This verifies API usage and
the decode path only; connection, pairing, notification delivery and throughput on a device are NOT RUN.

    .venv\\Scripts\\python.exe -m unittest discover -s tests -v      (from software/ble-reference-client)
"""
from __future__ import annotations

import asyncio
import inspect
import subprocess
import sys
import unittest
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    import bleak
    from bleak.backends.device import BLEDevice
    from bleak.backends.scanner import AdvertisementData
except ImportError:                                       # pragma: no cover - outside the isolated environment
    bleak = None

from auralis_ble import protocol as P                     # noqa: E402
from auralis_ble.simulated import SimulatedLink, load_vectors, session_stream   # noqa: E402

PINNED = "0.22.3"


def _pinned_version() -> str:
    for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("bleak=="):
            return line.split("==", 1)[1].strip()
    raise AssertionError("bleak pin missing from requirements.txt")


class FakeClient:
    """Stands in for bleak.BleakClient; records every call for signature binding."""
    instances: list = []
    mtu = 247

    def __init__(self, address_or_ble_device, **kwargs):
        self.address, self.calls, self.writes = address_or_ble_device, [], []
        self._connected, self._task = False, None
        self.vectors = load_vectors()
        FakeClient.instances.append(self)
        self.calls.append(("__init__", (address_or_ble_device,), kwargs))

    async def __aenter__(self):
        self._connected = True
        return self

    async def __aexit__(self, *exc):
        if self._task:
            await self._task
        self._connected = False

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def mtu_size(self) -> int:
        return FakeClient.mtu

    async def pair(self, *args, **kwargs):
        self.calls.append(("pair", args, kwargs))
        return True

    async def read_gatt_char(self, char_specifier, **kwargs):
        self.calls.append(("read_gatt_char", (char_specifier,), kwargs))
        assert char_specifier == P.UUID_INFO
        return bytearray.fromhex(next(v["hex"] for v in self.vectors if v["name"] == "device_info"))

    async def start_notify(self, char_specifier, callback, **kwargs):
        self.calls.append(("start_notify", (char_specifier, callback), kwargs))
        assert char_specifier == P.UUID_DATA
        link = SimulatedLink(session_stream(self.vectors), att_mtu=FakeClient.mtu)

        async def feed():
            for value in link.notifications():
                await asyncio.sleep(0)
                callback(None, bytearray(value))
        self._task = asyncio.ensure_future(feed())

    async def write_gatt_char(self, char_specifier, data, response=None):
        self.calls.append(("write_gatt_char", (char_specifier, data), {"response": response}))
        self.writes.append((char_specifier, bytes(data), response))

    async def stop_notify(self, char_specifier):
        self.calls.append(("stop_notify", (char_specifier,), {}))


@unittest.skipIf(bleak is None, "bleak not installed (isolated client environment only)")
class BleakAdapterCheck(unittest.TestCase):
    def setUp(self):
        from auralis_ble import bleak_transport
        self.T = bleak_transport
        self._saved = (bleak.BleakClient, bleak.BleakScanner.discover)
        FakeClient.instances.clear()

    def tearDown(self):
        bleak.BleakClient = self._saved[0]
        bleak.BleakScanner.discover = self._saved[1]

    def test_installed_version_is_the_pin(self):
        self.assertEqual(_pinned_version(), PINNED)
        self.assertEqual(metadata.version("bleak"), PINNED)

    def test_scan_uses_real_advertisement_fields(self):
        dev_a = BLEDevice("AA:BB:CC:DD:EE:01", None, None, -60)
        adv_a = AdvertisementData(local_name="AURALIS", manufacturer_data={}, service_data={},
                                  service_uuids=[P.UUID_SERVICE.upper()], tx_power=None, rssi=-61, platform_data=())
        dev_b = BLEDevice("AA:BB:CC:DD:EE:02", "other", None, -70)
        adv_b = AdvertisementData(local_name="other", manufacturer_data={}, service_data={},
                                  service_uuids=["0000180f-0000-1000-8000-00805f9b34fb"], tx_power=None, rssi=-71,
                                  platform_data=())
        seen = {}

        async def discover(timeout=5.0, *, return_adv=False, **kwargs):
            seen.update(timeout=timeout, return_adv=return_adv)
            return {dev_a.address: (dev_a, adv_a), dev_b.address: (dev_b, adv_b)}
        inspect.signature(self._saved[1]).bind(timeout=3.0, return_adv=True)   # the call the adapter makes
        bleak.BleakScanner.discover = discover
        out = asyncio.run(self.T.scan(3.0))
        self.assertEqual(seen, {"timeout": 3.0, "return_adv": True})
        self.assertEqual(out, [{"address": "AA:BB:CC:DD:EE:01", "name": "AURALIS", "rssi": -61}])

    def _session(self, mtu: int, pair: bool):
        FakeClient.mtu = mtu
        bleak.BleakClient = FakeClient
        records = []
        stats = asyncio.run(self.T.run_session("AA:BB:CC:DD:EE:01", records.append, duration_s=0.9, pair=pair,
                                               query_every_s=0.3))
        client = FakeClient.instances[-1]
        real = self._saved[0]
        for name, args, kwargs in client.calls:          # every call fits the pinned BleakClient signature
            sig = inspect.signature(real.__init__ if name == "__init__" else getattr(real, name))
            sig.bind(None, *args, **kwargs)
        return records, stats, client

    def test_session_decodes_stream_and_sends_only_read_only_queries(self):
        for mtu, pair in ((23, False), (247, True)):
            with self.subTest(mtu=mtu):
                records, stats, client = self._session(mtu, pair)
                names = [c[0] for c in client.calls]
                self.assertEqual(names.count("pair"), 1 if pair else 0)
                self.assertLess(names.index("read_gatt_char"), names.index("start_notify"))
                self.assertEqual(names[-1], "stop_notify")
                types = [r["type"] for r in records]
                self.assertEqual(types[0], "device_info")
                self.assertNotIn("error", types)
                for t in ("session_start", "inference", "device_status", "event", "comm_diag", "cmd_response"):
                    self.assertIn(t, types)
                self.assertEqual(stats.decode_errors, 0)
                self.assertEqual(stats.errors, {})
                self.assertTrue(all(r["synthetic"] for r in records if r["type"] != "device_info"))
                self.assertGreaterEqual(len(client.writes), 2)
                for uuid, data, response in client.writes:
                    self.assertEqual(uuid, P.UUID_COMMAND)
                    self.assertIs(response, True)
                    self.assertLessEqual(len(data), mtu - 3)
                re = P.Reassembler()
                cmds = [P.parse_message(m) for m in (re.push(d) for _, d, _ in client.writes) if m is not None]
                self.assertEqual(len(client.writes), len(cmds) * P.frag_count(len(P.build_command(0x03, 1)), mtu))
                for m in cmds:
                    self.assertEqual(m.type, P.T_COMMAND)
                    self.assertEqual(P.decode(m)["cmd"], "get_comm_diag")


@unittest.skipIf(bleak is None, "bleak not installed (isolated client environment only)")
class CliCheck(unittest.TestCase):
    def _run(self, *args):
        return subprocess.run([sys.executable, "-m", "auralis_ble", *args], cwd=ROOT, capture_output=True, text=True,
                              timeout=120)

    def test_help_and_offline_commands(self):
        for args in (("--help",), ("scan", "--help"), ("connect", "--help"), ("vectors",), ("simulate",)):
            with self.subTest(args=args):
                r = self._run(*args)
                self.assertEqual(r.returncode, 0, r.stderr)

    def test_transport_module_imports_bleak_lazily(self):
        r = subprocess.run([sys.executable, "-c", "import sys, auralis_ble.bleak_transport; print('bleak' in sys.modules)"],
                           cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "False")


if __name__ == "__main__":
    unittest.main()
